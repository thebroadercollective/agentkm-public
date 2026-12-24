"""W1 C0 calibration — shared, PURE helpers for the M3 scripts (OI-487, lane M; session 109 row 1).

Every statistic the PREREG names lives here once: the Wilson lower bound, Cohen's kappa, the pinned bar
formula, the binary collapse of a label, the scoring unit of a pair (cell key + population), the label enums,
and the file readers with sha256. The scripts (merge_labels, ceiling, fit_bands, arms, freeze_cosines,
judge_input, read_calibration) import these; the PREREG and bars.toml are read, never edited, here.

Nothing here calls a model or a database.
"""

from __future__ import annotations

import hashlib
import json
import math
import tomllib
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

Z95 = 1.959964

#: the enums a labeller / adjudicator may write, per field (dispatch_label.txt); None = JSON null
SAME_FACT = ("SAME", "PARTIAL", "DIFFERENT", "CANNOT_TELL")
YNQ = ("Y", "N", "?")
FIELDS = {
    "fact_match": ("same_fact", "entity_same_referent", "attribute_same_property", "value_same"),
    "attribute_identity": ("attribute_same_property", "entity_same_referent"),
}
#: the component whose binary collapse is the cell's PRIMARY label (B0 agreement, every bar)
PRIMARY = {"fact_match": "same_fact", "attribute_identity": "attribute_same_property"}

POS, NEG, EXCL = "POS", "NEG", "EXCL"

#: the pinned bar formula, verbatim as bars.toml must carry it (a different string REFUSES: the scripts
#: implement exactly one formula and must not silently read another)
BAR_FORMULA = "max(0.85, min(0.90, a - 0.05))"


class CalibError(ValueError):
    """A named refusal of a calibration script (bad input, a broken pin, a forbidden read)."""


# ------------------------------------------------------------------------------------ io


def sha256_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def read_jsonl(p: Path) -> list[dict]:
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def read_jsonl_dir(d: Path) -> list[tuple[str, int, dict]]:
    """(file name, line number, row) for every row of every *.jsonl in ``d``, in file-name order."""
    out: list[tuple[str, int, dict]] = []
    files = sorted(Path(d).glob("*.jsonl"))
    if not files:
        raise CalibError(f"{d}: no *.jsonl files")
    for f in files:
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    out.append((f.name, n, json.loads(line)))
                except json.JSONDecodeError as e:
                    raise CalibError(f"{f.name}:{n}: not JSON ({e})") from e
    return out


def write_jsonl(p: Path, rows: Iterable[dict]) -> str:
    p.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    p.write_text(body, encoding="utf-8")
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


#: every [inputs] key bars.toml may carry, each READ by these scripts (Fable r1 MAJOR-2: a key the code does not read
#: is a pin that does not bind — load_bars refuses it)
INPUT_KEYS = frozenset(
    {
        "gated_reading",
        "positive_label_fact_match",
        "negative_labels_fact_match",
        "excluded_labels",
        "max_excluded_share",
        "wilson_z",
        "wilson_n",
        "ai_positive_components",
    }
)
#: the [inputs] values the scripts implement exactly one way; any other value refuses
FIXED_INPUTS = {
    "gated_reading": "stratified_heldout",
    "wilson_n": "distinct_split_units_when_smaller",
}


def _require_revision1_keys(bars: dict) -> None:
    """PREREG revision 1 (session 109): the keys the scripts read for R-109-35 / E-3 / E-6 / E-7 must be PRESENT and
    valid — a code default never stands in for a pre-registered value (Fable r2 NIT-2)."""

    def need(sec: str, key: str, ok, what: str) -> None:
        v = bars.get(sec, {}).get(key, None)
        if v is None or not ok(v):
            raise CalibError(f"bars.toml [{sec}].{key} = {v!r}: must be {what}")

    for sec in ("b1_match_precision", "b2_nomatch_predictive_value"):
        need(sec, "pooling", lambda v: v in ("population", "cell"), '"population" or "cell"')
        need(sec, "per_language_point_check", lambda v: isinstance(v, bool), "a boolean")
    arms = set(bars.get("b4_arm_separation", {}).get("arms", []))
    need(
        "b4_arm_separation",
        "arms_by_population",
        lambda v: isinstance(v, dict) and all(set(x) <= arms for x in v.values()),
        "a table of arm lists, each a subset of [b4_arm_separation].arms",
    )
    need(
        "b5_judge",
        "false_accept_scope",
        lambda v: v in ("pooled", "per_arm"),
        '"pooled" or "per_arm"',
    )
    need(
        "b5_judge",
        "false_accept_min_judged_per_arm",
        lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1,
        "an integer >= 1",
    )
    need("fit", "label", lambda v: v in ("collapse", "component"), '"collapse" or "component"')


def load_bars(path: Path) -> tuple[dict, str]:
    raw = Path(path).read_bytes()
    bars = tomllib.loads(raw.decode("utf-8"))
    inp = bars.get("inputs", {})
    unread = sorted(set(inp) - INPUT_KEYS)
    if unread:
        raise CalibError(f"bars.toml [inputs] carries key(s) no script reads: {unread}")
    for k, want in FIXED_INPUTS.items():
        if k in inp and inp[k] != want:
            raise CalibError(
                f"bars.toml [inputs].{k} = {inp[k]!r}; the scripts implement only {want!r}"
            )
    if "wilson_z" in inp and abs(float(inp["wilson_z"]) - Z95) > 1e-6:
        raise CalibError(
            f"bars.toml [inputs].wilson_z = {inp['wilson_z']}; the scripts implement {Z95}"
        )
    _require_revision1_keys(bars)
    sets = [
        set(inp.get(k, []))
        for k in ("positive_label_fact_match", "negative_labels_fact_match", "excluded_labels")
    ]
    if (sets[0] & sets[1]) or (sets[0] & sets[2]) or (sets[1] & sets[2]):
        raise CalibError(
            "bars.toml [inputs]: a same_fact label sits in two of positive / negative / excluded"
        )
    for sec in ("b1_match_precision", "b2_nomatch_predictive_value"):
        got = bars.get(sec, {}).get("formula")
        if got != BAR_FORMULA:
            raise CalibError(
                f"bars.toml [{sec}].formula {got!r} != the implemented {BAR_FORMULA!r}"
            )
    return bars, hashlib.sha256(raw).hexdigest()


# ------------------------------------------------------------------------------- statistics


def wilson_lb(k: int, n: int, z: float = Z95) -> float:
    """Wilson score 95 % LOWER bound of k/n; 0.0 at n == 0 (no evidence is never a pass)."""
    if n <= 0:
        return 0.0
    if not 0 <= k <= n:
        raise CalibError(f"wilson_lb: k={k} outside 0..{n}")
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - r) / d


def cohen_kappa(pairs: Sequence[tuple[str, str]]) -> float | None:
    """Cohen's kappa of two raters over the same items (any category set). None when there are no items or
    chance agreement is 1 (both raters constant on the same category — kappa is undefined, never 'perfect')."""
    n = len(pairs)
    if n == 0:
        return None
    po = sum(1 for a, b in pairs if a == b) / n
    cats = {c for ab in pairs for c in ab}
    pe = sum(
        (sum(1 for a, _ in pairs if a == c) / n) * (sum(1 for _, b in pairs if b == c) / n)
        for c in cats
    )
    if pe >= 1.0:
        return None
    return (po - pe) / (1 - pe)


def raw_agreement(pairs: Sequence[tuple[str, str]]) -> float | None:
    return (sum(1 for a, b in pairs if a == b) / len(pairs)) if pairs else None


def bar_value(a: float | None) -> float:
    """The pinned formula max(0.85, min(0.90, a - 0.05)); an unknown agreement takes the 0.85 floor's
    STRICTER side (0.90) — a missing ceiling never lowers a bar."""
    if a is None:
        return 0.90
    return max(0.85, min(0.90, a - 0.05))


def wilson_n(pairs: Sequence[dict]) -> int:
    """r1 M-1: the number of DISTINCT split units among the counted pairs when that is smaller than the pair
    count (conservative)."""
    return min(len(pairs), len({p["split_unit"] for p in pairs}))


def require_all_heldout(pairs: Sequence[dict]) -> None:
    """PREREG-w1-matcher revision 2 §2 departure (session-117 lane R1 PLAN R1.1 (c) TOOLING (2)): a C1 pack is ALL
    held-out (S has no band to fit, so it has no dev half). Without this door a pack carrying any dev pair would have
    that part silently dropped by the held-out filters. Canaries included: every pair must say ``heldout``."""
    bad = [p["pair_id"] for p in pairs if p.get("split") != "heldout"]
    if bad:
        raise CalibError(
            f"--all-heldout: the pack carries {len(bad)} non-held-out pair(s) (first {sorted(bad)[0]}); "
            "a C1 pack is all held-out"
        )


# --------------------------------------------------------------------------------- labels


def collapse(task: str, label: dict | None, bars: dict) -> str:
    """The binary collapse the PREREG pins: POS / NEG / EXCL.

    fact_match: same_fact in [inputs].positive_label_fact_match -> POS, in negative_labels_fact_match -> NEG, in
    excluded_labels (CANNOT_TELL) -> EXCL, anything else REFUSES. attribute_identity: the components in
    [inputs].ai_positive_components (default: attribute_same_property only — the DRAFT's rule) — all Y -> POS,
    any N -> NEG, otherwise EXCL."""
    if label is None:
        return EXCL
    inp = bars.get("inputs", {})
    if task == "fact_match":
        v = label.get("same_fact")
        if v in inp.get("positive_label_fact_match", ["SAME"]):
            return POS
        if v in inp.get("negative_labels_fact_match", ["DIFFERENT", "PARTIAL"]):
            return NEG
        if v in inp.get("excluded_labels", ["CANNOT_TELL", "?"]) or v is None:
            return EXCL
        raise CalibError(
            f"same_fact {v!r} is in none of bars.toml's positive / negative / excluded label sets"
        )
    if task == "attribute_identity":
        comps = inp.get("ai_positive_components", ["attribute_same_property"])
        vals = [label.get(c) for c in comps]
        if any(v == "N" for v in vals):
            return NEG
        if all(v == "Y" for v in vals):
            return POS
        return EXCL
    raise CalibError(f"unknown task {task!r}")


def component_collapse(label: dict | None, component: str) -> str:
    """A component's own Y/N as POS/NEG ('?' or absent -> EXCL); the [fit].label = "component" rule."""
    v = (label or {}).get(component)
    return POS if v == "Y" else NEG if v == "N" else EXCL


def validate_label(row: dict, task: str) -> None:
    """Refuse any value outside the rubric's enums (dispatch_label.txt)."""
    fields = FIELDS.get(task)
    if fields is None:
        raise CalibError(f"pair {row.get('pair_id')}: unknown task {task!r}")
    for f in fields:
        v = row.get(f)
        ok = SAME_FACT if f == "same_fact" else YNQ
        if v not in ok:
            raise CalibError(f"pair {row.get('pair_id')}: {f}={v!r} not in {ok}")
    if task == "attribute_identity":
        for f in ("same_fact", "value_same"):
            if row.get(f) is not None:
                raise CalibError(
                    f"pair {row.get('pair_id')}: {f} must be null for attribute_identity"
                )


def label_of(row: dict, task: str) -> dict:
    return {f: row.get(f) for f in FIELDS[task]}


# ---------------------------------------------------------------------------- scoring units


def scoring_unit(pair: dict, bars: dict) -> tuple[str, str]:
    """(cell key, population) a pair is scored under.

    An AI-X pair's cell key is ALWAYS "<cell>|<half>" (the two halves are different populations: a cell must never mix
    policies — session-109 r2 finding: the draft keyed both halves to one cell and scored them under the first pair's
    policy). Its population is [scoring].policy_by_half[half] when bars.toml carries the map, else the population the
    draw recorded (draw.py records X / A per half since the session-109 re-draw)."""
    by_half = bars.get("scoring", {}).get("policy_by_half")
    half = (pair.get("extra") or {}).get("half")
    if half:
        if by_half:
            if half not in by_half:
                raise CalibError(
                    f"pair {pair['pair_id']}: half {half!r} not in [scoring].policy_by_half"
                )
            return f"{pair['cell']}|{half}", str(by_half[half])
        return f"{pair['cell']}|{half}", str(pair["population"])
    return str(pair["cell"]), str(pair["population"])


def jsonable(x: Any) -> Any:
    if isinstance(x, float):
        return round(x, 6)
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [jsonable(v) for v in x]
    return x


# ------------------------------------------------------------------------ frozen cosines


def resolve_embedder(
    cosines: Path | None, no_cosines: bool, expected_sha256: str | None = None
) -> FrozenEmbedder | None:
    """``--cosines FILE`` (the frozen tier-2 input) XOR ``--no-cosines`` (PREREG-w1-matcher revision 2: the S-only
    C1 read needs no embedder — session-117 lane R1 probe p08). Exactly one is required; neither / both refuse. The
    no-cosines mode returns None, and every scorer that receives None refuses a pinned band it would consult
    (scoring.refuse_no_cosines_with_a_band)."""
    if no_cosines and cosines is not None:
        raise CalibError("--cosines and --no-cosines are exclusive")
    if not no_cosines and cosines is None:
        raise CalibError("one of --cosines FILE or --no-cosines is required")
    if no_cosines or cosines is None:
        return None
    return FrozenEmbedder(cosines, expected_sha256)


class FrozenEmbedder:
    """The Embedder protocol over a FROZEN cosine file (freeze_cosines.py): the fit and the read never embed.

    A label pair not in the file RAISES (never a silent live call, never a default): the frozen file is the
    instrument's tier-2 input, pinned by sha256 like the pack."""

    def __init__(self, path: Path, expected_sha256: str | None = None) -> None:
        raw = Path(path).read_bytes()
        got = hashlib.sha256(raw).hexdigest()
        if expected_sha256 is not None and got != expected_sha256:
            raise CalibError(f"{path}: sha256 {got} != pinned {expected_sha256}")
        self.sha256 = got
        self._c: dict[tuple[str, str], float] = {}
        roots = set()
        for line in raw.decode("utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if "root" in r and "a" not in r:
                roots.add(str(r["root"]))
                continue
            self._c[(r["a"], r["b"])] = float(r["cos"])
        if len(roots) != 1:
            raise CalibError(f"{path}: expected exactly one root header line, got {sorted(roots)}")
        self.root = roots.pop()

    def cosine(self, a: str, b: str) -> float:
        if (a, b) in self._c:
            return self._c[(a, b)]
        if (b, a) in self._c:
            return self._c[(b, a)]
        raise CalibError(f"frozen cosines: no entry for ({a!r}, {b!r})")
