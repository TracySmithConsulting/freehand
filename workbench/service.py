"""The workbench's command service (docs/design/coding.md, stage 1).

A tiny web service inside the workbench container. Only FreeHand can use
it: it's on a private network that has nothing else on it, and every
request needs the key this service makes on its first start and keeps in
a small volume FreeHand reads (the people's own programs can't read it).

Each person gets their own Linux user and folder, made the first time they
use the workbench:

    /projects/people/<folder>/   theirs alone (only their user can open it)

The service itself does no file work. For each request it starts ops.py
as that person's user, so what runs can only reach their own folder.

The disk limit is kept here: FreeHand says what it is (5 GB unless the
owner raised it), and the service counts what all the folders use.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(os.environ.get("WORKBENCH_ROOT", "/projects"))
PEOPLE = ROOT / "people"
PEOPLE_FILE = ROOT / "people.json"
KEY_DIR = Path(os.environ.get("WORKBENCH_KEY_DIR", "/key"))
KEY_FILE = KEY_DIR / "token"
OPS = str(Path(__file__).with_name("ops.py"))
PORT = int(os.environ.get("WORKBENCH_PORT", "8080"))
FREEHAND_GID = int(os.environ.get("FREEHAND_GID", "1000"))
FIRST_UID = 20000
DEFAULT_LIMIT = 5 * 1024**3
CHANGING_OPS = {"create", "write", "edit", "run", "undo", "clone", "git_save"}
GROWING_OPS = {"create", "write", "edit", "run", "clone"}  # refused when full; going back is not
MAX_BODY = 8_000_000

_people_lock = threading.Lock()
_person_locks: dict[str, threading.Lock] = {}
_usage = {"bytes": 0, "at": 0.0}
_usage_lock = threading.Lock()


def make_key() -> str:
    """The key FreeHand uses, readable by FreeHand's group and nobody else."""
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    if not KEY_FILE.exists() or not KEY_FILE.read_text().strip():
        KEY_FILE.write_text(secrets.token_urlsafe(32))
    if os.name != "nt" and os.geteuid() == 0:
        os.chown(KEY_DIR, 0, FREEHAND_GID)
        os.chown(KEY_FILE, 0, FREEHAND_GID)
    os.chmod(KEY_DIR, 0o750)
    os.chmod(KEY_FILE, 0o640)
    return KEY_FILE.read_text().strip()


def _load_people() -> dict:
    try:
        return json.loads(PEOPLE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def person_home(person: str) -> tuple[Path, int | None]:
    """The person's folder and Linux user, made the first time."""
    person = (person or "").strip()
    if not re.fullmatch(r"[\w.@:+-]{1,80}", person):
        raise ValueError("unknown person")
    with _people_lock:
        people = _load_people()
        entry = people.get(person)
        if not entry:
            used = {e["uid"] for e in people.values()}
            uid = FIRST_UID
            while uid in used:
                uid += 1
            folder = re.sub(r"[^A-Za-z0-9_-]", "-", person)[:40] or "person"
            taken = {e["folder"] for e in people.values()}
            base, n = folder, 2
            while folder in taken:
                folder, n = f"{base}-{n}", n + 1
            entry = people[person] = {"folder": folder, "uid": uid}
            PEOPLE_FILE.write_text(json.dumps(people, indent=1))
            os.chmod(PEOPLE_FILE, 0o600)
        home = PEOPLE / entry["folder"]
        if not home.exists():
            PEOPLE.mkdir(parents=True, exist_ok=True)
            os.chmod(PEOPLE, 0o711)
            home.mkdir()
            os.chmod(home, 0o700)
            if _as_root():
                os.chown(home, entry["uid"], entry["uid"])
    return home, (entry["uid"] if _as_root() else None)


def _as_root() -> bool:
    return os.name != "nt" and os.geteuid() == 0


def used_bytes(fresh: bool = False) -> int:
    """What all the folders use, counted at most every 20 seconds."""
    with _usage_lock:
        if fresh or time.time() - _usage["at"] > 20:
            total = 0
            for dirpath, _dirs, files in os.walk(PEOPLE):
                for fn in files:
                    try:
                        total += os.lstat(os.path.join(dirpath, fn)).st_size
                    except OSError:
                        pass
            _usage.update(bytes=total, at=time.time())
        return _usage["bytes"]


def disk(limit: int) -> dict:
    used = used_bytes()
    return {"used_mb": round(used / 1024**2, 1), "limit_mb": round(limit / 1024**2),
            "nearly_full": used >= 0.8 * limit, "full": used >= limit}


def handle(person: str, op: str, args: dict, limit: int) -> dict:
    home, uid = person_home(person)
    if op == "disk":
        return {"disk": disk(limit)}
    if op in GROWING_OPS and used_bytes(fresh=True) >= limit:
        size = f"{limit / 1024**3:g} GB" if limit >= 1024**3 else f"{round(limit / 1024**2, 1):g} MB"
        return {"error": (f"The workbench is full: it has used its {size}. "
                          "Tidy up old projects, or the owner can give it more space in Settings."),
                "disk": disk(limit)}
    args = dict(args or {})
    if op in ("run", "clone", "git_save"):
        args["room_bytes"] = max(0, limit - used_bytes())
    timeout = min(int(args.get("timeout_seconds") or 60), 300) + 60 if op == "run" else 360 if op in ("clone", "git_save") else 120
    lock = _person_locks.setdefault(person, threading.Lock())
    with lock:
        request = json.dumps({"home": str(home), "op": op, "args": args})
        kwargs = {}
        if uid is not None:
            kwargs = {"user": uid, "group": uid, "extra_groups": []}
        # A clean environment: nothing of the service's is passed on. (On
        # Windows, where the tests also run, programs need its own.)
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8"}
        if os.name == "nt":
            env = {**os.environ, "HOME": str(home)}
        if uid is not None:
            env["WORKBENCH_SANDBOX"] = "1"  # ops.py may then stop the person's leftover programs
        try:
            proc = subprocess.run([sys.executable, "-I", OPS], input=request, capture_output=True, text=True,
                                  encoding="utf-8", timeout=timeout, cwd=str(home), env=env, **kwargs)
        except subprocess.TimeoutExpired:
            return {"error": "The workbench took too long, so it was stopped."}
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        result = {"error": "The workbench had a problem: " + (proc.stderr or "no answer").strip()[-300:]}
    if op in CHANGING_OPS:
        used_bytes(fresh=True)
        d = disk(limit)
        if d["nearly_full"]:
            result["disk"] = d
    return result


class Handler(BaseHTTPRequestHandler):
    key = ""
    server_version = "FreeHandWorkbench"

    def log_message(self, fmt, *args):  # quiet: no paths or commands in the container log
        pass

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/op":
            return self._send(404, {"error": "not found"})
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not self.key or not secrets.compare_digest(given, self.key):
            return self._send(401, {"error": "wrong key"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._send(413, {"error": "That's too big for the workbench in one go."})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            limit = int(body.get("limit_bytes") or DEFAULT_LIMIT)
            result = handle(str(body.get("person", "")), str(body.get("op", "")), body.get("args") or {}, limit)
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        self._send(200, result)


def main() -> None:
    os.umask(0o022)
    ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(ROOT, 0o711)
    Handler.key = make_key()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Workbench ready on port {PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
