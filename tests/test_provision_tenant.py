"""Tests for scripts/provision_tenant.py.

These cover the behaviours that were wrong in the first draft of the
script and would silently break a multi-tenant box:

- Each tenant's compose file must be SELF-CONTAINED. The first draft
  wrote a `compose.override.yml` that had to be merged with the repo's
  `compose.yml`; compose MERGES `ports` lists rather than replacing them,
  so every tenant ended up also binding port 8000 and 3001 and the second
  tenant to come up collided with the first.
- The build context must point at the repo checkout (which has the
  Dockerfile), not at the empty tenant directory.
- Passwords must not be passed to `caddy hash-password` as argv.
- The Fernet key must be 0600 from the instant it exists, not after a
  chmod.
- `auto_https off` in the shared Caddyfile suppresses certificate
  issuance for every named vhost.
- `basicauth` is deprecated in Caddy 2; `basic_auth` is correct.
- Non-ASCII customer names produce illegal Docker container names.
- `--destroy` must stop the containers before deleting their files.

The module under test is a script, not a package, so it is loaded by
path. Docker-dependent behaviour is exercised by inspecting the GENERATED
files (and, where available, by running `docker compose config`); no test
here starts a container.
"""

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "provision_tenant.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("provision_tenant", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["provision_tenant"] = module
    spec.loader.exec_module(module)
    return module


pt = _load_module()


# ── normalise_customer ──────────────────────────────────────────────────


class TestNormaliseCustomer:
    def test_spaces_become_hyphens(self):
        assert pt.normalise_customer("Acme Corp") == "acme-corp"

    def test_lowercases_and_strips(self):
        assert pt.normalise_customer("  ACME  ") == "acme"

    def test_collapses_repeated_separators(self):
        assert pt.normalise_customer("a---b") == "a-b"

    def test_empty_is_rejected(self):
        with pytest.raises(pt.ProvisionError, match="no usable characters"):
            pt.normalise_customer("   ")

    def test_punctuation_only_is_rejected(self):
        with pytest.raises(pt.ProvisionError, match="no usable characters"):
            pt.normalise_customer("!!!@@@")

    def test_overlong_is_rejected(self):
        with pytest.raises(pt.ProvisionError, match="too long"):
            pt.normalise_customer("a" * 41)

    def test_non_ascii_is_stripped(self):
        # `str.isalnum()` is Unicode-aware, so "café" would otherwise pass
        # through and produce a container name Docker rejects.
        assert pt.normalise_customer("café") == "caf"

    def test_path_traversal_cannot_escape(self, tmp_path, monkeypatch):
        # Traversal segments become hyphens, so the result is always a
        # single path component under TENANTS_ROOT. A name made only of
        # separators is rejected outright.
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        for raw in ("../../etc", "C:/Windows", "a/b"):
            cleaned = pt.normalise_customer(raw)
            assert "/" not in cleaned
            assert "\\" not in cleaned
            assert ".." not in cleaned
            # The resolved path must stay under TENANTS_ROOT.
            resolved = (tmp_path / cleaned).resolve()
            assert tmp_path.resolve() in resolved.parents

    def test_dot_dot_alone_is_rejected(self):
        with pytest.raises(pt.ProvisionError, match="no usable characters"):
            pt.normalise_customer("..")

    def test_result_is_always_docker_safe(self):
        for raw in ("Acme Corp", "café", "Ünïcode Ltd", "a.b", "x"):
            suffix = pt.container_suffix(pt.normalise_customer(raw))
            assert re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", suffix), raw


# ── container_suffix ────────────────────────────────────────────────────


class TestContainerSuffix:
    def test_hyphens_become_underscores(self):
        assert pt.container_suffix("acme-corp") == "acme_corp"

    def test_rejects_illegal_docker_name(self):
        with pytest.raises(pt.ProvisionError, match="legal Docker name"):
            pt.container_suffix("bad name")


# ── normalise_hostname ──────────────────────────────────────────────────


class TestNormaliseHostname:
    def test_valid_hostname(self):
        assert pt.normalise_hostname("Acme.Example.COM") == "acme.example.com"

    def test_trailing_dot_stripped(self):
        assert pt.normalise_hostname("acme.example.com.") == "acme.example.com"

    def test_none_means_no_vhost(self):
        assert pt.normalise_hostname(None) == ""
        assert pt.normalise_hostname("") == ""

    def test_bare_hostname_rejected(self):
        # Caddy cannot issue a certificate without a real domain.
        with pytest.raises(pt.ProvisionError, match="not a valid hostname"):
            pt.normalise_hostname("localhost")

    def test_ip_rejected(self):
        # An IPv4 passes the FQDN regex, but Caddy cannot obtain a
        # Let's Encrypt certificate for an IP address.
        with pytest.raises(pt.ProvisionError, match="is an IP address"):
            pt.normalise_hostname("127.0.0.1")

    def test_ipv6_rejected(self):
        with pytest.raises(pt.ProvisionError):
            pt.normalise_hostname("2001:db8::1")


# ── write_secret_file ───────────────────────────────────────────────────


class TestWriteSecretFile:
    def test_writes_content(self, tmp_path):
        target = tmp_path / "secret.txt"
        pt.write_secret_file(target, "hunter2")
        assert target.read_text(encoding="utf-8") == "hunter2"

    @pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
    def test_mode_is_0600_at_creation(self, tmp_path, monkeypatch):
        """The key must never be readable by others, not even briefly.

        write_text() then chmod() leaves a window where the file has the
        process umask (0644 on a typical box). os.open() with the mode
        closes that window, so this test watches the mode DURING the
        write rather than after it.
        """
        target = tmp_path / "encryption.key"
        observed = []
        real_open = os.open

        def spy(path, flags, mode=0o777, *args, **kwargs):
            fd = real_open(path, flags, mode, *args, **kwargs)
            observed.append(os.stat(path).st_mode & 0o777)
            return fd

        monkeypatch.setattr(os, "open", spy)
        pt.write_secret_file(target, "key-material")

        assert observed, "os.open was never called"
        assert all(m == 0o600 for m in observed), observed
        assert target.stat().st_mode & 0o777 == 0o600

    @pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
    def test_overwrites_existing_file_and_re_tightens_mode(self, tmp_path):
        target = tmp_path / "encryption.key"
        target.write_text("old", encoding="utf-8")
        os.chmod(target, 0o644)
        pt.write_secret_file(target, "new")
        assert target.read_text(encoding="utf-8") == "new"
        assert target.stat().st_mode & 0o777 == 0o600


# ── build_compose ───────────────────────────────────────────────────────


class TestBuildCompose:
    @pytest.fixture
    def compose(self, tmp_path):
        return pt.build_compose("acme-corp", 8100, 8101, tmp_path)

    def test_is_self_contained(self, compose):
        # It must NOT extend or override the repo compose file: `extends`
        # resolves relative paths against the declaring file, which would
        # point every tenant at the same vault.
        assert "extends:" not in compose
        assert "compose.override" not in compose

    def test_declares_both_services(self, compose):
        assert "open-connector:" in compose
        assert "freehand:" in compose

    def test_publishes_only_its_own_ports(self, compose):
        # The bug: an override merged with the repo's compose.yml also
        # published 8000 and 3001, so the second tenant collided.
        published = re.findall(r'127\.0\.0\.1:(\d+):(\d+)', compose)
        assert sorted(published) == [("8100", "8000"), ("8101", "3001")]

    def test_does_not_publish_the_shared_ports(self, compose):
        assert "127.0.0.1:8000:8000" not in compose
        assert "127.0.0.1:3001:3001" not in compose

    def test_uses_the_published_images_by_default(self, compose):
        # Nov 2026: no build on the server, so no checkout and no minutes of
        # building per tenant.
        assert "image: ghcr.io/tracysmithconsulting/freehand:${FREEHAND_VERSION:-latest}" in compose
        assert "image: ghcr.io/tracysmithconsulting/freehand-whatsapp-bridge:${FREEHAND_VERSION:-latest}" in compose
        assert "build:" not in compose

    def test_from_source_builds_from_the_repo(self, tmp_path):
        compose = pt.build_compose("acme-corp", 8100, 8101, tmp_path, from_source=True)
        assert f'context: "{tmp_path.as_posix()}"' in compose
        assert "dockerfile: Dockerfile" in compose
        assert "ghcr.io/tracysmithconsulting/freehand:" not in compose

    def test_vault_bind_is_relative_to_the_tenant_dir(self, compose):
        assert "./vault:/app/vault" in compose

    def test_container_names_are_tenant_scoped(self, compose):
        assert "container_name: freehand-app-acme_corp" in compose
        assert "container_name: freehand-oc-acme_corp" in compose

    def test_oc_volume_is_tenant_scoped(self, compose):
        assert "name: freehand-oc-data-acme_corp" in compose

    def test_secrets_come_from_env_not_inline(self, compose):
        assert "OOMOL_CONNECT_ADMIN_TOKEN=${OC_ADMIN_TOKEN}" in compose
        # No literal secret material in the compose file.
        assert "admintest123" not in compose
        assert "runttest123" not in compose

    def test_caddy_has_its_own_compose_on_the_shared_network(self):
        """Caddy starts on a fresh server without FreeHand's .env, and
        reaches tenants over freehand-proxy (a real Linux test, Nov 2026,
        got 502 through host.docker.internal)."""
        caddy = (PROJECT_ROOT / "caddy" / "compose.yml").read_text(encoding="utf-8")
        assert "container_name: freehand-caddy" in caddy
        assert "name: freehand-proxy\n    external: true" in caddy
        assert "./Caddyfile:/etc/caddy/Caddyfile:ro" in caddy and "./sites:/etc/caddy/sites:ro" in caddy
        assert "${" not in caddy  # nothing from FreeHand's own settings
        assert "host-gateway" not in caddy
        main = (PROJECT_ROOT / "compose.yml").read_text(encoding="utf-8")
        assert "freehand-caddy" not in main and "profiles:" not in main

    def test_freehand_and_its_console_join_the_proxy_network_only(self, compose):
        services = compose.split("\nvolumes:", 1)[0]
        blocks = dict(re.findall(r"\n  ([a-z-]+):\n(.*?)(?=\n  [a-z-]+:\n|\Z)", services, re.S))
        assert "- freehand-proxy" in blocks["freehand"] and "- freehand-proxy" in blocks["open-connector"]
        assert "freehand-proxy" not in blocks["hindsight"] and "freehand-proxy" not in blocks["whatsapp-bridge"]
        assert "freehand-proxy" not in blocks["workbench"] and "freehand-proxy" not in blocks["workbench-gate"]
        assert "networks:\n  freehand-proxy:\n" in compose and "external: true" in compose

    def test_uses_service_name_not_localhost_for_oc(self, compose):
        # FreeHand reaches OC over compose DNS; localhost would be the
        # FreeHand container itself.
        assert "OOMOL_CONNECT_BASE_URL=http://open-connector:3001" in compose

    def test_different_tenants_get_different_names_and_ports(self, tmp_path):
        a = pt.build_compose("acme-corp", 8100, 8101, tmp_path)
        b = pt.build_compose("beta-corp", 8200, 8201, tmp_path)
        assert "freehand-app-acme_corp" in a and "freehand-app-beta_corp" in b
        assert "127.0.0.1:8100:8000" in a and "127.0.0.1:8200:8000" in b


# ── build_env ───────────────────────────────────────────────────────────


class TestBuildEnv:
    @pytest.fixture
    def env(self):
        return pt.build_env("acme-corp", 8101, "https://acme.example.com")

    def test_oc_encryption_key_is_32_bytes(self, env):
        # OpenConnector requires exactly 32 bytes of key material.
        value = re.search(r"^OC_ENCRYPTION_KEY=(.+)$", env, re.M).group(1)
        assert len(__import__("base64").b64decode(value)) == 32

    def test_oc_encryption_key_is_not_token_urlsafe(self, env):
        # token_urlsafe(32) yields 43 chars, which is not 32 bytes.
        value = re.search(r"^OC_ENCRYPTION_KEY=(.+)$", env, re.M).group(1)
        assert len(value) != 43

    def test_tokens_are_present_and_non_empty(self, env):
        assert re.search(r"^OC_ADMIN_TOKEN=\S+", env, re.M)
        assert re.search(r"^OC_RUNTIME_TOKEN=\S+", env, re.M)

    def test_console_url_is_set(self, env):
        assert "OOMOL_CONNECT_CONSOLE_URL=https://acme.example.com" in env

    def test_secrets_differ_between_tenants(self):
        a = pt.build_env("acme-corp", 8101, "https://a.example.com")
        b = pt.build_env("beta-corp", 8201, "https://b.example.com")

        def value(text, key):
            return re.search(rf"^{key}=(.+)$", text, re.M).group(1)

        for key in ("OC_ADMIN_TOKEN", "OC_RUNTIME_TOKEN", "OC_ENCRYPTION_KEY"):
            assert value(a, key) != value(b, key), key


# ── hash_password ───────────────────────────────────────────────────────


class TestHashPassword:
    def test_password_is_not_passed_in_argv(self, monkeypatch):
        """argv is world-readable via /proc on a shared VPS."""
        captured = {}

        class FakeProc:
            returncode = 0
            stdout = b"$2y$04$abcdefghijklmnopqrstuv"
            stderr = b""

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return FakeProc()

        monkeypatch.setattr(pt.subprocess, "run", fake_run)
        digest, plaintext = pt.hash_password()

        assert digest == "$2y$04$abcdefghijklmnopqrstuv"
        assert plaintext
        assert "--plaintext" not in captured["cmd"]
        assert plaintext not in captured["cmd"]
        # It must go in on stdin instead (as bytes - see the next test).
        assert captured["kwargs"]["input"].startswith(plaintext.encode("utf-8"))

    def test_stdin_is_sent_as_bytes_not_text(self, monkeypatch):
        """text=True would send \r\n on Windows, so Caddy would hash
        "password\r" and the customer could never authenticate.

        The password must go over the pipe as bytes with exactly one \n.
        """
        captured = {}

        class FakeProc:
            returncode = 0
            stdout = b"$2y$04$abcdefghijklmnopqrstuv"
            stderr = b""

        def fake_run(cmd, **kwargs):
            captured.update(kwargs)
            return FakeProc()

        monkeypatch.setattr(pt.subprocess, "run", fake_run)
        digest, plaintext = pt.hash_password()

        assert digest == "$2y$04$abcdefghijklmnopqrstuv"
        # Bytes, not str: text=True translates "\n" to os.linesep.
        assert isinstance(captured["input"], bytes)
        assert captured["input"] == (plaintext + "\n").encode("utf-8")
        assert b"\r" not in captured["input"]
        # text mode must stay off, or the newline gets translated.
        assert not captured.get("text")

    def test_falls_back_when_caddy_is_unreachable(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            raise FileNotFoundError("docker")

        monkeypatch.setattr(pt.subprocess, "run", fake_run)
        digest, plaintext = pt.hash_password()
        assert digest is None
        assert plaintext

    def test_falls_back_on_nonzero_exit(self, monkeypatch):
        class FakeProc:
            returncode = 1
            stdout = ""
            stderr = "no such container"

        monkeypatch.setattr(pt.subprocess, "run", lambda cmd, **kw: FakeProc())
        digest, plaintext = pt.hash_password()
        assert digest is None
        assert plaintext


# ── build_caddy_site ────────────────────────────────────────────────────


class TestBuildCaddySite:
    @pytest.fixture
    def site(self):
        return pt.build_caddy_site(
            "acme.example.com", 8100, "tenant", "$2y$04$abc", "acme_corp", 8101, "connect.acme.example.com"
        )

    @pytest.fixture
    def front(self, site):
        """FreeHand's own address, without the connect one."""
        return site.split("\n# OpenConnector console", 1)[0]

    def test_uses_basic_auth_not_deprecated_basicauth(self, site):
        assert "basic_auth" in site
        assert "basicauth" not in site

    def test_uses_https_scheme(self, site):
        assert "https://acme.example.com" in site

    def test_redirects_plain_http(self, site):
        assert "http://acme.example.com" in site
        # 308, not 301: a 301 lets clients rewrite POST to GET, and
        # FreeHand's API is POST-heavy.
        assert "redir https://acme.example.com{uri} 308" in site

    def test_proxies_to_the_tenant_container_by_name(self, site):
        assert "reverse_proxy freehand-app-acme_corp:8000" in site
        # Not through the host: on a Linux server that's a 502.
        assert "host.docker.internal" not in site

    def test_does_not_proxy_to_caddys_own_loopback(self, site):
        """Caddy runs in a container; its 127.0.0.1 is not the host's.

        The tenant's FreeHand port is published on the HOST's loopback, so
        proxying to 127.0.0.1 from inside Caddy returns 502. This was
        verified with a real Caddy container and curl.
        """
        assert "reverse_proxy 127.0.0.1" not in site

    def test_writes_only_the_hash_never_a_plaintext_password(self, site):
        assert "$2y$04$abc" in site
        # The password itself must never reach the vhost file.
        assert "hunter2" not in site

    def test_has_an_access_log(self, site):
        assert "/var/log/caddy/acme_corp.log" in site

    def test_freehands_own_address_has_no_password(self, site, front):
        """FreeHand's own sign-in is the front door (Dec 2026). The browser's
        password box stopped notifications, and phones kept asking for it."""
        assert "basic_auth" not in front and "$2y$" not in front
        assert pt.OPEN_FRONT_DOOR in front
        # The connect address still has one.
        assert site.split("https://connect.acme.example.com {", 1)[1].count("basic_auth {") == 1

    def test_what_only_freehands_own_parts_use_is_closed(self, front):
        """Tried against a real Caddy too, with %2F, //, capitals and ../ in the address."""
        assert "@own_parts path /internal /internal/* /api/gateway/whatsapp /api/console-key\n" in front
        closed = front.split("handle @own_parts {", 1)[1].split("}", 1)[0]
        assert closed.strip() == "respond 404"
        assert front.index("handle @own_parts") < front.index("reverse_proxy")

    def test_strangers_can_only_send_small_things(self, front):
        assert ("@from_strangers path /api/sign-in/* /api/helper/pair /api/gateway/telegram "
                "/api/gateway/slack\n") in front
        assert "request_body @from_strangers {\n\t\tmax_size 1MB" in front

    def test_the_helpers_open_connection_has_no_time_limit(self, front):
        helper = front.split("handle /api/helper/connect {", 1)[1].split("}", 1)[0]
        assert helper.strip() == "reverse_proxy freehand-app-acme_corp:8000"

    def test_has_security_headers(self, site):
        assert "X-Content-Type-Options nosniff" in site
        assert "X-Frame-Options DENY" in site


# ── build_caddy_main ────────────────────────────────────────────────────


class TestBuildCaddyMain:
    @pytest.fixture
    def main(self):
        return pt.build_caddy_main()

    def test_does_not_disable_auto_https(self, main):
        # `auto_https off` globally suppresses certificate issuance for
        # EVERY site, including named vhosts. Caddy's `adapt` output shows
        # `automatic_https: {disable: true}` in that case.
        assert "auto_https off" not in main
        assert "auto_https disable" not in main

    def test_imports_tenant_sites(self, main):
        assert "import /etc/caddy/sites/*.site" in main

    def test_aborts_unknown_hosts_on_port_80(self, main):
        assert ":80 {" in main
        assert "abort" in main


# ── destroy ─────────────────────────────────────────────────────────────


class TestDestroy:
    def test_refuses_without_confirm(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        tenant = tmp_path / "acme-corp"
        tenant.mkdir()
        assert pt.destroy("acme-corp", confirm=False) == 1
        assert tenant.exists()

    def test_stops_containers_before_deleting(self, tmp_path, monkeypatch):
        """Otherwise the containers keep running against a deleted vault."""
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        tenant = tmp_path / "acme-corp"
        (tenant / "vault").mkdir(parents=True)
        (tenant / "compose.yml").write_text("services: {}\n", encoding="utf-8")

        calls = []

        class FakeProc:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return FakeProc()

        monkeypatch.setattr(pt.subprocess, "run", fake_run)
        assert pt.destroy("acme-corp", confirm=True) == 0

        assert calls, "docker was never called - containers would keep running"
        assert calls[0][:3] == ["docker", "compose", "down"]
        # The tenant directory is gone afterwards.
        assert not tenant.exists()

    def test_removes_the_tenant_oc_volume(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        tenant = tmp_path / "acme-corp"
        tenant.mkdir()

        calls = []

        class FakeProc:
            returncode = 0
            stdout = ""
            stderr = ""

        monkeypatch.setattr(
            pt.subprocess, "run", lambda cmd, **kw: (calls.append(cmd), FakeProc())[1]
        )
        pt.destroy("acme-corp", confirm=True)
        assert any("volume" in " ".join(c) for c in calls)
        assert any("freehand-oc-data-acme_corp" in " ".join(c) for c in calls)


# ── assert_ports_free ───────────────────────────────────────────────────


class TestAssertPortsFree:
    def test_rejects_reserved_ports(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        with pytest.raises(pt.ProvisionError, match="reserved"):
            pt.assert_ports_free("acme-corp", 8000, 8001)

    def test_rejects_ports_claimed_by_another_tenant(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        other = tmp_path / "beta-corp"
        other.mkdir()
        (other / "TENANT.md").write_text(
            "- FreeHand port: 8100\n", encoding="utf-8"
        )
        with pytest.raises(pt.ProvisionError, match="already assigned"):
            pt.assert_ports_free("acme-corp", 8100, 8101)

    def test_allows_a_free_port(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        # 8765 is reserved, 8766 is not; use a high port unlikely to be in use.
        pt.assert_ports_free("acme-corp", 8766, 8767)


# ── provision (dry run) ─────────────────────────────────────────────────


class TestProvisionDryRun:
    def test_dry_run_writes_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
        # A high port unlikely to be in use by anything else on the box.
        rc = pt.provision(
            "acme-corp", "acme.example.com", 21877, dry_run=True, auth_user="tenant"
        )
        assert rc == 0
        assert not (tmp_path / "acme-corp").exists()

    def test_refuses_to_overwrite_an_existing_tenant(self, tmp_path, monkeypatch):
        # The existing tenant is detected before any port check, so the
        # port here does not need to be free.
        monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path)
        monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
        existing = tmp_path / "acme-corp"
        existing.mkdir()
        (existing / "TENANT.md").write_text(
            "- FreeHand port: 8100\n- URL: https://acme.example.com\n",
            encoding="utf-8",
        )
        with pytest.raises(pt.ProvisionError, match="already exists"):
            pt.provision("acme-corp", "acme.example.com", 8100, dry_run=True, auth_user="tenant")


# ── integration with real docker compose (skipped when unavailable) ─────


def _docker_compose_available() -> bool:
    import shutil
    import subprocess

    if not shutil.which("docker"):
        return False
    try:
        proc = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            timeout=30,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.mark.skipif(
    not _docker_compose_available(), reason="docker compose not available"
)
class TestComposeResolves:
    """The generated file must be usable by docker compose as-is."""

    def _write_tenant(self, tmp_path, customer, fh, oc):
        tenant = tmp_path / customer
        (tenant / "vault").mkdir(parents=True)
        (tenant / "compose.yml").write_text(
            pt.build_compose(customer, fh, oc, PROJECT_ROOT), encoding="utf-8"
        )
        (tenant / ".env").write_text(
            pt.build_env(customer, oc, "https://x.example.com"), encoding="utf-8"
        )
        return tenant

    def test_two_tenants_resolve_without_port_collisions(self, tmp_path):
        import subprocess

        a = self._write_tenant(tmp_path, "acme-corp", 8100, 8101)
        b = self._write_tenant(tmp_path, "beta-corp", 8200, 8201)

        published = []
        for tenant in (a, b):
            proc = subprocess.run(
                ["docker", "compose", "config", "--format", "json"],
                cwd=str(tenant),
                capture_output=True,
                text=True,
                timeout=180,
            )
            assert proc.returncode == 0, proc.stderr
            config = json.loads(proc.stdout)
            for service in config["services"].values():
                for port in service.get("ports", []):
                    published.append((port.get("host_ip"), port.get("published")))

        # Every host port belongs to exactly one tenant.
        assert len(published) == len(set(published)), published
        assert ("127.0.0.1", "8000") not in published
        assert ("127.0.0.1", "3001") not in published
        assert ("127.0.0.1", "8100") in published
        assert ("127.0.0.1", "8200") in published

    def test_docker_passes_the_mailbox_on_exactly_and_only_to_freehand(self, server):
        import subprocess
        pt = server.pt
        pt.provision("acme", "acme.example.com", 8100, False, "tenant")

        def services():
            proc = subprocess.run(["docker", "compose", "config", "--format", "json"],
                                  cwd=str(pt.TENANTS_ROOT / "acme"), capture_output=True, text=True, timeout=180)
            assert proc.returncode == 0, proc.stderr
            return json.loads(proc.stdout)["services"]

        assert "FREEHAND_MAIL_HOST" not in services()["freehand"]["environment"]     # none yet, and it still starts
        pt.setup_mail()                                                             # afterwards: no new files needed
        assert "--update all" in server.said()
        found = services()
        env = found.pop("freehand")["environment"]
        assert env["FREEHAND_MAIL_PASSWORD"].replace("$$", "$") == HARD_PASSWORD     # config writes $ as $$
        assert env["FREEHAND_MAIL_HOST"] == "smtp.example.com"
        assert "FREEHAND_MAIL" not in json.dumps(found)


def test_each_tenant_gets_its_own_locked_down_memory():
    """Nov 2026: every customer has their own Hindsight and memory volume,
    with no host ports, using their own FreeHand model through FreeHand."""
    import yaml
    from pathlib import Path
    from scripts import provision_tenant as pt
    doc = yaml.safe_load(pt.build_compose("acme", 8100, 3100, Path("/repo")))
    hs = doc["services"]["hindsight"]
    assert "ports" not in hs
    assert "hindsight-data:/home/hindsight/.pg0" in hs["volumes"]
    assert doc["volumes"]["hindsight-data"]["name"].startswith("freehand-hindsight-data-")
    env = doc["services"]["freehand"]["environment"]
    assert "FREEHAND_HINDSIGHT_URL=http://hindsight:8888" in env
    assert "FREEHAND_CONSOLE_AUTO_KEY=0" in env
    assert any(line.startswith("FREEHAND_LLM_PROXY_TOKEN=") for line in pt.build_env("acme", 3100, "https://c").splitlines())


def test_each_tenant_gets_its_own_whatsapp_bridge():
    """Nov 2026: every customer has their own WhatsApp bridge and session
    volume, with no host ports, reachable only by their own FreeHand."""
    import yaml
    from pathlib import Path
    from scripts import provision_tenant as pt
    doc = yaml.safe_load(pt.build_compose("acme", 8100, 3100, Path("/repo")))
    wa = doc["services"]["whatsapp-bridge"]
    assert "ports" not in wa
    assert wa["image"].startswith("ghcr.io/tracysmithconsulting/freehand-whatsapp-bridge:")
    built = yaml.safe_load(pt.build_compose("acme", 8100, 3100, Path("/repo"), from_source=True))
    assert built["services"]["whatsapp-bridge"]["build"]["context"] == "/repo/freehand/bridge"
    assert wa["container_name"] == "freehand-whatsapp-acme"
    assert "BRIDGE_SECRET=${BRIDGE_SECRET}" in wa["environment"]
    assert "FREEHAND_URL=http://freehand:8000" in wa["environment"]
    assert "whatsapp-session:/data/auth_info_baileys" in wa["volumes"]
    assert doc["volumes"]["whatsapp-session"]["name"] == "freehand-whatsapp-acme"
    assert "FREEHAND_BRIDGE_URL=http://whatsapp-bridge:8765" in doc["services"]["freehand"]["environment"]


def test_each_tenant_gets_its_own_sealed_workbench():
    """Dec 2026: the workbench in hosted FreeHands too, with the same fences
    as the developers' compose.yml, its own names and its own volumes."""
    import yaml
    from pathlib import Path
    from scripts import provision_tenant as pt
    dev = yaml.safe_load((Path(__file__).resolve().parents[1] / "compose.yml").read_text(encoding="utf-8"))
    doc = yaml.safe_load(pt.build_compose("acme", 8100, 3100, Path("/repo")))
    for name in ("workbench", "workbench-gate"):
        mine = doc["services"][name]
        assert mine["image"] == "ghcr.io/tracysmithconsulting/freehand-workbench:${FREEHAND_VERSION:-latest}"
        assert "ports" not in mine
        for key in ("cap_drop", "cap_add", "security_opt", "read_only", "pids_limit", "mem_limit", "networks",
                    "volumes", "command", "user", "environment"):
            assert mine.get(key) == dev["services"][name].get(key), (name, key)
    assert doc["services"]["workbench"]["container_name"] == "freehand-workbench-acme"
    assert doc["networks"]["workbench"] == {"internal": True}
    assert doc["volumes"]["projects"]["name"] == "freehand-projects-acme"
    freehand = doc["services"]["freehand"]
    assert "workbench" in freehand["networks"] and "workbench-key:/run/workbench:ro" in freehand["volumes"]
    built = yaml.safe_load(pt.build_compose("acme", 8100, 3100, Path("/repo"), from_source=True))
    assert built["services"]["workbench-gate"]["build"]["context"] == "/repo/workbench"


def test_freehand_and_its_bridge_share_one_secret_per_tenant():
    from scripts import provision_tenant as pt
    env = pt.build_env("acme", 3100, "https://c", bridge_secret="s3cret-for-acme-only")
    assert "BRIDGE_SECRET=s3cret-for-acme-only" in env.splitlines()
    assert pt.build_settings("openai", "m", "", "s3cret-for-acme-only")["bridge_secret"] == "s3cret-for-acme-only"
    # Two tenants never share one by accident.
    a = [l for l in pt.build_env("a", 1, "x").splitlines() if l.startswith("BRIDGE_SECRET=")]
    b = [l for l in pt.build_env("b", 1, "x").splitlines() if l.startswith("BRIDGE_SECRET=")]
    assert a and b and a != b


# ── Setting up a client (Nov 2026: granny installer step 5) ─────────────


def test_the_welcome_says_where_how_and_what_happens_first():
    from scripts import provision_tenant as pt
    w = pt.build_welcome("acme.example.com", "tenant", "pw-123")
    assert "https://acme.example.com" in w
    assert "User name:  tenant" in w and "Password:   pw-123" in w
    assert "helps you choose how it\nthinks" in w
    assert pt.APP_DOWNLOAD in w and '"Somewhere else"' in w
    for word in ("API", "container", "port", "Docker", "OAuth"):
        assert word not in w, word


def test_the_saved_welcome_never_holds_the_password():
    from scripts import provision_tenant as pt
    w = pt.build_welcome("acme.example.com", "tenant")
    assert "(I'll send it to you separately)" in w


def test_provisioning_writes_the_welcome_and_can_start_it(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(pt, "hash_password", lambda: ("$2a$14$hash", "the-password"))
    monkeypatch.setattr(pt, "port_in_use", lambda port: False)
    calls = []

    class Done:
        returncode = 0
        stdout = stderr = ""

    def fake_run(cmd, **kw):
        calls.append((cmd, kw.get("cwd")))
        return Done()

    monkeypatch.setattr(pt.subprocess, "run", fake_run)
    monkeypatch.setattr(pt, "wait_until_answering", lambda port, seconds=300: True)
    monkeypatch.setattr(pt, "caddy_running", lambda: True)
    monkeypatch.setattr(pt, "front_door_ready", lambda port, seconds=30: True)
    monkeypatch.setattr(pt, "CADDY_DIR", tmp_path / "caddy")
    printed = []
    monkeypatch.setattr(pt, "log", lambda msg: printed.append(msg))

    assert pt.provision("acme", "acme.example.com", 8100, False, "tenant", start=True) == 0

    base = tmp_path / "tenants" / "acme"
    saved = (base / "WELCOME.txt").read_text(encoding="utf-8")
    assert "https://acme.example.com" in saved and "the-password" not in saved
    out = "\n".join(printed)
    assert "Password:   the-password" in out  # shown once, to hand over
    compose_calls = [c for c, cwd in calls if c[:2] == ["docker", "compose"]]
    assert ["docker", "compose", "pull", "--quiet"] in compose_calls
    assert ["docker", "compose", "up", "-d"] in compose_calls
    assert all(cwd == str(base) for c, cwd in calls if c[:2] == ["docker", "compose"])
    # Its address is added to Caddy: copied in, checked, reloaded.
    installed = tmp_path / "caddy" / "sites" / "acme.example.com.site"
    assert installed.read_text(encoding="utf-8") == (base / "Caddyfile.site").read_text(encoding="utf-8")
    caddy_calls = [c for c, _ in calls if c[:3] == ["docker", "exec", "freehand-caddy"]]
    assert [c[4] for c in caddy_calls] == ["validate", "reload"]


# ── The owner's first sign-in link (Dec 2026) ────────────────────────────
# A new hosted FreeHand stopped at its own sign-in screen: nobody was
# signed in to make the owner a link, and they had no chat linked for a
# code. tests/test_sign_in.py checks that FreeHand takes the link in.


@pytest.fixture
def acme(tmp_path, monkeypatch):
    """A tenant set up but not started. Returns (its folder, what was printed)."""
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(pt, "hash_password", lambda: ("$2a$14$hash", "the-password"))
    monkeypatch.setattr(pt, "port_in_use", lambda port: False)
    printed = []
    monkeypatch.setattr(pt, "log", lambda msg: printed.append(msg))
    assert pt.provision("acme", "acme.example.com", 8100, False, "tenant") == 0
    return tmp_path / "tenants" / "acme", printed


def _link_in(printed):
    return re.search(r"https://acme\.example\.com/#sign-in=([A-Za-z0-9_-]{40,})", "\n".join(printed)).group(1)


def _waiting(base):
    return json.loads((base / "vault" / "sign-in-links.json").read_text(encoding="utf-8"))


def test_setting_up_a_client_makes_the_owners_first_sign_in_link(acme):
    import datetime
    import hashlib
    base, printed = acme
    token = _link_in(printed)
    waiting = _waiting(base)
    assert [w["person"] for w in waiting] == ["owner"]
    assert waiting[0]["hash"] == hashlib.sha256(token.encode()).hexdigest()
    lasts = (datetime.datetime.strptime(waiting[0]["expires"], "%Y-%m-%dT%H:%M:%SZ")
             - datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
    assert datetime.timedelta(days=6, hours=23) < lasts <= datetime.timedelta(days=7)
    # Kept nowhere: not in the vault, the saved welcome or the notes about the tenant.
    for kept in base.rglob("*"):
        if kept.is_file():
            assert token not in kept.read_text(encoding="utf-8", errors="replace"), kept.name
    assert not (base / "vault" / "sign-in-links.json.new").exists()      # put in place in one move
    out = "\n".join(printed)
    assert "shown ONCE" in out and "--sign-in-link acme" in out


def test_the_welcome_carries_the_link_and_says_what_it_is(acme):
    from scripts import provision_tenant as pt
    base, printed = acme
    link = f"https://acme.example.com/#sign-in={_link_in(printed)}"
    sent = pt.build_welcome("acme.example.com", "tenant", "the-password", link)
    assert sent in "\n".join(printed)                                   # the one to send, shown once
    assert f"The first time, open it with this link. It signs you in:\n  {link}\n" in sent
    assert "The link works once, within 7 days." in sent and "whoever\nopens it is signed in as you" in sent
    assert "reply to this message and I'll send a new link" in sent
    for word in ("API", "container", "port", "Docker", "OAuth", "token", "hash"):
        assert word not in sent, word
    saved = (base / "WELCOME.txt").read_text(encoding="utf-8")
    assert "#sign-in=" not in saved and saved.count("(I'll send it to you separately)") == 2   # the link and the password


def test_a_new_link_for_an_owner_who_cant_get_in(acme, monkeypatch):
    import datetime
    import hashlib
    from scripts import provision_tenant as pt
    base, printed = acme
    first = _waiting(base)
    del printed[:]
    assert pt.new_sign_in_link("acme") == 0
    token = _link_in(printed)
    waiting = _waiting(base)
    # It takes the place of the one that was never opened; adding to the
    # file could bring back a link that had already been used.
    assert len(waiting) == 1 and waiting != first
    assert waiting[0]["hash"] == hashlib.sha256(token.encode()).hexdigest() and waiting[0]["person"] == "owner"
    lasts = (datetime.datetime.strptime(waiting[0]["expires"], "%Y-%m-%dT%H:%M:%SZ")
             - datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
    assert datetime.timedelta(hours=23) < lasts <= datetime.timedelta(hours=24)
    out = "\n".join(printed)
    assert "within 24 hours" in out and "privately" in out and "shown ONCE" in out
    # Nobody by that name: nothing is written anywhere.
    del printed[:]
    assert pt.new_sign_in_link("nobody") == 1 and "no tenant called 'nobody'" in "\n".join(printed)
    assert not (base.parent / "nobody").exists()


def test_the_notes_about_a_tenant_say_how_to_make_a_new_link(acme):
    base, _ = acme
    notes = (base / "TENANT.md").read_text(encoding="utf-8")
    assert "## If the owner can't sign in" in notes
    assert "python scripts/provision_tenant.py --sign-in-link acme" in notes


def test_a_tenant_with_no_address_yet_still_gets_a_link(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(pt, "hash_password", lambda: (None, "pw"))
    monkeypatch.setattr(pt, "port_in_use", lambda port: False)
    printed = []
    monkeypatch.setattr(pt, "log", lambda msg: printed.append(msg))
    assert pt.provision("acme", "", 8100, False, "tenant") == 0
    assert re.search(r"http://127\.0\.0\.1:8100/#sign-in=[A-Za-z0-9_-]{40,}", "\n".join(printed))


def test_update_all_updates_every_tenant(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "load_tenants", lambda: {"acme": {"freehand_port": 8100}, "beta": {"freehand_port": 8200}})
    started = []
    monkeypatch.setattr(pt, "start_tenant", lambda name, port: started.append((name, port)) or True)
    monkeypatch.setattr(pt, "log", lambda msg: None)
    assert pt.update("all") == 0
    assert started == [("acme", 8100), ("beta", 8200)]
    assert pt.update("nobody") == 1


# ── The shared Caddy on a real server (Nov 2026) ─────────────────────────


def _fake_docker(monkeypatch, answers=None):
    """Record docker commands; answer by command prefix."""
    from scripts import provision_tenant as pt
    calls = []

    class Proc:
        def __init__(self, code=0, out=""):
            self.returncode, self.stdout, self.stderr = code, out, ""

    def fake_run(cmd, **kw):
        calls.append(cmd)
        for prefix, (code, out) in (answers or {}).items():
            if " ".join(cmd).startswith(prefix):
                return Proc(code, out)
        return Proc()

    monkeypatch.setattr(pt.subprocess, "run", fake_run)
    return calls


def test_starting_a_client_needs_caddy_first_and_writes_nothing(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(pt, "port_in_use", lambda port: False)
    _fake_docker(monkeypatch, {"docker inspect": (1, "")})  # no Caddy
    with pytest.raises(pt.ProvisionError) as err:
        pt.provision("acme", "acme.example.com", 8100, False, "tenant", start=True)
    assert "--setup-proxy" in str(err.value)
    assert not (tmp_path / "tenants").exists() and not (tmp_path / "backups").exists()


def test_setup_proxy_makes_the_network_and_starts_caddy(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "CADDY_DIR", tmp_path / "caddy")
    monkeypatch.setattr(pt, "log", lambda msg: None)
    calls = _fake_docker(monkeypatch, {"docker network inspect": (1, ""),
                                       "docker inspect": (0, "true\n")})
    assert pt.setup_proxy() == 0
    assert ["docker", "network", "create", "freehand-proxy"] in calls
    up = [c for c in calls if c[:2] == ["docker", "compose"]]
    assert up == [["docker", "compose", "-f", str(tmp_path / "caddy" / "compose.yml"), "up", "-d"]]
    assert "import /etc/caddy/sites/*.site" in (tmp_path / "caddy" / "Caddyfile").read_text(encoding="utf-8")
    assert (tmp_path / "caddy" / "sites").is_dir()


def test_a_site_caddy_refuses_is_taken_out_again(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "CADDY_DIR", tmp_path / "caddy")
    monkeypatch.setattr(pt, "log", lambda msg: None)
    (tmp_path / "tenants" / "acme").mkdir(parents=True)
    (tmp_path / "tenants" / "acme" / "Caddyfile.site").write_text("broken {", encoding="utf-8")
    _fake_docker(monkeypatch, {"docker exec freehand-caddy caddy validate": (1, "")})
    assert pt.install_site("acme", "acme.example.com") is False
    assert not (tmp_path / "caddy" / "sites" / "acme.example.com.site").exists()


def test_destroying_a_client_takes_its_address_out_of_caddy(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(pt, "CADDY_DIR", tmp_path / "caddy")
    monkeypatch.setattr(pt, "log", lambda msg: None)
    base = tmp_path / "tenants" / "acme"
    base.mkdir(parents=True)
    (base / "TENANT.md").write_text("- FreeHand port: 8100\n- URL: https://acme.example.com\n", encoding="utf-8")
    site = tmp_path / "caddy" / "sites" / "acme.example.com.site"
    site.parent.mkdir(parents=True)
    site.write_text("site", encoding="utf-8")
    calls = _fake_docker(monkeypatch, {"docker inspect": (0, "true\n")})
    assert pt.destroy("acme", True) == 0
    assert not site.exists() and not base.exists()
    assert ["docker", "exec", "freehand-caddy", "caddy", "reload", "--config", "/etc/caddy/Caddyfile"] in calls


def test_without_caddy_the_advice_is_one_that_works(tmp_path, monkeypatch):
    """It used to say "re-run provisioning", which refuses an existing tenant."""
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(pt, "port_in_use", lambda port: False)
    monkeypatch.setattr(pt, "hash_password", lambda: (None, "pw"))
    printed = []
    monkeypatch.setattr(pt, "log", lambda msg: printed.append(msg))
    assert pt.provision("acme", "acme.example.com", 8100, False, "tenant") == 0
    out = "\n".join(printed)
    assert "re-run provisioning" not in out
    assert "--setup-proxy" in out and "--destroy acme --confirm" in out


# ── The mailbox sign-in codes come from (Dec 2026) ───────────────────────
# One for the whole server, read by every tenant's FreeHand. How FreeHand
# sends the codes is in tests/test_email_codes.py.


HARD_PASSWORD = "pa$HOME ${X} #1 it's \"q\" \\n\\"


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A server of our own, with the answers for --setup-mail and a mail
    server that takes everything."""
    import types
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "TENANTS_ROOT", tmp_path / "tenants")
    monkeypatch.setattr(pt, "BACKUP_ROOT", tmp_path / "backups")
    monkeypatch.setattr(pt, "MAIL_FILE", tmp_path / "freehand-mail.env")
    monkeypatch.setattr(pt, "hash_password", lambda: ("$2a$14$hash", "the-password"))
    monkeypatch.setattr(pt, "port_in_use", lambda port: False)
    s = types.SimpleNamespace(pt=pt, printed=[], sent=[], password=HARD_PASSWORD, why="",
                              answers=["smtp.example.com", "", "codes@example.com", "tracy@example.com"])
    monkeypatch.setattr(pt, "log", lambda msg: s.printed.append(msg))
    monkeypatch.setattr("builtins.input", lambda prompt="": s.answers.pop(0))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": s.password)
    monkeypatch.setattr(pt, "try_mailbox", lambda settings, to: s.sent.append((dict(settings), to)) or s.why)
    s.said = lambda: "\n".join(s.printed)
    return s


def test_the_mailbox_is_tried_then_kept(server):
    assert server.pt.setup_mail() == 0
    [(settings, to)] = server.sent
    assert to == "tracy@example.com" and settings["FREEHAND_MAIL_PORT"] == "465"
    assert settings["FREEHAND_MAIL_PASSWORD"] == HARD_PASSWORD
    assert settings["FREEHAND_MAIL_FROM"] == "codes@example.com"
    assert server.pt.MAIL_FILE.exists() and not list(server.pt.MAIL_FILE.parent.glob("*.new"))
    if os.name != "nt":
        assert server.pt.MAIL_FILE.stat().st_mode & 0o777 == 0o600
    assert HARD_PASSWORD not in server.said() and "--update all" not in server.said()    # no clients yet


def test_a_mailbox_that_doesnt_work_changes_nothing(server):
    server.pt.MAIL_FILE.write_text("as it was", encoding="utf-8")
    server.why = "FreeHand couldn't reach its mail server"
    with pytest.raises(server.pt.ProvisionError, match="nothing was changed.\nFreeHand couldn't reach"):
        server.pt.setup_mail()
    assert server.pt.MAIL_FILE.read_text(encoding="utf-8") == "as it was"


@pytest.mark.parametrize("answers, says", [
    (["", "", "codes@example.com", ""], "mail server is needed"),
    (["smtp.example.com", "mail", "codes@example.com", ""], "isn't a port number"),
    (["smtp.example.com", "587", "", "codes@example.com", ""], "both needed"),
    (["smtp.example.com", "587", "codes", "codes", ""], "'codes' isn't a full email address"),
    (["smtp.example.com", "587", "codes@example.com", "tracy"], "'tracy' isn't a full email address"),
])
def test_a_mistake_in_the_mailbox_is_explained(server, answers, says):
    server.answers = answers
    with pytest.raises(server.pt.ProvisionError, match=says):
        server.pt.setup_mail()
    assert not server.pt.MAIL_FILE.exists() and server.sent == []


def test_a_login_that_isnt_an_address_and_no_test_email(server):
    server.answers = ["smtp.example.com", "587", "apikey", "codes@example.com", ""]
    assert server.pt.setup_mail() == 0
    assert server.sent == []
    kept = server.pt.MAIL_FILE.read_text(encoding="utf-8")
    assert 'FREEHAND_MAIL_USER="apikey"\n' in kept and 'FREEHAND_MAIL_FROM="codes@example.com"\n' in kept


def test_the_test_email_goes_the_way_freehand_sends(monkeypatch):
    """Through core/mail_out.py itself, and the reason comes back."""
    import smtplib
    from scripts import provision_tenant as pt
    settings = {"FREEHAND_MAIL_HOST": "smtp.example.com", "FREEHAND_MAIL_PORT": "465",
                "FREEHAND_MAIL_USER": "codes@example.com", "FREEHAND_MAIL_PASSWORD": "pw"}
    monkeypatch.setenv("FREEHAND_MAIL_HOST", "mine.example.com")
    seen = []

    class Server:
        def __init__(self, host, port, **kw):
            seen.append((host, port))

        def login(self, user, password):
            seen.append((user, password))

        def send_message(self, msg):
            seen.append(msg["To"])

        def quit(self):
            pass

    monkeypatch.setattr(smtplib, "SMTP_SSL", Server)
    assert pt.try_mailbox(settings, "tracy@example.com") == ""
    assert seen == [("smtp.example.com", 465), ("codes@example.com", "pw"), "tracy@example.com"]

    def refuse(self, user, password):
        raise smtplib.SMTPAuthenticationError(535, b"wrong password")

    monkeypatch.setattr(Server, "login", refuse)
    assert "wrong password" in pt.try_mailbox(settings, "tracy@example.com")
    assert os.environ["FREEHAND_MAIL_HOST"] == "mine.example.com" and "FREEHAND_MAIL_USER" not in os.environ


def test_a_client_gets_the_mailbox_and_their_way_back_in(server):
    pt = server.pt
    pt.setup_mail()
    del server.printed[:]
    assert pt.provision("acme", "acme.example.com", 8100, False, "tenant",
                        owner_name="Thandi", owner_email="thandi@example.com") == 0
    base = pt.TENANTS_ROOT / "acme"
    settings = json.loads((base / "vault" / "settings.json").read_text(encoding="utf-8"))
    assert settings["owner_name"] == "Thandi" and settings["owner_email"] == "thandi@example.com"
    saved = (base / "WELCOME.txt").read_text(encoding="utf-8")
    for welcome in (saved, server.said()):
        assert "Hello Thandi," in welcome
        assert "type your email address, thandi@example.com,\nand press Send me a code" in welcome
    # FreeHand knows them as the owner, by that name and address.
    from core import people
    assert people.list_people(settings)[0] == {
        "id": "owner", "name": "Thandi", "role": "owner", "email": "thandi@example.com"}
    # The host's password is in none of the client's files.
    for kept in base.rglob("*"):
        if kept.is_file():
            text = kept.read_text(encoding="utf-8", errors="replace")
            assert HARD_PASSWORD not in text and "FREEHAND_MAIL_PASSWORD" not in text, kept.name
    assert "can't send them a code by email" not in server.said()


def test_without_a_mailbox_or_an_address_it_says_so(server):
    pt = server.pt
    assert pt.provision("acme", "acme.example.com", 8100, False, "tenant") == 0
    said = server.said()
    assert "the server has no mailbox yet (--setup-mail), and\n  no --owner-email was given" in said
    assert "Send me a code" not in said and "Hello,\n" in said
    # An address but no mailbox: the welcome doesn't promise a code.
    assert pt.provision("beta", "beta.example.com", 8200, False, "tenant", owner_email="b@example.com") == 0
    assert "Send me a code" not in (pt.TENANTS_ROOT / "beta" / "WELCOME.txt").read_text(encoding="utf-8")


def test_the_owners_name_and_address_are_checked():
    from scripts import provision_tenant as pt
    assert pt.clean_owner("  Thandi   M ", " t@example.com ") == ("Thandi M", "t@example.com")
    assert pt.clean_owner(None, None) == ("", "")
    for name, address in (("", "thandi"), ("x" * 61, "")):
        with pytest.raises(pt.ProvisionError):
            pt.clean_owner(name, address)


# ── The password comes off FreeHand's address (Dec 2026) ─────────────────


OLD_SITE = """https://acme.example.com {
\thandle {
\t\tbasic_auth {
\t\t\tthandi $2a$14$oldhash
\t\t}
\t\treverse_proxy freehand-app-acme:8000
\t}
}

https://apps.acme.example.com {
\tbasic_auth {
\t\tthandi $2a$14$oldhash
\t}
\treverse_proxy freehand-oc-acme:3001
}
"""


@pytest.fixture
def earlier(acme, tmp_path, monkeypatch):
    """A tenant set up before Dec 2026, with the password in front of it."""
    base, printed = acme
    from scripts import provision_tenant as pt
    monkeypatch.setattr(pt, "CADDY_DIR", tmp_path / "caddy")
    monkeypatch.setattr(pt, "caddy_running", lambda: True)
    monkeypatch.setattr(pt, "start_tenant", lambda name, port: True)
    monkeypatch.setattr(pt, "front_door_ready", lambda port, seconds=30: True)
    monkeypatch.setattr(pt, "reload_caddy", lambda: (True, ""))
    (base / "Caddyfile.site").write_text(OLD_SITE, encoding="utf-8")
    compose = (base / "compose.yml").read_text(encoding="utf-8")
    assert compose.count(pt.BEHIND_PROXY_LINES) == 1 and compose.count(pt.mail_file_lines()) == 1
    compose = compose.replace(pt.BEHIND_PROXY_LINES, "").replace(pt.mail_file_lines(), "")
    (base / "compose.yml").write_text(compose + "# mine\n", encoding="utf-8")
    installed = tmp_path / "caddy" / "sites" / "acme.example.com.site"
    installed.parent.mkdir(parents=True)
    installed.write_text(OLD_SITE, encoding="utf-8")
    del printed[:]
    return pt, base, installed, printed


def test_taking_the_password_off_an_earlier_tenant(earlier):
    pt, base, installed, printed = earlier
    assert pt.open_front_door("acme") == 0
    compose = (base / "compose.yml").read_text(encoding="utf-8")
    assert "- FREEHAND_BEHIND_PROXY=freehand-caddy\n" in compose and "freehand-mail.env" in compose
    assert compose.endswith("# mine\n")
    site = installed.read_text(encoding="utf-8")
    assert site == (base / "Caddyfile.site").read_text(encoding="utf-8") and pt.OPEN_FRONT_DOOR in site
    # The connect address keeps its own name, user and password.
    front, connect = site.split("https://apps.acme.example.com {", 1)
    assert "basic_auth" not in front and "thandi $2a$14$oldhash" in connect
    assert (base / "Caddyfile.site.before").read_text(encoding="utf-8") == OLD_SITE
    assert "--sign-in-link acme" in "\n".join(printed)
    # Again changes nothing, and keeps what was there before.
    assert pt.open_front_door("acme") == 0
    assert (base / "compose.yml").read_text(encoding="utf-8") == compose
    assert (base / "Caddyfile.site.before").read_text(encoding="utf-8") == OLD_SITE


def test_the_password_stays_on_until_freehand_is_ready(earlier, monkeypatch):
    pt, base, installed, _ = earlier
    monkeypatch.setattr(pt, "front_door_ready", lambda port, seconds=30: False)
    with pytest.raises(pt.ProvisionError, match="its address was left as it was. It needs a newer version"):
        pt.open_front_door("acme")
    assert installed.read_text(encoding="utf-8") == OLD_SITE
    assert (base / "Caddyfile.site").read_text(encoding="utf-8") == OLD_SITE


def test_if_caddy_refuses_the_new_site_the_old_one_is_put_back(earlier, monkeypatch):
    pt, base, installed, printed = earlier
    monkeypatch.setattr(pt, "reload_caddy", lambda: (False, "no"))
    assert pt.open_front_door("acme") == 1
    assert installed.read_text(encoding="utf-8") == OLD_SITE
    assert (base / "Caddyfile.site").read_text(encoding="utf-8") == OLD_SITE
    assert "put back as it was" in "\n".join(printed)


def test_a_compose_file_changed_by_hand_is_not_guessed_at(earlier):
    pt, base, installed, _ = earlier
    text = (base / "compose.yml").read_text(encoding="utf-8").replace("FREEHAND_CONSOLE_AUTO_KEY=0", "X=1")
    (base / "compose.yml").write_text(text, encoding="utf-8")
    with pytest.raises(pt.ProvisionError, match="changed by hand"):
        pt.open_front_door("acme")
    assert (base / "compose.yml").read_text(encoding="utf-8") == text
    assert installed.read_text(encoding="utf-8") == OLD_SITE


def test_opening_a_front_door_that_isnt_there(earlier, monkeypatch):
    pt, base, _, _ = earlier
    with pytest.raises(pt.ProvisionError, match="no tenant called 'nobody'"):
        pt.open_front_door("nobody")
    monkeypatch.setattr(pt, "caddy_running", lambda: False)
    with pytest.raises(pt.ProvisionError, match="--setup-proxy"):
        pt.open_front_door("acme")
    (base / "Caddyfile.site").unlink()
    with pytest.raises(pt.ProvisionError, match="no web address"):
        pt.open_front_door("acme")


def test_a_new_client_on_an_older_freehand_isnt_put_on_the_internet(tmp_path, monkeypatch):
    from scripts import provision_tenant as pt
    for name, value in (("TENANTS_ROOT", tmp_path / "t"), ("BACKUP_ROOT", tmp_path / "b"),
                        ("CADDY_DIR", tmp_path / "caddy"), ("hash_password", lambda: ("$2a$14$hash", "pw")),
                        ("port_in_use", lambda port: False), ("caddy_running", lambda: True),
                        ("start_tenant", lambda name, port: True),
                        ("front_door_ready", lambda port, seconds=30: False)):
        monkeypatch.setattr(pt, name, value)
    printed = []
    monkeypatch.setattr(pt, "log", lambda msg: printed.append(msg))
    assert pt.provision("acme", "acme.example.com", 8100, False, "tenant", start=True) == 0
    assert not (tmp_path / "caddy" / "sites" / "acme.example.com.site").exists()
    assert "isn't on the internet yet" in "\n".join(printed) and "--open-front-door acme" in "\n".join(printed)


@pytest.mark.parametrize("answer, ready", [
    ({"status": "healthy", "front_door": True}, True),
    ({"status": "healthy", "front_door": False}, False),
    ({"status": "healthy"}, False),                       # from before Dec 2026
])
def test_freehand_itself_says_whether_its_ready(monkeypatch, answer, ready):
    import io
    import urllib.request
    from scripts import provision_tenant as pt
    asked = []
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda url, timeout: asked.append(url) or io.BytesIO(json.dumps(answer).encode()))
    assert pt.front_door_ready(8100, seconds=-1) is ready
    assert asked == ["http://127.0.0.1:8100/health"]


def test_the_welcome_asks_for_a_password_only_for_connecting_apps():
    from scripts import provision_tenant as pt
    w = pt.build_welcome("acme.example.com", "tenant", "the-password")
    assert "Before FreeHand opens" not in w
    assert w.index("When you connect another app to FreeHand") < w.index("the-password")


def test_the_list_says_which_still_have_a_password_in_front(earlier):
    pt, _, _, printed = earlier
    pt.list_tenants()
    assert "password in front (--open-front-door)" in "\n".join(printed)
    pt.open_front_door("acme")
    del printed[:]
    pt.list_tenants()
    assert "own sign-in" in "\n".join(printed)
