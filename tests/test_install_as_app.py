"""FreeHand as an app on a phone or computer (docs/other-devices.md): the
manifest and icons a browser needs to put it on the home screen, and the
small worker that shows FreeHand's own "can't be reached" page.

Read from the shipped files and through the real web server, so a later
change can't quietly leave a phone with a broken icon or a blank page.
"""
import json
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import cli
from server import app

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "freehand" / "static"
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
WORKER = (STATIC / "sw.js").read_text(encoding="utf-8")
OFFLINE = (STATIC / "offline.html").read_text(encoding="utf-8")
MANIFEST = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))


def png_size(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG picture"
    return struct.unpack(">II", data[16:24])


@pytest.fixture
def anyone():
    """A browser that hasn't signed in: no key, no session."""
    return TestClient(app)


# ── What a browser fetches before anyone has signed in ───────────────

def test_the_manifest_is_served_to_anyone_as_a_manifest(anyone):
    r = anyone.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    assert r.json() == MANIFEST


def test_the_manifest_says_what_a_home_screen_needs():
    assert MANIFEST["name"] == "FreeHand" and MANIFEST["short_name"] == "FreeHand"
    assert MANIFEST["display"] == "standalone"
    assert MANIFEST["start_url"] == "/" and MANIFEST["scope"] == "/" and MANIFEST["id"] == "/"
    sizes = {(icon["sizes"], icon["purpose"]) for icon in MANIFEST["icons"]}
    # What Chrome asks for before it offers to install, and what Android crops to its own shape.
    assert {("192x192", "any"), ("512x512", "any"), ("192x192", "maskable"), ("512x512", "maskable")} <= sizes


def test_every_icon_the_manifest_names_is_shipped_at_the_size_it_says(anyone):
    for icon in MANIFEST["icons"]:
        r = anyone.get(icon["src"])
        assert r.status_code == 200, icon["src"]
        assert r.headers["content-type"].startswith(icon["type"])
        if icon["type"] == "image/png":
            width, height = png_size(r.content)
            assert f"{width}x{height}" == icon["sizes"], icon["src"]


def test_the_manifests_shortcuts_open_real_pages():
    for shortcut in MANIFEST["shortcuts"]:
        target = shortcut["url"].split("#", 1)[1]
        assert re.search(rf'<section id="{target}"[^>]*data-page', PAGE), shortcut


def test_the_page_points_browsers_at_the_manifest_and_icons(anyone):
    assert '<link rel="manifest" href="/manifest.webmanifest"' in PAGE
    assert re.search(r'<meta name="theme-color" content="#FBF4E6" media="\(prefers-color-scheme: light\)">', PAGE)
    assert re.search(r'<meta name="theme-color" content="#[0-9A-F]{6}" media="\(prefers-color-scheme: dark\)">', PAGE)
    apple = re.search(r'<link rel="apple-touch-icon" href="([^"]+)">', PAGE).group(1)
    assert png_size(anyone.get(apple).content) == (180, 180)  # what an iPhone's home screen uses
    for href in re.findall(r'<link rel="icon"[^>]*href="([^"]+)"', PAGE):
        assert anyone.get(href).status_code == 200, href


def test_the_pages_styles_open_and_close_once_each():
    """A second closing tag slipped in while this was written; browsers
    forgive it, but it has no business there."""
    head = PAGE[:PAGE.index("</head>")]
    assert head.count("<style>") == 1 and head.count("</style>") == 1


def test_the_page_leaves_room_for_a_phones_notch_and_can_still_be_zoomed():
    viewport = re.search(r'<meta name="viewport" content="([^"]+)">', PAGE).group(1)
    assert "viewport-fit=cover" in viewport and "env(safe-area-inset-" in PAGE
    assert "user-scalable" not in viewport and "maximum-scale" not in viewport  # people who need bigger text


def test_the_wheel_ships_the_icons_and_the_other_new_files():
    import tomllib
    patterns = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]["freehand"]
    assert "static/*" in patterns and "static/*/*" in patterns
    for name in ("manifest.webmanifest", "sw.js", "offline.html", "icons/icon-192.png", "icons/icon-512.png",
                 "icons/apple-touch-icon.png", "icons/icon.svg"):
        assert (STATIC / name).is_file(), name


# ── The small worker, and the "can't be reached" page ────────────────

def test_the_worker_is_served_to_anyone_from_the_top(anyone):
    """Browsers only let a worker look after pages at or below its own
    address, so it can't live under /static/."""
    r = anyone.get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache"  # a newer FreeHand's worker is picked up at once
    # Bytes, not text: a Windows checkout may have Windows line endings.
    assert r.content == (STATIC / "sw.js").read_bytes()


def test_the_worker_only_steps_in_when_a_page_cant_be_opened():
    """Nothing FreeHand sends or receives goes through it or is kept by it."""
    assert "if (event.request.mode !== 'navigate') return;" in WORKER
    kept = re.search(r"var KEEP = \[(.*?)\];", WORKER).group(1)
    assert "OFFLINE" in kept and "/api/" not in kept and "'/'" not in kept
    assert WORKER.count("cache.addAll(") == 1 and "cache.put(" not in WORKER
    assert "caches.match(OFFLINE)" in WORKER


def test_everything_the_worker_keeps_can_be_fetched_without_signing_in(anyone):
    offline = re.search(r"var OFFLINE = '([^']+)'", WORKER).group(1)
    others = re.findall(r"'(/[^']+)'", re.search(r"var KEEP = \[(.*?)\];", WORKER).group(1))
    for path in [offline, *others]:
        assert anyone.get(path).status_code == 200, path


def test_the_worker_steps_aside_where_a_password_sits_at_the_front_door():
    """A hosted FreeHand: the browser's own password box can't be shown
    through a worker, so one would lock its owner out."""
    assert "response.status === 401 && response.headers.has('WWW-Authenticate')" in WORKER
    assert "self.registration.unregister()" in WORKER
    # And the page doesn't switch it on there in the first place.
    start = PAGE.index("fetch('/health', { credentials: 'omit'")
    assert "if (r.ok) return navigator.serviceWorker.register('/sw.js');" in PAGE[start:start + 300]
    assert PAGE.count("serviceWorker.register(") == 1


def test_health_answers_anyone_which_is_how_the_page_tells(anyone):
    assert anyone.get("/health").status_code == 200


def test_the_cant_be_reached_page_stands_alone_and_speaks_plainly():
    assert '<html lang="en">' in OFFLINE and "<title>FreeHand can't be reached</title>" in OFFLINE
    assert re.search(r'<h1 id="heading" tabindex="-1">FreeHand can\'t be reached right now</h1>', OFFLINE)
    assert re.search(r'<p id="status" role="status" aria-live="polite">', OFFLINE)
    assert '<button type="button" id="again">Try again now</button>' in OFFLINE
    # Shown when nothing can be fetched, so it must need nothing else.
    assert not re.search(r'(?:src|href)\s*=', OFFLINE) and "@import" not in OFFLINE and "url(" not in OFFLINE
    words = re.sub(r"<(script|style)>.*?</\1>", "", OFFLINE, flags=re.S).lower()  # what people read
    assert "things to check" in words
    for jargon in ("offline", "server", "network error", "service worker", "cache"):
        assert jargon not in words, jargon


def test_the_worker_and_the_cant_be_reached_page_scripts_parse(tmp_path):
    node = shutil.which("node")
    assert node, "This test needs Node.js (https://nodejs.org) to check the scripts."
    scripts = [WORKER] + re.findall(r"<script>(.*?)</script>", OFFLINE, flags=re.S)
    assert len(scripts) == 2
    for i, script in enumerate(scripts):
        path = tmp_path / f"script{i}.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr[:800]


# ── The page for it ──────────────────────────────────────────────────

def test_phones_and_other_devices_is_an_owners_page_in_the_menu():
    section = re.search(r'<section id="other-devices"([^>]*)>\s*<h2 id="od-heading">Phones and other devices</h2>', PAGE)
    assert section and "data-page" in section.group(1) and "data-owner-only" in section.group(1)
    assert 'aria-labelledby="od-heading"' in section.group(1)
    assert '<li data-advanced data-owner-only><a href="#other-devices">Phones and other devices</a></li>' in PAGE


def test_the_sign_in_link_is_there_as_text_for_people_who_cant_scan():
    """A QR code is no use to someone who can't see it or aim a camera."""
    assert '<label for="od-link-text">The link</label>' in PAGE
    assert '<button type="button" id="od-link-copy">Copy the link</button>' in PAGE
    assert '<h4 id="od-link-heading" tabindex="-1">' in PAGE
    assert 'id="od-send"' in PAGE


def test_the_install_notice_can_be_put_away_and_is_never_forced():
    notice = PAGE[PAGE.index('<div id="install-notice"'):][:900]
    assert "hidden" in notice.split(">", 1)[0]
    assert 'id="install-yes"' in notice and 'id="install-later"' in notice
    assert "localStorage.setItem('freehand_install_later', '1')" in PAGE
    assert "matches('(pointer: coarse)')" in PAGE  # a notice on phones and tablets only


def test_speaking_on_an_address_that_isnt_https_says_why():
    """It used to say "try another browser", which never helps here."""
    assert "function notSecureHelp(" in PAGE
    assert PAGE.count("notSecureHelp(") >= 3


# ── Letting other devices in is the owner's choice ───────────────────

def test_freehand_start_listens_to_this_computer_only_unless_told():
    import inspect
    assert inspect.signature(cli.start).parameters["host"].default.default == "127.0.0.1"


def test_started_for_the_network_it_says_where_other_devices_find_it(monkeypatch, capsys):
    from core import other_devices
    monkeypatch.setattr(other_devices, "network_addresses", lambda: ["192.168.1.20"])
    cli._say_how_other_devices_reach_it("0.0.0.0", 8000)
    said = capsys.readouterr().out
    assert "http://192.168.1.20:8000" in said and "Phones and other devices" in said
    cli._say_how_other_devices_reach_it("127.0.0.1", 8000)
    assert capsys.readouterr().out == ""


def test_the_server_is_told_where_it_listens(monkeypatch):
    import uvicorn
    ran = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: ran.append(k))
    monkeypatch.setenv("FREEHAND_LISTEN", "")
    monkeypatch.setenv("FREEHAND_PORT", "")
    cli._run_server("0.0.0.0", 8123)
    import os
    assert os.environ["FREEHAND_LISTEN"] == "0.0.0.0" and os.environ["FREEHAND_PORT"] == "8123"
    assert ran == [{"host": "0.0.0.0", "port": 8123, "log_level": "info"}]
