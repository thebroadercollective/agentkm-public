#!/usr/bin/env python3
"""TC-FA-5 RETAKE — the held-out leg and the retake verdict of PREREG-TC-FA-5-r2 (revision r2-fold1, R6/R10). Zero
model calls.

The retake reads TWO files, never merged (R10): the pinned pack (whole-pack bars, by the pinned instrument's own
``score_pack`` on the FIXED arm) and the held-out file the R4 kit's finalize writes (``heldout-appended-letter-r4
.jsonl``; its sha256 is registered before either arm reads it). Each held-out row is measured on BOTH arms through
the pinned instrument's ``DeployedMeasure`` (the fix's call site: block_candidates + decide, rolled back), with the
two run-root km.toml copies of R2:

  population  every gold-different row of the held-out file (the kit's validator accepted it WITHOUT the fix: one
              bare Persian letter appended to one whitespace word, base T >= 16; R1 as folded)
  N           the population rows that AUTO-MERGE on the UNFIXED arm (each one a pair the fix must stop)
  floors      read over N from the rows' own fields (registered by the file's sha): >= 30, >= 5 distinct letters,
              no letter on more than a third, at least half with base T >= 16
  held-out    of N, how many AUTO-MERGE on the FIXED arm — whatever SCREEN's class for the pair (R6 as folded)
  check       GUARD's predicate (SCREEN.classify) READ on every row: CLASS DISAGREEMENTS are counted and printed with
              their FIXED outcome; they are in the bar (R1, review r1 M3)

Verdict (R6): NO READING when the whole-pack half is NO READING, the held-out sha differs from the registered one, N
< 30 or a floor over N is not met; FAIL when the whole-pack half FAILS or any of N auto-merges on the FIXED arm; PASS
otherwise. The pinned instrument's own "TC-FA-5 VERDICT" line is the whole-pack half only and is never relayed as the
retake's verdict (EVAL.26). This tool prints ``TC-FA-5 RETAKE VERDICT ...``.

The pinned instrument is loaded from whichever of its two paths exists (eval/tools/ after the s142-fa-read merge, else
the byte-identical fa-cards copy) and its sha256 is checked BEFORE import; SCREEN is imported from the tree and its
sha256 is written into the record (R2 pins it).

Usage (lane DB only; the pinned instrument's lane_engine refuses any database not named km_test_<lane>):
    KM_DATABASE_URL=<lane dsn> PYTHONPATH=$PWD/src:$PWD python eval/tools/tc_fa_5_retake.py \
        --pack <pinned pack> --counts-dir <names counts/> --pinned-sha256 <pack sha> \
        --heldout <heldout-appended-letter-r4.jsonl> --heldout-sha256 <registered sha> \
        --toml-fixed <run-root km.toml copy, key on> --toml-unfixed <run-root copy, key removed> \
        --km-config-band <accept_band_read.py output, read from PRODUCTION km> \
        --out <local-only/...json> --counts-out <tracked counts json>
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.fa.gold import screen_heldout_end_letter as scr  # noqa: E402

from km.common.fa_fold import ARABIC_LETTER  # noqa: E402

#: The pinned instrument (PREREG-TC-FA-5-r2 R2: unchanged) and its two possible paths.
INSTRUMENT_SHA256 = "5baf2e4bca5a18166e30b1bd21148f0f2f798fae197e1dde320dbfe85d74c72a"
INSTRUMENT_PATHS = (
    REPO / "eval/tools/tc_fa_5_reading.py",
    REPO / "eval/reports/session-142/lanes/fa-cards/instrument/tc_fa_5_reading.py",
)
SCREEN_PATH = REPO / "scripts/fa/gold/screen_heldout_end_letter.py"
#: R10: the pinned pack (its sha is a constant of the rule, never a CLI choice; code review r1 MINOR-4).
PACK_SHA256 = "a8221985511500a2418dfdad5012e0fb6cddb5166f073543dcb949b47825e4a3"
#: R2's pins that the leg's own computation stands on, checked BEFORE the database is touched (MINOR-2).
PINS: dict[Path, str] = {
    SCREEN_PATH: "7b19c41c4ba9f9a6114991df55e0c65c135591140eed7c80d4573d6305a0b88d",
    REPO
    / "src/km/claims/decide.py": "b472fe8daff1e5b65d0c289061cecdb9716c1e2fa75450d24e4ec27ad3582800",
    REPO
    / "src/km/claims/one_char_guard.py": "7cbad839b8083d1467b631eba059e8572f2d26f61e703a014aefb63bb207a51c",
    REPO
    / "src/km/claims/blocking.py": "b53a500d61a363ea74146365664bd3a18ba8d501414290a0d2f51ec16b4d72f1",
    REPO
    / "src/km/claims/fa_key.py": "4a89e7fb86d71326c166596cc72f9a2adcee4c91d002100e2aaeec48124373bf",
    REPO
    / "src/km/common/fa_fold.py": "58f47d15df2d4a802949821219f744c81b3fac1f6f3b1b94b715c357f53d1e11",
}
GUARD_KEY = ["arabic_script_end_letter"]
FLOOR_N = 30
FLOOR_LETTERS = 5
MAX_LETTER_SHARE = 1 / 3
MIN_LONG_SHARE = 0.5
LONG_T = 16
RULE_ID = "tc-fa-5-r2"


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_instrument(paths: Sequence[Path] = INSTRUMENT_PATHS) -> tuple[ModuleType, Path]:
    """The pinned instrument, its sha checked BEFORE import (a moved pin STOPS the retake: R2)."""
    for p in paths:
        if p.is_file():
            got = sha256_file(p)
            if got != INSTRUMENT_SHA256:
                raise SystemExit(
                    f"STOP pinned instrument {p} sha256 {got[:12]}… is not {INSTRUMENT_SHA256[:12]}…"
                )
            spec = importlib.util.spec_from_file_location("tc_fa_5_reading_pinned", p)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod  # its dataclasses resolve their module
            spec.loader.exec_module(mod)
            return mod, p
    raise SystemExit(f"STOP the pinned instrument is at none of {[str(p) for p in paths]}")


def check_pins(pins: dict[Path, str] = PINS) -> None:
    for p, want in pins.items():
        got = sha256_file(p) if p.is_file() else "missing"
        if got != want:
            raise SystemExit(
                f"STOP R2 pin {p.relative_to(REPO)} is {got[:12]}…, not {want[:12]}… (NO READING)"
            )


def check_finalize(fin: dict[str, Any], held_sha: str) -> str | None:
    """The kit's finalize record for the held-out file (R6 bar (iii), R10): None when it registers THIS file with bar
    (iii) met, else the NO READING reason (code review r1 MAJOR-1)."""
    if not fin.get("bar_iii", {}).get("met"):
        return "R6 bar (iii) of the held-out round NOT MET (the kit's finalize record)"
    if fin.get("heldout_sha256") != held_sha:
        return "the held-out file is not the one the kit's finalize record registers"
    return None


def check_tomls(fixed: dict[str, Any], unfixed: dict[str, Any]) -> None:
    """R2 / m5: the FIXED copy carries the key, the UNFIXED copy differs by its removal ONLY."""
    if fixed.get("resolution", {}).get("one_char_guard_classes") != GUARD_KEY:
        raise SystemExit(
            f"STOP the FIXED toml must set [resolution].one_char_guard_classes = {GUARD_KEY}"
        )
    if "one_char_guard_classes" in unfixed.get("resolution", {}):
        raise SystemExit("STOP the UNFIXED toml must NOT carry [resolution].one_char_guard_classes")
    f2 = json.loads(json.dumps(fixed))
    f2["resolution"].pop("one_char_guard_classes")
    if f2 != unfixed:
        raise SystemExit(
            "STOP the two toml copies differ in more than the one_char_guard_classes key"
        )


def _letter_of(row: dict[str, Any]) -> str:
    return str(row["letter"])


def heldout_leg(
    rows: Sequence[dict[str, Any]],
    fixed: Callable[[str, str], Any],
    unfixed: Callable[[str, str], Any],
) -> dict[str, Any]:
    """The held-out half of R6: counts plus the id lists (the caller's counts-only copy drops the ids)."""
    by_class: Counter[str] = Counter()
    gold: Counter[str] = Counter()
    pop = n_ids = 0
    n_rows: list[dict[str, Any]] = []
    held_fail_ids: list[str] = []
    disagree: list[dict[str, Any]] = []
    not_unfixed_ids: list[str] = []
    fixed_not_unfixed: list[str] = []
    for r in rows:
        g = str(r.get("gold", "unlabelled"))
        gold[g] += 1
        a, b = str(r["a"]["name"]), str(r["b"]["name"])
        cls, _ = scr.classify(a, b)
        by_class[cls] += 1
        if g != "different":
            continue  # report-only: a pair the labellers judged the same entity is not a held-out pair
        pop += 1
        mu = bool(unfixed(a, b).auto_merge)
        mf = bool(fixed(a, b).auto_merge)
        if cls != "in_class":
            disagree.append({"pair_id": r["pair_id"], "class": cls, "unfixed": mu, "fixed": mf})
        if not mu:
            not_unfixed_ids.append(r["pair_id"])
            if (
                mf
            ):  # merges with the fix but not without it: an instrument suspect (EVAL.17), printed
                fixed_not_unfixed.append(r["pair_id"])
            continue
        n_ids += 1
        n_rows.append(r)
        if mf:
            held_fail_ids.append(r["pair_id"])
    letters = Counter(_letter_of(r) for r in n_rows)
    n = len(n_rows)
    share = max(letters.values()) / n if n else 0.0
    long_n = sum(1 for r in n_rows if int(r["t_base"]) >= LONG_T)
    floors = {
        "N_auto_merged_unfixed": n,
        "N_floor": FLOOR_N,
        "distinct_letters": len(letters),
        "letters_floor": FLOOR_LETTERS,
        "max_letter_share": round(share, 4),
        "max_letter_share_cap": round(MAX_LETTER_SHARE, 4),
        "long_t_base_ge_16": long_n,
        "long_share": round(long_n / n, 4) if n else 0.0,
    }
    met = (
        n >= FLOOR_N
        and len(letters) >= FLOOR_LETTERS
        and share <= MAX_LETTER_SHARE + 1e-12
        and long_n / n >= MIN_LONG_SHARE
    )
    return {
        "rows": len(rows),
        "gold": dict(sorted(gold.items())),
        "screen_by_class": dict(sorted(by_class.items())),
        "population_pairs": pop,
        "population_not_auto_merged_unfixed": {"pair_ids": sorted(not_unfixed_ids)},
        "fixed_auto_merged_not_unfixed": {"pair_ids": sorted(fixed_not_unfixed)},
        "fixed_auto_merged_not_unfixed_n": len(fixed_not_unfixed),
        "floors": floors,
        "floors_verdict": "MET" if met else "NOT MET",
        "letters_over_N": dict(sorted(letters.items())),
        "heldout_auto_merged_fixed": {"pair_ids": sorted(held_fail_ids)},
        "heldout_auto_merged_fixed_n": len(held_fail_ids),
        "class_disagreements_n": len(disagree),
        "class_disagreements_fixed_auto_merged_n": sum(1 for d in disagree if d["fixed"]),
        "class_disagreements": disagree,
    }


def retake_verdict(
    whole: dict[str, Any], held: dict[str, Any], *, heldout_sha_ok: bool
) -> tuple[str, str]:
    f = held["floors"]
    if whole["verdict"] == "NO READING":
        return "NO READING", f"whole-pack half: {whole['reason']}"
    if not heldout_sha_ok:
        return "NO READING", "the held-out file's sha256 is not the registered one"
    if held["floors_verdict"] != "MET":
        return "NO READING", "held-out floors over N NOT MET " + json.dumps(f, sort_keys=True)
    k = held["heldout_auto_merged_fixed_n"]
    if whole["verdict"] == "FAIL" or k:
        parts = []
        if whole["verdict"] == "FAIL":
            parts.append(f"whole-pack: {whole['reason']}")
        if k:
            parts.append(
                f"held-out: {k} of {f['N_auto_merged_unfixed']} auto-merged on the FIXED arm"
            )
        return "FAIL", "; ".join(parts) + (
            f"; class disagreements {held['class_disagreements_n']}"
            f"; fixed-not-unfixed merges {held['fixed_auto_merged_not_unfixed_n']}"
        )
    return "PASS", (
        f"held-out end-of-word pairs: 0 of {f['N_auto_merged_unfixed']} auto-merged, N >= {FLOOR_N}, "
        f"{f['distinct_letters']} letters, max share {f['max_letter_share']}, {f['long_t_base_ge_16']} long; "
        f"class disagreements {held['class_disagreements_n']}; fixed-not-unfixed merges "
        f"{held['fixed_auto_merged_not_unfixed_n']}; whole-pack: {whole['reason']}"
    )


def write_counts(path: Path, rec: dict[str, Any]) -> None:
    """The tracked copy, refused if ANY key or value carries an Arabic-script letter or a 17-character opaque id
    shape (u + 16 hex), so a slip cannot commit a name or a label id (code review r1 MINOR-8; the verdict reason is
    long by design, so there is no length cap here)."""
    text = json.dumps(rec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if any(c in ARABIC_LETTER for c in text) or re.search(r"\bu[0-9a-f]{16}\b", text):
        raise SystemExit(
            f"STOP counts record {path.name}: a name or an id would reach a tracked file"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def counts_record(out: dict[str, Any], whole_counts: dict[str, Any]) -> dict[str, Any]:
    """The tracked copy: the leg's counts_only on everything but the whole-pack half, which takes the pinned
    instrument's own counts_only — never both on one value (code review r1 MAJOR-2)."""
    rest = counts_only({k: v for k, v in out.items() if k != "whole_pack_fixed_arm"})
    return {**rest, "whole_pack_fixed_arm": whole_counts}


def counts_only(out: Any) -> Any:
    """Every ``pair_ids`` list -> its count; the class-disagreement rows -> counts by class."""
    if isinstance(out, dict):
        res: dict[str, Any] = {}
        for k, v in out.items():
            if k == "pair_ids":
                res["pair_ids_n"] = len(v)
            elif k == "class_disagreements" and isinstance(v, list):
                res["class_disagreements_by_class"] = dict(
                    sorted(Counter(d["class"] for d in v).items())
                )
            else:
                res[k] = counts_only(v)
        return res
    if isinstance(out, list):
        return [counts_only(x) for x in out]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--counts-dir", type=Path, required=True)
    ap.add_argument("--pinned-sha256", required=True)
    ap.add_argument("--heldout", type=Path, required=True)
    ap.add_argument("--heldout-sha256", required=True, help="the finalize record's heldout_sha256")
    ap.add_argument(
        "--heldout-finalize",
        type=Path,
        required=True,
        help=(
            "the kit's finalize counts record (build_names_nt4.py finalize --counts; top-level bar_iii, "
            "heldout_sha256)"
        ),
    )
    ap.add_argument("--toml-fixed", type=Path, required=True)
    ap.add_argument("--toml-unfixed", type=Path, required=True)
    ap.add_argument("--km-config-band", type=Path, required=True)
    ap.add_argument(
        "--out", type=Path, required=True, help="full record WITH pair ids: under local-only/"
    )
    ap.add_argument("--counts-out", type=Path, default=None)
    a = ap.parse_args(argv)
    out_p = a.out.resolve()
    counts_p = a.counts_out.resolve() if a.counts_out else None
    if "local-only" not in out_p.parts:
        raise SystemExit(
            f"--out {a.out}: the full record carries pair ids and must sit under local-only/"
        )
    if a.pinned_sha256 != PACK_SHA256:
        raise SystemExit(
            f"STOP --pinned-sha256 must be the registered pack sha {PACK_SHA256[:12]}… (R10)"
        )
    check_pins()
    R, inst_path = load_instrument()
    tf = tomllib.loads(a.toml_fixed.read_text("utf-8"))
    tu = tomllib.loads(a.toml_unfixed.read_text("utf-8"))
    check_tomls(tf, tu)
    rec = json.loads(a.km_config_band.read_text("utf-8"))
    if str(rec["database"]) != "km":
        raise SystemExit(
            "STOP --km-config-band must be read from PRODUCTION km (accept_band_read.py)"
        )
    band = float(tf["resolution"]["accept_band"])
    config_band = band if rec["governs"] == "km.toml" else float(rec["value"])
    pack_rows, pack_sha = R.read_pack(a.pack)
    validity = R.read_validity(a.counts_dir)
    held_bytes = a.heldout.read_bytes()
    held_sha = hashlib.sha256(held_bytes).hexdigest()
    fin = json.loads(a.heldout_finalize.read_text("utf-8"))
    base = {
        "rule": RULE_ID,
        "instrument_path": str(inst_path.relative_to(REPO)),
        "instrument_sha256": INSTRUMENT_SHA256,
        "pins_checked": {str(p.relative_to(REPO)): v for p, v in PINS.items()},
        "toml_fixed_sha256": sha256_file(a.toml_fixed),
        "toml_unfixed_sha256": sha256_file(a.toml_unfixed),
        "heldout_sha256": held_sha,
        "heldout_sha256_registered": a.heldout_sha256,
    }
    # R10: the held-out file is checked BEFORE either arm reads it (code review r1 MINOR-3)
    pre_reason = (
        "the held-out file's sha256 is not the registered one"
        if held_sha != a.heldout_sha256
        else check_finalize(fin, held_sha)
    )
    if pre_reason is not None:
        out: dict[str, Any] = {**base, "verdict": "NO READING", "reason": pre_reason}
        whole_counts: dict[str, Any] = {"not_read": "pre-check NO READING"}
        verdict, reason = "NO READING", pre_reason
    else:
        held_rows = [json.loads(x) for x in held_bytes.decode("utf-8").splitlines() if x.strip()]
        engine, db = R.lane_engine()
        fixed = R.DeployedMeasure(engine, tf)
        unfixed = R.DeployedMeasure(engine, tu)
        whole = R.score_pack(
            pack_rows,
            fixed,
            accept_band=band,
            validity=validity,
            pack_sha256=pack_sha,
            pinned_sha256=PACK_SHA256,
            config_accept_band=config_band,
        )
        held = heldout_leg(held_rows, fixed, unfixed)
        verdict, reason = retake_verdict(whole, held, heldout_sha_ok=True)
        out = {
            **base,
            "verdict": verdict,
            "reason": reason,
            "lane_database": db,
            "whole_pack_fixed_arm": whole,
            "heldout": held,
        }
        whole_counts = R.counts_only(whole)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n", "utf-8")
    if counts_p is not None:
        write_counts(counts_p, counts_record(out, whole_counts))
    print(f"TC-FA-5 RETAKE VERDICT {verdict}: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
