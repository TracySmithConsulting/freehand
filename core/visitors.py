"""Who's knocking, on a hosted FreeHand (docs/design/hosted-front-door.md, step 3).

A hosted FreeHand sits behind the server's Caddy, so every request seems to
come from Caddy. FREEHAND_BEHIND_PROXY names it (the set-up command writes
it into each tenant's compose file), and then FreeHand believes what Caddy
says about the visitor's own address. It believes nobody else: a request
that comes from anywhere but Caddy can write what it likes in the header.
Caddy itself throws away whatever a visitor put there.

With the visitor known, one that keeps asking for codes, or keeps getting
them wrong, is made to wait: TRIES in MINUTES. That's on top of the limits
for each person in core/sessions.py, and it's for the visitor's address,
so one stranger's guessing doesn't shut the door on everyone else.

A visitor whose address isn't one from the internet isn't slowed down.
Docker hands some connections (IPv6 ones on many servers) to Caddy as if
they all came from the server itself, and one stranger would otherwise
lock out everybody who came in that way. The limits for each person still
hold for them.

Not behind Caddy, nothing here does anything.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import threading
import time

TRIES = 20
MINUTES = 15
# IPv6 visitors are given a whole /64 each, so that's what counts as one.
IPV6_PREFIX = 64
# How many visitors are remembered at once. Past it the oldest are let go.
MOST = 10_000

TOO_MANY = f"Too many tries. Wait {MINUTES} minutes, then try again."

_LOOK_AGAIN_SECONDS = 60
_LOOK_AGAIN_SOON_SECONDS = 5

_lock = threading.Lock()
_tries: dict[str, list] = {}   # visitor -> when each try was
_proxy: dict = {"name": "", "addresses": frozenset(), "checked": None}


def proxy_name() -> str:
    """The container name of the Caddy in front, or "" when there's none."""
    return os.environ.get("FREEHAND_BEHIND_PROXY", "").strip()


def _look_up(name: str) -> frozenset:
    try:
        return frozenset(info[4][0] for info in socket.getaddrinfo(name, None))
    except OSError:
        return frozenset()


async def _proxy_addresses(peer: str = "") -> frozenset:
    """Caddy's own addresses. Looked up again now and then, and soon when
    someone else seems to be asking: Caddy may have been started afresh."""
    name = proxy_name()
    if not name:
        return frozenset()
    if _proxy["name"] != name:
        _proxy.update(name=name, addresses=frozenset(), checked=None)
    wait = _LOOK_AGAIN_SECONDS if peer in _proxy["addresses"] else _LOOK_AGAIN_SOON_SECONDS
    if _proxy["checked"] is None or time.monotonic() - _proxy["checked"] > wait:
        _proxy["checked"] = time.monotonic()
        found = await asyncio.get_running_loop().run_in_executor(None, _look_up, name)
        if found:   # a name that can't be looked up just now keeps its last address
            _proxy["addresses"] = found
    return _proxy["addresses"]


async def ready() -> bool:
    """Is this FreeHand told it's behind Caddy, and can it tell Caddy apart?
    The set-up command asks before it takes the password off."""
    return bool(await _proxy_addresses())


def _one_visitor(address: str) -> str:
    """The address as it's counted, or "" when it isn't an internet one."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return ""
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if not ip.is_global:
        return ""
    if ip.version == 6:
        return str(ipaddress.ip_network((ip, IPV6_PREFIX), strict=False))
    return str(ip)


async def visitor(request) -> str:
    """Whose request this is, or "" when that can't be known."""
    peer = request.client.host if request.client else ""
    if not peer or peer not in await _proxy_addresses(peer):
        return ""
    # Caddy adds the address it saw at the end.
    return _one_visitor(request.headers.get("x-forwarded-for", "").split(",")[-1])


def _recent(who: str, now: float) -> list:
    return [t for t in _tries.get(who, ()) if now - t < MINUTES * 60]


def too_many(who: str) -> bool:
    if not who:
        return False
    with _lock:
        return len(_recent(who, time.monotonic())) >= TRIES


def count(who: str) -> None:
    """One more try from this visitor."""
    if not who:
        return
    now = time.monotonic()
    with _lock:
        recent = _recent(who, now)
        _tries.pop(who, None)          # to the end: the newest are kept
        _tries[who] = (recent + [now])[-TRIES:]
        while len(_tries) > MOST:
            _tries.pop(next(iter(_tries)))
