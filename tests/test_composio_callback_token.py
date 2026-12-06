"""Security pass 2, C9: Composio's return page needs no key, so it records
an account only for a connection FreeHand started, with that connection's
one-time code, once."""

import asyncio
import importlib
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.testclient import TestClient

composio = importlib.import_module("core.oauth.composio")
router_module = importlib.import_module("core.oauth.router")

URL = "/api/integrations/facebook/composio/callback"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(composio, "PENDING_PATH", tmp_path / "composio_pending.json")
    monkeypatch.setattr(composio, "ACCOUNTS_PATH", tmp_path / "composio_accounts.json")
    monkeypatch.setattr(composio, "IDENTITY_PATH", tmp_path / "composio_identity.json")
    from core.tools import composio_registry

    async def no_discovery(*a, **k):
        return []
    monkeypatch.setattr(composio_registry, "discover_tools_async", no_discovery)
    return tmp_path


def _client():
    app = FastAPI()
    app.include_router(router_module.router)
    return TestClient(app)


def _done(label="work", t="", account="ca_123"):
    params = {"status": "success", "connected_account_id": account, "label": label}
    if t:
        params["t"] = t
    return _client().get(URL, params=params)


def test_no_code_records_nothing(vault):
    r = _done()
    assert r.status_code == 400
    assert composio.get_account("facebook", "work") is None


def test_wrong_code_records_nothing(vault):
    composio.start_pending("facebook", "work")
    r = _done(t="not-the-code")
    assert r.status_code == 400
    assert composio.get_account("facebook", "work") is None


def test_right_code_records_once(vault):
    token = composio.start_pending("facebook", "work")
    r = _done(t=token)
    assert r.status_code == 200
    assert composio.get_account("facebook", "work")["status"] == "active"
    assert _done(t=token, account="ca_other").status_code == 400
    assert composio.get_account("facebook", "work")["connected_account_id"] == "ca_123"


def test_code_is_for_one_label(vault):
    token = composio.start_pending("facebook", "work")
    assert _done(label="home", t=token).status_code == 400
    assert composio.get_account("facebook", "home") is None


def test_account_must_be_the_one_started(vault):
    token = composio.start_pending("facebook", "work")
    composio._note_pending_id("facebook", "work", "ca_started")
    assert _done(t=token, account="ca_someone_else").status_code == 400


def test_old_code_expires(vault):
    token = composio.start_pending("facebook", "work")
    data = json.loads(composio.PENDING_PATH.read_text())
    for entry in data.values():
        entry["at"] = time.time() - composio.PENDING_LIFETIME - 5
    composio.PENDING_PATH.write_text(json.dumps(data))
    assert _done(t=token).status_code == 400


def test_only_a_hash_is_kept(vault):
    token = composio.start_pending("facebook", "work")
    assert token not in composio.PENDING_PATH.read_text()


def test_callback_address_carries_the_code():
    class _Req:
        class url:
            scheme, netloc = "http", "localhost:8000"
    uri = router_module._get_composio_callback_uri("facebook", "work", _Req, "abc")
    assert "t=abc" in uri and "label=work" in uri


def test_account_id_cannot_change_the_api_path(monkeypatch):
    seen = []

    async def fake(method, path, payload=None):
        seen.append(path)
        return {}
    monkeypatch.setattr(composio, "_request_json", fake)
    asyncio.run(composio.get_connected_account("../../x?y"))
    asyncio.run(composio.delete_connected_account("a/b"))
    assert seen == ["/api/v3.1/connected_accounts/..%2F..%2Fx%3Fy",
                    "/api/v3.1/connected_accounts/a%2Fb"]


def test_tests_never_use_the_real_composio_setup():
    """conftest keeps every test away from the developer's Composio key and
    vault (one test used to make a real Facebook connection each run)."""
    import os
    real_vault = (Path(__file__).resolve().parent.parent / "vault").resolve()
    for path in (composio.ACCOUNTS_PATH, composio.IDENTITY_PATH, composio.PENDING_PATH):
        assert real_vault not in path.resolve().parents
    from core.tools import composio_registry
    assert real_vault not in composio_registry.STORAGE_PATH.resolve().parents
    assert not os.environ.get("COMPOSIO_API_KEY")
    assert not composio.is_configured("facebook")
