"""FreeHand keeps how it was before an update, however it was updated
(core/backups.py, before_update and finish_update_copy)."""
import json
import os
import shutil
import sqlite3
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

import server
from core import agent_config, backups, database, long_memory, notices


@pytest.fixture
def running(monkeypatch):
    """The version that's starting; a FreeHand with something in it."""
    version = ["0.1.50"]
    monkeypatch.setattr(backups, "_version", lambda: version[0])
    monkeypatch.setattr(backups, "hosted", lambda: False)
    monkeypatch.setattr(long_memory, "export_bank", lambda to: "none")
    monkeypatch.setattr(long_memory, "status", lambda: {"enabled": False, "reachable": False})
    v = agent_config.VAULT_DIR
    database.init_db().close()
    (v / "settings.json").write_text(json.dumps({"colour": "blue"}))
    (v / "encryption.key").write_bytes(b"secret")
    (v / "people").mkdir()
    (v / "people" / "letter.md").write_text("Dear Zoë", encoding="utf-8")
    return version


def vault():
    return agent_config.VAULT_DIR


def kept():
    return sorted((vault() / backups.FOLDER).glob("*-before-update.zip"))


def the_new_version_changes_things():
    conn = sqlite3.connect(vault() / "agent.db")
    conn.execute("CREATE TABLE made_by_the_new_version (x)")
    conn.commit()
    conn.close()
    (vault() / "settings.json").write_text("{}")
    (vault() / "new.json").write_text("{}")


def tables(path):
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()


def age(path, seconds):
    os.utime(path, (time.time() - seconds,) * 2)


def test_an_update_keeps_how_it_was_and_it_can_be_put_back(running):
    backups.before_update()
    assert backups.finish_update_copy()  # the first start that knows about this counts as an update
    age(kept()[0], 7200)
    assert backups.before_update() is False  # the same version again
    running[0] = "0.1.51"
    assert backups.before_update() is True
    the_new_version_changes_things()
    made = backups.finish_update_copy()
    assert not (vault() / backups.FOLDER / "update").exists()  # no second copy of the keys lies about
    with zipfile.ZipFile(made) as z:
        about = json.loads(z.read("manifest.json"))
        names = set(z.namelist())
        assert json.loads(z.read("vault/settings.json")) == {"colour": "blue"}
    assert about["app"] == "0.1.50" and about["kind"] == "before-update"
    assert {"vault/people/letter.md", "vault/encryption.key"} <= names
    assert not names & {"vault/new.json", "vault/" + backups.PLAN}
    assert [b["kind"] for b in backups.overview()["kept"]] == ["before-update"] * 2

    backups.stage(made, backups.check(made))
    backups.finish_restore()
    assert "made_by_the_new_version" not in tables(vault() / "agent.db")
    assert json.loads((vault() / "settings.json").read_text())["colour"] == "blue"
    assert (vault() / "people" / "letter.md").read_text(encoding="utf-8") == "Dear Zoë"
    assert backups.before_update() is False  # putting one back isn't an update


def test_what_the_database_has_not_written_down_yet_is_in_it(running):
    conn = sqlite3.connect(vault() / "agent.db")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE in_the_wal (x)")
        conn.commit()
        assert backups.before_update()
        assert "in_the_wal" in tables(vault() / backups.FOLDER / "update" / "agent.db")
    finally:
        conn.close()


def test_a_new_freehand_has_nothing_to_keep(running):
    for path in vault().glob("agent.db*"):
        path.unlink()
    assert backups.before_update() is False
    assert backups._state()["version"] == "0.1.50"  # so its next update is noticed


def test_update_now_has_just_made_one(running):
    daily = backups._keep(backups.make("daily"), "daily")
    assert backups.before_update() is False and backups._state()["version"] == "0.1.50"
    running[0] = "0.1.51"
    age(daily, backups.RECENT + 60)
    assert backups.before_update() is True


@pytest.mark.parametrize("ahead, copied", [(2, False), (3600, True)])
def test_a_backup_a_moment_ahead_of_the_clock_is_new(running, ahead, copied):
    """Windows can date a new file just after time.time(). An hour ahead means
    the clock was changed, so that file's age says nothing."""
    age(backups._keep(backups.make("daily"), "daily"), -ahead)
    assert backups.before_update() is copied


def test_cut_off_partway_the_next_start_carries_on(running, monkeypatch):
    def stop(*a):
        raise KeyboardInterrupt
    real = backups._copy_database
    monkeypatch.setattr(backups, "_copy_database", stop)
    with pytest.raises(KeyboardInterrupt):
        backups.before_update()
    assert backups.finish_update_copy() is None  # half a copy is never used
    monkeypatch.setattr(backups, "_copy_database", real)
    backups._save_state(version="0.1.49")  # power cut: it was never written down
    assert backups.before_update() is True
    the_new_version_changes_things()
    assert backups.before_update() is False  # the next start, before the backup was made
    with zipfile.ZipFile(backups.finish_update_copy()) as z:
        assert json.loads(z.read("vault/settings.json")) == {"colour": "blue"}


def test_no_room_means_a_word_to_the_owner_and_freehand_still_starts(running, monkeypatch):
    usage = shutil.disk_usage(vault())
    monkeypatch.setattr(backups.shutil, "disk_usage", lambda p: usage._replace(free=1000))
    assert backups.before_update() is False
    assert "isn't enough room" in notices.unseen("owner")[0]["text"]
    assert not (vault() / backups.FOLDER / "update").exists()


def test_a_backup_that_cant_be_made_is_said_once_and_tried_again(running, monkeypatch):
    backups.before_update()
    real = backups.make
    monkeypatch.setattr(backups, "make", lambda *a, **k: (_ for _ in ()).throw(backups.BackupError("The disk is full.")))
    assert backups.finish_update_copy() is None and backups.finish_update_copy() is None
    assert len(notices.unseen("owner")) == 1
    monkeypatch.setattr(backups, "make", real)
    assert backups.finish_update_copy()


def test_it_waits_for_memory_but_not_for_ever(running, monkeypatch):
    answers = [False, False, True]
    monkeypatch.setattr(long_memory, "status", lambda: {"enabled": True, "reachable": answers.pop(0) if answers else False})
    backups.before_update()
    assert backups.finish_update_copy(wait=0) and answers == []
    running[0] = "0.1.51"
    age(kept()[0], 7200)
    backups.before_update()
    assert backups.finish_update_copy(tries=2, wait=0)


def test_only_the_last_three_are_kept(running):
    for n in range(5):
        running[0] = f"0.2.{n}"
        for path in kept():
            age(path, 7200)
        assert backups.before_update()
        backups.finish_update_copy()
    assert len(kept()) == backups.KEEP_BEFORE


def test_a_hosted_freehand_is_backed_up_by_its_host(running, monkeypatch):
    monkeypatch.setattr(backups, "hosted", lambda: True)
    assert backups.before_update() is False and not (vault() / backups.FOLDER).exists()


def test_freehand_does_it_before_it_touches_the_database(running, monkeypatch):
    order = []
    real = database.init_db
    monkeypatch.setattr(backups, "before_update", lambda: order.append("copy"))
    monkeypatch.setattr(database, "init_db", lambda: order.append("database") or real())
    monkeypatch.setattr(server, "get_scheduler", lambda: None)
    monkeypatch.setenv("FREEHAND_TELEGRAM_POLLING", "0")
    with TestClient(server.app):
        pass
    assert order[:2] == ["copy", "database"]
