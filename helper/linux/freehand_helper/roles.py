"""AT-SPI role names, in the Windows Helper's words.

The Windows Helper writes each element as `#12 button "Save"`, using the
lower-case name of the Windows control type. The Linux Helper writes the same
format, so the AI sees one format (Tracy's decision on the design note). This
table turns an AT-SPI role into the matching Windows word.

A role with no clear Windows match keeps its own AT-SPI name, with spaces
taken out ("page tab list" would be "pagetablist"), so the AI still gets a
useful word and nothing is silently renamed to something wrong.
"""
from __future__ import annotations

import re

_WINDOWS_WORD = {
    # windows and dialogs
    "frame": "window", "window": "window", "dialog": "window", "alert": "window",
    "file chooser": "window", "color chooser": "window", "font chooser": "window",
    "input method window": "window", "notification": "window",
    "title bar": "titlebar",
    # buttons and choices
    "push button": "button", "button": "button", "toggle button": "button",
    "push button menu": "button", "arrow": "button",
    "check box": "checkbox", "switch": "checkbox", "radio button": "radiobutton",
    # menus
    "menu bar": "menubar", "menu": "menu", "popup menu": "menu",
    "menu item": "menuitem", "check menu item": "menuitem",
    "radio menu item": "menuitem", "tearoff menu item": "menuitem",
    # text
    "entry": "edit", "text": "edit", "password text": "edit", "editbar": "edit",
    "date editor": "edit", "terminal": "edit",
    "label": "text", "static": "text", "caption": "text", "paragraph": "text",
    "heading": "text", "link": "hyperlink",
    # values and ranges
    "combo box": "combobox", "spin button": "spinner", "slider": "slider",
    "scroll bar": "scrollbar", "progress bar": "progressbar",
    # lists, tables, trees, tabs
    "list": "list", "list item": "listitem",
    "table": "table", "tree table": "table", "table cell": "dataitem",
    "row header": "header", "column header": "header",
    "table row header": "header", "table column header": "header",
    "tree": "tree", "tree item": "treeitem",
    "page tab list": "tab", "page tab": "tabitem",
    # bars and small things
    "tool bar": "toolbar", "status bar": "statusbar", "tool tip": "tooltip",
    "separator": "separator", "image": "image", "icon": "image", "animation": "image",
    # documents
    "document frame": "document", "html container": "document",
    # containers with no meaning of their own
    "panel": "pane", "filler": "pane", "layered pane": "pane", "root pane": "pane",
    "glass pane": "pane", "viewport": "pane", "scroll pane": "pane", "split pane": "pane",
    "internal frame": "pane", "option pane": "pane", "directory pane": "pane",
    "grouping": "group", "header": "group", "info bar": "group", "suggestion": "group",
    "description list": "group", "description term": "text", "description value": "text",
    "definition": "text", "comment": "text", "footnote": "text", "mark": "text", "log": "text",
    "timer": "text", "marquee": "text", "content deletion": "text", "content insertion": "text",
    "subscript": "text", "superscript": "text", "accelerator label": "text",
    "math": "text", "math fraction": "text", "math root": "text",
    "list box": "list", "table row": "dataitem", "calendar": "calendar",
    "level bar": "progressbar", "dial": "slider", "rating": "slider",
    "document text": "document", "document web": "document", "document email": "document",
    "document spreadsheet": "document", "document presentation": "document",
    "image map": "image", "desktop icon": "image", "page": "pane", "desktop frame": "pane",
    "application": "custom", "audio": "custom", "video": "custom", "chart": "custom", "ruler": "custom",
    "section": "group", "form": "group", "article": "group", "landmark": "group",
    "block quote": "group", "footer": "group",
    "drawing area": "custom", "canvas": "custom", "unknown": "custom", "extended": "custom",
    "embedded": "custom", "redundant object": "custom", "focus traversable": "custom",
}

# Windows words for a container that says nothing unless it has a name.
CONTAINER_WORDS = {"pane", "group", "custom"}

# Windows words for elements that hold typed text, where a hidden answer is possible.
EDIT_WORDS = {"edit", "combobox", "spinner"}

# AT-SPI roles that switch on and off. A plain "push button" does not, so this
# is by AT-SPI role, not by Windows word.
TOGGLE_ROLES = {"check box", "toggle button", "switch", "check menu item"}

# AT-SPI roles that are one choice among several: written [selected] when chosen.
CHOICE_ROLES = {"radio button", "radio menu item"}


def windows_word(role: str) -> str:
    """The Windows control word for an AT-SPI role name."""
    role = (role or "").strip().lower()
    return _WINDOWS_WORD.get(role) or (re.sub(r"[^a-z0-9]", "", role) or "custom")
