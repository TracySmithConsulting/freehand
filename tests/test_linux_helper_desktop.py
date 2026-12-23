"""The Linux Helper's window finder and AT-SPI adapter, with no desktop and no `gi`.

`tests/test_linux_helper_tree.py` covers the tree text. These cover `windows`,
`look` and the adapter's own rules (what it hides, what it never reads), using
small fakes for AT-SPI.
"""
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "helper" / "linux"))

from freehand_helper import atspi, look, tree  # noqa: E402
from freehand_helper.desktop import Refusal, Window  # noqa: E402

ENABLED = ("enabled", "sensitive")


class Fake:
    def __init__(self, role, name="", children=(), states=ENABLED, value=None):
        self.role, self.name, self.states = role, name, frozenset(states)
        self.access_key = self.shortcut = ""
        self._value, self._children = value, list(children)

    def value(self):
        return self._value

    def children(self):
        return iter(self._children)


class FakeDesktop:
    def __init__(self, windows):
        self._windows = windows

    def windows(self):
        return list(self._windows)


def win(title, app="app", front=False, root=None):
    return Window(title, app, front, root or Fake("frame", title))


# --- windows ---------------------------------------------------------------

def test_the_window_list_has_title_app_and_marks_the_front_one():
    desktop = FakeDesktop([win("Notes", "gedit", front=True), win("Mail", "thunderbird")])
    assert look.list_windows(desktop) == [
        {"title": "Notes", "app": "gedit", "in_front": True},
        {"title": "Mail", "app": "thunderbird"}]


def test_a_window_with_no_title_is_not_listed():
    assert look.list_windows(FakeDesktop([win(""), win("Notes")])) == [{"title": "Notes", "app": "app"}]


def test_no_windows_gives_an_empty_list():
    assert look.list_windows(FakeDesktop([])) == []


# --- finding a window ------------------------------------------------------

def test_with_no_title_the_front_window_is_chosen():
    desktop = FakeDesktop([win("Mail"), win("Notes", front=True)])
    assert look.find_window(desktop).title == "Notes"


def test_with_no_title_and_none_in_front_it_refuses_rather_than_guess():
    # The list has no order, so the first window could be one the person was not looking at.
    for windows in ([win("Bank - Accounts"), win("Notes")], [win("Bank - Accounts")]):
        with pytest.raises(Refusal) as caught:
            look.find_window(FakeDesktop(windows))
        assert str(caught.value) == "I can't tell which window is in front. Say which one to look at."


def test_naming_the_window_still_works_when_none_is_in_front():
    assert look.find_window(FakeDesktop([win("Bank - Accounts"), win("Notes")]), "notes").title == "Notes"


def test_with_no_windows_at_all_the_answer_is_plain():
    with pytest.raises(Refusal) as caught:
        look.find_window(FakeDesktop([]))
    assert str(caught.value) == "There's no window open to look at."


def test_a_title_matches_any_part_of_a_window_title_ignoring_case():
    desktop = FakeDesktop([win("Mail"), win("Shopping - Notes")])
    assert look.find_window(desktop, "notes").title == "Shopping - Notes"


def test_a_missing_title_is_retried_for_a_new_window_and_then_refused():
    pauses = []
    with pytest.raises(Refusal) as caught:
        look.find_window(FakeDesktop([win("Mail")]), "Notes", sleep=pauses.append)
    assert str(caught.value) == 'No open window has "Notes" in its title.'
    assert pauses == [0.6] * 5


def test_a_window_that_appears_while_waiting_is_found():
    desktop = FakeDesktop([win("Mail")])

    def pause(_):
        desktop._windows.append(win("Notes"))

    assert look.find_window(desktop, "Notes", sleep=pause).title == "Notes"


def test_with_no_title_there_is_no_waiting():
    pauses = []
    with pytest.raises(Refusal):
        look.find_window(FakeDesktop([]), "", sleep=pauses.append)
    assert pauses == []


# --- look ------------------------------------------------------------------

def test_look_answers_with_window_app_and_tree():
    root = Fake("frame", "Notes", [Fake("push button", "Save")])
    answer = look.look(FakeDesktop([win("Notes", "gedit", True, root)]))
    assert answer == {"window": "Notes", "app": "gedit", "tree": '#1 window "Notes"\n  #2 button "Save"\n'}


def test_look_asks_a_busy_program_again_and_then_gives_up():
    class Busy(Fake):
        def children(self):
            raise RuntimeError("busy")

    pauses = []
    with pytest.raises(tree.TreeError):
        look.look(FakeDesktop([win("Notes", front=True, root=Busy("frame", "Notes"))]), sleep=pauses.append)
    assert pauses == pytest.approx([0.7, 1.4, 2.1])


def test_look_succeeds_when_the_program_stops_being_busy():
    calls = []

    class Wakes(Fake):
        def children(self):
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("starting")
            return iter([])

    answer = look.look(FakeDesktop([win("Notes", front=True, root=Wakes("frame", "Notes"))]), sleep=lambda _: None)
    assert answer["tree"] == '#1 window "Notes"\n'


# --- the writer's new limits ----------------------------------------------

def test_a_masked_text_box_without_the_password_role_is_hidden():
    for masked in ("\u2022" * 14, "****", "\u25cf\u25cf"):
        assert tree.write_tree(Fake("text", "Pin", value=masked)).text == '#1 edit "Pin" [password, hidden]\n'


def test_a_text_box_that_only_looks_a_little_like_a_mask_is_shown():
    assert 'value="a*b"' in tree.write_tree(Fake("text", "Search", value="a*b")).text


def test_children_are_read_one_at_a_time_so_a_huge_list_is_not_all_read(monkeypatch):
    monkeypatch.setattr(tree, "MAX_CHARS", 10**7)
    read = []

    def rows():
        for i in range(100000):
            read.append(i)
            yield Fake("list item", f"r{i}")

    root = Fake("list", "Big")
    root.children = rows
    result = tree.write_tree(root)
    assert result.cut and len(read) <= tree.MAX_NODES + 1


def test_a_program_that_stops_answering_cuts_the_window_short_with_a_note():
    ticks = iter(range(0, 1000, 5))
    root = Fake("frame", "W", [Fake("push button", f"b{i}") for i in range(50)])
    answer = tree.look_result("W", "app", root, max_seconds=12, clock=lambda: next(ticks))
    assert "note" in answer and answer["tree"].count("\n") < 50


# --- the adapter's own rules ----------------------------------------------

@pytest.mark.parametrize("binding,expected", [
    ("O;;", ("Alt+O", "")),
    (";;<Control>s", ("", "Ctrl+S")),
    ("F;;<Control><Shift>f", ("Alt+F", "Ctrl+Shift+F")),
    ("<Alt>x;;", ("Alt+X", "")),
    (";;F5", ("", "F5")),
    ("", ("", "")),
    (";;", ("", "")),
])
def test_key_bindings_are_written_the_way_the_windows_helper_writes_them(binding, expected):
    assert atspi.parse_binding(binding) == expected


class FakeAccessible:
    def __init__(self, role="panel", name="", states=("showing", "sensitive"), kids=(), interfaces=(), binding=None):
        self.role, self.name_, self.state_names, self.kids = role, name, states, list(kids)
        self.interfaces, self.binding = list(interfaces), binding

    def get_role(self):
        return SimpleNamespace(value_nick=self.role)

    def get_name(self):
        return self.name_

    def get_state_set(self):
        return SimpleNamespace(get_states=lambda: [SimpleNamespace(value_nick=s) for s in self.state_names])

    def get_child_count(self):
        return len(self.kids)

    def get_child_at_index(self, i):
        return self.kids[i]

    def get_interfaces(self):
        return self.interfaces


class FakeAtspi:
    """Just enough of Atspi for the adapter."""

    def __init__(self, texts=None, values=None):
        self.reads = []
        outer = self

        class Text:
            get_character_count = staticmethod(lambda a: len(texts[id(a)]))

            @staticmethod
            def get_text(a, start, end):
                outer.reads.append(id(a))
                return texts[id(a)][start:end]

        class Action:
            @staticmethod
            def get_key_binding(a, i):
                if a.binding is None:
                    raise RuntimeError("No action with index 0")
                return a.binding

        class Value:
            get_current_value = staticmethod(lambda a: values[id(a)])

        self.Text, self.Action, self.Value = Text, Action, Value


def element(acc, atspi_=None):
    return atspi.AtspiElement(acc, atspi_ or FakeAtspi())


def test_roles_use_spaces_not_hyphens():
    assert element(FakeAccessible(role="check-box")).role == "check box"
    assert element(FakeAccessible(role="password-text")).role == "password text"


def test_a_disabled_button_that_refuses_to_say_its_key_is_still_read():
    button = element(FakeAccessible(role="button", name="Save", states=("showing",), binding=None))
    assert button.access_key == "" and button.shortcut == ""
    assert tree.write_tree(button).text == '#1 button "Save" [unavailable]\n'


def test_a_button_with_a_key_reports_it():
    button = element(FakeAccessible(role="button", name="Open", binding="O;;<Control>o"))
    assert (button.access_key, button.shortcut) == ("Alt+O", "Ctrl+O")


def test_elements_that_are_not_showing_are_left_out():
    shown, hidden = FakeAccessible(name="shown"), FakeAccessible(name="hidden", states=("sensitive",))
    parent = element(FakeAccessible(kids=[shown, hidden]))
    assert [c.name for c in parent.children()] == ["shown"]


def test_a_child_that_has_gone_is_skipped_not_fatal():
    class Gone(FakeAccessible):
        def get_state_set(self):
            raise RuntimeError("dead object")

    parent = element(FakeAccessible(kids=[Gone(name="gone"), FakeAccessible(name="here")]))
    assert [c.name for c in parent.children()] == ["here"]


def test_only_a_box_that_takes_typing_has_a_value():
    box = FakeAccessible(role="text", name="Title", states=("showing", "editable"), interfaces=["Text"])
    label = FakeAccessible(role="label", name="Hi", interfaces=["Text"])
    fake = FakeAtspi(texts={id(box): "shopping", id(label): "Hi"})
    assert element(box, fake).value() == "shopping"
    assert element(label, fake).value() is None
    assert fake.reads == [id(box)]


def test_a_huge_text_box_is_read_only_at_its_start():
    box = FakeAccessible(role="text", states=("showing", "editable"), interfaces=["Text"])
    assert len(element(box, FakeAtspi(texts={id(box): "x" * 50000})).value()) == atspi.VALUE_CHARS


def test_a_slider_reports_its_number_without_a_trailing_zero():
    slider = FakeAccessible(role="slider", interfaces=["Value"])
    assert element(slider, FakeAtspi(values={id(slider): 30.0})).value() == "30"


def test_a_password_field_is_never_asked_for_its_text():
    box = FakeAccessible(role="password-text", name="Pass", states=("showing", "editable"), interfaces=["Text"])
    fake = FakeAtspi(texts={id(box): "hunter2-SECRET"})
    out = tree.write_tree(element(box, fake)).text
    assert out == '#1 edit "Pass" [password, hidden]\n' and fake.reads == []


def test_the_adapter_can_be_imported_without_gi_and_says_so_in_plain_words(monkeypatch):
    monkeypatch.setitem(sys.modules, "gi", None)  # makes `import gi` fail, as on a machine without it
    with pytest.raises(atspi.DesktopUnavailable) as caught:
        atspi.AtspiDesktop()
    assert "python3-gi" in str(caught.value)
    assert isinstance(caught.value, Refusal)


# --- the desktop's own windows -----------------------------------------------

def test_the_desktop_s_own_frames_and_icons_are_not_windows_the_person_opened():
    # Seen on Ubuntu 26.04 GNOME: the frames Mutter draws around X11 programs, and the desktop icons.
    assert atspi.is_desktop_part("/usr/libexec/mutter-x11-frames", ["/usr/libexec/mutter-x11-frames"])
    assert atspi.is_desktop_part("/usr/bin/gjs-console", [
        "gjs", "/usr/share/gnome-shell/extensions/ding@rastersoft.com/app/ding.js", "-E", "-P",
        "/usr/share/gnome-shell/extensions/ding@rastersoft.com/app"])
    assert atspi.is_desktop_part("/usr/bin/gjs-console", [  # an extension the person installed
        "gjs", "/home/someone/.local/share/gnome-shell/extensions/x@y/app.js"])
    assert atspi.is_desktop_part("/usr/bin/gnome-shell", ["/usr/bin/gnome-shell"])
    # after an update replaced the file, until the next log-in
    assert atspi.is_desktop_part("/usr/libexec/mutter-x11-frames (deleted)", ["/usr/libexec/mutter-x11-frames"])


def test_ordinary_programs_stay_even_when_gjs_runs_them():
    assert not atspi.is_desktop_part("/usr/bin/gjs-console", ["gjs", "-m", "/usr/share/org.gnome.Weather/org.gnome.Weather"])
    assert not atspi.is_desktop_part("/usr/bin/vlc", ["/usr/bin/vlc", "film.mkv"])
    assert not atspi.is_desktop_part("/usr/bin/gedit", ["gedit", "/home/someone/share/gnome-shell/notes.txt"])  # a file it opened
    assert not atspi.is_desktop_part("", [])  # nothing could be read: kept, not hidden


def test_a_process_s_parts_are_read_from_proc(monkeypatch):
    # A stand-in for /proc, so this runs on Windows and Mac too.
    def readlink(path):
        if path != "/proc/42/exe":
            raise FileNotFoundError(path)
        return "/usr/bin/gjs-console"

    def fake_open(path, mode="r"):
        if path != "/proc/42/cmdline":
            raise FileNotFoundError(path)
        assert mode == "rb"
        return io.BytesIO(b"gjs\0-m\0/usr/share/caf\xe9/app.js\0")

    monkeypatch.setattr(atspi.os, "readlink", readlink)
    monkeypatch.setattr(atspi, "open", fake_open, raising=False)
    assert atspi.process_parts(42) == ("/usr/bin/gjs-console", ["gjs", "-m", "/usr/share/caf\ufffd/app.js"])
    assert atspi.process_parts(43) == ("", [])  # no such process
