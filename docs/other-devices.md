# FreeHand on your phone and other devices

FreeHand runs on one computer. You can use it from your phone, your tablet
or another computer: that device opens FreeHand's page in its browser, and
can keep it on its home screen like an app. Nothing is installed from an
app store, and FreeHand and everything it knows stay on its own computer,
which must be switched on.

It works in the browsers people already have: Safari on iPhone, iPad and
Mac, Chrome on Android, and Chrome, Edge and Firefox on Windows, Mac,
Linux and Chromebooks.

Everything here is on one page in FreeHand: choose **Show all settings and
tools**, then **Phones and other devices**. Only the owner sees that page.

## Step 1: an address the other device can reach

On its own computer, FreeHand's address is http://localhost:8000. That
address means "this computer", so it's no use to a phone. FreeHand only
listens to its own computer until you choose otherwise. There are two ways
to give other devices an address.

### From anywhere, and private: Tailscale (best for phones)

[Tailscale](https://tailscale.com) is an app, free for personal use, that
joins your own devices into a private network nobody else can reach. Your
phone then reaches FreeHand at home, at work or on mobile data, without
opening anything to the internet.

1. Install Tailscale on the computer FreeHand runs on, and on your phone.
   Sign in to both with the same account.
2. On the computer FreeHand runs on, open a terminal and run this once:

   ```
   tailscale serve --bg 8000
   ```

   The first time, Tailscale may ask you to switch on https for your
   account, and gives you a link to do it.
3. It shows an address that starts with `https://` and ends with
   `.ts.net`. In FreeHand, on the Phones and other devices page, press
   **Look again**: FreeHand finds the address and offers a button to use
   it. Or type it in and press **Save the address**.

Because the address starts with https, speaking to FreeHand and the camera
work on the phone, and the phone can keep FreeHand as an app.

FreeHand only looks at Tailscale to suggest the address. It never changes
Tailscale's settings.

### At home, on the same Wi-Fi

To let devices on your own network reach FreeHand:

- **Installed with pip or from source:** start it with
  `freehand start --host 0.0.0.0`. It prints the addresses to use.
- **Installed with the one-line install on Linux, or run with Docker from
  source:** add the line `FREEHAND_LISTEN=0.0.0.0` to the file `.env` in
  FreeHand's folder (`~/freehand` unless you chose another), then start
  FreeHand again (`docker compose up -d` in that folder).
- **The FreeHand app for Windows:** use Tailscale instead. Windows keeps
  the app's FreeHand to this computer.

The address is then `http://`, the computer's address on your network, and
`:8000`, for example `http://192.168.1.20:8000`. FreeHand suggests it on
the page.

**With Docker, a new browser on FreeHand's own computer then no longer signs
itself in,** because FreeHand can't tell that computer from another device. A
browser that's already signed in stays signed in. For a new one, run this in
FreeHand's folder, and open the link it gives:

```
docker compose exec freehand python cli.py sign-in
```

This way is for typing only. Phones don't allow the microphone or the
camera on an address that doesn't start with https, and can't keep it as a
full app. Anyone on the same Wi-Fi can open FreeHand's sign-in page. It
shows them nobody's name and they can't sign in without a link or a code,
but don't do this on a network you share with people you don't know. Your
computer's firewall may also ask whether to allow it.

### A hosted FreeHand

A FreeHand someone hosts for you already has an address. There's nothing to
do in step 1.

## Step 2: add the device

1. On the Phones and other devices page, press **Make a sign-in link**.
2. On the other device, either scan the QR code with the camera, or open
   the link in its browser. **Copy the link** copies it, and if your own
   Telegram or WhatsApp is linked to FreeHand, **Send a link to my
   Telegram** (or WhatsApp) sends it there, which is the easy way with a
   screen reader.
3. The device opens FreeHand, signed in as you.

The link works once, within 15 minutes. Keep it to yourself: whoever opens
it is signed in as you. If it runs out, make another.

The QR code is drawn by FreeHand itself. The link is never sent to a
service on the internet.

Other people on your FreeHand (family, an office) sign in as themselves
from the sign-in screen, with a code sent to their own chat app or their
email address, or with a link you make for them on the People page. Their
link now uses the saved address too.

## Keep FreeHand on the home screen

- **iPhone and iPad (Safari):** press the Share button, then **Add to Home
  Screen**.
- **Android (Chrome, Edge, Samsung Internet):** FreeHand offers a button
  after you sign in. Or open the browser's menu and choose **Install app**
  or **Add to Home screen**.
- **A computer (Chrome or Edge):** press **Keep FreeHand as an app on this
  device** on the Phones and other devices page, or the install button in
  the address bar.

FreeHand offers this once on a phone or tablet. **Not now** puts the offer
away for good; the steps above still work.

**On an iPhone or iPad, the home-screen icon asks you to sign in once
more.** It keeps its own sign-in, apart from the browser's. On the sign-in
screen, type your name as FreeHand knows you (capital letters don't
matter), press **Send me a code**, and type in the eight-digit code that
arrives in your Telegram or WhatsApp. With no chat app linked, make a new
link on the computer, send it to the phone, copy it there, and paste it
under **I have a sign-in link**.

The sign-in screen never lists who's on this FreeHand, and it answers the
same way whatever name is typed, so someone who shouldn't be there learns
nothing from it. If no code comes, check how your name is spelled. FreeHand
sends one person at most ten codes a day.

## A code by email

For someone with no Telegram or WhatsApp, FreeHand can send the sign-in
code by email instead. It's also the owner's way back in on a hosted
FreeHand, when a browser has forgotten them.

- **Give the address on the People page.** For someone else, it's **Their
  email address** when you add or change them. For yourself, press
  **Change** beside your own name: you can set your name there too, which
  is what you type to sign in.
- **At the sign-in screen, type your name, as before.** FreeHand tries
  your chat app first. If you have none, or it can't be reached, the code
  comes by email.
- **Or type your email address instead of your name.** Then the code comes
  by email first. Use this when the phone with your chat app is lost or
  flat.
- **The email is short:** "Your FreeHand sign-in code is 1234 5678", and
  that it works once, within 10 minutes. It greets you by name, because
  two people may share one address (a parent's, for a young child) and
  each gets their own code. Look in the junk folder if it doesn't come.
- The limits are the same as for a chat app: one code a minute, ten a day,
  five tries each.

An email address lets nobody in by itself. It's only where a code can be
sent, so it's as safe as that mailbox is.

### Giving FreeHand a mailbox to send from

FreeHand needs a mailbox of its own to send these from. Until it has one,
no code goes by email, and the People page says so. On a hosted FreeHand,
whoever hosts it sets this up. On your own, set these where FreeHand is
started (in Docker, the `.env` file beside `compose.yml`), then start
FreeHand again:

| Setting | What it is |
|---|---|
| `FREEHAND_MAIL_HOST` | The mail server, for example `smtp.example.com` |
| `FREEHAND_MAIL_PORT` | `465` (used if you leave it out) or `587` |
| `FREEHAND_MAIL_USER` | The name to log in with, usually the address |
| `FREEHAND_MAIL_PASSWORD` | Its password. Many providers want an "app password" here |
| `FREEHAND_MAIL_FROM` | The address the emails come from, if it isn't the user name |

Use a mailbox kept for this, not your own: its password sits in that file
on the computer. The connection to the mail server is always
encrypted. (`FREEHAND_MAIL_TLS=off` is only for a mail relay on the same
machine, and FreeHand then refuses to send a password at all.)

This isn't the same as connecting your own email under Connections, which
lets FreeHand read and write your email for you. FreeHand never sends
sign-in codes from that.

It then opens from its own icon, in its own window. It's still FreeHand's
page: when the device can't get through to FreeHand's computer, a page
says so in plain words, keeps trying, and opens FreeHand as soon as it
answers.

## Notifications: FreeHand tells the device when it needs you

A device can be notified, even with FreeHand closed, when:

- **FreeHand needs your yes** before it does something.
- **A reminder is due, or a scheduled job has its result.**

**To switch it on:** on that device, go to the bottom of FreeHand's page and
press **Notify me on this device**. The device asks whether to allow
notifications from FreeHand; say yes. **Send a test notification** then
shows you what one looks and sounds like. **Stop notifying this device**
switches it off again. Opened from its home-screen icon, FreeHand offers
this once by itself.

Each person switches on their own devices, and is told only about their
own things.

**Choosing what you're notified about.** While a device's notifications
are on, **What FreeHand notifies me about** appears under the button. Untick
what you don't want: when FreeHand needs your yes, or a reminder or a job's
result. Your choice goes for all your devices.

**Parents.** A parent's device is also told when their child is waiting
for a yes ("Lerato is waiting for your yes"), and of the child's weekly
summary. That kind can be unticked too. When FreeHand is worried about a
child, the parent's device shows "Please open FreeHand about Lerato."
It doesn't say FreeHand is worried, or why, because the child may see the
phone. A parent with notifications on is always told of a worry.

**Children.** A child's own phone or tablet can't have notifications
unless a parent allows it: on the People page, edit the child and tick
**Their own phone or tablet may get notifications from FreeHand**. The
child is then told when a reminder of theirs is due and when a parent has
answered a request ("A parent has answered", not what the answer was),
and never in their quiet hours. Untick the box and their devices stop
being notified at once.

**A notification is brief on purpose**, because it shows on a locked
screen. It says "FreeHand needs your yes", never what for. For a reminder
or a job it shows the name you gave it and nothing else. Press it to open
FreeHand and see the rest.

If you're asked for a yes in Telegram, Slack or WhatsApp, or a job's result
is sent there, the device isn't notified as well: you've been told once.

What it needs:

- **An https address** (Tailscale, as in step 1, or a hosted FreeHand's
  own address). Not the same-Wi-Fi address.
- **On an iPhone or iPad: the home-screen icon.** Apple only allows
  notifications for a page kept on the home screen. Add it as above, open
  FreeHand from the icon, and switch notifications on there.
- **FreeHand's computer must be on.** It's the one that sends them. The
  phone needn't have Tailscale switched on to *get* a notification, only to
  open FreeHand afterwards.

Signing a device out ends its notifications. Signing in again on the same
device carries on where it left off.

**How it gets there.** A phone can only be woken by its own maker's
notification service: Google's for Chrome on Android, Apple's for an iPhone
or iPad, Mozilla's for Firefox, Microsoft's for Edge on Windows. FreeHand
locks each notification so that only your device can open it, then hands it
to that service. The service can see that FreeHand sent your device
something, and when. It can't read it.

## What works where

| | An https address (Tailscale, hosted) | An http address (same Wi-Fi) |
|---|---|---|
| Typing to FreeHand, and reading replies | Yes | Yes |
| Every page: jobs, memory, approvals, settings | Yes | Yes |
| Speaking to FreeHand | Yes | No, the phone's browser doesn't allow the microphone |
| The camera | Yes | No |
| Keeping it as an app | Yes | A plain shortcut only |
| The "can't be reached" page | Yes | No, the browser's own error |
| Notifications | Yes | No |

## See where you're signed in, and sign a device out

The Phones and other devices page lists every device that's signed in,
with who it is, what kind of device ("iPhone, Safari"), and when it was
last used. **Sign out** next to one signs out that device only. A device
is signed out by itself after 30 days without use.

If you lose a phone, sign it out there. The phone never holds FreeHand's
key, only its own sign-in, which stops working at once.

The list also says which devices have **notifications on**. Under it,
**What happened with notifications lately** shows when a device's
notifications were switched on, switched off or ended, and why, and when
one couldn't be sent. For example: "Notifications ended, because the device
was signed out or its sign-in ran out." It never shows what a notification
said. FreeHand keeps the latest 200 lines, and nothing about someone who
has left.

## If it doesn't open

- **The computer FreeHand runs on must be on and awake**, with FreeHand
  running.
- **Through Tailscale:** Tailscale must be switched on, on both devices,
  signed in to the same account.
- **On the same Wi-Fi:** the device must be on that Wi-Fi (not mobile
  data, and not a "guest" network), and FreeHand must have been started
  for the network as above.
- **Check it answers** on the page tries the address from the device
  you're on. If that works and the phone still can't open it, the phone
  isn't on the same network, or the computer's firewall is in the way.
- **"FreeHand isn't answering right now. You're still signed in."** The
  device didn't get through for a moment. The page keeps trying and carries
  on by itself; there's nothing to do.
- **Tailscale won't install on Windows, and names a service:** Tailscale
  needs the Windows service "IP Helper" (`iphlpsvc`). Switch it on in
  Services (set it to Automatic and start it), then run the installer
  again.
- **"That sign-in link has been used or has run out":** make another.
- **Notifications stopped on a device:** on the computer, open Phones and
  other devices and look under **What happened with notifications lately**.
  It says when they ended and why.
- **No notifications arrive:** press **Send a test notification** at the
  bottom of FreeHand's page on that device. If nothing comes, check that
  the device's own settings allow notifications for FreeHand (or for the
  browser), and that Do Not Disturb or a battery saver isn't holding them
  back. Then press **Stop notifying this device** and switch it on again.
- **"Your browser is asking whether FreeHand may notify you on this
  device":** the browser's own question is waiting for an answer. It's at
  the top of the browser, by the address, and in some browsers it's only a
  small bell there. Choose **Allow**. On a computer, the F6 key moves to
  the question. Pressing **Notify me on this device** again asks again.
- **The page says "Notify me on this device" just after the browser was
  started, though they were on:** the browser can need up to half a minute
  to say so. Wait a moment, and the page puts it right by itself.
- **"Notifications couldn't be switched on", and that something took too
  long to answer:** nothing was changed. Check that the device is on the
  internet, then press the button again.
- **"Notifications from FreeHand are blocked in this browser's settings":**
  the device was once told not to allow them. Allow them in the browser's
  or the phone's settings for FreeHand, then open FreeHand again.
- **Speak says the address isn't https:** see the table above.

## Staying safe

- FreeHand listens only to its own computer unless you choose otherwise.
- Another device never gets FreeHand's key. It signs in with a one-time
  link or a code, and can be signed out.
- After 20 wrong sign-in codes for someone in one day, FreeHand stops
  sending them codes until the next day. A link from the owner still works.
- Don't put FreeHand's port straight onto the internet (for example with
  port forwarding on your router). Use Tailscale, or a hosted FreeHand.

## For developers

- `core/other_devices.py`: the saved address (settings key
  `devices_address`), what FreeHand can see for itself (Tailscale with two
  read-only commands, the computer's network addresses), and making and
  sending the link.
- `core/sessions.py`: sessions remember their device; `devices()` and
  `end_device()`; `make_link(person, minutes=15)`; `code_ways()` is where
  a code can go, in the order tried. `code_destination()` is still a chat
  only, because links and parents' approvals are sent there too.
- `core/mail_out.py`: FreeHand's own outgoing email, set in the
  environment so a hosted client's FreeHand can't read the host's mailbox
  password from its vault. Email addresses are `owner_email` and each
  person's `email` in settings.
- `core/qr.py`: the QR code (bytes, medium error correction, sizes 1 to
  15), with no extra library.
- `freehand/static/manifest.webmanifest`, `sw.js`, `offline.html` and
  `icons/` (made by `scripts/make_app_icons.py`): what makes the page
  installable. The service worker keeps only the "can't be reached" page,
  never touches `/api/`, and shows notifications. It isn't switched on where a password sits in
  front of FreeHand (a hosted one from before its own sign-in became the
  front door), because a browser can't show its password box through a
  worker.
- `core/web_push.py`: notifications, by the web's own standard (Web Push),
  with no extra library. Each message is encrypted for one device
  (RFC 8291, checked against the standard's worked example in
  `tests/test_web_push.py`) and signed with FreeHand's own key (RFC 8292,
  "VAPID"; made once, kept in the vault as `web_push_key.json`). A device's
  address is only accepted over https at one of four known notification
  services, so it can't be used to reach other computers. Devices are kept
  in the `push_devices` table, tied to the sign-in they were switched on
  with. `core/security.py` (a yes is needed) and `core/notices.py`
  (`deliver`) are where notifications are asked for. `sw.js` shows them.
  `KINDS` are the kinds a person can switch off (kept in `push_off`); a
  child is only ever notified if a parent allowed it and outside their
  quiet hours (`_may_tell`).
  The `push_record` table is the short record of what happened (`record()`;
  the latest 200 lines; person, kind of device, whose service and what
  happened, never the device's address at the service).
- `FREEHAND_LISTEN`: the address FreeHand's port is published on in
  `compose.yml` and `install/compose.yml` (default `127.0.0.1`), also set
  by `freehand start --host`. FreeHand reads it to know whether devices on
  the network can connect. `freehand start --port` sets `FREEHAND_PORT`
  the same way, so the page names the right port even when it's opened
  through Tailscale.
- `/api/console-key` refuses any request that something in front of
  FreeHand passed on (`Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host`,
  `X-Real-IP`, `Tailscale-User-Login`), so a phone coming through
  Tailscale Serve or a reverse proxy is never taken for the computer
  itself. It also looks at where the connection really comes from
  (`from_this_computer()` in `core/other_devices.py`), because a program on
  another device can put anything in a request. In Docker it only answers
  while `FREEHAND_LISTEN` says FreeHand is closed to the network.
- `freehand sign-in` (`cli.py`) makes a one-time, 15-minute link for the
  owner. It needs access to the computer FreeHand runs on.

| Method | Path | What it does |
|--------|------|--------------|
| `GET` | `/api/other-devices` | The address, suggestions, devices signed in (and whether each has notifications on), and what happened with notifications lately (owner) |
| `POST` | `/api/other-devices/address` | Save or forget the address (owner) |
| `POST` | `/api/other-devices/link` | A 15-minute, one-time sign-in link with its QR code; `{"send": true}` also sends it to the owner's own chat (owner) |
| `DELETE` | `/api/other-devices/{person}/{device}` | Sign one device out (owner) |
| `GET` | `/manifest.webmanifest`, `/sw.js` | For installing as an app (no key: nothing private) |
| `GET` | `/api/push/key` | FreeHand's public key, which a browser needs to switch notifications on (anyone signed in) |
| `POST` | `/api/push/subscribe` | Switch notifications on for this device, or say they're still on: `{"subscription": ...}` as the browser gives it |
| `POST` | `/api/push/unsubscribe` | Switch them off for this device: `{"endpoint": ...}` |
| `POST` | `/api/push/test` | Send yourself a test notification |
| `GET` | `/api/push/choices` | The kinds of notification you can get, and whether you want each |
| `POST` | `/api/push/choices` | Switch one kind on or off, on all your devices: `{"kind": "notices", "on": false}` |
