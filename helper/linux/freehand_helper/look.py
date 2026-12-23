"""The `windows` and `look` answers, built on a Desktop.

Ported from `Look.Windows`, `Look.Find` and `Look.Window` in the Windows
Helper: the same answers, the same plain-words refusals, the same patience
with a program that is still starting.
"""
from __future__ import annotations

import time

from .desktop import Desktop, Refusal, Window
from .tree import TreeError, look_result


def list_windows(desktop: Desktop) -> list:
    """Every named window: its title, its program, and `in_front` for the one in front."""
    answer = []
    for w in desktop.windows():
        if not w.title:
            continue
        item = {"title": w.title, "app": w.app}
        if w.in_front:
            item["in_front"] = True
        answer.append(item)
    return answer


def _find_once(desktop: Desktop, title: str) -> Window:
    named = [w for w in desktop.windows() if w.title]
    if not title:
        if not named:
            raise Refusal("There's no window open to look at.")
        for w in named:
            if w.in_front:
                return w
        # The list is in no particular order, so guessing could read a private window that the
        # person was not looking at (a bank page, for example). Ask instead.
        raise Refusal("I can't tell which window is in front. Say which one to look at.")
    for w in named:
        if title.lower() in w.title.lower():
            return w
    raise Refusal(f'No open window has "{title}" in its title.')


def find_window(desktop: Desktop, title: str = "", sleep=time.sleep) -> Window:
    """The window whose title contains `title`, or the one in front.

    A named window may take a moment to appear, just after it is opened.
    """
    for attempt in range(6):
        try:
            return _find_once(desktop, title)
        except Refusal:
            if attempt >= 5 or not title:
                raise
            sleep(0.6)


def look(desktop: Desktop, title: str = "", sleep=time.sleep) -> dict:
    """Read one window as text. A program that is busy is asked again, up to four times."""
    return read_window(find_window(desktop, title, sleep), sleep)


def read_window(window: Window, sleep=time.sleep) -> dict:
    """Read a window already found (see `find_window`), patient with a busy program."""
    for attempt in range(1, 5):
        try:
            return look_result(window.title, window.app, window.root)
        except TreeError:
            if attempt >= 4:
                raise
            sleep(0.7 * attempt)
