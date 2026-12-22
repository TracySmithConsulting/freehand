# FreeHand Helper for Linux

**Early, and not usable yet.** This is the start of a Helper for Ubuntu
GNOME, built in small steps (see the
[design note](../../docs/design/linux-helper.md)). It has not been tried by
anyone using a screen reader, and it cannot be installed or run yet. When it
can, this page will say so, and so will FreeHand's own pages.

## What is here so far

Stage 1, `about`: **the computer's details**, as the Windows Helper gives them
(`freehand_helper/about.py`): the system name and version, the computer's name,
how long it has been on, memory, free space on each real disk, the battery
(laptops only) and whether it is on a network. Each fact comes from plain files
under `/etc`, `/proc` and `/sys`, so it needs no extra package, and a fact that
cannot be read is left out, not guessed. It does not include the person's name
(a drive mounted at `/media/<name>/USB` is shown as just `USB`), their network's
name or address, or any file. Nothing answers it yet; the
connection comes in a later pull request.


Stage 1, piece three: **the real AT-SPI reader**. `freehand_helper/atspi.py`
reads an Ubuntu GNOME session through AT-SPI and answers `windows` and `look`
(`freehand_helper/look.py`) with the same keys as the Windows Helper. It
leaves out the shell's own windows (the top bar, the lock screen and the system
password prompts) and anything not on screen. To see what it reads on your
own desktop, with nothing sent anywhere:

```
python3 helper/linux/check_desktop.py            # the window in front
python3 helper/linux/check_desktop.py "Notes"    # a window with "Notes" in its title
```

It needs the Ubuntu packages `python3-gi` and `gir1.2-atspi-2.0`, which a normal
desktop already has.


Piece one: **the tree writer**. It turns a window into the same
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

Pairing and connecting to FreeHand, the asking dialog and Stop. Each is its own pull request.

## Tests

`tests/test_linux_helper_tree.py` runs against a fake desktop built in plain
Python. It needs no screen, no AT-SPI and none of the Helper's future packages.
