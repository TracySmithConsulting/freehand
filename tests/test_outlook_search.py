"""Outlook email that FreeHand can actually find and open (Dec 2026).

Asked to find Bianca's email about references in the DBSA (Outlook)
mailbox, FreeHand searched "from:bianca manual references", which Outlook's
filter language doesn't understand, got the ten oldest-looking results,
and couldn't open the email because it miscopied its 152-character id."""
import asyncio

import pytest

from core.tools import integrations as integ

LONG = "AAMkAGI2" + "x" * 140


def msg(i, name, address, subject, preview="", when="2026-11-26T10:55:00Z"):
    return {"id": f"{LONG}{i}", "from": {"emailAddress": {"name": name, "address": address}},
            "subject": subject, "bodyPreview": preview, "receivedDateTime": when, "isRead": True}


MAILBOX = [
    msg(1, "NDSD", "ndsd@gov.za", "RE: NDSD SITE VISIT", when="2026-12-01T09:00:00Z"),
    msg(2, "Bianca van der Schyff", "bianca@deafblindsa.co.za", "suspicious e-mail", when="2026-12-01T08:07:00Z"),
    msg(3, "Bianca van der Schyff", "bianca@deafblindsa.co.za", "references",
        "Dear Tracy, Here are the other references that need to be added"),
    msg(4, "Bianca van der Schyff", "bianca@deafblindsa.co.za", "Manual with contents page",
        when="2026-11-26T08:14:00Z"),
]


@pytest.fixture
def outlook(monkeypatch):
    calls = []

    async def oc_run(service, kind, action, args, label):
        calls.append((action, args))
        if action == "list_messages":
            if args.get("nextLink"):
                return {"messages": MAILBOX[2:], "nextLink": None}, None
            if "filter" in args:
                return {"messages": MAILBOX[3:]}, None
            return {"messages": MAILBOX[:2] if "top" in args and args["top"] == 100 else MAILBOX[:10],
                    "nextLink": "https://graph.microsoft.com/next" if args.get("top") == 100 else None}, None
        if action == "get_message":
            m = next(x for x in MAILBOX if x["id"] == args["messageId"])
            return {**m, "body": {"content": "Dear Tracy, the full text."}}, None
        if action == "reply_email":
            return {}, None
        raise AssertionError(action)
    monkeypatch.setattr(integ, "_oc_run", oc_run)
    return calls


def test_plain_words_find_the_email_and_its_short_name_opens_it(outlook):
    found = integ.slim_emails("microsoft", asyncio.run(integ.read_email("microsoft", "DBSA", "from:bianca references")))
    assert [e["subject"] for e in found["emails"]] == ["references"]
    assert "newest 4 emails" in found["note"]
    short = found["emails"][0]["id"]
    assert short.startswith("o") and len(short) == 9  # not the 150-character id
    opened = asyncio.run(integ.open_email("microsoft", "DBSA", short))
    assert opened["text"] == "Dear Tracy, the full text." and opened["id"] == short
    assert outlook[-1] == ("get_message", {"messageId": f"{LONG}3", "bodyContentType": "text"})
    asyncio.run(integ.reply_to_email("microsoft", "DBSA", short, "Thanks, Bianca."))
    assert outlook[-1][1]["messageId"] == f"{LONG}3"


def test_more_words_rank_the_best_match_first(outlook):
    found = integ.slim_emails("microsoft", asyncio.run(
        integ.read_email("microsoft", "DBSA", "from:bianca manual references")))
    assert [e["subject"] for e in found["emails"]] == ["references", "Manual with contents page"]


def test_a_plain_list_is_newest_first_and_outlook_queries_pass_through(outlook):
    asyncio.run(integ.read_email("microsoft", "DBSA", ""))
    assert outlook[-1][1]["orderby"] == "receivedDateTime desc"
    q = "receivedDateTime ge 2026-11-26T00:00:00Z and from/emailAddress/address eq 'bianca@deafblindsa.co.za'"
    asyncio.run(integ.read_email("microsoft", "DBSA", q))
    assert outlook[-1][1]["filter"] == q and outlook[-1][1]["orderby"] == "receivedDateTime desc"


def test_short_ids_stay_short_and_unknown_ids_pass_through():
    assert integ.short_id("a") == "a"
    assert integ.real_id("not-a-short-name") == "not-a-short-name"
