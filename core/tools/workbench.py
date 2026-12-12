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
from pathlib import Path
from typing import Optional

SETTING = "workbench"
DEFAULT_GB = 5
MAX_GB = 500
URL = os.environ.get("FREEHAND_WORKBENCH_URL", "http://workbench:8080")
KEY_FILE = Path(os.environ.get("FREEHAND_WORKBENCH_KEY", "/run/workbench/token"))

TOOLS = ("workbench_project", "workbench_read", "workbench_search", "workbench_write",
         "workbench_edit", "workbench_run", "workbench_undo")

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
    if tool == "workbench_project":
        if (a.get("action") or "list") == "create":
            return await call("create", {"project": a.get("name", "")})
        return await call("projects")
    if tool == "workbench_read":
        return await call("read", {k: a.get(k) for k in ("project", "path", "start_line", "lines")})
    if tool == "workbench_search":
        return await call("search", {k: a.get(k) for k in ("project", "text", "path")})
    if tool == "workbench_write":
        return await call("write", {k: a.get(k) for k in ("project", "path", "content")})
    if tool == "workbench_edit":
        return await call("edit", {k: a.get(k) for k in ("project", "path", "old", "new", "replace_all")})
    if tool == "workbench_run":
        return await call("run", {k: a.get(k) for k in ("project", "command", "timeout_seconds")})
    if tool == "workbench_undo":
        if (a.get("action") or "list") == "go_back":
            return await call("undo", {"project": a.get("project", ""), "to": a.get("snapshot", "")})
        return await call("snapshots", {"project": a.get("project", "")})
    return {"error": f"There's no workbench tool called {tool}."}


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
                        "changed. Tell the person in plain words what happened, not the raw output."),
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
}
