# Coding with FreeHand: a safe box, with undo

Status: Tracy's decisions are at the end (12 December 2026). All six
stages are built: `workbench/` (the box, its command service and its
internet gate), the
tools in `core/tools/workbench.py`, the switch in Settings, and the
Workbench page.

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
  key the workbench makes on its first start. The key sits in a small
  volume only FreeHand's group can read; people's programs in the box
  can't. Nothing else can reach it.
- **FreeHand is not given the Docker socket.** Access to the socket would let
  it control every container on the computer, which is as good as full
  control of the computer. So the workbench is started by `compose`, not by
  FreeHand. That's the main difference from Hermes, which starts a fresh
  container per job.
- The workbench has its own disk (a named volume, `freehand-projects`). It
  has none of FreeHand's `vault/`, `.env` or mounts.
- It runs **hardened**, as Hermes does: no extra Linux powers (`cap_drop:
  ALL`), `no-new-privileges`, a process limit, and memory and CPU limits.
- **The internet is off until it's needed.** The workbench sits on a private
  network with no way out except a small gate (a web proxy service) that
  FreeHand opens and closes. When installing a package, or a program that
  needs the internet, FreeHand asks "May the workbench use the internet for
  this?", opens the gate, and closes it again when the job is done. A gate
  is used because, without the Docker socket, FreeHand can't plug networks
  in and out. Even with the gate open, the box can't reach FreeHand's other
  containers or the person's own network.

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
3. **Showing results.** A web page made in the box opens through
   FreeHand's address, and a file can be downloaded. This comes early
   because people who don't code come first, and seeing the result is the
   point for them.
4. **Packages and the internet, safely.** The internet gate, the malware
   check, and the risky-command patterns.
5. **GitHub, for people who code.** Copy a project in, and push or open a
   pull request after asking, using the person's own GitHub key. The key
   is handed to one push at a time, never stored in the box.
6. **Working well, whatever the model.** A clear goal, the job broken
   into features, looking before changing, and proof that it works,
   built into the tools so a weaker model is held to them too.

Each stage has tests, and stage 1 is tried in a throwaway setup first,
never on Tracy's own FreeHand.

### What stage 1 does, and what it learned

- Seven tools, sent only when the owner has switched the workbench on and
  the words are about code: start or list projects, read (or list a
  folder), search, write, change part of a file, run a command, and undo
  (list the snapshots, or go back).
- The command service (`workbench/service.py`) does no file work itself.
  For each request it starts `workbench/ops.py` as the person's own Linux
  user, so a program can only reach that person's folder. It keeps just
  the powers it needs for that (making users and folders, and counting
  disk space), and nothing a program runs keeps any of them.
- No background jobs yet: when a command finishes, anything it left
  running is stopped. Long-running things (a web server to show a page)
  come with stage 3.
- Tried in a throwaway box: one person's program couldn't read another's
  folder, the key, or the list of people; it couldn't reach the internet,
  become the administrator or use the service without the key. A program
  that copies itself endlessly (a "fork bomb") first filled the box, so
  each person now has a limit of 200 programs at once, and finished
  programs are tidied away (`init: true`). A program writing past the
  disk limit is stopped there, and going back still works when full.
- The workbench service runs all the time but sits idle (a few MB of
  memory) while switched off; FreeHand just doesn't send it anything.

### What stage 2 does

- **Plain words**: every result starts with a `said` line for the person
  (`core/tools/workbench.py`), and a failed run names the line that says
  what went wrong (for Python, the last line of the error). Each step
  shows while FreeHand works (`core/progress.py`).
- **The plan**: `workbench_plan`, a list of up to 30 steps (to do, doing,
  done), kept in the person's folder.
- **The Workbench page**: the person's own projects, the plan and the
  changes, newest first. "What changed" lists each line added or removed
  with its number, in words; a coloured edge only helps. "Go back to
  before this" doesn't ask first, because going back is kept and can be
  undone too.
- **The cost of the job**: the console shows the AI calls and tokens used
  so far on a message, with a Stop button. Stop ends the job after the
  current step and replies with the steps done, with no further AI call.
  FreeHand has no prices for the many AI services it works with, so it
  shows use, not money.

### What stage 3 does

- **`workbench_show`** gives the person a link: a project's page (its
  `index.html`, or another file), a download of a file, or the whole
  project as a zip (without the big folders that can be made again).
  The Workbench page has "Open the page" and "Download the whole
  project".
- **The link is the pass**, as the page has no FreeHand key: it names one
  person's project, is signed with a key only FreeHand has
  (`vault/workbench-links.key`), and runs out after 12 hours.
  `/workbench-view/<link>/<file>` serves the files, so a page's own
  links (its stylesheet, its pictures) work.
- **Fenced off**: every file comes with the browser's sandbox (a
  Content-Security-Policy without `allow-same-origin`), so the page runs
  as if from nowhere. Tried in Edge: a page's script couldn't read
  FreeHand's key from the browser, or use FreeHand. `Referrer-Policy:
  no-referrer` keeps the link from going to sites the page loads from.
- **Not yet**: programs that need to keep running to be seen (a web app
  with its own server). Pages made of files (HTML, CSS, JavaScript,
  pictures) cover the "make me a little page" case.
- The Claude desktop app's own browser pane blocks a sandboxed page's
  stylesheet (`ERR_BLOCKED_BY_CLIENT`); Edge and other browsers don't.

### What stage 4 does, and what it found

- **`workbench_install`** puts Python packages into a project's `.venv`
  (named, or from its `requirements.txt`). Node.js packages work the same
  way once Node is in the workbench; it isn't yet, to keep the box small.
- **The malware check**: each name is looked up in OSV
  (`api.osv.dev`, from FreeHand, before asking). A `MAL-` entry means
  refused, with a word about look-alike names. If OSV can't be reached,
  nothing is installed. It's checked again just before installing.
  Names must look like package names, so nothing else can ride along in
  the command; a requirements line FreeHand can't check (a web address,
  `-r`, a path) is refused.
- **Asking**: installing, a command run with `internet: true`, and a
  risky-looking command each make an approval, at every permission level
  (`core/agent.py`, `workbench.ask_first`). An approved step runs exactly
  as it was shown. Malware is refused before anyone is asked. A command
  with the internet that installs packages itself is refused: packages go
  through `workbench_install`.
- **The gate** (`workbench/gate.py`, service `workbench-gate`): a small
  web proxy on the workbench network and the ordinary one. FreeHand opens
  it for one person, with a one-time password handed only to that run
  (as `HTTPS_PROXY`), and shuts it when the run ends; the result says
  which sites were used. Even open it connects only to addresses on the
  internet (each name looked up once, every address checked, and that
  exact address used), on ports 80 and 443. It runs as nobody, with no
  Linux powers and a read-only disk.
- **Risky commands**: wiping a top folder, a download piped into a shell,
  hidden encoded commands, writing over a disk, a fork bomb, opening every
  file to everyone, stopping everything, a hidden way in, a miner.
- **Found in the trial, and fixed**: programs in the box could reach
  FreeHand's own web address, because FreeHand shares the workbench
  network to send it requests (they'd still have needed FreeHand's key).
  FreeHand now turns away every request, websockets included, from the
  workbench's and the gate's addresses (`KeepTheWorkbenchOut` in
  `server.py`). The box has no Linux powers to fake its address.
- **Tried in a throwaway setup**: without a yes the box reached nothing;
  with one it reached example.com and PyPI only, and still not FreeHand,
  the cloud metadata address or the gate's own controls. `six` installed
  and imported. `requessts` (a real malware entry) was refused, before
  asking and on the approved path. `curl` isn't in the workbench; Python
  is used for web requests.

### What stage 5 does

- **A GitHub key of the person's own.** FreeHand's GitHub connection
  (through the Open Connector) can't lend its key to `git`, so on 13
  December 2026 Tracy chose a key the person makes on GitHub (a
  fine-grained one, limited to the projects they choose, with Contents
  and Pull requests: read and write). They paste it on the Workbench
  page, under GitHub. FreeHand checks it with GitHub, keeps it encrypted
  in the vault (`vault/workbench-github.json`, one key per person), and
  never sends it to the page or the AI. It goes when the person leaves
  FreeHand, or with Remove the key.
- **`workbench_github_copy`** copies a project in (`git clone`). Public
  projects need no key. It asks first, at every level.
- **`workbench_github_save`** makes one save (commit) with the
  description given, pushes it to a branch (a new `freehand/...` one,
  named after the change, unless a branch is given), and opens a pull
  request unless asked not to. It never overwrites: if GitHub has newer
  work on that branch, nothing is pushed. It asks first, at every level,
  saying what goes where: the GitHub project, the branch, the
  description and the files.
- **The key, for one push only.** It goes to the box in that one
  request, and git asks for it through a helper that reads it from that
  run's environment: it's never on a command line or in a file. The
  project's own git hooks are switched off, and a project whose git
  settings could send its changes or the key elsewhere (`url.*`,
  `credential.*`, `http.*`, `include*`, a push address, `core.sshCommand`
  and the like) is refused. The gate opens for github.com alone, and
  only for encrypted connections. Pull requests are opened by FreeHand
  itself, through GitHub's API.
- **Tried in a throwaway setup** (Linux, the workbench image): a copy and
  a save to a stand-in GitHub, where the project's own hook didn't run
  and the key was nowhere in the project afterwards; then a real public
  project (octocat/Hello-World) copied in through the gate. While the
  gate was open for GitHub, example.com was refused, and once shut,
  nothing got through. Pushing to the real GitHub wasn't tried, because
  that needs someone's key: the first real save is worth watching.

### What stage 6 does

Tracy's point (13 December 2026): good code depends on the model and on
knowing what you want, and people who don't know that will just say
FreeHand isn't good at coding. So the workbench now gives every model
the same way of working, and the tools enforce the parts that matter
most, because weaker models forget instructions.

- **The way of working** goes into the AI's instructions whenever the
  workbench tools are offered: know the goal, break the job into
  features, look before changing, prove it, and say honestly what was
  and wasn't checked.
- **The goal.** Before a new job that's more than a small change, the AI
  asks up to three plain questions: what it should do, who will use it,
  and how they'll know it works. The answers are the plan's goal, shown
  on the Workbench page. Technical choices are the AI's to make and
  explain, not the person's to answer.
- **Features.** A bigger job's plan is a list of small features, each
  with its check (how we'll know it works), worked on one at a time.
  For a project copied from GitHub, the features can become GitHub
  issues, after asking (it says which issues go where). A pull request
  says "Closes #n" for the features it finishes, so merging it closes
  them.
- **Looking before changing** (enforced). A file must be read in this
  job before it's edited or written over; new files are fine. A copy
  from GitHub comes with a map: folders, kinds of file, the files that
  say how it runs, its tests, and the start of its README
  (`workbench_project`, action `map`).
- **Proof** (enforced). A feature can be marked done only after a
  command ran and worked since the last change, and that command is
  kept as the feature's proof (the AI can't write its own). If the AI
  goes to answer after changing files with nothing run since, it's sent
  back once to run a check, or to say plainly what isn't checked.
- **Room to check.** A workbench job could take only 5 steps before
  stopping to report back, which cut coding off before the proof. It's
  now up to 25; the cost shows while it works, and Stop is there.
- **About the model.** When the model looks like a smaller one (mini,
  haiku, lite, 8B and the like), the AI says once a day, in one
  sentence, that coding goes better with a stronger model, which the
  owner can choose in Settings.

### After the first real job (14 December 2026)

Tracy had FreeHand make a music bingo card generator. Stage 6 did its
job (a goal, four features, each done only after a test), and three
things were mended:

- **Links copied out wrongly.** The AI copied a link out by hand and
  dropped two characters, then said the link had "expired" (it had
  hours left). Every reply's workbench links are now checked, and one
  that wouldn't open is made again for the same project and person;
  never for anyone else's project. A link's result says when it runs out,
  in the person's own time.
- **Node.js is in the workbench**, taken from its official image (node
  and npm only; Debian's npm doubled the box's size). Without it the AI
  rewrote the page's JavaScript in Python to test it, so the proof
  tested a copy. It also asked three times to install an npm package
  called "nodejs"; names of what's already in the workbench (node, npm,
  python3, pip, git) are now refused as packages, with a plain reason.
- **Checks run the real code**: the way of working says so.

### In ready-made installs (14 December 2026)

Until now only a FreeHand built from the code had the workbench. Now the
installs people download (install/compose.yml), and hosted FreeHands
(scripts/provision_tenant.py), have it too, still off until the owner
switches it on:

- **One published image**, `freehand-workbench`, runs both the workbench
  and its internet gate. images.yml builds and signs it with FreeHand's
  other images, and a release names it by fingerprint like the others.
- **The same fences** as the developers' compose.yml (tests check they
  stay the same): no powers beyond giving each person their own user,
  read only, limits on memory and programs, and a network with no way out
  but the gate.
- **The key's group must be FreeHand's.** FreeHand runs as whoever owns
  its data folder (the vault), so on Linux the installer writes that
  folder's group into `.env` as `GID`, and the workbench gives its key to
  that group. Tried in a throwaway copy of an install, with FreeHand
  running as user 1500: a project was made and programs ran; with the
  group wrong, FreeHand couldn't read the key, and another user couldn't
  either. Hosted FreeHands already set `GID`; Windows uses 1000, as
  before.

### Sharing with the team folder (14 December 2026)

- **`workbench_share`**: "share my menu project with Sam" (or with
  everyone) asks first, then keeps a copy in the team folder, and Sam gets
  a notice. Sam's "take a copy" makes it Sam's own project, with a
  snapshot saying where it came from; a name that's taken gets a number.
  Copies don't stay in step. "Stop sharing" takes it out of the team
  folder; copies already taken stay. Children can't be sent a project.
- **Nothing reads a folder with more power than its owner has.** The copy
  is packed as the sharer (the zip download's packing, which leaves out
  links and the big folders that can be made again) and unpacked as the
  taker, with every path checked. The team folder (`/projects/team`) is
  the service's alone: nobody's programs can open it.
- Shared copies count towards the disk limit. Sharing the same project with
  the same people again replaces the older copy.
- When someone leaves, what they shared goes, and so does what was shared
  with them alone.
- Tried in a throwaway box with real separate users: a program of the
  sharer's couldn't list the team folder or read its list; links planted in
  the project (to another person's file, and to the team folder) were left
  out; the taker's copy was theirs and its script still ran; a third person
  saw nothing.

### Programs that keep running (14 December 2026)

- **`workbench_background`**: a web server, a watcher or a long build is
  started in the background, its output checked, and stopped. A program
  that ends at once is told like a run. At most 3 at once per person, and
  each stops by itself after 4 hours, so nothing runs for ever (a restart
  of the workbench stops them all). No internet for these.
- **The clean-up still holds.** After every command, everything the person
  left running is stopped, except the background programs started on
  purpose. The service keeps that list (`jobs.json`, out of everyone's
  reach) and tells the clean-up which sessions to spare; a program that
  slips into a session of its own is stopped, even one started by a
  background program.
- Stopping is done by the service, after checking the program is still the
  person's (its user and session), so a number reused by another program
  is never stopped by mistake. When someone leaves, their programs stop.
- Tried in a throwaway box with real separate users: a server kept running
  through other commands and could be reached from the person's own
  commands; three programs a command left behind (including with `setsid`
  and `nohup`) were stopped; another person couldn't stop it, with `kill`
  or through FreeHand; time running out and stopping left nothing behind.
- **Each person has their own ports** (added the same day, at Tracy's
  word): 10 each, from 30000, told to their programs as `$PORT` and
  `$FREEHAND_PORTS`. The workbench's firewall (iptables, which needs the
  container's NET_ADMIN power; people's programs never have it) lets a
  person's programs connect, on the box itself, only to their own ports:
  not to anyone else's server, and not to the service's own port. Replies,
  and Docker's name lookup (for the internet gate), still get through. A
  program listening on someone else's port (so it could catch their
  traffic) is stopped within seconds, by a check run as its owner, and the
  person is told which port to use.
- Tried in a throwaway box on its own private network: each person reached
  their own server and not another's, also through the box's own address
  and on IPv6; someone added later got their ports; a program on someone
  else's port was stopped at once (and one that took it later, within the
  check), with the reason told; the gate's name still looked up. Without
  NET_ADMIN (an older install), the workbench works as before and says the
  ports aren't private.

### Seeing a running web app (14 December 2026)

- **`workbench_show` with `app: true`** gives a link to a web app running
  with its own server (started with `workbench_background`, listening on
  `$PORT`): `/workbench-app/<link>/`. The same pass as pages made of files
  (signed, one person's project, 12 hours) and the same browser sandbox.
  If more than one app is running, the AI says which port.
- **Each visit is passed on by the workbench** (`visit`), only to one of the
  person's own ports, and only while a program of theirs is the one
  listening there (from `/proc/net/tcp`). FreeHand's own keys never go on:
  only a short list of ordinary headers does. Up to 6 MB is sent and 25 MB
  comes back.
- **The app thinks it's at the top of its own site.** Links in its pages
  (and stylesheets) that start with `/` are pointed back through the link,
  and so are its redirects. Links made by its JavaScript aren't, so the AI
  is asked to keep links relative. A cookie the app sets is kept to its
  link, under a name of its own, so one person's app never sees another's,
  nor a cookie from another program on the same computer. A sandboxed page has no
  origin of its own, so the app's answers carry
  `Access-Control-Allow-Origin: null`: its own requests work, and the link
  is the secret.
- **Not yet:** live reloading (websockets) and apps that need a sign-in
  cookie across links.
- Tried in a throwaway box: the person's app answered a visit with its path
  and query intact; another person couldn't visit it; after it was
  stopped, the link said nothing was running.

### Deleting, into a bin (14 December 2026)

Decision 3 promises "Shall I tidy up old projects?", so a project can be
deleted, and the same goes for files in the work folder (core/documents.py).

- **Deleting moves, after asking.** A workbench project goes into the
  person's `.bin` with its undo history and plan, and its background
  programs stop first. A work folder file goes into a "Deleted by
  FreeHand" folder there, keeping where it was, so the person can see it
  in File Explorer too. Neither is listed or searched for work.
- **Bringing back never overwrites**: if the name is taken it comes back
  as "bakery 2" or "Report (2).pdf". It doesn't ask, because nothing is
  lost.
- **Emptying the bin is the only thing that removes for good**, so it
  asks again, saying what goes and that it can't be undone. Nothing is
  emptied by itself: the bin still uses the workbench's space, and a full
  workbench can still delete and empty.
- Windows: git keeps its files read-only, so emptying makes them
  writable first.
- **When someone leaves** (core/leaving.py), the owner ticks "Keep their
  workbench projects for you" or not. Kept, each project moves into the
  owner's workbench as "bakery from Sam", owned by the owner's user, with
  its undo history and plan, and their bin goes into the owner's bin.
  Their workbench folder is removed either way, so nothing is left under
  their name.

## Decisions

Tracy answered the five questions on 12 December 2026.

1. **People who don't code come first**, then people who code. So the
   first words and tools are about making small things ("make me a little
   page"), and showing the result moved up to stage 3. GitHub is last.
2. **Off by default.** A switch in Settings turns it on: "Let FreeHand
   write and run programs, in a safe box". Until then the workbench sits
   idle and FreeHand doesn't use it (a few MB of memory, no disk).
3. **A 5 GB disk limit**, which the person can raise in Settings if they
   need more. Docker can't cap a volume's size on every install, so the
   command service keeps count: it warns at 80% ("The workbench is 4 GB
   full. Shall I tidy up old projects, or would you like more space?"),
   and stops new writes at the limit until the person tidies up or raises
   it.
4. **The internet is switched on when needed**, after asking, and off again
   afterwards. See the internet gate under "How it works".
5. **Hosted FreeHands: one workbench, with a private folder per person**
   (confirmed by Tracy). Each person gets their own Linux user in
   the box, so their programs can't read or change anyone else's folder. A
   **team folder** is for sharing: "share this with Sam" copies the project
   there, after asking. Why not a separate box per person:
   - FreeHand would have to start boxes itself, which needs the Docker
     socket, the very power this design keeps away from it.
   - Every box costs memory, even when idle.
   - The people on one hosted FreeHand are already one family or team. A
     client who needs stronger separation from someone gets their own
     hosted FreeHand, as today.
