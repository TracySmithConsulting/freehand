# The FreeHand Helper for Linux: design note

Status: a proposal for Tracy to read and change, before any code is written.
It follows the agreement on issue #236: the Linux Helper lives in this
repository (`helper/linux/`), is written in Python, and starts with Ubuntu
GNOME. This note is the Linux counterpart of
[computer-helper.md](computer-helper.md) and keeps its rules.

## What it is for

The Windows Helper lets FreeHand help on a person's own computer, using the
accessibility interface that screen readers use. The Linux Helper does the
same on a Linux desktop. The person pairs it once, FreeHand asks it
questions ("which windows are open?", "what is in this one?"), and the Helper
asks the person before it does anything.

Nothing about FreeHand's server changes. The Helper speaks the same
connection (`/api/helper/pair`, `/api/helper/connect`) and answers the same
requests (`windows`, `look`, `about` first), so `core/helper_hub.py` and the
tools it offers stay as they are.

## What exists today (checked on Ubuntu 26.04, GNOME, Wayland)

Before proposing anything, I checked that the main idea works on the setup
Tracy named. From Python, on a normal Ubuntu GNOME session on Wayland:

- `gi.repository.Atspi` imports (Ubuntu packages `python3-gi` and
  `gir1.2-atspi-2.0`).
- The accessibility bus lists the running programs (17 on the test computer).
- A window's contents can be read as a tree with roles, names and states, for
  example `frame "Free Download Manager"` holding `button "Set as Default"`
  and `label "The new interface is turned on."`.

That is the equivalent of what Windows UI Automation gives the Windows
Helper, and it is what Orca reads.

## How it works

The same shape as Windows, in Python:

```
 Your Linux computer                          FreeHand (Docker, or a server)
 ┌─────────────────────────┐   calls out,     ┌──────────────────────┐
 │ FreeHand Helper (Linux)  │ ───────────────> │ /api/helper/connect   │
 │  sees: AT-SPI tree       │  one secure      │  agent asks: look,    │
 │  asks YOU first          │  connection      │  windows, about       │
 └─────────────────────────┘ <─────────────── └──────────────────────┘
```

1. **Pair, once.** FreeHand shows a code like `734-219`. The person types it
   into the Helper, which swaps it for a device token. Same as Windows.
2. **Call out.** The Helper opens one WebSocket to FreeHand and keeps it open.
   Nothing on the computer is opened to the internet.
3. **Answer requests.** Each request is `{type: "request", id, action, args,
   why}`. The Helper replies `{type: "result", id, ok, data | error}`.
4. **Ask first.** As on Windows, the Helper asks before FreeHand looks at the
   screen, in a dialog Orca reads.

### The tree, in the same words as Windows

The Windows Helper sends a window as indented text, one element per line:
`#12 button "Save" [focus]`. The Linux Helper sends the same format, so the
agent's tools and prompts do not change. AT-SPI role names are mapped to the
Windows control names (`push button` to `button`, `frame` to `window`, and so
on), and states to the same markers (`[focus]`, `[selected]`, `[unavailable]`,
`value="..."`). Windows' limits (600 elements, 7,000 characters, depth 30) are
reused so the cost to the model is the same.

## What it can do, in stages

Each stage is its own pull request, tested on a real Ubuntu GNOME session
first, as the Windows stages were.

### Stage 1: Look only

- **Pairing and connecting:** pair by code, store the token, connect, and
  reconnect after a drop.
- **`windows`:** list the open windows (title and program, and which one is in
  front).
- **`look`:** read one window as the tree above.
- **`about`:** the computer's details (Ubuntu version, memory, free disk space,
  battery, network).
- **The asking dialog and Stop**, so the person is in charge from the start.
- It does not click, type, take pictures or install anything.

### Stage 2: Act

- **Press buttons and fill fields** through AT-SPI's own actions (the same
  thing a screen reader's "activate" does), and open apps and websites
  (`xdg-open`).
- **Typing and keys** are the hard part on Wayland (see "Honest limits").
  This stage starts with the accessibility actions, which do not need to
  fake the keyboard, and adds typing only where it can be done safely.
- The same choices as Windows: ask every time, or allow one app for 30
  minutes after a plain-words warning.

### Stage 3: Change

- **Programs:** search, install, update and remove with the distribution's
  own tools. On Ubuntu that means `apt`, and the system asks for the person's
  password in its own window (through polkit). The Helper never sees or types
  the password. Which package systems to include (`apt`, Snap, Flatpak) is a
  question for Tracy below.
- **Known fixes only,** by name, never a command FreeHand writes: sound
  (restart the user's audio services), printer (clear stuck jobs), network
  (reset the connection). Windows' taskbar fix has no safe match on GNOME and
  is left out.
- Changes are asked every time, never "for 30 minutes".

### Not planned

Screenshots, until the Wayland route is checked (below). Other desktops
(KDE, Xfce) and other distributions, until Ubuntu GNOME works.

## Safety

The rules are Windows' rules, carried over:

- **It asks first** for looking, and for acting or changing.
- **Only FreeHand:** no person sees the computer through the Helper.
- **It never types passwords.** It refuses password fields (AT-SPI marks them
  with their own role) and the system's password and lock screens.
- **It never acts in its own window** or in FreeHand's console.
- **It cannot run commands of its own.** FreeHand can only name a program
  or one of the fixed fixes.
- **Stop works at once.** A button in the Helper's window and its menu, and a
  keyboard shortcut (below).
- **The token** is kept in the desktop's secret store (GNOME Keyring) where
  there is one, otherwise in a file only the person's user can read, as
  FreeHand does for its own key.

## Screen readers

The Helper is for people who use Orca, so its own windows must work with it.

- The asking dialog and the settings window use GTK through PyGObject, with
  proper labels, roles and focus, and are tested with Orca before each stage
  is called done.
- The asking dialog takes focus so it is heard straight away, and is the only
  thing that can say yes.
- When FreeHand acts, Orca will announce what changes. As on Windows, that is
  useful but noisy, so a choice between "hear what it does" and "only hear the
  result" is planned for stage 2.

## Honest limits

These are the parts I am least sure of. Each one is checked on a real Ubuntu
GNOME session before the stage that needs it, and what is found goes into
this note.

- **Wayland and typing.** Reading the tree works on Wayland. Faking key presses
  and mouse clicks in other programs is restricted there, so Stage 2 starts
  with accessibility actions, which do not need it. Whether typing can be done
  safely (for example through the desktop's remote-input portal, which asks the
  person) is to be found out.
- **Screenshots on Wayland** go through the desktop's screenshot portal, which
  asks the person each time. That may be acceptable, since FreeHand asks first
  anyway, but it is a different experience from Windows.
- **Some apps expose less.** GTK and Qt programs give a good tree. Chrome and
  Electron apps may need their accessibility switched on, and some give a
  thin tree. The README for the Linux Helper will say which work.
- **"Unavailable" and "focus" markers** need the right AT-SPI states
  (enabled, sensitive, focused). Getting these right is part of Stage 1's
  tests.
- **The Stop shortcut.** Windows uses Ctrl+Alt+Escape. On Wayland a program
  cannot listen for a key anywhere on its own, so the shortcut has to be set
  through the desktop's own keyboard settings, or through a portal. Orca's
  own keys (Insert and Caps Lock) must be avoided, as on Windows. The Stop
  button always works.
- **A tray icon** is not guaranteed on GNOME. Ubuntu ships an extension that
  provides one, but a plain GNOME may not, so everything in the icon's menu
  must also be reachable from the Helper's window.

## How it is built and tested

- **Where:** `helper/linux/`, with its own README beside `helper/windows/`.
- **Language:** Python, with PyGObject for the dialogs and AT-SPI. No new
  server code.
- **Tests:**
  - The parts that need no desktop (the tree writer, the role mapping, the
    request handling, the connection, the pairing) get ordinary pytest tests
    with a fake AT-SPI tree, in `tests/`, so they run on all three CI systems.
  - The AT-SPI part is checked by a small script run by hand on a real
    session, and later, if it can be made to work, in CI with a virtual
    display.
  - The test guard stays satisfied: no tests are removed or switched off.
- **Packaging:** Stage 1 runs from the source tree with one command. A proper
  install (a `.deb`, or a one-line script like `install.sh`) is a later step,
  and is the least settled part of this note.
- **Starting with the computer:** an XDG autostart entry or a systemd user
  service, as the Windows Helper starts with Windows. Off by default until the
  person chooses.

## Questions for Tracy

1. **Stage 1 scope.** Is "pair, `windows`, `look`, `about`, the asking dialog
   and Stop" the right first pull request?
2. **Package systems.** For Stage 3, should the Linux Helper start with `apt`
   only, or include Snap and Flatpak too?
3. **The tree text.** Is it right to copy the Windows format exactly, including
   the Windows control names, so the agent sees one format?
4. **Where the Helper is told about.** Should the README and the
   "Help on my computer" page in FreeHand mention the Linux Helper only once
   Stage 1 is merged?
5. **Anything on Windows' list you would not want on Linux** (for example the
   30-minute allowance for acting).

## AI use

This note was drafted with Claude Code (Anthropic), from reading
`core/helper_hub.py`, `docs/design/computer-helper.md` and the Windows
Helper's source, and from checking AT-SPI on a real Ubuntu session. Cole
reviews and is responsible for what is sent.
