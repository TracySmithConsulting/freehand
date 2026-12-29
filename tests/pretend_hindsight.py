"""A pretend Hindsight for the tests: several banks, each with documents
(one per thing remembered) and the facts in them, and labels that match the
way Hindsight's do. Its default match, "any", also gives what has no label;
the strict ones don't. Nothing here touches a real memory."""
import json
import urllib.parse
from pathlib import Path

from core import long_memory

OWNERS = "freehand"         # the owner's bank, unless they chose another


class PretendHindsight:
    def __init__(self, monkeypatch=None):
        self.banks: dict = {}           # {bank: {document id: document}}
        self.reachable = True
        self.coming_in: set = set()     # banks with something still on its way in
        self.before = lambda method, path: None     # a test may stop it here
        self.full = False               # no new banks can be made
        self.count = 0
        if monkeypatch is not None:
            monkeypatch.setattr(long_memory, "enabled", lambda: True)
            monkeypatch.setattr(long_memory, "_call", self.call)
            monkeypatch.setattr(long_memory, "copy_documents", self.copy)
            monkeypatch.setattr(long_memory, "export_bank", self.export)
            monkeypatch.setattr(long_memory, "import_bank", self.bring)
            long_memory._bank_ready.clear()

    # What the tests look at.

    def add(self, text, tags, bank=OWNERS, id=None):
        self.count += 1
        id = id or str(self.count)
        self.banks.setdefault(bank, {})[id] = {
            "id": id, "tags": list(tags), "facts": [{"id": f"f{id}", "text": text, "state": "valid"}]}
        return f"f{id}"

    def texts(self, bank):
        return sorted(f["text"] for d in self.banks.get(bank, {}).values() for f in d["facts"]
                      if f["state"] == "valid")

    @property
    def memories(self):
        return [{**f, "tags": d["tags"], "bank": bank} for bank, docs in self.banks.items()
                for d in docs.values() for f in d["facts"] if f["state"] == "valid"]

    def whose(self, text):
        return next(m["tags"] for m in self.memories if m["text"] == text)

    def lines(self, person):
        return [m["text"] for m in self.memories if f"person:{person}" in m["tags"]]

    # Hindsight.

    @staticmethod
    def _match(have, tags, mode):
        if not tags:
            return True
        if mode == "all_strict":
            return set(tags) <= set(have)
        return bool(set(have) & set(tags)) or (not have and mode == "any")

    def call(self, method, path, body=None, timeout=0):
        self.before(method, path)
        if not self.reachable:
            return None, None
        url = urllib.parse.urlsplit(path)
        q = urllib.parse.parse_qs(url.query)
        parts = [urllib.parse.unquote(p) for p in url.path.split("/")[4:]]
        if url.path == "/health":
            return 200, {}
        if not parts:
            return 200, {"banks": [{"bank_id": b, "fact_count": len(self.texts(b))} for b in self.banks]}
        name, rest = parts[0], parts[1:]
        if method == "PUT" and not rest and self.full and name not in self.banks:
            return 500, {"detail": "could not resize shared memory segment"}
        if method == "PUT" and not rest:
            self.banks.setdefault(name, {})
            return 200, {}
        if name not in self.banks:
            return 404, {"detail": "Bank not found"}
        bank = self.banks[name]
        if method == "DELETE" and not rest:
            del self.banks[name]
            return 200, {}
        tags, mode = q.get("tags"), q.get("tags_match", ["any"])[0]
        if rest == ["operations"]:
            return 200, {"operations": [{"task_type": "retain"}] if name in self.coming_in else []}
        if rest == ["memories"]:
            for item in body["items"]:
                self.add(item["content"], item.get("tags") or [], name)
            return 200, {}
        if rest == ["memories", "recall"]:
            return 200, {"results": [{"id": f["id"], "text": f["text"]} for d in bank.values()
                                     if self._match(d["tags"], body.get("tags"), body.get("tags_match", "any"))
                                     for f in d["facts"] if f["state"] == "valid"]}
        if rest == ["memories", "list"]:
            if q.get("type", ["world"]) != ["world"]:
                return 200, {"items": []}
            state = q.get("state", ["valid"])[0]
            return 200, {"items": [{**f, "fact_type": "world", "tags": d["tags"]} for d in bank.values()
                                   if self._match(d["tags"], tags, mode)
                                   and q.get("document_id", [d["id"]]) == [d["id"]]
                                   for f in d["facts"] if f["state"] == state]}
        if rest == ["documents"]:
            found = [{"id": d["id"], "tags": d["tags"]} for d in bank.values() if self._match(d["tags"], tags, mode)]
            start = int(q.get("offset", ["0"])[0])
            return 200, {"items": found[start:start + int(q["limit"][0])]}
        if rest[0] == "documents":
            if rest[1] not in bank:
                return 404, {}
            if method == "DELETE":
                del bank[rest[1]]
            else:
                bank[rest[1]]["tags"] = body["tags"]
            return 200, {}
        if rest[-1] == "observations":
            return 200, {}
        doc, fact = next(((d, f) for d in bank.values() for f in d["facts"] if f["id"] == rest[1]), (None, None))
        if fact is None:
            return 404, {"detail": "Memory not found"}
        if method == "GET":
            return 200, {**fact, "tags": doc["tags"]}
        fact.update({k: v for k, v in body.items() if k in ("text", "state")})
        return 200, {}

    def copy(self, source, to, ids):
        self.before("COPY", source)
        for i in ids:           # the documents keep their ids, the facts get new ones
            d, facts = self.banks[source][i], []
            for f in d["facts"]:
                if f["state"] == "valid":
                    self.count += 1
                    facts.append({**f, "id": f"f{self.count}"})
            self.banks[to][i] = {**d, "facts": facts}

    def export(self, to, bank=None):
        if not self.reachable:
            return "missing"
        bank = bank or long_memory.bank_id()
        if bank not in self.banks:
            return "none"
        Path(to).write_text(json.dumps(self.banks[bank]))
        return "saved"

    def bring(self, archive, target=None):
        self.before("IMPORT", target or "")
        if not self.reachable:
            return False
        bank = target or long_memory.bank_id() + "-restored"
        assert bank not in self.banks
        self.banks[bank] = json.loads(Path(archive).read_text())
        if not target:
            long_memory.choose_bank(bank)
        return True
