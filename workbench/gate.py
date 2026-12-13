"""The workbench's internet gate (docs/design/coding.md, stage 4).

The workbench has no way out to the internet. This small proxy is the only
way, and it's shut until FreeHand opens it for one person, after they said
yes, for a few minutes. Opening it gives a one-time password that FreeHand
hands to that one run (as HTTPS_PROXY), so other people's programs can't
use it, and it's closed again when the run ends.

Even open, it only connects to addresses on the internet: never this
computer, the home network or Docker's own services. Like FreeHand's
browser proxy (core/tools/page_proxy.py), it looks each name up once,
checks every address, and connects to exactly the address it checked.

Two ports:
    3128  the proxy, for the workbench's programs
    3129  opening and closing, for FreeHand only (with the workbench key)
"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import os
import secrets
import socket
import time
from pathlib import Path

PROXY_PORT = int(os.environ.get("GATE_PROXY_PORT", "3128"))
CONTROL_PORT = int(os.environ.get("GATE_CONTROL_PORT", "3129"))
KEY_FILE = Path(os.environ.get("WORKBENCH_KEY_FILE", "/key/token"))
PORTS = {80, 443}          # web addresses only
MAX_MINUTES = 30
MAX_HEAD = 64 * 1024
TIMEOUT = 30

# person -> {"user", "password", "until", "sites": {host: count}}
_open: dict[str, dict] = {}


def _key() -> str:
    try:
        return KEY_FILE.read_text().strip()
    except OSError:
        return ""


def on_the_internet(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


def checked_address(host: str, port: int) -> str | None:
    """The one address to connect to, or None unless every address the name
    has is on the internet."""
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)}
    except (OSError, UnicodeError):
        return None
    if not found or not all(on_the_internet(a) for a in found):
        return None
    return sorted(found)[0]


def open_for(person: str, minutes: float, hosts=None) -> dict:
    """hosts: only these sites (a GitHub copy or push opens it for
    github.com alone, so the key can't be sent anywhere else)."""
    minutes = max(1.0, min(float(minutes or 10), MAX_MINUTES))
    only = sorted({str(h).strip().lower() for h in hosts if str(h).strip()}) if isinstance(hosts, list) else []
    entry = {"user": "p" + secrets.token_hex(6), "password": secrets.token_urlsafe(18),
             "until": time.time() + minutes * 60, "sites": {}, "only": only}
    _open[person] = entry
    return {"user": entry["user"], "password": entry["password"], "minutes": minutes}


def close_for(person: str) -> dict:
    entry = _open.pop(person, None) or {"sites": {}}
    return {"sites": dict(sorted(entry["sites"].items(), key=lambda kv: -kv[1])[:20])}


def who(header: str) -> dict | None:
    """The open entry a Proxy-Authorization header belongs to."""
    kind, _, value = (header or "").partition(" ")
    if kind.lower() != "basic":
        return None
    try:
        user, _, password = base64.b64decode(value.strip()).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    now = time.time()
    for entry in _open.values():
        if (entry["until"] > now and secrets.compare_digest(entry["user"], user)
                and secrets.compare_digest(entry["password"], password)):
            return entry
    return None


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def _refuse(writer: asyncio.StreamWriter, status: str, words: str) -> None:
    body = (words + "\n").encode()
    extra = 'Proxy-Authenticate: Basic realm="FreeHand workbench"\r\n' if status.startswith("407") else ""
    writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
    try:
        await writer.drain()
    finally:
        writer.close()


async def handle_proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), TIMEOUT)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        writer.close()
        return
    lines = head.decode("latin-1").split("\r\n")
    method, _, rest = lines[0].partition(" ")
    target = rest.rsplit(" ", 1)[0]
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name:
            headers[name.strip().lower()] = value.strip()
    entry = who(headers.get("proxy-authorization", ""))
    if not entry:
        return await _refuse(writer, "407 Proxy Authentication Required",
                             "The workbench's internet is off. FreeHand switches it on after asking.")
    if method.upper() == "CONNECT":
        host, _, port_text = target.rpartition(":")
        host = host.strip("[]")
    else:
        from urllib.parse import urlsplit
        parts = urlsplit(target)
        if parts.scheme != "http" or not parts.hostname:
            return await _refuse(writer, "400 Bad Request", "Only web addresses.")
        host, port_text = parts.hostname, str(parts.port or 80)
    try:
        port = int(port_text)
    except ValueError:
        return await _refuse(writer, "400 Bad Request", "That isn't a web address.")
    if port not in PORTS:
        return await _refuse(writer, "403 Forbidden", "Only web addresses (ports 80 and 443).")
    if entry.get("only") and (method.upper() != "CONNECT" or host.lower().rstrip(".") not in entry["only"]):
        return await _refuse(writer, "403 Forbidden", "This time the workbench may only reach " +
                             ", ".join(entry["only"]) + ".")
    address = await asyncio.get_running_loop().run_in_executor(None, checked_address, host, port)
    if not address:
        return await _refuse(writer, "403 Forbidden",
                             "That isn't on the internet, so the workbench may not reach it.")
    try:
        up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(address, port), TIMEOUT)
    except (OSError, asyncio.TimeoutError):
        return await _refuse(writer, "502 Bad Gateway", "That site couldn't be reached.")
    entry["sites"][host.lower()] = entry["sites"].get(host.lower(), 0) + 1
    if method.upper() == "CONNECT":
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
    else:
        from urllib.parse import urlsplit
        parts = urlsplit(target)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        kept = [l for l in lines[1:] if l and not l.lower().startswith(("proxy-", "connection:"))]
        up_writer.write((f"{method} {path} {lines[0].rsplit(' ', 1)[-1]}\r\n" + "\r\n".join(kept)
                         + "\r\nConnection: close\r\n\r\n").encode("latin-1"))
        await up_writer.drain()
    await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))


async def handle_control(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """POST /open {"person", "minutes"} and POST /close {"person"}, with the key."""
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), TIMEOUT)
        lines = head.decode("latin-1").split("\r\n")
        headers = {l.partition(":")[0].strip().lower(): l.partition(":")[2].strip() for l in lines[1:] if l}
        length = min(int(headers.get("content-length") or 0), 10_000)
        body = json.loads((await reader.readexactly(length)) or b"{}") if length else {}
        method, path = (lines[0].split(" ") + ["", ""])[:2]
        given = headers.get("authorization", "").removeprefix("Bearer ").strip()
        key = _key()
        if not key or not secrets.compare_digest(given, key):
            status, answer = "401 Unauthorized", {"error": "wrong key"}
        elif method == "GET" and path == "/health":
            status, answer = "200 OK", {"ok": True}
        elif method == "POST" and path == "/open" and body.get("person"):
            status, answer = "200 OK", open_for(str(body["person"]), body.get("minutes") or 10, body.get("hosts"))
        elif method == "POST" and path == "/close" and body.get("person"):
            status, answer = "200 OK", close_for(str(body["person"]))
        else:
            status, answer = "404 Not Found", {"error": "not found"}
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ValueError, ConnectionError):
        status, answer = "400 Bad Request", {"error": "bad request"}
    data = json.dumps(answer).encode()
    writer.write(f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
                 "Connection: close\r\n\r\n".encode() + data)
    try:
        await writer.drain()
    finally:
        writer.close()


async def main() -> None:
    proxy = await asyncio.start_server(handle_proxy, "0.0.0.0", PROXY_PORT, limit=MAX_HEAD)
    control = await asyncio.start_server(handle_control, "0.0.0.0", CONTROL_PORT, limit=MAX_HEAD)
    print(f"Workbench gate ready: proxy {PROXY_PORT}, control {CONTROL_PORT} (shut)", flush=True)
    async with proxy, control:
        await asyncio.gather(proxy.serve_forever(), control.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
