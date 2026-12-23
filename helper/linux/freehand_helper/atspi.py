"""The real desktop: AT-SPI, through PyGObject, on an Ubuntu GNOME session.

`gi` is imported only when `AtspiDesktop()` is made, so this file can be
imported on any machine (the tests do) and everything else stays testable
with a fake desktop. Checked by hand with `check_desktop.py` on a real
session; the result is written in the pull request.
"""
from __future__ import annotations

import os
import re

from .desktop import Refusal, Window

# The desktop's own windows. GNOME Shell draws the top bar, the lock screen
# and the system password prompts, so leaving it out keeps the Helper out of
# all three (design note, "Passwords", layer 4).
SYSTEM_PROGRAMS = frozenset({"gnome-shell"})
# Parts of the desktop itself that show up as windows: the frames Mutter draws around X11
# programs (each a copy of the program's own title, and marked in front with it), and the gjs
# scripts run from GNOME Shell's own folders, such as the desktop icons extension ("Desktop Icons 1").
# Matched on the program file and its arguments: /proc/<pid>/comm is cut at 15 characters
# ("mutter-x11-fram"), and gjs also runs ordinary apps such as Weather.
SYSTEM_EXECUTABLES = frozenset({"gnome-shell", "mutter-x11-frames"})
SHELL_FOLDER = "/share/gnome-shell/"

WINDOW_ROLES = frozenset({"frame", "window", "dialog", "alert", "file chooser"})

VALUE_CHARS = 1000  # a text box can hold a whole book; read only the start

_MODIFIERS = {"control": "Ctrl", "primary": "Ctrl", "ctrl": "Ctrl", "shift": "Shift",
              "alt": "Alt", "mod1": "Alt", "super": "Super", "mod4": "Super", "meta": "Meta"}


class DesktopUnavailable(Refusal):
    """AT-SPI cannot be used here."""


def _load():
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except (ImportError, ValueError) as err:
        raise DesktopUnavailable(
            "This computer is missing what the Helper needs to read windows "
            "(the Ubuntu packages python3-gi and gir1.2-atspi-2.0).") from err
    return Atspi


def _keys(text: str, default_modifier: str = "") -> str:
    """'<Control><Shift>s' -> 'Ctrl+Shift+S'; a bare 'O' with default_modifier 'Alt' -> 'Alt+O'."""
    text = (text or "").strip()
    if not text:
        return ""
    mods = [_MODIFIERS.get(m.lower(), m) for m in re.findall(r"<([^>]+)>", text)]
    key = re.sub(r"<[^>]+>", "", text)
    if not mods and default_modifier:
        mods = [default_modifier]
    key = key.upper() if len(key) == 1 else key
    return "+".join(mods + [key]) if key else ""


def parse_binding(binding: str) -> tuple:
    """AT-SPI writes 'mnemonic;menu sequence;accelerator'. Returns (access key, shortcut)."""
    parts = (binding or "").split(";")
    mnemonic = parts[0] if parts else ""
    accelerator = parts[2] if len(parts) > 2 else ""
    return _keys(mnemonic, "Alt"), _keys(accelerator)


def is_desktop_part(executable: str, args: list) -> bool:
    """True for a process that is part of the desktop itself, not a program the person opened."""
    # After an update replaces the program's file, the kernel adds " (deleted)" to the running one's path.
    name = os.path.basename(executable or "").removesuffix(" (deleted)")
    if name in SYSTEM_EXECUTABLES:
        return True
    if not name.startswith("gjs"):
        return False  # another program that opened a file from there is still the person's program
    return any(SHELL_FOLDER in arg for arg in args[1:3])  # the script gjs was given (after -m, if any)


def process_parts(pid: int) -> tuple:
    """The program file and the arguments of a process, or ("", []) if they cannot be read."""
    try:
        executable = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        executable = ""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            args = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
    except OSError:
        args = []
    return executable, args


def program_name(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


class AtspiElement:
    """One AT-SPI object, as the Element the tree writer expects."""

    def __init__(self, accessible, atspi) -> None:
        self._a, self._atspi = accessible, atspi
        self._states = None
        self._binding = None

    @property
    def role(self) -> str:
        return self._a.get_role().value_nick.replace("-", " ")

    @property
    def name(self) -> str:
        return self._a.get_name() or ""

    @property
    def states(self) -> frozenset:
        if self._states is None:
            self._states = frozenset(s.value_nick for s in self._a.get_state_set().get_states())
        return self._states

    def _keys(self) -> tuple:
        # A disabled button refuses to say its key, so a failure here is not a failure of the element.
        if self._binding is None:
            try:
                self._binding = parse_binding(self._atspi.Action.get_key_binding(self._a, 0))
            except Exception:
                self._binding = ("", "")
        return self._binding

    @property
    def access_key(self) -> str:
        return self._keys()[0]

    @property
    def shortcut(self) -> str:
        return self._keys()[1]

    def value(self):
        interfaces = self._a.get_interfaces()
        # Only a box that takes typing has a value of its own: a label's text is its name.
        if "editable" in self.states and "Text" in interfaces:
            count = self._atspi.Text.get_character_count(self._a)
            return self._atspi.Text.get_text(self._a, 0, min(count, VALUE_CHARS))
        if "Value" in interfaces:
            return f"{self._atspi.Value.get_current_value(self._a):g}"
        return None

    def children(self):
        for i in range(self._a.get_child_count()):
            try:
                child = self._a.get_child_at_index(i)
                if child is None:
                    continue
                element = AtspiElement(child, self._atspi)
                # Not on screen, so not there for a person using a screen: leave it out.
                if "showing" not in element.states:
                    continue
            except Exception:
                continue
            yield element


class AtspiDesktop:
    def __init__(self) -> None:
        self._atspi = _load()
        try:
            self._atspi.set_timeout(2000, 5000)  # an app that stops answering must not hold us up
        except Exception:
            pass

    def windows(self) -> list:
        atspi, me = self._atspi, os.getpid()
        found = []
        try:
            root = atspi.get_desktop(0)
            apps = [root.get_child_at_index(i) for i in range(root.get_child_count())]
        except Exception as err:
            raise DesktopUnavailable("The desktop's accessibility service is not answering.") from err
        for app in apps:
            try:
                pid = app.get_process_id()
                program = program_name(pid)
                if pid == me or program in SYSTEM_PROGRAMS or (app.get_name() or "") in SYSTEM_PROGRAMS:
                    continue
                if is_desktop_part(*process_parts(pid)):
                    continue
                label = program or app.get_name() or ""
                for j in range(app.get_child_count()):
                    el = AtspiElement(app.get_child_at_index(j), atspi)
                    if el.role in WINDOW_ROLES and "showing" in el.states:
                        found.append(Window(el.name, label, "active" in el.states, el))
            except Exception:
                continue  # an app that has just closed
        return found
