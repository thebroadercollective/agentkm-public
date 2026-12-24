"""``km titles repick``: re-run the display-title pick over STORED inputs (DESIGN-TITLES r3.1 section 6).

Inputs are what the chunk stage's pick read: ``documents.meta.file_title``, ``documents.meta.headers.subject`` and the
first non-blank chunk section path below seq 50 (no raw-file read, no model, no stage rerun). The population is every
document with at least one chunk (a document that never reached the chunk stage has no pick to redo).

DRY RUN by default, in ONE read-only transaction: per-source counts now and after, "rows that would change" and
"would degrade". ``--order fmt=rung,rung`` evaluates a CANDIDATE order without any lever change (the sitting's GO
shows its before / after); it is refused with ``--apply``. Right after an ingest, at the shipped lever, "rows that
would change" must read 0 (ingest pick = re-pick; the determinism check).

``--apply`` (m8): uses the LOADED lever only (the lever commit and the DEP.07 restart precede it); refuses while any job
of a stage up to chunk is queued or running and not held; refuses unless ``--expect`` equals the rows that would change
(the store moved otherwise); locks each changed document row (SELECT ... FOR UPDATE), re-reads its inputs under the
lock and writes through :func:`km.titles.pick.write_pick` (the same fail-open savepoints); writes ONE km.audit_log row
(action ``titles.repick``) with the counts before and after, the degraded count, the order, the pick-rule version and
the GO id. While the search header is on ([search_header].embedding, OI-1156) a changed title is also a changed embedding input:
each document whose header name changed gets ONE embed job in the same transaction that makes its text vectors again
and nothing else (``km.ingest.embed.TEXT_VECTORS_ONLY``); its count is in the audit row. A queued or running embed job
then refuses the act too: it may carry the old title. "Reversible" only while chunks and the rule version are unchanged: a revert is a fresh re-pick at the
earlier order, never a restore.

CORPUS PLANE ONLY in Part 1: on the personal plane it refuses (the reset wipes km_personal, personal documents are
titled at their ingest, and an order change needs Part 2 first; the per-store re-pick is Part 2's).

Output (R1's leak class): counts, source names, ids and exception TYPE names only. No title, no file name.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import text as sqltext
from sqlalchemy.engine import Connection, Engine

from km.common.config import ConfigError
from km.common.search_header import read_levers as read_header_levers
from km.orchestrator import hold as _hold
from km.orchestrator.core import enqueue
from km.titles.levers import (
    ALLOWED_SOURCES,
    FORMATS,
    HEADING_MAX_SEQ_LIMIT,
    PICK_RULE,
    Levers,
    read_levers,
)
from km.titles.pick import PickInputs, TitlePick, compute_pick, write_pick
from km.titles.search_header import document_title

__all__ = [
    "AUDIT_ACTION",
    "PRE_CHUNK_STAGES",
    "ApplyResult",
    "RepickPlan",
    "apply",
    "parse_order_overrides",
    "personal_schema",
    "plan",
    "render",
]

AUDIT_ACTION = "titles.repick"

#: Stages at or before chunk: a document with one of these queued or running may be re-chunked under the re-pick.
PRE_CHUNK_STAGES = ("identify", "parse", "ocr", "figure", "normalize", "langdetect", "chunk")


_DOCS_SQL = sqltext(
    "SELECT d.doc_id, d.ext, d.source_type::text AS source_type, d.filename, d.meta,"
    " d.display_title, d.display_title_source, d.display_title_ref"
    " FROM km.documents d WHERE EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id)"
    " ORDER BY d.doc_id"
)
_FIRST_SECTION_SQL = sqltext(
    "SELECT DISTINCT ON (doc_id) doc_id, seq, section_path FROM km.chunks"
    " WHERE seq <= :lim AND section_path IS NOT NULL AND btrim(section_path) <> ''"
    " ORDER BY doc_id, seq"
)
_DOC_LOCK_SQL = sqltext(
    "SELECT d.doc_id, d.ext, d.source_type::text AS source_type, d.filename, d.meta,"
    " d.display_title, d.display_title_source, d.display_title_ref"
    " FROM km.documents d WHERE d.doc_id = :d FOR UPDATE"
)
_DOC_SECTION_SQL = sqltext(
    "SELECT seq, section_path FROM km.chunks WHERE doc_id = :d AND seq <= :lim"
    " AND section_path IS NOT NULL AND btrim(section_path) <> '' ORDER BY seq LIMIT 1"
)
#: The held predicate is km.orchestrator.hold's ONE spelling (never re-spelled outside hold.py; a held document's jobs
#: are not claimed, so they cannot re-chunk under the re-pick).
_BUSY_SQL = sqltext(
    "SELECT count(*) FROM km.jobs WHERE km.jobs.stage = ANY(:stages)"
    " AND km.jobs.status IN ('queued', 'running') AND NOT " + _hold.HELD_SQL
)
#: The personal schema's marker column (km_personal's km.documents carries store_id; the corpus schema does not).
_PERSONAL_SCHEMA_SQL = sqltext(
    "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'km'"
    " AND table_name = 'documents' AND column_name = 'store_id')"
)
_AUDIT_SQL = sqltext(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
)


def personal_schema(conn: Connection) -> bool:
    """True when the connected database carries the personal schema (REVIEW-TITLES-code M6)."""
    return bool(conn.execute(_PERSONAL_SCHEMA_SQL).scalar_one())


@dataclass
class RepickPlan:
    """A dry run's reading (counts and ids only)."""

    database: str
    rule: str
    order: dict[str, list[str]]
    documents: int = 0
    before: Counter[str] = field(default_factory=Counter)
    after: Counter[str] = field(default_factory=Counter)
    would_change: int = 0
    would_degrade: int = 0
    degraded_now: int = 0
    changed_ids: list[str] = field(default_factory=list)


@dataclass
class ApplyResult:
    """What ``--apply`` did. ``refused`` = the guard that refused (nothing was written); no exception class of its own
    (TST.08: a new exception class under src/km needs an outage-classification row)."""

    refused: str | None
    plan: RepickPlan | None = None
    written: int = 0
    #: documents whose text vectors are made again (0 while the search header is off)
    reembed: int = 0


def parse_order_overrides(items: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """``fmt=rung,rung`` items -> an order override, checked against the closed vocabulary (refused, never ignored:
    ``ValueError``)."""
    out: dict[str, tuple[str, ...]] = {}
    for item in items:
        fmt, sep, rungs = item.partition("=")
        fmt = fmt.strip()
        if not sep or fmt not in FORMATS:
            raise ValueError(f"--order {fmt!r}: not a title format (one of {', '.join(FORMATS)})")
        names = tuple(r.strip() for r in rungs.split(",") if r.strip())
        bad = [r for r in names if r not in ALLOWED_SOURCES[fmt]]
        if bad or len(set(names)) != len(names):
            raise ValueError(f"--order {fmt}: rungs outside the closed vocabulary or repeated")
        if fmt in out:
            raise ValueError(f"--order {fmt} given twice")
        out[fmt] = names
    return out


def _state_key(title: Any, source: Any, ref: Any) -> tuple[Any, ...]:
    r = ref if isinstance(ref, Mapping) else {}
    return (title, source, r.get("field"), r.get("seq"), "error" in r)


def _pick_key(pick: TitlePick) -> tuple[Any, ...]:
    if pick.kind == "error":
        return (None, None, None, None, True)
    return _state_key(pick.title, pick.source, pick.ref)


def _source_label(source: Any, ref: Any) -> str:
    if isinstance(ref, Mapping) and "error" in ref:
        return "degraded"
    if source == "heading" and isinstance(ref, Mapping):
        return "heading@0" if ref.get("seq") == 0 else "heading@1+"
    return str(source) if source else "none"


def _inputs(row: Any, section: tuple[int, str] | None) -> PickInputs:
    return PickInputs(
        ext=str(row.ext or ""),
        source_type=str(row.source_type or ""),
        filename=str(row.filename or ""),
        meta=dict(row.meta or {}),
        sections=[section] if section is not None else [],
    )


def _compute(inputs: PickInputs, levers: Levers) -> TitlePick:
    try:
        return compute_pick(inputs, levers)
    except Exception as exc:  # noqa: BLE001 — fail open, as the ingest pick does
        return TitlePick(kind="error", error=type(exc).__name__, where="repick")


def _levers(toml: Mapping[str, Any], overrides: Mapping[str, tuple[str, ...]]) -> Levers:
    levers = read_levers(toml)  # raises ConfigError on a refused value: the CLI's REFUSED
    if levers is None:
        raise ConfigError("km.toml has no [titles] section: the title step is off")
    if overrides:
        levers = replace(levers, order={**levers.order, **overrides})
    return levers


def plan(
    conn: Connection,
    toml: Mapping[str, Any],
    overrides: Mapping[str, tuple[str, ...]] | None = None,
) -> RepickPlan:
    """The dry run over every chunked document of the connection's database. Writes nothing."""
    levers = _levers(toml, overrides or {})
    db = str(conn.execute(sqltext("SELECT current_database()")).scalar_one())
    sections = {
        str(r.doc_id): (int(r.seq), str(r.section_path))
        for r in conn.execute(_FIRST_SECTION_SQL, {"lim": HEADING_MAX_SEQ_LIMIT})
    }
    out = RepickPlan(
        database=db, rule=PICK_RULE, order={k: list(v) for k, v in levers.order.items()}
    )
    for row in conn.execute(_DOCS_SQL):
        out.documents += 1
        did = str(row.doc_id)
        out.before[_source_label(row.display_title_source, row.display_title_ref)] += 1
        if isinstance(row.display_title_ref, Mapping) and "error" in row.display_title_ref:
            out.degraded_now += 1
        pick = _compute(_inputs(row, sections.get(did)), levers)
        out.after["degraded" if pick.kind == "error" else _source_label(pick.source, pick.ref)] += 1
        if pick.kind == "error":
            out.would_degrade += 1
        if _pick_key(pick) != _state_key(
            row.display_title, row.display_title_source, row.display_title_ref
        ):
            out.would_change += 1
            out.changed_ids.append(did)
    return out


def apply(
    engine: Engine,
    toml: Mapping[str, Any],
    *,
    expect: int,
    go: str,
    actor: str,
) -> ApplyResult:
    """Write the re-pick at the LOADED lever. A refused guard writes nothing and returns ``refused``."""
    if not go.strip():
        return ApplyResult(refused="--apply needs --go <the GO id the act rests on>")
    in_header = read_header_levers(toml).embedding
    stages = [*PRE_CHUNK_STAGES, *(("embed",) if in_header else ())]
    with engine.begin() as conn:
        busy = int(conn.execute(_BUSY_SQL, {"stages": stages}).scalar_one())
        if busy:
            return ApplyResult(
                refused=f"{busy} job(s) of a stage up to {stages[-1]} are queued or running (not held)"
            )
        p = plan(conn, toml)
        if p.would_change != expect:
            return ApplyResult(
                refused=f"--expect {expect} but {p.would_change} row(s) would change now (the store moved)",
                plan=p,
            )
        levers = _levers(toml, {})
        written = reembed = 0
        for did in p.changed_ids:
            row = conn.execute(_DOC_LOCK_SQL, {"d": did}).one()
            sec = conn.execute(_DOC_SECTION_SQL, {"d": did, "lim": HEADING_MAX_SEQ_LIMIT}).first()
            section = (int(sec.seq), str(sec.section_path)) if sec is not None else None
            pick = _compute(_inputs(row, section), levers)
            write_pick(conn, did, pick, stage="repick")
            written += 1
            if in_header and document_title(row.display_title, row.filename) != document_title(
                pick.title, row.filename
            ):
                # the act id keeps the job apart from an earlier re-pick's: a done row suppresses its twin (M34)
                from km.ingest.embed import TEXT_VECTORS_ONLY

                payload = {TEXT_VECTORS_ONLY: True, "act": uuid.uuid4().hex}
                enqueue(conn, "embed", doc_id=uuid.UUID(did), payload=payload)
                reembed += 1
        conn.execute(
            _AUDIT_SQL,
            {
                "actor": actor,
                "action": AUDIT_ACTION,
                "ref": json.dumps(
                    {
                        "go": go,
                        "database": p.database,
                        "rule": p.rule,
                        "order": p.order,
                        "documents": p.documents,
                        "before": dict(p.before),
                        "after": dict(p.after),
                        "changed": written,
                        "reembed": reembed,
                        "would_degrade": p.would_degrade,
                    }
                ),
            },
        )
    return ApplyResult(refused=None, plan=p, written=written, reembed=reembed)


def render(p: RepickPlan) -> str:
    """Counts only: no title, no file name."""
    labels = sorted(set(p.before) | set(p.after))
    lines = [
        f"titles repick db={p.database} rule={p.rule} documents={p.documents}",
        "order " + " ".join(f"{k}={','.join(v) or '-'}" for k, v in sorted(p.order.items())),
        "source\tnow\tafter",
    ]
    lines += [f"{lab}\t{p.before.get(lab, 0)}\t{p.after.get(lab, 0)}" for lab in labels]
    lines.append(
        f"rows_that_would_change={p.would_change} would_degrade={p.would_degrade} "
        f"degraded_now={p.degraded_now}"
    )
    return "\n".join(lines)
