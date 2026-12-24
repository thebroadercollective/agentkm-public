"""``km strata resweep`` — re-stamp stored claims after the stratum PREDICATE changed (lane s143-trustrule).

An ``advisory_sweep`` is enqueued only by a gate-row WRITE whose language crossed
(:func:`km.claims.spot_check.write_gate_rows`). A change of the predicate itself — a km.toml lever such as
``[strata].trusted_by_ruling`` (owner rulings R-143-76 / R-143-77 / R-143-80), or a code change — announces no
crossing, so the claims stored before it keep the stamp the OLD predicate gave them (the FA-36 / ZH-F4 shape,
``scripts/s142/fa36_count.py``). This module is the reconcile: for the named languages it reads, per
``(source_type, language)`` cell, the language's LIVE :func:`km.claims.strata.stratum_decision` and the stored stamps, and (on
``apply``) enqueues one ``advisory_sweep`` job per cell whose stamps disagree, with ``failing`` = the live predicate.

BECAUSE IT READS THE PREDICATE, THE SAME COMMAND IS THE REVERSAL: remove the language from the lever, restart, run
it again — the language then reads failing and the sweep stamps them back.

What it does and does not do (review m13): it restores the claim FLAGS exactly. It does not re-render stored pages
(their freshness key ignores the flag; ``km pages rerender`` is the second step), and it reverses nothing a human
did with the facts in the meantime.

DOORS (each refuses before any write):

* an ``apply`` must state its exclusions: resolved from a list, or an explicit "none". Owner ruling R-143-82
  holds a named PAGE out of a sweep (its claims keep their stamp); an apply that says nothing about exclusions is
  not a decision and refuses (fail closed). A list line is ``<document sha256>`` (the whole document) or
  ``<document sha256> page=<n>`` (the claims of the chunks whose recorded page is n — the ruling's own grain). A
  listed sha256 that names no document refuses; a listed page that holds no chunk refuses; a document listed both
  whole and by page refuses. LIMITS, stated to the operator: a page is matched by ``km.chunks.page``, which is the
  page of the chunk's FIRST character — a chunk that starts on the previous page and runs onto the listed one is
  NOT held out (the unsafe direction), and a wrong page number that holds any chunk resolves without complaint. So
  compare the dry run's held-out count with the count the ruling was shown; when they differ, or in doubt, list
  the page before it too, or the whole document (both over-hold, the safe direction). And the hold-out lives in
  THIS apply's jobs only: a later resweep must be given the same list, and a later re-resolve of the document
  stamps by the live predicate.
* ``expect``: the apply re-counts in its own transaction and refuses when the total to re-stamp differs from the
  dry run the operator just read (review n3: a count is a reading at a time, not a constant).
* every job must really be enqueued (review m1): ``km.jobs`` dedupes on the payload over rows of EVERY status, so
  each apply carries a unique nonce and a refused insert fails the command — forward, reverse, forward must enqueue
  three times.

Corpus plane only (review m6): a personal store's claims live in the personal database and are stamped by the same
predicate; this tool neither counts nor sweeps them. The dry run prints how many personal stores exist so the
omission is never silent.

Cost: the count is ONE aggregate over ``km.claims WHERE language = ANY(...)`` (no ``(language)`` index: a
sequential scan, the ZH-F4 / FA-36 statement shape, never a vector column) plus one cluster-primary join for the page
count. The dry run is READ ONLY with a statement timeout.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from km.claims import strata
from km.claims.advisory_sweep import _CONTRADICT_BATCH, _STRATUM_GATE
from km.claims.strata_trust import Trust

__all__ = [
    "AUDIT_ACTION",
    "CellPlan",
    "Exclusions",
    "ResweepPlan",
    "ResweepRefused",
    "apply",
    "plan",
    "read_exclusion_list",
    "render",
    "resolve_exclusions",
]

AUDIT_ACTION = "strata.resweep"

_ENTRY_RE = re.compile(r"([0-9a-f]{64})(?:\s+page=(0|[1-9][0-9]{0,6}))?")
_RULING_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class ResweepRefused(ValueError):
    """``km strata resweep`` cannot proceed: a door of the module docstring is shut. A ``ValueError`` on purpose
    (an operator-input refusal raised before any write; never raised on a job path)."""


#: ``'stratum_gate'`` as a SQL literal (the advisory sweep's own reason constant; no metacharacter, pinned by test).
_R = f"'{_STRATUM_GATE}'"

_COUNT_SQL = text(
    "SELECT source_type::text AS st, language,"
    "       count(*) AS claims,"
    f"       count(*) FILTER (WHERE {_R} = ANY(advisory_reason)) AS stamped,"
    f"       count(*) FILTER (WHERE advisory_reason = ARRAY[{_R}]) AS stamp_only,"
    f"       count(*) FILTER (WHERE NOT ({_R} = ANY(advisory_reason))) AS unstamped,"
    "       count(*) FILTER (WHERE NOT advisory) AS non_advisory,"
    f"       count(DISTINCT entity_id) FILTER (WHERE advisory_reason = ARRAY[{_R}]) AS stamp_only_entities,"
    "       count(DISTINCT entity_id) FILTER (WHERE NOT advisory) AS non_advisory_entities"
    "  FROM km.claims"
    " WHERE language = ANY(CAST(:langs AS text[]))"
    "   AND NOT (doc_id = ANY(CAST(:excl AS uuid[])))"
    "   AND NOT (chunk_id = ANY(CAST(:excl_chunks AS uuid[])))"
    " GROUP BY 1, 2 ORDER BY 2, 1"
)

#: What the exclusion holds back: the excluded documents' / pages' stamped claims in the named languages (they
#: KEEP their stamp), and their unstamped ones (a reversal would not stamp them).
_EXCLUDED_COUNT_SQL = text(
    "SELECT count(*) AS claims,"
    f"       count(*) FILTER (WHERE {_R} = ANY(advisory_reason)) AS stamped"
    "  FROM km.claims"
    " WHERE language = ANY(CAST(:langs AS text[]))"
    "   AND (doc_id = ANY(CAST(:excl AS uuid[])) OR chunk_id = ANY(CAST(:excl_chunks AS uuid[])))"
)

#: Published entity pages whose stored properties table has at least one row (a cluster's PRIMARY claim) that this
#: resweep flips: the pages whose stored marker goes stale (the page freshness key ignores the flag). An upper bound
#: (the page's own visibility filters are not applied).
_PAGES_SQL = text(
    "SELECT cl.entity_id::text AS entity_id"
    "  FROM km.clusters cl"
    "  JOIN km.claims pc ON pc.claim_id = cl.primary_claim_id"
    "  JOIN km.pages p ON p.entity_id = cl.entity_id AND p.kind = 'entity' AND p.current_rev > 0"
    " WHERE pc.language = ANY(CAST(:langs AS text[])) AND pc.superseded_by IS NULL"
    "   AND NOT (pc.doc_id = ANY(CAST(:excl AS uuid[])))"
    "   AND NOT (pc.chunk_id = ANY(CAST(:excl_chunks AS uuid[])))"
    "   AND (((pc.source_type::text || '/' || pc.language) = ANY(CAST(:recover AS text[]))"
    f"         AND pc.advisory_reason = ARRAY[{_R}])"
    "     OR ((pc.source_type::text || '/' || pc.language) = ANY(CAST(:fail AS text[]))"
    "         AND NOT pc.advisory))"
    " GROUP BY cl.entity_id ORDER BY 1"
)

_DOCS_BY_SHA_SQL = text(
    "SELECT sha256, doc_id::text AS doc_id FROM km.documents WHERE sha256 = ANY(CAST(:shas AS text[]))"
)

#: The chunks of the listed (document, page) pairs. Index-backed on ``chunks(doc_id, seq)``; the pair filter is
#: applied in Python (a document listed for page 3 must not match another listed document's page 3 by accident).
_CHUNKS_BY_DOC_PAGE_SQL = text(
    "SELECT chunk_id::text AS chunk_id, doc_id::text AS doc_id, page FROM km.chunks"
    " WHERE doc_id = ANY(CAST(:docs AS uuid[])) AND page = ANY(CAST(:pages AS integer[]))"
)

_STORES_SQL = text("SELECT count(*) FROM km.stores")

_AUDIT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
)


@dataclass(frozen=True)
class Exclusions:
    """A resolved exclusion list (R-143-82): whole documents, and the chunks of the listed pages."""

    doc_ids: tuple[str, ...] = ()
    chunk_ids: tuple[str, ...] = ()
    #: how many ``<sha256> page=<n>`` lines the chunk ids came from (for the printed line; counts only)
    pages: int = 0


@dataclass(frozen=True)
class CellPlan:
    """One ``(source_type, language)`` cell: the live verdict, the stored stamps, and what a sweep would do."""

    source_type: str
    language: str
    failing: bool
    basis: str
    claims: int
    stamped: int
    stamp_only: int
    unstamped: int
    non_advisory: int
    #: claims whose stamp disagrees with the live verdict: stamped in a cell that reads NOT failing
    stale_advisory: int
    #: … and unstamped in a cell that reads failing (the reversal's population)
    stale_canonical: int
    #: of the stale claims, those whose ``advisory`` BOOLEAN flips (the rest carry another reason)
    flips: int
    #: distinct entities with a flipping claim (the sweep's contradict requeue set)
    entities: int

    @property
    def key(self) -> str:
        return f"{self.source_type}/{self.language}"

    @property
    def stale(self) -> int:
        return self.stale_advisory + self.stale_canonical

    @property
    def contradict_jobs(self) -> int:
        return math.ceil(self.entities / _CONTRADICT_BATCH)


@dataclass
class ResweepPlan:
    languages: list[str]
    cells: list[CellPlan]
    exclude_doc_ids: list[str]
    exclude_chunk_ids: list[str]
    excluded_claims: int
    excluded_stamped: int
    #: review m4 — km.claims.strata.ruling_census's read
    live_rows: int
    live_rows_below_gold: int
    live_rows_by_cell: dict[str, dict[str, int]]
    #: review m6 — personal stores that exist (their claims are NOT read or swept by this tool)
    personal_stores: int
    #: published entity pages whose stored marker would go stale (entity ids; counts only are printed)
    page_entities: list[str] = field(default_factory=list)

    @property
    def stale_cells(self) -> list[CellPlan]:
        return [c for c in self.cells if c.stale]

    @property
    def total_stale(self) -> int:
        return sum(c.stale for c in self.cells)

    def as_dict(self) -> dict[str, Any]:
        """Counts only — what the audit row and ``--json`` carry (never an entity or document id)."""
        return {
            "languages": self.languages,
            "cells": [
                {
                    "cell": c.key,
                    "failing": c.failing,
                    "basis": c.basis,
                    "claims": c.claims,
                    "stamped": c.stamped,
                    "stale_advisory": c.stale_advisory,
                    "stale_canonical": c.stale_canonical,
                    "flips": c.flips,
                    "entities": c.entities,
                    "contradict_jobs": c.contradict_jobs,
                }
                for c in self.cells
            ],
            "total_stale": self.total_stale,
            "total_flips": sum(c.flips for c in self.stale_cells),
            "sweep_jobs": len(self.stale_cells),
            "excluded_docs": len(self.exclude_doc_ids),
            "excluded_chunks": len(self.exclude_chunk_ids),
            "excluded_claims": self.excluded_claims,
            "excluded_stamped": self.excluded_stamped,
            "live_rows": self.live_rows,
            "live_rows_below_gold": self.live_rows_below_gold,
            "personal_stores": self.personal_stores,
            "pages_with_a_flipping_primary": len(self.page_entities),
        }


# --------------------------------------------------------------------------- exclusions (R-143-82)


def read_exclusion_list(path: Path | str) -> tuple[list[tuple[str, int | None]], str]:
    """The entries of an exclusion list file as ``(document sha256, page or None)``, and the file's own sha256.

    One entry per line: ``<64-hex sha256>`` (the whole document) or ``<64-hex sha256> page=<n>`` (that page only);
    blank lines and ``#`` comments are skipped. ANYTHING else refuses: a line this cannot read is a document that
    would silently be swept (fail closed). An empty list refuses too — say "none" with the explicit flag instead.
    A repeated entry refuses, and so does a document listed both whole and by page (which did the author mean?)."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise ResweepRefused(f"exclusion list {p} is unreadable: {exc}") from exc
    entries: list[tuple[str, int | None]] = []
    for n, line in enumerate(raw.decode("utf-8", errors="strict").splitlines(), 1):
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        m = _ENTRY_RE.fullmatch(entry)
        if m is None:
            raise ResweepRefused(
                f"exclusion list {p} line {n} is not a lowercase 64-hex document sha256 (optionally followed by "
                "` page=<n>`): refusing rather than sweeping what the list meant to hold out"
            )
        entries.append((m.group(1), int(m.group(2)) if m.group(2) is not None else None))
    if not entries:
        raise ResweepRefused(
            f"exclusion list {p} names no document: pass the explicit no-exclusions flag instead"
        )
    if len(set(entries)) != len(entries):
        raise ResweepRefused(f"exclusion list {p} names a document twice")
    whole = {sha for sha, page in entries if page is None}
    if whole & {sha for sha, page in entries if page is not None}:
        raise ResweepRefused(f"exclusion list {p} names a document both whole and by page")
    return entries, hashlib.sha256(raw).hexdigest()


def resolve_exclusions(conn: Connection, entries: list[tuple[str, int | None]]) -> Exclusions:
    """Resolve the listed entries in THIS store, or REFUSE: every sha256 must name a document, and every listed
    page must hold at least one chunk (a hold-out that resolves to nothing would not hold)."""
    if not entries:
        return Exclusions()
    shas = sorted({sha for sha, _page in entries})
    found: dict[str, list[str]] = {}
    for r in conn.execute(_DOCS_BY_SHA_SQL, {"shas": shas}).mappings():
        found.setdefault(r["sha256"], []).append(r["doc_id"])
    missing = [s for s in shas if s not in found]
    if missing:
        raise ResweepRefused(
            f"{len(missing)} of {len(shas)} listed document sha256 value(s) name no document in this store "
            f"(first: {missing[0][:12]}…): refusing — the exclusion would not hold"
        )
    doc_ids = sorted(d for sha, page in entries if page is None for d in found[sha])
    paged = [(sha, page) for sha, page in entries if page is not None]
    chunk_ids: list[str] = []
    if paged:
        wanted = {(d, page) for sha, page in paged for d in found[sha]}
        hit: dict[tuple[str, int], list[str]] = {}
        for r in conn.execute(
            _CHUNKS_BY_DOC_PAGE_SQL,
            {"docs": sorted({d for d, _ in wanted}), "pages": sorted({pg for _, pg in wanted})},
        ).mappings():
            pair = (r["doc_id"], int(r["page"]))
            if pair in wanted:
                hit.setdefault(pair, []).append(r["chunk_id"])
        empty = [
            (sha, page) for sha, page in paged if not any((d, page) in hit for d in found[sha])
        ]
        if empty:
            raise ResweepRefused(
                f"{len(empty)} of {len(paged)} listed page(s) hold no chunk in this store (first: "
                f"{empty[0][0][:12]}… page={empty[0][1]}): refusing — the exclusion would not hold"
            )
        chunk_ids = sorted(c for ids in hit.values() for c in ids)
    return Exclusions(doc_ids=tuple(doc_ids), chunk_ids=tuple(chunk_ids), pages=len(paged))


# --------------------------------------------------------------------------- plan


def plan(
    conn: Connection,
    languages: list[str],
    *,
    exclude_doc_ids: list[str] | tuple[str, ...] | None = None,
    exclude_chunk_ids: list[str] | tuple[str, ...] | None = None,
    with_pages: bool = True,
) -> ResweepPlan:
    """Read the stored stamps and the LIVE predicate for every cell of ``languages``. Reads only."""
    langs = sorted({str(code) for code in languages})
    if not langs:
        raise ResweepRefused("name at least one --language")
    excl = sorted(exclude_doc_ids or [])
    excl_chunks = sorted(exclude_chunk_ids or [])
    binds = {"langs": langs, "excl": excl, "excl_chunks": excl_chunks}
    cells: list[CellPlan] = []
    verdicts = {code: strata.stratum_decision(conn, code) for code in langs}
    for r in conn.execute(_COUNT_SQL, binds).mappings():
        decision = verdicts[r["language"]]
        failing = bool(decision.failing)
        stale_adv = 0 if failing else int(r["stamped"])
        stale_can = int(r["unstamped"]) if failing else 0
        cells.append(
            CellPlan(
                source_type=r["st"],
                language=r["language"],
                failing=failing,
                basis=decision.basis,
                claims=int(r["claims"]),
                stamped=int(r["stamped"]),
                stamp_only=int(r["stamp_only"]),
                unstamped=int(r["unstamped"]),
                non_advisory=int(r["non_advisory"]),
                stale_advisory=stale_adv,
                stale_canonical=stale_can,
                flips=int(r["non_advisory"]) if failing else int(r["stamp_only"]),
                entities=(
                    int(r["non_advisory_entities"]) if failing else int(r["stamp_only_entities"])
                ),
            )
        )
    excluded_claims = excluded_stamped = 0
    if excl or excl_chunks:
        row = conn.execute(_EXCLUDED_COUNT_SQL, binds).mappings().one()
        excluded_claims, excluded_stamped = int(row["claims"]), int(row["stamped"])
    census = strata.ruling_census(conn)
    named = set(langs)
    by_cell = {
        cell: trusts
        for cell, trusts in census["live_rows_by_cell"].items()
        if cell.split("/", 1)[1] in named
    }
    live = sum(n for trusts in by_cell.values() for n in trusts.values())
    below = sum(
        n
        for trusts in by_cell.values()
        for trust, n in trusts.items()
        if trust != Trust.HUMAN_GOLD.value
    )
    out = ResweepPlan(
        languages=langs,
        cells=cells,
        exclude_doc_ids=excl,
        exclude_chunk_ids=excl_chunks,
        excluded_claims=excluded_claims,
        excluded_stamped=excluded_stamped,
        live_rows=live,
        live_rows_below_gold=below,
        live_rows_by_cell=by_cell,
        personal_stores=int(conn.execute(_STORES_SQL).scalar() or 0),
    )
    if with_pages and out.stale_cells:
        out.page_entities = [
            r.entity_id
            for r in conn.execute(
                _PAGES_SQL,
                {
                    **binds,
                    "recover": [c.key for c in out.stale_cells if not c.failing],
                    "fail": [c.key for c in out.stale_cells if c.failing],
                },
            )
        ]
    return out


def render(p: ResweepPlan) -> str:
    """The dry-run table: counts only."""
    lines = [
        f"{'cell':20s} {'verdict':9s} {'basis':22s} {'claims':>9s} {'stamped':>9s} "
        f"{'stale_adv':>9s} {'stale_can':>9s} {'flips':>9s} {'entities':>9s} {'contradict':>10s}"
    ]
    for c in p.cells:
        lines.append(
            f"{c.key:20s} {'failing' if c.failing else 'canonical':9s} {c.basis:22s} {c.claims:>9,} "
            f"{c.stamped:>9,} {c.stale_advisory:>9,} {c.stale_canonical:>9,} "
            f"{(c.flips if c.stale else 0):>9,} {(c.entities if c.stale else 0):>9,} "
            f"{(c.contradict_jobs if c.stale else 0):>10,}"
        )
    for code in p.languages:
        mine = [c for c in p.cells if c.language == code]
        lines.append(
            f"language {code}: {sum(c.claims for c in mine):,} claims in {len(mine)} cell(s); "
            f"stale_advisory {sum(c.stale_advisory for c in mine):,} (stratum_gate would be REMOVED), "
            f"stale_canonical {sum(c.stale_canonical for c in mine):,} (stratum_gate would be ADDED); "
            f"{sum(c.flips for c in mine if c.stale):,} claim(s) change their advisory flag; "
            f"{sum(1 for c in mine if c.stale)} sweep job(s)"
        )
    lines.append(
        f"TOTAL to re-stamp: {p.total_stale:,} claim(s) in {len(p.stale_cells)} cell(s) "
        f"(= {len(p.stale_cells)} advisory_sweep job(s)); "
        f"{sum(c.flips for c in p.stale_cells):,} change their advisory flag; contradict requeues "
        f"{sum(c.contradict_jobs for c in p.stale_cells):,} (refused at enqueue while the producer is off)"
    )
    lines.append(
        f"published entity pages with a flipping primary fact (stored marker goes stale; second step "
        f"`km pages rerender`): {len(p.page_entities):,}"
    )
    lines.append(
        f"excluded documents: {len(p.exclude_doc_ids)}; excluded page chunks: {len(p.exclude_chunk_ids)} — "
        f"{p.excluded_claims:,} claim(s) of the named language(s) held out, {p.excluded_stamped:,} of them "
        "stamped (they KEEP stratum_gate)"
    )
    lines.append(
        f"live extraction rows for a ruling-trusted language among these: {p.live_rows} "
        f"({p.live_rows_below_gold} below human-gold"
        + (f": {', '.join(p.live_rows_by_cell)}" if p.live_rows_by_cell else "")
        + ")"
    )
    lines.append(
        f"personal plane: {p.personal_stores} personal store(s) exist — their claims are NOT read or swept by "
        "this tool (corpus plane only)"
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- apply


def apply(
    conn: Connection,
    languages: list[str],
    *,
    ruling: str,
    exclude_doc_ids: list[str] | tuple[str, ...] | None,
    exclude_chunk_ids: list[str] | tuple[str, ...] | None = None,
    exclusion_list_sha256: str | None = None,
    expect: int | None = None,
    actor: str = "km strata resweep",
    now: _dt.datetime | None = None,
) -> dict[str, Any]:
    """Enqueue one ``advisory_sweep`` job per stale cell, in the CALLER's transaction, or REFUSE.

    ``exclude_doc_ids`` is REQUIRED to be stated: a list (possibly empty = the operator's explicit "none") — ``None``
    refuses, whatever ``exclude_chunk_ids`` says (the page-granular half of the same list; ``None`` = no page
    listed). Returns ``{"nonce", "jobs", "plan"}``; the claims move when the ``advisory_sweep`` worker drains
    the jobs."""
    from km.orchestrator.core import enqueue

    if exclude_doc_ids is None:
        raise ResweepRefused(
            "an apply must state its exclusions (an exclusion list, or the explicit no-exclusions flag): owner "
            "ruling R-143-82 holds documents out of a sweep, and saying nothing is not that decision"
        )
    if not _RULING_RE.fullmatch(ruling or ""):
        raise ResweepRefused(f"--ruling {ruling!r} is not a ruling id (e.g. R-143-76)")
    p = plan(conn, languages, exclude_doc_ids=exclude_doc_ids, exclude_chunk_ids=exclude_chunk_ids)
    if expect is not None and expect != p.total_stale:
        raise ResweepRefused(
            f"--expect {expect:,} but {p.total_stale:,} claim(s) are stale now: the store moved since the dry "
            "run. Take a new dry run, explain the difference, then apply"
        )
    stamp = (now or _dt.datetime.now(_dt.UTC)).strftime("%Y%m%dT%H%M%S.%fZ")
    nonce = f"resweep:{ruling}:{stamp}"
    jobs: list[dict[str, Any]] = []
    for c in p.stale_cells:
        payload = {
            "source_type": c.source_type,
            "language": c.language,
            "failing": c.failing,
            "basis": {"f1": False, "modality_accuracy": False, "marginal": False},
            "eval_run_id": nonce,
            "exclude_doc_ids": list(p.exclude_doc_ids),
            "exclude_chunk_ids": list(p.exclude_chunk_ids),
            "predicate_basis": c.basis,
        }
        if not enqueue(conn, "advisory_sweep", doc_id=None, payload=payload):
            # review m1: km.jobs dedupes on md5(payload) over rows of EVERY status — a silent no-op here would
            # make "reversible by the same sweep" false. The nonce is unique per apply, so this is a defect.
            raise ResweepRefused(
                f"the advisory_sweep job for {c.key} was NOT enqueued (deduplicated against an existing job "
                f"row): refusing the whole apply — nonce {nonce}"
            )
        jobs.append({"cell": c.key, "failing": c.failing, "claims": c.stale})
    conn.execute(
        _AUDIT_SQL,
        {
            "actor": actor,
            "action": AUDIT_ACTION,
            "ref": json.dumps(
                {
                    "ruling": ruling,
                    "nonce": nonce,
                    "jobs": jobs,
                    "exclusion_list_sha256": exclusion_list_sha256,
                    "plan": p.as_dict(),
                }
            ),
        },
    )
    return {"nonce": nonce, "jobs": jobs, "plan": p}
