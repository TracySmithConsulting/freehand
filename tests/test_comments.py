"""Comments on the person's own pages, through Buffer (core/comments.py).

Buffer is a pretend one here: what it's asked is kept, and it answers from
a list of comments."""
import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest

from core import agent, checks, comments, manage_jobs, schedule_job, scheduler, security, team
from core.security import PermissionTier

KEY = "buffer-SECRET-key"


def run(coro):
    return asyncio.run(coro)


def item(cid, who, text, **more):
    return {"__typename": "Comment", "id": cid, "text": text, "parentId": None, "isOwnEngagement": False,
            "publishedAt": f"2026-12-0{cid[-1]}T10:00:00.000Z", "publicUrl": "", "serviceType": "facebook",
            "status": "unreplied", "author": {"name": who, "username": who.lower()}, "postId": "p1",
            "isDeleted": False, **more}


class Buffer:
    def __init__(self):
        self.comments, self.mentions, self.asked, self.sent = [], [], [], []
        self.refuse = None          # (status, code) for everything
        self.no_mentions = False
        self.reply = {"__typename": "ReplyToEngagementSuccess"}
        self.drop_reply = False

    async def post(self, key, body):
        q, v = body["query"], body["variables"]
        self.asked.append(q)
        if self.refuse:
            return self.refuse[0], {"data": None, "errors": [{"message": "x", "extensions": {"code": self.refuse[1]}}]}
        if "account" in q:
            return 200, {"data": {"account": {"organizations": [{"id": "org1"}]}}}
        if "channels(" in q:
            return 200, {"data": {"channels": [{"name": "tsc", "displayName": "Tracy's page", "service": "facebook"}]}}
        if "replyToEngagement" in q:
            if self.drop_reply:
                return None, None
            self.sent.append(v["i"])
            return 200, {"data": {"replyToEngagement": self.reply}}
        if "PostInput" in q:
            return 200, {"data": {name: {"text": "My new app\nis here"} for name in v}}
        if self.no_mentions and any(n.startswith("mention") for n in v):
            return 200, {"data": None, "errors": [{"message": "no", "extensions": {"code": "BAD_USER_INPUT"}}]}
        return 200, {"data": {n: {"edges": [{"node": c} for c in (
            self.mentions if n.startswith("mention") else self.comments)]} for n in v}}


@pytest.fixture
def buffer(monkeypatch):
    b = Buffer()
    monkeypatch.setattr(comments, "_post", b.post)
    b.comments = [item("c1", "Gary", "Would love to chat about this"), item("c2", "Maureen", "Very proud of you")]
    assert run(comments.save_key("owner", KEY))["saved"]
    b.asked.clear()
    return b


@pytest.fixture
def ai(monkeypatch):
    holder = {"calls": [], "answer": "1. Thank you, Maureen!\n2. Hi Gary, let's chat."}

    async def fake(messages, *a, **k):
        holder["calls"].append((messages, a, k))
        return {"content": holder["answer"], "_usage": {"prompt_tokens": 5, "completion_tokens": 5}}
    monkeypatch.setattr(agent, "call_llm", fake)
    return holder


# ── The key ───────────────────────────────────────────────────────────

def test_the_key_is_checked_and_kept_locked_away(buffer):
    got = comments.status("owner")
    assert got["saved"] and got["pages"] == ["Tracy's page on Facebook"] and "key" not in got
    assert "SECRET" not in comments._keys_path().read_text(encoding="utf-8")
    assert not comments.connected("sam")  # one person's key isn't anyone else's
    assert comments.forget_key("owner")["saved"] is False


@pytest.mark.parametrize("refuse, words", [((401, "UNAUTHORIZED"), "didn't accept"), ((200, "FORBIDDEN"), "isn't allowed"),
                                           ((429, "RATE_LIMIT_EXCEEDED"), "wait")])
def test_a_key_that_doesnt_work_isnt_saved(buffer, refuse, words):
    comments.forget_key("owner")
    buffer.refuse = refuse
    assert words in run(comments.save_key("owner", "another"))["error"]
    assert "whole" in run(comments.save_key("owner", "two words"))["error"]
    assert not comments.connected("owner")


def test_someone_leaving_takes_their_key_and_comments(buffer):
    run(comments.list_comments())
    comments.forget("owner")
    assert not comments.connected("owner") and comments._known("owner", "c1") is None


# ── The check ─────────────────────────────────────────────────────────

def test_the_first_check_tells_about_the_ones_already_waiting_then_only_new_ones(buffer):
    text, kept = run(checks.run({"check": "comments"}))
    assert text.startswith("You have 2 new comments.")
    assert 'Gary commented on Facebook: "Would love to chat about this"' in text
    assert 'On your post: "My new app is here"' in text and "before you say yes" in text
    buffer.asked.clear()
    assert run(checks.run(kept))[0] == ""
    assert len(buffer.asked) == 1  # a quiet hour is one request
    buffer.comments.append(item("c3", "Andrew", "Congrats!"))
    text, _ = run(checks.run(json.loads(json.dumps(kept))))
    assert text.startswith("You have a new comment.") and "Andrew" in text and "Gary" not in text


def test_a_comment_still_waiting_after_two_days_is_mentioned_once_more(buffer, monkeypatch):
    _, kept = run(checks.run({"check": "comments"}))
    start = comments._now()
    monkeypatch.setattr(comments, "_now", lambda: start + timedelta(days=1))
    assert run(checks.run(kept))[0] == ""
    monkeypatch.setattr(comments, "_now", lambda: start + timedelta(days=2, minutes=1))
    text, kept = run(checks.run(kept))
    assert text.startswith("These 2 comments are still waiting")
    monkeypatch.setattr(comments, "_now", lambda: start + timedelta(days=9))
    assert run(checks.run(kept))[0] == ""


def test_own_answered_and_deleted_comments_arent_waiting(buffer):
    buffer.comments = [item("c1", "Gary", "Hi"), item("c2", "Tracy", "Hello Gary", isOwnEngagement=True, parentId="c1"),
                       item("c3", "Spam", "Buy", isDeleted=True), item("c4", "Ann", "Hi", status="replied")]
    assert run(comments.waiting()) == []


def test_pages_without_mentions_still_get_their_comments(buffer):
    buffer.no_mentions = True
    assert len(run(comments.waiting())) == 2


def test_replies_are_suggested_with_one_ai_call_that_has_no_tools(buffer, ai):
    text, kept = run(checks.run({"check": "comments", "then": "think", "instructions": "Friendly"}))
    assert len(ai["calls"]) == 1 and ai["calls"][0][1:] == ((), {})
    assert "Friendly" in ai["calls"][0][0][1]["content"] and kept["last_usage"]
    assert 'A reply you could use: "Thank you, Maureen!"' in text
    assert "Very proud of you" in text  # their own words are always there
    run(checks.run(kept))
    assert len(ai["calls"]) == 1  # nothing new, no AI
    listed = run(comments.list_comments())["comments"]
    assert {c["from"]: c["suggested_reply"] for c in listed}["Gary"] == "Hi Gary, let's chat."


def test_a_comment_that_shouldnt_be_answered_gets_no_reply(buffer, ai):
    ai["answer"] = "1. NONE\n2. Hi Gary!"
    text, _ = run(checks.run({"check": "comments", "then": "think"}))
    assert text.count("A reply you could use") == 1


def test_without_ai_or_when_it_fails_the_comments_still_come(buffer, ai, monkeypatch):
    text, _ = run(checks.run({"check": "comments", "then": "think"}, llm_ok=False))
    assert "Gary" in text and not ai["calls"]

    async def broken(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(agent, "call_llm", broken)
    assert "Gary" in run(checks.run({"check": "comments", "then": "think"}))[0]


def test_when_buffer_is_away_the_check_says_so_and_forgets_nothing(buffer):
    buffer.refuse = (500, "UNEXPECTED")
    with pytest.raises(checks.CheckError, match="Buffer answered with an error"):
        run(checks.run({"check": "comments"}))


# ── Setting it up ─────────────────────────────────────────────────────

def test_the_job_checks_every_hour_and_suggests_replies_unless_told_not_to(buffer):
    job = schedule_job.build({"type": "check_comments"})
    assert job["cron"] == "0 * * * *" and job["title"] == "New comments on my pages"
    assert job["action"]["check"] == "comments" and job["action"]["then"] == "think"
    assert schedule_job.build({"type": "check_comments", "then": "tell"})["action"]["then"] == "tell"
    said = json.loads(schedule_job.run_tool({"type": "check_comments", "what": "Comments"}))
    assert said["saved"] and "already waiting" in said["summary"]


def test_without_a_key_the_job_isnt_saved():
    said = json.loads(schedule_job.run_tool({"type": "check_comments", "what": "Comments"}))
    assert said["saved"] is False and "Connections" in said["problem"]


def test_changing_when_it_checks_keeps_what_it_has_told(buffer):
    action = {"type": "check", "check": "comments", "then": "tell", "state": {"told": {"c1": {"at": "x"}}}}
    made = scheduler.create_task("Comments", "0 * * * *", kind="check", action=action)
    row = next(r for r in manage_jobs._rows() if r["id"] == made["id"])
    manage_jobs.change(row, {"repeat": "daily", "time": "08:00"})
    row = next(r for r in manage_jobs._rows() if r["id"] == made["id"])
    kept = json.loads(row["action"])
    assert row["cron_schedule"] == "0 8 * * *" and kept["check"] == "comments" and "c1" in kept["state"]["told"]


# ── Answering ─────────────────────────────────────────────────────────

def test_the_approval_shows_the_comment_as_buffer_sent_it(buffer):
    run(comments.list_comments())
    shown = agent.describe_action("reply_to_comment", {"comment_id": "c1", "text": "Let's chat!"})
    assert "Reply to Gary on Facebook, where everyone can read it." in shown
    assert "Would love to chat about this" in shown and shown.endswith("Let's chat!")


def test_a_reply_goes_out_once(buffer):
    run(comments.list_comments())
    assert run(comments.reply("c1", "Let's chat!"))["posted"]
    assert buffer.sent == [{"engagementId": "c1", "engagementType": "comment", "text": "Let's chat!"}]
    assert "already has an answer" in run(comments.reply("c1", "Again"))["error"]
    assert [c["id"] for c in run(comments.waiting())] == ["c2"]  # even before Buffer catches up


def test_replies_that_cant_be_posted_say_why(buffer):
    run(comments.list_comments())
    assert "doesn't know that comment" in run(comments.reply("nope", "Hi"))["error"]
    assert "gap" in run(comments.reply("c1", "It costs [the answer]."))["error"]
    buffer.reply = {"__typename": "LimitReachedError", "message": "Daily limit"}
    assert "Buffer says: Daily limit" in run(comments.reply("c1", "Hi"))["error"]
    buffer.drop_reply = True
    assert "posted twice" in run(comments.reply("c1", "Hi"))["error"]


@pytest.mark.parametrize("tier", [PermissionTier.SEMI_AUTONOMOUS, PermissionTier.FULL_ACCESS])
def test_replying_waits_for_a_yes_at_every_level(buffer, monkeypatch, tier):
    run(comments.list_comments())
    monkeypatch.setattr(security, "get_current_tier", lambda: tier)
    replies = [{"content": "", "tool_calls": [{"id": "1", "function": {"name": "reply_to_comment", "arguments": json.dumps(
        {"comment_id": "c1", "text": "Let's chat!"})}}]}, {"content": "Waiting for your OK."}]

    async def fake(*a, **k):
        return replies.pop(0)
    monkeypatch.setattr(agent, "call_llm", fake)
    run(agent.run_agent("Answer Gary's comment"))
    assert buffer.sent == []
    assert any("Reply to Gary" in json.dumps(a, default=str) for a in security.get_pending_approvals())


def test_a_team_member_cant_be_told_to_just_reply():
    m = team.save({"name": "Sam", "job": "Comments", "tools": ["comments"], "auto_tools": ["reply_to_comment"]})
    assert m["auto_tools"] == []


def test_the_page_has_the_key_box_and_the_job():
    page = (Path(comments.__file__).parent.parent / "freehand/static/index.html").read_text(encoding="utf-8")
    for bit in ('type="password" id="pc-key"', '<label for="pc-key">', 'id="pc-state" role="status"',
                'name="job-type" value="check_comments"'):
        assert bit in page
