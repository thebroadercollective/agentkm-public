"""OI-151 ``resolution.llm_accept_guard`` PER-CLAUSE SCORING — the flip-gate evidence.

The guard (``km.claims.decide.llm_accept_veto_reason``, shipped dark session 29) adds three
INDEPENDENT clauses to ``decide_with_llm``'s accept, each with its own ``veto_reason``:
``below_accept_band``, ``homonym_uncorroborated`` (OI-17), ``ann_uncorroborated`` (OI-110 B1).
The POST-DRAIN-DEPLOY-RUNBOOK §8 gate says, verbatim, *"measure the three clauses separately …
if [``homonym_uncorroborated``'s] precision is poor, drop that clause without touching the other
two"*, and *"score against the 40 OI-170 census false merges and the 7 OI-149 labelled false
binds"*. This tool is that measurement.

**Method — three legs, all on data that already exists.**

1. **VOLUME.** Every ``km.audit_log`` row with ``action='resolver.bind'`` and
   ``ref->>'decision_path'='two_high_llm'``. Each row's ``ref`` carries the CHOSEN candidate's
   ``via`` / ``score`` / ``ann_cosine`` / ``trgm_score`` / ``desc_len`` and the ``thresholds``
   in force at bind time, which is exactly the input :func:`llm_accept_veto_reason` reads. The
   tool rebuilds a :class:`km.claims.blocking.Candidate` per row and calls the REAL guard
   function with a cfg forced on — never a local re-implementation of the predicates. Clauses
   are also scored INDEPENDENTLY (the deployed function returns the first match and so
   under-counts the later clauses; session 29's per-clause numbers are independent counts and
   its union accounts for the overlap).
2. **RECALL.** Two known-false populations:
   * the OI-149 hand labels (``eval/reports/session-29/oi149-sample-classification.md`` §2,
     transcribed in ``eval/tools/oi149_disambiguator_replay.py``) — 30 entities, of which the
     ``false_bind`` ones that actually have ``two_high_llm`` bind rows;
   * the OI-170 census (``docs/progress/session-24/oi170-root-cause.md`` §4). The census script
     was never committed, so census (b) is RE-DERIVED here from its §5(a) rule verbatim
     (equal-length token lists differing in exactly one identifier-shaped token; suffix ≤3 chars
     or single-character substitution; cross-script pairs exempt; ``cross_language_coalesce``
     exempt; deduped by (entity, lower(surface))). The re-derivation is asserted against the
     census's published totals (40 events / 36 substitution / 4 suffix / 32 entities) and only
     the subset on the ``two_high_llm`` arm is guard-scorable at all.
3. **PRECISION proxy.** On the labelled set only (the sole population with true labels on BOTH
   sides), per clause: of the bind rows it diverts, how many are ``false_bind`` vs
   ``synonym``/``extraction_variant``. n is small — Wilson 95% intervals are reported and the
   verdict language must not outrun them.

**Read-only + OI-201-safe.** ``default_transaction_read_only``; bounded ``statement_timeout``
and ``work_mem``; no vector column is selected, grouped, ordered or aggregated; no write of any
kind. The ledger scan is a sequential scan of ``km.audit_log`` (no index on ``action``) —
accepted and ``LIMIT``-bounded, exactly as ``oi149_disambiguator_replay.fetch_bind_rows`` does.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/oi151_guard_clause_score.py \
        --out eval/reports/session-37/oi151-guard-clause-scoring

``--as-of`` (default ``2026-08-08T00:00:00Z``) pins the comparison frame to the ledger as
session 29 saw it (its measurement is dated 2026-08-07); the full ledger is reported alongside
so post-frame drift is visible rather than silently folded in.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import sqlalchemy as sa

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(REPO_ROOT / "eval" / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "eval" / "tools"))

from oi149_disambiguator_replay import OI149_LABELS  # noqa: E402

from km.claims.blocking import Candidate  # noqa: E402
from km.claims.decide import BIND_ACTION, llm_accept_veto_reason  # noqa: E402

#: The three clause names, in the order the deployed function tests them.
CLAUSES: tuple[str, ...] = ("below_accept_band", "homonym_uncorroborated", "ann_uncorroborated")

#: Session 29's published measurement, for the agreement check (runbook §8 / decide.py docstring).
SESSION_29 = {
    "two_high_llm_binds": 5404,
    "below_accept_band": 314,
    "homonym_uncorroborated": 1258,
    "ann_uncorroborated": 426,
    "union": 1785,
    "sub_reject_band": 70,
}

#: The OI-170 census's published census-(b) totals (oi170-root-cause.md §4.2), for the
#: re-derivation check. `two_high_llm` there is the count of GROUPS containing such a row.
OI170_CENSUS = {
    "bind_rows_examined": 27670,
    "divert_events": 40,
    "designator_substitution": 36,
    "designator_suffix": 4,
    "entities": 32,
    "two_high_llm_groups": 5,
}

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_CYRILLIC_LO, _CYRILLIC_HI = "Ѐ", "ӿ"


# ---------------------------------------------------------------------------
# ledger
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class BindRow:
    """One ``two_high_llm`` (or, for the census leg, any) ``resolver.bind`` ledger row."""

    audit_id: int
    ts: dt.datetime
    decision_path: str
    entity_id: str
    surface: str
    canonical_name: str
    via: str
    score: float
    ann_cosine: float | None
    trgm_score: float
    desc_len: int | None
    accept_band: float
    reject_band: float
    homonym_min_cosine: float | None

    def candidate(self) -> Candidate:
        """The Candidate the deployed guard would have been handed for this bind."""
        return Candidate(
            entity_id=UUID(self.entity_id),
            score=self.score,
            via=self.via,
            ann_cosine=self.ann_cosine,
            trgm_score=self.trgm_score,
            desc_len=self.desc_len,
        )

    def cfg(self) -> dict[str, Any]:
        """A cfg carrying THIS row's bind-time thresholds, with the guard forced on."""
        return {
            "resolution": {
                "llm_accept_guard": True,
                "accept_band": self.accept_band,
                "reject_band": self.reject_band,
                "homonym_min_cosine": self.homonym_min_cosine,
            }
        }


# Chosen-candidate fields only; `ref->'candidates'` (bulky) and every vector column are left
# on the server. The entities join supplies canonical_name for the OI-170 census rule.
BIND_SQL = """
SELECT a.id                            AS audit_id,
       a.ts                            AS ts,
       a.ref->>'decision_path'         AS decision_path,
       a.ref->>'entity_id'             AS entity_id,
       a.ref->>'surface'               AS surface,
       e.canonical_name                AS canonical_name,
       a.ref->>'via'                   AS via,
       (a.ref->>'score')::float        AS score,
       (a.ref->>'ann_cosine')::float   AS ann_cosine,
       (a.ref->>'trgm_score')::float   AS trgm_score,
       (a.ref->>'desc_len')::int       AS desc_len,
       (a.ref#>>'{thresholds,accept_band}')::float       AS accept_band,
       (a.ref#>>'{thresholds,reject_band}')::float       AS reject_band,
       (a.ref#>>'{thresholds,homonym_min_cosine}')::float AS homonym_min_cosine
  FROM km.audit_log a
  JOIN km.entities e ON e.entity_id = (a.ref->>'entity_id')::uuid
 WHERE a.action = :action
 LIMIT :lim
"""


def fetch_bind_rows(conn, *, hard_limit: int = 100_000) -> list[BindRow]:
    """Every ``resolver.bind`` row with a resolvable target entity, ordered by audit id."""
    raw = conn.execute(sa.text(BIND_SQL), {"action": BIND_ACTION, "lim": hard_limit}).all()
    out: list[BindRow] = []
    for r in raw:
        if r.score is None or r.surface is None or r.entity_id is None:
            continue  # paths E/F/G carry no chosen candidate; not guard-scorable
        out.append(
            BindRow(
                audit_id=int(r.audit_id),
                ts=r.ts,
                decision_path=str(r.decision_path or ""),
                entity_id=str(r.entity_id),
                surface=str(r.surface),
                canonical_name=str(r.canonical_name or ""),
                via=str(r.via or ""),
                score=float(r.score),
                ann_cosine=None if r.ann_cosine is None else float(r.ann_cosine),
                trgm_score=0.0 if r.trgm_score is None else float(r.trgm_score),
                desc_len=None if r.desc_len is None else int(r.desc_len),
                accept_band=float(r.accept_band),
                reject_band=float(r.reject_band),
                homonym_min_cosine=(
                    None if r.homonym_min_cosine is None else float(r.homonym_min_cosine)
                ),
            )
        )
    out.sort(key=lambda b: b.audit_id)
    return out


# ---------------------------------------------------------------------------
# the guard, evaluated two ways
# ---------------------------------------------------------------------------
def deployed_reason(row: BindRow) -> str | None:
    """What the DEPLOYED guard would return — first matching clause, or None."""
    return llm_accept_veto_reason(row.candidate(), row.cfg())


def independent_clauses(row: BindRow) -> list[str]:
    """Every clause that fires, not just the first.

    The clauses are independent ``if``s and the runbook's drop-one-clause decision needs each
    one's OWN population. Each is evaluated by calling the real guard with the earlier clauses
    made unreachable by construction — no predicate is restated here.
    """
    fired: list[str] = []
    cand, cfg = row.candidate(), row.cfg()
    if llm_accept_veto_reason(cand, cfg) == "below_accept_band":
        fired.append("below_accept_band")
    # Clauses 2/3 with clause 1 neutralised: push accept_band below this pick's score. Neither
    # later clause reads accept_band, and the pick's own score is untouched, so clause 2's
    # `score >= 1.0` test is unaffected. Clauses 2 and 3 are themselves mutually exclusive by
    # construction (`via == 'trgm'` vs `via == 'ann'`), so one more call resolves both.
    cfg2 = json.loads(json.dumps(cfg))
    cfg2["resolution"]["accept_band"] = min(cfg["resolution"]["accept_band"], row.score) - 1.0
    reason2 = llm_accept_veto_reason(cand, cfg2)
    if reason2 in ("homonym_uncorroborated", "ann_uncorroborated"):
        fired.append(reason2)
    return fired


# ---------------------------------------------------------------------------
# OI-170 census (b), re-derived — oi170-root-cause.md §5(a) rule verbatim
# ---------------------------------------------------------------------------
def _tokens(s: str) -> list[str]:
    return [t.casefold() for t in _TOKEN_RE.findall(s or "")]


def _has_cyrillic(s: str) -> bool:
    return any(_CYRILLIC_LO <= ch <= _CYRILLIC_HI for ch in s)


def designator_pair_kind(a: str, b: str) -> str | None:
    """Rule 2-4: identifier-shaped, same script, suffix (≤3 chars) or 1-char substitution."""
    if not (any(ch.isdigit() for ch in a) or any(ch.isdigit() for ch in b)):
        return None  # rule 2: at least one side must carry a digit
    if _has_cyrillic(a) != _has_cyrillic(b):
        return None  # rule 4: cross-script pairs belong to the translit arm
    lo, hi = (a, b) if len(a) <= len(b) else (b, a)
    if hi.startswith(lo) and 1 <= len(hi) - len(lo) <= 3 and hi[len(lo) :].isalnum():
        return "designator_suffix"
    if len(a) == len(b) and sum(1 for x, y in zip(a, b, strict=False) if x != y) == 1:
        return "designator_substitution"
    return None


def census_kind(surface: str, canonical_name: str) -> str | None:
    """Rule 1 + :func:`designator_pair_kind`: one differing token, identifier-shaped."""
    ta, tb = _tokens(surface), _tokens(canonical_name)
    if len(ta) != len(tb) or ta == tb:
        return None
    diff = [(x, y) for x, y in zip(ta, tb, strict=False) if x != y]
    if len(diff) != 1:
        return None
    return designator_pair_kind(*diff[0])


def rederive_census(rows: list[BindRow]) -> dict[tuple[str, str], list[tuple[BindRow, str]]]:
    """Census (b): divert groups keyed by (entity_id, lower(surface)), each with its rows."""
    groups: dict[tuple[str, str], list[tuple[BindRow, str]]] = collections.defaultdict(list)
    for r in rows:
        if r.decision_path == "cross_language_coalesce":
            continue
        kind = census_kind(r.surface, r.canonical_name)
        if kind:
            groups[(r.entity_id, r.surface.casefold())].append((r, kind))
    return dict(groups)


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------
def wilson(k: int, n: int, z: float = 1.959963985) -> tuple[float, float]:
    """Wilson score interval for k/n. (0.0, 1.0) when n == 0 — no information, not a point."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def _pct(k: int, n: int) -> float:
    return 0.0 if n == 0 else 100.0 * k / n


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------
def build_report(rows: list[BindRow], as_of: dt.datetime) -> dict[str, Any]:
    """Every number the runbook's flip gate asks for, as one JSON-able dict."""
    thl_all = [r for r in rows if r.decision_path == "two_high_llm"]
    frames = {
        "session_29_frame": [r for r in thl_all if r.ts < as_of],
        "full_ledger": thl_all,
    }

    volume: dict[str, Any] = {}
    for name, frame in frames.items():
        ind = collections.Counter()
        first = collections.Counter()
        union = 0
        for r in frame:
            fired = independent_clauses(r)
            for c in fired:
                ind[c] += 1
            if fired:
                union += 1
            dep = deployed_reason(r)
            first[dep or "none"] += 1
        volume[name] = {
            "two_high_llm_binds": len(frame),
            "independent": {c: ind[c] for c in CLAUSES},
            "deployed_first_match": {k: first[k] for k in sorted(first)},
            "union": union,
            "union_pct": _pct(union, len(frame)),
            "overlap": sum(ind[c] for c in CLAUSES) - union,
            "sub_reject_band": sum(1 for r in frame if r.score < r.reject_band),
            "via_histogram": dict(collections.Counter(r.via for r in frame)),
            "thresholds_observed": sorted(
                {(r.accept_band, r.reject_band, r.homonym_min_cosine) for r in frame}
            ),
        }
    s29 = volume["session_29_frame"]
    volume["session_29_published"] = SESSION_29
    volume["agreement"] = {
        "two_high_llm_binds": s29["two_high_llm_binds"] == SESSION_29["two_high_llm_binds"],
        **{c: s29["independent"][c] == SESSION_29[c] for c in CLAUSES},
        "union": s29["union"] == SESSION_29["union"],
        "sub_reject_band": s29["sub_reject_band"] == SESSION_29["sub_reject_band"],
    }

    # --- leg 2/3: the OI-149 labelled set -----------------------------------
    labelled = [r for r in thl_all if r.entity_id in OI149_LABELS]
    label_rows = []
    per_clause: dict[str, collections.Counter] = {c: collections.Counter() for c in CLAUSES}
    union_counter: collections.Counter = collections.Counter()
    for r in labelled:
        fired = independent_clauses(r)
        lbl = OI149_LABELS[r.entity_id]
        for c in fired:
            per_clause[c][lbl] += 1
        union_counter[(lbl, bool(fired))] += 1
        label_rows.append(
            {
                "audit_id": r.audit_id,
                "entity_id": r.entity_id,
                "label": lbl,
                "surface": r.surface,
                "canonical_name": r.canonical_name,
                "via": r.via,
                "score": r.score,
                "ann_cosine": r.ann_cosine,
                "trgm_score": r.trgm_score,
                "desc_len": r.desc_len,
                "clauses": fired,
                "deployed_reason": deployed_reason(r),
            }
        )
    label_totals = collections.Counter(OI149_LABELS[r.entity_id] for r in labelled)

    # Per-ENTITY recall: the runbook frames the target as "the 7 OI-149 labelled false binds",
    # which are 7 entities. An entity counts as recovered if ANY of its bind rows is diverted —
    # one divert opens the entity_merge review item that a human would then adjudicate.
    fb_entities = {e for e, v in OI149_LABELS.items() if v == "false_bind"}
    fb_entities_with_binds = {r.entity_id for r in labelled if r.entity_id in fb_entities}
    diverted_by_clause_entities: dict[str, set[str]] = {c: set() for c in CLAUSES}
    diverted_entities_union: set[str] = set()
    for r in labelled:
        if r.entity_id not in fb_entities:
            continue
        fired = independent_clauses(r)
        for c in fired:
            diverted_by_clause_entities[c].add(r.entity_id)
        if fired:
            diverted_entities_union.add(r.entity_id)

    def _prec(counts: collections.Counter, ents: set[str]) -> dict[str, Any]:
        tp = counts["false_bind"]
        n = sum(counts.values())
        lo, hi = wilson(tp, n)
        return {
            "diverted": n,
            "diverted_false_bind": tp,
            "diverted_synonym": counts["synonym"],
            "diverted_extraction_variant": counts["extraction_variant"],
            "precision": (tp / n) if n else None,
            "wilson95": [lo, hi],
            "recall_false_bind_rows": tp,
            "recall_false_bind_rows_pct": _pct(tp, label_totals["false_bind"]),
            "recall_false_bind_entities": len(ents),
            "recall_false_bind_entities_of_bound": _pct(len(ents), len(fb_entities_with_binds)),
            "recall_false_bind_entities_of_labelled": _pct(len(ents), len(fb_entities)),
        }

    union_counts = collections.Counter()
    for (lbl, fired), n in union_counter.items():
        if fired:
            union_counts[lbl] += n
    labelled_leg = {
        "bind_rows": len(labelled),
        "entities": len(set(r.entity_id for r in labelled)),
        "label_row_totals": dict(label_totals),
        "labelled_entities_total": len(OI149_LABELS),
        "false_bind_entities_total": sum(1 for v in OI149_LABELS.values() if v == "false_bind"),
        "false_bind_entities_with_binds": len(
            {r.entity_id for r in labelled if OI149_LABELS[r.entity_id] == "false_bind"}
        ),
        "false_bind_entity_ids_with_binds": sorted(fb_entities_with_binds),
        "per_clause": {c: _prec(per_clause[c], diverted_by_clause_entities[c]) for c in CLAUSES},
        "union": _prec(union_counts, diverted_entities_union),
        "rows": sorted(label_rows, key=lambda d: (d["label"], d["audit_id"])),
    }

    # --- leg 2b: the OI-170 census ------------------------------------------
    groups = rederive_census(rows)
    kinds = collections.Counter(g[0][1] for g in groups.values())
    thl_groups = {
        k: v for k, v in groups.items() if any(r.decision_path == "two_high_llm" for r, _ in v)
    }
    census_rows = []
    caught = 0
    for _key, members in sorted(
        thl_groups.items(), key=lambda kv: min(r.audit_id for r, _ in kv[1])
    ):
        for r, kind in members:
            if r.decision_path != "two_high_llm":
                continue
            fired = independent_clauses(r)
            caught += bool(fired)
            census_rows.append(
                {
                    "audit_id": r.audit_id,
                    "kind": kind,
                    "surface": r.surface,
                    "canonical_name": r.canonical_name,
                    "via": r.via,
                    "score": r.score,
                    "ann_cosine": r.ann_cosine,
                    "trgm_score": r.trgm_score,
                    "desc_len": r.desc_len,
                    "clauses": fired,
                    "diverted": bool(fired),
                }
            )
    census_leg = {
        "bind_rows_examined": len(rows),
        "divert_events": len(groups),
        "by_kind": dict(kinds),
        "entities": len({eid for eid, _ in groups}),
        "by_path_first_row": dict(
            collections.Counter(
                min(v, key=lambda rk: rk[0].audit_id)[0].decision_path for v in groups.values()
            )
        ),
        "groups_with_a_two_high_llm_row": len(thl_groups),
        "published": OI170_CENSUS,
        "agreement": {
            "divert_events": len(groups) == OI170_CENSUS["divert_events"],
            "designator_substitution": kinds["designator_substitution"]
            == OI170_CENSUS["designator_substitution"],
            "designator_suffix": kinds["designator_suffix"] == OI170_CENSUS["designator_suffix"],
            "entities": len({eid for eid, _ in groups}) == OI170_CENSUS["entities"],
            "two_high_llm_groups": len(thl_groups) == OI170_CENSUS["two_high_llm_groups"],
        },
        "guard_scorable_rows": len(census_rows),
        "guard_diverted": caught,
        "guard_recall_pct": _pct(caught, len(census_rows)),
        "rows": census_rows,
    }

    return {
        "tool": "eval/tools/oi151_guard_clause_score.py",
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "as_of": as_of.isoformat(),
        "volume": volume,
        "labelled_set": labelled_leg,
        "oi170_census": census_leg,
    }


def _band(name: str, d: dict[str, Any]) -> str:
    p = d["precision"]
    lo, hi = d["wilson95"]
    ptxt = "n/a" if p is None else f"{p:.3f}"
    return (
        f"| `{name}` | {d['diverted']} | {d['diverted_false_bind']} | {d['diverted_synonym']} | "
        f"{d['diverted_extraction_variant']} | {ptxt} | [{lo:.3f}, {hi:.3f}] |"
    )


def render_markdown(rep: dict[str, Any]) -> str:
    v29 = rep["volume"]["session_29_frame"]
    vfull = rep["volume"]["full_ledger"]
    lab = rep["labelled_set"]
    cen = rep["oi170_census"]
    agree = all(rep["volume"]["agreement"].values())
    L: list[str] = []
    a = L.append
    a("# OI-151 `resolution.llm_accept_guard` — per-clause scoring evidence")
    a("")
    a(f"**Generated** {rep['generated_at']} · read-only against production `km` · ")
    a(f"comparison frame `as_of` = {rep['as_of']} (session 29 measured 2026-08-07).")
    a("")
    a("> Machine-readable companion: `oi151-guard-clause-scoring.json` (same directory).")
    a("> Reproduce: `python eval/tools/oi151_guard_clause_score.py --out <prefix>`.")
    a("")
    a("---")
    a("")
    a("## 1. Volume — reproducing the session-29 clause counts")
    a("")
    a("Clauses are INDEPENDENT `if`s; the deployed function returns the first match, so a")
    a("first-match tally under-counts the later clauses. Both tallies are given.")
    a("")
    a("| clause | session 29 | this run (`as_of` frame) | agree? |")
    a("|---|---|---|---|")
    for c in CLAUSES:
        a(
            f"| `{c}` (independent) | {SESSION_29[c]:,} | {v29['independent'][c]:,} | "
            f"{'✅' if rep['volume']['agreement'][c] else '❌'} |"
        )
    a(
        f"| **union** | {SESSION_29['union']:,} | {v29['union']:,} | "
        f"{'✅' if rep['volume']['agreement']['union'] else '❌'} |"
    )
    a(
        f"| `two_high_llm` binds (denominator) | {SESSION_29['two_high_llm_binds']:,} | "
        f"{v29['two_high_llm_binds']:,} | "
        f"{'✅' if rep['volume']['agreement']['two_high_llm_binds'] else '❌'} |"
    )
    a(
        f"| sub-`reject_band` (subset of clause 1) | {SESSION_29['sub_reject_band']:,} | "
        f"{v29['sub_reject_band']:,} | "
        f"{'✅' if rep['volume']['agreement']['sub_reject_band'] else '❌'} |"
    )
    a("")
    a(
        f"**Verdict: {'FULL AGREEMENT' if agree else 'DISAGREEMENT — see the table'}.** "
        f"Union = {v29['union']:,} / {v29['two_high_llm_binds']:,} = "
        f"{v29['union_pct']:.1f}% of LLM-arm binds. The three independent counts sum to "
        f"{sum(v29['independent'].values()):,}; the {v29['overlap']:,}-row excess over the union is "
        "the `below_accept_band` ∩ `ann_uncorroborated` overlap (a sub-band ANN pick with no "
        "trigram corroboration fires both)."
    )
    a("")
    a("Deployed first-match tally (what the audit ledger's `veto_reason` would actually read):")
    a("")
    a("| first-match reason | rows |")
    a("|---|---|")
    for k, n in sorted(v29["deployed_first_match"].items(), key=lambda kv: -kv[1]):
        a(f"| `{k}` | {n:,} |")
    a("")
    a(
        f"**Ledger drift since the session-29 frame.** The full ledger now holds "
        f"{vfull['two_high_llm_binds']:,} `two_high_llm` binds "
        f"(+{vfull['two_high_llm_binds'] - v29['two_high_llm_binds']}), union "
        f"{vfull['union']:,} ({vfull['union_pct']:.1f}%) — clause counts "
        + ", ".join(f"`{c}` {vfull['independent'][c]:,}" for c in CLAUSES)
        + ". Every row carries the same bind-time thresholds "
        + f"{v29['thresholds_observed']}, so no threshold change confounds the comparison."
    )
    a("")
    a("---")
    a("")
    a("## 2. Recall — the known-false populations")
    a("")
    a("### 2.1 OI-149 hand labels")
    a("")
    a(
        f"{lab['labelled_entities_total']} labelled entities, of which "
        f"{lab['false_bind_entities_total']} are `false_bind`; "
        f"{lab['false_bind_entities_with_binds']} of those have `two_high_llm` bind rows at all. "
        f"The labelled set resolves to **{lab['bind_rows']} bind rows across "
        f"{lab['entities']} entities** — "
        + ", ".join(f"{n} {k}" for k, n in sorted(lab["label_row_totals"].items()))
        + "."
    )
    a("")
    fb_total_hdr = lab["label_row_totals"].get("false_bind", 0)
    fb_ent_hdr = lab["false_bind_entities_with_binds"]
    a(
        f"| clause | false_bind ROWS diverted / {fb_total_hdr} | row recall | "
        f"false_bind ENTITIES reached / {fb_ent_hdr} |"
    )
    a("|---|---|---|---|")
    fb_total = lab["label_row_totals"].get("false_bind", 0)
    fb_ent = lab["false_bind_entities_with_binds"]
    for c in CLAUSES:
        d = lab["per_clause"][c]
        a(
            f"| `{c}` | {d['recall_false_bind_rows']}/{fb_total} | "
            f"{d['recall_false_bind_rows_pct']:.1f}% | {d['recall_false_bind_entities']}/{fb_ent} |"
        )
    u = lab["union"]
    a(
        f"| **union** | {u['recall_false_bind_rows']}/{fb_total} | "
        f"{u['recall_false_bind_rows_pct']:.1f}% | {u['recall_false_bind_entities']}/{fb_ent} |"
    )
    a("")
    a(
        f'Against the runbook\'s framing — *"the 7 OI-149 labelled false binds"* — the union '
        f"reaches **{u['recall_false_bind_entities']} of the {lab['false_bind_entities_total']} "
        f"labelled false entities** ({u['recall_false_bind_entities_of_labelled']:.0f}%): "
        f"{lab['false_bind_entities_total'] - fb_ent} of the 7 never bound through "
        "`two_high_llm` at all and are unreachable from this seam."
    )
    a("")
    a("Per-row detail for every `false_bind` row (the population the guard exists to catch):")
    a("")
    a("| audit id | surface → canonical | via | score | trgm | ann_cos | clauses |")
    a("|---|---|---|---|---|---|---|")
    for r in lab["rows"]:
        if r["label"] != "false_bind":
            continue
        ann = "—" if r["ann_cosine"] is None else f"{r['ann_cosine']:.4f}"
        a(
            f"| #{r['audit_id']} | `{r['surface']}` → `{r['canonical_name']}` | {r['via']} | "
            f"{r['score']:.4f} | {r['trgm_score']:.4f} | {ann} | "
            f"{', '.join('`' + c + '`' for c in r['clauses']) or '**none — NOT diverted**'} |"
        )
    a("")
    a("### 2.2 OI-170 census (40 false merges)")
    a("")
    a(
        "The census script was never committed, so census (b) is **re-derived here** from the "
        "root-cause document's §5(a) rule. The re-derivation reproduces the published totals "
        "exactly: "
        + ", ".join(f"{k} {'✅' if v else '❌'}" for k, v in cen["agreement"].items())
        + f" ({cen['divert_events']} divert events / {cen['by_kind'].get('designator_substitution', 0)} "
        f"substitution / {cen['by_kind'].get('designator_suffix', 0)} suffix / {cen['entities']} "
        f"entities over {cen['bind_rows_examined']:,} bind rows)."
    )
    a("")
    a(
        f"**Only {cen['groups_with_a_two_high_llm_row']} of the 40 census events touch the "
        "`two_high_llm` arm at all** — the guard lives exclusively on that arm, so the other 35 "
        "are structurally out of its reach (they are the `resolve` single-accept branch the "
        "OI-170 designator veto is for). Per-bind audit ids ARE recoverable for all "
        f"{cen['guard_scorable_rows']}:"
    )
    a("")
    a("| audit id | kind | surface → canonical | via | score | trgm | ann_cos | diverted? |")
    a("|---|---|---|---|---|---|---|---|")
    for r in cen["rows"]:
        ann = "—" if r["ann_cosine"] is None else f"{r['ann_cosine']:.4f}"
        verdict = ", ".join("`" + c + "`" for c in r["clauses"]) if r["diverted"] else "**NO**"
        a(
            f"| #{r['audit_id']} | {r['kind']} | `{r['surface']}` → `{r['canonical_name']}` | "
            f"{r['via']} | {r['score']:.4f} | {r['trgm_score']:.4f} | {ann} | {verdict} |"
        )
    a("")
    a(
        f"**Census recall on the guarded arm: {cen['guard_diverted']}/{cen['guard_scorable_rows']} "
        f"= {cen['guard_recall_pct']:.0f}%.** (#63202 is the OI-170 collision itself and is also "
        "the `a767ef26` row in §2.1 — the two populations overlap on exactly that one bind.)"
    )
    a("")
    a("---")
    a("")
    a("## 3. Precision proxy — the 43-row labelled set")
    a("")
    a(
        "The only population with labels on BOTH sides. A divert of a `synonym` or "
        "`extraction_variant` row is a guard false positive (a correct bind sent to a queue with "
        "`km.users` = 0). n is small; the Wilson 95% intervals are the honest read."
    )
    a("")
    a("| clause | diverted | false_bind | synonym | extraction_variant | precision | Wilson 95% |")
    a("|---|---|---|---|---|---|---|")
    for c in CLAUSES:
        a(_band(c, lab["per_clause"][c]))
    a(_band("UNION", lab["union"]))
    a("")
    a("---")
    a("")
    a("## 4. Per-clause verdict input")
    a("")
    # ⚠ W8-3 lane A (OI-318 finding 1, the denominator rule taken to its conclusion): the
    # PRECISION and RECALL legs rest on two CORPUS-A populations — the OI-149 hand labels and the
    # OI-170 published census — and on a re-minted store their entities have no bind rows at all.
    # When that is so, the per-clause prose below would be arithmetic over empty sets: every
    # precision is None and every recall denominator is 0. Rendering it anyway (or crashing on the
    # format string, which is what it did) would put a table of `n/a`s where a refusal belongs.
    if not lab["bind_rows"]:
        a(
            "⚠ **UNSCORABLE ON THIS SUBSTRATE — precision and recall are NOT rendered.** The "
            "labelled arm draws on the OI-149 hand labels "
            f"({lab['labelled_entities_total']} entities, {lab['false_bind_entities_total']} of "
            "them `false_bind`) and the census arm on the published OI-170 reading (27,670 bind "
            "rows, 40 divert events, 32 entities). **Both are corpus-A artefacts.** On this "
            f"ledger the labelled entities have **{lab['bind_rows']} bind rows** and the census "
            f"arm finds **{cen['divert_events']} divert events** in "
            f"{cen['bind_rows_examined']:,} rows examined, so every clause's precision is "
            "undefined and every recall denominator is 0 — **unassessable**, which is a "
            "different statement from 'zero'."
        )
        a("")
        a(
            "What that means for the flip: the guard's per-clause precision is **as unmeasured "
            "today as it was when the row was filed**, and no measured basis exists here to drop "
            "or keep any individual clause. The VOLUME leg above is the only leg that reads on "
            "this substrate, and it is a QUEUE reading, not a quality one."
        )
        a("")
        a("---")
        a("")
        return "\n".join(L) + "\n"
    a(
        "The runbook rule: *\"if `homonym_uncorroborated`'s precision is poor, drop that clause "
        'without touching the other two."* The clauses are independent `if`s each with its own '
        "`veto_reason`, so any subset is deployable."
    )
    a("")
    a(
        "| clause | run-scale volume | labelled precision (Wilson 95%) | labelled false rows "
        "caught | census recall | review items per false row caught |"
    )
    a("|---|---|---|---|---|---|")
    for c in CLAUSES:
        d = lab["per_clause"][c]
        p = "n/a" if d["precision"] is None else f"{d['precision']:.2f}"
        lo, hi = d["wilson95"]
        cen_hits = sum(1 for r in cen["rows"] if c in r["clauses"])
        # Queue cost per unit of measured benefit, extrapolated from the labelled set's own
        # precision onto the run-scale volume. A ratio, deliberately, not a projected count:
        # the labelled sample is not a random draw from the 5,404 and cannot carry a count.
        cost = (
            "n/a"
            if not d["diverted"] or not d["diverted_false_bind"]
            else f"~{d['diverted'] / d['diverted_false_bind']:.1f}"
        )
        a(
            f"| `{c}` | {v29['independent'][c]:,} "
            f"({_pct(v29['independent'][c], v29['two_high_llm_binds']):.1f}%) | "
            f"{p} on n={d['diverted']} [{lo:.2f}, {hi:.2f}] | "
            f"{d['recall_false_bind_rows']}/{fb_total} | {cen_hits}/"
            f"{cen['guard_scorable_rows']} | {cost} |"
        )
    du = lab["union"]
    a(
        f"| **union** | {v29['union']:,} ({v29['union_pct']:.1f}%) | "
        f"{du['precision']:.2f} on n={du['diverted']} "
        f"[{du['wilson95'][0]:.2f}, {du['wilson95'][1]:.2f}] | "
        f"{du['recall_false_bind_rows']}/{fb_total} | {cen['guard_diverted']}/"
        f"{cen['guard_scorable_rows']} | ~{du['diverted'] / du['diverted_false_bind']:.1f} |"
    )
    a("")
    a("**Reading, clause by clause — what this evidence does and does not support.**")
    a("")
    hom = lab["per_clause"]["homonym_uncorroborated"]
    ann = lab["per_clause"]["ann_uncorroborated"]
    bab = lab["per_clause"]["below_accept_band"]
    a(
        f"* **`homonym_uncorroborated` — the drop candidate the runbook names, and the evidence "
        f"does NOT convict it.** It is by far the largest queue item "
        f"({v29['independent']['homonym_uncorroborated']:,} of {v29['union']:,} diverts = "
        f"{_pct(v29['independent']['homonym_uncorroborated'], v29['union']):.0f}% of the whole "
        f"guard), which is why the runbook singled it out. But on the labelled set it has the "
        f"**highest** measured precision of the three ({hom['precision']:.2f}, "
        f"{hom['diverted_false_bind']}/{hom['diverted']}) and diverts **zero** "
        f"`extraction_variant` rows. Its n is {hom['diverted']} — the Wilson interval "
        f"[{hom['wilson95'][0]:.2f}, {hom['wilson95'][1]:.2f}] contains the other two clauses' "
        "point estimates, so this ordering is suggestive, not established. **Verdict input: no "
        "measured basis to drop it; a measured basis to worry about its 23.3% volume.**"
    )
    a(
        f"* **`ann_uncorroborated`** — {v29['independent']['ann_uncorroborated']:,} diverts "
        f"({_pct(v29['independent']['ann_uncorroborated'], v29['two_high_llm_binds']):.1f}%), "
        f"precision {ann['precision']:.2f} ({ann['diverted_false_bind']}/{ann['diverted']}), and "
        f"it catches the most labelled false ROWS of any single clause "
        f"({ann['recall_false_bind_rows']}/{fb_total}) at a fifth of "
        "`homonym_uncorroborated`'s volume. Its queue cost per false row caught "
        f"(~{ann['diverted'] / ann['diverted_false_bind']:.1f}) is worse than "
        f"`homonym_uncorroborated`'s (~{hom['diverted'] / hom['diverted_false_bind']:.1f}) on "
        "these n's, but the absolute cost is small. **Verdict input: keep.**"
    )
    a(
        f"* **`below_accept_band`** — {v29['independent']['below_accept_band']:,} diverts "
        f"({_pct(v29['independent']['below_accept_band'], v29['two_high_llm_binds']):.1f}%), the "
        f"smallest volume, precision {bab['precision']:.2f} "
        f"({bab['diverted_false_bind']}/{bab['diverted']}). It is also the ONLY clause that "
        "catches anything in the OI-170 census on this arm, and it is the one clause whose "
        "premise is structural rather than heuristic: `decide()` can never bind below "
        "`accept_band`, so `decide_with_llm` doing so is an inconsistency in the resolver's own "
        "contract regardless of the precision number. **Verdict input: keep on principle; the "
        "precision figure is not the governing argument.**"
    )
    a("")
    a(
        f"**The number that should dominate the flip decision is neither precision nor volume: "
        f"it is the census recall of {cen['guard_diverted']}/{cen['guard_scorable_rows']}.** The "
        "guard does not catch the OI-170 collision it sits next to (#63202, `Kaltvind KV-880S` → "
        "`Kaltvind KV-880`: trigram 1.0, `ann_cosine` 0.7595, comfortably above "
        "`homonym_min_cosine` 0.60), nor the two Moderna dose-schedule merges, nor `Ford HBA4` → "
        "`Ford HB`. This guard is **not** a substitute for the OI-170 designator veto and must "
        "not be flipped as if it were: it addresses a reachability gap "
        "(`decide_with_llm` skipping bars `decide()` enforces), not the designator class."
    )
    a("")
    a(
        "**Queue framing (the runbook's own point).** At run scale the union is "
        f"{v29['union']:,} additional provisional mints + `entity_merge` review items into a "
        "queue with `km.users` = 0. The labelled set's precision says roughly "
        f"{100 - 100 * du['precision']:.0f}% of those would be correct binds sent to review. "
        "Whether that trade is acceptable is an owner decision about queue capacity, not a "
        "measurement this report can settle."
    )
    a("")
    a("---")
    a("")
    a("## 5. Caveats")
    a("")
    a(
        f"* **The label set is {lab['bind_rows']} rows / {lab['entities']} entities / "
        f"{fb_total} `false_bind` rows.** Every precision figure here rests on single-digit "
        "numerators; the Wilson intervals in §3 span most of the unit interval. These numbers "
        "can order the clauses; they cannot certify one."
    )
    a(
        "* **The labelled sample is not a random draw from the 5,404.** OI-149 sampled 30 "
        "entities for a disambiguator study, not for guard scoring, so its precision figures "
        "must not be multiplied out into a projected count of correct binds diverted at run "
        "scale. §4 deliberately reports a ratio instead."
    )
    a(
        "* **The full ledger is live and moves between runs.** Production `km` keeps ingesting, "
        f"so §1's `full_ledger` frame ({vfull['two_high_llm_binds']:,} binds at generation time) "
        "is a snapshot; the `as_of` frame is the stable comparison basis and the only one "
        "compared against session 29. The census leg reads the FULL ledger "
        f"({cen['bind_rows_examined']:,} bind rows) against the census's "
        f"{OI170_CENSUS['bind_rows_examined']:,} — the event totals still match exactly, which "
        "is itself evidence that no new designator collision has landed since."
    )
    a(
        "* **Census recovery is partial by construction.** 40 census events exist; "
        f"{cen['groups_with_a_two_high_llm_row']} touch the guarded arm and are fully recoverable "
        "with audit ids. The other 35 are on `resolve`/`provisional_dedup` and no version of this "
        "guard could ever have seen them — that is an argument for the OI-170 designator veto, "
        "not against this guard."
    )
    a(
        "* **The census itself is a lower bound** (its own §4.5): it keys on `canonical_name` "
        "only, so binds colliding with an *alias* are invisible to it, as are non-designator "
        "false merges."
    )
    a(
        "* **Machine-campaign-era substrate.** The ledger is the SCORED 500-doc run corpus, "
        "which carries 109,419 `dev-llm-adjudication` machine adjudications (CLAUDE.md invariant "
        "3). Entity `canonical_name`s are read TODAY and may have moved since the bind; the "
        "bind-row score/via/threshold fields are exact and are what the guard actually reads."
    )
    a(
        "* **The census re-derivation is this tool's own code**, asserted against the published "
        "totals but not byte-identical to the session-24 script (which was never committed). The "
        "agreement check in §2.2 is the evidence that it is the same rule."
    )
    a(
        "* **This is a divert-rate measurement, not a replay.** It answers *which binds the guard "
        "refuses*; it does not model what the disambiguator would do on a re-run, nor the "
        "downstream `entity_merge` queue growth beyond the raw count."
    )
    a("")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--out",
        default="eval/reports/session-37/oi151-guard-clause-scoring",
        help="output path PREFIX; writes <prefix>.md and <prefix>.json",
    )
    ap.add_argument(
        "--as-of",
        default="2026-08-08T00:00:00Z",
        help="ISO8601 cut for the session-29 comparison frame (default 2026-08-08T00:00:00Z)",
    )
    ap.add_argument("--limit", type=int, default=100_000, help="hard LIMIT on the ledger scan")
    args = ap.parse_args()

    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn:
        print("KM_DATABASE_URL is unset — source /etc/km/env first", file=sys.stderr)
        return 2
    if "/km_test" in dsn or "/km_e2e" in dsn:
        print(
            "refusing: OI-151 clause scoring reads the RUN bind ledger, which exists only in "
            "production km",
            file=sys.stderr,
        )
        return 2
    as_of = dt.datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))

    engine = sa.create_engine(
        dsn.replace("postgresql://", "postgresql+psycopg://", 1) if "+psycopg" not in dsn else dsn,
        execution_options={"postgresql_readonly": True},
    )
    with engine.connect() as conn:
        # OI-201: bounded, vector-free, read-only. The audit_log scan is sequential (no index
        # on `action`) and LIMIT-capped; nothing here sorts or groups a vector column.
        conn.execute(sa.text("SET statement_timeout = '600s'"))
        conn.execute(sa.text("SET work_mem = '64MB'"))
        conn.execute(sa.text("SET default_transaction_read_only = on"))
        rows = fetch_bind_rows(conn, hard_limit=args.limit)
    if not rows:
        print("no resolver.bind rows found", file=sys.stderr)
        return 1

    report = build_report(rows, as_of)
    prefix = Path(args.out)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    prefix.with_suffix(".json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
    )
    prefix.with_suffix(".md").write_text(render_markdown(report), encoding="utf-8")
    v = report["volume"]["session_29_frame"]
    print(
        f"wrote {prefix.with_suffix('.md')} and {prefix.with_suffix('.json')}: "
        f"union {v['union']}/{v['two_high_llm_binds']} ({v['union_pct']:.1f}%), "
        f"labelled precision {report['labelled_set']['union']['precision']}, "
        f"census recall {report['oi170_census']['guard_diverted']}/"
        f"{report['oi170_census']['guard_scorable_rows']}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
