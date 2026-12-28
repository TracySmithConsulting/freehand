"""Signing in to the console as a person (docs/design/people.md, step 1).

The owner's console on their own computer signs itself in with FreeHand's
API key, as before, and that key is always the owner. Anyone else (and the
owner on a hosted FreeHand) signs in as themselves:

- **A code to their chat.** They type their name, FreeHand sends an
  8-digit code to their linked Telegram or WhatsApp, and they type it in.
  Nothing to remember (the granny test), and it reuses the chat links in
  settings.
- **A code by email,** when they have no chat app (or the chat app can't
  be reached) and this FreeHand has a mailbox to send from
  (core/mail_out.py). It's the way back in for a hosted FreeHand's owner
  whose browser has forgotten them. They may type their email address
  instead of their name, and then the code goes by email first.
- **A one-time link** the owner makes, for someone with neither.

Either way the browser gets a session: a long random token, kept only as
a hash here, that says who's signed in on that device. A session lasts
30 days from its last use. It stops at once when the person is no longer
on this FreeHand, so removing someone from settings signs them out.

Codes and links are kept only as hashes too, and each works once. A code
lasts 10 minutes and allows 5 tries; a new code can be asked for once a
minute and ten times a day, and after 20 wrong codes in a day no more are
sent to that person until tomorrow (a link still works). A link lasts 24
hours; one made to add a phone or another device (core/other_devices.py)
lasts 15 minutes.

**The sign-in screen can be reached by strangers** (a hosted FreeHand, or
a shared Wi-Fi), so it tells them nothing. Nobody is listed, and asking
for a code or typing one is answered the same way whoever's name was
typed, whether or not there's such a person (ASKED and NOT_THE_CODE). A
family's names, children's among them, stay inside FreeHand.

Each session remembers what kind of device it's on ("iPhone, Safari"), so
people can see where they're signed in and sign one device out.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from core import people

SESSION_DAYS = 30
CODE_MINUTES = 10
CODE_TRIES = 5
CODE_EVERY_SECONDS = 60
# Eight digits, not six: with 20 wrong codes allowed a day, six gave someone
# who kept at it for a year about a 1 in 140 chance of getting in.
CODE_DIGITS = 8
# Codes sent to one person in a day. Anyone who can reach the sign-in
# screen and knows a name can ask, and each one is a message to that
# person's chat: once a minute all day would be 1,440 of them.
CODES_A_DAY = 10
# Wrong codes for one person in a day before no more codes are sent. Five
# tries a code, a code a minute, would otherwise be thousands of guesses a
# day for anyone who can reach the sign-in screen.
WRONG_CODES_A_DAY = 20
LINK_HOURS = 24

# What the sign-in screen is told, whoever's name was typed.
ASKED = ("If FreeHand knows you by that name, a code is on its way to your Telegram or WhatsApp. "
         "It can take a minute. If none comes, check how your name is spelled, or ask the owner for a sign-in link.")
# The same, on a FreeHand that can also send codes by email. Which of the
# two is said depends only on how this FreeHand is set up, never on the
# name typed. Its reader may be the owner themselves (a hosted FreeHand),
# so it doesn't say "ask the owner".
ASKED_WITH_EMAIL = ("If FreeHand knows you by that name or email address, a code is on its way to your Telegram, "
                    "WhatsApp or email. It can take a minute. If none comes, check the spelling and your email's "
                    "junk folder, or ask whoever looks after this FreeHand for a sign-in link.")
NOT_THE_CODE = "That's not the code, or it has run out. Check it and try again, or ask for a new code."


def asked() -> str:
    """What the sign-in screen is told when a code is asked for."""
    from core import mail_out
    return ASKED_WITH_EMAIL if mail_out.configured() else ASKED

_lock = threading.Lock()
# Codes waiting to be typed in: person -> {"hash", "expires", "tries", "sent"}.
# In memory on purpose: a restart just means asking for a new code.
_codes: dict[str, dict] = {}
# Wrong codes today: person -> (day, how many). In memory like the codes.
_wrong: dict[str, tuple] = {}
# Codes sent today: person -> (day, how many). In memory like the codes.
_sent: dict[str, tuple] = {}
# Databases whose sessions table already has its newer columns.
_checked_tables: set = set()


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _conn() -> sqlite3.Connection:
    from core import database
    conn = sqlite3.connect(str(database.DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS person_sessions ("
        " token_hash TEXT PRIMARY KEY,"
        " person TEXT NOT NULL,"
        " created_at TEXT NOT NULL,"
        " expires_at TEXT NOT NULL,"
        " device TEXT NOT NULL DEFAULT '')"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sign_in_links ("
        " token_hash TEXT PRIMARY KEY,"
        " person TEXT NOT NULL,"
        " expires_at TEXT NOT NULL)"
    )
    if str(database.DB_PATH) not in _checked_tables:
        # A table from before sessions remembered their device.
        database.add_columns(conn, "person_sessions", {"device": "TEXT NOT NULL DEFAULT ''"})
        _checked_tables.add(str(database.DB_PATH))
    return conn


# ── Sessions ─────────────────────────────────────────────────────────

def device_name(user_agent: str) -> str:
    """What kind of device a browser says it is, in plain words, for the
    list of devices: "iPhone, Safari", "Android phone, Chrome". A guess
    from what the browser sends, to tell devices apart, never to trust."""
    ua = str(user_agent or "")
    low = ua.lower()
    if not low:
        return ""
    if "iphone" in low:
        device = "iPhone"
    elif "ipad" in low:
        device = "iPad"
    elif "android" in low:
        device = "Android phone" if "mobile" in low else "Android tablet"
    elif "cros" in low:
        device = "Chromebook"
    elif "windows" in low:
        device = "Windows computer"
    elif "macintosh" in low or "mac os" in low:
        device = "Mac"
    elif "linux" in low or "x11" in low:
        device = "Linux computer"
    else:
        device = "Device"
    if "edg" in low:
        browser = "Edge"
    elif "firefox" in low or "fxios" in low:
        browser = "Firefox"
    elif "samsungbrowser" in low:
        browser = "Samsung Internet"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "chrome" in low or "crios" in low:
        browser = "Chrome"
    elif "safari" in low:
        browser = "Safari"
    else:
        browser = ""
    return f"{device}, {browser}" if browser else device


def start(person_id: str, device: str = "") -> str:
    """A new session for this person. Returns the token for the browser.
    `device` is the kind of device it's on (see device_name)."""
    token = secrets.token_urlsafe(32)
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO person_sessions (token_hash, person, created_at, expires_at, device) VALUES (?, ?, ?, ?, ?)",
            (_hash(token), person_id, _iso(_now()), _iso(_now() + timedelta(days=SESSION_DAYS)),
             str(device or "")[:80]),
        )
        conn.commit()
    finally:
        conn.close()
    return token


def devices(person_id: str, current_token: str = "") -> list[dict]:
    """Where this person is signed in, newest first. `id` names a session
    without being its key: the start of the key's hash."""
    here = _hash(current_token) if current_token else ""
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT token_hash, created_at, expires_at, device FROM person_sessions "
            "WHERE person = ? AND expires_at > ? ORDER BY created_at DESC",
            (person_id, _iso(_now()))).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        last_used = datetime.strptime(row["expires_at"], "%Y-%m-%dT%H:%M:%SZ") - timedelta(days=SESSION_DAYS)
        out.append({"id": row["token_hash"][:16], "device": row["device"] or "A device",
                    "signed_in": row["created_at"], "last_used": _iso(last_used),
                    "this_one": bool(here) and row["token_hash"] == here})
    return out


def end_device(person_id: str, device_id: str) -> bool:
    """Sign this person out on one device, named as in devices()."""
    device_id = str(device_id or "")
    if len(device_id) != 16 or not all(ch in "0123456789abcdef" for ch in device_id):
        return False
    conn = _conn()
    try:
        cur = conn.execute("DELETE FROM person_sessions WHERE person = ? AND substr(token_hash, 1, 16) = ?",
                           (person_id, device_id))
        conn.commit()
    finally:
        conn.close()
    _signed_out()
    return cur.rowcount > 0


def _signed_out() -> None:
    """A device's notifications end with its sign-in (core/web_push.py)."""
    from core import web_push
    web_push.forget_signed_out()


def person_for(token: str) -> Optional[str]:
    """Who this session is signed in as, or None (unknown, ended, expired,
    or the person is no longer on this FreeHand). Each use extends it."""
    token = (token or "").strip()
    if not token or len(token) > 200:
        return None
    conn = _conn()
    try:
        row = conn.execute("SELECT person, expires_at FROM person_sessions WHERE token_hash = ?",
                           (_hash(token),)).fetchone()
        if row is None:
            return None
        if row["expires_at"] <= _iso(_now()) or people.get(row["person"]) is None:
            conn.execute("DELETE FROM person_sessions WHERE token_hash = ?", (_hash(token),))
            conn.commit()
            return None
        conn.execute("UPDATE person_sessions SET expires_at = ? WHERE token_hash = ?",
                     (_iso(_now() + timedelta(days=SESSION_DAYS)), _hash(token)))
        conn.commit()
        return row["person"]
    finally:
        conn.close()


def name_of(token: str) -> str:
    """What a session is kept as here (its hash), for things that end with
    it, such as a device's notifications (core/web_push.py)."""
    return _hash((token or "").strip())


def signed_in(session_name: str, person_id: str) -> bool:
    """Is this session (named as in name_of) still this person's sign-in?
    Unlike person_for, looking doesn't extend it."""
    conn = _conn()
    try:
        row = conn.execute("SELECT 1 FROM person_sessions WHERE token_hash = ? AND person = ? AND expires_at > ?",
                           (str(session_name or ""), person_id, _iso(_now()))).fetchone()
    finally:
        conn.close()
    return row is not None and people.get(person_id) is not None


def end(token: str) -> None:
    """Sign out this one device."""
    conn = _conn()
    try:
        conn.execute("DELETE FROM person_sessions WHERE token_hash = ?", (_hash(token or ""),))
        conn.commit()
    finally:
        conn.close()
    _signed_out()


def end_all(person_id: str) -> int:
    """Sign this person out on every device. Returns how many."""
    with _lock:
        _codes.pop(person_id, None)
    conn = _conn()
    try:
        cur = conn.execute("DELETE FROM person_sessions WHERE person = ?", (person_id,))
        conn.execute("DELETE FROM sign_in_links WHERE person = ?", (person_id,))
        conn.commit()
    finally:
        conn.close()
    _signed_out()
    return cur.rowcount


# ── Where a code can be sent ─────────────────────────────────────────

def code_destination(person_id: str) -> Optional[tuple[str, str]]:
    """(channel, address) to send this person's code to, or None.

    Their own Telegram chat first, then WhatsApp. The owner's are the old
    allow-from lists. Never a group: a code sent there is everyone's."""
    from core import agent_config
    s = agent_config._load_settings()
    person = people.get(person_id, s)
    if person is None:
        return None
    if person_id == people.OWNER_ID:
        telegram = list(s.get("telegram_allow_from") or s.get("telegram_chat_whitelist") or [])
        whatsapp = list(s.get("whatsapp_allow_from") or [])
    else:
        telegram, whatsapp = person.get("telegram", []), person.get("whatsapp", [])
    for chat in telegram:
        chat = str(chat).strip()
        if chat.isdigit():  # a private chat; group ids start with "-"
            return "telegram", chat
    for number in whatsapp:
        digits = people.identity("whatsapp", number)
        if digits.isdigit():
            return "whatsapp", f"{digits}@s.whatsapp.net"
    return None


CHANNEL_NAMES = {"telegram": "Telegram", "whatsapp": "WhatsApp", "email": "email"}


def code_email(person_id: str) -> Optional[str]:
    """The email address this person's code can go to, or None: they have
    one, and this FreeHand has a mailbox to send from (core/mail_out.py)."""
    from core import mail_out
    person = people.get(person_id)
    if person is None or not person.get("email") or not mail_out.configured():
        return None
    return person["email"]


def code_ways(person_id: str, email_first: bool = False) -> list[tuple[str, str]]:
    """Every (channel, address) a code can go to, in the order they're
    tried: the person's own chat first, then their email. A chat is where
    they already talk to FreeHand; email is for when there's no chat, or
    it can't be reached just now.

    Someone who typed their email address at the sign-in screen is asking
    for it by email, so that's tried first: it's the way back in for
    someone whose phone, with the chat app on it, is lost."""
    chat, address = code_destination(person_id), code_email(person_id)
    ways = ([chat] if chat else []) + ([("email", address)] if address else [])
    return ways[::-1] if email_first else ways


def named(typed: str) -> list[str]:
    """Whoever goes by the name typed at the sign-in screen: capitals and
    extra spaces don't matter. Usually one person or nobody; two people
    with the same name are both returned, and the code tells them apart.
    An email address FreeHand has for someone works as their name too."""
    wanted = " ".join(str(typed or "").split()).casefold()
    if not wanted or len(wanted) > 254:
        return []
    return [p["id"] for p in people.list_people()
            if " ".join(p["name"].split()).casefold() == wanted or p["id"] == wanted
            or ("@" in wanted and p.get("email", "").casefold() == wanted)]


# ── Codes ────────────────────────────────────────────────────────────

def _wrong_key(person_id: str) -> str:
    from core import database
    return f"{database.DB_PATH}|{person_id}"  # this FreeHand's person


def _today(counts: dict, person_id: str) -> int:
    day, count = counts.get(_wrong_key(person_id), ("", 0))
    return count if day == _now().strftime("%Y-%m-%d") else 0


def _count(counts: dict, person_id: str) -> None:
    counts[_wrong_key(person_id)] = (_now().strftime("%Y-%m-%d"), _today(counts, person_id) + 1)


def _wrong_today(person_id: str) -> int:
    return _today(_wrong, person_id)


def _count_wrong(person_id: str) -> None:
    _count(_wrong, person_id)


def _sent_today(person_id: str) -> int:
    return _today(_sent, person_id)


async def send_code(person_id: str, email_first: bool = False) -> dict:
    """Make a code and send it to the person's chat or email. What's
    returned is for FreeHand itself: the sign-in screen is told the same
    whatever happened here (ask_for_code)."""
    ways = code_ways(person_id, email_first)
    if not ways:
        return {"error": "There's no Telegram, WhatsApp or email address for you here. "
                         "Ask the owner for a sign-in link."}
    with _lock:
        if _wrong_today(person_id) >= WRONG_CODES_A_DAY:
            return {"error": "Too many wrong codes were typed for you today, so FreeHand has stopped sending "
                             "codes until tomorrow. Ask the owner for a sign-in link instead."}
        if _sent_today(person_id) >= CODES_A_DAY:
            return {"error": "FreeHand has sent you as many codes as it sends in a day. "
                             "Ask the owner for a sign-in link instead."}
        waiting = _codes.get(person_id)
        if waiting and time.time() - waiting["sent"] < CODE_EVERY_SECONDS:
            return {"error": "A code was just sent. Wait a minute before asking for another."}
        code = f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"
        _codes[person_id] = {"hash": _hash(code), "expires": time.time() + CODE_MINUTES * 60,
                             "tries": 0, "sent": time.time()}
        _count(_sent, person_id)
    # The same code to each place in turn, until one of them takes it.
    for channel, to in ways:
        try:
            sent = await _send_code_to(channel, to, code, person_id)
        except Exception:
            sent = False
        if sent:
            with _lock:
                if person_id in _codes and channel == "whatsapp":
                    _codes[person_id]["number"] = to
            return {"sent_to": CHANNEL_NAMES[channel]}
    with _lock:
        _codes.pop(person_id, None)
    tried = " or ".join(CHANNEL_NAMES[channel] for channel, _ in ways)
    return {"error": f"FreeHand couldn't send the code to your {tried}. Try again later."}


async def _send_code_to(channel: str, to: str, code: str, person_id: str) -> bool:
    # In two halves, which is easier to read and to type.
    halves = f"{code[:4]} {code[4:]}"
    if channel != "email":
        from core import notices
        return bool(await notices._send(channel, to, f"Your FreeHand sign-in code is {halves}. It works for "
                                        f"{CODE_MINUTES} minutes. If you didn't ask for it, ignore this message."))
    import asyncio
    from core import mail_out
    # By name: two people may share one address (a parent's, for a child).
    # An owner who hasn't given a name is "Owner", which isn't one.
    name = (people.get(person_id) or {}).get("name", "")
    hello = f"Hello {name}," if name and name != "Owner" else "Hello,"
    body = (f"{hello}\n\n"
            f"Your FreeHand sign-in code is {halves}.\n\n"
            f"It works once, within {CODE_MINUTES} minutes. Type it where FreeHand asked for it.\n\n"
            "If you didn't ask for a code, ignore this email. Nobody can sign in without it.\n")
    return await asyncio.to_thread(mail_out.send, to, "Your FreeHand sign-in code", body)


def check_code(person_id: str, code: str, device: str = "") -> dict:
    """Swap a right code for a session. Each code works once."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    with _lock:
        waiting = _codes.get(person_id)
        if not waiting or time.time() > waiting["expires"]:
            _codes.pop(person_id, None)
            return {"error": "That code has run out. Ask for a new one."}
        waiting["tries"] += 1
        if not secrets.compare_digest(_hash(code), waiting["hash"]):
            _count_wrong(person_id)
            if waiting["tries"] >= CODE_TRIES:
                _codes.pop(person_id, None)
                return {"error": "That's not the code, and that was the last try. Ask for a new one."}
            return {"error": "That's not the code. Check it and try again."}
        _codes.pop(person_id, None)
    if people.get(person_id) is None:
        return {"error": "You're not on this FreeHand any more."}
    if waiting.get("number"):
        # They read the code on that phone, so the number is theirs.
        from core import number_check
        number_check.checked(person_id, waiting["number"])
    return {"session": start(person_id, device), "person": person_id}


async def ask_for_code(typed: str) -> None:
    """Someone at the sign-in screen typed a name and asked for a code.
    Says nothing back: the screen has already been told ASKED."""
    for person_id in named(typed):
        try:
            await send_code(person_id, email_first="@" in str(typed))
        except Exception:
            pass


def sign_in_with_code(typed: str, code: str, device: str = "") -> dict:
    """Swap a name and its right code for a session. Anything else is
    answered with NOT_THE_CODE, so a stranger learns nothing from it."""
    for person_id in named(typed):
        result = check_code(person_id, code, device)
        if result.get("session"):
            return result
    return {"error": NOT_THE_CODE}


# ── One-time links the owner makes ───────────────────────────────────

def make_link(person_id: str, minutes: Optional[int] = None) -> dict:
    """A one-time sign-in link for this person (the owner gives it to them).
    It lasts a day, or `minutes` when given (a link shown on a screen to
    add a device is used straight away, so it's kept short)."""
    if people.get(person_id) is None:
        return {"error": "There's nobody with that id on this FreeHand."}
    token = secrets.token_urlsafe(32)
    expires = _now() + (timedelta(minutes=minutes) if minutes else timedelta(hours=LINK_HOURS))
    conn = _conn()
    try:
        conn.execute("INSERT INTO sign_in_links (token_hash, person, expires_at) VALUES (?, ?, ?)",
                     (_hash(token), person_id, _iso(expires)))
        conn.commit()
    finally:
        conn.close()
    return {"link": f"/#sign-in={token}", "expires": _iso(expires),
            **({"minutes": minutes} if minutes else {"hours": LINK_HOURS})}


# ── Links made from outside FreeHand ─────────────────────────────────
# Whoever runs a hosted FreeHand makes its owner's first sign-in link, and
# a new one if the owner is ever locked out (scripts/provision_tenant.py).
# They can't ask FreeHand for it: nobody is signed in yet. So the script
# leaves the link's hash in a file in the vault, and FreeHand takes it in
# the next time someone uses a link. Only the hash, as for every link.
#
# Whoever can write in the vault's own folder already holds FreeHand's key
# (settings.json is there), so the file gives nobody anything new. The
# agent's tools don't write it: they write Word, Excel and PowerPoint files
# and notes ending in .md, never a .json (core/tools/office.py,
# core/scheduler.py).
LINKS_FILE = "sign-in-links.json"
OUTSIDE_LINK_DAYS = 31  # the longest a link made outside may last


def _take_in_links() -> None:
    """Move links waiting in the vault's file into the table of links.

    The file is moved aside before it's read. If it can't be moved, it's
    never read at all, so a link can't be taken in a second time after
    it's been used."""
    from pathlib import Path
    import json
    import os
    from core import database
    waiting = Path(database.DB_PATH).parent / LINKS_FILE
    if not waiting.exists():
        return
    taken = waiting.with_name(LINKS_FILE + ".taken")
    with _lock:
        try:
            os.replace(waiting, taken)
        except OSError:
            return
        try:
            entries = json.loads(taken.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries = []
        finally:
            try:
                taken.unlink()
            except OSError:
                pass
    now, latest = _now(), _now() + timedelta(days=OUTSIDE_LINK_DAYS)
    good = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        token_hash, person = str(entry.get("hash") or ""), str(entry.get("person") or "")
        if len(token_hash) != 64 or any(ch not in "0123456789abcdef" for ch in token_hash):
            continue
        try:
            expires = datetime.strptime(str(entry.get("expires") or ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if expires <= now or expires > latest or people.get(person) is None:
            continue
        good.append((token_hash, person, _iso(expires)))
    if not good:
        return
    conn = _conn()
    try:
        conn.executemany("INSERT OR REPLACE INTO sign_in_links (token_hash, person, expires_at) VALUES (?, ?, ?)", good)
        conn.commit()
    finally:
        conn.close()


def use_link(token: str, device: str = "") -> dict:
    """Swap a one-time link for a session. The link then stops working."""
    _take_in_links()
    conn = _conn()
    try:
        row = conn.execute("SELECT person, expires_at FROM sign_in_links WHERE token_hash = ?",
                           (_hash(token or ""),)).fetchone()
        conn.execute("DELETE FROM sign_in_links WHERE token_hash = ?", (_hash(token or ""),))
        conn.commit()
    finally:
        conn.close()
    if row is None or row["expires_at"] <= _iso(_now()):
        return {"error": "That sign-in link has been used or has run out. Ask whoever gave it to you for a new one."}
    if people.get(row["person"]) is None:
        return {"error": "You're not on this FreeHand any more."}
    return {"session": start(row["person"], device), "person": row["person"]}
