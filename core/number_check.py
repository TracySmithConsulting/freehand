"""Is this phone number still theirs? (Dec 2026)

WhatsApp messages are matched to people by phone number, and phone
companies give old numbers to new people. A number can also be typed
wrongly. Either way a stranger would be answered as someone FreeHand
knows, with their chats, memories and jobs.

So before FreeHand answers a number, it checks it once: the first time it
writes, and again when it has been quiet for QUIET_DAYS (phone companies
wait about three months before giving a number to someone else). There are
two ways, and either is enough:

  * **a code.** If the person can be reached another way (their Telegram,
    or email), FreeHand sends a code there and they type it in WhatsApp;
  * **the owner says so** on FreeHand's page, or says it isn't them, and
    then the number is taken off.

Nothing the number wrote before that is read by the AI or kept. A number
that's already in use when this arrives isn't asked: its chats show that it
has been answered before. Telegram and Slack need none of this: their ids
are never given to someone else.
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from core import people

log = logging.getLogger(__name__)

QUIET_DAYS = 60
CODE_DIGITS = 6
CODE_MINUTES = 10
CODE_TRIES = 5      # for one code
WRONG_A_DAY = 10    # then only the owner can let the number in, until tomorrow
CODES_A_DAY = 3
REPLIES_A_DAY = 8   # someone who writes on and on isn't answered on and on

_lock = threading.Lock()
_asked: dict[tuple, dict] = {}  # (person, number): the code, and what was sent today

WHY = "FreeHand checks a phone number before it answers it for the first time, or after a long break."
AGAIN = "Thank you, that's checked. Please send your message again."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _conn() -> sqlite3.Connection:
    from core import database
    conn = sqlite3.connect(str(database.DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS checked_numbers (person TEXT NOT NULL, number TEXT NOT NULL,"
                 " last_used TEXT NOT NULL, PRIMARY KEY (person, number))")
    conn.execute("CREATE TABLE IF NOT EXISTS numbers_to_check (person TEXT NOT NULL, number TEXT NOT NULL,"
                 " jid TEXT NOT NULL, quiet INTEGER NOT NULL DEFAULT 0, since TEXT NOT NULL,"
                 " PRIMARY KEY (person, number))")
    return conn


def _last_used(conn: sqlite3.Connection, person: str, number: str) -> Optional[datetime]:
    row = conn.execute("SELECT last_used FROM checked_numbers WHERE person = ? AND number = ?",
                       (person, number)).fetchone()
    when = row["last_used"] if row else ""
    if not when:
        # From before this check: the number's last chat with this person.
        try:
            for chat, last in conn.execute(
                    "SELECT conversation, MAX(created_at) FROM conversation_turns WHERE person = ? "
                    "AND conversation LIKE 'whatsapp:%' GROUP BY conversation", (person,)):
                jid = chat[len("whatsapp:"):].split("|team:")[0]
                if people.identity("whatsapp", jid) == number:
                    when = max(when, last or "")
        except sqlite3.OperationalError:  # no chats yet
            pass
    try:
        return datetime.fromisoformat(when) if when else None
    except ValueError:
        return None


def _write_checked(conn: sqlite3.Connection, person: str, number: str) -> None:
    conn.execute("INSERT OR REPLACE INTO checked_numbers (person, number, last_used) VALUES (?, ?, ?)",
                 (person, number, _now().isoformat()))
    conn.execute("DELETE FROM numbers_to_check WHERE person = ? AND number = ?", (person, number))
    conn.commit()


def checked(person: str, value: str) -> None:
    """This number is this person's: they, or the owner, have shown it."""
    number = people.identity("whatsapp", value)
    conn = _conn()
    try:
        _write_checked(conn, person, number)
    finally:
        conn.close()
    with _lock:
        _asked.pop((person, number), None)


def known(person: str, value: str) -> bool:
    """May this number be answered as this person? If not, it's put down
    for the owner to look at."""
    number = people.identity("whatsapp", value)
    conn = _conn()
    try:
        last = _last_used(conn, person, number)
        if last and _now() - last <= timedelta(days=QUIET_DAYS):
            if _now() - last > timedelta(days=1) or not conn.execute(
                    "SELECT 1 FROM checked_numbers WHERE person = ? AND number = ?", (person, number)).fetchone():
                _write_checked(conn, person, number)
            return True
        new = conn.execute("INSERT OR IGNORE INTO numbers_to_check (person, number, jid, quiet, since) "
                           "VALUES (?, ?, ?, ?, ?)",
                           (person, number, str(value), 1 if last else 0, _now().isoformat())).rowcount
        conn.commit()
    finally:
        conn.close()
    if new:
        log.warning("A WhatsApp number of %s's has to be checked before FreeHand answers it", person)
        from core import web_push
        web_push.send_soon(people.OWNER_ID, "A phone number to check", "Open FreeHand to see whose it is.",
                           url="/#command", tag="number-check", kind="notices")
    return False


# ── What the number is told, and its code ────────────────────────────

def _ways(person: str, number: str) -> list[tuple[str, str]]:
    """Where a code can go: the person's own Telegram, then their email.
    Never to a WhatsApp number, which is what's in doubt."""
    from core import sessions
    chat, email = sessions.code_destination(person), sessions.code_email(person)
    return ([chat] if chat and chat[0] == "telegram" else []) + ([("email", email)] if email else [])


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _typed_code(text: str) -> str:
    """The digits, if the message is nothing but a code."""
    text = (text or "").strip()
    digits = re.sub(r"\D", "", text)
    return digits if len(digits) == CODE_DIGITS and re.fullmatch(r"[\d\s-]+", text) else ""


async def _send_code(person: str, number: str, code: str) -> str:
    """Send it. Returns where it went, in words, or ""."""
    import asyncio
    from core import mail_out, notices
    halves = f"{code[:3]} {code[3:]}"
    what = (f"Someone wrote to FreeHand from your WhatsApp number that ends in {number[-4:]}. If it was you, type this "
            f"code there: {halves}. It works for {CODE_MINUTES} minutes.\n\nIf it wasn't you, don't give the code to "
            "anyone, and tell whoever looks after this FreeHand.")
    for channel, to in _ways(person, number):
        try:
            if channel == "email":
                sent = await asyncio.to_thread(mail_out.send, to, "Is this your phone? Your FreeHand code", what + "\n")
            else:
                sent = await notices._send(channel, to, what)
        except Exception:
            sent = False
        if sent:
            return {"telegram": "Telegram"}.get(channel, "email address")
    return ""


def _try_code(state: dict, code: str) -> Optional[bool]:
    """True: the right one. False: wrong. None: there's no code to try."""
    if not state["hash"] or time.time() > state["expires"] or state["wrong"] >= WRONG_A_DAY:
        state["hash"] = ""
        return None
    if secrets.compare_digest(_hash(code), state["hash"]):
        state["hash"] = ""
        return True
    state["tries"] += 1
    state["wrong"] += 1
    if state["tries"] >= CODE_TRIES or state["wrong"] >= WRONG_A_DAY:
        state["hash"] = ""
    return False


async def answer(person: str, jid: str, text: str) -> None:
    """Answer a number that isn't checked yet. ``text`` is only looked at
    for a code. Says nobody's name: a stranger may be reading it."""
    from core import gateway
    number = people.identity("whatsapp", jid)
    typed, code, right = _typed_code(text), "", None
    today = _now().strftime("%Y-%m-%d")
    with _lock:
        state = _asked.get((person, number))
        if not state or state["day"] != today:
            state = _asked[(person, number)] = {"hash": "", "expires": 0.0, "tries": 0, "day": today,
                                                "wrong": 0, "codes": 0, "replies": 0}
        if typed:
            right = _try_code(state, typed)
        waiting = bool(state["hash"]) and time.time() <= state["expires"]
        if not right:
            state["replies"] += 1
            if state["replies"] > REPLIES_A_DAY:
                return
            if not waiting and state["codes"] < CODES_A_DAY and state["wrong"] < WRONG_A_DAY:
                code = f"{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}"
                state.update(hash=_hash(code), expires=time.time() + CODE_MINUTES * 60, tries=0, codes=state["codes"] + 1)
    if right:
        checked(person, jid)
        await gateway._whatsapp_send_message(jid, AGAIN)
        return
    wrong = "That's not the code. " if right is False else ""
    if waiting:
        await gateway._whatsapp_send_message(jid, wrong + ("Check it and try again." if wrong else (
            "I'm still waiting for the code I sent you. Type only the code here.")))
        return
    went = await _send_code(person, number, code) if code else ""
    if went:
        await gateway._whatsapp_send_message(jid, (
            f"{wrong}{WHY} I've sent a code to your {went}. Type only the code here. It works for {CODE_MINUTES} minutes."))
        return
    with _lock:
        state["hash"] = ""
    if person == people.OWNER_ID:
        ask = "If this is your FreeHand, open its page and say that this number is yours. Then send your message again."
    else:
        ask = "Please ask whoever looks after this FreeHand to open its page and say that it's you. Then send your message again."
        await _tell_the_owner(state)
    await gateway._whatsapp_send_message(jid, f"{wrong}{WHY} {ask}")


async def _tell_the_owner(state: dict) -> None:
    """On the owner's Telegram too, once a day: they may not be at the page."""
    from core import notices, sessions
    if state.get("told"):
        return
    state["told"] = True
    where = sessions.code_destination(people.OWNER_ID)
    if where and where[0] == "telegram":
        try:
            await notices._send(*where, "A phone number has to be checked before FreeHand answers it. "
                                        "Open FreeHand's page to see whose it is.")
        except Exception:
            log.exception("Couldn't tell the owner about a number to check")


# ── The owner's side ─────────────────────────────────────────────────

def waiting() -> list[dict]:
    """Numbers the owner can say yes or no to, oldest first."""
    s = people._settings()
    conn = _conn()
    try:
        rows = conn.execute("SELECT person, number, quiet, since FROM numbers_to_check ORDER BY since").fetchall()
        out = []
        for r in rows:
            who = people.get(r["person"], s)
            if who is None or people.link_owner("whatsapp", r["number"], s) != r["person"]:
                # No longer theirs, so there's nothing left to ask.
                conn.execute("DELETE FROM numbers_to_check WHERE person = ? AND number = ?", (r["person"], r["number"]))
                continue
            shown = "+" + r["number"] if r["number"].isdigit() else "a hidden number"
            out.append({"person": r["person"], "name": who["name"], "you": r["person"] == people.OWNER_ID,
                        "number": r["number"], "shown": shown, "quiet": bool(r["quiet"]), "since": r["since"]})
        conn.commit()
        return out
    finally:
        conn.close()


async def decide(person: str, number: str, theirs: bool) -> bool:
    """The owner's answer. False if that number isn't waiting any more."""
    from core import agent_config, gateway
    if not any(w["person"] == person and w["number"] == number for w in waiting()):
        return False
    conn = _conn()
    try:
        jid = conn.execute("SELECT jid FROM numbers_to_check WHERE person = ? AND number = ?",
                           (person, number)).fetchone()["jid"]
        if not theirs:
            for table in ("checked_numbers", "numbers_to_check"):
                conn.execute(f"DELETE FROM {table} WHERE person = ? AND number = ?", (person, number))
            conn.commit()
    finally:
        conn.close()
    if theirs:
        checked(person, number)
        try:
            await gateway._whatsapp_send_message(jid, AGAIN)
        except Exception:
            log.exception("Couldn't tell a number that it's checked")
        return True
    s = agent_config._load_settings()

    def others(values) -> list:
        return [v for v in values or [] if people.identity("whatsapp", v) != number]
    if person == people.OWNER_ID:
        s["whatsapp_allow_from"] = others(s.get("whatsapp_allow_from"))
    else:
        for p in s.get("people") or []:
            if isinstance(p, dict) and str(p.get("id", "")).strip().lower() == person:
                p["whatsapp"] = others(p.get("whatsapp"))
    agent_config._save_settings(s)
    with _lock:
        _asked.pop((person, number), None)
    return True


def added(person: str, values) -> None:
    """The owner gave this person these numbers. One that wrote to FreeHand
    today, and was picked from that list, needs no second question."""
    from core import newcomers
    for value in values or []:
        if newcomers.wrote("whatsapp", people.identity("whatsapp", value)):
            checked(person, value)


def forget_person(person: str) -> None:
    conn = _conn()
    try:
        for table in ("checked_numbers", "numbers_to_check"):
            conn.execute(f"DELETE FROM {table} WHERE person = ?", (person,))
        conn.commit()
    finally:
        conn.close()
