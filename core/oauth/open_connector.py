"""OpenConnector fallback broker client (Round 7).

Methods the FreeHand broker calls: ``is_available()``,
``service_is_known(service_id)``, ``call_mcp_action(action, arguments)``.
Results are cached in-process with a 30-second TTL.

Never raises into the broker: returns False or None on any transport
error, which broker treats as ``tier-5 silent-no-op``.

Configuration (all optional; default behaviour matches the OpenConnector
dev defaults):

- ``OOMOL_CONNECT_BASE_URL`` — defaults to ``http://127.0.0.1:3001``.
- ``OOMOL_CONNECT_RUNTIME_TOKEN`` — defaults to empty; if unset, tier-5
  advertises as down (cannot call the runtime without a token).
- ``OOMOL_CONNECT_HEALTH_TIMEOUT_SECONDS`` — defaults to 1.5.
- ``OOMOL_CONNECT_CACHE_TTL_SECONDS`` — defaults to 30.

Auth scope (verified empirically against open-connector@main, 28 Sep 2026):
``/v1/*`` and ``/mcp`` need the **runtime** token, NOT the admin token.
FreeHand persists the runtime token in ``vault/open_connector_runtime_token``
(envelope-encrypted alongside ``vault/api_key``); this module reads it via
``_load_runtime_token()`` at import time.

Accept header for MCP: must include ``application/json, text/event-stream`` —
otherwise the runtime returns 406 Not Acceptable (MCP-canonical negotiation).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("freehand.open_connector")

_BASE_URL = os.environ.get("OOMOL_CONNECT_BASE_URL", "http://127.0.0.1:3001").rstrip("/")
_HEALTH_TIMEOUT = float(os.environ.get("OOMOL_CONNECT_HEALTH_TIMEOUT_SECONDS", "1.5"))
_CACHE_TTL = float(os.environ.get("OOMOL_CONNECT_CACHE_TTL_SECONDS", "30"))

_MCP_ACCEPT = "application/json, text/event-stream"

# In-process cache. Keyed by string. Value: (timestamp, payload).
_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, Any]] = {}
# Public alias so tests can clear it between cases without reaching
# for the underscore name (which lint flags).
_CACHE = _cache

_runtime_token: Optional[str] = None


def _load_runtime_token() -> Optional[str]:
    """Read the bootstrap runtime token if one has been persisted.

    Round 7 stub: env-var only. Round 7 Task 5 will replace this with a
    Fernet-encrypted read from ``vault/open_connector_runtime_token``.
    Returning ``None`` here short-circuits tier-5 to ``none`` until the
    token persistence lands.
    """
    global _runtime_token
    if _runtime_token is None:
        env = os.environ.get("OOMOL_CONNECT_RUNTIME_TOKEN", "")
        _runtime_token = env if env else None
    return _runtime_token


def _cached(key: str, loader) -> Any:
    """Return loader()'s result, cached for ``_CACHE_TTL`` seconds."""
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry and now - entry[0] < _CACHE_TTL:
            return entry[1]
    # Drop the lock while loading so concurrent callers don't serialise.
    try:
        value = loader()
    except Exception as e:  # last-line defence — caller treats False/None.
        log.debug("open-connector loader %s failed: %s", key, e)
        value = None
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def _reset_cache_for_tests() -> None:
    """Clear the cache so tests don't leak state between calls.

    Round 13: also reset the module-level _runtime_token so
    tests that delete the env var see a None token (not a stale
    value from a prior test)."""
    global _runtime_token
    with _cache_lock:
        _cache.clear()
    _runtime_token = None


def is_available() -> bool:
    """Return True iff the OpenConnector runtime responds on /v1/health.

    Cached for 30s. Returns False on any transport error or 401 (token
    issue is a deployment bug, but tier-5 should never raise into the
    broker — silent no-op is the right default).
    """
    token = _load_runtime_token()
    if not token:
        return False

    def _check() -> bool:
        req = urllib.request.Request(
            f"{_BASE_URL}/v1/health",
            headers={"Authorization": f"Bearer {token}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=_HEALTH_TIMEOUT) as resp:
                if resp.status != 200:
                    return False
                body = resp.read().decode("utf-8", "replace")
                data = json.loads(body)
                return bool(data.get("data", {}).get("ok"))
        except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError) as e:
            log.debug("open-connector health check failed: %s", e)
            return False

    return bool(_cached("availability", _check))


def _list_services_raw() -> Optional[list]:
    """GET /v1/providers — full provider catalog. Used by service_is_known."""
    token = _load_runtime_token()
    if not token:
        return None

    def _loader() -> Optional[list]:
        req = urllib.request.Request(
            f"{_BASE_URL}/v1/providers",
            headers={"Authorization": f"Bearer {token}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                if resp.status != 200:
                    return None
                body = resp.read().decode("utf-8", "replace")
                data = json.loads(body)
                svc_list = data.get("data")
                return svc_list if isinstance(svc_list, list) else None
        except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError) as e:
            log.debug("open-connector list_services failed: %s", e)
            return None

    return _cached("providers", _loader)


def service_is_known(service: str) -> bool:
    """Return True iff ``service`` is in OpenConnector's provider catalog.

    Service ids are lowercase (e.g. ``slack``, ``notion``, ``github``).
    The HTTP call fetches the full provider catalog and caches it for
    30s, so the broker can resolve thousands of services cheaply.
    """
    if not service:
        return False
    services = _list_services_raw()
    if not services:
        return False
    needle = service.strip().lower()
    for s in services:
        if not isinstance(s, dict):
            continue
        # /v1/providers returns each entry with a ``service`` key
        # (NOT ``id`` — that was my first cut, verified wrong 28 Sep 2026
        # against a live OC runtime). Some responses also surface an
        # ``id`` key; both shapes are honoured here.
        for field in ("service", "id"):
            value = s.get(field)
            if isinstance(value, str) and value.strip().lower() == needle:
                return True
    return False


def list_provider_services() -> list:
    """Round 15.6: the OC provider catalogue as a deduped, lowercase list
    of service ids.

    The Connections panel uses this to offer OC-only services (github,
    hackernews, ...) as connect targets — anything the static
    allowlist doesn't already cover. Returns [] when the OC runtime is
    unreachable or no OOMOL_CONNECT_RUNTIME_TOKEN is set (never raises;
    an OC outage must not break the panel).

    Both catalog entry shapes are honoured (``service`` first, ``id``
    fallback — see service_is_known).
    """
    services = _list_services_raw()
    if not services:
        return []
    out: list = []
    seen = set()
    for s in services:
        if not isinstance(s, dict):
            continue
        raw = s.get("service") or s.get("id")
        if not isinstance(raw, str):
            continue
        needle = raw.strip().lower()
        if needle and needle not in seen:
            seen.add(needle)
            out.append(needle)
    return out


def call_mcp_action(action: str, arguments: dict) -> Optional[dict]:
    """Helper for future Task 5 — FreeHand executing an MCP tool over the wire.

    Not used by the broker tier-5 (which only asks "does OC know this
    service?"). Kept here as the canonical example of how FreeHand talks
    to OpenConnector. Returns the parsed JSON envelope on success, None
    on any error.
    """
    token = _load_runtime_token()
    if not token:
        return None
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": action, "arguments": arguments},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{_BASE_URL}/mcp",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": _MCP_ACCEPT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            raw = resp.read().decode("utf-8", "replace")
            if resp.status != 200:
                return None
            # Server returns text/event-stream: "event: message\ndata: {...}"
            for line in raw.splitlines():
                if line.startswith("data:"):
                    return json.loads(line[len("data:"):].strip())
            return None
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError) as e:
        log.debug("open-connector mcp call %s failed: %s", action, e)
        return None


def get_provider_actions(service_id: str, label: str = "default") -> list:
    """Fetch a service's authorizationOptions from OpenConnector.

    Used by ``core.tools.registry.discover_tools`` to register tools
    without each service needing a FreeHand-side provider class
    (Round 10 PR 2 closes the Round 9 "no new provider since Slack"
    gap — every OC-supported service auto-registers on the next
    `freehand tools refresh`).

    Authentication: uses the RUNTIME token (per-user tier-1b).
    Per the OC docstring (line 20 of this file), ``/v1/*`` endpoints
    need the runtime token, not the admin token. The admin token
    is for OC's local config endpoints (``/api/oauth/configs``)
    that aren't part of the runtime API.

    Returns:
        List of authorizationOptions dicts (each with id, label,
        description, risk, defaultSelected, required, requires).
        Empty list on:
        - HTTP 404 (service not in OC's catalog)
        - Connection error (OC down)
        - Parse error (unexpected response shape)
    """
    runtime_token = _load_runtime_token()
    if not runtime_token:
        log.debug("get_provider_actions: no runtime token, returning []")
        return []
    url = f"{_BASE_URL}/v1/providers/{urllib.parse.quote(service_id, safe='')}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {runtime_token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            if resp.status != 200:
                log.debug("get_provider_actions %s: status %d", service_id, resp.status)
                return []
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, urllib.error.HTTPError, ConnectionError, OSError) as e:
        log.debug("get_provider_actions %s: %s", service_id, e)
        return []
    try:
        body = json.loads(raw)
    except json.JSONDecodeError as e:
        log.warning("get_provider_actions %s: bad JSON: %s", service_id, e)
        return []
    return body.get("auth", {}).get("authorizationOptions", []) or []


def _load_admin_token() -> Optional[str]:
    """Load the admin token for catalog-level OC calls.

    Order: env (OOMOL_CONNECT_ADMIN_TOKEN) → vault/broker_config.json
    → None. Same shape as _load_runtime_token but for the admin role.
    """
    env = os.environ.get("OOMOL_CONNECT_ADMIN_TOKEN")
    if env:
        return env
    broker_config = Path(__file__).parent.parent.parent / "vault" / "broker_config.json"
    if broker_config.exists():
        try:
            data = json.loads(broker_config.read_text(encoding="utf-8"))
            shared_apps = data.get("shared_apps", {}) or {}
            return (
                shared_apps.get("_admin_token")
                or data.get("admin_token")
                or data.get("open_connector_admin_token")
            )
        except (json.JSONDecodeError, OSError):
            return None
    return None


CONNECTION_NAME_RE = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"


def start_oauth_connection(service: str, connection_name: str) -> tuple[Optional[str], Optional[str]]:
    """Start an OAuth sign-in in OpenConnector on the user's behalf.

    Returns ``(authorization_url, None)`` to send the browser straight to
    the provider (Google, Microsoft, Zoom, ...), or ``(None, error_code)``.

    Without this, Connect opened OC's web console, which asks for OC's
    admin token first - a step non-technical users can't get past. OC's
    console endpoint ``POST /api/oauth/connection-requests`` takes the
    connection name and returns the provider's authorize URL; the provider
    then returns to OC's public ``/oauth/callback``, which shows a
    "Connection complete" page that closes itself. Needs the admin token
    (``OOMOL_CONNECT_ADMIN_TOKEN``) and an OAuth app configured in OC for
    the service. Error codes come from OC (for example
    ``oauth_client_config_required`` or ``unsupported_auth_type``), or are
    ``no_admin_token`` / ``unreachable``.
    """
    import re

    token = _load_admin_token()
    if not token:
        return None, "no_admin_token"
    if not re.match(CONNECTION_NAME_RE, connection_name or ""):
        return None, "invalid_connection_name"
    body = json.dumps({"service": service, "connectionName": connection_name}).encode("utf-8")
    req = urllib.request.Request(
        f"{_BASE_URL}/api/oauth/connection-requests",
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            code = json.loads(e.read().decode("utf-8", "replace")).get("error", {}).get("code")
        except (json.JSONDecodeError, AttributeError, OSError):
            code = None
        return None, code or f"http_{e.code}"
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as e:
        log.debug("start_oauth_connection %s failed: %s", service, e)
        return None, "unreachable"
    url = data.get("authorizationUrl") if isinstance(data, dict) else None
    if not isinstance(url, str) or not url.startswith("https://"):
        return None, "bad_response"
    return ask_which_account(url), None


# Sign-in pages that quietly reuse whoever is already signed in to the
# browser. Adding a second account ("Work") then connected the first one
# again, so FreeHand asks the provider to show its account chooser.
_ACCOUNT_CHOOSER_HOSTS = {"login.microsoftonline.com", "login.live.com", "accounts.google.com"}


def ask_which_account(url: str) -> str:
    """The sign-in URL, set to let the person choose (or add) an account."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(url)
    if parts.hostname not in _ACCOUNT_CHOOSER_HOSTS:
        return url
    query = parse_qsl(parts.query, keep_blank_values=True)
    prompt = next((v for k, v in query if k == "prompt"), None)
    if prompt is None:
        query.append(("prompt", "select_account"))
    elif parts.hostname == "accounts.google.com" and "select_account" not in prompt.split():
        # Google accepts several values ("consent select_account").
        query = [(k, f"{v} select_account" if k == "prompt" else v) for k, v in query]
    else:
        # Microsoft takes one value; an existing one (e.g. consent) is kept.
        return url
    return urlunsplit(parts._replace(query=urlencode(query)))


def _admin_request(method: str, path: str, body: Optional[dict] = None, timeout: float = 10.0):
    """Call an OC admin endpoint. Returns (status, parsed JSON or None)."""
    token = _load_admin_token()
    if not token:
        return None, None
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{_BASE_URL}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace"))
        except (json.JSONDecodeError, OSError):
            return e.code, None
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as e:
        log.debug("open-connector %s %s failed: %s", method, path, e)
        return None, None


def key_form(service: str) -> Optional[dict]:
    """The fields an app that signs in with a key asks for (WordPress: an
    application password, the site's address and a username), read from
    OC with its admin token. None when the app has no key sign-in or OC
    can't say.

    Before, FreeHand sent such apps to OC's own page, which first asks for
    OC's admin token: a token FreeHand keeps from people on purpose, so
    nobody could get past it (Tracy, 13 December 2026, with WordPress).
    """
    status, data = _admin_request("GET", f"/api/providers/{urllib.parse.quote(service, safe='')}")
    if status != 200 or not isinstance(data, dict):
        return None
    for auth in data.get("auth") or []:
        if not isinstance(auth, dict):
            continue
        if auth.get("type") == "api_key":
            fields = [{"key": "apiKey", "label": auth.get("label") or "API key", "secret": True, "required": True,
                       "placeholder": auth.get("placeholder") or "", "description": auth.get("description") or ""}]
            extra = auth.get("extraFields") or []
            kind = "api_key"
        elif auth.get("type") == "custom_credential":
            fields, extra, kind = [], auth.get("fields") or [], "custom_credential"
        else:
            continue
        for f in extra:
            if isinstance(f, dict) and isinstance(f.get("key"), str):
                fields.append({"key": f["key"], "label": f.get("label") or f["key"],
                               "secret": bool(f.get("secret")), "required": bool(f.get("required", True)),
                               "placeholder": f.get("placeholder") or "", "description": f.get("description") or ""})
        return {"service": service, "name": data.get("displayName") or service, "auth_type": kind,
                "fields": fields}
    return None


def connect_with_key(service: str, connection_name: str, auth_type: str, values: dict) -> tuple[bool, str]:
    """Save a key sign-in in OC (which checks it with the app). Returns
    (worked, OC's message when it didn't)."""
    import re
    if not re.match(CONNECTION_NAME_RE, connection_name or ""):
        return False, "Account names can use letters, numbers, - and _ only."
    status, data = _admin_request("PUT", f"/api/connections/{urllib.parse.quote(service, safe='')}",
                                  {"authType": auth_type, "connectionName": connection_name, "values": values},
                                  timeout=30.0)
    if status is not None and 200 <= status < 300:
        with _cache_lock:  # the accounts list is cached; show the new one now
            _cache.clear()
        return True, ""
    error = (data or {}).get("error") if isinstance(data, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return False, str(message or ("OpenConnector couldn't be reached." if status is None else f"error {status}"))[:300]


def list_accounts() -> list:
    """Accounts people connected in OpenConnector, for the Connections panel.

    Each item: ``{"service", "label", "display", "scopes", "id"}``, where
    ``label`` is OC's connection name (FreeHand's account name). Skips OC's
    built-in public apps (``virtual``). Returns [] when OC is unreachable or
    FreeHand has no admin token, so the panel still loads.
    """
    status, data = _admin_request("GET", "/api/connections")
    if status != 200 or not isinstance(data, list):
        return []
    out = []
    for c in data:
        if not isinstance(c, dict) or c.get("virtual") or not c.get("configured", True):
            continue
        profile = c.get("profile") or {}
        out.append({
            "service": str(c.get("service") or ""),
            "label": str(c.get("connectionName") or "default"),
            "display": str(profile.get("displayName") or profile.get("accountId") or ""),
            "scopes": [s for s in (profile.get("grantedScopes") or []) if isinstance(s, str)],
            "id": str(c.get("id") or ""),
        })
    return [a for a in out if a["service"]]


def disconnect_account(service: str, connection_name: str) -> bool:
    """Remove one OpenConnector account. True when OC removed it."""
    import urllib.parse
    status, _ = _admin_request(
        "DELETE", f"/api/connections/{urllib.parse.quote(service, safe='')}",
        {"connectionName": connection_name},
    )
    return status is not None and 200 <= status < 300


def get_service_actions(service_id: str) -> list:
    """Fetch a service's runtime action catalog from OpenConnector.

    Round 13: replaces ``get_provider_actions``. The /v1/providers/<svc>
    endpoint Round 11 was probing returns 404 — that endpoint does not
    exist. The real endpoint is ``GET /v1/actions?service=<svc>``,
    returning RuntimeActionMetadata dicts (one per action).

    Each action has:
      - id: ``<service>.<action_name>`` (e.g. ``slack.list_channels``)
      - operationType: ``read`` | ``write`` | ``destructive``
      - requiredScopes: list of OAuth scopes (e.g. ``["channels:read"]``)
      - inputSchema: JSON Schema for the action's input

    Authentication: /v1/* is gated by the runtime token (per-user
    tier-1b), not the admin token. See file header for the full
    auth model.

    Returns:
        List of RuntimeActionMetadata dicts (one per action).
        Empty list on:
        - HTTP 404 (service not in OC's catalog)
        - Connection error (OC down)
        - No runtime token configured
        - Parse error (unexpected response shape)
    """
    def _loader() -> list:
        token = _load_runtime_token()
        if not token:
            log.debug("get_service_actions %s: no runtime token, returning []", service_id)
            return []
        url = f"{_BASE_URL}/v1/actions?service={urllib.parse.quote(service_id, safe='')}"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                if resp.status != 200:
                    log.debug("get_service_actions %s: status %d", service_id, resp.status)
                    return []
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                log.debug("get_service_actions %s: service not in catalog", service_id)
            else:
                log.debug("get_service_actions %s: HTTP %d", service_id, e.code)
            return []
        except (urllib.error.URLError, ConnectionError, OSError) as e:
            log.debug("get_service_actions %s: %s", service_id, e)
            return []
        try:
            body = json.loads(raw)
        except json.JSONDecodeError as e:
            log.warning("get_service_actions %s: bad JSON: %s", service_id, e)
            return []
        data = body.get("data", [])
        return data if isinstance(data, list) else []

    return _cached(f"service_actions:{service_id}", _loader)


def execute_action(
    action_id: str,
    input_data: dict,
    connection_name: Optional[str] = None,
    timeout: float = 10.0,
) -> Optional[dict]:
    """Run one provider action by id against the provider's API.

    This is OC's `execute_action` MCP tool. Live-verified 06 Oct 2026:
    the wire format is

      params.name = 'execute_action'
      params.arguments = {
        'actionId': '<service>.<action_name>',   # e.g. 'slack.list_channels'
        'input': {...},                          # the action's input parameters
        'connectionName': '<connection_name>',   # optional; OC uses service default if omitted
      }

    Authentication: uses the RUNTIME token (per-user tier-1b), not
    the admin token. Different from get_provider_actions which uses
    the admin token for catalog probes.

    Returns:
        The parsed {"ok": True, "data": {...}} or {"ok": False, "error": {...}}
        envelope that OC returns inside its MCP content[0].text JSON.
        None on any transport / auth failure (caller treats as
        tier-5 silent-no-op, matching call_mcp_action's contract).

    action_id format is OC's `service.action_name` (e.g. 'slack.list_channels',
    'hackernews.get_item'), NOT OAuth scope names ('channels:read').
    FreeHand's dispatch layer translates from its own `authorizationOptions[].id`
    via the search_actions lookup at registry time - see
    core/tools/registry.py for the translation.
    """
    # Only an account the current person may use (core/accounts.py).
    from core import accounts
    refusal = accounts.refusal(accounts.key("oc", str(action_id).split(".", 1)[0], connection_name))
    if refusal:
        return {"ok": False, "error": {"code": "not_your_account", "message": refusal}}
    token = _load_runtime_token()
    if not token:
        log.debug("execute_action: no runtime token, returning None")
        return None
    arguments = {"actionId": action_id, "input": input_data}
    if connection_name is not None:
        arguments["connectionName"] = connection_name
    body = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "execute_action", "arguments": arguments},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{_BASE_URL}/mcp",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": _MCP_ACCEPT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                log.debug("execute_action %s: status %d", action_id, resp.status)
                return None
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, urllib.error.HTTPError, ConnectionError, OSError) as e:
        log.debug("execute_action %s: %s", action_id, e)
        return None
    for line in raw.splitlines():
        if line.startswith("data:"):
            try:
                envelope = json.loads(line[len("data:"):].strip())
            except json.JSONDecodeError as e:
                log.warning("execute_action %s: bad SSE JSON: %s", action_id, e)
                return None
            content = envelope.get("result", {}).get("content", [])
            if not content:
                return None
            text = content[0].get("text", "")
            try:
                return json.loads(text)
            except json.JSONDecodeError as e:
                log.warning("execute_action %s: bad inner JSON: %s", action_id, e)
                return None
    return None


def search_actions(service_id: str, label: str = "default") -> list:
    """Search OC's catalog for actions matching a service.

    Returns a list of action dicts. Each has:
      - id: '<service>.<action_name>' (e.g. 'slack.list_channels')
      - service: the service id
      - operationType: 'read' | 'write' | 'destructive'
      - name: the action's display name
      - description: human-readable description

    Returns [] on any error.
    """
    token = _load_runtime_token()
    if not token:
        return []
    body = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "search_actions",
                   "arguments": {"service": service_id, "limit": 50}},
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{_BASE_URL}/mcp", data=body,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json",
                 "Accept": _MCP_ACCEPT},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            if resp.status != 200:
                return []
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, urllib.error.HTTPError, ConnectionError, OSError):
        return []
    for line in raw.splitlines():
        if line.startswith("data:"):
            try:
                envelope = json.loads(line[len("data:"):].strip())
            except json.JSONDecodeError:
                return []
            content = envelope.get("result", {}).get("content", [])
            if not content:
                return []
            try:
                inner = json.loads(content[0].get("text", ""))
            except json.JSONDecodeError:
                return []
            return inner.get("data", []) or []
    return []
