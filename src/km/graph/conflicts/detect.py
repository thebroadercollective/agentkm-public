"""D-1 .. D-4 INSIDE CONTRADICT'S STAGE (DESIGN-KG 1.8.1, 1.8.2), while the plane's switch is on (``plane.acts_on``).

PREPARE (:func:`evaluate`): read, compare, type by code, ask the model for what is left, write the rationales a reader
may see. No write. COMMIT (:func:`settle`, :func:`retire_unraised`): choose the act from the gates AS THEY STAND THEN,
under the row lock, and write it. What prepare found (a :class:`Judgement`) is a reading, never an act.

NOTHING WAITS ON A PERSON. Every pair this run raises ends its commit in a machine state, unless a person has the row:
typed and set aside, held, shown, or superseded. A GENUINE pair whose cell may not show is HELD with its verdict on the
act: that is what the supply count reads (1.8.4). A cell whose ':act' gate is dark has no certified machine: its new pairs
are counted and no row is minted, its existing rows are refreshed as today.

WHAT A PERSON HAS DECIDED is read by the two statements, not by the row (``decided``), in PREPARE (no model is asked) and
again in COMMIT under the subjects' locks and before the row is written: no row is minted beside his.

THE PAIR CAP applies after typing: what code could type away is dropped first, then two wordings that only may be one
property; a conflict of one property last (T-0a: today's cap drops pairs before anything has looked at them).

THE READ TRANSACTION is released after each read and before any comparison or model call: a hub's comparison is long."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, text

from km.claims import value_canon
from km.claims.attribute_lint import property_name
from km.claims.compare import (
    authority_weight,
    date_comparison_value,
    impact,
    scope_compatibility,
    values_conflict,
)
from km.claims.modality_matrix import classify_pair
from km.common.config import generate_model
from km.graph.conflicts import (
    acts,
    decided,
    evidence,
    mask,
    plane,
    population,
    recheck,
    unit,
    verify,
)
from km.graph.conflicts import classes as K
from km.graph.conflicts.typing_rules import Side, type_pair
from km.graph.conflicts.values import EXACT_REL, point_key, same_at_other_precision
from km.graph.errors import ContractViolation

if TYPE_CHECKING:  # pragma: no cover - contradict imports this module inside its lever's branch
    from km.claims.contradict import GroupGuardReport, _Claim, _TensionCandidate

log = logging.getLogger(__name__)

__all__ = [
    "Commit",
    "Judgement",
    "Reading",
    "Run",
    "choose",
    "evaluate",
    "read",
    "retire_unraised",
    "settle",
]


# --- what one run reads -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FactMore:
    """What the plane reads of a fact beside contradict's own columns."""

    wording: population.Wording
    surface: str
    names_attribute: bool
    category: str | None
    subject_scope: dict | None


@dataclass(frozen=True)
class DocMore:
    doc_date: date | None
    version_kept_of: uuid.UUID | None
    title: str | None
    identifiers: tuple[str, ...]


@dataclass(frozen=True)
class Reading:
    facts: Mapping[str, FactMore]
    docs: Mapping[uuid.UUID, DocMore]
    links: Mapping[uuid.UUID, list[population.Link]]
    categories: population.Categories
    cells: Mapping[uuid.UUID, str]
    gates: plane.Gates
    #: verdict key -> a verdict an unreverted act already holds for exactly this question
    verdicts: Mapping[str, verify.Verdict]
    #: U-5: the standing rows of each subject, ``(ttype, dedupe key) -> poles``: what delta would leave, and what the
    #: full pass raised that delta had not
    standing_of: Mapping[uuid.UUID, Mapping[tuple[str, str], tuple[str, ...]]] = field(
        default_factory=dict
    )
    #: the cell of each standing row's machine act (REVIEW-FABLE-r1 N1b: a dark cell's pair never writes a row whose act
    #: sits in a lit cell)
    act_cells: Mapping[tuple[str, str], str] = field(default_factory=dict)

    @property
    def standing(self) -> dict[tuple[str, str], tuple[str, ...]]:
        return {k: v for rows in self.standing_of.values() for k, v in rows.items()}


_FACTS_SQL = text(
    "SELECT c.claim_id, c.language, c.attribute_surface, c.property_category, c.subject_scope, a.canonical_name,"
    " a.aliases FROM km.claims c JOIN km.attributes a ON a.attribute_id = c.attribute_id"
    " WHERE c.claim_id = ANY(CAST(:c AS text[]))"
)
#: The document's OWN title. The title shown to users is for display only and may be machine-made: it is no evidence.
_DOCS_SQL = text(
    "SELECT doc_id, doc_date, version_kept_of, title, filename FROM km.documents"
    " WHERE doc_id = ANY(CAST(:d AS uuid[]))"
)
#: The rows a person has touched, by their own key.
_PERSONS_SQL = text(
    "SELECT t.tension_id, t.ttype::text AS ttype, t.dedupe_key FROM km.tensions t"
    " JOIN unnest(CAST(:t AS text[]), CAST(:k AS text[])) AS x(t, k)"
    " ON t.ttype = CAST(x.t AS km.tension_type) AND t.dedupe_key = x.k"
    f" WHERE {acts.person_touched_sql('t')}"
)
_VERDICTS_SQL = text(
    "SELECT DISTINCT ON (a.evidence ->> 'verdict_key') a.evidence ->> 'verdict_key' AS k, a.verdict,"
    " a.evidence ->> 'asked_class' AS cls, a.evidence ->> 'same_property' AS prop"
    " FROM km.conflict_acts a JOIN km.tensions t USING (tension_id)"
    " WHERE t.entity_ids && CAST(:e AS uuid[]) AND a.verdict IS NOT NULL AND a.reverted_by IS NULL"
    " AND a.evidence ->> 'verdict_key' IS NOT NULL ORDER BY a.evidence ->> 'verdict_key', a.act_id DESC"
)
_STANDING_KEYS_SQL = text(
    "SELECT u.e AS entity_id, t.ttype::text AS ttype, t.dedupe_key, t.pole_claims FROM km.tensions t"
    " CROSS JOIN LATERAL unnest(t.entity_ids) AS u(e) WHERE t.entity_ids && CAST(:e AS uuid[])"
    " AND t.retracted_at IS NULL AND u.e = ANY(CAST(:e AS uuid[]))"
)


def _names_attribute(surface: str, canonical: str, aliases: object) -> bool:
    s = property_name(surface).strip().casefold()
    names = [canonical, *(aliases if isinstance(aliases, list) else [])]
    return any(isinstance(n, str) and property_name(n).strip().casefold() == s for n in names)


def read_facts(conn: Connection, claims: Sequence[_Claim]) -> dict[str, FactMore]:
    return {
        r.claim_id: FactMore(
            (r.language, population.qualifier_key(r.attribute_surface)),
            r.attribute_surface,
            _names_attribute(r.attribute_surface, r.canonical_name, r.aliases),
            r.property_category,
            r.subject_scope,
        )
        for r in conn.execute(_FACTS_SQL, {"c": [c.claim_id for c in claims]})
    }


def read(
    conn: Connection, claims: Sequence[_Claim], entity_ids: Sequence[uuid.UUID], cfg: Any = None
) -> Reading:
    eids = {"e": list(entity_ids)}
    facts = read_facts(conn, claims)
    docs = read_docs(conn, {c.doc_id for c in claims})
    return Reading(
        facts=facts,
        docs=docs,
        links=population.read_links(conn, entity_ids),
        categories=population.read_categories(conn),
        cells=plane.entity_cells(conn, entity_ids),
        gates=plane.read_gates(conn, cfg),
        verdicts={
            r.k: verify.Verdict(r.verdict, r.cls, r.prop or "unclear")
            for r in conn.execute(_VERDICTS_SQL, eids)
        },
        standing_of=read_standing(conn, entity_ids),
        act_cells=read_act_cells(conn, entity_ids),
    )


def read_standing(
    conn: Connection, entity_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, dict[tuple[str, str], tuple[str, ...]]]:
    out: dict[uuid.UUID, dict[tuple[str, str], tuple[str, ...]]] = {}
    for r in conn.execute(_STANDING_KEYS_SQL, {"e": list(entity_ids)}):
        out.setdefault(r.entity_id, {})[(r.ttype, r.dedupe_key)] = tuple(r.pole_claims)
    return out


#: the cell of every row's latest machine act, a retracted row's included (its key is still "existing" to the upsert)
_ACT_CELLS_SQL = text(
    "SELECT DISTINCT ON (t.tension_id) t.ttype::text AS ttype, t.dedupe_key, a.cell FROM km.tensions t"
    " JOIN km.conflict_acts a ON a.tension_id = t.tension_id WHERE t.entity_ids && CAST(:e AS uuid[])"
    " ORDER BY t.tension_id, a.act_id DESC"
)


def read_act_cells(conn: Connection, entity_ids: Sequence[uuid.UUID]) -> dict[tuple[str, str], str]:
    return {
        (r.ttype, r.dedupe_key): r.cell
        for r in conn.execute(_ACT_CELLS_SQL, {"e": list(entity_ids)})
        if r.cell is not None
    }


def _refreshable(key: tuple[str, str], existing: set[tuple[str, str]], rd: Reading) -> bool:
    """A dark cell's pair refreshes a standing row "as today" only when that row's act is not in a lit cell: a row a lit
    cell's machine acted on is never written by a dark cell's facts; with its own pair gone it is retired (N1b)."""
    cell = rd.act_cells.get(key)
    return key in existing and (cell is None or not rd.gates.is_lit(cell, "act"))


def read_docs(conn: Connection, doc_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, DocMore]:
    return {
        r.doc_id: DocMore(
            r.doc_date,
            r.version_kept_of,
            r.title,
            evidence.document_identifiers(r.title, r.filename),
        )
        for r in conn.execute(_DOCS_SQL, {"d": list(doc_ids)})
    }


def read_persons(
    conn: Connection, keys: Iterable[tuple[str, str]]
) -> dict[tuple[str, str], uuid.UUID]:
    """Of the rows with these ``(ttype, dedupe key)``, the ones a person has touched."""
    ks = sorted(set(keys))
    rows = conn.execute(_PERSONS_SQL, {"t": [t for t, _k in ks], "k": [k for _t, k in ks]})
    return {(r.ttype, r.dedupe_key): r.tension_id for r in rows}


def _without_facts(
    conn: Connection, entity_ids: Sequence[uuid.UUID], seen: set[uuid.UUID]
) -> set[uuid.UUID]:
    """The subjects of the run that have no comparable fact left, and the rows merged into a subject of the run: a
    tension that still names one of them holds no more (M-6 on a hide, a hold, a merge). A holder the statements left
    out is not among them: its own document's job compares it."""
    rows = conn.execute(
        text(
            "SELECT entity_id FROM km.entities WHERE entity_id = ANY(CAST(:e AS uuid[]))"
            " AND standing IS DISTINCT FROM 'holder'"
            " UNION SELECT entity_id FROM km.entities WHERE merged_into = ANY(CAST(:e AS uuid[]))"
        ),
        {"e": list(entity_ids)},
    ).scalars()
    return {e for e in rows if e not in seen}


def _partly_read(conn: Connection, claims: Sequence[_Claim]) -> set[uuid.UUID]:
    """The holders with a fact in a document this job did not read (``population.graph_population``): that this run did
    not raise their pair says nothing."""
    got = {(c.entity_id, c.doc_id) for c in claims}
    rows = conn.execute(
        text(
            "SELECT DISTINCT c.entity_id, c.doc_id FROM km.claims c JOIN km.entities e USING (entity_id)"
            " WHERE e.standing = 'holder' AND c.entity_id = ANY(CAST(:e AS uuid[]))"
        ),
        {"e": list({e for e, _d in got})},
    )
    return {r.entity_id for r in rows if (r.entity_id, r.doc_id) not in got}


def read_passages(conn: Connection, chunk_ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    ids = list({c for c in chunk_ids if c is not None})
    if not ids:
        return {}
    return {
        r.chunk_id: r.text
        for r in conn.execute(
            text("SELECT chunk_id, text FROM km.chunks WHERE chunk_id = ANY(CAST(:c AS uuid[]))"),
            {"c": ids},
        )
    }


# --- what prepare hands to commit --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Judgement:
    """One raised pair as it was read: code's class, or the verifier's verdict, or why there is none."""

    cell: str
    poles: tuple[str, str]
    tiers: tuple[int, int]
    chunks: tuple[uuid.UUID, ...]
    docs: tuple[uuid.UUID, ...]
    machine_class: str | None = None
    verdict: str | None = None
    same_property: str | None = None
    held_reason: str | None = None
    engine_root: str | None = None
    verdict_key: str | None = None
    replacement: tuple[evidence.Replacement, ...] = ()
    #: the machine SAME links the two wordings stand together by
    rests_on: tuple[int, ...] = ()
    #: the two wordings the verifier was asked about, with the group: a link may be written (P-9)
    ask_link: tuple[population.Wording, population.Wording, str] | None = None
    entity_id: uuid.UUID | None = None
    #: C-5: the pair's kind of value x its two facts' own languages (``mask.key``)
    mask_key: str | None = None


@dataclass
class Run:
    """One detection run: its id, its counters (the ``contradict.run`` record's ``conflict_plane``), and what commit
    needs to know of prepare."""

    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    counts: Counter = field(default_factory=Counter)
    engine_root: str | None = None
    #: the entities every fact of which was compared: only their tensions can be found to stand no more
    complete: set[uuid.UUID] = field(default_factory=set)
    partly_read: set[uuid.UUID] = field(default_factory=set)
    raised: set[uuid.UUID] = field(default_factory=set)
    cells: set[str] = field(default_factory=set)
    #: ``(ttype, dedupe key)`` of the raised pairs a person has decided, as prepare found them: never upserted
    decided: set[tuple[str, str]] = field(default_factory=set)
    #: the subjects a retraction gave a value back to: compared again after this run
    freed: set[uuid.UUID] = field(default_factory=set)
    config_sha: str | None = None
    #: C-1 / C-2: where each subject's walk starts (a continuation job's cursor; absent = the start), what each subject's
    #: walk did, where it goes next (with the cap that left it there), its generation, the caps' measured sizes on it,
    #: and the generation a continuation job was queued for
    cursors: dict[uuid.UUID, Cursor] = field(default_factory=dict)
    slices: dict[uuid.UUID, _Slice] = field(default_factory=dict)
    next: dict[uuid.UUID, tuple[Cursor, str]] = field(default_factory=dict)
    generation: dict[uuid.UUID, str] = field(default_factory=dict)
    peaks: dict[uuid.UUID, dict[str, int]] = field(default_factory=dict)
    continuing: dict[uuid.UUID, str] = field(default_factory=dict)
    #: F1: each subject's layout as prepare read it (``layout_of``), the cursors the walk started from, and the plane's
    #: sha at prepare (the commit reads both again under the subjects' locks: a move writes nothing for the subject)
    layouts: dict[uuid.UUID, str] = field(default_factory=dict)
    started: dict[uuid.UUID, Cursor] = field(default_factory=dict)
    prepared_sha: str | None = None
    #: F1 / C-4: ``(connection, subjects) -> their compared facts now``; set by the stage (the statements it read with)
    load: Callable[[Connection, Sequence[uuid.UUID]], Sequence[Any]] | None = None
    #: U-5: delta-only in force for this job, and the standing rows its delta did not touch
    delta_only: bool = False
    untouched: set[tuple[str, str]] = field(default_factory=set)
    #: the caps in force for this run (``coverage.limits``): what they bound is on the run's record (C-2)
    caps: dict[str, int] = field(default_factory=dict)
    #: C-5: pairs the show mask held, per subject
    mask_held: Counter = field(default_factory=Counter)
    #: C-1: the compared facts whose cell's ':act' gate is dark, per subject (``dark.<cell>``)
    dark_facts: dict[uuid.UUID, Counter] = field(default_factory=dict)

    def record(self) -> dict[str, Any]:
        return {
            "run": self.run_id,
            "config_sha": self.config_sha,
            "engine_root": self.engine_root,
            "counts": dict(sorted(self.counts.items())),
            "caps": dict(sorted(self.caps.items())),
        }


# --- D-1: the comparison --------------------------------------------------------------------------------------------------


def _differ(a: _Claim, b: _Claim, cfg: Any, report: Counter) -> bool | None:
    """Do the two values differ AT ALL? The tolerance band is not applied: what it hid is typed C-PREC or asked about.
    ``None`` = not comparable."""
    na, nb = a.value_norm, b.value_norm
    if a.value_type == "date":
        na = date_comparison_value(a.value_raw, na, language=a.language)
        nb = date_comparison_value(b.value_raw, nb, language=b.language)
    tol = {"rel": EXACT_REL} if a.value_type == "quantity" else {"days": 0}
    got = values_conflict(a.value_type, na, nb, tol, cfg, report=report, partial_dates=True)
    if got is not False:
        return got
    if a.value_type == "date":
        return str(na) != str(nb)  # one holds the other: the same date at another precision
    if a.value_type == "quantity" and isinstance(na, dict) and isinstance(nb, dict):
        # one unit label and two magnitudes: the temperature rule's own 1 % band has agreed (R-108-25)
        ma, mb = na.get("mag"), nb.get("mag")
        if na.get("unit") == nb.get("unit") and not na.get("shape") and not nb.get("shape"):
            return (
                isinstance(ma, int | float)
                and isinstance(mb, int | float)
                and abs(ma - mb) > EXACT_REL * max(abs(ma), abs(mb))
            )
    return False


def _ttype(a: _Claim, b: _Claim, cfg: Any, report: Counter) -> str | None:
    """contradict._structured_ttype with an exact compare: scope first, then the polarity-aware conflict, then the
    modality matrix. The recurring-event veto is C-TIME's here."""
    from km.claims import contradict as C

    canon = value_canon.value_canon_enabled(cfg)
    scope = scope_compatibility(
        a.scope,
        b.scope,
        normalize_keys=C._scope_key_normalization_enabled(cfg),
        canon_values=canon,
    )
    if scope != "comparable":
        return classify_pair(a.modality, b.modality, scope_compatible=False)
    if a.value_type != b.value_type:
        report["mixed_type_abstain"] += 1
        return None
    if a.value_type == "boolean":
        # D-IMPL-440: negates records the extractor's denial, not a second NOT operator.
        # Only true/affirms says YES; false/negates is the same NO as false/affirms
        # and true/negates. Unknown values are not a NO, even on a denied statement.
        va = value_canon.canon_boolean_token(a.value_norm)
        vb = value_canon.canon_boolean_token(b.value_norm)
        if va is None or vb is None:
            report["boolean_nontoken_abstain"] += 1
            return None
        if (va and a.polarity == "affirms") == (vb and b.polarity == "affirms"):
            return None
        return classify_pair(a.modality, b.modality, scope_compatible=True)
    differ = _differ(a, b, cfg, report)
    beyond = C._bounds_exceeded(a, b, cfg)
    conflict = False
    if differ is not None:
        if a.polarity == b.polarity:
            conflict = differ
        else:  # "is X" beside "is not X", X at two precisions included
            conflict = not differ or same_at_other_precision(
                a.value_type, a.value_norm, b.value_norm, a.value_raw, b.value_raw
            )
    if not conflict and not beyond:
        return None
    return classify_pair(a.modality, b.modality, scope_compatible=True, bounds_exceeded=beyond)


@dataclass(frozen=True)
class _Pair:
    ttype: str
    key: str
    a: _Claim
    b: _Claim
    single_doc: bool
    one_property: bool
    rests_on: tuple[int, ...]
    #: P2: the alias lever is on and a side's scope collides: held, never judged
    held: str | None = None
    #: the two sub-groups (``unit.Sub.ident``): what a delta touches
    idents: tuple[tuple[str, str], tuple[str, str]] = (("", ""), ("", ""))


_INSIDE = ",q:"


def _inside_one_group(p: _Pair) -> bool:
    """Two numbers of ONE coarse value group (D-IMPL-440)?"""
    return _INSIDE in p.key


#: The code default of ``[contradiction].max_neighbour_comparisons`` (C-2 of DESIGN-CONTRADICT-RETURN r1.2: a cap is
#: visible, finishable and adjustable): how many candidate comparisons of the BOUNDED segments of a subject's walk one job
#: makes (two wordings that may be one property; a class over ``max_group_claims`` sub-groups). What one job leaves is
#: the next continuation job's, never dropped.
NEIGHBOUR_COMPARISONS = 20_000
#: The code default of ``[contradiction].max_ask_pairs``, K (W-2): the pairs left for the verifier one job may hold,
#: whatever job it is (a chain job's full pass included). A STATED bound, not a measured one (E-4: set by the load sweep).
ASK_PAIRS = 64
#: C-6: the degradation the commit records when a lit conflict gate reads dark under a moved identity
DARKENED = "claims.conflict_gates_darkened"
NEIGHBOUR_KEY = "max_neighbour_comparisons"
ASK_KEY = "max_ask_pairs"
#: U-5: the mode key. Off (the return): a chain job runs delta AND the full pass and acts on the full pass; a counter says
#: what the full pass raised or retired that delta had not. On (P5, batched): delta only. In the identity (C-6).
DELTA_ONLY_KEY = "compare_delta_only"

#: THE CAPS (C-2), by the name a partial subject's coverage row and ``km status`` give them. None of them decides a
#: pair (they are out of the plane's identity, ``plane._NOT_DECIDING``): a cap decides how much one job does.
CAP_CLASS = "max_group_claims"
CAP_NEIGHBOURS = NEIGHBOUR_KEY
CAP_PAIRS = "max_group_pairs"
CAP_ASK = ASK_KEY
CAP_ENTITIES = "entity_set_limit"
#: F3 (b): a holder whose facts in other documents this job did not read: its own entity-scoped job finishes it
CAP_PARTLY_READ = "partly_read"
SUBJECT_CAPS = (CAP_CLASS, CAP_NEIGHBOURS, CAP_PAIRS, CAP_ASK)


def neighbour_comparisons(cfg: Any) -> int:
    """``[contradiction].max_neighbour_comparisons`` (C-2), at least 1: every job makes progress."""
    from km.claims import contradict as C

    return max(1, int(C._cfg_section(cfg).get(NEIGHBOUR_KEY, NEIGHBOUR_COMPARISONS)))


def ask_pairs(cfg: Any) -> int:
    """``[contradiction].max_ask_pairs``, K (W-2), at least 1."""
    from km.claims import contradict as C

    return max(1, int(C._cfg_section(cfg).get(ASK_KEY, ASK_PAIRS)))


def delta_only(cfg: Any) -> bool:
    """U-5's mode key (off at the return)."""
    from km.claims import contradict as C

    return C._cfg_section(cfg).get(DELTA_ONLY_KEY) is True


@dataclass(frozen=True)
class Cursor:
    """Where one subject's WALK stands (C-2, W-5). The walk is the subject's candidate comparisons in one fixed order
    (``unit``); ``origin`` is the position its generation started at, ``done`` how many positions from there (wrapping
    at the end) are behind it. A new generation of a subject left partial starts where the last one stood, so a subject
    that keeps changing does not starve its tail."""

    origin: int = 0
    done: int = 0

    def record(self) -> dict[str, Any]:
        return {"origin": self.origin, "done": self.done}

    @classmethod
    def of(cls, rec: Any) -> Cursor | None:
        """A cursor from its record; ``None`` for anything that is not one (the subject then starts again)."""
        if not isinstance(rec, Mapping):
            return None
        try:
            got = cls(int(rec["origin"]), int(rec["done"]))
        except (KeyError, TypeError, ValueError):
            return None
        return got if min(got.origin, got.done) >= 0 else None


START = Cursor()


@dataclass
class _Slice:
    """What one subject's walk did in this job: where it started, how many positions it has, where it stopped."""

    cursor: Cursor
    total: int = 0
    #: ``(the cursor the next job starts from, the cap that stopped this one)``, or None: the walk is done
    stop: tuple[Cursor, str] | None = None


@dataclass
class _Plan:
    """One subject's walk, laid out (``unit``), and what a delta of this job touched."""

    entity: uuid.UUID
    segments: tuple[unit.Segment, ...]
    total: int
    #: the subject's LAYOUT: everything the walk's order and the dark-cell filter read (F1)
    layout: str
    #: claim id -> the sub-groups it is in (value group and in-group point)
    idents: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    #: U-3: the sub-groups the job's own facts touched; None: no document, the full pass only
    touched: set[tuple[str, str]] | None = None
    classes: population.PropertyClasses | None = None
    #: one key, one comparison (``unit.Places``)
    places: unit.Places | None = None


def _ordered(facts: Sequence[_Claim]) -> list[_Claim]:
    """The facts in claim-id order: the classes and their order are then fixed for one generation."""
    return sorted(facts, key=lambda c: c.claim_id)


def _points(members: Sequence[_Claim]) -> list[tuple[str, list[_Claim]]]:
    """D-IMPL-440: a value group's distinct exact points (quantities only), in point order."""
    from km.claims import contradict as C

    by = C._group_by(
        [m for m in members if m.value_type == "quantity"], lambda m: point_key(m.value_norm)
    )
    by.pop(None, None)
    return [(json.dumps(k), by[k]) for k in sorted(by)]


def _cluster(c: _Claim) -> str:
    assert c.cluster_id is not None  # the walk's facts are structured: a cluster each
    return c.cluster_id.hex


def _levers(cfg: Any) -> tuple[bool, bool]:
    """``(normalize_keys, canon_values)``: how ``scope_compatibility`` reads a scope in this run."""
    from km.claims import contradict as C

    return C._scope_key_normalization_enabled(cfg), value_canon.value_canon_enabled(cfg)


def layout_of(
    entity: uuid.UUID, facts: Sequence[_Claim], rd: Reading, gates: plane.Gates, max_group: int
) -> str:
    """F1: the digest of everything a subject's walk reads to lay out its order and to filter its pairs: every field of
    every compared fact and of what the plane reads beside it, the documents' evidence, the subject's links and admission
    cell, every lit gate's reading, and ``max_group_claims`` (the only cap that orders the walk). The levers and the
    category list are in the plane's sha, which the generation carries beside it."""
    fx = []
    for c in _ordered(facts):
        more = rd.facts.get(c.claim_id)
        d = rd.docs.get(c.doc_id)
        fx.append(
            [
                dataclasses.asdict(c),
                None if more is None else dataclasses.asdict(more),
                None if d is None else dataclasses.asdict(d),
            ]
        )
    links = [dataclasses.asdict(x) for x in rd.links.get(entity, [])]
    lit = sorted([list(k), dict(v)] for k, v in gates.lit.items())
    canon = json.dumps(
        [fx, links, rd.cells.get(entity), lit, max_group], sort_keys=True, default=str
    )
    return hashlib.sha256(canon.encode()).hexdigest()


def plan(
    entity: uuid.UUID,
    facts: Sequence[_Claim],
    rd: Reading,
    cfg: Any,
    *,
    added: set[str] | None = None,
) -> _Plan:
    """One subject's walk (``unit``): each property class up to ``max_group_claims`` SUB-GROUPS, then the neighbour pairs
    of classes by size, then the classes over the cap. ``added``: the job's own facts (U-3's N); None = no document."""
    from km.claims import contradict as C

    norm, canon = _levers(cfg)
    max_group = C._max_group(cfg)
    structured = _ordered([c for c in facts if c.value_type != "text" and c.cluster_id is not None])
    classes = population.property_classes(
        structured,
        rd.links.get(entity, []),
        rd.categories,
        wording=lambda c: rd.facts[c.claim_id].wording,
        attribute=lambda c: c.attribute_id,
        names_attribute=lambda c: rd.facts[c.claim_id].names_attribute,
        category=lambda c: rd.facts[c.claim_id].category,
    )
    kw: dict[str, Any] = {"cluster": _cluster, "normalize_keys": norm, "canon_values": canon}
    ordinary, oversized = [], []
    idents: dict[str, set[tuple[str, str]]] = {}
    touched: set[tuple[str, str]] | None = None if added is None else set()
    regrouped = set() if added is None else _regrouped(structured, classes, added, rd, entity)
    for g, members in enumerate(classes.groups):
        seg = unit.class_segment(g, members, points=_points, bounded=False, **kw)
        subs = sum(len(x.subs) for x in seg.left)
        (oversized if subs > max_group else ordinary).append(seg)
        by: dict[str, list[_Claim]] = {}
        for m in members:
            by.setdefault(_cluster(m), []).append(m)
        for token, ms in by.items():
            groups = [(token, ms)] + [(f"{token}|{p}", pm) for p, pm in _points(ms)]
            for gtoken, gms in groups:
                after = unit.split(gtoken, gms, normalize_keys=norm, canon_values=canon)
                for s in after:
                    for m in s.members:
                        idents.setdefault(m.claim_id, set()).add(s.ident)
                if touched is not None and g in regrouped:
                    touched |= {s.ident for s in after}  # N4: the class graph moved under it
                elif touched is not None and added is not None:
                    before = unit.split(
                        gtoken,
                        [m for m in gms if m.claim_id not in added],
                        normalize_keys=norm,
                        canon_values=canon,
                    )
                    touched |= unit.touched(before, after, added)
    neighbours = sorted(
        (
            unit.neighbour_segment(i, j, classes.groups[i], classes.groups[j], **kw)
            for i, j in classes.neighbours
        ),
        key=lambda s: (s.size, s.ga, s.gb),
    )
    segments = (
        *ordinary,
        *neighbours,
        *(dataclasses.replace(s, bounded=True) for s in oversized),
    )
    return _Plan(
        entity,
        segments,
        sum(s.size for s in segments),
        layout_of(entity, structured, rd, rd.gates, max_group),
        idents,
        touched,
        classes,
        unit.Places(segments),
    )


def _regrouped(
    structured: Sequence[_Claim],
    classes: population.PropertyClasses,
    added: set[str],
    rd: Reading,
    entity: uuid.UUID,
) -> set[int]:
    """U-3 (REVIEW-FABLE-r1 of lane s147-p1b, N4 / N4b): the classes whose class graph the job's own facts changed, either
    way: a class that joins facts of two classes of before, both classes of a neighbour pair whose facts of before were
    neither one class nor neighbours, the classes a class of before split into, and those of a neighbour pair of before
    that is no longer one. Every sub-group of such a class is touched: two OLD value groups may meet there for the first
    time, or meet under another kind (one property instead of two wordings)."""
    old = [c for c in structured if c.claim_id not in added]
    if len(old) == len(structured):
        return set()
    before = population.property_classes(
        old,
        rd.links.get(entity, []),
        rd.categories,
        wording=lambda c: rd.facts[c.claim_id].wording,
        attribute=lambda c: c.attribute_id,
        names_attribute=lambda c: rd.facts[c.claim_id].names_attribute,
        category=lambda c: rd.facts[c.claim_id].category,
    )
    was = {c.claim_id: i for i, g in enumerate(before.groups) for c in g}
    near = {frozenset(n) for n in before.neighbours}
    olds = [{was[c.claim_id] for c in g if c.claim_id in was} for g in classes.groups]
    out = {g for g, o in enumerate(olds) if len(o) > 1}
    for i, j in classes.neighbours:
        if (
            olds[i]
            and olds[j]
            and not any(x == y or frozenset((x, y)) in near for x in olds[i] for y in olds[j])
        ):
            out |= {i, j}
    # N4b, the other direction: a class of before now split, or a neighbour relation of before ended (a DIFFERENT link
    # made live by the arrival): every class its old facts are in now is touched, so the rows of what is no longer
    # compared are retired under delta-only
    now = {c.claim_id: g for g, cs in enumerate(classes.groups) for c in cs}
    news = [{now[c.claim_id] for c in g} for g in before.groups]
    near_now = {frozenset(n) for n in classes.neighbours}
    for n in news:
        if len(n) > 1:
            out |= n
    for i, j in before.neighbours:
        if not any(x == y or frozenset((x, y)) in near_now for x in news[i] for y in news[j]):
            out |= news[i] | news[j]
    return out


def _raise(
    blk: unit.Block,
    sa: unit.Sub,
    sb: unit.Sub,
    cfg: Any,
    run: Run,
    gr: GroupGuardReport,
    report: Counter,
) -> _Pair | None:
    """One candidate pair of the unit through contradict's own guards (same span; the two same-document scope guards):
    the raised pair, or None."""
    from km.claims import contradict as C

    ra, rb = sa.pole, sb.pole
    # the guards read the two SUB-GROUPS' facts: what a delta tracks (U-3); the whole value groups would let a fact of
    # another sub-group change a pair no delta of it touches
    ma, mb = list(sa.members), list(sb.members)
    if blk.kind == "inner" and ra.polarity == rb.polarity:
        if same_at_other_precision(
            "quantity", ra.value_norm, rb.value_norm, ra.value_raw, rb.value_raw, ra.quote, rb.quote
        ):
            return None
    ttype = _ttype(ra, rb, cfg, report)
    if ttype is None:
        return None
    if C._same_span_suppression_enabled(cfg) and C._same_span_artifact(ma, mb):
        run.counts["guard.same_span"] += 1
        return None
    single = C._single_document_pair(ma, mb)
    if C._same_doc_scope_mismatch_suppression_enabled(cfg) and ttype == "scope_mismatch" and single:
        gr.same_doc_scope_mismatch_suppressed += 1
        return None
    if ttype != "scope_mismatch" and C.same_doc_scope_subset(ra, rb, ma, mb):
        gr.same_doc_scope_subset_would_suppress += 1
        if C.same_doc_scope_subset_enabled(cfg):
            gr.same_doc_scope_subset_suppressed += 1
            return None
    norm, _canon = _levers(cfg)
    return _Pair(
        ttype,
        unit.key(blk.base, sa, sb),
        ra,
        rb,
        single,
        blk.kind != "neighbour",
        (),
        K.HELD_SCOPE if norm and (sa.collided or sb.collided) else None,
        (sa.ident, sb.ident),
    )


def _shadowed(
    pl: _Plan,
    seg: unit.Segment,
    sa: unit.Sub,
    sb: unit.Sub,
    cfg: Any,
    scratch: tuple[Run, Any, Counter],
    tier: Callable[[_Pair], int] | None = None,
) -> bool:
    """U-1 / P6, ONE KEY, ONE COMPARISON (``unit.Places.stands``): is another candidate of the same two sub-groups the
    one that stands? ``tier``: 0 for a pair in a lit ':act' cell, 1 for a dark one whose row stands, 2 for a dark one
    (the walk's own reading, so a dark twin never takes a lit twin's row: REVIEW-FABLE-r1 N1); None: every raised
    candidate is tier 0 (the full pass of the tests)."""
    if pl.places is None:
        return False
    norm, canon = _levers(cfg)

    def rank(x: unit.Sub, y: unit.Sub, px: unit.Sub, py: unit.Sub, kind: str) -> int | None:
        if not unit.is_pair(x, y, px, py, normalize_keys=norm, canon_values=canon):
            return None
        blk = unit.Block((x,), (y,), px, py, unit.cluster_key(x.group, y.group), kind, 0, 0)
        p = _raise(blk, x, y, cfg, *scratch)
        if p is None:
            return None
        return 0 if tier is None else tier(p)

    return not pl.places.stands(seg, sa, sb, rank)


def _scratch() -> tuple[Run, Any, Counter]:
    """Counters a shadow check may bump and nobody reads."""
    from km.claims import contradict as C

    return Run(), C.GroupGuardReport(), Counter()


def _rests(p: _Pair, blk: unit.Block, pl: _Plan, rd: Reading) -> _Pair:
    """PL-3: the machine links a comparison inside one class rests on."""
    if blk.kind == "neighbour" or pl.classes is None:
        return p
    wa, wb = rd.facts[p.a.claim_id].wording, rd.facts[p.b.claim_id].wording
    return replace(p, rests_on=pl.classes.rests_on(blk.ga, wa, wb))


def _pairs(  # noqa: PLR0913 - see evaluate
    claims: Sequence[_Claim],
    rd: Reading,
    cfg: Any,
    run: Run,
    gr: GroupGuardReport,
    report: Counter,
    heartbeat: Callable[[], None] | None = None,
) -> list[_Pair]:
    """THE FULL PASS of every subject (U-3): every raised pair of the unit, in walk order, de-duplicated by key (the last
    in the order stands, as across a subject's jobs). No cap: the oracle's and the tests' reading."""
    from km.claims import contradict as C

    norm, canon = _levers(cfg)
    out: dict[tuple[str, str], _Pair] = {}
    for entity, facts in sorted(
        C._group_by(list(claims), lambda c: c.entity_id).items(), key=lambda x: str(x[0])
    ):
        if heartbeat is not None:
            heartbeat()
        pl = plan(entity, facts, rd, cfg)
        scratch = _scratch()
        for _pos, seg, blk, off in unit.walk(pl.segments, 0):
            sa, sb = blk.at(off)
            if not unit.is_pair(sa, sb, blk.pa, blk.pb, normalize_keys=norm, canon_values=canon):
                continue
            if _shadowed(pl, seg, sa, sb, cfg, scratch):
                continue
            p = _raise(blk, sa, sb, cfg, run, gr, report)
            if p is not None:
                p = _rests(p, blk, pl, rd)
                out.pop((p.ttype, p.key), None)
                out[(p.ttype, p.key)] = p
    return list(out.values())


# --- D-2 and the evidence -------------------------------------------------------------------------------------------------


def _side(c: _Claim, rd: Reading) -> Side:
    more = rd.facts[c.claim_id]
    norm = c.value_norm
    if c.value_type == "date":
        norm = date_comparison_value(c.value_raw, norm, language=c.language)
    return Side(
        claim_id=c.claim_id,
        doc_id=c.doc_id,
        value_type=c.value_type,
        value_norm=norm,
        value_raw=c.value_raw,
        modality=c.modality,
        polarity=c.polarity,
        scope=c.scope,
        subject_scope=more.subject_scope,
        quote=c.quote,
        char_start=c.char_start,
        char_end=c.char_end,
        multi_valued=rd.categories.multi_valued(more.category),
    )


def evidence_side(
    c: _Claim, docs: Mapping[uuid.UUID, DocMore], surface: str
) -> evidence.EvidenceSide:
    """``surface``: the property's words of the fact. The passage is not handed over: it is no evidence."""
    d = docs[c.doc_id]
    return evidence.EvidenceSide(
        claim_id=c.claim_id,
        doc_id=c.doc_id,
        chunk_id=c.chunk_id,
        language=c.language or "",
        value_type=c.value_type,
        value_norm=c.value_norm,
        value_raw=c.value_raw,
        quote=c.quote,
        scope=c.scope,
        doc_date=d.doc_date,
        version_kept_of=d.version_kept_of,
        title=d.title,
        identifiers=d.identifiers,
        wording=population.qualifier_key(surface),
    )


def _statement(c: _Claim, rd: Reading, passages: Mapping[uuid.UUID, str]) -> verify.Statement:
    return verify.Statement(
        wording=rd.facts[c.claim_id].surface,
        value=c.value_raw,
        conditions=c.scope,
        modality=c.modality,
        polarity=c.polarity,
        quote=c.quote,
        passage=passages.get(c.chunk_id, "") if c.chunk_id is not None else "",
    )


def _known_property(p: _Pair) -> bool:
    """Was the property question closed BEFORE the model was asked? Not where two wordings stand together by a machine's
    link: that link was this very answer, and the pair must find its first verdict again once it is written."""
    return p.one_property and not p.rests_on


def _verdict_key(p: _Pair, root: str, config_sha: str) -> str:
    parts = [
        sorted((p.a.claim_id, p.b.claim_id)),
        sorted(str(c) for c in (p.a.chunk_id, p.b.chunk_id)),
        _known_property(p),
        config_sha,
        root,
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


# --- D-4: the choice of the act ---------------------------------------------------------------------------------------------


def _replaces(j: Judgement) -> tuple[str, str] | None:
    """``(loser, winner)`` where the document evidence names one winner that may win."""
    found = evidence.one_direction(j.replacement)
    if not found:
        return None
    winner = found[0].winner
    loser = j.poles[1] if winner == j.poles[0] else j.poles[0]
    tier = dict(zip(j.poles, j.tiers, strict=True))
    # FR-K6: an informal source never outranks a higher authority
    return None if tier[winner] == 4 and tier[loser] < 4 else (loser, winner)


def choose(j: Judgement, gates: plane.Gates, *, run_id: str, barred: bool = False) -> acts.Act:
    """THE ACT TABLE (1.8.1 D-4, 1.8.4), pure. The caller has checked that the cell's ':act' gate is lit. ``barred``: a
    person has decided this pair's supersession, so M-4 is not open."""
    ev: dict[str, Any] = {
        "run": run_id,
        "by": "model" if j.verdict is not None else "code",
        "chunks": sorted(str(c) for c in j.chunks),
        "docs": sorted(str(d) for d in j.docs),
    }
    if j.verdict_key is not None:
        ev["verdict_key"] = j.verdict_key
    if j.verdict is not None:
        ev["asked_class"] = j.machine_class
        ev["same_property"] = j.same_property
    if j.mask_key is not None:
        ev["mask_key"] = j.mask_key
    if j.rests_on:
        ev["links"] = list(j.rests_on)
    if j.replacement:
        ev["replacement"] = [r.record() for r in j.replacement]
    common: dict[str, Any] = {
        "cell": j.cell,
        "verdict": j.verdict,
        "config_sha": gates.config_sha,
        "engine_root": j.engine_root,
        "link_id": j.rests_on[0] if j.rests_on else None,
    }
    if j.held_reason is not None or j.verdict == "cannot_tell":
        reason = j.held_reason or K.HELD_CANNOT_TELL
        return acts.Act(
            "M-5",
            "held",
            evidence={**ev, "held_reason": reason},
            needs_reeval=reason in K.HELD_FOR_RERUN,
            **common,
        )
    if j.machine_class is not None:
        if j.verdict is not None and not gates.reads(j.cell, "act", j.mask_key):
            # N6: no reading covers the verifier for this kind and these languages: held, never set aside by a model
            return acts.Act("M-5", "held", evidence={**ev, "held_reason": K.HELD_MASK}, **common)
        return acts.Act("M-1", "set_aside", machine_class=j.machine_class, evidence=ev, **common)
    if j.verdict != "genuine":
        raise ContractViolation(
            "conflict plane: a judgement with no class, no verdict and no reason"
        )
    replaces = None if barred else _replaces(j)
    if replaces is not None:
        # what the machine replaces, or would while its gate is dark: the supply of machine replacements (R-147-135)
        ev["replaceable"] = list(replaces)
        if gates.is_lit(j.cell, "supersede"):
            return acts.Act("M-4", "superseded", evidence=ev, supersede=replaces, **common)
    if not gates.is_lit(j.cell, "show"):
        return acts.Act("M-5", "held", evidence={**ev, "held_reason": K.HELD_NOT_SHOWN}, **common)
    if not gates.reads(j.cell, "show", j.mask_key):
        # C-5: the ':show' reading did not cover this kind and these two languages: held, never shown
        return acts.Act("M-5", "held", evidence={**ev, "held_reason": K.HELD_MASK}, **common)
    if j.tiers[0] != j.tiers[1]:
        lead = (
            j.poles[0]
            if authority_weight(j.tiers[0]) > authority_weight(j.tiers[1])
            else j.poles[1]
        )
        return acts.Act("M-3", "preferred", evidence={**ev, "preferred": lead}, **common)
    return acts.Act("M-2", "disclosed", evidence=ev, **common)


# --- prepare ------------------------------------------------------------------------------------------------------------------


def generation_of(config_sha: str | None, layout: str | None) -> str:
    """A subject's GENERATION (W-3): the plane's identity and the subject's LAYOUT (:func:`layout_of`; F1). Anything that
    would move a pair to another place of the walk, add or take one away, or change which pairs a dark cell filters moves
    it."""
    return hashlib.sha256(
        json.dumps([config_sha, layout], separators=(",", ":")).encode()
    ).hexdigest()


def _generations(
    plans: Mapping[uuid.UUID, _Plan], run: Run, prior: Mapping[uuid.UUID, Any]
) -> None:
    """Each subject's GENERATION and where its walk starts. A continuation job of another generation starts the subject
    again (W-3); a new generation of a subject left partial starts at the place the last one stood (W-5, the cursor
    wraps); a chain pass of the subject's own partial generation starts at that generation's origin."""
    for entity in sorted({*run.continuing, *plans}, key=str):
        pl = plans.get(entity)
        gen = generation_of(run.config_sha, run.layouts.get(entity))
        run.generation[entity] = gen
        total = pl.total if pl is not None else 0
        if entity in run.continuing:
            if run.continuing[entity] == gen:
                continue
            was = run.cursors.pop(entity, START)
            run.continuing.pop(entity)
            run.counts["continuation.restarted"] += 1
            run.cursors[entity] = Cursor((was.origin + was.done) % total if total else 0, 0)
            continue
        row = prior.get(entity)
        cur = None if row is None or row.state != "partial" else Cursor.of(row.cursor)
        if row is None or cur is None:
            continue
        if row.generation == gen:
            run.cursors[entity] = Cursor(cur.origin, 0)
        elif total:
            run.cursors[entity] = Cursor((cur.origin + cur.done) % total, 0)


def evaluate(  # noqa: PLR0913 - one stage's reading; every argument is one of its inputs
    conn: Connection,
    claims: Sequence[_Claim],
    *,
    cfg: Any,
    llm: Any,
    entity_ids: Sequence[uuid.UUID],
    entity_claim_counts: Mapping[str, int],
    existing_tension_keys: set[tuple[str, str]],
    run: Run,
    group_report: GroupGuardReport,
    canon_report: Counter,
    release_read_txn: Callable[[], None] | None = None,
    heartbeat: Callable[[], None] | None = None,
    screen: Callable[[str], str | None] = verify.screen,
    job_doc: uuid.UUID | None = None,
) -> tuple[list[_TensionCandidate], int]:
    """D-1 .. D-3 over ``claims``: the tension candidates, each with its Judgement, and the rationale calls made. The
    read transaction is released before the first model call (D-IMPL-205). ``job_doc``: the chain job's document, whose
    facts are U-3's N (delta); None for a job with no document (the full pass alone)."""
    from km.claims import contradict as C
    from km.graph.conflicts import coverage

    release = release_read_txn or (lambda: None)
    rd = read(conn, claims, entity_ids, cfg)
    run.config_sha = run.prepared_sha = rd.gates.config_sha
    run.complete = _without_facts(conn, entity_ids, {c.entity_id for c in claims})
    run.partly_read = _partly_read(conn, claims)
    prior = coverage.rows_of(conn, entity_ids)
    release()
    run.caps = coverage.limits(cfg)
    by_entity = C._group_by(list(claims), lambda c: c.entity_id)
    plans: dict[uuid.UUID, _Plan] = {}
    max_group = C._max_group(cfg)
    # N3b: under delta-only, a chain job that finds its subject PARTIAL walks it whole (its delta alone must never write
    # it COMPLETE over a window an earlier job left to a continuation)
    whole = {e for e, r in prior.items() if r.state == "partial"} if delta_only(cfg) else set()
    for entity in entity_ids:
        facts = by_entity.get(entity, [])
        added = (
            None
            if job_doc is None or entity in whole
            else {c.claim_id for c in facts if c.doc_id == job_doc}
        )
        pl = plan(entity, facts, rd, cfg, added=added)
        run.layouts[entity] = pl.layout
        if pl.total or facts:
            plans[entity] = pl
    for entity in run.continuing:
        run.layouts.setdefault(entity, layout_of(entity, [], rd, rd.gates, max_group))
    _generations(plans, run, prior)
    run.started = dict(run.cursors)
    run.delta_only = delta_only(cfg) and job_doc is not None
    for c in claims:
        if c.value_type != "text" and c.cluster_id is not None:
            cell = plane.pair_cell(rd.cells.get(c.entity_id), c.language, c.language)
            if not rd.gates.is_lit(cell, "act"):
                run.dark_facts.setdefault(c.entity_id, Counter())[f"dark.{cell}"] += 1
    gr = group_report
    gr.max_group_pairs, gr.max_group_rationales = (
        C._max_group_pairs(cfg),
        C._max_group_rationales(cfg),
    )
    typed = _walk(plans, rd, cfg, run, gr, canon_report, existing_tension_keys, heartbeat)
    _close_slices(run)

    # the second read: what a person has decided of the pairs that are left, and the passages the model will be given
    run.decided = _decided_pairs(conn, [t[0] for t in typed])
    passages = read_passages(
        conn,
        [
            x
            for p, cell, cls, _f in typed
            if cell is not None
            and cls is None
            and p.held is None
            and (p.ttype, p.key) not in run.decided
            for x in (p.a.chunk_id, p.b.chunk_id)
        ],
    )
    release()

    judged = _judge(
        typed, rd, passages, cfg=cfg, llm=llm, run=run, heartbeat=heartbeat, screen=screen
    )
    return _candidates(
        typed, judged, rd, cfg, llm, entity_claim_counts, existing_tension_keys, run, gr, heartbeat
    )


def _positions(pl: _Plan, cur: Cursor) -> Iterable[tuple[int, int, unit.Segment, unit.Block, int]]:
    """``(walked, position, segment, block, offset)`` from the cursor on: positions ``origin`` .. the end, then 0 ..
    ``origin`` (W-5)."""
    total = pl.total
    if total == 0:
        return
    origin = cur.origin % total
    first = origin + cur.done
    if first < total:
        for pos, seg, blk, off in unit.walk(pl.segments, first):
            yield pos - origin, pos, seg, blk, off
    for pos, seg, blk, off in unit.walk(pl.segments, max(0, first - total)):
        if pos >= origin:
            return
        yield total - origin + pos, pos, seg, blk, off


def _walk(  # noqa: PLR0912, PLR0913, PLR0915 - one job's walk over its subjects; every argument is one of its inputs
    plans: Mapping[uuid.UUID, _Plan],
    rd: Reading,
    cfg: Any,
    run: Run,
    gr: GroupGuardReport,
    report: Counter,
    existing: set[tuple[str, str]],
    heartbeat: Callable[[], None] | None,
) -> list[tuple[_Pair, str | None, str | None, tuple[evidence.Replacement, ...]]]:
    """C-2, W-2: each subject's walk from its cursor, typed by code as it goes, until it ends or a bound of this job stops
    it: ``max_group_pairs`` pairs written a subject, ``max_neighbour_comparisons`` candidates of its bounded segments, and
    K (``max_ask_pairs``) pairs left for the verifier IN THE WHOLE JOB, the chain job's full pass included (N3). A stopped
    subject is PARTIAL with its cursor; nothing is dropped. A pair whose cell's ':act' gate is dark is counted and takes no
    place in a window. Under delta-only (U-5) a chain job keeps the pairs its own facts touched."""
    from km.claims import contradict as C

    norm, canon = _levers(cfg)
    k_ask, max_pairs, budget = ask_pairs(cfg), C._max_group_pairs(cfg), neighbour_comparisons(cfg)
    today = date.today()
    asked = 0
    typed: list = []
    scratch = _scratch()
    for entity in sorted(plans, key=str):
        pl = plans[entity]

        def tier(p: _Pair, entity: uuid.UUID = entity) -> int:
            cell = plane.pair_cell(rd.cells.get(entity), p.a.language, p.b.language)
            if rd.gates.is_lit(cell, "act"):
                return 0
            return 1 if _refreshable((p.ttype, p.key), existing, rd) else 2

        if heartbeat is not None:
            heartbeat()
        cur = run.cursors.get(entity, START)
        sl = run.slices[entity] = _Slice(cur, pl.total)
        taken = spent = asked_here = 0
        out: dict[tuple[str, str], tuple] = {}
        dark_pairs: dict[str, set[str]] = {}
        for walked, _pos, seg, blk, off in _positions(pl, cur):
            if seg.bounded:
                if spent >= budget and walked > cur.done:
                    sl.stop = (
                        Cursor(cur.origin, walked),
                        CAP_NEIGHBOURS if seg.kind == "neighbour" else CAP_CLASS,
                    )
                    break
                spent += 1
            sa, sb = blk.at(off)
            if not unit.is_pair(sa, sb, blk.pa, blk.pb, normalize_keys=norm, canon_values=canon):
                continue
            if _shadowed(pl, seg, sa, sb, cfg, scratch, tier):
                continue  # one key, one comparison: another candidate of these two sub-groups stands
            touched = pl.touched is None or sa.ident in pl.touched or sb.ident in pl.touched
            if run.delta_only and not touched:
                continue
            p = _raise(blk, sa, sb, cfg, run, gr, report)
            if p is None:
                continue
            p = _rests(p, blk, pl, rd)
            cell = plane.pair_cell(rd.cells.get(entity), p.a.language, p.b.language)
            key = (p.ttype, p.key)
            if rd.gates.is_lit(cell, "act"):
                if p.held is not None:
                    item: tuple = (p, cell, None, ())
                else:
                    found = evidence.find_replacement(
                        evidence_side(p.a, rd.docs, rd.facts[p.a.claim_id].surface),
                        evidence_side(p.b, rd.docs, rd.facts[p.b.claim_id].surface),
                        today=today,
                    )
                    cls = type_pair(
                        _side(p.a, rd),
                        _side(p.b, rd),
                        ttype=p.ttype,
                        replaced=bool(evidence.one_direction(found)),
                    )
                    item = (p, cell, cls, found)
                to_ask = item[2] is None and p.held is None and not _answered(p, cell, rd)
            elif _refreshable(key, existing, rd):
                item, to_ask = (
                    (p, None, None, ()),
                    False,
                )  # an existing row of an uncertified cell: refreshed as today
            else:
                run.cells.add(cell)
                run.counts[f"raised.{cell}"] += 1
                run.counts[f"act_gate_dark.{cell}"] += 1
                own = {
                    plane.pair_cell(rd.cells.get(entity), c.language, c.language)
                    for c in (p.a, p.b)
                }
                if own != {cell}:
                    # F3 (a): a pair of two languages is another cell than either fact's own: it is named so that its
                    # gate lit later reads the subject OWED
                    dark_pairs.setdefault(cell, set()).update((p.a.claim_id, p.b.claim_id))
                continue
            if 0 < max_pairs <= taken:
                sl.stop = (Cursor(cur.origin, walked), CAP_PAIRS)
                break
            if to_ask and asked >= k_ask:
                sl.stop = (Cursor(cur.origin, walked), CAP_ASK)
                break
            run.cells.add(cell)
            run.counts[f"raised.{cell}"] += 1
            taken += 1
            asked += int(to_ask)
            asked_here += int(to_ask)
            if not touched:
                poles = rd.standing.get(key)
                if poles is None or set(poles) != {p.a.claim_id, p.b.claim_id}:
                    run.counts["full_only.raised"] += (
                        1  # U-5: what delta alone would not have raised
                    )
            out.pop(key, None)
            out[key] = item
        if sl.stop is not None and run.delta_only and pl.touched is not None:
            # REVIEW-FABLE-r1 N3: a continuation has no document, so it cannot carry this job's delta: it walks the
            # subject whole from its generation's start, and its union covers every standing row it may retire
            sl.stop = (Cursor(cur.origin, 0), sl.stop[1])
        peaks = run.peaks.setdefault(entity, {})
        peaks[CAP_PAIRS] = max(peaks.get(CAP_PAIRS, 0), taken)
        peaks[CAP_ASK] = max(peaks.get(CAP_ASK, 0), asked_here)  # L11: K's progress on this subject
        peaks[CAP_CLASS] = max(
            (sum(len(g.subs) for g in s.left) for s in pl.segments if s.kind == "class"), default=0
        )
        peaks[CAP_NEIGHBOURS] = sum(s.size for s in pl.segments if s.bounded)
        if sl.stop is not None:
            run.counts[f"window.{sl.stop[1]}"] += 1
            log.warning(
                "conflict plane: entity=%s %s stopped this job's walk at %d of %d: continued by its continuation job",
                entity,
                sl.stop[1],
                sl.stop[0].done,
                pl.total,
            )
        if pl.touched is not None:
            run.untouched |= _untouched(pl, rd, entity)
        for cell, ids in dark_pairs.items():
            got = run.dark_facts.setdefault(entity, Counter())
            got[f"dark.{cell}"] = max(got[f"dark.{cell}"], len(ids))
        typed += out.values()
    run.counts["asked_pairs"] += asked
    return typed


def _answered(p: _Pair, cell: str, rd: Reading) -> bool:
    """Does an unreverted act already hold the verdict for exactly this question (``_judge`` reuses it, no call)? Such a
    pair costs the verifier nothing, so K does not count it (W-2)."""
    root = rd.gates.engine_root(cell)
    return root is not None and _verdict_key(p, root, rd.gates.config_sha) in rd.verdicts


def _untouched(pl: _Plan, rd: Reading, entity: uuid.UUID) -> set[tuple[str, str]]:
    """The subject's standing rows a delta did not touch: every pole still here, in no sub-group the job's facts
    touched. Delta-only retires none of them; the full pass counts what it retires of them (U-5)."""
    out = set()
    for k, poles in rd.standing_of.get(entity, {}).items():
        if all(p in pl.idents for p in poles) and not any(
            i in (pl.touched or set()) for p in poles for i in pl.idents[p]
        ):
            out.add(k)
    return out


def _decided_pairs(conn: Connection, pairs: Sequence[_Pair]) -> set[tuple[str, str]]:
    """The raised pairs a person has decided, under their own row or under any other."""
    if not pairs:
        return set()
    out = set(read_persons(conn, ((p.ttype, p.key) for p in pairs)))
    decisions = decided.load(
        conn, {p.a.entity_id for p in pairs}, (c.claim_id for p in pairs for c in (p.a, p.b))
    )
    return out | {
        (p.ttype, p.key)
        for p in pairs
        if decisions.row_of((p.a.claim_id, p.b.claim_id)) is not None
    }


def _close_slices(run: Run) -> None:
    """After the walk: each subject's next cursor (C-2). A subject is COMPLETE in this run only when the run walked it
    from its generation's start and nothing stopped it; a subject a continuation finished is complete by its generation's
    union (``km.graph.conflicts.coverage``), never by one window."""
    for entity, sl in run.slices.items():
        if sl.stop is not None:
            run.next[entity] = sl.stop
            run.complete.discard(entity)
        elif sl.cursor.done == 0 and entity not in run.partly_read:
            run.complete.add(entity)


def _judge(  # noqa: PLR0913 - see evaluate
    typed: list,
    rd: Reading,
    passages: Mapping[uuid.UUID, str],
    *,
    cfg: Any,
    llm: Any,
    run: Run,
    heartbeat: Callable[[], None] | None,
    screen: Callable[[str], str | None],
) -> dict[tuple[str, str], Judgement]:
    """D-3 for the pairs code left: an earlier verdict on the same question is reused, the rest is asked behind the
    serve screen."""
    out: dict[tuple[str, str], Judgement] = {}
    ask: list[tuple[_Pair, str, Judgement]] = []
    for p, cell, cls, found in typed:
        if cell is None or (p.ttype, p.key) in run.decided:
            continue
        base = Judgement(
            cell=cell,
            poles=(p.a.claim_id, p.b.claim_id),
            tiers=(p.a.authority_tier, p.b.authority_tier),
            chunks=tuple({c for c in (p.a.chunk_id, p.b.chunk_id) if c is not None}),
            docs=tuple({p.a.doc_id, p.b.doc_id}),
            machine_class=cls,
            replacement=found,
            rests_on=p.rests_on,
            entity_id=p.a.entity_id,
            mask_key=mask.key(p.a.value_type, p.a.language, p.b.language),
        )
        if p.held is not None:
            run.counts[f"held.{p.held}"] += 1
            out[(p.ttype, p.key)] = _with(base, held_reason=p.held)
        elif cls is not None:
            run.counts[f"typed.{cls}"] += 1
            out[(p.ttype, p.key)] = base
        else:
            ask.append((p, cell, base))
    if not ask:
        return out

    model = generate_model(cfg)
    live: str | None = None
    screened = False
    questions: list[verify.Question] = []
    for p, cell, base in ask:
        root = rd.gates.engine_root(cell)
        if root is None:
            out[(p.ttype, p.key)] = _with(base, held_reason=K.HELD_SERVE)
            continue
        vkey = _verdict_key(p, root, rd.gates.config_sha)
        prior = rd.verdicts.get(vkey)
        if prior is not None:
            run.counts["verdict.reused"] += 1
            out[(p.ttype, p.key)] = _judged(base, p, prior, root, vkey, rd)
            continue
        if not screened:
            live, screened = screen(model), True
            run.engine_root = live
        if live != root:
            out[(p.ttype, p.key)] = _with(base, held_reason=K.HELD_SERVE, engine_root=live)
            continue
        questions.append(
            verify.Question(
                f"{p.ttype}|{p.key}",
                cell,
                _statement(p.a, rd, passages),
                _statement(p.b, rd, passages),
                _known_property(p),
            )
        )
    got = verify.ask_all(llm, questions, model=model, heartbeat=heartbeat)
    run.counts["verdict.asked"] += len(got)
    for p, cell, base in ask:
        v = got.get(f"{p.ttype}|{p.key}")
        if v is None:
            continue
        root = rd.gates.engine_root(cell) or ""
        out[(p.ttype, p.key)] = _judged(
            base, p, v, root, _verdict_key(p, root, rd.gates.config_sha), rd
        )
    for j in out.values():
        run.counts[f"verdict.{j.verdict or j.held_reason or 'code'}"] += 1
    return out


def _with(j: Judgement, **kw: Any) -> Judgement:
    return replace(j, **kw)


def _judged(
    base: Judgement, p: _Pair, v: verify.Verdict, root: str, vkey: str, rd: Reading
) -> Judgement:
    if v.verdict is None:
        return _with(base, held_reason=K.HELD_VERIFIER, engine_root=root)
    link = None
    if not p.one_property:
        fa, fb = rd.facts[p.a.claim_id], rd.facts[p.b.claim_id]
        group = rd.categories.group(fa.category) or rd.categories.group(fb.category) or ""
        (a, b) = sorted((fa.wording, fb.wording))
        link = (a, b, group)
    return _with(
        base,
        verdict=v.verdict,
        machine_class=v.machine_class,
        same_property=v.same_property,
        engine_root=root,
        verdict_key=vkey,
        ask_link=link,
    )


def _candidates(  # noqa: PLR0913 - see evaluate
    typed: list,
    judged: Mapping[tuple[str, str], Judgement],
    rd: Reading,
    cfg: Any,
    llm: Any,
    entity_claim_counts: Mapping[str, int],
    existing: set[tuple[str, str]],
    run: Run,
    gr: GroupGuardReport,
    heartbeat: Callable[[], None] | None,
) -> tuple[list[_TensionCandidate], int]:
    """The rows to upsert. The rationale call is made for a NEW row a reader may see, and for no other (1.8.2)."""
    from km.claims import contradict as C
    from km.common.fanout import run_fanout

    out: list[_TensionCandidate] = []
    pending: list[tuple[int, str, list[_Claim]]] = []
    per_entity: Counter = Counter()
    for p, _cell, _cls, _found in typed:
        key = (p.ttype, p.key)
        j = judged.get(key)
        poles = [p.a, p.b]
        new = key not in existing
        his = key in run.decided
        rationale = ""
        act = None if j is None else choose(j, rd.gates, run_id=run.run_id)
        if act is not None and act.evidence.get("preferred") == p.b.claim_id:
            poles.reverse()  # M-3: the higher tier leads
        if new and not his:
            if act is None or act.state in ("disclosed", "preferred", "superseded"):
                if 0 < gr.max_group_rationales <= per_entity[p.a.entity_id]:
                    rationale = C._capped_rationale(p.ttype)
                    gr.rationale_calls_capped += 1
                else:
                    per_entity[p.a.entity_id] += 1
                    pending.append((len(out), p.ttype, poles))
            elif act.state == "set_aside" and act.machine_class is not None:
                rationale = K.class_rationale(p.ttype, act.machine_class)
            else:
                rationale = K.held_rationale(p.ttype)
        out.append(
            C._TensionCandidate(
                ttype=p.ttype,
                dedupe_key=p.key,
                entity_ids=[str(p.a.entity_id)],
                pole_claims=[c.claim_id for c in poles],
                impact=impact(
                    [authority_weight(p.a.authority_tier), authority_weight(p.b.authority_tier)],
                    entity_claim_counts.get(str(p.a.entity_id), 0),
                    C._newest(p.a, p.b),
                ),
                rationale=rationale,
                is_new=new,
                supersession=None,  # no suggestion is filed for a person while the acts are on
                judgement=j,
            )
        )
    if pending:
        width = C._rationale_width(cfg)
        texts = run_fanout(
            pending,
            lambda it: C._make_rationale(llm, cfg, it[1], it[2]),
            k=width,
            on_tick=heartbeat,
        )
        for (i, _t, _p), body in zip(pending, texts, strict=True):
            out[i].rationale = body
        gr.rationale_width, gr.rationale_max_in_flight = width, min(width, len(pending))
    return out, len(pending)


# --- commit --------------------------------------------------------------------------------------------------------------------

_POLES_SQL = text(
    "SELECT claim_id, superseded_by, entity_id FROM km.claims WHERE claim_id = ANY(CAST(:p AS text[]))"
)


def _changed(conn: Connection, j: Judgement, row: acts.TensionRow) -> bool:
    """Has a pole gone, moved to another subject, or been superseded (but by the act that stands) since prepare?"""
    got = {r.claim_id: r for r in conn.execute(_POLES_SQL, {"p": list(j.poles)})}
    if set(got) != set(j.poles) or len({r.entity_id for r in got.values()}) != 1:
        return True
    stands = {p.pair for p in acts.standing_pointers(conn, row.tension_id)}
    return any(
        r.superseded_by is not None and (c, r.superseded_by) not in stands for c, r in got.items()
    )


def _link(conn: Connection, j: Judgement, gates: plane.Gates) -> tuple[int | None, bool]:
    """PL-3: the property link an act on two wordings rests on, written when none says the same. ``(link, new)``. Only
    under the cell's link switch (P-9), never over a person's link."""
    if j.ask_link is None or j.same_property is None or not gates.links(j.cell):
        return None, False
    a, b, group = j.ask_link
    verdict = {"yes": "same", "no": "different", "unclear": "unsure"}[j.same_property]
    key = {"e": str(j.entity_id), "la": a[0], "sa": a[1], "lb": b[0], "sb": b[1]}
    for r in conn.execute(
        text(
            "SELECT link_id, verdict, actor FROM km.property_links WHERE entity_id = CAST(:e AS uuid)"
            " AND language_a = :la AND norm_surface_a = :sa AND language_b = :lb AND norm_surface_b = :sb"
            " AND reverted_by IS NULL ORDER BY (actor <> 'machine') DESC, link_id DESC"
        ),
        key,
    ).all():
        if r.actor != "machine":
            return None, False
        if r.verdict == verdict:
            return int(r.link_id), False
    link = conn.execute(
        text(
            "INSERT INTO km.property_links (entity_id, language_a, norm_surface_a, language_b, norm_surface_b,"
            " category_group, verdict, config_sha, engine_root, evidence, evidence_chunk_ids, actor)"
            " VALUES (CAST(:e AS uuid), :la, :sa, :lb, :sb, :g, :v, :cfg, :root, CAST(:ev AS jsonb),"
            " CAST(:ch AS uuid[]), 'machine') RETURNING link_id"
        ),
        {
            **key,
            "g": group,
            "v": verdict,
            "cfg": gates.config_sha,
            "root": j.engine_root,
            "ev": json.dumps({"poles": sorted(j.poles)}),
            "ch": [str(c) for c in j.chunks],
        },
    ).scalar_one()
    return int(link), True


def settle(  # noqa: PLR0913 - the row, what was read of it, and what stands now
    conn: Connection,
    tension_id: uuid.UUID,
    j: Judgement | None,
    gates: plane.Gates,
    run: Run,
    decisions: decided.Decisions,
) -> str:
    """Bring ONE upserted tension to its machine state. Returns an outcome word (counted in the run's record).
    ``decisions``: what persons have decided, read under the subjects' locks."""
    run.raised.add(tension_id)
    if j is None:
        return "refreshed"
    row = acts.lock_tension(conn, tension_id)
    if row is None or row.person:
        return "left_to_the_person"
    if decisions.row_of(j.poles) not in (None, tension_id):
        _retire(conn, row, K.RETRACT_DECIDED, run, gates)
        return "decided_by_a_person"
    if not gates.is_lit(j.cell, "act"):
        # the gate went dark between the reading and now: hold, show nothing, judge again when it is lit
        j = _with(j, held_reason=K.HELD_GATE)
    elif _changed(conn, j, row):
        j = _with(j, held_reason=K.HELD_POLE_CHANGED)
    barred = bool(j.replacement) and decisions.bars(j.poles)
    act = choose(j, gates, run_id=run.run_id, barred=barred)
    if act.evidence.get("held_reason") == K.HELD_MASK and j.entity_id is not None:
        run.mask_held[j.entity_id] += 1
    # N6: a link is the verifier's answer; under an ':act' reading that did not cover the pair's key it is not written
    covered = j.held_reason is None and gates.reads(j.cell, "act", j.mask_key)
    link, new = _link(conn, j, gates) if covered else (None, False)
    if link is not None:
        act = replace(act, link_id=link, new_link=new)
    standing = None
    if row.act_id is not None:
        standing = conn.execute(
            text("SELECT evidence ->> 'signature' FROM km.conflict_acts WHERE act_id = :a"),
            {"a": row.act_id},
        ).scalar_one_or_none()
    # a re-extraction takes a pointer off and brings the same fact back: the act then says the same and has to be
    # written again, or the pair would read superseded with no pointer
    whole = act.supersede is None or act.supersede in {
        p.pair for p in acts.standing_pointers(conn, tension_id)
    }
    if whole and standing == act.signature(row.pole_claims):
        if row.values["needs_reeval"] != act.needs_reeval:  # the upsert has just cleared it
            conn.execute(
                text("UPDATE km.tensions SET needs_reeval = :n WHERE tension_id = :t"),
                {"n": act.needs_reeval, "t": tension_id},
            )
        return "unchanged"
    if acts.write_act(conn, row, act) is None:
        # the loser already carries another pointer: not ours to move
        act = choose(j, gates, run_id=run.run_id, barred=True)
        acts.write_act(conn, row, act)
    return f"{act.act}.{act.state}"


#: The rows the plane answers for: one with a machine state, and one a machine's revert has left with none (an act row names
#: it, nothing retracted it): neither may be left waiting for a person when its pair is gone.
_STANDING_SQL = text(
    "SELECT t.tension_id, t.pole_claims, t.ttype::text AS ttype, t.dedupe_key FROM km.tensions t WHERE t.entity_ids && CAST(:e AS uuid[])"
    " AND t.retracted_at IS NULL AND (t.machine_state IS NOT NULL"
    " OR EXISTS (SELECT 1 FROM km.conflict_acts a WHERE a.tension_id = t.tension_id)) ORDER BY t.tension_id"
)
_LIVE_SQL = text(
    "SELECT count(*) FROM km.claims WHERE claim_id = ANY(CAST(:c AS text[])) AND superseded_by IS NULL"
    " AND NOT advisory AND hidden_by = '{}'::text[]"
)


def _holds(conn: Connection, tension_id: uuid.UUID) -> bool:
    """Does the row's supersession still hold: a pointer stands, and every fact that replaced another is itself on the
    surfaces? A winner that was hidden, turned advisory or superseded would leave neither value there."""
    winners = {p.winner for p in acts.standing_pointers(conn, tension_id)}
    return bool(winners) and conn.execute(_LIVE_SQL, {"c": sorted(winners)}).scalar_one() == len(
        winners
    )


def retire_unraised(
    conn: Connection, gates: plane.Gates, run: Run, decisions: decided.Decisions
) -> int:
    """M-6 for the pairs this run did NOT raise although every fact of their entity was compared: the two statements
    no longer conflict (a fact was hidden, held, corrected, moved to another subject or removed), or a person has decided
    them under another row. The tension is retracted and the plane's earlier act undone. Two kinds are expected not to
    rise and stay as they are: a superseded pair while its supersession holds (:func:`_holds`), and two PROPERTIES
    (C-PROP), which a recorded DIFFERENT keeps out of the comparison."""
    n = 0
    for r in conn.execute(_STANDING_SQL, {"e": sorted(str(e) for e in run.complete)}).all():
        if r.tension_id in run.raised:
            continue
        spared = (r.ttype, r.dedupe_key) in run.untouched
        if spared and run.delta_only:
            continue  # U-5: a row no fact of this job's delta touched stands under delta-only
        row = acts.lock_tension(conn, r.tension_id)
        if row is None or row.person or row.values["retracted_at"] is not None:
            continue
        cell = acts.cell_of_row(conn, row)
        if not gates.is_lit(cell, "act"):
            continue
        his = decisions.row_of(row.pole_claims) not in (None, row.tension_id)
        poles = {p.claim_id: p for p in conn.execute(_POLES_SQL, {"p": list(row.pole_claims)})}
        together = (
            len(poles) == len(row.pole_claims) and len({p.entity_id for p in poles.values()}) == 1
        )
        if (
            together
            and not his
            and (
                row.values["machine_class"] == K.C_PROP
                or (row.state == "superseded" and _holds(conn, row.tension_id))
            )
        ):
            continue
        reason = (
            K.RETRACT_DECIDED
            if his
            else K.RETRACT_PAIR_GONE
            if len(poles) == len(row.pole_claims)
            else K.RETRACT_POLE_REMOVED
        )
        if _retire(conn, row, reason, run, gates):
            n += 1
            if spared:
                run.counts["full_only.retired"] += 1  # U-5: what delta alone would not have retired
    return n


def _retire(
    conn: Connection, row: acts.TensionRow, reason: str, run: Run, gates: plane.Gates
) -> bool:
    """Retract one row of the plane's; a value whose pointer goes with it is back on the surfaces, and what it conflicts
    with now is the next run's (``run.freed``)."""
    freed = acts.standing_pointers(conn, row.tension_id)
    got = acts.retract(
        conn, row, reason=reason, trigger=f"run.{run.run_id}", config_sha=gates.config_sha
    )
    if got is not None and freed:
        run.freed |= acts.subjects_of(conn, row)
    return got is not None


class Commit:
    """The plane's half of contradict's commit: the caller holds the subjects' advisory locks and asks :meth:`passes_over`
    BEFORE it upserts a row. The gates are read once, under the lock a gate change takes, so no act outlives the gate that
    allowed it; what persons have decided is read once, under the row locks of every tension such a decision may stand
    on (``decided.lock``)."""

    def __init__(
        self,
        conn: Connection,
        run: Run,
        *,
        entity_ids: Iterable[uuid.UUID],
        pairs: Iterable[tuple[str, str, Sequence[str]]] = (),
        cfg: Any = None,
    ) -> None:
        """``pairs``: ``(ttype, dedupe key, the two facts)`` of every pair about to be written."""
        acts.lock_gates(conn)
        self.conn, self.run, self.gates, self.cfg = conn, run, plane.read_gates(conn, cfg), cfg
        run.config_sha = self.gates.config_sha
        rows = list(pairs)
        subjects = {*entity_ids, *run.complete}
        standing = conn.execute(_STANDING_SQL, {"e": sorted(str(e) for e in run.complete)}).all()
        facts = {p for _t, _k, poles in rows for p in poles}
        facts |= {p for r in standing for p in r.pole_claims}
        decided.lock(conn, subjects, facts)
        self.decisions = decided.load(conn, subjects, facts)
        self._own = read_persons(conn, ((t, k) for t, k, _p in rows))

    def moved(self) -> set[uuid.UUID]:
        """F1 / C-4: the subjects whose generation moved between prepare and now, read again under their locks (the
        caller holds them): another plane sha, or another layout (a fact, a link, a gate, a cell, a document's evidence,
        ``max_group_claims``). Nothing is written for such a subject in this commit, nothing of it is retired, and it is
        queued again: a job prepared before another's commit never overwrites or retires what that one raised."""
        run = self.run
        subjects = sorted(run.layouts, key=str)
        if not subjects or run.load is None:
            return set()
        if run.prepared_sha is not None and run.prepared_sha != self.gates.config_sha:
            got = set(subjects)
        else:
            now = layouts_now(self.conn, run, subjects, self.gates, self.cfg)
            got = {e for e in subjects if now.get(e) != run.layouts[e]}
        run.counts["moved"] += len(got)
        return got

    def passes_over(self, cand: _TensionCandidate) -> bool:
        """Has a person decided this pair? Then no row is written for it: his own is refreshed, as the engine has always
        refreshed what it found, and a row the machine had for the same two statements is retracted."""
        key = (cand.ttype, cand.dedupe_key)
        his = self._own.get(key) or self.decisions.row_of(cand.pole_claims)
        if his is None:
            return key in self.run.decided
        self.run.counts["decided_by_a_person"] += 1
        self.run.raised.add(his)
        _refresh_his(self.conn, his, cand)
        other = self.conn.execute(
            text(
                "SELECT tension_id FROM km.tensions WHERE ttype = CAST(:t AS km.tension_type) AND dedupe_key = :k"
                " AND tension_id <> :his AND retracted_at IS NULL"
            ),
            {"t": cand.ttype, "k": cand.dedupe_key, "his": his},
        ).scalar_one_or_none()
        row = None if other is None else acts.lock_tension(self.conn, other)
        if row is not None and not row.person:
            self.run.raised.add(row.tension_id)
            if _retire(self.conn, row, K.RETRACT_DECIDED, self.run, self.gates):
                self.run.counts["act.retired"] += 1
        return True

    def settle(self, tension_id: uuid.UUID, j: Judgement | None) -> None:
        got = settle(self.conn, tension_id, j, self.gates, self.run, self.decisions)
        self.run.counts[f"act.{got}"] += 1

    def cover(
        self,
        *,
        raised_by_subject: Mapping[uuid.UUID, set[uuid.UUID]],
        facts: Mapping[uuid.UUID, int],
        not_checked: Mapping[uuid.UUID, Counter],
        subjects: Iterable[uuid.UUID] = (),
        left_base: Sequence[uuid.UUID] = (),
        skip: Iterable[uuid.UUID] = (),
        moved: Iterable[uuid.UUID] = (),
    ) -> None:
        """C-1 / C-2: the subjects' coverage rows and their continuation jobs; the base subjects ``entity_set_limit`` left
        out of this job, queued as jobs of their own below the chain's (a document is split, never truncated); and the
        subjects that moved since prepare (:meth:`moved`), queued again. ``skip``: no row for them in this commit."""
        from km.graph.conflicts import coverage
        from km.orchestrator.core import (
            DEDUPE_BATCH_CAP,
            batched_list,
            enqueue,
            enqueue_contradict_for_entities,
        )

        coverage.write(
            self.conn,
            self.run,
            subjects=subjects,
            raised_by_subject=raised_by_subject,
            facts=facts,
            not_checked_by_subject=not_checked,
            gates=self.gates,
            dark_facts=self.run.dark_facts,
            skip=skip,
        )
        again = sorted({str(e) for e in moved})
        if again:
            self.run.counts["moved.queued"] += enqueue_contradict_for_entities(
                self.conn, again, nonce=f"conflict-moved-{self.run.run_id}"
            )
        ids = sorted(str(e) for e in left_base)
        for batch in batched_list(ids, DEDUPE_BATCH_CAP):
            payload = {"entity_ids": batch, "rerun": f"conflict-split-{self.run.run_id}"}
            if enqueue(
                self.conn,
                "contradict",
                payload=payload,
                priority=coverage.CONTINUATION_PRIORITY,
            ):
                self.run.counts["split.queued"] += 1

    def darkened(self) -> None:
        """C-6: a lit gate whose certificate names another identity reads dark (``plane.read_gates``): the admin is told,
        once per run, through the degradation ledger (throttled), and decides."""
        from km.common.degradations import record as degradations

        if not self.gates.stale:
            return
        self.run.counts["gates_darkened"] += len(self.gates.stale)
        degradations.record(
            DARKENED,
            severity="warn",
            detail={
                "run": self.run.run_id,
                "gates": [f"{c}:{k}" for c, k in self.gates.stale],
                "config_sha": self.gates.config_sha,
            },
            conn=self.conn,
        )

    def finish(self) -> dict[str, Any]:
        from km.graph.conflicts import supply

        self.darkened()
        self.run.counts["act.retired"] += retire_unraised(
            self.conn, self.gates, self.run, self.decisions
        )
        recheck.subjects(self.conn, self.run.freed, nonce=f"conflict-run-{self.run.run_id}")
        supply.record_after_run(self.conn, self.gates, self.run)
        return self.run.record()


def layouts_now(
    conn: Connection, run: Run, subjects: Sequence[uuid.UUID], gates: plane.Gates, cfg: Any
) -> dict[uuid.UUID, str]:
    """The subjects' layouts as they stand now (``layout_of``), by the statements the job read with."""
    from km.claims import contradict as C

    claims = [
        c
        for c in (run.load(conn, subjects) if run.load is not None else [])
        if c.value_type != "text" and c.cluster_id is not None
    ]
    rd = Reading(
        read_facts(conn, claims),
        read_docs(conn, {c.doc_id for c in claims}),
        population.read_links(conn, subjects),
        population.Categories({}),
        plane.entity_cells(conn, subjects),
        gates,
        {},
    )
    by = C._group_by(claims, lambda c: c.entity_id)
    group = C._max_group(cfg)
    return {e: layout_of(e, by.get(e, []), rd, gates, group) for e in subjects}


def _refresh_his(conn: Connection, tension_id: uuid.UUID, cand: _TensionCandidate) -> None:
    """The engine's refresh of a row a PERSON has decided: where its two statements stand now. The facts he decided on
    stay its poles while they exist (a later unmerge must find them); only one that is gone is replaced by the fact that
    states the same now. Never a column he wrote."""
    row = acts.lock_tension(conn, tension_id)
    if row is None:
        return
    here = decided.statements(conn, {*row.pole_claims, *cand.pole_claims})
    kept = [p for p in row.pole_claims if p in here]
    taken = {here[p].cluster for p in kept}
    poles = kept + [c for c in cand.pole_claims if c in here and here[c].cluster not in taken]
    if len(kept) == len(row.pole_claims) or len(poles) != len(row.pole_claims):
        poles = list(row.pole_claims)
    subjects = {here[p].entity for p in poles if p in here}
    conn.execute(
        text(
            "UPDATE km.tensions SET pole_claims = CAST(:p AS text[]), entity_ids = CAST(:e AS uuid[]), impact = :i,"
            " needs_reeval = false, updated_at = now() WHERE tension_id = :t"
        ),
        {
            "p": poles,
            "e": [str(e) for e in subjects] if len(subjects) == 1 else cand.entity_ids,
            "i": cand.impact,
            "t": tension_id,
        },
    )
