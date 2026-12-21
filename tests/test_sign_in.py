"""Signing in to the console as a person (core/sessions.py, server.py).

Through the real web server, as a browser would: Thandi signs in with a
code sent to her Telegram, and from then on the console is hers alone.
"""
import hashlib
import json
import re
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core import agent_config, people, scheduler, sessions
from server import app, get_or_create_api_key, SESSION_HEADER


THANDI = {"id": "thandi", "name": "Thandi", "role": "member", "telegram": ["555"]}
SAM = {"id": "sam", "name": "Sam", "role": "member"}  # no chat linked


def save_settings(**values):
    s = agent_config._load_settings()
    s.update(values)
    agent_config._save_settings(s)


@pytest.fixture
def sent(monkeypatch):
    """Messages FreeHand sends to a chat: (channel, to, text)."""
    out = []

    async def fake_send(channel, to, text):
        out.append((channel, to, text))
        return True

    from core import notices
    monkeypatch.setattr(notices, "_send", fake_send)
    sessions._codes.clear()
    sessions._sent.clear()
    save_settings(people=[THANDI, SAM], telegram_allow_from=["111"], owner_name="Tracy")
    return out


@pytest.fixture
def owner():
    return TestClient(app, headers={"X-API-Key": get_or_create_api_key()})


def _code(sent, which=-1):
    """The code in a message FreeHand sent: eight digits, in two halves."""
    return "".join(re.search(r"\b(\d{4}) (\d{4})\b", sent[which][2]).groups())


def sign_in(person, sent):
    raw = TestClient(app)
    assert raw.post("/api/sign-in/code", json={"name": person}).status_code == 200
    r = raw.post("/api/sign-in/check", json={"name": person, "code": _code(sent)})
    assert r.status_code == 200, r.text
    return TestClient(app, headers={SESSION_HEADER: r.json()["session"]}), r.json()["session"]


# ── Signing in ───────────────────────────────────────────────────────

def test_the_sign_in_screen_lists_nobody_and_a_code_goes_to_their_own_chat(sent):
    """It listed everyone's names for anyone who could reach it (until Dec 2026)."""
    assert TestClient(app).get("/api/sign-in/people").status_code == 404
    where = {p: sessions.code_destination(p) for p in ("owner", "thandi", "sam")}
    assert where == {"owner": ("telegram", "111"), "thandi": ("telegram", "555"), "sam": None}


def test_a_code_to_her_telegram_signs_thandi_in(sent):
    thandi, _ = sign_in("thandi", sent)
    assert sent[0][:2] == ("telegram", "555")
    me = thandi.get("/api/me").json()
    assert me["id"] == "thandi" and me["name"] == "Thandi" and not me["owner"]


def test_a_wrong_code_doesnt_and_five_wrong_tries_void_it(sent):
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    right = _code(sent)
    wrong = "00000000" if right != "00000000" else "11111111"
    for _ in range(sessions.CODE_TRIES):
        assert raw.post("/api/sign-in/check", json={"name": "Thandi", "code": wrong}).status_code == 400
    # Even the right code doesn't work now.
    assert raw.post("/api/sign-in/check", json={"name": "Thandi", "code": right}).status_code == 400


def test_a_code_works_once(sent):
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    code = _code(sent)
    assert raw.post("/api/sign-in/check", json={"name": "Thandi", "code": code}).status_code == 200
    assert raw.post("/api/sign-in/check", json={"name": "Thandi", "code": code}).status_code == 400


def test_a_new_code_only_once_a_minute(sent):
    raw = TestClient(app)
    first = raw.post("/api/sign-in/code", json={"name": "Thandi"})
    again = raw.post("/api/sign-in/code", json={"name": "Thandi"})
    assert first.status_code == again.status_code == 200 and first.json() == again.json()  # the screen isn't told
    assert len(sent) == 1


def test_a_code_is_never_sent_to_a_group(sent):
    save_settings(people=[{**THANDI, "telegram": ["-100123"]}])
    assert sessions.code_destination("thandi") is None
    assert TestClient(app).post("/api/sign-in/code", json={"name": "Thandi"}).status_code == 200
    assert sent == []


def test_someone_with_no_chat_is_told_to_ask_for_a_link(sent):
    r = TestClient(app).post("/api/sign-in/code", json={"name": "Sam"})
    assert r.status_code == 200 and "ask the owner for a sign-in link" in r.json()["message"]
    assert sent == []


# ── Strangers can reach the sign-in screen: it tells them nothing ────

def test_asking_for_a_code_is_answered_the_same_whoever_was_named(sent):
    """Thandi has a chat, Sam hasn't, and there's no Lerato: a stranger can't tell which."""
    raw = TestClient(app)
    answers = [raw.post("/api/sign-in/code", json={"name": name}) for name in ("Thandi", "Sam", "Lerato", "Thandi")]
    assert {a.status_code for a in answers} == {200}
    assert all(a.json() == {"message": sessions.ASKED} for a in answers)
    assert [m[:2] for m in sent] == [("telegram", "555")]              # and only Thandi's chat heard from FreeHand
    assert "Thandi" not in sessions.ASKED and "ask the owner for a sign-in link" in sessions.ASKED


def test_a_wrong_code_is_answered_the_same_whoever_was_named(sent):
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    answers = [raw.post("/api/sign-in/check", json={"name": name, "code": "00000000"})
               for name in ("Thandi", "Sam", "Lerato", "")]
    assert {a.status_code for a in answers} == {400}
    assert {a.json()["detail"] for a in answers} == {sessions.NOT_THE_CODE}
    # The last try of five is answered the same way too.
    for _ in range(sessions.CODE_TRIES):
        last = raw.post("/api/sign-in/check", json={"name": "Thandi", "code": "00000000"})
    assert last.json()["detail"] == sessions.NOT_THE_CODE


def test_the_name_is_typed_and_capitals_and_spaces_dont_matter(sent):
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "  tHANDI "})
    r = raw.post("/api/sign-in/check", json={"name": "thandi", "code": _code(sent)})
    assert r.status_code == 200 and r.json()["person"] == "thandi"
    assert raw.post("/api/sign-in/code", json={"name": "  "}).json()["detail"] == "Type your name first."
    assert sessions.named("Than") == [] and sessions.named("x" * 61) == []     # the whole name, nothing like it


def test_two_people_with_the_same_name_each_get_their_own_code(sent):
    save_settings(people=[THANDI, {"id": "thandi-2", "name": "Thandi", "role": "member", "telegram": ["777"]}])
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    assert [m[:2] for m in sent] == [("telegram", "555"), ("telegram", "777")]
    r = raw.post("/api/sign-in/check", json={"name": "Thandi", "code": _code(sent, 1)})
    assert r.status_code == 200 and r.json()["person"] == "thandi-2"   # the code says which Thandi


def test_a_code_has_eight_digits_and_can_be_typed_as_it_was_sent(sent):
    raw = TestClient(app)
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    shown = re.search(r"code is (\d{4} \d{4})\. It works for 10 minutes\.", sent[-1][2]).group(1)
    assert sessions.CODE_DIGITS == 8
    assert raw.post("/api/sign-in/check", json={"name": "Thandi", "code": shown}).status_code == 200   # space and all


def test_no_more_than_ten_codes_are_sent_to_someone_in_a_day(sent, monkeypatch):
    """Anyone who knows a name can ask, and each code is a message to that person's chat."""
    monkeypatch.setattr(sessions, "CODE_EVERY_SECONDS", 0)
    raw = TestClient(app)
    for _ in range(sessions.CODES_A_DAY + 3):
        assert raw.post("/api/sign-in/code", json={"name": "Thandi"}).json() == {"message": sessions.ASKED}
    assert len(sent) == sessions.CODES_A_DAY == 10
    # The owner isn't held up by it, and tomorrow Thandi's are sent again.
    raw.post("/api/sign-in/code", json={"name": "Tracy"})
    assert sent[-1][:2] == ("telegram", "111")
    real_now = sessions._now
    monkeypatch.setattr(sessions, "_now", lambda: real_now() + timedelta(days=1))
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    assert sent[-1][:2] == ("telegram", "555")


def test_a_page_loaded_before_the_change_can_still_sign_in(sent):
    """It sends "person" and her id, where the page now sends "name" and what she typed."""
    raw = TestClient(app)
    assert raw.post("/api/sign-in/code", json={"person": "thandi"}).status_code == 200
    assert raw.post("/api/sign-in/check", json={"person": "thandi", "code": _code(sent)}).status_code == 200


def test_the_list_of_every_address_freehand_answers_at_is_switched_off():
    """/docs, /redoc and /openapi.json needed no key (until Dec 2026)."""
    import server
    raw = TestClient(app)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert raw.get(path).status_code == 404, path
    assert server._API_DOCS is False
    assert app.docs_url is None and app.redoc_url is None and app.openapi_url is None


def test_whatsapp_when_theres_no_telegram(sent):
    save_settings(people=[{"id": "thandi", "name": "Thandi", "whatsapp": ["+27 82 123 4567"]}])
    assert sessions.code_destination("thandi") == ("whatsapp", "27821234567@s.whatsapp.net")


# ── One-time links the owner makes ───────────────────────────────────

def test_the_owner_makes_a_one_time_link_that_works_once(sent, owner):
    link = owner.post("/api/people/sam/sign-in-link").json()["link"]
    token = link.split("sign-in=", 1)[1]
    r = TestClient(app).post("/api/sign-in/link", json={"link": token})
    assert r.status_code == 200 and r.json()["person"] == "sam"
    assert TestClient(app).post("/api/sign-in/link", json={"link": token}).status_code == 400


# ── Links made from outside FreeHand (a hosted owner's first one) ────

def left_in_the_vault(*entries):
    """What scripts/provision_tenant.py leaves for FreeHand to take in."""
    from core import database
    path = Path(database.DB_PATH).parent / sessions.LINKS_FILE
    path.write_text(json.dumps(list(entries)), encoding="utf-8")
    return path


def entry(token, person="owner", days=7):
    return {"hash": hashlib.sha256(token.encode()).hexdigest(), "person": person,
            "expires": (sessions._now() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")}


def test_a_new_hosted_owner_gets_in_with_the_link_made_when_their_freehand_was_set_up(sent):
    """Nobody's signed in to a new hosted FreeHand to make a link, and the owner has no chat
    linked for a code: they stopped at the sign-in screen (found Dec 2026)."""
    from core import database
    from scripts import provision_tenant as pt
    vault = Path(database.DB_PATH).parent
    token, expires = pt.make_sign_in_link(vault, pt.FIRST_LINK_DAYS * 24)
    waiting = vault / sessions.LINKS_FILE
    assert token not in waiting.read_text(encoding="utf-8")               # only its hash is written
    address = pt.sign_in_address("https://acme.example.com", token)
    assert address == f"https://acme.example.com/#sign-in={token}"         # after the #: never sent to a server or its log

    r = TestClient(app).post("/api/sign-in/link", json={"link": token})
    assert r.status_code == 200 and r.json()["person"] == "owner"
    owner_now = TestClient(app, headers={SESSION_HEADER: r.json()["session"]})
    assert owner_now.get("/api/me").json()["owner"] is True
    assert owner_now.get("/api/settings").status_code == 200              # the owner's screens, with no key
    # Once: the file is gone, and the link is spent.
    assert not waiting.exists() and not waiting.with_name(waiting.name + ".taken").exists()
    assert TestClient(app).post("/api/sign-in/link", json={"link": token}).status_code == 400


def test_a_link_left_in_the_vault_runs_out(sent, monkeypatch):
    left_in_the_vault(entry("the-first-link", days=7))
    real_now = sessions._now
    monkeypatch.setattr(sessions, "_now", lambda: real_now() + timedelta(days=8))
    assert TestClient(app).post("/api/sign-in/link", json={"link": "the-first-link"}).status_code == 400


@pytest.mark.parametrize("bad", [
    {"hash": "not-a-hash", "person": "owner", "expires": "2999-01-01T00:00:00Z"},
    dict(entry("t"), expires="next week"),
    dict(entry("t"), expires="2000-01-01T00:00:00Z"),                     # already over
    entry("t", days=sessions.OUTSIDE_LINK_DAYS + 1),                      # nobody's link lasts that long
    entry("t", person="nobody"),
    "t", None,
])
def test_anything_odd_left_in_the_vault_is_left_out(sent, bad):
    path = left_in_the_vault(bad, entry("the-good-one", person="thandi"))
    assert TestClient(app).post("/api/sign-in/link", json={"link": "t"}).status_code == 400
    assert not path.exists()
    # The good one beside it still works, for the person it was made for.
    r = TestClient(app).post("/api/sign-in/link", json={"link": "the-good-one"})
    assert r.status_code == 200 and r.json()["person"] == "thandi"


@pytest.mark.parametrize("text", ["{not json", '{"hash": "x"}', ""])
def test_a_file_that_isnt_a_list_of_links_lets_nobody_in_and_is_cleared_away(sent, text):
    from core import database
    path = Path(database.DB_PATH).parent / sessions.LINKS_FILE
    path.write_text(text, encoding="utf-8")
    assert TestClient(app).post("/api/sign-in/link", json={"link": "x"}).status_code == 400
    assert not path.exists()


def test_a_file_that_cant_be_moved_aside_is_never_read(sent, monkeypatch):
    """Read without being moved, a link could be taken in again after it was used."""
    path = left_in_the_vault(entry("the-first-link"))

    def cant(src, dst):
        raise PermissionError("no")

    monkeypatch.setattr("os.replace", cant)
    assert TestClient(app).post("/api/sign-in/link", json={"link": "the-first-link"}).status_code == 400
    assert path.exists()


def test_a_member_cant_make_links_or_sign_others_out(sent):
    thandi, _ = sign_in("thandi", sent)
    assert thandi.post("/api/people/sam/sign-in-link").status_code == 403
    assert thandi.post("/api/people/owner/sign-out").status_code == 403


# ── Signed in, the console is hers ───────────────────────────────────

def test_signed_in_thandi_sees_only_her_jobs_and_can_pause_them(sent, owner):
    owner.post("/api/tasks", json={"title": "Tracy's job", "cron_schedule": "0 8 * * *"})
    thandi, _ = sign_in("thandi", sent)
    thandi.post("/api/tasks", json={"title": "Thandi's job", "cron_schedule": "0 9 * * *"})
    hers = thandi.get("/api/tasks").json()
    assert [t["title"] for t in hers] == ["Thandi's job"]
    assert thandi.post(f"/api/tasks/{hers[0]['id']}/pause", json={"paused": True}).status_code == 200
    assert "Thandi's job" not in str(owner.get("/api/tasks").json())  # and the owner's are the owner's


def test_a_member_cant_reach_the_owners_screens(sent):
    thandi, _ = sign_in("thandi", sent)
    for method, path in [("GET", "/api/settings"), ("POST", "/api/security/tier"), ("GET", "/api/llm/backups"),
                         ("POST", "/api/people/team-sharing"), ("GET", "/api/helpers"), ("POST", "/api/broker/config")]:
        r = thandi.request(method, path, json={})
        assert r.status_code == 403, (method, path, r.status_code)
        assert r.json()["detail"] == "Only the owner can do this."


def test_her_chat_message_is_hers_even_if_it_says_its_from_the_owners_telegram(sent, monkeypatch):
    seen = []

    async def fake_run_command(command, source="", caller_id="", person=None):
        seen.append((source, caller_id, person, people.current()))
        return {"text": "ok"}

    monkeypatch.setattr("core.agent.run_command", fake_run_command)
    thandi, _ = sign_in("thandi", sent)
    r = thandi.post("/api/agent/command", json={"command": "hi", "source": "telegram", "caller_id": "111"})
    assert r.status_code == 200
    assert seen == [("", "", "thandi", "thandi")]


def test_the_owners_key_still_works_as_before(sent, owner, monkeypatch):
    seen = []

    async def fake_run_command(command, source="", caller_id="", person=None):
        seen.append((source, caller_id, person))
        return {"text": "ok"}

    monkeypatch.setattr("core.agent.run_command", fake_run_command)
    assert owner.get("/api/settings").status_code == 200
    assert owner.get("/api/me").json()["owner"] is True
    owner.post("/api/agent/command", json={"command": "hi", "source": "telegram", "caller_id": "111"})
    assert seen == [("telegram", "111", None)]


def test_one_persons_request_never_leaks_into_the_next(sent, owner):
    owner.post("/api/tasks", json={"title": "Tracy's job", "cron_schedule": "0 8 * * *"})
    thandi, _ = sign_in("thandi", sent)
    thandi.get("/api/tasks")
    assert "Tracy's job" in str(owner.get("/api/tasks").json())
    assert people.current() == "owner"


def test_a_members_browser_doesnt_change_freehands_time_zone(sent, owner):
    owner.post("/api/timezone", json={"timezone": "Africa/Johannesburg"})
    thandi, _ = sign_in("thandi", sent)
    r = thandi.post("/api/timezone", json={"timezone": "Europe/London"})
    assert r.status_code == 200  # kept as hers (tests/test_person_timezones.py) ...
    assert agent_config._load_settings()["timezone"] == "Africa/Johannesburg"  # ... not the owner's


def test_every_route_a_member_may_use_really_exists():
    from server import MEMBER_ROUTES
    routes = list(app.routes)
    for r in app.routes:  # routers added with include_router (Connections, MCP)
        inner = getattr(r, "original_router", None)
        routes += list(inner.routes) if inner is not None else []
    real = {(m, r.path) for r in routes for m in (getattr(r, "methods", None) or ())}
    assert MEMBER_ROUTES <= real


# ── Signing out ──────────────────────────────────────────────────────

def test_signing_out_ends_the_session(sent):
    thandi, _ = sign_in("thandi", sent)
    assert thandi.post("/api/sign-out").status_code == 200
    assert thandi.get("/api/me").status_code == 401


def test_removing_someone_from_settings_signs_them_out(sent):
    thandi, _ = sign_in("thandi", sent)
    save_settings(people=[SAM])
    assert thandi.get("/api/me").status_code == 401


def test_the_owner_signs_someone_out_everywhere(sent, owner):
    thandi, _ = sign_in("thandi", sent)
    assert owner.post("/api/people/thandi/sign-out").json()["signed_out"] == 1
    assert thandi.get("/api/me").status_code == 401


def test_an_old_session_runs_out(sent):
    thandi, token = sign_in("thandi", sent)
    from core import database
    conn = sqlite3.connect(str(database.DB_PATH))
    conn.execute("UPDATE person_sessions SET expires_at = '2000-01-01T00:00:00Z'")
    conn.commit()
    conn.close()
    assert sessions.person_for(token) is None
    assert thandi.get("/api/me").status_code == 401


def test_a_bad_session_is_refused_even_with_the_key(sent):
    both = TestClient(app, headers={"X-API-Key": get_or_create_api_key(), SESSION_HEADER: "not-a-session"})
    assert both.get("/api/me").status_code == 401


def test_sessions_and_links_are_kept_only_as_hashes(sent, owner):
    _, token = sign_in("thandi", sent)
    link = owner.post("/api/people/sam/sign-in-link").json()["link"].split("sign-in=", 1)[1]
    from core import database
    conn = sqlite3.connect(str(database.DB_PATH))
    stored = str(conn.execute("SELECT * FROM person_sessions").fetchall()) + \
        str(conn.execute("SELECT * FROM sign_in_links").fetchall())
    conn.close()
    assert token not in stored and link not in stored
