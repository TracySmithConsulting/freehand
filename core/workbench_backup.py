"""The workbench's projects, for a backup (core/backups.py).

The workbench keeps its projects in its own container. It packs each
person's as that person (workbench/ops.py pack_all): the files, git history,
undo history and plans, without the folders that can be made again
(node_modules, .venv), the bin, and copies shared with others. FreeHand
only stores the packed files, and never unpacks them itself.

Putting them back never loses anything: a project that has changed since
goes into the workbench's bin first, and newer projects stay.
"""
from __future__ import annotations

import gzip
import http.client
import json
import logging
import shutil
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core.tools import workbench

log = logging.getLogger("freehand.backups")

MB = 1024 * 1024
WHOLE = ".whole"        # the last thing in a pack (workbench/ops.py)
TROUBLE = (OSError, ValueError, http.client.HTTPException)


class CantPutBack(Exception):
    """Why, in words for the person."""


class TooBig(Exception):
    pass


def installed() -> bool:
    return bool(workbench._key())


def _request(path: str, body, length: int = 0):
    headers = {"Authorization": f"Bearer {workbench._key()}", "Content-Type": "application/octet-stream"}
    if length:
        headers["Content-Length"] = str(length)
    return urllib.request.Request(workbench.URL + path, data=body, headers=headers, method="POST")


def _limit() -> int:
    return workbench.settings()["disk_gb"] * 1024 ** 3


def whose(tries: int = 10, wait: float = 2.0):
    """{person: bytes} of everyone with projects; None when the workbench
    can't be reached (it may still be starting)."""
    for left in range(tries, 0, -1):
        try:
            body = json.dumps({"person": "owner", "op": "whose", "limit_bytes": _limit()}).encode()
            with urllib.request.urlopen(_request("/op", body), timeout=60) as r:
                people = json.loads(r.read()).get("people")
            return people if isinstance(people, dict) else None     # None: a workbench from before this
        except urllib.error.HTTPError as e:
            log.warning("backup: the workbench answered %s", e.code)
            return None
        except TROUBLE:
            if left > 1:
                time.sleep(wait)
    return None


def _check(path: Path) -> dict:
    """Read a whole pack: what its last part says about it."""
    about = None
    with gzip.open(path) as unzipped:
        with tarfile.open(fileobj=unzipped, mode="r|") as tar:
            for member in tar:
                about = json.loads(tar.extractfile(member).read()) if member.name == WHOLE else None
        while unzipped.read(MB):        # to the end, where its checksum is
            pass
    if not isinstance(about, dict):
        raise ValueError("it was cut off")
    return about


def export_all(folder: Path, most: int) -> tuple[str, dict]:
    """Everyone's projects into ``folder``, at most ``most`` bytes. Returns
    how it went ("saved", "none", "missing", "too big" or "no room") and
    {file: person}."""
    if not installed():
        return "none", {}
    people = whose()
    if people is None:
        return "missing", {}
    people = {person: size for person, size in people.items() if size}
    if not people:
        return "none", {}
    folder.mkdir(parents=True, exist_ok=True)
    # Twice: once here, and once in the backup.
    if shutil.disk_usage(folder).free < 2 * min(sum(people.values()), most) + 300 * MB:
        return "no room", {}
    packed, total = {}, 0
    try:
        for number, person in enumerate(sorted(people), 1):
            to = folder / f"{number}.tar.gz"
            body = json.dumps({"person": person}).encode()
            with urllib.request.urlopen(_request("/pack", body), timeout=300) as r, open(to, "wb") as out:
                while chunk := r.read(MB):
                    total += len(chunk)
                    if total > most:
                        raise TooBig
                    out.write(chunk)
            skipped = _check(to).get("skipped")
            if skipped:
                log.warning("backup: %s of the workbench's files couldn't be read", skipped)
            packed[to.name] = person
    except TooBig:
        return "too big", {}
    except (*TROUBLE, tarfile.TarError, EOFError) as e:
        log.warning("backup: the workbench's projects couldn't be packed: %s", e)
        return "missing", {}
    return "saved", packed


def put_back(path: Path, person: str) -> dict:
    """One person's projects, back into the workbench."""
    where = "/unpack?" + urllib.parse.urlencode({"person": person, "limit_bytes": _limit()})
    try:
        with open(path, "rb") as f, urllib.request.urlopen(
                _request(where, f, path.stat().st_size), timeout=1800) as r:
            result = json.loads(r.read())
    except TROUBLE as e:
        log.warning("the workbench's projects couldn't be put back: %s", e)
        raise CantPutBack("The workbench stopped answering.")
    if result.get("error"):
        raise CantPutBack(result["error"])
    return result
