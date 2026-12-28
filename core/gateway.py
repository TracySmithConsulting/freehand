import json
import os
import re
import hmac
import hashlib
import asyncio
import logging
import threading
import time
from pathlib import Path
from typing import Dict, Optional, List
from datetime import datetime, timezone

import aiohttp

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))
from core import agent_config
from core import database
from core import people
from core.security import get_current_tier, approve_from_remote, deny_from_remote
from core.memory import sync_vault_to_sqlite
from core.scheduler import process_scribble, create_task, append_scribble


log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent
VAULT_DIR = PROJECT_ROOT / "vault"
SCRIBBLE_PATH = VAULT_DIR / "00_Scribble.md"
# Must match the bridge's BRIDGE_PORT (freehand/bridge/.env, default 8765).
BRIDGE_PORT = int(os.environ.get("FREEHAND_BRIDGE_PORT", "8765"))
BRIDGE_DIR = PROJECT_ROOT / "freehand" / "bridge"


def _whatsapp_auth_dir() -> Path:
    """Where the bridge keeps the linked-device session (WHATSAPP_AUTH_DIR,
    else freehand/bridge/auth_info_baileys). The status check used to look
    in a non-existent top-level bridge/ folder and always said "not linked"."""
    custom = os.environ.get("WHATSAPP_AUTH_DIR", "").strip()
    return Path(custom) if custom else BRIDGE_DIR / "auth_info_baileys"


def _load_settings() -> dict:
    """Settings I/O delegates to agent_config so there is ONE patchable
    path (agent_config.SETTINGS_PATH) and tests can never miss a second
    re-derived copy of it."""
    return agent_config._load_settings()


def _save_settings(data: dict) -> None:
    agent_config._save_settings(data)


def _get_bridge_url() -> str:
    """Base URL of the WhatsApp bridge.

    FREEHAND_BRIDGE_URL overrides the default. It is needed when FreeHand
    runs in Docker and the bridge on the host: inside the container
    127.0.0.1 is the container itself (compose.yml sets
    http://host.docker.internal:8765).
    """
    custom = os.environ.get("FREEHAND_BRIDGE_URL", "").strip().rstrip("/")
    return custom or f"http://127.0.0.1:{BRIDGE_PORT}"


# Chat replies are capped just under Telegram's 4096-character message limit
# (Slack and WhatsApp allow more). This was 280, which cut off most agent
# answers mid-sentence.
CHAT_REPLY_MAX_CHARS = 4000


def _truncate(text: str, max_len: int = CHAT_REPLY_MAX_CHARS) -> str:
    if len(text) <= max_len:
        return text
    return text[:max_len - 3] + "..."


async def _send_to_bridge(path: str, json_data: dict = None) -> dict:
    """POST to the WhatsApp bridge, authenticated with settings.bridge_secret.

    The bridge rejects every request without the shared secret (it used to
    accept anything from anyone who could reach it).
    """
    secret = str(_load_settings().get("bridge_secret", "")).strip()
    if not secret:
        return {"error": "bridge_secret not configured - run `freehand gateway secret`"}
    url = _get_bridge_url() + path
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                json=json_data or {},
                headers={"X-Bridge-Secret": secret},
                timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                if resp.status >= 400 and "error" not in data:
                    data["error"] = f"Bridge returned HTTP {resp.status}"
                return data
    except Exception:
        return {"error": "Bridge unavailable"}


async def _whatsapp_send_message(jid: str, text: str) -> bool:
    """Send a WhatsApp message through the bridge."""
    resp = await _send_to_bridge("/reply", {"jid": jid, "text": _truncate(text)})
    if not resp.get("sent"):
        log.warning("WhatsApp reply not sent: %s", resp.get("error", "unknown"))
        return False
    return True


async def _telegram_send_message(chat_id: str, text: str, quiet: bool = False) -> bool:
    """Send a message via Telegram Bot API. ``quiet``: no sound on the
    person's phone (a walkthrough note, while they're recording)."""
    settings = _load_settings()
    bot_token = settings.get("telegram_bot_token", "").strip()
    if not bot_token:
        return False
    text = _truncate(text)
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        async with aiohttp.ClientSession() as session:
            # Agent replies often contain an unbalanced * or _ (file names,
            # snake_case), which makes Telegram reject Markdown with a 400 —
            # the reply used to vanish silently. Retry as plain text.
            for extra in ({"parse_mode": "Markdown"}, {}):
                async with session.post(
                    url,
                    json={"chat_id": chat_id, "text": text, **extra,
                          **({"disable_notification": True} if quiet else {})},
                    timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    if resp.status == 200:
                        return True
                    if resp.status != 400:
                        return False
            return False
    except Exception:
        return False


async def _slack_send_message(channel: str, text: str) -> bool:
    """Send a message via Slack Web API."""
    settings = _load_settings()
    bot_token = settings.get("slack_bot_token", "").strip()
    if not bot_token:
        return False
    text = _truncate(text)
    url = "https://slack.com/api/chat.postMessage"
    headers = {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json"}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                json={"channel": channel, "text": text},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                data = await resp.json()
                return data.get("ok", False)
    except Exception:
        return False


SLACK_MAX_CLOCK_SKEW_SECONDS = 300


def _verify_slack_signature(body: str, signature: str, timestamp: str) -> bool:
    """Verify a Slack request signature (Slack's v0 signing scheme).

    Fails closed: with no slack_signing_secret configured, every request is
    rejected (this used to return True, i.e. accept anything). The request
    timestamp must be within 5 minutes of now, as Slack recommends, so a
    captured request cannot be replayed later.
    """
    settings = _load_settings()
    signing_secret = settings.get("slack_signing_secret", "").strip()
    if not signing_secret or not signature or not timestamp:
        if not signing_secret:
            log.warning("slack_signing_secret not set — rejecting Slack webhook")
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > SLACK_MAX_CLOCK_SKEW_SECONDS:
        return False
    sig_base_string = f"v0:{timestamp}:{body}"
    my_signature = "v0=" + hmac.new(
        signing_secret.encode(), sig_base_string.encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(my_signature, signature)


# ── N12: per-channel allow_from check ────────────────────────────────────
# Each gateway has its own transport-level auth (Telegram bot token, Slack
# HMAC, WhatsApp bridge secret), but that only proves the *sender* is
# legitimate, not that the *user* is allowed to use FreeHand. allow_from
# is the second layer: a list of acceptable user identifiers per channel.
#
# Behaviour:
#   - If allow_from is unset OR empty → emit warning on first use,
#     deny the request. ("Closed by default" — Tracy's instinct.)
#   - If allow_from is a non-empty list → caller_id must be in the list.
#
# Settings keys:
#   settings["telegram_allow_from"]   = ["123456789", ...]   (chat_ids)
#   settings["slack_allow_from"]       = ["U0123ABC", ...]    (user_ids)
#   settings["whatsapp_allow_from"]    = ["+27821234567", ...] (phone JIDs)
#
# Settings keys (legacy, kept for backwards-compat):
#   settings["telegram_chat_whitelist"] = same role; if both set, the
#   union is allowed. New deployments should use allow_from.

def _whatsapp_identity(value) -> str:
    """Normalise a WhatsApp number or id for allow_from comparison.

    Phone-number ids ("27821234567@s.whatsapp.net", "27821234567:3@...",
    "+27 82 123 4567") become their digits. Other ids (e.g. "...@lid",
    which WhatsApp uses when it hides the number) are compared exactly.
    """
    s = str(value or "").strip()
    user, _, domain = s.partition("@")
    if domain in ("", "s.whatsapp.net", "c.us"):
        return re.sub(r"\D", "", user.split(":")[0])
    return s.lower()


def _check_allow_from(channel: str, caller_id: str) -> bool:
    """Return True if caller_id is allowed for the given channel.

    Reads `settings["{channel}_allow_from"]`. Also accepts the legacy
    `telegram_chat_whitelist` for backward compatibility.

    Logs a one-shot warning per (channel, process) if the list is empty.
    """
    settings = _load_settings()
    # The owner's {channel}_allow_from list (plus the legacy Telegram
    # whitelist) and every person's own links (core/people.py). WhatsApp
    # numbers are compared as digits: "+27 82 123 4567" and the bridge's
    # "27821234567@s.whatsapp.net" are the same person.
    from core import people
    allow = people.allowed_ids(channel, settings)
    caller_id = people.identity(channel, caller_id)

    if not allow:
        # Closed-by-default + warn
        key = f"_warned_allow_from_{channel}"
        if not getattr(_check_allow_from, key, False):
            print(
                f"[WARN] {channel}_allow_from not set in settings.json — "
                f"all incoming {channel} messages will be REJECTED. Add your "
                f"{channel} user ID (chat_id / user_id / phone_jid) to "
                f"settings['{channel}_allow_from'] to allow access."
            )
            setattr(_check_allow_from, key, True)
        return False

    return str(caller_id) in allow


# Commands are split by hand, not with one long pattern: those took 15
# seconds on a long message made for it, and everyone waited (Dec 2026).

def _task_command(text: str) -> Optional[tuple]:
    """(title, schedule) from "/task title [schedule]"; None if it isn't one."""
    rest = text[len("/task"):]
    if not rest[:1].isspace() or not rest.strip():
        return None
    title, cron = rest.strip(), ""
    start = title.rfind("[")
    inside = title[start + 1:-1]
    if title.endswith("]") and start > 0 and title[start - 1].isspace() and inside and "]" not in inside:
        title, cron = title[:start].rstrip(), inside.strip()
    return None if "\n" in title else (title, cron)


def _approval_command(text: str) -> Optional[tuple]:
    """("approve" or "deny", what came after it); None for ordinary chat."""
    verb = re.match(r"(/?)(approve|deny)\b", text, re.IGNORECASE)
    if not verb:
        return None
    after = text[verb.end():]
    words = after.split(None, 2)
    if verb.group(1):
        return (verb.group(2).lower(), words[0] if words else "") if len(words) < 2 else None
    if after[:1].isspace() and len(words) == 1 and words[0].isdecimal():
        return verb.group(2).lower(), words[0]
    return None


async def _route_to_agent(text: str, source: str = "", caller_id: str = "") -> str:
    """Core routing logic: parse commands and route to appropriate handler."""
    text = text.strip()
    settings = _load_settings()
    tier = get_current_tier()

    # Command parsing
    # /scribble goes through core.scheduler's single-writer appender so the
    # entry lands in the checklist format the sweeper actually parses (the
    # old inline quote-block writer here bypassed the sweep entirely).
    if text.startswith("/scribble"):
        return await _handle_scribble_command(text, source, caller_id)

    if text.startswith("/task"):
        asked = _task_command(text)
        if asked:
            title, cron = asked
            # The result comes back here, as well as to the web page.
            created = create_task(title, cron, deliver_to={"channel": source, "to": caller_id})
            if created["recurring"]:
                return f"Task created: {title} (cron: " + created["cron_schedule"] + ", next: " + created["next_run"] + ")"
            if not cron:
                return "Task created: " + title + ". No time was given, so I'll do it once, within a minute, and send you the result here."
            return "Task created (one-shot - cron '" + cron + "' is not a valid 5-field schedule, so I'll do it once, within a minute): " + title
        return "Use: /task <title> [cron_schedule]"

    if text.startswith("/memory"):
        query = text[7:].strip()
        if query:
            from core.memory import search_memory
            results = search_memory(query, limit=3)
            if results:
                lines = []
                for r in results:
                    lines.append(f"- [{r['path']}] {r['title']}")
                return "Memory results:\n" + "\n".join(lines)
            return "No memories found for: " + query
        return "Use: /memory <search query>"

    # "/approve 5" or "approve 5" — Slack swallows messages that start with
    # "/" as slash commands, so the bare form must work there too.
    # A bare word needs a numeric id ("approve 5"); otherwise a message like
    # "deny it" is ordinary chat for the agent. "/approve" alone gets usage.
    decision = _approval_command(text)
    if decision:
        verb, arg = decision
        if not arg.isdecimal():
            return f"Use: /{verb} <id>"
        if verb == "approve":
            return await approve_from_remote(int(arg), source, str(caller_id), people.current())
        return deny_from_remote(int(arg), source, str(caller_id), people.current())

    if text.startswith("/tier"):
        # Changing the permission tier is a local-only operation. A remote
        # gateway (or anyone who forged a message from one) must never be
        # able to lift itself to full_access.
        return (
            f"Tier is {tier.value}. The tier can only be changed from the "
            "FreeHand web console, not from chat."
        )

    if text.startswith("/status"):
        pending = 0
        import sqlite3
        conn = sqlite3.connect(str(database.DB_PATH))
        pending = conn.execute("SELECT COUNT(*) FROM approvals WHERE status='pending'").fetchone()[0]
        conn.close()
        whatsapp_ok = settings.get("whatsapp_enabled", False)
        telegram_ok = bool(settings.get("telegram_bot_token", "").strip())
        slack_ok = bool(settings.get("slack_bot_token", "").strip())
        lines = [
            f"Tier: {tier.value}",
            f"Pending approvals: {pending}",
            f"Telegram: {'connected' if telegram_ok else 'not configured'}",
            f"Slack: {'connected' if slack_ok else 'not configured'}",
            f"WhatsApp: {'linked' if whatsapp_ok else 'not linked'}",
        ]
        return "\n".join(lines)


    if text.startswith("/sweep"):
        result = await asyncio.to_thread(process_scribble)
        return f"Sweep done: {result['processed']} entries, {result['tasks_created']} tasks, {result['threads_updated']} threads"

    if text.startswith("/sync"):
        count = sync_vault_to_sqlite()
        return f"Synced {count} file(s) to memory index"

    if text.startswith("/pair"):
        # Linking a WhatsApp account to FreeHand is an owner action, like
        # changing the tier: never from a remote chat.
        return (
            "WhatsApp pairing can only be started from the FreeHand web console "
            "or with `freehand gateway pair <phone>`."
        )

    # Default: route to agent command
    return await _handle_agent_command(text, source, caller_id, tier)


async def _handle_agent_command(text: str, source: str, caller_id: str, tier) -> str:
    """Run a chat message through the agent.

    There is no blanket "approve this message" gate any more: the sender is
    already authenticated (webhook secret / Slack signature / bridge secret)
    and on the allow_from list, and the agent loop gates every write tool
    by tier, demoting remote writes to an approval even at full_access.
    The old gate created an approval for EVERY chat message that nothing
    could ever release, so chat only worked at full_access.
    """
    # Run the agent in-process. This used to POST to
    # http://127.0.0.1:8000/api/agent/command without an X-API-Key (always
    # 401), read a non-existent "result" field, and gave up after 30s — so
    # every chat command silently answered "Command processed."
    from core.agent import run_command
    try:
        data = await run_command(text, source=source, caller_id=caller_id, person=people.current())
    except Exception as e:
        return f"Error: {str(e)[:200]}"
    if data.get("error"):
        return f"Error: {str(data['error'])[:300]}"
    return data.get("text") or "Done (the agent returned no text)."


async def _handle_scribble_command(text: str, source: str, caller_id: str) -> str:
    """Handle /scribble command - append to 00_Scribble.md in the sweepable
    checklist format via the scheduler's single-writer appender."""
    return append_scribble(text[9:].strip())

# ── Fast acknowledgement + duplicate suppression ───────────────────────
# Slack requires a 2xx within 3 seconds and otherwise re-delivers the same
# event up to 3 more times; Telegram re-delivers an update when the webhook
# is slow or errors. An agent run takes far longer than that, so the
# webhooks used to run the agent once per delivery: one Slack message could
# run it four times (duplicate replies, duplicate approvals, and at
# full_access duplicate posts).
#
# Now each webhook authenticates, checks allow_from and the delivery id,
# returns immediately, and runs the agent in a background task. Delivery
# ids (Telegram update_id, Slack event_id) are remembered for an hour, so
# any re-delivery is dropped.

DELIVERY_TTL_SECONDS = 3600
_seen_deliveries: Dict[str, float] = {}
_seen_lock = threading.Lock()
_background_tasks: set = set()


def _first_delivery(key: str) -> bool:
    """True the first time a delivery id is seen (within the TTL)."""
    now = time.monotonic()
    with _seen_lock:
        for k, ts in list(_seen_deliveries.items()):
            if now - ts > DELIVERY_TTL_SECONDS:
                del _seen_deliveries[k]
        if key in _seen_deliveries:
            return False
        _seen_deliveries[key] = now
        return True


def _spawn(coro) -> asyncio.Task:
    """Run ``coro`` in the background after the webhook has returned.

    The event loop only keeps weak references to tasks, so we hold a strong
    one until it finishes. Exceptions are logged rather than lost.
    """
    task = asyncio.get_running_loop().create_task(coro)
    _background_tasks.add(task)

    def _done(t: asyncio.Task) -> None:
        _background_tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.error("gateway background task failed", exc_info=t.exception())

    task.add_done_callback(_done)
    return task


def _as_sender(source: str, caller_id: str, sender: str = ""):
    """Make the rest of this message the sender's (core/people.py).

    ``caller_id`` is the chat the reply goes to; ``sender`` is who wrote,
    which differs in a Telegram group or a Slack channel. Returns a token
    for people.reset()."""
    return people.set_current(people.person_for(source, sender or caller_id) or people.OWNER_ID)


async def _reply_in_background(source: str, caller_id: str, text: str, send, sender: str = "") -> None:
    """Run one chat message through the agent and send the reply."""
    token = _as_sender(source, caller_id, sender)
    try:
        response = await _route_to_agent(text, source=source, caller_id=caller_id)
    except Exception as e:  # never leave the person without an answer
        log.exception("%s message failed", source)
        response = f"Error: {str(e)[:200]}"
    finally:
        people.reset(token)
    await send(caller_id, response)


def _telegram_voice(message: dict) -> Optional[dict]:
    """The audio in a Telegram message, if any: a voice note, an audio
    file or a round video note. Returns {"file_id", "suffix"}."""
    for kind, suffix in (("voice", ".ogg"), ("audio", ".mp3"), ("video_note", ".mp4")):
        item = message.get(kind)
        if isinstance(item, dict) and item.get("file_id"):
            return {"file_id": item["file_id"], "suffix": suffix}
    return None


async def _telegram_download(file_id: str) -> Optional[bytes]:
    """Fetch a file a person sent the bot (Bot API getFile, then download)."""
    token = _load_settings().get("telegram_bot_token", "").strip()
    if not token:
        return None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            async with session.get(f"https://api.telegram.org/bot{token}/getFile",
                                   params={"file_id": file_id}) as resp:
                info = await resp.json(content_type=None)
            path = (info.get("result") or {}).get("file_path") if isinstance(info, dict) else None
            if not path:
                return None
            async with session.get(f"https://api.telegram.org/file/bot{token}/{path}") as resp:
                if resp.status != 200:
                    return None
                return await resp.read()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return None


async def _reply_to_voice_in_background(source: str, caller_id: str, audio: dict, download, send,
                                        sender: str = "") -> None:
    """A voice note: turn it into text on this computer (core/voice.py),
    answer it, and start the reply with what was heard, so people can tell
    if FreeHand misheard."""
    token = _as_sender(source, caller_id, sender)
    try:
        await _voice_reply(source, caller_id, audio, download, send)
    finally:
        people.reset(token)


async def _voice_reply(source: str, caller_id: str, audio: dict, download, send) -> None:
    from core import voice
    data = await download(audio["file_id"])
    if not data:
        await send(caller_id, "Sorry, I couldn't fetch that voice note. Please try again.")
        return
    heard = await asyncio.to_thread(voice.transcribe, data, audio.get("suffix", ".ogg"))
    if heard.get("error"):
        await send(caller_id, f"Sorry, I couldn't understand that voice note: {heard['error']} You can also type your message.")
        return
    text = heard["text"]
    try:
        response = await _route_to_agent(text, source=source, caller_id=caller_id)
    except Exception as e:  # never leave the person without an answer
        log.exception("%s voice message failed", source)
        response = f"Error: {str(e)[:200]}"
    await send(caller_id, f"You said: “{text}”\n\n{response}")


_told_unknown_chats: set = set()


async def handle_telegram_update(update: dict, *, from_polling: bool = False) -> dict:
    """Handle one Telegram update (text or voice note), from the webhook or
    from polling (core/telegram_poll.py), and answer in the background."""
    message = update.get("message", {})
    chat_id = str(message.get("chat", {}).get("id", ""))
    # Who wrote. In a private chat it's the chat ID; in a group everyone
    # shares the chat, so the person is the sender.
    sender = str(message.get("from", {}).get("id", "") or chat_id)
    group = message.get("chat", {}).get("type", "private") != "private"
    text = (message.get("text") or "").strip()
    audio = _telegram_voice(message)
    if not text and not audio:
        return {"ok": True}

    if group:
        # A group is answered only if the owner allowed that group (a
        # group can't be someone's personal link), and only for people
        # FreeHand knows, each as themselves.
        if not _telegram_group_allowed(chat_id, sender):
            return {"ok": True}
    # N12a: allow_from check (second layer after the secret token)
    elif not _check_allow_from("telegram", chat_id):
        # Not answered, but remembered for a day so the owner can add them
        # on the People page (core/newcomers.py).
        from core import newcomers
        who = message.get("from", {})
        newcomers.note("telegram", chat_id, " ".join(
            x for x in (who.get("first_name"), who.get("last_name")) if x) or who.get("username") or "")
        settings = _load_settings()
        nobody_allowed = not (settings.get("telegram_allow_from") or settings.get("telegram_chat_whitelist"))
        if from_polling and nobody_allowed and chat_id and chat_id not in _told_unknown_chats:
            # First-time setup on this computer: nobody is allowed yet, so
            # people need their chat ID. Polling means the owner is setting
            # FreeHand up locally; a public webhook stays silent.
            _told_unknown_chats.add(chat_id)
            await _telegram_send_message(chat_id, (
                f"Hello! This FreeHand doesn't answer anyone on Telegram yet. Your chat ID is {chat_id}. "
                "If this FreeHand is yours, open its page, go to Chat apps, and put that number under "
                "Your own Telegram chat ID. If it's someone else's, ask them to add you on its People page."))
        return {"ok": True}  # Otherwise silently drop — don't leak bot existence

    update_id = update.get("update_id")
    if update_id is not None and not _first_delivery(f"telegram:{update_id}"):
        return {"ok": True, "duplicate": True}

    if text and not audio:
        # Walkthrough start, notes and stop: answered at once, by plain code,
        # without a sound on the phone, which may be next to a recording.
        from core import walkthroughs
        token = _as_sender("telegram", chat_id, sender)
        try:
            quick = walkthroughs.quick_command(text)
        finally:
            people.reset(token)
        if quick:
            _spawn(_telegram_send_message(chat_id, quick, quiet=True))
            return {"ok": True, "walkthrough": True}

    if audio:
        _spawn(_reply_to_voice_in_background("telegram", chat_id, audio, _telegram_download,
                                             _telegram_send_message, sender=sender))
    else:
        _spawn(_reply_in_background("telegram", chat_id, text, _telegram_send_message, sender=sender))
    return {"ok": True, "queued": True}


def _telegram_group_allowed(chat_id: str, sender: str) -> bool:
    """A Telegram group: the owner listed the group itself, and the sender
    is someone FreeHand knows (the owner or a person)."""
    settings = _load_settings()
    if people.identity("telegram", chat_id) not in people._legacy_allow("telegram", settings):
        return False
    return people.person_for("telegram", sender, settings) is not None


async def handle_telegram_webhook(update: dict) -> dict:
    """Accept an incoming Telegram update via the webhook.

    The caller (server.py) has already checked the webhook secret token.
    """
    return await handle_telegram_update(update)


async def handle_slack_webhook(body: str, headers: dict) -> dict:
    """Process an incoming Slack Events API webhook."""
    # Verify signature
    signature = headers.get("x-slack-signature", "")
    timestamp = headers.get("x-slack-request-timestamp", "")
    if not _verify_slack_signature(body, signature, timestamp):
        return {"status": 401, "detail": "Invalid signature"}

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return {"status": 400, "detail": "Invalid JSON"}

    # Handle URL verification challenge
    if data.get("type") == "url_verification":
        return {"challenge": data.get("challenge", "")}

    # Handle events
    event = data.get("event", {})
    if event.get("type") != "message":
        return {"ok": True}
    # Ignore bot posts (including FreeHand's own replies, which would
    # otherwise loop) and edits/deletes/joins, which carry a subtype.
    if event.get("bot_id") or event.get("subtype"):
        return {"ok": True}

    text = (event.get("text") or "").strip()
    if not text:
        return {"ok": True}

    # N12b: allow_from check on Slack user_id
    user_id = event.get("user", "")
    if not _check_allow_from("slack", user_id):
        return {"ok": True}  # Silently drop

    # Slack re-delivers when it doesn't get a 2xx within 3 seconds; the
    # event_id is identical on every retry.
    event_id = data.get("event_id") or event.get("client_msg_id") or event.get("ts")
    if event_id and not _first_delivery(f"slack:{event_id}"):
        return {"ok": True, "duplicate": True}

    channel = event.get("channel", "")
    # The reply goes to the channel; the message is the user's.
    _spawn(_reply_in_background("slack", channel, text, _slack_send_message, sender=user_id))
    return {"ok": True, "queued": True}


def _whatsapp_self_allowed() -> bool:
    """Whether the linked number may talk to FreeHand in its own
    "Message yourself" chat (setting whatsapp_allow_self, default on).

    People with only one WhatsApp number link their own number, so the
    self chat is the only place they can reach FreeHand.
    """
    return _load_settings().get("whatsapp_allow_self", True) is not False


async def handle_whatsapp_message(
    remote_jid: str,
    text: str,
    message_id: Optional[str] = None,
    from_self: bool = False,
    audio: Optional[dict] = None,
) -> dict:
    """Accept a WhatsApp message from the bridge and answer it in the background.

    ``audio`` is a voice note the bridge has already fetched from WhatsApp:
    ``{"data_b64", "mimetype", "seconds", "too_long", "failed"}``. It's
    turned into text on this computer and answered like a Telegram voice
    note, starting with what was heard.

    The caller (server.py) has already checked X-Bridge-Secret. The reply
    goes out through the bridge's /reply; the bridge ignores this response
    body (it used to queue the whole JSON object as message text).

    from_self means the bridge saw the linked number write in its own
    "Message yourself" chat. That person is the account owner, so it is
    allowed without an allow_from entry (unless whatsapp_allow_self is off).
    The bridge sets it only for that chat, and only FreeHand's bridge, which
    holds the shared secret, can reach this code.
    """
    owner = from_self is True and _whatsapp_self_allowed()
    # N12c: allow_from check on the WhatsApp id
    if not owner and not _check_allow_from("whatsapp", remote_jid):
        # Logged so the owner can find the exact id to allow (WhatsApp may
        # send a hidden-number "...@lid" id instead of the phone number).
        log.warning("WhatsApp message from %s ignored: not on whatsapp_allow_from", remote_jid)
        from core import newcomers
        newcomers.note("whatsapp", people.identity("whatsapp", remote_jid))
        return {"ok": True, "skipped": "allow_from"}

    if message_id and not _first_delivery(f"whatsapp:{message_id}"):
        return {"ok": True, "duplicate": True}

    if not owner:
        # Phone companies give old numbers to new people, so a number is
        # checked before FreeHand answers it as someone (core/number_check.py).
        from core import number_check
        person = people.person_for("whatsapp", remote_jid)
        if person is None:  # taken off this very moment
            return {"ok": True, "skipped": "allow_from"}
        if not number_check.known(person, remote_jid):
            _spawn(number_check.answer(person, remote_jid, text))
            return {"ok": True, "checking": True}

    if audio is not None and not text:
        return _whatsapp_voice_note(remote_jid, audio)

    _spawn(_reply_in_background("whatsapp", remote_jid, text, _whatsapp_send_message))
    return {"ok": True, "queued": True}


def _whatsapp_voice_note(remote_jid: str, audio: dict) -> dict:
    """Answer a WhatsApp voice note (already allowed and de-duplicated)."""
    import base64
    import binascii
    from core import voice

    async def tell(message: str) -> None:
        await _whatsapp_send_message(remote_jid, message)

    if audio.get("too_long"):
        _spawn(tell("That voice note is too long for me. Please keep it under 10 minutes, or type your message."))
        return {"ok": True, "skipped": "too_long"}
    raw = str(audio.get("data_b64") or "")
    # Base64 is a third bigger than the recording; refuse before decoding.
    if audio.get("failed") or not raw or len(raw) > voice.MAX_AUDIO_BYTES * 4 // 3 + 4:
        _spawn(tell("Sorry, I couldn't fetch that voice note. Please try again, or type your message."))
        return {"ok": True, "skipped": "no_audio"}
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        _spawn(tell("Sorry, I couldn't fetch that voice note. Please try again, or type your message."))
        return {"ok": True, "skipped": "bad_audio"}

    async def already_here(_file_id):
        return data

    mimetype = str(audio.get("mimetype") or "audio/ogg").lower()
    suffix = ".ogg" if "ogg" in mimetype or "opus" in mimetype else ".m4a" if "mp4" in mimetype or "aac" in mimetype else ".audio"
    _spawn(_reply_to_voice_in_background(
        "whatsapp", remote_jid, {"file_id": "", "suffix": suffix}, already_here, _whatsapp_send_message,
    ))
    return {"ok": True, "queued": True, "voice": True}


def _bridge_health() -> dict:
    """Ask the WhatsApp bridge whether it is running and connected.

    Its /health needs no secret and reveals nothing sensitive. This is the
    reliable check: in Docker, FreeHand can't see the bridge's session
    folder on the host, so the file check alone said "not linked".
    """
    import urllib.request
    try:
        with urllib.request.urlopen(_get_bridge_url() + "/health", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        return {"running": True, "connected": bool(data.get("whatsapp_connected")),
                "paused": bool(data.get("whatsapp_paused"))}
    except (OSError, ValueError, AttributeError):  # URLError/timeouts are OSError
        return {"running": False, "connected": False, "paused": False}


async def set_whatsapp_power(on: bool) -> dict:
    """FreeHand's WhatsApp switch: pause or resume the bridge.

    Off disconnects WhatsApp but keeps the link, so switching back on
    needs no pairing. The bridge remembers the choice across restarts.
    """
    result = await _send_to_bridge("/resume" if on else "/pause")
    if result.get("error"):
        return {"ok": False, "message": (
            "FreeHand couldn't reach the WhatsApp bridge. Check that Docker is running, "
            "then try again." if "unavailable" in str(result["error"]).lower() else str(result["error"]))}
    return {"ok": True, "on": not result.get("paused", not on),
            "message": "WhatsApp is on." if on else "WhatsApp is off. Your number stays linked."}


def get_gateway_status() -> dict:
    """Return current gateway connection status."""
    settings = _load_settings()
    tier = get_current_tier()
    import sqlite3
    conn = sqlite3.connect(str(database.DB_PATH))
    pending = conn.execute("SELECT COUNT(*) FROM approvals WHERE status='pending'").fetchone()[0]
    conn.close()
    bridge = _bridge_health()
    session_saved = (_whatsapp_auth_dir() / "creds.json").exists()
    risk = whatsapp_risk_accepted()

    return {
        "tier": tier.value,
        "pending_approvals": pending,
        "telegram": {
            "configured": bool(settings.get("telegram_bot_token", "").strip()),
            "whitelist_count": len(settings.get("telegram_chat_whitelist", [])),
        },
        "slack": {
            "configured": bool(settings.get("slack_bot_token", "").strip()),
            "signing_secret_set": bool(settings.get("slack_signing_secret", "").strip()),
        },
        "whatsapp": {
            "enabled": settings.get("whatsapp_enabled", False),
            "pairing_phone": settings.get("whatsapp_pairing_phone", ""),
            # Linked if the bridge says so, or (bridge stopped) its saved
            # session is visible from here.
            "auth_exists": bridge["connected"] or session_saved,
            "bridge_running": bridge["running"],
            "connected": bridge["connected"],
            "paused": bridge.get("paused", False),
            "bridge_secret_set": bool(str(settings.get("bridge_secret", "")).strip()),
            "allow_from": list(settings.get("whatsapp_allow_from", []) or []),
            "allow_self": settings.get("whatsapp_allow_self", True) is not False,
            "risk_accepted": bool(risk),
            "risk_accepted_at": risk.get("at", ""),
        },
        "bridge_port": BRIDGE_PORT,
    }


# What the console's gateway form may change. Anything else (tier, API
# key, LLM settings ...) has its own, narrower endpoint; this one used to
# accept any key at all.
GATEWAY_SETTING_KEYS = frozenset({
    "telegram_bot_token", "telegram_chat_whitelist", "telegram_allow_from",
    "telegram_webhook_secret",
    "slack_bot_token", "slack_signing_secret", "slack_allow_from",
    "whatsapp_allow_from", "whatsapp_allow_self", "whatsapp_enabled",
    "whatsapp_pairing_phone",
})


def _clean_list(value) -> list:
    """Accept a list or a comma/newline-separated string; drop blanks."""
    if isinstance(value, str):
        value = re.split(r"[,\n]", value)
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if str(x).strip()]


def update_gateway_settings(updates: dict) -> dict:
    """Update gateway settings and return new status.

    Raises ValueError naming any key the gateway form may not set.
    """
    rejected = sorted(k for k in updates if k not in GATEWAY_SETTING_KEYS)
    if rejected:
        raise ValueError("Not a gateway setting: " + ", ".join(rejected))
    settings = _load_settings()
    for key, value in updates.items():
        if key.endswith("_allow_from") or key == "telegram_chat_whitelist":
            value = _clean_list(value)
        elif key == "whatsapp_allow_self":
            value = bool(value)
        settings[key] = value
    _save_settings(settings)
    if "whatsapp_allow_from" in updates:
        from core import number_check
        number_check.added(people.OWNER_ID, settings["whatsapp_allow_from"])
    return get_gateway_status()


# Linking WhatsApp isn't an official WhatsApp connection: the bridge joins as
# a linked device, which WhatsApp doesn't support for programs like FreeHand,
# so WhatsApp could disconnect it or block the number. A linking code is only
# asked for once the owner has said they understand. Who and when is kept in
# settings under this key, which no settings form may set.
WHATSAPP_RISK_KEY = "whatsapp_risk_accepted"
WHATSAPP_RISK_NOT_ACCEPTED = (
    "Linking WhatsApp isn't an official WhatsApp connection: WhatsApp could disconnect FreeHand "
    "or block the number. In FreeHand, under Chat apps, WhatsApp, tick "
    "\"I understand, and I want to link WhatsApp anyway\" first. No code was asked for."
)


def whatsapp_risk_accepted() -> dict:
    """Who said they understand the risk of linking WhatsApp, and when
    ({"at": ..., "by": ...}), or {} if nobody has."""
    value = _load_settings().get(WHATSAPP_RISK_KEY)
    return value if isinstance(value, dict) and value.get("at") else {}


def _accept_whatsapp_risk() -> None:
    settings = _load_settings()
    settings[WHATSAPP_RISK_KEY] = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "by": people.current(),
    }
    _save_settings(settings)


async def handle_whatsapp_pair(phone: str, understood: bool = False) -> dict:
    """Request a WhatsApp pairing code via the bridge.

    Not before the owner has said they understand the risk (``understood``
    is exactly True, now or on an earlier call). The first yes is kept.
    """
    if not whatsapp_risk_accepted():
        if understood is not True:
            return {"error": "risk_not_accepted", "message": WHATSAPP_RISK_NOT_ACCEPTED}
        _accept_whatsapp_risk()
    resp = await _send_to_bridge("/pair", {"phone": phone})
    return resp
