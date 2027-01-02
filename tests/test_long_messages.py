"""A long message stays whole in the chat, or FreeHand knows it was cut
(core/conversation.py). 2 January 2027: a job task of 6,000 characters was
cut at 4,000 without a word, and the reply guessed what the rest had asked."""
from core import conversation as c

KEY = "web:long"


def _texts(**kw):
    return [m["content"] for m in c.history(KEY, **kw)]


def test_a_pasted_email_stays_whole_through_the_chat():
    pasted = "Please help: " + "x" * 9_000 + " 1. Ask about the afternoon."
    c.add_turn(KEY, pasted, "A draft.")
    for n in range(4):
        c.add_turn(KEY, f"Question {n}", "An answer. " * 30)
    assert _texts()[0] == pasted


def test_what_is_sent_never_grows_beyond_the_limit_and_says_it_was_cut():
    for n in range(8):
        c.add_turn(KEY, f"{n}" * 30_000, "r" * 30_000)
    sent = _texts()
    assert len(sent) == 2 * c.MAX_TURNS and sum(map(len, sent)) <= 2 * c.MAX_TURNS * c.MAX_CHARS
    assert all(text.endswith(c.CUT) and len(text) == c.MAX_CHARS for text in sent)


def test_the_newest_long_message_gets_the_room_first():
    c.add_turn(KEY, "a" * 19_000, "ok")
    c.add_turn(KEY, "b" * 19_000, "ok")
    for _ in range(2):
        c.add_turn(KEY, "short", "ok")
    sent = _texts()
    assert sent[2] == "b" * 19_000 and sent[0].endswith(c.CUT) and len(sent[0]) > c.MAX_CHARS
    assert sum(map(len, sent)) <= 2 * 4 * c.MAX_CHARS


def test_a_small_model_gets_two_exchanges_and_no_more_than_before():
    for _ in range(4):
        c.add_turn(KEY, "x" * 15_000, "y" * 15_000)
    sent = _texts(exchanges=2)
    assert len(sent) == 4 and sum(map(len, sent)) <= 4 * c.MAX_CHARS


def test_even_a_very_long_one_says_where_it_was_cut():
    c.add_turn(KEY, "z" * 50_000, "ok")
    for _ in range(5):
        c.add_turn(KEY, "hm", "ok")
    assert _texts()[0].endswith(c.CUT) and len(_texts()[0]) == c.KEEP_CHARS
