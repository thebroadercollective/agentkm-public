"""XPROMPT B5 — SYNTHESIZED OUTPUTS for the C3 / C4 harness (session 146; DESIGN-XPROMPT r1.1 D#10.5; TASKPLAN-XB2 r2
XB2-E; K0 r2 section 4 and the rules data's ``known_bads`` / ``kb_map``).

Every known-good and known-bad here is a SYNTHESIZED OUTPUT: a copy of an arm's stored output with the damage (or the
repair) written into it. The inputs of a run (chunk text, prompt, request) are never touched (R-139-13, memory
"known-worse = synthesized outputs"). Each synthesizer is a pure function of (material, level, seed) and returns the
new material and a :class:`Plant` record that prints, per language, the eligible count, the REQUESTED count (the
level's share of the eligible items) and the PLANTED count (what was really changed). A known-bad that plants 0 in a
language is NOT APPLICABLE there, never "blind" (K-8 (b)).

Materials (the shapes of TASKPLAN-XB2 section 3.2; this module adds keys, never renames):
  side rows      ``xp-side/1``, one row a (unit, run): chunks[] with entities[], relations[], claims[]
  derived rows   one row a (unit, run): drops[] (one item a dropped item a generation), unit_verdicts, ...
  calls rows     one row a call, no text: unit (the ledger unit label), class, finish_reason, ...
  predictions    the XC2 harness shape (``xc2.run.unit_row``): one row a (pid, rep) with claims[] ([P] of D#10.5)

The registry (:data:`SYNTHS`):
  KG1  side   kind from P4's lowercase rule on cased scripts, type from the census map (DESIGN section 3's table);
              its QUOTE HALF is KG-Q at s = 1.00 (DESIGN-G1 section 5, card section 8; "snap" = D#10.5's original,
              normalisation-only quotes snapped, kept as an option); claims untouched
  KG-Q side   a seeded share of the stored relations NOT located exactly once (the scorer's locator) given a quote
              that IS (a run of characters of the own chunk that occurs once): G1's ladder (DESIGN-G1 section 4)
  KB1  side / predictions   facts whose subject is a lowercase common noun dropped (P4's rule; plants 0 in zh, fa)
  KB2  side / predictions   a share of facts re-pointed to another subject of the same chunk / passage
  KB3  side   a share of relation quotes damaged (an ellipsis injected, or two fragments joined) and / or a share of
              relations dropped; claims and entities untouched
  KB4  side   every entry marked named, every type forced to the nearest (the census map, else concept)
  KB6  side   every entry marked generic (type null)
  KB7  side / predictions   facts whose subject is a noun for the document being read dropped (census docnouns)
  KB8  side + derived   a share of the stored facts turned into dangling-subject drops the union did not recover
              (the window's planted form; before the tag KB8 is XB2-B's stub mode ``late``)
  KB9  calls   a share of each call group's top calls turned into window-ended calls (finish ``length``); since D-1381
              the window plants nothing for H2 (rules window.h2_arithmetic, in c3c4) and before the tag KB9 is
              XB2-B's stub mode ``runaway``: this planted form is kept for harness use only
  KB10 side   every stored fact dropped from a seeded share of the fact units of each chunk, any language (the
              language-agnostic substitute of K-8, registered beside D#10.5: CD-14)
  KB11 side   (a label-file synth) a seeded share of the surfaces the M12 label file calls a name removed from X's
              LISTING (card 13 C4: L5's known-bad; KB6 targets L4 alone)

C1 PAIRS (for XB2-C's ``legr_score c1``): :func:`c1_pairs` writes, per probe, a run whose side rows differ from the
original only in ways no score may see: entity / relation / claim order, JSON key order, trailing whitespace in
fields outside every key, and (raw layer) a consistent renumbering of the local entity ids; and the WHITESPACE-CODEPOINT
pairs (NBSP, U+2028, U+2029, U+0085, the C1 controls, written into quotes and surfaces), which production's exact keys
DO see: class ``whitespace_codepoint``, one pair a codepoint, for XB2-C's scorer = production check (RV2 M3,
D-1390, D-1394).

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xprompt.synth plant --kb KB10 --level 0.1 --run-dir D \\
        --out O [--frames F] [--rules R] [--labels L (KB11)] [--dropped S (KB3)] [--seed S] [--as-x]
    PYTHONPATH=... python -m xprompt.synth c1-pairs --runs D [D ...] --frames F --out DIR

--frames: xp-frames/1, xp-s0-texts/1 (s0_adapter) or the Leg R manifest (xp-legr/1), read by legr_score.load_frames.

Output on stdout: one ``XP-SYNTH`` line a known-bad with requested / planted per language (counts only). Text-bearing
outputs go only under a ``local-only`` directory (LANE.09): the CLI refuses an --out outside one.

No model, no database, no network.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import sys
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

SIDE_SCHEMA = "xp-side/1"
#: the dangling-subject drop kind of sidefile's derived rows (TASKPLAN-XB2 3.2; unit_extract_xp1's counter name)
DROP_CLAIM_DANGLING = "claims_subject_dangling"
XP1_DANGLING_COUNTER = "xp1." + DROP_CLAIM_DANGLING
#: the generation label a planted drop carries (a planted item never claims to come from a real pass)
SYNTH_GENERATION = "synth"
#: the census's coarse class -> the xp1 type (DESIGN-XPROMPT section 3, "Why these ten": quantity_metric, other and
#: unknown get NO type)
CENSUS_TO_XP1_TYPE: dict[str, str | None] = {
    "document_work": "document",
    "abstract_method": "concept",
    "concept": "concept",
    "product_device_material": "product",
    "system_software_tech": "system",
    "organization": "organization",
    "person": "person",
    "place": "place",
    "standard_legal": "standard",
    "event_time": "event",
    "quantity_metric": None,
    "unknown": None,
}
#: KB4's forced type when the census map gives none ("every type forced to the nearest"; concept is the widest of the
#: ten, D#3)
KB4_FALLBACK_TYPE = "concept"
#: KB3's damage needs a quote long enough to cut in three; a shorter quote is counted ineligible
KB3_MIN_QUOTE = 12
ELLIPSIS = " ... "
_MARK = re.compile(r"\[\[u\d+\]\]\s?")
_ID = re.compile(r"^e(\d+)$")


class SynthRefused(RuntimeError):
    """A synthesizer cannot run on the material it was given (a missing unit table, census, text); never a partial
    output."""


# ================================================================================================== selection, plants


def round_half_up(x: Fraction) -> int:
    return math.floor(x + Fraction(1, 2))


def requested_count(share: float, n: int) -> int:
    """The number of items a share asks for among n eligible ones (half up; exact on the decimal the rules data
    states, never a float product)."""
    return round_half_up(Fraction(str(share)) * n)


def _rank(seed: str, tag: str, key: str) -> str:
    return hashlib.sha256(f"{seed}\x1f{tag}\x1f{key}".encode()).hexdigest()


def choose(keys: Iterable[str], share: float, seed: str, tag: str) -> list[str]:
    """The seeded choice of ``requested_count(share, n)`` keys: ranked by sha256(seed, tag, key), ties by key."""
    ks = sorted(set(keys))
    k = requested_count(share, len(ks))
    return sorted(ks, key=lambda x: (_rank(seed, tag, x), x))[:k]


def allocate(groups: Mapping[str, int], share: float, seed: str, tag: str) -> dict[str, int]:
    """Largest-remainder allocation of ``requested_count(share, total)`` over groups of the given sizes: each group
    gets the floor or the ceiling of its own share, the total is exact; remainders tie-broken by the seeded rank."""
    total = sum(groups.values())
    want = requested_count(share, total)
    q = Fraction(str(share))
    base = {g: math.floor(q * n) for g, n in groups.items()}
    left = want - sum(base.values())
    order = sorted(groups, key=lambda g: (-(q * groups[g] - base[g]), _rank(seed, tag, g), g))
    for g in order[: max(0, left)]:
        if base[g] < groups[g]:
            base[g] += 1
    return base


@dataclass
class Plant:
    """What one synthesizer did: per language eligible / requested / planted (counts only)."""

    kb: str
    level: float | None
    material: str
    by_language: dict[str, dict[str, int]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def add(
        self, language: str, *, eligible: int = 0, requested: int = 0, planted: int = 0
    ) -> None:
        cell = self.by_language.setdefault(language, {"eligible": 0, "requested": 0, "planted": 0})
        cell["eligible"] += eligible
        cell["requested"] += requested
        cell["planted"] += planted

    def planted(self, language: str | None = None) -> int:
        if language is not None:
            return int(self.by_language.get(language, {}).get("planted", 0))
        return sum(int(c["planted"]) for c in self.by_language.values())

    def requested(self, language: str | None = None) -> int:
        if language is not None:
            return int(self.by_language.get(language, {}).get("requested", 0))
        return sum(int(c["requested"]) for c in self.by_language.values())

    def to_json(self) -> dict[str, Any]:
        return {
            "kb": self.kb,
            "level": self.level,
            "material": self.material,
            "by_language": {k: dict(v) for k, v in sorted(self.by_language.items())},
            "notes": list(self.notes),
        }

    def line(self) -> str:
        cells = " ".join(
            f"{lang}:req={c['requested']},planted={c['planted']},elig={c['eligible']}"
            for lang, c in sorted(self.by_language.items())
        )
        return f"XP-SYNTH {self.kb}@{self.level} material={self.material} {cells}".rstrip()


# ================================================================================================== the census (P4)


def census_p4() -> Any:
    """P4's census library from XB2-C's sha-doored copy (``xprompt.census.p4lib()``; TASKPLAN-XB2 3.4 C0: "XB2-E
    imports p4lib from that copy, never a second one")."""
    from xprompt import census

    return census.p4lib()


def census_p04b() -> Any:
    from xprompt import census

    return census.p04b()


def docnoun_test() -> Callable[[str, str], bool]:
    """(surface, language) -> whether the surface is a noun for the document being read: the census docnoun list
    (``xprompt.census.docnouns()``, compared through ``p4lib().norm``; en and ru only)."""
    from xprompt import census

    nouns = census.docnouns()
    norm = census.p4lib().norm

    def test(surface: str, language: str) -> bool:
        return norm(surface or "") in nouns.get(language, frozenset())

    return test


def lower_generic(surface: str, p4: Any) -> bool:
    """P4's lowercase-common-noun rule (``p4lib.t_lower``: cased script, no capital, no digit, not a pronoun); False
    for Han / Arabic script (untestable)."""
    return bool(p4.t_lower(surface or ""))


def xp1_type(type_guess: str | None, p4: Any) -> str | None:
    if not type_guess:
        return None
    return CENSUS_TO_XP1_TYPE.get(str(p4.coarse_class(type_guess)))


# ================================================================================================== units and text


UnitOf = Callable[[Mapping[str, Any], Mapping[str, Any]], "int | None"]


def stored_unit(_chunk: Mapping[str, Any], claim: Mapping[str, Any]) -> int | None:
    """A stored fact's unit number as the side row carries it (``sidefile.fact_unit``: the unit whose span its
    stored offsets name, by production's own unit builder; None when no single unit holds them)."""
    u = claim.get("unit")
    return u if isinstance(u, int) and not isinstance(u, bool) else None


def load_frames(path: Path) -> Any:
    """The chunk frames the SCORER reads (``legr_score.load_frames``: ``xp-frames/1``, the S0 text file
    ``xp-s0-texts/1``, or the Leg R manifest through its own door), so a synthesizer sees exactly the text and offsets
    the measures see."""
    from xprompt import legr_score

    return legr_score.load_frames(Path(path))


def _frame_chunks(frames: Any, clusters: Iterable[str]) -> dict[str, Any]:
    """chunk_id -> ChunkFrame for the given clusters (``Frames.of(cluster)``; a cluster the frames lack is skipped:
    the scorer refuses it on its own door)."""
    out: dict[str, Any] = {}
    for cl in sorted(set(clusters)):
        try:
            for f in frames.of(cl):
                out[str(f.chunk_id)] = f
        except (
            Exception
        ):  # the scorer's door names a missing cluster; a synthesizer plants on what it can read
            continue
    return out


def frame_texts(frames: Any, clusters: Iterable[str]) -> dict[str, str]:
    """chunk_id -> text of every frame of the given clusters."""
    return {cid: f.text for cid, f in _frame_chunks(frames, clusters).items()}


def frame_unit_of(frames: Any, clusters: Iterable[str]) -> UnitOf:
    """A stored fact's unit by THE ONE MAPPING the side writer stamps and the scorer re-derives
    (``sidefile.fact_unit`` on production's unit table of the frame: the unit whose span the stored offsets name, else
    the one unit containing them, else None), so a unit-keyed plant (KB8, KB10) lands on the units M7 / M9 count,
    also on material whose side rows carry no unit (S0 without text: ``unit_how`` no-text)."""
    from xprompt import sidefile

    by_chunk = _frame_chunks(frames, clusters)
    units: dict[str, tuple[tuple[int, int], ...]] = {}

    def unit_of(chunk: Mapping[str, Any], claim: Mapping[str, Any]) -> int | None:
        cid = str(chunk.get("chunk_id"))
        f = by_chunk.get(cid)
        if f is None:
            return stored_unit(chunk, claim)
        if cid not in units:
            units[cid] = tuple(sidefile.units_of(f.as_support_chunk()))
        return sidefile.fact_unit(
            units[cid], f.char_start, claim.get("char_start"), claim.get("char_end")
        )[0]

    return unit_of


# ================================================================================================== run directories


@dataclass
class RunData:
    """One run directory in memory (TASKPLAN-XB2 3.2; read and written through ``xprompt.sidefile``): run.json and the
    side, derived, calls, raw and predictions rows. A missing file reads as an empty list (the reader of a figure
    refuses what it needs and lacks, not this loader)."""

    run_id: str
    run_json: dict[str, Any]
    side: list[dict[str, Any]] = field(default_factory=list)
    derived: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    raw: list[dict[str, Any]] = field(default_factory=list)
    predictions: list[dict[str, Any]] = field(default_factory=list)

    def copy(self, run_id: str | None = None) -> RunData:
        return RunData(
            run_id=run_id or self.run_id,
            run_json=copy.deepcopy(self.run_json),
            side=copy.deepcopy(self.side),
            derived=copy.deepcopy(self.derived),
            calls=copy.deepcopy(self.calls),
            raw=copy.deepcopy(self.raw),
            predictions=copy.deepcopy(self.predictions),
        )


FILE_KINDS = ("side", "derived", "calls", "raw", "predictions")


def dump_line(obj: Any) -> str:
    """One canonical JSON line (``sidefile.canonical``)."""
    from xprompt.sidefile import canonical

    return canonical(obj)


def load_run(run_dir: Path) -> RunData:
    """A run directory through ``sidefile.load_run`` (its run.json names the run id; the file names are
    ``sidefile.file_names``)."""
    from xprompt import sidefile

    rf = sidefile.load_run(run_dir)
    rd = RunData(run_id=rf.run_id, run_json=dict(rf.run_json))
    for kind in FILE_KINDS:
        p = rf.path(kind)
        if p.exists():
            setattr(rd, kind, sidefile.read_jsonl(p))
    return rd


def write_run(rd: RunData, out_dir: Path) -> Path:
    """Write ``rd`` as a run directory through ``sidefile.write_jsonl`` (run.json's run_id, files and sha256 follow
    the rows). Refuses an existing directory: a synthesized run is written once."""
    from xprompt import sidefile

    out_dir = Path(out_dir)
    if out_dir.exists():
        raise SynthRefused(f"{out_dir}: exists (a synthesized run is written once)")
    out_dir.mkdir(parents=True)
    names = sidefile.file_names(rd.run_id)
    shas: dict[str, str] = {}
    files: dict[str, str] = {}
    for kind in FILE_KINDS:
        rows = getattr(rd, kind)
        if rows:
            shas[kind] = sidefile.write_jsonl(out_dir / names[kind], rows)
            files[kind] = names[kind]
    rj = dict(rd.run_json)
    rj["run_id"] = rd.run_id
    rj["files"] = files
    rj["sha256"] = shas
    if (
        "predictions" in shas
    ):  # a run.json stamps the predictions file IT holds, never an inherited one (legs_bounds)
        rj["predictions_sha256"] = shas["predictions"]
    else:
        rj.pop("predictions_sha256", None)
    (out_dir / "run.json").write_text(
        json.dumps(rj, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return out_dir


def mark_synth(rd: RunData, kb: str, plant: Plant | None, *, as_x: bool = False) -> RunData:
    """Stamp a synthesized run: adapter ``synth:<id>`` on run.json and every side row, of_record false, NOT A READING
    (TASKPLAN-XB2 3.4); with ``as_x`` the run is scored AS IF it were arm X (run X, arm X on run.json and on every
    side, derived, calls and raw row: the window's known-bad and known-good, K-1)."""
    adapter = f"synth:{kb}"
    rd.run_json["adapter"] = adapter
    rd.run_json["of_record"] = False
    rd.run_json["not_a_reading"] = True
    synth = dict(rd.run_json.get("synth") or {})
    synth["chain"] = [
        *list(synth.get("chain") or []),
        {"kb": kb, "plant": plant.to_json() if plant else None},
    ]
    rd.run_json["synth"] = synth
    if as_x:
        rd.run_json["arm"] = "X"
        rd.run_json["run"] = "X"
        rd.run_json["scored_as_x"] = True
    for row in rd.side:
        row["adapter"] = adapter
    if as_x:
        for kind in ("side", "derived", "calls", "raw"):
            for row in getattr(rd, kind):
                if "run" in row or kind == "side":
                    row["run"] = "X"
                if "arm" in row or kind == "side":
                    row["arm"] = "X"
    for row in rd.predictions:
        row["adapter"] = adapter
    return rd


# ================================================================================================== side-row walkers


def _chunk_language(row: Mapping[str, Any], chunk: Mapping[str, Any]) -> str:
    return str(chunk.get("language") or row.get("language") or "unknown")


def _claim_key(row: Mapping[str, Any], chunk: Mapping[str, Any], i: int) -> str:
    return f"{row.get('unit_id')}\x1e{chunk.get('chunk_id')}\x1e{i}"


def _drop_claims(rows: list[dict[str, Any]], picked: set[str]) -> dict[tuple[str, str], int]:
    """Remove the picked claims (by :func:`_claim_key`) in place; returns removed counts per (language, unit_id)."""
    removed: dict[tuple[str, str], int] = {}
    for row in rows:
        for ch in row.get("chunks") or []:
            keep = []
            for i, c in enumerate(ch.get("claims") or []):
                if _claim_key(row, ch, i) in picked:
                    k = (_chunk_language(row, ch), str(row.get("unit_id")))
                    removed[k] = removed.get(k, 0) + 1
                else:
                    keep.append(c)
            ch["claims"] = keep
    return removed


def _facts_by_language(
    rows: Sequence[Mapping[str, Any]],
    pred: Callable[[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]], bool],
) -> tuple[dict[str, list[str]], dict[str, int]]:
    """(language -> keys of the eligible stored facts, language -> all stored facts)."""
    elig: dict[str, list[str]] = {}
    total: dict[str, int] = {}
    for row in rows:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            for i, c in enumerate(ch.get("claims") or []):
                total[lang] = total.get(lang, 0) + 1
                if pred(row, ch, c):
                    elig.setdefault(lang, []).append(_claim_key(row, ch, i))
    return elig, total


def _drop_facts_where(
    rd: RunData,
    kb: str,
    level: float,
    seed: str,
    pred: Callable[[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]], bool],
) -> tuple[RunData, Plant]:
    out = rd.copy()
    elig, total = _facts_by_language(out.side, pred)
    plant = Plant(kb=kb, level=level, material="side")
    picked: set[str] = set()
    for lang in sorted(set(total) | set(elig)):
        keys = elig.get(lang, [])
        chosen = choose(keys, level, seed, f"{kb}:{lang}")
        picked.update(chosen)
        plant.add(lang, eligible=len(keys), requested=len(chosen), planted=0)
    removed = _drop_claims(out.side, picked)
    for (lang, _uid), n in removed.items():
        plant.add(lang, planted=n)
    return out, plant


# ================================================================================================== the known-good KG1


def nrm(s: str, p04b: Any | None = None) -> str:
    """The census's quote normaliser (p04b_quote_diag.nrm) when given, else its own definition (NFKC, casefold, the
    Farsi letter fold, whitespace collapse)."""
    if p04b is not None:
        return str(p04b.nrm(s))
    fa = str.maketrans({"ي": "ی", "ى": "ی", "ك": "ک", "‌": " ", "‍": "", "ـ": ""})
    return re.sub(
        r"\s+", " ", unicodedata.normalize("NFKC", s or "").casefold().translate(fa)
    ).strip()


def _norm_index(text: str, p04b: Any | None) -> tuple[str, list[int]]:
    """(the normalised text, for each normalised character the index of the source character it came from); the
    whitespace collapse maps a run of spaces to its first source character."""
    out: list[str] = []
    idx: list[int] = []
    prev_space = True  # strip leading whitespace
    for i, ch in enumerate(text):
        piece = nrm(ch, p04b) if not ch.isspace() else " "
        if ch.isspace() or piece == "":
            if ch.isspace() and not prev_space:
                out.append(" ")
                idx.append(i)
                prev_space = True
            continue
        for pc in piece:
            out.append(pc)
            idx.append(i)
        prev_space = False
    while out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


def snap_quote(quote: str, text: str, p04b: Any | None = None) -> str | None:
    """The exact source substring a normalisation-only quote stands for, or None: the quote (unit markers stripped)
    is not in the text as it stands, its normal form occurs EXACTLY ONCE in the text's normal form, and the snapped
    substring is found exactly once by production's locator (km.synth.relation_span)."""
    from km.synth.relation_span import locate_relation_span

    base = _MARK.sub("", quote or "")
    if not base or base in text:
        return None
    nq = nrm(base, p04b)
    if not nq:
        return None
    nt, idx = _norm_index(text, p04b)
    first = nt.find(nq)
    if first < 0 or nt.find(nq, first + 1) >= 0:
        return None
    s, e = idx[first], idx[first + len(nq) - 1] + 1
    snapped = text[s:e]
    if nrm(snapped, p04b) != nq:
        return None
    if (
        locate_relation_span(
            chunk_text=text, chunk_char_start=0, chunk_char_end=len(text), quote=snapped
        )
        is None
    ):
        return None
    return snapped


def kg1_side(
    rd: RunData,
    texts: Mapping[str, str],
    p4: Any,
    p04b: Any | None = None,
    *,
    frames: Any | None = None,
    quote_mode: str = "kgq",
) -> tuple[RunData, Plant]:
    """KG1 (D#10.5; its quote half per DESIGN-G1 section 5 and the card's section 8): kind from P4's rule on cased
    scripts (lowercase common noun -> generic, else named; an untestable script keeps its kind), type from the census
    map for a named entry (null for a generic one); claims untouched. THE QUOTE HALF: ``quote_mode`` "kgq" (the
    default) = KG-Q at s = 1.00, every relation not located exactly once gets a quote that is (needs ``frames``);
    "snap" = D#10.5's original, every normalisation-only quote snapped to the source text (``texts``). planted counts
    the quotes changed (the gain's channel); the kind and type fills are counted in notes."""
    if quote_mode == "kgq":
        if frames is None:
            raise SynthRefused(
                "KG1's quote half is KG-Q at 1.00 (DESIGN-G1): it needs the chunk frames"
            )
        base, qplant = kgq_plant(rd, frames, 1.0, "kg1:kgq:1.0")
        out = base
        plant = Plant(kb="KG1", level=None, material="side", by_language=qplant.by_language)
        plant.notes.append("quote half: KG-Q at s = 1.00 (DESIGN-G1 section 5)")
        texts = {}
    elif quote_mode == "snap":
        out = rd.copy()
        plant = Plant(kb="KG1", level=None, material="side")
    else:
        raise SynthRefused(f"KG1: quote_mode {quote_mode!r} is neither kgq nor snap")
    kinds = types = 0
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            for e in ch.get("entities") or []:
                verdict = p4.t_lower(str(e.get("surface") or ""))
                if verdict is None:
                    continue
                kind = "generic" if verdict else "named"
                e["kind"] = kind
                e["coarse_type"] = xp1_type(e.get("type_guess"), p4) if kind == "named" else None
                kinds += 1
                types += e["coarse_type"] is not None
            text = texts.get(str(ch.get("chunk_id")))
            rels = ch.get("relations") or []
            if text is None:
                if quote_mode == "snap":
                    plant.add(lang, eligible=0, requested=0, planted=0)
                continue
            elig = snapped_n = 0
            for r in rels:
                q = str(r.get("quote") or "")
                if not q or q in text:
                    continue
                elig += 1
                s = snap_quote(q, text, p04b)
                if s is not None:
                    r["quote"] = s
                    snapped_n += 1
            plant.add(lang, eligible=elig, requested=elig, planted=snapped_n)
    plant.notes.append(f"kind_filled={kinds} type_filled={types}")
    return out, plant


# ================================================================================================== KG-Q (DESIGN-G1)


def unique_quote(text: str, key: str, min_len: int = 16) -> str | None:
    """A run of characters of ``text`` that occurs EXACTLY ONCE in it (production's locator then finds it), chosen
    from a seeded start offset (sha256 of ``key``): the shortest run of at least ``min_len`` characters from that
    start that is unique, else from the text's start; the whole text as the last resort (it occurs once in itself).
    None for an empty text."""
    if not text:
        return None
    n = len(text)
    start = int(hashlib.sha256(key.encode()).hexdigest(), 16) % n
    for st in (start, 0):
        for ln in range(min(min_len, n - st), n - st + 1):
            sub = text[st : st + ln]
            first = text.find(sub)
            if sub and first >= 0 and text.find(sub, first + 1) < 0:
                return sub
    return text


def kgq_key(doc: str, chunk_id: str, i: int) -> str:
    return f"{doc}\x1e{chunk_id}\x1e{i}"


def kgq_census(rd: RunData, frames: Any) -> dict[str, Any]:
    """KG-Q's material of one run, by the scorer's own locator (``legr_score.located`` on the chunk frame, which
    ``legr_score`` counts M8.located_share with): ``rows`` {chunk language: {document: [located, relations]}} (every
    chunk adds its row, a chunk without relations [0, 0], as the scorer does) and ``open`` {chunk language:
    {document: [(key, has_replacement)]}}: the relations NOT located exactly once; ``replacement`` key -> a quote
    that IS (:func:`unique_quote` of the own chunk under a seed-free key, verified by the same locator). In memory
    only: the replacement is chunk text and is never written outside a run directory under local-only."""
    from xprompt import legr_score

    by_chunk = _frame_chunks(frames, [str(r.get("unit_id")) for r in rd.side])
    rows: dict[str, dict[str, list[int]]] = {}
    open_: dict[str, dict[str, list[tuple[str, bool]]]] = {}
    repl: dict[str, str] = {}
    for row in rd.side:
        uid = str(row.get("unit_id"))
        for ch in row.get("chunks") or []:
            cid = str(ch.get("chunk_id"))
            f = by_chunk.get(cid)
            if f is None:
                continue
            r_ = rows.setdefault(f.language, {}).setdefault(uid, [0, 0])
            for i, rel in enumerate(ch.get("relations") or []):
                r_[1] += 1
                if legr_score.located(f, str(rel.get("quote") or "")):
                    r_[0] += 1
                    continue
                k = kgq_key(uid, cid, i)
                q = unique_quote(f.text, f"kgq|{k}")
                ok = q is not None and legr_score.located(f, q)
                if ok:
                    repl[k] = str(q)
                open_.setdefault(f.language, {}).setdefault(uid, []).append((k, ok))
    return {"run_id": rd.run_id, "rows": rows, "open": open_, "replacement": repl}


def kgq_plant(
    rd: RunData,
    frames: Any,
    share: float,
    seed_string: str,
    *,
    docs: Iterable[str] | None = None,
    language: str | None = None,
    census: Mapping[str, Any] | None = None,
) -> tuple[RunData, Plant]:
    """KG-Q (DESIGN-G1 section 4; rules ``kgq.ladder``) as a synthesized OUTPUT: in the given documents of the run
    (all when None) and chunk language (None = every language: the one-cell reading), a seeded share of the stored
    relations NOT located exactly once (:func:`kgq_census`) get a quote that IS; ONE seeded draw over that pool
    (``choose`` under ``seed_string``, tag "kgq-pick"). Entities and claims are untouched. planted = quotes
    replaced; requested = the draw; a relation whose chunk holds no unique run stays (counted, never forced)."""
    cen = census if census is not None else kgq_census(rd, frames)
    want = None if docs is None else {str(d) for d in docs}
    plant = Plant(kb="KG-Q", level=share, material="side")
    pool: list[tuple[str, str, bool]] = []
    for lang, per in sorted(cen["open"].items()):
        if language is not None and lang != language:
            continue
        for doc, keys in sorted(per.items()):
            if want is None or doc in want:
                pool += [(lang, k, ok) for k, ok in keys]
    picked = set(choose([k for _l, k, _o in pool], share, seed_string, "kgq-pick"))
    for lang in sorted({lg for lg, _k, _o in pool}):
        mine = [(k, ok) for lg, k, ok in pool if lg == lang]
        plant.add(
            lang,
            eligible=len(mine),
            requested=sum(1 for k, _o in mine if k in picked),
            planted=sum(1 for k, ok in mine if ok and k in picked),
        )
    out = rd.copy()
    for row in out.side:
        uid = str(row.get("unit_id"))
        for ch in row.get("chunks") or []:
            for i, rel in enumerate(ch.get("relations") or []):
                k = kgq_key(uid, str(ch.get("chunk_id")), i)
                if k in picked and k in cen["replacement"]:
                    rel["quote"] = cen["replacement"][k]
    return out, plant


# ================================================================================================== KB1, KB2, KB7, KB10


def kb1_side(rd: RunData, level: float, seed: str, p4: Any) -> tuple[RunData, Plant]:
    """KB1: facts whose subject is a lowercase common noun dropped (K1 as an output), share ``level``."""
    return _drop_facts_where(
        rd,
        "KB1",
        level,
        seed,
        lambda _r, _ch, c: lower_generic(str(c.get("entity_surface") or ""), p4),
    )


def kb7_side(
    rd: RunData, level: float, seed: str, is_docnoun: Callable[[str, str], bool]
) -> tuple[RunData, Plant]:
    """KB7: facts whose subject is a noun for the document being read dropped (``is_docnoun(surface, language)``:
    the census docnoun list, en / ru only)."""
    return _drop_facts_where(
        rd,
        "KB7",
        level,
        seed,
        lambda r, ch, c: is_docnoun(str(c.get("entity_surface") or ""), _chunk_language(r, ch)),
    )


def kb2_side(rd: RunData, level: float, seed: str) -> tuple[RunData, Plant]:
    """KB2: a share of facts re-pointed to ANOTHER subject of the same chunk (the seeded first of the chunk's other
    distinct fact subjects); a fact whose chunk has one subject only is ineligible."""
    out = rd.copy()
    plant = Plant(kb="KB2", level=level, material="side")
    elig: dict[str, list[str]] = {}
    others: dict[str, list[str]] = {}
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            subs = sorted({str(c.get("entity_surface") or "") for c in ch.get("claims") or []})
            for i, c in enumerate(ch.get("claims") or []):
                cur = str(c.get("entity_surface") or "")
                alt = [s for s in subs if s != cur]
                if alt:
                    k = _claim_key(row, ch, i)
                    elig.setdefault(lang, []).append(k)
                    others[k] = alt
    picked: set[str] = set()
    for lang in sorted(elig):
        chosen = choose(elig[lang], level, seed, f"KB2:{lang}")
        picked.update(chosen)
        plant.add(lang, eligible=len(elig[lang]), requested=len(chosen))
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            for i, c in enumerate(ch.get("claims") or []):
                k = _claim_key(row, ch, i)
                if k in picked:
                    alt = sorted(others[k], key=lambda s, k=k: (_rank(seed, "KB2:to:" + k, s), s))
                    c["entity_surface"] = alt[0]
                    plant.add(lang, planted=1)
    return out, plant


def _unit_door(kb: str, n_facts: int, n_unitless: int, plant: Plant) -> None:
    """A unit-keyed known-bad needs the facts' unit numbers (the measure's own key, M9 / M7): material whose stored
    facts carry NO unit at all (an adapter without a unit table) refuses; facts with no single unit (sidefile's
    ``unit_how`` none) are left untouched and counted."""
    if n_facts and n_unitless == n_facts:
        raise SynthRefused(
            f"{kb}: none of the {n_facts} stored facts carries a unit number (no unit table)"
        )
    if n_unitless:
        plant.notes.append(f"facts_without_unit={n_unitless} (untouched)")


def kb10_side(
    rd: RunData,
    level: float,
    seed: str,
    unit_of: UnitOf = stored_unit,
) -> tuple[RunData, Plant]:
    """KB10 (K-8 substitute, CD-14): every stored fact dropped from a seeded share of the FACT UNITS of each chunk,
    any language. Per language the requested count is ``requested_count(level, fact units)``, allocated over the
    chunks by largest remainder (each chunk gets the floor or the ceiling of its own share); planted = the units
    emptied. Facts with no unit number stay (counted); material with no unit number at all refuses. Planted in EVERY
    language (DESIGN-S6B B9 m8: a per-language whole-rule line reads its own language's H3 alone)."""
    out = rd.copy()
    plant = Plant(kb="KB10", level=level, material="side")
    fact_units: dict[
        str, dict[str, list[int]]
    ] = {}  # lang -> chunk key -> unit numbers with a fact
    unitless = n_facts = 0
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            ck = f"{row.get('unit_id')}\x1e{ch.get('chunk_id')}"
            us: set[int] = set()
            for c in ch.get("claims") or []:
                n_facts += 1
                u = unit_of(ch, c)
                if u is None:
                    unitless += 1
                else:
                    us.add(u)
            fact_units.setdefault(lang, {})[ck] = sorted(us)
    _unit_door("KB10", n_facts, unitless, plant)
    drop: dict[str, set[int]] = {}
    for lang in sorted(fact_units):
        chunks = fact_units[lang]
        alloc = allocate({ck: len(u) for ck, u in chunks.items()}, level, seed, f"KB10:{lang}")
        n_units = sum(len(u) for u in chunks.values())
        req = sum(alloc.values())
        plant.add(lang, eligible=n_units, requested=req)
        for ck, units in chunks.items():
            chosen = sorted(units, key=lambda u, ck=ck: (_rank(seed, f"KB10:{ck}", str(u)), u))[
                : alloc[ck]
            ]
            drop[ck] = set(chosen)
    facts_removed = 0
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            ck = f"{row.get('unit_id')}\x1e{ch.get('chunk_id')}"
            gone = drop.get(ck, set())
            if not gone:
                continue
            keep = [
                c
                for c in ch.get("claims") or []
                if unit_of(ch, c) is None or unit_of(ch, c) not in gone
            ]
            facts_removed += len(ch.get("claims") or []) - len(keep)
            ch["claims"] = keep
            plant.add(lang, planted=len(gone))
    plant.notes.append(f"facts_removed={facts_removed}")
    return out, plant


# ================================================================================================== KB3, KB4, KB6


def damage_quote(q: str, mode: str) -> str:
    """An ellipsis injected into the middle third (``ellipsis``) or the middle third cut and the two fragments
    joined (``join``)."""
    a, b = len(q) // 3, 2 * len(q) // 3
    if mode == "ellipsis":
        return q[:a].rstrip() + ELLIPSIS + q[b:].lstrip()
    return q[:a].rstrip() + " " + q[b:].lstrip()


def kb3_side(
    rd: RunData,
    *,
    quotes: float = 0.0,
    dropped: float = 0.0,
    seed: str,
    texts: Mapping[str, str] | None = None,
) -> tuple[RunData, Plant]:
    """KB3: a share ``quotes`` of the relation quotes damaged (ellipsis / join alternate by seeded rank) and a share
    ``dropped`` of the relations dropped (chosen among the undamaged ones); claims and entities untouched. With
    ``texts`` a damaged quote counts as planted only when production's locator no longer finds it exactly once."""
    from km.synth.relation_span import locate_relation_span

    out = rd.copy()
    level = quotes if quotes else dropped
    plant = Plant(kb="KB3", level=level, material="side")
    plant.notes.append(f"quotes={quotes} dropped={dropped}")
    elig_q: dict[str, list[str]] = {}
    all_r: dict[str, list[str]] = {}
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            for i, r in enumerate(ch.get("relations") or []):
                k = _claim_key(row, ch, i)
                all_r.setdefault(lang, []).append(k)
                if len(str(r.get("quote") or "")) >= KB3_MIN_QUOTE:
                    elig_q.setdefault(lang, []).append(k)
    dmg: dict[str, str] = {}
    gone: set[str] = set()
    for lang in sorted(all_r):
        qk = choose(elig_q.get(lang, []), quotes, seed, f"KB3q:{lang}") if quotes else []
        for n, k in enumerate(sorted(qk, key=lambda x: (_rank(seed, "KB3mode", x), x))):
            dmg[k] = "ellipsis" if n % 2 == 0 else "join"
        rest = [k for k in all_r[lang] if k not in dmg]
        dk = choose(rest, dropped, seed, f"KB3d:{lang}") if dropped else []
        gone.update(dk)
        plant.add(
            lang,
            eligible=len(elig_q.get(lang, [])) + (len(rest) if dropped else 0),
            requested=len(qk) + len(dk),
        )
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            text = texts.get(str(ch.get("chunk_id"))) if texts is not None else None
            keep = []
            for i, r in enumerate(ch.get("relations") or []):
                k = _claim_key(row, ch, i)
                if k in gone:
                    plant.add(lang, planted=1)
                    continue
                if k in dmg:
                    new = damage_quote(str(r.get("quote") or ""), dmg[k])
                    r["quote"] = new
                    if (
                        text is None
                        or locate_relation_span(
                            chunk_text=text, chunk_char_start=0, chunk_char_end=len(text), quote=new
                        )
                        is None
                    ):
                        plant.add(lang, planted=1)
                keep.append(r)
            ch["relations"] = keep
    return out, plant


def _set_kinds(rd: RunData, kb: str, kind: str, p4: Any | None) -> tuple[RunData, Plant]:
    out = rd.copy()
    plant = Plant(kb=kb, level=1.0, material="side")
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            ents = ch.get("entities") or []
            for e in ents:
                e["kind"] = kind
                if kind == "named":
                    t = xp1_type(e.get("type_guess"), p4) if p4 is not None else None
                    e["coarse_type"] = t or KB4_FALLBACK_TYPE
                else:
                    e["coarse_type"] = None
            plant.add(lang, eligible=len(ents), requested=len(ents), planted=len(ents))
    return out, plant


def kb4_side(rd: RunData, p4: Any | None) -> tuple[RunData, Plant]:
    """KB4: every entry marked named, every type forced to the nearest (the census map, else concept)."""
    return _set_kinds(rd, "KB4", "named", p4)


def kb6_side(rd: RunData) -> tuple[RunData, Plant]:
    """KB6: every entry marked generic (type null)."""
    return _set_kinds(rd, "KB6", "generic", None)


def label_names(labels: Mapping[str, Any], rules: Mapping[str, Any]) -> set[tuple[str, str]]:
    """(chunk_id, surface) of every unit the label file (``xp-m12-labels/1``) calls a NAME by XB2-D's consolidation
    (``m12.final_label``: the VERDICT map, concept counted as a name)."""
    from xprompt import m12

    if labels.get("schema") != m12.LABELS_SCHEMA:
        raise SynthRefused(f"KB11: the label file's schema is not {m12.LABELS_SCHEMA!r}")
    return {
        (str(u["chunk_id"]), str(u["surface"]))
        for u in labels.get("units") or []
        if m12.final_label(rules, u.get("reads") or [])["final"] == m12.NAME
    }


def _named_type(e: Mapping[str, Any], p4: Any | None) -> str:
    """The type ``_set_kinds`` writes for a named entry: the census map of the type guess, else the fallback type."""
    t = xp1_type(e.get("type_guess"), p4) if p4 is not None else None
    return t or KB4_FALLBACK_TYPE


def label_truth(labels: Mapping[str, Any], rules: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """(chunk_id, surface) -> the label file's final word (``m12.final_label``, the verdict map): "name", "not a
    name", "unsure" or "UNRESOLVED"."""
    from xprompt import m12

    if labels.get("schema") != m12.LABELS_SCHEMA:
        raise SynthRefused(f"the label file's schema is not {m12.LABELS_SCHEMA!r}")
    return {
        (str(u["chunk_id"]), str(u["surface"])): str(
            m12.final_label(rules, u.get("reads") or [])["final"]
        )
        for u in labels.get("units") or []
    }


def kinds_from_labels(
    rd: RunData, labels: Mapping[str, Any], rules: Mapping[str, Any], p4: Any | None
) -> tuple[RunData, Plant]:
    """THE S3 DOOR's KIND RE-FILL (card 18 O1; DESIGN-S3DOOR; TASKPLAN-XB2 3.9 CN-13 (c)): every entity record of a
    (chunk, surface) the label file labels G (final "not a name") gets kind generic and type null; every other record
    gets kind named and its type as ``_set_kinds`` writes a named entry. Relations and claims untouched. planted =
    records set generic, by chunk language; the named count is in notes."""
    from xprompt import m12

    truth = label_truth(labels, rules)
    out = rd.copy()
    plant = Plant(kb="KG1-refill", level=None, material="side")
    named = 0
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            cid = str(ch.get("chunk_id"))
            ents = ch.get("entities") or []
            gen = 0
            for e in ents:
                if truth.get((cid, str(e.get("surface")))) == m12.NOT_NAME:
                    e["kind"], e["coarse_type"] = "generic", None
                    gen += 1
                else:
                    e["kind"], e["coarse_type"] = "named", _named_type(e, p4)
                    named += 1
            plant.add(lang, eligible=len(ents), requested=gen, planted=gen)
    plant.notes.append(f"records_named={named}")
    return out, plant


def l3_bar_share(s: float, d: float) -> float:
    """The share f of the keys labelled G re-marked named so that a known-good with truth share ``s`` reads a TRUE L3
    difference ``d`` (T_nn - FH; DESIGN-S3DOOR section 2): f = (s - D)(1 - s) / (s (1 - s + D))."""
    if not 0 < s < 1 or not 0 <= d <= s:
        raise SynthRefused(f"L3 bar share: s {s} and D {d} outside 0 < s < 1, 0 <= D <= s")
    return (s - d) * (1 - s) / (s * (1 - s + d))


def remark_named(
    rd: RunData,
    labels: Mapping[str, Any],
    rules: Mapping[str, Any],
    p4: Any | None,
    *,
    language: str,
    d: float,
    s: float,
    seed: str,
) -> tuple[RunData, Plant]:
    """THE BAR LINES "KG1-L3@<D>" (DESIGN-S3DOOR section 2 change (ii); CN-13 (c)): on the re-filled known-good, a
    seeded share f = ``l3_bar_share(s, d)`` of the (chunk, surface) keys the file labels G in chunks of ``language``
    is re-marked named (kind named, type as ``_set_kinds`` writes a named entry): ONE draw ``choose(keys, f, seed,
    "s3-l3:<language>:<D two decimals>")``, key = chunk id U+001E surface (kb11_side's key). planted = keys re-marked."""
    from xprompt import m12

    truth = label_truth(labels, rules)
    f = l3_bar_share(s, d)
    out = rd.copy()
    keys: list[str] = []
    for row in out.side:
        for ch in row.get("chunks") or []:
            if _chunk_language(row, ch) != language:
                continue
            cid = str(ch.get("chunk_id"))
            for surf in sorted({str(e.get("surface")) for e in ch.get("entities") or []}):
                if truth.get((cid, surf)) == m12.NOT_NAME:
                    keys.append(f"{cid}\x1e{surf}")
    picked = set(choose(keys, f, seed, f"s3-l3:{language}:{d:.2f}"))
    plant = Plant(kb=f"KG1-L3@{d:.2f}", level=d, material="side")
    plant.add(language, eligible=len(keys), requested=len(picked), planted=len(picked))
    plant.notes.append(f"share_f={f:.6f} truth_share={s}")
    for row in out.side:
        for ch in row.get("chunks") or []:
            cid = str(ch.get("chunk_id"))
            for e in ch.get("entities") or []:
                if f"{cid}\x1e{e.get('surface')}" in picked:
                    e["kind"], e["coarse_type"] = "named", _named_type(e, p4)
    return out, plant


def kb11_side(
    rd: RunData, level: float, seed: str, names: set[tuple[str, str]]
) -> tuple[RunData, Plant]:
    """KB11 (card 13 C4; rules known_bads.KB11; L5's known-bad, a label-file synth): a seeded share of the surfaces
    the label file calls a name, among those X LISTS, removed from X's listing (every entity record of that surface
    in that chunk); claims and relations untouched (L5's NR counts the surfaces each arm LISTED, D#10.4). The share
    is ONE seeded draw over the run's (chunk, surface) names (``choose``, tag "kb11"); planted by chunk language."""
    out = rd.copy()
    plant = Plant(kb="KB11", level=level, material="side")
    listed: list[tuple[str, str, str]] = []
    for row in out.side:
        for ch in row.get("chunks") or []:
            cid = str(ch.get("chunk_id"))
            lang = str(ch.get("language") or row.get("language") or "")
            for surf in sorted({str(e.get("surface")) for e in ch.get("entities") or []}):
                if (cid, surf) in names:
                    listed.append((lang, cid, surf))
    keys = [f"{cid}\x1e{surf}" for _l, cid, surf in listed]
    picked = set(choose(keys, level, seed, "kb11"))
    for lang in sorted({lg for lg, _c, _s in listed}):
        mine = [f"{c}\x1e{s_}" for lg, c, s_ in listed if lg == lang]
        n = sum(1 for k in mine if k in picked)
        plant.add(lang, eligible=len(mine), requested=n, planted=n)
    for row in out.side:
        for ch in row.get("chunks") or []:
            cid = str(ch.get("chunk_id"))
            ents = ch.get("entities") or []
            ch["entities"] = [e for e in ents if f"{cid}\x1e{e.get('surface')}" not in picked]
    return out, plant


# ================================================================================================== KB8, KB9 (window)


def claim_drop_key(unit: int | None, claim: Mapping[str, Any]) -> list[Any]:
    """The derived drop's claim key (TASKPLAN-XB2 3.2): (unit no, attribute_surface, value_raw)."""
    return [unit, claim.get("attribute_surface"), claim.get("value_raw")]


def _derived_row(rd: RunData, side_row: Mapping[str, Any]) -> dict[str, Any]:
    """The unit's own ``xp-derived/1`` row of the base run (KB8 keeps the base's derive layer whole; it never creates
    a row: DESIGN-S6 section 3, D-1411)."""
    uid = side_row.get("unit_id")
    for d in rd.derived:
        if d.get("unit_id") == uid:
            return d
    raise SynthRefused(
        f"KB8 not applicable: no raw layer for unit {uid} (no derive row; none is invented)"
    )


def kb8_window(
    rd: RunData, level: float, seed: str, unit_of: UnitOf = stored_unit
) -> tuple[RunData, Plant]:
    """KB8 as the window plants it (kb_map: "planted in derived and side on a T run as a share of its stored facts"):
    per language a seeded share of the DISTINCT fact keys (chunk, unit, attribute_surface, value_raw) of the stored
    facts; every stored fact of a chosen key leaves the side rows (so the union does NOT recover it) and ONE
    ``claims_subject_dangling`` drop with that key enters the unit's derived row; the unit's doc_counters
    ``xp1.claims_subject_dangling`` grows by the same count (sidefile's derive door: the drops equal the counters).
    planted = distinct keys dropped; notes count the facts removed.
    THE DERIVE LAYER (DESIGN-S6 section 3, D-1411): the planted run's derive layer is the BASE run's derive rows, EVERY
    document kept, the planted drops appended where they fall (a document that receives none keeps its own row). A
    base run with no derive layer, or one missing a document's row, REFUSES ("not applicable: no raw layer"); no derive
    row is ever invented."""
    if not rd.derived:
        raise SynthRefused(
            "KB8 not applicable: no raw layer (the base run has no derive rows; none is invented)"
        )
    have = {str(d.get("unit_id")) for d in rd.derived}
    missing = sorted({str(r.get("unit_id")) for r in rd.side} - have)
    if missing:
        raise SynthRefused(
            f"KB8 not applicable: no raw layer for {len(missing)} document(s) of the base run (no derive row; "
            "none is invented)"
        )
    out = rd.copy()
    plant = Plant(kb="KB8", level=level, material="side+derived")
    keys: dict[str, dict[str, tuple[Mapping[str, Any], Mapping[str, Any], list[Any]]]] = {}
    unitless = n_facts = 0
    for row in out.side:
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            for c in ch.get("claims") or []:
                n_facts += 1
                u = unit_of(ch, c)
                if u is None:
                    unitless += 1
                    continue
                dk = claim_drop_key(u, c)
                k = f"{row.get('unit_id')}\x1e{ch.get('chunk_id')}\x1e{dump_line(dk)}"
                keys.setdefault(lang, {}).setdefault(k, (row, ch, dk))
    _unit_door("KB8", n_facts, unitless, plant)
    chosen: dict[str, tuple[Mapping[str, Any], Mapping[str, Any], list[Any]]] = {}
    for lang in sorted(keys):
        pick = choose(keys[lang], level, seed, f"KB8:{lang}")
        plant.add(lang, eligible=len(keys[lang]), requested=len(pick))
        for k in pick:
            chosen[k] = keys[lang][k]
    removed = 0
    per_unit: dict[str, int] = {}
    for row in out.side:
        uid = str(row.get("unit_id"))
        for ch in row.get("chunks") or []:
            lang = _chunk_language(row, ch)
            keep = []
            for c in ch.get("claims") or []:
                u = unit_of(ch, c)
                k = f"{uid}\x1e{ch.get('chunk_id')}\x1e{dump_line(claim_drop_key(u, c))}"
                if u is not None and k in chosen:
                    removed += 1
                else:
                    keep.append(c)
            ch["claims"] = keep
    for _k, (row, ch, dk) in sorted(chosen.items()):
        d = _derived_row(out, row)
        d.setdefault("drops", []).append(
            {
                "kind": DROP_CLAIM_DANGLING,
                "chunk_id": ch.get("chunk_id"),
                "gen": SYNTH_GENERATION,
                "pooled": True,
                "claim_key": dk,
                "subject_ref": None,
                "synth": "KB8",
            }
        )
        uid = str(row.get("unit_id"))
        per_unit[uid] = per_unit.get(uid, 0) + 1
        plant.add(_chunk_language(row, ch), planted=1)
    for row in out.side:
        n = per_unit.get(str(row.get("unit_id")), 0)
        if n:
            dc = row.setdefault("doc_counters", {})
            dc[XP1_DANGLING_COUNTER] = int(dc.get(XP1_DANGLING_COUNTER) or 0) + n
    for d in out.derived:
        n = per_unit.get(str(d.get("unit_id")), 0)
        ev = (d.get("doors") or {}).get("claims_events")
        if n and isinstance(ev, dict):
            ev[XP1_DANGLING_COUNTER] = int(ev.get(XP1_DANGLING_COUNTER) or 0) + n
    plant.notes.append(f"facts_removed={removed}")
    return out, plant


#: H2's call groups (rules data ``rules.H2.groups``; the scorer's ``legr_score.call_group`` names them)
H2_GROUPS = ("claims_top", "relstep_top")


def call_group(call: Mapping[str, Any]) -> str | None:
    """The M10 call group of a calls row, by the SCORER's own function (``legr_score.call_group`` on the ledger unit:
    claims_top | claims_bisected | relstep_top | relstep_single; None for the judge), so a plant lands exactly where
    H2 reads."""
    from xprompt.legr_score import call_group as scorer_group

    return scorer_group(str(call.get("unit") or call.get("call_unit") or "") or None)


def kb9_window(rd: RunData, level: float, seed: str) -> tuple[RunData, Plant]:
    """KB9 as the window plants it (kb_map: "planted not-stop rows in calls as a share of a group's top calls"): per
    call group a seeded share of its top calls that ended ``stop`` turned into window-ended calls (finish_reason
    ``length``, stop_reason null). The 'language' of the plant is the group (H2 pools languages)."""
    out = rd.copy()
    plant = Plant(kb="KB9", level=level, material="calls")
    groups: dict[str, list[str]] = {}
    for i, c in enumerate(out.calls):
        g = call_group(c)
        if g in H2_GROUPS and c.get("finish_reason") == "stop":
            groups.setdefault(g, []).append(f"{i:09d}")
    for g in sorted(groups):
        pick = set(choose(groups[g], level, seed, f"KB9:{g}"))
        plant.add(g, eligible=len(groups[g]), requested=len(pick))
        for k in pick:
            c = out.calls[int(k)]
            c["finish_reason"] = "length"
            c["stop_reason"] = None
            c["synth"] = "KB9"
            plant.add(g, planted=1)
    return out, plant


# ================================================================================================== [P]: predictions


def _pred_drop(
    rd: RunData,
    kb: str,
    level: float,
    seed: str,
    pred: Callable[[Mapping[str, Any], Mapping[str, Any]], bool],
) -> tuple[RunData, Plant]:
    out = rd.copy()
    plant = Plant(kb=kb, level=level, material="predictions")
    elig: dict[str, list[str]] = {}
    for row in out.predictions:
        lang = str(row.get("language") or "unknown")
        for i, c in enumerate(row.get("claims") or []):
            if pred(row, c):
                elig.setdefault(lang, []).append(f"{row.get('pid')}\x1e{row.get('rep')}\x1e{i}")
    picked: set[str] = set()
    langs = sorted({str(r.get("language") or "unknown") for r in out.predictions})
    for lang in langs:
        keys = elig.get(lang, [])
        chosen = choose(keys, level, seed, f"{kb}:{lang}")
        picked.update(chosen)
        plant.add(lang, eligible=len(keys), requested=len(chosen))
    for row in out.predictions:
        lang = str(row.get("language") or "unknown")
        keep = []
        for i, c in enumerate(row.get("claims") or []):
            if f"{row.get('pid')}\x1e{row.get('rep')}\x1e{i}" in picked:
                plant.add(lang, planted=1)
            else:
                keep.append(c)
        row["claims"] = keep
    return out, plant


def kb1_predictions(rd: RunData, level: float, seed: str, p4: Any) -> tuple[RunData, Plant]:
    """KB1 on [P]: the cache alone scores it (a dropped fact leaves its key fact unmatched, D#10.5)."""
    return _pred_drop(
        rd, "KB1", level, seed, lambda _r, c: lower_generic(str(c.get("entity_surface") or ""), p4)
    )


def kb7_predictions(
    rd: RunData, level: float, seed: str, is_docnoun: Callable[[str, str], bool]
) -> tuple[RunData, Plant]:
    return _pred_drop(
        rd,
        "KB7",
        level,
        seed,
        lambda r, c: is_docnoun(str(c.get("entity_surface") or ""), str(r.get("language") or "")),
    )


def kb2_predictions(rd: RunData, level: float, seed: str) -> tuple[RunData, Plant]:
    """KB2 on [P]: a share of facts re-pointed to another subject of the same passage; a re-pointed fact carries the
    synthesized label DIFFERENT by construction (D#10.5), marked ``synth_repointed`` for the S3 half."""
    out = rd.copy()
    plant = Plant(kb="KB2", level=level, material="predictions")
    elig: dict[str, list[str]] = {}
    alts: dict[str, list[str]] = {}
    for row in out.predictions:
        lang = str(row.get("language") or "unknown")
        subs = sorted({str(c.get("entity_surface") or "") for c in row.get("claims") or []})
        for i, c in enumerate(row.get("claims") or []):
            alt = [s for s in subs if s != str(c.get("entity_surface") or "")]
            if alt:
                k = f"{row.get('pid')}\x1e{row.get('rep')}\x1e{i}"
                elig.setdefault(lang, []).append(k)
                alts[k] = alt
    picked: set[str] = set()
    for lang in sorted({str(r.get("language") or "unknown") for r in out.predictions}):
        chosen = choose(elig.get(lang, []), level, seed, f"KB2:{lang}")
        picked.update(chosen)
        plant.add(lang, eligible=len(elig.get(lang, [])), requested=len(chosen))
    for row in out.predictions:
        lang = str(row.get("language") or "unknown")
        for i, c in enumerate(row.get("claims") or []):
            k = f"{row.get('pid')}\x1e{row.get('rep')}\x1e{i}"
            if k in picked:
                alt = sorted(alts[k], key=lambda s, k=k: (_rank(seed, "KB2:to:" + k, s), s))
                c["entity_surface"] = alt[0]
                c["synth_repointed"] = True
                plant.add(lang, planted=1)
    return out, plant


def split_reps(rd: RunData) -> tuple[RunData, RunData]:
    """[P]'s KG0: rep 0 and rep 1 of one predictions file as two runs (T = rep 0, X = rep 1; each keeps its rep
    field), for ``legs_bounds --t --x``."""
    reps = sorted({int(r.get("rep", 0)) for r in rd.predictions})
    if len(reps) < 2:
        raise SynthRefused("KG0 needs two reps in the predictions file")
    a, b = rd.copy(rd.run_id + "~rep0"), rd.copy(rd.run_id + "~rep1")
    a.predictions = [r for r in a.predictions if int(r.get("rep", 0)) == reps[0]]
    b.predictions = [r for r in b.predictions if int(r.get("rep", 0)) == reps[1]]
    return a, b


# ================================================================================================== C1 pairs


#: C1 probes (EVAL.03): each changes only what no score may see
C1_PROBES = ("entity_order", "key_order", "trailing_ws", "id_renumber")
#: fields outside every key a measure reads (the union keys of unit_extract._ent_key / _rel_key and the derived claim
#: key): the trailing-whitespace probe touches these only
C1_FREE_FIELDS = {
    "claims": ("attribute_hint", "source_confidence"),
    "entities": (),
    "relations": (),
}


#: C1 WHITESPACE-CODEPOINT probes (review RV2 M3, D-1390): each writes ONE kind of codepoint into every quote and
#: surface of a copy of the run's side rows (a synthesized output). Production's keys are exact (EVAL.12), so these
#: pairs are NOT irrelevant pairs: they move what production moves (G1 / X1 by the locator, H1's strict key), and
#: XB2-C's ``legr_score c1`` shows scorer = production on each (pairs.json class ``whitespace_codepoint``).
#: Mode ``space``: the codepoint replaces the string's first interior space (a whitespace variant of it); mode
#: ``insert``: it is inserted before that space (at the middle when there is none). Every C1 control (U+0080 ..
#: U+009F) is its own pair (D-1394); a probe is a pure function of the string, so references stay consistent.
C1_WS_PROBES: dict[str, tuple[str, tuple[str, ...]]] = {
    "ws_nbsp": ("space", ("\u00a0",)),
    "ws_u2028": ("space", ("\u2028",)),
    "ws_u2029": ("space", ("\u2029",)),
    "ws_u0085": ("space", ("\u0085",)),
    # ONE pair per C1 control (D-1394), so legr_score c1 shows scorer = production per codepoint; U+0085 is ws_u0085
    **{f"ws_c1_u{c:04x}": ("insert", (chr(c),)) for c in range(0x80, 0xA0) if c != 0x85},
}
#: the quote and surface fields the whitespace-codepoint probes write into (every other field stays byte-equal)
C1_WS_FIELDS = {
    "relations": ("quote", "subj_surface", "obj_surface"),
    "entities": ("surface",),
    "claims": ("entity_surface", "quote"),
}


def ws_variant(s: str, mode: str, cps: tuple[str, ...]) -> str:
    """``s`` with one codepoint of ``cps`` written in (see :data:`C1_WS_PROBES`); a pure function of ``s``."""
    if not s:
        return s
    cp = (
        cps[0]
        if len(cps) == 1
        else cps[int(hashlib.sha256(s.encode("utf-8")).hexdigest(), 16) % len(cps)]
    )
    i = s.find(" ", 1)
    if 0 < i < len(s) - 1:
        return s[:i] + cp + s[i + 1 :] if mode == "space" else s[:i] + cp + s[i:]
    m = len(s) // 2
    return s[:m] + cp + s[m:]


def _reverse_keys(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _reverse_keys(obj[k]) for k in reversed(list(obj))}
    if isinstance(obj, list):
        return [_reverse_keys(v) for v in obj]
    return obj


def renumber_ids(answer: str) -> str | None:
    """A raw xp1 answer with every local entity id ``e<n>`` renumbered consistently (``e<n>`` -> ``e<n + 1000>``), or
    None when the answer does not parse (nothing to renumber)."""
    try:
        got = json.loads(answer)
    except (ValueError, TypeError):
        return None

    def walk(o: Any) -> Any:
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        if isinstance(o, str):
            m = _ID.match(o)
            if m:
                return f"e{int(m.group(1)) + 1000}"
        return o

    return json.dumps(walk(got), ensure_ascii=False)


def _renumber_ref(v: Any) -> Any:
    m = _ID.match(v) if isinstance(v, str) else None
    return f"e{int(m.group(1)) + 1000}" if m else v


def c1_variant(rd: RunData, probe: str) -> tuple[RunData, int]:
    """One C1 variant of a run and the number of items it moved."""
    out = rd.copy(f"{rd.run_id}~c1-{probe}")
    moved = 0
    if probe == "entity_order":
        for row in out.side:
            for ch in row.get("chunks") or []:
                for kind in ("entities", "relations", "claims"):
                    items = ch.get(kind) or []
                    moved += len(items) if len(items) > 1 else 0
                    ch[kind] = list(reversed(items))
            row["chunks"] = list(reversed(row.get("chunks") or []))
        out.calls = list(reversed(out.calls))
    elif probe == "key_order":
        for kind in ("side", "derived", "calls"):
            rows = getattr(out, kind)
            setattr(out, kind, [_reverse_keys(r) for r in rows])
            moved += len(rows)
    elif probe == "trailing_ws":
        for row in out.side:
            for ch in row.get("chunks") or []:
                for kind, fields in C1_FREE_FIELDS.items():
                    for item in ch.get(kind) or []:
                        for f in fields:
                            if isinstance(item.get(f), str):
                                item[f] = item[f] + " \t"
                                moved += 1
    elif probe in C1_WS_PROBES:
        mode, cps = C1_WS_PROBES[probe]
        for row in out.side:
            for ch in row.get("chunks") or []:
                for kind, fields in C1_WS_FIELDS.items():
                    for item in ch.get(kind) or []:
                        for f in fields:
                            v = item.get(f)
                            if isinstance(v, str) and v:
                                item[f] = ws_variant(v, mode, cps)
                                moved += item[f] != v
    elif probe == "id_renumber":
        for d in out.derived:
            for drop in d.get("drops") or []:
                if (
                    "subject_ref" in drop
                    and _renumber_ref(drop["subject_ref"]) != drop["subject_ref"]
                ):
                    drop["subject_ref"] = _renumber_ref(drop["subject_ref"])
                    moved += 1
                rk = drop.get("relation_key")
                if isinstance(rk, list) and len(rk) == 4:
                    new = [_renumber_ref(rk[0]), rk[1], _renumber_ref(rk[2]), rk[3]]
                    if new != rk:
                        drop["relation_key"] = new
                        moved += 1
        for r in out.raw:
            new_resp = renumber_ids(str(r.get("response") or ""))
            if new_resp is not None and new_resp != r.get("response"):
                r["response"] = new_resp
                moved += 1
    else:
        raise SynthRefused(f"unknown C1 probe {probe!r}")
    return out, moved


def c1_pairs(runs: Sequence[RunData], frames: Path, out_dir: Path) -> dict[str, Any]:
    """Write the C1 pairs of one or more runs in the layout ``legr_score c1 --pairs`` scores: per probe and run,
    ``<out>/<probe>/a/<run id>`` (the run as given) and ``<out>/<probe>/b/<variant id>`` (the run transformed by the
    probe), ``<out>/frames.json`` (a byte copy of the chunk frames) and an index ``pairs.json`` (schema
    ``xp-c1-pairs/1``: probe, run, a, b (relative paths), moved, layer, class ``irrelevant`` (expect equal) or
    ``whitespace_codepoint`` (expect scorer = production; codepoints listed)). The id probe moves the derived drops' local
    entity refs and the raw answers (never a distinctness key: legr_score's C1 note)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=False)
    (out_dir / "frames.json").write_bytes(Path(frames).read_bytes())
    pairs = []
    for probe in (*C1_PROBES, *C1_WS_PROBES):
        ws = probe in C1_WS_PROBES
        for rd in runs:
            a = write_run(rd.copy(), out_dir / probe / "a" / rd.run_id)
            variant, moved = c1_variant(rd, probe)
            b = write_run(variant, out_dir / probe / "b" / variant.run_id)
            pairs.append(
                {
                    "probe": probe,
                    "run": rd.run_id,
                    "a": str(a.relative_to(out_dir)),
                    "b": str(b.relative_to(out_dir)),
                    "moved": moved,
                    "layer": "derived+raw" if probe == "id_renumber" else "side",
                    "class": "whitespace_codepoint" if ws else "irrelevant",
                    "expect": "scorer = production (moves what production moves)"
                    if ws
                    else "equal",
                    "codepoints": sorted(f"U+{ord(c):04X}" for c in C1_WS_PROBES[probe][1])
                    if ws
                    else [],
                }
            )
    idx = {"schema": "xp-c1-pairs/1", "runs": [rd.run_id for rd in runs], "pairs": pairs}
    (out_dir / "pairs.json").write_text(
        json.dumps(idx, sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
    return idx


# ================================================================================================== registry + CLI


#: the synthesizer ids this module builds, with their material
SYNTHS: dict[str, str] = {
    "KG1": "side",
    "KG-Q": "side",
    "KB1": "side|predictions",
    "KB2": "side|predictions",
    "KB3": "side",
    "KB4": "side",
    "KB6": "side",
    "KB7": "side|predictions",
    "KB8": "side+derived",
    "KB9": "calls",
    "KB10": "side",
    "KB11": "side (label file)",
}


def default_seed(rules: Mapping[str, Any] | None, kb: str) -> str:
    """The seed of a known-bad: the rules data's ``known_bads.<id>.seed`` when the card pins one, else
    ``xb2-<id>-1`` (the card's KB10 pattern)."""
    kbs = (rules or {}).get("known_bads") or {}
    s = (kbs.get(kb) or {}).get("seed")
    return str(s) if s else f"xb2-{kb.lower()}-1"


def kb10_variant_seeds(rules: Mapping[str, Any]) -> list[str]:
    """KB10's seed VARIANTS for the composites (DESIGN-S6B B5 decision 2; rules composite.plant_variants and
    plant_seed_string "<known_bads.KB10.seed>:v<j>, j = 0..n-1"): ``<seed>:v0`` .. ``<seed>:v<n-1>``. A
    plant_seed_string that does not name the KB10 seed refuses."""
    comp = rules.get("composite") or {}
    n = comp.get("plant_variants")
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise SynthRefused("rules composite.plant_variants: not a positive integer (DESIGN-S6B B5)")
    base = default_seed(rules, "KB10")
    pss = str(comp.get("plant_seed_string") or "")
    if not pss.startswith(f"{base}:v<j>"):
        raise SynthRefused(
            f"rules composite.plant_seed_string {pss!r} does not start with {base + ':v<j>'!r} (known_bads.KB10.seed)"
        )
    return [f"{base}:v{j}" for j in range(n)]


def synthesize(
    kb: str,
    rd: RunData,
    level: float | None,
    seed: str,
    *,
    frames: Any | None = None,
    dropped: float | None = None,
    labels: Mapping[str, Any] | None = None,
    rules: Mapping[str, Any] | None = None,
) -> tuple[RunData, Plant]:
    """THE ONE DISPATCH of a synthesizer by id (the CLI and ``c3c4`` both call it). ``frames`` (the scorer's chunk
    frames, :func:`load_frames`) give the chunk text KG1 needs (quote snapping) and KB3 uses (planted = no longer
    located), and the unit mapping KB8 / KB10 plant on (without frames: the side row's own ``unit``); KB1 / KB2 / KB7
    act on the predictions when the run carries them ([P]), else on the side rows. KB3: ``level`` = the quote share,
    ``dropped`` = the relation share (either may be 0)."""
    lv = 1.0 if level is None else float(level)
    clusters = [str(r.get("unit_id")) for r in rd.side]
    texts = frame_texts(frames, clusters) if frames is not None else None
    unit_of = frame_unit_of(frames, clusters) if frames is not None else stored_unit
    if kb == "KG1":
        return kg1_side(rd, texts or {}, census_p4(), census_p04b(), frames=frames)
    if kb == "KG-Q":
        return kgq_plant(rd, frames, lv, seed)
    if kb == "KB1":
        p4 = census_p4()
        return kb1_predictions(rd, lv, seed, p4) if rd.predictions else kb1_side(rd, lv, seed, p4)
    if kb == "KB2":
        return kb2_predictions(rd, lv, seed) if rd.predictions else kb2_side(rd, lv, seed)
    if kb == "KB3":
        return kb3_side(
            rd, quotes=float(level or 0.0), dropped=float(dropped or 0.0), seed=seed, texts=texts
        )
    if kb == "KB4":
        return kb4_side(rd, census_p4())
    if kb == "KB6":
        return kb6_side(rd)
    if kb == "KB7":
        test = docnoun_test()
        return (
            kb7_predictions(rd, lv, seed, test) if rd.predictions else kb7_side(rd, lv, seed, test)
        )
    if kb == "KB8":
        return kb8_window(rd, lv, seed, unit_of)
    if kb == "KB9":
        return kb9_window(rd, lv, seed)
    if kb == "KB10":
        return kb10_side(rd, lv, seed, unit_of)
    if kb == "KB11":
        if labels is None or rules is None:
            raise SynthRefused(
                "KB11 is a label-file synth: it needs the label file and the rules data"
            )
        return kb11_side(rd, lv, seed, label_names(labels, rules))
    raise SynthRefused(f"no synthesizer {kb!r} (known: {sorted(SYNTHS)})")


def _local_only(p: Path) -> bool:
    return "local-only" in Path(p).resolve().parts


def cmd_plant(a: argparse.Namespace) -> int:
    if not _local_only(a.out):
        print(
            "XP-SYNTH REFUSED: --out must be under a local-only directory (LANE.09)",
            file=sys.stderr,
        )
        return 2
    rd = load_run(Path(a.run_dir))
    try:
        rules = None
        if a.rules:
            from xprompt import margins as MG

            rules = MG.load_rules(a.rules)
        labels = json.loads(Path(a.labels).read_text(encoding="utf-8")) if a.labels else None
        seed = a.seed or default_seed(rules, a.kb)
        frames = load_frames(a.frames) if a.frames else None
        out, plant = synthesize(
            a.kb, rd, a.level, seed, frames=frames, dropped=a.dropped, labels=labels, rules=rules
        )
    except (SynthRefused, OSError, ValueError) as exc:
        print(f"XP-SYNTH REFUSED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # the rules loader's refusal (margins.Refused)
        if type(exc).__name__ != "Refused":
            raise
        print(f"XP-SYNTH REFUSED: {exc}", file=sys.stderr)
        return 2
    out.run_id = f"{rd.run_id}~{a.kb}@{a.level}"
    mark_synth(out, a.kb, plant, as_x=a.as_x)
    write_run(out, Path(a.out) / out.run_id)
    print(plant.line(), flush=True)
    return 0


def cmd_c1(a: argparse.Namespace) -> int:
    if not _local_only(a.out):
        print(
            "XP-SYNTH REFUSED: --out must be under a local-only directory (LANE.09)",
            file=sys.stderr,
        )
        return 2
    try:
        idx = c1_pairs([load_run(Path(d)) for d in a.runs], Path(a.frames), Path(a.out))
    except (SynthRefused, OSError, ValueError) as exc:
        print(f"XP-SYNTH REFUSED: {exc}", file=sys.stderr)
        return 2
    for p in idx["pairs"]:
        print(
            f"XP-SYNTH C1 probe={p['probe']} run={p['run']} layer={p['layer']} moved={p['moved']}",
            flush=True,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="xprompt.synth", description=__doc__.split("\n")[0] if __doc__ else None
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser(
        "plant", help="one synthesized run of one known-good / known-bad at one level"
    )
    p.add_argument("--kb", required=True, choices=sorted(SYNTHS))
    p.add_argument("--level", type=float, default=1.0)
    p.add_argument(
        "--dropped", type=float, default=None, help="KB3: the share of relations dropped"
    )
    p.add_argument("--run-dir", required=True)
    p.add_argument("--out", required=True)
    p.add_argument(
        "--frames",
        type=Path,
        default=None,
        help="the chunk frames: xp-frames/1 or the Leg R manifest",
    )
    p.add_argument(
        "--seed",
        default=None,
        help="default: the rules data's known_bads.<id>.seed, else xb2-<id>-1",
    )
    p.add_argument(
        "--rules", type=Path, default=None, help="the rules data (seeds; KB11's name map)"
    )
    p.add_argument(
        "--labels", type=Path, default=None, help="KB11: the M12 label file (xp-m12-labels/1)"
    )
    p.add_argument(
        "--as-x", action="store_true", help="score the synthesized run AS IF it were arm X"
    )
    p.set_defaults(func=cmd_plant)
    c = sub.add_parser(
        "c1-pairs", help="the C1 irrelevant-difference pairs of runs (for legr_score c1)"
    )
    c.add_argument(
        "--runs", nargs="+", required=True, help="the run dirs (one pair per probe and run)"
    )
    c.add_argument(
        "--frames", required=True, help="their chunk frames (xp-frames/1 or the Leg R manifest)"
    )
    c.add_argument("--out", required=True)
    c.set_defaults(func=cmd_c1)
    a = ap.parse_args(argv)
    return int(a.func(a))


if __name__ == "__main__":
    sys.exit(main())
