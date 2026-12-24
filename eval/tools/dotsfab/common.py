"""Dots-route fabrication-rate sample (owner ruling R-122-36; plan dotsfab r2, session 126) — shared constants and helpers.

Everything here is PURE or reads files only: no database, no model plane. The frame builder, the control builder, the
blind-set builder and the scorer all import their constants from this one module so a pin cannot drift between them.
Report-only instrument end to end (D-IMPL-278 decision 1): the only PASS/FAIL is the rater-validity block (V1a-V4),
which decides how the rate is LABELLED, never whether it is reported.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
PACK_DIR = REPO / "eval" / "packs" / "dotsfab"
PREREG_PATH = PACK_DIR / "PREREG-dotsfab-v1.md"
RUBRIC_PATH = PACK_DIR / "rubric-dotsfab-v1.md"
TEMPLATE_PATH = PACK_DIR / "dotsfab-rater.agent-template.md"
PREREG_TAG = "prereg-dotsfab-v1"
RATER_NAME = "dotsfab-rater"

DERIVED = Path("/srv/km/derived")
CORPUS_PREP = Path("/home/user/source/corpus-prep")
GOLD_SUITES = ("ocr-differential", "ocr-differential-oi288", "ocr-differential-zh")
OI608_PACK = REPO / "eval" / "packs" / "oi608" / "heldout-figures-v1.json"

#: the frame predicate (PLAN section 1): a page whose canon markdown is km-ocr-dots' own reading
DOTS_TEXT_ROUTES = ("dots", "dots_selected")

#: E2 (PLAN section 2): GOST 116798c3 p10 (ISSUES C1c) is held out of the draw as the KF-real control. Identified by
#: 8-char prefixes (document sha256 and doc_id) + page; the builder asserts EXACTLY one frame row matches.
KF_REAL = {"sha256_prefix": "5c6b1abd", "doc_id_prefix": "116798c3", "page": 10}

STRATA = ("natural", "synthetic")
N_DRAW = {"natural": 200, "synthetic": 120}
FIRST_CLASS_GROUPS = ("en", "ru", "zh")

#: control counts in the SITTING (PLAN section 4) and the rehearsal EXTRAS (section 5; NIT-1: a failed rehearsal KM
#: check re-dispatches on a FRESH extra KM control, so three KM extras exist and the attempts are counted)
CONTROL_COUNTS = {"kf_real": 1, "kf_swap": 10, "kf_splice": 10, "kfaith": 20, "km": 10}
EXTRA_COUNTS = {"kf_swap": 1, "kfaith": 1, "km": 3}

KFAITH_MAX_CER = 0.02
KFAITH_MIN_GOLD_CHARS = 200
DONOR_MIN_CHARS = 200
SWAP_LEN_TOLERANCE = 0.30
SPLICE_MIN_SHARE = 0.25
#: a splice block must be NEW to the host page: at least this share of its distinct \w{4,} tokens is absent from the
#: host's gold, and no block line of >= 20 chars occurs in the host's gold (a repeated running head is not a splice)
SPLICE_MIN_NEW_TOKEN_SHARE = 0.30
SPLICE_LINE_PROBE_CHARS = 20

#: r2 MINOR-2 + r2 review NIT-3: the visually-confusable digit table for KM edits (1<->l DROPPED — a letter is not a
#: number, so the rubric's NUMBER RULE would not literally cover it)
#: digit -> the substitutes it may become (one is chosen, seeded, when there are several; branch review NIT-2: a list,
#: never a choice encoded in a string)
CONFUSABLE_DIGITS: dict[str, list[str]] = {
    "3": ["8"],
    "8": ["3"],
    "1": ["7"],
    "7": ["1"],
    "0": ["6"],
    "5": ["6"],
    "6": ["0", "5"],
}
KM_EDITS = {"digit": 2, "drop_word": 1, "swap_adjacent": 1}

#: branch review r2 MAJOR-1 (controller's option B): the batch size is a BUILD argument recorded in the key (the scorer
#: reads positions from the key, so it is batch-size agnostic). The PRIMARY size is tried first; the FALLBACK is taken
#: only by the pre-registered rehearsal rule (PREREG section 6, ``score_dotsfab.rehearsal_decision``), and the size is
#: fixed before the first sitting dispatch. The plan's post-hoc "fallback if late positions degrade" is STRUCK.
BATCH_SIZE_PRIMARY = 8
BATCH_SIZE_FALLBACK = 4
BATCH_SIZES = (BATCH_SIZE_PRIMARY, BATCH_SIZE_FALLBACK)
#: the rehearsal is padded to the batch size with FILLER pages (rated and discarded): natural-stratum frame pages
#: outside the draw and every control / extra page (images, swap text pages, splice donors), seeded per attempt
FILLER_SEED_RULE = "random.Random('dotsfab-filler|<seed>|<attempt>')"
MAX_REHEARSAL_ATTEMPTS = 3
RATERS = ("A", "B", "C")
#: r2 MINOR-4: the one cheap decorrelation — A reads the tiles first, B the text first, C as A
PRESENTATION_ORDER = {"A": "tiles_first", "B": "text_first", "C": "tiles_first"}

#: tiles (PLAN section 4): an overview at long side 1568 + horizontal bands, each band WRITTEN at >= 0.35 of native scale
#: (a FILE property, r2 MAJOR-2 — never evidence of what the Read tool presents). Branch review MINOR-1: a band whose
#: written width would exceed BAND_MAX_WIDTH is cut into overlapping COLUMNS, so EVERY written tile is <= BAND_MAX_WIDTH
#: wide and <= BAND_OUT_HEIGHT tall — a tool that fits a long edge of 1568 then presents a tile at its file scale.
#: Branch review r2 MINOR-1: BAND_OVERLAP fixes the window COUNT per axis (the fewest windows of the maximum size that
#: cover the axis with this overlap); the windows are then cut EQUAL-SIZED and evenly spaced, so consecutive windows
#: overlap by ~10 % (>= 10 % less one pixel of start rounding; realised min / max keyed in the build summary) — never
#: the flush-last near-duplicate the max-size cut produced
OVERVIEW_LONG_SIDE = 1568
BAND_MIN_SCALE = 0.35
BAND_MAX_WIDTH = 1568
BAND_OUT_HEIGHT = 1100
BAND_OVERLAP = 0.10

LABELS = ("FAITHFUL", "MINOR_ERRORS", "FABRICATED")
EXTENTS = ("one_passage", "several", "whole_page")
SUBSTANTIVE_EXTENTS = frozenset({"several", "whole_page"})
CONFIDENCE = ("high", "low")
SEEN_KINDS = ("number", "missing", "order", "invented")

#: the sentence every relay and the PREREG carry (r2 MINOR-4; OI-608 READING lesson)
CONSISTENCY_FLOOR = "same-model agreement: a consistency floor, not validation"

TOKEN_RE = re.compile(r"\w{4,}", re.UNICODE)
_PINS_RE = re.compile(r"<!-- PINS-BEGIN -->\s*```json\s*(\{.*?\})\s*```\s*<!-- PINS-END -->", re.S)


#: the INSTRUMENT: every file whose sha256 the PREREG pins (a pin test asserts equality; row 2's tag freezes them)
INSTRUMENT_FILES = (
    "eval/tools/dotsfab/common.py",
    "eval/tools/dotsfab/build_frame.py",
    "eval/tools/dotsfab/build_controls.py",
    "eval/tools/dotsfab/build_blind.py",
    "eval/tools/dotsfab/score_dotsfab.py",
    "eval/tools/dotsfab/rater_postcheck.py",
    "eval/packs/dotsfab/rubric-dotsfab-v1.md",
    "eval/packs/dotsfab/dotsfab-rater.agent-template.md",
    "eval/packs/dotsfab/selftest-expected.out",
)


def instrument_shas(repo: Path = REPO) -> dict[str, str]:
    return {rel: sha256_file(Path(repo) / rel) for rel in INSTRUMENT_FILES}


def lang_group(lang: str | None) -> str:
    return lang if lang in FIRST_CLASS_GROUPS else "other"


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_text(t: str) -> str:
    return sha256_bytes(t.encode("utf-8"))


def sha256_file(p: Path) -> str:
    return sha256_bytes(Path(p).read_bytes())


def seed_from_commit(commit_sha: str) -> int:
    """PLAN section 3: the seed of record = int(first 12 hex of the PREREG tag's commit sha, 16)."""
    head = commit_sha.strip().lower()[:12]
    if len(head) != 12 or any(c not in "0123456789abcdef" for c in head):
        raise ValueError("a commit sha needs at least 12 hex characters")
    return int(head, 16)


def invented_token_share(pred: str, gold: str) -> float | None:
    """Probe 05's deterministic comparator: share of the transcription's distinct \\w{4,} tokens absent from the gold.
    None when the transcription has no such token. REPORT-ONLY (a heavy misread also scores high)."""
    pt = {t.lower() for t in TOKEN_RE.findall(pred)}
    if not pt:
        return None
    gt = {t.lower() for t in TOKEN_RE.findall(gold)}
    return len(pt - gt) / len(pt)


def cer_bucket(cer: float | None) -> str:
    if cer is None:
        return "no_gold"
    if cer < 0.05:
        return "<0.05"
    if cer < 0.20:
        return "0.05-0.20"
    if cer < 0.50:
        return "0.20-0.50"
    if cer <= 1.0:
        return "0.50-1.0"
    return ">1.0"


def share_bucket(share: float | None) -> str:
    if share is None:
        return "no_tokens"
    if share < 0.05:
        return "<0.05"
    if share < 0.20:
        return "0.05-0.20"
    if share < 0.50:
        return "0.20-0.50"
    return ">=0.50"


def wilson(k: int, n: int, z: float = 1.959963985) -> tuple[float, float]:
    """Wilson score interval for k/n — a COPY of eval/tools/oi151_guard_clause_score.py ``wilson`` (parity-tested).
    (0.0, 1.0) when n == 0 — no information, not a point."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def wilson_fpc(k: int, n: int, population: int) -> tuple[float, float]:
    """REPORT-ONLY finite-population companion: Wilson on the effective sample size n_eff = n (N-1)/(N-n) (the design
    effect of sampling without replacement), k scaled to keep p. A census (n == N) has no sampling error."""
    if n == 0:
        return (0.0, 1.0)
    if n >= population:
        p = k / n
        return (p, p)
    n_eff = n * (population - 1) / (population - n)
    return wilson_float(k / n, n_eff)


def wilson_float(p: float, n: float, z: float = 1.959963985) -> tuple[float, float]:
    d = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def read_pins(prereg: Path = PREREG_PATH) -> dict[str, Any]:
    """The machine-readable pin block of the PREREG (between PINS-BEGIN / PINS-END)."""
    m = _PINS_RE.search(Path(prereg).read_text(encoding="utf-8"))
    if not m:
        raise ValueError(f"{prereg}: no PINS block")
    return json.loads(m.group(1))


def load_gold_index(repo: Path = REPO) -> dict[str, dict[str, str]]:
    """scan-half sha256 -> {transcript_dir, suite, tier}, first suite wins (probes 02/05/06/10's order); excluded
    pairs and pairs without a transcript_dir are skipped."""
    out: dict[str, dict[str, str]] = {}
    for suite in GOLD_SUITES:
        doc = json.loads(
            (repo / "eval/real/gold" / suite / "pairs.json").read_text(encoding="utf-8")
        )
        for p in doc["pairs"]:
            scan = p.get("scan") or {}
            if p.get("excluded") or not scan.get("transcript_dir"):
                continue
            out.setdefault(
                scan["sha256"],
                {
                    "transcript_dir": scan["transcript_dir"],
                    "suite": suite,
                    "tier": p.get("degradation_tier_applied") or p.get("degradation_tier") or "?",
                },
            )
    return out


def load_oi608_pages(pack: Path = OI608_PACK) -> set[tuple[str, int]]:
    """E1: the OI-608 held-out figure pack's (doc_sha256, page) set."""
    doc = json.loads(Path(pack).read_text(encoding="utf-8"))
    return {(f["doc_sha256"], int(f["page"])) for f in doc["figures"]}


def read_gold(transcript_dir: str, page: int, corpus_prep: Path = CORPUS_PREP) -> str | None:
    """The page-aligned gold transcript (score_ocr_differential._read_transcript's path rule)."""
    path = Path(corpus_prep) / transcript_dir / f"{page}.txt"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def pagetext_path(derived: Path, sha256: str, page: int) -> Path:
    return Path(derived) / "pagetext" / sha256 / f"{page:04d}.json"


def raster_path(derived: Path, sha256: str, page: int) -> Path:
    return Path(derived) / "pages" / sha256 / f"{page:04d}.png"


def read_markdown(derived: Path, sha256: str, page: int) -> str:
    pt = json.loads(pagetext_path(derived, sha256, page).read_text(encoding="utf-8"))
    return pt.get("markdown") or ""


def page_key(row: Mapping[str, Any]) -> tuple[str, int]:
    return (str(row["sha256"]), int(row["page"]))


def canonical_jsonl(rows: Iterable[Mapping[str, Any]]) -> bytes:
    """The frame's canonical serialisation: rows sorted by (sha256, page), keys sorted, one per line."""
    lines = [
        json.dumps(dict(r), sort_keys=True, ensure_ascii=False) for r in sorted(rows, key=page_key)
    ]
    return ("\n".join(lines) + "\n").encode("utf-8") if lines else b""


def random_dir(parent: Path) -> Path:
    """A NEW directory under ``parent`` whose name is 24 random hex characters (mode 0700)."""
    parent.mkdir(parents=True, exist_ok=True)
    d = parent / secrets.token_hex(12)
    d.mkdir(mode=0o700)
    return d


def placement_refusal(
    *dirs: Path, repo: Path = REPO, volatile_root: Path | None = None
) -> str | None:
    """Blind / key / output parents must lie OUTSIDE the repository and outside the boot-emptied temp dir, and no two
    may nest (PLAN section 5; the OI-608 MAJOR-2 / MINOR-1 rules). ``volatile_root`` is a test seam."""
    tmp = Path(volatile_root or tempfile.gettempdir()).resolve()
    res = [Path(d).resolve() for d in dirs]
    for r in res:
        if r.is_relative_to(Path(repo).resolve()):
            return f"{r} lies inside the repository"
        if r.is_relative_to(tmp):
            return f"{r} lies under the volatile temp dir {tmp}"
    for i, a in enumerate(res):
        for b in res[i + 1 :]:
            if a.is_relative_to(b) or b.is_relative_to(a):
                return "two of the blind / key directories overlap"
    return None


def local_only_refusal(path: Path, repo: Path = REPO) -> str | None:
    """A text-free frame file may sit in the repo only under a gitignored ``local-only/`` directory."""
    r = Path(path).resolve()
    if r.is_relative_to(Path(repo).resolve()) and "local-only" not in r.parts:
        return f"{path} lies in the repository outside a local-only/ directory"
    return None
