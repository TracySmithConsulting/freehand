"""Workbench projects in FreeHand's backups (core/workbench_backup.py and
workbench/ops.py pack_all, put_back_all), through a real workbench service."""
import importlib.util
import io
import json
import os
import shutil
import tarfile
import threading
import zipfile
from pathlib import Path

import pytest

from core import agent_config, backups, database, long_memory, notices, workbench_backup
from core.tools import workbench

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("workbench_service_b", ROOT / "workbench" / "service.py")
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)
ops = service.ops
GB = 1024 ** 3


def a_workbench(monkeypatch, root):
    for name, path in (("ROOT", root), ("PEOPLE", root / "people"), ("PEOPLE_FILE", root / "people.json"),
                       ("TEAM", root / "team"), ("TEAM_FILE", root / "team.json"), ("JOBS_FILE", root / "jobs.json")):
        monkeypatch.setattr(service, name, path)
    root.mkdir()


@pytest.fixture
def box(monkeypatch, tmp_path):
    a_workbench(monkeypatch, tmp_path / "box")
    monkeypatch.setattr(service.Handler, "key", "k")
    server = service.ThreadingHTTPServer(("127.0.0.1", 0), service.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "token").write_text("k")
    monkeypatch.setattr(workbench, "KEY_FILE", tmp_path / "token")
    monkeypatch.setattr(workbench, "URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(long_memory, "export_bank", lambda to: "none")
    monkeypatch.setattr(backups, "_version", lambda: "0.1.52")
    backups._job.clear()
    database.init_db().close()
    write("owner", "bakery", "index.html", "<h1>Buns</h1>")
    write("sam", "songs", "list.txt", "one\n")
    yield tmp_path
    server.shutdown()
    server.server_close()


def op(person, name, **args):
    out = service.handle(person, name, args, GB)
    assert not out.get("error"), out
    return out


def write(person, project, path, content):
    if not (service.person_home(person)[0] / "projects" / project).exists():
        op(person, "create", project=project)
    op(person, "write", project=project, path=path, content=content)


def text(person, project, path):
    return (service.person_home(person)[0] / "projects" / project / path).read_text()


def put_back(path):
    backups.stage(path, backups.check(path))
    backups.finish_restore()
    backups._projects_back(tries=1, wait=0)
    return notices.unseen("owner")[-1]["text"]


def test_everyones_projects_go_to_a_new_computer(box, monkeypatch):
    home = service.person_home("owner")[0]
    (home / "projects" / "bakery" / "node_modules").mkdir()
    (home / "projects" / "bakery" / "node_modules" / "big.js").write_text("x")
    (home / "projects" / "bakery" / ".git" / "refs").mkdir(parents=True)
    op("owner", "plan", project="bakery", steps=[{"step": "Bake", "done": False}])
    made = backups.make("daily")
    about = backups.check(made)
    assert about["projects"] == "saved" and sorted(about["whose"].values()) == ["owner", "sam"]
    assert not list(backups._tmp().glob("*.projects"))

    a_workbench(monkeypatch, box / "new computer")
    assert put_back(made) == "Your workbench projects are back too."
    assert text("owner", "bakery", "index.html") == "<h1>Buns</h1>" and text("sam", "songs", "list.txt") == "one\n"
    home = service.person_home("owner")[0]
    assert (home / "projects" / "bakery" / ".git" / "refs").is_dir()
    assert not (home / "projects" / "bakery" / "node_modules").exists()
    assert (home / ".plans" / "bakery.json").exists()
    assert op("owner", "snapshots", project="bakery")["snapshots"]  # undo still works
    assert backups._state()["restored"]["projects"] == "back"
    assert not (home / ".putting-back").exists() and not (backups._home() / backups.PROJECTS_WAITING).exists()


def test_what_changed_since_goes_in_the_bin_and_newer_ones_stay(box):
    made = backups.make("daily")
    write("owner", "bakery", "index.html", "<h1>Bread</h1>")
    write("owner", "newer", "a.txt", "new")
    said = put_back(made)
    assert said.endswith("1 that had changed since is in the workbench's bin, as you had them.")
    assert text("owner", "bakery", "index.html") == "<h1>Buns</h1>" and text("owner", "newer", "a.txt") == "new"
    assert [b["name"] for b in op("owner", "bin")["bin"]] == ["bakery"]
    assert op("sam", "bin")["bin"] == []  # the same as it was: left alone
    again = op("owner", "restore_project", project="bakery")["project"]
    assert text("owner", again, "index.html") == "<h1>Bread</h1>"


def test_a_deleted_project_comes_back(box):
    made = backups.make("daily")
    home = service.person_home("owner")[0]
    ops._remove(home / "projects" / "bakery")  # only its history is left
    put_back(made)
    assert text("owner", "bakery", "index.html") == "<h1>Buns</h1>"


def test_too_big_or_unreachable_never_stops_the_rest(box, monkeypatch):
    monkeypatch.setattr(backups, "MOST_PROJECTS_KEPT", 100)
    about = backups.check(backups.make("daily"))
    assert about["projects"] == "too big" and "vault/agent.db" in about["sha256"] and not about["whose"]
    assert "A backup file you save can hold more." in backups._left_out(about)
    assert backups.check(backups.make("file"))["projects"] == "saved"
    monkeypatch.setattr(workbench, "URL", "http://127.0.0.1:9")
    monkeypatch.setattr(workbench_backup, "whose", lambda real=workbench_backup.whose: real(tries=2, wait=0))
    about = backups.check(backups.make("daily"))
    assert about["projects"] == "missing" and "couldn't be reached" in backups._left_out(about)
    monkeypatch.setattr(workbench, "KEY_FILE", box / "nothing")
    assert backups.check(backups.make("daily"))["projects"] == "none"


def test_a_pack_that_was_cut_off_isnt_used(box, monkeypatch):
    real = service.pack

    def cut(person, out):
        got = []
        real(person, got.append)
        out(b"".join(got)[:-40])
    monkeypatch.setattr(service, "pack", cut)
    assert backups.check(backups.make("daily"))["projects"] == "missing"


def test_no_room_in_the_workbench_changes_nothing(box, monkeypatch):
    made = backups.make("daily")
    write("owner", "bakery", "index.html", "<h1>Bread</h1>")
    monkeypatch.setattr(workbench_backup, "_limit", lambda: 10)
    said = put_back(made)
    assert "Give it more space in Settings" in said
    assert text("owner", "bakery", "index.html") == "<h1>Bread</h1>" and op("owner", "bin")["bin"] == []


def test_cut_off_partway_the_next_start_carries_on(box, monkeypatch):
    made = backups.make("daily")
    backups.stage(made, backups.check(made))
    backups.finish_restore()
    url = workbench.URL
    monkeypatch.setattr(workbench, "URL", "http://127.0.0.1:9")
    backups._projects_back(tries=1, wait=0)
    assert (backups._home() / backups.PROJECTS_WAITING / "whose.json").exists()
    monkeypatch.setattr(workbench, "URL", url)
    backups._projects_back(tries=1, wait=0)
    assert not (backups._home() / backups.PROJECTS_WAITING).exists()


def pack_of(entries):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for info, data in entries:
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    out.seek(0)
    return out


def test_a_pack_cant_write_outside_the_projects(tmp_path):
    whole = (tarfile.TarInfo(ops.WHOLE), b"{}")
    for name in ("../out.txt", ".workbench-log", "/etc/x"):
        with pytest.raises(ops.Refused):
            ops.put_back_all(tmp_path, pack_of([(tarfile.TarInfo(name), b"x"), whole]), GB)
    ops.put_back_all(tmp_path, pack_of([(tarfile.TarInfo("projects/../../out.txt"), b"x"), whole]), GB)
    link = tarfile.TarInfo("projects/a/link")
    link.type, link.linkname = tarfile.SYMTYPE, "../../../secret"
    ok = tarfile.TarInfo("projects/a/ok.txt")
    out = ops.put_back_all(tmp_path, pack_of([(link, b""), (ok, b"ok"), whole]), GB)
    assert out["back"] == ["a"] and out["left_out"] == 1
    assert sorted(p.name for p in (tmp_path / "projects" / "a").iterdir()) == ["ok.txt"]
    assert not (tmp_path.parent / "out.txt").exists()


def test_a_file_that_shrinks_while_its_read_keeps_the_pack_whole(tmp_path, monkeypatch):
    folder = tmp_path / "projects" / "a"
    folder.mkdir(parents=True)
    (folder / "log.txt").write_text("12345")
    monkeypatch.setattr(ops, "_Steady", lambda f, real=ops._Steady: (f.seek(3), real(f))[1])
    out = io.BytesIO()
    ops.pack_all(tmp_path, out)
    out.seek(0)
    with tarfile.open(fileobj=out) as tar:
        assert tar.extractfile("projects/a/log.txt").read() == b"45\0\0\0"
        assert json.loads(tar.extractfile(ops.WHOLE).read()) == {"skipped": 0}


def test_the_workbench_needs_the_key_and_a_known_person(box, monkeypatch):
    (box / "token").write_text("wrong")
    assert workbench_backup.whose(tries=1) is None
    (box / "token").write_text("k")
    with pytest.raises(OSError):
        workbench_backup.urllib.request.urlopen(workbench_backup._request("/pack", b'{"person": "nobody"}'))
