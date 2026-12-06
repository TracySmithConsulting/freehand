"""Security pass 2: LibreOffice's settings folder is FreeHand's own and
private, not a fixed /tmp/freehand-libreoffice another user could make
first on a shared Linux computer."""
import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

from core import doc_render


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(doc_render, "_profile_dir", None)
    yield
    if doc_render._profile_dir:
        shutil.rmtree(doc_render._profile_dir, ignore_errors=True)


def test_the_folder_is_new_and_not_the_old_fixed_one(fresh):
    profile = doc_render._profile()
    assert profile.is_dir()
    assert profile != Path(tempfile.gettempdir()) / "freehand-libreoffice"
    assert profile.name.startswith("freehand-libreoffice-")


def test_a_folder_someone_else_made_first_isnt_used(fresh):
    planted = Path(tempfile.gettempdir()) / "freehand-libreoffice"
    made_here = not planted.exists()
    planted.mkdir(exist_ok=True)
    try:
        assert doc_render._profile() != planted
    finally:
        if made_here:
            shutil.rmtree(planted, ignore_errors=True)


def test_only_this_user_can_open_it(fresh):
    profile = doc_render._profile()
    assert profile.is_dir()
    # Folder permissions only mean this on Linux and Mac (the shared
    # computers this is about); CI checks it there.
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(profile).st_mode) == 0o700


def test_it_is_kept_for_the_next_document_and_made_again_if_removed(fresh):
    first = doc_render._profile()
    assert doc_render._profile() == first
    shutil.rmtree(first)
    second = doc_render._profile()
    assert second.is_dir() and second != first


def test_libreoffice_is_told_to_use_it(fresh, monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(doc_render, "soffice", lambda: "soffice")

    def fake_run(args, **kwargs):
        seen.update(args=args, env=kwargs["env"])
        (tmp_path / "a.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(doc_render.subprocess, "run", fake_run)
    source = tmp_path / "a.docx"
    source.write_bytes(b"x")
    doc_render._to_pdf(source, tmp_path)
    profile = doc_render._profile()
    assert f"-env:UserInstallation={profile.as_uri()}" in seen["args"]
    assert seen["env"]["HOME"] == str(profile)
