"""New chat (Dec 2026): start afresh without deleting anything.

Tracy's blog post job came two hours after a workbench chat, and every step
carried that chat along. Saying, typing or pressing "New chat" now stops
FreeHand sending what came before, with no AI used to do it.
"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from core import agent, conversation, database, people


@pytest.mark.parametrize("words", ["New chat", "new chat.", "Please start a new chat!", "Start over",
                                   "let's start fresh", "NEW TOPIC"])
def test_the_words_that_start_a_new_chat(words):
    assert conversation.is_new_chat(words)


@pytest.mark.parametrize("words", ["Write a new chat app", "Start over the bingo card", "What's new in the chat?", ""])
def test_inside_a_longer_message_they_mean_something_else(words):
    assert not conversation.is_new_chat(words)


def test_a_new_chat_leaves_out_what_came_before_but_deletes_nothing():
    key = conversation.conversation_key("web", "")
    conversation.add_turn(key, "Make me a bingo card app", "Done: here it is.")
    conversation.start_fresh(key)
    assert conversation.history(key) == []
    conversation.add_turn(key, "Publish my blog post", "Waiting for your approval.")
    assert [m["content"] for m in conversation.history(key)] == ["Publish my blog post", "Waiting for your approval."]
    conn = sqlite3.connect(str(database.DB_PATH))
    try:
        assert conn.execute("SELECT COUNT(*) FROM conversation_turns WHERE conversation = ?", (key,)).fetchone()[0] == 2
    finally:
        conn.close()


def test_only_that_chat_and_that_person_start_afresh():
    web, phone = conversation.conversation_key("web", ""), conversation.conversation_key("whatsapp", "+27000000001")
    conversation.add_turn(web, "a", "b")
    conversation.add_turn(phone, "c", "d")
    token = people.set_current("thandi")
    try:
        conversation.add_turn(web, "e", "f", person="thandi")
    finally:
        people.reset(token)
    conversation.start_fresh(web)  # the owner's
    assert conversation.history(web) == [] and len(conversation.history(phone)) == 2
    token = people.set_current("thandi")
    try:
        assert len(conversation.history(web)) == 2
    finally:
        people.reset(token)


def test_a_team_members_chat_starts_afresh_too():
    key = conversation.conversation_key("web", "")
    conversation.add_turn(key + "|team:dev", "Fix the page", "Fixed.")
    conversation.start_fresh(key)
    assert conversation.history(key + "|team:dev") == []


def test_saying_it_uses_no_ai(monkeypatch):
    async def no_ai(*a, **k):
        raise AssertionError("the AI was called")
    monkeypatch.setattr(agent, "call_llm", no_ai)
    key = conversation.conversation_key("whatsapp", "+27000000009")
    conversation.add_turn(key, "Make me a bingo card app", "Done.")
    out = asyncio.run(agent.run_agent("New chat", source="whatsapp", caller_id="+27000000009"))
    assert out["text"] == conversation.FRESH_WORDS and out["new_chat"]
    assert conversation.history(key) == []


def test_leaving_clears_the_marks(monkeypatch):
    from core import leaving
    key = conversation.conversation_key("web", "")
    conversation.start_fresh(key, person="thandi")
    leaving._delete_rows("conversation_fresh", "thandi")
    conn = sqlite3.connect(str(database.DB_PATH))
    try:
        assert conn.execute("SELECT COUNT(*) FROM conversation_fresh WHERE person = 'thandi'").fetchone()[0] == 0
    finally:
        conn.close()


def test_the_page_has_a_new_chat_button():
    from pathlib import Path
    page = (Path(__file__).resolve().parents[1] / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="new-chat"' in page and 'aria-keyshortcuts="Alt+N"' in page and "Alt+N starts a new chat" in page
