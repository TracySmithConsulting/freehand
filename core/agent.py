import json
import logging
import asyncio
import re
from typing import Dict, List, Optional, Any
from datetime import datetime

import aiohttp

from core.agent_config import get_llm_config, build_system_prompt, list_available_tools
from core.security import (
    get_current_tier,
    intercept_action,
    PermissionTier,
    REMOTE_SOURCES,
)
from core.tools.office import read_docx, write_docx, read_xlsx, read_pptx
from core.tools.browser import (
    get_axtree, extract_text, screenshot, navigate, click, fill,
    get_validation_summary,
    start_request_capture, get_captured_requests, stop_request_capture,
    save_checkpoint, restore_checkpoint, list_checkpoints, delete_checkpoint,
)
from core.tools.integrations import (
    read_email, list_calendar_events, read_sheets, read_sheet_range,
    list_zoom_meetings, schedule_zoom_meeting,
    list_facebook_pages, post_to_facebook, list_instagram_accounts,
    post_to_instagram, get_connections_summary,
)
from core.memory import search_memory
from core import conversation, long_memory, page_guard, skills

# Background memory saves; kept referenced so they aren't garbage-collected.
_background_tasks: set = set()

log = logging.getLogger("freehand.agent")

_THINK_RE = re.compile(r"<think>.*?(</think>|$)", re.DOTALL | re.IGNORECASE)


def strip_reasoning(text: str) -> str:
    """Remove a model's private reasoning from its reply.

    Some models (MiniMax, DeepSeek, Qwen) put their thinking in the answer
    as <think>...</think>; people on WhatsApp or the console saw it."""
    return _THINK_RE.sub("", text).strip()


# The last time FreeHand had to use a backup model, for the Settings page.
LAST_SWITCH: Dict[str, Any] = {}
# When each failing main model was last mentioned to the user.
_SWITCH_NOTICED: Dict[str, float] = {}
SWITCH_NOTICE_EVERY_SECONDS = 3600


def _switch_note(switched: dict) -> str:
    """One plain sentence about the switch, at most once an hour per model,
    so people learn their main account needs attention without every
    reply repeating it."""
    import time
    key = switched.get("from", "")
    now = time.time()
    if now - _SWITCH_NOTICED.get(key, 0) < SWITCH_NOTICE_EVERY_SECONDS:
        return ""
    _SWITCH_NOTICED[key] = now
    return (f"(Note: your main AI model, {switched['from']}, didn't answer because {switched['reason']}, "
            f"so I used your backup, {switched['to']}. Check your main model on the AI model page.)")


def _model_name(config: dict) -> str:
    from core import llm_providers
    p = llm_providers.get(llm_providers.identify(config.get("provider", ""), config.get("base_url", "")))
    service = p["name"] if p and p["id"] != "custom" else (config.get("base_url") or "your custom service")
    return f"{service} ({config.get('model', '')})"


# No model set up yet: say where to set one up, instead of trying a
# service with no key and showing its "401 Unauthorized" (Dec 2026: a new
# Windows user got exactly that on his first message).
NO_MODEL = ("FreeHand doesn't have an AI model yet, so it can't answer. Open the AI model page to choose one: "
            "there's a free choice, and you don't need to know anything about AI. If you've just installed "
            "FreeHand, reload the page and the welcome setup will walk you through it.")


def _key_refused(status: int) -> str:
    return (f"Your AI service didn't accept FreeHand's key (error {status}). On the AI model page, check the "
            f"key is copied in full, or get a new one from the service.")


def _failure_reason(status: Optional[int], timed_out: bool = False) -> str:
    if timed_out:
        return "it didn't respond in time"
    if status is None:
        return "FreeHand couldn't reach it"
    if status in (401, 403):
        return "its key wasn't accepted"
    if status == 402:
        return "it has no credit left"
    if status == 429:
        return "it hit a usage limit or ran out of credit"
    if status == 404:
        return "it didn't recognise the model name"
    if status >= 500:
        return "it had a problem on its side"
    return f"it refused the request (error {status})"


# Every try came back with nothing in it (see _run_agent).
NO_ANSWER = "The AI model didn't give an answer, even when FreeHand asked again."


async def call_llm(messages: List[Dict], tools: List[Dict] = None, config: dict = None) -> dict:
    """Call the AI model, switching to backup models if it fails.

    With an explicit ``config`` only that model is tried. Otherwise the
    main model is tried first, then each backup in order (Settings, AI
    model), until one answers. A reply from a backup carries ``_switched``
    ({"from", "to", "reason"}) so the user can be told.
    """
    if config is not None:
        msg, _status, _timed_out = await _call_one(messages, tools, config, last=True)
        return msg

    from core.agent_config import get_llm_chain
    chain = get_llm_chain()
    if not chain:
        return {"error": NO_MODEL}
    first_failure = None
    for i, cfg in enumerate(chain):
        last = i == len(chain) - 1
        msg, status, timed_out = await _call_one(messages, tools, cfg, last=last)
        if "error" not in msg:
            if i > 0 and first_failure:
                switched = {"from": _model_name(chain[0]), "to": _model_name(cfg), "reason": first_failure}
                msg = {**msg, "_switched": switched}
                LAST_SWITCH.clear()
                LAST_SWITCH.update({**switched, "at": datetime.now().isoformat(timespec="minutes")})
            return msg
        if first_failure is None:
            first_failure = msg.get("_why") or _failure_reason(status, timed_out)
            first_error = msg["error"]
    if len(chain) > 1:
        return {"error": f"{first_error} (your backup models didn't answer either)"}
    return {"error": first_error}


async def _call_one(messages: List[Dict], tools: Optional[List[Dict]], config: dict, last: bool,
                    seconds: Optional[int] = None) -> tuple:
    """One model. Returns (message or {"error"}, HTTP status or None, timed out?).

    H1 fix: retries with backoff on transient errors (HTTP 429/5xx,
    timeouts, connection errors). Auth errors (401/403) and client errors
    (400) are NOT retried — they indicate the request itself is wrong.
    When a backup model is waiting (``last`` is False), FreeHand gives up
    sooner - one retry, a 60-second limit, no retry after a timeout - so
    a stuck service doesn't keep people waiting minutes.
    """
    from core.agent_config import resolve_llm_endpoint
    model = config.get("model", "gpt-4o-mini")
    temperature = config.get("temperature", 0.7)
    max_tokens = config.get("max_tokens", 4096)

    base_url, headers = resolve_llm_endpoint(config)
    url = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    from core import llm_providers
    if llm_providers.omit_temperature(config.get("provider", ""), config.get("base_url", "")):
        # Newer Claude models reject temperatures below 1 here.
        payload.pop("temperature")
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    seconds = seconds or (120 if last else 60)
    timeout = aiohttp.ClientTimeout(total=seconds)

    # H1: retry configuration
    RETRY_BACKOFFS = [0, 2, 4] if last else [0, 2]  # seconds; first attempt has 0s delay
    RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}

    last_error = None
    status = None
    timed_out = False
    for attempt, delay in enumerate(RETRY_BACKOFFS):
        if delay:
            await asyncio.sleep(delay)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, headers=headers, timeout=timeout) as resp:
                    status = resp.status
                    if resp.status == 200:
                        data = await resp.json()
                        choice = (data.get("choices") or [{}])[0] or {}
                        msg = dict(choice.get("message", {}) or {})
                        if _cut_off(choice, msg, data.get("usage"), max_tokens):
                            if not last and _only_thought(msg, data.get("usage")):
                                # It used all its room thinking and wrote
                                # nothing (Dec 2026: a chord sheet, three
                                # times over). More room means more minutes
                                # of the same, so the backup answers.
                                log.warning("%s used its whole answer on thinking (%s tokens)", model, max_tokens)
                                return {"error": "The AI model spent its whole answer thinking and wrote nothing.",
                                        "_why": "it spent its whole answer thinking"}, 200, False
                            if max_tokens < LONG_ANSWER_TOKENS:
                                # The answer didn't fit (a whole chapter's edits
                                # can need ~5,000 tokens): once more, with room.
                                longer = dict(config, max_tokens=LONG_ANSWER_TOKENS)
                                again, again_status, again_timeout = await _call_one(
                                    messages, tools, longer, last, seconds=LONG_ANSWER_SECONDS)
                                if "error" not in again:
                                    return again, again_status, again_timeout
                            msg["_cut_off"] = True
                        # Token counts, for the "this reply used about ..." note.
                        # Removed before the message goes back to the model.
                        usage = data.get("usage")
                        msg["_usage"] = usage if isinstance(usage, dict) else {
                            "estimated": True,
                            "prompt_tokens": len(json.dumps(payload)) // 4,
                            "completion_tokens": len(str(msg.get("content") or "")) // 4,
                        }
                        return msg, 200, False
                    # Read error body for context
                    try:
                        body_text = (await resp.text())[:200]
                    except Exception:
                        body_text = ""
                    last_error = f"LLM API error {resp.status}: {body_text}"
                    if resp.status in (401, 403):
                        last_error = _key_refused(resp.status)
                    # Only retry on retryable status codes
                    if resp.status not in RETRYABLE_STATUS:
                        return {"error": last_error}, status, False
                    # Otherwise, fall through to next retry
        except asyncio.TimeoutError:
            last_error = f"LLM request timed out ({seconds}s)"
            timed_out, status = True, None
            if not last:
                break  # a backup is waiting: don't sit through another timeout
        except aiohttp.ClientError as e:
            last_error = f"LLM connection error: {str(e)[:200]}"
            status = None
        except Exception as e:
            # Non-retryable exception (programmer error, not network)
            return {"error": f"LLM request failed: {str(e)[:200]}"}, None, False

    # All retries exhausted
    return {"error": last_error or "LLM request failed after retries"}, status, timed_out


LONG_ANSWER_TOKENS = 16384
LONG_ANSWER_SECONDS = 180  # four times the words don't fit in the usual minute


def _only_thought(msg: dict, usage) -> bool:
    """A cut-off answer that was all private reasoning."""
    if msg.get("tool_calls"):
        return False
    text = str(msg.get("content") or "")
    if text.strip() and not strip_reasoning(text):
        return True
    details = (usage or {}).get("completion_tokens_details") if isinstance(usage, dict) else None
    thought = (details or {}).get("reasoning_tokens") if isinstance(details, dict) else None
    written = usage.get("completion_tokens") if isinstance(usage, dict) else None
    return (not text.strip() and isinstance(thought, int) and isinstance(written, int)
            and thought >= written * 0.9 > 0)


def _cut_off(choice: dict, msg: dict, usage, max_tokens: int) -> bool:
    """True when the model ran out of room before finishing its answer.
    Some services say so (finish_reason "length"); others just send back
    nothing, having used (nearly) all the tokens allowed."""
    if choice.get("finish_reason") == "length":
        return True
    if msg.get("content") or msg.get("tool_calls"):
        return False
    written = (usage or {}).get("completion_tokens") if isinstance(usage, dict) else None
    return isinstance(written, int) and written >= max_tokens * 0.9


def parse_tool_call(message: dict) -> Optional[dict]:
    """Extract tool call from an LLM response message."""
    tool_calls = message.get("tool_calls", [])
    if not tool_calls:
        return None
    tc = tool_calls[0]
    name = tc.get("function", {}).get("name", "")
    args_str = tc.get("function", {}).get("arguments", "{}")
    try:
        args = json.loads(args_str)
    except json.JSONDecodeError:
        args = {}
    return {"id": tc.get("id", ""), "name": name, "args": args}


# The workbench tools that may ask first (core/tools/workbench.py keeps the list).
_workbench_edge_tools = ("workbench_project", "workbench_run", "workbench_install", "workbench_github_copy", "workbench_github_save",
                         "workbench_plan", "workbench_share",
                         "workbench_background")


async def _workbench_ask_first(tool: str, args: dict):
    from core.tools import workbench
    return await workbench.ask_first(tool, args)


def _apps_ask_first(args: dict):
    from core.tools import apps
    return apps.ask_first(args)


def _approval_hint(source: str, approval_id) -> str:
    """Where the person approves it, so the reply doesn't say "reply yes"
    (Nov 2026: it did, and a "yes" in the chat does nothing)."""
    if source in ("telegram", "slack", "whatsapp") and approval_id:
        return (f"It's waiting for their approval. They reply /approve {approval_id} to go ahead, "
                f"or /deny {approval_id}. A plain yes doesn't approve it.")
    return ("It's waiting for their approval at the top of FreeHand's page, under Approvals "
            "(Approve or Deny). A yes in the chat doesn't approve it.")


def _job_approval(description: str, tool: str, args: dict, source: str, caller_id: str) -> str:
    """Hold a job that will act on its own (or a change to what it does)
    for the person's approval, even at Full access. Approving it saves it
    (core/security.py re_execute_approval, run_job_tool)."""
    result = intercept_action(
        "oauth_access", description,
        {"tool": tool, "args": args, "source": source, "caller_id": caller_id},
        source, caller_id, force_confirm=True,
    )
    if not result.get("approval_id"):
        return json.dumps({"saved": False, "problem": (
            "FreeHand's permission level doesn't allow setting up jobs that work on their own. "
            "Reminders, to-do lists and checks still work.")})
    return json.dumps({
        "saved": False,
        "waiting_for_approval": True,
        "approval_id": result["approval_id"],
        "tell_the_person": ("A job that works on its own needs their OK before it's saved. "
                            + _approval_hint(source, result["approval_id"])),
    })


def run_job_tool(tool: str, args: dict, source: str, caller_id: str) -> dict:
    """An approved schedule_job or manage_jobs call, saved now, with where it
    was asked from (so the job still reports back to that chat)."""
    from core import manage_jobs, schedule_job
    if tool == schedule_job.TOOL:
        out = schedule_job.run_tool(args, source, caller_id)
    else:
        out = manage_jobs.run_tool(args, source, caller_id, "")
    return {"content": out}


def describe_action(tool: str, args: dict) -> str:
    """What an approval is for, in words the person can decide on: who an
    email goes to and what it says, what a post says. It used to say only
    "Tool call: send_email"."""
    args = args if isinstance(args, dict) else {}
    if tool == "send_email":
        return (f"Send an email to {args.get('to', '?')}\nSubject: {args.get('subject', '')}\n\n"
                f"{str(args.get('body', ''))[:1500]}")
    if tool == "reply_to_email":
        return (f"Reply to {args.get('about') or 'an email'}, in its conversation:\n\n"
                f"{str(args.get('body', ''))[:1500]}")
    if tool == "create_calendar_event":
        from core.tools.integrations import _local
        begins = _local(args.get("start", ""))
        when = f"{begins:%A %d %B %Y at %H:%M}" if begins else str(args.get("start", "?"))
        extra = "".join(f"\n{label}: {args[key]}" for key, label in
                        (("end", "Ends"), ("duration_minutes", "Minutes"), ("location", "Where"), ("attendees", "With"))
                        if args.get(key))
        return f"Add to your calendar: {args.get('title', '?')}\n{when}{extra}"
    if tool in ("post_to_facebook", "post_to_instagram"):
        where = "Facebook" if tool == "post_to_facebook" else "Instagram"
        text = args.get("content") or args.get("caption") or args.get("message") or ""
        return f"Post to {where}:\n\n{str(text)[:1500]}"
    if tool == "reply_to_comment":
        from core import comments
        return comments.describe_reply(args)
    shown = ", ".join(f"{k}: {str(v)[:200]}" for k, v in args.items() if v not in (None, ""))
    return f"Use {tool}" + (f" ({shown})" if shown else "")


# Browser tools that open a page: only pages on the internet, never files
# on this computer or its own services (core/tools/browser.py page_refusal).
PAGE_TOOLS = frozenset({
    "get_axtree", "extract_text", "take_screenshot", "navigate", "click", "fill",
    "get_validation_summary", "save_checkpoint", "restore_checkpoint",
})

# The work folder's tools (core/documents.py).
WORK_TOOLS = frozenset({
    "work_files", "work_delete", "document_outline", "document_check", "document_edit", "document_clean",
    "document_combine", "document_create", "document_fix_accessibility", "document_look",
    "document_save_pdf", "document_make_book", "document_picture",
})


GOING_ROUND = ("I'm going round in circles: I used up all my steps on the same work as last time. "
               "Saying \"go\" again won't help.")


def _mail_ask_first(args: dict):
    from core import mail_cleanup
    return mail_cleanup.ask_first(args)


def _work_delete(args: dict) -> dict:
    from core import documents
    action, file = str(args.get("action") or "bin"), str(args.get("file") or "")
    if action == "delete":
        r = documents.delete(file)
        return {**r, "tell_the_person": f"Deleted {r['file']}: it's in the \"{documents.BIN}\" folder, "
                                        "and can be brought back until the bin is emptied."}
    if action == "restore":
        r = documents.restore(file)
        return {**r, "tell_the_person": f"Brought back {r['file']}" + (
            ", with a new name because the old one was taken." if r["renamed"] else ".")}
    if action == "empty_bin":
        r = documents.empty_bin(file)
        return {**r, "tell_the_person": f"Removed for good: {', '.join(r['emptied'])}." if r["emptied"] else
                "The bin was already empty."}
    return documents.bin_list()


def work_delete_ask(args: dict):
    """Deleting a file, or emptying the bin, asks the person first, at every
    permission level: {"ask": words}, {"refuse": words}, or None."""
    from core import documents
    action, file = str(args.get("action") or "bin"), str(args.get("file") or "")
    try:
        if action == "delete":
            found = documents.resolve(file)
            rel = found.relative_to(documents.folder().resolve()) if found.is_absolute() else found
            return {"ask": (f"Delete {rel} from your work folder.\nIt goes into the \"{documents.BIN}\" folder "
                            "there, and can be brought back until the bin is emptied.")}
        if action == "empty_bin":
            names = documents.bin_list()["bin"]
            names = [documents._from_bin(file).relative_to(documents._bin()).as_posix()] if file else \
                [i["name"] for i in names]
            if not names:
                return {"refuse": "The \"Deleted by FreeHand\" folder is already empty."}
            shown = ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
            return {"ask": f"Empty the \"{documents.BIN}\" folder for good: {shown}.\nThis can't be undone."}
    except documents.Refused as e:
        return {"refuse": str(e)}
    return None


async def execute_tool(name: str, args: dict) -> dict:
    """Execute a tool by name with the given arguments."""
    try:
        if name in PAGE_TOOLS and (args.get("url") or name != "restore_checkpoint"):
            from core.tools.browser import page_refusal
            refused = await asyncio.to_thread(page_refusal, args.get("url", ""))
            if refused:
                return {"content": json.dumps({"error": "not_allowed", "tell_the_person": refused})}
        if name in ("read_docx", "read_xlsx", "read_pptx"):
            from core.tools.office import check_read_allowed
            denied = check_read_allowed(args.get("path", ""))
            if denied:
                return {"content": json.dumps({"error": denied})}
        if name == "read_docx":
            result = read_docx(args.get("path", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "write_docx":
            result = write_docx(args.get("path", ""), args.get("title", ""), args.get("content", []))
            return {"content": json.dumps(result, default=str)}
        elif name == "read_xlsx":
            result = read_xlsx(args.get("path", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "read_pptx":
            result = read_pptx(args.get("path", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "get_axtree":
            import asyncio as _asyncio
            result = await get_axtree(args.get("url", ""), mode=args.get("mode", "headless"))
            return {"content": json.dumps(result, default=str)}
        elif name == "extract_text":
            import asyncio as _asyncio
            result = await extract_text(args.get("url", ""), mode=args.get("mode", "headless"))
            return {"content": json.dumps(result, default=str)}
        elif name == "take_screenshot":
            import asyncio as _asyncio
            result = await screenshot(args.get("url", ""), mode=args.get("mode", "headless"), full_page=args.get("full_page", False))
            return {"content": json.dumps(result, default=str)}
        elif name == "read_email":
            from core.tools.integrations import slim_emails
            service = args.get("service", "google")
            result = await read_email(
                service=service,
                label=args.get("label", "default"),
                filter_query=args.get("filter", ""),
            )
            return {"content": json.dumps(slim_emails(service, result), default=str)}
        elif name == "open_email":
            from core.tools.integrations import open_email
            result = await open_email(service=args.get("service", "google"), label=args.get("label", "default"),
                                      message_id=str(args.get("id", "")))
            return {"content": json.dumps(result, default=str)}
        elif name == "reply_to_email":
            from core.tools.integrations import reply_to_email
            result = await reply_to_email(service=args.get("service", "google"), label=args.get("label", "default"),
                                          message_id=str(args.get("id", "")), body=args.get("body", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "save_email_draft":
            from core.tools.integrations import save_email_draft
            result = await save_email_draft(service=args.get("service", "google"), label=args.get("label", "default"),
                                            to=args.get("to", ""), subject=args.get("subject", ""),
                                            body=args.get("body", ""), reply_to_id=str(args.get("reply_to_id", "")))
            return {"content": json.dumps(result, default=str)}
        elif name in WORK_TOOLS:
            from core import documents
            try:
                if name == "work_files":
                    result = documents.list_files()
                elif name == "work_delete":
                    result = await asyncio.to_thread(_work_delete, args)
                elif name == "document_outline":
                    result = await asyncio.to_thread(documents.outline, str(args.get("file") or ""),
                                                     args.get("from_paragraph") or 0, str(args.get("show") or "text"))
                elif name == "document_check":
                    result = await asyncio.to_thread(documents.check, str(args.get("file") or ""))
                elif name == "document_edit":
                    result = await asyncio.to_thread(documents.edit, str(args.get("file") or ""),
                                                     args.get("changes") or [], str(args.get("output") or ""))
                elif name == "document_clean":
                    result = await asyncio.to_thread(
                        documents.clean, str(args.get("file") or ""), args.get("comments", True) is not False,
                        args.get("tracked_changes", True) is not False, args.get("bracket_notes", True) is not False,
                        args.get("also_remove") or [], bool(args.get("speaker_notes")), str(args.get("output") or ""))
                elif name == "document_combine":
                    result = await asyncio.to_thread(
                        documents.combine, list(args.get("files") or []), str(args.get("output") or ""),
                        str(args.get("title") or ""), bool(args.get("headings")), args.get("page_breaks", True) is not False)
                elif name == "document_create":
                    result = await asyncio.to_thread(
                        documents.create, str(args.get("output") or ""), str(args.get("markdown") or ""),
                        str(args.get("kind") or "word"), str(args.get("title") or ""))
                elif name == "document_look":
                    from core import doc_render
                    result = await doc_render.look(str(args.get("file") or ""), args.get("pages"),
                                                   str(args.get("question") or ""))
                elif name == "document_save_pdf":
                    from core import doc_render
                    result = await asyncio.to_thread(doc_render.save_pdf, str(args.get("file") or ""),
                                                     str(args.get("output") or ""))
                elif name == "document_make_book":
                    from core import doc_books
                    result = await asyncio.to_thread(doc_books.make_book, str(args.get("file") or ""),
                                                     args.get("formats"), str(args.get("title") or ""),
                                                     str(args.get("author") or ""))
                elif name == "document_picture":
                    from core import doc_images
                    result = await doc_images.add_picture(
                        str(args.get("prompt") or ""), str(args.get("picture") or ""), str(args.get("file") or ""),
                        args.get("after_paragraph"), args.get("slide"), str(args.get("alt_text") or ""),
                        str(args.get("aspect") or "16:9"), str(args.get("output") or ""),
                        args.get("replace_paragraph"), args.get("reference"), str(args.get("starts_with") or ""))
                else:
                    result = await documents.fix(str(args.get("file") or ""), str(args.get("title") or ""),
                                                 alt_text=args.get("alt_text", True) is not False,
                                                 output=str(args.get("output") or ""))
            except documents.Refused as e:
                result = {"error": str(e)}
            except Exception as e:  # a damaged or unusual file
                import logging
                logging.getLogger("freehand.documents").warning("%s failed: %s", name, e)
                result = {"error": f"FreeHand couldn't do that with this file: {str(e)[:150]}"}
            return {"content": json.dumps(result, default=str)}
        elif name == "walkthrough_report":
            from core import walkthroughs
            tasks = args.get("tasks") or []
            result = walkthroughs.start_report(str(args.get("recording") or ""), str(args.get("product") or ""),
                                               str(args.get("client") or ""), tasks,
                                               target=walkthroughs.request_target())
            return {"content": json.dumps(result, default=str)}
        elif name in ("read_text_file", "list_folder"):
            from core import folders
            result = (folders.read_text_file(args.get("path", "")) if name == "read_text_file"
                      else folders.list_folder(args.get("path", "")))
            return {"content": json.dumps(result, default=str)}
        elif name == "bring_in_new_memories":
            import asyncio as _asyncio
            from core import folders, people
            if people.current() != people.OWNER_ID:
                return {"content": json.dumps({"error": "Only the owner can bring in memories from other programs."})}
            try:
                result = await _asyncio.to_thread(folders.bring_in_new, str(args.get("source") or "all"))
            except ValueError as e:
                result = {"error": str(e)}
            return {"content": json.dumps(result, default=str)}
        elif name == "send_email":
            from core.tools.integrations import send_email
            result = await send_email(service=args.get("service", "google"), label=args.get("label", "default"),
                                      to=args.get("to", ""), subject=args.get("subject", ""), body=args.get("body", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "list_calendar_events":
            from core.tools.integrations import slim_events
            service = args.get("service", "google")
            result = await list_calendar_events(
                service=service,
                label=args.get("label", "default"),
                from_dt=args.get("from", ""),
                to_dt=args.get("to", ""),
            )
            return {"content": json.dumps(slim_events(service, result), default=str)}
        elif name == "create_calendar_event":
            from core.tools.integrations import create_calendar_event
            result = await create_calendar_event(
                service=args.get("service", "google"), label=args.get("label", "default"),
                title=args.get("title", ""), start=args.get("start", ""), end=args.get("end", ""),
                attendees=args.get("attendees"), location=args.get("location", ""),
                description=args.get("description", ""), duration_minutes=args.get("duration_minutes"))
            return {"content": json.dumps(result, default=str)}
        elif name == "read_sheets":
            result = await read_sheets(
                label=args.get("label", "default"),
                spreadsheet_id=args.get("spreadsheet_id", ""),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "read_sheet_range":
            result = await read_sheet_range(
                label=args.get("label", "default"),
                spreadsheet_id=args.get("spreadsheet_id", ""),
                range_str=args.get("range", ""),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "list_zoom_meetings":
            result = await list_zoom_meetings(
                label=args.get("label", "default"),
                page_size=args.get("page_size", 30),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "schedule_zoom_meeting":
            result = await schedule_zoom_meeting(
                label=args.get("label", "default"),
                title=args.get("title", ""),
                start_time=args.get("start_time", ""),
                duration=args.get("duration", 60),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "list_facebook_pages":
            result = await list_facebook_pages(label=args.get("label", "default"))
            return {"content": json.dumps(result, default=str)}
        elif name == "post_to_facebook":
            result = await post_to_facebook(
                label=args.get("label", "default"),
                page_id=args.get("page_id", ""),
                content=args.get("content", ""),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "list_instagram_accounts":
            result = await list_instagram_accounts(label=args.get("label", "default"))
            return {"content": json.dumps(result, default=str)}
        elif name == "post_to_instagram":
            result = await post_to_instagram(
                label=args.get("label", "default"),
                content=args.get("content", ""),
                media_url=args.get("media_url", ""),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "list_comments":
            from core import comments
            return {"content": json.dumps(await comments.list_comments(), default=str)}
        elif name == "reply_to_comment":
            from core import comments
            result = await comments.reply(args.get("comment_id", ""), args.get("text", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "web_search":
            from core.tools.web_search import web_search
            result = await web_search(args.get("query", ""), args.get("max_results", 5))
            return {"content": json.dumps(result, default=str)}
        elif name == "github_activity":
            from core.tools.github_read import github_activity
            result = await github_activity(args.get("repo", ""))
            return {"content": json.dumps(result, default=str)}
        elif name.startswith("workbench_"):
            from core.tools import workbench
            result = await workbench.use(name, args)
            return {"content": json.dumps(result, default=str)}
        elif name == "clean_up_email":
            from core import mail_cleanup
            result = await asyncio.to_thread(mail_cleanup.run_tool, args)
            return {"content": json.dumps(result, default=str)}
        elif name in ("app_actions", "app_do"):
            from core.tools import apps
            result = await apps.use(name, args)
            return {"content": json.dumps(result, default=str)}
        elif name == "list_connections":
            result = get_connections_summary()
            return {"content": json.dumps(result, default=str)}
        elif name == "search_memory":
            results = await asyncio.to_thread(
                search_memory, args.get("query", ""), args.get("limit", 5), True)
            return {"content": json.dumps(results, default=str)}
        elif name == "remember":
            result = await asyncio.to_thread(long_memory.retain, args.get("fact", ""), "Told to remember", True,
                                             bool(args.get("shared")))
            return {"content": json.dumps(result, default=str)}
        elif name == "forget_memory":
            result = await asyncio.to_thread(long_memory.forget_matching, args.get("description", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "use_skill":
            result = await asyncio.to_thread(skills.use, args.get("name", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "skill_outcome":
            result = await asyncio.to_thread(
                skills.record_outcome, args.get("name", ""), bool(args.get("worked")), args.get("note", ""))
            return {"content": json.dumps(result, default=str)}
        elif name == "save_skill":
            result = await asyncio.to_thread(
                skills.save, args.get("name", ""), args.get("description", ""), args.get("instructions", ""))
            return {"content": json.dumps(result, default=str)}

        # ── Browser v2 tools ───────────────────────────────────────────
        elif name == "navigate":
            result = await navigate(args.get("url", ""), mode=args.get("mode", "headless"))
            return {"content": json.dumps(result, default=str)}
        elif name == "click":
            result = await click(
                selector=args.get("selector", ""),
                url=args.get("url", ""),
                mode=args.get("mode", "headless"),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "fill":
            result = await fill(
                url=args.get("url", ""),
                selector=args.get("selector", ""),
                value=args.get("value", ""),
                mode=args.get("mode", "headless"),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "get_validation_summary":
            result = await get_validation_summary(
                args.get("url", ""), mode=args.get("mode", "headless")
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "start_request_capture":
            result = start_request_capture(url_pattern=args.get("url_pattern"))
            return {"content": json.dumps(result, default=str)}
        elif name == "get_captured_requests":
            result = get_captured_requests(limit=args.get("limit", 50))
            return {"content": json.dumps(result, default=str)}
        elif name == "stop_request_capture":
            result = stop_request_capture()
            return {"content": json.dumps(result, default=str)}
        elif name == "save_checkpoint":
            result = await save_checkpoint(
                name=args.get("name", ""),
                url=args.get("url", ""),
                mode=args.get("mode", "headless"),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "restore_checkpoint":
            result = await restore_checkpoint(
                name=args.get("name", ""),
                url=args.get("url"),
                mode=args.get("mode", "headless"),
            )
            return {"content": json.dumps(result, default=str)}
        elif name == "list_checkpoints":
            result = list_checkpoints()
            return {"content": json.dumps(result, default=str)}
        elif name == "delete_checkpoint":
            result = delete_checkpoint(name=args.get("name", ""))
            return {"content": json.dumps(result, default=str)}
        # ── Round 11: dynamic OC tool dispatch ────────────────
        # Routes any tool name starting with 'oc_' to the registry's
        # dynamic dispatch. Static tools (read_docx, navigate, etc.)
        # keep their explicit branches above. Round 14 dropped the
        # static GitHub tools — GitHub now goes through the OC path
        # (oc_github_default_* tools).
        if name.startswith("oc_"):
            from core.tools import dispatch as _oc_dispatch
            # In a thread: reading someone's mail can take seconds, and
            # nobody else should wait for it.
            oc_result = await asyncio.to_thread(_oc_dispatch.dispatch_oc_tool, name, args)
            if oc_result.get("ok"):
                return {"content": oc_result["content"]}
            # Error envelope — surface as the dispatch contract expects.
            err = oc_result.get("error", {})
            return {
                "content": json.dumps({
                    "error": err.get("code", "oc_error"),
                    "message": err.get("message", "OC call failed"),
                }, default=str)
            }
        if name.startswith("co_"):
            from core.tools.composio_dispatch import dispatch_composio_tool
            composio_result = await dispatch_composio_tool(name, args)
            if composio_result.get("ok"):
                return {"content": composio_result["content"]}
            err = composio_result.get("error", {})
            return {
                "content": json.dumps({
                    "error": err.get("code", "composio_error"),
                    "message": err.get("message", "Composio call failed"),
                }, default=str)
            }
        else:
            return {"content": json.dumps({"error": f"Unknown tool: {name}"})}
    except Exception as e:
        return {"content": json.dumps({"error": str(e)})}


def _usable_tools() -> list:
    """Every tool, without the ones for accounts this person may not use."""
    from core import accounts
    return accounts.usable_tools(list_available_tools())


async def run_agent(command: str, max_turns: int = 5, source: str = "", caller_id: str = "",
                    job: bool = False, member: Optional[dict] = None,
                    person: Optional[str] = None) -> dict:
    """Run the agent loop: call LLM, execute tools, return final response.

    ``job=True`` is a scheduled job (core/scheduler.py): short instructions
    (build_job_prompt), no chat history, a few memories, only the tools the
    job's words call for, and nothing that needs someone there (questions,
    the computer Helper, more jobs). The run isn't kept in the chat history.

    ``member`` is a team member (core/team.py): its own instructions inside
    FreeHand's rules, only its tools, its model and limits. A message that
    starts with a team member's name ("Thandi, draft a post") goes to them.

    Everything this run stores (chat history, tasks, approvals, memories)
    is tagged with whose message it is (core/people.py). The gateways only
    let known people in, so an unknown caller here is the owner (console,
    CLI, tests). ``person`` says whose it is directly: a scheduled job is
    its maker's, and a chat message is its sender's (in a group, the chat
    isn't the person)."""
    from core import people, walkthroughs
    token = people.set_current(person or people.person_for(source, caller_id) or people.OWNER_ID)
    asked_from = walkthroughs.set_request(source, caller_id)
    try:
        # Walkthrough start, notes and stop: plain code, no AI (core/walkthroughs.py).
        quick = walkthroughs.quick_command(command) if not job and member is None else None
        if quick:
            return {"text": quick, "tools_used": [], "error": None}
        # "New chat": plain code, no AI (core/conversation.py).
        if not job and member is None and conversation.is_new_chat(command):
            conversation.start_fresh(conversation.conversation_key(source, caller_id))
            return {"text": conversation.FRESH_WORDS, "tools_used": [], "error": None, "new_chat": True}
        # Their monthly limit on AI (core/ai_use.py): over it, no AI call.
        from core import ai_use, children
        over = children.refusal(job=job) or ai_use.refusal()  # a child's quiet hours and daily limit too
        if over:
            return {"text": over, "tools_used": [], "error": None, "over_limit": True}
        if not job:
            children.count_message()
        if member is None and not job:
            from core import team
            member, command = team.addressed(command)
        try:
            if member is not None:
                result = await _run_member(command, source, caller_id, job, member)
            else:
                result = await _run_agent(command, max_turns, source, caller_id, job)
        except Exception:
            if not job:
                key = conversation.conversation_key(source, caller_id)
                _remember_failure(f"{key}|team:{member['id']}" if member else key, command, "FreeHand hit a problem")
            raise
        ai_use.count(result.get("usage"))
        # A child: today's AI allowance, and what their parents chose to see.
        children.count_ai(result.get("usage"))
        children.record(command, result)
        return result
    finally:
        walkthroughs._request.reset(asked_from)
        people.reset(token)


# The memories that matter most for a message (Hindsight ranks them). Was 15:
# the first 8 carry nearly all the use, at about half the tokens.
MEMORIES_SENT = 8


async def _run_member(command: str, source: str, caller_id: str, job: bool, member: dict,
                      delegated: bool = False) -> dict:
    """A team member's turn: checks first (paused, over its limit), then the
    loop with its setup, then the run counted and logged under its name."""
    from core import team
    name = member["name"]
    if member.get("paused"):
        return {"text": f"{name} is paused. You can resume them under My team members.",
                "tools_used": [], "error": None, "team_member": name}
    over = team.over_limit(member)
    if over:
        return {"text": over, "tools_used": [], "error": None, "team_member": name}
    result = await _run_agent(command, int(member.get("steps") or team.DEFAULT_STEPS), source, caller_id,
                              job, member=member, delegated=delegated)
    try:
        team.record(member, command, result)
    except OSError:
        pass  # the log is a convenience; the reply matters more
    result["team_member"] = name
    if result.get("text"):
        result["text"] = f"{name}: {result['text']}"
    return result


async def _run_agent(command: str, max_turns: int, source: str, caller_id: str, job: bool = False,
                     member: Optional[dict] = None, delegated: bool = False) -> dict:
    """One message, answered. "approvals" in the result: the ids of what it
    asked the person's yes for, so the page can say when that's answered."""
    from core import security
    asked, token = security.watch_approvals()
    try:
        result = await _answer(command, max_turns, source, caller_id, job, member, delegated, asked)
    finally:
        security.stop_watching(token)
    if asked:
        result["approvals"] = list(asked)
    return result


async def _answer(command: str, max_turns: int, source: str, caller_id: str, job: bool,
                  member: Optional[dict], delegated: bool, asked_for: list) -> dict:
    tier = get_current_tier()
    from core import tool_selection
    from core.agent_config import get_llm_config, build_job_prompt
    # A scheduled job is always lean: only the tools its words call for.
    lean = job or tool_selection.lean_mode(get_llm_config())
    if member:
        from core import team
        system_prompt = team.prompt(member, scheduled=job, delegated=delegated)
        model_cfg = team.model_config(member)
    else:
        # In a thread: it asks OpenConnector which accounts there are.
        system_prompt = (await asyncio.to_thread(build_job_prompt) if job else
                         await asyncio.to_thread(build_system_prompt, lean=lean, query=command))
        model_cfg = None

    # A child: guidance for their age, for them only (core/children.py).
    from core import children as _children
    system_prompt += _children.guidance()
    # Their voice pack: how FreeHand sounds, inside its rules (core/brush_strokes.py).
    if not member:
        from core import brush_strokes as _brush_strokes
        system_prompt += _brush_strokes.voice_prompt()

    # Memory (Nov 2026). Long-term: the few facts that matter for this
    # message, from Hindsight. Short-term: the last few exchanges in this
    # conversation, so follow-ups like "and tomorrow?" make sense. Either
    # one being unavailable just means less context, never a failed chat.
    conv_key = conversation.conversation_key(source, caller_id)
    if member:
        conv_key += "|team:" + member["id"]  # its own short chat with the person
    # A team member sees memories only if the person allowed it.
    remembered = ([] if member and not member.get("memories")
                  else await asyncio.to_thread(long_memory.recall, command))
    if remembered:
        system_prompt += (
            "\n## What you remember about the user\n"
            "Use these when they help; don't recite them unprompted.\n"
            + "\n".join(f"- {line}" for line in remembered[:5 if lean or member else MEMORIES_SENT])
            + "\n"
        )

    # Handed work by FreeHand, a team member gets just the request.
    # The last two exchanges are enough for a small model.
    history = ([] if job or delegated else conversation.history(conv_key, exchanges=2) if lean or member
               else conversation.history(conv_key))
    messages = [
        {"role": "system", "content": system_prompt},
        *history,
        {"role": "user", "content": command},
    ]

    # Economy (Nov 2026): only the tools this message needs, plus
    # load_tools for the rest (core/tool_selection.py). The last few user
    # messages count too, so "and post it there" still finds Facebook, and
    # "Go ahead" two messages after asking for pictures still has them.
    earlier = [m["content"] for m in history if m.get("role") == "user"][-3:]
    # Only a short follow-up borrows them (core/tool_selection.py).
    earlier = tool_selection.about(command, earlier)[1:]
    from core import ask_user, helper_hub, schedule_job
    from core.scheduler import DUE_PREFIX
    if member:
        # Only its own tools: no load_tools, scheduling, Helper or other team members.
        from core import team
        allowed = set(team.tool_names(member))
        # select() and wanted_groups() ask OpenConnector which apps there are,
        # so they run in threads.
        tools, tool_state = await asyncio.to_thread(
            tool_selection.select,
            [s for s in _usable_tools() if s["function"]["name"] in allowed], [command], lean=False)
    else:
        allowed = None
        # A document job under way ("Go ahead", "Make the changes") keeps
        # the work tools, whatever words the message uses.
        from core import work_notes
        working = work_notes.groups_under_way(history)
        tools, tool_state = await asyncio.to_thread(
            tool_selection.select, _usable_tools(), [command, *earlier], lean=lean,
            by_topic=tool_selection.tools_by_topic(get_llm_config()), also=working)
    if not job and not delegated:
        tools = [*tools, ask_user.schema()]
    # Coding in the workbench: the same good way of working for every model
    # (core/tools/workbench.py, stage 6), and a mark to tell what this
    # request changed without proving it.
    workbench_mark = None
    if any(t["function"]["name"].startswith("workbench_") for t in tools):
        from core.tools import workbench as _workbench
        from core import people as _wb_people
        messages[0]["content"] += _workbench.way_of_working(
            _wb_people.current(), (model_cfg or get_llm_config()).get("model", ""))
        workbench_mark = _workbench.change_mark()
    elif not job and not member and "workbench" in await asyncio.to_thread(
            tool_selection.wanted_groups, [command, *earlier]):
        # Coding words with the workbench off: say how to switch it on,
        # rather than "I can't" or a workaround.
        from core.tools import workbench as _workbench
        messages[0]["content"] += _workbench.off_note()
    proof_asked = False
    # A child: telling their parents when FreeHand is worried (core/children.py).
    if not job and not member and _children.is_child():
        tools.append(_children.alert_schema())
    # The main FreeHand can hand work to a team member (core/team.py). Team
    # members can't, so it only ever goes one level down.
    from core import team as _team
    ask_team = None if (member or job) else _team.ask_schema(_team.members())
    if ask_team:
        tools.append(ask_team)
    # Reminders and scheduled jobs, when the message is about a time. Not
    # while a scheduled job is itself running, so a job can't make more jobs.
    if schedule_job.wanted([command, *earlier]) and not job and not member and not command.startswith(DUE_PREFIX):
        tools.append(schedule_job.schema())
    # Stopping and changing jobs from the chat (core/manage_jobs.py), when
    # the person has jobs and the message is about them.
    from core import manage_jobs
    if not job and not member and manage_jobs.wanted([command, *earlier]):
        tools.append(manage_jobs.schema())
    # The user's own computer, through the FreeHand Helper: only while one
    # is connected, and only when the message is about the computer (and
    # someone is there to approve it, so not in a scheduled job).
    computer = helper_hub.device_now()
    if computer and not job and not member:
        if helper_hub.wanted([command, *earlier]):
            tools.extend(helper_hub.offered(computer, helper_hub.schemas()))
        if helper_hub.wanted_change([command, *earlier]):
            tools.extend(helper_hub.offered(computer, helper_hub.change_schemas()))
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0, "estimated": False}

    def count(resp: dict) -> None:
        u = resp.pop("_usage", None)
        if isinstance(u, dict):
            usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
            usage["calls"] += 1
            usage["estimated"] = usage["estimated"] or bool(u.get("estimated"))
            from core import progress as _progress
            _progress.note_use(usage)  # the cost of the job, shown while it works

    final_response = {"text": "", "tools_used": [], "error": None}
    work_log: List[str] = []  # what the document tools did, kept with the turn (core/work_notes.py)
    app_log: List[dict] = []  # and what was done in connected apps and email
    switched = None  # set when a backup model answered instead of the main one

    # ── Loop-safety: track recent tool calls to detect infinite retries ──
    # If the LLM keeps calling the same tool with the same args, break early.
    # Cap: 2 consecutive identical calls ⇒ likely stuck; 3 ⇒ break with explanation.
    recent_call_keys: List[str] = []
    DUPLICATE_BREAK_THRESHOLD = 3
    last_tool_call_key: Optional[str] = None
    # Web pages after reading the person's documents or email ask first
    # (core/page_guard.py): has this request read any, and asked already?
    read_private = False
    asked_pages: Optional[dict] = None

    # H3 fix: cap tool result size sent to the LLM. A single `read_sheets`
    # returning 5000 rows would blow context on the next turn. 8K chars is
    # generous enough for most tool results while keeping context manageable.
    TOOL_RESULT_LLM_CAP = 8000
    # A part of a document (core/documents.py PART_CHARS) comes whole:
    # cut at 8,000 it was read again in five pieces, five steps.
    WORK_RESULT_LLM_CAP = 40000

    # N6 fix: source-aware write authorisation. Tools like `write_docx` are
    # dangerous when triggered from a remote gateway. We restrict 'web' and
    # 'cli' to the full tier system, but require explicit confirmation for
    # write tools triggered from remote gateways when tier is FULL_ACCESS.
    # This doesn't replace the tier system — it layers on top.
    # REMOTE_SOURCES is imported from core.security (single source of truth,
    # also used by re_execute_approval for its source-gating).
    is_remote_source = source in REMOTE_SOURCES

    work_turns = 0
    loads = 0
    cut_offs = 0
    from core import progress
    progress.say("Thinking about your message")
    while work_turns < max_turns:
        if progress.stop_asked():
            # The person pressed Stop: no more AI calls. The reply is the steps
            # done so far, in plain words, so stopping costs nothing more.
            done = [s for s in progress.steps_so_far() if s != "Thinking about your message"]
            final_response["text"] = "Stopped, as you asked." + (
                " What I'd done:\n" + "\n".join(f"- {s}" for s in done) if done else " I hadn't done anything yet.")
            break
        llm_resp = await call_llm(messages, tools=tools, config=model_cfg)
        count(llm_resp)
        if "_switched" in llm_resp:
            # Keep FreeHand's marker out of what goes back to the model.
            switched = llm_resp.pop("_switched")
            progress.say("Your main AI model didn't answer, so a backup is answering")

        if "error" in llm_resp:
            final_response["error"] = llm_resp["error"]
            break

        if llm_resp.pop("_cut_off", False) and cut_offs < 2:
            # Even with more room the answer didn't fit: ask for it in
            # smaller pieces rather than taking the empty answer as the end.
            cut_offs += 1
            work_turns += 1
            progress.say("The answer was too long, so FreeHand is doing it in smaller parts")
            messages.append({"role": "user", "content": (
                "Your last answer was too long and got cut off, so nothing happened. Do it in smaller "
                "pieces: for document edits, at most about 15 changes per document_edit call, each on "
                "the newest saved copy. Don't explain, just carry on.")})
            continue

        tool_call = parse_tool_call(llm_resp)
        if not tool_call:
            # Changed something in the workbench but nothing ran and worked
            # since? Once, before the answer, ask for the proof (stage 6).
            if workbench_mark is not None and not proof_asked and not progress.stop_asked():
                from core.tools import workbench as _workbench
                from core import people as _wb_people
                unproven = _workbench.unproven_since(_wb_people.current(), workbench_mark)
                if unproven:
                    proof_asked = True
                    work_turns += 1
                    max_turns = max(max_turns, work_turns + 3)
                    progress.say("Checking the changes work before answering")
                    messages.append({"role": "assistant", "content": llm_resp.get("content", "") or ""})
                    messages.append({"role": "user", "content": _workbench.PROVE_NUDGE.format(
                        what=", ".join(unproven))})
                    continue
            # No tool call — this is the final response
            final_response["text"] = strip_reasoning(llm_resp.get("content", "") or "")
            break

        # The model may ask for several tools at once, but FreeHand runs one
        # per turn. Keep only that one in the history: a request without a
        # matching result is rejected by stricter providers (MiniMax: "tool
        # call and result not match"). The model can ask again next turn.
        calls = llm_resp.get("tool_calls") or []
        if len(calls) > 1:
            llm_resp = {**llm_resp, "tool_calls": [c for c in calls if c.get("id") == tool_call["id"]][:1] or calls[:1]}

        # Execute the tool
        tool_name = tool_call["name"]
        tool_args = tool_call["args"]
        progress.say(progress.describe_tool(tool_name, tool_args))

        if tool_name == ask_user.ASK_USER:
            # Not a real tool either: the questions are the reply, and the
            # turn ends here. The user's answer arrives as the next message.
            asked = ask_user.clean(tool_args)
            if asked:
                final_response["text"] = ask_user.as_text(asked)
                final_response["questions"] = asked
                final_response["tools_used"].append({"name": tool_name, "args": tool_args, "result": "asked"})
                break
            work_turns += 1
            messages.append(llm_resp)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": ask_user.refusal()})
            continue

        if ask_team and tool_name == _team.ASK:
            who = _team.get(str((tool_args or {}).get("name") or ""))
            request = str((tool_args or {}).get("request") or "").strip()
            if not who or who.get("paused") or not request:
                out = json.dumps({"error": "That isn't one of the person's team members who is working now, "
                                           "or there was no request."})
            else:
                done = await _run_member(request, source, caller_id, False, who, delegated=True)
                # What the team member used counts in this reply's total too.
                du = done.get("usage") or {}
                usage["prompt_tokens"] += int(du.get("prompt_tokens") or 0)
                usage["completion_tokens"] += int(du.get("completion_tokens") or 0)
                usage["calls"] += int(du.get("calls") or 0)
                reply = (done.get("text") or done.get("error") or "")
                if reply.startswith(who["name"] + ": "):
                    reply = reply[len(who["name"]) + 2:]
                out = json.dumps({
                    "team_member": who["name"],
                    "reply": reply[:_team.MAX_REPLY],
                    "tools_they_used": [x.get("name") for x in done.get("tools_used") or []],
                })
            messages.append(llm_resp)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": out})
            final_response["tools_used"].append({"name": tool_name, "args": tool_args, "result": out[:200]})
            continue

        if tool_name == _children.ALERT_TOOL and not job and not member:
            # A child's FreeHand is worried (core/children.py): it's only
            # offered to a child, and raise_alert checks that again.
            out = json.dumps(await _children.raise_alert(tool_args.get("worry", ""), tool_args.get("about_a_parent")))
            messages.append(llm_resp)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": out})
            final_response["tools_used"].append({"name": tool_name, "args": tool_args, "result": out[:200]})
            continue

        if tool_name == manage_jobs.TOOL and not job and not member:
            asking = await asyncio.to_thread(manage_jobs.change_needs_approval, tool_args)
            try:
                if asking:
                    out = _job_approval(asking, tool_name, tool_args, source, caller_id)
                else:
                    out = await asyncio.to_thread(manage_jobs.run_tool, tool_args, source, caller_id, command)
            except Exception as e:
                out = json.dumps({"problem": f"That couldn't be done: {str(e)[:150]}"})
            messages.append(llm_resp)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": out})
            final_response["tools_used"].append({"name": tool_name, "args": tool_args, "result": out[:200]})
            continue

        if tool_name == schedule_job.TOOL:
            # Reminders, to-do lists and checks save straight away. An AI job
            # asks first (it acts on its words every time it runs), and a
            # running job or a team member can't make jobs at all, even if
            # the model calls the tool without being offered it.
            try:
                if job or member:
                    out = json.dumps({"saved": False, "problem": "Scheduled jobs and team members can't set up jobs."})
                elif schedule_job.uses_tools(tool_args):
                    out = _job_approval(schedule_job.approval_text(tool_args), tool_name, tool_args,
                                        source, caller_id)
                else:
                    out = await asyncio.to_thread(schedule_job.run_tool, tool_args, source, caller_id)
            except Exception as e:
                out = json.dumps({"saved": False, "problem": f"The job couldn't be saved: {str(e)[:150]}"})
            messages.append(llm_resp)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": out})
            final_response["tools_used"].append({"name": tool_name, "args": tool_args, "result": out[:200]})
            continue

        if tool_name == tool_selection.LOAD_TOOLS and loads < 3:
            # Not a real tool: add a group of tools, and don't count the turn.
            loads += 1
            tools, note = tool_selection.add_group(tools, tool_state, str((tool_args or {}).get("group", "")))
            messages.append(llm_resp)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": note})
            continue
        work_turns += 1
        if tool_name in WORK_TOOLS:
            # A long document takes many steps (read a part, edit, check),
            # and a job often goes on to other things (Dec 2026: tidy, find
            # three links, add them, publish ran out at 15), so up to 20.
            max_turns = max(max_turns, 20)
        if tool_name in ("app_actions", "app_do"):
            # Look up what the app can do, what the action needs, then do it.
            max_turns = max(max_turns, 12)
        if tool_name.startswith("workbench_"):
            # Coding well is look, change, run, fix, run again: five steps
            # cut it off before the proof (stage 6). The cost shows while it
            # works, and Stop is there.
            max_turns = max(max_turns, 25)

        # ── Detect stuck loops: same tool + same args called repeatedly ──
        call_key = f"{tool_name}|{json.dumps(tool_args, sort_keys=True)}"
        if call_key == last_tool_call_key:
            recent_call_keys.append(call_key)
        else:
            recent_call_keys = [call_key]
            last_tool_call_key = call_key

        if len(recent_call_keys) >= DUPLICATE_BREAK_THRESHOLD:
            final_response["error"] = (
                f"Agent loop detected: '{tool_name}' called {DUPLICATE_BREAK_THRESHOLD} times "
                f"with identical arguments. Aborting to avoid wasted tokens."
            )
            break

        if tool_name in helper_hub.TOOLS:
            # Work on the computer takes more steps (open, look, type,
            # check), each approved on the PC, so allow up to 10.
            max_turns = max(max_turns, 10)
            # The Helper asks the person on their PC itself, so no
            # approval here. A screenshot comes back as an image for the
            # model to look at.
            try:
                out = await helper_hub.run_tool(tool_name, tool_args)
            except Exception as e:  # a bad answer must not crash the whole reply
                out = {"content": json.dumps({"error": f"The Helper's answer couldn't be read: {str(e)[:150]}"})}
            messages.append(llm_resp)
            messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": out["content"]})
            if out.get("image"):
                messages.append({"role": "user", "content": [
                    {"type": "text", "text": "Here is the screenshot from my computer."},
                    {"type": "image_url", "image_url": {"url": out["image"]}},
                ]})
            final_response["tools_used"].append({"name": tool_name, "args": tool_args,
                                                 "result": out["content"][:200]})
            continue

        if tool_name == "use_skill" and tool_state:
            # After using a skill, FreeHand may need to say how it went.
            tools, _ = tool_selection.add_group(tools, tool_state, "skill_care")

        # ── Permission check via central registry (C2 fix) ──────────────
        # Unknown tools are treated as 'unknown' permission — fail closed,
        # requiring approval rather than silently bypassing the check.
        from core.agent_config import get_tool_permission
        permission = get_tool_permission(tool_name)
        if page_guard.is_private_read(tool_name):
            read_private = True

        # Someone else's account (core/accounts.py): refused before anyone
        # is asked to approve it, whatever the permission level.
        # And what a member may ask for at all (core/member_limits.py).
        from core import accounts, member_limits
        account_refusal = accounts.tool_refusal(tool_name, tool_args) or member_limits.refusal(tool_name, tool_args)

        page_url = str((tool_args or {}).get("url") or "") if tool_name in PAGE_TOOLS else ""
        if account_refusal:
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(
                {"error": "not_allowed", "tell_the_person": account_refusal})}
        elif (tool_name in PAGE_TOOLS and read_private
              and page_guard.needs_ok(page_url, command, source, caller_id)):
            # Once per request: the first page asks, the rest say the same.
            if asked_pages is None:
                result = intercept_action(
                    "oauth_access", page_guard.describe(page_url),
                    {"tool": page_guard.TOOL, "args": {"first": page_guard.host_of(page_url)},
                     "source": source, "caller_id": caller_id},
                    source, caller_id, force_confirm=True,
                )
                asked_pages = {
                    "error": "needs_ok",
                    "approval_id": result.get("approval_id"),
                    "tell_the_person": page_guard.waiting(page_url, _approval_hint(source, result.get("approval_id")))
                    if result.get("approval_id") else
                    "FreeHand's permission level doesn't allow opening web pages after reading documents or email.",
                }
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(asked_pages)}
        elif (tool_name == "clean_up_email" and (allowed is None or tool_name in allowed)
              and (edge := await asyncio.to_thread(_mail_ask_first, tool_args))):
            # Moving emails to Trash asks, at every permission level, about
            # a list FreeHand made itself (core/mail_cleanup.py).
            if edge.get("refuse"):
                content = {"error": "not_done", "tell_the_person": edge["refuse"]}
            else:
                result = intercept_action(
                    "oauth_access", edge["ask"],
                    {"tool": tool_name, "args": edge["args"], "source": source, "caller_id": caller_id},
                    source, caller_id, force_confirm=True,
                )
                content = {
                    "error": "Waiting for the person's approval.",
                    "approval_id": result.get("approval_id"),
                    "asked": edge["ask"],
                    "tell_the_person": _approval_hint(source, result.get("approval_id"))
                    if result.get("approval_id") else
                    "FreeHand's permission level doesn't allow moving emails.",
                }
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(content)}
        elif member_limits.needs_owner_approval(tool_name, tool_args) or _children.needs_parent(tool_name):
            # A member's change on a shared account: the owner approves it,
            # at any permission level, and the member can't approve it. A
            # child's step that reaches outside: a parent approves it.
            child = _children.needs_parent(tool_name)
            payload = {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id,
                       member_limits.NEEDS_OWNER: True}
            if child:
                from core import people as _people
                payload["parents"] = _children.parents_of(_people.current())
            result = intercept_action(
                "oauth_access", describe_action(tool_name, tool_args), payload,
                source, caller_id, force_confirm=True,
            )
            if child and result.get("approval_id"):
                # On each parent's console and phone (core/children.py).
                await _children.ask_parents(result["approval_id"], describe_action(tool_name, tool_args))
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps({
                "error": f"Waiting for {'a parent' if child else 'the owner'}'s approval for {tool_name}.",
                "approval_id": result.get("approval_id"),
                "tell_the_person": _children.waiting_message() if child else member_limits.waiting_message(),
            })}
        elif allowed is not None and tool_name not in allowed:
            # A team member asked for a tool it wasn't given.
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(
                {"error": f"{tool_name} isn't one of {member['name']}'s tools."})}
        elif tool_name == "work_delete" and (edge := await asyncio.to_thread(work_delete_ask, tool_args)):
            # Deleting from the work folder (into its bin) or emptying the
            # bin asks, at every permission level, saying what goes.
            if edge.get("refuse"):
                content = {"error": "not_allowed", "tell_the_person": edge["refuse"]}
            else:
                result = intercept_action(
                    "oauth_access", edge["ask"],
                    {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id},
                    source, caller_id, force_confirm=True,
                )
                content = {
                    "error": "Waiting for the person's approval.",
                    "approval_id": result.get("approval_id"),
                    "tell_the_person": _approval_hint(source, result.get("approval_id"))
                    if result.get("approval_id") else
                    "FreeHand's permission level doesn't allow deleting files.",
                }
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(content)}
        elif tool_name == "reply_to_comment":
            # A public answer in the person's name to a stranger's words
            # (core/comments.py): asks at every permission level, showing
            # the comment as it came from Buffer.
            from core import comments
            refused = comments.reply_problem(tool_args)
            if refused:
                content = {"error": refused}
            else:
                result = intercept_action(
                    "oauth_access", describe_action(tool_name, tool_args),
                    {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id},
                    source, caller_id, force_confirm=True,
                )
                content = {
                    "error": "Waiting for the person's approval.",
                    "approval_id": result.get("approval_id"),
                    "tell_the_person": _approval_hint(source, result.get("approval_id"))
                    if result.get("approval_id") else
                    "FreeHand's permission level doesn't allow replying to comments.",
                }
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(content)}
        elif tool_name == "app_do" and (edge := await asyncio.to_thread(_apps_ask_first, tool_args)):
            # A connected app (core/tools/apps.py): writing or deleting asks,
            # at every permission level, saying what goes where.
            if edge.get("refuse"):
                content = {"error": "not_allowed", "tell_the_person": edge["refuse"]}
            else:
                result = intercept_action(
                    "oauth_access", edge["ask"],
                    {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id},
                    source, caller_id, force_confirm=True,
                )
                content = {
                    "error": "Waiting for the person's approval.",
                    "approval_id": result.get("approval_id"),
                    "tell_the_person": _approval_hint(source, result.get("approval_id"))
                    if result.get("approval_id") else
                    "FreeHand's permission level doesn't allow changing things in connected apps.",
                }
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(content)}
        elif tool_name in _workbench_edge_tools and (edge := await _workbench_ask_first(tool_name, tool_args)):
            # The workbench's edge (docs/design/coding.md): the internet,
            # packages (checked for malware first) and risky commands ask,
            # at every permission level.
            if edge.get("refuse"):
                content = {"error": "not_allowed", "tell_the_person": edge["refuse"]}
            else:
                result = intercept_action(
                    "oauth_access", edge["ask"],
                    {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id},
                    source, caller_id, force_confirm=True,
                )
                content = {
                    "error": f"Waiting for the person's approval for {tool_name}.",
                    "approval_id": result.get("approval_id"),
                    "tell_the_person": _approval_hint(source, result.get("approval_id"))
                    if result.get("approval_id") else
                    "FreeHand's permission level doesn't allow this in the workbench.",
                }
            tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps(content)}
        elif member and permission == "write":
            # A team member: "Ask me first" unless the person switched on
            # "Just do it" for this tool. Deleting always asks, and the
            # permission level's floor (Autonomous: no outside actions) holds.
            from core import team
            from core.tools import registry as _registry
            from core.tools import composio_registry as _composio_registry
            destructive = _registry.is_destructive_tool(tool_name) or _composio_registry.is_destructive_tool(tool_name)
            if team.may_just_do(member, tool_name) and not destructive and tier != PermissionTier.AUTONOMOUS:
                tool_result = await _run_tool(tool_name, tool_args)
                tool_result["role"] = "tool"
                tool_result["tool_call_id"] = tool_call["id"]
            else:
                result = intercept_action(
                    "oauth_access",
                    f"{member['name']} wants to: " + describe_action(tool_name, tool_args),
                    {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id,
                     "team_member": member["id"]},
                    source, caller_id, force_confirm=True,
                )
                tool_result = {"role": "tool", "tool_call_id": tool_call["id"], "content": json.dumps({
                    "error": f"Waiting for the person's approval for {tool_name}.",
                    "approval_id": result.get("approval_id"),
                    "tell_the_person": _approval_hint(source, result.get("approval_id")),
                })}
        elif permission == "write":
            # N6: tighten permission for remote sources.
            # Even at FULL_ACCESS, write tools from telegram/slack/whatsapp go
            # through the approval workflow unless explicitly exempted.
            effective_tier = tier
            if is_remote_source and tier == PermissionTier.FULL_ACCESS:
                # Demote write tools from remote sources to SEMI_AUTONOMOUS
                # behaviour for this single call. The tier setting in
                # settings.json is unchanged.
                effective_tier = PermissionTier.SEMI_AUTONOMOUS
            if effective_tier != PermissionTier.FULL_ACCESS:
                result = intercept_action(
                    "oauth_access",
                    describe_action(tool_name, tool_args),
                    {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id},
                    source,
                    caller_id,
                )
                if not result.get("allowed"):
                    tool_result = {
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "content": json.dumps({
                            "error": f"Approval required for {tool_name}",
                            "approval_id": result.get("approval_id"),
                            "tell_the_person": _approval_hint(source, result.get("approval_id")),
                        }),
                    }
                else:
                    tool_result = await _run_tool(tool_name, tool_args)
                    tool_result["role"] = "tool"
                    tool_result["tool_call_id"] = tool_call["id"]
            else:
                # 'effective_tier' is FULL_ACCESS (either real, or remote source
                # didn't apply because tier wasn't FULL_ACCESS).
                #
                # Round 15 slice 2 (foot-gun fix): destructive OC tools
                # (persisted risk == "destructive", e.g. github.delete_repo)
                # must STILL pause for an out-of-band approval even at
                # FULL_ACCESS, where every other external write auto-runs.
                # Non-destructive writes keep today's "just runs" behaviour.
                from core.tools import registry as _registry
                from core.tools import composio_registry as _composio_registry
                if _registry.is_destructive_tool(tool_name) or _composio_registry.is_destructive_tool(tool_name):
                    result = intercept_action(
                        "oauth_access",
                        f"Destructive tool call: {tool_name}",
                        {"tool": tool_name, "args": tool_args, "source": source, "caller_id": caller_id},
                        source,
                        caller_id,
                        force_confirm=True,
                    )
                    tool_result = {
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "content": json.dumps({
                            "error": f"Destructive approval required for {tool_name}",
                            "approval_id": result.get("approval_id"),
                            "tell_the_person": _approval_hint(source, result.get("approval_id")),
                        }),
                    }
                else:
                    tool_result = await _run_tool(tool_name, tool_args)
                    tool_result["role"] = "tool"
                    tool_result["tool_call_id"] = tool_call["id"]
        elif permission == "unknown":
            # Unknown tool — don't execute; tell the LLM the tool is not registered.
            tool_result = {
                "role": "tool",
                "tool_call_id": tool_call["id"],
                "content": json.dumps({
                    "error": (
                        f"Tool '{tool_name}' is not registered in the permission "
                        f"registry. Refusing to execute. Available tools are listed "
                        f"in the system prompt."
                    ),
                }),
            }
        else:
            # 'read' permission — execute freely (no tier check needed)
            tool_result = await _run_tool(tool_name, tool_args)
            tool_result["role"] = "tool"
            tool_result["tool_call_id"] = tool_call["id"]

        # H3 fix: cap the result sent back to the LLM. The full result is
        # kept in tools_used for the API response; only the LLM-bound copy
        # is truncated.
        llm_content = tool_result.get("content", "")
        # An email opened to be read whole comes whole, too (20,000 characters at most).
        cap = WORK_RESULT_LLM_CAP if tool_name in WORK_TOOLS or tool_name == "open_email" else TOOL_RESULT_LLM_CAP
        if isinstance(llm_content, str) and len(llm_content) > cap:
            truncated = (
                llm_content[:cap]
                + f"\n\n[... truncated at {cap} chars. "
                f"Full result available to the user via the tools_used list. ...]"
            )
            messages.append(llm_resp)
            messages.append({
                "role": "tool",
                "tool_call_id": tool_call["id"],
                "content": truncated,
            })
        else:
            messages.append(llm_resp)
            messages.append(tool_result)

        final_response["tools_used"].append({
            "name": tool_name,
            "args": tool_args,
            "result": tool_result.get("content", "")[:200],
        })
        if tool_name in WORK_TOOLS:
            from core import work_notes
            work_log.append(work_notes.line(tool_name, tool_args, tool_result.get("content", "")))
        else:
            from core import work_notes
            app_step = work_notes.app_step(tool_name, tool_args, tool_result.get("content", ""))
            if app_step:
                app_log.append(app_step)

    out_of_steps = False
    going_round = False
    nothing_yet = not final_response["text"] and not final_response["error"]
    if nothing_yet and (final_response["tools_used"] or not job):
        out_of_steps = bool(final_response["tools_used"])
        progress.say("Writing the reply")
        # The same work as last time, and out of steps again: say so, rather
        # than report and ask for another "go" (31 Dec 2026, seven times).
        from core import work_notes
        going_round = (out_of_steps and len(command.split()) <= tool_selection.FOLLOW_UP_WORDS
                       and work_notes.going_round(history, app_log))
        # Every turn went on tool calls (for example several searches), so
        # there was no reply - people got an empty message. Ask once more,
        # without tools, for an answer from what was found.
        messages.append({
            "role": "user",
            "content": ("Please answer me now from what you've found and done so far, without using more "
                        "tools. Don't mention tools or this message; if something isn't finished, say what's left."
                        + (" For document work that isn't finished, end with the exact changes still to make "
                           "(paragraph numbers and the new wording or style), so they can be made straight away "
                           "next time, without reading everything again." if work_log else "")
                        + (" Lists and ids you collected are not kept for the next message, so don't say they're "
                           "ready, and don't promise what you'll do next if they say go." if app_log else "")
                        + (" You did this same work last time too and ran out of steps again. Don't repeat your "
                           "last reply. In two or three sentences, say what stops you and one other way to do it."
                           if going_round else "")),
        })
        last = await call_llm(messages, config=model_cfg)
        count(last)
        if "_switched" in last:
            switched = last.pop("_switched")
        if "error" in last:
            final_response["error"] = last["error"]
        else:
            final_response["text"] = strip_reasoning(last.get("content", "") or "")
            if going_round and final_response["text"]:
                final_response["text"] = GOING_ROUND + "\n\n" + final_response["text"]

    note = ""
    from core import work_notes
    final_response["text"] = work_notes.strip(final_response["text"])
    if "/workbench-" in final_response["text"]:
        # A workbench link copied out wrongly is made right (core/tools/workbench.py).
        from core.tools import workbench as _workbench
        from core import people as _wb_people
        final_response["text"] = _workbench.fix_links(final_response["text"], _wb_people.current())
    if work_log:
        note = work_notes.note(work_log, out_of_steps)
    if app_log:
        note = "\n".join(n for n in (note, work_notes.app_note(app_log, out_of_steps)) if n)
    if final_response["text"] and not final_response["error"] and not job and not delegated:
        if member:
            # Its own short chat only, not long-term memory.
            from core import people
            conversation.add_turn(conv_key, command, final_response["text"], person=people.current(),
                                  approvals=asked_for, **({"work_note": note} if note else {}))
        else:
            _remember_turn(conv_key, command, final_response["text"], source,
                           **({"work_note": note} if note else {}),
                           **({"approvals": asked_for} if asked_for else {}))
    if not job and not delegated:
        if not final_response["text"] and not final_response["error"]:
            # Never nothing: the page used to say only that there was an answer.
            final_response["error"] = NO_ANSWER
        if final_response["error"]:
            log.warning("A message wasn't answered after %s AI calls: %s",
                        usage["calls"], str(final_response["error"])[:200])
            _remember_failure(conv_key, command, final_response["error"], note, asked_for)
    if usage["calls"]:
        final_response["usage"] = usage

    # Shown, not remembered: the note is added after the turn is saved.
    if switched and final_response["text"]:
        final_response["model_switch"] = switched
        note = _switch_note(switched)
        if note:
            final_response["text"] += "\n\n" + note
    return final_response


def _remember_failure(conv_key: str, command: str, reason, work_note: str = "", approvals=()) -> None:
    """Keep a request that failed in the chat, so "Did you do it?" gets an
    honest no (Dec 2026: FreeHand had no idea what "it" was). The chat only,
    not long-term memory."""
    from core import people
    conversation.add_turn(conv_key, command,
                          "(I didn't manage this, and the person got no answer. What went wrong: "
                          f"{str(reason)[:200]})", person=people.current(), work_note=work_note,
                          approvals=approvals)


def _remember_turn(conv_key: str, command: str, reply: str, source: str, work_note: str = "",
                   approvals=()) -> None:
    """Keep this exchange: in the conversation history now, and in long-term
    memory in the background (Hindsight extracts the facts worth keeping)."""
    from core import people
    conversation.add_turn(conv_key, command, reply, person=people.current(), work_note=work_note,
                          approvals=approvals)
    if long_memory.looks_secret(command) or long_memory.looks_secret(reply):
        return
    if source == "selftest":
        # Live checks of FreeHand itself must not end up in someone's memory.
        return
    text = f"User: {command}\nFreeHand: {reply}"
    try:
        task = asyncio.get_running_loop().create_task(
            asyncio.to_thread(long_memory.retain, text, f"chat via {source or 'web'}")
        )
    except RuntimeError:
        return
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _record_command(command: str) -> None:
    """Store a truncated, hashed record of a command in the memories table.

    N3: only the first 200 chars are persisted so secrets pasted into a
    command don't live in the DB indefinitely.
    """
    import hashlib
    import sqlite3
    from core import database
    cmd_truncated = command[:200]
    cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
    conn = sqlite3.connect(str(database.DB_PATH))
    try:
        conn.execute(
            "INSERT INTO memories (path, title, content) VALUES (?, ?, ?)",
            ("/agent/command", f"Command ({cmd_hash}): " + cmd_truncated[:50], cmd_truncated),
        )
        conn.commit()
    finally:
        conn.close()


async def run_command(command: str, source: str = "", caller_id: str = "",
                      person: Optional[str] = None) -> dict:
    """Record a command and run the agent on it.

    Single entry point shared by POST /api/agent/command and the chat
    gateways, so both behave identically.
    """
    _record_command(command)
    return await run_agent(command, source=source, caller_id=caller_id, person=person)


async def _run_tool(name: str, args: dict) -> dict:
    """Run a single tool and return the result as a dict with 'content'."""
    result = await execute_tool(name, args)
    return result
