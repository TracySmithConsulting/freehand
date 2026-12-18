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

This way is for typing only. Phones don't allow the microphone or the
camera on an address that doesn't start with https, and can't keep it as a
full app. Anyone on the same Wi-Fi can open FreeHand's sign-in page, though
they can't sign in without a link or a code, so don't do this on a network
you share with people you don't know. Your computer's firewall may also
ask whether to allow it.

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
from the sign-in screen, with a code sent to their own chat app, or with a
link you make for them on the People page. Their link now uses the saved
address too.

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
more.** It keeps its own sign-in, apart from the browser's. The sign-in
screen shows the names of the people on this FreeHand: choose yours (there's
nothing to type), press **Send me a code**, and type in the code that
arrives in your Telegram or WhatsApp. With no chat app linked, make a new
link on the computer, send it to the phone, copy it there, and paste it
under **I have a sign-in link**.

It then opens from its own icon, in its own window. It's still FreeHand's
page: when the device can't get through to FreeHand's computer, a page
says so in plain words, keeps trying, and opens FreeHand as soon as it
answers.

## What works where

| | An https address (Tailscale, hosted) | An http address (same Wi-Fi) |
|---|---|---|
| Typing to FreeHand, and reading replies | Yes | Yes |
| Every page: jobs, memory, approvals, settings | Yes | Yes |
| Speaking to FreeHand | Yes | No, the phone's browser doesn't allow the microphone |
| The camera | Yes | No |
| Keeping it as an app | Yes | A plain shortcut only |
| The "can't be reached" page | Yes | No, the browser's own error |

## See where you're signed in, and sign a device out

The Phones and other devices page lists every device that's signed in,
with who it is, what kind of device ("iPhone, Safari"), and when it was
last used. **Sign out** next to one signs out that device only. A device
is signed out by itself after 30 days without use.

If you lose a phone, sign it out there. The phone never holds FreeHand's
key, only its own sign-in, which stops working at once.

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
  `end_device()`; `make_link(person, minutes=15)`.
- `core/qr.py`: the QR code (bytes, medium error correction, sizes 1 to
  15), with no extra library.
- `freehand/static/manifest.webmanifest`, `sw.js`, `offline.html` and
  `icons/` (made by `scripts/make_app_icons.py`): what makes the page
  installable. The service worker keeps only the "can't be reached" page
  and never touches `/api/`. It isn't switched on where a password sits in
  front of FreeHand (hosted tenants), because a browser can't show its
  password box through a worker.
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
  itself.

| Method | Path | What it does |
|--------|------|--------------|
| `GET` | `/api/other-devices` | The address, suggestions, and devices signed in (owner) |
| `POST` | `/api/other-devices/address` | Save or forget the address (owner) |
| `POST` | `/api/other-devices/link` | A 15-minute, one-time sign-in link with its QR code; `{"send": true}` also sends it to the owner's own chat (owner) |
| `DELETE` | `/api/other-devices/{person}/{device}` | Sign one device out (owner) |
| `GET` | `/manifest.webmanifest`, `/sw.js` | For installing as an app (no key: nothing private) |
