"""Who is in charge: when FreeHand may look, and what Stop does.

Ported from `AskToLook`, `StopHelping` and `Resume` in helper/windows/FreeHandHelper.cs, with
the same rules:

- FreeHand must be allowed before it looks. The person is asked once, in plain words, and a
  yes holds for the rest of the session. A no is not remembered: FreeHand has to ask again.
- Only one question is on the screen at a time, however many requests arrive.
- Stop ends the permission, and FreeHand can neither see nor do anything until Resume.
- A yes that arrives after Stop does not count.

This file has no window. The question is a function (`ask`) that the window supplies, so the
rules can be tested, and read, on their own.
"""
from __future__ import annotations

import threading
from typing import Callable

from .desktop import Refusal

STOPPED = "The person stopped the FreeHand Helper."
SAID_NO = "The person said no to FreeHand looking at their screen."


def look_question(why: str) -> str:
    """What the person is asked, in plain words."""
    return ("FreeHand wants to see what's on your screen.\n\n"
            + (f"Why: {' '.join(why.split())}\n\n" if (why or "").strip() else "")
            + "Allow it to look for the rest of this session? It can't click or type, only look. "
              "You can stop it at any time with the Stop button.")


class Consent:
    def __init__(self, ask: Callable[[str], bool], on_change: Callable[[], None] = lambda: None,
                 log: Callable[[str], None] = lambda text: None):
        self._ask, self._on_change, self._log = ask, on_change, log
        self._state = threading.Lock()  # guards the two flags below
        self._asking = threading.Lock()  # one question at a time
        self._allowed = False
        self._stopped = False
        self._stops = 0  # how many times Stop has been pressed; an answer to an older question is void

    @property
    def allowed(self) -> bool:
        return self._allowed and not self._stopped

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def stops(self) -> int:
        return self._stops

    def require_look(self, why: str = "") -> None:
        """Return if FreeHand may look; raise Refusal, in plain words, if not."""
        if self._stopped:
            raise Refusal(STOPPED)
        if self._allowed:
            return
        with self._asking:
            if self._stopped:
                raise Refusal(STOPPED)
            if self._allowed:  # answered while this request waited its turn
                return
            asked_at = self._stops
            try:
                yes = bool(self._ask(look_question(why)))
            except Exception:
                yes = False  # a question that could not be shown is not a yes
            changed = False
            with self._state:
                if yes and not self._stopped and self._stops == asked_at:  # a Stop since the question voids it
                    self._allowed = changed = True
            if changed:
                self._log("You allowed FreeHand to look for this session.")
                self._on_change()
            elif not self._stopped:
                self._log("You said no to FreeHand looking.")
        if self._stopped or self._stops != asked_at:
            raise Refusal(STOPPED)
        if not self._allowed:
            raise Refusal(SAID_NO)

    def stop(self, why: str = "You pressed Stop.") -> None:
        with self._state:
            self._stopped = True
            self._allowed = False
            self._stops += 1
        self._log("Stopped. " + why)
        self._on_change()

    def resume(self) -> None:
        with self._state:
            self._stopped = False
        self._log("FreeHand can ask to help again.")
        self._on_change()

    def status(self, paired: bool, connection: str = "") -> str:
        """One line for the window: what is happening now."""
        if not paired:
            return "Not paired yet. Run: python3 -m freehand_helper pair"
        if self._stopped:
            return ("Stopped. FreeHand can't see or do anything on this computer. "
                    "Press Resume when you want it back.")
        if self._allowed:
            return "FreeHand is helping: it can see your screen for this session. Press Stop at any time."
        return ("Ready. FreeHand will ask you before it looks at anything. " + connection).strip()


def split_question(question: str) -> tuple[str, str]:
    """The heading and the rest, for a dialog with a heading and a detail text."""
    heading, _, detail = question.partition("\n\n")
    return heading.strip(), detail.strip()
