"""The camera coach: help getting into the picture, without needing to see it.

The console sends a still from the webcam every second or two while the
coach is on, and gets back one short direction ("Move a little to your
left") plus the details. Everything happens on this computer: a small
face-finding model (YuNet, from OpenCV's model collection, MIT licence,
freehand/models/) and some arithmetic on the light. No AI service is
used, nothing is stored, and the picture never leaves the computer.

Directions are from the person's point of view, facing the camera. The
picture from the camera isn't mirrored, so someone too far to their own
right shows up on the left of the picture.
"""
from __future__ import annotations

import io
import math
import re
from pathlib import Path
from typing import List, Optional

MODEL = Path(__file__).resolve().parent.parent / "freehand" / "models" / "face_detection_yunet_2023mar.onnx"
SIZE = 640            # the model takes a 640 x 640 picture
STRIDES = (8, 16, 32)
MIN_SCORE = 0.7
MAX_IMAGE_BYTES = 4 * 1024 * 1024
# A small file can unpack to a huge picture (a PNG of one colour, say), so
# the size in pixels is checked before it's unpacked. 60 million is more
# than a 48-megapixel phone photo.
MAX_PIXELS = 60_000_000


def _open(image: bytes):
    """The picture, not yet unpacked. Too many pixels raises OSError, which
    every caller already turns into "couldn't be read"."""
    from PIL import Image
    try:
        picture = Image.open(io.BytesIO(image))
    except Image.DecompressionBombError as e:
        raise OSError(str(e)) from e
    width, height = picture.size
    if width * height > MAX_PIXELS:
        raise OSError("The picture is too big.")
    return picture

# Head-and-shoulders framing, as a share of the picture.
CENTRE_SLACK = 0.10   # face centre within 10% of the middle, side to side
EYES_HIGHEST, EYES_LOWEST = 0.25, 0.50   # eyes in the upper part of the picture
FACE_SMALLEST, FACE_BIGGEST = 0.20, 0.60  # face height against picture height
TILT_DEGREES = 10     # most people hold their head a little to one side
TURN_SHARE = 0.25     # nose off the middle of the eyes, against eye distance
TOO_DARK, TOO_BRIGHT = 60, 215
BACKLIT_GAP = 45      # background this much brighter than the face
SIDE_LIGHT_GAP = 45   # one side of the face this much brighter than the other

_session = None


def available() -> bool:
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError:
        return False
    return MODEL.is_file()


def _model():
    global _session
    if _session is None:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2  # a check every second or two: keep it light
        _session = ort.InferenceSession(str(MODEL), sess_options=opts, providers=["CPUExecutionProvider"])
    return _session


def _faces(rgb) -> List[dict]:
    """Faces in the picture (a numpy RGB array), biggest first, in pixels."""
    import numpy as np
    from PIL import Image

    h, w = rgb.shape[:2]
    scale = SIZE / max(h, w)
    small = Image.fromarray(rgb).resize((max(1, round(w * scale)), max(1, round(h * scale))))
    canvas = np.zeros((SIZE, SIZE, 3), dtype=np.float32)
    arr = np.asarray(small, dtype=np.float32)
    canvas[:arr.shape[0], :arr.shape[1]] = arr[:, :, ::-1]  # the model wants BGR
    blob = canvas.transpose(2, 0, 1)[None]

    session = _model()
    names = [o.name for o in session.get_outputs()]
    out = dict(zip(names, session.run(None, {session.get_inputs()[0].name: blob})))

    found = []
    for s in STRIDES:
        cols = SIZE // s
        cls = np.clip(out[f"cls_{s}"][0, :, 0], 0, 1)
        obj = np.clip(out[f"obj_{s}"][0, :, 0], 0, 1)
        score = np.sqrt(cls * obj)
        for i in np.nonzero(score >= MIN_SCORE)[0]:
            r, c = divmod(int(i), cols)
            bx, by, bw, bh = out[f"bbox_{s}"][0, i]
            cx, cy = (c + bx) * s, (r + by) * s
            fw, fh = math.exp(bw) * s, math.exp(bh) * s
            k = out[f"kps_{s}"][0, i]
            points = [((k[2 * n] + c) * s / scale, (k[2 * n + 1] + r) * s / scale) for n in range(5)]
            found.append({"score": float(score[i]),
                          "box": ((cx - fw / 2) / scale, (cy - fh / 2) / scale, fw / scale, fh / scale),
                          "points": points})
    return _keep_best(found)


def _keep_best(found: List[dict]) -> List[dict]:
    """Drop overlapping finds of the same face (non-maximum suppression)."""
    def overlap(a, b):
        ax, ay, aw, ah = a
        bx, by, bw, bh = b
        ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
        iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
        inter = ix * iy
        union = aw * ah + bw * bh - inter
        return inter / union if union > 0 else 0.0

    kept = []
    for f in sorted(found, key=lambda f: f["score"], reverse=True):
        if all(overlap(f["box"], k["box"]) < 0.3 for k in kept):
            kept.append(f)
    return sorted(kept, key=lambda f: f["box"][2] * f["box"][3], reverse=True)


def _brightness(grey, box=None) -> Optional[float]:
    if box is None:
        return float(grey.mean())
    h, w = grey.shape
    x, y, bw, bh = box
    x0, y0 = max(0, int(x)), max(0, int(y))
    x1, y1 = min(w, int(x + bw)), min(h, int(y + bh))
    if x1 <= x0 or y1 <= y0:
        return None
    return float(grey[y0:y1, x0:x1].mean())


def _cheeks(grey, points):
    """Brightness of the person's right and left cheek areas."""
    right_eye, left_eye, nose, right_mouth, left_mouth = points
    gap = math.dist(right_eye, left_eye)
    if gap <= 0:
        return None, None
    top = min(right_eye[1], left_eye[1]) - 0.3 * gap
    bottom = max(right_mouth[1], left_mouth[1]) + 0.1 * gap
    outer_right = min(right_eye[0], right_mouth[0]) - 0.3 * gap
    outer_left = max(left_eye[0], left_mouth[0]) + 0.3 * gap
    middle = nose[0]
    return (_brightness(grey, (outer_right, top, middle - outer_right, bottom - top)),
            _brightness(grey, (middle, top, outer_left - middle, bottom - top)))


def _light(grey, face: Optional[dict]) -> List[str]:
    """What's wrong with the light, most important first."""
    overall = _brightness(grey)
    if face is None:
        if overall < TOO_DARK:
            return ["The room is too dark for the camera. Turn on a light, or face a window."]
        return []
    x, y, w, h = face["box"]
    on_face = _brightness(grey, face["box"])
    if on_face is None:
        return []
    tips = []
    if on_face < TOO_DARK:
        background = (overall * grey.size - on_face * w * h) / max(1.0, grey.size - w * h)
        if background - on_face > BACKLIT_GAP:
            tips.append("The light is behind you, so your face is dark. Turn to face the light, "
                        "or put a lamp in front of you.")
        else:
            tips.append("Your face is too dark. Add a light in front of you, a little above the camera.")
    elif on_face > TOO_BRIGHT:
        tips.append("Your face is too bright. Move the light further away, or turn it away from you a little.")
    # One side in shadow: the cheeks either side of the nose, eyes to mouth,
    # so hair and the background don't count. The picture's left is the
    # person's right.
    their_right, their_left = _cheeks(grey, face["points"])
    if their_right is not None and their_left is not None and abs(their_right - their_left) > SIDE_LIGHT_GAP:
        side = "right" if their_right > their_left else "left"
        other = "left" if side == "right" else "right"
        tips.append(f"The light is mostly on your {side} side, so your {other} side is in shadow. "
                    f"Move the light more in front of you.")
    return tips


def _placing(face: dict, width: int, height: int) -> List[str]:
    """Where to move, most important first, from the person's point of view."""
    x, y, w, h = face["box"]
    right_eye, left_eye, nose = face["points"][0], face["points"][1], face["points"][2]
    tips = []

    if x < 0 or y < 0 or x + w > width or y + h > height:
        tips.append("Part of your face is out of the picture.")

    size = h / height
    if size > FACE_BIGGEST:
        tips.append("You're too close. Move back a little.")
    elif size < FACE_SMALLEST:
        tips.append("You're quite far away. Move a little closer.")

    across = (x + w / 2) / width
    if across < 0.5 - CENTRE_SLACK:
        tips.append("Move a little to your left.")
    elif across > 0.5 + CENTRE_SLACK:
        tips.append("Move a little to your right.")

    eyes = (right_eye[1] + left_eye[1]) / 2 / height
    if eyes > EYES_LOWEST:
        tips.append("You're low in the picture. Tilt the camera down a little, or sit up higher.")
    elif eyes < EYES_HIGHEST:
        tips.append("You're high in the picture. Tilt the camera up a little, or sit a little lower.")

    tilt = math.degrees(math.atan2(left_eye[1] - right_eye[1], left_eye[0] - right_eye[0]))
    if tilt > TILT_DEGREES:
        tips.append("Your head is tilted towards your left shoulder. Straighten up a little.")
    elif tilt < -TILT_DEGREES:
        tips.append("Your head is tilted towards your right shoulder. Straighten up a little.")

    eye_gap = math.dist(right_eye, left_eye)
    if eye_gap > 0:
        turn = (nose[0] - (right_eye[0] + left_eye[0]) / 2) / eye_gap
        if turn > TURN_SHARE:
            tips.append("You're turned a little to your left. Turn to face the camera.")
        elif turn < -TURN_SHARE:
            tips.append("You're turned a little to your right. Turn to face the camera.")
    return tips


def look(image: bytes, mode: str = "me") -> dict:
    """Check one still from the camera.

    Returns {"say": one short direction, "ok": whether all is well,
    "tips": every direction, most important first, "faces": how many}.
    For a photo of something else (mode "object"), only the light is
    checked here: the face finder can't tell where a blanket is.
    """
    if not image:
        return {"error": "No picture came from the camera."}
    if len(image) > MAX_IMAGE_BYTES:
        return {"error": "The picture is too big."}
    if not available():
        return {"error": "The camera coach isn't set up in this FreeHand. Updating FreeHand should fix it."}
    import numpy as np
    from PIL import Image, UnidentifiedImageError
    try:
        picture = _open(image).convert("RGB")
    except (UnidentifiedImageError, OSError):
        return {"error": "That picture couldn't be read."}
    rgb = np.asarray(picture)
    grey = np.asarray(picture.convert("L"), dtype=np.float32)
    height, width = grey.shape

    if mode == "object":
        tips = _light(grey, None)
        if _brightness(grey) > TOO_BRIGHT:
            tips.append("The picture is too bright. Move it out of direct sunlight, or away from the lamp.")
        say = "The light is good." if not tips else tips[0]
        return {"say": say, "ok": not tips, "tips": tips, "faces": 0}

    faces = _faces(rgb)
    face = faces[0] if faces else None
    tips: List[str] = []
    if face is None:
        tips.append("I can't see your face. Check the camera is pointing at you and nothing is covering it.")
        tips += _light(grey, None)
    else:
        tips += _placing(face, width, height)
        tips += _light(grey, face)
        if len(faces) > 1:
            tips.append(f"I can see {len(faces)} faces. I'm guiding the biggest one, which should be you.")

    ok = face is not None and not tips
    say = "You're well placed: centred, a good distance away, and the light is good." if ok else tips[0]
    return {"say": say, "ok": ok, "tips": tips, "faces": len(faces)}


# ── Asking the AI about the picture ─────────────────────────────────────
# Only when the person asks: one picture and their question go to their
# AI model, like a message does (and counted like one). FreeHand doesn't
# keep the picture, and it isn't added to the chat history.

ASK_SIDE = 768          # longest side sent: enough to see creases, fewer tokens
MAX_QUESTION = 300
DEFAULT_QUESTION = "How do I look on camera? Is there anything I should fix before recording?"
ASK_PROMPT = (
    "You help a blind person check how they look on camera, before they record a video or join a "
    "video call. Answer their question about the picture plainly and kindly, in no more than four "
    "short sentences. Be specific and honest about anything they'd want to fix: creases, stains, "
    "hair, something in their teeth, clutter or anything embarrassing behind them, the light. Say "
    "left and right from their own point of view, facing the camera (the picture isn't mirrored, so "
    "the left of the picture is their right). Don't comment on their body, weight or looks unless "
    "they ask, and don't try to say who anyone in the picture is. If there is no picture, or you "
    "can't see it, reply with exactly: NO PICTURE"
)
NO_PICTURES = ("Your AI model couldn't look at the picture. Some models can't see pictures. Under AI model, "
               "choose one that can, for example a recent GPT, Claude or Gemini model.")


def _small_jpeg(image: bytes) -> Optional[bytes]:
    from PIL import Image, UnidentifiedImageError
    try:
        picture = _open(image).convert("RGB")
    except (UnidentifiedImageError, OSError):
        return None
    picture.thumbnail((ASK_SIDE, ASK_SIDE))
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=80)
    return out.getvalue()


def _cant_see(error: str) -> bool:
    e = error.lower()
    return any(w in e for w in ("image", "vision", "multimodal", "multi-modal", "image_url", "content type")) \
        or e.startswith("llm api error 400")


async def ask(image: bytes, question: str = "") -> dict:
    """Ask the person's AI model about one still from the camera.

    Returns {"answer"} (or {"answer", "over_limit"} when they've used their
    AI for now), or {"error"} in plain words.
    """
    question = " ".join((question or "").split())[:MAX_QUESTION] or DEFAULT_QUESTION
    result = await _vision(image, ASK_PROMPT, question)
    if result.get("answer") and not result.get("over_limit"):
        from core import children
        children.record("Camera: " + question, {"text": result["answer"], "usage": result["usage"], "tools_used": []})
    return result


async def _vision(image: bytes, system: str, text: str, max_bytes: int = MAX_IMAGE_BYTES) -> dict:
    """One picture and some words to the person's AI model, counted like a
    message. Returns {"answer", "usage"}, {"answer", "over_limit"} or
    {"error"} in plain words."""
    import base64
    from core import agent, ai_use, children
    if not image:
        return {"error": "No picture came from the camera."}
    if len(image) > max_bytes:
        return {"error": "The picture is too big."}
    small = _small_jpeg(image)
    if small is None:
        return {"error": "That picture couldn't be read."}

    over = children.refusal() or ai_use.refusal()  # the same limits as a message
    if over:
        return {"answer": over, "over_limit": True}
    children.count_message()

    picture = "data:image/jpeg;base64," + base64.b64encode(small).decode("ascii")
    messages = [
        {"role": "system", "content": system + children.guidance()},
        {"role": "user", "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": picture}},
        ]},
    ]
    reply = await agent.call_llm(messages)
    if "error" in reply:
        error = str(reply["error"])
        return {"error": NO_PICTURES if _cant_see(error) else
                "Your AI service didn't answer, so I couldn't look. Try again in a moment."}
    u = reply.get("_usage") or {}
    usage = {"calls": 1, "prompt_tokens": int(u.get("prompt_tokens") or 0),
             "completion_tokens": int(u.get("completion_tokens") or 0)}
    ai_use.count(usage)
    children.count_ai(usage)
    answer = agent.strip_reasoning(str(reply.get("content") or "")).strip()
    if answer.upper().rstrip(".").startswith("NO PICTURE"):
        # A model that can't see pictures, saying so instead of guessing.
        return {"error": NO_PICTURES}
    if not answer:
        return {"error": "Your AI model didn't say anything about the picture. Try asking another way."}
    return {"answer": answer, "usage": usage}


# ── Taking a photo ──────────────────────────────────────────────────────
# Of the person (the coach above guides them), or of something they hold
# up or put down, like a crochet blanket. For something else, the face
# finder can't help, so the AI model looks every few seconds, only while
# the person has asked it to. The console takes three shots; the sharpest
# is kept, described, and saved in the work folder only when they say so.

MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_WHAT = 120
SHARP_SIDE = 640

OBJECT_PROMPT = (
    "You help a blind person take a good photo of something: {what}. Look at the picture from their "
    "camera and reply with exactly two lines.\n"
    "Line 1: READY if the whole of it is in the picture, roughly centred, in focus, well lit and not "
    "hidden behind anything; otherwise NOT READY.\n"
    "Line 2: one short direction to make the photo better, or, if it's ready, one short sentence "
    "saying so. Use plain words like move it left, closer, further away, lower, higher, more light, "
    "hold it still. Say left and right from the person's point of view behind the camera, and "
    "mention anything distracting in the background. If you can't see it at all, say what you can see.\n"
    "If there is no picture, or you can't see it, reply with exactly: NO PICTURE"
)
DESCRIBE_PROMPT = (
    "You describe a photo a blind person has just taken, so they can decide whether to keep it, and "
    "give them alt text for when they share it. Reply with exactly two lines.\n"
    "Line 1 starts with 'Description:' then two or three short sentences: what's in the photo, how "
    "well it's framed and lit, whether it's sharp, and anything they'd want to know before sharing "
    "it, like clutter behind it.\n"
    "Line 2 starts with 'Alt text:' then one sentence of alt text for sharing the photo, describing "
    "what matters, without saying 'image of' or 'photo of'.\n"
    "If people are in it, describe them without guessing who they are, and don't comment on their "
    "body, weight or looks. If there is no picture, or you can't see it, reply with exactly: NO PICTURE"
)


def _clean_what(what: str) -> str:
    return " ".join(str(what or "").split())[:MAX_WHAT]


def sharpness(image: bytes) -> float:
    """How sharp a picture is: the spread of edges at a set size (a
    blurred or shaken shot scores low). Everything on this computer."""
    import numpy as np
    from PIL import Image, UnidentifiedImageError
    try:
        picture = _open(image).convert("L")
    except (UnidentifiedImageError, OSError):
        return -1.0
    picture.thumbnail((SHARP_SIDE, SHARP_SIDE))
    g = np.asarray(picture, dtype=np.float32)
    if g.shape[0] < 3 or g.shape[1] < 3:
        return 0.0
    edges = g[1:-1, :-2] + g[1:-1, 2:] + g[:-2, 1:-1] + g[2:, 1:-1] - 4 * g[1:-1, 1:-1]
    return float(edges.var())


def sharpest(images: List[bytes]) -> int:
    """Which of a few shots is the sharpest (-1 when none can be read)."""
    scores = [sharpness(i) for i in images]
    best = max(range(len(scores)), key=lambda i: scores[i], default=-1)
    return best if best >= 0 and scores[best] >= 0 else -1


async def check_object(image: bytes, what: str) -> dict:
    """Is the thing ready for its photo? Returns {"ready", "say"} (or
    {"say", "over_limit"}, or {"error"})."""
    what = _clean_what(what) or "the thing they're photographing"
    result = await _vision(image, OBJECT_PROMPT.format(what=what), f"Is {what} ready for its photo?")
    if "answer" not in result:
        return result
    if result.get("over_limit"):
        return {"say": result["answer"], "ready": False, "over_limit": True}
    lines = [l.strip() for l in result["answer"].splitlines() if l.strip()]
    first = lines[0].upper().strip(".:* ") if lines else ""
    ready = first == "READY"
    if first in ("READY", "NOT READY"):
        lines = lines[1:]
    say = " ".join(lines).strip() or ("It looks ready." if ready else "Not quite ready yet.")
    return {"ready": ready, "say": say}


async def describe_photo(image: bytes, what: str = "") -> dict:
    """A short description, to decide whether to keep it, and alt text.
    Returns {"description", "alt"} or {"error"}."""
    what = _clean_what(what)
    result = await _vision(image, DESCRIBE_PROMPT, f"This is meant to be a photo of {what}." if what else
                           "Describe this photo.", max_bytes=MAX_PHOTO_BYTES)
    if "answer" not in result:
        return result
    if result.get("over_limit"):
        return {"error": result["answer"]}
    description, alt = [], ""
    for line in result["answer"].splitlines():
        line = line.strip().strip("*").strip()
        if line.lower().startswith("alt text:"):
            alt = line[len("alt text:"):].strip()
        elif line.lower().startswith("description:"):
            description.append(line[len("description:"):].strip())
        elif line and not alt:
            description.append(line)
    text = " ".join(description).strip()
    return {"description": text or alt, "alt": alt or text}


def save_photo(image: bytes, name: str = "", alt: str = "") -> dict:
    """Save the photo in the work folder's Photos folder, never over
    another file, with its alt text inside it (the picture's description,
    which Windows shows as its title). Returns {"saved_as"} or {"error"}."""
    from datetime import datetime
    from PIL import Image, UnidentifiedImageError
    from core import documents
    if not image:
        return {"error": "There's no photo to save."}
    if len(image) > MAX_PHOTO_BYTES:
        return {"error": "The photo is too big."}
    try:
        documents._owner()
    except documents.Refused as e:
        return {"error": str(e)}
    place = documents.folder()
    if not place:
        return {"error": documents.NO_FOLDER}
    try:
        picture = _open(image).convert("RGB")
    except (UnidentifiedImageError, OSError):
        return {"error": "That photo couldn't be read."}
    photos = place / "Photos"
    photos.mkdir(exist_ok=True)
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", _clean_what(name)).strip(" .") or "Photo"
    path = documents.new_path(photos / f"{clean} {datetime.now():%Y-%m-%d %H.%M}.jpg")
    exif = Image.Exif()
    alt = " ".join(str(alt or "").split())[:1000]
    if alt:
        exif[0x010E] = alt                                     # the picture's description
        exif[0x9C9B] = (alt + "\0").encode("utf-16-le")        # its title in Windows
    picture.save(path, "JPEG", quality=92, exif=exif)
    return {"saved_as": documents._rel(path)}
