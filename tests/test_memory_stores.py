"""Each person's memories in a store of their own, and moving there from the
one everybody shared (core/memory_stores.py)."""
import contextlib

import pytest

from core import agent_config, backups, database, leaving, long_memory, memory_stores, notices, people
from tests.pretend_hindsight import OWNERS, PretendHindsight


@contextlib.contextmanager
def as_person(person_id):
    token = people.set_current(person_id)
    try:
        yield
    finally:
        people.reset(token)


@pytest.fixture
def bank(monkeypatch):
    """Everyone's memories in one bank, as they were until December 2026."""
    s = agent_config._load_settings()
    s.update(owner_name="Tracy", people=[{"id": "thandi", "name": "Thandi", "role": "member"},
                                         {"id": "sam", "name": "Sam", "role": "member"}])
    agent_config._save_settings(s)
    b = PretendHindsight(monkeypatch)
    b.add("Tracy likes long walks", ["person:owner"])
    b.add("An old one without a label", [])
    b.add("Thandi takes rooibos", ["person:thandi"])
    b.add("Sam plays chess", ["person:sam"])
    b.add("The office closes at 5", ["person:thandi", "shared"])
    return b


def known_to(person):
    with as_person(person):
        recalled = sorted(long_memory.recall("anything to know?"))
        assert recalled == sorted(m["text"] for m in long_memory.list_facts()["items"])
        return recalled


EVERYONE = {"owner": ["An old one without a label", "The office closes at 5", "Tracy likes long walks"],
            "thandi": ["Thandi takes rooibos", "The office closes at 5"],
            "sam": ["Sam plays chess", "The office closes at 5"]}


def everyone_knows_theirs():
    return {p: known_to(p) for p in EVERYONE} == EVERYONE


# ── New memories ─────────────────────────────────────────────────────

def test_new_memories_go_to_that_persons_store(bank):
    with as_person("sam"):
        long_memory.retain("Sam has a cat")
        long_memory.retain("The printer is upstairs", shared=True)
    long_memory.retain("Tracy has a dog")
    own, pool = memory_stores.own("sam"), memory_stores.shared()
    assert len({own, pool, OWNERS}) == 3
    assert bank.texts(own) == ["Sam has a cat"] and bank.texts(pool) == ["The printer is upstairs"]
    assert "Tracy has a dog" in bank.texts(OWNERS)


def test_even_without_any_labels_nobody_finds_someone_elses(bank):
    """The point of it: a mistake with the labels isn't a leak."""
    memory_stores.separate()
    for docs in bank.banks.values():
        for d in docs.values():
            d["tags"] = []
    with as_person("sam"):
        asked = {b for b, _tags, _match in memory_stores.places()}
    assert asked == {memory_stores.own("sam"), memory_stores.shared()}
    assert "Sam plays chess" not in known_to("owner")


def test_when_its_not_known_whose_store_none_is_used(bank):
    memory_stores.separate()
    memory_stores._file().write_text("{ damaged", encoding="utf-8")
    before = {b: bank.texts(b) for b in bank.banks}
    for who in ("sam", "somebody-gone"):
        with as_person(who):
            assert long_memory.recall("anything?") == []
            assert long_memory.retain("Sam's secret").get("error")
            assert long_memory.list_facts().get("error")
    assert {b: bank.texts(b) for b in bank.banks} == before
    assert "Tracy likes long walks" in known_to("owner")     # theirs is in the settings
    assert memory_stores._file().read_text(encoding="utf-8") == "{ damaged"


def test_someone_not_on_this_freehand_gets_no_store(bank):
    with as_person("bob"):
        assert long_memory.retain("Bob was here").get("error")
    assert memory_stores.own("bob") is None


def test_a_persons_store_isnt_offered_or_accepted_as_the_owners(bank):
    memory_stores.separate()
    assert [b["bank_id"] for b in long_memory.list_banks()["banks"]] == [OWNERS]
    assert not long_memory.choose_bank(memory_stores.own("sam"))["ok"]
    assert long_memory.choose_bank("another")["ok"]
    assert known_to("sam") == EVERYONE["sam"]       # only the owner's changed
    assert known_to("owner") == ["The office closes at 5"]


# ── The move ─────────────────────────────────────────────────────────

def test_everyone_knows_the_same_before_during_and_after_the_move(bank):
    assert everyone_knows_theirs()
    assert memory_stores.separate() is True
    assert everyone_knows_theirs()
    assert bank.texts(OWNERS) == ["An old one without a label", "Tracy likes long walks"]
    assert bank.texts(memory_stores.own("sam")) == ["Sam plays chess"]
    assert bank.texts(memory_stores.shared()) == ["The office closes at 5"]
    assert memory_stores.load()["from"] == []
    assert memory_stores.separate() is True         # and again is nothing


class CutOff(BaseException):
    """The computer went off."""


def test_cut_off_at_any_point_it_finishes_later(bank, monkeypatch):
    """Stopped at the first request, then at the second, and so on. Nobody
    ever misses a memory or sees one twice, and it's finished in the end."""
    for step in range(200):
        fresh = PretendHindsight(monkeypatch)
        for i, d in enumerate([("Tracy likes long walks", ["person:owner"]), ("An old one without a label", []),
                               ("Thandi takes rooibos", ["person:thandi"]), ("Sam plays chess", ["person:sam"]),
                               ("The office closes at 5", ["person:thandi", "shared"])]):
            fresh.add(*d)
        memory_stores._file().unlink(missing_ok=True)
        left = [step]

        def stop(method, path):
            if left[0] == 0:
                raise CutOff()
            left[0] -= 1
        fresh.before = stop
        try:
            memory_stores.separate()
            finished = True
        except CutOff:
            finished = False
        fresh.before = lambda method, path: None
        assert everyone_knows_theirs(), step
        assert memory_stores.separate() is True
        assert everyone_knows_theirs(), step
        assert len(fresh.memories) == 5, step
        if finished:
            break
    assert finished and step >= 15


def test_nothing_is_deleted_unless_the_copy_is_the_same(bank, monkeypatch):
    real = bank.copy

    def loses_a_word(source, to, ids):
        real(source, to, ids)
        bank.banks[to][ids[0]]["facts"][0]["text"] = "Sam plays"
    monkeypatch.setattr(long_memory, "copy_documents", loses_a_word)
    before = bank.texts(OWNERS)
    with pytest.raises(memory_stores.NotMoved):
        memory_stores.separate()
    assert bank.texts(OWNERS) == before and OWNERS in memory_stores.load()["from"]


def test_corrected_and_forgotten_halfway_stays_that_way(bank, monkeypatch):
    """The copy is made, and it's cut off before the original is deleted.
    What's changed then isn't undone when the move is done again."""
    bank.add("Sam has a cat", ["person:sam"])

    def stop(method, path):
        if method == "DELETE" and "/documents/" in path and memory_stores.load()["people"].get("sam"):
            raise CutOff()
    bank.before = stop
    with pytest.raises(CutOff):
        memory_stores.separate()
    bank.before = lambda method, path: None
    with as_person("sam"):
        facts = {f["text"]: f["ids"] for f in long_memory.list_facts()["items"]}
        first, *others = facts["Sam plays chess"]       # as the Memory page does it
        assert others and long_memory.update_fact(first, "Sam plays draughts").get("updated")
        assert all(long_memory.forget_fact(i).get("forgotten") for i in others)
        assert all(long_memory.forget_fact(i).get("forgotten") for i in facts["Sam has a cat"])
    assert memory_stores.separate() is True
    assert known_to("sam") == ["Sam plays draughts", "The office closes at 5"]


def test_what_was_forgotten_isnt_carried_along(bank):
    with as_person("sam"):
        long_memory.forget_matching("chess")
    assert memory_stores.separate() is True
    assert bank.banks.get(memory_stores.own("sam"), {}) == {}
    assert not any("person:sam" in d["tags"] for d in bank.banks[OWNERS].values())


def test_while_no_store_can_be_made_its_as_it_was(bank):
    """Hindsight with too little shared memory can't make a new bank."""
    bank.full = True
    assert everyone_knows_theirs()
    with pytest.raises(memory_stores.NotMoved):
        memory_stores.separate()
    with as_person("sam"):
        assert long_memory.retain("Sam has a cat").get("saved")
        assert long_memory.retain("The printer is upstairs", shared=True).get("saved")
    assert list(bank.banks) == [OWNERS]
    assert "Sam has a cat" in known_to("sam") and "Sam has a cat" not in known_to("owner") + known_to("thandi")
    assert "The printer is upstairs" in known_to("thandi")
    bank.full = False
    assert memory_stores.separate() is True
    assert "Sam has a cat" in known_to("sam") and "Sam has a cat" not in bank.texts(OWNERS)


def test_it_waits_for_what_is_still_coming_in(bank):
    bank.coming_in.add(OWNERS)
    assert memory_stores.separate() is False and len(bank.banks) == 1
    bank.coming_in.clear()
    assert memory_stores.separate() is True


def test_on_your_own_nothing_moves(bank):
    s = agent_config._load_settings()
    s["people"] = []
    agent_config._save_settings(s)
    bank.banks[OWNERS] = {k: d for k, d in bank.banks[OWNERS].items() if d["tags"] in ([], ["person:owner"])}
    assert memory_stores.separate() is True
    assert list(bank.banks) == [OWNERS] and len(bank.memories) == 2


def test_the_copy_from_before_an_update_is_made_first(bank, monkeypatch):
    needed = [True, True, False]
    monkeypatch.setattr(backups, "memories_are_needed", lambda: needed.pop(0))
    seen = []
    monkeypatch.setattr(memory_stores.time, "sleep", lambda s: seen.append(list(bank.banks)))
    memory_stores._separate_when_ready(tries=5, wait=0)
    assert seen == [[OWNERS], [OWNERS]] and everyone_knows_theirs()
    assert memory_stores.load()["from"] == []


# ── Someone leaves ───────────────────────────────────────────────────

@pytest.mark.parametrize("moved", [False, True])
@pytest.mark.parametrize("keep", [False, True])
def test_leaving_before_and_after_the_move(bank, moved, keep):
    if moved:
        memory_stores.separate()
    assert memory_stores.held("thandi") == 2
    assert memory_stores.let_go("thandi", keep) == 2
    assert not any("person:thandi" in m["tags"] for m in bank.memories)
    assert not any("thandi" in name for name in bank.banks)
    assert known_to("sam") == EVERYONE["sam"]           # what she shared stays
    assert known_to("owner") == sorted(EVERYONE["owner"] + (["Thandi takes rooibos"] if keep else []))
    if keep:
        assert bank.whose("Thandi takes rooibos") == ["person:owner"]
        assert "Thandi takes rooibos" in bank.texts(OWNERS)


def test_the_old_bank_is_kept_in_mind_while_a_leaver_isnt_finished(bank):
    bank.reachable = False
    s = agent_config._load_settings()
    s["people"] = [p for p in s["people"] if p["id"] != "thandi"]
    agent_config._save_settings(s)
    leaving._set_former("thandi", "Thandi", "delete")
    assert memory_stores.let_go("thandi", False) is None
    bank.reachable = True
    assert memory_stores.separate() is False        # everyone else's have moved
    assert bank.texts(memory_stores.own("sam")) == ["Sam plays chess"]
    assert memory_stores.let_go("thandi", False) == 2
    assert "Thandi takes rooibos" not in [m["text"] for m in bank.memories]


# ── Backups ──────────────────────────────────────────────────────────

@pytest.fixture
def made(bank, monkeypatch):
    monkeypatch.setattr(backups, "_version", lambda: "0.1.52")
    database.init_db().close()

    def go_back(change, before_memories=lambda: None):
        kept = backups._keep(backups.make("daily"), "daily")
        change()
        backups.stage(kept, backups.check(kept))
        backups.finish_restore()
        before_memories()
        backups._memories_back(tries=2, wait=0)
        return kept
    return go_back


def test_everyones_memories_come_back(bank, made):
    memory_stores.separate()
    old = memory_stores.own("sam")

    def later():
        with as_person("sam"):
            long_memory.forget_matching("chess")
            long_memory.retain("Something Sam said later")
    made(later)
    assert everyone_knows_theirs()
    assert memory_stores.own("sam") != old
    assert bank.texts(old) == ["Something Sam said later"]      # not touched
    assert notices.unseen("owner")[-1]["text"] == "Your memories are back too."
    # ...until Sam leaves: then those go as well.
    memory_stores.let_go("sam", False)
    assert not any("sam" in name for name in bank.banks)


def test_one_from_before_there_were_stores_is_moved_again(bank, made):
    made(lambda: None)
    assert everyone_knows_theirs()
    assert memory_stores.separate() is True
    assert everyone_knows_theirs()
    assert "Sam plays chess" not in bank.texts(long_memory.bank_id())


def test_a_backup_from_an_older_freehand(bank, made, monkeypatch):
    """Only memories.zip, and nothing in it about stores."""
    real = memory_stores.export_all
    monkeypatch.setattr(memory_stores, "export_all", lambda folder: (real(folder)[0], {"whose_memories": {}}))
    made(memory_stores.separate)
    assert everyone_knows_theirs()
    assert memory_stores.separate() is True and everyone_knows_theirs()


def test_putting_memories_back_cut_off_partway(bank, made):
    memory_stores.separate()

    def cut():
        done = []

        def stop(method, path):
            if method == "IMPORT":
                done.append(path)
                if len(done) == 2:
                    bank.banks[path] = {}       # half there
                    raise CutOff()
        bank.before = stop
        with pytest.raises(CutOff):
            backups._memories_back(tries=1, wait=0)
        bank.before = lambda method, path: None
        assert everyone_knows_theirs()          # still the ones from before
        cut.half = done[1]
    made(lambda: None, cut)
    assert everyone_knows_theirs() and cut.half not in bank.banks


def test_memories_that_cant_be_put_back_leave_nothing_behind(bank, made):
    memory_stores.separate()
    stores = memory_stores.load()

    def cant():
        def stop(method, path):
            if method == "IMPORT" and "thandi" in path:
                bank.banks[path] = {"1": {"id": "1", "tags": [], "facts": []}}
                raise long_memory.CantImport("no room")
        bank.before = stop
    before = set(bank.banks)
    made(lambda: None, cant)
    assert "couldn't put the memories" in notices.unseen("owner")[-1]["text"]
    assert set(bank.banks) == before and memory_stores.load() == stores and everyone_knows_theirs()


def test_hindsight_has_room_to_make_a_store():
    """Docker's 64 MB of shared memory isn't enough from a few thousand memories."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for name in ("compose.yml", "install/compose.yml"):
        hindsight = (root / name).read_text(encoding="utf-8").split("\n  hindsight:")[1].split("\n  freehand:")[0]
        assert "shm_size: 1gb" in hindsight, name


def test_a_backup_without_memories_changes_nobodys_store(bank, made):
    memory_stores.separate()
    stores = memory_stores.load()
    bank.reachable = False
    kept = made(lambda: setattr(bank, "reachable", True))
    assert backups.check(kept)["memories"] == "missing"
    assert memory_stores.load() == stores and everyone_knows_theirs()


def test_a_backup_has_all_of_the_memories_or_none(bank, monkeypatch, tmp_path):
    memory_stores.separate()
    real, seen = bank.export, []

    def second_fails(to, name=None):
        seen.append(name)
        return "missing" if len(seen) == 2 else real(to, name)
    monkeypatch.setattr(long_memory, "export_bank", second_fails)
    assert memory_stores.export_all(tmp_path / "m") == ("missing", {})
