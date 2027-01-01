"""Monthly reminder: is anything FreeHand leans on getting old?

Writes a short report (Markdown) with:

1. **OpenConnector and Hindsight.** FreeHand pins the exact version that was
   tested, and Dependabot doesn't watch those. This compares the version
   noted beside each one in compose.yml with the newest release on GitHub.
2. **The Ollama list.** FreeHand's own list of models goes out of date, so the
   report says when it was last checked, whether each model can still use
   tools, and what Ollama itself suggests now.

It changes nothing. .github/workflows/stay-current.yml runs it once a month
and puts the report in an issue. To run it yourself:

    python scripts/check_new_versions.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = (
    ("OpenConnector", "ghcr.io/oomol-lab/open-connector", "oomol-lab/open-connector",
     "It looks after sign-ins to Gmail, Outlook and other apps."),
    ("Hindsight", "ghcr.io/vectorize-io/hindsight", "vectorize-io/hindsight",
     "It holds people's memories, so back those up before testing."),
)
SUGGESTIONS = "https://ollama.com/api/experimental/model-recommendations"
# Names from other people's sites go into a public issue: only plain ones.
_TAG = re.compile(r"v?\d+(\.\d+){1,3}")
_MODEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,60}:[A-Za-z0-9._-]{1,40}")


def _models():
    """core/ollama_manager.py by itself, so this needs no packages installed."""
    spec = importlib.util.spec_from_file_location("ollama_manager", ROOT / "core" / "ollama_manager.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fetch(url: str) -> dict:
    headers = {"User-Agent": "version-check", "Accept": "application/json"}
    token = os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
        return json.loads(resp.read())


def pinned(image: str, compose: str) -> str:
    """The version noted beside a pinned image: '...@sha256:<digest>  # v1.2.3'."""
    found = re.search(re.escape(image) + r"@sha256:[0-9a-f]{64}[ \t]+#[ \t]*(v\d+(?:\.\d+){1,3})[ \t]*\r?$", compose, re.M)
    if not found:
        raise ValueError(f"compose.yml doesn't say which version of {image} it uses")
    return found.group(1)


def _numbers(version: str) -> tuple:
    parts = [int(n) for n in version.lstrip("v").split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def newest(repo: str) -> str | None:
    """The newest full release's tag, or None if GitHub couldn't say."""
    try:
        tag = str(fetch(f"https://api.github.com/repos/{repo}/releases/latest").get("tag_name") or "")
    except (OSError, ValueError, AttributeError):
        return None
    return tag if _TAG.fullmatch(tag) else None


def program_lines(compose: str) -> list[str]:
    lines = []
    for name, image, repo, note in PROGRAMS:
        ours, latest = pinned(image, compose), newest(repo)
        if latest is None:
            lines.append(f"- **{name}: couldn't check.** FreeHand uses {ours}. "
                         f"[See its releases](https://github.com/{repo}/releases).")
        elif _numbers(latest) > _numbers(ours):
            lines.append(f"- **{name}: {latest} is out.** FreeHand uses {ours}. {note} "
                         f"[What's new in {name}](https://github.com/{repo}/releases), "
                         f"[every change since {ours}](https://github.com/{repo}/compare/{ours}...{latest}).")
        else:
            lines.append(f"- **{name}: up to date** ({ours}).")
    return lines


def ollama_suggests() -> list[str] | None:
    """The models Ollama suggests for people's own computers, or None."""
    try:
        rows = fetch(SUGGESTIONS).get("recommendations") or []
        names = [str(r.get("model") or "") for r in rows if r.get("vram_bytes")]
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return [n for n in names if _MODEL.fullmatch(n) and not n.endswith(":cloud")]


def model_lines(models) -> list[str]:
    says = {True: "can use tools", False: "**can't use tools: take it off the list**", None: "couldn't check"}
    ours = [name for name, _, _ in models.CANDIDATES]
    lines = [f"FreeHand's own list was last checked on {models.day(models.LAST_CHECKED)}:", ""]
    lines += [f"- {name}: {says[models.can_use_tools(name)]}" for name in ours]
    theirs = ollama_suggests()
    lines.append("")
    if theirs is None:
        return lines + ["Ollama's own suggestions couldn't be read this time."]
    new = [n for n in theirs if n not in ours]
    if not new:
        return lines + ["Ollama suggests nothing that isn't on the list."]
    lines += ["Ollama also suggests these, which aren't on the list:", ""]
    return lines + [f"- {name}: {says[models.can_use_tools(name)].replace(': take it off the list', '')}" for name in new]


def report() -> str:
    compose = (ROOT / "compose.yml").read_text(encoding="utf-8")
    return "\n".join([
        "A monthly reminder. Nothing has been changed.", "",
        "## Programs FreeHand comes with", "", *program_lines(compose), "",
        "To update one: test the new version away from real data, then change the version and the "
        "long code after `@sha256:` in `compose.yml`, `install/compose.yml` and "
        "`scripts/provision_tenant.py`.", "",
        "## Models for Ollama", "", *model_lines(_models()), "",
        "Try the list again with a real task that uses a tool. Then change `CANDIDATES` and "
        "`LAST_CHECKED` in `core/ollama_manager.py`.", "",
        "Close this issue when you're done. If it's still open next month, it's updated instead "
        "of a new one being opened.", ""])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(report())
