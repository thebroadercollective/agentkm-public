"""Deterministic attachment children (DESIGN Rev 6 3.6): byte-identical across runs for every type.

Zip containers (docx, xlsx, pptx) are re-zipped with fixed entry times (2026-01-01 00:00:00), [Content_Types].xml
first then sorted names, fixed permissions; openpyxl's save-time docProps/core.xml "modified" is overwritten with the
pinned value; PDFs are saved with no_new_id and fixed metadata; png and jpg are drawn from the seed with Pillow
(the logo's word mark is the group organisation's Latin alias, a world slot, 2.2). No embedded picture in any office,
PDF or HTML child (3.3), so parse hands them to normalize, never to the figure stage. Ported from probes/rev2/p3."""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import io
import random
import re
import zipfile
from pathlib import Path

import docx
import fitz
import openpyxl
import pptx
from PIL import Image, ImageDraw, ImageFont

PIN = dt.datetime(2026, 1, 1)
ZIPTIME = (2026, 1, 1, 0, 0, 0)


def rezip(b: bytes) -> bytes:
    zi = zipfile.ZipFile(io.BytesIO(b))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for name in sorted(zi.namelist(), key=lambda n: (n != "[Content_Types].xml", n)):
            data = zi.read(name)
            if name == "docProps/core.xml":
                data = re.sub(
                    rb"<dcterms:modified([^>]*)>[^<]*</dcterms:modified>",
                    rb"<dcterms:modified\1>2026-01-01T00:00:00Z</dcterms:modified>",
                    data,
                )
                data = re.sub(
                    rb"<dcterms:created([^>]*)>[^<]*</dcterms:created>",
                    rb"<dcterms:created\1>2026-01-01T00:00:00Z</dcterms:created>",
                    data,
                )
            info = zipfile.ZipInfo(name, date_time=ZIPTIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            info.create_system = 3
            zo.writestr(info, data)
    return out.getvalue()


def make_docx(paragraphs: list[str]) -> bytes:
    d = docx.Document()
    for p in paragraphs:
        d.add_paragraph(p)
    cp = d.core_properties
    cp.created = PIN
    cp.modified = PIN
    cp.last_printed = PIN
    cp.author = "eml-synth"
    cp.last_modified_by = "eml-synth"
    cp.revision = 1
    b = io.BytesIO()
    d.save(b)
    return rezip(b.getvalue())


def make_xlsx(title: str, rows: list[list[str]]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = title
    for r in rows:
        ws.append(r)
    wb.properties.created = PIN
    wb.properties.modified = PIN
    wb.properties.creator = "eml-synth"
    b = io.BytesIO()
    wb.save(b)
    return rezip(b.getvalue())


def make_pptx(slides: list[tuple[str, str]]) -> bytes:
    p = pptx.Presentation()
    for title, body in slides:
        s = p.slides.add_slide(p.slide_layouts[1])
        t = s.shapes.title
        assert t is not None
        t.text = title
        s.placeholders[1].text = body
    cp = p.core_properties
    cp.created = PIN
    cp.modified = PIN
    cp.last_modified_by = "eml-synth"
    cp.author = "eml-synth"
    b = io.BytesIO()
    p.save(b)
    return rezip(b.getvalue())


#: the PDF text writer per script (floor run): Latin keeps the base-14 Helvetica text box (B1's bytes); Han uses
#: MuPDF's built-in CJK font (Droid Sans Fallback); Arabic script is shaped right to left by the HTML box (a plain
#: text box neither joins nor orders it) in DejaVu Sans, whose joined forms and lam-alef ligatures all have a code
#: point, so the text reads back (MuPDF's built-in Noto Naskh Arabic writes lam-alef and lam-meem ligature glyphs
#: that read back as U+01C1/U+01C2, probed). The font is a HOST file: its sha256 goes into the gold header.
PDF_SCRIPT = {"zh": "han", "fa": "arabic", "ar": "arabic"}
ARABIC_PDF_FONT = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
#: D-112 B-2: the font file the Arabic-script PDFs were written with; another file (or version) refuses
ARABIC_PDF_FONT_SHA256 = "ae7b7855e115a5966d8b1b3f80f254ccc117ec86f9965e202ee2940453837280"


class FontRefused(ValueError):
    """The host font file is absent or is not the pinned one (D-112 B-2)."""


def check_arabic_font() -> None:
    try:
        got = hashlib.sha256(ARABIC_PDF_FONT.read_bytes()).hexdigest()
    except OSError as exc:
        raise FontRefused(f"{ARABIC_PDF_FONT}: {type(exc).__name__}") from exc
    if got != ARABIC_PDF_FONT_SHA256:
        raise FontRefused(
            f"{ARABIC_PDF_FONT}: sha256 {got} is not the pinned {ARABIC_PDF_FONT_SHA256}"
        )


def make_pdf(pages: list[str], script: str = "latin") -> bytes:
    d = fitz.open()
    for text in pages:
        pg = d.new_page()
        rect = fitz.Rect(72, 72, 540, 760)
        if script == "arabic":
            check_arabic_font()
            body = html.escape(text, quote=False)
            css = f"@font-face {{font-family: ar; src: url({ARABIC_PDF_FONT.name});}} p {{font-family: ar;}}"
            _spare, scale = pg.insert_htmlbox(
                rect,
                f'<p dir="rtl" style="font-size:10pt">{body}</p>',
                css=css,
                archive=fitz.Archive(str(ARABIC_PDF_FONT.parent)),
                scale_low=1,
            )
            rc = 0 if scale == 1 else -1
        elif script == "han":
            rc = pg.insert_textbox(rect, text, fontsize=10, fontname="china-s")
        else:
            rc = pg.insert_textbox(rect, text, fontsize=10)
        if rc < 0:
            raise ValueError("PDF page text does not fit")
    d.set_metadata(
        {
            "creationDate": "D:20260101000000Z",
            "modDate": "D:20260101000000Z",
            "producer": "eml-synth",
            "creator": "eml-synth",
        }
    )
    return d.tobytes(deflate=True, garbage=3, no_new_id=True)


def make_png_logo(word_mark: str, seed: str) -> bytes:
    """A logo: a seeded colour field and the organisation's Latin word mark drawn with Pillow's default font."""
    rnd = random.Random(seed)
    img = Image.new(
        "RGB", (240, 72), (rnd.randrange(30, 200), rnd.randrange(30, 200), rnd.randrange(30, 200))
    )
    ImageDraw.Draw(img).text(
        (12, 26), word_mark, fill=(255, 255, 255), font=ImageFont.load_default()
    )
    b = io.BytesIO()
    img.save(b, format="PNG", optimize=False)
    return b.getvalue()


def make_jpg_photo(seed: str) -> bytes:
    """A 'photo' with no text: seeded colour bands (a real photo carries no text, 2.2)."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (320, 240))
    dr = ImageDraw.Draw(img)
    for y in range(0, 240, 16):
        dr.rectangle(
            (0, y, 320, y + 16), fill=(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
        )
    b = io.BytesIO()
    img.save(b, format="JPEG", quality=85)
    return b.getvalue()
