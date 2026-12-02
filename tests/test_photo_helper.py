"""Taking a photo with the camera coach (Dec 2026).

Tracy wanted help taking a good photo, of herself or of something she'd
made, like a crochet blanket, without seeing the screen. The coach guides
her (the face finder for "me", the AI model for anything else), three
shots are taken and the sharpest kept, it's described with alt text, and
it's saved in the work folder only when she says so."""
import asyncio
import base64
import io
import re
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("onnxruntime")
Image = pytest.importorskip("PIL.Image")
from PIL import ImageFilter  # noqa: E402

from core import camera_coach as cc, documents as d, people  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def jpeg(picture):
    b = io.BytesIO()
    picture.save(b, "JPEG", quality=95)
    return b.getvalue()


def checks(blur=0):
    """A sharp chequerboard, or the same one blurred."""
    a = np.indices((480, 640)).sum(axis=0) // 20 % 2 * 255
    picture = Image.fromarray(a.astype("uint8")).convert("RGB")
    return jpeg(picture.filter(ImageFilter.GaussianBlur(blur)) if blur else picture)


def plain(level):
    return jpeg(Image.new("RGB", (640, 480), (level, level, level)))


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def work(tmp_path, monkeypatch):
    folder = tmp_path / "FreeHand work"
    folder.mkdir()
    monkeypatch.setattr(d, "folder", lambda: folder)
    return folder


@pytest.fixture
def model(monkeypatch):
    """A pretend AI model that can see pictures: says what it's told to."""
    from core import agent
    sent, replies = [], []

    async def fake_call_llm(messages, tools=None, config=None):
        sent.append(messages)
        return {"content": replies.pop(0), "_usage": {"prompt_tokens": 900, "completion_tokens": 30}}
    monkeypatch.setattr(agent, "call_llm", fake_call_llm)
    return sent, replies


# ── The sharpest of three ─────────────────────────────────────────────

def test_the_sharpest_shot_is_kept():
    shots = [checks(blur=4), checks(), checks(blur=1.5)]
    assert cc.sharpest(shots) == 1
    assert cc.sharpness(checks()) > cc.sharpness(checks(blur=1.5)) > cc.sharpness(checks(blur=4))


def test_unreadable_shots_are_never_picked():
    assert cc.sharpest([b"nope", checks(blur=3)]) == 1
    assert cc.sharpest([b"nope"]) == -1
    assert cc.sharpest([]) == -1


# ── The coach, for something else ─────────────────────────────────────

def test_for_something_else_only_the_light_is_checked_here():
    good = cc.look(plain(130), mode="object")
    assert good == {"say": "The light is good.", "ok": True, "tips": [], "faces": 0}
    dark = cc.look(plain(20), mode="object")
    assert not dark["ok"] and "too dark" in dark["say"]
    bright = cc.look(plain(245), mode="object")
    assert not bright["ok"] and "too bright" in bright["say"]
    # For a photo of me, no face is still the first thing said.
    assert "can't see your face" in cc.look(plain(130))["say"]


def test_the_ai_says_when_it_is_ready(model):
    sent, replies = model
    replies += ["NOT READY\nMove it a little to your left, and hold it still.", "**READY**\nIt's centred and sharp."]
    first = run(cc.check_object(plain(130), "my   crochet blanket"))
    assert first == {"ready": False, "say": "Move it a little to your left, and hold it still."}
    assert "my crochet blanket" in sent[0][0]["content"]
    assert "left and right from the person's point of view behind the camera" in sent[0][0]["content"]
    assert run(cc.check_object(plain(130), "")) == {"ready": True, "say": "It's centred and sharp."}


def test_a_model_that_cant_see_says_so(model):
    model[1].append("NO PICTURE")
    assert run(cc.check_object(plain(130), "a mug"))["error"] == cc.NO_PICTURES


def test_over_the_limit_nothing_is_sent(model, monkeypatch):
    from core import ai_use
    monkeypatch.setattr(ai_use, "refusal", lambda *a, **k: "You've used FreeHand's AI 10 times this month.")
    said = run(cc.check_object(plain(130), "a mug"))
    assert said == {"say": "You've used FreeHand's AI 10 times this month.", "ready": False, "over_limit": True}
    assert model[0] == []


# ── Describing it ─────────────────────────────────────────────────────

def test_the_photo_is_described_with_alt_text(model):
    sent, replies = model
    replies.append("Description: A purple and gold blanket fills the picture, sharp and evenly lit.\n"
                   "Alt text: A purple and gold crochet blanket in a granny-square pattern.")
    said = run(cc.describe_photo(checks(), "my blanket"))
    assert said == {"description": "A purple and gold blanket fills the picture, sharp and evenly lit.",
                    "alt": "A purple and gold crochet blanket in a granny-square pattern."}
    assert sent[0][1]["content"][0]["text"] == "This is meant to be a photo of my blanket."
    assert "don't comment on their body" in sent[0][0]["content"]


def test_a_full_size_photo_can_be_described(model):
    model[1].append("Description: A mug.\nAlt text: A white mug.")
    big = jpeg(Image.effect_noise((1920, 1080), 60).convert("RGB"))
    assert len(big) > cc.MAX_IMAGE_BYTES // 8
    assert run(cc.describe_photo(big))["alt"] == "A white mug."


# ── Saving it ─────────────────────────────────────────────────────────

def test_kept_photos_go_in_photos_with_their_alt_text(work):
    first = cc.save_photo(checks(), "My blanket: done!", "A purple crochet blanket.")
    saved = work / first["saved_as"]
    assert saved.parent == work / "Photos"
    assert re.fullmatch(r"My blanket- done! \d{4}-\d\d-\d\d \d\d\.\d\d\.jpg", saved.name)
    exif = Image.open(saved).getexif()
    assert exif[0x010E] == "A purple crochet blanket."
    # Never over another photo.
    second = cc.save_photo(checks(), "My blanket: done!", "")
    assert second["saved_as"] != first["saved_as"] and (work / second["saved_as"]).is_file()
    assert cc.save_photo(checks(), "", "")["saved_as"].startswith(str(Path("Photos") / "Photo "))


def test_saving_needs_the_owner_and_a_work_folder(work, monkeypatch):
    assert cc.save_photo(b"nope", "x", "")["error"] == "That photo couldn't be read."
    monkeypatch.setattr(people, "current", lambda: "thandi")
    assert cc.save_photo(checks(), "x", "")["error"] == "The work folder is only for FreeHand's owner."
    monkeypatch.setattr(people, "current", lambda: people.OWNER_ID)
    monkeypatch.setattr(d, "folder", lambda: None)
    assert cc.save_photo(checks(), "x", "")["error"] == d.NO_FOLDER
    assert not (work / "Photos").exists()


# ── The server and the page ───────────────────────────────────────────

@pytest.fixture
def owner():
    from fastapi.testclient import TestClient
    from server import app, get_or_create_api_key
    return TestClient(app, headers={"X-API-Key": get_or_create_api_key()})


def b64(data):
    return base64.b64encode(data).decode("ascii")


def test_the_server_picks_describes_and_saves(owner, work, model):
    model[1].extend(["Description: A sharp chequerboard.\nAlt text: A black and white chequerboard.",
                     "READY\nIt's ready."])
    r = owner.post("/api/camera/photo/pick", json={"images": [b64(checks(blur=3)), b64(checks())], "what": "a board"})
    assert r.status_code == 200
    assert r.json() == {"best": 1, "description": "A sharp chequerboard.",
                        "alt": "A black and white chequerboard.", "error": ""}
    r = owner.post("/api/camera/check-object", json={"image": b64(checks()), "what": "a board"})
    assert r.json() == {"ready": True, "say": "It's ready."}
    r = owner.post("/api/camera/photo/save", json={"image": b64(checks()), "name": "Board", "alt": "A board."})
    assert r.status_code == 200 and (work / r.json()["saved_as"]).is_file()
    assert owner.post("/api/camera/photo/pick", json={"images": []}).status_code == 400
    assert owner.post("/api/camera/photo/save", json={"image": "!!"}).json()["detail"] == "That picture couldn't be read."
    r = owner.post("/api/camera/look?mode=object", content=plain(130), headers={"Content-Type": "image/jpeg"})
    assert r.json()["say"] == "The light is good."


def test_the_page_takes_photos_only_from_freehand():
    page = (ROOT / "freehand" / "static" / "index.html").read_text(encoding="utf-8")
    script = page[page.index("// ---- Taking a photo"):page.index("// ---- Help on my computer")]
    assert re.findall(r"postJson\('([^']+)'", script) == [
        "/api/camera/check-object", "/api/camera/photo/pick", "/api/camera/photo/save"]
    assert "http" not in re.sub(r"//[^\n]*", "", script)
    # The AI only looks a limited number of times, and auto-take happens once per tick.
    assert "photo.looks >= MAX_LOOKS" in script and "autoBox.checked = false" in script
    for label in ('<legend>What is the photo of?</legend>', 'id="photo-take-btn">Take the photo<',
                  'id="photo-keep-btn">Keep the photo<', '<label for="photo-alt">Alt text</label>'):
        assert label in page
