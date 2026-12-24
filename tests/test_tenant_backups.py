"""scripts/tenant_backups.py: every client's daily backup, and getting it back.

Nothing here starts a container: Docker is a stand-in that remembers what
it was asked, which containers are paused, and which backups there are.
"""

import json
import os
import subprocess
import types
from datetime import datetime, timedelta, timezone

import pytest

from scripts import tenant_backups as tb

pt = tb.pt


class Docker:
    """Enough of Docker, and of restic inside it."""

    def __init__(self):
        self.asked, self.events = [], []
        self.state = {}
        self.missing_volumes = set()
        self.kept = {"/repo": []}       # repository: its backups
        self.fails = {}                 # restic command: (code, what it says)
        self.parts = ["tenant", "oc-data", "hindsight-data", "projects", "workbench-key"]
        self.wont_unpause = 0
        self.left_over = []
        self.looked = (0, "3 databases are sound")

    def __call__(self, *args, timeout=60):
        self.asked.append(args)
        code, out, err = getattr(self, "do_" + args[0])(args)
        return subprocess.CompletedProcess(args, code, out, err)

    def do_inspect(self, args):
        """Without saying what kind, a volume of that name answers too."""
        if args[-1] not in self.state and "-whatsapp-" in args[-1]:
            return 1, "", 'template parsing error: map has no entry for key "State"'
        return self.do_container(("container", *args))

    def do_container(self, args):
        name = args[-1]
        if name not in self.state:
            return 1, "", f"Error response from daemon: No such container: {name}"
        return 0, "freehand:test" if "Image" in args[3] else self.state[name], ""

    def do_pause(self, args):
        self.state[args[1]] = "paused"
        self.events.append(f"pause {args[1]}")
        return 0, "", ""

    def do_unpause(self, args):
        if self.wont_unpause:
            self.wont_unpause -= 1
            return 1, "", "busy"
        self.state[args[1]] = "running"
        self.events.append(f"unpause {args[1]}")
        return 0, "", ""

    def do_volume(self, args):
        return (1 if args[-1] in self.missing_volumes else 0), "", ""

    def do_ps(self, args):
        return 0, "\n".join(self.left_over), ""

    def do_rm(self, args):
        return 0, "", ""

    def do_exec(self, args):
        return 0, "", ""

    def do_run(self, args):
        if tb.RESTIC_IMAGE not in args:
            return self.looked[0], self.looked[1], ""
        args = args[args.index(tb.RESTIC_IMAGE) + 1:]
        repo, command = args[1], args[2]
        tag = args[args.index("--tag") + 1] if "--tag" in args else ""
        self.events.append(f"{command} {tag}".strip() + ("" if repo == "/repo" else " elsewhere"))
        fails = self.fails.get(f"{command} {tag}".strip()) or self.fails.get(command)
        if fails:
            return fails[0], "", fails[1]
        kept = self.kept.setdefault(repo, [])
        if command == "backup":
            kept.append(backup(args[args.index("--host") + 1], tag))
            return 0, json.dumps({"message_type": "summary", "snapshot_id": kept[-1]["id"]}), ""
        if command == "snapshots":
            who = args[args.index("--host") + 1] if "--host" in args else None
            return 0, json.dumps([s for s in kept if who in (None, s["hostname"])]), ""
        if command == "forget":
            kept[:] = [s for s in kept if s["id"] not in args]
        if command == "copy":
            kept[:] = list(self.kept["/repo"])
        if command == "ls":
            return 0, "\n".join(json.dumps({"path": p}) for p in
                                ["/data", *(f"/data/{x}" for x in self.parts), "/data/tenant/vault"]), ""
        return 0, "", ""

    def restics(self, command):
        """The whole docker command, each time restic was asked for this."""
        return [a for a in self.asked if tb.RESTIC_IMAGE in a and a[a.index(tb.RESTIC_IMAGE) + 3] == command]


COUNT = iter(range(1, 10_000))


def backup(who, tag="daily", hours_ago=0.0):
    at = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return {"id": f"{next(COUNT):08x}" + "f" * 56, "hostname": who, "tags": [tag],
            "time": at.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")}


ALL = [f"freehand-{p}-acme" for p in ("app", "whatsapp", "workbench", "oc", "hindsight")]


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A server with one client, and backups set up."""
    fake = Docker()
    for module, name, value in (
        (pt, "TENANTS_ROOT", tmp_path / "tenants"), (pt, "BACKUP_ROOT", tmp_path / "keys"),
        (pt, "MAIL_FILE", tmp_path / "mail.env"), (pt, "CADDY_DIR", tmp_path / "caddy"),
        (pt, "caddy_running", lambda: False),
        (tb, "BACKUPS", tmp_path / "backups"), (tb, "KEYS_FILE", tmp_path / "backup.env"), (tb, "docker", fake),
    ):
        monkeypatch.setattr(module, name, value)
    printed = []
    monkeypatch.setattr(tb, "log", printed.append)
    monkeypatch.setattr(pt, "log", lambda msg: None)
    monkeypatch.setattr(tb.time, "sleep", lambda s: None)
    monkeypatch.setattr(pt, "port_in_use", lambda port: False)
    pt.provision("acme", "acme.example.com", 8100, False)
    fake.state = dict.fromkeys(ALL, "running")
    (tmp_path / "backups" / "repo").mkdir(parents=True)
    (tmp_path / "backups" / "repo" / "config").write_text("x")
    keys = {"RESTIC_PASSWORD": "pw", "RESTIC_FROM_PASSWORD": "pw"}

    def write_keys(**more):
        tb.KEYS_FILE.write_text("".join(f"{k}={v}\n" for k, v in {**keys, **more}.items()), encoding="utf-8")

    write_keys()
    return types.SimpleNamespace(docker=fake, printed=printed, said=lambda: "\n".join(printed), keys=write_keys,
                                 base=tmp_path / "tenants" / "acme", tmp=tmp_path)


PLACE = "s3:https://s3.example.com/bucket"


def test_a_volume_with_a_containers_name_is_not_taken_for_it(box):
    # freehand-whatsapp-acme is both. The real Docker, once the container
    # was gone, answered about the volume, and the restore stopped there.
    box.docker.state.clear()
    assert tb.states(ALL) == {}


def test_what_a_cut_off_run_left_behind_is_cleared_first(box):
    box.docker.left_over = ["abc123"]
    assert tb.run("all") == 0
    asked = box.docker.asked
    unlock = box.docker.restics("unlock")[0]
    assert "--remove-all" in unlock
    assert asked.index(("rm", "-f", "abc123")) < asked.index(unlock) < asked.index(box.docker.restics("backup")[0])


# ── Making one ──────────────────────────────────────────────────────────


def test_it_is_paused_only_for_the_second_pass_and_everything_carries_on(box):
    assert tb.run("all") == 0
    assert box.docker.events[:15] == [
        "unlock", "backup first-pass", *(f"pause {n}" for n in ALL), "backup daily",
        *(f"unpause {n}" for n in ALL), "forget", "forget"][:15]
    assert set(box.docker.state.values()) == {"running"}
    assert [s["tags"] for s in box.docker.kept["/repo"]] == [["daily"]]


def test_everything_of_the_clients_is_in_it_except_whatsapp(box):
    tb.run("acme")
    for asked in box.docker.restics("backup"):
        line = " ".join(asked)
        assert f"{box.base.as_posix()}:/data/tenant:ro" in line
        for volume in ("oc-data", "hindsight-data", "projects", "workbench-key"):
            assert f"freehand-{volume}-acme:/data/{volume}:ro" in line
        assert "freehand-whatsapp-acme" not in line
        assert "--network none" in line and "pw" not in asked


def test_every_volume_a_client_has_is_backed_up_or_left_out_on_purpose(box):
    """A new volume in build_compose() has to be thought about here too."""
    import re
    made = set(re.findall(r"^    name: (freehand-\S+-acme|freehand-whatsapp-acme)$",
                          (box.base / "compose.yml").read_text(encoding="utf-8"), re.MULTILINE))
    assert made == {*tb.volumes("acme").values(), "freehand-whatsapp-acme"}
    names = set(re.findall(r"container_name: (\S+)", (box.base / "compose.yml").read_text(encoding="utf-8")))
    assert names - {"freehand-workbench-gate-acme"} == set(ALL)      # the gate keeps nothing


@pytest.mark.parametrize("fails", [(1, "disk full"), (3, "couldn't read one")])
def test_a_backup_that_isnt_whole_is_a_failure_and_nothing_stays_paused(box, fails):
    box.docker.fails["backup daily"] = fails
    assert tb.run("all") == 1
    assert set(box.docker.state.values()) == {"running"}
    assert fails[1] in box.said()


def test_files_changing_in_the_first_pass_are_expected(box):
    real = box.docker.do_run

    def changing(args):
        code, out, err = real(args)
        return (3 if tb.FIRST_PASS in args else code), out, err

    box.docker.do_run = changing
    assert tb.run("all") == 0


def test_only_what_was_running_is_paused(box):
    box.docker.state["freehand-whatsapp-acme"] = "exited"
    tb.run("acme")
    assert "pause freehand-whatsapp-acme" not in box.docker.events
    assert box.docker.state["freehand-whatsapp-acme"] == "exited"


def test_one_left_paused_by_a_run_that_was_cut_off_carries_on_first(box):
    box.docker.state["freehand-app-acme"] = "paused"
    tb.run("acme")
    assert box.docker.events.index("unpause freehand-app-acme") < box.docker.events.index("backup first-pass")


def test_unpausing_is_tried_again_and_if_it_never_works_it_says_what_to_do(box):
    box.docker.wont_unpause = 3
    assert tb.run("acme") == 0
    box.docker.wont_unpause = 10_000
    assert tb.run("acme") == 1
    assert "docker unpause freehand-app-acme" in box.said()


def test_a_missing_volume_or_vault_isnt_backed_up_as_if_it_were_empty(box):
    box.docker.missing_volumes = {"freehand-hindsight-data-acme"}
    assert tb.run("all") == 1 and "freehand-hindsight-data-acme is missing" in box.said()
    box.docker.missing_volumes = set()
    (box.base / "vault" / "encryption.key").unlink()
    assert tb.run("all") == 1 and "no vault with a key" in box.said()
    assert box.docker.restics("backup") == []


def test_one_client_failing_doesnt_stop_the_others(box):
    pt.provision("beta", "beta.example.com", 8200, False)
    (box.base / "vault" / "encryption.key").unlink()
    assert tb.run("all") == 1
    assert [s["hostname"] for s in box.docker.kept["/repo"]] == ["beta"]


def test_what_is_kept_is_about_a_month(box):
    tb.run("all")
    tidy = box.docker.restics("forget")[-1]
    assert " ".join(tidy).endswith("--group-by host --keep-within 3d --keep-daily 7 --keep-weekly 4 --prune")


# ── Elsewhere ───────────────────────────────────────────────────────────


def test_with_nowhere_else_it_says_so_every_time(box):
    tb.run("all")
    assert "the only copy is on this server" in box.said()


def test_when_the_place_elsewhere_cannot_be_reached_it_is_tried_once(box):
    # restic keeps trying for 15 minutes each time it's asked.
    box.keys(FREEHAND_BACKUP_ELSEWHERE=PLACE)
    box.docker.fails["unlock"] = (1, "connection refused")
    assert tb.run("all") == 1
    assert [e for e in box.docker.events if e.endswith(" elsewhere")] == ["unlock elsewhere"]
    assert len(box.docker.kept["/repo"]) == 1       # and the one here is kept
    assert "nothing was copied there" in box.said() and "connection refused" in box.said()


def test_it_is_copied_elsewhere_after_everything_carries_on(box):
    box.keys(FREEHAND_BACKUP_ELSEWHERE=PLACE)
    assert tb.run("all") == 0
    assert box.docker.kept[PLACE] == box.docker.kept["/repo"]
    assert box.docker.events.index("copy elsewhere") > box.docker.events.index("unpause freehand-hindsight-acme")
    assert "none" not in box.docker.restics("copy")[0]      # it needs the internet
    assert tb.list_backups() == 0


def test_a_damaged_backup_isnt_copied_over_the_good_ones(box):
    box.keys(FREEHAND_BACKUP_ELSEWHERE=PLACE)
    box.docker.fails["check"] = (1, "pack is damaged")
    assert tb.run("all") == 1
    assert box.docker.restics("copy") == []


def test_when_it_fails_whoever_runs_the_server_gets_an_email(box, monkeypatch):
    box.keys(FREEHAND_BACKUP_TELL="tracy@example.com")
    pt.MAIL_FILE.write_text(pt.build_mail_env({"FREEHAND_MAIL_HOST": "smtp.example.com",
                                               "FREEHAND_MAIL_PASSWORD": 'a$b "c" \\d'}), encoding="utf-8")
    sent = []
    monkeypatch.setattr(pt, "mail_out", lambda: types.SimpleNamespace(
        send=lambda *a: sent.append((*a, os.environ["FREEHAND_MAIL_PASSWORD"])) or True))
    monkeypatch.setenv("FREEHAND_MAIL_HOST", "")
    monkeypatch.setenv("FREEHAND_MAIL_PASSWORD", "")
    assert tb.run("all") == 0 and sent == []
    box.docker.fails["backup"] = (1, "disk full")
    assert tb.run("all") == 1
    [(to, subject, body, password)] = sent
    assert to == "tracy@example.com" and "failed" in subject and "acme" in body and "disk full" in body
    assert password == 'a$b "c" \\d'


# ── What there is ───────────────────────────────────────────────────────


def test_the_list_says_whats_late_missing_or_from_a_client_who_left(box):
    assert tb.list_backups() == 1 and "acme: NO BACKUP YET" in box.said()
    box.docker.kept["/repo"] = [backup("acme", hours_ago=50), backup("gone")]
    assert tb.list_backups() == 1
    assert "THAT'S TOO OLD" in box.said() and "--forget gone --confirm" in box.said()
    box.docker.kept["/repo"].append(backup("acme"))
    assert tb.list_backups() == 0


@pytest.mark.parametrize("text", ["2026-12-23T01:17:00Z", "2026-12-23T03:17:00.5+02:00",
                                  "2026-12-23T01:17:00.123456789Z"])
def test_restics_times_are_understood(text):
    assert tb.when({"time": text}).strftime("%Y-%m-%d %H:%M %z") == "2026-12-23 01:17 +0000"


# ── Getting it back ─────────────────────────────────────────────────────


@pytest.fixture
def back(box, monkeypatch):
    def stop(customer):
        box.docker.events.append("stop")
        box.docker.state.clear()

    monkeypatch.setattr(pt, "stop_containers", stop)
    monkeypatch.setattr(pt, "start_tenant", lambda c, port: box.docker.events.append(f"start {port}") or True)
    box.docker.kept["/repo"] = [backup("acme", hours_ago=30), backup("acme", hours_ago=6)]
    return box


def test_putting_it_back_asks_first_and_changes_nothing(back):
    assert tb.restore("acme", "", False) == 1
    assert "backed up first" in back.said() and "--confirm" in back.said()
    assert back.docker.events == ["unlock", "snapshots"]


def test_putting_it_back_keeps_whats_there_then_restores_the_newest(back):
    newest = back.docker.kept["/repo"][-1]["id"]
    assert tb.restore("acme", "", True) == 0
    events = back.docker.events
    assert events.index("backup before-restore") < events.index("stop") < events.index("restore") < events.index(
        "start 8100")
    [asked] = back.docker.restics("restore")
    line = " ".join(asked)
    assert f"{newest}:/data --target /data --delete" in line and "--include /tenant" in line
    assert "freehand-hindsight-data-acme:/data/hindsight-data " in line and "whatsapp" not in line
    assert (pt.BACKUP_ROOT / "acme" / "encryption.key").exists()


def test_an_older_one_can_be_asked_for(back):
    older = back.docker.kept["/repo"][0]["id"]
    tb.restore("acme", older[:8], True)
    assert f"{older}:/data" in " ".join(back.docker.restics("restore")[0])
    with pytest.raises(tb.ProvisionError, match="no backup zzz of 'acme'"):
        tb.restore("acme", "zzz", True)


def test_a_part_that_wasnt_in_the_backup_isnt_emptied(back):
    back.docker.parts = ["tenant", "oc-data"]
    tb.restore("acme", "", True)
    line = " ".join(back.docker.restics("restore")[0])
    assert "hindsight" not in line and "projects" not in line


def test_if_whats_there_cant_be_backed_up_or_stopped_nothing_changes(back, monkeypatch):
    back.docker.fails["backup before-restore"] = (1, "disk full")
    with pytest.raises(tb.ProvisionError, match="disk full"):
        tb.restore("acme", "", True)
    back.docker.fails.clear()
    monkeypatch.setattr(pt, "stop_containers", lambda customer: None)
    with pytest.raises(tb.ProvisionError, match="nothing was changed"):
        tb.restore("acme", "", True)
    assert back.docker.restics("restore") == [] and "start 8100" not in back.docker.events


def test_one_that_didnt_all_come_back_isnt_started(back):
    back.docker.fails["restore"] = (1, "cut off")
    with pytest.raises(tb.ProvisionError, match="Run this again"):
        tb.restore("acme", "", True)
    assert "start 8100" not in back.docker.events


def test_on_a_new_server_it_comes_from_elsewhere(back, monkeypatch):
    back.keys(FREEHAND_BACKUP_ELSEWHERE=PLACE)
    back.docker.kept = {"/repo": [], PLACE: back.docker.kept["/repo"]}
    back.docker.state.clear()
    kept_folder = back.tmp / "from-the-backup"
    back.base.rename(kept_folder)
    real = back.docker.do_run

    def bring(args):
        if "restore" in args:
            back.base.rmdir()
            kept_folder.rename(back.base)
        return real(args)

    back.docker.do_run = bring
    assert tb.restore("acme", "", False) == 0       # nothing there to replace
    assert "restore elsewhere" in back.docker.events and "stop" not in back.docker.events
    assert "--open-front-door acme" in back.said() and "link it again" in back.said()


def test_trying_one_out_touches_nothing_and_cleans_up(back):
    before = dict(back.docker.state)
    assert tb.test_restore("acme") == 0
    assert "3 databases are sound" in back.said() and back.docker.state == before
    line = " ".join(back.docker.restics("restore")[0])
    assert "freehand-restore-test-" in line and "-acme:" not in line and back.base.as_posix() not in line
    assert back.docker.asked[-1][:3] == ("volume", "rm", "-f")
    back.docker.looked = (1, "tenant/vault/agent.db: malformed")
    with pytest.raises(tb.ProvisionError, match="malformed"):
        tb.test_restore("acme")
    assert back.docker.asked[-1][:3] == ("volume", "rm", "-f")


def test_looking_at_a_backup_finds_a_broken_database(tmp_path):
    """The check itself, on real files."""
    import sqlite3
    import sys
    data = tmp_path / "data"
    vault = data / "tenant" / "vault"
    vault.mkdir(parents=True)
    (vault / "encryption.key").write_text("key")
    db = sqlite3.connect(vault / "agent.db")
    db.execute("create table t(x)")
    db.executemany("insert into t values (?)", [("words " * 50,)] * 500)
    db.commit()
    db.close()
    look = tb.LOOK.replace('"/data"', repr(str(data)))
    assert look != tb.LOOK

    def run():
        return subprocess.run([sys.executable, "-I", "-c", look], capture_output=True, text=True, check=False)

    good = run()
    assert good.returncode == 0 and "1 databases are sound" in good.stdout, good.stderr
    with open(vault / "agent.db", "r+b") as f:
        f.seek(8192)
        f.write(b"\xff" * 8192)
    broken = run()
    assert broken.returncode == 1 and "agent.db" in broken.stdout


# ── Deleting a client who has left ──────────────────────────────────────


def test_a_client_who_is_still_here_isnt_forgotten(box):
    with pytest.raises(tb.ProvisionError, match="still on this server"):
        tb.forget("acme", True)


def test_a_client_who_left_goes_from_everywhere_and_nobody_else_does(box):
    box.keys(FREEHAND_BACKUP_ELSEWHERE=PLACE)
    box.docker.kept = {r: [backup("acme"), backup("beta"), backup("acme", tb.FIRST_PASS)] for r in ("/repo", PLACE)}
    pt.shutil.rmtree(box.base)
    assert tb.forget("acme", False) == 1 and box.docker.events == []
    assert (pt.BACKUP_ROOT / "acme").exists()
    assert tb.forget("acme", True) == 0
    for repo in ("/repo", PLACE):
        assert [s["hostname"] for s in box.docker.kept[repo]] == ["beta"]
    assert not (pt.BACKUP_ROOT / "acme").exists()


# ── Setting it up ───────────────────────────────────────────────────────


@pytest.fixture
def new(box, monkeypatch):
    tb.KEYS_FILE.unlink()
    (tb.BACKUPS / "repo" / "config").unlink()
    box.answers = ["https://s3.example.com/", "bucket", "id123", "tracy@example.com"]
    monkeypatch.setattr("builtins.input", lambda prompt="": box.answers.pop(0))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "s3cret")
    box.nights = []
    monkeypatch.setattr(tb, "every_night", lambda: box.nights.append(1))
    return box


def test_setting_up_makes_both_places_and_never_shows_a_secret(new):
    new.docker.fails["cat"] = (10, "repository does not exist")
    assert tb.setup() == 0
    keys = tb.read_env(tb.KEYS_FILE)
    assert keys["FREEHAND_BACKUP_ELSEWHERE"] == PLACE and keys["AWS_SECRET_ACCESS_KEY"] == "s3cret"
    assert len(keys["RESTIC_PASSWORD"]) > 40 and keys["RESTIC_PASSWORD"] == keys["RESTIC_FROM_PASSWORD"]
    assert new.docker.events == ["init", "cat elsewhere", "init elsewhere"] and new.nights == [1]
    asked = " ".join(" ".join(a) for a in new.docker.asked)
    for secret in ("s3cret", keys["RESTIC_PASSWORD"]):
        assert secret not in asked and secret not in new.said()
    if os.name != "nt":
        assert tb.KEYS_FILE.stat().st_mode & 0o777 == 0o600


def test_setting_up_again_keeps_the_password_and_whats_there(new):
    new.keys(FREEHAND_BACKUP_ELSEWHERE=PLACE, AWS_ACCESS_KEY_ID="id", AWS_SECRET_ACCESS_KEY="k",
             FREEHAND_BACKUP_TELL="tracy@example.com")
    before = tb.read_env(tb.KEYS_FILE)
    new.answers = ["", ""]
    assert tb.setup() == 0
    assert tb.read_env(tb.KEYS_FILE) == before


def test_a_place_that_doesnt_work_changes_nothing(new):
    new.docker.fails["cat"] = (1, "Access Denied")
    with pytest.raises(tb.ProvisionError, match="Access Denied"):
        tb.setup()
    assert not tb.KEYS_FILE.exists() and not list(new.tmp.glob("*.new")) and new.nights == []


def test_backups_without_their_password_arent_set_up_over(new):
    (tb.BACKUPS / "repo" / "config").write_text("x")
    with pytest.raises(tb.ProvisionError, match="their password isn't in"):
        tb.setup()
    assert not tb.KEYS_FILE.exists()


def test_before_setting_up_it_says_what_to_run(new):
    with pytest.raises(tb.ProvisionError, match="--setup"):
        tb.run("all")


def test_every_night_is_added_once_and_the_rest_of_the_crontab_stays(monkeypatch, tmp_path):
    crontab = ["0 5 * * * mine\n"]

    def cron(args, input=None, **kw):
        if args == ["crontab", "-"]:
            crontab[0] = input
        return subprocess.CompletedProcess(args, 0, crontab[0], "")

    monkeypatch.setattr(tb, "subprocess", types.SimpleNamespace(run=cron))
    monkeypatch.setattr(tb.shutil, "which", lambda name: "/usr/bin/crontab")
    monkeypatch.setattr(tb, "log", lambda msg: None)
    tb.every_night()
    tb.every_night()
    first, ours = crontab[0].splitlines()
    assert first == "0 5 * * * mine" and ours.startswith("17 1 * * * ") and "--run all" in ours


def test_a_crontab_that_cant_be_read_is_left_alone(monkeypatch):
    asked, said = [], []

    def cron(args, **kw):
        asked.append(args)
        return subprocess.CompletedProcess(args, 1, "", "permission denied")

    monkeypatch.setattr(tb, "subprocess", types.SimpleNamespace(run=cron))
    monkeypatch.setattr(tb.shutil, "which", lambda name: "/usr/bin/crontab")
    monkeypatch.setattr(tb, "log", said.append)
    tb.every_night()
    assert asked == [["crontab", "-l"]] and "crontab -e" in said[0]
