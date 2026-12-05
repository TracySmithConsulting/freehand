"""Books for reading: DAISY 2.02, EPUB 3 and a web page (Dec 2026).

Tracy is on the DAISY Africa Regional Network steering committee. Organisations
she works with write in Word, and blind readers want the book on a DAISY
player, in an e-book app or in a browser. FreeHand makes all three from a
Word document in the work folder, text only (no recorded audio):

- DAISY 2.02, text only (ncc:multimediaType "textNcc"): ncc.html with the
  headings, a content file and a SMIL file for each chapter, pictures, in
  one .zip. DAISY players and apps (EasyReader, Dolphin, Victor Reader,
  AMIS) move by heading and by paragraph, and read it with their own voice.
- EPUB 3: a chapter file for each Heading 1, a table of contents, and
  accessibility metadata (what the book offers, schema.org terms), so e-book
  apps and stores can say it's accessible.
- A web page: one .html file, pictures inside it, with a contents list.

Everything comes from one reading of the Word document: headings (a
skipped level is moved up, because DAISY players and screen readers
navigate by level), paragraphs with bold, italics and links, real bullets
and numbered lists, tables with header rows, pictures with their alt text,
and footnotes (placed at the end of their chapter, with a link back).
Comments, deleted tracked changes, Word's own contents page and empty
paragraphs are left out.

The spec doesn't say what a SMIL file's length is with no audio: it's 0
here (dur="0.000s", ncc:totalTime "00:00:00"), as text-only DAISY tools do.
"""
from __future__ import annotations

import base64
import html
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core import documents
from core.documents import Refused

W = documents.W
A = documents.A
R = documents.R
WP = documents.WP
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
ADEC = "http://schemas.microsoft.com/office/drawing/2017/decorative"

FORMATS = ("daisy", "epub", "html")
GENERATOR = "FreeHand"
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/svg+xml": ".svg"}
SKIP_STYLES = re.compile(r"^(TOC( Heading| \d)?|Table of Contents|Contents ?\d*)$", re.I)


def _w(tag: str) -> str:
    return f"{{{W}}}{tag}"


def _iter(el, tag):
    """el.iter(tag), leaving out Word's old-style copies (mc:Fallback)."""
    for child in el:
        if not isinstance(child.tag, str) or child.tag == f"{{{MC}}}Fallback":
            continue
        if child.tag == tag:
            yield child
        yield from _iter(child, tag)


def esc(text: str) -> str:
    return html.escape(text or "", quote=True)


# ── The book, read once from Word ──────────────────────────────────────

@dataclass
class Picture:
    data: bytes
    media_type: str
    alt: str
    name: str = ""


@dataclass
class Block:
    kind: str                 # heading, p, caption, list, table, figure
    html: str = ""            # inline XHTML (heading, p, caption)
    level: int = 0            # heading level 1-6
    text: str = ""            # plain text (headings: the contents entry)
    items: list = field(default_factory=list)   # list: [(depth, kind, html)]
    rows: list = field(default_factory=list)    # table: [[(html, is_header, colspan, rowspan)]]
    picture: Optional[Picture] = None
    id: str = ""


@dataclass
class Book:
    title: str
    language: str
    author: str
    blocks: List[Block]
    notes: Dict[str, str]                      # footnote id -> inline XHTML
    pictures: List[Picture]
    told: List[str]                            # what to tell the person
    missing_alt: int = 0


class _Reader:
    """Word document -> Book."""

    def __init__(self, doc):
        self.doc = doc
        self.pictures: List[Picture] = []
        self.no_alt = 0
        self.notes: Dict[str, str] = {}
        self.note_xml = {}
        notes = documents._notes.footnotes(doc)
        if notes is not None:
            for n in notes.findall(_w("footnote")):
                if n.get(_w("type")) in (None, "normal"):
                    self.note_xml[n.get(_w("id"))] = n

    # Inline content: text, bold, italics, links, pictures, footnote numbers.
    def inline(self, el, pictures_out: Optional[list] = None) -> str:
        out: List[str] = []
        self._walk(el, out, False, False, None, pictures_out)
        text = "".join(out)
        text = re.sub(r"</strong><strong>|</em><em>", "", text)
        return text.strip()

    def _walk(self, el, out, bold, italic, link, pictures_out):
        for child in el:
            tag = child.tag if isinstance(child.tag, str) else ""
            if tag in (_w("del"), _w("moveFrom"), _w("instrText"), _w("delText"), _w("pPr"), _w("rPr"),
                       _w("commentRangeStart"), _w("commentRangeEnd"), f"{{{MC}}}Fallback"):
                continue
            if tag == _w("hyperlink"):
                rid = child.get(f"{{{R}}}id")
                url = None
                if rid and rid in self.doc.part.rels and self.doc.part.rels[rid].is_external:
                    url = self.doc.part.rels[rid].target_ref
                self._walk(child, out, bold, italic, url if url and re.match(r"^(https?|mailto):", url, re.I) else None,
                           pictures_out)
            elif tag == _w("r"):
                b, i = self._run_style(child, bold, italic)
                for part in child:
                    ptag = part.tag if isinstance(part.tag, str) else ""
                    if ptag == _w("t"):
                        out.append(self._styled(html.escape(part.text or "", quote=False), b, i, link))
                    elif ptag == _w("tab"):
                        out.append(" ")
                    elif ptag in (_w("br"), _w("cr")):
                        out.append(" " if part.get(_w("type")) == "page" else "<br/>")
                    elif ptag == _w("footnoteReference"):
                        nid = part.get(_w("id"))
                        if nid in self.note_xml:
                            out.append(f"\x00note:{nid}\x00")
                    elif ptag in (_w("drawing"), _w("pict")) or ptag == f"{{{MC}}}AlternateContent":
                        self._pictures(part, out, pictures_out)
                        for box in _iter(part, _w("txbxContent")):
                            for p in _iter(box, _w("p")):
                                t = self.inline(p)
                                if t:
                                    out.append(" " + t + " ")
            elif tag in (_w("ins"), _w("moveTo"), _w("smartTag"), _w("fldSimple"), _w("sdt"), _w("sdtContent"),
                         f"{{{MC}}}AlternateContent", f"{{{MC}}}Choice", _w("customXml")):
                self._walk(child, out, bold, italic, link, pictures_out)

    def _run_style(self, r, bold, italic):
        rpr = r.find(_w("rPr"))
        b, i = bold, italic
        if rpr is not None:
            for tag, kind in ((_w("b"), "b"), (_w("i"), "i")):
                e = rpr.find(tag)
                if e is not None:
                    on = e.get(_w("val"), "true") not in ("0", "false", "off")
                    if kind == "b":
                        b = on
                    else:
                        i = on
            style = rpr.find(_w("rStyle"))
            name = (style.get(_w("val")) if style is not None else "") or ""
            if name in ("Strong", "Bold"):
                b = True
            if name in ("Emphasis", "Italic"):
                i = True
        return b, i

    @staticmethod
    def _styled(text, b, i, link):
        if not text:
            return ""
        if i:
            text = f"<em>{text}</em>"
        if b:
            text = f"<strong>{text}</strong>"
        if link:
            text = f'<a href="{esc(link)}">{text}</a>'
        return text

    def _pictures(self, el, out, pictures_out):
        for docpr in _iter(el, f"{{{WP}}}docPr"):
            holder = docpr.getparent()
            blip = next(holder.iter(f"{{{A}}}blip"), None) if holder is not None else None
            rid = blip.get(f"{{{R}}}embed") if blip is not None else None
            if not rid or rid not in self.doc.part.related_parts:
                continue
            part = self.doc.part.related_parts[rid]
            media = part.content_type
            if media not in IMAGE_TYPES:
                continue  # EMF/WMF drawings: e-book apps can't show them
            alt = (docpr.get("descr") or docpr.get("title") or "").strip()
            decorative = any(e.get("val") in ("1", "true") for e in docpr.iter(f"{{{ADEC}}}decorative"))
            if decorative or alt.lower() in ("decorative", "decorative image"):
                alt = ""
            elif documents._no_alt(alt):
                self.no_alt += 1
                alt = ""
            pic = Picture(part.blob, media, alt)
            self.pictures.append(pic)
            pic.name = f"image{len(self.pictures):03d}{IMAGE_TYPES[media]}"
            if pictures_out is not None:
                pictures_out.append(pic)
            else:
                out.append(f"\x00img:{len(self.pictures) - 1}\x00")

    # Blocks
    def read(self) -> List[Block]:
        blocks: List[Block] = []
        for el in self.doc.element.body:
            self._block(el, blocks)
        return blocks

    def _block(self, el, blocks):
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag == _w("sdt"):
            gallery = el.find(f"{_w('sdtPr')}/{_w('docPartObj')}/{_w('docPartGallery')}")
            if gallery is not None and "contents" in (gallery.get(_w("val")) or "").lower():
                return  # Word's contents page: the book has its own
            content = el.find(_w("sdtContent"))
            for child in (content if content is not None else []):
                self._block(child, blocks)
        elif tag == _w("p"):
            self._paragraph(el, blocks)
        elif tag == _w("tbl"):
            self._table(el, blocks)

    def _style_name(self, p) -> str:
        ppr = p.find(_w("pPr"))
        sid = ppr.find(_w("pStyle")).get(_w("val")) if ppr is not None and ppr.find(_w("pStyle")) is not None else ""
        if not sid:
            return "Normal"
        try:
            return self.doc.styles.get_by_id(sid, 1).name or sid  # 1 = paragraph style
        except Exception:
            return sid

    def _paragraph(self, el, blocks):
        from docx.text.paragraph import Paragraph
        style = self._style_name(el)
        if SKIP_STYLES.match(style):
            return
        pics: list = []
        text = self.inline(el, pics)
        plain = html.unescape(re.sub(r"<[^>]+>|\x00[^\x00]*\x00", "", text)).strip()
        level = documents._heading_level(style)
        if level is None:
            ppr = el.find(_w("pPr"))
            outline = ppr.find(_w("outlineLvl")) if ppr is not None else None
            if outline is not None and (outline.get(_w("val")) or "9").isdigit() and int(outline.get(_w("val"))) < 6:
                level = int(outline.get(_w("val"))) + 1
        for pic in pics:
            blocks.append(Block("figure", picture=pic))
        if not plain:
            return
        if level is not None:
            first_title = level == 0 and not any(b.id == "title" for b in blocks)
            blocks.append(Block("heading", html=text, level=max(1, level), text=plain,
                                **({"id": "title"} if first_title else {})))
            return
        p = Paragraph(el, self.doc._body)
        kind = documents._list_kind(self.doc, p)
        if kind:
            ppr = el.find(_w("pPr"))
            ilvl = ppr.find(f"{_w('numPr')}/{_w('ilvl')}") if ppr is not None else None
            second_level = re.match(r"List(?: Bullet| Number| Paragraph)? ([2-9])$", style)
            if ilvl is None and second_level:  # "List Bullet 2": Word's own style for the next level in
                depth = int(second_level.group(1)) - 1
            else:
                style_obj = p.style  # the level may come from the paragraph's style
                while ilvl is None and style_obj is not None:
                    sppr = style_obj.element.pPr
                    ilvl = sppr.find(f"{_w('numPr')}/{_w('ilvl')}") if sppr is not None else None
                    style_obj = style_obj.base_style
                depth = int(ilvl.get(_w("val"))) if ilvl is not None and (ilvl.get(_w("val")) or "").isdigit() else 0
            item_text = documents.TYPED_BULLET.sub("", text, count=1) if text else text
            if blocks and blocks[-1].kind == "list":
                blocks[-1].items.append((depth, kind, item_text))
            else:
                blocks.append(Block("list", items=[(depth, kind, item_text)]))
            return
        blocks.append(Block("caption" if style == "Caption" else "p", html=text, text=plain))

    def _table(self, el, blocks):
        rows = []
        header_rows = 0
        spans: Dict[int, Tuple[int, int]] = {}   # column -> (row index, cell index) a vertical merge started in
        for r_i, tr in enumerate(el.findall(_w("tr"))):
            trpr = tr.find(_w("trPr"))
            if trpr is not None and trpr.find(_w("tblHeader")) is not None and header_rows == r_i:
                header_rows += 1
            row, col = [], 0
            for tc in tr.findall(_w("tc")):
                tcpr = tc.find(_w("tcPr"))
                span = tcpr.find(_w("gridSpan")) if tcpr is not None else None
                colspan = int(span.get(_w("val"))) if span is not None and (span.get(_w("val")) or "").isdigit() else 1
                vmerge = tcpr.find(_w("vMerge")) if tcpr is not None else None
                if vmerge is not None and vmerge.get(_w("val"), "continue") == "continue" and col in spans:
                    start_r, start_c = spans[col]
                    cell = rows[start_r][start_c]
                    rows[start_r][start_c] = (cell[0], cell[1], cell[2], cell[3] + 1)
                    col += colspan
                    continue
                parts = [self.inline(p) for p in tc.findall(_w("p"))]
                parts = [x for x in parts if x]
                content = parts[0] if len(parts) == 1 else "".join(f"<p>{x}</p>" for x in parts)
                if vmerge is not None:
                    spans[col] = (r_i, len(row))
                else:
                    spans.pop(col, None)
                row.append((content, False, colspan, 1))
                col += colspan
            rows.append(row)
        if not rows:
            return
        if header_rows == 0 and len(rows) > 1:
            header_rows = 1  # most tables' first row says what the columns are
        rows = [[(c[0], i < header_rows, c[2], c[3]) for c in row] for i, row in enumerate(rows)]
        blocks.append(Block("table", rows=rows, level=header_rows))


def read(path: Path, title: str = "", author: str = "") -> Book:
    import docx
    doc = docx.Document(str(path))
    reader = _Reader(doc)
    blocks = reader.read()
    for nid, note in reader.note_xml.items():
        parts = [reader.inline(p) for p in note.findall(_w("p"))]
        reader.notes[nid] = " ".join(x for x in parts if x)
    props = doc.core_properties
    told: List[str] = []
    if not title:
        title = (props.title or "").strip()
    if not title:
        named = next((b for b in blocks if b.kind == "heading" and b.id == "title"), None) or \
            next((b for b in blocks if b.kind == "heading"), None)
        title = named.text if named else path.stem
    language = documents._docx_default_lang(doc) or "en-ZA"
    # The title is the book's first heading (DAISY needs it so). A Title
    # paragraph after a cover picture moves up above it.
    first = next((i for i, b in enumerate(blocks) if b.kind == "heading"), None)
    if first is not None and blocks[first].id == "title" and first > 0:
        blocks.insert(0, blocks.pop(first))
    if not (blocks and blocks[0].kind == "heading" and blocks[0].id == "title"):
        first = next((i for i, b in enumerate(blocks) if b.kind == "heading"), None)
        if first == 0 and blocks[0].text.strip().lower() == title.strip().lower():
            blocks[0].id = "title"
        else:
            blocks.insert(0, Block("heading", html=esc(title), level=1, text=title, id="title"))
    # No skipped levels: Heading 1 then Heading 3 becomes 1 then 2.
    previous, moved = 0, 0
    for b in blocks:
        if b.kind != "heading":
            continue
        if b.id == "title":
            b.level = 1
        elif b.level > previous + 1:
            b.level = previous + 1
            moved += 1
        previous = b.level
    if moved:
        told.append(f"{moved} heading{'s' if moved != 1 else ''} skipped a level, so "
                    f"{'they were' if moved != 1 else 'it was'} moved up one in the book.")
    if reader.no_alt:
        told.append(f"{reader.no_alt} picture{'s have' if reader.no_alt != 1 else ' has'} no alt text, so a "
                    "reader hears nothing for "
                    f"{'them' if reader.no_alt != 1 else 'it'}. Make an accessible copy first "
                    "(document_fix_accessibility), then make the book from that.")
    for n, b in enumerate(blocks, 1):
        if not b.id:
            b.id = f"c{n:05d}"
    return Book(title, language, author or (props.author or "").strip(), blocks, reader.notes, reader.pictures,
                told, reader.no_alt)


# ── Writing XHTML ──────────────────────────────────────────────────────

def _chapters(book: Book) -> List[List[Block]]:
    """One chapter per level-1 heading (the title's chapter holds what
    comes before the first one)."""
    chapters: List[List[Block]] = []
    for b in book.blocks:
        if b.kind == "heading" and b.level == 1 and not (chapters and b.id != "title" and
                                                         all(x.id == "title" for x in chapters[-1])):
            chapters.append([b])
        elif chapters:
            chapters[-1].append(b)
        else:
            chapters.append([b])
    return chapters


class _Writer:
    """Blocks -> XHTML, for one kind of output."""

    def __init__(self, book: Book, kind: str, picture_src):
        self.book, self.kind, self.picture_src = book, kind, picture_src
        self.note_numbers: Dict[str, int] = {}
        self.ids: List[Tuple[str, str]] = []  # (id, what) of each readable block, in order

    def _fill(self, text: str, pending: list) -> str:
        def note(m):
            nid = m.group(1)
            n = self.note_numbers.setdefault(nid, len(self.note_numbers) + 1)
            pending.append(nid)
            if self.kind == "epub":
                return (f'<a epub:type="noteref" role="doc-noteref" href="#fn{n}" id="fnref{n}">'
                        f'<sup>{n}</sup></a>')
            return f'<a href="#fn{n}" id="fnref{n}" class="noteref"><sup>{n}</sup></a>'

        def img(m):
            pic = self.book.pictures[int(m.group(1))]
            return f'<img src="{esc(self.picture_src(pic))}" alt="{esc(pic.alt)}"/>'
        text = re.sub(r"\x00note:([^\x00]*)\x00", note, text)
        return re.sub(r"\x00img:(\d+)\x00", img, text)

    def blocks(self, blocks: List[Block]) -> str:
        out, pending = [], []
        for b in blocks:
            out.append(self.block(b, pending))
        if pending:
            out.append(self.footnotes(pending))
        return "\n".join(out)

    def block(self, b: Block, pending: list) -> str:
        if b.kind == "heading":
            self.ids.append((b.id, "heading"))
            cls = ' class="title"' if b.id == "title" and self.kind == "daisy" else ""
            return f'<h{b.level} id="{b.id}"{cls}>{self._fill(b.html, pending)}</h{b.level}>'
        if b.kind in ("p", "caption"):
            self.ids.append((b.id, "p"))
            cls = ' class="caption"' if b.kind == "caption" else ""
            return f'<p id="{b.id}"{cls}>{self._fill(b.html, pending)}</p>'
        if b.kind == "figure":
            self.ids.append((b.id, "figure"))
            img = f'<img src="{esc(self.picture_src(b.picture))}" alt="{esc(b.picture.alt)}"/>'
            if self.kind == "daisy":
                return f'<div id="{b.id}" class="figure">{img}</div>'
            return f'<figure id="{b.id}">{img}</figure>'
        if b.kind == "list":
            return self._list(b, pending)
        if b.kind == "table":
            self.ids.append((b.id, "table"))
            return self._table(b, pending)
        return ""

    def _list(self, b: Block, pending: list) -> str:
        out: List[str] = []
        stack: List[str] = []   # open list tags
        for n, (depth, kind, text) in enumerate(b.items):
            tag = "ol" if kind == "number" else "ul"
            depth = min(depth, len(stack))  # never jump two levels in
            while len(stack) > depth + 1:
                out.append(f"</li></{stack.pop()}>")
            if len(stack) == depth + 1:
                if stack[-1] != tag:
                    out.append(f"</li></{stack.pop()}>")
                else:
                    out.append("</li>")
            if len(stack) == depth:
                attrs = f' id="{b.id}"' if not out else ""
                out.append(f"<{tag}{attrs}>")
                stack.append(tag)
            item_id = f"{b.id}-{n + 1}"
            self.ids.append((item_id, "li"))
            out.append(f'<li id="{item_id}">{self._fill(text, pending)}')
        while stack:
            out.append(f"</li></{stack.pop()}>")
        return "".join(out)

    def _table(self, b: Block, pending: list) -> str:
        out = [f'<table id="{b.id}">']
        head = [r for r in b.rows[:b.level]]
        body = b.rows[b.level:]
        if head:
            out.append("<thead>")
            for row in head:
                out.append("<tr>" + "".join(self._cell(c, pending) for c in row) + "</tr>")
            out.append("</thead>")
        out.append("<tbody>")
        for row in body:
            out.append("<tr>" + "".join(self._cell(c, pending) for c in row) + "</tr>")
        out.append("</tbody></table>")
        return "".join(out)

    def _cell(self, cell, pending: list) -> str:
        content, header, colspan, rowspan = cell
        tag = "th" if header else "td"
        attrs = (' scope="col"' if header else "") + (f' colspan="{colspan}"' if colspan > 1 else "") + \
            (f' rowspan="{rowspan}"' if rowspan > 1 else "")
        return f"<{tag}{attrs}>{self._fill(content, pending)}</{tag}>"

    def footnotes(self, pending: list) -> str:
        items = []
        for nid in dict.fromkeys(pending):
            n = self.note_numbers[nid]
            note = self._fill(self.book.notes.get(nid, ""), [])
            back = f' <a href="#fnref{n}">Back to the text</a>'
            self.ids.append((f"fn{n}", "note"))
            if self.kind == "epub":
                items.append(f'<aside epub:type="footnote" role="doc-footnote" id="fn{n}"><p>{n}. {note}{back}'
                             f'</p></aside>')
            else:
                items.append(f'<div class="footnote" id="fn{n}"><p>{n}. {note}{back}</p></div>')
        heading = "<h2>Notes</h2>" if self.kind == "html" else ""
        if self.kind == "epub":
            return f'<section epub:type="footnotes" role="doc-endnotes">{"".join(items)}</section>'
        return f'<div class="notes">{heading}{"".join(items)}</div>'


CSS = """body { font-family: Verdana, Arial, sans-serif; line-height: 1.5; max-width: 45em; margin: 0 auto; padding: 1em; }
img { max-width: 100%; height: auto; }
figure { margin: 1em 0; }
.caption { font-style: italic; }
table { border-collapse: collapse; margin: 1em 0; }
th, td { border: 1px solid #555; padding: 0.3em 0.6em; text-align: left; vertical-align: top; }
nav ol { list-style: none; padding-left: 1.5em; }
.notes, section[role="doc-endnotes"] { border-top: 1px solid #555; margin-top: 2em; font-size: 0.95em; }
"""


# ── A web page ─────────────────────────────────────────────────────────

def make_html(book: Book) -> str:
    def src(pic: Picture) -> str:
        return f"data:{pic.media_type};base64," + base64.b64encode(pic.data).decode("ascii")
    w = _Writer(book, "html", src)
    # The title first, then the contents, then the book.
    title, _, body = w.blocks(book.blocks).partition("\n")
    contents = _nested_contents(book.blocks, lambda b: f"#{b.id}")
    return (f'<!DOCTYPE html>\n<html lang="{esc(book.language)}">\n<head>\n<meta charset="utf-8"/>\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"/>\n'
            f'<title>{esc(book.title)}</title>\n'
            + (f'<meta name="author" content="{esc(book.author)}"/>\n' if book.author else "")
            + f'<meta name="generator" content="{GENERATOR}"/>\n<style>\n{CSS}</style>\n</head>\n<body>\n'
            f'<main>\n{title}\n<nav aria-label="Contents"><h2>Contents</h2>\n{contents}\n</nav>\n{body}\n</main>\n'
            f'</body>\n</html>\n')


def _nested_contents(blocks: List[Block], href, skip_title: bool = True) -> str:
    """Headings as nested lists, each level inside the one above."""
    heads = [b for b in blocks if b.kind == "heading" and not (skip_title and b.id == "title")]
    if not heads:
        heads = [b for b in blocks if b.kind == "heading"]
    if not heads:
        return ""
    out, depth = [], 0
    base = min(h.level for h in heads)
    for h in heads:
        level = min(h.level - base + 1, depth + 1)
        if level > depth:
            out.append("<ol>")
            depth += 1
        else:
            out.append("</li>")
            while depth > level:
                out.append("</ol></li>")
                depth -= 1
        out.append(f'<li><a href="{esc(href(h))}">{esc(h.text)}</a>')
    out.append("</li>")
    while depth > 1:
        out.append("</ol></li>")
        depth -= 1
    out.append("</ol>")
    return "".join(out)


# ── EPUB 3 ─────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def make_epub(book: Book, identifier: str) -> Dict[str, bytes]:
    """The EPUB's files, path -> bytes (mimetype first)."""
    chapters = _chapters(book)
    where: Dict[str, str] = {}
    for n, chapter in enumerate(chapters, 1):
        for b in chapter:
            where[b.id] = f"text/chapter{n:03d}.xhtml"
    files: Dict[str, bytes] = {"mimetype": b"application/epub+zip"}
    files["META-INF/container.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '<rootfiles><rootfile full-path="EPUB/package.opf" media-type="application/oebps-package+xml"/>'
        '</rootfiles>\n</container>\n').encode("utf-8")
    lang = esc(book.language)
    w = _Writer(book, "epub", lambda pic: f"../images/{pic.name}")
    for n, chapter in enumerate(chapters, 1):
        title = next((b.text for b in chapter if b.kind == "heading"), book.title)
        body = w.blocks(chapter)
        files[f"EPUB/text/chapter{n:03d}.xhtml"] = (
            '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
            f'lang="{lang}" xml:lang="{lang}">\n<head>\n<meta charset="utf-8"/>\n<title>{esc(title)}</title>\n'
            '<link rel="stylesheet" type="text/css" href="../css/book.css"/>\n</head>\n<body>\n'
            f'<section epub:type="{"titlepage" if n == 1 and chapter[0].id == "title" and len(chapters) > 1 else "chapter"}" '
            f'aria-labelledby="{chapter[0].id}">\n{body}\n</section>\n</body>\n</html>\n').encode("utf-8")
    contents = _nested_contents(book.blocks, lambda b: f"{where[b.id]}#{b.id}", skip_title=False)
    first_chapter = where[chapters[1][0].id] if len(chapters) > 1 else where[chapters[0][0].id]
    files["EPUB/nav.xhtml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{lang}" xml:lang="{lang}">\n<head>\n<meta charset="utf-8"/>\n<title>Contents</title>\n</head>\n'
        f'<body>\n<nav epub:type="toc" id="toc" role="doc-toc"><h1>Contents</h1>\n{contents}\n</nav>\n'
        '<nav epub:type="landmarks" id="landmarks" hidden="hidden"><h2>Landmarks</h2><ol>'
        f'<li><a epub:type="toc" href="nav.xhtml#toc">Contents</a></li>'
        f'<li><a epub:type="bodymatter" href="{first_chapter}">Start of the book</a></li>'
        '</ol></nav>\n</body>\n</html>\n').encode("utf-8")
    files["EPUB/css/book.css"] = CSS.encode("utf-8")
    for pic in book.pictures:
        files[f"EPUB/images/{pic.name}"] = pic.data
    # The package: what's in it, in what order, and what it offers readers.
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="css" href="css/book.css" media-type="text/css"/>']
    spine = []
    for n in range(1, len(chapters) + 1):
        manifest.append(f'<item id="chapter{n:03d}" href="text/chapter{n:03d}.xhtml" '
                        f'media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="chapter{n:03d}"/>')
    for pic in book.pictures:
        manifest.append(f'<item id="{Path(pic.name).stem}" href="images/{pic.name}" media-type="{pic.media_type}"/>')
    has_pictures = bool(book.pictures)
    all_alt = not book.missing_alt
    features = ["structuralNavigation", "tableOfContents", "readingOrder", "displayTransformability"]
    if has_pictures and all_alt:
        features.append("alternativeText")
    if any(b.kind == "table" for b in book.blocks):
        features.append("table")
    summary = ("This e-book has a table of contents and real headings, so you can move by chapter and by "
               "heading. " + ("Pictures have descriptions (alt text). " if has_pictures and all_alt else
                              "Some pictures have no description. " if has_pictures else "")
               + "It is text that e-book apps can read aloud and show in large print. It has no recorded audio.")
    meta = [f'<dc:identifier id="pub-id">{esc(identifier)}</dc:identifier>',
            f'<dc:title>{esc(book.title)}</dc:title>',
            f'<dc:language>{lang}</dc:language>',
            *([f'<dc:creator>{esc(book.author)}</dc:creator>'] if book.author else []),
            f'<meta property="dcterms:modified">{_now().strftime("%Y-%m-%dT%H:%M:%SZ")}</meta>',
            '<meta property="schema:accessMode">textual</meta>',
            *(['<meta property="schema:accessMode">visual</meta>'] if has_pictures else []),
            '<meta property="schema:accessModeSufficient">textual</meta>',
            *(f'<meta property="schema:accessibilityFeature">{f}</meta>' for f in features),
            '<meta property="schema:accessibilityHazard">none</meta>',
            f'<meta property="schema:accessibilitySummary">{esc(summary)}</meta>',
            f'<meta name="generator" content="{GENERATOR}"/>']
    files["EPUB/package.opf"] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id" xml:lang="{lang}">\n'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n' + "\n".join(meta) + "\n</metadata>\n"
        "<manifest>\n" + "\n".join(manifest) + "\n</manifest>\n"
        "<spine>\n" + "\n".join(spine) + "\n</spine>\n</package>\n").encode("utf-8")
    return files


def write_epub(files: Dict[str, bytes], out: Path) -> None:
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), files["mimetype"], compress_type=zipfile.ZIP_STORED)
        for name, data in files.items():
            if name != "mimetype":
                z.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)


# ── DAISY 2.02, text only ──────────────────────────────────────────────

XHTML_DOCTYPE = ('<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
                 '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">')
SMIL_DOCTYPE = '<!DOCTYPE smil PUBLIC "-//W3C//DTD SMIL 1.0//EN" "http://www.w3.org/TR/REC-smil/SMIL10.dtd">'


def make_daisy(book: Book, identifier: str) -> Dict[str, bytes]:
    """The DAISY book's files, name -> bytes. Each chapter has a content
    file (the text) and a SMIL file (the reading order: one step per
    heading, paragraph, list item, picture, table and footnote)."""
    chapters = _chapters(book)
    lang = esc(book.language)
    files: Dict[str, bytes] = {}
    ncc_entries: List[str] = []
    w = _Writer(book, "daisy", lambda pic: pic.name)
    ncc_n = 0
    max_depth = 1
    title_meta = f'<meta name="dc:title" content="{esc(book.title)}"/>'
    count = len(chapters)
    for n, chapter in enumerate(chapters, 1):
        content, smil = f"content{n:03d}.html", f"chapter{n:03d}.smil"
        w.ids = []
        body = w.blocks(chapter)
        links = (f'<link rel="start" href="content001.html"/>\n'
                 + (f'<link rel="previous" href="content{n - 1:03d}.html"/>\n' if n > 1 else "")
                 + (f'<link rel="next" href="content{n + 1:03d}.html"/>\n' if n < count else ""))
        title = next((b.text for b in chapter if b.kind == "heading"), book.title)
        files[content] = (
            f'<?xml version="1.0" encoding="utf-8"?>\n{XHTML_DOCTYPE}\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang}" lang="{lang}">\n<head>\n'
            f'<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>\n<title>{esc(title)}</title>\n'
            f'<meta name="dc:identifier" content="{esc(identifier)}"/>\n{links}</head>\n<body>\n{body}\n'
            '</body>\n</html>\n').encode("utf-8")
        pars = []
        for k, (target, what) in enumerate(w.ids, 1):
            pars.append(f'<par endsync="last" id="par{n:03d}_{k:05d}">'
                        f'<text src="{content}#{target}" id="txt{n:03d}_{k:05d}"/></par>')
        files[smil] = (
            f'<?xml version="1.0" encoding="utf-8"?>\n{SMIL_DOCTYPE}\n<smil>\n<head>\n'
            '<meta name="dc:format" content="Daisy 2.02"/>\n'
            f'{title_meta}\n<meta name="dc:identifier" content="{esc(identifier)}"/>\n'
            f'<meta name="ncc:generator" content="{GENERATOR}"/>\n'
            '<meta name="ncc:totalElapsedTime" content="00:00:00"/>\n'
            '<meta name="ncc:timeInThisSmil" content="00:00:00"/>\n'
            '<layout><region id="txtView"/></layout>\n</head>\n<body>\n<seq dur="0.000s">\n'
            + "\n".join(pars) + "\n</seq>\n</body>\n</smil>\n").encode("utf-8")
        # The NCC lists every heading, each pointing at its step in the SMIL.
        step_of = {target: f"par{n:03d}_{k:05d}" for k, (target, _) in enumerate(w.ids, 1)}
        for b in chapter:
            if b.kind != "heading":
                continue
            ncc_n += 1
            max_depth = max(max_depth, b.level)
            cls = ' class="title"' if b.id == "title" else (' class="section"' if b.level > 1 else ' class="chapter"')
            ncc_entries.append(f'<h{b.level}{cls} id="nav{ncc_n:05d}"><a href="{smil}#{step_of[b.id]}">'
                               f'{esc(b.text)}</a></h{b.level}>')
    for pic in book.pictures:
        files[pic.name] = pic.data
    today = _now().strftime("%Y-%m-%d")
    total_files = len(files) + 1  # and the NCC itself
    publisher = book.author or "Unknown"
    meta = [
        f'<meta name="dc:title" content="{esc(book.title)}"/>',
        *([f'<meta name="dc:creator" content="{esc(book.author)}"/>'] if book.author else []),
        f'<meta name="dc:date" content="{today}" scheme="yyyy-mm-dd"/>',
        '<meta name="dc:format" content="Daisy 2.02"/>',
        f'<meta name="dc:identifier" content="{esc(identifier)}"/>',
        f'<meta name="dc:language" content="{lang}" scheme="ISO 639"/>',
        f'<meta name="dc:publisher" content="{esc(publisher)}"/>',
        '<meta name="ncc:charset" content="utf-8"/>',
        f'<meta name="ncc:generator" content="{GENERATOR}"/>',
        '<meta name="ncc:multimediaType" content="textNcc"/>',
        f'<meta name="ncc:depth" content="{max_depth}"/>',
        f'<meta name="ncc:files" content="{total_files}"/>',
        f'<meta name="ncc:tocItems" content="{ncc_n}"/>',
        '<meta name="ncc:totalTime" content="00:00:00"/>',
        '<meta name="ncc:pageFront" content="0"/>',
        '<meta name="ncc:pageNormal" content="0"/>',
        '<meta name="ncc:pageSpecial" content="0"/>',
        '<meta name="ncc:maxPageNormal" content="0"/>',
        '<meta name="ncc:footnotes" content="0"/>',
        '<meta name="ncc:sidebars" content="0"/>',
        '<meta name="ncc:prodNotes" content="0"/>',
        f'<meta name="ncc:producedDate" content="{today}"/>',
    ]
    ncc = (f'<?xml version="1.0" encoding="utf-8"?>\n{XHTML_DOCTYPE}\n'
           f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang}" lang="{lang}">\n<head>\n'
           f'<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>\n<title>{esc(book.title)}</title>\n'
           + "\n".join(meta) + "\n</head>\n<body>\n" + "\n".join(ncc_entries) + "\n</body>\n</html>\n")
    return {"ncc.html": ncc.encode("utf-8"), **files}


def write_zip(files: Dict[str, bytes], out: Path) -> None:
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)


# ── What FreeHand calls ────────────────────────────────────────────────

LABELS = {"daisy": "DAISY 2.02 text only, a .zip to unzip onto a DAISY player or open in a DAISY app",
          "epub": "EPUB 3 e-book, for e-book apps and stores",
          "html": "web page, opens in any browser"}


def make_book(name: str, formats=None, title: str = "", author: str = "") -> dict:
    """A DAISY 2.02 (text only), EPUB 3 and/or web page from a Word document."""
    path = documents.resolve(name)
    if path.suffix.lower() != ".docx":
        raise Refused("FreeHand makes DAISY books, EPUBs and web pages from Word documents (.docx). "
                      "Combine or save other files as a Word document first.")
    wanted = [f for f in (formats or FORMATS) if f in FORMATS] if not isinstance(formats, str) else \
        [f for f in re.split(r"[,\s]+", formats.lower()) if f in FORMATS]
    if not wanted:
        raise Refused("Say which: daisy, epub or html.")
    try:
        book = read(path, title.strip(), author.strip())
    except Refused:
        raise
    except Exception as e:  # a damaged or unusual Word file
        raise Refused(f"FreeHand couldn't read \"{path.name}\" as a Word document ({type(e).__name__}).")
    identifier = f"urn:uuid:{uuid.uuid4()}"
    saved = []
    for kind in wanted:
        if kind == "html":
            out = documents.output_for(path, "", ".html", name=path.stem)
            out.write_text(make_html(book), encoding="utf-8", newline="\n")
        elif kind == "epub":
            out = documents.output_for(path, "", ".epub", name=path.stem)
            write_epub(make_epub(book, identifier), out)
        else:
            out = documents.output_for(path, "DAISY", ".zip")
            write_zip(make_daisy(book, identifier), out)
        saved.append({"saved_as": documents._rel(out), "what": LABELS[kind]})
    headings = sum(1 for b in book.blocks if b.kind == "heading")
    return {"made": saved, "title": book.title, "language": book.language,
            "chapters": len(_chapters(book)), "headings": headings, "pictures": len(book.pictures),
            "footnotes": len(book.notes),
            "original": f"\"{documents._rel(path)}\" is unchanged.",
            **({"check": book.told} if book.told else {})}
