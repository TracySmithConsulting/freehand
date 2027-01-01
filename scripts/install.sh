#!/usr/bin/env bash
# FreeHand for Linux, in one line:
#
#   curl -fsSL https://github.com/TracySmithConsulting/freehand/releases/latest/download/install.sh | bash
#
# It sets up the same services as the FreeHand app does on Windows
# (install/compose.yml: FreeHand, its connections, its memory and the
# WhatsApp bridge), all from ready-made images, with the free Docker
# engine. Then FreeHand opens in the browser at its welcome setup.
#
# Running it again updates FreeHand. Your data stays, and is backed up first
# (backup.sh, in FreeHand's folder), so an update that goes wrong can be undone.
#
# Settings (all optional):
#   FREEHAND_HOME         where FreeHand lives (default ~/freehand)
#   FREEHAND_YES=1        don't ask before installing the Docker engine
#   FREEHAND_NO_BACKUP=1  update without a backup first
#   FREEHAND_COMPOSE_URL  where compose.yml comes from (default: the
#                         newest FreeHand release)
# (FREEHAND_MEMINFO and FREEHAND_OS_RELEASE stand in for /proc/meminfo and
# /etc/os-release, for the tests.)
#
# docs/design/granny-installer.md, step 4.

set -euo pipefail

HOME_DIR="${FREEHAND_HOME:-$HOME/freehand}"
# Filled in when a release is made (.github/workflows/release.yml): which
# release this script came from, and the fingerprint (SHA-256) of that
# release's compose.yml, so the file it downloads is checked, and comes
# from the same release even if a newer one appears meanwhile.
RELEASE_TAG="@@RELEASE_TAG@@"
COMPOSE_SHA256="@@COMPOSE_SHA256@@"
case "$RELEASE_TAG" in
    @@*) RELEASE_COMPOSE="https://github.com/TracySmithConsulting/freehand/releases/latest/download/compose.yml" ;;
    *) RELEASE_COMPOSE="https://github.com/TracySmithConsulting/freehand/releases/download/$RELEASE_TAG/compose.yml" ;;
esac
COMPOSE_URL="${FREEHAND_COMPOSE_URL:-$RELEASE_COMPOSE}"
ADDRESS="http://localhost:8000"

say() { printf '%s\n' "$*"; }
UPDATE=""
stop() { say ""; say "FreeHand wasn't ${UPDATE:-installed}: $*"; exit 1; }

say ""
say "Setting up FreeHand."
say ""

# ── This computer ───────────────────────────────────────────────────

case "$(uname -s)" in
    Linux*) ;;
    Darwin*) stop "this is the Linux install. FreeHand for Mac comes later. Until then, a Mac with Docker Desktop can run install/compose.yml from FreeHand's code." ;;
    *) stop "this install is for Linux." ;;
esac

# Enough memory? FreeHand uses up to about 2 GB running (its memory alone up
# to about 1.7 GB). On less than 2 GB, even installing the engine can be stopped by
# Linux halfway, so say so first and change nothing.
mem_kb="$(awk '/^MemTotal:/ {print $2}' "${FREEHAND_MEMINFO:-/proc/meminfo}" 2>/dev/null || true)"
if [ -n "$mem_kb" ] && [ "$mem_kb" -lt 1800000 ]; then
    stop "this computer has about $(awk -v k="$mem_kb" 'BEGIN {printf "%.1f", k / 1048576}') GB of memory, and FreeHand needs at least 2 GB (4 GB or more is better). Nothing was changed."
fi

# Which Linux this is, from /etc/os-release.
os_field() { sed -n "s/^$1=//p" "${FREEHAND_OS_RELEASE:-/etc/os-release}" 2>/dev/null | head -n 1 | tr -d '"'; }
OS_ID="$(os_field ID)"
OS_LIKE="$(os_field ID_LIKE)"
OS_NAME="$(os_field PRETTY_NAME)"
OS_NAME="${OS_NAME:-this Linux}"

if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
elif command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
else
    SUDO=""
fi

# Questions go to the keyboard, even when this script comes through a pipe.
ask() {
    local question="$1" reply=""
    if [ "${FREEHAND_YES:-}" = "1" ]; then return 0; fi
    if [ ! -r /dev/tty ]; then
        stop "it needs to ask you something, and can't here. Run it in a terminal, or set FREEHAND_YES=1 to say yes."
    fi
    printf '%s [y/N] ' "$question" > /dev/tty
    read -r reply < /dev/tty || true
    case "$reply" in [Yy]|[Yy][Ee][Ss]) return 0 ;; *) return 1 ;; esac
}

need_root() {
    if [ "$(id -u)" -ne 0 ] && [ -z "$SUDO" ]; then
        stop "installing the Docker engine needs an administrator. Run this as root, or install sudo."
    fi
}

# ── Long steps ──────────────────────────────────────────────────────

# Other programs' messages go to a log, not the screen: a screen reader would
# read out every "Unpacking", "Pulling" and "Started". If a step fails, the
# end of the log is shown.
LOG="$HOME_DIR/install-log.txt"
show_log() { say ""; say "The last lines of $LOG:"; tail -n 15 "$LOG"; }

# Says it's still going every minute while a long step works.
beat() {
    local message="$1"
    ( while sleep 60; do say "  $message"; done ) &
    BEAT=$!
}
unbeat() { kill "$BEAT" 2>/dev/null || true; wait "$BEAT" 2>/dev/null || true; }

# ── The Docker engine ───────────────────────────────────────────────

ENGINE_ADDED=""
have_engine() {
    command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1
}

install_engine() {
    # The engine from this Linux's own packages: the free Docker engine,
    # nothing downloaded from elsewhere and run.
    local install=""
    # Oracle Linux, Rocky, AlmaLinux, Red Hat and CentOS don't have the
    # Docker engine in their own packages (Fedora does), so say so plainly
    # rather than failing partway.
    # (Oracle Linux calls itself Fedora-like, so its own ID comes first.)
    local rhel_family=""
    case "$OS_ID" in
        fedora) ;;
        ol|rhel|rocky|almalinux|centos) rhel_family=yes ;;
        *) case " $OS_LIKE " in *" rhel "*|*" centos "*) rhel_family=yes ;; esac ;;
    esac
    if [ -n "$rhel_family" ]; then
        stop "the Docker engine isn't in $OS_NAME's own packages. Install it with Docker's guide (https://docs.docker.com/engine/install/rhel/), then run this again. On Ubuntu or Debian, this install sets up Docker itself."
    fi
    if command -v apt-get >/dev/null 2>&1; then
        install="apt-get update && apt-get install -y docker.io docker-compose-v2"
    elif command -v dnf >/dev/null 2>&1; then
        install="dnf install -y moby-engine docker-compose"
    elif command -v pacman >/dev/null 2>&1; then
        install="pacman -S --noconfirm --needed docker docker-compose"
    elif command -v zypper >/dev/null 2>&1; then
        install="zypper --non-interactive install docker docker-compose"
    elif command -v apk >/dev/null 2>&1; then
        install="apk add docker docker-cli-compose"
    else
        stop "FreeHand needs the Docker engine, and this Linux's package manager isn't one this install knows. Install Docker (https://docs.docker.com/engine/install/), then run this again."
    fi
    say "FreeHand needs the free Docker engine, which isn't on this computer yet."
    say "It comes from this Linux's own packages:"
    say "  $install"
    ask "Install it now?" || stop "the Docker engine is needed. Install it yourself, then run this again."
    need_root
    # The password now, while nothing else is being said.
    if [ -n "$SUDO" ] && ! $SUDO -n true 2>/dev/null; then
        say "Linux may ask for your password. You may see nothing, or only stars, while you type it. Press Enter at the end."
        $SUDO true || stop "installing the Docker engine needs your administrator password. Nothing was changed."
    fi
    say "Installing the Docker engine. This can take a few minutes."
    mkdir -p "$HOME_DIR"
    ENGINE_ADDED=yes
    beat "Still installing the Docker engine..."
    # No questions: nobody would see them. (Only apt reads this setting.)
    if ! $SUDO sh -c "export DEBIAN_FRONTEND=noninteractive; $install" < /dev/null > "$LOG" 2>&1; then
        unbeat; show_log
        stop "the Docker engine couldn't be installed. Check the internet connection, and that no other program is installing updates, then run this again."
    fi
    # Start it now, and whenever the computer starts.
    if command -v systemctl >/dev/null 2>&1; then
        $SUDO systemctl enable --now docker
    elif command -v rc-update >/dev/null 2>&1; then
        $SUDO rc-update add docker default && $SUDO service docker start
    elif command -v service >/dev/null 2>&1; then
        $SUDO service docker start
    fi < /dev/null >> "$LOG" 2>&1 || true    # if it isn't running, the check further on says so
    unbeat
    have_engine || stop "the Docker engine was installed, but 'docker compose' isn't working. Install Docker's compose plugin (https://docs.docker.com/compose/install/linux/), then run this again."
}

have_engine || install_engine

# Use the engine directly if this person may; otherwise through sudo.
# (Joining the docker group would avoid sudo, but it's the same as being
# an administrator, so that's left to the person to choose.)
if docker info >/dev/null 2>&1; then
    DOCKER="docker"
elif [ -n "$SUDO" ] && $SUDO docker info >/dev/null 2>&1; then
    DOCKER="$SUDO docker"
else
    if command -v systemctl >/dev/null 2>&1; then $SUDO systemctl start docker >/dev/null 2>&1 || true; fi
    if docker info >/dev/null 2>&1; then DOCKER="docker"
    elif [ -n "$SUDO" ] && $SUDO docker info >/dev/null 2>&1; then DOCKER="$SUDO docker"
    else stop "the Docker engine isn't running. Start it (for example: sudo systemctl start docker), then run this again."
    fi
fi
compose() { (cd "$HOME_DIR" && $DOCKER compose "$@"); }

# ── Is the address free? ────────────────────────────────────────────

ours_running() {
    $DOCKER ps --format '{{.Names}}' 2>/dev/null | grep -qx 'freehand-app'
}

if ! ours_running && command -v ss >/dev/null 2>&1; then
    for port in 8000 3001; do
        if ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${port}\$"; then
            stop "something else on this computer already uses port $port, which FreeHand needs. Stop it, then run this again."
        fi
    done
fi

# ── FreeHand's folder, settings and secrets ─────────────────────────

if [ -s "$HOME_DIR/compose.yml" ] && [ -s "$HOME_DIR/.env" ]; then UPDATE="updated"; fi
mkdir -p "$HOME_DIR/vault"
say "FreeHand lives in $HOME_DIR."

tmp="$HOME_DIR/compose.yml.download"
curl -fsSL "$COMPOSE_URL" -o "$tmp" || { rm -f "$tmp"; stop "FreeHand's settings file couldn't be downloaded. Check the internet connection, then run this again."; }
grep -q 'ghcr.io/tracysmithconsulting/freehand' "$tmp" || { rm -f "$tmp"; stop "the settings file that was downloaded isn't FreeHand's, so it wasn't used."; }
# From a release, with its own settings file: the fingerprint must match.
case "$COMPOSE_SHA256" in
    @@*) ;;
    *)
        if [ -z "${FREEHAND_COMPOSE_URL:-}" ]; then
            got=$( (sha256sum "$tmp" 2>/dev/null || shasum -a 256 "$tmp") | cut -d' ' -f1)
            [ "$got" = "$COMPOSE_SHA256" ] || { rm -f "$tmp"; stop "the settings file that was downloaded doesn't match this FreeHand release, so it wasn't used. Run this again, and if it happens again, tell FreeHand's makers."; }
        fi
        ;;
esac
# On an update, the old settings file stays in use until the new FreeHand is
# downloaded and the old one is backed up.
if [ -z "$UPDATE" ]; then mv "$tmp" "$HOME_DIR/compose.yml"; fi

hex() { od -An -tx1 -N32 /dev/urandom | tr -d ' \n'; }
b64() { head -c 32 /dev/urandom | base64 | tr -d '\n'; }

# Made once and kept: changing them later would lock FreeHand out of its
# own connections.
if [ ! -s "$HOME_DIR/.env" ]; then
    (
        umask 077
        {
            printf 'OC_ADMIN_TOKEN=%s\n' "$(hex)"
            printf 'OC_RUNTIME_TOKEN=%s\n' "$(hex)"
            printf 'OC_ENCRYPTION_KEY=%s\n' "$(b64)"
            printf 'FREEHAND_LLM_PROXY_TOKEN=%s\n' "$(hex)"
            printf 'BRIDGE_SECRET=%s\n' "$(hex)"
        } > "$HOME_DIR/.env"
    )
fi
chmod 600 "$HOME_DIR/.env"

# The workbench's key is readable by FreeHand's group: the group that owns
# the vault, as FreeHand takes on (scripts/container-start.sh), or 1000 when
# root owns it. Added once, for new installs and updates alike.
if ! grep -q '^GID=' "$HOME_DIR/.env"; then
    vault_gid=$(stat -c %g "$HOME_DIR/vault")
    [ "$(stat -c %u "$HOME_DIR/vault")" = "0" ] && vault_gid=1000
    printf 'GID=%s\n' "$vault_gid" >> "$HOME_DIR/.env"
fi

# Hermes and OpenClaw, if they're here: FreeHand reads them (never changes
# them) to bring in their memories (core/folders.py, compose.yml).
USER_HOME="$HOME"
if [ -n "${SUDO_USER:-}" ]; then USER_HOME="$(getent passwd "$SUDO_USER" | cut -d: -f6)"; fi
for pair in "FREEHAND_HERMES_DIR:$USER_HOME/.hermes" "FREEHAND_OPENCLAW_DIR:$USER_HOME/.openclaw"; do
    name="${pair%%:*}"
    dir="${pair#*:}"
    if [ -d "$dir" ] && ! grep -q "^$name=" "$HOME_DIR/.env"; then
        printf '%s=%s\n' "$name" "$dir" >> "$HOME_DIR/.env"
    fi
done

# ── Backups ─────────────────────────────────────────────────────────

cat > "$HOME_DIR/backup.sh" <<'BACKUP_SH'
#!/usr/bin/env bash
# FreeHand's backups on Linux. The installer puts this file here, and uses it
# before every update.
#
#   bash backup.sh                 back up FreeHand now
#   bash backup.sh list            the backups there are
#   bash backup.sh restore NAME    put one back
#
# A backup is a folder in backups/: the vault, the connections, the memories,
# the workbench's projects, and the settings (compose.yml and .env). It holds
# the keys to all of it, so keep a copy as safe as a password. WhatsApp's link
# is left out: anyone with a copy could read and send your messages. Downloaded
# voice models are left out too, because FreeHand can download them again.
#
# FreeHand is stopped while it's copied, so its databases match each other.
set -euo pipefail
umask 077

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUPS="$HERE/backups"
VOLUMES="freehand-oc-data freehand-hindsight-data freehand-projects"
KEEP=3          # of those made by themselves; yours are never deleted
SPARE_KB=524288 # leave at least this much room on the disk

say() { printf '%s\n' "$*"; }
stop() { say "$*"; exit 1; }

if [ -n "${FREEHAND_DOCKER:-}" ]; then DOCKER="$FREEHAND_DOCKER"
elif docker info >/dev/null 2>&1; then DOCKER="docker"
elif command -v sudo >/dev/null 2>&1 && sudo docker info >/dev/null 2>&1; then DOCKER="sudo docker"
else stop "The Docker engine isn't running, or you may not use it. Nothing was changed."
fi
compose() { (cd "$HERE" && $DOCKER compose "$@"); }

# FreeHand's own image does the copying, so nothing more is downloaded. It
# runs as root, without a network, and sees only the folders it's given.
box() { $DOCKER run --rm --network none --user 0:0 "$@"; }
IMAGE=""
find_image() {
    IMAGE="$(compose config --images 2>/dev/null | grep -E '/freehand[:@]' | head -n 1 || true)"
    [ -n "$IMAGE" ]
}
have_volume() { $DOCKER volume inspect "$1" >/dev/null 2>&1; }

AGAIN=""        # start FreeHand again when this ends
finish() {
    local code=$?
    rm -rf "$BACKUPS/.unfinished"
    if [ -n "$AGAIN" ]; then
        compose up -d >/dev/null 2>&1 || say "FreeHand didn't start again. Start it with: cd $HERE && $DOCKER compose up -d"
    fi
    exit "$code"
}
trap finish EXIT
trap 'exit 130' INT TERM

MADE=""
make_backup() {   # make_backup [-before-update | -before-restore]
    local kind="${1:-}" name part mounts=() volume need free file
    [ -s "$HERE/compose.yml" ] && [ -s "$HERE/.env" ] || stop "FreeHand isn't in $HERE. Nothing was changed."
    name="$(date +%Y-%m-%d-%H%M%S)$kind"
    part="$BACKUPS/.unfinished"
    mkdir -p "$BACKUPS"
    chmod 700 "$BACKUPS"
    rm -rf "$part"
    mkdir "$part"

    find_image || stop "FreeHand's settings file (compose.yml) couldn't be read. Nothing was changed."

    # Room for it? Measured before compression, so it's never too little.
    mounts=(-v "$HERE/vault:/from/vault:ro")
    for volume in $VOLUMES; do
        if have_volume "$volume"; then mounts+=(-v "$volume:/from/$volume:ro"); fi
    done
    need="$(box "${mounts[@]}" --entrypoint du "$IMAGE" -sk /from | awk '{print $1}')" \
        || stop "Docker couldn't open FreeHand's data. Nothing was changed."
    free="$(df -Pk "$BACKUPS" | awk 'NR==2 {print $4}')"
    if [ "$free" -lt $((need + SPARE_KB)) ]; then
        stop "There isn't enough room for a backup: it may need $((need / 1024 + SPARE_KB / 1024)) MB, and $((free / 1024)) MB is free. Nothing was changed."
    fi

    if [ -n "$(compose ps -q --status running 2>/dev/null)" ]; then AGAIN=yes; fi
    compose stop -t 30 >/dev/null 2>&1 || stop "FreeHand couldn't be stopped for the backup."
    box -v "$HERE/vault:/from:ro" --entrypoint tar "$IMAGE" -czf - --exclude=./.backups -C /from . > "$part/vault.tar.gz" \
        || stop "The vault couldn't be copied, so there's no backup."
    for volume in $VOLUMES; do
        have_volume "$volume" || continue
        box -v "$volume:/from:ro" --entrypoint tar "$IMAGE" -czf - -C /from . > "$part/$volume.tar.gz" \
            || stop "$volume couldn't be copied, so there's no backup."
    done
    cp "$HERE/compose.yml" "$part/compose.yml"
    cp "$HERE/.env" "$part/env"
    for file in "$part"/*.tar.gz; do
        tar -tzf "$file" >/dev/null 2>&1 || stop "The backup couldn't be read back, so it wasn't kept."
    done
    (cd "$part" && sha256sum -- * > SHA256SUMS)
    chmod -R go-rwx "$part"   # some computers' folder rules overrule umask
    mv "$part" "$BACKUPS/$name"
    MADE="$name"

    # Only the ones made by themselves, and only once the new one is safe.
    if [ -n "$kind" ]; then
        find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d -name "????-??-??-??????$kind" | sort | head -n "-$KEEP" \
            | while IFS= read -r file; do rm -rf "$file"; done
    fi
}

restore() {
    local name="${1:-}" from volume reply=""
    case "$name" in ""|.*|*/*) stop "Which backup? See them with: bash $HERE/backup.sh list" ;; esac
    from="$BACKUPS/$name"
    [ -d "$from" ] || stop "There's no backup called $name. See them with: bash $HERE/backup.sh list"
    # Whole and undamaged, before anything is touched.
    for file in vault.tar.gz compose.yml env SHA256SUMS; do
        [ -s "$from/$file" ] || stop "That backup isn't complete ($file is missing). Nothing was changed."
    done
    (cd "$from" && sha256sum -c SHA256SUMS) >/dev/null 2>&1 || stop "That backup is damaged. Nothing was changed."

    if [ "${FREEHAND_YES:-}" != "1" ]; then
        [ -r /dev/tty ] || stop "This needs to ask you first. Run it in a terminal, or set FREEHAND_YES=1 to say yes."
        printf 'Put FreeHand back to how it was in %s? What FreeHand has now is backed up first. [y/N] ' "$name" > /dev/tty
        read -r reply < /dev/tty || true
        case "$reply" in [Yy]|[Yy][Ee][Ss]) ;; *) stop "Nothing was changed." ;; esac
    fi
    say "Backing up what FreeHand has now..."
    make_backup -before-restore
    say "Putting $name back..."
    AGAIN=""    # half of one and half of the other mustn't start
    local undo="It stopped partway. To go back to how it was: bash $HERE/backup.sh restore $MADE"
    compose down >/dev/null 2>&1 || stop "$undo"
    cp "$from/compose.yml" "$HERE/compose.yml"
    cp "$from/env" "$HERE/.env"
    find_image || stop "$undo"
    # Makes the volumes if they aren't there (a new computer), starting nothing.
    compose up --no-start >/dev/null 2>&1 || stop "$undo"
    put_back "$HERE/vault" "$from/vault.tar.gz" || stop "$undo"
    for volume in $VOLUMES; do
        [ -f "$from/$volume.tar.gz" ] || continue
        put_back "$volume" "$from/$volume.tar.gz" || stop "$undo"
    done
    compose up -d >/dev/null 2>&1 || stop "Everything is back, but FreeHand didn't start. Start it with: cd $HERE && $DOCKER compose up -d"
    say "Done. FreeHand is as it was in $name, at http://localhost:8000"
    say "What it had just before is kept as $MADE."
}

# FreeHand's own daily backups (vault/.backups) aren't copied, and stay.
put_back() {   # put_back <folder or volume> <archive>
    box -i -v "$1:/to" --entrypoint sh "$IMAGE" -c \
        'find /to -mindepth 1 -maxdepth 1 ! -name .backups -exec rm -rf {} + && tar -xzpf - --numeric-owner -C /to' < "$2"
}

case "${1:-now}" in
    now)
        say "Backing up FreeHand. It's away for a minute or so..."
        make_backup
        say "Done: $BACKUPS/$MADE"
        say "It's on this computer. To be safe if the computer breaks, copy that folder somewhere else too, and keep it as safe as a password."
        ;;
    before-update)
        make_backup -before-update
        AGAIN=""    # the update starts FreeHand itself
        ;;
    list)
        found=""
        if [ -d "$BACKUPS" ]; then
            found="$(find "$BACKUPS" -mindepth 1 -maxdepth 1 -type d ! -name '.*' | sort -r | while IFS= read -r one; do printf '%s, %s\n' "$(basename "$one")" "$(du -sh "$one" | cut -f1)"; done)"
        fi
        if [ -n "$found" ]; then say "Your backups, the newest first:"; say "$found"; else say "There are no backups yet. Make one with: bash $HERE/backup.sh"; fi
        ;;
    restore) restore "${2:-}" ;;
    *) stop "Use: bash backup.sh, bash backup.sh list, or bash backup.sh restore NAME" ;;
esac
BACKUP_SH

# ── Download and start ──────────────────────────────────────────────

say ""
NEW=()
if [ -n "$UPDATE" ]; then NEW=(-f "$(basename "$tmp")"); fi
say "Downloading FreeHand: about 3 GB the first time (much less for most updates), taking about 10 GB of space. Have about 15 GB free, so there's room for updates and your own files. On a slow connection this can take an hour or more."
[ -n "$ENGINE_ADDED" ] || : > "$LOG"
beat "Still downloading..."
if ! compose ${NEW[@]+"${NEW[@]}"} pull --quiet >> "$LOG" 2>&1; then unbeat; show_log; rm -f "$tmp"; stop "FreeHand couldn't be downloaded. Check the internet connection, then run this again."; fi
unbeat

undo=""
if [ -n "$UPDATE" ]; then
    if [ "${FREEHAND_NO_BACKUP:-}" != "1" ]; then
        say "Backing up your FreeHand before the update. It's away for a few minutes..."
        # Its input is closed: this script itself may be coming through it.
        if ! why="$(FREEHAND_DOCKER="$DOCKER" bash "$HOME_DIR/backup.sh" before-update < /dev/null 2>> "$LOG")"; then
            rm -f "$tmp"
            stop "the backup before the update didn't work. $why
Your FreeHand is as it was. Put that right and run this again, or set FREEHAND_NO_BACKUP=1 to update without a backup."
        fi
        undo="bash $HOME_DIR/backup.sh restore $(find "$HOME_DIR/backups" -mindepth 1 -maxdepth 1 -type d -name '*-before-update' -exec basename {} \; | sort | tail -n 1)"
    fi
    mv "$tmp" "$HOME_DIR/compose.yml"
fi

say "Starting FreeHand. The first time can take a few minutes."
beat "Still starting..."
if ! compose up -d >> "$LOG" 2>&1; then unbeat; show_log; stop "FreeHand didn't start. 'docker compose logs' in $HOME_DIR says more.${undo:+
To go back to how it was before the update: $undo}"; fi
unbeat

answering=""
for _ in $(seq 1 100); do
    if curl -fsS -o /dev/null "$ADDRESS/api/page-version" 2>/dev/null; then answering=yes; break; fi
    sleep 3
done

say ""
if [ -n "$answering" ]; then
    say "FreeHand is ready: $ADDRESS"
else
    say "FreeHand started, but isn't answering yet. Give it a minute, then open $ADDRESS"
fi
say "Open that address in your browser. The first time, FreeHand helps you choose how it thinks."
say ""
if [ -n "$undo" ]; then say "  If anything is wrong after the update, go back with: $undo"; fi
say "  To update FreeHand: run the same install line again. Your data stays, and is backed up first."
say "  To back it up: bash $HOME_DIR/backup.sh"
say "  To stop it:  cd $HOME_DIR && $DOCKER compose down"
say "  To start it: cd $HOME_DIR && $DOCKER compose up -d"
say "  It starts by itself when the computer starts."

# Open it, when there's a desktop and this isn't the administrator.
if [ -n "$answering" ] && [ "$(id -u)" -ne 0 ] && { [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; } && command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$ADDRESS" >/dev/null 2>&1 || true
fi
