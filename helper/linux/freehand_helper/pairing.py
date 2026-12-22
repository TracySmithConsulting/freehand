"""Swap a pairing code for the computer's own key (`POST /api/helper/pair`).

FreeHand shows a code like 734-219 (good for ten minutes, used once). The Helper sends it with a
name for this computer and gets back a device id and a key. Same as the Windows Helper.
"""
from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .desktop import Refusal
from .settings import Settings


class PairingFailed(Refusal):
    """Pairing did not work. The message is plain words for the person."""


@dataclass(frozen=True)
class Paired:
    settings: Settings
    token: str


def post_json(url: str, body: dict, timeout: float = 20.0) -> tuple:
    """POST JSON and return (status, parsed reply). Raises OSError if FreeHand cannot be reached."""
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            status, raw = reply.status, reply.read()
    except urllib.error.HTTPError as err:
        status, raw = err.code, err.read()
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def pair(server: str, code: str, name: str, post: Callable = post_json) -> Paired:
    """Pair with the FreeHand at `server` (already tidied and checked, see address.py)."""
    if not "".join(ch for ch in code if ch.isdigit()):
        raise PairingFailed("Type the code that FreeHand shows, for example 734-219.")
    try:
        status, reply = post(server + "/api/helper/pair", {"code": code.strip(), "name": name.strip()})
    except OSError:
        raise PairingFailed(f"Couldn't reach FreeHand at {server}. Check the address, and that FreeHand is running.")
    except (http.client.HTTPException, ValueError):
        raise PairingFailed(f"Something answered at {server}, but it doesn't look like FreeHand. Is that the right address?")
    if status != 200 or not reply.get("ok", True) or not reply.get("token") or not reply.get("device_id"):
        detail = reply.get("detail") or reply.get("message")
        raise PairingFailed(str(detail) if detail and status != 200 else
                            f"FreeHand at {server} did not give this computer a key. Is that the right address?")
    return Paired(Settings(server, str(reply["device_id"]), str(reply.get("name") or name)), str(reply["token"]))
