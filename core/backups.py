"""Backups of this FreeHand, for the Backups page (docs/backups.md).

A backup is one zip file: everything in the vault (settings, chats, jobs,
documents, keys), FreeHand's long-term memories, exported from Hindsight,
and everyone's workbench projects (core/workbench_backup.py). There are two ways to have one:

- **Every day, by itself**, kept in the vault for a week (``.backups``).
  They aren't locked: the vault beside them holds the same keys.
- **A file to save somewhere else**, locked with a password, because it
  holds the keys to the person's accounts and may end up on a USB stick or
  in a cloud folder. FreeHand never keeps the password.

And one is made around every update, by itself (``before_update``): when a
new version starts for the first time, it copies its databases, settings
and keys before it changes any of them, and makes a backup from that copy
once it's running.

Putting one back happens in two steps, so a FreeHand that's running never
has its files changed under it. First everything is checked and unpacked
beside the vault's files (``stage``). Then FreeHand restarts, and swaps them
before it opens anything (``finish_restore``). If that is cut off, the next
start carries on; if it can't be done, the old files go back. What FreeHand
had just before is backed up first, so putting one back can be undone.

Some things stay as they are now, whatever the backup says, so an old
backup can't let anyone back in: FreeHand's own key, who's signed in on
which device, and which computers are paired.

Not in a backup: connections kept by OpenConnector and
the WhatsApp link (each lives in its own container), and voice models.

Nothing here imports FreeHand's other parts at the top: ``finish_restore``
runs before they have read anything.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sqlite3
import struct
import threading
import time
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("freehand.backups")

FOLDER = ".backups"             # in the vault; core/people.py keeps everyone's tools out of it
LOGS = ".logs"                  # core/problem_log.py: this computer's own, so not in a backup
FORMAT = 1
KEEP_DAILY = 7
KEEP_BEFORE = 3                 # made just before putting another one back, or an update
RECENT = 60 * 60                # Update now has just made one, so an update needs no other
CLOCK_SLACK = 5                 # seconds a new file's time may be ahead of the clock, as on Windows
SPARE_BYTES = 300 * 1024 * 1024
MAX_UPLOAD = 4 * 1024 * 1024 * 1024
DAILY_FROM_HOUR = 2             # or when the computer is next on
MIN_PASSWORD = 10
MEMORIES = "memories.zip"        # the owner's; everyone else's are in memories/ (core/memory_stores.py)
MEMORIES_WAITING = "memories-to-put-back"
PROJECT_RE = re.compile(r"projects/\d{1,6}\.tar\.gz")    # one person's workbench projects each
MOST_PROJECTS_KEPT = 500 * 1024 * 1024      # in each backup on this computer: there are up to 13
MOST_PROJECTS_IN_A_FILE = 3 * 1024 ** 3     # a file has to fit in MAX_UPLOAD to be opened again
SUFFIX = ".fhbackup"
SQLITE = b"SQLite format 3\x00"
NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}-(daily|before-restore|before-update)\.zip$")

_busy = threading.Lock()        # one backup, or one putting back, at a time
_noting = threading.RLock()     # state.json: memories and projects come back at the same time
_job: dict = {}                 # what the page shows: {"what", "state", "message", ...}


class BackupError(Exception):
    """Why it didn't work, in words for the person."""


# ── Where things are ─────────────────────────────────────────────────

def _vault() -> Path:
    from core import agent_config
    return Path(agent_config.VAULT_DIR)


def _home() -> Path:
    return _vault() / FOLDER


def _tmp() -> Path:
    path = _home() / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    for folder in (_home(), path):
        _private(folder, 0o700)
    return path


def _private(path: Path, mode: int = 0o600) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _state() -> dict:
    try:
        data = json.loads((_home() / "state.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(**changes) -> None:
    _tmp()
    with _noting:
        state = {**_state(), **changes}
        fresh = _home() / "state.json.new"
        fresh.write_text(json.dumps(state), encoding="utf-8")
        os.replace(fresh, _home() / "state.json")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("freehand-agent")
    except Exception:
        return ""


def _numbers(version: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", str(version or ""))[:3])


def hosted() -> bool:
    """Someone else runs this FreeHand and backs it up every night
    (scripts/tenant_backups.py). Its vault can hold keys that are theirs,
    not the person's, so it's never handed out here."""
    from core import visitors
    return bool(visitors.proxy_name())


def daily_on() -> bool:
    return _state().get("daily", True) is not False


def set_daily(on: bool) -> None:
    _save_state(daily=bool(on))


# ── Making one ───────────────────────────────────────────────────────

def _files() -> list[Path]:
    """Everything in the vault, except backups, links to other places, and
    the parts of a database that its copy already has."""
    vault, found = _vault(), []

    def cant(e: OSError):
        raise BackupError(f"FreeHand couldn't open {Path(e.filename or vault).name} in its folder.")
    for folder, folders, names in os.walk(vault, onerror=cant):
        here = Path(folder)
        if here == vault:
            folders[:] = [d for d in folders if d not in (FOLDER, LOGS)]
        folders[:] = sorted(d for d in folders if not (here / d).is_symlink())
        for name in sorted(names):
            path = here / name
            if path.is_symlink() or not path.is_file() or name.endswith(("-wal", "-shm", "-journal")):
                continue
            found.append(path)
    return found


def _room_for(need: int) -> None:
    free = shutil.disk_usage(_tmp()).free
    if free < need + SPARE_BYTES:
        raise BackupError(f"There isn't enough room on the disk. It may need {_size(need + SPARE_BYTES)}, "
                          f"and {_size(free)} is free.")


def _size(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB" if n >= 1024 ** 3 else f"{max(1, round(n / 1024 ** 2))} MB"


def _is_database(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(16) == SQLITE
    except OSError:
        return False


def _copy_database(path: Path, to: Path) -> None:
    """A whole copy of a database that may be in use."""
    source = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        copy = sqlite3.connect(str(to))
        try:
            source.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")
        finally:
            copy.close()
    finally:
        source.close()


def _add(z: zipfile.ZipFile, path: Path, name: str, sums: dict) -> None:
    """One file into the zip, with its checksum."""
    digest = hashlib.sha256()
    entry = zipfile.ZipInfo(name, time.localtime()[:6])
    entry.compress_type = zipfile.ZIP_STORED if name.endswith(".gz") else zipfile.ZIP_DEFLATED
    with open(path, "rb") as source, z.open(entry, "w", force_zip64=True) as out:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
            out.write(chunk)
    sums[name] = digest.hexdigest()


def make(kind: str, say: Callable[[str], None] = lambda text: None, earlier: Optional[Path] = None,
         version: str = "") -> Path:
    """A new backup, in the temporary folder. The caller moves it on.

    ``earlier`` is a folder with the vault's own files (not those in its
    folders) as they were before an update by ``version``: they go in
    instead of today's."""
    from core import memory_stores, workbench_backup
    tmp = _tmp()
    files = {"vault/" + path.relative_to(_vault()).as_posix(): path for path in _files()}
    if earlier is not None:
        files = {name: path for name, path in files.items() if name.count("/") > 1}
        files.update({"vault/" + path.name: path for path in _top_files(earlier) if path.name != PLAN})
    total = 0
    for path in files.values():
        try:
            total += path.stat().st_size
        except OSError:
            pass
    _room_for(total * 2)
    out = tmp / f"new-{secrets.token_hex(6)}.zip"
    copy = tmp / f"copy-{secrets.token_hex(6)}"
    try:
        memories, about_memories = "missing", {}
        say("Copying your memories...")
        memory_files = copy.with_suffix(".mem")
        try:
            memories, about_memories = memory_stores.export_all(memory_files)
        except Exception as e:  # the rest is still worth having
            log.warning("backup: memories couldn't be exported: %s", e)
        projects, packed = "missing", {}
        say("Copying your workbench projects...")
        project_files = copy.with_suffix(".projects")
        try:
            projects, packed = workbench_backup.export_all(
                project_files, MOST_PROJECTS_IN_A_FILE if kind == "file" else MOST_PROJECTS_KEPT)
        except Exception as e:
            log.warning("backup: workbench projects couldn't be copied: %s", e)
        say("Copying your settings, chats and documents...")
        sums: dict = {}
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            for name, path in files.items():
                try:
                    if _is_database(path):
                        _copy_database(path, copy)
                        _add(z, copy, name, sums)
                        copy.unlink()
                    else:
                        _add(z, path, name, sums)
                except FileNotFoundError:
                    if path.exists():
                        raise
                    # gone since the list was made: a finished temporary file
                except (OSError, sqlite3.Error) as e:
                    log.warning("backup: %s: %s", name, e)
                    raise BackupError(f"FreeHand couldn't copy {path.name}, so there's no backup.")
            if memories == "saved":
                if (memory_files / "owner.zip").is_file():
                    _add(z, memory_files / "owner.zip", MEMORIES, sums)
                for name in about_memories["whose_memories"]:
                    _add(z, memory_files / Path(name).name, name, sums)
            for name in packed:
                _add(z, project_files / name, f"projects/{name}", sums)
                (project_files / name).unlink()
            z.writestr("manifest.json", json.dumps({
                "format": FORMAT, "app": version or _version(), "made": _now(), "kind": kind,
                "memories": memories, **about_memories, "projects": projects,
                "whose": {f"projects/{name}": person for name, person in packed.items()}, "sha256": sums}))
        _private(out)
        say("Checking it...")
        check(out)
        return out
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    finally:
        for left in (copy, Path(str(copy) + "-journal")):
            left.unlink(missing_ok=True)
        shutil.rmtree(copy.with_suffix(".mem"), ignore_errors=True)
        shutil.rmtree(copy.with_suffix(".projects"), ignore_errors=True)


def _keep(made: Path, kind: str, spare: Optional[Path] = None) -> Path:
    """Move a finished backup to where they're kept, and let the oldest of
    its kind go (but never ``spare``, the one being put back)."""
    at = datetime.now(_tz())
    while (dest := _home() / f"{at.strftime('%Y-%m-%d-%H%M%S')}-{kind}.zip").exists():
        at += timedelta(seconds=1)      # never over another one
    os.replace(made, dest)
    same = sorted(p for p in _home().glob(f"*-{kind}.zip") if NAME_RE.match(p.name))
    for old in same[:-(KEEP_DAILY if kind == "daily" else KEEP_BEFORE)]:
        if old != spare:
            old.unlink(missing_ok=True)
    return dest


def _tz():
    from core import scheduler
    return scheduler.local_tz()


# ── Reading one ──────────────────────────────────────────────────────

def _manifest(z: zipfile.ZipFile) -> dict:
    try:
        data = json.loads(z.read("manifest.json"))
        assert isinstance(data["sha256"], dict) and isinstance(data["format"], int)
        return data
    except (KeyError, ValueError, AssertionError, TypeError):
        raise BackupError("That isn't a FreeHand backup.")


def _safe(name: str) -> bool:
    """A name that stays inside the vault when it's unpacked."""
    from core import memory_stores
    if name == MEMORIES or PROJECT_RE.fullmatch(name) or memory_stores.STORE_RE.fullmatch(name):
        return True
    parts = name.split("/")
    return (len(parts) > 1 and parts[0] == "vault" and parts[1] != FOLDER
            and not any(p in ("", ".", "..") or "\\" in p or ":" in p or "\x00" in p for p in parts))


def check(path: Path) -> dict:
    """Read a whole backup and make sure it's complete and undamaged.
    Returns what it says about itself."""
    try:
        with zipfile.ZipFile(path) as z:
            about = _manifest(z)
            if about["format"] > FORMAT or _numbers(about.get("app")) > _numbers(_version()):
                raise BackupError("That backup is from a newer FreeHand than this one. Update this FreeHand first.")
            names = [n for n in z.namelist() if n != "manifest.json"]
            if sorted(names) != sorted(about["sha256"]) or not all(_safe(n) for n in names):
                raise BackupError("That backup isn't complete, so it can't be used.")
            for name in names:
                digest = hashlib.sha256()
                with z.open(name) as f:
                    while chunk := f.read(1024 * 1024):
                        digest.update(chunk)
                if digest.hexdigest() != about["sha256"][name]:
                    raise BackupError("That backup is damaged, so it can't be used.")
            return about
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, zlib.error) as e:
        log.warning("backup: %s can't be read: %s", path.name, e)
        raise BackupError("That backup is damaged, so it can't be used.")


# ── The file with a password ─────────────────────────────────────────
# AES-256-GCM over pieces of 1 MB, each with its number and whether it's
# the last one, so a piece can't be moved, dropped or cut off unnoticed.
# The key comes from the password with scrypt, which makes guessing slow.

MAGIC = b"FreeHand backup 1\n"
PIECE = 1024 * 1024


def _key(password: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    import unicodedata
    # The same letters typed on another keyboard can be coded differently.
    plain = unicodedata.normalize("NFC", password).encode("utf-8")
    return Scrypt(salt=salt, length=32, n=2 ** 16, r=8, p=2).derive(plain)


def _nonce(number: int, last: bool) -> bytes:
    return struct.pack(">QxxxB", number, 1 if last else 0)


def lock(path: Path, to: Path, password: str) -> None:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt = secrets.token_bytes(16)
    box, head = AESGCM(_key(password, salt)), MAGIC + salt
    with open(path, "rb") as source, open(to, "wb") as out:
        _private(to)
        out.write(head)
        piece, number = source.read(PIECE), 0
        while True:
            after = source.read(PIECE)
            out.write(box.encrypt(_nonce(number, not after), piece, head))
            if not after:
                return
            piece, number = after, number + 1


def unlock(path: Path, to: Path, password: str) -> None:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    with open(path, "rb") as source, open(to, "wb") as out:
        _private(to)
        head = source.read(len(MAGIC) + 16)
        if not head.startswith(MAGIC) or len(head) != len(MAGIC) + 16:
            raise BackupError("That isn't a FreeHand backup file. Its name ends in .fhbackup.")
        box = AESGCM(_key(password, head[len(MAGIC):]))
        piece, number = source.read(PIECE + 16), 0
        while True:
            after = source.read(PIECE + 16)
            try:
                out.write(box.decrypt(_nonce(number, not after), piece, head))
            except (InvalidTag, ValueError):
                raise BackupError("That password doesn't open this backup. Check it and try again." if number == 0
                                  else "That backup file is damaged or cut short, so it can't be used.")
            if not after:
                return
            piece, number = after, number + 1


def password_problem(password) -> Optional[str]:
    if not isinstance(password, str) or len(password.strip()) < MIN_PASSWORD:
        return f"Choose a password of at least {MIN_PASSWORD} letters. Four words in a row make a good one."
    return None


# ── What the page asks for ───────────────────────────────────────────

def overview() -> dict:
    kept = []
    for path in sorted(_home().glob("*.zip"), reverse=True) if _home().is_dir() else []:
        found = NAME_RE.match(path.name)
        if not found:
            continue
        try:
            with zipfile.ZipFile(path) as z:
                about = _manifest(z)
            kept.append({"name": path.name, "made": about.get("made", ""), "kind": found.group(1),
                         "size": _size(path.stat().st_size), "memories": about.get("memories"),
                         "projects": about.get("projects")})
        except (BackupError, zipfile.BadZipFile, OSError):
            kept.append({"name": path.name, "made": "", "kind": found.group(1), "size": "", "damaged": True})
    state = _state()
    return {"hosted": False, "daily": daily_on(), "kept": kept, "job": public_job(),
            "saved": state.get("saved", ""), "problem": state.get("problem", ""),
            "restored": state.get("restored")}


def public_job() -> dict:
    return {k: v for k, v in _job.items() if not k.startswith("_")}


def _run(what: str, work: Callable[[], dict]) -> dict:
    """Do it in the background; the page asks how it's going."""
    if not _busy.acquire(blocking=False):
        raise BackupError("FreeHand is already busy with a backup. Wait for it to finish.")
    _job.clear()
    _job.update({"id": secrets.token_hex(8), "what": what, "state": "working", "message": "Starting..."})

    def run():
        try:
            _job.update({"state": "done", **work()})
        except BackupError as e:
            _job.update({"state": "failed", "message": str(e)})
        except Exception as e:
            log.exception("backup: %s failed", what)
            _job.update({"state": "failed", "message": f"That didn't work ({type(e).__name__}). Nothing was changed."})
        finally:
            _busy.release()
    threading.Thread(target=run, name="backup", daemon=True).start()
    return public_job()


def _say(text: str) -> None:
    _job["message"] = text


def _left_out(about: dict) -> str:
    """What isn't in a backup that was just made, and why."""
    said = ""
    if about.get("memories") == "missing":
        said += " Your long-term memories aren't in it, because FreeHand's memory couldn't be reached."
    why = {"missing": "the workbench couldn't be reached", "no room": "there isn't enough room on the disk",
           "too big": "they're too big"}.get(about.get("projects"))
    if why:
        said += f" Your workbench projects aren't in it, because {why}."
        if about["projects"] == "too big" and about.get("kind") != "file":
            said += " A backup file you save can hold more."
    return said


def start_file(password: str) -> dict:
    """A locked file to save somewhere else."""
    problem = password_problem(password)
    if problem:
        raise BackupError(problem)

    def work():
        _tidy()
        made = make("file", _say)
        try:
            _say("Locking it with your password...")
            locked = _tmp() / f"file-{_job['id']}{SUFFIX}"
            lock(made, locked, password)
            with zipfile.ZipFile(made) as z:
                left_out = _left_out(_manifest(z))
        finally:
            made.unlink(missing_ok=True)
        return {"message": "Your backup is ready." + left_out,
                "file": f"FreeHand backup {datetime.now(_tz()).strftime('%Y-%m-%d')}{SUFFIX}",
                "size": _size(locked.stat().st_size)}
    return _run("file", work)


def finished_file(job_id: str) -> Optional[tuple]:
    """The locked file and its name, for the page to save."""
    path = _tmp() / f"file-{job_id}{SUFFIX}"
    if _job.get("id") != job_id or _job.get("state") != "done" or not path.is_file():
        return None
    return path, _job["file"]


def file_was_saved() -> None:
    _save_state(saved=_now())


def start_daily_now() -> dict:
    """The daily backup, now, because the person asked."""
    def work():
        made = _keep(make("daily", _say), "daily")
        _save_state(problem="")
        with zipfile.ZipFile(made) as z:
            return {"message": "Backed up." + _left_out(_manifest(z))}
    return _run("now", work)


def _tidy(older_than: float = 0) -> None:
    """Clear out what an earlier page left behind."""
    for path in _tmp().iterdir():
        try:
            if path.is_file() and time.time() - path.stat().st_mtime >= older_than:
                path.unlink()
        except OSError:
            pass


# ── Every day, by itself ─────────────────────────────────────────────

def daily(now: Optional[datetime] = None) -> bool:
    """Make today's backup if it's time and there isn't one. Asked every
    half hour (core/scheduler.py), so a computer that's off at night is
    backed up when it's next on. Whether one was made."""
    if hosted() or not daily_on():
        return False
    _tidy(older_than=24 * 60 * 60)      # an unfinished upload, or a file nobody saved
    now = now or datetime.now(_tz())
    today = now.strftime("%Y-%m-%d")
    if now.hour < DAILY_FROM_HOUR or any(_home().glob(f"{today}-*-daily.zip")):
        return False
    if not _busy.acquire(blocking=False):
        return False
    try:
        _keep(make("daily"), "daily")
        _save_state(problem="")
        return True
    except Exception as e:
        if not isinstance(e, BackupError):
            log.exception("the daily backup failed")
        words = str(e) if isinstance(e, BackupError) else "Something went wrong."
        if not _state().get("problem"):     # once, not every half hour
            from core import notices, people
            notices.add(f"FreeHand couldn't make its daily backup. {words} It keeps trying. "
                        "You can see your backups on the Backups page.", "Backups", person=people.OWNER_ID)
        _save_state(problem=words)
        return False
    finally:
        _busy.release()


# ── Around an update ─────────────────────────────────────────────────

PLAN = "before-update.plan"     # written last, so half a copy is never used


def _update_copy() -> Path:
    return _home() / "update"


def _top_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and not p.is_symlink() and not p.name.endswith(("-wal", "-shm", "-journal")))


def _just_backed_up() -> bool:
    for path in _home().glob("*.zip"):
        try:
            if NAME_RE.match(path.name) and -CLOCK_SLACK <= time.time() - path.stat().st_mtime < RECENT:
                return True
        except OSError:
            pass
    return False


def before_update() -> bool:
    """Called at every start, before FreeHand opens its database. If this is
    another version than last time, copy what a new version may change: the
    files at the top of the vault. Documents and the rest stay as they are,
    so they can wait for finish_update_copy(). Whether a copy was made.

    It never stops FreeHand from starting: the update has already happened."""
    if hosted():
        return False
    now, last = _version(), _state().get("version")
    if not now or now == last:
        return False
    vault, place = _vault(), _update_copy()
    try:
        if not (vault / "agent.db").is_file():
            return False                # a new FreeHand: there's nothing to lose
        if (place / PLAN).is_file():
            return False                # still there from an update before this one, and older is safer
        if _just_backed_up():
            return False
        files = _top_files(vault)
        _room_for(sum(p.stat().st_size for p in files))
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(parents=True)
        _private(place, 0o700)
        for path in files:
            to = place / path.name
            if _is_database(path):
                _copy_database(path, to)
            else:
                shutil.copyfile(path, to)
            _private(to)
        (place / PLAN).write_text(json.dumps({"from": last or ""}), encoding="utf-8")
        return True
    except Exception as e:
        log.warning("no copy was made before the update to %s: %s", now, e)
        shutil.rmtree(place, ignore_errors=True)
        _tell_no_copy(str(e) if isinstance(e, BackupError) else "")
        return False
    finally:
        try:
            _save_state(version=now)
        except OSError as e:
            log.warning("couldn't note FreeHand's version: %s", e)


def _tell_no_copy(why: str) -> None:
    from core import notices, people
    try:
        notices.add("FreeHand was updated, but it couldn't make a backup of how it was before. "
                    + (why + " " if why else "") + "You can see your backups on the Backups page.",
                    "Backups", person=people.OWNER_ID)
    except sqlite3.Error:
        log.exception("couldn't tell the owner")


def finish_update_copy(tries: int = 30, wait: float = 10.0) -> Optional[Path]:
    """Make a whole backup from before_update()'s copy. In the background,
    once FreeHand has started. If that's cut off, the next start does it."""
    from core import long_memory
    place = _update_copy()
    if not (place / PLAN).is_file():
        return None
    for _ in range(tries):              # memory starts more slowly than FreeHand
        state = long_memory.status()
        if state["reachable"] or not state["enabled"]:
            break
        time.sleep(wait)
    with _busy:
        try:
            before = json.loads((place / PLAN).read_text(encoding="utf-8")).get("from") or ""
            made = _keep(make("before-update", earlier=place, version=before), "before-update")
        except Exception as e:
            log.warning("the copy from before the update couldn't be made into a backup: %s", e)
            if not _state().get("update_problem"):      # once, not at every start
                _tell_no_copy(str(e) if isinstance(e, BackupError) else "")
                _save_state(update_problem=True)
            return None
        shutil.rmtree(place, ignore_errors=True)
        _save_state(update_problem=False)
        return made


def memories_are_needed() -> bool:
    """Is a copy of the memories as they were still to be made, or some
    still to be put back? Nothing is moved until then (memory_stores)."""
    return ((_update_copy() / PLAN).is_file() or (_home() / MEMORIES_WAITING).is_dir()
            or (_staged() / "plan.json").is_file())


def after_start() -> None:
    if (_update_copy() / PLAN).is_file():
        threading.Thread(target=finish_update_copy, name="before-update", daemon=True).start()


# ── Putting one back ─────────────────────────────────────────────────

def upload_path() -> tuple[str, Path]:
    """Where a file the person chose is received."""
    if _busy.locked():
        raise BackupError("FreeHand is already busy with a backup. Wait for it to finish.")
    _tidy()
    upload = secrets.token_hex(8)
    return upload, _tmp() / f"upload-{upload}"


def start_opening(upload: str, password: str) -> dict:
    """Open a locked file and say what's in it. Nothing is changed yet."""
    path = _tmp() / f"upload-{upload}"
    if not re.fullmatch(r"[0-9a-f]{16}", str(upload)) or not path.is_file():
        raise BackupError("Choose the backup file again.")

    def work():
        _room_for(path.stat().st_size)
        opened = _tmp() / f"opened-{upload}.zip"
        _say("Opening it...")
        try:
            unlock(path, opened, str(password or ""))
            _say("Checking it...")
            about = check(opened)
        except BaseException:
            opened.unlink(missing_ok=True)
            raise
        path.unlink(missing_ok=True)
        return {"message": "The backup is whole.", "opened": upload, "made": about.get("made", ""),
                "app": about.get("app", ""), "memories": about.get("memories"), "projects": about.get("projects")}
    return _run("open", work)


def start_restore(name: str = "", opened: str = "") -> dict:
    """Get a backup ready to put back, then restart FreeHand to do it."""
    if name:
        if not NAME_RE.match(name) or not (_home() / name).is_file():
            raise BackupError("That backup isn't there any more.")
        source = _home() / name
    else:
        source = _tmp() / f"opened-{opened}.zip"
        if not re.fullmatch(r"[0-9a-f]{16}", str(opened)) or not source.is_file():
            raise BackupError("Open the backup file again.")

    def work():
        _say("Checking the backup...")
        about = check(source)
        _say("Backing up what FreeHand has now...")
        _keep(make("before-restore", _say), "before-restore", spare=source)
        _say("Getting it ready...")
        stage(source, about)
        restarts = _restarts_itself()
        if restarts:
            threading.Thread(target=_restart, name="restart", daemon=True).start()
        return {"state": "restarting" if restarts else "waiting",
                "message": "FreeHand is restarting to put it back. This page comes back by itself."
                if restarts else "Ready. Close FreeHand and start it again, and it's put back."}
    return _run("restore", work)


def _restarts_itself() -> bool:
    from core import folders
    return folders.in_docker()


def _restart() -> None:
    """Docker starts FreeHand again whenever it ends (restart: unless-stopped)."""
    time.sleep(3)               # so the page hears about it
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(8)               # open connections can hold up a tidy end
    os._exit(0)


def _staged() -> Path:
    return _home() / "restore"


def stage(source: Path, about: dict) -> None:
    """Unpack a checked backup beside the vault's files. The plan is
    written last, so a half-unpacked one is never used."""
    place = _staged()
    shutil.rmtree(place, ignore_errors=True)
    new = place / "new"
    new.mkdir(parents=True)
    _private(place, 0o700)
    with zipfile.ZipFile(source) as z:
        _room_for(sum(i.file_size for i in z.infolist()))
        for info in z.infolist():
            if info.filename == "manifest.json" or not _safe(info.filename):
                continue
            to = new / info.filename[len("vault/"):] if info.filename.startswith("vault/") else place / info.filename
            to.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as f, open(to, "wb") as out:
                shutil.copyfileobj(f, out, 1024 * 1024)
            _private(to)
    if (place / "projects").is_dir():
        whose = {name.split("/")[1]: person for name, person in (about.get("whose") or {}).items()
                 if PROJECT_RE.fullmatch(name)}
        (place / "projects" / "whose.json").write_text(json.dumps(whose), encoding="utf-8")
    if (place / MEMORIES).is_file() or (place / "memories").is_dir():
        from core import memory_stores
        (place / "memories").mkdir(exist_ok=True)
        if (place / MEMORIES).is_file():
            os.replace(place / MEMORIES, place / "memories" / "owner.zip")
        whose = {name: str(person) for name, person in (about.get("whose_memories") or {}).items()
                 if memory_stores.STORE_RE.fullmatch(name) and (place / name).is_file()}
        # One from before each person had a store has everyone's in the owner's.
        (place / "memories" / memory_stores.WAITING).write_text(json.dumps(
            {"whose": whose, "mixed": about.get("memories_mixed", True)}), encoding="utf-8")
    for path in new.rglob("*"):
        if path.is_file() and _is_database(path):
            conn = sqlite3.connect(str(path))
            try:
                sound = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            except sqlite3.Error:
                sound = False
            finally:
                conn.close()
            if not sound:
                raise BackupError("A database in that backup is damaged, so it can't be used.")
    (place / "plan.json").write_text(json.dumps(
        {"made": about.get("made", ""), "step": "out"}), encoding="utf-8")


def _keep_who_may_come_in(new: Path) -> None:
    """FreeHand's key, signed-in devices and paired computers stay as they
    are now: a phone signed out last week mustn't be let back in."""
    vault = _vault()
    try:
        key = json.loads((vault / "settings.json").read_text(encoding="utf-8")).get("api_key")
    except (OSError, ValueError, AttributeError):
        key = None
    if key:
        path = new / "settings.json"
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            settings = {}
        settings["api_key"] = key
        path.write_text(json.dumps(settings), encoding="utf-8")
        _private(path)
    helpers = vault / "helpers.json"
    (new / "helpers.json").unlink(missing_ok=True)
    if helpers.is_file():
        shutil.copyfile(helpers, new / "helpers.json")
        _private(new / "helpers.json")
    # Whose memories are where stays true until the backup's own are back
    # (memory_stores.put_back), and if it has none.
    from core import memory_stores
    stores = vault / memory_stores.FILE
    if stores.is_file():
        shutil.copyfile(stores, new / memory_stores.FILE)
        _private(new / memory_stores.FILE)

    rows, columns = [], ("token_hash", "person", "created_at", "expires_at", "device")
    if (vault / "agent.db").is_file():
        now = sqlite3.connect(str(vault / "agent.db"), timeout=30)
        try:
            rows = now.execute(f"SELECT {', '.join(columns)} FROM person_sessions").fetchall()
        except sqlite3.Error:
            pass                # nobody has signed in here yet
        finally:
            now.close()
    if (new / "agent.db").is_file():
        then = sqlite3.connect(str(new / "agent.db"))
        try:
            tables = {r[0] for r in then.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "person_sessions" in tables:
                then.execute("DROP TABLE person_sessions")
            then.execute("CREATE TABLE person_sessions (token_hash TEXT PRIMARY KEY, person TEXT NOT NULL,"
                         " created_at TEXT NOT NULL, expires_at TEXT NOT NULL, device TEXT NOT NULL DEFAULT '')")
            then.executemany("INSERT INTO person_sessions VALUES (?, ?, ?, ?, ?)", rows)
            if "sign_in_links" in tables:
                then.execute("DELETE FROM sign_in_links")
            then.commit()
        finally:
            then.close()


def _move_all(source: Path, to: Path) -> None:
    to.mkdir(parents=True, exist_ok=True)
    for item in list(source.iterdir()):
        if item.name not in (FOLDER, LOGS):
            os.replace(item, to / item.name)


def finish_restore() -> None:
    """Swap the vault's files for the ones unpacked by ``stage``. Called
    before FreeHand opens anything (server.py). Safe to be cut off at any
    point: the next start carries on from the step it had reached."""
    vault, place = _vault(), _staged()
    plan_file = place / "plan.json"
    if not plan_file.is_file():
        return
    old, new = place / "old", place / "new"

    def step(name: str) -> None:
        plan["step"] = name
        fresh = place / "plan.json.new"
        fresh.write_text(json.dumps(plan), encoding="utf-8")
        os.replace(fresh, plan_file)
    plan: dict = {}
    result = {"at": _now()}
    try:
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        result["made"] = plan.get("made", "")
        if plan["step"] == "out":
            if not old.exists():        # not cut off partway: the vault is still whole
                _keep_who_may_come_in(new)
            _move_all(vault, old)
            step("in")
        if plan["step"] == "in":
            _move_all(new, vault)
            step("done")
        result["ok"] = True
    except Exception as e:
        log.exception("a backup couldn't be put back")
        result["ok"] = False
        try:
            if old.is_dir():
                # Whatever came in goes, and what was there returns.
                if plan.get("step") == "in":
                    _move_all(vault, place / "half")
                _move_all(old, vault)
        except OSError:
            log.exception("the old files are in %s", old)
            print(f"[ERROR] Putting a backup back failed ({e}), and so did undoing it. "
                  f"FreeHand's files from before are in {old}.")
            os.replace(plan_file, place / "plan.failed.json")
            return
    if result["ok"] and (place / "memories").is_dir():
        shutil.rmtree(_home() / MEMORIES_WAITING, ignore_errors=True)
        os.replace(place / "memories", _home() / MEMORIES_WAITING)
        result["memories"] = "waiting"
    if result["ok"] and (place / "projects").is_dir():
        shutil.rmtree(_home() / PROJECTS_WAITING, ignore_errors=True)    # from a backup put back before this one
        os.replace(place / "projects", _home() / PROJECTS_WAITING)
        result["projects"] = "waiting"
    _save_state(restored=result, told=False)
    shutil.rmtree(place, ignore_errors=True)


def after_restore() -> None:
    """Once FreeHand has started: hold what was due in the meantime, tell
    the owner, and put the memories back."""
    if not _home().is_dir():
        return
    _tidy()
    state = _state()
    restored = state.get("restored") or {}
    if restored and state.get("told") is False:
        from core import notices, people, scheduler, security
        if restored.get("ok"):
            security.reject_everyones_approvals()   # they may have been answered since
            held = scheduler.after_a_gap()
            text = "FreeHand was put back from the backup. Everything it had before was backed up first."
            if restored.get("memories"):
                text += " Your memories follow: FreeHand tells you when they're back."
            if restored.get("projects"):
                text += " So do your workbench projects."
            if held:
                text += (f" {held} one-time job{'s' if held != 1 else ''} from before now "
                         f"{'are' if held != 1 else 'is'} paused, in case {'they have' if held != 1 else 'it has'} "
                         "already been done. See Scheduled jobs.")
        else:
            text = "FreeHand couldn't put the backup back, so everything is as it was before."
        notices.add(text, "Backups", person=people.OWNER_ID)
        _save_state(told=True)
    if (_home() / MEMORIES_WAITING).is_dir():
        threading.Thread(target=_memories_back, name="memories-back", daemon=True).start()
    if (_home() / PROJECTS_WAITING).is_dir():
        threading.Thread(target=_projects_back, name="projects-back", daemon=True).start()


def _note_restored(**changes) -> None:
    with _noting:
        _save_state(restored={**(_state().get("restored") or {}), **changes})


PROJECTS_WAITING = "projects-to-put-back"


def _projects_back(tries: int = 60, wait: float = 20.0) -> None:
    """Everyone's workbench projects, one person at a time. Each file goes
    once it's done, so if this is cut off, the next start does the rest."""
    from core import notices, people, workbench_backup
    place = _home() / PROJECTS_WAITING
    trouble, binned = [], 0
    if not workbench_backup.installed():
        trouble.append("This FreeHand has no workbench.")
    elif workbench_backup.whose(tries=tries, wait=wait) is None:
        return      # it isn't there: try again at the next start
    else:
        try:
            whose = json.loads((place / "whose.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            whose = {}
        for name, person in sorted(whose.items()):
            if not (place / name).is_file():
                continue
            try:
                binned += len(workbench_backup.put_back(place / name, person).get("binned") or [])
            except workbench_backup.CantPutBack as e:
                if str(e) not in trouble:
                    trouble.append(str(e))
            (place / name).unlink(missing_ok=True)
    shutil.rmtree(place, ignore_errors=True)
    _note_restored(projects="failed" if trouble else "back")
    if trouble:
        text = "Some workbench projects from the backup couldn't be put back. " + " ".join(trouble)
    else:
        text = "Your workbench projects are back too."
    if binned:
        text += (f" {binned} that had changed since {'are' if binned != 1 else 'is'} in the workbench's bin, "
                 "as you had them.")
    notices.add(text, "Backups", person=people.OWNER_ID)


def _memories_back(tries: int = 60, wait: float = 20.0) -> None:
    """Memory starts more slowly than FreeHand, so wait for it."""
    from core import long_memory, memory_stores, notices, people
    waiting = _home() / MEMORIES_WAITING
    done = False
    for _ in range(tries):
        try:
            if memory_stores.put_back(waiting):
                done = True
                break
        except long_memory.CantImport as e:
            log.warning("the memories couldn't be put back: %s", e)
            break
        time.sleep(wait)
    else:
        return      # memory isn't there: try again at the next start
    shutil.rmtree(waiting, ignore_errors=True)
    _note_restored(memories="back" if done else "failed")
    notices.add("Your memories are back too." if done else
                "FreeHand couldn't put the memories from the backup back. It still has the ones it had before.",
                "Backups", person=people.OWNER_ID)
