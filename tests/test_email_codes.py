"""Sign-in codes by email (core/mail_out.py, core/sessions.py, Dec 2026).

A hosted FreeHand's owner whose browser had forgotten them, with no chat
app linked, had no way back in but a new link from whoever runs their
FreeHand. Now FreeHand can email a code, when it has a mailbox to send
from, to the owner and to anyone else with an email address.

Through the real web server, as a browser would, with a pretend mail
server in place of a real one.
"""
import logging
import re
import smtplib

import pytest
from fastapi.testclient import TestClient

from core import agent_config, mail_out, people, sessions
from server import app, get_or_create_api_key, SESSION_HEADER


THANDI = {"id": "thandi", "name": "Thandi", "role": "member", "telegram": ["555"], "email": "thandi@example.com"}
SAM = {"id": "sam", "name": "Sam", "role": "member", "email": "Sam@Example.com"}   # no chat linked
LERATO = {"id": "lerato", "name": "Lerato", "role": "member"}                      # nothing at all


def save_settings(**values):
    s = agent_config._load_settings()
    s.update(values)
    agent_config._save_settings(s)


class MailServer:
    """A pretend mail server: what it was asked to do, in order."""
    did = []
    emails = []
    refuse = None      # an exception to raise instead of taking the email

    def __init__(self, host, port, timeout=None, context=None):
        MailServer.did.append((type(self).__name__, host, port))

    def starttls(self, context=None):
        MailServer.did.append("starttls")

    def login(self, user, password):
        MailServer.did.append(("login", user, password))

    def send_message(self, msg):
        if MailServer.refuse:
            raise MailServer.refuse
        MailServer.emails.append(msg)

    def quit(self):
        pass


class EncryptedFromTheStart(MailServer):
    pass


@pytest.fixture
def no_mailbox(monkeypatch):
    for name in ("HOST", "PORT", "USER", "PASSWORD", "FROM", "TLS"):
        monkeypatch.delenv(f"FREEHAND_MAIL_{name}", raising=False)
    MailServer.did, MailServer.emails, MailServer.refuse = [], [], None
    monkeypatch.setattr(mail_out.smtplib, "SMTP", MailServer)
    monkeypatch.setattr(mail_out.smtplib, "SMTP_SSL", EncryptedFromTheStart)
    return MailServer


@pytest.fixture
def mailbox(no_mailbox, monkeypatch):
    """This FreeHand has a mailbox to send from."""
    monkeypatch.setenv("FREEHAND_MAIL_HOST", "smtp.example.com")
    monkeypatch.setenv("FREEHAND_MAIL_USER", "codes@freehand.example")
    monkeypatch.setenv("FREEHAND_MAIL_PASSWORD", "app-password")
    return no_mailbox


@pytest.fixture
def chats(monkeypatch):
    """Messages FreeHand sends to a chat: (channel, to, text). `chats.down`
    makes the chat app unreachable."""
    class Sent(list):
        down = False
    out = Sent()

    async def fake_send(channel, to, text):
        if out.down:
            return False
        out.append((channel, to, text))
        return True

    from core import notices
    monkeypatch.setattr(notices, "_send", fake_send)
    sessions._codes.clear()
    sessions._sent.clear()
    sessions._wrong.clear()
    save_settings(people=[THANDI, SAM, LERATO], telegram_allow_from=[], owner_name="Tracy")
    return out


def _code(text):
    return "".join(re.search(r"\b(\d{4}) (\d{4})\b", text).groups())


def body_of(msg):
    return msg.get_content()


# ── FreeHand's mailbox ───────────────────────────────────────────────

def test_with_no_mailbox_freehand_sends_no_email(no_mailbox):
    assert mail_out.configured() is False
    assert mail_out.send("sam@example.com", "Hello", "Hello") is False
    assert no_mailbox.did == [] and no_mailbox.emails == []


def test_an_email_goes_out_encrypted_and_signed_in(mailbox):
    assert mail_out.configured() is True
    assert mail_out.send("sam@example.com", "Your FreeHand sign-in code", "The code.\n") is True
    assert mailbox.did == [("EncryptedFromTheStart", "smtp.example.com", 465),
                           ("login", "codes@freehand.example", "app-password")]
    msg = mailbox.emails[0]
    assert msg["From"] == "FreeHand <codes@freehand.example>" and msg["To"] == "sam@example.com"
    assert msg["Subject"] == "Your FreeHand sign-in code" and msg["Date"] and msg["Message-ID"].endswith("@freehand.example>")
    assert msg["Auto-Submitted"] == "auto-generated"                     # no out-of-office replies
    assert body_of(msg) == "The code.\n"


def test_on_another_port_the_connection_is_encrypted_before_the_password_is_sent(mailbox, monkeypatch):
    monkeypatch.setenv("FREEHAND_MAIL_PORT", "587")
    monkeypatch.setenv("FREEHAND_MAIL_FROM", "FreeHand@example.com")
    assert mail_out.send("sam@example.com", "s", "b") is True
    assert mailbox.did == [("MailServer", "smtp.example.com", 587), "starttls",
                           ("login", "codes@freehand.example", "app-password")]
    assert mailbox.emails[0]["From"] == "FreeHand <FreeHand@example.com>"


def test_a_password_is_never_sent_in_the_clear(mailbox, monkeypatch):
    monkeypatch.setenv("FREEHAND_MAIL_TLS", "off")
    assert mail_out.configured() is False
    assert mail_out.send("sam@example.com", "s", "b") is False and mailbox.did == []
    # A relay on the same machine, which asks for no password, is fine.
    monkeypatch.delenv("FREEHAND_MAIL_USER")
    monkeypatch.delenv("FREEHAND_MAIL_PASSWORD")
    monkeypatch.setenv("FREEHAND_MAIL_FROM", "codes@freehand.example")
    monkeypatch.setenv("FREEHAND_MAIL_PORT", "25")
    assert mail_out.send("sam@example.com", "s", "b") is True
    assert mailbox.did == [("MailServer", "smtp.example.com", 25)]


@pytest.mark.parametrize("missing", ["HOST", "USER"])
def test_half_a_mailbox_is_no_mailbox(mailbox, monkeypatch, missing):
    monkeypatch.delenv(f"FREEHAND_MAIL_{missing}")                       # no server, or no address to send from
    assert mail_out.configured() is False


def test_a_mail_server_that_fails_is_logged_without_the_address(mailbox, caplog):
    mailbox.refuse = smtplib.SMTPRecipientsRefused({"sam@example.com": (550, b"no such user")})
    with caplog.at_level(logging.WARNING):
        assert mail_out.send("sam@example.com", "s", "b") is False
        mailbox.refuse = OSError("the line went dead")
        assert mail_out.send("sam@example.com", "s", "b") is False
    assert "refused the address" in caplog.text and "the line went dead" in caplog.text
    assert "sam@example.com" not in caplog.text


@pytest.mark.parametrize("odd", ["", "sam", "sam@", "@example.com", "sam@example", "sam@@example.com",
                                 "sam @example.com", "sam@example.com\nBcc: everyone@example.com",
                                 "Sam <sam@example.com>", "a@b.com, c@d.com", "x" * 250 + "@example.com"])
def test_only_a_plain_email_address_will_do(mailbox, odd):
    assert mail_out.is_address(odd) is False
    assert mail_out.send(odd, "s", "b") is False and mailbox.emails == []


@pytest.mark.parametrize("file", ["compose.yml", "install/compose.yml"])
def test_docker_hands_freehand_the_mailbox_set_in_its_env_file(file):
    """The guide says: set these in .env. Docker only passes on what its file names."""
    import yaml
    from pathlib import Path
    doc = yaml.safe_load((Path(__file__).resolve().parent.parent / file).read_text(encoding="utf-8"))
    passed_on = doc["services"]["freehand"]["environment"]
    for name in ("HOST", "PORT", "USER", "PASSWORD", "FROM", "TLS"):
        assert f"FREEHAND_MAIL_{name}=${{FREEHAND_MAIL_{name}:-}}" in passed_on, name


def test_settings_left_empty_are_the_same_as_left_out(no_mailbox, monkeypatch):
    """Docker passes an unset setting on as an empty one."""
    for name in ("HOST", "PORT", "USER", "PASSWORD", "FROM", "TLS"):
        monkeypatch.setenv(f"FREEHAND_MAIL_{name}", "")
    assert mail_out.configured() is False
    monkeypatch.setenv("FREEHAND_MAIL_HOST", "smtp.example.com")
    monkeypatch.setenv("FREEHAND_MAIL_USER", "codes@freehand.example")
    assert mail_out.send("sam@example.com", "s", "b") is True
    assert no_mailbox.did[0] == ("EncryptedFromTheStart", "smtp.example.com", 465)   # encrypted, on the usual port


# ── A code by email ──────────────────────────────────────────────────

def test_someone_with_no_chat_app_signs_in_with_a_code_by_email(chats, mailbox):
    raw = TestClient(app)
    asked = raw.post("/api/sign-in/code", json={"name": "Sam"})
    assert asked.status_code == 200 and asked.json() == {"message": sessions.ASKED_WITH_EMAIL}
    assert chats == [] and len(mailbox.emails) == 1
    msg = mailbox.emails[0]
    assert msg["To"] == "Sam@Example.com" and msg["Subject"] == "Your FreeHand sign-in code"
    assert not re.search(r"\d{4}", msg["Subject"])                       # the code is only inside
    text = body_of(msg)
    assert text.startswith("Hello Sam,\n\nYour FreeHand sign-in code is ")
    assert "It works once, within 10 minutes." in text and "If you didn't ask for a code, ignore this email." in text
    r = raw.post("/api/sign-in/check", json={"name": "Sam", "code": _code(text)})
    assert r.status_code == 200 and r.json()["person"] == "sam"
    me = TestClient(app, headers={SESSION_HEADER: r.json()["session"]}).get("/api/me").json()
    assert me["id"] == "sam" and not me["owner"]
    assert raw.post("/api/sign-in/check", json={"name": "Sam", "code": _code(text)}).status_code == 400   # once


def test_a_hosted_owner_whose_browser_forgot_them_gets_back_in_by_email(chats, mailbox):
    """No chat app, nobody signed in to make a link: until Dec 2026 only whoever ran their FreeHand could help."""
    save_settings(owner_email="tracy@example.com")
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "tracy@example.com"})
    assert [m["To"] for m in mailbox.emails] == ["tracy@example.com"]
    r = raw.post("/api/sign-in/check", json={"name": "tracy@example.com", "code": _code(body_of(mailbox.emails[0]))})
    assert r.status_code == 200 and r.json()["person"] == "owner"
    owner_now = TestClient(app, headers={SESSION_HEADER: r.json()["session"]})
    assert owner_now.get("/api/me").json()["owner"] is True and owner_now.get("/api/settings").status_code == 200


def test_an_owner_with_no_name_yet_is_just_greeted(chats, mailbox):
    save_settings(owner_name="", owner_email="tracy@example.com")
    TestClient(app).post("/api/sign-in/code", json={"name": "TRACY@example.com"})    # capitals don't matter
    assert body_of(mailbox.emails[0]).startswith("Hello,\n\nYour FreeHand sign-in code is ")


def test_with_no_mailbox_nothing_is_emailed_and_nothing_says_it_would_be(chats, no_mailbox):
    raw = TestClient(app)
    asked = raw.post("/api/sign-in/code", json={"name": "Sam"})
    assert asked.json() == {"message": sessions.ASKED} and "email" not in sessions.ASKED
    assert no_mailbox.emails == [] and no_mailbox.did == [] and chats == []
    assert sessions.code_ways("sam") == [] and sessions.code_email("sam") is None
    # Thandi's still goes to her chat, and her email address still names her.
    raw.post("/api/sign-in/code", json={"name": "thandi@example.com"})
    assert [m[:2] for m in chats] == [("telegram", "555")]


def test_a_chat_app_comes_first_and_email_steps_in_when_it_cant_be_reached(chats, mailbox):
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    assert [m[:2] for m in chats] == [("telegram", "555")] and mailbox.emails == []
    # Telegram can't be reached: the same request falls back to her email.
    sessions._codes.clear()
    chats.down = True
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    assert [m["To"] for m in mailbox.emails] == ["thandi@example.com"]
    r = raw.post("/api/sign-in/check", json={"name": "Thandi", "code": _code(body_of(mailbox.emails[0]))})
    assert r.status_code == 200 and r.json()["person"] == "thandi"


def test_typing_the_email_address_asks_for_the_code_by_email(chats, mailbox):
    """Her phone, with Telegram on it, is lost: a code sent there would never reach her."""
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": " Thandi@Example.com "})
    assert chats == [] and [m["To"] for m in mailbox.emails] == ["thandi@example.com"]
    code = _code(body_of(mailbox.emails[0]))
    assert raw.post("/api/sign-in/check", json={"name": "thandi@example.com", "code": code}).json()["person"] == "thandi"
    # And if the mail server is the one that's down, it goes to her chat after all.
    sessions._codes.clear()
    mailbox.refuse = OSError("down")
    raw.post("/api/sign-in/code", json={"name": "thandi@example.com"})
    assert [m[:2] for m in chats] == [("telegram", "555")]


def test_when_nothing_can_be_reached_the_code_is_thrown_away(chats, mailbox):
    chats.down, mailbox.refuse = True, OSError("down")
    assert TestClient(app).post("/api/sign-in/code", json={"name": "Thandi"}).json() == {"message": sessions.ASKED_WITH_EMAIL}
    assert "thandi" not in sessions._codes and mailbox.emails == []
    import asyncio
    sessions._sent.clear()
    assert "Telegram or email" in asyncio.run(sessions.send_code("thandi"))["error"]


def test_the_answer_is_the_same_whoever_or_whatever_was_typed(chats, mailbox):
    """A name, an address FreeHand has, one it hasn't, someone with nothing linked: a stranger can't tell which."""
    raw = TestClient(app)
    typed = ("Thandi", "Sam", "sam@example.com", "Lerato", "Nobody", "nobody@example.com", "Sam")
    answers = [raw.post("/api/sign-in/code", json={"name": name}) for name in typed]
    assert {a.status_code for a in answers} == {200}
    assert all(a.json() == {"message": sessions.ASKED_WITH_EMAIL} for a in answers)
    for word in ("Thandi", "Sam", "Lerato", "Tracy", "@"):
        assert word not in sessions.ASKED_WITH_EMAIL
    assert "the owner" not in sessions.ASKED_WITH_EMAIL                  # its reader may be the owner
    # Sam asked three times in a minute: one email.
    assert [m["To"] for m in mailbox.emails] == ["Sam@Example.com"] and len(chats) == 1
    wrong = [raw.post("/api/sign-in/check", json={"name": name, "code": "00000000"}) for name in typed]
    assert {w.json()["detail"] for w in wrong} == {sessions.NOT_THE_CODE}


def test_no_more_emails_in_a_day_than_chat_messages(chats, mailbox, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sessions.time, "time", lambda: clock[0])
    raw = TestClient(app)
    for _ in range(sessions.CODES_A_DAY + 5):
        raw.post("/api/sign-in/code", json={"name": "sam@example.com"})
        clock[0] += sessions.CODE_EVERY_SECONDS + 1
    assert len(mailbox.emails) == sessions.CODES_A_DAY


def test_two_people_with_one_address_each_get_their_own_code(chats, mailbox):
    """A parent's address for a young child: the email says whose code it is."""
    save_settings(owner_email="family@example.com",
                  people=[{"id": "lerato", "name": "Lerato", "role": "member", "email": "family@example.com"}])
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "family@example.com"})
    texts = sorted(body_of(m) for m in mailbox.emails)
    assert [t.split(",")[0] for t in texts] == ["Hello Lerato", "Hello Tracy"]
    assert _code(texts[0]) != _code(texts[1])
    r = raw.post("/api/sign-in/check", json={"name": "family@example.com", "code": _code(texts[0])})
    assert r.json()["person"] == "lerato"                                # her code is hers, not the owner's
    # By name, only that person is emailed.
    del mailbox.emails[:]
    sessions._codes.clear()
    raw.post("/api/sign-in/code", json={"name": "Lerato"})
    assert [body_of(m).split(",")[0] for m in mailbox.emails] == ["Hello Lerato"]


def test_links_and_approvals_still_go_only_to_a_chat(chats, mailbox):
    """Other parts of FreeHand send to code_destination (a link to my phone, a parent's yes): never 'email'."""
    assert sessions.code_destination("sam") is None
    assert sessions.code_destination("thandi") == ("telegram", "555")
    assert sessions.code_ways("thandi") == [("telegram", "555"), ("email", "thandi@example.com")]
    assert sessions.code_ways("thandi", email_first=True) == [("email", "thandi@example.com"), ("telegram", "555")]


# ── The People page ──────────────────────────────────────────────────

@pytest.fixture
def owner(chats):
    return TestClient(app, headers={"X-API-Key": get_or_create_api_key()})


def test_the_owner_gives_someone_an_email_address_and_takes_it_away(owner, mailbox):
    r = owner.post("/api/people", json={"name": "Naledi", "email": " naledi@example.com "})
    assert r.status_code == 200, r.text
    assert r.json()["person"]["email"] == "naledi@example.com" and r.json()["codes_by_email"] is True
    assert sessions.code_ways("naledi") == [("email", "naledi@example.com")]
    # A page from before email was there sends none: it's kept.
    assert owner.put("/api/people/naledi", json={"name": "Naledi M"}).json()["person"]["email"] == "naledi@example.com"
    changed = owner.put("/api/people/naledi", json={"name": "Naledi M", "email": ""}).json()
    assert "email" not in changed["person"] and "email" not in agent_config._load_settings()["people"][-1]
    assert [p["email"] for p in changed["people"] if p["id"] == "naledi"] == [""]
    assert sessions.code_ways("naledi") == []


@pytest.mark.parametrize("odd", ["naledi", "naledi@example", "naledi@example.com, sam@example.com"])
def test_a_mistyped_address_is_explained_and_nothing_is_saved(owner, mailbox, odd):
    r = owner.post("/api/people", json={"name": "Naledi", "email": odd})
    assert r.status_code == 400 and "full email address, like thandi@example.com" in r.json()["detail"]
    assert people.get("naledi") is None
    r = owner.put("/api/people/owner", json={"email": odd})
    assert r.status_code == 400 and "owner_email" not in agent_config._load_settings()


def test_an_address_typed_into_settings_by_hand_is_checked_too(chats, mailbox):
    save_settings(owner_email="Tracy <tracy@example.com>",
                  people=[{"id": "sam", "name": "Sam", "role": "member", "email": "sam@example.com\nBcc: x@example.com"}])
    assert "email" not in people.get("owner") and "email" not in people.get("sam")
    TestClient(app).post("/api/sign-in/code", json={"name": "Sam"})
    assert mailbox.emails == []


def test_the_owner_sets_their_own_name_and_email_address(owner, mailbox):
    save_settings(owner_name="")
    before = owner.get("/api/people").json()["owner"]
    assert before["name"] == "Owner" and before["name_given"] is False and before["email"] == "" and before["code_by"] is None
    r = owner.put("/api/people/owner", json={"name": "  Tracy  Smith ", "email": "tracy@example.com"})
    assert r.status_code == 200, r.text
    after = r.json()["owner"]
    assert after["name"] == "Tracy Smith" and after["name_given"] is True
    assert after["email"] == "tracy@example.com" and after["code_by"] == "email"
    # Only what was sent changes; the rest of the settings are as they were.
    assert owner.put("/api/people/owner", json={"email": ""}).json()["owner"]["name"] == "Tracy Smith"
    s = agent_config._load_settings()
    assert s["owner_name"] == "Tracy Smith" and "owner_email" not in s and [p["id"] for p in s["people"]] == ["thandi", "sam", "lerato"]
    # A chat app still comes first for the owner too.
    save_settings(telegram_allow_from=["111"], owner_email="tracy@example.com")
    assert owner.get("/api/people").json()["owner"]["code_by"] == "Telegram"


def test_only_the_owner_changes_names_and_addresses(owner, mailbox):
    TestClient(app).post("/api/sign-in/code", json={"name": "Sam"})
    session = TestClient(app).post("/api/sign-in/check", json={
        "name": "Sam", "code": _code(body_of(mailbox.emails[0]))}).json()["session"]
    sam = TestClient(app, headers={SESSION_HEADER: session})
    for path in ("/api/people/owner", "/api/people/sam", "/api/people/thandi"):
        assert sam.put(path, json={"email": "sam-elsewhere@example.com"}).status_code == 403, path
    assert TestClient(app).put("/api/people/owner", json={"email": "x@example.com"}).status_code in (401, 403)
    assert "owner_email" not in agent_config._load_settings() and people.get("thandi")["email"] == "thandi@example.com"


def test_with_no_mailbox_the_page_is_told_so(owner, no_mailbox):
    page = owner.get("/api/people").json()
    assert page["codes_by_email"] is False
    assert [(p["name"], p["email"]) for p in page["people"]] == [
        ("Thandi", "thandi@example.com"), ("Sam", "Sam@Example.com"), ("Lerato", "")]


def test_the_page_asks_for_the_addresses_with_labels_a_screen_reader_reads():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    for field, label in (("person-email", "Their email address (optional)"), ("owner-email", "Your email address (optional)"),
                         ("owner-name", "Your name")):
        assert f'<label for="{field}">{label}</label>' in html
        assert re.search(rf'<input type="(email|text)" id="{field}"[^>]*aria-describedby="{field}-hint"', html), field
        assert f'id="{field}-hint"' in html
    assert "aria-label', 'Change your name, email address or AI limit'" in html
    assert "you can type that instead of your name" in html              # the sign-in screen says so
    assert 'id="sign-in-name" autocomplete="username" autocapitalize="words" spellcheck="false" maxlength="254"' in html
