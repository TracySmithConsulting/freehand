"""The `about` answer: a few plain facts about this computer.

Ported from `Change.About` in helper/windows/FreeHandHelper.cs, with the same shape: a small
dictionary of short sentences for the AI to read. Everything comes from plain files under
`/etc`, `/proc` and `/sys`, so it needs no extra package and the tests can read a made-up
tree. Each fact is left out, not guessed, if it cannot be read. Nothing here names the person,
their network or their files.
"""
from __future__ import annotations

import re
import shutil
import socket
from pathlib import Path
from typing import Callable

GB = 1e9
# Disks a person would call "a drive": not memory, not snaps, not the tiny boot partition.
REAL_FILESYSTEMS = {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "zfs", "ntfs", "ntfs3", "exfat", "jfs", "reiserfs"}
PLUGGED_IN = {"charging", "full", "not charging"}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def system_name(root: Path) -> str:
    match = re.search(r'^PRETTY_NAME="?([^"\n]*)"?', _read(root / "etc/os-release"), re.M)
    return match.group(1).strip() if match else ""


def running_for(root: Path) -> str:
    try:
        seconds = int(float(_read(root / "proc/uptime").split()[0]))
    except (IndexError, ValueError):
        return ""
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60

    def n(count, word):
        return f"{count} {word}{'' if count == 1 else 's'}"

    if days:
        return f"{n(days, 'day')} {n(hours, 'hour')}"
    return n(hours, "hour") + (f" {n(minutes, 'minute')}" if minutes else "") if hours else n(minutes, "minute")


def memory(root: Path) -> str:
    values = {k: int(v) * 1024 for k, v in re.findall(r"^(\w+):\s+(\d+) kB", _read(root / "proc/meminfo"), re.M)}
    total, free = values.get("MemTotal", 0), values.get("MemAvailable", values.get("MemFree", 0))
    if not total:
        return ""
    return f"{free / GB:.1f} GB free of {total / GB:.1f} GB ({round(100 * (total - free) / total)}% in use)"


def shown_name(mount: str) -> str:
    """The mount point as it is shown. A drive mounted under the person's own name keeps only its own name,
    so the user name never appears: /media/cole/USB becomes USB, and a disk that is /home/cole becomes "home folder"."""
    parts = [p for p in mount.split("/") if p]
    if len(parts) >= 4 and parts[:2] == ["run", "media"]:  # /run/media/<user>/<label>
        return "/".join(parts[3:])
    if len(parts) >= 3 and parts[0] == "media":  # /media/<user>/<label>; a plain /media/usb has no user in it
        return "/".join(parts[2:])
    if len(parts) >= 2 and parts[0] == "home":  # /home/<user> or /home/<user>/<folder>
        return "/".join(parts[2:]) or "home folder"
    return mount


def disks(root: Path, usage: Callable = shutil.disk_usage) -> list:
    """One line for each real disk that is mounted, once even if several folders share it."""
    found, seen = [], set()
    for line in _read(root / "proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] not in REAL_FILESYSTEMS or parts[0] in seen:
            continue
        mount = parts[1].replace("\\040", " ")
        try:
            total, _, free = usage(mount)
        except OSError:
            continue
        seen.add(parts[0])
        found.append(f"{shown_name(mount)} {free / GB:.1f} GB free of {total / GB:.1f} GB")
    return found


def battery(root: Path) -> str:
    """"67%, on battery" for a laptop; nothing for a computer with no battery."""
    base = root / "sys/class/power_supply"
    try:
        names = sorted(p.name for p in base.iterdir() if p.name.startswith("BAT"))
    except OSError:
        return ""
    for name in names:
        try:
            level = int(_read(base / name / "capacity").strip())
        except ValueError:
            continue
        status = _read(base / name / "status").strip().lower()
        return f"{level}%, {'plugged in' if status in PLUGGED_IN else 'on battery'}"
    return ""


def internet(root: Path) -> str:
    """"Connected" means there is a way out: a default route on a network that is up."""
    for line in _read(root / "proc/net/route").splitlines()[1:]:
        fields = line.split()
        if len(fields) > 1 and fields[1] == "00000000":
            state = _read(root / "sys/class/net" / fields[0] / "operstate").strip()
            if state in ("up", "unknown", ""):
                return "connected to a network"
    return "no network"


def about(root: Path = Path("/"), hostname: Callable = socket.gethostname, usage: Callable = shutil.disk_usage) -> dict:
    answer = {"system": system_name(root), "computer_name": hostname(), "running_for": running_for(root),
              "memory": memory(root), "disks": disks(root, usage), "battery": battery(root), "internet": internet(root)}
    return {k: v for k, v in answer.items() if v or k == "disks"}
