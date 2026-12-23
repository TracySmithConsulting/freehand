"""FreeHand on a phone or another device (core/other_devices.py,
core/sessions.py, docs/other-devices.md).

Through the real web server, as browsers would: the owner saves the
address other devices use, makes a one-time link, the phone opens it and
is signed in as the owner without ever holding FreeHand's key, and the
owner can see that phone and sign it out.
"""
import asyncio
import re
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from core import agent_config, database, other_devices, people, sessions
from server import MEMBER_ROUTES, SESSION_HEADER, app, get_or_create_api_key

THANDI = {"id": "thandi", "name": "Thandi", "role": "member", "telegram": ["555"]}
HOME = "https://my-pc.tail1234.ts.net"
REAL_NETWORK_ADDRESSES = other_devices.network_addresses  # before the fixture below swaps it
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/18.2 Mobile/15E148 Safari/604.1")
ANDROID = ("Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/131.0.0.0 Mobile Safari/537.36")


def save_settings(**values):
    s = agent_config._load_settings()
    s.update(values)
    agent_config._save_settings(s)


@pytest.fixture(autouse=True)
def this_computer(monkeypatch):
    """A computer with no Tailscale, not inside Docker, not told where it
    listens, whatever the machine running the tests has."""
    monkeypatch.setattr(other_devices, "in_container", lambda: False)
    monkeypatch.setattr(other_devices, "_tailscale_command", lambda: None)
    monkeypatch.setattr(other_devices, "network_addresses", lambda: ["192.168.1.20"])
    monkeypatch.delenv("FREEHAND_LISTEN", raising=False)
    monkeypatch.delenv("FREEHAND_PORT", raising=False)
    monkeypatch.delenv("FREEHAND_PUBLIC_BASE_URL", raising=False)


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
    save_settings(people=[THANDI], telegram_allow_from=["111"], owner_name="Tracy")
    return out


@pytest.fixture
def owner():
    return TestClient(app, headers={"X-API-Key": get_or_create_api_key()})


def open_link(url, user_agent=IPHONE):
    """What the page does when a device opens a sign-in link."""
    token = url.split("#sign-in=", 1)[1]
    return TestClient(app).post("/api/sign-in/link", json={"link": token}, headers={"user-agent": user_agent})


def phone_of(owner, user_agent=IPHONE):
    owner.post("/api/other-devices/address", json={"address": HOME})
    r = open_link(owner.post("/api/other-devices/link", json={}).json()["url"], user_agent)
    assert r.status_code == 200, r.text
    return TestClient(app, headers={SESSION_HEADER: r.json()["session"], "user-agent": user_agent}), r.json()["session"]


def thandi_signs_in(sent, user_agent=ANDROID):
    raw = TestClient(app, headers={"user-agent": user_agent})
    assert raw.post("/api/sign-in/code", json={"name": "Thandi"}).status_code == 200
    session = raw.post("/api/sign-in/check", json={"name": "Thandi", "code": code_in(sent)}).json()["session"]
    return TestClient(app, headers={SESSION_HEADER: session}), session


def code_in(sent):
    """The code in the last message FreeHand sent: eight digits, in two halves."""
    return "".join(re.search(r"\b(\d{4}) (\d{4})\b", sent[-1][2]).groups())


# ── The address other devices use ────────────────────────────────────

@pytest.mark.parametrize("typed, kept", [
    ("my-pc.tail1234.ts.net", "http://my-pc.tail1234.ts.net"),
    ("  https://My-PC.Tail1234.ts.net/  ", "https://my-pc.tail1234.ts.net"),
    ("192.168.1.20:8000/", "http://192.168.1.20:8000"),
    ("https://freehand.example.com/some/page?x=1#here", "https://freehand.example.com"),
    ("http://[fd7a:115c:a1e0::1]:8000", "http://[fd7a:115c:a1e0::1]:8000"),
    ("", ""),
])
def test_a_typed_address_is_tidied(typed, kept):
    assert other_devices.clean_address(typed) == kept


@pytest.mark.parametrize("typed, says", [
    ("localhost:8000", "only works on this computer"),
    ("http://127.0.0.1:8000", "only works on this computer"),
    ("http://[::1]:8000", "only works on this computer"),
    ("0.0.0.0:8000", "only works on this computer"),
    ("app.localhost", "only works on this computer"),
    ("ftp://my-pc.example", "doesn't look like an address"),
    ("javascript:alert(1)", "doesn't look like an address"),
    ("http://", "doesn't look like an address"),
    ("http://my-pc:99999", "doesn't look like an address"),
    ("http://" + "a" * 250 + ".example", "doesn't look like an address"),
    ("https://tracy:secret@my-pc.example", "Leave out any name and password"),
])
def test_an_address_that_cant_work_is_refused_in_plain_words(typed, says):
    with pytest.raises(ValueError, match=says):
        other_devices.clean_address(typed)


def test_the_owner_saves_the_address_and_it_stays_out_of_the_sign_in_services_address(owner):
    """public_base_url is what Google and the others send people back to;
    changing it would break connected accounts, so this is kept apart."""
    save_settings(public_base_url="")
    r = owner.post("/api/other-devices/address", json={"address": "My-PC.tail1234.ts.net:8000/"})
    assert r.status_code == 200 and r.json()["address"] == "http://my-pc.tail1234.ts.net:8000"
    assert r.json()["secure"] is False
    s = agent_config._load_settings()
    assert s["devices_address"] == "http://my-pc.tail1234.ts.net:8000" and s["public_base_url"] == ""
    assert owner.post("/api/other-devices/address", json={"address": HOME}).json()["secure"] is True


def test_this_computers_own_address_is_refused(owner):
    r = owner.post("/api/other-devices/address", json={"address": "http://localhost:8000"})
    assert r.status_code == 400 and "only works on this computer" in r.json()["detail"]
    assert "devices_address" not in agent_config._load_settings()


def test_saving_nothing_forgets_the_address(owner):
    owner.post("/api/other-devices/address", json={"address": HOME})
    assert owner.post("/api/other-devices/address", json={"address": ""}).json()["address"] == ""
    assert "devices_address" not in agent_config._load_settings()


def test_a_hosted_freehand_already_has_its_address(owner):
    save_settings(public_base_url="https://tracy.freehand.example/")
    assert owner.get("/api/other-devices").json()["address"] == "https://tracy.freehand.example"
    owner.post("/api/other-devices/address", json={"address": HOME})  # the owner's own choice comes first
    assert owner.get("/api/other-devices").json()["address"] == HOME


# ── Only the owner ───────────────────────────────────────────────────

ROUTES = [("GET", "/api/other-devices"), ("POST", "/api/other-devices/address"), ("POST", "/api/other-devices/link"),
          ("DELETE", "/api/other-devices/owner/0123456789abcdef")]


@pytest.mark.parametrize("method, path", ROUTES)
def test_nobody_gets_in_without_signing_in(method, path):
    assert TestClient(app).request(method, path, json={}).status_code == 401


@pytest.mark.parametrize("method, path", ROUTES)
def test_a_member_cant_add_devices_or_see_or_sign_out_anyones(sent, method, path):
    thandi, _ = thandi_signs_in(sent)
    r = thandi.request(method, path, json={})
    assert r.status_code == 403 and r.json()["detail"] == "Only the owner can do this."


def test_no_route_here_is_open_to_members():
    assert not [route for route in MEMBER_ROUTES if "other-devices" in route[1]]


# ── Adding a device ──────────────────────────────────────────────────

def test_theres_no_link_until_theres_an_address(owner):
    r = owner.post("/api/other-devices/link", json={})
    assert r.status_code == 400 and r.json()["detail"].startswith("First save the address")


def test_the_link_signs_a_phone_in_as_the_owner_without_freehands_key(owner):
    owner.post("/api/other-devices/address", json={"address": HOME})
    made = owner.post("/api/other-devices/link", json={}).json()
    assert made["url"].startswith(HOME + "/#sign-in=") and made["minutes"] == 15
    assert made["qr"].startswith("<svg") and 'role="img"' in made["qr"] and "QR code" in made["qr"]
    r = open_link(made["url"])
    assert r.status_code == 200 and r.json()["person"] == "owner"
    assert get_or_create_api_key() not in r.text
    phone = TestClient(app, headers={SESSION_HEADER: r.json()["session"]})
    me = phone.get("/api/me").json()
    assert me["owner"] is True and me["session"] is True
    assert phone.get("/api/settings").status_code == 200  # the owner's screens, as on the computer


def test_the_link_works_once(owner):
    owner.post("/api/other-devices/address", json={"address": HOME})
    url = owner.post("/api/other-devices/link", json={}).json()["url"]
    assert open_link(url).status_code == 200
    again = open_link(url, ANDROID)
    assert again.status_code == 400 and "used or has run out" in again.json()["detail"]


def test_the_link_lasts_fifteen_minutes_not_a_day(owner, monkeypatch):
    owner.post("/api/other-devices/address", json={"address": HOME})
    early = owner.post("/api/other-devices/link", json={}).json()["url"]
    late = owner.post("/api/other-devices/link", json={}).json()["url"]
    real_now = sessions._now
    monkeypatch.setattr(sessions, "_now", lambda: real_now() + timedelta(minutes=14))
    assert open_link(early).status_code == 200
    monkeypatch.setattr(sessions, "_now", lambda: real_now() + timedelta(minutes=16))
    assert open_link(late).status_code == 400


def test_a_link_for_someone_else_still_lasts_a_day(sent, owner):
    made = owner.post("/api/people/thandi/sign-in-link").json()
    assert made["hours"] == 24 and "minutes" not in made


def test_the_link_is_kept_only_as_a_hash(owner):
    owner.post("/api/other-devices/address", json={"address": HOME})
    token = owner.post("/api/other-devices/link", json={}).json()["url"].split("sign-in=", 1)[1]
    conn = sqlite3.connect(str(database.DB_PATH))
    stored = str(conn.execute("SELECT * FROM sign_in_links").fetchall())
    conn.close()
    assert token not in stored


def test_the_link_can_go_to_the_owners_own_chat(sent, owner):
    owner.post("/api/other-devices/address", json={"address": HOME})
    assert owner.get("/api/other-devices").json()["send_by"] == "Telegram"
    made = owner.post("/api/other-devices/link", json={"send": True}).json()
    assert made["sent_to"] == "Telegram"
    channel, to, text = sent[-1]
    assert (channel, to) == ("telegram", "111") and made["url"] in text and "15 minutes" in text
    assert "didn't ask" in text  # what to do if it wasn't them
    assert open_link(made["url"]).status_code == 200


def test_with_no_chat_or_a_failed_send_the_link_is_still_shown(sent, owner, monkeypatch):
    owner.post("/api/other-devices/address", json={"address": HOME})

    async def cant_send(channel, to, text):
        raise RuntimeError("Telegram is down")

    from core import notices
    monkeypatch.setattr(notices, "_send", cant_send)
    made = owner.post("/api/other-devices/link", json={"send": True}).json()
    assert made["sent_to"] is None and made["url"].startswith(HOME)
    save_settings(telegram_allow_from=[])
    assert owner.get("/api/other-devices").json()["send_by"] is None
    assert owner.post("/api/other-devices/link", json={"send": True}).json()["sent_to"] is None


def test_the_link_is_never_sent_to_a_group(sent, owner):
    save_settings(telegram_allow_from=["-100123"])
    owner.post("/api/other-devices/address", json={"address": HOME})
    assert owner.post("/api/other-devices/link", json={"send": True}).json()["sent_to"] is None
    assert sent == []


def test_a_persons_link_from_the_people_page_uses_the_address_too(sent, owner):
    """It used to be only "/#sign-in=...", which the page put after
    localhost: a link that opened nothing on the person's own device."""
    assert "url" not in owner.post("/api/people/thandi/sign-in-link").json()
    owner.post("/api/other-devices/address", json={"address": HOME})
    made = owner.post("/api/people/thandi/sign-in-link").json()
    assert made["url"] == HOME + made["link"]
    assert open_link(made["url"]).json()["person"] == "thandi"


# ── Seeing where you're signed in, and signing one device out ────────

@pytest.mark.parametrize("user_agent, name", [
    (IPHONE, "iPhone, Safari"),
    (ANDROID, "Android phone, Chrome"),
    ("Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/126.0 Mobile/15E148 Safari/604.1",
     "iPad, Chrome"),
    ("Mozilla/5.0 (Linux; Android 14; SM-X710) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/25.0 Chrome/121.0 Safari/537.36",
     "Android tablet, Samsung Internet"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0",
     "Windows computer, Edge"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
     "Mac, Safari"),
    ("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0", "Linux computer, Firefox"),
    ("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
     "Chromebook, Chrome"),
    ("curl/8.5.0", "Device"),
    ("", ""),
])
def test_a_device_is_named_in_plain_words(user_agent, name):
    assert sessions.device_name(user_agent) == name


def test_the_owner_sees_every_device_thats_signed_in(sent, owner):
    phone, _ = phone_of(owner)
    thandi_signs_in(sent)
    listed = owner.get("/api/other-devices").json()["devices"]
    assert sorted((d["name"], d["device"]) for d in listed) == [("Thandi", "Android phone, Chrome"), ("Tracy", "iPhone, Safari")]
    assert not any(d["this_one"] for d in listed)  # the computer itself uses the key, not a session
    seen_from_phone = phone.get("/api/other-devices").json()["devices"]
    assert [d["device"] for d in seen_from_phone if d["this_one"]] == ["iPhone, Safari"]


def test_a_devices_id_isnt_its_key(sent, owner):
    _, session = phone_of(owner)
    text = owner.get("/api/other-devices").text
    listed = owner.get("/api/other-devices").json()["devices"]
    assert session not in text and sessions._hash(session) not in text
    assert listed[0]["id"] == sessions._hash(session)[:16]
    assert TestClient(app, headers={SESSION_HEADER: listed[0]["id"]}).get("/api/me").status_code == 401


def test_the_owner_signs_one_device_out_and_the_others_stay(sent, owner):
    phone, _ = phone_of(owner)
    tablet, _ = phone_of(owner, ANDROID)
    listed = owner.get("/api/other-devices").json()["devices"]
    iphone = next(d for d in listed if d["device"] == "iPhone, Safari")
    assert owner.delete(f"/api/other-devices/owner/{iphone['id']}").json() == {"signed_out": True}
    assert phone.get("/api/me").status_code == 401
    assert tablet.get("/api/me").status_code == 200
    assert [d["device"] for d in owner.get("/api/other-devices").json()["devices"]] == ["Android phone, Chrome"]
    r = owner.delete(f"/api/other-devices/owner/{iphone['id']}")
    assert r.status_code == 404 and "already signed out" in r.json()["detail"]


@pytest.mark.parametrize("bad", ["0123456789abcde", "0123456789abcdeg", "0123456789ABCDEF", "%25" * 8, "0" * 64])
def test_a_made_up_device_id_signs_nobody_out(owner, bad):
    phone, _ = phone_of(owner)
    assert owner.delete(f"/api/other-devices/owner/{bad}").status_code == 404
    assert phone.get("/api/me").status_code == 200


def test_one_persons_device_id_doesnt_sign_out_anothers(sent, owner):
    thandi, session = thandi_signs_in(sent)
    assert owner.delete(f"/api/other-devices/owner/{sessions._hash(session)[:16]}").status_code == 404
    assert thandi.get("/api/me").status_code == 200


def test_a_freehand_from_before_devices_had_names_keeps_its_sign_ins(sent):
    """The sessions table gains a column; people already signed in stay so."""
    conn = sqlite3.connect(str(database.DB_PATH))
    conn.execute("DROP TABLE IF EXISTS person_sessions")
    conn.execute("CREATE TABLE person_sessions (token_hash TEXT PRIMARY KEY, person TEXT NOT NULL,"
                 " created_at TEXT NOT NULL, expires_at TEXT NOT NULL)")
    conn.execute("INSERT INTO person_sessions VALUES (?, 'thandi', '2026-12-01T08:00:00Z', '2099-01-01T00:00:00Z')",
                 (sessions._hash("an-old-session"),))
    conn.commit()
    conn.close()
    sessions._checked_tables.discard(str(database.DB_PATH))
    assert sessions.person_for("an-old-session") == "thandi"
    assert [d["device"] for d in sessions.devices("thandi")] == ["A device"]
    assert sessions.start("thandi", "iPhone, Safari")
    assert sorted(d["device"] for d in sessions.devices("thandi")) == ["A device", "iPhone, Safari"]


# ── Guessing codes, now that the sign-in screen can be reached ───────

def test_after_twenty_wrong_codes_in_a_day_no_more_are_sent_but_a_link_still_works(sent, owner, monkeypatch):
    monkeypatch.setattr(sessions, "CODE_EVERY_SECONDS", 0)
    raw = TestClient(app)
    for _ in range(sessions.WRONG_CODES_A_DAY // sessions.CODE_TRIES):
        assert raw.post("/api/sign-in/code", json={"name": "Thandi"}).status_code == 200
        right = code_in(sent)
        wrong = "00000000" if right != "00000000" else "11111111"
        for _ in range(sessions.CODE_TRIES):
            assert raw.post("/api/sign-in/check", json={"name": "Thandi", "code": wrong}).status_code == 400
    before = len(sent)
    # The screen is told what it's always told; FreeHand itself knows why nothing was sent.
    r = raw.post("/api/sign-in/code", json={"name": "Thandi"})
    assert r.status_code == 200 and r.json() == {"message": sessions.ASKED} and "sign-in link" in sessions.ASKED
    assert len(sent) == before
    assert "until tomorrow" in asyncio.run(sessions.send_code("thandi"))["error"]
    # Wrong codes for Thandi don't lock the owner out, and a link gets Thandi in.
    raw.post("/api/sign-in/code", json={"name": "Tracy"})
    assert len(sent) == before + 1 and sent[-1][:2] == ("telegram", "111")
    token = owner.post("/api/people/thandi/sign-in-link").json()["link"].split("sign-in=", 1)[1]
    assert raw.post("/api/sign-in/link", json={"link": token}).status_code == 200
    # Tomorrow, codes are sent again.
    real_now = sessions._now
    monkeypatch.setattr(sessions, "_now", lambda: real_now() + timedelta(days=1))
    raw.post("/api/sign-in/code", json={"name": "Thandi"})
    assert len(sent) == before + 2 and sent[-1][:2] == ("telegram", "555")


def test_right_codes_dont_count_towards_the_limit(sent, monkeypatch):
    monkeypatch.setattr(sessions, "CODE_EVERY_SECONDS", 0)
    monkeypatch.setattr(sessions, "CODES_A_DAY", 100)   # this is about wrong codes, not how many are sent
    for _ in range(sessions.WRONG_CODES_A_DAY + 2):
        thandi_signs_in(sent)
    assert sessions._wrong_today("thandi") == 0


# ── What FreeHand can see for itself ─────────────────────────────────

SERVING = {"TCP": {"443": {"HTTPS": True}},
           "Web": {"my-pc.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8000"}}}}}


def with_tailscale(monkeypatch, status, serve=None):
    """A fake Tailscale on this computer. Returns the commands FreeHand ran."""
    ran = []

    def answer(command):
        ran.append(command[1:])
        return status if command[1] == "status" else serve

    monkeypatch.setattr(other_devices, "_tailscale_command", lambda: "tailscale")
    monkeypatch.setattr(other_devices, "_run_json", answer)
    return ran


RUNNING = {"BackendState": "Running", "Self": {"DNSName": "My-PC.tail1234.ts.net.", "TailscaleIPs": ["100.101.102.103"]}}


def test_without_tailscale_and_listening_only_here_theres_nothing_to_suggest(owner, monkeypatch):
    monkeypatch.setenv("FREEHAND_LISTEN", "127.0.0.1")
    page = owner.get("/api/other-devices").json()
    assert page["tailscale"] is None and page["suggestions"] == [] and page["listening"] is False
    assert page["address"] == "" and page["devices"] == [] and page["link_minutes"] == 15


def test_tailscale_passing_https_on_to_freehand_is_suggested_first(owner, monkeypatch):
    with_tailscale(monkeypatch, RUNNING, SERVING)
    monkeypatch.setenv("FREEHAND_LISTEN", "0.0.0.0")
    page = owner.get("/api/other-devices").json()
    assert page["tailscale"] == {"running": True, "name": "my-pc.tail1234.ts.net", "serving": True}
    assert [(s["kind"], s["address"]) for s in page["suggestions"]] == [
        ("tailscale", "https://my-pc.tail1234.ts.net"), ("network", "http://192.168.1.20:8000")]
    assert "microphone and camera work" in page["suggestions"][0]["about"]
    assert "typing only" in page["suggestions"][1]["about"]


def test_an_address_already_saved_isnt_suggested_again(owner, monkeypatch):
    with_tailscale(monkeypatch, RUNNING, SERVING)
    page = owner.post("/api/other-devices/address", json={"address": "https://my-pc.tail1234.ts.net"}).json()
    assert page["suggestions"] == [] and page["secure"] is True


def test_tailscale_running_but_not_passing_anything_on(monkeypatch):
    with_tailscale(monkeypatch, RUNNING, {})
    assert other_devices.tailscale() == {"running": True, "name": "my-pc.tail1234.ts.net", "serving": False}
    # FreeHand listens only on this computer, so the Tailscale name wouldn't answer: nothing to suggest.
    monkeypatch.setenv("FREEHAND_LISTEN", "127.0.0.1")
    assert other_devices.suggestions() == []
    monkeypatch.setenv("FREEHAND_LISTEN", "0.0.0.0")
    assert other_devices.suggestions()[0]["address"] == "http://my-pc.tail1234.ts.net:8000"


@pytest.mark.parametrize("status", [None, {"BackendState": "Stopped", "Self": {"DNSName": "my-pc.tail1234.ts.net."}},
                                    {"BackendState": "NeedsLogin"}, {"BackendState": "Running", "Self": "odd"}])
def test_tailscale_installed_but_switched_off_or_signed_out(monkeypatch, status):
    with_tailscale(monkeypatch, status, SERVING)
    assert other_devices.tailscale() == {"running": False, "name": "", "serving": False}
    assert other_devices.suggestions() == []


@pytest.mark.parametrize("serve, port, passes_on", [
    (SERVING, 8000, True),
    (SERVING, 8123, False),
    ({"Web": {"x:443": {"Handlers": {"/": {"Proxy": "http://localhost:8123/"}}}}}, 8123, True),
    ({"Web": {"x:443": {"Handlers": {"/": {"Path": "/srv/www"}}}}}, 8000, False),
    ({"Web": {"x:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:18000"}}}}}, 8000, False),
    ({"Web": "odd"}, 8000, False), ({"Web": {"x": None}}, 8000, False), ({}, 8000, False), (None, 8000, False),
])
def test_reading_what_tailscale_passes_on(serve, port, passes_on):
    assert other_devices._serves_port(serve, port) is passes_on


def test_freehand_only_looks_at_tailscale_and_never_changes_it(monkeypatch):
    ran = with_tailscale(monkeypatch, RUNNING, SERVING)
    other_devices.page()
    assert ran == [["status", "--json"], ["serve", "status", "--json"]]


def test_a_tailscale_that_answers_nonsense_or_not_at_all_is_just_not_there(monkeypatch, tmp_path):
    monkeypatch.setattr(other_devices, "_tailscale_command", lambda: str(tmp_path / "no-such-program"))
    assert other_devices._run_json([str(tmp_path / "no-such-program"), "status", "--json"]) is None
    assert other_devices.tailscale() == {"running": False, "name": "", "serving": False}


def test_inside_docker_freehand_cant_see_the_computer_so_it_suggests_nothing(owner, monkeypatch):
    with_tailscale(monkeypatch, RUNNING, SERVING)
    monkeypatch.setattr(other_devices, "in_container", lambda: True)
    monkeypatch.setenv("FREEHAND_LISTEN", "0.0.0.0")
    page = owner.get("/api/other-devices").json()
    assert page["in_container"] is True and page["tailscale"] is None and page["suggestions"] == []
    assert page["listening"] is True  # it does know it was opened to the network


@pytest.mark.parametrize("told, listening", [("", None), ("127.0.0.1", False), ("localhost", False), ("::1", False),
                                             ("0.0.0.0", True), ("192.168.1.20", True)])
def test_freehand_knows_whether_it_listens_beyond_this_computer(monkeypatch, told, listening):
    monkeypatch.setenv("FREEHAND_LISTEN", told)
    assert other_devices.listening_beyond_this_computer() is listening


def test_this_computers_network_addresses_are_home_network_ones_only():
    import ipaddress
    for text in REAL_NETWORK_ADDRESSES():  # on whatever machine this runs on
        ip = ipaddress.ip_address(text)
        assert ip.version == 4 and ip.is_private and not ip.is_loopback and not ip.is_link_local
        assert ip not in ipaddress.ip_network("100.64.0.0/10")


def test_the_page_uses_the_port_freehand_is_opened_at(monkeypatch):
    monkeypatch.setenv("FREEHAND_LISTEN", "0.0.0.0")
    at_8123 = TestClient(app, base_url="http://127.0.0.1:8123", headers={"X-API-Key": get_or_create_api_key()})
    page = at_8123.get("/api/other-devices").json()
    assert page["port"] == 8123 and page["suggestions"][0]["address"] == "http://192.168.1.20:8123"


@pytest.mark.parametrize("told, port", [("9000", 9000), ("", 8000), ("nonsense", 8000), ("0", 8000), ("70000", 8000)])
def test_opened_through_tailscale_the_page_still_knows_freehands_own_port(monkeypatch, told, port):
    """The address then has no port in it (https://my-pc.tail1234.ts.net),
    and the page must still say which port to give `tailscale serve`."""
    monkeypatch.setenv("FREEHAND_PORT", told)
    through = TestClient(app, base_url=HOME, headers={"X-API-Key": get_or_create_api_key()})
    assert through.get("/api/other-devices").json()["port"] == port


# ── FreeHand's key stays on its own computer ─────────────────────────

@pytest.mark.parametrize("header", ["forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "tailscale-user-login"])
def test_a_request_passed_on_from_another_device_never_gets_the_key(header):
    """Tailscale Serve, Caddy and nginx pass requests on to FreeHand at
    this computer's own address. Without this, a phone coming through one
    of them would look like the computer itself and be handed the key."""
    r = TestClient(app, client=("127.0.0.1", 5)).get("/api/console-key", headers={
        "host": "127.0.0.1:8000", "sec-fetch-site": "same-origin",
        header: "100.101.102.103"})
    assert r.status_code == 403 and "key" not in r.json()


def test_the_computer_itself_still_gets_it():
    r = TestClient(app, client=("127.0.0.1", 5)).get("/api/console-key", headers={
        "host": "127.0.0.1:8000", "sec-fetch-site": "same-origin"})
    assert r.status_code == 200 and r.json()["key"] == get_or_create_api_key()


def test_people_still_arent_listed_with_their_numbers_for_other_devices(sent):
    """Nor with their names, now: nobody is listed at all (tests/test_sign_in.py)."""
    listed = TestClient(app).get("/api/sign-in/people")
    assert listed.status_code == 404
    assert "555" not in listed.text and "111" not in listed.text and "Thandi" not in listed.text
