"""Where FreeHand is: tidy the address and decide whether it is safe to pair with.

The same rules as the Windows Helper (`IsThisComputer`, `IsHomeNetwork` and `Pair` in
helper/windows/FreeHandHelper.cs): an https:// address is always fine; plain http:// is fine for
this computer, needs a plain "are you sure" for another computer on the home network, and is
refused over the internet, where the pairing code and the computer's key must be encrypted.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlparse

OK, ASK, REFUSE = "ok", "ask", "refuse"

NOT_ENCRYPTED = ("This address isn't encrypted (it starts with http://). Anyone else on the same Wi-Fi or "
                 "network could read what passes between this computer and FreeHand, including what FreeHand "
                 "sees on this screen and this computer's key. An https:// address is safer.")
INTERNET_NEEDS_HTTPS = ("For a FreeHand on the internet, the address must start with https:// "
                        "(for example https://yourname.example.com).")
NOT_AN_ADDRESS = "That doesn't look like an address. It should look like https://yourname.example.com."
NO_PASSWORD = "Leave any user name and password out of the address. This computer's key does that job, and an address is saved in plain view."


@dataclass(frozen=True)
class Address:
    url: str  # tidied, with no slash at the end; "" when refused as not an address
    verdict: str  # OK, ASK or REFUSE
    message: str = ""  # what to tell the person for ASK and REFUSE


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def is_this_computer(url: str) -> bool:
    host = _host(url)
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_home_network(url: str) -> bool:
    """A private address (10.x, 172.16-31.x, 192.168.x, IPv6 fc00::/7) or a ".local" name."""
    host = _host(url)
    if host.endswith(".local") or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.version == 6:
        return ip.packed[0] & 0xFE == 0xFC
    b = ip.packed
    return b[0] == 10 or (b[0] == 192 and b[1] == 168) or (b[0] == 172 and 16 <= b[1] <= 31)


def check_address(text: str) -> Address:
    """Tidy what the person typed and say whether pairing with it is safe."""
    typed = (text or "").strip()
    if any(ch.isspace() for ch in typed):
        return Address("", REFUSE, NOT_AN_ADDRESS)  # an address never has a space or a line break in it
    if not typed or ("://" in typed and not typed.split("://", 1)[1].strip("/")):
        return Address("", REFUSE, NOT_AN_ADDRESS)  # nothing, or a scheme with no address after it
    typed = typed.rstrip("/")
    if "://" not in typed:
        # No scheme typed: https, unless it is this computer or the home network, where plain http is usual.
        plain = "http://" + typed
        typed = plain if is_this_computer(plain) or is_home_network(plain) else "https://" + typed
    parts = urlparse(typed)
    try:
        host = parts.hostname
        parts.port  # noqa: B018  (raises ValueError for a bad port)
    except ValueError:
        host = None
    if parts.scheme not in ("http", "https") or not host or parts.path not in ("", "/") or parts.query:
        return Address("", REFUSE, NOT_AN_ADDRESS)
    if parts.username is not None or parts.password is not None:
        return Address("", REFUSE, NO_PASSWORD)
    if parts.scheme == "https" or is_this_computer(typed):
        return Address(typed, OK)
    if is_home_network(typed):
        return Address(typed, ASK, NOT_ENCRYPTED)
    return Address(typed, REFUSE, INTERNET_NEEDS_HTTPS)

