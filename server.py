import json
import os
import secrets as _secrets
import sqlite3
import re
import asyncio
import sys
from contextlib import contextmanager
from pathlib import Path

# On Windows, output sent to a file or a service log is often not UTF-8, so
# printing a name like "Zoë" (or an arrow) failed the request doing it. The
# first start failed that way. Never let a character stop FreeHand.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError, OSError):
        pass
from datetime import datetime, timezone
from typing import Optional
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Depends, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
import sys
from importlib import resources as importlib_resources

sys.path.insert(0, str(Path(__file__).parent))
# A backup waiting to be put back goes in now, before anything reads the vault.
from core import backups as _backups
_backups.finish_restore()
from core.database import init_db, DB_PATH  # DB_PATH is the canonical path from core.database (vault/agent.db)
from core.memory import sync_vault_to_sqlite, search_memory
from core.scheduler import get_scheduler, process_scribble, create_task as create_scheduled_task
from core.security import (
    get_current_tier,
    set_tier,
    intercept_action,
    get_pending_approvals,
    handle_approval,
    clear_pending_approvals,
    re_execute_approval,
    subscribe as _sse_subscribe,
    unsubscribe as _sse_unsubscribe,
)
from core.gateway import (
    handle_telegram_webhook,
    handle_slack_webhook,
    handle_whatsapp_message,
    handle_whatsapp_pair,
    get_gateway_status,
    update_gateway_settings,
)
from core.agents import (
    detect_agents,
    detect_agent,
    summarize_agents,
    import_hermes,
    import_openclaw,
    import_generic,
    record_import,
    list_imports,
    list_imported_sources,
    remove_import,
    get_import_status,
)
from core.tools.office import (
    read_docx,
    write_docx,
    read_xlsx,
    write_xlsx,
    read_pptx,
    write_pptx,
)
from core.tools.browser import (
    get_axtree,
    extract_text,
    click,
    fill,
    navigate,
    screenshot,
)
from core.oauth import router as oauth_router
from core.oauth import broker as oauth_broker
from core import mcp_server as mcp_router_mod

# R17-P1: read the version from the installed package metadata instead of
# hardcoding it — the hardcoded "0.1.x" here drifted from pyproject.toml
# (which said 0.1.8 while this file said 0.1.0). When the package isn't
# installed (bare test runs), fall back rather than crash.
from importlib.metadata import PackageNotFoundError, version as _pkg_version
try:
    APP_VERSION = _pkg_version("freehand-agent")
except PackageNotFoundError:
    APP_VERSION = "0.1.0"

# The pages that list every address FreeHand answers at (/docs, /redoc,
# /openapi.json) needed no key, so anyone who could reach FreeHand could
# read them. They're off unless someone working on FreeHand asks for them
# with FREEHAND_API_DOCS=1.
_API_DOCS = os.environ.get("FREEHAND_API_DOCS", "").strip().lower() in ("1", "true", "yes", "on")

app = FastAPI(
    title="FreeHand API",
    description="Local AI agent system with Tailscale network access",
    version=APP_VERSION,
    docs_url="/docs" if _API_DOCS else None,
    redoc_url="/redoc" if _API_DOCS else None,
    openapi_url="/openapi.json" if _API_DOCS else None,
)

# DB_PATH is imported from core.database (canonical vault/agent.db path)
VAULT_DIR = Path(__file__).parent / "vault"
SCRIBBLE_PATH = VAULT_DIR / "00_Scribble.md"
# Module-level so tests can monkeypatch it; the /api/settings handlers use it.
VAULT_SETTINGS_PATH = VAULT_DIR / "settings.json"

# N9 fix: request body size limit middleware.
# Without a cap, anyone with X-API-Key can POST a 100MB body to
# /api/tools/browser/fill and force the server to spend time parsing
# huge inputs (or OOM). 1MB is plenty for any current FreeHand endpoint;
# tune via settings["max_request_body_bytes"] if needed.
DEFAULT_MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB


def _get_max_body_bytes() -> int:
    """Read the operator-configurable body size cap from settings.json."""
    try:
        with open(Path(__file__).parent / "vault" / "settings.json") as f:
            settings = json.load(f)
        return int(settings.get("max_request_body_bytes", DEFAULT_MAX_BODY_BYTES))
    except Exception:
        return DEFAULT_MAX_BODY_BYTES


# Chat webhooks: authenticated by their own secret or signature (see each
# handler), never by X-API-Key. Nothing else under /api/gateway/ is exempt.
CHAT_WEBHOOK_PATHS = frozenset({
    "/api/gateway/telegram",
    "/api/gateway/slack",
    "/api/gateway/whatsapp",
})


class KeepTheWorkbenchOut:
    """FreeHand shares a private network with the workbench so it can send
    it requests, but nothing in the workbench may call FreeHand back: not
    its pages, its API or its websockets (docs/design/coding.md, stage 4).
    Any request from the workbench's own address, or its internet gate's,
    is turned away. The workbench has no Linux powers to fake its address."""

    REFRESH_SECONDS = 60

    def __init__(self, app):
        self.app = app
        self._addresses: frozenset = frozenset()
        self._checked = 0.0

    async def _blocked(self) -> frozenset:
        import time
        if time.monotonic() - self._checked > self.REFRESH_SECONDS:
            self._checked = time.monotonic()
            self._addresses = await asyncio.get_running_loop().run_in_executor(None, self._look_up)
        return self._addresses

    @staticmethod
    def _look_up() -> frozenset:
        import os
        import socket
        from urllib.parse import urlsplit
        found = set()
        for name in ("FREEHAND_WORKBENCH_URL", "FREEHAND_WORKBENCH_GATE"):
            host = urlsplit(os.environ.get(name, "")).hostname
            if not host or host in ("localhost", "127.0.0.1", "::1"):
                continue
            try:
                found |= {info[4][0] for info in socket.getaddrinfo(host, None)}
            except OSError:
                pass
        return frozenset(found)

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and scope.get("client"):
            if scope["client"][0] in await self._blocked():
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await send({"type": "http.response.start", "status": 403,
                                "headers": [(b"content-type", b"text/plain")]})
                    await send({"type": "http.response.body", "body": b"Not from the workbench.\n"})
                return
        await self.app(scope, receive, send)


app.add_middleware(KeepTheWorkbenchOut)


@app.middleware("http")
async def limit_request_body(request: Request, call_next):
    """Reject requests whose Content-Length exceeds the cap."""
    # On a hosted FreeHand strangers get this far, and a body that doesn't
    # say how long it is could go on for ever. Browsers, chat apps and the
    # Helper all say.
    if "transfer-encoding" in request.headers and "content-length" not in request.headers:
        from core import visitors
        if visitors.proxy_name():
            return JSONResponse({"detail": "Say how long the request is (Content-Length)."}, status_code=411)

    # Allow gateway webhooks (they may carry Slack/Telegram payloads —
    # typically small but we want to be permissive here so callbacks work).
    if request.url.path in CHAT_WEBHOOK_PATHS:
        return await call_next(request)

    # Health/static: no body expected.
    if request.url.path in ("/", "/health"):
        return await call_next(request)

    cap = _get_max_body_bytes()
    if request.url.path == "/api/voice/transcribe":
        # Recordings from the console's Speak button (key-protected).
        cap = max(cap, 25 * 1024 * 1024)
    if request.url.path == "/api/imports/chat-export":
        # A ChatGPT or Claude export (key-protected): big when it has pictures.
        from core.chat_import import MAX_UPLOAD
        cap = max(cap, MAX_UPLOAD)
    if request.url.path == "/api/backups/upload":
        cap = max(cap, _backups.MAX_UPLOAD)
    cl = request.headers.get("content-length")
    if cl is not None:
        try:
            if int(cl) > cap:
                return JSONResponse(
                    {"error": f"Request body too large (>{cap} bytes). Increase settings.max_request_body_bytes or shrink payload."},
                    status_code=413,
                )
        except ValueError:
            pass

    return await call_next(request)


# ── API-key auth (N1 fix) ─────────────────────────────────────────────
# Every /api/* and /api/tools/* endpoint requires an X-API-Key header
# matching settings["api_key"]. On first run, an api_key is generated
# and persisted to vault/settings.json; the user is told via stderr.
#
# Exceptions (no auth required):
#   GET  /                          - serves the static web UI
#   GET  /health                    - liveness probe
#   POST /api/gateway/telegram      - webhook secret header + allow_from
#   POST /api/gateway/slack         - HMAC signature + allow_from
#   POST /api/gateway/whatsapp      - bridge-secret header + allow_from
#
# This is "single shared secret" auth — sufficient for a local-first
# single-user agent. NOT suitable for multi-user or public exposure.

def _load_settings_for_auth() -> dict:
    settings_path = VAULT_DIR / "settings.json"
    if settings_path.exists():
        try:
            return json.loads(settings_path.read_text())
        except Exception:
            pass
    return {}


def _save_settings_for_auth(data: dict) -> None:
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    (VAULT_DIR / "settings.json").write_text(json.dumps(data))


def get_or_create_api_key() -> str:
    """Return the current API key, generating one if missing."""
    settings = _load_settings_for_auth()
    key = settings.get("api_key", "").strip()
    if not key:
        # 32-byte URL-safe token; ~43 chars. Compared in constant time below.
        key = _secrets.token_urlsafe(32)
        settings["api_key"] = key
        _save_settings_for_auth(settings)
        print(
            "[FreeHand] Generated new api_key (in vault/settings.json, under api_key).\n"
            "           Pass it as `X-API-Key: <key>` header on all /api/* requests.\n"
            "           Read it: cat vault/settings.json | jq -r .api_key"
        )
    return key


# What a signed-in member may use in the console: their own chat, jobs,
# approvals, messages, memories and scribble pad. Everything else (the AI
# model, settings, the security level, connections, team members, the
# Helper...) is the owner's, and a member gets "only the owner can do
# this". A list of what's allowed, so a new screen is the owner's until
# someone decides otherwise (docs/design/people.md, "Who can do what").
MEMBER_ROUTES = frozenset({
    ("POST", "/api/agent/command"), ("GET", "/api/agent/progress/{run_id}"),
    ("POST", "/api/agent/progress/{run_id}/stop"),
    # Their own workbench folder (core/tools/workbench.py); people only ever
    # see their own projects there.
    ("GET", "/api/workbench/projects"), ("GET", "/api/workbench/project"),
    ("GET", "/api/workbench/changes"), ("POST", "/api/workbench/go-back"),
    ("GET", "/api/workbench/link"),
    ("GET", "/api/workbench/github"), ("POST", "/api/workbench/github"), ("DELETE", "/api/workbench/github"),
    # Their own Buffer key, for comments on their own pages (core/comments.py).
    ("GET", "/api/comments/key"), ("POST", "/api/comments/key"), ("DELETE", "/api/comments/key"),
    ("GET", "/api/tasks"), ("POST", "/api/tasks"), ("GET", "/api/tasks/limits"),
    ("POST", "/api/tasks/{task_id}/pause"), ("DELETE", "/api/tasks/{task_id}"),
    ("GET", "/api/approvals"), ("POST", "/api/approvals/clear"),
    ("POST", "/api/approvals/{approval_id}/approve"), ("POST", "/api/approvals/{approval_id}/deny"),
    ("GET", "/api/notices"), ("POST", "/api/notices/seen"),
    ("GET", "/api/memory/status"), ("GET", "/api/memory/facts"), ("POST", "/api/memory/facts"),
    ("PUT", "/api/memory/facts/{memory_id}"), ("DELETE", "/api/memory/facts/{memory_id}"),
    ("GET", "/api/memory/search"), ("GET", "/api/memory/files"), ("GET", "/api/memory/file"),
    ("POST", "/api/memory/sync"),
    ("GET", "/api/scribble"), ("POST", "/api/scribble"), ("POST", "/api/sweep"),
    # Bringing in their own ChatGPT or Claude history (core/chat_import.py).
    ("POST", "/api/imports/chat-export"), ("POST", "/api/imports/memories-text"),
    ("GET", "/api/imports/chat-exports"), ("DELETE", "/api/imports/chat-exports/{source}"),
    # Their own accounts (core/accounts.py; _connections_auth checks
    # which account a Test or Disconnect is for).
    ("GET", "/api/integrations"), ("POST", "/api/connect-ticket"),
    ("POST", "/api/integrations/{service}/disconnect"), ("POST", "/api/integrations/{service}/test"),
    # Their own team members, and the ones shared with them (core/team.py).
    ("GET", "/api/team"), ("POST", "/api/team"), ("PUT", "/api/team/{member_id}"),
    ("POST", "/api/team/{member_id}/pause"), ("DELETE", "/api/team/{member_id}"),
    # Brush strokes they add for themselves, and sharing their own
    # (core/brush_strokes.py checks who may add what).
    ("GET", "/api/brush-strokes"), ("POST", "/api/brush-strokes/look"), ("POST", "/api/brush-strokes/add"),
    ("DELETE", "/api/brush-strokes/{added_id}"), ("GET", "/api/team/{member_id}/brush-stroke"),
    ("GET", "/api/brush-strokes/gallery"), ("GET", "/api/brush-strokes/active"),
    ("GET", "/api/security/tier"),
    ("GET", "/api/voice/status"), ("POST", "/api/voice/transcribe"),
    ("GET", "/api/camera/status"), ("POST", "/api/camera/look"), ("POST", "/api/camera/ask"),
    ("GET", "/api/me"), ("POST", "/api/sign-out"),
    # A parent's own children: what they chose to see (core/children.py).
    ("GET", "/api/children"),
    ("POST", "/api/timezone"),  # kept as theirs (see set_timezone)
    # Notifications on the device they're using (core/web_push.py).
    ("GET", "/api/push/key"), ("POST", "/api/push/subscribe"),
    ("POST", "/api/push/unsubscribe"), ("POST", "/api/push/test"),
    ("GET", "/api/push/choices"), ("POST", "/api/push/choices"),
})

SESSION_HEADER = "X-FreeHand-Session"


def _session_person(request: Request) -> Optional[str]:
    from core import sessions
    return sessions.person_for(request.headers.get(SESSION_HEADER, ""))


def _same_secret(provided: str, expected: str) -> bool:
    """Compare secrets in constant time. compare_digest refuses text that
    isn't plain ASCII with an error, and a header can carry accented
    letters, so both are compared as UTF-8 bytes: a wrong secret is a
    refusal, never a server error."""
    return _secrets.compare_digest(str(provided).encode("utf-8"), str(expected).encode("utf-8"))


async def require_api_key(request: Request) -> None:
    """FastAPI dependency: enforce X-API-Key on protected endpoints.

    Also lets in someone signed in as a person (core/sessions.py, the
    X-FreeHand-Session header). The request then runs as them, so every
    list and every change is theirs; a member only reaches MEMBER_ROUTES.
    The API key is always the owner. A session wins over the key, so
    signing in as someone else on the owner's computer works.

    Accepts the API key via two header styles:
      - X-API-Key: <key>                      (FreeHand-native)
      - Authorization: Bearer <key>           (MCP-standard; what Codex,
                                              Claude Desktop, generic MCP
                                              SDKs send by default)

    Comparison is constant-time to avoid timing leaks.
    """
    # Allow health, root, and gateway webhooks (each has its own auth)
    path = request.url.path
    if path in ("/", "/health"):
        return
    if path in CHAT_WEBHOOK_PATHS:
        # Telegram/Slack/WhatsApp each have their own auth mechanism. Only
        # these exact paths: this used to skip every /api/gateway/* path,
        # so the gateway status, settings form and WhatsApp pairing needed
        # no key at all.
        return

    from core import people
    if request.headers.get(SESSION_HEADER):
        person = _session_person(request)
        if person is None:
            raise HTTPException(status_code=401, detail="Signed out: sign in again")
        if person != people.OWNER_ID:
            route = request.scope.get("route")
            if (request.method, getattr(route, "path", path)) not in MEMBER_ROUTES:
                raise HTTPException(status_code=403, detail="Only the owner can do this.")
        request.state.person = person
        people.set_current(person)  # for the rest of this request only
        return

    expected = get_or_create_api_key()

    # Try X-API-Key first, then Authorization: Bearer
    provided = request.headers.get("X-API-Key", "").strip()
    if not provided:
        auth = request.headers.get("Authorization", "").strip()
        if auth.lower().startswith("bearer "):
            provided = auth[7:].strip()

    if not provided or not _same_secret(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")
    request.state.person = people.OWNER_ID
    people.set_current(people.OWNER_ID)


def _request_person(request: Request) -> str:
    from core import people
    return getattr(request.state, "person", people.OWNER_ID)


# ── Signing in as a person (core/sessions.py) ────────────────────────
# These need no key: they're how someone without one gets in. Strangers
# can reach them (a hosted FreeHand, a shared Wi-Fi), so they tell them
# nothing: nobody is listed, and the answer is the same whoever's name was
# typed, whether or not there's such a person (core/sessions.py).

def _typed_name(body: dict) -> str:
    # "person" is what a page loaded before Dec 2026 still sends.
    body = body if isinstance(body, dict) else {}
    return str(body.get("name") or body.get("person") or "").strip()


async def _visitor_may_try(request: Request) -> str:
    """The visitor's address, or a refusal when they've tried too often
    (core/visitors.py; only on a hosted FreeHand)."""
    from core import visitors
    who = await visitors.visitor(request)
    if visitors.too_many(who):
        raise HTTPException(status_code=429, detail=visitors.TOO_MANY,
                            headers={"Retry-After": str(visitors.MINUTES * 60)})
    return who


@app.post("/api/sign-in/code")
async def sign_in_code(body: dict, request: Request, later: BackgroundTasks):
    from core import sessions, visitors
    who = await _visitor_may_try(request)
    name = _typed_name(body)
    if not name:
        raise HTTPException(status_code=400, detail="Type your name first.")
    visitors.count(who)  # every time, whoever was named
    # Sent after answering, so how long the answer takes says nothing either.
    later.add_task(sessions.ask_for_code, name)
    return {"message": sessions.asked()}


@app.post("/api/sign-in/check")
async def sign_in_check(body: dict, request: Request):
    from core import sessions, visitors
    who = await _visitor_may_try(request)
    result = sessions.sign_in_with_code(_typed_name(body), str((body or {}).get("code") or ""),
                                        sessions.device_name(request.headers.get("user-agent", "")))
    if result.get("error"):
        visitors.count(who)
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.post("/api/sign-in/link")
async def sign_in_link(body: dict, request: Request):
    from core import sessions, visitors
    who = await _visitor_may_try(request)
    result = sessions.use_link(str((body or {}).get("link") or ""),
                               sessions.device_name(request.headers.get("user-agent", "")))
    if result.get("error"):
        visitors.count(who)
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.post("/api/sign-out", dependencies=[Depends(require_api_key)])
async def sign_out(request: Request):
    from core import sessions
    sessions.end(request.headers.get(SESSION_HEADER, ""))
    return {"signed_out": True}


@app.get("/api/me", dependencies=[Depends(require_api_key)])
async def me(request: Request):
    """Who this console is signed in as."""
    from core import people
    pid = _request_person(request)
    person = people.get(pid) or {"id": pid, "name": pid, "role": "member"}
    from core import ai_use, children
    child = children.is_child(pid)
    return {"id": pid, "name": person["name"], "role": person["role"],
            "owner": pid == people.OWNER_ID, "session": bool(request.headers.get(SESSION_HEADER)),
            "ai_this_month": ai_use.used(pid)["runs"], "ai_per_month": ai_use.limit(pid),
            "child": child, "what_parents_see": children.what_parents_see(pid) if child else "",
            # A child's devices may have notifications only if a parent said so (the People page).
            "may_notify": children.rules(pid)["notifications"] if child else True}


# ── The People page (owner only: not in MEMBER_ROUTES) ───────────────

def _people_page() -> dict:
    from core import ai_use, brush_strokes, children, leaving, mail_out, newcomers, people, sessions, team
    s = people._settings()
    everyone = people.list_people(s)
    owner = everyone[0]
    return {
        "owner": {"id": owner["id"], "name": owner["name"], "email": owner.get("email", ""),
                  "name_given": bool((s.get("owner_name") or "").strip()),
                  "code_by": (sessions.CHANNEL_NAMES[w[0][0]] if (w := sessions.code_ways(people.OWNER_ID)) else None),
                  "ai_per_month": ai_use.limit(owner["id"], s),
                  "ai_this_month": ai_use.used(owner["id"])["runs"]},
        # Whether this FreeHand has a mailbox to send codes from (core/mail_out.py).
        "codes_by_email": mail_out.configured(),
        "people": [{"id": p["id"], "name": p["name"], "role": p["role"],
                    "telegram": p.get("telegram", []), "whatsapp": p.get("whatsapp", []),
                    "email": p.get("email", ""),
                    "ai_per_month": p.get("ai_per_month"), "ai_this_month": ai_use.used(p["id"])["runs"],
                    "timezone": people.timezone_of(p["id"], s),
                    **({"child": {**children.rules(p["id"], s), "messages_today": children.messages_today(p["id"]),
                                  "allowance_used": children.allowance_used(p["id"])}}
                       if p["role"] == children.ROLE else {})}
                   for p in everyone[1:]],
        "newcomers": newcomers.recent(),
        "unfinished": leaving.unfinished(s),
        "team_sharing_by_members": team.members_may_share(s),
        "brush_strokes_by_members": brush_strokes.members_may_add(s),
    }


def _child_rules(body: dict, person_id: str = "", already: bool = False):
    """A child's rules from the People page, checked; None for a member.
    Making someone a child needs the parent's consent ticked."""
    from core import children
    if body.get("role") != children.ROLE:
        return None
    if not already and body.get("consent") is not True:
        raise children.ChildError(
            "Tick that you're their parent or guardian, and that you've read what FreeHand says about children.")
    return children.clean_rules(body, person_id)


@app.get("/api/people", dependencies=[Depends(require_api_key)])
async def people_list():
    return _people_page()


@app.post("/api/people", dependencies=[Depends(require_api_key)])
async def people_add(body: dict):
    from core import newcomers, people
    from core import ai_use, children
    body = body or {}
    try:
        cap = ai_use.parse_limit(body.get("ai_per_month"))  # a mistake adds nobody
        child = _child_rules(body)
        person = people.add_person(body.get("name"), body.get("telegram") or [], body.get("whatsapp") or [],
                                   body.get("email"))
        if cap is not None:
            ai_use.set_limit(person["id"], cap)
        if child:
            children.save_rules(person["id"], child)
        person = people.get(person["id"])
    except (people.PeopleError, children.ChildError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    from core import number_check
    number_check.added(person["id"], person.get("whatsapp"))
    for channel in ("telegram", "whatsapp"):
        for value in person.get(channel, []):
            newcomers.forget(channel, people.identity(channel, value))
    return {"person": person, **_people_page()}


@app.put("/api/people/{person_id}", dependencies=[Depends(require_api_key)])
async def people_update(person_id: str, body: dict):
    from core import people
    body = body or {}
    from core import ai_use, children
    if person_id == people.OWNER_ID:
        # The owner's own name, email address and AI limit; nothing else of theirs is here.
        try:
            cap = ai_use.parse_limit(body.get("ai_per_month"))  # a mistake changes nothing
            person = people.update_owner(body.get("name"), body.get("email"))
            if "ai_per_month" in body:
                ai_use.set_limit(person_id, cap)
        except people.PeopleError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {"person": person, **_people_page()}
    try:
        known = people.get(person_id)
        child = _child_rules(body, person_id, known["role"] == children.ROLE if known else False)
        if "ai_per_month" in body and known is not None:
            ai_use.set_limit(person_id, body.get("ai_per_month"))
        person = people.update_person(person_id, body.get("name"), body.get("telegram"), body.get("whatsapp"),
                                      body.get("email"))
        if child:
            children.save_rules(person_id, child)
        elif body.get("role") == "member" and known and known["role"] == children.ROLE:
            children.make_member(person_id)
        person = people.get(person_id)
    except (people.PeopleError, children.ChildError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    from core import number_check
    number_check.added(person_id, person.get("whatsapp"))
    return {"person": person, **_people_page()}


@app.get("/api/number-checks", dependencies=[Depends(require_api_key)])
async def numbers_to_check():
    """WhatsApp numbers that wrote as someone FreeHand knows, and have to be
    checked first (core/number_check.py). The owner's only."""
    from core import number_check
    return {"numbers": await asyncio.to_thread(number_check.waiting)}


@app.post("/api/number-checks", dependencies=[Depends(require_api_key)])
async def number_checked(body: dict):
    """The owner says whether a number is that person's."""
    from core import number_check
    body = body or {}
    if not isinstance(body.get("theirs"), bool):
        raise HTTPException(status_code=400, detail="Say whether the number is theirs.")
    done = await number_check.decide(str(body.get("person") or ""), str(body.get("number") or ""), body["theirs"])
    return {"done": done, "numbers": await asyncio.to_thread(number_check.waiting)}


@app.get("/api/children", dependencies=[Depends(require_api_key)])
async def children_activity(request: Request):
    """The signed-in person's children (the owner: every child), and what
    their parents chose to see: the chats, a weekly summary, or alerts."""
    from core import children
    pid = _request_person(request)
    return {"children": [children.activity(c) for c in children.children_for(pid)
                         if children.parent_may_see(c, pid)]}


@app.get("/api/people/{person_id}/leaving", dependencies=[Depends(require_api_key)])
async def people_leaving(person_id: str):
    """What someone has, before the owner decides what to keep."""
    import asyncio
    from core import leaving, people
    person = people.get(person_id)
    if person is None or person_id == people.OWNER_ID:
        raise HTTPException(status_code=404, detail="There's nobody with that id on this FreeHand.")
    return {"name": person["name"], **(await asyncio.to_thread(leaving.what_they_have, person_id))}


@app.delete("/api/people/{person_id}", dependencies=[Depends(require_api_key)])
async def people_remove(person_id: str, body: Optional[dict] = None):
    """Remove someone, and keep or delete their things (core/leaving.py).
    Without choices: notes and jobs kept, memories deleted, their
    accounts disconnected."""
    from core import leaving, people
    body = body or {}

    def choice(name, default):
        value = body.get(name, default)
        return value if isinstance(value, bool) else default
    try:
        result = await leaving.remove(person_id,
                                      keep_files=choice("keep_files", True),
                                      keep_jobs=choice("keep_jobs", True),
                                      keep_memories=choice("keep_memories", False),
                                      disconnect_accounts=choice("disconnect_accounts", True),
                                      keep_projects=choice("keep_projects", True))
    except people.PeopleError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {**result, **_people_page()}


@app.post("/api/people/team-sharing", dependencies=[Depends(require_api_key)])
async def people_team_sharing(body: dict):
    """The owner lets members share their team members, or stops it.
    Stopping it hides members' shares at once; the owner's stay."""
    from core import agent_config, team
    s = agent_config._load_settings()
    s[team.MEMBERS_MAY_SHARE] = bool((body or {}).get("allowed"))
    agent_config._save_settings(s)
    return _people_page()


@app.post("/api/people/brush-strokes", dependencies=[Depends(require_api_key)])
async def people_brush_strokes(body: dict):
    """The owner lets members add brush strokes for themselves, or stops it.
    What they added already stays (they can remove it)."""
    from core import agent_config, brush_strokes
    s = agent_config._load_settings()
    s[brush_strokes.SETTING] = bool((body or {}).get("allowed"))
    agent_config._save_settings(s)
    return _people_page()


# ── Brush strokes (core/brush_strokes.py, docs/design/brush-strokes.md) ──

@app.get("/api/brush-strokes", dependencies=[Depends(require_api_key)])
async def brush_strokes_list(request: Request):
    from core import brush_strokes, people
    pid = _request_person(request)
    return {"added": brush_strokes.list_added(pid), "owner": pid == people.OWNER_ID,
            "may_add": brush_strokes.refusal("team_member", pid) is None,
            "why_not": brush_strokes.refusal("team_member", pid) or ""}


@app.get("/api/brush-strokes/gallery", dependencies=[Depends(require_api_key)])
async def brush_strokes_gallery(request: Request):
    """The gallery's brush strokes, each marked if this person added it."""
    from core import brush_strokes
    try:
        items = await asyncio.to_thread(brush_strokes.gallery)
    except brush_strokes.BrushStrokeError as e:
        raise HTTPException(status_code=502, detail=str(e))
    mine = {a["source"] for a in brush_strokes.list_added(_request_person(request))}
    return {"brush_strokes": [{**i, "added": i["link"] in mine} for i in items]}


@app.get("/api/brush-strokes/active", dependencies=[Depends(require_api_key)])
async def brush_strokes_active(request: Request):
    """The person's voice pack and look, for the page."""
    from core import brush_strokes
    return brush_strokes.active_for_page(_request_person(request))


@app.post("/api/brush-strokes/look", dependencies=[Depends(require_api_key)])
async def brush_strokes_look(body: dict):
    """Check a brush stroke (a GitHub link, or a downloaded file's text)
    without adding it: the card, the warnings, and a ticket to add it."""
    from core import brush_strokes
    body = body or {}
    try:
        if body.get("url"):
            url = str(body["url"]).strip()
            bundle = await asyncio.to_thread(brush_strokes.fetch, url)
            return brush_strokes.look(bundle, url)
        return brush_strokes.look(brush_strokes.from_upload(body.get("file") or ""), "a file you opened")
    except brush_strokes.BrushStrokeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/brush-strokes/add", dependencies=[Depends(require_api_key)])
async def brush_strokes_add(body: dict):
    from core import brush_strokes
    try:
        return brush_strokes.add((body or {}).get("ticket"))
    except brush_strokes.BrushStrokeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/brush-strokes/{added_id}", dependencies=[Depends(require_api_key)])
async def brush_strokes_remove(added_id: int):
    from core import brush_strokes
    try:
        return brush_strokes.remove(added_id)
    except brush_strokes.BrushStrokeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/team/{member_id}/brush-stroke", dependencies=[Depends(require_api_key)])
async def team_brush_stroke(member_id: str, made_by: str = ""):
    """One of the person's own team members as a brush stroke file to
    share: only its name, job, tools and instructions."""
    from fastapi.responses import Response
    from core import brush_strokes
    try:
        bundle = brush_strokes.export_team_member(member_id, made_by)
    except brush_strokes.BrushStrokeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return Response(content=json.dumps(bundle, indent=2, ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{brush_strokes.file_name(bundle)}"'})


@app.post("/api/people/{person_id}/finish", dependencies=[Depends(require_api_key)])
async def people_finish(person_id: str):
    """Try a leaver's memories again, after memory couldn't be reached."""
    from core import leaving, people
    try:
        result = await leaving.finish(person_id)
    except people.PeopleError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {**result, **_people_page()}


@app.post("/api/accounts/whose", dependencies=[Depends(require_api_key)])
async def accounts_whose(body: dict):
    """The owner says who may use a connected account: one person, or
    everyone ("shared"). Owner only: not in MEMBER_ROUTES."""
    from core import accounts
    body = body or {}
    try:
        whose = accounts.set_owner(str(body.get("account") or ""), str(body.get("whose") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"account": str(body.get("account")).lower(), "whose": whose}


@app.post("/api/people/{person_id}/sign-in-link", dependencies=[Depends(require_api_key)])
async def people_sign_in_link(person_id: str):
    """The owner makes a one-time sign-in link for someone."""
    from core import other_devices, sessions
    result = sessions.make_link(person_id)
    if result.get("error"):
        raise HTTPException(status_code=404, detail=result["error"])
    # The whole link, at the address other devices use: the console's own
    # address on this computer (localhost) means nothing to their device.
    address = other_devices.saved_address()
    if address:
        result["url"] = address + result["link"]
    return result


@app.post("/api/people/{person_id}/sign-out", dependencies=[Depends(require_api_key)])
async def people_sign_out(person_id: str):
    """The owner signs someone out on every device."""
    from core import sessions
    return {"signed_out": sessions.end_all(person_id)}


# ── Phones and other devices (core/other_devices.py; owner only) ─────

def _console_port(request: Request) -> int:
    """The port FreeHand answers on, on its own computer. `freehand start`
    says (FREEHAND_PORT). Otherwise the one in the page's address, which
    is missing when the page came through Tailscale or a hosted address."""
    import os as _os
    from core import other_devices
    told = _os.environ.get("FREEHAND_PORT", "").strip()
    if told.isdigit() and 0 < int(told) < 65536:
        return int(told)
    return request.url.port or other_devices.DEFAULT_PORT


@app.get("/api/other-devices", dependencies=[Depends(require_api_key)])
async def other_devices_page(request: Request):
    """The address other devices use, what FreeHand can suggest, and
    every device that's signed in."""
    from core import other_devices
    data = await asyncio.to_thread(other_devices.page, _console_port(request))
    here = request.headers.get(SESSION_HEADER, "")
    if here:
        from core import sessions
        mine = {d["id"] for d in sessions.devices(_request_person(request), here) if d["this_one"]}
        for device in data["devices"]:
            device["this_one"] = device["id"] in mine
    return data


@app.post("/api/other-devices/address", dependencies=[Depends(require_api_key)])
async def other_devices_address(body: dict, request: Request):
    from core import other_devices
    try:
        other_devices.save_address(str((body or {}).get("address") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await other_devices_page(request)


@app.post("/api/other-devices/link", dependencies=[Depends(require_api_key)])
async def other_devices_link(body: dict):
    """A one-time link that signs the owner in on another device, with its
    QR code; sent to their own chat as well when asked ("send": true)."""
    from core import other_devices, people
    result = other_devices.link(people.OWNER_ID)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    if (body or {}).get("send"):
        result["sent_to"] = await other_devices.send_link(people.OWNER_ID, result["url"])
    return result


@app.delete("/api/other-devices/{person_id}/{device_id}", dependencies=[Depends(require_api_key)])
async def other_devices_sign_out(person_id: str, device_id: str):
    """The owner signs one device out."""
    from core import sessions
    if not sessions.end_device(person_id, device_id):
        raise HTTPException(status_code=404, detail="That device is already signed out.")
    return {"signed_out": True}


# ── Notifications on this device (core/web_push.py) ──────────────────
# Anyone signed in may switch them on for the device they're using. They're
# that person's, tied to that sign-in, and say nothing private.

def _push_session(request: Request) -> str:
    from core import sessions
    token = request.headers.get(SESSION_HEADER, "")
    return sessions.name_of(token) if token else ""


@app.get("/api/push/key", dependencies=[Depends(require_api_key)])
async def push_key():
    """What a browser needs to switch notifications on for this FreeHand."""
    from core import web_push
    return {"key": web_push.public_key()}


@app.post("/api/push/subscribe", dependencies=[Depends(require_api_key)])
async def push_subscribe(body: dict, request: Request):
    """Switch notifications on for this device, or say it's still on (the
    page does that each time it opens, so they carry on after signing in again)."""
    from core import children, sessions, web_push
    person = _request_person(request)
    if children.is_child(person) and not children.rules(person)["notifications"]:
        # It tells Google or Apple that this device uses FreeHand, so a
        # parent decides (the People page).
        raise HTTPException(status_code=400, detail="A parent hasn't allowed notifications for your sign-in. Ask them.")
    try:
        web_push.subscribe(_request_person(request), (body or {}).get("subscription"),
                           session=_push_session(request),
                           device=sessions.device_name(request.headers.get("user-agent", "")))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"on": True}


@app.post("/api/push/unsubscribe", dependencies=[Depends(require_api_key)])
async def push_unsubscribe(body: dict, request: Request):
    from core import web_push
    web_push.unsubscribe(_request_person(request), str((body or {}).get("endpoint") or ""))
    return {"on": False}


@app.get("/api/push/choices", dependencies=[Depends(require_api_key)])
async def push_choices(request: Request):
    """What this person can be notified about, and whether they want each."""
    from core import web_push
    return {"kinds": web_push.choices(_request_person(request))}


@app.post("/api/push/choices", dependencies=[Depends(require_api_key)])
async def push_choose(body: dict, request: Request):
    """Switch one kind of notification on or off, on all this person's devices."""
    from core import web_push
    body = body or {}
    try:
        web_push.choose(_request_person(request), str(body.get("kind") or ""), body.get("on") is True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"kinds": web_push.choices(_request_person(request))}


@app.post("/api/push/test", dependencies=[Depends(require_api_key)])
async def push_test(request: Request):
    """Send this person a notification now, so they can see (or hear) that it works."""
    from core import web_push
    result = await asyncio.to_thread(
        web_push.send, _request_person(request), "FreeHand can notify this device",
        "This is what it looks like when FreeHand needs you.", "/", "freehand-test")
    return result

# ── The memory service's AI model, through FreeHand ───────────────────
# Hindsight needs an AI model to pick facts out of conversations. Rather
# than asking people to set a model up twice, Hindsight (in compose) calls
# this OpenAI-compatible endpoint, and FreeHand passes the request on to
# whatever model is set up in FreeHand - so changing the model in Settings
# changes it for memory too. Guarded by FREEHAND_LLM_PROXY_TOKEN (shared
# with Hindsight through .env); without that token the endpoint is off.

def _llm_proxy_allowed(request: Request) -> bool:
    import os as _os
    expected = _os.environ.get("FREEHAND_LLM_PROXY_TOKEN", "").strip()
    auth = request.headers.get("authorization", "").strip()
    provided = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    return bool(expected) and bool(provided) and _same_secret(provided, expected)


@app.get("/internal/llm/v1/models")
async def llm_proxy_models(request: Request):
    if not _llm_proxy_allowed(request):
        raise HTTPException(status_code=401, detail="Invalid or missing token")
    from core.agent_config import get_llm_config
    model = get_llm_config().get("model", "")
    return {"object": "list", "data": [{"id": model, "object": "model", "owned_by": "freehand"}]}


@app.post("/internal/llm/v1/chat/completions")
async def llm_proxy_chat(request: Request):
    import aiohttp
    from fastapi.responses import Response, StreamingResponse
    from core import llm_providers
    from core.agent_config import get_llm_chain, resolve_llm_endpoint

    if not _llm_proxy_allowed(request):
        raise HTTPException(status_code=401, detail="Invalid or missing token")
    chain = get_llm_chain()
    if not chain:
        raise HTTPException(status_code=503, detail="No AI model is set up in FreeHand yet (the AI model page).")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Body must be JSON")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    config = chain[0]
    body["model"] = config.get("model") or body.get("model", "")
    base_url, headers = resolve_llm_endpoint(config)
    url = f"{base_url}/chat/completions"
    timeout = aiohttp.ClientTimeout(total=300)

    if not body.get("stream"):
        # The main model, then the backups, like FreeHand's own replies.
        last_status, last_content, last_type = 502, b'{"error": "No AI model answered"}', "application/json"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as session:
            for cfg in chain:
                attempt = {**body, "model": cfg.get("model") or body.get("model", "")}
                if llm_providers.omit_temperature(cfg.get("provider", ""), cfg.get("base_url", "")):
                    attempt.pop("temperature", None)
                cfg_base, cfg_headers = resolve_llm_endpoint(cfg)
                try:
                    async with session.post(f"{cfg_base}/chat/completions", json=attempt, headers=cfg_headers) as upstream:
                        last_status = upstream.status
                        last_content = await upstream.read()
                        last_type = upstream.headers.get("Content-Type", "application/json")
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    last_status, last_content = 502, b'{"error": "Couldn\'t reach the AI model"}'
                    continue
                if last_status == 200:
                    break
                if 400 <= last_status < 500 and last_status not in (401, 402, 403, 404, 408, 429):
                    break  # the request itself was refused; another model won't help
        return Response(content=last_content, status_code=last_status, media_type=last_type)

    if body.get("stream"):
        session = aiohttp.ClientSession(timeout=timeout)
        upstream = await session.post(url, json=body, headers=headers)

        async def relay():
            try:
                async for chunk in upstream.content.iter_any():
                    yield chunk
            finally:
                upstream.release()
                await session.close()

        # Streams can't switch models halfway, so they use the main model.
        return StreamingResponse(relay(), status_code=upstream.status,
                                 media_type=upstream.headers.get("Content-Type", "text/event-stream"))


# ── Voice (core/voice.py): speech to text on this computer ────────────

@app.get("/api/voice/status", dependencies=[Depends(require_api_key)])
async def voice_status():
    from core import voice
    return {"available": voice.available()}


@app.post("/api/voice/transcribe", dependencies=[Depends(require_api_key)])
async def voice_transcribe(request: Request):
    """The console's Speak button sends its recording here (raw audio body,
    e.g. audio/webm from the browser) and gets the words back."""
    from core import voice
    data = await request.body()
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    suffix = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".mp4",
              "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav"}.get(ctype, ".webm")
    result = await asyncio.to_thread(voice.transcribe, data, suffix)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# ── The camera coach (core/camera_coach.py): on this computer ─────────

@app.get("/api/camera/status", dependencies=[Depends(require_api_key)])
async def camera_status():
    from core import camera_coach
    return {"available": camera_coach.available()}


async def _camera_body(request: Request, limit: int) -> bytes:
    """The request body, refused once it's bigger than the limit, so a
    huge upload is never read whole into memory."""
    try:
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(status_code=413, detail="The picture is too big.")
    except ValueError:
        raise HTTPException(status_code=400, detail="That picture couldn't be read.")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise HTTPException(status_code=413, detail="The picture is too big.")
    return bytes(data)


async def _camera_json(request: Request, pictures: int = 1) -> dict:
    """A JSON body with base64 pictures (a third bigger than the pictures)."""
    import json
    from core import camera_coach
    data = await _camera_body(request, pictures * (camera_coach.MAX_PHOTO_BYTES * 4 // 3) + 65536)
    try:
        body = json.loads(data or b"{}")
    except ValueError:
        raise HTTPException(status_code=400, detail="That picture couldn't be read.")
    return body if isinstance(body, dict) else {}


@app.post("/api/camera/look", dependencies=[Depends(require_api_key)])
async def camera_look(request: Request):
    """The console's camera coach sends a still from the webcam here (raw
    JPEG body) and gets back one short direction. Nothing is kept."""
    from core import camera_coach
    data = await _camera_body(request, camera_coach.MAX_IMAGE_BYTES)
    mode = "object" if request.query_params.get("mode") == "object" else "me"
    result = await asyncio.to_thread(camera_coach.look, data, mode)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.post("/api/camera/ask", dependencies=[Depends(require_api_key)])
async def camera_ask(request: Request):
    """Ask the AI model about one still from the camera, only when the
    person asks ("what's behind me?"). JSON: {"image": base64 JPEG,
    "question": "..."}. The picture isn't kept."""
    import base64
    import binascii
    from core import camera_coach
    body = await _camera_json(request)
    try:
        image = base64.b64decode(str(body.get("image") or ""), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="That picture couldn't be read.")
    result = await camera_coach.ask(image, str(body.get("question") or ""))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return {"answer": result["answer"], "over_limit": bool(result.get("over_limit"))}


def _camera_image(value) -> bytes:
    import base64
    import binascii
    try:
        return base64.b64decode(str(value or ""), validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="That picture couldn't be read.")


@app.post("/api/camera/check-object", dependencies=[Depends(require_api_key)])
async def camera_check_object(request: Request):
    """Taking a photo of something: is it ready? Only while the person has
    asked FreeHand to guide them. JSON: {"image", "what"}."""
    from core import camera_coach
    body = await _camera_json(request)
    result = await camera_coach.check_object(_camera_image(body.get("image")), str(body.get("what") or ""))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.post("/api/camera/photo/pick", dependencies=[Depends(require_api_key)])
async def camera_photo_pick(request: Request):
    """A few shots of the same photo: which is sharpest, and what's in it.
    JSON: {"images": [base64 JPEG, ...], "what"}. Nothing is kept."""
    from core import camera_coach
    body = await _camera_json(request, pictures=5)
    images = [_camera_image(i) for i in (body.get("images") or [])[:5]]
    if not images:
        raise HTTPException(status_code=400, detail="No photo came from the camera.")
    best = await asyncio.to_thread(camera_coach.sharpest, images)
    if best < 0:
        raise HTTPException(status_code=400, detail="That photo couldn't be read.")
    said = await camera_coach.describe_photo(images[best], str(body.get("what") or ""))
    return {"best": best, "description": said.get("description", ""), "alt": said.get("alt", ""),
            "error": said.get("error", "")}


@app.post("/api/camera/photo/save", dependencies=[Depends(require_api_key)])
async def camera_photo_save(request: Request):
    """Keep the photo: saved in the work folder's Photos folder, with its
    alt text. JSON: {"image", "name", "alt"}."""
    from core import camera_coach
    body = await _camera_json(request)
    result = await asyncio.to_thread(camera_coach.save_photo, _camera_image(body.get("image")),
                                     str(body.get("name") or ""), str(body.get("alt") or ""))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# ── Easier AI model setup (core/llm_providers.py) ─────────────────────

@app.get("/api/llm/providers", dependencies=[Depends(require_api_key)])
async def llm_providers_list():
    from core import llm_providers
    from core.agent_config import get_llm_config
    cfg = get_llm_config()
    return {
        "providers": llm_providers.public_list(),
        "current": llm_providers.identify(cfg.get("provider", ""), cfg.get("base_url", "")),
    }


@app.post("/api/llm/detect", dependencies=[Depends(require_api_key)])
async def llm_detect(request: Request):
    """Which service is this key for, and which models does it offer?"""
    from core import llm_providers
    body = await request.json() or {}
    return await asyncio.to_thread(
        llm_providers.detect, str(body.get("api_key", "")), str(body.get("provider", "")))


@app.post("/api/llm/models", dependencies=[Depends(require_api_key)])
async def llm_models(request: Request):
    from core import llm_providers
    from core.agent_config import get_llm_config
    body = await request.json() or {}
    provider, base_url = str(body.get("provider", "")), str(body.get("base_url", ""))
    key = str(body.get("api_key", ""))
    if not key:
        # The page doesn't have to resend a saved key - but only the key
        # saved for THIS service. (It used to send the main model's key to
        # whichever service was chosen.)
        main = get_llm_config()
        same = (llm_providers.identify(main.get("provider", ""), main.get("base_url", ""))
                == llm_providers.identify(provider, base_url)
                and llm_providers.base_url_for(main.get("provider", ""), main.get("base_url", ""))
                == llm_providers.base_url_for(provider, base_url))
        key = main.get("api_key", "") if same else ""
    models, problem = await asyncio.to_thread(llm_providers.list_models, provider, key, base_url)
    return {"models": models or [], "error": problem}


@app.get("/api/ollama/status", dependencies=[Depends(require_api_key)])
async def ollama_status():
    """Models on this computer: is Ollama running, what's downloaded, and
    what fits this computer (core/ollama_manager.py)."""
    from core import ollama_manager
    return await asyncio.to_thread(ollama_manager.status)


@app.post("/api/ollama/pull", dependencies=[Depends(require_api_key)])
async def ollama_pull(request: Request):
    from core import ollama_manager
    body = await request.json() or {}
    return ollama_manager.start_pull(str(body.get("model", "")))


@app.get("/api/ollama/pull", dependencies=[Depends(require_api_key)])
async def ollama_pull_progress():
    from core import ollama_manager
    return ollama_manager.pull_status()


@app.post("/api/ollama/use", dependencies=[Depends(require_api_key)])
async def ollama_use(request: Request):
    from core import ollama_manager
    body = await request.json() or {}
    as_what = str(body.get("as", "main"))
    if as_what not in ("main", "backup"):
        raise HTTPException(status_code=400, detail="as must be main or backup")
    result = await asyncio.to_thread(ollama_manager.use, str(body.get("model", "")).strip(), as_what)
    if result.get("ok"):
        from core.scheduler import run_due_tasks
        asyncio.get_running_loop().create_task(asyncio.to_thread(run_due_tasks))
    return result


@app.get("/api/llm/catalog", dependencies=[Depends(require_api_key)])
async def llm_catalog_search(q: str = ""):
    """Search models across every service with a saved key, plus
    OpenRouter's public list, grouped by service (core/llm_catalog.py)."""
    from core import llm_catalog
    return await asyncio.to_thread(llm_catalog.search, q[:100])


@app.post("/api/llm/pick", dependencies=[Depends(require_api_key)])
async def llm_catalog_pick(request: Request):
    """Test a model chosen in the search, or make it the main model or a
    backup, reusing the key saved for its service."""
    from core import llm_catalog
    body = await request.json() or {}
    action = str(body.get("action", "test"))
    if action not in ("test", "main", "backup"):
        raise HTTPException(status_code=400, detail="action must be test, main or backup")
    result = await asyncio.to_thread(
        llm_catalog.pick, str(body.get("provider", "")), str(body.get("model", "")),
        str(body.get("base_url", "")), action)
    if action in ("main", "backup") and result.get("ok"):
        # Like saving a key in Settings: wake the task runner now.
        from core.scheduler import run_due_tasks
        asyncio.get_running_loop().create_task(asyncio.to_thread(run_due_tasks))
    return result


@app.post("/api/llm/test", dependencies=[Depends(require_api_key)])
async def llm_test(request: Request):
    """Try these settings with one tiny message, before saving them."""
    from core import llm_providers
    body = await request.json() or {}
    return await asyncio.to_thread(
        llm_providers.test, str(body.get("provider", "")), str(body.get("model", "")).strip(),
        str(body.get("api_key", "")).strip(), str(body.get("base_url", "")).strip())


# Backup models: tried in order when the main model fails (core/agent.py
# call_llm). Keys are never sent back to the page; it sees the last four
# characters only.

def _backup_view(backups: list) -> list:
    from core import llm_providers
    out = []
    for i, b in enumerate(backups):
        p = llm_providers.get(llm_providers.identify(b.get("provider", ""), b.get("base_url", "")))
        key = b.get("api_key", "")
        out.append({
            "index": i,
            "service": p["name"] if p else b.get("provider", ""),
            "provider": b.get("provider", ""),
            "model": b.get("model", ""),
            "base_url": b.get("base_url", ""),
            "key_hint": ("ending " + key[-4:]) if len(key) >= 8 else ("set" if key else "none"),
        })
    return out


@app.get("/api/llm/backups", dependencies=[Depends(require_api_key)])
async def llm_backups_list():
    from core import agent
    from core.agent_config import get_llm_backups
    return {"backups": _backup_view(get_llm_backups()), "last_switch": dict(agent.LAST_SWITCH)}


@app.post("/api/llm/backups", dependencies=[Depends(require_api_key)])
async def llm_backups_add(request: Request):
    from core.agent_config import add_llm_backup
    body = await request.json() or {}
    if not str(body.get("model", "")).strip():
        raise HTTPException(status_code=400, detail="Choose a model for the backup first.")
    return {"backups": _backup_view(add_llm_backup(body))}


@app.delete("/api/llm/backups/{index}", dependencies=[Depends(require_api_key)])
async def llm_backups_remove(index: int):
    from core.agent_config import remove_llm_backup
    return {"backups": _backup_view(remove_llm_backup(index))}


@app.post("/api/llm/backups/{index}/move", dependencies=[Depends(require_api_key)])
async def llm_backups_move(index: int, request: Request):
    from core.agent_config import move_llm_backup
    body = await request.json() or {}
    delta = -1 if str(body.get("direction", "")) == "up" else 1
    return {"backups": _backup_view(move_llm_backup(index, delta))}


@app.post("/api/llm/backups/{index}/promote", dependencies=[Depends(require_api_key)])
async def llm_backups_promote(index: int):
    from core.agent_config import promote_llm_backup
    return {"backups": _backup_view(promote_llm_backup(index))}


@app.post("/api/llm/backups/{index}/test", dependencies=[Depends(require_api_key)])
async def llm_backups_test(index: int):
    from core import llm_providers
    from core.agent_config import get_llm_backups
    backups = get_llm_backups()
    if not 0 <= index < len(backups):
        raise HTTPException(status_code=404, detail="No such backup.")
    b = backups[index]
    return await asyncio.to_thread(llm_providers.test, b["provider"], b["model"], b["api_key"], b["base_url"])


# OpenRouter sign-in (OAuth with PKCE, https://openrouter.ai/docs/use-cases/oauth-pkce):
# the console asks for a sign-in link (key-protected, so only the owner can
# start one), opens it, OpenRouter returns to the callback with a one-time
# code, and FreeHand swaps it for a key and saves it. The callback only
# accepts a state FreeHand handed out in the last 10 minutes, so another
# site can't plant its own key here.
_OPENROUTER_PENDING: dict = {}


@app.post("/api/llm/openrouter/start", dependencies=[Depends(require_api_key)])
async def openrouter_start(request: Request):
    """Sign in with OpenRouter. {"free": true} (the first-run setup's free
    choice) makes OpenRouter's free models the main model."""
    import base64
    import hashlib
    import time
    import urllib.parse
    now = time.time()
    for s, v in list(_OPENROUTER_PENDING.items()):
        if now - v["at"] > 600:
            _OPENROUTER_PENDING.pop(s, None)
    verifier = _secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = _secrets.token_urlsafe(24)
    try:
        wants_free = bool((await request.json() or {}).get("free"))
    except Exception:
        wants_free = False
    _OPENROUTER_PENDING[state] = {"verifier": verifier, "at": now, "free": wants_free}
    # OpenRouter allows localhost callbacks on any port.
    port = request.url.port or 8000
    callback = f"http://localhost:{port}/api/llm/openrouter/callback"
    url = "https://openrouter.ai/auth?" + urllib.parse.urlencode({
        "callback_url": callback, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state, "key_label": "FreeHand",
    })
    return {"url": url}


def _signin_page(title: str, message: str, ok: bool) -> "HTMLResponse":
    import html as _html
    # The sign-in pages' own response: can't be framed, runs only its two
    # fixed scripts (core/oauth/router.py, security pass 2).
    from core.oauth.router import HTMLResponse, _CLOSE_BUTTON, _CLOSE_SOON
    close = f"<script>{_CLOSE_SOON}</script>" if ok else ""
    return HTMLResponse(
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        f"<title>{_html.escape(title)}</title></head>"
        "<body style='font-family:system-ui;padding:2rem;max-width:40rem'>"
        f"<h1>{_html.escape(title)}</h1><p role='status'>{_html.escape(message)}</p>"
        "<p><button type='button' id='close'>Close this window</button></p>"
        f"<script>{_CLOSE_BUTTON}</script>{close}</body></html>",
        status_code=200 if ok else 400,
    )


@app.get("/api/llm/openrouter/callback")
async def openrouter_callback(code: str = "", state: str = "", error: str = ""):
    import aiohttp
    from core import llm_providers
    from core.agent_config import get_llm_config, set_llm_config
    pending = _OPENROUTER_PENDING.pop(state, None) if state else None
    if error or not code:
        return _signin_page("Sign-in cancelled", "OpenRouter didn't sign you in. Close this window and try again.", False)
    if not pending:
        return _signin_page("Sign-in expired", "This sign-in link is old or wasn't started from FreeHand. Close this window and start again from Settings.", False)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.post("https://openrouter.ai/api/v1/auth/keys", json={
                "code": code, "code_verifier": pending["verifier"], "code_challenge_method": "S256",
            }) as resp:
                data = await resp.json(content_type=None) if resp.status == 200 else None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        data = None
    key = (data or {}).get("key") if isinstance(data, dict) else None
    if not key:
        return _signin_page("Sign-in didn't finish", "FreeHand couldn't get a key from OpenRouter. Close this window and try again.", False)
    from core.agent_config import get_llm_backups, llm_is_configured, _save_llm_backups
    current = get_llm_config()
    was_openrouter = llm_providers.identify(current.get("provider", ""), current.get("base_url", "")) == "openrouter"
    keep_model = current.get("model") if was_openrouter else ""
    if not was_openrouter and llm_is_configured(current):
        # Don't throw away the model people had: it becomes the first backup.
        _save_llm_backups([{k: current.get(k, "") for k in ("provider", "model", "api_key", "base_url")},
                           *get_llm_backups()])
    from core.first_run import FREE_OPENROUTER_MODEL
    model = FREE_OPENROUTER_MODEL if pending.get("free") else (keep_model or llm_providers.get("openrouter")["default_model"])
    set_llm_config({"provider": "openrouter", "api_key": key, "base_url": "", "model": model})
    # Like saving a key in Settings: wake the task runner now.
    from core.scheduler import run_due_tasks
    asyncio.get_running_loop().create_task(asyncio.to_thread(run_due_tasks))
    if pending.get("free"):
        return _signin_page("Signed in with OpenRouter",
                            "FreeHand can now use OpenRouter's free models. Close this window to carry on.", True)
    return _signin_page("Signed in with OpenRouter",
                        "FreeHand can now use OpenRouter. Close this window and choose a model on the AI model page.", True)


_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PASSED_ON_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "tailscale-user-login")


def _console_auto_key_allowed(request: Request) -> bool:
    """Should this request get the API key without typing it?

    Yes only for FreeHand's own console opened on this computer:
    - FREEHAND_CONSOLE_AUTO_KEY isn't "0" (hosted tenants set it to 0);
    - the address the browser used is this computer (Host 127.0.0.1,
      localhost or [::1]). A web page on another site can't pretend
      otherwise: a DNS-rebinding page keeps its own host name;
    - the browser says the request comes from the same page origin
      (Sec-Fetch-Site / Origin), so another site can't ask for it.
      Browsers also stop other sites reading the answer (no CORS);
    - nothing in front of FreeHand passed the request on from another
      device (_PASSED_ON_HEADERS);
    - the connection itself started on this computer
      (core/other_devices.py, from_this_computer). The checks above stop
      other web pages, but a program on another device can say anything.
    Whoever is refused on their own computer runs ``freehand sign-in``.
    """
    import os as _os
    if _os.environ.get("FREEHAND_CONSOLE_AUTO_KEY", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    host = request.headers.get("host", "").strip().lower()
    if host.startswith("["):
        hostname = host[1:].split("]", 1)[0]
    else:
        hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if hostname not in _LOCAL_HOSTS:
        return False
    # Passed on by something in front of FreeHand (Tailscale Serve, Caddy,
    # nginx...), so the browser is on another device, even when that
    # something rewrote the address to this computer's. Another device
    # signs in with a link or a code (core/other_devices.py), never the key.
    if any(request.headers.get(name) for name in _PASSED_ON_HEADERS):
        return False
    site = request.headers.get("sec-fetch-site", "").strip().lower()
    if site and site != "same-origin":
        return False
    origin = request.headers.get("origin", "").strip().lower()
    if origin and origin not in (f"http://{host}", f"https://{host}"):
        return False
    from core import other_devices
    return other_devices.from_this_computer(request)


@app.get("/api/console-key")
async def console_key(request: Request):
    """The console on this computer gets the key automatically, so nobody
    has to find and paste it (granny test). See _console_auto_key_allowed."""
    from fastapi.responses import JSONResponse
    if not _console_auto_key_allowed(request):
        return JSONResponse(
            {"detail": "Enter FreeHand's API key under Settings to use this console."},
            status_code=403, headers={"Cache-Control": "no-store"},
        )
    return JSONResponse({"key": get_or_create_api_key()}, headers={"Cache-Control": "no-store"})


try:
    static_path = importlib_resources.files("freehand").joinpath("static").as_posix()
    app.mount("/static", StaticFiles(directory=static_path), name="static")
except Exception:
    pass
# Connections (core/oauth/router.py) need the key like everything else.
# They didn't: the list of connected accounts, Disconnect and Test answered
# anyone, so on this computer any web page could disconnect an account,
# and on a hosted FreeHand anyone could. Two exceptions:
# - the provider's sign-in sends the browser back to .../callback, with
#   no key; the one-time "state" from /authorize is what's checked there;
# - the Connect button opens .../authorize in a new window, which can't
#   send the key, so the console first asks for a one-time ticket.
_connect_tickets: dict = {}
CONNECT_TICKET_SECONDS = 300


def _use_connect_ticket(ticket: str) -> Optional[str]:
    """A ticket works once, within five minutes. Returns whose it was."""
    import time
    now = time.monotonic()
    for t, (expires, _who) in list(_connect_tickets.items()):
        if expires < now:
            _connect_tickets.pop(t, None)
    expires, who = _connect_tickets.pop(ticket, (0, None)) if ticket else (0, None)
    return who if expires >= now else None


def _members_account(request: Request, person: str) -> tuple:
    """(service, label) of the account a member's request is for."""
    return (str(request.path_params.get("service", "")).lower(),
            str(request.query_params.get("label", "default")))


async def _connections_auth(request: Request) -> None:
    from core import accounts, people
    path = request.url.path
    if request.method == "GET" and path.endswith("/callback"):
        return
    if request.method == "POST" and path.endswith("/key"):
        return  # a key form's answer: its own one-time pass is checked (core/oauth/router.py)
    if request.method == "GET" and path.endswith("/authorize"):
        who = _use_connect_ticket(request.query_params.get("ticket", ""))
        if who is None:
            await require_api_key(request)
            return
        if who != people.OWNER_ID:
            # A member connects an account of their own, named after them,
            # never one of someone else's (core/accounts.py).
            service, label = _members_account(request, who)
            if not accounts.member_label_ok(label, who):
                raise HTTPException(status_code=403, detail="Name your own account after you, for example "
                                                            f"{who}-personal.")
            current = [accounts.owners().get(accounts.key(k, service, label)) for k in accounts.KINDS]
            if any(whose not in (None, who) for whose in current):
                raise HTTPException(status_code=403, detail="That account is someone else's.")
            import importlib  # core.oauth's "router" is the APIRouter, not the module
            router_module = importlib.import_module("core.oauth.router")
            # An account nobody claimed is the owner's (core/accounts.py), so
            # one already connected under this name isn't the member's to
            # take over, even when its name starts with theirs.
            if who not in current and await asyncio.to_thread(router_module.is_connected, service, label):
                raise HTTPException(status_code=403, detail="That account is someone else's.")
            accounts.claim(router_module.kind_for(service), service, label, who)
        return
    await require_api_key(request)
    person = getattr(request.state, "person", people.OWNER_ID)
    if person != people.OWNER_ID and request.method == "POST":
        service, label = _members_account(request, person)
        if not accounts.owns(service, label, person):
            raise HTTPException(status_code=403, detail="That account isn't yours, so you can't change it.")


@app.post("/api/connect-ticket", dependencies=[Depends(require_api_key)])
async def connect_ticket(request: Request):
    """A one-time ticket for the Connect window (see _connections_auth).
    A member's ticket only connects an account of their own."""
    import time
    ticket = _secrets.token_urlsafe(24)
    _connect_tickets[ticket] = (time.monotonic() + CONNECT_TICKET_SECONDS, _request_person(request))
    return {"ticket": ticket}


app.include_router(oauth_router, dependencies=[Depends(_connections_auth)])


# ── OAuth Broker Admin Endpoints ──────────────────────────────────────
# Diagnostic + write endpoints for the broker config. Broker holds the
# FreeHand-shared OAuth client_id/secret per service (see core/oauth/broker.py).
# User-supplied credentials in settings.json always win; broker is fallback.

@app.get("/api/broker/status", dependencies=[Depends(require_api_key)])
async def broker_status_endpoint():
    """Report which services have credentials configured and where from."""
    return await asyncio.to_thread(oauth_broker.broker_status)


@app.post("/api/broker/config", dependencies=[Depends(require_api_key)])
async def broker_write_config_endpoint(body: dict):
    """Write broker_config.json with the FreeHand-shared OAuth credentials.

    Body shape:
        {"providers": {"google": {"client_id": "...", "client_secret": "..."},
                        "microsoft": {...}, ...}}

    Returns the new broker_status() snapshot.
    """
    providers = body.get("providers", {})
    if not isinstance(providers, dict):
        raise HTTPException(status_code=400, detail="'providers' must be an object")
    return await asyncio.to_thread(oauth_broker.write_broker_config, providers)


@app.delete("/api/broker/config", dependencies=[Depends(require_api_key)])
async def broker_clear_endpoint():
    """Remove broker_config.json (reset to user-only credentials)."""
    p = oauth_broker._broker_config_path()
    if p.exists():
        p.unlink()
    return await asyncio.to_thread(oauth_broker.broker_status)
# MCP server surface (JSON-RPC 2.0 over HTTP POST at /mcp). Same X-API-Key
# auth as /api/* — the user's settings["api_key"] doubles as their MCP
# credential. Auth dependency is mounted here (not on the router itself)
# to avoid the server.py ↔ core.mcp_server circular import. See core/mcp_server.py
# for method coverage.
app.include_router(
    mcp_router_mod.router,
    dependencies=[Depends(require_api_key)],
)


_telegram_poll_task = None


@app.on_event("startup")
async def startup_event():
    # Round 10 (PR 1): one-time migration of legacy agent.db from the
    # project root into vault/agent.db. Runs ONCE per app boot, not on
    # every init_db() call (test fixtures monkeypatch DB_PATH and would
    # otherwise touch real files). Idempotent — no-op after first run.
    from core import problem_log
    problem_log.start()
    from core.database import migrate_legacy_root_db, init_db
    migrate_legacy_root_db()
    # The first start of another version: copy the database, settings and keys
    # before anything here changes them.
    await asyncio.to_thread(_backups.before_update)
    init_db()
    VAULT_DIR.mkdir(exist_ok=True)
    if not SCRIBBLE_PATH.exists():
        from core.scheduler import NEW_PAD
        SCRIBBLE_PATH.write_text(NEW_PAD)
    # R17-P2: repair legacy task rows (NULL next_run + duplicates) once
    # per boot, after the DB is initialized. Idempotent by design.
    from core.scheduler import backfill_next_run
    backfill_next_run()
    # Before any job runs: hold what was due since a backup that was just put back.
    _backups.after_restore()
    _backups.after_start()
    # Each person's memories in a store of their own (docs/design/memory-per-person.md).
    from core import memory_stores
    memory_stores.start()
    get_scheduler()
    # Telegram without a public address: poll for messages (it idles until
    # a bot token is saved). FREEHAND_TELEGRAM_POLLING=0 turns it off.
    import os as _os
    if _os.environ.get("FREEHAND_TELEGRAM_POLLING", "1") != "0":
        from core import telegram_poll
        global _telegram_poll_task
        _telegram_poll_task = asyncio.get_running_loop().create_task(telegram_poll.run_forever())
    # Round 10 (PR 2): one-time migration of legacy connections.db rows
    # into vault/credential_store.json. Idempotent — no-op after the
    # first run (sentinel "_migrated": true is set in storage).
    from core.oauth.manager import migrate_legacy_connections_db
    migrate_legacy_connections_db()
    # Round 10 (PR 2): bootstrap the tool registry so OC-discovered
    # tools persist across FreeHand restarts. bootstrap() reads
    # vault/tool_registry.json (written by `freehand tools refresh` /
    # `enable-writes` / `disable`) and injects the stored tools into
    # core.agent_config.TOOL_SCHEMAS + TOOL_REGISTRY. After this runs,
    # list_available_tools() includes the OC-discovered tools and
    # intercept_action() can gate them on read/write permissions.
    from core.tools import registry as _tool_registry
    _tool_registry.bootstrap()
    from core.tools import composio_registry as _composio_tool_registry
    _composio_tool_registry.bootstrap()
    # Encrypt any legacy plaintext client_secret in broker_config.json
    # (providers block). Idempotent — no-op once migrated.
    oauth_broker.migrate_plaintext_secrets()
    # Log any expired connections on startup
    from core.oauth.manager import list_connections, is_token_expired
    all_conns = list_connections()
    for conn in all_conns:
        if is_token_expired(conn["service"], conn["label"]):
            print(f"[FreeHand] Token expired for {conn['service']} ({conn['label']}): reconnect it in Connections")


@app.on_event("shutdown")
async def shutdown_event():
    from core import problem_log
    from core.scheduler import shutdown_scheduler
    shutdown_scheduler()
    problem_log.stop()


@app.get("/api/problem-log", dependencies=[Depends(require_api_key)])
async def problem_log_file():
    """What went wrong lately, as one text file (core/problem_log.py). The
    owner's only: not in MEMBER_ROUTES."""
    from core import problem_log
    return Response(await asyncio.to_thread(problem_log.text), media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


PAGE_VERSION_MARK = "__FREEHAND_PAGE_VERSION__"


def _page() -> tuple[str, str]:
    """The console page and its version: a fingerprint of the file, so any
    change to it (an update) is a new version."""
    import hashlib
    static_path = importlib_resources.files("freehand").joinpath("static", "index.html")
    text = static_path.read_text(encoding="utf-8")
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


@app.get("/")
async def root():
    try:
        text, version = _page()
    except Exception:
        raise HTTPException(status_code=404, detail="Static files not found")
    # "no-cache" = check with FreeHand each time. Without it, browsers kept
    # showing the console from before an update, so fixes seemed not to
    # work. The page is told its own version, so a tab left open across an
    # update can notice and offer to reload (/api/page-version).
    return HTMLResponse(text.replace(PAGE_VERSION_MARK, version), headers={"Cache-Control": "no-cache"})


@app.get("/api/page-version")
async def page_version():
    """Which console page FreeHand serves now. Nothing private, so no key."""
    try:
        return {"version": _page()[1]}
    except Exception:
        raise HTTPException(status_code=404, detail="Static files not found")


# ── FreeHand as an app on a phone or computer (docs/other-devices.md) ──
# Nothing private in either file, so no key: a browser fetches them before
# anyone has signed in.

def _static_file(name: str, media_type: str) -> Response:
    try:
        data = importlib_resources.files("freehand").joinpath("static", name).read_bytes()
    except Exception:
        raise HTTPException(status_code=404, detail="Static files not found")
    return Response(data, media_type=media_type, headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
async def app_manifest():
    """What a phone or computer needs to put FreeHand on the home screen:
    its name, colours and icons."""
    return _static_file("manifest.webmanifest", "application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    """The service worker (freehand/static/sw.js). Served from the top, as
    browsers only let it look after pages at or below its own address."""
    return _static_file("sw.js", "text/javascript")


@app.get("/api/new-version", dependencies=[Depends(require_api_key)])
async def new_version():
    """A newer FreeHand, if there is one, and how to get it (core/new_version.py).
    Only the owner can update FreeHand, so only the owner is told."""
    from core import app_update, new_version as nv
    found = await nv.check(APP_VERSION)
    if found:
        # Is the Windows app there to do it, so the page can offer Update now?
        found["can_update"] = app_update.app_here()
        found["updating"] = app_update.busy()
    return found


# ── Update now (core/app_update.py) ──────────────────────────────────

@app.get("/api/update-now", dependencies=[Depends(require_api_key)])
async def update_now_status():
    from core import app_update
    return {**app_update.status(), "running": APP_VERSION}


@app.post("/api/update-now", dependencies=[Depends(require_api_key)])
async def update_now():
    from core import app_update
    try:
        return {**await asyncio.to_thread(app_update.start), "running": APP_VERSION}
    except app_update.UpdateError as e:
        raise HTTPException(status_code=409, detail=str(e))


def _from_the_app(request: Request) -> None:
    """Only the app that installed this FreeHand. On a hosted one there's none."""
    from core import app_update
    key = "" if _backups.hosted() else app_update.app_key()
    if not key or not _same_secret(request.headers.get(app_update.APP_HEADER, ""), key):
        raise HTTPException(status_code=401, detail="Only the FreeHand app can use this.")


@app.get("/api/windows-app/update")
async def windows_app_asks(request: Request):
    from core import app_update, windows_app
    _from_the_app(request)
    await asyncio.to_thread(windows_app.seen, request.headers.get(windows_app.VERSION_HEADER, ""),
                            request.headers.get(windows_app.STORE_HEADER, ""))
    return {"update": app_update.app_asks()}


@app.get("/api/windows-app", dependencies=[Depends(require_api_key)])
async def windows_app_out_of_date():
    """What the owner should do if their Windows app is too old, else {}
    (core/windows_app.py). Only the owner can put it right."""
    from core import windows_app
    return await asyncio.to_thread(windows_app.out_of_date)


@app.post("/api/windows-app/update")
async def windows_app_says(request: Request):
    from core import app_update
    _from_the_app(request)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    return {"ok": app_update.app_says(str(body.get("update") or ""), str(body.get("state") or ""),
                                      str(body.get("message") or ""))}


@app.get("/health")
async def health_check():
    from core import visitors
    # datetime.utcnow() is deprecated in Python 3.12+; utcnow() returns a
    # naive datetime, so keep the same naive-UTC shape via timezone.utc.
    return {
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
        # Hosted: ready to face the internet with no password in front
        # (scripts/provision_tenant.py asks before it takes that off).
        **({"front_door": await visitors.ready()} if visitors.proxy_name() else {}),
    }


@app.get("/api/health/parts", dependencies=[Depends(require_api_key)])
async def health_of_parts():
    """How FreeHand's memory and WhatsApp are doing (core/health.py). The
    owner's only: nobody else can put them right."""
    from core import health
    return {"parts": await asyncio.to_thread(health.overview)}


@app.get("/api/v1/status", dependencies=[Depends(require_api_key)])
async def api_status():
    return {
        "service": "freehand",
        "version": APP_VERSION,
        "access": {
            "local": "http://localhost:8000",
            "tailscale": "http://100.x.y.z:8000"
        }
    }


def _my_scribble_path() -> Path:
    """The signed-in person's own pad: the owner's is SCRIBBLE_PATH."""
    from core import people
    parts = people.workspace_parts()
    return SCRIBBLE_PATH if not parts else VAULT_DIR.joinpath(*parts) / "00_Scribble.md"


@app.get("/api/scribble", dependencies=[Depends(require_api_key)])
async def get_scribble():
    path = _my_scribble_path()
    if not path.exists():
        return {"content": ""}
    return {"content": path.read_text()}


@app.post("/api/scribble", dependencies=[Depends(require_api_key)])
async def save_scribble(body: dict):
    content = body.get("content", "")
    if not content.strip():
        raise HTTPException(status_code=400, detail="Content cannot be empty")
    path = _my_scribble_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return {"status": "saved", "path": str(path)}


def _settings_file() -> dict:
    if VAULT_SETTINGS_PATH.exists():
        try:
            return json.loads(VAULT_SETTINGS_PATH.read_text())
        except Exception:
            pass
    return {}


def _save_setting(key: str, value) -> None:
    data = _settings_file()
    data[key] = value
    VAULT_SETTINGS_PATH.write_text(json.dumps(data))


@app.get("/api/tasks", dependencies=[Depends(require_api_key)])
async def get_tasks():
    from core import schedule_job, scheduler
    from core import people
    conn = scheduler._tasks_conn()
    try:
        scheduler._ensure_deliver_column(conn)
        people.ensure_person_column(conn, "tasks")
        # Only the signed-in person's own jobs (docs/design/people.md).
        tasks = [dict(row) for row in conn.execute(
            "SELECT * FROM tasks WHERE person = ? ORDER BY id DESC", (people.current(),)).fetchall()]
    finally:
        conn.close()
    tz = scheduler.local_tz()
    per_job = scheduler.limits()["per_job"]
    for task in tasks:
        # In plain words, for the Scheduled jobs list.
        task["description"] = schedule_job.describe(task["cron_schedule"], task["next_run"], task["status"], tz=tz)
        task["free"] = task.get("kind") in ("do", "check")
        task["cost"] = schedule_job.cost(task.get("kind") or "think", task.get("action"))
        task["usage_note"] = schedule_job.usage_note(task, tz=tz, per_job=per_job)
    return tasks


@app.post("/api/tasks", dependencies=[Depends(require_api_key)])
async def create_task(body: dict):
    """Plain choices (type, what, repeat, date, time, ...: core/schedule_job.py),
    or a cron schedule for tinkerers ("More options")."""
    from core import schedule_job, scheduler
    title = str(body.get("title") or body.get("what") or "").strip()
    cron_schedule = str(body.get("cron_schedule") or "").strip()
    if cron_schedule:
        if not title:
            raise HTTPException(status_code=400, detail="Say what the job is.")
        kind = "do" if body.get("type") in ("remind", "todos") else "think"
        action = ({"type": "remind", "text": str(body.get("message") or title)} if body.get("type") == "remind"
                  else {"type": "todos"} if body.get("type") == "todos" else None)
        if scheduler._parse_cron(cron_schedule) is None:
            raise HTTPException(status_code=400,
                                detail=f"'{cron_schedule}' is not a valid 5-field cron schedule")
        created = create_scheduled_task(title, cron_schedule, deliver_to={"channel": "web"},
                                        kind=kind, action=action)
    else:
        tz = scheduler.local_tz()
        try:
            job = schedule_job.build({**body, "what": title}, tz=tz)
            if job["kind"] == "check":
                from core import checks
                await asyncio.to_thread(checks.validate, job["action"])
            schedule_job.resolve_member(job)
        except Exception as e:  # ValueError or checks.CheckError: plain words
            if not isinstance(e, ValueError) and type(e).__name__ != "CheckError":
                raise
            raise HTTPException(status_code=400, detail=str(e))
        created = create_scheduled_task(job["title"], job["cron"], deliver_to={"channel": "web"},
                                        kind=job["kind"], action=job["action"], run_at=job["run_at"],
                                        team_member=job["team_member"])
    created["description"] = schedule_job.describe(created["cron_schedule"], created["next_run"],
                                                   tz=scheduler.local_tz())
    from core import children
    quiet = children.quiet_note(created["next_run"])
    if quiet:
        created["description"] += f". {quiet.rstrip('.')}"
    return created


# ── Team members (core/team.py) ───────────────────────────────────────

def _team_view(member: dict) -> dict:
    from core import people, team
    used = team.usage(member)
    holder = people.get(team.maker(member))
    return {**member, "used_this_month": used["runs"], "tokens_this_month": used["tokens"],
            "recent": team.recent(member, 5), "mine": team.mine(member),
            "maker_name": holder["name"] if holder else ""}


@app.get("/api/team", dependencies=[Depends(require_api_key)])
async def get_team():
    """The person's team members, and what the form needs: templates, the
    tools to choose from (and which can post or send), and the models."""
    from core import team
    from core.agent_config import get_tool_permission
    tools = [{"value": key, "label": c["label"],
              "can_act": [t for t in c["tools"] if get_tool_permission(t) == "write" and t not in team.ALWAYS_ASK]}
             for key, c in team.TOOL_CHOICES.items()]
    from core import people
    # Who a team member can be shared with: everyone else on this FreeHand,
    # if this person may share (the owner always; members if allowed).
    others = ([{"id": p["id"], "name": p["name"]} for p in people.list_people() if p["id"] != people.current()]
              if team.may_share() else [])
    return {"members": [_team_view(m) for m in team.members()],
            "templates": [{"value": k, **v} for k, v in team.TEMPLATES.items()],
            "tools": tools, "models": team.model_choices(),
            "may_share": team.may_share(), "share_with": others}


@app.post("/api/team", dependencies=[Depends(require_api_key)])
async def add_team_member(body: dict):
    from core import team
    try:
        return _team_view(team.save(body))
    except team.TeamError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/team/{member_id}", dependencies=[Depends(require_api_key)])
async def change_team_member(member_id: str, body: dict):
    from core import team
    member = team.get(member_id)
    if member and not team.mine(member):
        raise HTTPException(status_code=403, detail=team.not_yours(member))
    try:
        return _team_view(team.save(body, member_id))
    except team.TeamError as e:
        raise HTTPException(status_code=400 if member else 404, detail=str(e))


@app.post("/api/team/{member_id}/pause", dependencies=[Depends(require_api_key)])
async def pause_team_member(member_id: str, body: dict):
    from core import team
    member = team.get(member_id)
    if not member:
        raise HTTPException(status_code=404, detail="That team member doesn't exist.")
    if not team.mine(member):
        raise HTTPException(status_code=403, detail=team.not_yours(member))
    return _team_view(team.save({**member, "paused": bool(body.get("paused", True))}, member_id))


@app.delete("/api/team/{member_id}", dependencies=[Depends(require_api_key)])
async def delete_team_member(member_id: str):
    from core import team
    member = team.get(member_id)
    if member and not team.mine(member):
        raise HTTPException(status_code=403, detail=team.not_yours(member))
    if not team.delete(member_id):
        raise HTTPException(status_code=404, detail="That team member doesn't exist.")
    return {"status": "deleted"}


# ── The first-run setup (core/first_run.py) ───────────────────────────

@app.get("/api/setup", dependencies=[Depends(require_api_key)])
async def setup_status():
    from core import first_run
    out = await asyncio.to_thread(first_run.status)
    out["services"] = {pid: first_run.provider_for_ui(pid) for pid in ("openrouter", "nvidia", "groq", "google")}
    return out


@app.post("/api/setup/name", dependencies=[Depends(require_api_key)])
async def setup_name(body: dict):
    from core import first_run
    return {"name": first_run.set_name(body.get("name", ""))}


@app.post("/api/setup/key", dependencies=[Depends(require_api_key)])
async def setup_key(body: dict):
    """Test a key and keep it as the main model or a backup. The key is
    never sent back."""
    from core import first_run
    key = str(body.get("key") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Paste the key first.")
    role = "backup" if body.get("role") == "backup" else "main"
    result = await asyncio.to_thread(first_run.use_key, key, str(body.get("provider") or ""), role,
                                     bool(body.get("free")))
    if result.get("ok") and role == "main":
        from core.scheduler import run_due_tasks
        asyncio.get_running_loop().create_task(asyncio.to_thread(run_due_tasks))
    return result


@app.post("/api/setup/ollama", dependencies=[Depends(require_api_key)])
async def setup_ollama(body: dict):
    from core import first_run
    return await asyncio.to_thread(first_run.use_ollama, str(body.get("model") or ""))


@app.post("/api/setup/done", dependencies=[Depends(require_api_key)])
async def setup_done():
    from core import first_run
    first_run.finish()
    return {"done": True}


# ── Email on the person's own domain (core/tools/own_email.py) ─────────

@app.get("/api/email-account/guess", dependencies=[Depends(require_api_key)])
async def guess_email_servers(address: str = ""):
    from core.tools import own_email
    return own_email.guess_servers(address)


@app.post("/api/email-account", dependencies=[Depends(require_api_key)])
async def connect_email_account(body: dict):
    """Check the mail server details by really reading and sending a login,
    and keep them (encrypted) only if both work. The password is never sent
    back to the page."""
    from core.tools import own_email
    from core.oauth.manager import save_connection
    label = str(body.get("label") or "default").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", label):
        raise HTTPException(status_code=400, detail="Account names can use letters, numbers, - and _ only, for example Work.")
    try:
        creds = own_email.clean(body)
    except own_email.EmailError as e:
        raise HTTPException(status_code=400, detail=str(e))
    result = await asyncio.to_thread(own_email.test, creds)
    if not (result["reading"] and result["sending"]):
        raise HTTPException(status_code=400, detail=" ".join(result["problems"]) or "That didn't work.")
    save_connection("email", label, {"credentials": creds, "expires_in": None}, ["imap", "smtp"],
                    user_id=creds["address"])
    return {"connected": True, "label": label, "address": creds["address"]}


# ── Web search (core/tools/web_search.py) ─────────────────────────────

@app.get("/api/web-search", dependencies=[Depends(require_api_key)])
async def get_web_search():
    """Which search FreeHand uses. The Brave key is never sent back: only
    whether one is saved."""
    from core.tools import web_search
    s = web_search.settings()
    return {"provider": s["provider"], "has_brave_key": bool(s["brave_key"]), "searxng_url": s["searxng_url"]}


@app.post("/api/web-search", dependencies=[Depends(require_api_key)])
async def set_web_search(body: dict):
    from core.tools import web_search
    current = dict(_settings_file().get("web_search") or {})
    provider = str(body.get("provider") or "duckduckgo")
    if provider not in web_search.PROVIDERS:
        raise HTTPException(status_code=400, detail="Choose DuckDuckGo, Brave Search or SearXNG.")
    current["provider"] = provider
    key = str(body.get("brave_key") or "").strip()
    if key:  # an empty box keeps the saved key
        current["brave_key"] = key
    if body.get("forget_brave_key"):
        current.pop("brave_key", None)
    url = str(body.get("searxng_url") or "").strip().rstrip("/")
    if url and not re.match(r"https?://", url):
        raise HTTPException(status_code=400, detail="Give the SearXNG server's full address, starting with http:// or https://")
    current["searxng_url"] = url
    if provider == "brave" and not current.get("brave_key"):
        raise HTTPException(status_code=400, detail="Paste your Brave Search key first.")
    if provider == "searxng" and not url:
        raise HTTPException(status_code=400, detail="Give your SearXNG server's address first.")
    _save_setting("web_search", current)
    return await get_web_search()


@app.post("/api/web-search/test", dependencies=[Depends(require_api_key)])
async def test_web_search():
    """A real search, so the person knows it works."""
    from core.tools.web_search import web_search
    out = await web_search("FreeHand accessible AI assistant", 3)
    if out.get("error"):
        return {"ok": False, "message": out["error"]}
    return {"ok": True, "message": f"Search works, using {out['source']}: {len(out['results'])} results."}


# ── The workbench: coding in a sealed box (core/tools/workbench.py) ──

@app.get("/api/workbench", dependencies=[Depends(require_api_key)])
async def get_workbench():
    """On or off, the disk limit, whether it's installed, and the space used."""
    from core.tools import workbench
    return await workbench.status()


@app.post("/api/workbench", dependencies=[Depends(require_api_key)])
async def set_workbench(body: dict):
    from core.tools import workbench
    body = body or {}
    try:
        workbench.save(on=body.get("enabled") if "enabled" in body else None,
                       disk_gb=body.get("disk_gb") if "disk_gb" in body else None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return await workbench.status()


# The Workbench page: each person's own projects, what each change did, and
# going back (core/tools/workbench.py). Everyone sees only their own folder.

def _workbench_person(request: Request) -> str:
    from core import children
    from core.tools import workbench
    person = _request_person(request)
    if not workbench.enabled():
        raise HTTPException(status_code=409, detail=workbench.OFF)
    if children.is_child(person):
        raise HTTPException(status_code=403, detail="Children can't use the workbench.")
    return person


def _workbench_answer(result: dict) -> dict:
    if isinstance(result, dict) and result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# Showing what the workbench made (stage 3). No FreeHand key here: the link
# itself is the pass (signed, one person's project, for 12 hours). Every
# page comes with the browser's sandbox, so whatever its code does, it runs
# as if from nowhere: it can't read FreeHand's key or call FreeHand.

WORKBENCH_VIEW_HEADERS = {
    "Content-Security-Policy": ("sandbox allow-scripts allow-forms allow-popups allow-modals allow-downloads; "
                                "default-src 'self' https: data: blob: 'unsafe-inline' 'unsafe-eval'"),
    "Referrer-Policy": "no-referrer",   # the link never leaks to sites the page loads from
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",        # a change shows straight away
}
WORKBENCH_INLINE = ("text/", "image/", "audio/", "video/", "font/", "application/javascript", "application/json",
                    "application/pdf", "application/wasm", "application/xml")


def _workbench_view_message(text: str, status: int) -> HTMLResponse:
    import html
    page = ("<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><title>FreeHand workbench</title>"
            f"<main><h1>FreeHand workbench</h1><p>{html.escape(text)}</p></main></html>")
    return HTMLResponse(page, status_code=status, headers=WORKBENCH_VIEW_HEADERS)


@app.get("/workbench-view/{token}/{path:path}")
async def workbench_view(token: str, path: str, request: Request):
    import base64
    import mimetypes
    from urllib.parse import quote
    from core import children
    from core.tools import workbench
    found = workbench.read_token(token)
    if not found:
        return _workbench_view_message("This link has run out, or isn't quite right. Ask FreeHand for a new one.", 404)
    person, project = found
    if not workbench.enabled() or children.is_child(person):
        return _workbench_view_message(workbench.OFF if not workbench.enabled() else
                                       "Children can't use the workbench.", 403)
    query = request.query_params
    if query.get("zip"):
        result = await workbench.call("zip", {"project": project}, person=person)
        name, ctype, attach = f"{project}.zip", "application/zip", True
    else:
        result = await workbench.call("fetch", {"project": project, "path": path}, person=person)
        name = (result.get("path") or path).rsplit("/", 1)[-1]
        if not result.get("error") and path and not path.endswith("/") and result["path"] != path.strip("/"):
            # A folder: send the browser to it with a / so the page's own links work.
            return RedirectResponse(f"{request.url.path}/", status_code=307)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        attach = bool(query.get("download")) or not ctype.startswith(WORKBENCH_INLINE)
    if result.get("error"):
        return _workbench_view_message(result["error"], 404)
    headers = dict(WORKBENCH_VIEW_HEADERS)
    if attach:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name)}"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
        ctype += "; charset=utf-8"
    return Response(base64.b64decode(result.get("data") or ""), media_type=ctype, headers=headers)


# A web app running in the workbench with its own server (workbench_background):
# each visit is passed on by the workbench, only to the person's own port and
# only while their own program listens there. The same pass (a signed link,
# 12 hours) and the same sandbox as pages made of files. A sandboxed page
# has no origin of its own, so its own requests are let through with
# "Access-Control-Allow-Origin: null": the link is the secret.

APP_CORS = {"Access-Control-Allow-Origin": "null", "Access-Control-Allow-Methods": "GET, HEAD, POST, PUT, PATCH, DELETE",
            "Access-Control-Allow-Headers": "Content-Type, Accept, X-Requested-With"}


@app.api_route("/workbench-app/{token}/{path:path}",
               methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def workbench_app(token: str, path: str, request: Request):
    import base64
    from urllib.parse import quote
    from core import children
    from core.tools import workbench
    found = workbench.read_app_token(token)
    if not found:
        return _workbench_view_message("This link has run out, or isn't quite right. Ask FreeHand for a new one.", 404)
    person, project, port = found
    if not workbench.enabled() or children.is_child(person):
        return _workbench_view_message(workbench.OFF if not workbench.enabled() else
                                       "Children can't use the workbench.", 403)
    if request.method == "OPTIONS":
        return Response(status_code=204, headers={**WORKBENCH_VIEW_HEADERS, **APP_CORS})
    body = await request.body()
    if len(body) > 6_000_000:
        return _workbench_view_message("That's too much to send to the app in one go.", 413)
    target = "/" + quote(path, safe="/%:@!$&'()*+,;=-._~") + (f"?{request.url.query}" if request.url.query else "")
    headers = workbench.app_request_headers(request.headers.items())
    result = await workbench.call("visit", {"port": port, "method": request.method, "path": target,
                                            "headers": headers, "body": base64.b64encode(body).decode()},
                                  person=person)
    if result.get("error"):
        return _workbench_view_message(result["error"], 502)
    prefix = f"{workbench.APP_PATH}/{token}/"
    answer = workbench.app_answer_headers(result.get("headers") or [], prefix, port)
    ctype = next((v for k, v in answer if k.lower() == "content-type"), "application/octet-stream")
    data = workbench.app_body(base64.b64decode(result.get("data") or ""), ctype, prefix)
    response = Response(data, status_code=int(result.get("status") or 502),
                        headers={**WORKBENCH_VIEW_HEADERS, **APP_CORS})
    for name, value in answer:
        if name.lower() == "set-cookie":
            response.headers.append("set-cookie", value)
        else:
            response.headers[name] = value
    return response


@app.get("/api/workbench/github", dependencies=[Depends(require_api_key)])
async def workbench_github_status(request: Request):
    """Whether this person has given FreeHand a GitHub key (never the key)."""
    from core.tools import workbench
    return workbench.github_key_status(_workbench_person(request))


@app.post("/api/workbench/github", dependencies=[Depends(require_api_key)])
async def workbench_github_save_key(request: Request):
    from core.tools import workbench
    person = _workbench_person(request)
    body = await request.json() or {}
    return _workbench_answer(await workbench.save_github_key(person, str(body.get("key") or "")))


@app.delete("/api/workbench/github", dependencies=[Depends(require_api_key)])
async def workbench_github_forget_key(request: Request):
    from core.tools import workbench
    return workbench.forget_github_key(_workbench_person(request))


@app.get("/api/comments/key", dependencies=[Depends(require_api_key)])
async def comments_key_status():
    """Whether this person has given FreeHand a Buffer key, and which pages
    it reaches (never the key). core/comments.py"""
    from core import comments
    return comments.status()


@app.post("/api/comments/key", dependencies=[Depends(require_api_key)])
async def comments_save_key(request: Request):
    from core import comments, people
    body = await request.json() or {}
    result = await comments.save_key(people.current(), str(body.get("key") or ""))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.delete("/api/comments/key", dependencies=[Depends(require_api_key)])
async def comments_forget_key():
    from core import comments, people
    return comments.forget_key(people.current())


@app.get("/api/workbench/link", dependencies=[Depends(require_api_key)])
async def workbench_link(name: str, request: Request, path: str = "", download: str = "", whole: str = ""):
    """A link to open or download from the Workbench page."""
    from core.tools import workbench
    from core import people
    person = _workbench_person(request)
    token = people.set_current(person)
    try:
        result = await workbench.show(name, "" if whole else path, bool(download or whole))
    finally:
        people.reset(token)
    return _workbench_answer(result)


@app.get("/api/workbench/projects", dependencies=[Depends(require_api_key)])
async def workbench_projects(request: Request):
    from core.tools import workbench
    return _workbench_answer(await workbench.call("projects", person=_workbench_person(request)))


@app.get("/api/workbench/project", dependencies=[Depends(require_api_key)])
async def workbench_project(name: str, request: Request):
    """A project's snapshots (newest first) and its plan."""
    from core.tools import workbench
    person = _workbench_person(request)
    snaps = _workbench_answer(await workbench.call("snapshots", {"project": name}, person=person))
    plan = await workbench.call("plan", {"project": name}, person=person)
    return {**snaps, "plan": plan.get("plan", []), "plan_done": plan.get("done", 0), "goal": plan.get("goal") or {}}


@app.get("/api/workbench/changes", dependencies=[Depends(require_api_key)])
async def workbench_changes(name: str, request: Request, snapshot: str = ""):
    from core.tools import workbench
    return _workbench_answer(await workbench.call("changes", {"project": name, "snapshot": snapshot},
                                                  person=_workbench_person(request)))


@app.post("/api/workbench/go-back", dependencies=[Depends(require_api_key)])
async def workbench_go_back(body: dict, request: Request):
    """Put a project back as it was at a snapshot. Going back is itself kept,
    so it can be undone too; that's why it doesn't ask first."""
    from core.tools import workbench
    body = body or {}
    result = _workbench_answer(await workbench.call(
        "undo", {"project": str(body.get("project") or ""), "to": str(body.get("snapshot") or "")},
        person=_workbench_person(request)))
    return {**result, "said": workbench.said("workbench_undo", body, result)}


@app.get("/api/tasks/limits", dependencies=[Depends(require_api_key)])
async def get_job_limits():
    """How often scheduled jobs may use AI each month, and how often they have."""
    from core import scheduler
    conn = scheduler._tasks_conn()
    try:
        scheduler._ensure_deliver_column(conn)
        month = scheduler._month(datetime.now(timezone.utc))
        used = conn.execute("SELECT COALESCE(SUM(month_runs), 0) FROM tasks WHERE usage_month = ?",
                            (month,)).fetchone()[0]
    finally:
        conn.close()
    return {**scheduler.limits(), "used": used}


@app.post("/api/tasks/limits", dependencies=[Depends(require_api_key)])
async def set_job_limits(body: dict):
    out = {}
    for key in ("per_job", "total"):
        try:
            value = int(body.get(key))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Use whole numbers for the limits.")
        if not 0 <= value <= 100_000:
            raise HTTPException(status_code=400, detail="Choose a limit from 0 to 100,000.")
        out[key] = value
    _save_setting("job_limits", out)
    return out


@app.post("/api/tasks/{task_id}/pause", dependencies=[Depends(require_api_key)])
async def pause_task(task_id: int, body: dict):
    """Pause or resume a job. Resuming works out its next time again."""
    from core import manage_jobs
    status = manage_jobs.set_paused(task_id, bool(body.get("paused", True)))
    if status is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"id": task_id, "status": status}


@app.post("/api/timezone", dependencies=[Depends(require_api_key)])
async def set_timezone(body: dict, request: Request):
    """The person's time zone, sent by their browser, so "9:00" means 9 where
    they are. Only a real zone name is kept. Each person has their own: a
    member's is kept on them (core/people.py), the owner's in settings."""
    from core import people
    name = str(body.get("timezone") or "").strip()
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
    except Exception:
        raise HTTPException(status_code=400, detail="Not a time zone name")
    pid = _request_person(request)
    if pid != people.OWNER_ID:
        return {"timezone": name, "changed": people.set_timezone(pid, name)}
    changed = _settings_file().get("timezone") != name
    if changed:
        _save_setting("timezone", name)
    return {"timezone": name, "changed": changed}


_TIDY_REMIND = re.compile(r"^\s*(?:please\s+)?remind(?:er)?(?:\s+me)?(?:\s+to)?[\s:,-]+(.+)$", re.I)
_TIDY_TODOS = re.compile(r"\bto-?do(?:\s+list)?\b", re.I)


def _tidy_suggestions() -> list:
    from core import people, scheduler
    conn = scheduler._tasks_conn()
    try:
        scheduler._ensure_deliver_column(conn)
        people.ensure_person_column(conn, "tasks")
        rows = conn.execute(
            "SELECT id, title FROM tasks WHERE status IN ('pending', 'paused') AND kind = 'think' "
            "AND person = ? ORDER BY id", (people.current(),)
        ).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        m = _TIDY_REMIND.match(row["title"] or "")
        if m:
            text = m.group(1).strip().rstrip(".")
            out.append({"id": row["id"], "title": row["title"],
                        "action": {"type": "remind", "text": "Reminder: " + text[:1].lower() + text[1:] + "."}})
        elif _TIDY_TODOS.search(row["title"] or "") and re.search(r"\b(send|list|show|tell)\b", row["title"], re.I):
            out.append({"id": row["id"], "title": row["title"], "action": {"type": "todos"}})
    return out


@app.get("/api/tasks/tidy", dependencies=[Depends(require_api_key)])
async def tidy_tasks_offer():
    """Once, after the update: old tasks that look like reminders, which
    could run free (no AI). Nothing changes without a yes."""
    if _settings_file().get("tasks_tidied"):
        return []
    return _tidy_suggestions()


@app.post("/api/tasks/tidy", dependencies=[Depends(require_api_key)])
async def tidy_tasks(body: dict):
    """Make the chosen ones free. Asked once: after this (even with none
    chosen) the offer doesn't come back."""
    from core import scheduler
    chosen = {int(i) for i in (body.get("ids") or []) if str(i).isdigit()}
    changed = 0
    suggestions = {s["id"]: s for s in _tidy_suggestions()}
    conn = scheduler._tasks_conn()
    try:
        for task_id in chosen & set(suggestions):
            conn.execute("UPDATE tasks SET kind = 'do', action = ? WHERE id = ?",
                         (json.dumps(suggestions[task_id]["action"]), task_id))
            changed += 1
        conn.commit()
    finally:
        conn.close()
    _save_setting("tasks_tidied", True)
    return {"changed": changed}


@app.delete("/api/tasks/{task_id}", dependencies=[Depends(require_api_key)])
async def delete_task(task_id: int):
    from core import people
    conn = sqlite3.connect(DB_PATH)
    people.ensure_person_column(conn, "tasks")
    # Only the signed-in person's own job; anyone else's is "not found".
    cursor = conn.execute("DELETE FROM tasks WHERE id = ? AND person = ?", (task_id, people.current()))
    conn.commit()
    conn.close()
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"status": "deleted"}


@app.get("/api/notices", dependencies=[Depends(require_api_key)])
async def api_get_notices():
    """Messages from FreeHand waiting to be shown: reminders and the results
    of scheduled tasks (core/notices.py)."""
    from core import notices
    return await asyncio.to_thread(notices.unseen)


@app.post("/api/notices/seen", dependencies=[Depends(require_api_key)])
async def api_notices_seen(body: dict):
    from core import notices
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list):
        raise HTTPException(status_code=400, detail="Send the ids of the notices that were shown")
    return {"marked": await asyncio.to_thread(notices.mark_seen, ids)}


@app.get("/api/approvals", dependencies=[Depends(require_api_key)])
async def api_get_approvals():
    return get_pending_approvals()


@app.post("/api/approvals/{approval_id}/approve", dependencies=[Depends(require_api_key)])
async def api_approve(approval_id: int):
    try:
        result = handle_approval(approval_id, "approve")
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    # Approving in the web console re-runs the exact held tool call,
    # whatever channel requested it — this is the trusted surface. Chat
    # gateways approve via core.security.approve_from_remote, which only
    # releases the caller's own, registered, non-destructive requests.
    result["re_execute"] = await re_execute_approval(approval_id)
    from core.security import outcome_words
    result["said"] = outcome_words(result["re_execute"])
    return result


@app.post("/api/approvals/{approval_id}/deny", dependencies=[Depends(require_api_key)])
async def api_deny(approval_id: int):
    try:
        result = handle_approval(approval_id, "deny")
        return result
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/api/approvals/clear", dependencies=[Depends(require_api_key)])
async def api_clear_approvals(body: dict = None):
    """Reject all pending approvals. C4 fix: accepts optional `reason` field."""
    reason = ""
    if body and isinstance(body, dict):
        reason = body.get("reason", "") or ""
    count = clear_pending_approvals(reason=reason)
    return {"cleared": count, "reason": reason}


@app.get("/api/approvals/stream", dependencies=[Depends(require_api_key)])
async def approval_stream(request: Request):
    queue: list = []

    def push(event_data: dict):
        import json as _json
        queue.append(f"event: approval_pending\ndata: {_json.dumps(event_data)}\n\n")

    sub_id = _sse_subscribe(push)

    async def event_generator():
        try:
            while not await request.is_disconnected():
                while queue:
                    yield queue.pop(0)
                await asyncio.sleep(0.5)
        finally:
            _sse_unsubscribe(sub_id)

    import asyncio
    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/security/tier", dependencies=[Depends(require_api_key)])
async def get_tier():
    return {"tier": get_current_tier().value}


@app.post("/api/security/tier", dependencies=[Depends(require_api_key)])
async def set_tier_endpoint(body: dict):
    tier = body.get("tier", "").strip()
    try:
        result = set_tier(tier)
        return {"tier": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/security/check", dependencies=[Depends(require_api_key)])
async def security_check(body: dict):
    action_type = body.get("action_type", "").strip()
    description = body.get("description", "").strip()
    payload = body.get("payload")
    source = body.get("source", "")
    caller_id = body.get("caller_id")

    if not action_type or not description:
        raise HTTPException(status_code=400, detail="action_type and description are required")

    result = intercept_action(action_type, description, payload, source, caller_id)
    return result


# ── N2 fix: deep-merge settings instead of overwriting whole file ──
# The old endpoint let any caller replace the entire settings.json,
# which would silently drop keys that other parts of the system rely on.
# Now: known keys are merged at the top level; unknown keys are rejected.

SETTINGS_ALLOWED_KEYS = frozenset({
    "api_key", "omniroute", "llm", "tier", "oauth", "telegram",
    "telegram_bot_token", "telegram_chat_id", "telegram_chat_whitelist",
    "telegram_webhook_secret", "telegram_allow_from", "allowed_read_dirs",
    "allowed_write_dirs",
    "slack", "slack_bot_token", "slack_webhook_url", "slack_signing_secret",
    "slack_allow_from", "whatsapp", "whatsapp_enabled", "whatsapp_pairing_phone",
    "bridge_secret", "whatsapp_allow_from", "whatsapp_allow_self", "public_base_url",
    "sweep_interval", "allowed_browser_domains", "user",
    "max_request_body_bytes", "max_screenshot_size_mb",
    "memory",  # long-term memory: hindsight_url, bank_id, enabled
    "voice",  # speech to text: model, language
    "telegram_mode",  # "polling" (default) or "webhook"
})


def _merge_settings(existing: dict, updates: dict) -> tuple:
    """Recursive deep-merge of settings, bounded to known keys.

    For each key in `updates`:
    - If not in SETTINGS_ALLOWED_KEYS → reject.
    - If both existing and updates values are dicts → recursive merge.
    - Otherwise → replace.

    Returns (merged, rejected_keys).

    Three-level deep merge (oauth.providers.google) is supported because
    the recursion handles arbitrary nesting.
    """
    merged = dict(existing)
    rejected = []
    for k, v in updates.items():
        if k not in SETTINGS_ALLOWED_KEYS:
            rejected.append(k)
            continue
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge_dicts(merged[k], v)
        else:
            merged[k] = v
    return merged, rejected


def _deep_merge_dicts(existing: dict, updates: dict) -> dict:
    """Recursive deep-merge of two dicts. Lists are replaced, not merged."""
    out = dict(existing)
    for k, v in updates.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dicts(out[k], v)
        else:
            out[k] = v
    return out


@app.get("/api/settings", dependencies=[Depends(require_api_key)])
async def get_settings():
    if VAULT_SETTINGS_PATH.exists():
        return json.loads(VAULT_SETTINGS_PATH.read_text())
    return {"api_key": "", "omniroute": ""}


@app.post("/api/settings", dependencies=[Depends(require_api_key)])
async def save_settings(body: dict):
    existing = {}
    if VAULT_SETTINGS_PATH.exists():
        try:
            existing = json.loads(VAULT_SETTINGS_PATH.read_text())
        except Exception:
            pass
    merged, rejected = _merge_settings(existing, body)
    VAULT_SETTINGS_PATH.write_text(json.dumps(merged))
    # R17-P5: a newly saved LLM key previously meant the task runner sat idle
    # until the next scheduler tick. Kick a due-tasks pass off in the
    # background (run_due_tasks is thread-safe and idles cleanly when the
    # config still isn't usable) so the first saved key gives immediate
    # feedback. Non-fatal if there's no running loop (bare test calls).
    llm = body.get("llm") if isinstance(body.get("llm"), dict) else {}
    runner_triggered = bool(
        str(llm.get("api_key", "")).strip() or str(llm.get("base_url", "")).strip()
    )
    if runner_triggered:
        from core.scheduler import run_due_tasks
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            runner_triggered = False
        else:
            loop.create_task(asyncio.to_thread(run_due_tasks))
    return {"status": "saved", "rejected": rejected, "runner_triggered": runner_triggered}


@app.get("/api/runner/status", dependencies=[Depends(require_api_key)])
async def runner_status():
    """One-shot task-runner health for the Tasks tab: is an LLM even
    configured? Mirrors exactly the check run_due_tasks() uses, so the UI
    notices 'runner idle — no LLM configured' the moment it matters.
    """
    from core import agent_config as _ac
    cfg = _ac.get_llm_config()
    if not _ac.llm_is_configured(cfg):
        # No main model, but a backup still keeps the runner going.
        backups = _ac.get_llm_backups()
        cfg = backups[0] if backups else None
    configured = cfg is not None
    return {
        "llm_configured": configured,
        "provider": cfg.get("provider") if configured else None,
        "model": cfg.get("model") if configured else None,
    }


# ── The FreeHand Helper: help on the user's own computer ──────────────
# core/helper_hub.py and docs/design/computer-helper.md. Pairing a
# computer needs the API key (the console asks for a code); the Helper then
# swaps the code for its own token, and connects with that.

@app.post("/api/helper/pair-code", dependencies=[Depends(require_api_key)])
async def helper_pair_code():
    from core import helper_hub
    return helper_hub.new_code()


@app.post("/api/helper/pair")
async def helper_pair(body: dict, request: Request):
    """No API key: the one-use code is the proof."""
    from core import helper_hub, visitors
    who = await _visitor_may_try(request)
    out = helper_hub.pair(body.get("code", ""), body.get("name", ""))
    if not out.get("ok"):
        visitors.count(who)
        raise HTTPException(status_code=403, detail=out["message"])
    return out


@app.get("/api/helpers", dependencies=[Depends(require_api_key)])
async def helpers_list():
    from core import helper_hub
    return {"devices": helper_hub.list_devices()}


@app.delete("/api/helpers/{device_id}", dependencies=[Depends(require_api_key)])
async def helpers_remove(device_id: str):
    from core import helper_hub
    if not helper_hub.remove(device_id):
        raise HTTPException(status_code=404, detail="No computer with that id.")
    return {"ok": True}


@app.websocket("/api/helper/connect")
async def helper_connect(ws: WebSocket):
    from core import helper_hub
    auth = ws.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    device, removed = helper_hub.check_token(token)
    if not device and not removed:
        await ws.close()  # before accept, so the Helper sees a 403 and keeps its pairing
        return
    await ws.accept()
    if removed:
        # After accept: a close code sent before it never reaches the Helper,
        # which then kept trying instead of saying it was removed.
        await ws.close(code=helper_hub.REMOVED)
        return
    helper_hub.connected(device, ws.send_json, ws.close)
    await ws.send_json({"type": "welcome", "name": device["name"]})
    try:
        while True:
            message = await ws.receive_json()
            if isinstance(message, dict):
                helper_hub.received(device["id"], message)
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        helper_hub.disconnected(device["id"], ws.send_json)


@app.post("/api/agent/command", dependencies=[Depends(require_api_key)])
async def agent_command(body: dict, request: Request):
    from core import people
    command = body.get("command", "").strip()
    source = body.get("source", "")
    caller_id = body.get("caller_id")
    if not command:
        raise HTTPException(status_code=400, detail="Command is required")
    person = _request_person(request)
    if request.headers.get(SESSION_HEADER):
        # Signed in as a person: it's their own console chat. They can't
        # say the message came from someone's Telegram, which would make
        # it that person's.
        source, caller_id = "", ""

    # Records a truncated copy (N3) and runs the agent loop. With a
    # progress id, the console can follow the steps (core/progress.py).
    from core import progress
    from core.agent import run_command
    run_id = body.get("progress_id")
    token = progress.start(run_id, person) if progress.valid(run_id) else None
    try:
        if person == people.OWNER_ID and not request.headers.get(SESSION_HEADER):
            result = await run_command(command, source=source, caller_id=caller_id)
        else:
            result = await run_command(command, source=source, caller_id=caller_id, person=person)
    finally:
        if token is not None:
            progress.finish(token)
    return result


@app.get("/api/agent/progress/{run_id}", dependencies=[Depends(require_api_key)])
async def agent_progress(run_id: str, request: Request):
    """The steps FreeHand has taken so far on a console message: plain
    words for the command box while it waits. Only the person who sent it."""
    from core import progress
    if not progress.valid(run_id):
        raise HTTPException(status_code=400, detail="That isn't a progress id.")
    return progress.get(run_id, _request_person(request))


@app.post("/api/agent/progress/{run_id}/stop", dependencies=[Depends(require_api_key)])
async def agent_stop(run_id: str, request: Request):
    """The Stop button: FreeHand finishes the step it's on, then stops and
    says what it had done. Only the person who sent the message."""
    from core import progress
    if not progress.valid(run_id):
        raise HTTPException(status_code=400, detail="That isn't a progress id.")
    return {"stopping": progress.ask_to_stop(run_id, _request_person(request))}


# ── Long-term memory (Hindsight): what FreeHand remembers ──────────────
# The Memory page lists the facts FreeHand has learned, in plain sentences,
# and lets people correct, forget or add them (core/long_memory.py).

@app.get("/api/memory/status", dependencies=[Depends(require_api_key)])
async def memory_status():
    from core import long_memory
    return await asyncio.to_thread(long_memory.status)


@app.get("/api/memory/banks", dependencies=[Depends(require_api_key)])
async def memory_banks():
    """The memory banks on FreeHand's Hindsight, and which one it uses."""
    from core import long_memory
    return await asyncio.to_thread(long_memory.list_banks)


@app.post("/api/memory/bank", dependencies=[Depends(require_api_key)])
async def memory_choose_bank(request: Request):
    from core import long_memory
    body = await request.json() or {}
    return await asyncio.to_thread(long_memory.choose_bank, str(body.get("bank_id", "")))


@app.get("/api/memory/facts", dependencies=[Depends(require_api_key)])
async def memory_facts(q: str = "", offset: int = 0, limit: int = 50):
    from core import long_memory, people
    out = await asyncio.to_thread(
        long_memory.list_facts, max(1, min(limit, 200)), max(0, offset), q.strip()[:200])
    # Sharing only means something with other people on this FreeHand.
    return {**out, "can_share": len(people.list_people()) > 1}


@app.post("/api/memory/facts", dependencies=[Depends(require_api_key)])
async def memory_add_fact(request: Request):
    from core import long_memory
    body = await request.json()
    text = str((body or {}).get("text", "")).strip()[:2000]
    # Wait for Hindsight, so the new memory is listed when the page reloads.
    result = await asyncio.to_thread(long_memory.retain, text, "Added on the Memory page", True,
                                     bool((body or {}).get("shared")))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.put("/api/memory/facts/{memory_id}", dependencies=[Depends(require_api_key)])
async def memory_update_fact(memory_id: str, request: Request):
    from core import long_memory
    body = await request.json()
    result = await asyncio.to_thread(long_memory.update_fact, memory_id, str((body or {}).get("text", "")))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.delete("/api/memory/facts/{memory_id}", dependencies=[Depends(require_api_key)])
async def memory_forget_fact(memory_id: str):
    from core import long_memory
    result = await asyncio.to_thread(long_memory.forget_fact, memory_id)
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# ── Backups (core/backups.py) ────────────────────────────────────────
# Owner only: not in MEMBER_ROUTES. A backup holds everyone's things.

@contextmanager
def _backup_answers():
    """Not on a hosted FreeHand, and what went wrong in plain words."""
    if _backups.hosted():
        raise HTTPException(status_code=403, detail="Whoever hosts this FreeHand backs it up. Ask them to put one back.")
    try:
        yield
    except _backups.BackupError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/backups", dependencies=[Depends(require_api_key)])
async def backups_overview():
    if _backups.hosted():
        return {"hosted": True}
    return await asyncio.to_thread(_backups.overview)


@app.get("/api/backups/job", dependencies=[Depends(require_api_key)])
async def backups_job():
    return _backups.public_job()


@app.post("/api/backups/daily", dependencies=[Depends(require_api_key)])
async def backups_daily(body: dict):
    with _backup_answers():
        await asyncio.to_thread(_backups.set_daily, (body or {}).get("on") is True)
    return await asyncio.to_thread(_backups.overview)


@app.post("/api/backups/now", dependencies=[Depends(require_api_key)])
async def backups_now():
    with _backup_answers():
        return await asyncio.to_thread(_backups.start_daily_now)


@app.post("/api/backups/file", dependencies=[Depends(require_api_key)])
async def backups_file(body: dict):
    with _backup_answers():
        return await asyncio.to_thread(_backups.start_file, (body or {}).get("password"))


@app.get("/api/backups/file/{job_id}", dependencies=[Depends(require_api_key)])
async def backups_file_save(job_id: str):
    with _backup_answers():
        found = await asyncio.to_thread(_backups.finished_file, job_id)
    if found is None:
        raise HTTPException(status_code=404, detail="That backup file isn't there any more. Make it again.")
    path, name = found
    from starlette.background import BackgroundTask
    return FileResponse(path, media_type="application/octet-stream", filename=name,
                        headers={"Cache-Control": "no-store"}, background=BackgroundTask(_backups.file_was_saved))


@app.post("/api/backups/upload", dependencies=[Depends(require_api_key)])
async def backups_upload(request: Request):
    """The file itself is the request body, written to disk as it comes."""
    with _backup_answers():
        upload, path = await asyncio.to_thread(_backups.upload_path)
    size, whole = 0, False
    try:
        with open(path, "wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > _backups.MAX_UPLOAD:
                    raise HTTPException(status_code=413, detail="That file is too big to be a FreeHand backup.")
                await asyncio.to_thread(out.write, chunk)
        whole = size > 0
    except OSError:
        raise HTTPException(status_code=507, detail="There isn't enough room on the disk for that file.")
    finally:
        if not whole:
            path.unlink(missing_ok=True)
    if not whole:
        raise HTTPException(status_code=400, detail="Choose the backup file first.")
    return {"upload": upload}


@app.post("/api/backups/open", dependencies=[Depends(require_api_key)])
async def backups_open(body: dict):
    body = body or {}
    with _backup_answers():
        return await asyncio.to_thread(_backups.start_opening, str(body.get("upload") or ""), body.get("password"))


@app.post("/api/backups/restore", dependencies=[Depends(require_api_key)])
async def backups_restore(body: dict):
    body = body or {}
    with _backup_answers():
        return await asyncio.to_thread(_backups.start_restore, str(body.get("name") or ""), str(body.get("opened") or ""))


# ── Bringing in ChatGPT and Claude (core/chat_import.py) ─────────────
# Each person's own: it runs as whoever is signed in.

@app.post("/api/imports/chat-export", dependencies=[Depends(require_api_key)])
async def import_chat_export(request: Request):
    """The export file itself is the request body (no form), streamed to
    a temporary file and counted as it comes, so a big one never sits in
    memory and nothing over the limit is kept."""
    import tempfile
    from core import chat_import, people
    person = people.current()
    spool = tempfile.SpooledTemporaryFile(max_size=32 * 1024 * 1024)
    try:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > chat_import.MAX_UPLOAD:
                raise HTTPException(status_code=413, detail="That file is too big to bring in.")
            spool.write(chunk)
        if not size:
            raise HTTPException(status_code=400, detail="Choose the export file first.")

        def work():
            token = people.set_current(person)  # the worker thread runs as them too
            try:
                return chat_import.save(chat_import.read_export(spool))
            finally:
                people.reset(token)
        try:
            return await asyncio.to_thread(work)
        except chat_import.ImportError_ as e:
            raise HTTPException(status_code=400, detail=str(e))
    finally:
        spool.close()


@app.post("/api/imports/memories-text", dependencies=[Depends(require_api_key)])
async def import_memories_text(body: dict):
    from core import chat_import, people
    body = body or {}
    person = people.current()

    def work():
        token = people.set_current(person)
        try:
            return chat_import.save_pasted(str(body.get("source") or ""), str(body.get("text") or "")[:200_000])
        finally:
            people.reset(token)
    try:
        return await asyncio.to_thread(work)
    except chat_import.ImportError_ as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/imports/chat-exports", dependencies=[Depends(require_api_key)])
async def imported_chat_exports():
    from core import chat_import
    return {"imported": chat_import.imported()}


@app.delete("/api/imports/chat-exports/{source}", dependencies=[Depends(require_api_key)])
async def remove_chat_export(source: str):
    from core import chat_import, people
    person = people.current()

    def work():
        token = people.set_current(person)
        try:
            return chat_import.remove(source)
        finally:
            people.reset(token)
    try:
        return await asyncio.to_thread(work)
    except chat_import.ImportError_ as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/memory/sync", dependencies=[Depends(require_api_key)])
async def memory_sync():
    count = sync_vault_to_sqlite()
    return {"status": "synced", "files": count}


@app.get("/api/memory/search", dependencies=[Depends(require_api_key)])
async def memory_search(q: str = "", limit: int = 3):
    if not q.strip():
        return []
    results = search_memory(q, limit=limit)
    return results


@app.get("/api/memory/files", dependencies=[Depends(require_api_key)])
async def memory_files():
    """List vault .md files known to the FTS index (Journal, Threads,
    notes) — the Memory panel's browsing surface. Callers should hit
    /api/memory/sync first (the UI does) so fresh files appear.
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    vault_resolved = VAULT_DIR.resolve()
    try:
        rows = conn.execute(
            "SELECT path, title, updated_at FROM memories "
            "ORDER BY updated_at DESC LIMIT 200"
        ).fetchall()
        # Only offer rows whose file still exists in the vault — stale
        # index entries (e.g. legacy test writes to fake paths like
        # "/agent/command") can never be Opened and 404 noisily.
        from core import people
        out = []
        vault_parent = vault_resolved.parent
        for row in rows:
            candidate = (vault_parent / row["path"]).resolve()
            if candidate.is_file() and candidate.suffix == ".md":
                try:
                    rel = candidate.relative_to(vault_resolved)
                except ValueError:
                    continue
                if people.may_read_vault_file(rel.as_posix()):  # not someone else's
                    out.append(dict(row))
        return out
    finally:
        conn.close()


@app.get("/api/memory/file", dependencies=[Depends(require_api_key)])
async def memory_file(path: str = ""):
    """Read one indexed vault .md file's content for the Memory panel.

    The path must be exactly a relative path that is already in the
    index — resolve()ed locations outside vault/ are rejected, so this
    is no arbitrary-file reader.
    """
    rel = (path or "").strip()
    if not rel:
        raise HTTPException(status_code=400, detail="Missing path parameter")
    vault_resolved = VAULT_DIR.resolve()
    # memories.path entries are stored relative to the project root
    # ("vault/Journal/2026-10.md"), so anchor the candidate at the vault's
    # parent and then prove it lands back inside vault/. Works under the
    # tmp_path monkeypatch too, where vault/ lives somewhere else entirely.
    candidate = (vault_resolved.parent / rel).resolve()
    try:
        inside = candidate.relative_to(vault_resolved)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path escapes the vault")
    from core import people
    if not people.may_read_vault_file(inside.as_posix()):
        # Someone else's file is "not found", like a wrong name.
        raise HTTPException(status_code=404, detail="File not found — try Sync, then search again")
    if candidate.suffix != ".md":
        raise HTTPException(status_code=400, detail="Only .md vault files are readable")
    if not candidate.exists():
        # Index and disk drifted; tell the caller to re-sync.
        raise HTTPException(status_code=404, detail="File not found — try Sync, then search again")
    return {"path": rel, "title": candidate.stem, "content": candidate.read_text(encoding="utf-8", errors="replace")}

# ── Skills (core/skills.py): drafts earn their place ──────────────────

@app.get("/api/skills", dependencies=[Depends(require_api_key)])
async def list_skills():
    """Every skill with its status: draft, active or archived."""
    from core import skills
    return await asyncio.to_thread(skills.scan)


@app.get("/api/skills/{skill_id}", dependencies=[Depends(require_api_key)])
async def read_skill(skill_id: int):
    from core import skills
    s = await asyncio.to_thread(skills.read, skill_id)
    if not s:
        raise HTTPException(status_code=404, detail="No such skill.")
    return s


@app.post("/api/skills/{skill_id}/status", dependencies=[Depends(require_api_key)])
async def set_skill_status(skill_id: int, request: Request):
    from core import skills
    body = await request.json()
    status = str((body or {}).get("status", ""))
    reasons = {"active": "Approved by you", "archived": "Archived by you", "draft": "Restored by you"}
    result = await asyncio.to_thread(skills.set_status, skill_id, status, reasons.get(status, ""))
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.delete("/api/skills/{skill_id}", dependencies=[Depends(require_api_key)])
async def delete_skill(skill_id: int):
    from core import skills
    result = await asyncio.to_thread(skills.delete, skill_id)
    if result.get("error"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@app.post("/api/sweep", dependencies=[Depends(require_api_key)])
async def api_sweep():
    result = await asyncio.to_thread(process_scribble)
    return result


# ── Gateway / Remote Chat Endpoints ────────────────────────────────────────────
#
# Gateway webhooks use their own auth mechanism (bot tokens, HMAC signatures,
# bridge secrets). They DO NOT require X-API-Key — see require_api_key()
# exception list above. Inside each handler we enforce allow_from as the
# second layer (see core/gateway.py).

# Telegram signs nothing, so the webhook must be registered with a
# secret_token (setWebhook ... secret_token=<telegram_webhook_secret>);
# Telegram then sends it back in X-Telegram-Bot-Api-Secret-Token on every
# update. Without this check, anyone who can reach this URL could forge an
# update from an allowed chat_id (chat ids are not secrets). Closed when
# the secret is unset, same as the WhatsApp bridge.
@app.post("/api/gateway/telegram")
async def telegram_webhook(request: Request):
    settings = _load_settings_for_auth()
    expected = str(settings.get("telegram_webhook_secret", "")).strip()
    if not expected:
        return JSONResponse(
            {"error": "telegram_webhook_secret not configured in settings.json"},
            status_code=503,
        )
    provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "").strip()
    if not provided or not _same_secret(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing Telegram secret token")
    try:
        update = await request.json()
    except Exception:
        return {"ok": False, "error": "Invalid JSON"}
    result = await handle_telegram_webhook(update)
    return result


@app.post("/api/gateway/slack")
async def slack_webhook(request: Request):
    signature = request.headers.get("x-slack-signature", "")
    timestamp = request.headers.get("x-slack-request-timestamp", "")
    body = await request.body()
    result = await handle_slack_webhook(body.decode("utf-8"), {
        "x-slack-signature": signature,
        "x-slack-request-timestamp": timestamp,
    })
    status = result.get("status", 200)
    return JSONResponse(content=result, status_code=status)


# N12c: WhatsApp webhook requires X-Bridge-Secret matching settings.bridge_secret.
# The bridge (separate Node.js process) must send this header. If unset, the
# endpoint is closed entirely (returns 503).
@app.post("/api/gateway/whatsapp")
async def whatsapp_webhook(request: Request):
    settings = _load_settings_for_auth()
    expected = settings.get("bridge_secret", "").strip()
    if not expected:
        return JSONResponse(
            {"error": "bridge_secret not configured in settings.json"},
            status_code=503,
        )
    provided = request.headers.get("X-Bridge-Secret", "").strip()
    if not provided or not _same_secret(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Bridge-Secret")

    try:
        data = await request.json()
    except Exception:
        return {"error": "Invalid JSON"}
    remote_jid = data.get("remote_jid", "")
    text = data.get("text", "")
    audio = data.get("audio") if isinstance(data.get("audio"), dict) else None
    if not remote_jid or not (text or audio):
        return {"error": "remote_jid and text (or audio) required"}
    result = await handle_whatsapp_message(
        remote_jid, text, data.get("message_id"), from_self=data.get("from_self") is True,
        audio=audio,
    )
    return result


@app.get("/api/gateway/status", dependencies=[Depends(require_api_key)])
async def gateway_status():
    # In a thread: it asks the WhatsApp bridge how it is, and while that's
    # stopped or starting, the wait held up everyone (Dec 2026).
    return await asyncio.to_thread(get_gateway_status)


@app.post("/api/gateway/whatsapp/power", dependencies=[Depends(require_api_key)])
async def whatsapp_power(request: Request):
    """The console's WhatsApp on/off switch (pauses or resumes the bridge)."""
    from core.gateway import set_whatsapp_power
    body = await request.json() or {}
    return await set_whatsapp_power(body.get("on") is True)


@app.post("/api/gateway/settings", dependencies=[Depends(require_api_key)])
async def gateway_settings(body: dict):
    try:
        return await asyncio.to_thread(update_gateway_settings, body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/gateway/whatsapp/pair", dependencies=[Depends(require_api_key)])
async def whatsapp_pair(body: dict):
    phone = body.get("phone", "").strip()
    if not phone:
        raise HTTPException(status_code=400, detail="phone number required")
    # Only after the owner has said they understand that this isn't an
    # official WhatsApp connection (core/gateway.py, WHATSAPP_RISK_KEY).
    result = await handle_whatsapp_pair(phone, understood=body.get("understood") is True)
    if result.get("error") == "risk_not_accepted":
        raise HTTPException(status_code=400, detail=result["message"])
    return result


# ── Tool Endpoints ─────────────────────────────────────────────────────────────

def _require_readable(path: str) -> None:
    """403 unless the path is inside the vault or settings.allowed_read_dirs."""
    from core.tools.office import check_read_allowed
    denied = check_read_allowed(path)
    if denied:
        raise HTTPException(status_code=403, detail=denied)


@app.get("/api/tools/office/read/docx", dependencies=[Depends(require_api_key)])
async def tool_read_docx(path: str):
    _require_readable(path)
    result = read_docx(path)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@app.post("/api/tools/office/write/docx", dependencies=[Depends(require_api_key)])
async def tool_write_docx(body: dict):
    path = body.get("path", "").strip()
    title = body.get("title", "Untitled").strip()
    content = body.get("content", [])
    if not path:
        raise HTTPException(status_code=400, detail="path is required")
    result = write_docx(path, title, content)
    if "error" in result:
        return result
    return result


@app.get("/api/tools/office/read/xlsx", dependencies=[Depends(require_api_key)])
async def tool_read_xlsx(path: str):
    _require_readable(path)
    result = read_xlsx(path)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@app.post("/api/tools/office/write/xlsx", dependencies=[Depends(require_api_key)])
async def tool_write_xlsx(body: dict):
    path = body.get("path", "").strip()
    data = body.get("data", {})
    if not path:
        raise HTTPException(status_code=400, detail="path is required")
    result = write_xlsx(path, data)
    if "error" in result:
        return result
    return result


@app.get("/api/tools/office/read/pptx", dependencies=[Depends(require_api_key)])
async def tool_read_pptx(path: str):
    _require_readable(path)
    result = read_pptx(path)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@app.post("/api/tools/office/write/pptx", dependencies=[Depends(require_api_key)])
async def tool_write_pptx(body: dict):
    path = body.get("path", "").strip()
    slides = body.get("slides", [])
    if not path:
        raise HTTPException(status_code=400, detail="path is required")
    result = write_pptx(path, slides)
    if "error" in result:
        return result
    return result


@app.post("/api/tools/browser/axtree", dependencies=[Depends(require_api_key)])
async def tool_browser_axtree(body: dict):
    url = body.get("url", "").strip()
    mode = body.get("mode", "headless")
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, lambda: asyncio.run(get_axtree(url, mode=mode)))
    return result


@app.post("/api/tools/browser/text", dependencies=[Depends(require_api_key)])
async def tool_browser_text(body: dict):
    url = body.get("url", "").strip()
    mode = body.get("mode", "headless")
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, lambda: asyncio.run(extract_text(url, mode=mode)))
    return result


@app.post("/api/tools/browser/click", dependencies=[Depends(require_api_key)])
async def tool_browser_click(body: dict):
    url = body.get("url", "").strip()
    selector = body.get("selector", "").strip()
    mode = body.get("mode", "headless")
    if not url or not selector:
        raise HTTPException(status_code=400, detail="url and selector are required")
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, lambda: asyncio.run(click(url, selector, mode=mode)))
    return result


@app.post("/api/tools/browser/fill", dependencies=[Depends(require_api_key)])
async def tool_browser_fill(body: dict):
    url = body.get("url", "").strip()
    selector = body.get("selector", "").strip()
    value = body.get("value", "").strip()
    mode = body.get("mode", "headless")
    if not url or not selector or not value:
        raise HTTPException(status_code=400, detail="url, selector, and value are required")
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, lambda: asyncio.run(fill(url, selector, value, mode=mode)))
    return result


@app.post("/api/tools/browser/navigate", dependencies=[Depends(require_api_key)])
async def tool_browser_navigate(body: dict):
    url = body.get("url", "").strip()
    mode = body.get("mode", "headless")
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, lambda: asyncio.run(navigate(url, mode=mode)))
    return result


@app.post("/api/tools/browser/screenshot", dependencies=[Depends(require_api_key)])
async def tool_browser_screenshot(body: dict):
    url = body.get("url", "").strip()
    mode = body.get("mode", "headless")
    full_page = body.get("full_page", False)
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    import asyncio
    loop = asyncio.get_event_loop()
    result = await loop.run_in_executor(None, lambda: asyncio.run(screenshot(url, mode=mode, full_page=full_page)))
    return result


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "server:app",
        host="0.0.0.0",
        port=8000,
        reload=True
    )


# ── Agent Import Endpoints ─────────────────────────────────────────────────────

@app.get("/api/agents", dependencies=[Depends(require_api_key)])
async def agents_list():
    """List all detected AI agents."""
    return summarize_agents()


@app.post("/api/agents/detect", dependencies=[Depends(require_api_key)])
async def agents_detect():
    """Force re-scan for installed agents."""
    return summarize_agents()


@app.get("/api/agents/imported", dependencies=[Depends(require_api_key)])
async def agents_imported():
    """List all import records."""
    return get_import_status()


@app.post("/api/agents/import", dependencies=[Depends(require_api_key)])
async def agents_import(body: dict):
    """Import from a detected agent."""
    agent_name = body.get("agent", "").strip().lower()
    include_state = body.get("include_state", False)
    include_skills = body.get("include_skills", True)
    overwrite = body.get("overwrite", False)

    detected = detect_agent(agent_name)
    if not detected:
        raise HTTPException(status_code=404, detail=f"Agent not found: {agent_name}")

    vault_dir = Path(__file__).parent / "vault"
    from core.agents.models import ImportOptions
    opts = ImportOptions(
        agent=agent_name,
        include_state=include_state,
        include_skills=include_skills,
        overwrite=overwrite,
    )

    importers = {"hermes": import_hermes, "openclaw": import_openclaw}
    importer = importers.get(agent_name)
    if not importer:
        raise HTTPException(status_code=501, detail=f"No importer for: {agent_name}")

    result = importer(detected, opts, vault_dir)
    manifest_id = record_import(result)

    return {
        "manifest_id": manifest_id,
        "agent": result.agent,
        "files_imported": len(result.files_imported),
        "skills_imported": len(result.skills_imported),
        "state_extracted": result.state_extracted,
        "errors": result.errors,
        "skipped": result.skipped,
    }


@app.post("/api/agents/refresh", dependencies=[Depends(require_api_key)])
async def agents_refresh(request: Request):
    """Bring in what's new or changed from Hermes, OpenClaw and the notes
    folder (core/folders.py). Owner only: not in MEMBER_ROUTES."""
    from core import folders
    try:
        body = await request.json()
    except ValueError:
        body = {}
    try:
        return await asyncio.to_thread(folders.bring_in_new, str((body or {}).get("source") or "all"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/agents/import/preview", dependencies=[Depends(require_api_key)])
async def agents_import_preview(body: dict):
    """Preview an import without writing."""
    agent_name = body.get("agent", "").strip().lower()
    include_state = body.get("include_state", False)

    detected = detect_agent(agent_name)
    if not detected:
        raise HTTPException(status_code=404, detail=f"Agent not found: {agent_name}")

    from core.agents.models import ImportOptions
    from core.agents import preview_hermes, preview_openclaw
    opts = ImportOptions(agent=agent_name, include_state=include_state)

    if agent_name == "hermes":
        return preview_hermes(detected, opts)
    elif agent_name == "openclaw":
        return preview_openclaw(detected, opts)
    else:
        raise HTTPException(status_code=404, detail=f"Unknown agent: {agent_name}")


@app.delete("/api/agents/import/{agent_name}", dependencies=[Depends(require_api_key)])
async def agents_remove(agent_name: str):
    """Remove all imports for an agent. Only the names FreeHand imports
    from: the name becomes a folder to delete, and ".." (sent as %2e%2e)
    was the whole vault (Dec 2026, found by CodeQL)."""
    from core.folders import SOURCES
    if agent_name not in SOURCES:
        raise HTTPException(status_code=404, detail="FreeHand doesn't import from anything called that.")
    vault_dir = Path(__file__).parent / "vault"
    from core.agents import remove_import
    import shutil

    deleted_db = remove_import(agent_name)

    for share in [vault_dir / "imports" / agent_name,
                   vault_dir / "skills" / f"{agent_name}-imports"]:
        if share.exists():
            shutil.rmtree(share)

    return {"deleted": deleted_db or True, "agent": agent_name}
