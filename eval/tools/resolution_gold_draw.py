"""OI-193 resolution gold — census, draw, rater shards and shard check (W9-G lane G1).

Implements the authoring scaffold ``eval/reports/session-134/g1/PLAN.txt`` (§4 draw population,
§5 pass-1 shards, §6 canaries, §7 arm 1 known-worse QC) with ZERO model calls.

Subcommands::

    census  — per-stratum eligible pair counts on the store (R-127-5 corpus sufficiency).
    draw    — seeded, deterministic draw + reset-survivable evidence snapshots + rater shards.
    check   — machine prepass of ONE pass-1 shard output (schema, verbatim quote, canary floor).

READ-ONLY on the database (CLAUDE.md OI-201, LANE-RULES R2): every connection opens ONE
``REPEATABLE READ, READ ONLY`` transaction, asserts ``current_database()``, sets
``statement_timeout`` per transaction, and every read is primary-key / index backed or bounded
(the audit window is a primary-key range; claims are read by ``claims_entity_idx`` / pkey; no
vector column is ever selected).

The population is ``km.review_items`` of kind ``entity_merge`` — EVERY status, because the G.9
campaign (``relight-s136-g9``) decided most of them and a resolution gold that dropped the decided
pairs would drop exactly the merges a false-merge reading is about. A side merged by the campaign
is reconstructed to its PRE-merge evidence from the ``entity.merge`` audit record (moved claim ids
and added aliases), so a winner's snapshot never carries the loser's claims and vice versa.

Text-bearing outputs go to ``<out>/local-only/`` (gitignored, sha256 recorded in the committed
manifest); committed outputs are COUNTS ONLY.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from km.claims.adjudication.pair_key import pair_key_from_sides

DEFAULT_SEED = "s136-oi193-resolution-gold"

#: The campaign whose post-state the draw follows (G.9 relight on STORE-W, session 136).
CAMPAIGN_ID = "relight-s136-g9"

#: Snapshot claims per side (PLAN §4.3: "up to 4 claims").
SNAPSHOT_CLAIMS_PER_SIDE = 4

#: PLAN §4.4: >= 75 FINAL items per primary stratum. The draw takes DRAW_PER_STRATUM so that the
#: expected attrition (POOL_DEFECT, excluded-disputed) still leaves >= 75; RESERVE_PER_STRATUM
#: further seeded items are recorded (never sharded) for a registered top-up.
FINAL_MIN_PER_STRATUM = 75
DRAW_PER_STRATUM = 80
RESERVE_PER_STRATUM = 20

#: Seeded pairs per stratum AFTER draw + reserve whose sides feed the REAL-corpus canaries
#: (never sharded as drawn pairs; disjoint by entity from every drawn and reserve pair).
CANARY_SOURCE_PER_STRATUM = 250
#: Own claims fetched for a self-split side (split in two, so each half can carry up to 4).
SELF_SPLIT_CLAIMS = 16
#: Cap on identical-surface self-split canaries per shard (Fable r2 MINOR-r2-2).
SELF_SPLIT_IDENTICAL_PER_SHARD = 2
#: Minimum quote length (whitespace-folded characters) for a grade >= 2 quote (Fable r2 MINOR-r2-1).
QUOTE_MIN_CHARS = 8
#: PREREG r3 (Fable S4 MAJOR-1): a rejected quote EXCLUDES its record (counted EXCLUDED_DISPUTED); the shard FAILs only
#: when more than quote_allowance(quotes written) are rejected = max(QUOTE_REJECT_MIN_ALLOW, floor(RATE x quotes)).
QUOTE_REJECT_MIN_ALLOW = 3
QUOTE_REJECT_MAX_RATE = 0.10

#: Shard shape (PLAN §6: 12 canaries per shard, drawn before sharding).
SHARD_ITEMS = 48
CANARIES_PER_SHARD = 12
#: Canary composition per shard (Fable r1 MAJOR-1/3, MINOR-2): 6 known-SAME by SELF-SPLIT of one
#: real entity's own evidence + 6 known-DIFFERENT by TRANSPLANT of two real sides (PLAN §7.1's
#: double-transplant arm): 3 type-and-script matched (the near-name-like hard case) + 3 unmatched.
CANARY_MIX = {
    "self_split_same": 6,
    "transplant_typed_different": 3,
    "transplant_cross_different": 3,
}
#: rubric-pass2-oi341x.md:13-15 convention carried by PLAN §6.
CANARY_CATCH_FLOOR = 0.70
CANARY_MIN_SCORABLE = 6

#: F5 TOP-UP (owner R-136-41, "Add 279 merged pairs"): campaign-merged (outcome accept) pairs per
#: READABLE stratum, to 75 merged each beside the frozen 480 (s1 4, s2 14, s3 1, s5 2 already drawn);
#: s4 (supply 29) and s6 (supply 53) cannot reach 75 and are not topped up. A NEW draw identity.
TOPUP_TARGETS: dict[str, int] = {
    "s1_cross_script": 71,
    "s2_homonym": 61,
    "s3_alias_variant": 74,
    "s5_middle_band": 73,
}
TOPUP_SEED = "s136-oi193-topup-merged"
#: Seeded pairs per stratum (any outcome) whose sides feed the top-up's own real-corpus canaries.
TOPUP_CANARY_SOURCES_PER_STRATUM = 150
#: The top-up shards continue the frozen pack's numbering (frozen shards 00..09).
TOPUP_SHARD_OFFSET = 10

STRATA: tuple[tuple[str, str], ...] = (
    (
        "s1_cross_script",
        "Latin vs Cyrillic PRIMARY SURFACES (top own alias), no Han, not twin_sweep",
    ),
    ("s2_homonym", "decision_path homonym_divert (no Han, not twin_sweep, not cross-script)"),
    (
        "s3_alias_variant",
        "RESIDUAL path bucket: any other path, same script, primary surfaces differ",
    ),
    ("s4_twin_sweep", "source twin_sweep, no Han"),
    (
        "s5_middle_band",
        "decision_path middle_band, OR same primary surface on a non-homonym_divert path",
    ),
    ("s6_zh", "Han script in either side's canonical name or any own alias"),
)
STRATUM_IDS = tuple(s for s, _ in STRATA)
#: s6 may be downgraded to report-only (PLAN §4.4); s1-s5 are the primary reading strata.
PRIMARY_STRATA = STRATUM_IDS[:5]

_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_CYR = re.compile(r"[Ѐ-ӿ]")
_LAT = re.compile(r"[A-Za-zÀ-ɏ]")
_WS = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# pure classification
# ---------------------------------------------------------------------------
def script_of(name: str | None) -> str:
    """Dominant script of a surface: ``han`` if any Han character, else the larger of
    Latin/Cyrillic letter counts, else ``none`` (digits / punctuation only)."""
    s = name or ""
    if _HAN.search(s):
        return "han"
    lat, cyr = len(_LAT.findall(s)), len(_CYR.findall(s))
    if lat == cyr == 0:
        return "none"
    return "cyrillic" if cyr > lat else "latin"


def name_norm(s: str | None) -> str:
    return _WS.sub(" ", unicodedata.normalize("NFKC", s or "").casefold()).strip()


def script_pair(a: str, b: str) -> str:
    return "-".join(sorted((a, b)))


@dataclass(frozen=True)
class Surface:
    """What a side is CALLED in the corpus: its top own alias (by seen_count), else its
    canonical name. Canonical names on this store are English registry forms (language policy),
    so the mention script lives in the aliases, never in ``canonical_name``."""

    primary: str
    script: str
    has_han: bool


def side_surface(canonical_name: str | None, own_aliases: Sequence[tuple[str, int]]) -> Surface:
    ordered = sorted(own_aliases, key=lambda a: (-int(a[1] or 0), a[0]))
    primary = ordered[0][0] if ordered else (canonical_name or "")
    han = bool(_HAN.search(canonical_name or "")) or any(_HAN.search(a) for a, _ in ordered)
    return Surface(primary=primary, script=script_of(primary), has_han=han)


#: Classify precedence (first match wins).
PRECEDENCE = (
    "s6_zh",
    "s4_twin_sweep",
    "s1_cross_script",
    "s2_homonym",
    "s5_middle_band",
    "s3_alias_variant",
)


def classify(source: str | None, path: str | None, left: Surface, right: Surface) -> str:
    """The stratum of one candidate pair; precedence s6 (Han anywhere) > s4 (twin_sweep) >
    s1 (Latin vs Cyrillic primary surfaces) > s2 (homonym_divert) > s5 (middle_band, or the
    same primary surface) > s3 (everything else: same script, surfaces differ)."""
    if left.has_han or right.has_han:
        return "s6_zh"
    if source == "twin_sweep":
        return "s4_twin_sweep"
    if {left.script, right.script} == {"latin", "cyrillic"}:
        return "s1_cross_script"
    if path == "homonym_divert":
        return "s2_homonym"
    if path == "middle_band" or name_norm(left.primary) == name_norm(right.primary):
        return "s5_middle_band"
    return "s3_alias_variant"


def order_key(seed: str, a: str, b: str) -> str:
    """Seeded, order-independent draw key for an unordered entity pair."""
    lo, hi = sorted((a, b))
    return hashlib.sha256(f"{seed}|{lo}|{hi}".encode()).hexdigest()


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# merge reconstruction (pure)
# ---------------------------------------------------------------------------
@dataclass
class MergeIndex:
    """The campaign's entity.merge records, indexed for pre-merge side reconstruction."""

    #: loser entity id -> (moved claim ids, loser_claim_count) of the merge that retired it.
    retired: dict[str, tuple[list[str], int]] = field(default_factory=dict)
    #: winner entity id -> claim ids absorbed from every loser.
    absorbed_claims: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: winner entity id -> number of absorbed claims (by loser_claim_count).
    absorbed_count: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    #: winner entity id -> alias strings the merges ADDED to it.
    absorbed_aliases: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    #: loser entity id -> the winner it was merged into.
    winner_of: dict[str, str] = field(default_factory=dict)
    n: int = 0

    @classmethod
    def from_refs(cls, refs: Iterable[dict[str, Any]]) -> MergeIndex:
        mi = cls()
        for ref in refs:
            w, lo = str(ref["winner"]), str(ref["loser"])
            moved = [str(c) for c in ref.get("moved_claim_ids") or []]
            cnt = int(ref.get("loser_claim_count") or len(moved))
            mi.retired[lo] = (moved, cnt)
            mi.winner_of[lo] = w
            mi.absorbed_claims[w].update(moved)
            mi.absorbed_count[w] += cnt
            for a in ref.get("aliases_added") or []:
                al = a.get("alias") if isinstance(a, dict) else a
                if al:
                    mi.absorbed_aliases[w].add(str(al))
            mi.n += 1
        return mi

    def own_claim_count(self, entity_id: str, status: str, claim_count: int) -> int:
        """Claim count of the side's OWN evidence (before any campaign merge touched it)."""
        base = (
            self.retired[entity_id][1]
            if status == "merged" and entity_id in self.retired
            else claim_count
        )
        return max(0, int(base) - int(self.absorbed_count.get(entity_id, 0)))


# ---------------------------------------------------------------------------
# database (READ-ONLY)
# ---------------------------------------------------------------------------
POPULATION_SQL = """
SELECT item_id::text AS item_id, status,
       ref->>'left_entity_id' AS l, ref->>'right_entity_id' AS r,
       ref->>'source' AS source, ref->>'decision_path' AS path,
       decision->>'action' AS action, decision->>'campaign_id' AS campaign_id,
       decision->>'reason' AS reason
  FROM km.review_items
 WHERE kind = 'entity_merge'
"""

MERGE_WINDOW_SQL = """
SELECT id, ref FROM km.audit_log
 WHERE id > :lo AND id <= :hi AND action = 'entity.merge'
 ORDER BY id
"""

ENTITY_BATCH_SQL = """
SELECT entity_id::text AS entity_id, canonical_name, entity_class::text AS entity_class,
       entity_type, status, claim_count, description
  FROM km.entities WHERE entity_id = ANY(CAST(:ids AS uuid[]))
"""

ALIAS_BATCH_SQL = """
SELECT entity_id::text AS entity_id, alias, seen_count FROM km.entity_aliases
 WHERE entity_id = ANY(CAST(:ids AS uuid[]))
"""

ALIAS_SQL = """
SELECT alias, language FROM km.entity_aliases
 WHERE entity_id = CAST(:e AS uuid) ORDER BY seen_count DESC, alias LIMIT 20
"""

#: Own claims of an ACTIVE (never retired) side: current claims minus absorbed ones.
ACTIVE_CLAIMS_SQL = """
SELECT c.claim_id, c.quote, c.attribute_surface, c.value_raw, c.language,
       d.sha256 AS doc_sha256, d.filename, d.status AS doc_status
  FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.entity_id = CAST(:e AS uuid) AND c.superseded_by IS NULL
   AND NOT (c.claim_id = ANY(CAST(:absorbed AS text[])))
 ORDER BY c.authority_tier, c.extraction_conf DESC, c.claim_id
 LIMIT :n
"""

#: Own claims of a RETIRED side: the claims its merge moved, minus what it had absorbed.
RETIRED_CLAIMS_SQL = """
SELECT c.claim_id, c.quote, c.attribute_surface, c.value_raw, c.language,
       d.sha256 AS doc_sha256, d.filename, d.status AS doc_status
  FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.claim_id = ANY(CAST(:moved AS text[])) AND c.superseded_by IS NULL
   AND NOT (c.claim_id = ANY(CAST(:absorbed AS text[])))
 ORDER BY c.authority_tier, c.extraction_conf DESC, c.claim_id
 LIMIT :n
"""

IDENTITY_SQL = """
SELECT current_database() AS db,
       (SELECT max(id) FROM km.audit_log) AS audit_max_id,
       (SELECT id FROM km.audit_log WHERE action = 'resolver.census_epoch'
          ORDER BY id LIMIT 1) AS epoch_id,
       (SELECT count(*) FROM km.documents WHERE status = 'rejected') AS rejected_docs,
       (SELECT count(*) FROM km.documents WHERE status = 'active') AS active_docs,
       (SELECT count(*) FROM km.documents WHERE status = 'quarantined') AS quarantined_docs
"""


def connect(dsn: str, *, expect_db: str, timeout: str = "30s"):
    """Engine + an open REPEATABLE READ READ ONLY transaction; refuses a wrong database."""
    url = dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn
    engine = sa.create_engine(url)
    conn = engine.connect().execution_options(
        isolation_level="REPEATABLE READ", postgresql_readonly=True
    )
    conn.begin()
    conn.execute(sa.text(f"SET LOCAL statement_timeout = '{timeout}'"))
    conn.execute(sa.text("SET LOCAL work_mem = '32MB'"))
    db = conn.execute(sa.text("SELECT current_database()")).scalar_one()
    ro = conn.execute(sa.text("SHOW transaction_read_only")).scalar_one()
    if db != expect_db or ro != "on":
        conn.close()
        raise SystemExit(
            f"refusing: current_database={db!r} read_only={ro!r} (expected {expect_db!r}, on)"
        )
    return engine, conn


def store_identity(conn, *, campaign_lo: int, campaign_hi: int) -> dict[str, Any]:
    row = dict(conn.execute(sa.text(IDENTITY_SQL)).mappings().one())
    row["campaign_id"] = CAMPAIGN_ID
    row["campaign_audit_window"] = [campaign_lo, campaign_hi]
    return row


def load_population(conn) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sa.text(POPULATION_SQL)).mappings()]


def load_merges(conn, lo: int, hi: int) -> tuple[MergeIndex, dict[str, Any]]:
    rows = conn.execute(sa.text(MERGE_WINDOW_SQL), {"lo": lo, "hi": hi}).all()
    mi = MergeIndex.from_refs(r[1] for r in rows)
    ids = [int(r[0]) for r in rows]
    return mi, {
        "n": len(rows),
        "min_id": min(ids) if ids else None,
        "max_id": max(ids) if ids else None,
    }


def load_aliases(conn, ids: Sequence[str], batch: int = 5000) -> dict[str, list[tuple[str, int]]]:
    out: dict[str, list[tuple[str, int]]] = defaultdict(list)
    ids = sorted(set(ids))
    for i in range(0, len(ids), batch):
        for r in conn.execute(sa.text(ALIAS_BATCH_SQL), {"ids": ids[i : i + batch]}).mappings():
            out[r["entity_id"]].append((r["alias"], int(r["seen_count"] or 0)))
    return out


def load_entities(conn, ids: Sequence[str], batch: int = 5000) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), batch):
        for r in conn.execute(sa.text(ENTITY_BATCH_SQL), {"ids": ids[i : i + batch]}).mappings():
            out[r["entity_id"]] = dict(r)
    return out


# ---------------------------------------------------------------------------
# census
# ---------------------------------------------------------------------------
@dataclass
class Candidate:
    left_id: str
    right_id: str
    stratum: str
    item_ids: list[str]
    sources: list[str]
    paths: list[str]
    outcome: str  # accept | reject | open | other
    script_pair: str
    key: str
    #: decision.reason of every decided item (machine_merge / machine_reject / residue_keep_split …)
    reasons: list[str] = field(default_factory=list)


def outcome_of(row: dict[str, Any]) -> str:
    if row["status"] == "open":
        return "open"
    if row.get("campaign_id") == CAMPAIGN_ID and row.get("action") in ("accept", "reject"):
        return str(row["action"])
    return "other"


#: Outcome precedence when one unordered pair carries several review items.
_OUTCOME_RANK = {"accept": 0, "reject": 1, "open": 2, "other": 3}


def build_candidates(
    pop: list[dict[str, Any]],
    ents: dict[str, dict[str, Any]],
    merges: MergeIndex,
    seed: str,
    aliases: dict[str, list[tuple[str, int]]] | None = None,
) -> tuple[list[Candidate], Counter]:
    """Dedupe items to unordered entity pairs, classify, and screen eligibility.

    Eligible = both entities exist, are distinct, and each side has >= 1 OWN claim by the
    stored count (claim_count less merged-in claims). The draw re-verifies against the real
    claim rows; this census is the population the draw samples from.
    """
    excl: Counter = Counter()
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in pop:
        lid, rid = row["l"], row["r"]
        if not lid or not rid:
            excl["missing_side_id"] += 1
            continue
        if lid == rid:
            excl["self_pair"] += 1
            continue
        a, b = sorted((str(lid), str(rid)))
        groups[(a, b)].append(row)
    excl["duplicate_items_folded"] = sum(len(v) - 1 for v in groups.values())
    out: list[Candidate] = []
    for (a, b), rows in groups.items():
        ea, eb = ents.get(a), ents.get(b)
        if ea is None or eb is None:
            excl["entity_missing"] += 1
            continue
        oa = merges.own_claim_count(a, ea["status"], ea["claim_count"])
        ob = merges.own_claim_count(b, eb["status"], eb["claim_count"])
        if oa < 1 or ob < 1:
            excl["side_without_own_claims"] += 1
            continue
        sa_, sb_ = (
            side_surface(
                e["canonical_name"],
                [
                    x
                    for x in (aliases or {}).get(eid, [])
                    if x[0] not in merges.absorbed_aliases.get(eid, set())
                ],
            )
            for eid, e in ((a, ea), (b, eb))
        )
        # One pair, one stratum: the earliest in PRECEDENCE that any of its items gives.
        stratum = min(
            {classify(r["source"], r["path"], sa_, sb_) for r in rows}, key=PRECEDENCE.index
        )
        outcome = min((outcome_of(r) for r in rows), key=_OUTCOME_RANK.__getitem__)
        out.append(
            Candidate(
                left_id=a,
                right_id=b,
                stratum=stratum,
                item_ids=sorted(r["item_id"] for r in rows),
                sources=sorted({str(r["source"]) for r in rows}),
                paths=sorted({str(r["path"]) for r in rows}),
                outcome=outcome,
                script_pair=script_pair(sa_.script, sb_.script),
                key=order_key(seed, a, b),
                reasons=sorted({str(r.get("reason")) for r in rows if r.get("reason")}),
            )
        )
    out.sort(key=lambda c: (STRATUM_IDS.index(c.stratum), c.key))
    return out, excl


def census_summary(cands: list[Candidate], excl: Counter, n_items: int) -> dict[str, Any]:
    by: dict[str, Any] = {}
    for s in STRATUM_IDS:
        cs = [c for c in cands if c.stratum == s]
        need = DRAW_PER_STRATUM + RESERVE_PER_STRATUM
        by[s] = {
            "eligible_pairs": len(cs),
            "needed_draw_plus_reserve": need,
            "final_min": FINAL_MIN_PER_STRATUM,
            "sufficient": len(cs) >= need,
            "needed_with_canary_sources": need + CANARY_SOURCE_PER_STRATUM,
            "sufficient_with_canary_sources": len(cs) >= need + CANARY_SOURCE_PER_STRATUM,
            "by_outcome": dict(sorted(Counter(c.outcome for c in cs).items())),
            "by_reason": dict(sorted(Counter("+".join(c.reasons) or "-" for c in cs).items())),
            "by_script_pair": dict(sorted(Counter(c.script_pair for c in cs).items())),
        }
    return {
        "population_items": n_items,
        "eligible_pairs_total": len(cands),
        "excluded": dict(sorted(excl.items())),
        "strata": by,
    }


# ---------------------------------------------------------------------------
# snapshots + draw
# ---------------------------------------------------------------------------
def side_snapshot(
    conn, ent: dict[str, Any], merges: MergeIndex, n: int = SNAPSHOT_CLAIMS_PER_SIDE
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Pre-merge evidence snapshot for one side -> (snapshot, claim languages, doc statuses)."""
    eid = ent["entity_id"]
    absorbed = sorted(merges.absorbed_claims.get(eid, set()))
    if ent["status"] == "merged" and eid in merges.retired:
        rows = conn.execute(
            sa.text(RETIRED_CLAIMS_SQL),
            {"moved": merges.retired[eid][0], "absorbed": absorbed, "n": n},
        ).mappings()
    else:
        rows = conn.execute(
            sa.text(ACTIVE_CLAIMS_SQL), {"e": eid, "absorbed": absorbed, "n": n}
        ).mappings()
    claims = [dict(c) for c in rows]
    added = merges.absorbed_aliases.get(eid, set())
    aliases = [
        {"alias": a["alias"], "language": a["language"]}
        for a in conn.execute(sa.text(ALIAS_SQL), {"e": eid}).mappings()
        if a["alias"] not in added
    ][:5]
    snap = {
        "entity_id": eid,  # NON-DURABLE pointer; pair_key is the durable id
        "canonical_name": ent["canonical_name"],
        "entity_class": ent["entity_class"],
        "entity_type": ent["entity_type"],
        "status": ent["status"],
        "description": ent["description"],
        "aliases": aliases,
        "claims": [
            {
                "doc_sha256": c["doc_sha256"],
                "filename": c["filename"],
                "quote": c["quote"],
                "attribute_surface": c["attribute_surface"],
                "value_raw": c["value_raw"],
            }
            for c in claims
        ],
    }
    return snap, [str(c["language"]) for c in claims], [str(c["doc_status"]) for c in claims]


def snapshot_ok(snap: dict[str, Any]) -> bool:
    return any((c.get("quote") or "").strip() for c in snap["claims"])


@dataclass
class Drawn:
    cand: Candidate
    pair_key: str
    left: dict[str, Any]
    right: dict[str, Any]
    claim_languages: list[str]
    reserve: bool = False
    #: A seeded pair AFTER draw + reserve: its sides feed the real-corpus canaries only.
    canary_source: bool = False


def draw(
    conn, cands: list[Candidate], ents: dict[str, dict[str, Any]], merges: MergeIndex
) -> tuple[list[Drawn], list[Drawn], dict[str, Any]]:
    """Walk each stratum in seeded order; take DRAW + RESERVE snapshot-eligible pairs, then
    CANARY_SOURCE_PER_STRATUM more as canary sources -> (drawn incl. reserve, sources, stats).
    The first DRAW + RESERVE of a stratum do not depend on the canary-source tail."""
    drawn: list[Drawn] = []
    sources: list[Drawn] = []
    stats: dict[str, Any] = {}
    seen_keys: set[str] = set()
    rejected_doc_refs = 0
    for s in STRATUM_IDS:
        n_main = DRAW_PER_STRATUM + RESERVE_PER_STRATUM
        want = n_main + CANARY_SOURCE_PER_STRATUM
        got, skipped = 0, Counter()
        for c in (x for x in cands if x.stratum == s):
            if got >= want:
                break
            ls, llang, ldoc = side_snapshot(conn, ents[c.left_id], merges)
            rs, rlang, rdoc = side_snapshot(conn, ents[c.right_id], merges)
            if "rejected" in ldoc + rdoc:
                rejected_doc_refs += 1
                skipped["rejected_doc_claim"] += 1
                continue
            if not (snapshot_ok(ls) and snapshot_ok(rs)):
                skipped["no_quoted_own_claim"] += 1
                continue
            pk = pair_key_from_sides(ls, rs)
            if pk in seen_keys:
                skipped["duplicate_pair_key"] += 1
                continue
            seen_keys.add(pk)
            d = Drawn(
                c,
                pk,
                ls,
                rs,
                sorted(set(llang)) + ["|"] + sorted(set(rlang)),
                reserve=DRAW_PER_STRATUM <= got < n_main,
                canary_source=got >= n_main,
            )
            (sources if d.canary_source else drawn).append(d)
            got += 1
        mine = [d for d in drawn if d.cand.stratum == s and not d.reserve]
        stats[s] = {
            "drawn": len(mine),
            "reserve": sum(1 for d in drawn if d.cand.stratum == s and d.reserve),
            "canary_sources": sum(1 for d in sources if d.cand.stratum == s),
            "shortfall_vs_draw": max(0, DRAW_PER_STRATUM - len(mine)),
            "skipped": dict(sorted(skipped.items())),
            "drawn_by_outcome": dict(sorted(Counter(d.cand.outcome for d in mine).items())),
            "drawn_by_reason": dict(
                sorted(Counter("+".join(d.cand.reasons) or "-" for d in mine).items())
            ),
            "drawn_by_script_pair": dict(sorted(Counter(d.cand.script_pair for d in mine).items())),
        }
    stats["_rejected_doc_refs_seen"] = rejected_doc_refs
    return drawn, sources, stats


# ---------------------------------------------------------------------------
# rater-facing records (blind) + canaries + shards
# ---------------------------------------------------------------------------
def _alias_list(snap: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for a in snap.get("aliases", []):
        al = a.get("alias") if isinstance(a, dict) else a
        if al and al not in out:
            out.append(al)
    return out


def rater_side(snap: dict[str, Any]) -> dict[str, Any]:
    """The blind rater view of one side (RUBRIC input record). No ids, status, score, stratum,
    filename or doc hash — nothing that separates a canary from a drawn pair or leaks a decision."""
    canonical = snap.get("canonical_name") or ""
    aliases = _alias_list(snap)
    name = aliases[0] if aliases else canonical
    if not aliases and name:
        # Uniform rule: a side with no recorded alias shows its surface as its one alias.
        aliases = [name]
    quotes = [c["quote"] for c in snap.get("claims", []) if (c.get("quote") or "").strip()][
        :SNAPSHOT_CLAIMS_PER_SIDE
    ]
    ctx = next(
        (q for q in quotes if name_norm(name) and name_norm(name) in name_norm(q)),
        quotes[0] if quotes else "",
    )
    return {
        "surface": name,
        "script": script_of(name),
        "canonical_name": canonical,
        "entity_type": snap.get("entity_type") or "",
        "description": snap.get("description") or "",
        "aliases": aliases[:5],
        "context": ctx,
        "quotes": quotes,
    }


def quotable(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """True when the pair's rater view offers >= 1 quote that the check accepts (evidence text,
    not a bare name, >= QUOTE_MIN_CHARS). A pair without one can only be graded <= 1 or POOL_DEFECT."""
    lv, rv = rater_side(left), rater_side(right)
    names = {
        ws_fold(n).casefold()
        for v in (lv, rv)
        for n in (v["surface"], v["canonical_name"], *v["aliases"])
        if n
    }
    return any(
        ws_fold(q).casefold() not in names and len(ws_fold(q)) >= QUOTE_MIN_CHARS
        for q in lv["quotes"] + rv["quotes"]
    )


def rid_for(seed: str, pair_key: str) -> str:
    return "r" + hashlib.sha256(f"{seed}|rid|{pair_key}".encode()).hexdigest()[:12]


def _h(seed: str, *parts: str) -> str:
    return hashlib.sha256("|".join((seed, *parts)).encode()).hexdigest()


def self_split(snap: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Known-SAME by construction: ONE entity's own evidence divided into two sides (even- / odd-
    indexed quoted claims). With >= 2 distinct own aliases the two sides LEAD with the most
    DISSIMILAR alias pair (cross-script when the entity has one — the cross-script SAME shape a
    "different-looking names => DIFFERENT" rater gets wrong); with one alias both sides show it.
    None unless the entity has >= 2 own claims with DISTINCT quotes."""
    claims: list[dict[str, Any]] = []
    seen_q: set[str] = set()
    for c in snap["claims"]:  # one claim per distinct quote: the halves never share a quote
        q = ws_fold(c.get("quote") or "")
        if q and q not in seen_q:
            seen_q.add(q)
            claims.append(c)
    aliases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in snap.get("aliases", []):
        k = name_norm(a["alias"] if isinstance(a, dict) else a)
        if k and k not in seen:
            seen.add(k)
            aliases.append(a if isinstance(a, dict) else {"alias": a, "language": None})
    if len(claims) < 2:
        return None
    base = {k: v for k, v in snap.items() if k not in ("aliases", "claims")}
    la, ra = aliases, aliases
    if len(aliases) >= 2:
        _, i, j = min(
            (trigram_jaccard(aliases[i]["alias"], aliases[j]["alias"]), i, j)
            for i in range(len(aliases))
            for j in range(i + 1, len(aliases))
        )
        la = [aliases[i], *(a for k, a in enumerate(aliases) if k != i)]
        ra = [aliases[j], *(a for k, a in enumerate(aliases) if k != j)]
    left = dict(base, aliases=la, claims=claims[0::2][:SNAPSHOT_CLAIMS_PER_SIDE])
    right = dict(base, aliases=ra, claims=claims[1::2][:SNAPSHOT_CLAIMS_PER_SIDE])
    return left, right


def trigram_jaccard(a: str | None, b: str | None) -> float:
    """Character-trigram Jaccard of two normalised names (padded); 1.0 for equal names."""

    def grams(x: str | None) -> set[str]:
        t = f"  {name_norm(x)} "
        return {t[i : i + 3] for i in range(len(t) - 2)}

    ga, gb = grams(a), grams(b)
    return len(ga & gb) / len(ga | gb) if ga | gb else 0.0


def primary_surface(snap: dict[str, Any]) -> str:
    return (_alias_list(snap) or [snap.get("canonical_name") or ""])[0]


def transplant_ok(
    x: dict[str, Any], y: dict[str, Any], pop_pairs: set[frozenset[str]], winner_of: dict[str, str]
) -> bool:
    """Known-DIFFERENT guard for a transplant pair of two real sides: distinct entities, distinct
    canonical names, disjoint alias sets, never a candidate pair in the review population, and no
    campaign merge joined them (residual risk: two never-compared entities that are one referent)."""
    ex, ey = x["entity_id"], y["entity_id"]
    if ex == ey or name_norm(x["canonical_name"]) == name_norm(y["canonical_name"]):
        return False
    ax = {name_norm(a) for a in _alias_list(x)} | {name_norm(x["canonical_name"])}
    ay = {name_norm(a) for a in _alias_list(y)} | {name_norm(y["canonical_name"])}
    if ax & ay:
        return False
    if frozenset((ex, ey)) in pop_pairs:
        return False
    # Transitive (Fable r2 NOTE-r2-2): two sides whose merge chains end in ONE campaign winner were
    # judged SAME by the campaign — never a known-DIFFERENT pair.
    return merge_root(ex, winner_of) != merge_root(ey, winner_of)


def merge_root(e: str, winner_of: dict[str, str]) -> str:
    """The final winner of an entity's campaign merge chain (itself if never retired)."""
    seen = {e}
    while e in winner_of and winner_of[e] not in seen:
        e = winner_of[e]
        seen.add(e)
    return e


def canary_sides(
    drawn: list[Drawn],
    sources: list[Drawn],
    seed: str,
    exclude_entities: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Canary-source sides, entity-disjoint from every drawn pair and from ``exclude_entities``
    (the top-up passes the frozen pack's drawn, reserve and canary entities), seeded order."""
    used = {d.left["entity_id"] for d in drawn} | {d.right["entity_id"] for d in drawn}
    used |= set(exclude_entities)
    sides: list[dict[str, Any]] = []
    seen: set[str] = set()
    for d in sources:
        for snap in (d.left, d.right):
            if snap["entity_id"] not in used and snap["entity_id"] not in seen:
                seen.add(snap["entity_id"])
                sides.append(snap)
    sides.sort(key=lambda s: _h(seed, "canary-side", s["entity_id"]))
    return sides


def parse_targets(spec: str | None) -> dict[str, int]:
    """``s1_cross_script=71,...`` -> targets; None -> the ruled TOPUP_TARGETS (R-136-41)."""
    if spec is None:
        return dict(TOPUP_TARGETS)
    out: dict[str, int] = {}
    for part in spec.split(","):
        name, _, n = part.partition("=")
        if name not in STRATUM_IDS:
            raise SystemExit(f"unknown stratum {name!r}")
        out[name] = int(n)
    return out


def select_topup(
    cands: list[Candidate], targets: dict[str, int], frozen_item_ids: set[str]
) -> dict[str, list[Candidate]]:
    """Seeded candidate order, per targeted stratum, of campaign-MERGED pairs (outcome accept) that
    share no review item with the frozen pack (its drawn + reserve pairs)."""
    out: dict[str, list[Candidate]] = {s: [] for s in targets}
    for c in sorted(cands, key=lambda x: x.key):
        if c.stratum in targets and c.outcome == "accept" and not set(c.item_ids) & frozen_item_ids:
            out[c.stratum].append(c)
    return out


def offset_key_shards(key: list[dict[str, Any]], offset: int) -> list[dict[str, Any]]:
    return [dict(k, shard=k["shard"] + offset) for k in key]


def _walk(
    conn,
    cands: Iterable[Candidate],
    want: int,
    ents: dict[str, dict[str, Any]],
    merges: MergeIndex,
    seen_keys: set[str],
    skipped: Counter,
) -> list[Drawn]:
    """Take ``want`` snapshot-eligible pairs in the given order (draw()'s skip rules)."""
    got: list[Drawn] = []
    for c in cands:
        if len(got) >= want:
            break
        ls, llang, ldoc = side_snapshot(conn, ents[c.left_id], merges)
        rs, rlang, rdoc = side_snapshot(conn, ents[c.right_id], merges)
        if "rejected" in ldoc + rdoc:
            skipped["rejected_doc_claim"] += 1
            continue
        if not (snapshot_ok(ls) and snapshot_ok(rs)):
            skipped["no_quoted_own_claim"] += 1
            continue
        pk = pair_key_from_sides(ls, rs)
        if pk in seen_keys:
            skipped["duplicate_pair_key"] += 1
            continue
        seen_keys.add(pk)
        got.append(Drawn(c, pk, ls, rs, sorted(set(llang)) + ["|"] + sorted(set(rlang))))
    return got


def draw_topup(
    conn,
    cands: list[Candidate],
    ents: dict[str, dict[str, Any]],
    merges: MergeIndex,
    targets: dict[str, int],
    frozen_item_ids: set[str],
    frozen_pair_keys: set[str],
) -> tuple[list[Drawn], list[Drawn], dict[str, Any]]:
    """-> (top-up drawn, top-up canary sources, stats). Drawn: merged pairs per target stratum;
    sources: TOPUP_CANARY_SOURCES_PER_STRATUM seeded pairs per stratum (any outcome) outside both."""
    seen = set(frozen_pair_keys)
    sel = select_topup(cands, targets, frozen_item_ids)
    drawn: list[Drawn] = []
    stats: dict[str, Any] = {}
    for s, n in targets.items():
        sk: Counter = Counter()
        got = _walk(conn, sel[s], n, ents, merges, seen, sk)
        drawn += got
        stats[s] = {
            "target": n,
            "drawn": len(got),
            "shortfall": n - len(got),
            "eligible_merged_outside_frozen": len(sel[s]),
            "skipped": dict(sorted(sk.items())),
        }
    taken = {(d.cand.left_id, d.cand.right_id) for d in drawn}
    sources: list[Drawn] = []
    for s in STRATUM_IDS:
        sk = Counter()
        pool = (
            c
            for c in cands
            if c.stratum == s
            and (c.left_id, c.right_id) not in taken
            and not set(c.item_ids) & frozen_item_ids
        )
        sources += _walk(conn, pool, TOPUP_CANARY_SOURCES_PER_STRATUM, ents, merges, seen, sk)
    stats["_canary_sources"] = len(sources)
    return drawn, sources, stats


def build_canaries(
    conn,
    drawn: list[Drawn],
    sources: list[Drawn],
    ents: dict[str, dict[str, Any]],
    merges: MergeIndex,
    pop_pairs: set[frozenset[str]],
    n_shards: int,
    seed: str,
    exclude_entities: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[list[dict[str, Any]]], dict[str, Any]]:
    """REAL-corpus canaries (Fable r1 MAJOR-1/3): built only from canary-source sides, entity-
    disjoint from every drawn and reserve pair, so they share the drawn pairs' feature
    distributions by construction. Seeded; per shard exactly CANARY_MIX."""
    sides = canary_sides(drawn, sources, seed, exclude_entities)
    stats: Counter = Counter(source_sides=len(sides))
    need = {k: v * n_shards for k, v in CANARY_MIX.items()}
    taken: set[str] = set()
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # (a) self-split known-SAME — entities with >= 2 distinct aliases first (seeded within). At most
    # SELF_SPLIT_IDENTICAL_PER_SHARD identical-surface self-splits per shard (Fable r2 MINOR-r2-2: an
    # "identical surface => SAME, else DIFFERENT" rater catches (6 + k)/12, so k <= 2 keeps it < 0.70).
    def _n_alias(snap: dict[str, Any]) -> int:
        return len({name_norm(a) for a in _alias_list(snap)})

    k_ident = SELF_SPLIT_IDENTICAL_PER_SHARD
    k_split = CANARY_MIX["self_split_same"]
    distinct: list[tuple[dict[str, Any], tuple[dict[str, Any], dict[str, Any]]]] = []
    ident: list[tuple[dict[str, Any], tuple[dict[str, Any], dict[str, Any]]]] = []
    for s in sorted(sides, key=lambda x: (_n_alias(x) < 2, _h(seed, "split", x["entity_id"]))):
        # Fill BOTH quotas when supply allows (identical-surface ones up to k_ident per shard, near the
        # drawn pairs' identical-surface share, instead of a reverse tell); distinct ones backfill.
        if len(distinct) >= (k_split - k_ident) * n_shards and len(ident) >= k_ident * n_shards:
            break
        full, _langs, docs = side_snapshot(conn, ents[s["entity_id"]], merges, n=SELF_SPLIT_CLAIMS)
        if "rejected" in docs:
            stats["self_split_skip_rejected_doc"] += 1
            continue
        halves = self_split(full)
        if halves is None:
            stats["self_split_skip_thin"] += 1
            continue
        if not quotable(*halves):
            stats["self_split_skip_unquotable"] += 1
            continue
        same_surface = name_norm(primary_surface(halves[0])) == name_norm(
            primary_surface(halves[1])
        )
        (ident if same_surface else distinct).append((s, halves))
    for i in range(n_shards):  # per shard: up to k_ident identical-surface, the rest distinct
        n_id = min(k_ident, max(0, len(ident) - i * k_ident))
        take_id = ident[i * k_ident : i * k_ident + n_id]
        start = sum(k_split - min(k_ident, max(0, len(ident) - j * k_ident)) for j in range(i))
        take_di = distinct[start : start + (k_split - n_id)]
        for s, halves in take_id + take_di:
            taken.add(s["entity_id"])
            out["self_split_same"].append(
                {
                    "class": "self_split_same",
                    "expected": "SAME",
                    "left": halves[0],
                    "right": halves[1],
                }
            )
    stats["self_split_identical_surface_used"] = sum(
        1
        for c in out["self_split_same"]
        if name_norm(primary_surface(c["left"])) == name_norm(primary_surface(c["right"]))
    )
    winner_of = merges.winner_of
    rest = [s for s in sides if s["entity_id"] not in taken]

    # (b) transplants known-DIFFERENT, NEAR-NAME by construction (Fable r1 MAJOR-1: an unrelated
    # name is a canary tell, since every drawn pair is a resolver candidate with related names):
    # each x is paired with the guard-passing y whose primary surface is MOST trigram-similar.
    # typed = same entity_type AND script; cross = either differs.
    def _pick(cls: str, typed: bool) -> None:
        for x in rest:
            if len(out[cls]) >= need[cls]:
                return
            if x["entity_id"] in taken:
                continue
            px = primary_surface(x)
            best: tuple[float, str] | None = None
            best_y: dict[str, Any] | None = None
            for y in rest:
                if y["entity_id"] in taken or y["entity_id"] == x["entity_id"]:
                    continue
                py = primary_surface(y)
                match = x["entity_type"] == y["entity_type"] and script_of(px) == script_of(py)
                if match != typed or not transplant_ok(x, y, pop_pairs, winner_of):
                    continue
                if not quotable(x, y):
                    continue
                score = (trigram_jaccard(px, py), _h(seed, "tp", y["entity_id"]))
                if best is None or score > best:
                    best, best_y = score, y
            if best_y is None:
                continue
            taken.update((x["entity_id"], best_y["entity_id"]))
            stats[f"{cls}_sim_x100_sum"] += round(100 * (best[0] if best else 0))
            out[cls].append({"class": cls, "expected": "DIFFERENT", "left": x, "right": best_y})

    _pick("transplant_typed_different", True)
    _pick("transplant_cross_different", False)
    for cls, n in need.items():
        stats[f"built_{cls}"] = len(out[cls])
        if len(out[cls]) < n:
            raise SystemExit(f"canary class {cls}: built {len(out[cls])} < {n} needed")
    per_shard: list[list[dict[str, Any]]] = [[] for _ in range(n_shards)]
    for cls, k in CANARY_MIX.items():
        for i in range(n_shards):
            per_shard[i].extend(out[cls][i * k : (i + 1) * k])
    return per_shard, dict(sorted(stats.items()))


def build_shards(
    drawn: list[Drawn],
    canaries: list[list[dict[str, Any]]],
    seed: str,
    adjudicator: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
    """-> (rater shards, key rows). Items are interleaved across shards by seeded order so every
    shard carries every stratum; canaries are built before sharding and shuffled in."""
    items = sorted((d for d in drawn if not d.reserve), key=lambda d: rid_for(seed, d.pair_key))
    n_shards = len(canaries)
    shards: list[list[dict[str, Any]]] = [[] for _ in range(n_shards)]
    key: list[dict[str, Any]] = []
    adjudicator = adjudicator or {}
    for i, d in enumerate(items):
        rid = rid_for(seed, d.pair_key)
        sh = i % n_shards
        shards[sh].append({"rid": rid, "left": rater_side(d.left), "right": rater_side(d.right)})
        adj = adjudicator.get(d.pair_key, {})
        key.append(
            {
                "rid": rid,
                "shard": sh,
                "pair_key": d.pair_key,
                "canary": False,
                "stratum": d.cand.stratum,
                "outcome": d.cand.outcome,
                "decision_reasons": d.cand.reasons,
                "adjudicator_item_id": adj.get("item_id"),
                "adjudicator_snapshot_sha256": adj.get("snapshot_sha256"),
                "item_ids": d.cand.item_ids,
            }
        )
    for sh, cs in enumerate(canaries):
        for c in cs:
            pk = pair_key_from_sides(c["left"], c["right"])
            rid = rid_for(seed, f"canary|{c['class']}|{pk}")
            shards[sh].append(
                {"rid": rid, "left": rater_side(c["left"]), "right": rater_side(c["right"])}
            )
            key.append(
                {
                    "rid": rid,
                    "shard": sh,
                    "pair_key": pk,
                    "canary": True,
                    "canary_class": c["class"],
                    "expected": c["expected"],
                    "entity_ids": [c["left"]["entity_id"], c["right"]["entity_id"]],
                }
            )
    for sh in range(n_shards):
        shards[sh].sort(key=lambda rec: _h(seed, "order", rec["rid"]))
    return shards, key


ADJ_DECISION_SQL = """
SELECT id, ref FROM km.audit_log
 WHERE action = 'adjudication.decision' AND ref->>'item_id' = :i
 ORDER BY id DESC LIMIT 1
"""


def load_adjudicator_views(conn, drawn: list[Drawn]) -> dict[str, dict[str, Any]]:
    """For every decided drawn/reserve pair: the campaign's stored evidence_snapshot (exactly what
    the adjudicator scored; Fable r1 MINOR-4) and its decision reason, keyed by pair_key.
    Index-backed (audit_log_decision_item_idx). A residue close has no snapshot (never scored)."""
    out: dict[str, dict[str, Any]] = {}
    for d in drawn:
        if d.cand.outcome not in ("accept", "reject"):
            continue
        for iid in d.cand.item_ids:
            row = conn.execute(sa.text(ADJ_DECISION_SQL), {"i": iid}).first()
            if row is None:
                continue
            ref = row[1] or {}
            snap = ref.get("evidence_snapshot")
            out[d.pair_key] = {
                "item_id": iid,
                "audit_id": int(row[0]),
                "reason": ref.get("reason"),
                "evidence_snapshot": snap,
                "snapshot_sha256": None
                if snap is None
                else hashlib.sha256(
                    json.dumps(snap, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest(),
            }
            if snap is not None:
                break
    return out


# ---------------------------------------------------------------------------
# shard check (machine prepass + canary floor) — PLAN §5 / §6 / §7 arm 1
# ---------------------------------------------------------------------------
def ws_fold(s: str) -> str:
    """Whitespace CODEPOINTS and the Unicode NORMALIZATION FORM are irrelevant to a verbatim check
    (LANE-RULES 37 / CLAUDE.md C1): a decomposed (NFD) letter renders exactly like its composed
    form, so a rater cannot see the difference (lane G1PREREG q01: an NFD-emitted quote failed
    10/10 shards before this fold)."""
    return _WS.sub(" ", unicodedata.normalize("NFC", s).replace("\u00a0", " ")).strip()


def quote_problem(rec: dict[str, Any], q: Any) -> str | None:
    """None if ``q`` is an acceptable quote for rater record ``rec``, else the refusal class:
    missing / is_name / short / non_substring. The quote must come from the EVIDENCE (context +
    quotes) and must not BE a name (Fable r1 MAJOR-2); >= QUOTE_MIN_CHARS folded characters."""
    if not isinstance(q, str) or not q.strip():
        return "missing"
    texts = [rec[s]["context"] for s in ("left", "right")]
    texts += [q2 for s in ("left", "right") for q2 in rec[s]["quotes"]]
    names = {
        ws_fold(n).casefold()
        for s in ("left", "right")
        for n in (rec[s]["surface"], rec[s]["canonical_name"], *rec[s]["aliases"])
        if n
    }
    if ws_fold(q).casefold() in names:
        return "is_name"
    if len(ws_fold(q)) < QUOTE_MIN_CHARS:
        return "short"
    if not any(ws_fold(q) in ws_fold(t) for t in texts):
        return "non_substring"
    return None


def quote_allowance(n_quotes: int) -> int:
    """Rejected quotes a shard may carry before it FAILs (each rejected one excludes its record)."""
    return max(QUOTE_REJECT_MIN_ALLOW, int(QUOTE_REJECT_MAX_RATE * n_quotes))


def quote_rejected(rec: dict[str, Any], o: dict[str, Any] | None) -> bool:
    """True when ``o`` is a grade >= 2 output whose quote quote_problem refuses (the record is excluded)."""
    g = (o or {}).get("grade")
    return (
        isinstance(g, int)
        and not isinstance(g, bool)
        and g >= 2
        and quote_problem(rec, (o or {}).get("quote")) is not None
    )


def check_shard(
    inputs: list[dict[str, Any]], outputs: list[dict[str, Any]], key: list[dict[str, Any]]
) -> dict[str, Any]:
    """Score ONE shard's pass-1 output. Verdict PASS / FAIL with reasons (counts only)."""
    by_rid = {r["rid"]: r for r in inputs}
    keyed = {k["rid"]: k for k in key}
    reasons: list[str] = []
    seen: Counter = Counter(o.get("rid") for o in outputs)
    dup = sum(1 for v in seen.values() if v > 1)
    unknown = sum(1 for r in seen if r not in by_rid)
    missing = sum(1 for r in by_rid if r not in seen)
    bad_grade = bad_quote = quote_missing = quote_is_name = quote_short = pool_defects = 0
    quotes_written = 0
    sim_agree = sim_n = 0
    hist: Counter = Counter()
    caught = scorable = 0
    for o in outputs:
        rid = o.get("rid")
        if rid not in by_rid or seen[rid] > 1:
            continue
        g = o.get("grade")
        k = keyed.get(rid, {})
        if o.get("pool_defect"):
            pool_defects += 1
            if k.get("canary"):
                scorable += 1  # a POOL_DEFECT on a canary is a miss
            continue
        if not isinstance(g, int) or isinstance(g, bool) or g not in (0, 1, 2, 3):
            bad_grade += 1
            continue
        hist[g] += 1
        rejected_here = False
        if g >= 2:
            quotes_written += 1
            prob = quote_problem(by_rid[rid], o.get("quote"))
            rejected_here = prob is not None
            if prob == "missing":
                quote_missing += 1
            elif prob == "is_name":
                quote_is_name += 1
            elif prob == "short":
                quote_short += 1
            elif prob == "non_substring":
                bad_quote += 1
        if not k.get("canary"):
            # REPORT-ONLY diagnostic (Fable r2 MAJOR-r2-1 (iii); never a gate, D-IMPL-278): how often
            # this lane's drawn-pair grade agrees with a NAME-SIMILARITY rule (surface Jaccard >= 0.2).
            rec = by_rid[rid]
            naive = trigram_jaccard(rec["left"]["surface"], rec["right"]["surface"]) >= 0.2
            sim_n += 1
            sim_agree += (g >= 2) == naive
        if k.get("canary"):
            scorable += 1
            # a canary whose quote is rejected cannot be credited (its call is excluded): a MISS
            if (g >= 2) == (k["expected"] == "SAME") and not rejected_here:
                caught += 1
    rate = caught / scorable if scorable else None
    if dup or unknown or missing:
        reasons.append(f"coverage dup={dup} unknown={unknown} missing={missing}")
    if bad_grade:
        reasons.append(f"bad_grade={bad_grade}")
    n_rejected = bad_quote + quote_missing + quote_is_name + quote_short
    allowance = quote_allowance(quotes_written)
    if n_rejected > allowance:
        # PREREG r3 (Fable S4 MAJOR-1, superseding r1 NOTE-5's one-quote rule): each rejected quote excludes
        # its record; MORE than the allowance fails the WHOLE shard (discarded and re-run, never repaired).
        reasons.append(
            f"quote_rejected {n_rejected} > allowance {allowance} (non_substring={bad_quote} "
            f"missing={quote_missing} is_name={quote_is_name} short={quote_short})"
        )
    if scorable < CANARY_MIN_SCORABLE:
        reasons.append(f"canaries scorable {scorable} < {CANARY_MIN_SCORABLE}")
    elif rate is not None and rate < CANARY_CATCH_FLOOR:
        reasons.append(f"canary catch {rate:.3f} < {CANARY_CATCH_FLOOR}")
    return {
        "verdict": "FAIL" if reasons else "PASS",
        "reasons": reasons,
        "records_in": len(inputs),
        "records_out": len(outputs),
        "grade_histogram": {str(k): hist[k] for k in sorted(hist)},
        "pool_defects": pool_defects,
        "quotes_written": quotes_written,
        "quote_rejected": n_rejected,
        "quote_allowance": allowance,
        "records_excluded_quote": n_rejected,
        "quote_rejected_by_class": {
            "non_substring": bad_quote,
            "missing": quote_missing,
            "is_name": quote_is_name,
            "short": quote_short,
        },
        "canaries_scorable": scorable,
        "canaries_caught": caught,
        "canary_catch_rate": None if rate is None else round(rate, 4),
        "report_only_naive_sim_agreement": round(sim_agree / sim_n, 4) if sim_n else None,
        "report_only_naive_sim_n": sim_n,
    }


# ---------------------------------------------------------------------------
# prompts
# ---------------------------------------------------------------------------
PROMPT_TEMPLATE = """OI-193 RESOLUTION GOLD — PASS 1 RATER PROMPT — shard {shard:02d} of {n_shards}
(lane G1, session 136; seed {seed}; NOT TO BE DISPATCHED before the OI-193 authoring PREREG tag, PLAN.txt §9 step 2)

You are one stateless pass-1 rater. Read ONLY the two files named below. Write ONLY the output file named below.

RUBRIC (the instrument; read it fully, follow its "The target", "The grades", "Your output" and "Blindness and canaries"
sections; ignore its Pass 2 / Pass 3 / Second grade / Strata sections — they are for other lanes):
  {rubric}
  sha256 {rubric_sha}

INPUT ({n_records} records, one JSON object per line):
  {input}
  sha256 {input_sha}

Input record shape (this pack's form of the rubric's input record): {{"rid": ..., "left": SIDE, "right": SIDE}} with
SIDE = {{"surface", "script" (latin|cyrillic|han|none), "canonical_name", "entity_type", "description", "aliases",
"context", "quotes"}}. "context" is one verbatim source excerpt for that side (one of its quotes); "quotes" are up to
4 verbatim source excerpts. There is no stratum, language pair, score or decision in your input, by design.

OUTPUT — write exactly one JSON object per input line, in any order, to:
  {output}
  {{"rid": "<copy>", "grade": 0|1|2|3, "quote": "<verbatim substring of that record's "context" or "quotes" ONLY —
  never a surface, canonical name or alias on its own, and at least {qmin} characters; REQUIRED for grade >= 2>", "reason": "<= 1 sentence; REQUIRED
  for grade >= 2>"}}
  A quote that is not a verbatim excerpt of context/quotes, is only a name, or is shorter than {qmin} characters is
  REJECTED: that record is excluded from the pack. More than max(3, 10 % of your quotes) rejected quotes fail this
  WHOLE shard.
  For a record you cannot grade (rubric: POOL_DEFECT) write {{"rid": "<copy>", "pool_defect": "<one-line reason>"}}
  and NO grade.

HAND BACK COUNTS ONLY: lines received, records written, the grade histogram (counts per grade), the POOL_DEFECT count.
Never an rid, a grade for a named record, a quote or any input text.
"""


def write_prompts(
    out: Path, shard_paths: list[Path], seed: str, rubric: Path, repo_root: Path, deploy_root: Path
) -> list[Path]:
    """Prompt files name ABSOLUTE paths under ``deploy_root`` (the main checkout, where the
    controller copies local-only/ before the wave). No corpus text enters a prompt."""
    pdir = out / "prompts"
    pdir.mkdir(parents=True, exist_ok=True)
    written = []
    for i, sp in enumerate(shard_paths):
        rel_in = sp.relative_to(repo_root)
        rel_out = rel_in.with_name(rel_in.name.replace(".input.jsonl", ".pass1.output.jsonl"))
        text = PROMPT_TEMPLATE.format(
            shard=i,
            n_shards=len(shard_paths),
            seed=seed,
            rubric=deploy_root / rubric.relative_to(repo_root),
            rubric_sha=sha256_file(rubric),
            input=deploy_root / rel_in,
            input_sha=sha256_file(sp),
            n_records=sum(1 for x in sp.read_text(encoding="utf-8").splitlines() if x.strip()),
            output=deploy_root / rel_out,
            qmin=QUOTE_MIN_CHARS,
        )
        p = pdir / f"pass1-shard-{i:02d}.prompt.txt"
        p.write_text(text, encoding="utf-8")
        written.append(p)
    return written


def write_prompt_set(
    out: Path,
    shard_paths: list[Path],
    seed: str,
    rubric: Path,
    repo_root: Path,
    deploy_root: Path,
    pilot_shard: int | None = None,
) -> list[Path]:
    """Pass-1 prompts over a UNION of shard files (lane G1PREREG: the frozen 10 + the top-up 6).
    A shard file under ``repo_root`` (this checkout) or under ``deploy_root`` (main, where the
    controller copies local-only/) is named by its ABSOLUTE deploy path; the shard number comes from
    the file name. ``pilot_shard`` adds two PILOT copies (pilot-a / pilot-b) with distinct outputs
    (the C4 RERUN pilot, PREREG r2 section 5.4). No corpus text enters a prompt."""
    pdir = out / "prompts"
    pdir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    rub_rel = rubric.resolve().relative_to(repo_root.resolve())
    for sp in sorted(shard_paths, key=lambda p: p.name):
        sp = sp.resolve()
        try:
            rel_in = sp.relative_to(repo_root.resolve())
        except ValueError:
            rel_in = sp.relative_to(deploy_root.resolve())
        m = re.search(r"shard-(\d+)\.input\.jsonl$", sp.name)
        if m is None:
            raise SystemExit(f"not a shard input file: {sp}")
        num = int(m.group(1))
        variants = [("", ".pass1.output.jsonl")]
        if pilot_shard is not None and num == pilot_shard:
            variants += [
                (".pilot-a", ".pilot-a.output.jsonl"),
                (".pilot-b", ".pilot-b.output.jsonl"),
            ]
        for tag, suffix in variants:
            rel_out = rel_in.with_name(rel_in.name.replace(".input.jsonl", suffix))
            text = PROMPT_TEMPLATE.format(
                shard=num,
                n_shards=len(shard_paths),
                seed=seed,
                rubric=deploy_root / rub_rel,
                rubric_sha=sha256_file(rubric),
                input=deploy_root / rel_in,
                input_sha=sha256_file(sp),
                n_records=sum(1 for x in sp.read_text(encoding="utf-8").splitlines() if x.strip()),
                output=deploy_root / rel_out,
                qmin=QUOTE_MIN_CHARS,
            )
            if tag:
                text = text.replace(
                    "NOT TO BE DISPATCHED before the OI-193 authoring PREREG tag, PLAN.txt §9 step 2)",
                    f"C4 RERUN PILOT copy {tag[1:]}: dispatched BEFORE the tag, once the pass-1 rule is final "
                    "(Fable S4 round 2; PREREG r4 5.6); its grades are discarded, only its counts are kept)",
                )
                assert "C4 RERUN PILOT" in text
            p = pdir / f"pass1-shard-{num:02d}{tag}.prompt.txt"
            p.write_text(text, encoding="utf-8")
            written.append(p)
    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _dump(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )


def _jsonl(p: Path, rows: Iterable[Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str) + "\n")


def _read_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _collect(
    conn, args
) -> tuple[dict[str, Any], list[Candidate], dict[str, Any], dict, MergeIndex, list]:
    ident = store_identity(conn, campaign_lo=args.campaign_lo, campaign_hi=args.campaign_hi)
    merges, mstats = load_merges(conn, args.campaign_lo, args.campaign_hi)
    ident["campaign_entity_merge_rows"] = mstats
    pop = load_population(conn)
    ids = [x for r in pop for x in (r["l"], r["r"]) if x]
    ents = load_entities(conn, ids)
    aliases = load_aliases(conn, ids)
    cands, excl = build_candidates(pop, ents, merges, args.seed, aliases)
    summary = census_summary(cands, excl, len(pop))
    summary["population_by_outcome"] = dict(sorted(Counter(outcome_of(r) for r in pop).items()))
    return ident, cands, summary, ents, merges, pop


def run_topup(args) -> int:
    """The F5 top-up draw (R-136-41): ONE REPEATABLE READ READ ONLY transaction; the draw and the
    canary build are run TWICE inside it and must agree (determinism on one snapshot)."""
    out: Path = args.out.resolve()
    try:
        out.relative_to(args.repo_root.resolve())
    except ValueError:
        print(f"refusing: --out {out} is not under --repo-root", file=sys.stderr)
        return 2
    targets = parse_targets(args.targets)
    flo = args.frozen_dir / "local-only"
    f_items = _read_jsonl(flo / "items.jsonl")
    f_key = _read_jsonl(flo / "key.jsonl")
    f_can = _read_jsonl(flo / "canaries.jsonl")
    frozen_item_ids = {i for it in f_items for i in it["item_ids"]}
    frozen_pair_keys = {it["pair_key"] for it in f_items} | {k["pair_key"] for k in f_key}
    frozen_entities = {it[s]["entity_id"] for it in f_items + f_can for s in ("left", "right")}
    frozen_rids = {k["rid"] for k in f_key}
    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("refusing: KM_DATABASE_URL unset", file=sys.stderr)
        return 2
    engine, conn = connect(dsn, expect_db=args.expect_db)
    try:
        ident, cands, summary, ents, merges, pop = _collect(conn, args)
        pop_pairs = {frozenset((r["l"], r["r"])) for r in pop if r["l"] and r["r"]}
        runs = []
        for _ in range(2):
            drawn, sources, dstats = draw_topup(
                conn, cands, ents, merges, targets, frozen_item_ids, frozen_pair_keys
            )
            n_shards = -(-len(drawn) // SHARD_ITEMS)
            canaries, cstats = build_canaries(
                conn, drawn, sources, ents, merges, pop_pairs, n_shards, args.seed, frozen_entities
            )
            runs.append((drawn, sources, dstats, canaries, cstats))
        sig = [
            (
                [d.pair_key for d in r[0]],
                [pair_key_from_sides(c["left"], c["right"]) for cs in r[3] for c in cs],
            )
            for r in runs
        ]
        identical = sig[0] == sig[1]
        drawn, sources, dstats, canaries, cstats = runs[0]
        adjudicator = load_adjudicator_views(conn, drawn)
    finally:
        conn.rollback()
        conn.close()
        engine.dispose()
    if not identical:
        print("topup DETERMINISM DIFFER (two draws on one snapshot disagree)", file=sys.stderr)
        return 3
    shards, key = build_shards(drawn, canaries, args.seed, adjudicator)
    key = offset_key_shards(key, TOPUP_SHARD_OFFSET)
    clash = frozen_rids & {k["rid"] for k in key}
    if clash:
        print(f"refusing: {len(clash)} rid(s) collide with the frozen pack", file=sys.stderr)
        return 3
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    lo = out / "local-only"
    _jsonl(
        lo / "items.jsonl",
        (
            {
                "pair_key": d.pair_key,
                "stratum": d.cand.stratum,
                "reserve": False,
                "outcome": d.cand.outcome,
                "script_pair": d.cand.script_pair,
                "sources": d.cand.sources,
                "paths": d.cand.paths,
                "item_ids": d.cand.item_ids,
                "claim_languages": d.claim_languages,
                "left": d.left,
                "right": d.right,
            }
            for d in drawn
        ),
    )
    _jsonl(
        lo / "adjudicator-views.jsonl",
        ({"pair_key": pk, **v} for pk, v in sorted(adjudicator.items())),
    )
    _jsonl(
        lo / "canaries.jsonl",
        (
            {
                "shard": i + TOPUP_SHARD_OFFSET,
                "class": c["class"],
                "expected": c["expected"],
                "left": c["left"],
                "right": c["right"],
            }
            for i, cs in enumerate(canaries)
            for c in cs
        ),
    )
    for i, sh in enumerate(shards):
        _jsonl(lo / "shards" / f"shard-{i + TOPUP_SHARD_OFFSET:02d}.input.jsonl", sh)
    _jsonl(lo / "key.jsonl", key)
    f_drawn = Counter((k["stratum"], k["outcome"]) for k in f_key if not k["canary"])
    weights = {}
    for s in STRATUM_IDS:
        elig = summary["strata"][s]["by_outcome"].get("accept", 0)
        n_f = f_drawn.get((s, "accept"), 0)
        n_t = sum(1 for d in drawn if d.cand.stratum == s)
        weights[s] = {
            "eligible_merged_at_topup_store": elig,
            "merged_drawn_frozen": n_f,
            "merged_drawn_topup": n_t,
            "merged_drawn_total": n_f + n_t,
            "inclusion_fraction_merged": round((n_f + n_t) / elig, 6) if elig else None,
        }
    local_files = sorted(p for p in lo.rglob("*") if p.is_file())
    _dump(
        out / "topup-manifest.json",
        {
            "utc": stamp,
            "seed": args.seed,
            "ruling": "R-136-41",
            "store": ident,
            "census": summary,
            "targets": targets,
            "draw": dstats,
            "determinism_two_draws_one_snapshot": "identical",
            "frozen_pack": {
                "dir": str(args.frozen_dir),
                "items_sha256": sha256_file(flo / "items.jsonl"),
                "key_sha256": sha256_file(flo / "key.jsonl"),
                "excluded_item_ids": len(frozen_item_ids),
                "excluded_pair_keys": len(frozen_pair_keys),
                "excluded_entities": len(frozen_entities),
            },
            "weights_merged_outcome": weights,
            "shards": {
                "numbers": [i + TOPUP_SHARD_OFFSET for i in range(len(shards))],
                "items_per_shard": [
                    sum(1 for k in key if k["shard"] == i + TOPUP_SHARD_OFFSET and not k["canary"])
                    for i in range(len(shards))
                ],
                "canaries_per_shard": [
                    sum(1 for k in key if k["shard"] == i + TOPUP_SHARD_OFFSET and k["canary"])
                    for i in range(len(shards))
                ],
                "canary_mix": CANARY_MIX,
                "canary_build": cstats,
            },
            "adjudicator_views": {
                "with_audit_row": len(adjudicator),
                "with_evidence_snapshot": sum(
                    1 for v in adjudicator.values() if v["evidence_snapshot"] is not None
                ),
            },
            "local_only_sha256": {str(p.relative_to(out)): sha256_file(p) for p in local_files},
        },
    )
    print(f"topup store audit_max_id {ident['audit_max_id']} epoch_id {ident['epoch_id']}")
    for s, st in dstats.items():
        if not s.startswith("_"):
            print(
                f"topup {s} target {st['target']} drawn {st['drawn']} shortfall {st['shortfall']} "
                f"eligible_merged_outside_frozen {st['eligible_merged_outside_frozen']}"
            )
    print(
        f"topup shards {len(shards)} records {sum(len(x) for x in shards)} canaries "
        f"{sum(1 for k in key if k['canary'])} canary_sources {dstats['_canary_sources']}"
    )
    print("topup DETERMINISM two draws on one snapshot: identical")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("census", "draw"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--seed", default=DEFAULT_SEED)
        p.add_argument("--expect-db", default="km")
        p.add_argument(
            "--campaign-lo",
            type=int,
            required=True,
            help="audit id BEFORE the campaign (exclusive)",
        )
        p.add_argument(
            "--campaign-hi", type=int, required=True, help="audit id AFTER the campaign (inclusive)"
        )
        if name == "draw":
            p.add_argument("--rubric", type=Path, required=True)
            p.add_argument("--repo-root", type=Path, default=Path.cwd())
            p.add_argument("--deploy-root", type=Path, default=Path("/home/user/source/agentkm"))
    c = sub.add_parser("check")
    c.add_argument("--input", type=Path, required=True)
    c.add_argument("--output", type=Path, required=True)
    c.add_argument("--key", type=Path, required=True)
    t = sub.add_parser("topup", help="F5 top-up (R-136-41): merged pairs, a NEW draw identity")
    t.add_argument("--out", type=Path, required=True)
    t.add_argument(
        "--frozen-dir", type=Path, required=True, help="the frozen draw dir (local-only/)"
    )
    t.add_argument("--seed", default=TOPUP_SEED)
    t.add_argument("--targets", default=None)
    t.add_argument("--expect-db", default="km")
    t.add_argument("--campaign-lo", type=int, required=True)
    t.add_argument("--campaign-hi", type=int, required=True)
    t.add_argument("--repo-root", type=Path, default=Path.cwd())
    pr = sub.add_parser("prompts", help="pass-1 prompts over a union of shard files (+ pilots)")
    pr.add_argument("--out", type=Path, required=True)
    pr.add_argument("--shards", type=Path, nargs="+", required=True)
    pr.add_argument("--seed", required=True)
    pr.add_argument("--rubric", type=Path, required=True)
    pr.add_argument("--repo-root", type=Path, default=Path.cwd())
    pr.add_argument("--deploy-root", type=Path, default=Path("/home/user/source/agentkm"))
    pr.add_argument("--pilot-shard", type=int, default=None)
    args = ap.parse_args(argv)

    if args.cmd == "prompts":
        ps = write_prompt_set(
            args.out.resolve(),
            args.shards,
            args.seed,
            args.rubric.resolve(),
            args.repo_root.resolve(),
            args.deploy_root,
            args.pilot_shard,
        )
        print(f"prompts written {len(ps)} rubric_sha256 {sha256_file(args.rubric)}")
        return 0
    if args.cmd == "topup":
        return run_topup(args)

    if args.cmd == "check":
        res = check_shard(_read_jsonl(args.input), _read_jsonl(args.output), _read_jsonl(args.key))
        print(json.dumps(res, sort_keys=True))
        print(f"SHARD CHECK: {res['verdict']}")
        return 0 if res["verdict"] == "PASS" else 1

    out: Path = args.out.resolve()
    if args.cmd == "draw":
        try:  # Fable r1 NOTE-1: validated BEFORE any DB work or write
            out.relative_to(args.repo_root.resolve())
        except ValueError:
            print(f"refusing: --out {out} is not under --repo-root", file=sys.stderr)
            return 2
    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print(
            "refusing: KM_DATABASE_URL unset (an unset DSN falls back to production km)",
            file=sys.stderr,
        )
        return 2
    engine, conn = connect(dsn, expect_db=args.expect_db)
    try:
        ident, cands, summary, ents, merges, pop = _collect(conn, args)
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        if args.cmd == "census":
            _dump(
                out / "census.json",
                {"utc": stamp, "seed": args.seed, "store": ident, "census": summary},
            )
            for s in STRATUM_IDS:
                st = summary["strata"][s]
                print(
                    f"census {s} eligible_pairs {st['eligible_pairs']} needed {st['needed_draw_plus_reserve']} "
                    f"sufficient {st['sufficient']}"
                )
            print(f"census eligible_pairs_total {summary['eligible_pairs_total']}")
            return 0
        drawn, sources, dstats = draw(conn, cands, ents, merges)
        pop_pairs = {frozenset((r["l"], r["r"])) for r in pop if r["l"] and r["r"]}
        n_items = sum(1 for d in drawn if not d.reserve)
        n_shards = -(-n_items // SHARD_ITEMS)
        canaries, cstats = build_canaries(
            conn, drawn, sources, ents, merges, pop_pairs, n_shards, args.seed
        )
        adjudicator = load_adjudicator_views(conn, drawn)
    finally:
        conn.rollback()  # read-only transaction: nothing to commit
        conn.close()
        engine.dispose()

    lo = out / "local-only"
    _jsonl(
        lo / "items.jsonl",
        (
            {
                "pair_key": d.pair_key,
                "stratum": d.cand.stratum,
                "reserve": d.reserve,
                "outcome": d.cand.outcome,
                "script_pair": d.cand.script_pair,
                "sources": d.cand.sources,
                "paths": d.cand.paths,
                "item_ids": d.cand.item_ids,
                "claim_languages": d.claim_languages,
                "left": d.left,
                "right": d.right,
            }
            for d in drawn
        ),
    )
    _jsonl(
        lo / "adjudicator-views.jsonl",
        ({"pair_key": pk, **v} for pk, v in sorted(adjudicator.items())),
    )
    _jsonl(
        lo / "canaries.jsonl",
        (
            {
                "shard": i,
                "class": c["class"],
                "expected": c["expected"],
                "left": c["left"],
                "right": c["right"],
            }
            for i, cs in enumerate(canaries)
            for c in cs
        ),
    )
    shards, key = build_shards(drawn, canaries, args.seed, adjudicator)
    shard_paths = []
    for i, sh in enumerate(shards):
        sp = lo / "shards" / f"shard-{i:02d}.input.jsonl"
        _jsonl(sp, sh)
        shard_paths.append(sp)
    _jsonl(lo / "key.jsonl", key)
    prompts = write_prompts(
        out,
        shard_paths,
        args.seed,
        args.rubric.resolve(),
        args.repo_root.resolve(),
        args.deploy_root,
    )
    local_files = sorted(p for p in lo.rglob("*") if p.is_file())
    manifest = {
        "utc": stamp,
        "seed": args.seed,
        "store": ident,
        "census": summary,
        "draw": dstats,
        "shards": {
            "n": len(shards),
            "items_per_shard": [
                sum(1 for k in key if k["shard"] == i and not k["canary"])
                for i in range(len(shards))
            ],
            "canaries_per_shard": [
                sum(1 for k in key if k["shard"] == i and k["canary"]) for i in range(len(shards))
            ],
            "canary_mix": CANARY_MIX,
            "canary_build": cstats,
            "canary_source": "REAL corpus: self-split + transplant of canary-source sides",
        },
        "adjudicator_views": {
            "decided_pairs_drawn_or_reserve": sum(
                1 for d in drawn if d.cand.outcome in ("accept", "reject")
            ),
            "with_audit_row": len(adjudicator),
            "with_evidence_snapshot": sum(
                1 for v in adjudicator.values() if v["evidence_snapshot"] is not None
            ),
        },
        "rubric_sha256": sha256_file(args.rubric),
        "prompts": [str(p.relative_to(out)) for p in prompts],
        "local_only_sha256": {str(p.relative_to(out)): sha256_file(p) for p in local_files},
    }
    _dump(out / "draw-manifest.json", manifest)
    for s in STRATUM_IDS:
        st = dstats[s]
        print(
            f"draw {s} drawn {st['drawn']} reserve {st['reserve']} shortfall {st['shortfall_vs_draw']}"
        )
    print(
        f"draw shards {len(shards)} records {sum(len(s) for s in shards)} canaries {sum(1 for k in key if k['canary'])}"
    )
    print(f"draw rejected_doc_refs_seen {dstats['_rejected_doc_refs_seen']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
