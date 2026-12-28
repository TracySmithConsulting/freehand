"""Linking WhatsApp says it isn't an official connection (Dec 2026).

The bridge joins WhatsApp as a linked device, which WhatsApp doesn't support
for programs like FreeHand: it could disconnect FreeHand or block the number.

- No linking code is asked for until the owner has said they understand.
- Who said so, and when, is kept. The first yes stays.
- No settings form can say it for them.
- A number that's already linked carries on as before.
- The page says it in plain words, with a tick box a screen reader reads
  together with the warning.
"""
import asyncio
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import server
from cli import app as cli_app
from core import gateway

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
PHONE = "27821234567"


@pytest.fixture
def bridge(monkeypatch):
    """The bridge, faked: it notes what it was asked and gives a code."""
    asked = []

    async def fake_send(path, data=None):
        asked.append((path, data))
        return {"code": "ABCD-1234", "phone": (data or {}).get("phone", "")}

    monkeypatch.setattr(gateway, "_send_to_bridge", fake_send)
    monkeypatch.setattr(gateway, "_bridge_health", lambda: {"running": True, "connected": False, "paused": False})
    return asked


def _key():
    return {"X-API-Key": server.get_or_create_api_key()}


# ── No code before "I understand" ────────────────────────────────────

def test_no_code_is_asked_for_until_the_owner_says_they_understand(bridge):
    out = asyncio.run(gateway.handle_whatsapp_pair(PHONE))
    assert out["error"] == "risk_not_accepted"
    assert "isn't an official WhatsApp connection" in out["message"]
    assert "block the number" in out["message"] and "No code was asked for" in out["message"]
    assert bridge == []
    assert gateway.whatsapp_risk_accepted() == {}


@pytest.mark.parametrize("almost", ["yes", "true", 1, None, False])
def test_only_a_plain_yes_counts(bridge, almost):
    assert asyncio.run(gateway.handle_whatsapp_pair(PHONE, understood=almost))["error"] == "risk_not_accepted"
    assert bridge == []


def test_saying_yes_gives_a_code_and_is_kept_with_who_and_when(bridge):
    out = asyncio.run(gateway.handle_whatsapp_pair(PHONE, understood=True))
    assert out["code"] == "ABCD-1234"
    assert bridge == [("/pair", {"phone": PHONE})]
    kept = gateway.whatsapp_risk_accepted()
    assert kept["by"] == "owner"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", kept["at"])


def test_once_said_it_isnt_asked_again_and_the_first_date_stays(bridge):
    settings = gateway._load_settings()
    settings[gateway.WHATSAPP_RISK_KEY] = {"at": "2026-12-01T08:00:00Z", "by": "owner"}
    gateway._save_settings(settings)
    assert asyncio.run(gateway.handle_whatsapp_pair(PHONE))["code"]            # a new code later, no tick needed
    assert asyncio.run(gateway.handle_whatsapp_pair(PHONE, understood=True))["code"]
    assert gateway.whatsapp_risk_accepted()["at"] == "2026-12-01T08:00:00Z"


# ── Through FreeHand's page ──────────────────────────────────────────

def test_the_page_is_refused_in_plain_words_without_the_tick(bridge):
    client = TestClient(server.app)
    r = client.post("/api/gateway/whatsapp/pair", json={"phone": PHONE}, headers=_key())
    assert r.status_code == 400
    assert "isn't an official WhatsApp connection" in r.json()["detail"]
    r = client.post("/api/gateway/whatsapp/pair", json={"phone": PHONE, "understood": "true"}, headers=_key())
    assert r.status_code == 400
    assert bridge == [] and gateway.whatsapp_risk_accepted() == {}


def test_with_the_tick_the_page_gets_its_code_and_the_status_says_so(bridge):
    client = TestClient(server.app)
    before = client.get("/api/gateway/status", headers=_key()).json()["whatsapp"]
    assert before["risk_accepted"] is False and before["risk_accepted_at"] == ""
    r = client.post("/api/gateway/whatsapp/pair", json={"phone": PHONE, "understood": True}, headers=_key())
    assert r.status_code == 200 and r.json()["code"] == "ABCD-1234"
    after = client.get("/api/gateway/status", headers=_key()).json()["whatsapp"]
    assert after["risk_accepted"] is True and after["risk_accepted_at"] == gateway.whatsapp_risk_accepted()["at"]


def test_no_settings_form_can_say_it_for_them(bridge):
    said = {gateway.WHATSAPP_RISK_KEY: {"at": "2026-12-01T08:00:00Z", "by": "owner"}}
    with pytest.raises(ValueError, match=gateway.WHATSAPP_RISK_KEY):
        gateway.update_gateway_settings(dict(said))
    client = TestClient(server.app)
    assert client.post("/api/gateway/settings", json=said, headers=_key()).status_code == 400
    r = client.post("/api/settings", json=said, headers=_key())
    assert r.json()["rejected"] == [gateway.WHATSAPP_RISK_KEY]
    assert gateway.whatsapp_risk_accepted() == {}


# ── Already linked ───────────────────────────────────────────────────

def test_a_number_thats_already_linked_carries_on_as_before(monkeypatch):
    """Nobody ticked anything on an older FreeHand. Its WhatsApp still answers."""
    ran, sent = [], []

    async def fake_route(text, source="", caller_id=""):
        ran.append((source, caller_id, text))
        return "Hello back"

    async def fake_send(jid, text):
        sent.append((jid, text))
        return True

    monkeypatch.setattr(gateway, "_route_to_agent", fake_route)
    monkeypatch.setattr(gateway, "_whatsapp_send_message", fake_send)
    gateway._seen_deliveries.clear()
    gateway._background_tasks.clear()
    gateway._save_settings({"bridge_secret": "a-long-test-bridge-secret", "whatsapp_allow_from": ["+27 82 123 4567"]})

    from core import conversation
    conversation.add_turn(f"whatsapp:{PHONE}@s.whatsapp.net", "hello", "Hello!")  # it has been answered before

    async def scenario():
        out = await gateway.handle_whatsapp_message(f"{PHONE}@s.whatsapp.net", "hi", "MSG-NOTICE-1")
        while gateway._background_tasks:
            await asyncio.gather(*list(gateway._background_tasks), return_exceptions=True)
        return out

    assert asyncio.run(scenario()) == {"ok": True, "queued": True}
    assert ran == [("whatsapp", f"{PHONE}@s.whatsapp.net", "hi")] and len(sent) == 1
    assert gateway.whatsapp_risk_accepted() == {}


# ── The command line ─────────────────────────────────────────────────

def test_the_command_asks_first_and_no_means_nothing_is_linked(bridge):
    result = CliRunner().invoke(cli_app, ["gateway", "pair", PHONE], input="n\n")
    assert result.exit_code == 1
    assert "isn't an official WhatsApp connection" in result.output and "Nothing was linked." in result.output
    assert bridge == [] and gateway.whatsapp_risk_accepted() == {}


def test_the_command_gives_the_code_after_a_yes(bridge):
    result = CliRunner().invoke(cli_app, ["gateway", "pair", PHONE], input="y\n")
    assert result.exit_code == 0
    assert "ABCD-1234" in result.output
    assert gateway.whatsapp_risk_accepted()["by"] == "owner"


# ── What the page says ───────────────────────────────────────────────

def _whatsapp_settings() -> str:
    return re.search(r"<legend>WhatsApp</legend>(.*?)</fieldset>", PAGE, flags=re.S).group(1)


def test_the_page_says_it_before_the_linking_button_in_plain_words():
    box = _whatsapp_settings()
    warning = re.search(r'<p class="hint" id="wa-risk">(.*?)</p>', box, flags=re.S).group(1)
    words = " ".join(warning.split())
    assert "this isn't an official WhatsApp connection" in words
    assert "could disconnect FreeHand or block the number" in words
    assert "you lose your own WhatsApp" in words
    for jargon in ("Baileys", "API", "Terms of Service", "ban"):
        assert jargon not in words, jargon
    assert box.index('id="wa-risk"') < box.index('id="wa-understood"') < box.index('id="wa-pair-btn"')


def test_the_tick_box_has_a_label_and_is_read_with_the_warning():
    box = _whatsapp_settings()
    assert re.search(
        r'<label>\s*<input type="checkbox" id="wa-understood" aria-describedby="wa-risk wa-understood-when">\s*'
        r"I understand, and I want to link WhatsApp anyway\s*</label>", box)
    assert '<p class="hint" id="wa-understood-when"></p>' in box
    assert not re.search(r'id="wa-understood"[^>]*\bchecked\b', box)   # never ticked for them


def test_the_button_stays_usable_and_says_what_to_do():
    """A greyed-out button can't say why. Pressed without the tick, the page
    says so, moves to the tick box and asks FreeHand for nothing."""
    assert not re.search(r'id="wa-pair-btn"[^>]*\bdisabled\b', PAGE)
    handler = PAGE[PAGE.index("document.getElementById('wa-pair-btn').addEventListener"):]
    handler = handler[:handler.index("// ---- Tier Form ----")]
    stop = handler.index("if (understood && !understood.checked)")
    assert stop < handler.index("apiFetch('/api/gateway/whatsapp/pair'")
    refusal = handler[stop:handler.index("apiFetch('/api/gateway/whatsapp/pair'")]
    assert "No code was asked for." in refusal and "understood.focus();" in refusal and "return;" in refusal
    assert "JSON.stringify({ phone: phone, understood: true })" in handler
    assert "hint.textContent = data.detail;" in handler                # FreeHand's own refusal is shown as it is


def test_a_tick_from_before_is_shown_with_its_date_and_never_unticked():
    loader = PAGE[PAGE.index("function loadGatewayStatus()"):PAGE.index("document.getElementById('gateway-save-btn')")]
    assert "if (understood && wa.risk_accepted) {" in loader
    assert "understood.checked = true;" in loader and "understood.checked = false" not in loader
    assert "'You ticked this on ' + niceDate(wa.risk_accepted_at) + '.'" in loader
