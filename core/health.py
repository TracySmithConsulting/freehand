"""Is every part of FreeHand working? (Dec 2026)

FreeHand still answers when its memory or WhatsApp has stopped, so it used
to say nothing, and it could be days before anyone noticed. Now it looks
once a minute. The owner's page always shows how each part is doing, and
when one has been out for five minutes the page says so at the top, with
what to do, and the owner's devices are notified.

Only what's meant to be working is watched: WhatsApp once it has been
connected here, and not while it's switched off; memory unless it's
switched off, or was never set up. What has worked is remembered in
``vault/health.json``, as a lost WhatsApp link looks just like one that
was never made.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger("freehand.health")

OUT_AFTER = 5 * 60              # a restart or a short break isn't worth a word
TELL_AGAIN_AFTER = 24 * 3600    # one that comes and goes: at most one notification a day

NAMES = {"memory": "Memory", "whatsapp": "WhatsApp"}
OUT = {
    "memory": ("FreeHand's memory isn't working",
               "FreeHand still answers, but it can't use what it remembers about you, or remember anything new. "
               "What it already remembers isn't lost. It often comes back by itself. "),
    "slow": ("FreeHand's memory is too slow",
             "Looking up what FreeHand remembers takes too long, so it answers without it. Nothing is lost. "
             "It may just be that this computer is very busy. Close what you don't need, and ask FreeHand something. "),
    "whatsapp": ("FreeHand isn't connected to WhatsApp",
                 "FreeHand isn't getting your WhatsApp messages. Check that the phone FreeHand is linked to is on and "
                 "has internet. Then, on that phone, look in WhatsApp under Linked devices. If FreeHand isn't "
                 "there any more, link it again under Chat apps. If you don't want WhatsApp any more, "
                 "switch it off there."),
    "bridge": ("FreeHand isn't connected to WhatsApp",
               "The part of FreeHand that talks to WhatsApp has stopped, so FreeHand isn't getting your WhatsApp "
               "messages. It often comes back by itself. "),
}
# What else to do about a part of FreeHand itself.
RESTART = "If it doesn't, restart FreeHand, or this computer."
ASK_THE_HOST = "If it doesn't, tell whoever hosts this FreeHand."

_lock = threading.Lock()
_parts: dict[str, dict] = {}     # name: {"ok", "why", "since", "clock"}
_told: dict[str, float] = {}
_looked = False


def _file():
    from core import database
    return database.VAULT_DIR / "health.json"


def _worked_before() -> set:
    try:
        return set(json.loads(_file().read_text(encoding="utf-8"))["worked"])
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def _has_worked(name: str, before: set) -> None:
    if name in before:
        return
    try:
        _file().write_text(json.dumps({"worked": sorted(before | {name})}), encoding="utf-8")
    except OSError as e:
        log.warning("couldn't write health.json: %s", e)


def _memory(before: set) -> Optional[tuple]:
    """(ok, why), or None if there's nothing to watch."""
    from core import long_memory
    if not long_memory.enabled():
        return None
    ok = long_memory.status()["reachable"]
    if not ok and "memory" not in before and not (
            os.environ.get("FREEHAND_HINDSIGHT_URL") or long_memory._settings().get("hindsight_url")):
        return None
    if ok and long_memory.too_slow():
        return False, "slow"
    return ok, "memory"


def _whatsapp(before: set) -> Optional[tuple]:
    from core import gateway
    bridge = gateway._bridge_health()
    if bridge["paused"] or not (bridge["connected"] or "whatsapp" in before):
        return None
    return bridge["connected"], "whatsapp" if bridge["running"] else "bridge"


def check(clock=time.monotonic) -> None:
    """Look at each part once. Called every minute (core/scheduler.py)."""
    global _looked
    _looked = True
    before = _worked_before()
    for name, look in (("memory", _memory), ("whatsapp", _whatsapp)):
        try:
            found = look(before)
        except Exception:
            log.exception("couldn't check on %s", name)
            continue
        tell = None
        with _lock:
            was = _parts.get(name)
            if found is None:
                _parts.pop(name, None)
                continue
            ok, why = found
            if was is None or was["ok"] != ok:
                was = {"since": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "clock": clock(),
                       "logged": False}
            now = {**was, "ok": ok, "why": why}
            if not ok and not now["logged"] and clock() - now["clock"] >= OUT_AFTER:
                now["logged"] = True
                if name not in _told or clock() - _told[name] >= TELL_AGAIN_AFTER:
                    _told[name] = clock()
                    tell = OUT[why][0]
                log.warning("%s has been out since %s", NAMES[name], now["since"])
            elif ok and (_parts.get(name) or {}).get("logged"):
                log.warning("%s is working again", NAMES[name])
            _parts[name] = now
        if ok:
            _has_worked(name, before)
            before = before | {name}
        if tell:
            _notify(tell, name)


def _notify(title: str, name: str) -> None:
    try:
        from core import people, web_push
        web_push.send_soon(people.OWNER_ID, title, "Open FreeHand to see what to do.",
                           url="/#command", tag=f"health-{name}", kind="notices")
    except Exception:
        log.exception("couldn't notify the owner")


def overview(clock=time.monotonic) -> list[dict]:
    """For the owner's page: each part that's meant to be working."""
    if not _looked:  # FreeHand has only just started
        check(clock)
    with _lock:
        parts = {name: dict(p) for name, p in _parts.items()}
    shown = []
    for name in NAMES:
        p = parts.get(name)
        if p is None:
            continue
        # "wait": it has only just stopped, or is still starting.
        state = "ok" if p["ok"] else "out" if clock() - p["clock"] >= OUT_AFTER else "wait"
        item = {"id": name, "name": NAMES[name], "state": state, "since": p["since"]}
        if state == "out":
            from core import backups
            item["title"], item["help"] = OUT[p["why"]]
            if p["why"] != "whatsapp":
                item["help"] += ASK_THE_HOST if backups.hosted() else RESTART
        shown.append(item)
    return shown


def forget() -> None:
    global _looked
    with _lock:
        _looked = False
        _parts.clear()
        _told.clear()
