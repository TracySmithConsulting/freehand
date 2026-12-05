"""DAISY 2.02 (text only), EPUB 3 and web pages from Word (Dec 2026).

Tracy, on the DAISY Africa Regional Network steering committee, wanted
FreeHand to turn a Word document into books blind readers can use: a DAISY
book for players and apps, an EPUB for e-book apps, and a web page.

The checkers here follow the DAISY 2.02 rules (the NCC starts with the
title, no skipped heading levels, every link lands on a SMIL step, every
step on the text, counts in the NCC match) and EPUB 3's (mimetype first and
not compressed, everything in the manifest, a table of contents whose links
work, accessibility metadata)."""
import io
import re
import zipfile
from pathlib import Path

import pytest

docx = pytest.importorskip("docx")
from lxml import etree  # noqa: E402

from core import doc_books as books, doc_notes, documents as d  # noqa: E402

XHTML = "{http://www.w3.org/1999/xhtml}"
OPF = "{http://www.idpf.org/2007/opf}"
PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def png(colour=(200, 30, 30), size=(40, 30)):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "PNG")
    return b.getvalue()


def add_link(paragraph, text, url):
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    rid = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rid)
    run = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = text
    run.append(t)
    link.append(run)
    paragraph._p.append(link)


def make_doc(path: Path, alt=True):
    doc = docx.Document()
    doc.core_properties.title = "Strength in touch"
    doc.core_properties.author = "DeafBlind South Africa"
    doc.add_paragraph("Strength in touch", style="Title")
    doc.add_paragraph("A short guide.")
    doc.add_heading("Chapter 1 - Communication", 1)
    p = doc.add_paragraph("Touch is a ")
    p.add_run("language").bold = True
    p.add_run(" of its ")
    p.add_run("own").italic = True
    p.add_run(". See ")
    add_link(p, "DBSA's site", "https://example.org/dbsa")
    p.add_run(".")
    doc_notes.add_footnote(doc, p, "Nordic Welfare Centre (2024).", after="language")
    doc.add_heading("Hand-under-hand", 3)  # a skipped level
    doc.add_paragraph("Follow the person's lead.", style="List Bullet")
    doc.add_paragraph("Offer your hand.", style="List Bullet 2")
    doc.add_paragraph("Wait.", style="List Bullet")
    doc.add_paragraph("Greet them.", style="List Number")
    doc.add_paragraph("Say your name.", style="List Number")
    doc.add_paragraph("")
    doc.add_picture(io.BytesIO(png()))
    if alt:
        docpr = list(doc.element.body.iter(f"{{{d.WP}}}docPr"))[-1]
        docpr.set("descr", "Two hands, one resting on the other.")
    doc.add_paragraph("Hands together.", style="Caption")
    doc.add_heading("Chapter 2 - Signs & cues", 1)
    table = doc.add_table(rows=3, cols=2)
    for r, (a, b) in enumerate([("Cue", "Meaning"), ("Tap on the lips", "Drink"), ("Palm on shoulder", "Rest")]):
        table.cell(r, 0).text, table.cell(r, 1).text = a, b
    doc.add_heading("2.1 Touch cues", 2)
    doc.add_paragraph("Use the same cue every time <always>.")
    doc.save(str(path))


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "folder", lambda: tmp_path)
    make_doc(tmp_path / "Guide.docx")
    return tmp_path


def files_of(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def xml(data: bytes):
    return etree.fromstring(data, PARSER)


def ids_in(root) -> dict:
    return {e.get("id"): e for e in root.iter() if e.get("id")}


# ── The DAISY 2.02 rules ───────────────────────────────────────────────

MANDATORY_NCC = ("dc:date", "dc:format", "dc:identifier", "dc:language", "dc:publisher", "dc:title",
                 "ncc:charset", "ncc:pageFront", "ncc:pageNormal", "ncc:pageSpecial", "ncc:tocItems",
                 "ncc:totalTime")
ID_RULE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]*$")


def daisy_problems(files: dict) -> list:
    problems = []
    roots = {}
    for name, data in files.items():
        if name.endswith((".html", ".smil")):
            assert data.startswith(b'<?xml version="1.0" encoding="utf-8"?>'), name
            roots[name] = xml(data)
            seen = [e.get("id") for e in roots[name].iter() if e.get("id")]
            if len(seen) != len(set(seen)):
                problems.append(f"{name}: repeated ids")
            problems += [f"{name}: bad id {i}" for i in seen if not ID_RULE.match(i)]
    ncc = roots["ncc.html"]
    meta = {m.get("name"): m.get("content") for m in ncc.iter(f"{XHTML}meta") if m.get("name")}
    problems += [f"ncc: no {m}" for m in MANDATORY_NCC if m not in meta]
    if meta.get("dc:format") != "Daisy 2.02" or meta.get("ncc:multimediaType") != "textNcc":
        problems.append("ncc: format or type")
    body = ncc.find(f"{XHTML}body")
    entries = list(body)
    if not entries or entries[0].tag != f"{XHTML}h1" or entries[0].get("class") != "title":
        problems.append("ncc: doesn't start with the title")
    previous = 0
    for e in entries:
        tag = e.tag.replace(XHTML, "")
        if tag not in ("h1", "h2", "h3", "h4", "h5", "h6", "span", "div") or not e.get("id"):
            problems.append(f"ncc: {tag} not allowed or no id")
            continue
        level = int(tag[1])
        if level > previous + 1:
            problems.append(f"ncc: {e.get('id')} skips a level")
        previous = level
        a = e.find(f"{XHTML}a")
        smil, _, frag = a.get("href").partition("#")
        target = ids_in(roots[smil]).get(frag) if smil in roots else None
        if target is None or target.tag != "par":
            problems.append(f"ncc: {a.get('href')} isn't a SMIL step")
    if int(meta.get("ncc:tocItems", -1)) != len(entries):
        problems.append("ncc: tocItems")
    if int(meta.get("ncc:files", -1)) != len(files):
        problems.append(f"ncc: files {meta.get('ncc:files')} but {len(files)}")
    if int(meta.get("ncc:depth", 0)) != max(int(e.tag[-1]) for e in entries):
        problems.append("ncc: depth")
    for name, root in roots.items():
        if not name.endswith(".smil"):
            continue
        smeta = {m.get("name"): m.get("content") for m in root.iter("meta")}
        if smeta.get("dc:format") != "Daisy 2.02":
            problems.append(f"{name}: no dc:format")
        seqs = root.find("body").findall("seq")
        if len(seqs) != 1 or not seqs[0].get("dur"):
            problems.append(f"{name}: one main seq with dur")
            continue
        pars = seqs[0].findall("par")
        for k, par in enumerate(pars):
            texts = par.findall("text")
            if par.get("endsync") != "last" or len(texts) != 1 or not texts[0].get("id"):
                problems.append(f"{name}: par {par.get('id')}")
                continue
            doc, _, frag = texts[0].get("src").partition("#")
            if doc == "ncc.html" or doc not in roots:
                problems.append(f"{name}: text in {doc}")
                continue
            target = ids_in(roots[doc]).get(frag)
            if target is None:
                problems.append(f"{name}: {texts[0].get('src')} not found")
            elif k == 0 and not re.fullmatch(f"{re.escape(XHTML)}h[1-6]", target.tag):
                problems.append(f"{name}: doesn't start at a heading")
    for name, data in files.items():
        if name.endswith(".html") and name != "ncc.html":
            for img in roots[name].iter(f"{XHTML}img"):
                if img.get("alt") is None or img.get("src") not in files:
                    problems.append(f"{name}: picture {img.get('src')}")
    return problems


# ── The EPUB 3 rules ───────────────────────────────────────────────────

def epub_problems(path: Path) -> list:
    problems = []
    with zipfile.ZipFile(path) as z:
        first = z.infolist()[0]
        if first.filename != "mimetype" or first.compress_type != zipfile.ZIP_STORED or \
                z.read("mimetype") != b"application/epub+zip":
            problems.append("mimetype must come first, uncompressed")
        files = {n: z.read(n) for n in z.namelist()}
    container = xml(files["META-INF/container.xml"])
    opf_path = next(container.iter("{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")).get("full-path")
    opf = xml(files[opf_path])
    base = opf_path.rsplit("/", 1)[0] + "/"
    items = {i.get("id"): i for i in opf.iter(f"{OPF}item")}
    hrefs = {base + i.get("href") for i in items.values()}
    for name in files:
        if name not in ("mimetype", "META-INF/container.xml", opf_path) and name not in hrefs:
            problems.append(f"{name} isn't in the manifest")
    problems += [f"{h} is missing" for h in hrefs if h not in files]
    for ref in opf.iter(f"{OPF}itemref"):
        if ref.get("idref") not in items:
            problems.append(f"spine: {ref.get('idref')}")
    navs = [i for i in items.values() if "nav" in (i.get("properties") or "").split()]
    if len(navs) != 1:
        problems.append("one nav")
    props = [m.get("property") for m in opf.iter(f"{OPF}meta")]
    for needed in ("dcterms:modified", "schema:accessMode", "schema:accessModeSufficient",
                   "schema:accessibilityFeature", "schema:accessibilityHazard", "schema:accessibilitySummary"):
        if needed not in props:
            problems.append(f"no {needed}")
    roots = {n: xml(data) for n, data in files.items() if n.endswith(".xhtml")}
    for name, root in roots.items():
        if not root.get("lang") or not root.get("{http://www.w3.org/XML/1998/namespace}lang"):
            problems.append(f"{name}: no language")
        here = name.rsplit("/", 1)[0] + "/"
        for a in root.iter(f"{XHTML}a"):
            href = a.get("href")
            if href.startswith(("http:", "https:", "mailto:")):
                continue
            target, _, frag = href.partition("#")
            target = (here + target) if target else name
            target = re.sub(r"[^/]+/\.\./", "", target)
            if target not in roots or (frag and frag not in ids_in(roots[target])):
                problems.append(f"{name}: link {href} goes nowhere")
        for img in root.iter(f"{XHTML}img"):
            src = re.sub(r"[^/]+/\.\./", "", here + img.get("src"))
            if img.get("alt") is None or src not in files:
                problems.append(f"{name}: picture {img.get('src')}")
    return problems


# ── The tests ──────────────────────────────────────────────────────────

def test_all_three_are_made_beside_the_original(work):
    said = books.make_book("Guide.docx")
    names = [m["saved_as"] for m in said["made"]]
    assert names == ["Guide (DAISY).zip", "Guide.epub", "Guide.html"]
    assert all((work / n).is_file() for n in names)
    assert said["title"] == "Strength in touch" and said["chapters"] == 3
    assert said["pictures"] == 1 and said["footnotes"] == 1
    assert said["check"] == ["1 heading skipped a level, so it was moved up one in the book."]
    # Again: new names, nothing overwritten.
    again = books.make_book("Guide.docx", ["epub"])
    assert again["made"][0]["saved_as"] == "Guide (2).epub"


def test_the_daisy_book_keeps_the_rules(work):
    books.make_book("Guide.docx", "daisy")
    files = files_of(work / "Guide (DAISY).zip")
    assert daisy_problems(files) == []
    ncc = files["ncc.html"].decode("utf-8")
    headings = re.findall(r'<h(\d)[^>]*><a [^>]*>([^<]*)</a>', ncc)
    assert headings == [("1", "Strength in touch"), ("1", "Chapter 1 - Communication"),
                        ("2", "Hand-under-hand"), ("1", "Chapter 2 - Signs &amp; cues"), ("2", "2.1 Touch cues")]
    assert '<meta name="dc:creator" content="DeafBlind South Africa"/>' in ncc
    assert '<meta name="dc:language" content="en-US" scheme="ISO 639"/>' in ncc  # Word's default template
    assert sorted(files) == ["chapter001.smil", "chapter002.smil", "chapter003.smil", "content001.html",
                             "content002.html", "content003.html", "image001.png", "ncc.html"]
    # Every paragraph, list item, picture, table and footnote is a step a player can move to.
    smil = files["chapter002.smil"].decode("utf-8")
    assert smil.count("<par ") == 11
    chapter = files["content002.html"].decode("utf-8")
    assert "<strong>language</strong>" in chapter and "<em>own</em>" in chapter
    assert '<a href="https://example.org/dbsa">DBSA\'s site</a>' in chapter
    assert '<div class="footnote" id="fn1"><p>1. Nordic Welfare Centre (2024). <a href="#fnref1">' in chapter
    assert '<img src="image001.png" alt="Two hands, one resting on the other."/>' in chapter
    assert 'class="caption">Hands together.</p>' in chapter


def test_the_epub_keeps_the_rules(work):
    books.make_book("Guide.docx", ["epub"])
    assert epub_problems(work / "Guide.epub") == []
    files = files_of(work / "Guide.epub")
    opf = files["EPUB/package.opf"].decode("utf-8")
    for meta in ("<dc:title>Strength in touch</dc:title>", "<dc:language>en-US</dc:language>",
                 '<meta property="schema:accessibilityFeature">alternativeText</meta>',
                 '<meta property="schema:accessibilityFeature">structuralNavigation</meta>',
                 '<meta property="schema:accessibilityFeature">table</meta>',
                 '<meta property="schema:accessMode">visual</meta>'):
        assert meta in opf
    chapter = files["EPUB/text/chapter002.xhtml"].decode("utf-8")
    assert '<a epub:type="noteref" role="doc-noteref" href="#fn1" id="fnref1"><sup>1</sup></a>' in chapter
    assert '<aside epub:type="footnote" role="doc-footnote" id="fn1">' in chapter
    nav = files["EPUB/nav.xhtml"].decode("utf-8")
    assert '<a href="text/chapter002.xhtml#' in nav and "Hand-under-hand" in nav
    table = files["EPUB/text/chapter003.xhtml"].decode("utf-8")
    assert ('<thead><tr><th scope="col">Cue</th><th scope="col">Meaning</th></tr></thead>'
            '<tbody><tr><td>Tap on the lips</td><td>Drink</td></tr>') in table
    assert "Use the same cue every time &lt;always&gt;." in table


def test_lists_nest_and_keep_their_kind(work):
    books.make_book("Guide.docx", ["html"])
    page = (work / "Guide.html").read_text(encoding="utf-8")
    assert re.search(r'<ul id="c\d+"><li id="c\d+-1">Follow the person\'s lead\.<ul><li id="c\d+-2">Offer your '
                     r'hand\.</li></ul></li><li id="c\d+-3">Wait\.</li></ul><ol><li id="c\d+-4">Greet them\.</li>'
                     r'<li id="c\d+-5">Say your name\.</li></ol>', page)


def test_the_web_page_is_one_file_title_first(work):
    books.make_book("Guide.docx", ["html"])
    page = (work / "Guide.html").read_text(encoding="utf-8")
    assert page.startswith('<!DOCTYPE html>\n<html lang="en-US">')
    main = page[page.index("<main>"):]
    assert main.index('<h1 id="title">Strength in touch</h1>') < main.index('<nav aria-label="Contents">')
    assert '<img src="data:image/png;base64,' in page  # the picture is inside the page
    for href in re.findall(r'href="#([^"]+)"', page):
        assert f'id="{href}"' in page


def test_a_picture_without_alt_text_is_mentioned(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "folder", lambda: tmp_path)
    make_doc(tmp_path / "No alt.docx", alt=False)
    said = books.make_book("No alt.docx", ["epub", "daisy"])
    assert any("1 picture has no alt text" in t for t in said["check"])
    opf = files_of(tmp_path / "No alt.epub")["EPUB/package.opf"].decode("utf-8")
    assert "alternativeText" not in opf and "Some pictures have no description." in opf
    chapter = files_of(tmp_path / "No alt (DAISY).zip")["content002.html"].decode("utf-8")
    assert '<img src="image001.png" alt=""/>' in chapter


def test_word_contents_page_and_hidden_copies_are_left_out(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "folder", lambda: tmp_path)
    doc = docx.Document()
    from docx.enum.style import WD_STYLE_TYPE
    for name in ("TOC Heading", "toc 1"):
        if name not in [s.name for s in doc.styles]:
            doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
    doc.add_heading("Report", 1)
    doc.add_paragraph("Contents", style="TOC Heading")
    doc.add_paragraph("Report\t1", style="toc 1")
    p = doc.add_paragraph("Kept ")
    # A text box, as Word saves it: the new copy, and an old-style copy for old Word.
    box = ('<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
           f'xmlns:w="{d.W}"><mc:Choice Requires="wps"><w:drawing><w:txbxContent><w:p><w:r><w:t>In the box</w:t>'
           '</w:r></w:p></w:txbxContent></w:drawing></mc:Choice><mc:Fallback><w:pict><w:txbxContent><w:p><w:r>'
           '<w:t>In the box</w:t></w:r></w:p></w:txbxContent></w:pict></mc:Fallback></mc:AlternateContent>')
    from docx.oxml import parse_xml
    run = p.add_run()
    run._r.append(parse_xml(box))
    doc.save(str(tmp_path / "Report.docx"))
    books.make_book("Report.docx", ["html"])
    page = (tmp_path / "Report.html").read_text(encoding="utf-8")
    assert page.count("In the box") == 1
    assert "Report\t1" not in page and "Report 1" not in page
    assert page.count("<h1") == 1  # the title is the document's own first heading


def test_other_files_are_refused(work):
    (work / "Notes.md").write_text("# Notes", encoding="utf-8")
    with pytest.raises(d.Refused, match="from Word documents"):
        books.make_book("Notes.md")
    with pytest.raises(d.Refused, match="daisy, epub or html"):
        books.make_book("Guide.docx", ["mp3"])


def test_freehand_can_use_it(work):
    import asyncio
    import json
    from core import agent, agent_config, tool_selection
    assert "document_make_book" in agent.WORK_TOOLS and agent_config.TOOL_REGISTRY["document_make_book"] == "read"
    assert "work" in tool_selection.wanted_groups(["make a DAISY book of Guide.docx"])
    said = json.loads(asyncio.run(agent.execute_tool("document_make_book",
                                                     {"file": "Guide.docx", "formats": ["epub"]}))["content"])
    assert said["made"] == [{"saved_as": "Guide.epub", "what": books.LABELS["epub"]}]
