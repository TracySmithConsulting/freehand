"""When someone asks FreeHand to make a program and the workbench is off
(Dec 2026): it says how to switch it on, instead of "I can't" or a
workaround. Only when the words are about programs, so other messages
cost nothing more."""
from __future__ import annotations

import asyncio

import pytest

from core import agent
from core.tools import workbench


@pytest.fixture
def seen(monkeypatch):
    prompts = []

    async def fake_llm(messages, tools=None, config=None):
        prompts.append(messages[0]["content"])
        return {"content": "OK.", "_usage": {"prompt_tokens": 1, "completion_tokens": 1}}
    monkeypatch.setattr(agent, "call_llm", fake_llm)
    return prompts


def test_the_owner_is_told_where_the_switch_is(seen):
    workbench.save(on=False)
    asyncio.run(agent.run_agent("Build me an app that makes music bingo cards"))
    assert "Writing and running programs" in seen[-1] and "Let FreeHand write and run programs" in seen[-1]
    assert "Show all settings and tools" in seen[-1]


def test_other_messages_carry_nothing_extra(seen):
    workbench.save(on=False)
    asyncio.run(agent.run_agent("What's the weather like tomorrow?"))
    assert "Making and running programs" not in seen[-1]


def test_switched_on_there_is_no_note():
    workbench.save(on=True)
    try:
        assert workbench.off_note() == ""
    finally:
        workbench.save(on=False)


def test_a_member_is_told_to_ask_the_owner_and_a_child_is_let_down_kindly(monkeypatch):
    from core import children
    workbench.save(on=False)
    member = workbench.off_note("thandi")
    assert "the owner of this FreeHand can switch it on" in member and "Show all settings" not in member
    monkeypatch.setattr(children, "is_child", lambda person=None: True)
    assert "isn't for children" in workbench.off_note("sam")
