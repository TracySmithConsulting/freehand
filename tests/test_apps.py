"""Any app connected in OpenConnector (core/tools/apps.py), Dec 2026.

Tracy connected WordPress and FreeHand still couldn't post to her blog:
only six apps had tools. These pin the general way: see what a connected
app can do, read straight away, ask before writing or deleting (at every
permission level), never someone else's account, and a request link when
OpenConnector has no actions for an app.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from core import agent, agent_config, people, tool_selection
from core.oauth import open_connector
from core.tools import apps, workbench

ACTIONS = {
    "wordpress": [
        {"id": "wordpress.list_posts", "name": "list_posts", "operationType": "read",
         "description": "List WordPress posts.", "inputSchema": {"type": "object", "properties": {}}},
        {"id": "wordpress.create_post", "name": "create_post", "operationType": "write",
         "description": "Create a WordPress post.",
         "inputSchema": {"type": "object", "required": ["title"], "properties": {
             "title": {"type": "string", "description": "The post title."},
             "content": {"type": "string"},
             "status": {"type": "string", "enum": ["publish", "draft"]}}}},
        {"id": "wordpress.delete_post", "name": "delete_post", "operationType": "destructive",
         "description": "Delete a WordPress post.", "inputSchema": {"type": "object", "properties": {}}},
    ],
    "pi_hole": [],
}


@pytest.fixture
def oc(monkeypatch):
    accounts = [{"service": "wordpress", "label": "default"}, {"service": "pi_hole", "label": "default"},
                {"service": "slack", "label": "thandi-work"}]
    ran = []
    monkeypatch.setattr(open_connector, "list_accounts", lambda: list(accounts))
    monkeypatch.setattr(open_connector, "get_service_actions", lambda app: ACTIONS.get(app, []))
    monkeypatch.setattr(open_connector, "_cached", lambda key, loader: loader())

    def execute(action_id, inputs, connection_name=None, timeout=10.0):
        ran.append((action_id, inputs, connection_name))
        return {"ok": True, "data": {"post": {"id": 42, "link": "https://example.com/?p=42"}}}
    monkeypatch.setattr(open_connector, "execute_action", execute)
    return accounts, ran


def test_what_a_connected_app_can_do(oc):
    found = apps.app_actions("wordpress")
    assert [(a["action"], a["kind"]) for a in found["actions"]] == [
        ("list_posts", "read"), ("create_post", "write"), ("delete_post", "destructive")]
    one = apps.app_actions("wordpress", action="create_post")
    assert one["inputs"]["title"]["required"] and one["inputs"]["status"]["one_of"] == ["publish", "draft"]
    assert [a["action"] for a in apps.app_actions("WordPress", find="delete")["actions"]] == ["delete_post"]
    assert "isn't connected" in apps.app_actions("notion")["error"]


def test_an_app_without_actions_gets_a_request_link(oc):
    found = apps.app_actions("pi_hole")
    assert found["actions"] == [] and "no actions for Pi-hole yet" in found["note"]
    assert found["request_link"].startswith("https://github.com/oomol-lab/open-connector/issues/new?title=Actions+for+Pi-hole")


def test_reading_just_happens_and_writing_asks_saying_what_goes_where(oc):
    _, ran = oc
    assert apps.ask_first({"app": "wordpress", "action": "list_posts"}) is None
    post = {"title": "AI-assisted is not automatically AI slop", "content": "x" * 2000, "status": "publish"}
    asked = apps.ask_first({"app": "wordpress", "action": "create_post", "inputs": post})["ask"]
    lines = asked.splitlines()
    assert lines[0] == "Do this in WordPress: Create a WordPress post."
    assert lines[1] == "Title: AI-assisted is not automatically AI slop" and lines[2] == "It goes live straight away."
    assert "(2000 characters)" in asked
    gone = apps.ask_first({"app": "wordpress", "action": "delete_post", "inputs": {"id": 4}})["ask"]
    assert gone.startswith("Delete in WordPress") and "can't be undone" in gone
    assert "no action called" in apps.ask_first({"app": "wordpress", "action": "hack"})["refuse"]
    done = apps.app_do("wordpress", "create_post", post)
    assert done["done"] and ran == [("wordpress.create_post", post, "default")]


def test_only_the_persons_own_accounts(oc, monkeypatch):
    from core import accounts
    monkeypatch.setattr(accounts, "may_use", lambda account, person: account != "oc:slack:thandi-work" or person == "thandi")
    assert "slack" not in [c["app"] for c in apps.connected("owner")]
    assert "isn't connected for you" in apps.app_do("slack", "post_message", {})["error"]
    # A member can't change a shared account; the owner can.
    monkeypatch.setattr(accounts, "owner_of", lambda account, s=None: "shared")
    token = people.set_current("thandi")
    try:
        assert "only the owner" in apps.ask_first({"app": "wordpress", "action": "create_post"})["refuse"]
        assert apps.ask_first({"app": "wordpress", "action": "list_posts"}) is None
    finally:
        people.reset(token)


@pytest.fixture
def llm(monkeypatch, oc):
    replies, ran = [], []

    async def fake_llm(messages, tools=None, config=None):
        reply = replies.pop(0) if replies else {"content": "Done."}
        return {**reply, "_usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    async def fake_run_tool(name, args):
        ran.append(name)
        return {"content": "{}"}
    monkeypatch.setattr(agent, "call_llm", fake_llm)
    monkeypatch.setattr(agent, "_run_tool", fake_run_tool)
    return replies, ran


def _call(name, args):
    return {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                                            "function": {"name": name, "arguments": json.dumps(args)}}]}


def _pending():
    from core import security
    token = people.set_current("owner")
    try:
        return security.get_pending_approvals()
    finally:
        people.reset(token)


@pytest.mark.parametrize("tier", ["full_access", "semi_autonomous"])
def test_publishing_waits_for_a_yes_at_every_level(llm, monkeypatch, tier):
    from core import security
    monkeypatch.setattr(security, "get_current_tier", lambda: security.PermissionTier(tier))
    replies, ran = llm
    before = len(_pending())
    replies.append(_call("app_do", {"app": "wordpress", "action": "create_post",
                                    "inputs": {"title": "My post", "status": "publish"}}))
    asyncio.run(agent.run_agent("post it to my WordPress blog"))
    assert ran == [] and len(_pending()) == before + 1
    assert "Create a WordPress post" in _pending()[-1]["description"]


def test_reading_an_app_needs_no_yes(llm):
    replies, ran = llm
    replies.append(_call("app_do", {"app": "wordpress", "action": "list_posts"}))
    asyncio.run(agent.run_agent("what's on my blog"))
    assert ran == ["app_do"]


def test_the_tools_come_when_a_connected_app_is_named(oc):
    every = agent_config.list_available_tools()
    names = {t["function"]["name"] for t in tool_selection.select(every, ["Put this on wordpress"], by_topic=True)[0]}
    assert {"app_actions", "app_do"} <= names
    plain, _ = tool_selection.select(every, ["What's the weather?"], by_topic=True)
    assert "app_do" not in {t["function"]["name"] for t in plain}
    assert "apps" in tool_selection.wanted_groups(["publish it on pi_hole"])


def test_freehand_never_asks_for_passwords():
    prompt = agent_config.build_system_prompt()
    assert "Never ask the person to type a password" in prompt and "app_do" in prompt
    assert "Code only" in workbench.WAY_OF_WORKING


@pytest.mark.parametrize("command", [
    "curl -H 'Authorization: Basic abc' https://example.com/wp-json/wp/v2/posts",
    "curl -u pip:xxxx https://example.com/",
    "curl https://pip:secret@example.com/x",
    "curl https://www.tracysmith.co.za/wp-json/wp/v2/types",
    "python3 post.py --application-password abc",
])
def test_the_workbench_wont_carry_a_login_out(command, monkeypatch):
    monkeypatch.setattr(workbench, "_refusal", lambda: None)  # switched on
    asked = asyncio.run(workbench.ask_first("workbench_run", {"project": "p", "command": command, "internet": True}))
    assert "doesn't sign in to the person's sites" in asked["refuse"]


def test_an_ordinary_internet_command_still_just_asks(monkeypatch):
    monkeypatch.setattr(workbench, "_refusal", lambda: None)
    asked = asyncio.run(workbench.ask_first("workbench_run", {"project": "p", "command": "curl -s https://example.com",
                                                              "internet": True}))
    assert "ask" in asked


def test_curly_and_straight_quotes_match_in_edits():
    import docx
    from core import documents
    doc = docx.Document()
    p = doc.add_paragraph("On the other hand, I’ve been dabbling – a lot.")
    assert documents.mismatch(p, "On the other hand, I've been dabbling") == ""
    assert documents._replace_in_paragraph(p, "I've been dabbling - a lot", "I have tried things") == 1
    assert p.text == "On the other hand, I have tried things."


def test_a_post_is_shown_as_its_words_and_a_draft_says_so(oc):
    post = {"content": "<h2>Why</h2><p>I&rsquo;ve <a href='x'>tried</a> it.</p>", "status": "draft", "categories": [5],
            "title": "T"}
    lines = apps.ask_first({"app": "wordpress", "action": "create_post", "inputs": post})["ask"].splitlines()
    assert lines[1:] == ["Title: T", "It's saved as a draft, not published.", "Content: Why I\u2019ve tried it.",
                         "Categories: [5]"]


def test_after_approving_freehand_says_what_happened():
    from core import progress, security
    done = {"re_executed": True, "tool": "app_do", "result": {"content": json.dumps(
        {"app": "wordpress", "done": True, "result": {"post": {"id": 193, "link": "https://example.com/my-post/"}}})}}
    assert security.outcome_words(done) == "Done in WordPress. It's at https://example.com/my-post/"
    failed = {"re_executed": True, "tool": "app_do", "result": {"content": json.dumps(
        {"error": "WordPress said no: Sorry, you are not allowed to create posts."})}}
    assert security.outcome_words(failed) == "It didn't work: WordPress said no: Sorry, you are not allowed to create posts."
    assert security.outcome_words({"re_executed": True, "tool": "send_email", "result": {"content": "{}"}}) == "Done."
    assert security.outcome_words({"re_executed": False, "reason": "x"}) == ""
    assert progress.describe_tool("app_actions", {"app": "wordpress"}) == "Looking at what WordPress can do"
    assert progress.describe_tool("app_do", {"app": "wordpress", "action": "create_post"}) == "In WordPress: create post"


def test_a_narrow_search_says_what_each_action_needs(oc):
    found = apps.app_actions("wordpress", find="create")["actions"]
    assert [a["action"] for a in found] == ["create_post"] and found[0]["inputs"]["title"]["required"]
    assert "inputs" not in apps.app_actions("wordpress")["actions"][0]


def test_a_full_request_doesnt_borrow_tools_from_earlier_messages():
    blog = 'Please publish my blog post "AI-assisted apps - blog post (with links).docx" from my work folder to my WordPress blog.'
    night_before = ["Search the web for that video and open the page", "Check my email for the link"]
    assert tool_selection.about(blog, night_before) == [blog]
    assert tool_selection.about("and post it there", night_before) == ["and post it there", *night_before]
    assert "workbench" not in tool_selection.wanted_groups([blog])
    assert "workbench" in tool_selection.wanted_groups(["Build me an app that plays music bingo"])
