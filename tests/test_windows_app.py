"""Telling the owner their Windows app is too old (core/windows_app.py)."""
import hashlib
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import server
from core import backups, database, new_version, windows_app
from core import sessions

ROOT = Path(__file__).resolve().parent.parent
FROM_APP = {"X-FreeHand-App": hashlib.sha256(b"freehand-app:made-by-the-installer").hexdigest()}
WSL = "Linux version 6.6.87.2-microsoft-standard-WSL2 (root@x) #1 SMP"
BY_THE_APP = "761 751 8:32 /opt/freehand/vault /app/vault rw,relatime - ext4 /dev/sdc rw\n"
DOCKER_DESKTOP = "761 751 0:66 /Users/x/My\\040Project/vault /app/vault rw,noatime - 9p C:\\134 rw\n"


@pytest.fixture
def world(monkeypatch):
    files = {"/proc/version": WSL, "/proc/self/mountinfo": "1 2 0:1 / / rw - overlay overlay rw\n" + BY_THE_APP}
    now = [windows_app._started + windows_app.GIVE_IT + 1]
    monkeypatch.setattr(windows_app, "_read", lambda path: files.get(path, ""))
    monkeypatch.setattr(windows_app.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(backups, "hosted", lambda: False)
    monkeypatch.setenv("FREEHAND_LLM_PROXY_TOKEN", "made-by-the-installer")
    monkeypatch.delenv("FREEHAND_UPDATE_CHECK", raising=False)
    server._save_settings_for_auth({"api_key": "the-key"})
    return files, now


def asks(**headers):
    r = TestClient(server.app).get("/api/windows-app/update", headers={**FROM_APP, **headers})
    assert r.status_code == 200


def page():
    return TestClient(server.app, headers={"X-API-Key": "the-key"}).get("/api/windows-app").json()


def test_an_app_that_never_asks_is_too_old(world):
    said = page()
    assert said["download"].endswith("/helper-latest/FreeHand.exe") and said["for"] == windows_app.OLDEST_FINE
    steps = " ".join(said["steps"])
    assert "choose Quit" in steps and "Don't choose Uninstall" in steps and "Windows+B" in steps


def test_the_new_app_ends_it_even_when_closed_later(world):
    assert page()
    asks()  # 0.6.2 and 0.6.3 don't say their version
    assert page() == {}
    world[1][0] += 30 * 24 * 3600  # closed since, and FreeHand restarted: still known
    assert page() == {} and windows_app.last_seen() == {"version": "0.6.2", "store": False}


def test_it_gets_time_to_ask_first(world):
    world[1][0] = windows_app._started + 60
    assert page() == {}


def test_a_later_need_for_a_newer_app(world, monkeypatch):
    asks(**{"X-FreeHand-App-Version": "0.6.9", "X-FreeHand-App-Store": "0"})
    monkeypatch.setattr(windows_app, "OLDEST_FINE", "0.6.10")  # as numbers, not as text
    assert page()["for"] == "0.6.10"
    asks(**{"X-FreeHand-App-Version": "0.6.9", "X-FreeHand-App-Store": "1"})
    said = page()
    assert "Microsoft Store" in said["steps"][0] and said["download"] == ""
    asks(**{"X-FreeHand-App-Version": "0.6.10", "X-FreeHand-App-Store": "1"})
    assert page() == {}


def test_only_a_freehand_the_app_installed(world, monkeypatch):
    files, _ = world
    files["/proc/self/mountinfo"] = DOCKER_DESKTOP
    assert page() == {}
    files.update({"/proc/self/mountinfo": BY_THE_APP, "/proc/version": "Linux version 6.8.0-generic (Ubuntu)"})
    assert page() == {}
    files["/proc/version"] = WSL
    assert page()
    monkeypatch.setattr(backups, "hosted", lambda: True)
    assert page() == {}
    monkeypatch.setattr(backups, "hosted", lambda: False)
    monkeypatch.setenv("FREEHAND_UPDATE_CHECK", "off")
    assert page() == {}


def test_odd_versions_and_a_damaged_file_do_no_harm(world):
    asks(**{"X-FreeHand-App-Version": "<b>9</b>"})
    assert windows_app.last_seen()["version"] == "0.6.2"
    (database.VAULT_DIR / "windows-app.json").write_text("[1]")
    assert windows_app.last_seen() == {} and page()


def test_a_stranger_cant_say_the_app_is_new(world):
    TestClient(server.app).get("/api/windows-app/update", headers={"X-FreeHand-App-Version": "9.9.9"})
    assert windows_app.last_seen() == {}


def test_only_the_owner_is_told(world):
    s = server._load_settings_for_auth() if hasattr(server, "_load_settings_for_auth") else {"api_key": "the-key"}
    s["people"] = [{"id": "thandi", "name": "Thandi", "role": "member"}]
    server._save_settings_for_auth(s)
    web = TestClient(server.app)
    assert web.get("/api/windows-app").status_code == 401
    assert web.get("/api/windows-app", headers={server.SESSION_HEADER: sessions.start("thandi")}).status_code == 403


def test_the_app_says_its_version_and_one_that_new_exists():
    engine = (ROOT / "helper" / "windows" / "Engine.cs").read_text(encoding="utf-8")
    assert f'"{windows_app.VERSION_HEADER}"' in engine and f'"{windows_app.STORE_HEADER}"' in engine
    app = (ROOT / "helper" / "windows" / "FreeHandHelper.cs").read_text(encoding="utf-8")
    newest = re.search(r'AssemblyVersion\("(\d+\.\d+\.\d+)\.0"\)', app).group(1)
    assert windows_app._number(windows_app.OLDEST_FINE) <= windows_app._number(newest)
    assert new_version.parse(windows_app.OLDEST_FINE)
