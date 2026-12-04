"""A new Windows user's first message failed with a 401 (Dec 2026).

Jeffrey installed FreeHand, was never shown the welcome setup, and his
first message came back as "401". Two causes:
- on the very first visit the welcome asked FreeHand whether it was needed
  before the page had signed itself in, got "not signed in", and stayed
  hidden;
- with no model set up, FreeHand tried OpenAI with no key anyway, and
  showed the service's 401.
"""
import asyncio
import re
from pathlib import Path

from aiohttp import web

from core import agent, agent_config

ROOT = Path(__file__).resolve().parent.parent


def run(coro):
    return asyncio.run(coro)


def test_with_no_model_it_says_where_to_set_one_up(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("no AI service should be tried")
    monkeypatch.setattr(agent, "_call_one", never)
    assert agent_config.get_llm_chain() == []
    said = run(agent.call_llm([{"role": "user", "content": "Hello"}]))
    assert said == {"error": agent.NO_MODEL}
    assert "AI model page" in agent.NO_MODEL and "welcome setup" in agent.NO_MODEL


def test_a_refused_key_says_what_to_do():
    async def go():
        app = web.Application()

        async def refuse(request):
            return web.json_response({"error": {"message": "Incorrect API key provided"}}, status=401)
        app.router.add_post("/v1/chat/completions", refuse)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            return await agent.call_llm([{"role": "user", "content": "Hello"}], config={
                "provider": "custom", "model": "m", "api_key": "sk-wrong",
                "base_url": f"http://127.0.0.1:{port}/v1"})
        finally:
            await runner.cleanup()
    said = run(go())
    assert said["error"].startswith("Your AI service didn't accept FreeHand's key (error 401).")
    assert "AI model page" in said["error"]


def test_the_welcome_is_checked_only_after_the_page_signs_in():
    page = (ROOT / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    welcome = page[page.index("// ---- The first-run setup"):page.index("// ---- Was FreeHand updated")]
    # Not asked while the script loads: only from the function...
    assert "window.checkWelcome = function() {" in welcome
    assert re.search(r"\n {8}apiFetch\('/api/setup'\)", welcome) is None
    # ...which runs once the console has its key and knows it's the owner.
    init = page[page.index("// ---- Init ----"):]
    signed_in = init.index("ensureConsoleKey()")
    assert init.index("if (me.owner && window.checkWelcome) window.checkWelcome();") > signed_in


def test_every_request_waits_for_the_page_to_sign_in():
    page = (ROOT / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    assert "return signInReady.then(function() { return apiFetchNow(url, options); });" in page
    # Released once the console has its key (or signing in failed), never left hanging.
    assert ".then(function() { signInDone(); }, function() { signInDone(); }).then(whoAmI)" in page
    assert "setTimeout(done, 8000)" in page
