"""The monthly reminder about newer versions and Ollama models (Jan 2027)."""
import re
from pathlib import Path

import pytest

from scripts import check_new_versions as cv

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "compose.yml").read_text(encoding="utf-8")


def _web(latest="v99.0.0", suggestions=()):
    def fetch(url):
        if url.startswith("https://api.github.com/"):
            return {"tag_name": latest}
        return {"recommendations": [{"model": m, "vram_bytes": 6_000_000_000} for m in suggestions]}
    return fetch


class Models:
    CANDIDATES = (("old:4b", 2.5, ""), ("plain:1b", 1.0, ""))
    LAST_CHECKED = "2027-01-01"
    day = staticmethod(lambda iso: "1 January 2027")
    can_use_tools = staticmethod(lambda name: {"old:4b": True, "plain:1b": False, "new:4b": True}.get(name))


@pytest.mark.parametrize("image", [p[1] for p in cv.PROGRAMS])
def test_every_file_names_the_same_version_and_code(image):
    found = set()
    for path in ("compose.yml", "install/compose.yml", "scripts/provision_tenant.py"):
        text = (ROOT / path).read_text(encoding="utf-8")
        found.add(re.search(re.escape(image) + r'"?\s*"?@sha256:([0-9a-f]{64})"?\s+# (v[\d.]+)', text).groups())
    assert len(found) == 1
    assert cv.pinned(image, COMPOSE) == found.pop()[1]


def test_a_newer_version_is_reported_with_what_changed(monkeypatch):
    monkeypatch.setattr(cv, "fetch", _web("v99.0.0"))
    lines = cv.program_lines(COMPOSE)
    assert len(lines) == 2 and all("v99.0.0 is out" in line and "/compare/v" in line for line in lines)


def test_the_same_or_an_older_version_is_up_to_date(monkeypatch):
    monkeypatch.setattr(cv, "fetch", _web("v0.9"))
    assert all("up to date" in line for line in cv.program_lines(COMPOSE))
    assert cv._numbers("v1.10.0") > cv._numbers("v1.9.3") and cv._numbers("v1.2") == cv._numbers("1.2.0")


def test_no_answer_is_said_and_not_called_up_to_date(monkeypatch):
    def down(url):
        raise OSError("no internet")
    monkeypatch.setattr(cv, "fetch", down)
    assert all("couldn't check" in line for line in cv.program_lines(COMPOSE))
    assert "couldn't be read" in cv.model_lines(Models)[-1]


def test_odd_names_from_elsewhere_stay_out_of_the_issue(monkeypatch):
    monkeypatch.setattr(cv, "fetch", _web("v9 @somebody", ["new:4b", "x](http://bad.example):1", "big:cloud"]))
    assert all("couldn't check" in line for line in cv.program_lines(COMPOSE))
    assert cv.ollama_suggests() == ["new:4b"]


def test_the_models_are_listed_with_what_ollama_suggests(monkeypatch):
    monkeypatch.setattr(cv, "fetch", _web(suggestions=["old:4b", "new:4b"]))
    text = "\n".join(cv.model_lines(Models))
    assert "last checked on 1 January 2027" in text
    assert "- old:4b: can use tools" in text and "- plain:1b: **can't use tools: take it off" in text
    assert text.index("aren't on the list") < text.index("- new:4b: can use tools")


def test_a_missing_version_note_stops_the_check():
    with pytest.raises(ValueError):
        cv.pinned("ghcr.io/vectorize-io/hindsight", "image: ghcr.io/vectorize-io/hindsight@sha256:" + "0" * 64)
