#!/usr/bin/env python3
"""Provision a FreeHand instance for one customer.

Box-per-customer model: every customer gets their OWN vault directory, OWN
Fernet encryption key, OWN container set, OWN ports, and OWN Caddy vhost.
There is no shared state between customers - a customer losing
their box loses only their data, and no customer can read another's OAuth
tokens or sessions.

Why this exists
---------------
FreeHand resolves all per-user state from `VAULT_DIR`, a module-level constant
in `core/agent_config.py` (and again in `core/database.py`). It is computed at
import time and is NOT env-var driven. That means you cannot run two customers
out of one repo checkout with different vaults - the second process would fight
the first over the same directory.

Containers solve this cleanly: each customer gets their own container set with
its own bind-mounted vault. No FreeHand code changes required.

Why the auth layer
------------------
People sign in to FreeHand itself (core/sessions.py), and Caddy stands in
front of it: TLS termination (needed anyway for Meta OAuth), the addresses
nobody outside may use closed, a password on the "connect" address, and a
per-tenant access log. FreeHand's own port stays bound to 127.0.0.1 and is
never exposed directly - the Caddy vhost is the only way in. The site is only
added to Caddy once that FreeHand says its sign-in is ready for the internet.

Password hashing uses Caddy's own `caddy hash-password` rather than a Python
bcrypt dependency, because the container already has the canonical
implementation and version drift between the two produces hashes Caddy
silently rejects. The plaintext is fed to Caddy on STDIN, never as a command
line argument - argv is world-readable in /proc on a shared VPS. If Caddy is
not running, the script still completes and tells you to hash the password
later.

Usage
-----
    python scripts/provision_tenant.py --customer acme --hostname acme.example.com --port 8100 --start
    python scripts/provision_tenant.py --customer acme --hostname acme.example.com --port 8100 --dry-run
    python scripts/provision_tenant.py --setup-mail         (once per server: the mailbox for sign-in codes)
    python scripts/provision_tenant.py --list
    python scripts/provision_tenant.py --update acme        (or --update all)
    python scripts/provision_tenant.py --sign-in-link acme  (the owner can't get in)
    python scripts/provision_tenant.py --open-front-door acme
    python scripts/provision_tenant.py --destroy acme --confirm

Setting up a client is one command (with --start): it writes the tenant,
downloads FreeHand's published images, starts it, and prints a welcome
message to send the client (also saved, without the password or the
sign-in link, as WELCOME.txt). The link in it signs the client in the
first time; their FreeHand then opens at its own welcome setup, where
they choose how it thinks; no AI key is needed beforehand.

Design rules
------------
- The encryption key is generated HERE, not left to FreeHand's auto-generate,
  so it exists before first boot and can be backed up immediately.
- The key is never printed to stdout. It is written to the vault and to the
  operator backup directory, both mode 0600.
- The basic-auth password IS shown once, at provision time, because the
  operator has to hand it to the customer. Only the bcrypt hash is persisted.
- The owner's sign-in link is shown once too, and only its hash is kept.
  It's left in the vault for FreeHand to take in; nothing is run inside
  the container to make it.
- `--dry-run` prints the plan without touching the filesystem.
- Destructive operations (`--destroy`) require an explicit `--confirm`.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from cryptography.fernet import Fernet
except ImportError:  # pragma: no cover
    sys.exit(
        "cryptography is not installed in this Python.\n"
        "Install it with:  pip install cryptography\n"
        "FreeHand itself requires it, so use the same interpreter you run "
        "FreeHand with."
    )

REPO_ROOT = Path(__file__).resolve().parent.parent
TENANTS_ROOT = Path.home() / "freehand-tenants"
# The mailbox every tenant's FreeHand sends sign-in codes from
# (core/mail_out.py). The host's, so it's kept once, outside every vault.
MAIL_FILE = Path.home() / "freehand-mail.env"
BACKUP_ROOT = Path.home() / "freehand-key-backups"

DEFAULT_BASE_PORT = 8100

# OpenConnector image, pinned by digest so every tenant runs exactly the
# version that was tested (":latest" changes underneath you). Keep in step
# with the repo's compose.yml. To upgrade: docker pull
# ghcr.io/oomol-lab/open-connector:latest, test it, then copy the new
# digest from `docker image inspect --format "{{.RepoDigests}}"`.
OC_IMAGE = (
    "ghcr.io/oomol-lab/open-connector"
    "@sha256:61e5e29a9ae7d8e817e8050d062ed57134e069cea3e7eef7cb15349c11b7a76d"
)
# Keep in step with the hindsight image in the repo's compose.yml.
HINDSIGHT_IMAGE = (
    "ghcr.io/vectorize-io/hindsight"
    "@sha256:50311d02b4d5d2b7c5242bd336edf8735df8374eaad496a92f49c83b37d2aa06"
)
# FreeHand's own published images (.github/workflows/images.yml). A
# tenant's .env can pin FREEHAND_VERSION; otherwise it runs the newest
# release. --from-source builds them from this checkout instead.
FREEHAND_IMAGE = "ghcr.io/tracysmithconsulting/freehand:${FREEHAND_VERSION:-latest}"
BRIDGE_IMAGE = "ghcr.io/tracysmithconsulting/freehand-whatsapp-bridge:${FREEHAND_VERSION:-latest}"
# The workbench and its internet gate (docs/design/coding.md): one image.
WORKBENCH_IMAGE = "ghcr.io/tracysmithconsulting/freehand-workbench:${FREEHAND_VERSION:-latest}"
# The FreeHand app for Windows (help on the client's own computer).
APP_DOWNLOAD = "https://github.com/TracySmithConsulting/freehand/releases/download/helper-latest/FreeHand.exe"
CADDY_CONTAINER = "freehand-caddy"
# In a tenant's Caddy site when FreeHand's own sign-in is the front door.
OPEN_FRONT_DOOR = "FreeHand's own sign-in is the front door"
# The one Caddy on a server reaches each tenant over this shared Docker
# network, by container name. Not through the host: a tenant's ports are
# published on the host's 127.0.0.1 only, which a container can't reach on
# a Linux server (host.docker.internal is the bridge address there; it only
# happened to work on Docker Desktop). Found by a real test, Nov 2026.
PROXY_NETWORK = "freehand-proxy"
# caddy/compose.yml, caddy/Caddyfile and caddy/sites/*.site.
CADDY_DIR = REPO_ROOT / "caddy"

# Ports FreeHand/OpenConnector need per tenant.
RESERVED_PORTS = {8000, 3001, 8765, 5432, 6379, 80, 443}

# Docker container and volume names may only contain [a-z0-9_.-] and must
# not start with a separator. normalise_customer() guarantees the customer
# name is safe; this re-checks the derived suffix before it reaches Docker.
_DOCKER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


class ProvisionError(RuntimeError):
    """Anything that should stop provisioning with a readable message."""


def log(msg: str) -> None:
    print(msg, flush=True)


def normalise_customer(raw: str) -> str:
    """Lowercase, hyphen-separated, safe as a directory and Docker name.

    Docker container names may only contain [a-z0-9_.-] and must not start
    with a separator. `str.isalnum()` is Unicode-aware, so "café" passes and
    produces an ILLEGAL container name - Docker rejects it at `up` time
    with a message that says nothing about the real cause. So the character
    class is ASCII-only by construction.
    """
    cleaned = "".join(
        ch if (ch.isascii() and ch.isalnum()) else "-" for ch in raw.strip().lower()
    ).strip("-")
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    if not cleaned:
        raise ProvisionError(
            f"Customer name '{raw}' has no usable characters. "
            "Use letters, digits, or hyphens (e.g. 'Acme Corp' -> 'acme-corp')."
        )
    if len(cleaned) > 40:
        raise ProvisionError(
            f"Customer name is too long ({len(cleaned)} chars, max 40)."
        )
    return cleaned


def container_suffix(customer: str) -> str:
    """Docker-safe suffix for per-tenant container and volume names."""
    safe = customer.replace("-", "_")
    if not _DOCKER_NAME_RE.match(safe):
        raise ProvisionError(
            f"Customer '{customer}' does not yield a legal Docker name "
            f"('{safe}'). Use letters, digits, and hyphens only."
        )
    return safe


def normalise_hostname(raw: str | None) -> str:
    """Validate an FQDN for a Caddy vhost. None means no vhost yet.

    A bare IP is rejected: the shape of an IPv4 address passes the FQDN
    regex, but Caddy cannot obtain a Let's Encrypt certificate for an IP
    address, so accepting one would produce a tenant whose vhost can never
    come up over TLS.
    """
    if not raw:
        return ""
    host = raw.strip().lower().rstrip(".")
    if not re.fullmatch(
        r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+",
        host,
    ):
        raise ProvisionError(
            f"'{raw}' is not a valid hostname. Use a real domain with at "
            "least one dot, e.g. acme.example.com. A vhost needs a domain "
            "so Caddy can obtain a TLS certificate."
        )
    if _is_ip_address(host):
        raise ProvisionError(
            f"'{raw}' is an IP address, not a domain. Caddy cannot obtain a "
            "Let's Encrypt certificate for an IP - use a real hostname "
            "that points at this box."
        )
    return host


def _is_ip_address(host: str) -> bool:
    """True if `host` is an IPv4 or IPv6 literal."""
    import ipaddress

    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def tenant_dir(customer: str) -> Path:
    return TENANTS_ROOT / customer


def vault_dir(customer: str) -> Path:
    return tenant_dir(customer) / "vault"


def load_tenants() -> dict[str, dict]:
    """Read every tenant's metadata by scanning the tenants root."""
    found: dict[str, dict] = {}
    if not TENANTS_ROOT.exists():
        return found
    for child in sorted(TENANTS_ROOT.iterdir()):
        if not child.is_dir():
            continue
        summary = child / "TENANT.md"
        port = None
        hostname = ""
        if summary.exists():
            for line in summary.read_text(encoding="utf-8").splitlines():
                low = line.lower()
                if low.startswith("- freehand port:"):
                    try:
                        port = int(line.split(":", 1)[1].strip())
                    except (ValueError, IndexError):
                        port = None
                elif low.startswith("- url:"):
                    hostname = line.split(":", 1)[1].strip()
                    if hostname.startswith("("):
                        hostname = ""
        found[child.name] = {
            "path": child,
            "freehand_port": port,
            "hostname": hostname,
            "vault_exists": (child / "vault" / "encryption.key").exists(),
            "caddy_site": (child / "Caddyfile.site").exists(),
        }
    return found


def port_in_use(port: int) -> bool:
    """Best-effort check that something is already listening on this port."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def assert_ports_free(
    customer: str, freehand_port: int, oc_port: int
) -> None:
    claimed: dict[int, str] = {}
    for name, meta in load_tenants().items():
        if name == customer or meta["freehand_port"] is None:
            continue
        claimed[meta["freehand_port"]] = name

    for port in (freehand_port, oc_port):
        if port in RESERVED_PORTS:
            raise ProvisionError(
                f"Port {port} is reserved (Caddy, your dev box, or a system "
                "service). Pick a different --port."
            )
        if port in claimed:
            raise ProvisionError(
                f"Port {port} is already assigned to tenant "
                f"'{claimed[port]}'. Pick a different --port."
            )
        if port_in_use(port):
            raise ProvisionError(
                f"Port {port} is already in use by a running process. "
                "Stop it or pick a different --port."
            )
    if freehand_port == oc_port:
        raise ProvisionError(
            "FreeHand and OpenConnector must be on different ports."
        )


def write_secret_file(path: Path, content: str) -> None:
    """Write a secret file, owner-readable only, with no readable window.

    The naive version - write_text() then chmod 0600 - creates the file
    with the process umask (typically 0644) and only narrows it afterwards.
    On a shared VPS there is a real window in which any local user can read
    a customer's Fernet key and decrypt their whole vault.

    So the file is created with the right mode AT CREATION TIME using
    os.open, which takes the mode atomically.

    On Windows, os.chmod only toggles the read-only attribute - it cannot
    express POSIX 0600 - so the mode check warns loudly instead. Windows
    ACLs are a separate mechanism and are the operator's responsibility.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)

    # A pre-existing file keeps its old mode through O_TRUNC, so tighten it
    # again for the "re-provision over an existing tenant" case.
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

    if os.name != "nt":
        return

    # Windows can't enforce 0600 via chmod. Check what actually happened so
    # the operator knows the file is not protected the way the VPS will be.
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        log(
            f"  WARNING: {path.name} is mode {mode:o} (others can read). "
            "Windows cannot enforce 0600 via chmod."
        )
        log(
            "           On the Linux VPS this file WILL be 0600. If you "
            "stage it on Windows first, move it across, don't share it."
        )


# ── The owner's sign-in link ────────────────────────────────────────────
# Nobody is signed in to a new FreeHand, so nobody can ask it for a link,
# and a hosted FreeHand never hands its page the key. Without a link the
# owner stops at the sign-in screen (found Dec 2026). So the link is made
# here: its hash is left in the tenant's vault, and FreeHand takes it in
# when a link is next used (core/sessions.py, "Links made from outside").
# Nothing is run inside the container, where a file made by the wrong user
# could lock FreeHand out of its own vault.

SIGN_IN_LINKS_FILE = "sign-in-links.json"
FIRST_LINK_DAYS = 7
NEW_LINK_HOURS = 24


def make_sign_in_link(vault: Path, hours: int) -> tuple[str, datetime.datetime]:
    """Leave a one-time sign-in link for the owner in a tenant's vault.

    Returns the link's secret part and when it stops working. Only its
    hash is written, as FreeHand keeps every link. The file is put in
    place in one move, so FreeHand never reads half of it. It replaces a
    link made here earlier that FreeHand hasn't taken in yet: adding to
    the file instead could bring back a link that has already been used.
    """
    import hashlib

    token = secrets.token_urlsafe(32)
    expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=hours)
    waiting = [{
        "hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "person": "owner",
        "expires": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }]
    path = vault / SIGN_IN_LINKS_FILE
    coming = vault / (SIGN_IN_LINKS_FILE + ".new")
    write_secret_file(coming, json.dumps(waiting))
    # FreeHand runs as whoever owns the vault and must be able to read it,
    # also when this is run by someone else (with sudo, say).
    if hasattr(os, "chown"):
        try:
            owner = vault.stat()
            os.chown(coming, owner.st_uid, owner.st_gid)
        except OSError:
            pass
    os.replace(coming, path)
    return token, expires


def sign_in_address(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/#sign-in={token}"


def new_sign_in_link(customer: str) -> int:
    """--sign-in-link: a new link for a tenant's owner who can't get in."""
    tenant = load_tenants().get(customer)
    vault = vault_dir(customer)
    if tenant is None or not vault.is_dir():
        log(f"ERROR: there's no tenant called '{customer}'. --list shows them.")
        return 1
    token, expires = make_sign_in_link(vault, NEW_LINK_HOURS)
    base_url = tenant.get("hostname") or f"http://127.0.0.1:{tenant.get('freehand_port')}"
    log(f"A new sign-in link for the owner of '{customer}':\n")
    log(f"  {sign_in_address(base_url, token)}\n")
    log(f"It works once, within {NEW_LINK_HOURS} hours (until {expires:%Y-%m-%d %H:%M} UTC).")
    log("Send it to them privately: whoever opens it is signed in as the owner.")
    log("It is shown ONCE. Only something made from it is kept, so it can't be shown again.")
    log("A link made here earlier that hasn't been opened yet may have stopped working.")
    return 0


# ── The mailbox sign-in codes come from ─────────────────────────────────
# One for the whole server, set with --setup-mail. Each tenant's compose
# file reads MAIL_FILE straight into its FreeHand, so changing the mailbox
# is one command and a restart, and no tenant's own files hold its password.


def mail_out():
    """core/mail_out.py by path: it needs only Python itself, and the rest
    of FreeHand may not be installed where this script runs."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("freehand_mail_out", REPO_ROOT / "core" / "mail_out.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_mail_env(settings: dict[str, str]) -> str:
    """MAIL_FILE. Quoted so that Docker Compose changes nothing in a
    password: it would otherwise fill in $NAME and drop what follows a #."""
    def quoted(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'

    return (
        "# The mailbox every client's FreeHand sends sign-in codes from.\n"
        "# Made by: python3 scripts/provision_tenant.py --setup-mail\n"
        "# Holds a password: keep it on this server only.\n"
        + "".join(f"{name}={quoted(value)}\n" for name, value in settings.items() if value)
    )


def try_mailbox(settings: dict[str, str], to: str) -> str:
    """Send a test email with these settings, the way FreeHand would.
    Returns "" if the mail server took it, or why not."""
    import logging

    why: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record):
            why.append(record.getMessage())

    mail = mail_out()
    keep = Keep()
    mail.log.addHandler(keep)
    before = {name: os.environ.pop(name) for name in list(os.environ) if name.startswith("FREEHAND_MAIL_")}
    os.environ.update(settings)
    try:
        sent = mail.send(to, "FreeHand can send email",
                         "This is a test from the server that hosts FreeHand.\n\n"
                         "Sign-in codes will come from this address.\n")
    finally:
        for name in settings:
            os.environ.pop(name, None)
        os.environ.update(before)
        mail.log.removeHandler(keep)
    return "" if sent else (why[-1] if why else "The settings aren't complete.")


def setup_mail() -> int:
    """--setup-mail: ask for the mailbox, try it, and keep it."""
    import getpass

    mail = mail_out()
    log("The mailbox FreeHand sends sign-in codes from, the same one for every")
    log("client on this server. Use one kept for this, not your own.\n")
    host = input("Mail server (for example smtp.example.com): ").strip()
    port = input("Port, 465 or 587 (Enter for 465): ").strip() or "465"
    user = input("User name (usually the email address): ").strip()
    password = getpass.getpass("Password (nothing shows while you type; many providers want an app password): ")
    sender = "" if mail.is_address(user) else input("The address emails come from: ").strip()
    if not host or any(c.isspace() for c in host):
        raise ProvisionError("The mail server is needed, for example smtp.example.com. Nothing was changed.")
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise ProvisionError(f"'{port}' isn't a port number. Nothing was changed.")
    if not user or not password:
        raise ProvisionError("The user name and password are both needed. Nothing was changed.")
    if not mail.is_address(sender or user):
        raise ProvisionError(f"'{sender}' isn't a full email address. Nothing was changed.")
    settings = {"FREEHAND_MAIL_HOST": host, "FREEHAND_MAIL_PORT": port, "FREEHAND_MAIL_USER": user,
                "FREEHAND_MAIL_PASSWORD": password, "FREEHAND_MAIL_FROM": sender or user}
    to = input("Send a test email to (Enter to skip the test): ").strip()
    if to:
        if not mail.is_address(to):
            raise ProvisionError(f"'{to}' isn't a full email address. Nothing was changed.")
        log("Sending it...")
        why = try_mailbox(settings, to)
        if why:
            raise ProvisionError(f"The test email wasn't sent, so nothing was changed.\n{why}")
        log(f"The mail server took it. Check that it reached {to}, and look in the junk folder too.")
    # Whole or not at all, and never readable by others.
    coming = MAIL_FILE.with_name(MAIL_FILE.name + ".new")
    write_secret_file(coming, build_mail_env(settings))
    os.replace(coming, MAIL_FILE)
    log(f"\nSaved in {MAIL_FILE}. New clients get it from now on.")
    if load_tenants():
        log("Clients you already have get it when they restart:")
        log("  python3 scripts/provision_tenant.py --update all")
    return 0


def clean_owner(name: str | None, email: str | None) -> tuple[str, str]:
    """The owner's name and email address as FreeHand keeps them."""
    name = " ".join((name or "").split())
    email = (email or "").strip()
    if len(name) > 60 or any(ord(c) < 32 for c in name):
        raise ProvisionError("--owner-name should be a name of at most 60 characters.")
    if email and not mail_out().is_address(email):
        raise ProvisionError(f"--owner-email '{email}' isn't a full email address, like thandi@example.com.")
    return name, email


def build_settings(provider: str, model: str, base_url: str, bridge_secret: str = "",
                   owner_name: str = "", owner_email: str = "") -> dict:
    """A minimal settings.json. The customer fills in their own API key.

    ``bridge_secret`` is shared with this tenant's WhatsApp bridge (its
    .env BRIDGE_SECRET), so the two trust each other and nobody else.
    """
    llm: dict = {"provider": provider, "model": model}
    if base_url:
        llm["base_url"] = base_url
    settings: dict = {"llm": llm}
    if bridge_secret:
        settings["bridge_secret"] = bridge_secret
    # What the owner types at the sign-in screen, and where a code can go
    # (core/people.py). They can change both on the People page.
    if owner_name:
        settings["owner_name"] = owner_name
    if owner_email:
        settings["owner_email"] = owner_email
    return settings


# So FreeHand knows each visitor's own address (core/visitors.py).
BEHIND_PROXY_LINES = f"""      # Behind the server's Caddy, whose word FreeHand takes for who's visiting.
      - FREEHAND_BEHIND_PROXY={CADDY_CONTAINER}
"""


def mail_file_lines() -> str:
    return f"""      # The mailbox sign-in codes come from: the host's, the same for every
      # tenant (--setup-mail). Never in the vault, which is the client's.
      - path: "{MAIL_FILE.as_posix()}"
        required: false
"""


def bring_compose_up_to_date(text: str) -> str:
    """An earlier tenant's compose file, with what later ones have: being
    told it's behind Caddy, and the mailbox. Anything edited by hand stays."""
    for mark, after, lines in (
        ("FREEHAND_BEHIND_PROXY", "      - FREEHAND_CONSOLE_AUTO_KEY=0\n", BEHIND_PROXY_LINES),
        (MAIL_FILE.name, "      - path: ./composio.env\n        required: false\n", mail_file_lines()),
    ):
        if mark in text:
            continue
        if text.count(after) != 1:
            raise ProvisionError(
                f"The compose file has been changed by hand, so {mark} couldn't be added to it.\n"
                f"Add this under the freehand service, then run this again:\n{lines}")
        text = text.replace(after, after + lines)
    return text


def build_compose(
    customer: str, freehand_port: int, oc_port: int, repo_root: Path,
    from_source: bool = False,
) -> str:
    """A COMPLETE, self-contained compose file for one tenant.

    This deliberately does NOT extend or override the repo's compose.yml.
    Two reasons:

    1. `extends:` resolves relative paths against the file that declares
       them, so the vault bind would point at the repo's own ./vault -
       every tenant would share one vault. The single most important
       property of this script (one vault per customer) is exactly the
       thing `extends` silently breaks.

    2. Compose MERGES `ports` lists between files rather than replacing
       them. An override that adds 127.0.0.1:8100:8000 on top of a base
       that already publishes 127.0.0.1:8000:8000 yields BOTH ports
       bound, and the second tenant to come up collides with the first on
       port 8000. Writing the whole file avoids merge semantics entirely.

    FreeHand and the WhatsApp bridge come from FreeHand's published images,
    so the server needs no build. With ``from_source`` they're built from
    the repo checkout instead (for trying unreleased changes). Either way
    the vault bind is relative to THIS directory.
    """
    safe = container_suffix(customer)
    # Compose needs a path with forward slashes; on Windows a raw
    # backslash path breaks the YAML string.
    context = repo_root.as_posix()
    if from_source:
        bridge_source = f'build:\n      context: "{context}/freehand/bridge"'
        workbench_source = f'build:\n      context: "{context}/workbench"'
        freehand_source = f"""build:
      # Built from the repo checkout (--from-source).
      context: "{context}"
      dockerfile: Dockerfile
      args:
        # 1000/1000 matches the repo's own compose.yml. Do NOT use 0:0
        # here: the Dockerfile's `groupadd --system --gid $GID` fails
        # because GID 0 (root) already exists in the base image, so the
        # build errors out with "GID '0' already exists".
        UID: ${{UID:-1000}}
        GID: ${{GID:-1000}}"""
    else:
        bridge_source = f"image: {BRIDGE_IMAGE}"
        workbench_source = f"image: {WORKBENCH_IMAGE}"
        freehand_source = f"""# FreeHand's published image; the vault below is relative to THIS
    # directory, so each tenant gets its own data.
    image: {FREEHAND_IMAGE}"""
    return f"""# Auto-generated by scripts/provision_tenant.py for customer '{customer}'.
# Self-contained: this file does NOT extend the repo's compose.yml, because
# compose merges `ports` lists across files and every tenant must own its
# own ports exactly.
#
# Safe to edit by hand afterwards.

services:
  open-connector:
    image: {OC_IMAGE}
    container_name: freehand-oc-{safe}
    restart: unless-stopped
    # 127.0.0.1 keeps OC off the network. Caddy is the only way in.
    ports:
      - "127.0.0.1:{oc_port}:3001"
    environment:
      - PORT=3001
      # The console's public address; OC builds its OAuth callback from it.
      - OOMOL_CONNECT_ORIGIN=${{OOMOL_CONNECT_CONSOLE_URL}}
      - OOMOL_CONNECT_ADMIN_TOKEN=${{OC_ADMIN_TOKEN}}
      - OOMOL_CONNECT_RUNTIME_TOKEN=${{OC_RUNTIME_TOKEN}}
      - OOMOL_CONNECT_ENCRYPTION_KEY=${{OC_ENCRYPTION_KEY}}
    volumes:
      # OC keeps its data in /app/data (OOMOL_CONNECT_DATA_DIR), not /data.
      - oc-data:/app/data
    networks:
      - default
      # Caddy reaches the console here, as freehand-oc-{safe}:3001.
      - {PROXY_NETWORK}
    healthcheck:
      test: ["CMD", "wget", "-q", "--spider", "http://127.0.0.1:3001/health"]
      interval: 10s
      timeout: 3s
      retries: 5
      start_period: 30s

  hindsight:
    # This customer's long-term memory, kept in its own volume. No host
    # ports: only this tenant's FreeHand can reach it.
    image: {HINDSIGHT_IMAGE}
    container_name: freehand-hindsight-{safe}
    restart: unless-stopped
    environment:
      # Uses this tenant's FreeHand model through FreeHand (server.py
      # /internal/llm/v1), so the customer sets a model up once.
      - HINDSIGHT_API_LLM_PROVIDER=openai
      - HINDSIGHT_API_LLM_BASE_URL=http://freehand:8000/internal/llm/v1
      - HINDSIGHT_API_LLM_API_KEY=${{FREEHAND_LLM_PROXY_TOKEN}}
      - HINDSIGHT_API_LLM_MODEL=freehand
      - HINDSIGHT_API_WORKER_ID=freehand-{safe}
    volumes:
      - hindsight-data:/home/hindsight/.pg0
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8888/health', timeout=3)"]
      interval: 15s
      timeout: 5s
      retries: 5
      start_period: 180s

  whatsapp-bridge:
    # This customer's WhatsApp link (freehand/bridge). No host ports: only
    # this tenant's FreeHand can reach it, and WhatsApp messages never come
    # in through Caddy. It sits unlinked until the customer pairs a number
    # in their console (Chat apps, WhatsApp).
    {bridge_source}
    container_name: freehand-whatsapp-{safe}
    restart: unless-stopped
    security_opt:
      - no-new-privileges:true
    environment:
      - BRIDGE_IN_DOCKER=1
      - BRIDGE_HOST=0.0.0.0
      - BRIDGE_PORT=8765
      # Shared only with this tenant's FreeHand (vault/settings.json).
      - BRIDGE_SECRET=${{BRIDGE_SECRET}}
      - FREEHAND_URL=http://freehand:8000
      - WHATSAPP_AUTH_DIR=/data/auth_info_baileys
    volumes:
      # The linked-device session: anyone with a copy can read and send
      # this customer's WhatsApp messages. Named so --destroy removes it.
      - whatsapp-session:/data/auth_info_baileys

  freehand:
    {freehand_source}
    container_name: freehand-app-{safe}
    restart: unless-stopped
    # Starts as root only to hand the vault to a normal user (the host
    # user that owns it, set in .env), then FreeHand runs as that user.
    user: "${{FREEHAND_USER:-0:0}}"
    security_opt:
      - no-new-privileges:true
    depends_on:
      open-connector:
        condition: service_healthy
    ports:
      - "127.0.0.1:{freehand_port}:8000"
    environment:
      # FreeHand talks to OC via the compose service name, never localhost.
      - OOMOL_CONNECT_BASE_URL=http://open-connector:3001
      - OOMOL_CONNECT_CONSOLE_URL=${{OOMOL_CONNECT_CONSOLE_URL}}
      - OOMOL_CONNECT_RUNTIME_TOKEN=${{OC_RUNTIME_TOKEN}}
      # Connect starts OC sign-ins itself (no admin-token page for users).
      - OOMOL_CONNECT_ADMIN_TOKEN=${{OC_ADMIN_TOKEN}}
      # Hosted: the console never hands out the API key by itself.
      - FREEHAND_CONSOLE_AUTO_KEY=0
{BEHIND_PROXY_LINES}      # This tenant's memory service, and the token it uses to reach
      # FreeHand's model.
      - FREEHAND_HINDSIGHT_URL=http://hindsight:8888
      - FREEHAND_LLM_PROXY_TOKEN=${{FREEHAND_LLM_PROXY_TOKEN}}
      # This tenant's WhatsApp bridge.
      - FREEHAND_BRIDGE_URL=http://whatsapp-bridge:8765
      # Public https address behind Caddy; OAuth callbacks are built from it.
      - FREEHAND_PUBLIC_BASE_URL=${{FREEHAND_PUBLIC_BASE_URL:-}}
      # This tenant's workbench (off until the owner switches it on).
      - FREEHAND_WORKBENCH_URL=http://workbench:8080
      - FREEHAND_WORKBENCH_GATE=http://workbench-gate
    # Composio settings come from this tenant's own composio.env, read
    # straight into the container. Not `${{COMPOSIO_API_KEY}}` substitution:
    # compose fills that from the operator's shell first, so a key exported
    # there would have been handed to every tenant.
    env_file:
      - path: ./composio.env
        required: false
{mail_file_lines()}    volumes:
      - ./vault:/app/vault
      # The workbench's key (read only).
      - workbench-key:/run/workbench:ro
    networks:
      - default
      - workbench
      # Caddy reaches FreeHand here, as freehand-app-{safe}:8000.
      - {PROXY_NETWORK}
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/').read()"]
      interval: 10s
      timeout: 3s
      retries: 5
      start_period: 15s

  workbench:
    # This customer's sealed box for programs, one private folder and Linux
    # user per person (docs/design/coding.md). Idle until switched on.
    {workbench_source}
    container_name: freehand-workbench-{safe}
    restart: unless-stopped
    init: true
    cap_drop:
      - ALL
    cap_add:
      - CHOWN
      - SETUID
      - SETGID
      - KILL
      - NET_ADMIN   # each person's own ports (workbench/service.py)
      - DAC_READ_SEARCH
    security_opt:
      - no-new-privileges:true
    read_only: true
    tmpfs:
      - /tmp:size=256m
    pids_limit: 512
    mem_limit: 2g
    cpus: 2
    environment:
      - FREEHAND_GID=${{GID:-1000}}
    volumes:
      - projects:/projects
      - workbench-key:/key
    networks:
      - workbench
    healthcheck:
      test: ["CMD", "python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s

  workbench-gate:
    # The workbench's only way out: shut until the person says yes.
    {workbench_source}
    container_name: freehand-workbench-gate-{safe}
    restart: unless-stopped
    command: ["python3", "-I", "/srv/workbench/gate.py"]
    user: "65534:${{GID:-1000}}"
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    read_only: true
    pids_limit: 64
    mem_limit: 256m
    cpus: 0.5
    volumes:
      - workbench-key:/key:ro
    networks:
      - default
      - workbench

volumes:
  oc-data:
    # Per-tenant OC data volume. Named (not anonymous) so --destroy
    # can find and remove it.
    name: freehand-oc-data-{safe}
  hindsight-data:
    # Per-tenant memory. Named so --destroy can find and remove it.
    name: freehand-hindsight-data-{safe}
  whatsapp-session:
    # Per-tenant WhatsApp link. Named so --destroy can find and remove it.
    name: freehand-whatsapp-{safe}
  projects:
    # Per-tenant workbench projects. Named so --destroy can find and remove it.
    name: freehand-projects-{safe}
  workbench-key:
    name: freehand-workbench-key-{safe}

networks:
  {PROXY_NETWORK}:
    # Shared with the server's one Caddy (caddy/compose.yml). Only this
    # tenant's FreeHand and console join it; its memory and WhatsApp
    # bridge stay on the tenant's own network.
    name: {PROXY_NETWORK}
    external: true
  workbench:
    # internal: the workbench's only way out is the gate, which asks first.
    internal: true
"""


def build_env(customer: str, oc_port: int, console_url: str, public_url: str = "",
              bridge_secret: str = "") -> str:
    """Per-customer secrets. Each gets its own runtime token and OC key."""
    runtime_token = secrets.token_urlsafe(32)
    oc_admin = secrets.token_urlsafe(24)
    llm_proxy_token = secrets.token_urlsafe(32)
    # On a POSIX host the container's user must match the host user that
    # owns the vault, or the bind mount is not writable. On Windows there
    # is no meaningful uid, so the defaults apply.
    if hasattr(os, "getuid"):
        uid, gid = os.getuid(), os.getgid()
        uid_gid = f"\n# Match the in-container user to this host user so the\n# vault bind mount stays writable.\nUID={uid}\nGID={gid}\nFREEHAND_USER={uid}:{gid}\n"
    else:
        uid_gid = ""
    # OC_ENCRYPTION_KEY must be exactly 32 bytes (OpenConnector's contract,
    # per docs/deployment/docker-compose.md), so it is generated as 32 raw
    # bytes and base64-encoded - NOT with token_urlsafe(), which produces a
    # 43-character string that is not 32 bytes of key material.
    oc_encryption = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    return f"""# Auto-generated by scripts/provision_tenant.py for customer '{customer}'.
# Generated {datetime.date.today().isoformat()}.
# These are NOT shared with any other tenant.

# OpenConnector
OC_ADMIN_TOKEN={oc_admin}
OC_RUNTIME_TOKEN={runtime_token}
# Exactly 32 bytes, base64-encoded (openssl rand -base64 32 equivalent).
OC_ENCRYPTION_KEY={oc_encryption}

# Memory: lets this tenant's Hindsight use its FreeHand model.
FREEHAND_LLM_PROXY_TOKEN={llm_proxy_token}

# WhatsApp: shared by this tenant's bridge and FreeHand (settings.json
# bridge_secret). Change both together, or WhatsApp stops working.
BRIDGE_SECRET={bridge_secret or secrets.token_urlsafe(32)}

# FreeHand
OOMOL_CONNECT_CONSOLE_URL={console_url}
# The tenant's public https address. OAuth and Composio callbacks and
# approval links are built from this; behind Caddy, FreeHand cannot work
# it out from the request. Register {{this}}/api/integrations/<service>/callback
# with each OAuth provider.
FREEHAND_PUBLIC_BASE_URL={public_url}{uid_gid}

# Composio settings live in composio.env, not here.
"""


def build_composio_env(customer: str) -> str:
    """Per-customer Composio settings, blank until the customer needs it.

    A Composio API key can act on EVERY account connected in its Composio
    project. So each customer gets their own Composio project and key;
    the operator's own key must never go in here.
    """
    return f"""# Composio for customer '{customer}' (optional).
#
# Leave blank unless this customer connects Facebook or Instagram through
# Composio. If they do, create a Composio project FOR THIS CUSTOMER ONLY
# and use that project's key and auth configs here.
#
# Never paste your own or another customer's key: a Composio key can act
# on every account connected in its project, so a shared key would let
# one tenant's box post as every other tenant.
#
# After editing: docker compose up -d
COMPOSIO_API_KEY=
COMPOSIO_AUTH_CONFIG_FACEBOOK=
COMPOSIO_AUTH_CONFIG_INSTAGRAM=
COMPOSIO_BASE_URL=https://backend.composio.dev
"""


def hash_password() -> tuple[str | None, str]:
    """Return (bcrypt_hash_or_None, plaintext_password).

    Uses Caddy's own `caddy hash-password` so the hash is guaranteed to be
    one Caddy accepts. The plaintext is passed on STDIN, not as a command
    line argument: argv is visible to every user on the box via /proc, and
    this is a multi-tenant VPS. Caddy reads stdin when --plaintext is
    omitted, and requires a trailing newline.

    The stdin write must be BYTES, not text: with text=True Python
    translates "\n" to os.linesep, so on Windows Caddy receives
    "password\r\n" and hashes "password\r" - a hash that does not match
    the password the customer was given.

    Returns None for the hash when the container is not reachable - the
    caller then writes the plaintext to a 0600 file and tells the operator
    to hash it later, so provisioning never blocks on container state.
    """
    password = secrets.token_urlsafe(18)
    try:
        proc = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                CADDY_CONTAINER,
                "caddy",
                "hash-password",
            ],
            # BYTES, not text. With text=True, Python translates "\n" to
            # os.linesep when writing to the pipe - which is "\r\n" on
            # Windows. Caddy then hashes "password\r" instead of
            # "password", so the hash it returns does not match the
            # plaintext we recorded and every customer is locked out.
            # Verified: with text=True the hash MISMATCHES the password;
            # with bytes it MATCHES.
            input=(password + "\n").encode("utf-8"),
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None, password
    if proc.returncode != 0:
        return None, password
    digest = proc.stdout.decode("utf-8", errors="replace").strip()
    if not digest.startswith("$2"):
        return None, password
    return digest, password


def connect_hostname_for(hostname: str) -> str:
    """Default address of a tenant's OpenConnector console."""
    return f"connect.{hostname}" if hostname else ""


def build_caddy_site(
    hostname: str,
    freehand_port: int,
    auth_user: str,
    auth_hash: str,
    log_name: str,
    oc_port: int | None = None,
    connect_hostname: str = "",
) -> str:
    """One Caddy vhost: TLS, limits and an access log in front of FreeHand.

    There's no password in front of FreeHand's own address: its own sign-in
    is the front door (docs/design/hosted-front-door.md). So this is only
    installed once that tenant's FreeHand says it's ready for it (see
    front_door_ready). Everything is passed on except the addresses only
    FreeHand's own parts use: the memory service's way to the AI model
    (/internal/), the WhatsApp bridge's messages, and the key FreeHand
    hands to a console on its own computer. None of those ever comes in
    through Caddy, so they're closed.

    Caddy tells FreeHand the visitor's own address (X-Forwarded-For). With
    no `trusted_proxies` set, as here, it throws away whatever the visitor
    put in that header first, so FreeHand can believe it.

    Caddy obtains a Let's Encrypt certificate for `hostname` automatically.
    The plain-HTTP block redirects to HTTPS, and the catch-all :80 abort in
    the shared Caddyfile stops unknown hosts being served a certificate.

    The upstreams are the tenant's containers by name, over the shared
    freehand-proxy network: freehand-app-<log_name>:8000 and
    freehand-oc-<log_name>:3001 (log_name is the tenant's container
    suffix). Not 127.0.0.1 (Caddy's own loopback, inside its container),
    and not host.docker.internal: the tenant's ports are published on the
    host's 127.0.0.1 only, and on a Linux server host.docker.internal is
    the Docker bridge address, so every request got 502. That only worked
    on Docker Desktop. freehand_port and oc_port stay as arguments: the
    console block is written only when oc_port is given.

    The OpenConnector console gets its own address (connect.<hostname> by
    default), and that one is still behind a password. FreeHand sends
    people there to connect apps such as Slack. The console can't live
    under a path on FreeHand's address: both use /api and the site root.
    Note `basic_auth`, not `basicauth` - the latter is deprecated in Caddy 2
    and logs a deprecation warning on every load.
    """
    app = f"freehand-app-{log_name}:8000"
    console = f"freehand-oc-{log_name}:3001"
    connect_block = ""
    if oc_port and connect_hostname:
        connect_block = f"""
# OpenConnector console: where customers connect apps such as Slack.
# Needs its own DNS record pointing at this box.
http://{connect_hostname} {{
\tredir https://{connect_hostname}{{uri}} 308
}}

https://{connect_hostname} {{
\tbasic_auth {{
\t\t{auth_user} {auth_hash}
\t}}
\treverse_proxy {console}

\tlog {{
\t\toutput file /var/log/caddy/{log_name}-connect.log {{
\t\t\troll_size 10MiB
\t\t\troll_keep 5
\t\t}}
\t}}

\theader {{
\t\tX-Content-Type-Options nosniff
\t\tX-Frame-Options DENY
\t\tReferrer-Policy no-referrer
\t\t-Server
\t}}
}}
"""
    return f"""# Auto-generated by scripts/provision_tenant.py for customer '{hostname}'.
# Include this from the main Caddyfile:  import /etc/caddy/sites/*.site
# Safe to edit by hand afterwards.

http://{hostname} {{
\tredir https://{hostname}{{uri}} 308
}}

https://{hostname} {{
\t# {OPEN_FRONT_DOOR}: there's no password here. Below, what's closed, and
\t# everything else goes to FreeHand.

\t# Only FreeHand's own parts use these, and never through Caddy.
\t@own_parts path /internal /internal/* /api/gateway/whatsapp /api/console-key
\thandle @own_parts {{
\t\trespond 404
\t}}

\t# What strangers can send to is kept small. (FreeHand has its own
\t# limits for everything else.)
\t@from_strangers path /api/sign-in/* /api/helper/pair /api/gateway/telegram /api/gateway/slack
\trequest_body @from_strangers {{
\t\tmax_size 1MB
\t}}

\t# The FreeHand Helper's connection (docs/design/computer-helper.md) is
\t# a WebSocket that stays open, so no proxy timeouts here.
\thandle /api/helper/connect {{
\t\treverse_proxy {app}
\t}}

\thandle {{
\t\treverse_proxy {app} {{
\t\t\t# Agent actions can be slow; don't let the proxy cut them off.
\t\t\ttransport http {{
\t\t\t\tread_timeout 300s
\t\t\t\twrite_timeout 300s
\t\t\t}}
\t\t}}
\t}}

\t# Per-tenant access log - who hit this tenant, when, and what they asked
\t# for. This is the audit trail a leak test needs.
\tlog {{
\t\toutput file /var/log/caddy/{log_name}.log {{
\t\t\troll_size 10MiB
\t\t\troll_keep 5
\t\t}}
\t}}

\theader {{
\t\tX-Content-Type-Options nosniff
\t\tX-Frame-Options DENY
\t\tReferrer-Policy no-referrer
\t\t-Server
\t}}
}}
{connect_block}"""


def build_caddy_main() -> str:
    """The shared Caddyfile that imports every tenant vhost.

    `auto_https` is deliberately NOT disabled. Turning it off globally
    suppresses automatic certificate issuance for EVERY site, including
    named vhosts - Caddy's own `adapt` output shows
    `automatic_https: {disable: true}` and no TLS automation policies. The
    per-tenant sites use explicit `https://` addresses, so Caddy issues and
    renews their certificates on its own.

    The `:80` catch-all aborts requests for hosts we do not know, so an
    unknown hostname never gets a certificate.
    """
    return (
        "{\n"
        "\t# Shared Caddyfile - generated once, then hand-edited.\n"
        "\t# auto_https stays ON so named tenant vhosts get real certificates.\n"
        "}\n\n"
        ":80 {\n"
        "\t# Catch-all so an unknown host doesn't silently get a cert.\n"
        "\tabort\n"
        "}\n\n"
        "import /etc/caddy/sites/*.site\n"
    )


def build_summary(
    customer: str,
    freehand_port: int,
    oc_port: int,
    vault: Path,
    hostname: str,
    auth_user: str,
    hashed: bool,
    connect_hostname: str = "",
) -> str:
    url_line = (
        f"- URL: https://{hostname}"
        if hostname
        else "- URL: (no hostname set - re-provision with --hostname to get TLS)"
    )
    connect_section = (
        f"""
## DNS: two records

Point BOTH of these at this box, or connecting apps won't work:

    {hostname}
    {connect_hostname}   (the OpenConnector console, behind the password)
"""
        if hostname and connect_hostname
        else ""
    )
    auth_note = (
        "- Auth: FreeHand's own sign-in. The user and password (its bcrypt hash is in "
        "Caddyfile.site) are only for the connect address"
        if hashed
        else "- Auth: PLAINTEXT password written to vault/basic-auth.txt "
        "(hash it before exposing this tenant)"
    )
    return f"""# FreeHand tenant: {customer}

Provisioned {datetime.date.today().isoformat()}.

- FreeHand port: {freehand_port}
- OpenConnector port: {oc_port}
{url_line}
- Auth user: {auth_user}
{auth_note}
- Vault directory: {vault}
- Encryption key: {vault / 'encryption.key'} (BACK THIS UP)

FreeHand's port is bound to 127.0.0.1 only. The Caddy vhost is the only
route in.
{connect_section}
## Composio (only if this customer uses it)

Put THIS customer's own Composio project key in `composio.env`, then run
`docker compose up -d`. Never use your own or a shared key.

## Start

    cd {tenant_dir(customer)}
    docker compose up -d

(It joins the `{PROXY_NETWORK}` network, which `--setup-proxy` makes once
per server.)

## If the owner can't sign in

Their first sign-in link works once, within {FIRST_LINK_DAYS} days. If it ran out, or
their browser has forgotten them and no code can reach them, make a new
link (it works once, within {NEW_LINK_HOURS} hours) and send it to them privately:

    python scripts/provision_tenant.py --sign-in-link {customer}

## Put its address on the internet

--start does this. Otherwise, once it's running:

    python scripts/provision_tenant.py --open-front-door {customer}

It checks that this FreeHand's own sign-in is ready to be the front door,
and only then adds its address to Caddy.

## Stop

    cd {tenant_dir(customer)}
    docker compose down

## Destroy (data loss!)

    python scripts/provision_tenant.py --destroy {customer} --confirm

## Critical: back up the encryption key

The key at `{vault / 'encryption.key'}` decrypts this customer's OAuth tokens
and credentials. Without it, a lost vault is permanently unreadable. A copy
was written to:

    {BACKUP_ROOT / customer / 'encryption.key'}

Store that copy somewhere Tracy controls, not only on this box.
"""


def build_welcome(hostname: str, auth_user: str, password: str = "", link: str = "",
                  owner_name: str = "", owner_email: str = "") -> str:
    """The message to send a new client, in plain words: where their
    FreeHand is, how to sign in, what happens the first time, and the
    FreeHand app for help on their own computer. Without ``password`` or
    ``link`` it says they come separately (WELCOME.txt is kept that way;
    only the hash of each is stored). ``owner_email`` is given only when a
    code can be sent there."""
    address = f"https://{hostname}" if hostname else "(its web address, once it has one)"
    secret = password or "(I'll send it to you separately)"
    first_link = link or "(I'll send it to you separately)"
    if owner_email:
        way_back = f"""FreeHand remembers the device you signed in on. If it ever asks you to
sign in, type your email address, {owner_email},
and press Send me a code. The code comes to you by email; look in the
junk folder too. If that doesn't work, reply to this message and I'll
send a new link."""
    else:
        way_back = """FreeHand remembers the device you signed in on. If it ever asks you to
sign in and you can't, reply to this message and I'll send a new link."""
    return f"""Subject: Your FreeHand is ready

Hello{' ' + owner_name if owner_name else ''},

Your own FreeHand is ready. FreeHand is an assistant you talk to in your
own words: it can answer questions, read and write emails, keep your
diary and remind you of things.

The first time, open it with this link. It signs you in:
  {first_link}

The link works once, within {FIRST_LINK_DAYS} days. Keep it to yourself: whoever
opens it is signed in as you. After that, FreeHand is here:  {address}

The first time, FreeHand asks your name and helps you choose how it
thinks. The free choice works well to start with; it explains each
step. After that, just type (or say) what you'd like.

{way_back}

When you connect another app to FreeHand, your browser may ask for a user
name and password. They're only for that:
  User name:  {auth_user}
  Password:   {secret}

To let FreeHand help on your own Windows computer too (optional):
  1. Download the FreeHand app: {APP_DOWNLOAD}
  2. Open it. If Windows says "Windows protected your PC", choose
     More info, then Run anyway.
  3. When it asks where FreeHand runs, choose "Somewhere else".
  4. In FreeHand, open Help on my computer and press Add a computer.

Your FreeHand and everything in it is yours alone: nobody else's
FreeHand can see it.

If anything isn't clear, just reply to this message.
"""


def compose_in(customer: str, *args: str, timeout: int = 3600) -> subprocess.CompletedProcess:
    """Run ``docker compose ARGS`` in a tenant's directory."""
    return subprocess.run(
        ["docker", "compose", *args], cwd=str(tenant_dir(customer)),
        capture_output=True, text=True, check=False, timeout=timeout,
    )


def wait_until_answering(port: int, seconds: int = 300) -> bool:
    """Does the tenant's FreeHand answer on its loopback port yet?"""
    import time
    import urllib.request
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/page-version", timeout=5) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(3)
    return False


def start_tenant(customer: str, port: int) -> bool:
    """Download (or update) a tenant's images and start it. True once it
    answers."""
    ensure_proxy_network()
    log("\nDownloading FreeHand's images (the first time is about 1.8 GB)...")
    pulled = compose_in(customer, "pull", "--quiet")
    if pulled.returncode != 0:
        raise ProvisionError("The images couldn't be downloaded:\n" + (pulled.stderr or pulled.stdout)[-800:])
    log("Starting it...")
    up = compose_in(customer, "up", "-d", timeout=900)
    if up.returncode != 0:
        raise ProvisionError("It didn't start:\n" + (up.stderr or up.stdout)[-800:])
    if wait_until_answering(port):
        log(f"It's running (127.0.0.1:{port}).")
        return True
    log(f"It started, but isn't answering on 127.0.0.1:{port} yet. "
        f"'docker compose logs freehand' in {tenant_dir(customer)} says why.")
    return False


def _docker(*args: str, timeout: int = 60) -> subprocess.CompletedProcess | None:
    """Run ``docker ARGS``; None when Docker isn't there at all."""
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True,
                              check=False, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None


def caddy_running() -> bool:
    """Is the server's shared Caddy (caddy/compose.yml) running?"""
    proc = _docker("inspect", "-f", "{{.State.Running}}", CADDY_CONTAINER)
    return bool(proc and proc.returncode == 0 and proc.stdout.strip() == "true")


def ensure_proxy_network() -> bool:
    """Make the shared freehand-proxy network if it isn't there yet."""
    found = _docker("network", "inspect", PROXY_NETWORK)
    if found is None:
        return False
    if found.returncode == 0:
        return True
    made = _docker("network", "create", PROXY_NETWORK)
    if made is not None and made.returncode == 0:
        log(f"Made the shared network '{PROXY_NETWORK}'.")
        return True
    return False


def setup_proxy() -> int:
    """Once per server: the shared network and the one Caddy in front of
    every tenant (caddy/compose.yml). It needs nothing from FreeHand's own
    settings. Safe to run again."""
    if not ensure_proxy_network():
        log(f"ERROR: couldn't make the Docker network '{PROXY_NETWORK}'. Is Docker running?")
        return 2
    (CADDY_DIR / "sites").mkdir(parents=True, exist_ok=True)
    main = CADDY_DIR / "Caddyfile"
    if not main.exists():
        main.write_text(build_caddy_main(), encoding="utf-8")
    log("Starting Caddy (it answers on ports 80 and 443)...")
    up = subprocess.run(["docker", "compose", "-f", str(CADDY_DIR / "compose.yml"), "up", "-d"],
                        capture_output=True, text=True, check=False, timeout=900)
    if up.returncode != 0:
        log("ERROR: Caddy didn't start:\n" + (up.stderr or up.stdout)[-800:])
        return 2
    if not caddy_running():
        log(f"ERROR: Caddy started but isn't running. 'docker logs {CADDY_CONTAINER}' says why.")
        return 2
    log("Caddy is running. Now set up a client with --customer ... --start.")
    return 0


def reload_caddy() -> tuple[bool, str]:
    """Check Caddy's configuration, then load it. (ok, Caddy's message)."""
    for action in ("validate", "reload"):
        proc = _docker("exec", CADDY_CONTAINER, "caddy", action, "--config", "/etc/caddy/Caddyfile")
        if proc is None or proc.returncode != 0:
            return False, ((proc.stderr or proc.stdout) if proc else "Docker isn't available")[-600:]
    return True, ""


def install_site(customer: str, hostname: str) -> bool:
    """Put a tenant's Caddyfile.site where Caddy reads it, and reload. If
    Caddy refuses it, it's taken out again so the other tenants' sites
    keep working."""
    site = CADDY_DIR / "sites" / f"{hostname}.site"
    site.parent.mkdir(parents=True, exist_ok=True)
    before = site.read_bytes() if site.exists() else None
    shutil.copyfile(tenant_dir(customer) / "Caddyfile.site", site)
    ok, why = reload_caddy()
    if ok:
        log(f"Caddy now serves https://{hostname} (once its DNS points here).")
        return True
    if before is None:
        site.unlink(missing_ok=True)
    else:
        site.write_bytes(before)
    reload_caddy()
    log("Caddy didn't accept the site, so it was "
        f"{'taken out again' if before is None else 'put back as it was'}:\n{why}")
    return False


def front_door_ready(port: int, seconds: int = 30) -> bool:
    """Does the tenant's FreeHand say its own sign-in can be the front door?
    One from before Dec 2026 doesn't: its sign-in screen listed everyone.
    Nor does one that isn't told it's behind Caddy, or can't find it."""
    import time
    import urllib.request
    deadline = time.monotonic() + seconds
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
                said = json.loads(r.read())
            if said.get("front_door") is True:
                return True
            if "front_door" not in said:
                return False
        except (OSError, ValueError, AttributeError):
            pass
        if time.monotonic() > deadline:
            return False
        time.sleep(3)


NOT_READY = ("This FreeHand isn't ready to face the internet without a password in front of it, "
             "so {what}. It needs a newer version of FreeHand. When there is one, run:\n"
             "  python3 scripts/provision_tenant.py --open-front-door {customer}")


def open_front_door(customer: str) -> int:
    """Put a tenant's address on the internet with FreeHand's own sign-in as
    its front door. Also moves over one whose address still has the
    password in front of it. Safe to run again."""
    meta = load_tenants().get(customer)
    if meta is None:
        raise ProvisionError(f"There's no tenant called '{customer}' under {TENANTS_ROOT}.")
    base, port = meta["path"], meta["freehand_port"]
    hostname = meta["hostname"].split("://", 1)[-1].strip("/")
    kept = base / "Caddyfile.site"
    if not hostname or not port or not kept.exists():
        raise ProvisionError(f"'{customer}' has no web address (or no Caddyfile.site), so there's no front door to open.")
    if not caddy_running():
        raise ProvisionError("The server's Caddy isn't running. Run this first:\n"
                             "  python3 scripts/provision_tenant.py --setup-proxy")
    old = kept.read_text(encoding="utf-8")
    login = re.search(r"basic_auth \{\s*(\S+) (\$2\S+)", old)
    if not login:
        raise ProvisionError(f"The user name and password for the connect address aren't in {kept}, "
                             "so it can't be written again. Nothing was changed.")
    connect = [h for h in re.findall(r"^https://(\S+) \{", old, re.M) if h != hostname]

    compose = base / "compose.yml"
    now = compose.read_text(encoding="utf-8")
    new = bring_compose_up_to_date(now)
    if new != now:
        (base / "compose.yml.before").write_text(now, encoding="utf-8")
        compose.write_text(new, encoding="utf-8")
    if not start_tenant(customer, port) or not front_door_ready(port):
        raise ProvisionError(NOT_READY.format(what="its address was left as it was", customer=customer))

    site = build_caddy_site(hostname, port, login[1], login[2], container_suffix(customer),
                            port + 1, connect[0] if connect else "")
    if site != old:
        (base / "Caddyfile.site.before").write_text(old, encoding="utf-8")
        kept.write_text(site, encoding="utf-8")
    if not install_site(customer, hostname):
        kept.write_text(old, encoding="utf-8")
        return 1
    log("There's no password in front of it any more: people sign in to FreeHand itself.")
    if site != old:
        log(f"What was there before is in {base / 'Caddyfile.site.before'}.")
    log("If the owner can't get in, make them a link:")
    log(f"  python3 scripts/provision_tenant.py --sign-in-link {customer}")
    return 0


def update(target: str) -> int:
    """Update one tenant (or every tenant, with "all") to the newest images.
    Their data stays."""
    tenants = load_tenants()
    names = sorted(tenants) if target == "all" else [normalise_customer(target)]
    if not names:
        log(f"No tenants under {TENANTS_ROOT}.")
        return 0
    failed = 0
    for name in names:
        if name not in tenants:
            log(f"No tenant '{name}' at {tenant_dir(name)}.")
            failed += 1
            continue
        log(f"\n{name}:")
        try:
            if not start_tenant(name, tenants[name]["freehand_port"] or 0):
                failed += 1
        except ProvisionError as exc:
            log(f"  ERROR: {exc}")
            failed += 1
    return 1 if failed else 0


def provision(
    customer: str,
    hostname: str,
    freehand_port: int,
    dry_run: bool,
    auth_user: str,
    connect_hostname: str = "",
    start: bool = False,
    from_source: bool = False,
    owner_name: str = "",
    owner_email: str = "",
) -> int:
    oc_port = freehand_port + 1
    if hostname and not connect_hostname:
        connect_hostname = connect_hostname_for(hostname)
    if not hostname:
        connect_hostname = ""

    existing = load_tenants()
    if customer in existing:
        raise ProvisionError(
            f"Tenant '{customer}' already exists at {existing[customer]['path']}.\n"
            "Use a different --customer name, or --destroy it first."
        )

    assert_ports_free(customer, freehand_port, oc_port)

    base = tenant_dir(customer)
    vault = base / "vault"
    key = Fernet.generate_key().decode()

    console_url = (
        f"https://{connect_hostname}" if connect_hostname else f"http://127.0.0.1:{oc_port}"
    )

    plan = [
        f"customer:    {customer}",
        f"tenant dir:  {base}",
        f"vault:       {vault}",
        f"freehand:    127.0.0.1:{freehand_port} (loopback only)",
        f"openconn:    127.0.0.1:{oc_port} (loopback only)",
        f"hostname:    {hostname or '(none - no TLS, no auth vhost)'}",
        f"connect:     {connect_hostname or '(none)'} (OpenConnector console)",
        f"auth user:   {auth_user}",
        f"owner:       {owner_name or '(no name given)'}, {owner_email or 'no email address'}",
        f"mailbox:     {MAIL_FILE if MAIL_FILE.exists() else 'none (--setup-mail), so no sign-in codes by email'}",
        "fernet key:  generated (never printed)",
        f"backups to:  {BACKUP_ROOT / customer}",
        f"compose:     {base / 'compose.yml'} (self-contained)",
        f"images:      {'built from this checkout' if from_source else 'published (FREEHAND_VERSION, default latest)'}",
        f"start:       {'yes, and wait for it to answer' if start else 'no (docker compose up -d later)'}",
    ]
    if dry_run:
        log("DRY RUN - nothing written.\nPlan:")
        for line in plan:
            log(f"  {line}")
        return 0

    # On the server for real: the client's password is made by Caddy, and
    # their site is added to Caddy, so it must be running first. Checked
    # before anything is written, so there's nothing to undo.
    if start and hostname and not caddy_running():
        raise ProvisionError(
            "The server's Caddy isn't running, and it's needed to set up the "
            "client's password and address. Run this once first:\n"
            "  python3 scripts/provision_tenant.py --setup-proxy"
        )

    log("Provisioning FreeHand tenant...\n")
    for line in plan:
        log(f"  {line}")

    vault.mkdir(parents=True, exist_ok=True)

    # 1. Encryption key, written before first boot so it is never
    #    auto-generated into a log or a race between two containers.
    write_secret_file(vault / "encryption.key", key)

    # 2. Immediate operator-side backup. The vault copy alone is not a
    #    backup: losing the box loses both.
    backup = BACKUP_ROOT / customer
    backup.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backup, 0o700)
    except OSError:
        pass
    write_secret_file(backup / "encryption.key", key)

    # 3. Settings skeleton. The customer supplies their own LLM key.
    # One secret, shared by this tenant's FreeHand and WhatsApp bridge.
    bridge_secret = secrets.token_urlsafe(32)
    settings = build_settings("openai", "gpt-4o-mini", "", bridge_secret, owner_name, owner_email)
    write_secret_file(vault / "settings.json", json.dumps(settings, indent=2))

    # 3b. The owner's first sign-in link. Without it they'd stop at the
    #     sign-in screen: nobody is signed in yet to make them one.
    link_token, link_expires = make_sign_in_link(vault, FIRST_LINK_DAYS * 24)
    first_link = sign_in_address(
        f"https://{hostname}" if hostname else f"http://127.0.0.1:{freehand_port}", link_token)

    # 4. Per-customer secrets.
    public_url = f"https://{hostname}" if hostname else ""
    write_secret_file(base / ".env", build_env(customer, oc_port, console_url, public_url, bridge_secret))
    write_secret_file(base / "composio.env", build_composio_env(customer))

    # 5. Self-contained compose file. See build_compose() for why this is
    #    not an override of the repo's compose.yml.
    (base / "compose.yml").write_text(
        build_compose(customer, freehand_port, oc_port, REPO_ROOT, from_source),
        encoding="utf-8",
    )

    # 6. Auth + Caddy vhost, only when a hostname is available (TLS needs a
    #    real domain; Caddy cannot obtain a cert for an IP or bare hostname).
    auth_hash, auth_password = hash_password()
    hashed = auth_hash is not None
    if hostname:
        if hashed:
            (base / "Caddyfile.site").write_text(
                build_caddy_site(
                    hostname,
                    freehand_port,
                    auth_user,
                    auth_hash or "",
                    container_suffix(customer),
                    oc_port,
                    connect_hostname,
                ),
                encoding="utf-8",
            )
        else:
            # Caddy unavailable: persist the plaintext so the operator can
            # hash it once the container is up. Never lose the credential.
            write_secret_file(
                vault / "basic-auth.txt",
                f"{auth_user}:{auth_password}\n",
            )
            log(
                "\n  NOTE: Caddy container not reachable, so the password was "
                "not hashed."
            )
            log(
                "        Plaintext saved to "
                f"{vault / 'basic-auth.txt'} (owner-only on the VPS; see the"
            )
            log(
                "        permission warning above if you staged this on Windows)."
            )
            log("        This tenant has no Caddy site yet. It's new, so nothing")
            log("        is lost by starting again: run --setup-proxy, then")
            log(f"        --destroy {customer} --confirm, then provision it again.")
    else:
        auth_password = ""

    # 7. Operator summary.
    (base / "TENANT.md").write_text(
        build_summary(
            customer,
            freehand_port,
            oc_port,
            vault,
            hostname,
            auth_user,
            hashed and bool(hostname),
            connect_hostname,
        ),
        encoding="utf-8",
    )

    # 8. The welcome message for the client. Kept without the password
    #    (only its hash is stored); the one printed below has it.
    code_to = owner_email if MAIL_FILE.exists() else ""
    (base / "WELCOME.txt").write_text(
        build_welcome(hostname, auth_user, owner_name=owner_name, owner_email=code_to), encoding="utf-8")

    try:
        os.chmod(vault, 0o700)
    except OSError:
        pass

    if start:
        start_tenant(customer, freehand_port)
        if hostname and hashed:
            if front_door_ready(freehand_port):
                install_site(customer, hostname)
            else:
                log("\nNOTE: " + NOT_READY.format(what="its address isn't on the internet yet", customer=customer))
        log("\nDone.")
    else:
        log("\nDone. Nothing is running yet. To start it:\n")
        log(f"  cd {base}")
        log("  docker compose up -d")
        if hostname and hashed:
            log("Then put its address on the internet, from FreeHand's folder:")
            log(f"  python3 scripts/provision_tenant.py --open-front-door {customer}")
    log("\nThe encryption key was written to:")
    log(f"  {vault / 'encryption.key'}")
    log(f"  {backup / 'encryption.key'}")

    if hostname and hashed:
        log(f"\nThe client's FreeHand:\n  https://{hostname}")
        log(f"For connecting apps only (https://{connect_hostname}):\n  user: {auth_user}")
        log(f"  pass: {auth_password}")
        log("\nThis password is shown ONCE. Hand it over now; only the hash")
        log("is stored.")
    elif hostname:
        log(f"\nCustomer sign-in: https://{hostname} (password not hashed - see note above)")

    log("\nThe owner's first sign-in link (they need it to get past FreeHand's")
    log("own sign-in screen the first time):")
    log(f"  {first_link}")
    log(f"It works once, within {FIRST_LINK_DAYS} days (until {link_expires:%Y-%m-%d %H:%M} UTC), and is")
    log("shown ONCE. If it runs out or gets lost, make another:")
    log(f"  python3 scripts/provision_tenant.py --sign-in-link {customer}")

    if not code_to:
        missing = ["the server has no mailbox yet (--setup-mail)"] if not MAIL_FILE.exists() else []
        if not owner_email:
            missing.append("no --owner-email was given (they can add it on the People page)")
        log("\nIf their browser forgets them, FreeHand can't send them a code by email:")
        log("  " + ", and\n  ".join(missing) + ".")

    if connect_hostname:
        log(f"\nDNS: point both {hostname} and {connect_hostname} at this box.")

    log("\nBack up the second key copy somewhere Tracy controls before the")
    log("customer connects a real account.")

    if hostname:
        log("\n" + "-" * 70)
        log("The message to send the client (also saved, without the password")
        log(f"or the link, as {base / 'WELCOME.txt'}):\n")
        log(build_welcome(hostname, auth_user, auth_password if hashed else "", first_link,
                          owner_name, code_to))
        log("-" * 70)
    return 0


def stop_containers(customer: str) -> None:
    """Bring the tenant's containers down before removing their files.

    Without this, `docker compose down` is never run, so the containers keep
    running with a bind mount pointing at a directory we are about to delete.
    Docker then recreates the path as an empty directory, and the customer
    loses their data to a silent-looking rm.
    """
    base = tenant_dir(customer)
    if not (base / "compose.yml").exists():
        return
    try:
        subprocess.run(
            ["docker", "compose", "down", "--remove-orphans"],
            cwd=str(base),
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        log("  WARNING: could not run 'docker compose down' - stop the")
        log("           containers by hand before deleting their data.")


def destroy(customer: str, confirm: bool) -> int:
    base = tenant_dir(customer)
    if not base.exists():
        log(f"No tenant '{customer}' at {base}.")
        return 1
    if not confirm:
        log(f"Refusing to destroy {base} without --confirm.")
        log("This deletes the vault, the encryption key, and all customer data.")
        return 1

    stop_containers(customer)
    hostname = load_tenants().get(customer, {}).get("hostname", "")
    hostname = hostname.split("://", 1)[-1].strip("/")
    shutil.rmtree(base)

    # Its address stops being served too.
    site = CADDY_DIR / "sites" / f"{hostname}.site" if hostname else None
    if site and site.exists():
        site.unlink()
        if caddy_running():
            reload_caddy()
        log(f"Removed its Caddy site ({hostname}).")

    # Remove the per-tenant OC, memory and WhatsApp volumes too; they hold
    # that customer's OpenConnector state, memories and WhatsApp link,
    # outside the tenant directory.
    safe = container_suffix(customer)
    for volume in (f"freehand-oc-data-{safe}", f"freehand-hindsight-data-{safe}",
                   f"freehand-whatsapp-{safe}", f"freehand-projects-{safe}", f"freehand-workbench-key-{safe}"):
        try:
            subprocess.run(
                ["docker", "volume", "rm", "-f", volume],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            pass

    backup = BACKUP_ROOT / customer
    if backup.exists():
        log(f"NOTE: key backup left in place at {backup}")
        log("      Delete it manually once you have another copy.")
    log(f"Destroyed {base}.")
    return 0


def list_tenants() -> int:
    tenants = load_tenants()
    if not tenants:
        log(f"No tenants under {TENANTS_ROOT}.")
        return 0
    log(f"Tenants under {TENANTS_ROOT}:\n")
    for name, meta in tenants.items():
        port = meta["freehand_port"] or "?"
        running = (
            "running"
            if meta["freehand_port"] and port_in_use(meta["freehand_port"])
            else "stopped"
        )
        key = "key ok" if meta["vault_exists"] else "NO KEY"
        # Three distinct auth states, not two. "hash pending" means a
        # hostname was requested but Caddy wasn't reachable to hash the
        # password — reporting that as "no vhost" hides a half-finished
        # tenant that must not be exposed yet.
        if meta["caddy_site"]:
            site = (meta["path"] / "Caddyfile.site").read_text(encoding="utf-8", errors="replace")
            auth = "own sign-in" if OPEN_FRONT_DOOR in site else "password in front (--open-front-door)"
        elif (meta["path"] / "vault" / "basic-auth.txt").exists():
            auth = "HASH PENDING"
        elif meta["hostname"]:
            auth = "auth missing"
        else:
            auth = "no hostname"
        host = meta["hostname"] or "-"
        log(f"  {name:<22} {str(port):<6} {running:<8} {key:<8} {auth:<9} {host}")
    log(f"\n  {len(tenants)} tenant(s).")
    log(f"  Mailbox for sign-in codes: {MAIL_FILE if MAIL_FILE.exists() else 'none yet (--setup-mail)'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Provision a per-customer FreeHand instance.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--customer", help="Customer name (e.g. acme)")
    parser.add_argument(
        "--hostname",
        help="Public hostname for TLS + auth, e.g. acme.example.com",
    )
    parser.add_argument(
        "--connect-hostname",
        help="Address for the OpenConnector console (default connect.<hostname>)",
    )
    parser.add_argument(
        "--auth-user", default="tenant", help="Basic-auth username"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_BASE_PORT,
        help=f"FreeHand port (default {DEFAULT_BASE_PORT}); "
        "OpenConnector gets port+1",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the plan without writing anything",
    )
    parser.add_argument(
        "--start",
        action="store_true",
        help="Download the images and start the tenant straight away",
    )
    parser.add_argument(
        "--from-source",
        action="store_true",
        help="Build FreeHand from this checkout instead of the published images",
    )
    parser.add_argument(
        "--update",
        metavar="CUSTOMER",
        help='Update a tenant to the newest images ("all" for every tenant)',
    )
    parser.add_argument(
        "--setup-proxy",
        action="store_true",
        help="Once per server: the shared network and Caddy (caddy/compose.yml)",
    )
    parser.add_argument(
        "--setup-mail",
        action="store_true",
        help="Once per server: the mailbox every client's sign-in codes come from",
    )
    parser.add_argument(
        "--owner-name",
        help="The client's own name, as they'll type it to sign in",
    )
    parser.add_argument(
        "--owner-email",
        help="The client's email address, where a sign-in code can be sent",
    )
    parser.add_argument(
        "--sign-in-link",
        metavar="CUSTOMER",
        help="A new one-time sign-in link for a tenant's owner who can't get in",
    )
    parser.add_argument(
        "--open-front-door",
        metavar="CUSTOMER",
        help="Put a tenant's address on the internet with FreeHand's own sign-in, "
        "or take the password off one that has it in front",
    )
    parser.add_argument("--list", action="store_true", help="List tenants")
    parser.add_argument("--destroy", metavar="CUSTOMER", help="Destroy a tenant")
    parser.add_argument(
        "--confirm", action="store_true", help="Required with --destroy"
    )
    args = parser.parse_args()

    if args.list:
        return list_tenants()

    if args.setup_proxy:
        return setup_proxy()

    if args.setup_mail:
        try:
            return setup_mail()
        except ProvisionError as exc:
            log(f"ERROR: {exc}")
            return 2
        except (EOFError, KeyboardInterrupt):
            log("\nStopped. Nothing was changed.")
            return 2

    if args.sign_in_link:
        try:
            return new_sign_in_link(normalise_customer(args.sign_in_link))
        except ProvisionError as exc:
            log(f"ERROR: {exc}")
            return 2

    if args.open_front_door:
        try:
            return open_front_door(normalise_customer(args.open_front_door))
        except ProvisionError as exc:
            log(f"ERROR: {exc}")
            return 2

    if args.update:
        try:
            return update(args.update)
        except ProvisionError as exc:
            log(f"ERROR: {exc}")
            return 2

    if args.destroy:
        try:
            return destroy(normalise_customer(args.destroy), args.confirm)
        except ProvisionError as exc:
            log(f"ERROR: {exc}")
            return 2

    if not args.customer:
        parser.error("--customer is required (or use --list / --destroy)")

    try:
        customer = normalise_customer(args.customer)
        hostname = normalise_hostname(args.hostname)
        connect_hostname = normalise_hostname(args.connect_hostname)
        owner_name, owner_email = clean_owner(args.owner_name, args.owner_email)
        if connect_hostname and connect_hostname == hostname:
            raise ProvisionError(
                "--connect-hostname must differ from --hostname: the "
                "OpenConnector console needs its own address."
            )
        return provision(
            customer, hostname, args.port, args.dry_run, args.auth_user,
            connect_hostname, args.start, args.from_source, owner_name, owner_email,
        )
    except ProvisionError as exc:
        log(f"ERROR: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())