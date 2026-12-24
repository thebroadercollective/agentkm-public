"""XPROMPT B3b — THE LABEL-FREE SCORER M4-M11 on the side, derived and calls layers (TASKPLAN-XB2 r2 XB2-C;
DESIGN-XPROMPT r1.1 10.4; CARD-XPROMPT 5, 6). Deterministic; no model call, no store read, no label read.

Commands (PYTHONPATH=<lane>/src:<lane>/eval/tools; exit 0 done, 2 refused / NO READING, 3 a C1 pair moved)::

    python -m xprompt.legr_score measures --runs D1 D2 [D3] --manifest M --out measures.json [--not-a-reading]
    python -m xprompt.legr_score measures --runs S_T S_X --dataset xc2-ds1 --out measures-s.json [--not-a-reading]
    python -m xprompt.legr_score attribution --runs D1 D2 --manifest M --out F [--not-a-reading]
    python -m xprompt.legr_score c1 --pairs DIR --out F [--manifest M] [--not-a-reading]

CHUNK FRAMES (:func:`load_frames`): ``--manifest`` is the Leg R manifest (``xp-legr/1``, read through
``xprompt.legr_dataset.load``: its own sha door), an S0 text file (``xp-s0-texts/1``, ``xprompt.s0_adapter``'s), or a
frames file (``xp-frames/1``: synthetic material). ``--dataset xc2-ds1`` reads Leg S's passages exactly as the run
built them (``sidefile.chunks_xc2_ds1``). Every chunk's text sha256 must equal the side row's.

RUNS AND ROLES. Run files are read through ``xprompt.sidefile`` (TASKPLAN-XB2 3.2). Leg R: a run's ROLE is its side
rows' ``run`` field (T1 | T2 | X; any label for adapted / synthesized runs), never its place on the command line; two
runs of one role refuse; three runs must be T1, T2, X (pairs X-T1, X-T2, T1-T2); two runs give their one pair (the S0
run A / run B floor, a known-bad against the other T, the stub pair); one run gives the per-run figures only (C1).
Leg S: a run's role is its ARM (T | X); its two reps are pooled in every figure (K-7); Leg S's figures are the per-run
ones (H1 and H2 read both legs; G1, G2, H3 are Leg R's).

CLUSTERS AND LANGUAGES. A cluster is a DOCUMENT (Leg R) or a PASSAGE (Leg S): the side row's ``unit_id``. A cluster
that raised or was cut in ANY run given, or that a run lacks, is dropped from every run and counted per run (CARD 4.2).
Figures are split by CHUNK language; H1's per-document figure by DOCUMENT language (the unit of that bar).

THE UNIT OF A STORED FACT (H3, H3d, H1's key) is ``sidefile.fact_unit`` (the one mapping: the unit whose span the
stored offsets name, else the one unit containing them, else none), which the side writer stamps on every fact; this
scorer re-derives it from the frames with production's unit builder and REFUSES on a difference, and refuses when a
chunk's rebuilt unit count differs from the side row's ``n_units``. A fact with no unit is counted
(``M9.unit_map``) and is in no unit numerator, the same rule for every run.

FIGURES, LAYER, RULE (CARD 6; K-9: the raw layer feeds absolute bars and act-free figures only)

  figure id                       layer    rule                  rules-data rule   detail rows (per cluster)
  M8.located_share                side     floor-relative        G1, X1            role -> [located, relations]
  M8.located_per_chunk            side     floor-relative        G2                role -> [located, chunks]
  M9.coverage                     side     floor-relative        H3                card rows (below)
  M9.coverage_docnoun             side     floor-relative        H3d               card rows (below)
  M7.unrecovered                  derived  absolute bar          H1                role -> [U, stored + U]
  M7.unrecovered_per_document     derived  absolute bar          H1 (Leg R)        role -> U of the document
  M10.window_ended                calls    absolute (binomial)   H2                none (measures.json M10)
  everything else                 any      report-only           none (CARD 11)

  measures-detail.json: by_language.<lang>.<figure>.<cluster>.<role> = [numerator, denominator] (the shape
  ``xprompt.margins.detail_rows`` reads). Coverage rows: three runs T1, T2, X -> T1 = [|U(T2) & P(T1)|, |P(T1)|],
  T2 = [|U(T1) & P(T2)|, |P(T2)|], X = [|U(X) & P(T1)| + |U(X) & P(T2)|, |P(T1)| + |P(T2)|], so T-bar = T1 + T2 is
  the card's c_TT and T1 - T2 its floor pair; TWO runs X and a reference t -> ONLY X = [|U(X) & P(t)|, |P(t)|] (one T
  has no repeat coverage, so no T row: a reader of T1 / T2 rows finds none instead of misreading); TWO runs a, b
  without X -> a = [|U(b) & P(a)|, |P(a)|], b = the reverse (the floor pair). P(r) = U(r) for M9.coverage, and for
  M9.coverage_docnoun the units where r stores a fact whose subject is a document noun (census/docnouns.txt through
  ``p4lib.norm``). Role-free primitives sit beside each coverage figure: ``<figure>#primitives.<cluster> =
  {pop: {r: |P(r)|}, cov: {"a<-b": |U(b) & P(a)|}}``.

C1 (EVAL.03). Joins use production's keys only (EVAL.12): an entry is (chunk, surface) by the SURFACE of production's
union key ``unit_extract.entity_key``; a relation is located by production's ``locate_relation_span``; units are
compared by number. No fold is added to any key. Entity / relation / claim order, JSON key order, whitespace in a field
the scorer never reads, and local id renumbering (ids are resolved before the side layer; a dropped relation's refs
are never a distinctness key) move nothing by construction. A surface or quote that differs only in WHITESPACE
CODEPOINTS is a different key in production (two stored entities; a quote production cannot cite), so it moves a
figure exactly as it moves production; ``C1.whitespace_only_surfaces`` counts such cross-run entries per pair so the
reader sees what they carry. ``c1`` reads the pair class of ``synth c1-pairs``: an ``irrelevant`` pair must move
nothing (per run, and against a fixed partner run for the pair figures); a ``whitespace_codepoint`` pair (NBSP,
U+2028, U+2029, U+0085, the C1 controls) must move the located count exactly as production's own citability predicate
moves (RV-XB2RV2 M3, D-1390). Immune by construction: H3, H3d (unit numbers), H2 (finish reasons). Exact by
production's rule: G1, G2, X1 (the locator), H1 (the card's strict key; the unit-free count printed beside it bounds
its error: ledger I9).

OF RECORD (TASKPLAN-XB2 3.4): ``sidefile.read_door`` on every run (live, not VOID, not --limit-units), the engine
identities readable and equal (``sidefile.identity_problems``), the frames the Leg R manifest (Leg S: XC2-DS-1), and
M10's calls equal to the run's gateway ledger. ``--not-a-reading`` accepts the rest and stamps every output
``of_record: false`` / ``NOT A READING``. measures.json and attribution files hold counts, rates and hashes only;
``measures-detail.json`` (cluster ids) is written beside the output (or at ``--detail-out``), under a ``local-only``
directory (refused elsewhere).
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from xprompt import census
from xprompt import sidefile as sf

SCHEMA = "xp-measures/1"
DETAIL_SCHEMA = "xp-measures-detail/1"
FRAMES_SCHEMA = "xp-frames/1"
S0_TEXTS_SCHEMA = "xp-s0-texts/1"
LEGR_SCHEMA = "xp-legr/1"
XC2_DS1 = "xc2-ds1"
ATTRIBUTION_SCHEMA = "xp-attribution/1"
C1_SCHEMA = "xp-c1/1"
NOT_A_READING = "NOT A READING"
TOOL = "xprompt.legr_score"

#: canonical role order for pair names (``X-T1``, ``X-T2``, ``T1-T2``); other roles follow, sorted
ROLE_ORDER = ("X", "T1", "T2", "T")
LAYERS: Mapping[str, Mapping[str, str]] = {
    "M8.located_share": {"layer": "side", "rule": "floor-relative", "verdict": "G1 X1"},
    "M8.located_per_chunk": {"layer": "side", "rule": "floor-relative", "verdict": "G2"},
    "M9.coverage": {"layer": "side", "rule": "floor-relative", "verdict": "H3"},
    "M9.coverage_docnoun": {"layer": "side", "rule": "floor-relative", "verdict": "H3d"},
    "M7.unrecovered": {"layer": "derived", "rule": "absolute", "verdict": "H1"},
    "M7.unrecovered_per_document": {"layer": "derived", "rule": "absolute", "verdict": "H1"},
    "M10.window_ended": {"layer": "calls", "rule": "absolute", "verdict": "H2"},
    "M4": {"layer": "side", "rule": "report-only", "verdict": ""},
    "M5": {"layer": "side", "rule": "report-only", "verdict": ""},
    "M6": {"layer": "side", "rule": "report-only", "verdict": ""},
    "M9.none_share": {"layer": "derived", "rule": "report-only", "verdict": ""},
    "M11": {"layer": "side", "rule": "report-only", "verdict": ""},
}
COVERAGE_FIGURES = ("M9.coverage", "M9.coverage_docnoun")
#: M4's census classes (DESIGN 10.4 M4; heading apart as salience; doc_title needs a file name the frames lack)
M4_CLASSES = ("pronoun", "lower_generic", "numeric_date", "long_gt8", "short_le3")
DROP_FACT = "claims_subject_dangling"
DROP_REL_KINDS = ("relations_end_dangling", "relations_self_loop")
#: H2's two call-class groups (CARD 6.1) and the two report-only ones
CALL_GROUPS = ("claims_top", "claims_bisected", "relstep_top", "relstep_single")
M10_KEYS = ("calls", "window_ended", "guard_caught", "raised", "tokens", "not_stop_tokens")
#: prompt files whose "e.g." lines hold the example names the exact leak counter reads (DESIGN 10.4 M7)
EXAMPLE_PROMPTS = ("prompts/extractor/unit-xp1.md", "prompts/extractor/relation-step-xp1.md")
REPO = Path(__file__).resolve().parents[3]
UNIT_HOWS = ("exact", "contained", "none", "no-text")
_ROUND = 9


class ScoreRefused(Exception):
    """A door refused (exit 2): the inputs are not what a reading needs."""


# ------------------------------------------------------------------------------------------------- helpers
def _sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _rate(k: float, n: float) -> float | None:
    return round(k / n, _ROUND) if n else None


def _ratio(k: float, n: float) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": _rate(k, n)}


def _dump(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=1) + "\n"


def role_key(role: str) -> tuple[int, str]:
    return (ROLE_ORDER.index(role), "") if role in ROLE_ORDER else (len(ROLE_ORDER), role)


def pair_names(roles: Iterable[str]) -> list[tuple[str, str]]:
    return list(itertools.combinations(sorted(set(roles), key=role_key), 2))


# ------------------------------------------------------------------------------------------------- chunk frames
@dataclass(frozen=True)
class ChunkFrame:
    """The fields of production's chunk dict (``ExtractChunk.as_dict``) the scorer reads."""

    chunk_id: str
    seq: int
    language: str
    section: str
    text: str
    char_start: int
    char_end: int
    plurality: str | None = None

    def as_support_chunk(self) -> dict[str, Any]:
        return {
            "id": self.chunk_id,
            "chunk_id": self.chunk_id,
            "text": self.text,
            "section": self.section,
            "language": self.language,
            "plurality": self.plurality,
        }


def frame_of(c: Mapping[str, Any]) -> ChunkFrame:
    cid = c.get("chunk_id", c.get("id"))
    if cid is None or c.get("text") is None:
        raise ScoreRefused("a chunk without chunk_id / text")
    text = str(c["text"])
    start = int(c.get("char_start") or 0)
    end = c.get("char_end")
    return ChunkFrame(
        chunk_id=str(cid),
        seq=int(c.get("seq") or 0),
        language=str(c.get("language") or ""),
        section=str(c.get("section") or c.get("section_path") or ""),
        text=text,
        char_start=start,
        char_end=int(end) if end is not None else start + len(text),
        plurality=c.get("plurality"),
    )


@dataclass
class Frames:
    """Chunk frames per cluster, read lazily through ``chunks_of`` (cluster id -> production chunk dicts)."""

    source: str
    sha256: str
    chunks_of: Callable[[str], Sequence[Mapping[str, Any]]]
    clusters: list[str] | None  # the clusters the source lists (None: every cluster the runs hold)
    _cache: dict[str, list[ChunkFrame]] = field(default_factory=dict)

    def of(self, cluster: str) -> list[ChunkFrame]:
        if cluster not in self._cache:
            try:
                chunks = self.chunks_of(cluster)
            except LookupError as exc:
                raise ScoreRefused(f"the frames hold no cluster {cluster}") from exc
            self._cache[cluster] = sorted((frame_of(c) for c in chunks), key=lambda f: f.seq)
        return self._cache[cluster]


def load_frames(path: Path) -> Frames:
    """THE SEAM for chunk text and offsets (see the module docstring)."""
    path = Path(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    schema = raw.get("schema") if isinstance(raw, dict) else None
    sha = _sha256_file(path)
    if schema == FRAMES_SCHEMA:
        docs = raw.get("documents") or {}
        return Frames(FRAMES_SCHEMA, sha, lambda d: docs[d]["chunks"], sorted(docs))
    if schema == S0_TEXTS_SCHEMA:
        units = raw.get("units") or {}
        return Frames(S0_TEXTS_SCHEMA, sha, lambda u: units[u], sorted(units))
    if schema == LEGR_SCHEMA:
        import importlib

        legr = importlib.import_module("xprompt.legr_dataset").load(path)
        return Frames(
            LEGR_SCHEMA,
            sha,
            lambda d: [c.as_dict() for c in legr.extract_doc(d).chunks],
            sorted(str(e["doc_id"]) for e in legr.documents),
        )
    raise ScoreRefused(
        f"{path.name}: schema {schema!r} is not {LEGR_SCHEMA}, {S0_TEXTS_SCHEMA} or {FRAMES_SCHEMA}"
    )


def xc2_ds1_frames(dataset_dir: Path | None = None) -> Frames:
    """Leg S's passages as the run built them (``sidefile.chunks_xc2_ds1``)."""
    from xc2 import dataset as ds

    d = Path(dataset_dir) if dataset_dir else ds.DS_DIR
    return Frames(XC2_DS1, _sha256_file(d / "MANIFEST.json"), sf.chunks_xc2_ds1(d), None)


@cache
def units_of(frame: ChunkFrame) -> tuple[tuple[int, int], ...]:
    """The chunk's validator locality units ``[s, e)`` chunk-local: ``sidefile.units_of`` (production's builder)."""
    return tuple(sf.units_of(frame.as_support_chunk()))


# ------------------------------------------------------------------------------------------------- runs
@dataclass
class Run:
    files: sf.RunFiles
    role: str
    leg: str
    arm: str
    adapter: str
    side: dict[str, list[dict[str, Any]]]  # cluster -> side rows (Leg R: one; Leg S: one a rep)
    derived: dict[tuple[str, str], dict[str, Any]] | None  # (cluster, run label) -> derived row
    calls: list[dict[str, Any]] | None
    ledger: list[dict[str, Any]] | None
    side_sha256: str

    @property
    def run_id(self) -> str:
        return self.files.run_id


def _read_ledger(run_dir: Path) -> list[dict[str, Any]] | None:
    root = run_dir / "gateway-ledger"
    if not root.is_dir():
        return None
    from km.common import gateway_ledger

    return list(gateway_ledger.read(root))


def read_run(run_dir: Path) -> Run:
    """THE SEAM for one run's files (``sidefile.load_run`` / ``RunFiles.rows``)."""
    try:
        rf = sf.load_run(run_dir)
        side_path = rf.path("side")
        rows = rf.rows("side")
    except (ValueError, OSError, KeyError) as exc:
        raise ScoreRefused(f"{Path(run_dir).name}: {exc}") from exc
    if not rows:
        raise ScoreRefused(f"{side_path.name}: no side rows")
    if any(r.get("schema") != sf.SIDE_SCHEMA for r in rows):
        raise ScoreRefused(f"{side_path.name}: a row is not {sf.SIDE_SCHEMA}")
    vals = {k: {str(r.get(k)) for r in rows} for k in ("leg", "arm", "adapter", "run")}
    for k in ("leg", "arm", "adapter"):
        if len(vals[k]) != 1:
            raise ScoreRefused(f"{side_path.name}: {len(vals[k])} values of {k!r} in one run")
    leg, arm, adapter = (next(iter(vals[k])) for k in ("leg", "arm", "adapter"))
    if leg == "R" and len(vals["run"]) != 1:
        raise ScoreRefused(f"{side_path.name}: a Leg R run holds {len(vals['run'])} run labels")
    side: dict[str, list[dict[str, Any]]] = {}
    seen: set[tuple[str, str]] = set()
    for r in rows:
        key = (str(r.get("unit_id")), str(r.get("run")))
        if key in seen:
            raise ScoreRefused(f"{side_path.name}: (unit, run) {key} twice")
        seen.add(key)
        side.setdefault(key[0], []).append(r)
    for v in side.values():
        v.sort(key=lambda r: str(r.get("run")))
    derived = None
    if rf.path("derived").is_file():
        derived = {(str(d.get("unit_id")), str(d.get("run"))): d for d in rf.rows("derived")}
    return Run(
        files=rf,
        role=next(iter(vals["run"])) if leg == "R" else arm,
        leg=leg,
        arm=arm,
        adapter=adapter,
        side=side,
        derived=derived,
        calls=rf.rows("calls") if rf.path("calls").is_file() else None,
        ledger=_read_ledger(Path(run_dir)),
        side_sha256=_sha256_file(side_path),
    )


def record_problems(runs: Sequence[Run], frames: Frames, leg: str) -> list[str]:
    """Why these runs are NOT of record (empty = of record): TASKPLAN-XB2 3.4's door through sidefile's."""
    out: list[str] = []
    for r in runs:
        # sidefile names a run by its directory; the outputs name it by its run id (no path in a figure file)
        out.extend(
            m.replace(str(r.files.run_dir), r.run_id)
            for m in sf.read_door(r.files, not_a_reading=False)
        )
        if r.adapter != r.files.adapter:
            out.append(
                f"{r.run_id}: side adapter {r.adapter!r} differs from run.json's {r.files.adapter!r}"
            )
        for k in ("identity_start", "identity_end"):
            if not r.files.run_json.get(k):
                out.append(f"{r.run_id}: engine identity {k} unread (PLANE.24)")
    out.extend(
        sf.identity_problems([r.files for r in runs])
    )  # names runs by directory NAME (no path)
    want = LEGR_SCHEMA if leg == "R" else XC2_DS1
    if frames.source != want:
        out.append(f"the chunk frames are {frames.source}, not {want}")
    return out


def _dropped(rows: Sequence[Mapping[str, Any]] | None) -> str | None:
    if not rows:
        return "missing"
    if any(r.get("error") for r in rows):
        return "error"
    if any(r.get("cut") for r in rows):
        return "cut"
    return None


_CLASS_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,79}")


def raise_class(rows: Sequence[Mapping[str, Any]] | None) -> str | None:
    """The EXCEPTION CLASS of a raised (or cut) side row: the type name the driver stores under ``error.class`` /
    ``cut.class`` (legr_run: ``type(exc).__name__``), validated as a dotted identifier; ``unnamed`` when absent or
    not one. Never any other field (a message would be text)."""
    for r in rows or []:
        for k in ("error", "cut"):
            v = r.get(k)
            if v:
                name = v.get("class") if isinstance(v, Mapping) else None
                return name if isinstance(name, str) and _CLASS_NAME.fullmatch(name) else "unnamed"
    return None


@dataclass
class Raises:
    """N10's material (CARD r1.1, rules n10): r_x = clusters whose X run raised while every T run completed; r_t =
    clusters whose T run (T1 or T2) raised while every X run completed; per raise the exception class only. (Every
    cluster counts: a canary-block raise stops S1 by RS1, so no read of record holds one.)"""

    x_only: int = 0
    t_only: int = 0
    records: list[dict[str, Any]] = field(default_factory=list)

    def block(self) -> dict[str, Any]:
        by_kind: dict[str, Counter] = {}
        for rec in self.records:
            by_kind.setdefault(rec["kind"], Counter()).update(rec["classes"].values())
        return {
            "x_only_raised": self.x_only,
            "t_only_raised": self.t_only,
            "raise_classes": {k: dict(sorted(c.items())) for k, c in sorted(by_kind.items())},
            "raises": sorted(self.records, key=lambda r: json.dumps(r, sort_keys=True)),
        }


def complete_clusters(
    frames: Frames, runs: Sequence[Run]
) -> tuple[list[str], dict[str, dict[str, int]], Raises]:
    """The clusters every run completed; per run the dropped clusters by reason; and N10's raises (X-only, T-only or
    other; each with the exception class of every run that raised; no cluster id)."""
    held: set[str] = set().union(*(set(r.side) for r in runs))
    universe = set(frames.clusters) if frames.clusters is not None else held
    for r in runs:
        extra = set(r.side) - universe
        if extra:
            raise ScoreRefused(f"{r.role}: {len(extra)} side units are not clusters of the frames")
    dropped: dict[str, dict[str, int]] = {
        r.role: {"missing": 0, "error": 0, "cut": 0} for r in runs
    }
    keep: list[str] = []
    raises = Raises()
    x_roles = [r.role for r in runs if r.role == "X"]
    t_roles = [r.role for r in runs if r.role != "X"]
    for cl in sorted(universe):
        why = {r.role: _dropped(r.side.get(cl)) for r in runs}
        if not any(why.values()):
            keep.append(cl)
            continue
        for role, w in why.items():
            if w:
                dropped[role][w] += 1
        raised = {
            r.role: raise_class(r.side.get(cl)) for r in runs if why[r.role] in ("error", "cut")
        }
        if not raised:
            continue  # a missing run is no raise
        x_done = bool(x_roles) and all(why[role] is None for role in x_roles)
        t_done = bool(t_roles) and all(why[role] is None for role in t_roles)
        if any(role in raised for role in x_roles) and t_done:
            kind = "x_only"
            raises.x_only += 1
        elif any(role in raised for role in t_roles) and x_done:
            kind = "t_only"
            raises.t_only += 1
        else:
            kind = "other"
        raises.records.append(
            {"kind": kind, "classes": {role: str(c) for role, c in sorted(raised.items())}}
        )
    return keep, dropped, raises


# ------------------------------------------------------------------------------------------------- per-row view
def _surface(e: Mapping[str, Any]) -> str:
    from km.claims import unit_extract

    return str(unit_extract.entity_key(e)[0] or "")


def kind_of(records: Sequence[Mapping[str, Any]]) -> str:
    """The kind of one (chunk, surface): named | generic when every record says so, mixed otherwise, none when no
    record carries a kind (arm T), absent when there is no record (CARD 7.1 "X's KIND")."""
    if not records:
        return "absent"
    kinds = {r.get("kind") for r in records}
    if kinds == {"named"}:
        return "named"
    if kinds == {"generic"}:
        return "generic"
    if kinds <= {None}:
        return "none"
    return "mixed"


@dataclass
class ChunkView:
    frame: ChunkFrame
    entries: dict[str, list[dict[str, Any]]]  # surface -> records
    relations: list[dict[str, Any]]
    claims: list[tuple[int | None, str, dict[str, Any]]]  # (unit, how, claim)
    n_units: int


def chunk_views(
    run: Run, frames: Frames, cluster: str, row: Mapping[str, Any]
) -> dict[str, ChunkView]:
    """The side row's chunks against the frames, with every door of the module docstring."""
    by_id = {str(c.get("chunk_id")): c for c in row.get("chunks") or []}
    fr = frames.of(cluster)
    if set(by_id) != {f.chunk_id for f in fr}:
        raise ScoreRefused(f"{run.role}: the chunks of cluster {cluster} differ from the frames'")
    out: dict[str, ChunkView] = {}
    for f in fr:
        c = by_id[f.chunk_id]
        if c.get("text_sha256") != sf.sha_text(f.text):
            raise ScoreRefused(
                f"{run.role}: a chunk text sha256 of cluster {cluster} differs from the frames'"
            )
        units = units_of(f)
        if c.get("n_units") is not None and int(c["n_units"]) != len(units):
            raise ScoreRefused(
                f"{run.role}: rebuilt unit count {len(units)} != side n_units {c['n_units']}"
            )
        if c.get("char_start") is not None and int(c["char_start"]) != f.char_start:
            raise ScoreRefused(
                f"{run.role}: a chunk char_start of cluster {cluster} differs from the frames'"
            )
        entries: dict[str, list[dict[str, Any]]] = {}
        for e in c.get("entities") or []:
            entries.setdefault(_surface(e), []).append(e)
        claims: list[tuple[int | None, str, dict[str, Any]]] = []
        for cl in c.get("claims") or []:
            k, how = sf.fact_unit(units, f.char_start, cl.get("char_start"), cl.get("char_end"))
            if "unit" in cl and cl.get("unit_how") != "no-text" and cl.get("unit") != k:
                raise ScoreRefused(
                    f"{run.role}: a fact's side unit differs from fact_unit on the frames"
                )
            claims.append((k, how, cl))
        out[f.chunk_id] = ChunkView(f, entries, list(c.get("relations") or []), claims, len(units))
    return out


# ------------------------------------------------------------------------------------------------- accumulators
@dataclass
class Acc:
    """One language: counters keyed (role, name, ...) and per-cluster detail rows (figure -> cluster -> row)."""

    counts: Counter = field(default_factory=Counter)
    detail: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)

    def cluster(self, figure: str, cl: str) -> dict[str, Any]:
        return self.detail.setdefault(figure, {}).setdefault(cl, {})


def _add_row(row: dict[str, Any], role: str, k: float, n: float) -> None:
    cur = row.get(role) or [0, 0]
    row[role] = [cur[0] + k, cur[1] + n]


def located(frame: ChunkFrame, quote: str) -> bool:
    """Production's citability rule, by production's own function ``km.synth.relation_span.locate_relation_span``
    (exactly once, exact string, in the own chunk; no fold). It is the function production decides a relation quote
    with: extraction's ``quote_located`` (``unit_extract_xp1.translate_graph``), the answer path's ``citable_span``
    (``synth.project``) and ``designator_split`` (via ``relation_is_citable``). No staging path repairs a relation
    quote (every ``StagedRelation`` stores it raw), so a whitespace-codepoint variant moves this count exactly as it
    moves production (RV-XB2RV2 M3, D-1390; shown per codepoint by ``c1`` and the tests)."""
    from km.synth import relation_span

    span = relation_span.locate_relation_span(
        chunk_text=frame.text,
        chunk_char_start=frame.char_start,
        chunk_char_end=frame.char_end,
        quote=quote,
    )
    return span is not None


def _in_unit(cv: ChunkView, rel: Mapping[str, Any]) -> bool | None:
    u = rel.get("unit")
    if not isinstance(u, int) or isinstance(u, bool):
        return None
    units = units_of(cv.frame)
    if not 0 <= u < len(units):
        return None
    s, e = units[u]
    from km.synth import relation_span

    # production's exact-once rule on the unit's slice (frame-local coordinates; no re-implementation)
    return relation_span.relation_is_citable(
        chunk_text=cv.frame.text[s:e],
        chunk_char_start=s,
        chunk_char_end=e,
        quote=str(rel.get("quote") or ""),
    )


def example_prompt_paths(variant: str | None = None) -> tuple[Path, ...]:
    """The prompt files whose example names M7's leak counter reads: xp1's (:data:`EXAMPLE_PROMPTS`), or a
    candidate's own two (R-146-46; the variant table, ``unit_extract_xp1.prompt_path``)."""
    if variant is None or variant == "xp1":
        return tuple(REPO / rel for rel in EXAMPLE_PROMPTS)
    from km.claims import unit_extract_xp1 as xp1

    xp1.check_variant(variant)
    return tuple(Path(xp1.prompt_path(w, variant)) for w in ("unit", "relation_step"))


@cache
def example_names(variant: str | None = None) -> frozenset[str]:
    """The prompt's example names: every "e.g." line of the variant's two prompt files (xp1 by default), split on
    "|". A scoring of runs reads the names of its arm X run's variant for every role (one set, so the roles compare)."""
    names: set[str] = set()
    for path in example_prompt_paths(variant):
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("e.g."):
                names.update(p.strip() for p in s[len("e.g.") :].split("|") if p.strip())
    return frozenset(names)


def _relstep_keys(derived: Mapping[str, Any] | None) -> dict[str, set[tuple[Any, ...]]] | None:
    if derived is None or not isinstance(derived.get("relstep_pre_union"), list):
        return None
    out: dict[str, set[tuple[Any, ...]]] = {}
    for p in derived["relstep_pre_union"]:
        if not isinstance(p, Mapping):
            continue
        keys = out.setdefault(str(p.get("chunk_id")), set())
        for r in p.get("relations") or []:
            if isinstance(r, Mapping):
                keys.add(
                    (
                        r.get("subj_surface"),
                        r.get("predicate"),
                        r.get("obj_surface"),
                        r.get("quote"),
                    )
                )
    return out


def _drop_fact_key(d: Mapping[str, Any]) -> tuple[str, Any, Any, Any] | None:
    ck = d.get("claim_key")
    if d.get("chunk_id") is None or not isinstance(ck, list | tuple) or len(ck) != 3:
        return None
    return (str(d["chunk_id"]), ck[0], ck[1], ck[2])


def score_row(
    run: Run,
    cluster: str,
    row: Mapping[str, Any],
    views: Mapping[str, ChunkView],
    derived: Mapping[str, Any] | None,
    accs: dict[str, Acc],
    examples: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Every per-run figure of one side row (Leg R: a document; Leg S: one rep of a passage), added into the
    per-language accumulators. Returns the row's unit sets and entry keys per language (the pair figures' material).
    ``examples``: M7's example names (default xp1's; :func:`score_runs` passes its arm X run's variant's)."""
    role = run.role
    example_set = example_names() if examples is None else examples
    p4 = census.p4lib()
    nouns = census.docnouns()
    qnorm = census.quote_norm()
    qclass = census.quote_classify()
    doc_lang = str(row.get("language") or "")
    units_all: dict[str, set[tuple[str, int]]] = {}
    units_doc: dict[str, set[tuple[str, int]]] = {}
    entries_out: dict[str, dict[tuple[str, str], tuple[str, ...]]] = {}
    stored_keys: set[tuple[str, Any, Any, Any]] = set()
    stored_unitfree: set[tuple[str, Any, Any]] = set()
    stored_by_lang: Counter = Counter()
    chunk_lang: dict[str, str] = {}
    relstep = _relstep_keys(derived)
    texts = {cid: cv.frame.text for cid, cv in views.items()}
    ntexts = {cid: qnorm(t) for cid, t in texts.items()}
    for cid, cv in views.items():
        lang = cv.frame.language
        chunk_lang[cid] = lang
        acc = accs.setdefault(lang, Acc())
        cnt = acc.counts
        cnt[(role, "chunks")] += 1
        cnt[(role, "units")] += cv.n_units
        # ---- M8: production's locator; the census breakdown; in-unit; ends by kind; origin (all but the locator
        # print only)
        others = [t for o, t in texts.items() if o != cid]
        others_n = [t for o, t in ntexts.items() if o != cid]
        n_loc = 0
        for rel in cv.relations:
            q = str(rel.get("quote") or "")
            loc = located(cv.frame, q)
            n_loc += loc
            cls = "CITABLE" if loc else qclass(q, texts[cid], ntexts[cid], others, others_n)
            cnt[(role, "M8.class", cls)] += 1
            iu = _in_unit(cv, rel)
            if iu is not None:
                cnt[(role, "M8.in_unit_n")] += 1
                cnt[(role, "M8.in_unit_k")] += iu
            ends = (
                kind_of(cv.entries.get(str(rel.get("subj_surface") or ""), [])),
                kind_of(cv.entries.get(str(rel.get("obj_surface") or ""), [])),
            )
            cnt[(role, "M8.ends", "-".join(ends))] += 1
            if relstep is None:
                origin = "unknown"
            else:
                key = (
                    rel.get("subj_surface"),
                    rel.get("predicate"),
                    rel.get("obj_surface"),
                    rel.get("quote"),
                )
                origin = "relation_step" if key in relstep.get(cid, set()) else "claims"
            nn = "named_named" if ends == ("named", "named") else "rest"
            cnt[(role, "M8.origin", f"{origin}:{nn}")] += 1
            if "unit" in rel and rel.get("unit") is None:
                cnt[(role, "M7.rel_unit_null")] += 1
        cnt[(role, "M8.relations")] += len(cv.relations)
        _add_row(acc.cluster("M8.located_share", cluster), role, n_loc, len(cv.relations))
        _add_row(acc.cluster("M8.located_per_chunk", cluster), role, n_loc, 1)
        # ---- entries: M4, M5, M7's entry counts, M11
        elems = p4.section_elems(cv.frame.section)
        ek = entries_out.setdefault(lang, {})
        for surface in sorted(cv.entries):
            recs = cv.entries[surface]
            kind = kind_of(recs)
            flags = dict(p4.surface_flags(surface, elems, ""))
            if flags["short_le3"] and p4.short_kind(surface) == "len3_acronym":
                flags["short_le3"] = False
            low = any(flags[c] for c in M4_CLASSES)
            for sub in ("all", kind) if kind in ("named", "generic") else ("all",):
                cnt[(role, "M4.entries", sub)] += 1
                for c in (*M4_CLASSES, "heading"):
                    cnt[(role, "M4.class", sub, c)] += bool(flags[c])
                cnt[(role, "M4.class", sub, "low_value_union")] += low
                cnt[(role, "M4.lower_untestable", sub)] += bool(flags["lower_untestable"])
            cnt[(role, "M11.entries")] += 1
            if kind == "named":
                cnt[(role, "M5.named")] += 1
                typed = sorted({str(r.get("coarse_type")) for r in recs if r.get("coarse_type")})
                cnt[(role, "M5.named_typed")] += bool(typed)
                for t in typed or ["null"]:
                    cnt[(role, "M5.type", t)] += 1
            if kind == "generic" and any(r.get("coarse_type") for r in recs):
                cnt[(role, "M7.generic_with_type")] += 1
            places = {p4.coarse_class(str(r.get("type_guess") or "")) for r in recs}
            cnt[(role, "M5.census_placed")] += bool(places - {"unknown", "other"})
            if surface not in cv.frame.text and surface not in cv.frame.section:
                cnt[(role, "M7.entry_not_in_chunk")] += 1
            if surface in example_set:
                cnt[(role, "M7.example_name_leak")] += 1
            kinds = {r.get("kind") for r in recs if r.get("kind") is not None}
            types = {
                r.get("coarse_type") if r.get("kind") is not None else r.get("type_guess")
                for r in recs
            }
            cnt[(role, "M11.kind_unstable")] += len(kinds) > 1
            cnt[(role, "M11.type_unstable")] += len(types) > 1
            ek[(cid, surface)] = tuple(sorted({str(r.get("entity_class")) for r in recs}))
        # ---- facts: M6, M9, the stored keys of M7
        u_all = units_all.setdefault(lang, set())
        u_doc = units_doc.setdefault(lang, set())
        stability: dict[tuple[Any, Any, Any], set[str]] = {}
        for k, how, cl in cv.claims:
            cnt[(role, "M9.facts")] += 1
            cnt[(role, "M9.unit_map", how)] += 1
            stored_by_lang[lang] += 1
            subj = str(cl.get("entity_surface") or "")
            sk = kind_of(cv.entries.get(subj, []))
            cnt[(role, "M6.subject_kind", sk)] += 1
            if sk == "absent":
                cnt[(role, "M7.fact_subject_no_entry")] += 1
            lw = p4.t_lower(subj)
            cnt[
                (role, "M6.p4_lower", "untestable" if lw is None else ("generic" if lw else "not"))
            ] += 1
            sup = cl.get("support")
            if isinstance(
                sup, Mapping
            ):  # P4#5.2: no entity anchor near the stored span, by support tier
                tier = (
                    "judge" if str(sup.get("tier") or "").startswith("judge:") else "deterministic"
                )
                anchors = [a for a in sup.get("anchors") or [] if isinstance(a, list | tuple) and a]
                cnt[(role, "M9.anchor_n", tier)] += 1
                cnt[(role, "M9.anchor_none", tier)] += not any(a[0] == "entity" for a in anchors)
            attr, val = cl.get("attribute_surface"), cl.get("value_raw")
            stored_unitfree.add((cid, attr, val))
            if k is None:
                continue
            u_all.add((cid, k))
            if p4.norm(subj) in nouns.get(lang, frozenset()):
                u_doc.add((cid, k))
            stored_keys.add((cid, k, attr, val))
            stability.setdefault((k, attr, val), set()).add(subj)
        cnt[(role, "M9.stability_n")] += len(stability)
        cnt[(role, "M9.stability_multi")] += sum(1 for v in stability.values() if len(v) > 1)
    # ---- staging counters (validator drops, judge rescue), by document language
    acc_d = accs.setdefault(doc_lang, Acc())
    st = row.get("staging") or {}
    for key in (
        "emitted",
        "support_dropped",
        "judge_kept",
        "stored_in_union",
        "grounding_failures",
    ):
        acc_d.counts[(role, "M9.staging", key)] += int(st.get(key) or 0)
    # ---- M7 (H1): the DISTINCT pooled dropped facts the union did not recover (derived layer)
    acc_d.counts[(role, "M7.rows")] += 1
    unrec_by_lang: Counter = Counter()
    have_derived = derived is not None and not derived.get("raised")
    if have_derived:
        assert derived is not None
        acc_d.counts[(role, "M7.rows_derived")] += 1
        facts: set[tuple[str, Any, Any, Any]] = set()
        rel_distinct: set[tuple[str, str, Any, Any]] = set()
        for d in derived.get("drops") or []:
            if not isinstance(d, Mapping) or not d.get("pooled"):
                continue
            if d.get("kind") == DROP_FACT:
                key = _drop_fact_key(d)
                if key is not None:
                    facts.add(key)
            elif d.get("kind") in DROP_REL_KINDS:
                rk = d.get("relation_key") or [None, None, None, None]
                acc_d.counts[(role, "M7.rel_drop_rows", str(d["kind"]))] += 1
                rel_distinct.add((str(d.get("chunk_id")), str(d["kind"]), rk[1], rk[3]))
        for key in facts:
            lang = chunk_lang.get(key[0], "")
            cnt = accs.setdefault(lang, Acc()).counts
            cnt[(role, "M7.dropped_distinct")] += 1
            if key not in stored_keys:
                cnt[(role, "M7.unrecovered")] += 1
                unrec_by_lang[lang] += 1
            if (key[0], key[2], key[3]) not in stored_unitfree:
                cnt[(role, "M7.unrecovered_unitfree")] += 1
        for t in rel_distinct:
            accs.setdefault(chunk_lang.get(t[0], ""), Acc()).counts[
                (role, "M7.rel_drop_distinct", t[1])
            ] += 1
        for v in derived.get("unit_verdicts") or []:
            if (
                isinstance(v, Mapping)
                and v.get("pooled")
                and isinstance(v.get("verdicts"), Mapping)
            ):
                c2 = accs.setdefault(chunk_lang.get(str(v.get("chunk_id")), ""), Acc()).counts
                for verdict in v["verdicts"].values():
                    c2[(role, "M9.unit_verdicts")] += 1
                    c2[(role, "M9.unit_none")] += verdict == "none"
        for lang in sorted(set(chunk_lang.values()) | set(unrec_by_lang)):
            u = unrec_by_lang[lang]
            _add_row(
                accs.setdefault(lang, Acc()).cluster("M7.unrecovered", cluster),
                role,
                u,
                stored_by_lang[lang] + u,
            )
    doc_row = acc_d.cluster("M7.unrecovered_per_document", cluster)
    if not have_derived or (role in doc_row and doc_row[role] is None):
        doc_row[role] = None
    else:
        doc_row[role] = int(doc_row.get(role) or 0) + sum(unrec_by_lang.values())
    return {"units_all": units_all, "units_doc": units_doc, "entries": entries_out}


def coverage_rows(
    acc: Acc, figure: str, cl: str, pops: Mapping[str, set[Any]], covers: Mapping[str, set[Any]]
) -> None:
    """One cluster's coverage rows (the module docstring): the primitives and the card / floor-pair rows."""
    roles = sorted(pops, key=role_key)
    pop = {r: len(pops[r]) for r in roles}
    cov = {f"{a}<-{b}": len(covers[b] & pops[a]) for a in roles for b in roles if a != b}
    acc.cluster(f"{figure}#primitives", cl).update(pop=pop, cov=cov)
    row = acc.cluster(figure, cl)
    if set(roles) == {"T1", "T2", "X"}:
        row["T1"] = [cov["T1<-T2"], pop["T1"]]
        row["T2"] = [cov["T2<-T1"], pop["T2"]]
        row["X"] = [cov["T1<-X"] + cov["T2<-X"], pop["T1"] + pop["T2"]]
    elif len(roles) == 2 and "X" in roles:
        (t,) = [r for r in roles if r != "X"]
        row["X"] = [
            cov[f"{t}<-X"],
            pop[t],
        ]  # X's coverage of the one reference's units; no T row (no c_TT of one T)
    elif len(roles) == 2:
        a, b = roles
        row[a] = [cov[f"{a}<-{b}"], pop[a]]
        row[b] = [cov[f"{b}<-{a}"], pop[b]]


#: zero-width and format codepoints (deleted by the audit) and whitespace codepoints (a run of them = one space).
#: ZERO WIDTH NON-JOINER and ZERO WIDTH JOINER (U+200C, U+200D) are NOT deleted: they carry meaning in fa (a
#: joined and a non-joined spelling are two words; RV-XB2RV2 m10)
_FORMAT_CHARS = re.compile("[\u00ad\u180e\u200b\u200e\u200f\u2060-\u2064\ufeff]")
_WS_CHARS = re.compile("[\\s\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+")


def _ws_squash(s: str) -> str:
    """The C1 audit's view of a surface: format codepoints deleted, whitespace runs one space, ends stripped. Used
    to COUNT surfaces that differ only so, never as a key."""
    return _WS_CHARS.sub(" ", _FORMAT_CHARS.sub("", unicodedata.normalize("NFC", s))).strip()


def whitespace_only(a_only: Iterable[tuple[str, str]], b_only: Iterable[tuple[str, str]]) -> int:
    """Entries of one run that equal an entry of the other run's SAME chunk once whitespace and format codepoints are
    squashed: different keys in production, so counted, never joined (the C1 audit)."""
    index = Counter((cid, _ws_squash(s)) for cid, s in b_only)
    return sum(1 for cid, s in a_only if index.get((cid, _ws_squash(s))))


def entry_pair_rows(
    acc: Acc, cl: str, entries: Mapping[str, Mapping[tuple[str, str], tuple[str, ...]]]
) -> None:
    """M11's entity_class agreement on the (chunk, surface) entries both runs hold, and the C1 whitespace audit."""
    for a, b in pair_names(entries):
        ea, eb = entries[a], entries[b]
        both = set(ea) & set(eb)
        agree = sum(1 for k in both if ea[k] == eb[k])
        acc.cluster("M11.entity_class_agreement", cl)[f"{a}-{b}"] = [agree, len(both)]
        acc.cluster("C1.whitespace_only_surfaces", cl)[f"{a}-{b}"] = [
            whitespace_only(set(ea) - set(eb), set(eb) - set(ea)),
            len(set(ea) | set(eb)),
        ]


# ------------------------------------------------------------------------------------------------- M10
def call_group(unit: Any) -> str | None:
    """claims_top | claims_bisected | relstep_top | relstep_single from production's ledger unit tag
    (``extract._unit_tag``; ``unit_extract._relstep_tag`` adds ``:s<seqs>`` to a single-chunk retry); None for any
    other call (the judge)."""
    if not unit or not str(unit).startswith("extract:"):
        return None
    from km.common import gateway_ledger

    u = str(unit)
    if u.startswith("extract:step:"):
        return (
            "relstep_single" if any(p.startswith("s") for p in u.split(":")[5:]) else "relstep_top"
        )
    return "claims_top" if gateway_ledger.unit_class(u) == "extract:top" else "claims_bisected"


def _calls_counts(rows: Iterable[Mapping[str, Any]], *, ledger: bool = False) -> Counter:
    """Per call group: calls, window-ended (finish length), guard-caught (stop_reason repetition_detected), raised,
    tokens. ``ledger``: gateway-ledger rows, one an ATTEMPT: only the FINAL attempt of a call counts (a retried
    attempt is not a call)."""
    c: Counter = Counter()
    for r in rows:
        if ledger and r.get("final") is False:
            continue
        g = call_group(r.get("unit"))
        if g is None:
            continue
        fin = r.get("finish_reason")
        tok = int(r.get("completion_tokens") or 0)
        c[(g, "calls")] += 1
        c[(g, "window_ended")] += fin == "length"
        c[(g, "guard_caught")] += r.get("stop_reason") == "repetition_detected"
        c[(g, "raised")] += bool(r.get("raised")) or r.get("ok") is False
        c[(g, "tokens")] += tok
        if fin != "stop":
            c[(g, "not_stop_tokens")] += tok
    return c


def _tokens(r: Mapping[str, Any]) -> int | None:
    v = r.get("prompt_tokens")
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def ledger_check(
    calls: Iterable[Mapping[str, Any]], ledger: Iterable[Mapping[str, Any]]
) -> tuple[str, dict[str, int]]:
    """calls.jsonl (one row a LOGICAL call) against the run's gateway ledger (FINAL rows), row by row.

    Production's empty-length defence (``LLMClient.generate_verbose``, D-IMPL-13: an answer that ends at the window
    with EMPTY content is re-asked once at a larger budget) issues TWO requests for one logical call, and each
    request's 200 response is booked with ``final`` true at ``attempt`` 0 (``_chat`` -> ``_record_attempt``), so the
    ledger's attempt keys cannot tell them apart. Counts alone cannot tell such a retry from a length-ended call that
    calls.jsonl LOST (both add one length-ended final row: RV-XB2RV2 m4, D-1390), so the check PAIRS rows:

    1. every logical call takes one final ledger row of the same unit label, the same prompt tokens (both requests of
       a call send the same messages; a call row without them, a raised call, takes any of its unit label) and the
       same length-endedness; a call no row backs -> "differ";
    2. every ledger row left over is an empty-length retry ONLY when it is length-ended AND pairs with a logical call
       of the same unit label and prompt tokens that no other retry row took (one retry per call; a call row without
       prompt tokens, a raised call or an S0 adapter row, pairs by unit label: a retry that answered empty or errored
       raises, and its call row names no prompt tokens); any other row left over -> "differ".

    "equal" when no row is left over, "equal-with-retries" when every left-over row paired (returned with the paired
    retries per group). LIMITS: a lost call whose unit label and prompt tokens equal another call's that retried
    nothing pairs with it; a lost call pairs with a call row WITHOUT prompt tokens of its unit label (unit labels repeat
    across documents, so on S0 adapter rows, which carry none, the check is by unit label only)."""
    led = [
        r for r in ledger if r.get("final") is not False and call_group(r.get("unit")) is not None
    ]
    cal = [r for r in calls if call_group(r.get("unit")) is not None]
    pool: Counter = Counter(
        (str(r.get("unit")), _tokens(r), r.get("finish_reason") == "length") for r in led
    )
    by_unit: dict[tuple[str, bool], list[tuple[str, int | None, bool]]] = {}
    for k in sorted(pool, key=repr):
        by_unit.setdefault((k[0], k[2]), []).append(k)
    paired_exact: Counter = (
        Counter()
    )  # (unit, prompt tokens) -> calls a retry row may still pair with
    paired_unit: Counter = (
        Counter()
    )  # unit -> calls without prompt tokens a retry row may still pair with
    unbacked = 0
    for c in sorted(cal, key=lambda r: _tokens(r) is None):  # calls with prompt tokens first
        u, t, ln = str(c.get("unit")), _tokens(c), c.get("finish_reason") == "length"
        if t is not None:
            key = (u, t, ln)
            if pool[key] > 0:
                pool[key] -= 1
                paired_exact[(u, t)] += 1
                continue
        else:
            key2 = next((k for k in by_unit.get((u, ln), []) if pool[k] > 0), None)
            if key2 is not None:
                pool[key2] -= 1
                paired_unit[u] += 1
                continue
        unbacked += 1
    retries = dict.fromkeys(CALL_GROUPS, 0)
    unpaired = 0
    for (u, t, ln), n in sorted(pool.items(), key=repr):
        for _ in range(n):
            if ln and t is not None and paired_exact[(u, t)] > 0:
                paired_exact[(u, t)] -= 1
            elif ln and paired_unit[u] > 0:
                paired_unit[u] -= 1
            else:
                unpaired += 1
                continue
            retries[str(call_group(u))] += 1
    if unbacked or unpaired:
        return "differ", retries
    return ("equal-with-retries" if any(retries.values()) else "equal"), retries


def m10_block(runs: Sequence[Run], of_record: bool) -> dict[str, Any]:
    """M10, languages pooled (H2): per run and call group from calls.jsonl (one row a logical call), checked against
    the run's gateway ledger row by row (:func:`ledger_check`, EVAL.20). ``empty_length_retries`` (the ledger's extra
    length-ended requests, each paired with its logical call) print beside ``window_ended`` (logical calls whose final answer ended at the window); of
    record, a missing or differing ledger makes M10 unreadable."""
    per_run: dict[str, Any] = {}
    reasons: list[str] = []
    for r in runs:
        if r.calls is None:
            reasons.append(f"{r.role}: no calls.jsonl")
            continue
        cc = _calls_counts(r.calls)
        check, retries = "absent", dict.fromkeys(CALL_GROUPS, 0)
        if r.ledger is not None:
            check, retries = ledger_check(r.calls, r.ledger)
        if of_record and check not in ("equal", "equal-with-retries"):
            reasons.append(f"{r.role}: calls.jsonl against the gateway ledger: {check}")
        per_run[r.role] = {
            g: {k: cc[(g, k)] for k in M10_KEYS} | {"empty_length_retries": retries[g]}
            for g in CALL_GROUPS
        }
        per_run[r.role]["ledger_check"] = check
    return {"languages": "pooled", "per_run": per_run, "readable": not reasons, "reasons": reasons}


# ------------------------------------------------------------------------------------------------- scoring
@dataclass
class Scored:
    leg: str
    roles: list[str]
    runs: list[Run]
    frames: Frames
    clusters: list[str]
    dropped: dict[str, dict[str, int]]
    raises: Raises
    accs: dict[str, Acc]
    m10: dict[str, Any]
    of_record: bool
    problems: list[str]
    cluster_language: dict[str, str]


def score_runs(runs: Sequence[Run], frames: Frames, not_a_reading: bool) -> Scored:
    roles = [r.role for r in runs]
    if len(set(roles)) != len(roles):
        raise ScoreRefused(
            f"two runs carry one role {sorted(roles)}: label them apart (side 'run' / arm)"
        )
    legs = {r.leg for r in runs}
    if len(legs) != 1:
        raise ScoreRefused("the runs are of two legs")
    leg = legs.pop()
    if leg == "R" and len(runs) == 3 and set(roles) != {"T1", "T2", "X"}:
        raise ScoreRefused(f"three Leg R runs must be T1, T2 and X, got {sorted(roles)}")
    if leg == "S" and not set(roles) <= {"T", "X"}:
        raise ScoreRefused("Leg S takes its arm T and arm X runs")
    problems = record_problems(runs, frames, leg)
    if problems and not not_a_reading:
        raise ScoreRefused(
            "not of record (pass --not-a-reading for a harness read): " + "; ".join(problems)
        )
    runs = sorted(runs, key=lambda r: role_key(r.role))
    roles = [r.role for r in runs]
    # R-146-46: a candidate X run is scored against ITS prompt's example names (every role, one set)
    x_variant = next((r.files.run_json.get("prompt_variant") for r in runs if r.role == "X"), None)
    try:
        examples = example_names(x_variant)
    except ValueError as exc:
        raise ScoreRefused(f"arm X's prompt variant {x_variant!r}: {exc}") from exc
    clusters, dropped, raises = complete_clusters(frames, runs)
    accs: dict[str, Acc] = {}
    cl_lang: dict[str, str] = {}
    for cl in clusters:
        langs_seen = {str(row.get("language") or "") for r in runs for row in r.side[cl]}
        if len(langs_seen) != 1:
            raise ScoreRefused(f"the runs disagree on the language of cluster {cl}")
        cl_lang[cl] = langs_seen.pop()
        sets: dict[str, dict[str, Any]] = {}
        for r in runs:
            merged: dict[str, dict[str, Any]] = {"units_all": {}, "units_doc": {}, "entries": {}}
            for row in r.side[cl]:
                views = chunk_views(r, frames, cl, row)
                derived = None if r.derived is None else r.derived.get((cl, str(row.get("run"))))
                got = score_row(r, cl, row, views, derived, accs, examples)
                for part, by_lang in got.items():
                    for lg, v in by_lang.items():
                        merged[part].setdefault(lg, {} if part == "entries" else set()).update(v)
            sets[r.role] = merged
        if leg != "R" or len(roles) < 2:
            continue  # Leg S, or one run: the per-run figures only
        langs = sorted({lg for s in sets.values() for by_lang in s.values() for lg in by_lang})
        for lg in langs:
            acc = accs.setdefault(lg, Acc())
            u_all = {role: sets[role]["units_all"].get(lg, set()) for role in roles}
            u_doc = {role: sets[role]["units_doc"].get(lg, set()) for role in roles}
            coverage_rows(acc, "M9.coverage", cl, u_all, u_all)
            coverage_rows(acc, "M9.coverage_docnoun", cl, u_doc, u_all)
            entry_pair_rows(acc, cl, {role: sets[role]["entries"].get(lg, {}) for role in roles})
    of_record = not problems and not not_a_reading
    m10 = m10_block(runs, of_record)
    return Scored(
        leg,
        roles,
        list(runs),
        frames,
        clusters,
        dropped,
        raises,
        accs,
        m10,
        of_record,
        problems,
        cl_lang,
    )


def score(run_dirs: Sequence[Path], frames: Frames, not_a_reading: bool) -> Scored:
    if not 1 <= len(run_dirs) <= 3:
        raise ScoreRefused("measures takes one to three runs")
    return score_runs([read_run(Path(d)) for d in run_dirs], frames, not_a_reading)


# ------------------------------------------------------------------------------------------------- measures.json
def _num(x: float) -> float | int:
    return int(x) if float(x).is_integer() else round(float(x), _ROUND)


def _sum_rows(rows: Mapping[str, Mapping[str, Any]], key: str) -> tuple[float, float]:
    k = n = 0.0
    for r in rows.values():
        v = r.get(key)
        if isinstance(v, list):
            k += v[0]
            n += v[1]
    return k, n


def ratio_figure(rows: Mapping[str, Mapping[str, Any]], roles: Sequence[str]) -> dict[str, Any]:
    """Per role the pooled ratio, the pairs' differences, and T-bar (T1 + T2) when both are present."""
    per_run = {}
    for r in roles:
        k, n = _sum_rows(rows, r)
        per_run[r] = _ratio(_num(k), _num(n))
    out: dict[str, Any] = {"per_run": per_run, "pairs": {}}
    for a, b in pair_names(roles):
        ra, rb = per_run[a]["rate"], per_run[b]["rate"]
        out["pairs"][f"{a}-{b}"] = {
            "diff": None if ra is None or rb is None else round(ra - rb, _ROUND)
        }
    if {"T1", "T2"} <= set(roles):
        k1, n1 = _sum_rows(rows, "T1")
        k2, n2 = _sum_rows(rows, "T2")
        out["t_bar"] = _ratio(_num(k1 + k2), _num(n1 + n2))
    return out


def coverage_figure(prims: Mapping[str, Mapping[str, Any]], roles: Sequence[str]) -> dict[str, Any]:
    pop: Counter = Counter()
    cov: Counter = Counter()
    for r in prims.values():
        pop.update(r.get("pop") or {})
        cov.update(r.get("cov") or {})
    out: dict[str, Any] = {
        "pop": {r: pop[r] for r in roles},
        "coverage": {k: _ratio(cov[k], pop[k.split("<-")[0]]) for k in sorted(cov)},
    }
    if set(roles) == {"T1", "T2", "X"}:
        den = pop["T1"] + pop["T2"]
        out["x"] = _ratio(cov["T1<-X"] + cov["T2<-X"], den)
        out["tt"] = _ratio(cov["T1<-T2"] + cov["T2<-T1"], den)
        out["floor_pair"] = {
            "a": _ratio(cov["T1<-T2"], pop["T1"]),
            "b": _ratio(cov["T2<-T1"], pop["T2"]),
        }
    return out


def _per_role(cnt: Counter, roles: Sequence[str], *key: Any) -> dict[str, Any]:
    return {r: cnt[(r, *key)] for r in roles}


def _ratio_per_role(
    cnt: Counter, roles: Sequence[str], num: tuple[Any, ...], den: tuple[Any, ...]
) -> dict[str, Any]:
    return {r: _ratio(cnt[(r, *num)], cnt[(r, *den)]) for r in roles}


def _subkeys(cnt: Counter, roles: Sequence[str], prefix: str) -> list[Any]:
    out = {key[2] for key in cnt if len(key) > 2 and key[0] in roles and key[1] == prefix}
    return sorted(out, key=lambda x: json.dumps(x, default=str))


def _per_doc(vals: Sequence[Any]) -> dict[str, Any]:
    got = [int(v) for v in vals if v is not None]
    return {
        "documents": len(got),
        "missing": len(vals)
        - len(got),  # documents without a derived row: the per-document figure is not read
        "total": sum(got),
        "mean": _rate(sum(got), len(got)),
        "max": max(got) if got else None,
    }


def language_block(acc: Acc, roles: Sequence[str]) -> dict[str, Any]:
    """measures.json's block of one language (counts and rates; no cluster id)."""
    c, d = acc.counts, acc.detail
    pairs = [f"{a}-{b}" for a, b in pair_names(roles)]
    blk: dict[str, Any] = {
        "clusters": len(d.get("M8.located_share", {})),
        "chunks": _per_role(c, roles, "chunks"),
        "units": _per_role(c, roles, "units"),
    }
    blk["M4"] = {
        sub: {
            "entries": _per_role(c, roles, "M4.entries", sub),
            "entries_per_chunk": {
                r: _rate(c[(r, "M4.entries", sub)], c[(r, "chunks")]) for r in roles
            },
            "share": {
                cls: _ratio_per_role(c, roles, ("M4.class", sub, cls), ("M4.entries", sub))
                for cls in (*M4_CLASSES, "heading", "low_value_union")
            },
            "lower_untestable": _per_role(c, roles, "M4.lower_untestable", sub),
        }
        for sub in ("all", "named", "generic")
    }
    blk["M5"] = {
        "typed_share_of_named": _ratio_per_role(c, roles, ("M5.named_typed",), ("M5.named",)),
        "type_distribution": {
            t: _per_role(c, roles, "M5.type", t) for t in _subkeys(c, roles, "M5.type")
        },
        "census_placed_share": _ratio_per_role(c, roles, ("M5.census_placed",), ("M11.entries",)),
    }
    blk["M6"] = {
        "subject_kind": {
            k: _per_role(c, roles, "M6.subject_kind", k)
            for k in _subkeys(c, roles, "M6.subject_kind")
        },
        "generic_subject_rate_by_kind": _ratio_per_role(
            c, roles, ("M6.subject_kind", "generic"), ("M9.facts",)
        ),
        "p4_lower": {
            k: _per_role(c, roles, "M6.p4_lower", k) for k in ("generic", "not", "untestable")
        },
        "generic_subject_rate_by_p4": {
            r: _ratio(
                c[(r, "M6.p4_lower", "generic")],
                c[(r, "M6.p4_lower", "generic")] + c[(r, "M6.p4_lower", "not")],
            )
            for r in roles
        },
        "facts_per_chunk": {r: _rate(c[(r, "M9.facts")], c[(r, "chunks")]) for r in roles},
    }
    unrec_rows = d.get("M7.unrecovered", {})
    blk["M7"] = {
        "unrecovered_rate": ratio_figure(unrec_rows, roles)["per_run"] if unrec_rows else None,
        "unrecovered_unitfree": _per_role(c, roles, "M7.unrecovered_unitfree"),
        "dropped_distinct": _per_role(c, roles, "M7.dropped_distinct"),
        "dropped_relations_distinct": {
            k: _per_role(c, roles, "M7.rel_drop_distinct", k)
            for k in _subkeys(c, roles, "M7.rel_drop_distinct")
        },
        "dropped_relation_rows": {
            k: _per_role(c, roles, "M7.rel_drop_rows", k)
            for k in _subkeys(c, roles, "M7.rel_drop_rows")
        },
        "rows_with_derived": {
            r: _ratio(c[(r, "M7.rows_derived")], c[(r, "M7.rows")]) for r in roles
        },
        "relation_unit_null": _per_role(c, roles, "M7.rel_unit_null"),
        "generic_with_type": _per_role(c, roles, "M7.generic_with_type"),
        "entry_not_in_chunk_or_section": _per_role(c, roles, "M7.entry_not_in_chunk"),
        "fact_subject_in_no_entry": _per_role(c, roles, "M7.fact_subject_no_entry"),
        "example_name_leak": _per_role(c, roles, "M7.example_name_leak"),
    }
    per_doc = d.get("M7.unrecovered_per_document", {})
    if per_doc:
        blk["M7"]["unrecovered_per_document"] = {
            r: _per_doc([row.get(r) for row in per_doc.values()]) for r in roles
        }
    blk["M8"] = {
        "located_share": ratio_figure(d.get("M8.located_share", {}), roles),
        "located_per_chunk": ratio_figure(d.get("M8.located_per_chunk", {}), roles),
        "relations_per_chunk": {r: _rate(c[(r, "M8.relations")], c[(r, "chunks")]) for r in roles},
        "breakdown": {
            k: _per_role(c, roles, "M8.class", k) for k in _subkeys(c, roles, "M8.class")
        },
        "in_unit": _ratio_per_role(c, roles, ("M8.in_unit_k",), ("M8.in_unit_n",)),
        "ends_by_kind": {
            k: _per_role(c, roles, "M8.ends", k) for k in _subkeys(c, roles, "M8.ends")
        },
        "by_origin": {
            k: _per_role(c, roles, "M8.origin", k) for k in _subkeys(c, roles, "M8.origin")
        },
    }
    blk["M9"] = {
        "coverage": coverage_figure(d.get("M9.coverage#primitives", {}), roles),
        "coverage_docnoun": coverage_figure(d.get("M9.coverage_docnoun#primitives", {}), roles),
        "facts_per_chunk": {r: _rate(c[(r, "M9.facts")], c[(r, "chunks")]) for r in roles},
        "unit_map": {how: _per_role(c, roles, "M9.unit_map", how) for how in UNIT_HOWS},
        "none_share": _ratio_per_role(c, roles, ("M9.unit_none",), ("M9.unit_verdicts",)),
        "validator_drop_share": _ratio_per_role(
            c, roles, ("M9.staging", "support_dropped"), ("M9.staging", "emitted")
        ),
        "judge_rescue_share": _ratio_per_role(
            c, roles, ("M9.staging", "judge_kept"), ("M9.staging", "stored_in_union")
        ),
        "subject_stability_multi": _ratio_per_role(
            c, roles, ("M9.stability_multi",), ("M9.stability_n",)
        ),
        "no_entity_anchor": {
            t: _ratio_per_role(c, roles, ("M9.anchor_none", t), ("M9.anchor_n", t))
            for t in ("deterministic", "judge")
        },
    }
    blk["M11"] = {
        "kind_unstable": _ratio_per_role(c, roles, ("M11.kind_unstable",), ("M11.entries",)),
        "type_unstable": _ratio_per_role(c, roles, ("M11.type_unstable",), ("M11.entries",)),
        "entity_class_agreement": {
            p: _ratio(*(_num(x) for x in _sum_rows(d.get("M11.entity_class_agreement", {}), p)))
            for p in pairs
        },
    }
    blk["C1"] = {
        "whitespace_only_surfaces": {
            p: _ratio(*(_num(x) for x in _sum_rows(d.get("C1.whitespace_only_surfaces", {}), p)))
            for p in pairs
        }
    }
    return blk


def run_ceiling(r: Run) -> dict[str, Any]:
    """D-1393: the run.json ``incomplete`` flag (a run the runtime call ceiling cut) and its ``call_ceiling`` COUNTS
    (numbers and flags only: no unit label, no path), so verdict reads them from the measures as well as from
    guards.json (``margins.incomplete_cause`` reads this block)."""
    rj = r.files.run_json or {}
    cc = rj.get("call_ceiling")
    counts = (
        {k: v for k, v in sorted(cc.items()) if v is None or isinstance(v, bool | int | float)}
        if isinstance(cc, Mapping)
        else None
    )
    return {"incomplete": bool(rj.get("incomplete")), "call_ceiling": counts}


def measures_doc(s: Scored) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "tool": TOOL,
        "leg": s.leg,
        "of_record": s.of_record,
        "stamp": None if s.of_record else NOT_A_READING,
        "not_of_record_reasons": s.problems,
        "roles": s.roles,
        "pairs": [f"{a}-{b}" for a, b in pair_names(s.roles)],
        "runs": {
            r.role: {
                "run_id": r.run_id,
                "arm": r.arm,
                "adapter": r.adapter,
                "side_sha256": r.side_sha256,
                "derived": r.derived is not None,
                "calls": r.calls is not None,
                "ledger": r.ledger is not None,
            }
            | run_ceiling(r)
            for r in s.runs
        },
        "frames": {"schema": s.frames.source, "sha256": s.frames.sha256},
        "census_sha256": census.provenance(),
        "language_basis": "chunk language; M7.unrecovered_per_document and the staging counters: document language",
        "documents": {
            "kind": "document" if s.leg == "R" else "passage",
            "listed": len(s.frames.clusters) if s.frames.clusters is not None else None,
            "complete": len(s.clusters),
            "dropped": s.dropped,
            **s.raises.block(),
            "by_document_language": dict(sorted(Counter(s.cluster_language.values()).items())),
        },
        "layers": LAYERS,
        "by_language": {lg: language_block(s.accs[lg], s.roles) for lg in sorted(s.accs)},
        "M10": s.m10,
    }


def detail_doc(s: Scored) -> dict[str, Any]:
    return {
        "schema": DETAIL_SCHEMA,
        "tool": TOOL,
        "leg": s.leg,
        "of_record": s.of_record,
        "stamp": None if s.of_record else NOT_A_READING,
        "roles": s.roles,
        "clusters": "document" if s.leg == "R" else "passage",
        "by_language": {
            lg: {
                fig: {cl: rows[cl] for cl in sorted(rows)}
                for fig, rows in sorted(acc.detail.items())
            }
            for lg, acc in sorted(s.accs.items())
        },
    }


def _require_local_only(out: Path) -> None:
    if "local-only" not in out.resolve().parts:
        raise ScoreRefused(
            f"{out}: the per-cluster detail holds cluster ids: write under a local-only directory"
        )


def write_measures(
    s: Scored, out: Path, *, detail_out: Path | None = None, synthetic: bool = False
) -> tuple[Path, Path]:
    """measures.json (text-free) at ``out`` and the per-cluster detail at ``detail_out`` (default ``<stem>-detail.json``
    beside ``out``: the path ``xprompt.margins`` and ``c3c4`` read); the DETAIL holds cluster ids, so it must sit under
    a local-only directory unless ``synthetic`` (the golden of synthetic material only)."""
    out = Path(out).resolve()
    detail = Path(detail_out).resolve() if detail_out else out.with_name(f"{out.stem}-detail.json")
    if not synthetic:
        _require_local_only(detail)
    out.parent.mkdir(parents=True, exist_ok=True)
    detail.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_dump(measures_doc(s)), encoding="utf-8")
    detail.write_text(_dump(detail_doc(s)), encoding="utf-8")
    return out, detail


# ------------------------------------------------------------------------------------------------- attribution
def _carrying_half(parts: Sequence[float]) -> int | None:
    tot = sum(abs(x) for x in parts)
    if not tot:
        return None
    run = 0.0
    for i, x in enumerate(sorted((abs(v) for v in parts), reverse=True), start=1):
        run += x
        if run >= tot / 2:
            return i
    return len(parts)


def decompose(rows: Mapping[str, Mapping[str, Any]], a: str, b: str) -> dict[str, Any]:
    """f(a) - f(b) of a ratio of sums split EXACTLY by cluster: part(d) = k_a,d / N_a - k_b,d / N_b."""
    _, na = _sum_rows(rows, a)
    _, nb = _sum_rows(rows, b)
    parts = []
    for cl in sorted(rows):
        ka = (rows[cl].get(a) or [0, 0])[0]
        kb = (rows[cl].get(b) or [0, 0])[0]
        parts.append((ka / na if na else 0.0) - (kb / nb if nb else 0.0))
    tot = sum(abs(x) for x in parts)
    return {
        "diff": round(sum(parts), _ROUND),
        "clusters": len(parts),
        "largest_cluster_share": round(max(abs(x) for x in parts) / tot, _ROUND) if tot else None,
        "clusters_carrying_half": _carrying_half(parts),
    }


def attribution_doc(s: Scored) -> dict[str, Any]:
    """C1 ATTRIBUTION (m13; CARD 9): on ONE run pair, each verdict figure's difference split by cluster (the largest
    cluster's share of it), by call class (M8 by relation origin, M10 by call group) and by pass (M9: the units one run
    holds and the other lacks, by the most passes that sighted one of their facts: 1 = pass-to-pass variance), and the
    uncitable quotes by P4's classes; the whitespace-only surfaces beside them. Counts only."""
    if len(s.roles) != 2 or s.leg != "R":
        raise ScoreRefused("attribution reads ONE Leg R pair of runs")
    a, b = s.roles
    out: dict[str, Any] = {
        "schema": ATTRIBUTION_SCHEMA,
        "tool": TOOL,
        "of_record": s.of_record,
        "stamp": None if s.of_record else NOT_A_READING,
        "pair": f"{a}-{b}",
        "runs": {r.role: {"run_id": r.run_id, "side_sha256": r.side_sha256} for r in s.runs},
        "by_language": {},
    }
    passes = _pass_split(s)
    for lg, acc in sorted(s.accs.items()):
        d, c = acc.detail, acc.counts
        blk: dict[str, Any] = {}
        for fig in ("M8.located_share", "M8.located_per_chunk", "M7.unrecovered"):
            if fig in d:
                blk[fig] = decompose(d[fig], a, b)
        for fig in COVERAGE_FIGURES:
            prims = d.get(f"{fig}#primitives", {})
            if prims:
                dis = [
                    (p["pop"][a] - p["cov"][f"{a}<-{b}"]) + (p["pop"][b] - p["cov"][f"{b}<-{a}"])
                    for _cl, p in sorted(prims.items())
                ]
                tot = sum(dis)
                blk[fig] = {
                    "disagreeing_units": tot,
                    "largest_cluster_share": round(max(dis) / tot, _ROUND) if tot else None,
                    "clusters_carrying_half": _carrying_half([float(x) for x in dis]),
                }
        blk["M8.uncitable_by_class"] = {
            k: {r: c[(r, "M8.class", k)] for r in s.roles}
            for k in _subkeys(c, s.roles, "M8.class")
            if k != "CITABLE"
        }
        blk["M8.by_origin"] = {
            k: {r: c[(r, "M8.origin", k)] for r in s.roles}
            for k in _subkeys(c, s.roles, "M8.origin")
        }
        blk["M9.units_one_run_only_by_passes"] = passes.get(lg, {})
        ws = _sum_rows(d.get("C1.whitespace_only_surfaces", {}), f"{a}-{b}")
        blk["C1.whitespace_only_surfaces"] = _ratio(_num(ws[0]), _num(ws[1]))
        out["by_language"][lg] = blk
    out["M10"] = {
        r: {g: v for g, v in s.m10["per_run"].get(r, {}).items() if g in CALL_GROUPS}
        for r in s.roles
    }
    return out


def _pass_split(s: Scored) -> dict[str, dict[str, dict[str, int]]]:
    a, b = s.roles
    res: dict[str, dict[str, Counter]] = {}
    for cl in s.clusters:
        units: dict[str, dict[tuple[str, str, int], int]] = {}
        for r in s.runs:
            u: dict[tuple[str, str, int], int] = {}
            for row in r.side[cl]:
                for cid, cv in chunk_views(r, s.frames, cl, row).items():
                    for k, _how, fact in cv.claims:
                        if k is None:
                            continue
                        n = len(set(fact.get("sighting_passes") or fact.get("passes") or []))
                        key = (cv.frame.language, cid, k)
                        u[key] = max(u.get(key, 0), n)
            units[r.role] = u
        for x, y in ((a, b), (b, a)):
            for key, n in units[x].items():
                if key not in units[y]:
                    res.setdefault(key[0], {a: Counter(), b: Counter()})[x][str(min(n, 3))] += 1
    return {
        lg: {role: dict(sorted(cn.items())) for role, cn in v.items()}
        for lg, v in sorted(res.items())
    }


# ------------------------------------------------------------------------------------------------- c1
#: the C1 pair classes of ``synth c1-pairs`` (pairs.json ``class``; a pair without one is an irrelevant pair)
C1_IRRELEVANT = "irrelevant"
C1_WS_CODEPOINT = "whitespace_codepoint"


def m8_scorer_located(s: Scored) -> int:
    """The scorer's located relations of a ONE-run score: the M8.located_share numerators, every language and
    cluster."""
    role = s.roles[0]
    return sum(
        int(row[role][0])
        for acc in s.accs.values()
        for row in acc.detail.get("M8.located_share", {}).values()
        if role in row
    )


def _relations_of(s: Scored) -> Iterator[tuple[str, str, int, Mapping[str, Any]]]:
    """(cluster, chunk id, index, relation) of every relation of the scored clusters, read straight from the side
    rows in file order."""
    run = s.runs[0]
    for cl in s.clusters:
        for n, row in enumerate(run.side.get(cl, [])):
            for ch in row.get("chunks") or []:
                for i, rel in enumerate(ch.get("relations") or []):
                    if isinstance(rel, Mapping):
                        yield f"{cl}#{n}", str(ch.get("chunk_id")), i, rel


def production_citable(text: str, quote: Any) -> bool:
    """Production's own citability predicate ``km.synth.relation_span.relation_is_citable``, called as extraction's
    ``quote_located`` calls it (``unit_extract_xp1.translate_graph``: the chunk's text alone, offsets 0..len)."""
    from km.synth.relation_span import relation_is_citable

    return isinstance(quote, str) and relation_is_citable(
        chunk_text=text, chunk_char_start=0, chunk_char_end=len(text), quote=quote
    )


def ws_codepoint_check(sa: Scored, sb: Scored, codepoints: Sequence[str]) -> dict[str, Any]:
    """One whitespace-codepoint pair (RV-XB2RV2 M3, D-1390): the scorer's located count moves EXACTLY as production's
    own citability predicate moves on the variant. Scorer: :func:`m8_scorer_located` of each member (the whole read:
    files, doors, chunk views, accumulators). Production: :func:`production_citable` on every relation of the same
    clusters, read straight from the side rows. Per codepoint (``U+XXXX``): production's move over the relations
    whose variant quote carries it (relations matched by position: the variant rewrites values, never order). M9 /
    M10 equality prints beside it (immune by construction; a line, never a stop). LIMIT: a pair of several codepoints
    (the C1 controls) is compared in total; its per-codepoint split is production's only."""
    texts = {f.chunk_id: f.text for cl in sa.clusters for f in sa.frames.of(cl)}
    texts.update({f.chunk_id: f.text for cl in sb.clusters for f in sb.frames.of(cl)})
    pa = {
        k[:3]: production_citable(texts.get(k[1], ""), k[3].get("quote")) for k in _relations_of(sa)
    }
    per_cp: dict[str, dict[str, int]] = {}
    prod_b = 0
    for cl, cid, i, rel in _relations_of(sb):
        q = rel.get("quote")
        cited = production_citable(texts.get(cid, ""), q)
        prod_b += cited
        for cp in codepoints:
            if isinstance(q, str) and chr(int(cp[2:], 16)) in q:
                row = per_cp.setdefault(cp, {"relations": 0, "cited_a": 0, "cited_b": 0})
                row["relations"] += 1
                row["cited_a"] += pa.get((cl, cid, i), False)
                row["cited_b"] += cited
    scorer = [m8_scorer_located(sa), m8_scorer_located(sb)]
    prod = [sum(pa.values()), prod_b]
    ma, mb = measures_doc(sa), measures_doc(sb)
    m9 = [{lg: blk.get("M9") for lg, blk in m["by_language"].items()} for m in (ma, mb)]
    equal = scorer[0] == prod[0] and scorer[1] == prod[1]
    return {
        "codepoints": list(codepoints),
        "scorer": {"a": scorer[0], "b": scorer[1], "delta": scorer[1] - scorer[0]},
        "production": {"a": prod[0], "b": prod[1], "delta": prod[1] - prod[0]},
        "equal": equal,
        "per_codepoint": {
            cp: v | {"production_delta": v["cited_b"] - v["cited_a"]}
            for cp, v in sorted(per_cp.items())
        },
        "m9_equal": _dump(m9[0]) == _dump(m9[1]),
        "m10_equal": _dump(ma["M10"]) == _dump(mb["M10"]),
    }


def c1_doc(pairs_dir: Path, frames: Frames | None) -> dict[str, Any]:
    """Score XB2-E's C1 pairs (``synth c1-pairs``: ``DIR/pairs.json`` + ``DIR/<probe>/{a,b}/<run id>/``). An
    ``irrelevant`` pair (or one with no class) differs only by an irrelevant transform, so its measures (every per-run
    figure and M10) must be byte-identical, and so must its pair figures scored against a fixed partner (the same
    probe's unchanged member of another run, when the pairs hold one of another role). A ``whitespace_codepoint`` pair writes whitespace / control codepoints
    into quotes and surfaces, which production's exact keys DO see: it passes iff the scorer's located count moves
    exactly as production's own citability predicate moves (:func:`ws_codepoint_check`). The frames: ``--manifest``,
    else ``DIR/frames.json``."""
    pairs_dir = Path(pairs_dir)
    idx_path = pairs_dir / "pairs.json"
    if not idx_path.is_file():
        raise ScoreRefused(f"{pairs_dir}: no pairs.json")
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    if frames is None:
        frames = load_frames(pairs_dir / "frames.json")
    results: dict[str, Any] = {}
    lines: list[str] = []
    for p in idx.get("pairs") or []:
        key = str(p.get("probe")) + (f":{p['run']}" if p.get("run") else "")
        if key in results:
            raise ScoreRefused(f"pairs.json lists the pair {key} twice")
        cls = str(p.get("class") or C1_IRRELEVANT)
        if cls not in (C1_IRRELEVANT, C1_WS_CODEPOINT):
            raise ScoreRefused(f"pairs.json: pair {key} has an unknown class {cls!r}")
        sa, sb = (score([pairs_dir / str(p[side])], frames, True) for side in ("a", "b"))
        if cls == C1_WS_CODEPOINT:
            cps = [str(c) for c in p.get("codepoints") or []]
            if not cps or not all(re.fullmatch(r"U\+[0-9A-F]{4,6}", c) for c in cps):
                raise ScoreRefused(f"pairs.json: pair {key} names no codepoint in the U+XXXX form")
            chk = ws_codepoint_check(sa, sb, cps)
            results[key] = {"class": cls, "moved_items": p.get("moved")} | chk
            for cp, v in chk["per_codepoint"].items():
                lines.append(
                    f"XP-C1 WS-CODEPOINT {key} {cp}: relations {v['relations']} production delta "
                    f"{v['production_delta']}"
                )
            lines.append(
                f"XP-C1 WS-CODEPOINT {key} [{' '.join(cps) if len(cps) <= 4 else f'{cps[0]}..{cps[-1]}'}]: "
                f"scorer delta {chk['scorer']['delta']} production delta {chk['production']['delta']} "
                f"equal {'yes' if chk['equal'] else 'no'} (M9 equal {'yes' if chk['m9_equal'] else 'no'}, "
                f"M10 equal {'yes' if chk['m10_equal'] else 'no'})"
            )
            continue
        blocks = []
        for sx in (sa, sb):
            m = measures_doc(sx)
            blocks.append(_dump({"by_language": m["by_language"], "M10": m["M10"]}))
        res = {"class": cls, "equal": blocks[0] == blocks[1], "moved_items": p.get("moved")}
        # the pair figures (M9 coverage, M11): each member against a FIXED partner, the same probe's unchanged
        # member of another run of another role (RV-XB2RV2 m5); none when the pairs hold no such run
        partner = next(
            (
                q
                for q in idx.get("pairs") or []
                if q.get("probe") == p.get("probe") and q.get("run") != p.get("run") and q.get("a")
            ),
            None,
        )
        res["partner"] = None
        if partner is not None:
            try:
                duo = [
                    measures_doc(
                        score(
                            [pairs_dir / str(p[side]), pairs_dir / str(partner["a"])], frames, True
                        )
                    )
                    for side in ("a", "b")
                ]
            except ScoreRefused:
                duo = []
            if duo:
                res["partner"] = str(partner.get("run"))
                res["equal"] = res["equal"] and _dump(duo[0]["by_language"]) == _dump(
                    duo[1]["by_language"]
                )
        results[key] = res
    irr = {k: v for k, v in results.items() if v["class"] == C1_IRRELEVANT}
    ws = {k: v for k, v in results.items() if v["class"] == C1_WS_CODEPOINT}
    n, eq = len(irr), sum(1 for v in irr.values() if v["equal"])
    wn, weq = len(ws), sum(1 for v in ws.values() if v["equal"])
    line = f"XP-C1 IRRELEVANT-PAIRS: pairs {n} equal {eq} moved {n - eq}"
    if ws:
        line += f"; WS-CODEPOINT pairs {wn} scorer = production {weq} mismatch {wn - weq}"
    return {
        "schema": C1_SCHEMA,
        "tool": TOOL,
        "of_record": False,
        "stamp": NOT_A_READING,
        "pairs": n,
        "equal": eq,
        "moved": n - eq,
        "ws_pairs": wn,
        "ws_equal": weq,
        "ws_mismatch": wn - weq,
        "per_pair": results,
        "lines": lines,
        "line": line,
    }


# ------------------------------------------------------------------------------------------------- census check
def census_check(
    manifest: Path, original: Path | None = None, *, legr: Any = None, frames: Frames | None = None
) -> dict[str, Any]:
    """The KG of XB2-C on [S] (Leg R's STORED payloads, read from the frozen manifest): every stored relation's quote
    classified by the vendored ``p04b.classify`` in the scorer's own context (own chunk; the other chunks of the
    document the manifest holds), and, with ``original``, by the census's ORIGINAL file (sha-checked against the
    pin) on the same inputs: equality by count. Also production's locator on the same relations. Counts only.
    LIMIT: P4 kept no per-relation class, so the equality is against P4's code on [S], not its store-wide output;
    the scorer's "other chunk" context is the extract-eligible chunks the manifest holds (P4's main read every chunk
    of the document)."""
    import importlib

    if legr is None:
        legr = importlib.import_module("xprompt.legr_dataset").load(manifest)
    if frames is None:
        frames = load_frames(manifest)
    nrm, cls = census.quote_norm(), census.quote_classify()
    orig_cls = None
    if original is not None:
        orig = census.build_from_path(
            Path(original), "p04b_original", census.PINNED["p04b_quote_diag.py.txt"]
        )
        orig_cls = orig.classify
    counts: Counter = Counter()
    by_lang: dict[str, Counter] = {}
    for e in legr.documents:
        doc = str(e["doc_id"])
        fr = {f.chunk_id: f for f in frames.of(doc)}
        texts = {cid: f.text for cid, f in fr.items()}
        ntexts = {cid: nrm(t) for cid, t in texts.items()}
        for row in legr.stored(doc):
            cid = str(row.get("chunk_id"))
            payload = row.get("payload") or {}
            if cid not in fr:
                counts["relations_outside_the_manifest_chunks"] += len(
                    payload.get("relations") or []
                )
                continue
            others = [t for o, t in texts.items() if o != cid]
            others_n = [t for o, t in ntexts.items() if o != cid]
            lc = by_lang.setdefault(fr[cid].language, Counter())
            for rel in payload.get("relations") or []:
                q = str(rel.get("quote") or "")
                k = cls(q, texts[cid], ntexts[cid], others, others_n)
                counts["relations"] += 1
                lc[k] += 1
                lc["located_by_production"] += located(fr[cid], q)
                if orig_cls is not None:
                    counts[
                        "equal"
                        if orig_cls(q, texts[cid], ntexts[cid], others, others_n) == k
                        else "differ"
                    ] += 1
    n, eq = counts["relations"], counts["equal"]
    line = (
        f"XP-C0 CENSUS-EQUALITY: relations {n} equal {eq} differ {counts['differ']}"
        if orig_cls
        else None
    )
    return {
        "schema": "xp-census-check/1",
        "tool": TOOL,
        "manifest_sha256": frames.sha256,
        "census_sha256": census.provenance(),
        "counts": dict(sorted(counts.items())),
        "by_language": {lg: dict(sorted(c.items())) for lg, c in sorted(by_lang.items())},
        "line": line,
    }


# ------------------------------------------------------------------------------------------------- golden
GOLDEN_DIR = REPO / "tests" / "fixtures" / "xprompt" / "score"


def frames_doc_of_item(item_json: Path, doc_language: str | None = None) -> dict[str, Any]:
    """An ``xp-frames/1`` document of a synthetic PackItem (``sidefile.extract_doc_of_item``: build_inputs' chunks)."""
    doc = sf.extract_doc_of_item(item_json)
    chunks = []
    for c in doc.chunks:
        d = c.as_dict()
        chunks.append(
            {
                "chunk_id": str(d["chunk_id"]),
                "seq": d.get("seq"),
                "language": d.get("language"),
                "section": d.get("section"),
                "text": d.get("text"),
                "char_start": d.get("char_start"),
                "char_end": d.get("char_end"),
                "plurality": d.get("plurality"),
            }
        )
    return {
        "schema": FRAMES_SCHEMA,
        "documents": {str(doc.doc_id): {"language": doc_language, "chunks": chunks}},
    }


def golden(out_dir: Path = GOLDEN_DIR, side_dir: Path = sf.GOLDEN_DIR) -> list[Path]:
    """C0's GOLDEN: frames.json of the lane's synthetic document and measures.json + measures-detail.json of A0's
    golden pair (``tests/fixtures/xprompt/side``: golden-T1, golden-X; adapter stub, NOT A READING)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    runs = [Path(side_dir) / "golden-T1", Path(side_dir) / "golden-X"]
    lang = str(sf.read_jsonl(runs[0] / "golden-T1.side.jsonl")[0].get("language") or "")
    frames_path = out_dir / "frames.json"
    frames_path.write_text(_dump(frames_doc_of_item(sf.SYNTHETIC_ITEM, lang)), encoding="utf-8")
    s = score(runs, load_frames(frames_path), True)
    m, d = write_measures(s, out_dir / "measures.json", synthetic=True)
    return [frames_path, m, d]


# ------------------------------------------------------------------------------------------------- CLI
def _frames_arg(args: argparse.Namespace) -> Frames:
    if getattr(args, "dataset", None):
        if args.dataset != XC2_DS1:
            raise ScoreRefused(f"--dataset {args.dataset!r}: only {XC2_DS1}")
        return xc2_ds1_frames(getattr(args, "dataset_dir", None))
    if args.manifest is None:
        raise ScoreRefused("--manifest or --dataset is required")
    return load_frames(args.manifest)


def cli(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m xprompt.legr_score", description="XPROMPT label-free scorer M4-M11"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("measures", "attribution"):
        p = sub.add_parser(name)
        if name == "measures":
            p.add_argument(
                "--detail-out", type=Path, help="default: <out stem>-detail.json beside --out"
            )
        p.add_argument("--runs", nargs="+", required=True, type=Path)
        p.add_argument("--manifest", type=Path)
        p.add_argument("--dataset", choices=[XC2_DS1])
        p.add_argument("--dataset-dir", type=Path)
        p.add_argument("--out", required=True, type=Path)
        p.add_argument("--not-a-reading", action="store_true")
    cc = sub.add_parser(
        "census-check", help="the KG on [S]: the vendored classify against the census original"
    )
    cc.add_argument("--manifest", required=True, type=Path)
    cc.add_argument(
        "--original", type=Path, help="the census's original p04b_quote_diag.py (outside git)"
    )
    cc.add_argument("--out", required=True, type=Path)
    g = sub.add_parser("golden", help="C0's golden measures of A0's synthetic golden pair")
    g.add_argument("--out", type=Path, default=GOLDEN_DIR)
    p = sub.add_parser("c1")
    p.add_argument("--pairs", required=True, type=Path)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--not-a-reading", action="store_true")
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    try:
        if args.cmd == "golden":
            made = golden(out)
            print("XP-GOLDEN " + " ".join(p.name for p in made))
        elif args.cmd == "census-check":
            doc = census_check(args.manifest, args.original)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(_dump(doc), encoding="utf-8")
            print(
                doc["line"]
                or f"XP-C0 CENSUS-CHECK: relations {doc['counts'].get('relations', 0)} (no original)"
            )
            if doc["counts"].get("differ"):
                return 3
        elif args.cmd == "measures":
            s = score(args.runs, _frames_arg(args), args.not_a_reading)
            m, _d = write_measures(s, out, detail_out=args.detail_out)
            print(
                f"XP-MEASURES leg {s.leg} roles {'/'.join(s.roles)} clusters {len(s.clusters)} languages "
                f"{len(s.accs)} of_record {s.of_record} -> {m.name}"
            )
        elif args.cmd == "attribution":
            s = score(args.runs, _frames_arg(args), args.not_a_reading)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(_dump(attribution_doc(s)), encoding="utf-8")
            print(
                f"XP-ATTRIBUTION pair {'-'.join(s.roles)} clusters {len(s.clusters)} -> {out.name}"
            )
        else:
            doc = c1_doc(args.pairs, load_frames(args.manifest) if args.manifest else None)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(_dump(doc), encoding="utf-8")
            for line in doc["lines"]:
                print(line)
            print(doc["line"])
            return 0 if doc["moved"] == 0 and doc["ws_mismatch"] == 0 else 3
    except ScoreRefused as exc:
        print(f"XP-SCORE REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


def main() -> None:
    raise SystemExit(cli())


if __name__ == "__main__":
    main()
