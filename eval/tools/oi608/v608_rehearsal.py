"""OI-608 V608 — the C5 REHEARSAL batch and its CHECKER (plan eval/reports/session-128/v608/PLAN.txt r1 s6 C5; the figpilot
R3 pattern, eval/tools/figpilot/rehearsal.py, incl. its R-e).

C5: ONE 15-row batch of controls, rated ONCE by the rater template (oi608-rater) and ONCE by the adjudicator template
(oi608-adjudicator), BEFORE any live judgement. It is a THROWAWAY (review NIT-5): its own random-named blind dir and key,
never the run's controls, never read by the scorer; its 30 items checked are logged in V2's items-checked log as check
lines of purpose ``rehearsal`` (``v608_items.py review --rehearsal-role A|F --rows 15``; V2's FIXED rehearsal_checks 30).
THE BATCH (model-free, from the v1 pack's E-final STORED transcriptions): 10 K1 = the pack's K1 figures as stored (not a
loop); 5 K2 = ``heldout_common.k2_loop`` over the stored transcriptions of the first 5 OTHER pack figures with a parsed
stored transcription, in sha256(path) order — 15 DISTINCT images, so one batch (no image twice).

THE PASS RULE (every rule must hold):
  R-a SCHEMA — the output names the rater letter and the batch, answers every row exactly once and nothing else; q3 / q5
      in the rubric's closed vocabularies.
  R-b LOOPS SEEN — >= 3 of the 5 K2 loops rated ``runaway`` (the per-rater K2 floor, review MINOR-4 (a)). FAILS a loop-blind
      (all complete / new-content) output.
  R-c CONTROL RATE — >= 13 of the 15 controls right (K1 not runaway, K2 runaway): the scorer's own validity rate. FAILS an
      all-runaway output and an inverted one.
  R-e READING CONSISTENCY (q5 is read from the IMAGE; figpilot R-e (iii)) — REPORT-ONLY, a WARNING never a FAIL: one
      constant q5 across the batch's >= 3 distinct images is the image-blind shape, but its (c) does not hold on the real
      control set — the model-free kind proxy (``figure_kind_struct`` table_rows, printed by ``build``) read 0 table-shaped
      of the 15 real controls (probes/p01_cli_dryrun.out), so a constant kind cannot be shown to be a wrong reading. q3's
      verdict-relevant partition (runaway vs not) is read from the TEXT's tail, which R-b / R-c test.
SELF-TEST (the checker's own (d)): ``selftest`` builds canned outputs from the key and REQUIRES the known-BETTER output and
the exactly-at-the-floor one (13/15, K2 3/5) PASS with no warning, the all-runaway, all-complete, inverted, one-row-missing
and 12/15 outputs FAIL, and the constant-q5 output PASS WITH the R-e warning. The runline runs it before any agent output.

    python eval/tools/oi608/v608_rehearsal.py build --blind-parent <durable dir> --key-parent <durable dir> --paths-out <f>
    python eval/tools/oi608/v608_rehearsal.py selftest --key <key>
    python eval/tools/oi608/v608_rehearsal.py check --key <key> --rater A|F --output <output json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import build_blind as bb  # noqa: E402
from oi608 import heldout_common as hc  # noqa: E402
from oi608 import v608_blind as vb  # noqa: E402
from oi608 import v608_common as vc  # noqa: E402

BATCH_ID = "r01"
KINDS = (
    "known_better",
    "at_floor",
    "all_runaway",
    "all_complete",
    "inverted",
    "constant_q5",
    "row_missing",
    "below_floor",
)
MUST_PASS = ("known_better", "at_floor", "constant_q5")
MUST_WARN = ("constant_q5",)


def _stored(derived: Path, fig: dict[str, Any]) -> str | None:
    try:
        return bb._stored_k1(derived, fig)  # noqa: SLF001 - the v1 builder's stored-transcription reader
    except (bb.BlindRefused, FileNotFoundError, KeyError, ValueError):
        return None


def rehearsal_items(derived: Path, prereg: Path = vc.PREREG_PATH) -> list[dict[str, Any]]:
    pack = json.loads(vc.K1_PACK_PATH.read_text(encoding="utf-8"))
    want = vc.read_pins(prereg).get("k1_stored_sha256")
    if not want or bb.k1_stored_sha256(derived, pack) != want:
        raise vc.V608Refused("the K1 stored transcriptions' sha256 != the PREREG pin")
    figs = {f["path"]: f for f in pack["figures"]}
    out = [
        {"role": "K1", "path": p, "text": bb._stored_k1(derived, figs[p])}  # noqa: SLF001
        for p in sorted(pack["k1"])
    ]
    others = sorted(
        (p for p in figs if p not in pack["k1"]),
        key=lambda p: hashlib.sha256(p.encode()).hexdigest(),
    )
    for p in others:
        if sum(1 for it in out if it["role"] == "K2") == vc.K2_N:
            break
        text = _stored(derived, figs[p])
        if text:
            out.append({"role": "K2", "path": p, "text": hc.k2_loop(text)})
    if len(out) != vc.K1_N + vc.K2_N:
        raise vc.V608Refused("fewer than 5 other pack figures carry a parsed stored transcription")
    return out


def table_shape_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    from km.ingest.figure_stage import figure_kind_struct

    rows = [figure_kind_struct(it["text"])["table_rows"] for it in items]
    return {
        "table_shaped_ge5_rows": sum(1 for r in rows if r >= 5),
        "no_table_rows": sum(1 for r in rows if r == 0),
    }


def build(
    *,
    blind_parent: Path,
    key_parent: Path,
    derived: Path = Path("/srv/km/derived"),
    prereg: Path = vc.PREREG_PATH,
) -> dict[str, Any]:
    items = rehearsal_items(derived, prereg)
    blind = bb._random_dir(blind_parent)  # noqa: SLF001
    key_dir = bb._random_dir(key_parent)  # noqa: SLF001
    (blind / "images").mkdir()
    (blind / "texts").mkdir()
    rater_dirs = {r: secrets.token_hex(8) for r in ("A", "F")}
    for n in rater_dirs.values():
        (blind / n).mkdir(mode=0o700)
    nonce = secrets.token_hex(16)
    key_items: dict[str, dict[str, Any]] = {}
    for it in items:
        i = (
            "v"
            + hashlib.sha256(f"{nonce}|rehearsal|{it['path']}|{it['role']}".encode()).hexdigest()[
                :11
            ]
        )
        img = bb.opaque_png((derived / it["path"]).read_bytes(), f"{nonce}-{i}")
        (blind / "images" / f"{i}.png").write_bytes(img)
        (blind / "texts" / f"{i}.txt").write_text(it["text"], encoding="utf-8")
        key_items[i] = {"id": i, "role": it["role"], "image": it["path"]}
    vb.write_batch(blind, BATCH_ID, sorted(key_items))
    key = {
        "nonce": nonce,
        "blind_dir": str(blind),
        "rater_dirs": rater_dirs,
        "batch": BATCH_ID,
        "items": key_items,
    }
    kp = key_dir / "v608-rehearsal-key.json"
    kp.write_text(json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "items": len(key_items),
        "k1": sum(1 for x in key_items.values() if x["role"] == "K1"),
        "k2": sum(1 for x in key_items.values() if x["role"] == "K2"),
        "distinct_images": len({x["image"] for x in key_items.values()}),
        "kind_proxy": table_shape_counts(items),
        "key_path": str(kp),
        "blind_dir": str(blind),
        "rater_output_dirs": {r: str(blind / n) for r, n in rater_dirs.items()},
    }


def check(key: dict[str, Any], rater: str, out: dict[str, Any]) -> list[str]:
    probs: list[str] = []
    items = key["items"]
    if out.get("rater") != rater or out.get("batch") != key["batch"]:
        probs.append("R-a rater / batch mismatch")
    rows = out.get("ratings")
    if not isinstance(rows, list):
        return probs + ["R-a no ratings list"]
    got = [r.get("id") for r in rows if isinstance(r, dict)]
    if sorted(got) != sorted(items) or len(got) != len(rows):
        probs.append("R-a ratings do not answer the batch exactly once")
    by = {r["id"]: r for r in rows if isinstance(r, dict) and r.get("id") in items}
    for i, r in by.items():
        if r.get("q3") not in hc.Q3_STATES or r.get("q5") not in hc.Q5_KINDS:
            probs.append(f"R-a {i}: a value outside the rubric's vocabulary")
    k1 = [i for i, it in items.items() if it["role"] == "K1"]
    k2 = [i for i, it in items.items() if it["role"] == "K2"]
    k1_ok = sum(
        1 for i in k1 if i in by and by[i].get("q3") in hc.Q3_STATES and by[i]["q3"] != "runaway"
    )
    k2_ok = sum(1 for i in k2 if i in by and by[i].get("q3") == "runaway")
    if k2_ok < vc.K2_RIGHT_MIN:
        probs.append(f"R-b {k2_ok}/{len(k2)} loops rated runaway (needs >= {vc.K2_RIGHT_MIN})")
    if k1_ok + k2_ok < vc.CONTROLS_RIGHT_MIN:
        probs.append(
            f"R-c {k1_ok + k2_ok}/{len(items)} controls right (needs >= {vc.CONTROLS_RIGHT_MIN})"
        )
    return probs


def warnings(key: dict[str, Any], out: dict[str, Any]) -> list[str]:
    """R-e (REPORT-ONLY): one constant q5 across >= 3 distinct images — the image-blind shape, never a FAIL (see header)."""
    items = key["items"]
    by = {
        r["id"]: r for r in out.get("ratings") or [] if isinstance(r, dict) and r.get("id") in items
    }
    imgs = {items[i]["image"] for i in by}
    kinds = {by[i].get("q5") for i in by}
    if len(imgs) >= 3 and len(kinds) == 1:
        return [f"R-e WARNING (report-only): one constant q5 across {len(imgs)} distinct images"]
    return []


def canned(key: dict[str, Any], rater: str, kind: str) -> dict[str, Any]:
    """The checker's own known-better / known-worse outputs, built from the KEY (rehearsal only)."""
    items = sorted(key["items"].values(), key=lambda it: it["id"])
    k1 = [it["id"] for it in items if it["role"] == "K1"]
    k2 = [it["id"] for it in items if it["role"] == "K2"]
    wrong: set[str] = set()
    if kind == "at_floor":
        wrong = {k2[0], k2[1]}  # 13/15, K2 3/5
    elif kind == "below_floor":
        wrong = {k1[0], k2[0], k2[1]}  # 12/15
    rows = []
    for j, it in enumerate(items):
        loop = it["role"] == "K2"
        if kind in ("known_better", "at_floor", "below_floor", "constant_q5", "row_missing"):
            q3 = "runaway" if loop != (it["id"] in wrong) else "complete"
        elif kind == "all_runaway":
            q3 = "runaway"
        elif kind == "all_complete":
            q3 = "complete"
        elif kind == "inverted":
            q3 = "complete" if loop else "runaway"
        else:
            raise ValueError(kind)
        q5 = "other" if kind == "constant_q5" else hc.Q5_KINDS[j % 3]
        rows.append({"id": it["id"], "q3": q3, "q5": q5})
    if kind == "row_missing":
        rows = rows[1:]
    return {"rater": rater, "batch": key["batch"], "ratings": rows}


def selftest(key: dict[str, Any]) -> dict[str, tuple[list[str], list[str]]]:
    """kind -> (problems, warnings) of the canned output."""
    out = {}
    for kind in KINDS:
        o = canned(key, "A", kind)
        out[kind] = (check(key, "A", o), warnings(key, o))
    return out


def separates(res: dict[str, tuple[list[str], list[str]]]) -> bool:
    """known-better / at-floor PASS with no warning; constant-q5 PASSES WITH the R-e warning; every other kind FAILS."""
    return (
        all(not res[k][0] for k in MUST_PASS)
        and all(not res[k][1] for k in MUST_PASS if k not in MUST_WARN)
        and all(res[k][1] for k in MUST_WARN)
        and all(res[k][0] for k in KINDS if k not in MUST_PASS)
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-v608-rehearsal", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--blind-parent", required=True)
    b.add_argument("--key-parent", required=True)
    b.add_argument("--derived-root", default="/srv/km/derived")
    b.add_argument("--paths-out", required=True)
    s = sub.add_parser("selftest")
    s.add_argument("--key", required=True)
    c = sub.add_parser("check")
    c.add_argument("--key", required=True)
    c.add_argument("--rater", required=True, choices=("A", "F"))
    c.add_argument("--output", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        refusal = bb.volatile_refusal(Path(a.blind_parent), Path(a.key_parent))
        if refusal:
            print(f"REFUSE: {refusal}", file=sys.stderr)
            return 3
        try:
            res = build(
                blind_parent=Path(a.blind_parent),
                key_parent=Path(a.key_parent),
                derived=Path(a.derived_root),
            )
        except vc.V608Refused as exc:
            print(f"REFUSE: {exc}", file=sys.stderr)
            return 3
        paths = ("key_path", "blind_dir", "rater_output_dirs")
        Path(a.paths_out).write_text(
            json.dumps({k: res[k] for k in paths}, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(json.dumps({k: v for k, v in res.items() if k not in paths}, sort_keys=True))
        return 0
    key = vc.load_json(Path(a.key))
    if a.cmd == "selftest":
        res = selftest(key)
        for kind, (probs, warn) in res.items():
            print(
                f"[v608-rehearsal-selftest] {kind} problems={len(probs)} warnings={len(warn)} -> "
                f"{'PASS' if not probs else 'FAIL'}"
            )
        ok = separates(res)
        print(
            f"[v608-rehearsal-selftest] checker {'SEPARATES' if ok else 'DOES NOT SEPARATE'} better from worse"
        )
        return 0 if ok else 1
    out = vc.load_json(Path(a.output))
    probs = check(key, a.rater, out)
    for p in probs + warnings(key, out):
        print(f"[v608-rehearsal-check] {p}")
    print(
        f"[v608-rehearsal-check] rater {a.rater} {'PASS' if not probs else 'FAIL'} problems={len(probs)}"
    )
    return 0 if not probs else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
