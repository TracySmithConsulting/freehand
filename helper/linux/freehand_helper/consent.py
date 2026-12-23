"""Who is in charge: when FreeHand may look, and what Stop does.

Ported from `AskToLook`, `StopHelping` and `Resume` in helper/windows/FreeHandHelper.cs, with
the same rules:

- FreeHand must be allowed before it looks. The person is asked once, in plain words, and a
  yes holds for the rest of the session. A no is not remembered: FreeHand has to ask again.
- Only one question is on the screen at a time, however many requests arrive.
- Stop ends the permission, and FreeHand can neither see nor do anything until Resume.
- A yes that arrives after Stop does not count.
- Closing the Helper answers any open question with No, and asks nothing more.
- A window whose title or program looks like it holds passwords or secret keys is asked about
  again, by name and with a warning, even when looking is allowed (design note, "Passwords").
  A yes there is for that one look only. The words are the Windows Helper's `SecretWords`, and
  the names of the usual Linux password managers.

This file has no window. The question is a function (`ask`) that the window supplies, so the
rules can be tested, and read, on their own.
"""
from __future__ import annotations

import threading
import unicodedata
from typing import Callable

from .desktop import Refusal

STOPPED = "The person stopped the FreeHand Helper."
CLOSING = "The FreeHand Helper is closing."
SAID_NO = "The person said no to FreeHand looking at their screen."
SAID_NO_SECRET = "The person said no to FreeHand reading that window."

# From `SecretWords` in helper/windows/FreeHandHelper.cs, then Linux password managers.
SECRET_WORDS = (".env", "password", "passwd", "secret", "credential", "token", "api key", "apikey",
                "api_key", ".pem", ".key", "id_rsa", "id_ed25519", "wallet", "keystore", "vault", "2fa",
                "recovery code", "backup code",
                "keepass", "bitwarden", "1password", "seahorse", "authenticator", "keyring")


def _plain(text: str) -> str:
    """The text as it reads: invisible characters (a soft hyphen, a zero-width space) taken out,
    look-alike forms folded (full-width letters, accents), lower case."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Cc", "Mn")).casefold()


def looks_secret(text: str) -> bool:
    text = _plain(text)
    return any(word in text for word in SECRET_WORDS)


def _line(text: str, limit: int = 200) -> str:
    """One line for the question: no line breaks or invisible characters, and not so long that it
    pushes the rest of the question off the dialog."""
    text = " ".join("".join(c for c in (text or "") if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs")).split())
    return text if len(text) <= limit else text[:limit] + "..."


def look_question(why: str) -> str:
    """What the person is asked, in plain words."""
    return ("FreeHand wants to see what's on your screen.\n\n"
            + (f"Why: {_line(why)}\n\n" if _line(why) else "")
            + "Allow it to look for the rest of this session? It can't click or type, only look. "
              "You can stop it at any time with the Stop button.")


def careful_question(title: str, why: str) -> str:
    """Asked before reading a window that looks like it holds secrets, even once looking is allowed."""
    return (f'CAREFUL: "{_line(title)}" looks like a window with passwords or secret keys.\n\n'
            + (f"Why FreeHand wants to read it: {_line(why)}\n\n" if _line(why) else "")
            + "Allow FreeHand to read this window, just this once? Only allow this if you're sure.")


class Consent:
    def __init__(self, ask: Callable[[str], bool], on_change: Callable[[], None] = lambda: None,
                 log: Callable[[str], None] = lambda text: None):
        self._ask, self._on_change, self._log = ask, on_change, log
        self._state = threading.Lock()  # guards the two flags below
        self._asking = threading.Lock()  # one question at a time
        self._allowed = False
        self._stopped = False
        self._noes = 0  # how many times the person has said no to being allowed
        self._stops = 0  # how many times Stop has been pressed; an answer to an older question is void
        self._closed = threading.Event()

    @property
    def allowed(self) -> bool:
        return self._allowed and not self._stopped

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def stops(self) -> int:
        return self._stops

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self) -> None:
        """The Helper is closing: an open question is answered No, and nothing more is asked."""
        self._closed.set()

    def _put(self, question: str) -> bool:
        """Ask, and wait for the answer or for closing, whichever comes first.

        The question runs on its own daemon thread, so a question nobody answers cannot keep the
        Helper's process alive after it closes.
        """
        if self._closed.is_set():
            return False
        answer: dict = {}
        done = threading.Event()

        def put() -> None:
            try:
                answer["yes"] = bool(self._ask(question))
            except Exception:
                answer["yes"] = False  # a question that could not be shown is not a yes
            finally:
                done.set()
        threading.Thread(target=put, name="freehand-question", daemon=True).start()
        while not done.wait(0.05):
            if self._closed.is_set():
                return False
        return answer.get("yes", False) and not self._closed.is_set()

    def require_look(self, why: str = "") -> None:
        """Return if FreeHand may look; raise Refusal, in plain words, if not."""
        if self._closed.is_set():
            raise Refusal(CLOSING)
        if self._stopped:
            raise Refusal(STOPPED)
        if self._allowed:
            return
        noes_at = self._noes
        with self._asking:
            if self._noes != noes_at:  # a no came while this request waited its turn: it is the same no
                raise Refusal(SAID_NO)
            if self._closed.is_set():
                raise Refusal(CLOSING)
            if self._stopped:
                raise Refusal(STOPPED)
            if self._allowed:  # answered while this request waited its turn
                return
            asked_at = self._stops
            yes = self._put(look_question(why))
            changed = False
            with self._state:
                if yes and not self._stopped and self._stops == asked_at:  # a Stop since the question voids it
                    self._allowed = changed = True
            if changed:
                self._log("You allowed FreeHand to look for this session.")
                self._on_change()
            elif not self._stopped and not self._closed.is_set():
                self._noes += 1
                self._log("You said no to FreeHand looking.")
        if self._closed.is_set():
            raise Refusal(CLOSING)
        if self._stopped or self._stops != asked_at:
            raise Refusal(STOPPED)
        if not self._allowed:
            raise Refusal(SAID_NO)

    def require_careful_look(self, title: str, why: str = "") -> None:
        """Ask about this one window, whatever was allowed before; raise Refusal unless the answer is yes."""
        if self._closed.is_set():
            raise Refusal(CLOSING)
        if self._stopped:
            raise Refusal(STOPPED)
        with self._asking:
            if self._closed.is_set():
                raise Refusal(CLOSING)
            if self._stopped:
                raise Refusal(STOPPED)
            asked_at = self._stops
            yes = self._put(careful_question(title, why))
        if self._closed.is_set():
            raise Refusal(CLOSING)
        if self._stopped or self._stops != asked_at:
            raise Refusal(STOPPED)
        if not yes:
            self._log(f'You said no to FreeHand reading "{title}".')
            raise Refusal(SAID_NO_SECRET)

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
            return ("FreeHand is helping: it can see your screen for this session. Press Stop at any time. "
                    + connection).strip()
        return ("Ready. FreeHand will ask you before it looks at anything. " + connection).strip()


def split_question(question: str) -> tuple[str, str]:
    """The heading and the rest, for a dialog with a heading and a detail text."""
    heading, _, detail = question.partition("\n\n")
    return heading.strip(), detail.strip()
