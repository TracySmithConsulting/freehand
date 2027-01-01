"""Which tools to send the model with each message (Nov 2026: economy).

FreeHand's principle: be economical with the model. Every tool sent with a
message is text the model must read, and that the user pays for. Sending
all of them every time cost about 30,000 tokens per message, most of it
71 Facebook and Instagram tools from Composio that most messages never use.

So tools come in groups:

- FreeHand's own tools are small (about 3,400 tokens in all) and are always
  sent, except in **lean mode** (small and local models), where only the
  core group goes every time and the rest by topic.
- Add-on tools (Composio, OpenConnector discoveries) are sent only when the
  message, or the one before it, mentions their service.
- ``load_tools`` is always there, so the model can ask for a group the
  keywords missed. The agent loop adds that group for the rest of the turn.
"""
from __future__ import annotations

import re
from typing import Iterable

LOAD_TOOLS = "load_tools"

# FreeHand's own tools, by group. Anything not listed is "other" and goes
# with the core group (so a new tool is never silently unavailable).
BUILTIN_GROUPS: dict[str, tuple[str, ...]] = {
    "core": ("remember", "search_memory", "use_skill", "list_connections"),
    # Rarely needed, so only when the words call for them (Nov 2026).
    # skill_care is also loaded as soon as a skill is used.
    "skill_care": ("save_skill", "skill_outcome"),
    "forget": ("forget_memory",),
    "email": ("read_email", "open_email", "reply_to_email", "save_email_draft", "send_email",
              "clean_up_email"),
    "calendar": ("list_calendar_events", "create_calendar_event"),
    "zoom": ("list_zoom_meetings", "schedule_zoom_meeting"),
    "github": ("github_activity",),
    # Searching and reading a page go together; the browser group is for
    # working on a page (clicking, filling in forms).
    "search": ("web_search", "extract_text"),
    "facebook": ("list_facebook_pages", "post_to_facebook"),
    "instagram": ("list_instagram_accounts", "post_to_instagram"),
    # Comments on the person's pages, through Buffer (core/comments.py).
    "comments": ("list_comments", "reply_to_comment"),
    "documents": ("read_docx", "write_docx", "read_xlsx", "read_pptx"),
    "files": ("read_text_file", "list_folder", "bring_in_new_memories"),
    "walkthroughs": ("walkthrough_report",),
    "work": ("work_files", "work_delete", "document_outline", "document_check", "document_edit", "document_clean",
             "document_combine", "document_create", "document_fix_accessibility", "document_look",
             "document_save_pdf", "document_make_book", "document_picture"),
    "sheets": ("read_sheets", "read_sheet_range"),
    "browser": ("get_axtree", "take_screenshot", "navigate", "click", "fill",
                "get_validation_summary", "save_checkpoint", "restore_checkpoint",
                "delete_checkpoint", "list_checkpoints", "start_request_capture",
                "get_captured_requests", "stop_request_capture"),
    # The workbench (core/tools/workbench.py), only when switched on.
    "workbench": ("workbench_project", "workbench_read", "workbench_search", "workbench_write",
                  "workbench_edit", "workbench_run", "workbench_undo", "workbench_plan",
                  "workbench_show", "workbench_install",
                  "workbench_github_copy", "workbench_github_save", "workbench_share",
                  "workbench_background"),
    # Any app connected in OpenConnector (core/tools/apps.py).
    "apps": ("app_actions", "app_do"),
}

# Big groups only some people use: sent only when the words call for them
# (or the model asks with load_tools), even outside lean mode. Together
# they're about 1,500 tokens, which every message would otherwise carry.
TOPIC_ONLY = frozenset({"work", "walkthroughs", "workbench", "comments"})

GROUP_SUMMARIES = {
    "skill_care": "save a new skill, or say how a skill went",
    "forget": "forget something FreeHand remembers",
    "email": "read, reply to, draft and send email (Gmail, Outlook), and move many emails to Trash at once",
    "calendar": "calendar events",
    "zoom": "Zoom meetings",
    "github": "GitHub projects: issues, pull requests and test runs (read only)",
    "search": "search the web and read web pages",
    "facebook": "Facebook pages and posts",
    "instagram": "Instagram account, posts, comments and messages",
    "comments": "comments on the person's own Facebook, LinkedIn and YouTube pages: see which have no answer, and reply",
    "documents": "Word, Excel and PowerPoint files",
    "files": "the person's notes and folders: read Markdown or text files, list a folder, bring in what's new from Hermes, OpenClaw or their notes",
    "sheets": "Google Sheets",
    "walkthroughs": "screen reader walkthroughs: a draft report, transcript and captions from a recording",
    "work": ("documents in the work folder: read (with comments and tracked changes), check and fix "
             "accessibility, edit keeping the formatting (including the font), clean out comments and editor's "
             "notes, combine, create Word documents and PowerPoints, MAKE PICTURES and put them in, see how "
             "pages look, save PDFs, and make DAISY books, EPUBs and web pages"),
    "browser": "work on web pages: click, fill in forms, screenshots",
    "apps": ("the person's other connected apps (WordPress, Slack, Notion and any app connected under "
             "Connections): see what each can do, and do it"),
    "workbench": ("the workbench: make and run programs, web pages and scripts in a sealed box, "
                  "read, write and fix code, keep a plan, undo, and show the page made or download it"),
}

# Words that bring a group in. Whole words, case-insensitive.
KEYWORDS: dict[str, tuple[str, ...]] = {
    "skill_care": ("skill", "skills", "learned", "learnt", "lesson", "procedure", "steps", "worked",
                   "recipe", "workflow"),
    "forget": ("forget", "forgot", "wrong", "incorrect", "remove", "delete", "mistake", "outdated",
               "untrue", "remembered"),
    "email": ("email", "emails", "e-mail", "mail", "inbox", "gmail", "outlook", "reply", "send", "draft", "drafts",
              "trash", "spam", "junk", "newsletter", "newsletters", "promotions", "unsubscribe"),
    "calendar": ("calendar", "diary", "meeting", "meetings", "appointment", "appointments",
                 "event", "events", "schedule", "today", "tomorrow", "week", "busy", "free"),
    "zoom": ("zoom",),
    "github": ("github", "repo", "repository", "repositories", "issue", "issues", "pr", "prs",
               "pull", "pulls"),
    "search": ("search", "google", "look", "find", "news", "latest", "current", "price", "prices",
               "weather", "research", "online", "web", "internet", "compare", "who", "where",
               "website", "page", "url", "link", "http", "https", "www", "article", "read"),
    "facebook": ("facebook", "fb", "page", "pages", "meta"),
    "instagram": ("instagram", "insta", "ig", "reel", "reels", "story", "stories"),
    "comments": ("comment", "comments", "commented", "commenter", "mentions", "buffer", "linkedin", "youtube",
                 "facebook"),
    "documents": ("doc", "docx", "word", "document", "documents", "excel", "xlsx", "spreadsheet",
                  "powerpoint", "pptx", "slides", "presentation", "file", "files"),
    "sheets": ("sheet", "sheets", "spreadsheet"),
    "work": ("doc", "docx", "docs", "word", "document", "documents", "powerpoint", "pptx", "slides", "slide",
             "presentation", "deck", "pdf", "pdfs", "excel", "xlsx", "spreadsheet", "folder", "file", "files",
             "edit", "combine", "merge", "accessible", "accessibility", "alt", "editor", "comments", "tracked",
             "markdown", "draft", "chapter", "chapters", "manuscript", "report", "proofread", "picture",
             "pictures", "image", "images", "photo", "photos", "illustration", "looks", "layout",
             "daisy", "epub", "ebook", "e-book", "html"),
    "walkthroughs": ("walkthrough", "walkthroughs", "walk-through", "recording", "recordings", "transcript",
                     "transcribe", "captions", "subtitles", "report"),
    "files": ("folder", "folders", "vault", "vaults", "note", "notes", "markdown", "md", "txt", "text",
              "csv", "file", "files", "hermes", "openclaw", "wiki", "wikis", "obsidian", "import",
              "memories", "pull"),
    "browser": ("website", "site", "url", "http", "https", "www", "browse", "browser", "form", "forms",
                "click", "fill", "screenshot", "login", "sign", "button"),
    "apps": ("blog", "blogs", "publish", "post", "posts", "connected", "connection", "connections",
             "wordpress", "slack", "notion", "trello", "asana", "hubspot", "shopify", "woocommerce", "dropbox"),
    "workbench": ("code", "coding", "coder", "program", "programs", "programming", "script", "scripts",
                  "python", "javascript", "js", "html", "css", "webpage", "app", "bug", "bugs",
                  "crash", "crashes", "debug", "error", "errors", "compile", "build", "workbench",
                  "project", "projects", "undo", "function", "terminal", "command", "test", "tests",
                  "preview", "download", "zip", "install", "package", "packages", "library", "pip", "npm",
                  "github", "repo", "repository", "push", "commit", "clone", "branch"),
}

_WORD = re.compile(r"[a-z0-9][a-z0-9.\-']*")


def _words(texts: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for text in texts:
        low = (text or "").lower()
        for word in _WORD.findall(low):
            out.add(word)
            # A word at the end of a sentence ("my email.", "an image.") keeps
            # its full stop in the pattern (which is there for "file.docx"
            # and "www"): count it without, too.
            bare = word.rstrip(".-'")
            if bare:
                out.add(bare)
            # And the parts of a file name: "report.docx" is about documents.
            if "." in bare:
                out.update(part for part in bare.split(".") if part)
        if "://" in low or "www." in low:
            out.add("url")
    return out


# A message this short is a follow-up ("Go ahead", "and post it there"), so
# the last few messages choose its tools too. A longer one says what it
# wants itself: Dec 2026, a 19-word "publish my blog post" request carried
# the night before's search, browser, email and Facebook tools into every
# step, 62 tools instead of 39.
FOLLOW_UP_WORDS = 12


def about(command: str, earlier: Iterable[str]) -> list[str]:
    """The words that choose the tools for this message."""
    if len(str(command or "").split()) <= FOLLOW_UP_WORDS:
        return [command, *earlier]
    return [command]


def wanted_groups(texts: Iterable[str]) -> set[str]:
    texts = list(texts)
    words = _words(texts)
    found = {g for g, keys in KEYWORDS.items() if words & set(keys)}
    try:  # the words name one of the person's connected apps
        from core.tools import apps
        if apps.wanted(texts):
            found.add("apps")
    except Exception:
        pass
    return found


def _name(tool: dict) -> str:
    return (tool.get("function") or {}).get("name", "")


def _dynamic_groups() -> dict[str, str]:
    """Add-on tool name -> its service (Composio and OpenConnector tools)."""
    out: dict[str, str] = {}
    try:
        from core.tools import composio_registry
        for t in composio_registry.list_tools():
            out[t["tool_name"]] = str(t.get("service") or "other").lower()
    except Exception:
        pass
    try:
        from core.tools import registry
        for t in registry.list_tools():
            out[t["tool_name"]] = str(t.get("service") or "other").lower()
    except Exception:
        pass
    return out


def group_of(name: str, dynamic: dict[str, str]) -> tuple[str, bool]:
    """(group, is_add_on) for a tool name."""
    if name in dynamic:
        return dynamic[name], True
    for group, names in BUILTIN_GROUPS.items():
        if name in names:
            return group, False
    return "core", False


def load_tools_schema(groups: list[str]) -> dict:
    listed = "; ".join(f"{g}: {GROUP_SUMMARIES.get(g, g + ' tools')}" for g in groups)
    return {
        "type": "function",
        "function": {
            "name": LOAD_TOOLS,
            "description": ("Load more tools when the ones you have can't do what the user asked. "
                            f"Groups: {listed}."),
            "parameters": {
                "type": "object",
                "properties": {"group": {"type": "string", "enum": groups,
                                         "description": "Which group of tools to load"}},
                "required": ["group"],
            },
        },
    }


def select(all_tools: list[dict], texts: Iterable[str], lean: bool = False,
           by_topic: bool = False, also: Iterable[str] = ()) -> tuple[list[dict], dict]:
    """The tools to send now, and a plan for load_tools.

    ``lean`` or ``by_topic``: only the core tools always, and the other
    groups when the words call for them (load_tools brings in the rest).
    Otherwise every one of FreeHand's own groups goes every time.

    ``also``: groups to send whatever the words (a job under way).

    Returns (tools, state) where state holds every group's tools so
    ``add_group`` can load one later in the same turn.
    """
    texts = list(texts)
    wanted = wanted_groups(texts) | set(also)
    dynamic = _dynamic_groups()
    by_group: dict[str, list[dict]] = {}
    add_on_groups: set[str] = set()
    for tool in all_tools:
        group, add_on = group_of(_name(tool), dynamic)
        by_group.setdefault(group, []).append(tool)
        if add_on:
            add_on_groups.add(group)

    send: list[dict] = []
    loaded: set[str] = set()
    for group, tools in by_group.items():
        always = group == "core" or (not (lean or by_topic) and group not in add_on_groups
                                     and group in BUILTIN_GROUPS and group not in TOPIC_ONLY)
        if always or group in wanted:
            send.extend(tools)
            loaded.add(group)
    waiting = sorted(g for g in by_group if g not in loaded)
    if waiting:
        send.append(load_tools_schema(waiting))
    return send, {"by_group": by_group, "loaded": loaded}


def add_group(tools: list[dict], state: dict, group: str) -> tuple[list[dict], str]:
    """Handle a load_tools call: the new tool list and a note for the model."""
    group = (group or "").strip().lower()
    by_group = state.get("by_group", {})
    if group not in by_group:
        return tools, f"There's no tool group called '{group}'. Groups: {', '.join(sorted(by_group))}."
    if group in state["loaded"]:
        return tools, f"The {group} tools are already loaded."
    state["loaded"].add(group)
    added = by_group[group]
    rest = [t for t in tools if _name(t) != LOAD_TOOLS]
    waiting = sorted(g for g in by_group if g not in state["loaded"])
    new = rest + added + ([load_tools_schema(waiting)] if waiting else [])
    names = ", ".join(_name(t) for t in added[:12]) + (" ..." if len(added) > 12 else "")
    return new, f"Loaded {len(added)} {group} tools: {names}. Use them now."


def tools_by_topic(config: dict) -> bool:
    """Tools by topic for every model (Nov 2026): it was about 4,000 tokens
    of tools on every message, whatever it was about. Setting llm.all_tools:
    true sends them all again."""
    return str(config.get("all_tools", "")).lower() not in ("true", "1", "on", "yes")


def lean_mode(config: dict) -> bool:
    """Small and local models get lean mode: fewer tools and a shorter
    prompt. Setting llm.lean: "on", "off" or "auto" (the default: on for
    models running on this computer through Ollama)."""
    choice = str(config.get("lean", "auto")).lower()
    if choice in ("on", "true", "1"):
        return True
    if choice in ("off", "false", "0"):
        return False
    from core import llm_providers
    return llm_providers.identify(config.get("provider", ""), config.get("base_url", "")) == "ollama"
