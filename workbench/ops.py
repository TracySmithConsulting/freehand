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


def _plan_file(home: Path, name: str) -> Path:
    return home / ".plans" / f"{name}.json"


def plan(home: Path, name: str, items=None) -> dict:
    """The plan for a bigger job: a short to-do list the person can read.
    With items, the plan is replaced by them; without, it's read."""
    _project(home, name)
    path = _plan_file(home, name)
    if items is not None:
        if not isinstance(items, list) or len(items) > 30:
            raise Refused("A plan is a list of up to 30 steps.")
        clean = []
        for item in items:
            text = str((item or {}).get("step") or "").strip()[:200] if isinstance(item, dict) else str(item)[:200]
            if not text:
                continue
            status = (item.get("status") if isinstance(item, dict) else "") or "to do"
            if status not in ("to do", "doing", "done"):
                status = "to do"
            clean.append({"step": text, "status": status})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(clean), encoding="utf-8")
    try:
        steps = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        steps = []
    done = sum(1 for s in steps if s["status"] == "done")
    return {"project": name, "plan": steps, "done": done, "total": len(steps)}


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


def write(home: Path, name: str, path: str, content: str) -> dict:
    project = _project(home, name)
    target = _inside(project, path)
    if target == project.resolve() or target.is_dir():
        raise Refused("Give a file name to write, not a folder.")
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


def _stop_leftovers() -> None:
    """Stop everything still running as this person once a command is done
    (stage 1 has no background jobs), so nothing it started lives on. Only
    as their own workbench user: that's all kill(-1) can reach, and it
    spares this process."""
    if not _sandboxed():
        return
    import signal
    for _ in range(3):  # a runaway program may still be making copies
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            return
        time.sleep(0.1)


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
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "TERM": "dumb",
           "NO_COLOR": "1", "PYTHONUNBUFFERED": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    if os.name == "nt":
        env = {**os.environ, "HOME": str(home), "NO_COLOR": "1"}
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


# ── Entry ─────────────────────────────────────────────────────────────

OPS = {
    "projects": lambda home, a: projects(home),
    "create": lambda home, a: create(home, a.get("project", "")),
    "read": lambda home, a: read(home, a.get("project", ""), a.get("path", ""),
                                 a.get("start_line") or 1, a.get("lines") or MAX_READ_LINES),
    "search": lambda home, a: search(home, a.get("project", ""), a.get("text", ""), a.get("path", "")),
    "write": lambda home, a: write(home, a.get("project", ""), a.get("path", ""), a.get("content", "")),
    "edit": lambda home, a: edit(home, a.get("project", ""), a.get("path", ""), a.get("old", ""),
                                 a.get("new", ""), bool(a.get("replace_all"))),
    "run": lambda home, a: run(home, a.get("project", ""), a.get("command", ""),
                               a.get("timeout_seconds") or 60, a.get("room_bytes") or 0, a.get("proxy") or ""),
    "snapshots": lambda home, a: snapshots(home, a.get("project", "")),
    "undo": lambda home, a: undo(home, a.get("project", ""), a.get("to", "") or ""),
    "changes": lambda home, a: changes(home, a.get("project", ""), a.get("snapshot", "") or ""),
    "plan": lambda home, a: plan(home, a.get("project", ""), a.get("steps")),
    "fetch": lambda home, a: fetch(home, a.get("project", ""), a.get("path", "") or ""),
    "zip": lambda home, a: zip_project(home, a.get("project", "")),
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
    request = json.loads(sys.stdin.read() or "{}")
    os.umask(0o077)
    print(json.dumps(do(request.get("home", ""), request.get("op", ""), request.get("args") or {})))
