"""PDF excerpts: a page range written as a new PDF, text layer and page geometry preserved.

METHOD. `Document.select` on a copy of the parent keeps the parent's own page objects AND its
structure tree. Both matter: MuPDF's text extraction reads a tagged PDF's structure tree, so a cut
that loses it (`Document.insert_pdf` into a new document, or `select` with the tree removed)
extracts different text. Measured on the real over-cap parents (probe p01, 251 PDFs; the summary
is eval/reports/session-142/lanes/rb-excerpt/probes/p01_summary.txt): with the tree dropped,
`select` failed the page check on 70 parents (white space on most pages that differed, characters
on some) and 46 of them could not be cut by either method; with the tree kept, all 251 reproduce
their text layer. The session-128 cut script met the same thing on one page
(eval/reports/session-128/figpilot/stage/cut_pages.py and its probe p01).

THE OTHER PAGES. The structure tree references EVERY page of the parent, so after `select` alone
the unselected pages stay reachable and are written into the cut file (measured: 37 of 102 cuts
LARGER than their parent). So every unselected page OBJECT is replaced by a PDF null before
saving: the tree keeps its shape, its entries for other pages point at nothing, and those pages'
content, fonts and images are collected (garbage=3). The build check counts the page objects in
the saved file: more than the excerpt's own pages is a refusal.

THE OTHER PAGES' STRUCTURE TEXT. A structure element can carry text of its own under four keys:
/ActualText, /Alt, /E and its title /T (`_STRUCT_TEXT_KEYS`). The elements of the removed pages
stay in the kept tree, so their text would stay in the cut file: text from OUTSIDE the range
(review round 1, finding 5; page text extraction does not read it). So `select` also removes
those four keys from every structure element whose page references ALL name removed pages.
(/T since tool 1.3.0, second verification, finding S3: with three keys, 15 titles of removed
pages stayed in 4 of the 251 real seed-0 excerpts.) WHAT COUNTS AS TEXT (`_holds_text`): for
/ActualText, /Alt and /E, the key being there with a value that is not null, as tool 1.2.0
counted them (so an element whose only such key holds an empty string is still counted with the
text-carrying ones). For /T, a value that is not null AND not an empty string: producers write
an empty title on many elements (on the real tagged parents 462 of the 532 /T entries are empty
strings), and an empty title is no text: it is neither removed nor counted, and it does not
make an element text-carrying.
NOT REMOVED, NOT COUNTED: a table's /Summary. It is no key of the element: it sits in an
attribute object (the element's /A entry, written inline or as an object of its own that several
elements may share), so the /Summary of a removed page's table stays in the cut file and no
count sees it. On the real parents the second verifier's census found none on an element of a
removed page (eval/reports/session-142/lanes/rb-excerpt/VERIFY-r2.txt, finding S3).
WHERE AN ELEMENT'S PAGE IS READ: in its own source (/Pg, its own or in a marked-content kid
written inline); and, for a text-carrying element with no /Pg of its own (a figure or a group
whose page is named only by its child elements, or by a marked-content reference stored as a
separate object), in the objects BELOW it, followed through /K for at most `_WALK_DEPTH` levels
and `_WALK_OBJECTS` objects (fold verification, finding N1: tool 1.1.0 read the element's own
source only, and on the real parents 39 text-carrying elements in 7 of the 251 PDFs have no /Pg
of their own). The build check counts, in the PARENT, the structure elements that belong to the
removed pages (`structure_elements_on_removed_pages`: the elements that name a page themselves,
plus the text-carrying ones placed from below) and how many of them carry text
(`structure_text_on_removed_pages`); in the saved CUT file, the structure-element objects that
point at no page and still carry text (`structure_text_off_page`: 0 = none is left; the saver
merges identical objects, so this is a count of objects, not of elements); and, in the PARENT
again, `structure_text_unplaced`. All of these counts are of the four keys above and of nothing
else. Were the removal ever to disturb a kept page, the page check fails and the cut is written
again by `select-unstripped` (the record then names that writer and the count says what was
left).
THE LIMIT, counted: a text-carrying element with no /Pg of its own for which no page is found
below it (nothing below it names one, or the search met its depth or object bound before it
could say that every page is a removed one) is left as it is, text included, and counted in
`structure_text_unplaced`. Its text may belong to a removed page: the tool cannot tell. An
element that names a KEPT page anywhere below it keeps its text.
A SECOND LIMIT, not counted (second verification, finding S10): the search below an element
reads page references only (/Pg). An element with no /Pg of its own that holds marked content
DIRECTLY (an integer id among its kids, whose page would be an ancestor's /Pg) and has a child
element on a removed page is read as "removed" and loses its text, even when that ancestor's
page is kept. The format gives such content no page (an integer id needs the element's own
/Pg), so the shape is not valid PDF; none of the 7 real elements placed from below holds an
integer id (the same file, finding S10).

AN ENCRYPTED PARENT (one that opens without a password: a PDF with usage restrictions) is cut
like any other and is never refused: ruling R-142-46 item 3, "terms are recorded, never judged".
The excerpt is written as a plain PDF, without the parent's encryption, so its bytes reproduce
(with the encryption kept, the bytes of an AES-encrypted excerpt differ from cut to cut:
measured by the second verification, finding S1). What the parent says is RECORDED as fact in
the checks: `parent_encryption` (its scheme) and `parent_permissions` (its permission flags,
the integer of the PDF /P entry as MuPDF reports it); both None for a parent with no encryption.

`auto` tries `select`, then `select-unstripped`, then `insert_pdf`, moving on when a save raises
(`select` cannot save a file with a dangling xref object) or when the check fails. None is
trusted: the BUILD CHECK
re-opens the parent and the cut file and compares, page by page, the extracted text
(`km.common.mupdf.page_text`, the typed façade: the plain text and the text blocks with their
rectangles), the geometry (page rectangle, rotation, media box, crop box) and the placed images
(`km.common.mupdf.page_image_info`). A cut that fails the check is refused and no bytes are
returned.

A page is one page-equivalent (R-142-25 D1), so the seeded run is `cap` consecutive pages; the
start page is 1 + (H mod (pages - cap + 1)) (`sizing.seeded_index`). Saved with garbage=3, deflate,
object streams and no new file id: the bytes are reproducible (tested by hash)."""

from __future__ import annotations

import hashlib
import re
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import fitz

from km.common import mupdf

from . import sizing
from .model import CAP_PE, RANGE_RULE, Excerpt, ExcerptRecord, ExcerptRefused

#: what an operator may ask for
METHODS = ("auto", "select", "insert_pdf")
#: what a record may name as the writer of the bytes
WRITERS = ("select", "select-unstripped", "insert_pdf")
_ORDER = {
    "auto": WRITERS,
    "select": ("select", "select-unstripped"),
    "select-unstripped": ("select-unstripped",),
    "insert_pdf": ("insert_pdf",),
}
#: structure-element keys that hold text of the element's own (/T, the title, since tool 1.3.0)
_STRUCT_TEXT_KEYS = ("ActualText", "Alt", "E", "T")
#: one of those keys in an object's source: the NAME, ended by white space or a delimiter (so
#: /Type and /TH are not read as /T). A first look only: `_has_text` asks the object itself.
_TEXT_KEY = re.compile(rf"/(?:{'|'.join(_STRUCT_TEXT_KEYS)})(?![^\s()<>\[\]{{}}/%])")
_PG_REF = re.compile(r"/Pg\s+(\d+)\s+0\s+R")
_PG_NULL = re.compile(r"/Pg\s+null")
_REF = re.compile(r"(\d+)\s+0\s+R")
#: How far below a text-carrying element with no /Pg of its own its page is looked for: levels
#: through /K, and objects read for ONE element. Past either, the element is counted as unplaced.
_WALK_DEPTH = 32
_WALK_OBJECTS = 5000
#: what one object says about pages: (the pages its /Pg entries name, a /Pg entry is null, the
#: objects its /K refers to). Read once per open document.
_Node = tuple[frozenset[int], bool, tuple[int, ...]]


@contextmanager
def quiet_mupdf() -> Iterator[None]:
    """MuPDF's messages are collected (`fitz.TOOLS.mupdf_warnings`), not printed, inside."""
    shown = bool(fitz.TOOLS.mupdf_display_errors())
    fitz.TOOLS.mupdf_display_errors(False)
    try:
        yield
    finally:
        fitz.TOOLS.mupdf_display_errors(shown)


def _message_count() -> int:
    """How many MuPDF messages are stored since the last reset (reading them resets the store)."""
    return len([ln for ln in (fitz.TOOLS.mupdf_warnings() or "").splitlines() if ln.strip()])


def engine() -> str:
    """The library versions that write the bytes (recorded; `verify` re-cuts only under the same)."""
    return f"PyMuPDF {fitz.VersionBind} / MuPDF {fitz.VersionFitz}"


def _save(doc: fitz.Document, out: Path) -> None:
    doc.save(out, garbage=3, deflate=True, no_new_id=True, use_objstms=1)


def _stub_unselected(doc: fitz.Document, unselected: list[int]) -> None:
    """Replace each unselected page OBJECT (by xref) with a PDF null (see the module docstring)."""
    for xref in unselected:
        doc.update_object(xref, "null")


def _named(doc: fitz.Document, xref: int) -> str | None:
    """The source of a dictionary with an /S entry that is a name (every structure element has
    one: its structure type); None for anything else."""
    try:
        if doc.xref_get_key(xref, "S")[0] != "name":
            return None
        return doc.xref_object(xref, compressed=True)
    except Exception:  # a free or damaged entry is not an element
        return None


def _struct_elem(doc: fitz.Document, xref: int) -> str | None:
    """The source of a structure element that names a page ITSELF: a dictionary with a structure
    type /S (a name) and a /Pg entry, its own or inside a marked-content kid written inline; None
    for anything else. (/Type /StructElem is optional in the format, so it is not asked for.)"""
    src = _named(doc, xref)
    return src if src is not None and "/Pg" in src else None


def _text_elem_without_page(doc: fitz.Document, xref: int, src: str) -> bool:
    """`src` (of `_named`) holds no /Pg. Is it a structure element that carries text? Other
    dictionaries have a name under /S too (an action, a transparency group), so here the element
    is asked for what the format requires of it: /Type absent or /StructElem, and /P (its parent)
    a reference."""
    if not _TEXT_KEY.search(src):
        return False
    try:
        kind, value = doc.xref_get_key(xref, "Type")
        if kind != "null" and value != "/StructElem":
            return False
        if doc.xref_get_key(xref, "P")[0] != "xref":
            return False
        return _has_text(doc, xref)
    except Exception:
        return False


def _node(doc: fitz.Document, xref: int, cache: dict[int, _Node]) -> _Node:
    got = cache.get(xref)
    if got is not None:
        return got
    try:
        src = doc.xref_object(xref, compressed=True) or ""
        if src.lstrip().startswith("["):  # /K given as a reference to an array object
            below = src
        else:
            kind, below = doc.xref_get_key(xref, "K")
            if kind == "null":
                below = ""
    except Exception:  # a free or damaged entry names nothing
        src = below = ""
    # a /Pg inside an inline kid is a page, not an object to descend into
    kids = tuple(dict.fromkeys(int(m) for m in _REF.findall(_PG_REF.sub(" ", below))))
    got = (frozenset(int(m) for m in _PG_REF.findall(src)), bool(_PG_NULL.search(src)), kids)
    cache[xref] = got
    return got


def _below(
    doc: fitz.Document, xref: int, cache: dict[int, _Node], removed: set[int]
) -> tuple[set[int], bool, bool]:
    """The page references in the objects below `xref`, followed through /K: (the pages named, a
    null /Pg was seen, the search is DECIDED). It is decided when every object below was read
    within the two bounds, or as soon as a page outside `removed` is named (the element then has
    content on a page that stays, whatever else is below it)."""
    pages: set[int] = set()
    null = False
    seen, frontier = {xref}, [xref]
    for _level in range(_WALK_DEPTH):
        deeper: list[int] = []
        for obj in frontier:
            for kid in _node(doc, obj, cache)[2]:
                if kid in seen:
                    continue
                if len(seen) >= _WALK_OBJECTS:
                    return pages, null, False
                seen.add(kid)
                found, dead, _kids = _node(doc, kid, cache)
                pages |= found
                null = null or dead
                if not found <= removed:
                    return pages, null, True
                deeper.append(kid)
        if not deeper:
            return pages, null, True
        frontier = deeper
    return pages, null, False


def _in_parent(
    doc: fitz.Document, xref: int, removed: set[int], cache: dict[int, _Node]
) -> str | None:
    """Where a structure element of the PARENT has its content: "removed" (every page reference
    names a page in `removed`), "kept" (some reference does not), "unplaced" (a text-carrying
    element with no /Pg of its own, and no page found below it within the bounds); None for an
    object this module does not read as a structure element."""
    src = _named(doc, xref)
    if src is None:
        return None
    if "/Pg" in src:
        pages = {int(m) for m in _PG_REF.findall(src)}
        return "removed" if pages and pages <= removed else "kept"
    if not _text_elem_without_page(doc, xref, src):
        return None
    pages, _null, decided = _below(doc, xref, cache, removed)
    if not pages <= removed:
        return "kept"
    return "removed" if pages and decided else "unplaced"


def _strip_structure_text(doc: fitz.Document, removed: set[int]) -> int:
    """Remove the text keys (`_STRUCT_TEXT_KEYS`: /ActualText, /Alt, /E, /T) from every structure
    element whose page references all name a page in `removed` (page xrefs; `_in_parent` says
    where they are read; `_holds_text` says which values count). Returns how many elements were
    changed. Called BEFORE the removed pages are nulled, while their references still read as
    references."""
    changed = 0
    cache: dict[int, _Node] = {}
    for xref in range(1, doc.xref_length()):
        if _in_parent(doc, xref, removed, cache) != "removed":
            continue
        present = doc.xref_get_keys(xref)
        keys = [k for k in _STRUCT_TEXT_KEYS if k in present and _holds_text(doc, xref, k)]
        for k in keys:
            doc.xref_set_key(xref, k, "null")
        changed += bool(keys)
    return changed


def _cut_select(src: Path, first: int, last: int, out: Path, *, strip: bool = True) -> None:
    with fitz.open(src) as d:
        xrefs = [d.page_xref(i) for i in range(d.page_count)]
        kept = set(xrefs[first - 1 : last])
        removed = [x for x in xrefs if x not in kept]
        d.select(list(range(first - 1, last)))
        if strip:
            _strip_structure_text(d, set(removed))
        _stub_unselected(d, removed)
        _save(d, out)


def _cut_insert(src: Path, first: int, last: int, out: Path) -> None:
    with fitz.open(src) as s, fitz.open() as d:
        d.insert_pdf(s, from_page=first - 1, to_page=last - 1)
        _save(d, out)


def _box(rect: fitz.Rect) -> tuple[float, float, float, float]:
    return (rect.x0, rect.y0, rect.x1, rect.y1)


def _geometry(page: fitz.Page) -> tuple[object, ...]:
    return (_box(page.rect), page.rotation, _box(page.mediabox), _box(page.cropbox))


def _holds_text(doc: fitz.Document, xref: int, key: str) -> bool:
    """Does `key` (one of `_STRUCT_TEXT_KEYS`, present on the object) hold text? Not when its
    value is null; and a TITLE that is an empty string is no text either (the module docstring
    says why the other three keys are not asked the same)."""
    kind, value = doc.xref_get_key(xref, key)
    if kind == "null":
        return False
    return not (key == "T" and kind == "string" and not value)


def _has_text(doc: fitz.Document, xref: int) -> bool:
    keys = doc.xref_get_keys(xref)
    return any(k in keys and _holds_text(doc, xref, k) for k in _STRUCT_TEXT_KEYS)


def removed_structure(doc: fitz.Document, removed: set[int]) -> tuple[int, int, int]:
    """In the PARENT: (structure elements whose page references all name a page in `removed`,
    how many of those carry a text key (`_STRUCT_TEXT_KEYS`), the text-carrying elements with no
    /Pg of their own for which no page was found below them: the UNPLACED ones, which `select`
    leaves as they are)."""
    elems = with_text = unplaced = 0
    cache: dict[int, _Node] = {}
    for xref in range(1, doc.xref_length()):
        where = _in_parent(doc, xref, removed, cache)
        if where == "removed":
            elems += 1
            with_text += _has_text(doc, xref)
        elif where == "unplaced":
            unplaced += 1
    return elems, with_text, unplaced


def off_page_structure_text(doc: fitz.Document) -> int:
    """In a CUT file: the structure-element objects that point at no page (the removed pages'
    elements: every /Pg entry, their own or, where they have none, in the objects below them, is
    null) and that still carry a text key (`_STRUCT_TEXT_KEYS`)."""
    left = 0
    cache: dict[int, _Node] = {}
    for xref in range(1, doc.xref_length()):
        src = _named(doc, xref)
        if src is None:
            continue
        if "/Pg" in src:
            off = not _PG_REF.search(src) and bool(_PG_NULL.search(src))
        elif _text_elem_without_page(doc, xref, src):
            # decided at once when a live page is named below it (nothing is "removed" here)
            pages, null, decided = _below(doc, xref, cache, set())
            off = not pages and null and decided
        else:
            continue
        left += off and _has_text(doc, xref)
    return left


def page_objects(doc: fitz.Document) -> int:
    """How many /Type /Page objects the FILE holds (its page tree's pages, plus any page kept
    alive by something else in the file)."""
    n = 0
    for xref in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(xref, "Type") == ("name", "/Page"):
                n += 1
        except Exception:  # a free or damaged entry is not a page
            continue
    return n


_IMAGE_KEYS = ("width", "height", "bpc", "colorspace", "cs-name", "xres", "yres", "has-mask")


def _images(page: fitz.Page) -> list[tuple[object, ...]]:
    """Where each image sits on the page and what it is (the figure stage reads the same list).
    The stored stream size is NOT compared: saving with deflate re-compresses an image stream the
    parent stored uncompressed (measured on three real parents: `size` was the only key to move)."""
    return [
        (tuple(i.get("bbox", ())), *(i.get(k) for k in _IMAGE_KEYS))
        for i in mupdf.page_image_info(page)
    ]


def build_check(parent: Path, cut: Path, first: int, last: int) -> dict[str, object]:
    """Compare the cut file with the parent's pages `first..last`, and count the page objects it
    carries beyond its own pages. Never raises on a difference: the caller decides.

    `text_layer_equal`: the extracted text AND the text blocks with their rectangles are equal on
    every page. `geometry_equal`: page rectangle, rotation, media box and crop box. `images_equal`:
    the placed images (rectangle, pixel size, bit depth, colour space, resolution).

    Beside the comparison it REPORTS (none of these decides `passed`): `pages_with_text` and
    `text_chars` (an excerpt of a parent with no text layer compares equal on nothing: the count
    says so); `structure_elements_on_removed_pages` / `structure_text_on_removed_pages` (the
    parent's structure elements that belong to the pages cut away, and how many carry text),
    `structure_text_off_page` (how many such objects still carry text in the cut file) and
    `structure_text_unplaced` (the parent's text-carrying elements no page could be found for:
    they stay as they are; see the module docstring for all four); `parent_repaired` (MuPDF could open the parent only by repairing it: the pages are
    what the repair recovered); `parent_encryption` and `parent_permissions` (the parent's encryption
    scheme and its permission flags, the integer of the PDF /P entry; both None when it has no
    encryption: recorded facts, never a refusal, and the cut is written unencrypted);
    `mupdf_messages` (how many warnings and errors
    MuPDF raised while the two files were read: collected, not printed)."""
    text_ok = geometry_ok = images_ok = True
    with_text = chars = 0
    with quiet_mupdf():
        _message_count()  # empty the store: count this comparison's messages only
        with fitz.open(parent) as src, fitz.open(cut) as out:
            count_ok = out.page_count == last - first + 1
            for i in range(min(out.page_count, last - first + 1)):
                p, c = src[first - 1 + i], out[i]
                text = mupdf.page_text(c)
                text_ok = (
                    text_ok
                    and text == mupdf.page_text(p)
                    and mupdf.page_text(c, "blocks") == mupdf.page_text(p, "blocks")
                )
                with_text += bool(text.strip())
                chars += len(text)
                geometry_ok = geometry_ok and _geometry(c) == _geometry(p)
                images_ok = images_ok and _images(c) == _images(p)
            checked = out.page_count
            # the saver merges identical objects, so two identical pages can share ONE object:
            # the file's page objects are compared with the DISTINCT objects of its page tree
            own = len({out.page_xref(i) for i in range(out.page_count)})
            extra = page_objects(out) - own
            xrefs = [src.page_xref(i) for i in range(src.page_count)]
            removed = set(xrefs) - set(xrefs[first - 1 : last])
            on_removed, on_removed_text, unplaced = removed_structure(src, removed)
            left_text = off_page_structure_text(out)
            repaired = bool(src.is_repaired)
            encryption = (src.metadata or {}).get("encryption") or None
            permissions = int(src.permissions) if encryption else None
        messages = _message_count()
    return {
        "pages_checked": checked,
        "text_layer_equal": bool(text_ok and count_ok),
        "geometry_equal": bool(geometry_ok and count_ok),
        "images_equal": bool(images_ok and count_ok),
        "pages_beyond_the_range": extra,
        "pages_with_text": with_text,
        "text_chars": chars,
        "structure_elements_on_removed_pages": on_removed,
        "structure_text_on_removed_pages": on_removed_text,
        "structure_text_off_page": left_text,
        "structure_text_unplaced": unplaced,
        "parent_repaired": repaired,
        "parent_encryption": encryption,
        "parent_permissions": permissions,
        "mupdf_messages": messages,
    }


def passed(checks: dict[str, object]) -> bool:
    return bool(
        checks["text_layer_equal"]
        and checks["geometry_equal"]
        and checks["images_equal"]
        and checks["pages_beyond_the_range"] == 0
    )


def page_count(parent: Path) -> int:
    try:
        with quiet_mupdf(), fitz.open(parent) as d:
            if not d.is_pdf:
                raise ExcerptRefused("unreadable-parent", "the parent is not a PDF")
            if d.needs_pass:
                raise ExcerptRefused("unreadable-parent", "the parent PDF needs a password")
            return d.page_count
    except ExcerptRefused:
        raise
    except Exception as exc:  # pymupdf raises its own FzError* family (plain Exception subclasses)
        raise ExcerptRefused(
            "unreadable-parent", f"the parent does not open as a PDF ({type(exc).__name__})"
        ) from None


def filename(parent_sha256: str, first: int, last: int) -> str:
    return f"{parent_sha256[:16]}-p{first:04d}-{last:04d}.pdf"


def write_pages(writer: str, parent: Path, first: int, last: int, out: Path) -> None:
    """One writer (of WRITERS), no fallback; raises `cut-failed` when it cannot save."""
    if writer not in WRITERS:
        raise ExcerptRefused("bad-method", f"writer {writer!r} is not one of {WRITERS}")
    try:
        with quiet_mupdf():
            if writer == "select":
                _cut_select(parent, first, last, out)
            elif writer == "select-unstripped":
                _cut_select(parent, first, last, out, strip=False)
            else:
                _cut_insert(parent, first, last, out)
    except Exception as exc:  # pymupdf raises its own FzError* family (plain Exception subclasses)
        out.unlink(missing_ok=True)
        raise ExcerptRefused(
            "cut-failed", f"{writer} could not write the range ({type(exc).__name__})"
        ) from None


def cut_pages(parent: Path, first: int, last: int, out: Path, method: str = "auto") -> str:
    """Write pages `first..last` (1-based, inclusive) of `parent` to `out`; returns the writer
    used. `method` is one of METHODS or a recorded writer (WRITERS). The writers are tried in the
    order of `_ORDER[method]` until one SAVES; the page check is the caller's (`excerpt_pdf`)."""
    if method not in _ORDER:
        raise ExcerptRefused(
            "bad-method", f"method {method!r} is not one of {(*METHODS, *WRITERS)}"
        )
    failed: ExcerptRefused | None = None
    for writer in _ORDER[method]:
        try:
            write_pages(writer, parent, first, last, out)
            return writer
        except ExcerptRefused as exc:
            failed = exc
    assert failed is not None
    raise failed


def excerpt_pdf(
    parent: Path,
    *,
    scratch: Path,
    seed: str = "0",
    cap_pe: int = CAP_PE,
    pages: tuple[int, int] | None = None,
    method: str = "auto",
) -> Excerpt:
    """One excerpt of a PDF parent. `pages` (first, last; 1-based inclusive) replaces the seeded run."""
    cap_pages = sizing.cap_tokens(cap_pe) // sizing.TOKENS_PER_PE
    parent = Path(parent)
    n = page_count(parent)
    parent_sha = hashlib.sha256(parent.read_bytes()).hexdigest()
    if pages is not None:
        first, last = pages
        if isinstance(first, bool) or isinstance(last, bool) or not (1 <= first <= last <= n):
            raise ExcerptRefused(
                "bad-range", f"pages {first}-{last} are not inside the document (1-{n})"
            )
        if last - first + 1 > cap_pages:
            raise ExcerptRefused(
                "over-cap",
                f"pages {first}-{last} are {last - first + 1} pe, over the cap of {cap_pe} pe",
            )
        chosen_seed = None
    else:
        if n <= cap_pages:
            raise ExcerptRefused(
                "parent-within-cap",
                f"the parent has {n} pages, within the cap of {cap_pe} pe: it enters whole",
            )
        first = 1 + sizing.seeded_index(parent_sha, seed, n - cap_pages + 1)
        last = first + cap_pages - 1
        chosen_seed = seed
    if method not in METHODS:
        raise ExcerptRefused("bad-method", f"method {method!r} is not one of {METHODS}")
    work = Path(scratch) / f"pdfcut-{uuid.uuid4().hex}"
    work.mkdir(parents=True)
    try:
        out = work / filename(parent_sha, first, last)
        used, checks, failed = "", None, None
        for writer in _ORDER[method]:
            # each writer is tried once; a writer that cannot save, or whose file fails the page
            # check, gives way to the next. The check decides, never the writer.
            out.unlink(missing_ok=True)
            try:
                write_pages(writer, parent, first, last, out)
            except ExcerptRefused as exc:
                failed = exc
                continue
            used, checks = writer, build_check(parent, out, first, last)
            if passed(checks):
                break
        if checks is None:
            assert failed is not None
            raise failed
        if not passed(checks):
            raise ExcerptRefused(
                "build-check-failed",
                f"the cut file does not reproduce pages {first}-{last} of the parent: {checks}",
            )
        data = out.read_bytes()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    count = last - first + 1
    record = ExcerptRecord(
        parent_sha256=parent_sha,
        parent_path=str(parent),
        parent_bytes=parent.stat().st_size,
        parent_format="pdf",
        parent_pe=float(n),
        range={"unit": "pages", "first": first, "last": last, "count": count},
        method=f"pdf-pages/{used}",
        range_rule=RANGE_RULE if chosen_seed is not None else "explicit",
        seed=chosen_seed,
        boundaries={"start": "page", "end": "page"},
        cap_pe=cap_pe,
        pe=float(count),
        pe_basis="pages",
        chunk_tokens=None,
        meter=None,
        meter_fingerprint=None,
        measure_source_type=None,
        measure_language=None,
        min_fill=None,
        encoding=None,
        engine=engine(),
        excerpt_sha256=hashlib.sha256(data).hexdigest(),
        excerpt_bytes=len(data),
        excerpt_filename=filename(parent_sha, first, last),
        checks=checks,
    )
    return Excerpt(data=data, record=record)
