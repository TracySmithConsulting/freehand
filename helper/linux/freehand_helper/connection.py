"""Connecting to FreeHand and answering it.

Ported from `Connect`, `ConnectionLoop`, `Receive` and `HandleRequest` in
helper/windows/FreeHandHelper.cs, with the same rules:

- The Helper calls out to FreeHand's `/api/helper/connect` with its key and keeps that one
  connection open (a ping every 25 seconds, so proxies do not close it). Nothing on this
  computer is opened to the network.
- After a drop it tries again every 5 seconds. If FreeHand closes the connection with 4401, it
  no longer knows this computer (it was removed there), so the Helper forgets its pairing.
- A FreeHand up to 0.1.47 turns an unknown key away before the connection opens, which reaches
  the Helper as HTTP 403, not as 4401. A 403 can also mean that FreeHand cannot read its list of
  computers, or come from its guard against other addresses, so the Helper does not forget its
  pairing then: it says plainly that FreeHand turned it away, and tries again once a minute.
- Stop closes the connection and Resume opens it again.
- Before reading a window whose title or program looks like it holds secrets, the person is
  asked again about that window (`Consent.require_careful_look`).
- Each request gets one result, `{type: "result", id, ok, data | error}`. A request it cannot
  do gets a plain sentence the model can pass on (design note, "What the Helper says when it
  is asked for something it cannot do"), never silence.

On connecting it first says what it is: `{type: "hello", os: "linux", can: [...]}`. FreeHand
then offers its AI only the tools on that list; an older FreeHand ignores the message.

`answer` has no network in it, so the rules can be tested on their own; `Connection` takes the
way to connect as an argument, so the loop can be tested without a server.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import unicodedata
from typing import Callable
from urllib.parse import urlsplit

from .consent import STOPPED, Consent, looks_secret
from .desktop import Refusal
from .look import find_window, list_windows, read_window

CAN = ("windows", "look", "about")
HELLO = {"type": "hello", "os": "linux", "can": list(CAN)}
REMOVED = 4401  # FreeHand's close code for a key it no longer knows
RETRY_SECONDS = 5.0
REFUSED_RETRY_SECONDS = 60.0
TURNED_AWAY = ("FreeHand turned this computer away. If it was removed in FreeHand, pair it again: "
               "python3 -m freehand_helper pair")
KEEPALIVE_SECONDS = 25.0
CONNECT_SECONDS = 30.0  # a FreeHand that takes the call and never answers must not hold the Helper forever
MAX_AT_ONCE = 8  # requests being answered at once; each is a thread, and FreeHand sends few
BUSY = "The Helper is busy with other requests. Try again in a moment."
# The desktop's accessibility is read by one request at a time; asking the person is not held by it.
_reading = threading.Lock()

PICTURES = "This Linux Helper can't take pictures of windows yet."
LOOK_ONLY = "This Linux Helper can only look for now. Clicking and typing come later."
NO_CHANGES = "This Linux Helper can't install or change programs yet."
NO_TASKBAR = "A Linux computer has no taskbar to restart, so there is nothing to fix there."
CANT = "This Linux Helper can't do that."


def cannot(action: str, args: dict) -> str:
    """The sentence for a request this Helper cannot do yet."""
    if action == "screenshot":
        return PICTURES
    if action in ("act", "window", "open"):
        return LOOK_ONLY
    if action == "fix" and str(args.get("fix", "")).lower() == "taskbar":
        return NO_TASKBAR
    if action in ("package", "fix"):
        return NO_CHANGES
    return CANT


def missing_library() -> str:
    """What to install before the Helper can connect, or "" if nothing is missing."""
    try:
        import aiohttp  # noqa: F401
    except ImportError:
        return ("The FreeHand Helper needs aiohttp to connect to FreeHand. "
                "On Ubuntu, install it with: sudo apt install python3-aiohttp")
    return ""


def connect_url(server: str) -> str:
    """FreeHand's address (as pairing kept it) to the address of its connection.

    Only the scheme, host, port and path are kept: the key goes to FreeHand's
    `/api/helper/connect` and nowhere else, whatever else the saved address carries (a query, a
    fragment, a user name).
    """
    server = (server or "").strip()
    try:
        parts = urlsplit(server)
        host, port = parts.hostname, parts.port
    except ValueError:
        return server.rstrip("/") + "/api/helper/connect"  # not an address; connecting will fail plainly
    scheme = {"https": "wss", "wss": "wss", "http": "ws", "ws": "ws"}.get(parts.scheme.lower())
    if not scheme or not host:
        return server.rstrip("/") + "/api/helper/connect"
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}{f':{port}' if port else ''}{parts.path.rstrip('/')}/api/helper/connect"


def _still_allowed(consent: Consent, stops_at: int) -> None:
    """Raise unless looking is allowed now and Stop has not been pressed since the request began.

    Stop then Resume leaves `stopped` False but takes the permission away, so both are checked.
    """
    if consent.stopped or consent.stops != stops_at or not consent.allowed:
        raise Refusal(STOPPED)


def _one_line(text: str) -> str:
    """One plain line: no line breaks, and none of the invisible or direction-changing characters
    that could make words in the person's question read differently from what they are."""
    text = "".join(c if c.isspace() else ("" if unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") else c)
                   for c in str(text or ""))
    return " ".join(text.split())


_PATH = re.compile(r"(?:~|/)[^\s'\"]*/[^\s'\"]*|/[^\s'\"]{2,}")


def _problem(err: BaseException) -> str:
    """What went wrong, for FreeHand: no file paths from this computer, and not long."""
    text = _PATH.sub("(a file)", _one_line(err))
    return (text or type(err).__name__)[:200]


def answer(message: dict, consent: Consent, desktop: Callable, about: Callable,
           log: Callable[[str], None] = lambda text: None) -> dict:
    """The result for one request. Blocks while the person is asked, so run it off the main thread."""
    reply = {"type": "result", "id": message.get("id")}
    try:
        action = str(message.get("action") or "")[:40]
        args = message.get("args") if isinstance(message.get("args"), dict) else {}
        why = _one_line(str(message.get("why") or "")[:2000])[:200]  # cut first: a huge text is not worth cleaning
        if consent.stopped:
            raise Refusal(STOPPED)
        if action not in CAN:
            raise Refusal(cannot(action, args))
        stops_at = consent.stops
        consent.require_look(why)
        with _reading:
            _still_allowed(consent, stops_at)  # Stop (and perhaps Resume) while this request waited
            if action == "windows":
                data = list_windows(desktop())
            elif action == "about":
                data = about()
            else:
                window = find_window(desktop(), str(args.get("window") or "")[:300])
            _still_allowed(consent, stops_at)  # and while it read: what was read is not sent
        if action == "look":
            if looks_secret(window.title) or looks_secret(window.app):
                consent.require_careful_look(window.title, why)  # not while holding the desktop
            with _reading:
                _still_allowed(consent, stops_at)
                data = read_window(window)
                _still_allowed(consent, stops_at)
        said = {"windows": "Listed the open windows.", "about": "Checked this computer's details.",
                "look": f'Read "{data.get("window", "") if isinstance(data, dict) else ""}".'}[action]
        log(_one_line(said + (f" {why}" if why else "")))  # a window's title cannot put escape codes in the log
        reply.update(ok=True, data=data)
    except Refusal as refusal:
        reply.update(ok=False, error=str(refusal))
    except Exception as err:  # never a crash, never silence
        reply.update(ok=False, error=f"The Helper couldn't do that: {_problem(err)}")
    return reply


def _fine_id(value) -> bool:
    """A request's id comes back in its result, so only a plain number or short text is taken."""
    return (isinstance(value, int) and not isinstance(value, bool) and abs(value) < 2 ** 53) or \
        (isinstance(value, str) and len(value) <= 200)


class TurnedAway(Exception):
    """FreeHand answered, and refused this computer's key."""


async def aiohttp_connect(url: str, token: str):
    """Open the connection with aiohttp (in FreeHand's main install; Ubuntu: python3-aiohttp).

    Returns (socket, session); the caller closes both.
    """
    import aiohttp
    session = aiohttp.ClientSession()
    try:
        ws = await session.ws_connect(url, headers={"Authorization": f"Bearer {token}"},
                                      heartbeat=KEEPALIVE_SECONDS, max_msg_size=8 * 1024 * 1024)
    except aiohttp.WSServerHandshakeError as err:
        await session.close()
        if err.status in (401, 403):
            raise TurnedAway() from err
        raise
    except BaseException:
        await session.close()
        raise
    return ws, session


class Connection:
    """The connection, on its own thread with its own event loop.

    `handle(message)` answers one request (see `answer`) and may block; each runs on a worker
    thread. `on_state(text)` is told, in plain words, how the connection is. `on_removed()` is
    called once if FreeHand no longer knows this computer, and the loop then ends.
    """

    def __init__(self, server: str, token: str, consent: Consent, handle: Callable[[dict], dict],
                 on_state: Callable[[str], None] = lambda text: None,
                 on_removed: Callable[[], None] = lambda: None,
                 connect: Callable = aiohttp_connect, retry: float = RETRY_SECONDS,
                 refused_retry: float = REFUSED_RETRY_SECONDS):
        self.url, self.token, self.consent, self.handle = connect_url(server), token, consent, handle
        self.on_state, self.on_removed, self._connect = on_state, on_removed, connect
        self.retry, self.refused_retry = retry, refused_retry
        self.state = ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._ws = None
        self._ws_stops = 0  # the Stop count when the open connection began
        self._connecting: asyncio.Future | None = None
        self._at_once = 0  # requests being answered now
        self._closing = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    # --- from any thread --------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="freehand-connection", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def changed(self) -> None:
        """Stop or Resume was pressed: close the connection, or open it again."""
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._on_changed)

    def close(self, timeout: float = 5.0) -> None:
        self._closing = True
        self.changed()
        if self._thread:
            self._thread.join(timeout)

    # --- on the connection's own thread -----------------------------------

    def _set_state(self, text: str) -> None:
        if text != self.state:
            self.state = text
            self.on_state(text)

    def _on_changed(self) -> None:
        # Stop then Resume before this runs leaves `stopped` False, so the Stop count is compared too.
        pressed = self._closing or self.consent.stopped or self.consent.stops != self._ws_stops
        if pressed and self._ws is not None:
            asyncio.ensure_future(self._ws.close())
        if pressed and self._connecting is not None:
            self._connecting.cancel()  # a call still being made is dropped, not waited for
        if self._wake:
            self._wake.set()

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(self._main(loop))
        finally:
            loop.close()

    async def _main(self, loop) -> None:
        self._loop, self._wake = loop, asyncio.Event()
        self._ready.set()
        while not self._closing:
            if self.consent.stopped:
                self._set_state("Stopped: not connected to FreeHand.")
                await self._pause(None)
                continue
            stops_before = self.consent.stops
            ended = await self._session()
            if ended == "removed":
                self.on_removed()
                return
            if self._closing:
                break
            if self.consent.stopped or self.consent.stops != stops_before:
                continue  # Stop (and perhaps Resume already) ended it: not a drop, so no waiting
            if ended == "turned away":
                self._set_state(TURNED_AWAY)
                await self._pause(self.refused_retry)
            else:
                self._set_state("Can't reach FreeHand right now; trying again.")
                await self._pause(self.retry)

    async def _pause(self, seconds) -> None:
        """Wait `seconds` (or until woken by Stop, Resume or close)."""
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _off_thread(self, message: dict) -> dict:
        """`handle(message)` on a daemon thread: one that waits for an answer cannot keep the process
        alive after the Helper closes (the event loop's own pool would be waited for at exit)."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def work() -> None:
            try:
                result = self.handle(message)
            except Exception as err:
                result = {"type": "result", "id": message.get("id"), "ok": False,
                          "error": f"The Helper couldn't do that: {_problem(err)}"}
            if not loop.is_closed():
                loop.call_soon_threadsafe(lambda: future.done() or future.set_result(result))
        try:
            threading.Thread(target=work, name="freehand-request", daemon=True).start()
        except RuntimeError:  # no thread to be had: say so, do not drop the request in silence
            return {"type": "result", "id": message.get("id"), "ok": False, "error": BUSY}
        return await future

    async def _session(self) -> str:
        """One connection, until it drops: "removed", "turned away" or "" (dropped or unreachable)."""
        stops_at = self._ws_stops = self.consent.stops
        self._connecting = asyncio.ensure_future(self._connect(self.url, self.token))
        try:
            ws, session = await asyncio.wait_for(asyncio.shield(self._connecting), CONNECT_SECONDS)
        except TurnedAway:
            return "turned away"
        except asyncio.TimeoutError:
            self._connecting.cancel()
            return ""
        except asyncio.CancelledError:
            if self._connecting.cancelled():  # Stop or close during the call; the task itself is not cancelled
                return ""
            raise
        except Exception:
            return ""
        finally:
            self._connecting = None
        self._ws = ws
        sending = asyncio.Lock()
        tasks: set = set()

        async def reply(message: dict) -> None:
            began_at = self.consent.stops
            if self._at_once >= MAX_AT_ONCE:  # a flood must not become a flood of threads
                result = {"type": "result", "id": message.get("id"), "ok": False, "error": BUSY}
            else:
                self._at_once += 1
                try:
                    result = await self._off_thread(message)
                finally:
                    self._at_once -= 1
            if result.get("ok") and (self.consent.stopped or self.consent.stops != began_at):
                # Stop was pressed while the answer was on its way: what was read is not sent
                result = {"type": "result", "id": message.get("id"), "ok": False, "error": STOPPED}
            async with sending:
                try:
                    await ws.send_str(json.dumps(result))
                except Exception:
                    pass  # gone: FreeHand tells the model the computer disconnected

        try:
            if self._closing or self.consent.stopped:
                return ""
            await ws.send_str(json.dumps(HELLO))
            self._set_state("Connected to FreeHand.")
            async for frame in ws:
                if getattr(frame, "type", None) is not None and frame.type.name != "TEXT":
                    continue
                try:
                    message = json.loads(frame.data)
                except (TypeError, ValueError, RecursionError):  # nesting too deep is just a bad message
                    continue
                if isinstance(message, dict) and message.get("type") == "request" and _fine_id(message.get("id")):
                    task = asyncio.ensure_future(reply(message))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
        except Exception:
            pass
        finally:
            self._ws = None
            try:
                await ws.close()
            except Exception:
                pass
            await session.close()
        return "removed" if getattr(ws, "close_code", None) == REMOVED else ""
