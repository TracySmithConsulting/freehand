"""FreeHand never goes quiet (Dec 2026). A chord sheet: the model spent its
whole answer thinking and wrote nothing, three times, for minutes; the page
then showed no reply, and "Did you do it?" got "which task do you mean?"."""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from core import agent, agent_config, conversation, long_memory  # noqa: E402
from test_long_answers import FakeSession, service  # noqa: F401  (the fixture) E402

ASK = "Make me a chord sheet"


def thinking(where="usage"):
    message = {"content": ""} if where == "usage" else {"content": "<think>G, then C, or perhaps"}
    usage = {"prompt_tokens": 10, "completion_tokens": 4096}
    if where == "usage":
        usage["completion_tokens_details"] = {"reasoning_tokens": 4096}
    return {"choices": [{"message": message, "finish_reason": "length"}], "usage": usage}


def said(text):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20}}


@pytest.fixture
def chat(monkeypatch):
    monkeypatch.setattr(long_memory, "retain", lambda *a, **k: None)
    monkeypatch.setattr(long_memory, "recall", lambda *a, **k: [])
    return lambda: conversation.history(conversation.conversation_key("", ""))


@pytest.mark.parametrize("where", ["usage", "text"])
def test_all_thinking_and_no_answer_goes_straight_to_the_backup(service, monkeypatch, where):  # noqa: F811
    monkeypatch.setattr(agent_config, "get_llm_chain", lambda: [
        {"provider": "minimax", "model": "M4", "max_tokens": 4096}, {"provider": "ollama_cloud", "model": "backup"}])
    service.answers = [thinking(where), said("G  C  D7")]
    msg = asyncio.run(agent.call_llm([{"role": "user", "content": ASK}]))
    assert msg["content"] == "G  C  D7" and [s["model"] for s in service.sent] == ["M4", "backup"]
    assert msg["_switched"]["reason"] == "it spent its whole answer thinking"


def test_with_no_backup_it_gets_more_room_and_more_time(service, monkeypatch):  # noqa: F811
    waits = []
    post = FakeSession.post

    def spy(self, url, json=None, headers=None, timeout=None):
        waits.append(timeout.total)
        return post(self, url, json=json)
    monkeypatch.setattr(FakeSession, "post", spy)
    service.answers = [thinking(), said("G  C  D7")]
    msg = asyncio.run(agent.call_llm([{"role": "user", "content": ASK}], config={"model": "M4", "max_tokens": 4096}))
    assert msg["content"] == "G  C  D7" and waits == [120, agent.LONG_ANSWER_SECONDS]
    assert [s["max_tokens"] for s in service.sent] == [4096, agent.LONG_ANSWER_TOKENS]


def model(monkeypatch, *answers):
    left, calls = list(answers), []

    async def fake(messages, tools=None, config=None):
        calls.append(messages)
        return dict(left.pop(0) if left else {"content": "", "_usage": {}})
    monkeypatch.setattr(agent, "call_llm", fake)
    return calls


def test_an_empty_answer_is_asked_for_once_more(chat, monkeypatch):
    calls = model(monkeypatch, {"content": "", "_usage": {}}, {"content": "G  C  D7", "_usage": {}})
    out = asyncio.run(agent.run_agent(ASK))
    assert out["text"] == "G  C  D7" and not out["error"] and len(calls) == 2


@pytest.mark.parametrize("answer, why", [
    ({"content": "", "_usage": {}}, agent.NO_ANSWER),
    ({"error": "LLM request timed out (120s)"}, "LLM request timed out (120s)")])
def test_a_failure_is_said_logged_and_remembered(chat, monkeypatch, caplog, answer, why):
    model(monkeypatch, *[answer] * 3)
    out = asyncio.run(agent.run_agent(ASK))
    assert out["error"] == why and not out["text"]
    asked, reply = chat()[-2:]
    assert asked["content"] == ASK and "didn't manage this" in reply["content"] and why in reply["content"]
    assert why in caplog.text and ASK not in caplog.text     # the reason, not what the person wrote


def test_a_crash_is_remembered_too(chat, monkeypatch):
    async def crash(*a, **k):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(agent, "call_llm", crash)
    with pytest.raises(RuntimeError):
        asyncio.run(agent.run_agent(ASK))
    assert "hit a problem" in chat()[-1]["content"] and "secret detail" not in chat()[-1]["content"]


def test_an_empty_scheduled_job_stays_quiet(monkeypatch):
    calls = model(monkeypatch)
    out = asyncio.run(agent.run_agent("Check the news", job=True))
    assert not out["error"] and len(calls) == 1


def test_the_page_says_so_and_gives_the_message_back():
    page = (Path(agent.__file__).parent.parent / "freehand/static/index.html").read_text(encoding="utf-8")
    assert "if (!data.text && !input.value) input.value = value;" in page
    assert "if (data.error && !data.text) showStatus(" in page
