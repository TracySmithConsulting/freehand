"""The install setup (install/compose.yml) runs FreeHand from published
images, so an install needs no source code (docs/design/granny-installer.md,
step 1). It must stay in step with the developers' compose.yml."""
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL = yaml.safe_load((ROOT / "install" / "compose.yml").read_text(encoding="utf-8"))
DEV = yaml.safe_load((ROOT / "compose.yml").read_text(encoding="utf-8"))
WORKFLOW = (ROOT / ".github" / "workflows" / "images.yml").read_text(encoding="utf-8")


def test_nothing_is_built_everything_is_an_image():
    for name, service in INSTALL["services"].items():
        assert "build" not in service, name
        assert service.get("image"), name


def test_freehand_and_the_bridge_come_from_this_projects_published_images():
    services = INSTALL["services"]
    assert services["freehand"]["image"] == "ghcr.io/tracysmithconsulting/freehand:${FREEHAND_VERSION:-latest}"
    assert services["whatsapp-bridge"]["image"].startswith("ghcr.io/tracysmithconsulting/freehand-whatsapp-bridge:")
    # ...which the workflow publishes.
    assert "ghcr.io/tracysmithconsulting/${{ matrix.name }}" in WORKFLOW
    assert "name: freehand\n" in WORKFLOW and "name: freehand-whatsapp-bridge\n" in WORKFLOW


def test_the_other_services_are_the_same_pinned_images_as_for_developers():
    for name in ("open-connector", "hindsight"):
        assert INSTALL["services"][name]["image"] == DEV["services"][name]["image"], name
        assert "@sha256:" in INSTALL["services"][name]["image"]


def test_freehand_gets_everything_it_needs():
    want = {e.split("=", 1)[0] for e in DEV["services"]["freehand"]["environment"]}
    have = {e.split("=", 1)[0] for e in INSTALL["services"]["freehand"]["environment"]}
    # Hosted extras (Composio for Facebook and Instagram) are set up per client, not by installers.
    optional = {"COMPOSIO_API_KEY", "COMPOSIO_AUTH_CONFIG_FACEBOOK", "COMPOSIO_AUTH_CONFIG_INSTAGRAM",
                "COMPOSIO_BASE_URL"}
    assert want - optional <= have


def test_no_program_can_fill_the_disk_with_its_messages():
    for setup in (INSTALL, DEV):
        for name, service in setup["services"].items():
            assert service["logging"] == {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}, name


def test_only_this_computer_can_reach_it():
    for name, service in INSTALL["services"].items():
        for port in service.get("ports", []):
            if name == "freehand":
                continue  # the next test
            assert str(port).startswith("127.0.0.1:"), (name, port)


def test_freehand_listens_to_this_computer_only_until_the_owner_chooses_otherwise():
    """FREEHAND_LISTEN in .env is the owner's choice to use FreeHand from
    other devices on their network (docs/other-devices.md). Without it,
    only this computer, in both setups; and FreeHand is told which."""
    for setup in (INSTALL, DEV):
        freehand = setup["services"]["freehand"]
        assert freehand["ports"] == ["${FREEHAND_LISTEN:-127.0.0.1}:8000:8000"]
        assert "FREEHAND_LISTEN=${FREEHAND_LISTEN:-127.0.0.1}" in freehand["environment"]


def test_the_published_images_leave_out_private_files():
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    for private in ("vault/", ".env", "**/auth_info_baileys/", "*.key"):
        assert private in ignored, private
    bridge_ignored = (ROOT / "freehand" / "bridge" / ".dockerignore").read_text(encoding="utf-8")
    assert "auth_info_baileys/" in bridge_ignored and ".env" in bridge_ignored


# ── The workbench (Dec 2026): in ready-made installs too ────────────────

def test_the_workbench_comes_from_the_published_image_with_the_same_fences():
    for name in ("workbench", "workbench-gate"):
        mine, dev = INSTALL["services"][name], DEV["services"][name]
        assert mine["image"] == "ghcr.io/tracysmithconsulting/freehand-workbench:${FREEHAND_VERSION:-latest}"
        for key in ("cap_drop", "cap_add", "security_opt", "read_only", "tmpfs", "pids_limit", "mem_limit",
                    "cpus", "networks", "volumes", "command", "user", "environment", "init", "healthcheck"):
            assert mine.get(key) == dev.get(key), (name, key)
    assert "name: freehand-workbench\n" in WORKFLOW and "context: workbench\n" in WORKFLOW


def test_the_workbench_network_is_sealed_and_freehand_is_on_it():
    assert INSTALL["networks"]["workbench"] == {"internal": True}
    freehand = INSTALL["services"]["freehand"]
    assert "workbench" in freehand["networks"] and "workbench-key:/run/workbench:ro" in freehand["volumes"]
    assert INSTALL["volumes"]["projects"]["name"] == "freehand-projects"


def test_linux_installs_give_the_workbench_the_vaults_group():
    install = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "grep -q '^GID=' \"$HOME_DIR/.env\"" in install and "stat -c %g \"$HOME_DIR/vault\"" in install
