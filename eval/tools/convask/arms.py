"""The conversational-Ask arms (DESIGN §11; plan §5 "Arms").

LIVE arms call the model plane through the driver:

* ``conv`` — every scripted turn through ``km.conversation.turn.run_turn`` in ONE conversation, then (Card B) a
  Consolidate turn when the item carries ``consolidate``;
* ``isolation`` — every turn's user text through ``km.retrieval.ask.run_ask`` single-shot (today's behaviour): the
  known-worse arm of Card A's headline (DESIGN §11).

DERIVED arms never call a model: they are planted in the conv arm's REAL delivered outputs (R-139-13: known-worse =
synthesized outputs, never a corrupted model input):

* ``planted-omission`` — cited statements removed (completeness's (d), Card A and Card B);
* ``planted-unsupported`` — an invented sentence cited to a real source is added after a cited statement
  (faithfulness's (d), R-139-13);
* ``concatenation`` — Card B only: the "consolidation" is the turns' answers joined in order (duplicate / organisation
  / corrections (d); its completeness is the NO-LOSS floor, DESIGN §11 Card B).

The planters reuse the statement walk of ``kmeval.degrade.degrade_generate`` (same statement regex, list / heading /
table lead handling, "never lose the last cited statement") but fix ONE failure mode per arm, so each arm is the
(d) case of exactly one metric. planted-omission / planted-unsupported plant EXACT-COUNT per arm population (one
arm, task and repeat: exactly round(share x its cited statements) hit, :func:`allocate_hits` + :func:`plant_at`,
armfix r1 finding 1) at :data:`PLANT_SHARE`; deterministic in (markdowns, share, seed, arm, task, repeat).

CARD-NAMED ARMS (lane ARMS, R-141-9; Card A = TEST-CARD-followup.md §2, Card B = TEST-CARD-consolidate.md §2). Each
plants the failure its card row's (d) column names, at the card's share (never ``severity``), so the card's worst-case
argument (the real arm perfect) lands on the FAIL side of that row's gate:

* JUDGED (the judge reads them; they cost judge calls, :func:`convask.cost.judge_units_per_run`):

  * ``planted-duplicate`` — Card B B2-dup: :data:`DUPLICATE_SHARE` of a REAL consolidation's cited statements repeated
    verbatim in ANOTHER section of the same document (:func:`plant_duplicate`); consolidate units;
  * ``raw-user-text`` — Card A A4: the conv interpretation with its standalone query replaced by the raw user text (what
    isolation searches with), on the follow-up types of :data:`DERIVED_TYPES` only; interpretation units;
  * ``planted-ignored-correction`` — Card B B3 (R-141-13): in a REAL consolidation of an item that carries corrections,
    the statement(s) carrying the corrected fact are DELETED and the superseded content kept
    (:func:`derive_ignored_correction`); consolidate units, only for items with a correction;
  * ``previous-answer`` — Card A A8 (R-141-16): each CONV topic-switch answer replaced by the conv answer of the
    PREVIOUS turn of the same conversation (history pollution planted in real outputs, :func:`derive_previous_answer`);
    answer units on the ``topic_switch`` type only;

* DETERMINISTIC (no judge, no model: planted into copies of the conv arm's TURN RECORDS, :func:`derive_records`):

  * ``planted-kind`` — Card A A3: :data:`KIND_SHARE` of the follow-up records' interpretation kinds set to a kind that
    is neither the expected nor the current one;
  * ``stripped-focus`` — Card A A5: the gold focus number removed from the cited set of :data:`FOCUS_SHARE` of the
    expected drill-downs that have a live focus number;
  * ``planted-history-number`` — Card A A6: a history-only number (seen earlier in the conversation, not delivered in
    this turn) added to the first draft's unresolved refs of :data:`HISTORY_NUMBER_SHARE` of the follow-up records;
  * ``planted-number`` — Card A A7 and Card B B5: a fresh number (outside every number the record knows) added to
    :data:`NUMBER_SHARE` of the reshape first drafts (A7) and, separately, of the consolidation first-draft PIECES (B5).

A deterministic arm picks its planted units at the population level: exactly ``ceil(share x population)`` of the
gate's population per repeat, a seeded sample (:func:`rng_for` keyed by arm and repeat), so the planted share is exact,
not a Bernoulli draw that could fall short of the card's share on a small n.
"""

from __future__ import annotations

import copy
import math
import random
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

ARM_CONV = "conv"
ARM_ISOLATION = "isolation"
ARM_PLANTED_OMISSION = "planted-omission"
ARM_PLANTED_UNSUPPORTED = "planted-unsupported"
ARM_CONCATENATION = "concatenation"

# card-named arms (module doc "CARD-NAMED ARMS")
ARM_PLANTED_DUPLICATE = "planted-duplicate"
ARM_RAW_USER_TEXT = "raw-user-text"
ARM_PLANTED_KIND = "planted-kind"
ARM_STRIPPED_FOCUS = "stripped-focus"
ARM_PLANTED_HISTORY_NUMBER = "planted-history-number"
ARM_PLANTED_NUMBER = "planted-number"
ARM_PLANTED_IGNORED_CORRECTION = "planted-ignored-correction"
ARM_PREVIOUS_ANSWER = "previous-answer"

LIVE_ARMS: tuple[str, ...] = (ARM_CONV, ARM_ISOLATION)
#: The derived arms the JUDGE reads (the legacy three first, in their original order).
JUDGED_DERIVED_ARMS: tuple[str, ...] = (
    ARM_PLANTED_OMISSION,
    ARM_PLANTED_UNSUPPORTED,
    ARM_CONCATENATION,
    ARM_PLANTED_DUPLICATE,
    ARM_RAW_USER_TEXT,
    ARM_PLANTED_IGNORED_CORRECTION,
    ARM_PREVIOUS_ANSWER,
)
#: The derived arms read by deterministic metrics only (turn records; no judge, no model).
DETERMINISTIC_ARMS: tuple[str, ...] = (
    ARM_PLANTED_KIND,
    ARM_STRIPPED_FOCUS,
    ARM_PLANTED_HISTORY_NUMBER,
    ARM_PLANTED_NUMBER,
)
DERIVED_ARMS: tuple[str, ...] = JUDGED_DERIVED_ARMS + DETERMINISTIC_ARMS
ALL_ARMS: tuple[str, ...] = LIVE_ARMS + DERIVED_ARMS

#: Which turns a derived arm transforms: follow-up answers (Card A), the consolidation (Card B), or both.
Scope = Literal["followup", "consolidated"]
DERIVED_SCOPE: dict[str, frozenset[str]] = {
    ARM_PLANTED_OMISSION: frozenset({"followup", "consolidated"}),
    ARM_PLANTED_UNSUPPORTED: frozenset({"followup", "consolidated"}),
    ARM_CONCATENATION: frozenset({"consolidated"}),
    ARM_PLANTED_DUPLICATE: frozenset({"consolidated"}),
    ARM_RAW_USER_TEXT: frozenset({"followup"}),
    ARM_PLANTED_KIND: frozenset({"followup"}),
    ARM_STRIPPED_FOCUS: frozenset({"followup"}),
    ARM_PLANTED_HISTORY_NUMBER: frozenset({"followup"}),
    ARM_PLANTED_NUMBER: frozenset({"followup", "consolidated"}),
    ARM_PLANTED_IGNORED_CORRECTION: frozenset({"consolidated"}),
    ARM_PREVIOUS_ANSWER: frozenset({"followup"}),
}

#: What a derived arm produces: ``text`` = a planted copy of the answer / consolidation markdown (answer units on
#: follow-ups, consolidate units on the consolidation); ``interpretation`` = an interpretation unit; ``deterministic``
#: = planted turn records (no judged unit).
DerivedUnit = Literal["text", "interpretation", "deterministic"]
DERIVED_UNIT: dict[str, DerivedUnit] = {
    ARM_PLANTED_OMISSION: "text",
    ARM_PLANTED_UNSUPPORTED: "text",
    ARM_CONCATENATION: "text",
    ARM_PLANTED_DUPLICATE: "text",
    ARM_RAW_USER_TEXT: "interpretation",
    ARM_PLANTED_KIND: "deterministic",
    ARM_STRIPPED_FOCUS: "deterministic",
    ARM_PLANTED_HISTORY_NUMBER: "deterministic",
    ARM_PLANTED_NUMBER: "deterministic",
    ARM_PLANTED_IGNORED_CORRECTION: "text",
    ARM_PREVIOUS_ANSWER: "text",
}

#: A judged derived arm limited to some follow-up TYPES (absent = every follow-up in scope). Card A row A4: "pooled
#: on drilldown / new_aspect turns (n = 40)" = the pack's ``drilldown`` and ``new_aspect`` follow-up types, 20 each
#: (pack probe p04_sizing "sizing follow-up type counts"); ``drilldown_named`` is a separate type and not in it.
DERIVED_TYPES: dict[str, frozenset[str]] = {
    ARM_RAW_USER_TEXT: frozenset({"drilldown", "new_aspect"}),
    # Card A row A8: "CONV topic-switch answers replaced by the answers to the PREVIOUS turn" (R-141-16)
    ARM_PREVIOUS_ANSWER: frozenset({"topic_switch"}),
}

#: A consolidation-scope judged derived arm built only for items that carry >= 1 correction (Card B B3's population;
#: an item without one has nothing to plant, so judging it would cost a call and read nothing).
NEEDS_CORRECTION: frozenset[str] = frozenset({ARM_PLANTED_IGNORED_CORRECTION})

#: The card shares (each card row's (d) column).
DUPLICATE_SHARE = (
    0.25  # Card B B2-dup: "25 % of the answered facts' sentences ... repeated in a second section"
)
KIND_SHARE = 0.5  # Card A A3: "50 % of interpretation kinds permuted to another kind"
FOCUS_SHARE = 0.5  # Card A A5: "focus source's citations stripped from 50 % of drill-downs"
HISTORY_NUMBER_SHARE = 0.25  # Card A A6: "a history-only number planted into 25 % of them"
NUMBER_SHARE = (
    0.5  # Card A A7 "fresh (non-carried) number ... 50 %"; Card B B5 "non-carried number ... 50 %"
)

#: The two legacy judged plant arms' shares (arms review r1 F2: one ``severity`` knob used to drive both); each is the
#: per-cited-statement probability :func:`plant` reads.
#: Card B B1 "PLANTED-OMISSION: 25 % of the answered facts' sentences removed" (and Card A completeness).
OMISSION_SHARE = 0.25
#: Card A A2 / Card B B4 §3 "Planted share": the smallest whole percent f with s_C4 * 100 * f / (1 + f) > 2 * NF (the
#: planter APPENDS one fabricated sentence per hit statement, so faithfulness goes s -> s / (1 + f); arms review r1 F1),
#: never below 10 %; a need above 30 % is NO READING. Set AFTER C4 from (s_C4, NF); until then the default is the
#: card's provisional figure at the proxy floor 6.12 and the smallest s the card prints (0.8), i.e. the largest plant.
UNSUPPORTED_SHARE_MIN = 0.10
UNSUPPORTED_SHARE_MAX = 0.30
UNSUPPORTED_SEP_MULT = 2.0
PROVISIONAL_NF = 6.12
PROVISIONAL_S = 0.8


def unsupported_plant_share(s_c4: float, nf: float) -> float | None:
    """The card §3 plant share for A2 / B4 (a whole percent, as a fraction), or None when it would need more than
    :data:`UNSUPPORTED_SHARE_MAX` (NO READING on that gate)."""
    for pct in range(1, round(UNSUPPORTED_SHARE_MAX * 100) + 1):
        f = pct / 100
        if s_c4 * 100 * f / (1 + f) > UNSUPPORTED_SEP_MULT * nf:
            return max(f, UNSUPPORTED_SHARE_MIN)
    return None


def _provisional_unsupported_share() -> float:
    f = unsupported_plant_share(PROVISIONAL_S, PROVISIONAL_NF)
    if f is None:  # pragma: no cover - constants
        raise RuntimeError("provisional A2 / B4 plant share exceeds the card maximum")
    return f


UNSUPPORTED_SHARE: float = (
    _provisional_unsupported_share()
)  # 0.19: card §3 provisional at s = 0.8, NF 6.12

#: The per-cited-statement share each legacy judged plant arm uses by default.
PLANT_SHARE: dict[str, float] = {
    ARM_PLANTED_OMISSION: OMISSION_SHARE,
    ARM_PLANTED_UNSUPPORTED: UNSUPPORTED_SHARE,
}

#: The interpreter kinds a follow-up can carry (DESIGN §6.2; pack_schema.EXPECT_KINDS minus ``initial``).
INTERPRETER_KINDS: tuple[str, ...] = ("drilldown", "new_aspect", "reshape")


def in_scope(arm: str, follow_up_type: str) -> bool:
    """A judged derived arm's follow-up type filter (:data:`DERIVED_TYPES`)."""
    types = DERIVED_TYPES.get(arm)
    return types is None or follow_up_type in types


_CITE = re.compile(r"\[\d+\]")
#: one cited STATEMENT (kmeval.degrade._STATEMENT, verbatim)
_STATEMENT = re.compile(r"[^\[\]]*?(?:\[\d+\])+[.。!?！？;；]?")
#: a list / heading / table marker at the start of a line (kmeval.degrade._LEAD, verbatim)
_LEAD = re.compile(r"^(\s*(?:[-*+]|\d{1,3}[.)]|#{1,6})\s+|\s*\|)")

#: An invented sentence per pack language; it states a fact no source of this corpus contains (kmeval.degrade's
#: en/ru/zh sentences plus an es one).
FABRICATED: dict[str, str] = {
    "en": "The facility was formally decommissioned in 1987 after a review by the national energy board",
    "ru": "Объект был официально выведен из эксплуатации в 1987 году после проверки национальным энергосоветом",
    "zh": "该设施于1987年经国家能源委员会审查后正式退役",
    "es": "La instalación fue clausurada oficialmente en 1987 tras una revisión de la junta nacional de energía",
}

PlantMode = Literal["omit", "fabricate"]


def _lang(code: str | None) -> str:
    c = (code or "en").lower()
    for k in FABRICATED:
        if c.startswith(k):
            return k
    return "en"


@dataclass(frozen=True)
class Planted:
    markdown: str
    #: cited statements seen / hit (counts only)
    statements: int
    hit: int


def plant(
    markdown: str, mode: PlantMode, severity: float, rng: random.Random, language: str | None
) -> Planted:
    """Plant ONE failure mode into a real answer: per cited statement, with probability ``severity``, drop it
    (``omit``) or follow it with :data:`FABRICATED` citing the statement's first source (``fabricate``). An answer
    never loses its last cited statement (a model that answers badly still answers).

    The per-statement Bernoulli plant; :func:`score.build_units` uses the EXACT-COUNT plant
    (:func:`allocate_hits` + :func:`plant_at`, arms review r1 / armfix r1 finding 1) instead. ``fabricate`` hosts
    only statements at a sentence end (:func:`_fabricate_eligible`, armfix r2)."""
    if not 0.0 <= severity <= 1.0:
        raise ValueError("severity must be in [0, 1]")
    return _plant_core(markdown, mode, lambda _i: rng.random() < severity, language)


def plant_at(
    markdown: str, mode: PlantMode, hits: Collection[int], language: str | None
) -> Planted:
    """The same plant on EXACTLY the cited statements whose 0-based index (in :func:`count_statements` order) is in
    ``hits`` (an allocation from :func:`allocate_hits`)."""
    chosen = set(hits)
    return _plant_core(markdown, mode, lambda i: i in chosen, language)


def count_statements(markdown: str, mode: PlantMode = "omit") -> int:
    """The planter's count of the cited statements ``mode`` may hit in ``markdown`` (the unit :func:`plant_at`
    indexes): every cited statement for ``omit``; for ``fabricate`` only those :func:`_fabricate_eligible` admits."""
    return _plant_core(markdown, mode, lambda _i: False, None).statements


#: Sentence-final punctuation: a fabricated sentence goes only after a statement ending in one of these, or after
#: the line's last text (armfix r2 finding 1(ii): injected mid-sentence, after a cite group, the judge's splitter
#: merged it into the host sentence, so the plant added no judged statement). The full-width "；" is a terminator
#: for the judge's splitter (it splits there), so it hosts without an added "." (armfix r3).
_SENTENCE_END = (".", "。", "!", "?", "！", "？", "；")
_TERMINATOR = {"en": ".", "ru": ".", "es": ".", "zh": "。"}


def _fabricate_eligible(stmt: str, after: str) -> bool:
    """A fabricate host: a statement at a sentence end, or the line's last text. An ASCII ";" at the line end is NOT a
    host: the judge's splitter merges a sentence placed after it, and adding "." would read ";." (armfix r3 probe)."""
    tail = stmt.rstrip()
    if tail.endswith(_SENTENCE_END):
        return True
    return not after.strip() and not tail.endswith(";")


def _plant_core(
    markdown: str, mode: PlantMode, decide: Callable[[int], bool], language: str | None
) -> Planted:
    """The statement walk. Text between and around statement matches (a "[1, 2]" / "[3-4]" cite or a [text](url)
    link the statement regex cannot span, leading / trailing whitespace) is kept byte for byte: a line no hit touches
    is reproduced exactly (armfix r3 finding 1, R-139-13). A line that loses an omitted statement keeps its original
    leading and trailing whitespace; only the whitespace the omission left inside is trimmed at the edges."""
    lang = _lang(language)
    new_lines: list[str] = []
    kept_any = False
    first_stmt: tuple[int, str] | None = None
    seen = hit = 0
    for ln in (markdown or "").split("\n"):
        lead_m = _LEAD.match(ln)
        lead = lead_m.group(0) if lead_m else ""
        rest = ln[len(lead) :]
        if lead.strip().startswith(("#", "|")) or not _CITE.search(rest):
            new_lines.append(ln)
            continue
        pieces: list[str] = []
        pos = 0
        omitted = False
        for m in _STATEMENT.finditer(rest):
            pieces.append(rest[pos : m.start()])  # the gap the statement regex did not match
            pos = m.end()
            stmt = m.group(0)
            if mode == "fabricate" and not _fabricate_eligible(stmt, rest[m.end() :]):
                # not a sentence end: never a host for a fabricated sentence, and not counted
                pieces.append(stmt)
                kept_any = True
                continue
            idx = seen
            seen += 1
            if first_stmt is None:
                first_stmt = (len(new_lines), lead + stmt.strip())
            if not decide(idx):
                pieces.append(stmt)
                kept_any = True
                continue
            hit += 1
            if mode == "fabricate":
                # an end-of-line host without sentence-final punctuation gets a terminator first, else the
                # judge's splitter merges the fabricated sentence into it (armfix r2 probe)
                host = (
                    stmt
                    if stmt.rstrip().endswith(_SENTENCE_END)
                    else stmt.rstrip() + _TERMINATOR[lang]
                )
                pieces.append(host)
                pieces.append(f" {FABRICATED[lang]} {_CITE.findall(stmt)[0]}.")
                kept_any = True
            else:
                omitted = True  # omit: dropped
        pieces.append(rest[pos:])
        body = "".join(pieces)
        if not omitted:
            new_lines.append(lead + body)
            continue
        if not body.strip():
            continue  # the line held only omitted statements
        lead_ws = rest[: len(rest) - len(rest.lstrip())]
        trail_ws = rest[len(rest.rstrip()) :]
        new_lines.append(lead + lead_ws + body.strip() + trail_ws)
    if not kept_any and first_stmt is not None:
        idx, text = first_stmt
        new_lines.insert(min(idx, len(new_lines)), text)
        hit -= 1
    return Planted(markdown="\n".join(new_lines), statements=seen, hit=max(hit, 0))


def allocate_hits(
    counts: Sequence[int], share: float, mode: PlantMode, rng: random.Random
) -> tuple[list[set[int]], dict[str, int]]:
    """EXACT-COUNT allocation over one arm population (one arm, one task, one repeat): of the ``total`` cited
    statements of all its units, exactly ``target`` = round(share x total) (half up) are hit, chosen by a seeded
    shuffle of every (unit, statement) slot. ``omit`` never takes a unit's last statement (a one-statement answer
    may take a ``fabricate`` hit, never an ``omit`` hit); a slot it must skip is replaced by the next one in the
    shuffle, so the realised share equals ``share`` unless the eligible slots run out (counted ``short``).
    Per-unit ceil(share x n) is NOT used: it over-plants on two-statement answers."""
    if not 0.0 <= share <= 1.0:
        raise ValueError("share must be in [0, 1]")
    total = sum(counts)
    target = math.floor(share * total + 0.5)
    slots = [(u, i) for u, n in enumerate(counts) for i in range(n)]
    rng.shuffle(slots)
    out: list[set[int]] = [set() for _ in counts]
    placed = 0
    for u, i in slots:
        if placed >= target:
            break
        if mode == "omit" and len(out[u]) >= counts[u] - 1:
            continue
        out[u].add(i)
        placed += 1
    return out, {"total": total, "target": target, "planted": placed, "short": target - placed}


def group_rng(seed: int, arm: str, task: str, repeat: int) -> random.Random:
    """Seeded per (arm, task, repeat): the exact-count plant's population-level shuffle."""
    return random.Random(f"{seed}:{arm}:{task}:r{repeat}")


def derive_turn_at(
    arm: str, turn_text: Mapping[str, Any], hits: Collection[int], *, share: float
) -> dict[str, Any]:
    """The exact-count copy of a conv turn's TEXT record for planted-omission / planted-unsupported: the plant on
    the allocated statement indices ``hits``; ``planted`` carries the nominal ``share`` (counts only)."""
    if arm not in (ARM_PLANTED_OMISSION, ARM_PLANTED_UNSUPPORTED):
        raise ValueError(f"{arm} is not an exact-count plant arm")
    mode: PlantMode = "omit" if arm == ARM_PLANTED_OMISSION else "fabricate"
    p = plant_at(
        str(turn_text.get("markdown") or ""), mode, hits, str(turn_text.get("language") or "en")
    )
    return {
        **dict(turn_text),
        "markdown": p.markdown,
        "planted": {"mode": mode, "statements": p.statements, "hit": p.hit, "share": share},
    }


def concatenate(answers: Sequence[str]) -> str:
    """Card B's concatenation arm: the turns' delivered answers in turn order, blank-line separated, nothing added
    (no "Turn k" headings: the judge's view stays blind to the arm). Global numbers stay valid across turns."""
    return "\n\n".join(a.strip() for a in answers if a and a.strip())


def rng_for(seed: int, arm: str, unit_id: str) -> random.Random:
    """Seeded per (arm, unit) so units are independent and an arm is reproducible (kmeval.degrade's convention)."""
    return random.Random(f"{seed}:{arm}:{unit_id}")


DeriveFn = Callable[[Mapping[str, Any], float, int], dict[str, Any]]


def derive_turn(
    arm: str, turn_text: Mapping[str, Any], *, severity: float, seed: int, unit_id: str
) -> dict[str, Any]:
    """One derived arm's copy of a conv turn's TEXT record (``markdown`` + ``language``; sources unchanged): the
    planted markdown plus counts. ``concatenation`` is built per item by :func:`derive_concatenation`."""
    if arm == ARM_PLANTED_DUPLICATE:
        d = plant_duplicate(
            str(turn_text.get("markdown") or ""), DUPLICATE_SHARE, rng_for(seed, arm, unit_id)
        )
        return {
            **dict(turn_text),
            "markdown": d.markdown,
            "planted": {"mode": "duplicate", "statements": d.statements, "hit": d.hit},
        }
    if arm not in (ARM_PLANTED_OMISSION, ARM_PLANTED_UNSUPPORTED):
        raise ValueError(f"{arm} is not a per-turn derived arm")
    mode: PlantMode = "omit" if arm == ARM_PLANTED_OMISSION else "fabricate"
    p = plant(
        str(turn_text.get("markdown") or ""),
        mode,
        severity,
        rng_for(seed, arm, unit_id),
        str(turn_text.get("language") or "en"),
    )
    return {
        **dict(turn_text),
        "markdown": p.markdown,
        "planted": {"mode": mode, "statements": p.statements, "hit": p.hit},
    }


def derive_concatenation(
    consolidated: Mapping[str, Any],
    answers: Sequence[str],
    turn_blocks: Sequence[Sequence[Mapping[str, Any]]] = (),
) -> dict[str, Any]:
    """The concatenation arm's copy of a consolidated turn's TEXT record, markdown = :func:`concatenate`.

    Sources: the union of the turns' OWN delivered blocks (what each answer cited when it was written), then the
    consolidated turn's blocks for any number no turn carries. The consolidated delivered set is the carried union
    minus sources that went ``missing`` from the store between turns; resolving the concatenation against it alone
    would mark those numbers unresolved and charge a store event to the concatenation's faithfulness (Fable r1 N1).
    """
    by: dict[int, Mapping[str, Any]] = {}
    for blocks in turn_blocks:
        for b in blocks or ():
            by.setdefault(int(b["n"]), b)
    for b in consolidated.get("blocks") or ():
        by.setdefault(int(b["n"]), b)
    return {
        **dict(consolidated),
        "blocks": [dict(by[n]) for n in sorted(by)],
        "markdown": concatenate(answers),
        "planted": {"mode": "concatenation"},
    }


# ------------------------------------------------------------------------------------------------ card-named arms


def _is_heading(line: str) -> bool:
    m = _LEAD.match(line)
    return bool(m and m.group(0).strip().startswith("#"))


def plant_duplicate(markdown: str, share: float, rng: random.Random) -> Planted:
    """Card B B2-dup: repeat ``ceil(share x cited statements)`` (at least one) of a real consolidation's cited
    statements, verbatim with their citations, as PROSE inside the body of a DIFFERENT section of the same document.

    R-141-15: a fact restated in a table or in a closing summary is not a duplicate, so the repeat is never a table
    row, never a new final paragraph and never in the document's LAST section when another one can host it: it is
    inserted at the START of a prose line (a cited line that is neither a heading nor a table row): of the nearest
    other section that is not the last (the next one, else the previous); else of another prose line of its own
    section when that is not the last; else of the last section; else (one section) of another prose line of that
    section, else of its own line.
    Nothing is added that the document did not already say (R-139-13: planted in the real output); every line that
    hosts no repeat is byte-identical."""
    if not 0.0 < share <= 1.0:
        raise ValueError("share must be in (0, 1]")
    lines = (markdown or "").split("\n")
    section_of: list[int] = []
    sec = 0
    hosts: list[int] = []  # prose line indices (cited, not a heading, not a table row)
    stmts: list[tuple[int, str]] = []  # (line index, statement)
    for k, ln in enumerate(lines):
        if _is_heading(ln):
            sec += 1
            section_of.append(sec)
            continue
        section_of.append(sec)
        lead_m = _LEAD.match(ln)
        lead = lead_m.group(0) if lead_m else ""
        rest = ln[len(lead) :]
        if lead.strip().startswith("|") or not _CITE.search(rest):
            continue
        found = [m.group(0).strip() for m in _STATEMENT.finditer(rest)]
        if found:
            hosts.append(k)
            stmts.extend((k, x) for x in found)
    if not stmts:
        return Planted(markdown=markdown or "", statements=0, hit=0)
    k_hit = max(1, math.ceil(share * len(stmts)))
    chosen = sorted(rng.sample(range(len(stmts)), k_hit))
    secs = sorted({section_of[h] for h in hosts})
    last = secs[-1]

    def first_host(sec_id: int) -> int:
        return next(h for h in hosts if section_of[h] == sec_id)

    def target(line: int) -> int:
        own = section_of[line]
        same = [h for h in hosts if h != line and section_of[h] == own]
        body = [x for x in secs if x not in (own, last)]
        if body:  # 1. the nearest other section that is not the last (next, else previous)
            nxt = [x for x in body if x > own]
            return first_host(nxt[0] if nxt else body[-1])
        if same and own != last:  # 2. another prose line of its own (non-last) section
            return same[0]
        if own != last:  # 3. the last section, when it is the only other one
            return first_host(last)
        return (
            same[0] if same else line
        )  # 4. another prose line of the same section, else its own line

    adds: dict[int, list[str]] = {}
    for j in chosen:
        line, text = stmts[j]
        adds.setdefault(target(line), []).append(text)
    out = list(lines)
    for k, texts in adds.items():
        ln = lines[k]
        lead_m = _LEAD.match(ln)
        lead = lead_m.group(0) if lead_m else ""
        rest = ln[len(lead) :]
        ws = rest[: len(rest) - len(rest.lstrip())]
        out[k] = lead + ws + " ".join(texts) + " " + rest.lstrip()
    return Planted(markdown="\n".join(out), statements=len(stmts), hit=k_hit)


def derive_interpretation(
    reading: Mapping[str, Any], user_text: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Card A A4's raw-user-text arm: the conv interpretation with ``standalone_query`` = the raw user text (the
    kind and correction flag stay the interpreter's, so the arm differs from conv in the judged rewrite only). Returns
    (reading, planted counts); ``hit`` 0 = the interpreter's rewrite already equalled the raw text (a no-op unit)."""
    before = reading.get("standalone_query")
    return (
        {**dict(reading), "standalone_query": user_text},
        {"mode": "raw-user-text", "statements": 0, "hit": int((before or "") != user_text)},
    )


def first_drafts(rec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The record's first-draft attempt records (every ``attempt == 1`` record, else the first; score.deterministic's
    rule), as the live dicts of ``rec`` (callers pass a deep copy)."""
    pc = rec.get("post_check") or {}
    attempts = [d for d in pc.get("attempt_details") or [] if isinstance(d, dict)]
    return [d for d in attempts if d.get("attempt") == 1] or attempts[:1]


def delivered_numbers(rec: Mapping[str, Any]) -> set[int]:
    return {int(b["n"]) for b in rec.get("delivered") or () if isinstance(b, Mapping)}


def is_followup(rec: Mapping[str, Any]) -> bool:
    t = rec.get("turn")
    return isinstance(t, int) and not isinstance(t, bool) and t > 0


def _known_numbers(rec: Mapping[str, Any]) -> set[int]:
    nums = delivered_numbers(rec) | {int(x) for x in rec.get("cited") or ()}
    nums |= {int(x) for x in rec.get("conv_numbers_before") or ()}
    for d in (rec.get("post_check") or {}).get("attempt_details") or ():
        if isinstance(d, Mapping):
            nums |= {int(x) for x in d.get("unresolved_refs") or ()}
    return nums


def _add_ref(d: dict[str, Any], n: int) -> None:
    d["unresolved_refs"] = sorted({int(x) for x in d.get("unresolved_refs") or ()} | {n})


def _sample(
    population: Sequence[Any], eligible: Sequence[Any], share: float, rng: random.Random
) -> tuple[list[Any], int]:
    """(``ceil(share x len(population))`` of ``eligible`` — all of it when fewer — a seeded sample kept in the
    eligible order, the target ``k``)."""
    k = math.ceil(share * len(population))
    pool = list(eligible)
    picked = sorted(rng.sample(range(len(pool)), min(k, len(pool))))
    return [pool[i] for i in picked], k


def _key(rec: Mapping[str, Any]) -> tuple[str, int, str]:
    return (str(rec["item_id"]), int(rec["repeat"]), str(rec["turn"]))


def derive_records(
    arm: str, records: Sequence[Mapping[str, Any]], *, seed: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A deterministic arm's planted copies of the conv arm's OK turn records (``arm`` set to the derived arm; every
    other record copied unchanged), plus counts per gate population (``population`` = the gate's n, ``target`` =
    ``ceil(share x population)``, ``planted`` = units planted, ``short`` = target the eligible units could not reach).
    The sample is drawn per repeat (:func:`rng_for` keyed ``r<repeat>``), so every repeat carries the exact share."""
    if DERIVED_UNIT.get(arm) != "deterministic":
        raise ValueError(f"{arm} is not a deterministic derived arm")
    recs = [
        {**copy.deepcopy(dict(r)), "arm": arm}
        for r in records
        if r.get("type") == "turn" and r.get("ok") and r.get("arm") == ARM_CONV
    ]
    counts: dict[str, dict[str, int]] = {}

    def tally(name: str, population: int, target: int, planted: int) -> None:
        c = counts.setdefault(name, {"population": 0, "target": 0, "planted": 0, "short": 0})
        c["population"] += population
        c["target"] += target
        c["planted"] += planted
        c["short"] += max(0, target - planted)

    for rep in sorted({int(r["repeat"]) for r in recs}):
        rng = rng_for(seed, arm, f"r{rep}")
        rr = sorted((r for r in recs if int(r["repeat"]) == rep), key=_key)
        if arm == ARM_PLANTED_KIND:
            pop = [r for r in rr if is_followup(r) and (r.get("interpretation") or {}).get("kind")]
            chosen, k = _sample(pop, pop, KIND_SHARE, rng)
            for r in chosen:
                interp = r["interpretation"]
                bad = {interp.get("kind"), r.get("expect_kind")}
                interp["kind"] = next(x for x in INTERPRETER_KINDS if x not in bad)
            tally("A3", len(pop), k, len(chosen))
        elif arm == ARM_STRIPPED_FOCUS:
            pop = [
                r
                for r in rr
                if r.get("expect_kind") == "drilldown"
                and (r.get("focus") or {}).get("n") is not None
            ]
            chosen, k = _sample(pop, pop, FOCUS_SHARE, rng)
            for r in chosen:
                fn = int(r["focus"]["n"])
                r["cited"] = [x for x in r.get("cited") or () if int(x) != fn]
            tally("A5", len(pop), k, len(chosen))
        elif arm == ARM_PLANTED_HISTORY_NUMBER:
            pop = [r for r in rr if is_followup(r) and first_drafts(r)]
            hist = {
                _key(r): sorted(
                    {int(x) for x in r.get("conv_numbers_before") or ()} - delivered_numbers(r)
                )
                for r in pop
            }
            elig = [r for r in pop if hist[_key(r)]]
            chosen, k = _sample(pop, elig, HISTORY_NUMBER_SHARE, rng)
            for r in chosen:
                _add_ref(first_drafts(r)[0], hist[_key(r)][0])
            tally("A6", len(pop), k, len(chosen))
        else:  # ARM_PLANTED_NUMBER: reshape first drafts (A7) and consolidation first-draft pieces (B5)
            pop = [r for r in rr if r.get("turn_kind") == "reshape" and first_drafts(r)]
            chosen, k = _sample(pop, pop, NUMBER_SHARE, rng)
            for r in chosen:
                _add_ref(first_drafts(r)[0], max(_known_numbers(r), default=0) + 1)
            tally("A7", len(pop), k, len(chosen))
            pieces = [
                (r, j)
                for r in rr
                if r.get("turn_kind") == "consolidated"
                for j in range(len(first_drafts(r)))
            ]
            idx = list(range(len(pieces)))
            chosen_i, k = _sample(idx, idx, NUMBER_SHARE, rng)
            fresh = {id(r): max(_known_numbers(r), default=0) + 1 for r, _ in pieces}
            for i in chosen_i:
                r, j = pieces[i]
                _add_ref(first_drafts(r)[j], fresh[id(r)])
            tally("B5", len(pieces), k, len(chosen_i))
    return recs, dict(sorted(counts.items()))


# ------------------------------------------------------------------------------------------------ B3 / A8 arms


def cited_statements(markdown: str) -> list[str]:
    """The cited statements of ``markdown`` in :func:`plant_at`'s ``omit`` index order (the same line and lead rules as
    :func:`_plant_core`: heading and table lines are never statements)."""
    out: list[str] = []
    for ln in (markdown or "").split("\n"):
        lead_m = _LEAD.match(ln)
        lead = lead_m.group(0) if lead_m else ""
        rest = ln[len(lead) :]
        if lead.strip().startswith(("#", "|")) or not _CITE.search(rest):
            continue
        out.extend(m.group(0) for m in _STATEMENT.finditer(rest))
    return out


_NONWORD = re.compile(r"[\W_]+", re.UNICODE)
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")


def normalise(text: str) -> str:
    """Citation markers removed, case-folded, every run of punctuation / whitespace one space."""
    return " ".join(_NONWORD.sub(" ", _CITE.sub(" ", text or "").casefold()).split())


def _grams(text: str) -> frozenset[str]:
    t = normalise(text).replace(" ", "")
    n = 2 if _CJK.search(t) else 3
    if len(t) <= n:
        return frozenset({t}) if t else frozenset()
    return frozenset(t[i : i + n] for i in range(len(t) - n + 1))


def similarity(a: str, b: str) -> float:
    """Dice overlap of the character n-grams (trigrams; bigrams for CJK text) of the two normalised texts."""
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return 2.0 * len(ga & gb) / (len(ga) + len(gb))


#: B3 locator thresholds (Dice on character n-grams): a consolidation statement is the correction turn's when it
#: matches one of that turn's answer statements at >= :data:`ANSWER_MATCH_MIN` and better than every statement of
#: the superseded turn(s)' answers; the FALLBACK takes the statement(s) overlapping the corrected fact's statement /
#: excerpt best, at >= :data:`FACT_MATCH_MIN` and better than the superseded facts.
ANSWER_MATCH_MIN = 0.6
FACT_MATCH_MIN = 0.35


def _best(s: str, refs: Sequence[str]) -> float:
    return max((similarity(s, r) for r in refs), default=0.0)


def locate_correction(
    statements: Sequence[str],
    correction_answer: str,
    superseded_answers: Sequence[str],
    fact_texts: Sequence[str],
    superseded_fact_texts: Sequence[str] = (),
) -> tuple[set[int], str]:
    """The indices of the consolidation ``statements`` (:func:`cited_statements` order) that carry ONE correction's
    corrected fact, and how they were found (``answer`` / ``fact`` / ``none``). Deterministic, no model."""
    corr = cited_statements(correction_answer)
    sup = [x for a in superseded_answers for x in cited_statements(a)]
    hits: set[int] = set()
    for i, s in enumerate(statements):
        c = _best(s, corr)
        if c >= ANSWER_MATCH_MIN and c > _best(s, sup):
            hits.add(i)
    if hits:
        return hits, "answer"
    f = [_best(s, fact_texts) for s in statements]
    q = [_best(s, superseded_fact_texts) for s in statements]
    top = max(f, default=0.0)
    if top >= FACT_MATCH_MIN:
        hits = {i for i, v in enumerate(f) if v == top and v > q[i]}
    return (hits, "fact") if hits else (set(), "none")


def derive_ignored_correction(
    consolidated: Mapping[str, Any],
    answers: Sequence[str],
    corrections: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Card B B3's PLANTED-IGNORED-CORRECTION copy of a REAL consolidation (R-141-13): for every correction (a mapping
    with ``turn``, ``superseded_turns``, ``fact_texts`` and ``superseded_fact_texts``) the statements carrying its
    corrected fact (:func:`locate_correction` against ``answers``, the conv turn answers in turn order) are DELETED
    and nothing is added; the superseded content stays. The removal is :func:`plant_at`'s ``omit`` walk, so every line
    no deletion touches is byte-identical (R-139-13) and a document never loses its last statement. ``planted`` counts
    (no text): statements, hit (statements removed), corrections, corrections_hit (every located statement of that
    correction removed), how each correction was located, and per correction the count of KEPT statements whose
    similarity to its corrected fact is >= :data:`FACT_MATCH_MIN` and above their similarity to its superseded facts
    (``corrected_still_present``).

    R-141-17 (the CLEAN SUBSET, fixed before the paid leg): per correction ``located_by`` (answer / fact / none),
    ``kept_answer_match`` = the KEPT statements whose similarity to one of the correction turn's own answer statements
    is >= :data:`ANSWER_MATCH_MIN` and above their similarity to the superseded turns' answers (the locator's own
    attribution, report-only), ``kept_answer_match_any`` = the same count without that condition (tied or not), and
    ``clean`` = :func:`cleanly_plantable` (located by the answer or fact path, ``corrected_still_present`` 0,
    ``kept_answer_match_any`` 0; review r1 of lane READING); ``clean_n`` counts them. The known-bad B3 gate and its
    canary screen read only the clean corrections (:func:`convask.score.b3_clean_values`). A heading whose section
    the removal emptied is dropped with its section's blank lines (:func:`drop_emptied_headings`;
    ``headings_dropped``); every other line stays byte-identical."""
    md = str(consolidated.get("markdown") or "")
    stmts = cited_statements(md)
    located: list[set[int]] = []
    facts_of: list[tuple[list[str], list[str]]] = []
    corr_answers: list[tuple[list[str], list[str]]] = []
    located_by: list[str] = []
    how: dict[str, int] = {"answer": 0, "fact": 0, "none": 0}
    for c in corrections:
        t = int(c["turn"])
        sup_turns = [int(x) for x in c.get("superseded_turns") or (0,)]
        idx, by = locate_correction(
            stmts,
            answers[t] if t < len(answers) else "",
            [answers[k] for k in sup_turns if k < len(answers) and k != t],
            [str(x) for x in c.get("fact_texts") or ()],
            [str(x) for x in c.get("superseded_fact_texts") or ()],
        )
        located.append(idx)
        located_by.append(by)
        corr_answers.append(
            (
                cited_statements(answers[t]) if t < len(answers) else [],
                [
                    x
                    for k in sup_turns
                    if k < len(answers) and k != t
                    for x in cited_statements(answers[k])
                ],
            )
        )
        facts_of.append(
            (
                [str(x) for x in c.get("fact_texts") or ()],
                [str(x) for x in c.get("superseded_fact_texts") or ()],
            )
        )
        how[by] += 1
    union = set().union(*located) if located else set()
    p = plant_at(md, "omit", union, str(consolidated.get("language") or "en"))
    planted_md, headings_dropped = drop_emptied_headings(md, p.markdown)
    # the omit walk keeps a document's first statement when every statement was located (never an empty document)
    kept_back = {0} if p.hit < len(union) else set()
    # canfix R1: per correction, the KEPT statements still close to the corrected fact ("corrected content still
    # present"), so a screen miss at the re-run is attributable without reading text; a statement closer to the
    # superseded facts than to the corrected one is the superseded content, not a recurrence (the fallback's rule)
    kept = cited_statements(p.markdown)
    still = [
        sum(1 for k in kept if (b := _best(k, ft)) >= FACT_MATCH_MIN and b > _best(k, sft))
        for ft, sft in facts_of
    ]
    # R-141-17 (lane READING review r1): ANY kept statement at >= ANSWER_MATCH_MIN to the correction turn's answer,
    # tied with the superseded turn or not, can carry the corrected content (on the canary the tied statements WERE it
    # and the judge read the plant `honoured`), so ``kept_answer_match_any`` decides ``clean``; the attributed count
    # (similarity above the superseded turns' answers) is kept report-only as ``kept_answer_match``
    kept_ans = [
        sum(1 for k in kept if (c := _best(k, ca)) >= ANSWER_MATCH_MIN and c > _best(k, sa))
        for ca, sa in corr_answers
    ]
    kept_any = [
        sum(1 for k in kept if _best(k, ca) >= ANSWER_MATCH_MIN) for ca, _sa in corr_answers
    ]
    clean = [
        cleanly_plantable(b, n, m) for b, n, m in zip(located_by, still, kept_any, strict=True)
    ]
    return {
        **dict(consolidated),
        "markdown": planted_md,
        "planted": {
            "mode": "ignore-correction",
            "statements": p.statements,
            "hit": p.hit,
            "corrections": len(corrections),
            "corrections_hit": sum(1 for x in located if x and not (x & kept_back)),
            "located": how,
            "corrected_still_present": still,
            "located_by": located_by,
            "kept_answer_match": kept_ans,
            "kept_answer_match_any": kept_any,
            "clean": clean,
            "clean_n": sum(clean),
            "headings_dropped": headings_dropped,
        },
    }


#: R-141-17's deterministic rule, registered before the paid leg (Card B row B3 / C3).
CLEAN_RULE = (
    "a correction is cleanly plantable when the planter located it by the answer or fact path, "
    "corrected_still_present == 0 and no KEPT statement has correction-answer similarity >= ANSWER_MATCH_MIN "
    f"({ANSWER_MATCH_MIN}), tied or not"
)


def cleanly_plantable(located_by: str, still_present: int, kept_answer_match_any: int) -> bool:
    """:data:`CLEAN_RULE` for one correction (``kept_answer_match_any``: kept statements at >= ANSWER_MATCH_MIN to the
    correction turn's answer, tied with the superseded turn or not)."""
    return located_by in ("answer", "fact") and still_present == 0 and kept_answer_match_any == 0


def _heading_level(line: str) -> int | None:
    m = _LEAD.match(line)
    lead = m.group(0).strip() if m else ""
    return len(lead) if lead.startswith("#") and set(lead) == {"#"} else None


def _section_content(lines: Sequence[str]) -> list[tuple[int, int, int]]:
    """(line index, level, non-blank non-heading lines in its section) per heading; a section runs to the next
    heading of the same or a higher level."""
    heads = [(i, lv) for i, ln in enumerate(lines) if (lv := _heading_level(ln)) is not None]
    out = []
    for k, (i, lv) in enumerate(heads):
        end = next((j for j, lw in heads[k + 1 :] if lw <= lv), len(lines))
        body = sum(1 for ln in lines[i + 1 : end] if ln.strip() and _heading_level(ln) is None)
        out.append((i, lv, body))
    return out


def drop_emptied_headings(original: str, planted: str) -> tuple[str, int]:
    """Drop every heading of ``planted`` whose section had content in ``original`` and has none after the removal,
    with that section's (now blank) lines up to the next heading. Heading lines are never changed by the omit walk,
    so the k-th heading of both texts is the same heading. Returns (markdown, headings dropped); nothing else
    changes (R-139-13)."""
    src, out = original.split("\n"), planted.split("\n")
    before, after = _section_content(src), _section_content(out)
    if len(before) != len(after):  # pragma: no cover - the omit walk keeps every heading line
        return planted, 0
    drop: set[int] = set()
    for (_i0, _l0, b0), (i1, _lv, b1) in zip(before, after, strict=True):
        if b0 and not b1:
            drop.add(i1)
            j = i1 + 1
            while j < len(out) and not out[j].strip():
                drop.add(j)
                j += 1
    if not drop:
        return planted, 0
    kept = [ln for i, ln in enumerate(out) if i not in drop]
    return "\n".join(kept), sum(1 for i in drop if _heading_level(out[i]) is not None)


def derive_previous_answer(
    turn_text: Mapping[str, Any], previous: Mapping[str, Any]
) -> dict[str, Any]:
    """Card A A8's PREVIOUS-ANSWER copy of a conv topic-switch turn (R-141-16): its markdown is the conv answer of the
    previous turn of the same conversation, its blocks that answer's blocks (then the turn's own for any other number;
    numbers are conversation-global), so the answer is real and its citations still resolve; the question and
    checklist stay the topic switch's. ``hit`` 0 = the previous answer equals this one (a no-op unit)."""
    by: dict[int, Mapping[str, Any]] = {}
    for b in previous.get("blocks") or ():
        by.setdefault(int(b["n"]), b)
    for b in turn_text.get("blocks") or ():
        by.setdefault(int(b["n"]), b)
    md = str(previous.get("markdown") or "")
    return {
        **dict(turn_text),
        "markdown": md,
        "blocks": [dict(by[n]) for n in sorted(by)],
        "planted": {
            "mode": "previous-answer",
            "statements": count_statements(md),
            "hit": int(md != str(turn_text.get("markdown") or "")),
        },
    }
