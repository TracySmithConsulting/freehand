# FreeHand Helper for Linux

**Early, and not usable yet.** This is the start of a Helper for Ubuntu
GNOME, built in small steps (see the
[design note](../../docs/design/linux-helper.md)). It has not been tried by
anyone using a screen reader, and it has no installer yet: it runs from this
folder. When it is ready for people to use, this page will say so, and so will
FreeHand's own pages.

## What is here so far

Stage 1, piece two (second half): **connecting and answering**. Once paired,

```
python3 -m freehand_helper run
```

opens the Helper's window and connects to FreeHand (`freehand_helper/connection.py`),
as the Windows Helper does: one connection that the Helper opens and keeps open,
with nothing on this computer opened to the network. It answers `windows`,
`look` and `about`, and asks you before FreeHand looks at anything. Before it
reads a window whose title or program looks like it holds passwords or secret
keys (a password manager, a `.env` file, a key file, recovery codes), it asks
again about that window, with a warning, even if looking was already allowed;
that yes is for one look only. When it
connects it tells FreeHand it is a Linux computer and what it can do
(`{"type": "hello", "os": "linux", "can": ["windows", "look", "about"]}`), so
FreeHand offers the AI only those tools. Anything else gets a plain sentence FreeHand can pass on,
such as "This Linux Helper can only look for now. Clicking and typing come later."
After a drop it tries again every 5 seconds. If this computer is removed in
FreeHand, the Helper forgets its pairing and tells you to pair again. If FreeHand
turns it away without saying why (an older FreeHand does that for a removed
computer), the window says so, and the Helper tries only once a minute. **Stop** closes the connection and
**Resume** opens it again. Closing the window ends it. It needs `python3-aiohttp`
(`sudo apt install python3-aiohttp`), the same library FreeHand itself uses.

Stage 1, piece two (first half): **pairing**. You can pair this computer with a
FreeHand and see or undo that. Run these from this folder (`helper/linux`):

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
keyring).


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
Escape is also No. The question's window takes its heading as its name, so a
screen reader announces what is being asked. Stopping while a question is open closes it. The windows use
GTK 4 and follow your desktop theme. To try them (needs `python3-gi` and
`gir1.2-gtk-4.0`): `python3 -m freehand_helper run`, which also connects. `check_windows.py` opens them, asks one
question and prints what a screen reader's interface sees. **Early:** not yet
tested by a person using Orca.


Stage 1, `about`: **the computer's details**, as the Windows Helper gives them
(`freehand_helper/about.py`): the system name and version, the computer's name,
how long it has been on, memory, free space on each real disk, the battery
(laptops only) and whether it is on a network. Each fact comes from plain files
under `/etc`, `/proc` and `/sys`, so it needs no extra package, and a fact that
cannot be read is left out, not guessed. It does not include the person's name
(a drive mounted at `/media/<name>/USB` is shown as just `USB`), their network's
name or address, or any file.


Stage 1, piece three: **the real AT-SPI reader**. `freehand_helper/atspi.py`
reads an Ubuntu GNOME session through AT-SPI and answers `windows` and `look`
(`freehand_helper/look.py`) with the same keys as the Windows Helper. It
leaves out the shell's own windows (the top bar, the lock screen and the system
password prompts), the frames GNOME draws around older (X11) programs, the desktop
icons, and anything not on screen. To see what it reads on your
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

Stage 2 (clicking, typing and opening programs) and Stage 3 (installing and
changing programs), as in the design note. An installer, and a key binding for
Stop, come before anyone is asked to use it.

## Tests

`tests/test_linux_helper_tree.py` runs against a fake desktop built in plain
Python. It needs no screen, no AT-SPI and none of the Helper's future packages.
`tests/test_linux_helper_connection.py` runs the connection loop for real, on its
own thread, against a pretend FreeHand: hello first, an answer to each request,
trying again after a drop, Stop and Resume, and a computer removed in FreeHand.
