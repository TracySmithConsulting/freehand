"""The workbench's operations: files, running, snapshots and undo
(docs/design/coding.md, stage 1).

Each operation runs as the person it belongs to (service.py starts this
file as their own Linux user), inside their own folder:

    <home>/projects/<project>/     their project's files
    <home>/.snapshots/<project>.git  the hidden snapshot store (git)
    <home>/.workbench-log            what was done, in plain words

So one person's programs can't read or change anyone else's folder.

Ideas from Hermes (MIT, Copyright (c) 2025 Nous Research): snapshots in a
hidden git store (tools/checkpoint_manager.py), forgiving edits
(tools/fuzzy_match.py), keeping paths inside the project
(tools/path_security.py) and keeping the start and end of long output
(tools/tool_output_limits.py). Written afresh, smaller, FreeHand's way.

Run as a program: reads {"home", "op", "args"} as JSON on stdin and
writes the result as JSON on stdout. Tests call do() directly.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
MAX_READ_BYTES = 400_000      # a file bigger than this is read in parts
MAX_READ_LINES = 400
MAX_LIST = 300
MAX_HITS = 60
MAX_SEARCH_FILE = 2_000_000
OUTPUT_HEAD = 1500            # command output kept: the start ...
OUTPUT_TAIL = 4500            # ... and the end, where errors usually are
MAX_TIMEOUT = 300
MAX_PROCESSES = 200           # for one person at once, so a runaway program can't fill the box
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r(?!\n)")
UNDO_LABEL = "Before going back"


class Refused(Exception):
    """Something the person or the AI should be told, in plain words."""


# ── Places ────────────────────────────────────────────────────────────

def _project(home: Path, name: str, must_exist: bool = True) -> Path:
    name = (name or "").strip()
    if not NAME_RE.fullmatch(name) or name.endswith("."):
        raise Refused("A project name uses letters, numbers, spaces, dots and dashes, "
                      "and starts with a letter or number.")
    path = home / "projects" / name
    if must_exist and not path.is_dir():
        raise Refused(f"There's no project called {name}. Start it first.")
    return path


def _inside(project: Path, rel: str) -> Path:
    """The path, made sure to be inside the project (links followed)."""
    rel = (rel or "").strip().replace("\\", "/")
    if rel.startswith("/"):
        raise Refused("Give paths inside the project, for example index.html or src/app.py.")
    target = (project / rel).resolve() if rel not in ("", ".") else project.resolve()
    root = project.resolve()
    if target != root and root not in target.parents:
        raise Refused("That's outside the project, so the workbench won't touch it.")
    return target


def _rel(project: Path, path: Path) -> str:
    rel = path.resolve().relative_to(project.resolve()).as_posix()
    return rel or "."


def _log(home: Path, text: str) -> None:
    try:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        with open(home / ".workbench-log", "a", encoding="utf-8") as f:
            f.write(f"{stamp} {text}\n")
    except OSError:
        pass


# ── Snapshots (a hidden git store beside the project) ─────────────────

def _git(home: Path, name: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    project = home / "projects" / name
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home),
        "GIT_DIR": str(home / ".snapshots" / f"{name}.git"),
        "GIT_WORK_TREE": str(project),
        "GIT_AUTHOR_NAME": "FreeHand", "GIT_AUTHOR_EMAIL": "workbench@freehand.invalid",
        "GIT_COMMITTER_NAME": "FreeHand", "GIT_COMMITTER_EMAIL": "workbench@freehand.invalid",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
    }
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", r"C:\Windows")
    proc = subprocess.run(
        # No housekeeping left running in the background after git is done.
        ["git", "-c", "core.autocrlf=false", "-c", "safe.directory=*", "-c", "core.quotepath=off",
         "-c", "gc.autoDetach=false", "-c", "maintenance.auto=false", *args],
        cwd=project, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if check and proc.returncode != 0:
        raise Refused("The snapshot store had a problem: " + (proc.stderr or proc.stdout).strip()[:300])
    return proc


def _ensure_store(home: Path, name: str) -> None:
    store = home / ".snapshots" / f"{name}.git"
    if (store / "HEAD").exists():
        return
    store.parent.mkdir(parents=True, exist_ok=True)
    _git(home, name, "init", "--quiet")
    exclude = store / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    # Big folders that can be made again are left out of snapshots.
    exclude.write_text("".join(f"{d}/\n" for d in sorted(SKIP_DIRS)), encoding="utf-8")


def _has_snapshots(home: Path, name: str) -> bool:
    return _git(home, name, "rev-parse", "--verify", "--quiet", "HEAD", check=False).returncode == 0


def snapshot(home: Path, name: str, label: str, always: bool = False, note: str = "") -> str | None:
    """Keep the project as it is now. None if nothing changed since the
    last snapshot (unless always: going back is always recorded)."""
    _ensure_store(home, name)
    _git(home, name, "add", "--all", ".")
    if (not always and _has_snapshots(home, name)
            and _git(home, name, "diff", "--cached", "--quiet", check=False).returncode == 0):
        return None
    message = label[:200] + (f"\n\n{note}" if note else "")
    _git(home, name, "commit", "--quiet", "--allow-empty", "--no-verify", "-m", message)
    return _git(home, name, "rev-parse", "--short=8", "HEAD").stdout.strip()


def _differs_from_now(home: Path, name: str, sha: str) -> bool:
    _git(home, name, "add", "--all", ".")
    return _git(home, name, "diff", "--cached", "--quiet", sha, check=False).returncode != 0


def _changes_since(home: Path, name: str, sha: str | None) -> list[str]:
    """What changed since a snapshot, in plain words (at most 30)."""
    if not sha:
        return []
    _git(home, name, "add", "--all", ".")
    out = _git(home, name, "diff", "--cached", "--name-status", "--no-renames", sha, check=False).stdout
    words = {"A": "added", "M": "changed", "D": "removed", "T": "changed"}
    lines = []
    for row in out.splitlines():
        kind, _, path = row.partition("\t")
        lines.append(f"{words.get(kind[:1], 'changed')} {path}")
    return lines[:30] + ([f"and {len(lines) - 30} more"] if len(lines) > 30 else [])


def snapshots(home: Path, name: str) -> dict:
    _project(home, name)
    _ensure_store(home, name)
    if not _has_snapshots(home, name):
        return {"project": name, "snapshots": []}
    out = _git(home, name, "log", "-n", "40", "--format=%h%x09%ct%x09%s", "--abbrev=8").stdout
    items = []
    for row in out.splitlines():
        sha, when, label = (row.split("\t", 2) + ["", ""])[:3]
        stamp = datetime.fromtimestamp(int(when or 0), tz=timezone.utc).isoformat(timespec="minutes")
        items.append({"id": sha, "when": stamp, "label": label})
    return {"project": name, "snapshots": items,
            "note": "Newest first. Each one is the project as it was at that moment."}


def undo(home: Path, name: str, to: str = "") -> dict:
    """Put the project back as it was at a snapshot. Without one, go back a
    step: to the newest snapshot that's different from now (skipping the
    ones taken just before going back, so undoing twice goes back twice)."""
    _project(home, name)
    _ensure_store(home, name)
    if not _has_snapshots(home, name):
        raise Refused("There's nothing to go back to yet.")
    if to:
        if not re.fullmatch(r"[0-9a-f]{4,40}", to.strip()):
            raise Refused("That isn't a snapshot. List the snapshots to see their names.")
        found = _git(home, name, "rev-parse", "--verify", "--quiet", to.strip() + "^{commit}", check=False)
        if found.returncode != 0:
            raise Refused("There's no snapshot with that name. List the snapshots to see them.")
        target = found.stdout.strip()
    else:
        target = ""
        # Just went back? Then carry on back from there, not from before it
        # (which would undo the going back instead).
        start = "HEAD"
        head = _git(home, name, "log", "-n", "1", "--format=%s%x00%b", "HEAD").stdout
        subject, _, body = head.partition("\x00")
        went = re.search(r"Went-back-to: ([0-9a-f]{40})", body)
        if subject.startswith(UNDO_LABEL) and went:
            start = went.group(1) + "^"
            if _git(home, name, "rev-parse", "--verify", "--quiet", start, check=False).returncode != 0:
                raise Refused("The project is already as it was at the oldest snapshot.")
        log = _git(home, name, "log", "-n", "200", "--format=%H%x09%s", start).stdout.splitlines()
        for row in log:
            sha, _, label = row.partition("\t")
            if label.startswith(UNDO_LABEL):
                continue
            if _differs_from_now(home, name, sha):
                target = sha
                break
        if not target:
            raise Refused("The project is already as it was at the oldest snapshot.")
    label = _git(home, name, "log", "-n", "1", "--format=%s", target).stdout.strip()
    snapshot(home, name, f"{UNDO_LABEL} to: {label}"[:200], always=True, note=f"Went-back-to: {target}")
    _git(home, name, "restore", f"--source={target}", "--staged", "--worktree", "--", ":/")
    _git(home, name, "clean", "-fdq")
    _log(home, f"{name}: went back to \"{label}\"")
    return {"project": name, "went_back_to": label, "snapshot": target[:8],
            "note": "Going back is itself kept, so this can be undone too."}


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
MAX_CHANGE_LINES = 400


def _parse_diff(text: str) -> list[dict]:
    """git's diff as plain lists, for screen readers: per file, each line
    added or removed with its line number (never colour alone)."""
    files, current, old_no, new_no = [], None, 0, 0
    shown = 0
    for line in text.splitlines():
        if line.startswith("diff --git "):
            current = {"path": line.split(" b/", 1)[-1], "status": "changed", "lines": []}
            files.append(current)
        elif current is None:
            continue
        elif line.startswith("new file"):
            current["status"] = "added"
        elif line.startswith("deleted file"):
            current["status"] = "removed"
        elif line.startswith("Binary files"):
            current["note"] = "Not a text file, so the lines aren't shown."
        elif m := HUNK_RE.match(line):
            old_no, new_no = int(m.group(1)), int(m.group(2))
        elif line.startswith(("+++", "---")):
            continue
        elif line.startswith("+") or line.startswith("-"):
            if shown >= MAX_CHANGE_LINES:
                current["more"] = True
                continue
            if line.startswith("+"):
                current["lines"].append({"kind": "added", "line": new_no, "text": line[1:]})
                new_no += 1
            else:
                current["lines"].append({"kind": "removed", "line": old_no, "text": line[1:]})
                old_no += 1
            shown += 1
        elif line.startswith("\\"):
            continue
    return files


def changes(home: Path, name: str, snapshot_id: str = "") -> dict:
    """What a change did. Snapshots are taken just before each change, so
    for a snapshot it's what happened next: up to the following snapshot,
    or up to now for the newest. Without one: what changed since the
    newest snapshot."""
    _project(home, name)
    _ensure_store(home, name)
    if not _has_snapshots(home, name):
        return {"project": name, "files": []}
    _git(home, name, "add", "--all", ".")
    if snapshot_id:
        if not re.fullmatch(r"[0-9a-f]{4,40}", snapshot_id.strip()):
            raise Refused("That isn't a snapshot. List the snapshots to see their names.")
        found = _git(home, name, "rev-parse", "--verify", "--quiet", snapshot_id.strip() + "^{commit}", check=False)
        if found.returncode != 0:
            raise Refused("There's no snapshot with that name.")
        start = found.stdout.strip()
        after = _git(home, name, "rev-list", "--reverse", "--ancestry-path", f"{start}..HEAD").stdout.split()
        label = _git(home, name, "log", "-n", "1", "--format=%s", start).stdout.strip()
        ends = [after[0]] if after else []
        until = "the next snapshot" if after else "now"
    else:
        start, ends, label, until = "HEAD", [], "", "now"
    args = ["diff", "--no-color", "--no-renames", "-U0", start, *ends]
    if not ends:
        args.insert(1, "--cached")
    files = _parse_diff(_git(home, name, *args).stdout)
    return {"project": name, "after": label or "the newest snapshot", "until": until, "files": files}


MAX_FETCH = 25 * 1024 * 1024   # one file shown or downloaded
MAX_ZIP = 50 * 1024 * 1024     # a whole project, zipped


def fetch(home: Path, name: str, path: str = "") -> dict:
    """A file's bytes, for showing a page or downloading (stage 3). A folder
    gives its index.html."""
    import base64
    project = _project(home, name)
    target = _inside(project, path)
    if target.is_dir():
        target = target / "index.html"
    if not target.is_file():
        raise Refused(f"There's no {path or 'index.html'} in {name}.")
    if any(part in SKIP_DIRS for part in Path(_rel(project, target)).parts):
        raise Refused("That folder isn't shown.")
    size = target.stat().st_size
    if size > MAX_FETCH:
        raise Refused(f"{_rel(project, target)} is too big to show or download here ({size // 1024**2} MB).")
    return {"project": name, "path": _rel(project, target), "bytes": size,
            "data": base64.b64encode(target.read_bytes()).decode()}


def zip_project(home: Path, name: str) -> dict:
    """The whole project as a zip file (without the big folders that can be
    made again), for downloading."""
    import base64
    import io
    import zipfile
    project = _project(home, name)
    buffer, total = io.BytesIO(), 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for file in _walk_files(project):
            if file.is_symlink() or not file.is_file():
                continue
            total += file.stat().st_size
            if total > MAX_ZIP:
                raise Refused(f"{name} is too big to download in one go (over {MAX_ZIP // 1024**2} MB).")
            z.write(file, f"{name}/{_rel(project, file)}")
    data = buffer.getvalue()
    if len(data) > MAX_ZIP:
        raise Refused(f"{name} is too big to download in one go.")
    return {"project": name, "bytes": len(data), "data": base64.b64encode(data).decode()}


MAX_UNPACKED = 4 * MAX_ZIP     # a shared copy, unpacked
MAX_UNPACKED_FILES = 20_000


def unpack(home: Path, name: str, data: str, from_project: str, label: str = "") -> dict:
    """A copy someone shared (a zip_project zip, through the team folder)
    becomes this person's own new project. Runs as them, like everything
    here, so it can only write in their folder; the zip's paths are checked
    as well. A name that's taken gets a number: nothing is overwritten."""
    import base64
    import io
    import stat
    import zipfile
    _project(home, name, must_exist=False)  # the name is checked
    final, n = name, 2
    while (home / "projects" / final).exists():
        final = f"{name[:58]} {n}"
        n += 1
    project = _project(home, final, must_exist=False)
    damaged = "The shared copy is damaged, so it wasn't taken."
    try:
        z = zipfile.ZipFile(io.BytesIO(base64.b64decode(data or "", validate=True)))
        infos = z.infolist()
    except (ValueError, zipfile.BadZipFile):
        raise Refused(damaged)
    files = [i for i in infos if not i.is_dir()]
    if len(files) > MAX_UNPACKED_FILES or sum(i.file_size for i in files) > MAX_UNPACKED:
        raise Refused("The shared copy is too big to take.")
    prefix = f"{from_project}/"
    project.mkdir(parents=True)
    root = project.resolve()
    try:
        for info in files:
            if not info.filename.startswith(prefix) or stat.S_ISLNK(info.external_attr >> 16):
                raise Refused(damaged)
            target = (project / info.filename[len(prefix):]).resolve()
            if root not in target.parents:
                raise Refused(damaged)
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "xb") as dst:
                shutil.copyfileobj(src, dst)
            if (info.external_attr >> 16) & 0o100:
                os.chmod(target, 0o700)  # a script stays runnable
    except (Refused, OSError, zipfile.BadZipFile):
        shutil.rmtree(project, ignore_errors=True)
        raise Refused(damaged)
    snapshot(home, final, (label or "Copied from a shared project")[:100], always=True)
    _log(home, f"{final}: {label or 'copied from a shared project'}")
    return {"project": final, "taken": True, "files": len(files)}


def _plan_file(home: Path, name: str) -> Path:
    return home / ".plans" / f"{name}.json"


def _read_plan(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"goal": {}, "steps": []}
    if isinstance(data, list):  # before stage 6 a plan was just the steps
        return {"goal": {}, "steps": data}
    return {"goal": data.get("goal") or {}, "steps": data.get("steps") or []}


def plan(home: Path, name: str, items=None, goal=None, proofs=None, issues=None) -> dict:
    """The plan for a bigger job, for the person to read: its goal (what
    it should do, who it's for, how we'll know it works) and its features,
    small pieces each with its own check. With items, the features are
    replaced; without, the plan is read.

    proofs ({feature: what was run}) and issues ({feature: number}) come
    from FreeHand only: the AI can't write its own proof (stage 6)."""
    _project(home, name)
    path = _plan_file(home, name)
    current = _read_plan(path)
    if items is not None or goal is not None or proofs or issues:
        if items is not None and (not isinstance(items, list) or len(items) > 30):
            raise Refused("A plan is a list of up to 30 features. Make the features bigger, or plan one part first.")
        old = {s["step"]: s for s in current["steps"]}
        clean = []
        for item in (items if items is not None else current["steps"]):
            text = str((item or {}).get("step") or "").strip()[:200] if isinstance(item, dict) else str(item)[:200]
            if not text:
                continue
            status = (item.get("status") if isinstance(item, dict) else "") or "to do"
            if status not in ("to do", "doing", "done"):
                status = "to do"
            step = {"step": text, "status": status}
            check = str(item.get("check") or "").strip()[:200] if isinstance(item, dict) else ""
            if check or old.get(text, {}).get("check"):
                step["check"] = check or old[text]["check"]
            for kept in ("proof", "issue"):  # FreeHand's, carried over
                if old.get(text, {}).get(kept) is not None:
                    step[kept] = old[text][kept]
            if proofs and text in proofs:
                step["proof"] = str(proofs[text])[:300]
            if issues and text in issues:
                step["issue"] = int(issues[text])
            if status != "done":
                step.pop("proof", None)
            clean.append(step)
        if isinstance(goal, dict):
            current["goal"] = {k: str(goal.get(k) or "").strip()[:300] for k in ("what", "who", "check")
                               if str(goal.get(k) or "").strip()}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"goal": current["goal"], "steps": clean}), encoding="utf-8")
        current["steps"] = clean
    steps = current["steps"]
    done = sum(1 for s in steps if s["status"] == "done")
    return {"project": name, "goal": current["goal"], "plan": steps, "done": done, "total": len(steps)}


# Files that say what a project is and how it runs.
NOTABLE = ("readme", "readme.md", "readme.txt", "package.json", "requirements.txt", "pyproject.toml", "setup.py",
           "makefile", "dockerfile", "index.html", "main.py", "app.py", "manage.py", "cargo.toml", "go.mod",
           "pytest.ini", "tox.ini", ".github/workflows")


def project_map(home: Path, name: str) -> dict:
    """What's in a project, before changing it: folders, kinds of file, the
    files that say how it runs, and the start of its README."""
    project = _project(home, name)
    files, kinds, folders, notable, tests = [], {}, {}, [], []
    for file in _walk_files(project):
        rel = _rel(project, file)
        if rel.startswith(".git/") or rel == ".git":
            continue
        files.append(rel)
        kind = file.suffix.lower() or file.name.lower()
        kinds[kind] = kinds.get(kind, 0) + 1
        top = rel.split("/")[0] if "/" in rel else "."
        folders[top] = folders.get(top, 0) + 1
        low = rel.lower()
        if low in NOTABLE or any(low.startswith(n + "/") for n in NOTABLE if "/" in n):
            notable.append(rel)
        if re.search(r"(^|/)(tests?|spec)(/|$)|(^|/)test_[^/]*\.py$|\.(test|spec)\.[jt]sx?$", low):
            tests.append(rel)
    readme = next((f for f in files if f.lower() in ("readme.md", "readme", "readme.txt")), None)
    start = ""
    if readme:
        start = "\n".join((project / readme).read_text(encoding="utf-8", errors="replace").splitlines()[:15])
    return {"project": name, "files_count": len(files), "files": files[:150],
            "folders": dict(sorted(folders.items(), key=lambda kv: -kv[1])[:20]),
            "kinds": dict(sorted(kinds.items(), key=lambda kv: -kv[1])[:12]),
            "notable": notable[:20], "tests": tests[:20], "tests_count": len(tests), "readme_start": start[:1500]}


# ── Projects ──────────────────────────────────────────────────────────

def projects(home: Path) -> dict:
    root = home / "projects"
    items = []
    if root.is_dir():
        for p in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if p.is_dir() and not p.name.startswith("."):
                changed = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(timespec="minutes")
                items.append({"name": p.name, "last_changed": changed})
    return {"projects": items}


def create(home: Path, name: str) -> dict:
    path = _project(home, name, must_exist=False)
    if path.exists():
        raise Refused(f"There's already a project called {name}.")
    path.mkdir(parents=True)
    snapshot(home, name, "New project")
    _log(home, f"{name}: started")
    return {"project": name, "created": True}


# ── The bin: a deleted project can be brought back ────────────────────
# Deleting moves the project, its undo history and its plan into .bin, so
# nothing is gone until the bin is emptied (which FreeHand asks about).

BIN_ID_RE = re.compile(r"\d{8}-\d{6}(?:-\d+)? " + NAME_RE.pattern)


def _bin(home: Path) -> Path:
    return home / ".bin"


def _binned(home: Path) -> list[dict]:
    items = []
    root = _bin(home)
    if root.is_dir():
        for p in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):   # newest first
            if p.is_dir() and BIN_ID_RE.fullmatch(p.name):
                when = datetime.strptime(p.name[:15], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
                items.append({"id": p.name, "name": p.name.split(" ", 1)[1],
                              "deleted": when.isoformat(timespec="minutes"), "path": p})
    return items


def _size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def _remove(path: Path) -> None:
    """A folder, for good, even git's read-only files (Windows won't otherwise)."""
    import stat

    def again(func, p, _exc):
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(p)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=again)
    else:
        shutil.rmtree(path, onerror=again)


def delete_project(home: Path, name: str) -> dict:
    project = _project(home, name)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    place, n = _bin(home) / f"{stamp} {name}", 2
    while place.exists():
        place, n = _bin(home) / f"{stamp}-{n} {name}", n + 1
    place.mkdir(parents=True)
    project.rename(place / "project")
    for kept, there in ((home / ".snapshots" / f"{name}.git", "snapshots.git"), (_plan_file(home, name), "plan.json")):
        if kept.exists():
            kept.rename(place / there)
    _log(home, f"{name}: deleted (in the bin as {place.name})")
    return {"project": name, "deleted": True, "in_bin": True}


def bin_list(home: Path) -> dict:
    return {"bin": [{k: v for k, v in item.items() if k != "path"} for item in _binned(home)]}


def _pick(home: Path, which: str) -> dict:
    which = (which or "").strip()
    items = _binned(home)
    found = [i for i in items if i["id"] == which] or [i for i in items if i["name"] == which]
    if not found:
        raise Refused(f"There's nothing called {which} in the workbench's bin." if which else
                      "Say which project, by its name.")
    return found[0]   # the most recently deleted one of that name


def restore_project(home: Path, which: str) -> dict:
    item = _pick(home, which)
    name, n = item["name"], 2
    while (home / "projects" / name).exists() or (home / ".snapshots" / f"{name}.git").exists():
        name, n = f"{item['name']} {n}", n + 1
    (home / "projects").mkdir(parents=True, exist_ok=True)
    (item["path"] / "project").rename(home / "projects" / name)
    if (item["path"] / "snapshots.git").exists():
        (home / ".snapshots").mkdir(parents=True, exist_ok=True)
        (item["path"] / "snapshots.git").rename(home / ".snapshots" / f"{name}.git")
    if (item["path"] / "plan.json").exists():
        _plan_file(home, name).parent.mkdir(parents=True, exist_ok=True)
        (item["path"] / "plan.json").rename(_plan_file(home, name))
    _remove(item["path"])
    _log(home, f"{name}: brought back from the bin")
    return {"project": name, "restored": True, "renamed": name != item["name"]}


def empty_bin(home: Path, which: str = "") -> dict:
    """For good: everything in the bin, or one project."""
    items = [_pick(home, which)] if (which or "").strip() else _binned(home)
    freed = 0
    for item in items:
        freed += _size(item["path"])
        _remove(item["path"])
        _log(home, f"{item['name']}: removed from the bin for good")
    return {"emptied": [i["name"] for i in items], "freed_mb": round(freed / 1024 ** 2, 1)}


# ── When someone leaves (workbench/service.py hand_over) ──────────────
# The service makes their folder the receiver's, then these run as the
# receiver: their projects move in as "bakery from Sam", with undo history
# and plan, and what was in their bin goes into the receiver's bin.

def _given_name(home: Path, project: str, label: str) -> str:
    label = re.sub(r"[^A-Za-z0-9 ._-]", "", label).strip(" ._-") or "someone"
    base = f"{project} from {label}"[:60].rstrip(" .")
    name, n = base, 2
    while (home / "projects" / name).exists() or (home / ".snapshots" / f"{name}.git").exists():
        name, n = f"{base} {n}", n + 1
    return name


def adopt(home: Path, from_home: str, label: str) -> dict:
    source = Path(from_home)
    given = []
    projects = sorted(p for p in (source / "projects").iterdir() if p.is_dir() and not p.name.startswith(".")) \
        if (source / "projects").is_dir() else []
    for p in projects:
        name = _given_name(home, p.name, label)
        (home / "projects").mkdir(parents=True, exist_ok=True)
        p.rename(home / "projects" / name)
        for kept, there in ((source / ".snapshots" / f"{p.name}.git", home / ".snapshots" / f"{name}.git"),
                            (source / ".plans" / f"{p.name}.json", _plan_file(home, name))):
            if kept.exists():
                there.parent.mkdir(parents=True, exist_ok=True)
                kept.rename(there)
        given.append(name)
    for item in sorted((source / ".bin").iterdir()) if (source / ".bin").is_dir() else []:
        stamp, _, old = item.name.partition(" ")
        if not old or not item.is_dir():
            continue
        first = _bin(home) / f"{stamp} {_given_name(home, old, label)}"
        target, n = first, 2
        while target.exists():
            target, n = first.with_name(f"{first.name} {n}"), n + 1
        target.parent.mkdir(parents=True, exist_ok=True)
        item.rename(target)
    if given:
        _log(home, "taken over: " + ", ".join(given))
    return {"given": given}


def clear_home(home: Path) -> dict:
    """Everything in this folder, for good (the folder itself is the service's)."""
    removed = 0
    if (home / "projects").is_dir():
        removed = sum(1 for p in (home / "projects").iterdir() if p.is_dir() and not p.name.startswith("."))
    for p in list(home.iterdir()) if home.is_dir() else []:
        if p.is_dir() and not p.is_symlink():
            _remove(p)
        else:
            p.unlink()
    return {"removed": removed}


# ── For FreeHand's backups (core/workbench_backup.py) ─────────────────
# A pack is a tar.gz of the person's projects, their undo history and plans.
# Its last part, WHOLE, says it wasn't cut off.

PACKED = ("projects", ".snapshots", ".plans")
MADE_AGAIN = SKIP_DIRS - {".git"}
WHOLE = ".whole"


def packed_paths(home: Path):
    """Everything that goes in a pack: (path, is a folder)."""
    for top in PACKED:
        for folder, folders, files in os.walk(home / top):
            here = Path(folder)
            links = [d for d in folders if (here / d).is_symlink()]
            folders[:] = sorted(d for d in folders if d not in links and not (d in MADE_AGAIN and top == "projects" and here != home / top))
            yield here, True
            for name in sorted(files + links):
                yield here / name, False


class _Steady:
    """A file that may be changing while it's read: always as many bytes as
    the pack was told, so what comes after it stays readable."""
    def __init__(self, f):
        self.f = f

    def read(self, n: int) -> bytes:
        data = self.f.read(n)
        return data + b"\0" * (n - len(data))


def pack_all(home: Path, out) -> None:
    import gzip
    import io
    import tarfile
    skipped = 0
    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=1) as zipped, \
            tarfile.open(fileobj=zipped, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for path, is_folder in packed_paths(home):
            try:
                tar.inodes = {}         # a file with two names goes in twice, not as a link
                info = tar.gettarinfo(str(path), path.relative_to(home).as_posix())
                if info is None or not (is_folder or info.isreg() or info.issym()):
                    continue            # a socket or a pipe
                if not info.isreg():
                    tar.addfile(info)
                    continue
                f = open(path, "rb")
            except OSError:             # gone meanwhile, or its owner may not read it
                skipped += path.is_symlink() or path.exists()
                continue
            with f:
                tar.addfile(info, _Steady(f))
        note = json.dumps({"skipped": skipped}).encode()
        info = tarfile.TarInfo(WHOLE)
        info.size = len(note)
        tar.addfile(info, io.BytesIO(note))


def _same(one: Path, other: Path) -> bool:
    """The same files, but for what a pack leaves out (and git's own list of
    when it last looked at each file)."""
    import filecmp

    def files(root: Path) -> dict:
        found = {}
        for folder, folders, names in os.walk(root):
            here = Path(folder)
            links = [d for d in folders if (here / d).is_symlink()]
            folders[:] = [d for d in folders if d not in links and d not in MADE_AGAIN]
            for name in names + links:
                rel = (here / name).relative_to(root).as_posix()
                if rel != ".git/index":
                    found[rel] = here / name
        return found
    a, b = files(one), files(other)
    if a.keys() != b.keys():
        return False
    for rel, path in a.items():
        if path.is_symlink() or b[rel].is_symlink():
            if not (path.is_symlink() and b[rel].is_symlink() and os.readlink(path) == os.readlink(b[rel])):
                return False
        elif not filecmp.cmp(path, b[rel], shallow=False):
            return False
    return True


def put_back_all(home: Path, stream, room_bytes: int) -> dict:
    """Projects from a pack become the person's again. Unpacked beside the
    others first, so a damaged or too big one changes nothing. One that has
    changed since goes into the bin; one that's the same is left alone."""
    import tarfile
    place = home / ".putting-back"
    if place.exists():
        _remove(place)
    place.mkdir(parents=True)
    whole, total, left_out = False, 0, 0
    try:
        try:
            with tarfile.open(fileobj=stream, mode="r|gz") as tar:
                for member in tar:
                    if member.name == WHOLE:
                        whole = True
                        break
                    if member.name.split("/")[0] not in PACKED or not (member.isreg() or member.isdir() or member.issym()):
                        raise Refused("The projects in that backup are damaged.")
                    total += member.size
                    if total > room_bytes:
                        raise Refused("The workbench hasn't enough room for them. Give it more space in Settings, or "
                                      "empty its bin, then put the backup back again.")
                    try:
                        tar.extract(member, place, filter="data")
                    except tarfile.FilterError:     # a link to somewhere else
                        left_out += 1
        except (tarfile.TarError, EOFError, zlib.error):
            whole = False
        if not whole:
            raise Refused("The projects in that backup are damaged.")
        back, binned, same = [], [], 0
        (home / "projects").mkdir(parents=True, exist_ok=True)
        for new in sorted((place / "projects").iterdir()) if (place / "projects").is_dir() else []:
            name = new.name
            if not new.is_dir() or not NAME_RE.fullmatch(name):
                continue
            now, store = home / "projects" / name, home / ".snapshots" / f"{name}.git"
            if now.is_dir() and _same(new, now):
                same += 1
                continue
            if now.exists() or store.exists() or _plan_file(home, name).exists():
                now.mkdir(exist_ok=True)    # only its history was left
                delete_project(home, name)
                binned.append(name)
            # The project itself last: cut off before that, it's done again.
            for kept, there in ((place / ".snapshots" / store.name, store),
                                (place / ".plans" / f"{name}.json", _plan_file(home, name)), (new, now)):
                if kept.exists():
                    there.parent.mkdir(parents=True, exist_ok=True)
                    kept.rename(there)
            back.append(name)
        if back:
            _log(home, "put back from a backup: " + ", ".join(back))
        return {"back": back, "binned": binned, "same": same, "left_out": left_out}
    finally:
        _remove(place)


# ── Files ─────────────────────────────────────────────────────────────

def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def read(home: Path, name: str, path: str = "", start_line: int = 1, lines: int = MAX_READ_LINES) -> dict:
    project = _project(home, name)
    target = _inside(project, path)
    if not target.exists():
        raise Refused(f"There's no {path or 'such file'} in {name}.")
    if target.is_dir():
        entries = []
        for p in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if p.is_dir():
                entries.append({"name": p.name + "/", "kind": "folder",
                                "note": "left out of snapshots" if p.name in SKIP_DIRS else ""})
            else:
                entries.append({"name": p.name, "kind": "file", "bytes": p.stat().st_size})
        shown = [{k: v for k, v in e.items() if v != ""} for e in entries[:MAX_LIST]]
        return {"project": name, "folder": _rel(project, target), "entries": shown,
                "more": max(0, len(entries) - MAX_LIST)}
    size = target.stat().st_size
    with open(target, "rb") as f:
        head = f.read(8192)
    if _is_binary(head):
        return {"project": name, "path": _rel(project, target), "binary": True, "bytes": size,
                "note": "This isn't a text file, so it isn't shown."}
    start = max(1, int(start_line or 1))
    count = max(1, min(int(lines or MAX_READ_LINES), MAX_READ_LINES))
    picked, total, read_bytes = [], 0, 0
    with open(target, "r", encoding="utf-8", errors="replace", newline="") as f:
        for number, line in enumerate(f, 1):
            total = number
            if start <= number < start + count and read_bytes < MAX_READ_BYTES:
                text = line.rstrip("\r\n")
                read_bytes += len(text)
                picked.append(f"{number:>5}| {text}")
    end = start + len(picked) - 1
    result = {"project": name, "path": _rel(project, target), "total_lines": total,
              "showing": f"lines {start} to {end}" if picked else "nothing (past the end)",
              "text": "\n".join(picked)}
    if end < total:
        result["more"] = f"Read on from line {end + 1}."
    return result


def _walk_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fn in sorted(filenames):
            yield Path(dirpath) / fn


def search(home: Path, name: str, text: str, path: str = "") -> dict:
    project = _project(home, name)
    needle = (text or "").strip()
    if not needle:
        raise Refused("Say what to look for.")
    base = _inside(project, path)
    low = needle.lower()
    hits, files_searched = [], 0
    for file in ([base] if base.is_file() else _walk_files(base)):
        try:
            if file.stat().st_size > MAX_SEARCH_FILE:
                continue
            data = file.read_bytes()
        except OSError:
            continue
        if _is_binary(data):
            continue
        files_searched += 1
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            if low in line.lower():
                hits.append(f"{_rel(project, file)}:{number}: {line.strip()[:200]}")
                if len(hits) >= MAX_HITS:
                    return {"project": name, "looked_for": needle, "found": hits,
                            "note": f"Stopped at {MAX_HITS}; narrow it down with a folder or more words."}
    return {"project": name, "looked_for": needle, "found": hits, "files_searched": files_searched}


def _short_diff(before: str, after: str, rel: str, limit: int = 40) -> list[str]:
    diff = list(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                     fromfile=rel, tofile=rel, lineterm="", n=1))[2:]
    return diff[:limit] + ([f"... and {len(diff) - limit} more lines of changes"] if len(diff) > limit else [])


def write(home: Path, name: str, path: str, content: str, only_new: bool = False) -> dict:
    """only_new: FreeHand hasn't seen this file read in this job, so it may
    only make a new one, not write over what's there unseen (stage 6)."""
    project = _project(home, name)
    target = _inside(project, path)
    if target == project.resolve() or target.is_dir():
        raise Refused("Give a file name to write, not a folder.")
    if only_new and target.exists():
        raise Refused(f"{_rel(project, target)} is already there. Read it first (workbench_read), so the change "
                      "fits what it has, then change it with workbench_edit.")
    if any(part in SKIP_DIRS for part in Path(_rel(project, target)).parts[:-1]):
        raise Refused("That folder is left out of snapshots, so FreeHand doesn't write there; it couldn't be undone.")
    is_new = not target.exists()
    rel = _rel(project, target)
    before = "" if is_new else target.read_text(encoding="utf-8", errors="replace")
    snapshot(home, name, f"Before {'adding' if is_new else 'writing'} {rel}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="") as f:
        f.write(content or "")
    _log(home, f"{name}: {'added' if is_new else 'rewrote'} {rel}")
    result = {"project": name, "path": rel, "new": is_new, "lines": len((content or "").splitlines()),
              "bytes": target.stat().st_size}
    if not is_new:
        result["changes"] = _short_diff(before, content or "", rel)
    return result


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _find(text: str, old: str) -> tuple[list[tuple[int, int]], str, str | None]:
    """Where old is in text: [(start, end)], how it matched, and for an
    indentation match the indent to swap (old's, the file's)."""
    count = text.count(old)
    if count:
        spans, at = [], 0
        while (at := text.find(old, at)) != -1:
            spans.append((at, at + len(old)))
            at += len(old)
        return spans, "exactly", None
    lines = text.splitlines(keepends=True)
    want = old.splitlines()
    while want and not want[-1].strip():
        want.pop()
    if not want:
        return [], "", None
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    offsets.append(pos)
    for how, norm in (("ignoring spaces at the ends of lines", str.rstrip), ("ignoring indentation", str.strip)):
        spans = []
        for i in range(len(lines) - len(want) + 1):
            if all(norm(lines[i + k].rstrip("\r\n")) == norm(want[k]) for k in range(len(want))):
                end = offsets[i + len(want)]
                # Keep the line ending of the last matched line out of the span.
                last = lines[i + len(want) - 1]
                end -= len(last) - len(last.rstrip("\r\n"))
                spans.append((offsets[i], end))
        if spans:
            swap = None
            if how == "ignoring indentation":
                first = next(k for k, w in enumerate(want) if w.strip())
                i0 = text.count("\n", 0, spans[0][0])
                swap = f"{_indent(want[first])}\x00{_indent(lines[i0 + first])}"
            return spans, how, swap
    return [], "", None


def edit(home: Path, name: str, path: str, old: str, new: str, replace_all: bool = False) -> dict:
    project = _project(home, name)
    target = _inside(project, path)
    if not target.is_file():
        raise Refused(f"There's no file {path} in {name}. To make a new one, write it instead.")
    if not old:
        raise Refused("Give the text to replace. To replace the whole file, write it instead.")
    with open(target, "r", encoding="utf-8", errors="replace", newline="") as f:
        text = f.read()
    spans, how, swap = _find(text, old)
    rel = _rel(project, target)
    if not spans:
        first = next((l.strip() for l in old.splitlines() if l.strip()), "")
        lines = text.splitlines()
        close = difflib.get_close_matches(first, [l.strip() for l in lines], n=3, cutoff=0.6)
        where = sorted({i + 1 for i, l in enumerate(lines) if l.strip() in close})[:5]
        hint = f" The nearest lines are at line {', '.join(map(str, where))}; read them and try again." if where else \
            " Read the file to see what's there now."
        raise Refused(f"That text isn't in {rel}." + hint)
    if len(spans) > 1 and not replace_all:
        lines_at = [text.count("\n", 0, s) + 1 for s, _ in spans[:6]]
        raise Refused(f"That text is in {rel} {len(spans)} times (lines {', '.join(map(str, lines_at))}). "
                      "Give more of the lines around it, or say to replace all of them.")
    if swap:
        mine, theirs = swap.split("\x00")
        new = "\n".join(theirs + l[len(mine):] if l.startswith(mine) else l for l in new.split("\n"))
    if "\r\n" in text and "\r\n" not in new:
        new = new.replace("\n", "\r\n")
    snapshot(home, name, f"Before changing {rel}")
    out, last = [], 0
    for s, e in spans:
        out += [text[last:s], new]
        last = e
    out.append(text[last:])
    after = "".join(out)
    with open(target, "w", encoding="utf-8", newline="") as f:
        f.write(after)
    first_line = text.count("\n", 0, spans[0][0]) + 1
    _log(home, f"{name}: changed {rel} at line {first_line}")
    return {"project": name, "path": rel, "replaced": len(spans), "matched": how, "at_line": first_line,
            "changes": _short_diff(text, after, rel)}


# ── Running ───────────────────────────────────────────────────────────

def _clean_output(raw: bytes) -> tuple[str, bool]:
    text = ANSI_RE.sub("", raw.decode("utf-8", errors="replace"))
    if len(text) <= OUTPUT_HEAD + OUTPUT_TAIL:
        return text, False
    cut = len(text) - OUTPUT_HEAD - OUTPUT_TAIL
    return f"{text[:OUTPUT_HEAD]}\n\n... ({cut} characters cut from the middle) ...\n\n{text[-OUTPUT_TAIL:]}", True


def _sandboxed() -> bool:
    """Running as a person's own workbench user (service.py), not in a test
    on someone's computer, where the clean-up below would be harmful."""
    return os.name != "nt" and os.environ.get("WORKBENCH_SANDBOX") == "1" and os.getuid() >= 20000


def _limits(file_bytes: int):
    def apply():  # pragma: no cover - runs in the child, on Linux
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_bytes, file_bytes))
        if _sandboxed():
            resource.setrlimit(resource.RLIMIT_NPROC, (MAX_PROCESSES, MAX_PROCESSES))
    return apply


def _kept_sessions() -> set:
    """The background programs the person started on purpose (workbench_background),
    as the service says: their sessions are spared by the clean-up. The
    service sets this, not anything the person's programs can change."""
    return {int(x) for x in os.environ.get("WORKBENCH_KEEP_SESSIONS", "").split(",") if x.strip().isdigit()}


def _session_of(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            return int(f.read().rsplit(")", 1)[1].split()[3])
    except (OSError, IndexError, ValueError):
        return None


def _stop_leftovers() -> None:
    """Stop everything still running as this person once a command is done,
    so nothing it started lives on, except the background programs they
    started on purpose (a program that slips into a session of its own is
    stopped). Only as their own workbench user: that's all it can reach,
    and it spares this process."""
    if not _sandboxed():
        return
    import signal
    keep = _kept_sessions()
    me, uid = os.getpid(), os.getuid()
    for _ in range(3):  # a runaway program may still be making copies
        if not keep:
            try:
                os.kill(-1, signal.SIGKILL)
            except ProcessLookupError:
                return
        else:
            for entry in os.listdir("/proc"):
                if not entry.isdigit() or int(entry) == me:
                    continue
                try:
                    if os.stat(f"/proc/{entry}").st_uid != uid or _session_of(int(entry)) in keep:
                        continue
                    os.kill(int(entry), signal.SIGKILL)
                except (OSError, ProcessLookupError):
                    pass
        time.sleep(0.1)


# ── Programs that keep running (background) ─────────────────────────
# A web server, a long build: started in its own session, its output kept
# in <home>/.jobs/<id>.log. The service keeps the list (out of the
# person's reach), spares them in the clean-up, and stops them after a
# while or when asked.

JOB_RE = re.compile(r"[a-f0-9]{8}")
START_WAIT = 3        # seconds: a program that ends at once is told like a run


def _job_log(home: Path, job: str) -> Path:
    if not JOB_RE.fullmatch(job or ""):
        raise Refused("There's no background program with that number.")
    return home / ".jobs" / f"{job}.log"


def _run_env(home: Path) -> dict:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "TERM": "dumb",
           "NO_COLOR": "1", "PYTHONUNBUFFERED": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
           # npm: no update or funding notices in what the person is told.
           "NPM_CONFIG_UPDATE_NOTIFIER": "false", "NPM_CONFIG_FUND": "false"}
    if os.name == "nt":
        env = {**os.environ, "HOME": str(home), "NO_COLOR": "1"}
    ports = os.environ.get("WORKBENCH_PORTS", "")   # set by the service: this person's own ports
    if re.fullmatch(r"\d+-\d+", ports):
        env["PORT"], env["FREEHAND_PORTS"] = ports.split("-")[0], ports
    return env


def start(home: Path, name: str, command: str, job: str, room_bytes: int = 0) -> dict:
    project = _project(home, name)
    command = (command or "").strip()
    if not command:
        raise Refused("Say what to start.")
    log = _job_log(home, job)
    log.parent.mkdir(exist_ok=True)
    snapshot(home, name, f"Before starting: {command[:80]}")
    with open(log, "wb") as out:
        if os.name == "nt":
            proc = subprocess.Popen(command, shell=True, cwd=project, env=_run_env(home),
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            shell = shutil.which("bash") or "/bin/sh"
            room = max(1_000_000, int(room_bytes or 0)) if room_bytes else 2**40
            proc = subprocess.Popen([shell, "-c", command], cwd=project, env=_run_env(home),
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True, preexec_fn=_limits(room))
    try:
        code = proc.wait(timeout=START_WAIT)
    except subprocess.TimeoutExpired:
        code = None
    _log(home, f"{name}: started `{command[:120]}` in the background")
    output, _cut = _clean_output(log.read_bytes()[-20_000:])
    if code is not None:   # it ended straight away: say so, like a run
        log.unlink(missing_ok=True)
        return {"project": name, "command": command, "ended": True, "worked": code == 0, "exit_code": code,
                "output": output.strip() or "(nothing was printed)"}
    return {"project": name, "command": command, "job": job, "pid": proc.pid,
            "output_so_far": output.strip()[-OUTPUT_TAIL:]}


def job_output(home: Path, job: str) -> dict:
    log = _job_log(home, job)
    if not log.exists():
        raise Refused("That background program's output is gone.")
    with open(log, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - 200_000))
        raw = f.read()
    output, cut = _clean_output(raw)
    if len(output) > OUTPUT_HEAD + OUTPUT_TAIL:
        output, cut = output[-(OUTPUT_HEAD + OUTPUT_TAIL):], True
    return {"job": job, "output": output.strip() or "(nothing printed yet)", "output_cut": cut or size > len(raw)}


def stop_listening(home: Path, inodes) -> dict:
    """Stop this person's programs that listen on someone else's port (the
    service found the sockets). As this person: their own programs are all
    it can see or stop."""
    import signal
    wanted = {f"socket:[{int(i)}]" for i in (inodes or [])}
    stopped = []
    for pid in filter(str.isdigit, os.listdir("/proc") if os.path.isdir("/proc") else []):
        try:
            if any(os.readlink(f"/proc/{pid}/fd/{fd}") in wanted for fd in os.listdir(f"/proc/{pid}/fd")):
                session = os.getsid(int(pid))
                os.kill(int(pid), signal.SIGKILL)
                stopped.append({"pid": int(pid), "session": session})
        except OSError:
            continue
    return {"stopped": stopped}


def forget_job(home: Path, job: str) -> dict:
    _job_log(home, job).unlink(missing_ok=True)
    return {"job": job, "forgotten": True}


def run(home: Path, name: str, command: str, timeout_seconds: int = 60, room_bytes: int = 0,
        proxy: str = "") -> dict:
    """proxy: the internet gate's address with a one-time password, only
    when the person said yes to the internet for this run (stage 4)."""
    project = _project(home, name)
    command = (command or "").strip()
    if not command:
        raise Refused("Say what to run.")
    timeout = max(1, min(int(timeout_seconds or 60), MAX_TIMEOUT))
    before = snapshot(home, name, f"Before running: {command[:80]}")
    if before is None:
        before = _git(home, name, "rev-parse", "--short=8", "HEAD").stdout.strip()
    tmp = home / ".tmp"
    tmp.mkdir(exist_ok=True)
    out_path = tmp / f"run-{os.getpid()}-{int(time.time() * 1000)}.out"
    env = _run_env(home)
    if proxy:
        for name_ in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[name_] = proxy
        env["PIP_NO_CACHE_DIR"] = "1"   # the person's disk is for their projects
    started = time.monotonic()
    timed_out = False
    with open(out_path, "wb") as out:
        if os.name == "nt":
            proc = subprocess.Popen(command, shell=True, cwd=project, env=env, stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT)
        else:
            shell = shutil.which("bash") or "/bin/sh"
            room = max(1_000_000, int(room_bytes or 0)) if room_bytes else 2**40
            proc = subprocess.Popen([shell, "-c", command], cwd=project, env=env, stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                                    preexec_fn=_limits(room))
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
            else:
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            code = proc.wait()
    _stop_leftovers()
    seconds = round(time.monotonic() - started, 1)
    with open(out_path, "rb") as f:
        raw = f.read(4_000_000)
        size = f.seek(0, os.SEEK_END)
    out_path.unlink(missing_ok=True)
    output, cut = _clean_output(raw)
    if size > len(raw):
        cut = True
    worked = code == 0 and not timed_out
    changed = _changes_since(home, name, before)
    _log(home, f"{name}: ran `{command[:120]}` ({'worked' if worked else 'did not work'})")
    result = {"project": name, "command": command, "worked": worked, "exit_code": code,
              "seconds": seconds, "output": output.strip() or "(nothing was printed)", "output_cut": cut,
              "files_changed": changed}
    if timed_out:
        result["stopped"] = f"It was still running after {timeout} seconds, so it was stopped."
    return result


# ── GitHub (stage 5) ──────────────────────────────────────────────────
# Real git, in the project's own .git (separate from the snapshot store).
# The person's GitHub key comes in this request only (never on a command
# line, never in a file): git asks for it through a helper that reads it
# from this run's environment. The project's own hooks are switched off,
# and a project whose git settings could send things elsewhere is refused.
# The internet gate is open only to github.com meanwhile (FreeHand).

GITHUB = "https://github.com"   # tests point this at a folder of their own
REPO_RE = re.compile(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?")
BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
KEY_HELPER = '!f() { test "$1" = get && echo username=x-access-token && echo "password=$FREEHAND_GITHUB_KEY"; }; f'
RISKY_GIT_SETTINGS = (r"^(url|credential|http|include|includeif)\.|^remote\..*\.(pushurl|proxy)$"
                      r"|^core\.(sshcommand|fsmonitor|hookspath|askpass)$")


def _github_git(home: Path, cwd: Path, args: list, proxy: str = "", key: str = "", room_bytes: int = 0,
                timeout: int = 300) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "LC_ALL": "C",
           "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    if os.name == "nt":
        env = {**os.environ, **{k: v for k, v in env.items() if k not in ("PATH",)}}
    if proxy:
        env.update(HTTPS_PROXY=proxy, https_proxy=proxy, HTTP_PROXY=proxy, http_proxy=proxy)
    settings = ["-c", "core.hooksPath=" + os.devnull, "-c", "core.autocrlf=false", "-c", "safe.directory=*",
                "-c", "credential.helper=", "-c", "gc.autoDetach=false",
                "-c", "protocol.file.allow=" + ("always" if GITHUB.startswith("file:") else "never"),
                "-c", "maintenance.auto=false", "-c", "commit.gpgsign=false", "-c", "core.quotepath=off"]
    if key:
        env["FREEHAND_GITHUB_KEY"] = key
        settings += ["-c", "credential.helper=" + KEY_HELPER]
    room = max(1_000_000, int(room_bytes or 0)) if room_bytes else 2**40
    kwargs = {} if os.name == "nt" else {"preexec_fn": _limits(room), "start_new_session": True}
    try:
        return subprocess.run(["git", *settings, *args], cwd=cwd, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, **kwargs)
    except subprocess.TimeoutExpired:
        raise Refused("GitHub took too long to answer, so it was stopped. Try again in a while.")
    finally:
        _stop_leftovers()


def _github_trouble(proc: subprocess.CompletedProcess, key: str = "") -> str:
    text = (proc.stderr or proc.stdout or "").strip()
    if key:
        text = text.replace(key, "(key)")
    low = text.lower()
    if "connect tunnel failed" in low or "proxy" in low:
        return "The workbench couldn't get through to GitHub: its internet was shut. Try again."
    if "authentication failed" in low or "could not read username" in low or "403" in low:
        return ("GitHub didn't accept the key for this. Check the key may use this project, with Contents: "
                "read and write.")
    if "not found" in low or "404" in low:
        return "GitHub has no such project, or the key can't see it."
    if "non-fast-forward" in low or "fetch first" in low or "rejected" in low:
        return ("GitHub already has newer changes on that branch, so nothing was overwritten. "
                "Save to a new branch instead.")
    return "GitHub said: " + text.splitlines()[-1][:200] if text else "Git didn't say what went wrong."


def _github_repo(url: str) -> str:
    url, prefix = (url or "").strip(), GITHUB.rstrip("/") + "/"
    m = REPO_RE.fullmatch(url[len(prefix):]) if url.startswith(prefix) else None
    if not m or m.group(2) in (".", ".."):
        raise Refused("Give a GitHub project as https://github.com/owner/name.")
    return f"{m.group(1)}/{m.group(2)}"


def clone(home: Path, name: str, url: str, proxy: str = "", key: str = "", room_bytes: int = 0) -> dict:
    repo = _github_repo(url)
    target = _project(home, name, must_exist=False)
    if target.exists():
        raise Refused(f"There's already a project called {name}. Choose another name.")
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = _github_git(home, target.parent, ["clone", "--quiet", "--no-recurse-submodules",
                                            f"{GITHUB}/{repo}.git", name], proxy, key, room_bytes)
    if proc.returncode != 0:
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        raise Refused(_github_trouble(proc, key))
    snapshot(home, name, f"Copied from GitHub: {repo}")
    _log(home, f"{name}: copied from GitHub {repo}")
    files = sum(1 for _ in _walk_files(target))
    branch = _github_git(home, target, ["branch", "--show-current"]).stdout.strip()
    return {"project": name, "copied_from": repo, "branch": branch, "files": files}


def _checked_repo(home: Path, name: str) -> tuple[Path, str]:
    project = _project(home, name)
    if not (project / ".git").is_dir():
        raise Refused(f"{name} wasn't copied from GitHub, so it has nowhere to be saved to.")
    odd = _github_git(home, project, ["config", "--local", "--name-only", "--get-regexp", RISKY_GIT_SETTINGS])
    if odd.stdout.strip():
        raise Refused(f"{name}'s git settings could send its changes, or the key, somewhere else "
                      f"({odd.stdout.split()[0]}), so FreeHand won't save it to GitHub.")
    origin = _github_git(home, project, ["remote", "get-url", "origin"]).stdout.strip()
    return project, _github_repo(origin)


def git_status(home: Path, name: str) -> dict:
    """What would go to GitHub: no internet, nothing changed."""
    project, repo = _checked_repo(home, name)
    branch = _github_git(home, project, ["branch", "--show-current"]).stdout.strip()
    lines = _github_git(home, project, ["status", "--porcelain", "--untracked-files=all"]).stdout.splitlines()
    changed = [{"what": {"??": "new", "A": "new", "D": "deleted", "R": "renamed"}.get(l[:2].strip(), "changed"),
                "path": l[3:]} for l in lines if l.strip()]
    ahead = _github_git(home, project, ["rev-list", "--count", "@{upstream}..HEAD"])
    return {"project": name, "repo": repo, "branch": branch, "changed": changed[:200],
            "changed_count": len(changed), "unsent_saves": int(ahead.stdout.strip() or 0) if ahead.returncode == 0 else 0}


def git_save(home: Path, name: str, message: str, branch: str, author_name: str, author_email: str,
             proxy: str = "", key: str = "", room_bytes: int = 0) -> dict:
    project, repo = _checked_repo(home, name)
    message = (message or "").strip()
    if not message:
        raise Refused("Say in a few words what changed, for the save's description.")
    branch = (branch or "").strip()
    if not BRANCH_RE.fullmatch(branch) or ".." in branch or branch.endswith((".lock", "/", ".")) or "//" in branch:
        raise Refused("A branch name uses letters, numbers, dashes, dots and slashes, like freehand/dark-mode.")
    who = ["-c", f"user.name={author_name or 'FreeHand'}", "-c", f"user.email={author_email or 'freehand@users.noreply.github.com'}"]
    current = _github_git(home, project, ["branch", "--show-current"]).stdout.strip()
    if current != branch:
        switched = _github_git(home, project, ["switch", "--quiet", "-c", branch])
        if switched.returncode != 0:
            switched = _github_git(home, project, ["switch", "--quiet", branch])
        if switched.returncode != 0:
            raise Refused(f"Couldn't move to the branch {branch}: " + _github_trouble(switched))
    _github_git(home, project, ["add", "--all"])
    staged = _github_git(home, project, ["diff", "--cached", "--name-only"]).stdout.split("\n")
    staged = [f for f in staged if f.strip()]
    if staged:
        done = _github_git(home, project, [*who, "commit", "--quiet", "--no-verify", "-m", message])
        if done.returncode != 0:
            raise Refused("The save didn't work: " + _github_trouble(done))
    pushed = _github_git(home, project, ["push", "--no-verify", "--porcelain", f"{GITHUB}/{repo}.git",
                                         f"HEAD:refs/heads/{branch}"], proxy, key, room_bytes)
    if pushed.returncode != 0:
        raise Refused(_github_trouble(pushed, key))
    if "[up to date]" in pushed.stdout and not staged:
        raise Refused(f"Nothing in {name} has changed since it was last saved to GitHub.")
    _github_git(home, project, ["config", "--local", f"branch.{branch}.remote", "origin"])
    _github_git(home, project, ["config", "--local", f"branch.{branch}.merge", f"refs/heads/{branch}"])
    commit = _github_git(home, project, ["rev-parse", "--short=8", "HEAD"]).stdout.strip()
    _log(home, f"{name}: saved to GitHub {repo}, branch {branch} ({len(staged)} files)")
    return {"project": name, "repo": repo, "branch": branch, "commit": commit, "files": staged[:200],
            "files_count": len(staged)}


# ── Entry ─────────────────────────────────────────────────────────────

OPS = {
    "projects": lambda home, a: projects(home),
    "create": lambda home, a: create(home, a.get("project", "")),
    "read": lambda home, a: read(home, a.get("project", ""), a.get("path", ""),
                                 a.get("start_line") or 1, a.get("lines") or MAX_READ_LINES),
    "search": lambda home, a: search(home, a.get("project", ""), a.get("text", ""), a.get("path", "")),
    "write": lambda home, a: write(home, a.get("project", ""), a.get("path", ""), a.get("content", ""),
                                   bool(a.get("only_new"))),
    "edit": lambda home, a: edit(home, a.get("project", ""), a.get("path", ""), a.get("old", ""),
                                 a.get("new", ""), bool(a.get("replace_all"))),
    "run": lambda home, a: run(home, a.get("project", ""), a.get("command", ""),
                               a.get("timeout_seconds") or 60, a.get("room_bytes") or 0, a.get("proxy") or ""),
    "snapshots": lambda home, a: snapshots(home, a.get("project", "")),
    "undo": lambda home, a: undo(home, a.get("project", ""), a.get("to", "") or ""),
    "changes": lambda home, a: changes(home, a.get("project", ""), a.get("snapshot", "") or ""),
    "plan": lambda home, a: plan(home, a.get("project", ""), a.get("steps"), a.get("goal"),
                                 a.get("proofs"), a.get("issues")),
    "map": lambda home, a: project_map(home, a.get("project", "")),
    "fetch": lambda home, a: fetch(home, a.get("project", ""), a.get("path", "") or ""),
    "zip": lambda home, a: zip_project(home, a.get("project", "")),
    "start": lambda home, a: start(home, a.get("project", ""), a.get("command", ""), a.get("job", ""),
                                   a.get("room_bytes") or 0),
    "job_output": lambda home, a: job_output(home, a.get("job", "")),
    "forget_job": lambda home, a: forget_job(home, a.get("job", "")),
    "stop_listening": lambda home, a: stop_listening(home, a.get("inodes")),
    "adopt": lambda home, a: adopt(home, a.get("from_home", ""), a.get("label", "")),
    "clear_home": lambda home, a: clear_home(home),
    "delete_project": lambda home, a: delete_project(home, a.get("project", "")),
    "bin": lambda home, a: bin_list(home),
    "restore_project": lambda home, a: restore_project(home, a.get("project", "")),
    "empty_bin": lambda home, a: empty_bin(home, a.get("project", "") or ""),
    "unpack": lambda home, a: unpack(home, a.get("project", ""), a.get("data", ""), a.get("from_project", ""),
                                     a.get("label", "")),
    "clone": lambda home, a: clone(home, a.get("project", ""), a.get("url", ""), a.get("proxy") or "",
                                   a.get("key") or "", a.get("room_bytes") or 0),
    "git_status": lambda home, a: git_status(home, a.get("project", "")),
    "git_save": lambda home, a: git_save(home, a.get("project", ""), a.get("message", ""), a.get("branch", ""),
                                         a.get("author_name", ""), a.get("author_email", ""), a.get("proxy") or "",
                                         a.get("key") or "", a.get("room_bytes") or 0),
}


def do(home: Path | str, op: str, args: dict | None = None) -> dict:
    home = Path(home)
    if op not in OPS:
        return {"error": f"The workbench can't do '{op}'."}
    try:
        (home / "projects").mkdir(parents=True, exist_ok=True)
        return OPS[op](home, args or {})
    except Refused as e:
        return {"error": str(e)}
    except subprocess.TimeoutExpired:
        return {"error": "That took too long, so it was stopped."}
    except (OSError, ValueError) as e:
        return {"error": f"That didn't work: {str(e)[:300]}"}


if __name__ == "__main__":  # pragma: no cover - run by service.py
    if sys.argv[1:2] == ["pack"]:
        os.umask(0o077)
        pack_all(Path(sys.argv[2]), sys.stdout.buffer)
        sys.exit()
    if sys.argv[1:2] == ["unpack"]:
        os.umask(0o077)
        try:
            print(json.dumps(put_back_all(Path(sys.argv[2]), sys.stdin.buffer, int(sys.argv[3]))))
        except Refused as e:
            print(json.dumps({"error": str(e)}))
        sys.exit()
    request = json.loads(sys.stdin.read() or "{}")
    os.umask(0o077)
    print(json.dumps(do(request.get("home", ""), request.get("op", ""), request.get("args") or {})))
