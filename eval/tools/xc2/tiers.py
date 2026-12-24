"""XC2 — the r3 TIER STATES of a predictions file against the XC2-DS-1 key (PREREG-xc2 section 4; one definition).

The pilot kit's ``classify`` / ``fact_key`` / ``norm`` / ``populations`` (scripts/xc2/xc2_lib.py, copied there from the
design probe) MOVED here unchanged, so that the kit and the score read one definition (PREREG section 8: classify lives
in eval/tools/xc2); xc2_lib re-exports them. Added for the main round, never changing what the four return:

  * ``load_items``: the XC2-DS-1 key through the manifest door (``xc2.dataset.load``) and the suite loader;
  * ``load_harness``: a harness-shape predictions file -> {(rep, view): {pid: claims}} for the union and pass-1 views;
  * ``reroute``: the review-m7 check on a tier-1 match (the matcher reads neither polarity nor scope), and from
    PREREG r2 (D-851) the "scope_extra" reroute (``scope_extra_pair``).

Nothing here calls a model, a database or the network.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import t1_w1_rescore as rs

from km.claims import fact_match as fm
from km.common.jsonl import jsonl_lines

DATASET_ID = "XC2-DS-1"
KEY_VERSION = "k1"
VIEWS = ("union", "pass1")
#: fa at its first baseline: every tier-1 aligned pair goes to READING A's raters (PREREG section 2 (i)); its
#: model fact does NOT go to READING B for that reason (the PREREG is silent; the controller's decision, REV.02)
FA_ALL_PAIRS = frozenset({"fa"})

# model-fact classes of READING B / key-fact classes of READING A (the design probe's names)
A_CORRECT_T1, A_PAIRS, A_MISSED, A_EMPTY = (
    "correct_tier1",
    "rater_pairs",
    "missed_no_candidate",
    "missed_empty_item",
)
B_T1, B_UNDECIDED, B_UNALIGNED_KEY, B_UNALIGNED_NOKEY = (
    "tier1_match",
    "undecided_aligned",
    "unaligned_key_passage",
    "unaligned_nokey_passage",
)
STRATUM_B = {B_UNDECIDED: "undecided", B_UNALIGNED_KEY: "key", B_UNALIGNED_NOKEY: "nokey"}


def norm(s: str) -> str:
    """The cache key's text fold (design review m6): NFC, whitespace runs collapsed, stripped — NOTHING ELSE (no
    casefold, no NFKC: "5 mW" / "5 MW" are different facts; EVAL.03: U+00A0, U+202F and U+2009 give one key)."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s or "")).strip()


def fact_key(pid: str, fact: Mapping[str, Any], dataset: str = DATASET_ID) -> str:
    """One model fact's opaque key: the passage and the fact's shown fields, nothing else."""
    parts = [
        KEY_VERSION,
        dataset,
        pid,
        norm(fact.get("entity_surface", "")),
        norm(fact.get("attribute_surface", "")),
        norm(fact.get("value_raw", "")),
        norm(str(fact.get("polarity", ""))),
        json.dumps(fact.get("scope") or {}, sort_keys=True, ensure_ascii=False),
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def pair_key(pid: str, gi: int, fkey: str, dataset: str = DATASET_ID) -> str:
    """READING A's cache key (PREREG section 9): (dataset id, passage id, key fact index, the candidate's B key)."""
    return hashlib.sha256(
        "\x1f".join([KEY_VERSION, dataset, pid, str(gi), fkey]).encode()
    ).hexdigest()


def classify(
    items: Sequence[Any], preds: Mapping[str, Sequence[Mapping[str, Any]]]
) -> list[dict[str, Any]]:
    """Per passage: the class of every key fact (READING A) and of every model fact (READING B) under the r3 tiers.
    A key fact that is not a tier-1 MATCH is adjudicated against EVERY model fact of the passage that is not the
    tier-1 partner of some key fact (never only the matcher's greedy partner: PREREG section 4)."""
    pol = rs.policy_g()
    out: list[dict[str, Any]] = []
    for it in items:
        g = [rs._gold_dict(c) for c in it.claims]
        p = [dict(x) for x in preds.get(it.id, [])]
        gs = [rs._gside(x, f"gold:{it.id}:{i}") for i, x in enumerate(g)]
        ps = [rs._pside(x, f"pred:{it.id}:{i}") for i, x in enumerate(p)]
        res = fm.align(gs, ps, policy=pol, text=it.text, embedder=None)
        by_g = {gi: (pi, v) for gi, pi, v in res.pairs}
        by_p = {pi: (gi, v) for gi, pi, v in res.pairs}
        t1_p = {pi for pi, (_gi, v) in by_p.items() if v.verdict == "MATCH"}
        cands = [pi for pi in range(len(p)) if pi not in t1_p]
        keys: list[dict[str, Any]] = []
        for gi in range(len(g)):
            pi, v = by_g.get(gi, (None, None))
            if v is not None and v.verdict == "MATCH":
                keys.append(
                    {"gi": gi, "cls": A_CORRECT_T1, "pi": pi, "cands": [], "greedy": "match"}
                )
                continue
            greedy = "undecided" if v is not None else "none"
            cls = A_PAIRS if cands else (A_EMPTY if not p else A_MISSED)
            keys.append({"gi": gi, "cls": cls, "pi": pi, "cands": list(cands), "greedy": greedy})
        facts: list[dict[str, Any]] = []
        for pi in range(len(p)):
            if pi in by_p:
                cls = B_T1 if by_p[pi][1].verdict == "MATCH" else B_UNDECIDED
            else:
                cls = B_UNALIGNED_KEY if g else B_UNALIGNED_NOKEY
            facts.append({"pi": pi, "cls": cls, "key": fact_key(it.id, p[pi])})
        out.append({"pid": it.id, "language": it.language, "keys": keys, "facts": facts, "pred": p})
    return out


def populations(rows: Sequence[Mapping[str, Any]]) -> dict[str, tuple[int, int]]:
    """language -> (model facts that are not a tier-1 match, candidate pairs): the two rated populations."""
    t: dict[str, list[int]] = {}
    for r in rows:
        c = t.setdefault(r["language"], [0, 0])
        c[0] += sum(f["cls"] != B_T1 for f in r["facts"])
        c[1] += sum(len(k["cands"]) for k in r["keys"])
    return {lang: (c[0], c[1]) for lang, c in sorted(t.items())}


# ---------------------------------------------------------------------------------------------- main-round additions
def reroute(key: Mapping[str, Any], model: Mapping[str, Any]) -> str | None:
    """Review m7 (a) on a tier-1 match, by the PREREG's plain wording: "polarity" when the model fact's polarity
    differs from the key's; else "scope_empty" / "scope_differs" when the key fact carries a scope that the model
    fact's scope does not equal (the empty scope included: F10's scope-only split reads "scope_empty"); else
    (PREREG r2, D-851 / OI-1119) "scope_extra" when the KEY fact carries no scope and the model fact does — the
    match goes to the raters and the fact to READING B, so a qualifier the key lacks is scored by ONE rule whichever
    path reached it (``scope_extra_pair``; xc2.score._a_outcome); else None."""
    kp = str(key.get("polarity") or "affirms")
    mp = str(model.get("polarity") or "affirms")
    if kp != mp:
        return "polarity"
    ks = dict(key.get("scope") or {})
    ms = dict(model.get("scope") or {})
    if ks and ms != ks:
        return "scope_empty" if not ms else "scope_differs"
    if scope_extra_pair(key, model):
        return "scope_extra"
    return None


def scope_extra_pair(key: Mapping[str, Any], model: Mapping[str, Any]) -> bool:
    """PREREG r2 (D-851): the model fact carries a scope and the key fact carries none (the one direction the
    r2 READING A rule reads; a scoped key against an unscoped model fact is the registered scope-only PARTIAL)."""
    return not dict(key.get("scope") or {}) and bool(dict(model.get("scope") or {}))


def load_items(ds_dir: Path | None = None) -> tuple[list[Any], str]:
    """The XC2-DS-1 items (every language, fa included) through the manifest door; (items, manifest sha256)."""
    from km.evalx.goldset import load_suite
    from xc2 import dataset as ds

    d = ds.load(ds_dir) if ds_dir is not None else ds.load()
    suite = load_suite(d.ds_dir, "extraction", corpus_root=d.ds_dir / ds.CORPUS_SUBDIR)
    return list(suite.items), d.manifest_sha256


def load_harness(path: Path) -> dict[tuple[int, str], dict[str, list[dict[str, Any]]]]:
    """A harness-shape predictions file (eval/tools/xc2/run.py) -> {(rep, view): {pid: claims}}. The pass-1 view is
    the union's claims sighted in valid pass 1 (run.py:fmg_view's rule). A row with a plane error refuses."""
    out: dict[tuple[int, str], dict[str, list[dict[str, Any]]]] = {}
    for n, ln in enumerate(jsonl_lines(Path(path).read_text(encoding="utf-8")), 1):
        if not ln.strip():
            continue
        r = json.loads(ln)
        if r.get("error"):
            raise ValueError(
                f"predictions line {n}: a row carries a plane error (a void run is never read)"
            )
        rep, pid = int(r["rep"]), str(r["pid"])
        claims = [dict(c) for c in r.get("claims") or []]
        for view in VIEWS:
            got = out.setdefault((rep, view), {})
            if pid in got:
                raise ValueError(f"predictions: passage line {n} appears twice in rep {rep}")
            got[pid] = [c for c in claims if view == "union" or 1 in (c.get("passes") or [])]
    return out


def key_fact_row(c: Any) -> dict[str, Any]:
    """A key fact's polarity and scope as the reroute check reads them."""
    return {
        "polarity": getattr(c, "polarity", None) or "affirms",
        "scope": dict(getattr(c, "scope", None) or {}),
    }


def tier_states(
    items: Sequence[Any], preds: Mapping[tuple[int, str], Mapping[str, Sequence[Mapping[str, Any]]]]
) -> dict[tuple[int, str], list[dict[str, Any]]]:
    """(rep, view) -> ``classify``'s rows, each key fact carrying ``reroute``: None when its tier-1 match stands,
    else why its pair goes to READING A's raters ("polarity" / "scope_empty" / "scope_differs": review m7, the fact
    to READING B too; "scope_extra": PREREG r2, the fact to READING B too; "fa_first_baseline": PREREG section 2
    (i), READING A only)."""
    by_id = {it.id: it for it in items}
    out: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for rv in sorted(preds):
        rows = classify(items, preds[rv])
        for r in rows:
            it = by_id[r["pid"]]
            for k in r["keys"]:
                k["reroute"] = None
                if k["cls"] == A_CORRECT_T1:
                    why = reroute(key_fact_row(it.claims[k["gi"]]), r["pred"][k["pi"]])
                    if why is None and r["language"] in FA_ALL_PAIRS:
                        why = "fa_first_baseline"
                    k["reroute"] = why
        out[rv] = rows
    return out


#: the reroutes that send the tier-1 matched FACT to READING B as well ("scope_extra": PREREG r2 — the r2 rule
#: reads the fact's READING B label; for fa it takes precedence over "fa_first_baseline", which sends none)
REROUTE_TO_B = frozenset({"polarity", "scope_empty", "scope_differs", "scope_extra"})


def rated_keys(row: Mapping[str, Any], k: Mapping[str, Any]) -> list[tuple[int, str]]:
    """The candidate model facts a key fact is adjudicated against in READING A: (pi, pair cache key). Every
    candidate of its passage; for a rerouted tier-1 match, its partner alone ("the pair goes to the raters") —
    except a "scope_extra" reroute (PREREG r2, review m9): its partner FIRST and then every candidate of its
    passage (the model facts that are no key fact's tier-1 partner), as on the rater path, so an unscoped
    statement beside the scoped partner is rated too."""
    pis: list[int] = list(k["cands"])
    if k["cls"] == A_CORRECT_T1:
        pis = [int(k["pi"])] if k.get("reroute") is not None else []
        if k.get("reroute") == "scope_extra":
            pis += [int(f["pi"]) for f in row["facts"] if f["cls"] != B_T1 and f["pi"] != k["pi"]]
    return [(pi, pair_key(row["pid"], int(k["gi"]), row["facts"][pi]["key"])) for pi in pis]


def b_reroutes(row: Mapping[str, Any], f: Mapping[str, Any]) -> list[str]:
    """The reroute reasons that send a tier-1 matched model fact to READING B (empty for any other fact)."""
    if f["cls"] != B_T1:
        return []
    return sorted(
        str(k["reroute"])
        for k in row["keys"]
        if k["cls"] == A_CORRECT_T1 and k["pi"] == f["pi"] and k.get("reroute") in REROUTE_TO_B
    )


def needs_b(row: Mapping[str, Any], f: Mapping[str, Any]) -> bool:
    """Whether a model fact carries a READING B label: not a tier-1 match, or a tier-1 match rerouted by m7."""
    if f["cls"] != B_T1:
        return True
    return any(
        k["cls"] == A_CORRECT_T1 and k["pi"] == f["pi"] and k.get("reroute") in REROUTE_TO_B
        for k in row["keys"]
    )


def digest(states: Mapping[tuple[int, str], Sequence[Mapping[str, Any]]]) -> str:
    """A label-free sha256 of the tier states (classes, reroutes, candidates, fact keys): stamped at the stage and
    recomputed by the score, which refuses another."""
    slim = {
        f"{rep}|{view}": [
            {
                "pid": r["pid"],
                "keys": [
                    [k["gi"], k["cls"], k["pi"], k["cands"], k["greedy"], k.get("reroute")]
                    for k in r["keys"]
                ],
                "facts": [[f["pi"], f["cls"], f["key"]] for f in r["facts"]],
            }
            for r in rows
        ]
        for (rep, view), rows in sorted(states.items())
    }
    return hashlib.sha256(json.dumps(slim, sort_keys=True).encode()).hexdigest()
