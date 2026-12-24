"""OI-334 side (A) — the OFFLINE demonstrated-effect leg (plan oi334 r2, Row 2; D-IMPL-191). No model calls, no DB.

Frozen input: Probability_Review's S6 claim capture (claimcapture.v1, run 577ba2d7), split by chunk-seq parity: DESIGN half =
even seq (read by the planning probes p04/p07/p13), HELD-OUT half = odd seq (read ONLY by ``leg``). A second, cross-document
held-out arm (02fc8976, crypto_en_sha-fips180-4.pdf, run 24fa7482) is scored once by ``leg``, report-only.

Arms: N0 identity (floor), Nnaive (strip backslashes/braces — KNOWN-WORSE), N1b (candidate, ``oi334.n1b_rule``). Locator =
the PRODUCTION ladder ``km.claims.extract._locate_quote`` over N(chunk text) with the model's quote unchanged (source-side).

Sub-commands (``PYTHONPATH=src:eval/tools python -m oi334.side_a_leg <cmd>``):
  pins       print the instrument pins this checkout computes (for the PREREG's PINS block).
  selfcheck  DESIGN HALF ONLY: re-produce the plan's design-half readings by key against
             ``eval/packs/oi334/selfcheck-expected.json`` and check the pass criterion both ways (PASS N1b, FAIL N0 and
             Nnaive). Never reads an odd-seq chunk's text or locates an odd-seq quote (p12's structural leak counts read
             char RANGES and quote EQUALITY only). Exit 0 = equal and criterion OK, 3 = not.
  leg        the leg of record: REFUSES (exit 4) unless the PREREG tag door passes, every pin equals the tagged PREREG's,
             the self-check is equal, and the run root is fresh. Then scores the held-out half and the 02fc8976 arm ONCE.

Every output is COUNTS ONLY (no quote, no chunk text): run roots may be committed.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import inspect
import json
import random
import re
import subprocess
import sys
import types
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
PACK_DIR = REPO / "eval" / "packs" / "oi334"
PREREG_REL = "eval/packs/oi334/PREREG-oi334-side-a-v1.md"
PREREG_TAG = "prereg-oi334-side-a-v1"
EXPECTED_REL = "eval/packs/oi334/selfcheck-expected.json"
RULE_REL = "eval/tools/oi334/n1b_rule.py"

PR_CAPTURE = Path(
    "/srv/km/derived/claimcapture/f4/f41be0e366791e070a40aad4bd3fb4962d20da7ee3a97fe6eed45cd2f7793c67/"
    "577ba2d7-673a-49c0-963f-b019a423ed3d.jsonl"
)
SHA_CAPTURE = Path(
    "/srv/km/derived/claimcapture/31/317f052b4f954dd52bb0dadaef7c73f9bb680ea1c3582addd2ce02932b950b5d/"
    "24fa7482-9c9a-4af6-9aec-075ea9f4e1f2.jsonl"
)
#: The planner's one local-only sample (PLAN.txt end note): 14 failure records drawn BEFORE the parity split was fixed.
SEEN_FILE_REL = "eval/reports/session-126/plans/oi334/local-only/samples-pr-fail.txt"
SEEN_FILE_SHA256 = "693b20e6b263153a5f99f25d9ece7cff506a0c28d3c94c15a6156f123cfea0f3"
SEEN_SEED = 1
SEEN_K = 14

#: p04's Unicode-maths class (the C2 ceiling class and the MECHANISM predicate's class, p11).
TEXQ = re.compile(r"[Ͱ-Ͽ←-⋿⨀-⫿℀-⅏²³¹⁰-₟…]")

#: PASS (pre-registered conventions, not measured noise floors; PLAN Row 2).
PASS_FLOOR = 0.10
PASS_RATIO = 3
PASS_CONTROL_MAX = 0

Record = dict[str, Any]
Normaliser = Callable[[str], str]


# ============================================================================================================== capture
@dataclass(frozen=True)
class Capture:
    path: str
    sha256: str
    chunks: dict[str, Record]
    claims: list[Record]  # file order


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def load_capture(path: Path) -> Capture:
    raw = Path(path).read_bytes()
    recs = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    chunks = {r["chunk_id"]: r for r in recs if r.get("type") == "chunk"}
    claims = [r for r in recs if r.get("type") == "claim"]
    return Capture(str(path), sha256_bytes(raw), chunks, claims)


def in_half(cap: Capture, rec: Record, half: str) -> bool:
    """``design`` = even chunk seq, ``heldout`` = odd chunk seq, ``all`` = every record."""
    if half == "all":
        return True
    seq = cap.chunks[rec["chunk_id"]]["seq"]
    if half == "design":
        return seq % 2 == 0
    if half == "heldout":
        return seq % 2 == 1
    raise ValueError(f"unknown half {half!r}")


def half_chunk_ids(cap: Capture, half: str) -> list[str]:
    return [cid for cid, c in cap.chunks.items() if in_half(cap, {"chunk_id": cid}, half)]


def claims_of(cap: Capture, half: str, outcome: str | None = None) -> list[Record]:
    return [
        r
        for r in cap.claims
        if in_half(cap, r, half) and (outcome is None or r["outcome"] == outcome)
    ]


def seen_draw(cap: Capture, seed: int = SEEN_SEED, k: int = SEEN_K) -> list[int]:
    """Positions (in the file-order list of ALL grounding_failure records) of the planner's seeded draw
    ``random.seed(1); random.sample(fails, 14)`` — re-derived, never read from the local-only file."""
    fails = [r for r in cap.claims if r["outcome"] == "grounding_failure"]
    return random.Random(seed).sample(range(len(fails)), k)


# ================================================================================================================ arms
def _arms() -> dict[str, Normaliser]:
    from oi334.n1b_rule import n1, n1_scoped, naive

    return {"N0": lambda s: s, "Nnaive": naive, "N1": n1, "N1b": n1_scoped}


def _locate(text: str, quote: str) -> tuple[int, int] | None:
    from km.claims.extract import _locate_quote

    return _locate_quote(text, quote)


def normalised(cap: Capture, fn: Normaliser, chunk_ids: Iterable[str]) -> dict[str, str]:
    return {cid: fn(cap.chunks[cid]["text"]) for cid in chunk_ids}


def rescues(
    recs: Sequence[Record], normed: Mapping[str, str]
) -> list[tuple[Record, tuple[int, int]]]:
    out: list[tuple[Record, tuple[int, int]]] = []
    for r in recs:
        span = _locate(normed[r["chunk_id"]], r["model_quote"])
        if span is not None:
            out.append((r, span))
    return out


def mutate(q: str) -> tuple[str, str]:
    """p04's false-rescue mutation (verbatim rule) + the SHAPE it applied (for the control attribution, PLAN MINOR-3).

    Row 3 fix (reading review REVIEW-fable-reading-r1.txt MINOR-1): the digit rule reads ``isdecimal()``, not
    ``isdigit()`` — a superscript digit (``²``) is ``isdigit()`` but ``int()`` refuses it, so the old rule RAISED
    on such a quote. ``isdecimal()`` admits exactly the characters ``int()`` accepts, so every quote the old rule
    mutated is mutated identically and only the formerly-crashing ones fall through to the glyph/case rules. This
    edit post-dates the tag prereg-oi334-side-a-v1: a re-score leg needs a NEW PREREG + tag (the door refuses)."""
    for i, c in enumerate(q):
        if c.isdecimal():
            return q[:i] + str((int(c) + 1) % 10) + q[i + 1 :], "digit"
    for a, b in (
        ("≤", "≥"),
        ("≥", "≤"),
        ("∈", "∉"),
        ("λ", "μ"),
        ("μ", "λ"),
        ("σ", "μ"),
        ("∞", "0"),
    ):
        if a in q:
            return q.replace(a, b, 1), f"swap:{a}>{b}"
    for i, c in enumerate(q):
        if c.isalpha():
            return q[:i] + c.swapcase() + q[i + 1 :], "case"
    return q + "#", "append#"


_PERMISSIVE_DROP = re.compile(r"[0-9≤≥∈∉λμσ∞#]")


def permissive_locates(text: str, quote: str) -> bool:
    """The control's own KNOWN-WORSE locator (p13 (v)): case-fold, digits and the mutated glyph set dropped."""
    return _PERMISSIVE_DROP.sub("", quote.lower()) in _PERMISSIVE_DROP.sub("", text.lower())


def control_hits(
    rescued: Sequence[tuple[Record, tuple[int, int]]], normed: Mapping[str, str]
) -> list[str]:
    """Shapes of the mutated rescued quotes the locator STILL finds (a false rescue)."""
    hits = []
    for r, _span in rescued:
        mq, shape = mutate(r["model_quote"])
        if _locate(normed[r["chunk_id"]], mq) is not None:
            hits.append(shape)
    return hits


def locator_baseline(kept: Sequence[Record], normed: Mapping[str, str]) -> tuple[int, list[str]]:
    """Kept quotes locatable under ``normed``, and the shapes of their mutations the locator still finds."""
    loc = [r for r in kept if _locate(normed[r["chunk_id"]], r["model_quote"]) is not None]
    hits = []
    for r in loc:
        mq, shape = mutate(r["model_quote"])
        if _locate(normed[r["chunk_id"]], mq) is not None:
            hits.append(shape)
    return len(loc), hits


def charged_control(n1b_hits: Sequence[str], n0_baseline_hits: Sequence[str]) -> int:
    """PLAN MINOR-3 attribution: a control hit whose mutation SHAPE also hits on the N0 kept-quote baseline is the
    LOCATOR's tolerance (recorded, NOT charged); every other hit is charged to the normaliser."""
    tolerant = set(n0_baseline_hits)
    return sum(1 for s in n1b_hits if s not in tolerant)


def kept_unlocatable(kept: Sequence[Record], normed: Mapping[str, str], fn: Normaliser) -> int:
    """Kept quotes that neither the quote nor N(quote) locates in N(chunk) (p04/p07 report-only line)."""
    return sum(
        1
        for r in kept
        if _locate(normed[r["chunk_id"]], r["model_quote"]) is None
        and _locate(normed[r["chunk_id"]], fn(r["model_quote"])) is None
    )


# ====================================================================================================== leak geometry
def even_ranges(cap: Capture) -> list[tuple[int, int]]:
    return sorted(
        (c["char_start"], c["char_end"]) for c in cap.chunks.values() if c["seq"] % 2 == 0
    )


def intersects(lo: int, hi: int, ranges: Iterable[tuple[int, int]]) -> bool:
    return any(lo < b and a < hi for a, b in ranges)


def span_canon_range(chunk: Record, normed_text: str, span: tuple[int, int]) -> tuple[int, int]:
    """Map a span in N(chunk text) to a canon char range at LINE granularity (N1b/Nnaive/N0 preserve the line count):
    the original lines the span touches, offset by the chunk's char_start. Coarser than the span — conservative."""
    orig = chunk["text"]
    olines = orig.split("\n")
    if len(olines) != normed_text.count("\n") + 1:
        raise ValueError("normaliser did not preserve the line count")
    s, e = span
    li_s = normed_text.count("\n", 0, s)
    li_e = normed_text.count("\n", 0, max(e - 1, s))
    starts = [0]
    for ln in olines[:-1]:
        starts.append(starts[-1] + len(ln) + 1)
    lo = starts[li_s]
    hi = starts[li_e] + len(olines[li_e])
    return chunk["char_start"] + lo, chunk["char_start"] + hi


def leak_counts(cap: Capture) -> dict[str, Any]:
    """p12 (structural, counts only): ranges + quote EQUALITY; no odd-seq text is read, located or normalised."""
    chunks = sorted(cap.chunks.values(), key=lambda r: r["seq"])
    even = [c for c in chunks if c["seq"] % 2 == 0]
    odd = [c for c in chunks if c["seq"] % 2 == 1]
    pairs = list(zip(chunks, chunks[1:], strict=False))
    ev = even_ranges(cap)
    odd_chars = sum(c["char_end"] - c["char_start"] for c in odd)
    shared = 0
    exposed = set()
    for c in odd:
        for a, b in ev:
            lo, hi = max(a, c["char_start"]), min(b, c["char_end"])
            if lo < hi:
                exposed.add(c["chunk_id"])
        cov = sorted(
            (max(a, c["char_start"]), min(b, c["char_end"]))
            for a, b in ev
            if max(a, c["char_start"]) < min(b, c["char_end"])
        )
        cur = None
        for lo, hi in cov:  # union length of the even coverage inside this odd chunk
            if cur is None or lo > cur[1]:
                if cur is not None:
                    shared += cur[1] - cur[0]
                cur = [lo, hi]
            else:
                cur[1] = max(cur[1], hi)
        if cur is not None:
            shared += cur[1] - cur[0]
    fails = [r for r in cap.claims if r["outcome"] == "grounding_failure"]
    ev_q = {r["model_quote"] for r in fails if cap.chunks[r["chunk_id"]]["seq"] % 2 == 0}
    odd_f = [r for r in fails if cap.chunks[r["chunk_id"]]["seq"] % 2 == 1]
    return {
        "chunks": len(chunks),
        "even": len(even),
        "odd": len(odd),
        "adjacent_pairs": len(pairs),
        "overlapping_adjacent_pairs": sum(1 for a, b in pairs if a["char_end"] > b["char_start"]),
        "heldout_chunk_chars": odd_chars,
        "heldout_chars_shared": shared,
        "heldout_chunks_exposed": len(exposed),
        "heldout_failures": len(odd_f),
        "heldout_failures_duplicate_of_design_quote": sum(
            1 for r in odd_f if r["model_quote"] in ev_q
        ),
        "heldout_failures_on_exposed_chunk": sum(1 for r in odd_f if r["chunk_id"] in exposed),
    }


# ============================================================================================================ the rule
def pass_rule(rescued: int, denominator: int, naive_rescued: int, charged: int) -> dict[str, Any]:
    """PASS iff rescued/denominator >= 0.10 AND rescued >= 3 x Nnaive AND charged false-rescue control == 0.
    The 3x leg is VACUOUS when Nnaive reads 0 (PLAN MINOR-3) — reported, the floor carries the rule then."""
    rate = rescued / denominator if denominator else 0.0
    floor_ok = denominator > 0 and rate >= PASS_FLOOR
    ratio_ok = rescued >= PASS_RATIO * naive_rescued
    control_ok = charged <= PASS_CONTROL_MAX
    return {
        "rate": round(rate, 4),
        "floor_ok": floor_ok,
        "ratio_ok": ratio_ok,
        "ratio_vacuous": naive_rescued == 0,
        "control_ok": control_ok,
        "verdict": "PASS" if (floor_ok and ratio_ok and control_ok) else "FAIL",
    }


def criterion_both_ways(arms: Mapping[str, Mapping[str, Any]], denominator: int) -> dict[str, Any]:
    """F-s124-1: the rule must PASS the known-better (N1b) and FAIL the known-worse (N0, Nnaive) on the design half."""
    naive_n = arms["Nnaive"]["rescued"]
    out = {
        name: pass_rule(arms[name]["rescued"], denominator, naive_n, arms[name]["control_charged"])[
            "verdict"
        ]
        for name in ("N1b", "N0", "Nnaive")
    }
    out["ok"] = out["N1b"] == "PASS" and out["N0"] == "FAIL" and out["Nnaive"] == "FAIL"
    return out


# ============================================================================================================ scoring
def score_arms(
    cap: Capture,
    fails: Sequence[Record],
    kept: Sequence[Record],
    chunk_ids: Iterable[str],
    arm_names: Sequence[str] = ("N0", "Nnaive", "N1b"),
    shared_ranges: Sequence[tuple[int, int]] | None = None,
    excluded_quotes: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Per-arm counts over ``fails``/``kept``. The N0 kept-quote locator baseline is computed FIRST (PLAN MINOR-2 gap 2)
    and every arm's control hits are attributed against it. With ``shared_ranges`` the (ii) reading is added:
    rescues whose line-granular canon range intersects a design-chunk range, and failures whose quote equals a
    design-half failing quote (``excluded_quotes``), are dropped from numerator and denominator."""
    arms = _arms()
    cids = list(chunk_ids)
    n0 = normalised(cap, arms["N0"], cids)
    n0_kept_loc, n0_hits = locator_baseline(kept, n0)
    out: dict[str, dict[str, Any]] = {}
    for name in arm_names:
        fn = arms[name]
        normed = n0 if name == "N0" else normalised(cap, fn, cids)
        res = rescues(fails, normed)
        hits = control_hits(res, normed)
        kl, kh = locator_baseline(kept, normed)
        row: dict[str, Any] = {
            "rescued": len(res),
            "rescued_unicode_math": sum(1 for r, _ in res if TEXQ.search(r["model_quote"])),
            "control_hits": len(hits),
            "control_hit_shapes": dict(collections.Counter(hits)),
            "control_charged": charged_control(hits, n0_hits),
            "control_permissive_known_worse": sum(
                1
                for r, _ in res
                if permissive_locates(normed[r["chunk_id"]], mutate(r["model_quote"])[0])
            ),
            "rescued_exact_find": sum(
                1 for r, _ in res if normed[r["chunk_id"]].find(r["model_quote"]) >= 0
            ),
            "rescued_nonunique_exact": sum(
                1 for r, _ in res if normed[r["chunk_id"]].count(r["model_quote"]) > 1
            ),
            "kept_locatable": kl,
            "kept_mutated_still_located": len(kh),
            "kept_unlocatable_quote_and_Nquote": kept_unlocatable(kept, normed, fn),
            "both_sides_rescued_report_only": sum(
                1 for r in fails if _locate(normed[r["chunk_id"]], fn(r["model_quote"])) is not None
            ),
        }
        row["rescued_tolerant_tier_only"] = row["rescued"] - row["rescued_exact_find"]
        if shared_ranges is not None:
            exq = excluded_quotes or set()
            dup = [r for r in fails if r["model_quote"] in exq]
            in_shared = [
                r
                for r, span in res
                if r["model_quote"] not in exq
                and intersects(
                    *span_canon_range(cap.chunks[r["chunk_id"]], normed[r["chunk_id"]], span),
                    shared_ranges,
                )
            ]
            row["ii_excluded_duplicate_quote"] = len(dup)
            row["ii_excluded_rescued_in_shared_range"] = len(in_shared)
            row["ii_denominator"] = len(fails) - len(dup) - len(in_shared)
            row["ii_rescued"] = (
                len(res) - len(in_shared) - sum(1 for r, _ in res if r["model_quote"] in exq)
            )
        out[name] = row
    out["_baseline_N0"] = {
        "kept_locatable": n0_kept_loc,
        "kept_mutated_still_located": len(n0_hits),
        "hit_shapes": dict(collections.Counter(n0_hits)),
    }
    return out


# ========================================================================================================== self-check
def selfcheck_readings(cap: Capture, seen_file: Path | None = None) -> dict[str, Any]:
    """The design-half readings, keyed as ``selfcheck-expected.json``. DESIGN HALF ONLY (+ p12's structural counts and
    the seen-draw positions' seq parity)."""
    from oi334.n1b_rule import n1, n1_scoped

    from km.ingest.formula_density import formula_line_share

    cids = half_chunk_ids(cap, "design")
    claims = claims_of(cap, "design")
    fails = claims_of(cap, "design", "grounding_failure")
    kept = claims_of(cap, "design", "kept")
    arms = score_arms(cap, fails, kept, cids, arm_names=("N0", "Nnaive", "N1", "N1b"))
    n1_norm = normalised(cap, n1, cids)
    n1b_norm = normalised(cap, n1_scoped, cids)
    n1_set = {id(r) for r, _ in rescues(fails, n1_norm)}
    n1b_res = rescues(fails, n1b_norm)
    all_fails = [r for r in cap.claims if r["outcome"] == "grounding_failure"]
    draw = seen_draw(cap)
    seen_odd = sum(1 for i in draw if cap.chunks[all_fails[i]["chunk_id"]]["seq"] % 2 == 1)
    src = "Then $P(A \\cap B) \\le P(A)$ for all A \\in \\mathcal{F}, and \\sum_i P(A_i) = 1 as n \\to \\infty."
    from km.evalx.ocr_normalize import delatex_units

    src = delatex_units(src)
    q = "P(A ∩ B) ≤ P(A) for all A ∈ F, and ∑_i P(A_i) = 1 as n → ∞."
    design_text = "\n".join(cap.chunks[c]["text"] for c in cids)
    r = {
        "capture_sha256": cap.sha256,
        "design_chunks": len(cids),
        "design_claims": len(claims),
        "design_fails": len(fails),
        "design_kept": len(kept),
        "fails_quote_has_unicode_math": sum(1 for x in fails if TEXQ.search(x["model_quote"])),
        "fails_quote_has_ellipsis": sum(
            1 for x in fails if "..." in x["model_quote"] or "…" in x["model_quote"]
        ),
        "rescued_N0": arms["N0"]["rescued"],
        "rescued_Nnaive": arms["Nnaive"]["rescued"],
        "rescued_N1": arms["N1"]["rescued"],
        "rescued_N1b": arms["N1b"]["rescued"],
        "N1b_subset_of_N1": all(id(x) in n1_set for x, _ in n1b_res),
        "N1b_not_in_N1": sum(1 for x, _ in n1b_res if id(x) not in n1_set),
        "kept_unlocatable_N0": arms["N0"]["kept_unlocatable_quote_and_Nquote"],
        "kept_unlocatable_Nnaive": arms["Nnaive"]["kept_unlocatable_quote_and_Nquote"],
        "kept_unlocatable_N1": arms["N1"]["kept_unlocatable_quote_and_Nquote"],
        "kept_unlocatable_N1b": arms["N1b"]["kept_unlocatable_quote_and_Nquote"],
        "both_sides_N0": arms["N0"]["both_sides_rescued_report_only"],
        "both_sides_Nnaive": arms["Nnaive"]["both_sides_rescued_report_only"],
        "both_sides_N1": arms["N1"]["both_sides_rescued_report_only"],
        "U_before": round(len(fails) / len(claims), 4),
        "U_after_N1b_offline_proxy": round((len(fails) - arms["N1b"]["rescued"]) / len(claims), 4),
        "fls_design_before": round(formula_line_share(design_text), 4),
        "fls_design_after_N1b": round(formula_line_share("\n".join(n1b_norm[c] for c in cids)), 4),
        "mutation_leaves_N1b_rescue_unchanged": sum(
            1 for x, _ in n1b_res if mutate(x["model_quote"])[0] == x["model_quote"]
        ),
        "false_rescue_control_N1": arms["N1"]["control_hits"],
        "false_rescue_control_N1b": arms["N1b"]["control_hits"],
        "locator_baseline_N0_kept_locatable": arms["_baseline_N0"]["kept_locatable"],
        "locator_baseline_N0_mutated_still_located": arms["_baseline_N0"][
            "kept_mutated_still_located"
        ],
        "locator_baseline_N1b_kept_locatable": arms["N1b"]["kept_locatable"],
        "locator_baseline_N1b_mutated_still_located": arms["N1b"]["kept_mutated_still_located"],
        "N1b_rescued_exact_find": arms["N1b"]["rescued_exact_find"],
        "N1b_rescued_tolerant_tier_only": arms["N1b"]["rescued_tolerant_tier_only"],
        "N1b_rescued_nonunique_exact": arms["N1b"]["rescued_nonunique_exact"],
        "control_permissive_known_worse_N1b": arms["N1b"]["control_permissive_known_worse"],
        "synthetic_known_better_N0_locates": _locate(src, q) is not None,
        "synthetic_known_better_N1_locates": _locate(n1(src), q) is not None,
        "seen_draw_k": len(draw),
        "seen_draw_heldout": seen_odd,
        "heldout_denominator_i": sum(
            1 for x in all_fails if cap.chunks[x["chunk_id"]]["seq"] % 2 == 1
        )
        - seen_odd,
        "criterion_both_ways": criterion_both_ways(arms, len(fails)),
    }
    for k, v in leak_counts(cap).items():
        r[f"leak_{k}"] = v
    r["_report_only_seen_file"] = seen_file_check(cap, draw, seen_file)
    return r


def seen_file_check(cap: Capture, draw: Sequence[int], seen_file: Path | None) -> dict[str, Any]:
    """Report-only: when the planner's local-only sample is present, its sha and how many of the re-derived draw's
    quotes occur in it (a boolean count; nothing printed). Absent in a worktree — reported as absent."""
    if seen_file is None or not Path(seen_file).is_file():
        return {"present": False}
    raw = Path(seen_file).read_bytes()
    text = raw.decode("utf-8", errors="replace")
    all_fails = [r for r in cap.claims if r["outcome"] == "grounding_failure"]
    return {
        "present": True,
        "sha256_matches": sha256_bytes(raw) == SEEN_FILE_SHA256,
        "draw_quotes_found": sum(1 for i in draw if all_fails[i]["model_quote"] in text),
    }


def compare_by_key(got: Mapping[str, Any], expected: Mapping[str, Any]) -> list[str]:
    """Every expected key must be present and EQUAL (keys starting ``_`` are report-only, never compared)."""
    bad = []
    for k, v in expected.items():
        if k.startswith("_"):
            continue
        if k not in got:
            bad.append(f"{k}: missing")
        elif got[k] != v:
            bad.append(f"{k}: got {got[k]!r} expected {v!r}")
    return bad


# =============================================================================================================== pins
def _code_names(code: types.CodeType) -> set[str]:
    names = set(code.co_names)
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            names |= _code_names(c)
    return names


def locator_fingerprint() -> str:
    """sha256 over the SOURCE of ``_locate_quote`` and the transitive closure of the module-level functions and constants
    it reads (regexes by pattern+flags, sets sorted). Moves when the production ladder moves, not on unrelated edits."""
    import km.claims.extract as ex

    parts: list[str] = []
    seen: set[tuple[str, str]] = set()

    def walk(mod: types.ModuleType, name: str) -> None:
        if (mod.__name__, name) in seen or not hasattr(mod, name):
            return
        seen.add((mod.__name__, name))
        obj = getattr(mod, name)
        tag = f"{mod.__name__}.{name}"
        if inspect.isfunction(obj):
            parts.append(f"def {tag}\n{inspect.getsource(obj)}")
            home = sys.modules.get(obj.__module__, mod)
            for n in sorted(_code_names(obj.__code__)):
                walk(home, n)
        elif isinstance(obj, re.Pattern):
            parts.append(f"re {tag} {obj.pattern!r} {obj.flags}")
        elif isinstance(obj, frozenset | set):
            parts.append(f"set {tag} {sorted(repr(x) for x in obj)}")
        elif isinstance(obj, str | int | float | bool | bytes | tuple):
            parts.append(f"const {tag} {obj!r}")

    walk(ex, "_locate_quote")
    return sha256_bytes("\n".join(sorted(parts)).encode("utf-8"))


def compute_pins() -> dict[str, Any]:
    from km.ingest.formula_density import TEX_TOKEN_RE

    return {
        "prereg_tag": PREREG_TAG,
        "n1b_rule_sha256": sha256_bytes((REPO / RULE_REL).read_bytes()),
        "tex_token_re_sha256": sha256_bytes(TEX_TOKEN_RE.pattern.encode("utf-8")),
        "locator_fingerprint_sha256": locator_fingerprint(),
        "selfcheck_expected_sha256": sha256_bytes((REPO / EXPECTED_REL).read_bytes()),
        "capture_pr": {"path": str(PR_CAPTURE), "sha256": sha256_bytes(PR_CAPTURE.read_bytes())}
        if PR_CAPTURE.is_file()
        else None,
        "capture_02fc8976": {
            "path": str(SHA_CAPTURE),
            "sha256": sha256_bytes(SHA_CAPTURE.read_bytes()),
        }
        if SHA_CAPTURE.is_file()
        else None,
    }


_PINS_RE = re.compile(
    r"<!-- PINS-BEGIN -->\s*```json\s*(\{.*?\})\s*```\s*<!-- PINS-END -->", re.DOTALL
)


def read_pins(text: str) -> dict[str, Any]:
    m = _PINS_RE.search(text)
    if not m:
        raise ValueError("no PINS block")
    return json.loads(m.group(1))


def prereg_tag_refusal(
    repo: Path = REPO, tag: str = PREREG_TAG, prereg_rel: str = PREREG_REL
) -> str | None:
    """The tag door (oi608's form): HEAD at or after ``tag``; the PREREG bytes equal the tagged bytes; no instrument path
    the tagged PREREG lists differs between the tag, HEAD and the working tree (an untracked file included)."""

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)

    d = git("describe", "--tags", "--match", tag)
    if d.returncode != 0 or not d.stdout.decode().strip().startswith(tag):
        return f"git describe does not show the PREREG tag {tag} (HEAD is not at or after it)"
    tagged = git("show", f"{tag}:{prereg_rel}")
    if tagged.returncode != 0:
        return f"{prereg_rel} is not in the tagged tree {tag}"
    if tagged.stdout != (repo / prereg_rel).read_bytes():
        return f"{prereg_rel} differs from its bytes at {tag}"
    try:
        paths = read_pins(tagged.stdout.decode("utf-8")).get("instrument_paths")
    except ValueError:
        paths = None
    if not paths or not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
        return f"the tagged {prereg_rel} lists no instrument_paths — the instrument is not pinned"
    for label, rng in (
        ("the tag and HEAD", (tag, "HEAD")),
        ("HEAD and the working tree", ("HEAD",)),
    ):
        diff = git("diff", "--quiet", *rng, "--", *paths)
        if diff.returncode == 1:
            return (
                f"an instrument path differs between {label} — a changed instrument needs a NEW tag"
            )
        if diff.returncode != 0:
            return f"git diff over the instrument paths failed (rc {diff.returncode})"
    st = git("status", "--porcelain", "--untracked-files=all", "--", *paths)
    if st.returncode != 0:
        return f"git status over the instrument paths failed (rc {st.returncode})"
    if st.stdout.strip():
        return "an untracked or modified file lies under an instrument path — a changed instrument needs a NEW tag"
    return None


def pins_refusal(prereg_pins: Mapping[str, Any], computed: Mapping[str, Any]) -> str | None:
    for k, v in computed.items():
        if prereg_pins.get(k) != v:
            return f"pin {k} moved: PREREG {prereg_pins.get(k)!r} != computed {v!r}"
    return None


# ================================================================================================================ leg
def leg_readings(pr: Capture, sha: Capture, seen_k: int = SEEN_K) -> dict[str, Any]:
    """The leg of record's readings (counts only). The held-out ceiling is computed BEFORE any arm scores.
    ``seen_k`` exists for synthetic fixtures only; ``cmd_leg`` uses the pinned SEEN_K."""
    all_fails = [r for r in pr.claims if r["outcome"] == "grounding_failure"]
    seen = {id(all_fails[i]) for i in seen_draw(pr, SEEN_SEED, seen_k)}
    fails = [r for r in claims_of(pr, "heldout", "grounding_failure") if id(r) not in seen]
    kept = claims_of(pr, "heldout", "kept")
    design_q = {r["model_quote"] for r in claims_of(pr, "design", "grounding_failure")}
    out: dict[str, Any] = {
        "heldout_failures_total": len(claims_of(pr, "heldout", "grounding_failure")),
        "heldout_seen_excluded": sum(
            1 for r in claims_of(pr, "heldout", "grounding_failure") if id(r) in seen
        ),
        "heldout_denominator_i": len(fails),
        "heldout_kept": len(kept),
        "ceiling_unicode_math_count": sum(1 for r in fails if TEXQ.search(r["model_quote"])),
    }
    out["ceiling_unicode_math_share"] = (
        round(out["ceiling_unicode_math_count"] / len(fails), 4) if fails else None
    )
    arms = score_arms(
        pr,
        fails,
        kept,
        half_chunk_ids(pr, "heldout"),
        shared_ranges=even_ranges(pr),
        excluded_quotes=design_q,
    )
    out["arms"] = arms
    n1b = arms["N1b"]
    out["reading_i"] = pass_rule(
        n1b["rescued"], len(fails), arms["Nnaive"]["rescued"], n1b["control_charged"]
    )
    out["reading_ii_report_only"] = {
        "rescued": n1b["ii_rescued"],
        "denominator": n1b["ii_denominator"],
        "rate": round(n1b["ii_rescued"] / n1b["ii_denominator"], 4)
        if n1b["ii_denominator"]
        else None,
        "below_floor": (n1b["ii_rescued"] / n1b["ii_denominator"] < PASS_FLOOR)
        if n1b["ii_denominator"]
        else None,
    }
    out["verdict"] = out["reading_i"]["verdict"]
    sfails = [r for r in sha.claims if r["outcome"] == "grounding_failure"]
    skept = [r for r in sha.claims if r["outcome"] == "kept"]
    out["arm_02fc8976_report_only"] = {
        "failures": len(sfails),
        "kept": len(skept),
        "ceiling_unicode_math_count": sum(1 for r in sfails if TEXQ.search(r["model_quote"])),
        "arms": score_arms(sha, sfails, skept, list(sha.chunks)),
    }
    return out


def _git_head() -> str:
    p = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, check=False
    )
    return p.stdout.decode().strip()


def cmd_selfcheck(out: Path | None) -> int:
    pr = load_capture(PR_CAPTURE)
    got = selfcheck_readings(pr, REPO / SEEN_FILE_REL)
    expected = json.loads((REPO / EXPECTED_REL).read_text(encoding="utf-8"))
    bad = compare_by_key(got, expected)
    res = {
        "head": _git_head(),
        "readings": got,
        "mismatches": bad,
        "selfcheck_equal": not bad,
        "criterion_ok": got["criterion_both_ways"]["ok"],
    }
    text = json.dumps(res, indent=1, ensure_ascii=False, sort_keys=True)
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "selfcheck.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if (not bad and res["criterion_ok"]) else 3


def cmd_leg(out: Path) -> int:
    if out.exists():
        print(f"REFUSE: run root {out} exists (the leg of record is scored ONCE, on a fresh root)")
        return 4
    why = prereg_tag_refusal()
    if why:
        print(f"REFUSE: {why}")
        return 4
    prereg_pins = read_pins((REPO / PREREG_REL).read_text(encoding="utf-8"))
    why = pins_refusal(prereg_pins, compute_pins())
    if why:
        print(f"REFUSE: {why}")
        return 4
    pr = load_capture(PR_CAPTURE)
    got = selfcheck_readings(pr, REPO / SEEN_FILE_REL)
    bad = compare_by_key(got, json.loads((REPO / EXPECTED_REL).read_text(encoding="utf-8")))
    if bad or not got["criterion_both_ways"]["ok"]:
        print(f"REFUSE: self-check not equal or criterion not OK both ways: {bad}")
        return 4
    out.mkdir(parents=True)
    head = _git_head()
    (out / "START.json").write_text(
        json.dumps({"head": head, "pins": prereg_pins}, indent=1) + "\n", encoding="utf-8"
    )
    res = leg_readings(pr, load_capture(SHA_CAPTURE))
    res["head"] = head
    res["selfcheck_equal"] = True
    text = json.dumps(res, indent=1, ensure_ascii=False, sort_keys=True)
    (out / "RESULT.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="oi334.side_a_leg", description=__doc__.split("\n")[0] if __doc__ else None
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pins")
    s = sub.add_parser("selfcheck")
    s.add_argument("--out", type=Path, default=None)
    g = sub.add_parser("leg")
    g.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "pins":
        print(json.dumps(compute_pins(), indent=1, sort_keys=True))
        return 0
    if a.cmd == "selfcheck":
        return cmd_selfcheck(a.out)
    return cmd_leg(a.out)


if __name__ == "__main__":
    raise SystemExit(main())
