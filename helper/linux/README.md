# FreeHand Helper for Linux

**Early, and not usable yet.** This is the start of a Helper for Ubuntu
GNOME, built in small steps (see the
[design note](../../docs/design/linux-helper.md)). It has not been tried by
anyone using a screen reader, and it cannot be installed or run yet. When it
can, this page will say so, and so will FreeHand's own pages.

## What is here so far

Stage 1, piece two (first half): **pairing**. You can pair this computer with a
FreeHand and see or undo that. It cannot connect or answer yet; that is the
next pull request. Run these from this folder (`helper/linux`):

```
python3 -m freehand_helper pair      # asks for FreeHand's address and the code it shows
python3 -m freehand_helper status
python3 -m freehand_helper unpair
```

`pair` takes `--server`, `--code` and `--name` if you would rather not be asked.
The same rules as the Windows Helper apply to the address: `https://` always;
plain `http://` only for this computer, or for another computer on your home
network after a plain "are you sure" (the answer is No unless you say yes);
never over the internet. The computer's key is kept in GNOME Keyring where
there is one, and otherwise in a file that only your user can read
(`~/.config/freehand-helper/`); if the keyring refuses the key, the file is used
instead, and `unpair` clears both places. It is never printed. An address with a
space, or with a user name or password in it, is refused.

Pairing needs only what Ubuntu already has (Python, and `python3-gi` for the
keyring). Connecting will also need `python3-aiohttp`.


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

Connecting to FreeHand and answering it, the asking dialog and Stop. Each is its own pull request.

## Tests

`tests/test_linux_helper_tree.py` runs against a fake desktop built in plain
Python. It needs no screen, no AT-SPI and none of the Helper's future packages.
