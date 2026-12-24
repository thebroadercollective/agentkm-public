"""Entity blocking candidate generation (Task 4).

FIVE-arm blocking (Design §5.2 + OI-71 + B5), all issued on the caller's connection inside the
caller's transaction (never a nested txn):

  1. **trgm** — trigram similarity of the entity surface against `entity_aliases.alias`;
  2. **translit** — the BIDIRECTIONAL cross-script arm (OI-71). It builds a probe set with
     ``translit_variants(surface)`` — for a Cyrillic surface: {GOST, BGN/PCGN} romanizations
     ∪ forward-exonym spellings ∪ surname-ending variants; for a Latin surface: the surface
     itself ∪ reverse-exonym Cyrillic spellings — and trigram-probes each against `alias`,
     `alias_translit` (GOST) and `alias_translit_en` (BGN/PCGN). This fires in BOTH directions
     (Херсон→Kherson AND Kherson→Херсон) and reaches exonym pairs no romanization can
     (Россия↔Russia, pg_trgm sim 0.154). Cross-script hits are CAPPED below ``accept_band`` by
     default (``resolution.cross_script_auto_accept=false``) so they can only ever mint a
     provisional + file an entity_merge review item (invariant 4, split-over-merge);
  2b. **pinyin** — the HAN arm (B5, session 101). ONE trigram probe against
     `alias_translit_pinyin` (migration 0049), which holds the tone-less pinyin of a HAN alias
     (北京 → "bei jing") and is NULL for every other surface. It fires in both directions: a Han
     surface probes its own pinyin, a Latin surface probes itself normalised. It is a separate
     arm rather than a third column on arm 2's Latin branch because that branch fires for every
     Latin surface and feeds the OI-110 `trgm_by_id` carry. Pinyin is lossy on homophones
     (史/使/始 all read `shi`), so `PINYIN_VIA` is a member of ``CROSS_SCRIPT_VIAS`` and an
     alias-only pinyin hit is CAPPED below ``accept_band`` — recall only, never an accept
     (invariant 4);
  3. **ann** — HNSW nearest neighbours of the surface+context description embedding against
     `entities.description_embedding`, filtered to cosine ≥ ``resolution.ann_block_cosine``;
  4. **ann_cross_script** — the CROSS-LINGUAL ANN arm (OI-71, 2026-08-07). The same neighbour
     list as arm 3, probed ``resolution.cross_script_ann_probe_k`` deep and filtered to entities
     on the OPPOSITE script from the surface (Cyrillic-alias test, the twin_sweep predicate) at
     cosine ≥ ``resolution.cross_script_ann_cosine``. It exists because arm 2 is pure trigram
     over romanized forms and cannot bridge a phonetic re-spelling (`Полар Рич` → `Polar Rich`
     vs the entity `Polar Reach`), which is why the run's G8 stage-(a) cross-lingual blocking
     recall was 14/22 = 0.6364 on the translit arm alone. Like arm 2 its hits are capped below
     ``accept_band``, so it can only ever ADD a candidate for the disambiguator/review queue —
     never auto-merge (invariant 4). Kill switch ``resolution.cross_script_ann_arm``.

Merged by max score per entity (``via`` = the winning arm), then ordered by
:func:`order_candidates` — score-desc with a deterministic tie-break that is ``entity_id.hex``
today and surface-salted under ``resolution.candidate_order_salted_tiebreak`` (OI-151 residual 1:
the hex key makes the lowest-UUID entity permanently candidate #1). Entities with
``status='merged'`` are excluded
everywhere. ``hard_id_match`` is a separate probe over the aliases.

**The hard-identifier arm (session-16b).** ``hard_id_match`` + ``hard_id_guard`` are the whole
arm, shared by ``resolve.py`` and ``relate.py`` so the two can never drift. The arm used to be
an invariant-4 bypass — it returned before blocking/decide with no eligibility check, no
ambiguity check, no similarity guard and no audit row, which is how one ``part_no`` token
collapsed 262 surfaces onto a single entity. It now binds only where BOTH names are one standard's number and nothing
else (:func:`km.claims.hardid.own_number`, OI-1399: the stored identifiers, which also hold numbers met in a passage,
are not read); declines a number that is the name of more than one non-merged entity; and audits both binds and declines.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, replace
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import text

from km.claims.entity_dedup import entity_forms
from km.claims.fa_key import ARABIC_LETTER_CLASS, FA_LANGUAGE, alias_key_fa, has_arabic_letter
from km.claims.false_merge_census import DECLINED_FALLTHROUGH, guard_disposition
from km.claims.hardid import OwnNumber, numbers_within, own_number
from km.claims.translit import fa_romanize_variants, han_pinyin, has_han, translit_variants
from km.common.config import cfg_value
from km.common.lang import Script, dominant_script
from km.graph.contract.fragments import standing_predicate
from km.ingest.embed import vector_literal

logger = logging.getLogger(__name__)

#: ``[resolution]`` defaults owned by this module, mirrored in ``km.toml``. Bare-dict callers
#: (eval adapters, ad-hoc ``resolve_entity``) must land on the SAME number as the stage.
_RES_DEFAULTS: dict = {
    # Session 27 (design §3 C2): the eff_polarity identity fold's kill switch. When true,
    # resolve substitutes eff_polarity(polarity, value_raw) for raw polarity in exactly the
    # three identity keys (norm_key / _text_assertion_key / _strict_proxy_key). CODE default
    # false == byte-identical pre-fold keys; the km.toml flip happens at the A/B verdict.
    # The negation token list is a MODULE CONSTANT (scope_vote.NEG_TOKENS), deliberately NOT
    # config (G7/F10: eval tools import the same constant — no threaded-config divergence).
    "polarity_fold_enabled": False,
    # OI-71 (2026-08-07): the CROSS-LINGUAL ANN blocking arm (arm 4). See `_cross_script_ann`.
    # Kill switch; the arm can only ever ADD candidates and can never auto-accept one.
    # DARK-BY-CODE (session-29 review nit 1): False here, matching how every other
    # session-29 lever landed (polarity_fold_enabled pattern). The km.toml key governs the
    # flip: since R-132-2 (session 132, the owner's flip ON) the key is in
    # config.ADMIN_EDITABLE_EXCLUDE, so no admin PUT can seed or overlay it (the ON CONFLICT
    # trap) — km.toml + the full worker restart is the only path, both directions.
    "cross_script_ann_arm": False,
    # Cosine floor for arm 4. Deliberately the SAME number as `ann_block_cosine` (0.55) — arm 4
    # introduces NO looseness the same-script ANN arm does not already have; it only stops a
    # cross-script neighbour from being crowded out of the top-k by same-script ones.
    # Measured (2026-08-07, live `km`, 24 planted worldspec cross-script twins → 21 with an
    # observable split pair, 50 cross-script entity pairs, description-embedding cosine computed
    # in Python from PK-fetched vectors): twins recalled at cosine >= 0.45 21/21, 0.50 20/21,
    # 0.55 18/21, 0.60 17/21, 0.65 12/21, 0.74 4/21, 0.82 0/21. Evidence:
    # eval/reports/session-29/oi18-twin-cosine-rederivation.md.
    "cross_script_ann_cosine": 0.55,
    # How deep into the ANN neighbour list arm 4 may look for an opposite-script entity. The
    # SAME query serves arms 3 and 4 (LIMIT max(blocking_top_k, this)), so this costs no extra
    # round trip — only a longer LIMIT on one already-HNSW-backed ORDER BY.
    "cross_script_ann_probe_k": 100,
    # OI-151 residual (1), session 29: replace the `(-score, entity_id.hex)` tie-break with a
    # SURFACE-SALTED one. See `order_candidates` for the measurement and the why-not-content
    # argument. DARK-BY-CODE (session-29 precedent): False here; the km.toml key governs the flip,
    # which is gated on a replay of the 5,404-row `two_high_llm` bind ledger.
    "candidate_order_salted_tiebreak": False,
}


#: The ``decision_path`` path A stamps on its own ``resolver.hard_id_bind`` ref (A6 / OI-170).
#: Path A never reaches ``decide.build_bind_audit_ref``, so this is the only place it is named;
#: ``false_merge_census.DISPOSITION_BY_PATH`` carries its disposition and a unit test pins the
#: two together.
HARD_ID_PATH = "hard_id"
POLARITY_FOLD_ENABLED_DEFAULT: bool = _RES_DEFAULTS["polarity_fold_enabled"]
CROSS_SCRIPT_ANN_ARM_DEFAULT: bool = _RES_DEFAULTS["cross_script_ann_arm"]
CROSS_SCRIPT_ANN_COSINE_DEFAULT: float = _RES_DEFAULTS["cross_script_ann_cosine"]
CROSS_SCRIPT_ANN_PROBE_K_DEFAULT: int = _RES_DEFAULTS["cross_script_ann_probe_k"]
CANDIDATE_ORDER_SALTED_TIEBREAK_DEFAULT: bool = _RES_DEFAULTS["candidate_order_salted_tiebreak"]

#: `via` of the cross-lingual ANN arm (OI-71 arm 4). Kept distinct from `'ann'` so the
#: invariant-4 cross-script cap, the audit ledger and any downstream census can tell a
#: cross-script semantic bridge from a same-script one.
ANN_CROSS_SCRIPT_VIA = "ann_cross_script"

#: `via` of the HAN/PINYIN arm (B5, session 101). Distinct from `'translit'` — which is the
#: Cyrillic↔Latin GOST/BGN/exonym arm — so the ledger, the census and any later reading can tell
#: a pinyin bridge from a Cyrillic one, and so widening one arm never silently widens the other.
PINYIN_VIA = "pinyin"

#: Arms whose hits are cross-SCRIPT by construction and therefore capped below `accept_band`
#: unless `resolution.cross_script_auto_accept` is set (invariant 4).
#: ⚠ `PINYIN_VIA` is a MEMBER, and that membership is the whole deterministic refusal behind the
#: B5 recall-only policy (owner ruling O-3 (i): the pinyin alias "may
#: never by itself accept a merge"). Pinyin is lossy on homophones — 史/使/始 all read `shi` —
#: so an alias-only pinyin hit must land in the middle band (`mint_provisional_review` + an
#: `entity_merge` review item) and can never auto-resolve. Removing it from this tuple opens a
#: direct false-merge channel; `tests/unit/claims/test_pinyin_alias.py` asserts the membership
#: AND the cap by name.
#: ⚠ The cap fences the DETERMINISTIC path only (round-1 review F6). A capped candidate sits at
#: `accept_band - 1e-3`, so it never enters `high` and never raises `two_high_llm` by itself — but
#: `decide.decide_with_llm` membership-checks only, so in a `two_high_llm` case raised by OTHER
#: candidates the disambiguator is shown the whole list and MAY bind a capped one. That residual
#: is guarded by `resolution.llm_accept_guard`, which is DARK (default False). "Recall only, never
#: an accept" is therefore exact for the code path, and the LLM path is the residual.
#: Farsi FA-B4 (session 141b, DESIGN §2.5): `FA_TRANSLIT_VIA` joins as a member for the pinyin
#: reason — the Persian romaniser is lossy (vowels unwritten, ث/س/ص → s), so an alias-only hit
#: is recall only.
#: `via` of the Persian ROMANISATION arm (migration 0070's `alias_translit_fa`).
FA_TRANSLIT_VIA = "translit_fa"

CROSS_SCRIPT_VIAS = ("translit", ANN_CROSS_SCRIPT_VIA, PINYIN_VIA, FA_TRANSLIT_VIA)

#: `via` of the Farsi FOLDED-KEY arm (migration 0070's `alias_key_fa`; Farsi DESIGN §2.5). An
#: exact equality on ``km.claims.fa_key.fa_key`` — F0 + ZWNJ deleted + casefold — which unifies
#: same-word spellings (علی‌رضا/علیرضا, علي/علی, كرمان/کرمان) and, through F0's harakat drop, the
#: harakat-only minimal pairs (عَلِمَ/عُلِّمَ). It is NOT cross-script, so it is not in
#: ``CROSS_SCRIPT_VIAS``: it is capped below `accept_band` UNCONDITIONALLY, by
#: ``RECALL_ONLY_VIAS``, which ``resolution.cross_script_auto_accept`` cannot lift — "an
#: exact-match on fa_key that unifies two DIFFERENT verbatim surfaces is routed to the
#: disambiguator, never auto-merged". Its hits are SCORED at the cap (``accept_band - 1e-3``),
#: so the arm is recall-only: it lifts a sub-cap candidate to the cap and never displaces an arm-1
#: hit scoring higher — an identical verbatim surface (trigram 1.0) or a verbatim near-pair at or
#: above ``accept_band`` keeps its ``trgm`` label and score exactly as today (review r1 MEDIUM-1).
FA_KEY_VIA = "fa_key"

#: Arms capped below `accept_band` whatever any lever says (Farsi FA-B4).
RECALL_ONLY_VIAS = (FA_KEY_VIA,)

_CYRILLIC = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")


@dataclass(frozen=True)
class Candidate:
    entity_id: UUID
    score: float
    via: str  # 'trgm' | 'translit' | 'ann' | 'ann_cross_script' | 'hard_id'
    ann_cosine: float | None = None  # description-embedding cosine of THIS entity vs the
    # surface+context query vector, carried so decide can see "exact-surface trigram won but
    # semantics do not corroborate" (OI-17). None = not known for this candidate. Populated for
    # the TOP candidate WHEN it is the trgm winner (recomputed via PK if the ANN arm dropped it).
    trgm_score: float = 0.0  # OI-110: max trigram (alias/translit) similarity for THIS entity, 0.0
    # when neither surface arm hit it. decide's ANN guard (B1) reads it to tell an ANN top candidate
    # that is *surface-corroborated* (trgm_score high) from one riding a collapsed embedding alone.
    desc_len: int | None = None  # OI-110: length of the entity's stored description; 0 = the entity
    # was minted with an empty description (its cosine is structurally unassessable), None = unknown.
    # decide's homonym guard (B2) will not divert on a provably-unassessable (desc_len == 0) target.


def _has_cyrillic(s: str) -> bool:
    return any(ch in _CYRILLIC for ch in s)


#: Farsi FA-B4: the Postgres ARE spelling of "carries an Arabic letter" (literal characters, a
#: UTF8 database), generated from the shared fold module — never hand-spelled.
_ARABIC_SQL_RE = f"[{ARABIC_LETTER_CLASS}]"


def order_candidates(candidates: list[Candidate], *, surface: str, cfg) -> list[Candidate]:
    """Score-desc ordering with a deterministic tie-break — OI-151 residual (1). Pure.

    **The defect.** The tie-break was `entity_id.hex`, so the lowest-UUID entity is permanently
    candidate #1 in the disambiguator prompt for every tie it joins (this is how `mNexspike` won
    the `UK` surface at a three-way trigram-1.0 tie). Measured on the run's own bind ledger
    (2026-08-07, live `km`, 5,404 `two_high_llm` binds): **4,027 (74.5%) had an exact score tie
    between the top two candidates** — the tie-break, not the score, chose slot 1 — and in
    4,027/4,027 the lower-UUID entity was ordered first. The disambiguator then picked slot 1 at
    **65.7% / 42.6% / 38.4% / 26.6%** for tie groups of 2 / 3 / 4 / 5 candidates against chance
    50% / 33.3% / 25% / 20%: a measured ~1.3-1.5x position bias, ~557 binds' worth of excess,
    aimed by an arbitrary UUID sort.

    **Why the replacement is salted with the SURFACE and not derived from entity content.** A
    content-derived key (`canonical_name` collation, a hash of the entity's description) is
    *isomorphic to the bug*: it is still a fixed per-entity key, so some entity is still
    permanently first in every tie it joins — only the identity of the favoured entity changes,
    and a `canonical_name` sort makes it worse by correlating slot 1 with a content property
    (names starting with a digit or `A`). Determinism does not require a fixed ranking; it
    requires the SAME INPUT to give the same output. Keying the tie-break on
    `blake2b(surface || entity_id)` is:

      * **replay-stable** — pure function of data already in the row; no PYTHONHASHSEED (that is
        why this is not `hash()`), no clock, no RNG state, no DB order dependence;
      * **input-order independent** — the key is per candidate, not positional;
      * **unbiased across surfaces** — no entity is systematically first, so LLM position bias
        can no longer accrete onto one magnet entity.

    It does NOT remove the disambiguator's position bias (a prompt/serving property); it removes
    the *systematic accumulation* of that bias onto a fixed entity. Score always dominates.
    """
    salted = bool(
        cfg_value(
            cfg,
            "resolution.candidate_order_salted_tiebreak",
            _RES_DEFAULTS["candidate_order_salted_tiebreak"],
        )
    )
    if not salted:
        return sorted(candidates, key=lambda c: (-c.score, c.entity_id.hex))
    salt = surface.encode("utf-8")
    return sorted(
        candidates,
        key=lambda c: (
            -c.score,
            hashlib.blake2b(salt + c.entity_id.bytes, digest_size=16).digest(),
        ),
    )


def _ef_search(cfg) -> int:
    """entity-blocking HNSW ef_search — resolution.* wins, retrieval.* is the current home."""
    ef = cfg_value(cfg, "resolution.entity_blocking_ef_search", None)
    if ef is None:
        ef = cfg_value(cfg, "retrieval.entity_blocking_ef_search")
    return int(ef)


#: E9 B4 W4.1's pre-registered Han trigram floor. Moves only on B6 Han-name-pack evidence.
DEFAULT_HAN_TRGM_FLOOR = 0.6


def _trgm_arm(conn, column: str, probe: str, top_k: int) -> list[tuple[UUID, float, int, str]]:
    # OI-110: also carry coalesce(length(description),0) so every merged Candidate can carry
    # desc_len without an extra query (the entities row is already joined here).
    # W8-3 lane Z (E9 B4 W4.1): the row also carries the MATCHED ALIAS TEXT, because the Han
    # fence reads BOTH surfaces and this helper is the only place that has the alias. E9
    # requires the return-shape change to reach EVERY caller in the same commit; there are
    # exactly two — `_cross_script_arm` below and arm 1 in `blocking_candidates` — and both
    # are updated here and exercised by the fixture replay.
    rows = conn.execute(
        text(
            f"SELECT a.entity_id, similarity(a.{column}, :s) AS score, "
            "       coalesce(length(e.description), 0) AS dlen, "
            f"       a.{column} AS alias_text "
            "  FROM km.entity_aliases a JOIN km.entities e USING (entity_id) "
            f" WHERE a.{column} % :s AND e.status <> 'merged' "
            " ORDER BY score DESC LIMIT :k"
        ),
        {"s": probe, "k": top_k},
    ).all()
    return [(r.entity_id, float(r.score), int(r.dlen), str(r.alias_text or "")) for r in rows]


def han_trgm_floor(cfg: dict) -> float:
    """``[resolution].han_trgm_floor`` — E9 B4 W4.1's PRE-REGISTERED 0.6.

    A NEW km.toml key at its CODE default: W8-3 changes no lever VALUE, and a new key with a
    code default is code, not a flip (charter §3). It moves only on B6 Han-name-pack evidence.
    ⚠ `resolution.` is an ADMIN_EDITABLE_PREFIX, so the key also sits in
    ``ADMIN_EDITABLE_EXCLUDE`` — without that an admin PUT could move a pre-registered floor.
    """
    return float(cfg_value(cfg, "resolution.han_trgm_floor", DEFAULT_HAN_TRGM_FLOOR))


def _han_fenced(surface: str, alias: str, score: float, floor: float) -> bool:
    """True → DROP this arm-1 candidate. E9 B4 W4.1's exact predicate.

    Deterministic and model-free — the NON-MODEL mechanism D-IMPL-191's companion rule
    requires. It only ever DROPS a candidate, so it cannot create a false merge (invariant 4,
    split over merge).

    Blast radius TODAY is NONE: no zh entity exists. The fence must land BEFORE any zh
    ingest — landing it after zh entities are minted turns the blast radius from none into a
    full re-resolve (E9 B4's entry criterion).
    """
    return (
        dominant_script(surface)[0] is Script.HAN
        and dominant_script(alias)[0] is Script.HAN
        and score < floor
    )


def _cross_script_arm(conn, surface: str, top_k: int) -> list[tuple[UUID, float, int]]:
    """OI-71 bidirectional cross-script blocking arm. Returns the best (score, desc_len) per
    entity across the probe×column grid, keyed by entity_id.

    Firing rule (per the OI-71 review's blocking amendment):
      * Cyrillic surface → probe every ``translit_variants`` member (GOST, BGN, exonyms,
        surname variants) against ``alias``, ``alias_translit`` and ``alias_translit_en``;
      * Latin surface → ALWAYS fire: probe the surface itself against ``alias_translit`` and
        ``alias_translit_en`` (English sources' romanization lands in those columns; probing
        ``alias`` with the raw surface would just duplicate arm 1), plus any reverse-exonym
        Cyrillic spellings against ``alias``.

    Cost: up to 3 columns × ≤4 probes per Cyrillic surface, and ~2 GIN lookups for every Latin
    surface (the majority population in EN docs) — all GIN-indexed. Resolve is not the ingest
    bottleneck (extract is ≈96% of wall clock) but this is the added hot-path cost.
    """
    best: dict[UUID, tuple[float, int]] = {}

    def _probe(column: str, probe: str) -> None:
        for eid, score, dlen, _alias in _trgm_arm(conn, column, probe, top_k):
            cur = best.get(eid)
            if cur is None or score > cur[0]:
                best[eid] = (score, dlen)

    probes = translit_variants(surface)
    if _has_cyrillic(surface):
        for p in probes:
            _probe("alias", p)
            _probe("alias_translit", p)
            _probe("alias_translit_en", p)
    else:
        _probe("alias_translit", surface)
        _probe("alias_translit_en", surface)
        for p in probes:
            if p != surface:  # reverse-exonym Cyrillic spellings differ from the Latin surface
                _probe("alias", p)

    return [(eid, s, d) for eid, (s, d) in best.items()]


def _pinyin_probe(surface: str) -> str | None:
    """The probe string the B5 pinyin arm fires, or ``None`` when the surface cannot make one.

    Two directions, one column:

    * a surface carrying Han → its own tone-less pinyin (``郑州`` → ``zheng zhou``). This is the
      HOMOPHONE direction, and it is the one the known-worse leg exercises: ``政州`` probes
      ``zheng zhou`` too and reaches ``郑州``'s row. Reaching it is CORRECT (recall); accepting
      it is what the cap forbids.
    * a surface with no Han but at least one ASCII letter → the surface itself, normalised
      EXACTLY as the column is written (whitespace collapsed, lowercased), so a pinyin-spelled
      mention ``Zhengzhou`` / ``zheng zhou`` trigram-matches the stored romanization.

    Everything else — a Cyrillic-only surface, digits, punctuation — returns ``None`` and the
    arm fires no query at all. A Cyrillic surface can only reach a pinyin column through the
    trigram operator by accident, and the query is not worth the round trip.
    """
    pinyin = han_pinyin(surface)
    if pinyin is not None:
        return pinyin
    if not any(ch.isascii() and ch.isalpha() for ch in surface):
        return None
    return " ".join(surface.split()).lower() or None


def _pinyin_arm(
    conn, surface: str, top_k: int, han_floor: float = DEFAULT_HAN_TRGM_FLOOR
) -> list[tuple[UUID, float, int]]:
    """B5 pinyin blocking arm — ONE trigram probe against ``alias_translit_pinyin``.

    Why its own arm and not a third column on the OI-71 Latin branch of `_cross_script_arm`
    (which would inherit the cap for free): that branch fires for EVERY Latin surface, so a
    pinyin column there would run on the whole RU/EN population and feed the OI-110 per-entity
    `trgm_by_id` carry that `decide`'s guards read — a blast radius on non-zh work that this
    row cannot measure. This arm probes ONE column and never touches `trgm_by_id`.

    ⚠ It does NOT "fire only on a pinyin-shaped probe" — that sentence was wrong in the plan and
    in the first draft of this docstring (round-1 review F5). `_pinyin_probe` returns a probe for
    EVERY surface carrying an ASCII letter, so the arm runs for the whole EN/Latin population as
    well. What it does not do is widen the OI-71 arm's probe×column grid or feed the OI-110 carry.

    Cost: ONE GIN-indexed `%` lookup (`entity_aliases_translit_pinyin_trgm`, migration 0049) per
    Latin or Han surface on the resolve hot path, and none at all when `_pinyin_probe` returns
    None (a Cyrillic-only or letter-less surface). MEASURED on `km_test_a` with the column
    all-NULL: `Execution Time: 0.065 ms`, `Buffers: shared hit=3`
    (`eval/reports/session-101/lane-a/f5-hotpath-cost.txt`). That is a FLOOR on an empty table,
    not a corpus reading — re-measure on `km` before the zh rehearsal.
    """
    probe = _pinyin_probe(surface)
    if probe is None:
        return []
    # OI-443 RULED — owner decision D5 option (b), session 102 (D-IMPL-309): the pinyin arm is
    # fenced behind the SAME Han fence as arm 1, so a pair W4.1 drops cannot re-enter here.
    #
    # The query is written out rather than routed through `_trgm_arm` because the fence needs
    # something no other arm reads: the alias's OWN HAN TEXT and the HAN-PAIR similarity. The
    # pinyin column holds `zheng zhou`, and fencing on the pinyin score would be a different
    # predicate with a different floor — exactly the "the fence means two things" defect the
    # ruling closes. Everything else (WHERE, ORDER BY, LIMIT, the merged-status filter) is arm
    # 1's shape, and the drop decision is `_han_fenced` itself, so there is ONE predicate.
    rows = conn.execute(
        text(
            "SELECT a.entity_id, similarity(a.alias_translit_pinyin, :p) AS score, "
            "       coalesce(length(e.description), 0) AS dlen, "
            "       a.alias AS alias_text, "
            "       similarity(a.alias, :s) AS han_score "
            "  FROM km.entity_aliases a JOIN km.entities e USING (entity_id) "
            " WHERE a.alias_translit_pinyin % :p AND e.status <> 'merged' "
            " ORDER BY score DESC LIMIT :k"
        ),
        {"p": probe, "s": surface, "k": top_k},
    ).all()
    best: dict[UUID, tuple[float, int]] = {}
    for r in rows:
        if _han_fenced(surface, str(r.alias_text or ""), float(r.han_score), han_floor):
            continue  # D5(b): the W4.1 fence dropped this pair from arm 1 — it stays dropped
        eid, score, dlen = r.entity_id, float(r.score), int(r.dlen)
        cur = best.get(eid)
        if cur is None or score > cur[0]:
            best[eid] = (score, dlen)
    return [(eid, s, d) for eid, (s, d) in best.items()]


def _fa_key_arm(conn, surface: str, language: str, top_k: int) -> list[tuple[UUID, int]]:
    """Farsi FA-B4 folded-key arm: exact ``alias_key_fa`` equality, fa surfaces ONLY.

    Language-gated (r1 finding 3): an ``ar``/``ur``/``ps`` surface fires no query at all, and
    only ``fa`` aliases carry the column. Cost: ONE partial-btree equality lookup
    (``entity_aliases_key_fa``) per fa surface, none for any other. Returns (entity_id, desc_len).
    """
    key = alias_key_fa(surface, language)
    if key is None:
        return []
    rows = conn.execute(
        text(
            "SELECT DISTINCT a.entity_id, coalesce(length(e.description), 0) AS dlen "
            "  FROM km.entity_aliases a JOIN km.entities e USING (entity_id) "
            " WHERE a.alias_key_fa = :k AND e.status <> 'merged' "
            " ORDER BY a.entity_id LIMIT :n"
        ),
        {"k": key, "n": top_k},
    ).all()
    return [(r.entity_id, int(r.dlen)) for r in rows]


def _fa_translit_arm(
    conn, surface: str, language: str, top_k: int
) -> list[tuple[UUID, float, int]]:
    """Farsi FA-B4 Persian-romanisation arm, both directions (the pinyin pattern):

    * an ``fa`` surface carrying an Arabic letter → each of its ≤ 4 romanisations
      (``translit.fa_romanize_variants``) probes the verbatim ``alias`` column (where Latin
      aliases live; an Arabic or Cyrillic alias shares no trigram with a Latin probe);
    * a Latin-only surface (no Arabic, Cyrillic or Han letter) → itself, normalised as the column
      is written, probes ``alias_translit_fa``;
    * anything else (an ``ar`` surface, a Cyrillic or Han surface) fires no query.

    Cost: ≤ 4 GIN `%` lookups per fa surface; ONE per Latin surface on the resolve hot path,
    against a column that is NULL on every non-fa alias (GIN indexes no NULL rows).
    Hits are capped below `accept_band` (``FA_TRANSLIT_VIA`` ∈ ``CROSS_SCRIPT_VIAS``) and, like
    the pinyin arm, do NOT write ``trgm_by_id`` (a lossy-romanisation hit is not verbatim-surface
    corroboration for decide's ANN/homonym guards).
    """
    best: dict[UUID, tuple[float, int]] = {}

    def _keep(rows) -> None:
        for eid, score, dlen, _alias in rows:
            cur = best.get(eid)
            if cur is None or score > cur[0]:
                best[eid] = (score, dlen)

    if has_arabic_letter(surface):
        if language != FA_LANGUAGE:
            return []
        for probe in fa_romanize_variants(surface):
            _keep(_trgm_arm(conn, "alias", probe, top_k))
    else:
        if _has_cyrillic(surface) or has_han(surface):
            return []
        probe = " ".join(surface.split()).lower()
        if not any(ch.isalpha() for ch in probe):
            return []
        _keep(_trgm_arm(conn, "alias_translit_fa", probe, top_k))
    return [(eid, sc, d) for eid, (sc, d) in best.items()]


def block_candidates(
    conn,
    cfg,
    llm,
    *,
    surface: str,
    context: str,
    language: str,
    embedding: list[float] | None = None,
) -> list[Candidate]:
    """Union the three blocking arms into a deduped, sorted `Candidate` list.

    ``embedding`` is a precomputed surface+context vector — Task 7 batches every surface
    through ONE ``embed_texts`` call and passes vectors in; only ad-hoc callers let this
    embed internally via ``llm``.
    """
    top_k = int(cfg_value(cfg, "resolution.blocking_top_k"))
    ann_min = float(cfg_value(cfg, "resolution.ann_block_cosine"))
    accept_band = float(cfg_value(cfg, "resolution.accept_band"))
    # OI-71 invariant-4 safety: cross-script hits are capped below accept_band unless an owner
    # explicitly opts in, so decide() can never auto-resolve one (it lands in the middle band →
    # mint_provisional_review + entity_merge review item). Default false; no km.config row exists.
    cross_script_auto_accept = bool(cfg_value(cfg, "resolution.cross_script_auto_accept", False))

    # arm → {entity_id: score}; process in priority order so ties keep the earlier arm.
    arms: list[tuple[str, list[tuple[UUID, float]]]] = []
    # OI-110: per-entity trigram score (max over the alias + translit surface arms) and description
    # length, carried onto every Candidate so decide's ANN/homonym guards can read them.
    trgm_by_id: dict[UUID, float] = {}
    desc_len_by_id: dict[UUID, int] = {}

    # Arm 1: trigram over alias.
    # W8-3 lane Z (E9 B4 W4.1): the HAN FENCE, applied to arm 1 ONLY. Arms 3/4 are embedding
    # arms already capped below `accept_band`, and arm 2 never produces a Han probe.
    # ⚠ ARM 2b IS FENCED TOO, since OI-443 was RULED (owner decision D5 option (b), session 102,
    # D-IMPL-309). Arm 2b derives a HAN-DERIVED probe — a Han surface probes its own pinyin — so
    # a pair this fence DROPPED from arm 1 used to re-enter through 2b. Measured on km_test_a:
    # similarity('北京市','北京') = 0.40, below the 0.6 floor and fenced out of arm 1, while
    # similarity('bei jing shi','bei jing') = 0.69, above `reject_band` and therefore a middle-band
    # candidate via `pinyin` (same shape: 郑州市/郑州 0.40 vs 0.69). Pinyin similarity runs higher
    # than Han-character similarity on short strings because each character becomes 2-6 letters.
    # `_pinyin_arm` now applies `_han_fenced` to the alias's OWN Han text and the HAN-pair
    # similarity, so the fence means one thing on both arms.
    # ⚠ COST, recorded rather than discovered later: this retires the Han→Han HOMOPHONE direction
    # (史/使/始 have Han similarity 0.0, far below the floor). A Han surface no longer reaches its
    # homophones; a LATIN pinyin-spelled mention still reaches every one of them, because the
    # fence requires BOTH surfaces Han-dominant. Pinned by
    # `tests/unit/claims/test_pinyin_alias.py::test_the_han_fence_pairs_do_NOT_re_enter_through_the_pinyin_arm`
    # and its two companions.
    han_floor = han_trgm_floor(cfg)
    trgm_rows = [
        row
        for row in _trgm_arm(conn, "alias", surface, top_k)
        if not _han_fenced(surface, row[3], row[1], han_floor)
    ]
    for eid, score, dlen, _alias in trgm_rows:
        trgm_by_id[eid] = max(trgm_by_id.get(eid, 0.0), score)
        desc_len_by_id[eid] = dlen
    arms.append(("trgm", [(eid, score) for eid, score, _dlen, _alias in trgm_rows]))

    # Arm 2: bidirectional cross-script trigram (OI-71) — GOST + BGN + exonym probes against
    # alias / alias_translit / alias_translit_en, fired for BOTH Cyrillic and Latin surfaces.
    translit_rows = _cross_script_arm(conn, surface, top_k)
    for eid, score, dlen in translit_rows:
        trgm_by_id[eid] = max(trgm_by_id.get(eid, 0.0), score)
        desc_len_by_id[eid] = dlen
    arms.append(("translit", [(eid, score) for eid, score, _ in translit_rows]))

    # Arm 2b: the B5 PINYIN arm. Additive only, and capped below `accept_band` by
    # `CROSS_SCRIPT_VIAS` at the bottom of this function.
    # ⚠ It deliberately does NOT write `trgm_by_id`. That carry is OI-110's "this entity is
    # surface-corroborated" signal, read by decide's ANN and homonym guards; a pinyin hit is
    # corroboration by a HOMOPHONE-LOSSY surface (史/使/始 all read `shi`), so feeding it there
    # would tell those guards the opposite of the truth. `desc_len_by_id` IS filled, by
    # setdefault — it is a fact about the entity, not a score, and setdefault cannot lower a
    # value another arm already carried.
    pinyin_rows = _pinyin_arm(conn, surface, top_k, han_floor)
    for eid, _score, dlen in pinyin_rows:
        desc_len_by_id.setdefault(eid, dlen)
    arms.append((PINYIN_VIA, [(eid, score) for eid, score, _ in pinyin_rows]))

    # Arm 2c: the Farsi FOLDED-KEY arm (FA-B4). Exact `alias_key_fa` equality, scored AT THE CAP
    # (`accept_band - 1e-3`) — RECALL-ONLY (DESIGN §2.5). Review r1 MEDIUM-1: scored 1.0, a hit
    # DISPLACED a same-script arm-1 hit in [accept_band, 1.0) on the strict `>` below (a verbatim
    # ZWNJ/harakat near-pair at trgm 0.886 became fa_key, then capped → review), an undeclared
    # demotion. At the cap it can only LIFT a sub-cap candidate to the cap (the recall case) and
    # never displace a higher score; an identical verbatim alias (trgm 1.0) keeps `trgm`. The
    # unconditional RECALL_ONLY_VIAS cap below stays as defence. Like the pinyin arm it does not
    # write `trgm_by_id`; `desc_len_by_id` by setdefault.
    fa_key_score = accept_band - 1e-3
    fa_key_rows = _fa_key_arm(conn, surface, language, top_k)
    for eid, dlen in fa_key_rows:
        desc_len_by_id.setdefault(eid, dlen)
    arms.append((FA_KEY_VIA, [(eid, fa_key_score) for eid, _ in fa_key_rows]))

    # Arm 2d: the Persian ROMANISATION arm (FA-B4) — capped via CROSS_SCRIPT_VIAS.
    fa_translit_rows = _fa_translit_arm(conn, surface, language, top_k)
    for eid, _score, dlen in fa_translit_rows:
        desc_len_by_id.setdefault(eid, dlen)
    arms.append((FA_TRANSLIT_VIA, [(eid, score) for eid, score, _ in fa_translit_rows]))

    # Arm 3: ANN over description_embedding. `vec` is the non-Optional binding both ANN probes
    # (this one and the OI-17 cosine recovery below) read — assigning back into `embedding`
    # would keep its declared `| None`, since `llm` is untyped.
    vec: list[float] = (
        embedding if embedding is not None else llm.embed_texts([f"{surface} — {context}"])[0]
    )
    ef = _ef_search(cfg)
    conn.execute(text("SELECT set_config('hnsw.ef_search', :ef, true)"), {"ef": str(ef)})
    # OI-71 arm 4: ONE query serves both ANN arms. `limit_k` widens only the LIMIT of an ORDER BY
    # that is already HNSW-backed; `ann_rows[:top_k]` below is byte-identical to the old
    # `LIMIT top_k` result, so arm 3's semantics are unchanged by construction.
    cross_ann_on = bool(
        cfg_value(cfg, "resolution.cross_script_ann_arm", _RES_DEFAULTS["cross_script_ann_arm"])
    )
    cross_ann_min = float(
        cfg_value(
            cfg, "resolution.cross_script_ann_cosine", _RES_DEFAULTS["cross_script_ann_cosine"]
        )
    )
    probe_k = int(
        cfg_value(
            cfg, "resolution.cross_script_ann_probe_k", _RES_DEFAULTS["cross_script_ann_probe_k"]
        )
    )
    limit_k = max(top_k, probe_k) if cross_ann_on else top_k
    ann_rows = conn.execute(
        text(
            "SELECT e.entity_id, 1 - (e.description_embedding <=> CAST(:v AS vector)) AS score, "
            "       coalesce(length(e.description), 0) AS dlen, "
            # Script is a property of the entity's ALIASES, not of canonical_name: an entity
            # written in two scripts has one canonical name (and a store from before OI-1395 holds
            # the Cyrillic ones romanised). Same predicate twin_sweep uses.
            "       EXISTS (SELECT 1 FROM km.entity_aliases al "
            "                WHERE al.entity_id = e.entity_id AND al.alias ~ '[А-Яа-яЁё]') AS cyr, "
            # Farsi FA-B4: the Arabic-script flag, generated from km.common.fa_fold's letter set.
            # Bound, not interpolated, so the class literal never meets SQL quoting.
            "       EXISTS (SELECT 1 FROM km.entity_aliases al "
            "                WHERE al.entity_id = e.entity_id AND al.alias ~ :ara_re) AS ara "
            "  FROM km.entities e "
            " WHERE e.status IN ('active', 'provisional') AND e.description_embedding IS NOT NULL "
            " ORDER BY e.description_embedding <=> CAST(:v AS vector) LIMIT :k"
        ),
        {"v": vector_literal(vec), "k": limit_k, "ara_re": _ARABIC_SQL_RE},
    ).all()
    ann_cos: dict[UUID, float] = {r.entity_id: float(r.score) for r in ann_rows}
    for r in ann_rows:
        desc_len_by_id.setdefault(r.entity_id, int(r.dlen))
    arms.append(
        (
            "ann",
            [(r.entity_id, float(r.score)) for r in ann_rows[:top_k] if float(r.score) >= ann_min],
        )
    )

    # Arm 4: the CROSS-LINGUAL ANN arm (OI-71). Arm 2 (translit) is pure trigram over romanized
    # forms and therefore cannot bridge a PHONETIC re-spelling: measured on live `km`,
    # `Полар Рич` romanizes to `Polar Rich` while the EN entity is `Polar Reach`, which is why
    # the run's G8 stage-(a) cross-lingual blocking recall was 14/22 = 0.6364 on that arm alone.
    # Description-embedding proximity is the complementary signal, but a cross-script neighbour
    # sits at cosine 0.43–0.79 (measured) and is routinely crowded out of arm 3's `blocking_top_k`
    # = 10 by same-script neighbours. Arm 4 reserves candidate slots for opposite-script entities
    # from the SAME neighbour list, deeper in.
    #
    # Invariant 4 (split over merge): this arm only ever ADDS candidates. Its hits keep their raw
    # cosine (the cross-script cap below only ever lowers a score, never raises one), so a hit at
    # cosine < `reject_band` cannot even reach the middle band, and a hit at/above `accept_band`
    # is capped BELOW it — `decide()` can never auto-resolve one. The maximum outcome is a
    # provisional mint + an `entity_merge` review item for a human.
    if cross_ann_on:
        surface_cyr = _has_cyrillic(surface)
        # Farsi FA-B4: Arabic-aware. "Opposite script" is now a difference on EITHER flag
        # (Cyrillic or Arabic). With no Arabic-script alias in the store (every entity's `ara`
        # is false) and a non-Arabic surface, this is byte-identical to the Cyrillic-only test.
        surface_ara = has_arabic_letter(surface)
        cross_hits = [
            (r.entity_id, float(r.score))
            for r in ann_rows
            if (bool(r.cyr) != surface_cyr or bool(r.ara) != surface_ara)
            and float(r.score) >= cross_ann_min
        ][:top_k]
        arms.append((ANN_CROSS_SCRIPT_VIA, cross_hits))

    # Merge: max score per entity, winning arm recorded as `via`. Carry the UNFILTERED ANN cosine
    # (even below ann_block_cosine) so decide can weigh semantic corroboration (OI-17), plus the
    # trigram score and description length for decide's ANN/homonym guards (OI-110).
    #
    # RELABEL-ON-TIE (owner R-131-26, lane O71): arm 4 re-reads arm 3's OWN neighbour list, so for every
    # opposite-script entity arm 3 already holds it arrives with the SAME score, and a strict `>` kept
    # arm 3's plain `ann` label — uncorroborated, so the filing predicate dropped the pair below its floor
    # (the MJ-2 population arm 4 exists for). On an exact tie with plain `ann`, the cross-script label
    # wins. Only arm 4 carries ANN_CROSS_SCRIPT_VIA and arm 4 runs only with the lever on, so lever OFF is
    # unchanged; a relabelled hit takes the cross-script cap below (invariant 4: review only).
    # The `via == ANN_CROSS_SCRIPT_VIA` and `cur.via == "ann"` conjuncts are DEFENSIVE: under today's arm order only
    # arm 4 follows arm 3, so no test can tell them apart from the bare tie (equivalent mutants, Fable r2 NIT-1).
    best: dict[UUID, Candidate] = {}
    for via, hits in arms:
        for entity_id, score in hits:
            cur = best.get(entity_id)
            relabel_tie = (
                cur is not None
                and via == ANN_CROSS_SCRIPT_VIA
                and cur.via == "ann"
                and score == cur.score
            )
            if cur is None or score > cur.score or relabel_tie:
                best[entity_id] = Candidate(
                    entity_id=entity_id,
                    score=score,
                    via=via,
                    ann_cosine=ann_cos.get(entity_id),
                    trgm_score=trgm_by_id.get(entity_id, 0.0),
                    desc_len=desc_len_by_id.get(entity_id),
                )

    # OI-71 invariant-4 cap: unless opted in, clamp every CROSS_SCRIPT_VIAS hit (via='translit',
    # 'ann_cross_script' and — since B5 — 'pinyin') just below accept_band so decide() lands it in
    # the middle band (mint_provisional_review) and can never auto-resolve a cross-script pair.
    # Same-script arms (trgm/ann) are untouched.
    cap = accept_band - 1e-3
    if not cross_script_auto_accept:
        for eid, cand in list(best.items()):
            if cand.via in CROSS_SCRIPT_VIAS and cand.score > cap:
                best[eid] = replace(cand, score=cap)
    # Farsi FA-B4: the folded-key arm's cap is UNCONDITIONAL — no lever lifts it.
    for eid, cand in list(best.items()):
        if cand.via in RECALL_ONLY_VIAS and cand.score > cap:
            best[eid] = replace(cand, score=cap)

    ordered = order_candidates(list(best.values()), surface=surface, cfg=cfg)
    # OI-17: only the exact-surface trgm winner can be diverted by decide's homonym guard. If the
    # ANN arm dropped its cosine (below ann_block_cosine AND outside the top-k), recover it with an
    # exact PK lookup so decide can assess semantic corroboration — a same-conn READ, no model call.
    # A distant cosine is exactly the signal; NaN (zero/degenerate embedding) or a missing embedding
    # leaves it non-finite/None → decide preserves auto-resolve.
    if ordered and ordered[0].via == "trgm" and ordered[0].ann_cosine is None:
        top = ordered[0]
        row = conn.execute(
            text(
                "SELECT 1 - (description_embedding <=> CAST(:v AS vector)) AS cos "
                "  FROM km.entities WHERE entity_id = :e AND description_embedding IS NOT NULL"
            ),
            {"v": vector_literal(vec), "e": top.entity_id},
        ).first()
        if row is not None:
            ordered[0] = replace(top, ann_cosine=float(row.cos))
    return ordered


class HardIdMatch(NamedTuple):
    """One accepted hard-identifier probe hit — ``(entity_id, kind, value)``.

    A NamedTuple (not a bare UUID) so the caller can AUDIT what actually bound. It is still a
    3-tuple, so ``entity_id, kind, value = match`` works.
    """

    entity_id: UUID
    kind: str
    value: str


#: the digits an alias may write a number in: ASCII, Arabic-Indic, Persian, full-width
_DIGIT_SETS = ("0123456789", "٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹", "０１２３４５６７８９")


def number_owners(conn, number: OwnNumber, *, within: bool = False) -> list[UUID]:
    """The entities, of any status, one of whose aliases IS ``number`` (:func:`km.claims.hardid.own_number`), by id;
    ``within``: one of whose aliases has it anywhere (:func:`km.claims.hardid.numbers_within`), to propose a pair by. The
    aliases are found by the number's longest run of digits (the trigram index), then read by the one rule."""
    run = max(re.findall(r"\d+", number.number), key=len)
    patterns = [f"%{run.translate(str.maketrans(_DIGIT_SETS[0], to))}%" for to in _DIGIT_SETS]
    rows = conn.execute(
        text(
            "SELECT entity_id, alias FROM km.entity_aliases WHERE alias LIKE ANY(CAST(:p AS text[]))"
        ),
        {"p": patterns},
    ).all()
    if within:
        return sorted({r.entity_id for r in rows if number in numbers_within(r.alias)}, key=str)
    return sorted({r.entity_id for r in rows if own_number(r.alias) == number}, key=str)


def hard_id_match(conn, surface: str, *, declined: list[dict] | None = None) -> HardIdMatch | None:
    """The one live entity that is NAMED by the standard's number ``surface`` consists of; None for any other surface
    (no SQL then), and where no entity is.

    TWO OR MORE live entities named by it: no identifier of any (the probe takes ``LIMIT 2``): declined, one
    ``{reason, kind, token, owners, owners_capped}`` in ``declined`` (``owners`` is a LOWER BOUND, which
    ``owners_capped`` records). The caller turns these into ``resolver.hard_id_declined`` audit rows — a WARNING alone
    is the OI-29 anti-pattern."""
    number = own_number(surface)
    if number is None:
        return None
    ids = number_owners(conn, number)
    if not ids:
        return None
    rows = conn.execute(
        text(
            "SELECT e.entity_id FROM km.entities e "
            " WHERE e.entity_id = ANY(CAST(:ids AS uuid[])) AND e.status <> 'merged' "
            # K3 lane L2 (AL-2.5): never a holder or a retired row
            f" AND {standing_predicate('e')}"
            " ORDER BY e.created_at, e.entity_id LIMIT 2"
        ),
        {"ids": ids},
    ).all()
    if len(rows) == 1:
        return HardIdMatch(rows[0].entity_id, number.kind, str(number))
    if rows:
        # OI-1188 G2 (D-1696): the number by its LENGTH, never its text (document text; the journal is outside every
        # personal store). No hash: a short identifier of a known kind could be recovered from one by enumeration
        logger.warning(
            "hard_id: a number (%d chars; kind=%s) is the name of >=%d entities — declining to bind",
            len(str(number)),
            number.kind,
            len(rows),
        )
        if declined is not None:
            declined.append(
                {
                    "reason": "ambiguous",
                    "kind": number.kind,
                    "token": str(number),
                    "owners": len(rows),
                    "owners_capped": True,
                }
            )
    return None


def hard_id_guard(
    conn,
    *,
    surface: str,
    match: HardIdMatch | None,
    declined: list[dict],
) -> tuple[UUID | None, list[dict]]:
    """Guard parity + audit for the arm-1 call site. Shared by resolve AND relate.

    Returns ``(entity_id_or_None, audit_rows)`` where each audit row is
    ``{"action": ..., "ref": {...}}``. The caller writes them in its COMMIT phase (prepare is
    read-only), which is also where they are deduped per doc.

    * every accepted bind emits ``resolver.hard_id_bind``
      ``{surface, entity_id, kind, value}``;
    * a bind across two years is REFUSED (``resolver.hard_id_declined`` with
      ``reason='year_veto'``) and the caller falls through to blocking/decide;
    * every ambiguous token from :func:`hard_id_match` emits ``resolver.hard_id_declined``
      with ``reason='ambiguous'``.

    Invariant 4 (split over merge): when in doubt the arm declines.
    """
    # A6 / OI-170 `[F2b]`: a DECLINE really does fall through into blocking/decide, which
    # re-applies the whole guard set — `declined_fallthrough` is the honest word for these rows
    # (and only for these rows; the ACCEPT row far below is stamped differently).
    audit: list[dict] = [
        {"action": "resolver.hard_id_declined", "ref": {**row, "guards": DECLINED_FALLTHROUGH}}
        for row in declined
    ]
    if match is None:
        return None, audit

    # OI-156 (2026-08-07): path A was the LAST bind path the arm-agnostic year veto could not
    # reach. `decide()`/`decide_with_llm()` both call `pre_accept_veto`, but the hard-id arm
    # returns BEFORE blocking/decide runs, so a surface naming one edition of a recurring entity
    # could hard-bind onto another edition whenever the two share a hard identifier (standards
    # revisions are the shape: one `gost`/`iso`/`rfc` token, N dated editions). Same failure
    # direction as every other guard here: DECLINE and fall through to blocking/decide, which
    # carries the full guard set and will re-apply the same veto with a review item attached.
    # Local import: `decide` imports `blocking` (Candidate), so a module-level import cycles.
    # `entity_forms` is hoisted to module scope (entity_dedup imports nothing from claims).
    from km.claims.decide import year_veto_reason

    names, _identifiers = entity_forms(conn, match.entity_id)
    year_reason = year_veto_reason(surface, names)
    if year_reason is not None:
        # OI-1188 G2 (D-1696): the entity id and lengths only; the year reason is a fixed code
        logger.warning(
            "hard_id: a surface (%d chars) and entity %s, which its %s token (%d chars) points at, disagree "
            "on year tokens (%s) — declining to bind, falling through to blocking",
            len(surface),
            match.entity_id,
            match.kind,
            len(match.value),
            year_reason,
        )
        audit.append(
            {
                "action": "resolver.hard_id_declined",
                "ref": {
                    "reason": "year_veto",
                    "guards": DECLINED_FALLTHROUGH,
                    "veto_reason": year_reason,
                    "surface": surface,
                    "entity_id": str(match.entity_id),
                    "kind": match.kind,
                    "token": match.value,
                },
            }
        )
        return None, audit

    # A6 / OI-170 `[F2b]`: path A hand-builds its ref (it never reaches `build_bind_audit_ref`),
    # so the census's guard stamp is written HERE — and THIS ROW IS THE ACCEPT PATH. Both
    # declines above `return None`; reaching this line means the two names are one number and passed
    # the year veto, and nothing else: `decide.pre_accept_veto` (designator
    # veto, part-no veto, section-label divert) is never called on this arm. Its disposition is
    # therefore its own NAMED bucket, `partial_year_veto_only` — stamping it `declined_...`
    # would let a reader see a decline bucket and conclude no ACCEPTED bind bypassed the guard
    # set, which is the OI-170 §4.4 mistake in a new coat. The explicit `decision_path` is what
    # lets the coverage check group path-A rows beside every other bind action instead of
    # bucketing them under an empty path.
    audit.append(
        {
            "action": "resolver.hard_id_bind",
            "ref": {
                "surface": surface,
                "entity_id": str(match.entity_id),
                "kind": match.kind,
                "value": match.value,
                "decision_path": HARD_ID_PATH,
                "guards": guard_disposition(HARD_ID_PATH),
            },
        }
    )
    return match.entity_id, audit


def _json_probe(kind: str, value: str) -> str:
    return json.dumps({kind: [value]})
