# The hosted front door

How people get in to a FreeHand that's hosted for them, and what strangers
on the internet can reach. Agreed with Tracy on 21 December 2026.

## Where it stands

A hosted FreeHand sits behind one Caddy on the server
(`scripts/provision_tenant.py`). Caddy asks for a user name and a password
before anything reaches FreeHand: the browser's own password box.

That box is in the way:

- **Notifications can't work.** They need FreeHand's small worker
  (`sw.js`), and a browser can't show its password box through a worker,
  so the page doesn't start the worker there.
- **It's awkward on phones.** A FreeHand kept on the home screen asks for
  the password again and again, and password managers handle the box badly.
- **It isn't who you are.** Everyone on one FreeHand shares it, and then
  signs in again as themselves.
- **A brand-new hosted FreeHand stops at the sign-in screen.** Past the
  password, the page isn't handed FreeHand's key
  (`FREEHAND_CONSOLE_AUTO_KEY=0`), so it shows the sign-in screen. The owner
  has no chat app linked yet, so no code can be sent, and nobody has made
  them a link. Tried on a throwaway FreeHand, Dec 2026.

FreeHand already has its own sign-in (`core/sessions.py`): a code to the
person's own chat app, or a one-time link, and then a session per device.
So the password comes off, and FreeHand's sign-in becomes the front door.

## What Tracy chose

- **The way back in is a code by email.** An owner whose browser has
  forgotten them, with no Telegram or WhatsApp linked, is sent a code by
  email. Nothing to remember. It needs a mailbox FreeHand may send from.
  Not a password of their own (something to remember, and the weakest thing
  to put in front of the internet), and not "ask Tracy" alone.
- **Names are typed, not chosen.** The sign-in screen used to list
  everyone, children too.
- **Nobody is hosted yet,** so there's nobody to move over in a hurry.

## The steps, one pull request each

1. **The sign-in fit to face the internet.** Safe while the password is
   still there.
   - Nobody is listed. The name is typed.
   - Asking for a code, or typing one, is answered the same way whoever
     was named, whether or not there's such a person. The code is sent
     after the answer, so how long the answer takes says nothing either.
   - Codes have eight digits. One person is sent at most ten a day.
   - `/docs`, `/redoc` and `/openapi.json` are off.
2. **The first sign-in, and the way back in.** Three pull requests.
   - **The first sign-in link.** The set-up command makes the owner's
     first link, good for 7 days, and the welcome message carries it. A
     second command (`--sign-in-link`) makes a new one for an owner who's
     locked out. The script leaves the link's hash in the vault and
     FreeHand takes it in; nothing is run inside the container, where a
     file made by the wrong user could lock FreeHand out of its vault.
     The user name and password stay in the welcome message until step 3.
   - **Codes by email,** for the owner and for anyone with no chat app.
     FreeHand's side: an email address for each person, a mailbox FreeHand
     sends from (set in the environment, never in the vault, because on a
     hosted FreeHand it's the host's), and the People page. Typing the
     email address at the sign-in screen asks for the code by email, for
     when the phone with the chat app is lost.
   - **Codes by email on a hosted FreeHand.** The set-up command takes the
     owner's name and email address (`--owner-name`, `--owner-email`) and
     gives every client's FreeHand the host's mailbox. The mailbox is kept
     in one file on the server, outside every client's folder, and is set
     and tried with `--setup-mail`.
3. **The password comes off FreeHand's address.**
   - Caddy passes everything to FreeHand except the addresses only
     FreeHand's own parts use (`/internal/`, `/api/gateway/whatsapp`,
     `/api/console-key`), which it closes.
   - FreeHand is told it's behind Caddy, so it knows the visitor's own
     address and can slow down one that keeps trying: 20 tries in 15
     minutes (`core/visitors.py`).
   - A command switches an existing hosted FreeHand over
     (`--open-front-door`). It asks that FreeHand first whether it's ready;
     an older one keeps its password.
   - Tried against a real Caddy in Docker.
4. **The "connect" address** (`connect.<hostname>`), where Gmail and other
   apps are connected. People's browsers pass through it during a
   connection, so only that round trip is let through
   (`/oauth/callback`), and the rest is closed. The plan was to keep the
   rest behind a password for whoever runs the server, but OpenConnector's
   console can't be signed in to through one (both use the Authorization
   header), so they open it from the server itself, through SSH.
5. **Notifications on a hosted FreeHand,** tried for real, and the guide
   brought up to date. Tried in Dec 2026 with a client made by the set-up
   script, behind Caddy, in Chrome: switched on from the page, a test and a
   real reminder delivered by Google's service, one while FreeHand was
   closed, still on after a restart, and ended by signing out. Not yet
   tried: an iPhone, and a server on the internet. The trial also found
   that Caddy showed an empty page while FreeHand was stopped, and that
   FreeHand held everyone up while OpenConnector or the WhatsApp part
   couldn't be reached. Both are fixed.

## What a stranger can reach once the password is off

Each of these answers without a sign-in, so each is looked at in step 1 or 3.

| Address | What guards it |
|---|---|
| `/`, `/static`, `/sw.js`, `/manifest.webmanifest`, `/health`, `/api/page-version` | Nothing, and nothing of anyone's is in them. The page is the same on every FreeHand. |
| `/api/sign-in/code`, `/api/sign-in/check` | Step 1: the same answer for everyone, eight digits, five tries a code, 20 wrong codes and ten codes a day for one person. |
| `/api/sign-in/link` | The link itself: 32 random bytes, kept only as a hash, works once. |
| `/api/gateway/telegram`, `/api/gateway/slack` | Telegram's secret header; Slack's signature. Open today. |
| `/api/helper/pair`, `/api/helper/connect` | A one-use code; the computer's own token. Open today. |
| `/api/integrations/.../callback`, `/api/llm/openrouter/callback` | The one-time "state" made when the connection was started. |
| `/workbench-view/...`, `/workbench-app/...` | A signed link, one person's project, 12 hours. |
| `/mcp`, `/api/integrations` | FreeHand's key or a sign-in, except the callbacks above. |
| `/internal/llm/...` | A token only the memory service has. Closed at Caddy in step 3. |
| `/api/gateway/whatsapp` | The bridge's secret. The bridge never comes through Caddy, so closed there in step 3. |
| `/api/windows-app/update` | Always refused on a hosted FreeHand. On a home one, only the Windows app that installed it, by a word made from the installer's secret (`core/app_update.py`). |
| `/api/windows-app` | The owner's only. Says when the Windows app is too old; always empty on a hosted FreeHand (`core/windows_app.py`). |
| `/api/console-key` | Already refused on a hosted FreeHand. Closed at Caddy in step 3. |
| Everything else | FreeHand's key or a sign-in (`require_api_key`). |

`tests/test_front_door.py` holds this list too, and fails when something new
answers without a sign-in.

## Not in this work

Signing up and paying, a privacy policy for hosted FreeHands, and Google's
approval of FreeHand's own app come afterwards.
