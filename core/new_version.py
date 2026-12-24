"""Is there a newer FreeHand? (Dec 2026)

FreeHand doesn't update itself, and people didn't know when a fix was out:
Jeffrey's first-run 401 was fixed in v0.1.33, but nothing told him. Now
FreeHand asks GitHub, at most once a day, which release is the newest, and
the console tells the owner when it's newer than this one, with how to get
it.

The question sends nothing about the person: it's the same public page
anyone can open. FREEHAND_UPDATE_CHECK=off in .env stops it.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Optional

LATEST_URL = "https://api.github.com/repos/TracySmithConsulting/freehand/releases/latest"
RELEASE_PAGE = "https://github.com/TracySmithConsulting/freehand/releases/tag/v{version}"
ONE_DAY = 24 * 3600
AFTER_A_FAILURE = 3600  # no internet, or GitHub busy: ask again in an hour
TIMEOUT_SECONDS = 10

HOW_WINDOWS = ("To get it, right-click the FreeHand icon by the clock and choose Update FreeHand. "
               "Your settings and memories stay.")
HOW_LINUX = "To get it, run the install line again. FreeHand is backed up first, and your settings and memories stay."

_kept: dict = {"at": 0.0, "wait": 0, "latest": None}


def switched_off() -> bool:
    return os.environ.get("FREEHAND_UPDATE_CHECK", "").strip().lower() in ("off", "0", "no", "false")


def parse(version: str) -> Optional[tuple]:
    """"v0.1.33" -> (0, 1, 33). None for anything else (a test build,
    a "-beta"), so only proper releases are offered."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (version or "").strip())
    return tuple(int(n) for n in m.groups()) if m else None


def is_newer(latest: str, mine: str) -> bool:
    a, b = parse(latest), parse(mine)
    return bool(a and b and a > b)


def on_windows() -> bool:
    """FreeHand installed by the Windows app runs in WSL, whose kernel says
    "microsoft"."""
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        return os.name == "nt"


async def _ask_github() -> Optional[str]:
    import aiohttp
    timeout = aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "FreeHand"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(LATEST_URL) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    return tag.lstrip("v") if parse(tag) else None


async def latest() -> Optional[str]:
    """The newest release, from GitHub at most once a day."""
    now = time.time()
    if _kept["at"] and now - _kept["at"] < _kept["wait"]:
        return _kept["latest"]
    try:
        found = await _ask_github()
    except Exception:
        found = None
    _kept.update(at=now, wait=ONE_DAY if found else AFTER_A_FAILURE, latest=found or _kept["latest"])
    return _kept["latest"]


async def check(mine: str) -> dict:
    """{"version", "how", "page"} when a newer FreeHand is out, else {}."""
    if switched_off():
        return {}
    newest = await latest()
    if not newest or not is_newer(newest, mine):
        return {}
    return {"version": newest, "how": HOW_WINDOWS if on_windows() else HOW_LINUX,
            "page": RELEASE_PAGE.format(version=newest)}
