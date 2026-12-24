"""OI-868 P-OCR-FA on route-like pages: the runner of PREREG FA-ING-OCR-KMOCR-r2.2 (the sibling of fa_ing_probe_pack).

``eval/packs/model-validator/fa-scope-ing-r2/PREREG.md`` (r2.2) reads ``km-ocr`` and ``km-ocr-dots`` on 24 authored
route-like Persian pages and their 24 English twins (``pages-r2.jsonl``, the 48 pinned renders), twice (runs A and B),
and judges each alias by the r2.1 rule on the POOLED pair. This module is a SIBLING of the frozen runner
``eval/tools/fa_ing_probe_pack.py``: it imports it (the live preamble ``start``, ``run``, ``CheckpointLog``,
``CallBudget``, ``ocr_text_dots``, ``fold_for_score``) and never edits it (the frozen legs' self-test stays
byte-identical).

What it owns (PREREG section 14):
  * the r2.1 scorer MOVED BYTE-FOR-BYTE from the run root's ``tools/proof_r21.py`` (sha256 22d1c85e...; ``r2_fold``
    from ``tools/proof_r2.py`` af59d0a2...): ``r2_fold``, ``r21_fold``, ``masked_ref``, ``kept_text``,
    ``score_page_r21``, ``pooled_cer``, ``verdict_r21`` and their constants, between the ``fmt: off`` markers below;
    the names they read as ``P.*`` are bound by :class:`_P` to the repo's own code (the source-hash pins live in
    ``tests/unit/eval_tools/test_fa_ocr_route.py``);
  * ``route``: the live ``ocr-route`` leg for both aliases. EN-first unit order in two fan-out phases (EN, then
    Persian); production's post-processing; the per-run call ceiling of 48 (a rehearsal: 1); the run-A EN control gate
    on ``km-ocr`` (a spend guard: median EN CER <= 0.0173 and <= 2 of 24 bad, else no Persian call); the dots-first
    STAGING (a ``km-ocr`` run that would read a Persian page refuses without a dots pair that is SERVED-ADEQUATELY with
    the Picture floor met and a passing section 8.5 result; below the floor the refusal names the OWNER, L2);
    the image sha256 pins; the stamped request shape; the rehearsal's mechanics record (R0 / R0-dots, BG.15; the
    frozen ``CHECKABLE_MAX_CER`` is not used); per-read counts (joined-ZWNJ edits, the longest bridged deletion run,
    picture-label lines, decimal-separator edits, the counted encodings of PREREG 7.2, letter-order route and reason);
  * ``twin-r21``: the pooled verdict of record, refused across a re-serve or any differing compared field; the bad
    reads by class with displacement-flagged reads inside ``cer`` counted (L8); the bad-page count with its exact
    one-sided 95 % upper bound; for dots the Picture floor and the edit tabulation (L3); for km-ocr the CANON REPLAY
    through ``km.ingest.ocr.picture_reroute_selection`` itself, the levers read from km.toml at the read (EVAL.28).
The section 8.5 proof on real exemplars is ``eval/tools/fa_ocr_route_proof.py`` (its pinned counts are here).

``route --resume`` (MAJOR-1 of the code review, D-1725): the run's FIRST header (every field the twin compares and the
first ``identity_start``) is written once to ``<out>/head-first.json`` before any call; a resume is refused unless those
fields are equal, carries the first ``identity_start`` forward, and a moved identity field since the first invocation
VOIDS the run before any further call. ``--rescore`` (with ``--resume``) is the registered "re-scored at zero cost; the run
resumes" step of a reviewed scorer repair: every stored answer is re-scored by the current scorer (refused once this run
holds a km-ocr Persian read, PREREG section 13); every record carries the scorer sha256 it was scored with, and the twin
refuses a record scored by another scorer. An identity VOID is PERSISTENT (MAJOR-1R, D-1728): it is written once to
``<out>/void.json`` and, while that file exists, every later ``route`` on the dir is refused before any identity read or
call and ``twin-r21`` refuses to pool it; head-first.json's sha256 is stamped into every answer row, and a resume whose
head-first.json does not match the stamp (or cannot be read) is refused (L-10).

No model call happens outside ``route``; ``twin-r21`` and every helper are zero-cost. Text (answers) is written only to
``<out>/local-only/raw.jsonl`` (LANE.09); ``scored.json`` and the twin record carry counts and ids only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import statistics
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:  # pragma: no cover - import bootstrap
        sys.path.insert(0, str(_p))

import fa_ing_probe_pack as fip  # noqa: E402
import rapidfuzz  # noqa: E402
from rapidfuzz import fuzz  # noqa: E402
from rapidfuzz.distance import Levenshtein  # noqa: E402

from km.common.jsonl import read_jsonl  # noqa: E402
from km.evalx.ocr_normalize import normalize_ocr_markdown  # noqa: E402
from km.ingest.ocr import alnum_count, apply_no_text_sentinel  # noqa: E402

#: The name the moved ``r2_fold`` reads: in ``tools/proof_r2.py`` ``fpp`` IS ``fa_ing_probe_pack``.
fpp = fip

PREREG_ID = "FA-ING-OCR-KMOCR-r2.2"
PACK_DIR = REPO_ROOT / "eval" / "packs" / "model-validator" / "fa-scope-ing-r2"
PAGES_PATH = PACK_DIR / "pages-r2.jsonl"
PAGES_SHA256 = "d26dea5229bac66b05a038d4ac2e80c389ee1fdbbf7746bfbd07e8637a2637ef"
IMAGE_PINS_PATH = PACK_DIR / "render-image-sha256.txt"
IMAGE_PINS_SHA256 = "9fd315735c1ce2e5ddb580a83576f3e2743793340ad1012e45a198127f8e064a"
RAPIDFUZZ_PIN = "3.14.5"
#: km.toml ``[ocr].near_blank_min_alnum`` the moved scorer was proven at (C1 / C3 / the cells); read at the read and
#: refused when different (the evidence would not describe production).
NEAR_BLANK_PIN = 10
#: The stamped km-ocr request (PREREG section 6; section 13 names another shape as invalidating).
KMOCR_STAMP: dict[str, Any] = {
    "prompt_sha256": "de20440a74e99eb88f91719702f300fafbfef56993c095807d599ca30f2c896f",
    "max_tokens": 4096,
    "temperature": 0.1,
}
ROUTE_ALIASES = ("km-ocr", "km-ocr-dots")
DOTS_ALIAS = "km-ocr-dots"
KMOCR_ALIAS = "km-ocr"
RUNS = ("A", "B", "rehearsal")
RUN_CEILING = 48
PICTURE_FLOOR = 20
EN_GATE_MAX_MEDIAN = 0.0173
EN_GATE_MAX_BAD = 2
VERDICT_RECORDED = "RUN-RECORDED (one run is never a verdict; twin-r21 pools A and B)"
VERDICT_REHEARSAL = "REHEARSAL (never a reading)"
VERDICT_STOP_EN_GATE = "STOPPED-EN-GATE (no Persian call)"
VERDICT_NOT_POOLED = "NOT POOLED"
HEAD_FIRST = "head-first.json"
HEAD_RESCORED = "head-rescored.json"
VOID_FILE = "void.json"

#: Section 8.5 (L1, D-1705), pinned: the real-exemplar cells, their draw counts and seeds. A miss is never re-run with
#: more draws (no draw-count flag exists; the seeds are fixed, so a re-run reproduces the same bytes).
REAL_PROOF_CELLS: dict[str, dict[str, Any]] = {
    "real_known_better": {
        "e_fa": 0.010,
        "p_fa": 0.03,
        "e_en": 0.005,
        "p_en": 0.01,
        "want": "SERVED-ADEQUATELY",
    },
    "real_worse_pages": {
        "e_fa": 0.010,
        "p_fa": 0.25,
        "e_en": 0.005,
        "p_en": 0.01,
        "want": "NOT-ADEQUATE",
    },
    "real_worse_chars": {
        "e_fa": 0.060,
        "p_fa": 0.03,
        "e_en": 0.005,
        "p_en": 0.01,
        "want": "NOT-ADEQUATE",
    },
    "real_omission": {
        "e_fa": 0.010,
        "p_fa": 0.25,
        "e_en": 0.005,
        "p_en": 0.01,
        "mode_override": "bd:0.5:rand",
        "want": "NOT-ADEQUATE",
    },
}
REAL_PROOF_PAIRS = {"shared": 16000, "independent": 4000}
REAL_PROOF_SIGMA = 0.7
REAL_PROOF_SEED_PREFIX = "oi868-r22-real|"
REAL_PROOF_CHUNK = 250
REAL_PROOF_MIN_LO95 = 0.95


class _P:
    """The names the moved scorer reads as ``P.*`` (``tools/proof_r2.py``'s), bound to the repo's own code."""

    OK, NOT, INCOMPLETE, NO_CONTROL = (
        "SERVED-ADEQUATELY",
        "NOT-ADEQUATE",
        "INCOMPLETE",
        "CONTROL-INVALID",
    )
    NEAR_BLANK_MIN_ALNUM = NEAR_BLANK_PIN
    normalize_ocr_markdown = staticmethod(normalize_ocr_markdown)
    apply_no_text_sentinel = staticmethod(apply_no_text_sentinel)
    alnum_count = staticmethod(alnum_count)

    @staticmethod
    def r2_fold(s: str) -> str:
        return r2_fold(s)


P = _P
RF_VERSION = rapidfuzz.__version__
ZW = "\u200c"


# fmt: off
# ---- MOVED BYTE-FOR-BYTE: begin (do not edit; tests/unit/eval_tools/test_fa_ocr_route.py pins every byte)
# from tools/proof_r2.py (run root /home/user/km-runs/s147/prereset/oi868, sha256 af59d0a2...):
def r2_fold(s: str) -> str:
    """The r2 scoring fold: the frozen fold_for_score, after ONE registered addition (C1): a colon (U+003A) is a space
    on both sides, so a label / value line read as a GFM table row (the colon dropped) scores as the line itself."""
    return fpp.fold_for_score(s.replace(":", " "))


# from tools/proof_r21.py (same run root, sha256 22d1c85e...), lines 44-194:
OK, NOT, NO_CONTROL, INCOMPLETE = P.OK, P.NOT, P.NO_CONTROL, P.INCOMPLETE

# ------------------------------------------------------------------------------------------------ the r2.1 rule
N_PAGES = 24
BAD_PAGE_CER = 0.15
MAX_POOLED_CER = 0.0519
DEFICIT_BAR = 0.028                  # F3 (M2), REVIEW ruling (a)
EN_CONTROL_MAX_MEDIAN = 0.0173
MAX_MEDIUM_DEFICIT = 0.10
MAX_BAD_READS = 4                    # 2 per run of 24, pooled 4 of 48
MAX_EN_BAD_READS = 4                 # m2: more is a control failure
OMISSION_RUN = 40                    # F1 (M1), REVIEW ruling (b)

# ------------------------------------------------------------------------------------------------ the r2.1 fold
_PUNCT = str.maketrans({",": " ", ";": " ", "?": " ", "،": " ", "؛": " ", "؟": " "})
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_ESC = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|<>~])")


def r21_fold(s: str) -> str:
    """The r2 fold (frozen fold_for_score after the colon rule) after the F2 punctuation rule and the m8 markup rule."""
    s = _ESC.sub(r"\1", _BR.sub("\n", s))
    return P.r2_fold(s.translate(_PUNCT))


_MASK: dict[str, tuple[str, frozenset]] = {}


def masked_ref(ref: str) -> tuple[str, frozenset]:
    """F2 (i), ported verbatim: the folded reference built piecewise at its ZWNJ, with the positions of the spaces that
    stand for one; if the piecewise fold differs from the whole fold, nothing is hidden on that page."""
    if ref not in _MASK:
        parts = ref.split(ZW)
        f = [r21_fold(x) for x in parts]
        out = f[0]
        mask = set()
        for x in f[1:]:
            mask.add(len(out))
            out += " " + x
        if out != r21_fold(ref):
            out, mask = r21_fold(ref), set()
        _MASK[ref] = (out, frozenset(mask))
    return _MASK[ref]


def kept_text(raw: str) -> tuple[str, str, bool]:
    """What production keeps of a km-ocr answer: normalize, the [NO_TEXT] classifier, the near-blank floor."""
    md = P.normalize_ocr_markdown(raw or "")
    md, sentinel = P.apply_no_text_sentinel(md)
    near_blank = bool(md) and sentinel is None and P.alnum_count(md) < P.NEAR_BLANK_MIN_ALNUM
    text = "" if (sentinel == "abstained" or near_blank) else md
    return text, sentinel or "none", near_blank


def score_page_r21(ref: str, raw: str, finish: str = "stop", stop: str | None = None) -> dict:
    """The r2.1 page score: the reviewer's score_page2 (ported verbatim: one alignment gives the CER with joined ZWNJ
    hidden, the joined count and the bridged deletion run) plus the omission class and the opcode-distance check."""
    text, sentinel, near_blank = kept_text(raw)
    fr, mask = masked_ref(ref)
    hyp = r21_fold(text)
    ops = Levenshtein.opcodes(fr, hyp)
    dist = 0
    raw_dist = 0
    join = 0
    best_b = cur_b = 0
    best_span = (0, 0)
    cur_start = None
    for op in ops:
        n = op.src_end - op.src_start
        if op.tag == "delete":
            j = sum(1 for i in range(op.src_start, op.src_end) if i in mask) if mask else 0
            join += j
            dist += n - j
            raw_dist += n
            if n - j > 0:
                if cur_b == 0:
                    cur_start = op.src_start
                cur_b += n
                if cur_b > best_b:
                    best_b = cur_b
                    best_span = (cur_start if cur_start is not None else op.src_start, op.src_end)
        elif op.tag == "equal":
            if n > 2:
                cur_b = 0
                cur_start = None
        elif op.tag == "replace":
            dist += max(n, op.dest_end - op.dest_start)
            raw_dist += max(n, op.dest_end - op.dest_start)
        elif op.tag == "insert":
            dist += op.dest_end - op.dest_start
            raw_dist += op.dest_end - op.dest_start
    lev = Levenshtein.distance(fr, hyp)
    if raw_dist != lev:
        raise AssertionError(f"opcode distance {raw_dist} != Levenshtein.distance {lev} (rapidfuzz {RF_VERSION})")
    cer = dist / len(fr)
    bad_finish = finish == "length" or "repetition" in str(stop or "") or finish == "repetition"
    omission = best_b >= OMISSION_RUN
    om_kind = "none"
    if omission:
        seg = fr[best_span[0]:best_span[1]]
        om_kind = "displacement" if (len(seg) >= OMISSION_RUN and fuzz.partial_ratio(seg, hyp) >= 90) else "omission"
    if sentinel == "abstained":
        cls = "abstained"
    elif near_blank:
        cls = "near_blank"
    elif bad_finish:
        cls = "runaway"
    elif cer > BAD_PAGE_CER:
        cls = "cer"
    elif omission:
        cls = om_kind
    else:
        cls = "good"
    return {"cer": cer, "dist": dist, "ref_len": len(fr), "bad": cls != "good", "bad_class": cls,
            "sentinel": sentinel, "near_blank": near_blank, "bad_finish": bad_finish, "maxdel_b": best_b,
            "zwnj_join": join, "omission_kind": om_kind}


def pooled_cer(reads: list[dict]) -> float:
    tot = sum(r["ref_len"] for r in reads)
    return sum(min(r["dist"], BAD_PAGE_CER * r["ref_len"]) for r in reads) / tot if tot else 1.0


def verdict_r21(a: list[dict], b: list[dict], bar: float = DEFICIT_BAR, twin_excl: bool = True) -> tuple[str, dict]:
    """The pooled pair. m2: a Persian bad read counts only when its English twin (same page, same run) is not bad."""
    rows = [dict(r, run="A") for r in a] + [dict(r, run="B") for r in b]
    fa = [r for r in rows if r["lang"] == "fa"]
    en = [r for r in rows if r["lang"] == "en"]
    if len(fa) != 2 * N_PAGES or len(en) != 2 * N_PAGES:
        return INCOMPLETE, {"complete": False}
    en_bad = {(r["run"], r["page"]) for r in en if r["bad"]}
    fbad = sum(1 for r in fa if r["bad"] and (not twin_excl or (r["run"], r["page"]) not in en_bad))
    ebad = len(en_bad)
    fpool, epool = pooled_cer(fa), pooled_cer(en)
    emed = statistics.median(r["cer"] for r in en)
    fmm = statistics.median(r["cer"] for r in fa if r["tier"] == "medium")
    emm = statistics.median(r["cer"] for r in en if r["tier"] == "medium")
    n = {"fa_pooled_cer": fpool, "en_pooled_cer": epool, "en_median": emed, "fa_bad_reads": fbad,
         "fa_bad_reads_all": sum(r["bad"] for r in fa), "en_bad_reads": ebad, "medium_deficit": fmm - emm,
         "deficit": fpool - epool}
    if emed > EN_CONTROL_MAX_MEDIAN + 1e-12 or (twin_excl and ebad > MAX_EN_BAD_READS):
        n["control"] = "en_median" if emed > EN_CONTROL_MAX_MEDIAN + 1e-12 else "en_bad_reads"
        return NO_CONTROL, n
    clauses = {
        "fa_pooled_cer": fpool <= MAX_POOLED_CER + 1e-12,
        "fa_vs_en_twins": fpool - epool <= bar + 1e-12,
        "fa_bad_pages": fbad <= MAX_BAD_READS,
        "fa_medium_vs_en": fmm - emm <= MAX_MEDIUM_DEFICIT + 1e-12,
    }
    n["failing"] = [k for k, v in clauses.items() if not v]
    return (OK if all(clauses.values()) else NOT), n
# ---- MOVED BYTE-FOR-BYTE: end
# fmt: on


# ----------------------------------------------------------------------------------------------------- the pinned pack
def _sha_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_pages(path: Path | None = None) -> list[dict[str, Any]]:
    """The 24 pinned route-like pages (``pages-r2.jsonl``): refused unless the file's sha256 is the PREREG's pin."""
    path = path or PAGES_PATH
    got = _sha_bytes(path)
    if got != PAGES_SHA256:
        raise SystemExit(f"REFUSE: {path} sha256 {got} is not the PREREG pin {PAGES_SHA256}")
    pages = read_jsonl(path)
    if len(pages) != N_PAGES:
        raise SystemExit(f"REFUSE: {path} holds {len(pages)} pages, not {N_PAGES}")
    return pages


def load_image_pins(path: Path | None = None) -> dict[str, str]:
    """``render-image-sha256.txt``: ``<sha256>  ocr-<lang>/<page>.png`` per image, 48 lines; the file is pinned too."""
    path = path or IMAGE_PINS_PATH
    got = _sha_bytes(path)
    if got != IMAGE_PINS_SHA256:
        raise SystemExit(f"REFUSE: {path} sha256 {got} is not the PREREG pin {IMAGE_PINS_SHA256}")
    pins: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            sha, rel = line.split()
            pins[rel] = sha
    if len(pins) != 2 * N_PAGES:
        raise SystemExit(f"REFUSE: {path} pins {len(pins)} images, not {2 * N_PAGES}")
    return pins


def check_images(pages_dir: Path, pins: Mapping[str, str]) -> dict[str, str]:
    """Every pinned image exists under ``pages_dir`` with its pinned sha256 (PREREG sections 5 and 13), else REFUSE
    before any call."""
    for rel, sha in sorted(pins.items()):
        path = pages_dir / rel
        if not path.exists():
            raise SystemExit(f"REFUSE: missing render {path} (pack RENDER.md)")
        got = _sha_bytes(path)
        if got != sha:
            raise SystemExit(
                f"REFUSE: render {rel} sha256 {got} differs from its pin {sha} (PREREG section 13)"
            )
    return dict(sorted(pins.items()))


def route_units(pages: Sequence[Mapping[str, Any]], pages_dir: Path) -> list[dict[str, Any]]:
    """The leg's units in their one order: the 24 English twins first, then the 24 Persian pages (PREREG section 9)."""
    return [
        {
            "unit_id": f"route:{lang}:{p['page_id']}",
            "page": str(p["page_id"]),
            "lang": lang,
            "tier": str(p["tier"]),
            "path": str(pages_dir / f"ocr-{lang}" / f"{p['page_id']}.png"),
        }
        for lang in ("en", "fa")
        for p in pages
    ]


# ------------------------------------------------------------------------------------------- per-read counts (report)
_HEH_ZWNJ_YEH_END = re.compile("ه\u200cی(?=[\\s.,:;!?،؛؟]|$)")
_COMMENT_LINE = re.compile(r"^<!--.*-->$")
_IMG_LINE = re.compile(r"^<img\b[^>]*>$", re.IGNORECASE)
_PAREN_LINE = re.compile(r"^\((?P<inner>[^()]{1,60})\)$")


def encoding_counts(text: str) -> dict[str, int]:
    """Counts only (PREREG 7.2, L3): the encodings a perfect transcript may use that the scorer COUNTS, and the
    registered ones it folds, on the RAW kept text of one read. Never text."""
    return {
        "u066b_decimal": text.count("٫"),
        "u066c_thousands": text.count("٬"),
        "u06c0_heh_yeh": text.count("ۀ"),
        "heh_hamza": text.count("ه\u0654"),
        "heh_zwnj_yeh_word_end": len(_HEH_ZWNJ_YEH_END.findall(text)),
        "u06d4_full_stop": text.count("۔"),
        "en_dash": text.count("–"),
        "u2215_division_slash": text.count("∕"),
        "zwnj": text.count(ZW),
        "ascii_comma_semicolon_qmark": sum(text.count(c) for c in ",;?"),
        "persian_comma_semicolon_qmark": sum(text.count(c) for c in "،؛؟"),
        "br_tags": len(re.findall(r"<br\s*/?>", text, re.IGNORECASE)),
        "md_escapes": len(re.findall(r"\\[\\`*_{}\[\]()#+\-.!|<>~]", text)),
    }


def encoding_edits(ref: str, text: str) -> dict[str, int]:
    """Counts only (L3): the alignment edits of one read that fall on the counted encodings — reference U+066B /
    U+066C positions replaced or deleted, and a space INSERTED where the reference joins (a ZWNJ or a space the engine
    put before an attached suffix). The alignment is the moved scorer's own (``masked_ref`` + ``r21_fold`` of the kept
    text, ``Levenshtein.opcodes``)."""
    fr, _mask = masked_ref(ref)
    hyp = r21_fold(kept_text(text)[0])
    out = {"u066b_edits": 0, "u066c_edits": 0, "inserted_space": 0}
    for op in Levenshtein.opcodes(fr, hyp):
        if op.tag in ("delete", "replace"):
            span = fr[op.src_start : op.src_end]
            out["u066b_edits"] += span.count("٫")
            out["u066c_edits"] += span.count("٬")
        if op.tag == "insert" and hyp[op.dest_start : op.dest_end] == " ":
            out["inserted_space"] += 1
    return out


def picture_label_lines(text: str, ref: str) -> int:
    """Report-only (PREREG 9: class picture_label): lines of the kept text that are an HTML comment or an ``<img>``
    tag, or a parenthesised or one-to-three-word line whose folded form does not occur in the folded reference (a word
    the page does carry, e.g. "signature" in a page's prose, is therefore not counted as a label)."""
    fref = r21_fold(ref)
    n = 0
    for raw_line in kept_text(text)[0].splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _COMMENT_LINE.match(line) or _IMG_LINE.match(line):
            n += 1
            continue
        folded = r21_fold(line).strip()
        if folded and (_PAREN_LINE.match(line) or len(folded.split()) <= 3) and folded not in fref:
            n += 1
    return n


def score_route_read(
    page: Mapping[str, Any],
    lang: str,
    alias: str,
    raw: str,
    finish: str | None,
    stop: str | None,
    active: frozenset[str] | None = None,
) -> dict[str, Any]:
    """One read through production's post-processing and the moved r2.1 scorer, plus its report-only counts.

    km-ocr: the raw answer is scored (``kept_text`` inside the scorer applies normalize, the [NO_TEXT] classifier and
    the near-blank floor). dots: production's dots path first (``fip.ocr_text_dots``: fence strip, ``json.loads``,
    ``dots_json_to_markdown``) then ``normalize_ocr_markdown`` (the Picture reroute's kept record); an unreadable
    layout is bad, class ``layout``. Counts and ids only."""
    from km.ingest.ocr import letter_order_reading

    ref = str(page["reference_" + lang])
    layout_ok: bool | None = None
    picture: bool | None = None
    text = raw
    if alias == DOTS_ALIAS:
        text, layout_ok, picture = fip.ocr_text_dots(raw)
        text = normalize_ocr_markdown(text)
    sc = score_page_r21(ref, text, finish or "stop", stop)
    if alias == DOTS_ALIAS and not layout_ok:
        sc["bad"], sc["bad_class"] = True, "layout"
    kept = kept_text(text)[0]
    rec: dict[str, Any] = {
        **sc,
        "page": str(page["page_id"]),
        "lang": lang,
        "tier": str(page["tier"]),
        "layout_ok": layout_ok,
        "picture_flag": picture,
        "picture_label_lines": picture_label_lines(text, ref),
        "encodings": encoding_counts(kept),
        "encoding_edits": encoding_edits(ref, text),
        "token_recall": fip.token_recall(ref, kept),
        "orthography": fip.orthography_counts(raw),
    }
    if alias == KMOCR_ALIAS and lang == "fa" and active is not None:
        reading = letter_order_reading(
            raw, active
        )  # the raw answer, as PREREG section 6 registers (L-5)
        rec["letter_order"] = {
            "route": bool(reading and reading[2].route),
            "reason": reading[2].reason if reading else "none",
        }
    return rec


#: The per-read fields kept in scored.json (counts and ids; never text).
RECORD_FIELDS = (
    "unit_id",
    "page",
    "lang",
    "tier",
    "cer",
    "dist",
    "ref_len",
    "bad",
    "bad_class",
    "maxdel_b",
    "zwnj_join",
    "omission_kind",
    "sentinel",
    "near_blank",
    "bad_finish",
    "layout_ok",
    "picture_flag",
    "picture_label_lines",
    "encodings",
    "encoding_edits",
    "token_recall",
    "orthography",
    "letter_order",
    "finish_reason",
    "stop_reason",
    "ocr_conf",
    "think_block",
    "completion_tokens",
    "completion_tokens_source",
    "scorer_sha256",
    "head_first_sha256",
)


def records(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        ({k: r.get(k) for k in RECORD_FIELDS if k in r} for r in rows),
        key=lambda r: str(r["unit_id"]),
    )


# --------------------------------------------------------------------------------------------- run-level figures
def en_gate(en_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The run-A EN control gate (a SPEND GUARD, PREREG section 9 step 4; m5): median EN CER <= 0.0173 and at most 2 of
    24 bad EN reads; the pooled clause of 7.1 decides the verdict."""
    complete = len(en_rows) == N_PAGES
    med = statistics.median(float(r["cer"]) for r in en_rows) if en_rows else None
    bad = sum(1 for r in en_rows if r["bad"])
    held = (
        complete
        and med is not None
        and med <= EN_GATE_MAX_MEDIAN + 1e-12
        and bad <= EN_GATE_MAX_BAD
    )
    return {"complete": complete, "en_median": med, "en_bad": bad, "held": held}


def run_alone(recs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Report-only: ONE run under the per-run reading of the same bars (attributed Persian bad reads <= 2, EN bad
    reads <= 2 as the control, pooled CER, deficit 0.028, medium deficit). Never the verdict (ruling (c))."""
    fa = [r for r in recs if r["lang"] == "fa"]
    en = [r for r in recs if r["lang"] == "en"]
    if len(fa) != N_PAGES or len(en) != N_PAGES:
        return {"verdict": INCOMPLETE}
    en_bad = {r["page"] for r in en if r["bad"]}
    fbad = sum(1 for r in fa if r["bad"] and r["page"] not in en_bad)
    fpool, epool = pooled_cer(list(fa)), pooled_cer(list(en))
    emed = statistics.median(float(r["cer"]) for r in en)
    fmm = statistics.median(float(r["cer"]) for r in fa if r["tier"] == "medium")
    emm = statistics.median(float(r["cer"]) for r in en if r["tier"] == "medium")
    n = {
        "fa_pooled_cer": fpool,
        "en_pooled_cer": epool,
        "en_median": emed,
        "fa_bad_reads": fbad,
        "en_bad_reads": len(en_bad),
        "medium_deficit": fmm - emm,
    }
    if emed > EN_CONTROL_MAX_MEDIAN + 1e-12 or len(en_bad) > 2:
        return {"verdict": NO_CONTROL, **n}
    ok = (
        fpool <= MAX_POOLED_CER + 1e-12
        and fpool - epool <= DEFICIT_BAR + 1e-12
        and fbad <= 2
        and fmm - emm <= MAX_MEDIUM_DEFICIT + 1e-12
    )
    return {"verdict": OK if ok else NOT, **n}


def cp_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """Exact (Clopper-Pearson) one-sided upper confidence bound for k failures of n (0 of 24 -> 0.1172)."""
    if k >= n:
        return 1.0

    def cdf(p: float) -> float:
        return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))

    lo, hi = k / n, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def class_counts(recs: Sequence[Mapping[str, Any]], lang: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in recs:
        if r["lang"] == lang and r["bad"]:
            out[str(r["bad_class"])] = out.get(str(r["bad_class"]), 0) + 1
    return dict(sorted(out.items()))


def displacement_inside_cer(recs: Sequence[Mapping[str, Any]], lang: str = "fa") -> int:
    """L8: reads classed ``cer`` whose alignment ALSO flags a displaced block (``omission_kind``): complete but
    reordered text, never to be read as lost text (reporting only)."""
    return sum(
        1
        for r in recs
        if r["lang"] == lang
        and r.get("bad_class") == "cer"
        and r.get("omission_kind") == "displacement"
    )


def picture_floor(
    rec_a: Sequence[Mapping[str, Any]], rec_b: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """PREREG section 9 step 2: a Persian page counts as flagged when dots reports a Picture element on it in BOTH
    runs; the floor is 20 of 24."""
    fa_a = {r["page"] for r in rec_a if r["lang"] == "fa" and r.get("picture_flag")}
    fa_b = {r["page"] for r in rec_b if r["lang"] == "fa" and r.get("picture_flag")}
    en_a = {r["page"] for r in rec_a if r["lang"] == "en" and r.get("picture_flag")}
    en_b = {r["page"] for r in rec_b if r["lang"] == "en" and r.get("picture_flag")}
    both = sorted(fa_a & fa_b)
    return {
        "fa_flagged_both": len(both),
        "fa_flagged_a": len(fa_a),
        "fa_flagged_b": len(fa_b),
        "en_flagged_both": len(en_a & en_b),
        "floor": PICTURE_FLOOR,
        "met": len(both) >= PICTURE_FLOOR,
        "fa_pages_flagged_both": both,
    }


def tabulate_edits(recs: Sequence[Mapping[str, Any]], lang: str = "fa") -> dict[str, int]:
    """L3: the reads' counted-encoding counts and edits summed by class (the dots read's table before any km-ocr
    Persian number), plus the registered folds' counts and the joined-ZWNJ and picture-label totals."""
    tot: dict[str, int] = {}
    for r in recs:
        if r["lang"] != lang:
            continue
        for key in ("encodings", "encoding_edits"):
            for k, v in (r.get(key) or {}).items():
                tot[k] = tot.get(k, 0) + int(v)
        tot["zwnj_join"] = tot.get("zwnj_join", 0) + int(r.get("zwnj_join") or 0)
        tot["picture_label_lines"] = tot.get("picture_label_lines", 0) + int(
            r.get("picture_label_lines") or 0
        )
    return dict(sorted(tot.items()))


# ------------------------------------------------------------------------------------------------------- staging
def _load_json(path: Path, what: str) -> dict[str, Any]:
    if not path.exists():
        raise SystemExit(f"REFUSE: {what} {path} does not exist")
    return json.loads(path.read_text(encoding="utf-8"))


def refuse_unpooled_dots_twin(twin: Mapping[str, Any], path: Path) -> None:
    """L-2: a dots twin that was NOT POOLED (or carries no Picture-floor reading) is a serve / instrument event: re-read
    the dots pair (PREREG section 4). It is refused as such BEFORE the floor test, never routed to the owner as "the pack
    does not represent the route"."""
    if twin.get("verdict") == VERDICT_NOT_POOLED or "picture_floor" not in twin:
        why = "; ".join(twin.get("refusal") or []) or "no Picture-floor reading in the record"
        raise SystemExit(
            f"REFUSE: the dots twin {path} is {twin.get('verdict')} ({why}): a serve or instrument event, not an "
            "owner finding; re-read the dots pair (PREREG section 4)"
        )


def require_run_a(run_a: str | None, staging: Mapping[str, Any] | None) -> dict[str, Any]:
    """L-3: km-ocr run B reads no unit before run A is complete and gated: run A's scored record must be km-ocr run A,
    RUN-RECORDED and complete, with its EN gate held, on the same staging (dots twin and 8.5 result)."""
    if not run_a:
        raise SystemExit(
            "REFUSE: km-ocr run B needs --run-a (run A complete, its EN gate held; PREREG section 9 step 4)"
        )
    if (Path(run_a) / VOID_FILE).exists():
        raise SystemExit(f"REFUSE: km-ocr run A {run_a} is VOID ({VOID_FILE}): no run B")
    a = _load_json(Path(run_a) / "scored.json", "--run-a scored.json")
    if a.get("alias") != KMOCR_ALIAS or a.get("run") != "A":
        raise SystemExit(f"REFUSE: --run-a {run_a} is not a km-ocr run A")
    if a.get("verdict") != VERDICT_RECORDED or not a.get("complete"):
        raise SystemExit(
            f"REFUSE: km-ocr run A reads {a.get('verdict')} (complete={a.get('complete')}): no run B"
        )
    if not (a.get("en_gate") or {}).get("held"):
        raise SystemExit("REFUSE: km-ocr run A's EN gate did not hold: no run B")
    sa = a.get("staging") or {}
    for key in ("dots_twin_sha256", "real_proof_sha256"):
        if sa.get(key) != (staging or {}).get(key):
            raise SystemExit(
                f"REFUSE: run A was staged on another {key.split('_sha')[0]} than this run B"
            )
    return {
        "run_a": str(Path(run_a).resolve()),
        "run_a_scored_sha256": _sha_bytes(Path(run_a) / "scored.json"),
    }


def require_staging(dots_twin: str | None, real_proof: str | None) -> dict[str, Any]:
    """The dots-first staging (PREREG section 9 steps 2-3): a km-ocr run that would read a Persian page needs the dots
    pair's twin record (SERVED-ADEQUATELY, the Picture floor met, this pack) and a passing section 8.5 result built
    on that very record (every pinned cell at its pinned draw count, lower bound >= 0.95; never a smoke run). Every
    shortfall REFUSES before any call; below the Picture floor the refusal names the OWNER (L2, D-1705)."""
    if not dots_twin or not real_proof:
        raise SystemExit(
            "REFUSE: a km-ocr run that reads a Persian page needs --dots-twin (the dots pair, SERVED-ADEQUATELY with "
            "the Picture floor met) and --real-proof (section 8.5 passed): the dots read comes first (PREREG s.9)"
        )
    tpath, ppath = Path(dots_twin).resolve(), Path(real_proof).resolve()
    twin = _load_json(tpath, "--dots-twin")
    if twin.get("alias") != DOTS_ALIAS or twin.get("prereg") != PREREG_ID:
        raise SystemExit(f"REFUSE: {tpath} is not a {DOTS_ALIAS} twin record of {PREREG_ID}")
    if twin.get("pack_r2_sha256") != PAGES_SHA256:
        raise SystemExit(f"REFUSE: {tpath} was read on another pack ({twin.get('pack_r2_sha256')})")
    refuse_unpooled_dots_twin(twin, tpath)
    floor = twin.get("picture_floor") or {}
    if not floor.get("met"):
        raise SystemExit(
            f"STOP-OWNER: the Picture floor is not met ({floor.get('fa_flagged_both')} of {N_PAGES} Persian pages "
            f"flagged in both dots runs; floor {PICTURE_FLOOR}): the pack does not represent the route. No km-ocr "
            "Persian call; this goes to the OWNER as a finding, and no re-scoped verdict may close OI-868 (L2, D-1705)"
        )
    if twin.get("verdict") != OK:
        raise SystemExit(
            f"REFUSE: the dots pair reads {twin.get('verdict')}, not {OK}: instrument suspect first (EVAL.17; PREREG "
            "section 9 step 2 dispositions); no km-ocr Persian call"
        )
    proof = _load_json(ppath, "--real-proof")
    if proof.get("smoke"):
        raise SystemExit(f"REFUSE: {ppath} is a smoke run, never a reading")
    if proof.get("dots_twin_sha256") != _sha_bytes(tpath):
        raise SystemExit(f"REFUSE: {ppath} was not built on {tpath} (dots_twin_sha256 differs)")
    cells = {(c["cell"], c["model"]): c for c in proof.get("cells") or []}
    want = {(c, m) for c in REAL_PROOF_CELLS for m in REAL_PROOF_PAIRS}
    if set(cells) != want:
        raise SystemExit(f"REFUSE: {ppath} cells {sorted(cells)} are not the pinned {sorted(want)}")
    for (c, m), row in sorted(cells.items()):
        if int(row["pairs"]) != REAL_PROOF_PAIRS[m]:
            raise SystemExit(
                f"REFUSE: {ppath} {c} {m} ran {row['pairs']} pairs, not the pinned {REAL_PROOF_PAIRS[m]}"
            )
        if float(row["lo95"]) < REAL_PROOF_MIN_LO95:
            raise SystemExit(
                f"REFUSE: section 8.5 cell {c} {m} lower bound {row['lo95']} < {REAL_PROOF_MIN_LO95}: an instrument "
                "finding before the Persian spend (section 8.6); never re-run with more draws"
            )
    if not proof.get("all_pass"):
        raise SystemExit(f"REFUSE: {ppath} does not record all_pass")
    return {
        "dots_twin": str(tpath),
        "dots_twin_sha256": _sha_bytes(tpath),
        "real_proof": str(ppath),
        "real_proof_sha256": _sha_bytes(ppath),
    }


# ------------------------------------------------------------------------------------------------------ the live leg
def _toml_ocr() -> tuple[dict[str, Any], dict[str, Any]]:
    from km.common.config import load_config

    toml = dict(load_config().toml)
    return toml, dict(toml.get("ocr") or {})


def read_levers(toml: Mapping[str, Any]) -> dict[str, Any]:
    """The production levers the canon replay uses, READ at the read (EVAL.28: recorded and replayed, never inherited
    as a measured value), with production's own readers (a bad value raises as in production)."""
    from km.common.lang import active as active_languages
    from km.ingest.gates import _ocr_conf_min
    from km.ingest.ocr import (
        dots_select_arabic_all_enabled,
        dots_select_arabic_enabled,
        dots_select_enabled,
    )

    t = dict(toml)
    ocr = dict(t.get("ocr") or {})
    return {
        "dots_select": dots_select_enabled(t),
        "arabic_select": dots_select_arabic_enabled(t),
        # R-147-64 (OI-868 route (a)): the widening of the rule above, replayed as production reads it
        "arabic_all": dots_select_arabic_all_enabled(t),
        "active_languages": sorted(active_languages(t)),
        "conf_min": _ocr_conf_min(t),
        "near_blank_min_alnum": int(ocr.get("near_blank_min_alnum", NEAR_BLANK_PIN)),
    }


def preflight(alias: str, ocr_cfg: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """Refusals before any call; returns (prompt, request shape)."""
    from km.ingest.ocr import DOTS_LAYOUT_PROMPT, load_ocr_prompt

    if alias not in ROUTE_ALIASES:
        raise SystemExit(f"--alias must be one of {ROUTE_ALIASES}")
    if ocr_cfg.get("capture_cut_bodies_dir"):
        raise SystemExit(
            "REFUSE: [ocr].capture_cut_bodies_dir is set; this leg writes nothing outside --out"
        )
    if alias == DOTS_ALIAS and str(ocr_cfg.get("hybrid_dots_model", DOTS_ALIAS)) != DOTS_ALIAS:
        raise SystemExit("REFUSE: [ocr].hybrid_dots_model does not name km-ocr-dots")
    nb = int(ocr_cfg.get("near_blank_min_alnum", NEAR_BLANK_PIN))
    if nb != NEAR_BLANK_PIN:
        raise SystemExit(
            f"REFUSE: [ocr].near_blank_min_alnum is {nb}; the r2.1 scorer was proven at {NEAR_BLANK_PIN}"
        )
    if RF_VERSION != RAPIDFUZZ_PIN:
        raise SystemExit(
            f"REFUSE: rapidfuzz {RF_VERSION}; the PREREG pins {RAPIDFUZZ_PIN} (section 6)"
        )
    prompt = DOTS_LAYOUT_PROMPT if alias == DOTS_ALIAS else load_ocr_prompt(dict(ocr_cfg))
    shape: dict[str, Any] = {
        "prompt": "DOTS_LAYOUT_PROMPT" if alias == DOTS_ALIAS else str(ocr_cfg.get("prompt_path")),
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "max_tokens": int(ocr_cfg.get("max_tokens", 4096)),
        "temperature": float(ocr_cfg.get("temperature", 0.1)),
        "repetition_detection": ocr_cfg.get("repetition_detection") or None,
        "escalation": "not used (frozen zh m-6)",
        "enable_thinking": "not stated: LLMClient.ocr_page takes no extra body (frozen PREREG section 0)",
    }
    if alias == KMOCR_ALIAS:
        for key, want in KMOCR_STAMP.items():
            if shape[key] != want:
                raise SystemExit(
                    f"REFUSE: km-ocr request {key} is {shape[key]!r}, the PREREG stamps {want!r}"
                )
    return prompt, shape


def scorer_sha256() -> str:
    """The sha256 of the moved scorer block as it stands in this file (between the two MOVED markers)."""
    text = Path(__file__).read_text(encoding="utf-8")
    start = text.index(_MOVED_BEGIN)
    end = text.index(_MOVED_END)
    return hashlib.sha256(text[start:end].encode()).hexdigest()


_MOVED_BEGIN = "# ---- MOVED BYTE-FOR-BYTE: begin"
_MOVED_END = "# ---- MOVED BYTE-FOR-BYTE: end"


def cmd_route(args: argparse.Namespace) -> int:
    """The live ocr-route leg (one alias, one run). Two fan-out phases: the 24 EN units, then (km-ocr run A: only when
    the EN gate holds) the 24 Persian units."""
    from km.common.serving import compare_serve_identity

    alias, run_id = args.alias, args.run
    if run_id not in RUNS:
        raise SystemExit(f"--run must be one of {RUNS}")
    if run_id == "rehearsal" and args.limit != 1:
        raise SystemExit(
            "REFUSE: a rehearsal is --limit 1 (BG.15: one unit, the English twin of rp01)"
        )
    if run_id != "rehearsal" and args.limit:
        raise SystemExit("REFUSE: runs A and B read all 48 units (no --limit)")
    toml, ocr_cfg = _toml_ocr()
    prompt, shape = preflight(alias, ocr_cfg)
    levers = read_levers(toml)
    pages = load_pages()
    by_page = {str(p["page_id"]): p for p in pages}
    pins = load_image_pins()
    image_sha = check_images(Path(args.pages).resolve(), pins)
    units = route_units(pages, Path(args.pages).resolve())
    if args.limit:
        units = units[: args.limit]
    persian = any(u["lang"] == "fa" for u in units)
    refuse_voided(Path(args.out).resolve())
    staging = None
    if alias == KMOCR_ALIAS and persian:
        staging = require_staging(args.dots_twin, args.real_proof)
    run_a_gate = None
    if alias == KMOCR_ALIAS and run_id == "B":
        run_a_gate = require_run_a(args.run_a, staging)
    if args.rescore and not args.resume:
        raise SystemExit("REFUSE: --rescore re-scores a run being resumed: pass --resume too")
    budget = fip.CallBudget(len(units) if run_id == "rehearsal" else RUN_CEILING)
    out, client, head, k, log = fip.start(
        args, f"P-OCR-FA route-like (OI-868 r2.2) [{alias}]", [alias]
    )
    head.update(
        leg="ocr-route",
        alias=alias,
        prereg=PREREG_ID,
        pack_r2_sha256=PAGES_SHA256,
        image_sha256=image_sha,
        request_shape=shape,
        rapidfuzz=RF_VERSION,
        scorer_sha256=scorer_sha256(),
        levers=levers,
        staging=staging,
        run_a_gate=run_a_gate,
        unit_order="EN first, then Persian (two fan-out phases)",
    )
    active = frozenset(levers["active_languages"])
    rt = ocr_cfg.get("llm_read_timeout_s")
    current_scorer = head["scorer_sha256"]
    void_reason = bind_first_head(out, head, bool(args.resume), log.ok(), bool(args.rescore))
    head_first_sha = head["head_first"]["head_first_sha256"]
    if void_reason:
        write_void(out, void_reason, head["identity_start"], head.get("identity_resume_start"))
        scored0: dict[str, Any] = {
            "verdict": fip.VERDICT_VOID,
            "void_reason": void_reason,
            "records": records(log.ok()),
            "units_expected": len(units),
            "complete": False,
            "call_budget": budget.record(),
            "units_recorded": len(log.rows),
            "units_resumed": log.resumed,
        }
        log.close()
        _write_scored(out, head, scored0)
        print(
            f"ROUTE {alias} run {run_id}: {fip.VERDICT_VOID} before any call: {void_reason}",
            flush=True,
        )
        return 1
    if args.rescore:
        if alias == KMOCR_ALIAS and any(r["lang"] == "fa" for r in log.ok()):
            log.close()
            raise SystemExit(
                "REFUSE: this km-ocr run holds a Persian read: no scorer repair after a km-ocr Persian number "
                "(PREREG section 13)"
            )
        n_rescored = 0
        for r in log.ok():
            rec = score_route_read(
                by_page[str(r["page"])],
                str(r["lang"]),
                alias,
                str(r.get("markdown") or ""),
                r.get("finish_reason"),
                r.get("stop_reason"),
                active,
            )
            log.append(
                {
                    **r,
                    **rec,
                    "scorer_sha256": current_scorer,
                    "rescored_from": r.get("scorer_sha256"),
                }
            )
            n_rescored += 1
        resc = {
            "scorer_sha256": current_scorer,
            "rows_rescored": n_rescored,
            "written_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        (out / HEAD_RESCORED).write_text(
            json.dumps(resc, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        head["rescored"] = resc

    def one(u: dict[str, Any]) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "max_tokens": shape["max_tokens"],
            "temperature": shape["temperature"],
        }
        if shape["repetition_detection"]:
            kwargs["repetition_detection"] = shape["repetition_detection"]
        if rt is not None:
            kwargs["read_timeout_s"] = float(rt)
        budget.take(1)
        result = client.ocr_page(Path(u["path"]), prompt=prompt, model=alias, **kwargs)
        raw = result.markdown or ""
        rec = score_route_read(
            by_page[u["page"]],
            u["lang"],
            alias,
            raw,
            result.finish_reason,
            result.stop_reason,
            active,
        )
        tokens, source = fip.zpp.completion_tokens(client, raw)
        rec.update(
            unit_id=u["unit_id"],
            finish_reason=result.finish_reason,
            stop_reason=result.stop_reason,
            ocr_conf=result.conf,
            think_block=fip.has_think_block(raw),
            completion_tokens=tokens,
            completion_tokens_source=source,
            scorer_sha256=current_scorer,
            head_first_sha256=head_first_sha,
            markdown=raw,
        )
        return rec

    t0 = time.monotonic()
    en_units = [u for u in units if u["lang"] == "en"]
    fa_units = [u for u in units if u["lang"] == "fa"]
    stats: dict[str, Any] = {"en": fip.run(en_units, one, k, log)}
    gate = None
    if alias == KMOCR_ALIAS and run_id == "A" and fa_units:
        gate = en_gate([r for r in log.ok() if r["lang"] == "en"])
        head["en_gate"] = gate
    if fa_units and (gate is None or gate["held"]):
        stats["fa"] = fip.run(fa_units, one, k, log)
    rows = log.ok()
    recs = records(rows)
    scored: dict[str, Any] = {
        "verdict": VERDICT_RECORDED,
        "records": recs,
        "units_expected": len(units),
        "complete": len(recs) == len(units) and len(units) == 2 * N_PAGES,
        "class_counts": {"fa": class_counts(recs, "fa"), "en": class_counts(recs, "en")},
        "displacement_inside_cer": displacement_inside_cer(recs),
        "run_alone_report_only": run_alone(recs),
        "elapsed_s": round(time.monotonic() - t0, 2),
        "call_budget": budget.record(),
    }
    if gate is not None and not gate["held"]:
        scored["verdict"] = VERDICT_STOP_EN_GATE
    elif run_id == "rehearsal":
        scored["verdict"] = VERDICT_REHEARSAL
    elif not scored["complete"]:
        scored["verdict"] = INCOMPLETE
    head["identity_end"], head["identity_changed"] = {}, {}
    for a, ident in head["identity_start"].items():
        end = fip.fpp.identity_or_stop(a)
        changed, unread = compare_serve_identity(ident, end)
        head["identity_end"][a] = end
        head["identity_changed"][a] = {"changed": changed, "unread": unread}
        print(f"ROUTE identity end {a}: {json.dumps(end, sort_keys=True, default=str)}", flush=True)
        if changed:
            scored["verdict"] = fip.VERDICT_VOID
            scored["void_reason"] = f"identity moved within the run ({sorted(changed)})"
            write_void(out, scored["void_reason"], head["identity_start"], head["identity_end"])
    if any(r.get("scorer_sha256") != current_scorer for r in recs):
        scored["verdict"] = fip.VERDICT_VOID
        scored["void_reason"] = (
            "a record was scored by another scorer: --resume --rescore (PREREG section 13)"
        )
    thinking = sorted(str(r["unit_id"]) for r in rows if r.get("think_block"))
    if thinking:
        scored["verdict"] = fip.VERDICT_VOID
        scored["void_reason"] = f"think block in {len(thinking)} answer(s) (frozen D7)"
    if run_id == "rehearsal":
        scored["mechanics"] = mechanics_record(rows, head)
    scored["run_stats"] = stats
    scored["units_recorded"] = len(log.rows)
    scored["units_resumed"] = log.resumed
    log.close()
    _write_scored(out, head, scored)
    print(
        f"ROUTE {alias} run {run_id}: {scored['verdict']} units={len(recs)}/{len(units)} "
        f"fa_bad={sum(1 for r in recs if r['lang'] == 'fa' and r['bad'])} "
        f"en_bad={sum(1 for r in recs if r['lang'] == 'en' and r['bad'])}"
        + (f" en_gate={json.dumps(gate, sort_keys=True)}" if gate else "")
        + (f" mechanics_ok={scored['mechanics']['ok']}" if "mechanics" in scored else ""),
        flush=True,
    )
    if run_id == "rehearsal":
        return 0 if scored["mechanics"]["ok"] else 1
    return 0 if scored["verdict"] == VERDICT_RECORDED else 1


def _write_scored(out: Path, head: Mapping[str, Any], scored: Mapping[str, Any]) -> None:
    (out / "scored.json").write_text(
        json.dumps({**head, **scored}, indent=1, sort_keys=True, default=str, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )


def _json_norm(x: Any) -> Any:
    return json.loads(json.dumps(x, sort_keys=True, default=str))


def refuse_voided(out: Path) -> None:
    """MAJOR-1R (D-1728): a run VOIDed for an identity move stays VOID: while ``<out>/void.json`` exists, no later
    invocation reads an identity or makes a call on the dir (a reverted serve cannot undo the VOID)."""
    vpath = out / VOID_FILE
    if vpath.exists():
        try:
            reason = json.loads(vpath.read_text(encoding="utf-8")).get("reason")
        except (OSError, ValueError):
            reason = "unreadable void record"
        raise SystemExit(
            f"REFUSE: {out} is VOID ({reason}; {vpath}): an identity VOID survives every later invocation; re-read "
            "under a fresh --out (PREREG sections 4 and 13)"
        )


def write_void(out: Path, reason: str, identity_first: Any, identity_seen: Any) -> None:
    """Write ``<out>/void.json`` ONCE (the first identity VOID of the run; never overwritten)."""
    vpath = out / VOID_FILE
    if vpath.exists():
        return
    rec = {
        "reason": reason,
        "identity_first": identity_first,
        "identity_seen": identity_seen,
        "written_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    vpath.write_text(
        json.dumps(rec, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )


def bind_first_head(
    out: Path,
    head: dict[str, Any],
    resume: bool,
    rows: Sequence[Mapping[str, Any]],
    rescore: bool,
) -> str | None:
    """MAJOR-1 (D-1725): bind every invocation of one run to the run's FIRST header, before any call.

    First invocation: write ``<out>/head-first.json`` once (every field the twin compares, the run id, the first
    ``identity_start``). A resume: refuse without that file when rows exist; refuse unless every compared field equals
    the first header's (the scorer may differ only under ``--rescore``, and after one it is the re-scored sha); carry the
    first ``identity_start`` forward as the run's own; return a VOID reason when the resuming invocation's start
    identity moved from it (PREREG sections 4 and 13: a compared identity field that moves within a run voids it)."""
    from km.common.serving import compare_serve_identity

    path = out / HEAD_FIRST
    fields = _json_norm({f: head.get(f) for f in (*TWIN_SAME_FIELDS, "run")})
    if not path.exists():
        if rows:
            raise SystemExit(
                f"REFUSE: {out / 'local-only' / 'raw.jsonl'} holds {len(rows)} answers but {path} does not exist: the "
                "run's first header is unknown; re-read under a fresh --out"
            )
        first = {
            **fields,
            "identity_start": _json_norm(head["identity_start"]),
            "written_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        path.write_text(json.dumps(first, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        head["head_first"] = {
            "path": str(path),
            "invocation": "first",
            "head_first_sha256": _sha_bytes(path),
        }
        return None
    if not resume:
        raise SystemExit(f"REFUSE: {path} exists: a fresh run needs a fresh --out (or --resume)")
    try:
        first = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(first, dict) or not isinstance(first.get("identity_start"), dict):
            raise ValueError("not a header record")
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"REFUSE: {path} cannot be read as the run's first header ({type(exc).__name__}); re-read under a fresh --out"
        ) from None
    sha = _sha_bytes(path)
    unstamped = sorted(str(r.get("unit_id")) for r in rows if r.get("head_first_sha256") != sha)
    if unstamped:
        raise SystemExit(
            f"REFUSE: {path} (sha256 {sha}) is not the header {len(unstamped)} of the run's answers were stamped with "
            f"(e.g. {unstamped[0]}): the first header was edited or replaced; re-read under a fresh --out (L-10)"
        )
    want = dict(first)
    if (out / HEAD_RESCORED).exists():
        want["scorer_sha256"] = json.loads((out / HEAD_RESCORED).read_text(encoding="utf-8"))[
            "scorer_sha256"
        ]
    differ = [
        f
        for f in (*TWIN_SAME_FIELDS, "run")
        if want.get(f) != fields.get(f) and not (rescore and f == "scorer_sha256")
    ]
    if differ:
        raise SystemExit(
            f"REFUSE: --resume with {differ} differing from the run's first header ({path}); a resumed run keeps every "
            "compared field (a reviewed scorer repair resumes with --rescore)"
        )
    now = head["identity_start"]
    head["identity_start"] = first["identity_start"]
    head["identity_resume_start"] = now
    head["head_first"] = {"path": str(path), "invocation": "resume", "head_first_sha256": sha}
    moved: dict[str, list[str]] = {}
    for a, ident in first["identity_start"].items():
        changed, _unread = compare_serve_identity(ident, now.get(a) or {})
        if changed:
            moved[a] = sorted(changed)
    if moved:
        return f"identity moved since the run's first invocation {moved} (PREREG sections 4 and 13)"
    return None


def mechanics_record(rows: Sequence[Mapping[str, Any]], head: Mapping[str, Any]) -> dict[str, Any]:
    """R0 / R0-dots (BG.15; PREREG section 3): passes iff ONE answer is recorded with finish_reason ``stop``, no think
    block, the scorer returned a record, and the identity at start and end compare equal. No CER bar (its CER and,
    for dots, the layout reading are recorded report-only)."""
    unchanged = all(not v["changed"] for v in head.get("identity_changed", {}).values())
    one = rows[0] if len(rows) == 1 else None
    checks = {
        "one_answer": one is not None,
        "finish_stop": bool(one) and (one or {}).get("finish_reason") == "stop",
        "no_think_block": bool(one) and not (one or {}).get("think_block"),
        "scorer_record": bool(one) and "bad_class" in (one or {}),
        "identity_equal": unchanged,
    }
    return {
        "checks": checks,
        "ok": all(checks.values()),
        "cer_report_only": (one or {}).get("cer"),
        "layout_ok_report_only": (one or {}).get("layout_ok"),
        "finish_reason": (one or {}).get("finish_reason"),
    }


# --------------------------------------------------------------------------------------------------- the twin
TWIN_SAME_FIELDS = (
    "alias",
    "prereg",
    "pack_r2_sha256",
    "image_sha256",
    "request_shape",
    "rapidfuzz",
    "scorer_sha256",
    "levers",
    "staging",
)


def _scored(run_dir: Path) -> dict[str, Any]:
    return _load_json(run_dir / "scored.json", "scored.json")


def _raw_rows(run_dir: Path) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for r in read_jsonl(run_dir / "local-only" / "raw.jsonl"):
        if r.get("unit_id") and not r.get("error"):
            latest[str(r["unit_id"])] = r
    return latest


def pool_refusal(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
    """Why a pair may NOT be pooled (empty = poolable): runs, completeness, VOID, any differing compared field, and an
    identity that moved anywhere from A's start to B's end (PREREG section 4, m4)."""
    from km.common.serving import compare_serve_identity

    why: list[str] = []
    if a.get("run") != "A" or b.get("run") != "B":
        why.append(f"runs are {a.get('run')} / {b.get('run')}, not A / B")
    for side, s in (("A", a), ("B", b)):
        if s.get("verdict") != VERDICT_RECORDED:
            why.append(f"run {side} reads {s.get('verdict')}")
        if not s.get("complete"):
            why.append(f"run {side} is incomplete")
    for f in TWIN_SAME_FIELDS:
        if a.get(f) != b.get(f):
            why.append(f"{f} differs between A and B")
    for side, s in (("A", a), ("B", b)):
        if any(r.get("scorer_sha256") != s.get("scorer_sha256") for r in s.get("records") or []):
            why.append(f"run {side} holds a record scored by another scorer than its header's")
    alias = str(a.get("alias"))
    ia, ib = a.get("identity_start", {}).get(alias), b.get("identity_end", {}).get(alias)
    ea, sb = a.get("identity_end", {}).get(alias), b.get("identity_start", {}).get(alias)
    if not (ia and ib and ea and sb):
        why.append("an identity read is missing")
    else:
        for x, y, what in ((ia, ib, "A start -> B end"), (ea, sb, "A end -> B start")):
            changed, _unread = compare_serve_identity(x, y)
            if changed:
                why.append(
                    f"identity moved ({what}: {sorted(changed)}); a pair is never pooled across a re-serve"
                )
    return why


def canon_replay(
    pages: Sequence[Mapping[str, Any]],
    kmocr_raw: Mapping[str, Mapping[str, Any]],
    dots_raw: Mapping[str, Mapping[str, Any]],
    levers: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """The canon replay of ONE run (PREREG section 9 step 5): for each Persian page, production's route from dots'
    read (``picture_reroute`` when it flags a Picture; ``dots_fallback`` when its layout is unreadable; ``dots``
    otherwise) and, on a reroute, ``picture_reroute_selection`` ITSELF on km-ocr's read and dots' kept record with the
    levers read at the read; the text production would keep is scored by the moved scorer. The escalate-once retry is
    not replayed (a stated limit). Counts and ids only."""
    from km.common.llm import OCRResult
    from km.ingest.ocr import _runaway_reason, picture_reroute_selection

    out: list[dict[str, Any]] = []
    for p in pages:
        uid = f"route:fa:{p['page_id']}"
        km, dt = kmocr_raw.get(uid), dots_raw.get(uid)
        if km is None or dt is None:
            out.append({"page": str(p["page_id"]), "route": "missing"})
            continue
        dots_text, layout_ok, picture = fip.ocr_text_dots(str(dt.get("markdown") or ""))
        route = (
            "dots"
            if layout_ok and not picture
            else ("picture_reroute" if layout_ok else "dots_fallback")
        )
        rec: dict[str, Any] = {"page": str(p["page_id"]), "route": route, "tier": str(p["tier"])}
        if route == "dots":
            out.append(rec)
            continue
        raw = str(km.get("markdown") or "")
        text, sentinel, near_blank = kept_text(raw)
        result = OCRResult(
            markdown=raw,
            conf=km.get("ocr_conf"),
            finish_reason=km.get("finish_reason"),
            stop_reason=km.get("stop_reason"),
        )
        runaway = _runaway_reason(result)
        canon, picked_reason, refusal = text, None, None
        fin, stop = str(km.get("finish_reason") or "stop"), km.get("stop_reason")
        if route == "picture_reroute":
            sel = picture_reroute_selection(
                route=route,
                dots_select=bool(levers["dots_select"]),
                arabic_select=bool(levers["arabic_select"]),
                active=frozenset(levers["active_languages"])
                if levers["arabic_select"]
                else frozenset(),
                kmocr_abstained=sentinel == "abstained",
                kmocr_near_blank=near_blank,
                kmocr_runaway=runaway is not None,
                kmocr_text=text,
                dots_markdown=normalize_ocr_markdown(dots_text),
                dots_conf=dt.get("ocr_conf"),
                conf_min=float(levers["conf_min"]),
                near_blank_min_alnum=int(levers["near_blank_min_alnum"]),
                # absent from a levers record written before R-147-64: that read replays as it ran (OFF)
                arabic_all=bool(levers.get("arabic_all", False)),
            )
            if sel.picked is not None:
                picked_reason, canon = sel.picked
                fin, stop = str(dt.get("finish_reason") or "stop"), dt.get("stop_reason")
            elif sel.arabic is not None:
                refusal = sel.arabic.refusal
        kmocr_sc = score_page_r21(
            str(p["reference_fa"]),
            raw,
            str(km.get("finish_reason") or "stop"),
            km.get("stop_reason"),
        )
        sc = score_page_r21(str(p["reference_fa"]), canon, fin, stop)
        rec.update(
            kmocr_bad=kmocr_sc["bad"],
            kmocr_bad_class=kmocr_sc["bad_class"],
            kmocr_runaway_reason=runaway,
            picked=picked_reason,
            arabic_refusal=refusal,
            canon_bad=sc["bad"],
            canon_bad_class=sc["bad_class"],
            canon_omission_kind=sc["omission_kind"],
            cer=sc["cer"],
            dist=sc["dist"],
            ref_len=sc["ref_len"],
            maxdel_b=sc["maxdel_b"],
        )
        out.append(rec)
    return out


def canon_summary(replays: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """PREREG section 10 (1), PRODUCT: on the Persian page-reads dots flags Picture, the canon page-reads that are bad
    (by class), carry an omission, their pooled capped CER; the km-ocr bad reads production hands to dots (by reason)
    and keeps. Labelled: counts that read neither gain nor loss."""
    rr = [r for r in replays if r.get("route") == "picture_reroute"]
    fb = [r for r in replays if r.get("route") == "dots_fallback"]
    picked: dict[str, int] = {}
    refusals: dict[str, int] = {}
    for r in rr:
        if r["picked"]:
            picked[str(r["picked"])] = picked.get(str(r["picked"]), 0) + 1
        if r["arabic_refusal"]:
            refusals[str(r["arabic_refusal"])] = refusals.get(str(r["arabic_refusal"]), 0) + 1
    classes: dict[str, int] = {}
    for r in rr:
        if r["canon_bad"]:
            classes[str(r["canon_bad_class"])] = classes.get(str(r["canon_bad_class"]), 0) + 1
    return {
        "label": "counts that read neither gain nor loss (no proof stands behind them); escalate-once not replayed",
        "routes": {
            k: sum(1 for r in replays if r.get("route") == k)
            for k in ("picture_reroute", "dots", "dots_fallback", "missing")
        },
        "picture_reroute_reads": len(rr),
        "canon_bad": sum(1 for r in rr if r["canon_bad"]),
        "canon_bad_by_class": dict(sorted(classes.items())),
        "canon_omission": sum(1 for r in rr if r["canon_omission_kind"] != "none"),
        "canon_pooled_capped_cer": pooled_cer([dict(r) for r in rr]) if rr else None,
        "kmocr_bad_handed_to_dots": sum(1 for r in rr if r["kmocr_bad"] and r["picked"]),
        "kmocr_bad_kept": sum(1 for r in rr if r["kmocr_bad"] and not r["picked"]),
        "picked_by_reason": dict(sorted(picked.items())),
        "arabic_refusals": dict(sorted(refusals.items())),
        "dots_fallback_reads": len(fb),
        "dots_fallback_canon_bad": sum(1 for r in fb if r.get("canon_bad")),
    }


def twin_report(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    """The pooled verdict of record and its report-only companions (PREREG sections 7.1 and 10 (2))."""
    ra, rb = list(a["records"]), list(b["records"])
    verdict, nums = verdict_r21(ra, rb)
    en_bad = {
        (run, r["page"])
        for run, rs in (("A", ra), ("B", rb))
        for r in rs
        if r["lang"] == "en" and r["bad"]
    }
    bad_pages = sorted(
        {
            r["page"]
            for run, rs in (("A", ra), ("B", rb))
            for r in rs
            if r["lang"] == "fa" and r["bad"] and (run, r["page"]) not in en_bad
        }
    )
    pa = {(r["lang"], r["page"]): r for r in ra}
    pb = {(r["lang"], r["page"]): r for r in rb}
    dcer = sorted(abs(float(pa[x]["cer"]) - float(pb[x]["cer"])) for x in pa if x in pb)
    agree = sum(1 for x in pa if x in pb and pa[x]["bad_class"] == pb[x]["bad_class"])
    both = ra + rb
    lo = [r.get("letter_order") or {} for r in both if r["lang"] == "fa"]
    return {
        "verdict": verdict,
        "numbers": nums,
        "class_counts": {"fa": class_counts(both, "fa"), "en": class_counts(both, "en")},
        "displacement_inside_cer": displacement_inside_cer(both),
        "bad_pages": {
            "count": len(bad_pages),
            "of": N_PAGES,
            "upper95": cp_upper(len(bad_pages), N_PAGES),
        },
        "a_alone_report_only": run_alone(ra),
        "b_alone_report_only": run_alone(rb),
        "noise_floor": {
            "max_abs_dcer": dcer[-1] if dcer else None,
            "median_abs_dcer": statistics.median(dcer) if dcer else None,
            "bad_class_agree": agree,
            "of": len(dcer),
        },
        "zwnj_join_fa": sum(int(r.get("zwnj_join") or 0) for r in both if r["lang"] == "fa"),
        "picture_label_lines": {
            lang: sum(int(r.get("picture_label_lines") or 0) for r in both if r["lang"] == lang)
            for lang in ("fa", "en")
        },
        "letter_order_routed_fa": sum(1 for x in lo if x.get("route")),
        "edit_tabulation_fa": tabulate_edits(both, "fa"),
        "edit_tabulation_en": tabulate_edits(both, "en"),
    }


def cmd_twin(args: argparse.Namespace) -> int:
    """The pooled verdict of one alias (``--a`` / ``--b`` run dirs). dots: + the Picture floor and the staging line.
    km-ocr: + the canon replay (``--dots-a`` / ``--dots-b``, required) leading the reading (ruling (c))."""
    a, b = _scored(Path(args.a)), _scored(Path(args.b))
    out = Path(args.out)
    if out.exists():
        raise SystemExit(
            f"REFUSE: {out} exists: a twin record is written once (the 8.5 result and the staging bind to it)"
        )
    why = pool_refusal(a, b)
    for side, d in (("A", args.a), ("B", args.b)):
        if (Path(d) / VOID_FILE).exists():
            why.append(
                f"run {side} is VOID ({VOID_FILE}: an identity VOID survives every later invocation)"
            )
    rec: dict[str, Any] = {
        "prereg": PREREG_ID,
        "alias": a.get("alias"),
        "pack_r2_sha256": a.get("pack_r2_sha256"),
        "runs": {"A": str(Path(args.a).resolve()), "B": str(Path(args.b).resolve())},
        "written_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if why:
        rec.update(verdict=VERDICT_NOT_POOLED, refusal=why)
        out.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"VERDICT {a.get('alias')} {VERDICT_NOT_POOLED}: {'; '.join(why)}")
        return 2
    rec.update(twin_report(a, b))
    line = f"VERDICT {rec['alias']} pooled A+B: {rec['verdict']} {json.dumps(rec['numbers'], sort_keys=True)}"
    if rec["alias"] == DOTS_ALIAS:
        floor = picture_floor(a["records"], b["records"])
        rec["picture_floor"] = floor
        if not floor["met"]:
            rec["staging"] = (
                f"STOP-OWNER: Picture floor not met ({floor['fa_flagged_both']} of {N_PAGES}; floor {PICTURE_FLOOR}): "
                "the pack does not represent the route; no km-ocr Persian call; to the OWNER as a finding (L2)"
            )
        elif rec["verdict"] == OK:
            rec["staging"] = (
                "dots read passed with the floor met: next, section 8.5 (fa_ocr_route_proof real-proof)"
            )
        else:
            rec["staging"] = (
                "dots read not adequate: instrument suspect first (EVAL.17; section 9 step 2)"
            )
        line += f" | {rec['staging']}"
    else:
        if not (args.dots_a and args.dots_b):
            raise SystemExit(
                "REFUSE: the km-ocr reading leads with the canon replay: pass --dots-a and --dots-b"
            )
        da, db = _scored(Path(args.dots_a)), _scored(Path(args.dots_b))
        staged = (a.get("staging") or {}).get("dots_twin")
        if not staged:
            raise SystemExit(
                "REFUSE: this km-ocr pair carries no staging record (a full km-ocr run always does)"
            )
        runs = _load_json(Path(staged), "the staged dots twin").get("runs") or {}
        given = {"A": str(Path(args.dots_a).resolve()), "B": str(Path(args.dots_b).resolve())}
        if runs != given:
            raise SystemExit(
                "REFUSE: --dots-a / --dots-b are not the dots runs this km-ocr pair was staged on"
            )
        for side, d in (("A", da), ("B", db)):
            if d.get("alias") != DOTS_ALIAS or d.get("pack_r2_sha256") != PAGES_SHA256:
                raise SystemExit(
                    f"REFUSE: --dots-{side.lower()} is not a {DOTS_ALIAS} run of this pack"
                )
        pages = load_pages()
        levers = dict(a.get("levers") or {})
        replays = {
            "A": canon_replay(pages, _raw_rows(Path(args.a)), _raw_rows(Path(args.dots_a)), levers),
            "B": canon_replay(pages, _raw_rows(Path(args.b)), _raw_rows(Path(args.dots_b)), levers),
        }
        rec["canon_replay"] = {
            "levers_read_at_the_read": levers,
            "summary": canon_summary(replays["A"] + replays["B"]),
            "pages": replays,
        }
        line = f"PRODUCT {json.dumps(rec['canon_replay']['summary'], sort_keys=True)} | " + line
    out.write_text(json.dumps(rec, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print(line, flush=True)
    return 0


# --------------------------------------------------------------------------------------------------------- CLI
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fa_ocr_route", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("route", help="the live ocr-route leg: one alias, one run")
    r.add_argument("--alias", required=True, choices=ROUTE_ALIASES)
    r.add_argument("--run", required=True, choices=RUNS)
    r.add_argument(
        "--pages", required=True, help="the render root holding ocr-en/ and ocr-fa/ (pinned images)"
    )
    r.add_argument("--out", required=True)
    r.add_argument("--adapter", default="stub")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--resume", action="store_true")
    r.add_argument(
        "--dots-twin", default=None, help="km-ocr Persian units: the dots twin record (staging)"
    )
    r.add_argument(
        "--real-proof", default=None, help="km-ocr Persian units: the section 8.5 result (staging)"
    )
    r.add_argument(
        "--run-a", default=None, help="km-ocr run B: run A's out dir (complete, its EN gate held)"
    )
    r.add_argument(
        "--rescore",
        action="store_true",
        help="with --resume: re-score stored answers (scorer repair)",
    )
    t = sub.add_parser("twin-r21", help="the pooled verdict of one alias (zero cost)")
    t.add_argument("--a", required=True)
    t.add_argument("--b", required=True)
    t.add_argument("--dots-a", default=None)
    t.add_argument("--dots-b", default=None)
    t.add_argument("--out", required=True)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "route":
        return cmd_route(args)
    return cmd_twin(args)


if __name__ == "__main__":
    raise SystemExit(main())
