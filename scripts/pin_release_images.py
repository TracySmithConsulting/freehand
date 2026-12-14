"""Names FreeHand's images by fingerprint in a release's compose.yml.

install/compose.yml names its images by a label (":latest", or the
version in FREEHAND_VERSION), and a label can be moved to another image.
When a release is made (.github/workflows/release.yml), its copy of
compose.yml is changed to name each image by its digest too, after
GitHub has confirmed images.yml built it:

    image: ghcr.io/tracysmithconsulting/freehand:0.1.44@sha256:<digest>

Docker then only runs exactly that image. install.sh checks this
compose.yml against the fingerprint written into it, and install.sh has
its own signed build record, so each step is checked.

    python scripts/pin_release_images.py compose.yml 0.1.44 \\
        freehand=sha256:... freehand-whatsapp-bridge=sha256:... freehand-workbench=sha256:...
"""
from __future__ import annotations

import re
import sys

REGISTRY = "ghcr.io/tracysmithconsulting/"
IMAGES = ("freehand", "freehand-whatsapp-bridge", "freehand-workbench")
# How many services use each image: the workbench image runs the workbench
# and its internet gate.
USES = {"freehand": 1, "freehand-whatsapp-bridge": 1, "freehand-workbench": 2}
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def pin(text: str, version: str, digests: dict) -> str:
    """compose.yml's text with each of FreeHand's images named by
    version and digest. Refuses anything unexpected rather than guess."""
    if not _VERSION.match(version):
        raise ValueError(f"not a release version: {version!r}")
    if set(digests) != set(IMAGES):
        raise ValueError(f"need digests for exactly {', '.join(IMAGES)}")
    for name, digest in digests.items():
        if not _DIGEST.match(digest):
            raise ValueError(f"not an image digest for {name}: {digest!r}")
    for name in IMAGES:
        # (compose.yml may have Windows line endings: keep them.)
        line = re.compile(r"^([ \t]*image:[ \t]*)" + re.escape(REGISTRY + name) + r":[^\s@]+([ \t]*\r?)$", re.M)
        text, count = line.subn(
            lambda m: f"{m.group(1)}{REGISTRY}{name}:{version}@{digests[name]}{m.group(2)}", text)
        if count != USES[name]:
            raise ValueError(f"compose.yml should name {name} {USES[name]} time(s); found {count}")
    return text


def main(argv: list) -> int:
    if len(argv) != 2 + len(IMAGES):
        print(__doc__)
        return 2
    path, version, *pairs = argv
    digests = dict(pair.split("=", 1) for pair in pairs)
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(pin(text, version, digests))
    print(f"{path}: images named by fingerprint for {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
