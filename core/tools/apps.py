"""The person's connected apps: any app connected in OpenConnector.

OpenConnector has thousands of apps, so FreeHand can't have a tool of its
own for each. Before December 2026 only six had one (Gmail, Google
Calendar, Google Sheets, Outlook, Outlook Calendar, Zoom): Tracy connected
WordPress and FreeHand still couldn't post to her blog. It tried a
workaround through the workbench and asked her to type her WordPress
password into the chat, which must never happen.

So two tools work for every connected app:

- ``app_actions``: what a connected app can do (OpenConnector says, for
  each action, whether it only reads, writes, or deletes), and what an
  action needs.
- ``app_do``: do one. Reading just happens. Writing or deleting asks the
  person first, at every permission level, saying what goes where
  (core/agent.py). The app's password or key stays in OpenConnector: the
  AI never sees it.

An app with no actions in OpenConnector yet: FreeHand says so, with a
ready-made request to OpenConnector's makers.

Accounts follow core/accounts.py: FreeHand uses only accounts the person
talking may use. A member changes a shared account only through the
owner; a child doesn't change anything through an app.
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
from typing import Optional

TOOLS = ("app_actions", "app_do")
OC_ISSUES = "https://github.com/oomol-lab/open-connector/issues/new"
WRITE_KINDS = ("write", "destructive")
PREVIEW = 300

# FreeHand's own tools already cover these, in plain words (core/tools/integrations.py).
OWN_TOOLS = {"gmail": "email", "outlook": "email", "googlecalendar": "calendar",
             "outlook_calendar": "calendar", "zoom": "zoom", "googlesheets": "sheets"}


def _person() -> str:
    from core import people
    return people.current()


def connected(person: Optional[str] = None) -> list:
    """The apps this person may use: [{"app", "account", "name"}]."""
    from core import accounts
    from core.oauth import open_connector
    person = person or _person()
    out = []
    try:
        # Asked on every message (wanted()), so kept for half a minute.
        found = open_connector._cached("apps:accounts", open_connector.list_accounts) or []
    except Exception:
        found = []
    for a in found:
        app, account = str(a.get("service") or ""), str(a.get("label") or "default")
        if app and accounts.may_use(accounts.key("oc", app, account), person):
            out.append({"app": app, "account": account, "name": _display(app)})
    return out


# Names spelled the way their makers spell them; others are title-cased.
NAMES = {"wordpress": "WordPress", "github": "GitHub", "gitlab": "GitLab", "hubspot": "HubSpot",
         "woocommerce": "WooCommerce", "youtube": "YouTube", "linkedin": "LinkedIn", "clickup": "ClickUp",
         "mailchimp": "Mailchimp", "googledrive": "Google Drive", "googledocs": "Google Docs",
         "googlesheets": "Google Sheets", "googlecalendar": "Google Calendar", "onedrive": "OneDrive",
         "sharepoint": "SharePoint", "whatsapp": "WhatsApp", "tiktok": "TikTok", "pi_hole": "Pi-hole"}


def _display(app: str) -> str:
    if app in NAMES:
        return NAMES[app]
    return app.replace("_", " ").title() if app.islower() else app


def _account(app: str, account: str = "") -> tuple[Optional[dict], Optional[str]]:
    app = (app or "").strip().lower()
    mine = [c for c in connected() if c["app"] == app]
    if not mine:
        names = sorted({c["app"] for c in connected()})
        return None, (f"{_display(app) or 'That app'} isn't connected for you. The person can connect it under "
                      f"Connections." + (f" Connected now: {', '.join(names)}." if names else ""))
    if account:
        chosen = next((c for c in mine if c["account"].lower() == account.strip().lower()), None)
        if not chosen:
            return None, (f"There's no {_display(app)} account called {account}. "
                          f"There is: {', '.join(c['account'] for c in mine)}.")
        return chosen, None
    if len(mine) > 1:
        return None, (f"There's more than one {_display(app)} account ({', '.join(c['account'] for c in mine)}): "
                      "say which.")
    return mine[0], None


def _actions(app: str) -> list:
    from core.oauth import open_connector
    try:
        return open_connector._cached(f"apps:actions:{app}", lambda: open_connector.get_service_actions(app)) or []
    except Exception:
        return []


def request_link(app: str) -> str:
    """A ready-made request to OpenConnector's makers for an app's actions."""
    title = f"Actions for {_display(app)}"
    body = (f"I've connected {_display(app)} in OpenConnector, but it has no actions yet, so my assistant "
            f"(FreeHand) can't use it. Could you add actions for {_display(app)}? What I'd like to do with it: ")
    return OC_ISSUES + "?" + urllib.parse.urlencode({"title": title, "body": body})


def _short_schema(schema: dict) -> dict:
    props = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    out = {}
    for name, p in list(props.items())[:40]:
        if not isinstance(p, dict):
            continue
        entry = {"type": p.get("type", "")}
        if p.get("description"):
            entry["description"] = str(p["description"])[:200]
        if p.get("enum"):
            entry["one_of"] = p["enum"][:20]
        if name in required:
            entry["required"] = True
        out[name] = entry
    return out


def app_actions(app: str, action: str = "", find: str = "") -> dict:
    chosen, problem = _account(app)
    if problem and not (chosen or "more than one" in problem):
        return {"error": problem}
    app = (app or "").strip().lower()
    acts = _actions(app)
    if not acts:
        return {"app": app, "actions": [], "note": (
            f"OpenConnector has no actions for {_display(app)} yet, so FreeHand can't use it. The person can ask "
            "OpenConnector's makers to add them, with this ready-made request (it opens GitHub; they can say "
            "what they'd like to do with it before sending)."), "request_link": request_link(app)}
    if action:
        found = next((a for a in acts if a.get("name") == action or a.get("id") == action), None)
        if not found:
            return {"error": f"{_display(app)} has no action called {action}. Ask app_actions for the list."}
        return {"app": app, "action": found["name"], "kind": found.get("operationType", "read"),
                "description": found.get("description", ""), "inputs": _short_schema(found.get("inputSchema"))}
    words = [w for w in (find or "").lower().split() if w]
    listed = [{"action": a["name"], "kind": a.get("operationType", "read"), "description": str(a.get("description", ""))[:160]}
              for a in acts if not words or any(w in (a["name"] + " " + str(a.get("description", ""))).lower()
                                                 for w in words)]
    if words and 0 < len(listed) <= 3:
        # A narrow search: what each needs too, saving a step (and the
        # whole conversation sent again with it).
        by_name = {a["name"]: a for a in acts}
        for entry in listed:
            entry["inputs"] = _short_schema(by_name[entry["action"]].get("inputSchema"))
    out = {"app": app, "actions": listed[:80], "total": len(acts)}
    if app in OWN_TOOLS:
        out["note"] = f"FreeHand's own {OWN_TOOLS[app]} tools do this in plainer words; use them when they fit."
    return out


def _find_action(app: str, action: str) -> Optional[dict]:
    return next((a for a in _actions(app) if a.get("name") == action or a.get("id") == f"{app}.{action}"), None)


# The inputs a person cares about most, said first.
FIRST = ("title", "name", "subject", "to", "status")
STATUS_WORDS = {"publish": "It goes live straight away.", "draft": "It's saved as a draft, not published.",
                "future": "It's scheduled to go live later.", "private": "Only you can see it (private).",
                "pending": "It waits for review before going live."}


def _shown(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, str) and re.search(r"<(p|h\d|ul|ol|li|a|br|div|strong|em)\b", text, re.I):
        # A web page's code (a post's content): said as its words.
        text = html.unescape(re.sub(r"<[^<>]+>", " ", text))
        text = " ".join(text.split())
    if len(text) > PREVIEW:
        return text[:PREVIEW].rstrip() + f"... ({len(text)} characters)"
    return text


def ask_first(args: dict) -> Optional[dict]:
    """For core/agent.py: None when it just happens (reading); {"ask"} for
    writing or deleting; {"refuse"} when it mustn't happen."""
    from core import accounts, children, people
    a = dict(args or {})
    app = str(a.get("app") or "").strip().lower()
    chosen, problem = _account(app, str(a.get("account") or ""))
    if problem:
        return {"refuse": problem}
    found = _find_action(app, str(a.get("action") or ""))
    if not found:
        return {"refuse": f"{_display(app)} has no action called {a.get('action')}. Ask app_actions for the list."}
    kind = found.get("operationType", "read")
    if kind not in WRITE_KINDS:
        return None
    person = people.current()
    if children.is_child(person):
        return {"refuse": "Children can't change things in connected apps. A parent can do it."}
    whose = accounts.owner_of(accounts.key("oc", app, chosen["account"]))
    if person != people.OWNER_ID and whose != person:
        return {"refuse": (f"The {_display(app)} account {chosen['account']} is shared, so only the owner can "
                           "change things in it.")}
    inputs = a.get("inputs") if isinstance(a.get("inputs"), dict) else {}
    keys = [k for k in FIRST if k in inputs] + [k for k in inputs if k not in FIRST]
    lines = []
    for k in keys[:15]:
        v = inputs[k]
        said = STATUS_WORDS.get(str(v).lower()) if k == "status" else None
        lines.append(said or f"{k.replace('_', ' ').capitalize()}: {_shown(v)}")
    listed = "\n".join(lines)
    account = "" if chosen["account"] == "default" else f" (account {chosen['account']})"
    words = (f"{'Delete' if kind == 'destructive' else 'Do this'} in {_display(app)}{account}: "
             f"{found.get('description') or found['name']}\n{listed}")
    if kind == "destructive":
        words += "\nThis can't be undone."
    return {"ask": words.strip()}


def app_do(app: str, action: str, inputs: Optional[dict] = None, account: str = "") -> dict:
    from core.oauth import open_connector
    app = (app or "").strip().lower()
    chosen, problem = _account(app, account)
    if problem:
        return {"error": problem}
    found = _find_action(app, action)
    if not found:
        return {"error": f"{_display(app)} has no action called {action}. Ask app_actions for the list."}
    edge = ask_first({"app": app, "action": action, "account": account, "inputs": inputs})
    if edge and edge.get("refuse"):
        return {"error": edge["refuse"]}
    try:
        result = open_connector.execute_action(found["id"], inputs or {}, connection_name=chosen["account"],
                                               timeout=60.0)
    except Exception as e:
        return {"error": f"OpenConnector couldn't be reached: {str(e)[:150]}"}
    if result is None:
        return {"error": "OpenConnector didn't answer. Check it's running, then try again."}
    if not result.get("ok", False):
        error = result.get("error") or {}
        message = error.get("message") if isinstance(error, dict) else str(error)
        return {"error": f"{_display(app)} said no: {str(message or 'no reason given')[:300]}"}
    return {"app": app, "action": found["name"], "kind": found.get("operationType", "read"),
            "done": True, "result": result.get("data")}


async def use(name: str, args: dict) -> dict:
    import asyncio
    a = dict(args or {})
    if name == "app_actions":
        return await asyncio.to_thread(app_actions, a.get("app", ""), a.get("action", "") or "", a.get("find", "") or "")
    if name == "app_do":
        inputs = a.get("inputs")
        if isinstance(inputs, str):
            try:
                inputs = json.loads(inputs)
            except ValueError:
                return {"error": "inputs must be an object, like {\"title\": \"...\"}."}
        return await asyncio.to_thread(app_do, a.get("app", ""), a.get("action", ""), inputs or {},
                                       a.get("account", "") or "")
    return {"error": f"There's no tool called {name}."}


def wanted(texts) -> bool:
    """Whether the words name one of the person's connected apps (beyond
    the ones FreeHand's own tools cover)."""
    words = " ".join(str(t or "") for t in texts).lower()
    if not words.strip():
        return False
    try:
        apps = {c["app"] for c in connected()}
    except Exception:
        return False
    return any(app not in OWN_TOOLS and (app in words or app.replace("_", " ") in words) for app in apps)


SCHEMAS = {
    "app_actions": {
        "description": ("The person's connected apps (WordPress, Slack, Notion and any other app connected under "
                        "Connections): what an app can do. Each action says whether it reads, writes or deletes. "
                        "Give action to see what it needs. Use this before app_do."),
        "parameters": {"type": "object", "properties": {
            "app": {"type": "string", "description": "The app's id, for example wordpress"},
            "find": {"type": "string", "description": "Words to look for among its actions, for example post"},
            "action": {"type": "string", "description": "One action, to see the inputs it needs"}},
            "required": ["app"]}},
    "app_do": {
        "description": ("Do one action in one of the person's connected apps, for example publish a WordPress post "
                        "(wordpress, create_post). Reading happens straight away; writing or deleting asks the "
                        "person first. The app's password stays in the connection: never ask the person for it."),
        "parameters": {"type": "object", "properties": {
            "app": {"type": "string"},
            "action": {"type": "string", "description": "The action's name from app_actions"},
            "inputs": {"type": "object", "description": "The action's inputs"},
            "account": {"type": "string", "description": "Which account, when there's more than one"}},
            "required": ["app", "action"]}},
}


def _first_link(data, depth: int = 0) -> str:
    if depth > 4:
        return ""
    if isinstance(data, dict):
        for key in ("link", "url", "permalink", "html_url", "web_url"):
            if isinstance(data.get(key), str) and data[key].startswith("http"):
                return data[key]
        values = data.values()
    elif isinstance(data, list):
        values = data[:5]
    else:
        return ""
    for v in values:
        found = _first_link(v, depth + 1)
        if found:
            return found
    return ""


def done_words(result: dict) -> str:
    """After an approved app_do: what happened, in plain words."""
    if not isinstance(result, dict):
        return ""
    if result.get("error"):
        return f"It didn't work: {result['error']}"
    name = _display(str(result.get("app") or "the app"))
    link = _first_link(result.get("result"))
    return f"Done in {name}." + (f" It's at {link}" if link else "")
