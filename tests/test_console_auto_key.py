"""The console on this computer signs itself in (Nov 2026, granny test).

/api/console-key hands FreeHand's API key only to its own page opened on
this computer. Everything else - another host name, another site, a hosted
tenant - is refused."""
import pytest
from fastapi.testclient import TestClient

from server import app, get_or_create_api_key


@pytest.fixture
def client():
    return TestClient(app, client=("127.0.0.1", 50000))


def get(client, host, **headers):
    return client.get("/api/console-key", headers={"host": host, **headers})


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost:8000", "localhost", "[::1]:8000"])
def test_console_on_this_computer_gets_the_key(client, host):
    r = get(client, host, **{"sec-fetch-site": "same-origin"})
    assert r.status_code == 200
    assert r.json()["key"] == get_or_create_api_key()
    assert r.headers["cache-control"] == "no-store"


def test_the_key_then_works(client):
    key = get(client, "127.0.0.1:8000").json()["key"]
    assert client.get("/api/memory/status", headers={"X-API-Key": key}).status_code == 200


@pytest.mark.parametrize("host", ["freehand.example.com", "evil.test:8000", "127.0.0.1.evil.test"])
def test_other_host_names_are_refused(client, host):
    """DNS rebinding keeps the attacker's host name, so it lands here."""
    r = get(client, host)
    assert r.status_code == 403 and "key" not in r.json()


def test_other_sites_are_refused(client):
    r = get(client, "127.0.0.1:8000", **{"sec-fetch-site": "cross-site", "origin": "https://evil.test"})
    assert r.status_code == 403


def test_mismatched_origin_is_refused(client):
    r = get(client, "127.0.0.1:8000", origin="http://localhost:9999")
    assert r.status_code == 403


def test_hosted_tenants_can_switch_it_off(client, monkeypatch):
    monkeypatch.setenv("FREEHAND_CONSOLE_AUTO_KEY", "0")
    assert get(client, "127.0.0.1:8000").status_code == 403


# ── Where the connection really comes from ───────────────────────────
# A program on another device can send any headers it likes.

LIKE_THIS_COMPUTER = {"host": "127.0.0.1:8000", "sec-fetch-site": "same-origin", "origin": "http://127.0.0.1:8000"}


def ask_from(address):
    return TestClient(app, client=(address, 50000)).get("/api/console-key", headers=LIKE_THIS_COMPUTER).status_code


@pytest.fixture
def docker(monkeypatch):
    from core import folders, other_devices
    monkeypatch.setattr(folders, "in_docker", lambda: True)
    monkeypatch.setattr(other_devices, "_docker_host", lambda: "172.18.0.1")


@pytest.mark.parametrize("listen", ["0.0.0.0", "127.0.0.1", ""])
def test_another_device_never_gets_it_however_it_asks(monkeypatch, listen):
    monkeypatch.setenv("FREEHAND_LISTEN", listen)
    for address in ("192.168.1.50", "10.0.0.7", "100.101.102.103", "fe80::1", "::ffff:192.168.1.50", "", "nonsense"):
        assert ask_from(address) == 403, address


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_this_computer_still_does_when_others_can_reach_freehand(monkeypatch, address):
    monkeypatch.setenv("FREEHAND_LISTEN", "0.0.0.0")
    assert ask_from(address) == 200


def test_in_docker_this_computer_gets_it_while_freehand_is_closed_to_the_network(docker, monkeypatch):
    monkeypatch.setenv("FREEHAND_LISTEN", "127.0.0.1")
    assert ask_from("172.18.0.1") == 200
    assert ask_from("172.18.0.6") == 403        # another container
    assert ask_from("192.168.1.50") == 403


@pytest.mark.parametrize("listen", ["0.0.0.0", "192.168.1.20", ""])
def test_in_docker_open_to_the_network_nobody_does(docker, monkeypatch, listen):
    """With Docker Desktop, a phone's connection looks like this computer's."""
    monkeypatch.setenv("FREEHAND_LISTEN", listen)
    assert ask_from("172.18.0.1") == 403


def test_the_way_out_of_docker_is_read_from_its_routes(monkeypatch):
    import io
    from core import other_devices
    routes = ("Iface\tDestination\tGateway\tFlags\n" "eth0\t000014AC\t00000000\t0001\n"
              "eth0\t00000000\t010014AC\t0003\n")
    monkeypatch.setattr("builtins.open", lambda *a, **k: io.StringIO(routes))
    assert other_devices._docker_host() == "172.20.0.1"


def test_whoever_is_at_the_computer_can_make_a_link(monkeypatch):
    import re
    from typer.testing import CliRunner
    from cli import app as cli
    monkeypatch.setenv("FREEHAND_PORT", "8123")
    said = CliRunner().invoke(cli, ["sign-in"])
    assert said.exit_code == 0 and "http://localhost:8123/#sign-in=" in said.output
    link = re.search(r"#sign-in=(\S+)", said.output)[1]
    page = TestClient(app, client=("192.168.1.50", 50000))
    first = page.post("/api/sign-in/link", json={"link": link})
    assert first.status_code == 200 and first.json()["person"] == "owner"
    assert page.post("/api/sign-in/link", json={"link": link}).status_code != 200     # once
