"""Page-image file names: the ONE grammar the two image routes and the passage view share (OI-1193; D-1745).

Two kinds of PNG live under ``derived/pages/<sha256>/``:

* ``<page:04d>.png`` — the FULL-PAGE render, written only for an OCR'd (scanned) page;
* ``<page:04d>-f<fig:02d>.png`` — a FIGURE CROP, written by ``km.ingest.figures.figure_rel_path`` for every exported
  figure (born-digital pictures and the OCR page fallback alike). A picture description's chunk carries its crop in
  ``chunks.image_path`` as ``pages/<sha256>/<name>``.

Until OI-1193 the passage view always pointed a visual chunk at the full-page render, which a born-digital document
does not have, so its cited picture never showed. The view now takes the chunk's own crop
(:func:`figure_crop_filename`) and both routes — the corpus ``/derived/pages`` and the always-personal
``km.pus.scope.PAGE_IMAGE_PREFIX`` (CONTRACTS 3.3: an image element carries no scope header) — serve it through
:func:`resolve_page_image`.

Path safety (the W-1 class): the sha is exactly 64 lowercase hex characters, the URL stem is ASCII digits with an
optional ``-f`` and digits, and the file name is REBUILT in the writer's form from the parsed integers, so no request
text reaches the filesystem; the candidate is then resolved and must lie under the root (a symlink out of it is not
followed) and be a regular file. Anything else is ``None`` — the caller's one missing-image 404.

Kept free of ``km.ingest.figures`` (it imports PyMuPDF); ``tests/unit/api/test_page_images.py`` pins the grammar
against ``figure_rel_path`` instead.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

SHA256_RE: Final = re.compile(r"[0-9a-f]{64}")
#: A route's URL stem (the file name without ``.png``): ``<page>`` or ``<page>-f<fig>``, ASCII digits, bounded.
_STEM_RE: Final = re.compile(r"([0-9]{1,6})(?:-f([0-9]{1,6}))?")
#: ``chunks.image_path`` of a figure crop, exactly as ``figure_rel_path`` writes it.
_CROP_PATH_RE: Final = re.compile(r"pages/([0-9a-f]{64})/([0-9]{4,6}-f[0-9]{2,6}\.png)")


def page_image_filename(stem: str) -> str | None:
    """The file name a route stem names, in the writer's form: ``"1"`` / ``"0001"`` -> ``0001.png`` (as the int
    route read it before), ``"0001-f01"`` / ``"1-f1"`` -> ``0001-f01.png``. ``None`` for any other stem."""
    m = _STEM_RE.fullmatch(stem)
    if m is None:
        return None
    page = int(m.group(1))
    if m.group(2) is None:
        return f"{page:04d}.png"
    return f"{page:04d}-f{int(m.group(2)):02d}.png"


def figure_crop_filename(image_path: object, sha256: str) -> str | None:
    """The crop's file name when ``image_path`` is a figure crop of THIS document in the writer's exact form (and so
    round-trips through :func:`page_image_filename`); ``None`` otherwise — the view then keeps the page render."""
    if not isinstance(image_path, str):
        return None
    m = _CROP_PATH_RE.fullmatch(image_path)
    if m is None or m.group(1) != sha256:
        return None
    name = m.group(2)
    if page_image_filename(name.removesuffix(".png")) != name:
        return None
    return name


def crop_page(name: str) -> int | None:
    """The page a figure-crop file name (``<page:04d>-f<fig:02d>.png``, as :func:`figure_crop_filename` returns it)
    belongs to, read through the one route grammar; ``None`` for any other name (a page render included). Lane
    s147-inlinepics (R-147-23, review L-3): the page render offered beside a crop is named from this page."""
    m = _STEM_RE.fullmatch(name.removesuffix(".png"))
    if m is None or m.group(2) is None or page_image_filename(m.group(0)) != name:
        return None
    return int(m.group(1))


def resolve_page_image(root: Path, sha256: str, stem: str) -> Path | None:
    """The image file under ``root`` (a ``.../derived/pages`` directory) that ``sha256`` and ``stem`` name, or
    ``None``. Validation runs before any filesystem access; containment is checked on the RESOLVED path."""
    if not SHA256_RE.fullmatch(sha256):
        return None
    name = page_image_filename(stem)
    if name is None:
        return None
    base = root.resolve()
    candidate = (base / sha256 / name).resolve()
    if not candidate.is_relative_to(base) or not candidate.is_file():
        return None
    return candidate
