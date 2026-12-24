#!/usr/bin/env python3
"""OI-686 Track B step B4 — the K1-K5 T1 WRITER CONTRACT, as a REPORT-ONLY would-write tool. It never touches a database.

Contract of record: lane T PLAN row T.1 (f) (eval/reports/session-109/lanes/t/PLAN.txt, K1-K5), carried by PLAN-r7
section 7 B4 (eval/reports/session-131/d1p/PLAN-r7.txt): the rebuilt T1 extraction rows carry the evidence key that
km.common.degradations.labels names (its ABSENCE is what makes a T1 row "suspect — under OI-487").
  K1 the key literal is IMPORTED (EVIDENCE_KEY below) — never restated.
  K2 its value = sha256 of the PINNED PREREG bytes, checked three ways: the checkout file, the bytes AT the pin's tag
     (`git show <tag>:<path>`), and the pin record's own sha must all agree. Companion keys: matcher_policy_sha,
     matcher_lexicon_sha, matcher_embedder_root, predictions_sha, matcher_tag, matcher_scorer, matcher_pin_ruling.
  K3 stamped ONLY under the OWNER-PINNED instrument: a pin record (PIN_KIND, the owner's ruling id, the PREREG, policy
     id + sha, the bands state the PREREG registered, a per-language f1_lower bar) AND a report from the W1 re-scorer
     (t1_w1_rescore.SCORER_ID) whose policy sha and bands state equal the pin's. The exact scorer never stamps.
     DEPARTURE NAMED (for the controller + review): lane T's K3 said "a policy whose bands are pinned
     (Bounds.bands_pinned)". PREREG-w1-matcher revision 3 (§0 G4) registers policy G with its bands UNPINNED (tier 2
     abstains; no band is fitted for G), so the instrument an owner G pin pins HAS unpinned bands. K3 here therefore
     requires the running bands state to EQUAL the pinned record's, not to be "pinned" — the reason K3 exists (no stamp
     from an uncalibrated instrument) is kept: the record must exist and match byte-identity of policy + PREREG.
     INSTRUMENT IDENTITY (Fable r1 on lane TRACKB2, MAJOR-1): PREREG r3 §1 / §0 G3 define the instrument as the FOUR files
     of eval/packs/fact-match/module-pin-r3.json. The pin record names that pin file {path, sha256}; the writer refuses
     unless the pin file's bytes match, fact_match_c0.pins.check_module_pin passes at the running checkout, the report
     records the same module_pin, and the report's module_sha equals the pinned sha256 for EVERY pinned file (and its
     lexicon_sha256 equals the pinned qualifiers.toml) — a report scored after fact_match.py moved (e.g. OI-739's
     value_state change, R-136-28) is refused.
  K4 pin tests: tests/unit/eval_tools/test_t1_w1_writer.py (no pin -> refuse; a stamped row -> is_t1_suspect False; an
     exact-scorer row -> True).
  K5 the GOVERNING write is R-108-9 (b) inside the live `km-eval --write-gates` loop (src/km/evalx/runner.py) — src
     work, post-W9 (PW1), NOT built here. This tool computes the rows that write WOULD carry and prints them to a JSON
     file marked written_to_km false. It has no DIRECT DB import (ast-tested) and opens no connection — executed by
     test_cli_runs_with_no_network_and_a_dead_dsn (sockets raising, a dead DSN). Transitively the gold loader
     (t1_w1_rescore -> draw_g._gold -> km.evalx.runner) imports km.common.db; nothing connects.
Bars: the pin record's bars_f1_lower[language] is the R-109-30 bar the R-108-9 packet re-derives (B5); a language with
no bar gets no row (listed in the output as no_bar_cells). Only the f1 metric is emitted (f1 = f1_lower, rounded as the
report rounds it); modality_accuracy stays in the report, report-only — whether the governing write also carries a
modality row is a PW1 design question (the old exact-scorer modality rows would otherwise stay suspect).
HARDENING (OI-686, Fable b5 r1 MINOR-3; lane h-ruled, session 142) — four refusals the B5 review found missing:
  (a) the PREREG is revision r3 at its tag (PREREG_R3_PATH / PREREG_R3_TAG), never another tagged revision;
  (b) a bar for EVERY gold language and no other — the gold languages are the keys of the B5 derivation's ``midpoint``
      (the derivation is a CONSTANT of this writer, B5_DERIVATION_PATH at B5_DERIVATION_SHA256, anchored as (a) anchors
      the PREREG; the pin's ``bars_derivation`` must name exactly it — fold F1 of REVIEW-r1: a pin that edited its bars
      and re-pointed its own derivation pointer was accepted);
  (c) no bar below that language's known-worse midpoint (the same file; every midpoint a number in (0, 1), which
      refuses NaN and infinity too);
  (d) the ruling id is a ruling of record: the pin's ``ruling`` is EXACTLY an id (no whitespace — fold F9), its
      session's owner-rulings.txt (= the pin's ``ruling_source``) carries a line starting with the pin's
      ``ruling_text_key`` whose id ends there (followed by a space, "(" or the line's end — fold F1 T4b), and the
      derivation's ``pin_ruling`` names the same id.
Usage: PYTHONPATH=src:eval/tools python eval/tools/t1_w1_writer.py --report R/report.json --pin PIN.json --out WW.json
Exit 2 on any refusal, nothing written. Zero model calls.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import t1_w1_rescore as rs  # noqa: E402
from fact_match_c0 import calib, pins  # noqa: E402

from km.claims.strata_trust import Trust  # noqa: E402
from km.common.degradations.labels import T1_SUSPECT_EVIDENCE_KEY  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
#: K1 — the key, imported (never restated)
EVIDENCE_KEY = T1_SUSPECT_EVIDENCE_KEY
PIN_KIND = "fm-g-owner-pin-v1"
_PIN_FIELDS = (
    "pin",
    "ruling",
    "prereg_path",
    "prereg_tag",
    "prereg_sha256",
    "policy_id",
    "policy_sha",
    "bands_pinned",
    "bars_f1_lower",
    "module_pin",
    # OI-686 B4 hardening (Fable b5 r1 MINOR-3; lane h-ruled, session 142): the fields the four checks below read
    "bars_derivation",
    "ruling_source",
    "ruling_text_key",
)
#: OI-686 B4 hardening (a): the ONE pre-registration a T1 stamp may cite — revision 3 at its tag. A pin re-pointed at
#: another revision (r2.1 is tagged and its bytes verify against their own tag) refuses.
PREREG_R3_PATH = "eval/packs/fact-match/PREREG-w1-matcher-r3.txt"
PREREG_R3_TAG = "m-prereg-w1-matcher-r3"
_RULING_RE = re.compile(r"R-(\d+[a-z]?)-\d+")
#: OI-686 B4 hardening (b)/(c), fold F1 of REVIEW-r1: the ONE B5 bar derivation (R-109-30 midpoints of the known-worse
#: arms) the bars are checked against — a constant, never the pin's own pointer. Its sha256 equals the committed owner
#: pin's bars_derivation.sha256 (eval/packs/fact-match/pin-g-r3.json), pinned by test.
B5_DERIVATION_PATH = "eval/reports/session-136/lanes/tbpin/run/b5-bars.json"
B5_DERIVATION_SHA256 = "c86fcd9ebc7739b60a753d1714593e509a26f193a662a21afed227a34c01b196"


class WriterRefused(RuntimeError):
    pass


def load_pin(path: Path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise WriterRefused(
            f"no pin record at {p}: K3 — nothing is stamped without the owner's G pin"
        )
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise WriterRefused(f"pin record {p} is not JSON: {e}") from e
    missing = [k for k in _PIN_FIELDS if k not in d]
    if missing:
        raise WriterRefused(f"pin record {p} lacks {missing}")
    return d


def _git_show(tag: str, rel: str) -> bytes:
    r = subprocess.run(
        ["git", "-C", str(REPO), "show", f"refs/tags/{tag}:{rel}"], capture_output=True, check=False
    )
    if r.returncode != 0:
        raise WriterRefused(f"tag {tag!r} does not carry {rel} (git show rc {r.returncode})")
    return r.stdout


def _check_pin(
    pin: Mapping[str, Any], prereg_file: Path | None, tag_reader: Callable[[str, str], bytes]
) -> str:
    if pin["pin"] != PIN_KIND:
        raise WriterRefused(f"pin kind {pin['pin']!r} != {PIN_KIND!r}")
    if not str(pin["ruling"]).strip():
        raise WriterRefused("pin record names no owner ruling")
    if pin["policy_id"] != "G":
        raise WriterRefused(
            f"pin names policy {pin['policy_id']!r}; the W1 T1 instrument is policy G"
        )
    pol = rs.policy_g()
    if pin["policy_sha"] != pol.sha256:
        raise WriterRefused(
            f"pin policy sha {pin['policy_sha'][:16]} != running policy.toml {pol.sha256[:16]}"
        )
    running_bands = pol.attribute_band.pinned and pol.entity_band.pinned
    if bool(pin["bands_pinned"]) is not running_bands or not isinstance(pin["bands_pinned"], bool):
        raise WriterRefused(
            f"pin bands_pinned {pin['bands_pinned']!r} != running policy G bands state {running_bands}"
        )
    bars = pin["bars_f1_lower"]
    if not isinstance(bars, dict) or not bars:
        raise WriterRefused("pin record carries no bars_f1_lower (the R-109-30 bar per language)")
    for lang, b in bars.items():
        if (
            isinstance(b, bool)
            or not isinstance(b, int | float)
            or not math.isfinite(b)
            or not 0 < b < 1
        ):
            raise WriterRefused(f"pin bar for {lang!r} is not a number in (0, 1): {b!r}")
    _check_ruling(pin)
    _check_bars_against_derivation(pin)
    rel = str(pin["prereg_path"])
    if rel != PREREG_R3_PATH or pin["prereg_tag"] != PREREG_R3_TAG:
        raise WriterRefused(
            f"pin names PREREG {rel!r} at tag {pin['prereg_tag']!r}; the T1 stamp cites only revision r3 "
            f"({PREREG_R3_PATH} at {PREREG_R3_TAG})"
        )
    f = Path(prereg_file) if prereg_file is not None else REPO / rel
    here = hashlib.sha256(f.read_bytes()).hexdigest()
    at_tag = hashlib.sha256(tag_reader(str(pin["prereg_tag"]), rel)).hexdigest()
    if here != at_tag:
        raise WriterRefused(
            f"PREREG bytes in the checkout ({here[:16]}) differ from the tag's ({at_tag[:16]})"
        )
    if pin["prereg_sha256"] != here:
        raise WriterRefused(
            f"pin prereg_sha256 {pin['prereg_sha256'][:16]} != the PREREG bytes {here[:16]}"
        )
    return here


def _check_ruling(pin: Mapping[str, Any]) -> None:
    """Hardening (d): the pin's ruling id is a ruling OF RECORD — its session's rulings file
    (eval/reports/session-<N>/owner-rulings.txt, derived from the id, and equal to the pin's ruling_source) carries a line
    that STARTS with the pin's ruling_text_key, and that key starts with the id."""
    ruling = pin["ruling"]
    m = _RULING_RE.fullmatch(ruling) if isinstance(ruling, str) else None
    if m is None:
        raise WriterRefused(f"pin ruling {ruling!r} is not exactly a ruling id R-<session>-<n>")
    want_src = f"eval/reports/session-{m.group(1)}/owner-rulings.txt"
    if pin["ruling_source"] != want_src:
        raise WriterRefused(
            f"pin ruling_source {pin['ruling_source']!r} is not ruling {ruling}'s rulings file {want_src}"
        )
    key = str(pin["ruling_text_key"])
    if not (key == ruling or key.startswith(ruling + " ") or key.startswith(ruling + "(")):
        raise WriterRefused(f"pin ruling_text_key does not start with the ruling id {ruling}")
    src = REPO / want_src
    if not src.is_file():
        raise WriterRefused(f"ruling {ruling}: no rulings file {want_src}")
    # the id must END where the key's id ends: "R-136-4" never matches an "R-136-40 ..." line (fold F1 T4b)
    cut = len(ruling)
    if not any(
        line.startswith(key) and line[cut : cut + 1] in ("", " ", "(")
        for line in src.read_text(encoding="utf-8").splitlines()
    ):
        raise WriterRefused(
            f"ruling {ruling}: {want_src} carries no line starting with the pin's ruling_text_key"
        )


def _check_bars_against_derivation(pin: Mapping[str, Any]) -> None:
    """Hardening (b) + (c): the bars are checked against the B5 derivation OF RECORD — the writer's constant
    B5_DERIVATION_PATH at B5_DERIVATION_SHA256, which the pin's ``bars_derivation`` must name exactly (a pin never chooses
    the file its own bars are checked against: fold F1 of REVIEW-r1). The pin carries a bar for EVERY gold language of the
    derivation and for no other, and no bar sits below that language's known-worse midpoint (the ``midpoint`` key, each a
    finite number in (0, 1))."""
    bd = pin["bars_derivation"]
    if (
        not isinstance(bd, dict)
        or not isinstance(bd.get("path"), str)
        or not isinstance(bd.get("sha256"), str)
    ):
        raise WriterRefused("pin bars_derivation must be {path, sha256, ...}")
    rel = Path(bd["path"])
    if rel.is_absolute() or ".." in rel.parts:
        raise WriterRefused(f"bars_derivation path {bd['path']!r} leaves the repository")
    if bd["path"] != B5_DERIVATION_PATH or bd["sha256"] != B5_DERIVATION_SHA256:
        raise WriterRefused(
            f"bars_derivation {bd['path']} at {bd['sha256'][:16]} is not the B5 derivation of record "
            f"({B5_DERIVATION_PATH} at {B5_DERIVATION_SHA256[:16]})"
        )
    f = REPO / B5_DERIVATION_PATH
    if not f.is_file():
        raise WriterRefused(f"bars_derivation {B5_DERIVATION_PATH} does not exist")
    raw = f.read_bytes()
    got = hashlib.sha256(raw).hexdigest()
    if got != B5_DERIVATION_SHA256:
        raise WriterRefused(
            f"bars_derivation {B5_DERIVATION_PATH} sha256 {got[:16]} != the writer's constant "
            f"{B5_DERIVATION_SHA256[:16]}"
        )
    deriv = json.loads(raw.decode("utf-8"))
    if deriv.get("pin_ruling") != pin["ruling"]:
        raise WriterRefused(
            f"bars_derivation pin_ruling {deriv.get('pin_ruling')!r} != the pin's ruling {pin['ruling']!r}"
        )
    mids = deriv.get("midpoint")
    if not isinstance(mids, dict) or not mids:
        raise WriterRefused(
            f"bars_derivation {B5_DERIVATION_PATH} carries no per-language midpoint"
        )
    for lang, mid in sorted(mids.items()):
        if isinstance(mid, bool) or not isinstance(mid, int | float) or not 0 < mid < 1:
            raise WriterRefused(
                f"bars_derivation midpoint for {lang!r} is not a finite number in (0, 1): {mid!r}"
            )
    bars = pin["bars_f1_lower"]
    gold = set(mids)
    if set(bars) != gold:
        raise WriterRefused(
            f"pin bars cover {sorted(bars)}; every gold language {sorted(gold)} needs a bar and no other "
            "language may carry one"
        )
    for lang in sorted(gold):
        if float(bars[lang]) < float(mids[lang]):
            raise WriterRefused(
                f"pin bar for {lang!r} {bars[lang]} is below that language's known-worse midpoint {mids[lang]}"
            )


def _check_module_pin(pin: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, str]:
    """MAJOR-1: the instrument identity — every file the PREREG's module pin names, at the checkout AND in the report."""
    mp = pin["module_pin"]
    if (
        not isinstance(mp, dict)
        or not isinstance(mp.get("path"), str)
        or not isinstance(mp.get("sha256"), str)
    ):
        raise WriterRefused("pin record module_pin must be {path, sha256}")
    f = REPO / mp["path"]
    if not f.is_file():
        raise WriterRefused(f"module pin {mp['path']} does not exist")
    got = hashlib.sha256(f.read_bytes()).hexdigest()
    if got != mp["sha256"]:
        raise WriterRefused(
            f"module pin {mp['path']} sha256 {got[:16]} != the pin record's {mp['sha256'][:16]}"
        )
    try:
        files = pins.check_module_pin(f, root=REPO)
    except calib.CalibError as e:
        raise WriterRefused(f"module pin at the running checkout: {e}") from e
    rmp = report.get("module_pin") or {}
    if rmp.get("path") != mp["path"] or rmp.get("sha256") != mp["sha256"]:
        raise WriterRefused("report module_pin != the pin record's module_pin")
    ms = report.get("module_sha") or {}
    for rel, want in sorted(files.items()):
        if ms.get(rel) != want:
            raise WriterRefused(
                f"report module_sha[{rel}] {str(ms.get(rel))[:16]} != pinned {want[:16]}"
            )
    lex = files.get("src/km/claims/data/fact_match/qualifiers.toml")
    if lex is not None and report.get("lexicon_sha256") != lex:
        raise WriterRefused("report lexicon_sha256 != the pinned qualifiers.toml sha256")
    return files


def would_write_rows(
    report: Mapping[str, Any],
    pin: Mapping[str, Any],
    *,
    prereg_file: Path | None = None,
    tag_reader: Callable[[str, str], bytes] = _git_show,
) -> list[dict]:
    """The extraction T1 rows the governing write WOULD carry (K1-K3), one per source_type x language cell with a bar."""
    prereg_sha = _check_pin(pin, prereg_file, tag_reader)
    if report.get("scorer") != rs.SCORER_ID:
        raise WriterRefused(
            f"report scorer {report.get('scorer')!r} is not the W1 re-scorer {rs.SCORER_ID!r}"
        )
    rp = report.get("policy") or {}
    if rp.get("sha256") != pin["policy_sha"]:
        raise WriterRefused("report policy sha != the pinned policy sha")
    if rp.get("bands_pinned") is not pin["bands_pinned"]:
        raise WriterRefused("report bands state != the pinned bands state")
    _check_module_pin(pin, report)
    ev = {
        EVIDENCE_KEY: prereg_sha,
        "matcher_policy_sha": pin["policy_sha"],
        "matcher_lexicon_sha": report["lexicon_sha256"],
        "matcher_embedder_root": report.get("embedder_root"),
        "predictions_sha": report["inputs"]["predictions_sha256"],
        "matcher_tag": pin["prereg_tag"],
        "matcher_scorer": rs.SCORER_ID,
        "matcher_pin_ruling": pin["ruling"],
        "matcher_module_pin_sha": pin["module_pin"]["sha256"],
    }
    bars = pin["bars_f1_lower"]
    rows: list[dict] = []
    for key, m in sorted(report["mean_over_reps"].items()):
        if key.startswith("_"):
            continue
        st, lang = key.split("/", 1)
        if lang not in bars:
            continue
        thr = float(bars[lang])
        rows.append(
            {
                "source_type": st,
                "language": lang,
                "stage": "extraction",
                "metric": "f1",
                "measured": m["f1_lower"],
                "threshold": thr,
                "passing": m["f1_lower"] >= thr,
                "trust": Trust.T1.value,
                "evidence": dict(ev),
            }
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--pin", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.out.exists():
            raise WriterRefused(f"{a.out} exists (never overwrites)")
        report = json.loads(a.report.read_text(encoding="utf-8"))
        pin = load_pin(a.pin)
        rows = would_write_rows(report, pin)
    except WriterRefused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    no_bar = sorted(
        k
        for k in report["mean_over_reps"]
        if not k.startswith("_") and k.split("/", 1)[1] not in pin["bars_f1_lower"]
    )
    out = {
        "status": "REPORT-ONLY would-write rows — NOT written to km.strata_gates (OI-686 T1 write = post-W9, PW1; K5)",
        "report_only": True,
        "written_to_km": False,
        "report_sha256": hashlib.sha256(a.report.read_bytes()).hexdigest(),
        "pin_sha256": hashlib.sha256(a.pin.read_bytes()).hexdigest(),
        "rows": rows,
        "no_bar_cells": no_bar,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(
        json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"T1-W1-WRITER rows {len(rows)} no_bar_cells {len(no_bar)} written_to_km False")
    return 0


if __name__ == "__main__":
    sys.exit(main())
