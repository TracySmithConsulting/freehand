#!/usr/bin/env python3
"""Daily backups of every client's hosted FreeHand, and getting them back.

    python3 scripts/tenant_backups.py --setup               (once per server)
    python3 scripts/tenant_backups.py --run all             (every night, by itself)
    python3 scripts/tenant_backups.py --list
    python3 scripts/tenant_backups.py --test-restore acme   (changes nothing)
    python3 scripts/tenant_backups.py --restore acme --confirm
    python3 scripts/tenant_backups.py --forget acme --confirm

The guide is docs/deployment/tenant-backups.md.

How it works
------------
- restic (https://restic.net) makes the backups. They're encrypted, only
  what changed is added, and it's run from its own published image, pinned
  below, so nothing is installed on the server.
- Everything is copied once while the FreeHand is in use. Then it's paused
  for a moment while what changed since is copied, so its databases match
  each other to within a second or so. Paused, not stopped: whoever is using
  it waits a moment and carries on.
- The first copy stays on the server. If there's a place elsewhere
  (--setup), every backup is copied there too.
- The WhatsApp link is left out: anyone with a copy could read and send
  that client's messages. After a restore on a new server, they link again.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import provision_tenant as pt  # noqa: E402

ProvisionError, log = pt.ProvisionError, pt.log

BACKUPS = Path.home() / "freehand-backups"
# The backups' password, and the way into the place elsewhere.
KEYS_FILE = Path.home() / "freehand-backup.env"
# restic 0.20.0, for every kind of processor it's published for.
RESTIC_IMAGE = "restic/restic@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a"
CACHE_VOLUME = "freehand-backup-cache"

# Every backup from the last 3 days, then one a day for a week and one a
# week for four weeks. So what a client deletes is gone within about a month.
KEEP = ("--keep-within", "3d", "--keep-daily", "7", "--keep-weekly", "4")
FIRST_PASS = "first-pass"       # not a whole backup: the FreeHand was in use
BEFORE_RESTORE = "before-restore"
PAUSED_AT_MOST = 600            # seconds
STALE_HOURS = 36
CRON_MARK = "# FreeHand: every client's daily backup"
ME = "python3 scripts/tenant_backups.py"


# ── restic, in its own container ────────────────────────────────────────


def docker(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", check=False, timeout=timeout)
    except FileNotFoundError:
        raise ProvisionError("Docker isn't there.") from None


def restic(*args: str, mounts: tuple[str, ...] = (), online: bool = False, keys: Path | None = None,
           timeout: int = 6 * 3600) -> subprocess.CompletedProcess:
    """Run restic. Only a command that needs the place elsewhere gets a
    network. The passwords go in by file, never on the command line."""
    name = f"freehand-backup-{secrets.token_hex(4)}"
    command = ["run", "--rm", "--name", name, "--hostname", "freehand-backup",
               "--env-file", str(keys or KEYS_FILE), "-v", f"{(BACKUPS / 'repo').as_posix()}:/repo",
               "-v", f"{CACHE_VOLUME}:/root/.cache/restic"]
    if not online:
        command += ["--network", "none"]
    for mount in mounts:
        command += ["-v", mount]
    try:
        return docker(*command, RESTIC_IMAGE, *args, timeout=timeout)
    except BaseException as exc:
        # Giving up on the docker command doesn't stop the container.
        docker("rm", "-f", name)
        if isinstance(exc, subprocess.TimeoutExpired):
            raise ProvisionError(f"The backup took longer than {timeout // 60} minutes, so it was stopped.") from None
        raise


def must(done: subprocess.CompletedProcess, what: str) -> str:
    if done.returncode != 0:
        why = (done.stderr or done.stdout or "").strip()[-800:]
        raise ProvisionError(f"{what} (restic says {done.returncode}):\n{why}")
    return done.stdout


def read_env(path: Path) -> dict[str, str]:
    """A NAME=value file, in quotes (the mailbox's) or as it is (ours)."""
    found = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and not line.startswith("#"):
                if len(value) > 1 and value[0] == value[-1] == '"':
                    value = re.sub(r"\\(.)", r"\1", value[1:-1])
                found[name.strip()] = value
    return found


def elsewhere() -> str:
    return read_env(KEYS_FILE).get("FREEHAND_BACKUP_ELSEWHERE", "")


def need_setup() -> None:
    if not KEYS_FILE.exists() or not (BACKUPS / "repo" / "config").exists():
        raise ProvisionError(f"Backups aren't set up on this server yet. Run this first:\n  {ME} --setup")


@contextlib.contextmanager
def only_one():
    """One backup or restore at a time, on the server."""
    BACKUPS.mkdir(parents=True, exist_ok=True)
    with open(BACKUPS / "lock", "w") as handle:
        try:
            import fcntl
        except ImportError:     # Windows, where this is only ever tried out
            fcntl = None
        if fcntl:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ProvisionError("A backup or restore is already running. Try again when it's done.") from None
        clear_leftovers()
        yield


def clear_leftovers() -> None:
    """After a run that was cut off hard, its restic may still be going, and
    its lock would stop every other one for half an hour. Nothing else
    uses the backups here, so whatever is left is ours to clear."""
    left = docker("ps", "-aq", "--filter", "name=^/?freehand-backup-[0-9a-f]{8}$").stdout.split()
    if left:
        docker("rm", "-f", *left)
    restic("-r", "/repo", "unlock", "--remove-all", timeout=900)


def snapshots(customer: str = "", repo: str = "/repo") -> list[dict]:
    """The whole backups, oldest first."""
    args = ["-r", repo, "snapshots", "--json"] + (["--host", customer] if customer else [])
    found = json.loads(must(restic(*args, online=repo != "/repo", timeout=900), "The backups couldn't be read") or "[]")
    return sorted((s for s in found or [] if FIRST_PASS not in (s.get("tags") or [])), key=lambda s: when(s))


def when(snapshot: dict) -> datetime.datetime:
    # restic gives nanoseconds, which Python can't read.
    text = re.sub(r"(\.\d{6})\d+", r"\1", snapshot["time"]).replace("Z", "+00:00")
    text = re.sub(r"\.(\d{1,5})(?=[+-])", lambda m: "." + m[1].ljust(6, "0"), text)
    return datetime.datetime.fromisoformat(text).astimezone(datetime.timezone.utc)


# ── A client's parts ────────────────────────────────────────────────────


def volumes(customer: str) -> dict[str, str]:
    """What's outside the client's own folder, and backed up."""
    safe = pt.container_suffix(customer)
    return {"oc-data": f"freehand-oc-data-{safe}", "hindsight-data": f"freehand-hindsight-data-{safe}",
            "projects": f"freehand-projects-{safe}", "workbench-key": f"freehand-workbench-key-{safe}"}


def containers(customer: str) -> list[str]:
    """Everything of the client's that writes. FreeHand first, so that it's
    already waiting when the parts it uses stop answering."""
    safe = pt.container_suffix(customer)
    return [f"freehand-{part}-{safe}" for part in ("app", "whatsapp", "workbench", "oc", "hindsight")]


def states(names: list[str]) -> dict[str, str]:
    """Each container that exists: running, paused, exited..."""
    found = {}
    for name in names:
        # "container", because the WhatsApp volume has its container's name.
        done = docker("container", "inspect", "-f", "{{.State.Status}}", name)
        if done.returncode == 0:
            found[name] = done.stdout.strip()
        elif "no such" not in (done.stderr or "").lower():
            raise ProvisionError(f"Docker didn't say how {name} is:\n{(done.stderr or '').strip()[-400:]}")
    return found


def carry_on(customer: str) -> None:
    """Whatever is paused goes on."""
    for attempt in range(5):
        paused = [n for n, state in states(containers(customer)).items() if state == "paused"]
        if not paused:
            return
        for name in paused:
            docker("unpause", name)
        if attempt:
            time.sleep(1)
    raise ProvisionError(f"{customer}'s FreeHand is still paused. Run this now:\n  docker unpause {' '.join(paused)}")


@contextlib.contextmanager
def paused(customer: str):
    """The client's FreeHand, all of it, held still."""
    running = [n for n, state in states(containers(customer)).items() if state == "running"]
    started = time.monotonic()
    try:
        for name in running:
            done = docker("pause", name)
            if done.returncode != 0:
                raise ProvisionError(f"{name} couldn't be paused:\n{(done.stderr or '').strip()[-400:]}")
        yield
    finally:
        carry_on(customer)
        if running:
            log(f"  Paused for {time.monotonic() - started:.0f} seconds.")


def sources(customer: str) -> tuple[str, ...]:
    base = pt.tenant_dir(customer)
    if not (base / "vault" / "encryption.key").exists():
        raise ProvisionError(f"{base} has no vault with a key in it, so it wasn't backed up.")
    mounts = [f"{base.as_posix()}:/data/tenant:ro"]
    for part, volume in volumes(customer).items():
        # Docker makes a missing volume when it's named, so look first.
        if docker("volume", "inspect", volume).returncode == 0:
            mounts.append(f"{volume}:/data/{part}:ro")
        elif part in ("oc-data", "hindsight-data") and states(containers(customer)):
            raise ProvisionError(f"The volume {volume} is missing, so {customer} wasn't backed up.")
    return tuple(mounts)


def back_up(customer: str, tag: str = "daily") -> str:
    """One whole backup of one client, on this server. Returns its id."""
    carry_on(customer)          # in case an earlier run was cut off
    mounts = sources(customer)
    command = ("-r", "/repo", "backup", "--json", "--quiet", "--host", customer)
    # Files changing under it is expected here (3), and why this isn't kept.
    first = restic(*command, "--tag", FIRST_PASS, "/data", mounts=mounts)
    if first.returncode not in (0, 3):
        must(first, f"{customer} couldn't be backed up")
    with paused(customer):
        done = restic(*command, "--tag", tag, "/data", mounts=mounts, timeout=PAUSED_AT_MOST)
    made = snapshot_id(must(done, f"{customer} wasn't backed up whole"))
    must(restic("-r", "/repo", "forget", snapshot_id(first.stdout)), "The first pass couldn't be cleared away")
    return made


def snapshot_id(output: str) -> str:
    for line in reversed(output.splitlines()):
        try:
            said = json.loads(line)
        except ValueError:
            continue
        if isinstance(said, dict) and said.get("snapshot_id"):
            return said["snapshot_id"]
    raise ProvisionError("restic didn't say which backup it made.")


# ── Every night ─────────────────────────────────────────────────────────


def run(target: str) -> int:
    need_setup()
    tenants = pt.load_tenants()
    names = sorted(tenants) if target == "all" else [pt.normalise_customer(target)]
    problems = []
    log(f"{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M} UTC: backing up")
    try:
        with only_one():
            for name in names:
                log(f"{name}:")
                try:
                    if name not in tenants:
                        raise ProvisionError(f"There's no client called '{name}' on this server.")
                    log(f"  Backed up ({back_up(name)[:8]}).")
                except (ProvisionError, subprocess.TimeoutExpired, OSError) as exc:
                    log(f"  ERROR: {exc}")
                    problems.append(f"{name}: {exc}")
            problems += tidy_and_copy()
    except (ProvisionError, subprocess.TimeoutExpired, OSError) as exc:
        log(f"ERROR: {exc}")
        problems.append(str(exc))
    if problems:
        tell("A FreeHand backup failed", "\n\n".join(problems))
        return 1
    log("Done.")
    return 0


def tidy_and_copy() -> list[str]:
    """Drop what's past its time, check the rest, and copy it elsewhere."""
    problems = []
    forget = ("forget", "--group-by", "host", *KEEP, "--prune")

    def step(what: str, *args: str, online: bool = False) -> bool:
        try:
            must(restic(*args, online=online), what)
            return True
        except (ProvisionError, subprocess.TimeoutExpired, OSError) as exc:
            log(f"ERROR: {exc}")
            problems.append(str(exc))
            return False

    step("Old backups couldn't be cleared away", "-r", "/repo", *forget)
    sound = step("The backups on this server didn't pass their check", "-r", "/repo", "check")
    place = elsewhere()
    if not place:
        log("NOTE: the only copy is on this server. If the server is lost, so are the backups.")
        log(f"      {ME} --setup adds a place elsewhere.")
    # restic tries for 15 minutes to reach it. Once is enough.
    elif sound and step("The place elsewhere couldn't be used, so nothing was copied there",
                        "-r", place, "unlock", online=True):
        if step("The backups weren't copied elsewhere", "-r", place, "copy", "--from-repo", "/repo", online=True):
            step("Old backups elsewhere couldn't be cleared away", "-r", place, *forget, online=True)
            if step("The backups elsewhere didn't pass their check", "-r", place, "check", online=True):
                (BACKUPS / "copied-elsewhere").write_text(
                    datetime.datetime.now(datetime.timezone.utc).isoformat(), encoding="utf-8")
                log("Copied elsewhere.")
    return problems


def tell(subject: str, body: str) -> None:
    """Email whoever runs the server, from the sign-in codes' mailbox."""
    to = read_env(KEYS_FILE).get("FREEHAND_BACKUP_TELL", "")
    if not to:
        return
    if not pt.MAIL_FILE.exists():
        log("Nobody was emailed: the server has no mailbox (provision_tenant.py --setup-mail).")
        return
    os.environ.update({k: v for k, v in read_env(pt.MAIL_FILE).items() if k.startswith("FREEHAND_MAIL_")})
    sent = pt.mail_out().send(to, subject, f"{body}\n\nThe log is {BACKUPS / 'backup.log'} on the server.\n")
    log(f"{'Emailed' if sent else 'Could not email'} {to}.")


def list_backups() -> int:
    need_setup()
    kept: dict[str, list[dict]] = {}
    for snapshot in snapshots():
        kept.setdefault(snapshot["hostname"], []).append(snapshot)
    tenants = pt.load_tenants()
    now, late = datetime.datetime.now(datetime.timezone.utc), False
    for name in sorted({*kept, *tenants}):
        if name not in kept:
            log(f"{name}: NO BACKUP YET. Run: {ME} --run {name}")
            late = True
            continue
        newest = when(kept[name][-1])
        note = ""
        if name not in tenants:
            note = f" No longer on this server. To delete its backups: {ME} --forget {name} --confirm"
        elif now - newest > datetime.timedelta(hours=STALE_HOURS):
            note, late = " THAT'S TOO OLD. See the log.", True
        log(f"{name}: {len(kept[name])} backup{'s' if len(kept[name]) != 1 else ''}, "
            f"the newest from {newest:%Y-%m-%d %H:%M} UTC.{note}")
        for snapshot in kept[name]:
            log(f"  {snapshot['id'][:8]}  {when(snapshot):%Y-%m-%d %H:%M}  {', '.join(snapshot.get('tags') or [])}")
    if not kept and not tenants:
        log("No clients and no backups yet.")
    copied = BACKUPS / "copied-elsewhere"
    if not elsewhere():
        log(f"Elsewhere: nowhere yet. If this server is lost, so are the backups ({ME} --setup).")
    elif not copied.exists():
        log("Elsewhere: nothing copied yet.")
        late = True
    else:
        last = datetime.datetime.fromisoformat(copied.read_text(encoding="utf-8"))
        old = now - last > datetime.timedelta(hours=STALE_HOURS)
        late = late or old
        log(f"Elsewhere: last copied {last:%Y-%m-%d %H:%M} UTC.{' THAT IS TOO OLD. See the log.' if old else ''}")
    return 1 if late else 0


# ── Getting one back ────────────────────────────────────────────────────


def find(customer: str, wanted: str = "") -> tuple[str, dict]:
    """(which repository, the backup): the newest, or the one asked for."""
    for repo in ("/repo", elsewhere()):
        found = snapshots(customer, repo) if repo else []
        if wanted:
            found = [s for s in found if s["id"].startswith(wanted)]
            if len(found) > 1:
                raise ProvisionError(f"More than one backup starts with '{wanted}'. Give more of it.")
        if found:
            return repo, found[-1]
    raise ProvisionError(f"There's no backup {wanted + ' ' if wanted else ''}of '{customer}'. "
                         f"{ME} --list shows what there is.")


def parts_in(repo: str, snapshot: dict) -> list[str]:
    """Which of a client's parts are in a backup."""
    listed = must(restic("-r", repo, "ls", "--json", snapshot["id"], "/data", online=repo != "/repo", timeout=900),
                  "The backup couldn't be read")
    paths = [json.loads(line).get("path", "") for line in listed.splitlines() if line.startswith("{")]
    parts = [p.rsplit("/", 1)[1] for p in paths if re.fullmatch(r"/data/[a-z-]+", p)]
    if "tenant" not in parts:
        raise ProvisionError("That backup doesn't have the client's own folder in it.")
    return parts


def restore(customer: str, wanted: str, confirm: bool) -> int:
    need_setup()
    with only_one():
        repo, snapshot = find(customer, wanted)
        base = pt.tenant_dir(customer)
        there = base.exists() or bool(states(containers(customer)))
        made = f"{when(snapshot):%Y-%m-%d %H:%M} UTC"
        if there and not confirm:
            log(f"This puts {customer}'s FreeHand back as it was on {made}.")
            log("Everything since then goes. What's there now is backed up first.")
            log("If that's what you want, run it again with --confirm.")
            return 1
        parts = parts_in(repo, snapshot)
        if there:
            log("Backing up what's there now, first...")
            log(f"  Kept as {back_up(customer, BEFORE_RESTORE)[:8]}. To undo this, restore that one.")
            pt.stop_containers(customer)
            left = [n for n, state in states(containers(customer)).items() if state != "exited"]
            if left:
                raise ProvisionError(f"These wouldn't stop, so nothing was changed: {', '.join(left)}")
        base.mkdir(parents=True, exist_ok=True)
        mounts = [f"{base.as_posix()}:/data/tenant"]
        mounts += [f"{volume}:/data/{part}" for part, volume in volumes(customer).items() if part in parts]
        only = [word for part in parts for word in ("--include", f"/{part}")]
        log(f"Putting back the backup from {made}...")
        must(restic("-r", repo, "restore", f"{snapshot['id']}:/data", "--target", "/data", "--delete", *only,
                    mounts=tuple(mounts), online=repo != "/repo"),
             "It wasn't all put back, so it wasn't started. Run this again")
    key = pt.BACKUP_ROOT / customer
    key.mkdir(parents=True, exist_ok=True)
    pt.write_secret_file(key / "encryption.key", (base / "vault" / "encryption.key").read_text(encoding="utf-8"))

    meta = pt.load_tenants()[customer]
    if not pt.start_tenant(customer, meta["freehand_port"] or 0):
        return 1
    host = meta["hostname"].split("://", 1)[-1].strip("/")
    if host and not (pt.CADDY_DIR / "sites" / f"{host}.site").exists():
        log("Its address isn't on this server yet. Point its two DNS records here, then run:")
        log(f"  python3 scripts/provision_tenant.py --open-front-door {customer}")
    log(f"{customer}'s FreeHand is back as it was on {made}.")
    if not there:
        log("If they used WhatsApp, they need to link it again.")
    return 0


# Runs in FreeHand's own image, on a copy, with no network.
LOOK = r"""
import pathlib, sqlite3, sys
root, bad, seen = pathlib.Path("/data"), [], 0
if not (root / "tenant/vault/encryption.key").read_text().strip(): bad.append("the key is empty")
for f in sorted(root.rglob("*")):
    if "projects" in f.relative_to(root).parts[:1] or f.is_symlink() or not f.is_file(): continue
    with open(f, "rb") as h:
        if h.read(16) != b"SQLite format 3\0": continue
    seen += 1
    try:
        said = sqlite3.connect(f).execute("pragma integrity_check").fetchone()[0]
    except sqlite3.Error as e:
        said = str(e)
    if said != "ok": bad.append(f"{f.relative_to(root)}: {said}")
if (root / "hindsight-data").exists() and not list(root.glob("hindsight-data/instances/**/global/pg_control")):
    bad.append("the memory database is missing")
print("\n".join(bad) or f"{seen} databases are sound")
sys.exit(bool(bad))
"""


def test_restore(customer: str) -> int:
    """Get the newest backup out for real, into a volume of its own, and
    look at it. The client's FreeHand isn't touched."""
    need_setup()
    volume = f"freehand-restore-test-{secrets.token_hex(4)}"
    with only_one():
        repo, snapshot = find(customer)
        if elsewhere():
            repo = elsewhere()      # the copy that has to work if the server is lost
            snapshot = (snapshots(customer, repo) or [None])[-1]
            if snapshot is None:
                raise ProvisionError(f"There's no backup of '{customer}' elsewhere yet.")
        try:
            must(restic("-r", repo, "restore", f"{snapshot['id']}:/data", "--target", "/data", "--verify",
                        mounts=(f"{volume}:/data",), online=repo != "/repo"), "The backup couldn't be got out")
            app = docker("container", "inspect", "-f", "{{.Config.Image}}", containers(customer)[0])
            image = app.stdout.strip() if app.returncode == 0 else pt.FREEHAND_IMAGE.split(":$")[0] + ":latest"
            looked = docker("run", "--rm", "--network", "none", "--user", "0", "--entrypoint", "python",
                            "-v", f"{volume}:/data", image, "-I", "-c", LOOK, timeout=1800)
        finally:
            docker("volume", "rm", "-f", volume)
    if looked.returncode != 0:
        raise ProvisionError(f"The backup came out, but isn't right:\n{(looked.stdout + looked.stderr).strip()[-800:]}")
    log(f"The backup of {customer} from {when(snapshot):%Y-%m-%d %H:%M} UTC works "
        f"({'the copy elsewhere' if repo != '/repo' else 'the copy on this server'}): {looked.stdout.strip()}.")
    return 0


def forget(customer: str, confirm: bool) -> int:
    """Delete a client who has left from the backups, everywhere."""
    need_setup()
    if pt.tenant_dir(customer).exists():
        raise ProvisionError(f"{customer}'s FreeHand is still on this server, so its backups are kept. First run:\n"
                             f"  python3 scripts/provision_tenant.py --destroy {customer} --confirm")
    if not confirm:
        log(f"This deletes every backup of {customer}, here and elsewhere, and the copy of their key.")
        log("Nobody can get them back afterwards. If that's what you want, run it again with --confirm.")
        return 1
    with only_one():
        for repo in ("/repo", elsewhere()):
            if not repo:
                continue
            online = repo != "/repo"
            found = json.loads(must(restic("-r", repo, "snapshots", "--json", "--host", customer, online=online),
                                    "The backups couldn't be read") or "[]") or []
            if found:
                must(restic("-r", repo, "forget", "--prune", *(s["id"] for s in found), online=online),
                     "They weren't all deleted. Run this again")
            log(f"{'Elsewhere' if online else 'On this server'}: {len(found)} deleted.")
    key = pt.BACKUP_ROOT / customer
    if key.exists():
        shutil.rmtree(key)
        log("The copy of their key is deleted.")
    safe = pt.container_suffix(customer)
    if pt.caddy_running():
        docker("exec", pt.CADDY_CONTAINER, "sh", "-c",
               f"rm -f /var/log/caddy/{safe}.log /var/log/caddy/{safe}-[0-9]*.log* "
               f"/var/log/caddy/{safe}-connect.log /var/log/caddy/{safe}-connect-[0-9]*.log*")
        log("Their visit logs are deleted.")
    return 0


# ── Setting it up ───────────────────────────────────────────────────────


def setup() -> int:
    """Once per server. Safe to run again: the password stays the same,
    because without it every earlier backup would be lost."""
    import getpass

    kept = read_env(KEYS_FILE)
    password = kept.get("RESTIC_PASSWORD") or secrets.token_urlsafe(32)
    log("Every client's FreeHand is backed up on this server each night. That helps")
    log("if something is deleted or goes wrong, but not if the server itself is lost.")
    log("So give it a place elsewhere too: a storage bucket from any company that")
    log("offers \"S3-compatible\" storage, not the company this server is from.\n")
    now = kept.get("FREEHAND_BACKUP_ELSEWHERE", "")
    if now:
        log(f"At the moment: {now}")
    host = input(f"The storage's web address, or endpoint (Enter {'to leave it as it is' if now else 'for none yet'}): ")
    host = re.sub(r"^https?://", "", host.strip()).strip("/")
    settings = {"RESTIC_PASSWORD": password, "RESTIC_FROM_PASSWORD": password}
    if host:
        bucket = input("The bucket's name: ").strip().strip("/")
        key_id = input("The key ID: ").strip()
        key = getpass.getpass("The secret key (nothing shows while you type): ").strip()
        if not re.fullmatch(r"[A-Za-z0-9.:-]+", host) or not re.fullmatch(r"[A-Za-z0-9._/-]+", bucket):
            raise ProvisionError("That isn't a web address and a bucket's name. Nothing was changed.")
        if not key_id or not key or any(c.isspace() for c in key_id + key):
            raise ProvisionError("The key ID and the secret key are both needed. Nothing was changed.")
        settings.update({"FREEHAND_BACKUP_ELSEWHERE": f"s3:https://{host}/{bucket}",
                         "AWS_ACCESS_KEY_ID": key_id, "AWS_SECRET_ACCESS_KEY": key})
    else:
        settings.update({k: kept[k] for k in ("FREEHAND_BACKUP_ELSEWHERE", "AWS_ACCESS_KEY_ID",
                                              "AWS_SECRET_ACCESS_KEY") if k in kept})
    was = kept.get("FREEHAND_BACKUP_TELL", "")
    to = input(f"Email address to tell when a backup fails (Enter for {was or 'none'}): ").strip() or was
    if to and not pt.mail_out().is_address(to):
        raise ProvisionError(f"'{to}' isn't a full email address. Nothing was changed.")
    if to:
        settings["FREEHAND_BACKUP_TELL"] = to

    repo = BACKUPS / "repo"
    if (repo / "config").exists() and not kept:
        raise ProvisionError(f"There are backups in {repo}, but their password isn't in {KEYS_FILE}.\n"
                             "Put your own copy of that file back first. Nothing was changed.")
    repo.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(BACKUPS, 0o700)
    coming = KEYS_FILE.with_name(KEYS_FILE.name + ".new")
    pt.write_secret_file(coming, "# FreeHand's backups can't be opened without this file. Keep a copy somewhere safe,\n"
                                 "# away from this server, and show it to nobody.\n"
                                 + "".join(f"{k}={v}\n" for k, v in settings.items()))
    try:
        log("\nGetting ready (the first time, this downloads restic, which makes the backups)...")
        if not (repo / "config").exists():
            must(restic("-r", "/repo", "init", keys=coming), "The backups couldn't be set up")
        place = settings.get("FREEHAND_BACKUP_ELSEWHERE", "")
        if place:
            looked = restic("-r", place, "cat", "config", online=True, keys=coming, timeout=300)
            if looked.returncode == 10:     # nothing there yet
                must(restic("-r", place, "init", "--from-repo", "/repo", "--copy-chunker-params",
                            online=True, keys=coming, timeout=300), "The place elsewhere couldn't be set up")
            else:
                must(looked, "The place elsewhere didn't work, so your settings were left as they were")
    except BaseException:
        coming.unlink(missing_ok=True)
        # Made just now with a password that wasn't kept, and empty.
        if not kept and (repo / "config").exists():
            repo.rename(BACKUPS / f"unused-{secrets.token_hex(4)}")
        raise
    os.replace(coming, KEYS_FILE)
    log("Ready." + ("" if place else " There's no place elsewhere yet, so run this again when you have one."))
    every_night()
    log("\nIMPORTANT: copy this file off the server, somewhere safe:")
    log(f"  {KEYS_FILE}")
    log("Without it nobody can open the backups, not even you.")
    log(f"\nTo make the first backup now:\n  {ME} --run all")
    return 0


def every_night() -> None:
    """Run it each night from this user's crontab. Once, however often the
    set-up is run, and nothing else in the crontab changes."""
    script = shlex.quote(str(Path(__file__).resolve()))
    line = (f"17 1 * * * {shlex.quote(sys.executable)} {script} --run all "
            f">> {shlex.quote(str(BACKUPS / 'backup.log'))} 2>&1 {CRON_MARK}")
    by_hand = f"Add this line yourself, with 'crontab -e':\n  {line}"
    if "%" in line or not shutil.which("crontab"):
        log(f"The nightly backup couldn't be switched on. {by_hand}")
        return
    now = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False)
    if now.returncode != 0 and "no crontab" not in now.stderr.lower():
        log(f"The nightly backup couldn't be switched on: {now.stderr.strip()}\n{by_hand}")
        return
    others = [x for x in (now.stdout if now.returncode == 0 else "").splitlines() if CRON_MARK not in x]
    done = subprocess.run(["crontab", "-"], input="\n".join([*others, line]) + "\n",
                          capture_output=True, text=True, check=False)
    log("It runs every night at 01:17, by the server's clock." if done.returncode == 0
        else f"The nightly backup couldn't be switched on: {done.stderr.strip()}\n{by_hand}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Back up every client's hosted FreeHand, and get it back.")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--setup", action="store_true", help="Once per server: where backups go, and every night")
    what.add_argument("--run", metavar="CUSTOMER", help='Back up one client now, or "all"')
    what.add_argument("--list", action="store_true", help="What's backed up, and whether any of it is late")
    what.add_argument("--test-restore", metavar="CUSTOMER", help="Try the newest backup out; changes nothing")
    what.add_argument("--restore", metavar="CUSTOMER", help="Put a client's FreeHand back")
    what.add_argument("--forget", metavar="CUSTOMER", help="Delete a client who has left from every backup")
    parser.add_argument("--backup", default="", metavar="ID", help="With --restore: which one (default the newest)")
    parser.add_argument("--confirm", action="store_true", help="Needed to replace or delete anything")
    args = parser.parse_args()
    # Told to stop, it still un-pauses the client it's busy with.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, lambda *_: sys.exit(1))
    try:
        if args.setup:
            return setup()
        if args.run:
            return run(args.run)
        if args.list:
            return list_backups()
        if args.test_restore:
            return test_restore(pt.normalise_customer(args.test_restore))
        if args.restore:
            return restore(pt.normalise_customer(args.restore), args.backup, args.confirm)
        return forget(pt.normalise_customer(args.forget), args.confirm)
    except (ProvisionError, subprocess.TimeoutExpired) as exc:
        log(f"ERROR: {exc}")
        return 2
    except (EOFError, KeyboardInterrupt):
        log("\nStopped.")
        return 2


if __name__ == "__main__":
    sys.exit(main())
