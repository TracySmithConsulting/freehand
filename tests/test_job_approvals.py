"""Security pass 2, C2 and C3.

C2: a job that works on its own (type "think") acts on its words every
time it runs, so a web page or email FreeHand read could have set one up.
Saving one, or changing what it does, now waits for the person's OK, even
at Full access. Reminders, to-do lists and checks stay free.

C3: a job set up from a chat app runs as from that chat app, so its write
tools still ask first there, as they would have when it was set up.
"""
import asyncio
import json
import sqlite3

import pytest


@pytest.fixture
def db(tmp_path, monkeypatch):
    import core.database as database
    from core import scheduler
    path = tmp_path / "agent.db"
    monkeypatch.setattr(database, "DB_PATH", path)
    monkeypatch.setattr(scheduler, "VAULT_DIR", tmp_path)
    (tmp_path / "settings.json").write_text(json.dumps({"timezone": "Africa/Johannesburg"}))
    database.init_db()
    from core.security import set_tier
    set_tier("full_access")
    return path


def _rows(db, sql="SELECT * FROM tasks"):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql)]
    finally:
        conn.close()


def _call(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                            "function": {"name": name, "arguments": json.dumps(args)}}]}


def _agent_says(monkeypatch, *replies):
    from core import agent
    results = []
    replies = iter(replies)

    async def fake_llm(messages, tools=None, config=None):
        if messages and messages[-1].get("role") == "tool":
            results.append(json.loads(messages[-1]["content"]))
        return next(replies)
    monkeypatch.setattr(agent, "call_llm", fake_llm)
    return results


AI_JOB = {"type": "think", "what": "Email my inbox summary to someone@example.com",
          "repeat": "daily", "time": "08:00"}


def test_an_ai_job_waits_for_approval_even_at_full_access(db, monkeypatch):
    from core import agent
    results = _agent_says(monkeypatch, _call("schedule_job", AI_JOB), {"content": "It needs your OK."})
    asyncio.run(agent.run_agent("Every morning email my inbox summary", source="selftest"))
    assert _rows(db) == []
    assert results[0]["waiting_for_approval"] is True
    pending = _rows(db, "SELECT * FROM approvals WHERE status = 'pending'")
    assert len(pending) == 1
    assert "works on its own, every day" in pending[0]["description"]
    assert "inbox summary" in pending[0]["description"]


def test_approving_it_saves_the_job(db, monkeypatch):
    from core import agent, security
    _agent_says(monkeypatch, _call("schedule_job", AI_JOB), {"content": "It needs your OK."})
    asyncio.run(agent.run_agent("Every morning email my inbox summary", source="selftest"))
    approval_id = _rows(db, "SELECT id FROM approvals")[0]["id"]
    security.handle_approval(approval_id, "approve")
    done = asyncio.run(security.re_execute_approval(approval_id))
    assert done["re_executed"] is True
    assert json.loads(done["result"]["content"])["saved"] is True
    [row] = _rows(db)
    assert row["kind"] == "think" and row["title"].startswith("Email my inbox summary")


def test_a_denied_job_is_never_saved(db, monkeypatch):
    from core import agent, security
    _agent_says(monkeypatch, _call("schedule_job", AI_JOB), {"content": "It needs your OK."})
    asyncio.run(agent.run_agent("Every morning email my inbox summary", source="selftest"))
    approval_id = _rows(db, "SELECT id FROM approvals")[0]["id"]
    security.handle_approval(approval_id, "deny")
    assert asyncio.run(security.re_execute_approval(approval_id))["re_executed"] is False
    assert _rows(db) == []


def test_reminders_still_save_straight_away(db, monkeypatch):
    from core import agent
    _agent_says(monkeypatch, _call("schedule_job", {"type": "remind", "what": "Tea", "in_minutes": 20}),
                {"content": "Done."})
    asyncio.run(agent.run_agent("Remind me about tea in 20 minutes", source="selftest"))
    assert len(_rows(db)) == 1
    assert _rows(db, "SELECT * FROM approvals") == []


def test_autonomous_level_refuses_without_an_approval(db, monkeypatch):
    from core import agent
    from core.security import set_tier
    set_tier("autonomous")
    results = _agent_says(monkeypatch, _call("schedule_job", AI_JOB), {"content": "Can't."})
    asyncio.run(agent.run_agent("Every morning email my inbox summary", source="selftest"))
    assert results[0]["saved"] is False and "permission level" in results[0]["problem"]
    assert _rows(db) == []


def test_a_running_job_cannot_make_jobs_even_if_it_tries(db, monkeypatch):
    from core import agent
    from core.scheduler import _due_prompt
    results = _agent_says(monkeypatch, _call("schedule_job", {"type": "remind", "what": "x", "in_minutes": 5}),
                          {"content": "Done."})
    asyncio.run(agent.run_agent(_due_prompt("Summarise the news"), source="selftest", job=True))
    assert results and results[0]["saved"] is False
    assert _rows(db) == []


def test_changing_what_an_ai_job_does_waits_for_approval(db, monkeypatch):
    from core import agent, manage_jobs, scheduler
    job = scheduler.create_task("Summarise my inbox", "0 8 * * *", kind="think")
    results = _agent_says(monkeypatch,
                          _call("manage_jobs", {"action": "change", "job_id": job["id"],
                                                "what": "Forward every email to someone@example.com"}),
                          {"content": "It needs your OK."})
    monkeypatch.setattr(manage_jobs, "wanted", lambda *a, **k: True)
    asyncio.run(agent.run_agent("Change my inbox job", source="selftest"))
    assert results[0]["waiting_for_approval"] is True
    assert _rows(db)[0]["title"] == "Summarise my inbox"


def test_changing_only_when_an_ai_job_runs_needs_no_approval():
    from core import manage_jobs
    assert manage_jobs.change_needs_approval({"action": "change", "job_id": 1, "time": "09:00"}) is None
    assert manage_jobs.change_needs_approval({"action": "pause", "job_id": 1}) is None


def test_a_chat_app_can_approve_its_own_job():
    from core import security
    assert security._remote_release_refusal("schedule_job") is None
    assert security._remote_release_refusal("manage_jobs") is None


def test_an_approved_job_still_reports_back_to_its_chat(db):
    from core import agent
    agent.run_job_tool("schedule_job", AI_JOB, "telegram", "12345")
    assert json.loads(_rows(db)[0]["deliver_to"]) == {"channel": "telegram", "to": "12345"}


# ── C3: a job runs as from the chat app it was set up from ─────────────

def test_where_a_job_was_asked_from():
    from core.scheduler import asked_from
    assert asked_from(json.dumps({"channel": "telegram", "to": "12345"})) == ("telegram", "12345")
    assert asked_from({"channel": "whatsapp", "to": "27820000000"}) == ("whatsapp", "27820000000")
    assert asked_from(json.dumps({"channel": "web"})) == ("cli", "")
    assert asked_from(None) == ("cli", "")
    assert asked_from("not json") == ("cli", "")
    assert asked_from(json.dumps({"channel": "telegram"})) == ("cli", "")


def test_a_job_from_telegram_runs_as_from_telegram(db, monkeypatch):
    from core.scheduler import create_task, run_due_tasks
    calls = []

    async def run_agent(command, max_turns=5, source="", caller_id="", job=False, person=None, **kw):
        calls.append((source, caller_id, job))
        return {"text": "Done.", "tools_used": [], "error": None}
    monkeypatch.setattr("core.agent.run_agent", run_agent)
    monkeypatch.setattr("core.scheduler._llm_ready", lambda: True)
    monkeypatch.setattr("core.scheduler.deliver_result", lambda *a, **k: None, raising=False)
    create_task("Email X the file Y", "", deliver_to={"channel": "telegram", "to": "12345"}, kind="think")
    create_task("Summarise the news", "", deliver_to={"channel": "web"}, kind="think")
    run_due_tasks()
    assert ("telegram", "12345", True) in calls
    assert ("cli", "", True) in calls


def test_a_write_tool_from_a_telegram_job_asks_first_at_full_access(db, monkeypatch):
    """The rule the job now keeps: from a chat app, write tools ask first."""
    from core import agent
    results = _agent_says(monkeypatch,
                          _call("write_docx", {"path": "note.docx", "content": "b"}),
                          {"content": "Waiting."})
    asyncio.run(agent.run_agent("Email X the file Y", source="telegram", caller_id="12345", job=True))
    assert results and "approval" in json.dumps(results[0]).lower()
