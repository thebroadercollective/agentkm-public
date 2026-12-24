"""The file's OWN title field, read by the parse stage's prepare (DESIGN-TITLES r3.1 section 5, PARSE).

One reader per title format, each BOUNDED (a capped read of the head, the info group or the zip member) and run
OUTSIDE any transaction (the parse stage's prepare). :func:`read_file_title` NEVER raises: a raising reader (a
malformed XMP, RTF or OOXML core, a truncated zip) yields an error reading carrying the exception TYPE name only (the
exception's text can carry the title), and the commit writes the per-document marker and the ``ingest.title_degraded``
row (km.titles.pick.write_file_title). The value passes the value order (km.titles.text.sanitize) here, before it
rides the prep, so nothing that reaches SQL or json.dumps can carry a NUL or a lone surrogate.

Fields (``documents.meta.file_title.field``): ``pdf_info`` (else ``pdf_xmp``), ``html_title`` (else ``og_title``),
``ooxml_core`` (docx / pptx / xlsx, and doc / xls / ppt through their converted OOXML, as the W11-5 count read them),
``odf_meta`` (the raw OpenDocument file), ``rtf_info`` (the raw RTF file), ``yaml_title`` (an md / txt file's opening
front-matter block, read from the parsed text). E-mail has no file title (its subject is stored at identify).

LINEAR TIME (REVIEW-TITLES-code M1): a stall is not an exception, so fail-open cannot cover it. No reader runs a lazy
or backtracking scan over input it does not bound: the opener and closer of the RTF title group, of ``dc:title`` and of
``rdf:li`` are found with ``find``; the inside of an RTF group is one possessive pattern; tags are stripped by a pattern
that cannot cross a ``<``; the YAML title is read line by line from a capped head; every scanned region has a byte cap
(the pdf XMP string and the md / txt head included).

The RTF reader FIXES the reference port's crash (filemeta_count.py: ``chr(N % 65536).encode('utf-8')`` raised on a
surrogate): ``\\uN`` with N < 0 reads N + 65536, a high UTF-16 unit followed by a low one reads one astral codepoint, and
a lone unit stays a surrogate that pg_safe_text turns into U+FFFD.
"""

from __future__ import annotations

import codecs
import email
import html as html_lib
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.titles.text import sanitize

__all__ = ["FileTitleReading", "read_file_title", "rtf_title_group", "rtf_title_text"]

#: Read caps (bytes; characters for the two text heads). The W11-5 count read the html head and the RTF info group
#: within the first 2 MB. An XML metadata string (OOXML core, ODF meta, flat ODF, the pdf XMP packet) is scanned within
#: its first XML_CAP; the md / txt front matter within its first FRONT_MATTER_CAP characters and 50 lines.
HEAD_CAP = 2_000_000
ZIP_MEMBER_CAP = 1_048_576
XML_CAP = 2_000_000
MHTML_CAP = 16_000_000
FRONT_MATTER_LINES = 50
FRONT_MATTER_CAP = 65_536

#: Tags are removed by a pattern that cannot cross a "<" (a run of unclosed "<" is linear, never quadratic).
R_TAG = re.compile(r"<[^<>]*>")
#: The inside of an RTF title group up to (not including) its first unescaped "{" or "}": possessive, so a long group
#: is one linear pass with no backtracking.
R_RTF_GROUP_BODY = re.compile(rb"(?:[^{}\\]|\\.)*+", re.S)
R_RTF_CP = re.compile(rb"\\ansicpg(\d+)")
#: One RTF token of a title group: \uN, \'hh, a control word (with its argument), an escaped character, or a run of
#: plain bytes. The fallback characters after \uN (\ucN of them, default 1) are skipped by the reader, not here.
R_RTF_TOKEN = re.compile(
    rb"\\u(-?\d+) ?|\\'([0-9a-fA-F]{2})|\\([a-zA-Z]+)(-?\d+)? ?|\\(.)|([^\\]+)", re.S
)
R_FRONT_MATTER = re.compile(r"\A\s*---[ \t]*\r?\n(.*?)\r?\n---", re.S)
#: A TOP-LEVEL YAML title key: column 0 (an indented key is nested under another key and is not the document's title).
R_YAML_TITLE_KEY = re.compile(r"title[ \t]*:", re.I)


@dataclass(frozen=True)
class FileTitleReading:
    """What the parse prepare read. ``meta_value`` is the ``documents.meta.file_title`` object to write
    (``{field, value, truncated}``), ``None`` with ``error`` None = nothing found (the key is RETRACTED), and
    ``error`` = the exception type name of a raising reader (the commit writes the marker)."""

    meta_value: dict[str, Any] | None
    error: str | None = None
    field: str | None = None


def _unescape_xml(t: str) -> str:
    return html_lib.unescape(R_TAG.sub("", t))


def _zip_member(path: Path, name: str) -> bytes | None:
    with zipfile.ZipFile(path) as z:
        try:
            info = z.getinfo(name)
        except KeyError:
            return None
        with z.open(info) as fh:
            return fh.read(ZIP_MEMBER_CAP)


def _between(text: str, opener: str, closer: str) -> str | None:
    """The text inside the FIRST ``<opener ...>`` up to the first ``closer`` after it, found with ``find`` (linear; the
    lazy regex it replaces re-scanned to the end from every unclosed opener, M1)."""
    i = text.find(opener)
    if i < 0:
        return None
    j = text.find(">", i + len(opener))
    if j < 0:
        return None
    k = text.find(closer, j + 1)
    if k < 0:
        return None
    return text[j + 1 : k]


def _dc_title(xml: str) -> str | None:
    inner = _between(xml[:XML_CAP], "<dc:title", "</dc:title>")
    if inner is None:
        return None
    li = _between(inner, "<rdf:li", "</rdf:li>")
    return _unescape_xml(li if li is not None else inner)


def _pdf(path: Path) -> tuple[str, str | None]:
    import fitz

    with fitz.open(path) as doc:
        meta: Any = doc.metadata or {}
        t = meta.get("title") if isinstance(meta, dict) else None
        if isinstance(t, str) and t.strip():
            return "pdf_info", t
        try:
            xmp = str(doc.get_xml_metadata() or "")[:XML_CAP]
        except Exception:  # noqa: BLE001 — an unreadable XMP block is "no XMP title", as in the count
            xmp = ""
        t = _dc_title(xmp)
        if t and t.strip():
            return "pdf_xmp", t
    return "pdf_info", None


def _ooxml(path: Path) -> tuple[str, str | None]:
    data = _zip_member(path, "docProps/core.xml")
    if data is None:
        return "ooxml_core", None
    return "ooxml_core", _dc_title(data.decode("utf-8", "replace"))


def _odf(path: Path) -> tuple[str, str | None]:
    if zipfile.is_zipfile(path):
        data = _zip_member(path, "meta.xml")
    else:  # flat OpenDocument (fodt / fods / fodp): one XML file
        with path.open("rb") as fh:
            data = fh.read(HEAD_CAP)
    if data is None:
        return "odf_meta", None
    return "odf_meta", _dc_title(data.decode("utf-8", "replace"))


def rtf_title_text(group: bytes, codepage: str) -> str:
    """The text of an RTF ``\\title`` group (the bytes between ``{\\title`` and its ``}``).

    ``\\uN`` is a UTF-16 code unit (N < 0 reads N + 65536); a high unit followed by a low unit is ONE astral codepoint
    (the fix of the reference port's crash); a lone unit stays a surrogate, which pg_safe_text turns into U+FFFD. The
    ``\\ucN`` fallback characters after each ``\\uN`` (default 1: a ``?``, a byte or an ``\\'hh``) are skipped."""
    out: list[str] = []
    pending_high: int | None = None
    uc = 1
    skip = 0

    def flush_high() -> None:
        nonlocal pending_high
        if pending_high is not None:
            out.append(chr(pending_high))  # a lone high unit: pg_safe_text makes it U+FFFD
            pending_high = None

    for m in R_RTF_TOKEN.finditer(group):
        u, hexb, word, arg, escaped, plain = m.groups()
        if u is not None:
            n = int(u)
            if n < 0:
                n += 65536
            if 0xDC00 <= n <= 0xDFFF and pending_high is not None:
                out.append(chr(0x10000 + ((pending_high - 0xD800) << 10) + (n - 0xDC00)))
                pending_high = None
            else:
                flush_high()
                if 0xD800 <= n <= 0xDBFF:
                    pending_high = n
                else:
                    out.append(chr(n))
            skip = uc
            continue
        if word is not None:
            if word == b"uc" and arg is not None:
                uc = max(0, int(arg))
            continue  # any other control word contributes nothing
        if hexb is not None or escaped is not None:
            if skip > 0:
                skip -= 1
                continue
            flush_high()
            out.append(
                bytes([int(hexb, 16)]).decode(codepage, "replace")
                if hexb is not None
                else (escaped or b"").decode("latin-1")
            )
            continue
        if plain is not None:
            if skip > 0:
                dropped = plain[:skip]
                plain = plain[skip:]
                skip -= len(dropped)
            if not plain:
                continue
            flush_high()
            out.append(plain.decode(codepage, "replace").replace("\r", "").replace("\n", ""))
    flush_high()
    return "".join(out)


def rtf_title_group(data: bytes) -> bytes | None:
    """The bytes of the first ``{\\title`` group after the first ``{\\info`` (the count's rule), or None.

    Linear (M1): ``find`` locates each opener; the group's inside is one possessive pass up to its first unescaped
    brace. A group holding a nested group (a ``{`` before its ``}``) is skipped and the next ``{\\title`` is tried, as
    the count's pattern did; each try starts where the last one stopped, so no byte is scanned twice. A longer control
    word that merely starts with ``title`` (``{\\titlepg``) is not a title group."""
    info = data.find(b"{\\info")
    if info < 0:
        return None
    pos = info
    while True:
        t = data.find(b"{\\title", pos)
        if t < 0:
            return None
        s = t + len(b"{\\title")
        if data[s : s + 1].isalpha():
            pos = s
            continue
        if data[s : s + 1] in (b" ", b"\t", b"\r", b"\n", b"\f", b"\v"):
            s += 1
        m = R_RTF_GROUP_BODY.match(data, s)
        end = m.end() if m else s
        if data[end : end + 1] == b"}":
            return data[s:end]
        if end >= len(data):
            return None
        pos = max(end, s)


def _rtf(path: Path) -> tuple[str, str | None]:
    with path.open("rb") as fh:
        data = fh.read(HEAD_CAP)
    group = rtf_title_group(data)
    if group is None:
        return "rtf_info", None
    cp = R_RTF_CP.search(data[:4096])
    codepage = f"cp{int(cp.group(1))}" if cp else "cp1252"
    try:
        "".encode(codepage)
    except LookupError:
        codepage = "cp1252"
    return "rtf_info", rtf_title_text(group, codepage)


def _html_bytes(path: Path) -> tuple[bytes, str | None]:
    """The html bytes (an mhtml archive's text/html part) and, for a MIME part, its header charset."""
    with path.open("rb") as fh:
        data = fh.read(MHTML_CAP)
    head = data[:2048].lstrip().lower()
    if head.startswith((b"mime-version", b"from:", b"content-type", b"x-", b"subject:", b"date:")):
        msg = email.message_from_bytes(data)
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes) and payload:
                    return payload, part.get_content_charset()
    return data, None


def _codec(name: str | None) -> str | None:
    if not name:
        return None
    try:
        return codecs.lookup(name).name
    except LookupError:
        return None


def _html_doc(path: Path, encoding: str | None = None) -> tuple[str, str | None]:
    """The page's <title>, else og:title, from its head (up to ``</head>`` within HEAD_CAP, else HEAD_CAP; M3).

    Decoded with the BODY parser's charset decision when the parse stage passes it (``encoding``: the charset
    km.ingest.parse decoded the page with, including its OI-281 legacy recovery of an undeclared cp1251 / koi8-r page
    and, for mhtml, its fallback to the MIME part's header charset), else the MIME part's header charset, else
    BeautifulSoup's own sniff (REVIEW-TITLES-code M2): the title is never decoded differently from the body."""
    from bs4 import BeautifulSoup

    data, part_charset = _html_bytes(path)
    window = data[:HEAD_CAP]
    idx = window.lower().find(b"</head>")
    chunk = window[: idx + 7] if idx >= 0 else window
    enc = _codec(encoding) or _codec(part_charset)
    soup = (
        BeautifulSoup(chunk, "html.parser", from_encoding=enc)
        if enc
        else BeautifulSoup(chunk, "html.parser")
    )
    t = soup.title.get_text() if soup.title else None
    if t and t.strip():
        return "html_title", t
    og = soup.find("meta", attrs={"property": "og:title"})
    content = og.get("content") if og is not None and hasattr(og, "get") else None
    if isinstance(content, str) and content.strip():
        return "og_title", content
    return "html_title", None


def _yaml(markdown: str) -> tuple[str, str | None]:
    """The opening front-matter block's TOP-LEVEL ``title:`` value (M8): read line by line, never across a newline (an
    EMPTY ``title:`` reads nothing, never the next line) and only at column 0 (an indented key is nested under another
    key). The head is capped in characters and lines (M1)."""
    capped = markdown[:FRONT_MATTER_CAP]
    head = "\n".join(capped.split("\n", FRONT_MATTER_LINES + 1)[: FRONT_MATTER_LINES + 1])
    m = R_FRONT_MATTER.match(head)
    if not m:
        return "yaml_title", None
    value: str | None = None
    for line in m.group(1).split("\n"):
        key = R_YAML_TITLE_KEY.match(line)
        if key is not None:
            value = line[key.end() :].strip()
            break
    if not value:
        return "yaml_title", None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return "yaml_title", value


def read_file_title(
    title_format: str,
    *,
    source_path: Path | None,
    raw_path: Path | None,
    markdown: Sequence[str] = (),
    html_encoding: str | None = None,
) -> FileTitleReading:
    """Read the file's own title for ``title_format`` (km.titles.levers.FORMATS). NEVER raises.

    ``source_path`` is the file the parse stage parses (the converted OOXML for legacy Office), ``raw_path`` the raw
    original (OpenDocument and RTF read their own metadata), ``markdown`` the parsed page texts (md / txt),
    ``html_encoding`` the charset the parse stage decoded an html / mhtml body with (M2)."""
    field: str | None = None
    try:
        raw: str | None = None
        if title_format == "pdf" and source_path is not None:
            field, raw = _pdf(source_path)
        elif title_format == "html" and source_path is not None:
            field, raw = _html_doc(source_path, html_encoding)
        elif title_format == "office" and source_path is not None:
            field, raw = _ooxml(source_path)
        elif title_format == "odf" and raw_path is not None:
            field, raw = _odf(raw_path)
        elif title_format == "rtf" and raw_path is not None:
            field, raw = _rtf(raw_path)
        elif title_format == "md_txt" and markdown:
            field, raw = _yaml(markdown[0])
        if raw is None or not raw.strip():
            return FileTitleReading(meta_value=None, field=field)
        value, truncated = sanitize(raw)
        if not value.strip():
            return FileTitleReading(meta_value=None, field=field)
        return FileTitleReading(
            meta_value={"field": field, "value": value, "truncated": truncated}, field=field
        )
    except Exception as exc:  # noqa: BLE001 — a title reader must never fail a parse (DESIGN s5, R2)
        return FileTitleReading(meta_value=None, error=type(exc).__name__, field=field)
