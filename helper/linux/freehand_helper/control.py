"""Stop from anywhere: a private socket the running Helper listens on.

On Wayland a program cannot watch for a key press everywhere, so there is no built-in
Ctrl+Alt+Escape as on Windows. Instead the person binds a key of their choosing, in GNOME's own
keyboard settings, to the command `python3 -m freehand_helper stop`. That command sends one word
to this socket, and the running Helper stops at once. The Stop button in its window does the same
thing by another route.

The socket is a file in the person's own runtime folder, readable and writable by their user
only, so no other user on the computer can stop, resume or ask about the Helper. Each connection
is handled on its own short thread, so a client that connects and says nothing cannot hold Stop up.
"""
from __future__ import annotations

import os
import socket
import threading
from pathlib import Path
from typing import Callable

from .desktop import Refusal

COMMANDS = ("stop", "resume", "status")
STOPPED_REPLY = "Stopped. FreeHand can't see or do anything on this computer."
RESUMED_REPLY = "FreeHand can ask to help again."
NOT_RUNNING = "The FreeHand Helper is not running."


class ControlUnavailable(Refusal):
    """The Helper could not be reached, or cannot listen. The message is plain words."""


def socket_path() -> Path:
    """In the person's own runtime folder (private to them); their config folder if the desktop has none."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "freehand-helper.sock"
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "freehand-helper" / "freehand-helper.sock"


def answer(command: str, consent, describe: Callable[[], str]) -> str:
    """What the Helper does and says for one command."""
    command = command.strip().lower()
    if command == "stop":
        consent.stop("You pressed Stop.")
        return STOPPED_REPLY
    if command == "resume":
        consent.resume()
        return RESUMED_REPLY
    if command == "status":
        return describe()
    return "I don't know that command. Use stop, resume or status."


def serve_connection(conn: socket.socket, consent, describe: Callable[[], str], timeout: float = 2.0) -> None:
    """Read one short line, act on it, reply with one line."""
    try:
        conn.settimeout(timeout)
        data = b""
        while b"\n" not in data and len(data) < 64:
            chunk = conn.recv(64)
            if not chunk:
                break
            data += chunk
        line = data.split(b"\n", 1)[0].decode("utf-8", errors="replace")
        conn.sendall((answer(line, consent, describe) + "\n").encode("utf-8"))
    except OSError:
        pass  # a client that went away or stalled
    finally:
        conn.close()


class ControlServer:
    def __init__(self, consent, describe: Callable[[], str], path: Path | None = None):
        self.consent, self.describe = consent, describe
        self.path = Path(path) if path else socket_path()
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not hasattr(socket, "AF_UNIX"):
            raise ControlUnavailable("This computer cannot listen for a Stop command.")
        if self.path.exists():
            if self._alive():
                raise ControlUnavailable("The FreeHand Helper is already running.")
            self.path.unlink()  # left behind by a Helper that did not close properly
        self.path.parent.mkdir(parents=True, exist_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # Bind with no permissions for anyone else from the first moment, then keep it that way.
        old = os.umask(0o177)
        try:
            server.bind(str(self.path))
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)
        server.listen(4)
        self._server = server
        self._thread = threading.Thread(target=self._accept, args=(server,), daemon=True)
        self._thread.start()

    def _alive(self) -> bool:
        """Is something listening on the socket file? Only a refusal, or no file, says it is not.

        A timeout or any other trouble counts as "alive", so a busy Helper's socket is never taken away.
        """
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.5)
            probe.connect(str(self.path))
            return True
        except (ConnectionRefusedError, FileNotFoundError):
            return False
        except OSError:
            return True
        finally:
            probe.close()

    def _accept(self, server: socket.socket) -> None:
        # The socket is passed in, not read from self._server: close() clears that while this
        # thread may be about to accept again, and the closed socket then ends the loop quietly.
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return  # closed
            threading.Thread(target=serve_connection, args=(conn, self.consent, self.describe), daemon=True).start()

    def close(self) -> None:
        if self._server:
            try:
                self._server.shutdown(socket.SHUT_RDWR)  # on Linux, close() alone does not wake accept()
            except OSError:
                pass
            self._server.close()
            self._server = None
        try:
            self.path.unlink()
        except OSError:
            pass


def send(command: str, path: Path | None = None, timeout: float = 3.0) -> str:
    """Tell the running Helper `command` and return what it said. Raises ControlUnavailable if it is not running."""
    if command not in COMMANDS:
        raise ValueError(f"command must be one of {COMMANDS}")
    if not hasattr(socket, "AF_UNIX"):
        raise ControlUnavailable(NOT_RUNNING)
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.settimeout(timeout)
        client.connect(str(path or socket_path()))
        client.sendall((command + "\n").encode("utf-8"))
        reply = b""
        while not reply.endswith(b"\n"):
            chunk = client.recv(1024)
            if not chunk:
                break
            reply += chunk
        return reply.decode("utf-8", errors="replace").strip()
    except (FileNotFoundError, ConnectionRefusedError, socket.timeout, OSError):
        raise ControlUnavailable(NOT_RUNNING)
    finally:
        client.close()
