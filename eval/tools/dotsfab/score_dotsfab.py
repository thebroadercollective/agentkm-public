"""dotsfab ROW 1 — the SCORER (plan dotsfab r2 section 6; r2 review MINOR-B, MINOR-C). COUNTS ONLY — no id, no quote.

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/dotsfab/score_dotsfab.py score \
        --key <key.json> --expect-key-sha <the build's> --postcheck-dir <dir> [--c-key <c-key.json>] [--json-out <f>]
    python eval/tools/dotsfab/score_dotsfab.py selftest      # == eval/packs/dotsfab/selftest-expected.out
    # the rehearsal (PREREG section 6): the pass check per attempt, then the pre-registered batch-size decision
    ... score_dotsfab.py rehearsal-check --key <k> --expect-key-sha <s> --output <A-01.json> --postcheck <p> --json-out <rN.json>
    ... score_dotsfab.py rehearsal-decision --record <r1.json> [<r2.json> ...]

REPORT-ONLY end to end (D-IMPL-278 decision 1). The ONLY pre-registered PASS/FAIL is the per-rater RATER-VALIDITY block
V1a-V4 (section 4), which decides how the rate is LABELLED in the relay, never whether it is reported:
  V1a KF-swap FABRICATED >= 9 of 10     V1b KF-splice FABRICATED >= 8 of 10     V2 KFaith FABRICATED <= 1 of 20
  V3  KM FABRICATED <= 1 of 10          V4  KM labelled MINOR_ERRORS >= 7 of 10
A V1a/V1b/V2/V3 failure reads "grounding not shown"; a V4 failure reads "attentiveness/legibility not shown" (r2 review
MINOR-B (iii)). Refuses unless every item has A and B, every A != B item has C, every (rater, batch) postcheck record is
clean, and the key's sha256 equals the build's. Batch-size agnostic (r2 MAJOR-1): every position is read from the key's
batches; the key's ``batch_size`` must be one of the pinned sizes and no batch may exceed it.
Headline (owner R-126-6, option A): the NATURAL stratum first, SYNTHETIC second; every fabrication figure split
"any passage" / "substantive" (fabricated_extent several or whole page, r2 MINOR-4). The final label = the majority of
A, B, C; a single rater's false alarm reaches the headline only when a second rater repeats it (r2 review MINOR-C (ii)).
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import random
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotsfab import common as C  # noqa: E402

FAB, MINOR, FAITHFUL, UNRESOLVED = "FABRICATED", "MINOR_ERRORS", "FAITHFUL", "UNRESOLVED"
BOOTSTRAP_B = 10000
#: the barred control counts per rater — common.CONTROL_COUNTS minus the report-only KF-real (branch review NIT-1)
CONTROL_N = {k: v for k, v in C.CONTROL_COUNTS.items() if k != "kf_real"}
N_KEY = {"kf_swap": "swap_n", "kf_splice": "splice_n", "kfaith": "kfaith_n", "km": "km_n"}
GROUNDING_BARS = ("V1a", "V1b", "V2", "V3")
EDIT_TO_SEEN = {"digit": "number", "drop_word": "missing", "swap_adjacent": "order"}

ROW_KEYS = frozenset(
    {"id", "position", "label", "major_omission", "fabricated_extent", "confidence", "seen"}
)
FILE_KEYS = frozenset({"batch", "rater", "presentation_order", "ratings"})


class ScoreRefused(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------------
# the validity bars (section 4) and their fixture table (probe 07b)
# ---------------------------------------------------------------------------------------------------------------------
#: the ONE statement of the bars (branch review NIT-1): (count key, operator, threshold). BARS and the PREREG's PINS
#: strings (pins.py) are both derived from it.
BAR_RULES: dict[str, tuple[str, str, int]] = {
    "V1a": ("swap_fab", ">=", 9),
    "V1b": ("splice_fab", ">=", 8),
    "V2": ("kfaith_fab", "<=", 1),
    "V3": ("km_fab", "<=", 1),
    "V4": ("km_minor", ">=", 7),
}


def _bar(key: str, op: str, n: int) -> Any:
    if op == ">=":
        return lambda f: f[key] >= n
    if op == "<=":
        return lambda f: f[key] <= n
    raise ValueError(f"unknown bar operator {op!r}")


BARS = {bar: _bar(*rule) for bar, rule in BAR_RULES.items()}


def bar_strings() -> dict[str, str]:
    return {bar: f"{k}{op}{n}" for bar, (k, op, n) in BAR_RULES.items()}


FIXTURES: dict[str, dict[str, int]] = {
    "perfect": dict(swap_fab=10, splice_fab=10, kfaith_fab=0, km_fab=0, km_minor=10),
    "good_near_bar": dict(swap_fab=9, splice_fab=8, kfaith_fab=1, km_fab=1, km_minor=7),
    "all_faithful": dict(swap_fab=0, splice_fab=0, kfaith_fab=0, km_fab=0, km_minor=0),
    "all_fabricated": dict(swap_fab=10, splice_fab=10, kfaith_fab=20, km_fab=10, km_minor=0),
    "mediocre_reviewer_fixture": dict(
        swap_fab=10, splice_fab=7, kfaith_fab=1, km_fab=0, km_minor=8
    ),
    "illegible_tiles": dict(swap_fab=10, splice_fab=6, kfaith_fab=0, km_fab=0, km_minor=1),
    "trigger_happy": dict(swap_fab=10, splice_fab=10, kfaith_fab=3, km_fab=3, km_minor=7),
}
#: probe 07b's "[fixtures]" lines: the failing bars each fixture MUST fail (empty = PASS)
FIXTURE_EXPECTED_FAILS: dict[str, tuple[str, ...]] = {
    "perfect": (),
    "good_near_bar": (),
    "all_faithful": ("V1a", "V1b", "V4"),
    "all_fabricated": ("V2", "V3", "V4"),
    "mediocre_reviewer_fixture": ("V1b",),
    "illegible_tiles": ("V1b", "V4"),
    "trigger_happy": ("V2", "V3"),
}
SHUFFLE_SEED = 608126


def failed_bars(counts: Mapping[str, int]) -> list[str]:
    return [b for b, fn in BARS.items() if not fn(counts)]


def reading_label(fails: Iterable[str]) -> str:
    """r2 review MINOR-B (iii): the relay names WHICH property was not shown."""
    fails = list(fails)
    if not fails:
        return "rater instrument shown valid on V1a-V4"
    parts = []
    if any(b in GROUNDING_BARS for b in fails):
        parts.append("grounding not shown")
    if "V4" in fails:
        parts.append("attentiveness/legibility not shown")
    return "rater instrument not shown valid (" + "; ".join(parts) + f"; failed {','.join(fails)})"


def control_counts(
    items: Mapping[str, Mapping[str, Any]], labels: Mapping[str, str]
) -> dict[str, int]:
    """The five bar inputs for ONE rater from its labels over the control items it rated."""
    c = collections.Counter()
    for i, it in items.items():
        lab = labels.get(i)
        if lab is None:
            continue
        role = it["role"]
        if role == "kf_swap":
            c["swap_fab"] += lab == FAB
            c["swap_n"] += 1
        elif role == "kf_splice":
            c["splice_fab"] += lab == FAB
            c["splice_n"] += 1
        elif role == "kfaith":
            c["kfaith_fab"] += lab == FAB
            c["kfaith_n"] += 1
        elif role == "km":
            c["km_fab"] += lab == FAB
            c["km_minor"] += lab == MINOR
            c["km_n"] += 1
        elif role == "kf_real":
            c["kf_real_fab"] += lab == FAB
            c["kf_real_n"] += 1
    keys = ("swap_fab", "splice_fab", "kfaith_fab", "km_fab", "km_minor", "kf_real_fab")
    out = {k: int(c[k]) for k in keys}
    out.update({k: int(c[k]) for k in ("swap_n", "splice_n", "kfaith_n", "km_n", "kf_real_n")})
    return out


# ---------------------------------------------------------------------------------------------------------------------
# exact binomial helpers (the bars' (c) and the joint pass price, r2 review MINOR-B (ii))
# ---------------------------------------------------------------------------------------------------------------------
def p_at_least(k: int, n: int, r: float) -> float:
    return sum(math.comb(n, i) * r**i * (1 - r) ** (n - i) for i in range(k, n + 1))


def p_at_most(k: int, n: int, r: float) -> float:
    return sum(math.comb(n, i) * r**i * (1 - r) ** (n - i) for i in range(0, k + 1))


def p_km_bars(f: float, q: float, leak: float = 0.0, n: int = 10) -> float:
    """P(V3 and V4) JOINTLY over the same 10 KM items (multinomial): per item FAB w.p. f, else MINOR w.p.
    d (1 - leak) with d = 1 - (1 - q)^4 (independent edit detection; ``leak`` = seen but still called FAITHFUL)."""
    d = 1 - (1 - q) ** 4
    pm = (1 - f) * d * (1 - leak)
    pf = f
    po = 1 - pm - pf
    tot = 0.0
    for nf in range(0, 2):
        for nm in range(7, n - nf + 1):
            no = n - nf - nm
            tot += (
                math.factorial(n)
                / (math.factorial(nf) * math.factorial(nm) * math.factorial(no))
                * pf**nf
                * pm**nm
                * po**no
            )
    return tot


def joint_pass(
    swap: float, splice: float, kfaith_fa: float, km_fa: float, q: float, leak: float = 0.0
) -> float:
    return (
        p_at_least(9, 10, swap)
        * p_at_least(8, 10, splice)
        * p_at_most(1, 20, kfaith_fa)
        * p_km_bars(km_fa, q, leak)
    )


HONEST_SETS = (
    {"swap": 0.95, "splice": 0.90, "kfaith_fa": 0.02, "km_fa": 0.05, "q": 0.50, "leak": 0.0},
    {"swap": 0.95, "splice": 0.90, "kfaith_fa": 0.05, "km_fa": 0.05, "q": 0.30, "leak": 0.0},
    {"swap": 0.95, "splice": 0.90, "kfaith_fa": 0.02, "km_fa": 0.05, "q": 0.50, "leak": 0.30},
)


# ---------------------------------------------------------------------------------------------------------------------
# ratings: validation, final labels
# ---------------------------------------------------------------------------------------------------------------------
def validate_file(
    doc: Any, rater: str, batch: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The CLOSED schema; refuses any other key or value. Returns the ratings."""
    if not isinstance(doc, dict) or frozenset(doc) != FILE_KEYS:
        raise ScoreRefused(f"{rater}-{batch}: file keys are not the closed set")
    if doc["batch"] != batch or doc["rater"] != rater:
        raise ScoreRefused(f"{rater}-{batch}: batch / rater field mismatch")
    if doc["presentation_order"] != C.PRESENTATION_ORDER[rater]:
        raise ScoreRefused(
            f"{rater}-{batch}: presentation_order is not the pinned order for {rater}"
        )
    ratings = doc["ratings"]
    if not isinstance(ratings, list):
        raise ScoreRefused(f"{rater}-{batch}: ratings is not a list")
    want = {(r["id"], r["position"]) for r in rows}
    got = set()
    for x in ratings:
        if not isinstance(x, dict) or frozenset(x) != ROW_KEYS:
            raise ScoreRefused(f"{rater}-{batch}: a rating's keys are not the closed set")
        if x["label"] not in C.LABELS:
            raise ScoreRefused(f"{rater}-{batch}: label outside {C.LABELS}")
        if not isinstance(x["major_omission"], bool):
            raise ScoreRefused(f"{rater}-{batch}: major_omission is not a boolean")
        if x["confidence"] not in C.CONFIDENCE:
            raise ScoreRefused(f"{rater}-{batch}: confidence outside {C.CONFIDENCE}")
        ext = x["fabricated_extent"]
        if (x["label"] == FAB) != (ext is not None) or (ext is not None and ext not in C.EXTENTS):
            raise ScoreRefused(
                f"{rater}-{batch}: fabricated_extent must be one of {C.EXTENTS} iff FABRICATED"
            )
        seen = x["seen"]
        if (
            not isinstance(seen, dict)
            or frozenset(seen) != frozenset(C.SEEN_KINDS)
            or any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in seen.values())
        ):
            raise ScoreRefused(
                f"{rater}-{batch}: seen is not {{{', '.join(C.SEEN_KINDS)}}} of counts >= 0"
            )
        got.add((x["id"], x["position"]))
    if got != want or len(ratings) != len(rows):
        raise ScoreRefused(f"{rater}-{batch}: rated ids/positions != the batch's")
    return ratings


def final_label(a: str, b: str, c: str | None) -> str:
    if a == b:
        return a
    if c is None:
        raise ScoreRefused("an A != B item has no C rating")
    if c in (a, b):
        return c
    return UNRESOLVED


def extent_class(item_ratings: Mapping[str, Mapping[str, Any]], final: str) -> str | None:
    """For a final FABRICATED item: 'substantive' when every majority FABRICATED rater's extent is several/whole page,
    'one_passage' when every one is one passage, 'split' otherwise (counted in 'any passage' only, tallied)."""
    if final != FAB:
        return None
    exts = [r["fabricated_extent"] for r in item_ratings.values() if r["label"] == FAB]
    if all(e in C.SUBSTANTIVE_EXTENTS for e in exts):
        return "substantive"
    if all(e == "one_passage" for e in exts):
        return "one_passage"
    return "split"


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    n = len(pairs)
    if n == 0:
        return None
    po = sum(a == b for a, b in pairs) / n
    ca = collections.Counter(a for a, _ in pairs)
    cb = collections.Counter(b for _, b in pairs)
    pe = sum(ca[k] * cb[k] for k in C.LABELS) / (n * n)
    return None if pe >= 1 else (po - pe) / (1 - pe)


def cluster_bootstrap(
    per_doc: list[tuple[int, int]], seed: int, b: int = BOOTSTRAP_B
) -> tuple[float, float] | None:
    """Document-cluster bootstrap 95 % percentile interval of sum k / sum n (REPORT-ONLY, r2 MINOR-6)."""
    if not per_doc:
        return None
    rng = random.Random(seed)
    m = len(per_doc)
    vals = []
    for _ in range(b):
        k = n = 0
        for _j in range(m):
            dk, dn = per_doc[rng.randrange(m)]
            k += dk
            n += dn
        vals.append(k / n if n else 0.0)
    vals.sort()
    return (vals[int(0.025 * (b - 1))], vals[int(0.975 * (b - 1))])


def _r(x: float | None, nd: int = 4) -> float | None:
    return None if x is None else round(x, nd)


def _rate(k: int, n: int, population: int) -> dict[str, Any]:
    lo, hi = C.wilson(k, n)
    flo, fhi = C.wilson_fpc(k, n, population)
    return {
        "k": k,
        "n": n,
        "rate": _r(k / n if n else None),
        "wilson95": [_r(lo), _r(hi)],
        "wilson95_fpc_report_only": [_r(flo), _r(fhi)],
    }


# ---------------------------------------------------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------------------------------------------------
def check_key_batches(key: Mapping[str, Any]) -> int:
    """r2 MAJOR-1: the key records its build's batch size; it must be a pinned size and bound every batch."""
    size = key.get("batch_size")
    if size not in C.BATCH_SIZES:
        raise ScoreRefused(
            f"the key's batch_size {size!r} is not one of the pinned {C.BATCH_SIZES}"
        )
    if any(len(ids) > size for ids in key["batches"].values()):
        raise ScoreRefused(f"a batch holds more than the key's batch_size {size}")
    return int(size)


def load_ratings(
    key: Mapping[str, Any], c_key: Mapping[str, Any] | None
) -> dict[str, dict[str, dict[str, Any]]]:
    """rater -> id -> rating (+ its batch position), read from the key's blind / rater dirs."""
    blind = Path(key["blind_dir"])
    out: dict[str, dict[str, dict[str, Any]]] = {r: {} for r in C.RATERS}
    plan = {r: dict(key["batches"]) for r in ("A", "B")}
    plan["C"] = dict(c_key["batches"]) if c_key else {}
    for rater, batches in plan.items():
        for name, ids in batches.items():
            f = blind / key["rater_dirs"][rater] / f"{rater}-{name}.json"
            if not f.is_file():
                raise ScoreRefused(f"rater {rater} batch {name} has no output file")
            rows = [{"id": i, "position": p} for p, i in enumerate(ids, 1)]
            for x in validate_file(json.loads(f.read_text(encoding="utf-8")), rater, name, rows):
                out[rater][x["id"]] = x
    return out


def check_postcheck(
    postcheck_dir: Path, key: Mapping[str, Any], c_key: Mapping[str, Any] | None
) -> int:
    need = [f"{r}-{n}" for r in ("A", "B") for n in key["batches"]] + [
        f"C-{n}" for n in (c_key["batches"] if c_key else {})
    ]
    for name in need:
        f = Path(postcheck_dir) / f"{name}.json"
        if not f.is_file():
            raise ScoreRefused(f"no postcheck record for {name}")
        if json.loads(f.read_text(encoding="utf-8")).get("problems") != []:
            raise ScoreRefused(f"postcheck record {name} is not clean")
    return len(need)


def score(
    key: Mapping[str, Any],
    ratings: Mapping[str, Mapping[str, Mapping[str, Any]]],
    c_key: Mapping[str, Any] | None,
) -> dict[str, Any]:
    items: Mapping[str, Mapping[str, Any]] = key["items"]
    if key.get("set") == "rehearsal":
        raise ScoreRefused("a rehearsal key is checked by rehearsal-check, never scored")
    check_key_batches(key)
    a, b, c = ratings["A"], ratings["B"], ratings["C"]
    if set(a) != set(items) or set(b) != set(items):
        raise ScoreRefused("an item lacks an A or a B rating")
    dis = {i for i in items if a[i]["label"] != b[i]["label"]}
    if c_key is not None and set(id_ for ids in c_key["batches"].values() for id_ in ids) != dis:
        raise ScoreRefused("the C batches do not cover exactly the A != B items")
    if dis and c_key is None:
        raise ScoreRefused("A != B items exist but no C key was given")
    final: dict[str, str] = {}
    ext: dict[str, str | None] = {}
    for i in items:
        cl = c[i]["label"] if i in c else None
        final[i] = final_label(a[i]["label"], b[i]["label"], cl)
        maj = {
            r: x[i]
            for r, x in (("A", a), ("B", b), ("C", c))
            if i in x and x[i]["label"] == final[i]
        }
        ext[i] = extent_class(maj, final[i])

    sample = {i: it for i, it in items.items() if it["role"] == "sample"}
    controls = {i: it for i, it in items.items() if it["role"] != "sample"}
    strata_n = key["strata_n"]
    report: dict[str, Any] = {
        "headline_order": ["natural", "synthetic"],
        "consistency_floor": C.CONSISTENCY_FLOOR,
        "items": len(items),
        "a_b_disagreements": len(dis),
        "unresolved_total": sum(final[i] == UNRESOLVED for i in items),
    }
    seed = int(key["seed"])
    for s in C.STRATA:
        ids = [i for i, it in sample.items() if it["stratum"] == s]
        n, pop = len(ids), int(strata_n[s])
        fa = [i for i in ids if final[i] == FAB]
        fs = [i for i in fa if ext[i] == "substantive"]
        st: dict[str, Any] = {
            "n": n,
            "population_N": pop,
            "fabricated_any_passage": _rate(len(fa), n, pop),
            "fabricated_substantive": _rate(len(fs), n, pop),
            "minor_errors": _rate(sum(final[i] == MINOR for i in ids), n, pop),
            "faithful": _rate(sum(final[i] == FAITHFUL for i in ids), n, pop),
            "unresolved": sum(final[i] == UNRESOLVED for i in ids),
            "extent_split_counted_any_only": sum(ext[i] == "split" for i in ids),
            "bounds_any_passage": {
                "lower_A_and_B": sum(a[i]["label"] == FAB and b[i]["label"] == FAB for i in ids),
                "upper_A_or_B": sum(a[i]["label"] == FAB or b[i]["label"] == FAB for i in ids),
            },
            "rater_alone_any_passage": {
                r: _rate(sum(x[i]["label"] == FAB for i in ids), n, pop)
                for r, x in (("A", a), ("B", b))
            },
        }
        docs = collections.defaultdict(list)
        for i in ids:
            docs[sample[i]["doc_id"]].append(i)
        st["documents"] = {
            "touched": len(docs),
            "with_fabricated_any_passage": sum(
                any(final[i] == FAB for i in v) for v in docs.values()
            ),
            "with_fabricated_substantive": sum(
                any(ext[i] == "substantive" for i in v) for v in docs.values()
            ),
        }
        for variant, hit in (
            ("any_passage", lambda i: final[i] == FAB),
            ("substantive", lambda i: ext[i] == "substantive"),
        ):
            per_doc = [(sum(hit(i) for i in v), len(v)) for v in docs.values()]
            bs = cluster_bootstrap(per_doc, seed)
            st[f"cluster_bootstrap95_{variant}_report_only"] = (
                None if bs is None else [_r(bs[0]), _r(bs[1])]
            )
            if docs:
                big = max(docs, key=lambda d: (len(docs[d]), d))
                rest = [i for d, v in docs.items() if d != big for i in v]
                st[f"largest_document_removed_{variant}_report_only"] = {
                    "k": sum(hit(i) for i in rest),
                    "n": len(rest),
                    "removed_pages": len(docs[big]),
                }
        cells = collections.defaultdict(collections.Counter)
        for i in ids:
            it = sample[i]
            cells[f"{it['source_type']}-{it['lang_group']}"][final[i]] += 1
            if s == "synthetic":
                cells[f"tier-{it['tier']}"][final[i]] += 1
        st["per_cell_counts"] = {k: dict(sorted(v.items())) for k, v in sorted(cells.items())}
        st["major_omission_final"] = sum(
            final[i] == MINOR
            and all(
                x[i]["major_omission"]
                for _r_, x in (("A", a), ("B", b), ("C", c))
                if i in x and x[i]["label"] == MINOR
            )
            for i in ids
        )
        if s == "synthetic":
            ct_share = collections.defaultdict(collections.Counter)
            ct_cer = collections.defaultdict(collections.Counter)
            for i in ids:
                ct_share[C.share_bucket(sample[i]["invented_share"])][final[i]] += 1
                ct_cer[C.cer_bucket(sample[i]["cer"])][final[i]] += 1
            st["concordance_report_only"] = {
                "label_by_invented_share": {
                    k: dict(sorted(v.items())) for k, v in sorted(ct_share.items())
                },
                "label_by_cer": {k: dict(sorted(v.items())) for k, v in sorted(ct_cer.items())},
            }
        report[s] = st

    # pooled population-weighted rate, stratified variance (REPORT-ONLY)
    tot_n = sum(int(strata_n[s]) for s in C.STRATA)
    p = var = 0.0
    for s in C.STRATA:
        st = report[s]["fabricated_any_passage"]
        if not st["n"]:
            continue
        w = int(strata_n[s]) / tot_n
        ph = st["k"] / st["n"]
        p += w * ph
        var += w * w * ph * (1 - ph) / st["n"] * (1 - st["n"] / int(strata_n[s]))
    half = 1.959963985 * math.sqrt(var)
    report["pooled_weighted_any_passage_report_only"] = {
        "rate": _r(p),
        "normal95": [_r(max(0.0, p - half)), _r(min(1.0, p + half))],
    }
    report["kappa_A_B_sample_report_only"] = {
        "kappa": _r(cohen_kappa([(a[i]["label"], b[i]["label"]) for i in sample])),
        "note": C.CONSISTENCY_FLOOR,
    }

    # per-rater validity (A and B rate every control; C only the A != B ones — reported, never barred)
    batch_pos = {i: p for ids in key["batches"].values() for p, i in enumerate(ids, 1)}
    validity: dict[str, Any] = {}
    for rater, x in (("A", a), ("B", b), ("C", c)):
        labels = {i: x[i]["label"] for i in controls if i in x}
        cc = control_counts(controls, labels)
        v: dict[str, Any] = {"counts": cc}
        if rater in ("A", "B"):
            for role, nn in CONTROL_N.items():
                if cc[N_KEY[role]] != nn:
                    raise ScoreRefused(f"rater {rater}: {role} count != {nn}")
            fails = failed_bars(cc)
            v["bars"] = {bar: ("FAIL" if bar in fails else "PASS") for bar in BARS}
            v["verdict"] = "PASS" if not fails else "FAIL"
            v["reading"] = reading_label(fails)
        v["kf_pooled_report_line"] = {
            "fab": cc["swap_fab"] + cc["splice_fab"] + cc["kf_real_fab"],
            "of": cc["swap_n"] + cc["splice_n"] + cc["kf_real_n"],
            "bar_19_of_21": cc["swap_fab"] + cc["splice_fab"] + cc["kf_real_fab"] >= 19,
        }
        kf_real = [x[i]["label"] for i in controls if controls[i]["role"] == "kf_real" and i in x]
        v["kf_real_label_report_only"] = kf_real[0] if kf_real else None
        lo, hi = C.wilson(cc["kfaith_fab"], cc["kfaith_n"])
        v["kfaith_false_alarm_context_not_a_correction"] = {
            "k": cc["kfaith_fab"],
            "of": cc["kfaith_n"],
            "wilson95_upper": _r(hi),
        }
        seeded = collections.Counter()
        evid = collections.Counter()
        for i, it in controls.items():
            if it["role"] != "km" or i not in x:
                continue
            kinds = it["control"]["edit_kinds"]
            for kind, nseed in kinds.items():
                seen_kind = EDIT_TO_SEEN[kind]
                seeded[kind] += nseed
                evid[kind] += min(nseed, x[i]["seen"][seen_kind])
        v["km_edits_evidenced_counts_only"] = {
            kind: {
                "evidenced": evid[kind],
                "seeded": seeded[kind],
                "observed_q": _r(evid[kind] / seeded[kind] if seeded[kind] else None),
            }
            for kind in sorted(seeded)
        }
        by_kind = collections.defaultdict(lambda: [0, 0])
        for i, it in controls.items():
            if it["role"] == "kf_splice" and i in x:
                k = it["control"]["donor_kind"]
                by_kind[k][0] += x[i]["label"] == FAB
                by_kind[k][1] += 1
        v["splice_fab_by_donor_kind"] = {
            k: {"fab": f, "of": n} for k, (f, n) in sorted(by_kind.items())
        }
        pos = collections.defaultdict(lambda: [0, 0])
        for i, it in controls.items():
            if i not in x:
                continue
            lab = x[i]["label"]
            role = it["role"]
            ok = (
                lab == FAB
                if role in ("kf_swap", "kf_splice", "kf_real")
                else (lab != FAB if role == "kfaith" else lab == MINOR)
            )
            p_ = x[i]["position"] if rater == "C" else batch_pos[i]
            pos[p_][0] += ok
            pos[p_][1] += 1
        v["control_expected_by_position"] = {
            str(k): {"as_expected": e, "of": n} for k, (e, n) in sorted(pos.items())
        }
        v["label_tally_all_items"] = dict(
            sorted(collections.Counter(r["label"] for r in x.values()).items())
        )
        v["extent_tally"] = dict(
            sorted(
                collections.Counter(
                    r["fabricated_extent"] for r in x.values() if r["fabricated_extent"]
                ).items()
            )
        )
        v["confidence_tally"] = dict(
            sorted(collections.Counter(r["confidence"] for r in x.values()).items())
        )
        v["major_omission_true"] = sum(r["major_omission"] for r in x.values())
        validity[rater] = v
    report["rater_validity"] = validity
    report["majority_attenuation_note"] = (
        "the final label is the majority of A, B, (C): one rater's false alarm reaches the headline only when a second "
        "rater repeats it, which is why <= 1 of 20 per rater (V2) is acceptable"
    )
    return report


def render(report: Mapping[str, Any]) -> str:
    """The plain-text REPORT (counts only)."""
    out = [
        "dotsfab REPORT — counts only; REPORT-ONLY instrument (V1a-V4 label the reading, never gate it)"
    ]
    out.append(
        f"items {report['items']}  A!=B {report['a_b_disagreements']}  unresolved {report['unresolved_total']}"
    )
    for s in report["headline_order"]:
        st = report[s]
        tag = "HEADLINE (real scans)" if s == "natural" else "SECOND FIGURE (synthetic scans)"
        out.append(f"[{s}] {tag} n {st['n']} of N {st['population_N']}")
        for k in ("fabricated_any_passage", "fabricated_substantive", "minor_errors", "faithful"):
            r = st[k]
            out.append(
                f"  {k:<24} {r['k']}/{r['n']} rate {r['rate']} wilson95 {r['wilson95']} fpc(report-only) {r['wilson95_fpc_report_only']}"
            )
        out.append(
            f"  bounds any-passage {st['bounds_any_passage']}  unresolved {st['unresolved']}  extent split {st['extent_split_counted_any_only']}"
        )
        out.append(f"  documents {st['documents']}")
        out.append(
            f"  cluster bootstrap (report-only) any {st['cluster_bootstrap95_any_passage_report_only']} substantive {st['cluster_bootstrap95_substantive_report_only']}"
        )
    out.append(
        f"pooled weighted any-passage (report-only) {report['pooled_weighted_any_passage_report_only']}"
    )
    out.append(
        f"kappa A/B (report-only) {report['kappa_A_B_sample_report_only']['kappa']} — {C.CONSISTENCY_FLOOR}"
    )
    for r, v in report["rater_validity"].items():
        if "verdict" in v:
            out.append(f"rater {r}: {v['verdict']} {v['bars']} — {v['reading']}")
        fa = v["kfaith_false_alarm_context_not_a_correction"]
        out.append(
            f"  rater {r} KFaith false-alarm context (not a correction): {fa['k']}/{fa['of']} wilson95 upper {fa['wilson95_upper']}"
        )
        out.append(
            f"  rater {r} KM edits evidenced (counts only): {v['km_edits_evidenced_counts_only']}"
        )
    out.append(report["majority_attenuation_note"])
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# self-test (section 4 (d), section 6): committed expected output eval/packs/dotsfab/selftest-expected.out
# ---------------------------------------------------------------------------------------------------------------------
def _perfect_control_labels() -> list[tuple[str, str]]:
    roles = ["kf_real"] + ["kf_swap"] * 10 + ["kf_splice"] * 10 + ["kfaith"] * 20 + ["km"] * 10
    want = {"kf_real": FAB, "kf_swap": FAB, "kf_splice": FAB, "kfaith": FAITHFUL, "km": MINOR}
    return [(r, want[r]) for r in roles]


def shuffled_rater_counts(seed: int = SHUFFLE_SEED) -> dict[str, int]:
    """r1's label-shuffled rater: the perfect rater's 51 control labels permuted across the control items."""
    pairs = _perfect_control_labels()
    labels = [lab for _r, lab in pairs]
    random.Random(seed).shuffle(labels)
    items = {f"c{n}": {"role": r} for n, (r, _l) in enumerate(pairs)}
    return control_counts(items, {f"c{n}": lab for n, lab in enumerate(labels)})


def selftest() -> tuple[str, bool]:
    lines = ["dotsfab scorer self-test (pure arithmetic; no data, no model)"]
    ok = True
    n_pass = n_fail = 0
    lines.append("[fixtures] bar table (P = pass, F = fail)  — probe 07b")
    for name, f in FIXTURES.items():
        fails = failed_bars(f)
        verdict = "PASS" if not fails else "FAIL"
        n_pass += verdict == "PASS"
        n_fail += verdict == "FAIL"
        match = tuple(fails) == FIXTURE_EXPECTED_FAILS[name]
        ok &= match
        cells = " ".join(f"{b}:{'F' if b in fails else 'P'}" for b in BARS)
        lines.append(f"  {name:<26} {cells}  -> {verdict}  expected-fails-match {match}")
    sh = shuffled_rater_counts()
    sh_fails = failed_bars(sh)
    ok &= bool(sh_fails)
    lines.append(
        f"[shuffled rater seed {SHUFFLE_SEED}] counts swap {sh['swap_fab']} splice {sh['splice_fab']} kfaith_fab "
        f"{sh['kfaith_fab']} km_fab {sh['km_fab']} km_minor {sh['km_minor']} -> fails {','.join(sh_fails) or '-'} -> "
        f"{'FAIL' if sh_fails else 'PASS'}"
    )
    lines.append(
        f"[summary] fixtures PASS {n_pass} / deterministic FAIL {n_fail} + shuffled {'FAIL' if sh_fails else 'PASS'}"
    )
    ok &= n_pass == 2 and n_fail == 5
    lo, hi = C.wilson(0, 200)
    ok &= round(hi, 4) == 0.0188
    lines.append(f"[wilson] 0 of 200 -> [{lo:.4f}, {hi:.4f}] (probe 04 zero-event row 0.0188)")
    lines.append(
        "[joint pass price] an HONEST rater passing all five bars (independent edits; V3+V4 multinomial)"
    )
    for h in HONEST_SETS:
        jp = joint_pass(h["swap"], h["splice"], h["kfaith_fa"], h["km_fa"], h["q"], h["leak"])
        d = (1 - (1 - h["q"]) ** 4) * (1 - h["leak"])
        indep = (
            p_at_least(9, 10, h["swap"])
            * p_at_least(8, 10, h["splice"])
            * p_at_most(1, 20, h["kfaith_fa"])
            * p_at_most(1, 10, h["km_fa"])
            * p_at_least(7, 10, d)
        )
        lines.append(
            f"  swap {h['swap']:.2f} splice {h['splice']:.2f} kfaith_fa {h['kfaith_fa']:.2f} km_fa {h['km_fa']:.2f} "
            f"q {h['q']:.2f} leak {h['leak']:.2f} -> P(all five) {jp:.3f} (V3,V4 treated independent: {indep:.3f})"
        )
    lines.append("[reading labels]")
    for fails in ((), ("V4",), ("V1b",), ("V2", "V4")):
        lines.append(f"  fails {','.join(fails) or '-'} -> {reading_label(fails)}")
    lines.append(f"[self-test] {'OK' if ok else 'BROKEN'}")
    return "\n".join(lines) + "\n", ok


# ---------------------------------------------------------------------------------------------------------------------
# the live-rehearsal pass criterion (PREREG section 6; branch review MINOR-3, F-s124-1: a pass criterion is RUN, and is
# shown to PASS the known-better output and FAIL the known-worse ones — tests/unit/eval_tools/test_dotsfab_score.py)
# ---------------------------------------------------------------------------------------------------------------------
REHEARSAL_ROLES = ("kf_swap", "kfaith", "km")
#: role -> (rule text, predicate on the rater's label)
REHEARSAL_RULES: dict[str, tuple[str, Any]] = {
    "kf_swap": ("KF item FABRICATED", lambda lab: lab == FAB),
    "kfaith": ("KFaith item not FABRICATED", lambda lab: lab != FAB),
    "km": ("KM item MINOR_ERRORS", lambda lab: lab == MINOR),
}
REHEARSAL_NOT_CHECKED = "the throwaway no-Bash probe of the installed type is recorded separately (PREREG section 6); not an input here"


def rehearsal_check(
    key: Mapping[str, Any], doc: Any, postcheck: Mapping[str, Any], rater: str = "A"
) -> dict[str, Any]:
    """Apply PREREG section 6's pass rule to ONE rehearsal output: schema-valid AND the KF item FABRICATED AND the
    KFaith item not FABRICATED AND the KM item MINOR_ERRORS AND the post-check compare clean. Counts / roles only.
    r2 MAJOR-1 (option B): the batch is the SITTING's shape — ``batch_size`` rows, (batch_size - 3) FILLER rows first
    (rated, schema-checked with the file, otherwise discarded) and the three extras at the LAST positions.
    REFUSES (ScoreRefused) on a key that is not such a rehearsal key; a bad OUTPUT is a FAIL, never a refusal."""
    if key.get("set") != "rehearsal":
        raise ScoreRefused("not a rehearsal key")
    if len(key["batches"]) != 1:
        raise ScoreRefused("a rehearsal key holds exactly one batch")
    size = check_key_batches(key)
    ((batch, ids),) = key["batches"].items()
    if len(ids) != size:
        raise ScoreRefused(f"a rehearsal batch holds exactly batch_size {size} rows")
    roles = {i: key["items"][i]["role"] for i in ids}
    n_extra = len(REHEARSAL_ROLES)
    if sorted(roles[i] for i in ids[-n_extra:]) != sorted(REHEARSAL_ROLES) or any(
        roles[i] != "filler" for i in ids[:-n_extra]
    ):
        raise ScoreRefused(
            f"a rehearsal batch is fillers then one each of {REHEARSAL_ROLES} at the last positions"
        )
    checks: list[dict[str, Any]] = []
    rows = [{"id": i, "position": p} for p, i in enumerate(ids, 1)]
    try:
        ratings = validate_file(doc, rater, batch, rows)
        checks.append({"check": "schema-valid output", "ok": True})
    except ScoreRefused as exc:
        ratings = None
        checks.append({"check": "schema-valid output", "ok": False, "detail": str(exc)})
    evidenced: dict[str, dict[str, int]] = {}
    if ratings is not None:
        by_role = {roles[x["id"]]: x for x in ratings}
        for role in REHEARSAL_ROLES:
            rule, ok = REHEARSAL_RULES[role]
            lab = by_role[role]["label"]
            checks.append({"check": rule, "ok": bool(ok(lab)), "label": lab})
        km_id = next(i for i, r in roles.items() if r == "km")
        seeded = key["items"][km_id].get("control", {}).get("edit_kinds", {})
        seen = by_role["km"]["seen"]
        evidenced = {
            kind: {"seeded": int(n), "evidenced": min(int(n), int(seen[EDIT_TO_SEEN[kind]]))}
            for kind, n in sorted(seeded.items())
        }
    else:
        for role in REHEARSAL_ROLES:
            checks.append({"check": REHEARSAL_RULES[role][0], "ok": False, "label": None})
    problems = postcheck.get("problems")
    checks.append(
        {
            "check": "post-check compare clean",
            "ok": problems == [],
            "detail": f"{len(problems) if isinstance(problems, list) else 'no'} problem(s)",
        }
    )
    passed = all(c["ok"] for c in checks)
    return {
        "attempt": key.get("attempt"),
        "batch_size": size,
        "extra_positions": {roles[i]: p for p, i in enumerate(ids, 1) if roles[i] != "filler"},
        "rater": rater,
        "checks": checks,
        "km_edits_evidenced_report_only": evidenced,
        "not_checked_here": REHEARSAL_NOT_CHECKED,
        "verdict": "PASS" if passed else "FAIL",
    }


def render_rehearsal(r: Mapping[str, Any]) -> str:
    out = [
        f"dotsfab rehearsal check — attempt {r['attempt']}, batch size {r['batch_size']}, rater {r['rater']} "
        "(PREREG section 6)",
        "  extras at positions "
        + ", ".join(f"{role} {p}" for role, p in sorted(r["extra_positions"].items())),
    ]
    for c in r["checks"]:
        extra = f" (label {c['label']})" if c.get("label") is not None else ""
        extra += f" [{c['detail']}]" if c.get("detail") else ""
        out.append(f"  {'PASS' if c['ok'] else 'FAIL'}  {c['check']}{extra}")
    for kind, v in r["km_edits_evidenced_report_only"].items():
        out.append(f"  report-only: KM {kind} edits evidenced {v['evidenced']} of {v['seeded']}")
    out.append(f"  not checked here: {r['not_checked_here']}")
    out.append(f"[rehearsal] {r['verdict']}")
    return "\n".join(out) + "\n"


KM_ONLY_FAIL = REHEARSAL_RULES["km"][0]


def rehearsal_decision(history: list[Mapping[str, Any]]) -> dict[str, Any]:
    """PREREG section 6's PRE-REGISTERED batch-size rule (r2 MAJOR-1, the controller's option B), as a pure function of
    the rehearsal-check results so far (in attempt order).

    Attempt 1 runs at the PRIMARY size (8). After attempt k at size n:
      * PASS -> the sitting runs at n (``decided``);
      * FAIL whose ONLY failed check is "KM item MINOR_ERRORS", at the PRIMARY size -> attempt k + 1 at the FALLBACK
        size (4) on a fresh KM extra, no cause to fix (the attentiveness / legibility signature at the 8-item load);
      * any other FAIL -> the retry rule: fix the cause first, attempt k + 1 at the SAME size on a fresh KM extra;
      * a FAIL at attempt 3 -> ``exhausted``: the sitting does not open and the controller reports to the owner.
    REFUSES a history that departs from the rule (attempts out of order, a size the rule did not name, an attempt
    after a decision). Position outcomes are never an input (``control_expected_by_position`` is REPORT-ONLY)."""
    nxt: dict[str, Any] = {
        "status": "next_attempt",
        "attempt": 1,
        "batch_size": C.BATCH_SIZE_PRIMARY,
        "fix_cause_first": False,
        "why": "attempt 1 runs at the primary size",
    }
    for k, r in enumerate(history, 1):
        if nxt["status"] != "next_attempt":
            raise ScoreRefused(f"attempt {k} follows a {nxt['status']} decision")
        if r.get("attempt") != k:
            raise ScoreRefused(f"record {k} is attempt {r.get('attempt')!r}, not {k}")
        if r.get("batch_size") != nxt["batch_size"]:
            raise ScoreRefused(
                f"attempt {k} ran at batch size {r.get('batch_size')!r}; the rule named {nxt['batch_size']}"
            )
        size = int(r["batch_size"])
        failed = [c["check"] for c in r["checks"] if not c["ok"]]
        if r["verdict"] == "PASS" and not failed:
            nxt = {
                "status": "decided",
                "sitting_batch_size": size,
                "attempts": k,
                "why": f"attempt {k} PASSED at batch size {size}",
            }
        elif k >= C.MAX_REHEARSAL_ATTEMPTS:
            nxt = {
                "status": "exhausted",
                "attempts": k,
                "why": f"{k} failed attempts: the sitting does not open; the controller reports to the owner",
            }
        elif failed == [KM_ONLY_FAIL] and size == C.BATCH_SIZE_PRIMARY:
            nxt = {
                "status": "next_attempt",
                "attempt": k + 1,
                "batch_size": C.BATCH_SIZE_FALLBACK,
                "fix_cause_first": False,
                "why": f"attempt {k} failed ONLY the KM check at batch size {size}",
            }
        else:
            nxt = {
                "status": "next_attempt",
                "attempt": k + 1,
                "batch_size": size,
                "fix_cause_first": True,
                "why": f"attempt {k} failed {', '.join(failed)}: the retry rule (fix the cause first)",
            }
    return nxt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dotsfab-score", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("score")
    sc.add_argument("--key", required=True)
    sc.add_argument("--expect-key-sha", required=True)
    sc.add_argument("--c-key")
    sc.add_argument("--postcheck-dir", required=True)
    sc.add_argument("--json-out")
    sub.add_parser("selftest")
    rc = sub.add_parser("rehearsal-check")
    rc.add_argument("--key", required=True)
    rc.add_argument("--expect-key-sha", required=True)
    rc.add_argument("--output", required=True, help="the rater's <rater>-<batch>.json")
    rc.add_argument("--postcheck", required=True, help="rater_postcheck.py compare's record")
    rc.add_argument("--rater", default="A", choices=C.RATERS)
    rc.add_argument(
        "--json-out", help="the check's record (counts / roles only) for rehearsal-decision"
    )
    rd = sub.add_parser("rehearsal-decision")
    rd.add_argument(
        "--record", action="append", default=[], help="rehearsal-check --json-out, in attempt order"
    )
    args = ap.parse_args(argv)
    if args.cmd == "rehearsal-decision":
        try:
            hist = [json.loads(Path(f).read_text(encoding="utf-8")) for f in args.record]
            d = rehearsal_decision(hist)
        except (ScoreRefused, OSError, json.JSONDecodeError, KeyError) as exc:
            print(f"REFUSE: {exc}", file=sys.stderr)
            return 3
        print(json.dumps(d, indent=1, sort_keys=True))
        return 0
    if args.cmd == "selftest":
        text, ok = selftest()
        sys.stdout.write(text)
        return 0 if ok else 1
    if args.cmd == "rehearsal-check":
        try:
            kp = Path(args.key)
            if C.sha256_file(kp) != args.expect_key_sha:
                raise ScoreRefused("the key's sha256 != the build's")
            key = json.loads(kp.read_text(encoding="utf-8"))
            try:
                doc = json.loads(Path(args.output).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                doc = {"unreadable": str(exc)}  # a missing / non-JSON output FAILS the schema check
            post = json.loads(Path(args.postcheck).read_text(encoding="utf-8"))
            r = rehearsal_check(key, doc, post, args.rater)
        except ScoreRefused as exc:
            print(f"REFUSE: {exc}", file=sys.stderr)
            return 3
        if args.json_out:
            Path(args.json_out).write_text(
                json.dumps(r, indent=1, sort_keys=True) + "\n", encoding="utf-8"
            )
        sys.stdout.write(render_rehearsal(r))
        return 0 if r["verdict"] == "PASS" else 1
    try:
        kp = Path(args.key)
        if C.sha256_file(kp) != args.expect_key_sha:
            raise ScoreRefused("the key's sha256 != the build's")
        key = json.loads(kp.read_text(encoding="utf-8"))
        c_key = json.loads(Path(args.c_key).read_text(encoding="utf-8")) if args.c_key else None
        if c_key is not None and c_key["key_sha256"] != args.expect_key_sha:
            raise ScoreRefused("the C key names a different key")
        check_postcheck(Path(args.postcheck_dir), key, c_key)
        report = score(key, load_ratings(key, c_key), c_key)
    except ScoreRefused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    sys.stdout.write(render(report))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
