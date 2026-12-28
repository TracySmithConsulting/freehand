"""What went wrong, kept in a file (Dec 2026).

FreeHand's warnings and errors used to go only to the container's own
output, which few people know how to read and which starts again with each
update. They're now also kept in ``vault/.logs/freehand.log``: up to four
files of 2 MB, the oldest dropped first. The owner can save them as one
file from the Settings page, to send to whoever helps them.

Only warnings and errors go in, and anything that looks like a key or
password is taken out first. The folder is left out of backups, and
nobody's tools can read it (core/people.py).
"""
from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

FOLDER = ".logs"
NAME = "freehand.log"
MAX_BYTES = 2 * 1024 * 1024
OLDER_FILES = 3

log = logging.getLogger("freehand.log")

_handlers: list[tuple[logging.Logger, logging.Handler]] = []

_SECRETS = (
    # Telegram puts the bot's token in its web addresses.
    (re.compile(r"\b(bot)?\d{6,}:[A-Za-z0-9_-]{30,}"), "[key removed]"),
    (re.compile(r"\b(sk-|AIza|gh[pousr]_|github_pat_|xox[abeprs]-|xapp-|ak_)[A-Za-z0-9_-]{10,}"), "[key removed]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(\.[A-Za-z0-9_-]*)?"), "[key removed]"),
    (re.compile(r"(\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]{8,}", re.I), r"\1[key removed]"),
    # password=..., "api_key": "...", ?code=...
    (re.compile(r"""((?:password|passwd|passcode|secret|token|api[_-]?key|x-api-key|authorization|[?&](?:key|code))"""
                r"""["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;&"'}\])]+)""", re.I), r"\1[removed]"),
    (re.compile(r"(://[^/\s:@]+:)[^/\s@]+(@)"), r"\1[removed]\2"),
)


def without_secrets(text: str) -> str:
    for pattern, instead in _SECRETS:
        text = pattern.sub(instead, text)
    return text


class _Format(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return without_secrets(super().format(record))


def _folder() -> Path:
    from core import database
    return Path(database.VAULT_DIR) / FOLDER


def start() -> None:
    """Begin keeping the log. FreeHand works the same if it can't."""
    stop()
    # Python prints warnings by itself only while nothing else listens, so
    # with a file listening, the container's output needs its own handler.
    shown = logging.StreamHandler()
    shown.setLevel(logging.WARNING)
    shown.setFormatter(_Format("%(levelname)s:     %(name)s: %(message)s"))
    _listen(logging.getLogger(), shown)
    try:
        folder = _folder()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / NAME
        kept = RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=OLDER_FILES, encoding="utf-8")
        for private, mode in ((folder, 0o700), (path, 0o600)):
            try:
                os.chmod(private, mode)
            except OSError:
                pass
    except OSError as e:
        log.warning("FreeHand can't keep its log file: %s", e)
        return
    kept.setLevel(logging.WARNING)
    kept.setFormatter(_Format("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _listen(logging.getLogger(), kept)
    # The web server keeps its own messages, a crash while answering among
    # them, from the main logger. The container's output has them already.
    if not logging.getLogger("uvicorn").propagate:
        _listen(logging.getLogger("uvicorn"), kept)


def _listen(logger: logging.Logger, handler: logging.Handler) -> None:
    logger.addHandler(handler)
    _handlers.append((logger, handler))


def stop() -> None:
    while _handlers:
        logger, handler = _handlers.pop()
        logger.removeHandler(handler)
        handler.close()


def text() -> str:
    """Everything kept, oldest first; "" if nothing has gone wrong."""
    parts = []
    for n in range(OLDER_FILES, -1, -1):
        path = _folder() / (f"{NAME}.{n}" if n else NAME)
        try:
            parts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return "".join(parts)
