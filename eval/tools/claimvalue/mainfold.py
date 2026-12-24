"""PREREG-cv Rev 3.2 section 8 BUILD (a) — the MAIN-MODE fold of the governed keep/cut reading (A1, OI-537). Pure core + CLI.

It turns the governed reading's graded units (claimvalue.kit.fold's ``units``) into the per-input verdict lines of PREREG-cv
section 3, through the REGISTERED code only:

* G per input = ``readability.input_effect(units, inp, mode="main", prereg_tag=...)`` — the EXPOSED-pairs filter
  (``readability._exp_effect``: I1 a fact row cited, I2 a page cited, I3 / I3-EW a kg-only chunk cited as a passage, I4 a callout
  rendered, same-path pairs); the fold re-derives the same exposed population for the harm count line and ASSERTS its own
  completeness differences equal input_effect's (one implementation of the filter, never a second copy);
* the verdict = ``readability.verdict(g, harm_on_minus_off, noise, delta=0.05, alpha_keep=ALPHA_KEEP_REV3,
  alpha_harm=ALPHA_HARM_REV3)`` — BOTH alphas passed EXPLICITLY (R-136-20 option A; the function's 0.05 default is the
  superseded Rev 2 value) — and EVERY line passes ``readability.require_rev3`` before it is written (Fable A1R3 r1 MINOR-2);
* the header line is ``readability.rev3_header()``; the output records ``grader.stamp()`` (c4_floor_metric "action").

Reading status per line (PREREG sections 3 / 4; the owner decides every consequence, R-127-8 — nothing here flips a lever):
  VERDICT      a P1 verdict input with exposed pairs n >= the ruled 80 (R-136-20);
  REPORT-ONLY  n below 80, or the KG arm (I3 / I3-EW: R-136-20 "KG arm report-only"), or a P2 / P3 / stratum line;
  NO READING   the input's ON or OFF arm was not driven, or I4 while [contradiction].user_visible = false (R-133-10).
P2 / P3 lines are computed BY CLASS and reported; a significant P2 harm is a NAMED FLAG (never offsets, never rescues a P1 line).
The governing population is the union C + R; the C and R strata are printed separately too (R-116-17).

A main run REQUIRES the PREREG-cv tag: the tag must exist and the PREREG bytes at the tag must equal the working file's
(``verify_tag``). ``--rehearsal`` (stub-graded rehearsal units only) skips the tag, REFUSES an output path outside a
``rehearsal`` run root, and stamps every line "REHEARSAL — NOT A READING".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from claimvalue import grader as gr  # noqa: E402
from claimvalue import readability as rd  # noqa: E402

DELTA = 0.05  # R-134-1
N_RULED = 80  # R-136-20 option A
CLASSES = ("P1", "P2", "P3")
STRATA = ("C", "R")
KG_INPUTS = frozenset({"I3", "I3-EW"})
PREREG_REL = "eval/packs/claimvalue/PREREG-cv-governed-reading.txt"
REHEARSAL_TAG = "REHEARSAL-NO-TAG"


class Refused(RuntimeError):
    pass


def _comp(cls: str):
    return lambda u: (u.get("completeness") or {}).get(cls)


def exposed_sub(units: Sequence[Mapping[str, Any]], inp: str) -> list[Mapping[str, Any]]:
    """The exposed population of input ``inp`` exactly as readability.input_effect selects it (asserted by ``line``)."""
    on, off = {**rd.INPUT_EFFECT, **rd.COMPARISON_EFFECT}[inp]
    exposed = {u["qid"] for u in units if u["arm"] == on and rd._exp_effect(u, inp)}
    sub = [u for u in units if u["qid"] in exposed]
    if inp == "I4":
        pa = {u["qid"]: u.get("path") for u in sub if u["arm"] == on}
        pb = {u["qid"]: u.get("path") for u in sub if u["arm"] == off}
        sub = [u for u in sub if pa.get(u["qid"]) == pb.get(u["qid"])]
    return sub


def line(
    units: Sequence[Mapping[str, Any]],
    inp: str,
    *,
    cls: str,
    prereg_tag: str,
    tensions_visible: bool,
) -> dict[str, Any]:
    on, off = {**rd.INPUT_EFFECT, **rd.COMPARISON_EFFECT}[inp]
    arms = {u["arm"] for u in units}
    base = {"input": inp, "class": cls, "on_arm": on, "off_arm": off}
    if on not in arms or off not in arms:
        return {
            **base,
            "status": "NO READING",
            "reason": f"arm not driven ({sorted({on, off} - arms)})",
        }
    if inp == "I4" and not tensions_visible:
        return {
            **base,
            "status": "NO READING",
            "reason": "[contradiction].user_visible = false (R-133-10)",
        }
    g = rd.input_effect(units, inp, mode="main", prereg_tag=prereg_tag, cls=cls)
    sub = exposed_sub(units, inp)
    if rd.paired(sub, on, off, _comp(cls)) != g:
        raise Refused(
            f"{inp}/{cls}: the fold's exposed population differs from readability.input_effect's"
        )
    harm = rd.paired(sub, on, off, lambda u: u.get("harm"))
    noise = rd.paired(units, "BASE", "NOISE", _comp(cls))
    v = rd.require_rev3(
        rd.verdict(
            g,
            harm,
            noise,
            delta=DELTA,
            alpha_keep=rd.ALPHA_KEEP_REV3,
            alpha_harm=rd.ALPHA_HARM_REV3,
        )
    )
    if cls != "P1":
        status, why = "REPORT-ONLY", f"{cls} line (reported by class; never rescues or offsets P1)"
    elif inp in KG_INPUTS:
        status, why = "REPORT-ONLY", "the KG arm reads report-only (R-136-20)"
    elif v["n"] < N_RULED:
        status, why = (
            "REPORT-ONLY",
            f"exposed pairs {v['n']} < the ruled n {N_RULED} (PREREG section 4)",
        )
    else:
        status, why = "VERDICT", "P1 verdict input at the ruled n"
    out = {
        **base,
        **{
            k: v[k]
            for k in ("verdict", "n", "mean", "ci95", "p_keep", "p_harm_mean", "p_harm_count")
        },
        "noise_abs_mean": v["noise_abs_mean"],
        "alpha_keep": v["alpha_keep"],
        "alpha_harm": v["alpha_harm"],
        "harm_pairs": len(harm),
        "status": status,
        "reason": why,
    }
    if cls == "P2" and v["verdict"] == "CUT-HARM":
        out["named_flag"] = "P2 HARM (a named flag, PREREG section 3)"
    return out


def main_fold(
    units: Sequence[Mapping[str, Any]],
    *,
    strata: Mapping[str, str],
    prereg_tag: str,
    tensions_visible: bool,
    rehearsal: bool = False,
) -> dict[str, Any]:
    if not prereg_tag:
        raise Refused("the main-mode fold needs the PREREG-cv tag (or the rehearsal marker)")
    inputs = [*rd.INPUT_EFFECT, *rd.COMPARISON_EFFECT]
    lines: list[dict[str, Any]] = []
    for inp in inputs:
        for cls in CLASSES:
            lines.append({"population": "C+R", **line(units, inp, cls=cls, prereg_tag=prereg_tag,
                                                       tensions_visible=tensions_visible)})  # fmt: skip
        for st in STRATA:
            sub = [u for u in units if strata.get(u["qid"]) == st]
            ln = line(sub, inp, cls="P1", prereg_tag=prereg_tag, tensions_visible=tensions_visible)
            if ln["status"] == "VERDICT":
                ln = {
                    **ln,
                    "status": "REPORT-ONLY",
                    "reason": f"stratum {st} printed separately (R-116-17)",
                }
            lines.append({"population": st, **ln})
    for ln in lines:
        if "verdict" in ln and (ln["alpha_keep"], ln["alpha_harm"]) != (
            rd.ALPHA_KEEP_REV3,
            rd.ALPHA_HARM_REV3,
        ):
            raise Refused(
                "a line escaped require_rev3"
            )  # belt and braces: every written verdict line is at Rev 3
    return {
        "header": rd.rev3_header(),
        "rehearsal": rehearsal,
        "label": "REHEARSAL — NOT A READING" if rehearsal else gr.stamp()["instrument_label"],
        "grader": gr.stamp(),
        "prereg_tag": prereg_tag,
        "delta": DELTA,
        "n_ruled": N_RULED,
        "questions": len({u["qid"] for u in units}),
        "units": len(units),
        "lines": lines,
    }


def keyed_lines(res: Mapping[str, Any]) -> list[str]:
    tag = "A1-MAINFOLD-REHEARSAL" if res["rehearsal"] else "A1-MAINFOLD"
    out = [f"{tag} {res['header']} grader={res['grader']['grader']} label={res['label']} prereg_tag={res['prereg_tag']} "
           f"questions={res['questions']} units={res['units']}"]  # fmt: skip
    for ln in res["lines"]:
        head = f"{tag}-LINE input={ln['input']} class={ln['class']} population={ln['population']} status={ln['status']}"
        if "verdict" in ln:
            out.append(
                f"{head} verdict={ln['verdict']} n={ln['n']} mean={ln['mean']:.4f} p_keep={ln['p_keep']:.4f} "
                f"p_harm_mean={ln['p_harm_mean']:.4f} p_harm_count={ln['p_harm_count']:.4f} "
                f"alpha_keep={ln['alpha_keep']} alpha_harm={ln['alpha_harm']}"
                + (" FLAG" if ln.get("named_flag") else "")
            )
        else:
            out.append(f"{head} reason={ln['reason']}")
    return out


def verify_tag(root: Path, tag: str) -> str:
    """The tag exists and the PREREG bytes at the tag equal the working file's; returns their sha256."""
    r = subprocess.run(["git", "-C", str(root), "rev-parse", "-q", "--verify", f"refs/tags/{tag}"],
                       capture_output=True, text=True, check=False)  # fmt: skip
    if r.returncode != 0:
        raise Refused(f"PREREG-cv tag {tag!r} does not exist")
    blob = subprocess.run(
        ["git", "-C", str(root), "show", f"{tag}:{PREREG_REL}"], capture_output=True, check=False
    )
    if blob.returncode != 0:
        raise Refused(f"the tag {tag!r} does not carry {PREREG_REL}")
    work = (root / PREREG_REL).read_bytes()
    if blob.stdout != work:
        raise Refused(f"the PREREG at {tag!r} differs from the working file")
    return hashlib.sha256(work).hexdigest()


def main(
    argv: list[str] | None = None,
) -> int:  # pragma: no cover - CLI (executed by the A1 refresh rehearsal)
    import tomllib

    p = argparse.ArgumentParser(prog="claimvalue.mainfold")
    p.add_argument("--units", type=Path, required=True, help="local-only graded-units.jsonl")
    p.add_argument(
        "--fold",
        type=Path,
        required=True,
        help="the fold json whose local_only names the units' sha256",
    )
    p.add_argument(
        "--pack", type=Path, required=True, help="local-only pack JSONL (qid -> stratum)"
    )
    p.add_argument("--toml", type=Path, required=True)
    p.add_argument("--prereg-tag", default="")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--rehearsal", action="store_true")
    a = p.parse_args(argv)
    root = Path(__file__).resolve().parents[3]
    try:
        fj = json.loads(a.fold.read_text())
        sha = hashlib.sha256(a.units.read_bytes()).hexdigest()
        if sha != fj["local_only"]["graded-units.jsonl"]:
            raise Refused("graded-units sha256 != the fold's local_only key")
        if a.rehearsal:
            if "rehearsal" not in a.out.resolve().parts:
                raise Refused("--rehearsal writes only under a rehearsal run root")
            if a.prereg_tag:
                raise Refused("--rehearsal takes no --prereg-tag")
            tag, prereg_sha = (
                REHEARSAL_TAG,
                hashlib.sha256((root / PREREG_REL).read_bytes()).hexdigest(),
            )
        else:
            tag = a.prereg_tag
            prereg_sha = verify_tag(root, tag)
        units = [json.loads(x) for x in a.units.read_text().split("\n") if x.strip()]
        strata = {
            json.loads(x)["qid"]: json.loads(x).get("stratum", "C")
            for x in a.pack.read_text().split("\n")
            if x.strip()
        }
        toml = tomllib.loads(a.toml.read_text())
        visible = bool(toml.get("contradiction", {}).get("user_visible", True))  # code default true
        res = main_fold(
            units, strata=strata, prereg_tag=tag, tensions_visible=visible, rehearsal=a.rehearsal
        )
    except (Refused, rd.Refused) as exc:
        print(f"claimvalue.mainfold: REFUSED: {exc}", file=sys.stderr)
        return 3
    res = {**res, "prereg_sha256": prereg_sha, "units_sha256": sha, "tensions_visible": visible}
    a.out.write_text(json.dumps(res, indent=1, sort_keys=True, default=str) + "\n")
    print("\n".join(keyed_lines(res)))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
