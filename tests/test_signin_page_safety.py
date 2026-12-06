"""Security pass 2, C1: the sign-in return pages need no key, so text from
the address must never become HTML, and the pages run only FreeHand's own
two scripts and can't be framed by another site."""

import base64
import hashlib
import importlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.testclient import TestClient

router_module = importlib.import_module("core.oauth.router")

SCRIPT = "<script>PROOF()</script>"
ATTR = "\"><img src=x onerror=PROOF()>"


def _client():
    app = FastAPI()
    app.include_router(router_module.router)
    return TestClient(app)


def _scripts_allowed(response):
    csp = response.headers["content-security-policy"]
    return set(re.findall(r"'sha256-([^']+)'", csp))


def _assert_safe(response):
    body = response.text
    assert "PROOF()</script>" not in body
    assert "<img src=x" not in body
    assert response.headers["x-frame-options"] == "DENY"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    # Every script on the page is one the header allows.
    allowed = _scripts_allowed(response)
    for js in re.findall(r"<script>(.*?)</script>", body, re.S):
        digest = base64.b64encode(hashlib.sha256(js.encode()).digest()).decode()
        assert digest in allowed, js
    assert "onclick=" not in body


def test_failed_sign_in_page_escapes_the_error():
    for field in ("error", "error_description"):
        params = {"error": "x", field: SCRIPT + ATTR}
        r = _client().get("/api/integrations/anything/callback", params=params)
        assert r.status_code == 400
        _assert_safe(r)
        assert "&lt;script&gt;PROOF()&lt;/script&gt;" in r.text


def test_no_shared_app_page_escapes_the_service():
    r = router_module._no_shared_app_503_html(ATTR)
    body = r.body.decode()
    assert "<img src=x" not in body
    assert r.headers["x-frame-options"] == "DENY"


def test_simple_page_close_button_works_without_inline_code():
    r = router_module._simple_page("Title " + SCRIPT, "Message " + ATTR, 400)
    body = r.body.decode()
    assert "PROOF()</script>" not in body and "<img src=x" not in body
    assert "id='close'" in body and router_module._CLOSE_BUTTON in body
    assert "onclick=" not in body


def test_composio_not_completed_page_is_safe():
    r = _client().get("/api/integrations/facebook/composio/callback",
                      params={"status": "failed", "label": SCRIPT})
    _assert_safe(r)


def test_openrouter_sign_in_page_is_safe():
    import server
    r = server._signin_page("Done " + SCRIPT, "Message " + ATTR, True)
    body = r.body.decode()
    assert "PROOF()</script>" not in body and "<img src=x" not in body
    assert r.headers["x-frame-options"] == "DENY"
    assert "onclick=" not in body
    assert router_module._CLOSE_SOON in body and router_module._CLOSE_BUTTON in body
