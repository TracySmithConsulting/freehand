# Tenant provisioning

FreeHand is a single-tenant application. Every customer gets their **own
box** - their own vault directory, their own encryption key, their own
container set, their own ports, and their own Caddy vhost. Nothing is
shared between customers.

This document describes `scripts/provision_tenant.py`, which sets that up.

## Setting up a client, step by step

**Once per server:** get FreeHand's code onto it (`git clone
https://github.com/TracySmithConsulting/freehand.git`), install Docker,
and start the shared Caddy that every client's address goes through:

```bash
python3 scripts/provision_tenant.py --setup-proxy
```

It makes the shared `freehand-proxy` network and starts Caddy from
`caddy/compose.yml` on ports 80 and 443. It needs nothing else set up first.

Then give the server a mailbox to send sign-in codes from:

```bash
python3 scripts/provision_tenant.py --setup-mail
```

It asks for the mail server, port, user name and password, offers to send
a test email, and saves nothing if that fails. See "The mailbox for sign-in
codes" below.

Then switch on the nightly backups:

```bash
python3 scripts/tenant_backups.py --setup
```

See [Backing up hosted FreeHands](tenant-backups.md).

Then, for each client:

1. **Pick a name, an address and a port.** For example `acme`,
   `acme.example.com` and `8100` (each tenant takes the port and the
   next one; `--list` shows which are used).
2. **Point the address at the server:** two DNS records,
   `acme.example.com` and `connect.acme.example.com` (where the client's
   browser comes back to after connecting email and calendars).
3. **One command** on the server:

   ```bash
   python3 scripts/provision_tenant.py --customer acme --hostname acme.example.com --port 8100 \
     --owner-name "Thandi" --owner-email thandi@example.com --start
   ```

   The name is what the client types to sign in, and the address is
   where a code can be sent if their browser forgets them. Both can be
   left out and set later on their People page.

   It writes the tenant, downloads FreeHand's published images (about
   1.8 GB the first time; later tenants share them), starts it, waits
   until it answers, and adds its address to Caddy. If Caddy isn't
   running, it stops before writing anything and says to run
   `--setup-proxy`.
4. **Back up the key copy** it names, somewhere you control.
5. **Send the welcome.** The end of the output is a ready-made message
   for the client: the link that signs them in the first time, their
   address, what happens the first time, and the FreeHand app for help on their own computer. It's also saved as
   `WELCOME.txt`, without the link (only its hash is kept), for sending
   that separately. There are no passwords to pass on.

The link signs the client in as the owner, and their FreeHand opens at its
own welcome setup, where they choose how it thinks, so no AI key is needed
beforehand.

**If the owner can't sign in:** the first link works once, within 7 days.
If their browser has forgotten them, they type their email address at the
sign-in screen and a code comes by email. If that isn't set up, or the
first link ran out, make a new one and send it to them privately. It works once,
within 24 hours:

```bash
python3 scripts/provision_tenant.py --sign-in-link acme
```

**Updating:** `--update acme` downloads the newest images and restarts
that tenant; `--update all` does every tenant. Their data stays. A
tenant's `.env` can pin `FREEHAND_VERSION` (for example `0.1.10`) to
stay on one version.

**Trying unreleased changes:** `--from-source` builds FreeHand from this
checkout instead of using the published images.

## Why a separate box per customer

FreeHand resolves all per-customer state from `VAULT_DIR`, a module-level
constant in `core/agent_config.py` (and again in `core/database.py`). It is
computed at import time and is **not** environment-variable driven. Two
FreeHand processes sharing one checkout would therefore fight over the same
vault directory.

Containers solve this without touching FreeHand's code: each customer gets
their own container set with its own bind-mounted vault.

## What the script does

```
python scripts/provision_tenant.py --customer acme --hostname acme.example.com --port 8100
```

That creates, under `~/freehand-tenants/acme-corp/`:

| File | Purpose |
|---|---|
| `compose.yml` | The tenant's **complete** compose file (see below) |
| `.env` | Per-tenant secrets: OpenConnector tokens, the OC encryption key |
| `composio.env` | Blank unless the customer uses Composio; then **their own** Composio project key |
| `vault/encryption.key` | The tenant's Fernet key - **back this up** |
| `vault/settings.json` | Settings skeleton; the client chooses their AI model in the welcome setup |
| `vault/sign-in-links.json` | The hash of the owner's sign-in link, until FreeHand takes it in (see below) |
| `Caddyfile.site` | The tenant's vhost: TLS, what's closed, access log |
| `TENANT.md` | Human-readable summary of the tenant |
| `WELCOME.txt` | The message for the client, without the link |

The Fernet key is also copied to `~/freehand-key-backups/<customer>/`.
**Store that copy somewhere you control, not only on the box** - losing the
vault without the key means losing the customer's OAuth tokens permanently.

## The compose file is self-contained on purpose

Each tenant gets a **complete** `compose.yml`, not an override or an
`extends:` of the repo's `compose.yml`. Two reasons, both learned the hard
way:

1. **`extends:` resolves relative paths against the file that declares
   them.** A shared base would put every tenant's vault bind at the repo's
   own `./vault` - so every customer would share one vault. The single most
   important property of this setup is exactly what `extends` breaks.

2. **Compose merges `ports` lists; it does not replace them.** An override
   that adds `127.0.0.1:8100:8000` on top of a base that already publishes
   `127.0.0.1:8000:8000` results in **both** ports being bound. The second
   tenant to start then collides with the first on port 8000.

Writing the whole file avoids merge semantics entirely. The build context
still points back at the repo checkout (that is where the `Dockerfile` is);
the vault bind is relative to the tenant's own directory.

## Ports

Each tenant gets two loopback ports: FreeHand on `--port`, OpenConnector on
`--port + 1`. Both bind to `127.0.0.1` only - the Caddy vhost is the only
route in from the network.

Ports `8000`, `3001`, `8765`, `5432`, `6379`, `80` and `443` are reserved
and rejected.

## The shared Caddy

One Caddy container (`freehand-caddy`) serves every tenant on the box. It
has its own compose file, `caddy/compose.yml`, so it doesn't need FreeHand's
own `.env`, and `--setup-proxy` starts it (once per server; safe to run
again).

The shared `caddy/Caddyfile` imports every tenant vhost from
`caddy/sites/*.site`. With `--start`, the script copies the tenant's
`Caddyfile.site` there as `<hostname>.site`, checks the configuration and
reloads Caddy; if Caddy refuses it, it's taken out again so the other
tenants keep working. `--destroy` removes it. For a
tenant you started yourself, without `--start`:

```bash
python3 scripts/provision_tenant.py --open-front-door acme
```

### Things that will bite you

**`auto_https off` breaks certificates.** The shared Caddyfile deliberately
leaves `auto_https` on. Turning it off globally suppresses automatic
certificate issuance for *every* site, including named vhosts - Caddy's own
`caddy adapt` output shows `automatic_https: {disable: true}` and no TLS
automation policies. The per-tenant vhosts use explicit `https://` addresses
so Caddy issues and renews their certificates itself.

**Caddy reaches tenants over a shared network, by name.** A tenant's ports
are published on the **host's** `127.0.0.1` only, and Caddy runs in a
container, so it can't reach them through the host: `127.0.0.1` is Caddy's
own loopback, and on a Linux server `host.docker.internal` is the Docker
bridge address, not the host's loopback. Every request got **502** that way
(found by a real test in Nov 2026; it only worked on Docker Desktop).
Instead, each tenant's FreeHand and OpenConnector join the shared external
network `freehand-proxy`, and the vhost proxies to
`freehand-app-<tenant>:8000` and `freehand-oc-<tenant>:3001`. The tenant's
memory and WhatsApp bridge stay on its own network. The loopback ports are
still there, for checking a tenant from the server itself.

**FreeHand's address has no password in front of it.** People sign in to
FreeHand itself ([the front door](../design/hosted-front-door.md)). Caddy
passes everything on except what only FreeHand's own parts use, which it
answers with 404: `/internal/`, `/api/gateway/whatsapp` and
`/api/console-key`.

**Notifications work without any set-up.** Each person switches them on for
their own device, at the bottom of FreeHand's page ([how it
works](../other-devices.md)). The server only needs to reach the internet:
FreeHand hands each one, sealed, to Google, Apple, Mozilla or Microsoft.

**While a client's FreeHand is stopped or starting,** Caddy shows a page
that says so in plain words and opens FreeHand as soon as it answers
(`caddy/away.html`, copied into each client's site). After changing that
page, run `--open-front-door <customer>` for each client.

**The address is only added once FreeHand is ready for it.** `--start` and
`--open-front-door` ask that tenant's FreeHand first (`front_door` in its
`/health`). One from before this change says nothing there, so it isn't put
on the internet, or keeps its password.

**A visitor who keeps trying is made to wait:** 20 wrong codes, bad links
or requests for a code in 15 minutes, for each internet address. FreeHand
gets the address from Caddy (`FREEHAND_BEHIND_PROXY` in the tenant's
compose file) and believes nobody else. If something else stands in front
of Caddy, such as Cloudflare, every visitor seems to be that, and they all
share the 20: set Caddy's `trusted_proxies` first. On many servers Docker
hides the address of IPv6 visitors, so those are only held back by the
limits for each person (20 wrong codes a day).

**The public address is set for you.** The tenant `.env` sets
`FREEHAND_PUBLIC_BASE_URL=https://<hostname>`, and every OAuth/Composio callback
and approval link is built from it (behind Caddy, FreeHand cannot work it out
from the request). Register `https://<hostname>/api/integrations/<service>/callback`
with each OAuth provider. Tenants provisioned earlier: add that line to their
`.env` and to the `freehand` service environment, then recreate the container.

**Two DNS records per tenant.** `connect.<hostname>` (or
`--connect-hostname`) belongs to OpenConnector, which holds the client's
connections to Gmail, calendars and so on. Point both `<hostname>` and
`connect.<hostname>` at the box.

**The connect address lets one page through.** FreeHand starts each
connection itself. The client's browser goes to Google (or whoever) and
comes back to `/oauth/callback` there, which only works for a connection
that was just started. Everything else answers 404. Before 21 December 2026
the whole address was behind a password, and OpenConnector's console
couldn't be signed in to through it: both use the same header.

**You set apps up in OpenConnector from the server itself.** For an app the
client signs in to, such as Google, OpenConnector first needs your app's
client ID and secret. On your own computer:

```bash
ssh -L 8101:127.0.0.1:8101 you@your-server
```

Leave that open and go to `http://localhost:8101` (the tenant's port plus
one). The token it asks for is `OC_ADMIN_TOKEN` in the tenant's `.env`. Give
Google the address it shows, `https://connect.<hostname>/oauth/callback`.
Until an app is set up, a client who tries to connect it is told to ask you.

**Composio: one project per customer.** A Composio API key can act on every
account connected in its Composio project. So never give tenants your own
or a shared key: anyone who read one tenant's settings could post as every
other tenant. If a customer uses Composio, create a Composio project for
them and put that project's key in their `composio.env`. It is read straight
into the container, never through `${...}` substitution, which compose
fills from the operator's shell first.

**Nothing secret is baked into the image.** `.dockerignore` excludes every
`.env` file, key files, and the WhatsApp session folder. Before this,
images built from the operator's checkout carried the operator's `.env`
(Composio key included) into every tenant's image. Rebuild existing tenant
images (`docker compose up -d --build`) to drop it.

## Security notes

- The Fernet key is written with mode `0600` **at creation time** (via
  `os.open`), not with a `write_text()` followed by a `chmod`. The naive
  version leaves a window where the file is `0644` and any local user can
  read the key and decrypt the whole vault. On Windows, `chmod` cannot
  express POSIX permissions, so the script warns loudly instead.
- The encryption key never appears in the Caddyfile, the `.env`, the
  `TENANT.md`, or any log output.
- Non-ASCII customer names are rejected: Docker container names may only
  contain `[a-z0-9_.-]`, and `str.isalnum()` is Unicode-aware, so "café"
  would otherwise pass validation and fail at `docker compose up` with a
  message that does not explain the cause.
- A bare IP address is rejected as a hostname: an IPv4 passes the FQDN
  regex, but Caddy cannot obtain a Let's Encrypt certificate for an IP.

## The owner's sign-in link

A hosted FreeHand never hands its page the key
(`FREEHAND_CONSOLE_AUTO_KEY=0`), so the owner signs in as themselves, like
everyone else: with a code to their chat app, or a one-time link. On a new
FreeHand they have neither. No chat app is linked yet, and nobody is signed
in to make them a link. Until December 2026 a new client stopped at the
sign-in screen.

So the script makes the owner's link:

- **Only its hash is kept.** The script writes it to
  `vault/sign-in-links.json`, and FreeHand takes it in the next time
  someone uses a link, then removes the file. The link itself is shown
  once, in the script's output.
- **Nothing is run inside the container.** A file made in there by the
  wrong user could lock FreeHand out of its own vault. The script gives the
  file to whoever owns the vault, so it also works when run with `sudo`.
- **It works once.** The first link lasts 7 days, a new one
  (`--sign-in-link`) 24 hours. FreeHand refuses one that claims to last
  longer than 31 days.
- **A new link takes the place of one FreeHand hasn't taken in yet.** The
  script never adds to the file: that could bring back a link that had
  already been used.
- **The secret part comes after the `#`** in the address, so it's never
  sent to Caddy or written in its log.
- **Whoever opens it is the owner.** Send it privately, as you would the
  password.

## The mailbox for sign-in codes

One mailbox, the host's, sends every client's sign-in codes. `--setup-mail`
keeps it in `~/freehand-mail.env`, readable only by you.

- **Use a mailbox kept for this,** not your own. Each client's FreeHand runs
  with its password, though it's in none of their files.
- **Port 465 or 587.** The connection is always encrypted. Many providers
  want an "app password".
- **Changing it:** run `--setup-mail` again, then `--update all`, so that
  clients who are already set up restart with it. `--update` also brings
  the newest FreeHand.
- **Without one,** everything else works. Codes go to chat apps only, and
  the welcome message doesn't promise a code by email.
- **Codes in the junk folder:** the address's domain needs its SPF and DKIM
  records, which the mail provider explains.
- **Older tenants:** `--open-front-door` adds what's missing from their
  `compose.yml`.

## Taking the password off an earlier tenant

Tenants made before 21 December 2026 have a user name and password in front
of the whole of FreeHand, which stops notifications and is awkward on
phones. To move one over:

```bash
python3 scripts/provision_tenant.py --open-front-door acme
```

It adds what's missing to their `compose.yml`, brings the newest FreeHand,
asks it whether it's ready, and only then changes their address in Caddy.
If anything goes wrong, the password stays on. What was there before is
kept beside it as `compose.yml.before` and `Caddyfile.site.before`; changes
made by hand to `Caddyfile.site` need making again. The password goes from
the `connect.` address too. `--list` shows who still has a password
in front.

Tell the client first: the next time, FreeHand may ask them to sign in.
They need an email address on their People page, a linked chat app, or a
link from `--sign-in-link`.

## WhatsApp

Every tenant gets its own WhatsApp bridge (the `whatsapp-bridge` service,
container `freehand-whatsapp-<customer>`):

- **No host port.** Only that tenant's FreeHand can reach it, and WhatsApp
  messages never come in through Caddy.
- **Its own secret.** The script generates one `BRIDGE_SECRET` per tenant and
  writes it to both the tenant's `.env` (for the bridge) and
  `vault/settings.json` (`bridge_secret`, for FreeHand). Change both
  together, or WhatsApp stops working.
- **Its own link.** The linked-device session lives in the named volume
  `freehand-whatsapp-<customer>`. Anyone with a copy can read and send that
  customer's WhatsApp messages, so it's never copied into backups by the
  script. `--destroy` removes it.
- **Set up by the customer.** The bridge sits unlinked until the customer
  pairs a number in their console: Chat apps, WhatsApp. That needs
  their FreeHand API key, as for every other setting. They can switch
  WhatsApp off and on there too.
- **The customer's own choice, at their own risk.** This isn't an official
  WhatsApp connection: WhatsApp could disconnect it or block the number.
  Their console says so, and gives a linking code only after they tick "I
  understand, and I want to link WhatsApp anyway". Who ticked it and when
  is kept in their `vault/settings.json` (`whatsapp_risk_accepted`). Don't
  link a number for a customer, and don't promise them WhatsApp will keep
  working.

## The FreeHand Helper (help on the customer's own PC)

The [Helper](../../helper/windows/README.md) on a customer's PC calls out
to their FreeHand at `https://<their hostname>`, so nothing on the PC is
opened to the internet:

- **Pairing needs a one-use, ten-minute code** from the customer's own
  signed-in console, and wrong codes are limited for everyone. The
  connection needs the computer's own token.
- **Each customer's computers are their own.** Pairings live in that
  tenant's `vault/helpers.json`; another tenant's token means nothing there.
- **Older tenants:** `--open-front-door` writes their Caddy site again.
- **Setting up a customer:** the welcome message has the app's download
  link and the steps (choose "Somewhere else", then Help on my computer,
  Add a computer). Sign in to their console with them the first time if
  they'd like help, and read them the code and address.

## Destroying a tenant

```bash
python scripts/provision_tenant.py --destroy acme-corp --confirm
```

This stops the containers **first**, then removes the tenant directory and
the per-tenant OpenConnector, memory and WhatsApp volumes. Stopping first matters: deleting the
directory out from under a running container leaves Docker to recreate an
empty vault path, and the customer's data disappears behind a
`rm` that looked ordinary.

The encryption-key backup in `~/freehand-key-backups/` is deliberately left
in place, with a note to delete it manually once you have another copy.

Their backups are kept too, in case it was a mistake. To delete those, the
key copy and their visit logs for good, see
[When a client leaves](tenant-backups.md#when-a-client-leaves).

## Verifying a tenant

```bash
cd ~/freehand-tenants/acme-corp
docker compose config          # resolves? no merge surprises?
docker compose up -d --build
docker compose ps
curl -s http://127.0.0.1:8100/ | head -3
```

Through Caddy (after the vhost is installed and Caddy reloaded):

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://acme.example.com/                 # 200
curl -s -o /dev/null -w "%{http_code}\n" https://acme.example.com/api/me           # 401 without a sign-in
curl -s -o /dev/null -w "%{http_code}\n" https://acme.example.com/api/console-key  # 404, closed
curl -s -o /dev/null -w "%{http_code}\n" https://connect.acme.example.com/         # 404, closed
```

The per-tenant access log is at `/var/log/caddy/<customer>.log` inside the
Caddy container.

## Running the tests

```bash
pytest tests/test_provision_tenant.py -v
```

The suite covers the behaviours above - self-contained compose, port
isolation between two tenants, `0600` at creation, `auto_https` left on,
what Caddy closes, ASCII-only
names, and `--destroy` stopping containers before deleting files. Two tests
assert POSIX permission bits and are skipped on Windows; they pass on
Linux.
