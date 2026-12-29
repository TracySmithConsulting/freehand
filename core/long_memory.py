"""Long-term memory through Hindsight (https://github.com/vectorize-io/hindsight).

FreeHand never runs out of memory space: Hindsight stores any number of
facts in a database, and FreeHand recalls only the few that matter for each
message. Nothing has to be deleted to make room, so there is no "memory is
full" step.

- ``recall(query)``: the facts most relevant to a message, as short lines.
- ``retain(text)``: save a conversation turn or a fact. Hindsight's own LLM
  extracts the facts; FreeHand sends it in the background.
- ``list_facts`` / ``update_fact`` / ``forget_fact``: the Memory page, where
  people can see, correct and remove what FreeHand remembers. Forgetting is
  a soft retire ("invalidated"), so it can be undone in Hindsight.

Only Hindsight's raw facts (types ``world`` and ``experience``) can be
edited. Its ``observation`` summaries are rebuilt from the facts, so they
are recalled but not listed for editing.

Settings (``settings.json`` key ``memory``, then environment, then default):

- ``hindsight_url`` / ``FREEHAND_HINDSIGHT_URL``: default
  ``http://127.0.0.1:8888`` (compose sets ``http://host.docker.internal:8888``).
- ``bank_id`` / ``FREEHAND_MEMORY_BANK``: default ``freehand``. The owner's
  bank. Everyone else has one of their own (core/memory_stores.py).
- ``enabled``: default True. When Hindsight is unreachable every function
  returns quietly (empty results or an error dict), so chat still works.

Never raises into the agent loop.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

log = logging.getLogger("freehand.long_memory")

EDITABLE_TYPES = ("world", "experience")

# Turns that look like they contain a secret are never sent to memory.
_SECRET_PATTERNS = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|sk-ant-[A-Za-z0-9_-]{10,}|AIza[0-9A-Za-z_-]{20,}|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(password|passwd|passcode|api[_ ]?key|secret|token|pin)\b\s*(is|:|=)\s*\S+)",
    re.IGNORECASE,
)


def _settings() -> dict:
    try:
        from core.agent_config import _load_settings
        mem = _load_settings().get("memory") or {}
        return mem if isinstance(mem, dict) else {}
    except Exception:  # settings must never break memory, nor memory chat
        return {}


def enabled() -> bool:
    return bool(_settings().get("enabled", True))


def base_url() -> str:
    url = _settings().get("hindsight_url") or os.environ.get("FREEHAND_HINDSIGHT_URL") or "http://127.0.0.1:8888"
    return str(url).rstrip("/")


def bank_id() -> str:
    bank = _settings().get("bank_id") or os.environ.get("FREEHAND_MEMORY_BANK") or "freehand"
    return str(bank).strip() or "freehand"


def looks_secret(text: str) -> bool:
    return bool(_SECRET_PATTERNS.search(text or ""))


def _bank_path(suffix: str = "", bank: Optional[str] = None) -> str:
    return f"/v1/default/banks/{urllib.parse.quote(bank or bank_id(), safe='')}{suffix}"


def _call(method: str, path: str, body: Optional[dict] = None, timeout: float = 10.0) -> tuple[Optional[int], Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base_url() + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8", "replace"))
        except (json.JSONDecodeError, OSError):
            detail = None
        return e.code, detail
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as e:
        log.debug("hindsight %s %s failed: %s", method, path, e)
        return None, None


_bank_ready: set = set()


def _ensure_bank(bank: Optional[str] = None) -> bool:
    """Create the bank on first use (PUT is create-or-update)."""
    key = (base_url(), bank or bank_id())
    if key in _bank_ready:
        return True
    status, data = _call("PUT", _bank_path("", bank), {}, timeout=60.0)
    if status is not None and 200 <= status < 300:
        _bank_ready.add(key)
        return True
    if status is not None:      # for example too little shared memory (docs/deployment/docker-compose.md)
        log.warning("Hindsight couldn't make a memory store: %s", _detail(data) or status)
    return False


def clean_text(text: str) -> str:
    """Hindsight appends ' | When: ... | Involving: ...' to facts; people
    only need the sentence."""
    return (text or "").split(" | ")[0].strip()


# ── Choosing the memory bank (Nov 2026) ─────────────────────────────
# One Hindsight can hold several banks, for example one for FreeHand and
# one for Hermes. People choose which FreeHand uses: its own (the safe
# default) or one they share on purpose.

BANK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def list_banks() -> dict:
    """The banks on this Hindsight, with how many memories each holds."""
    from core import memory_stores
    code, data = _call("GET", "/v1/default/banks?limit=100", timeout=8.0)
    if code != 200 or not isinstance(data, dict):
        return {"error": "FreeHand's memory (Hindsight) isn't reachable right now.", "banks": [], "current": bank_id()}
    banks = [{
        "bank_id": str(b.get("bank_id") or ""),
        "facts": int(b.get("fact_count") or 0),
        "last_write": b.get("last_write_at") or "",
    } for b in data.get("banks") or [] if isinstance(b, dict) and b.get("bank_id")
        and not memory_stores.is_a_persons(b["bank_id"])]     # other people's aren't the owner's to choose
    current = bank_id()
    if not any(b["bank_id"] == current for b in banks):
        # Not created yet (FreeHand creates its bank on first use).
        banks.append({"bank_id": current, "facts": 0, "last_write": "", "new": True})
    banks.sort(key=lambda b: (b["bank_id"] != current, b["bank_id"].lower()))
    return {"banks": banks, "current": current}


def choose_bank(new_bank: str) -> dict:
    """Make FreeHand use another bank (created on first use if new)."""
    from core import memory_stores
    new_bank = (new_bank or "").strip()
    if memory_stores.is_a_persons(new_bank):
        return {"ok": False, "message": "That bank holds someone else's memories, so choose another."}
    if not BANK_ID_RE.match(new_bank):
        return {"ok": False, "message": "Use letters, numbers, dashes, dots or underscores for the bank's name, up to 64."}
    from core.agent_config import _load_settings, _save_settings
    settings = _load_settings()
    mem = settings.get("memory") if isinstance(settings.get("memory"), dict) else {}
    mem["bank_id"] = new_bank
    settings["memory"] = mem
    _save_settings(settings)
    return {"ok": True, "bank_id": new_bank,
            "message": f"FreeHand now keeps your memories in the bank \"{new_bank}\". Memories in the old bank are still there."}


def status() -> dict:
    """For the Memory page: is long-term memory working, and where."""
    if not enabled():
        return {"enabled": False, "reachable": False, "bank_id": bank_id()}
    code, _ = _call("GET", "/health", timeout=3.0)
    return {"enabled": True, "reachable": code == 200, "bank_id": bank_id(), "url": base_url()}


def _find(memory_id: str) -> Optional[tuple]:
    """(the bank it's in, the memory) if the current person may see it."""
    from core import memory_stores
    for bank, tags, match in memory_stores.places():
        code, data = _call("GET", _bank_path(f"/memories/{urllib.parse.quote(memory_id, safe='')}", bank))
        if code == 200 and isinstance(data, dict):
            have = set(data.get("tags") or [])
            if have & set(tags) or (not have and match == "any"):
                return bank, data
    return None


def _in_each(places: list, ask) -> list:
    """``ask(bank, tags, match)`` for every place at the same time."""
    if len(places) < 2:
        return [ask(*place) for place in places]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(len(places)) as pool:
        return list(pool.map(lambda place: ask(*place), places))


def _best_first(answers: list) -> list:
    """Results from several stores, the best match first. Each store's own
    order is kept when Hindsight doesn't say how good they are."""
    found = [(-float((r.get("scores") or {}).get("final") or 0), rank, r)
             for answer in answers for rank, r in enumerate(answer) if isinstance(r, dict)]
    return [r for _score, _rank, r in sorted(found, key=lambda f: f[:2])]


# ── Backups (core/backups.py) ────────────────────────────────────────
# Hindsight writes a whole bank to a zip file, and makes a new bank from
# one, without using any AI.

class CantImport(Exception):
    """Hindsight answered, and it can't put these memories back."""


def _wait_for(operation: str, bank_path: str, minutes: float) -> dict:
    path = f"{bank_path}/operations/{urllib.parse.quote(operation, safe='')}"
    until = time.monotonic() + minutes * 60
    while time.monotonic() < until:
        code, data = _call("GET", path)
        state = data.get("status") if code == 200 and isinstance(data, dict) else None
        if state == "completed":
            return data
        if state in ("failed", "cancelled", "not_found"):
            raise CantImport(str(data.get("error_message") or state))
        time.sleep(1)
    _call("DELETE", path)       # stop it
    raise CantImport("it took too long")


def export_bank(to, bank: Optional[str] = None) -> str:
    """Write a whole memory bank (the owner's) to the file ``to``. Returns
    "saved", "none" (nothing was ever remembered) or "missing" (memory
    can't be reached, so the backup is without it)."""
    code, _ = _call("GET", "/health", timeout=5.0)
    if code != 200:
        return "missing" if enabled() else "none"
    return _export(to, _bank_path("", bank))


def _export(to, bank: str, query: str = "") -> str:
    import shutil
    code, data = _call("POST", f"{bank}/transfer/export{query}", timeout=30.0)
    if code == 404 and "bank" in json.dumps(data or "").lower():
        return "none"
    if code != 202 or not isinstance(data, dict) or not data.get("operation_id"):
        return "missing"
    operation = str(data["operation_id"])
    try:
        done = _wait_for(operation, bank, minutes=15)
        where = str((done.get("result_metadata") or {}).get("download_url") or "")
        if not where.startswith("/v1/"):
            return "missing"
        with urllib.request.urlopen(base_url() + where, timeout=60) as r, open(to, "wb") as out:
            shutil.copyfileobj(r, out, 1024 * 1024)
        return "saved"
    except (CantImport, OSError) as e:
        log.warning("memories couldn't be exported: %s", e)
        return "missing"
    finally:
        # Hindsight keeps every export until it's told not to, so a daily
        # backup would slowly fill the disk.
        _call("DELETE", f"{bank}/operations/{urllib.parse.quote(operation, safe='')}/delete", timeout=30.0)


def import_bank(archive, target: Optional[str] = None) -> bool:
    """Put exported memories in a bank of their own: ``target``, or without
    one, a new bank the owner uses from now on. The bank FreeHand used until
    now isn't touched. False when memory can't be reached yet; raises
    CantImport when it can't be done."""
    code, _ = _call("GET", "/health", timeout=5.0)
    if code != 200 or not _ensure_bank():
        return False
    if target:
        return _send_archive(archive, {"mode": "restore", "target_bank_id": target})
    name = re.sub(r"-restored-\d+$", "", bank_id())[:40]
    target = f"{name}-restored-{time.strftime('%Y%m%d%H%M%S')}"
    if not _send_archive(archive, {"mode": "restore", "target_bank_id": target}):
        return False
    chosen = choose_bank(target)
    if not chosen.get("ok"):
        raise CantImport(chosen.get("message", ""))
    return True


def copy_documents(source: str, to: str, ids: list) -> None:
    """Copy documents, with what's remembered from them, to another bank.
    Hindsight does it without any AI, and only makes its summaries again."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "memories.zip"
        query = "?" + urllib.parse.urlencode(
            {"document_id": ids, "include_bank_config": "false", "include_history": "false"}, doseq=True)
        if _export(archive, _bank_path("", source), query) != "saved" or not _send_archive(
                archive, {"mode": "merge", "document_conflict": "replace"}, to):
            raise CantImport("memory couldn't be reached")


def _send_archive(archive, how: dict, bank: Optional[str] = None) -> bool:
    """An export, into Hindsight. False when it can't be reached."""
    import http.client
    from pathlib import Path
    path = Path(archive)
    edge = "freehand-" + os.urandom(12).hex()
    start = (f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="memories.zip"\r\n'
             "Content-Type: application/zip\r\n\r\n").encode()
    end = f"\r\n--{edge}--\r\n".encode()

    def body():
        yield start
        with open(path, "rb") as f:
            while chunk := f.read(1024 * 1024):
                yield chunk
        yield end
    request = urllib.request.Request(
        f"{base_url()}{_bank_path('', bank)}/transfer/import?" + urllib.parse.urlencode(how),
        data=body(), method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={edge}",
                 "Content-Length": str(len(start) + path.stat().st_size + len(end))})
    try:
        with urllib.request.urlopen(request, timeout=300) as r:
            operation = json.loads(r.read())["operation_id"]
    except urllib.error.HTTPError as e:
        raise CantImport(f"{e.code} {e.read()[:200]!r}")
    except (urllib.error.URLError, http.client.HTTPException, OSError):
        return False
    except (ValueError, KeyError, TypeError):
        raise CantImport("it gave no operation")
    _wait_for(str(operation), _bank_path("", bank), minutes=60)
    return True


SHARED_TAG = "shared"


def _to_change(memory_id: str) -> tuple:
    """(the bank it's in, None), or (None, why the current person may not
    correct or forget it). Anyone recalls the shared pool; only the person
    who shared a memory, or the owner, changes it."""
    from core import people
    found = _find(memory_id)
    if not found:
        return None, "FreeHand couldn't find that memory."  # someone else's is "not found", like a wrong id
    bank, data = found
    tags = set(data.get("tags") or [])
    me = people.current()
    if SHARED_TAG in tags and me != people.OWNER_ID and f"person:{me}" not in tags:
        owner = people.list_people()[0]["name"]
        return None, f"Someone else shared that memory, so only they or {owner} can change it."
    return bank, None


# Hindsight finds memories at once, but ranking hundreds of them can take a
# slow or busy computer longer than anyone should wait for an answer. Then
# FreeHand asks for a smaller search, and goes on doing so for a while.
QUICK_FOR = 600.0
_quick_until = 0.0
_gave_up = 0                # searches in a row with no answer in time


def too_slow() -> bool:
    """Is FreeHand answering without its memories, because even the small
    search takes too long? (core/health.py)"""
    return _gave_up >= 2


def _search(bank: str, body: dict, timeout: float) -> list:
    global _quick_until, _gave_up
    for budget in ("low",) if time.monotonic() < _quick_until else ("mid", "low"):
        began = time.monotonic()
        code, data = _call("POST", _bank_path("/memories/recall", bank), {**body, "budget": budget}, timeout=timeout)
        if code is not None:
            _gave_up = 0
            return (data.get("results") or []) if code == 200 and isinstance(data, dict) else []
        if time.monotonic() - began < timeout * 0.9:
            return []           # it isn't there, which is another matter
        if budget == "mid":
            log.warning("searching the memories took over %.0f seconds, so FreeHand does smaller searches for now",
                        timeout)
            _quick_until = time.monotonic() + QUICK_FOR
    _gave_up += 1
    log.warning("the memories couldn't be searched in time, so FreeHand answered without them")
    return []


def recall(query: str, max_tokens: int = 600, timeout: float = 6.0) -> list[str]:
    """Short lines FreeHand should know for this message. [] on any problem."""
    from core import memory_stores
    if not enabled() or not (query or "").strip():
        return []

    def ask(bank, tags, match):
        if not _ensure_bank(bank):
            return []
        return _search(bank, {"query": query[:2000], "max_tokens": max_tokens, "prefer_observations": True,
                              "tags": tags, "tags_match": match}, timeout)
    answers = _in_each(memory_stores.places(), ask)
    # Several stores together may say no more than one would: it's paid for
    # with every message (about four letters to a token).
    room = max_tokens * 4 if sum(map(bool, answers)) > 1 else None
    lines, seen = [], set()
    for r in _best_first(answers):
        text = clean_text(r.get("text", ""))
        if not text or text.lower() in seen:
            continue
        if room is not None:
            room -= len(text)
            if room < 0:
                break
        seen.add(text.lower())
        lines.append(text)
    return lines


def _place_for(shared: bool = False) -> Optional[str]:
    """The store a new memory of the current person goes in, made if it
    isn't there yet. None when that can't be."""
    from core import memory_stores, people
    try:
        bank = memory_stores.shared(make=True) if shared else memory_stores.own(people.current())
        if bank and not _ensure_bank(bank):
            bank = memory_stores.until_moved()
    except memory_stores.StoresError as e:
        log.warning("the list of memory stores can't be read: %s", e)
        return None
    return bank if bank and _ensure_bank(bank) else None


def retain(text: str, context: str = "", wait: bool = False, shared: bool = False) -> dict:
    """Save text (a conversation turn or a fact). Background by default.
    ``shared``: into the shared pool everyone on this FreeHand recalls
    ("share this with the office"), still marked as whose it was."""
    if not enabled():
        return {"error": "Long-term memory is turned off."}
    text = (text or "").strip()
    if not text:
        return {"error": "Nothing to remember."}
    if looks_secret(text):
        return {"error": "That looks like a password or key, so FreeHand won't keep it in memory."}
    bank = _place_for(shared)
    if not bank:
        return {"error": "FreeHand's memory (Hindsight) isn't reachable right now."}
    # Whose memory this is (core/people.py). Recall, the Memory page and
    # forgetting only reach the person's own and the shared pool
    # (memory_stores.places).
    from core import people
    item = {"content": text[:8000], "tags": people.memory_tags() + ([SHARED_TAG] if shared else []),
            "metadata": {"person": people.current()}}
    if context:
        item["context"] = context[:200]
    code, data = _call(
        "POST", _bank_path("/memories", bank), {"items": [item], "async": not wait},
        timeout=120.0 if wait else 15.0,
    )
    if code is None or not (200 <= code < 300):
        return {"error": "FreeHand couldn't save that to memory. Try again later."}
    return {"saved": True}


def retain_many(lines: list, context: str, tag: str) -> dict:
    """Save several facts at once, marked with ``tag`` so they can all be
    found again (core/chat_import.py: what came from ChatGPT or Claude).
    Lines that look like a password or key are left out. In the
    background: Hindsight works through them in its own time."""
    if not enabled():
        return {"error": "Long-term memory is turned off."}
    clean = [str(x).strip()[:2000] for x in lines if str(x or "").strip()]
    kept = [x for x in clean if not looks_secret(x)]
    if not kept:
        return {"saved": 0, "left_out": len(clean)}
    bank = _place_for()
    if not bank:
        return {"error": "FreeHand's memory (Hindsight) isn't reachable right now."}
    from core import people
    tags = people.memory_tags() + [tag]
    items = [{"content": x, "tags": tags, "context": context[:200], "metadata": {"person": people.current()}}
             for x in kept]
    for start in range(0, len(items), 50):  # a few requests, not hundreds
        code, _ = _call("POST", _bank_path("/memories", bank), {"items": items[start:start + 50], "async": True},
                        timeout=30.0)
        if code is None or not (200 <= code < 300):
            return {"error": "FreeHand couldn't save those to memory. Try again later.", "saved": start}
    return {"saved": len(kept), "left_out": len(clean) - len(kept)}


def forget_tagged(tag: str) -> Optional[int]:
    """Delete the current person's memories marked with ``tag`` (their
    documents, so the facts and summaries made from them go too). How
    many, or None if memory can't be reached."""
    from core import memory_stores
    if not enabled():
        return 0
    done = 0
    for bank, tags, _match in memory_stores.places():
        gone = _forget_tagged_in(bank, tag) if tags[0] != SHARED_TAG else 0
        if gone is None:
            return None
        done += gone
    return done


def _forget_tagged_in(bank: str, tag: str) -> Optional[int]:
    from core import people
    if not _ensure_bank(bank):
        return None
    me, done = f"person:{people.current()}", 0
    for _ in range(1000):
        params = {"tags": [me, tag], "tags_match": "all_strict", "limit": 100}  # theirs, from this import
        code, data = _call("GET", _bank_path("/documents?" + urllib.parse.urlencode(params, doseq=True), bank))
        if code != 200 or not isinstance(data, dict):
            return None
        mine = [d for d in data.get("items") or [] if isinstance(d, dict) and d.get("id")
                and me in (d.get("tags") or []) and tag in (d.get("tags") or [])]
        if not mine:
            return done
        for d in mine:
            code, _ = _call("DELETE", _bank_path(f"/documents/{urllib.parse.quote(d['id'], safe='')}", bank), timeout=60.0)
            if code is None or not 200 <= code < 300:
                return None
            done += 1
    return done


def list_facts(limit: int = 50, offset: int = 0, query: str = "") -> dict:
    """Editable facts, newest first, for the Memory page."""
    from core import memory_stores, people
    me = people.current()

    def ask(place, fact_type):
        bank, tags, match = place
        if not _ensure_bank(bank):
            return None
        # Fetch generously: duplicates are merged below.
        params = {"type": fact_type, "state": "valid", "limit": min(1000, (limit + offset) * 2),
                  "tags": tags, "tags_match": match}
        if query:
            params["q"] = query
        code, data = _call("GET", _bank_path("/memories/list?" + urllib.parse.urlencode(params, doseq=True), bank))
        return [(fact_type, m) for m in data.get("items") or []] if code == 200 and isinstance(data, dict) else None
    places = [(place, fact_type) for place in memory_stores.places() for fact_type in EDITABLE_TYPES]
    answers = _in_each(places, ask)
    if not answers or None in answers:
        return {"error": "FreeHand's memory (Hindsight) isn't reachable right now.", "items": []}
    items, met = [], set()
    for fact_type, m in (found for answer in answers for found in answer):
        if m.get("id") in met:
            continue
        met.add(m.get("id"))
        mtags = set(m.get("tags") or [])
        mine = f"person:{me}" in mtags or (
            me == people.OWNER_ID and not any(t.startswith("person:") for t in mtags))
        shared = SHARED_TAG in mtags
        items.append({
            "id": m.get("id"),
            "text": clean_text(m.get("text", "")),
            "when": m.get("mentioned_at") or m.get("date") or "",
            "type": fact_type,
            "shared": shared,
            "mine": mine,
            "can_change": mine or not shared or me == people.OWNER_ID,
        })
    items.sort(key=lambda m: m["when"] or "", reverse=True)
    # The same fact is often saved more than once (said on the Memory page,
    # then again in a chat). Show it once; "ids" holds every copy so
    # Forget and Correct handle them all.
    merged: dict = {}
    for m in items:
        key = m["text"].lower()
        if key in merged:
            if m["id"] not in merged[key]["ids"]:
                merged[key]["ids"].append(m["id"])
        else:
            merged[key] = {**m, "ids": [m["id"]]}
    unique = list(merged.values())
    return {"items": unique[offset:offset + limit], "total": len(unique)}


def update_fact(memory_id: str, text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {"error": "The memory can't be empty. Use Forget to remove it."}
    if looks_secret(text):
        return {"error": "That looks like a password or key, so FreeHand won't keep it in memory."}
    bank, refused = _to_change(memory_id)
    if refused:
        return {"error": refused}
    code, data = _call("PATCH", _bank_path(f"/memories/{urllib.parse.quote(memory_id, safe='')}", bank),
                       {"text": text[:2000]}, timeout=60.0)
    if code == 200:
        return {"updated": True}
    return {"error": _detail(data) or "FreeHand couldn't change that memory."}


def forget_fact(memory_id: str, reason: str = "Forgotten at the user's request") -> dict:
    bank, refused = _to_change(memory_id)
    if refused:
        return {"error": refused}
    mid = urllib.parse.quote(memory_id, safe="")
    # Hindsight also builds summary "observations" from facts. Retiring a
    # fact left those in place, so a forgotten fact could still be recalled
    # through its summary. Clear them first.
    _call("DELETE", _bank_path(f"/memories/{mid}/observations", bank), timeout=30.0)
    code, data = _call("PATCH", _bank_path(f"/memories/{mid}", bank),
                       {"state": "invalidated", "reason": reason[:200]}, timeout=30.0)
    if code == 200:
        return {"forgotten": True}
    return {"error": _detail(data) or "FreeHand couldn't forget that memory."}


def forget_matching(description: str) -> dict:
    """For "forget that ..." in chat: retire the closest matching fact."""
    from core import memory_stores
    places = memory_stores.places()

    def ask(bank, tags, match):
        if not _ensure_bank(bank):
            return None
        code, data = _call(
            "POST", _bank_path("/memories/recall", bank),
            {"query": description[:1000], "types": list(EDITABLE_TYPES), "max_tokens": 300,
             "tags": tags, "tags_match": match},
            timeout=45.0,       # the whole search, however long: it must be the right one
        )
        if code is None:
            return None
        return (data.get("results") or []) if code == 200 and isinstance(data, dict) else []
    answers = _in_each(places, ask)
    if not answers or None in answers:
        return {"error": "FreeHand's memory (Hindsight) isn't reachable right now."}
    results = _best_first(answers)
    if not results:
        return {"error": "FreeHand couldn't find a memory like that."}
    best = results[0]
    text = clean_text(best.get("text", ""))
    # Retire every saved copy of the same fact, not just the closest one.
    ids = list(dict.fromkeys(r.get("id", "") for r in results
                             if clean_text(r.get("text", "")).lower() == text.lower()))
    out = {}
    for mid in ids or [best.get("id", "")]:
        out = forget_fact(mid)
        if out.get("error"):
            return out
    out["text"] = text
    return out


def _detail(data: Any) -> str:
    if isinstance(data, dict):
        d = data.get("detail")
        if isinstance(d, str):
            return d[:200]
    return ""
