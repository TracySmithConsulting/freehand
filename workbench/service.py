"""The workbench's command service (docs/design/coding.md, stage 1).

A tiny web service inside the workbench container. Only FreeHand can use
it: it's on a private network that has nothing else on it, and every
request needs the key this service makes on its first start and keeps in
a small volume FreeHand reads (the people's own programs can't read it).

Each person gets their own Linux user and folder, made the first time they
use the workbench:

    /projects/people/<folder>/   theirs alone (only their user can open it)
    /projects/team/              copies people shared (only this service opens it)

The service itself does no file work. For each request it starts ops.py
as that person's user, so what runs can only reach their own folder.

Sharing (the team folder): "share this with Sam" packs the project as its
owner (ops.py zip, which leaves out links), keeps the zip in the team
folder, and Sam's "take a copy" unpacks it as Sam (ops.py unpack). So no
person's folder is ever read with more power than its owner has, and
nobody's programs can reach the team folder.

Each person has their own 10 ports (from 30000, by their user): the
service sets the workbench's firewall so a person's programs can connect
only to their own, and stops a program listening on someone else's. So a
running server can't be visited by anyone else's programs.

The disk limit is kept here: FreeHand says what it is (5 GB unless the
owner raised it), and the service counts what all the folders use.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))    # python -I leaves this folder out
import ops  # noqa: E402

ROOT = Path(os.environ.get("WORKBENCH_ROOT", "/projects"))
PEOPLE = ROOT / "people"
PEOPLE_FILE = ROOT / "people.json"
TEAM = ROOT / "team"
TEAM_FILE = ROOT / "team.json"
JOBS_FILE = ROOT / "jobs.json"   # the programs left running on purpose (background)
KEY_DIR = Path(os.environ.get("WORKBENCH_KEY_DIR", "/key"))
KEY_FILE = KEY_DIR / "token"
OPS = str(Path(__file__).with_name("ops.py"))
PORT = int(os.environ.get("WORKBENCH_PORT", "8080"))
FREEHAND_GID = int(os.environ.get("FREEHAND_GID", "1000"))
FIRST_UID = 20000
DEFAULT_LIMIT = 5 * 1024**3
CHANGING_OPS = {"create", "write", "edit", "run", "undo", "clone", "git_save", "share", "take", "unshare",
                "bg_start", "restore_project", "empty_bin"}
INSIDE_OPS = {"adopt", "clear_home"}   # only the service itself runs these (hand_over)
GROWING_OPS = {"create", "write", "edit", "run", "clone", "share", "take", "bg_start"}  # refused when full; going back is not
EVERYONE = "*"
PORT_BASE = 30000
PORTS_EACH = 10
CHAIN = "FREEHAND-PORTS"
MAX_JOBS = 3          # background programs running at once, per person
JOB_HOURS = 4         # then they're stopped, so nothing runs for ever
MAX_SHARES = 100   # one person's shares kept at once
MAX_BODY = 8_000_000

_people_lock = threading.Lock()
_person_locks: dict[str, threading.Lock] = {}
_usage = {"bytes": 0, "at": 0.0}
_usage_lock = threading.Lock()
_team_lock = threading.Lock()
_jobs_lock = threading.Lock()
_firewall = {"on": False}
_stopped_notes: dict = {}   # (person, job) -> why the service stopped it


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
            if _firewall["on"]:
                _allow_ports(uid)
        home = PEOPLE / entry["folder"]
        if not home.exists():
            PEOPLE.mkdir(parents=True, exist_ok=True)
            os.chmod(PEOPLE, 0o711)
            home.mkdir()
            os.chmod(home, 0o700)
            if _as_root():
                os.chown(home, entry["uid"], entry["uid"])
    return home, (entry["uid"] if _as_root() else None)


# ── When someone leaves ─────────────────────────────────────────────
# The owner chooses (core/leaving.py): their projects become the owner's,
# as "bakery from Sam" with their undo history and plan (and what was in
# their bin goes into the owner's bin), or they're removed. Either way
# their folder goes, so nothing is left under their name.

def _their_home(person: str) -> Path | None:
    entry = _load_people().get((person or "").strip())
    home = PEOPLE / entry["folder"] if entry else None
    return home if home and home.is_dir() else None


def held(person: str) -> dict:
    home = _their_home(person)
    if not home:
        return {"projects": 0, "in_bin": 0}
    count = lambda d: sum(1 for p in d.iterdir() if p.is_dir() and not p.name.startswith(".")) if d.is_dir() else 0
    return {"projects": count(home / "projects"), "in_bin": count(home / ".bin")}


def _owned_by(path: Path, uid) -> None:
    """Everything here becomes that user's (CHOWN: the service can't
    otherwise write in anyone's private folder, by design)."""
    if uid is None or not path.exists():
        return
    for root, dirs, files in os.walk(path):
        for name in [root, *[os.path.join(root, f) for f in dirs + files]]:
            os.lchown(name, uid, uid)


def hand_over(person: str, to: str, label: str, keep: bool) -> dict:
    home = _their_home(person)
    if not home:
        return {"given": [], "removed": 0}
    found = held(person)
    given, limit = [], 10**15
    if keep and (found["projects"] or found["in_bin"]):
        if to == person or not to:
            return {"error": "Their projects can only go to someone else."}
        dest, uid = person_home(to)
        _owned_by(home, uid)
        moved = _ops(to, dest, uid, "adopt", {"from_home": str(home), "label": label}, limit)
        if moved.get("error"):
            return moved
        given = moved.get("given") or []
        cleared = _ops(to, home, uid, "clear_home", {}, limit)
    else:
        cleared = _ops(person, home, _load_people()[person]["uid"] if _as_root() else None, "clear_home", {}, limit)
    if cleared.get("error"):
        return cleared
    try:
        home.rmdir()
    except OSError:
        pass
    used_bytes(fresh=True)
    return {"given": given, "removed": 0 if keep else found["projects"]}


# ── Each person's own ports ─────────────────────────────────────────

def ports_for(uid: int) -> tuple:
    first = PORT_BASE + (int(uid) - FIRST_UID) * PORTS_EACH
    return first, first + PORTS_EACH - 1


def _uid_of(person: str):
    entry = _load_people().get(person)
    return entry["uid"] if entry else None


def firewall_rules(uids) -> list:
    """The firewall, as commands: on the box's own loopback, replies get
    through, Docker's name lookup works, each person reaches only their
    own ports, and every other connection a person's program makes there
    is refused. The service (root) and the outside network aren't touched."""
    out = []
    for tool in ("iptables", "ip6tables"):
        out += [[tool, "-N", CHAIN], [tool, "-F", CHAIN],
                [tool, "-A", CHAIN, "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"]]
        if tool == "iptables":
            out.append([tool, "-A", CHAIN, "-d", "127.0.0.11", "-j", "ACCEPT"])   # Docker's name lookup
        out += [_port_rule(tool, "-A", uid) for uid in sorted(uids)]
        out.append([tool, "-A", CHAIN, "-m", "owner", "--uid-owner", f"{FIRST_UID}-65000", "-j", "REJECT"])
    return out


def _port_rule(tool: str, how: str, uid: int) -> list:
    first, last = ports_for(uid)
    return [tool, how, CHAIN, *(["1"] if how == "-I" else []), "-m", "owner", "--uid-owner", str(uid),
            "-p", "tcp", "--dport", f"{first}:{last}", "-j", "ACCEPT"]


def set_up_firewall() -> bool:
    if not _as_root() or not shutil.which("iptables"):
        return False
    uids = [e["uid"] for e in _load_people().values()]
    try:
        for cmd in firewall_rules(uids):
            done = subprocess.run(cmd, capture_output=True, text=True)
            if done.returncode != 0 and cmd[1] != "-N":   # -N: the chain is there already
                raise OSError(done.stderr.strip())
        for tool in ("iptables", "ip6tables"):
            hook = ["OUTPUT", "-o", "lo", "-j", CHAIN]
            if subprocess.run([tool, "-C", *hook], capture_output=True).returncode != 0:
                subprocess.run([tool, "-A", *hook], check=True, capture_output=True)
        _firewall["on"] = True
    except (OSError, subprocess.CalledProcessError) as e:
        _firewall["on"] = False
        print(f"Each person's own ports aren't enforced (the workbench needs NET_ADMIN): {e}", flush=True)
    return _firewall["on"]


def _allow_ports(uid: int) -> None:
    for tool in ("iptables", "ip6tables"):
        subprocess.run(_port_rule(tool, "-I", uid), capture_output=True)


def listeners(tables: dict) -> list:
    """(port, uid, inode) of every listening TCP socket, from /proc/net/tcp and tcp6."""
    out = []
    for text in tables.values():
        for line in text.splitlines()[1:]:
            f = line.split()
            if len(f) > 9 and f[3] == "0A":
                out.append((int(f[1].rsplit(":", 1)[1], 16), int(f[7]), int(f[9])))
    return out


def squatters(found: list) -> list:
    """Listening on a port of someone else's range: it could catch their traffic."""
    return [(port, uid, inode) for port, uid, inode in found
            if uid >= FIRST_UID and port >= PORT_BASE and not ports_for(uid)[0] <= port <= ports_for(uid)[1]]


def stop_squatters() -> list:
    """Stop programs listening on someone else's ports (every few seconds)."""
    if not _firewall["on"]:
        return []
    tables = {}
    for name in ("tcp", "tcp6"):
        try:
            tables[name] = Path(f"/proc/net/{name}").read_text()
        except OSError:
            pass
    bad = squatters(listeners(tables))
    if not bad:
        return []
    by_uid = {}
    for port, uid, inode in bad:
        by_uid.setdefault(uid, []).append((port, inode))
    people = {e["uid"]: name for name, e in _load_people().items()}
    stopped = []
    for uid, found in by_uid.items():
        person = people.get(uid)
        if not person:
            continue
        home, run_as = person_home(person)
        done = _ops(person, home, run_as, "stop_listening", {"inodes": [i for _, i in found]}, DEFAULT_LIMIT)
        for gone in done.get("stopped") or []:
            stopped.append({**gone, "uid": uid, "port": found[0][0]})
    return stopped


def _as_root() -> bool:
    return os.name != "nt" and os.geteuid() == 0


def used_bytes(fresh: bool = False) -> int:
    """What all the folders use, counted at most every 20 seconds."""
    with _usage_lock:
        if fresh or time.time() - _usage["at"] > 20:
            total = 0
            for top in (PEOPLE, TEAM):
                for dirpath, _dirs, files in os.walk(top):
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
    if op == "held":   # before someone leaves: what they have (no folder is made for them)
        return held(person)
    if op == "whose":   # for a backup
        return {"people": whose()}
    if op in INSIDE_OPS:
        return {"error": f"The workbench can't do '{op}'."}
    if op == "hand_over":
        return hand_over(person, str((args or {}).get("to") or ""), str((args or {}).get("label") or ""),
                         bool((args or {}).get("keep")))
    if op in ("forget_shares", "leave"):   # someone left this FreeHand: no folder is made for them
        if op == "leave":   # their programs stop too
            for job in running(person):
                _end(job)
            running(person)
        return forget_shares(person)
    home, uid = person_home(person)
    if op == "disk":
        return {"disk": disk(limit)}
    if op in GROWING_OPS and used_bytes(fresh=True) >= limit:
        size = f"{limit / 1024**3:g} GB" if limit >= 1024**3 else f"{round(limit / 1024**2, 1):g} MB"
        return {"error": (f"The workbench is full: it has used its {size}. "
                          "Delete old projects and empty the bin, or the owner can give it more space in Settings."),
                "disk": disk(limit)}
    args = dict(args or {})
    if op == "delete_project":   # its programs stop first, so nothing runs from the bin
        for job in running(person):
            if job.get("project") == (args.get("project") or "").strip():
                _end(job)
                _ops(person, home, uid, "forget_job", {"job": job["id"]}, limit)
        running(person)
    if op in ("share", "shared", "take", "unshare"):
        result = SHARING[op](person, home, uid, args, limit)
    elif op in BACKGROUND:
        result = BACKGROUND[op](person, home, uid, args, limit)
    else:
        result = _ops(person, home, uid, op, args, limit)
    if op in CHANGING_OPS:
        used_bytes(fresh=True)
        d = disk(limit)
        if d["nearly_full"]:
            result["disk"] = d
    return result


def _as_them(home: Path, uid) -> tuple:
    """How a program is started as that person: (environment, Popen's arguments)."""
    # A clean environment: nothing of the service's is passed on. (On
    # Windows, where the tests also run, programs need its own.)
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8"}
    if os.name == "nt":
        env = {**os.environ, "HOME": str(home)}
    return env, ({"user": uid, "group": uid, "extra_groups": []} if uid is not None else {})


def _ops(person: str, home: Path, uid, op: str, args: dict, limit: int) -> dict:
    """Run one operation of ops.py, as the person's own user."""
    if op in ("run", "clone", "git_save"):
        args["room_bytes"] = max(0, limit - used_bytes())
    timeout = min(int(args.get("timeout_seconds") or 60), 300) + 60 if op == "run" else 360 if op in ("clone", "git_save") else 120
    lock = _person_locks.setdefault(person, threading.Lock())
    with lock:
        request = json.dumps({"home": str(home), "op": op, "args": args})
        env, kwargs = _as_them(home, uid)
        if uid is not None:
            env["WORKBENCH_SANDBOX"] = "1"  # ops.py may then stop the person's leftover programs
        # ... but not the ones they started on purpose
        env["WORKBENCH_KEEP_SESSIONS"] = ",".join(str(j["pid"]) for j in running(person))
        uid_ = _uid_of(person)
        if uid_ is not None:
            env["WORKBENCH_PORTS"] = "{}-{}".format(*ports_for(uid_))
        try:
            proc = subprocess.run([sys.executable, "-I", OPS], input=request, capture_output=True, text=True,
                                  encoding="utf-8", timeout=timeout, cwd=str(home), env=env, **kwargs)
        except subprocess.TimeoutExpired:
            return {"error": "The workbench took too long, so it was stopped."}
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        result = {"error": "The workbench had a problem: " + (proc.stderr or "no answer").strip()[-300:]}
    return result


# ── For FreeHand's backups (ops.py pack_all and put_back_all) ─────────

def whose() -> dict:
    """{person: bytes} of everyone with projects, before they're packed."""
    out = {}
    for person in _load_people():
        home = _their_home(person)
        if not home or not held(person)["projects"]:
            continue
        size = 0
        for path, is_folder in ops.packed_paths(home):
            try:
                size += 0 if is_folder else os.lstat(path).st_size
            except OSError:
                pass
        out[person] = max(1, size)
    return out


def _start(person: str, home: Path, uid, *words, **pipes) -> subprocess.Popen:
    env, kwargs = _as_them(home, uid)
    return subprocess.Popen([sys.executable, "-I", OPS, *words], cwd=str(home), env=env,
                            stderr=subprocess.DEVNULL, **pipes, **kwargs)


def pack(person: str, write) -> None:
    """The person's projects, handed to ``write`` piece by piece. Nothing
    else happens to their projects meanwhile."""
    home = _their_home(person)
    if not home:
        raise ValueError("unknown person")
    uid = _uid_of(person) if _as_root() else None
    with _person_locks.setdefault(person, threading.Lock()):
        proc = _start(person, home, uid, "pack", str(home), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
        try:
            while chunk := proc.stdout.read(1024 * 1024):
                write(chunk)
        finally:        # FreeHand went away: don't go on packing
            proc.stdout.close()
            proc.kill()
            proc.wait()


def unpack(person: str, read, length: int, limit: int) -> dict:
    """A pack of ``length`` bytes from ``read`` becomes the person's projects."""
    home, uid = person_home(person)
    for job in running(person):     # nothing runs from a project that goes in the bin
        _end(job)
    room = max(0, limit - used_bytes(fresh=True))
    with _person_locks.setdefault(person, threading.Lock()):
        proc = _start(person, home, uid, "unpack", str(home), str(room),
                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            listening = True
            while length > 0 and (chunk := read(min(length, 1024 * 1024))):
                length -= len(chunk)
                try:
                    if listening:
                        proc.stdin.write(chunk)
                except OSError:     # it refused; the rest is read, so FreeHand hears why
                    listening = False
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.stdin = None
            out, _ = proc.communicate(timeout=1200)
        except subprocess.TimeoutExpired:
            return {"error": "The workbench took too long, so it was stopped."}
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    used_bytes(fresh=True)
    try:
        return json.loads(out)
    except ValueError:
        return {"error": "The workbench had a problem putting them back."}


# ── The team folder: sharing copies between people ───────────────────

def _load_team() -> list:
    try:
        items = json.loads(TEAM_FILE.read_text())
        return items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def _save_team(items: list) -> None:
    TEAM_FILE.parent.mkdir(parents=True, exist_ok=True)
    TEAM_FILE.write_text(json.dumps(items, indent=1))
    os.chmod(TEAM_FILE, 0o600)


def _zip_of(item: dict) -> Path:
    return TEAM / f"{item['id']}.zip"


def _is_for(item: dict, person: str) -> bool:
    return item["from"] != person and (EVERYONE in item["to"] or person in item["to"])


def _shown(item: dict) -> dict:
    return {"id": item["id"], "project": item["project"], "from": item["from"], "from_name": item["from_name"],
            "to": item["to"], "shared_at": item["shared_at"], "mb": round(item.get("bytes", 0) / 1024**2, 1)}


def _recipients(value) -> list:
    to = value if isinstance(value, list) else [value]
    to = [str(t).strip() for t in to if str(t).strip()]
    if not to or any(t != EVERYONE and not re.fullmatch(r"[\w.@:+-]{1,80}", t) for t in to):
        raise ValueError("Say who to share it with.")
    return [EVERYONE] if EVERYONE in to else sorted(set(to))


def share(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    """Keep a copy of one of the person's projects in the team folder, for
    the people named (or everyone). Sharing it again with the same people
    puts the newer copy in place of the older one."""
    to = _recipients(args.get("to"))
    if person in to:
        return {"error": "That's the person's own project already."}
    packed = _ops(person, home, uid, "zip", {"project": args.get("project", "")}, limit)
    if packed.get("error"):
        return {"error": packed["error"].replace("download", "share")}
    data = base64.b64decode(packed["data"])
    if used_bytes(fresh=True) + len(data) > limit:
        return {"error": "The workbench hasn't room for a shared copy. Tidy up old projects, or the owner can "
                         "give it more space in Settings.", "disk": disk(limit)}
    with _team_lock:
        items = _load_team()
        older = [i for i in items if i["from"] == person and i["project"] == packed["project"] and i["to"] == to]
        for item in older:
            _zip_of(item).unlink(missing_ok=True)
            items.remove(item)
        if sum(1 for i in items if i["from"] == person) >= MAX_SHARES:
            return {"error": f"There are {MAX_SHARES} projects shared already. Stop sharing some first."}
        TEAM.mkdir(parents=True, exist_ok=True)
        os.chmod(TEAM, 0o700)
        item = {"id": secrets.token_hex(6), "from": person, "from_name": str(args.get("from_name") or person)[:80],
                "project": packed["project"], "to": to, "bytes": len(data),
                "shared_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        _zip_of(item).write_bytes(data)
        os.chmod(_zip_of(item), 0o600)
        items.append(item)
        _save_team(items)
    return {"shared": _shown(item), "again": bool(older)}


def shared(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    """What's shared with the person, and what they've shared."""
    items = _load_team()
    return {"with_you": [_shown(i) for i in items if _is_for(i, person)],
            "by_you": [_shown(i) for i in items if i["from"] == person]}


def _pick(items: list, args: dict, what: str) -> dict:
    """One shared project, by its id, or by its name (and who shared it,
    when two people shared one with the same name)."""
    if args.get("id"):
        found = [i for i in items if i["id"] == args["id"]]
    else:
        name = str(args.get("project") or "").strip().lower()
        found = [i for i in items if i["project"].lower() == name]
        by = str(args.get("from") or "").strip().lower()
        if by:
            found = [i for i in found if by in (i["from"].lower(), i["from_name"].lower(),
                                                i["from_name"].lower().split(" ")[0])]
    if not found:
        raise LookupError(f"There's no shared project called {args.get('project') or args.get('id')} {what}.")
    if len({i["from"] for i in found}) > 1:
        names = " and ".join(sorted({i["from_name"] for i in found}))
        raise LookupError(f"{names} each shared a project with that name. Say whose to take.")
    return max(found, key=lambda i: i["shared_at"])


def take(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    """Copy a project shared with the person into their own projects."""
    try:
        item = _pick([i for i in _load_team() if _is_for(i, person)], args, "for you")
    except LookupError as e:
        return {"error": str(e)}
    try:
        data = base64.b64encode(_zip_of(item).read_bytes()).decode()
    except OSError:
        return {"error": "That shared copy is missing. Ask for it to be shared again."}
    result = _ops(person, home, uid, "unpack", {
        "project": str(args.get("name") or item["project"]), "data": data, "from_project": item["project"],
        "label": f"Copied from {item['from_name']}'s {item['project']}"}, limit)
    if not result.get("error"):
        result["from_name"] = item["from_name"]
    return result


def unshare(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    """Stop sharing one of the person's projects (with everyone it went to).
    Copies already taken stay with whoever took them."""
    name = str(args.get("project") or "").strip().lower()
    with _team_lock:
        items = _load_team()
        gone = [i for i in items if i["from"] == person and (i["project"].lower() == name or i["id"] == args.get("id"))]
        if not gone:
            return {"error": f"{args.get('project') or 'That project'} isn't shared."}
        for item in gone:
            _zip_of(item).unlink(missing_ok=True)
            items.remove(item)
        _save_team(items)
    return {"project": gone[0]["project"], "stopped": len(gone)}


def forget_shares(person: str) -> dict:
    """Someone left: what they shared goes, and so does what was shared
    with them alone."""
    with _team_lock:
        kept, removed, changed = [], 0, False
        for item in _load_team():
            if person in item["to"]:
                item["to"] = [t for t in item["to"] if t != person]
                changed = True
            if item["from"] == person or not item["to"]:
                _zip_of(item).unlink(missing_ok=True)
                removed += 1
            else:
                kept.append(item)
        if removed or changed:
            _save_team(kept)
    return {"removed": removed}


# ── Programs that keep running (background) ─────────────────────────

def _load_jobs() -> dict:
    try:
        jobs = json.loads(JOBS_FILE.read_text())
        return jobs if isinstance(jobs, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_jobs(jobs: dict) -> None:
    JOBS_FILE.parent.mkdir(parents=True, exist_ok=True)
    JOBS_FILE.write_text(json.dumps(jobs, indent=1))
    os.chmod(JOBS_FILE, 0o600)


def _alive(job: dict) -> bool:
    """Still running, and still the same program (not a new one that got its number)."""
    pid = int(job["pid"])
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
            return str(pid) in out
        except OSError:
            return False
    try:
        if os.getsid(pid) != pid:   # gone, or a different program that got its number
            return False
        if not os.path.isdir("/proc"):   # macOS, where the tests also run
            return True
        if job.get("uid") is not None and os.stat(f"/proc/{pid}").st_uid != job["uid"]:
            return False
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError, ValueError):
        return False


def running(person: str) -> list:
    """The person's background programs still running (finished ones are dropped)."""
    with _jobs_lock:
        jobs = _load_jobs()
        mine = jobs.get(person) or []
        alive = [j for j in mine if _alive(j)]
        if len(alive) != len(mine):
            if alive:
                jobs[person] = alive
            else:
                jobs.pop(person, None)
            _save_jobs(jobs)
    return alive


def _end(job: dict) -> None:
    """Stop a background program and everything it started (its session)."""
    if not _alive(job):
        return
    pid = int(job["pid"])
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        return
    import signal
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        for _ in range(20):
            time.sleep(0.1)
            if not _alive(job):
                return


def _shown_job(job: dict) -> dict:
    left = max(0, int(job["until"] - time.time()))
    return {"job": job["id"], "project": job["project"], "command": job["command"],
            "started": job["started"], "stops_in_minutes": left // 60}


def bg_start(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    if len(running(person)) >= MAX_JOBS:
        return {"error": f"{MAX_JOBS} programs are running in the background already. Stop one first."}
    job = secrets.token_hex(4)
    args = {**args, "job": job, "room_bytes": max(0, limit - used_bytes())}
    result = _ops(person, home, uid, "start", args, limit)
    if result.get("job"):
        entry = {"id": job, "pid": result.pop("pid"), "uid": uid, "project": result["project"],
                 "command": result["command"][:200], "until": time.time() + JOB_HOURS * 3600,
                 "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        with _jobs_lock:
            jobs = _load_jobs()
            jobs.setdefault(person, []).append(entry)
            _save_jobs(jobs)
        result["stops_in_hours"] = JOB_HOURS
        for gone in stop_squatters():
            _note_squatter(gone)
        if not _alive(entry):
            why = _stopped_notes.pop((person, job), "")
            return {"error": why or "It stopped straight away.", "project": result["project"]}
    uid_ = _uid_of(person)
    if uid_ is not None:
        result["port"], last = ports_for(uid_)
        result["ports"] = f"{result['port']}-{last}"
        result["ports_private"] = _firewall["on"]
    return result


def _note_squatter(gone: dict) -> None:
    """Say why, for the program's owner, if it was a background program."""
    first, last = ports_for(gone["uid"])
    note = (f"It was stopped: it listened on port {gone['port']}, which is someone else's. Use the port in "
            f"$PORT ({first}), or another from {first} to {last}.")
    with _jobs_lock:
        for person, mine in _load_jobs().items():
            for job in mine:
                if job.get("uid") == gone["uid"] and int(job["pid"]) == gone.get("session"):
                    _stopped_notes[(person, job["id"])] = note


def bg_list(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    return {"running": [_shown_job(j) for j in running(person)]}


def _find_job(person: str, args: dict) -> dict:
    mine = running(person)
    if args.get("job"):
        found = [j for j in mine if j["id"] == args["job"]]
    elif args.get("project"):
        found = [j for j in mine if j["project"].lower() == str(args["project"]).lower()]
    else:
        found = mine
    if not found:
        raise LookupError("Nothing like that is running in the background.")
    if len(found) > 1:
        raise LookupError("More than one program is running: " + "; ".join(
            f"{j['id']}: {j['command'][:60]} in {j['project']}" for j in found) + ". Say which (its number).")
    return found[0]


def bg_output(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    """What a background program has printed, running or just finished."""
    try:
        job = _find_job(person, args)
    except LookupError as e:
        if not args.get("job"):
            return {"error": str(e)}
        out = _ops(person, home, uid, "job_output", {"job": args["job"]}, limit)
        why = _stopped_notes.get((person, args["job"]))
        return ({**out, "running": False, **({"why_stopped": why} if why else {})}
                if not out.get("error") else {"error": str(e)})
    out = _ops(person, home, uid, "job_output", {"job": job["id"]}, limit)
    return {**out, **_shown_job(job), "running": True} if not out.get("error") else out


def bg_stop(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    try:
        job = _find_job(person, args)
    except LookupError as e:
        return {"error": str(e)}
    _end(job)
    out = _ops(person, home, uid, "job_output", {"job": job["id"]}, limit)
    _ops(person, home, uid, "forget_job", {"job": job["id"]}, limit)
    running(person)
    return {"job": job["id"], "project": job["project"], "command": job["command"], "stopped": True,
            "last_output": (out.get("output") or "")[-1500:]}


def stop_overdue() -> int:
    """Stop the background programs whose time is up (every minute)."""
    with _jobs_lock:
        jobs = _load_jobs()
    stopped = 0
    for person, mine in jobs.items():
        for job in mine:
            if job["until"] <= time.time() and _alive(job):
                _end(job)
                stopped += 1
        running(person)
    return stopped


def _overdue_loop() -> None:  # pragma: no cover - runs in the service
    tick = 0
    while True:
        time.sleep(5)
        tick += 1
        try:
            for gone in stop_squatters():
                _note_squatter(gone)
            if tick % 12 == 0:
                stop_overdue()
        except Exception:
            pass


# ── Seeing a running web app (FreeHand passes the visits on) ────────

MAX_APP_BYTES = 25 * 1024 * 1024
APP_TIMEOUT = 30


def _own_listening(uid: int) -> list:
    """The person's own ports where a program of theirs is listening."""
    first, last = ports_for(uid)
    tables = {}
    for name in ("tcp", "tcp6"):
        try:
            tables[name] = Path(f"/proc/net/{name}").read_text()
        except OSError:
            pass
    return sorted({port for port, owner, _ in listeners(tables) if owner == uid and first <= port <= last})


def app_ports(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    uid_ = _uid_of(person)
    return {"ports": _own_listening(uid_) if uid_ is not None else []}


def visit(person: str, home: Path, uid, args: dict, limit: int) -> dict:
    """One visit to the person's running app: only on their own ports, and
    only when the program listening there is theirs."""
    import http.client
    uid_ = _uid_of(person)
    try:
        port = int(args.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    first, last = ports_for(uid_) if uid_ is not None else (0, -1)
    if not first <= port <= last:
        return {"error": "That port isn't one of this person's."}
    if os.path.isdir("/proc/net") and port not in _own_listening(uid_):
        return {"error": f"Nothing of theirs is running on port {port} now. Start it again (workbench_background)."}
    method = str(args.get("method") or "GET").upper()
    path = str(args.get("path") or "/")
    if method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE") or not path.startswith("/") \
            or any(c in path for c in "\r\n "):
        return {"error": "That request can't be passed on."}
    headers = {str(k): str(v) for k, v in (args.get("headers") or {}).items()
               if not any(c in f"{k}{v}" for c in "\r\n")}
    headers["Host"] = f"127.0.0.1:{port}"
    body = base64.b64decode(args.get("body") or "") or None
    last_error = None
    for host in ("127.0.0.1", "::1"):
        conn = http.client.HTTPConnection(host, port, timeout=APP_TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=headers)
            answer = conn.getresponse()
            data = answer.read(MAX_APP_BYTES + 1)
            if len(data) > MAX_APP_BYTES:
                return {"error": "The app's answer is too big to show here (over 25 MB)."}
            return {"status": answer.status, "headers": [[k, v] for k, v in answer.getheaders()],
                    "data": base64.b64encode(data).decode()}
        except (ConnectionRefusedError, OSError) as e:
            last_error = e
        finally:
            conn.close()
    return {"error": f"The app on port {port} didn't answer: {str(last_error)[:120]}"}


BACKGROUND = {"bg_start": bg_start, "bg_list": bg_list, "bg_output": bg_output, "bg_stop": bg_stop,
              "app_ports": app_ports, "visit": visit}

SHARING = {"share": share, "shared": shared, "take": take, "unshare": unshare}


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

    def _pack(self, length: int) -> None:
        person = str(json.loads(self.rfile.read(length) or b"{}").get("person", ""))
        if not _their_home(person):
            return self._send(404, {"error": "unknown person"})
        self.send_response(200)
        self.send_header("Content-Type", "application/gzip")
        self.end_headers()
        self.connection.settimeout(120)
        try:
            pack(person, self.wfile.write)
        except OSError:     # FreeHand stopped listening
            pass

    def _unpack(self, query: str, length: int) -> None:
        asked = dict(urllib.parse.parse_qsl(query))
        self.connection.settimeout(120)
        self._send(200, unpack(asked.get("person", ""), self.rfile.read, length,
                               int(asked.get("limit_bytes") or DEFAULT_LIMIT)))

    def do_POST(self):
        path, _, query = self.path.partition("?")
        if path not in ("/op", "/pack", "/unpack"):
            return self._send(404, {"error": "not found"})
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not self.key or not secrets.compare_digest(given, self.key):
            return self._send(401, {"error": "wrong key"})
        length = int(self.headers.get("Content-Length") or 0)
        if path == "/unpack":
            try:
                return self._unpack(query, length)
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        if length > MAX_BODY:
            return self._send(413, {"error": "That's too big for the workbench in one go."})
        try:
            if path == "/pack":
                return self._pack(length)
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
    JOBS_FILE.unlink(missing_ok=True)   # a restart stopped every program
    set_up_firewall()
    threading.Thread(target=_overdue_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Workbench ready on port {PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
