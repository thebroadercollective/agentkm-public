"""The OI-258 reading (PREREG-oi258 §6-§8). REPORT-ONLY: no PASS/FAIL, no km.strata_gates row (D-IMPL-278 decision 1).

The pure core ``run(pages)`` takes in-memory PageInputs (tests drive it on synthetic data). The CLI ``main()`` is the only
path that reads authored references, and it REFUSES (exit 3) unless the PREREG tag exists and the PREREG file at the tag is
byte-equal to the working copy; its first act after that is the raster-set assertion (exit 4).

Criteria: C1 incidence (ABSENT entries on READABLE pages = DROPs; DEGRADED beside it), C2 detector recall/precision against
page truth ">= 1 DROP"; known-good floors (self, twin, OCR prose); known-worse arms (planted deletion, planted substitution,
shuffled); the CONSUMER rule (PREREG §8).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from oi258 import detectors, match

TAG = "oi258-prereg-r1"
PREREG = Path("eval/packs/oi258/PREREG-oi258.md")
#: the frozen INSTRUMENT (r3 MINOR-3): a post-tag change to any of these is by construction a new pre-registration
PINNED_CODE = tuple(
    Path(f"eval/tools/oi258/{m}.py")
    for m in ("match", "detectors", "check", "packs", "validate", "reading")
)
SEED = 258
PLANT_K = (1, 3, 8)
SUBST_K = (1, 3)
SUBST_CHAR = "¤"
REMOVE_LINE_COVER = (
    0.6  # an OCR line is part of an entry when >= 60 % of the line's 4-grams lie in the entry
)
#: CONSUMER rule (PREREG §8)
C_MIN_NATURAL_DROP_PAGES = 2
C_PLANT_K = 3
C_PLANT_RECALL_MIN = 0.8
C_MARGIN_OVER_RANDOM = 0.3
C_MIN_PLANTED_PAGES = 20
C_MAX_FLAG_RATE = 0.10
C_SUBST_TOLERANCE = 0.05
C_MIN_SUBST_PAGES = (
    10  # cond 4 needs >= 10 ATTAINABLE substitution pages, else it FAILS (r3 MINOR-1)
)
C_NATURAL_FLAGGED_MIN = 1
DETECTORS = ("D1", "D2", "D1_or_D2")


@dataclass
class PageInput:
    page_id: str
    stratum: str
    entries: list[tuple[str, str]]  # (kind, text)
    prose: list[str]
    ocr_md: str
    tier: str = "no_ref"
    route: str = "unknown"
    language: str = "und"
    doc_d2: dict[int, tuple[int, int]] = field(
        default_factory=dict
    )  # {page: (ocr_chars, bands)} for the whole document
    twin_md: str | None = None


def _page_no(page_id: str) -> int:
    return int(page_id.split(":")[1])


def category(entries: Sequence[tuple[str, str]]) -> str:
    c = Counter(k for k, _ in entries)
    return c.most_common(1)[0][0] if c else "none"


def score(
    entries: Sequence[tuple[str, str]],
    prose: Sequence[str],
    ocr_md: str,
    theta_abs: float,
    theta: float,
) -> dict:
    pg = match.grams(match.normalise(ocr_md))
    covs = [match.coverage(t, pg) for _, t in entries]
    bands = [match.band(c, theta_abs, theta) for c in covs]
    pcovs = [c for c in (match.coverage(t, pg) for t in match.prose_lines(prose)) if c is not None]
    floor, kind = match.page_floor(pcovs, [c for c in covs if c is not None], theta_abs)
    ok = match.readable(floor)
    return {
        "covs": covs,
        "bands": bands,
        "prose_covs": pcovs,
        "floor": floor,
        "floor_kind": kind,
        "readable": ok,
        "drop": ok and match.ABSENT in bands,
    }


def detect(p: PageInput, md: str) -> dict[str, bool | None]:
    d1 = detectors.d1_ordinal_gap(md)["flag"]
    doc = dict(p.doc_d2)
    pno = _page_no(p.page_id)
    if pno in doc:
        doc[pno] = (detectors.ocr_chars(md), doc[pno][1])
        d2 = detectors.d2_flags(doc).get(pno)
    else:
        d2 = None
    return {"D1": d1, "D2": d2, "D1_or_D2": bool(d1 or d2)}


def _entry_lines(ocr_md: str, entry: str) -> list[int]:
    eg = match.grams(match.normalise(entry))
    hits = []
    for i, ln in enumerate(ocr_md.splitlines()):
        lg = match.grams(match.normalise(ln))
        if len(lg) >= 1 and len(lg & eg) / len(lg) >= REMOVE_LINE_COVER:
            hits.append(i)
    return hits


def remove_entries(ocr_md: str, entries: Iterable[str]) -> str:
    lines = ocr_md.splitlines()
    drop: set[int] = set()
    for e in entries:
        drop.update(_entry_lines(ocr_md, e))
    return "\n".join(ln for i, ln in enumerate(lines) if i not in drop)


def substitute_entry(ocr_md: str, entry: str, theta_abs: float, theta: float) -> str | None:
    """Replace evenly spaced letters of the entry's OCR lines until the entry reads below theta; None if it cannot land in
    the DEGRADED band (it fell to ABSENT first, or it has no matched line)."""
    idx = _entry_lines(ocr_md, entry)
    if not idx:
        return None
    lines = ocr_md.splitlines()
    pos = [
        (i, j) for i in idx for j, ch in enumerate(lines[i]) if ch.isalpha()
    ]  # letters only: an ordinal is never touched
    for n in range(1, len(pos) + 1):
        step = len(pos) / n
        chosen = {pos[int(s * step)] for s in range(n)}
        new = [
            "".join(SUBST_CHAR if (i, j) in chosen else ch for j, ch in enumerate(ln))
            if i in idx
            else ln
            for i, ln in enumerate(lines)
        ]
        md = "\n".join(new)
        cov = match.coverage(entry, match.grams(match.normalise(md)))
        if cov is not None and cov < theta:
            return md if cov >= theta_abs else None
    return None


def _rate(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


def confusion(truth: Sequence[bool], flags: Sequence[bool | None]) -> dict:
    tp = fp = fn = tn = ab = 0
    for t, f in zip(truth, flags, strict=True):
        if f is None:
            ab += 1
        elif f and t:
            tp += 1
        elif f:
            fp += 1
        elif t:
            fn += 1
        else:
            tn += 1
    n = tp + fp + fn + tn
    inc = _rate(tp + fn, n)
    fr = _rate(tp + fp, n)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "abstain": ab,
        "recall": _rate(tp, tp + fn),
        "precision": _rate(tp, tp + fp),
        "flag_rate": fr,
        "baseline_always": {"recall": 1.0 if tp + fn else None, "precision": inc},
        "baseline_never": {"recall": 0.0 if tp + fn else None, "precision": None},
        "baseline_random_same_rate": {"recall": fr, "precision": inc},
    }


def run(pages: Sequence[PageInput], seed: int = SEED) -> dict:
    out: dict = {
        "report_only": True,
        "seed": seed,
        "theta_abs": match.THETA_ABS,
        "theta": match.THETA,
    }
    strata = sorted({p.stratum for p in pages})
    S = {
        p.page_id: score(p.entries, p.prose, p.ocr_md, match.THETA_ABS, match.THETA) for p in pages
    }
    D = {p.page_id: detect(p, p.ocr_md) for p in pages}

    # ---- C1
    c1: dict = {}
    for st in strata:
        ps = [p for p in pages if p.stratum == st]
        rd = [p for p in ps if S[p.page_id]["readable"]]
        lb: Counter = Counter()
        by: dict[str, Counter] = defaultdict(Counter)
        for p in ps:
            s = S[p.page_id]
            for (_, t), b in zip(p.entries, s["bands"], strict=True):
                lb[f"{match.length_band(t)}:{b}{'' if s['readable'] else ':unreadable_page'}"] += 1
            for dim, val in (
                ("tier", p.tier),
                ("route", p.route),
                ("category", category(p.entries)),
                ("language", p.language),
            ):
                by[dim][f"{val}:pages"] += 1
                by[dim][f"{val}:readable"] += int(s["readable"])
                by[dim][f"{val}:drop_pages"] += int(s["drop"])
        bands_all = Counter(b for p in rd for b in S[p.page_id]["bands"])
        c1[st] = {
            "pages": len(ps),
            "readable_pages": len(rd),
            "damage_dominated_pages": sum(
                1
                for p in ps
                if S[p.page_id]["floor_kind"] != "no-floor" and not S[p.page_id]["readable"]
            ),
            "no_floor_pages": sum(1 for p in ps if S[p.page_id]["floor_kind"] == "no-floor"),
            "entry_floored_pages": sum(
                1 for p in ps if S[p.page_id]["floor_kind"] == "entry-floored"
            ),
            "drop_pages": sum(1 for p in rd if S[p.page_id]["drop"]),
            "drop_page_share": _rate(sum(1 for p in rd if S[p.page_id]["drop"]), len(rd)),
            "rule_of_three_upper_bound_if_zero": _rate(3, len(rd)),
            "entries_on_readable_pages": sum(bands_all.values()),
            "entry_bands_on_readable_pages": dict(sorted(bands_all.items())),
            "entry_drop_rate": _rate(bands_all[match.ABSENT], sum(bands_all.values())),
            "entry_degraded_rate": _rate(bands_all[match.DEGRADED], sum(bands_all.values())),
            "by_length_band": dict(sorted(lb.items())),
            "by": {k: dict(sorted(v.items())) for k, v in by.items()},
        }
    out["C1"] = c1

    # ---- band sweep (drop pages per stratum)
    sweep: dict = {}
    for ta in match.THETA_ABS_SWEEP:
        for th in match.THETA_SWEEP:
            key = f"theta_abs={ta},theta={th}"
            sweep[key] = {
                st: sum(
                    1
                    for p in pages
                    if p.stratum == st and score(p.entries, p.prose, p.ocr_md, ta, th)["drop"]
                )
                for st in strata
            }
    out["band_sweep_drop_pages"] = sweep

    # ---- C2
    c2: dict = {}
    for st in strata:
        rd = [p for p in pages if p.stratum == st and S[p.page_id]["readable"]]
        truth = [S[p.page_id]["drop"] for p in rd]
        c2[st] = {d: confusion(truth, [D[p.page_id][d] for p in rd]) for d in DETECTORS}
    out["C2"] = c2

    # ---- known-good floors
    selfc = Counter()
    for p in pages:
        s = score(
            p.entries,
            p.prose,
            "\n".join(t for _, t in p.entries) + "\n" + "\n".join(p.prose),
            match.THETA_ABS,
            match.THETA,
        )
        selfc.update(s["bands"])
    twin = Counter()
    twin_pages = 0
    for p in pages:
        if p.twin_md is not None:
            twin_pages += 1
            twin.update(score(p.entries, p.prose, p.twin_md, match.THETA_ABS, match.THETA)["bands"])
    prose_floor = Counter()
    for p in pages:
        if (
            p.stratum == "S1"
            and p.tier == "light"
            and S[p.page_id]["floor_kind"] == "prose"
            and S[p.page_id]["readable"]
        ):
            prose_floor.update(match.band(c) for c in S[p.page_id]["prose_covs"])
    out["floors"] = {
        "self_arm_entry_bands": dict(selfc),
        "twin_arm_pages": twin_pages,
        "twin_arm_entry_bands": dict(twin),
        "twin_arm_false_absent_rate": _rate(twin[match.ABSENT], sum(twin.values())),
        "ocr_prose_floor_light_S1_line_bands": dict(prose_floor),
        "ocr_prose_false_absent_rate": _rate(prose_floor[match.ABSENT], sum(prose_floor.values())),
        "empty_text_arm_entry_absent_share": 1.0,
    }

    # ---- known-worse arms (seeded)
    rng = random.Random(seed)
    planted: dict = {}
    for st in strata:
        base = [
            p
            for p in pages
            if p.stratum == st and S[p.page_id]["readable"] and not S[p.page_id]["drop"]
        ]
        untouched = {d: [D[p.page_id][d] for p in base] for d in DETECTORS}
        row: dict = {
            "zero_drop_readable_pages": len(base),
            "untouched_flag_rate": {
                d: _rate(
                    sum(1 for f in untouched[d] if f), sum(1 for f in untouched[d] if f is not None)
                )
                for d in DETECTORS
            },
        }
        for k in PLANT_K:
            n_pages = n_ent = n_abs = 0
            flags: dict[str, list[bool | None]] = {d: [] for d in DETECTORS}
            for p in base:
                rec = [
                    t
                    for (_, t), b in zip(p.entries, S[p.page_id]["bands"], strict=True)
                    if b == match.RECOVERED
                ]
                if len(rec) < k:
                    continue
                pick = rng.sample(rec, k)
                md = remove_entries(p.ocr_md, pick)
                pg = match.grams(match.normalise(md))
                n_pages += 1
                n_ent += k
                n_abs += sum(1 for t in pick if match.band(match.coverage(t, pg)) == match.ABSENT)
                for d, f in detect(p, md).items():
                    flags[d].append(f)
            row[f"deletion_k={k}"] = {
                "planted_pages": n_pages,
                "planted_entries": n_ent,
                "M_reads_absent": n_abs,
                "M_absent_recall": _rate(n_abs, n_ent),
                "detector_page_recall": {
                    d: _rate(
                        sum(1 for f in flags[d] if f), sum(1 for f in flags[d] if f is not None)
                    )
                    for d in DETECTORS
                },
            }
        for k in SUBST_K:
            conf: Counter = Counter()
            unattainable = 0
            flags = {d: [] for d in DETECTORS}
            for p in base:
                rec = [
                    t
                    for (_, t), b in zip(p.entries, S[p.page_id]["bands"], strict=True)
                    if b == match.RECOVERED
                ]
                if len(rec) < k:
                    continue
                pick = rng.sample(rec, k)
                md: str | None = p.ocr_md
                for t in pick:
                    md = (
                        substitute_entry(md, t, match.THETA_ABS, match.THETA)
                        if md is not None
                        else None
                    )
                if md is None:
                    unattainable += 1
                    continue
                pg = match.grams(match.normalise(md))
                for t in pick:
                    conf[f"{match.length_band(t)}:{match.band(match.coverage(t, pg))}"] += 1
                for d, f in detect(p, md).items():
                    flags[d].append(f)
            row[f"substitution_k={k}"] = {
                "planted_band_by_length": dict(sorted(conf.items())),
                "unattainable_pages": unattainable,
                "detector_flag_rate": {
                    d: _rate(
                        sum(1 for f in flags[d] if f), sum(1 for f in flags[d] if f is not None)
                    )
                    for d in DETECTORS
                },
            }
        planted[st] = row
    out["planted"] = planted

    shuffled: dict = {}
    for st in strata:
        ps = [p for p in pages if p.stratum == st]
        c = Counter()
        for i, p in enumerate(ps):
            others = [
                q
                for q in ps[i + 1 :] + ps[:i]
                if q.page_id.split(":")[0] != p.page_id.split(":")[0]
            ]
            if others:
                c.update(
                    score(p.entries, p.prose, others[0].ocr_md, match.THETA_ABS, match.THETA)[
                        "bands"
                    ]
                )
        shuffled[st] = {
            "entry_bands": dict(c),
            "absent_share": _rate(c[match.ABSENT], sum(c.values())),
        }
    out["shuffled"] = shuffled

    out["consumer"] = consumer(pages, S, D)
    return out


def consumer(pages: Sequence[PageInput], S: dict, D: dict) -> dict:
    """PREREG §8, evaluated on S1 light/medium readable pages. A recorded outcome, never a gate."""
    lm = [
        p
        for p in pages
        if p.stratum == "S1" and p.tier in ("light", "medium") and S[p.page_id]["readable"]
    ]
    sub = run_planted_only(lm)
    natural = [p for p in lm if S[p.page_id]["drop"]]
    cond1 = len(natural) >= C_MIN_NATURAL_DROP_PAGES
    per: dict = {}
    for d in ("D1", "D1_or_D2"):
        untouched = [D[p.page_id][d] for p in lm if not S[p.page_id]["drop"]]
        ur = (
            _rate(sum(1 for f in untouched if f), sum(1 for f in untouched if f is not None)) or 0.0
        )
        pr = sub["deletion"].get(d)
        npl = sub["deletion_pages"]
        sr = sub["substitution"].get(d)
        nat_flag = sum(1 for p in natural if D[p.page_id][d])
        c2 = (
            npl >= C_MIN_PLANTED_PAGES
            and pr is not None
            and pr >= C_PLANT_RECALL_MIN
            and pr >= ur + C_MARGIN_OVER_RANDOM
        )
        c3 = ur <= C_MAX_FLAG_RATE
        nsub = sub["substitution_pages"]
        c4 = sr is not None and nsub >= C_MIN_SUBST_PAGES and sr <= ur + C_SUBST_TOLERANCE
        c5 = nat_flag >= C_NATURAL_FLAGGED_MIN
        per[d] = {
            "planted_pages_k3": npl,
            "planted_recall_k3": pr,
            "untouched_flag_rate": ur,
            "substitution_flag_rate": sr,
            "substitution_attainable_pages": nsub,
            "natural_drop_pages_flagged": nat_flag,
            "natural_recall": _rate(nat_flag, len(natural)),
            "natural_n": len(natural),
            "cond2_planted_separation": c2,
            "cond3_flag_rate": c3,
            "cond4_not_on_substitution": c4,
            "cond5_flags_natural": c5,
            "all": bool(cond1 and c2 and c3 and c4 and c5),
        }
    chosen = [
        d for d, v in per.items() if v["all"]
    ]  # both qualify -> the simpler detector, D1 (PREREG §8)
    return {
        "population": "S1 light+medium readable pages",
        "pages": len(lm),
        "cond1_natural_drop_pages": len(natural),
        "cond1": cond1,
        "per_detector": per,
        "outcome": f"PROPOSE_WARN_ONLY_GUARD:{chosen[0]}" if chosen else "REPORT_ONLY_IN_WAVE_9",
    }


def run_planted_only(pages: Sequence[PageInput], seed: int = SEED + 1) -> dict:
    """The consumer rule's own planted arm (k = C_PLANT_K deletions; k = 1 substitution) on its population."""
    rng = random.Random(seed)
    dels: dict[str, list[bool | None]] = {d: [] for d in DETECTORS}
    subs: dict[str, list[bool | None]] = {d: [] for d in DETECTORS}
    n = nsub = 0
    for p in pages:
        s = score(p.entries, p.prose, p.ocr_md, match.THETA_ABS, match.THETA)
        if s["drop"]:
            continue
        rec = [t for (_, t), b in zip(p.entries, s["bands"], strict=True) if b == match.RECOVERED]
        if len(rec) < C_PLANT_K:
            continue
        n += 1
        for d, f in detect(p, remove_entries(p.ocr_md, rng.sample(rec, C_PLANT_K))).items():
            dels[d].append(f)
        md = substitute_entry(p.ocr_md, rng.choice(rec), match.THETA_ABS, match.THETA)
        if md is not None:
            nsub += 1
            for d, f in detect(p, md).items():
                subs[d].append(f)

    def r(v: list[bool | None]) -> float | None:
        return _rate(sum(1 for f in v if f), sum(1 for f in v if f is not None))

    return {
        "deletion_pages": n,
        "substitution_pages": nsub,
        "deletion": {d: r(v) for d, v in dels.items()},
        "substitution": {d: r(v) for d, v in subs.items()},
    }


# --------------------------------------------------------------------------- CLI (reads references: tag-gated)


def tag_gate(repo: Path) -> None:
    def git(*a: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *a], capture_output=True)

    if git("rev-parse", "--verify", "--quiet", f"refs/tags/{TAG}").returncode != 0:
        print(
            f"REFUSE: tag {TAG} does not exist — no reference is read before the pre-registration is tagged",
            file=sys.stderr,
        )
        raise SystemExit(3)
    for path in (PREREG, *PINNED_CODE):
        at_tag = git("show", f"{TAG}:{path}")
        if at_tag.returncode != 0 or at_tag.stdout != (repo / path).read_bytes():
            print(f"REFUSE: {path} differs from its content at {TAG}", file=sys.stderr)
            raise SystemExit(3)


def raster_gate(freeze: dict, capture_sha: Path, capture_root: Path) -> None:
    shas = {
        ln.split("  ", 1)[1]: ln.split("  ", 1)[0]
        for ln in capture_sha.read_text().splitlines()
        if ln
    }
    ids = [x for v in freeze["page_lists"].values() for x in v] + [
        x for v in freeze["canaries"].values() for x in v
    ]
    bad = []
    for x in ids:
        d, p = x.split(":")
        rel = f"rasters/{d}/{p}.png"
        f = capture_root / rel
        if (
            rel not in shas
            or not f.is_file()
            or hashlib.sha256(f.read_bytes()).hexdigest() != shas[rel]
        ):
            bad.append(x)
    if bad:
        print(
            f"REFUSE: {len(bad)} frozen/canary rasters missing or not hash-equal to the capture list",
            file=sys.stderr,
        )
        raise SystemExit(4)


def main(argv: Sequence[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--freeze", type=Path, required=True)
    ap.add_argument("--capture-sha", type=Path, required=True)
    ap.add_argument("--capture-root", type=Path, default=Path("/srv/km/derived-w9a-capture"))
    ap.add_argument(
        "--refs", type=Path, required=True, help="local-only dir of validated authored references"
    )
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    tag_gate(a.repo)
    freeze = json.loads(a.freeze.read_text())
    raster_gate(freeze, a.capture_sha, a.capture_root)
    pages = load_pages(freeze, a.refs, a.capture_root)
    # alignment-suspect pages (p03): an OCR-join suspect is reported, never scored; a twin-join suspect leaves the twin arm
    ocr_suspect = set(freeze.get("alignment_suspect_ocr_join", []))
    twin_suspect = set(freeze.get("alignment_suspect_twin_join", []))
    for p in pages:
        if p.page_id in twin_suspect:
            p.twin_md = None
    res = run([p for p in pages if p.page_id not in ocr_suspect])
    res["alignment_suspect_not_scored"] = sorted(ocr_suspect & {p.page_id for p in pages})
    res["twin_arm_alignment_suspect_dropped"] = sorted(twin_suspect & {p.page_id for p in pages})
    a.out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")


def load_pages(freeze: dict, refs: Path, capture_root: Path) -> list[PageInput]:
    """Assemble PageInputs from the VALIDATED reference files (refs/<stratum>/<page>.json, each {page_id, stratum, tier,
    route, language, entries:[[kind, text]], prose:[...], ref_block}) — written by the post-tag validation step from the
    agent outputs through check.check_ra / check_rb + check.ra_entries; pages failing the structure check are excluded and
    counted there. OCR markdown, D2 inputs and the twin page come from the capture."""
    pages: list[PageInput] = []
    pt = capture_root / "pagetext"
    band_cache: dict[str, dict[int, tuple[int, int]]] = {}
    for f in sorted(refs.glob("*/*.json")):
        r = json.loads(f.read_text())
        d, p = r["page_id"].split(":")
        if d not in band_cache:
            doc: dict[int, tuple[int, int]] = {}
            for j in sorted((pt / d).glob("*.json")):
                jj = json.loads(j.read_text())
                if jj.get("source") == "ocr":
                    png = capture_root / "rasters" / d / j.name.replace(".json", ".png")
                    doc[int(jj["page"])] = (
                        detectors.ocr_chars(jj.get("markdown") or ""),
                        detectors.band_count(png),
                    )
            band_cache[d] = doc
        twin = r.get("twin_sha256")
        twin_md = None
        if twin:
            tj = json.loads((pt / twin / f"{p}.json").read_text())
            twin_md = tj["markdown"] if tj.get("source") == "native" else None
        pages.append(
            PageInput(
                page_id=r["page_id"],
                stratum=r["stratum"],
                entries=[(k, t) for k, t in r["entries"]],
                prose=r["prose"],
                ocr_md=json.loads((pt / d / f"{p}.json").read_text())["markdown"] or "",
                tier=r.get("tier", "no_ref"),
                route=r.get("route", "unknown"),
                language=r.get("language", "und"),
                doc_d2=band_cache[d],
                twin_md=twin_md,
            )
        )
    return pages


if __name__ == "__main__":
    main()
