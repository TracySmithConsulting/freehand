"""Security pass 2, C4 (DNS rebinding): the browser goes out only through
FreeHand's own proxy, which looks each name up once, checks it, and
connects to exactly the address it checked. A site can't pass the check
with an internet address and then send the browser to this computer."""
import asyncio
import socket
import threading

import pytest

from core.tools import browser, page_proxy


@pytest.fixture
def local_server():
    """A pretend site on this computer: answers HTTP, or echoes a tunnel."""
    seen = []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    srv.settimeout(10)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                try:
                    data = conn.recv(65536)
                except OSError:
                    continue
                seen.append(data)
                if data.startswith(b"GET "):
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\nConnection: close\r\n\r\nprivate")
                else:
                    conn.sendall(b"echo:" + data)

    threading.Thread(target=serve, daemon=True).start()
    yield srv.getsockname()[1], seen
    srv.close()


@pytest.fixture
def names(monkeypatch):
    """Pretend name lookups, counted."""
    answers, calls = {}, []

    def fake_resolve(host, port):
        calls.append(host)
        return list(answers[host])
    monkeypatch.setattr(page_proxy, "_resolve", fake_resolve)
    return answers, calls


def _through_proxy(request: bytes, then: bytes = b"") -> bytes:
    host, port = page_proxy.address().rsplit("/", 1)[1].split(":")
    with socket.create_connection((host, int(port)), timeout=10) as s:
        s.sendall(request)
        if then:
            first = s.recv(65536)
            s.sendall(then)
            return first + s.recv(65536)
        out = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                return out
            out += chunk


def test_a_name_that_points_at_this_computer_is_refused(local_server, names):
    port, seen = local_server
    answers, _ = names
    answers["rebind.example"] = ["127.0.0.1"]
    out = _through_proxy(f"GET http://rebind.example:{port}/api/console-key HTTP/1.1\r\n"
                         f"Host: rebind.example:{port}\r\n\r\n".encode())
    assert out.startswith(b"HTTP/1.1 403")
    assert seen == []  # never reached


def test_a_name_with_any_private_address_is_refused(names):
    answers, _ = names
    answers["mixed.example"] = ["93.184.215.14", "10.0.0.5"]
    out = _through_proxy(b"CONNECT mixed.example:443 HTTP/1.1\r\nHost: mixed.example:443\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403")


def test_connects_to_exactly_the_address_it_checked(local_server, names, monkeypatch):
    # Pretend this computer counts as the internet, to see where it goes.
    port, seen = local_server
    answers, calls = names
    monkeypatch.setattr(browser, "_blocked_ip", lambda ip: False)
    answers["site.example"] = ["127.0.0.1"]
    out = _through_proxy(f"GET http://site.example:{port}/page?x=1 HTTP/1.1\r\nHost: site.example:{port}\r\n"
                         f"Proxy-Connection: keep-alive\r\nConnection: keep-alive\r\n\r\n".encode())
    assert out.endswith(b"private")
    assert calls == ["site.example"]  # looked up once, and that answer used
    [request] = seen
    assert request.startswith(b"GET /page?x=1 HTTP/1.1\r\n")
    assert f"Host: site.example:{port}".encode() in request
    assert b"Proxy-Connection" not in request and b"Connection: close\r\n" in request
    assert b"keep-alive" not in request.lower()


def test_a_tunnel_goes_to_the_checked_address(local_server, names, monkeypatch):
    port, seen = local_server
    answers, calls = names
    monkeypatch.setattr(browser, "_blocked_ip", lambda ip: False)
    answers["tls.example"] = ["127.0.0.1"]
    out = _through_proxy(f"CONNECT tls.example:{port} HTTP/1.1\r\nHost: tls.example:{port}\r\n\r\n".encode(),
                         then=b"hello")
    assert out.startswith(b"HTTP/1.1 200")
    assert out.endswith(b"echo:hello")
    assert calls == ["tls.example"] and seen == [b"hello"]


def test_a_tunnel_to_a_private_name_is_refused(local_server, names):
    port, seen = local_server
    answers, _ = names
    answers["hindsight"] = ["172.18.0.4"]
    out = _through_proxy(f"CONNECT hindsight:{port} HTTP/1.1\r\n\r\n".encode())
    assert out.startswith(b"HTTP/1.1 403") and seen == []


@pytest.mark.parametrize("first_line", [
    b"GET /relative HTTP/1.1",            # not a proxy request
    b"GET ftp://example.com/ HTTP/1.1",   # not http
    b"CONNECT example.com HTTP/1.1",      # no port
    b"CONNECT example.com:0 HTTP/1.1",
    b"nonsense",
])
def test_odd_requests_are_refused(first_line):
    out = _through_proxy(first_line + b"\r\nHost: example.com\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 400")


def test_ipv6_tunnel_addresses_are_understood():
    assert page_proxy._host_port("[2001:db8::1]:443") == ("2001:db8::1", 443)
    assert page_proxy._host_port("example.com:8443") == ("example.com", 8443)


def test_every_page_goes_through_the_proxy(monkeypatch):
    made = {}

    class Stop(Exception):
        pass

    class FakeBrowser:
        async def new_context(self, **kwargs):
            made.update(kwargs)
            raise Stop

    async def fake_launch(headless=True):
        return FakeBrowser(), "sandboxed"
    monkeypatch.setattr(browser, "page_refusal", lambda url: None)
    monkeypatch.setattr(browser, "_launch_browser", fake_launch)
    with pytest.raises(Stop):
        asyncio.run(browser._get_page("https://example.com/"))
    assert made["service_workers"] == "block"
    assert made["proxy"] == {"server": page_proxy.address(), "bypass": "<-loopback>"}
