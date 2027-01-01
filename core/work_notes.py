"""Work notes: what FreeHand did on documents, kept with its reply.

Each message used to start a document job afresh: FreeHand kept only its
replies, not what it had read and saved, so "Go ahead" meant reading the
chapter, the notes and the earlier chapters all over again, and on a long
chapter the steps ran out before any editing. (Chapter 5 of a book, Nov
2026: six "go ahead"s, six reviews, no edits.)

Now each reply that used the work-folder tools keeps a short note: what it
read, what it saved, what didn't work, and whether the steps ran out. The
note goes back to the model with that reply next time (not to the person),
with a reminder to carry on from there rather than start again. And while
a job is under way, the document tools stay on, whatever words the next
message uses ("Make the changes you suggested").
"""
from __future__ import annotations

import json
import re
from typing import Iterable, List, Optional

MARK = "[Work notes"
MAX_LINES = 25
APPS = "In connected apps:"
RAN_OUT = "The steps ran out before this was finished."


def line(name: str, args, content) -> str:
    """One line saying what a work-folder tool did."""
    args = args if isinstance(args, dict) else {}
    try:
        result = json.loads(content) if isinstance(content, str) else {}
    except ValueError:
        result = {}
    if not isinstance(result, dict):
        result = {}
    file = str(args.get("file") or "")
    if result.get("error"):
        return f"{name} {file}: didn't work: {str(result['error'])[:150]}".replace("  ", " ")
    if name == "work_files":
        return "listed the work folder"
    if name == "document_outline":
        said = f"read \"{result.get('file') or file}\""
        show = str(args.get("show") or "text")
        if show != "text":
            said += f" ({show})"
        if args.get("from_paragraph"):
            said += f" from paragraph {args['from_paragraph']}"
        if result.get("paragraph_count"):
            said += f", {result['paragraph_count']} paragraphs"
        if result.get("next_from"):
            said += f"; not all of it: more from paragraph {result['next_from']}"
        return said
    if name == "document_check":
        return f"checked \"{result.get('file') or file}\": {len(result.get('problems') or [])} problem(s)"
    if name == "document_look":
        return f"looked at the pages of \"{file}\""
    saved = result.get("saved_as")
    if saved:
        names = args.get("files") if isinstance(args.get("files"), list) else []
        source = file or ", ".join(str(n) for n in names)
        said = f"{name.replace('document_', '')}: saved \"{saved}\"" + (f" from \"{source}\"" if source else "")
        if isinstance(result.get("changes"), list):
            said += f" ({len(result['changes'])} change(s))"
        if result.get("not_done"):
            said += "; not done: " + "; ".join(str(x) for x in result["not_done"])[:200]
        return said
    if name == "document_picture" and result.get("picture"):
        return f"made the picture \"{result['picture']}\""
    return f"{name} {file}".strip()


def note(log: Iterable[str], out_of_steps: bool) -> str:
    """The note kept with a reply, or "" if no document work was done."""
    lines: List[str] = []
    for entry in log:
        if entry and entry not in lines:
            lines.append(entry)
    if not lines:
        return ""
    if len(lines) > MAX_LINES:
        lines = lines[:5] + [f"... {len(lines) - MAX_LINES + 5} more ..."] + lines[-(MAX_LINES - 6):]
    out = "- " + "\n- ".join(lines)
    if out_of_steps:
        out += "\n" + RAN_OUT
    out += ("\nNext time: if the person agrees or says go ahead, carry on from here. Make the agreed changes "
            "first, on the newest saved copy, in as few document_edit calls as you can (\"paragraphs\" changes "
            "many at once). Don't read again what's listed above; read only the document you're changing, "
            "and only if you need its paragraph numbers.")
    return out


# ── Connected apps and email (31 Dec 2026) ─────────────────────────────
# The same for work in Gmail, WordPress and the rest: "Go" listed the same
# 800 emails again, seven times. A note says what was done and how far it
# got, never what an email or page said.

_PAGE_KEYS = ("pageToken", "page_token", "nextLink", "cursor", "after", "offset", "page")
_NEXT_KEYS = ("nextPageToken", "next_page_token", "next_cursor", "nextLink")


def app_step(name: str, args, content) -> Optional[dict]:
    """What one step in a connected app did, or None for other tools."""
    args = args if isinstance(args, dict) else {}
    if name == "app_do":
        from core.tools import apps
        did = f"{apps._display(str(args.get('app') or '').lower())}: {str(args.get('action') or '').replace('_', ' ')}"
        inputs = args.get("inputs") if isinstance(args.get("inputs"), dict) else {}
    elif name in ("clean_up_email", "read_email", "open_email") or name.startswith(("oc_", "co_")):
        did, inputs = name.replace("_", " "), args
    else:
        return None
    try:
        result = json.loads(content) if isinstance(content, str) else {}
    except ValueError:
        result = {}
    result = result if isinstance(result, dict) else {}
    shown = []
    for key, value in inputs.items():
        if key in _PAGE_KEYS or value in (None, "", [], {}):
            continue
        if isinstance(value, (list, dict)):
            value = f"{len(value)} given" if len(value) > 5 or isinstance(value, dict) else ", ".join(map(str, value))
        shown.append(f"{key} {' '.join(str(value).split())[:70]}")
    step = {"did": did, "with": "; ".join(shown)[:200], "found": None, "next": "", "problem": "", "waiting": False,
            "page": next((str(inputs[k]) for k in _PAGE_KEYS if inputs.get(k)), "")}
    if result.get("approval_id"):
        step["waiting"] = result["approval_id"]
        return step
    if result.get("error"):
        step["problem"] = " ".join(str(result.get("tell_the_person") or result["error"]).split())[:120]
        return step
    data = result.get("result") if isinstance(result.get("result"), dict) else result
    if isinstance(data.get("found"), int):
        step["found"] = data["found"]
    else:
        step["found"] = next((len(v) for v in data.values() if isinstance(v, list)), None)
    following = next((str(data[k]) for k in _NEXT_KEYS if data.get(k)), "")
    step["next"] = following if len(following) <= 80 else "more"
    return step


def app_note(steps: Iterable[dict], out_of_steps: bool) -> str:
    """The note for work in connected apps, or "" when there was none."""
    groups: dict = {}
    for s in steps:
        groups.setdefault((s["did"], s["with"]), []).append(s)
    if not groups:
        return ""
    lines = []
    for (did, inputs), same in list(groups.items())[-8:]:
        last, found = same[-1], [s["found"] for s in same if s["found"] is not None]
        said = f"- {did}" + (f" ({inputs})" if inputs else "") + (f", {len(same)} times" if len(same) > 1 else "")
        if last["waiting"]:
            # What they answered is added when the note is used (core/conversation.py).
            said += f": asked for the person's yes (approval {last['waiting']})"
        elif last["problem"]:
            said += f": didn't work: {last['problem']}"
        elif found:
            said += f": {sum(found)} found"
        if last["next"]:
            said += "; not all of it" + (f", the next page is {last['next']}" if last["next"] != "more" else "")
        lines.append(said)
    out = APPS + "\n" + "\n".join(lines)
    if out_of_steps:
        out += "\n" + RAN_OUT
    return out + ("\nThe lists and ids you collected are gone: only this note is kept. If the person says go ahead, "
                  "don't list the same things again: do the next step. For many emails at once use clean_up_email, "
                  "which makes the list itself.")


def _last_note(history: list) -> str:
    for message in reversed(history or []):
        if message.get("role") == "assistant":
            text = str(message.get("content") or "")
            return text[text.find(MARK):] if MARK in text else ""
    return ""


def going_round(history: list, steps: list) -> bool:
    """True when the steps ran out on the same kind of work as last time,
    with nothing to show for it: saying "go" again won't help."""
    before = _last_note(history)
    if not steps or APPS not in before or RAN_OUT not in before.split(APPS, 1)[1]:
        return False
    if any(s["waiting"] for s in steps):
        return False  # it's asked the person something
    # Carrying on from the next page isn't a circle; starting over and
    # getting to that page again is, so only where each kind of step began.
    began: dict = {}
    for s in steps:
        began.setdefault(s["did"], s["page"])
    following = set(re.findall(r"the next page is (\S+)$", before, re.M))
    if following & set(began.values()):
        return False
    lines = [line for line in before.split(APPS, 1)[1].splitlines() if line.startswith("- ")]
    return all(any(line.startswith("- " + s["did"]) for line in lines) for s in steps)


def strip(reply: str) -> str:
    """A reply without any work notes the model copied into it (Nov 2026:
    it imitated them, and Tracy was shown "[Work notes (for you; ...)]")."""
    text = reply or ""
    at = text.find(MARK)
    return text[:at].rstrip() if at >= 0 else text


def as_history(work_note: str) -> str:
    """The note as it's added to the reply in the history sent to the model."""
    if not (work_note or "").strip():
        return ""
    return f"\n\n{MARK}, private: never write these in a reply:\n{work_note}]"


def under_way(history: list) -> bool:
    """True when FreeHand's last reply did document work."""
    text = _last_note(history).split(APPS, 1)[0]
    return "\n- " in text


def groups_under_way(history: list) -> tuple:
    """The tool groups the last reply was working with, so "Go" has them."""
    found = ["work"] if under_way(history) else []
    note = _last_note(history)
    if APPS in note:
        found.append("apps")
        if re.search(r"mail|outlook", note.split(APPS, 1)[1], re.I):
            found.append("email")
    return tuple(found)
