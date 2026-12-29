"""The Backups page (core/backups.py): making a backup, locking it, and
putting it back without losing anything or letting anyone back in."""
import json
import os
import re
import sqlite3
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core import agent_config, backups, database, long_memory, notices, people, scheduler, sessions

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "four words in Zoë"


@pytest.fixture
def vault(monkeypatch):
    """A FreeHand with something in it, and no memory service."""
    monkeypatch.setattr(long_memory, "export_bank", lambda to: "none")
    monkeypatch.setattr(backups, "_version", lambda: "0.1.48")
    backups._job.clear()
    v = agent_config.VAULT_DIR
    database.init_db().close()
    (v / "settings.json").write_text(json.dumps({"api_key": "old-key", "colour": "blue"}))
    (v / "encryption.key").write_bytes(b"secret")
    (v / "team").mkdir()
    (v / "team" / "Zoë.json").write_text("{}", encoding="utf-8")
    write(v, "before")
    return v


def write(v, text):
    conn = sqlite3.connect(v / "agent.db")
    conn.execute("CREATE TABLE IF NOT EXISTS mark (t TEXT)")
    conn.execute("DELETE FROM mark")
    conn.execute("INSERT INTO mark VALUES (?)", (text,))
    conn.commit()
    conn.close()


def mark(v):
    conn = sqlite3.connect(v / "agent.db")
    try:
        return conn.execute("SELECT t FROM mark").fetchone()[0]
    finally:
        conn.close()


def wait():
    for _ in range(600):
        if backups._job.get("state") != "working" and not backups._busy.locked():
            return dict(backups._job)
        time.sleep(0.05)
    raise AssertionError("still working")


def restore(name):
    backups.start_restore(name=name)
    job = wait()
    assert job["state"] == "waiting", job
    backups.finish_restore()


def test_a_backup_and_back_again(vault):
    kept = backups._keep(backups.make("daily"), "daily")
    write(vault, "after")
    (vault / "since.txt").write_text("new")
    (vault / "team" / "Zoë.json").unlink()
    restore(kept.name)
    assert mark(vault) == "before"
    assert not (vault / "since.txt").exists()
    assert (vault / "team" / "Zoë.json").read_text(encoding="utf-8") == "{}"
    assert (vault / "encryption.key").read_bytes() == b"secret"
    assert backups._state()["restored"]["ok"] is True
    assert not (vault / backups.FOLDER / "restore").exists()
    # And what it had just before can be put back too.
    undo = next((vault / backups.FOLDER).glob("*-before-restore.zip"))
    restore(undo.name)
    assert mark(vault) == "after" and (vault / "since.txt").read_text() == "new"


def test_a_database_in_use_is_copied_whole(vault):
    conn = sqlite3.connect(vault / "agent.db")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("INSERT INTO mark VALUES ('only in the wal')")
    conn.commit()
    made = backups.make("daily")
    with zipfile.ZipFile(made) as z:
        assert not [n for n in z.namelist() if n.endswith(("-wal", "-shm"))]
        (vault / "copy.db").write_bytes(z.read("vault/agent.db"))
    conn.close()
    copy = sqlite3.connect(vault / "copy.db")
    assert ("only in the wal",) in copy.execute("SELECT t FROM mark").fetchall()
    copy.close()


def test_backups_are_not_inside_backups(vault):
    backups._keep(backups.make("daily"), "daily")
    with zipfile.ZipFile(backups.make("daily")) as z:
        assert not [n for n in z.namelist() if backups.FOLDER in n]


def test_who_may_come_in_stays_as_it_is_now(vault):
    """A phone signed out, a computer removed or a key changed since the
    backup mustn't work again after it."""
    stolen = sessions.start("owner", "A stolen phone")
    (vault / "helpers.json").write_text(json.dumps({"devices": [{"id": "stolen"}]}))
    kept = backups._keep(backups.make("daily"), "daily")
    conn = sqlite3.connect(vault / "agent.db")
    conn.execute("DELETE FROM person_sessions")
    conn.commit()
    conn.close()
    mine = sessions.start("owner", "This computer")
    (vault / "helpers.json").write_text(json.dumps({"devices": [{"id": "mine"}]}))
    (vault / "settings.json").write_text(json.dumps({"api_key": "new-key", "colour": "red"}))
    restore(kept.name)
    assert [d["device"] for d in sessions.devices("owner")] == ["This computer"]
    assert sessions.person_for(mine) == "owner" and sessions.person_for(stolen) is None
    assert json.loads((vault / "helpers.json").read_text())["devices"][0]["id"] == "mine"
    assert json.loads((vault / "settings.json").read_text()) == {"api_key": "new-key", "colour": "blue"}


def test_nothing_is_done_twice_afterwards(vault):
    past = datetime.now(timezone.utc) - timedelta(days=2)
    once = scheduler.create_task("Send the letter", "", run_at=past)["id"]
    daily = scheduler.create_task("News", "0 7 * * *")["id"]
    later = scheduler.create_task("Later", "", run_at=datetime.now(timezone.utc) + timedelta(days=2))["id"]
    conn = sqlite3.connect(vault / "agent.db")
    conn.execute("UPDATE tasks SET next_run = ? WHERE id = ?", (scheduler._iso_utc(past), daily))
    conn.execute("INSERT INTO approvals (action_type, description, payload, status) VALUES ('x', 'x', '{}', 'pending')")
    conn.commit()
    conn.close()
    restore(backups._keep(backups.make("daily"), "daily").name)
    backups.after_restore()
    conn = sqlite3.connect(vault / "agent.db")
    tasks = {r[0]: r[1:] for r in conn.execute("SELECT id, status, next_run FROM tasks")}
    assert conn.execute("SELECT count(*) FROM approvals WHERE status = 'pending'").fetchone()[0] == 0
    conn.close()
    assert tasks[once][0] == "paused" and tasks[later][0] == "pending"
    assert tasks[daily][0] == "pending" and tasks[daily][1] > scheduler._iso_utc(datetime.now(timezone.utc))
    told = notices.unseen("owner")
    assert len(told) == 1 and "1 one-time job from before now is paused" in told[0]["text"]
    backups.after_restore()                 # the next start says nothing more
    assert len(notices.unseen("owner")) == 1


@pytest.mark.parametrize("after", range(1, 20))
def test_cut_off_at_any_moment_it_carries_on(vault, monkeypatch, after):
    """The power goes after each file is moved in turn. The next start
    finishes, and nothing is mixed or lost."""
    kept = backups._keep(backups.make("daily"), "daily")
    write(vault, "after")
    (vault / "since.txt").write_text("new")
    backups.stage(kept, backups.check(kept))
    real, left = os.replace, [after]

    class PowerCut(BaseException):
        pass

    def replace(a, b):
        if left[0] == 0:
            raise PowerCut
        left[0] -= 1
        real(a, b)
    monkeypatch.setattr(backups.os, "replace", replace)
    try:
        backups.finish_restore()
    except PowerCut:
        pass
    monkeypatch.setattr(backups.os, "replace", real)
    backups.finish_restore()
    assert mark(vault) == "before" and not (vault / "since.txt").exists()
    assert (vault / "team" / "Zoë.json").exists() and (vault / "encryption.key").exists()


@pytest.mark.parametrize("name", ["settings.json", "agent.db"])
@pytest.mark.parametrize("way", ["out", "in"])
def test_if_it_cannot_be_done_the_old_files_return(vault, monkeypatch, name, way):
    kept = backups._keep(backups.make("daily"), "daily")
    write(vault, "after")
    backups.stage(kept, backups.check(kept))
    real = os.replace
    place = vault / backups.FOLDER / "restore"
    stuck = (vault if way == "out" else place / "new") / name

    def replace(a, b):
        if Path(a) == stuck:
            raise PermissionError("in use")
        real(a, b)
    monkeypatch.setattr(backups.os, "replace", replace)
    backups.finish_restore()
    assert mark(vault) == "after"
    assert json.loads((vault / "settings.json").read_text())["api_key"] == "old-key"
    assert backups._state()["restored"]["ok"] is False
    backups.after_restore()
    assert "everything is as it was before" in notices.unseen("owner")[0]["text"]


# ── The locked file ──────────────────────────────────────────────────

@pytest.mark.parametrize("size", [0, 1, backups.PIECE - 1, backups.PIECE, backups.PIECE + 1, 3 * backups.PIECE])
def test_locking_and_opening(tmp_path, size):
    plain = os.urandom(size)
    (tmp_path / "a").write_bytes(plain)
    backups.lock(tmp_path / "a", tmp_path / "b", PASSWORD)
    if size > 100:
        assert plain[:100] not in (tmp_path / "b").read_bytes()
    backups.unlock(tmp_path / "b", tmp_path / "c", PASSWORD)
    assert (tmp_path / "c").read_bytes() == plain
    with pytest.raises(backups.BackupError, match="password doesn't open"):
        backups.unlock(tmp_path / "b", tmp_path / "c", PASSWORD + "!")


def test_the_same_password_from_another_keyboard_opens_it(tmp_path):
    import unicodedata
    (tmp_path / "a").write_bytes(b"x")
    backups.lock(tmp_path / "a", tmp_path / "b", unicodedata.normalize("NFD", PASSWORD))
    backups.unlock(tmp_path / "b", tmp_path / "c", unicodedata.normalize("NFC", PASSWORD))


def test_a_changed_or_shortened_file_is_refused(tmp_path):
    (tmp_path / "a").write_bytes(os.urandom(3 * backups.PIECE))
    backups.lock(tmp_path / "a", tmp_path / "b", PASSWORD)
    whole = (tmp_path / "b").read_bytes()
    head, piece = len(backups.MAGIC) + 16, backups.PIECE + 16
    pieces = [whole[head + i * piece:head + (i + 1) * piece] for i in range(3)]
    flipped = bytearray(whole)
    flipped[-1] ^= 1
    for bad in (bytes(flipped), whole[:-5], whole[:head] + b"".join(pieces[:2]),
                whole[:head] + pieces[0] + pieces[2] + pieces[1]):
        (tmp_path / "b").write_bytes(bad)
        with pytest.raises(backups.BackupError, match="damaged or cut short"):
            backups.unlock(tmp_path / "b", tmp_path / "c", PASSWORD)
    (tmp_path / "b").write_bytes(b"PK something else")
    with pytest.raises(backups.BackupError, match="isn't a FreeHand backup"):
        backups.unlock(tmp_path / "b", tmp_path / "c", PASSWORD)


def crafted(path, files, **manifest):
    import hashlib
    about = {"format": 1, "app": "0.1.48", "made": "", "memories": "none",
             "sha256": {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}, **manifest}
    with zipfile.ZipFile(path, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
        z.writestr("manifest.json", json.dumps(about))
    return path


@pytest.mark.parametrize("name", ["vault/../../evil", "/etc/passwd", "evil", "vault/.backups/restore/plan.json",
                                  "vault/a\\..\\..\\b", "vault/C:evil", "vault//x"])
def test_a_file_that_would_land_outside_the_vault_is_refused(vault, tmp_path, name):
    with pytest.raises(backups.BackupError):
        backups.check(crafted(tmp_path / "x.zip", {name: b"x"}))


def test_newer_incomplete_and_damaged_backups_are_refused(vault, tmp_path):
    ok = {"vault/a": b"x"}
    backups.check(crafted(tmp_path / "x.zip", ok))
    for change, words in ((dict(app="0.2.0"), "newer FreeHand"), (dict(format=2), "newer FreeHand"),
                          (dict(sha256={}), "isn't complete"), (dict(sha256={"vault/a": "0"}), "damaged")):
        with pytest.raises(backups.BackupError, match=words):
            backups.check(crafted(tmp_path / "x.zip", ok, **change))
    (tmp_path / "x.zip").write_bytes(b"nonsense")
    with pytest.raises(backups.BackupError, match="damaged"):
        backups.check(tmp_path / "x.zip")


def test_a_damaged_database_changes_nothing(vault):
    broken = crafted(vault / backups.FOLDER / "2026-12-20-020000-daily.zip" if backups._tmp() else None,
                     {"vault/agent.db": backups.SQLITE + b"rubbish" * 500})
    backups.start_restore(name=broken.name)
    job = wait()
    assert job["state"] == "failed" and "database" in job["message"]
    backups.finish_restore()
    assert mark(vault) == "before"


# ── Every day ────────────────────────────────────────────────────────

def test_once_a_day_and_a_week_is_kept(vault):
    tz = scheduler.local_tz()
    day = datetime.now(tz).replace(hour=1, minute=0)
    assert backups.daily(day) is False                      # too early
    assert backups.daily(day.replace(hour=9)) is True
    assert backups.daily(day.replace(hour=10)) is False     # today's is there
    for i in range(1, 12):
        (vault / backups.FOLDER / f"2025-01-{i:02d}-020000-daily.zip").write_bytes(b"")
    mine = vault / backups.FOLDER / "my own copy-daily.zip"
    mine.write_bytes(b"")
    backups._keep(backups.make("daily"), "daily")
    names = [p.name for p in (vault / backups.FOLDER).glob("*-daily.zip")]
    assert len(names) == backups.KEEP_DAILY + 1 and mine.exists()
    assert "2025-01-11-020000-daily.zip" in names and "2025-01-01-020000-daily.zip" not in names
    backups.set_daily(False)
    assert backups.daily(day.replace(hour=9) + timedelta(days=1)) is False


def test_a_backup_that_does_not_work_is_said_once(vault, monkeypatch):
    monkeypatch.setattr(backups, "SPARE_BYTES", 10 ** 18)
    day = datetime.now(scheduler.local_tz()).replace(hour=9)
    assert backups.daily(day) is False and backups.daily(day) is False
    told = notices.unseen("owner")
    assert len(told) == 1 and "isn't enough room" in told[0]["text"]
    assert "isn't enough room" in backups.overview()["problem"]
    monkeypatch.setattr(backups, "SPARE_BYTES", 0)
    assert backups.daily(day) is True and backups.overview()["problem"] == ""


def test_the_scheduler_makes_it():
    source = (ROOT / "core" / "scheduler.py").read_text(encoding="utf-8")
    assert 'id="daily_backup"' in source


# ── Memories ─────────────────────────────────────────────────────────

class Hindsight:
    """Enough of a pretend Hindsight for one export."""

    def __init__(self, status="completed"):
        self.calls, self.status = [], status

    def __call__(self, method, path, body=None, timeout=10.0):
        self.calls.append((method, path))
        if path == "/health":
            return 200, {}
        if path.endswith("/transfer/export"):
            return 202, {"operation_id": "op1"}
        if path.endswith("/operations/op1") and method == "GET":
            return 200, {"status": self.status, "result_metadata": {"download_url": "/v1/default/files/download/x"}}
        return 200, {}


def test_an_export_is_never_left_behind_in_memory(tmp_path, monkeypatch):
    import io
    for status, answer in (("completed", "saved"), ("failed", "missing")):
        h = Hindsight(status)
        monkeypatch.setattr(long_memory, "_call", h)
        monkeypatch.setattr(long_memory.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"zip"))
        assert long_memory.export_bank(tmp_path / "m") == answer
        assert h.calls[-1][0] == "DELETE" and h.calls[-1][1].endswith("/operations/op1/delete")


def test_a_backup_without_memories_says_so(vault, monkeypatch):
    monkeypatch.setattr(long_memory, "export_bank", lambda to: "missing")
    backups.start_daily_now()
    assert "aren't in it" in wait()["message"]
    assert backups.overview()["kept"][0]["memories"] == "missing"


def test_memories_go_back_after_the_restart(vault, monkeypatch):
    monkeypatch.setattr(long_memory, "export_bank", lambda to: (Path(to).write_bytes(b"memories"), "saved")[1])
    restore(backups._keep(backups.make("daily"), "daily").name)
    waiting, got = vault / backups.FOLDER / backups.MEMORIES_WAITING, []
    assert (waiting / "owner.zip").read_bytes() == b"memories"
    answers = [False, True]                 # memory starts more slowly than FreeHand

    def bring(path):
        got.append(Path(path).read_bytes())
        return answers.pop(0)
    monkeypatch.setattr(long_memory, "import_bank", bring)
    backups._memories_back(tries=5, wait=0)
    assert got == [b"memories"] * 2 and not waiting.exists()
    assert notices.unseen("owner")[-1]["text"] == "Your memories are back too."


# ── Who may, and the page ────────────────────────────────────────────

@pytest.fixture
def client(vault):
    from server import app
    return TestClient(app, headers={"X-API-Key": "old-key"})


def test_the_whole_way_through_the_page(client, vault):
    assert client.post("/api/backups/file", json={"password": "short"}).status_code == 400
    job = client.post("/api/backups/file", json={"password": PASSWORD}).json()
    wait()
    done = client.get("/api/backups/job").json()
    assert done["state"] == "done" and done["file"].endswith(".fhbackup")
    r = client.get(f"/api/backups/file/{job['id']}")
    assert r.status_code == 200 and r.content.startswith(backups.MAGIC) and b"old-key" not in r.content
    assert client.get("/api/backups").json()["saved"]
    write(vault, "after")
    upload = client.post("/api/backups/upload", content=r.content).json()["upload"]
    client.post("/api/backups/open", json={"upload": upload, "password": "not this one"})
    assert "password doesn't open" in wait()["message"]
    client.post("/api/backups/open", json={"upload": upload, "password": PASSWORD})  # no need to send it again
    opened = wait()
    assert opened["state"] == "done" and mark(vault) == "after"
    client.post("/api/backups/restore", json={"opened": opened["opened"]})
    assert wait()["state"] == "waiting"
    backups.finish_restore()
    assert mark(vault) == "before"


@pytest.mark.parametrize("name", ["../settings.json", "x", "2026-12-20-020000-daily.zip"])
def test_only_a_backup_can_be_put_back(client, name):
    assert client.post("/api/backups/restore", json={"name": name}).status_code == 400
    assert client.post("/api/backups/restore", json={"opened": name}).status_code == 400
    assert client.post("/api/backups/open", json={"upload": name, "password": "x"}).status_code == 400


def test_only_the_owner():
    from server import MEMBER_ROUTES, app
    paths = {(m, r.path) for r in app.routes if getattr(r, "path", "").startswith("/api/backups") for m in r.methods}
    assert len(paths) == 9 and not paths & MEMBER_ROUTES
    anyone = TestClient(app)
    for method, path in paths:
        assert anyone.request(method, path, json={}).status_code == 401, path


def test_a_hosted_freehand_never_hands_its_vault_out(client, monkeypatch):
    monkeypatch.setenv("FREEHAND_BEHIND_PROXY", "caddy")
    assert client.get("/api/backups").json() == {"hosted": True}
    for path, body in (("file", {"password": PASSWORD}), ("now", {}), ("restore", {"name": "x"}), ("open", {}),
                       ("daily", {"on": True}), ("upload", {})):
        assert client.post(f"/api/backups/{path}", json=body).status_code == 403, path
    assert backups.daily(datetime.now(scheduler.local_tz()).replace(hour=9)) is False


def test_freehands_own_tools_cannot_open_backups(vault):
    from core.tools.office import check_read_allowed
    kept = backups._keep(backups.make("daily"), "daily")
    assert check_read_allowed(str(kept)) and check_read_allowed(str(kept.parent))
    assert check_read_allowed(str(vault / "00_Scribble.md")) is None
    assert not people.may_read_vault_file(".backups/x.zip")


def test_the_page_says_what_matters():
    page = (ROOT / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    section = page[page.index('<section id="backups"'):]
    section = re.sub(r"\s+", " ", section[:section.index("</section>")])
    assert "data-owner-only" in section and 'id="bk-status" role="status"' in section
    assert "If you forget the password, nobody can open the file" in section
    assert "documents, keys, workbench projects, and what FreeHand remembers" in section
    for field in re.findall(r'<input [^>]*id="([^"]+)"', section):
        assert f'<label for="{field}"' in section or re.search(rf'<label><input [^>]*id="{field}"', section), field


def test_a_waiting_backup_goes_in_before_anything_reads_the_vault():
    server = (ROOT / "server.py").read_text(encoding="utf-8")
    assert server.index("_backups.finish_restore()") < server.index("from core.database import init_db")
    assert server.index("_backups.after_restore()") < server.index("    get_scheduler()\n")
