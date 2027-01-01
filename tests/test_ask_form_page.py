"""The question form on the page still sends its answers when the steps are
listed under it. 1 January 2027: answers about a job application went nowhere."""
from tests.test_audit_fixes import replay  # noqa: F401

QUESTIONS = {"intro": "", "questions": [{"question": "Which evenings?", "options": ["All", "Some"], "multiple": False}]}


def test_answers_are_sent_when_the_steps_are_shown_too(replay, tmp_path):  # noqa: F811
    out = replay(tmp_path, [
        {"waitMs": 200}, {"set": ["command-input", "Help me apply"]}, {"submit": "command-form"}, {"waitMs": 2600},
        {"set": ["command-input", ""]}, {"click": ".ask-option input"}, {"click": ".ask-form button"}, {"waitMs": 300}],
        "({steps: !!document.querySelector('.tools-toggle'),"
        " error: (document.querySelector('.ask-form .error') || {}).textContent,"
        " asked: document.getElementById('command-response').textContent,"
        " posts: window.__fetchLog.filter(k => k === '/api/agent/command POST').length})",
        responses={"/api/agent/command POST": {"__wait": 2200, "text": "Which?", "questions": QUESTIONS,
                                               "tools_used": [], "error": None},
                   "/api/agent/progress/*": {"steps": ["Thinking about your message", "Looking up a tool"]}})
    assert out.get("threw") is None and out["stepError"] is None
    assert out["steps"] and out["posts"] == 2 and "Which evenings? All" in out["asked"], out


def test_nothing_rebuilds_the_reply():
    from tests.test_audit_fixes import PAGE
    assert "responseEl.innerHTML +=" not in PAGE
