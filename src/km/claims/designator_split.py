"""OI-604 REPAIR — ``km entities unbind-designator`` (plan numbered Rev 3, row 2).

Prevention (row 1, :func:`km.claims.decide.member_of_parent_reason`) stops NEW member/parent
binds; it never repairs the store, and a re-resolve would RE-BIND every absorbed member through
rule 5 + AC-5 while the member alias sits on the parent (plan RC-3). So the repair MOVES what the
false merge put on the entity: per (entity, direction, family) it mints a PROVISIONAL entity and
moves the family's claims, aliases and relation endpoints to it, in ONE transaction per entity,
modelled on :func:`km.claims.translit_bind.unbind_translit`.

**Which side leaves** (R-126-5: the rule is symmetric). The entity keeps the family its CANONICAL
name belongs to; the other side leaves:
  * forward (``member_into_parent``, MIP): a numbered surface that is an unnumbered staying form
    plus one designator run leaves (the census v2 predicate, ``designator_member_class(...,
    general=False)``; probe p22's ``rule``);
  * reverse (``parent_into_member``, PIM): when the canonical is numbered, a bare surface the
    canonical equals plus one designator run leaves (probe p28e's ``bare``).
A FAMILY is the leaving surfaces whose deployed tokens agree after translit (the min token key over
``{surface} ∪ translit_variants(surface)``, probe p24b's ``fam_key``) — so a genitive form whose
tokens differ is its OWN family: split over merge, stated, not hidden.

**Sources of a family** = the entity's live claims (cleaned ``entity_surface``) ∪ its aliases ∪ its
relation endpoints. A family with ZERO claims is still split (alias + endpoints + a provisional),
else rule 5 keeps re-binding there.

**Relation endpoints — the TWO-ENDPOINT matcher** (plan r3 MAJOR-1'). ``km.relations`` stores no
surface, so each stored row's evidence is DERIVED from ``km.chunk_extractions`` payload relations
of the same chunk + predicate whose cleaned subj surface is a SUBJ form AND whose cleaned obj
surface is an OBJ form. Every matched staged relation maps to ONE target row (each endpoint on this
entity whose surface is LEAVING goes to its family's new entity; everything else stays); the
post-state is exactly the set of targets. A row whose other endpoint's forms cannot be read is
``other_unknown``: left alone and reported, never guessed.

**Forms source — the r3 MINOR-1 choice: (b), LIVE forms.** Each entity transaction reads the
other endpoint's forms LIVE. A row shared by two population entities is therefore matched, in the
second entity's transaction, against the first one's NEW member entity — which carries every
surface of its family as an alias row (moved aliases + an alias row per claim-only surface), so it
is matchable. Pinned: a SELF-row whose both sides leave yields ONE target with both endpoints on
the new entity, and two distinct entities sharing a row reach the same post-state in either order.

**Provenance of every written row** (plan r3 MINOR-1). An inserted or re-pointed row carries the
quote (grounded in the chunk as relate grounds it: ``km.claims.relation_quote``, D-IMPL-431) and
extraction_conf of ITS OWN staged relation (lowest payload ordinal mapping to it — the
first-wins order relate itself inserts in). A KEPT row whose stored quote is a leaving staged
relation's quote is RE-QUOTED from a staying staged relation. km.relations carries no span: a
relation becomes a citation target only at projection time, when
``km.synth.relation_span.locate_relation_span`` finds the stored quote EXACTLY ONCE in the chunk's
canonical slice (fail-closed) — so a re-quote from a staged extractor quote of the SAME chunk leaves
provenance exactly as sound as relate's own write path (plan r3 NIT-2); the dry-run reports, counts
only, how many touched rows are citable before / after.

**Never**: ``claims.superseded_by`` is not touched; no tension is deleted or dispositioned — a
tension whose poles move is flagged ``needs_reeval`` and stays open for a human.

**Reversal** = an ordinary audited merge of the member into the parent
(:func:`rejoin_designator_family`, which is :func:`km.claims.merge.merge_entities` plus the
restoration of what a plain merge cannot know: the claims' prior ``resolution_path``, the aliases the
split ADDED, and every quote / conf the split rewrote). A second split of a family that already
left refuses (idempotent by refusal: nothing leaving remains).
"""

from __future__ import annotations

import hashlib
import json
import struct
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.claims.decide import _tokens, designator_member_class, is_unnumbered
from km.claims.entity_lint import clean_mint_surface
from km.claims.fa_key import fa_alias_columns
from km.claims.relation_quote import ground, load_frames
from km.claims.translit import (
    bgn_pcgn,
    gost_779b,
    han_pinyin,
    has_cyrillic,
    name_forms,
    translit_variants,
)
from km.graph.subjects.pages import queue_relation_ends

SPLIT_ACTION = "entity.designator_split"
REJOIN_ACTION = "entity.designator_rejoin"
SPLIT_PATH = "designator_split"
FORWARD = "member_into_parent"
REVERSE = "parent_into_member"
DIRECTIONS = (FORWARD, REVERSE)
LIVE_STATUSES = ("active", "provisional")


# ==========================================================================================
# pure core
# ==========================================================================================
def _variant_tuples(surface: str) -> frozenset[tuple[str, ...]]:
    """The deployed-token tuples of the surface and every translit variant of it."""
    return frozenset(
        t for t in (tuple(_tokens(v)) for v in {surface, *translit_variants(surface)}) if t
    )


def family_key(surface: str) -> str:
    """ONE surface's family token key: the min deployed-token tuple over the surface and its
    translit variants, '/'-joined (probe p24b ``fam_key``). Grouping several surfaces uses
    :class:`FamilyIndex`, which joins surfaces whose variant tuples INTERSECT — a min key alone
    would keep ``энергоблок 2`` (GOST ``e`nergoblok``) apart from ``Energoblok 2``."""
    return "/".join(min(_variant_tuples(surface) or {()}))


class FamilyIndex:
    """Families = connected components of surfaces whose translit-variant token tuples
    intersect ("deployed tokens agree after translit"). A component's key is the min tuple over
    all its members. Deterministic for a given surface set."""

    def __init__(self, surfaces: Iterable[str] = ()) -> None:
        self._parent: dict[tuple[str, ...], tuple[str, ...]] = {}
        for s in surfaces:
            self.add(s)

    def _find(self, t: tuple[str, ...]) -> tuple[str, ...]:
        self._parent.setdefault(t, t)
        while self._parent[t] != t:
            self._parent[t] = self._parent[self._parent[t]]
            t = self._parent[t]
        return t

    def add(self, surface: str) -> None:
        tuples = sorted(_variant_tuples(surface))
        for t in tuples[1:]:
            a, b = self._find(tuples[0]), self._find(t)
            if a != b:
                lo, hi = (a, b) if a < b else (b, a)
                self._parent[hi] = lo  # the root is always the component's MIN tuple
        if tuples:
            self._find(tuples[0])

    def key(self, surface: str) -> str:
        tuples = _variant_tuples(surface)
        if not tuples:
            return ""
        if not any(t in self._parent for t in tuples):
            self.add(surface)
        root = min(self._find(t) for t in tuples if t in self._parent)
        return "/".join(root)


def same_family(a: str, b: str) -> bool:
    return bool(_variant_tuples(a) & _variant_tuples(b))


def _toks(surface: str) -> tuple[str, ...]:
    return tuple(_tokens(surface))


def repair_member_class(numbered: str, base: str) -> str | None:
    """THE repair's member predicate: ``numbered`` = ``base`` + one designator run, in the RULED
    class only (``general=False``: R-122-18 unnumbered parent, R-126-5 symmetric). PURE.

    :func:`leaving_direction` and the census's :func:`outside_repair_rule` both call THIS, so the
    rule the repair applies and the rule the census reports against can never drift apart
    (R-130-11, OI-637)."""
    return designator_member_class(numbered, base)


def outside_repair_rule(surface: str, target: str) -> bool:
    """OI-637 / R-130-11: is this member-of-parent pair OUTSIDE the repair rule because the
    PARENT's own name carries a designator (the MIP-g shape)? PURE.

    True iff the census's rule (``designator_member_class(..., general=True)``, which
    :func:`km.claims.decide.member_of_parent_reason` reads) pairs the two in EITHER direction
    while the repair's own predicate (:func:`repair_member_class`) refuses BOTH. The two rules
    differ only by ``general``, whose sole effect is to refuse a base carrying a designator token
    (``decide._mop_insertion_class``), so this is exactly "the parent carries a number".

    Its input is the census's own: the BIND-ROW pair (the ledger surface and the bind-time
    ``canonical_name``), never the entity's CURRENT canonical and forms, which
    :func:`leaving_direction` reads — so the subset it marks is a census label, not a repair plan."""
    if not surface or not target:
        return False
    general = designator_member_class(surface, target, general=True) or designator_member_class(
        target, surface, general=True
    )
    if general is None:
        return False
    return repair_member_class(surface, target) is None and (
        repair_member_class(target, surface) is None
    )


def leaving_direction(canonical: str, forms: Sequence[str], surface: str) -> str | None:
    """Does ``surface`` LEAVE an entity named ``canonical`` with these forms? -> FORWARD |
    REVERSE | None. PURE. The canonical's own family never leaves."""
    if not surface or not _tokens(surface) or not canonical:
        return None
    if same_family(surface, canonical):
        return None
    # the canonical's FAMILY: the canonical plus every form whose translit variants meet it (so a
    # Cyrillic name and its romanised form speak for each other — translit is tried on the NUMBERED
    # side only, and `Фобос` vs `Fobos-1` is reachable only through `Фобос-1`)
    canon_family = [canonical, *(f for f in forms if f and same_family(f, canonical))]

    def _bare_of_canon(x: str) -> bool:
        return any(repair_member_class(c, x) is not None for c in canon_family)

    # reverse (PIM): the canonical's family is numbered and equals this bare surface + one run
    if _bare_of_canon(surface):
        return REVERSE
    # forward (MIP): a member of an unnumbered form that STAYS (a bare form of a numbered
    # canonical leaves itself, so it never anchors a forward member)
    staying = [f for f in forms if f and is_unnumbered(f) and not _bare_of_canon(f)]
    if any(repair_member_class(surface, f) is not None for f in staying):
        return FORWARD
    return None


@dataclass(frozen=True)
class Staged:
    """One staged payload relation of a chunk (km.chunk_extractions payload.relations[i])."""

    ordinal: int
    predicate: str
    subj_surface: str  # cleaned
    obj_surface: str  # cleaned
    quote: str
    conf: float
    #: D-IMPL-431: the chunk's own text under ``quote``, as relate stores it; None = the quote does not ground
    source: str | None = None

    @property
    def stored(self) -> str:
        """The quote a row written from this staged relation holds."""
        return self.quote if self.source is None else self.source

    @property
    def quotes(self) -> frozenset[str]:
        """Every quote a STORED row of this staged relation may hold: a row written before D-IMPL-431 holds the
        staged one."""
        return frozenset({self.quote, self.stored})


@dataclass(frozen=True)
class RelRow:
    relation_id: str
    subj_id: str
    predicate: str
    obj_id: str
    doc_id: str
    chunk_id: str
    quote: str
    conf: float

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.subj_id, self.predicate, self.obj_id, self.chunk_id)


#: A target endpoint is an existing entity id, or ``NEW:<direction>:<family key>`` on THIS entity.
def new_ref(direction: str, fam: str) -> str:
    return f"NEW:{direction}:{fam}"


@dataclass
class RowAction:
    """The plan for one stored row. ``kind``: keep | repoint | unmatched | other_unknown."""

    row: RelRow
    kind: str
    #: repoint: the target key + the quote/conf of its own staged relation
    target: tuple[str, str, str, str] | None = None
    quote: str | None = None
    conf: float | None = None
    #: keep: a re-quote from a staying staged relation (None = quote unchanged)
    requote: tuple[str, float] | None = None
    #: keep + requote: the leaving targets whose staged quote the row carried (whose family's
    #: rejoin restores the old quote)
    requote_from: list[tuple[str, str, str, str]] = field(default_factory=list)
    #: further targets to INSERT: (key, quote, conf)
    inserts: list[tuple[tuple[str, str, str, str], str, float]] = field(default_factory=list)


def _real(conf: float) -> float:
    """A confidence as the column holds it (``km.relations.extraction_conf`` is a 4-byte real)."""
    return struct.unpack("<f", struct.pack("<f", conf))[0]


def plan_relation_rows(
    entity_id: str,
    rows: Iterable[RelRow],
    forms_by_entity: Mapping[str, Sequence[str]],
    staged: Mapping[tuple[str, str], Sequence[Staged]],
    leaving: Callable[[str], tuple[str, str] | None],
) -> list[RowAction]:
    """The TWO-ENDPOINT, evidence-driven relation plan for ONE entity. PURE.

    ``leaving(surface)`` -> ``(direction, family key)`` for a surface leaving ``entity_id``.
    ``forms_by_entity`` must hold every endpoint's forms (an absent endpoint -> other_unknown).
    """
    out: list[RowAction] = []
    for row in sorted(rows, key=lambda r: r.relation_id):
        if row.subj_id not in forms_by_entity or row.obj_id not in forms_by_entity:
            out.append(RowAction(row=row, kind="other_unknown"))
            continue
        fs = {_toks(f) for f in forms_by_entity[row.subj_id] if f}
        fo = {_toks(f) for f in forms_by_entity[row.obj_id] if f}
        matched = [
            st
            for st in staged.get((row.chunk_id, row.predicate), ())
            if _toks(st.subj_surface) in fs and _toks(st.obj_surface) in fo
        ]
        if not matched:
            out.append(RowAction(row=row, kind="unmatched"))
            continue
        # every matched staged relation -> ONE target; the lowest ordinal evidences it
        pairs: list[tuple[tuple[str, str, str, str], Staged]] = []
        for st in sorted(matched, key=lambda s: s.ordinal):
            subj, obj = row.subj_id, row.obj_id
            if row.subj_id == entity_id and (lv := leaving(st.subj_surface)) is not None:
                subj = new_ref(*lv)
            if row.obj_id == entity_id and (lv := leaving(st.obj_surface)) is not None:
                obj = new_ref(*lv)
            pairs.append(((subj, row.predicate, obj, row.chunk_id), st))
        by_target: dict[tuple[str, str, str, str], Staged] = {}
        for t, st in pairs:
            by_target.setdefault(t, st)
        ordered = sorted(by_target.items(), key=lambda kv: kv[1].ordinal)
        if row.key in by_target:
            action = RowAction(row=row, kind="keep")
            # the staged relations the row may have been written from: by quote, and among those by confidence when one
            # has the row's (two mentions may ground to one source text and differ only there)
            wrote = [(t, st) for t, st in pairs if row.quote in st.quotes]
            wrote = [(t, st) for t, st in wrote if _real(st.conf) == _real(row.conf)] or wrote
            if wrote and all(t != row.key for t, _st in wrote):
                own = by_target[row.key]  # the lowest-ordinal STAYING staged relation
                action.requote = (own.stored, own.conf)
                action.requote_from = sorted({t for t, _st in wrote})
            action.inserts = [(t, st.stored, st.conf) for t, st in ordered if t != row.key]
        else:
            first, st1 = ordered[0]
            action = RowAction(
                row=row, kind="repoint", target=first, quote=st1.stored, conf=st1.conf
            )
            action.inserts = [(t, st.stored, st.conf) for t, st in ordered[1:]]
        out.append(action)
    return out


def endpoint_check(
    pre_rows: Iterable[tuple[str, str, str, str]],
    post_rows: Iterable[tuple[str, str, str, str]],
    required: Iterable[tuple[str, str, str, str]],
    matched_pre: Iterable[tuple[str, str, str, str]],
) -> tuple[int, int]:
    """Criterion C-2's endpoint postcondition (probe p24b ``check``, the TWO-ENDPOINT reading).

    ``required`` = the targets of every matched staged relation of the PRE-state rows, computed
    over the FROZEN pre-split forms with NEW endpoints already resolved to their real ids;
    ``matched_pre`` = the pre rows that had any matched staged relation. Returns
    ``(left, spurious)``: left = required rows missing from the post-state PLUS matched pre rows
    still present that no staged relation evidences any more; spurious = post rows on a NEW
    entity (any endpoint not in the pre-state's entity set) nobody evidences. Both must read 0."""
    pre = set(pre_rows)
    req = set(required)
    mpre = set(matched_pre)
    post = set(post_rows)
    pre_entities = {r[0] for r in pre} | {r[2] for r in pre}
    left = len(req - post) + sum(1 for r in post if r in mpre and r not in req)
    spurious = sum(
        1 for r in post if (r[0] not in pre_entities or r[2] not in pre_entities) and r not in req
    )
    return left, spurious


# ==========================================================================================
# DB layer
# ==========================================================================================
_ENTITY_SQL = text(
    "SELECT entity_id, canonical_name, entity_class, entity_type, status, resolver_version,"
    "       claim_count FROM km.entities WHERE entity_id = :e"
)
_ALIASES_SQL = text(
    "SELECT alias, language, alias_translit, alias_translit_en, alias_translit_pinyin,"
    "       alias_key_fa, alias_translit_fa, seen_count, resolver_version"
    "  FROM km.entity_aliases WHERE entity_id = :e ORDER BY alias"
)
_CLAIMS_SQL = text(
    "SELECT claim_id, entity_surface, language, resolution_path"
    "  FROM km.claims WHERE entity_id = :e ORDER BY claim_id"
)
_RELATIONS_SQL = text(
    "SELECT relation_id, subj_id, predicate, obj_id, doc_id, chunk_id, quote, extraction_conf"
    "  FROM km.relations WHERE subj_id = :e OR obj_id = :e"
)
_FORMS_SQL = text(
    "SELECT e.entity_id::text AS entity_id, e.canonical_name AS form FROM km.entities e"
    " WHERE e.entity_id = ANY(:ids)"
    " UNION ALL "
    "SELECT a.entity_id::text, a.alias FROM km.entity_aliases a WHERE a.entity_id = ANY(:ids)"
)
_PAYLOAD_SQL = text(
    "SELECT chunk_id::text AS chunk_id, payload FROM km.chunk_extractions"
    " WHERE chunk_id = ANY(:ids)"
)
#: --all candidates: every live entity carrying >= 1 alias. Bounded by the alias PK join; the
#: leaving test runs in Python (the rule is not expressible in SQL).
_CANDIDATES_SQL = text(
    "SELECT e.entity_id::text AS entity_id, e.canonical_name, array_agg(a.alias) AS aliases"
    "  FROM km.entities e JOIN km.entity_aliases a ON a.entity_id = e.entity_id"
    " WHERE e.status IN ('active', 'provisional')"
    " GROUP BY e.entity_id, e.canonical_name"
)


def _cfg_flags(cfg: Mapping[str, Any] | None) -> tuple[bool, bool, bool]:
    from km.claims.compare import interval_compare_enabled
    from km.claims.resolve import _polarity_fold_enabled
    from km.claims.value_canon import value_canon_enabled

    c = dict(cfg or {})
    return _polarity_fold_enabled(c), interval_compare_enabled(c), value_canon_enabled(c)


def _current_resolver_version(conn, cfg: Mapping[str, Any] | None) -> str:
    """The stamp the running workers write (F-s127-4): over the EFFECTIVE config, never the raw
    km.toml the CLI loads (``unbind_designator_command``)."""
    from km.claims.resolve import effective_resolver_version

    return effective_resolver_version(conn, dict(cfg or {}))


def candidate_entities(conn) -> list[str]:
    """Entities whose CURRENT forms (canonical + aliases) carry a leaving surface (either
    direction). The population a ``--all`` run plans; the replay runline asserts it against the
    planning classes by id."""
    out: list[str] = []
    for r in conn.execute(_CANDIDATES_SQL).mappings():
        canonical = r["canonical_name"] or ""
        forms = [*name_forms(canonical), *[a for a in (r["aliases"] or []) if a]]
        if any(leaving_direction(canonical, forms, a) for a in forms[1:]):
            out.append(r["entity_id"])
    return sorted(out)


def _staged_by_chunk(conn, chunk_ids: Sequence[str]) -> dict[tuple[str, str], list[Staged]]:
    staged: dict[tuple[str, str], list[Staged]] = defaultdict(list)
    if not chunk_ids:
        return staged
    frames = load_frames(conn, chunk_ids)
    for r in conn.execute(_PAYLOAD_SQL, {"ids": list(chunk_ids)}).mappings():
        payload = r["payload"] or {}
        frame = frames.get(r["chunk_id"])
        for i, raw in enumerate(payload.get("relations", []) or []):
            try:
                quote = str(raw.get("quote") or "")
                st = Staged(
                    ordinal=i,
                    predicate=str(raw["predicate"]),
                    subj_surface=clean_mint_surface(raw.get("subj_surface") or ""),
                    obj_surface=clean_mint_surface(raw.get("obj_surface") or ""),
                    quote=quote,
                    conf=float(raw.get("extraction_conf")),
                    source=ground(frame, quote) if frame is not None else None,
                )
            except (KeyError, TypeError, ValueError):
                continue  # a malformed staged relation evidences nothing
            staged[(r["chunk_id"], st.predicate)].append(st)
    return staged


def _forms(conn, ids: Iterable[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    idl = sorted({str(i) for i in ids})
    if not idl:
        return out
    for r in conn.execute(_FORMS_SQL, {"ids": idl}).mappings():
        out[r["entity_id"]].append(r["form"])
    return dict(out)


@dataclass
class Family:
    direction: str
    key: str
    surfaces: Counter = field(default_factory=Counter)  # surface -> weight (claims, then aliases)
    claim_ids: list[str] = field(default_factory=list)
    claim_paths: dict[str, str | None] = field(default_factory=dict)
    claim_languages: Counter = field(default_factory=Counter)
    aliases: list[dict] = field(default_factory=list)  # full alias rows that MOVE
    new_entity_id: str = ""

    @property
    def name_surface(self) -> str:
        """The most frequent member surface (claims weigh first; ties -> lexical)."""
        return sorted(self.surfaces.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def plan_entity(conn, entity_id: str) -> dict[str, Any]:
    """Read-only plan for ONE entity (the dry-run of record and the input of the apply)."""
    ent = conn.execute(_ENTITY_SQL, {"e": entity_id}).mappings().first()
    if ent is None:
        raise ValueError(f"no entity {entity_id}")
    if ent["status"] not in LIVE_STATUSES:
        raise ValueError(f"entity {entity_id} is {ent['status']!r}, not live — refusing")
    canonical = ent["canonical_name"] or ""
    aliases = [dict(a) for a in conn.execute(_ALIASES_SQL, {"e": entity_id}).mappings()]
    forms = [*name_forms(canonical), *[a["alias"] for a in aliases]]
    fams: dict[tuple[str, str], Family] = {}
    claims = list(conn.execute(_CLAIMS_SQL, {"e": entity_id}).mappings())
    rows = [
        RelRow(
            relation_id=str(r["relation_id"]),
            subj_id=str(r["subj_id"]),
            predicate=r["predicate"],
            obj_id=str(r["obj_id"]),
            doc_id=str(r["doc_id"]),
            chunk_id=str(r["chunk_id"]),
            quote=r["quote"],
            conf=float(r["extraction_conf"]),
        )
        for r in conn.execute(_RELATIONS_SQL, {"e": entity_id}).mappings()
    ]
    staged = _staged_by_chunk(conn, sorted({r.chunk_id for r in rows}))
    # ONE family index over every surface this entity can move (claims, aliases, and the staged
    # endpoint surfaces that ARE one of its forms — only those can match a row of this entity),
    # built BEFORE any lookup so the keys are order-independent.
    form_toks = {_toks(f) for f in forms if f}
    leaving_surfaces = [
        s
        for s in (
            *(clean_mint_surface(c["entity_surface"] or "") for c in claims),
            *(a["alias"] for a in aliases),
            *(
                x
                for sts in staged.values()
                for st in sts
                for x in (st.subj_surface, st.obj_surface)
                if _toks(x) in form_toks
            ),
        )
        if leaving_direction(canonical, forms, s)
    ]
    index = FamilyIndex(sorted(set(leaving_surfaces)))

    def leave(surface: str) -> tuple[str, str] | None:
        d = leaving_direction(canonical, forms, surface)
        return (d, index.key(surface)) if d else None

    def fam(lv: tuple[str, str]) -> Family:
        return fams.setdefault(lv, Family(direction=lv[0], key=lv[1]))

    for c in claims:
        s = clean_mint_surface(c["entity_surface"] or "")
        lv = leave(s)
        if lv is None:
            continue
        f = fam(lv)
        f.surfaces[s] += 1_000_000  # claims dominate the name choice
        f.claim_ids.append(str(c["claim_id"]))
        f.claim_paths[str(c["claim_id"])] = c["resolution_path"]
        f.claim_languages[c["language"]] += 1
    for a in aliases:
        lv = leave(a["alias"])
        if lv is None:
            continue
        f = fam(lv)
        f.surfaces[a["alias"]] += int(a["seen_count"] or 1)
        f.aliases.append(a)

    others = {r.subj_id for r in rows} | {r.obj_id for r in rows}
    forms_by_entity = _forms(conn, others | {entity_id})
    actions = plan_relation_rows(entity_id, rows, forms_by_entity, staged, leave)
    # a family evidenced ONLY by endpoints (no claim, no alias) still splits
    for a in actions:
        for t in [a.target] if a.target else []:
            _register_endpoint_families(t, fams)
        for t, _q, _c in a.inserts:
            _register_endpoint_families(t, fams)
    _endpoint_surfaces(actions, staged, entity_id, leave, fams)
    return {
        "entity": dict(ent),
        "canonical": canonical,
        "families": fams,
        "actions": actions,
        "forms_by_entity": forms_by_entity,
        "staged": staged,
        "rows": rows,
        "citability": _citability(conn, actions),
    }


_CHUNK_TEXT_SQL = text(
    "SELECT chunk_id::text AS chunk_id, text, char_start, char_end FROM km.chunks"
    " WHERE chunk_id = ANY(:ids)"
)


def _citability(conn, actions: Sequence[RowAction]) -> dict[str, int]:
    """Plan r3 NIT-2 — REPORT-ONLY, counts: how many rows the split WRITES a quote on (re-quoted
    kept rows, re-pointed rows, inserted rows) are citable before / after by the read-time gate
    (``km.synth.relation_span.relation_is_citable``: the quote occurs EXACTLY ONCE in the chunk's
    canonical slice, fail-closed). A re-quote can move a row across that gate in either direction;
    pages are projections and regen is enqueued, so this is information, never a criterion."""
    from km.synth.relation_span import relation_is_citable

    touched = [a for a in actions if a.requote or a.kind == "repoint" or a.inserts]
    out = {"rows_written": 0, "citable_before": 0, "citable_after": 0}
    if not touched:
        return out
    chunks = {
        r["chunk_id"]: r
        for r in conn.execute(
            _CHUNK_TEXT_SQL, {"ids": sorted({a.row.chunk_id for a in touched})}
        ).mappings()
    }

    def cit(chunk_id: str, quote: str) -> bool:
        ch = chunks.get(chunk_id)
        return bool(ch) and relation_is_citable(
            chunk_text=ch["text"] or "",
            chunk_char_start=int(ch["char_start"]),
            chunk_char_end=int(ch["char_end"]),
            quote=quote,
        )

    for a in touched:
        c = a.row.chunk_id
        if a.requote is not None or a.kind == "repoint":
            new_quote = a.requote[0] if a.requote is not None else (a.quote or "")
            out["rows_written"] += 1
            out["citable_before"] += cit(c, a.row.quote)
            out["citable_after"] += cit(c, new_quote)
        for _t, q, _c in a.inserts:
            out["rows_written"] += 1
            out["citable_after"] += cit(c, q)  # a new row has no "before"
    return out


def _register_endpoint_families(target: tuple[str, str, str, str], fams: dict) -> None:
    for ep in (target[0], target[2]):
        if ep.startswith("NEW:"):
            _, d, k = ep.split(":", 2)
            fams.setdefault((d, k), Family(direction=d, key=k))


def _endpoint_surfaces(actions, staged, entity_id, leave, fams) -> None:
    """Weigh endpoint-only surfaces so an endpoint-only family has a name and an alias row."""
    for a in actions:
        if a.kind not in ("keep", "repoint"):
            continue
        for st in staged.get((a.row.chunk_id, a.row.predicate), ()):
            for side_entity, surface in (
                (a.row.subj_id, st.subj_surface),
                (a.row.obj_id, st.obj_surface),
            ):
                if side_entity != entity_id:
                    continue
                lv = leave(surface)
                if lv is not None and lv in fams and surface not in fams[lv].surfaces:
                    fams[lv].surfaces[surface] += 1


def _resolve(ep: str, new_ids: Mapping[tuple[str, str], str]) -> str:
    if ep.startswith("NEW:"):
        _, d, k = ep.split(":", 2)
        return new_ids[(d, k)]
    return ep


def summarize(plan: Mapping[str, Any]) -> dict[str, Any]:
    """COUNTS for one entity's plan — no surface text (the run log is counts only)."""
    acts: list[RowAction] = plan["actions"]
    kinds = Counter(a.kind for a in acts)
    return {
        "entity_id": str(plan["entity"]["entity_id"]),
        "status": plan["entity"]["status"],
        "families": len(plan["families"]),
        "by_direction": dict(Counter(f.direction for f in plan["families"].values())),
        "claims_moving": sum(len(f.claim_ids) for f in plan["families"].values()),
        "zero_claim_families": sum(1 for f in plan["families"].values() if not f.claim_ids),
        "aliases_moving": sum(len(f.aliases) for f in plan["families"].values()),
        "relations": {
            "repoint": kinds.get("repoint", 0),
            "keep": kinds.get("keep", 0),
            "requote": sum(1 for a in acts if a.requote is not None),
            "insert": sum(len(a.inserts) for a in acts),
            "unmatched": kinds.get("unmatched", 0),
            "other_unknown": kinds.get("other_unknown", 0),
        },
        "citability": plan.get("citability", {}),
    }


def family_set_sha(plans: Iterable[Mapping[str, Any]]) -> str:
    """sha256 over the sorted (entity_id, direction, family token key) triples — NEVER claim or
    relation ids (a teardown + re-mint changes those; plan r2 MINOR-6 (ii))."""
    triples = sorted(
        (str(p["entity"]["entity_id"]), f.direction, f.key)
        for p in plans
        for f in p["families"].values()
    )
    return hashlib.sha256(json.dumps(triples, ensure_ascii=False).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------------------------
# apply — ONE transaction per entity (the caller's)
# ------------------------------------------------------------------------------------------
_RELATION_EXISTS_SQL = text(
    "SELECT relation_id FROM km.relations WHERE subj_id = :s AND predicate = :p AND obj_id = :o"
    " AND chunk_id = :c"
)


def apply_entity(
    conn,
    entity_id: str,
    *,
    actor: str,
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Split every leaving family off ``entity_id`` in the CALLER's transaction. Refuses an
    entity with nothing leaving (idempotent by refusal). Returns the audit ref (+ its id)."""
    from km.claims.merge import (
        _audit,
        _load_tolerances_for_claims,
        _lock_entities,
        _reattach_and_recompute,
        _requeue_contradict,
    )
    from km.claims.translit_bind import _recount_claims
    from km.graph.subjects.detach import refuse_unbind_with_the_graph_on
    from km.graph.subjects.listed import keys_of, reconcile_rows
    from km.synth.regen_pages import enqueue_regen_pages

    # REVIEW-L2-continuation m-6 (i): with the graph on the move would leave the mentions behind; refused before any write
    refuse_unbind_with_the_graph_on("unbind-designator", cfg)
    _lock_entities(conn, [uuid.UUID(str(entity_id))])
    conn.execute(
        text("SELECT 1 FROM km.entities WHERE entity_id = :e FOR UPDATE"), {"e": entity_id}
    )
    plan = plan_entity(conn, entity_id)
    fams: dict[tuple[str, str], Family] = plan["families"]
    if not fams:
        raise ValueError(f"entity {entity_id}: no member/parent family to split — refusing")
    names = keys_of(conn, [entity_id])  # before its alias rows go
    ent = plan["entity"]
    rv = ent["resolver_version"] or _current_resolver_version(conn, cfg)
    fold, intervals, canon = _cfg_flags(cfg)
    claim_count_before = int(
        conn.execute(
            text("SELECT count(*) FROM km.claims WHERE entity_id = :e"), {"e": entity_id}
        ).scalar_one()
    )

    new_ids: dict[tuple[str, str], str] = {}
    fam_records: list[dict[str, Any]] = []
    for lv in sorted(fams):
        f = fams[lv]
        nid = str(uuid.uuid4())
        new_ids[lv] = nid
        f.new_entity_id = nid
        name_surface = f.name_surface
        conn.execute(
            text(
                "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type,"
                " description, status, resolver_version) "
                "VALUES (:new, :name, CAST(:cls AS km.plane), :typ, :desc, 'provisional', :rv)"
            ),
            {
                "new": nid,
                "name": name_surface,
                "cls": ent["entity_class"],
                "typ": ent["entity_type"],
                "desc": f"split from {entity_id} ({SPLIT_ACTION}, {f.direction})",
                "rv": rv,
            },
        )
        moved_aliases: list[dict] = []
        for a in f.aliases:
            conn.execute(
                text("DELETE FROM km.entity_aliases WHERE entity_id = :e AND alias = :a"),
                {"e": entity_id, "a": a["alias"]},
            )
            conn.execute(
                text(
                    "INSERT INTO km.entity_aliases (entity_id, alias, language, alias_translit,"
                    " alias_translit_en, alias_translit_pinyin, alias_key_fa, alias_translit_fa,"
                    " seen_count, resolver_version)"
                    " VALUES (:e, :a, :l, :t, :te, :p, :kfa, :tfa, :sc, :rv)"
                ),
                {
                    "e": nid,
                    "a": a["alias"],
                    "l": a["language"],
                    "t": a["alias_translit"],
                    "te": a["alias_translit_en"],
                    "p": a["alias_translit_pinyin"],
                    # Farsi FA-B4 (migration 0070): the moved row carries its stored values.
                    "kfa": a["alias_key_fa"],
                    "tfa": a["alias_translit_fa"],
                    "sc": a["seen_count"],
                    # AC-5 resolves to a provisional only when its alias carries a non-NULL
                    # resolver_version-bearing entity; the alias keeps its own stamp (or rv).
                    "rv": a["resolver_version"] or rv,
                },
            )
            moved_aliases.append({k: a[k] for k in a})
        # an alias row for every family surface the entity did not carry as an alias (claim-only
        # or endpoint-only), in the claims' dominant language — so AC-5 (exact surface + same
        # language -> this provisional) and the live-forms matcher can reach the new entity.
        have = {_toks(a["alias"]) for a in f.aliases}
        lang = (
            f.claim_languages.most_common(1)[0][0]
            if f.claim_languages
            else (f.aliases[0]["language"] if f.aliases else "und")
        )
        added_aliases: list[str] = []
        for s in sorted(f.surfaces):
            if _toks(s) in have:
                continue  # a case / typography variant of a form the new entity already carries
            have.add(_toks(s))
            fa_cols = fa_alias_columns(s, lang)  # bound once (review r1 LOW-4b)
            ins = conn.execute(
                text(
                    "INSERT INTO km.entity_aliases (entity_id, alias, language, alias_translit,"
                    " alias_translit_en, alias_translit_pinyin, alias_key_fa, alias_translit_fa,"
                    " resolver_version)"
                    " VALUES (:e, :a, :l, :t, :te, :p, :kfa, :tfa, :rv)"
                    " ON CONFLICT (entity_id, alias) DO NOTHING"
                    " RETURNING alias"
                ),
                {
                    "e": nid,
                    "a": s,
                    "l": lang,
                    "t": gost_779b(s) if has_cyrillic(s) else None,
                    "te": bgn_pcgn(s) if has_cyrillic(s) else None,
                    "p": han_pinyin(s),
                    # Farsi FA-B4 (migration 0070): recomputed, like the other romanisations.
                    "kfa": fa_cols["key_fa"],
                    "tfa": fa_cols["translit_fa"],
                    "rv": rv,
                },
            ).first()
            if ins is not None:
                added_aliases.append(s)
        if f.claim_ids:
            conn.execute(
                text(
                    "UPDATE km.claims SET entity_id = :new, resolution_path = :path"
                    " WHERE claim_id = ANY(:ids)"
                ),
                {"new": nid, "path": SPLIT_PATH, "ids": f.claim_ids},
            )
        fam_records.append(
            {
                "direction": f.direction,
                "family_key": f.key,
                "new_entity_id": nid,
                "name_surface": name_surface,
                "surfaces": sorted(f.surfaces),
                "moved_claim_ids": list(f.claim_ids),
                "claim_paths": f.claim_paths,
                "moved_aliases": moved_aliases,
                "added_aliases": added_aliases,
            }
        )

    # relation endpoints (two-endpoint, evidence-driven)
    rel = {"repointed": [], "inserted": [], "requoted": [], "dropped": [], "insert_exists": []}
    unmatched: list[str] = []
    other_unknown: list[str] = []

    def fam_of(t: tuple[str, str, str, str]) -> list[str]:
        return sorted(
            {
                new_ids[(ep.split(":", 2)[1], ep.split(":", 2)[2])]
                for ep in (t[0], t[2])
                if ep.startswith("NEW:")
            }
        )

    for a in plan["actions"]:
        r = a.row
        if a.kind == "unmatched":
            unmatched.append(r.relation_id)
            continue
        if a.kind == "other_unknown":
            other_unknown.append(r.relation_id)
            continue
        if a.kind == "repoint":
            assert a.target is not None and a.quote is not None and a.conf is not None
            s, o = _resolve(a.target[0], new_ids), _resolve(a.target[2], new_ids)
            exists = conn.execute(
                _RELATION_EXISTS_SQL, {"s": s, "p": r.predicate, "o": o, "c": r.chunk_id}
            ).first()
            before = {"subj_id": r.subj_id, "obj_id": r.obj_id, "quote": r.quote, "conf": r.conf}
            if exists is not None and str(exists.relation_id) != r.relation_id:
                conn.execute(
                    text("DELETE FROM km.relations WHERE relation_id = :r"), {"r": r.relation_id}
                )
                rel["dropped"].append(
                    {
                        "relation_id": r.relation_id,
                        "subj_id": r.subj_id,
                        "predicate": r.predicate,
                        "obj_id": r.obj_id,
                        "doc_id": r.doc_id,
                        "chunk_id": r.chunk_id,
                        "quote": r.quote,
                        "extraction_conf": r.conf,
                        "families": fam_of(a.target),
                    }
                )
            else:
                conn.execute(
                    text(
                        "UPDATE km.relations SET subj_id = :s, obj_id = :o, quote = :q,"
                        " extraction_conf = :c WHERE relation_id = :r"
                    ),
                    {"s": s, "o": o, "q": a.quote, "c": a.conf, "r": r.relation_id},
                )
                rel["repointed"].append(
                    {
                        "relation_id": r.relation_id,
                        "before": before,
                        "after": {"subj_id": s, "obj_id": o, "quote": a.quote, "conf": a.conf},
                        "families": fam_of(a.target),
                    }
                )
        elif a.requote is not None:
            q, c = a.requote
            conn.execute(
                text(
                    "UPDATE km.relations SET quote = :q, extraction_conf = :c WHERE relation_id = :r"
                ),
                {"q": q, "c": c, "r": r.relation_id},
            )
            rel["requoted"].append(
                {
                    "relation_id": r.relation_id,
                    "old_quote": r.quote,
                    "old_conf": r.conf,
                    "new_quote": q,
                    "new_conf": c,
                    "families": sorted({fid for t in a.requote_from for fid in fam_of(t)}),
                }
            )
        for t, q, c in a.inserts:
            s, o = _resolve(t[0], new_ids), _resolve(t[2], new_ids)
            got = conn.execute(
                text(
                    "INSERT INTO km.relations (subj_id, predicate, obj_id, doc_id, chunk_id,"
                    " quote, extraction_conf) VALUES (:s, :p, :o, :d, :ch, :q, :c)"
                    " ON CONFLICT (subj_id, predicate, obj_id, chunk_id) DO NOTHING"
                    " RETURNING relation_id"
                ),
                {"s": s, "p": r.predicate, "o": o, "d": r.doc_id, "ch": r.chunk_id, "q": q, "c": c},
            ).first()
            rec = {
                "subj_id": s,
                "predicate": r.predicate,
                "obj_id": o,
                "doc_id": r.doc_id,
                "chunk_id": r.chunk_id,
                "quote": q,
                "extraction_conf": c,
                "from_relation_id": r.relation_id,
                "families": fam_of(t),
            }
            if got is None:
                rel["insert_exists"].append(rec)
            else:
                rec["relation_id"] = str(got.relation_id)
                rel["inserted"].append(rec)

    moved_claims = [cid for f in fam_records for cid in f["moved_claim_ids"]]
    tolerances = _load_tolerances_for_claims(conn, moved_claims)
    _reattach_and_recompute(
        conn, moved_claims, tolerances, fold=fold, intervals=intervals, canon=canon
    )
    counts = {"parent": _recount_claims(conn, uuid.UUID(str(entity_id)))}
    for f in fam_records:
        counts[f["new_entity_id"]] = _recount_claims(conn, uuid.UUID(f["new_entity_id"]))
    flagged: list[str] = []
    if moved_claims:
        flagged = [
            str(t)
            for t in conn.execute(
                text(
                    "UPDATE km.tensions SET needs_reeval = true"
                    " WHERE entity_ids @> ARRAY[CAST(:e AS uuid)] AND pole_claims && :ids"
                    " RETURNING tension_id"
                ),
                {"e": entity_id, "ids": moved_claims},
            ).scalars()
        ]

    ref = {
        "entity_id": str(entity_id),
        "entity_status": ent["status"],
        "canonical_name": plan["canonical"],
        "resolver_version": rv,
        "claim_count_before": claim_count_before,
        "claim_counts_after": counts,
        "families": fam_records,
        "relations": rel,
        "unmatched_relation_ids": unmatched,
        "other_unknown_relation_ids": other_unknown,
        "tensions_flagged": sorted(flagged),
    }
    audit_id = _audit(conn, actor, SPLIT_ACTION, ref)
    for f in fam_records:
        review_ref = {
            "producer": "resolve",
            "source": SPLIT_PATH,
            "decision_path": SPLIT_PATH,
            "left_entity_id": str(entity_id),
            "right_entity_id": f["new_entity_id"],
            "surface": f["name_surface"],
            "direction": f["direction"],
            "split_audit_id": audit_id,
            "claim_ids": f["moved_claim_ids"][:50],
        }
        conn.execute(
            text(
                "INSERT INTO km.review_items (kind, ref, impact) "
                "VALUES ('entity_merge', CAST(:ref AS jsonb), :imp)"
            ),
            {"ref": json.dumps(review_ref, ensure_ascii=False), "imp": float(counts["parent"])},
        )
    all_ids = [uuid.UUID(str(entity_id)), *[uuid.UUID(f["new_entity_id"]) for f in fam_records]]
    # OI-1349 (a personal store's: refused above on the shared one while the graph is on)
    reconcile_rows(
        conn,
        all_ids,
        keys=names,
        actor=actor,
    )
    _requeue_contradict(conn, all_ids, audit_id)
    enqueue_regen_pages(conn, [str(e) for e in all_ids], rerun=audit_id)
    # K3 lane L2 (AL-2.7; OI-1217): both ends of every relation the split dropped or re-pointed (the far end's page
    # included), and every page whose current revision cites one (lane L6's finder, once on the tree).
    queue_relation_ends(
        conn,
        [(d["relation_id"], d["subj_id"], d["obj_id"]) for d in rel["dropped"]]
        + [
            (m["relation_id"], m[side]["subj_id"], m[side]["obj_id"])
            for m in rel["repointed"]
            for side in ("before", "after")
        ],
        rerun=audit_id,
    )
    ref["audit_id"] = audit_id
    return ref


def rejoin_designator_family(
    conn,
    *,
    split_audit_id: int,
    new_entity_id: str,
    actor: str,
    by: str,
    cfg: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The split's inverse for ONE family: an audited ``merge_entities`` of the member into the
    parent, then the restoration a plain merge cannot know (claims' prior resolution_path, the
    aliases the split ADDED, the quotes / conf the split rewrote). ``cfg`` is REQUIRED, no default (D-2268): it carries
    the identity flags and the [graph] view handed to the merge; ``None`` says, out loud, "no configuration"."""
    from km.claims.merge import _audit, merge_entities
    from km.graph.contract.levers import graph_levers
    from km.graph.link.distinct import standing_notes
    from km.graph.subjects.listed import keys_of, reconcile_rows

    row = conn.execute(
        text("SELECT action, ref FROM km.audit_log WHERE id = :a"), {"a": split_audit_id}
    ).first()
    if row is None:
        raise ValueError(f"no audit row {split_audit_id}")
    if row.action != SPLIT_ACTION:
        raise ValueError(f"audit row {split_audit_id} is {row.action!r}, not {SPLIT_ACTION!r}")
    ref = row.ref
    fam = next((f for f in ref["families"] if f["new_entity_id"] == str(new_entity_id)), None)
    if fam is None:
        raise ValueError(f"{new_entity_id} is not a family of split {split_audit_id}")
    parent = uuid.UUID(ref["entity_id"])
    fold, intervals, canon = _cfg_flags(cfg)
    merge_ref = merge_entities(
        conn,
        winner=parent,
        loser=uuid.UUID(str(new_entity_id)),
        actor=actor,
        by=by,
        graph=None if cfg is None else graph_levers(cfg),
        fold=fold,
        intervals=intervals,
        canon=canon,
    )
    for cid, path in (fam.get("claim_paths") or {}).items():
        conn.execute(
            text("UPDATE km.claims SET resolution_path = :p WHERE claim_id = :c"),
            {"p": path, "c": cid},
        )
    names = keys_of(conn, [parent])
    for alias in fam.get("added_aliases") or []:
        conn.execute(
            text("DELETE FROM km.entity_aliases WHERE entity_id = :e AND alias = :a"),
            {"e": parent, "a": alias},
        )
    rel = ref.get("relations") or {}
    restored = 0
    for rp in rel.get("repointed") or []:
        if str(new_entity_id) not in rp.get("families", []):
            continue
        b = rp["before"]
        restored += conn.execute(
            text(
                "UPDATE km.relations SET quote = :q, extraction_conf = :c WHERE relation_id = :r"
                " AND subj_id = :s AND obj_id = :o"
            ),
            {
                "q": b["quote"],
                "c": b["conf"],
                "r": rp["relation_id"],
                "s": b["subj_id"],
                "o": b["obj_id"],
            },
        ).rowcount
    for rq in rel.get("requoted") or []:
        if str(new_entity_id) not in rq.get("families", []):
            continue
        restored += conn.execute(
            text("UPDATE km.relations SET quote = :q, extraction_conf = :c WHERE relation_id = :r"),
            {"q": rq["old_quote"], "c": rq["old_conf"], "r": rq["relation_id"]},
        ).rowcount
    out = {
        "split_audit_id": split_audit_id,
        "parent": str(parent),
        "member": str(new_entity_id),
        "merge_ref": {k: merge_ref[k] for k in ("winner", "loser")},
        "relations_restored": restored,
    }
    out["audit_id"] = _audit(conn, actor, REJOIN_ACTION, out)
    # OI-1349: the parent has lost names the split had added (``names``: as they stood)
    reconcile_rows(
        conn,
        [parent],
        keys=names,
        actor=actor,
    )
    if notes := standing_notes(
        merge_ref
    ):  # told to the person, not part of the act's record (D-2799)
        out["standing_records"] = notes
    return out


# ------------------------------------------------------------------------------------------
# command functions (CLI wiring in km.cli.main)
# ------------------------------------------------------------------------------------------
def unbind_designator_command(
    *,
    entity_ids: Sequence[str] = (),
    all_: bool = False,
    apply: bool = False,
    actor: str = "designator-split",
    detail_out: str | None = None,
) -> dict[str, Any]:
    """`km entities unbind-designator` — DRY-RUN by default (read-only; nothing written).

    ``--apply`` runs ONE transaction per entity. stdout carries COUNTS ONLY; ``--detail-out``
    writes entity ids by direction + per-entity summaries (+ surfaces) to a file the caller keeps
    under a gitignored local-only/ directory (corpus text never in a tracked file).

    ⚠ The report's ``relations`` block sums PER-ENTITY plans: a stored row touching TWO planned
    entities is counted once in each entity's plan, so it is NOT a row count (Fable branch r1
    NIT-2). The apply re-plans each entity inside its own transaction on LIVE state and writes such
    a row once."""
    from km.common.config import load_config
    from km.common.db import make_engine

    cfg = load_config().toml
    if apply:
        from km.graph.errors import ContractViolation
        from km.graph.subjects.detach import refuse_unbind_with_the_graph_on

        # REVIEW-L2-continuation m-6 (i): refused before the planning pass (the dry run reads only and stays open); a
        # ValueError, which the command's CLI reports as "refusing: ..."
        try:
            refuse_unbind_with_the_graph_on("unbind-designator", cfg)
        except ContractViolation as exc:
            raise ValueError(str(exc)) from exc
    engine = make_engine()
    plans: list[dict[str, Any]] = []
    refused: list[str] = []
    with engine.connect() as conn:
        if not conn.in_transaction():
            # the planning pass is READ-ONLY by construction: the server refuses any write
            conn.execute(text("SET TRANSACTION READ ONLY"))
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        ids = list(entity_ids) or (candidate_entities(conn) if all_ else [])
        if not ids and not all_:
            raise ValueError("no entity given (use --entity or --all)")
        for e in ids:
            try:
                p = plan_entity(conn, e)
            except ValueError:
                refused.append(e)
                continue
            if not p["families"]:
                refused.append(e)
                continue
            plans.append(p)
        # never committed: leaving the block rolls the read-only transaction back
    summaries = [summarize(p) for p in plans]
    report: dict[str, Any] = {
        "database": db,
        "mode": "apply" if apply else "dry-run",
        "entities_planned": len(plans),
        "entities_refused_nothing_to_split": len(refused),
        "by_direction_entities": dict(
            Counter(d for s in summaries for d in s["by_direction"])  # entity counted per direction
        ),
        "families": sum(s["families"] for s in summaries),
        "zero_claim_families": sum(s["zero_claim_families"] for s in summaries),
        "claims_moving": sum(s["claims_moving"] for s in summaries),
        "aliases_moving": sum(s["aliases_moving"] for s in summaries),
        "relations": {
            k: sum(s["relations"][k] for s in summaries)
            for k in ("repoint", "keep", "requote", "insert", "unmatched", "other_unknown")
        },
        "citability_report_only": {
            k: sum(s["citability"].get(k, 0) for s in summaries)
            for k in ("rows_written", "citable_before", "citable_after")
        },
        "family_set_sha": family_set_sha(plans),
    }
    applied: list[int] = []
    if apply:
        for p in plans:
            with engine.begin() as conn:
                ref = apply_entity(conn, str(p["entity"]["entity_id"]), actor=actor, cfg=cfg)
                applied.append(int(ref["audit_id"]))
        report["applied_audit_ids"] = len(applied)
    if detail_out:
        detail = {
            "report": report,
            "entities_by_direction": {
                d: sorted(s["entity_id"] for s in summaries if d in s["by_direction"])
                for d in DIRECTIONS
            },
            "summaries": summaries,
            "families": [
                {
                    "entity_id": str(p["entity"]["entity_id"]),
                    "direction": f.direction,
                    "family_key": f.key,
                    "surfaces": sorted(f.surfaces),
                    "claims": len(f.claim_ids),
                }
                for p in plans
                for f in p["families"].values()
            ],
            "applied_audit_ids": applied,
        }
        with open(detail_out, "w", encoding="utf-8") as fh:
            json.dump(detail, fh, ensure_ascii=False, indent=1, default=str)
    return report
