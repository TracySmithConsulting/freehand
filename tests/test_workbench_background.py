"""Programs that keep running in the workbench (docs/design/coding.md,
"Programs that keep running"): a web server or a watcher, started in the
background, checked, stopped, and stopped by itself after a while.

- workbench/ops.py: starting (a program that ends at once is told like a
  run), its output, and which sessions the clean-up spares.
- workbench/service.py: the list of running programs (out of the person's
  reach), the limit of 3, stopping, stopping when time's up, leaving.
- core/tools/workbench.py: asking first for a risky-looking command, plain
  words. The service is stood in for.
"""
import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest

from core import agent_config
from core.tools import workbench

ROOT = Path(__file__).resolve().parent.parent
BIG = 10**9
WAITS = f'"{sys.executable}" -c "import time; print(\'ready\', flush=True); time.sleep(120)"'
ENDS = f'"{sys.executable}" -c "print(\'done\')"'
FAILS = f'"{sys.executable}" -c "raise SystemExit(\'Error: port 8000 is taken\')"'


def _load(name):
    spec = importlib.util.spec_from_file_location(f"workbench_bg_{name}", ROOT / "workbench" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ops = _load("ops")
service = _load("service")


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(service, "PEOPLE_FILE", tmp_path / "people.json")
    monkeypatch.setattr(service, "TEAM", tmp_path / "team")
    monkeypatch.setattr(service, "TEAM_FILE", tmp_path / "team.json")
    monkeypatch.setattr(service, "JOBS_FILE", tmp_path / "jobs.json")
    service._usage.update(bytes=0, at=0.0)
    service.handle("owner", "create", {"project": "site"}, BIG)
    yield service
    for person, jobs in service._load_jobs().items():   # nothing is left running after a test
        for job in jobs:
            service._end(job)


def wait_for(check, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.2)
    return False


def test_a_program_keeps_running_can_be_checked_and_stopped(svc):
    started = svc.handle("owner", "bg_start", {"project": "site", "command": WAITS}, BIG)
    assert started["job"] and started["stops_in_hours"] == svc.JOB_HOURS
    assert "pid" not in started
    listed = svc.handle("owner", "bg_list", {}, BIG)["running"]
    assert [j["job"] for j in listed] == [started["job"]] and listed[0]["stops_in_minutes"] > 200
    assert svc.handle("sam", "bg_list", {}, BIG) == {"running": []}  # only their own
    assert wait_for(lambda: "ready" in svc.handle("owner", "bg_output", {"project": "site"}, BIG).get("output", ""))
    job = svc._load_jobs()["owner"][0]
    stopped = svc.handle("owner", "bg_stop", {"job": started["job"]}, BIG)
    assert stopped["stopped"] is True and "ready" in stopped["last_output"]
    assert not svc._alive(job)
    assert svc.handle("owner", "bg_list", {}, BIG) == {"running": []}
    assert "Nothing like that" in svc.handle("owner", "bg_stop", {"project": "site"}, BIG)["error"]


def test_a_program_that_ends_at_once_is_told_like_a_run(svc):
    ended = svc.handle("owner", "bg_start", {"project": "site", "command": ENDS}, BIG)
    assert ended["ended"] is True and ended["worked"] is True and "done" in ended["output"]
    failed = svc.handle("owner", "bg_start", {"project": "site", "command": FAILS}, BIG)
    assert failed["worked"] is False and "port 8000 is taken" in failed["output"]
    assert svc.handle("owner", "bg_list", {}, BIG) == {"running": []}


def test_three_at_most_and_time_runs_out(svc):
    for _ in range(3):
        assert svc.handle("owner", "bg_start", {"project": "site", "command": WAITS}, BIG)["job"]
    assert "3 programs are running" in svc.handle("owner", "bg_start", {"project": "site", "command": WAITS},
                                                  BIG)["error"]
    assert "Say which" in svc.handle("owner", "bg_stop", {"project": "site"}, BIG)["error"]
    jobs = svc._load_jobs()
    jobs["owner"][0]["until"] = time.time() - 1
    svc._save_jobs(jobs)
    assert svc.stop_overdue() == 1
    assert len(svc.handle("owner", "bg_list", {}, BIG)["running"]) == 2


def test_leaving_stops_their_programs(svc):
    svc.handle("owner", "bg_start", {"project": "site", "command": WAITS}, BIG)
    job = svc._load_jobs()["owner"][0]
    svc.handle("owner", "leave", {}, BIG)
    assert not svc._alive(job) and svc._load_jobs() == {}


def test_the_clean_up_spares_only_what_the_service_names(monkeypatch):
    monkeypatch.setenv("WORKBENCH_KEEP_SESSIONS", "120,abc,,4501")
    assert ops._kept_sessions() == {120, 4501}
    monkeypatch.delenv("WORKBENCH_KEEP_SESSIONS")
    assert ops._kept_sessions() == set()
    assert ops._session_of(10**9) is None


def test_job_numbers_are_checked(tmp_path):
    home = tmp_path / "p"
    home.mkdir()
    assert "no background program" in ops.do(home, "job_output", {"job": "../../etc"})["error"]


# ── FreeHand's side ───────────────────────────────────────────────────

@pytest.fixture
def sent(monkeypatch):
    store = {"workbench": {"enabled": True}}
    monkeypatch.setattr(agent_config, "_load_settings", lambda: json.loads(json.dumps(store)))
    calls = []

    async def fake_post(body):
        calls.append(body)
        return {"running": []}
    monkeypatch.setattr(workbench, "_post", fake_post)
    return calls


def test_the_tool_reaches_the_service(sent):
    asyncio.run(workbench.use("workbench_background", {"action": "start", "project": "site",
                                                       "command": "npm start", "internet": True}))
    asyncio.run(workbench.use("workbench_background", {"action": "stop", "job": "abcd1234"}))
    asyncio.run(workbench.use("workbench_background", {"action": "list"}))
    assert [(c["op"], c["args"]) for c in sent] == [
        ("bg_start", {"project": "site", "command": "npm start"}),
        ("bg_stop", {"job": "abcd1234"}), ("bg_list", {})]


def test_only_a_risky_start_asks(sent):
    ask = lambda a: asyncio.run(workbench.ask_first("workbench_background", a))  # noqa: E731
    assert ask({"action": "start", "project": "site", "command": "python3 -m http.server 8000"}) is None
    assert ask({"action": "start", "project": "site", "command": "npm start", "internet": True}) is None
    assert "looks risky" in ask({"action": "start", "project": "site", "command": "rm -rf /"})["ask"]
    assert ask({"action": "stop", "project": "site"}) is None
    from core import agent
    assert set(workbench.EDGE_TOOLS) == set(agent._workbench_edge_tools)


def test_plain_words():
    said = lambda r: workbench.said("workbench_background", {}, r)  # noqa: E731
    assert said({"job": "ab12cd34", "command": "npm start", "stops_in_hours": 4}) == (
        "Started npm start in the background (number ab12cd34). It keeps running until you say stop, "
        "or for 4 hours at most.")
    assert said({"ended": True, "worked": False, "command": "npm start",
                 "output": "Error: port 8000 is taken"}).endswith("The error was: Error: port 8000 is taken.")
    assert said({"running": []}) == "Nothing is running in the background."
    assert said({"stopped": True, "command": "npm start", "project": "site"}) == "Stopped npm start in site."
    assert said({"output": "listening", "running": True}) == "It's still running."
    assert said({"output": "listening\nTypeError: x is undefined", "running": True}) == (
        "It's still running. The last error was: TypeError: x is undefined.")
