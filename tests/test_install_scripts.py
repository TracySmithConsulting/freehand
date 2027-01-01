"""The one-line installs (scripts/install.sh for Linux, scripts/install.ps1
for Windows), docs/design/granny-installer.md step 4.

install.sh is run for real on Linux, with a pretend Docker engine and
internet (small scripts on PATH that record what they're asked), so the
test needs no engine, downloads nothing and changes nothing outside a
temporary folder."""
import base64
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SH = ROOT / "scripts" / "install.sh"
PS1 = ROOT / "scripts" / "install.ps1"
SH_TEXT = SH.read_text(encoding="utf-8")
PS1_TEXT = PS1.read_text(encoding="utf-8")
LATEST = "https://github.com/TracySmithConsulting/freehand/releases/latest/download/"

# install.sh runs on Linux, so the tests that run it are only defined there.
RUNS_HERE = sys.platform.startswith("linux") and bool(shutil.which("bash"))


# ── What they are ───────────────────────────────────────────────────────

def test_the_linux_install_uses_the_published_images_not_python():
    assert "pull --quiet" in SH_TEXT and "compose up -d" in SH_TEXT
    assert "pip install" not in SH_TEXT and "venv" not in SH_TEXT
    assert LATEST + "compose.yml" in SH_TEXT


def test_the_linux_install_never_runs_a_downloaded_script():
    # The engine comes from the Linux's own packages, after asking.
    assert "get.docker.com" not in SH_TEXT
    assert "| bash" not in SH_TEXT.split("set -euo pipefail", 1)[1]
    assert 'ask "Install it now?"' in SH_TEXT
    assert "< /dev/tty" in SH_TEXT  # it can ask even through curl | bash


def test_the_linux_install_checks_memory_before_changing_anything():
    body = SH_TEXT.split("set -euo pipefail", 1)[1]
    assert body.index("MemTotal") < body.index("have_engine || install_engine")
    assert "needs at least 2 GB" in SH_TEXT


def test_the_linux_install_has_unix_line_endings():
    assert b"\r\n" not in SH.read_bytes()


def test_the_windows_install_gets_the_freehand_app():
    assert "releases/download/helper-latest/FreeHand.exe" in PS1_TEXT
    assert "Start-Process -FilePath $exe" in PS1_TEXT
    assert "pip install" not in PS1_TEXT and "winget" not in PS1_TEXT


def test_the_windows_install_leaves_the_persons_window_open_and_as_it_was():
    # irm | iex runs in the person's own window: `exit` would close it before
    # they could read a problem, and settings changed outside a function stay.
    code = [line.split("#", 1)[0] for line in PS1_TEXT.splitlines()]
    assert not any(re.search(r"\bexit\b", line) for line in code)
    body = PS1_TEXT[PS1_TEXT.index("function Install-FreeHand {"):]
    assert '$ErrorActionPreference = "Stop"' in body
    assert PS1_TEXT.count("$ErrorActionPreference") == 1
    assert PS1_TEXT.rstrip().endswith("Install-FreeHand")


def test_the_windows_install_works_in_powershell_7_too():
    assert "-Encoding Byte" not in PS1_TEXT  # Windows PowerShell only
    assert "[IO.File]::OpenRead(" in PS1_TEXT


def test_the_windows_install_checks_what_it_downloaded():
    assert "0x4D" in PS1_TEXT and "0x5A" in PS1_TEXT  # a Windows program
    assert "Get-AuthenticodeSignature" in PS1_TEXT


def test_releases_carry_the_install_files_and_the_readme_points_at_them():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "cp scripts/install.sh scripts/install.ps1 install/compose.yml install-files/" in workflow
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"curl -fsSL {LATEST}install.sh | bash" in readme
    assert f"irm {LATEST}install.ps1 | iex" in readme
    assert "freehand.tracysmith.co.za/install" not in readme  # that site doesn't exist yet


# ── Running install.sh ──────────────────────────────────────────────────

PRETEND_DOCKER = r'''
import pathlib, subprocess, sys
here, args = pathlib.Path(sys.argv[1]), sys.argv[2:]
fails = here / "fails"          # a line in here: a command with those words fails
if fails.exists() and any(w and w in " ".join(args) for w in fails.read_text().splitlines()):
    sys.exit("pretend docker: that went wrong")
if args[:2] == ["volume", "inspect"]:
    sys.exit(0 if (here / "volumes" / args[2]).is_dir() else 1)
if args[0] == "compose" and "config" in args:
    print("ghcr.io/oomol-lab/open-connector@sha256:1\nghcr.io/tracysmithconsulting/freehand:latest")
elif args[0] == "compose" and "ps" in args:
    print("0123abc")
elif args[0] == "run":
    mounts, entry, rest = {}, "", args[1:]
    while rest[0].startswith("-"):
        option = rest.pop(0)
        if option in ("-v", "--entrypoint", "--network", "--user"):
            value = rest.pop(0)
            if option == "-v":
                source, inside = value.split(":")[:2]
                mounts[inside] = source if source.startswith("/") else str(here / "volumes" / source)
            elif option == "--entrypoint":
                entry = value
    command = [entry] + rest[1:]
    if entry == "du":
        print("2048\t/from")
        sys.exit(0)
    for inside, source in mounts.items():
        command = [part.replace(inside, source) for part in command]
    sys.exit(subprocess.run(command).returncode)
else:
    print("Container freehand-app Started")
'''


def _pretend(tmp_path, *, docker=True, engine_after="", system="Linux", memory_kb=8000000, os_release='ID=ubuntu\nPRETTY_NAME="Ubuntu 24.04 LTS"\n'):
    """A folder of pretend commands, and the environment to run with them.
    docker=False: a docker that isn't working, so the engine is needed.
    engine_after="works" or "fails": what installing the engine then does."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "log.txt"
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal:       {memory_kb} kB\nMemFree:          100000 kB\n", encoding="utf-8")
    release = tmp_path / "os-release"
    release.write_text(os_release, encoding="utf-8")

    def tool(name, body):
        path = bin_dir / name
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    if docker:
        # Like the real one, it talks: that goes to the install log, not the screen.
        # It copies for real too, for the backups: volumes are folders here.
        (tmp_path / "docker.py").write_text(PRETEND_DOCKER, encoding="utf-8")
        tool("docker", f'echo "docker $*" >> "{log}"\nexec "{sys.executable}" "{tmp_path / "docker.py"}" "{tmp_path}" "$@"\n')
    else:
        tool("docker", "exit 1\n")
    for manager in ("apt-get", "dnf", "sudo", "systemctl", "service"):
        tool(manager, f'echo "{manager} $*" >> "{log}"\nexit 0\n')
    if engine_after:   # sudo runs what it's given, and apt-get talks, as the real ones do
        tool("sudo", '[ "$1" = -n ] && shift\nexec "$@"\n')
        works = bin_dir / "docker.works"
        (tmp_path / "docker.py").write_text(PRETEND_DOCKER, encoding="utf-8")
        tool("docker", f'[ -e "{works}" ] || exit 1\nexec "{sys.executable}" "{tmp_path / "docker.py"}" "{tmp_path}" "$@"\n')
        tool("apt-get", f'echo "Unpacking $*"\n[ "{engine_after}" = fails ] && {{ echo "E: Could not get lock"; exit 100; }}\n'
                        f'[ "$1" = install ] && touch "{works}"\nexit 0\n')
    tool("curl", f'''echo "curl $*" >> "{log}"
out=""
while [ $# -gt 0 ]; do
    if [ "$1" = "-o" ]; then out="$2"; shift; fi
    shift
done
if [ -n "$out" ] && [ "$out" != /dev/null ]; then cp "{ROOT / 'install' / 'compose.yml'}" "$out"; fi
exit 0
''')
    tool("ss", "exit 0\n")
    # Waits between checks are skipped; the one-minute "still going" pause
    # really waits (it's stopped long before), so it doesn't repeat.
    tool("sleep", 'if [ "$1" = 60 ]; then exec /bin/sleep 30 > /dev/null 2>&1; fi\nexit 0\n')
    tool("xdg-open", f'echo "xdg-open $*" >> "{log}"\n')
    tool("uname", f'echo {system}\n')
    home = tmp_path / "freehand"
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    env.update(PATH=f"{bin_dir}{os.pathsep}{env.get('PATH', '')}", FREEHAND_HOME=str(home), HOME=str(tmp_path),
               FREEHAND_MEMINFO=str(meminfo), FREEHAND_OS_RELEASE=str(release))
    return env, home, log


def _run(env):
    return subprocess.run(["bash", str(SH)], env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)


if RUNS_HERE:
    def test_it_sets_up_and_starts_freehand(tmp_path):
        env, home, log = _pretend(tmp_path)
        r = _run(env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "FreeHand is ready: http://localhost:8000" in r.stdout
        assert (home / "compose.yml").read_text(encoding="utf-8") == (ROOT / "install" / "compose.yml").read_text(encoding="utf-8")
        assert (home / "vault").is_dir()
        calls = log.read_text(encoding="utf-8")
        assert "docker compose pull --quiet" in calls and "docker compose up -d" in calls
        assert calls.index("compose pull") < calls.index("compose up -d")
        # Docker's own messages are kept out of the way, in the log.
        assert "Container freehand-app Started" not in r.stdout
        assert not (home / "backups").exists() and "go back with" not in r.stdout  # nothing to back up yet
        assert "Container freehand-app Started" in (home / "install-log.txt").read_text(encoding="utf-8")
        assert "about 10 GB of space" in r.stdout


    def test_its_secrets_are_random_private_and_kept(tmp_path):
        env, home, _ = _pretend(tmp_path)
        assert _run(env).returncode == 0
        env_file = home / ".env"
        first = env_file.read_text(encoding="utf-8")
        values = dict(line.split("=", 1) for line in first.splitlines())
        # The vault's group, for the workbench's key (Dec 2026): not a secret.
        assert values.pop("GID") == str(os.stat(home / "vault").st_gid)
        assert set(values) == {"OC_ADMIN_TOKEN", "OC_RUNTIME_TOKEN", "OC_ENCRYPTION_KEY", "FREEHAND_LLM_PROXY_TOKEN", "BRIDGE_SECRET"}
        for name in ("OC_ADMIN_TOKEN", "OC_RUNTIME_TOKEN", "FREEHAND_LLM_PROXY_TOKEN", "BRIDGE_SECRET"):
            assert len(values[name]) == 64 and int(values[name], 16) >= 0, name
        assert len(base64.b64decode(values["OC_ENCRYPTION_KEY"])) == 32
        assert len(set(values.values())) == 5
        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
        # Running it again (an update) keeps them.
        assert _run(env).returncode == 0
        assert env_file.read_text(encoding="utf-8") == first


    def test_on_a_computer_with_too_little_memory_it_stops_first(tmp_path):
        env, home, log = _pretend(tmp_path, docker=False, memory_kb=510000)  # Oracle's free "Micro"
        r = _run(env)
        assert r.returncode == 1
        assert "about 0.5 GB of memory, and FreeHand needs at least 2 GB" in r.stdout
        assert not home.exists() and not log.exists()  # nothing installed, nothing downloaded


    def test_on_oracle_linux_it_says_where_docker_comes_from(tmp_path):
        env, home, log = _pretend(tmp_path, docker=False, os_release=(
            'NAME="Oracle Linux Server"\nID="ol"\nID_LIKE="fedora"\nPRETTY_NAME="Oracle Linux Server 9.8"\n'))
        env["FREEHAND_YES"] = "1"
        r = _run(env)
        assert r.returncode == 1
        assert "isn't in Oracle Linux Server 9.8's own packages" in r.stdout
        assert "docs.docker.com/engine/install/rhel" in r.stdout
        assert not log.exists()  # no package manager was run


    def test_on_ubuntu_without_docker_it_installs_it_from_ubuntus_packages(tmp_path):
        env, _, log = _pretend(tmp_path, docker=False)
        env["FREEHAND_YES"] = "1"
        r = _run(env)
        # The pretend engine still doesn't work afterwards, so it stops there.
        assert "apt-get install -y docker.io docker-compose-v2" in r.stdout
        assert "apt-get" in log.read_text(encoding="utf-8")


    def test_installing_docker_is_quiet_and_goes_to_the_log(tmp_path):
        """About 900 lines went past a screen reader (30 December 2026)."""
        env, home, _ = _pretend(tmp_path, docker=False, engine_after="works")
        env["FREEHAND_YES"] = "1"
        r = _run(env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "Installing the Docker engine. This can take a few minutes." in r.stdout
        assert "FreeHand is ready" in r.stdout and "Unpacking" not in r.stdout + r.stderr
        kept = (home / "install-log.txt").read_text(encoding="utf-8")
        assert "Unpacking install -y docker.io" in kept and "Container freehand-app Started" in kept


    def test_when_docker_cant_be_installed_it_says_why(tmp_path):
        env, home, _ = _pretend(tmp_path, docker=False, engine_after="fails")
        env["FREEHAND_YES"] = "1"
        r = _run(env)
        assert r.returncode == 1
        assert "E: Could not get lock" in r.stdout and "the Docker engine couldn't be installed" in r.stdout
        assert not (home / "compose.yml").exists()


    def test_it_says_so_plainly_on_a_mac(tmp_path):
        env, home, _ = _pretend(tmp_path, system="Darwin")
        r = _run(env)
        assert r.returncode == 1
        assert "FreeHand for Mac comes later" in r.stdout
        assert not home.exists()


# ── Security pass 2, C6: checking what's downloaded ─────────────────────

def test_releases_publish_fingerprints_and_fill_them_into_install_sh():
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "SHA256SUMS" in release and "attest-build-provenance" in release
    assert "@@COMPOSE_SHA256@@" in release and "@@RELEASE_TAG@@" in release
    sh = SH.read_text(encoding="utf-8")
    assert 'COMPOSE_SHA256="@@COMPOSE_SHA256@@"' in sh and 'RELEASE_TAG="@@RELEASE_TAG@@"' in sh
    helper = (ROOT / ".github" / "workflows" / "helper.yml").read_text(encoding="utf-8")
    assert "out/SHA256SUMS" in helper and "attest-build-provenance" in helper


def test_the_windows_install_checks_the_fingerprint():
    assert "helper-latest/SHA256SUMS" in PS1_TEXT
    assert "Get-FileHash -Algorithm SHA256" in PS1_TEXT
    assert "doesn't match the fingerprint" in PS1_TEXT


def test_every_action_is_pinned_to_a_full_commit():
    for workflow in (ROOT / ".github" / "workflows").glob("*.yml"):
        for line in workflow.read_text(encoding="utf-8").splitlines():
            m = re.search(r"uses:\s*([^\s#]+)", line)
            if m and not m.group(1).startswith("./"):
                assert re.search(r"@[0-9a-f]{40}$", m.group(1)), f"{workflow.name}: {line.strip()}"


def test_workflows_start_read_only_and_pypi_needs_no_stored_key():
    for workflow in (ROOT / ".github" / "workflows").glob("*.yml"):
        text = workflow.read_text(encoding="utf-8")
        assert re.search(r"^permissions:\n\s+contents: read", text, re.M), workflow.name
        assert "secrets: inherit" not in text, workflow.name
        assert "PYPI_API_TOKEN" not in text, workflow.name
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    pypi = release[release.index("\n  pypi:"):]
    assert "environment: pypi" in pypi and "id-token: write" in pypi
    assert "pypa/gh-action-pypi-publish@" in pypi


def _filled(tmp_path, compose_hash):
    script = tmp_path / "install.sh"
    text = SH.read_text(encoding="utf-8").replace("@@COMPOSE_SHA256@@", compose_hash)
    script.write_text(text.replace("@@RELEASE_TAG@@", "v9.9.9"), encoding="utf-8")
    return script


if RUNS_HERE:
    import hashlib

    def test_a_release_install_gets_compose_from_its_own_release_and_checks_it(tmp_path):
        env, home, log = _pretend(tmp_path)
        good = hashlib.sha256((ROOT / "install" / "compose.yml").read_bytes()).hexdigest()
        r = subprocess.run(["bash", str(_filled(tmp_path, good))], env=env, capture_output=True, text=True,
                           timeout=120, stdin=subprocess.DEVNULL)
        assert "doesn't match" not in r.stdout
        assert (home / "compose.yml").exists()
        assert "releases/download/v9.9.9/compose.yml" in log.read_text(encoding="utf-8")

    def test_a_compose_file_that_doesnt_match_is_not_used(tmp_path):
        env, home, _ = _pretend(tmp_path)
        r = subprocess.run(["bash", str(_filled(tmp_path, "0" * 64))], env=env, capture_output=True, text=True,
                           timeout=120, stdin=subprocess.DEVNULL)
        assert r.returncode == 1
        assert "doesn't match this FreeHand release" in r.stdout
        assert not (home / "compose.yml").exists()


# ── Backups on Linux: before every update, and by hand ──────────────────

if RUNS_HERE:
    import pytest

    OLD_COMPOSE = "# the FreeHand from before\nservices: {}\n"

    @pytest.fixture
    def installed(tmp_path):
        """A FreeHand that's been used, with an older settings file."""
        env, home, log = _pretend(tmp_path)
        for volume in ("freehand-oc-data", "freehand-hindsight-data", "freehand-whatsapp-session", "freehand-voice-models"):
            (tmp_path / "volumes" / volume).mkdir(parents=True)
            (tmp_path / "volumes" / volume / "data").write_text(f"old {volume}", encoding="utf-8")
        assert _run(env).returncode == 0
        (home / "compose.yml").write_text(OLD_COMPOSE, encoding="utf-8")
        (home / "vault" / "agent.db").write_text("old vault", encoding="utf-8")
        (home / "vault" / ".hidden").write_text("x", encoding="utf-8")
        log.write_text("", encoding="utf-8")
        return env, home, log, tmp_path

    def _backups(home):
        return sorted(p.name for p in (home / "backups").iterdir())

    def _backup(env, home, *args, **more):
        return subprocess.run(["bash", str(home / "backup.sh"), *args], env={**env, **more}, capture_output=True,
                              text=True, timeout=120, stdin=subprocess.DEVNULL, start_new_session=True)

    def test_an_update_backs_everything_up_first(installed):
        env, home, log, tmp = installed
        r = _run(env)
        assert r.returncode == 0, r.stdout + r.stderr
        [name] = _backups(home)
        assert name.endswith("-before-update")
        made = home / "backups" / name
        assert {p.name for p in made.iterdir()} == {
            "vault.tar.gz", "freehand-oc-data.tar.gz", "freehand-hindsight-data.tar.gz", "compose.yml", "env", "SHA256SUMS"}
        assert (made / "compose.yml").read_text(encoding="utf-8") == OLD_COMPOSE
        assert (home / "compose.yml").read_text(encoding="utf-8") != OLD_COMPOSE
        assert not (home / "compose.yml.download").exists()
        assert f"backup.sh restore {name}" in r.stdout
        calls = log.read_text(encoding="utf-8")
        # Downloaded while it's still in use, then stopped, copied and started.
        order = [calls.index(c) for c in ("compose.yml.download pull", "compose stop", "--entrypoint tar", "compose up -d")]
        assert order == sorted(order)
        # It holds every key: only this person may read it.
        assert stat.S_IMODE((home / "backups").stat().st_mode) == 0o700
        assert all(stat.S_IMODE(p.stat().st_mode) & 0o077 == 0 for p in made.iterdir())
        copying = [line for line in calls.splitlines() if "--entrypoint tar" in line]
        assert copying and all(":/from:ro" in line and "--network none" in line for line in copying)

    def test_without_a_good_backup_nothing_is_updated(installed):
        env, home, log, tmp = installed
        (tmp / "fails").write_text("freehand-hindsight-data:/from:ro\n", encoding="utf-8")
        r = _run(env)
        assert r.returncode == 1
        assert "FreeHand wasn't updated: the backup before the update didn't work" in r.stdout
        assert "freehand-hindsight-data couldn't be copied" in r.stdout and "Your FreeHand is as it was" in r.stdout
        assert (home / "compose.yml").read_text(encoding="utf-8") == OLD_COMPOSE
        assert _backups(home) == [] and not (home / "compose.yml.download").exists()
        assert "docker compose up -d" in log.read_text(encoding="utf-8")  # the old one, started again
        # They can choose to go on without one.
        assert _run({**env, "FREEHAND_NO_BACKUP": "1"}).returncode == 0
        assert (home / "compose.yml").read_text(encoding="utf-8") != OLD_COMPOSE

    def test_a_download_that_fails_leaves_freehand_running_as_it_was(installed):
        env, home, log, tmp = installed
        (tmp / "fails").write_text("pull --quiet\n", encoding="utf-8")
        r = _run(env)
        assert r.returncode == 1 and "FreeHand wasn't updated" in r.stdout
        assert (home / "compose.yml").read_text(encoding="utf-8") == OLD_COMPOSE
        assert "compose stop" not in log.read_text(encoding="utf-8")

    def test_no_room_says_so_before_stopping_anything(installed):
        env, home, log, tmp = installed
        df = tmp / "bin" / "df"
        df.write_text("#!/usr/bin/env bash\necho Filesystem\necho '/dev/x 100 90 1000 90% /'\n", encoding="utf-8")
        df.chmod(0o755)
        r = _run(env)
        assert r.returncode == 1 and "There isn't enough room for a backup" in r.stdout
        assert "compose stop" not in log.read_text(encoding="utf-8")

    def test_going_back_puts_everything_back_and_keeps_what_there_was(installed):
        env, home, log, tmp = installed
        assert _run(env).returncode == 0
        [name] = _backups(home)
        old_env = (home / ".env").read_text(encoding="utf-8")
        memories = tmp / "volumes" / "freehand-hindsight-data"
        (home / "vault" / "agent.db").write_text("new vault", encoding="utf-8")
        (home / "vault" / "made-since").write_text("x", encoding="utf-8")
        (memories / "data").write_text("new", encoding="utf-8")
        (home / ".env").write_text("OTHER=1\n", encoding="utf-8")
        r = _backup(env, home, "restore", name, FREEHAND_YES="1")
        assert r.returncode == 0, r.stdout + r.stderr
        assert (home / "vault" / "agent.db").read_text(encoding="utf-8") == "old vault"
        assert (home / "vault" / ".hidden").exists() and not (home / "vault" / "made-since").exists()
        assert (memories / "data").read_text(encoding="utf-8") == "old freehand-hindsight-data"
        assert (home / "compose.yml").read_text(encoding="utf-8") == OLD_COMPOSE
        assert (home / ".env").read_text(encoding="utf-8") == old_env
        assert log.read_text(encoding="utf-8").rstrip().endswith("docker compose up -d")
        # And back again, to what there was just before.
        [before] = [b for b in _backups(home) if b.endswith("-before-restore")]
        assert before in r.stdout
        assert _backup(env, home, "restore", before, FREEHAND_YES="1").returncode == 0
        assert (home / "vault" / "agent.db").read_text(encoding="utf-8") == "new vault"

    def test_a_damaged_or_missing_backup_changes_nothing(installed):
        env, home, log, tmp = installed
        assert _backup(env, home).returncode == 0
        [name] = _backups(home)
        with open(home / "backups" / name / "vault.tar.gz", "ab") as f:
            f.write(b"x")
        log.write_text("", encoding="utf-8")
        for asked, said in ((name, "damaged"), ("2020-01-01-000000", "no backup called"), ("../vault", "Which backup"), ("", "Which backup")):
            r = _backup(env, home, "restore", asked, FREEHAND_YES="1")
            assert r.returncode == 1 and said in r.stdout, asked
        assert "compose" not in log.read_text(encoding="utf-8")
        assert (home / "vault" / "agent.db").read_text(encoding="utf-8") == "old vault"

    def test_going_back_asks_first(installed):
        env, home, log, _ = installed
        assert _backup(env, home).returncode == 0
        log.write_text("", encoding="utf-8")
        r = _backup(env, home, "restore", _backups(home)[0])  # no keyboard to ask at
        assert r.returncode == 1 and "compose" not in log.read_text(encoding="utf-8")

    def test_a_restore_that_stops_partway_says_how_to_go_back(installed):
        env, home, log, tmp = installed
        assert _backup(env, home).returncode == 0
        (tmp / "fails").write_text("freehand-oc-data:/to\n", encoding="utf-8")
        r = _backup(env, home, "restore", _backups(home)[0], FREEHAND_YES="1")
        [before] = [b for b in _backups(home) if b.endswith("-before-restore")]
        assert r.returncode == 1 and f"backup.sh restore {before}" in r.stdout
        # Half of one and half of the other is never started.
        assert "compose up -d" not in log.read_text(encoding="utf-8").split("compose down")[1]

    def test_old_ones_go_but_never_the_persons_own(installed):
        env, home, _, _ = installed
        kept = home / "backups"
        for day in range(1, 6):
            (kept / f"2026-01-0{day}-120000-before-update").mkdir(parents=True)
        for own in ("2025-01-01-120000", "my copy-before-update"):
            (kept / own).mkdir()
        assert _run(env).returncode == 0
        left = _backups(home)
        assert [b for b in left if b.startswith("2026-01")] == ["2026-01-04-120000-before-update", "2026-01-05-120000-before-update"]
        assert {"2025-01-01-120000", "my copy-before-update"} <= set(left)
        r = _backup(env, home, "list")
        assert "2026-01-05-120000-before-update" in r.stdout and r.stdout.index("2026-01-05") < r.stdout.index("2026-01-04")
