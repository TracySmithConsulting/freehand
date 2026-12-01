"""Reference pictures and paragraph checks (Dec 2026).

The DBSA D and B handshapes came right only when the image service could
see a signer's hands, so document_picture takes reference pictures. And
edits that landed on the wrong paragraph (numbers moved after deletions)
damaged three chapters, so a change can say what its paragraph starts with
and is refused when it doesn't match."""
import asyncio
import io

import pytest

pytest.importorskip("docx")

from docx import Document  # noqa: E402
from PIL import Image  # noqa: E402

from core import doc_images, documents as d  # noqa: E402


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "folder", lambda: tmp_path)
    return tmp_path


def png(colour=(10, 120, 200), size=(80, 50)):
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "PNG")
    return b.getvalue()


def chapter(path):
    doc = Document()
    doc.add_heading("6.10 Education, skills development, and institutional gaps", level=2)
    doc.add_paragraph("Barriers in DeafBlind education are mainly caused by systems.")
    doc.add_paragraph("Organisations such as Blind SA provide services.")
    doc.add_paragraph().add_run().add_picture(io.BytesIO(png()))
    doc.save(str(path))


# ── The paragraph check ────────────────────────────────────────────────

def test_a_change_meant_for_another_paragraph_is_refused(work):
    chapter(work / "c6.docx")
    out = d.edit("c6.docx", [
        {"paragraph": 0, "starts_with": "Modern digital literacy", "text": "Overwritten heading"},
        {"paragraph": 1, "starts_with": "barriers in  DeafBlind", "text": "Barriers in DeafBlind education are caused by systems."},
        {"paragraph": 2, "starts_with": "Organisations such as", "delete": True},
    ])
    assert out["changes"] == ["paragraph 1 rewritten", "paragraph 2 removed"]  # case and spacing don't matter
    assert out["not_done"][0].startswith('paragraph 0: it starts "6.10 Education, skills development, and institu')
    assert "read the document again" in out["not_done"][0]
    texts = [p.text for p in Document(str(work / out["saved_as"])).paragraphs]
    assert texts[0] == "6.10 Education, skills development, and institutional gaps"  # the heading is safe


def test_without_starts_with_edits_work_as_before(work):
    chapter(work / "c6.docx")
    out = d.edit("c6.docx", [{"paragraph": 2, "text": "Changed."}])
    assert out["changes"] == ["paragraph 2 rewritten"] and "not_done" not in out


def test_a_picture_checks_its_paragraph_too(work):
    chapter(work / "c6.docx")
    (work / "new.png").write_bytes(png((200, 0, 0)))
    with pytest.raises(d.Refused, match="Paragraph 2: it starts"):
        asyncio.run(doc_images.add_picture(picture="new.png", file="c6.docx", replace_paragraph=2,
                                           starts_with="Two hands", alt_text="x"))
    out = asyncio.run(doc_images.add_picture(picture="new.png", file="c6.docx", replace_paragraph=3,
                                             starts_with="", alt_text="A red picture."))
    assert [p["alt_text"] for p in d._docx_pictures(Document(str(work / out["saved_as"])))] == ["A red picture."]


# ── Reference pictures ─────────────────────────────────────────────────

class Response:
    status = 200

    def __init__(self, body):
        self.body = body

    async def json(self, content_type=None):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def test_reference_pictures_go_to_openrouter_with_the_stronger_model(work, monkeypatch):
    chapter(work / "c8.docx")
    (work / "hand B.jpg").write_bytes(png((150, 100, 80), size=(2000, 3000)))
    (work / "hand D.jpg").write_bytes(png((140, 90, 70)))
    monkeypatch.setattr(doc_images, "services", lambda: [("agnes", "http://agnes", "k1"), ("openrouter", "http://or", "k2")])
    monkeypatch.setattr(doc_images, "_settings", lambda: {})
    sent = []

    class Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def post(self, url, json=None, headers=None):
            sent.append((url, json))
            import base64
            return Response({"choices": [{"message": {"images": [{"image_url": {
                "url": "data:image/png;base64," + base64.b64encode(png((1, 2, 3))).decode()}}]}}]})
    monkeypatch.setattr(doc_images.aiohttp, "ClientSession", Session)

    async def look(image, request):
        return "Two hands signing.", ""
    monkeypatch.setattr(d, "check_made", look)
    out = asyncio.run(doc_images.add_picture(
        prompt="Left hand: the handshape of reference 2. Right hand: the handshape of reference 1. No text.",
        file="c8.docx", replace_paragraph=3, reference=["hand B.jpg", "hand D.jpg"]))
    assert out["made_by"] == "OpenRouter" and len(sent) == 1  # Agnes can't look at references: skipped
    url, body = sent[0]
    assert url == "http://or/chat/completions" and body["model"] == doc_images.REFERENCE_MODEL
    content = body["messages"][0]["content"]
    assert content[0]["text"].startswith(doc_images.REFERENCE_NOTE) and len(content) == 3
    assert all(c["image_url"]["url"].startswith("data:image/jpeg;base64,") for c in content[1:])
    big = Image.open(io.BytesIO(__import__("base64").b64decode(content[1]["image_url"]["url"].split(",", 1)[1])))
    assert max(big.size) <= 1024  # sent small


def test_references_without_openrouter_say_what_is_needed(work, monkeypatch):
    (work / "ref.png").write_bytes(png())
    monkeypatch.setattr(doc_images, "services", lambda: [("agnes", "http://agnes", "k1")])
    with pytest.raises(d.Refused, match="needs OpenRouter"):
        asyncio.run(doc_images.add_picture(prompt="hands like reference 1", reference="ref.png"))
    with pytest.raises(d.Refused, match="Say what the new picture should show"):
        asyncio.run(doc_images.add_picture(reference="ref.png"))


def test_the_tools_describe_both():
    from core import agent_config
    source = open(agent_config.__file__, encoding="utf-8").read()
    assert "every paragraph change starts_with" in source
    assert '"reference": {"type": "array"' in source and "describe shapes rather than naming letters" in source
