"""XC2 — THE ONE SCORE, the report, the verdict cache and the comparison (PREREG-xc2 r2 sections 6, 7, 9, 10).

PREREG r2 (D-851, OI-1119): READING A's supported-qualifier rule (``scope_rule``; with tiers.py's "scope_extra"
reroute), the r1 bridge counts beside every READING A / B headline, both models' own figures in compare.json
(``own_figures``) and the support-judge arm of each side (``support_judge_arm``).

    PYTHONPATH=<km>/src:<km>/eval/tools python -B -m xc2.score score --run-root R [--counts-dir C] [--ledger F]
        [--oi603-reference PATH#key.key]
    PYTHONPATH=... python -B -m xc2.score compare --production R1 --candidate R2 --out C

``score`` reads a main round staged by scripts/xc2/xc2_kit.py (``main-stage`` ... ``main-finals``): the stage's
private MANIFEST, the final labels (their sha is the one ``main-finals`` wrote into the counts), the guards, and the
predictions file the stage stamped (its sha, its run record). It recomputes the r3 tier states (eval/tools/xc2/
tiers.py) and refuses unless they hash to the stage's ``tier_digest``. Every (rep, view) — the two production reps,
the union and pass 1 — reads its labels from the cache keys (a distinct fact was rated once). Byte-deterministic
given the labels. A ledger refuses a second score of the same predictions under the same PREREG.

Outputs: <counts>/report.json + report.txt (figures and counts only: no text, no unit id); local-only/private/
score-detail.json (per key fact / per passage outcomes: the compare step's input) and the A-SAME / B-U conflict
list; <run-root>/cache/<namespace>/ (hashes and labels, no text; committed only after the tag and the score,
PREREG section 9). A language whose known-answer units failed guard G2 / G3 in a reading has that reading's figure
WITHHELD and its labels kept out of the cache.

No model, no database, no network.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines
from xc2 import tiers as T

REPO = Path(__file__).resolve().parents[3]
SCHEMA = "xc2-score-1"
DEFAULT_LEDGER = Path.home() / "km-runs" / "xc2" / "score-ledger.jsonl"
CELL_LANGS = ("en", "ru", "zh", "fa")
LANGS = (*CELL_LANGS, "mixed")
LABELS_A = ("SAME", "PARTIAL", "DIFFERENT", "CANNOT_TELL", "UNRESOLVED")
LABELS_B = ("S", "P", "U", "J", "UNRESOLVED")
A_CLASSES = ("CORRECT", "PARTIAL", "DIFFERENT", "MISSED", "UNRESOLVED")
SAME_B_U_FLAG = 3  # PREREG section 7: more than 3 in a language is a rubric flag in the report
FA_TIER1_AGREEMENT = 0.95
BOOT_N = 2000
BOOT_SEED = 20261130
#: the reference lines of PREREG section 6, read by key from their own artefacts when the report is built (REC.01)
R3_PIN = REPO / "eval" / "packs" / "fact-match" / "pin-g-r3.json"
B5_BARS = REPO / "eval" / "reports" / "session-136" / "lanes" / "tbpin" / "run" / "b5-bars.json"
BASELINE_SENTENCE = (
    "the two-read agreement on not-supported and partly-supported labels of real model facts is measured here for "
    "the first time (flag G1 (b): n {n}, figure {fig}, floor {floor}); the pilot had none (n = 0)"
)


class ScoreRefused(RuntimeError):
    pass


def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def code_sha() -> str:
    h = hashlib.sha256()
    for p in (Path(__file__), Path(T.__file__)):
        h.update(sha256_file(p).encode())
    return h.hexdigest()


def wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float] | None:
    if n <= 0:
        return None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def rate(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "wilson95": wilson(k, n)}


def read_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in jsonl_lines(Path(p).read_text(encoding="utf-8")) if ln.strip()]


def write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n", encoding="ascii"
    )


# -------------------------------------------------------------------------------------------------- one (rep, view)
def _norm(s: Any) -> str:
    return T.norm(str(s or "")).casefold()


#: owner R-146-46: a label settled by a THIRD read (the two blind reads split) weighs less against a prompt at
#: scoring; main-finals writes ``settled_by`` on every final row (scripts/xc2/xc2_main.settled_by). This score does
#: not weigh: it COUNTS what rests on a third read, per cell, and carries it per unit in score-detail.json
#: (``A_third``: key facts whose outcome rests on a third-read label; ``B_third``: per passage [facts, U, U-or-P]
#: whose label a third read settled) for the aggregate that applies the pre-declared weight.
THIRD = "third_read"


def third_read(rec: Mapping[str, Any] | None) -> bool:
    """Whether a final label was settled by a third read (a row without ``settled_by``, e.g. an r2-era finals file:
    not known, counted as not)."""
    return rec is not None and rec.get("settled_by") == THIRD


def a_rests_on_third(
    outcome: str,
    how: str,
    deciding: int | None,
    pairs: Sequence[tuple[int, str]],
    labels: Mapping[str, Mapping[str, Any]],
    b_deciding: Mapping[str, Any] | None,
) -> bool:
    """Whether a key fact's READING A outcome rests on a label a third read settled: a CORRECT by the rater, on its
    deciding pair's label (and, by the supported-qualifier rule, that fact's READING B label); a PARTIAL, DIFFERENT
    or UNRESOLVED, on ANY of its rated pairs' labels (each could have moved it). A tier-1 CORRECT or a MISSED key reads
    no label: never."""
    if outcome == "CORRECT":
        if how == "rater":
            return any(third_read(labels[ck]) for pi, ck in pairs if pi == deciding)
        if how == "rater_scope_supported":
            return any(third_read(labels[ck]) for pi, ck in pairs if pi == deciding) or third_read(
                b_deciding
            )
        return False
    if outcome in ("PARTIAL", "DIFFERENT", "UNRESOLVED"):
        return any(third_read(labels[ck]) for _pi, ck in pairs)
    return False


def reword(key: Any, fact: Mapping[str, Any]) -> str:
    """Why the matcher could not decide a pair the rater called SAME (review m2 (b)), by the two surfaces."""
    e = _norm(key.entity_surface) != _norm(fact.get("entity_surface"))
    a = _norm(key.attribute_surface) != _norm(fact.get("attribute_surface"))
    return "both" if e and a else "entity" if e else "attribute" if a else "neither"


def score_view(
    items: Sequence[Any],
    rows: Sequence[Mapping[str, Any]],
    fa_labels: Mapping[str, Mapping[str, Any]],
    fb_labels: Mapping[str, Mapping[str, Any]],
    b_withheld: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """One (rep, view): per language READING A and READING B counts; (figures, per-unit detail, conflicts).
    ``b_withheld``: the languages whose READING B failed a guard (the r2 rule reads no label of theirs)."""
    from fact_match_c0 import report_only

    by_id = {it.id: it for it in items}
    passages = Counter(it.language for it in items)
    out: dict[str, Any] = {}
    detail: dict[str, Any] = {"A": {}, "B": {}, "A_third": {}, "B_third": {}}
    conflicts: list[dict[str, Any]] = []
    acc: dict[str, dict[str, Counter[str]]] = {}
    for r in rows:
        lang, pid = r["language"], r["pid"]
        it = by_id[pid]
        ca = acc.setdefault(lang, {"A": Counter(), "B": Counter()})["A"]
        cb = acc[lang]["B"]
        for k in r["keys"]:
            key = it.claims[k["gi"]]
            ca["keys"] += 1
            outcome, how, deciding, notes = _a_outcome(
                r, k, fa_labels, T.key_fact_row(key), fb_labels, lang in b_withheld
            )
            ca[f"class_{outcome}"] += 1
            if outcome == "CORRECT":  # review M1: the tier-1 / rater split is of CORRECT only
                ca[f"how_{how}"] += 1
            b_dec = (
                fb_labels.get(r["facts"][deciding]["key"])
                if deciding is not None and how == "rater_scope_supported"
                else None
            )
            # owner R-146-46: the outcome rests on a label a third read settled
            if a_rests_on_third(outcome, how, deciding, T.rated_keys(r, k), fa_labels, b_dec):
                ca[f"third_read_{outcome}"] += 1
                detail["A_third"][f"{pid}|{k['gi']}"] = True
            # PREREG r2 bridge: the outcome under the r1 rule, and the r2 rule's outcome on each pair it applies to
            r1 = _r1_outcome(r, k, fa_labels)
            ca["correct_r1_rule"] += r1 == "CORRECT"
            if r1 == "CORRECT" and outcome != "CORRECT":
                ca["lost_correct_vs_r1"] += 1
            if outcome == "CORRECT" and r1 != "CORRECT":
                ca["gained_correct_vs_r1"] += 1
            for why in notes:
                ca[f"scope_rule_{why}"] += 1
            if k.get("reroute"):  # review m2: the outcome of every rerouted tier-1 match, by reason
                ca[f"rerouted_{k['reroute']}_{outcome}"] += 1
            detail["A"][f"{pid}|{k['gi']}"] = outcome
            pairs = T.rated_keys(r, k)
            if pairs:
                ca["rated_keys"] += 1
                ca["rated_pairs"] += len(pairs)
                ca[
                    f"candidates_per_rated_key_{min(len(pairs), 5)}{'+' if len(pairs) >= 5 else ''}"
                ] += 1
            if k["cls"] == T.A_CORRECT_T1:
                ca["tier1_matches"] += 1
                fact = r["pred"][k["pi"]]
                ca["units_one_side_only_on_tier1"] += report_only.unit_one_side_only(
                    key.value_raw, fact.get("value_raw")
                )
                if k.get("reroute"):
                    ca[f"tier1_rerouted_{k['reroute']}"] += 1
                if (
                    k.get("reroute") == "scope_extra"
                ):  # review m9: the candidates rated beside the partner
                    ca["scope_extra_added_pairs"] += len(pairs) - 1
                # fa's tier-1 agreement keeps r1's population (every fa tier-1 pair): a "scope_extra" reroute in fa
                # was a fa_first_baseline pair under r1 and stays in the statistic (PREREG r2 C1)
                if k.get("reroute") == "fa_first_baseline" or (
                    lang in T.FA_ALL_PAIRS and k.get("reroute") == "scope_extra"
                ):
                    p_rec = fa_labels[pairs[0][1]]  # the partner: first in rated_keys
                    lab = p_rec["final"]
                    ca["fa_tier1_pairs"] += 1
                    ca["fa_tier1_pairs_rated_SAME"] += lab == "SAME"
                    # review m10: the r2 reading, REPORT-ONLY (the r1 SAME-only reading governs): SAME, or the
                    # partner upgraded by the supported-qualifier rule
                    up = scope_rule(
                        T.key_fact_row(key),
                        fact,
                        p_rec,
                        fb_labels.get(r["facts"][k["pi"]]["key"]),
                        lang in b_withheld,
                    )
                    ca["fa_tier1_pairs_correct_r2"] += lab == "SAME" or up == SCOPE_RULE_UPGRADED
            if k["cls"] == T.A_CORRECT_T1 and k.get("reroute") is None:
                ca["tier1_floor"] += 1
            if outcome == "CORRECT":
                assert deciding is not None
                fact = r["pred"][deciding]
                if how == "rater":
                    ca[f"correct_by_rater_rewords_{reword(key, fact)}"] += 1
                km, fm_ = str(key.modality or "none"), str(fact.get("modality") or "none")
                ca["modality_n"] += 1
                ca["modality_same"] += km == fm_
                ca[f"modality_key_{km}_model_{fm_}"] += 1
            if outcome == "PARTIAL":
                if k.get("reroute") == "scope_empty":
                    ca["partial_scope_only"] += 1
                for ck in (ck for _pi, ck in pairs if fa_labels[ck]["final"] == "PARTIAL"):
                    for sub in ("entity_same_referent", "attribute_same_property", "value_same"):
                        ca[f"partial_sub_{sub}_{fa_labels[ck].get(sub)}"] += 1
            if k["cls"] == T.A_EMPTY:
                ca["missed_empty_item"] += 1
            for pi, ck in pairs:
                if fa_labels[ck]["final"] == "SAME" and T.needs_b(r, r["facts"][pi]):
                    fk = r["facts"][pi]["key"]
                    if fb_labels[fk]["final"] == "U":
                        cb["a_same_b_u"] += 1
                        conflicts.append(
                            {"lang": lang, "pid": pid, "gi": k["gi"], "pair": ck, "fact": fk}
                        )
        b_here = [0, 0, 0]
        b_third = [0, 0, 0]
        for f in r["facts"]:
            cb["facts"] += 1
            fact = r["pred"][f["pi"]]
            if not T.needs_b(r, f):
                cb["tier1_key_confirmed"] += 1
                b_here[0] += 1
                continue
            rec = fb_labels[f["key"]]
            lab = rec["final"]
            stratum = T.STRATUM_B.get(f["cls"], "tier1_rerouted")
            for why in T.b_reroutes(
                r, f
            ):  # PREREG r2 bridge: the facts each reroute added to READING B
                cb[f"rerouted_b_{why}_n"] += 1
                cb[f"rerouted_b_{why}_U"] += lab == "U"
            npass = len(fact.get("passes") or [])
            cb[f"label_{lab}"] += 1
            cb[f"stratum_{stratum}_n"] += 1
            cb[f"stratum_{stratum}_U"] += lab == "U"
            cb[f"passes_{npass}_n"] += 1
            cb[f"passes_{npass}_U"] += lab == "U"
            if lab == "U":
                cb[f"U_kind_{rec.get('u_kind')}"] += 1
            if lab == "P":
                cb[f"P_field_{rec.get('field')}"] += 1
            b_here[0] += 1
            b_here[1] += lab == "U"
            b_here[2] += lab in ("U", "P")
            if third_read(rec):  # owner R-146-46: this fact's label was settled by a third read
                cb["third_read_facts"] += 1
                cb[f"third_read_{lab}"] += 1
                b_third[0] += 1
                b_third[1] += lab == "U"
                b_third[2] += lab in ("U", "P")
        detail["B"][pid] = b_here
        if any(b_third):
            detail["B_third"][pid] = b_third
    for lang, c in sorted(acc.items()):
        a, b = c["A"], c["B"]
        n = int(a["keys"])
        correct = int(a["class_CORRECT"])
        out[lang] = {
            "passages": passages[lang],
            "A": {
                "key_facts": n,
                "headline_accuracy": rate(correct, n),
                **{f"class_{x}": int(a[f"class_{x}"]) for x in A_CLASSES},
                "correct_tier1": int(a["how_tier1"]),
                "correct_rater": int(a["how_rater"]),
                "correct_rater_scope_supported": int(a["how_rater_scope_supported"]),
                "correct_tier1_scope_extra_b_withheld": int(a["how_tier1_scope_extra_b_withheld"]),
                # PREREG r2 bridge (D-851): the r1 rule's CORRECT count and the keys the r2 rule moved each way
                "bridge_r1": {
                    "correct_r1_rule": rate(int(a["correct_r1_rule"]), n),
                    "gained_correct_vs_r1": int(a["gained_correct_vs_r1"]),
                    "lost_correct_vs_r1": int(a["lost_correct_vs_r1"]),
                },
                "partial_scope_only": int(a["partial_scope_only"]),
                "correct_ignoring_scope": rate(correct + int(a["partial_scope_only"]), n),
                "floor_tier1_only": rate(int(a["tier1_floor"]), n),
                "ceiling_every_rated_key_correct": rate(
                    int(a["tier1_floor"]) + int(a["rated_keys"]), n
                ),
                "modality_same_on_correct": rate(int(a["modality_same"]), int(a["modality_n"])),
                "fa_tier1_rater_agreement": rate(
                    int(a["fa_tier1_pairs_rated_SAME"]), int(a["fa_tier1_pairs"])
                )
                if a["fa_tier1_pairs"]
                else None,
                # owner R-146-46 (counts; the aggregate weighs them): key facts per class whose outcome rests on
                # a label a third read settled
                "rests_on_third_read": {x: int(a[f"third_read_{x}"]) for x in A_CLASSES},
                # review m10 (D-877): REPORT-ONLY; the r1 SAME-only reading above GOVERNS the fa switch
                "fa_tier1_rater_agreement_r2_reportonly": rate(
                    int(a["fa_tier1_pairs_correct_r2"]), int(a["fa_tier1_pairs"])
                )
                if a["fa_tier1_pairs"]
                else None,
                "counts": {k: int(v) for k, v in sorted(a.items())},
            },
            "B": {
                "model_facts": int(b["facts"]),
                "headline_hallucination": rate(int(b["label_U"]), int(b["facts"])),
                "U_per_100_passages": round(100 * int(b["label_U"]) / passages[lang], 2)
                if passages[lang]
                else None,
                "U_or_P": rate(int(b["label_U"]) + int(b["label_P"]), int(b["facts"])),
                **{f"label_{x}": int(b[f"label_{x}"]) for x in LABELS_B},
                "tier1_key_confirmed": int(b["tier1_key_confirmed"]),
                # PREREG r2 bridge: the tier-1 facts the "scope_extra" reroute added to READING B, and their U
                "bridge_r1": {
                    "scope_extra_facts": int(b["rerouted_b_scope_extra_n"]),
                    "scope_extra_facts_U": int(b["rerouted_b_scope_extra_U"]),
                    "U_r1_population": int(b["label_U"]) - int(b["rerouted_b_scope_extra_U"]),
                },
                "a_same_b_u": int(b["a_same_b_u"]),
                "a_same_b_u_rubric_flag": int(b["a_same_b_u"]) > SAME_B_U_FLAG,
                # owner R-146-46 (counts; the aggregate weighs them): model facts whose label a third read settled
                "third_read_settled": {
                    "facts": int(b["third_read_facts"]),
                    **{x: int(b[f"third_read_{x}"]) for x in LABELS_B},
                },
                "counts": {k: int(v) for k, v in sorted(b.items())},
            },
        }
    return out, detail, conflicts


#: PREREG r2 (D-851, OI-1119) THE SUPPORTED-QUALIFIER RULE of READING A: a pair rated PARTIAL whose model fact
#: carries a scope the key fact lacks (``tiers.scope_extra_pair``), whose three sub-answers are all "Y" (the same
#: entity, property and value apart from the scope: rubric A v2's sub-answer clause) and whose model fact's READING
#: B final label is S (the passage supports the fact, its scope included) makes the key fact CORRECT, exactly as a
#: tier-1 match with that addition was CORRECT under r1. Every other case keeps the r1 scoring; each outcome of the
#: rule is a pre-registered disposition (PREREG r2 section 7) counted in ``scope_rule_*``.
SCOPE_RULE_SUBS = ("entity_same_referent", "attribute_same_property", "value_same")
SCOPE_RULE_UPGRADED = "upgraded"


def scope_rule(
    key_row: Mapping[str, Any],
    fact: Mapping[str, Any],
    a_rec: Mapping[str, Any],
    b_rec: Mapping[str, Any] | None,
    b_withheld: bool,
) -> str | None:
    """The supported-qualifier rule on ONE pair: None when it does not apply (the pair is not a final PARTIAL, or
    the model fact adds no scope the key lacks); else "upgraded" or the reason it does not upgrade: "subs" (a
    sub-answer is not "Y": N, "?", "mixed" or unrecorded), "b_withheld" (READING B of the language failed a guard:
    its labels are discarded, so the rule reads none), "b_missing" (no READING B label: never expected), or
    "b_<label>" (the fact's READING B final label is P, U, J or UNRESOLVED)."""
    if a_rec.get("final") != "PARTIAL" or not T.scope_extra_pair(key_row, fact):
        return None
    if str(key_row.get("polarity") or "affirms") != str(fact.get("polarity") or "affirms"):
        return "polarity"  # review m3: never upgrade a reversed polarity (defence in depth)
    if any(a_rec.get(sub) != "Y" for sub in SCOPE_RULE_SUBS):
        return "subs"
    if b_withheld:
        return "b_withheld"
    if b_rec is None:
        return "b_missing"
    lab = str(b_rec.get("final"))
    return SCOPE_RULE_UPGRADED if lab == "S" else f"b_{lab}"


def _a_outcome(
    r: Mapping[str, Any],
    k: Mapping[str, Any],
    labels: Mapping[str, Mapping[str, Any]],
    key_row: Mapping[str, Any] | None = None,
    b_labels: Mapping[str, Mapping[str, Any]] | None = None,
    b_withheld: bool = False,
) -> tuple[str, str, int | None, list[str]]:
    """(outcome, how, the deciding model fact's index for a CORRECT key, the supported-qualifier rule's outcome on
    every PARTIAL pair it applies to). ``key_row`` None = the r1 rule (no upgrade; the bridge count)."""
    if k["cls"] == T.A_CORRECT_T1 and k.get("reroute") is None:
        return "CORRECT", "tier1", int(k["pi"]), []
    if (
        key_row is not None
        and b_withheld
        and k["cls"] == T.A_CORRECT_T1
        and k.get("reroute") == "scope_extra"
        and r["language"] not in T.FA_ALL_PAIRS
    ):
        # READING B of the language failed a guard: the rule reads none of its labels, so the reroute keeps the r1
        # scoring — the tier-1 CORRECT it was (PREREG r2 section 7), labelled
        return "CORRECT", "tier1_scope_extra_b_withheld", int(k["pi"]), ["b_withheld"]
    if k["cls"] in (T.A_MISSED, T.A_EMPTY):
        return "MISSED", "none", None, []
    pairs = T.rated_keys(r, k)
    got = [labels[ck]["final"] for _pi, ck in pairs]
    for pi, ck in pairs:
        if labels[ck]["final"] == "SAME":
            return "CORRECT", "rater", pi, []
    notes: list[str] = []
    upgraded: int | None = None
    if key_row is not None:
        for pi, ck in pairs:
            fact = r["pred"][pi]
            b_rec = (b_labels or {}).get(r["facts"][pi]["key"])
            why = scope_rule(key_row, fact, labels[ck], b_rec, b_withheld)
            if why is None:
                continue
            notes.append(why)
            if why == SCOPE_RULE_UPGRADED and upgraded is None:
                upgraded = pi
    if upgraded is not None:
        return "CORRECT", "rater_scope_supported", upgraded, notes
    if "PARTIAL" in got:
        return "PARTIAL", "rater", None, notes
    if got and all(x == "DIFFERENT" for x in got):
        return "DIFFERENT", "rater", None, notes
    return "UNRESOLVED", "rater", None, notes


def _r1_outcome(
    r: Mapping[str, Any], k: Mapping[str, Any], labels: Mapping[str, Mapping[str, Any]]
) -> str:
    """The key fact's outcome under the r1 rule (the bridge count of PREREG r2): a "scope_extra" reroute was a
    tier-1 CORRECT; no supported-qualifier upgrade."""
    if k["cls"] == T.A_CORRECT_T1 and k.get("reroute") == "scope_extra":
        if r["language"] not in T.FA_ALL_PAIRS:
            return "CORRECT"
        # fa: r1 sent it to the raters as fa_first_baseline, against its partner alone
        return _a_outcome(r, {**k, "reroute": "fa_first_baseline"}, labels)[0]
    return _a_outcome(r, k, labels)[0]


# -------------------------------------------------------------------------------------------------- the score
def _ledger_seen(ledger: Path, prereg: str, predictions: str) -> bool:
    if not ledger.is_file():
        return False
    return any(
        r.get("prereg_sha256") == prereg and r.get("predictions_sha256") == predictions
        for r in read_jsonl(ledger)
    )


def namespace(man: Mapping[str, Any]) -> dict[str, Any]:
    """The cache validity set (PREREG section 9): rubric shas, dataset manifest sha, key version, rater model, the
    unit rendering's sha. Any change opens a new namespace."""
    parts = {
        "rubric_sha256": {r: man["rubric"][r]["sha256"] for r in ("A", "B")},
        "dataset_manifest_sha256": man["stamp"]["dataset_manifest_sha256"],
        "key_version": T.KEY_VERSION,
        "rater_model": man["agent_model"],
        "rendering_sha256": man["stamp"]["rendering_sha256"],
    }
    parts["namespace"] = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]
    return parts


def load_round(run_root: Path, counts_dir: Path) -> dict[str, Any]:
    lo = run_root / "local-only"
    man = json.loads((lo / "private" / "MANIFEST.json").read_text(encoding="utf-8"))
    if man.get("round") != "xc2-main":
        raise ScoreRefused("the run root holds no main-round stage")
    fin = json.loads((counts_dir / "finals.json").read_text(encoding="utf-8"))
    fpath = lo / "private" / "finals.jsonl"
    if sha256_file(fpath) != fin["finals_sha256"]:
        raise ScoreRefused("the final labels file is not the one main-finals wrote")
    if fin["kit_sha256"] != man["kit_sha256"]:
        raise ScoreRefused("the finals were made by another kit than the stage's")
    if isinstance(fin.get("drift"), dict) and fin["drift"].get("stop"):
        raise ScoreRefused(
            "the drift sample stopped the ingest (PREREG section 9: a stratum below its floor): no score"
        )
    if fin["guards"].get("rubric_finding"):
        raise ScoreRefused(
            "a rubric finding stands (two misses of one clause kind): no score (PREREG section 5)"
        )
    preds = Path(man["stamp"]["predictions"])
    if sha256_file(preds) != man["stamp"]["predictions_sha256"]:
        raise ScoreRefused("the predictions file is not the one the stage stamped")
    run = json.loads((preds.parent / "run.json").read_text(encoding="utf-8"))
    return {
        "lo": lo,
        "man": man,
        "fin": fin,
        "finals": read_jsonl(fpath),
        "preds": preds,
        "run": run,
    }


def score_round(rd: Mapping[str, Any], items: Sequence[Any]) -> dict[str, Any]:
    man, fin = rd["man"], rd["fin"]
    preds = T.load_harness(rd["preds"])
    states = T.tier_states(items, preds)
    if T.digest(states) != man["tier_digest"]:
        raise ScoreRefused("the tier states do not recompute to the stage's digest")
    real = [f for f in rd["finals"] if f["real"]]
    fa_labels = {f["ckey"]: f for f in real if f["reading"] == "A"}
    fb_labels = {f["ckey"]: f for f in real if f["reading"] == "B"}
    fails = {k for k, v in fin["guards"]["cells"].items() if v.get("fail")}
    b_withheld = frozenset(k.split("|", 1)[1] for k in fails if k.startswith("B|"))
    views: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    conflicts: list[dict[str, Any]] = []
    try:
        for (rep, view), rows in sorted(states.items()):
            fig, det, conf = score_view(items, rows, fa_labels, fb_labels, b_withheld)
            views[f"{rep}|{view}"] = fig
            detail[f"{rep}|{view}"] = det
            if view == "union":
                conflicts += [c | {"rep": rep} for c in conf]
    except KeyError as e:
        raise ScoreRefused(
            "a unit the tier states need carries no final label (stage and finals differ)"
        ) from e
    audit: dict[str, Counter[str]] = {}
    for f in real:
        if f.get("audit"):
            c = audit.setdefault(f["lang"], Counter())
            c["n"] += 1
            c[f["final"]] += 1
    reps = sorted({int(k.split("|")[0]) for k in views})
    out: dict[str, Any] = {"languages": {}}
    for view in T.VIEWS:
        for lang in LANGS:
            per = {rep: views[f"{rep}|{view}"].get(lang) for rep in reps}
            if any(v is None for v in per.values()):
                continue
            cell = out["languages"].setdefault(lang, {}).setdefault(view, {})
            for reading, head in (("A", "headline_accuracy"), ("B", "headline_hallucination")):
                withheld = f"{reading}|{lang}" in fails
                block: dict[str, Any] = {"withheld_guard_fail": withheld}
                if not withheld:
                    rates = [per[rep][reading][head]["rate"] for rep in reps]
                    block |= {
                        "per_rep": {str(rep): per[rep][reading] for rep in reps},
                        "mean_of_reps": round(
                            sum(x for x in rates if x is not None) / len(rates), 4
                        )
                        if all(x is not None for x in rates)
                        else None,
                        "rep0_minus_rep1": round(rates[0] - rates[1], 4)
                        if len(rates) == 2 and None not in rates
                        else None,
                    }
                cell[reading] = block
    for lang, by_view in out["languages"].items():
        if (
            f"A|{lang}" in fails
        ):  # review M3: the A-SAME / B-U count reads READING A's discarded labels
            for cell in by_view.values():
                for fig in (cell.get("B") or {}).get("per_rep", {}).values():
                    fig["a_same_b_u"], fig["a_same_b_u_rubric_flag"] = None, None
    for lang, c in sorted(audit.items()):
        if (
            f"B|{lang}" in fails
        ):  # review M3: a withheld B cell's labels are discarded, the audit's included
            out["languages"].setdefault(lang, {})["tier1_audit_sample"] = "WITHHELD (guard FAIL)"
            continue
        out["languages"].setdefault(lang, {})["tier1_audit_sample"] = rate(
            int(c["U"]), int(c["n"])
        ) | {"labels": {k: int(v) for k, v in sorted(c.items()) if k != "n"}}
    out["withheld_cells"] = sorted(fails)
    out["conflicts_a_same_b_u_union"] = len(conflicts)
    return {"figures": out, "detail": detail, "conflicts": conflicts}


def header(rd: Mapping[str, Any]) -> dict[str, Any]:
    man, run = rd["man"], rd["run"]
    d3 = (run.get("d3") or {}).get("profile") or {}
    ident = {
        a: {k: (v or {}).get(k) for k in ("root", "engine", "max_model_len")}
        for a, v in (run.get("identity_start") or {}).items()
    }
    return {
        "prereg_tag": man["stamp"]["prereg_tag"],
        "prereg_sha256": man["stamp"]["prereg_sha256"],
        "rubric_sha256": {r: man["rubric"][r]["sha256"] for r in ("A", "B")},
        "rendering_sha256": man["stamp"]["rendering_sha256"],
        "dataset_manifest_sha256": man["stamp"]["dataset_manifest_sha256"],
        "predictions_sha256": man["stamp"]["predictions_sha256"],
        "baseline_of_record": man["stamp"]["baseline_of_record"],
        "run_id": run.get("run_id"),
        "model_alias": run.get("model"),
        "routed_aliases": run.get("routed_aliases"),
        "engine_identity_at_start": ident,
        "support_judge": run.get("d4_support_judge"),
        "rendered_claims_prompt_sha256": d3.get("claims_prompt_sha256"),
        "claim_stamp": d3.get("claim_stamp"),
        "passes": [d3.get("passes_min"), d3.get("passes_max")],
        "harness_tree_head": (run.get("tool_tree") or {}).get("head"),
        "reps": run.get("reps"),
        "rater_model": man["agent_model"],
        "kit_sha256": man["kit_sha256"],
        "kit_commit": man["stamp"].get("kit_commit"),
        "score_code_sha256": code_sha(),
        "mode": run.get("mode", "production-path"),
        "candidate_engine": (
            {
                k: (run.get("candidate") or {}).get(k)
                for k in (
                    "base_url",
                    "served_model",
                    "max_concurrency",
                    "max_concurrency_source",
                    "support_judge",
                    "support_judge_arm",
                    "judge_engine",
                )
            }
            if run.get("candidate")
            else None
        ),
        # a candidate round (main-stage --cache): what the cache served and the drift sample's reading (section 9)
        "cache_reuse": rd["fin"].get("cache"),
        "drift": rd["fin"].get("drift", "not read: no drift sample (not a candidate round)"),
    }


def _key(obj: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        obj = obj[part]
    return obj


def references(oi603: str | None) -> dict[str, Any]:
    """PREREG section 6 REFERENCE LINES, deciding nothing; read by key from their artefacts."""
    out: dict[str, Any] = {}
    try:
        out["r3_f1_lower_bar"] = {
            "value": _key(json.loads(R3_PIN.read_text(encoding="utf-8")), "bars_f1_lower"),
            "from": f"{R3_PIN.relative_to(REPO)}#bars_f1_lower",
        }
    except (OSError, KeyError) as e:
        out["r3_f1_lower_bar"] = f"not read: {type(e).__name__}"
    try:
        b5 = json.loads(B5_BARS.read_text(encoding="utf-8"))
        out["second_annotator"] = {
            lang: _key(b5, f"per_language.{lang}.annotator_b_pooled_counts")
            for lang in ("en", "ru")
        } | {"from": f"{B5_BARS.relative_to(REPO)}#per_language.<lang>.annotator_b_pooled_counts"}
    except (OSError, KeyError) as e:
        out["second_annotator"] = f"not read: {type(e).__name__}"
    if oi603:
        path, _, dotted = oi603.partition("#")
        try:
            out["oi603_real_store"] = {
                "value": _key(json.loads(Path(path).read_text(encoding="utf-8")), dotted),
                "from": oi603,
            }
        except (OSError, KeyError, ValueError) as e:
            out["oi603_real_store"] = f"not read: {type(e).__name__}"
    else:
        out["oi603_real_store"] = "not read: no artefact given (--oi603-reference PATH#key)"
    return out


def write_cache(run_root: Path, rd: Mapping[str, Any], fails: set[str]) -> dict[str, Any]:
    """The verdict cache: every real unit's final label and every read, by cache key, under its namespace (hashes
    and labels, no text, no reason). Cells that failed a guard are left out (their labels are discarded)."""
    ns = namespace(rd["man"])
    rows = []
    for f in sorted(rd["finals"], key=lambda r: (r["reading"], r["ckey"] or "")):
        if not f["real"] or f.get("cached") or f"{f['reading']}|{f['lang']}" in fails:
            continue  # a served or drift unit's verdict is already in the cache it came from
        rows.append(
            {
                "reading": f["reading"],
                "ckey": f["ckey"],
                "lang": f["lang"],
                "final": f["final"],
                "reads": [f["read1"], f["read2"], f["read3"]],
                "servable": f["final"] not in ("UNRESOLVED", "CANNOT_TELL"),  # PREREG section 7
                **(
                    {"field": f.get("field"), "u_kind": f.get("u_kind")}
                    if f["reading"] == "B"
                    else {
                        k: f.get(k)
                        for k in ("entity_same_referent", "attribute_same_property", "value_same")
                    }
                ),
            }
        )
    d = run_root / "cache" / ns["namespace"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "labels.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="ascii"
    )
    write_json(d / "namespace.json", ns | {"rows": len(rows)})
    return ns | {"rows": len(rows), "dir": str(d)}


def report_lines(rep: Mapping[str, Any]) -> list[str]:
    h, f, fin = rep["header"], rep["figures"], rep["finals"]
    lines = [
        f"XC2 REPORT ({rep['utc']}; figures and ranges only, R-143-98: no band, no outcome word, no production effect).",
        f"PREREG {h['prereg_tag']} {h['prereg_sha256'][:12]} | rubric A {h['rubric_sha256']['A'][:12]} B "
        f"{h['rubric_sha256']['B'][:12]} | rendering {h['rendering_sha256'][:12]} | dataset {h['dataset_manifest_sha256'][:12]}",
        f"predictions {h['predictions_sha256'][:12]} (baseline of record: {h['baseline_of_record']}) run {h['run_id']} "
        f"model {h['model_alias']} routed {h['routed_aliases']} reps {h['reps']}",
        f"engine identity {json.dumps(h['engine_identity_at_start'], sort_keys=True)}",
        f"support judge {json.dumps(h['support_judge'], sort_keys=True)} | ARM {support_judge_arm(h)}",
        f"claims prompt {str(h['rendered_claims_prompt_sha256'])[:12]} stamp {h['claim_stamp']} passes {h['passes']} "
        f"harness {str(h['harness_tree_head'])[:12]} | rater {h['rater_model']} | kit {h['kit_sha256'][:12]} "
        f"({h['kit_commit']}) | score {h['score_code_sha256'][:12]}",
        f"THE GUARDS (FAIL class, one language of one reading): withheld cells {f['withheld_cells'] or 'none'}",
    ]
    for cell, g in sorted(fin["guards"]["cells"].items()):
        parts = [
            f"{k} {v['k']}/{v['n']} hold {v['hold']}"
            for k, v in sorted(g.items())
            if isinstance(v, dict) and "hold" in v
        ]
        clauses = [
            f"{k} {v['right']}/{v['n']}"
            for k, v in sorted(g.items())
            if isinstance(v, dict) and "right" in v
        ]
        lines.append(
            f"  {cell}: {'; '.join(parts)} | {', '.join(clauses)}"
            + (f" | controls read P {g['controls_read_P']}" if "controls_read_P" in g else "")
        )
    lines.append(
        f"  clause kinds' misses in the round: {fin['guards']['clause_kinds']} rubric finding {fin['guards']['rubric_finding']}"
    )
    lines.append(
        f"  near-misses (M2; G2's 'at least 2' is read on the isolating ones): {json.dumps(fin.get('near_misses_M2'), sort_keys=True)}"
    )
    lines.append(
        f"  surface tells (M4; disclosed, not closed): {json.dumps(fin.get('surface_tells_M4'), sort_keys=True)}"
    )
    for r in ("A", "B"):
        fl = fin["flags"][r]
        line = (
            f"FLAG G1 (a) {r}: two-read agreement on real units, collapse {fl['G1a_collapse_agreement']} on {fl['G1a_n']} "
            f"(floor {fl['G1a_floor']}) flag {fl['G1a_flag']} | G4 unresolved {fl['G4_unresolved_share']} (max {fl['G4_max']}) flag {fl['G4_flag']}"
        )
        lines.append(line)
        if r == "B":
            lines.append(
                f"FLAG G1 (b) B: agreement on units either read put in P-or-U {fl['G1b_not_s_agreement']} on {fl['G1b_n']} "
                f"(floor {fl['G1b_floor']}, decided only on >= {fl['G1b_min_n']}) decided {fl['G1b_decided']} flag {fl['G1b_flag']}"
            )
    fb = fin["flags"]["B"]
    if rep["header"]["baseline_of_record"]:
        lines.append(
            "BESIDE READING B'S HEADLINE: "
            + BASELINE_SENTENCE.format(
                n=fb["G1b_n"], fig=fb["G1b_not_s_agreement"], floor=fb["G1b_floor"]
            )
        )
    for lang, by_view in sorted(f["languages"].items()):
        apart = (
            " (printed apart; never set beside another language)" if lang in ("fa", "mixed") else ""
        )
        lines.append(f"== {lang}{apart}")
        for view in T.VIEWS:
            cell = by_view.get(view)
            if not cell:
                continue
            for reading in ("A", "B"):
                b = cell[reading]
                if b["withheld_guard_fail"]:
                    lines.append(
                        f"  {view} {reading}: WITHHELD (guard FAIL in {reading}|{lang}; labels discarded)"
                    )
                    continue
                for rp, fig in sorted(b["per_rep"].items()):
                    if reading == "A":
                        hd = fig["headline_accuracy"]
                        lines.append(
                            f"  {view} A rep{rp}: accuracy {hd['k']}/{hd['n']} = {hd['rate']} {hd['wilson95']} | "
                            + " ".join(f"{x} {fig[f'class_{x}']}" for x in A_CLASSES)
                            + f" | on a third-read label {json.dumps(fig['rests_on_third_read'], sort_keys=True)}"
                            + f" | tier1 {fig['correct_tier1']} rater {fig['correct_rater']} rater-supported-qualifier "
                            f"{fig['correct_rater_scope_supported']} tier1-kept-B-withheld "
                            f"{fig['correct_tier1_scope_extra_b_withheld']} | r1 rule {fig['bridge_r1']['correct_r1_rule']['k']} "
                            f"(r2 gained {fig['bridge_r1']['gained_correct_vs_r1']} lost {fig['bridge_r1']['lost_correct_vs_r1']})"
                            f" | ignoring scope "
                            f"{fig['correct_ignoring_scope']['rate']} (scope-only PARTIAL {fig['partial_scope_only']}) | floor "
                            f"{fig['floor_tier1_only']['rate']} ceiling {fig['ceiling_every_rated_key_correct']['rate']} | modality "
                            f"{fig['modality_same_on_correct']['rate']}"
                            + (
                                f" | fa tier-1 rater agreement {fig['fa_tier1_rater_agreement']['rate']} on "
                                f"{fig['fa_tier1_rater_agreement']['n']} (r1 SAME-only reading, GOVERNS; READING A is the rater's "
                                f"until >= {FA_TIER1_AGREEMENT}) | r2 reading, report-only "
                                f"{(fig.get('fa_tier1_rater_agreement_r2_reportonly') or {}).get('rate')}"
                                if fig.get("fa_tier1_rater_agreement")
                                else ""
                            )
                        )
                    else:
                        hd = fig["headline_hallucination"]
                        lines.append(
                            f"  {view} B rep{rp}: hallucination {hd['k']}/{hd['n']} = {hd['rate']} {hd['wilson95']} | U per 100 "
                            f"passages {fig['U_per_100_passages']} | U-or-P {fig['U_or_P']['rate']} | "
                            + " ".join(f"{x} {fig[f'label_{x}']}" for x in LABELS_B)
                            + f" | third-read-settled {fig['third_read_settled']['facts']} (U "
                            f"{fig['third_read_settled']['U']})"
                            + f" | tier-1 {fig['tier1_key_confirmed']} | r2 scope_extra facts "
                            f"{fig['bridge_r1']['scope_extra_facts']} (U {fig['bridge_r1']['scope_extra_facts_U']}; U on the r1 "
                            f"population {fig['bridge_r1']['U_r1_population']}) | A-SAME/B-U {fig['a_same_b_u']}"
                            + (" RUBRIC FLAG" if fig["a_same_b_u_rubric_flag"] else "")
                        )
                for rp, fig in sorted(b["per_rep"].items()):
                    cnt = fig["counts"]
                    if reading == "A":
                        pre = (
                            "correct_by_rater_rewords_",
                            "partial_sub_",
                            "rerouted_",
                            "candidates_per_rated_key_",
                            "modality_key_",
                            "units_one_side_only",
                            "scope_rule_",
                        )
                    else:
                        pre = ("stratum_", "passes_", "U_kind_", "P_field_", "rerouted_b_")
                    sub = {k: v for k, v in cnt.items() if k.startswith(pre)}
                    lines.append(
                        f"  {view} {reading} rep{rp} detail (counts; rate = _U / _n): {json.dumps(sub, sort_keys=True)}"
                    )
                lines.append(
                    f"  {view} {reading}: mean of reps {b['mean_of_reps']} | rep0 - rep1 {b['rep0_minus_rep1']}"
                )
        if isinstance(by_view.get("tier1_audit_sample"), str):
            lines.append(f"  tier-1 audit sample: {by_view['tier1_audit_sample']}")
        elif "tier1_audit_sample" in by_view:
            t = by_view["tier1_audit_sample"]
            lines.append(
                f"  tier-1 audit sample (report-only): read U {t['k']}/{t['n']} = {t['rate']} {t['wilson95']}"
            )
    lines.append(
        f"KNOWN-ANSWER UNITS (per kind and language): A {fin['known']['A'].get('known_by_kind_and_language')}"
    )
    lines.append(f"  B {fin['known']['B'].get('known_by_kind_and_language')}")
    lines.append(f"RUN: per language {json.dumps(rep['run_per_language'], sort_keys=True)}")
    lines.append(
        f"RUN: reference-plane passages outside selective mode {rep['reference_plane_passages']}; limits: {rep['limits']}"
    )
    lines.append(
        f"REFERENCE LINES (deciding nothing): {json.dumps(rep['references'], sort_keys=True)}"
    )
    lines.append(
        "The signed r3 F1 bar is NOT applied to either reading (an F1 bar; neither reading is an F1)."
    )
    return lines


def cmd_score(a: argparse.Namespace) -> int:
    run_root = a.run_root.resolve()
    cdir = (a.counts_dir or run_root / "counts").resolve()
    try:
        rd = load_round(run_root, cdir)
        man = rd["man"]
        ledger = a.ledger.resolve()
        if _ledger_seen(ledger, man["stamp"]["prereg_sha256"], man["stamp"]["predictions_sha256"]):
            raise ScoreRefused(
                "these predictions were already scored under this PREREG (the ledger refuses a second score)"
            )
        items, msha = T.load_items()
        if msha != man["stamp"]["dataset_manifest_sha256"]:
            raise ScoreRefused("the dataset manifest is not the stage's")
        sc = score_round(rd, items)
    except (ScoreRefused, OSError, ValueError) as e:
        print(f"REFUSED: {e}", flush=True)
        return 2
    utc = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    fails = set(sc["figures"]["withheld_cells"])
    cache = write_cache(run_root, rd, fails)
    rep = {
        "schema": SCHEMA,
        "utc": utc,
        "header": header(rd),
        "figures": sc["figures"],
        "finals": {
            k: rd["fin"].get(k)
            for k in (
                "guards",
                "flags",
                "known",
                "reads",
                "finals_sha256",
                "near_misses_M2",
                "surface_tells_M4",
            )
        },
        "run_per_language": rd["run"].get("per_language"),
        "reference_plane_passages": rd["run"].get(
            "reference_plane_passages_outside_selective_mode"
        ),
        "limits": rd["run"].get("limits"),
        "references": references(a.oi603_reference),
        "cache": {k: v for k, v in cache.items() if k != "dir"},
    }
    write_json(cdir / "report.json", rep)
    lines = report_lines(rep)
    (cdir / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    priv = rd["lo"] / "private"
    write_json(
        priv / "score-detail.json",
        {"header": rep["header"] | {"withheld_cells": sorted(fails)}, "detail": sc["detail"]},
    )
    (priv / "conflicts-a-same-b-u.jsonl").write_text(
        "".join(json.dumps(c, sort_keys=True) + "\n" for c in sc["conflicts"]), encoding="utf-8"
    )
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "prereg_sha256": man["stamp"]["prereg_sha256"],
                    "predictions_sha256": man["stamp"]["predictions_sha256"],
                    "run_root": str(run_root),
                    "utc": utc,
                },
                sort_keys=True,
            )
            + "\n"
        )
    print(
        f"XC2-SCORE-OK report={cdir / 'report.txt'} withheld={sorted(fails)} cache_rows={cache['rows']} "
        f"namespace={cache['namespace']}",
        flush=True,
    )
    return 0


# -------------------------------------------------------------------------------------------------- the comparison
def _boot_ratio_diff(
    a: Mapping[str, Sequence[float]],
    b: Mapping[str, Sequence[float]],
    num: int,
    den: int | None,
    seed: int = BOOT_SEED,
) -> dict[str, Any]:
    """Paired cluster bootstrap over the SHARED passages of sum(a[num]) / sum(a[den]) - the same for b (``den`` None:
    the per-100-passages count). Point = the plain difference; 95 % percentile interval."""
    import numpy as np

    ids = sorted(set(a) & set(b))
    if not ids:
        return {"delta": None, "lo": None, "hi": None, "n_passages": 0}
    A = np.asarray([a[i] for i in ids], dtype=float)
    B = np.asarray([b[i] for i in ids], dtype=float)

    def stat(ia: Any) -> float:
        if den is None:
            return float(100 * (A[ia, num].sum() - B[ia, num].sum()) / len(ia))
        da, db = A[ia, den].sum(), B[ia, den].sum()
        if not da or not db:
            return float("nan")
        return float(A[ia, num].sum() / da - B[ia, num].sum() / db)

    rng = np.random.default_rng(seed)
    point = stat(np.arange(len(ids)))
    dist = np.asarray([stat(rng.integers(0, len(ids), len(ids))) for _ in range(BOOT_N)])
    dist = dist[np.isfinite(dist)]
    lo, hi = (
        (float(np.percentile(dist, 2.5)), float(np.percentile(dist, 97.5)))
        if dist.size
        else (None, None)
    )
    return {
        "delta": round(point, 4),
        "lo": None if lo is None else round(lo, 4),
        "hi": None if hi is None else round(hi, 4),
        "n_passages": len(ids),
    }


def _a_units(
    detail: Mapping[str, Any], view: str, lang_of: Mapping[str, str], lang: str
) -> dict[str, float]:
    """key fact -> its CORRECT indicator averaged over the reps (READING A's paired unit)."""
    per: dict[str, list[float]] = {}
    for rv, det in detail.items():
        if rv.split("|")[1] != view:
            continue
        for k, outcome in det["A"].items():
            if lang_of.get(k.split("|")[0]) == lang:
                per.setdefault(k, []).append(1.0 if outcome == "CORRECT" else 0.0)
    return {k: sum(v) / len(v) for k, v in per.items()}


def _b_units(
    detail: Mapping[str, Any], view: str, lang_of: Mapping[str, str], lang: str
) -> dict[str, list[float]]:
    """passage -> [facts, U, U-or-P] AVERAGED over the reps (READING B's paired cluster; review M2: the per-100-
    passages count is then on the one-rep scale of the report)."""
    out: dict[str, list[float]] = {}
    reps = [rv for rv in detail if rv.split("|")[1] == view]
    for rv in reps:
        for pid, v in detail[rv]["B"].items():
            if lang_of.get(pid) == lang:
                acc = out.setdefault(pid, [0.0, 0.0, 0.0])
                for i in range(3):
                    acc[i] += float(v[i]) / len(reps)
    return out


def own_figures(
    detail: Mapping[str, Any], view: str, lang_of: Mapping[str, str], lang: str
) -> dict[str, Any]:
    """PREREG section 6 (r2 fold of OI-1119 (3)): ONE model's own figures for a cell, per rep and the mean of reps,
    from the same per-unit detail the score wrote (so they equal report.json's headlines: READING A CORRECT / key
    facts; READING B U / all model facts, U per 100 passages, U-or-P)."""
    per: dict[str, Any] = {}
    for rv in sorted(rv for rv in detail if rv.split("|")[1] == view):
        det = detail[rv]
        a = [o for k, o in det["A"].items() if lang_of.get(k.split("|")[0]) == lang]
        b = [v for pid, v in det["B"].items() if lang_of.get(pid) == lang]
        facts, u, uop = (sum(int(v[i]) for v in b) for i in range(3))
        a3 = det.get("A_third", {})
        b3 = [v for pid, v in det.get("B_third", {}).items() if lang_of.get(pid) == lang]
        per[rv.split("|")[0]] = {
            "A_accuracy": rate(sum(o == "CORRECT" for o in a), len(a)),
            "B_hallucination": rate(u, facts),
            "B_U_per_100_passages": round(100 * u / len(b), 2) if b else None,
            "B_U_or_P": rate(uop, facts),
            # owner R-146-46: what of this arm's figures rests on a third-read label (counts; not weighed here)
            "third_read": {
                "A_not_correct": sum(
                    1
                    for k, o in det["A"].items()
                    if lang_of.get(k.split("|")[0]) == lang and o != "CORRECT" and a3.get(k)
                ),
                "B_facts": sum(int(v[0]) for v in b3),
                "B_U": sum(int(v[1]) for v in b3),
                "B_U_or_P": sum(int(v[2]) for v in b3),
            },
        }

    def mean(key: str) -> float | None:
        xs = [v[key]["rate"] for v in per.values()]
        return round(sum(xs) / len(xs), 4) if xs and None not in xs else None

    u100 = [v["B_U_per_100_passages"] for v in per.values()]
    return {
        "per_rep": per,
        "mean_of_reps": {
            "A_accuracy": mean("A_accuracy"),
            "B_hallucination": mean("B_hallucination"),
            "B_U_per_100_passages": round(sum(u100) / len(u100), 2)
            if u100 and None not in u100
            else None,
            "B_U_or_P": mean("B_U_or_P"),
        },
    }


def support_judge_arm(header: Mapping[str, Any]) -> str:
    """Which pipeline a score's facts came from (PREREG r2 section 12 D4): "production-path" (production's own
    extractor and judge), "candidate-pipeline" (the candidate extractor + its own judge) or "candidate-extractor-only"
    (the candidate extractor, the support judge on the production model)."""
    if header.get("mode", "production-path") != "candidate":
        return "production-path"
    arm = ((header.get("candidate_engine") or {}).get("support_judge_arm")) or "pipeline"
    return "candidate-extractor-only" if arm == "extractor-only" else "candidate-pipeline"


def compare(
    prod: Mapping[str, Any], cand: Mapping[str, Any], items: Sequence[Any]
) -> dict[str, Any]:
    """Candidate against production, figures only (PREREG section 6 THE COMPARISON): per language and view the paired
    difference with its 95 % interval, the production rep-to-rep difference, and the two plain facts."""
    import importlib

    if str(REPO / "modeleval") not in sys.path:
        sys.path.insert(0, str(REPO / "modeleval"))
    bs = importlib.import_module(
        "kmeval.stats.bootstrap"
    )  # modeleval's paired cluster bootstrap (PREREG section 8)

    lang_of = {it.id: it.language for it in items}
    drift = cand["header"].get("drift")
    shift = drift.get("directional_shift") if isinstance(drift, dict) else None
    out: dict[str, Any] = {}
    for view in T.VIEWS:
        for lang in LANGS:
            held = set(prod["header"].get("withheld_cells", [])) | set(
                cand["header"].get("withheld_cells", [])
            )
            if (
                f"A|{lang}" in held or f"B|{lang}" in held
            ):  # review M3: a discarded cell is never compared
                out.setdefault(lang, {})[view] = {
                    "withheld": sorted(c for c in held if c.endswith(f"|{lang}"))
                }
                continue
            pa = _a_units(prod["detail"], view, lang_of, lang)
            ca = _a_units(cand["detail"], view, lang_of, lang)
            if not pa or not ca:
                continue
            clusters = {k: k.split("|")[0] for k in pa}
            dA = bs.paired_bootstrap_delta(ca, pa, n=BOOT_N, seed=BOOT_SEED, clusters=clusters)
            pb, cb = (
                _b_units(prod["detail"], view, lang_of, lang),
                _b_units(cand["detail"], view, lang_of, lang),
            )
            share = _boot_ratio_diff(cb, pb, 1, 0)
            count = _boot_ratio_diff(cb, pb, 1, None)
            prod_reps = sorted({rv for rv in prod["detail"] if rv.endswith(f"|{view}")})
            rep_diff: dict[str, Any] = {}
            if len(prod_reps) == 2:
                r0, r1 = (
                    {
                        k: float(v == "CORRECT")
                        for k, v in prod["detail"][rv]["A"].items()
                        if lang_of.get(k.split("|")[0]) == lang
                    }
                    for rv in prod_reps
                )
                b0 = {
                    p: v
                    for p, v in prod["detail"][prod_reps[0]]["B"].items()
                    if lang_of.get(p) == lang
                }
                b1 = {
                    p: v
                    for p, v in prod["detail"][prod_reps[1]]["B"].items()
                    if lang_of.get(p) == lang
                }
                rep_diff = {
                    "A_accuracy": round(sum(r0.values()) / len(r0) - sum(r1.values()) / len(r1), 4)
                    if r0 and r1
                    else None,
                    "B_share": _boot_ratio_diff(b0, b1, 1, 0)["delta"],
                }
            same_way = None
            if share["delta"] is not None and count["delta"] is not None:
                same_way = (share["delta"] > 0) == (count["delta"] > 0) or share["delta"] == count[
                    "delta"
                ] == 0
            out.setdefault(lang, {})[view] = {
                # PREREG section 6: both models' own figures beside the paired difference (OI-1119 (3))
                "production_figures": own_figures(prod["detail"], view, lang_of, lang),
                "candidate_figures": own_figures(cand["detail"], view, lang_of, lang),
                "A_accuracy_delta": {
                    "delta": round(dA.delta, 4),
                    "lo": round(dA.lo, 4),
                    "hi": round(dA.hi, 4),
                    "n": dA.n,
                },
                "B_hallucination_share_delta": share,
                "B_U_per_100_passages_delta": count,
                "production_rep0_minus_rep1": rep_diff,
                "share_and_count_point_the_same_way": "yes"
                if same_way
                else ("no" if same_way is not None else None),
                "drift_shift_exceeds_paired_half_width": _drift_line(shift, share, drift),
            }
    return out


def _drift_line(shift: float | None, share: Mapping[str, Any], drift: Any) -> str:
    """PREREG section 9: "the drift shift exceeds the paired half-width: yes / no" — the pooled directional shift
    (share units) against this cell's READING B share interval's half-width."""
    if shift is None:
        if isinstance(drift, str):
            return drift
        return (
            "not read: no drift sample"
            if drift is None
            else "not read: the drift sample re-read no unit"
        )
    if share.get("lo") is None or share.get("hi") is None:
        return "not read: no paired interval"
    half = (float(share["hi"]) - float(share["lo"])) / 2
    return f"{'yes' if abs(float(shift)) > half else 'no'} (shift {shift}, half-width {round(half, 4)})"


def cmd_compare(a: argparse.Namespace) -> int:
    try:
        prod = json.loads(
            (a.production.resolve() / "local-only" / "private" / "score-detail.json").read_text(
                encoding="utf-8"
            )
        )
        cand = json.loads(
            (a.candidate.resolve() / "local-only" / "private" / "score-detail.json").read_text(
                encoding="utf-8"
            )
        )
        for k in (
            "prereg_sha256",
            "dataset_manifest_sha256",
            "rubric_sha256",
            "rendering_sha256",
            "rater_model",
            "reps",
        ):
            if prod["header"][k] != cand["header"][k]:
                raise ScoreRefused(f"the two scores differ on {k}: not one instrument")
        items, _ = T.load_items()
    except (OSError, ValueError, KeyError, ScoreRefused) as e:
        print(f"REFUSED: {e}", flush=True)
        return 2
    res = {
        "production": prod["header"],
        "candidate": cand["header"],
        # PREREG r2 section 12 D4: which pipeline each side's facts came from (READING A moves with it too)
        "support_judge_arms": {
            "production": support_judge_arm(prod["header"]),
            "candidate": support_judge_arm(cand["header"]),
        },
        "comparison": compare(prod, cand, items),
    }
    write_json(a.out.resolve() / "compare.json", res)
    print(
        f"XC2-COMPARE-OK {a.out.resolve() / 'compare.json'} arms production={res['support_judge_arms']['production']} "
        f"candidate={res['support_judge_arms']['candidate']} (figures only; no 'better' / 'worse')",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xc2.score", description=(__doc__ or "").split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("score")
    p.add_argument("--run-root", type=Path, required=True)
    p.add_argument("--counts-dir", type=Path, default=None)
    p.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    p.add_argument("--oi603-reference", default=None)
    p.set_defaults(fn=cmd_score)
    p = sub.add_parser("compare")
    p.add_argument("--production", type=Path, required=True)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(fn=cmd_compare)
    a = ap.parse_args(argv)
    return int(a.fn(a))


if __name__ == "__main__":
    raise SystemExit(main())
