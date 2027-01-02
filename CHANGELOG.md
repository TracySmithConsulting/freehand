# Changelog

All notable changes to FreeHand will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- **Long messages stay whole.** When you pasted something long, FreeHand
  forgot the end of it by your next message, and could guess what it said.
  Now it keeps much more, and knows when something was cut.
  (`core/conversation.py`)
- **Emails on your own domain open in full.** FreeHand saw only the first 300
  characters, and went round in circles trying to read the rest.
  (`core/tools/own_email.py`)

## [0.1.56] — 2027-01-02

### Added

- **A copy in your Sent folder.** Emails FreeHand sends from your own domain
  are now kept in Sent, as your email program does. If that doesn't work,
  FreeHand says so. (`core/tools/own_email.py`)

### Fixed

- **Your answers reach FreeHand.** When FreeHand asked questions after doing
  a few steps, "Send my answers" lost the answers without a word.
  (`freehand/static/index.html`)
- **FreeHand knows what you approved.** After you said yes, it could still
  say a request was waiting for you, even when the work was done. Now its next
  reply knows whether you said yes or no, and whether the step is finished,
  still busy or didn't work. The page shows your answer above the old reply.
  (`core/security.py`, `core/conversation.py`)
- **The Reject button rejects.** The page said "Rejected.", but the request
  stayed in the list, still waiting. Nothing was done without a yes.
  (`freehand/static/index.html`)

## [0.1.55] — 2027-01-01

### Added

- **Clear out many emails with one question.** Ask FreeHand to move, say, your
  Promotions emails to Trash. It says how many there are, who they're from and
  what stays, and moves them once you say yes. For Gmail and Outlook. Nothing
  is deleted for good.
  (`core/mail_cleanup.py`, `docs/integrations/google-microsoft.md`)
- **See how fresh the Ollama suggestions are.** The AI model page says where
  they come from, and when FreeHand's own list was last checked.
  (`core/ollama_manager.py`, `docs/integrations/ollama.md`)
- **For maintainers: a monthly reminder.** Once a month, an issue lists newer
  versions of OpenConnector and Hindsight, and says when to try the Ollama
  models again. It updates nothing by itself.
  (`scripts/check_new_versions.py`, `.github/workflows/stay-current.yml`)

### Changed

- **OpenConnector is updated to 1.13.0,** which can move Outlook emails. Your
  sign-ins are kept. (`compose.yml`, `install/compose.yml`)
- **FreeHand's memory is updated: Hindsight 1.4.1.** It keeps track of who said
  what, so something FreeHand said isn't remembered as if you said it. It finds
  better matches, and FreeHand's search settings are changed to keep that quick.
  What FreeHand remembers is kept. This update downloads about 2 GB once and
  takes about 7 GB of space. A new install downloads about 3 GB and needs about
  15 GB of free space. (`compose.yml`, `install/compose.yml`)

### Fixed

- **FreeHand no longer goes round in circles in Gmail and other connected
  apps.** It now keeps a short note of what it did there, so "go ahead" carries
  on instead of starting over. If it still runs out of steps on the same work
  twice, it says so. (`core/work_notes.py`)
- **Ollama suggestions are only models that can use tools.** FreeHand now checks
  this for Ollama's own suggestions too, before you download one.
  (`core/ollama_manager.py`)

## [0.1.54] — 2026-12-31

### Security

- **The WhatsApp connection can't be frozen or crashed in four known ways.**
  They were in `ws`, a part it uses to reach WhatsApp, now updated from 8.23.1
  to 8.23.4. (`freehand/bridge/package-lock.json`)

### Fixed

- **An update no longer makes a second backup when there's a new one.** On
  Windows, a new file's time can be a moment ahead of the clock, and FreeHand
  then sometimes didn't see the backup it had just made. (`core/backups.py`)

## [0.1.53] — 2026-12-30

### Fixed

- **Installing on Linux is quieter.** When it installs Docker, it says so in one
  line, and Docker's hundreds of lines go to the install log instead of past your
  screen reader. If it fails, you see the end of the log and what to do. It also
  says when your password may be asked for.
- **FreeHand no longer loses a computer that has just reconnected.** After a
  laptop woke up or changed network, FreeHand could say that no computer was
  connected while its Helper said it was. Found and fixed by Cole Rodney
  Migisha. (`core/helper_hub.py`)

### Changed

- **A computer is offered only what its Helper can do.** This is for the Linux
  Helper, which isn't ready to use yet: it can look, but not click or type.
  Nothing changes on Windows. Also by Cole Rodney Migisha.
  (`docs/design/linux-helper.md`)

## [0.1.52] — 2026-12-29

### Added

- **FreeHand can watch the comments on your pages** (Facebook, LinkedIn, YouTube
  and others), so none goes unanswered. Under Scheduled jobs, choose "Tell me about
  new comments on my pages". It checks every hour for free, tells you who wrote
  what, suggests a reply if you like, and reminds you once about a comment that's
  still waiting after two days. Answer from the chat: you see the comment and the
  reply, and nothing is posted before you say yes. It works through Buffer, which
  has a free plan, with your own key (under Connections).
  (`core/comments.py`, `docs/integrations/buffer.md`)
- **Each person's memories are in a store of their own**, and what's shared with
  everyone is in one more. Until now everyone's were in one place, kept apart by
  labels. FreeHand moves what's there by itself after the update, checks that
  every memory arrived, and only then deletes the old copy. On your own, nothing
  changes. (`core/memory_stores.py`, `docs/design/memory-per-person.md`)
- **Workbench projects are in the backups on the Backups page**, for everyone
  who uses this FreeHand, with their undo history. Putting a backup back never
  loses a project: one that has changed since goes into the workbench's bin,
  and newer ones stay. Projects over 500 MB together are only in a backup file
  you save, not in the ones kept on the computer. (`core/workbench_backup.py`)

### Fixed

- **A backup's memories can be put back when there are thousands.** The memory
  service had too little room to do it (`shm_size` in both compose files).
- **FreeHand uses its memories again when there are many.** Looking them up could
  take over ten seconds with a thousand memories. FreeHand waits six, so it
  answered without them and didn't say. Now it takes about a third of the time. If
  that's still too long, FreeHand does a smaller search, and if even that is too
  slow, "How FreeHand is doing" says so. "Forget that..." in chat waits longer too.
- **A new FreeHand's to-do list starts empty.** Its scribble pad had an example
  in it, which FreeHand then put on the list as "Task to remember". If yours is
  there, you can delete it under Scheduled jobs.
- **After a reply, the page says "FreeHand has answered."** It said "Agent responded."
- **Screen readers no longer read the little triangle on the Menu button**, on a
  phone or a zoomed-in page. They still say whether the menu is open.

## [0.1.51] — 2026-12-28

The short version is in the
[release notes](https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.51).

### Added

- **A backup from before every update, however you update.** The first time a
  new version starts, FreeHand copies its database, settings and keys before
  it changes anything, and puts the backup on the Backups page. Until now only
  Update now and the Linux install line made one. (`core/backups.py`)
- **FreeHand checks a phone number before it answers it.** Phone companies
  give old numbers to new people, and a number can be typed wrongly. So the
  first time a WhatsApp number writes, or after 60 quiet days, FreeHand asks
  for a code it sends to that person's Telegram or email. Or the owner says
  yes on FreeHand's page. Numbers already in use carry on without being
  asked.

## [0.1.50] — 2026-12-28

The short version is in the
[release notes](https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.50).

### Added

- **FreeHand says when your Windows app is too old.** The app by the clock
  can't replace itself. If yours is older than 0.6.2, FreeHand's page now
  says so at the top, with the steps and the download. It goes away by
  itself once the new app is running.
- **FreeHand says when its memory or WhatsApp stops.** It used to carry on
  without a word. Now, after five minutes, the page says so at the top, with
  what to do, and your devices get a notification if you've switched those
  on. "How FreeHand is doing", under the Command Box, always shows both.
  WhatsApp counts only if you've connected it, and not while it's switched off.
- **A log of what went wrong.** FreeHand now keeps its warnings and errors in
  a file on your computer. If someone is helping you, "Save the problem log"
  on the Settings page gives you a file to send them. FreeHand takes out keys
  and passwords it recognises. The file never grows past 8 MB, and what the
  other parts of FreeHand print no longer grows without end either.
- **The owner can set their own AI limit.** On the People page, press Change
  beside your name. Nothing changes unless you set one. FreeHand tells you
  when most of it is used, and stops using AI at the limit until the next
  month, or until you change it.

### Changed

- **Chat apps says who you're letting in.** The Telegram and WhatsApp boxes
  now say that everyone listed there is treated as you, the owner, and send
  you to the People page to let someone else in. A stranger's first message
  to a new Telegram bot is answered the same way.
- **One figure for disk space.** The README and the Linux installer now both
  say FreeHand takes about 7 GB, and to have about 12 GB free.
- **The Microsoft Store version of the Windows app needs one permission
  less.** Microsoft turned that permission down, so the Store version now
  keeps FreeHand's Linux in your own user folder and starts with Windows the
  way Store apps do. The app you download from GitHub works as before.
  (Windows app 0.6.3)

### Fixed

- **Saving your first scheduled job can't fail by bad luck.** If FreeHand
  happened to look for due jobs at that very moment, the job wasn't saved.
- **A failed database change is no longer quiet.** If an update can't bring
  FreeHand's database up to date, it now says so in the log, and tries again.
- **"Start FreeHand when Windows starts" says what's true.** Setting up again
  when FreeHand was already installed showed the box ticked, even if it
  wasn't on. (Windows app 0.6.3)

## [0.1.49] — 2026-12-27

The short version is in the
[release notes](https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.49).
The Windows parts need version 0.6.2 of the FreeHand app for Windows, which
comes out with this one.

### Added

- **Update now, on FreeHand's own page.** On Windows, when a new version is
  out, the notice has an Update now button, so you don't have to find the icon
  by the clock. FreeHand backs itself up first, the page says how far it has
  got, and it offers to reload when it's done. It needs the newest FreeHand
  app for Windows. (`core/app_update.py`)

### Fixed

- **A newer Windows app stays.** After opening a newly downloaded FreeHand
  app, Windows starts that one from then on, not the old one.
- **FreeHand really starts with Windows.** After a restart, the Windows app
  showed its icon by the clock but didn't start FreeHand until its window was
  opened or Turn FreeHand on was chosen.
- **The Windows app keeps the keyboard while it installs.** On a computer's
  first install, WSL (the part of Windows FreeHand's Linux runs in) opened a
  hidden window that took the keyboard, so a screen reader could stop reading
  the progress and miss "FreeHand is ready". FreeHand's Linux now tells WSL
  it has no windows to show, and WSL's own welcome tour doesn't open. A
  FreeHand that's already installed gets this the next time it's turned off
  and on.

### Changed

- **Newer builds of what FreeHand runs on:** Python and Node, with their
  latest fixes. The workbench gets them too, and from now on is kept up to
  date like the rest.

## [0.1.48] — 2026-12-26

The short version is in the
[release notes](https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.48).

### Added

- **A Backups page.** Make a backup file to keep somewhere else, locked with
  a password, or for moving to a new computer. FreeHand also backs itself up
  every day and keeps a week of them, and you can put any of them back from
  the same page. They have your settings, chats, documents, keys and memories
  ([guide](docs/backups.md)).
- **Backups for your own FreeHand on Linux.** Running the install line again
  now backs FreeHand up before it updates. If the backup doesn't work,
  nothing is updated, and if something is wrong afterwards, one line puts it
  back. You can also make a backup whenever you like
  ([guide](docs/backups.md)).
- **Nightly backups for hosted FreeHands.** One command sets them up on a
  server. They're encrypted, copied to a second place, checked, and kept for
  about a month. Other commands list them, try one out, put a client's
  FreeHand back, and delete a client who has left from every backup
  ([guide](docs/deployment/tenant-backups.md)).
- **The Linux Helper can connect and look, but isn't ready to use yet.** Cole
  Rodney Migisha added connecting to FreeHand and answering it. It asks before
  FreeHand looks, and asks again about a window that may hold passwords. It
  can't click or type, has no installer, and nobody using a screen reader has
  tested it.

### Fixed

- **A child's scheduled jobs wait for quiet hours to end.** A job due at night
  could be marked done without running, and still send the child a message.
  Jobs also no longer use up a child's daily messages, and ones that need AI
  wait for the next day when the day's allowance is used up.
- **Two jobs due at the same moment no longer get in each other's way.** The
  second one's message could be lost.
- **A computer you remove is told so.** Its Helper kept saying it couldn't
  reach FreeHand. Now it says it was removed and asks to be paired again.

## [0.1.47] — 2026-12-23

The short version is in the
[release notes](https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.47).

### Security

- **On a home or office network, only FreeHand's own computer is signed in by
  itself.** If you had let other devices on your network reach FreeHand, a
  program on one of them could pretend to be that computer and get full
  access. FreeHand now looks at where the connection really comes from. If
  you never switched that on, you weren't affected. With Docker and that
  setting on, a new browser on FreeHand's computer needs a sign-in link:
  `docker compose exec freehand python cli.py sign-in`
  ([how](docs/other-devices.md)).

## [0.1.46] — 2026-12-22

The short version is in the
[release notes](https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.46).

### Added

- **More of the Linux Helper, not usable yet.** Cole Rodney Migisha added
  pairing with a FreeHand, asking before FreeHand looks at the screen, a
  Stop command and window, and the computer's details. It can't connect to
  FreeHand yet, and nobody using a screen reader has tested it.

### Fixed

- **FreeHand never goes quiet on you.** Some AI models can spend a whole
  answer thinking and write nothing. FreeHand asked the same model again and
  again, for minutes, and could then show no reply at all. Now a backup model
  answers straight away, and if nothing works, FreeHand says so, puts your
  message back in the box and logs why.
- **"Did you do it?" gets an honest answer.** FreeHand forgot any request that
  had failed. Now it remembers, and says what went wrong.

## [0.1.45] — 2026-12-22

The short version is in the
[release notes](https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.45).

### Fixed

- **FreeHand no longer stalls while another part of it is stopped or
  starting.** Opening the page could hold everyone up for 4 to 12 seconds
  while it looked for OpenConnector or the WhatsApp part.
- **One person's request no longer makes everyone else wait.** Using a
  connected app such as Gmail, asking for a yes in Telegram, Slack or
  WhatsApp, a tool used over MCP, and every message to the AI could each stop
  FreeHand for everyone until the other service answered.
- **Notifications that are on no longer show as off** just after the browser
  was started.

- **Mac test checks no longer block a merge when GitHub has no free Mac.**
  Since late November, a Mac test job was sometimes "cancelled" after 15
  minutes. GitHub's own note says no Mac machine was free, so the tests
  never started. A small workflow (`mac-retry.yml`) now spots that note and
  reruns just those jobs, so nobody has to press rerun by hand.

- **Cheaper jobs.** A full request now chooses its own tools; only a
  short follow-up ("Go ahead", "and post it there") borrows them from the
  last few messages. The word "apps" no longer brings in the coding
  workbench. And searching a connected app's actions says what a close
  match needs straight away, saving a step. For the blog post job, the
  tools sent with every step fell from about 11,400 tokens to 6,100.
- **After you approve something, FreeHand says how it went.** It used to
  say only "Approval approved.", so a failure went unnoticed. Now it
  says, for example, "Done in WordPress. It's at" and the post's address,
  or "It didn't work" and why. This also appears under FreeHand's reply.
- **Approvals are easier to read.** The heading is in plain words (not
  "oauth_access"), each detail is on its own line, the title comes first,
  a post's text is shown as words rather than web code, and it says
  plainly whether a post goes live or is saved as a draft. App names are
  spelled properly (WordPress, not Wordpress).
- **App steps are in plain words,** such as "Looking at what WordPress
  can do" instead of "Using app actions".
- **Other AI apps using FreeHand's tools are asked about the same steps.**
  Through FreeHand's MCP server, the workbench's internet, package
  installs, GitHub saves and issues (stages 4 to 6) ran without the
  approval FreeHand's own chat asks for; so would a connected app's
  writes. Now they ask the same way.
- **FreeHand never asks for passwords.** It had asked for a WordPress
  application password in the chat, to use through the workbench. Now it
  points to Connections instead, and the workbench refuses internet
  commands that would carry a password, key or token to a site.
- **Edits match curly and straight quotes.** An edit looking for "I've"
  now finds "I’ve" (and dashes and non-breaking spaces likewise), so
  documents typed in Word aren't skipped.
- **Longer document jobs.** A job that edits documents can now take 20
  steps (it was 15), so tidying, adding links and publishing in one go
  isn't cut off.

- **Apps that connect with a key could not be connected.** WordPress
  (with an application password), and other apps that use a key instead
  of a sign-in page, sent people to OpenConnector's own page, which first
  asks for OpenConnector's admin token, something people never have.
  Now FreeHand shows its own form in the sign-in window, with the app's
  own fields (for WordPress: the application password, the site's
  address and the username), and saves them through OpenConnector, which
  checks them with the app. The form works once, for 15 minutes.

- **A new hosted FreeHand let nobody in.** Its owner stopped at the
  sign-in screen: no chat app was linked yet for a code, and nobody was
  signed in to make them a link. Setting up a client now makes the
  owner's first sign-in link (it works once, within 7 days) and puts it
  in the welcome message. If an owner is ever locked out,
  `provision_tenant.py --sign-in-link <customer>` makes a new one.

- **"Notify me on this device" no longer stays "busy".** The button said
  it was busy for as long as the browser's own question ("Allow
  notifications?") went unanswered, and that question is easy to miss:
  it sits by the address, and in some browsers it's only a small bell.
  Now, after a few seconds, FreeHand says the browser is asking and where
  to find its question (on a computer, the F6 key moves to it), and the
  button can be pressed again. If the browser or FreeHand takes too long
  over any other step, FreeHand gives up and says which one didn't
  answer, instead of waiting for ever.

### Security

The first two items below reach Windows in the FreeHand app 0.6.0
(tag `helper-v0.6.0`).

- **The FreeHand app installs and updates the release's checked images.**
  Before, the Windows app used the compose.yml built into it, which asks
  for the newest images by name. Now it downloads the newest release's
  compose.yml, checks it against the release's SHA256SUMS, makes sure
  every image is named by fingerprint (the release checked those images'
  signatures), and makes sure it works with this FreeHand's settings. If
  any of that fails, it uses the built-in one as before, and says why in
  its install log.
- **The Helper no longer pairs over plain http without asking.** Plain
  http is still fine for a FreeHand on the same computer. For another
  computer on the home network, the Helper now warns that others on the
  same network could read the connection, pictures of the screen
  included, and asks (No is the default). Names like `pc.local` or
  `x.localhost` no longer count as "this computer", because another
  machine can answer them. A Helper already paired keeps working.
- **New self-test:** `FreeHandHelper.exe --selftest-safety out.json`,
  also run on every Helper build.
- **Programs in the workbench could reach FreeHand's own web address**,
  because FreeHand shares the workbench's private network to send it
  requests. They'd still have needed FreeHand's key, and the workbench is
  off unless switched on. FreeHand now turns away anything coming from
  the workbench.
- **Removing an imported agent could delete everything.** A request with
  ".." instead of the agent's name deleted the whole vault. It needed the
  owner's key. Only the names FreeHand imports from are accepted now.
  Found by GitHub's code scanning, now on for this repository.
- **A very long message made for it could stall FreeHand** for seconds or
  minutes (`/approve`, `/task`, starting a walkthrough, an email address, a
  workbench command or GitHub address). Only people allowed to chat with FreeHand could send
  one. These are quick now, whatever the length.
- **An app seen through a workbench link only gets its own cookies**, not
  ones from other programs on the same computer.
- **FreeHand's key is never handed to a device that came through
  something in front of it.** The console on FreeHand's own computer signs
  itself in. A request passed on by Tailscale Serve or a reverse proxy
  can arrive looking like that computer; those are now refused, and the
  device signs in with a link or a code instead.
- **Guessing sign-in codes is capped.** After 20 wrong codes for one
  person in a day, FreeHand sends that person no more codes until the next
  day. A link from the owner still works.
- **The sign-in screen tells strangers nothing.** It can be reached by
  people who shouldn't be there (on a shared Wi-Fi, and soon on a hosted
  FreeHand without the password in front). It used to list everyone's
  names to choose from, children's too. Now you type your name, and
  FreeHand answers the same way whatever is typed, whether or not there's
  such a person. A device that was signed in before fills the name in.
- **Sign-in codes are harder to guess and can't be used to pester.** A
  code now has eight digits (sent as two fours, such as 1234 5678), and
  one person is sent at most ten a day.
- **FreeHand's list of its own addresses is switched off.** `/docs`,
  `/redoc` and `/openapi.json` answered anyone. People working on FreeHand
  can switch them on with `FREEHAND_API_DOCS=1`.

### Added

- **Sign-in codes by email.** Someone with no Telegram or WhatsApp can
  now be sent their sign-in code by email, and so can an owner whose
  browser has forgotten them. On the People page, give a person an email
  address, or your own under **Change** beside your name (where you can
  now set your name too). At the sign-in screen, type your name as
  before, or your email address to get the code by email even when a chat
  app is linked: the way back in if the phone with the chat app is lost.
  A chat app is still tried first when a name is typed, and email steps in
  if it can't be reached. FreeHand needs a mailbox to send from, set by
  whoever runs it (`FREEHAND_MAIL_HOST` and the settings beside it,
  [docs/other-devices.md](docs/other-devices.md)); without one, nothing
  changes. The sign-in screen still answers the same way whatever is
  typed.
- **Notifications work on a hosted FreeHand.** Switch them on at the bottom
  of FreeHand's page, as anywhere else. While a hosted FreeHand is stopped
  or starting, its address now says so in plain words, instead of showing an
  empty page.
- **Connecting apps on a hosted FreeHand needs no password.** The `connect.`
  address only lets a finished connection come back, and the rest of it is
  closed. An app that isn't set up yet says who to ask, instead of opening a
  page nobody could sign in to.
- **No more password box in front of a hosted FreeHand.** People sign in to
  FreeHand itself, which works better on phones and lets notifications work.
  Someone who keeps guessing is made to wait. Whoever hosts it moves an
  earlier client over with `provision_tenant.py --open-front-door`, which
  leaves the password on until that FreeHand is ready.
- **A hosted FreeHand can send sign-in codes by email.** Whoever hosts it
  gives the server one mailbox with `provision_tenant.py --setup-mail`,
  which tries it before saving it. Setting up a client takes their name and
  email address (`--owner-name`, `--owner-email`), and the welcome message
  then says how to get back in with a code by email.
- **FreeHand on your phone and other devices.** A new page, Phones and
  other devices (under Show all settings and tools), gets FreeHand onto a
  phone, a tablet or another computer in two steps: save the address other
  devices use, then make a sign-in link. The link is shown as a QR code to
  scan and as text to copy, and can be sent to your own Telegram or
  WhatsApp. It works once, within 15 minutes. FreeHand suggests the
  address when it can see one (Tailscale, or your home network). The page
  lists every device that's signed in, and signs out one at a time. The
  guide is [docs/other-devices.md](docs/other-devices.md).
- **Keep FreeHand on the home screen, like an app.** FreeHand's page can
  be installed on iPhone, iPad, Android and computers, with its own icon
  and window. Phones and tablets are offered it once after signing in.
  When the device can't get through to FreeHand's computer, FreeHand's own
  page says so in plain words and opens FreeHand as soon as it answers.
- **Notifications on your phone and other devices.** A device can be told,
  even with FreeHand closed, when FreeHand needs your yes, a reminder is
  due, or a scheduled job has its result. Each person switches it on for
  the device they're using: **Notify me on this device**, at the bottom of
  FreeHand's page, with a test notification to try it. A notification is
  brief on purpose, because it shows on a locked screen: "FreeHand needs
  your yes", or the name of the reminder or job, and nothing more until
  you open FreeHand. It needs an https address (Tailscale); on an iPhone
  or iPad, FreeHand must be opened from its home-screen icon. Each
  notification is locked for the one device and passed through that
  device's own notification service (Google's, Apple's, Mozilla's or
  Microsoft's), which can't read it. Each
  person chooses which kinds they want. A parent's device is told when
  their child is waiting for a yes, and, as "Please open FreeHand about
  Lerato", when FreeHand is worried about the child. A child's own device
  can have notifications only if a parent ticks a box on the People page,
  and never in the child's quiet hours. The Phones and other devices page says which devices
  have notifications on, and, under "What happened with notifications
  lately", when a device's were switched on, switched off or ended, and
  why. See [docs/other-devices.md](docs/other-devices.md) and
  the [privacy policy](PRIVACY.md).
- **Devices on your network, if you choose.** `FREEHAND_LISTEN=0.0.0.0` in
  `.env` (Docker installs) or `freehand start --host 0.0.0.0` lets other
  devices on your network reach FreeHand, and FreeHand says which
  addresses to use. Without it, only its own computer can, as before.
  Tailscale needs no such change.
- **Programs that keep running, in the workbench.** FreeHand can start a web
  server, a watcher or a long build in the background, check what it
  printed, and stop it. At most 3 at once; each stops by itself after 4
  hours. Everything else a command leaves running is still stopped.
  Each person has their own ports, kept by the workbench's firewall, so
  nobody else's programs can visit their running server.
- **See a running web app in your browser.** When FreeHand makes an app
  with its own server, it can give you a link to try it, like the links to
  pages it makes. The link is yours for 12 hours, and the app is fenced
  off from FreeHand.
- **Delete what you no longer want, with a bin.** Say "delete that
  project" or "delete the old draft", and FreeHand asks first, then moves
  it into a bin: workbench projects keep their undo history, and work
  folder files go into a "Deleted by FreeHand" folder you can open
  yourself. Ask for anything back until the bin is emptied. Emptying it
  is for good, so FreeHand asks again.
- **When someone leaves, their workbench projects are yours to keep or
  delete.** Removing someone on the People page now has "Keep their
  workbench projects for you". Kept, they appear in your workbench as
  "bakery from Sam", with their undo history. Either way, nothing of
  theirs is left in the workbench.

- **Share workbench projects with the people on your FreeHand.** Say
  "share my menu project with Sam" (or with everyone): FreeHand asks first,
  puts a copy in the workbench's team folder, and Sam gets a notice. Sam
  says "take a copy" and it becomes Sam's own project. You can see what's
  shared and stop sharing. The copy is packed as you and unpacked as Sam,
  and nobody's programs can open the team folder.

- **"Switch on the workbench" help.** Ask FreeHand to make a program
  while the workbench is off, and it says exactly where to switch it on
  (or, for a team member, to ask the owner), instead of saying it can't.
- **The workbench in every FreeHand.** The installs people download, and
  hosted FreeHands, now come with the workbench too (it was only in
  FreeHand built from the code). It stays off until the owner switches it
  on in Settings, with the same sealed box, undo and asking first.
- **New chat.** Press New chat (or Alt+N), or type or say "new chat" or
  "start over", and FreeHand stops bringing up what you were just
  talking about. Nothing is deleted, and it still remembers what matters
  about you. It works on WhatsApp and other chats too, and uses no AI.
  Starting a new job this way also makes it cheaper, as the earlier chat
  isn't sent with every step.
- **Any connected app works.** Connect an app in OpenConnector (WordPress,
  Slack, Notion, any of thousands) and FreeHand can use it straight away:
  it looks up what the app can do, and does it. Reading just happens;
  creating, changing or deleting asks you first, at every permission
  level, saying what goes where (for example the post's title, and that
  it will be published). The app's password stays in the connection.
  Before, only Gmail, Google Calendar, Google Sheets, Outlook and Zoom
  had tools, so a connected WordPress couldn't be used. If OpenConnector
  has no actions for an app yet, FreeHand says so, with a ready-made
  request to OpenConnector's makers.
- **Node.js in the workbench**, so a web page's own JavaScript is run
  and tested, not a copy of it rewritten in Python. npm packages install
  through the internet gate, after asking, like Python's.
- **Workbench links always open.** If FreeHand's AI copies a link out
  wrongly, FreeHand puts the right one in the reply. Each link says when
  it stops working, in your own time.
- **The workbench works the same good way, whatever the AI model**
  (stage 6 of `docs/design/coding.md`). Before a bigger job it asks what
  it should do, who it's for and how you'll know it works. It breaks the
  job into features, each with its check, and can put them on GitHub as
  issues (after asking). It must read a file before changing it, and a
  feature counts as done only after something ran and worked, which is
  shown on the Workbench page as its proof. If it's about to answer with
  its changes unchecked, it's sent back once to check. Workbench jobs can
  now take up to 25 steps (they stopped after 5). With a smaller model,
  it says once that a stronger one codes better.
- **GitHub in the workbench, for people who code** (stage 5 of
  `docs/design/coding.md`). FreeHand can copy a project in from GitHub,
  and save changes back as one save on a new branch with a pull request.
  Both ask first, at every permission level, and saving says what goes
  where, file by file. Saving uses the person's own GitHub key, pasted on
  the Workbench page: FreeHand keeps it encrypted, lends it to one copy
  or save at a time, and never keeps it in the workbench. The internet
  gate opens for github.com alone meanwhile. Nothing on GitHub is ever
  overwritten, and a project's own git hooks and settings can't redirect
  a save.
- **Replies show their formatting.** Bold, italics, headings, numbered
  steps, bullet lists and paragraphs show as they should, instead of
  plain text with stars, and web addresses are links that open in a new
  tab (such as the workbench's link to a page it made). Headings sit
  under "FreeHand's reply", so a screen reader can jump between them.
  The reply is built piece by piece, never as raw HTML, so nothing in a
  reply can add code of its own.
- **Packages and the internet in the workbench, after asking** (stage 4 of
  `docs/design/coding.md`). FreeHand can install Python packages into a
  project. Each one is first checked against the public list of harmful
  packages (OSV): one with a malware warning is refused, and so is one
  that couldn't be checked. Then FreeHand asks, at every permission level,
  before the workbench uses the internet. The internet comes through a
  small gate (`workbench-gate`) that's shut until then, opens for that one
  run only, and even open reaches only the internet: never this computer,
  the home network or FreeHand. Commands that look risky (wiping
  everything, running a download unseen, a fork bomb) are asked about
  too.
- **Seeing what the workbench made** (stage 3 of `docs/design/coding.md`).
  FreeHand can give a link that opens a page it made in the browser,
  through FreeHand's own address, or that downloads a file or the whole
  project as a zip. The Workbench page has "Open the page" and "Download
  the whole project" too. Each link names one person's project, is signed
  so it can't be changed to reach another, and stops working after 12
  hours. The page opens in the browser's sandbox, so whatever its code
  does, it can't read FreeHand's key or use FreeHand.
- **The workbench in plain words** (stage 2 of `docs/design/coding.md`).
  Each result comes with a sentence for the person ("Ran python app.py:
  it didn't work. The error was: NameError..."), and each step shows
  while FreeHand works ("Running python app.py in bakery"). For bigger
  jobs FreeHand keeps a plan, a short list of what's done and what's next.
  A new **Workbench** page (in the menu while the workbench is on) lists
  each person's own projects, their plan and every change, shows what a
  change did as lines added and removed with their line numbers, in
  words, and can go back to before any change.
- **The cost of a job, and Stop.** While FreeHand works on a message, the
  console shows how much AI it has used so far (calls and tokens), with a
  Stop button. Stop lets the current step finish, then FreeHand replies
  with what it had done, without asking the AI again. This works for every
  message, not only programs.
- **The workbench: FreeHand can write and run programs, in a safe box,
  with undo** (stage 1 of `docs/design/coding.md`). A sealed container
  beside FreeHand, with no keys, passwords or memories, no internet, and
  no way to this computer or FreeHand's other containers. FreeHand can
  start projects, read, write, search and change files (small differences
  in spaces are forgiven) and run commands there, and says what happened
  in plain words. A snapshot is kept before every change, so "undo that"
  puts the files back, and going back can be undone too. Each person has
  their own folder and Linux user, so their programs can't reach anyone
  else's; children can't use it. Off until the owner switches it on in
  Settings, where they can also give it more than its 5 GB. It
  comes with the Windows and Linux installs, and with `compose.yml`.

This reaches Windows in the FreeHand app 0.6.1 (tag `helper-v0.6.1`),
whose release also carries FreeHand.msix for the Store.

- **A Microsoft Store package of the FreeHand app (FreeHand.msix).** The
  Store signs the apps it publishes, so this is a free way to a signed
  app if SignPath doesn't come through. Every build makes it and checks
  that it installs and starts on a throwaway computer. When installed
  this way, the app starts at sign-in through the name the package gives
  it. The name FreeHand is reserved in the Store; submitting it is still to do (see
  `helper/windows/README.md`).

### Changed

- **A phone's menu is one list that scrolls.** On a short screen it used
  to wrap into a second column. Buttons that don't fit side by side now
  line up under each other with a gap, and keyboard shortcut hints are
  hidden where there's only a touch screen.
- **A patchy connection no longer looks like being signed out.** When a
  signed-in phone couldn't get through for a moment, the page showed the
  sign-in screen. Now it says "FreeHand isn't answering right now. You're
  still signed in", keeps trying, and carries on by itself. Lookups that
  fail on the way (a "bad gateway" from Tailscale or a hosted FreeHand's
  front door) are asked up to twice more, so parts of the page don't stay
  empty. Nothing that changes something is ever sent twice. Found on a
  real iPhone through Tailscale.
- **The sign-in screen says what to do,** and takes a pasted sign-in link
  ("I have a sign-in link"), for where a link can't be opened, such as
  FreeHand's icon on an iPhone's home screen, which keeps its own sign-in.
  "Not saved" in red no longer covers the sign-in buttons.
- **Speak and the camera say why they can't be used** on an address that
  doesn't start with https, instead of "try another browser".
- **A person's sign-in link from the People page** uses the address other
  devices reach FreeHand at, once one is saved. It used to start with
  localhost, which opens nothing on their own device; the page now says so
  when no address is saved.
- **Linking WhatsApp says plainly that it isn't an official connection.**
  FreeHand joins WhatsApp as a linked device, which WhatsApp doesn't
  support for programs like FreeHand, so WhatsApp could disconnect it or
  block the number. The WhatsApp settings now say so, and a linking code
  is only given after ticking "I understand, and I want to link WhatsApp
  anyway" (`freehand gateway pair` asks the same). FreeHand keeps who
  ticked it and when. A number that's already linked carries on as before.

## [0.1.44] — 2026-12-07

### Security

- **A release's installs run exactly that release's images.** When a
  release is made, it waits for its Docker images to be built, checks
  GitHub's signature on each, and names them by their exact fingerprint
  in the release's compose.yml. install.sh already checks that file's
  fingerprint, so on Linux every step from install.sh to the images is
  checked. (The FreeHand app for Windows gets the same with its next
  release.)
- **FreeHand no longer runs as root in its container.** It starts as root
  only long enough to hand its own data folder to a normal user, then
  runs as that user, unable to gain any rights back. On Linux that's the
  person who installed it; on Windows, FreeHand's own user. An existing
  install's data folder is handed over by itself at the next start. The
  WhatsApp bridge already ran as a normal user, and now can't gain rights
  either.
- **The image installs exact, checked library versions.** FreeHand's
  Python libraries are locked to the versions that were tested, each
  checked against its fingerprint, and the base images are pinned too,
  so a bad new release of a library can't slip into the next image.
  Dependabot proposes updates.

## [0.1.43] — 2026-12-07

### Security

- **Web pages can't switch addresses to reach this computer.** FreeHand
  checks that every address a page uses is on the internet. A site could
  pass that check and then change what its name points to, sending the
  browser to FreeHand's own or Docker's services instead ("DNS
  rebinding"). The browser now goes out through a small guard inside
  FreeHand that looks each name up once, checks it and connects to
  exactly that address.
## [0.1.42] — 2026-12-07

### Security

- **WhatsApp bridge security updates.** The bridge's libraries are updated
  to fix the problems GitHub's new security alerts found: 1 critical
  (proxy-addr), several high (axios, follow-redirects, sharp, ws,
  body-parser) and some medium (music-metadata, qs, express). No security
  alerts are open now.

## [0.1.41] — 2026-12-07

### Security

- **No PyPI key is stored on GitHub.** Releases now reach PyPI through
  PyPI's trusted publishing: PyPI checks GitHub's signed proof that the
  upload comes from FreeHand's own release workflow, and it gets the same
  files that were just released and fingerprinted.

## [0.1.40] — 2026-12-07

### Security

- **Connected accounts count as private reading.** Once FreeHand has read
  your documents or email in a request, it asks before opening a web page,
  in case something it read is trying to send your words to a website.
  Email, files and calendars read through a connected account (and your
  calendar and folder lists) now count too, not just FreeHand's own email
  and document tools.

## [0.1.39] — 2026-12-07

### Security

- **LibreOffice's settings are FreeHand's own.** LibreOffice (which FreeHand
  uses to see documents and save PDFs) kept its settings in a fixed folder
  in /tmp. On a shared Linux computer, another user could have made that
  folder first and filled it with their own settings. FreeHand now makes a
  fresh, private folder and tidies it away when it stops.

## [0.1.38] — 2026-12-07

### Security

- **A team member can't take over your accounts.** A member can connect
  accounts named after them, like thandi-personal, but if you had already
  connected one with such a name, they could connect it again and make it
  theirs. FreeHand now refuses: an account already connected is only
  reconnected by whoever it belongs to.
- **Add-on tools that delete things ask first,** even at Full access, when
  another app uses FreeHand's tools (MCP), as they already did when
  FreeHand itself used them. Approving one from MCP now runs it with the
  right details too.
- **Small hardening.** A camera picture that's small as a file but huge
  once opened is refused before it's opened, and an oversized camera
  upload is stopped as it arrives. A page range like 1-999999999999 no
  longer keeps a document tool busy. A wrong key or secret with accented
  letters is refused, instead of causing an error.

### Fixed

- **The Test button on Connections** works for Facebook and email on your
  own domain. It never waited for the check, so it couldn't answer.
- **Expired sign-in links are tidied away** instead of being left behind.

## [0.1.37] — 2026-12-06

### Security

- **Jobs that work on their own ask first.** A scheduled job where
  FreeHand works on its own (with its tools, on the job's words) now
  needs your OK before it's saved, even at Full access, and so does a
  change to what it does. A web page or email FreeHand read could
  otherwise have set one up to run every day. Reminders, to-do lists and
  checks still save straight away. You approve in FreeHand's Approvals,
  or from the chat app you asked in.
- **Jobs set up from Telegram, Slack or WhatsApp keep that chat's rules.**
  When they run, anything that changes things asks first in that chat,
  as it would have when you set the job up. They used to run as if
  asked on FreeHand's own page, skipping that question.
- **Web pages can't reach this computer through a redirect.** FreeHand
  already refused pages on this computer and your local network, but a
  frame or picture inside a page could get there by redirecting, and
  what it showed could reach the AI. FreeHand now follows each redirect
  itself and checks every address first. It also checks WebSockets and
  turns off service workers, which went round the check too.
- **The installers check what they download.** Each release now
  publishes fingerprints (SHA-256) of its files. The Windows install
  checks FreeHand.exe against the one published with it. The Linux
  install gets the settings file from its own release and checks it, so
  a broken or swapped file isn't used.
- **Proof of where FreeHand's files come from.** Releases, the Windows
  app and the Docker images now carry GitHub's signed record that they
  were built by FreeHand's own workflows from its code. Anyone can check
  with `gh attestation verify`. The images also list what's inside them.
- **Tighter release machinery.** Every GitHub Action FreeHand's
  workflows use is pinned to an exact version, with Dependabot offering
  updates. Workflows start read-only, and publishing to PyPI gets only
  its own key, not every secret.
- **Web pages after reading your documents or email ask first.** Once
  FreeHand has read a document or an email during a request, it asks
  once before opening a web page, so something it read can't quietly
  send your words to a website. Approving allows web pages in that chat
  for 30 minutes: say carry on and the work goes ahead. Websites you name
  in your own message, and web searches, don't ask.
- **A running job or a team member can't set up jobs,** even if the AI
  tries.

## [0.1.36] — 2026-12-06

### Security

- **Facebook and Instagram connections can't be faked.** The page
  Composio sends you back to after connecting needs no key, and it would
  record any account it was told about. Now it only records a connection
  FreeHand started, using a one-time code that's part of the return
  address and works once, for an hour. Account ids also can't change
  which Composio address FreeHand calls. Found in the second security
  pass.
- **The sign-in pages are safe from links that carry their own code.**
  The pages FreeHand shows when a connection's sign-in finishes or fails
  need no key, and they put text from the address on the page without
  escaping it. A web page or email link could use that to run its own
  script as part of FreeHand and get the owner key. All that text is now
  escaped, and the pages can't be shown inside another site and run only
  FreeHand's own two small scripts. Found in the second security pass.

## [0.1.35] — 2026-12-06

### Added

- **DAISY books, EPUBs and web pages (#140).** FreeHand makes a DAISY 2.02 book
  (text only), an EPUB 3 e-book with accessibility metadata, and a
  one-file web page from a Word document in the work folder. Headings,
  lists, tables, pictures with alt text and footnotes carry over.
  FreeHand says if pictures have no alt text or headings skip a level.

## [0.1.34] — 2026-12-05

### Added

- **A notice when a newer FreeHand is out (#138).** FreeHand doesn't update
  itself, so once a day it asks GitHub which version is the newest. When
  the owner opens the console, it says so and how to get it: on Windows,
  right-click the FreeHand icon by the clock and choose Update FreeHand.
  "Not now" hides it until the next version. `FREEHAND_UPDATE_CHECK=off`
  stops the check.

## [0.1.33] — 2026-12-04

### Added

- **Documents in a work folder.** Give FreeHand a folder, and it can read,
  check, fix, edit, clean up, combine and create Word, PowerPoint, Excel,
  PDF and Markdown files there. It checks accessibility (headings, alt
  text, real lists, language), can look at how a page appears,
  makes accessible PDFs, and adds pictures with alt text. For books:
  comments and tracked changes, footnotes, a contents page, and combining
  chapters while keeping their lists and footnotes. Edits check they're
  changing the paragraph meant, and long jobs carry on where they stopped
  instead of starting again (#123–#128, #130–#133).
- **Screen reader walkthroughs:** notes while you record a walkthrough of
  an app or website, then a draft report (#122).
- **Take a photo,** on the camera coach page: of yourself, or of something
  like a blanket you've made. FreeHand guides you, counts down with beeps,
  takes three shots and keeps the sharpest, then describes it and writes
  alt text. It's saved in your work folder only when you press Keep
  (#135).

### Changed

- **The command box** empties when you send, and says what FreeHand is
  doing while it works, quietly enough for a screen reader (#129).
- **Long answers** that got cut off are asked for again with more room,
  or in smaller pieces, instead of being taken as the end (#130).
- **Outlook email:** searching with plain words finds the right email,
  newest first, and FreeHand can open it (#134).

### Fixed

- **The welcome setup now appears on the first visit** on a new computer.
  The page used to ask for it before it had signed itself in, so the
  setup never showed, and the first message failed with "401". With no
  AI model set up, FreeHand now says where to set one up, and a key that
  isn't accepted says what to do (#136).
- A test no longer locks FreeHand's database while the tests run (#134).

## [0.1.32] — 2026-11-23

### Added

- **A camera coach**, on its own page in the menu. It helps you get into
  the picture for a video, a recording or a video call, without needing
  to see the screen. Start it, and FreeHand tells you how to move: left
  or right, closer or further back, camera up or down, head straight,
  facing the camera, and whether the light is good. Directions are from
  your own point of view, and they're only said when they change. It all
  happens on your computer, with no AI and no cost, and the picture isn't
  sent anywhere or kept.
- **Ask about the picture,** on the camera coach page: "What's behind
  me?", "Is my top creased?", "How's my hair?", "How do I look
  overall?", or your own question. Only when you press a button, one
  picture and your question go to your AI model, counted like a message.
  FreeHand doesn't keep the picture. A model that can't see pictures
  says so, rather than guessing.

### Changed

- **FreeHand's reply now comes straight after the command box,** under
  its own heading, "FreeHand's reply", with what you asked just above it.
  It used to come after the voice controls, with no heading. Alt+R takes
  you back to the reply from anywhere on the page.

## [0.1.31] — 2026-11-23

### Changed

- **FreeHand's licence is now the GNU AGPL-3.0.** Using FreeHand stays
  free for everyone. Anyone who shares FreeHand, or runs a changed version
  for other people over a network, shares its code too. Versions 0.1.30
  and earlier stay under the MIT licence. docs/LICENSING.md explains it
  in plain words.

### Added

- **A link to FreeHand's code** at the bottom of every page, as the AGPL
  asks.

## [0.1.30] — 2026-11-21

### Changed

- **The README is in plain words.** What FreeHand does for you, what it
  can do, how to install it, and safety and privacy. The commands,
  connection setup and API moved to docs/developers.md.
- **Plainer words in FreeHand:** Memory's "Look for new notes", and the
  Settings page no longer shows a command line.

### Fixed

- **Voice control finds every button:** "Look at it" and "Sign out
  everywhere" are now called that when spoken, with whose they are after.
- **Bigger tick boxes and round buttons:** 24 pixels.
- **The docs read well with a screen reader:** no line drawings or emoji.
- **FreeHand's first start on Windows** no longer fails when its output
  goes to a file and holds a character such as an arrow or "ë".

### Removed

- **The Chrome extension.** It never worked, and its local helper would
  have taken commands from any website. The FreeHand Helper for Windows is
  the way to use your real Chrome.
- **Leftover files:** unused npm files and old planning notes.

## [0.1.29] — 2026-11-21

### Security

- **Reading web pages only reaches the internet.** FreeHand's page tools
  used to open any address without asking, including files on the computer
  (such as FreeHand's own key) and services on this computer or the local
  network. Now they open only web pages on the internet, checked before
  opening, after a redirect, and for everything the page loads.
- **Names with quote marks stay names.** The console now escapes quote
  marks too, and the Connections buttons no longer build code out of
  account labels.

### Fixed

- **Choosing a page in the menu moves the focus to it.** The focus used to
  be left behind on the page body, so a screen reader user had to find
  their way to the new page. Back still works.

## [0.1.28] — 2026-11-21

### Added

- **The brush strokes gallery, in FreeHand.** The Brush strokes page lists
  the gallery: choose one, look at it, and add it. Ones you added are
  marked.
- **Voice packs:** how FreeHand sounds for you: its name, a greeting, its
  way of talking, and the reading-aloud voice and speed it prefers (the
  closest voice your computer has). It never changes what FreeHand may
  do, and a voice you chose yourself stays chosen.
- **Looks:** FreeHand's colours and text size, for you. Every colour is
  checked to be easy to read, or the look isn't added.

## [0.1.27] — 2026-11-20

### Added

- **Brush strokes: ways to make FreeHand your own, shared.** A new
  Brush strokes page adds team members and skills that other people made,
  from a GitHub link or a file someone sent you.
  - FreeHand checks each one first, without AI, and shows a short card:
    what it is, who made it, what it can use, its instructions, and any
    worrying words under CAREFUL. Nothing is added until you say yes.
  - A brush stroke is only words and settings, never a program. A team
    member you add always asks you first; a skill starts as a draft.
    **Remove** takes it away again.
  - **Share as a brush stroke** saves one of your team members as a file,
    without your keys, accounts or memories.
  - People add team members for themselves unless the owner switches it
    off on the People page. Only the owner adds skills, and children
    can't add brush strokes.

## [0.1.26] — 2026-11-20

### Added

- **Families: the parents' choices.** For each child, on the People page:
  - **An AI allowance a day** (small, medium or large). Over it, FreeHand
    rests until tomorrow.
  - **What parents see:** their chats, a weekly summary (never their
    words), or only alerts. FreeHand suggests full view under 13 and a
    summary for teenagers, and the child is told which.
  - **Approving from your phone:** what a child asks FreeHand to do also
    goes to each parent's own Telegram or WhatsApp, to answer with
    /approve or /deny.
  - **When FreeHand is worried** about a child, it tells their parents,
    unless the child says a parent is the one hurting them: then only
    Childline (116). It depends on the AI noticing, so it can miss things.
- **A "Your children" page** for parents, with what they chose to see.

## [0.1.25] — 2026-11-20

### Added

- **The FreeHand app for Windows lets FreeHand read Hermes and
  OpenClaw.** When they're on the computer, the Ready to install screen
  has a ticked box for it, and an existing FreeHand can do it from the
  menu by the clock ("Let FreeHand read ..."), which asks first. FreeHand
  reads them and never changes them.
- **The released `compose.yml`** shows FreeHand the same read-only
  folders as the developer one, so `install.sh` installs can use them too.

## [0.1.24] — 2026-11-20

### Added

- **FreeHand can reach Hermes, OpenClaw and your notes again.** In
  Docker it couldn't see them. Now they're shared read-only (set in
  `.env`), and **Check for new memories** on the Agents page, or just
  asking in chat, brings in only what's new or changed. Your notes
  (wikis, Obsidian vaults) come in keeping their folders.
- **FreeHand reads Markdown and text files,** and can list a folder.
- **Better email:** FreeHand reads a whole email, not just its preview,
  replies inside the conversation (it still asks first), and can save a
  reply to your Drafts for you to finish yourself.

### Fixed

- FreeHand counted imported files once per import, so it said "3,556
  Hermes files" when there were 91 files in all.
- FreeHand no longer leaves placeholders such as "[phone number]" in what
  it writes, and says plainly when it can't reach something, and why.

## [0.1.23] — 2026-11-20

### Changed

- **Settings is split into three shorter pages:** Settings (web search,
  how much FreeHand may do on its own, FreeHand's key), **AI model**, and
  **Chat apps** (Telegram, Slack and WhatsApp, which used to be called
  Gateways).
- **The address follows the page.** After a shortcut such as Alt+A,
  reloading shows the same page.

## [0.1.22] — 2026-11-19

### Changed

- **One page at a time.** Each part of FreeHand (Command, Scheduled
  jobs, Connections and the rest) is its own page, instead of everything
  on one very long page. The menu marks where you are, and choosing a
  page takes your screen reader to its heading.
- **A Menu button on phones,** instead of a list that covered most of
  the screen.
- **Easier to read and use:** shorter lines, slightly bigger help text,
  details in the normal font, dates like "20 October 2026", plain words
  ("What would you like FreeHand to do?", "Safety: Asks first", "Main
  account"), bigger ticks and choices, and Delete buttons that no longer
  stand out more than the others.

### Fixed

- A member who switched on "Show all settings and tools" could see the
  owner's sections. They couldn't use them, and now they don't see them.

## [0.1.21] — 2026-11-19

### Added

- **Bring in what ChatGPT or Claude knows about you.** On the Memory
  page, choose the export zip they email you, or paste their memory list.
  Your conversations become notes FreeHand can search, and what they
  remember goes into FreeHand's memory. "Take it out" removes it all
  again. Each person's import is their own, and lines that look like a
  password are left out.

## [0.1.20] — 2026-11-19

### Added

- **People on your FreeHand connect their own accounts.** They have the
  Connections page too, showing their own accounts and the shared ones,
  never yours. Their accounts are named after them, so they can't take
  the name of anyone else's, and only they can test or disconnect them.
  When someone leaves, their accounts are disconnected.

On your own, nothing changes.

## [0.1.19] — 2026-11-19

### Security

- **Connections now need FreeHand's key.** The list of connected
  accounts, Disconnect and Test answered without it, so any web page open
  in your browser could have disconnected an account. Only the provider's
  sign-in return is open now, and the Connect window uses a one-time pass.

### Added

- **Team members for each person, and sharing them.** Everyone has their
  own team members. You can share yours with everyone or with named
  people; others can share theirs only if you allow it under People.
  Only the person who made one can change it.
- **A monthly limit on AI for each person,** set on the People page.
  Over it, FreeHand says when it starts again, without using the AI.
- **Each person's own time zone,** so their "every day at 9" is 9 where
  they are.
- **"Share this":** a memory everyone's FreeHand can use, listed apart on
  the Memory page. And a **shared folder** everyone can read and save
  documents in.
- **Children, with a parent's limits:**
  - anything that reaches outside waits for a parent's yes, even at
    Full access;
  - quiet hours and a daily message limit;
  - answers suited to their age;
  - the child is told honestly what their parents can see.

### Changed

- The "all jobs together" limit counts each person's jobs on their own.

On your own, nothing changes.

## [0.1.18] — 2026-11-19

### Changed

- **When someone leaves:** Remove on the People page now asks what to
  keep, instead of a yes/no box:
  - their notes and files go to a folder "From <name>" in yours, or are
    deleted;
  - their scheduled jobs become yours, paused, or are deleted;
  - what FreeHand remembers about them is deleted, or kept for you;
  - accounts that were theirs are disconnected, or become yours.

  They're signed out at once, and their chats and waiting approvals are
  deleted. Unticking every "Keep" deletes everything about them.
  Nothing is left under their name, and a newcomer with the same name
  never inherits it. If FreeHand's memory is offline, "Finish" does
  their memories later.

## [0.1.17] — 2026-11-19

### Changed

- **Limits on what someone else on your FreeHand can ask it to do:**
  - their browser is a clean one, never your own Chrome with your
    sign-ins;
  - only you can save or bring back a browser's saved state, or record
    what it fetches;
  - their Word, Excel and PowerPoint files stay in their own folder;
  - sending or posting from a shared account (the office mailbox) waits
    for your approval, even at Full access. They can cancel it, but not
    approve it themselves.

  On your own, nothing changes.

## [0.1.16] — 2026-11-19

### Added

- **Personal and shared accounts.** Each connected account (a mailbox, a
  calendar, Instagram...) is one person's, or shared with everyone.
  Every account is the owner's until the owner says otherwise, so
  nothing becomes shared by accident. Once someone else is on FreeHand,
  the Connections screen asks "Who can use it" for each account: the
  owner only, one person only, or everyone (for example the office
  mailbox). FreeHand won't use someone's account for anyone else, and
  says so instead of asking for an approval that couldn't run.

### Fixed

- **An approved step runs as the person who asked**, not whoever
  approved it.

## [0.1.15] — 2026-11-19

### Added

- **Each person signs in as themselves.** On a FreeHand with more than
  one person, someone chooses their name and types the code FreeHand
  sends to their own Telegram or WhatsApp. There's no password to
  remember. The owner can also make a one-time sign-in link. Signed in,
  the console is theirs: their own chat, jobs, approvals, memories and
  notes, and the owner's screens are hidden. On your own computer the
  console still signs you in by itself.
- **The People page** (next to Team): add, change and remove the
  people who use FreeHand, make sign-in links and sign people out.
  Someone who messages your FreeHand bot but isn't on FreeHand is
  listed under "Wrote to FreeHand, but isn't on it", with an Add
  button, so there's no hunting for a Telegram chat ID.

## [0.1.14] — 2026-11-19

### Changed

- **Separate users: each person's things are their own.** For a
  FreeHand with more than one person (listed in settings), a member
  now only reaches what's theirs:
  - their chats, even in a chat several people share;
  - their scheduled jobs, on the screen and in chat;
  - their approvals, to see, answer or clear;
  - their memories and the shared pool, in recall, on the Memory page,
    and when correcting or forgetting one;
  - their own scribble pad and notes folder (`vault/people/<id>/`),
    in search and on the Memory page.

  Someone else's is "not found". For now the owner still sees and
  answers everyone's approvals, because the console is theirs until
  each person can sign in. A one-person FreeHand works exactly as
  before: nothing is moved and no memory is changed.

## [0.1.13] — 2026-11-18

### Changed

- **The one-line Linux install is quieter**: Docker's own messages go
  to `install-log.txt` instead of the screen, and if something fails it
  shows the last lines. It now says it needs about 7 GB of space.

### Fixed

- **Hosting clients on a Linux server**: Caddy, the front door with the
  address and password, couldn't reach any client on a real Linux
  server and gave an error page. Clients now join a shared network and
  Caddy reaches them by name. Caddy has its own setup, run once per
  server with `python3 scripts/provision_tenant.py --setup-proxy`, and
  starting or removing a client adds or removes its site in Caddy.

## [0.1.12] — 2026-11-18

### Changed

- **The one-line Linux install checks first**: on a computer with less
  than 2 GB of memory it stops before changing anything, and says why.
  On Oracle Linux, Rocky, AlmaLinux, Red Hat and CentOS, which don't
  have the Docker engine in their own packages, it says so and points
  to Docker's guide, instead of failing partway.
- **Separate users, before separating**: a person's work stays theirs
  in other threads and scheduled jobs; Telegram and Slack go by who
  wrote, not the chat; the settings file can't make a second owner or
  let in an unknown role; chat approvals are the requester's own.

## [0.1.11] — 2026-11-18

### Added

- **FreeHand for Linux in one line**:
  `curl -fsSL https://github.com/TracySmithConsulting/freehand/releases/latest/download/install.sh | bash`
  installs the free Docker engine from the Linux's own packages if it's
  missing, sets up the same services as the FreeHand app, and opens the
  welcome setup. Running it again updates FreeHand; the data stays.
- **Windows in one line (PowerShell)**: `install.ps1` downloads and opens
  the FreeHand app. Each release now carries `install.sh`, `install.ps1`
  and `compose.yml`.
- **Hosting a client in one command**: `provision_tenant.py --start` uses
  the published images, starts the tenant, and prints a plain-words
  welcome message (also saved as `WELCOME.txt`, without the password).
  `--update` updates one tenant or all of them.

### Changed

- The FreeHand app shows how far the long steps have got, copes better
  with older computers, and is released as `FreeHand.exe`.
- A version tag now publishes to PyPI by itself.

## [0.1.10] — 2026-11-17

The first release with FreeHand's images published, so `latest` exists
for installers (the FreeHand app's install stopped without it).

### Added

- **Scheduled jobs**: reminders, to-do lists, email and page checks, and
  thinking jobs, delivered as notices; stopped, changed and removed from
  the chat; with monthly limits on AI use.
- **Team members**: named helpers with their own tools, who can be asked
  directly or given jobs.
- **Web search** (DuckDuckGo, Brave or SearXNG).
- **Sending email**, including from your own domain's address.
- **Adding calendar events**, in the person's own time zone.
- **The page offers to reload itself** after an update.
- **A first-run welcome**: name, AI key (OpenRouter first, NVIDIA as a
  free backup) and model.
- **The FreeHand app** (Windows): installs FreeHand in its own small
  Linux with the free Docker engine, no Docker Desktop; setup screens
  for screen readers; Open, Update, Turn off/on and Uninstall by the clock.
- **Images on GHCR**: `ghcr.io/tracysmithconsulting/freehand` and
  `freehand-whatsapp-bridge`, and `install/compose.yml` to run them.

### Changed

- Everyday chats cost less: tools are chosen by topic, and email and
  calendar results are trimmed.


### Added — multi-tenant provisioning (`scripts/provision_tenant.py`)

Provisions a per-customer FreeHand instance: own vault, own Fernet key, own
container set, own ports, own Caddy vhost. Nothing is shared between
customers. See `docs/deployment/tenant-provisioning.md`.

- `scripts/provision_tenant.py` — the provisioning CLI.
- `tests/test_provision_tenant.py` — 60 tests covering the behaviour below.
- `docs/deployment/tenant-provisioning.md` — operator guide.
- `caddy/Caddyfile` + `caddy/sites/` — the shared reverse-proxy config.
- `compose.yml` — a `caddy` service behind the `proxy` profile.

### Fixed — defects found while building the above

Each of these was found by running the code, not by reading it.

- **Ports collided between tenants.** The first draft wrote a
  `compose.override.yml` that had to be merged with the repo's
  `compose.yml`. Compose *merges* `ports` lists rather than replacing
  them, so every tenant also bound port 8000 and 3001, and the second
  tenant to start collided with the first. Each tenant now gets a
  complete, self-contained `compose.yml`; an override was also tried and
  rejected because `extends:` resolves relative paths against the
  declaring file, which would point every tenant at the same vault.
- **Caddy could not reach any tenant.** The vhost proxied to
  `127.0.0.1:<port>`, but Caddy runs in a container, so its loopback is
  its own — not the host's, where the tenant's port is published. Every
  request returned 502. The vhosts now use `host.docker.internal`, and the
  Caddy service carries `extra_hosts: ["host.docker.internal:host-gateway"]`.
- **No certificates would ever have been issued.** The shared Caddyfile
  set `auto_https off`, which suppresses automatic certificate issuance
  for *every* site including named vhosts; Caddy's own `adapt` output
  shows `automatic_https: {disable: true}`. `auto_https` is now left on.
- **The basic-auth password could not authenticate.** The plaintext was
  passed to `caddy hash-password` with `text=True`, which makes Python
  translate `\n` to `os.linesep` — so on Windows Caddy received
  `password\r\n` and hashed `password\r`, producing a hash that did not
  match the password the customer was given. The stdin write is now
  bytes. Verified against a live Caddy: correct password 200, wrong
  password 401.
- **The password was exposed in the process table.** `--plaintext <pw>`
  puts it in argv, which is world-readable in `/proc` on a shared VPS.
  The plaintext now goes over stdin.
- **The encryption key was briefly world-readable.** `write_text()`
  followed by `chmod 0600` creates the file with the umask (0644) and
  only narrows it afterwards. The file is now created 0600 at creation
  time via `os.open`. Measured on Linux: 0600 with the fix, 0644 without.
- **`auto_https` / `basicauth` / redirect status.** `basicauth` is
  deprecated in Caddy 2 (now `basic_auth`); the HTTP→HTTPS redirect uses
  308 rather than 301 so POSTs keep their method.
- **`--destroy` left the containers running.** It deleted the directory
  out from under them, and Docker recreated the vault path as empty. The
  containers are now stopped first, and the tenant's OpenConnector volume
  is removed too.
- **Non-ASCII customer names produced illegal Docker names.**
  `str.isalnum()` is Unicode-aware, so "café" passed validation and then
  failed at `docker compose up` with an unrelated message. The character
  class is now ASCII-only.
- **A bare IP was accepted as a hostname.** An IPv4 passes the FQDN
  regex, but Caddy cannot obtain a Let's Encrypt certificate for an IP.
- **The OpenConnector encryption key was the wrong length.**
  `token_urlsafe(32)` produces 43 characters; OpenConnector requires
  exactly 32 bytes, so it is now 32 random bytes, base64-encoded.
- **The image could not be built.** `UID`/`GID` defaulted to `0`, and the
  Dockerfile's `groupadd --system --gid ${GID}` fails because GID 0
  (root) already exists. They now default to `1000`, matching the
  repo's own compose file, and the generated `.env` carries the host
  user's uid/gid so the vault bind mount stays writable.

### Changed — Python 3.13 support

- `datetime.utcfromtimestamp()` and `datetime.utcnow()` are deprecated in
  Python 3.12+ and scheduled for removal. Replaced with timezone-aware
  equivalents in `core/oauth/manager.py`, `core/tools/browser.py` and
  `server.py`. The full suite passes on 3.13.15.
- `requires-python` is unchanged at `>=3.11`; 3.13 was already
  permitted. A `Programming Language :: Python :: 3.13` Trove classifier
  is now declared in `pyproject.toml` as accurate metadata. It is
  *display-only*: it does not affect wheel selection (pip resolves from
  `Requires-Python` plus the wheel's own tags), so it makes no difference
  for this pure-Python distribution — it just tells users what is tested.
  Adding 3.13 to the CI matrix is a follow-up, not included here.

## [0.1.9] — 2026-10-21

### Changed — Round 18: release hygiene (dark theme, tier rename, path scrub) (2026-10-21)

Pre-release pass on packaging-safety details:

- **Dark theme shipped.** The token layer gained a complete override set
  under one `@media (prefers-color-scheme: dark)` block: warm charcoal
  paper, chalk-cream writing, brighter rescued inks for every accent.
  All text/background pairs measured >= 4.5:1 on the dark palette; the
  focus ring measures ~8:1 on dark paper. `color-scheme` flips so native
  form controls follow too. The two hand-drawn SVG strokes get
  lighter-ink twins in dark mode. Light theme is pixel-identical to
  before (verified via computed styles in the browser).
- **"God Mode" renamed to "Full Access".** The permission tier users
  kept calling by an awkward name is now `full_access` (`GOD_MODE` →
  `FULL_ACCESS` in `core/security.py`). Serialized settings, the UI
  select ("Full Access — Full system access"), MCP docs, gateway hint
  text and all tests updated. Backward compatibility: `get_current_tier`
  and `set_tier` accept the legacy `"god_mode"` value (`LEGACY_TIER_ALIASES`),
  and the tier form normalizes it client-side, so existing vaults keep
  working without a migration.
- **No machine-specific paths in the repo.** 27 test files hardcoded
  `C:\Users\<user>\\Documents\\Default Project` for imports and vault
  paths; all now resolve the project root from `__file__`, so the suite
  runs from any checkout location. Two of those hardcoded paths pointed
  into the *real* vault during tests — part of the test-isolation debt
  tracked earlier. The `docs/integrations` example path was genericized
  to `/path/to/freehand`.
- **Fixture isolation fixed at the root (was open earlier today).** Test
  runs used to write approval rows and OAuth `pending_states` into the
  *real* `vault/agent.db` and `vault/settings.json`, because several
  modules bound the vault paths at import time (`from core.database
  import DB_PATH`) while test fixtures only patched one of the copies.
  Every DB/settings read now goes through the canonical dynamic module
  references (`core.database.DB_PATH`, `core.agent_config.SETTINGS_PATH`
  — including gateway and the OAuth router's own re-derived copies), a
  new `tests/conftest.py` autouse fixture points every persistent-state
  constant at a per-test tmp `vault/` (always schema-initialized via
  `init_db()`), [tests/test_isolation.py](tests/test_isolation.py) plants
  a sentinel row in the real DB and runs a previously-leaky file,
  asserting the real vault is untouched. Two consecutive full-suite runs
  on a clean baseline left the real vault with **0 approvals and 0
  pending_states**.*

### Changed — Round 17.3: freehand visual refresh of the shipped UI (2026-10-21)

The dashboard previously read as the default template — system font,
Bootstrap alert-palette badges, anonymous white cards. It now has an
identity of its own, grounded in the product's own vocabulary (scribbles,
journal, threads, vault):

- Full CSS custom-property token layer (warm paper, ink, plum actions,
  teal connected, peach highlights) — light theme, dark-mode-ready.
- Freehand signature: hand-traced asymmetric card/button radii, dashed
  postcard rules, hand-drawn squiggle underlines on headings, peach
  legend chips, mono face for operator data (hotkeys, cron, tokens).
- Spare-screen-reader wins kept front and centre: visible-on-focus skip
  link, `scroll-margin-top` so sticky-nav jumps never hide focus,
  `:focus-visible` outlines, reduced-motion respected, every text/bg
  pair checked >= 4.5:1.
- ~10 JS-injected inline styles now live in CSS classes (agent reply
  bubble, tools list, runner alert, gateway status table), so colors and
  spacing obey the tokens.
- No behavior change: all panel ids/classes, live regions and the
  replay-driver contracts are untouched.

### Fixed — Round 17.2: live UI walkthrough follow-ups (2026-10-21)

Clicking through the real running app found two bugs unit tests missed:

**Connections panel rendered blind (regression from Round 15.6).**
`/api/integrations` refactored its payload to group accounts per service
(`[{service, connections: [...]}]`), but `loadConnections()` still mapped
the payload flat — every card lost its label, expiry and scopes, so five
expired Google/Microsoft tokens showed as anonymous unfilled cards with no
Reconnect affordance, in the very round that added Reconnect. The panel
now unwraps the grouping; the five real expired tokens render with labels
and Reconnect buttons.

**Memory file browser listed stale test rows.** `/api/memory/files`
returned every FTS index row, including ~130 legacy test entries whose
"path" (`/agent/command`) is not a vault file — each unusable and each a
noisy 404 on Open. The endpoint now returns only rows whose relative path
resolves to an existing .md inside vault/ (icon-index went 183 → 54 real
files).

**Tests**: 1 new (stale-row hiding) plus a JS-replay regression harness
extended into a small suite (R17.3). The harness driver now runs scenario
steps (inputs, clicks with real form-submit semantics, status waits) and
per-scenario verdicts, so panel flows are pinned end-to-end against the
shipped inline JS: Sweep Now posting and reporting counts, Memory search
auto-sync → results → Open button, LLM-save reporting runner activation
+ idle-notice refresh, and the original grouped-payload Reconnect pin.
Running the LLM-save scenario found and fixed a third real UI bug: the
shipped handler read `data.runner_triggered` straight off the raw fetch
Response without calling `.json()` first, so the "Task runner activating"
message could never render. Harness skips cleanly without node.

The remaining panels are pinned too (R17.4): approvals (card renders with
Approve/Reject → clicking Approve POSTs the action, announces it, and the
reloaded list clears — via a per-endpoint response queue that answers
differently on load and reload), tier save (form submit posts the select
value, badge repaints, status announces), and gateway status (tier/pending/
channel badge table renders AND the form pre-fills from /api/settings).
Driver support added for sequential response queues and onclick-attribute
handlers (runtime-rendered markup in linkedom). Full suite: 468 passed,
2 skipped.
`tests/test_round17_polish.py::TestConnectionsReconnect_JsReplay` serves
the real index.html through FastAPI's TestClient, snapshots the CURRENT
grouped `/api/integrations` payload with an expired connection, and runs
the shipped inline JavaScript in a Node sandbox (linkedom + vm,
`tests/js_replay/`) asserting the panel renders a Reconnect button wired
to the right service/label — so the grouped-payload regression cannot
silently return. Skips cleanly when node isn't installed. Full suite
462 passed, 2 skipped.
Walkthrough-verified live with a seeded checklist line: Sweep Now button →
"1 processed, 1 task(s), 1 archived", task with computed next_run, Journal
audit line, pad compacted; Memory search "dentist" → exactly the Journal
match; Open renders file content; Reconnect launches the provider consent
flow (provider's port-registered callback expected at the standard port).

### Added — Round 17.1: medium polish batch (2026-10-21)

The three medium items from the round-17 survey, closing the loop between
setup and feedback.

**Same-tick LLM activation (R17-P5).** Saving LLM settings now kicks a
due-tasks pass in the background (`POST /api/settings` returns
`runner_triggered`) instead of waiting for the next 30s scheduler tick —
saved keys feel alive within seconds, not at the next cron cadence.
Non-fatal when there's no running loop, and silently idles if the saved
config still isn't usable.

**Reconnect on expired connections (R17-P6).** Expired cards in the
Connections panel carry a Reconnect button that reopens the authorize
flow with the connection's SAME label, refreshing the row in place —
previously "Token expired — user should reconnect" lived only in the
boot log.

**Runner-idle surfacing (R17-P3).** The Tasks tab shows a red note —
"Task runner is idle: no LLM is configured, so scheduled tasks are NOT
executing" — backed by a new `GET /api/runner/status` endpoint that
mirrors the exact check `run_due_tasks()` itself uses (whitespace-only
keys count as unconfigured, same as the runner's gate). Refreshed with
every task-list load and immediately after an LLM save.

**Tests**: 8 new in `tests/test_round17_polish.py` (trigger/no-trigger
gates, persistence after save, runner-status agreement with the runner's
own skip-reason). Full suite: 460 passed, 2 skipped. Live smoke: boot,
`/api/runner/status` correct while idle, empty-key save does not trigger.

### Added — Round 17: Polish pass (2026-10-21)

Small visible fixes found by walking the app against the real vault.

**Version finally tells the truth.** `APP_VERSION` in `server.py` is sourced
from installed package metadata (`importlib.metadata`) instead of hardcoded
strings that had drifted to "0.1.0" while the package said 0.1.8
(R17-P1). Falls back cleanly when the package isn't installed.

**Legacy task rows repair themselves on boot.** Older versions inserted
task rows without ever computing `next_run` and duplicated identical
captures. `backfill_next_run()` (R17-P2) runs once per startup: identical
pending duplicates (same title + cron, both NULL next_run) collapse to the
earliest, and NULL-next_run rows with a fireable cron get a real first run.
Invalid-cron one-shots stay honest. Live boot verified: the two stale
"Task to remember" rows became one properly scheduled task.

**The sweep is one click.** The Scribble tab gains "Sweep Now", calling
`POST /api/sweep` and reporting processed/task(s)/thread(s)/archived
counts in the status region, then refreshing the task list.

**Round 16's memory payoff is now visible.** New Memory panel in the web
UI: full-vault search (FTS via `GET /api/memory/search`), an indexed-file
browser (`GET /api/memory/files`), and a content viewer
(`GET /api/memory/file`) that only opens indexed relative paths that
resolve inside `vault/` as .md — no arbitrary-file reads, traversal
rejected. Search auto-syncs first so fresh captures are searchable.

**Tests**: `tests/test_round17_polish.py` — 14 tests (backfill/dedupe
matrix, version sourcing, memory endpoints incl. traversal, non-.md, and
drift-404 rejections). Full suite: 452 passed, 2 skipped.

### Added — Round 16: Sweeper placement rework + task executor

The scribble sweep promised two things the code never delivered: scheduled
tasks that actually execute, and captured notes that end up somewhere useful.
This round delivers both, end to end.

**The task loop now runs.** `core/scheduler.py` gains `run_due_tasks()` —
registered as a second APScheduler job alongside the sweep — which picks up
`tasks` rows whose `next_run` has arrived (or one-shot rows with no
schedule), executes them through `core.agent.run_agent` with a per-tick cap
(`settings.task_max_per_tick`, default 3, oldest-first so a pile due at the
same cron moment doesn't thunder-herd), recomputes `next_run` for recurring
tasks, and marks one-shot tasks `done`. Failures keep the task pending and
record the error in `last_run`; no LLM configured → runner idles with a
one-shot warning and stays due. Every creation path now funnels through
`create_task(title, cron_schedule)` (scheduler sweep, gateway `/task`,
`POST /api/tasks`), which validates the cron and computes the first run;
the API endpoint returns 400 for garbage schedules.

**Cron parsing is real.** `_parse_cron` / `_cron_next` (STD step/range/list
subset, 0 and 7 = Sunday, interpreted in UTC) validate schedules; a
bracketed note like `[*wip*]` no longer becomes a task's cron (R16-C1).
Oneshot fallback when the expression can never fire within 366 days.

**Sweeper placement reworked (R16-C4).** Classification is now a chain:
OmniRoute endpoint (if configured) → the LLM already configured in
`settings.llm` via a JSON classify prompt → the old keyword heuristic as
offline fallback. Task entries are also archived into `vault/Journal/YYYY-MM.md`
as an audit trail; note entries go to their topic thread as before. The
consumed `- [ ]` lines and legacy `- [x]` lines are then **removed from the
pad** — `00_Scribble.md` stops growing forever, and since Journal/Threads
are plain vault .md files, `sync_vault_to_sqlite` indexes them, so history
is finally searchable memory instead of write-only dead weight. Legacy
archiving is idempotent (the lines are removed, so re-sweeps can't
duplicate).

**Remote captures now reach the sweep (R16-C5).** Gateway `/scribble` used
to append a quote-block format the sweeper never parsed (Telegram/Slack/
WhatsApp captures were effectively lost). It now delegates to
`_handle_scribble_command` → the new lock-guarded `append_scribble()` in
scheduler, writing the checklist format; a dead duplicate `/scribble`
branch and the unreachable `return` after `/tier` were removed along the
way. `append_scribble` + the sweep hold `core/scheduler._SCRIBBLE_LOCK`, so
in-process appends no longer race the sweep's rewrite.

**Loop-safety.** The sweep can be invoked from inside a running asyncio
loop (`POST /api/sweep`, gateway `/sweep`); LLM classifier and executor use
a small `_run_coro` helper that runs the coroutine in a worker thread in
that case.

Stability fix folded in: sweep state no longer uses Python's per-process
salted `hash(content)` — a stable sha256 keeps `processed_lines` across
restarts.

**Tests**: `tests/test_round16_sweeper.py` — 25 tests covering cron
validation/next-run, the executor (one-shot done, recurring bump, failure
keeping pending, per-tick cap, no-LLM skip), classification chain,
placement/archiving/FTS5 searchability, gateway `/scribble`→sweep round
trip, and `/api/tasks` cron rejection. Suite: 438 passing (413 → 438).

**Not covered**: LLM-classify quality against real notes (unit tests stub
the call); multi-process leader safety (two FreeHand instances would both
sweep — same as pre-Round 16).

## [Unreleased] — 2026-10-02

### Removed — Round 14: Static GitHub path retired

**What changed**: Round 13's action-centric OC registry made GitHub's
four hand-rolled tools redundant — OC's GitHub catalog has 147
actions (81 read registered by `discover_tools`, 36 write + 30
destructive gated behind `enable-writes`), versus the static path's
4 tools that duplicated 4 of those 147. Round 14 drops the static
path so GitHub routes exclusively through `oc_github_*`.

**Cut**:

1. **`core/oauth/providers/github_pat.py` deleted** — the PAT
   connector is gone; `github` is off the `CONNECTORS` registry
   (and therefore off `ALLOWED_SERVICES`, which makes the router
   tier-5-redirect it to OC's authorize flow).
2. **`core/tools/integrations.py`** — `get_github_repos`,
   `list_github_issues`, `create_github_issue`,
   `create_github_pull_request` and their `READ_ONLY` /
   `WRITE_ACTIONS` entries removed.
3. **`core/agent.py`** — the 4 dispatch branches and imports gone.
4. **`core/agent_config.py`** — 4 `TOOL_REGISTRY` + 4
   `TOOL_SCHEMAS` entries + the LLM doc's `### GitHub` block
   removed. Tool count 35 → 31; registry and schemas stay in sync.
5. **`cli.py` `connect github`** — the PAT-prompt branch replaced
   with a 3-line pointer to the OC flow (fine-grained PAT →
   `freehand credential add github` → OC api-key connection).
6. **`core/oauth/broker.py`** — `github` dropped from the
   `broker_status()` loop (it no longer uses OAuth client
   credentials — it's an api_key connection in OC).

**Why the 81, not the 147**: `discover_tools` registers read
actions only; write + destructive stay behind `enable-writes`
(Round 15's confirmation-gate work).

**Live smoke (07 Oct 2026)**: `github/default` connection created
in OC via the api-key route with a fine-grained PAT (validated
against GitHub's `/user` at connect time — `providerAccountId`
`trasles16-ux`, `status: active`). `execute_action`
`oc_github_default_list_my_repositories` returns real repo data
from the workspace, end-to-end through FreeHand's dispatch.

**Tests**: 372 passing (unchanged count — the 4 static-tool
pins in `test_mcp_server` / `test_round4_fixes` /
`test_integration` / `test_oauth_broker` were updated in place,
35 → 31 tool-count contracts, `github` removed from
`available_services` and `broker_status` expectations).

### Added — Round 10 PR 1: Vault consolidation

agent.db moved from project root to vault/agent.db so a single Docker
bind-mount covers ALL persistent state. Round 9 had two mounts
(`./vault` and `./agent.db`) which forced the Windows-only
`FREEHAND_USER=0:0` workaround because Docker Desktop on Windows uses
gRPC-FUSE and doesn't propagate host UID mappings cleanly across
two mounts. Round 10 PR 1 puts agent.db inside `./vault/` — one
mount, container owns the whole thing.

- **`core/database.py`** — `DB_PATH = VAULT_DIR / "agent.db"` (was
  `Path(__file__).parent.parent / "agent.db"`). New
  `migrate_legacy_root_db()` runs once on first app boot (wired into
  `server.py:startup_event`, NOT into `init_db()` — see the comment
  in core/database.py for why). Moves the main file + WAL sidecars
  (`agent.db-wal`, `agent.db-shm`). Idempotent. Safe on empty vault.
  Doesn't overwrite a vault copy the user already populated.
- **`core/memory.py`** — local `DB_PATH` deleted; canonical path
  imported from `core.database`.
- **`server.py`** — local `DB_PATH` binding deleted; canonical path
  imported from `core.database`. All handlers (`get_tasks`,
  `get_approvals`, etc.) now connect to the single canonical
  `vault/agent.db`.
- **`Dockerfile`** — comment updated. Standalone example uses one
  mount: `-v "$(pwd)/vault:/app/vault"`. Build-arg defaults
  flipped to `UID=0 GID=0` (Windows-host compatible) — Round 9's
  default was `1000:1000`; that worked on Linux hosts but
  conflicted with the two-mount design. Round 10 PR 1 + Linux
  hosts can now safely override back to non-root via
  `--build-arg UID=$(id -u)`.
- **`compose.yml`** — `agent.db` bind-mount line removed. Only
  `./vault:/app/vault` remains. Build-arg defaults flip to
  `UID=1000 GID=1000` (Linux non-root default). Windows hosts
  keep `FREEHAND_USER=0:0` as the runtime override.
- **`docs/deployment/docker-compose.md`** — Volume mounts table,
  backup/restore, "Known issue" sections updated to reflect
  the single-mount design.

### Verified live

- **7 new tests in `tests/test_database.py`** — DB_PATH constant
  shape (2 tests), migration moves main + WAL sidecars, idempotent,
  creates vault/ when missing, no-op when nothing to migrate,
  preserves user data when vault already has a copy.
- **275 tests passing, 0 regressions** (was 268 pre-PR).
- **No breaking changes**: every existing handler still works;
  the only test fixture that broke (test_integration.py) was
  relying on `server.py`'s local `DB_PATH` constant being the
  same path as `core.database`'s — that's now consistent.

### Migration story for existing installs

On first boot of a Round-10-Pull-1 image, `migrate_legacy_root_db()`
detects any pre-Round-10 `agent.db` at the project root and moves
it (plus WAL sidecars) into `vault/agent.db`. Idempotent — a
sentinel-style check ensures it never runs twice. **No data loss.**
If the vault copy already exists (user manually moved), the legacy
file is removed to avoid two-divergent-copies risk; the unique user's
vault copy is preserved untouched.

### Added — Round 10 PR 2: Credential store + tool registry

**What changed**: FreeHand now has a first-class, Fernet-encrypted
multi-credential store and an LLM-facing tool registry. Tracy can
register multiple accounts per service (e.g. two GitHub accounts
under labels "work" and "personal") and the LLM sees each as a
distinct tool namespace. OC-discovered actions are auto-classified
by risk and gated behind explicit opt-in for sensitive /
destructive actions.

**Why**: Round 5-9 had two parallel storage paths — vault/connections.db
for OAuth dance results, plus a static set of GitHub-PAT tools in
`core/agent_config.py`. They were per-flow (not per-(service,label))
and the LLM could only see one GitHub account. Round 10 PR 2 unifies
this around a single credential store + a dynamic tool registry that
reads OpenConnector's action catalog.

**New modules**:
- **`core/oauth/credential_store.py`** (304 lines) — Fernet-encrypted
  store at `vault/credential_store.json`. Per-(service, label)
  namespace. Two `auth_type`s: `oauth` (full token_data dict) and
  `api_key` (raw token string). Same Fernet key as `shared_apps.py`
  and `manager.py`. Lock-protected atomic writes.
- **`core/tools/registry.py`** (505 lines) — the bridge between
  OpenConnector's action catalog and FreeHand's LLM-facing tool
  list. Probes OC for a service, classifies actions by risk,
  registers them as `oc_<service>_<label>_<action>` tools.
- **`tests/test_credential_store.py`** (13 tests),
  **`tests/test_credential_cli.py`** (12),
  **`tests/test_migrate_legacy.py`** (9),
  **`tests/test_tool_registry.py`** (14),
  **`tests/test_tools_cli.py`** (9),
  **`tests/test_registry_bootstrap.py`** (5) — 62 new tests total.

**New CLI subcommands**:
- `freehand credential add <service> --token <key> [--label <name>]`
  — register an API key / PAT. Secret Fernet-encrypted on write.
- `freehand credential list` — show service, label, auth_type,
  registered_by for all credentials. **Never the decrypted secret.**
- `freehand credential remove <service> [--label <name>]`
- `freehand credential rename <service> --from <old> --to <new>`
- `freehand tools refresh` — re-probe OC for every credentialed
  service. Adds new actions, drops actions OC no longer exposes.
- `freehand tools list [service]` — show currently-active tools.
- `freehand tools enable-writes <service>` — opt in to sensitive
  / destructive actions (chat:write, chat:delete, channels:history).
- `freehand tools disable <service>` — remove all tools for service.

**Classification rule** (Tracy 02 Oct 2026, refined from live OC probe):
  `risk == "standard"` → auto-register as read tool.
  `risk in {"sensitive", "destructive"}` → behind `enable-writes`.
  Slack's `defaultSelected` is OC's consent-screen UX signal, NOT a
  safety signal. Slack uses `risk=sensitive` for read actions like
  `channels:history` — we don't auto-register those.

**Tool naming**: `oc_<service>_<label>_<action>` always, even for
single-credential services (label="default" is implicit). Uniform
shape for the LLM.

**Schema format**: OpenAI function-calling shape — matches the
existing `TOOL_SCHEMAS` in `core/agent_config.py`. No translation
layer for the dispatch loop.

**Server wiring**:
- `server.py:startup_event()` now calls
  `core.oauth.manager.migrate_legacy_connections_db()` so the
  Round 5-9 OAuth connections in `vault/connections.db` get
  migrated to the new credential store on first boot of a
  Round-10-Pull-2 image.
- `server.py:startup_event()` now calls
  `core.tools.registry.bootstrap()` so OC-discovered tools persist
  across FreeHand restarts. After bootstrap, `list_available_tools()`
  includes them and `intercept_action()` gates them on read/write
  permissions.

**Migration story for existing installs**:
On first boot of a Round-10-Pull-2 image:
1. `migrate_legacy_root_db()` runs (PR 1's job — moves agent.db).
2. `migrate_legacy_connections_db()` reads `vault/connections.db`
   and writes its rows to `vault/credential_store.json` as
   `auth_type="oauth"` entries. Idempotent — sentinel `{"_migrated": true}`
   in credential_store.json gates the run. Skips rows that already
   exist in the new store (preserves newer registrations). The
   legacy `connections.db` file is **NOT deleted** — the legacy
   connections table keeps working until Round 11+ removes it.
3. `registry.bootstrap()` reads `vault/tool_registry.json` and
   injects stored tools into `TOOL_SCHEMAS` / `TOOL_REGISTRY`.
   First boot with no `tool_registry.json` is a no-op (return 0).

**Test status**: **337 tests passing, 2 skipped, 0 regressions**
(was 275 after PR 1; +62 from PR 2).

**No breaking changes**: every existing handler still works. The
new `oc_*` tools coexist with the static `list_github_repos` etc.
tools. Round 11 will rename / re-namespace the dispatch loop to use
the registry exclusively; PR 2 ships the new infrastructure
alongside the old.

### Added — Round 11: Dynamic OC tool dispatch (plumbing only, NOT verified live)

**What changed**: The LLM dispatch loop now has an `oc_` branch that
routes any tool name starting with `oc_` to a new dispatch module
which looks up the credential in `credential_store` and calls
OpenConnector's MCP endpoint. Static tools keep their explicit
branches — Round 11 is additive only.

**What did NOT change**: The actual end-to-end round-trip does
**not** work yet. The plumbing is in place and the unit tests pass,
but the live Slack smoke (intended as the final Task 4 verification)
failed because the wire format FreeHand ships doesn't match OC's
actual MCP interface. See `.hermes/plans/2026-10-05_round-11-live-smoke-discovery.md`
for the full writeup.

**The 3 things Round 11 ships**:

1. **`core/oauth/open_connector.py:get_provider_actions(service, label)`**
   — real catalog probe. GET against `OC /v1/providers/<service>`,
   returns the `authorizationOptions` list. Empty list on 404 / OC
   down / parse error. Closes the stub that Round 10's registry
   depended on (Round 10 tests passed only because they monkeypatched
   the stub).

2. **`core/tools/dispatch.py:dispatch_oc_tool(name, args)`** — parses
   the `oc_<service>_<label>_<action>` triple, looks up the credential
   from `credential_store`, calls OC's MCP endpoint. Uniform
   `{ok, content|error}` envelope. Error codes: `malformed_name`,
   `no_credential`, `oc_unreachable`, `oc_error`, `exception`.

3. **`core/agent.py:execute_tool()`** — one new branch at the end
   of the dispatch chain. Any tool name starting with `oc_` routes
   to `dispatch_oc_tool`. Static tools (`read_docx`, `navigate`,
   `list_github_repos`, etc.) keep their explicit branches.

**The 1 thing Round 11 does NOT do**: the actual Slack round-trip.
The dispatch layer's wire format (Round 11's `call_mcp_action`)
sends `params.name = "<authorizationOptions_id>"`, e.g.
`"channels:read"`. OC's actual MCP interface expects
`params.name = "execute_action"` with the action id nested inside
`arguments.actionId` in `service.action_name` format (e.g.
`"slack.list_channels"`). The live smoke confirmed this with a
real `curl` probe.

**Plus an operational surprise**: OC's catalog now has **1568
providers and 18345 actions** (up from the ~30 I estimated when
writing the Round 10 plan). The Round 12 work needs to switch
from `authorizationOptions[].risk` to the per-action `operationType`
from `search_actions` / `get_action_guide`, and add an action-id
translation table for the wire format mismatch.

**Tests**: 16 new tests across 3 files (4 + 9 + 3).
**353 passed, 2 skipped, 0 regressions** (was 337 after Round 10 PR 2).

**Verified live**: **No.** Discovery writeup in
`.hermes/plans/2026-10-05_round-11-live-smoke-discovery.md` documents
what the live probe of OC revealed. Round 12 will fix the wire
format, register a Slack connection in OC's runtime, and re-run
the smoke.

**No breaking changes**: A user with the new `oc_` tools sees them
in `list_available_tools()` and the LLM can attempt to call them.
If the call fails (which it currently does, due to the wire format
mismatch), the dispatch returns a clean `oc_error` envelope, not a
Python traceback. Round 11 ships additive plumbing; Round 12 fixes
the wire.

### Added — Round 12: Real OC dispatch (live verified)

**What changed**: The Round 11 dispatch layer's wire format is fixed.
The LLM can now actually call `oc_*` tools end-to-end. `execute_action`
is the right OC MCP tool (live-verified 06 Oct 2026), the action id
translation happens at discover time (authorizationOptions[].id →
service.action_name via OC's search_actions), and the credential
lives in OC's own connections table — no `__credential__` injection.

**Why this took a round-trip**: Round 11's plan assumed the wrong
wire format. The live smoke (Round 11 Task 4) caught it. The fix is
3 commits, 14 new tests, plus a 5-line live Slack smoke. The
end-to-end loop works as of this commit.

**The 3 things Round 12 ships**:

1. **`core/oauth/open_connector.py:execute_action(action_id, input, connection_name)`**
   — new helper that does the right JSON-RPC call. `params.name =
   'execute_action'`, `params.arguments = {actionId, input, connectionName}`.
   Returns the parsed `{ok, data|error}` envelope.

2. **`core/oauth/open_connector.py:search_actions(service, label)`** —
   the per-action source for `service.action_name` and `operationType`.
   Replaces `authorizationOptions[].risk` as the classification signal
   (Round 12 keeps both for now; Round 13+ cleans up the registry side).

3. **`core/tools/registry.py:translate_authopt_id_to_oc_action_id`**
   + `core/tools/dispatch.py:get_oc_action_id` — the two halves of
   the translation. Discover-time translation, dispatch-time lookup.
   `oc_action_id` is persisted in `vault/tool_registry.json` alongside
   the schema.

**Verified live** (Tracy, 06 Oct 2026): Slack end-to-end via OC.
A `curl` against the running OC with
`execute_action("slack.list_channels", {"limit": 5}, connection_name="tracy")`
returned 3 real Slack channels from Tracy's workspace via the
connection id `53ff2f29-adfb-4360-9f3c-b2f4901249d0` (Round 7's
OAuth dance). The end-to-end Slack round-trip is verified working.

**Tests**: 14 new tests across 3 files (6 + 8 + 5). 353 → 368 passing.

---

### Added — Round 13: Action-centric OC discovery

**What changed**: Round 11/12's `get_provider_actions` was probing
the wrong OC endpoint (`/v1/providers/<svc>` returns 404). The real
endpoint is `/v1/actions?service=<svc>`, returning OC's
RuntimeActionMetadata — one row per action, with its own `id`
(`slack.list_channels`), `operationType` (`read`/`write`/`destructive`),
`requiredScopes`, and `inputSchema`. Round 13 drops the
`authorizationOptions` translation round-trip and registers one tool
per action, named `oc_<service>_<label>_<action_name>`.

**The 4 things Round 13 ships**:

1. **`core/oauth/open_connector.py:get_service_actions(service_id)`** —
   new helper calling `GET /v1/actions?service=<svc>`. Replaces
   `get_provider_actions`. Also fixes `_BASE_URL` default from
   port 3000 to 3001 (OC's actual dev port). +7 tests.

2. **`core/tools/registry.py:discover_tools`** — now reads
   `operationType` (OC's source of truth) instead of
   `authorizationOption.risk`. One tool per action. Test fixtures
   `SLACK_ACTIONS` / `GITHUB_ACTIONS` replace the old authopt
   fixtures. +5 tests updated.

3. **`core/tools/registry.py:_known_labels_for(service)`** + parser
   fix in **`core/tools/dispatch.py:parse_oc_tool_name`** — when
   the tool name has an underscore-separated action
   (`oc_slack_tracy_list_channels`) and a single-word label
   (`tracy`), the old "last underscore" rule wrongly split
   the action in two. The fix anchors the split on a real
   label from the registry. +2 tests.

4. **Live smoke verified** with HackerNews (no OAuth setup needed):
   `dispatch("oc_hackernews_default_get_max_item_id", {})` returns
   `{"ok": true, "content": "{\"max_item_id\": 49993326}"}` and
   `dispatch("oc_hackernews_default_get_user_by_username",
   {"username": "pg"})` returns Paul Graham's real HackerNews
   profile (karma 157316, etc.). 113 tools registered across
   8 services.

5. **Slack live smoke verified** (07 Oct 2026): `slack/tracy`
   re-connected with a real Bot User OAuth Token (`xoxb-...`)
   via OC's api-key route, renamed to `tracy` in OC's store.
   `execute_action("slack.list_channels", {}, "tracy")` returns
   three real channels in the TracySmithConsulting workspace
   (`new-channel`, `all-tracysmithconsulting`, `social`),
   `status: active`, `authType: api_key`.

**Why this took another round-trip**: Round 11/12's design assumed
the OC `authorizationOptions` model would be the source of truth,
with action-id translation happening at discover time. The real
OC catalog has 27 actions per service (not 18), with their own
canonical ids. The translation round-trip was unnecessary — and
buggy. Round 13 drops it.

**Tests**: 372 passing (368 → 372).

**What's NOT done** (deferred to Round 14+):
- Drop `core/oauth/providers/github_pat.py` and the static
  `list_github_repos` etc. Now that the new path works, the
  static tools are redundant.
- Tier-1c confirmation gate for `enable-writes` tools.
- Action discovery for the long tail (services with 50+ actions
  should be paginated or limited in the LLM tool list).

---

## [Unreleased] — 2026-10-01

### Added — Round 9: Slack connector + Docker Compose

Tracy's stated goal for this round (closing the gap Round 8's CHANGELOG called out as "Round 9 candidate: add per-service Python connectors for tier-1b services"): Slack gets a FreeHand-native connector that closes the loop end-to-end for tier-1b. With OC, the user clicks Connect Slack → OC's "configure your client first" page. With tier-1b + SlackConnector, the user clicks Connect Slack → FreeHand serves Slack's consent screen directly using its own credentials.

Plus the operational hygiene that Round 8 punted: Docker Compose for FreeHand + OpenConnector, brought up with one command.

- **`core/oauth/providers/slack.py`** — new `SlackConnector` class. Closes the gap Round 8's CHANGELOG flagged as the "Round 9 candidate" tier-1b-for-new-services work. Mirrors the existing `google.py` / `microsoft.py` shape:
  - `_get_credentials()` reads via `broker.get_client_credentials()` so tier-1b shared apps work transparently
  - `authorize_url()` builds `slack.com/oauth/v2_user/authorize` with deduplicated scopes (Slack rejects duplicate scopes with `invalid_scope`)
  - `handle_callback()` POSTs to `oauth.v2.user.access` with a **dict** body (Pitfall 16 — aiohttp Content-Type trap). Surfaces Slack's `{"ok": false, "error": "..."}` response explicitly rather than swallowing.
  - `test()` calls `auth.test`, returns True iff Slack responds `ok=true`
  - `parse_error()` maps common Slack errors to human-readable strings with Pitfall 33 hints
  - Default scope set per Tracy's 01 Oct 2026 decision: `im:write` included for DM-send capability. Opt-out recipe documented in `docs/integrations/slack-oauth-setup.md`.

- **`core/oauth/providers/__init__.py`** — register `SlackConnector` in the `CONNECTORS` dict (8th entry, joining google/microsoft/zoom/facebook/instagram/github/email).

- **`core/oauth/manager.py`** — `save_connection()` now handles `token_data` missing an `expires_in` key (or having it set to `None`). Providers like Slack whose tokens don't expire now use a 10-year far-future `expires_at` instead of crashing the dance. Three regression tests pin the contract.

- **`core/oauth/router.py`** — `ALLOWED_SERVICES` is now derived from `CONNECTORS.keys()` at import time. Adding a new connector automatically extends the allowlist; the Round 8 `slack` oversight is now structurally prevented. Pitfall 41-style existing-test updates: `test_list_integrations` (was 7, now 8), `test_unknown_service_with_oc_known_returns_302` (slack → hackernews), `test_unknown_service_with_oc_down_returns_503` (slack → hackernews).

- **`Dockerfile`** — multi-stage Python 3.11-slim build:
  - `builder` stage installs pip deps + package
  - `runtime` stage copies installed env + source, runs as `freehand:freehand` (UID/GID via build-args, default 0:0 for Windows compatibility), exposes :8000
  - Documents the Windows bind-mount UID-mapping caveat with three workarounds (build-arg, `--user`, chmod)
  - Smoke verified live on Docker Desktop 29.8.1 (Windows)

- **`.dockerignore`** — excludes `vault/`, `agent.db`, `__pycache__`, `node_modules`, build artifacts, IDE noise so the build context is lean and secrets never leak into the image.

- **`compose.yml`** — joint FreeHand + OpenConnector bring-up:
  - Two services: `open-connector` (image pull, no build), `freehand` (local build)
  - Healthchecks on both so FreeHand waits for OC's `/health` before starting
  - Shared vault via `./vault:/app/vault` bind mount; agent.db via `./agent.db:/app/agent.db`
  - OC's own `/data` is an anonymous Docker volume (managed separately from FreeHand's vault)
  - `FREEHAND_USER` env var defaults to `0:0` so compose-up works on Windows hosts; Linux hosts override via `.env` for non-root
  - Syntactic check: `docker compose config --quiet` exits 0

- **`.env.example`** — template for `OOMOL_CONNECT_*` env vars + `UID`/`GID`/`FREEHAND_USER`. Production hardening notes (openssl rand, 32-byte Fernet key constraint).

- **`docs/deployment/docker-compose.md`** (new) — full bring-up guide: quick start, service map, volume mounts, env vars, healthchecks, smoke test, backup/restore, known issues (Windows UID mapping, OC `requestedScopes` globality), when NOT to use.

### Fixed

- **`save_connection` crashes when token has no `expires_in`**: live dance caught `int(None)` raising TypeError, callback returning 500. Now handles `None` (10-year far-future) and missing-key (default 3600s) correctly. Regression-tested with 3 new tests in `tests/test_oauth_broker.py::TestSaveConnectionExpiresInNone`.

- **`ALLOWED_SERVICES` drift from `CONNECTORS`**: was a hand-maintained 7-entry list that missed the new Slack entry. Now derived at import time, structurally can't drift.

### Verified live

**Task 3 — Slack OAuth dance through FreeHand** (no OC involved):

```
freehand shared-app add slack --client-id ... --client-secret ... \
    --scopes "chat:write,channels:read,users:read,im:history,im:write"
GET /api/integrations/slack/authorize?label=tracy
  → 200 JSON with slack.com/oauth/v2_user/authorize URL
  → redirect_uri: http://127.0.0.1:8000/api/integrations/slack/callback
Browser consent → Allow → callback → token exchange → store
  → vault/connections.db shows slack/tracy with accountId U0C56R6LTD4
  → expires_at 2036-09-28 (10-year far-future per the fix)
```

**Task 6 — 5-service matrix against docker compose stack**:

| Service | Path | Result |
|---|---|---|
| `google` | tier-1 broker | 200 JSON |
| `slack` | tier-1b + SlackConnector | 200 JSON |
| `hackernews` | tier-5 OC redirect | 302 to `http://open-connector:3001/...` |
| `linear` | tier-5 OC redirect | 302 to OC |
| `myspace` | none → 503 | `error=no_shared_app`, pre-filled GitHub URL, contact_email |

### Notes

- **Microsoft 365 still routes via first-party broker** (Azure subscription requirement unchanged for that one provider).
- **Slack's hostname-strict redirect_uri**: `localhost` and `127.0.0.1` are different URIs to Slack. Register whichever host:port you actually hit (per Pitfall 11: redirect_uri is built from request.url at runtime).
- **Docker Compose Windows caveat documented**: gRPC-FUSE doesn't propagate host UID mappings cleanly. `FREEHAND_USER=0:0` default + chmod 666 on agent.db are the workarounds; Linux hosts work correctly with the default non-root posture.
- **`agent.db` consolidation into `vault/`** is a Round 10 candidate. Currently mounted as a separate bind volume — the only place where Docker UID mapping bites.
- **No `chat.postMessage` / agent actions**: tier-1b still does NOT auto-register provider actions as FreeHand tools. Round 10+ candidate.
- **Six commits on main**: `091ec78` (SlackConnector + tests), `6ac7f9b` (manager fix), `054a5d8` (Dockerfile + .dockerignore), `a9eb1a3` (ALLOWED_SERVICES refactor + compose.yml + .env.example), `d1ee4a3` (compose Windows compatibility), plus this docs commit.
- **Test count**: 268 passing + 2 skipped = 270 collected, 0 regressions. Was 251 + 2 before Round 9.

## [Unreleased] — 2026-10-01

### Added — Round 8: Shared OAuth broker apps

Tracy's stated goal for this round (30 Sep 2026): *"I want it to be as easy as possible for people to connect their apps. Where I can't do it, we go with option A, we say so honestly, and then they would have to do their own dance, but as far as possible, I'd go with B."* Round 8 is the broker-brokered path: FreeHand holds the shared OAuth credentials in its Fernet-encrypted vault so users get a one-click consent screen instead of the "register your own app" loop.

- **Tier-1b in the broker** (`core/oauth/broker.py`) — new resolution tier between tier-1 (per-user override) and tier-2 (env vars). Returns `(client_id, client_secret, "shared_app")` when `vault/broker_config.json -> shared_apps.<service>` has an entry. **Pitfall-5 invariant preserved**: tier-1 (per-user override) still wins. Real credentials surface to the caller (unlike tier-5 OC's pointer). Inserted between tier-1 and tier-2 so the resolution order is `user > shared_app > env > broker > oc > none`.

- **`core/oauth/shared_apps.py`** — new module: `load_shared_apps()` (broker-facing, decrypts secrets via `vault/encryption.key`), `add_shared_app()` / `remove_shared_app()` / `list_shared_apps()` (CLI-facing, `list` deliberately never returns the secret). `client_secret` is Fernet-encrypted on disk immediately on write — same key path as `api_key` and connection tokens. Lock-protected writes via `threading.Lock`.

- **`GET /api/integrations/<service>/authorize` 503 fallback** (`core/oauth/router.py`) — when the service has neither a per-user override, a tier-1b shared app, env/broker credentials, nor an OC catalog entry, FreeHand returns **HTTP 503 with a structured body** instead of the old 404 dead-end:
  ```json
  {
    "error": "no_shared_app",
    "service": "<service>",
    "message": "FreeHand doesn't have a shared OAuth app for <service> yet...",
    "request_url": "https://github.com/TracySmithConsulting/freehand/issues/new?title=...&body=...",
    "contact_email": "tracy@tracysmith.co.za",
    "scopes_help": "https://docs.tracysmith.co.za/integrations/shared-apps.html#contributing-a-shared-app"
  }
  ```
  `request_url` is a pre-filled GitHub issue URL — user clicks, reviews, submits. **FreeHand does NOT create the issue on the user's behalf** (zero auth surface). Tracy's email is the non-GitHub fallback. Built with `urllib.parse.urlencode` (stdlib, no new runtime dep — Pitfall 32).

- **Tier-1b preempts tier-5 redirect** — for services NOT in `ALLOWED_SERVICES`: if broker returns `shared_app` source, FreeHand falls through to the existing connector path. If broker returns `open_connector`, FreeHand 302s to OC's Web Console. Otherwise, the 503 fallback fires. **Ordering invariant**: services in `ALLOWED_SERVICES` (Google, Microsoft, etc.) always fall through to the existing connector path — tier-1b/tier-5/503 are ONLY for services outside the allowlist. Otherwise an allowlisted service like Google that OC also knows would get hijacked by OC's redirect.

- **`freehand shared-app` CLI subcommands** (`cli.py`) — `add <service> --client-id ... --client-secret ... [--scopes ...] [--registered-by ...]`, `list`, `remove <service>`. Lazy imports keep the CLI boot path fast. The CLI is the right home for these operations — Tracy is the only person who runs them, they're one-time-per-service, and the broker does the runtime lookup via `/authorize`.

- **`docs/integrations/shared-apps.md`** (new) — end-user and Tracy-facing: what shared apps are, when to use them vs. per-user tier-1 vs. OC tier-5, the CLI workflow, the 503 fallback UX, the security model (`encryption.key` shared with `api_key`), "Requesting a service" subsection (GitHub pre-fill + email paths), "Contributing a shared app" path for developer PRs.

- **`docs/integrations/slack-oauth-setup.md`** (new) — Slack-portal walkthrough for the shared-app registration: the four-token-type taxonomy (`xoxp`/`xoxb`/`xapp`/Client-ID), what `client_id` vs `client_secret` vs Bot User OAuth Token are for, the Reinstall trap (Pitfall 33), the Add-then-Save-URLs trap (Pitfall 33a), the missing_scope trap (Pitfall 34), and the `--scopes` alignment with Bot Token Scopes registered at api.slack.com.

### Fixed

- **Round 7 unknown-service 404 replaced with structured 503** — `tests/test_integration.py::TestIntegrations::test_unknown_service` and `tests/test_tier5_router_redirect.py::TestAuthoriseTier5Redirect::test_unknown_service_with_oc_*_returns_404` updated to assert 503 + structured body. The old 404 was a user dead-end with no actionable path; the new 503 gives the user a way to request the service.

### Verified live

Task 6 live smoke + Task 7 matrix (2026-10-01):

| Service | Path | Result |
|---|---|---|
| `google` | tier-1 (per-user broker) | 200 JSON with Google authorize URL |
| `slack` | tier-5 (OC) — full OAuth dance via OC | 302 to OC → Slack consent screen → token stored (`accountId: U0C56R6LTD4`, `grantedScopes: [im:history, channels:read, users:read, chat:write]`) |
| `hackernews` | tier-5 (OC, no-auth) | 302 to OC console |
| `linear` | tier-5 (OC) | 302 to OC console |
| `myspace` | none → **503** | `error=no_shared_app`, `service=myspace`, pre-filled GitHub URL, `contact_email=tracy@tracysmith.co.za` |

### Notes

- **Microsoft 365 still routes via first-party broker** (Azure subscription requirement unchanged for that one provider).
- **Honest scope limitation**: tier-1b works end-to-end for services that have a FreeHand connector (Google, Microsoft, Zoom, etc. — the existing `_get_credentials()` calls `broker.get_client_credentials()` and picks up tier-1b transparently). For services WITHOUT a FreeHand connector (Slack, Notion, Linear, etc.), tier-1b's broker side works but FreeHand has nothing to render the authorize URL — `get_connector(service)` returns `None` and the user gets `501 Connector not implemented`. Round 9 candidate: add per-service Python connectors for tier-1b services.
- **Test count**: net +24 tests added in Round 8 (7 broker + 8 router + 8 CLI + 1 from Round 7's `test_tier5_router_redirect.py` shape updates). Pre-Round-8 baseline was 228 passing + 2 skipped = 230 collected. Post-Round-8: 251 passing + 2 skipped = 253 collected, 0 regressions.
- **No FreeHand tool registry growth**: tier-1b does NOT auto-register provider actions as FreeHand tools (that would let `run_agent()` call `slack.post_message` directly via FreeHand's tool layer). That's a separate Round 9 candidate — out of scope here.
- **Four commits**: `36a88e0` (broker wiring + helper), `41cad51` (router tier-1b preemption + 503), `6b165a0` (CLI subcommands), plus this docs commit.

## [Unreleased] — 2026-09-28

### Added — Round 7: OpenConnector fallback broker

- **`core/oauth/open_connector.py`** — Tier-5 client. Stdlib-only (`urllib`, no runtime dep added). Methods: `is_available()`, `service_is_known(service_id)`, plus a forward-looking `call_mcp_action(action, arguments)` helper. 30-second TTL cache. Never raises into the broker.
- **`core/oauth/broker.py`** — Tier-5 wired into `get_client_credentials()`. Returns `(None, None, "open_connector")` when tiers 1-4 are empty AND `_oc_available()` AND `_oc_service_known()`. Pitfall 5 invariant preserved — user override still wins. New helper `broker.is_known_to_open_connector(service)` exposed for callers that want to ask "is this service tier-5?" without going through full credential resolution.
- **`core/oauth/router.py`** — `GET /api/integrations/<service>/authorize` tier-5 redirect. Above the `ALLOWED_SERVICES` guard. If the broker reports the service as tier-5, FreeHand 302s the browser to OpenConnector's Web Console (Pitfall 24 — never a JSON dump with a URL to copy). The legacy allowlist path is preserved: `google` / `microsoft` / `zoom` / `facebook` / `instagram` / `github` / `email` continue to return the existing `{"authorize_url": ..., "state": ...}` JSON.
- **18 new tests** — `tests/test_open_connector_broker.py` (5), `tests/test_open_connector_client.py` (9), `tests/test_tier5_router_redirect.py` (4).
- **`docs/integrations/open-connector.md`** — Bring-up, env vars, troubleshooting guide.

### Fixed
- **`service_is_known` reads `service` key, not `id`**. Live smoke test against `oomol-lab/open-connector@main` (`#93cd3e5`) exposed the wire-format mismatch: `/v1/providers` returns `{service: "hackernews", displayName: ..., ...}` not `{id: ...}`. Fix honours both keys so the client survives any future wire-format shuffle. Regression-tested via `test_true_for_oc_real_wire_format`.

### Notes
- **Microsoft 365 / Outlook routing is unchanged**: still goes through FreeHand's first-party broker (Azure subscription is still required for that one provider). OpenConnector's hosted Slack/Notion/etc. don't change the Azure requirement for M365.
- **No FreeHand tool registry growth**: this round does NOT auto-register OpenConnector actions as FreeHand tools (that would let `run_agent()` call `slack.post_message` directly). Round 8 candidate — out of scope here.
- **Test count**: net +18 tests added in Round 7 (5 + 9 + 4 across three new files). Pre-Round-7 baseline was 210 unit + 37 browser-v2 = 247 collected. Post-Round-7: 230 collected, 228 passing, 2 skipped, 0 regressions.

## [Unreleased] — 2026-08-28

### Added — Browser v2 (CDP auto-connect, validation, network capture, checkpoints)

- **Feature 1 — CDP auto-connect**: `get_axtree`, `navigate`, `click`, `fill` now attempt three connection strategies in order: (1) connect to existing Chrome via `chrome://inspect/#remote-debugging` JSON API on localhost:9222 (preserves cookies/logins), (2) connect via Chrome Extension Bridge on localhost:9223 (no consent prompt needed), (3) launch fresh sandboxed Chromium (fallback). `CDP_STRATEGY` environment variable forces a specific strategy for testing.
- **`get_validation_summary`**: Returns a structured pass/fail summary of the current page: `valid` (bool|null), `field_errors` (list of {field, message}), `aria_live_text`, `http_status`, and `recommendation`. Scans ARIA live regions, error summary divs, field-level `aria-describedby` errors, `aria-invalid`, and pass/fail keyword text. (`core/tools/browser.py`)
- **`start_request_capture` / `get_captured_requests` / `stop_request_capture`**: Network interception tools using Playwright's `route` API. Requests matching `url_pattern` (regex or substring) are stored in memory with method, URL, request headers/body, response status, response headers/body, and timestamp. (`core/tools/browser.py`)
- **`save_checkpoint` / `restore_checkpoint` / `list_checkpoints` / `delete_checkpoint`**: Save and restore page state without re-entering data. Captures form values, checkbox states, radio states, select values, cookies, and localStorage as JSON. Checkpoints stored in `vault/checkpoints/`. (`core/tools/browser.py`)
- **`freehand/chrome_extension/`**: Full Chrome Extension scaffold (Manifest V3) bridging FreeHand's HTTP/JSON-RPC interface to Chrome's built-in `chrome.debugger` API. Components: `manifest.json`, `background.js` (service worker), `content_script.js`, `popup/popup.html` + `popup.js`, `freehand-nph.py` (native messaging host), and `README.md`.
- **11 new tools registered**: `get_validation_summary`, `start_request_capture`, `get_captured_requests`, `stop_request_capture`, `save_checkpoint`, `restore_checkpoint`, `list_checkpoints`, `delete_checkpoint`, `navigate`, `click`, `fill`. Total tools: **35** (was 24).
- **`tests/test_browser_v2.py`**: 37 tests covering CDP endpoint detection, validation regex patterns, request capture state machine, checkpoint serialization, Chrome Extension manifest structure, and tool registration.

### Added — How Claude and ChatGPT Control Browsers (investigation)

- **CDP (Chrome DevTools Protocol)** is the mechanism both vendors use — HTTP/WebSocket interface that Chrome exposes when started with `--remote-debugging-port=9222`.
- **Claude Code**: launches a separate Chrome instance with the debug port flag; connects via WebSocket. Does NOT connect to user's existing browser.
- **ChatGPT Computer Use**: uses a lightweight desktop helper app (Electron-based on Windows) for OS-level actions; uses CDP for browser. The Chrome Extension path enables "your existing browser with your logins" by bypassing the consent prompt.
- **`chrome://inspect/#remote-debugging`** is the key URL for manual testing of CDP connections.
- **Windows foreground constraint**: ChatGPT's Computer Use on Windows must run on the active desktop — it takes over mouse/keyboard. Background co-work is only possible on macOS/Linux.

## [Unreleased] — 2026-08-11

### Fixed
- **C1 (agent loop safety)**: `run_agent()` now detects stuck loops where the LLM calls the same tool with identical arguments 3+ times consecutively. Aborts early with an explanatory error instead of burning `max_turns` tokens. (`core/agent.py`)
- **C2 (tool permission registry)**: replaced the hardcoded `write_tools` set (8 entries, with 2 dead `send_email`/`create_meeting`) with a centralised `TOOL_REGISTRY` mapping 24 tools to `read` | `write`. Unknown tools fail closed (require approval) rather than silently bypassing the check. (`core/agent_config.py`, `core/agent.py`)
- **C3 (OAuth pending-state growth)**: `_sweep_stale_pending_states()` drops `oauth.pending_states` entries older than 1 hour and enforces a hard cap of 50, oldest-first. Called before both authorize (write path) and callback (lookup path). Callback now also rejects states older than the TTL even if the sweep missed them (clock-skew safety). Prevents unbounded growth of `settings.json` when callbacks never complete. `_parse_iso()` now normalises naive timestamps (legacy `datetime.utcnow()` writes) to UTC-aware so existing settings.json files don't crash the sweep. New writes use `datetime.now(timezone.utc)` (aware). (`core/oauth/router.py`)
- **C5 (Slack approval URL base)**: Slack approval buttons now derive the base URL from `settings.public_base_url`, with a printed warning + `http://localhost:8000` fallback when unset. Previously hardcoded localhost broke any Tailscale / reverse-proxy / HTTPS deployment. (`core/security.py`)

### Added
- `get_tool_permission(name)` returns `'read' | 'write' | 'unknown'` for tool name. Centralised permission source for `run_agent()` and any future tool-aware code. (`core/agent_config.py`)
- `_parse_iso(s)` and `_sweep_stale_pending_states(settings)` exported helpers in `core/oauth/router.py` for future tests.
- **`tests/test_security_fixes.py`** — 23 unit tests covering C1, C2, C3, C5. Uses isolated vault fixtures (no touch on real `settings.json`). Verifies: registry completeness, loop detection, ISO parsing tolerance, sweep behaviour, public_base_url fallback + warning.

## [Unreleased] — 2026-08-11

### Security — round 2 (critical, missed in first review)

- **N1 (API key auth)**: every `/api/*` and `/api/tools/*` endpoint now requires `X-API-Key` header. Key auto-generated on first run and persisted to `vault/settings.json → api_key`. Gateway webhooks (`/api/gateway/*`) exempt because they have their own auth (bot tokens, HMAC, bridge secret). Health and root paths exempt. Constant-time compare. (`server.py`)
- **N2 (settings deep-merge)**: `POST /api/settings` now deep-merges updates into existing settings instead of overwriting whole file. Unknown keys rejected via allowlist. Recursive merge preserves nested data (e.g. updating `oauth.providers.google` does not clobber `oauth.redirect_uris`). (`server.py`)
- **N3 (command truncation)**: `/api/agent/command` now stores only the first 200 chars of the command in the `memories` table, prefixed with a SHA256 hash for traceability. Sensitive content in commands is not persisted indefinitely. (`server.py`)
- **N4 (slug sanitisation)**: `process_scribble` rejects topic slugs containing `..`, `/`, or `\\`, and verifies the resolved path is inside `THREADS_DIR` before writing. Prevents path traversal from user-controlled scribble content. (`core/scheduler.py`)
- **N6 (source-aware tier)**: write tool calls from remote sources (telegram, slack, whatsapp) at GOD_MODE tier are now demoted to SEMI_AUTONOMOUS for that single call, requiring approval. Local (web, CLI) source at GOD_MODE retains legacy behaviour. Source is now passed through `intercept_action` payload for auditability. (`core/agent.py`)
- **N7 (dead code cleanup)**: removed `conn = DB_PATH.__class__(DB_PATH)` line in `core/gateway.py` `/task` handler — never made a DB connection, just confusing. (`core/gateway.py`)
- **N8 (datetime cleanup)**: all `datetime.utcnow()` calls in `core/scheduler.py` (4) and `core/gateway.py` (2) switched to `datetime.now(timezone.utc)`. Avoids `TypeError` on aware/naive comparisons; future-proofs for Python 3.12+ where `utcnow()` is deprecated. (`core/scheduler.py`, `core/gateway.py`)
- **N12a (Telegram allow_from)**: telegram gateway now requires caller chat_id to be in `settings["telegram_allow_from"]`. Empty/missing list rejects ALL messages (closed-by-default) with one-shot warning. Backwards-compat with legacy `telegram_chat_whitelist` key. (`core/gateway.py`)
- **N12b (Slack allow_from)**: same pattern — Slack user_id must be in `settings["slack_allow_from"]`. Empty list rejects all. (`core/gateway.py`)
- **N12c (WhatsApp allow_from + bridge secret)**: WhatsApp webhook now requires `X-Bridge-Secret` header matching `settings["bridge_secret"]`. Bridge must be configured to send this header. Caller JID must be in `settings["whatsapp_allow_from"]`. If bridge_secret is unset, endpoint returns 503 (closed by default). (`server.py`, `core/gateway.py`)

### Reliability

- **H1 (LLM retry/backoff)**: `call_llm` now retries up to 3 times with exponential backoff (2s, 4s) on transient errors (HTTP 408/425/429/500/502/503/504, timeouts, connection errors). Auth errors (401/403) and client errors (400) are not retried. Programmer errors are not retried. (`core/agent.py`)
- **H3 (tool result cap)**: tool results sent to the LLM are capped at 8000 chars with a `[... truncated]` marker. Full result is preserved in the API response (`tools_used` list) for the user. Prevents `read_sheets` 5000-row responses from blowing context on the next turn. (`core/agent.py`)

### Other

- **N11 (telegram whitelist warning)**: deferred — covered by N12a allow_from default-deny.
- **N5 (browser URL allowlist)**: deferred — N1 reduces attack surface but does not eliminate. Needs design discussion before implementation.
- **N9 (request body size limit)**: deferred — needs FastAPI middleware, design discussion needed.
- **C7 (install.sh brew prompt)**: `install.sh` now prompts before auto-installing Homebrew on macOS (skips and exits cleanly when non-interactive). Default behaviour is to refuse and abort, forcing the user to read the warning. (`scripts/install.sh`)
- **M4 (tool count)**: README + CHANGELOG updated from "17 agent tools" to "24 agent tools (6 write + 18 read)" to match actual `TOOL_REGISTRY`. (`README.md`, `CHANGELOG.md`)

### Tests added

- **`tests/test_integration.py`** — updated to use new `api_key` + `client` fixtures. Added `TestAuthEnforcement` class (6 tests) verifying 401 on missing/wrong API key and that `/health` + gateway endpoints remain accessible without key.
- **`tests/test_round2_fixes.py`** — 24 new tests across N2/N3/N4/N6/N8/N12/H1/H3. Uses isolated vault fixtures (no touch on real settings.json). Tests include LLM retry on 429/5xx/timeout, NO retry on 400, source-aware tier demotion, allow_from denial + acceptance + legacy compat, slug path traversal rejection, settings deep-merge at multiple levels.

Full suite: **81 tests, 81 passing**.

## [Unreleased] — 2026-08-11 — round 3

### Security — round 3 (browser / memory / body-size / approvals)

- **R1 (screenshot filename collision)**: screenshot files were named `screenshot_{len(url)}.png`. Two URLs of equal length silently overwrote each other. Now derived from `sha256(url)[:16]` — collision-free in practice, no PII in filename. (`core/tools/browser.py`)
- **R3 (ref-marker data corruption)**: `extract_text` stripped `[ref=e...]` markers via naive string replace (`line.replace("[ref=e", "").replace("]", "")`). The `]` replace also stripped legitimate `]` characters from page content (e.g. "see [ref=e10] in our docs" → "see e10 in our docs"). Now uses precise regex `\[ref=e\d+\]`. (`core/tools/browser.py`)
- **R5 (FTS5 query injection)**: `search_memory` passed user input directly to FTS5 `MATCH` operator. Queries containing `*`, `:`, `OR`, `NOT`, `^`, or unmatched quotes could return every row, raise parse errors, or crash the agent loop. Now wraps in double-quote phrase query after escaping internal quotes. Defensive `try/except` returns empty on any FTS5 error rather than crashing. (`core/memory.py`)
- **R6 (aria snapshot nesting)**: `_parse_aria_snapshot` claimed to build nested trees via stack-based parsing, but the implementation always produced flat siblings with empty `children` arrays. Now uses leading-dash count to determine depth — produces real nested structure matching Playwright's aria snapshot output. (`core/tools/browser.py`)
- **R9 (screenshot permission + size cap)**: `screenshot()` was marked "read-only, allowed in all tiers" but actually wrote files to disk and could capture logged-in pages with visible credentials. Now requires `intercept_action` approval (same as click/fill/navigate). Adds operator-configurable `settings["max_screenshot_size_mb"]` cap (default 20MB); oversized screenshots are deleted after capture with a clear error. (`core/tools/browser.py`)
- **N9 (request body size limit)**: FastAPI middleware rejects requests with `Content-Length` > `settings["max_request_body_bytes"]` (default 1 MiB). Exempts gateway webhooks (Slack/Telegram payloads), `/health`, and static routes. Returns 413 with actionable error. (`server.py`)
- **C4 (clear_pending_approvals footgun)**: the old function silently cancelled all in-flight approvals with no warning, no reason, no audit trail. Now requires a `reason` parameter (with stderr warning when empty), writes a `bulk_clear` audit row to the `approvals` table, and the `/api/approvals/clear` endpoint accepts `{"reason": "..."}` in the body. (`core/security.py`, `server.py`)

### Tests added

- **`tests/test_round3_fixes.py`** — 22 new tests across R1/R3/R5/R6/R9/N9/C4. Uses isolated DB/vault fixtures. Tests include: FTS5 injection queries not crashing the agent loop, screenshot filename collisions avoided, screenshot permission check, 413 on oversized body, clear_pending_approvals audit log + warning.

Full suite: **103 tests, 103 passing**.

## [Unreleased] — 2026-08-12 — round 4

### Functionality

- **B2 (tool registry → function-calling schemas)**: `list_available_tools()` was a hardcoded list of 14 tools while TOOL_REGISTRY had 24 — 10 write tools were dead code from the LLM's perspective. Replaced with a schema-driven build: every entry in `TOOL_REGISTRY` now gets a corresponding schema in the new `TOOL_SCHEMAS` dict, and the LLM sees all 24 tools. Adding a new tool = register in TOOL_REGISTRY + add schema in TOOL_SCHEMAS. (`core/agent_config.py`)
- **R10 (skip scratchpad in vault sync)**: `sync_vault_to_sqlite()` no longer indexes `00_Scribble.md` or `.sweep_state.json` into the FTS5 memories table. They were always transient/operational files. (`core/memory.py`)
- **R11 (parse_skills boundary check)**: `parse_skills()` now verifies each skill_dir resolves inside the skills root, and each SKILL.md resolves inside its own skill_dir. Prevents symlink-based escapes from loading malicious skill content. (`core/memory.py`)

### Tests added

- **`tests/test_round4_fixes.py`** — 14 new tests across B2/R10/R11/R13/R15. Includes registry-schema consistency checks, end-to-end vault sync tests, workspace boundary tests for the office write tools.

Full suite: **117 tests, 117 passing, 2 skipped (Windows symlink privilege)**.

## [Unreleased] — 2026-08-16 — round 6 (Microsoft 365 wired)

### Fixed
- **Microsoft OAuth token exchange content-type**: `MicrosoftConnector.handle_callback()` was pre-URL-encoding the token-exchange payload and passing it as a string, which made aiohttp send `Content-Type: text/plain`. Microsoft rejects this with `AADSTS900144` ("request body must contain grant_type"). Now passes a dict (same fix as Google on round 5 / commit `63b32fa`). End-to-end verified: real Microsoft 365 account (`trace-space@outlook.com`) connected via Azure broker app, 3 real emails read from Graph API. (`core/oauth/providers/microsoft.py`)

### Tests
- **Regression tests for provider token-exchange content-type**: `TestProviderTokenExchangeContentType` (2 tests) asserts every provider's `handle_callback` posts a dict (not a pre-urlencoded string). Catches the bug pattern if a new provider copies the old Microsoft code. (`tests/test_oauth_broker.py`)



Implements the [[../Tracy-Personal-Wiki/concepts/freehand-mcp-broker|freehand-mcp-broker design]]: Deliverable 1 (MCP server surface) + Deliverable 2 (OAuth broker Option B).

### Deliverable 1 — FreeHand as MCP server

- **New `/mcp` endpoint** at `POST /mcp` (JSON-RPC 2.0 over HTTP). Mounted with the same `X-API-Key` auth as `/api/*`. Methods: `initialize`, `ping`, `tools/list`, `tools/call`, `resources/list`, `resources/read`. (`core/mcp_server.py` + `server.py` mount)
- All 24 tools (Round 4 schema-driven) are now reachable from any MCP client — Claude Desktop, Hermes, custom agents. Same permission checks as the in-process agent loop (write tools at GOD_MODE execute, lower tiers require approval).
- Resources serve vault files as `freehand://vault/<rel>` URIs. Skips `00_Scribble.md` and `.sweep_state.json` (operational noise). Path-traversal rejected.
- 25 new tests in `tests/test_mcp_server.py`: JSON-RPC envelope shape, batch requests, write-tool permission gate, resource path traversal, malformed JSON handling, HTTP-level integration via TestClient.

### Deliverable 2 — OAuth broker Option B

- **New `core/oauth/broker.py`** with `get_client_credentials(service)` returning `(client_id, client_secret, source)`. Resolution order: user override in `settings.json` → `FREEHAND_BROKER_<SERVICE>_*` env vars → `vault/broker_config.json` → `(None, None, "none")`.
- **All 5 OAuth connectors** (Google, Microsoft, Zoom, Facebook, Instagram) now route through broker. Microsoft tenant stays in user settings (not a secret). Facebook+Instagram share a single Meta app_id/secret pair.
- **New HTTP endpoints** under `/api/broker/`: `GET /status`, `POST /config`, `DELETE /config`. All require `X-API-Key`. Atomic write via tmp+rename.
- 22 new tests in `tests/test_oauth_broker.py`: resolution order, atomic write, connector integration, HTTP endpoints, user-overrides-broker.

### Operator notes

After upgrading, the broker is **inactive by default** — no built-in client_ids. To enable the broker:

```bash
# Option A: env vars (preferred for production)
export FREEHAND_BROKER_GOOGLE_CLIENT_ID="..."
export FREEHAND_BROKER_GOOGLE_CLIENT_SECRET="..."
# ...repeat for each service

# Option B: broker_config.json (preferred for dev)
curl -X POST -H "X-API-Key: $FREEHAND_API_KEY" \
     -d '{"providers": {"google": {"client_id": "...", "client_secret": "..."}}}' \
     http://localhost:8000/api/broker/config
```

User-supplied credentials in `settings["oauth"]["providers"][service]` always win over the broker. The broker is a fallback, not a replacement.

To connect an MCP client (e.g. Claude Desktop):

```json
{
  "mcpServers": {
    "freehand": {
      "url": "http://localhost:8000/mcp",
      "transport": "http",
      "headers": {"X-API-Key": "<your-api-key>"}
    }
  }
}
```

Full suite: **164 tests, 164 passing, 2 skipped (Windows symlink privilege)**.

- **Round 6.1 (commit pending, 2026-08-16)** — added `rename_connection_label()` to fix the wrong-label UX bug. `freehand rename google --from dbsa --to shazacin` renames a connection in place. 3 regression tests (rename existing, missing label, doesn't affect others). Now 173 tests passing.

## [Unreleased] — 2026-08-12 — round 5.1 (MCP end-to-end smoke + Bearer auth)

End-to-end smoke test with Codex CLI caught two real bugs and added Bearer auth compatibility.

### Fixed

- **Event-loop collision in MCP tool dispatch**: `_mcp_tool_call()` was calling `execute_tool()` (async) via `loop.run_until_complete()` from inside FastAPI's already-running event loop, raising "Cannot run the event loop while another loop is running." Fixed by dispatching the coroutine to a fresh worker thread via `_run_async_in_thread()`, which gets its own clean event loop. (`core/mcp_server.py`)
- **`/api/memory/search` is GET, not POST**: discovered during smoke test — `/api/memory/search` only accepts GET. Not changed (correct behaviour), but worth noting for future API tests. (`server.py`)

### Added

- **Bearer-token auth compatibility**: `require_api_key()` now accepts `Authorization: Bearer <key>` in addition to `X-API-Key: <key>`. This is what MCP-standard clients (Codex, Claude Desktop, generic MCP SDKs) send by default. Constant-time comparison, case-insensitive prefix per RFC 7235. 4 new tests. (`server.py`)

### Verified

End-to-end smoke test against Codex CLI 0.145.0 (using `Authorization: Bearer <key>`):

  $ codex mcp add freehand --url http://localhost:8000/mcp \
                            --bearer-token-env-var FREEHAND_API_KEY
  $ export FREEHAND_API_KEY=<api-key>
  $ codex exec "Use freehand search_memory to search for 'MCP smoke test'"

  → Codex connected, dispatched `search_memory`, got a real FTS5 match
  → Returned the title, vault path, and timestamp of the matched note

Before this commit, the MCP server would have returned
"Cannot run the event loop while another loop is running" on every
real tool call. After, it works end-to-end.

OpenCode is NOT installed (only Codex CLI, Pi Agent, and Antigravity IDE are present). Hermes itself supports MCP natively — adding a `mcp_servers:` entry to `~/.hermes/config.yaml` would let Hermes drive FreeHand's tools too. Not done in this round — Tracy can decide if she wants that wired up.

Full suite: **168 tests, 168 passing, 2 skipped (Windows symlink privilege)**.

## [0.1.0] — 2026-08-10

### Added
- **FreeHand agent system** — local AI agent with LLM tool calling
- **OAuth integration system** — 7 connectors (Google, Microsoft, Zoom, Facebook, Instagram, GitHub PAT, IMAP/SMTP email)
- **Cross-agent memory import** — detect and import from Hermes Agent and OpenClaw
- **Hermes Agent state.db extraction** — selective memory extraction from large SQLite databases
- **Token auto-refresh** — automatic refresh_token exchange for Google, Microsoft, Zoom
- **Permission tiers** — Autonomous, Semi-Autonomous, God Mode with approval workflows
- **Remote gateways** — Telegram, Slack, WhatsApp (via bridge)
- **Scribble sweep scheduler** — cron-based task extraction from notes
- **FTS5 memory search** — full-text search across vault notes
- **Encrypted token storage** — Fernet-encrypted OAuth tokens at rest
- **CLI** — `freehand` command with subcommands for all operations
- **Web UI** — single-page dashboard with Connections, Agents, Settings panels
- **35 agent tools** — 14 write + 21 read (email, calendar, sheets, GitHub, Zoom, browser v2, documents, memory search)
- **Install scripts** — one-command install for Windows (PowerShell) and macOS/Linux (bash)
- **GitHub Actions CI** — test, release, and PyPI publish workflows

### Changed
- Renamed project from `myagent` to `freehand-agent`
- Removed Nango stubs and references

### Security
- Added `oauth_access` to external actions requiring approval
- Auto-generated Fernet encryption key on first run (mode 0o600)
- Skips secret files (auth.json, openclaw.json) during agent import

[0.1.0]: https://github.com/TracySmithConsulting/freehand/releases/tag/v0.1.0
