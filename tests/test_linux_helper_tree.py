"""The Linux Helper's tree writer, against a fake desktop (no screen, no AT-SPI).

The format is the Windows Helper's (helper/windows/FreeHandHelper.cs, Look.Walk
and Look.Describe), so these tests also pin down that the two agree.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "helper" / "linux"))

from freehand_helper import tree  # noqa: E402
from freehand_helper.roles import windows_word  # noqa: E402

ENABLED = ("enabled", "sensitive")


class Fake:
    """A stand-in for one element on the screen."""

    def __init__(self, role, name="", children=(), states=ENABLED, value=None, key="", shortcut=""):
        self.role, self.name = role, name
        self.states = frozenset(states)
        self.access_key, self.shortcut = key, shortcut
        self._value, self._children = value, list(children)

    def value(self):
        return self._value

    def children(self):
        return self._children


class FakePassword(Fake):
    """Fails the test if anything asks what is inside it."""

    def value(self):
        raise AssertionError("the value of a hidden field was read")


def text_of(root):
    return tree.write_tree(root).text


def test_the_example_in_the_module_docstring_is_what_it_writes():
    root = Fake("frame", "Notes", [
        Fake("tool bar", "", [
            Fake("push button", "Save", states=ENABLED + ("focused",), shortcut="Ctrl+S"),
            Fake("entry", "Title", value="Shopping"),
        ]),
        FakePassword("password text", "Password"),
    ])
    assert text_of(root) == (
        '#1 window "Notes"\n'
        '  #2 toolbar (no name)\n'
        '    #3 button "Save" [focus] shortcut=Ctrl+S\n'
        '    #4 edit "Title" value="Shopping"\n'
        '  #5 edit "Password" [password, hidden]\n'
    )


def test_lines_are_numbered_in_order_and_indented_two_spaces_a_level():
    root = Fake("frame", "Notes", [Fake("tool bar", "Tools", [Fake("push button", "Save")]), Fake("label", "Hi")])
    assert text_of(root) == (
        '#1 window "Notes"\n'
        '  #2 toolbar "Tools"\n'
        '    #3 button "Save"\n'
        '  #4 text "Hi"\n')


def test_an_unnamed_element_says_no_name():
    assert text_of(Fake("frame", "W", [Fake("push button")])) == '#1 window "W"\n  #2 button (no name)\n'


def test_the_seen_list_matches_the_numbers():
    save, hi = Fake("push button", "Save"), Fake("label", "Hi")
    result = tree.write_tree(Fake("frame", "W", [save, hi]))
    assert result.seen[1] is save and result.seen[2] is hi and len(result.seen) == 3


def test_an_unnamed_container_is_left_out_and_its_children_keep_the_depth():
    root = Fake("frame", "W", [Fake("panel", "", [Fake("filler", "", [Fake("push button", "OK")])])])
    assert text_of(root) == '#1 window "W"\n  #2 button "OK"\n'


def test_a_named_container_is_kept():
    assert text_of(Fake("frame", "W", [Fake("panel", "Options", [Fake("push button", "OK")])])) == \
        '#1 window "W"\n  #2 pane "Options"\n    #3 button "OK"\n'


def test_an_unnamed_document_is_left_out_only_below_the_top():
    inner = Fake("document frame", "", [Fake("label", "Text")])
    assert text_of(Fake("frame", "W", [inner])) == '#1 window "W"\n  #2 text "Text"\n'
    assert text_of(Fake("document frame", "", [Fake("label", "Text")])).startswith("#1 document (no name)")


def test_a_value_is_shown_and_long_text_is_clipped_to_one_line():
    box = Fake("entry", "Notes", value="line one\nline two " + "x" * 300)
    line = text_of(box).splitlines()[0]
    assert "\n" not in line and line.endswith('..."') and 'line one line two' in line
    assert len(line.split('value="', 1)[1]) <= 200 + len('..."')


def test_a_long_name_is_clipped():
    line = text_of(Fake("push button", "n" * 500)).strip()
    assert line == '#1 button "' + "n" * 120 + '..."'


@pytest.mark.parametrize("states,marker", [
    (ENABLED + ("checked",), " [on]"),
    (ENABLED + ("pressed",), " [on]"),
    (ENABLED, " [off]"),
    (ENABLED + ("indeterminate",), " [indeterminate]"),
])
def test_a_check_box_says_on_off_or_indeterminate(states, marker):
    assert text_of(Fake("check box", "Agree", states=states)) == f'#1 checkbox "Agree"{marker}\n'


def test_a_plain_button_never_says_off():
    assert text_of(Fake("push button", "Save")) == '#1 button "Save"\n'


def test_a_toggle_button_does_say_on_and_off():
    assert text_of(Fake("toggle button", "Bold", states=ENABLED + ("checked",))) == '#1 button "Bold" [on]\n'


def test_a_radio_button_says_selected_when_chosen():
    assert text_of(Fake("radio button", "A", states=ENABLED + ("checked",))) == '#1 radiobutton "A" [selected]\n'
    assert text_of(Fake("radio button", "B")) == '#1 radiobutton "B"\n'


def test_selected_expanded_collapsed():
    assert text_of(Fake("list item", "Row", states=ENABLED + ("selected",))) == '#1 listitem "Row" [selected]\n'
    assert text_of(Fake("tree item", "Dir", states=ENABLED + ("expandable", "expanded"))) == '#1 treeitem "Dir" [expanded]\n'
    assert text_of(Fake("tree item", "Dir", states=ENABLED + ("expandable",))) == '#1 treeitem "Dir" [collapsed]\n'


def test_a_disabled_control_is_unavailable_but_a_bare_container_is_not():
    assert text_of(Fake("push button", "Save", states=())) == '#1 button "Save" [unavailable]\n'
    assert text_of(Fake("panel", "Group", states=())) == '#1 pane "Group"\n'


def test_focus_key_and_shortcut_come_last_in_that_order():
    button = Fake("push button", "Save", states=ENABLED + ("focused",), key="Alt+S", shortcut="Ctrl+S")
    assert text_of(button) == '#1 button "Save" [focus] key=Alt+S shortcut=Ctrl+S\n'


# --- passwords -------------------------------------------------------------

def test_a_password_field_is_hidden_and_its_value_is_never_read():
    root = Fake("frame", "Sign in", [FakePassword("password text", "Password")])
    assert text_of(root) == '#1 window "Sign in"\n  #2 edit "Password" [password, hidden]\n'


@pytest.mark.parametrize("name", ["Password", "Your PASSWORD", "Wi-Fi passphrase", "passwd", "Passcode"])
def test_a_text_box_named_like_a_password_is_hidden_even_without_the_password_role(name):
    root = Fake("frame", "W", [FakePassword("entry", name, value="hunter2")])
    out = text_of(root)
    assert "[password, hidden]" in out and "hunter2" not in out


def test_a_secret_never_appears_anywhere_in_the_output():
    secret = "hunter2-SECRET"
    root = Fake("frame", "W", [
        Fake("panel", "", [FakePassword("password text", "", value=secret)]),
        FakePassword("entry", "Password", value=secret),
        FakePassword("combo box", "Admin password", value=secret),
    ])
    result = tree.look_result("W", "app", root)
    assert secret not in str(result)
    assert str(result).count("[password, hidden]") == 3


def test_an_ordinary_text_box_is_not_hidden():
    assert 'value="Shopping"' in text_of(Fake("entry", "Title", value="Shopping"))


# --- limits and failures ---------------------------------------------------

def test_a_huge_window_is_cut_at_600_elements_with_a_note(monkeypatch):
    # With the character limit out of the way, so the element limit is what is tested.
    monkeypatch.setattr(tree, "MAX_CHARS", 10**7)
    root = Fake("frame", "W", [Fake("push button", f"b{i}") for i in range(2000)])
    result = tree.look_result("W", "app", root)
    assert result["tree"].count("\n") == 600 and "note" in result


def test_a_window_with_long_lines_is_cut_at_7000_characters():
    root = Fake("frame", "W", [Fake("label", "w" * 120) for _ in range(300)])
    result = tree.look_result("W", "app", root)
    assert len(result["tree"]) <= 7000 and "note" in result


def test_nesting_stops_at_30_levels():
    node = Fake("push button", "deep")
    for i in range(40):
        node = Fake("tool bar", f"t{i}", [node])
    lines = text_of(node).splitlines()
    assert len(lines) == 31  # depth 0 to 30


def test_the_cut_note_does_not_offer_a_screenshot():
    assert "screenshot" not in tree.CUT_NOTE.lower()


def test_a_small_window_has_no_note_and_has_the_windows_keys():
    answer = tree.look_result("Notes", "gedit", Fake("frame", "Notes"))
    assert answer == {"window": "Notes", "app": "gedit", "tree": '#1 window "Notes"\n'}


class Breaks(Fake):
    def children(self):
        raise RuntimeError("the program stopped answering")


def test_a_child_that_cannot_be_read_is_skipped_and_numbering_has_no_gap():
    root = Fake("frame", "W", [Breaks("panel", "Bad"), Fake("push button", "OK")])
    out = text_of(root)
    assert '#2 pane "Bad"' in out and '#3 button "OK"' in out


def test_an_element_that_fails_half_way_leaves_no_gap_in_the_numbers():
    class BadValue(Fake):
        def value(self):
            raise RuntimeError("gone")

    out = text_of(Fake("frame", "W", [BadValue("entry", "Gone"), Fake("push button", "OK")]))
    assert out == '#1 window "W"\n  #2 button "OK"\n'


def test_a_window_that_cannot_be_read_at_all_raises_a_plain_error():
    with pytest.raises(tree.TreeError) as caught:
        tree.write_tree(Breaks("frame", "W"))
    assert "couldn't be read" in str(caught.value)


# --- role words ------------------------------------------------------------

@pytest.mark.parametrize("role,word", [
    ("push button", "button"), ("frame", "window"), ("dialog", "window"), ("check box", "checkbox"),
    ("entry", "edit"), ("label", "text"), ("page tab list", "tab"), ("page tab", "tabitem"),
    ("menu item", "menuitem"), ("panel", "pane"), ("Push Button", "button"),
])
def test_roles_use_the_windows_words(role, word):
    assert windows_word(role) == word


def test_a_role_with_no_windows_match_keeps_its_own_name():
    assert windows_word("splitter-thing") == "splitterthing"
    assert windows_word("odd new role") == "oddnewrole"
    assert windows_word("") == "custom"


# --- nothing inside a hidden field is read ----------------------------------

class Spy(Fake):
    """Records every question asked of it, so a test can say nothing was asked."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.asked = []

    def value(self):
        self.asked.append("value")
        return "hunter2-SECRET"

    def children(self):
        self.asked.append("children")
        return iter(self._children)


def test_the_children_of_a_password_field_are_never_visited():
    inner = Spy("text", "", value="hunter2-SECRET")
    field = Fake("password text", "Password", [inner])
    out = text_of(Fake("frame", "Sign in", [field]))
    assert out == '#1 window "Sign in"\n  #2 edit "Password" [password, hidden]\n'
    assert inner.asked == [] and "hunter2" not in out


def test_the_children_of_a_field_named_like_a_password_are_never_visited():
    inner = Spy("text", "", value="hunter2-SECRET")
    out = text_of(Fake("frame", "W", [Fake("entry", "Your password", [inner], value="x")]))
    assert out.count("[password, hidden]") == 1 and inner.asked == [] and "hunter2" not in out


def test_the_children_of_a_masked_field_are_never_visited():
    inner = Spy("text", "", value="hunter2-SECRET")
    out = text_of(Fake("frame", "W", [Fake("text", "Pin", [inner], value="\u2022" * 6)]))
    assert out.count("[password, hidden]") == 1 and inner.asked == [] and "hunter2" not in out


def test_a_hidden_field_does_not_hide_its_siblings():
    inner = Spy("text", "", value="hunter2-SECRET")
    root = Fake("frame", "W", [Fake("password text", "Pass", [inner]), Fake("push button", "OK")])
    assert text_of(root) == '#1 window "W"\n  #2 edit "Pass" [password, hidden]\n  #3 button "OK"\n'


def test_the_seen_list_still_holds_the_hidden_field_but_not_what_was_inside():
    inner = Spy("text", "", value="hunter2-SECRET")
    field = Fake("password text", "Pass", [inner])
    result = tree.write_tree(Fake("frame", "W", [field]))
    assert field in result.seen and inner not in result.seen
