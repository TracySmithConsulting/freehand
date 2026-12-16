"""What GitHub's code scanning found when it was switched on (Dec 2026):
a delete that could reach the whole vault, and patterns that took many
seconds on a long message made for it."""
import shutil
import time

import pytest

from core import gateway
from core.tools import apps, own_email, workbench


@pytest.mark.parametrize("name", ["%2e%2e", "%2e", "..%5c..", "someone-else"])
def test_only_known_agents_imports_can_be_removed(monkeypatch, name):
    import core.agents
    import server
    from fastapi.testclient import TestClient
    touched = []
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: touched.append(a))   # nothing is ever deleted here
    monkeypatch.setattr(core.agents, "remove_import", lambda a: touched.append(a))
    monkeypatch.setitem(server.app.dependency_overrides, server.require_api_key, lambda: None)
    assert TestClient(server.app).delete(f"/api/agents/import/{name}").status_code == 404
    assert touched == []


def test_a_known_agents_imports_can_still_be_removed(monkeypatch):
    import core.agents
    import server
    from fastapi.testclient import TestClient
    removed = []
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: None)
    monkeypatch.setattr(core.agents, "remove_import", lambda a: removed.append(a) or True)
    monkeypatch.setitem(server.app.dependency_overrides, server.require_api_key, lambda: None)
    assert TestClient(server.app).delete("/api/agents/import/hermes").status_code == 200
    assert removed == ["hermes"]


def test_task_and_approve_are_read_as_before():
    task, decide = gateway._task_command, gateway._approval_command
    assert task("/task Water the plants") == ("Water the plants", "")
    assert task("/task  Water the plants  [0 8 * * *]") == ("Water the plants", "0 8 * * *")
    assert task("/task Tidy [the shed] today") == ("Tidy [the shed] today", "")
    assert task("/task [0 8 * * *]") == ("[0 8 * * *]", "")
    assert task("/task") is None and task("/tasks x") is None and task("/task two\nlines") is None
    assert decide("/approve 5") == ("approve", "5") and decide("/DENY  7") == ("deny", "7")
    assert decide("approve 5") == ("approve", "5") and decide("/approve") == ("approve", "")
    assert decide("/approve it") == ("approve", "it")          # answered with how to use it
    for chat in ("deny it", "approve", "approve 5 please", "/approve 5 now", "approved 5", "approve5"):
        assert decide(chat) is None


def _email(address):
    try:
        own_email.clean({"address": address})
    except own_email.EmailError:
        pass


@pytest.mark.parametrize("check, text", [
    (gateway._approval_command, "/approve" + " " * 60_000 + "a b"),
    (gateway._task_command, "/task a" + " [" * 30_000 + "\nx"),
    (_email, "!@" + "!." * 30_000 + "@"),
    (workbench.SENDS_A_LOGIN.search, "-u\t" + "=" * 60_000),
    (workbench.SENDS_A_LOGIN.search, "http://" + ":" * 60_000),
    (workbench._repo_name, "-" * 60_000 + "!"),
    (apps._shown, "<p>" + "<" * 60_000),
], ids=["approve", "task", "email", "login", "login in an address", "repo", "app preview"])
def test_a_long_message_made_to_be_slow_isnt(check, text):
    start = time.perf_counter()
    check(text)
    assert time.perf_counter() - start < 2   # these took from 1 second to a minute


def test_starting_a_walkthrough_is_read_as_before_and_quickly(monkeypatch):
    from core import walkthroughs
    monkeypatch.setattr(walkthroughs, "_owner", lambda: True)
    monkeypatch.setattr(walkthroughs, "_load", lambda: {})
    monkeypatch.setattr(walkthroughs, "start_walkthrough", lambda about="": ("started", about))
    for text, about in (("start walkthrough", ""), ("Start a walk-through for the shop.", "the shop"),
                        ("start walkthrough: the bank", "the bank"), ("start the walkthrough forms page", "forms page")):
        assert walkthroughs.quick_command(text) == ("started", about), text
    assert walkthroughs.quick_command("start walkthrough of this\nand that") is None   # ordinary chat
    begun = time.perf_counter()
    walkthroughs.quick_command("start walkthrough" + "\t" * 60_000 + "a\nb")
    assert time.perf_counter() - begun < 2


def test_email_addresses_are_checked_as_before():
    import itertools, re
    old = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
    for n in range(8):
        for text in map("".join, itertools.product("a@. ", repeat=n)):
            assert own_email._is_address(text) == bool(old.fullmatch(text)), repr(text)
    assert own_email._is_address("you@yourbusiness.co.za")
    assert not own_email._is_address("a" * 250 + "@b.co")


def test_logins_in_commands_are_still_seen():
    for command in ("curl -u sam:pw https://x.co", "curl --user=sam:pw https://x.co", "curl -u sam: https://x.co",
                    "curl https://sam:pw@x.co/a", "curl -H 'Authorization: Basic x' https://x.co"):
        assert workbench.SENDS_A_LOGIN.search(command), command
    for command in ("sort -u names.txt", "curl https://x.co:8080/a", "git log --user-agent"):
        assert not workbench.SENDS_A_LOGIN.search(command), command
    assert workbench._repo_name("https://github.com/sam/shop.git") == "sam/shop"


def test_an_app_only_gets_back_its_own_cookies():
    sent = workbench.app_request_headers([
        ("Cookie", "other_program=secret; fhapp-basket=2; fhapp-seen=1"), ("Accept", "*/*"), ("X-API-Key", "k")])
    assert sent == {"Cookie": "basket=2; seen=1", "Accept": "*/*"}
    assert workbench.app_request_headers([("cookie", "other_program=secret")]) == {}
