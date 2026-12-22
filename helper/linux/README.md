# FreeHand Helper for Linux

**Early, and not usable yet.** This is the start of a Helper for Ubuntu
GNOME, built in small steps (see the
[design note](../../docs/design/linux-helper.md)). It has not been tried by
anyone using a screen reader, and it cannot be installed or run yet. When it
can, this page will say so, and so will FreeHand's own pages.

## What is here so far

Stage 1, piece four (first half): **who is in charge**. `freehand_helper/consent.py`
holds the rules, with no window: FreeHand must be allowed before it looks; the
person is asked once, in plain words, and a yes holds for the rest of the
session; a no is not remembered, so FreeHand has to ask again; only one question
is on the screen at a time; and **Stop** ends the permission, so FreeHand can
neither see nor do anything until Resume. A yes that arrives after Stop does not
count, and does not come back with Resume.

`freehand_helper/control.py` is how Stop works from anywhere. On Wayland a
program cannot watch for a key press everywhere, so there is no built-in
Ctrl+Alt+Escape as on Windows. Instead the running Helper listens on a private
socket in your own runtime folder (only your user can use it), and a command
sends it one word: `stop`, `resume` or `status`. Once the Helper runs, you will
bind a key of your choice to that command in GNOME's keyboard settings. The windows are in `freehand_helper/window.py`, drawn and agreed before they were
built. A status window opens with focus on **Stop**, shows one line saying what is
happening, and has **Stop** and **Resume** buttons (the one that does not apply
is dimmed, so a screen reader says so). The question FreeHand asks before it
looks is a modal dialog that opens with focus on **No**, so a stray Enter refuses;
Escape is also No. Stopping while a question is open closes it. The windows use
GTK 4 and follow your desktop theme. To try them (needs `python3-gi` and
`gir1.2-gtk-4.0`): `python3 -m freehand_helper.window`. Nothing connects to
FreeHand yet, so no real question appears. `check_windows.py` opens them, asks one
question and prints what a screen reader's interface sees. **Early:** not yet
tested by a person using Orca.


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
