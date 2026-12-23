"""Connecting to FreeHand and answering it.

Ported from `Connect`, `ConnectionLoop`, `Receive` and `HandleRequest` in
helper/windows/FreeHandHelper.cs, with the same rules:

- The Helper calls out to FreeHand's `/api/helper/connect` with its key and keeps that one
  connection open (a ping every 25 seconds, so proxies do not close it). Nothing on this
  computer is opened to the network.
- After a drop it tries again every 5 seconds. If FreeHand closes the connection with 4401, it
  no longer knows this computer (it was removed there), so the Helper forgets its pairing.
- FreeHand today turns an unknown key away before the connection opens, which reaches the
  Helper as HTTP 403, not as 4401 (checked against a running FreeHand). A 403 can also come from
  FreeHand's guard against other addresses, so the Helper does not forget its pairing then: it
  says plainly that FreeHand turned it away, and tries again once a minute.
- Stop closes the connection and Resume opens it again.
- Before reading a window whose title or program looks like it holds secrets, the person is
  asked again about that window (`Consent.require_careful_look`).
- Each request gets one result, `{type: "result", id, ok, data | error}`. A request it cannot
  do gets a plain sentence the model can pass on (design note, "What the Helper says when it
  is asked for something it cannot do"), never silence.

On connecting it first says what it is: `{type: "hello", os: "linux", can: [...]}`. FreeHand
ignores any message that is not a result today, so this changes nothing there yet.

`answer` has no network in it, so the rules can be tested on their own; `Connection` takes the
way to connect as an argument, so the loop can be tested without a server.
"""
from __future__ import annotations

import asyncio
import json
import threading
from typing import Callable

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


def connect_url(server: str) -> str:
    """FreeHand's address (as pairing kept it) to the address of its connection."""
    if server.startswith("https://"):
        server = "wss://" + server[len("https://"):]
    elif server.startswith("http://"):
        server = "ws://" + server[len("http://"):]
    return server.rstrip("/") + "/api/helper/connect"


def _one_line(text: str) -> str:
    return " ".join(str(text or "").split())


def answer(message: dict, consent: Consent, desktop: Callable, about: Callable,
           log: Callable[[str], None] = lambda text: None) -> dict:
    """The result for one request. Blocks while the person is asked, so run it off the main thread."""
    reply = {"type": "result", "id": message.get("id")}
    try:
        action = str(message.get("action") or "")
        args = message.get("args") if isinstance(message.get("args"), dict) else {}
        why = _one_line(message.get("why"))[:200]
        if consent.stopped:
            raise Refusal(STOPPED)
        if action not in CAN:
            raise Refusal(cannot(action, args))
        consent.require_look(why)
        with _reading:
            if consent.stopped:  # Stop pressed while this request waited
                raise Refusal(STOPPED)
            if action == "windows":
                data = list_windows(desktop())
                log(f"Listed the open windows. {why}".strip())
            elif action == "about":
                data = about()
                log(f"Checked this computer's details. {why}".strip())
            else:
                window = find_window(desktop(), str(args.get("window") or ""))
        if action == "look":
            if looks_secret(window.title) or looks_secret(window.app):
                consent.require_careful_look(window.title, why)  # not while holding the desktop
            with _reading:
                if consent.stopped:
                    raise Refusal(STOPPED)
                data = read_window(window)
            log(f'Read "{data.get("window", "")}". {why}'.strip())
        reply.update(ok=True, data=data)
    except Refusal as refusal:
        reply.update(ok=False, error=str(refusal))
    except Exception as err:  # never a crash, never silence
        reply.update(ok=False, error=f"The Helper couldn't do that: {_one_line(err) or type(err).__name__}")
    return reply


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
        if (self._closing or self.consent.stopped) and self._ws is not None:
            asyncio.ensure_future(self._ws.close())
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
            ended = await self._session()
            if ended == "removed":
                self.on_removed()
                return
            if self._closing:
                break
            if self.consent.stopped:
                continue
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

    async def _session(self) -> str:
        """One connection, until it drops: "removed", "turned away" or "" (dropped or unreachable)."""
        try:
            ws, session = await self._connect(self.url, self.token)
        except TurnedAway:
            return "turned away"
        except Exception:
            return ""
        self._ws = ws
        sending = asyncio.Lock()
        tasks: set = set()

        async def reply(message: dict) -> None:
            result = await asyncio.get_running_loop().run_in_executor(None, self.handle, message)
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
                except (TypeError, ValueError):
                    continue
                if isinstance(message, dict) and message.get("type") == "request":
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
