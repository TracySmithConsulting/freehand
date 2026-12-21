# FreeHand Helper for Linux

**Early, and not usable yet.** This is the start of a Helper for Ubuntu
GNOME, built in small steps (see the
[design note](../../docs/design/linux-helper.md)). It has not been tried by
anyone using a screen reader, and it cannot be installed or run yet. When it
can, this page will say so, and so will FreeHand's own pages.

## What is here so far

Stage 1, piece one: **the tree writer**. It turns a window into the same
indented text the [Windows Helper](../windows/README.md) writes, so the AI
sees one format:

```
#1 window "Notes"
  #2 toolbar (no name)
    #3 button "Save" [focus] shortcut=Ctrl+S
    #4 edit "Title" value="Shopping"
  #5 edit "Password" [password, hidden]
```

- `freehand_helper/tree.py`: the writer, with the Windows Helper's limits.
- `freehand_helper/roles.py`: AT-SPI role names in the Windows Helper's words.
- `freehand_helper/desktop.py`: the small shape the Helper needs from a
  desktop, so the logic can be tested without one.

A password field is written `[password, hidden]` and its contents are never
read.

## What is not here yet

Pairing and connecting to FreeHand, reading a real desktop through AT-SPI, the
asking dialog and Stop. Each is its own pull request.

## Tests

`tests/test_linux_helper_tree.py` runs against a fake desktop built in plain
Python. It needs no screen, no AT-SPI and none of the Helper's future packages.
