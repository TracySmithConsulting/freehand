"""What the Helper needs to know about a desktop, and nothing more.

The Helper's logic never talks to AT-SPI directly. It talks to these small
shapes instead. One real implementation (a later pull request) reads AT-SPI
on an Ubuntu session; the tests use a fake one built in plain Python, so they
run on GitHub's machines, which have no screen and no AT-SPI.
See docs/design/linux-helper.md, "Tests that run without a desktop".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol


class Refusal(Exception):
    """Something the Helper cannot do. The message is plain words, safe to pass on."""


class Element(Protocol):
    """One thing on the screen: a window, a button, a text box.

    `role` is the AT-SPI role name, such as "push button" or "password text".
    `states` holds AT-SPI state names in lower case, such as "enabled",
    "sensitive", "focused", "checked", "selected", "expandable", "expanded",
    "indeterminate".
    """

    role: str
    name: str
    states: frozenset
    access_key: str  # "" when there is none
    shortcut: str  # "" when there is none

    def value(self) -> "str | None":
        """What the element holds (a text box's text), or None.

        The tree writer never calls this on a password field.
        """

    def children(self) -> Iterable["Element"]:
        """The elements inside this one, in order."""


@dataclass(frozen=True)
class Window:
    """One open window: what to call it, which program owns it, and where to read it."""

    title: str
    app: str
    in_front: bool
    root: Element


class Desktop(Protocol):
    def windows(self) -> "list[Window]":
        """The windows a person can see, in no particular order.

        Leaves out the Helper's own windows and the desktop's own system
        windows (the shell, and with it the lock screen and password prompts).
        """
