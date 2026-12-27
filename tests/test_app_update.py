"""The Update now button (core/app_update.py): the page leaves a note, the
Windows app by the clock does the update and says how it goes (Dec 2026)."""
import hashlib
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server
from core import app_update, backups, new_version

ROOT = Path(__file__).resolve().parent.parent
ENGINE = (ROOT / "helper" / "windows" / "Engine.cs").read_text(encoding="utf-8")
APP = (ROOT / "helper" / "windows" / "FreeHandHelper.cs").read_text(encoding="utf-8")
SETUP = (ROOT / "helper" / "windows" / "Setup.cs").read_text(encoding="utf-8")
SECRET = "made-by-the-installer"
FROM_APP = {"X-FreeHand-App": hashlib.sha256(f"freehand-app:{SECRET}".encode()).hexdigest()}


@pytest.fixture
def clock(monkeypatch):
    now = [5000.0]

    class Time:
        monotonic = staticmethod(lambda: now[0])
        sleep = staticmethod(lambda s: time.sleep(0.01))
    monkeypatch.setattr(app_update, "time", Time)
    return now


@pytest.fixture
def backup(monkeypatch):
    """A pretend backup: its state is what the test says."""
    job = {"id": "b1", "state": "done", "message": "Backed up."}
    monkeypatch.setattr(backups, "start_daily_now", lambda: dict(job))
    monkeypatch.setattr(backups, "public_job", lambda: dict(job))
    monkeypatch.setattr(backups, "hosted", lambda: False)
    return job


@pytest.fixture
def page(monkeypatch, clock, backup):
    monkeypatch.setenv("FREEHAND_LLM_PROXY_TOKEN", SECRET)
    monkeypatch.setattr(app_update, "_seen", {"at": 0.0})
    monkeypatch.setattr(app_update, "_job", {})
    server._save_settings_for_auth({"api_key": "the-key"})
    return TestClient(server.app, headers={"X-API-Key": "the-key"})


APP_URL = "/api/windows-app/update"


def ask():
    return TestClient(server.app).get(APP_URL, headers=FROM_APP).json()["update"]


def tell(update, state, message):
    return TestClient(server.app).post(APP_URL, headers=FROM_APP,
                                       json={"update": update, "state": state, "message": message}).json()["ok"]


def until(page, state):
    for _ in range(200):
        now = page.get("/api/update-now").json()
        if now["state"] == state:
            return now
        time.sleep(0.01)
    raise AssertionError(now)


def test_from_the_button_to_the_app_and_back(page):
    assert ask() == ""  # nobody pressed it
    assert page.post("/api/update-now").status_code == 200
    until(page, "waiting")
    update = ask()
    assert len(update) == 32
    assert tell(update, "working", "10%: Downloading the newest FreeHand...")
    now = page.get("/api/update-now").json()
    assert now == {"state": "working", "message": "10%: Downloading the newest FreeHand...", "running": server.APP_VERSION}
    assert ask() == ""  # asked for once
    assert tell(update, "failed", "Check the internet connection")
    assert page.get("/api/update-now").json()["state"] == "failed"
    assert page.post("/api/update-now").status_code == 200  # and it can be tried again


def test_without_the_app_the_page_says_where_to_find_it(page, clock):
    r = page.post("/api/update-now")
    assert r.status_code == 409 and "by the clock" in r.json()["detail"]
    ask()
    clock[0] += app_update.HERE_FOR + 1  # closed since
    assert page.post("/api/update-now").status_code == 409


def test_no_backup_means_no_update(page, backup):
    ask()
    backup.update(state="failed", message="There isn't enough room.")
    page.post("/api/update-now")
    now = until(page, "failed")
    assert "wasn't updated" in now["message"] and "enough room" in now["message"]
    assert ask() == ""


def test_an_app_that_goes_quiet_is_said(page, clock):
    ask()
    page.post("/api/update-now")
    until(page, "waiting")
    clock[0] += app_update.PICK_UP_WITHIN + 1
    assert "nothing was changed" in page.get("/api/update-now").json()["message"]
    assert ask() == ""  # too late: it doesn't start by surprise
    page.post("/api/update-now")
    until(page, "waiting")
    tell(ask(), "working", "10%")
    clock[0] += app_update.QUIET_FOR + 1
    assert page.get("/api/update-now").json()["state"] == "failed"


def test_a_failure_still_arrives_after_a_restart(page):
    assert not tell("a" * 32, "working", "80%")
    assert tell("a" * 32, "failed", "FreeHand didn't restart")
    assert page.get("/api/update-now").json()["message"] == "FreeHand didn't restart"


def test_only_the_app_that_installed_it_may_ask(page, monkeypatch):
    stranger = TestClient(server.app)
    for headers in ({}, {"X-FreeHand-App": ""}, {"X-FreeHand-App": SECRET}, {"X-API-Key": "the-key"}):
        assert stranger.get(APP_URL, headers=headers).status_code == 401
        assert stranger.post(APP_URL, headers=headers, json={}).status_code == 401
    assert not app_update.app_here()
    monkeypatch.setattr(backups, "hosted", lambda: True)
    assert stranger.get(APP_URL, headers=FROM_APP).status_code == 401
    monkeypatch.setattr(backups, "hosted", lambda: False)
    monkeypatch.delenv("FREEHAND_LLM_PROXY_TOKEN")
    empty = {"X-FreeHand-App": hashlib.sha256(b"freehand-app:").hexdigest()}
    assert stranger.get(APP_URL, headers=empty).status_code == 401


def test_only_the_owner_has_the_button(page):
    assert TestClient(server.app).post("/api/update-now").status_code == 401
    assert ("POST", "/api/update-now") not in server.MEMBER_ROUTES


def test_the_page_learns_whether_the_app_is_there(page, monkeypatch):
    async def newer(mine):
        return {"version": "9.9.9", "how": "how", "page": "p"}
    monkeypatch.setattr(new_version, "check", newer)
    assert page.get("/api/new-version").json()["can_update"] is False
    ask()
    assert page.get("/api/new-version").json() == {"version": "9.9.9", "how": "how", "page": "p",
                                                   "can_update": True, "updating": False}


# ── The app's side (read, as it only builds on Windows) ──────────────

def test_the_app_and_freehand_agree():
    assert '"/api/windows-app/update"' in ENGINE and '"X-FreeHand-App"' in ENGINE and '"freehand-app:" + secret' in ENGINE
    asked = APP[APP.index("void UpdateFromPage("):APP.index("void ShareFoldersLocal()")]
    assert "Engine.Update(" in asked and '"failed"' in asked
    assert "Engine.InPlainWords(ex.Message)" in asked  # not a long technical code
    assert "WorkForm" not in asked  # no window takes the keyboard


def test_a_newer_app_is_the_one_windows_starts():
    start = SETUP[SETUP.index("public static void StartThisOneWithWindows()"):]
    assert start.index('GetValue("FreeHand") == null) return;') < start.index("StartWithWindows(true);")
    assert "SetupForm.StartThisOneWithWindows();" in APP
