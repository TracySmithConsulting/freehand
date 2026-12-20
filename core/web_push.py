"""Notifications on a phone or another device (docs/other-devices.md).

When FreeHand needs a yes, or has a reminder or a job's result, it can tell
a device that has asked for notifications, even with FreeHand closed. This
is the web's own standard for it (Web Push): FreeHand sends a short message
to the notification service of that device's browser (Google's, Apple's,
Mozilla's or Microsoft's), and the service wakes the device.

- **Nothing readable leaves FreeHand.** Each message is encrypted for that
  one device (RFC 8291). The service sees that a message came and when,
  never what it says.
- **Brief on purpose.** A notification shows on a locked screen, so it says
  "FreeHand needs your yes", never what for. The details are in FreeHand.
- **Only known notification services.** A device says where its
  notifications go. That address is only accepted over https and when it
  belongs to one of SERVICES, so nobody who's signed in can make FreeHand
  send requests to another computer on its own network.
- **A device's notifications end with its sign-in.** Each is tied to the
  sign-in it was switched on with; signed out or expired, it's forgotten
  the next time FreeHand would have used it. So is one the service says
  no longer exists.
- **No extra library.** `cryptography` is already FreeHand's; the sending
  is Python's own.
  The encryption is checked against the standard's own worked example
  (tests/test_web_push.py).

FreeHand's key for this (RFC 8292, "VAPID") is made once and kept in the
vault (web_push_key.json). It only proves to the service that a message is
from this FreeHand; it protects nothing else.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sqlite3
import struct
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

log = logging.getLogger(__name__)

# Whose notification services FreeHand will send to: Chrome, Edge and
# Samsung's browser on Android (Google), Safari (Apple), Firefox (Mozilla)
# and Edge on Windows (Microsoft). A host must be one of these or end with
# a dot and one of these.
SERVICES = ("fcm.googleapis.com", "push.apple.com", "push.services.mozilla.com", "notify.windows.com")

KEY_FILE = "web_push_key.json"
RECORD_SIZE = 4096
# A service needn't take more than 4096 bytes in all; this leaves room for
# the 86-byte header, the padding mark and the seal (RFC 8291, section 4).
MAX_MESSAGE = 3000
KEEP_SECONDS = 24 * 60 * 60     # how long a service keeps trying a device that's off
PROOF_SECONDS = 12 * 60 * 60    # how long each proof of who's sending lasts (at most 24 hours)
TIMEOUT_SECONDS = 10
CONTACT = "https://github.com/TracySmithConsulting/freehand"

_lock = threading.Lock()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    text = str(text or "").strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


# ── FreeHand's own key ───────────────────────────────────────────────

def _key_path():
    from core import database
    return database.VAULT_DIR / KEY_FILE


def _key() -> ec.EllipticCurvePrivateKey:
    """FreeHand's key for notifications, made the first time it's needed."""
    path = _key_path()
    with _lock:
        try:
            number = int.from_bytes(_unb64(json.loads(path.read_text(encoding="utf-8"))["private"]), "big")
            return ec.derive_private_key(number, ec.SECP256R1())
        except (OSError, ValueError, KeyError, TypeError):
            pass
        key = ec.generate_private_key(ec.SECP256R1())
        private = key.private_numbers().private_value.to_bytes(32, "big")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Owner-only from the moment it exists, not after a chmod.
        handle = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump({"private": _b64(private)}, f)
        return key


def public_key() -> str:
    """What a browser needs to switch notifications on for this FreeHand."""
    return _b64(_point(_key().public_key()))


def _contact() -> str:
    """Who a notification service can reach about this FreeHand: its own
    https address when it has one, else FreeHand's home on GitHub."""
    try:
        from core import agent_config, other_devices
        settings = agent_config._load_settings()
        for address in (other_devices.saved_address(settings), agent_config.resolve_public_base_url(settings)):
            if str(address or "").startswith("https://"):
                return str(address)
    except Exception:
        log.debug("No address of FreeHand's own for notifications", exc_info=True)
    return CONTACT


def _proof(endpoint: str) -> str:
    """The Authorization header: a short-lived, signed note saying this
    FreeHand is sending to that service (RFC 8292)."""
    parts = urlsplit(endpoint)

    def part(value: dict) -> str:
        return _b64(json.dumps(value, separators=(",", ":")).encode("utf-8"))

    unsigned = part({"typ": "JWT", "alg": "ES256"}) + "." + part({
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int(time.time()) + PROOF_SECONDS,
        "sub": _contact(),
    })
    r, s = decode_dss_signature(_key().sign(unsigned.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"vapid t={unsigned}.{_b64(signature)}, k={public_key()}"


# ── Encrypting for one device (RFC 8291) ─────────────────────────────

def encrypt(message: bytes, p256dh: str, auth: str, _sender=None, _salt: Optional[bytes] = None) -> bytes:
    """`message`, sealed so that only the device that gave `p256dh` (its
    public key) and `auth` (its secret) can read it. `_sender` and `_salt`
    are new and random every time; they're only passed in by the test that
    checks this against the standard's worked example."""
    device_point, secret = _unb64(p256dh), _unb64(auth)
    if len(device_point) != 65 or len(secret) != 16:
        raise ValueError("Not a device's notification keys")
    if len(message) > MAX_MESSAGE:
        raise ValueError("Too long for a notification")
    device = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), device_point)  # checks it's on the curve
    sender = _sender or ec.generate_private_key(ec.SECP256R1())
    salt = _salt or os.urandom(16)
    sender_point = _point(sender.public_key())

    def derive(length: int, salt_: bytes, info: bytes, material: bytes) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt_, info=info).derive(material)

    shared = sender.exchange(ec.ECDH(), device)
    material = derive(32, secret, b"WebPush: info\x00" + device_point + sender_point, shared)
    key = derive(16, salt, b"Content-Encoding: aes128gcm\x00", material)
    nonce = derive(12, salt, b"Content-Encoding: nonce\x00", material)
    sealed = AESGCM(key).encrypt(nonce, message + b"\x02", None)   # \x02: the last (and only) record
    return salt + struct.pack(">IB", RECORD_SIZE, len(sender_point)) + sender_point + sealed


# ── Which devices want notifications ─────────────────────────────────

def allowed_endpoint(url: str) -> bool:
    """Is this address one of the notification services', over https?"""
    url = str(url or "")
    if not url or len(url) > 2000 or any(ch.isspace() for ch in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or port not in (None, 443) or parts.username or parts.password:
        return False
    return any(host == service or host.endswith("." + service) for service in SERVICES)


def _conn() -> sqlite3.Connection:
    from core import database
    conn = sqlite3.connect(str(database.DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS push_devices ("
        " endpoint TEXT PRIMARY KEY,"
        " person TEXT NOT NULL,"
        " session TEXT NOT NULL DEFAULT '',"    # the sign-in it was switched on with; '' is FreeHand's own key
        " p256dh TEXT NOT NULL,"
        " auth TEXT NOT NULL,"
        " device TEXT NOT NULL DEFAULT '',"
        " created_at TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS push_record ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " at TEXT NOT NULL,"
        " person TEXT NOT NULL,"
        " device TEXT NOT NULL DEFAULT '',"
        " service TEXT NOT NULL DEFAULT '',"
        " what TEXT NOT NULL)"
    )
    # The kinds of notification a person has switched off (KINDS, below).
    conn.execute("CREATE TABLE IF NOT EXISTS push_off (person TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY (person, kind))")
    return conn


# ── A short record of what happened ──────────────────────────────────
# A phone's notifications once stopped and nothing said why (Dec 2026).
# So FreeHand notes when a device's notifications are switched on, switched
# off or ended, and when one couldn't be sent: when, whose device, what
# kind of device, whose notification service, and what happened. Never the
# device's address at the service, and never what a notification said.

RECORD_KEPT = 200
ON = "Notifications switched on."
OFF = "Notifications switched off on the device."
SIGNED_OUT = "Notifications ended, because the device was signed out or its sign-in ran out."
GONE = "Notifications ended, because {service}'s notification service said this device no longer has them."
REFUSED = "A notification wasn't sent: {service}'s notification service answered {status}."
UNREACHED = "A notification wasn't sent: {service}'s notification service couldn't be reached."
BROKE = "A notification wasn't sent: something went wrong in FreeHand ({error})."
_WHOSE = (("googleapis.com", "Google"), ("apple.com", "Apple"), ("mozilla.com", "Mozilla"), ("windows.com", "Microsoft"))


def _whose(endpoint: str) -> str:
    """Whose notification service an address belongs to, by name."""
    try:
        host = (urlsplit(str(endpoint or "")).hostname or "").lower()
    except ValueError:
        host = ""
    return next((name for end, name in _WHOSE if host == end or host.endswith("." + end)), "the browser")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _note(conn: sqlite3.Connection, row, what: str, **details) -> None:
    """Add a line to the record, on a connection the caller commits. `row`
    is the device (person, device, endpoint). The same thing about the same
    device, with nothing else in between, is noted once a day, so a service
    that's down for an afternoon doesn't push everything else out."""
    service = _whose(row["endpoint"])
    what = what.format(service=service, **details)
    person, device = row["person"], str(row["device"] or "")
    last = conn.execute("SELECT what, at FROM push_record WHERE person = ? AND device = ? AND service = ? "
                        "ORDER BY id DESC LIMIT 1", (person, device, service)).fetchone()
    now = _stamp()
    if last is not None and last["what"] == what and last["at"][:10] == now[:10]:
        return
    conn.execute("INSERT INTO push_record (at, person, device, service, what) VALUES (?, ?, ?, ?, ?)",
                 (now, person, device, service, what))
    conn.execute("DELETE FROM push_record WHERE id <= (SELECT MAX(id) FROM push_record) - ?", (RECORD_KEPT,))


def record(limit: int = 30) -> list[dict]:
    """What happened with notifications lately, newest first."""
    conn = _conn()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT at, person, device, what FROM push_record ORDER BY id DESC LIMIT ?", (int(limit),))]
    finally:
        conn.close()


def sessions_on() -> set:
    """The sign-ins (named as in sessions.name_of) whose device has notifications on."""
    conn = _conn()
    try:
        return {r["session"] for r in conn.execute("SELECT session FROM push_devices WHERE session != ''")}
    finally:
        conn.close()


def forget_person(person_id: str) -> None:
    """Someone has left this FreeHand: nothing about their devices is kept."""
    conn = _conn()
    try:
        conn.execute("DELETE FROM push_devices WHERE person = ?", (person_id,))
        conn.execute("DELETE FROM push_record WHERE person = ?", (person_id,))
        conn.execute("DELETE FROM push_off WHERE person = ?", (person_id,))
        conn.commit()
    finally:
        conn.close()


def forget_devices(person_id: str, why: str) -> None:
    """Switch notifications off on all of this person's devices, and note why."""
    conn = _conn()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT endpoint, person, device FROM push_devices WHERE person = ?", (person_id,))]
    finally:
        conn.close()
    _forget(rows, why)


# ── What each person wants to be notified about ──────────────────────
# Everything, until they say otherwise. Their choice goes for all their
# devices. A worry about a child isn't a kind: a parent with notifications
# on is always told (core/children.py).

KINDS = {
    "yes": "When FreeHand needs my yes",
    "notices": "A reminder, or a job's result",
    "children": "When my child is waiting for my yes, and their weekly summary",
    "answered": "When a parent has answered my request",
}
ENDED_BY_PARENT = "Notifications ended, because a parent switched them off."


def kinds_for(person_id: str) -> list:
    """The kinds that can reach this person: a child's own, or a grown-up's
    (with their children's, if they're a parent)."""
    from core import children
    if children.is_child(person_id):
        return ["notices", "answered"]
    return ["yes", "notices"] + (["children"] if children.children_for(person_id) else [])


def _off(person_id: str) -> set:
    conn = _conn()
    try:
        return {r["kind"] for r in conn.execute("SELECT kind FROM push_off WHERE person = ?", (person_id,))}
    finally:
        conn.close()


def choices(person_id: str) -> list[dict]:
    """What this person can be notified about, and whether they want each."""
    off = _off(person_id)
    return [{"id": kind, "label": KINDS[kind], "on": kind not in off} for kind in kinds_for(person_id)]


def choose(person_id: str, kind: str, on: bool) -> None:
    """Switch one kind of notification on or off for this person."""
    if kind not in kinds_for(person_id):
        raise ValueError("FreeHand doesn't know that kind of notification.")
    conn = _conn()
    try:
        if on:
            conn.execute("DELETE FROM push_off WHERE person = ? AND kind = ?", (person_id, kind))
        else:
            conn.execute("INSERT OR IGNORE INTO push_off (person, kind) VALUES (?, ?)", (person_id, kind))
        conn.commit()
    finally:
        conn.close()


def _may_tell(person_id: str, kind: str) -> bool:
    """May this person be notified about this, now? A child only if a
    parent has allowed it, and never in their quiet hours. Anyone, only
    the kinds they haven't switched off."""
    from core import children
    if children.is_child(person_id):
        if not children.rules(person_id)["notifications"] or children.in_quiet_hours(person_id):
            return False
    return not kind or kind not in KINDS or kind not in _off(person_id)


def subscribe(person_id: str, subscription: dict, session: str = "", device: str = "") -> None:
    """Switch notifications on for the device that sent `subscription`
    (what its browser gave it: endpoint, keys.p256dh, keys.auth). `session`
    is the hash of the sign-in it's using, or "" for FreeHand's own key.
    Raises ValueError, in plain words, when it can't be used."""
    subscription = subscription if isinstance(subscription, dict) else {}
    keys = subscription.get("keys") if isinstance(subscription.get("keys"), dict) else {}
    endpoint = str(subscription.get("endpoint") or "").strip()
    p256dh, auth = str(keys.get("p256dh") or "").strip(), str(keys.get("auth") or "").strip()
    if not allowed_endpoint(endpoint):
        raise ValueError("FreeHand doesn't know this browser's notification service, so it can't notify this device.")
    try:
        encrypt(b"{}", p256dh, auth)
    except (ValueError, TypeError):
        raise ValueError("This browser's notification details aren't complete. Switch notifications on again.") from None
    device = str(device or "")[:80]
    conn = _conn()
    try:
        session = str(session or "")
        before = conn.execute("SELECT person, created_at FROM push_devices WHERE endpoint = ?", (endpoint,)).fetchone()
        mine = before is not None and before["person"] == person_id
        # One browser, one address at its service. "Notify me" pressed twice
        # in a hurry left FreeHand with two for one browser (Dec 2026). So an
        # older one that's plainly this browser's own is replaced, not kept
        # beside the new one: one from the same sign-in, or, on FreeHand's
        # own computer (no sign-in), from the same kind of browser.
        older = 0
        if session:
            older = conn.execute("DELETE FROM push_devices WHERE person = ? AND session = ? AND endpoint != ?",
                                 (person_id, session, endpoint)).rowcount
        elif device:
            older = conn.execute("DELETE FROM push_devices WHERE person = ? AND session = '' AND device = ? AND endpoint != ?",
                                 (person_id, device, endpoint)).rowcount
        conn.execute(
            "INSERT OR REPLACE INTO push_devices (endpoint, person, session, p256dh, auth, device, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            # "Still on" keeps the day it was switched on.
            (endpoint, person_id, session, p256dh, auth, device, before["created_at"] if mine else _stamp()),
        )
        # Not each time the page opens and says "still on": only when it's new, or now someone else's.
        if not mine and not older:
            _note(conn, {"person": person_id, "device": device, "endpoint": endpoint}, ON)
        conn.commit()
    finally:
        conn.close()


def unsubscribe(person_id: str, endpoint: str) -> bool:
    """Switch notifications off for one of this person's devices."""
    endpoint = str(endpoint or "").strip()
    conn = _conn()
    try:
        row = conn.execute("SELECT person, device, endpoint FROM push_devices WHERE person = ? AND endpoint = ?",
                           (person_id, endpoint)).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM push_devices WHERE person = ? AND endpoint = ?", (person_id, endpoint))
        _note(conn, row, OFF)
        conn.commit()
        return True
    finally:
        conn.close()


def is_on(person_id: str, endpoint: str) -> bool:
    conn = _conn()
    try:
        return conn.execute("SELECT 1 FROM push_devices WHERE person = ? AND endpoint = ?",
                            (person_id, str(endpoint or "").strip())).fetchone() is not None
    finally:
        conn.close()


def _forget(rows: list, why: str, **details) -> None:
    """Forget these devices, and note why."""
    if not rows:
        return
    conn = _conn()
    try:
        for row in rows:
            conn.execute("DELETE FROM push_devices WHERE endpoint = ?", (row["endpoint"],))
            _note(conn, row, why, **details)
        conn.commit()
    finally:
        conn.close()


def _noted(rows: list, what: str, **details) -> None:
    """Note something about these devices, without ever being in the way."""
    try:
        conn = _conn()
        try:
            for row in rows:
                _note(conn, row, what, **details)
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        log.exception("Could not note what happened with a notification")


def _sorted(rows: list) -> list[dict]:
    """The rows whose sign-in is still good. The rest are forgotten."""
    from core import people, sessions
    keep, gone = [], []
    for row in rows:
        person = row["person"]
        signed_in = (person == people.OWNER_ID) if not row["session"] else sessions.signed_in(row["session"], person)
        (keep if signed_in else gone).append(row)
    _forget(gone, SIGNED_OUT)
    return keep


def _devices(person_id: str) -> list[dict]:
    """This person's devices that are still signed in."""
    conn = _conn()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT endpoint, person, session, p256dh, auth, device FROM push_devices WHERE person = ?", (person_id,))]
    finally:
        conn.close()
    return _sorted(rows)


def forget_signed_out() -> None:
    """Forget every device whose sign-in has ended. Called when someone
    signs out, so nothing about their device is kept waiting for the next
    notification to find it gone."""
    try:
        conn = _conn()
        try:
            rows = [dict(r) for r in conn.execute("SELECT endpoint, person, session, device FROM push_devices")]
        finally:
            conn.close()
        _sorted(rows)
    except Exception:
        log.exception("Could not forget the notifications of a device that signed out")


# ── Sending ──────────────────────────────────────────────────────────

class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A notification service has no business sending FreeHand elsewhere."""

    def redirect_request(self, *args, **kwargs):
        return None


def _post(endpoint: str, body: bytes, headers: dict) -> int:
    """Hand one sealed message to a notification service. Returns its
    answer's status. With Python's own tools: the first version used a
    library (httpx) that FreeHand in Docker doesn't have, so there every
    notification failed (Dec 2026)."""
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirects).open(request, timeout=TIMEOUT_SECONDS) as answer:
            return answer.status
    except urllib.error.HTTPError as e:     # an answer all the same: 404, 410, 429...
        return e.code


def _ready(person_id: str, title: str, body: str, url: str, tag: str, kind: str = "") -> tuple:
    """Who to tell and what to say: (devices, message). No devices, if
    this person isn't to be told about this (_may_tell), or if anything
    goes wrong: a notification is a courtesy, and what it's about is
    waiting in FreeHand either way."""
    try:
        if not _may_tell(person_id, kind):
            return [], b""
        message = json.dumps({"title": str(title)[:120], "body": str(body or "")[:300],
                              "url": str(url or "/")[:300], "tag": str(tag or "")[:60]},
                             ensure_ascii=False).encode("utf-8")
        return _devices(person_id), message
    except Exception:
        log.exception("Could not get a notification ready")
        return [], b""


def _deliver(devices: list, message: bytes, urgent: bool) -> dict:
    result = {"sent": 0, "gone": 0, "failed": 0}
    gone = []
    for device in devices:
        try:
            if not allowed_endpoint(device["endpoint"]):
                raise ValueError("not a notification service")
            status = _post(device["endpoint"], encrypt(message, device["p256dh"], device["auth"]), {
                "Authorization": _proof(device["endpoint"]),
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(KEEP_SECONDS),
                "Urgency": "high" if urgent else "normal",
            })
        except Exception as e:
            log.warning("A notification wasn't sent: %s", type(e).__name__)
            result["failed"] += 1
            if isinstance(e, OSError):      # no internet, no answer in time, a name that can't be found
                _noted([device], UNREACHED)
            else:
                _noted([device], BROKE, error=type(e).__name__)
            continue
        if 200 <= status < 300:
            result["sent"] += 1
        elif status in (404, 410):      # the service says this device's notifications no longer exist
            gone.append(device)
            result["gone"] += 1
        else:
            log.warning("A notification service answered %s", status)
            result["failed"] += 1
            _noted([device], REFUSED, status=status)
    try:
        _forget(gone, GONE)
    except sqlite3.Error:
        log.exception("Could not forget a device whose notifications ended")
    return result


def send(person_id: str, title: str, body: str = "", url: str = "/", tag: str = "", urgent: bool = False,
         kind: str = "") -> dict:
    """Notify every device this person switched notifications on for.
    `kind` is one of KINDS, so a kind they've switched off isn't sent; ""
    is always sent. Returns how many were sent, were gone (and are now
    forgotten) or failed. Never raises."""
    devices, message = _ready(person_id, title, body, url, tag, kind)
    return _deliver(devices, message, urgent)


def send_soon(person_id: str, title: str, body: str = "", url: str = "/", tag: str = "", urgent: bool = False,
              kind: str = "") -> None:
    """send(), without making whoever asked wait for the notification
    services. Who to tell is looked up now; only the sending waits. With
    nobody to tell, nothing is started."""
    devices, message = _ready(person_id, title, body, url, tag, kind)
    if devices:
        threading.Thread(target=_deliver, args=(devices, message, urgent),
                         name="freehand-notify", daemon=True).start()
