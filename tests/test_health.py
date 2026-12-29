"""FreeHand notices when its memory or WhatsApp stops (core/health.py)."""
import pytest
from fastapi.testclient import TestClient

from core import agent_config, database, gateway, health, long_memory, sessions, web_push
from server import SESSION_HEADER, app, get_or_create_api_key

UP = {"running": True, "connected": True, "paused": False}
LOST = {"running": True, "connected": False, "paused": False}
STOPPED = {"running": False, "connected": False, "paused": False}
OFF = {"running": True, "connected": False, "paused": True}


class World:
    def __init__(self):
        self.memory, self.bridge, self.time, self.told = True, dict(UP), 1000.0, []

    def after(self, minutes=1):
        for _ in range(minutes):
            self.time += 60
            health.check(lambda: self.time)
        return {p["id"]: p for p in health.overview(lambda: self.time)}


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setenv("FREEHAND_HINDSIGHT_URL", "http://hindsight:8888")
    monkeypatch.setattr(long_memory, "enabled", lambda: True)
    monkeypatch.setattr(long_memory, "status", lambda: {"enabled": True, "reachable": w.memory})
    monkeypatch.setattr(gateway, "_bridge_health", lambda: w.bridge)
    monkeypatch.setattr(web_push, "send_soon", lambda person, title, body="", **more: w.told.append((person, title)))
    return w


def test_all_is_well(world):
    parts = world.after()
    assert {k: p["state"] for k, p in parts.items()} == {"memory": "ok", "whatsapp": "ok"} and not world.told


def test_a_short_break_isnt_worth_a_word(world):
    world.after()
    world.memory, world.bridge = False, dict(LOST)
    assert {p["state"] for p in world.after(4).values()} == {"wait"}
    world.memory, world.bridge = True, dict(UP)
    assert {p["state"] for p in world.after(10).values()} == {"ok"} and world.told == []


def test_memory_that_stays_away_is_told_once(world, caplog):
    world.after()
    world.memory = False
    memory = world.after(30)["memory"]
    assert memory["state"] == "out" and "can't use what it remembers" in memory["help"]
    assert "restart FreeHand" in memory["help"]
    assert world.told == [("owner", "FreeHand's memory isn't working")]
    assert caplog.text.count("Memory has been out since") == 1  # in the problem log too
    world.memory = True
    assert world.after()["memory"]["state"] == "ok" and "Memory is working again" in caplog.text


def test_memory_thats_too_slow_to_use_is_told_too(world, monkeypatch):
    world.after()
    monkeypatch.setattr(long_memory, "_gave_up", 2)
    memory = world.after(10)["memory"]
    assert memory["state"] == "out" and "answers without it" in memory["help"]
    assert world.told == [("owner", "FreeHand's memory is too slow")]
    monkeypatch.setattr(long_memory, "_gave_up", 0)
    assert world.after()["memory"]["state"] == "ok"


def test_one_that_comes_and_goes_doesnt_nag(world):
    for _ in range(5):
        world.bridge = dict(UP)
        world.after(2)
        world.bridge = dict(LOST)
        assert world.after(10)["whatsapp"]["state"] == "out"  # the page still says so
    assert len(world.told) == 1
    world.time += health.TELL_AGAIN_AFTER
    world.bridge = dict(UP)
    world.after()
    world.bridge = dict(LOST)
    world.after(10)
    assert len(world.told) == 2


def test_whatsapp_nobody_connected_is_never_mentioned(world):
    for bridge in (LOST, STOPPED):
        world.bridge = dict(bridge)
        assert "whatsapp" not in world.after(10)
    assert world.told == []


def test_a_lost_link_is_noticed_even_after_a_restart(world):
    world.after()
    health.forget()  # FreeHand starts again, and WhatsApp has forgotten it meanwhile
    world.bridge = dict(LOST)
    lost = world.after(10)["whatsapp"]
    assert lost["state"] == "out" and "Linked devices" in lost["help"]
    world.bridge = dict(STOPPED)
    assert "has stopped" in world.after()["whatsapp"]["help"]


def test_switched_off_on_purpose_is_left_alone(world, monkeypatch):
    world.after()
    world.bridge = dict(OFF)
    monkeypatch.setattr(long_memory, "enabled", lambda: False)
    assert world.after(10) == {} and world.told == []


def test_a_freehand_without_a_memory_service_isnt_told_off(world, monkeypatch):
    monkeypatch.delenv("FREEHAND_HINDSIGHT_URL")
    monkeypatch.setattr(long_memory, "_settings", lambda: {})
    world.memory = False
    assert "memory" not in world.after(10)


def test_a_hosted_owner_is_sent_to_the_host(world, monkeypatch):
    from core import backups
    monkeypatch.setattr(backups, "hosted", lambda: True)
    world.memory = False
    memory = world.after(10)["memory"]
    assert "whoever hosts" in memory["help"] and "computer" not in memory["help"]


def test_one_check_going_wrong_doesnt_stop_the_other(world, monkeypatch, caplog):
    def broken():
        raise RuntimeError("no")
    monkeypatch.setattr(long_memory, "status", broken)
    assert world.after()["whatsapp"]["state"] == "ok" and "couldn't check on memory" in caplog.text
    (database.VAULT_DIR / "health.json").write_text("not json")
    assert world.after()["whatsapp"]["state"] == "ok"


def test_the_page_is_told_and_only_the_owners(world):
    s = agent_config._load_settings()
    s["people"] = [{"id": "thandi", "name": "Thandi", "role": "member"}]
    agent_config._save_settings(s)
    web = TestClient(app)
    r = web.get("/api/health/parts", headers={"X-API-Key": get_or_create_api_key()})  # before the first look
    assert [p["id"] for p in r.json()["parts"]] == ["memory", "whatsapp"]
    assert web.get("/api/health/parts", headers={SESSION_HEADER: sessions.start("thandi")}).status_code == 403
    assert web.get("/api/health/parts").status_code == 401


def test_it_looks_every_minute():
    from core import scheduler
    import inspect
    source = inspect.getsource(scheduler.get_scheduler)
    assert "_check_health,\n            IntervalTrigger(minutes=1)" in source.replace("\r\n", "\n")
