"""An excerpt's manifest row, in the shape `build_run_manifest.load_fragment` reads.

The excerpt record sits under the row key `excerpt` (`model.EXCERPT_KEY`). The two keys the
session-128 cut rows carried are kept beside it for readers that know them: `derived_from` (the
parent's sha256) and `derived_by` (this tool and its version).

`build_run_manifest.py` is read here, never edited: its `FRAGMENT_REQUIRED_KEYS` and
`STAGING_BUCKETS` are imported, so a bucket added there (plan step M0.7) is honoured at once and a
key it comes to REQUIRE is demanded of every row at once. A row describes a file the tool wrote; it
is never added to a manifest by this tool.

WHAT A ROW CARRIES OVER FROM ITS PARENT'S ROW is an allow-list, `INHERITED` (review round 1,
finding 3): the keys that are as true of an excerpt as of the whole document (what kind of source
it is, its language, its licence, its title and attribution, where and when it was fetched, its
authority tier), and the parent's measured language with its basis, since the excerpt counts in
its parent's language group in the parent's place (R-142-26, R-142-30). Every other parent key is
left behind: a whole-document measure (`ocr_pages`, figure counts, `lang_confidence`), the
parent's place in a pair, a pilot, a batch or a run order, and any key a later step adds (`pe`,
`group`, `held_out`). A key the loader REQUIRES that is neither on the list nor written by the
tool makes the row a refusal that names it, never a silent copy of the parent's value. The list
is this lane's reading of the promoted manifest's keys; the manifest lane (M0.7) owns the row
scheme and extends the list when it adds a descriptive key; the list was agreed with it in
session 142 (eval/reports/session-142/lanes/rb-manifest/AGREED-ALLOW-LIST.txt)."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from .model import (
    EXCERPT_KEY,
    TOOL,
    TOOL_VERSION,
    ExcerptRecord,
    ExcerptRefused,
    Meter,
    range_problems,
)

#: The ONLY parent-row keys an excerpt row inherits (and the only keys --row-defaults may supply).
INHERITED = (
    "source_type",
    "language",
    "language_declared",
    "language_projected",
    "licence",
    "licence_terms_url",
    "licence_clause",
    "licence_clause_source",
    "licence_grant_located",
    "licence_note",
    "licence_notice_location",
    "title",
    "attribution",
    "source_url",
    "acquisition_url",
    "fetched_utc",
    "fetched_utc_source",
    "implied_authority_tier",
    # agreed with the M0.7 lane (eval/reports/session-142/lanes/rb-manifest/AGREED-ALLOW-LIST.txt): facts of the
    # parent that are as true of an excerpt — the dialect of a Farsi-labelled Dari row, the claim posture of the row,
    # and the ruling a row's licence rests on (the FA set's keys)
    "dialect",
    "claim_eligible",
    "licence_exception",
    # agreed with the M0.7 lane, round 2 (same file): the measured language that decides a row's group (R-142-26) and
    # how it was measured. The excerpt stands for its parent in the parent's group (the parent is held out, R-142-30),
    # as `language` and `language_projected` above already carry the parent's labels.
    "language_measured",
    "language_measured_basis",
)
#: The keys the tool writes itself: they describe the excerpt FILE and its place in the fragment.
TOOL_WRITTEN = (
    "path",
    "sha256",
    "bucket",
    "provenance",
    "stage",
    "format",
    "pages",
    "pages_measurable",
    "scanned_pages",
    "purpose",
    "differential_pair",
    "pair_role",
    "twin_of",
    "scan_of",
    "scan_params",
    "planted_anomalies",
    "derived_from",
    "derived_by",
    EXCERPT_KEY,
)
_ROW_FORMAT = {"htm": "html"}


def inherited(
    parent_row: Mapping[str, Any] | None, defaults: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The allow-listed keys of the parent row, with `defaults` filling the ones it lacks."""
    extra = sorted(set(defaults or {}) - set(INHERITED))
    if extra:
        raise ExcerptRefused(
            "bad-row-default",
            f"--row-defaults may supply only the keys an excerpt row inherits; not {extra}",
        )
    row: dict[str, Any] = {
        k: (parent_row or {})[k] for k in INHERITED if (parent_row or {}).get(k) is not None
    }
    for k, v in (defaults or {}).items():
        if not str(row.get(k) or "").strip():
            row[k] = v
    return row


def _brm():
    import build_run_manifest  # eval/tools is an import root (pyproject pythonpath; cli adds it)

    return build_run_manifest


def required_keys() -> tuple[str, ...]:
    return tuple(_brm().FRAGMENT_REQUIRED_KEYS)


def known_bucket(bucket: str) -> bool:
    return bucket in _brm().STAGING_BUCKETS


def build_row(
    record: ExcerptRecord,
    parent_row: Mapping[str, Any] | None,
    *,
    path: Path,
    bucket: str,
    provenance: str,
    stage: str | None = None,
    defaults: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The fragment row of one excerpt. Refuses when the parent row cannot supply the keys the
    loader requires (source type, language, the licence triple) and `defaults` does not either."""
    if parent_row is None and not defaults:
        raise ExcerptRefused(
            "no-parent-row",
            f"no row for parent {record.parent_sha256[:16]} in the rows given: the excerpt row "
            "cannot state its source type, language or licence",
        )
    row = inherited(parent_row, defaults)
    paged = record.range.get("unit") == "pages"
    row.update(
        {
            "path": str(path),
            "sha256": record.excerpt_sha256,
            "bucket": bucket,
            "provenance": provenance,
            "format": _ROW_FORMAT.get(record.parent_format, record.parent_format),
            "pages": int(record.pe) if paged else None,
            "pages_measurable": paged,
            "scanned_pages": None,
            "purpose": (
                f"excerpt of a document over the {record.cap_pe}-pe cap (R-142-30), made by "
                f"{TOOL} {TOOL_VERSION}; parent {record.parent_sha256}"
            ),
            "differential_pair": None,
            "pair_role": None,
            "twin_of": None,
            "scan_of": None,
            "scan_params": None,
            "planted_anomalies": [],
            "derived_from": record.parent_sha256,
            "derived_by": f"{TOOL} {TOOL_VERSION}",
            EXCERPT_KEY: record.to_dict(),
        }
    )
    if stage:
        row["stage"] = stage
    missing = [k for k in required_keys() if not str(row.get(k) or "").strip()]
    if missing:
        raise ExcerptRefused(
            "parent-row-incomplete",
            f"the row for parent {record.parent_sha256[:16]} lacks {missing}, which the fragment "
            "loader requires; supply them with --row-defaults",
        )
    source_types = _brm().SOURCE_TYPES
    if row["source_type"] not in source_types:
        raise ExcerptRefused(
            "parent-row-incomplete", f"source_type {row['source_type']!r} is not in the km enum"
        )
    return row


def build_fragment(rows: list[dict[str, Any]], *, bucket: str, provenance: str) -> dict[str, Any]:
    return {
        "bucket": bucket,
        "provenance": provenance,
        "target": len(rows),
        "supersede": {},
        "note": (
            f"excerpts made by {TOOL} {TOOL_VERSION} (plan step M0.8; R-142-30, R-142-31): one row "
            f"per excerpt, the record under the row key {EXCERPT_KEY!r}. The parents are NOT in "
            "this fragment: holding them out is the manifest tool's act."
        ),
        "rows": rows,
    }


def check_rows(
    rows: list[dict[str, Any]],
    *,
    verify_files: bool = False,
    cap_pe: int | None = None,
    meter: Meter | None = None,
) -> list[str]:
    """Problems with the excerpt rows of a manifest (or fragment) row set. Empty = none.

    This is the body of a manifest gate (plan step M0.7 wires it; handoff patch 01).

    WITHOUT the files (what each row SAYS): a row that carries the `excerpt` key agrees with its
    own record (sha256, `derived_from`, `format`, `pages` for a PDF); the record's range has a readable
    shape; the record's pe is above 0 and within the cap; a parent supplies ONE excerpt (R-142-31);
    and an excerpt's parent is not itself a row of the same set (the parent is held out, or the
    excerpt is not needed). Here the cap is the record's own statement.

    WITH `verify_files` (what each file IS): every excerpt is re-derived from its parent file by
    `verify.verify_record` (its docstring lists exactly what): for a PDF row the pages are
    compared with the parent's; for a txt / md / html row the excerpt is the recorded parent
    bytes, its boundaries are re-derived from the parent, its size is MEASURED AGAIN with the
    project's dry chunker and held to the cap, and a record made under another chunk
    configuration is reported. `meter` is that measure; None builds the project's own from this
    checkout's km.toml (once, only when an unpaged row is present)."""
    from .meter import project_meter
    from .model import CAP_PE

    limit = CAP_PE if cap_pe is None else min(cap_pe, CAP_PE)
    problems: list[str] = []
    all_shas = {r.get("sha256") for r in rows}
    seen_parent: dict[str, str] = {}
    with ExitStack() as stack:
        for r in rows:
            ex = r.get(EXCERPT_KEY)
            if ex is None:
                continue
            name = str(r.get("path"))
            if not isinstance(ex, dict):
                problems.append(f"{name}: `{EXCERPT_KEY}` is not an object")
                continue
            if verify_files and meter is None and _unit(ex) == "bytes":
                meter = stack.enter_context(project_meter())
            problems.extend(
                _check_row(r, ex, name, limit, all_shas, seen_parent, verify_files, meter)
            )
    return problems


def fingerprint_drift(rows: list[dict[str, Any]], *, meter: Meter | None = None) -> list[str]:
    """Unpaged excerpt rows whose record was made under ANOTHER chunk configuration than the one
    in force now (the `[chunk]` table, a tokenizer file, or the row's source type / language
    differs from what the count ran under). Reads NO file, so a gate can run it over every
    promoted row: a `[chunk]` change between the cut and a later ingest then shows as a problem
    line, where the size itself is re-measured only for the rows `check_rows(verify_files=True)`
    is given. `meter`: None builds the project's own (only when an unpaged excerpt row is there)."""
    from .meter import project_meter

    problems: list[str] = []
    with ExitStack() as stack:
        for r in rows:
            ex = r.get(EXCERPT_KEY)
            if not isinstance(ex, dict) or _unit(ex) != "bytes":
                continue
            if meter is None:
                meter = stack.enter_context(project_meter())
            st, lang = ex.get("measure_source_type"), ex.get("measure_language")
            now = meter.with_document(
                source_type=st if isinstance(st, str) and st else None,
                language=lang if isinstance(lang, str) and lang else None,
            )
            if ex.get("meter_fingerprint") != now.fingerprint:
                problems.append(
                    f"{r.get('path')}: the record's meter_fingerprint is not this configuration's: "
                    "its chunk-token count was made under another [chunk] table, tokenizer file, "
                    "source type or language (re-measure it: verify)"
                )
            for key, said in (("source_type", st), ("language", lang)):
                if r.get(key) != said:
                    problems.append(
                        f"{r.get('path')}: the row's {key} {r.get(key)!r} is not what the count ran "
                        f"under ({said!r})"
                    )
    return problems


def _unit(ex: Mapping[str, Any]) -> object:
    rng = ex.get("range")
    return rng.get("unit") if isinstance(rng, Mapping) else None


def _check_row(
    r: Mapping[str, Any],
    ex: Mapping[str, Any],
    name: str,
    limit: int,
    all_shas: set[Any],
    seen_parent: dict[str, str],
    verify_files: bool,
    meter: Meter | None,
) -> list[str]:
    from .verify import verify_record

    parent = ex.get("parent_sha256")
    if not isinstance(parent, str) or len(parent) != 64:
        return [f"{name}: the record names no parent sha256"]
    problems: list[str] = []
    if ex.get("excerpt_sha256") != r.get("sha256"):
        problems.append(f"{name}: the row's sha256 is not the record's excerpt_sha256")
    if r.get("derived_from") != parent:
        problems.append(f"{name}: derived_from is not the record's parent_sha256")
    pe = ex.get("pe")
    if not isinstance(pe, int | float) or isinstance(pe, bool) or not (0 < pe <= limit):
        problems.append(f"{name}: pe {pe!r} is not within the cap of {limit} pe")
    problems.extend(f"{name}: {p}" for p in range_problems(ex.get("range")))
    if _unit(ex) == "pages" and r.get("pages") != pe:
        problems.append(f"{name}: the row's pages is not the record's pe")
    # the format decides which boundary rules `verify` holds the excerpt to, so the record must
    # not be able to name another one than the row does (fold verification, finding N3)
    fmt = ex.get("parent_format")
    said = _ROW_FORMAT.get(fmt, fmt) if isinstance(fmt, str) else None
    if said is None or r.get("format") != said:
        problems.append(
            f"{name}: the row's format {r.get('format')!r} is not the record's parent_format "
            f"({fmt!r})"
        )
    if not ex.get("tool") or not ex.get("tool_version") or not ex.get("method"):
        problems.append(f"{name}: the record does not name its tool, version and method")
    if parent in seen_parent:
        problems.append(
            f"{name}: a second excerpt of parent {parent[:16]} (first: {seen_parent[parent]}); "
            "one excerpt per parent (R-142-31)"
        )
    else:
        seen_parent[parent] = name
    if parent in all_shas:
        problems.append(
            f"{name}: its parent {parent[:16]} is a row of the same set; an over-cap parent is "
            "held out when its excerpt enters (R-142-30)"
        )
    if verify_files:
        found = verify_record(ex, Path(str(ex.get("parent_path"))), Path(name), meter=meter)
        problems.extend(f"{name}: {p}" for p in found)
    return problems
