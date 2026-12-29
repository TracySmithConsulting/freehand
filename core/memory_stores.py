"""Whose memories are in which store (docs/design/memory-per-person.md).

A "store" is a Hindsight bank. The owner has the one FreeHand always used
(``long_memory.bank_id``). Everyone else has one of their own, and one more
holds what's shared with everyone. So a mistake with a label can't show one
person's memories to another, and a bank the owner shares with another
program never gets anyone else's. The labels (``person:<id>``, ``shared``)
stay on every memory as a second lock.

``vault/memory_stores.json``:

- ``people``: {person: their store}
- ``shared``: the store for what's shared, once there is one
- ``from``: banks that may still hold other people's memories, from before
  each person had a store. ``separate()`` moves those, and until it's done
  they're searched too, by label, so nothing is missing meanwhile.
- ``past``: {person: [stores they had before a backup was put back]}, so they
  can be deleted when that person leaves.

If the file can't be read, FreeHand doesn't guess: nobody but the owner has
memory until it can.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Optional

log = logging.getLogger("freehand.long_memory")

FILE = "memory_stores.json"
PREFIX = "freehand-for-"        # never offered as a bank to choose
SHARED = "shared"
BATCH = 50                      # documents moved at once

_lock = threading.RLock()
_moving = threading.Lock()


class StoresError(Exception):
    """The list of stores can't be read."""


class NotMoved(Exception):
    """The copy isn't the same as what was there, so nothing was deleted."""


# ── The list ─────────────────────────────────────────────────────────

def _file() -> Path:
    from core import agent_config
    return Path(agent_config.VAULT_DIR) / FILE


def load() -> dict:
    from core import long_memory
    with _lock:
        try:
            data = json.loads(_file().read_text(encoding="utf-8"))
            assert isinstance(data["people"], dict) and isinstance(data["from"], list)
        except FileNotFoundError:
            data = {"people": {}, "shared": "", "from": [long_memory.bank_id()], "past": {}}
            _save(data)
        except (OSError, ValueError, KeyError, TypeError, AssertionError) as e:
            raise StoresError(str(e))
        return {"shared": "", "past": {}, **data}


def _save(data: dict) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(FILE + ".new")
    fresh.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(fresh, path)


def new_name(who: str) -> str:
    """The random ending keeps two FreeHands on one Hindsight apart, and
    someone new with an old name away from the old memories."""
    return f"{PREFIX}{re.sub(r'[^a-z0-9-]', '-', who.lower())[:30]}-{secrets.token_hex(4)}"


def is_a_persons(bank: str) -> bool:
    return str(bank or "").startswith(PREFIX)


def own(person_id: str, make: bool = True) -> Optional[str]:
    """This person's own store; None when they aren't on this FreeHand."""
    from core import long_memory, people
    if person_id == people.OWNER_ID:
        return long_memory.bank_id()
    with _lock:
        data = load()
        if data["people"].get(person_id):
            return data["people"][person_id]
        if not make or people.get(person_id) is None:
            return None
        data["people"][person_id] = new_name(person_id)
        _save(data)
        return data["people"][person_id]


def shared(make: bool = False) -> str:
    with _lock:
        data = load()
        if not data["shared"] and make:
            data["shared"] = new_name("everyone")
            _save(data)
        return data["shared"]


def places(person_id: Optional[str] = None) -> list[tuple]:
    """Where this person may look: [(bank, labels, how they must match)].
    Their own store comes first.

    Only the owner's own bank is asked with "any", which also gives
    memories without a label: those are from before FreeHand had people,
    or another program's that shares the owner's bank."""
    from core import long_memory, people
    person_id = person_id or people.current()
    owner = person_id == people.OWNER_ID
    try:
        data = load()
        mine = own(person_id)
    except StoresError as e:
        log.warning("the list of memory stores can't be read: %s", e)
        data, mine = {"from": [], "shared": ""}, own(person_id) if owner else None
    if not mine:
        return []
    me = f"person:{person_id}"
    out = [(mine, [me, SHARED], "any" if owner else "any_strict")]
    if data["shared"]:
        out.append((data["shared"], [SHARED], "any_strict"))
    if data["from"]:        # a store that can't be made yet holds nothing: theirs are still in "from"
        out = [place for place in out if place[0] in data["from"] or long_memory._ensure_bank(place[0])]
    for bank in data["from"]:
        if bank != mine:
            out.append((bank, [SHARED] if owner else [me, SHARED], "any_strict"))
    return out


def until_moved() -> Optional[str]:
    """Where a memory goes, by label, when the store for it can't be made:
    the bank everyone's are still moving out of, if there is one."""
    waiting = load()["from"]
    return waiting[0] if waiting else None


# ── Hindsight ────────────────────────────────────────────────────────

def _call(method: str, bank: str, suffix: str = "", **query):
    from core import long_memory
    tail = "?" + urllib.parse.urlencode(query, doseq=True) if query else ""
    return long_memory._call(method, long_memory._bank_path(suffix, bank) + tail, timeout=60.0)


def _ok(code) -> bool:
    return code is not None and 200 <= code < 300


def documents(bank: str, labels: Optional[list] = None) -> Optional[list]:
    """All documents (one per thing remembered) with any of these labels.
    [] when there's no such bank, None when memory can't be reached."""
    found: list = []
    while True:
        query = {"limit": 200, "offset": len(found)}
        if labels:
            query.update(tags=labels, tags_match="any_strict")
        code, data = _call("GET", bank, "/documents", **query)
        if code == 404:
            return found
        if code != 200 or not isinstance(data, dict):
            return None
        page = [d for d in data.get("items") or [] if isinstance(d, dict) and d.get("id")]
        found += page
        if len(page) < 200:
            return found


def _facts(bank: str, document: str) -> tuple:
    """What's remembered from one document, to compare, and whether any of
    it was forgotten on purpose."""
    code, data = _call("GET", bank, "/memories/list", document_id=document, limit=1000)
    if code != 200 or not isinstance(data, dict):
        raise NotMoved("memory stopped answering")
    facts = sorted((f.get("text") or "", f.get("fact_type") or "", sorted(f.get("tags") or []),
                    f.get("mentioned_at") or "", f.get("occurred_start") or "")
                   for f in data.get("items") or [] if f.get("fact_type") != "observation")
    if facts:
        return facts, False
    code, data = _call("GET", bank, "/memories/list", document_id=document, limit=1, state="invalidated")
    return facts, code == 200 and isinstance(data, dict) and bool(data.get("items"))


def move(documents_: list, source: str, to: str) -> int:
    """Move documents to another bank, without any AI: copy them, compare,
    and only then delete them here. Safe to be cut off and done again: a
    copy that's there already is replaced, never doubled. How many."""
    from core import long_memory
    if source == to:
        return 0
    if not long_memory._ensure_bank(to):
        raise NotMoved("the new store couldn't be made")
    ids = [d["id"] for d in documents_]
    for start in range(0, len(ids), BATCH):
        batch, before = ids[start:start + BATCH], {}
        for i in batch:
            facts, forgotten = _facts(source, i)
            if facts or not forgotten:      # what was forgotten isn't carried along
                before[i] = facts
        if before:
            long_memory.copy_documents(source, to, list(before))
            for i, facts in before.items():
                if _facts(to, i)[0] != facts:
                    raise NotMoved("the copy isn't the same")
        for i in batch:
            code, _ = _call("DELETE", source, f"/documents/{urllib.parse.quote(i, safe='')}")
            if not _ok(code) and code != 404:
                raise NotMoved("the originals couldn't be deleted")
    return len(ids)


# ── Moving what was there before each person had a store ─────────────

def _still_coming_in(bank: str) -> bool:
    """Is something said just before this still on its way in?"""
    for state in ("pending", "processing"):
        code, data = _call("GET", bank, "/operations", status=state, limit=100)
        if code == 404:
            return False
        if code != 200 or not isinstance(data, dict):
            return True
        if any("retain" in str(o.get("task_type") or o.get("operation_type") or "retain")
               for o in data.get("operations") or []):
            return True
    return False


def separate() -> bool:
    """Move everyone else's memories, and the shared ones, out of the banks
    in "from". True when there's nothing left to do."""
    from core import leaving, people
    with _moving:
        done = True
        for bank in load()["from"]:
            if _still_coming_in(bank):
                done = False
                continue
            moved = 0
            members = [p["id"] for p in people.list_people() if p["id"] != people.OWNER_ID]
            pool = documents(bank, [SHARED])
            if pool is None:
                return False
            if pool:
                moved += move(pool, bank, shared(make=True))
            for person in members:
                theirs = documents(bank, [f"person:{person}"])
                if theirs is None:
                    return False
                if theirs:
                    moved += move(theirs, bank, own(person))
            if moved:
                log.info("moved %d memories to stores of their own", moved)
            if leaving.unfinished():        # let_go() still has to look here for theirs
                done = False
                continue
            with _lock:
                data = load()
                data["from"] = [b for b in data["from"] if b != bank]
                _save(data)
        return done


def _separate_when_ready(tries: int = 60, wait: float = 20.0) -> None:
    """In the background after a start. The backup from before an update,
    and memories from a backup being put back, go first."""
    from core import backups, long_memory
    for _ in range(tries):
        try:
            if not load()["from"]:
                return
            if long_memory.status()["reachable"] and not backups.memories_are_needed() and separate():
                return
        except (NotMoved, StoresError, long_memory.CantImport, OSError, ValueError) as e:
            log.warning("some memories aren't in stores of their own yet, and stay where they were: %s", e)
        time.sleep(wait)


def start() -> None:
    from core import long_memory
    if long_memory.enabled():
        threading.Thread(target=_separate_when_ready, name="memory-stores", daemon=True).start()


# ── When someone leaves (core/leaving.py) ────────────────────────────

def _theirs(person_id: str) -> tuple:
    """(their store, the ones they had before a backup was put back, the
    banks where some of theirs may be by label)"""
    data = load()
    return (data["people"].get(person_id, ""), data["past"].get(person_id, []),
            [b for b in dict.fromkeys([data["shared"], *data["from"]]) if b])


def held(person_id: str) -> Optional[int]:
    """How many memories they have, or None if memory can't be reached."""
    try:
        mine, _past, others = _theirs(person_id)
    except StoresError:
        return None
    seen: set = set()
    for bank, labels in [(b, None) for b in [mine] if b] + [(b, [f"person:{person_id}"]) for b in others]:
        found = documents(bank, labels)
        if found is None:
            return None
        seen |= {d["id"] for d in found}
    return len(seen)


def let_go(person_id: str, keep: bool) -> Optional[int]:
    """Give their memories to the owner, or delete them. What they shared
    stays shared either way. How many, or None if it isn't finished (it can
    be done again)."""
    from core import long_memory, people
    me, owners = f"person:{person_id}", f"person:{people.OWNER_ID}"
    try:
        with _moving:
            mine, past, others = _theirs(person_id)
            home, done = long_memory.bank_id(), 0

            def relabel(bank: str, doc: dict) -> None:
                labels = [t for t in doc.get("tags") or [] if t != me]
                if keep and owners not in labels:
                    labels.append(owners)
                path = long_memory._bank_path(f"/documents/{urllib.parse.quote(doc['id'], safe='')}", bank)
                code, _ = (long_memory._call("PATCH", path, {"tags": labels}, timeout=60.0) if labels
                           else long_memory._call("DELETE", path, timeout=60.0))
                if not _ok(code):
                    raise NotMoved("a memory couldn't be changed")

            for bank in others:
                found = documents(bank, [me])
                if found is None:
                    return None
                for doc in found:
                    relabel(bank, doc)
                private = [d for d in found if SHARED not in (d.get("tags") or [])]
                if keep and private and bank != home:
                    move(private, bank, home)
                done += len(found)
            for bank in [b for b in [mine, *past] if b]:
                if bank == mine:
                    found = documents(bank)
                    if found is None:
                        return None
                    done += len(found)
                    if keep:
                        for doc in found:
                            relabel(bank, doc)
                        move(found, bank, home)
                code, _ = _call("DELETE", bank)
                if not _ok(code) and code != 404:
                    return None
            with _lock:
                data = load()
                data["people"].pop(person_id, None)
                data["past"].pop(person_id, None)
                _save(data)
            return done
    except (NotMoved, StoresError, long_memory.CantImport, OSError, ValueError) as e:
        log.warning("the memories of someone who left aren't finished: %s", e)
        return None


# ── Backups (core/backups.py) ────────────────────────────────────────

STORE_RE = re.compile(r"memories/\d{1,6}\.zip")      # in a backup: everyone's but the owner's
WAITING = "whose.json"


def export_all(folder: Path) -> tuple:
    """Everyone's memories, each store in a file of its own in ``folder``.
    Returns ("saved", "none" or "missing" as long_memory.export_bank, what
    the backup should say about them). All of them, or none."""
    from core import long_memory
    folder.mkdir(parents=True, exist_ok=True)
    # Looked up before the owner's is copied: something moved meanwhile is
    # then in both, and separate() sorts that out if this is put back.
    mixed = long_memory.bank_id() in load()["from"]
    said = [long_memory.export_bank(folder / "owner.zip")]
    whose: dict = {}
    data = load()
    stores = [(person, bank) for person, bank in data["people"].items()]
    if data["shared"]:
        stores.append(("", data["shared"]))
    for n, (person, bank) in enumerate(stores, 1):
        if said[-1] == "missing":
            break
        said.append(long_memory.export_bank(folder / f"{n}.zip", bank))
        if said[-1] == "saved":
            whose[f"memories/{n}.zip"] = person
    if "missing" in said:
        return "missing", {}
    return "saved" if "saved" in said else "none", {"whose_memories": whose, "memories_mixed": mixed}


def put_back(folder: Path) -> bool:
    """A backup's memories (``folder``: owner.zip, the others, and
    whose.json), into new stores that are used from then on. The ones from
    before stay in Hindsight, and go when that person leaves. False when
    memory can't be reached yet; raises CantImport when it can't be done,
    and then leaves none of the stores it made."""
    from core import long_memory
    try:
        return _put_back(folder)
    except long_memory.CantImport:
        try:
            plan = json.loads((folder / WAITING).read_text(encoding="utf-8"))
            made = [*plan.get("ready", {}).values(), plan.get("trying")]
        except (OSError, ValueError, AttributeError):
            made = []
        for bank in filter(None, made):
            _call("DELETE", bank)
        raise


def _put_back(folder: Path) -> bool:
    from core import long_memory
    note = folder / WAITING
    try:
        plan = json.loads(note.read_text(encoding="utf-8"))
        whose = dict(plan["whose"])
    except (OSError, ValueError, KeyError, TypeError):
        raise long_memory.CantImport("whose memories they are can't be read")
    ready = plan.setdefault("ready", {})
    for name, person in whose.items():
        if name in ready:
            continue
        if plan.get("trying"):          # cut off partway: that one starts again
            code, _ = _call("DELETE", plan["trying"])
            if not _ok(code) and code != 404:
                return False
        bank = plan["trying"] = new_name(person or "everyone")
        note.write_text(json.dumps(plan), encoding="utf-8")
        if not long_memory.import_bank(folder / Path(name).name, bank):
            return False
        ready[name], plan["trying"] = bank, ""
        note.write_text(json.dumps(plan), encoding="utf-8")
    if (folder / "owner.zip").is_file() and not long_memory.import_bank(folder / "owner.zip"):
        return False
    with _lock:
        try:
            data = load()
        except StoresError:             # nothing in it can be used anyway
            data = {"past": {}, "people": {}}
        for person, bank in data["people"].items():
            data["past"].setdefault(person, []).append(bank)
        data["people"] = {p: ready[name] for name, p in whose.items() if p}
        data["shared"] = next((ready[name] for name, p in whose.items() if not p), "")
        data["from"] = [long_memory.bank_id()] if plan.get("mixed", True) else []
        _save(data)
    return True
