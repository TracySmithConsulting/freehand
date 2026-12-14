"""A release's compose.yml names FreeHand's images by fingerprint (digest),
after GitHub confirms images.yml built and signed them, so an install
from that release runs exactly those images (security pass 2: installs
didn't check the images they ran).

(Checked 7 December 2026 against the real v0.1.43 images: the digest
lookup and signature check in release.yml found and verified both, a
signature from another workflow was refused, and docker compose read
the pinned file.)"""
import re
from pathlib import Path

import pytest

from scripts.pin_release_images import IMAGES, pin

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "install" / "compose.yml").read_text(encoding="utf-8")
RELEASE = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
DIGESTS = {"freehand": "sha256:" + "a" * 64, "freehand-whatsapp-bridge": "sha256:" + "b" * 64,
           "freehand-workbench": "sha256:" + "c" * 64}


def test_both_images_are_named_by_version_and_digest():
    out = pin(COMPOSE, "0.1.44", DIGESTS)
    for name in IMAGES:
        assert f"image: ghcr.io/tracysmithconsulting/{name}:0.1.44@{DIGESTS[name]}" in out
    assert "${FREEHAND_VERSION" not in out
    # Nothing else changes.
    changed = [(a, b) for a, b in zip(COMPOSE.splitlines(), out.splitlines()) if a != b]
    # Four lines: the workbench image runs the workbench and its gate.
    assert len(changed) == 4 and len(COMPOSE.splitlines()) == len(out.splitlines())


def test_windows_line_endings_are_kept():
    crlf = COMPOSE.replace("\r\n", "\n").replace("\n", "\r\n")
    out = pin(crlf, "0.1.44", DIGESTS)
    assert out.count(":0.1.44@sha256:") == 4
    assert "\n" not in out.replace("\r\n", "")


@pytest.mark.parametrize("version, digests", [
    ("latest", DIGESTS),                                         # not a release
    ("0.1.44", {"freehand": DIGESTS["freehand"]}),               # one missing
    ("0.1.44", {**DIGESTS, "freehand": "sha256:abc"}),           # not a digest
    ("0.1.44", {**DIGESTS, "freehand": "latest"}),
    ("0.1.44", {**DIGESTS, "other": "sha256:" + "d" * 64}),      # an extra one
])
def test_anything_unexpected_is_refused(version, digests):
    with pytest.raises(ValueError):
        pin(COMPOSE, version, digests)


def test_a_compose_file_without_the_image_is_refused():
    with pytest.raises(ValueError):
        pin(COMPOSE.replace("freehand-whatsapp-bridge:", "something-else:"), "0.1.44", DIGESTS)


def test_the_release_pins_only_signed_images_before_fingerprinting_compose():
    wait = RELEASE.index("Wait for this release's images, and check their signatures")
    pinning = RELEASE.index("python3 scripts/pin_release_images.py install-files/compose.yml")
    fingerprint = RELEASE.index("hash=$(sha256sum install-files/compose.yml")
    attest = RELEASE.index("Attest where the files came from")
    assert wait < pinning < fingerprint < attest
    assert '--signer-workflow "$GITHUB_REPOSITORY/.github/workflows/images.yml"' in RELEASE
    assert re.search(r"gh attestation verify \"oci://\$image@\$found\"", RELEASE)
