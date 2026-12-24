"""THE RECORD SCHEMA of the property-key matching kit: everything that crosses a lane boundary, in one module.

Plan: PLAN-ATTRNAMES-BUILD-r1.1 (OI-1120, owner ruling R-145-15; lane s145-attrkey builds the pass, the replay, the
sampler and the scorer; lane s145-attrlabel builds the label kit and imports THIS module, LANE.06). Standard library
only: importing it pulls in nothing else, so a kit under scripts/ can import it with eval/tools on its path.

WHAT CROSSES THE BOUNDARY
  attrkey -> label kit   a DRAW FILE: the pairs of one draw, in seeded order, each with the material a labeller is
                         shown (and the fuller material of the check panel). One JSON object per line
                         (:data:`DRAW_KEYS`). Beside it a STAMP (:func:`draw_stamp`), counts and hashes only.
  label kit -> attrkey   a LABEL FILE for that draw: one line per unit the kit resolved, real pairs and the kit's own
                         planted items alike (:data:`LABEL_KEYS`), with a STAMP that names the draw's sha256
                         (:func:`label_stamp`). The scorer reads nothing else from the kit.
The label kit OWNS: the rubric, the shards, the planted items (it builds them in the :data:`SIDE_KEYS` shape, with
ids from :func:`planted_id`), the two rounds of reading, the transcript audit. The scorer OWNS: which pairs count,
every verdict. Neither side may add a key to a file of this module without a :data:`SCHEMA_VERSION` change.

WHAT A LABELLER MUST NEVER SEE, and the draw file therefore does not carry: the method that accepted a pair, any
score, the split, the stratum, the stage, the row or key id. A pair's id is opaque (:func:`pair_id`); which
(row, key) and which methods it belongs to is in the MEMBERS file, which only the scorer reads.

TEXT. A draw file and a label file hold property names and example values of the store: they live under a run
root's ``local-only/`` and are never committed (LANE.09). A pair id in a committed file would be a label id, so
stamps carry counts and hashes only.

THE THREE RANDOM NUMBERS, all a seeded sha256, never a clock or a process seed:
  :func:`split_of`     a ROW's split, from the row id alone (FIT 8 %, CHECK 12 %, HELD 80 %)
  :func:`pair_prn`     a PAIR's one random number: every draw takes "the first n in this order", so two methods that
                       accept the same pair draw it at the same place and share its label
  :func:`pair_id`      the opaque id shown to the label kit
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: bump on ANY change of a key set, a value set or a file name below; both lanes pin it in their stamps
SCHEMA_VERSION = "attrkey-schema-1"

LANGS = ("fa", "ru", "zh")
#: the name a labeller reads for a row's language (the key side is always English)
LANGUAGE_NAMES = {"fa": "Persian", "ru": "Russian", "zh": "Chinese", "en": "English"}

# ------------------------------------------------------------------------------------------------ splits, strata
SPLIT_FIT, SPLIT_CHECK, SPLIT_HELD = "fit", "check", "held"
SPLITS = (SPLIT_FIT, SPLIT_CHECK, SPLIT_HELD)
#: upper edges of FIT and CHECK on the unit interval; the rest is HELD (plan A3.1: TUNE 20 % = FIT 8 % + CHECK 12 %)
FIT_SHARE, TUNE_SHARE = 0.08, 0.20

STRATUM_HEAD, STRATUM_TAIL = "head", "tail"
#: a head row carries this many live facts or more (plan WORDS)
HEAD_MIN_FACTS = 10

# ------------------------------------------------------------------------------------------------ draws and labels
#: the draws a label kit can be handed. fit / check / guardcheck are the tuning round (plan B2); tail1 and tail2 are
#: a step's first 388 and its top-up; head is a step's head rows (the first 388 of them when there are 776 or more,
#: head2 then being their top-up); short_tail is the 332..387 case (plan B1)
STAGES = ("fit", "check", "guardcheck", "tail1", "tail2", "head", "short_tail", "head2")
TUNING_STAGES = ("fit", "check", "guardcheck")
STEP_STAGES = ("tail1", "tail2", "head", "short_tail", "head2")
#: the draws of a step's FIRST READING and of its TOP-UP. The wording agreed with the label lane:
#:   "the first reading carries at least 40 planted different and 10 planted same; a top-up reading at least 40
#:   planted different and no planted same (D-926)."
#: The scorer POOLS a reading's planted items over the label files of its draws, so which draw's file holds them
#: is the label kit's choice (by stage: tail1 / short_tail 40 and 10, head none, tail2 40 and none). ONE CASE TO
#: MIND: a top-up that is head2 ALONE (a head of 776 or more with 1 or 2 counted, the tail clean) has no tail2
#: file, so its 40 planted different items must sit in head2's file. A first reading with fewer than 40 or fewer
#: than 10, or a top-up with fewer than 40, is NO READING (:mod:`attrkey.rule`); the planted-same refusal is the
#: first reading's only. A reading whose draws hold no new pair still hands back its planted items.
FIRST_READING = ("tail1", "short_tail", "head")
TOPUP_READING = ("tail2", "head2")

#: one side of a pair as a labeller reads it. ``dimension`` is None when the side's values carry no SI dimension.
SIDE_KEYS = ("name", "language", "value_type", "dimension", "examples")
#: one example fact: the thing and its value as the document wrote them. NO quote (plan B3).
EXAMPLE_KEYS = ("entity", "value")
#: example facts a side in the first round, and in the check panel's fuller unit (plan B1, B3)
UNIT_EXAMPLES, PANEL_EXAMPLES = 5, 20

#: one line of a draw file, keys in this order
DRAW_KEYS = ("pair_id", "lang", "order", "foreign", "key", "foreign_full", "key_full")

FINAL_SAME, FINAL_DIFFERENT, FINAL_UNDECIDED = "same", "different", "undecided"
FINALS = (FINAL_SAME, FINAL_DIFFERENT, FINAL_UNDECIDED)
#: the class a labeller gives a "different" pair (plan B3); None on any other final
DIFFERENT_CLASSES = ("qualifier", "broader_narrower", "sibling", "unrelated", "dimension_or_type")
PLANTED_DIFFERENT, PLANTED_SAME = "different", "same"

#: one line of a label file, keys in this order.
#:   pair_id      the draw's id, or a planted item's id (:func:`planted_id`)
#:   final        the unit's final label after BOTH rounds: "different" needs the first round AND the panel;
#:                "undecided" = still unsure after the panel (the scorer counts it against the method)
#:   class        one of DIFFERENT_CLASSES when final is "different", else None
#:   planted      None for a real pair; "different" / "same" = the kit's known answer for a planted item
#:   first_round  the first round's outcome (two reads, a third on disagreement)
#:   panel        True when the unit went to the check panel (flagged, or drawn as a filler)
#:   filler       True when it went there as a filler (it came out "same" in the first round)
#:   reads        how many reads the unit took in all
LABEL_KEYS = (
    "pair_id",
    "lang",
    "final",
    "class",
    "planted",
    "first_round",
    "panel",
    "filler",
    "reads",
)


class SchemaError(ValueError):
    """A record, a file or a stamp is not of this schema. Nothing is repaired or defaulted."""


# ------------------------------------------------------------------------------------------------ seeded hashes
def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def unit_interval(seed: str, *parts: str) -> float:
    """A number in [0, 1) from a seed and the parts: the first 52 bits of their sha256."""
    return int(_digest(seed, *parts)[:13], 16) / float(1 << 52)


def split_of(seed: str, row_id: str) -> str:
    """The split of a row. It depends on the row id only, so it is the same in every method and every run."""
    u = unit_interval(seed, "split", row_id)
    if u < FIT_SHARE:
        return SPLIT_FIT
    return SPLIT_CHECK if u < TUNE_SHARE else SPLIT_HELD


def stratum_of(n_facts: int) -> str:
    return STRATUM_HEAD if n_facts >= HEAD_MIN_FACTS else STRATUM_TAIL


def pair_prn(seed: str, row_id: str, key_id: str) -> float:
    """The pair's one random number (see the module text). Ties are broken by :func:`pair_id`."""
    return unit_interval(seed, "pair", row_id, key_id)


def pair_id(seed: str, row_id: str, key_id: str) -> str:
    """The opaque id of a real pair: it does not reveal the row, the key, a method or an order."""
    return "p" + _digest(seed, "pair-id", row_id, key_id)[:20]


def planted_id(seed: str, lang: str, n: int) -> str:
    """The id of the label kit's n-th planted item in a language. The leading ``x`` keeps it apart from a real
    pair's id in a label file; a labeller sees neither prefix (the kit renders its own unit numbers)."""
    return "x" + _digest(seed, "planted", lang, str(n))[:20]


def is_planted_id(ident: str) -> bool:
    return ident.startswith("x")


# ------------------------------------------------------------------------------------------------ canonical bytes
def dumps(obj: Any) -> str:
    """The one JSON form of this kit: keys in the order given, no ASCII escaping, compact. One line, no newline."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def lines_text(records: Iterable[Mapping[str, Any]]) -> str:
    """The exact text of a JSONL file of this kit: one :func:`dumps` line per record, each ended by LF."""
    return "".join(dumps(r) + "\n" for r in records)


def split_lines(text: str) -> list[str]:
    """The lines of a JSONL text, split on LF ONLY (OI-740: U+2028 and U+0085 may sit raw inside a string)."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
    return parts


# ------------------------------------------------------------------------------------------------ validation
def _keys(what: str, rec: Any, keys: Sequence[str]) -> None:
    if not isinstance(rec, dict) or tuple(rec.keys()) != tuple(keys):
        got = tuple(rec.keys()) if isinstance(rec, dict) else type(rec).__name__
        raise SchemaError(f"{what}: keys must be exactly {tuple(keys)} in that order, got {got}")


def validate_side(side: Any, *, max_examples: int, what: str = "side") -> None:
    _keys(what, side, SIDE_KEYS)
    for k in ("name", "language", "value_type"):
        if not isinstance(side[k], str) or not side[k]:
            raise SchemaError(f"{what}.{k}: a non-empty string is required")
    if side["dimension"] is not None and not isinstance(side["dimension"], str):
        raise SchemaError(f"{what}.dimension: a string or null")
    ex = side["examples"]
    if not isinstance(ex, list) or not 1 <= len(ex) <= max_examples:
        raise SchemaError(f"{what}.examples: 1 to {max_examples} example facts are required")
    for i, e in enumerate(ex):
        _keys(f"{what}.examples[{i}]", e, EXAMPLE_KEYS)
        if not all(isinstance(e[k], str) and e[k] for k in EXAMPLE_KEYS):
            raise SchemaError(f"{what}.examples[{i}]: entity and value must be non-empty strings")


def validate_draw_line(rec: Any) -> None:
    """One line of a draw file. Raises :class:`SchemaError`; returns nothing."""
    _keys("draw line", rec, DRAW_KEYS)
    if not isinstance(rec["pair_id"], str) or not rec["pair_id"].startswith("p"):
        raise SchemaError("draw line: pair_id must be a real pair's id")
    if rec["lang"] not in LANGS:
        raise SchemaError(f"draw line: lang must be one of {LANGS}")
    if not isinstance(rec["order"], int) or isinstance(rec["order"], bool) or rec["order"] < 0:
        raise SchemaError("draw line: order must be a non-negative integer")
    validate_side(rec["foreign"], max_examples=UNIT_EXAMPLES, what="foreign")
    validate_side(rec["key"], max_examples=UNIT_EXAMPLES, what="key")
    validate_side(rec["foreign_full"], max_examples=PANEL_EXAMPLES, what="foreign_full")
    validate_side(rec["key_full"], max_examples=PANEL_EXAMPLES, what="key_full")


def validate_label_line(rec: Any) -> None:
    """One line of a label file. Raises :class:`SchemaError`; returns nothing."""
    _keys("label line", rec, LABEL_KEYS)
    if not isinstance(rec["pair_id"], str) or rec["pair_id"][:1] not in ("p", "x"):
        raise SchemaError("label line: pair_id must be a real pair's id or a planted item's id")
    if rec["lang"] not in LANGS:
        raise SchemaError(f"label line: lang must be one of {LANGS}")
    if rec["final"] not in FINALS or rec["first_round"] not in FINALS:
        raise SchemaError(f"label line: final and first_round must be one of {FINALS}")
    if (rec["class"] is not None) != (rec["final"] == FINAL_DIFFERENT):
        raise SchemaError("label line: class is set exactly when final is 'different'")
    if rec["class"] is not None and rec["class"] not in DIFFERENT_CLASSES:
        raise SchemaError(f"label line: class must be one of {DIFFERENT_CLASSES}")
    planted = rec["planted"]
    if planted not in (None, PLANTED_DIFFERENT, PLANTED_SAME):
        raise SchemaError("label line: planted must be null, 'different' or 'same'")
    if (planted is not None) != is_planted_id(rec["pair_id"]):
        raise SchemaError("label line: planted is set exactly on a planted item's id")
    for k in ("panel", "filler"):
        if not isinstance(rec[k], bool):
            raise SchemaError(f"label line: {k} must be true or false")
    if rec["filler"] and not rec["panel"]:
        raise SchemaError("label line: a filler is a panel unit")
    if not rec["panel"] and rec["final"] != FINAL_SAME:
        raise SchemaError("label line: a final other than 'same' needs the check panel")
    if not isinstance(rec["reads"], int) or isinstance(rec["reads"], bool) or rec["reads"] < 2:
        raise SchemaError("label line: reads must be an integer of 2 or more")


def counted(rec: Mapping[str, Any]) -> bool:
    """Does this unit COUNT (plan B1)? Final "different", or still undecided after the panel. The same reading
    serves a real pair (it counts against the method) and a planted item (a planted "different" was caught)."""
    return rec["final"] != FINAL_SAME


# ------------------------------------------------------------------------------------------------ files and stamps
def draw_name(stage: str, lang: str, method: str | None = None) -> str:
    """The base name of a draw: ``fit-ru``, ``check-zh``, ``tail1-fa-M4`` ... A step's draws name their method; the
    tuning draws do not (FIT serves one threshold, CHECK is shared by every method)."""
    if stage not in STAGES or lang not in LANGS:
        raise SchemaError(f"draw name: unknown stage {stage!r} or language {lang!r}")
    if (method is None) != (stage in TUNING_STAGES):
        raise SchemaError("draw name: a step's draw names its method, a tuning draw does not")
    return f"{stage}-{lang}" if method is None else f"{stage}-{lang}-{method}"


#: where the files of a draw sit under a run root (each a function of the draw's name)
def draw_path(name: str) -> str:
    return f"local-only/draws/{name}.jsonl"


def members_path(name: str) -> str:
    """The scorer's own key of a draw (pair id -> row, key, methods, stratum). Never read by the label kit."""
    return f"local-only/draws/{name}.members.jsonl"


def draw_stamp_path(name: str) -> str:
    return f"counts/draw-{name}.json"


def label_path(name: str) -> str:
    return f"local-only/labels/{name}.labels.jsonl"


def label_stamp_path(name: str) -> str:
    return f"counts/labels-{name}.json"


def draw_stamp(name: str, text: str, *, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The stamp of a draw file's exact text: counts and hashes only, committable."""
    recs = [json.loads(ln) for ln in split_lines(text)]
    for r in recs:
        validate_draw_line(r)
    if [r["order"] for r in recs] != list(range(len(recs))):
        raise SchemaError(f"draw {name}: order must run 0..n-1 in file order")
    if len({r["pair_id"] for r in recs}) != len(recs):
        raise SchemaError(f"draw {name}: a pair id repeats")
    out: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "draw": name,
        "sha256": sha256_text(text),
        "n": len(recs),
    }
    out.update(extra or {})
    return out


def label_stamp(
    name: str, draw_sha256: str, text: str, *, extra: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The stamp of a label file's exact text, bound to its draw by the draw file's sha256. Counts only."""
    recs = [json.loads(ln) for ln in split_lines(text)]
    for r in recs:
        validate_label_line(r)
    if len({r["pair_id"] for r in recs}) != len(recs):
        raise SchemaError(f"labels {name}: a unit id repeats")
    real = [r for r in recs if r["planted"] is None]
    out: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "draw": name,
        "draw_sha256": draw_sha256,
        "sha256": sha256_text(text),
        "n_real": len(real),
        "n_planted_different": sum(r["planted"] == PLANTED_DIFFERENT for r in recs),
        "n_planted_same": sum(r["planted"] == PLANTED_SAME for r in recs),
        "real_final": {f: sum(r["final"] == f for r in real) for f in FINALS},
    }
    out.update(extra or {})
    return out


def check_labels_cover_draw(draw_text: str, label_text: str) -> None:
    """Every real pair of the draw has exactly one label line, and no label line names a pair outside the draw."""
    want = {json.loads(ln)["pair_id"] for ln in split_lines(draw_text)}
    got = [json.loads(ln) for ln in split_lines(label_text)]
    have = {r["pair_id"] for r in got if r["planted"] is None}
    if want != have:
        raise SchemaError(
            f"labels do not cover the draw: {len(want - have)} pair(s) unlabelled, {len(have - want)} not of this draw"
        )
