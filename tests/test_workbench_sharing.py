"""Sharing workbench projects between the people on one FreeHand
(docs/design/coding.md, "Hosted FreeHands": the team folder).

- workbench/ops.py: a shared copy is unpacked as the person taking it,
  into a new project of theirs, with its paths checked.
- workbench/service.py: the team folder; who can see and take what; sharing
  again; stopping; someone leaving.
- core/tools/workbench.py: who "Sam" or "everyone" is, asking first,
  notices, plain words. The service is stood in for.
"""
import asyncio
import base64
import importlib.util
import io
import json
import os
import zipfile
from pathlib import Path

import pytest

from core import agent_config, notices, people
from core.tools import workbench

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(f"workbench_share_{name}", ROOT / "workbench" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ops = _load("ops")
service = _load("service")
BIG = 10**9


def _zip(entries: dict, symlink: str = "") -> str:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, text in entries.items():
            z.writestr(name, text)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            z.writestr(info, "/etc/passwd")
    return base64.b64encode(buffer.getvalue()).decode()


# ── Unpacking, as the person taking the copy ──────────────────────────

@pytest.fixture
def two(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    ops.do(a, "create", {"project": "menu"})
    ops.do(a, "write", {"project": "menu", "path": "index.html", "content": "<h1>Menu</h1>\n"})
    ops.do(a, "write", {"project": "menu", "path": "css/site.css", "content": "h1{}\n"})
    return a, b


def test_a_copy_becomes_the_takers_own_project_with_a_snapshot(two):
    a, b = two
    packed = ops.do(a, "zip", {"project": "menu"})
    taken = ops.do(b, "unpack", {"project": "menu", "data": packed["data"], "from_project": "menu",
                                 "label": "Copied from Tracy's menu"})
    assert taken == {"project": "menu", "taken": True, "files": 2}
    assert (b / "projects" / "menu" / "css" / "site.css").read_text() == "h1{}\n"
    labels = [s["label"] for s in ops.do(b, "snapshots", {"project": "menu"})["snapshots"]]
    assert "Copied from Tracy's menu" in labels
    again = ops.do(b, "unpack", {"project": "menu", "data": packed["data"], "from_project": "menu"})
    assert again["project"] == "menu 2"  # nothing is overwritten
    assert (b / "projects" / "menu" / "index.html").exists()


@pytest.mark.parametrize("data", [
    "not base64!",
    base64.b64encode(b"not a zip").decode(),
    _zip({"menu/../../outside.txt": "x"}),
    _zip({"other/index.html": "x"}),
    _zip({"menu/ok.txt": "x"}, symlink="menu/link"),
])
def test_a_damaged_or_tricky_copy_is_refused_and_leaves_nothing(tmp_path, data):
    home = tmp_path / "b"
    home.mkdir()
    result = ops.do(home, "unpack", {"project": "menu", "data": data, "from_project": "menu"})
    assert result == {"error": "The shared copy is damaged, so it wasn't taken."}
    assert not (home / "projects" / "menu").exists()
    assert not (tmp_path / "outside.txt").exists()


# ── The team folder (the service) ─────────────────────────────────────

@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(service, "PEOPLE_FILE", tmp_path / "people.json")
    monkeypatch.setattr(service, "TEAM", tmp_path / "team")
    monkeypatch.setattr(service, "TEAM_FILE", tmp_path / "team.json")
    service._usage.update(bytes=0, at=0.0)
    service.handle("owner", "create", {"project": "menu"}, BIG)
    service.handle("owner", "write", {"project": "menu", "path": "index.html", "content": "<h1>Menu</h1>\n"}, BIG)
    return service


def share(svc, to, person="owner", project="menu"):
    return svc.handle(person, "share", {"project": project, "to": to, "from_name": "Tracy"}, BIG)


def test_shared_with_sam_only_sam_sees_and_takes_it(svc):
    done = share(svc, ["sam"])
    assert done["shared"]["project"] == "menu" and done["again"] is False
    assert (svc.TEAM / f"{done['shared']['id']}.zip").exists()
    assert [i["project"] for i in svc.handle("sam", "shared", {}, BIG)["with_you"]] == ["menu"]
    assert svc.handle("kim", "shared", {}, BIG)["with_you"] == []
    assert "no shared project called menu" in svc.handle("kim", "take", {"project": "menu"}, BIG)["error"]
    assert [i["project"] for i in svc.handle("owner", "shared", {}, BIG)["by_you"]] == ["menu"]
    taken = svc.handle("sam", "take", {"project": "Menu"}, BIG)
    assert taken["taken"] is True and taken["from_name"] == "Tracy"
    sams = svc.PEOPLE / "sam" / "projects" / "menu" / "index.html"
    assert sams.read_text() == "<h1>Menu</h1>\n"
    svc.handle("sam", "write", {"project": "menu", "path": "index.html", "content": "Sam's\n"}, BIG)
    assert (svc.PEOPLE / "owner" / "projects" / "menu" / "index.html").read_text() == "<h1>Menu</h1>\n"


def test_shared_with_everyone_and_shared_again_replaces(svc):
    first = share(svc, ["*"])
    assert [i["project"] for i in svc.handle("kim", "shared", {}, BIG)["with_you"]] == ["menu"]
    assert svc.handle("owner", "shared", {}, BIG)["with_you"] == []  # not your own
    again = share(svc, ["*"])
    assert again["again"] is True
    assert len(svc.handle("owner", "shared", {}, BIG)["by_you"]) == 1
    assert not (svc.TEAM / f"{first['shared']['id']}.zip").exists()


def test_two_people_sharing_one_name_are_told_apart(svc):
    svc.handle("kim", "create", {"project": "menu"}, BIG)
    share(svc, ["sam"])
    svc.handle("kim", "share", {"project": "menu", "to": ["sam"], "from_name": "Kim Lee"}, BIG)
    assert "Say whose" in svc.handle("sam", "take", {"project": "menu"}, BIG)["error"]
    assert svc.handle("sam", "take", {"project": "menu", "from": "kim"}, BIG)["from_name"] == "Kim Lee"


def test_stopping_and_leaving(svc):
    share(svc, ["sam"])
    assert "isn't shared" in svc.handle("sam", "unshare", {"project": "menu"}, BIG)["error"]  # only the sharer
    assert svc.handle("owner", "unshare", {"project": "menu"}, BIG)["stopped"] == 1
    assert list(svc.TEAM.glob("*.zip")) == []
    share(svc, ["sam"])
    share(svc, ["sam", "kim"])
    assert svc.handle("sam", "forget_shares", {}, BIG) == {"removed": 1}  # the one for Sam alone
    left = json.loads(svc.TEAM_FILE.read_text())
    assert [i["to"] for i in left] == [["kim"]]
    assert not (svc.PEOPLE / "zed").exists()
    svc.handle("zed", "forget_shares", {}, BIG)
    assert not (svc.PEOPLE / "zed").exists()  # no folder made for someone who left
    assert svc.handle("owner", "forget_shares", {}, BIG) == {"removed": 1}
    assert list(svc.TEAM.glob("*.zip")) == []


def test_shared_copies_count_towards_the_disk_limit(svc):
    used = svc.used_bytes(fresh=True)
    share(svc, ["sam"])
    assert svc.used_bytes(fresh=True) > used
    full = svc.handle("owner", "share", {"project": "menu", "to": ["kim"]}, used)
    assert "full" in full["error"]


def test_bad_recipients_and_projects(svc):
    assert "own project" in share(svc, ["owner"])["error"]
    assert "no project called nope" in share(svc, ["sam"], project="nope")["error"]
    with pytest.raises(ValueError):
        share(svc, ["../etc"])


# ── FreeHand's side ───────────────────────────────────────────────────

@pytest.fixture
def freehand(monkeypatch):
    store = {"owner_name": "Tracy Smith", "workbench": {"enabled": True},
             "people": [{"id": "sam", "name": "Sam Ndlovu", "role": "member"},
                        {"id": "sam2", "name": "Sam Jones", "role": "member"},
                        {"id": "kim", "name": "Kim", "role": "member"},
                        {"id": "lulu", "name": "Lulu", "role": "child"}]}
    monkeypatch.setattr(agent_config, "_load_settings", lambda: json.loads(json.dumps(store)))
    monkeypatch.setattr(agent_config, "_save_settings", lambda data: (store.clear(), store.update(data)))
    told, sent = [], []
    monkeypatch.setattr(notices, "add", lambda text, title="", person=None: told.append((person, title, text)))

    async def fake_post(body):
        sent.append(body)
        if body["op"] == "projects":
            return {"projects": [{"name": "menu"}]}
        if body["op"] == "share":
            return {"shared": {"project": body["args"]["project"]}, "again": False}
        return {"ok": True}
    monkeypatch.setattr(workbench, "_post", fake_post)
    return {"told": told, "sent": sent}


def test_who_the_person_means(freehand):
    assert workbench.recipients("Kim") == {"ids": ["kim"], "name": "Kim"}
    assert workbench.recipients("sam ndlovu")["ids"] == ["sam"]
    assert "More than one person is called Sam" in workbench.recipients("Sam")["error"]
    assert workbench.recipients("everyone")["ids"] == ["*"]
    assert "child" in workbench.recipients("Lulu")["error"]
    assert "nobody called Bob" in workbench.recipients("Bob")["error"]
    assert "own workbench" in workbench.recipients("Tracy")["error"]
    assert "Say who" in workbench.recipients("")["error"]


def test_sharing_asks_first_but_looking_and_taking_dont(freehand):
    asked = asyncio.run(workbench.ask_first("workbench_share", {"action": "share", "project": "menu", "with": "Kim"}))
    assert asked["ask"].startswith("Share a copy of your workbench project menu with Kim.")
    assert "aren't sent" in asked["ask"]
    for args in ({"action": "list"}, {"action": "take", "project": "menu"}, {"action": "stop", "project": "menu"}):
        assert asyncio.run(workbench.ask_first("workbench_share", args)) is None
    refused = asyncio.run(workbench.ask_first("workbench_share", {"action": "share", "project": "nope", "with": "Kim"}))
    assert "no project called nope" in refused["refuse"]
    assert "child" in asyncio.run(workbench.ask_first(
        "workbench_share", {"action": "share", "project": "menu", "with": "Lulu"}))["refuse"]
    from core import agent
    assert set(workbench.EDGE_TOOLS) == set(agent._workbench_edge_tools)


def test_once_shared_the_others_get_a_notice(freehand):
    result = asyncio.run(workbench.use("workbench_share", {"action": "share", "project": "menu", "with": "everyone"}))
    body = freehand["sent"][-1]
    assert body["op"] == "share" and body["args"] == {"project": "menu", "to": ["*"], "from_name": "Tracy Smith"}
    assert sorted(p for p, _, _ in freehand["told"]) == ["kim", "sam", "sam2"]  # not the child, not Tracy
    assert "take a copy of the workbench project menu" in freehand["told"][0][2]
    assert result["said"].startswith("Shared a copy of menu with everyone on this FreeHand.")


def test_plain_words_for_taking_listing_and_stopping():
    assert workbench.said("workbench_share", {}, {"taken": True, "project": "menu 2", "from_name": "Tracy"}) == \
        "Copied Tracy's project into your workbench as menu 2."
    listed = workbench.said("workbench_share", {}, {
        "with_you": [{"project": "menu", "from_name": "Tracy"}],
        "by_you": [{"project": "game", "with": "Kim"}]})
    assert listed == "Shared with you: menu from Tracy. You're sharing: game (with Kim)."
    assert workbench.said("workbench_share", {}, {"with_you": [], "by_you": []}) == "Nothing is shared with you."
    assert "Copies people already took" in workbench.said("workbench_share", {}, {"project": "menu", "stopped": 1})


def test_children_cant_share_or_take(freehand):
    token = people.set_current("lulu")
    try:
        result = asyncio.run(workbench.use("workbench_share", {"action": "list"}))
    finally:
        people.reset(token)
    assert result == {"error": "Children can't use the workbench."}
    assert freehand["sent"] == []


def test_when_someone_leaves_their_shares_go(monkeypatch):
    from fastapi.testclient import TestClient
    from core import long_memory
    from server import app, get_or_create_api_key
    s = agent_config._load_settings()
    s.update(people=[{"id": "thandi", "name": "Thandi", "role": "member"}])
    agent_config._save_settings(s)
    monkeypatch.setattr(long_memory, "enabled", lambda: False)
    calls = []

    async def fake_call(op, args=None, person=None):
        calls.append((op, person))
        return {"removed": 0}
    monkeypatch.setattr(workbench, "call", fake_call)
    owner = TestClient(app, headers={"X-API-Key": get_or_create_api_key()})
    assert owner.request("DELETE", "/api/people/thandi", json={}).status_code == 200
    assert ("forget_shares", "thandi") in calls


def test_a_runnable_script_stays_runnable(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        script = zipfile.ZipInfo("menu/go.sh")
        script.external_attr = 0o100755 << 16
        z.writestr(script, "echo hi\n")
        z.writestr("menu/notes.txt", "plain\n")
    made_runnable = []
    real_chmod = os.chmod
    monkeypatch.setattr(ops.os, "chmod", lambda path, mode: (made_runnable.append((Path(path).name, mode)),
                                                             real_chmod(path, mode)))
    home = tmp_path / "b"
    home.mkdir()
    taken = ops.do(home, "unpack", {"project": "menu", "data": base64.b64encode(buffer.getvalue()).decode(),
                                    "from_project": "menu"})
    assert taken["files"] == 2
    assert made_runnable == [("go.sh", 0o700)]
