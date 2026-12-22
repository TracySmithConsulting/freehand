import asyncio
import json
import os
import secrets
import sys
import urllib.parse
from pathlib import Path
from typing import Optional
from datetime import datetime, timezone

import aiohttp

sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import HTMLResponse as _PlainHTMLResponse, JSONResponse, RedirectResponse
import base64
import hashlib
import html as _html


def _h(value) -> str:
    """Text for one of these pages, escaped. The sign-in return pages need
    no key and show text from the address (error, label, service), so
    without this a link could put its own script on FreeHand's site and
    ask it for the owner key (security pass 2, C1)."""
    return _html.escape(str(value), quote=True)


# The only scripts these pages may run. The page header lists their
# hashes, so the browser refuses any other script, even one that slipped
# past _h.
_CLOSE_SOON = "setTimeout(function(){window.close()}, 4000)"
_CLOSE_BUTTON = "document.getElementById('close').addEventListener('click',function(){window.close()})"


def _script_hash(js: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(js.encode()).digest()).decode() + "'"


PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; "
        f"script-src {_script_hash(_CLOSE_SOON)} {_script_hash(_CLOSE_BUTTON)}; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class HTMLResponse(_PlainHTMLResponse):
    """Every page this router shows: can't be framed by another site, and
    runs only FreeHand's own two little scripts."""

    def __init__(self, content=None, status_code: int = 200, headers=None, **kwargs):
        merged = dict(PAGE_HEADERS)
        merged.update(headers or {})
        super().__init__(content=content, status_code=status_code, headers=merged, **kwargs)

from core.oauth.manager import (
    save_connection,
    get_connection,
    list_connections,
    delete_connection,
)
from core.oauth.providers import get_connector, CONNECTORS

router = APIRouter(prefix="/api/integrations", tags=["integrations"])

# ALLOWED_SERVICES is derived from the CONNECTORS registry at import
# time so adding a new connector (Round 9: slack) automatically
# extends the allowlist. The router uses this list in two ways:
#
#   1. /authorize: services in this list fall through to the FreeHand
#      connector path; services NOT in this list go through the
#      tier-1b / tier-5 / 503 dispatch (Round 8 ordering — Pitfall 40).
#
#   2. /disconnect, /test, /status, /settings: 404 if service not in
#      this list, since these are admin actions on FreeHand-managed
#      connections.
#
# Source of truth: core/oauth/providers/__init__.py's CONNECTORS dict.
# This list is a snapshot — do NOT edit by hand; add a connector there
# and this list updates automatically.
ALLOWED_SERVICES = list(CONNECTORS.keys())

# OpenConnector apps that FreeHand's built-in tools use
# (core/tools/integrations.py OC_APPS), listed first in Connections.
# Connect starts the sign-in in OpenConnector (_open_connector_connect).
OC_FEATURED_SERVICES = (
    "gmail", "googlecalendar", "googlesheets", "outlook", "outlook_calendar",
    "zoom", "slack",
)


def _load_oauth_settings() -> dict:
    """Delegate to agent_config so there is ONE patchable settings path
    (agent_config.SETTINGS_PATH). A locally re-derived vault path here was
    how OAuth pending-states leaked into the real settings.json during
    test runs (Round 18 isolation fix)."""
    from core import agent_config
    return agent_config._load_settings()


def _save_oauth_settings(data: dict) -> None:
    from core import agent_config
    agent_config._save_settings(data)


# ── 503 'honest option A' fallback (Round 8) ──────────────────────────
# When the user clicks Connect for a service that FreeHand has neither a
# per-connector, a shared app (tier-1b), nor an OC catalog entry for
# (tier-5), FreeHand returns 503 with a structured body that includes
# a pre-filled GitHub issue URL the user can click to file a request,
# plus Tracy's email as a non-GitHub path. FreeHand does NOT create the
# issue on the user's behalf — that would require auth surface Tracy
# hasn't agreed to. The user reviews and submits themselves.

_GITHUB_REPO = "TracySmithConsulting/freehand"
_CONTACT_EMAIL = "tracy@tracysmith.co.za"
_SCOPES_HELP_URL = (
    "https://docs.tracysmith.co.za/integrations/shared-apps.html#contributing-a-shared-app"
)


def _build_github_issue_url(service: str) -> str:
    """Build a GitHub 'new issue' URL with title and body pre-filled.

    Uses urllib.parse.quote (stdlib) — no new runtime dep. Pitfall 17
    applies: the URL is the channel of truth for the user; the body
    content helps Tracy triage the request without further back-and-forth.
    """
    title = f"Request: shared OAuth app for {service}"
    body = (
        f"Please add a FreeHand-managed shared OAuth app for **{service}**.\n\n"
        f"### What I need\n"
        f"- Service: `{service}`\n"
        f"- OAuth scopes required: <!-- list the scopes your agent needs -->\n"
        f"- Any provider-specific notes: <!-- e.g. paid developer account, "
        f"workspace install, tenant restrictions -->\n\n"
        f"### What FreeHand version\n"
        f"- FreeHand: <!-- e.g. v0.1.8 -->\n"
        f"- OS: <!-- Windows / macOS / Linux -->\n"
    )
    base = f"https://github.com/{_GITHUB_REPO}/issues/new"
    params = urllib.parse.urlencode({"title": title, "body": body})
    return f"{base}?{params}"


def _no_shared_app_503(service: str) -> JSONResponse:
    """Build the 503 response for 'FreeHand doesn't have a shared app yet'.

    Body fields:
      - error:        'no_shared_app' (machine-readable)
      - service:      the missing service id
      - message:      human-readable explanation
      - request_url:  pre-filled GitHub issue URL (user clicks, reviews, submits)
      - contact_email: Tracy's email for non-GitHub users
      - scopes_help:  docs link explaining what Tracy needs from the requester
    """
    return JSONResponse(
        status_code=503,
        content={
            "error": "no_shared_app",
            "service": service,
            "message": (
                f"FreeHand doesn't have a shared OAuth app for {service} yet. "
                f"You can request it — click the request_url to file a GitHub "
                f"issue with the details pre-filled, or email Tracy if you'd "
                f"rather not use GitHub."
            ),
            "request_url": _build_github_issue_url(service),
            "contact_email": _CONTACT_EMAIL,
            "scopes_help": _SCOPES_HELP_URL,
        },
    )


def _no_shared_app_503_html(service: str) -> HTMLResponse:
    """Round 15.6: the same 503 as a page for BROWSERS.

    A Connect popup hitting this path used to render the JSON body — the
    'JSON dump antipattern' (the very thing Pitfall 24 fixed for tier-5,
    which Round 8's honest-option-A reintroduced for this 503 fallback).
    Browser navigations get a small page with clickable links; API
    clients keep the structured JSON from _no_shared_app_503().
    """
    request_url = _build_github_issue_url(service)
    html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<title>No shared app for {_h(service)}</title></head>"
        "<body style='font-family:system-ui,sans-serif;padding:2rem;background:#f5f5f5;'>"
        "<div style='max-width:520px;margin:0 auto;background:#fff;border-radius:8px;padding:2rem;'>"
        f"<h2 style='font-size:1.1rem'>FreeHand doesn't have a shared app for {_h(service)} yet</h2>"
        "<p>You can request it:</p>"
        f"<ul style='line-height:1.8'>"
        f"<li><a href='{_h(request_url)}'>File a GitHub issue</a> — details are pre-filled, click review &amp; submit</li>"
        f"<li>or email <a href='mailto:{_CONTACT_EMAIL}'>{_CONTACT_EMAIL}</a></li>"
        "</ul>"
        "<p style='color:#666;font-size:0.85rem'>Once the service is added, the Connect button here will work.</p>"
        "</div></body></html>"
    )
    return HTMLResponse(status_code=503, content=html)


def _wants_html(request) -> bool:
    """Round 15.6: does this caller look like a browser navigation?

    Browsers (including the Connect popup from the console) send
    'Accept: text/html,...'; API clients (curl, MCP, docs examples) send
    no Accept or 'application/json'. On a browser Accept, /authorize
    becomes a 302 to the consent screen (or an HTML 503 page) instead of
    a JSON body — the JSON contract is preserved for everything else.
    """
    if request is None:
        return False
    return "text/html" in (request.headers.get("accept") or "").lower()


def _oc_catalogue() -> list:
    """Round 15.6: OpenConnector's provider catalogue as a deduped,
    lowercase list of service ids.

    Empty when the OC runtime is unreachable or the FreeHand server has
    no OOMOL_CONNECT_RUNTIME_TOKEN — the Connections panel then shows
    no OC group instead of erroring. The router-level name makes this
    patchable in tests without a live OC.
    """
    from core.oauth import open_connector as _oc
    try:
        return _oc.list_provider_services()
    except Exception:
        return []


# ── Pending-state TTL sweep ────────────────────────────────────────────
# OAuth `state` parameters live in `settings.json` so they survive restarts.
# If the callback never completes (user closes tab, OAuth provider errors,
# network drops), the entry stays forever and the file grows unbounded.
# This sweep drops entries that are too old OR if the cap is exceeded.

PENDING_STATE_TTL_SECONDS = 3600      # 1 hour
PENDING_STATE_HARD_CAP = 50           # if more than this, drop oldest first


def _parse_iso(s: str):
    """Best-effort ISO-8601 parser. Returns timezone-aware UTC datetime or None.

    Tolerates:
    - Trailing Z (UTC)
    - Explicit offsets (+00:00, -05:00, etc.)
    - Naive timestamps (no tzinfo) — assumed to be UTC. This is needed
      for backwards-compat with entries written before C3 was deployed,
      which used `datetime.utcnow()` (naive).
    - Empty strings and garbage (returns None).
    """
    if not s:
        return None
    try:
        # Handle trailing Z
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            # Naive datetime — assume UTC (legacy data from utcnow() calls)
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, AttributeError):
        return None


def _sweep_stale_pending_states(settings: dict) -> bool:
    """In-place sweep of `settings["oauth"]["pending_states"]`.

    Drops entries older than PENDING_STATE_TTL_SECONDS, and if more than
    PENDING_STATE_HARD_CAP remain, drops the oldest first.

    Returns True if any entries were removed (settings dict mutated).
    Returns False if nothing changed.

    NOTE: Does not persist. Caller decides whether to save.
    """
    pending = settings.get("oauth", {}).get("pending_states")
    if not pending:
        return False

    now = datetime.now(timezone.utc)
    mutated = False

    # 1) Drop expired entries
    expired = []
    for state_key, meta in pending.items():
        created = _parse_iso(meta.get("created_at", "")) if isinstance(meta, dict) else None
        if created is None:
            # No timestamp ⇒ treat as expired (safe default)
            expired.append(state_key)
            continue
        age = (now - created).total_seconds()
        if age > PENDING_STATE_TTL_SECONDS:
            expired.append(state_key)

    for k in expired:
        pending.pop(k, None)
        mutated = True

    # 2) If still over the cap, drop oldest first
    if len(pending) > PENDING_STATE_HARD_CAP:
        # Sort by created_at ascending; drop the oldest until under cap.
        sortable = []
        fallback_ts = datetime.min.replace(tzinfo=timezone.utc)
        for state_key, meta in pending.items():
            created = _parse_iso(meta.get("created_at", "")) if isinstance(meta, dict) else None
            sortable.append((created or fallback_ts, state_key))
        sortable.sort()
        # Drop the oldest len - cap entries
        to_drop = len(pending) - PENDING_STATE_HARD_CAP
        for _, state_key in sortable[:to_drop]:
            pending.pop(state_key, None)
            mutated = True

    return mutated


def _get_redirect_uri(service: str, request: Request) -> str:
    settings = _load_oauth_settings()
    # OAuth providers such as Meta require an HTTPS callback on a public
    # hostname. A configured base URL lets a local UI or reverse proxy use
    # the same stable callback instead of deriving it from the incoming host.
    from core.agent_config import resolve_public_base_url
    public_base = resolve_public_base_url(settings)
    if public_base:
        return f"{public_base}/api/integrations/{service}/callback"

    redirect_uris = settings.get("oauth", {}).get("redirect_uris", {})
    stored = redirect_uris.get(service, "")
    # Route is /api/integrations/{service}/callback — NOT
    # /api/integrations/callback/{service}. The latter is what the
    # original code generated, which is why every OAuth callback 404'd.
    # netloc, not hostname:port — port is None on a default port, which
    # used to produce "https://host:None/...".
    current = f"{request.url.scheme}://{request.url.netloc}/api/integrations/{service}/callback"
    if stored and stored != current:
        if "oauth" not in settings:
            settings["oauth"] = {}
        if "redirect_uris" not in settings["oauth"]:
            settings["oauth"]["redirect_uris"] = {}
        settings["oauth"]["redirect_uris"][service] = current
        _save_oauth_settings(settings)
    return current


def _get_composio_callback_uri(service: str, label: str, request: Request, token: str = "") -> str:
    """Build the callback Composio will redirect to after hosted auth."""
    settings = _load_oauth_settings()
    from core.agent_config import resolve_public_base_url
    public_base = resolve_public_base_url(settings)
    if public_base:
        base = public_base
    else:
        base = f"{request.url.scheme}://{request.url.netloc}"
    path = f"{base}/api/integrations/{service}/composio/callback"
    query = {"label": label, **({"t": token} if token else {})}
    return f"{path}?{urllib.parse.urlencode(query)}"


def kind_for(service: str) -> str:
    """Which backend a new connection to this service goes through, as
    core/accounts.py names them (the same order as /authorize below)."""
    service = (service or "").lower()
    try:
        import importlib
        _composio = importlib.import_module("core.oauth.composio")
        if service in ("facebook", "instagram") and _composio.is_configured(service):
            return "composio"
    except Exception:
        pass
    return "app" if service in ALLOWED_SERVICES else "oc"


def is_connected(service: str, label: str) -> bool:
    """Whether an account with this service and label is already connected,
    in any of the three places accounts live (core/accounts.py). A member
    may only connect a new one, or reconnect their own (server.py)."""
    service, label = (service or "").lower(), (label or "default").lower()
    if any(str(c.get("label", "")).lower() == label for c in list_connections(service)):
        return True
    try:
        import importlib
        _composio = importlib.import_module("core.oauth.composio")
        if any(str(a.get("label", "")).lower() == label for a in _composio.list_accounts(service)):
            return True
    except Exception:
        pass
    from core.oauth import open_connector as _oc
    return any(a["service"].lower() == service and a["label"].lower() == label
               for a in _oc.list_accounts())


@router.get("")
async def list_integrations(request: Request):
    from core import accounts, people
    owners = accounts.owners()

    # What OpenConnector knows, asked for in threads: while it's stopped or
    # starting, waiting for it here held up everyone (Dec 2026).
    from core.oauth import open_connector as _oc
    oc_accounts, oc_catalogue = await asyncio.gather(
        asyncio.to_thread(_oc.list_accounts), asyncio.to_thread(_oc_catalogue))

    def whose(kind, service, label):
        # Each account and who may use it (core/accounts.py).
        account = accounts.key(kind, service, label)
        from core import people
        return {"account": account, "whose": owners.get(account, people.OWNER_ID)}

    connections = list_connections()
    services = {}
    for conn in connections:
        svc = conn["service"]
        if svc not in services:
            services[svc] = {"service": svc, "connections": []}
        services[svc]["connections"].append({
            **whose("app", svc, conn["label"]),
            "label": conn["label"],
            "user_id": conn.get("user_id", ""),
            "connected_at": conn["connected_at"],
            "expires_at": conn.get("expires_at", ""),
            "scopes": conn["scopes"].split(",") if conn["scopes"] else [],
            "status": conn["status"],
        })

    # Composio keeps the provider token remotely. FreeHand only stores the
    # non-secret connected-account metadata needed to render and manage the
    # local Connections panel.
    try:
        import importlib
        _composio = importlib.import_module("core.oauth.composio")
        for account in _composio.list_accounts():
            if account.get("status") != "active":
                continue
            svc = account.get("service", "")
            if not svc:
                continue
            services.setdefault(svc, {"service": svc, "connections": []})
            services[svc]["connections"].append({
                **whose("composio", svc, account.get("label", "default")),
                "label": account.get("label", "default"),
                "user_id": account.get("user_id", ""),
                "connected_at": account.get("connected_at", ""),
                "expires_at": account.get("expires_at", ""),
                "scopes": account.get("scopes", []),
                "status": account.get("status", "active"),
                "backend": "composio",
            })
    except Exception:
        # A missing/broken optional backend must not break the core panel.
        pass

    # Accounts connected in OpenConnector (Gmail, Outlook, Zoom, ...). Without
    # these the panel never showed them as connected, even when they worked.
    for account in oc_accounts:
        svc = account["service"]
        services.setdefault(svc, {"service": svc, "connections": []})
        services[svc]["connections"].append({
            **whose("oc", svc, account["label"]),
            "label": account["label"],
            "email": account["display"],
            "connected_at": "",
            "expires_at": "",
            "scopes": account["scopes"],
            "status": "active",
            "backend": "open_connector",
        })

    # A member sees their own accounts and the shared ones, nobody else's
    # (core/accounts.py).
    me = people.current()
    if me != people.OWNER_ID:
        for group in services.values():
            group["connections"] = [c for c in group["connections"]
                                    if c.get("whose") in (me, accounts.SHARED)]
        services = {k: v for k, v in services.items() if v["connections"]}

    import importlib
    _composio = importlib.import_module("core.oauth.composio")
    return {
        "connections": list(services.values()),
        # Google and Microsoft apps connect through OpenConnector; list the
        # ones FreeHand's own tools use first, so they are easy to find.
        "available_services": ALLOWED_SERVICES + list(OC_FEATURED_SERVICES),
        "composio_services": _composio.configured_services(),
        # Round 15.6: OpenConnector catalogue services that the static
        # allowlist does NOT already cover, so the Connections panel can
        # offer them as connect targets (they 302 into OC's consent
        # screen). [] when OC is unreachable — the panel hides the group.
        "oc_services": [
            s for s in oc_catalogue
            if s not in ALLOWED_SERVICES and s not in OC_FEATURED_SERVICES
        ],
    }


def _oc_console_target(service: str, label: str) -> str:
    """OpenConnector's own page for a service (needs OC's admin token)."""
    import urllib.parse as _up
    oc_base = os.environ.get("OOMOL_CONNECT_BASE_URL", "http://127.0.0.1:3000").rstrip("/")
    console_url = os.environ.get("OOMOL_CONNECT_CONSOLE_URL", "").rstrip("/")
    target = f"{console_url or oc_base}/providers/{service}"
    if label:
        # OC names a new connection with a random id unless told;
        # FreeHand finds accounts by this name (its label).
        target += "?" + _up.urlencode({"connectionName": label})
    return target


def _simple_page(title: str, message: str, status_code: int) -> HTMLResponse:
    return HTMLResponse(
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{_h(title)}</title></head>"
        "<body style='font-family:system-ui;padding:2rem;max-width:40rem'>"
        f"<h1>{_h(title)}</h1><p>{_h(message)}</p>"
        "<p><button type='button' id='close'>Close this window</button></p>"
        f"<script>{_CLOSE_BUTTON}</script>"
        "</body></html>",
        status_code=status_code,
    )


# Apps that sign in with a key (WordPress's application password, and the
# like): FreeHand's own form, in the sign-in window. OC's page would ask
# for OC's admin token first, which people never have. The form carries a
# one-time pass of its own (the window can't send FreeHand's key), good
# for fifteen minutes.
_key_forms: dict = {}
KEY_FORM_SECONDS = 900
_KEY_FORM_HEADERS = {"Content-Security-Policy": PAGE_HEADERS["Content-Security-Policy"].replace(
    "form-action 'none'", "form-action 'self'"), "Cache-Control": "no-store"}


def _key_form_page(form: dict, label: str, error: str = "", kept: Optional[dict] = None) -> HTMLResponse:
    import time
    now = time.monotonic()
    for t, entry in list(_key_forms.items()):
        if entry["expires"] < now:
            _key_forms.pop(t, None)
    token = secrets.token_urlsafe(24)
    _key_forms[token] = {"expires": now + KEY_FORM_SECONDS, "service": form["service"], "label": label,
                         "form": form}
    name, kept = form["name"], kept or {}
    rows = []
    for i, f in enumerate(form["fields"]):
        fid = f"f{i}"
        help_id = f"{fid}-help"
        value = "" if f["secret"] else kept.get(f["key"], "")
        rows.append(
            f"<p><label for='{fid}'>{_h(f['label'])}</label><br>"
            f"<input id='{fid}' name='{_h(f['key'])}' type='{'password' if f['secret'] else 'text'}' "
            f"value='{_h(value)}' placeholder='{_h(f['placeholder'])}' autocomplete='off' spellcheck='false' "
            f"{'required ' if f['required'] else ''}aria-describedby='{help_id}' style='width:100%;font-size:1rem'>"
            f"<br><small id='{help_id}'>{_h(f['description'])}</small></p>")
    shown = "your main account" if label == "default" else f"the account named {label}"
    problem = (f"<p role='alert' style='color:#a00'><strong>That didn't work:</strong> {_h(error)}</p>"
               if error else "")
    return HTMLResponse(
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>Connect {_h(name)}</title></head>"
        "<body style='font-family:system-ui;padding:2rem;max-width:40rem'>"
        f"<h1>Connect {_h(name)}</h1>{problem}"
        f"<p>{_h(name)} connects with a key instead of a sign-in page. Fill in these details for {_h(shown)}. "
        f"FreeHand checks them with {_h(name)} and keeps them locked away.</p>"
        f"<form method='post' action='/api/integrations/{_h(urllib.parse.quote(form['service'], safe=''))}/key'>"
        f"<input type='hidden' name='form_pass' value='{token}'>{''.join(rows)}"
        "<p><button type='submit'>Connect</button></p></form>"
        "<p><button type='button' id='close'>Close this window</button></p>"
        f"<script>{_CLOSE_BUTTON}</script></body></html>",
        status_code=400 if error else 200, headers=_KEY_FORM_HEADERS)


@router.post("/{service}/key")
async def save_key_form(service: str, request: Request):
    """The key form's answer (no FreeHand key: the form's one-time pass)."""
    import time
    from core.oauth import open_connector as _oc
    body = await request.body()
    if len(body) > 20_000:
        return _simple_page("Too much", "That's more than a key form holds.", 413)
    answers = {k: v[0] for k, v in urllib.parse.parse_qs(body.decode("utf-8", "replace"),
                                                         keep_blank_values=True).items()}
    entry = _key_forms.pop(answers.pop("form_pass", ""), None)
    if not entry or entry["expires"] < time.monotonic() or entry["service"] != service.lower():
        return _simple_page("Start again", "This form has run out or was already used. Close this window and "
                            "choose Connect in FreeHand again.", 403)
    form, label = entry["form"], entry["label"]
    values = {}
    for f in form["fields"]:
        value = answers.get(f["key"], "").strip()
        if f["required"] and not value:
            return _key_form_page(form, label, f"{f['label']} is needed.", answers)
        if value:
            values[f["key"]] = value
    worked, why = await asyncio.to_thread(_oc.connect_with_key, form["service"], label, form["auth_type"], values)
    if not worked:
        return _key_form_page(form, label, why, answers)
    return HTMLResponse(
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{_h(form['name'])} is connected</title></head>"
        "<body style='font-family:system-ui;padding:2rem;max-width:40rem'>"
        f"<h1 role='status'>{_h(form['name'])} is connected</h1>"
        "<p>You can close this window and go back to FreeHand. It closes by itself in a few seconds.</p>"
        "<p><button type='button' id='close'>Close this window</button></p>"
        f"<script>{_CLOSE_BUTTON}</script><script>{_CLOSE_SOON}</script></body></html>",
        headers={"Cache-Control": "no-store"})


def _open_connector_connect(service: str, label: str, request: Request):
    """Connect an OpenConnector app without OC's admin console.

    FreeHand asks OC to start the sign-in (with OC's admin token, which the
    user never sees) and sends the browser straight to the provider's
    consent screen. OC's callback then shows "Connection complete" and
    closes the window. Apps that don't sign in with OAuth (API keys, such
    as GitHub) still use OC's own page.
    """
    from core.oauth import open_connector as _oc
    import re as _re

    name = (label or "default").strip()
    if not _re.match(_oc.CONNECTION_NAME_RE, name):
        message = (
            "Account names can use letters, numbers, - and _ only, with no spaces, "
            "for example Personal or Work."
        )
        if _wants_html(request):
            return _simple_page("Choose a different account name", message, 400)
        raise HTTPException(status_code=400, detail=message)

    # OC services have always answered with a 302, for browsers and API
    # clients alike (Round 7 / Pitfall 24); keep that.
    url, error = _oc.start_oauth_connection(service, name)
    if url:
        return RedirectResponse(url, status_code=302)

    if error in ("unsupported_auth_type", "oauth_client_config_required"):
        form = _oc.key_form(service)
        if form and _wants_html(request):
            return _key_form_page(form, name)
    if error in ("no_admin_token", "unsupported_auth_type", "oauth_client_config_required"):
        # No way to start it from here: an API-key app, an OAuth app that
        # isn't set up in OC yet, or no admin token. OC's page handles these.
        # On a hosted FreeHand that page is closed to everyone but whoever
        # runs the server (docs/design/hosted-front-door.md, step 4).
        from core import visitors as _visitors
        if _visitors.proxy_name():
            message = (f"The {service} connection isn't set up on this FreeHand yet. "
                       f"Ask whoever looks after your FreeHand to set up {service} in OpenConnector.")
            if _wants_html(request):
                return _simple_page("Not set up yet", message, 503)
            return JSONResponse({"detail": message}, status_code=503)
        return RedirectResponse(_oc_console_target(service, name), status_code=302)

    message = f"FreeHand couldn't start the {service} sign-in ({error}). Check that OpenConnector is running, then try again."
    if _wants_html(request):
        return _simple_page("Couldn't connect", message, 502)
    raise HTTPException(status_code=502, detail=message)


@router.get("/{service}/authorize")
async def get_authorize_url(service: str, label: str = "default", request: Request = None):
    service = service.lower()
    if service == "email":
        # Own-domain email has no sign-in page: it's a form in Connections
        # (it used to redirect to an empty address).
        message = ("Email on your own domain is connected with a form, not a sign-in page. In FreeHand, "
                   "go to Connections, choose Email, and fill in the form.")
        if _wants_html(request):
            return _simple_page("Connect email with the form", message, 400)
        raise HTTPException(status_code=400, detail=message)
    if label not in ("default", "work", "personal"):
        if len(label) > 50:
            raise HTTPException(status_code=400, detail="Label too long (max 50 chars)")

    # Meta is the first explicit alternative backend: when configured, use a
    # Composio hosted Connect Link so FreeHand never needs a Meta app secret.
    # When it is not configured, the existing first-party connector remains
    # available as a fallback for development and self-hosted users.
    # Instagram stays on Composio too (Nov 2026): OpenConnector can only
    # reach Instagram with the user's own Meta developer app, which needs an
    # https address FreeHand doesn't have on a home computer.
    import importlib
    _composio = importlib.import_module("core.oauth.composio")
    if service in ("facebook", "instagram") and _composio.is_configured(service):
        try:
            token = _composio.start_pending(service, label)
            callback_url = _get_composio_callback_uri(service, label, request, token)
            link = await _composio.create_connect_link(service, label, callback_url)
            redirect_url = link["redirect_url"]
            if _wants_html(request):
                return RedirectResponse(redirect_url, status_code=302)
            return {
                "authorize_url": redirect_url,
                "label": label,
                "backend": "composio",
            }
        except _composio.ComposioError as exc:
            if _wants_html(request):
                return HTMLResponse(
                    "<!DOCTYPE html><html><body style='font-family:system-ui;padding:2rem'>"
                    f"<h2>Could not start {_h(service.title())} connection</h2>"
                    f"<p>{_h(exc)}</p><p><a href='/#connections'>Back to FreeHand</a></p>"
                    "</body></html>",
                    status_code=502,
                )
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    # Round 8 ordering:
    #   1. If the service is in ALLOWED_SERVICES (FreeHand has a first-party
    #      connector for it), fall through to the legacy connector path
    #      unconditionally. Tier-1b/tier-5/503 are ONLY for services
    #      outside the allowlist — otherwise an allowlisted service like
    #      Google that OC also knows would get hijacked by OC's redirect,
    #      or a service with no broker creds would get 503'd instead of
    #      going through the connector's authorize_url().
    #   2. Round 8 / Pitfall 5: tier-1b (FreeHand-managed shared OAuth app)
    #      preempts the tier-5 redirect when the broker resolves the service
    #      to a FreeHand-shared client. Real credentials beat the runtime
    #      pointer — the user gets FreeHand's consent-screen path, not a
    #      redirect to OC's "configure your client first" page.
    #   3. Round 7 / Pitfall 24: tier-5 redirect lives ABOVE the 503 guard
    #      (one click to provider consent, no JSON dump antipattern).
    #   4. Round 8 honest-option-A fallback: 503 with pre-filled GitHub
    #      issue URL + email contact. Replaces the old 404 "Unknown service".
    #
    # Pitfall 27 (FreeHand): lazy import avoids the circular
    # `core.oauth.broker` ↔ `core.oauth.router` dependency in
    # `core/oauth/__init__.py`.
    if service not in ALLOWED_SERVICES:
        from core.oauth import broker as _broker
        try:
            _cid, _sec, _src = await asyncio.to_thread(_broker.get_client_credentials, service)
            if _src == "shared_app" and get_connector(service) is not None:
                # Tier-1b resolves to a FreeHand-shared app. The provider
                # connector (if any) will pick up the credentials through
                # the broker. Fall through to the existing allowlist +
                # connector.authorize_url() path. NOT a 302.
                pass
            elif await asyncio.to_thread(_broker.is_known_to_open_connector, service):
                return await asyncio.to_thread(_open_connector_connect, service, label, request)
            else:
                # Neither tier-1b nor tier-5 has it. Round 8 honest-option-A
                # fallback. Round 15.6: browsers get the HTML page (no JSON
                # dump in a popup — the Pitfall-24 antipattern); API clients
                # keep the structured JSON body.
                if _wants_html(request):
                    return _no_shared_app_503_html(service)
                return _no_shared_app_503(service)
        except Exception:
            # tier-5/1b must NEVER break the existing flow — fall through to
            # the standard connector-based handling.
            pass
    connector = get_connector(service)
    if not connector:
        raise HTTPException(status_code=501, detail=f"Connector not implemented: {service}")

    redirect_uri = _get_redirect_uri(service, request)
    # Inner token used as the dict key. The outer JSON object (with
    # service + label embedded) is sent to Google as the URL state param
    # because we want service/label to survive the redirect. On callback
    # we parse that JSON and look up by the inner token.
    state = secrets.token_urlsafe(32)
    stored_state = json.dumps({"state": state, "service": service, "label": label})

    auth_url = connector.authorize_url(state=stored_state, redirect_uri=redirect_uri)

    settings = _load_oauth_settings()
    if "oauth" not in settings:
        settings["oauth"] = {}
    if "pending_states" not in settings["oauth"]:
        settings["oauth"]["pending_states"] = {}

    # C3 fix: sweep stale entries before adding a new one. Prevents
    # unbounded growth of settings.json when callbacks never complete.
    if _sweep_stale_pending_states(settings):
        # Sweep removed some entries — persist the cleanup.
        _save_oauth_settings(settings)

    settings["oauth"]["pending_states"][state] = {
        "service": service,
        "label": label,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_oauth_settings(settings)

    # Round 15.6: browser navigations (the Connect button) get a 302 to
    # the provider consent screen — same UX as the OC 302 above, so the
    # popup never shows raw JSON. API clients (curl, MCP, the documented
    # contract) keep the 200 JSON body with authorize_url/state/label.
    if _wants_html(request):
        return RedirectResponse(auth_url, status_code=302)
    return {"authorize_url": auth_url, "state": state, "label": label}


@router.get("/{service}/composio/callback")
async def handle_composio_callback(
    service: str,
    status: str = Query(default=""),
    connected_account_id: str = Query(default=""),
    label: str = Query(default="default"),
    t: str = Query(default=""),
):
    """Finish a Composio hosted connection and close the popup."""
    service = service.lower()
    if service not in ("facebook", "instagram"):
        raise HTTPException(status_code=404, detail=f"Unknown Composio service: {service}")

    import importlib
    _composio = importlib.import_module("core.oauth.composio")
    if status != "success":
        return HTMLResponse(
            "<!DOCTYPE html><html><body style='font-family:system-ui;padding:2rem'>"
            f"<h2>{_h(service.title())} connection was not completed</h2>"
            "<p>You can close this window and try again from FreeHand.</p>"
            "</body></html>",
            status_code=400,
        )

    if not connected_account_id:
        return HTMLResponse(
            "<!DOCTYPE html><html><body style='font-family:system-ui;padding:2rem'>"
            "<h2>Connection completed without an account id</h2>"
            "<p>FreeHand could not record the connected account. Please try again.</p>"
            "</body></html>",
            status_code=502,
        )

    # Only a connection FreeHand started, with its one-time code (this page
    # needs no key, so anyone could otherwise record an account here).
    started = _composio.take_pending(service, label, t)
    if not started or started.get("id") not in ("", connected_account_id):
        return HTMLResponse(
            "<!DOCTYPE html><html><body style='font-family:system-ui;padding:2rem'>"
            f"<h2>{_h(service.title())} connection wasn't recorded</h2>"
            "<p>This sign-in link has expired or didn't come from FreeHand. "
            "Close this window and choose Connect again in FreeHand.</p>"
            "</body></html>",
            status_code=400,
        )

    pending = _composio.get_account(service, label)
    if pending and pending.get("connected_account_id") not in ("", connected_account_id):
        raise HTTPException(status_code=400, detail="Composio connection does not match this request")

    _composio.remember_account(
        service,
        label,
        pending.get("user_id", _composio.local_user_id()) if pending else _composio.local_user_id(),
        connected_account_id,
        "active",
    )
    # Discover the provider's current action catalogue after OAuth succeeds.
    # A catalogue failure must not turn a successful connection into a failed
    # connection; the user can retry discovery later with the CLI.
    try:
        from core.tools import composio_registry
        await composio_registry.discover_tools_async(service, label)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(
            "Composio action discovery failed for %s/%s: %s", service, label, exc
        )
    return HTMLResponse(
        "<!DOCTYPE html><html><head><title>Connected</title></head>"
        "<body style='font-family:system-ui;padding:2rem'>"
        f"<h2>{_h(service.title())} connected</h2>"
        f"<p>Label: <strong>{_h(label)}</strong></p>"
        "<p>You can close this window.</p>"
        f"<script>{_CLOSE_SOON}</script>"
        "</body></html>",
        status_code=200,
    )


@router.get("/{service}/callback")
async def handle_callback(
    service: str,
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
    error_description: str = Query(default=""),
    request: Request = None,
):
    if error:
        return HTMLResponse(
            f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Auth Failed</title>
            <style>body{{font-family:sans-serif;padding:2rem;background:#f5f5f5;}}
            .box{{background:#fff;border-radius:8px;padding:2rem;max-width:500px;margin:0 auto;
            box-shadow:0 1px 3px rgba(0,0,0,0.1);}}h2{{color:#c0392b;}}</style>
            </head><body><div class="box"><h2>Authorization Failed</h2>
            <p>{_h(error_description or error)}</p>
            <p><a href="/#connections" style="color:#0f3460;">Back to FreeHand</a></p>
            </div></body></html>""",
            status_code=400,
        )

    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing code or state parameter")

    settings = _load_oauth_settings()
    pending = settings.get("oauth", {}).get("pending_states", {})

    # C3 fix: sweep stale entries before lookup. If sweep mutated settings,
    # persist and reload pending so the lookup below sees the cleaned dict.
    if _sweep_stale_pending_states(settings):
        _save_oauth_settings(settings)
        pending = settings.get("oauth", {}).get("pending_states", {})

    # The state param Google sends back is the JSON object we constructed
    # in the authorize handler. Parse it to recover the inner token, then
    # look up by the inner token (which is how pending_states is keyed).
    inner_state = None
    try:
        parsed_state = json.loads(state) if state else {}
        inner_state = parsed_state.get("state") if isinstance(parsed_state, dict) else None
    except (json.JSONDecodeError, TypeError):
        # Fallback: maybe it's a bare token (older format)
        inner_state = state or None

    pending_state = pending.get(inner_state) if inner_state else None
    if not pending_state:
        raise HTTPException(status_code=400, detail="Invalid or expired state parameter")

    # C3 fix: enforce TTL on the looked-up state even if sweep missed it
    # (e.g. clock skew between sweep and lookup). Reject states older than
    # the TTL — they shouldn't be honoured.
    created = _parse_iso(pending_state.get("created_at", ""))
    if created is not None:
        age = (datetime.now(timezone.utc) - created).total_seconds()
        if age > PENDING_STATE_TTL_SECONDS:
            # Drop and reject. The entry is kept under the inner state, not
            # the whole state parameter (which is JSON).
            pending.pop(inner_state, None)
            _save_oauth_settings(settings)
            raise HTTPException(status_code=400, detail="State parameter expired")

    service_from_state = pending_state.get("service")
    label = pending_state.get("label", "default")

    if service_from_state != service:
        raise HTTPException(status_code=400, detail="Service mismatch in state parameter")

    redirect_uri = _get_redirect_uri(service, request)

    connector = get_connector(service)
    if not connector:
        raise HTTPException(status_code=501, detail=f"Connector not implemented: {service}")

    try:
        token_data = await connector.handle_callback(code, state, redirect_uri)
    except Exception as e:
        msg = connector.parse_error(400, {"error": str(e)}) if hasattr(connector, "parse_error") else str(e)
        return HTMLResponse(
            f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Auth Error</title>
            <style>body{{font-family:sans-serif;padding:2rem;background:#f5f5f5;}}
            .box{{background:#fff;border-radius:8px;padding:2rem;max-width:500px;margin:0 auto;
            box-shadow:0 1px 3px rgba(0,0,0,0.1);}}h2{{color:#c0392b;}}</style>
            </head><body><div class="box"><h2>Connection Failed</h2>
            <p>{_h(msg)}</p>
            <p><a href="/#connections" style="color:#0f3460;">Back to FreeHand</a></p>
            </div></body></html>""",
            status_code=400,
        )

    scopes = connector.scopes_read + connector.scopes_write
    conn_id = save_connection(service, label, token_data, scopes)

    settings = _load_oauth_settings()
    if "oauth" in settings and "pending_states" in settings["oauth"]:
        # Pop by inner_state (the dict key), not the JSON state param
        if inner_state:
            settings["oauth"]["pending_states"].pop(inner_state, None)
        _save_oauth_settings(settings)

    return HTMLResponse(
        f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Connected!</title>
        <style>body{{font-family:sans-serif;padding:2rem;background:#f5f5f5;}}
        .box{{background:#fff;border-radius:8px;padding:2rem;max-width:500px;margin:0 auto;
        box-shadow:0 1px 3px rgba(0,0,0,0.1);}}h2{{color:#1a8c4a;}}</style>
        </head><body><div class="box"><h2>Connected!</h2>
        <p>You have successfully connected your {_h(connector.name)} account.</p>
        <p>Label: <strong>{_h(label)}</strong></p>
        <p><a href="/#connections" style="color:#0f3460;">Back to FreeHand</a></p>
        </div><script>{_CLOSE_SOON}</script>
        </body></html>""",
        status_code=200,
    )


def _find_oc_account(service: str, label: str):
    from core.oauth import open_connector as _oc
    for account in _oc.list_accounts():
        if account["service"] == service and account["label"] == label:
            return account
    return None


@router.post("/{service}/disconnect")
async def disconnect(service: str, label: str = "default"):
    if service not in ALLOWED_SERVICES:
        # OpenConnector accounts (Gmail, Outlook, Zoom, ...).
        from core.oauth import open_connector as _oc
        if (await asyncio.to_thread(_find_oc_account, service, label)
                and await asyncio.to_thread(_oc.disconnect_account, service, label)):
            from core import accounts
            accounts.forget(service, label)
            return {"status": "disconnected", "service": service, "label": label,
                    "backend": "open_connector"}
        raise HTTPException(status_code=404, detail=f"No connection found: {service} ({label})")

    import importlib
    _composio = importlib.import_module("core.oauth.composio")
    composio_account = _composio.get_account(service, label)
    if composio_account:
        try:
            await _composio.delete_connected_account(composio_account["connected_account_id"])
        except _composio.ComposioError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        _composio.remove_account(service, label)
        from core import accounts
        accounts.forget(service, label)
        return {"status": "disconnected", "service": service, "label": label, "backend": "composio"}

    deleted = delete_connection(service, label)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"No connection found: {service} ({label})")
    from core import accounts
    accounts.forget(service, label)
    return {"status": "disconnected", "service": service, "label": label}


@router.post("/{service}/test")
async def test_connection(service: str, label: str = "default"):
    if service not in ALLOWED_SERVICES:
        # OpenConnector checks an account when it is connected and renews
        # its sign-in itself; here we confirm OC still has it.
        if await asyncio.to_thread(_find_oc_account, service, label):
            return {"service": service, "label": label, "valid": True, "backend": "open_connector"}
        raise HTTPException(status_code=404, detail=f"Not connected: {service} ({label})")
    import importlib
    _composio = importlib.import_module("core.oauth.composio")
    composio_account = _composio.get_account(service, label)
    if composio_account:
        try:
            remote = await _composio.get_connected_account(composio_account["connected_account_id"])
            remote_data = remote.get("data", {})
            if not isinstance(remote_data, dict):
                remote_data = {}
            remote_status = remote.get("status") or remote_data.get("status", "")
            valid = remote_status.upper() in ("ACTIVE", "CONNECTED", "ENABLED")
            return {"service": service, "label": label, "valid": valid, "backend": "composio"}
        except _composio.ComposioError as exc:
            return {"service": service, "label": label, "valid": False, "backend": "composio", "error": str(exc)}

    conn = get_connection(service, label)
    if not conn:
        raise HTTPException(status_code=404, detail=f"Not connected: {service} ({label})")

    connector = get_connector(service)
    if not connector:
        raise HTTPException(status_code=501, detail=f"Connector not implemented: {service}")

    try:
        # The connectors' test() is async; without await the answer was a
        # coroutine, never True or False.
        import inspect
        valid = connector.test(conn["token_data"])
        if inspect.isawaitable(valid):
            valid = await valid
        return {"service": service, "label": label, "valid": bool(valid)}
    except Exception as e:
        return {"service": service, "label": label, "valid": False, "error": str(e)}


@router.get("/{service}/status")
async def get_service_status(service: str, label: str = "default"):
    """Return detailed connection status for display in the UI."""
    if service not in ALLOWED_SERVICES:
        raise HTTPException(status_code=404, detail=f"Unknown service: {service}")
    from core.oauth.manager import get_connection_status
    return get_connection_status(service, label)


@router.get("/{service}/settings")
async def get_service_settings(service: str):
    if service not in ALLOWED_SERVICES:
        raise HTTPException(status_code=404, detail=f"Unknown service: {service}")
    settings = _load_oauth_settings()
    oauth = settings.get("oauth", {})
    providers = oauth.get("providers", {})
    if service == "meta":
        result = {
            "facebook": providers.get("facebook", {}),
            "instagram": providers.get("instagram", {}),
        }
    else:
        result = providers.get(service, {})
    masked = {}
    for k, v in result.items():
        if isinstance(v, str) and len(v) > 8 and any(s in k.lower() for s in ("secret", "key", "token")):
            masked[k] = v[:4] + "..." + v[-4:]
        else:
            masked[k] = v
    return {"service": service, "settings": masked}
