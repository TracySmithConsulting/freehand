"""Web pages after private reading (security pass 2, C5).

FreeHand reads documents, email and connected accounts, and opens web
pages, without asking.
Text it reads (a web page, an email) could try to trick it into opening
an address with a private document's words in it, which would send them
to whoever runs that site. So once a request has read a document or an
email, opening a web page asks first, once. Approving allows web pages
in that chat for GRANT_MINUTES, so the person says "carry on" and the
work goes ahead without asking again.

Not asked: an address on a website the person named in their own
message, and web searches (they go to the search service, not to a site
chosen by what was read).
"""
from __future__ import annotations

import time
from typing import Optional
from urllib.parse import urlsplit

TOOL = "open_pages_after_reading"  # the approval's name (core/security.py)
GRANT_MINUTES = 30

# Tools that read the person's own documents or email.
PRIVATE_READS = frozenset({
    "work_files", "work_delete", "document_outline", "document_check", "document_edit", "document_clean",
    "document_combine", "document_create", "document_fix_accessibility", "document_look",
    "document_save_pdf", "document_make_book", "document_picture",
    "read_docx", "read_xlsx", "read_pptx", "read_text_file",
    "read_email", "open_email", "clean_up_email", "read_sheets", "read_sheet_range", "walkthrough_report",
    "list_calendar_events", "list_folder",
})

# Tools for the person's connected accounts (email, files, chat and the
# rest): OpenConnector's start oc_, Composio's co_. They read private
# things too, so they count as private reading.
CONNECTED_PREFIXES = ("oc_", "co_")


def is_private_read(tool_name: str) -> bool:
    """Whether this tool reads the person's own documents, email or accounts."""
    name = str(tool_name or "")
    return name in PRIVATE_READS or name.startswith(CONNECTED_PREFIXES)

# Where pages are allowed for a while: (person, source, caller_id) -> until.
_grants: dict = {}


def _key(source: str, caller_id: str, person: Optional[str] = None) -> tuple:
    from core import people
    return (person or people.current(), source or "", str(caller_id or ""))


def host_of(url: str) -> str:
    try:
        return (urlsplit(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def named_by_person(url: str, command: str) -> bool:
    """The person named this website in their own message."""
    host = host_of(url)
    if not host:
        return False
    said = (command or "").lower()
    return host in said or (host.startswith("www.") and host[4:] in said)


def granted(source: str, caller_id: str) -> bool:
    until = _grants.get(_key(source, caller_id))
    return bool(until and until > time.time())


def grant(person: str, source: str, caller_id: str) -> None:
    _grants[_key(source, caller_id, person)] = time.time() + GRANT_MINUTES * 60


def needs_ok(url: str, command: str, source: str, caller_id: str) -> bool:
    """Whether opening this page, after private reading, must ask first."""
    return not named_by_person(url, command) and not granted(source, caller_id)


def describe(url: str) -> str:
    host = host_of(url) or "a web page"
    return (f"Open web pages after reading your documents or email (first: {host}). "
            f"Approving allows web pages in this chat for {GRANT_MINUTES} minutes.")


def waiting(url: str, hint: str) -> str:
    host = host_of(url) or "a web page"
    return (f"FreeHand has read the person's documents or email in this request, so it asks before "
            f"opening web pages, in case something it read was trying to send their words to a website. "
            f"The page is on {host}. {hint} After approving, they say carry on: web pages are then "
            f"allowed in this chat for {GRANT_MINUTES} minutes.")
