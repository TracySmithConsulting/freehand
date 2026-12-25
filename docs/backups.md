# Backing up your own FreeHand

This is for FreeHand on your own Linux computer, installed with the one-line
install. If you host FreeHand for other people, see
[nightly backups for hosted FreeHands](deployment/tenant-backups.md).

## Before every update, by itself

When you run the install line again, FreeHand is backed up before anything
changes. It's away for a few minutes while that happens. If the backup doesn't
work, nothing is updated, and your FreeHand starts again as it was.

If something is wrong after an update, go back. The update ends by telling you
the exact line, which looks like this:

```bash
bash ~/freehand/backup.sh restore 2026-12-24-193235-before-update
```

FreeHand keeps the last three of these.

## Whenever you like

```bash
bash ~/freehand/backup.sh
```

That makes a backup now. FreeHand never deletes the ones you make yourself. To
see them all, with their sizes:

```bash
bash ~/freehand/backup.sh list
```

## Putting one back

Use `restore` with a name from the list, as above. It asks first. What FreeHand
has at that moment is backed up too, so you can change your mind.

## What's in a backup

Each one is a folder in `~/freehand/backups`:

- your settings, chats, documents and keys (the vault);
- your connections, such as Gmail;
- FreeHand's long-term memory;
- your workbench projects;
- `compose.yml` and `.env`, which say which FreeHand you had and how it was set
  up. If you had changed `compose.yml`, your changes are in there.

**Not in it:**

- **WhatsApp's link.** Anyone with a copy could read and send your messages. On
  the same computer it stays as it is; on a new one, link WhatsApp again.
- **Downloaded voice models.** FreeHand downloads them again.
- **Your work folder** and any other folders you share with FreeHand. They're
  your own files, so back them up as you do the rest.

**Keep it as safe as a password.** A backup isn't encrypted, and it holds the
keys to your accounts.

## If the computer breaks

These backups are on the same computer, so copy one somewhere else now and then,
such as a USB stick you keep safe. On the new computer:

1. Install FreeHand with the one-line install.
2. Copy the backup's folder into `~/freehand/backups`.
3. Run `bash ~/freehand/backup.sh restore`, followed by the folder's name.
