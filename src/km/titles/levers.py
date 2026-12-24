"""The CLOSED vocabulary of document titles and the lazy validation of km.toml ``[titles]``.

DESIGN-TITLES r3.1 section 4 (T4) and section 5 (LEVERS). Every name a ``[titles]`` value may hold is pinned here:
the title FORMATS (the keys of the per-format order), the SOURCES (the rungs; ``documents.display_title_source``) and
the FIELDS (``display_title_ref.field``). An unknown format, source or field name is REFUSED, never ignored: an order
or a shown list that ignored a typo would silently drop a rung or hide a source.

A refused value never stops a process. :func:`read_levers` raises :class:`km.common.config.ConfigError` and the
callers catch it inside their fail-open scopes: at INGEST the document gets no title, its per-document marker and an
``ingest.title_degraded`` row (km.titles.pick); the display read shows no title (km.titles.overlay). There is no
start-path validator (that would add scripts/records/config_check.py, owned by OI-1158 wave 2's L5).

An ABSENT ``[titles]`` section means the title step is OFF (nothing is written, no row): a test context or a tool
building a toml dict of its own. The shipped km.toml carries the section and a test validates it through the real
loader, and the deploy's title marker expects a title, so an absent section in production cannot pass a deploy.

``[titles]`` is km.toml-only (not under an admin-editable prefix, km.common.config.ADMIN_EDITABLE_KEYS /
ADMIN_EDITABLE_PREFIXES); its km.config mirror rows are visibility only. Tests pin the SHAPE, never the shipped value
(DEP.03).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from km.common.config import ConfigError

__all__ = [
    "ALLOWED_SOURCES",
    "FIELD_SOURCE",
    "FIELDS",
    "FORMATS",
    "HEADING_MAX_SEQ_LIMIT",
    "LEVER_KEYS",
    "PICK_RULE",
    "RESERVED_SOURCES",
    "SOURCES",
    "Levers",
    "format_of",
    "read_levers",
]

#: The pick-rule version written into ``display_title_ref.rule``. Bump it when the cascade, the normalisation or the
#: shape test changes, so a re-pick's audit row and the stored rows say which rule wrote them. ``titles-pick-2``:
#: DESIGN-TITLES r3.2 R.4 B1, the shape test's letter, digit and dense classes widened to every script (km.titles.text;
#: ``titles-pick-1`` was the W11-5 count's fixed script ranges). The re-pick's state key leaves the rule out
#: (km.titles.repick), so a row written by titles-pick-1 reads as changed only when its title, source or field moves.
PICK_RULE = "titles-pick-2"

#: The title formats: the keys of ``[titles.order]``. ``other`` (code, images, iWork and anything without a title
#: field reader) has a heading only.
FORMATS = ("pdf", "html", "office", "odf", "rtf", "md_txt", "email", "other")

#: The rungs (``documents.display_title_source``). "front_matter" is deliberately NOT a name: it is OI-76's
#: ``meta.frontmatter`` (TOC / title-page detection); the YAML title line is ``yaml_title``.
SOURCES = (
    "html_title",
    "pdf_title",
    "office_title",
    "odf_title",
    "rtf_title",
    "email_subject",
    "yaml_title",
    "heading",
)

#: Reserved source names (``generated`` = R-147-10's option B, ``manual``): not built, refused in an order.
RESERVED_SOURCES = ("generated", "manual")

#: Which rungs a format may list. A rung outside its format's set can never have a candidate, so listing it is a
#: typo-class error and is refused.
ALLOWED_SOURCES: Mapping[str, frozenset[str]] = {
    "pdf": frozenset({"pdf_title", "heading"}),
    "html": frozenset({"html_title", "heading"}),
    "office": frozenset({"office_title", "heading"}),
    "odf": frozenset({"odf_title", "heading"}),
    "rtf": frozenset({"rtf_title", "heading"}),
    "md_txt": frozenset({"yaml_title", "heading"}),
    "email": frozenset({"email_subject", "heading"}),
    "other": frozenset({"heading"}),
}

#: ``display_title_ref.field`` -> the source it belongs to. A file-title field is written by the parse stage into
#: ``documents.meta.file_title.field``; ``headers.subject`` and ``section_path`` are the pick's own.
FIELD_SOURCE: Mapping[str, str] = {
    "pdf_info": "pdf_title",
    "pdf_xmp": "pdf_title",
    "html_title": "html_title",
    "og_title": "html_title",
    "ooxml_core": "office_title",
    "odf_meta": "odf_title",
    "rtf_info": "rtf_title",
    "yaml_title": "yaml_title",
    "headers.subject": "email_subject",
    "section_path": "heading",
}
FIELDS = tuple(FIELD_SOURCE)

#: The keys ``[titles]`` may carry (a closed shape: an unknown key is refused).
#: ``preview_only_formats`` (r3.1's per-format hold of the preview step) went with that step (R-147-197).
LEVER_KEYS = ("order", "heading_max_seq", "shown_sources")

#: The chunk seqs the heading rung may look at: the first section heading is searched below this seq (the W11-5
#: count's ``seq < 50``), and ``heading_max_seq`` must stay inside it.
HEADING_MAX_SEQ_LIMIT = 49

#: Raw extensions whose document parse reads through a LibreOffice conversion (identify.LEGACY_TARGETS).
_OFFICE_LEGACY = frozenset({"doc", "xls", "ppt"})
_ODF = frozenset({"odt", "ods", "odp", "ott", "ots", "otp", "fodt", "fods", "fodp"})


@dataclass(frozen=True)
class Levers:
    """The validated ``[titles]`` levers."""

    order: Mapping[str, tuple[str, ...]]
    heading_max_seq: int
    #: the sources whose titles the screens show, to every user; empty = titles are off (km.titles.overlay)
    shown_sources: tuple[str, ...]


def _refuse(msg: str) -> ConfigError:
    return ConfigError(f"[titles] refused: {msg}")


def _name_list(value: Any, key: str, allowed: frozenset[str] | tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _refuse(f"{key} must be a list of names")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise _refuse(f"{key} holds a non-string entry")
        if item in RESERVED_SOURCES:
            raise _refuse(f"{key} names the reserved, unbuilt source {item!r}")
        if item not in allowed:
            raise _refuse(f"{key} names {item!r}, which is not in its closed vocabulary")
        if item in out:
            raise _refuse(f"{key} names {item!r} twice")
        out.append(item)
    return tuple(out)


def read_levers(toml: Mapping[str, Any]) -> Levers | None:
    """The validated ``[titles]`` levers of ``toml``; ``None`` when the section is ABSENT (the step is off).

    Raises :class:`ConfigError` on any refused value (an unknown key, format, source or field, a missing format, a
    duplicate, a wrong type, ``heading_max_seq`` outside 0..49). Callers catch it inside their fail-open scopes."""
    section = toml.get("titles")
    if section is None:
        return None
    if not isinstance(section, Mapping):
        raise _refuse("[titles] must be a table")
    unknown = sorted(set(section) - set(LEVER_KEYS))
    if unknown:
        raise _refuse(f"unknown key(s) {unknown}")
    missing = [k for k in LEVER_KEYS if k not in section]
    if missing:
        raise _refuse(f"missing key(s) {missing}")
    order_raw = section["order"]
    if not isinstance(order_raw, Mapping):
        raise _refuse("order must be a table of format = [rungs]")
    bad_formats = sorted(set(order_raw) - set(FORMATS))
    if bad_formats:
        raise _refuse(f"order names unknown format(s) {bad_formats}")
    absent = [f for f in FORMATS if f not in order_raw]
    if absent:
        raise _refuse(f"order lacks format(s) {absent}")
    order = {f: _name_list(order_raw[f], f"order.{f}", ALLOWED_SOURCES[f]) for f in FORMATS}
    hms = section["heading_max_seq"]
    if isinstance(hms, bool) or not isinstance(hms, int) or not 0 <= hms <= HEADING_MAX_SEQ_LIMIT:
        raise _refuse(f"heading_max_seq must be an integer in 0..{HEADING_MAX_SEQ_LIMIT}")
    shown = _name_list(section["shown_sources"], "shown_sources", SOURCES)
    return Levers(
        order=order,
        heading_max_seq=hms,
        shown_sources=shown,
    )


def format_of(ext: str, meta: Mapping[str, Any]) -> str:
    """The title format of a document from its RAW extension and its meta.

    A converted document (``meta.converted_path``, identify.LEGACY_TARGETS) keeps its ORIGINAL family: legacy Office
    reads its converted OOXML core title (as the W11-5 count did), OpenDocument and RTF read their own raw file.
    Otherwise the parse stage's own precedence decides (``km.ingest.parse.effective_ext``: the magic-byte sniff wins
    over a lying extension)."""
    raw_ext = (ext or "").lower()
    if meta.get("converted_path"):
        if raw_ext in _OFFICE_LEGACY:
            return "office"
        if raw_ext in _ODF:
            return "odf"
        if raw_ext == "rtf":
            return "rtf"
        return "other"
    from km.ingest.parse import effective_ext

    eff = effective_ext(raw_ext, dict(meta))
    if eff == "pdf":
        return "pdf"
    if eff in ("html", "htm", "mhtml", "mht"):
        return "html"
    if eff in ("docx", "pptx", "xlsx"):
        return "office"
    if eff in ("txt", "md"):
        return "md_txt"
    if eff == "eml":
        return "email"
    return "other"
