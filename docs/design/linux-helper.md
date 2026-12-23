# The FreeHand Helper for Linux: design note

Status: a proposal for Tracy to read and change, before any code is written.
It follows the agreement on issue #236, and covers the five things Tracy asked
the note to cover (each has its own section below): the Linux Helper lives in this
repository (`helper/linux/`), is written in Python, and starts with Ubuntu
GNOME. This note is the Linux counterpart of
[computer-helper.md](computer-helper.md) and keeps its rules.

1. [What FreeHand's side assumes about Windows](#what-freehands-side-assumes-about-windows)
2. [Passwords](#passwords)
3. [Tests that run without a desktop](#tests-that-run-without-a-desktop)
4. [Nothing new in FreeHand's main install](#nothing-new-in-freehands-main-install)
5. [Marked "Early" until real people have used it](#marked-early-until-real-people-have-used-it)

## What it is for

The Windows Helper lets FreeHand help on a person's own computer, using the
accessibility interface that screen readers use. The Linux Helper does the
same on a Linux desktop. The person pairs it once, FreeHand asks it
questions ("which windows are open?", "what is in this one?"), and the Helper
asks the person before it does anything.

Stage 1 needs no change to FreeHand's server. The Helper speaks the same
connection (`/api/helper/pair`, `/api/helper/connect`) and answers the same
requests (`windows`, `look`, `about` first). Some of the server's wording and
tools do assume Windows, though, so a few small server changes will be wanted
later. The next section lists them, so none is a surprise.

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

## What FreeHand's side assumes about Windows

I read `core/helper_hub.py`, the agent's instructions and the "Help on my
computer" page. This is everything I found that assumes Windows. None of it
stops Stage 1 from working; each item says when it would start to matter.

**In `core/helper_hub.py` (tool descriptions the model reads):**

| Where | Assumes | Matters from |
|---|---|---|
| `computer_look`: "through Windows accessibility" | Windows UI Automation | Stage 1: wording only |
| `computer_open`: "like notepad, chrome, outlook" | Windows program names | Stage 2 |
| `computer_about`: "Windows version" | Windows | Stage 1: wording only |
| `computer_programs`: "Windows' installer (winget)", ids "like Zoom.Zoom" | winget and its ids | Stage 3 |
| `computer_package`: "Windows may show its own" prompt | Windows' prompt | Stage 3 |
| `computer_fix`: the `taskbar` fix, "restart Windows Explorer" | Windows Explorer | Stage 3 |
| `KEYWORDS`: `notepad`, `word`, `excel`, `outlook`, `chrome` | Windows apps decide when the computer tools are offered | Stage 1: a Linux user asking about "gedit" or "LibreOffice" may not bring the tools in |
| `CHANGE_KEYWORDS`: `taskbar`, `start`, `zoom`, `teams` | Windows words | Stage 3 |

**Elsewhere:**

- **One computer at a time.** `device_now()` picks the person's most
  recently connected computer, and the tools take no device argument. If the
  same person has a Windows PC and a Linux laptop connected, the model cannot
  choose between them, and the Windows-only wording above could send the wrong
  request to the wrong machine. Neither Helper tells FreeHand which system it
  is on. This is the item most worth deciding early: the simplest fix is for
  the Helper to say what it runs on (`os: "linux"`) when it connects, and for
  the tool wording and the fix list to follow that.
- **The agent's instructions** (`core/agent_config.py`) say only "the FreeHand
  Helper works the screen of the person's computer", which is true on Linux.
- **The "Help on my computer" page** (`freehand/static/index.html`) tells people
  to download `FreeHand.exe` or build `FreeHandHelper.exe` with `build.cmd`. It
  needs a Linux line, but only once Stage 1 is merged and marked Early (see
  below).
- **`helper/windows/README.md`** and `docs/design/computer-helper.md` are
  Windows documents and stay as they are; the Linux Helper gets its own.

### How FreeHand will know it is a Linux computer

When the Linux Helper connects, its first message tells FreeHand what it is and
what it can do:

```
{"type": "hello", "os": "linux", "can": ["windows", "look", "about"]}
```

`can` lists the requests it answers, so it grows stage by stage. In a later,
separate pull request, `core/helper_hub.py` keeps this with the connection and
then:

- offers the model only the tools in `can` (so no screenshot tool and no
  taskbar fix are offered to a Linux computer that cannot do them);
- uses the wording for that system ("the computer's accessibility", the
  Linux system name instead of "Windows version", `apt` instead of winget);
- takes `taskbar` out of the fix list unless the computer is Windows.

**It needs no server change to start.** The server today ignores any message
that is not a result (`received()` returns early), so Stage 1 can send `hello`
already and nothing breaks. Until the server pull request is merged, the model
may still ask for something the Linux Helper cannot do, which is what the next
part is for.

### What the Helper says when it is asked for something it cannot do

Never a crash, never silence: a plain sentence that the model can pass on. The
Windows Helper already does this ("This Helper can't do X yet."); the Linux one
is more specific:

| Asked for | The Helper answers |
|---|---|
| a screenshot | "This Linux Helper can't take pictures of windows yet." |
| clicking, typing, opening, or moving a window (before Stage 2) | "This Linux Helper can only look for now. Clicking and typing come later." |
| installing, updating or removing programs (before Stage 3) | "This Linux Helper can't install or change programs yet." |
| the `taskbar` fix, at any stage | "A Linux computer has no taskbar to restart, so there is nothing to fix there." |
| a Windows program id, such as `Zoom.Zoom` (Stage 3) | "That looks like a Windows program id. On this computer programs are found with apt." |
| a password field | "That's a password field. FreeHand never types passwords: please type it yourself." (as on Windows) |
| anything else it does not know | "This Linux Helper can't do that." |

Each answer is a normal result with `ok: false` and the sentence in `error`, so
the server needs no change to pass it on.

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
  own tools: `apt` first, then Snap (Ubuntu uses it for everyday programs such
  as Firefox), and Flatpak later. The system asks for the person's password in
  its own window (through polkit). The Helper never sees or types the password.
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
- **It never reads out or types a password.** See "Passwords" below.
- **It never acts in its own window** or in FreeHand's console.
- **It cannot run commands of its own.** FreeHand can only name a program
  or one of the fixed fixes.
- **Stop works at once.** A button in the Helper's window and its menu, and a
  keyboard shortcut (below).
- **The token** is kept in the desktop's secret store (GNOME Keyring) where
  there is one, otherwise in a file only the person's user can read, as
  FreeHand does for its own key.

## Passwords

The Linux Helper must never read out a password box or type into one, as on
Windows. What the Windows Helper does (`FreeHandHelper.cs`) is: it writes
`[password, hidden]` in place of a password field's value (`IsPassword`); it
refuses to type into one ("FreeHand never types passwords: please type it
yourself"); it leaves password fields out of screenshots; and it marks a window
or field whose name looks secret (`LooksSecret`: "password", "token", ".env",
"recovery code" and so on) so the asking dialog adds a "CAREFUL" warning. The
Linux Helper does the same, in layers, so that one failing does not expose
anything:

**Reading as well as typing.** The promise is the same for looking. Two things
about what Windows does today, so the promise is exact:

- The tree never contains what is in a password box (`[password, hidden]`), and
  screenshots black them out. The Linux Helper keeps this, from the first day.
- Windows asks once per session ("Allow it to look?"), and shows the "CAREFUL"
  warning for a name that looks like secrets only when it is asked to *act*,
  as far as I can see in the code. For Linux I would go a step further, as you
  describe: before it looks at a window whose title or program looks like a
  password manager, a key file or a recovery code, the Helper asks again for
  that window, with the same warning, even if looking was already allowed for
  the session. (If you want the Windows Helper brought in line, that is a
  separate pull request.)

The layers:

1. **The role.** AT-SPI gives a password entry its own role, `PASSWORD_TEXT`.
   When the tree writer meets one, it writes `[password, hidden]` and never
   asks for the value. A test checks this with a fake password entry whose
   value is a known string, and fails if that string appears anywhere in the
   output.
2. **Masked fields that are not marked.** Some programs may hide what is typed
   without using the password role. How common that is on Ubuntu GNOME, and
   whether AT-SPI shows it in some other way, is to be found out on a real
   session in Stage 1. Until then the tree writer errs on the side of hiding:
   an entry whose name contains one of the password words is written as hidden
   too.
3. **Typing** (Stage 2). The Helper refuses to type into a password field, with
   the same plain message, and the asking dialog shows the same "CAREFUL"
   warning for names that look secret (`LooksSecret` ported with its word list).
4. **Whole windows.** It refuses to read or act in the desktop's own password
   and authorisation prompts (the polkit "authenticate" box, the GNOME keyring
   prompt) and the lock screen. These are recognised by the program that owns
   them; the exact names are checked on a real Ubuntu session in Stage 1.
5. **Screenshots** are not planned yet. When they are, password fields are left
   out, as on Windows.
6. **Installing** (Stage 3). The Helper never passes a password. The system's
   own prompt asks for it, in its own window, and the Helper only waits.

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
- **Language:** Python, with PyGObject for the dialogs and AT-SPI.
- **Small pull requests.** Stage 1 is several, in this order, each reviewable on
  its own:
  1. The tree writer, the role mapping and the password rules, tested against
     a fake desktop. No connection and no real AT-SPI.
  2. Pairing and the connection to FreeHand.
  3. The real AT-SPI reader behind the same interface.
  4. The asking dialog and Stop, tested with Orca.
  5. The Linux README, marked Early.

### Tests that run without a desktop

GitHub's test machines have no screen, and Windows and macOS have no AT-SPI at
all. So the Helper's logic never touches AT-SPI directly. It talks to a small
`Desktop` interface (list the windows, walk one window's elements, read an
element's role, name, states and value), and there are two implementations:

- **A fake desktop** that builds a tree in plain Python. Every test in
  `tests/` uses this one, so they run on all three CI systems and with both
  Python versions, with no `gi` module installed. The tests cover the tree
  text, the role and state mapping, the size limits, the password rules, the
  request handling and the pairing.
- **The real one**, which imports `gi.repository.Atspi` only when it is created.
  It is checked by a short script run by hand on a real Ubuntu GNOME session,
  and the result is written in the pull request. If a virtual display in CI
  turns out to work, it can be added later.

The test guard stays satisfied: no test is removed, skipped or marked
expected-failure. (That is why the real-desktop check is a script, not a
`pytest` test that would have to be skipped on CI.)

## Nothing new in FreeHand's main install

The Linux Helper's parts come from Ubuntu's own packages, and nothing is added
to FreeHand's main install: the root `pyproject.toml`, `requirements-docker.txt`
and the Docker image do not change. The tests in `tests/` do not need those
parts to run (see "Tests that run without a desktop"). What the Helper needs
stays in `helper/linux/`.

- PyGObject and the AT-SPI bindings come from Ubuntu's own packages
  (`python3-gi`, `gir1.2-atspi-2.0`, `gir1.2-gtk-3.0` or 4.0), not from pip, so
  they are listed in `helper/linux/README.md` and not in any Python
  requirements file the server uses.
- The WebSocket connection uses a library the main install already has:
  aiohttp (in the root `pyproject.toml`). On Ubuntu it comes from
  `python3-aiohttp`, so no requirements file is needed.
- The Helper's code is not packaged into `freehand-agent` on PyPI and is not
  in the Docker image.
- Its tests import nothing outside the standard library and what the main test
  setup already installs.

## Marked "Early" until real people have used it

The Linux Helper has not been used by anyone, and Tracy cannot test it on Linux
herself. So until real people have used it, including with Orca:

- `helper/linux/README.md` starts with a plain line: "Early: not yet tried by
  people using a screen reader. It may not work for you. Please tell us."
- The "Help on my computer" page in FreeHand and the main README say Early too,
  and only get a Linux line once Stage 1 is merged.
- Each stage's pull request lists what was tried, on what (Ubuntu version,
  desktop, screen reader) and by whom, and what was not tried.
- "Early" comes off only when Tracy agrees, after people using Orca have tried
  it and said it works.

## Decisions (Tracy, December 2026)

From Tracy's answers on this pull request:

1. **Stage 1 scope:** pair, `windows`, `look`, `about`, the asking dialog and
   Stop, as the first stage (in small pull requests).
2. **Package systems:** `apt` first, then Snap (Ubuntu uses it for everyday
   programs such as Firefox), and Flatpak later. This note's Stage 3 follows
   that order.
3. **The tree text:** copy the Windows format exactly, so the model sees one
   format.
4. **Telling people about it:** only once Stage 1 is merged, and marked "early"
   until real people have used it, including with Orca.
5. **Rules:** nothing dropped from Windows. Keep the same rules.

Later, from Tracy's answers to the two questions that were open here:

6. **The `hello` message:** yes, the Helper says what it is and what it can do
   when it connects, with FreeHand's side in a separate pull request. In that
   pull request the list may only narrow what FreeHand offers, never add to it:
   FreeHand offers a tool only if FreeHand itself knows it and the Helper lists
   it, and it treats the system's name as one of a short list it knows, not as
   words to pass on.
7. **Two computers:** the most recently connected one is fine for now. Asking
   which one can come later.

## AI use

This note was drafted with Claude Code (Anthropic), from reading
`core/helper_hub.py`, `docs/design/computer-helper.md` and the Windows
Helper's source, and from checking AT-SPI on a real Ubuntu session. Cole
reviews and is responsible for what is sent.
