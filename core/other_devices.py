"""FreeHand on a phone, a tablet or another computer (docs/other-devices.md).

FreeHand runs on one computer, and its page works in any browser. To use
it from another device, that device needs two things:

- **An address it can reach FreeHand at.** On its own computer that's
  http://localhost:8000, which means nothing to a phone. The owner saves
  the address other devices use (settings key ``devices_address``). FreeHand
  suggests one when it can see one: Tailscale on this computer, or this
  computer's address on the home network when FreeHand listens there.
- **A way to sign in** without typing FreeHand's long key on a phone. The
  owner makes a one-time link (core/sessions.py) that lasts 15 minutes,
  and gets it to the device as a QR code to scan (core/qr.py), as text to
  copy, or as a message to their own Telegram or WhatsApp.

FreeHand never opens itself to the network: listening beyond this computer
is the owner's choice (FREEHAND_LISTEN, or ``freehand start --host``), and
Tailscale needs no listening change at all.
"""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import subprocess
from typing import Optional
from urllib.parse import urlsplit

SETTING = "devices_address"
LINK_MINUTES = 15
DEFAULT_PORT = 8000
_TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")
_LOCAL_NAMES = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


# ── The address other devices use ────────────────────────────────────

def clean_address(text: str) -> str:
    """A typed address, tidied to "https://name" or "http://name:8000".
    Raises ValueError, in plain words, when it can't be FreeHand's address
    for another device."""
    text = str(text or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise ValueError("That doesn't look like an address. It should look like https://my-computer.example.ts.net "
                         "or http://192.168.1.20:8000.")
    if parts.scheme not in ("http", "https") or not host or len(text) > 200:
        raise ValueError("That doesn't look like an address. It should look like https://my-computer.example.ts.net "
                         "or http://192.168.1.20:8000.")
    if parts.username or parts.password:
        raise ValueError("Leave out any name and password: just the address.")
    if host in _LOCAL_NAMES or host.endswith(".localhost"):
        raise ValueError("That address only works on this computer itself. Another device needs this computer's "
                         "name or address on your network.")
    if ":" in host:
        host = f"[{host}]"  # IPv6
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def saved_address(settings: Optional[dict] = None) -> str:
    """The address other devices use, or "". The owner's own choice first;
    otherwise the public address a hosted FreeHand already has."""
    from core import agent_config
    if settings is None:
        settings = agent_config._load_settings()
    own = str(settings.get(SETTING) or "").strip().rstrip("/")
    return own or agent_config.resolve_public_base_url(settings)


def save_address(text: str) -> str:
    """Keep (or, with nothing, forget) the address. Returns it tidied."""
    from core import agent_config
    address = clean_address(text)
    settings = agent_config._load_settings()
    if address:
        settings[SETTING] = address
    else:
        settings.pop(SETTING, None)
    agent_config._save_settings(settings)
    return address


def is_secure(address: str) -> bool:
    """Does a browser treat this address as secure? Phones only allow the
    microphone, the camera and installing as an app on https."""
    return str(address or "").lower().startswith("https://")


# ── What FreeHand can see for itself ─────────────────────────────────

def in_container() -> bool:
    """Inside Docker, FreeHand sees the container's network, not the
    computer's, so it can't suggest an address."""
    from core import folders
    return folders.in_docker()


def listening_beyond_this_computer() -> Optional[bool]:
    """Whether other devices on the network can connect: True, False, or
    None when FreeHand wasn't told (FREEHAND_LISTEN is set by `freehand
    start` and by the compose files)."""
    where = os.environ.get("FREEHAND_LISTEN", "").strip().lower()
    if not where:
        return None
    return where not in ("127.0.0.1", "localhost", "::1")


def _docker_host() -> str:
    """Inside Docker: the address this computer's own connections come from
    (the way out of the container), or ""."""
    try:
        with open("/proc/net/route", encoding="ascii") as f:
            rows = [line.split() for line in f.readlines()[1:]]
        for row in rows:
            if len(row) > 2 and row[1] == "00000000" and row[2] != "00000000":
                return socket.inet_ntoa(bytes.fromhex(row[2])[::-1])
    except (OSError, ValueError):
        pass
    return ""


def from_this_computer(request) -> bool:
    """Did this connection start on the computer FreeHand runs on?

    Told by where it really comes from. Anything the request says about
    itself (Host, Origin, Sec-Fetch-Site) can be made up by a program on
    another device. In Docker, this computer's connections come from the
    container's way out, but with Docker Desktop so do other devices', so
    there the answer is yes only while FreeHand is closed to the network.
    """
    from core import folders
    try:
        peer = ipaddress.ip_address((request.client.host if request.client else "").split("%")[0])
    except ValueError:
        return False
    peer = getattr(peer, "ipv4_mapped", None) or peer
    if peer.is_loopback:
        return True
    return (folders.in_docker() and str(peer) == _docker_host()
            and listening_beyond_this_computer() is False)


def network_addresses() -> list[str]:
    """This computer's addresses on the home or office network (IPv4)."""
    found: list[str] = []
    try:
        # No message is sent: this only asks which address would be used.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    out = []
    for text in found:
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            continue
        if ip.version == 4 and ip.is_private and not ip.is_loopback and not ip.is_link_local \
                and ip not in _TAILSCALE_RANGE and text not in out:
            out.append(text)
    return out


def _tailscale_command() -> Optional[str]:
    found = shutil.which("tailscale")
    if found:
        return found
    for path in (r"C:\Program Files\Tailscale\tailscale.exe",
                 "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if os.path.exists(path):
            return path
    return None


def _run_json(command: list[str]) -> Optional[dict]:
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=4, stdin=subprocess.DEVNULL)
        data = json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _serves_port(serve_status: Optional[dict], port: int) -> bool:
    """Does `tailscale serve` already pass https on to FreeHand's port?"""
    web = (serve_status or {}).get("Web")
    if not isinstance(web, dict):
        return False
    for site in web.values():
        handlers = site.get("Handlers") if isinstance(site, dict) else None
        for handler in (handlers or {}).values() if isinstance(handlers, dict) else ():
            proxy = str(handler.get("Proxy") or "") if isinstance(handler, dict) else ""
            if proxy.rstrip("/").endswith(f":{port}") or proxy.strip() == str(port):
                return True
    return False


def tailscale(port: int = DEFAULT_PORT) -> Optional[dict]:
    """Tailscale on this computer, if it's here: {"running", "name",
    "serving"}. Only looks (two read-only commands); changes nothing."""
    if in_container():
        return None
    command = _tailscale_command()
    if not command:
        return None
    status = _run_json([command, "status", "--json"])
    if status is None:
        return {"running": False, "name": "", "serving": False}
    me = status.get("Self") if isinstance(status.get("Self"), dict) else {}
    name = str(me.get("DNSName") or "").strip().rstrip(".").lower()
    running = status.get("BackendState") == "Running" and bool(name)
    serving = running and _serves_port(_run_json([command, "serve", "status", "--json"]), port)
    return {"running": running, "name": name if running else "", "serving": serving}


def suggestions(port: int = DEFAULT_PORT, ts: Optional[dict] = None) -> list[dict]:
    """Addresses FreeHand can see would work, best first: {"address",
    "kind", "about"}. Empty inside Docker, where it can't see the computer.
    `ts` is what tailscale() found, when the caller already looked."""
    if in_container():
        return []
    out = []
    ts = tailscale(port) if ts is None else ts
    listening = listening_beyond_this_computer()
    if ts and ts["serving"]:
        out.append({"address": f"https://{ts['name']}", "kind": "tailscale",
                    "about": "Through Tailscale: private to your own devices, wherever they are, and the "
                             "microphone and camera work."})
    elif ts and ts["running"] and listening:
        out.append({"address": f"http://{ts['name']}:{port}", "kind": "tailscale",
                    "about": "Through Tailscale: private to your own devices, wherever they are. Speaking and "
                             "the camera need the https address (see the guide)."})
    if listening:
        for ip in network_addresses():
            out.append({"address": f"http://{ip}:{port}", "kind": "network",
                        "about": "On the same Wi-Fi or network as this computer. For typing only: phones don't "
                                 "allow the microphone or camera on an address like this."})
    return out


# ── Adding a device ──────────────────────────────────────────────────

def link(person_id: str, address: Optional[str] = None) -> dict:
    """A one-time sign-in link for a device, as a full address, with its
    QR code. {"error"} in plain words when there's no address yet."""
    from core import qr, sessions
    address = saved_address() if address is None else address
    if not address:
        return {"error": "First save the address other devices use to reach FreeHand."}
    made = sessions.make_link(person_id, minutes=LINK_MINUTES)
    if made.get("error"):
        return made
    url = address + made["link"]
    return {"url": url, "minutes": LINK_MINUTES, "expires": made["expires"],
            "qr": qr.svg(url, "QR code of the sign-in link. Scan it with the other device's camera.")}


async def send_link(person_id: str, url: str) -> Optional[str]:
    """Send the link to the person's own Telegram or WhatsApp (never a
    group). Returns where it went ("Telegram"), or None."""
    from core import notices, sessions
    where = sessions.code_destination(person_id)
    if where is None:
        return None
    text = (f"Your FreeHand sign-in link, for this device. It works once, for {LINK_MINUTES} minutes:\n{url}\n"
            "If you didn't ask for it, ignore this message and don't open it.")
    try:
        sent = await notices._send(where[0], where[1], text)
    except Exception:
        sent = False
    return sessions.CHANNEL_NAMES[where[0]] if sent else None


def page(port: int = DEFAULT_PORT) -> dict:
    """Everything the "Phones and other devices" page shows."""
    from core import people, sessions, web_push
    address = saved_address()
    where = sessions.code_destination(people.OWNER_ID)
    names = {p["id"]: p["name"] for p in people.list_people()}
    # A device is named here by the start of its sign-in's name (sessions.devices).
    notified = {name[:16] for name in web_push.sessions_on()}
    signed_in = []
    for person_id, name in names.items():
        for device in sessions.devices(person_id):
            signed_in.append({**device, "person": person_id, "name": name, "notifies": device["id"] in notified})
    signed_in.sort(key=lambda d: d["last_used"], reverse=True)
    lately = [{"at": line["at"], "name": names.get(line["person"], "Someone"), "device": line["device"] or "A device",
               "what": line["what"]} for line in web_push.record()]
    ts = tailscale(port)
    return {
        "address": address,
        "secure": is_secure(address),
        "suggestions": [s for s in suggestions(port, ts or {}) if s["address"] != address],
        "tailscale": ts,
        "in_container": in_container(),
        "listening": listening_beyond_this_computer(),
        "port": port,
        "send_by": sessions.CHANNEL_NAMES[where[0]] if where else None,
        "link_minutes": LINK_MINUTES,
        "devices": signed_in,
        "notifications": lately,
    }
