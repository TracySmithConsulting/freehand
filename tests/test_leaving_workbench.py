"""When someone leaves, their workbench projects become the owner's or are
deleted, as the owner chooses, and their workbench folder goes
(core/leaving.py, workbench/service.py hand_over)."""
import asyncio
import importlib.util
from pathlib import Path

import pytest

from core import leaving
from core.tools import workbench

ROOT = Path(__file__).resolve().parent.parent
B = 10**9


def _load(name):
    spec = importlib.util.spec_from_file_location(f"leaving_{name}", ROOT / "workbench" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


service = _load("service")


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(service, "PEOPLE_FILE", tmp_path / "people.json")
    service._usage.update(bytes=0, at=0.0)
    service.handle("sam", "create", {"project": "bakery"}, B)
    service.handle("sam", "write", {"project": "bakery", "path": "index.html", "content": "<h1>Buns</h1>\n"}, B)
    service.handle("sam", "plan", {"project": "bakery", "goal": {"what": "A bakery page"}}, B)
    service.handle("sam", "create", {"project": "old"}, B)
    service.handle("sam", "delete_project", {"project": "old"}, B)
    return service


def names(person):
    return [p["name"] for p in service.handle(person, "projects", {}, B)["projects"]]


def test_what_they_have_is_counted_without_making_a_folder(svc):
    assert svc.handle("sam", "held", {}, B) == {"projects": 1, "in_bin": 1}
    assert svc.handle("kim", "held", {}, B) == {"projects": 0, "in_bin": 0}
    assert "kim" not in svc._load_people()


def test_kept_projects_become_the_owners_with_their_history(svc):
    svc.handle("owner", "create", {"project": "bakery from Sam Ndlovu"}, B)   # the name is taken
    r = svc.handle("sam", "hand_over", {"to": "owner", "label": "Sam Ndlovu", "keep": True}, B)
    assert r == {"given": ["bakery from Sam Ndlovu 2"], "removed": 0}
    assert sorted(names("owner")) == ["bakery from Sam Ndlovu", "bakery from Sam Ndlovu 2"]
    home, _ = svc.person_home("owner")
    assert (home / "projects" / "bakery from Sam Ndlovu 2" / "index.html").read_text() == "<h1>Buns</h1>\n"
    assert svc.handle("owner", "snapshots", {"project": "bakery from Sam Ndlovu 2"}, B)["snapshots"]
    assert svc.handle("owner", "plan", {"project": "bakery from Sam Ndlovu 2"}, B)["goal"]["what"] == "A bakery page"
    assert [i["name"] for i in svc.handle("owner", "bin", {}, B)["bin"]] == ["old from Sam Ndlovu"]
    assert svc.handle("owner", "restore_project", {"project": "old from Sam Ndlovu"}, B)["restored"]
    assert svc.handle("sam", "held", {}, B) == {"projects": 0, "in_bin": 0}   # nothing left under their name
    assert not (svc.PEOPLE / svc._load_people()["sam"]["folder"]).exists()


def test_projects_not_kept_are_deleted(svc):
    r = svc.handle("sam", "hand_over", {"to": "owner", "label": "Sam", "keep": False}, B)
    assert r == {"given": [], "removed": 1}
    assert not (svc.PEOPLE / svc._load_people()["sam"]["folder"]).exists()
    assert "owner" not in svc._load_people()   # nothing was made for the owner
    assert svc.handle("kim", "hand_over", {"to": "owner", "label": "Kim", "keep": True}, B) == \
        {"given": [], "removed": 0}


def test_odd_names_make_good_project_names(svc):
    r = svc.handle("sam", "hand_over", {"to": "owner", "label": "Zoë (Sam) O'Neill/../x", "keep": True}, B)
    assert r["given"] == ["bakery from Zo Sam ONeill..x"]
    assert svc.handle("owner", "map", {"project": r["given"][0]}, B).get("error") is None


# ── FreeHand's side ──────────────────────────────────────────────────

@pytest.fixture
def asked(monkeypatch):
    sent, answers = [], {}

    async def fake_post(body):
        sent.append(body)
        return answers.get(body["op"], {"ok": True})
    monkeypatch.setattr(workbench, "_post", fake_post)
    monkeypatch.setattr(workbench, "_key", lambda: "k")
    return sent, answers


def test_the_owner_is_told_what_happened(asked):
    sent, answers = asked
    answers["hand_over"] = {"given": ["bakery from Sam"], "removed": 0}
    said = asyncio.run(leaving._handle_projects("sam", "Sam", True))
    assert said == "Their 1 workbench project is in your workbench now: bakery from Sam."
    assert sent[-1]["person"] == "sam" and sent[-1]["args"] == {"to": "owner", "label": "Sam", "keep": True}
    answers["hand_over"] = {"given": [], "removed": 2}
    assert asyncio.run(leaving._handle_projects("sam", "Sam", False)) == "Their 2 workbench projects were deleted."
    answers["hand_over"] = {"given": [], "removed": 0}
    assert asyncio.run(leaving._handle_projects("sam", "Sam", True)) is None
    answers["hand_over"] = {"error": workbench.NOT_INSTALLED, "installed": False}
    assert "couldn't reach the workbench" in asyncio.run(leaving._handle_projects("sam", "Sam", True))
    answers["held"] = {"projects": 2, "in_bin": 1}
    assert leaving._workbench_projects("sam") == 3


def test_a_freehand_without_a_workbench_says_nothing_about_it(asked, monkeypatch):
    sent, answers = asked
    monkeypatch.setattr(workbench, "_key", lambda: "")
    answers["hand_over"] = {"error": workbench.NOT_INSTALLED, "installed": False}
    assert asyncio.run(leaving._handle_projects("sam", "Sam", True)) is None
