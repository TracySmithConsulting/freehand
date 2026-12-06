"""Security pass 2: the small C10 fixes, and two Connections bugs.

- a camera picture can't be huge once unpacked, and its upload is capped;
- a page range like "1-999999999999" doesn't count to a trillion;
- a secret with accented letters is refused, not a server error;
- MCP asks first for destructive tools at Full Access, and saves the
  approval's arguments under the key re-running reads;
- the Test button awaits the connector's check;
- an expired sign-in state is removed, not left behind.
"""
import asyncio
import importlib
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import server
from core import camera_coach, doc_render, mcp_server
from server import app, get_or_create_api_key

router = importlib.import_module("core.oauth.router")


# ── Camera pictures ───────────────────────────────────────────────────

def _png(width, height):
    from PIL import Image
    out = io.BytesIO()
    Image.new("L", (width, height)).save(out, "PNG", optimize=True)
    return out.getvalue()


def test_a_small_file_that_unpacks_huge_is_refused_before_unpacking(monkeypatch):
    monkeypatch.setattr(camera_coach, "MAX_PIXELS", 100 * 100)
    small = _png(101, 100)  # a few hundred bytes, over the pixel limit
    assert len(small) < camera_coach.MAX_IMAGE_BYTES
    with pytest.raises(OSError):
        camera_coach._open(small)
    assert camera_coach._small_jpeg(small) is None
    try:
        import numpy  # noqa: F401  (the sharpness check needs it; not in every test setup)
    except ImportError:
        pass
    else:
        assert camera_coach.sharpness(small) == -1.0
    camera_coach._open(_png(100, 100))  # at the limit is fine


def test_the_real_limit_still_takes_a_big_phone_photo():
    assert camera_coach.MAX_PIXELS >= 8000 * 6000


def _chunks(total, size=1024 * 1024, start=b"", end=b""):
    """A body sent in pieces, with no Content-Length, which the server-wide
    size check (it reads Content-Length) doesn't see."""
    yield start
    sent = 0
    while sent < total:
        yield b"A" * min(size, total - sent)
        sent += size
    yield end


def test_an_oversized_camera_upload_is_refused_without_reading_it():
    client = TestClient(app, headers={"X-API-Key": get_or_create_api_key()})
    r = client.post("/api/camera/look", content=_chunks(camera_coach.MAX_IMAGE_BYTES + 1))
    assert r.status_code == 413
    r = client.post("/api/camera/ask", headers={"content-type": "application/json"},
                    content=_chunks(camera_coach.MAX_PHOTO_BYTES * 2, start=b'{"image": "', end=b'"}'))
    assert r.status_code == 413


def test_a_normal_camera_json_request_still_reads():
    client = TestClient(app, headers={"X-API-Key": get_or_create_api_key()})
    r = client.post("/api/camera/ask", json={"image": "not base64!", "question": "hi"})
    assert r.status_code == 400 and "couldn't be read" in r.json()["detail"]


# ── Page ranges ───────────────────────────────────────────────────────

def test_a_huge_page_range_is_quick_and_stays_inside_the_document():
    assert doc_render._which("1-999999999999", 3) == [1, 2, 3]
    assert doc_render._which("2-999999999999999999", 50) == list(range(2, 2 + doc_render.MAX_LOOK_PAGES))
    assert doc_render._which("0-2, 7", 10) == [1, 2, 7]
    assert doc_render._which("5-3", 10) == []


# ── Secrets with accented letters ─────────────────────────────────────

def test_an_accented_secret_is_a_refusal_not_a_server_error():
    from core import gateway
    gateway._save_settings({"bridge_secret": "a-long-test-bridge-secret"})
    client = TestClient(app, raise_server_exceptions=False)
    accented = "café".encode("latin-1")
    r = client.post("/api/gateway/whatsapp", json={"remote_jid": "x", "text": "hi"},
                    headers={"X-Bridge-Secret": accented})
    assert r.status_code == 401
    assert client.get("/api/integrations", headers={"X-API-Key": accented}).status_code == 401


def test_same_secret():
    assert server._same_secret("abc", "abc")
    assert not server._same_secret("abc", "abd")
    assert not server._same_secret("café", "abc")


# ── MCP ───────────────────────────────────────────────────────────────

def _mcp_setup(monkeypatch, tier, destructive):
    from core.tools import composio_registry, registry
    ran, asked = [], []

    async def fake_execute_tool(name, args):
        ran.append((name, args))
        return {"content": "done"}

    def fake_intercept(action, desc, payload, source=None, caller_id=None, force_confirm=False):
        asked.append((payload, force_confirm))
        return {"allowed": False, "approval_id": "a1"}

    monkeypatch.setattr(mcp_server, "execute_tool", fake_execute_tool)
    monkeypatch.setattr(mcp_server, "intercept_action", fake_intercept)
    monkeypatch.setattr(mcp_server, "get_current_tier", lambda: tier)
    monkeypatch.setitem(mcp_server.TOOL_REGISTRY, "oc_github_delete_repo", "write")
    monkeypatch.setattr(registry, "is_destructive_tool", lambda name: destructive and name == "oc_github_delete_repo")
    monkeypatch.setattr(composio_registry, "is_destructive_tool", lambda name: False)
    return ran, asked


def test_mcp_asks_first_for_a_destructive_tool_at_full_access(monkeypatch):
    from core.security import PermissionTier
    ran, asked = _mcp_setup(monkeypatch, PermissionTier.FULL_ACCESS, destructive=True)
    result = mcp_server._mcp_tool_call("oc_github_delete_repo", {"repo": "x"})
    assert result["isError"] is True and "approval" in result["content"][0]["text"]
    assert ran == []
    payload, force = asked[0]
    assert force is True and payload["args"] == {"repo": "x"} and "arguments" not in payload


def test_mcp_still_just_runs_an_ordinary_write_at_full_access(monkeypatch):
    from core.security import PermissionTier
    ran, asked = _mcp_setup(monkeypatch, PermissionTier.FULL_ACCESS, destructive=False)
    assert mcp_server._mcp_tool_call("oc_github_delete_repo", {"repo": "x"})["isError"] is False
    assert ran and asked == []


def test_mcp_approvals_save_args_where_rerunning_reads_them(monkeypatch):
    from core.security import PermissionTier
    _, asked = _mcp_setup(monkeypatch, PermissionTier.SEMI_AUTONOMOUS, destructive=False)
    mcp_server._mcp_tool_call("oc_github_delete_repo", {"repo": "x"})
    assert asked[0][0]["args"] == {"repo": "x"}


# ── Connections ───────────────────────────────────────────────────────

def test_the_test_button_awaits_the_connectors_check(monkeypatch):
    service = router.ALLOWED_SERVICES[0]

    class Connector:
        async def test(self, token_data):
            return token_data == {"ok": 1}

    monkeypatch.setattr(router, "get_connection", lambda s, l: {"token_data": {"ok": 1}})
    monkeypatch.setattr(router, "get_connector", lambda s: Connector())
    result = asyncio.run(router.test_connection(service, "default"))
    assert result["valid"] is True
    json.dumps(result)  # it can be sent back


def test_an_expired_sign_in_state_is_removed(monkeypatch):
    service = router.ALLOWED_SERVICES[0]
    old = (datetime.now(timezone.utc) - timedelta(seconds=router.PENDING_STATE_TTL_SECONDS + 60)).isoformat()
    settings = router._load_oauth_settings()
    settings.setdefault("oauth", {})["pending_states"] = {
        "abc": {"service": service, "label": "default", "created_at": old}}
    router._save_oauth_settings(settings)
    # The sweep would normally catch it first; this checks the second guard.
    monkeypatch.setattr(router, "_sweep_stale_pending_states", lambda s: False)
    with pytest.raises(HTTPException) as e:
        asyncio.run(router.handle_callback(service, code="c", state=json.dumps({"state": "abc"}),
                                           error="", error_description="", request=None))
    assert e.value.status_code == 400
    assert "abc" not in router._load_oauth_settings().get("oauth", {}).get("pending_states", {})
