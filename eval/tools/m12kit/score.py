"""M12 KIT score (B3; CONTRACT-S3A sections 4.7 and 6, ``score --run R``): m12.json through the PINNED scorer and
s3.json through the PINNED S3 decision. Nothing here computes a figure of its own.

  m12.json  the pinned ``xprompt.m12`` score command run as it stands (``m12.main``: the draw prefix at the FIXED n of
            state.json, ``m12.pooled_units`` over the T1 / X side files, ``m12.score``, its doors and its stamp),
            on the kit's label file (labels/labels.json, B2's consolidation). Byte for byte what
            ``python -m xprompt.m12 score`` writes; a rehearsal root passes --not-a-reading (stamped NOT A READING).
  s3.json   ``verdict.decide_s3(rules, {"word": S2's word of record}, m12.json, None)``: Leg S's labels are not in this
            kit (labels_s None), so a gain reads "M12 GAIN" and Leg S follows (D#10.7).

The S2 word is read (and checked PROCEED) BEFORE anything is written; m12.json and s3.json are written together, only
when both are made. Two scoring runs on the same inputs are byte-identical (no clock, sorted keys). Printed: the S3
word, M12's word, per language the figures as m12.json carries them with L3 under the strict map and the share of
X's named entries that are names only by the concept clause (m12.strict_map_print), counts and rates only.
"""

from __future__ import annotations

import contextlib
import io
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import gates as G
from m12kit import state as ST

M12_FILE = "m12.json"
S3_FILE = "s3.json"
S3_SCHEMA = "xp-m12kit-s3/1"


def score_dir(run_root: Path) -> Path:
    return K.local_only(run_root) / "score"


def labels_path(run_root: Path) -> Path:
    return Path(run_root) / "local-only" / "labels" / "labels.json"


def pinned_m12_score(
    *,
    draw: Path,
    n: Mapping[str, int],
    t1: Path,
    x: Path,
    labels: Path,
    rules_path: Path,
    out: Path,
    not_a_reading: bool,
) -> None:
    """The pinned m12 score command, in process (its stdout / stderr kept off the console: they carry paths); its
    refusal is a named Refused."""
    from xprompt import m12

    argv = [
        "score",
        "--draw",
        str(draw),
        "--n",
        json.dumps({str(k): int(v) for k, v in sorted(n.items())}, sort_keys=True),
        "--t1",
        str(t1),
        "--x",
        str(x),
        "--labels",
        str(labels),
        "--rules",
        str(rules_path),
        "--out",
        str(out),
    ] + (["--not-a-reading"] if not_a_reading else [])
    so, se = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(so), contextlib.redirect_stderr(se):
        rc = m12.main(argv)
    if rc != 0 or not out.is_file():
        why = (se.getvalue().strip().splitlines() or ["no reason given"])[-1]
        raise K.Refused(f"score: the pinned m12 score refused: {why}")


def s3_doc(
    rules: Mapping[str, Any],
    s2_word: str,
    s2_sha: str,
    m12doc: Mapping[str, Any],
    m12_sha: str,
    rules_sha: str,
) -> dict[str, Any]:
    """The pinned decide_s3 on S2's word of record and m12.json (labels_s None), with its card word."""
    from xprompt import margins as MG
    from xprompt import verdict as V

    try:
        s3 = V.decide_s3(rules, {"word": s2_word}, m12doc, None)
        cw = (
            V.card_word(rules, "S3", s3["word"])
            if s3["word"] in ("PASS", "FAIL", "NO READING")
            else "none yet"
        )
    except MG.Refused as exc:
        raise K.Refused(f"score: the pinned decide_s3 refused: {exc}") from exc
    of_record = bool(m12doc.get("of_record"))
    return {
        "schema": S3_SCHEMA,
        "stage": "S3",
        "word": s3["word"],
        "card_word": cw,
        "detail": s3,
        "s2": {"word": s2_word, "sha256": s2_sha},
        "m12_sha256": m12_sha,
        "labels_s": "not in this kit: Leg S's labels follow only an M12 gain (D#10.7)",
        "rules_sha256": rules_sha,
        "of_record": of_record,
        "stamp": "of record" if of_record else "NOT A READING",
    }


def score(run_root: Path) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """``score --run R``: m12.json and s3.json under local-only/score/ (both or neither). Returns (m12, s3, lines)."""
    from xprompt import margins as MG

    run_root = Path(run_root)
    st = ST.load(run_root)
    if st.get("n") is None:
        raise K.Refused("score: n is not fixed (G7): M12 is scored on the full draw at the fixed n")
    lab = labels_path(run_root)
    if not lab.is_file():
        raise K.Refused("score: labels/labels.json is absent (consolidate first)")
    mat = G.material(run_root)
    word = G.s2_word(mat)
    if word != G.S2_WORD:
        raise K.Refused(f"score: S2 reads {word}: the card ended at S2; S3 is not run")
    rules = MG.load_rules(K.RULES)
    sd = score_dir(run_root)
    tmp = sd / f".{M12_FILE}.tmp"
    if tmp.exists():
        tmp.unlink()
    try:
        pinned_m12_score(
            draw=mat.draw,
            n=st["n"],
            t1=mat.t1,
            x=mat.x,
            labels=lab,
            rules_path=K.RULES,
            out=tmp,
            not_a_reading=not mat.of_record,
        )
        m12doc = K.read_json(tmp)
        if mat.of_record and not m12doc.get("of_record"):
            raise K.Refused("score: m12.json is not of record on the real root (N4a)")
        s3 = s3_doc(
            rules,
            word,
            K.sha_file(mat.s2),
            m12doc,
            K.sha_file(tmp),
            MG.rules_sha256(K.RULES),
        )
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise
    tmp.replace(sd / M12_FILE)
    K.write_json(sd / S3_FILE, s3)
    return m12doc, s3, [*G.rehearsal_note(run_root), *report_lines(rules, m12doc, s3)]


def _r(rate: Mapping[str, Any] | None) -> str:
    if not rate:
        return "-"
    return f"{int(rate.get('k') or 0)}/{int(rate.get('n') or 0)} ({rate.get('rate')})"


def _d(diff: Mapping[str, Any] | None) -> str:
    d = diff or {}
    return (
        f"delta {d.get('delta')} lo {d.get('lo')} hi {d.get('hi')} documents {d.get('n_passages')}"
    )


def report_lines(
    rules: Mapping[str, Any], m12doc: Mapping[str, Any], s3: Mapping[str, Any]
) -> list[str]:
    """The S3 report lines: counts, rates and words (no id, no surface)."""
    from xprompt import margins as MG

    det = s3.get("detail") or {}
    dm = det.get("m12") or {}
    per = dm.get("per_language") or {}
    out = [
        f"M12KIT S3: {s3['word']} card {s3['card_word']} (M12 {dm.get('word')}; S2 {s3['s2']['word']}) "
        f"{s3['stamp']}"
    ]
    out += [f"  why: {w}" for w in det.get("why") or []]
    out += [f"  relay: {r}" for r in det.get("relay") or []]
    bl = m12doc.get("by_language") or {}
    for lang in [*MG.languages(rules, "cells"), *MG.languages(rules, "printed")]:
        b = bl.get(lang) or {}
        p = per.get(lang) or {}
        if "state" in p:
            words = f"{p['state']} ({p.get('why')})"
        else:
            words = f"L3 {p.get('L3')} L4 {p.get('L4')} L5 {p.get('L5')}"
        strict = b.get("strict") or {}
        out.append(
            f"M12KIT S3 {lang}: {words}; T_nn {_r(b.get('T_nn'))} FH {_r(b.get('FH'))} LH {_r(b.get('LH'))} "
            f"NR_T {_r(b.get('NR_T'))} NR_X {_r(b.get('NR_X'))}; L3 {_d(b.get('L3_diff'))}; L5 {_d(b.get('L5_diff'))}"
        )
        out.append(
            f"M12KIT S3 {lang} strict map (printed, no act): L3 {p.get('L3_strict', '-')} "
            f"{_d(strict.get('L3_diff'))}; X's named entries names only by the concept clause "
            f"{_r(b.get('x_named_names_only_by_clause'))}; unsure + UNRESOLVED share {b.get('unresolved_share')}; "
            f"type agreement {_r(b.get('type_agreement'))}"
        )
    ka = m12doc.get("known_answer") or {}
    out.append(
        f"M12KIT S3 known answers: planted {ka.get('planted')} missed {ka.get('missed')} stop "
        f"{'yes' if ka.get('stop') else 'no'}"
    )
    out += [f"  note: {n}" for n in m12doc.get("notes") or []]
    return out
