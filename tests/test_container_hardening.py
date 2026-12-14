"""Security pass 2: FreeHand's container ran as root, and the image
installed whatever library versions were newest that day.

Now the container starts as root only to hand FreeHand's own folders to
a normal user, then runs FreeHand as that user (scripts/container-start.sh),
with no way to gain rights back (no-new-privileges). And the image
installs exact, fingerprinted library versions from requirements-docker.txt,
on base images pinned by digest.

(Checked in throwaway containers on 7 December 2026: a vault made by root,
like an existing Windows install, was handed over and FreeHand ran as uid
1000 with no capabilities; a vault owned by a Linux user ran as that user;
the browser, PDF making and the voice models folder worked.)"""
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
START = (ROOT / "scripts" / "container-start.sh").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
LOCK = (ROOT / "requirements-docker.txt").read_text(encoding="utf-8")


def _service(compose_text: str, name: str) -> str:
    start = compose_text.index(f"\n  {name}:")
    nxt = re.search(r"\n  [a-z][\w-]*:\n", compose_text[start + 1:])
    return compose_text[start: start + 1 + nxt.start()] if nxt else compose_text[start:]


def test_freehand_runs_as_a_normal_user_after_starting():
    assert START.startswith("#!/bin/sh")
    assert "\r\n" not in START  # Windows line endings would break it in Linux
    # The only way FreeHand itself is started as root: through setpriv,
    # as the chosen normal user.
    assert 'exec setpriv --reuid="$run_uid" --regid="$run_gid" --clear-groups -- "$@"' in START
    assert 'run_uid=$(id -u freehand)' in START  # root-owned vault: the image's user
    # Only FreeHand's own folders change owner, never a person's shared ones.
    assert "for folder in /app/vault /models; do" in START
    assert "/host/" not in START.split("for folder", 1)[1]
    assert "-links +1" in START  # no handing over a hard-linked system file


def test_the_start_script_is_out_of_freehands_reach():
    assert ("COPY --chown=root:root --chmod=755 scripts/container-start.sh "
            "/usr/local/bin/freehand-start") in DOCKERFILE
    assert 'ENTRYPOINT ["/usr/local/bin/freehand-start"]' in DOCKERFILE
    assert DOCKERFILE.rstrip().split("ENTRYPOINT", 1)[1].count("USER freehand") == 1


def test_containers_cant_gain_rights():
    for path in ("compose.yml", "install/compose.yml"):
        text = (ROOT / path).read_text(encoding="utf-8")
        for service in ("freehand", "whatsapp-bridge", "workbench", "workbench-gate"):
            assert "no-new-privileges:true" in _service(text, service), (path, service)
    # Hosted: FreeHand, its bridge, the workbench and its gate (Dec 2026).
    tenant = (ROOT / "scripts" / "provision_tenant.py").read_text(encoding="utf-8")
    assert tenant.count("no-new-privileges:true") == 4


def test_the_image_installs_exact_fingerprinted_libraries():
    assert "pip install --no-cache-dir --require-hashes -r requirements-docker.txt" in DOCKERFILE
    assert "pip install --no-cache-dir --no-deps --no-build-isolation ." in DOCKERFILE
    assert '".[voice,browser]"' not in DOCKERFILE  # the old unlocked install
    pins = re.findall(r"^([A-Za-z0-9_.\-]+)==\S+ \\$", LOCK, re.M)
    assert len(pins) > 30
    blocks = re.split(r"\n(?=[A-Za-z0-9_.\-]+==)", LOCK.split("\n\n")[-1] if "\n\n" in LOCK else LOCK)
    for block in blocks:
        if "==" in block.split("\n", 1)[0]:
            assert "--hash=sha256:" in block, block.split("\n", 1)[0]


def _name(requirement: str) -> str:
    return re.split(r"[<>=!~\[; ]", requirement, 1)[0].lower().replace("_", "-")


def test_the_lock_covers_every_library_freehand_needs():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = list(project["dependencies"])
    for extra in ("voice", "browser"):
        wanted += project["optional-dependencies"][extra]
    locked = {name.lower().replace("_", "-")
              for name in re.findall(r"^([A-Za-z0-9_.\-]+)==", LOCK, re.M)}
    missing = [r for r in wanted if _name(r) not in locked]
    assert not missing, f"requirements-docker.txt is out of date (sh scripts/lock-docker-deps.sh): {missing}"


def test_base_images_are_pinned_by_digest():
    for path in ("Dockerfile", "freehand/bridge/Dockerfile"):
        text = (ROOT / path).read_text(encoding="utf-8")
        froms = re.findall(r"^FROM (\S+)", text, re.M)
        assert froms, path
        for image in froms:
            assert re.search(r"@sha256:[0-9a-f]{64}$", image), (path, image)
    dependabot = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert "package-ecosystem: docker" in dependabot


def test_dependabot_only_refreshes_the_same_python_and_node():
    import yaml
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    [docker] = [u for u in config["updates"] if u["package-ecosystem"] == "docker"]
    ignored = {i["dependency-name"]: set(i["update-types"]) for i in docker["ignore"]}
    assert ignored["python"] == {"version-update:semver-major", "version-update:semver-minor"}
    assert ignored["node"] == {"version-update:semver-major"}
