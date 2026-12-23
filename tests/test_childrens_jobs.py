"""A child's scheduled jobs (core/scheduler.py, core/children.py).

In quiet hours a job waits: it isn't run, sent or lost. Before, a one-off
AI job was marked done without running, "it's quiet time" was sent to the
child at night, and reminders and checks didn't look at quiet hours."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from core import agent, agent_config, checks, children, notices, people, schedule_job, scheduler
from tests.test_children import as_person, family  # noqa: F401 (the fixture)

# Quiet from 21:00 to 06:00 in Johannesburg, two hours ahead of UTC.
EVENING = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)    # 18:00
LATE = datetime(2026, 11, 19, 20, 0, tzinfo=timezone.utc)       # 22:00
SMALL_HOURS = datetime(2026, 11, 20, 1, 0, tzinfo=timezone.utc)  # 03:00
SIX = datetime(2026, 11, 20, 4, 0, tzinfo=timezone.utc)         # 06:00


@pytest.fixture
def box(family, monkeypatch):  # noqa: F811
    """What was sent, and what the AI was asked."""
    sent, asked = [], []

    async def deliver(text, title="", target=None, person=None):
        sent.append((person, text))

    async def think(command, *a, **k):
        asked.append(people.current())
        return {"text": "Here it is.", "tools_used": [], "error": None,
                "usage": {"prompt_tokens": 60, "completion_tokens": 40}}
    monkeypatch.setattr(notices, "deliver", deliver)
    monkeypatch.setattr(agent, "_run_agent", think)
    monkeypatch.setattr(scheduler, "_llm_ready", lambda: True)
    return type("Box", (), {"sent": sent, "asked": asked})


def job(who="lerato", kind="do", cron="", at=LATE, action=None):
    if kind == "do":
        action = action or {"type": "remind", "text": "Pack your bag."}
    with as_person(who):
        made = scheduler.create_task("Pack your bag", cron, kind=kind, action=action,
                                     run_at=None if cron else at)
    conn = scheduler._tasks_conn()
    conn.execute("UPDATE tasks SET next_run = ? WHERE id = ?", (scheduler._iso_utc(at), made["id"]))
    conn.commit()
    conn.close()
    return made["id"]


def saved(job_id):
    conn = scheduler._tasks_conn()
    try:
        return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (job_id,)).fetchone())
    finally:
        conn.close()


def limit(**changes):
    s = agent_config._load_settings()
    next(p for p in s["people"] if p["id"] == "lerato").update(changes)
    agent_config._save_settings(s)


def page_found(monkeypatch, usage=None):
    async def run(action, llm_ok=True):
        found = {**action, "state": {"seen": 1}}
        if usage and llm_ok:
            found["last_usage"] = usage
        return ("thought" if llm_ok else "found"), found
    monkeypatch.setattr(checks, "run", run)


@pytest.mark.parametrize("kind", ["do", "think", "check"])
def test_a_one_off_in_quiet_hours_waits_and_then_runs(box, monkeypatch, kind):
    page_found(monkeypatch)
    one = job(kind=kind, action={"check": "page"} if kind == "check" else None)
    for now in (LATE, LATE + timedelta(minutes=1), SMALL_HOURS):
        assert scheduler.run_due_tasks(now=now)["executed"] == 0
    assert box.sent == [] and box.asked == []
    assert saved(one)["status"] == "pending" and saved(one)["next_run"] == scheduler._iso_utc(SIX)
    monkeypatch.setattr(children, "in_quiet_hours", lambda *a: False)
    assert scheduler.run_due_tasks(now=SIX)["executed"] == 1
    assert len(box.sent) == 1 and box.sent[0][0] == "lerato" and saved(one)["status"] == "done"


def test_a_repeating_job_waits_once_and_keeps_its_own_time(box):
    every_night = job(cron="0 22 * * *")
    scheduler.run_due_tasks(now=LATE)
    assert saved(every_night)["next_run"] == scheduler._iso_utc(SIX) and box.sent == []
    assert scheduler.run_due_tasks(now=SIX)["executed"] == 1
    assert saved(every_night)["status"] == "pending"
    assert saved(every_night)["next_run"] == scheduler._iso_utc(LATE + timedelta(days=1))


def test_grown_ups_arent_held_up_by_childrens_waiting_jobs(box):
    """Only a few jobs run at a time, the oldest first."""
    for _ in range(5):
        job()
    job(who="sipho")
    for _ in range(3):
        scheduler.run_due_tasks(now=LATE)
    assert [who for who, _ in box.sent] == ["sipho"]


def test_a_job_isnt_one_of_the_childs_messages(box, monkeypatch):
    monkeypatch.setattr(children, "in_quiet_hours", lambda *a: False)
    limit(daily_messages=1)
    for _ in range(2):
        job(kind="think", at=EVENING)
    assert scheduler.run_due_tasks(now=EVENING)["executed"] == 2
    assert box.asked == ["lerato", "lerato"] and children.messages_today("lerato") == 0
    asyncio.run(agent.run_agent("hello", person="lerato"))
    assert children.messages_today("lerato") == 1
    assert "today's messages" in children.refusal("lerato")


def test_with_the_ai_allowance_used_up_ai_jobs_wait_for_tomorrow_but_reminders_come(box, monkeypatch):
    limit(daily_ai=100)
    children.count_ai({"prompt_tokens": 100}, "lerato", EVENING)
    thinks, reminds = job(kind="think", at=EVENING), job(at=EVENING)
    scheduler.run_due_tasks(now=EVENING)
    assert box.asked == [] and [t for _, t in box.sent] == ["Reminder: Pack your bag."]
    assert saved(reminds)["status"] == "done"
    # Midnight is in quiet hours too, so it's 06:00.
    assert saved(thinks)["status"] == "pending" and saved(thinks)["next_run"] == scheduler._iso_utc(SIX)


def test_a_check_uses_the_childs_allowance_and_still_tells_without_it(box, monkeypatch):
    page_found(monkeypatch, usage={"prompt_tokens": 70, "completion_tokens": 30})
    limit(daily_ai=100)
    for _ in range(2):
        job(kind="check", at=EVENING, action={"check": "page", "then": "think"})
        scheduler.run_due_tasks(now=EVENING)
    assert [t for _, t in box.sent] == ["thought", "found"]
    assert children.ai_today("lerato", EVENING) == 100


def test_quiet_hours_beginning_just_as_a_job_starts_lose_nothing(box, monkeypatch):
    one = job(kind="think", at=EVENING)
    waits = iter([None, SIX])
    monkeypatch.setattr(children, "job_waits_until", lambda *a, **k: next(waits))
    monkeypatch.setattr(children, "refusal", lambda *a, **k: "It's quiet time now.")
    assert scheduler.run_due_tasks(now=EVENING)["executed"] == 0
    assert box.sent == [] and saved(one)["status"] == "pending"
    assert saved(one)["next_run"] == scheduler._iso_utc(SIX)


def test_nobody_elses_jobs_wait(box):
    assert children.job_waits_until("sipho", True, LATE) is None
    assert children.job_waits_until("owner", True, LATE) is None
    assert children.job_waits_until("lerato", True, EVENING) is None


def test_the_child_hears_at_once_that_it_will_wait(box):
    asks = {"type": "remind", "what": "Phone Gogo", "repeat": "daily"}
    with as_person("lerato"):
        said = json.loads(schedule_job.run_tool({**asks, "time": "21:30"}))["summary"]
        assert "Every day at 21:30. That's in quiet hours, so it waits until 06:00, when they end. Free" in said
        assert "quiet" not in json.loads(schedule_job.run_tool({**asks, "time": "17:00"}))["summary"]
    with as_person("sipho"):
        assert "quiet" not in json.loads(schedule_job.run_tool({**asks, "time": "21:30"}))["summary"]


def test_one_jobs_changes_are_saved_before_the_next_one_starts(box, monkeypatch):
    """Otherwise what the second job writes waits on the first."""
    import sqlite3
    from core import database
    seen = []

    async def think(command, *a, **k):
        other = sqlite3.connect(str(database.DB_PATH), timeout=0)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
            seen.append("free")
        except sqlite3.OperationalError as e:
            seen.append(str(e))
        finally:
            other.close()
        return {"text": "", "tools_used": [], "error": None}
    monkeypatch.setattr(agent, "_run_agent", think)
    for _ in range(3):
        job(who="sipho", kind="think")
    scheduler.run_due_tasks(now=LATE)
    assert seen == ["free"] * 3
