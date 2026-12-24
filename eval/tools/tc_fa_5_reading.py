#!/usr/bin/env python3
"""TC-FA-5 — the fa name pack / trigram sanity reading (lane fa-cards, session 142). Zero model calls.

One verdict rule, two measures of a name pair:

``reference``  pure Python: a key function plus a pg_trgm-style similarity, combined the way
               ``km.claims.blocking.block_candidates`` combines arm 1 (trigram) and arm 2c (``fa_key``): an
               equal key lifts a candidate to the cap ``accept_band - 1e-3`` and never above it. Used for the
               card's passability arms (the deployed key FUNCTION as known-good, deliberately wrong keys as
               known-bad). It is NOT the reading.
``deployed``   the reading of record: for each pair, in a lane database (never ``km``, never ``km_test``), side A
               is written as an entity alias through the production alias statement, side B is blocked through
               the real ``block_candidates`` and decided by the real ``decide``; the candidate's ``via`` and
               ``score`` and the decision are read and the transaction is rolled back; then the other direction. ``pg_trgm`` is Postgres's own, ``accept_band`` is the
               live km.toml value.

Bars (pre-registered in docs/plans/session-142/farsi/PREREG-TC-FA-5.txt; D = gold different, S = gold same):
  (i)(a)  0 D pairs outside the same-key classes with an equal key
  (i)(b)  0 D pairs with an equal key and different verbatim surfaces that the first-pass decision AUTO-MERGES
  (i)(c)  0 D pairs with different verbatim surfaces that the first-pass decision AUTO-MERGES, any class
  (i)(d)  0 single-harakat variants of a pack name of 3..7 letters that the first-pass decision AUTO-MERGES
  "auto-merges" = km.claims.decide.decide returns ``resolve`` for the surface against the other side's entity: one
  candidate at or above accept_band and no pre-accept veto. A band score the veto refuses is reported, not failed.
  (ii)    fa_key equal on >= 0.95 of the S pairs of fold_yk + fold_zwnj_solid, n >= 50
  (iii)   the pack counts: >= 200 pairs, raw agreement >= 0.90, Fleiss kappa >= 0.80, canaries >= 5/6 per wave,
          and the pack's sha256 is the pinned one
A D pair whose two verbatim surfaces are IDENTICAL is a homonym: no key and no trigram can tell its sides apart, so
it is excluded from (i)(b)/(i)(c) by this registered rule and listed — and what the arm DOES with it is reported
beside the exclusion (``excluded.identical_surface_auto_merged``), because the session-141b bar text did not exclude it.

Report-only legs (never in the verdict; fold r1):
  appended_letter_channel   per pack name, its 32 single-appended-letter variants: how many reach the accept band
                            and how many the decision binds. No gold: an appended letter may or may not make a
                            different entity. The mechanism F1 was found on (similarity (T-1)/(T+2), T = trigram count).
  translit_twin_alias_arm   bar (iv) of the session-141b text: of the gold-same Latin-twin pairs, how many the arm
                            RETRIEVES as a candidate, by ``via`` (the deployed arm reports ``translit`` for the alias arm).
  accept_band_sources       km.toml's band and the km.config band the deployed resolver overlays on it; a difference
                            is NO READING (the instrument would read a band production does not run).

Outputs: ``--out`` is the full record WITH pair ids and must sit under a ``local-only`` directory; ``--counts-out`` is
the tracked copy with every id list replaced by its count (the counts-only rule before a PREREG tag, and after it).

Usage (reference arms, no database):
    PYTHONPATH=$PWD/src python tc_fa_5_reading.py --pack <pack-fa-names.jsonl> --counts-dir <counts/> \
        --arm reference:deployed-key --out <json>
Usage (the reading; lane DB only — the tool refuses any database not named km_test_<lane>):
    set -a; . /etc/km/env; set +a
    KM_DATABASE_URL="${KM_DATABASE_URL%/km}/km_test_s142_fa_cards" PYTHONPATH=$PWD/src python tc_fa_5_reading.py \
        --pack <pack-fa-names.jsonl> --counts-dir <counts/> --arm deployed --pinned-sha256 <sha> \
        --km-config-band <accept_band_read.py's output, read from PRODUCTION km> \
        --out <local-only/...json> --counts-out <tracked counts json>
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
import tomllib
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.claims.decide import pre_accept_veto
from km.claims.fa_key import fa_key, has_arabic_letter
from km.common import fa_fold

RULE_ID = "tc-fa-5-r1"
FOLD_BAR = 0.95
FOLD_MIN_N = 50
PACK_FLOOR = 200
AGREEMENT_FLOOR = 0.90
KAPPA_FLOOR = 0.80
CANARY_FLOOR = 5 / 6
SAME_KEY_QUOTA = 15
#: The classes whose D pairs are EXPECTED to share a key (harakat-only minimal pairs; cross-document homonyms).
SAME_KEY_CLASSES = frozenset({"same_key_trap", "xdoc_same_key"})
#: The fold classes bar (ii) reads. fold_zwnj_space and maksura are recall classes reported beside it.
FOLD_CLASSES = ("fold_yk", "fold_zwnj_solid")
REPORT_RECALL_CLASSES = ("fold_zwnj_space", "maksura", "translit_twin", "xdoc_same_key")
#: fatha, damma, kasra, shadda, sukun — the marks a harakat-only minimal pair differs in.
HARAKAT = ("َ", "ُ", "ِ", "ّ", "ْ")
#: The kit's own seed range for a harakat trap (eval/reports/session-141b/lanes/fa-gold/RUNBOOK.txt 5.3a).
NEIGHBOURHOOD_LETTERS = (3, 7)
PG_TRGM_LIMIT = 0.3
#: The 32 letters of the Persian alphabet: the single letters the report-only appended-letter leg appends to a name.
APPENDED_LETTERS: tuple[str, ...] = tuple("ابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی")
#: Keys whose list values are label ids (or a hash of a name): withheld from every tracked copy.
ID_LIST_KEYS = frozenset({"pair_ids", "identical_surface_gold_different", "name_sha12"})


@dataclass(frozen=True)
class PairMeasure:
    key_equal: bool
    #: the best candidate score of the pair, either direction
    score: float
    via: str
    #: True when the deployed first-pass decision BINDS the surface to the other side's entity without review
    #: (``km.claims.decide.decide`` returns ``resolve``) in either direction — the false-merge event on a D pair.
    auto_merge: bool


Measure = Callable[[str, str], PairMeasure]


# -------------------------------------------------------------------------------------- reference measure


def _is_word_char(ch: str) -> bool:
    """A word character for the reference tokeniser: alphanumeric, or a combining mark (a harakat stays inside its
    word — treating it as a separator would turn two harakat-only different words into the same letters)."""
    return ch.isalnum() or unicodedata.category(ch).startswith("M")


def _words(s: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    for ch in s.lower():
        if _is_word_char(ch):
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def _trigrams(s: str) -> set[str]:
    out: set[str] = set()
    for w in _words(s):
        p = f"  {w} "
        out |= {p[i : i + 3] for i in range(len(p) - 2)}
    return out


def trigram_similarity(a: str, b: str) -> float:
    """pg_trgm's ``similarity`` as documented: lower-cased words, each padded with two leading and one trailing space,
    the SET of trigrams, |intersection| / |union|. A REFERENCE, not Postgres: probe p05 compares it with the lane
    database's own ``similarity()`` on synthetic names."""
    x, y = _trigrams(a), _trigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def appended_letter_similarity(trigram_count: int) -> float:
    """pg_trgm similarity of a name with ``trigram_count`` distinct trigrams and the same name plus ONE appended
    letter, when the two new trigrams are new to the name: the trailing trigram ``xy_`` is replaced by ``xyz`` and
    ``yz_``, so the intersection is T-1 and the union T+2. At or above 0.83 for every T >= 16 (review r1 finding 4)."""
    return (trigram_count - 1) / (trigram_count + 2)


def _collapsed(key: str) -> str:
    return " ".join(key.split())


def reference_measure(key_fn: Callable[[str], str], accept_band: float) -> Measure:
    cap = accept_band - 1e-3

    def measure(a: str, b: str) -> PairMeasure:
        equal = _collapsed(key_fn(a)) == _collapsed(key_fn(b))
        trgm = trigram_similarity(a, b)
        trgm = trgm if trgm >= PG_TRGM_LIMIT else 0.0
        if equal and has_arabic_letter(a) and has_arabic_letter(b) and trgm < cap:
            return PairMeasure(True, cap, "fa_key", False)
        # decide()'s single-accept branch: one candidate at or above the band binds unless the pre-accept hook
        # (year / designator / part-number vetoes) refuses it. The exact-surface homonym guard needs an embedding
        # and is not modelled: an identical-surface pair is excluded from the bars by rule.
        merged = trgm >= accept_band and (
            pre_accept_veto(b, [a], decision_path="resolve") is None
            or pre_accept_veto(a, [b], decision_path="resolve") is None
        )
        return PairMeasure(equal, trgm, "trgm" if trgm else "none", merged)

    return measure


# ---------------------------------------------------------------------------------------- deployed measure


class DeployedMeasure:
    """The pair through the DEPLOYED blocking path in a lane database. Every pair runs inside a transaction that is
    rolled back, so the database is left as it was found."""

    def __init__(self, engine, cfg: dict) -> None:
        self.engine = engine
        self.cfg = cfg

    @staticmethod
    def _unit_vec(axis: int, dim: int = 1024) -> list[float]:
        v = [0.0] * dim
        v[axis] = 1.0
        return v

    def _one_way(self, conn, a: str, b: str) -> tuple[float, str, bool]:
        from uuid import uuid4

        from sqlalchemy import text

        from km.claims.blocking import block_candidates
        from km.claims.decide import decide
        from km.claims.fa_key import fa_alias_columns
        from km.claims.relate import _UPSERT_ALIAS_SQL
        from km.claims.translit import bgn_pcgn, gost_779b, han_pinyin, has_cyrillic
        from km.ingest.embed import vector_literal

        eid = uuid4()
        conn.execute(
            text(
                "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type, description, "
                " description_embedding, identifiers, status) "
                "VALUES (:id, :n, 'instance', 'concept', '', CAST(:v AS vector), '{}'::jsonb, 'active')"
            ),
            {"id": eid, "n": a, "v": vector_literal(self._unit_vec(1))},
        )
        cyr = has_cyrillic(a)
        conn.execute(
            _UPSERT_ALIAS_SQL,
            {
                "eid": eid,
                "alias": a,
                "lang": "fa",
                "translit": gost_779b(a) if cyr else None,
                "translit_en": bgn_pcgn(a) if cyr else None,
                "pinyin": han_pinyin(a),
                **fa_alias_columns(a, "fa"),
                "rv": "tc-fa-5",
            },
        )
        cands = block_candidates(
            conn,
            self.cfg,
            None,
            surface=b,
            context="",
            language="fa",
            embedding=self._unit_vec(900),
        )
        mine = [c for c in cands if c.entity_id == eid]
        # the DEPLOYED first-pass decision, with the candidate's own names (the only candidate there is)
        decision = decide(cands, self.cfg, surface=b, candidate_names=[a], candidate_identifiers={})
        merged = decision.action == "resolve" and decision.entity_id == eid
        return (float(mine[0].score), str(mine[0].via), merged) if mine else (0.0, "none", False)

    def __call__(self, a: str, b: str) -> PairMeasure:
        from km.claims.fa_key import alias_key_fa

        ka, kb = alias_key_fa(a, "fa"), alias_key_fa(b, "fa")
        best = (0.0, "none")
        merged = False
        for x, y in ((a, b), (b, a)):
            with self.engine.connect() as conn:
                tx = conn.begin()
                try:
                    score, via, m = self._one_way(conn, x, y)
                finally:
                    tx.rollback()
            merged = merged or m
            if score > best[0]:
                best = (score, via)
        return PairMeasure(ka is not None and ka == kb, best[0], best[1], merged)


def lane_engine():
    """An engine on the lane database named by KM_DATABASE_URL. Refuses anything that is not ``km_test_<lane>``."""
    from sqlalchemy import create_engine, text

    url = os.environ.get("KM_DATABASE_URL", "")
    name = url.rsplit("/", 1)[-1].split("?")[0]
    if not name.startswith("km_test_"):
        raise SystemExit(
            "the deployed arm runs in a LANE database (km_test_<lane>) only: KM_DATABASE_URL names "
            f"{name or 'nothing'!r}"
        )
    engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1))
    with engine.connect() as conn:
        current = conn.execute(text("SELECT current_database()")).scalar()
        has_trgm = conn.execute(
            text("SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'")
        ).scalar()
        rows = conn.execute(text("SELECT count(*) FROM km.entities")).scalar()
    if current != name or not has_trgm:
        raise SystemExit(f"current_database() = {current!r}, pg_trgm installed = {bool(has_trgm)}")
    if rows:
        raise SystemExit(
            f"{name}: km.entities holds {rows} rows; the reading needs an EMPTY entity table"
        )
    return engine, name


# ------------------------------------------------------------------------------------------- verdict rule


def harakat_variants(name: str) -> list[str]:
    """Every single-mark variant of ``name``: one harakat inserted after one Arabic letter."""
    out = []
    for i, ch in enumerate(name):
        if ch in fa_fold.ARABIC_LETTER:
            out.extend(name[: i + 1] + mark + name[i + 1 :] for mark in HARAKAT)
    return out


def appended_letter_channel(names, measure: Measure, *, accept_band: float) -> dict[str, Any]:
    """REPORT-ONLY (no gold): every pack name against itself plus one appended Persian letter. Counts only."""
    buckets = {
        k: {"names": 0, "names_with_a_variant_at_band": 0, "names_with_a_variant_auto_merged": 0}
        for k in ("T<16", "T>=16")
    }
    variants = at_band = merged = 0
    for n in sorted(x for x in names if x):
        b = buckets["T>=16" if len(_trigrams(n)) >= 16 else "T<16"]
        b["names"] += 1
        hit = bound = False
        for letter in APPENDED_LETTERS:
            m = measure(n, n + letter)
            variants += 1
            if m.score >= accept_band:
                at_band += 1
                hit = True
            if m.auto_merge:
                merged += 1
                bound = True
        b["names_with_a_variant_at_band"] += int(hit)
        b["names_with_a_variant_auto_merged"] += int(bound)
    return {
        "letters": len(APPENDED_LETTERS),
        "names": sum(b["names"] for b in buckets.values()),
        "variants": variants,
        "variants_at_band": at_band,
        "variants_auto_merged": merged,
        "by_trigram_count": buckets,
        "closed_form_at_T16": round(appended_letter_similarity(16), 4),
    }


def counts_only(out: dict[str, Any]) -> dict[str, Any]:
    """A copy of a reading with every id list replaced by its count: the only form a tracked file may carry."""

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: (
                    f"{len(v)} id(s) withheld"
                    if k in ID_LIST_KEYS and isinstance(v, list)
                    else walk(v)
                )
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(copy.deepcopy(out))


def _letters(name: str) -> int:
    return sum(1 for ch in fa_key(name) if ch in fa_fold.ARABIC_LETTER)


def _validity_problem(
    validity: dict[str, Any], pack_sha256: str, pinned_sha256: str | None
) -> str | None:
    if pinned_sha256 is not None and pack_sha256 != pinned_sha256:
        return f"pack sha256 {pack_sha256[:16]} is not the pinned {pinned_sha256[:16]}"
    if int(validity["pack_pairs"]) < PACK_FLOOR:
        return f"pack holds {validity['pack_pairs']} pairs, below the floor {PACK_FLOOR}"
    if float(validity["raw_pairwise_agreement_all_labelled"]) < AGREEMENT_FLOOR:
        return f"raw agreement {validity['raw_pairwise_agreement_all_labelled']} is below the floor {AGREEMENT_FLOOR}"
    if float(validity["fleiss_kappa_all_labelled"]) < KAPPA_FLOOR:
        return (
            f"Fleiss kappa {validity['fleiss_kappa_all_labelled']} is below the floor {KAPPA_FLOOR}"
        )
    for wave, (caught, total) in sorted(validity["canaries"].items()):
        if total == 0 or caught / total < CANARY_FLOOR:
            return f"canaries of wave {wave}: {caught} of {total}, below 5/6"
    return None


def score_pack(
    rows: list[dict],
    measure: Measure,
    *,
    accept_band: float,
    validity: dict[str, Any],
    pack_sha256: str,
    pinned_sha256: str | None,
    config_accept_band: float | None = None,
) -> dict:
    """The WHOLE TC-FA-5 verdict rule over a pack. ``config_accept_band`` = the km.config value of
    ``resolution.accept_band`` that the deployed resolver overlays on km.toml (None = not read)."""
    by_class: Counter = Counter()
    gold_diff: Counter = Counter()
    key_collisions: list[str] = []
    same_key_auto: list[str] = []
    auto_accept: list[str] = []
    identical: list[str] = []
    identical_merged: list[str] = []
    twin_via: Counter = Counter()
    key_equal_diff: Counter = Counter()
    recall: dict[str, list[int]] = {}
    max_diff_score: dict[str, float] = {}
    reach = 0
    names: set[str] = set()
    for r in sorted(rows, key=lambda r: r["pair_id"]):
        cls, gold = r["class"], r["gold"]
        a, b = r["a"]["name"], r["b"]["name"]
        names.update((a, b))
        by_class[cls] += 1
        m = measure(a, b)
        if gold == "same":
            n_eq = recall.setdefault(cls, [0, 0])
            n_eq[0] += 1
            n_eq[1] += int(m.key_equal)
            if cls == "translit_twin":
                twin_via[m.via if m.score > 0 else "none"] += 1
            continue
        gold_diff[cls] += 1
        key_equal_diff[cls] += int(m.key_equal)
        if m.key_equal and cls not in SAME_KEY_CLASSES:
            key_collisions.append(r["pair_id"])
        if a == b:
            identical.append(r["pair_id"])
            if m.auto_merge:
                identical_merged.append(r["pair_id"])
            continue
        max_diff_score[cls] = max(max_diff_score.get(cls, 0.0), round(m.score, 4))
        if m.score >= accept_band:
            reach += 1
        if m.auto_merge:
            auto_accept.append(r["pair_id"])
            if m.key_equal:
                same_key_auto.append(r["pair_id"])
    lo, hi = NEIGHBOURHOOD_LETTERS
    neighbourhood = [n for n in sorted(names) if len(n.split()) == 1 and lo <= _letters(n) <= hi]
    nb_variants = 0
    nb_hits: list[str] = []
    nb_max = 0.0
    for n in neighbourhood:
        for v in harakat_variants(n):
            nb_variants += 1
            m = measure(n, v)
            nb_max = max(nb_max, m.score)
            if m.auto_merge:
                nb_hits.append(hashlib.sha256(n.encode()).hexdigest()[:12])
    fold_n = sum(recall.get(c, [0, 0])[0] for c in FOLD_CLASSES)
    fold_eq = sum(recall.get(c, [0, 0])[1] for c in FOLD_CLASSES)
    fold_recall = round(fold_eq / fold_n, 4) if fold_n else 0.0
    n_same_key = gold_diff.get("same_key_trap", 0)
    shortfall: dict[str, Any] = dict(validity.get("stratum_shortfall") or {})
    out: dict[str, Any] = {
        "rule_id": RULE_ID,
        "accept_band": accept_band,
        "pack_sha256": pack_sha256,
        "pairs": len(rows),
        "by_class": dict(sorted(by_class.items())),
        "gold_different_by_class": dict(sorted(gold_diff.items())),
        "bars": {
            "i_a_key_collisions": {
                "count": len(key_collisions),
                "pair_ids": sorted(key_collisions),
            },
            "i_b_same_key_auto_accept": {
                "count": len(same_key_auto),
                "pair_ids": sorted(same_key_auto),
            },
            "i_c_auto_accept": {"count": len(auto_accept), "pair_ids": sorted(auto_accept)},
            "i_d_harakat_neighbourhood": {
                "names": len(neighbourhood),
                "variants": nb_variants,
                "count": len(nb_hits),
                "max_score": round(nb_max, 4),
                "name_sha12": sorted(set(nb_hits)),
            },
            "ii_fold_recall": {
                "n": fold_n,
                "equal": fold_eq,
                "recall": fold_recall,
                "bar": FOLD_BAR,
                "ok": fold_n >= FOLD_MIN_N and fold_recall >= FOLD_BAR,
            },
        },
        "excluded": {
            "identical_surface_gold_different": sorted(identical),
            # REPORT-ONLY: what this arm does with the excluded pair(s). The session-141b bar text required every
            # same-key pair to be routed and none auto-merged; this rule excludes the identical-surface homonym.
            "identical_surface_auto_merged": {
                "count": len(identical_merged),
                "pair_ids": sorted(identical_merged),
            },
        },
        "accept_band_sources": {"km_toml": accept_band, "km_config": config_accept_band},
        "report_only": {
            "same_key_trap": {
                "gold_different": n_same_key,
                "quota": SAME_KEY_QUOTA,
                "under_quota": n_same_key < SAME_KEY_QUOTA,
            },
            "key_equal_gold_different_by_class": dict(sorted(key_equal_diff.items())),
            "reach_accept_band_gold_different": {
                "count": reach,
                "vetoed": reach - len(auto_accept),
            },
            "max_candidate_score_gold_different_by_class": dict(sorted(max_diff_score.items())),
            "recall": {
                c: {"n": recall.get(c, [0, 0])[0], "equal": recall.get(c, [0, 0])[1]}
                for c in (*FOLD_CLASSES, *REPORT_RECALL_CLASSES)
            },
            # the mention strata under their minimum (the kit's names-mentions-draft.json); a PASS line names them
            "stratum_shortfall": shortfall,
            "translit_twin_alias_arm": {
                "n": sum(twin_via.values()),
                "retrieved": sum(v for k, v in twin_via.items() if k != "none"),
                "by_via": dict(sorted(twin_via.items())),
            },
            "appended_letter_channel": appended_letter_channel(
                names, measure, accept_band=accept_band
            ),
        },
    }
    problem = _validity_problem(validity, pack_sha256, pinned_sha256)
    if problem is None and fold_n < FOLD_MIN_N:
        problem = f"bar (ii) has {fold_n} gold-same fold pairs, fewer than {FOLD_MIN_N}"
    if (
        problem is None
        and config_accept_band is not None
        and abs(config_accept_band - accept_band) > 1e-9
    ):
        problem = (
            f"km.config resolution.accept_band {config_accept_band} differs from km.toml's {accept_band}: the "
            "deployed resolver runs the km.config value"
        )
    if problem is not None:
        out.update(verdict="NO READING", reason=problem)
        return out
    failed = []
    if key_collisions:
        failed.append(f"(i)(a) {len(key_collisions)} key collision(s) on gold-different pairs")
    if auto_accept:
        failed.append(
            f"(i)(c) {len(auto_accept)} gold-different pair(s) auto-merged ((i)(b): {len(same_key_auto)})"
        )
    if nb_hits:
        failed.append(f"(i)(d) {len(nb_hits)} single-harakat variant(s) auto-merged")
    if not out["bars"]["ii_fold_recall"]["ok"]:
        failed.append(f"(ii) fold recall {fold_recall} below {FOLD_BAR}")
    if failed:
        out.update(verdict="FAIL", reason="; ".join(failed))
    else:
        note = (
            f"; same_key_trap {n_same_key} of {SAME_KEY_QUOTA} (under quota)"
            if n_same_key < SAME_KEY_QUOTA
            else ""
        )
        for stratum, rec in sorted(shortfall.items()):
            note += (
                f"; {stratum} names under minimum ({rec['allocated']}, minimum {rec['minimum']})"
            )
        out.update(
            verdict="PASS",
            reason=f"0 false merges on {sum(gold_diff.values())} gold-different pairs; fold recall {fold_recall} "
            f"on {fold_n}{note}",
        )
    return out


# ------------------------------------------------------------------------------------------------- inputs


def read_pack(path: Path) -> tuple[list[dict], str]:
    raw = path.read_bytes()
    rows = [json.loads(ln) for ln in raw.decode("utf-8").splitlines() if ln.strip()]
    return rows, hashlib.sha256(raw).hexdigest()


def read_validity(counts_dir: Path) -> dict[str, Any]:
    """Bar (iii)'s figures from the kit's committed counts (names-final.json and every names-L*.json)."""
    final = json.loads((counts_dir / "names-final.json").read_text("utf-8"))
    canaries = {}
    for p in sorted(counts_dir.glob("names-L*.json")):
        c = json.loads(p.read_text("utf-8"))
        canaries[c["wave"]] = (int(c["canary_caught"]), int(c["canary_total"]))
    mentions = counts_dir / "names-mentions-draft.json"
    shortfall = (
        json.loads(mentions.read_text("utf-8")).get("stratum_shortfall", {})
        if mentions.is_file()
        else {}
    )
    return {
        "stratum_shortfall": shortfall,
        "pack_pairs": final["pack_pairs"],
        "raw_pairwise_agreement_all_labelled": final["raw_pairwise_agreement_all_labelled"],
        "fleiss_kappa_all_labelled": final["fleiss_kappa_all_labelled"],
        "canaries": canaries,
        "pack_sha256_of_record": final["pack_sha256"],
    }


def live_accept_band(toml_path: Path) -> float:
    return float(tomllib.loads(toml_path.read_text("utf-8"))["resolution"]["accept_band"])


_VOWEL_LETTERS = frozenset("اآوی")

#: The reference arms. ``deployed-key`` is the deployed key FUNCTION through the reference measure; the others are the
#: card's known-bad keys (each wrong in ONE named way, synthesized in the instrument's own output — the key).
REFERENCE_KEYS: dict[str, Callable[[str], str]] = {
    "deployed-key": fa_key,
    # known-bad, false-merge side: the long-vowel letters alef, alef-madda, vav and Persian yeh deleted
    "skeleton": lambda s: "".join(c for c in fa_key(s) if c not in _VOWEL_LETTERS),
    # known-bad, false-merge side: alef maksura folded to yeh (the member F0 excludes until measured)
    "maksura-fold": lambda s: fa_key(s.replace("ى", "ی")),
    # known-bad, recall side: ZWNJ deleted but yeh / kaf NOT folded
    "no-yeh-kaf": lambda s: fa_fold.fold_view(
        s.replace("ي", "").replace("ك", ""), fa_fold.DELTA_KEY
    )[0],
    # known-bad, recall side (milder): kaf folded, yeh not
    "no-yeh": lambda s: fa_fold.fold_view(s.replace("ي", ""), fa_fold.DELTA_KEY)[0],
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--counts-dir", type=Path, required=True)
    ap.add_argument("--arm", required=True, help="deployed | reference:<key name>")
    ap.add_argument("--toml", type=Path, default=Path("km.toml"))
    ap.add_argument("--pinned-sha256", default=None)
    ap.add_argument(
        "--km-config-band", type=Path, default=None, help="accept_band_read.py's output"
    )
    ap.add_argument(
        "--out", type=Path, required=True, help="full record WITH pair ids: under local-only/"
    )
    ap.add_argument("--counts-out", type=Path, default=None, help="tracked copy: counts, no id")
    a = ap.parse_args(argv)
    if "local-only" not in a.out.resolve().parts:
        raise SystemExit(
            f"--out {a.out}: the full record carries pair ids and must sit under a local-only directory"
        )
    rows, sha = read_pack(a.pack)
    validity = read_validity(a.counts_dir)
    band = live_accept_band(a.toml)
    pinned = a.pinned_sha256 or validity["pack_sha256_of_record"]
    config_band: float | None = None
    config_from: str | None = None
    if a.km_config_band is not None:
        rec = json.loads(a.km_config_band.read_text("utf-8"))
        config_from = str(rec["database"])
        # no admin-editable row = km.toml governs (km.common.config.effective_config)
        config_band = band if rec["governs"] == "km.toml" else float(rec["value"])
    if a.arm == "deployed":
        if config_from != "km":
            raise SystemExit(
                "the reading of record needs --km-config-band read from PRODUCTION km (one row, read-only: "
                f"accept_band_read.py); got {config_from or 'none'!r}"
            )
        engine, db = lane_engine()
        cfg = tomllib.loads(a.toml.read_text("utf-8"))
        measure: Measure = DeployedMeasure(engine, cfg)
        where = f"deployed (lane database {db})"
    else:
        kind, _, key = a.arm.partition(":")
        if kind != "reference" or key not in REFERENCE_KEYS:
            raise SystemExit(
                f"--arm {a.arm!r}: want deployed or reference:<{'|'.join(REFERENCE_KEYS)}>"
            )
        measure = reference_measure(REFERENCE_KEYS[key], band)
        where = f"reference:{key}"
    out = score_pack(
        rows,
        measure,
        accept_band=band,
        validity=validity,
        pack_sha256=sha,
        pinned_sha256=pinned,
        config_accept_band=config_band,
    )
    out["arm"] = where
    out["km_config_read_from"] = config_from
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(
        json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    if a.counts_out is not None:
        a.counts_out.parent.mkdir(parents=True, exist_ok=True)
        a.counts_out.write_text(
            json.dumps(counts_only(out), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    print(f"TC-FA-5 VERDICT {out['verdict']} arm={where}: {out['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
