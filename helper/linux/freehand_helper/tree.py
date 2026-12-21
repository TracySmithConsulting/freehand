"""Write a window as indented text, in the same format as the Windows Helper.

One element per line, two spaces of indent for each level of nesting:

    #1 window "Notes"
      #2 toolbar (no name)
        #3 button "Save" [focus] shortcut=Ctrl+S
        #4 edit "Title" value="Shopping"
      #5 edit "Password" [password, hidden]

This follows `Look.Walk` and `Look.Describe` in helper/windows/FreeHandHelper.cs
(Tracy's decision: copy the Windows format exactly), with the same limits, so
the cost to the AI is the same. The numbers (#1, #2 ...) are how a later stage
will say which element to click, so `TreeResult.seen` keeps the elements in
numbered order.

Passwords. A password field is written `[password, hidden]` and its value is
never read, not even to be thrown away. Nothing inside it is read either: its
children are never visited, because a program may put the typed text in one. That is checked by a test whose fake
password field fails if anything asks for its value. One further case is
caught after reading: some programs mask a text box (GTK's "invisible" entry)
without giving it the password role, and AT-SPI then shows only bullets. Text
that is nothing but bullets or stars is written as hidden too. The toolkit
has already masked it, so no secret is in what was read.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .desktop import Element, Refusal
from .roles import CHOICE_ROLES, CONTAINER_WORDS, EDIT_WORDS, TOGGLE_ROLES, windows_word

MAX_NODES = 600
MAX_CHARS = 7000
MAX_DEPTH = 30
MAX_NAME = 120
MAX_VALUE = 200
MAX_SECONDS = 20  # a program that stops answering must not hold the Helper up

# Some programs hide what is typed without using the password role. Until that
# is checked in more programs, a text box whose name has one of these words is
# treated as hidden too: when in doubt, hide.
PASSWORD_WORDS = ("password", "passwd", "passphrase", "passcode")

# What toolkits draw in place of hidden characters.
MASK_CHARS = frozenset("\u2022\u25cf\u25cb\u2217\u00b7*")

CUT_NOTE = "Only part of the window is shown: it's large, or slow to answer. Ask about a smaller part."


class TreeError(Refusal):
    """The window itself could not be read."""


@dataclass
class TreeResult:
    text: str
    seen: list = field(default_factory=list)  # elements in #1, #2, ... order
    cut: bool = False


def _clip(text: str, limit: int) -> str:
    text = (text or "").replace("\n", " ").replace("\r", " ")
    return text[:limit] + "..." if len(text) > limit else text


def is_hidden(role: str, word: str, name: str) -> bool:
    """True for a field whose contents must never be read or sent."""
    if role == "password text":
        return True
    return word in EDIT_WORDS and any(w in (name or "").lower() for w in PASSWORD_WORDS)


def _is_masked(value: str | None) -> bool:
    return bool(value) and all(c in MASK_CHARS for c in value)


def _describe(el: Element, role: str, word: str, name: str) -> tuple:
    """The markers after the name (value, state, focus, keys), and whether the field is hidden."""
    if is_hidden(role, word, name):
        return " [password, hidden]", True
    out = []
    value = el.value()
    if word in EDIT_WORDS and _is_masked(value):
        return " [password, hidden]", True
    if value:
        out.append(f' value="{_clip(value, MAX_VALUE)}"')
    states = el.states
    if role in TOGGLE_ROLES:
        if "indeterminate" in states:
            out.append(" [indeterminate]")
        else:
            out.append(" [on]" if "checked" in states or "pressed" in states else " [off]")
    if "expandable" in states:
        out.append(" [expanded]" if "expanded" in states else " [collapsed]")
    if "selected" in states or (role in CHOICE_ROLES and "checked" in states):
        out.append(" [selected]")
    # A container with no states at all is not "unavailable"; only controls are.
    if word not in CONTAINER_WORDS and "enabled" not in states and "sensitive" not in states:
        out.append(" [unavailable]")
    if "focused" in states:
        out.append(" [focus]")
    if el.access_key:
        out.append(f" key={el.access_key}")
    if el.shortcut:
        out.append(f" shortcut={el.shortcut}")
    return "".join(out), False


class _Writer:
    def __init__(self, max_seconds: float, clock) -> None:
        self.lines: list[str] = []
        self.length = 0
        self.seen: list = []
        self.clock = clock
        self.deadline = clock() + max_seconds
        self.out_of_time = False

    def full(self) -> bool:
        if self.clock() > self.deadline:
            self.out_of_time = True
        return self.out_of_time or len(self.seen) >= MAX_NODES or self.length > MAX_CHARS

    def walk(self, el: Element, depth: int, top: bool = False) -> None:
        if self.full() or depth > MAX_DEPTH:
            return
        try:
            role = (el.role or "").lower()
            name = el.name or ""
            word = windows_word(role)
            # A container with no name says nothing: leave out its line, and
            # keep its children at the same depth.
            container = not name and (word in CONTAINER_WORDS or (word == "document" and depth > 0))
            next_depth = depth
            if not container:
                # Build the whole line before numbering the element, so an
                # element that fails half way never leaves a gap in the numbers.
                label = f' "{_clip(name, MAX_NAME)}"' if name else " (no name)"
                details, hidden = _describe(el, role, word, name)
                self.seen.append(el)
                line = f"{'  ' * depth}#{len(self.seen)} {word}{label}{details}\n"
                self.lines.append(line)
                self.length += len(line)
                next_depth = depth + 1
                if hidden:
                    # Some programs put the typed text in an element inside the field. Never go in.
                    return
            # Children are read one at a time, so a list of ten thousand rows
            # costs only as many reads as the limits allow.
            for child in el.children():
                if self.full():
                    break
                self.walk(child, next_depth)
        except Exception:
            if top:
                raise TreeError("The window couldn't be read. It may have just closed, or still be starting.")


def write_tree(root: Element, max_seconds: float = MAX_SECONDS, clock=time.monotonic) -> TreeResult:
    """Write the window under `root`. Raises TreeError if it cannot be read at all."""
    writer = _Writer(max_seconds, clock)
    writer.walk(root, 0, top=True)
    text = "".join(writer.lines)
    cut = writer.out_of_time or len(text) > MAX_CHARS or len(writer.seen) >= MAX_NODES
    return TreeResult(text[:MAX_CHARS], writer.seen, cut)


def look_result(window: str, app: str, root: Element, max_seconds: float = MAX_SECONDS, clock=time.monotonic) -> dict:
    """The answer to a `look` request: the same keys as the Windows Helper."""
    tree = write_tree(root, max_seconds, clock)
    answer = {"window": window, "app": app, "tree": tree.text}
    if tree.cut:
        answer["note"] = CUT_NOTE
    return answer
