"""Sending email, and email on the person's own domain (Nov 2026).

- send_email is a real tool now: Gmail, Outlook, or the person's own
  domain. It's asked for once, with who it's to and what it says.
- Approving a held post or email now really does it: an inner check used
  to ask again, so nothing was ever posted at Semi-autonomous.
- "Connect email" (own domain) is a form; it used to open an empty address.
"""
import asyncio
import email
import json

import pytest

from core import agent, security
from core.tools import integrations, own_email


# ── Pretend mail servers ──────────────────────────────────────────────

class FakeSMTP:
    sent = []
    fail_login = False

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port = host, port

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        if FakeSMTP.fail_login:
            import smtplib
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def quit(self):
        pass


RAW = (b"From: Sam <sam@x.com>\r\nSubject: =?utf-8?q?Invoice_due?=\r\nDate: Sun, 15 Nov 2026 08:00:00 +0200\r\n"
       b"Content-Type: text/plain; charset=utf-8\r\n\r\nPlease pay by Friday. Thanks!\r\n")


class FakeIMAP:
    folders = [rb'(\HasNoChildren) "." INBOX', rb'(\HasNoChildren \Sent) "." INBOX.Sent']
    kept, already, broken = [], False, False
    emails = {"6": RAW, "7": RAW}

    def __init__(self, host, port, timeout=None, ssl_context=None):
        pass

    def list(self):
        return "OK", FakeIMAP.folders

    def append(self, folder, flags, when, message):
        if FakeIMAP.broken:
            raise OSError("the line dropped")
        FakeIMAP.kept.append((folder, flags, message))
        return "OK", [b"done"]

    def login(self, user, password):
        pass

    def select(self, box, readonly=False):
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        if criteria[0] == "HEADER":
            return "OK", [b"3" if FakeIMAP.already else b""]
        # Two emails in the inbox; the newest (7) is unread.
        return "OK", [b"7" if criteria == ("UNSEEN",) else b"6 7"]

    def uid(self, command, *args):
        if command == "SEARCH":
            return self.search(*args)
        assert command == "FETCH" and args[1] == "(BODY.PEEK[])"
        return "OK", [(b"1 (BODY[] {100}", FakeIMAP.emails[args[0]])] if args[0] in FakeIMAP.emails else [None]

    def logout(self):
        pass


@pytest.fixture
def servers(monkeypatch):
    FakeSMTP.sent, FakeSMTP.fail_login = [], False
    for name, value in (("kept", []), ("already", False), ("broken", False), ("folders", FakeIMAP.folders)):
        monkeypatch.setattr(FakeIMAP, name, value)
    monkeypatch.setattr(own_email.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(own_email.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(own_email.imaplib, "IMAP4_SSL", FakeIMAP)
    return FakeSMTP


@pytest.fixture
def connected(servers):
    from core.oauth.manager import save_connection
    creds = own_email.clean({"address": "tracy@mybusiness.co.za", "password": "app-password"})
    save_connection("email", "work", {"credentials": creds, "expires_in": None}, ["imap", "smtp"])
    return creds


def test_server_names_are_guessed_from_the_address():
    assert own_email.guess_servers("tracy@mybusiness.co.za") == {
        "imap_host": "mail.mybusiness.co.za", "imap_port": 993, "smtp_host": "mail.mybusiness.co.za", "smtp_port": 465}


@pytest.mark.parametrize("form, words", [
    ({"address": "not an address", "password": "x"}, "full email address"),
    ({"address": "a@b.co.za"}, "password"),
    ({"address": "a@b.co.za", "password": "x", "imap_host": "not a host!"}, "mail server's name"),
    ({"address": "a@b.co.za", "password": "x", "smtp_port": "lots"}, "port must be a number"),
])
def test_form_mistakes_get_plain_answers(form, words):
    with pytest.raises(own_email.EmailError, match=words):
        own_email.clean(form)


def test_reading_own_domain_email(connected):
    out = asyncio.run(integrations.read_email("email", "work", ""))
    assert out["count"] == 2
    first = out["emails"][0]
    assert first == {"id": "u7", "from": "Sam <sam@x.com>", "subject": "Invoice due",
                     "date": "Sun, 15 Nov 2026 08:00:00 +0200", "unread": True,
                     "preview": "Please pay by Friday. Thanks!"}


LONG = "Dear Sam,\r\n\r\n" + "Please read all of this. " * 400 + "\r\n\r\n3. Ask Nomsa about the afternoon."


def _mail(body, kind="plain"):
    return (f"From: Sam <sam@x.com>\r\nTo: tracy@mybusiness.co.za\r\nSubject: Your task\r\n"
            f"Content-Type: text/{kind}; charset=utf-8\r\n\r\n{body}").encode()


def test_a_long_email_is_read_to_its_end_in_the_chat(connected, monkeypatch):
    """2 January 2027: FreeHand saw only the first 300 characters, and went round in circles."""
    monkeypatch.setattr(FakeIMAP, "emails", {"6": RAW, "7": _mail(LONG)})
    assert "open_email" in asyncio.run(integrations.read_email("email", "work", ""))["note"]
    out = asyncio.run(integrations.open_email("email", "work", "u7"))
    assert out["subject"] == "Your task" and out["text"].endswith("3. Ask Nomsa about the afternoon.")
    replies = [{"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
        "name": "open_email", "arguments": '{"service": "email", "label": "work", "id": "u7"}'}}]}, {"content": "Read."}]
    seen = []

    async def llm(messages, tools=None, config=None):
        seen.append(str(messages))
        return replies.pop(0)
    monkeypatch.setattr(agent, "call_llm", llm)
    asyncio.run(agent.run_agent("Open the email from Sam", source="web"))
    assert "Ask Nomsa about the afternoon" in seen[-1]


def test_an_html_email_keeps_its_lines(connected, monkeypatch):
    monkeypatch.setattr(FakeIMAP, "emails", {"7": _mail("<style>p{}</style><p>One</p><p>Two &amp; three</p>", "html")})
    assert asyncio.run(integrations.open_email("email", "work", "u7"))["text"].split() == ["One", "Two", "&", "three"]


@pytest.mark.parametrize("wrong, words", [("u99", "isn't in the inbox"), ("7", "isn't an email's id"),
                                          ("1:* (FLAGS)", "isn't an email's id")])
def test_a_wrong_id_opens_nothing(connected, wrong, words):
    assert words in asyncio.run(integrations.open_email("email", "work", wrong))["error"]


def test_sending_from_own_domain(connected, servers):
    out = asyncio.run(integrations.send_email("email", "work", "sam@x.com, lee@y.com", "Hello", "Hi there"))
    assert out == {"sent": True, "from": "tracy@mybusiness.co.za", "to": ["sam@x.com", "lee@y.com"],
                   "copy_in_sent": True, "tell_the_person": (
                       "Sent from tracy@mybusiness.co.za to sam@x.com, lee@y.com. There's a copy in your Sent folder.")}
    msg = servers.sent[0]
    assert msg["From"] == "tracy@mybusiness.co.za" and msg["To"] == "sam@x.com, lee@y.com"
    assert msg.get_content().strip() == "Hi there"


def _send():
    return asyncio.run(integrations.send_email("email", "work", "sam@x.com", "Hallo Zoë", "Hi\nthere"))


def test_the_copy_is_the_same_email_and_already_read(connected, servers):
    _send()
    (folder, flags, raw), = FakeIMAP.kept
    copy = own_email.email.message_from_bytes(raw)
    assert folder == '"INBOX.Sent"' and flags == r"(\Seen)"
    assert copy["Message-ID"] == servers.sent[0]["Message-ID"] and copy["To"] == "sam@x.com"
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


@pytest.mark.parametrize("folders, chosen", [
    ([rb'(\HasNoChildren) "/" INBOX', rb'(\HasNoChildren) "/" "Sent Items"'], '"Sent Items"'),
    ([rb'(\HasNoChildren) "/" Sent', rb'(\HasNoChildren \Sent) "/" "Gesendet"'], '"Gesendet"'),
    ([rb'(\Noselect) "/" Sent', (rb'(\HasNoChildren) "/" {9}', b"Sent Mail")], '"Sent Mail"'),
    ([rb'(\HasNoChildren) NIL Sent'], '"Sent"'),
])
def test_the_sent_folder_is_found(connected, monkeypatch, folders, chosen):
    monkeypatch.setattr(FakeIMAP, "folders", folders)
    assert _send()["copy_in_sent"] and FakeIMAP.kept[0][0] == chosen


def test_no_second_copy_when_the_server_keeps_one(connected, monkeypatch):
    monkeypatch.setattr(FakeIMAP, "already", True)
    assert _send()["copy_in_sent"] and FakeIMAP.kept == []


@pytest.mark.parametrize("what, value", [("broken", True), ("folders", [rb'(\HasNoChildren) "." INBOX.Resent'])])
def test_sent_is_still_sent_when_no_copy_could_be_kept(connected, servers, monkeypatch, what, value):
    monkeypatch.setattr(FakeIMAP, what, value)
    out = _send()
    assert out["sent"] and not out["copy_in_sent"] and "error" not in out and len(servers.sent) == 1
    assert "keep the text" in out["tell_the_person"]


def test_a_wrong_password_is_said_plainly(connected, servers):
    servers.fail_login = True
    out = asyncio.run(integrations.send_email("email", "work", "sam@x.com", "Hello", "Hi"))
    assert "app password" in out["error"]


def test_not_connected_says_where_to_connect():
    out = asyncio.run(integrations.read_email("email", "nobody", ""))
    assert "Connect one under Connections, Email" in out["error"]


# ── The form ──────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    import server
    monkeypatch.setattr("server.get_or_create_api_key", lambda: "k")
    c = TestClient(server.app)
    c.headers.update({"X-API-Key": "k"})
    return c


def test_connect_checks_then_keeps_it_encrypted(client, servers):
    r = client.post("/api/email-account", json={"label": "work", "address": "tracy@mybusiness.co.za",
                                                "password": "app-password"})
    assert r.json() == {"connected": True, "label": "work", "address": "tracy@mybusiness.co.za"}
    from core.oauth.manager import get_connection, _get_conn
    assert get_connection("email", "work")["token_data"]["credentials"]["imap_host"] == "mail.mybusiness.co.za"
    conn = _get_conn()
    stored = conn.execute("SELECT token_data FROM connections WHERE service = 'email'").fetchone()[0]
    conn.close()
    assert "app-password" not in stored  # encrypted


def test_connect_refuses_details_that_dont_work(client, servers):
    servers.fail_login = True
    r = client.post("/api/email-account", json={"label": "work", "address": "tracy@mybusiness.co.za",
                                                "password": "wrong"})
    assert r.status_code == 400 and "app password" in r.json()["detail"]
    from core.oauth.manager import get_connection
    assert get_connection("email", "work") is None  # not kept


def test_the_old_sign_in_address_explains_the_form(client):
    r = client.get("/api/integrations/email/authorize?label=work", headers={"Accept": "text/html"},
                   follow_redirects=False)
    assert r.status_code == 400 and "fill in the form" in r.text


# ── One approval, which then really happens ───────────────────────────

def test_approvals_say_what_will_happen():
    text = agent.describe_action("send_email", {"to": "sam@x.com", "subject": "Hi", "body": "Hello Sam"})
    assert text == "Send an email to sam@x.com\nSubject: Hi\n\nHello Sam"
    assert agent.describe_action("post_to_facebook", {"content": "Mince pies!"}) == "Post to Facebook:\n\nMince pies!"
    assert agent.describe_action("write_docx", {"path": "a.docx"}) == "Use write_docx (path: a.docx)"


def test_an_approved_facebook_post_is_posted(monkeypatch):
    security.set_tier(security.PermissionTier.SEMI_AUTONOMOUS.value)
    posted = []

    async def fake_token(service, label):
        return {"token_data": {"access_token": "t"}}, None

    async def fake_api(token_data, method, url):  # instead of Facebook itself
        posted.append(url)
        return {"id": "p1"}
    monkeypatch.setattr(integrations, "_ensure_token", fake_token)
    monkeypatch.setattr(integrations, "_call_api", fake_api)
    held = security.intercept_action("oauth_access", "Post", {"tool": "post_to_facebook",
                                                              "args": {"page_id": "1", "content": "Hi"}})
    conn = security._get_conn()
    conn.execute("UPDATE approvals SET status = 'approved' WHERE id = ?", (held["approval_id"],))
    conn.commit()
    conn.close()
    out = asyncio.run(security.re_execute_approval(held["approval_id"]))
    assert json.loads(out["result"]["content"]) == {"id": "p1"}  # before: it asked again instead
    assert len(posted) == 1 and "/1/feed?message=Hi" in posted[0]
    assert security.get_pending_approvals() == []


def test_team_members_can_be_given_email_sending():
    from core import team
    assert team.TOOL_CHOICES["email_send"]["tools"] == ["send_email", "reply_to_email", "save_email_draft"]
    m = team.save({"name": "Sipho", "job": "Answers customer emails.", "tools": ["email_read", "email_send"]})
    assert m["auto_tools"] == []  # asks first unless the person says otherwise
