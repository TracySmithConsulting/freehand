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
         "workbench_edit", "workbench_run", "workbench_undo", "workbench_plan", "workbench_show",
         "workbench_install", "workbench_github_copy", "workbench_github_save", "workbench_share",
         "workbench_background")

NOT_INSTALLED = ("This FreeHand doesn't have the workbench yet. It comes with FreeHand's newest version: "
                 "update FreeHand, then try again.")
OFF = "The workbench is switched off. The owner can switch it on in Settings."


# Where the switch is, in the page's own words (freehand/static/index.html).
SWITCH_STEPS = ('tick "Show all settings and tools" at the top of FreeHand\'s page, then in Settings, under '
                '"Writing and running programs", tick "Let FreeHand write and run programs, in a safe box"')


def off_note(person: Optional[str] = None) -> str:
    """For the instructions when the person's words are about programs and
    the workbench is off: how to switch it on (or who can), instead of the
    AI saying it can't, or trying another way. "" when it's on."""
    from core import children, people
    person = person or people.current()
    if enabled():
        return ""
    head = ("\n\n## Making and running programs\nThe workbench, where FreeHand makes and runs programs, web "
            "pages and scripts, is switched off. If the person asks for that, ")
    if children.is_child(person):
        return head + "say kindly that it isn't for children, and offer to help another way.\n"
    if person == people.OWNER_ID:
        return (head + f"say in a sentence or two that you can, once it's switched on: {SWITCH_STEPS}. It's a "
                "sealed box with undo, and asks before using the internet. Don't try another way (such as code in "
                "a document or a note).\n")
    return (head + "say in a sentence that the owner of this FreeHand can switch it on in Settings, so they "
            "could ask them. Don't try another way.\n")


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
    }
    person = people_current()
    project = str(a.get("project") or "")
    if tool == "workbench_project":
        action = a.get("action") or "list"
        if action == "create":
            result = await call("create", {"project": a.get("name", "")})
        elif action == "map":
            result = await call("map", {"project": a.get("name") or project})
        elif action == "delete":
            result = await call("delete_project", {"project": a.get("name") or project})
        elif action == "bin":
            result = await call("bin")
        elif action == "restore":
            result = await call("restore_project", {"project": a.get("name") or project})
        elif action == "empty_bin":
            result = await call("empty_bin", {"project": a.get("name") or ""})
        else:
            result = await call("projects")
    elif tool == "workbench_edit" and not seen(person, project, a.get("path")):
        return with_words(tool, a, {"error": (
            f"Read {a.get('path')} first (workbench_read), so the change fits what's really there. "
            "FreeHand only changes files it has read in this job.")})
    elif tool in simple:
        op, keys = simple[tool]
        args_out = {k: a.get(k) for k in keys}
        if tool == "workbench_write" and not seen(person, project, a.get("path")):
            args_out["only_new"] = True
        result = await call(op, args_out)
    elif tool == "workbench_undo":
        if (a.get("action") or "list") == "go_back":
            result = await call("undo", {"project": a.get("project", ""), "to": a.get("snapshot", "")})
        else:
            result = await call("snapshots", {"project": a.get("project", "")})
    elif tool == "workbench_run":
        keys = ("project", "command", "timeout_seconds")
        result = await run({k: a.get(k) for k in keys}, internet=bool(a.get("internet")))
    elif tool == "workbench_install":
        result = await install(a.get("project", ""), a.get("packages"), a.get("kind") or "python",
                               bool(a.get("from_requirements")))
    elif tool == "workbench_github_copy":
        result = await github_copy(a.get("repo", ""), a.get("project", "") or "")
        if isinstance(result, dict) and not result.get("error"):
            found = await call("map", {"project": result.get("project")})
            if not found.get("error"):
                result["map"] = found
    elif tool == "workbench_github_save":
        result = await github_save(a)
    elif tool == "workbench_show" and a.get("app"):
        result = await show_app(a.get("project", ""), a.get("port"))
    elif tool == "workbench_show":
        result = await show(a.get("project", ""), a.get("path", "") or "", bool(a.get("download")))
    elif tool == "workbench_plan":
        result = await update_plan(person, a)
    elif tool == "workbench_share":
        result = await share_tool(person, a)
    elif tool == "workbench_background":
        action = a.get("action") or "list"
        ops = {"start": "bg_start", "output": "bg_output", "stop": "bg_stop"}
        keys = {"start": ("project", "command"), "output": ("job", "project"), "stop": ("job", "project")}
        if action in ops:
            result = await call(ops[action], {k: a.get(k) for k in keys[action] if a.get(k)})
        else:
            result = await call("bg_list")
    else:
        return {"error": f"There's no workbench tool called {tool}."}
    note(person, tool, a, result)
    return with_words(tool, a, result)


# ── Packages and the internet (stage 4) ──────────────────────────────
# The workbench has no internet. The gate (workbench/gate.py) is its only
# way out, shut until FreeHand opens it for one run, after the person said
# yes (core/agent.py asks, at every permission level). Packages are
# checked against the public list of harmful packages (OSV) first: one
# with a malware warning is refused, and so is one that couldn't be
# checked. Risky-looking commands are asked about even though they can't
# harm the computer: they usually mean the AI has gone wrong.

GATE = os.environ.get("FREEHAND_WORKBENCH_GATE", "http://workbench-gate").rstrip("/")
GATE_CONTROL_PORT, GATE_PROXY_PORT = 3129, 3128
OSV_URL = "https://api.osv.dev/v1/querybatch"
EDGE_TOOLS = ("workbench_project",  # only deleting a project, or emptying the bin
              "workbench_run", "workbench_install", "workbench_github_copy", "workbench_github_save",
              "workbench_plan",   # the plan only when it would open GitHub issues
              "workbench_share",  # only when sharing, not when looking or taking a copy
              "workbench_background")  # only a risky-looking command, as with workbench_run

_PY_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?(?:\[[A-Za-z0-9,._-]+\])?"
                      r"(?:(?:==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!_-]+)?$")
_NODE_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*(?:@[A-Za-z0-9.^~*<>=|_-]+)?$")
INSTALLS_IN_COMMAND = re.compile(
    r"\b(?:pip3?|python3?\s+-m\s+pip|uv\s+pip|poetry|pipx)\s+(?:install|add)\b"
    r"|\b(?:npm|pnpm|yarn|bun)\s+(?:install|i|add|ci)\b|\bnpx\b")

# Risky commands (the idea from Hermes's approval.py, written FreeHand's way).
RISKY = [
    (r"\brm\s+(?:-[A-Za-z]*\s+)*-[A-Za-z]*[rR][A-Za-z]*\s+(?:-[A-Za-z]*\s+)*(?:/|~|\$HOME|/\*|\.\.)(?:\s|/?$|/\*)",
     "it deletes everything in a top folder"),
    (r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b",
     "it downloads a program and runs it straight away, unseen"),
    (r"base64\s+(?:-d|--decode)\b[^|]*\|\s*(?:ba)?sh\b", "it runs hidden (encoded) commands"),
    (r"\bmkfs(?:\.\w+)?\b|\bdd\b[^\n]*\bof=/dev/|>\s*/dev/(?:sd|nvme|hd|vd)", "it writes over a disk"),
    (r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "it's a fork bomb, which jams the computer"),
    (r"\bchmod\s+(?:-R\s+)?0?777\s+/(?:\s|$)", "it opens up every file to everyone"),
    (r"\bkill\s+-9\s+-1\b|\b(?:shutdown|reboot|poweroff|halt)\b", "it stops everything that's running"),
    (r"/dev/tcp/|\b(?:nc|ncat|netcat)\b[^\n]*\s-[ec]\s", "it opens a hidden way in from outside"),
    (r"\b(?:xmrig|minerd|cpuminer|ethminer)\b", "it's a cryptocurrency miner"),
]


# A command that would carry a login out through the gate: a password or
# key in a header, on the command line, or for a site's own API.
SENDS_A_LOGIN = re.compile(
    r"authorization\s*:|(?:^|\s)(?:-u|--user)[\s=]+(?:[^\s=:][^\s:]*)?:|https?://[^\s/@'\":]*:[^\s/@'\"]+@|"
    r"wp-json|xmlrpc\.php|app(?:lication)?[_ -]?password|api[_-]?key|access[_-]?token|bearer\s+[A-Za-z0-9]",
    re.I)


def risky(command: str) -> Optional[str]:
    """Why a command looks risky, in plain words, or None."""
    for pattern, why in RISKY:
        if re.search(pattern, command or ""):
            return why
    return None


def _package_name(spec: str, kind: str) -> str:
    """The name OSV knows a package by: no version, no extras."""
    if kind == "node":
        at = spec.rfind("@")
        return spec[:at] if at > 0 else spec
    name = re.split(r"[\[=<>~!]", spec, 1)[0]
    return re.sub(r"[-_.]+", "-", name).lower()


async def _osv(queries: list) -> dict:
    """Ask the public list of harmful packages. Tests replace this."""
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        async with session.post(OSV_URL, json={"queries": queries}) as r:
            r.raise_for_status()
            return await r.json(content_type=None)


async def malware_check(names: list, kind: str) -> Optional[str]:
    """None when no package has a malware warning; otherwise why not."""
    ecosystem = "npm" if kind == "node" else "PyPI"
    try:
        found = await _osv([{"package": {"name": n, "ecosystem": ecosystem}} for n in names])
        results = found["results"]
    except Exception:
        return ("I couldn't check those packages against the list of harmful packages just now, so I "
                "didn't install them. Try again in a little while.")
    bad = [n for n, r in zip(names, results)
           if any(str(v.get("id", "")).startswith("MAL-") for v in (r or {}).get("vulns") or [])]
    if bad:
        return (f"I didn't install {', '.join(bad)}: the public list of harmful packages (OSV) says "
                f"{'it is' if len(bad) == 1 else 'they are'} malware. Check the name is spelled right; "
                "harmful packages often copy a well-known name with a small change.")
    return None


async def _requirements(project: str) -> tuple[list, Optional[str]]:
    """The packages a project's requirements.txt names."""
    got = await call("read", {"project": project, "path": "requirements.txt", "lines": 400})
    if got.get("error"):
        return [], f"{project} has no requirements.txt to install from."
    specs = []
    for line in str(got.get("text") or "").splitlines():
        line = re.sub(r"^\s*\d+\|\s?", "", line)
        line = line.split("#", 1)[0].strip().split(";", 1)[0].strip().replace(" ", "")
        if not line:
            continue
        if line.startswith("-") or "://" in line or line.startswith((".", "/")):
            return [], (f"requirements.txt in {project} has a line FreeHand can't check ({line[:60]}). "
                        "Name the packages instead.")
        specs.append(line)
    return specs, None


BUILT_IN = {"node", "nodejs", "node.js", "npm", "npx", "python", "python3", "pip", "pip3", "git"}


async def _packages(project: str, packages, kind: str, from_requirements: bool) -> tuple[list, Optional[str]]:
    if kind not in ("python", "node"):
        return [], "Say python or node for the kind of package."
    if from_requirements and kind == "python":
        specs, problem = await _requirements(project)
        if problem:
            return [], problem
    else:
        specs = [str(p).strip() for p in (packages if isinstance(packages, list) else [packages] if packages else [])]
    specs = [p for p in specs if p]
    if not specs:
        return [], "Say which packages to install."
    if len(specs) > 50:
        return [], "That's a lot of packages at once. Install up to 50 at a time."
    built_in = next((p for p in specs if _package_name(p, kind).lower() in BUILT_IN), None)
    if built_in:
        # Dec 2026: asked three times to install an npm package called
        # "nodejs", which isn't Node.js and can't install it.
        return [], (f"{built_in} isn't a package to install: Node.js (node and npm), Python 3 (python3 and "
                    "pip, in the project's .venv) and git are already in the workbench. Use them as they are.")
    pattern = _NODE_NAME if kind == "node" else _PY_NAME
    odd = [p for p in specs if not pattern.match(p)]
    if odd:
        return [], f"That doesn't look like a package name: {odd[0][:60]}."
    return specs, None


async def ask_first(tool: str, args: dict) -> Optional[dict]:
    """For core/agent.py: None when the step can just happen; {"refuse":
    words} when it mustn't; {"ask": words} when the person says yes first."""
    if tool not in EDGE_TOOLS or _refusal():
        return None   # switched off or a child: the tool itself says so
    a = dict(args or {})
    project = str(a.get("project") or "")
    if tool == "workbench_install":
        kind = str(a.get("kind") or "python")
        specs, problem = await _packages(project, a.get("packages"), kind, bool(a.get("from_requirements")))
        if problem:
            return {"refuse": problem}
        bad = await malware_check([_package_name(p, kind) for p in specs], kind)
        if bad:
            return {"refuse": bad}
        what = "Python" if kind == "python" else "Node.js"
        return {"ask": (f"Install {what} packages into the workbench project {project}: {', '.join(specs)}.\n"
                        "Each was checked against the public list of harmful packages (OSV): none is on it.\n"
                        "The workbench uses the internet only for this, and it's switched off again afterwards.")}
    if tool == "workbench_project":
        action = a.get("action") or "list"
        name = str(a.get("name") or project).strip()
        if action == "delete":
            found = await call("projects")
            if found.get("error"):
                return {"refuse": found["error"]}
            if name not in [p["name"] for p in found.get("projects") or []]:
                return {"refuse": f"There's no project called {name} in the person's workbench."}
            going = [j for j in (await call("bg_list")).get("running") or [] if j.get("project") == name]
            return {"ask": (f"Delete the workbench project {name}.\n"
                            "It goes into the workbench's bin, with its undo history, and can be brought back "
                            "until the bin is emptied." +
                            (f"\nIts {'program' if len(going) == 1 else 'programs'} running in the background "
                             "will stop." if going else ""))}
        if action == "empty_bin":
            found = await call("bin")
            if found.get("error"):
                return {"refuse": found["error"]}
            names = [i["name"] for i in found.get("bin") or []]
            if name:
                names = [n for n in names if n == name][:1]
            if not names:
                return {"refuse": (f"There's no {name} in the workbench's bin." if name else
                                   "The workbench's bin is already empty.")}
            return {"ask": (f"Empty the workbench's bin for good: {', '.join(names)}.\n"
                            "This can't be undone. It frees the space they use.")}
        return None
    if tool == "workbench_share":
        if (a.get("action") or "list") != "share":
            return None
        who = recipients(a.get("with"))
        if who.get("error"):
            return {"refuse": who["error"]}
        found = await call("projects")
        if found.get("error"):
            return {"refuse": found["error"]}
        if project not in [p["name"] for p in found.get("projects") or []]:
            return {"refuse": f"There's no project called {project} in the person's workbench."}
        they = "They" if who["ids"] == [EVERYONE] else who["name"]
        return {"ask": (f"Share a copy of your workbench project {project} with {who['name']}.\n"
                        f"{they} can take their own copy into their workbench. Your project stays yours, and "
                        "changes you make later aren't sent.\n"
                        "Installed packages (.venv, node_modules) aren't copied: they can be installed again.")}
    if tool == "workbench_plan":
        if not a.get("to_github"):
            return None
        if not github_key_status(people_current())["saved"]:
            return {"refuse": "To put the features on GitHub, FreeHand needs the person's GitHub key first."}
        found = await call("git_status", {"project": project})
        if found.get("error"):
            return {"refuse": found["error"]}
        current = await call("plan", {"project": project})
        steps = a.get("steps") if isinstance(a.get("steps"), list) else current.get("plan") or []
        had = {s["step"] for s in current.get("plan") or [] if s.get("issue")}
        new = [str(s.get("step") if isinstance(s, dict) else s)[:120] for s in steps]
        new = [t for t in new if t and t not in had]
        if not new:
            return {"refuse": "Every feature in the plan is on GitHub already."}
        listed = "\n".join(f"- {t}" for t in new[:20])
        return {"ask": (f"Open {len(new)} issue{'s' if len(new) != 1 else ''} on GitHub, in {found['repo']}, one for "
                        f"each feature of the plan:\n{listed}\nAnyone who can see the project can see them.")}
    if tool == "workbench_github_copy":
        repo = _repo_name(a.get("repo"))
        if not repo:
            return {"refuse": "Name the GitHub project as owner/name, or its github.com address."}
        name = a.get("project") or repo.split("/")[1]
        uses_key = " with your GitHub key" if github_key_status(people_current())["saved"] else ""
        return {"ask": (f"Copy the GitHub project {repo} into the workbench as {name}{uses_key}.\n"
                        "The workbench uses the internet only for this, and only to reach github.com.")}
    if tool == "workbench_github_save":
        if not github_key_status(people_current())["saved"]:
            return {"refuse": ("To save to GitHub, FreeHand needs the person's GitHub key first: on the "
                               "Workbench page, under GitHub.")}
        found = await call("git_status", {"project": project})
        if found.get("error"):
            return {"refuse": found["error"]}
        files = found.get("changed") or []
        if not files and not found.get("unsent_saves"):
            return {"refuse": f"Nothing in {project} has changed since it was copied or last saved to GitHub."}
        branch = _branch(a)
        listed = "\n".join(f"- {f['what']}: {f['path']}" for f in files[:15]) + (
            f"\n- and {len(files) - 15} more" if len(files) > 15 else "")
        pr = (f"\nThen open a pull request: {str(a.get('title') or a.get('message'))[:120]}"
              if a.get("pull_request", True) else "")
        return {"ask": (f"Save {len(files)} changed file{'s' if len(files) != 1 else ''} from the workbench "
                        f"project {project} to GitHub: {found['repo']}, branch {branch}.\n"
                        f"Description: {str(a.get('message') or '')[:200]}\n{listed}{pr}\n"
                        "Your GitHub key is used for this push only, and the workbench may reach only github.com.")}
    if tool == "workbench_background":
        if (a.get("action") or "list") != "start":
            return None
        a.pop("internet", None)  # background programs have no internet
    command = str(a.get("command") or "")
    why = risky(command)
    if a.get("internet") and INSTALLS_IN_COMMAND.search(command):
        return {"refuse": "Packages are installed with workbench_install, so they're checked for malware first."}
    if a.get("internet") and SENDS_A_LOGIN.search(command):
        # Dec 2026: the workbench was used to reach Tracy's WordPress, and
        # her application password asked for in the chat.
        return {"refuse": ("The workbench doesn't sign in to the person's sites or accounts. Use their "
                           "connected apps (app_do) instead; the key stays locked in the connection.")}
    parts = []
    if a.get("internet"):
        parts.append(f"Let the workbench use the internet for one command in {project}:\n{command[:600]}\n"
                     "It's switched off again when the command ends.")
    if why:
        parts.append(f"{'This' if parts else 'A'} command in the workbench project {project} looks risky: {why}."
                     + ("" if parts else f"\n{command[:600]}")
                     + "\nIt can't harm your computer, as the workbench is sealed off, but it usually means "
                     "the AI has gone wrong.")
    return {"ask": "\n\n".join(parts)} if parts else None


async def _gate(path: str, body: dict) -> dict:
    """Open or shut the gate. Tests replace this."""
    import aiohttp
    key = _key()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            async with session.post(f"{GATE}:{GATE_CONTROL_PORT}{path}", json=body,
                                    headers={"Authorization": f"Bearer {key}"}) as r:
                if r.status != 200:
                    return {"error": "The workbench's internet gate didn't accept FreeHand's key."}
                return await r.json(content_type=None)
    except Exception:
        return {"error": ("The workbench's internet gate isn't running, so it can't use the internet. "
                          "It comes with FreeHand's newest version.")}


async def run(args: dict, internet: bool = False) -> dict:
    """A command in the box; with the internet only when internet is True
    (core/agent.py has asked the person by then)."""
    from core import people
    if not internet:
        return await call("run", args)
    minutes = min(int(args.get("timeout_seconds") or 60), 300) / 60 + 2
    return await _through_gate("run", args, minutes)


async def _through_gate(op: str, args: dict, minutes: float, hosts: Optional[list] = None) -> dict:
    """One request to the box with the gate open for this person only (and
    only to hosts, when given), shut again straight after."""
    from core import people
    person = people.current()
    opened = await _gate("/open", {"person": person, "minutes": minutes, **({"hosts": hosts} if hosts else {})})
    if opened.get("error"):
        return opened
    host = GATE.split("://", 1)[-1]
    proxy = f"http://{opened['user']}:{opened['password']}@{host}:{GATE_PROXY_PORT}"
    try:
        result = await call(op, {**args, "proxy": proxy})
    finally:
        closed = await _gate("/close", {"person": person})
    if isinstance(result, dict) and not result.get("error"):
        result["internet_used"] = sorted((closed.get("sites") or {}).keys())
    return result


async def install(project: str, packages, kind: str = "python", from_requirements: bool = False) -> dict:
    """Install packages into a project, after the malware check (again,
    here, so it holds however this is reached)."""
    specs, problem = await _packages(project, packages, kind, from_requirements)
    if problem:
        return {"error": problem}
    bad = await malware_check([_package_name(p, kind) for p in specs], kind)
    if bad:
        return {"error": bad}
    import shlex
    names = " ".join(shlex.quote(p) for p in specs)
    if kind == "python":
        command = ("{ [ -x .venv/bin/pip ] || python3 -m venv .venv; } && "
                   f".venv/bin/pip install --disable-pip-version-check --no-input -q -- {names}")
    else:
        command = f"npm install --no-fund --no-audit --no-progress -- {names}"
    result = await run({"project": project, "command": command, "timeout_seconds": 300}, internet=True)
    if isinstance(result, dict):
        result["packages"] = specs
        result["kind"] = kind
    return result


# ── GitHub (stage 5) ─────────────────────────────────────────────────
# The person's own GitHub key (a fine-grained token), kept encrypted in the
# vault, never sent to the page or the AI. It's lent to one copy or push at
# a time, with the gate open only to github.com, and the box never keeps it
# (workbench/ops.py). Pull requests are opened from FreeHand itself.

GITHUB_API = "https://api.github.com"
KEY_FILE_NAME = "workbench-github.json"
GITHUB_KEY_HELP = "https://github.com/settings/personal-access-tokens/new"


def people_current() -> str:
    from core import people
    return people.current()


def _keys_path() -> Path:
    from core import agent_config
    return agent_config.VAULT_DIR / KEY_FILE_NAME


def _read_keys() -> dict:
    import json
    try:
        data = json.loads(_keys_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_keys(data: dict) -> None:
    import json
    path = _keys_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _github_key(person: str) -> str:
    from core.oauth.credential_store import _decrypt_secret
    entry = _read_keys().get(person) or {}
    return (_decrypt_secret(entry["key"]) or "") if entry.get("key") else ""


def github_key_status(person: str) -> dict:
    entry = _read_keys().get(person) or {}
    return {"saved": bool(entry.get("key")), "login": entry.get("login", ""), "help": GITHUB_KEY_HELP}


async def _github_api(method: str, path: str, key: str, body: Optional[dict] = None) -> tuple:
    """(status, json) from GitHub's API. Tests replace this."""
    import aiohttp
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "FreeHand", "Authorization": f"Bearer {key}",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.request(method, GITHUB_API + path, headers=headers, json=body) as r:
                return r.status, await r.json(content_type=None)
    except Exception:
        return None, None


async def save_github_key(person: str, key: str) -> dict:
    import time
    from core.oauth.credential_store import _encrypt_secret
    key = (key or "").strip()
    if not key or len(key) > 300 or any(c.isspace() for c in key):
        return {"error": "Paste the whole GitHub key, with nothing else."}
    status_code, me = await _github_api("GET", "/user", key)
    if status_code == 401:
        return {"error": "GitHub didn't accept that key. Check it's copied in full and hasn't run out."}
    if status_code != 200 or not isinstance(me, dict) or not me.get("login"):
        return {"error": "GitHub couldn't be reached to check the key. Try again in a minute."}
    data = _read_keys()
    data[person] = {"key": _encrypt_secret(key), "login": me["login"], "id": me.get("id"),
                    "saved": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    _write_keys(data)
    return github_key_status(person)


def forget_github_key(person: str) -> dict:
    data = _read_keys()
    if data.pop(person, None) is not None:
        _write_keys(data)
    return github_key_status(person)


def _repo_name(value) -> str:
    if len(str(value or "")) > 300:   # longer than any project on GitHub, and slow to look through
        return ""
    m = re.search(r"(?:github\.com[/:])?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$", str(value or "").strip())
    return f"{m.group(1)}/{m.group(2)}" if m and m.group(2) not in (".", "..") else ""


def _branch(a: dict) -> str:
    """The branch to save to: the one asked for, or one named after the
    change (the same every time for the same request, so what's approved
    is what's done)."""
    given = str(a.get("branch") or "").strip()
    if given:
        return given
    words = re.sub(r"[^a-z0-9]+", "-", str(a.get("message") or "changes").lower()).strip("-")[:40].strip("-")
    return "freehand/" + (words or "changes")


async def github_copy(repo: str, project: str = "") -> dict:
    name = _repo_name(repo)
    if not name:
        return {"error": "Name the GitHub project as owner/name, or its github.com address."}
    project = project or name.split("/")[1]
    key = _github_key(people_current())
    return await _through_gate("clone", {"project": project, "url": f"https://github.com/{name}", "key": key},
                               6, hosts=["github.com"])


async def github_save(a: dict) -> dict:
    person = people_current()
    key = _github_key(person)
    if not key:
        return {"error": "Add a GitHub key first: on the Workbench page, under GitHub."}
    entry = _read_keys().get(person) or {}
    login, uid = entry.get("login") or "FreeHand", entry.get("id")
    email = f"{uid}+{login}@users.noreply.github.com" if uid else f"{login}@users.noreply.github.com"
    branch = _branch(a)
    project = str(a.get("project") or "")
    saved = await _through_gate("git_save", {"project": project, "message": a.get("message", ""), "branch": branch,
                                             "author_name": login, "author_email": email, "key": key},
                                6, hosts=["github.com"])
    if saved.get("error") or not a.get("pull_request", True):
        return saved
    status_code, info = await _github_api("GET", f"/repos/{saved['repo']}", key)
    base = (info or {}).get("default_branch") if status_code == 200 else None
    if not base or base == branch:
        return saved
    status_code, made = await _github_api("POST", f"/repos/{saved['repo']}/pulls", key, {
        "title": str(a.get("title") or a.get("message") or "Changes from FreeHand")[:200],
        "head": branch, "base": base,
        "body": str(a.get("description") or a.get("message") or "")[:5000] + await _closes(project)
        + "\n\nMade with FreeHand's workbench."})
    if status_code == 201 and isinstance(made, dict):
        saved["pull_request"] = {"number": made.get("number"), "url": made.get("html_url")}
    elif status_code == 422:
        saved["pull_request_note"] = "A pull request for this branch is already open, so the save went into it."
    else:
        saved["pull_request_note"] = ("The changes are on GitHub, but the pull request couldn't be opened. Check "
                                      "the key may open pull requests (Pull requests: read and write).")
    return saved


# ── Sharing between the people on one FreeHand (team folder) ──────
# "Share this with Sam" asks first, then the workbench keeps a copy in its
# team folder (workbench/service.py) and Sam gets a notice. Sam's "take a
# copy" makes it Sam's own project. Copies don't stay in step: each person
# changes their own. Children don't have the workbench, so nothing is
# shared with them.

EVERYONE = "*"
EVERYONE_WORDS = {"everyone", "everybody", "all", "team", "the team", "everyone here", "*"}


def _who(person_id: str) -> str:
    from core import people
    found = people.get(person_id)
    return found["name"] if found else person_id


def recipients(words) -> dict:
    """{"ids", "name"} for who the person means, or {"error"}."""
    from core import children, people
    me = people.current()
    w = str(words or "").strip()
    if not w:
        return {"error": "Say who to share it with: someone's name, or everyone."}
    if w.lower() in EVERYONE_WORDS:
        return {"ids": [EVERYONE], "name": "everyone on this FreeHand"}
    low = w.lower()
    found = [p for p in people.list_people()
             if low in (p["id"], p["name"].lower(), (p["name"].lower().split() or [""])[0])]
    others = [p for p in found if p["id"] != me]
    if not others:
        return {"error": "That's the person's own workbench." if found else
                f"There's nobody called {w} on this FreeHand."}
    if len(others) > 1:
        return {"error": f"More than one person is called {w}: " + ", ".join(p["name"] for p in others)
                + ". Say which."}
    if children.is_child(others[0]["id"]):
        return {"error": f"{others[0]['name']} is a child, and children don't have the workbench."}
    return {"ids": [others[0]["id"]], "name": others[0]["name"]}


def _tell(ids: list, me: str, project: str) -> None:
    """A notice for whoever it was shared with, so they know it's there."""
    from core import children, notices, people
    if ids == [EVERYONE]:
        ids = [p["id"] for p in people.list_people() if p["id"] != me and not children.is_child(p["id"])]
    for pid in ids:
        notices.add(f"{_who(me)} shared the workbench project {project} with you. To get your own copy, "
                    f"ask FreeHand: take a copy of the workbench project {project}.",
                    title="Shared with you", person=pid)


async def share_tool(person: str, a: dict) -> dict:
    action = a.get("action") or "list"
    project = str(a.get("project") or "")
    if action == "share":
        who = recipients(a.get("with"))
        if who.get("error"):
            return {"error": who["error"]}
        result = await call("share", {"project": project, "to": who["ids"], "from_name": _who(person)})
        if not result.get("error"):
            _tell(who["ids"], person, result["shared"]["project"])
            result["with_name"] = who["name"]
        return result
    if action == "take":
        return await call("take", {"project": project, "from": a.get("from") or "", "name": a.get("name") or ""})
    if action == "stop":
        return await call("unshare", {"project": project})
    result = await call("shared")
    for item in result.get("by_you") or []:
        item["with"] = "everyone" if EVERYONE in item["to"] else ", ".join(_who(t) for t in item["to"])
    return result


# ── Working well (stage 6) ───────────────────────────────────────────
# Good code needs a clear goal, small pieces, looking before changing, and
# proof that it works. A strong model does much of that unasked; a weaker
# one doesn't. So FreeHand gives every model the same way of working, and
# the tools hold it to the parts that matter most: a file is read before
# it's changed, and a feature is done only after something ran and worked
# since the last change. The reply then says what was checked.

WAY_OF_WORKING = """

How to work in the workbench (this matters more than speed):
1. Know the goal. Before a new job that's more than a small change, ask the person (ask_user) up to three short questions: what it should do, who will use it, and how they'll know it works. Save the answers as the plan's goal. Don't ask them technical questions they can't judge: choose sensibly and say what you chose.
2. Break it into features. For a bigger job, the plan is a list of small features, each one something that can be tried on its own, with its check (how you'll know it works). Work on one feature at a time. If the project came from GitHub and the person has a GitHub key, you may offer to put the features on GitHub as issues (workbench_plan with to_github).
3. Look before changing. In a project you didn't write in this job, look at its map first (workbench_project, action map) and read a file before changing it. Use only files, functions and packages you've seen in the project or know for certain exist; never guess a name.
4. Prove it. After a change, run something that shows it works: the project's tests, the program, or a quick check that exercises the change. The check must run the project's own code (a web page's JavaScript with node, Python with python3), never a copy of its logic rewritten for the test. Mark a feature done only after that; FreeHand won't accept it otherwise. When something fails, read the error, fix the cause and run it again. After three tries at the same problem, stop and tell the person plainly what's wrong.
5. Code only. The workbench isn't for reaching the person's own sites or accounts (posting to their blog, their email): their connected apps do that (app_do), with the key kept locked away. Never ask for a password or key to use in the workbench.
6. Programs that keep running (a web server, a watcher) are started with workbench_background, not workbench_run: workbench_run waits for a command to end and stops what it left running. A server listens on the port in $PORT (each person has 10 ports of their own, listed in $FREEHAND_PORTS; other ports are someone else's, and a program listening there is stopped). Check a background program's output to see it started properly, and stop it when it's no longer needed.
7. Be honest in the reply. Say what you checked and how, and what you couldn't check. Never say it works if you didn't see it work."""

WEAKER_MODEL = re.compile(r"(haiku|mini|nano|small|lite|tiny|flash-8b|gemma|phi-?\d|"
                          r"(^|[^0-9.])(0?\.?[1-9]|1[0-4])b($|[^a-z]))", re.I)
MODEL_NOTE = ("\n8. This FreeHand uses {model}, a smaller AI model. Once, in one short sentence, tell the person "
              "that coding goes better with a stronger model, which the owner can choose in Settings.")
PROVE_NUDGE = ("You changed {what} but nothing has run and worked since. Before you answer, run something that "
               "shows the change works (workbench_run). If it truly can't be run, say plainly in your reply "
               "what isn't checked yet.")

_seen: dict = {}       # (person, project) -> paths read or written in this job
_changed: dict = {}    # (person, project) -> the change count when it last changed, unproven
_proof: dict = {}      # (person, project) -> the last command that ran and worked after a change
_told_model: dict = {} # person -> the day they were told about their model
_changes = [0]


def _path(path) -> str:
    text = str(path or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def seen(person: str, project: str, path) -> bool:
    return _path(path) in _seen.get((person, project), set())


def weaker_model(model: str) -> bool:
    return bool(WEAKER_MODEL.search(str(model or "")))


def way_of_working(person: str, model: str) -> str:
    """What's added to the AI's instructions whenever the workbench tools
    are offered."""
    import datetime
    text = WAY_OF_WORKING
    today = datetime.date.today().isoformat()
    if weaker_model(model) and _told_model.get(person) != today:
        _told_model[person] = today
        text += MODEL_NOTE.format(model=model)
    return text


def change_mark() -> int:
    """Where the changes count stands; unproven_since(person, mark) then
    tells what changed after it without a working run."""
    return _changes[0]


def unproven_since(person: str, mark: int) -> list:
    return sorted(p for (who, p), at in _changed.items() if who == person and at > mark)


def note(person: str, tool: str, a: dict, r: dict) -> None:
    """Keep track of what was read, changed and proved, per person and project."""
    if not isinstance(r, dict) or r.get("error"):
        return
    project = str(r.get("project") or a.get("project") or "")
    key = (person, project)
    if len(_seen) > 500:
        _seen.clear()
    if tool in ("workbench_read", "workbench_write", "workbench_edit"):
        _seen.setdefault(key, set()).add(_path(r.get("path") or a.get("path")))
    changed = tool in ("workbench_write", "workbench_edit") or (
        tool == "workbench_undo" and (a.get("action") or "list") == "go_back")
    if tool == "workbench_undo" and changed:
        _seen.pop(key, None)  # the files are as they were: read them again
    if tool == "workbench_run":
        if r.get("worked") and not r.get("files_changed"):
            _proof[key] = str(r.get("command") or a.get("command") or "")[:200]
            _changed.pop(key, None)
        elif r.get("files_changed"):
            changed = True
    if changed:
        _changes[0] += 1
        _changed[key] = _changes[0]
        _proof.pop(key, None)


async def update_plan(person: str, a: dict) -> dict:
    project = str(a.get("project") or "")
    steps, goal = a.get("steps"), a.get("goal")
    if not isinstance(steps, list) and not isinstance(goal, dict) and not a.get("to_github"):
        return await call("plan", {"project": project})
    current = await call("plan", {"project": project})
    if current.get("error"):
        return current
    out = {"project": project}
    if isinstance(steps, list):
        was_done = {s["step"] for s in current.get("plan") or [] if s["status"] == "done"}
        now_done = [str(s.get("step") or "").strip()[:200] for s in steps
                    if isinstance(s, dict) and s.get("status") == "done"]
        newly = [t for t in now_done if t and t not in was_done]
        if newly:
            key = (person, project)
            if key in _changed or key not in _proof:
                check = next((str(s.get("check")) for s in steps if isinstance(s, dict)
                              and str(s.get("step") or "").strip()[:200] == newly[0] and s.get("check")), "")
                return {"error": (f"Before marking \"{newly[0]}\" done, run something that shows it works"
                                  + (f" (its check: {check})" if check else "") + ". Then mark it done.")}
            out["proofs"] = {t: _proof[key] for t in newly}
        out["steps"] = [{k: v for k, v in s.items() if k in ("step", "status", "check")} if isinstance(s, dict)
                        else s for s in steps]
    if isinstance(goal, dict):
        out["goal"] = goal
    result = await call("plan", out)
    if a.get("to_github") and not result.get("error"):
        result = await _plan_to_github(person, project, result)
    return result


async def _plan_to_github(person: str, project: str, plan: dict) -> dict:
    key = _github_key(person)
    found = await call("git_status", {"project": project})
    if not key or found.get("error"):
        return {**plan, "github_note": "The features couldn't be put on GitHub: " + (
            found.get("error") or "there's no GitHub key.")}
    repo, goal, made = found["repo"], plan.get("goal") or {}, {}
    for step in plan.get("plan") or []:
        if step.get("issue"):
            continue
        body = (f"Part of: {goal['what']}\n\n" if goal.get("what") else "") + (
            f"How we'll know it works: {step['check']}\n\n" if step.get("check") else "") + "From FreeHand's workbench plan."
        status_code, issue = await _github_api("POST", f"/repos/{repo}/issues", key,
                                               {"title": step["step"][:200], "body": body})
        if status_code != 201 or not isinstance(issue, dict):
            plan["github_note"] = ("Some features couldn't be put on GitHub. Check the key may open issues "
                                   "(Issues: read and write).")
            break
        made[step["step"]] = issue.get("number")
    if made:
        plan = {**(await call("plan", {"project": project, "issues": made})), **(
            {"github_note": plan["github_note"]} if plan.get("github_note") else {})}
        plan["issues_opened"] = len(made)
        plan["repo"] = repo
    return plan


async def _closes(project: str) -> str:
    """'Closes #n' for the plan's done features that are GitHub issues, so
    merging the pull request closes them."""
    found = await call("plan", {"project": project})
    numbers = [s["issue"] for s in found.get("plan") or [] if s.get("issue") and s["status"] == "done"]
    return ("\n\n" + "\n".join(f"Closes #{n}" for n in numbers)) if numbers else ""


# ── Showing results (stage 3): signed links to a page or a download ──
# A link names one person's project and lasts LINK_HOURS. It's signed with a
# key only FreeHand has (vault/workbench-links.key), so it can't be made up
# or changed to reach someone else's project. The page is served with the
# browser's sandbox (server.py), so whatever it does, it can't reach
# FreeHand, its key or anything else on FreeHand's address.

LINK_HOURS = 12
VIEW_PATH = "/workbench-view"


def _link_key() -> bytes:
    import secrets
    from core import agent_config
    path = agent_config.VAULT_DIR / "workbench-links.key"
    try:
        key = path.read_bytes().strip()
        if len(key) >= 32:
            return key
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(48).encode()
    path.write_bytes(key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def make_token(person: str, project: str, hours: float = LINK_HOURS, now: Optional[float] = None,
               port: Optional[int] = None) -> str:
    """port: a link to a running app on that port (APP_PATH), not to files."""
    import base64
    import hashlib
    import hmac
    import json
    import time
    fields = {"p": person, "j": project, "e": int((now or time.time()) + hours * 3600)}
    if port:
        fields["o"] = int(port)
    body = json.dumps(fields, separators=(",", ":")).encode()
    part = base64.urlsafe_b64encode(body).decode().rstrip("=")
    sig = hmac.new(_link_key(), part.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{part}.{sig}"


def read_token(token: str, now: Optional[float] = None) -> Optional[tuple[str, str]]:
    """(person, project) for a good, unexpired link to files; None otherwise."""
    found = _read_token(token, now)
    return None if not found or found.get("o") else (str(found.get("p") or ""), str(found.get("j") or ""))


def read_app_token(token: str, now: Optional[float] = None) -> Optional[tuple[str, str, int]]:
    """(person, project, port) for a good, unexpired link to a running app."""
    found = _read_token(token, now)
    if not found or not isinstance(found.get("o"), int):
        return None
    return str(found.get("p") or ""), str(found.get("j") or ""), found["o"]


def _read_token(token: str, now: Optional[float] = None) -> Optional[dict]:
    import base64
    import hashlib
    import hmac
    import json
    import time
    part, _, sig = (token or "").partition(".")
    if not part or len(sig) != 32:
        return None
    good = hmac.new(_link_key(), part.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(good, sig):
        return None
    try:
        body = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except ValueError:
        return None
    if not isinstance(body, dict) or int(body.get("e") or 0) < (now or time.time()):
        return None
    return body


def link(person: str, project: str, path: str = "", download: bool = False, whole: bool = False) -> str:
    """whole: the whole project as a zip file."""
    from urllib.parse import quote
    from core import security
    base = security._get_approval_base_url()
    tail = quote(path.strip().lstrip("/"), safe="/") if path and not whole else ""
    url = f"{base}{VIEW_PATH}/{make_token(person, project)}/{tail}"
    return url + ("?zip=1" if whole else "?download=1" if download else "")


APP_PATH = "/workbench-app"


def app_link(person: str, project: str, port: int) -> str:
    from core import security
    return f"{security._get_approval_base_url()}{APP_PATH}/{make_token(person, project, port=port)}/"


async def show_app(project: str, port: Optional[int] = None) -> dict:
    """A link to a web app running in the background (its own server)."""
    from core import people
    found = await call("app_ports")
    if found.get("error"):
        return found
    ports = found.get("ports") or []
    if port:
        if int(port) not in ports:
            return {"error": f"Nothing is listening on port {port}. Start the app first (workbench_background), "
                             "listening on $PORT."}
        ports = [int(port)]
    if not ports:
        return {"error": "No app of the person's is running. Start it with workbench_background, listening on "
                         "$PORT, check its output, then show it."}
    if len(ports) > 1:
        return {"error": f"Apps are running on ports {', '.join(map(str, ports))}. Say which port to show."}
    return {"project": project, "port": ports[0], "url": app_link(people.current(), project, ports[0]),
            "kind": "the running app", "hours": LINK_HOURS, "until": _until()}


ABSOLUTE_IN_HTML = re.compile(rb"""((?:href|src|action|formaction|poster)\s*=\s*["']?)/(?!/)""", re.I)
ABSOLUTE_IN_CSS = re.compile(rb"""(url\(\s*["']?)/(?!/)""", re.I)
APP_REQUEST_HEADERS = ("accept", "accept-language", "content-type", "cookie", "range", "if-none-match",
                       "if-modified-since", "x-requested-with")
APP_ANSWER_HEADERS = ("content-type", "location", "set-cookie", "etag", "last-modified", "content-range",
                      "accept-ranges", "content-disposition")


def app_body(data: bytes, content_type: str, prefix: str) -> bytes:
    """Links in the app's pages that start with / go back through the link
    (the app thinks it's at the top of its own site)."""
    kind = (content_type or "").split(";")[0].strip().lower()
    head = prefix.rstrip("/").encode() + b"/"
    if kind in ("text/html", "application/xhtml+xml"):
        data = ABSOLUTE_IN_CSS.sub(lambda m: m.group(1) + head, ABSOLUTE_IN_HTML.sub(lambda m: m.group(1) + head, data))
    elif kind == "text/css":
        data = ABSOLUTE_IN_CSS.sub(lambda m: m.group(1) + head, data)
    return data


# A browser shares cookies between everything on one computer's name, so
# a visit can carry cookies from other programs on localhost. The app's
# own cookies are kept under this name, and only those go back to it.
APP_COOKIE = "fhapp-"


def app_request_headers(headers) -> dict:
    """The visitor's headers that go on to the app: a short list, and of
    the cookies, only the ones the app set itself."""
    out = {}
    for name, value in headers:
        low = name.lower()
        if low not in APP_REQUEST_HEADERS:
            continue
        if low == "cookie":
            own = [c.strip()[len(APP_COOKIE):] for c in value.split(";") if c.strip().startswith(APP_COOKIE)]
            if not own:
                continue
            value = "; ".join(own)
        out[name] = value
    return out


def app_answer_headers(headers: list, prefix: str, port: int) -> list:
    """The app's own headers that are passed back: a redirect goes back
    through the link, and a cookie stays with this link only (so one
    person's app never sees another's)."""
    out = []
    for name, value in headers or []:
        low = name.lower()
        if low not in APP_ANSWER_HEADERS:
            continue
        if low == "location":
            for start in (f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"):
                if value.startswith(start):
                    value = value[len(start):] or "/"
            if value.startswith("/") and not value.startswith("//"):
                value = prefix.rstrip("/") + value
        if low == "set-cookie":
            parts = [p for p in value.split(";") if p.strip().split("=", 1)[0].strip().lower()
                     not in ("path", "domain")]
            value = APP_COOKIE + ";".join(parts).strip() + f"; Path={prefix.rstrip('/')}/"
        out.append((name, value))
    return out


async def show(project: str, path: str = "", download: bool = False) -> dict:
    """A link for the person: the page (a project's index.html, or a file),
    or a download. Checked first, so the link isn't to nothing."""
    from core import people
    person = people.current()
    if download and not path:
        found = await call("projects")
        if found.get("error"):
            return found
        if project not in [p["name"] for p in found.get("projects", [])]:
            return {"error": f"There's no project called {project}."}
        return {"project": project, "url": link(person, project, whole=True),
                "kind": "the whole project, as a zip file", "hours": LINK_HOURS, "until": _until()}
    checked = await call("fetch", {"project": project, "path": path})
    if checked.get("error"):
        return {"error": checked["error"]}
    shown = checked.get("path") or path
    return {"project": project, "path": shown, "url": link(person, project, shown, download=download),
            "kind": "a download" if download else "the page", "hours": LINK_HOURS, "until": _until()}


def _until(hours: float = LINK_HOURS) -> str:
    """When a link made now runs out, in the person's own time, so the AI
    has no reason to guess (Dec 2026: it told Tracy links had "expired"
    minutes after making them)."""
    import datetime
    from core import scheduler
    when = datetime.datetime.now(scheduler.local_tz()) + datetime.timedelta(hours=hours)
    return when.strftime("%H:%M on %d %B").lstrip("0")


def _when(iso: str) -> str:
    """When something happened, in the person's own time: "14 December, 19:04"."""
    import datetime
    from core import scheduler
    try:
        when = datetime.datetime.fromisoformat(iso).astimezone(scheduler.local_tz())
    except (TypeError, ValueError):
        return str(iso)
    return when.strftime("%d %B, %H:%M").lstrip("0")


LINK_IN_TEXT = re.compile(r"(/workbench-(?:view|app)/)([A-Za-z0-9_-]{8,}\.[A-Za-z0-9]*)(/)")


def fix_links(text: str, person: str) -> str:
    """Workbench links in a reply, made right. The AI copies a link out by
    hand, and a long one can come out with characters missing (Dec 2026:
    two letters dropped, and the link didn't open). Any link in the reply
    that FreeHand wouldn't accept is made again, for the same project, for
    the person it's for: never anyone else's."""
    import base64
    import json

    def mend(m):
        token = m.group(2)
        if _read_token(token):
            return m.group(0)
        part = token.partition(".")[0]
        try:
            body = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        except ValueError:
            return m.group(0)
        if not isinstance(body, dict) or str(body.get("p") or "") != person or not body.get("j"):
            return m.group(0)
        port = body.get("o") if isinstance(body.get("o"), int) and m.group(1) == f"{APP_PATH}/" else None
        return m.group(1) + make_token(person, str(body["j"]), port=port) + m.group(3)
    return LINK_IN_TEXT.sub(mend, text or "") if "/workbench-" in (text or "") else text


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
        if "files_count" in r:
            kinds = ", ".join(list((r.get("kinds") or {}).keys())[:4])
            return (f"{project} has {r['files_count']} files" + (f", mostly {kinds}" if kinds else "") +
                    (f", and {r['tests_count']} test files." if r.get("tests_count") else ", and no tests."))
        if r.get("created"):
            return f"Started a new project called {project}."
        if r.get("deleted"):
            return f"Deleted {project}. It's in the workbench's bin, and can be brought back until the bin is emptied."
        if r.get("restored"):
            return f"Brought {project} back from the bin" + (
                ", with a new name because the old one was taken." if r.get("renamed") else ".")
        if "emptied" in r:
            return (f"Emptied the bin for good: {', '.join(r['emptied'])}. That freed {r.get('freed_mb', 0)} MB."
                    if r["emptied"] else "The bin was already empty.")
        if "bin" in r:
            items = r["bin"]
            return ("In the workbench's bin: " + ", ".join(
                f"{i['name']} (deleted {_when(i['deleted'])})" for i in items) + ".") if items else "The bin is empty."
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
    if tool == "workbench_github_copy":
        tests = (r.get("map") or {}).get("tests_count")
        return (f"Copied {r.get('copied_from')} into the workbench as {r.get('project')}: "
                f"{r.get('files')} files, on the {r.get('branch')} branch"
                + (f", with {tests} test files." if tests else "."))
    if tool == "workbench_github_save":
        out = (f"Saved {r.get('files_count')} file{'s' if r.get('files_count') != 1 else ''} to GitHub: "
               f"{r.get('repo')}, branch {r.get('branch')}.")
        if r.get("pull_request"):
            out += f" Pull request: {r['pull_request'].get('url')}"
        elif r.get("pull_request_note"):
            out += " " + r["pull_request_note"]
        return out
    if tool == "workbench_install":
        names = ", ".join(r.get("packages") or [])
        if r.get("worked"):
            return f"Installed {names} into {project}." + (
                " Run Python programs with .venv/bin/python." if r.get("kind") == "python" else "")
        error = first_error(r.get("output", ""))
        return f"Couldn't install {names}" + (f". The error was: {error}" if error else "") + "."
    if tool == "workbench_undo":
        if "went_back_to" in r:
            label = str(r["went_back_to"])
            return f"Put {project} back as it was: {label[0].lower() + label[1:] if label else 'the snapshot'}."
        return f"{project} has {len(r.get('snapshots', []))} snapshots to go back to."
    if tool == "workbench_plan":
        steps = r.get("plan") or []
        goal = (r.get("goal") or {}).get("what")
        if not steps:
            return f"The goal: {goal}. No features yet." if goal else "There's no plan yet."
        now = next((s["step"] for s in steps if s["status"] == "doing"), "")
        out = f"The plan: {r.get('done', 0)} of {len(steps)} features done." + (f" Now: {now}." if now else "")
        if r.get("issues_opened"):
            out += f" Opened {r['issues_opened']} GitHub issues in {r.get('repo')}."
        if r.get("github_note"):
            out += " " + r["github_note"]
        return out
    if tool == "workbench_background":
        if r.get("ended"):
            error = first_error(r.get("output", ""))
            return (f"Started {r.get('command')}, but it ended straight away"
                    + (" (it worked, but didn't keep running)." if r.get("worked") else
                       (f". The error was: {error}." if error else ", so it didn't work.")))
        if r.get("job") and "stops_in_hours" in r:
            return (f"Started {r.get('command')} in the background (number {r['job']}). It keeps running until "
                    f"you say stop, or for {r['stops_in_hours']} hours at most."
                    + (f" Its port is {r['port']}." if r.get("port") else ""))
        if r.get("stopped"):
            return f"Stopped {r.get('command')} in {r.get('project')}."
        if "output" in r:
            state = "It's still running." if r.get("running") else (r.get("why_stopped") or "It has stopped.")
            error = first_error(r.get("output", ""))
            real = error and ERROR_LINE.search(error)  # not just the last line printed
            return state + (f" The last error was: {error}." if real else "")
        items = r.get("running") or []
        if not items:
            return "Nothing is running in the background."
        return "Running in the background: " + "; ".join(
            f"{i['command']} in {i['project']} (number {i['job']}, stops in {i['stops_in_minutes']} minutes)"
            for i in items) + "."
    if tool == "workbench_share":
        if r.get("shared"):
            return (f"Shared a copy of {r['shared']['project']} with {r.get('with_name')}. They've been told, and "
                    "can take their own copy." + (" It replaces the copy shared before." if r.get("again") else ""))
        if r.get("taken"):
            return f"Copied {r.get('from_name')}'s project into your workbench as {r.get('project')}."
        if "stopped" in r:
            return f"Stopped sharing {r.get('project')}. Copies people already took are theirs."
        mine = [f"{i['project']} (with {i.get('with')})" for i in r.get("by_you") or []]
        theirs = [f"{i['project']} from {i['from_name']}" for i in r.get("with_you") or []]
        out = ("Shared with you: " + ", ".join(theirs) + ".") if theirs else "Nothing is shared with you."
        return out + (" You're sharing: " + ", ".join(mine) + "." if mine else "")
    if tool == "workbench_search":
        return f"Found it in {len(r.get('found') or [])} places." if r.get("found") else "It isn't in the project."
    if tool == "workbench_show":
        where = "" if "localhost" not in str(r.get("url")) and "127.0.0.1" not in str(r.get("url")) else \
            " It opens on the computer FreeHand runs on."
        what = r.get("kind", "the page")
        name = f" ({r['path']})" if r.get("path") and what != "the page" else ""
        until = f", until {r['until']}" if r.get("until") else ""
        return (f"Here's {what}{name}: {r.get('url')} The link works for {r.get('hours', LINK_HOURS)} hours{until}. "
                f"Give it exactly as it is.{where}")
    return ""


def with_words(tool: str, args: dict, result: dict) -> dict:
    words = said(tool, args, result)
    if words and isinstance(result, dict) and result.get("internet_used") and tool == "workbench_run":
        words += " It used the internet: " + ", ".join(result["internet_used"][:5]) + "."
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
                        "scripts, apps). It has Linux, Python 3, Node.js (node, npm) and git, and nothing of theirs except their projects. "
                        "It has no internet unless the person says yes (workbench_install for packages). List their projects, start a new one, "
                        "or map one (what's in it and how it runs: look at the map before changing a project you didn't write). "
                        "Delete a project the person no longer wants (it goes into the workbench's bin, after asking "
                        "them); see what's in the bin, bring one back (restore), or empty the bin for good to free "
                        "space (asks them; with a name, only that one)."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["list", "create", "map", "delete", "bin", "restore", "empty_bin"]},
            "name": {"type": "string", "description": "The project's name"}},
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
                        "output. The workbench has no internet unless internet is true, which asks the person "
                        "first. Install packages with workbench_install instead."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "command": {"type": "string"},
            "timeout_seconds": {"type": "integer", "description": "Up to 300; 60 if not given"},
            "internet": {"type": "boolean", "description": "Only if the command needs the internet; asks first"}},
            "required": ["project", "command"]},
    },
    "workbench_github_copy": {
        "description": ("Copy a GitHub project into the workbench, to work on it. Public projects need no key; "
                        "private ones use the person's GitHub key. Asks the person first."),
        "parameters": {"type": "object", "properties": {
            "repo": {"type": "string", "description": "owner/name, or its github.com address"},
            "project": {"type": "string", "description": "The workbench project's name; the GitHub name if not given"}},
            "required": ["repo"]},
    },
    "workbench_github_save": {
        "description": ("Save a copied project's changes to GitHub: one save (commit) with a description, pushed "
                        "to a branch (a new freehand/... branch if not given; never overwriting anything), and a "
                        "pull request unless pull_request is false. Asks the person first, listing the files. "
                        "Needs the person's GitHub key."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"},
            "message": {"type": "string", "description": "What changed, in a short sentence"},
            "branch": {"type": "string"},
            "pull_request": {"type": "boolean", "description": "true if not given"},
            "title": {"type": "string", "description": "The pull request's title; the message if not given"},
            "description": {"type": "string", "description": "The pull request's description"}},
            "required": ["project", "message"]},
    },
    "workbench_install": {
        "description": ("Install packages into a workbench project: Python (into the project's .venv; run "
                        "programs with .venv/bin/python) or Node.js. Each package is checked against the public "
                        "list of harmful packages first, and the person is asked before the workbench uses the "
                        "internet. Use exact, well-known package names."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"},
            "packages": {"type": "array", "items": {"type": "string"},
                         "description": "Names, optionally with a version, e.g. flask or requests==2.32.3"},
            "kind": {"type": "string", "enum": ["python", "node"], "description": "python if not given"},
            "from_requirements": {"type": "boolean", "description": "Install what the project's requirements.txt lists"}},
            "required": ["project"]},
    },
    "workbench_undo": {
        "description": ("Undo in a workbench project. 'list' shows the snapshots (kept before every change). "
                        "'go_back' puts the files back as they were: to a snapshot, or without one, one step back."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"}, "action": {"type": "string", "enum": ["list", "go_back"]},
            "snapshot": {"type": "string", "description": "A snapshot's id, from the list"}},
            "required": ["project", "action"]},
    },
    "workbench_show": {
        "description": ("Show the person what you made: a link that opens a web page from a workbench project in "
                        "their browser (the project's index.html, or another file), or a download of a file or, "
                        "with no path, the whole project as a zip. With app: true, a link to a web app that's "
                        "running with its own server (started with workbench_background, listening on $PORT); "
                        "its pages' links should be relative (static/app.css, not /static/app.css) to work "
                        "everywhere. Give them the link."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"},
            "path": {"type": "string", "description": "A file; leave out for the project's index.html"},
            "download": {"type": "boolean", "description": "Download instead of opening"},
            "app": {"type": "boolean", "description": "A running web app, not files"},
            "port": {"type": "integer", "description": "The app's port, if more than one is running"}},
            "required": ["project"]},
    },
    "workbench_background": {
        "description": ("Programs that keep running in a workbench project: a web server, a watcher, a long "
                        "build. 'start' runs a command in the background (if it ends at once you're told, like "
                        "a run); 'output' shows what it has printed; 'stop' stops it; 'list' shows what's "
                        "running. At most 3 at once; each stops by itself after 4 hours. No internet. A server must "
                        "listen on the port in $PORT (the person's own ports are in $FREEHAND_PORTS)."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["list", "start", "output", "stop"]},
            "project": {"type": "string"},
            "command": {"type": "string", "description": "To start: the command"},
            "job": {"type": "string", "description": "A running program's number, from start or list"}},
            "required": ["action"]},
    },
    "workbench_share": {
        "description": ("Share workbench projects between the people on this FreeHand. 'share' sends a copy of "
                        "one of the person's projects to someone (by name) or to everyone; it asks the person "
                        "first, and the others get a notice. 'list' shows what's shared with the person and what "
                        "they share. 'take' copies a project shared with them into their own projects. 'stop' "
                        "stops sharing one of theirs. Copies don't stay in step: later changes aren't sent."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["list", "share", "take", "stop"]},
            "project": {"type": "string"},
            "with": {"type": "string", "description": "To share: a person's name, or everyone"},
            "from": {"type": "string", "description": "To take: who shared it, if two people shared one with that name"},
            "name": {"type": "string", "description": "To take: a name for the copy, if not the same"}},
            "required": ["action"]},
    },
    "workbench_plan": {
        "description": ("The plan for a bigger job, for the person to read: its goal, and its features (small "
                        "pieces that can each be tried on their own, each with its check: how you'll know it works). "
                        "Update it as you go, giving the whole list each time. A feature can be marked done only "
                        "after something ran and worked since the last change. to_github: true opens a GitHub issue "
                        "for each feature (a project copied from GitHub; asks the person first). With nothing "
                        "else, reads the plan."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string"},
            "goal": {"type": "object", "properties": {
                "what": {"type": "string", "description": "What it should do, in the person's words"},
                "who": {"type": "string", "description": "Who will use it"},
                "check": {"type": "string", "description": "How the person will know it works"}}},
            "steps": {"type": "array", "items": {"type": "object", "properties": {
                "step": {"type": "string", "description": "The feature, in a short sentence"},
                "status": {"type": "string", "enum": ["to do", "doing", "done"]},
                "check": {"type": "string", "description": "How you'll know it works"}},
                "required": ["step", "status"]}},
            "to_github": {"type": "boolean"}},
            "required": ["project"]},
    },
}
