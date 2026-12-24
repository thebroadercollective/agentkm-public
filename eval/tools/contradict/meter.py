"""THE CANARY METER (KIT-PLAN r1 meter.py and sections 3, 4, 6; CARD 10; LANE.14; EVAL.20 for the local legs).

TOKENS. Per staged seat shard: its billed tokens from the dispatch's transcript (``oi791s1.meter.transcript_tokens`` /
``by_prompt``, reused: all four usage fields, each API message once; a re-dispatch counts again), its input bytes
(rubric + prompt + render) and output bytes (the output file). A shard with an output and no transcript REFUSES.
FIT (LANE.14), per seat and language (Russian on its own): r = billed / input bytes, o = output bytes a unit, the p95 unit
input bytes, B_max = 2 x the largest canary shard's measured total bytes (input + output). After the first wave shard
of each seat, a shard whose measured total is more than 1.5 x its prediction flags the fit (``refit_stop``): staging
refuses until refitted.
EXPOSURE (KIT-PLAN 6; CARD 10): from the canary's exposure leg (the real extractor, stages 1 .. 8; the driver is owed),
per language the LOOK-ALIKE-ONLY reached share (stage 7+), never pooled with genuine (printed apart), its one-sided 95 %
Clopper-Pearson lower bound e and the written look-alike n W at floor 40 and 56; a look-alike class with no reached unit
is printed on its own line. Counts only: never a slot id, a key or a text."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines, read_jsonl

from . import const as K
from .const import Refused
from .stats import cp_lower, written_n


def _manifests(root: Path) -> list[dict[str, Any]]:
    d = root / "manifests"
    return (
        [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.json"))]
        if d.is_dir()
        else []
    )


def billed_by_prompt(transcript_dirs: Sequence[Path]) -> dict[str, int]:
    """{resolved prompt path: billed tokens over every transcript whose task is that prompt}."""
    from oi791s1 import meter as M

    return {
        p: sum(int(M.transcript_tokens(t)["billed"]) for t in ts)
        for p, ts in M.by_prompt(list(transcript_dirs)).items()
    }


def shard_rows(root: Path, billed: Mapping[str, int]) -> list[dict[str, Any]]:
    rows = []
    for m in _manifests(root):
        for s in m["shards"]:
            out = Path(s["output_path"])
            tok = billed.get(str(Path(s["prompt_path"]).resolve()))
            if out.is_file() and tok is None:
                raise Refused(
                    f"shard {s['shard_id']}: an output with no transcript: the meter refuses"
                )
            inp = int(s["rubric_bytes"]) + int(s["prompt_bytes"]) + int(s["render_bytes"])
            unit_bytes = (
                [
                    len(x.encode("utf-8")) + 1
                    for x in jsonl_lines(Path(s["render_path"]).read_text(encoding="utf-8"))
                ]
                if Path(s["render_path"]).is_file()
                else []
            )
            rows.append(
                {
                    "wave": m["wave"],
                    "seat": s["seat"],
                    "lang": s["lang"],
                    "canary": bool(m.get("canary")),
                    "units": int(s["units"]),
                    "input_bytes": inp,
                    "output_bytes": out.stat().st_size if out.is_file() else None,
                    "written_at": out.stat().st_mtime if out.is_file() else None,
                    "billed": tok,
                    "unit_bytes": unit_bytes,
                    "fixed": int(s["rubric_bytes"]) + int(s["prompt_bytes"]),
                }
            )
    return rows


def _p95(xs: Sequence[int]) -> int:
    if not xs:
        return 0
    s = sorted(xs)
    return s[min(len(s) - 1, math.ceil(0.95 * len(s)) - 1)]


def fit(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per (seat, language) from the dispatched CANARY shards; then the refit flag from the first read wave shard."""
    out = []
    keys = sorted({(r["seat"], r["lang"]) for r in rows})
    for seat, lang in keys:
        can = [
            r
            for r in rows
            if r["canary"]
            and r["seat"] == seat
            and r["lang"] == lang
            and r["billed"] is not None
            and r["output_bytes"] is not None
        ]
        if not can:
            continue
        units = sum(r["units"] for r in can)
        o = sum(r["output_bytes"] for r in can) / units
        rec = {
            "seat": seat,
            "lang": lang,
            "canary_shards": len(can),
            "units": units,
            "r_tokens_per_input_byte": round(
                sum(r["billed"] for r in can) / sum(r["input_bytes"] for r in can), 4
            ),
            "tokens_per_unit": round(sum(r["billed"] for r in can) / units, 1),
            "o": round(o, 1),
            "p95_unit_input_bytes": _p95([b for r in can for b in r["unit_bytes"]]),
            "bmax": int(K.BMAX_FACTOR * max(r["input_bytes"] + r["output_bytes"] for r in can)),
            "refit_stop": False,
        }
        # the re-check after the first wave shard of the seat (KIT-PLAN 3)
        later = [
            r
            for r in rows
            if not r["canary"]
            and r["seat"] == seat
            and r["lang"] == lang
            and r["output_bytes"] is not None
        ]
        if later:
            # n6: the first wave shard DISPATCHED (its output written first), not the first by wave name
            first = sorted(later, key=lambda r: (r.get("written_at") or 0.0, r["wave"]))[0]
            pred = first["fixed"] + sum(first["unit_bytes"]) + first["units"] * o
            rec["first_wave_ratio"] = round(
                (first["input_bytes"] + first["output_bytes"]) / pred, 3
            )
            rec["refit_stop"] = rec["first_wave_ratio"] > K.REFIT_FACTOR
        out.append(rec)
    return out


def exposure(units: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Canary exposure units: {"lang", "family" (G | L), "cls", "stage" (the first failing stage, 15 = shown)}."""
    per: dict[str, dict[str, Any]] = {}
    for lang in sorted({u["lang"] for u in units}):
        mine = [u for u in units if u["lang"] == lang]
        look = [u for u in mine if u["family"] == "L"]
        gen = [u for u in mine if u["family"] == "G"]
        k = sum(int(u["stage"]) >= K.REACHED_FROM for u in look)
        e = cp_lower(k, len(look), 0.05) if look else 0.0
        never = sorted(
            {u["cls"] for u in look} - {u["cls"] for u in look if int(u["stage"]) >= K.REACHED_FROM}
        )
        per[lang] = {
            "look_alikes": len(look),
            "look_reached": k,
            "e_lower95": round(e, 4),
            "written_n_floor40": written_n(e, 40),
            "written_n_floor56": written_n(e, 56),
            "genuine": len(gen),
            "genuine_reached": sum(int(u["stage"]) >= K.REACHED_FROM for u in gen),
            "classes_never_reached": never,
        }
    return per


def lines(
    fits: Sequence[Mapping[str, Any]],
    exp: Mapping[str, Any] | None,
    rows: Sequence[Mapping[str, Any]],
) -> list[str]:
    out = []
    by = defaultdict(lambda: [0, 0, 0])
    for r in rows:
        if r["billed"] is not None:
            b = by[(r["seat"], r["lang"])]
            b[0] += r["billed"]
            b[1] += r["units"]
            b[2] += 1
    for (seat, lang), (tok, n, d) in sorted(by.items()):
        hi = 2 * K.DESIGN_RATE_PER_CASE[1]
        flag = (
            f" | ABOVE twice the design's sizing rate ({hi}): CARRIED into O-4b (not a stop)"
            if seat == "author" and n and tok / n > hi
            else ""
        )
        out.append(
            f"METER {seat} {lang}: {d} dispatch(es), {n} units, billed {tok} tokens, {tok / n if n else 0:.0f} a unit{flag}"
        )
    for f in fits:
        out.append(
            f"FIT {f['seat']} {f['lang']}: r {f['r_tokens_per_input_byte']} tokens/byte, o {f['o']} bytes/unit, "
            f"p95 unit {f['p95_unit_input_bytes']} bytes, B_max {f['bmax']}"
            + (
                f", first wave shard {f['first_wave_ratio']} x prediction"
                if "first_wave_ratio" in f
                else ""
            )
            + (" -> REFIT: staging stops" if f["refit_stop"] else "")
        )
    for lang, x in sorted((exp or {}).items()):
        out.append(
            f"EXPOSURE {lang}: look-alikes reached {x['look_reached']} of {x['look_alikes']} (e = lower 95 % bound "
            f"{x['e_lower95']}); written look-alike n W: {x['written_n_floor40']} for 40, {x['written_n_floor56']} for 56 | "
            f"genuine reached {x['genuine_reached']} of {x['genuine']} (apart, never pooled)"
        )
        for c in x["classes_never_reached"]:
            out.append(
                f"EXPOSURE {lang}: class {c} never reached in the canary: named to the owner with O-4b"
            )
    return out


def run(
    root: Path, transcript_dirs: Sequence[Path], exposure_units: Path | None, out_dir: Path
) -> list[str]:
    rows = shard_rows(root, billed_by_prompt(transcript_dirs))
    fits = fit(rows)
    exp = exposure(read_jsonl(exposure_units)) if exposure_units else None
    ls = lines(fits, exp, rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "FIT.json").write_text(
        json.dumps({"fits": fits}, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out_dir / "METER.txt").write_text("\n".join(ls) + "\n", encoding="utf-8")
    if exp is not None:
        (out_dir / "EXPOSURE.json").write_text(
            json.dumps(exp, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    return ls


def wave1_cost(
    *,
    author_tokens_per_case: float,
    keyer_tokens_per_item: float,
    genuine_n: int,
    written_look_n: int,
    s3_n: int,
    genuine_agreement_share: float,
    look_not_genuine_share: float,
    split_rate: float,
    langs: int = 2,
) -> dict[str, Any]:
    """KIT-PLAN 4, every input named (a FIGURE for the owner only after its FULL review, relay-numbers-after-review):
    billed = author x written cases (the size row with the written look-alike n W) + keyer x (keyed written cases + 2 x
    T-C items read) + thirds at max(split rate, 0.15) of every keyer read + the T-C yes / no plant edits by the author
    (a quarter of the drawn plants). T-C items read a language = ceil(S-3 n / genuine-agreement share) formed plants +
    ceil(40 / not-genuine share) real look-alike pairs; floor 144 units two ways (CARD 4)."""
    from .manifest import expected_total

    if not (0 < genuine_agreement_share <= 1 and 0 < look_not_genuine_share <= 1):
        raise Refused("shares must be in (0, 1]")
    written = expected_total(genuine_n, written_look_n)
    boxes = len(K.WAVE1_LANGS) * len(K.KINDS) * (genuine_n + written_look_n)
    keyed = (
        boxes
        + math.ceil(boxes * K.RESERVE_SHARE - 1e-9)
        + len(K.CENSUS_PAIRS) * len(K.KINDS) * K.CENSUS_PER_KEY
    )
    plants = math.ceil(s3_n / genuine_agreement_share)
    looks = math.ceil(40 / look_not_genuine_share)
    tc_items = max(langs * (plants + looks), 144)
    reads = keyed + 2 * tc_items
    thirds = math.ceil(max(split_rate, K.THIRD_FLOOR) * reads)
    edits = math.ceil(langs * plants / 4)
    author = author_tokens_per_case * (written + edits)
    keyer = keyer_tokens_per_item * (reads + thirds)
    return {
        "written_cases": written,
        "keyed_written": keyed,
        "tc_items_read": tc_items,
        "keyer_reads": reads,
        "thirds": thirds,
        "plant_edits": edits,
        "author_tokens": round(author),
        "keyer_tokens": round(keyer),
        "billed_tokens": round(author + keyer),
    }
