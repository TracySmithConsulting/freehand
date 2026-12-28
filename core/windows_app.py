"""Is the Windows app that installed this FreeHand out of date? (Dec 2026)

The app (helper/windows) updates FreeHand, but a downloaded FreeHand.exe
can't replace itself, and nothing told people to get the newer one. Now
FreeHand's page tells the owner, with the steps.

What FreeHand knows about the app:

  * version 0.6.2 and later ask FreeHand every 10 seconds whether there's
    an update to do (core/app_update.py);
  * the ones after 0.6.3 also say their own version, and whether they came
    from the Microsoft Store, which updates them;
  * one that never asks is older than 0.6.2, or closed. So the last answer
    is kept in ``vault/windows-app.json``: an app that's only closed isn't
    out of date.

OLDEST_FINE only goes up when people really need the newer app, as getting
it by hand is a chore. Nothing is asked over the internet for this.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

OLDEST_FINE = "0.6.2"           # Update now works, and FreeHand starts with Windows
BEFORE_IT_SAID = "0.6.2"        # asks, but doesn't say its version: 0.6.2 or 0.6.3
GIVE_IT = 10 * 60               # it may still be busy starting or updating FreeHand
DOWNLOAD = "https://github.com/TracySmithConsulting/freehand/releases/download/helper-latest/FreeHand.exe"
VERSION_HEADER = "X-FreeHand-App-Version"
STORE_HEADER = "X-FreeHand-App-Store"

WHY = ("The FreeHand app for Windows on the computer FreeHand runs on is out of date. The new one has fixes, and "
       "makes the Update now button work on this page. The old app can't update itself, so please "
       "get the new one by hand. Your memories, settings and connections stay as they are.")
STEPS = [
    "On that computer, download the new app with the link after these steps. Keep the file somewhere it can stay, "
    "such as your Documents folder, as Windows will start FreeHand from there.",
    "Right-click the FreeHand icon by the clock and choose Quit. Don't choose Uninstall. With a screen reader, press "
    "Windows+B, use the arrow keys to find FreeHand Helper, and press the Applications key or Shift+F10.",
    "Open the file you downloaded. If Windows warns that it doesn't know the app, choose More info, then Run anyway.",
]
STORE_WHY = "The FreeHand app for Windows on the computer FreeHand runs on is out of date."
STORE_STEPS = ["On that computer, open the Microsoft Store, find FreeHand, and choose Update."]

_lock = threading.Lock()
_started = time.monotonic()


def _file() -> Path:
    from core import database
    return database.VAULT_DIR / "windows-app.json"


def _number(version: str) -> Optional[tuple]:
    m = re.fullmatch(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5})", str(version or "").strip())
    return tuple(int(n) for n in m.groups()) if m else None


def last_seen() -> dict:
    """{"version", "store"} of the app that last asked, or {}."""
    try:
        seen = json.loads(_file().read_text(encoding="utf-8"))
        return seen if _number(seen["version"]) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def seen(version: str = "", store: str = "") -> None:
    """The app just asked. Written down only when something changed."""
    now = {"version": version.strip() if _number(version) else BEFORE_IT_SAID, "store": store == "1"}
    with _lock:
        if now == last_seen():
            return
        try:
            _file().write_text(json.dumps(now), encoding="utf-8")
        except OSError as e:
            log.warning("couldn't write windows-app.json: %s", e)


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def installed_by_it() -> bool:
    """The app keeps FreeHand in /opt/freehand in a small Linux of its own.
    From in here that shows as Windows' Linux (its kernel says "microsoft")
    with the vault coming from that folder. A FreeHand in Docker Desktop, or
    on a Linux computer, isn't the app's."""
    if "microsoft" not in _read("/proc/version").lower():
        return False
    return any(line.split()[3:5] == ["/opt/freehand/vault", "/app/vault"]
               for line in _read("/proc/self/mountinfo").splitlines())


def out_of_date() -> dict:
    """{"for", "why", "steps", "download"} if the owner should get a newer app, else {}."""
    from core import backups, new_version
    if backups.hosted() or new_version.switched_off() or not installed_by_it():
        return {}
    app = last_seen()
    if app:
        if _number(app["version"]) >= _number(OLDEST_FINE):
            return {}
    elif time.monotonic() - _started < GIVE_IT:
        return {}
    if app.get("store"):
        return {"for": OLDEST_FINE, "why": STORE_WHY, "steps": STORE_STEPS, "download": ""}
    return {"for": OLDEST_FINE, "why": WHY, "steps": STEPS, "download": DOWNLOAD}
