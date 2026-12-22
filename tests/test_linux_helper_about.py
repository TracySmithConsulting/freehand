"""The Linux Helper's `about` answer, read from a made-up /etc, /proc and /sys (no real computer)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "helper" / "linux"))

from freehand_helper import about as ab  # noqa: E402

GB = 1e9


def put(root, path, text):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


# --- the system's name -----------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ('NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 26.04.1 LTS"\nVERSION_ID="26.04"\n', "Ubuntu 26.04.1 LTS"),
    ("PRETTY_NAME=Debian GNU/Linux 12\n", "Debian GNU/Linux 12"),
    ('PRETTY_NAME=""\n', ""),
    ("NAME=Foo\n", ""),
])
def test_the_system_name_comes_from_os_release(tmp_path, text, expected):
    put(tmp_path, "etc/os-release", text)
    assert ab.system_name(tmp_path) == expected


def test_a_missing_os_release_gives_nothing(tmp_path):
    assert ab.system_name(tmp_path) == ""


# --- how long it has been on -----------------------------------------------

@pytest.mark.parametrize("seconds,expected", [
    (30, "0 minutes"), (60, "1 minute"), (119, "1 minute"), (600, "10 minutes"),
    (3600, "1 hour"), (3 * 3600 + 5 * 60, "3 hours 5 minutes"), (7200 + 59, "2 hours"),
    (86400, "1 day 0 hours"), (2 * 86400 + 10 * 3600 + 99, "2 days 10 hours"),
])
def test_running_for_is_said_in_plain_units(tmp_path, seconds, expected):
    put(tmp_path, "proc/uptime", f"{seconds}.55 1234.0\n")
    assert ab.running_for(tmp_path) == expected


@pytest.mark.parametrize("text", ["", "garbage", "x y"])
def test_an_unreadable_uptime_gives_nothing(tmp_path, text):
    put(tmp_path, "proc/uptime", text)
    assert ab.running_for(tmp_path) == ""


# --- memory ----------------------------------------------------------------

def test_memory_says_free_total_and_percent_in_use(tmp_path):
    put(tmp_path, "proc/meminfo", "MemTotal:        8000000 kB\nMemFree:          100000 kB\nMemAvailable:    2000000 kB\n")
    assert ab.memory(tmp_path) == f"{2000000 * 1024 / GB:.1f} GB free of {8000000 * 1024 / GB:.1f} GB (75% in use)"


def test_memory_falls_back_to_free_when_available_is_missing(tmp_path):
    put(tmp_path, "proc/meminfo", "MemTotal: 1000000 kB\nMemFree: 500000 kB\n")
    assert "(50% in use)" in ab.memory(tmp_path)


def test_no_meminfo_gives_nothing(tmp_path):
    assert ab.memory(tmp_path) == ""


# --- disks -----------------------------------------------------------------

MOUNTS = """\
/dev/nvme0n1p2 / ext4 rw 0 0
/dev/nvme0n1p1 /boot/efi vfat rw 0 0
tmpfs /run tmpfs rw 0 0
/dev/loop3 /snap/core/1 squashfs ro 0 0
/dev/sdb1 /mnt/my\\040drive ext4 rw 0 0
/dev/nvme0n1p2 /var/lib/docker ext4 rw 0 0
/dev/sdc1 /media/usb ntfs3 rw 0 0
"""


def usage(mount):
    return {"/": (100 * GB, 0, 40 * GB), "/mnt/my drive": (50 * GB, 0, 10 * GB), "/media/usb": (8 * GB, 0, 1 * GB)}[mount]


def test_only_real_disks_are_listed_once_each(tmp_path):
    put(tmp_path, "proc/mounts", MOUNTS)
    assert ab.disks(tmp_path, usage) == ["/ 40.0 GB free of 100.0 GB", "/mnt/my drive 10.0 GB free of 50.0 GB",
                                         "/media/usb 1.0 GB free of 8.0 GB"]


def test_a_disk_that_cannot_be_measured_is_skipped_not_fatal(tmp_path):
    put(tmp_path, "proc/mounts", "/dev/a / ext4 rw 0 0\n/dev/b /mnt/b ext4 rw 0 0\n")

    def partly(mount):
        if mount == "/":
            raise OSError("stale")
        return (10 * GB, 0, 5 * GB)

    assert ab.disks(tmp_path, partly) == ["/mnt/b 5.0 GB free of 10.0 GB"]


def test_no_mounts_gives_an_empty_list(tmp_path):
    assert ab.disks(tmp_path, usage) == []


# --- battery ---------------------------------------------------------------

@pytest.mark.parametrize("status,expected", [
    ("Discharging", "67%, on battery"), ("Charging", "67%, plugged in"), ("Full", "67%, plugged in"),
    ("Not charging", "67%, plugged in"), ("Unknown", "67%, on battery"), ("", "67%, on battery"),
])
def test_battery_says_the_level_and_whether_it_is_plugged_in(tmp_path, status, expected):
    put(tmp_path, "sys/class/power_supply/BAT0/capacity", "67\n")
    put(tmp_path, "sys/class/power_supply/BAT0/status", status + "\n")
    put(tmp_path, "sys/class/power_supply/AC/online", "1\n")
    assert ab.battery(tmp_path) == expected


def test_a_computer_with_no_battery_says_nothing_about_one(tmp_path):
    put(tmp_path, "sys/class/power_supply/AC/online", "1\n")
    assert ab.battery(tmp_path) == "" and ab.battery(tmp_path / "nowhere") == ""


def test_a_battery_with_no_readable_level_is_skipped(tmp_path):
    put(tmp_path, "sys/class/power_supply/BAT0/capacity", "n/a\n")
    put(tmp_path, "sys/class/power_supply/BAT1/capacity", "40\n")
    put(tmp_path, "sys/class/power_supply/BAT1/status", "Charging\n")
    assert ab.battery(tmp_path) == "40%, plugged in"


# --- the network -----------------------------------------------------------

ROUTES = ("Iface\tDestination\tGateway\tFlags\n"
          "wlp58s0\t00000000\t16F4B50A\t0003\n"
          "wlp58s0\t0004B50A\t00000000\t0001\n")


@pytest.mark.parametrize("state", ["up", "unknown", ""])
def test_a_default_route_on_a_live_network_is_connected(tmp_path, state):
    put(tmp_path, "proc/net/route", ROUTES)
    put(tmp_path, "sys/class/net/wlp58s0/operstate", state + "\n")
    assert ab.internet(tmp_path) == "connected to a network"


def test_a_default_route_on_a_network_that_is_down_is_not_connected(tmp_path):
    put(tmp_path, "proc/net/route", ROUTES)
    put(tmp_path, "sys/class/net/wlp58s0/operstate", "down\n")
    assert ab.internet(tmp_path) == "no network"


def test_a_local_route_with_no_way_out_is_not_connected(tmp_path):
    put(tmp_path, "proc/net/route", "Iface\tDestination\tGateway\nwlp58s0\t0004B50A\t00000000\n")
    put(tmp_path, "sys/class/net/wlp58s0/operstate", "up\n")
    assert ab.internet(tmp_path) == "no network"


def test_no_route_file_means_no_network(tmp_path):
    assert ab.internet(tmp_path) == "no network"


# --- the whole answer ------------------------------------------------------

def full_tree(root):
    put(root, "etc/os-release", 'PRETTY_NAME="Ubuntu 26.04.1 LTS"\n')
    put(root, "proc/uptime", "90000.0 1.0\n")
    put(root, "proc/meminfo", "MemTotal: 8000000 kB\nMemAvailable: 4000000 kB\n")
    put(root, "proc/mounts", "/dev/a / ext4 rw 0 0\n")
    put(root, "sys/class/power_supply/BAT0/capacity", "80\n")
    put(root, "sys/class/power_supply/BAT0/status", "Charging\n")
    put(root, "proc/net/route", ROUTES)
    put(root, "sys/class/net/wlp58s0/operstate", "up\n")


def test_the_whole_answer_has_the_windows_helpers_shape(tmp_path):
    full_tree(tmp_path)
    answer = ab.about(tmp_path, hostname=lambda: "laptop", usage=lambda m: (100 * GB, 0, 40 * GB))
    assert answer == {"system": "Ubuntu 26.04.1 LTS", "computer_name": "laptop", "running_for": "1 day 1 hour",
                      "memory": f"{4000000 * 1024 / GB:.1f} GB free of {8000000 * 1024 / GB:.1f} GB (50% in use)",
                      "disks": ["/ 40.0 GB free of 100.0 GB"], "battery": "80%, plugged in", "internet": "connected to a network"}


def test_a_fact_that_cannot_be_read_is_left_out_but_disks_is_always_a_list(tmp_path):
    answer = ab.about(tmp_path, hostname=lambda: "laptop")
    assert answer == {"computer_name": "laptop", "disks": [], "internet": "no network"}


def test_nothing_private_is_in_the_answer(tmp_path):
    full_tree(tmp_path)
    put(tmp_path, "etc/hostname", "secret-host\n")
    put(tmp_path, "etc/shadow", "root:HASH-SECRET:\n")
    put(tmp_path, "proc/net/arp", "192.168.1.5 aa:bb:cc:dd:ee:ff\n")
    text = str(ab.about(tmp_path, hostname=lambda: "laptop", usage=lambda m: (1.0, 0, 1.0)))
    assert "HASH-SECRET" not in text and "secret-host" not in text and "192.168" not in text and "aa:bb" not in text


# --- Tracy's review of this pull request ---------------------------------------------

def test_a_drive_mounted_under_the_persons_name_never_shows_the_name(tmp_path):
    put(tmp_path, "proc/mounts", "/dev/sdb1 /media/cole/USB\\0401 vfat rw 0 0\n".replace("vfat", "exfat")
        + "/dev/sdc1 /run/media/cole/Backup\\040Disk ext4 rw 0 0\n"
        + "/dev/sdd1 /home/cole ext4 rw 0 0\n"
        + "/dev/sde1 /home/cole/Games ext4 rw 0 0\n"
        + "/dev/sdf1 /media/usb ext4 rw 0 0\n")  # an older style, with no user in the path
    shown = ab.disks(tmp_path, lambda mount: (8 * GB, 0, 1 * GB))
    assert shown == ["USB 1 1.0 GB free of 8.0 GB", "Backup Disk 1.0 GB free of 8.0 GB", "home folder 1.0 GB free of 8.0 GB",
                     "Games 1.0 GB free of 8.0 GB", "/media/usb 1.0 GB free of 8.0 GB"]
    assert not any("cole" in line for line in shown)


def test_the_whole_answer_has_no_user_name_when_a_drive_is_under_it(tmp_path):
    put(tmp_path, "proc/mounts", "/dev/sdb1 /media/cole/USB exfat rw 0 0\n")
    answer = ab.about(tmp_path, lambda: "laptop", lambda mount: (8 * GB, 0, 1 * GB))
    assert "cole" not in str(answer["disks"]).lower()
