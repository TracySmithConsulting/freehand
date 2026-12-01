"""Chapter 8's picture, redone several times (Dec 2026): each swap left
the old picture hidden inside the file (9 MB, eight invisible pictures),
names grew to "(with picture) (with picture) (with picture)", sentence
case missed "Gender-Based" and sentences inside a paragraph, and FreeHand
couldn't look at the DBSA logo picture it was pointed to."""
import asyncio
import io
import zipfile

import pytest

pytest.importorskip("docx")

from docx import Document  # noqa: E402
from PIL import Image  # noqa: E402

from core import agent, doc_images, doc_render, documents as d  # noqa: E402


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "folder", lambda: tmp_path)
    return tmp_path


def png(colour):
    b = io.BytesIO()
    Image.new("RGB", (60, 40), colour).save(b, "PNG")
    return b.getvalue()


def media(path):
    return [n for n in zipfile.ZipFile(path).namelist() if n.startswith("word/media/")]


def test_a_swapped_picture_leaves_nothing_hidden_behind(work):
    doc = Document()
    doc.add_paragraph("Before")
    doc.add_paragraph().add_run().add_picture(io.BytesIO(png((200, 0, 0))))
    doc.add_paragraph("After")
    doc.save(str(work / "ch8.docx"))
    name = "ch8.docx"
    for i, colour in enumerate([(0, 200, 0), (0, 0, 200), (200, 200, 0)]):
        (work / f"p{i}.png").write_bytes(png(colour))
        name = asyncio.run(doc_images.add_picture(picture=f"p{i}.png", file=name, replace_paragraph=1,
                                                  alt_text=f"Picture {i}."))["saved_as"]
    assert len(media(work / name)) == 1  # not four
    assert [p["alt_text"] for p in d._docx_pictures(Document(str(work / name)))] == ["Picture 2."]
    assert name == "ch8 (with picture) (3).docx"  # numbered, not "(with picture) (with picture) ..."


def test_an_edit_clears_out_pictures_hidden_by_earlier_versions(work):
    doc = Document()
    doc.add_paragraph().add_run().add_picture(io.BytesIO(png((1, 2, 3))))
    doc.add_paragraph("Text")
    hidden, _ = doc.part.get_or_add_image(io.BytesIO(png((9, 9, 9))))  # in the file, shown nowhere
    doc.save(str(work / "old.docx"))
    assert len(media(work / "old.docx")) == 2
    out = d.edit("old.docx", [{"font": "Verdana", "size": 12}])
    assert len(media(work / out["saved_as"])) == 1
    assert len(d._docx_pictures(Document(str(work / out["saved_as"])))) == 1


def test_copy_names_dont_keep_growing(tmp_path):
    source = tmp_path / "CHP 8 final - new picture (4) (with picture) (with picture).docx"
    assert d.output_for(source, "with picture").name == "CHP 8 final - new picture (4) (with picture).docx"
    assert d.output_for(tmp_path / "Report (edited) (2).docx", "edited").name == "Report (edited).docx"
    assert d.output_for(tmp_path / "Report.docx", "edited").name == "Report (edited).docx"


@pytest.mark.parametrize("text, keep, expected", [
    ("8.2 Gender-Based Violence, Safety, and Protection", [], "8.2 Gender-based violence, safety, and protection"),
    ("8.3 Self-Advocacy and Empowerment", [], "8.3 Self-advocacy and empowerment"),
    ("Groups such as the south african national council for the blind and DeafSA help. however, not always.",
     ["South African National Council for the Blind"],
     "Groups such as the South African National Council for the Blind and DeafSA help. However, not always."),
])
def test_sentence_case_handles_hyphens_and_sentences(text, keep, expected):
    assert d._recase(text, "sentence", keep) == expected


def test_freehand_can_look_at_a_picture_file(work, monkeypatch):
    (work / "DBSA New Logo.jpg").write_bytes(png((250, 200, 0)))
    seen = []

    async def model(messages, tools=None, config=None):
        seen.append(messages[0]["content"])
        return {"content": "A yellow letter d and b with a raised flat hand between them.", "_usage": {}}
    monkeypatch.setattr(agent, "call_llm", model)
    out = asyncio.run(doc_render.look("DBSA New Logo.jpg", question="What handshape is the B?"))
    assert out["said"].startswith("A yellow letter d and b") and out["file"] == "DBSA New Logo.jpg"
    assert "What handshape is the B?" in seen[0][0]["text"] and seen[0][1]["type"] == "image_url"
