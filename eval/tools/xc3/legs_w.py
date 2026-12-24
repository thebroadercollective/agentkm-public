"""XC3 LEG S WEIGHTS (B-CARD; DESIGN-XC3 r1 3.3; owner R-146-46: a label a third read settled counts less).

For ONE arm's Leg S label round (a main round of the xc2 kit: its run root and counts), the per-passage weighted rows
of FR (READING A: key facts CORRECT) and FS (READING B: model facts U; FS = 1 - the U share), union and pass-1 views,
per rep, as [k1, k3, n1, n3] (the weight-1 and the w3 units of the numerator and the denominator), so that every w3
(0.5, and the sensitivities 1 and 0) is exact arithmetic downstream.

THE WEIGHT (3.3, the rule of 2.6 in general form; read from the final rows' reads, NEVER from the kit report's A_third
counts, D-1521 m2):
  READING B   a model fact's U indicator has w = 1 iff its reads 1 and 2 agree on U / not U (a fact no reader decided,
              a tier-1 match the key confirmed, w = 1; a row without its reads, settled_by "unknown", w = 1, counted).
  READING A   a key fact's CORRECT / not-CORRECT outcome has w = 1 iff it is the same under every assignment of each
              label it reads whose two first reads SPLIT (settled by a third read, or left UNRESOLVED) to one of its two
              first reads: its rated pairs' READING A labels and, for the supported-qualifier rule, those pairs' facts'
              READING B labels; computed by calling the kit scorer's OWN outcome function (xc2.score._a_outcome). A
              READING A label assigned to a read other than its final carries no sub-answers of that read (the finals
              keep the agreeing reads' only; a served cache row keeps none): a PARTIAL so assigned is tried with all
              three sub-answers "Y" AND with them unknown, so an assignment that could move the outcome through the
              supported-qualifier rule is counted as moving it (w3; the count is printed). More than 10 such labels on
              one key fact: w3. A key fact no reader decided (a tier-1 match, a MISSED key) has w = 1.
A DRIFT-SAMPLE ROW (RV-XC3CARD m2; 3.3 "a verdict served from a cache carries its own reads"): the kit scores a drift
unit with its CACHED label (final and settled_by are the cached label's) but keeps the NEW blind re-reads in
read1..read3; its weight is read from the reads that settled the SCORED label: the staged pool unit's cached_reads (by
base; the pool's sha256 is the stage's). A drift row whose pool unit carries no cached reads, whose cached final is not
the row's final, or of READING A (the kit draws drift from READING B only) refuses.
THE REGRESSION DOOR (3.3): at w3 = 1 the counts per (rep, view, language) MUST equal the kit's report.json (READING A
CORRECT and key facts; READING B U and model facts); a guard-withheld cell has no figure there and is counted apart.
THE MERGE'S CONFLICT KEYS (3.2, review m9): with ``--conflict-keys`` (JSON: a list of {"reading": "A" | "B", "ckey":
...}) the rows are written a second time ("conflict_out") with every key fact that reads such a label and every model
fact that carries one left out.

The scorer is the LABEL-KIT LANE's xc2.score (``--kit-root``: s146-xc3legs, the copy the kit scored with; review m7),
imported by path before anything else; its sha256 is stamped in the output.

    python -m xc3.legs_w --kit-root K --run-root R [--counts-dir C] --arm A --out DIR [--conflict-keys F]
        [--not-of-record]

``--not-of-record`` stamps legs-w.json ``of_record: false`` (a rehearsal or a scratch re-run); an of-record scorecard
refuses such an input, and an input with no stamp (RV-XC3CARD m9).

Outputs (DIR written once): legs-w.json (figures, counts, the door; no id, no text) and local-only/legs-w-rows.json
(passage ids and rows; LANE.09). No model, no network, no DB. Exit codes: 0 done, 2 refused, 3 the door DIFFERS.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

SCHEMA = "xc3-legs-w/1"
ROWS_SCHEMA = "xc3-legs-w-rows/1"
CONFLICT_SCHEMA = "xc3-conflict-keys/1"
W3_ALL = (0.5, 1.0, 0.0)
MAX_THIRD = 10
LANGS = ("en", "ru", "zh", "fa")
VIEW_MEASURES = {"union": ("FR", "FS", "UorP"), "pass1": ("FR_pass1", "FS_pass1", "UorP_pass1")}


class LegsRefused(RuntimeError):
    pass


# ================================================================================================== the kit scorer
def load_kit(kit_root: Path) -> tuple[ModuleType, ModuleType]:
    """The label-kit lane's xc2.score and xc2.tiers, imported from ``kit_root`` (refuses an xc2 already imported from
    elsewhere: never a mix of two scorers)."""
    tools, src = (kit_root / "eval" / "tools").resolve(), (kit_root / "src").resolve()
    if not (tools / "xc2" / "score.py").is_file():
        raise LegsRefused(f"--kit-root {kit_root}: no eval/tools/xc2/score.py")
    loaded = sys.modules.get("xc2")
    if loaded is not None:
        where = Path(str(getattr(loaded, "__file__", ""))).resolve()
        if tools not in where.parents:
            raise LegsRefused(f"xc2 is already imported from {where.parent}, not from the kit root")
    for p in (str(src), str(tools)):
        if p not in sys.path:
            sys.path.insert(0, p)
    from xc2 import score as S
    from xc2 import tiers as T

    if tools not in Path(S.__file__).resolve().parents:
        raise LegsRefused("xc2.score did not load from the kit root")
    return S, T


# ================================================================================================== the weights
class Over(Mapping[str, Mapping[str, Any]]):
    """A label mapping with some labels replaced (always truthy: the scorer reads ``b_labels or {}``)."""

    def __init__(
        self, base: Mapping[str, Mapping[str, Any]], over: Mapping[str, Mapping[str, Any]]
    ) -> None:
        self.base, self.over = base, over

    def __getitem__(self, k: str) -> Mapping[str, Any]:
        return self.over[k] if k in self.over else self.base[k]

    def __iter__(self) -> Iterator[str]:
        return iter(self.base)

    def __len__(self) -> int:
        return max(1, len(self.base))


def split(rec: Mapping[str, Any] | None) -> bool:
    """The two first reads of a label differ (a third read settled it, or it stayed UNRESOLVED)."""
    return (
        rec is not None
        and rec.get("read1") is not None
        and rec.get("read2") is not None
        and rec["read1"] != rec["read2"]
    )


SUBS = ("entity_same_referent", "attribute_same_property", "value_same")


def a_alternatives(rec: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for alt in sorted({str(rec["read1"]), str(rec["read2"])}):
        if alt == rec.get("final"):
            out.append(dict(rec))
        elif alt == "PARTIAL":
            out.append({**rec, "final": alt, **{s: "Y" for s in SUBS}})
            out.append({**rec, "final": alt, **{s: None for s in SUBS}})
        else:
            out.append({**rec, "final": alt})
    return out


def a_weight(
    S: ModuleType,
    T: ModuleType,
    r: Mapping[str, Any],
    k: Mapping[str, Any],
    key_row: Mapping[str, Any],
    fa: Mapping[str, Mapping[str, Any]],
    fb: Mapping[str, Mapping[str, Any]],
    b_withheld: bool,
    base_y: bool,
) -> tuple[str, Counter[str]]:
    """("one" | "w3", counts) for a key fact (module docstring)."""
    c: Counter[str] = Counter()
    labels: dict[tuple[str, str], Mapping[str, Any]] = {}
    for pi, ck in T.rated_keys(r, k):
        rec = fa.get(ck)
        if split(rec):
            assert rec is not None
            labels[("A", ck)] = rec
        fk = r["facts"][pi]["key"]
        brec = fb.get(fk)
        if split(brec):
            assert brec is not None
            labels[("B", fk)] = brec
    if not labels:
        return "one", c
    c["a_keys_reading_split_labels"] += 1
    if len(labels) > MAX_THIRD:
        c["a_keys_over_max_third"] += 1
        return "w3", c
    keys = sorted(labels)
    alts = [
        a_alternatives(labels[kk])
        if kk[0] == "A"
        else [
            {**labels[kk], "final": str(x)}
            for x in sorted({labels[kk]["read1"], labels[kk]["read2"]})
        ]
        for kk in keys
    ]
    c["a_unknown_subs_branches"] += sum(
        1 for kk, al in zip(keys, alts, strict=True) if kk[0] == "A" and len(al) > 2
    )
    for combo in itertools.product(*alts):
        oa = {kk[1]: v for kk, v in zip(keys, combo, strict=True) if kk[0] == "A"}
        ob = {kk[1]: v for kk, v in zip(keys, combo, strict=True) if kk[0] == "B"}
        out = S._a_outcome(r, k, Over(fa, oa), key_row, Over(fb, ob), b_withheld)[0]  # noqa: SLF001
        if (out == "CORRECT") != base_y:
            return "w3", c
    return "one", c


def b_class(rec: Mapping[str, Any], pos: Sequence[str]) -> str:
    if not split(rec):
        return "one"
    return "one" if (rec["read1"] in pos) == (rec["read2"] in pos) else "w3"


def drift_cached_reads(
    real: Sequence[Mapping[str, Any]], pool: Mapping[str, Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], Counter[str]]:
    """The real final rows with every DRIFT-SAMPLE row's read1..read3 replaced by the reads that settled its SCORED
    (cached) label: the pool unit's cached_reads (module docstring; RV-XC3CARD m2). Counts: the drift rows, those whose
    cached / new first reads split, and those whose stored settled_by disagrees with their cached reads."""
    out: list[dict[str, Any]] = []
    c: Counter[str] = Counter()
    for f in real:
        if not f.get("drift"):
            out.append(dict(f))
            continue
        if f.get("reading") != "B":
            raise LegsRefused(
                "a READING A drift row: the kit draws its drift sample from READING B only (kit defect)"
            )
        u = pool.get(str(f.get("base")))
        if u is None or not u.get("drift") or not isinstance(u.get("cached_reads"), list):
            raise LegsRefused(
                "a drift row's staged pool unit carries no cached reads: its weight cannot be read from the "
                "reads that settled its scored label (3.3)"
            )
        if u.get("cached_final") != f.get("final"):
            raise LegsRefused(
                "a drift row's final is not its pool unit's cached final (kit defect)"
            )
        cr = [*list(u["cached_reads"]), None, None, None]
        new = {"read1": f.get("read1"), "read2": f.get("read2")}
        row = dict(f) | {"read1": cr[0], "read2": cr[1], "read3": cr[2]}
        c["drift_rows"] += 1
        c["drift_rows_cached_reads_split"] += int(split(row))
        c["drift_rows_new_reads_split"] += int(split(new))
        third = f.get("settled_by") in ("third_read", "unresolved")
        c["drift_rows_settled_by_disagrees_with_cached_reads"] += int(third != split(row))
        out.append(row)
    return out, c


def load_pool(lo: Path, man: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The staged units by base (local-only/private/pool.jsonl), refused unless its sha256 is the stage's."""
    from km.common.jsonl import read_jsonl

    p = lo / "private" / "pool.jsonl"
    if hashlib.sha256(p.read_bytes()).hexdigest() != man.get("pool_sha256"):
        raise LegsRefused("the staged pool is not the stage's (pool_sha256)")
    return {str(u["base"]): u for u in read_jsonl(p)}


def _add(rows: dict[str, list[float]], pid: str, cls: str, y: bool) -> None:
    cell = rows.setdefault(pid, [0.0, 0.0, 0.0, 0.0])
    if cls == "one":
        cell[0] += float(y)
        cell[2] += 1.0
    else:
        cell[1] += float(y)
        cell[3] += 1.0


def weigh_states(
    S: ModuleType,
    T: ModuleType,
    states: Mapping[tuple[int, str], Sequence[Mapping[str, Any]]],
    key_rows: Mapping[tuple[str, int], Mapping[str, Any]],
    fa: Mapping[str, Mapping[str, Any]],
    fb: Mapping[str, Mapping[str, Any]],
    b_withheld: frozenset[str],
    conflict: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[dict[str, Any], dict[str, Any], Counter[str]]:
    """(rows[variant][language][measure][rep] = {pid: [k1, k3, n1, n3]}, the door's raw counts per
    "rep|view|language", counts). ``key_rows``: (pid, gi) -> the key fact's polarity / scope (tiers.key_fact_row)."""
    rows: dict[str, Any] = {}
    door: dict[str, Any] = {}
    cnt: Counter[str] = Counter()
    variants = ("all", "conflict_out") if conflict else ("all",)
    for (rep, view), view_rows in sorted(states.items()):
        mFR, mFS, mUP = VIEW_MEASURES[view]
        for r in view_rows:
            lang, pid = str(r["language"]), str(r["pid"])
            dc = door.setdefault(f"{rep}|{view}|{lang}", {"A_k": 0, "A_n": 0, "B_k": 0, "B_n": 0})
            for k in r["keys"]:
                bw = lang in b_withheld
                outcome = S._a_outcome(r, k, fa, key_rows[(pid, int(k["gi"]))], fb, bw)[0]  # noqa: SLF001
                y = outcome == "CORRECT"
                cls, c2 = a_weight(S, T, r, k, key_rows[(pid, int(k["gi"]))], fa, fb, bw, y)
                cnt.update({f"{view}|{x}": v for x, v in c2.items()})
                cnt[f"{view}|A|{lang}|{cls}"] += 1
                dc["A_k"] += int(y)
                dc["A_n"] += 1
                read = {("A", ck) for _pi, ck in T.rated_keys(r, k)} | {
                    ("B", r["facts"][pi]["key"]) for pi, _ck in T.rated_keys(r, k)
                }
                for var in variants:
                    if var == "conflict_out" and read & conflict:
                        cnt[f"{view}|A|{lang}|conflict_out"] += 1
                        continue
                    blk = rows.setdefault(var, {}).setdefault(lang, {}).setdefault(mFR, {})
                    _add(blk.setdefault(str(rep), {}), pid, cls, y)
            for f in r["facts"]:
                if not T.needs_b(r, f):
                    y_u = y_up = False
                    cls_u = cls_up = "one"
                    cnt[f"{view}|B|{lang}|tier1_key_confirmed"] += 1
                else:
                    try:
                        rec = fb[f["key"]]
                    except KeyError as e:
                        raise LegsRefused(
                            "a model fact the tier states need carries no final label"
                        ) from e
                    y_u, y_up = rec["final"] == "U", rec["final"] in ("U", "P")
                    cls_u, cls_up = b_class(rec, ("U",)), b_class(rec, ("U", "P"))
                    if rec.get("settled_by") == "unknown":
                        cnt[f"{view}|B|{lang}|settled_by_unknown"] += 1
                cnt[f"{view}|B|{lang}|{cls_u}"] += 1
                dc["B_k"] += int(y_u)
                dc["B_n"] += 1
                for var in variants:
                    if var == "conflict_out" and ("B", f["key"]) in conflict:
                        cnt[f"{view}|B|{lang}|conflict_out"] += 1
                        continue
                    blk = rows.setdefault(var, {}).setdefault(lang, {})
                    _add(blk.setdefault(mFS, {}).setdefault(str(rep), {}), pid, cls_u, y_u)
                    _add(blk.setdefault(mUP, {}).setdefault(str(rep), {}), pid, cls_up, y_up)
            # a passage with no fact still is a cluster (a zero row)
            for var in variants:
                blk = rows.setdefault(var, {}).setdefault(lang, {})
                for m in (mFR, mFS, mUP):
                    blk.setdefault(m, {}).setdefault(str(rep), {}).setdefault(
                        pid, [0.0, 0.0, 0.0, 0.0]
                    )
    return rows, door, cnt


# ================================================================================================== figures and door
def figure(
    rows_by_rep: Mapping[str, Mapping[str, Sequence[float]]], w3: float, complement: bool
) -> dict[str, Any]:
    t = [0.0, 0.0, 0.0, 0.0]
    for rep in sorted(rows_by_rep):
        for pid in sorted(rows_by_rep[rep]):
            for i in range(4):
                t[i] += float(rows_by_rep[rep][pid][i])
    k, n = t[0] + w3 * t[1], t[2] + w3 * t[3]
    v = (k / n) if n else None
    return {
        "value": None if v is None else round(1.0 - v if complement else v, 4),
        "k": round(k, 4),
        "n": round(n, 4),
        "w3_in_k": t[1],
        "w3_in_n": t[3],
    }


def figures(rows: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for var, by_lang in sorted(rows.items()):
        for lang, by_m in sorted(by_lang.items()):
            for m, by_rep in sorted(by_m.items()):
                comp = m.startswith("FS")
                for w3 in W3_ALL:
                    key = f"w3={w3:g}"
                    out.setdefault(var, {}).setdefault(lang, {}).setdefault(m, {})[key] = {
                        "pooled": figure(by_rep, w3, comp),
                        **{
                            f"rep{rep}": figure({rep: by_rep[rep]}, w3, comp)
                            for rep in sorted(by_rep)
                        },
                    }
    return out


def regression_door(door: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, Any]:
    """At w3 = 1, READING A's CORRECT / key facts and READING B's U / facts per (rep, view, language) against the kit's
    report.json."""
    langs = (report.get("figures") or {}).get("languages") or {}
    differ: list[str] = []
    compared = withheld = 0
    for key, c in sorted(door.items()):
        rep, view, lang = key.split("|")
        cell = (langs.get(lang) or {}).get(view) or {}
        for reading, head, kk, nk in (
            ("A", "headline_accuracy", "A_k", "A_n"),
            ("B", "headline_hallucination", "B_k", "B_n"),
        ):
            blk = cell.get(reading) or {}
            if blk.get("withheld_guard_fail"):
                withheld += 1
                continue
            fig = (((blk.get("per_rep") or {}).get(rep) or {}).get(head)) or {}
            compared += 1
            if fig.get("k") != c[kk] or fig.get("n") != c[nk]:
                differ.append(
                    f"{reading} {key}: mine {c[kk]}/{c[nk]} report {fig.get('k')}/{fig.get('n')}"
                )
    word = "EQUAL" if compared and not differ else "DIFFERS"
    return {
        "word": word,
        "compared": compared,
        "withheld_cells_skipped": withheld,
        "differ": differ,
    }


def _variant(run: Mapping[str, Any]) -> Any:
    """The run record's prompt_variant (top level or under an arm block); None for today's prompt."""
    if "prompt_variant" in run:
        return run["prompt_variant"]
    for v in run.values():
        if isinstance(v, Mapping) and "prompt_variant" in v:
            return v["prompt_variant"]
    return None


def load_conflicts(p: Path | None) -> frozenset[tuple[str, str]]:
    if p is None:
        return frozenset()
    doc = json.loads(Path(p).read_text(encoding="utf-8"))
    keys = doc.get("keys") if isinstance(doc, Mapping) else doc
    if isinstance(doc, Mapping) and doc.get("schema") not in (None, CONFLICT_SCHEMA):
        raise LegsRefused(f"conflict keys: schema is not {CONFLICT_SCHEMA}")
    out = set()
    for k in keys or []:
        if str(k.get("reading")) not in ("A", "B") or not k.get("ckey"):
            raise LegsRefused("conflict keys: an entry is not {reading: A | B, ckey}")
        out.add((str(k["reading"]), str(k["ckey"])))
    return frozenset(out)


def run(a: argparse.Namespace) -> int:
    out = Path(a.out).resolve()
    run_root = Path(a.run_root).resolve()
    cdir = Path(a.counts_dir).resolve() if a.counts_dir else run_root / "counts"
    try:
        if out.exists() and any(out.iterdir()):
            raise LegsRefused(f"--out {out} is not empty (written once)")
        S, T = load_kit(Path(a.kit_root))
        conflict = load_conflicts(a.conflict_keys)
        rd = S.load_round(run_root, cdir)
        man = rd["man"]
        items, msha = T.load_items()
        if msha != man["stamp"]["dataset_manifest_sha256"]:
            raise LegsRefused("the dataset manifest is not the stage's")
        states = T.tier_states(items, T.load_harness(rd["preds"]))
        if T.digest(states) != man["tier_digest"]:
            raise LegsRefused("the tier states do not recompute to the stage's digest")
        real = [f for f in rd["finals"] if f["real"]]
        drift_c: Counter[str] = Counter()
        if any(f.get("drift") for f in real):
            real, drift_c = drift_cached_reads(real, load_pool(Path(rd["lo"]), man))
        fa = {f["ckey"]: f for f in real if f["reading"] == "A"}
        fb = {f["ckey"]: f for f in real if f["reading"] == "B"}
        fails = sorted(k for k, v in rd["fin"]["guards"]["cells"].items() if v.get("fail"))
        b_withheld = frozenset(k.split("|", 1)[1] for k in fails if k.startswith("B|"))
        key_rows = {
            (it.id, gi): T.key_fact_row(c) for it in items for gi, c in enumerate(it.claims)
        }
        rows, door_c, cnt = weigh_states(S, T, states, key_rows, fa, fb, b_withheld, conflict)
        report = json.loads((cdir / "report.json").read_text(encoding="utf-8"))
    except (LegsRefused, OSError, ValueError, KeyError) as e:
        print(f"XC3-LEGS-W REFUSED: {type(e).__name__}: {e}", flush=True)
        return 2
    door = regression_door(door_c, report)
    settled = Counter(f"{f['reading']}|{f['lang']}|{f.get('settled_by')}" for f in real)
    doc = {
        "schema": SCHEMA,
        "arm": a.arm,
        "of_record": not a.not_of_record,
        "drift_rows_weighed_by_cached_reads": dict(sorted(drift_c.items())),
        "prompt_variant": _variant(rd["run"]),
        "run_id": rd["run"].get("run_id"),
        "kit_root": str(Path(a.kit_root).resolve()),
        "kit_score_sha256": hashlib.sha256(Path(S.__file__).read_bytes()).hexdigest(),
        "kit_tiers_sha256": hashlib.sha256(Path(T.__file__).read_bytes()).hexdigest(),
        "finals_sha256": rd["fin"]["finals_sha256"],
        "report_sha256": hashlib.sha256((cdir / "report.json").read_bytes()).hexdigest(),
        "predictions_sha256": man["stamp"]["predictions_sha256"],
        "withheld_cells": fails,
        "drift": rd["fin"].get("drift"),
        "conflict_keys": len(conflict),
        "door": door,
        "counts": dict(sorted(cnt.items())),
        "settled_by_real": dict(sorted(settled.items())),
        "figures": figures(rows),
        "rule": "3.3: READING B w = 1 iff reads 1 and 2 agree on U / not U; READING A w = 1 iff the outcome is the "
        "same under every assignment of each split label it reads to one of its two first reads (the kit's own "
        "outcome function); a drift-sample row by the cached reads that settled its scored label; w3 0.5, "
        "sensitivities 1 and 0",
    }
    lo = out / "local-only"
    lo.mkdir(parents=True, exist_ok=True)
    (out / "legs-w.json").write_text(
        json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="ascii"
    )
    (lo / "legs-w-rows.json").write_text(
        json.dumps({"schema": ROWS_SCHEMA, "arm": a.arm, "rows": rows}, sort_keys=True) + "\n",
        encoding="ascii",
    )
    print(
        f"XC3-LEGS-W arm={a.arm} variant={doc['prompt_variant']} door={door['word']} compared={door['compared']} "
        f"differ={len(door['differ'])} withheld={fails} conflict_keys={len(conflict)} "
        f"drift_rows={drift_c.get('drift_rows', 0)} of_record={doc['of_record']}",
        flush=True,
    )
    return 0 if door["word"] == "EQUAL" else 3


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xc3.legs_w", description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--kit-root", type=Path, required=True)
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--counts-dir", type=Path, default=None)
    ap.add_argument("--arm", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--conflict-keys", type=Path, default=None)
    ap.add_argument("--not-of-record", action="store_true")
    return run(ap.parse_args(list(argv) if argv is not None else None))


if __name__ == "__main__":
    sys.exit(main())
