"""The workbench (docs/design/coding.md, stage 1): the sealed box where
FreeHand writes and runs programs, with undo.

- workbench/ops.py: files, running, snapshots and going back, tried for
  real in a temporary folder (git does the snapshots).
- workbench/service.py: people's own folders, the key, the disk limit.
- core/tools/workbench.py: off until switched on, children kept out, and
  the tools sent only when switched on. The service is stood in for.
"""
import asyncio
import importlib.util
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from core import agent, agent_config, people, tool_selection
from core.tools import workbench

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(f"workbench_{name}", ROOT / "workbench" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ops = _load("ops")
service = _load("service")


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "person"
    h.mkdir()
    assert ops.do(h, "create", {"project": "bakery"}) == {"project": "bakery", "created": True}
    return h


def do(home, op, **args):
    return ops.do(home, op, args)


# ── Projects and files ───────────────────────────────────────────────

def test_projects_are_listed_and_names_are_checked(home):
    assert [p["name"] for p in do(home, "projects")["projects"]] == ["bakery"]
    assert "already" in do(home, "create", project="bakery")["error"]
    for bad in ("../escape", ".hidden", "", "a/b", "x" * 80):
        assert "error" in do(home, "create", project=bad), bad
    assert "no project called" in do(home, "read", project="nope")["error"]


def test_write_read_and_list(home):
    out = do(home, "write", project="bakery", path="site/index.html", content="<h1>Buns</h1>\n<p>Fresh</p>\n")
    assert out["new"] is True and out["lines"] == 2 and out["path"] == "site/index.html"
    page = do(home, "read", project="bakery", path="site/index.html")
    assert page["total_lines"] == 2 and "    1| <h1>Buns</h1>" in page["text"]
    top = do(home, "read", project="bakery", path="")
    assert top["entries"] == [{"name": "site/", "kind": "folder"}]
    again = do(home, "write", project="bakery", path="site/index.html", content="<h1>Bread</h1>\n")
    assert again["new"] is False and "-<h1>Buns</h1>" in again["changes"]


def test_reading_in_parts(home):
    do(home, "write", project="bakery", path="long.txt", content="".join(f"line {i}\n" for i in range(1, 1001)))
    first = do(home, "read", project="bakery", path="long.txt")
    assert first["showing"] == "lines 1 to 400" and first["more"] == "Read on from line 401."
    later = do(home, "read", project="bakery", path="long.txt", start_line=990, lines=50)
    assert later["showing"] == "lines 990 to 1000" and "more" not in later


def test_paths_stay_inside_the_project(home):
    for bad in ("../../secret.txt", "/etc/passwd", "..\\..\\x"):
        assert "error" in do(home, "write", project="bakery", path=bad, content="x"), bad
        assert "error" in do(home, "read", project="bakery", path=bad), bad
    assert not (home / "secret.txt").exists()
    assert "left out of snapshots" in do(home, "write", project="bakery", path="node_modules/x.js", content="x")["error"]


def test_binary_files_are_not_shown(home):
    (home / "projects" / "bakery" / "logo.png").write_bytes(b"\x89PNG\x00\x00data")
    assert do(home, "read", project="bakery", path="logo.png")["binary"] is True


def test_search(home):
    do(home, "write", project="bakery", path="a.py", content="def price():\n    return 10  # Price in rand\n")
    do(home, "write", project="bakery", path="b.txt", content="nothing here\n")
    found = do(home, "search", project="bakery", text="price")
    assert found["found"] == ["a.py:1: def price():", "a.py:2: return 10  # Price in rand"]
    assert "Say what" in do(home, "search", project="bakery", text=" ")["error"]


# ── Forgiving edits ──────────────────────────────────────────────────

def test_edit_exact(home):
    do(home, "write", project="bakery", path="menu.html", content="<ul>\n  <li>Buns</li>\n</ul>\n")
    out = do(home, "edit", project="bakery", path="menu.html", old="<li>Buns</li>", new="<li>Buns</li>\n  <li>Rolls</li>")
    assert out["matched"] == "exactly" and out["at_line"] == 2 and "+  <li>Rolls</li>" in out["changes"]
    assert (home / "projects/bakery/menu.html").read_text() == "<ul>\n  <li>Buns</li>\n  <li>Rolls</li>\n</ul>\n"


def test_edit_forgives_spaces_and_keeps_the_files_indentation(home):
    do(home, "write", project="bakery", path="app.py",
       content="def main():\n        total = 1   \n        print(total)\n")
    out = do(home, "edit", project="bakery", path="app.py",
             old="total = 1\nprint(total)", new="total = 2\nprint(total)")
    assert out["matched"] == "ignoring indentation"
    assert (home / "projects/bakery/app.py").read_text() == "def main():\n        total = 2\n        print(total)\n"


def test_edit_keeps_windows_line_endings(home):
    (home / "projects/bakery/w.txt").write_bytes(b"one\r\ntwo\r\n")
    do(home, "edit", project="bakery", path="w.txt", old="one\ntwo", new="one\nand\ntwo")
    assert (home / "projects/bakery/w.txt").read_bytes() == b"one\r\nand\r\ntwo\r\n"


def test_edit_says_where_to_look_and_refuses_guesses(home):
    do(home, "write", project="bakery", path="x.txt", content="apple pie\nbanana bread\napple pie\n")
    missing = do(home, "edit", project="bakery", path="x.txt", old="banana bred", new="z")
    assert "isn't in x.txt" in missing["error"] and "line 2" in missing["error"]
    twice = do(home, "edit", project="bakery", path="x.txt", old="apple pie", new="cake")
    assert "2 times (lines 1, 3)" in twice["error"]
    assert do(home, "edit", project="bakery", path="x.txt", old="apple pie", new="cake", replace_all=True)["replaced"] == 2


# ── Running ──────────────────────────────────────────────────────────

def test_run_says_what_happened_and_what_changed(home):
    out = do(home, "run", project="bakery", command="echo hello> greeting.txt")
    assert out["worked"] is True and out["exit_code"] == 0
    assert out["files_changed"] == ["added greeting.txt"]
    assert (home / "projects/bakery/greeting.txt").read_text().strip() == "hello"
    failed = do(home, "run", project="bakery", command="exit 3")
    assert failed["worked"] is False and failed["exit_code"] == 3


def test_run_stops_at_the_time_limit(home):
    wait = "ping -n 6 127.0.0.1 >NUL" if sys.platform == "win32" else "sleep 5"
    out = do(home, "run", project="bakery", command=wait, timeout_seconds=1)
    assert out["worked"] is False and "stopped" in out and out["seconds"] < 5


def test_long_output_keeps_the_start_and_the_end():
    text, cut = ops._clean_output(b"START" + b"x" * 20000 + b"\x1b[31mEND\x1b[0m")
    assert cut and text.startswith("START") and text.endswith("END") and "characters cut" in text
    assert ops._clean_output(b"short")[0] == "short"


# ── Snapshots and going back ─────────────────────────────────────────

def test_undo_goes_back_one_step_at_a_time_and_can_be_undone(home):
    page = home / "projects/bakery/index.html"
    do(home, "write", project="bakery", path="index.html", content="one\n")
    do(home, "write", project="bakery", path="index.html", content="two\n")
    do(home, "write", project="bakery", path="extra.css", content="body{}\n")
    labels = [s["label"] for s in do(home, "snapshots", project="bakery")["snapshots"]]
    # No snapshot when nothing changed: the empty project was already kept.
    assert labels == ["Before adding extra.css", "Before writing index.html", "New project"]

    assert do(home, "undo", project="bakery")["went_back_to"] == "Before adding extra.css"
    assert page.read_text() == "two\n" and not (home / "projects/bakery/extra.css").exists()
    assert do(home, "undo", project="bakery")["went_back_to"] == "Before writing index.html"
    assert page.read_text() == "one\n"

    # Going back is kept too, so it can be undone: back to "two" and extra.css.
    newest_go_back = next(s for s in do(home, "snapshots", project="bakery")["snapshots"]
                          if s["label"].startswith("Before going back to: Before adding extra.css"))
    do(home, "undo", project="bakery", to=newest_go_back["id"])
    assert page.read_text() == "two\n" and (home / "projects/bakery/extra.css").exists()


def test_undo_after_a_program_ran(home):
    do(home, "write", project="bakery", path="keep.txt", content="keep\n")
    do(home, "run", project="bakery", command="echo junk> junk.txt")
    assert do(home, "undo", project="bakery")["went_back_to"].startswith("Before running")
    assert not (home / "projects/bakery/junk.txt").exists() and (home / "projects/bakery/keep.txt").exists()


def test_undo_refuses_unknown_snapshots(home):
    assert "isn't a snapshot" in do(home, "undo", project="bakery", to="; rm -rf /")["error"]
    assert "no snapshot" in do(home, "undo", project="bakery", to="abcdef12")["error"]


# ── The service: own folders, the key, the disk limit ────────────────

@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(service, "PEOPLE_FILE", tmp_path / "people.json")
    monkeypatch.setattr(service, "KEY_DIR", tmp_path / "key")
    monkeypatch.setattr(service, "KEY_FILE", tmp_path / "key" / "token")
    service._usage.update(bytes=0, at=0.0)
    return service


def test_each_person_gets_their_own_folder_and_user(svc):
    a, _ = svc.person_home("owner")
    b, _ = svc.person_home("sam")
    c, _ = svc.person_home("sam")
    assert a != b and b == c
    people_file = json.loads(svc.PEOPLE_FILE.read_text())
    assert people_file["owner"]["uid"] != people_file["sam"]["uid"]
    with pytest.raises(ValueError):
        svc.person_home("../../etc")


def test_service_runs_the_operations_in_the_persons_folder(svc):
    assert svc.handle("owner", "create", {"project": "site"}, 10**9) == {"project": "site", "created": True}
    svc.handle("owner", "write", {"project": "site", "path": "a.txt", "content": "hi\n"}, 10**9)
    assert (svc.PEOPLE / "owner" / "projects" / "site" / "a.txt").exists()
    assert svc.handle("sam", "projects", {}, 10**9) == {"projects": []}


def test_the_disk_limit_stops_growth_but_not_going_back(svc):
    svc.handle("owner", "create", {"project": "site"}, 10**9)
    svc.handle("owner", "write", {"project": "site", "path": "big.txt", "content": "x" * 5000}, 10**9)
    full = svc.handle("owner", "write", {"project": "site", "path": "more.txt", "content": "y"}, 1000)
    assert "The workbench is full" in full["error"] and full["disk"]["full"] is True
    assert "went_back_to" in svc.handle("owner", "undo", {"project": "site"}, 1000)


def test_the_service_needs_the_key(svc):
    key = svc.make_key()
    assert len(key) > 30 and svc.make_key() == key  # kept across restarts
    svc.Handler.key = key
    server = svc.ThreadingHTTPServer(("127.0.0.1", 0), svc.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert json.loads(urllib.request.urlopen(url + "/health").read()) == {"ok": True}
        body = json.dumps({"person": "owner", "op": "projects"}).encode()
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(url + "/op", data=body, headers={"Authorization": "Bearer wrong"}))
        assert e.value.code == 401
        ok = urllib.request.urlopen(urllib.request.Request(url + "/op", data=body, headers={"Authorization": f"Bearer {key}"}))
        assert json.loads(ok.read()) == {"projects": []}
    finally:
        server.shutdown()


# ── FreeHand's side ──────────────────────────────────────────────────

@pytest.fixture
def settings(monkeypatch):
    store = {}
    monkeypatch.setattr(agent_config, "_load_settings", lambda: json.loads(json.dumps(store)))
    monkeypatch.setattr(agent_config, "_save_settings", lambda data: (store.clear(), store.update(data)))
    return store


@pytest.fixture
def sent(monkeypatch):
    calls = []

    async def fake_post(body):
        calls.append(body)
        return {"ok": True, "op": body["op"]}
    monkeypatch.setattr(workbench, "_post", fake_post)
    return calls


def run_tool(name, args):
    return json.loads(asyncio.run(agent.execute_tool(name, args))["content"])


def names(tools):
    return {t["function"]["name"] for t in tools}


def test_off_by_default_and_hidden_until_switched_on(settings, sent):
    assert workbench.settings() == {"enabled": False, "disk_gb": 5}
    assert not names(agent_config.list_available_tools()) & set(workbench.TOOLS)
    assert run_tool("workbench_project", {"action": "list"}) == {"error": workbench.OFF}
    assert sent == []
    workbench.save(on=True)
    assert set(workbench.TOOLS) <= names(agent_config.list_available_tools())
    assert all(agent_config.get_tool_permission(t) == "read" for t in workbench.TOOLS)


def test_tools_reach_the_service_as_the_person_talking(settings, sent):
    workbench.save(on=True, disk_gb=7)
    token = people.set_current("sam")
    try:
        run_tool("workbench_run", {"project": "p", "command": "ls", "timeout_seconds": 5})
        run_tool("workbench_undo", {"project": "p", "action": "go_back", "snapshot": "abc123"})
        run_tool("workbench_project", {"action": "create", "name": "site"})
    finally:
        people.reset(token)
    assert [(c["person"], c["op"]) for c in sent] == [("sam", "run"), ("sam", "undo"), ("sam", "create")]
    assert sent[0]["limit_bytes"] == 7 * 1024**3
    assert sent[0]["args"] == {"project": "p", "command": "ls", "timeout_seconds": 5}
    assert sent[1]["args"] == {"project": "p", "to": "abc123"}


def test_children_cant_use_it(settings, sent, monkeypatch):
    workbench.save(on=True)
    from core import children
    monkeypatch.setattr(children, "is_child", lambda pid=None, settings=None: True)
    assert run_tool("workbench_read", {"project": "p"}) == {"error": "Children can't use the workbench."}
    assert sent == []


def test_disk_space_choices(settings):
    assert workbench.save(disk_gb=12)["disk_gb"] == 12
    for bad in (0, 501, "lots"):
        with pytest.raises(ValueError):
            workbench.save(disk_gb=bad)


def test_not_installed_is_said_plainly(settings, monkeypatch, tmp_path):
    workbench.save(on=True)
    monkeypatch.setattr(workbench, "KEY_FILE", tmp_path / "missing")
    assert run_tool("workbench_project", {"action": "list"})["error"] == workbench.NOT_INSTALLED


def test_tools_go_only_when_the_words_are_about_code(settings):
    workbench.save(on=True)
    every = agent_config.list_available_tools()
    chat, _ = tool_selection.select(every, ["What's the weather like?"])
    assert not names(chat) & set(workbench.TOOLS)
    code, _ = tool_selection.select(every, ["Make me a little web page with some HTML for the bakery"])
    assert set(workbench.TOOLS) <= names(code)


# ── Stage 2: plain words, the plan, what changed, the cost of the job ──

def test_what_a_change_did_line_by_line(home):
    do(home, "write", project="bakery", path="menu.html", content="<ul>\n  <li>Buns</li>\n</ul>\n")
    do(home, "edit", project="bakery", path="menu.html", old="<li>Buns</li>", new="<li>Rolls</li>")
    snaps = do(home, "snapshots", project="bakery")["snapshots"]
    edit = next(s for s in snaps if s["label"] == "Before changing menu.html")
    out = do(home, "changes", project="bakery", snapshot=edit["id"])
    assert out["until"] == "now"
    assert out["files"] == [{"path": "menu.html", "status": "changed", "lines": [
        {"kind": "removed", "line": 2, "text": "  <li>Buns</li>"},
        {"kind": "added", "line": 2, "text": "  <li>Rolls</li>"}]}]
    first = next(s for s in snaps if s["label"] == "New project")
    added = do(home, "changes", project="bakery", snapshot=first["id"])
    assert added["until"] == "the next snapshot" and added["files"][0]["status"] == "added"
    assert [l["line"] for l in added["files"][0]["lines"]] == [1, 2, 3]
    (home / "projects/bakery/menu.html").write_text("changed by hand\n")
    since = do(home, "changes", project="bakery")
    assert since["files"][0]["lines"][-1] == {"kind": "added", "line": 1, "text": "changed by hand"}
    assert "isn't a snapshot" in do(home, "changes", project="bakery", snapshot="../x")["error"]


def test_the_plan(home):
    assert do(home, "plan", project="bakery")["plan"] == []
    out = do(home, "plan", project="bakery", steps=[
        {"step": "Make the page", "status": "done"}, {"step": "Add the menu", "status": "doing"},
        {"step": "Check it", "status": "maybe"}, {"step": "  ", "status": "done"}])
    assert out["plan"] == [{"step": "Make the page", "status": "done"}, {"step": "Add the menu", "status": "doing"},
                           {"step": "Check it", "status": "to do"}]
    assert (out["done"], out["total"]) == (1, 3)
    assert do(home, "plan", project="bakery")["total"] == 3
    assert "up to 30" in do(home, "plan", project="bakery", steps=[{"step": "x"}] * 31)["error"]


@pytest.mark.parametrize("tool, args, result, words", [
    ("workbench_write", {}, {"project": "b", "path": "a.html", "new": True, "lines": 12},
     "Added a.html to b (12 lines)."),
    ("workbench_edit", {}, {"project": "b", "path": "m.html", "replaced": 1, "at_line": 4,
                            "changes": ["@@ -4 +4,2 @@", "-old", "+new", "+more"]},
     "Changed m.html at line 4: 1 line taken out, 2 lines put in."),
    ("workbench_run", {}, {"command": "python app.py", "worked": True, "seconds": 0.4,
                           "files_changed": ["added out.txt"]},
     "Ran python app.py: it worked, in 0.4 seconds. Files: added out.txt."),
    ("workbench_run", {}, {"command": "python app.py", "worked": False, "output":
                           'Traceback (most recent call last):\n  File "app.py", line 3, in <module>\n'
                           "    print(totl)\nNameError: name 'totl' is not defined"},
     "Ran python app.py: it didn't work. The error was: NameError: name 'totl' is not defined."),
    ("workbench_undo", {"project": "b"}, {"went_back_to": "Before writing a.html"},
     "Put b back as it was: before writing a.html."),
    ("workbench_plan", {}, {"plan": [{"step": "A", "status": "done"}, {"step": "B", "status": "doing"}], "done": 1},
     "The plan: 1 of 2 done. Now: B."),
    ("workbench_read", {}, {"error": "There's no x in b."}, "It didn't work: There's no x in b."),
])
def test_results_in_plain_words(tool, args, result, words):
    assert workbench.said(tool, args, result) == words


def test_the_said_line_comes_first(settings, monkeypatch):
    workbench.save(on=True)

    async def fake_post(body):
        return {"project": "b", "path": "a.html", "new": True, "lines": 2}
    monkeypatch.setattr(workbench, "_post", fake_post)
    out = run_tool("workbench_write", {"project": "b", "path": "a.html", "content": "x"})
    assert list(out)[0] == "said" and out["said"] == "Added a.html to b (2 lines)."


@pytest.mark.parametrize("name, args, step", [
    ("workbench_run", {"project": "bakery", "command": "python app.py"}, "Running python app.py in bakery"),
    ("workbench_write", {"project": "bakery", "path": "index.html"}, "Writing index.html in bakery"),
    ("workbench_edit", {"project": "bakery", "path": "menu.html"}, "Changing menu.html in bakery"),
    ("workbench_undo", {"project": "bakery", "action": "go_back"}, "Going back a step in bakery"),
    ("workbench_project", {"action": "create", "name": "site"}, "Starting a project called site"),
    ("workbench_plan", {"project": "b", "steps": [{"step": "a", "status": "done"}, {"step": "b"}]}, "Plan: 1 of 2 done"),
])
def test_workbench_steps_while_it_works(name, args, step):
    from core import progress
    assert progress.describe_tool(name, args) == step


def test_the_cost_of_the_job_and_stop(monkeypatch):
    from core import progress
    calls = []

    async def model(messages, tools=None, config=None):
        calls.append(1)
        return {"content": "", "tool_calls": [{"id": f"c{len(calls)}", "type": "function", "function": {
            "name": "web_search", "arguments": json.dumps({"query": f"step {len(calls)}"})}}],
            "_usage": {"prompt_tokens": 1500, "completion_tokens": 500}}
    monkeypatch.setattr(agent, "call_llm", model)

    async def search(name, args):
        if len(calls) == 2:  # the person presses Stop during the second step
            assert progress.get("stop-job-123", "owner")["ai"] == {"calls": 2, "tokens": 4000}
            assert progress.ask_to_stop("stop-job-123", "someone-else") is False
            assert progress.ask_to_stop("stop-job-123", "owner") is True
        return {"content": json.dumps({"results": []})}
    monkeypatch.setattr(agent, "_run_tool", search)
    token = progress.start("stop-job-123", "owner")
    try:
        out = asyncio.run(agent.run_agent("look a lot of things up"))
    finally:
        progress.finish(token)
    assert len(calls) == 2  # no AI calls after Stop, not even for the reply
    assert out["text"].startswith("Stopped, as you asked. What I'd done:")
    assert "- Searching the web for “step 2”" in out["text"]
    assert progress.ask_to_stop("stop-job-123", "owner") is False  # it's finished


def test_the_workbench_page_and_stop_button_are_there():
    page = (ROOT / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    for bit in ('id="workbench"', 'id="nav-workbench" hidden', 'id="work-stop"', "/api/workbench/changes",
                "'Line ' + l.line + ' ' + l.kind", "/stop'"):
        assert bit in page, bit


def test_people_see_only_their_own_workbench(settings, sent):
    from fastapi.testclient import TestClient
    from server import app, get_or_create_api_key
    client = TestClient(app)
    headers = {"X-API-Key": get_or_create_api_key()}
    assert client.get("/api/workbench/projects", headers=headers).status_code == 409  # switched off
    workbench.save(on=True)
    assert client.get("/api/workbench/projects", headers=headers).status_code == 200
    assert sent[-1]["person"] == "owner" and sent[-1]["op"] == "projects"
    client.post("/api/workbench/go-back", json={"project": "b", "snapshot": "abc123"}, headers=headers)
    assert sent[-1]["op"] == "undo" and sent[-1]["args"] == {"project": "b", "to": "abc123"}


def test_going_back_twice_after_a_run_that_changed_nothing(home):
    """Found trying stage 2: when the newest change changed no files (a
    program that failed), going back wasn't recorded, so going back again
    went forward instead."""
    page = home / "projects/bakery/index.html"
    do(home, "write", project="bakery", path="index.html", content="one\n")
    do(home, "edit", project="bakery", path="index.html", old="one", new="two")
    do(home, "write", project="bakery", path="check.py", content="print(totl)\n")
    do(home, "run", project="bakery", command="exit 1")
    assert do(home, "undo", project="bakery")["went_back_to"] == "Before adding check.py"
    assert not (home / "projects/bakery/check.py").exists() and page.read_text() == "two\n"
    assert do(home, "undo", project="bakery")["went_back_to"] == "Before changing index.html"
    assert page.read_text() == "one\n"
    labels = [s["label"] for s in do(home, "snapshots", project="bakery")["snapshots"]][:2]
    assert labels == ["Before going back to: Before changing index.html", "Before going back to: Before adding check.py"]
