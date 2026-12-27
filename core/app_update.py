"""The Update now button, for FreeHand installed by the Windows app (Dec 2026).

FreeHand can't update itself: it's never given Docker, so nothing that goes
wrong inside it can change what runs on the computer. The app by the clock
can, so the button leaves a note here, and the app (helper/windows,
FreeHandHelper.cs) asks every few seconds whether there is one:

  1. the owner presses Update now, and FreeHand backs itself up;
  2. the app sees the note, downloads the newest release and restarts
     FreeHand, saying here how far it has got;
  3. the page sees that FreeHand's version changed.

The note only ever says "update". What to download, and checking it, is the
app's own business, so this can't be used to install anything else.

The app proves itself with a word made from a secret that the installer
made and both already have (app_key). Everything here is in memory: after
the restart there's nothing left to do.
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import threading
import time
from typing import Optional

log = logging.getLogger(__name__)

APP_HEADER = "X-FreeHand-App"
HERE_FOR = 45            # the app asks every 10 seconds while it's running
PICK_UP_WITHIN = 90      # after the backup
QUIET_FOR = 20 * 60      # the app says something about once a minute

BY_THE_CLOCK = "right-click the FreeHand icon by the clock and choose Update FreeHand."

_lock = threading.Lock()
_seen = {"at": 0.0}
_job: dict = {}


class UpdateError(Exception):
    """Why it can't start, in words for the person."""


def app_key() -> str:
    """What the app must say, or "" when this FreeHand wasn't installed by it."""
    secret = os.environ.get("FREEHAND_LLM_PROXY_TOKEN", "").strip()
    return hashlib.sha256(f"freehand-app:{secret}".encode()).hexdigest() if secret else ""


def app_here() -> bool:
    return bool(_seen["at"]) and time.monotonic() - _seen["at"] < HERE_FOR


def _set(state: str, message: str) -> None:
    _job.update(state=state, message=message, at=time.monotonic())


def status() -> dict:
    """{"state": "" | "backing-up" | "waiting" | "working" | "failed", "message"}"""
    with _lock:
        quiet = time.monotonic() - _job.get("at", 0.0)
        if _job.get("state") == "waiting" and quiet > PICK_UP_WITHIN:
            _set("failed", "The FreeHand app didn't answer, so nothing was changed. To update, " + BY_THE_CLOCK)
        elif _job.get("state") == "working" and quiet > QUIET_FOR:
            _set("failed", "The update has gone quiet, so it may have stopped. To try again, " + BY_THE_CLOCK)
        return {"state": _job.get("state", ""), "message": _job.get("message", "")}


def busy() -> bool:
    return status()["state"] in ("backing-up", "waiting", "working")


def start() -> dict:
    """The owner pressed Update now."""
    from core import backups
    if busy():
        return status()
    if not app_here():
        raise UpdateError("The FreeHand app isn't answering. To update, " + BY_THE_CLOCK)
    with _lock:
        try:
            backup = backups.start_daily_now()
        except backups.BackupError as e:
            raise UpdateError(str(e))
        _job.clear()
        _job["id"] = secrets.token_hex(16)
        _set("backing-up", "Backing FreeHand up first...")
    threading.Thread(target=_after_backup, args=(_job["id"], backup["id"]), name="update", daemon=True).start()
    return status()


def _after_backup(job_id: str, backup_id: str) -> None:
    from core import backups
    while True:
        backup = backups.public_job()
        if backup.get("id") != backup_id or backup.get("state") != "working":
            break
        with _lock:
            _job["at"] = time.monotonic()
        time.sleep(0.5)
    with _lock:
        if _job.get("id") != job_id:
            return
        if backup.get("id") == backup_id and backup.get("state") == "done":
            _set("waiting", "Backed up. Starting the update...")
        else:
            why = backup.get("message", "") if backup.get("id") == backup_id else ""
            _set("failed", f"FreeHand couldn't be backed up, so it wasn't updated. {why}".strip())


# ── The app's side ───────────────────────────────────────────────────

def app_asks() -> str:
    """The app is here. Is there an update to do? Its id, or ""."""
    _seen["at"] = time.monotonic()
    waiting = status()["state"] == "waiting"
    return _job["id"] if waiting else ""


def app_says(job_id: str, state: str, message: str) -> bool:
    """How it's going. After a restart there's no note, but a failure still counts."""
    _seen["at"] = time.monotonic()
    if state not in ("working", "failed"):
        return False
    message = " ".join(str(message).split())[:600]
    with _lock:
        known: Optional[str] = _job.get("id")
        if known != job_id and not (known is None and state == "failed" and job_id):
            return False
        _job["id"] = job_id
        _set(state, message)
    if state == "failed":
        log.warning("update: %s", message)
    return True
