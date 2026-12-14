"""Deleting things the person no longer wants, into a bin they can be
brought back from (docs/design/coding.md, "Deleting, into a bin").

- workbench/ops.py and service.py: a workbench project goes into the
  person's .bin with its undo history and plan; its programs stop first.
- core/tools/workbench.py: deleting a project, or emptying the bin, asks.
- core/documents.py and core/agent.py: a work-folder file goes into the
  "Deleted by FreeHand" folder; deleting and emptying ask.
"""
import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

from core import agent, agent_config, documents, people
from core.tools import workbench

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(f"deleting_{name}", ROOT / "workbench" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ops = _load("ops")
service = _load("service")


# ── The workbench ─────────────────────────────────────────────────────

@pytest.fixture
def home(tmp_path):
    h = tmp_path / "person"
    h.mkdir()
    ops.do(h, "create", {"project": "bakery"})
    ops.do(h, "write", {"project": "bakery", "path": "index.html", "content": "<h1>Buns</h1>\n"})
    ops.do(h, "plan", {"project": "bakery", "goal": {"what": "A bakery page"}})
    return h


def names(h):
    return [p["name"] for p in ops.do(h, "projects")["projects"]]


def test_a_deleted_project_goes_into_the_bin_and_comes_back(home):
    assert ops.do(home, "delete_project", {"project": "bakery"}) == {"project": "bakery", "deleted": True,
                                                                     "in_bin": True}
    assert names(home) == []
    assert not (home / ".snapshots" / "bakery.git").exists() and not (home / ".plans" / "bakery.json").exists()
    binned = ops.do(home, "bin")["bin"]
    assert [i["name"] for i in binned] == ["bakery"] and binned[0]["deleted"]
    back = ops.do(home, "restore_project", {"project": "bakery"})
    assert back == {"project": "bakery", "restored": True, "renamed": False}
    assert (home / "projects" / "bakery" / "index.html").read_text() == "<h1>Buns</h1>\n"
    assert ops.do(home, "snapshots", {"project": "bakery"})["snapshots"]   # the undo history came back
    assert ops.do(home, "plan", {"project": "bakery"})["goal"]["what"] == "A bakery page"
    assert ops.do(home, "bin") == {"bin": []}


def test_bringing_back_never_overwrites(home):
    ops.do(home, "delete_project", {"project": "bakery"})
    ops.do(home, "create", {"project": "bakery"})
    back = ops.do(home, "restore_project", {"project": "bakery"})
    assert back == {"project": "bakery 2", "restored": True, "renamed": True}
    assert sorted(names(home)) == ["bakery", "bakery 2"]
    assert ops.do(home, "snapshots", {"project": "bakery 2"})["snapshots"]


def test_emptying_the_bin_is_for_good(home):
    ops.do(home, "create", {"project": "menu"})
    ops.do(home, "delete_project", {"project": "bakery"})
    ops.do(home, "delete_project", {"project": "menu"})
    one = ops.do(home, "empty_bin", {"project": "menu"})
    assert one["emptied"] == ["menu"] and [i["name"] for i in ops.do(home, "bin")["bin"]] == ["bakery"]
    assert "nothing called cake" in ops.do(home, "empty_bin", {"project": "cake"})["error"]
    assert ops.do(home, "empty_bin")["emptied"] == ["bakery"]
    assert ops.do(home, "bin") == {"bin": []} and ops.do(home, "empty_bin")["emptied"] == []
    assert "There's no project called cake" in ops.do(home, "delete_project", {"project": "cake"})["error"]
    assert "nothing called bakery" in ops.do(home, "restore_project", {"project": "bakery"})["error"]


def test_deleting_stops_that_projects_programs_first(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(service, "PEOPLE_FILE", tmp_path / "people.json")
    service.handle("owner", "create", {"project": "shop"}, 10**9)
    jobs = [{"id": "aaaa1111", "project": "shop", "pid": 1}, {"id": "bbbb2222", "project": "other", "pid": 2}]
    ended = []
    monkeypatch.setattr(service, "running", lambda person: list(jobs))
    monkeypatch.setattr(service, "_end", lambda job: ended.append(job["id"]))
    assert service.handle("owner", "delete_project", {"project": "shop"}, 10**9)["deleted"] is True
    assert ended == ["aaaa1111"]
    # A full workbench can still be tidied up.
    service.handle("owner", "create", {"project": "big"}, 10**9)
    service.handle("owner", "write", {"project": "big", "path": "big.txt", "content": "x" * 5000}, 10**9)
    full = service.handle("owner", "create", {"project": "more"}, 1000)
    assert "Delete old projects and empty the bin" in full["error"]
    assert service.handle("owner", "delete_project", {"project": "big"}, 1000)["deleted"] is True
    assert service.handle("owner", "empty_bin", {}, 1000)["emptied"]


@pytest.fixture
def freehand(monkeypatch):
    store = {"workbench": {"enabled": True}}
    monkeypatch.setattr(agent_config, "_load_settings", lambda: json.loads(json.dumps(store)))
    sent = []
    answers = {"projects": {"projects": [{"name": "menu"}]}, "bg_list": {"running": [{"project": "menu"}]},
               "bin": {"bin": [{"id": "x", "name": "old", "deleted": "2026-12-14T17:04+00:00"}]}}

    async def fake_post(body):
        sent.append(body)
        return answers.get(body["op"]) or {"project": body["args"].get("project"), "deleted": True}
    monkeypatch.setattr(workbench, "_post", fake_post)
    return sent, answers


def test_deleting_a_project_or_emptying_the_bin_asks(freehand):
    sent, answers = freehand
    asked = asyncio.run(workbench.ask_first("workbench_project", {"action": "delete", "name": "menu"}))
    assert "Delete the workbench project menu" in asked["ask"] and "bin" in asked["ask"]
    assert "running in the background will stop" in asked["ask"]
    assert "no project called cake" in asyncio.run(workbench.ask_first(
        "workbench_project", {"action": "delete", "name": "cake"}))["refuse"]
    empty = asyncio.run(workbench.ask_first("workbench_project", {"action": "empty_bin"}))
    assert "for good: old" in empty["ask"] and "can't be undone" in empty["ask"]
    for action in ("list", "create", "map", "bin", "restore"):
        assert asyncio.run(workbench.ask_first("workbench_project", {"action": action, "name": "old"})) is None
    answers["bin"] = {"bin": []}
    assert "already empty" in asyncio.run(workbench.ask_first("workbench_project", {"action": "empty_bin"}))["refuse"]
    assert "workbench_project" in agent._workbench_edge_tools


def test_what_the_person_is_told(freehand):
    done = asyncio.run(workbench.use("workbench_project", {"action": "delete", "name": "menu"}))
    assert done["said"].startswith("Deleted menu. It's in the workbench's bin")
    said = workbench.said("workbench_project", {}, {"bin": [{"name": "old", "deleted": "2026-12-14T17:04+00:00"}]})
    assert said.startswith("In the workbench's bin: old (deleted 14 December,")
    assert workbench.said("workbench_project", {}, {"project": "menu 2", "restored": True, "renamed": True}) == \
        "Brought menu 2 back from the bin, with a new name because the old one was taken."
    assert "freed 3.5 MB" in workbench.said("workbench_project", {}, {"emptied": ["old"], "freed_mb": 3.5})


# ── The work folder ───────────────────────────────────────────────────

@pytest.fixture
def work(tmp_path, monkeypatch):
    folder = tmp_path / "FreeHand work"
    (folder / "Letters").mkdir(parents=True)
    (folder / "Letters" / "Draft.docx").write_bytes(b"draft")
    (folder / "Report.pdf").write_bytes(b"report")
    monkeypatch.setattr(documents, "folder", lambda: folder)
    return folder


def listed():
    return [f["name"].replace("\\", "/") for f in documents.list_files()["files"]]


def test_a_deleted_file_goes_into_the_bin_and_comes_back(work):
    gone = documents.delete("Draft")
    assert gone["deleted"] is True and not (work / "Letters" / "Draft.docx").exists()
    assert (work / documents.BIN / "Letters" / "Draft.docx").read_bytes() == b"draft"   # where it was is kept
    assert listed() == ["Report.pdf"]
    with pytest.raises(documents.Refused):
        documents.resolve("Draft")   # the bin isn't searched for work
    assert documents.bin_list()["bin"][0]["name"].replace("\\", "/") == "Letters/Draft.docx"
    with pytest.raises(documents.Refused, match="already in"):
        documents.delete(str(work / documents.BIN / "Letters" / "Draft.docx"))
    back = documents.restore("Draft.docx")
    assert back["restored"] is True and back["renamed"] is False
    assert (work / "Letters" / "Draft.docx").read_bytes() == b"draft"
    assert not (work / documents.BIN).exists()   # an empty bin folder doesn't linger


def test_bringing_a_file_back_never_overwrites(work):
    documents.delete("Report.pdf")
    (work / "Report.pdf").write_bytes(b"new report")
    back = documents.restore("Report")
    assert back["renamed"] is True and (work / "Report (2).pdf").read_bytes() == b"report"
    assert (work / "Report.pdf").read_bytes() == b"new report"


def test_emptying_the_work_folders_bin(work):
    documents.delete("Draft")
    documents.delete("Report")
    assert documents.empty_bin("Report")["emptied"] == ["Report.pdf"]
    with pytest.raises(documents.Refused, match="no \"Report\""):
        documents.restore("Report")
    everything = documents.empty_bin()
    assert [e.replace("\\", "/") for e in everything["emptied"]] == ["Letters/Draft.docx"]
    assert not (work / documents.BIN).exists() and (work / "Letters").is_dir()


def test_only_the_owner_deletes(work):
    token = people.set_current("sam")
    try:
        with pytest.raises(documents.Refused, match="only for FreeHand's owner"):
            documents.delete("Report")
        with pytest.raises(documents.Refused):
            documents.empty_bin()
    finally:
        people.reset_current(token) if hasattr(people, "reset_current") else people.set_current(people.OWNER_ID)
    assert (work / "Report.pdf").exists()


def test_deleting_a_file_or_emptying_the_bin_asks(work):
    asked = agent.work_delete_ask({"action": "delete", "file": "Draft"})
    assert "Delete Letters" in asked["ask"] and "Deleted by FreeHand" in asked["ask"]
    assert "There's no" in agent.work_delete_ask({"action": "delete", "file": "Nope"})["refuse"]
    assert "already empty" in agent.work_delete_ask({"action": "empty_bin"})["refuse"]
    assert agent.work_delete_ask({"action": "bin"}) is None
    assert (work / "Letters" / "Draft.docx").exists()   # asking changes nothing
    done = json.loads(asyncio.run(agent.execute_tool("work_delete", {"action": "delete", "file": "Draft"}))["content"])
    assert "Deleted Letters" in done["tell_the_person"]
    asked = agent.work_delete_ask({"action": "empty_bin"})
    assert "for good: Letters/Draft.docx" in asked["ask"] and "can't be undone" in asked["ask"]
    assert agent.work_delete_ask({"action": "restore", "file": "Draft"}) is None
    shown = json.loads(asyncio.run(agent.execute_tool("work_delete", {"action": "bin"}))["content"])
    assert len(shown["bin"]) == 1


def test_an_outside_app_cant_delete_without_asking(work):
    from core import mcp_server
    out = mcp_server._mcp_tool_call("work_delete", {"action": "delete", "file": "Draft"})
    assert out.get("isError") and "approval" in out["content"][0]["text"]
    assert (work / "Letters" / "Draft.docx").exists()
