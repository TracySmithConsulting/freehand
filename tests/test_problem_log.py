"""What went wrong, kept in a file the owner can save (core/problem_log.py)."""
import logging

import pytest
from fastapi.testclient import TestClient

from core import agent_config, backups, database, people, problem_log, sessions
from server import SESSION_HEADER, app, get_or_create_api_key


@pytest.fixture
def kept():
    problem_log.start()
    yield database.VAULT_DIR / ".logs" / "freehand.log"
    problem_log.stop()


@pytest.mark.parametrize("as_the_web_server_sets_it", [True, False])
def test_warnings_and_errors_are_kept_and_the_rest_isnt(kept, monkeypatch, as_the_web_server_sets_it):
    monkeypatch.setattr(logging.getLogger("uvicorn"), "propagate", not as_the_web_server_sets_it)
    problem_log.start()
    logging.getLogger("core.anything").warning("the memory service didn't answer")
    logging.getLogger("core.anything").info("a message from Thandi")
    try:
        raise RuntimeError("the page broke")
    except RuntimeError:
        logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
    text = problem_log.text()
    assert "the memory service didn't answer" in text and "Thandi" not in text
    assert text.count("RuntimeError: the page broke") == 1


def test_the_containers_own_output_still_has_them(kept, capfd):
    problem_log.start()  # again, now that the test is listening
    logging.getLogger("core.anything").warning("still said out loud")
    assert "still said out loud" in capfd.readouterr().err


# Made up, and put together here so that no scanner takes them for real ones.
@pytest.mark.parametrize("text,made_up", [
    # (what is logged, the invented value that mustn't reach the file)
    ("GET https://api.telegram.org/bot%s/getUpdates", "123456789:" + "AAbb" * 9),
    ("Authorization: Bearer %s", "abcDEF123" * 3),
    ("the key %s was refused", "sk-" + "or-v1-abc123" * 3),
    ('{"client_secret": "%s"}', "two words"),
    ("{'api_key': '%s'}", "hunter2hunter2"),
    ("password=%s", "hunter2"),
    ("https://example.com/back?code=%s&state=1", "4/0Abcdef"),
    ("https://someone:%s@example.com/", "hunter2"),
])
def test_keys_and_passwords_are_taken_out(kept, text, made_up):
    logging.getLogger("core.anything").error(text % made_up)
    try:
        raise ValueError(text % made_up)
    except ValueError:
        logging.getLogger("core.anything").exception("it failed")
    assert "it failed" in problem_log.text() and made_up not in problem_log.text()


def test_ordinary_words_stay():
    for text in ("the token has expired", "agent.db is locked", "reply took 12:30:15", "http://hindsight:8888/health"):
        assert problem_log.without_secrets(text) == text


def test_it_never_grows_past_its_size(kept, monkeypatch):
    monkeypatch.setattr(problem_log, "MAX_BYTES", 2000)
    problem_log.start()
    for n in range(200):
        logging.getLogger("core.anything").warning("problem number %03d", n)
    files = list(kept.parent.iterdir())
    assert len(files) == 4 and sum(f.stat().st_size for f in files) <= 8000
    text = problem_log.text()
    assert text.index("problem number 198") < text.index("problem number 199") and "number 000" not in text


def test_freehand_starts_even_if_it_cant_be_kept(capfd):
    (database.VAULT_DIR / ".logs").write_text("in the way")
    problem_log.start()
    try:
        logging.getLogger("core.anything").warning("still said")
        err = capfd.readouterr().err
    finally:
        problem_log.stop()
    assert "can't keep its log file" in err and "still said" in err and problem_log.text() == ""


def test_only_the_owner_can_save_it(monkeypatch):
    import server
    monkeypatch.setattr(server, "get_scheduler", lambda: None)  # it would work on in the tests after this one
    s = agent_config._load_settings()
    s["people"] = [{"id": "thandi", "name": "Thandi", "role": "member"}]
    agent_config._save_settings(s)
    with TestClient(app) as web:  # FreeHand's own start begins the log
        logging.getLogger("core.anything").error("something broke")
        r = web.get("/api/problem-log", headers={"X-API-Key": get_or_create_api_key()})
        assert r.status_code == 200 and "something broke" in r.text and r.headers["cache-control"] == "no-store"
        assert web.get("/api/problem-log", headers={SESSION_HEADER: sessions.start("thandi")}).status_code == 403
        assert web.get("/api/problem-log").status_code == 401


def test_it_stays_out_of_backups_and_away_from_tools(kept):
    logging.getLogger("core.anything").error("something broke")
    assert not people.may_read_vault_file(".logs/freehand.log")
    (database.VAULT_DIR / "note.md").write_text("mine")
    names = [p.name for p in backups._files()]
    assert "note.md" in names and "freehand.log" not in names
