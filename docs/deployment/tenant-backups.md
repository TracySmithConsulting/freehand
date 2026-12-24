# Backing up hosted FreeHands

`scripts/tenant_backups.py` backs up every client's FreeHand each night,
and gets one back when something goes wrong. For setting clients up, see
[Tenant provisioning](tenant-provisioning.md).

## Setting it up, once per server

You need a place for the second copy, away from the server: a storage
bucket from any company that offers "S3-compatible" storage. Choose a
different company from the one the server is with, so that one lost account
can't take both. Make a bucket there, and a key that can only use that bucket.

```bash
python3 scripts/tenant_backups.py --setup
```

It asks for the bucket and key, and for an email address to tell when a
backup fails. The emails come from the sign-in codes' mailbox
(`provision_tenant.py --setup-mail`). It then switches on the nightly
backup, at 01:17 by the server's clock.

**Then copy `~/freehand-backup.env` off the server, somewhere safe.** The
backups are encrypted, and that file has their only password. Without it
nobody can open them.

You can start without a second place and run `--setup` again later. Until
then, losing the server means losing the backups too.

## Checking on it

```bash
python3 scripts/tenant_backups.py --list
python3 scripts/tenant_backups.py --test-restore acme
```

`--list` shows each client's backups and says when one is missing or more
than a day and a half old. **Look at it every week:** a server that isn't
running can't email you to say so.

`--test-restore` gets the newest backup out for real, from the second place
if there is one. It checks that the databases are sound, then deletes what
it got out. The client's FreeHand isn't touched. Do it every month, and after
setting up a server.

**If a client's FreeHand hangs after the nightly backup,** the backup may have
been cut off while it was paused. `--run acme` wakes it and makes a new backup.

## Getting a client's FreeHand back

```bash
python3 scripts/tenant_backups.py --restore acme --confirm
```

It puts back the newest backup. For an older one, add `--backup` and its ID
from `--list`. Everything since that backup goes, so what's there now is
backed up first, and you can restore that to undo it.

**If the whole server is lost:**

1. Set up a new server with `provision_tenant.py --setup-proxy`, as the same
   Linux user as before.
2. Put your copy of `freehand-backup.env` in that user's home folder.
3. Run `tenant_backups.py --setup` and press Enter at each question.
4. Run `provision_tenant.py --setup-mail`.
5. For each client, run `tenant_backups.py --restore acme`. If you don't
   remember their names, `--list` shows only the backups on this server, so
   keep a list of your clients elsewhere.
6. Point their two DNS records at the new server, then run
   `provision_tenant.py --open-front-door acme`.

## What's in a backup

Everything of the client's: their vault, settings and keys, the accounts
they connected, their memories and their workbench projects.

**Not their WhatsApp link.** Anyone with a copy of it could read and send
their messages. After a restore on a new server, they link WhatsApp again.
On the same server the link stays.

## How it works

- **[restic](https://restic.net) makes the backups,** run from its own
  image, pinned by digest. Each night adds only what changed.
- **The client's FreeHand is paused for a moment.** Everything is copied
  once while it's in use. Then it's paused, not stopped, while what changed
  since is copied, so that its databases match each other to within a
  second or so. In a test with a small, busy FreeHand it was paused for 5
  seconds. Whoever was using it waited, and nothing failed.
- **It's kept for about a month:** everything from the last 3 days, then one
  a day for a week and one a week for four weeks.
- **It checks itself.** Damaged backups aren't copied to the second place.
- **The key on the server can delete the second copy too.** If your storage
  company offers versioning or "object lock", switching it on protects
  against someone breaking in. Things a client deletes are then kept longer,
  so set it to match your privacy policy.

## When a client leaves

`provision_tenant.py --destroy acme --confirm` leaves their backups, in case
it was a mistake. When their time is up:

```bash
python3 scripts/tenant_backups.py --forget acme --confirm
```

That deletes their backups in both places, the copy of their key and their
visit logs. **It can't be undone.**
