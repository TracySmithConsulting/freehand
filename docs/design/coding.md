# Coding with FreeHand: a safe box, with undo

Status: idea, for Tracy to decide (December 2026). Nothing is built yet.

## What it's for

FreeHand can read a GitHub project today (`core/tools/github_read.py`, used
by the Developer team member), but it can't write code, run it or test it.
People will ask for that:

- "Make me a little web page for my aunt's bakery."
- "Write a script that renames all my photos by date."
- "This Python program crashes. Find out why and fix it."
- "Add a dark mode to my project on GitHub, and open a pull request."

Two kinds of people ask:

1. **People who code**, including blind and DeafBlind developers. They want
   an assistant that works the way Claude Code or Hermes does, but with
   FreeHand's plain words, screen reader output and "asks first".
2. **People who don't code** but want a small thing made. They should never
   need to know what a terminal is.

## The idea in plain words

FreeHand gets a **workbench**: a separate little Linux machine, next to
FreeHand, where it can write files and run programs.

- **It's a sealed box.** It has no keys, no passwords, no memories and no
  view of the person's computer. If a program goes wrong, the box is hurt,
  not the person's things or FreeHand.
- **Everything can be undone.** Before each change FreeHand takes a quiet
  snapshot. "Undo that" puts the files back as they were.
- **Inside the box, FreeHand just works**: writing, editing, running and
  testing don't stop to ask. Anything that **reaches outside** the box asks
  first, as everything in FreeHand does.

## What it can do

| Ask | What happens |
|---|---|
| Start a project | A new folder on the workbench, or a copy of a GitHub project ("open my-app from GitHub"). |
| Read and write files | Read, create, edit and search files. Edits match forgivingly, so a near-miss by the AI doesn't fail. |
| Run things | Run a command, a program or the tests, and say what happened in plain words. Long jobs (a web server, a build) run in the background and can be checked or stopped. |
| Keep a plan | For bigger jobs, a short to-do list the person can read: what's done, what's next. |
| Undo | Go back one step, or to any earlier snapshot, listed in plain words ("before adding the menu"). |
| Show the result | A web page it made opens in the browser through FreeHand's own address. A file can be downloaded. |
| Share the result | Push to GitHub, or open a pull request, after asking. |

## How it works

```
 FreeHand (container)                 Workbench (container)
 ┌────────────────────┐  private     ┌─────────────────────────┐
 │ the agent           │  network,    │ tiny command service     │
 │ coding tools ──────────────────────>│ runs commands, files    │
 │ approvals, memory   │  one token   │ snapshots (git)         │
 │ keys and passwords  │              │ /projects (its own disk)│
 └────────────────────┘              └─────────────────────────┘
```

In words:

- The workbench is **one more service in FreeHand's `compose.yml`**. That
  works on every install: Docker on a server, and the free Docker engine
  inside FreeHand's own Linux on Windows (the FreeHand app sets that up
  already).
- FreeHand talks to it over Docker's **private network**, with a random
  token from `.env`. Nothing else can reach it.
- **FreeHand is not given the Docker socket.** Access to the socket would let
  it control every container on the computer, which is as good as full
  control of the computer. So the workbench is started by `compose`, not by
  FreeHand. That's the main difference from Hermes, which starts a fresh
  container per job.
- The workbench has its own disk (a named volume, `freehand-projects`). It
  has none of FreeHand's `vault/`, `.env` or mounts.
- It runs **hardened**, as Hermes does: no extra Linux powers (`cap_drop:
  ALL`), `no-new-privileges`, a process limit, and memory and CPU limits.
- **It can reach the internet**, because installing packages needs it, but it
  can't reach FreeHand's other containers or the person's own network.

## Safety

**Free inside the box, ask at the edge.** Because the box is sealed, asking
before every edit would only be noise. These do ask, at every permission
level:

- **Pushing to GitHub, or opening a pull request**: it says what's going
  where, as with sending an email.
- **Installing a package**: first it's checked against the public malware
  database (OSV, from Hermes's `osv_check.py`). A package with a known
  malware warning is refused, and FreeHand says why.
- **Giving the box a secret**, such as an API key a program needs: the
  person names the key; it's never read out or saved in a file the AI writes.
- **Deleting a whole project.**

These need no yes, but are always written in the log, in plain words:
commands, edits and test runs inside the box.

**Risky commands** (wiping a disk, a download piped straight into the
shell, and so on) are spotted with Hermes's patterns (`approval.py`) and
asked about even inside the box. They can't harm the person's computer,
but they usually mean the AI has gone wrong, and the person should know.

**Children** don't get the workbench unless a parent switches it on, and
then everything that asks goes to the parent, as elsewhere.

**Team members**: the Developer team member gets the workbench if the
person allows it, in its own folder.

## Screen readers and plain words

- **Changes are told, not dumped.** "I changed 3 lines in `menu.html`:
  added a Dark mode button." The full change (a diff) is one click away, as
  a list of lines added and removed with their line numbers, never colour
  alone.
- **Command output is summarised**: what was run, whether it worked, and the
  first error in plain words. The full output is in a collapsible section
  with a heading, so it's easy to skip.
- **Long output is cut to the useful part**, as Hermes does
  (`tool_output_limits.py`). That helps screen readers, and the AI bill.
- The plan and the snapshots are ordinary lists with headings.

## Cost

- The coding tools are only sent when the words are about code or a
  project (see [economy.md](economy.md)), so everyday chats cost nothing
  extra.
- Shortened output and forgiving edits mean fewer, smaller AI calls.
- The live cost of the current job is shown, so the person can stop a job
  that's getting expensive. (The GitGem article on the other "FreeHand"
  calls this a live cost meter. FreeHand counts AI uses per person per month
  in `core/ai_use.py`, but not the cost of one job yet, so this is new.)

## What comes from Hermes

Hermes is MIT licensed (Copyright (c) 2025 Nous Research), so its code can
be reused if the notice is kept. The plan is to take the ideas and the
core parts, written FreeHand's way, not to copy 27,000 lines.

| Hermes file | Used for | How much |
|---|---|---|
| `tools/environments/docker.py` | The hardening settings for the workbench | The settings, in `compose.yml` |
| `tools/terminal_tool.py`, `process_registry.py` | Running commands, background jobs, time limits | The approach; a much smaller version |
| `tools/file_tools.py`, `file_operations.py` | Reading, writing and searching files | Ported, trimmed |
| `tools/patch_parser.py`, `fuzzy_match.py` | Forgiving edits | Ported nearly as is |
| `tools/checkpoint_manager.py` | Snapshots and undo, with a hidden git store | Ported, simplified (one workbench, not many folders) |
| `tools/approval.py` | Spotting risky commands | The patterns |
| `tools/osv_check.py` | The malware check for packages | Ported as is (169 lines) |
| `tools/todo_tool.py` | The plan | Ported, with plain-words output |
| `tools/tool_output_limits.py` | Cutting long output | The approach |
| `tools/path_security.py` | Keeping file paths inside the project | Ported as is |

Not taken: Hermes's other places to run code (SSH, Modal, Daytona,
Singularity). The workbench covers FreeHand's installs. A server can be
added later if people ask.

## Building it, in stages

1. **The workbench, files and running.** The compose service, the command
   service, and tools to read, write, edit, search and run. Snapshots and
   undo from the start, because undo is what makes it safe to try.
2. **Plain-words results.** Summaries, the accessible change view, the plan
   list, cutting long output, and the cost of the job.
3. **GitHub.** Copy a project in, and push or open a pull request after
   asking, using the person's GitHub connection. The key is handed to one
   push at a time, never stored in the box.
4. **Packages, safely.** The malware check, and the risky-command patterns.
5. **Showing results.** A web page made in the box opens through
   FreeHand's address.

Each stage has tests, and stage 1 is tried in a throwaway setup first,
never on Tracy's own FreeHand.

## Questions for Tracy

1. **Who first?** People who code (more like Claude Code), or people who
   don't (more like "make me a little page")? The workbench is the same;
   the words and the tools offered differ.
2. **On or off by default?** Suggestion: off, with a switch in Settings
   ("Let FreeHand write and run programs, in a safe box"), because it adds a
   container and uses disk space.
3. **Disk space:** a limit for the workbench, for example 5 GB, with a
   warning as it fills?
4. **Internet in the box:** always on, or only while installing packages?
   Only-while-installing is safer, but some programs need the internet
   to run.
5. **Hosted FreeHands** (a client on a server): one workbench per person,
   or one shared with a folder each? One per person is safer, but costs
   more memory.
