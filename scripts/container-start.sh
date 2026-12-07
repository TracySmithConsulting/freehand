#!/bin/sh
# How FreeHand's container starts (security pass 2: containers ran as root).
#
# Compose starts the container as root, because on a Windows computer the
# vault folder's files may belong to root (FreeHand ran as root before).
# This script uses root only to hand FreeHand's own folders to a normal
# user, then runs FreeHand as that user, never as root:
#   - the user who owns the vault folder, when that isn't root (on Linux,
#     the person who installed FreeHand, so files in their work folder
#     stay theirs);
#   - otherwise FreeHand's own "freehand" user from the image.
# Only FreeHand's own folders change owner: the vault and the voice
# models. Shared folders (work, walkthroughs, notes) are never changed.
#
# Started as a normal user already (FREEHAND_USER set in .env), it just
# runs FreeHand.
set -e

if [ "$(id -u)" != "0" ]; then
    exec "$@"
fi

mkdir -p /app/vault
run_uid=$(stat -c %u /app/vault)
run_gid=$(stat -c %g /app/vault)
if [ "$run_uid" = "0" ]; then
    run_uid=$(id -u freehand)
    run_gid=$(id -g freehand)
fi

for folder in /app/vault /models; do
    if [ -d "$folder" ]; then
        # Only what isn't already theirs, so a normal start is quick. Not a
        # file with other names elsewhere (a hard link), so a link to a
        # system file can't get that file handed over too.
        find "$folder" \( ! -user "$run_uid" -o ! -group "$run_gid" \) \
            ! \( -type f -links +1 \) \
            -exec chown -h "$run_uid:$run_gid" {} + 2>/dev/null || \
            echo "FreeHand: couldn't give everything in $folder to user $run_uid; some files may be read-only." >&2
    fi
done

# A home folder the user can write to (caches; nothing that must last).
if [ "$run_uid" = "$(id -u freehand)" ]; then
    home=/app
else
    home=/tmp/freehand-home
    mkdir -p "$home"
    chown "$run_uid:$run_gid" "$home"
fi

export HOME="$home"
exec setpriv --reuid="$run_uid" --regid="$run_gid" --clear-groups -- "$@"
