"""Cleaning up email: many emails moved to Trash with one question.

31 December 2026: Tracy asked for a clear-out of the Promotions emails in
Gmail. FreeHand listed them a page at a time, one AI step a page, ran out of
steps, lost the list between messages, and began again at every "Go": seven
times, with nothing moved. So the listing is FreeHand's own work now, not
the model's: one step, whatever the number of emails.

``clean_up_email`` does two things:

- ``look``: how many emails match, who sent them, and what the last
  clean-ups did. Changes nothing.
- ``move_to_trash``: makes the list, then asks the person, at every
  permission level (core/agent.py), saying how many, who from and what's
  kept. Only the emails on that list are moved: one that arrives while
  the question waits is left alone.

Nothing is deleted for good. Gmail keeps emails in Trash for 30 days;
Outlook keeps them in Deleted Items. Starred and flagged emails stay,
unless the person picked that very email.

The list is kept here (the emails' ids, never their text) until it's done.
"""
from __future__ import annotations

import contextvars
import json
import re
import secrets
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Optional

TOOL = "clean_up_email"
APPS = {"google": "gmail", "microsoft": "outlook"}
NAMES = {"google": "Gmail", "microsoft": "Outlook"}
BINS = {"google": "Trash", "microsoft": "Deleted Items"}
CATEGORIES = ("promotions", "social", "updates", "forums")
MOST = 5000          # emails in one clean-up
PAGE = 500
LOOK_THROUGH = 20_000  # Outlook: emails read to find the ones that match
SAMPLE = 50          # Gmail: the newest, looked at for who sent them
MOST_PICKED = 25     # emails chosen one by one
KEEP_DAYS = 7        # a question older than this is asked again
WAIT_SECONDS = 20    # after that the rest goes on by itself, with a notice at the end
AT_ONCE = 4          # Outlook allows four requests at a time for a mailbox

_SCHEMA = """
CREATE TABLE IF NOT EXISTS email_cleanups (
    id TEXT PRIMARY KEY,
    person TEXT NOT NULL,
    service TEXT NOT NULL,
    label TEXT NOT NULL,
    what TEXT NOT NULL,
    ids TEXT NOT NULL,
    total INTEGER NOT NULL,
    moved INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'asked',
    created_at TEXT NOT NULL
)"""


class Problem(Exception):
    """Something the person should hear, in plain words."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _conn() -> sqlite3.Connection:
    from core import database
    conn = sqlite3.connect(str(database.DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    return conn


def _person() -> str:
    from core import people
    return people.current()


# ── What the person asked for ──────────────────────────────────────────

def _words(value) -> list:
    """Names, addresses or words, safe to put in a search."""
    if isinstance(value, str):
        value = re.split(r"[,;\n]", value)
    out = []
    for v in value if isinstance(value, (list, tuple)) else []:
        clean = re.sub(r"[^\w@.+&' -]", " ", str(v or ""), flags=re.UNICODE)
        clean = " ".join(clean.split()).strip(" -.")
        if clean and clean.lower() not in (x.lower() for x in out):
            out.append(clean[:80])
    return out[:40]


def _asked(args: dict) -> dict:
    a = args if isinstance(args, dict) else {}
    service = str(a.get("service") or "google").strip().lower()
    service = {"gmail": "google", "outlook": "microsoft"}.get(service, service)
    if service not in APPS:
        raise Problem("Cleaning up works for Gmail and Outlook, not for this account yet.")
    category = str(a.get("category") or "").strip().lower()
    if category and category not in CATEGORIES:
        raise Problem(f"Gmail's categories are {', '.join(CATEGORIES)}.")
    if category and service != "google":
        raise Problem("Only Gmail sorts email into categories such as Promotions. For Outlook, say who the "
                      "emails are from, words in the subject, or how old they are.")
    days = a.get("older_than_days")
    try:
        days = int(days) if days not in (None, "") else 0
    except (TypeError, ValueError):
        raise Problem("older_than_days must be a whole number of days.")
    ids = a.get("ids")
    ids = [ids] if isinstance(ids, str) else ids if isinstance(ids, list) else []
    ids = list(dict.fromkeys(str(i).strip() for i in ids if str(i or "").strip()))
    want = {"service": service, "label": str(a.get("label") or "default").strip() or "default",
            "category": category, "from": _words(a.get("from")), "subject": _words(a.get("subject")),
            "keep": _words(a.get("keep")), "days": max(0, days), "ids": ids}
    if len(ids) > MOST_PICKED:
        raise Problem(f"At most {MOST_PICKED} emails can be chosen one by one. For more, say who they're from, "
                      "words in the subject, how old they are, or a Gmail category.")
    if not (ids or category or want["from"] or want["subject"] or want["days"]):
        raise Problem("Say which emails: who they're from, words in the subject, how old they are, or a Gmail "
                      "category such as promotions. The whole inbox can't be cleared in one go.")
    return want


def _list(words: list) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]


def _describe(want: dict) -> str:
    """'Promotions emails in the inbox from Pinterest, older than 30 days'."""
    said = f"{want['category'].capitalize()} emails in the inbox" if want["category"] else "emails in the inbox"
    if want["from"]:
        said += f" from {_list(want['from'])}"
    if want["subject"]:
        said += f" with {_list(want['subject'])} in the subject"
    if want["days"]:
        said += f", older than {want['days']} day{'' if want['days'] == 1 else 's'}"
    return said


def gmail_query(want: dict) -> str:
    def quoted(word):
        return f'"{word}"' if re.search(r"[^\w@.+]", word) else word

    def any_of(field, words):
        return f"{field}:({' OR '.join(quoted(w) for w in words)})"
    parts = ["in:inbox", "-is:starred"]
    if want["category"]:
        parts.append(f"category:{want['category']}")
    if want["from"]:
        parts.append(any_of("from", want["from"]))
    if want["subject"]:
        parts.append(any_of("subject", want["subject"]))
    if want["days"]:
        parts.append(f"older_than:{want['days']}d")
    for word in want["keep"]:
        parts.append(f"-from:{quoted(word)}")
        if "." in word and " " not in word and "@" not in word:
            parts.append(f"-list:{word}")  # a mailing list's emails come from its members
    return " ".join(parts)


# ── The mailbox, through OpenConnector ─────────────────────────────────

def _run(want: dict, action: str, inputs: dict, again: bool = True):
    from core.oauth import open_connector
    name = NAMES[want["service"]]
    result = None
    for _ in range(2 if again else 1):  # a read that fails is tried once more
        result = open_connector.execute_action(f"{APPS[want['service']]}.{action}", inputs, want["label"], 60.0)
        if result and result.get("ok"):
            return result.get("data") or {}
    if result is None:
        raise Problem("OpenConnector didn't answer. Check that it's running, then try again.")
    error = result.get("error") or {}
    if error.get("code") == "connection_not_found":
        raise Problem(f"No {name} account called '{want['label']}' is connected. See Connections.")
    raise Problem(f"{name} said: {str(error.get('message') or error.get('code') or 'request failed')[:200]}")


def _can_move(want: dict) -> None:
    """Older OpenConnectors can read Outlook but not move its emails."""
    if want["service"] != "microsoft":
        return
    from core.tools import apps
    actions = apps._actions("outlook")
    if actions and not any(a.get("name") == "move_message" for a in actions):
        raise Problem("The OpenConnector on this computer is too old to move Outlook emails: it can only read "
                      "and send them. A newer OpenConnector can. Until then, delete them in Outlook itself.")


def _sender(m: dict) -> str:
    """Who an email is from: their name, or their address."""
    who = m.get("from") if isinstance(m.get("from"), dict) else None
    if who is not None:
        addr = who.get("emailAddress") or {}
        return str(addr.get("name") or addr.get("address") or "").strip()
    text = str(m.get("sender") or m.get("from") or "").strip()
    name = re.sub(r"\s*<[^<>]*>\s*$", "", text).strip().strip('"').strip()
    return name or text.strip("<>")


def _find_gmail(want: dict) -> dict:
    query = gmail_query(want)
    ids, token, more = [], None, False
    while True:
        inputs = {"query": query, "detail": "ids", "maxResults": PAGE}
        if token:
            inputs["pageToken"] = token
        data = _run(want, "fetch_emails", inputs)
        batch = [str(m["messageId"]) for m in data.get("messages") or [] if isinstance(m, dict) and m.get("messageId")]
        ids += batch
        following = data.get("nextPageToken")
        if not batch or not following or following == token:
            break
        if len(ids) >= MOST:
            more = True
            break
        token = following
    ids = list(dict.fromkeys(ids))
    if len(ids) > MOST:
        ids, more = ids[:MOST], True
    newest = []
    if ids:
        data = _run(want, "fetch_emails", {"query": query, "detail": "summary", "maxResults": SAMPLE})
        newest = [m for m in data.get("messages") or [] if isinstance(m, dict)]
    return {"ids": ids, "more": more, "senders": [_sender(m) for m in newest], "looked_at": len(newest)}


def _matches(want: dict, m: dict) -> bool:
    addr = ((m.get("from") or {}).get("emailAddress") or {}) if isinstance(m.get("from"), dict) else {}
    sender = f"{addr.get('name') or ''} {addr.get('address') or ''}".lower()
    subject = str(m.get("subject") or "").lower()
    if (m.get("flag") or {}).get("flagStatus") == "flagged" or any(k.lower() in sender for k in want["keep"]):
        return False
    return ((not want["from"] or any(w.lower() in sender for w in want["from"]))
            and (not want["subject"] or any(w.lower() in subject for w in want["subject"])))


def _find_outlook(want: dict) -> dict:
    inputs = {"mailFolderId": "inbox", "top": PAGE, "orderby": "receivedDateTime desc",
              "select": ["id", "subject", "from", "receivedDateTime", "flag"]}
    if want["days"]:
        before = (_now() - timedelta(days=want["days"])).strftime("%Y-%m-%dT%H:%M:%SZ")
        inputs["filter"] = f"receivedDateTime lt {before}"
    found, seen, more, link = [], 0, False, None
    while True:
        data = _run(want, "list_messages", {"nextLink": link} if link else inputs)
        batch = [m for m in data.get("messages") or [] if isinstance(m, dict) and m.get("id")]
        seen += len(batch)
        found += [m for m in batch if _matches(want, m)]
        following = data.get("nextLink")
        if not batch or not following or following == link:
            break
        if seen >= LOOK_THROUGH or len(found) >= MOST:
            more = True
            break
        link = following
    found = list({m["id"]: m for m in found}.values())[:MOST]
    return {"ids": [m["id"] for m in found], "more": more, "senders": [_sender(m) for m in found],
            "looked_at": len(found), "through": seen if more else 0}


def _find_picked(want: dict) -> dict:
    """Emails chosen one by one: each is looked up, so the question can say
    what it is, from the mailbox and not from the model."""
    from core.tools.integrations import real_id
    ids, lines = [], []
    for given in want["ids"]:
        real = real_id(given) if want["service"] == "microsoft" else given
        m = _run(want, "get_message", {"messageId": real})
        ids.append(real)
        lines.append(f"{_sender(m) or 'Someone'}: {' '.join(str(m.get('subject') or 'no subject').split())[:100]}")
    return {"ids": ids, "more": False, "senders": [], "looked_at": 0, "lines": lines}


def _find(want: dict) -> dict:
    if want["ids"]:
        return _find_picked(want)
    return _find_gmail(want) if want["service"] == "google" else _find_outlook(want)


def _top_senders(found: dict) -> list:
    counts: dict = {}
    for name in found["senders"]:
        name = " ".join(str(name).split())[:60]
        if name:
            counts[name] = counts.get(name, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:8]


def _who_from(found: dict) -> str:
    top = ", ".join(f"{name} ({n})" for name, n in _top_senders(found))
    if not top:
        return ""
    if found["looked_at"] < len(found["ids"]):
        return f"Among the newest {found['looked_at']}: {top}."
    return f"From: {top}."


def _more(found: dict) -> str:
    if found.get("through"):
        return (f"FreeHand looked through the newest {found['through']} emails in the inbox. There may be more "
                "among the older ones.")
    return f"There are more: at most {MOST} go in one clean-up, so the rest can go next time."


# ── Looking, and asking ────────────────────────────────────────────────

def _earlier(want: dict) -> list:
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT what, total, moved, state, created_at FROM email_cleanups WHERE person = ? AND service = ? "
            "AND label = ? ORDER BY created_at DESC LIMIT 3", (_person(), want["service"], want["label"])).fetchall()
    finally:
        conn.close()
    said = {"asked": "waiting for the person's yes, or they said no", "moving": "still moving",
            "done": "finished", "stopped": "stopped partway"}
    return [f"{r['created_at'][:16]}: {r['what']}: {r['moved']} of {r['total']} moved ({said.get(r['state'], '')})"
            for r in rows]


def look(args: dict) -> dict:
    want = _asked(args)
    found = _find(want)
    out = {"account": f"{NAMES[want['service']]} ({want['label']})", "looking_for": _describe(want),
           "found": len(found["ids"]), "from": _who_from(found) or "; ".join(found.get("lines") or []),
           "note": ("Nothing has been moved. To move them, call this again with action move_to_trash and the same "
                    "choices: FreeHand makes the list itself and asks the person. Starred or flagged emails stay.")}
    if found["more"]:
        out["more"] = _more(found)
    earlier = _earlier(want)
    if earlier:
        out["earlier_clean_ups"] = earlier
    return out


def how_it_went(plan: str) -> str:
    """A clean-up the person said yes to, in a sentence for the AI: FreeHand's
    own counts (core/security.py what_became_of)."""
    conn = _conn()
    try:
        row = conn.execute("SELECT service, total, moved, state FROM email_cleanups WHERE id = ? AND person = ?",
                           (plan, _person())).fetchone()
    finally:
        conn.close()
    if not row:
        return "It was started. Use action look to see how it went."
    count = f"{row['moved']} of {row['total']} emails moved to {BINS[row['service']]}"
    return {"done": f"Finished: {count}.",
            "stopped": f"It stopped partway: {count}. Asking for the same clean-up again does the rest.",
            }.get(row["state"], f"It's still moving them by itself, {count} so far. They get a notice when it's done.")


def ask_first(args: dict) -> Optional[dict]:
    """For core/agent.py: None for looking; {"refuse"}; or {"ask", "args"},
    where args carry the list the person is asked about."""
    from core import accounts, children, people
    if str((args or {}).get("action") or "look").strip().lower() == "look":
        return None
    person = people.current()
    try:
        want = _asked(args)
        account = accounts.key("oc", APPS[want["service"]], want["label"])
        refused = accounts.refusal(account)
        if refused:
            raise Problem(refused)
        if children.is_child(person):
            raise Problem("A parent can clean up email. FreeHand doesn't do it for children.")
        if person != people.OWNER_ID and accounts.owner_of(account) != person:
            raise Problem("This email account is shared, so only the owner can clean it up.")
        _can_move(want)
        found = _find(want)
    except Problem as e:
        return {"refuse": str(e)}
    total, bin_name = len(found["ids"]), BINS[want["service"]]
    if not total:
        return {"refuse": f"There are no {_describe(want)} to move. Nothing was changed."
                          + (" " + _more(found) if found["more"] else "")}
    account = NAMES[want["service"]] + ("" if want["label"] == "default" else f" (account {want['label']})")
    emails = f"{total} email{'' if total == 1 else 's'}"
    lines = [f"Move {emails} to {bin_name} in {account}."]
    if want["ids"]:
        lines += [f"- {line}" for line in found["lines"]]
        what = "emails chosen one by one"
    else:
        what = _describe(want)
        lines += [f"Which: {what}.", _who_from(found)]
        if want["keep"]:
            lines.append(f"Kept: anything from {', '.join(want['keep'])}.")
        lines.append("Starred emails stay too." if want["service"] == "google" else "Flagged emails stay too.")
        if found["more"]:
            lines.append(_more(found))
    lines.append("You can get them back: Gmail keeps them in Trash for 30 days." if want["service"] == "google"
                 else "You can get them back from Deleted Items, for as long as Outlook keeps them there.")
    plan = secrets.token_hex(8)
    conn = _conn()
    try:
        conn.execute("DELETE FROM email_cleanups WHERE created_at < ?",
                     ((_now() - timedelta(days=KEEP_DAYS)).isoformat(),))
        conn.execute("INSERT INTO email_cleanups (id, person, service, label, what, ids, total, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (plan, person, want["service"], want["label"], what, json.dumps(found["ids"]), total,
                      _now().isoformat()))
        conn.commit()
    finally:
        conn.close()
    return {"ask": "\n".join(line for line in lines if line), "args": {"action": "move_to_trash", "plan": plan}}


# ── Moving, after the yes ──────────────────────────────────────────────

def _save(plan: str, **values) -> None:
    conn = _conn()
    try:
        conn.execute(f"UPDATE email_cleanups SET {', '.join(k + ' = ?' for k in values)} WHERE id = ?",
                     (*values.values(), plan))
        conn.commit()
    finally:
        conn.close()


def _move_gmail(want: dict, ids: list, plan: str) -> tuple:
    moved = 0
    for i in range(0, len(ids), 1000):
        batch = ids[i:i + 1000]
        try:
            _run(want, "batch_modify_messages", {"messageIds": batch, "addLabelIds": ["TRASH"]})
            if not i:
                # Look at one, rather than take Gmail's word for it.
                first = _run(want, "fetch_message_by_message_id", {"messageId": batch[0], "format": "minimal"})
                if "TRASH" not in (first.get("labelIds") or []):
                    raise Problem("Gmail said yes, but the emails aren't in Trash.")
        except Problem as e:
            return moved, str(e)
        moved += len(batch)
        _save(plan, moved=moved)
    return moved, ""


def _move_outlook(want: dict, ids: list, plan: str) -> tuple:
    moved, failed, why = 0, 0, ""

    def one(real):
        try:
            # Not tried twice: a move that worked gives the email a new id.
            _run(want, "move_message", {"messageId": real, "destinationId": "deleteditems"}, again=False)
            return ""
        except Problem as e:
            return str(e) or "no reason given"
    for i in range(0, len(ids), 20):
        batch = ids[i:i + 20]
        with ThreadPoolExecutor(AT_ONCE) as pool:
            jobs = [pool.submit(contextvars.copy_context().run, one, real) for real in batch]
            problems = [p for p in (j.result() for j in jobs) if p]
        moved += len(batch) - len(problems)
        failed += len(problems)
        why = problems[0] if problems else why
        _save(plan, moved=moved)
        if len(problems) == len(batch):
            break  # none of these worked: stop, rather than fail hundreds of times
    return moved, why if failed else ""


def _result_words(service: str, moved: int, total: int, why: str) -> str:
    bin_name = BINS[service]
    if not why and moved == total:
        return f"Done: {moved} email{'' if moved == 1 else 's'} moved to {bin_name} in {NAMES[service]}."
    return (f"{moved} of {total} emails were moved to {bin_name} in {NAMES[service]}, then it stopped or some "
            f"didn't work. {why} Ask for the same clean-up again to do the rest.")


def move(plan: str) -> dict:
    """Move the emails on a list the person said yes to. Only once."""
    person = _person()
    conn = _conn()
    try:
        row = conn.execute("SELECT * FROM email_cleanups WHERE id = ? AND person = ?",
                           (str(plan or ""), person)).fetchone()
        fresh = row and row["created_at"] > (_now() - timedelta(days=KEEP_DAYS)).isoformat()
        mine = fresh and conn.execute("UPDATE email_cleanups SET state = 'moving' WHERE id = ? AND state = 'asked'",
                                      (row["id"],)).rowcount
        conn.commit()
    finally:
        conn.close()
    if not fresh:
        return {"error": "That list of emails is gone or too old. Ask for the clean-up again."}
    if not mine:
        return {"error": "That clean-up has already been done or started."}
    want = {"service": row["service"], "label": row["label"]}
    ids, total = json.loads(row["ids"]), row["total"]
    outcome: dict = {}
    guard, waiting = threading.Lock(), [True]

    def work():
        moved, why = 0, "Something went wrong."
        try:
            moved, why = (_move_gmail if want["service"] == "google" else _move_outlook)(want, ids, row["id"])
        except Exception as e:
            why = f"Something went wrong: {str(e)[:150]}"
        words = _result_words(want["service"], moved, total, why)
        _save(row["id"], moved=moved, state="stopped" if why else "done", ids="[]")
        with guard:
            outcome.update({"moved": moved, "of": total, "tell_the_person": words})
            if why:
                outcome["not_finished"] = why
            late = not waiting[0]
        if late:
            from core import notices
            notices.add(words, "Email clean-up", person=person)
    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True)
    thread.start()
    thread.join(WAIT_SECONDS)
    with guard:
        if outcome:
            return dict(outcome)
        waiting[0] = False
    return {"started": True, "of": total, "tell_the_person": (
        f"FreeHand is moving {total} emails to {BINS[want['service']]}. It carries on by itself, and leaves you a "
        "notice when it's done.")}


def run_tool(args: dict) -> dict:
    a = args if isinstance(args, dict) else {}
    try:
        if str(a.get("action") or "look").strip().lower() == "look":
            return look(a)
        if not a.get("plan"):
            return {"error": "Moving emails needs the person's yes first."}
        return move(a["plan"])
    except Problem as e:
        return {"error": str(e)}


SCHEMA = {
    "description": ("Clean up Gmail or Outlook: count the inbox emails that match, or move them ALL to Trash "
                    "(Outlook: Deleted Items), thousands in one step. FreeHand makes the list itself, so never "
                    "list or page through emails first. move_to_trash shows the person how many, who from and "
                    "what's kept, and asks before anything moves. Use it whenever they want emails deleted, "
                    "trashed or cleared out, also for one email (give ids from read_email). If they've already "
                    "said what must go, call move_to_trash straight away: that is how they get asked."),
    "parameters": {
        "type": "object",
        "properties": {
            "service": {"type": "string", "enum": ["google", "microsoft"],
                        "description": "google (Gmail) or microsoft (Outlook)"},
            "label": {"type": "string", "description": "The account's name, as for read_email"},
            "action": {"type": "string", "enum": ["look", "move_to_trash"],
                       "description": "look: only count, and say how earlier clean-ups went"},
            "category": {"type": "string", "enum": list(CATEGORIES), "description": "Gmail only"},
            "from": {"type": "array", "items": {"type": "string"},
                     "description": "Senders' names, addresses or domains; any of them"},
            "subject": {"type": "array", "items": {"type": "string"}, "description": "Words in the subject; any of them"},
            "older_than_days": {"type": "integer"},
            "keep": {"type": "array", "items": {"type": "string"},
                     "description": "Senders whose emails must stay, for example example.org"},
            "ids": {"type": "array", "items": {"type": "string"},
                    "description": f"Or up to {MOST_PICKED} single emails, by their ids from read_email"},
        },
        "required": ["service", "action"],
    },
}
