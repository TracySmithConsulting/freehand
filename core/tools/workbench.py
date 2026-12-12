"""Coding with FreeHand: the workbench (docs/design/coding.md, stage 1).

The workbench is a sealed box beside FreeHand (workbench/, the workbench
service in compose.yml) where FreeHand writes and runs programs. It has no
keys, passwords or memories, can't see the person's computer, and has no
internet yet. Each person has their own folder there, and every change is
kept as a snapshot first, so anything can be undone.

Inside the box FreeHand just works, without asking. It's off until the
owner switches it on in Settings, and children can't use it.

Settings (vault/settings.json): "workbench": {"enabled": bool, "disk_gb": 5}.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

SETTING = "workbench"
DEFAULT_GB = 5
MAX_GB = 500
URL = os.environ.get("FREEHAND_WORKBENCH_URL", "http://workbench:8080")
KEY_FILE = Path(os.environ.get("FREEHAND_WORKBENCH_KEY", "/run/workbench/token"))

TOOLS = ("workbench_project", "workbench_read", "workbench_search", "workbench_write",
         "workbench_edit", "workbench_run", "workbench_undo", "workbench_plan")

NOT_INSTALLED = ("This FreeHand doesn't have the workbench yet. It comes with FreeHand's newest version: "
                 "update FreeHand, then try again.")
OFF = "The workbench is switched off. The owner can switch it on in Settings."


def settings(s: Optional[dict] = None) -> dict:
    if s is None:
        from core import agent_config
        s = agent_config._load_settings()
    raw = s.get(SETTING) if isinstance(s.get(SETTING), dict) else {}
    try:
        gb = int(raw.get("disk_gb") or DEFAULT_GB)
    except (TypeError, ValueError):
        gb = DEFAULT_GB
    return {"enabled": bool(raw.get("enabled")), "disk_gb": max(1, min(gb, MAX_GB))}


def enabled(s: Optional[dict] = None) -> bool:
    return settings(s)["enabled"]


def save(on=None, disk_gb=None) -> dict:
    from core import agent_config
    s = agent_config._load_settings()
    current = settings(s)
    if on is not None:
        current["enabled"] = bool(on)
    if disk_gb is not None:
        try:
            gb = int(disk_gb)
        except (TypeError, ValueError):
            raise ValueError("Give the space as a whole number of GB, for example 5.")
        if not 1 <= gb <= MAX_GB:
            raise ValueError(f"Choose between 1 and {MAX_GB} GB.")
        current["disk_gb"] = gb
    s[SETTING] = current
    agent_config._save_settings(s)
    return current


def _key() -> str:
    try:
        return KEY_FILE.read_text().strip()
    except OSError:
        return ""


async def _post(body: dict) -> dict:
    """Send one request to the workbench. Tests replace this."""
    import aiohttp
    key = _key()
    if not key:
        return {"error": NOT_INSTALLED, "installed": False}
    timeout = aiohttp.ClientTimeout(total=int((body.get("args") or {}).get("timeout_seconds") or 60) + 120)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{URL}/op", json=body, headers={"Authorization": f"Bearer {key}"}) as r:
                if r.status == 401:
                    return {"error": "The workbench didn't accept FreeHand's key. Restarting FreeHand should fix it."}
                return await r.json(content_type=None)
    except aiohttp.ClientConnectorError:
        return {"error": NOT_INSTALLED, "installed": False}
    except Exception as e:
        return {"error": f"The workbench couldn't be reached: {str(e)[:120]}"}


async def call(op: str, args: Optional[dict] = None, person: Optional[str] = None) -> dict:
    from core import people
    s = settings()
    body = {"person": person or people.current(), "op": op, "args": args or {},
            "limit_bytes": s["disk_gb"] * 1024**3}
    return await _post(body)


def _refusal() -> Optional[str]:
    from core import children, people
    if not enabled():
        return OFF
    if children.is_child(people.current()):
        return "Children can't use the workbench."
    return None


async def use(tool: str, args: dict) -> dict:
    """Run one of the workbench tools for the person talking now."""
    refusal = _refusal()
    if refusal:
        return {"error": refusal}
    a = dict(args or {})
    simple = {
        "workbench_read": ("read", ("project", "path", "start_line", "lines")),
        "workbench_search": ("search", ("project", "text", "path")),
        "workbench_write": ("write", ("project", "path", "content")),
        "workbench_edit": ("edit", ("project", "path", "old", "new", "replace_all")),
        "workbench_run": ("run", ("project", "command", "timeout_seconds")),
    }
    if tool == "workbench_project":
        if (a.get("action") or "list") == "create":
            result = await call("create", {"project": a.get("name", "")})
        else:
            result = await call("projects")
    elif tool in simple:
        op, keys = simple[tool]
        result = await call(op, {k: a.get(k) for k in keys})
    elif tool == "workbench_undo":
        if (a.get("action") or "list") == "go_back":
            result = await call("undo", {"project": a.get("project", ""), "to": a.get("snapshot", "")})
        else:
            result = await call("snapshots", {"project": a.get("project", "")})
    elif tool == "workbench_plan":
        steps = a.get("steps")
        result = await call("plan", {"project": a.get("project", ""),
                                     **({"steps": steps} if isinstance(steps, list) else {})})
    else:
        return {"error": f"There's no workbench tool called {tool}."}
    return with_words(tool, a, result)


# ── Plain words (docs/design/coding.md: "changes are told, not dumped") ──

ERROR_LINE = re.compile(r"(error|exception|traceback|failed|not found|denied|no such|cannot|can't|invalid)", re.I)


def first_error(output: str) -> str:
    """The line that says what went wrong: for a Python error the last line
    of the traceback, otherwise the last line that sounds like an error."""
    lines = [l.strip() for l in (output or "").splitlines() if l.strip()]
    for line in reversed(lines):
        if ERROR_LINE.search(line) and not line.startswith(("File \"", "Traceback")):
            return line[:240]
    return lines[-1][:240] if lines else ""


def _files(changed: list) -> str:
    if not changed:
        return ""
    shown = ", ".join(changed[:6]) + (f" and {len(changed) - 6} more" if len(changed) > 6 else "")
    return f" Files: {shown}."


def _lines(n: int) -> str:
    return f"{n} line" + ("" if n == 1 else "s")


def said(tool: str, args: dict, r: dict) -> str:
    """One or two plain sentences saying what happened, for the person."""
    if not isinstance(r, dict):
        return ""
    if r.get("error"):
        return "It didn't work: " + str(r["error"])
    project = r.get("project") or args.get("project") or args.get("name") or ""
    if tool == "workbench_project":
        if r.get("created"):
            return f"Started a new project called {project}."
        names = [p["name"] for p in r.get("projects", [])]
        return ("Projects: " + ", ".join(names) + ".") if names else "There are no projects yet."
    if tool == "workbench_write":
        if r.get("new"):
            return f"Added {r.get('path')} to {project} ({_lines(r.get('lines', 0))})."
        added = sum(1 for c in r.get("changes", []) if c.startswith("+"))
        removed = sum(1 for c in r.get("changes", []) if c.startswith("-"))
        return f"Rewrote {r.get('path')} in {project}: {_lines(removed)} taken out, {_lines(added)} put in."
    if tool == "workbench_edit":
        added = sum(1 for c in r.get("changes", []) if c.startswith("+"))
        removed = sum(1 for c in r.get("changes", []) if c.startswith("-"))
        where = f" at line {r.get('at_line')}" if r.get("replaced") == 1 else f" in {r.get('replaced')} places"
        return f"Changed {r.get('path')}{where}: {_lines(removed)} taken out, {_lines(added)} put in."
    if tool == "workbench_run":
        files = _files(r.get("files_changed") or [])
        if r.get("stopped"):
            return f"Ran {r.get('command')}, but it was still going after the time limit, so it was stopped.{files}"
        if r.get("worked"):
            return f"Ran {r.get('command')}: it worked, in {r.get('seconds')} seconds.{files}"
        error = first_error(r.get("output", ""))
        return (f"Ran {r.get('command')}: it didn't work" + (f". The error was: {error}" if error else "")
                + f".{files}")
    if tool == "workbench_undo":
        if "went_back_to" in r:
            label = str(r["went_back_to"])
            return f"Put {project} back as it was: {label[0].lower() + label[1:] if label else 'the snapshot'}."
        return f"{project} has {len(r.get('snapshots', []))} snapshots to go back to."
    if tool == "workbench_plan":
        steps = r.get("plan") or []
        if not steps:
            return "There's no plan yet."
        now = next((s["step"] for s in steps if s["status"] == "doing"), "")
        return f"The plan: {r.get('done', 0)} of {len(steps)} done." + (f" Now: {now}." if now else "")
    if tool == "workbench_search":
        return f"Found it in {len(r.get('found') or [])} places." if r.get("found") else "It isn't in the project."
    return ""


def with_words(tool: str, args: dict, result: dict) -> dict:
    words = said(tool, args, result)
    if words and isinstance(result, dict):
        result = {"said": words, **result}
    return result


async def status() -> dict:
    """For the Settings page: on or off, the limit, and the space used."""
    s = settings()
    answer = await call("disk", person="owner")
    out = {**s, "installed": answer.get("installed", True) and "disk" in answer}
    if "disk" in answer:
        out["used_mb"] = answer["disk"].get("used_mb", 0)
    return out


SCHEMAS = {
    "workbench_project": {
        "description": ("The workbench: a sealed box where you write and run programs for the person (web pages, "
                        "scripts, apps). It has Linux, Python 3 and git, but no internet yet, and nothing of theirs "
                        "except their projects. List their projects, or start a new one."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["list", "create"]},
            "name": {"type": "string", "description": "The new project's name"}},
            "required": ["action"]},
    },
    "workbench_read": {
        "description": "Read a file in a workbench project (with line numbers), or list a folder (path '' for the top).",
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "path": {"type": "string"},
            "start_line": {"type": "integer"}, "lines": {"type": "integer"}},
            "required": ["project"]},
    },
    "workbench_search": {
        "description": "Find text in a workbench project's files.",
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "text": {"type": "string"},
            "path": {"type": "string", "description": "A folder or file to look in (optional)"}},
            "required": ["project", "text"]},
    },
    "workbench_write": {
        "description": "Create a file in a workbench project, or replace a whole file. A snapshot is kept first.",
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["project", "path", "content"]},
    },
    "workbench_edit": {
        "description": ("Change part of a file in a workbench project: the text to replace (old, copied from the "
                        "file) and the new text. Small differences in spaces are forgiven. A snapshot is kept first."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "path": {"type": "string"},
            "old": {"type": "string"}, "new": {"type": "string"},
            "replace_all": {"type": "boolean"}},
            "required": ["project", "path", "old", "new"]},
    },
    "workbench_run": {
        "description": ("Run a command (bash) in a workbench project's folder: a program, the tests, a build. "
                        "Says whether it worked, the output (long output keeps its start and end) and which files "
                        "changed. Tell the person in plain words what happened (the 'said' line), not the raw "
                        "output."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "command": {"type": "string"},
            "timeout_seconds": {"type": "integer", "description": "Up to 300; 60 if not given"}},
            "required": ["project", "command"]},
    },
    "workbench_undo": {
        "description": ("Undo in a workbench project. 'list' shows the snapshots (kept before every change). "
                        "'go_back' puts the files back as they were: to a snapshot, or without one, one step back."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "action": {"type": "string", "enum": ["list", "go_back"]},
            "snapshot": {"type": "string", "description": "A snapshot's id, from the list"}},
            "required": ["project", "action"]},
    },
    "workbench_plan": {
        "description": ("For a job with several steps: write the plan as a short list the person can read, and "
                        "update it as you go (give the whole list each time). Without steps, reads it."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"},
            "steps": {"type": "array", "items": {"type": "object", "properties": {
                "step": {"type": "string"}, "status": {"type": "string", "enum": ["to do", "doing", "done"]}},
                "required": ["step", "status"]}}},
            "required": ["project"]},
    },
}
