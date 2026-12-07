"""The browser's only way out to the internet (security pass 2, C4).

FreeHand checks every address a page asks for: it must be on the
internet, not this computer, the local network or Docker's services
(core/tools/browser.py). But a check looks a name up, and the browser
then looks it up again to connect. A site that changes its answer in
between ("DNS rebinding") could pass the check with an internet address
and then send the browser to this computer.

So the browser goes through this small proxy, inside FreeHand. For
every connection it looks the name up once, refuses it unless every
address is on the internet, and connects to exactly the address it
checked. The browser never looks names up itself.

It listens on this computer only (127.0.0.1), on a port picked when
FreeHand first opens a page, and only ever connects to internet
addresses, so it's no use to anything else.
"""
from __future__ import annotations

import asyncio
import socket
import threading
from typing import Optional
from urllib.parse import urlsplit

TIMEOUT = 30  # seconds to send the request's first lines, or to connect
MAX_HEAD = 64 * 1024

_lock = threading.Lock()
_port: Optional[int] = None


def _resolve(host: str, port: int) -> list:
    return [info[4][0] for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)]


def checked_address(host: str, port: int) -> Optional[str]:
    """The one address to connect to, or None if the name isn't wholly on
    the internet (or can't be found)."""
    from core.tools.browser import _blocked_ip
    try:
        addresses = _resolve(host, port)
    except (OSError, UnicodeError, ValueError):
        return None
    if not addresses or any(_blocked_ip(a) for a in addresses):
        return None
    return addresses[0]


def _host_port(target: str) -> tuple:
    """'example.com:443' or '[2001:db8::1]:443' -> (host, port)."""
    if target.startswith("["):
        end = target.index("]")
        host, rest = target[1:end], target[end + 1:]
        port = rest[1:] if rest.startswith(":") else ""
    else:
        host, _, port = target.rpartition(":")
    number = int(port)
    if not host or not 0 < number < 65536:
        raise ValueError(target)
    return host, number


async def _pipe(reader, writer) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def _answer(writer, status: str) -> None:
    try:
        writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
    except Exception:
        pass
    finally:
        writer.close()


async def _handle(reader, writer) -> None:
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), TIMEOUT)
    except Exception:
        writer.close()
        return
    lines = head.split(b"\r\n")
    try:
        method, target, version = lines[0].decode("latin-1").split(" ", 2)
        if method.upper() == "CONNECT":  # https and WebSockets: a tunnel
            host, port = _host_port(target)
        else:  # plain http: the whole address is in the first line
            parts = urlsplit(target)
            if parts.scheme != "http" or not parts.hostname:
                raise ValueError(target)
            host, port = parts.hostname, parts.port or 80
    except (ValueError, IndexError):
        await _answer(writer, "400 Bad Request")
        return

    address = await asyncio.to_thread(checked_address, host, port)
    if not address:
        await _answer(writer, "403 Forbidden")
        return
    try:
        up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(address, port), TIMEOUT)
    except Exception:
        await _answer(writer, "502 Bad Gateway")
        return

    if method.upper() == "CONNECT":
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
    else:
        # Send it on as an ordinary request, one per connection, so the
        # next request (perhaps to another site) gets checked afresh.
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        kept = [line for line in lines[1:] if line and not line.lower().startswith(
            (b"proxy-", b"connection:", b"keep-alive:"))]
        up_writer.write(f"{method} {path} {version}\r\n".encode("latin-1")
                        + b"".join(line + b"\r\n" for line in kept)
                        + b"Connection: close\r\n\r\n")
        await up_writer.drain()
    await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))


def address() -> str:
    """The proxy's address, starting it the first time (in its own thread,
    so it serves every page whatever event loop opened it)."""
    global _port
    with _lock:
        if _port is None:
            ready, box = threading.Event(), {}

            def run():
                loop = asyncio.new_event_loop()
                try:
                    server = loop.run_until_complete(
                        asyncio.start_server(_handle, "127.0.0.1", 0, limit=MAX_HEAD))
                    box["port"] = server.sockets[0].getsockname()[1]
                except Exception as e:  # pragma: no cover - reported below
                    box["error"] = e
                ready.set()
                if "port" in box:
                    loop.run_forever()

            threading.Thread(target=run, name="freehand-page-proxy", daemon=True).start()
            ready.wait(10)
            if "port" not in box:
                raise RuntimeError(f"FreeHand's page guard couldn't start: {box.get('error')}")
            _port = box["port"]
        return f"http://127.0.0.1:{_port}"
