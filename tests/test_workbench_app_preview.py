"""Seeing a web app that runs in the workbench with its own server
(docs/design/coding.md, "Seeing a running web app").

- workbench/service.py: a visit is passed on only to the person's own port,
  and only while their own program listens there.
- core/tools/workbench.py: links to a running app, links in its pages that
  start with / going back through the link, cookies kept to the link.
- server.py: the route, fenced off like pages made of files.
"""
import asyncio
import base64
import importlib.util
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from core import agent_config, people
from core.tools import workbench

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(f"workbench_app_{name}", ROOT / "workbench" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


service = _load("service")


# ── The workbench passes a visit on ───────────────────────────────────

class App(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _answer(self, body: bytes, status=200, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/old":
            return self._answer(b"", 302, [("Location", f"http://127.0.0.1:{self.server.server_port}/new")])
        self._answer(f"<a href='/menu'>Menu</a> path={self.path} host={self.headers['Host']}".encode())

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        self._answer(b"got " + self.rfile.read(size))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def running(tmp_path, monkeypatch):
    """Sam's app on Sam's first port, as the service sees it."""
    port = free_port()
    monkeypatch.setattr(service, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(service, "PEOPLE_FILE", tmp_path / "people.json")
    monkeypatch.setattr(service, "PORT_BASE", port)
    service.person_home("sam")      # Sam's user, so Sam's ports start at `port`
    service.person_home("kim")
    monkeypatch.setattr(service, "_own_listening", lambda uid: [port] if uid == service._uid_of("sam") else [])
    server = ThreadingHTTPServer(("127.0.0.1", port), App)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield port
    server.shutdown()


def visit(person, **args):
    return service.handle(person, "visit", args, 10**9)


def test_a_visit_reaches_the_persons_own_app(running):
    got = visit("sam", port=running, method="GET", path="/shop?x=1", headers={"Accept": "text/html"})
    assert got["status"] == 200
    page = base64.b64decode(got["data"]).decode()
    assert "path=/shop?x=1" in page and f"host=127.0.0.1:{running}" in page
    posted = visit("sam", port=running, method="POST", path="/order", headers={"Content-Type": "text/plain"},
                   body=base64.b64encode(b"two buns").decode())
    assert base64.b64decode(posted["data"]) == b"got two buns"
    assert visit("sam", port=running, path="/old")["status"] == 302


def test_only_their_own_port_and_only_while_theirs_listens(running, monkeypatch):
    assert "isn't one of this person's" in visit("kim", port=running)["error"]          # Sam's port, not Kim's
    assert "isn't one of this person's" in visit("sam", port=running + 10)["error"]
    monkeypatch.setattr(service.os.path, "isdir", lambda p: True)                         # as on Linux
    monkeypatch.setattr(service, "_own_listening", lambda uid: [])
    assert "Nothing of theirs is running" in visit("sam", port=running)["error"]


def test_odd_requests_are_not_passed_on(running):
    assert "can't be passed on" in visit("sam", port=running, method="CONNECT")["error"]
    assert "can't be passed on" in visit("sam", port=running, path="http://elsewhere/")["error"]
    assert "can't be passed on" in visit("sam", port=running, path="/a\r\nX-Evil: 1")["error"]


def test_an_app_that_isnt_answering_says_so(tmp_path, monkeypatch):
    port = free_port()
    monkeypatch.setattr(service, "PEOPLE", tmp_path / "people")
    monkeypatch.setattr(service, "PEOPLE_FILE", tmp_path / "people.json")
    monkeypatch.setattr(service, "PORT_BASE", port)
    service.person_home("sam")
    monkeypatch.setattr(service, "_own_listening", lambda uid: [port])
    assert "didn't answer" in visit("sam", port=port)["error"]


# ── Links, and what's passed back ─────────────────────────────────────

def test_app_links_and_file_links_are_kept_apart(monkeypatch):
    monkeypatch.setattr(workbench, "_link_key", lambda: b"k" * 32)
    app = workbench.make_token("sam", "shop", port=30010)
    files = workbench.make_token("sam", "shop")
    assert workbench.read_app_token(app) == ("sam", "shop", 30010)
    assert workbench.read_token(app) is None
    assert workbench.read_app_token(files) is None
    broken = app[:-2]
    fixed = workbench.fix_links(f"Open http://x/workbench-app/{broken}/ now", "sam")
    assert workbench.read_app_token(fixed.split("/workbench-app/")[1].split("/")[0]) == ("sam", "shop", 30010)


def test_links_that_start_with_a_slash_go_back_through_the_link():
    prefix = "/workbench-app/T/"
    page = (b"<link href=\"/static/a.css\"><img src='/logo.png'><form action=/order>"
            b"<a href=\"//cdn.example/x.js\">cdn</a><a href=\"menu\">rel</a><div style=\"background:url(/bg.png)\">")
    out = workbench.app_body(page, "text/html; charset=utf-8", prefix)
    assert b'href="/workbench-app/T/static/a.css"' in out and b"src='/workbench-app/T/logo.png'" in out
    assert b"action=/workbench-app/T/order" in out and b"url(/workbench-app/T/bg.png)" in out
    assert b'href="//cdn.example/x.js"' in out and b'href="menu"' in out
    assert workbench.app_body(b"a{background:url('/x.png')}", "text/css", prefix) == \
        b"a{background:url('/workbench-app/T/x.png')}"
    assert workbench.app_body(b'{"href":"/x"}', "application/json", prefix) == b'{"href":"/x"}'


def test_redirects_and_cookies_stay_with_the_link():
    out = dict(workbench.app_answer_headers([
        ("Location", "http://127.0.0.1:30010/thanks"), ("Set-Cookie", "basket=2; Path=/; Domain=example.com; HttpOnly"),
        ("Content-Security-Policy", "none"), ("Server", "Werkzeug")], "/workbench-app/T/", 30010))
    assert out["Location"] == "/workbench-app/T/thanks"
    assert out["Set-Cookie"] == "fhapp-basket=2; HttpOnly; Path=/workbench-app/T/"
    assert "Content-Security-Policy" not in out and "Server" not in out
    assert dict(workbench.app_answer_headers([("Location", "https://example.com/")], "/p/", 1))["Location"] == \
        "https://example.com/"


@pytest.fixture
def freehand(monkeypatch, tmp_path):
    store = {"workbench": {"enabled": True}, "people": [{"id": "lulu", "name": "Lulu", "role": "child"}]}
    monkeypatch.setattr(agent_config, "_load_settings", lambda: json.loads(json.dumps(store)))
    monkeypatch.setattr(agent_config, "VAULT_DIR", tmp_path)
    sent = []
    answers = {"app_ports": {"ports": [30000]}}

    async def fake_post(body):
        sent.append(body)
        return answers.get(body["op"]) or {
            "status": 200, "data": base64.b64encode(b"<a href='/menu'>Menu</a>").decode(),
            "headers": [["Content-Type", "text/html"], ["Set-Cookie", "s=1; Path=/"], ["X-Powered-By", "x"]]}
    monkeypatch.setattr(workbench, "_post", fake_post)
    return sent, answers


def test_showing_a_running_app_gives_a_link(freehand):
    sent, answers = freehand
    shown = asyncio.run(workbench.use("workbench_show", {"project": "shop", "app": True}))
    assert "/workbench-app/" in shown["url"] and shown["port"] == 30000
    assert shown["said"].startswith("Here's the running app")
    answers["app_ports"] = {"ports": []}
    assert "No app of the person's is running" in asyncio.run(workbench.show_app("shop"))["error"]
    answers["app_ports"] = {"ports": [30000, 30001]}
    assert "Say which port" in asyncio.run(workbench.show_app("shop"))["error"]
    assert asyncio.run(workbench.show_app("shop", 30001))["port"] == 30001
    assert "Nothing is listening on port 30005" in asyncio.run(workbench.show_app("shop", 30005))["error"]


def test_the_app_opens_fenced_off_from_freehand(freehand):
    from fastapi.testclient import TestClient
    from server import app
    sent, _ = freehand
    client = TestClient(app)
    token = workbench.make_token("owner", "shop", port=30000)
    page = client.post(f"/workbench-app/{token}/order/now?x=1", content=b"two", headers={
        "Content-Type": "text/plain", "X-Api-Key": "secret", "Authorization": "Bearer secret"})
    assert page.status_code == 200
    assert "sandbox allow-scripts" in page.headers["content-security-policy"]
    assert page.headers["access-control-allow-origin"] == "null"
    assert page.text == f"<a href='/workbench-app/{token}/menu'>Menu</a>"
    assert page.headers["set-cookie"] == f"fhapp-s=1; Path=/workbench-app/{token}/"
    assert "x-powered-by" not in page.headers
    visit_ = sent[-1]
    assert visit_["person"] == "owner" and visit_["op"] == "visit"
    assert visit_["args"]["path"] == "/order/now?x=1" and visit_["args"]["method"] == "POST"
    assert base64.b64decode(visit_["args"]["body"]) == b"two"
    sent_on = {k.lower() for k in visit_["args"]["headers"]}
    assert "content-type" in sent_on and not sent_on & {"x-api-key", "authorization", "host"}   # FreeHand's keys never go on
    assert client.options(f"/workbench-app/{token}/x").status_code == 204
    files_token = workbench.make_token("owner", "shop")
    assert client.get(f"/workbench-app/{files_token}/").status_code == 404
    assert client.get(f"/workbench-view/{token}/").status_code == 404
    lulu = workbench.make_token("lulu", "shop", port=30000)
    assert client.get(f"/workbench-app/{lulu}/").status_code == 403
