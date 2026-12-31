"""What FreeHand is doing right now, for the command box (Nov 2026).

A long reply used to leave the console saying "Sending: ..." with the
typed text still in the box until the answer came, so it looked stuck.
Now the console gives each message an id, and while FreeHand works it
notes each step in plain words ("Reading CHP 5 AK.docx", "Searching the
web"). The console asks for them every second or two, shows them, and
reads out only some, so a screen reader isn't flooded.

Kept in memory only, for the person who asked, and dropped after an hour.
"""
from __future__ import annotations

import contextvars
import re
import time
from typing import Optional

_current: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("freehand_progress", default=None)
_runs: dict = {}
KEEP_SECONDS = 3600
MAX_RUNS = 100
MAX_STEPS = 60
ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def valid(run_id) -> bool:
    return isinstance(run_id, str) and bool(ID.match(run_id))


def start(run_id: str, person: str = "owner"):
    """Begin noting steps for this message. Returns a token for finish()."""
    now = time.time()
    for key in [k for k, v in _runs.items() if now - v["updated"] > KEEP_SECONDS]:
        _runs.pop(key, None)
    while len(_runs) >= MAX_RUNS:
        _runs.pop(next(iter(_runs)))
    _runs[run_id] = {"person": person, "steps": [], "done": False, "updated": now}
    return _current.set(run_id)


def finish(token) -> None:
    run_id = _current.get()
    if run_id in _runs:
        _runs[run_id]["done"] = True
        _runs[run_id]["updated"] = time.time()
    _current.reset(token)


def say(text: str) -> None:
    """Note a step, if the console is following this message."""
    run = _runs.get(_current.get() or "")
    if not run or not text:
        return
    if run["steps"] and run["steps"][-1] == text:
        return
    if len(run["steps"]) < MAX_STEPS:
        run["steps"].append(text)
    run["updated"] = time.time()


def note_use(usage: dict) -> None:
    """The AI use of this message so far (the cost of the job), shown while
    FreeHand works so the person can stop a job that's running long."""
    run = _runs.get(_current.get() or "")
    if run and isinstance(usage, dict):
        run["ai"] = {"calls": int(usage.get("calls") or 0),
                     "tokens": int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)}
        run["updated"] = time.time()


def ask_to_stop(run_id: str, person: str = "owner") -> bool:
    """The person pressed Stop: FreeHand finishes the step it's on, then stops."""
    run = _runs.get(run_id)
    if not run or run["person"] != person or run["done"]:
        return False
    run["stop"] = True
    return True


def stop_asked() -> bool:
    run = _runs.get(_current.get() or "")
    return bool(run and run.get("stop"))


def steps_so_far() -> list:
    run = _runs.get(_current.get() or "")
    return list(run["steps"]) if run else []


def get(run_id: str, person: str = "owner") -> dict:
    run = _runs.get(run_id)
    if not run or run["person"] != person:
        return {"steps": [], "done": False, "known": False}
    out = {"steps": list(run["steps"]), "done": run["done"], "known": True}
    if run.get("ai"):
        out["ai"] = dict(run["ai"])
    if run.get("stop"):
        out["stopping"] = True
    return out


# ── Plain words for each step ──────────────────────────────────────────

def _name(args: dict, *keys: str) -> str:
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            value = value.strip().replace("\\", "/").split("/")[-1]
            return value if len(value) <= 60 else value[:57] + "..."
    return ""


DOCUMENT_STEPS = {
    "work_files": "Looking in your work folder",
    "work_delete": "Tidying the work folder",
    "document_outline": "Reading {file}",
    "document_check": "Checking {file} for accessibility",
    "document_edit": "Editing {file}",
    "document_clean": "Cleaning up {file}",
    "document_combine": "Combining documents",
    "document_create": "Writing {file}",
    "document_fix_accessibility": "Making an accessible copy of {file}",
    "document_look": "Looking at how {file} looks on the page",
    "document_save_pdf": "Saving {file} as a PDF",
    "document_make_book": "Making books from {file}",
}

KEYWORD_STEPS = (
    ("web_search", "Searching the web"),
    ("search_memory", "Checking what FreeHand remembers"),
    ("remember", "Remembering that"),
    ("forget", "Updating what FreeHand remembers"),
    ("send_email", "Sending the email"),
    ("draft", "Writing a draft"),
    ("clean_up_email", "Finding the emails to clean up"),
    ("email", "Checking your email"),
    ("calendar", "Checking your calendar"),
    ("facebook", "Working on Facebook"),
    ("instagram", "Working on Instagram"),
    ("zoom", "Checking Zoom"),
    ("sheet", "Reading the spreadsheet"),
    ("github", "Checking GitHub"),
    ("schedule", "Setting up the scheduled task"),
    ("job", "Checking your scheduled tasks"),
    ("walkthrough", "Working on the walkthrough"),
    ("skill", "Using a skill"),
    ("navigate", "Opening a web page"),
    ("screenshot", "Looking at the screen"),
    ("click", "Working on the web page"),
    ("fill", "Filling in the form"),
)


def _workbench_step(name: str, args: dict) -> str:
    """The workbench (core/tools/workbench.py), in plain words."""
    project = _name(args, "project", "name")
    inside = f" in {project}" if project else ""
    path = _name(args, "path")
    if name == "workbench_project":
        action = args.get("action") or "list"
        words = {"create": f"Starting a project called {project}", "delete": f"Deleting {project}",
                 "restore": f"Bringing {project} back from the bin", "empty_bin": "Emptying the workbench's bin",
                 "bin": "Looking in the workbench's bin"}
        return words.get(action, "Looking at the projects")
    if name == "workbench_read":
        return f"Reading {path}{inside}" if path else f"Looking at the files{inside}"
    if name == "workbench_search":
        return f"Looking for “{str(args.get('text') or '')[:40]}”{inside}"
    if name == "workbench_write":
        return f"Writing {path}{inside}"
    if name == "workbench_edit":
        return f"Changing {path}{inside}"
    if name == "workbench_run":
        return f"Running {str(args.get('command') or '').strip()[:60]}{inside}"
    if name == "workbench_undo":
        return f"Going back a step{inside}" if args.get("action") == "go_back" else f"Looking at the snapshots{inside}"
    if name == "workbench_github_copy":
        return f"Copying {str(args.get('repo') or 'the project')[:60]} from GitHub"
    if name == "workbench_github_save":
        return f"Saving {project or 'the project'} to GitHub"
    if name == "workbench_install":
        names = ", ".join(str(p) for p in (args.get("packages") or [])[:3]) or "packages"
        return f"Installing {names}{inside}"
    if name == "workbench_show":
        return f"Getting a download ready{inside}" if args.get("download") else f"Getting the page ready to show{inside}"
    if name == "workbench_background":
        action = args.get("action") or "list"
        if action == "start":
            return f"Starting {str(args.get('command') or '').strip()[:60]}{inside} in the background"
        if action == "output":
            return "Checking the background program"
        return "Stopping the background program" if action == "stop" else "Looking at what's running"
    if name == "workbench_share":
        action = args.get("action") or "list"
        if action == "share":
            return f"Sharing {project or 'the project'} with {_name(args, 'with') or 'the others'}"
        if action == "take":
            return f"Taking a copy of {project or 'the shared project'}"
        return f"Stopping sharing {project}" if action == "stop" else "Looking at what's shared"
    if name == "workbench_plan":
        steps = args.get("steps") if isinstance(args.get("steps"), list) else []
        done = sum(1 for s in steps if isinstance(s, dict) and s.get("status") == "done")
        return f"Plan: {done} of {len(steps)} done" if steps else f"Reading the plan{inside}"
    return ""


def describe_tool(name: str, args) -> str:
    """A short, friendly line for a step, or "" for steps not worth saying."""
    args = args if isinstance(args, dict) else {}
    if name in ("load_tools", "ask_user"):
        return ""
    if name.startswith("workbench_"):
        return _workbench_step(name, args)
    if name in ("app_actions", "app_do"):
        from core.tools import apps
        app = apps._display(str(args.get("app") or "").strip().lower()) or "the app"
        if name == "app_actions":
            return f"Looking at what {app} can do"
        action = str(args.get("action") or "").replace("_", " ").strip()
        return f"In {app}: {action}" if action else f"Working in {app}"
    if name == "document_picture":
        into = _name(args, "file")
        return f"Making a picture for {into}" if into else "Making a picture"
    if name in DOCUMENT_STEPS:
        file = _name(args, "file", "output") or "the document"
        if name == "document_create":
            file = _name(args, "output") or "a new document"
        return DOCUMENT_STEPS[name].format(file=file)
    lowered = name.lower()
    for key, said in KEYWORD_STEPS:
        if key in lowered:
            query = str(args.get("query") or "").strip()
            if key == "web_search" and query:
                return f"Searching the web for “{query[:60]}”"
            return said
    words = lowered.replace("_", " ").strip()
    return f"Using {words}" if words else ""
