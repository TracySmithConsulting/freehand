"""The Helper's commands, as plain text a screen reader can read.

    python3 -m freehand_helper pair [--server ADDRESS] [--name NAME] [--code CODE]
    python3 -m freehand_helper run
    python3 -m freehand_helper status
    python3 -m freehand_helper unpair

Run them from the `helper/linux` folder. `run` opens the Helper's window and connects to
FreeHand; it answers until the window is closed. Early: it can only look, never click or type.
"""
from __future__ import annotations

import socket
import sys
from typing import Callable

from . import address as addresses
from .pairing import PairingFailed, pair, post_json
from .settings import Store

USAGE = __doc__.split("\n\n", 1)[1].rsplit("\n\n", 1)[0]


def _option(args: list, flag: str) -> str | None:
    """The value after `flag`, removing both from `args`. Returns None if the flag is absent."""
    if flag not in args:
        return None
    i = args.index(flag)
    if i + 1 >= len(args) or args[i + 1].startswith("--"):
        raise ValueError(f"{flag} needs a value after it.")
    value = args[i + 1]
    del args[i:i + 2]
    return value


def _yes(answer: str) -> bool:
    return answer.strip().lower() in ("y", "yes")


def _run(argv: list | None = None, *, store: Store | None = None, ask: Callable = input,
         post: Callable = post_json, say: Callable = print) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        say(USAGE)
        return 0 if args else 2
    command, rest = args[0], args[1:]
    store = store or Store()

    if command == "status":
        s = store.load()
        say(f'Paired with FreeHand at {s.server} as "{s.name}".' if s.paired and store.token()
            else "Not paired. Run: python3 -m freehand_helper pair")
        return 0

    if command == "run":
        if rest:
            say(f"I don't understand '{rest[0]}'.\n{USAGE}")
            return 2
        if not (store.load().paired and store.token()):
            say("Not paired. Run: python3 -m freehand_helper pair")
            return 1
        from .connection import missing_library
        missing = missing_library()
        if missing:
            say(missing)
            return 1
        from .window import GtkUnavailable, run
        try:
            return run(store)
        except GtkUnavailable as problem:
            say(str(problem))
            return 1

    if command == "unpair":
        if not store.load().paired:
            say("This computer is not paired.")
            return 0
        if not _yes(ask("Unpair this computer? FreeHand won't be able to reach it until you pair it again. [y/N] ")):
            say("Nothing changed.")
            return 0
        if store.forget():
            say("Unpaired.")
        else:
            say("Unpaired, but the keyring would not let go of this computer's key. To remove it yourself, "
                "open Passwords and Keys and delete \"FreeHand Helper\".")
        return 0

    if command != "pair":
        say(f"I don't know the command '{command}'.\n{USAGE}")
        return 2

    try:
        server_text, name, code = _option(rest, "--server"), _option(rest, "--name"), _option(rest, "--code")
    except ValueError as err:
        say(str(err))
        return 2
    if rest:
        say(f"I don't understand '{rest[0]}'.\n{USAGE}")
        return 2

    current = store.load()
    server_text = server_text or ask(f"FreeHand's address{f' (Enter for {current.server})' if current.server else ''}: ").strip() or current.server
    checked = addresses.check_address(server_text)
    if checked.verdict == addresses.REFUSE:
        say(checked.message)
        return 1
    if checked.verdict == addresses.ASK and not _yes(ask(checked.message + " Pair without encryption anyway? [y/N] ")):
        say("Nothing changed.")
        return 1
    name = name or current.name or socket.gethostname()
    code = code or ask("The code FreeHand shows (like 734-219): ")
    try:
        paired = pair(checked.url, code, name, post)
        store.save(paired.settings, paired.token)
    except PairingFailed as err:
        say(f"Pairing didn't work. {err}")
        return 1
    except OSError as err:
        say(f"Pairing worked, but this computer could not keep its key ({err}). Nothing was saved.")
        return 1
    say(f'Paired with FreeHand as "{paired.settings.name}". Start it with: python3 -m freehand_helper run')
    return 0


def main(argv: list | None = None, *, store: Store | None = None, ask: Callable = input,
         post: Callable = post_json, say: Callable = print) -> int:
    try:
        return _run(argv, store=store, ask=ask, post=post, say=say)
    except (EOFError, KeyboardInterrupt):
        say("\nNothing changed.")  # Ctrl+D or Ctrl+C at a question
        return 1
