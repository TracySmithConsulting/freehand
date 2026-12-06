"""Security pass 2, C4: the browser doesn't send a redirect's next address
through FreeHand's guard, so a page's frame could redirect to this
computer's own services. FreeHand now follows each redirect step itself
and checks every address first. (Checked with a real browser in a
throwaway container on 6 December 2026: before, a frame's redirect showed
a private page's text; after, it doesn't, and ordinary redirects work.)"""

import asyncio
import inspect

from core.tools import browser


class Resp:
    def __init__(self, status, location=None):
        self.status = status
        self.headers = {"location": location} if location else {}


class Route:
    def __init__(self, answers, method="GET"):
        self.answers = dict(answers)
        self.fetched, self.done = [], None
        self.request = type("R", (), {"method": method})()

    async def fetch(self, url, max_redirects=None, method=None):
        assert max_redirects == 0
        self.fetched.append((url, method))
        return self.answers[url]

    async def fulfill(self, response):
        self.done = ("fulfilled", response.status)

    async def abort(self):
        self.done = ("aborted",)


PUBLIC = "https://example.com"


async def _public_only(url):
    return url.startswith(PUBLIC)


def _run(route, url):
    asyncio.run(browser._follow_checked(route, url, _public_only))
    return route


def test_a_redirect_to_a_private_address_is_refused():
    r = _run(Route({f"{PUBLIC}/r": Resp(302, "http://127.0.0.1:8000/api/console-key")}), f"{PUBLIC}/r")
    assert r.done == ("aborted",)
    assert [u for u, _ in r.fetched] == [f"{PUBLIC}/r"]  # never went there


def test_an_ordinary_redirect_is_followed():
    r = _run(Route({f"{PUBLIC}/go": Resp(301, "/page"), f"{PUBLIC}/page": Resp(200)}), f"{PUBLIC}/go")
    assert r.done == ("fulfilled", 200)
    assert [u for u, _ in r.fetched] == [f"{PUBLIC}/go", f"{PUBLIC}/page"]


def test_a_chain_that_ends_somewhere_private_is_refused():
    r = _run(Route({f"{PUBLIC}/a": Resp(302, f"{PUBLIC}/b"),
                    f"{PUBLIC}/b": Resp(307, "http://hindsight:8888/memories")}), f"{PUBLIC}/a")
    assert r.done == ("aborted",)
    assert len(r.fetched) == 2


def test_a_private_first_address_is_never_fetched():
    r = _run(Route({}), "http://192.168.1.1/")
    assert r.done == ("aborted",) and r.fetched == []


def test_endless_redirects_stop():
    r = _run(Route({f"{PUBLIC}/loop": Resp(302, f"{PUBLIC}/loop")}), f"{PUBLIC}/loop")
    assert r.done == ("aborted",)
    assert len(r.fetched) == browser.MAX_REDIRECTS + 1


def test_see_other_switches_to_get():
    r = _run(Route({f"{PUBLIC}/form": Resp(303, "/thanks"), f"{PUBLIC}/thanks": Resp(200)}, method="POST"),
             f"{PUBLIC}/form")
    assert r.fetched[1] == (f"{PUBLIC}/thanks", "GET")


def test_a_broken_fetch_fails_quietly():
    class Broken(Route):
        async def fetch(self, *a, **k):
            raise RuntimeError("net::ERR_CONNECTION_REFUSED")
    r = _run(Broken({}), f"{PUBLIC}/")
    assert r.done == ("aborted",)


def test_pages_block_service_workers_and_check_websockets():
    source = inspect.getsource(browser._get_page)
    assert 'service_workers="block"' in source
    assert "route_web_socket" in source
    assert "_follow_checked" in source
