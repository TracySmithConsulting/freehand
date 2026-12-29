# Backing up your own FreeHand

If you host FreeHand for other people, see
[nightly backups for hosted FreeHands](deployment/tenant-backups.md).

## The Backups page

Turn on "Show all settings and tools", then choose **Backups** in the menu.
Only the owner sees it.

**Save a backup somewhere else.** Choose a password, and FreeHand gives you one
file. Put it on a USB stick or in your cloud storage: it's what you need if the
computer breaks. The file is locked, because it holds the keys to your
accounts. **If you forget the password, nobody can open it, not even FreeHand.**

**Backups on this computer.** FreeHand makes one every day, in the night or when
the computer is next on, and keeps the last seven. They get you back from a
mistake, but not from a broken computer. They aren't locked, as FreeHand's own
folder beside them holds the same keys. You can turn this off.

**Before an update.** However you update, FreeHand keeps how it was. The first
time a new version starts, it copies its database, settings and keys before it
changes anything, and makes a backup from that. It's in the same list, marked
"from before an update", and the last three are kept. If there's a backup less
than an hour old, as after **Update now**, that one is used instead. Putting
one back returns your data to how it was, not FreeHand itself to the older
version.

**Put one back.** Choose one from the list, or open a file you saved. FreeHand
checks it, backs up what it has now, restarts, and carries on as it was then.
If you change your mind, put back the one it made just before.

**Moving to a new computer:** set up FreeHand there, then open your file on its
Backups page.

### What's in it

Your settings, chats, scheduled jobs, documents, skills and keys, those of
everyone else who uses this FreeHand, its long-term memory, and everyone's
workbench projects with their undo history.

**Not in it:**

- in the workbench: packages you installed (`node_modules`, `.venv`), the bin,
  and copies shared with someone who hasn't taken them yet. If everyone's
  projects are over 500 MB together, they're only in a file you save, and the
  list says so;
- connections made through OpenConnector, and WhatsApp's link. On the same
  computer they stay as they are; on a new one, connect them again;
- voice models, which FreeHand downloads again, and your work folder.

### Afterwards

- **Nobody gets back in.** Who's signed in, which computers are paired, and
  FreeHand's key stay as they are now, so a phone you signed out stays out.
  Someone you removed from this FreeHand is on it again, so look at the People page.
- **Nothing is done twice.** One-time jobs that were due since the backup are
  paused, as they may have been done already. Approvals that were waiting are
  turned down.
- **Workbench projects come back a little later, and nothing is lost.** One that
  has changed since goes into the workbench's bin first. Newer projects stay.
  If a project needs packages, ask FreeHand to install them again.
- **Memories come back a little later,** each person's into a new store of their
  own. Your bank from before stays, and you can choose it on the Memory page.
  Everyone else's from before are deleted when they leave.
- Something you deleted stays in the daily backups for up to a week.

## On Linux: before every update, by itself

The rest of this page is for the one-line install on Linux. Its backups are
made from outside FreeHand, so they also have the workbench projects and all
your connections.

When you run the install line again, FreeHand is backed up before anything
changes. It's away for a few minutes while that happens. If the backup doesn't
work, nothing is updated, and your FreeHand starts again as it was.

If something is wrong after an update, go back. The update ends by telling you
the exact line, which looks like this:

```bash
bash ~/freehand/backup.sh restore 2026-12-24-193235-before-update
```

FreeHand keeps the last three of these.

## On Linux: whenever you like

```bash
bash ~/freehand/backup.sh
```

That makes a backup now. FreeHand never deletes the ones you make yourself. To
see them all, with their sizes:

```bash
bash ~/freehand/backup.sh list
```

## On Linux: putting one back

Use `restore` with a name from the list, as above. It asks first. What FreeHand
has at that moment is backed up too, so you can change your mind.

## On Linux: what's in a backup

Each one is a folder in `~/freehand/backups`:

- your settings, chats, documents and keys (the vault);
- your connections, such as Gmail;
- FreeHand's long-term memory;
- your workbench projects;
- `compose.yml` and `.env`, which say which FreeHand you had and how it was set
  up. If you had changed `compose.yml`, your changes are in there.

**Not in it:**

- **The daily backups** from the Backups page. They stay where they are.
- **WhatsApp's link.** Anyone with a copy could read and send your messages. On
  the same computer it stays as it is; on a new one, link WhatsApp again.
- **Downloaded voice models.** FreeHand downloads them again.
- **Your work folder** and any other folders you share with FreeHand. They're
  your own files, so back them up as you do the rest.

**Keep it as safe as a password.** A backup isn't encrypted, and it holds the
keys to your accounts.

## On Linux: if the computer breaks

These backups are on the same computer, so copy one somewhere else now and then,
such as a USB stick you keep safe. On the new computer:

1. Install FreeHand with the one-line install.
2. Copy the backup's folder into `~/freehand/backups`.
3. Run `bash ~/freehand/backup.sh restore`, followed by the folder's name.
