"""Short-term conversation memory: the last few exchanges in each chat.

Each message used to start from nothing, so follow-ups such as "and
tomorrow?" had no context. FreeHand now keeps the last ``MAX_TURNS``
exchanges per conversation and sends them with the next message.

A conversation is one chat surface and person: the web console, one
WhatsApp number, one Telegram chat, and so on (``source`` + ``caller_id``),
so two people messaging FreeHand never see each other's exchanges.
History older than ``IDLE_HOURS`` since the last message is dropped: a
new day starts a fresh conversation, and anything worth keeping is in
long-term memory (core/long_memory.py).

"New chat" (Dec 2026) starts fresh sooner: the person says it, types it
or presses the New chat button. Nothing is deleted; FreeHand just stops
sending what came before (``start_fresh``). Tracy's blog post job came two
hours after a workbench chat, and every step carried that chat along.

Stored in agent.db (table ``conversation_turns``), created on first use.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

MAX_TURNS = 6
IDLE_HOURS = 3
KEEP_CHARS = 20_000  # of each message, in the table
MAX_CHARS = 4000  # of each message that always goes along with the next one
# What short messages don't use of that goes to long ones, the newest first:
# a pasted email stays whole, and what's sent never grows beyond
# MAX_CHARS for each message. (2 January 2027: an employer's email was cut at
# 4,000, FreeHand wasn't told, and it guessed what the rest had asked.)
CUT = ("\n[... cut here. FreeHand no longer has the rest of this message. If you need it, say so and ask for it "
       "again; never guess what it said.]")
MAX_NOTE = 2500   # a reply's work notes: what FreeHand read and saved (core/work_notes.py)


def _conn() -> sqlite3.Connection:
    from core import database
    conn = sqlite3.connect(str(database.DB_PATH), timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS conversation_turns ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " conversation TEXT NOT NULL,"
        " user_text TEXT NOT NULL,"
        " reply_text TEXT NOT NULL,"
        " created_at TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_conv_turns ON conversation_turns(conversation, id)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS conversation_fresh ("
        " conversation TEXT NOT NULL, person TEXT NOT NULL, since TEXT NOT NULL,"
        " PRIMARY KEY (conversation, person))"
    )
    from core import people
    people.ensure_person_column(conn, "conversation_turns")
    database.add_columns(conn, "conversation_turns", {"work_note": "TEXT NOT NULL DEFAULT ''",
                                                       "approvals": "TEXT NOT NULL DEFAULT ''"})
    return conn


def conversation_key(source: str = "", caller_id: str = "") -> str:
    return f"{source or 'web'}:{caller_id or ''}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _cut(text: str, room: int) -> str:
    """The text, or as much as there's room for, saying that it was cut."""
    return text if len(text) <= room else text[:max(0, room - len(CUT))] + CUT


def _fit(rows: list) -> list:
    """The exchanges, newest first, with long messages cut to what fits."""
    spare = sum(max(0, MAX_CHARS - len(text)) for row in rows for text in row[:2])
    out = []
    for row in rows:
        texts = []
        for text in row[:2]:
            extra = min(max(0, len(text) - MAX_CHARS), spare)
            spare -= extra
            texts.append(_cut(text, MAX_CHARS + extra))
        out.append((*texts, *row[2:]))
    return out


def history(key: str, exchanges: int = MAX_TURNS) -> list[dict]:
    """Recent exchanges as chat messages, oldest first. [] after a long gap.

    Only the current person's: a chat (the console, say) can be shared by
    several people, and each one's turns are their own."""
    from core import people
    try:
        conn = _conn()
        try:
            # A team member's chat is "<chat>|team:<id>": a new chat starts
            # both afresh.
            since = conn.execute(
                "SELECT MAX(since) FROM conversation_fresh WHERE person = ? AND conversation IN (?, ?)",
                (people.current(), key, key.split("|team:")[0]),
            ).fetchone()[0] or ""
            rows = conn.execute(
                "SELECT user_text, reply_text, created_at, work_note, approvals FROM conversation_turns "
                "WHERE conversation = ? AND person = ? AND created_at > ? ORDER BY id DESC LIMIT ?",
                (key, people.current(), since, min(exchanges, MAX_TURNS)),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    if not rows:
        return []
    try:
        last = datetime.fromisoformat(rows[0][2])
    except ValueError:
        return []
    if _now() - last > timedelta(hours=IDLE_HOURS):
        return []
    messages: list[dict] = []
    from core import security, work_notes
    for user_text, reply_text, _, note, asked in reversed(_fit(rows)):
        if asked:
            # What the reply asked for may have been answered since.
            answers = security.what_became_of([int(n) for n in asked.split(",") if n.isdigit()])
            note = "\n".join(part for part in (note, *answers) if part)
        messages.append({"role": "user", "content": user_text})
        messages.append({"role": "assistant", "content": reply_text + work_notes.as_history(note)})
    return messages


def add_turn(key: str, user_text: str, reply_text: str, person: str = "owner", work_note: str = "",
             approvals=()) -> None:
    """``approvals``: the ids of what this reply asked the person's yes for."""
    if not (user_text or "").strip() or not (reply_text or "").strip():
        return
    try:
        conn = _conn()
        try:
            conn.execute(
                "INSERT INTO conversation_turns (conversation, user_text, reply_text, created_at, person, work_note, "
                "approvals) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, _cut(user_text, KEEP_CHARS), _cut(reply_text, KEEP_CHARS), _now().isoformat(), person or "owner",
                 (work_note or "")[:MAX_NOTE], ",".join(str(int(n)) for n in list(approvals)[-20:])),
            )
            # Keep the table small: only the newest turns per conversation matter.
            conn.execute(
                "DELETE FROM conversation_turns WHERE conversation = ? AND id NOT IN ("
                " SELECT id FROM conversation_turns WHERE conversation = ? ORDER BY id DESC LIMIT ?)",
                (key, key, MAX_TURNS),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


# What starts a new chat: the whole message, give or take "please" and a
# full stop. Inside a longer message they mean something else.
NEW_CHAT = frozenset({"new chat", "start a new chat", "new conversation", "start a new conversation",
                      "start over", "start again", "start fresh", "fresh start", "clear the chat",
                      "new topic", "change of topic"})
FRESH_WORDS = ("Starting a new chat. I won't bring up what we were just talking about, but I still remember "
               "what matters about you, and nothing was deleted.")


def is_new_chat(text: str) -> bool:
    words = "".join(ch if ch.isalnum() or ch == " " else " " for ch in (text or "").lower()).split()
    words = [w for w in words if w not in ("please", "ok", "okay", "lets", "let", "s")]
    return " ".join(words) in NEW_CHAT


def start_fresh(key: str, person: str = "") -> None:
    """From now on, history() leaves out what came before in this chat.
    Nothing is deleted."""
    from core import people
    try:
        conn = _conn()
        try:
            conn.execute(
                "INSERT INTO conversation_fresh (conversation, person, since) VALUES (?, ?, ?) "
                "ON CONFLICT(conversation, person) DO UPDATE SET since = excluded.since",
                (key, person or people.current(), _now().isoformat()))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def clear(key: str) -> None:
    """Start a fresh conversation (for a future "New conversation" button).
    Only the current person's turns go."""
    from core import people
    try:
        conn = _conn()
        try:
            conn.execute("DELETE FROM conversation_turns WHERE conversation = ? AND person = ?",
                         (key, people.current()))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass
