"""Telling the owner a newer FreeHand is out (Dec 2026).

Jeffrey's first-run 401 was fixed in v0.1.33, but FreeHand doesn't update
itself and nothing told him. Now it asks GitHub at most once a day and the
console says how to get the new version."""
import asyncio
from pathlib import Path

import pytest

from core import new_version as nv

ROOT = Path(__file__).resolve().parent.parent


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def github(monkeypatch):
    """A pretend GitHub: answers with the next item each time it's asked."""
    answers, asked = [], []

    async def ask():
        asked.append(1)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(nv, "_ask_github", ask)
    monkeypatch.setattr(nv, "_kept", {"at": 0.0, "wait": 0, "latest": None})
    monkeypatch.delenv("FREEHAND_UPDATE_CHECK", raising=False)
    return answers, asked


def test_only_proper_newer_releases_count():
    assert nv.is_newer("0.1.34", "0.1.33")
    assert nv.is_newer("v0.2.0", "0.1.99")
    assert not nv.is_newer("0.1.33", "0.1.33")
    assert not nv.is_newer("0.1.32", "0.1.33")
    assert not nv.is_newer("0.1.34-beta", "0.1.33")
    assert not nv.is_newer("0.1.34", "0.1.0.dev1")


def test_a_newer_version_says_how_to_get_it(github, monkeypatch):
    github[0].append("0.1.34")
    monkeypatch.setattr(nv, "on_windows", lambda: True)
    said = run(nv.check("0.1.33"))
    assert said == {"version": "0.1.34", "how": nv.HOW_WINDOWS,
                    "page": "https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.34"}
    assert "right-click the FreeHand icon by the clock and choose Update FreeHand" in said["how"]
    monkeypatch.setattr(nv, "on_windows", lambda: False)
    assert run(nv.check("0.1.33"))["how"] == nv.HOW_LINUX


def test_up_to_date_says_nothing(github):
    github[0].append("0.1.33")
    assert run(nv.check("0.1.33")) == {}


def test_github_is_asked_at_most_once_a_day(github, monkeypatch):
    answers, asked = github
    answers += ["0.1.34", "0.1.35"]
    now = [1_000_000.0]
    monkeypatch.setattr(nv.time, "time", lambda: now[0])
    assert run(nv.latest()) == "0.1.34"
    now[0] += nv.ONE_DAY - 60
    assert run(nv.latest()) == "0.1.34" and len(asked) == 1
    now[0] += 120
    assert run(nv.latest()) == "0.1.35" and len(asked) == 2


def test_no_internet_tries_again_in_an_hour(github, monkeypatch):
    answers, asked = github
    answers += [OSError("no internet"), None, "0.1.34"]
    now = [1_000_000.0]
    monkeypatch.setattr(nv.time, "time", lambda: now[0])
    assert run(nv.check("0.1.33")) == {}
    now[0] += nv.AFTER_A_FAILURE - 60
    assert run(nv.check("0.1.33")) == {} and len(asked) == 1
    now[0] += 120
    assert run(nv.check("0.1.33")) == {} and len(asked) == 2  # GitHub busy
    now[0] += nv.AFTER_A_FAILURE + 1
    assert run(nv.check("0.1.33"))["version"] == "0.1.34"


def test_it_can_be_switched_off(github, monkeypatch):
    monkeypatch.setenv("FREEHAND_UPDATE_CHECK", "off")
    assert run(nv.check("0.1.33")) == {}
    assert github[1] == []


def test_only_the_owner_is_told():
    from fastapi.testclient import TestClient
    from server import app
    assert TestClient(app).get("/api/new-version").status_code == 401


def test_the_console_tells_the_owner_once():
    page = (ROOT / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    script = page[page.index("// ---- Is there a newer FreeHand?"):page.index("// ---- Status Region")]
    assert "apiFetch('/api/new-version')" in script
    assert "localStorage.setItem('freehand-new-version-later', d.version)" in script
    assert '<p id="new-version-text" role="status"></p>' in page
    init = page[page.index("// ---- Init ----"):]
    assert "if (me.owner && window.checkNewVersion) window.checkNewVersion();" in init
