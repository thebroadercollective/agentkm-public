"""T1 LABEL KIT, pure pieces (lane s145-attrlabel, session 145; OI-1120; owner R-145-15 Q3, R-145-16; D-912).

Binding text: PLAN-ATTRNAMES-BUILD-r1.1 part B (lane s145-oi983, eval/reports/session-145/lanes/s145-oi983/), B1 (the
two rounds of reading, the planted items and the catch guard) and B3 (the labellers, the unit, the rubric, the
dispositions). Nothing here calls a model, a database or the network, and nothing dispatches a rater (LANE.05):
eval/tools/attrlabel/kit.py stages prompt FILES and lists their paths.

Reused (REV.03): the byte rule is eval/tools/gradekit/shard_budget.py ``preflight``; the transcript audit is
scripts/fa/gold/round_audit.py (which imports scripts/oi603/card/rater_kit.py's transcript half), one pass per shard,
in the shape of scripts/xc2/xc2_kit.py; the name fold is km.common.fa_fold's ``fold_view``. NEW: the rubric, the
unit renderer, the output validator, the two consolidations, the final-label table, the planted guards.

WHAT IS NOT HERE: the step rule (388 / 776, the short tail, the head claim; plan B1) is the attrkey scorer's (plan
step 2). This kit emits per-pair final labels, the counted flag and the planted-guard verdicts; it never decides a
step.

THE FINAL-LABEL TABLE (plan B1, B3). Round 1: two reads, a third on a disagreement (one UNSURE read against a
definite one is a disagreement; two UNSURE reads are UNDECIDED with no third read, D-926).
Panel: two fresh reads of the fuller unit, a third on a disagreement. Results are SAME / DIFFERENT / UNDECIDED.
  round 1      panel        final       counted   source
  SAME         (none)       SAME        no        B1
  DIFFERENT    SAME         SAME        no        B1 ("final different = first round and panel both say so")
  DIFFERENT    DIFFERENT    DIFFERENT   yes       B1
  DIFFERENT    UNDECIDED    UNDECIDED   yes       B1 ("still undecided after the panel = counted")
  UNDECIDED    SAME         SAME        no        B1 (the panel decided it; it is no longer undecided)
  UNDECIDED    DIFFERENT    UNDECIDED   yes       SILENT in the plan: resolved to the counted side (INV.04)
  UNDECIDED    UNDECIDED    UNDECIDED   yes       B1
A FILLER (round 1 SAME, shown in the panel): panel SAME -> SAME; panel DIFFERENT or UNDECIDED -> one more
independent pair of reads (B3): SAME only when BOTH say SAME, else counted (DIFFERENT when both say DIFFERENT, else
UNDECIDED). Two reads that disagree "cannot decide" (B3) and are counted.
A planted item is CAUGHT when it ends counted, never merely when a read says DIFFERENT (plan B1 "end counted").
"""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from attrkey import rule as _R

from attrlabel.schema import FIRST_ROUND_EXAMPLES, PANEL_EXAMPLES, PairRecord, Side
from km.common.fa_fold import Delta, fold_view
from km.common.jsonl import jsonl_lines

ROUND = "attrkey-t1"
AGENT_TYPE = "attrkey-labeller-opus"
AGENT_MODEL = "claude-opus-5-6"
#: the agent this type is forked from and the sha256 of its installed bytes at the fork (2026-12-01)
FORKED_FROM = "oi564-labeller-opus"
FORKED_FROM_SHA256 = "91fd316e766897d849bd505f21a589f3276f5e17425115a9f5356a97732d24ac"

LABELS = ("SAME", "DIFFERENT", "UNSURE")
CLASSES = ("qualifier", "broader_narrower", "sibling", "unrelated", "dimension_or_type")
SAME, DIFFERENT, UNSURE, UNDECIDED = "SAME", "DIFFERENT", "UNSURE", "UNDECIDED"
REASON_MAX_CHARS = 400

#: rater shards (LANE.14): the round-7 / XC2 kit's constants
BUDGET_BYTES = 160_000
MAX_PER_SHARD = 40

# ---- the planted guards (plan B1 "PLANTED ITEMS AND THE CATCH GUARD", B3 DISPOSITIONS) ----
# the numbers are attrkey's rule.py's (the verdict of record), imported so the two cannot drift (D-937 m4)
PLANTED_DIFF_PER_BLOCK = _R.PLANTED_DIFFERENT_STEP  # 40
PLANTED_SAME_PER_STEP = _R.PLANTED_SAME_STEP  # 10, on a step's FIRST reading
CATCH_FLOOR = (
    _R.GUARD_FLOOR
)  # 0.85 (rule.CATCH_FLOOR, 0.90, is the sizes' assumption, not this guard)
#: first block: fewer than 34 of 40 counted = NO READING; after a top-up, pooled: fewer than 68 of 80 (guard_need)
FIRST_BLOCK_MIN = math.ceil(CATCH_FLOOR * PLANTED_DIFF_PER_BLOCK - 1e-9)
POOLED_MIN = math.ceil(CATCH_FLOOR * 2 * PLANTED_DIFF_PER_BLOCK - 1e-9)
#: 2 or more of a step's 10 planted "same" items counted = NO READING; a single one is recorded and reported
SAME_COUNTED_VOID = _R.PLANTED_SAME_VOID  # 2

#: kinds of a unit in the private manifest (never rendered)
KIND_REAL, KIND_PLANTED_DIFF, KIND_PLANTED_SAME = "real", "planted_diff", "planted_same"
PLANTED_KINDS = frozenset({KIND_PLANTED_DIFF, KIND_PLANTED_SAME})

#: the fold every NAME COMPARISON in the kit uses (collision checks only; a displayed name is never folded):
#: NFKC (full-width forms, presentation forms), every format character (Cf: ZWSP, ZWNJ, ZWJ, WORD JOINER, BOM, LRM,
#: RLM, ALM, bidi controls, soft hyphen) removed, then km.common.fa_fold F0 (Arabic yeh / kaf to Persian, tatweel,
#: Arabic marks) and a delta that drops ZWNJ and every whitespace codepoint (NBSP, U+3000, NEL, U+2028 ...), folds
#: Persian / Arabic-Indic digits to ASCII and casefolds.
_NAME_DELTA = Delta(zwnj="delete", drop_whitespace=True, digit_fold=True, casefold=True)


#: hyphen and minus variants folded to "-" by name_key (review nit): U+2010, U+2011, U+2012, U+2013, U+2212, U+FE63
_DASHES = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2212\ufe63"})


class KitRefused(RuntimeError):
    """A staging or resolution input the kit refuses (nothing written)."""


def h(*parts: object) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def name_key(name: str) -> str:
    """The comparison key of a property name (C1, EVAL.03): names that differ only by case, spacing, zero-width or
    format characters, Arabic / Persian letter variants, digit shapes or full-width forms get the same key."""
    s = unicodedata.normalize("NFKC", name).translate(_DASHES)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    return fold_view(s, _NAME_DELTA)[0]


def pair_key(rec: PairRecord) -> tuple[str, str, str]:
    return (rec.lang, name_key(rec.row.name), name_key(rec.key.name))


# ------------------------------------------------------------------------------------------------ rendering
#: codepoints that could break a unit's line framing; shown as a visible escape, never dropped. Format characters
#: (ZWNJ and the rest) are NOT here: they are part of a name and are shown as stored.
_BREAKS = frozenset(
    {"\n", "\r", "\t", "\x0b", "\x0c", "\x85", "\u2028", "\u2029", "\x1c", "\x1d", "\x1e"}
)


def display(text: str) -> str:
    """A field as shown: byte-identical except line breaks and C0 / C1 control characters, which become a visible
    ``\\uXXXX`` (one unit's text can never forge another unit's frame)."""
    return "".join(
        f"\\u{ord(ch):04x}" if (ch in _BREAKS or unicodedata.category(ch) == "Cc") else ch
        for ch in text
    )


def _side_lines(tag: str, side: Side, n_examples: int) -> list[str]:
    lines = [
        f"PROPERTY {tag}",
        f"  name: {display(side.name)}",
        f"  language: {display(side.language)}",
        f"  value type: {display(side.value_type)}",
        f"  dimension: {display(side.dimension) if side.dimension else '-'}",
        "  example facts (thing: value):",
    ]
    lines += [f"    - {display(e.entity)}: {display(e.value)}" for e in side.examples[:n_examples]]
    return lines


def render_unit(uid: str, rec: PairRecord, panel: bool) -> str:
    """One unit as the rater sees it: PROPERTY A = the foreign row, PROPERTY B = the English key (plan B3: the names,
    languages, value types, dimensions and up to five example facts a side; the check panel shows the draw's fuller
    sides, up to twenty). Only the whitelisted fields of the record exist (schema.PairRecord drops the rest), so no
    score, method, split, stratum, proposal, kind or pair id can be shown."""
    if panel:
        row, key, n = rec.row_full, rec.key_full, PANEL_EXAMPLES
    else:
        row, key, n = rec.row, rec.key, FIRST_ROUND_EXAMPLES
    lines = [f"=== UNIT {uid} ==="]
    lines += _side_lines("A", row, n)
    lines += _side_lines("B", key, n)
    lines.append(f"=== END UNIT {uid} ===")
    return "\n".join(lines) + "\n\n"


def uid_for(seed: str, sid: str, read: str, base: str) -> str:
    """A unit id fresh per shard and read: the same pair never carries the same id twice in a round."""
    return "u" + h(seed, "uid", sid, read, base)[:12]


def shard_order(
    seed: str, sid: str, units: Sequence[Mapping[str, Any]]
) -> tuple[list[Mapping[str, Any]], int]:
    """One shard's order (plan B1: planted items "in a block at the front (LANE.14) and a second seeded block inside
    the shard"): the first half of the shard's planted units at the front, then the other units in a seeded order
    with the second half inserted as ONE contiguous block at a seeded position. Returns the order and the size of
    the front block (the canaries of shard_budget.preflight)."""

    def key(u: Mapping[str, Any]) -> str:
        return h(seed, "order", sid, u["base"])

    planted = sorted((u for u in units if u["kind"] in PLANTED_KINDS), key=key)
    body = sorted((u for u in units if u["kind"] not in PLANTED_KINDS), key=key)
    front, inner = planted[: (len(planted) + 1) // 2], planted[(len(planted) + 1) // 2 :]
    if inner:
        at = int(h(seed, "inner", sid), 16) % (len(body) + 1)
        body = [*body[:at], *inner, *body[at:]]
    return [*front, *body], len(front)


def build_prompt(sid: str, n_units: int, rubric: str, rubric_sha: str, units: str, out: str) -> str:
    """The rater's whole task text. The same words for every wave (round 1, third reads, panel, filler re-reads):
    only the shard id, the count and the paths differ, so no prompt says which wave it is."""
    return (
        f"T1 property-name labels, shard {sid} ({n_units} units). Agent type {AGENT_TYPE}.\n"
        "Every path below is absolute. This file is your whole task; the rubric file it names is your whole instrument.\n\n"
        f"RUBRIC FILE: {rubric} sha256 {rubric_sha}\n"
        f"INPUT FILE (Read it, all of it, in parts if it is long): {units}\n"
        f"OUTPUT FILE (Write exactly this path, {n_units} lines): {out}\n\n"
        "1. Read the RUBRIC file and follow it exactly.\n"
        "2. Read the INPUT file, your ONE input: units, each two property names with their languages, value types,\n"
        "   dimensions and example facts. Label every unit by the rubric from its own two properties only.\n"
        "3. Write exactly ONE file, at the OUTPUT path, with the Write tool: JSONL only (one JSON object per line, no\n"
        f"   markdown, no code fence), one line per unit ({n_units} lines), keys exactly\n"
        '   {"unit", "label", "class", "reason"} as the rubric\'s OUTPUT section states. The unit id is the text after\n'
        '   "=== UNIT " on the unit\'s first line.\n'
        "4. Tools: Read (only the rubric and the input file) and Write (only the output file). No other tool: no search,\n"
        "   no command, no advisor, no web.\n"
        "5. Reply with COUNTS ONLY: units labelled, SAME, DIFFERENT, UNSURE. No unit ids, no labels per unit, no text\n"
        "   from the input.\n"
    )


# ------------------------------------------------------------------------------------------------ outputs
def parse_output(text: str) -> list[Any]:
    """The rater's output lines. A JSONL row ends at LF only (km.common.jsonl: a U+2028 or NEL inside a reason never
    splits a row); a trailing CR is dropped (CRLF reads as LF); ONE leading BOM of the file is dropped (an editor
    artefact, never part of a row). A line that is not JSON is kept as a marker so the validator refuses it."""
    if text.startswith("\ufeff"):
        text = text[1:]
    out: list[Any] = []
    for i, line in enumerate(jsonl_lines(text), 1):
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append({"__bad_json_line__": i})
    return out


OUT_KEYS = frozenset({"unit", "label", "class", "reason"})


def validate_output(
    recs: Sequence[Any], uids: Sequence[str]
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """(uid -> the read's record, STRUCTURAL problems). Any problem refuses the shard's read (a fresh dispatch): a bad
    line, a wrong key set, a value outside the rubric's lists, a class that does not fit the label, a missing / extra /
    repeated unit. Matching is EXACT on purpose: a unit id is ASCII hex the kit wrote, and a label is one of three
    words, so a unit id or label carrying a BOM, ZWSP, NBSP or any other added codepoint, or another case, is refused,
    never folded into a match (C1: the refusal is pinned by test, so it is never silent). Problems never carry a
    unit id or any text."""
    probs: list[str] = []
    got: dict[str, dict[str, Any]] = {}
    want = set(uids)
    for i, r in enumerate(recs, 1):
        if not isinstance(r, dict) or "__bad_json_line__" in r:
            probs.append(f"line {i}: not a JSON object")
            continue
        if frozenset(r) != OUT_KEYS:
            probs.append(
                f"line {i}: {len(set(map(str, r)) - OUT_KEYS)} unexpected and "
                f"{len(OUT_KEYS - set(map(str, r)))} missing key(s) (want {sorted(OUT_KEYS)})"
            )
            continue
        u = r["unit"]
        if not isinstance(u, str) or u not in want:
            probs.append(f"line {i}: unit not in this shard")
            continue
        if u in got:
            probs.append(f"line {i}: unit repeated")
            continue
        if not isinstance(r["reason"], str) or len(r["reason"]) > REASON_MAX_CHARS:
            probs.append(f"line {i}: reason is not a short text")
            continue
        lab, cls = r["label"], r["class"]
        if lab not in LABELS:
            probs.append(f"line {i}: label not in {LABELS}")
            continue
        if lab == DIFFERENT and cls not in CLASSES:
            probs.append(f"line {i}: a DIFFERENT label needs one class of {CLASSES}")
            continue
        if lab != DIFFERENT and cls is not None:
            probs.append(f"line {i}: class must be null unless the label is DIFFERENT")
            continue
        got[u] = {"label": lab, "class": cls, "reason": r["reason"]}
    missing = want - set(got)
    if missing:
        probs.append(f"{len(missing)} unit(s) missing")
    return got, probs


# ------------------------------------------------------------------------------------------------ consolidation
def needs_third(a: str, b: str, *, first_round: bool) -> bool:
    """A third read on a disagreement, in round 1 and in the panel. Round 1's "a third on 'unsure'" (plan B1) applies
    when exactly ONE read is UNSURE (that is a disagreement); two UNSURE reads go straight to the panel as UNDECIDED,
    because a third read could not change that result (review m4; controller ruling D-926). ``first_round`` is kept
    for the call sites' clarity: both rounds now share the rule."""
    del first_round
    return a != b


def consolidate(a: str, b: str, third: str | None, *, first_round: bool) -> str:
    """SAME / DIFFERENT / UNDECIDED from two reads and the third when one was owed. A result needs two reads that
    agree on SAME or DIFFERENT; anything else is UNDECIDED (never guessed). Refuses a missing owed third read."""
    for x in (a, b, *([third] if third is not None else [])):
        if x not in LABELS:
            raise KitRefused(f"a read label outside {LABELS}")
    if not needs_third(a, b, first_round=first_round):
        return a if a != UNSURE else UNDECIDED
    if third is None:
        raise KitRefused("a third read is owed and missing")
    votes = Counter((a, b, third))
    for lab in (SAME, DIFFERENT):
        if votes[lab] >= 2:
            return lab
    return UNDECIDED


#: (round 1, panel) -> final; the module docstring's table, one row per cell
FINAL_TABLE: Mapping[tuple[str, str | None], str] = {
    (SAME, None): SAME,
    (DIFFERENT, SAME): SAME,
    (DIFFERENT, DIFFERENT): DIFFERENT,
    (DIFFERENT, UNDECIDED): UNDECIDED,
    (UNDECIDED, SAME): SAME,
    (UNDECIDED, DIFFERENT): UNDECIDED,
    (UNDECIDED, UNDECIDED): UNDECIDED,
}


def final_label(round1: str, panel: str | None) -> str:
    """The final label of a flagged or unflagged pair (not a filler: see ``filler_final``)."""
    try:
        return FINAL_TABLE[(round1, panel)]
    except KeyError:
        raise KitRefused(
            "no final label for this (round 1, panel) pair: a flagged pair needs its panel, a SAME pair has none"
        ) from None


def filler_final(panel: str, rereads: tuple[str, str] | None) -> str:
    """A round-1 SAME pair shown in the panel as a filler (plan B1, B3)."""
    if panel == SAME:
        if rereads is not None:
            raise KitRefused("a filler the panel called SAME has no re-read")
        return SAME
    if panel not in (DIFFERENT, UNDECIDED):
        raise KitRefused("a panel result outside SAME / DIFFERENT / UNDECIDED")
    if rereads is None:
        raise KitRefused("a filler the panel did not call SAME needs its pair of re-reads")
    a, b = rereads
    if a not in LABELS or b not in LABELS:
        raise KitRefused(f"a read label outside {LABELS}")
    if a == b == SAME:
        return SAME
    if a == b == DIFFERENT:
        return DIFFERENT
    return UNDECIDED


def counted(final: str) -> bool:
    """A pair counts against the method when its final label is DIFFERENT or it is still UNDECIDED (plan B1)."""
    if final not in (SAME, DIFFERENT, UNDECIDED):
        raise KitRefused("a final label outside SAME / DIFFERENT / UNDECIDED")
    return final != SAME


# ------------------------------------------------------------------------------------------------ guards
def guard_need(planted_different: int) -> int:
    """The fewest planted "different" items that must end counted among that many (34 of 40, 68 of 80)."""
    return _R.guard_need(planted_different)


Planted = _R.Planted
"""(planted "different" items read, how many of them ended counted, planted "same" items READ, how many of THEM
ended counted), pooled over the blocks of one reading: the 4-tuple attrkey's scorer reads (eval/tools/attrkey/rule.py
``step_verdict`` ``planted1`` / ``planted2``; D-937 m4)."""


def planted_guard(first: Planted, topup: Planted | None = None) -> dict[str, Any]:
    """The step's planted guards, sequential as written (plan B1, FOLD-ATTRBUILD-r1 L6; B3 DISPOSITIONS), in the
    same cases and order as attrkey's rule.step_verdict, which is the VERDICT OF RECORD (pinned case for case by
    tests/unit/eval_tools/test_attrlabel_guard_pin.py); this is the kit's early reading of the same lines (e.g.
    before a top-up is bought):
    (1) fewer than 40 planted "different" items read = NO READING;
    (2) fewer than 10 planted "same" items read in the FIRST reading = NO READING (a top-up carries none, D-926);
    (3) the first reading: fewer than guard_need(n) counted (34 of 40) = NO READING, whatever follows;
    (4) 2 or more planted "same" items counted = NO READING (gross false alarms); one is reported;
    (5) only when a NEEDED top-up was read (tail2 and / or head2, pooled): it too carries 40 or more different, the
        pooled count meets guard_need (68 of 80), and the planted "same" items counted over both stay under 2; its
        planted-same-read slot is not checked. The caller passes a top-up only when the rule needs one (the rule
        ignores a top-up it does not need)."""
    for n, caught, same_read, same in (first, *([topup] if topup is not None else [])):
        if min(n, caught, same_read, same) < 0 or caught > n:
            raise KitRefused("a planted count outside 0..n")
    n1, c1, r1, s1 = first
    reasons: list[str] = []
    if n1 < PLANTED_DIFF_PER_BLOCK:
        reasons.append(f"fewer than {PLANTED_DIFF_PER_BLOCK} planted different items were read")
    elif r1 < PLANTED_SAME_PER_STEP:
        reasons.append(f"fewer than {PLANTED_SAME_PER_STEP} planted same items were read")
    elif c1 < guard_need(n1):
        reasons.append(f"first block: {c1} of {n1} caught < {guard_need(n1)}")
    elif s1 >= SAME_COUNTED_VOID:
        reasons.append(f"planted same: {s1} counted >= {SAME_COUNTED_VOID}")
    elif topup is not None:
        n2, c2, _, s2 = topup
        if n2 < PLANTED_DIFF_PER_BLOCK:
            reasons.append(
                f"fewer than {PLANTED_DIFF_PER_BLOCK} planted different items in the top-up"
            )
        elif c1 + c2 < guard_need(n1 + n2):
            reasons.append(f"pooled: {c1 + c2} of {n1 + n2} caught < {guard_need(n1 + n2)}")
        elif s1 + s2 >= SAME_COUNTED_VOID:
            reasons.append(
                f"planted same: {s1 + s2} counted over both blocks >= {SAME_COUNTED_VOID}"
            )
    same_total = s1 + (topup[3] if topup is not None else 0)
    return {
        "verdict": "NO_READING" if reasons else "OK",
        "reasons": reasons,
        "planted1": list(first),
        "planted2": None if topup is None else list(topup),
        "same_reported": same_total == 1,
    }


def c3_reading(good_counted: int, good_n: int, bad_counted: int, bad_n: int) -> dict[str, Any]:
    """Card field C3 (plan B4): the known-good list (40 'same' by construction) must read 0 counted (PASS); the
    known-bad list (30 'same' + 10 known-different near misses) must read 3 or more counted (FAIL). Either one off
    stops the spend and goes to the owner (EVAL.32)."""
    good_ok = good_counted == 0
    bad_ok = bad_counted >= 3
    return {
        "known_good": {
            "n": good_n,
            "counted": good_counted,
            "reads": "PASS" if good_ok else "NOT PASS",
        },
        "known_bad": {
            "n": bad_n,
            "counted": bad_counted,
            "reads": "FAIL" if bad_ok else "NOT FAIL",
        },
        "separates": good_ok and bad_ok,
        "stop_the_spend": not (good_ok and bad_ok),
    }
