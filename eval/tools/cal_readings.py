"""Session 112 lane L-CAL (OI-516) — the OFFLINE readings of the Qwen3 tau / keep_top calibration DIAGNOSTIC.

PLAN: eval/reports/session-112/lanes/cal/PLAN.txt rev 2 (row 2). REPORT-ONLY (D-IMPL-278 decision 1): curves and their
controls, no verdict, no threshold; nothing here moves tau or keep_top. No database, no model.

Inputs: the capture JSONL (``cal_capture.py capture``), the two packs' items, their re-anchor reports (the pack's own
``surge.reanchor``, run with the ``chunk-map`` output as ``--chunk-text-map``), the chunk map + its report, and the
derived canon root (the twin rule reads the twin's own canonical text).

Evidence mapping — the harness hit rule, imported from ``surge.citecheck`` never re-spelled: a pool candidate is
EVIDENCE-BEARING for an item iff, for an ANCHORED span (``surge.reanchor.ANCHORED_STATES``): (i) same document and
``_overlaps`` against the span's RE-ANCHORED offsets; (ii) a byte-identical twin (``alternate_index``) and overlap with an
occurrence of the span quote in the twin's own canon (``_quote_occurrences``); (iii) a visual span: the candidate's text
sha equals the span's CURRENT text sha — the recorded ``chunk_text_sha256`` for an ``exact`` span, ``sha256_text`` of the
chunk map's text for a ``shifted`` one.

Readings (PLAN row 2): R1 abst(t) on U, R1b fa(t) on answerable (unfiltered and scorable), R2 kept(t), R3 keep_top K,
R4 t x K, R5 gap(t) = abst - fa (the unfiltered pair) and a caveated Youden S(t). Controls: KW-P (within-pool score
permutation — moves R2/R3, cannot move R1/R1b) and KW-L (label permutation within pack language on the unfiltered pair —
the control for gap(t)). Display rules: topic_adjacent is "unlabelled (row 3 pending)"; off_topic per language only at
n >= 20; the pre-kit abstention curve is a CEILING; image-bearing items get no curve (exclusion counts only).

Session 146 lane CAPFIX (RV-CAPFIX m3). THE POOL: every capture row carries cal_capture's ``redesign_stamp`` (pool mode +
the [retrieval.redesign] table's sha256); the readings carry it (``capture_stamp``) and REFUSE a capture whose rows
carry more than one stamp, or a stamp on only some rows; a wholly unstamped (pre-CAPFIX) capture reads only with
``--legacy-unstamped``. ``--paired-capture`` names the OTHER arm of a bare-vs-header pair (R5): its stamp must EQUAL this
capture's, else the reading refuses. EVAL.16: an item is DROPPED from every population when EITHER arm's recorded
keyword-leg fall-open (``keyword_llm.fallback``, any code incl. ``empty``) is set — counted by arm and code; a translation
failure (the untranslated leg ran) is kept and counted. THE LEVERS: the "today" marks read km.toml (TAU_TODAY_KEY,
KEEP_TOP_TODAY_KEY; they were the session-113 constants 0.10 / 12), and the whole-pool recall is ``pool_recall`` with the
pool sizes beside it (today's union_quotas pool is not the 50-pool of session 113).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

__all__ = [
    "KEEP_TOP_TODAY_KEY",
    "K_GRID",
    "TAU_TODAY_KEY",
    "T_GRID",
    "CaptureStampRefused",
    "ItemScore",
    "anchored_spans",
    "build_readings",
    "capture_stamp",
    "evidence_positions",
    "fall_open_drops",
    "item_key",
    "ReanchorRefused",
    "load_reanchors",
    "kwl_draws",
    "kwp_draws",
    "score_item",
    "today_levers",
]

#: the km.toml keys the readings' "today" marks mirror (RV-CAPFIX m3 (iii); session 113 pinned 0.10 / 12 as constants,
#: stale since R-113-9 raised the Qwen3 tau to 0.50 and keep_top moved to 38)
TAU_TODAY_KEY = 'retrieval.rerank_by_model."Qwen/Qwen3-Reranker-4B".tau'
KEEP_TOP_TODAY_KEY = "retrieval.rerank_keep_top"
T_GRID: tuple[float, ...] = (
    0.001, 0.005, 0.01, 0.02, 0.05, 0.10, 0.15, 0.20, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.90, 0.95, 0.99,
)  # fmt: skip
K_GRID: tuple[int, ...] = (8, 12, 16, 20, 38)
TK_T: tuple[float, ...] = (0.01, 0.05, 0.10, 0.20, 0.50)
OFF_TOPIC_MIN_N = 20
UNLABELLED = "unlabelled (row 3 pending)"
S_CAVEAT = (
    "S(t) mixes two statistics (U max score vs A evidence score); under the label shuffle it sits <= ~0 because the "
    "evidence score <= the max score, not because labels carry no information — read gap(t) for separation"
)


def item_key(pack: str, item_id: str) -> str:
    """An item's identity across packs. surge and surge-zh share 46 bare ids (session 113,
    eval/reports/session-113/lanes/cal/probes/p01_id_collision.out), so every join — items, re-anchored spans, kit
    registry, U_clean — is on (pack, id), never the bare id."""
    return f"{pack}:{item_id}"


class ReanchorRefused(ValueError):
    """A ``--reanchor`` argument that does not name its pack, or whose spans do not fit that pack's items."""


class CaptureStampRefused(ValueError):
    """A capture whose rows do not state ONE pool, or an arm pair whose pools differ (RV-CAPFIX m3)."""


def today_levers(toml: Mapping[str, Any]) -> tuple[float, int]:
    """(tau, keep_top) as km.toml states them today: the Qwen3 row's tau (:data:`TAU_TODAY_KEY`, read by the reader the
    capture's identity guard uses) and :data:`KEEP_TOP_TODAY_KEY`."""
    from cal_capture import QWEN3_ROOT

    from km.common.config import cfg_value
    from km.common.rerank_profiles import rerank_settings

    t = dict(toml)
    return float(rerank_settings(t, QWEN3_ROOT).tau), int(cfg_value(t, KEEP_TOP_TODAY_KEY))


def capture_stamp(
    rows: Sequence[Mapping[str, Any]], *, legacy_unstamped: bool = False
) -> dict[str, Any]:
    """The ONE pool a capture read (cal_capture's per-row ``redesign_stamp``): ``{pool, redesign_sha256, rows}``. Refuses
    rows carrying more than one stamp, and a stamp on only some rows; an all-unstamped (pre-CAPFIX) capture refuses
    unless ``legacy_unstamped`` (then pool and sha are None and ``legacy_unstamped`` is True)."""
    stamps = Counter(
        (str(r["redesign_stamp"].get("pool")), str(r["redesign_stamp"].get("redesign_sha256")))
        for r in rows
        if isinstance(r.get("redesign_stamp"), Mapping)
    )
    missing = len(rows) - sum(stamps.values())
    if stamps and missing:
        raise CaptureStampRefused(
            f"{missing} of {len(rows)} rows carry no redesign_stamp: a capture states ONE pool on every row"
        )
    if len(stamps) > 1:
        raise CaptureStampRefused(
            f"the capture's rows carry {len(stamps)} redesign stamps {sorted(stamps)!r}: one capture reads ONE pool"
        )
    if not stamps:
        if not legacy_unstamped:
            raise CaptureStampRefused(
                "no row carries a redesign_stamp (a pre-CAPFIX capture): pass --legacy-unstamped to read it as such"
            )
        return {"pool": None, "redesign_sha256": None, "rows": len(rows), "legacy_unstamped": True}
    ((pool, sha),) = stamps
    return {"pool": pool, "redesign_sha256": sha, "rows": len(rows)}


def fall_open_drops(
    arms: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[dict[str, str], dict[str, Any]]:
    """EVAL.16 on the RECORDED flag: ``{item key: "arm:code[+arm:code]"}`` for every item whose keyword-leg
    ``fallback`` is set in ANY arm, and the counts (dropped items, by arm:code, translation failures kept, rows where the
    leg did not run). Never an equals-base proxy: only the recorded field is read."""
    reasons: dict[str, list[str]] = defaultdict(list)
    by_code: Counter[str] = Counter()
    tf_kept: Counter[str] = Counter()
    not_run: Counter[str] = Counter()
    for arm, rows in arms.items():
        for r in rows:
            kw = r.get("keyword_llm")
            if kw is None:
                if "pool" in r:
                    not_run[arm] += 1
                continue
            if kw.get("fallback") is not None:
                code = f"{arm}:{kw['fallback']}"
                reasons[item_key(r["pack"], r["id"])].append(code)
                by_code[code] += 1
            elif kw.get("translate_failure") is not None:
                tf_kept[f"{arm}:{kw['translate_failure']}"] += 1
    drop = {k: "+".join(v) for k, v in sorted(reasons.items())}
    report = {
        "dropped": len(drop),
        "by_arm_code": dict(sorted(by_code.items())),
        "translate_failure_kept": dict(sorted(tf_kept.items())),
        "leg_not_run": dict(sorted(not_run.items())),
    }
    return drop, report


@dataclass
class ItemScore:
    """Everything the readings need about one captured item (no text)."""

    id: str
    pack: str
    language: str
    answerable: bool
    kind: str | None
    visual: bool
    multi_doc: bool
    scores: list[float]  # pool scores in reranked order (descending)
    ev_positions: list[int] = field(
        default_factory=list
    )  # 0-based pool positions of evidence-bearing candidates
    span_positions: dict[int, list[int]] = field(default_factory=dict)  # span idx -> positions
    n_anchored_spans: int = 0
    anchored_idx: list[int] = field(default_factory=list)
    twin_credit: int = 0
    exclusion: str | None = None

    @property
    def key(self) -> str:
        return item_key(self.pack, self.id)

    @property
    def max_score(self) -> float:
        return self.scores[0] if self.scores else 0.0

    @property
    def best_ev(self) -> tuple[int, float] | None:
        """(1-based rank, score) of the best evidence-bearing candidate."""
        if not self.ev_positions:
            return None
        p = min(self.ev_positions)
        return p + 1, self.scores[p]


# ------------------------------------------------------------------------------------------------------ the mapping


def anchored_spans(
    reanchor_payload: Mapping[str, Any], pack: str
) -> dict[str, dict[int, dict[str, Any]]]:
    """``{item_key(pack, item_id): {evidence_index: span row}}`` for every span the pack's re-anchor tool anchored
    (exact/shifted). A re-anchor report carries no pack field, so the caller names the pack (``load_reanchors``)."""
    from surge.reanchor import ANCHORED_STATES

    out: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for s in reanchor_payload.get("spans", []):
        if s.get("state") in ANCHORED_STATES and s.get("offsets_frame", "canonical") == "canonical":
            out[item_key(pack, s["item_id"])][int(s["evidence_index"])] = s
    return dict(out)


def span_states(reanchor_payload: Mapping[str, Any], pack: str) -> dict[str, dict[int, str]]:
    out: dict[str, dict[int, str]] = defaultdict(dict)
    for s in reanchor_payload.get("spans", []):
        out[item_key(pack, s["item_id"])][int(s["evidence_index"])] = str(s.get("state"))
    return dict(out)


def load_reanchors(
    specs: Sequence[str], items: Mapping[str, Any]
) -> tuple[dict[str, dict[int, dict[str, Any]]], dict[str, dict[int, str]], dict[str, str]]:
    """``--reanchor PACK=PATH`` values -> (anchored, states, {PACK: path}) keyed by ``item_key``. Refuses a value without
    its pack, a pack named twice, and a payload whose spans do not fit the named pack's items (item absent, evidence
    index out of range, or a doc sha differing from the item's own evidence) — the known-worse case of a payload filed
    under the other pack is caught here, not by a later IndexError or a silent mis-join."""
    anchored: dict[str, dict[int, dict[str, Any]]] = {}
    states: dict[str, dict[int, str]] = {}
    paths: dict[str, str] = {}
    for spec in specs:
        pack, sep, path = spec.partition("=")
        if not sep or not pack or not path:
            raise ReanchorRefused(
                f"--reanchor {spec!r}: expected PACK=PATH (a re-anchor report names no pack)"
            )
        if pack in paths:
            raise ReanchorRefused(f"--reanchor: pack {pack!r} named twice")
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        misfit: Counter[str] = Counter()
        for s in payload.get("spans", []):
            it = items.get(item_key(pack, s["item_id"]))
            idx = int(s["evidence_index"])
            if it is None:
                misfit["item_absent"] += 1
            elif idx >= len(it.evidence):
                misfit["evidence_index_out_of_range"] += 1
            elif it.evidence[idx].doc_sha256 != s.get("doc_sha256"):
                misfit["doc_sha256_differs"] += 1
        if misfit:
            raise ReanchorRefused(
                f"--reanchor {spec!r}: spans do not fit pack {pack!r}: {dict(misfit)}"
            )
        paths[pack] = path
        anchored.update(anchored_spans(payload, pack))
        states.update(span_states(payload, pack))
    return anchored, states, paths


def evidence_positions(
    item: Any,
    pool: Sequence[Mapping[str, Any]],
    anchored: Mapping[int, Mapping[str, Any]],
    *,
    canon_for: Callable[[str], str | None],
    visual_text_for: Callable[[str], str | None],
) -> tuple[dict[int, list[int]], int]:
    """(span idx -> pool positions whose candidate is evidence-bearing for that span, twin-credited candidate count)."""
    from surge.citecheck import _overlaps, _quote_occurrences, alternate_index, sha256_text

    twins = alternate_index(item)
    out: dict[int, list[int]] = defaultdict(list)
    twin_credit = 0
    occ_cache: dict[tuple[str, int], list[tuple[int, int]]] = {}
    for pos, c in enumerate(pool):
        sha, cs, ce = c["sha256"], c.get("char_start"), c.get("char_end")
        for idx, span in anchored.items():
            ev = item.evidence[idx]
            if ev.frame == "chunk":
                if span["state"] == "exact":
                    want = ev.chunk_text_sha256
                else:
                    text = visual_text_for(ev.chunk_id or "")
                    want = sha256_text(text) if text is not None else None
                if want is not None and c.get("text_sha256") == want:
                    out[idx].append(pos)
                continue
            if cs is None or ce is None:
                continue
            if sha == ev.doc_sha256:
                if _overlaps(int(cs), int(ce), int(span["char_start"]), int(span["char_end"])):
                    out[idx].append(pos)
                continue
            if sha in twins and idx in twins[sha]:
                key = (sha, idx)
                if key not in occ_cache:
                    canon = canon_for(sha)
                    occ_cache[key] = (
                        _quote_occurrences(canon, ev.quote) if canon is not None else []
                    )
                if any(_overlaps(int(cs), int(ce), a, b) for a, b in occ_cache[key]):
                    out[idx].append(pos)
                    twin_credit += 1
    return dict(out), twin_credit


def score_item(
    row: Mapping[str, Any],
    item: Any,
    anchored: Mapping[int, Mapping[str, Any]],
    states: Mapping[int, str],
    *,
    canon_for: Callable[[str], str | None],
    visual_text_for: Callable[[str], str | None],
    visual_map_state: Mapping[tuple[str, int], str] | None = None,
) -> ItemScore:
    pool = row.get("pool") or []
    s = ItemScore(
        id=row["id"],
        pack=row["pack"],
        language=row["language"],
        answerable=bool(row["answerable"]),
        kind=row.get("unanswerable_kind"),
        visual=bool(row.get("visual")),
        multi_doc=bool(row.get("multi_doc")),
        scores=[float(c["score"]) for c in pool],
    )
    if "error" in row:
        s.exclusion = f"capture_error:{row['error']}"
        return s
    if not s.answerable:
        return s
    s.n_anchored_spans = len(anchored)
    s.anchored_idx = sorted(anchored)
    if not anchored:
        reasons = []
        for idx, _ev in enumerate(item.evidence):
            st = states.get(idx, "unanchored")
            # the chunk-map report keys spans by bare id; only a chunk-frame span can carry its state (surge-zh has
            # none — probes/p01_id_collision.out — and main() refuses two packs with a chunk frame at one (id, idx))
            vm = (visual_map_state or {}).get((item.id, idx)) if _ev.frame == "chunk" else None
            reasons.append(f"visual_{vm}" if vm else st)
        s.exclusion = "no_anchored_span:" + "+".join(sorted(set(reasons)))
        return s
    per_span, s.twin_credit = evidence_positions(
        item, pool, anchored, canon_for=canon_for, visual_text_for=visual_text_for
    )
    s.span_positions = per_span
    s.ev_positions = sorted({p for ps in per_span.values() for p in ps})
    return s


# ------------------------------------------------------------------------------------------------------ the readings


def _share(flags: Iterable[bool]) -> float | None:
    xs = list(flags)
    return round(sum(xs) / len(xs), 4) if xs else None


def abst(us: Sequence[ItemScore], t: float) -> float | None:
    return _share(u.max_score < t for u in us)


def kept(a_inpool: Sequence[ItemScore], t: float) -> float | None:
    return _share((a.best_ev or (0, -1.0))[1] >= t for a in a_inpool)


def kept_all_spans(a_inpool: Sequence[ItemScore], t: float) -> float | None:
    xs = [a for a in a_inpool if a.multi_doc]
    return _share(
        all(any(a.scores[p] >= t for p in a.span_positions.get(i, [])) for i in a.anchored_idx)
        for a in xs
    )


def selected(a_inpool: Sequence[ItemScore], k: int, tau: float) -> float | None:
    """Production selection [score >= tau][:k] keeps the best evidence candidate."""
    return _share(bool(a.best_ev) and a.best_ev[0] <= k and a.best_ev[1] >= tau for a in a_inpool)


def delivered(us: Sequence[ItemScore], k: int, tau: float) -> dict[str, Any]:
    n = [min(k, sum(1 for x in u.scores if x >= tau)) for u in us]
    if not n:
        return {"n": 0}
    q = sorted(n)
    return {
        "n": len(n),
        "mean": round(statistics.fmean(n), 3),
        "p50": q[len(q) // 2],
        "p90": q[min(len(q) - 1, int(0.9 * len(q)))],
        "share_ge_1": round(sum(1 for x in n if x >= 1) / len(n), 4),
    }


def _pct(xs: Sequence[float]) -> dict[str, float] | None:
    ys = sorted(xs)
    if not ys:
        return None
    lo = ys[int(0.025 * (len(ys) - 1))]
    hi = ys[int(round(0.975 * (len(ys) - 1)))]
    return {"mean": round(statistics.fmean(ys), 4), "p2.5": round(lo, 4), "p97.5": round(hi, 4)}


def kwp_draws(
    a_inpool: Sequence[ItemScore],
    ts: Sequence[float],
    ks: Sequence[int],
    draws: int,
    seed: int,
    *,
    tau: float,
) -> dict:
    """KW-P: each item's scores permuted over its own candidates. Returns per t kept and per K selected/rank-only."""
    if not a_inpool:
        return {
            "kept": {},
            "selected_at_tau_today": {},
            "rank_only": {},
            "note": "no in-pool answerable item",
        }
    rng = random.Random(seed)
    kept_t: dict[float, list[float]] = defaultdict(list)
    sel_k: dict[int, list[float]] = defaultdict(list)
    rank_k: dict[int, list[float]] = defaultdict(list)
    for _ in range(draws):
        bests: list[tuple[int, float]] = []
        for a in a_inpool:
            perm = rng.sample(a.scores, len(a.scores))
            best = max(perm[p] for p in a.ev_positions)
            rank = 1 + sum(1 for x in a.scores if x > best)
            bests.append((rank, best))
        n = len(bests) or 1
        for t in ts:
            kept_t[t].append(sum(1 for _r, b in bests if b >= t) / n)
        for k in ks:
            sel_k[k].append(sum(1 for r, b in bests if r <= k and b >= tau) / n)
            rank_k[k].append(sum(1 for r, _b in bests if r <= k) / n)
    return {
        "kept": {str(t): _pct(v) for t, v in kept_t.items()},
        "selected_at_tau_today": {str(k): _pct(v) for k, v in sel_k.items()},
        "rank_only": {str(k): _pct(v) for k, v in rank_k.items()},
    }


def kwl_draws(
    items: Sequence[ItemScore],
    a_inpool_keys: set[str],
    ts: Sequence[float],
    draws: int,
    seed: int,
) -> dict:
    """KW-L: answerable/unanswerable labels shuffled across ALL captured items within each pack language (counts kept);
    abst on the shuffled U, fa on the shuffled A (the unfiltered pair), and S on (shuffled U, shuffled-A ∩ A_inpool)."""
    rng = random.Random(seed)
    by_lang: dict[str, list[ItemScore]] = defaultdict(list)
    for it in items:
        by_lang[it.language].append(it)
    gap_t: dict[float, list[float]] = defaultdict(list)
    ab_t: dict[float, list[float]] = defaultdict(list)
    fa_t: dict[float, list[float]] = defaultdict(list)
    s_t: dict[float, list[float]] = defaultdict(list)
    for _ in range(draws):
        us: list[ItemScore] = []
        as_: list[ItemScore] = []
        for group in by_lang.values():
            labels = [g.answerable for g in group]
            rng.shuffle(labels)
            for g, lab in zip(group, labels, strict=True):
                (as_ if lab else us).append(g)
        ain = [a for a in as_ if a.key in a_inpool_keys]
        for t in ts:
            a1, f1, kk = abst(us, t), abst(as_, t), kept(ain, t)
            if a1 is not None:
                ab_t[t].append(a1)
            if f1 is not None:
                fa_t[t].append(f1)
            if a1 is not None and f1 is not None:
                gap_t[t].append(a1 - f1)
            if a1 is not None and kk is not None:
                s_t[t].append(a1 + kk - 1.0)
    return {
        "abst": {str(t): _pct(v) for t, v in ab_t.items()},
        "fa": {str(t): _pct(v) for t, v in fa_t.items()},
        "gap": {str(t): _pct(v) for t, v in gap_t.items()},
        "S": {str(t): _pct(v) for t, v in s_t.items()},
        "S_caveat": S_CAVEAT,
    }


def _deciles(xs: Sequence[float]) -> list[float]:
    ys = sorted(xs)
    if len(ys) < 10:
        return []
    return [round(ys[int(i * (len(ys) - 1) / 10)], 6) for i in range(1, 10)]


def curves(
    u: Sequence[ItemScore],
    a_all: Sequence[ItemScore],
    a_sc: Sequence[ItemScore],
    a_in: Sequence[ItemScore],
    ts,
) -> dict:
    out: dict[str, Any] = {
        "n": {"U": len(u), "A_all": len(a_all), "A_scorable": len(a_sc), "A_inpool": len(a_in)}
    }
    rows = {}
    for t in ts:
        ab, fa = abst(u, t), abst(a_all, t)
        kin = kept(a_in, t)
        ksc = _share((a.best_ev or (0, -1.0))[1] >= t for a in a_sc)
        rows[str(t)] = {
            "abst_U": ab,
            "fa_A_all": fa,
            "fa_A_scorable": abst(a_sc, t),
            "kept_A_inpool": kin,
            "kept_A_scorable": ksc,
            "kept_all_spans_multi_doc": kept_all_spans(a_in, t),
            "gap": None if ab is None or fa is None else round(ab - fa, 4),
            "S": None if ab is None or kin is None else round(ab + kin - 1.0, 4),
        }
    out["t"] = rows
    return out


def build_readings(
    items: Sequence[ItemScore],
    *,
    draws: int = 200,
    seed: int = 20260928,
    u_clean: set[str] | None = None,
    tau_today: float,
    keep_top_today: int,
    drop: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """``tau_today`` / ``keep_top_today``: km.toml's (``today_levers``); ``drop``: the EVAL.16 fall-open items
    (``fall_open_drops``), removed from every population and counted."""
    n_items = len(items)
    dropped = [i for i in items if drop and i.key in drop]
    items = [i for i in items if not (drop and i.key in drop)]
    captured = [i for i in items if not (i.exclusion or "").startswith("capture_error")]
    U = [i for i in captured if not i.answerable]
    A_all = [i for i in captured if i.answerable]
    A_img = [i for i in A_all if i.visual]
    A_txt = [i for i in A_all if not i.visual]
    A_sc = [i for i in A_txt if i.exclusion is None]
    A_in = [i for i in A_sc if i.ev_positions]
    pooled_scores = (
        [u.max_score for u in U]
        + [a.max_score for a in A_all]
        + [a.best_ev[1] for a in A_in if a.best_ev]
    )
    ts = sorted(
        set(T_GRID)
        | set(_deciles([u.max_score for u in U]))
        | set(_deciles([a.best_ev[1] for a in A_in if a.best_ev]))
    )
    langs = sorted({i.language for i in captured})

    def grp(lang: str | None):
        f = (lambda x: True) if lang is None else (lambda x: x.language == lang)
        return (
            [x for x in U if f(x)],
            [x for x in A_all if f(x)],
            [x for x in A_sc if f(x)],
            [x for x in A_in if f(x)],
        )

    out: dict[str, Any] = {
        "report_only": "D-IMPL-278 decision 1 — curves and controls, no verdict, no threshold; tau/keep_top unmoved",
        "tau_today": tau_today,
        "keep_top_today": keep_top_today,
        "t_grid": ts,
        "populations": {
            "items": n_items,
            "dropped_keyword_fall_open": len(dropped),
            "capture_errors": sum(
                1 for i in items if (i.exclusion or "").startswith("capture_error")
            ),
            "U": len(U),
            "U_by_kind": dict(Counter(str(u.kind) for u in U)),
            "A_all": len(A_all),
            "A_image_bearing_no_curve": {
                "n": len(A_img),
                "scorable": sum(1 for a in A_img if a.exclusion is None),
                "in_pool": sum(1 for a in A_img if a.ev_positions),
                "exclusions": dict(Counter(a.exclusion or "scorable" for a in A_img)),
            },
            "A_text_scorable": len(A_sc),
            "A_text_inpool": len(A_in),
            # the WHOLE captured pool (50 in session 113; today's union_quotas pool is larger, pool_sizes below)
            "pool_recall": round(len(A_in) / len(A_sc), 4) if A_sc else None,
            "pool_sizes": {
                str(n): c for n, c in sorted(Counter(len(i.scores) for i in captured).items())
            },
            "A_text_exclusions": dict(Counter(a.exclusion for a in A_txt if a.exclusion)),
            "twin_credited_candidates": sum(a.twin_credit for a in A_sc),
            "items_with_twin_credit": sum(1 for a in A_sc if a.twin_credit),
        },
        "informative_t_range": [round(min(pooled_scores), 6), round(max(pooled_scores), 6)]
        if pooled_scores
        else None,
        "caveats": {
            "abstention": "retrieval-side proxy: 'the point path delivers nothing' (ask.py enters synthesis even with zero "
            "selected chunks; the composer may abstain with passages present) — never 'the system abstains'",
            "pre_kit_ceiling": "before row 3's labels abst(t) is a CEILING on correct abstention: a topic_adjacent item "
            "whose pool really answers it inflates it; abstention is readable only on U_clean",
            "topic_adjacent": UNLABELLED,
            "S": S_CAVEAT,
            "visual": "image-bearing questions get no curve (n below any reading); the dense-visual arm still feeds "
            "every pool, so every reading is about TEXT evidence on a visual-inclusive pool",
            "kept": "kept(t) is a lower bound on 'a relevant passage is kept' (an unjudged candidate may also answer)",
        },
    }
    by_group: dict[str, Any] = {}
    for lang in [None, *langs]:
        u, a_all, a_sc, a_in = grp(lang)
        key = "pooled" if lang is None else lang
        c = curves(u, a_all, a_sc, a_in, ts)
        # U splits (display rules r1-4)
        off = [x for x in u if x.kind == "off_topic"]
        adj = [x for x in u if x.kind == "topic_adjacent"]
        c["U_off_topic"] = (
            {"n": len(off), "abst": {str(t): abst(off, t) for t in ts}}
            if (lang is None or len(off) >= OFF_TOPIC_MIN_N)
            else {"n": len(off), "abst": f"pooled only (n < {OFF_TOPIC_MIN_N})"}
        )
        c["U_topic_adjacent"] = {
            "n": len(adj),
            "status": UNLABELLED,
            "abst_ceiling": {str(t): abst(adj, t) for t in ts},
        }
        c["U_all_status"] = "CEILING (pre-kit; topic_adjacent " + UNLABELLED + ")"
        if u_clean is not None:
            uc = [x for x in u if x.key in u_clean]
            c["U_clean"] = {
                "n": len(uc),
                "abst": {str(t): abst(uc, t) for t in ts},
                "gap": {
                    str(t): (
                        None
                        if not uc or not a_all
                        else round((abst(uc, t) or 0) - (abst(a_all, t) or 0), 4)
                    )
                    for t in ts
                },
            }
        c["keep_top"] = {
            str(k): {
                "selected_at_tau_today_A_inpool": selected(a_in, k, tau_today),
                "rank_only_A_inpool": selected(a_in, k, float("-inf")),
                "delivered_to_U_at_tau_today": delivered(u, k, tau_today),
            }
            for k in K_GRID
        }
        c["t_x_K"] = {
            f"{t}|{k}": {
                "kept_A_inpool": selected(a_in, k, t),
                "delivered_to_U_mean": delivered(u, k, t).get("mean"),
                "abst_U": abst(u, t),
            }
            for t in TK_T
            for k in K_GRID
        }
        by_group[key] = c
    out["groups"] = by_group
    out["ceilings"] = {
        "kept_A_scorable_max": out["populations"]["pool_recall"],
        "rank_only_at_K50_A_inpool": selected(A_in, 50, float("-inf")),
        "abst_zero_below": round(min((u.max_score for u in U), default=0.0), 6),
        "abst_one_above": round(max((u.max_score for u in U), default=0.0), 6),
    }
    out["known_worse"] = {
        "KW-P": {
            "what": "within-pool score permutation; moves kept/keep_top; CANNOT move abst/fa (max is permutation-invariant)",
            "draws": draws,
            "pooled": kwp_draws(A_in, ts, K_GRID, draws, seed, tau=tau_today),
        },
        "KW-L": {
            "what": "label permutation within pack language over every captured item (unfiltered pair); gap -> ~0",
            "draws": draws,
            "pooled": kwl_draws(U + A_all, {a.key for a in A_in}, ts, draws, seed + 1),
        },
    }
    return out


def summary_text(r: Mapping[str, Any]) -> str:
    """A short human table (pooled) — numbers only, no verdict word."""
    g = r["groups"]["pooled"]
    kwl = r["known_worse"]["KW-L"]["pooled"]
    kwp = r["known_worse"]["KW-P"]["pooled"]
    lines = [
        f"L-CAL readings (REPORT-ONLY, D-IMPL-278 decision 1). tau today {r['tau_today']} (marked *), keep_top today "
        f"{r['keep_top_today']} (km.toml).",
        f"populations: {json.dumps(r['populations'], sort_keys=True)}",
        f"abstention status: {g['U_all_status']}",
        "t        abst_U  fa_A_all  gap    [KW-L gap mean]  kept_A_inpool [KW-P mean]  kept_A_scorable  S",
    ]
    for t in r["t_grid"]:
        row = g["t"][str(t)]
        mark = "*" if t == r["tau_today"] else " "
        kl = (kwl["gap"].get(str(t)) or {}).get("mean")
        kp = (kwp["kept"].get(str(t)) or {}).get("mean")
        lines.append(
            f"{t:<8}{mark}{row['abst_U']!s:<7} {row['fa_A_all']!s:<9} {row['gap']!s:<6} [{kl!s:<8}]      "
            f"{row['kept_A_inpool']!s:<13} [{kp!s:<8}]  {row['kept_A_scorable']!s:<16} {row['S']!s}"
        )
    lines.append("K    selected@tau   rank_only  [KW-P rank-only mean]  delivered_to_U@tau")
    for k in K_GRID:
        kk = g["keep_top"][str(k)]
        lines.append(
            f"{k:<4}{'*' if k == r['keep_top_today'] else ' '}{kk['selected_at_tau_today_A_inpool']!s:<14} "
            f"{kk['rank_only_A_inpool']!s:<10} [{(kwp['rank_only'].get(str(k)) or {}).get('mean')!s:<8}]              "
            f"{json.dumps(kk['delivered_to_U_at_tau_today'])}"
        )
    lines.append("caveat: " + S_CAVEAT)
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------------ CLI


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    from cal_capture import PACKS, load_pack_items
    from surge.reanchor import canon_reader

    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--capture", type=Path, required=True)
    ap.add_argument(
        "--reanchor",
        action="append",
        required=True,
        help="PACK=PATH, one per pack: the pack's re-anchor report JSON (PACK = the pack directory's name)",
    )
    ap.add_argument(
        "--chunk-map", type=Path, default=None, help="cal_capture chunk-map --out (local-only)"
    )
    ap.add_argument("--chunk-map-report", type=Path, default=None)
    ap.add_argument("--derived-root", type=Path, default=Path("/srv/km/derived"))
    ap.add_argument("--pack", action="append", default=None)
    ap.add_argument(
        "--u-clean",
        type=Path,
        default=None,
        help='JSON list of U_clean item keys "pack:id" (row 3 fold)',
    )
    ap.add_argument("--draws", type=int, default=200)
    ap.add_argument("--seed", type=int, default=20260928)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--summary", type=Path, default=None)
    ap.add_argument(
        "--paired-capture",
        type=Path,
        default=None,
        help="the OTHER arm's capture JSONL (R5 bare vs header): its redesign stamp must equal this capture's, and an "
        "item that fell open in either arm is dropped (EVAL.16)",
    )
    ap.add_argument(
        "--legacy-unstamped",
        action="store_true",
        help="read a capture whose rows carry NO redesign_stamp (pre-CAPFIX, e.g. session 113's) — never a partial one",
    )
    args = ap.parse_args(argv)

    packs = args.pack or list(PACKS)
    loaded = load_pack_items(packs)
    items = {item_key(p, it.id): it for p, it in loaded}
    if len(items) != len(loaded):
        ap.error(f"{len(loaded) - len(items)} duplicate (pack, id) keys across --pack")
    chunk_frames = Counter(
        (it.id, n) for _p, it in loaded for n, ev in enumerate(it.evidence) if ev.frame == "chunk"
    )
    if any(v > 1 for v in chunk_frames.values()):
        ap.error(
            "two packs carry a chunk-frame span at one (id, index): the chunk-map report cannot tell them apart"
        )
    try:
        anchored, states, reanchor_paths = load_reanchors(args.reanchor, items)
    except ReanchorRefused as exc:
        ap.error(str(exc))
    cmap: dict[str, str] = (
        json.loads(args.chunk_map.read_text(encoding="utf-8")) if args.chunk_map else {}
    )
    vstate: dict[tuple[str, int], str] = {}
    if args.chunk_map_report:
        for r in json.loads(args.chunk_map_report.read_text(encoding="utf-8")).get("spans", []):
            vstate[(r["item_id"], int(r["evidence_index"]))] = r["state"]
    canon_for = canon_reader(args.derived_root)
    cache: dict[str, str | None] = {}

    def canon_cached(sha: str) -> str | None:
        if sha not in cache:
            cache[sha] = canon_for(sha)
        return cache[sha]

    rows = _read_jsonl(args.capture)
    arms: dict[str, list[dict[str, Any]]] = {"capture": rows}
    try:
        stamp = capture_stamp(rows, legacy_unstamped=args.legacy_unstamped)
        paired_stamp = None
        if args.paired_capture:
            arms["paired"] = _read_jsonl(args.paired_capture)
            paired_stamp = capture_stamp(arms["paired"], legacy_unstamped=args.legacy_unstamped)
            if (paired_stamp["pool"], paired_stamp["redesign_sha256"]) != (
                stamp["pool"],
                stamp["redesign_sha256"],
            ):
                raise CaptureStampRefused(
                    f"the two arms read different pools: capture {stamp['pool']}/{stamp['redesign_sha256']} vs "
                    f"paired {paired_stamp['pool']}/{paired_stamp['redesign_sha256']}"
                )
    except CaptureStampRefused as exc:
        ap.error(str(exc))
    drop, fall_open = fall_open_drops(arms)
    from km.common.config import load_config

    tau_today, keep_top_today = today_levers(load_config().toml)
    scored = [
        score_item(
            row,
            items[item_key(row["pack"], row["id"])],
            anchored.get(item_key(row["pack"], row["id"]), {}),
            states.get(item_key(row["pack"], row["id"]), {}),
            canon_for=canon_cached,
            visual_text_for=cmap.get,
            visual_map_state=vstate,
        )
        for row in rows
    ]
    u_clean = set(json.loads(args.u_clean.read_text(encoding="utf-8"))) if args.u_clean else None
    res = build_readings(
        scored,
        draws=args.draws,
        seed=args.seed,
        u_clean=u_clean,
        tau_today=tau_today,
        keep_top_today=keep_top_today,
        drop=drop,
    )
    res["capture_stamp"] = stamp
    res["keyword_fall_open"] = fall_open
    res["levers_today"] = {
        "tau": tau_today,
        "tau_key": TAU_TODAY_KEY,
        "keep_top": keep_top_today,
        "keep_top_key": KEEP_TOP_TODAY_KEY,
        # what the capture itself recorded as the applied tau (rows with a pool), beside km.toml's value
        "tau_recorded_by_capture": dict(
            Counter(str(r.get("tau")) for r in rows if "pool" in r and "tau" in r)
        ),
    }
    if args.paired_capture:
        res["paired_capture"] = {
            "stamp": paired_stamp,
            "sha256_local_only": _sha(args.paired_capture),
        }
    res["inputs_sha256"] = {
        "capture_local_only": _sha(args.capture),
        **{f"reanchor:{pk}={Path(pa).name}": _sha(Path(pa)) for pk, pa in reanchor_paths.items()},
        **({"chunk_map_local_only": _sha(args.chunk_map)} if args.chunk_map else {}),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if args.summary:
        args.summary.write_text(summary_text(res), encoding="utf-8")
    print(json.dumps(res["populations"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
