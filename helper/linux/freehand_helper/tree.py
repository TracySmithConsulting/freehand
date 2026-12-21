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
never read, not even to be thrown away. That is checked by a test whose fake
password field fails if anything asks for its value.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .desktop import Element
from .roles import CHOICE_ROLES, CONTAINER_WORDS, EDIT_WORDS, TOGGLE_ROLES, windows_word

MAX_NODES = 600
MAX_CHARS = 7000
MAX_DEPTH = 30
MAX_NAME = 120
MAX_VALUE = 200

# Some programs hide what is typed without using the password role. Until that
# is checked on a real session, a text box whose name has one of these words is
# treated as hidden too: when in doubt, hide.
PASSWORD_WORDS = ("password", "passwd", "passphrase", "passcode")

CUT_NOTE = "Only part of the window is shown: it's large. Ask about a smaller part."


class TreeError(Exception):
    """The window itself could not be read. The message is safe to pass on."""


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


def _describe(el: Element, role: str, word: str, name: str) -> str:
    """The markers after the name: value, state, focus, keys."""
    if is_hidden(role, word, name):
        return " [password, hidden]"
    out = []
    value = el.value()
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
    return "".join(out)


class _Writer:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.length = 0
        self.seen: list = []

    def full(self) -> bool:
        return len(self.seen) >= MAX_NODES or self.length > MAX_CHARS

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
                details = _describe(el, role, word, name)
                self.seen.append(el)
                line = f"{'  ' * depth}#{len(self.seen)} {word}{label}{details}\n"
                self.lines.append(line)
                self.length += len(line)
                next_depth = depth + 1
            children = list(el.children())
        except Exception:
            if top:
                raise TreeError("The window couldn't be read. It may have just closed, or still be starting.")
            return
        for child in children:
            if self.full():
                break
            self.walk(child, next_depth)


def write_tree(root: Element) -> TreeResult:
    """Write the window under `root`. Raises TreeError if it cannot be read at all."""
    writer = _Writer()
    writer.walk(root, 0, top=True)
    text = "".join(writer.lines)
    cut = len(text) > MAX_CHARS or len(writer.seen) >= MAX_NODES
    return TreeResult(text[:MAX_CHARS], writer.seen, cut)


def look_result(window: str, app: str, root: Element) -> dict:
    """The answer to a `look` request: the same keys as the Windows Helper."""
    tree = write_tree(root)
    answer = {"window": window, "app": app, "tree": tree.text}
    if tree.cut:
        answer["note"] = CUT_NOTE
    return answer
