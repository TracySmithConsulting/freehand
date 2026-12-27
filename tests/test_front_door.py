"""A hosted FreeHand with no password in front of it (docs/design/hosted-front-door.md, step 3).

FreeHand knows the visitor's own address from Caddy, and from nobody else,
and makes one that keeps trying wait. The Caddy side is in
tests/test_provision_tenant.py.
"""
import re

import pytest
from fastapi.testclient import TestClient

import server
from core import sessions, visitors
from server import app

CADDY = "172.30.0.2"


@pytest.fixture
def hosted(monkeypatch):
    """Behind the server's Caddy, at CADDY. Codes go to a chat that keeps them."""
    monkeypatch.setenv("FREEHAND_BEHIND_PROXY", "freehand-caddy")
    monkeypatch.setattr(visitors, "_look_up", lambda name: frozenset({CADDY}))
    visitors._proxy.update(name="", addresses=frozenset(), checked=None)
    visitors._tries.clear()
    sessions._codes.clear()
    sessions._sent.clear()
    sessions._wrong.clear()
    server._save_settings_for_auth({"api_key": "the-key", "owner_name": "Tracy", "telegram_allow_from": ["111"]})
    sent = []

    async def keep(channel, to, text):
        sent.append(text)
        return True

    from core import notices
    monkeypatch.setattr(notices, "_send", keep)
    yield sent
    visitors._proxy.update(name="", addresses=frozenset(), checked=None)
    visitors._tries.clear()


def via(visitor, peer=CADDY):
    return TestClient(app, client=(peer, 5000), headers={"X-Forwarded-For": visitor})


def wrong(client):
    return client.post("/api/sign-in/check", json={"name": "Tracy", "code": "00000000"}).status_code


def test_a_visitor_who_keeps_trying_is_made_to_wait_and_nobody_else_is(hosted, monkeypatch):
    stranger = via("8.8.8.8")
    assert [wrong(stranger) for _ in range(visitors.TRIES)] == [400] * visitors.TRIES
    r = stranger.post("/api/sign-in/check", json={"name": "Tracy", "code": "00000000"})
    assert r.status_code == 429 and r.json()["detail"] == "Too many tries. Wait 15 minutes, then try again."
    assert r.headers["retry-after"] == "900"
    for path, body in (("/api/sign-in/code", {"name": "Tracy"}), ("/api/sign-in/link", {"link": "x"}),
                       ("/api/helper/pair", {"code": "1"})):
        assert stranger.post(path, json=body).status_code == 429, path
    # The owner, somewhere else, signs in as usual.
    owner = via("9.9.9.9")
    assert owner.post("/api/sign-in/code", json={"name": "Tracy"}).status_code == 200
    code = re.search(r"\d{4} \d{4}", hosted[-1]).group()
    r = owner.post("/api/sign-in/check", json={"name": "Tracy", "code": code})
    assert r.status_code == 200
    # Someone signed in already isn't stopped by a stranger at the same address.
    here = TestClient(app, client=(CADDY, 1), headers={"X-Forwarded-For": "8.8.8.8",
                                                       server.SESSION_HEADER: r.json()["session"]})
    assert here.get("/api/me").status_code == 200
    # And the wait ends.
    import time
    now = time.monotonic()
    monkeypatch.setattr(visitors.time, "monotonic", lambda: now + visitors.MINUTES * 60 + 1)
    assert wrong(stranger) == 400


def test_every_way_of_trying_counts_and_getting_it_right_doesnt(hosted):
    v = via("8.8.4.4")
    v.post("/api/sign-in/code", json={"name": "nobody"})
    v.post("/api/sign-in/link", json={"link": "x"})
    v.post("/api/helper/pair", json={"code": "1"})
    assert wrong(v) == 400
    assert len(visitors._tries["8.8.4.4"]) == 4
    link = sessions.make_link("owner")["link"].split("=", 1)[1]
    assert v.post("/api/sign-in/link", json={"link": link}).status_code == 200
    assert len(visitors._tries["8.8.4.4"]) == 4


def test_only_caddy_is_believed(hosted):
    """Anyone else could write a new address in the header for each try."""
    for n in range(3):
        wrong(via(f"8.8.8.{n}", peer="172.30.0.9"))
    assert not visitors._tries
    # What a visitor claimed comes before what Caddy saw.
    wrong(via("1.1.1.1, 8.8.8.8"))
    assert list(visitors._tries) == ["8.8.8.8"]


def test_addresses_that_may_be_everyones_are_not_slowed_down(hosted):
    for address in ("172.18.0.1", "127.0.0.1", "192.168.1.5", "fd00::1", "", "rubbish"):
        for _ in range(visitors.TRIES + 2):
            assert wrong(via(address)) == 400, address
    assert not visitors._tries


def test_one_ipv6_home_is_one_visitor():
    assert visitors._one_visitor("2606:4700:1:2:3::4") == visitors._one_visitor("2606:4700:1:2:ffff::9")
    assert visitors._one_visitor("2606:4700:1:2::1") != visitors._one_visitor("2606:4700:1:3::1")
    assert visitors._one_visitor("::ffff:8.8.8.8") == "8.8.8.8"


def test_a_restarted_caddy_is_found_again_and_a_lost_name_is_not_forgotten(hosted, monkeypatch):
    import asyncio
    clock = [1000.0]
    monkeypatch.setattr(visitors.time, "monotonic", lambda: clock[0])
    assert asyncio.run(visitors._proxy_addresses(CADDY)) == {CADDY}
    monkeypatch.setattr(visitors, "_look_up", lambda name: frozenset())
    clock[0] += 100
    assert asyncio.run(visitors._proxy_addresses(CADDY)) == {CADDY}
    monkeypatch.setattr(visitors, "_look_up", lambda name: frozenset({"172.30.0.7"}))
    clock[0] += 6
    assert asyncio.run(visitors._proxy_addresses("172.30.0.7")) == {"172.30.0.7"}


def test_visitors_are_not_remembered_without_end(monkeypatch):
    monkeypatch.setattr(visitors, "MOST", 3)
    visitors._tries.clear()
    for n in range(5):
        visitors.count(f"8.8.8.{n}")
    assert list(visitors._tries) == ["8.8.8.2", "8.8.8.3", "8.8.8.4"]
    visitors._tries.clear()


def test_on_your_own_computer_nothing_changes(monkeypatch):
    monkeypatch.delenv("FREEHAND_BEHIND_PROXY", raising=False)
    visitors._tries.clear()
    c = via("8.8.8.8")
    assert all(wrong(c) == 400 for _ in range(visitors.TRIES + 2)) and not visitors._tries
    assert "front_door" not in c.get("/health").json()
    assert c.post("/api/sign-in/code", content=iter([b'{"name": "x"}']),
                  headers={"Content-Type": "application/json"}).status_code == 200


def test_health_says_when_the_password_can_come_off(hosted, monkeypatch):
    assert TestClient(app).get("/health").json()["front_door"] is True
    monkeypatch.setattr(visitors, "_look_up", lambda name: frozenset())
    visitors._proxy.update(name="", addresses=frozenset(), checked=None)
    assert TestClient(app).get("/health").json()["front_door"] is False


def test_a_request_that_wont_say_how_long_it_is_is_turned_away(hosted):
    r = via("8.8.8.8").post("/api/agent/command", content=iter([b"{", b"}"]))
    assert r.status_code == 411


# ── What a stranger can reach ────────────────────────────────────────

# Every address that answers without FreeHand's key or a sign-in, and what
# guards it: the table in docs/design/hosted-front-door.md. On a hosted
# FreeHand these face the whole internet. Think before adding one, and add
# it to that table too.
OPEN = {
    "/", "/sw.js", "/manifest.webmanifest", "/health", "/api/page-version",
    "/api/sign-in/code", "/api/sign-in/check", "/api/sign-in/link",
    "/api/gateway/telegram", "/api/gateway/slack", "/api/gateway/whatsapp",
    "/api/helper/pair", "/api/llm/openrouter/callback", "/api/console-key",
    "/api/windows-app/update",
    "/internal/llm/v1/models", "/internal/llm/v1/chat/completions",
    "/workbench-view/{token}/{path:path}", "/workbench-app/{token}/{path:path}",
}


def _guards(dependant):
    for d in dependant.dependencies:
        yield d.call
        yield from _guards(d)


def test_nothing_new_is_open_to_strangers():
    from fastapi.routing import APIRoute
    found = {r.path for r in app.routes
             if isinstance(r, APIRoute) and server.require_api_key not in list(_guards(r.dependant))
             and not r.path.startswith(("/api/integrations", "/mcp"))}  # tried below
    assert found == OPEN


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/integrations"), ("POST", "/api/integrations/gmail/key"),
    ("GET", "/api/integrations/gmail/authorize"), ("POST", "/api/integrations/gmail/disconnect"),
    ("POST", "/api/integrations/gmail/test"), ("GET", "/api/integrations/gmail/status"),
    ("GET", "/api/integrations/gmail/settings"), ("POST", "/mcp"), ("POST", "/mcp/"),
])
def test_connections_and_tools_need_a_sign_in(hosted, method, path):
    r = via("8.8.8.8").request(method, path, json={} if method == "POST" else None, follow_redirects=False)
    assert r.status_code in (401, 403), (path, r.status_code)


# ── Connecting an app (step 4) ───────────────────────────────────────

@pytest.fixture
def not_set_up(monkeypatch):
    from core.oauth import broker, open_connector
    monkeypatch.setattr(broker, "get_client_credentials", lambda service: (None, None, "none"))
    monkeypatch.setattr(broker, "is_known_to_open_connector", lambda service: True)
    monkeypatch.setattr(open_connector, "start_oauth_connection",
                        lambda service, name: (None, "oauth_client_config_required"))
    monkeypatch.setattr(open_connector, "key_form", lambda service: None)
    monkeypatch.setenv("OOMOL_CONNECT_CONSOLE_URL", "https://connect.acme.example.com")


@pytest.mark.parametrize("accept", ["text/html", "application/json"])
def test_an_app_that_isnt_set_up_says_who_to_ask(hosted, not_set_up, accept):
    """People were sent to OpenConnector's own page, which is closed to them."""
    c = TestClient(app, headers={"X-API-Key": "the-key", "Accept": accept})
    r = c.get("/api/integrations/linear/authorize", follow_redirects=False)
    assert r.status_code == 503 and "location" not in r.headers
    assert "Ask whoever looks after your FreeHand to set up linear" in r.text


def test_on_your_own_computer_it_still_opens_openconnector(not_set_up, monkeypatch):
    monkeypatch.delenv("FREEHAND_BEHIND_PROXY", raising=False)
    server._save_settings_for_auth({"api_key": "the-key"})
    r = TestClient(app, headers={"X-API-Key": "the-key"}).get("/api/integrations/linear/authorize",
                                                              follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("https://connect.acme.example.com/providers/linear")


def test_freehand_doesnt_send_people_to_a_closed_page(monkeypatch):
    from core.tools import integrations
    monkeypatch.setenv("OOMOL_CONNECT_CONSOLE_URL", "https://connect.acme.example.com")
    monkeypatch.setenv("FREEHAND_BEHIND_PROXY", "freehand-caddy")
    assert "connect.acme" not in str(integrations.get_connections_summary())
    monkeypatch.delenv("FREEHAND_BEHIND_PROXY")
    assert "Manage accounts at https://connect.acme.example.com" in str(integrations.get_connections_summary())


# ── Nobody waits for a part that isn't there (step 5) ────────────────

@pytest.mark.parametrize("part", ["WhatsApp", "OpenConnector"])
def test_a_part_that_doesnt_answer_holds_nobody_up(monkeypatch, part):
    """A new hosted FreeHand answers before its other parts have started.
    Looking for them stopped everything else for 4 to 12 seconds."""
    import asyncio
    import importlib
    import time

    from core import gateway
    from core.oauth import open_connector
    router = importlib.import_module("core.oauth.router")

    def slow(answer):
        return lambda *a, **k: time.sleep(0.6) or answer

    if part == "WhatsApp":
        monkeypatch.setattr(gateway, "_bridge_health", slow({"running": False, "connected": False}))
        ask = server.gateway_status
    else:
        monkeypatch.setattr(open_connector, "list_accounts", slow([]))
        monkeypatch.setattr(router, "_oc_catalogue", slow([]))
        ask = lambda: router.list_integrations(None)  # noqa: E731

    async def meanwhile():
        asked = asyncio.create_task(ask())
        await asyncio.sleep(0.05)       # someone else's turn
        assert not asked.done(), f"everyone waited for {part}"
        return await asked

    assert asyncio.run(meanwhile())
