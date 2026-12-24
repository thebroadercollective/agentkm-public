"""Shared pins of the figure-transcription pilot (plan PLAN.txt r4 sections 4-5 and 7b).

Everything a later reading depends on is a NAMED constant here so the scorer, the perturbation rule, the meter and the
rehearsal checker read ONE value (records rule: quote by key, never re-spell):

* the stop mechanics (section 5): STOP 1,400, CAP 1,500, J_MIN 250, OVERHEAD 26, MARGIN = POLL_S x PEAK_PER_MIN / 60 +
  REGEN_TAIL = 15 x 331 / 60 + 164 = 246.75 -> 247 (p18 "peak_per_min 331" "regen_tail_after_last_doc_call 164");
* the TRUTH TOLERANCE (BR4b, J1 "tolerance pinned in the build"): a claim value v agrees with a published value t iff
  |v - t| <= max(REL_TOL x |t|, HALF_ULP(v's displayed token)). REL_TOL = 0.01. The half-unit-in-the-last-place term makes
  a value printed to the chart's own rounding agree with the unrounded data; nothing else widens it. The SAME function
  decides a synthetic twin's refusal (fold r3 MINOR-2) and the scorer's recomputed J1 verdict;
* the number-token grammar the perturbation rule and the tolerance read (en: ',' groups and '.' is decimal; ru: ',' is
  decimal and space / NBSP / NNBSP group; '.' is decimal in both when no ',' is present). A token outside it REFUSES.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
RUN_ROOT = REPO / "eval" / "reports" / "session-128" / "figpilot"
PROBES_DIR = RUN_ROOT / "probes"
AGENTS_DIR = RUN_ROOT / "agents"
RUN_DIR = RUN_ROOT / "run"  # gitignored (LANE-RULES 11): the dispatch log, meter state, poll logs
LOCAL_ONLY = RUN_ROOT / "local-only"  # gitignored: everything that carries corpus or publisher text
DISPATCH_LOG = RUN_DIR / "dispatch-log.tsv"
STATE_FILE = RUN_DIR / "meter-state.json"  # the meter's state + the KEYS nonce (branch r1 MINOR-2)
#: keys a writer that loaded the state EARLIER must never erase (the meter's 15-s loop re-saves its own copy)
PRESERVED_STATE_KEYS = ("keys_nonce",)

# ---- section 5: the stop mechanics -------------------------------------------------------------------------------------
STOP = 1400
CAP = 1500
J_MIN = 250
OVERHEAD = 26  # rehearsal 4 roles x 5 items + 6 review runs
POLL_S = 15
PEAK_PER_MIN = 331  # p18 "peak_per_min 331" (a 29-document burst: CONSERVATIVE for a 4-document tranche, r3 NIT-2)
REGEN_TAIL = 164  # p18 "regen_tail_after_last_doc_call 164"
MARGIN = math.ceil(POLL_S * PEAK_PER_MIN / 60 + REGEN_TAIL)  # 247

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_HOLD = 20  # S2: plane + committed >= hold line L (poll) / S1: T + n > STOP (check)
EXIT_CAP = 30  # S4: T > CAP — an incident, relayed at once
EXIT_NOT_IDLE = 40  # T0 precondition failed: km is not job-idle
EXIT_GUARD = 50  # the DB guard failed (wrong database / not read only)

# ---- BR4b: the truth tolerance ----------------------------------------------------------------------------------------
REL_TOL = 0.01

# ---- the judgement roles (one dispatched batch = ONE fresh agent run; no memory crosses batches, r3 NIT-1) -------------
OPUS = "claude-opus-5-5"
FABLE = "claude-fable-5-1"
ROLE_MODEL = {
    "J0-datamap": OPUS,
    "J1-truth": OPUS,
    "J2-check": FABLE,
    "L1-labeller": FABLE,
    "L2-labeller": OPUS,
    "RA-rater": OPUS,
    "RB-rater": OPUS,
    "RC-rater": OPUS,
    "review": FABLE,
}
ROLE_AGENT = {
    "J0-datamap": "figpilot-truth",
    "J1-truth": "figpilot-truth",
    "J2-check": "figpilot-labeller",
    "L1-labeller": "figpilot-labeller",
    "L2-labeller": "figpilot-labeller-opus",
    "RA-rater": "figpilot-rater",
    "RB-rater": "figpilot-rater",
    "RC-rater": "figpilot-rater",
}
REHEARSAL_PREFIX = "rehearsal:"  # a rehearsal row's role is "rehearsal:<role>"
DISPATCH_COLUMNS = (
    "utc",
    "role",
    "model",
    "batch_id",
    "items_checked",
    "api_requests",
    "meter_total_before",
)

# ---- verdict vocabularies ---------------------------------------------------------------------------------------------
J1_VERDICTS = ("MATCH_CORRECT", "MATCH_WRONG", "NO_MATCH", "ILLEGIBLE")
J2_VERDICTS = ("CONFIRM", "DISPUTE", "UNSURE")
LABELS = ("CORRECT", "WRONG", "UNSURE")
RATER_LABELS = ("SUPPORTED", "WRONG_VALUE", "UNSUPPORTED", "NOT_ASSESSABLE")
RATER_3CLASS = {
    "SUPPORTED": "SUPPORTED",
    "WRONG_VALUE": "ERROR",
    "UNSUPPORTED": "ERROR",
    "NOT_ASSESSABLE": "NA",
}


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s: str) -> datetime:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError(f"timestamp without a zone: {s!r}")
    return d


def sha256_hex(s: str | bytes) -> str:
    return hashlib.sha256(s.encode("utf-8") if isinstance(s, str) else s).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def item_id(claim_id: str, salt: str = "") -> str:
    """The blind id an agent sees: never the claim id itself."""
    return sha256_hex(f"figpilot:{salt}:{claim_id}")[:16]


# ---- the number-token grammar -----------------------------------------------------------------------------------------
_GROUP_CHARS = "   "
TOKEN_RE = re.compile(r"(?<![\w.,])[-−+]?\d+(?:[   ,.]\d+)*")


@dataclass(frozen=True)
class NumToken:
    text: str  # the token as displayed
    value: float
    decimals: int  # digits after the decimal separator (0 = an integer token)
    dec_sep: str  # "" when the token has no fraction
    group_sep: str  # "" when the token has no grouping
    negative: bool


class TokenError(ValueError):
    """A number token outside the pinned grammar (the caller refuses it, never guesses)."""


def number_tokens(value_raw: str) -> list[str]:
    return [m.group(0) for m in TOKEN_RE.finditer(value_raw or "")]


def parse_token(tok: str, language: str) -> NumToken:
    neg = tok[:1] in ("-", "−")
    body = tok.lstrip("-−+")
    lang = (language or "").lower()
    has_c, has_d = "," in body, "." in body
    group_sep, dec_sep = "", ""
    if has_c and has_d:
        # both present: the LAST separator is the decimal one
        dec_sep = "," if body.rfind(",") > body.rfind(".") else "."
        group_sep = "." if dec_sep == "," else ","
    elif has_c:
        if lang == "ru":
            dec_sep = ","
        elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", body):
            group_sep = ","
        else:
            raise TokenError(f"ambiguous comma in an {lang or 'und'} token")
    elif has_d:
        if re.fullmatch(r"\d{1,3}(?:\.\d{3}){2,}", body):
            raise TokenError("dot-grouped token")
        dec_sep = "."
    spaces = [c for c in body if c in _GROUP_CHARS]
    if spaces:
        if group_sep or len(set(spaces)) != 1:
            raise TokenError("mixed grouping")
        group_sep = spaces[0]
    int_part, _, frac = body.partition(dec_sep) if dec_sep else (body, "", "")
    if dec_sep and (dec_sep in frac or (group_sep and group_sep in frac)):
        raise TokenError("separator inside the fraction")
    if group_sep:
        groups = int_part.split(group_sep)
        if not (1 <= len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:])):
            raise TokenError("irregular grouping")
        int_part = "".join(groups)
    if not int_part.isdigit() or (frac and not frac.isdigit()):
        raise TokenError("not a number")
    value = float(f"{int_part}.{frac}" if frac else int_part)
    return NumToken(tok, -value if neg else value, len(frac), dec_sep, group_sep, neg)


def half_ulp(t: NumToken) -> float:
    return 0.5 * 10.0 ** (-t.decimals)


def render(value: float, like: NumToken) -> str:
    """``value`` printed at ``like``'s precision, grouping and separators (fold r3 MINOR-2: source precision)."""
    neg = value < 0
    s = f"{abs(value):.{like.decimals}f}"
    int_part, _, frac = s.partition(".")
    if like.group_sep and len(int_part) > 3:
        head = len(int_part) % 3 or 3
        int_part = like.group_sep.join(
            [int_part[:head]] + [int_part[i : i + 3] for i in range(head, len(int_part), 3)]
        )
    out = int_part + (like.dec_sep + frac if like.decimals else "")
    if neg and float(s) != 0.0:
        out = ("−" if like.text[:1] == "−" else "-") + out
    return out


def tolerance(claim_tok: NumToken, truth_value: float) -> float:
    return max(REL_TOL * abs(truth_value), half_ulp(claim_tok))


def agrees(claim_tok: NumToken, truth_value: float) -> bool:
    """THE pinned J1 tolerance: the claim's displayed value agrees with the published value."""
    return abs(claim_tok.value - truth_value) <= tolerance(claim_tok, truth_value) + 1e-12


# ---- the shared state file ----------------------------------------------------------------------------------------
def load_state(p: Path | None = None) -> dict[str, Any]:
    p = p or STATE_FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_state(st: dict[str, Any], p: Path | None = None) -> None:
    """Atomic write; a PRESERVED key already on disk survives a writer whose copy lacks it."""
    p = p or STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    disk = load_state(p)
    out = dict(st)
    for k in PRESERVED_STATE_KEYS:
        if k in disk and k not in out:
            out[k] = disk[k]
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def keys_nonce(p: Path | None = None) -> str:
    """The per-run KEYS nonce (16 hex from os.urandom), created once and recorded in the state file — never in a batch file,
    never derivable from a blind path (branch r1 MINOR-2: an agent with Read only, no Glob / Bash, cannot discover it)."""
    st = load_state(p)
    n = st.get("keys_nonce")
    if not (isinstance(n, str) and re.fullmatch(r"[0-9a-f]{16}", n)):
        n = os.urandom(8).hex()
        st["keys_nonce"] = n
        save_state(st, p)
    return n


# ---- small io helpers -------------------------------------------------------------------------------------------------
def read_tsv(p: Path) -> list[dict[str, str]]:
    with open(p, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def staging_labels(staging_tsv: Path) -> dict[str, str]:
    """``{label: sha256}`` from a staging-files.tsv (filename<TAB>sha256<TAB>bytes<TAB>id, no header — the S127C shape),
    label from the cut file name ``s128f-P<n>-<a|b>.pdf`` -> ``P<n>-<a|b>``."""
    out: dict[str, str] = {}
    with open(staging_tsv, encoding="utf-8") as fh:
        for ln in fh:
            if not ln.strip():
                continue
            parts = ln.rstrip("\n").split("\t")
            m = re.search(r"s128f-(P\d)-([ab])\.pdf$", parts[0])
            if not m:
                raise ValueError(f"not a s128f cut file name: {parts[0]!r}")
            sha = parts[1]
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise ValueError(f"not a sha256: {sha!r}")
            out[f"{m.group(1)}-{m.group(2)}"] = sha
    return out


def jsonable(x: Any) -> Any:
    if isinstance(x, float):
        return round(x, 6)
    return x
