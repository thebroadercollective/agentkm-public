"""Leg R's DRAW (TASKPLAN-XB2 r2 XB2-B, contract 3.3; K0 sections 1-2; rules data keys ``languages``, ``legr_draw``,
``legr_order``): the pure draw rule, the run order, the draw block's canonical bytes, and the ONE read-only store
snapshot the one-shot freeze reads (``legr_dataset.freeze`` writes what this module drew).

PURE PART (no database, no network; every test runs it on a fake store):
  * :func:`draw_block` / :func:`draw_block_sha256`: the rules data's DRAW BLOCK = ``languages.all`` + ``legr_draw`` +
    ``legr_order`` (the keys that decide which bytes are frozen and in which order they run). The manifest pins the
    sha256 of its canonical bytes, never the file's, so a later margin value never breaks the manifest (3.4).
    ``s1_stops`` and ``call_ceiling`` are NOT in it: they still hold values the controller fixes before the tag.
  * :func:`check_draw_block`: a placeholder anywhere in the block, a key this code does not implement, or a prose
    value that differs from the text this code implements REFUSES (the code would otherwise run another rule than
    the card states).
  * :func:`order_key`: md5 hex of the UTF-8 bytes ``"<doc_id>:<seed>"`` (with the colon; S0's SQL had none).
  * :func:`candidates` / :func:`pick`: the candidate predicate and the per-language seeded walk with the per-source-
    type cap, and the C2 funnel counts (before and after each exclusion source).
  * :func:`legr_order`: the canary block (the first pick of each language, languages in ``languages.all`` order,
    runs T1, X, T2 in that order) and the main block (the remaining documents in the seeded order of
    ``md5("<doc_id>:<seed>:order")``, three sweeps by the Latin rows: document i takes row i mod 3, sweep s runs
    entry s of every document).
  * :func:`s0_exclusion` (the S0 manifest under its sha256 / rows / distinct-ids count door) and
    :func:`closed_list` (a file of doc ids or the literal ``none:<D-row>``; REQUIRED).

STORE PART (:class:`DbStore`): ONE connection, ONE transaction opened REPEATABLE READ READ ONLY (the driver's own
execution options; ``SHOW transaction_isolation`` / ``transaction_read_only`` are asserted, never assumed),
``SET LOCAL statement_timeout``, ``current_database()`` asserted (MIG.06, MIG.12, TST.01). The candidate counts, every
document's production read (``km.claims.extract.load_extract_doc`` on the SAME connection) and its stored
``km.chunk_extractions`` rows come from that one snapshot (m15). The DSN is read from the process environment by
``km.common.config.driver_dsn`` (``set -a; . /etc/km/env; set +a``) and never printed. ``load_extract_doc``'s
known-attribute loader can WRITE a degradation row through its own engine (``claims.attribute_registry_capped``,
``claims.attribute_filler_language_fallback``); inside the snapshot both names are replaced in-process by a counter
(no src edit) and the counts go into the manifest: the freeze writes nothing to any store.

KEPT-COPY PART (:class:`KeptCopyStore`; CARD-REPEAT r1 9 S0-8; owner R-147-107 route (d), controller D-2059): the same
snapshot over a NAMED KEPT COPY of the pre-reset store (a ``km_clone_*`` database; the live ``km`` and every name that
is not a clone REFUSE, by :func:`kept_copy_problem`) with the canonical text read from the keep's canon root (never
the live derived tree) and checked BY HASH against the keep's sha256sum manifest, and an identity record (the clone's
K0-CLONE-IDENTITY file; the CLI requires it for a freeze) whose every row count and database COMMENT the copy must still
hold. The DSN is the process environment's
``KM_DATABASE_URL`` with its database replaced (:func:`kept_copy_dsn`; never printed); the database reached is
asserted, the transaction is REPEATABLE READ READ ONLY as above.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import uuid
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: the rules-data keys whose values make up the DRAW BLOCK (contract 3.4)
DRAW_BLOCK_KEYS = ("languages.all", "legr_draw", "legr_order")
RUNS = ("T1", "X", "T2")
#: the keys of ``legr_draw`` this code reads as values
_DRAW_VALUE_KEYS = frozenset(
    {
        "seed",
        "one_shot",
        "documents_per_language",
        "status",
        "source_type_excluded",
        "claim_eligible",
        "chunks_min",
        "chunks_max",
        "own_language_share_min",
        "max_per_source_type",
        "exclusion_sources_required",
        "s0_manifest_sha256",
        "s0_manifest_rows",
        "s0_manifest_distinct_doc_ids",
    }
)
#: the PROSE values of the draw block, verbatim: the rule this module implements. A card that changes one of these
#: texts changes the rule, so the freeze refuses until the code follows (never a silent divergence).
IMPLEMENTED_PROSE: dict[str, dict[str, str]] = {
    "legr_draw": {
        "order_key": "md5 hex of the UTF-8 bytes '<doc_id>:<seed>', ascending; ties by doc_id text ascending",
        "document_language": "km.documents.language in languages.all",
        "chunk_predicate": (
            "production's reader: kind in ELIGIBLE_KINDS, NOT quoted, extract_eligible, retrievable "
            "(extract.load_extract_doc)"
        ),
        # DESIGN-S6B B1 (owner R-146-37, D-1411): the reviewed rule is pass 1; the fill is pass 2
        "rule": (
            "per language: walk the seeded order; take a candidate unless its source_type already holds "
            "max_per_source_type; stop at that language's documents_per_language; a language that ends the walk "
            "short walks the seeded order again and takes every candidate not yet taken, whatever its source_type, "
            "until that count is reached (the fill; R-146-37: more documents of one kind are allowed)"
        ),
    },
    "legr_order": {
        "canary_block": (
            "the first picked document of each language in languages.all order, runs T1, X, T2 in that order"
        ),
        "main_block": (
            "three sweeps over the remaining documents in the seeded order of the whole draw (md5 of "
            "'<doc_id>:<seed>:order')"
        ),
        "latin_assignment": (
            "document i (0-based position in the main-block order) takes row i mod 3; sweep s runs each document's "
            "entry s"
        ),
    },
}
#: prose keys that only explain (no rule rides on them); any text is accepted
_NOTE_KEYS = {"legr_draw": frozenset({"exclusion_note", "infeasible"}), "legr_order": frozenset()}
#: where the rules data holds the controller's closed list (OUTSIDE the draw block, so the block keeps its K0 bytes)
CLOSED_LIST_RULING = ("controller_rulings", "legr_draw.controller_closed_list")
_ORDER_VALUE_KEYS = frozenset({"latin_rows"})
_PLACEHOLDER = re.compile(r"placeholder|\bTBD\b|<to be fixed>", re.I)


class DrawRefused(RuntimeError):
    """The draw (or the freeze around it) refused before any byte was written (exit 2)."""


def per_language(value: Any, langs: Sequence[str], key: str, *, minimum: int = 0) -> dict[str, int]:
    """CN-10 (TASKPLAN-XB2 3.8; owner R-146-37): a per-language count of the rules data is an int (every language) OR
    an object {language: int} over EXACTLY ``langs`` (languages.all): a missing or an extra language, a non-int or a
    value below ``minimum`` REFUSES (:class:`DrawRefused`). Returns {language: int} in ``langs`` order."""
    langs = list(langs)

    def ok(v: Any) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and v >= minimum

    if ok(value):
        return dict.fromkeys(langs, int(value))
    if isinstance(value, Mapping):
        missing, extra = sorted(set(langs) - set(value)), sorted(set(value) - set(langs))
        if missing or extra:
            raise DrawRefused(
                f"{key}: the object is not over exactly languages.all {langs} (missing {missing}, extra {extra})"
            )
        bad = sorted(k for k, v in value.items() if not ok(v))
        if bad:
            raise DrawRefused(f"{key}: {bad} carry no int >= {minimum}")
        return {lang: int(value[lang]) for lang in langs}
    raise DrawRefused(
        f"{key}: neither an int >= {minimum} nor an object {{language: int}} over languages.all"
    )


def documents_per_language(block: Mapping[str, Any]) -> dict[str, int]:
    """``legr_draw.documents_per_language`` read by :func:`per_language` over the block's ``languages.all``."""
    return per_language(
        block["legr_draw"]["documents_per_language"],
        block["languages.all"],
        "legr_draw.documents_per_language",
        minimum=1,
    )


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------------------------------------------ draw block
def draw_block(rules: Mapping[str, Any]) -> dict[str, Any]:
    """The DRAW BLOCK of the rules data (``languages.all`` + ``legr_draw`` + ``legr_order``)."""
    try:
        langs = list(rules["languages"]["all"])
        return {
            "languages.all": langs,
            "legr_draw": dict(rules["legr_draw"]),
            "legr_order": dict(rules["legr_order"]),
        }
    except (KeyError, TypeError) as exc:
        raise DrawRefused(
            f"the rules data has no draw block ({exc!r} missing): {list(DRAW_BLOCK_KEYS)}"
        ) from exc


def draw_block_sha256(block: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_bytes(dict(block)))


def _placeholders(obj: Any, path: str = "") -> list[str]:
    out: list[str] = []
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if str(k).lower() == "placeholder" and v not in (False, None):
                out.append(f"{path}.{k}")
            out.extend(_placeholders(v, f"{path}.{k}"))
    elif isinstance(obj, list | tuple):
        for i, v in enumerate(obj):
            out.extend(_placeholders(v, f"{path}[{i}]"))
    elif isinstance(obj, str) and _PLACEHOLDER.search(obj):
        out.append(path)
    return out


def check_draw_block(block: Mapping[str, Any]) -> list[str]:
    """Problems with the draw block (empty = this code implements exactly the rule it states)."""
    problems = [f"placeholder at {p}" for p in _placeholders(block)]
    draw, order = block.get("legr_draw") or {}, block.get("legr_order") or {}
    for name, part, values in (
        ("legr_draw", draw, _DRAW_VALUE_KEYS),
        ("legr_order", order, _ORDER_VALUE_KEYS),
    ):
        known = values | set(IMPLEMENTED_PROSE[name]) | _NOTE_KEYS[name]
        for k in sorted(set(part) - known):
            problems.append(f"{name}.{k}: a key this draw does not implement")
        for k, text in IMPLEMENTED_PROSE[name].items():
            if part.get(k) != text:
                problems.append(
                    f"{name}.{k}: the stated rule differs from the rule this code implements"
                )
    for k in sorted(_DRAW_VALUE_KEYS - set(draw)):
        problems.append(f"legr_draw.{k}: missing")
    if not problems:
        if draw.get("one_shot") is not True:
            problems.append("legr_draw.one_shot is not true")
        if sorted(draw.get("exclusion_sources_required") or []) != [
            "controller_closed_list",
            "s0_draws",
        ]:
            problems.append(
                "legr_draw.exclusion_sources_required is not {s0_draws, controller_closed_list}"
            )
        rows = order.get("latin_rows")
        if not (
            isinstance(rows, list)
            and len(rows) == 3
            and all(sorted(r) == sorted(RUNS) for r in rows)
            and all(sorted(col) == sorted(RUNS) for col in zip(*rows, strict=True))
        ):
            problems.append("legr_order.latin_rows is not a 3 x 3 Latin square over T1, X, T2")
        if not 0 < int(draw["chunks_min"]) <= int(draw["chunks_max"]):
            problems.append("legr_draw chunk bounds are not 0 < chunks_min <= chunks_max")
        langs = block.get("languages.all") or []
        if not langs or len(set(langs)) != len(langs):
            problems.append("languages.all is empty or repeats a language")
        else:
            try:
                documents_per_language(block)
            except DrawRefused as exc:
                problems.append(str(exc))
    return problems


# ------------------------------------------------------------------------------------------------------ the rule
def order_key(doc_id: str, seed: str) -> str:
    return hashlib.md5(f"{doc_id}:{seed}".encode(), usedforsecurity=False).hexdigest()


def main_order_key(doc_id: str, seed: str) -> str:
    return hashlib.md5(f"{doc_id}:{seed}:order".encode(), usedforsecurity=False).hexdigest()


@dataclass(frozen=True)
class DocRow:
    """One document of the store as the candidate read sees it (counts only, no text)."""

    doc_id: str
    language: str
    source_type: str
    status: str
    claim_eligible: bool
    #: chunk language -> chunks under production's reader predicate
    chunk_languages: Mapping[str, int] = field(default_factory=dict)

    @property
    def n_chunks(self) -> int:
        return sum(int(v) for v in self.chunk_languages.values())

    @property
    def own_share(self) -> float:
        n = self.n_chunks
        return int(self.chunk_languages.get(self.language, 0)) / n if n else 0.0


def predicate_problem(row: DocRow, block: Mapping[str, Any]) -> str | None:
    """None when ``row`` is a candidate by the draw rule's predicate (exclusions aside); else the first failing
    clause's name (the funnel's step)."""
    d = block["legr_draw"]
    if row.language not in block["languages.all"]:
        return "language"
    if row.status not in d["status"]:
        return "status"
    if row.source_type in d["source_type_excluded"]:
        return "source_type"
    if bool(row.claim_eligible) is not bool(d["claim_eligible"]):
        return "claim_eligible"
    if not int(d["chunks_min"]) <= row.n_chunks <= int(d["chunks_max"]):
        return "chunk_bounds"
    if row.own_share < float(d["own_language_share_min"]):
        return "own_language_share"
    return None


FUNNEL = (
    "language",
    "status",
    "source_type",
    "claim_eligible",
    "chunk_bounds",
    "own_language_share",
)


@dataclass
class Draw:
    """What the rule picked, with the C2 funnel counts (text-free)."""

    picks: dict[str, list[DocRow]]
    counts: dict[str, Any]


def candidates(
    rows: Sequence[DocRow], block: Mapping[str, Any]
) -> tuple[list[DocRow], dict[str, Any]]:
    """Every row passing the predicate (exclusions aside), and per language the funnel: documents read, then the
    count still standing after each clause."""
    langs = list(block["languages.all"])
    funnel: dict[str, dict[str, int]] = {
        lang: {"documents": 0, **dict.fromkeys(FUNNEL[1:], 0)} for lang in langs
    }
    out: list[DocRow] = []
    for r in rows:
        if r.language not in funnel:
            continue
        f = funnel[r.language]
        f["documents"] += 1
        failed = predicate_problem(r, block)
        for step in FUNNEL[1:]:
            if failed == step:
                break
            f[step] += 1
        if failed is None:
            out.append(r)
    return out, {"funnel": funnel}


def pick(
    rows: Sequence[DocRow],
    block: Mapping[str, Any],
    s0_ids: frozenset[str],
    closed_ids: frozenset[str],
) -> Draw:
    """The one-shot draw (DESIGN-S6B B1): per language, walk the seeded order over the candidates that survive both
    exclusion sources; PASS 1 (the reviewed rule) takes a candidate unless its source type already holds the cap and
    stops at the language's count; a language short after pass 1 walks the seeded order AGAIN (the FILL) and takes
    every candidate not yet taken, whatever its source type, until the count. A language's picks are its pass-1 picks
    in walk order, then its fill picks in walk order (so the canary, the first pick, is the reviewed rule's). A
    language still short after the fill REFUSES (rc 2: the rule returns to the card before the tag, never relaxed)."""
    d = block["legr_draw"]
    seed = str(d["seed"])
    want = documents_per_language(block)
    cap = int(d["max_per_source_type"])
    cands, counts = candidates(rows, block)
    per_lang: dict[str, dict[str, Any]] = {}
    picks: dict[str, list[DocRow]] = {}
    for lang in block["languages.all"]:
        mine = [r for r in cands if r.language == lang]
        after_s0 = [r for r in mine if r.doc_id not in s0_ids]
        after_closed = [r for r in after_s0 if r.doc_id not in closed_ids]
        walk = sorted(after_closed, key=lambda r: (order_key(r.doc_id, seed), r.doc_id))
        taken: list[DocRow] = []
        by_type: Counter[str] = Counter()
        for r in walk:  # pass 1: the reviewed rule (the cap)
            if len(taken) >= want[lang]:
                break
            if by_type[r.source_type] >= cap:
                continue
            taken.append(r)
            by_type[r.source_type] += 1
        under_cap = len(taken)
        if len(taken) < want[lang]:  # pass 2, the fill: whatever the source type
            held = {r.doc_id for r in taken}
            for r in walk:
                if len(taken) >= want[lang]:
                    break
                if r.doc_id in held:
                    continue
                taken.append(r)
                by_type[r.source_type] += 1
        picks[lang] = taken
        per_lang[lang] = {
            "candidates": len(mine),
            "excluded_s0": len(mine) - len(after_s0),
            "after_s0": len(after_s0),
            "excluded_closed_list": len(after_s0) - len(after_closed),
            "after_closed_list": len(after_closed),
            "picked": len(taken),
            "picked_under_cap": under_cap,
            "picked_fill": len(taken) - under_cap,
            "source_types": dict(sorted(by_type.items())),
        }
    counts["per_language"] = per_lang
    short = {
        lang: f"picked {v['picked']} of {want[lang]}"
        for lang, v in per_lang.items()
        if v["picked"] < want[lang]
    }
    if short:
        raise DrawRefused(
            f"the draw cannot fill its documents in {sorted(short)} ({short}) after the fill: the rule returns to "
            "the card before the tag (legr_draw.infeasible); it is never relaxed here"
        )
    return Draw(picks=picks, counts=counts)


def legr_order(picks: Mapping[str, Sequence[str]], block: Mapping[str, Any]) -> dict[str, Any]:
    """The canary block and the three main-block sweeps (``legr_order``). ``picks`` = language -> doc ids in pick
    order. Returns ``{"canary": [doc ids], "main": [doc ids], "latin_row": {doc id: row index},
    "sweeps": [[[doc id, run], ...] x 3]}``."""
    seed = str(block["legr_draw"]["seed"])
    rows = [list(r) for r in block["legr_order"]["latin_rows"]]
    canary = [picks[lang][0] for lang in block["languages.all"] if picks.get(lang)]
    rest = [d for lang in block["languages.all"] for d in (picks.get(lang) or [])[1:]]
    main = sorted(rest, key=lambda d: (main_order_key(d, seed), d))
    latin = {d: i % len(rows) for i, d in enumerate(main)}
    sweeps = [[[d, rows[latin[d]][s]] for d in main] for s in range(len(rows[0]))]
    return {"canary": canary, "main": main, "latin_row": latin, "sweeps": sweeps}


def n_batches(n_chunks: int, batch_chunks_max: int) -> int:
    return math.ceil(n_chunks / batch_chunks_max) if n_chunks else 0


# ------------------------------------------------------------------------------------------------------ exclusions
@dataclass(frozen=True)
class Exclusion:
    ids: frozenset[str]
    record: dict[str, Any]


def s0_exclusion(path: Path, block: Mapping[str, Any]) -> Exclusion:
    """S0's draw rows under the count door (K0 1 (a)): the file's sha256, its row count and its distinct doc ids
    must be the draw block's, else REFUSE."""
    d = block["legr_draw"]
    if not path.is_file():
        raise DrawRefused(f"the S0 manifest {path} is not a file")
    data = path.read_bytes()
    got = sha256_bytes(data)
    if got != d["s0_manifest_sha256"]:
        raise DrawRefused(
            f"the S0 manifest sha256 {got[:12]} is not the draw block's {str(d['s0_manifest_sha256'])[:12]}"
        )
    rows = json.loads(data.decode("utf-8"))
    ids = frozenset(str(r["doc_id"]) for r in rows)
    if len(rows) != int(d["s0_manifest_rows"]) or len(ids) != int(
        d["s0_manifest_distinct_doc_ids"]
    ):
        raise DrawRefused(
            f"the S0 manifest holds {len(rows)} rows / {len(ids)} distinct ids, the draw block states "
            f"{d['s0_manifest_rows']} / {d['s0_manifest_distinct_doc_ids']}"
        )
    return Exclusion(
        ids, {"path": str(path), "sha256": got, "rows": len(rows), "distinct_doc_ids": len(ids)}
    )


_NONE_RE = re.compile(r"^none:(D-\d+)$")


def ruled_closed_list(rules: Mapping[str, Any]) -> str:
    """The controller's closed list as the rules data holds it (``controller_rulings`` ->
    ``legr_draw.controller_closed_list``; A1 / D-1375); absent refuses."""
    top, key = CLOSED_LIST_RULING
    got = (rules.get(top) or {}).get(key)
    if not isinstance(got, str) or not got:
        raise DrawRefused(
            f"the rules data holds no {top}[{key!r}]: the controller's closed list is its ruling"
        )
    return got


def closed_list(arg: str | None, expected: str | None = None) -> Exclusion:
    """The controller's closed list: a file of doc ids (one a line; ``#`` comments and blank lines ignored; every id
    a UUID) or the literal ``none:<D-row>``. REQUIRED: None refuses. With ``expected`` (:func:`ruled_closed_list`)
    the argument must EQUAL it, else the freeze refuses."""
    if not arg:
        raise DrawRefused(
            "--closed-list is REQUIRED: a file of doc ids or the literal none:<D-row> (K0 1 (b))"
        )
    if expected is not None and arg != expected:
        raise DrawRefused(
            "--closed-list is not the rules data's controller_rulings['legr_draw.controller_closed_list'] (the "
            "controller's ruling): the two must be equal"
        )
    m = _NONE_RE.match(arg.strip())
    if m:
        return Exclusion(frozenset(), {"kind": "none", "d_row": m.group(1)})
    path = Path(arg)
    if not path.is_file():
        raise DrawRefused("--closed-list is neither none:<D-row> nor a readable file")
    data = path.read_bytes()
    ids: set[str] = set()
    for line in data.decode("utf-8").splitlines():
        s = line.split("#", 1)[0].strip()
        if not s:
            continue
        try:
            ids.add(str(uuid.UUID(s)))
        except ValueError as exc:
            raise DrawRefused("--closed-list holds a line that is not a doc id (UUID)") from exc
    return Exclusion(
        frozenset(ids),
        {"kind": "file", "path": str(path), "sha256": sha256_bytes(data), "n": len(ids)},
    )


# ------------------------------------------------------------------------------------------------------ the store
@dataclass
class Loaded:
    """One document as the snapshot returned it: production's reader output, the canonical text, the stored rows."""

    doc: Any  # km.claims.extract.ExtractDoc | None
    canon_text: str | None
    canon_path: str | None
    stored: list[dict[str, Any]]


class DegradationCounter:
    """Stands in for ``km.common.degradations.record.record`` inside the freeze: counts by class, writes nothing."""

    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()

    def __call__(self, cls: str, *_a: Any, **_k: Any) -> bool:
        self.counts[str(cls)] += 1
        return False


class _NoEngine:
    """What ``get_engine`` returns inside the freeze: any use raises (the neutralised recorder never uses it)."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("legr freeze: no engine outside the read-only snapshot may be used")


@contextlib.contextmanager
def neutralised_writers(counter: DegradationCounter) -> Iterator[None]:
    """Replace the two degradation writers reachable from ``load_extract_doc`` (and ``get_engine``, the only engine
    they would open) in-process for the duration of the snapshot; restored on exit."""
    from km.claims import extract as ex
    from km.common import db as kdb
    from km.common.degradations import record as rec

    targets = (
        (ex, "record_degradation", counter),
        (rec, "record", counter),
        (kdb, "get_engine", lambda *_a, **_k: _NoEngine()),
    )
    saved = [(mod, name, getattr(mod, name)) for mod, name, _ in targets]
    for mod, name, value in targets:
        setattr(mod, name, value)
    try:
        yield
    finally:
        for mod, name, value in saved:
            setattr(mod, name, value)


_CANDIDATE_SQL = (
    "SELECT d.doc_id::text AS doc_id, d.language AS language, d.source_type::text AS source_type,"
    " d.status::text AS status, d.claim_eligible AS claim_eligible, c.language AS chunk_language,"
    " count(c.chunk_id) AS n"
    " FROM km.documents d"
    " LEFT JOIN km.chunks c ON c.doc_id = d.doc_id AND c.kind = ANY(:kinds) AND NOT c.quoted"
    " AND c.extract_eligible AND c.retrievable"
    " WHERE d.language = ANY(:langs)"
    " GROUP BY 1, 2, 3, 4, 5, 6"
)
_STORED_SQL = (
    "SELECT chunk_id::text AS chunk_id, extractor_version, payload, group_meta, extracted_at"
    " FROM km.chunk_extractions WHERE doc_id = :d ORDER BY chunk_id"
)
#: CARD-REPEAT r1 3.2 (stratum F): every document whose documents.meta carries the extract_gate flag (the SOFT list
#: production wrote, km.claims.extract._write_extract_gate_signal), ANY language and status, with its eligible chunks by
#: the SAME reader predicate as _CANDIDATE_SQL; the status and the chunk band are applied by the caller (counted)
_FLAGGED_SQL = (
    "SELECT d.doc_id::text AS doc_id, coalesce(d.language, '') AS language,"
    " d.source_type::text AS source_type, d.status::text AS status, d.claim_eligible AS claim_eligible,"
    " d.meta->'extract_gate'->>'code' AS code, (d.meta->'extract_gate'->'codes')::text AS codes,"
    " c.language AS chunk_language, count(c.chunk_id) AS n"
    " FROM km.documents d"
    " LEFT JOIN km.chunks c ON c.doc_id = d.doc_id AND c.kind = ANY(:kinds) AND NOT c.quoted"
    " AND c.extract_eligible AND c.retrievable"
    " WHERE d.meta ? 'extract_gate'"
    " GROUP BY 1, 2, 3, 4, 5, 6, 7, 8"
)
_SHA_SQL = "SELECT doc_id::text AS doc_id, sha256 FROM km.documents WHERE doc_id = ANY(:ids)"


@dataclass(frozen=True)
class FlaggedRow:
    """One store-marked document (stratum F's census): the candidate read's row and the soft codes it carries."""

    row: DocRow
    code: str | None
    codes: tuple[str, ...]


class DbStore:
    """The production snapshot (see the module docstring). ``expect_db`` is ``km`` for the freeze; another name
    serves only the read-only SQL check on a lane database (the freeze refuses to write from it)."""

    def __init__(
        self,
        cfg: Any,
        expect_db: str = "km",
        statement_timeout_s: int = 120,
        derived_dir: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self.expect_db = expect_db
        self.timeout = int(statement_timeout_s)
        self.derived = (
            Path(derived_dir) if derived_dir else Path(cfg.paths.get("derived", "/srv/km/derived"))
        )
        self.degradations = DegradationCounter()
        self._conn: Any = None
        self._given: Any = None
        self._iso: str | None = None
        self._ro: str | None = None

    @classmethod
    def over_connection(
        cls, conn: Any, cfg: Any, expect_db: str, derived_dir: Path | None = None
    ) -> DbStore:
        """TESTS ONLY (a lane / km_test database, TST.01): the reads of this class over the CALLER's connection and
        transaction (no isolation of its own; the SHOW readings are recorded, not required). ``freeze`` refuses any
        store whose ``expect_db`` is not ``km``, so this can never write a manifest."""
        store = cls(cfg, expect_db=expect_db, derived_dir=derived_dir)
        store._given = conn
        return store

    def _dsn(self) -> str:
        """The DSN this snapshot connects with (read from the process environment; never printed)."""
        from km.common.config import driver_dsn

        return driver_dsn(allow_production=self.expect_db == "km")

    @contextlib.contextmanager
    def snapshot(self) -> Iterator[DbStore]:
        from sqlalchemy import text

        from km.common.config import assert_current_database
        from km.common.db import _build_engine

        if self._given is not None:
            conn = self._given
            assert_current_database(conn, self.expect_db)
            self._iso = str(conn.execute(text("SHOW transaction_isolation")).scalar_one())
            self._ro = str(conn.execute(text("SHOW transaction_read_only")).scalar_one())
            self._conn = conn
            try:
                with neutralised_writers(self.degradations):
                    yield self
            finally:
                self._conn = None
            return
        engine = _build_engine(self._dsn(), 1, 0)
        try:
            with engine.connect() as conn:
                conn = conn.execution_options(
                    isolation_level="REPEATABLE READ", postgresql_readonly=True
                )
                conn.execute(text(f"SET LOCAL statement_timeout = '{self.timeout}s'"))
                assert_current_database(conn, self.expect_db)
                iso = str(conn.execute(text("SHOW transaction_isolation")).scalar_one())
                ro = str(conn.execute(text("SHOW transaction_read_only")).scalar_one())
                if iso != "repeatable read" or ro != "on":
                    raise DrawRefused(
                        f"the snapshot is not REPEATABLE READ READ ONLY (isolation {iso!r}, read_only {ro!r})"
                    )
                self._conn = conn
                self._iso, self._ro = iso, ro
                try:
                    with neutralised_writers(self.degradations):
                        yield self
                finally:
                    self._conn = None
                    conn.rollback()
        finally:
            engine.dispose()

    def identity(self) -> dict[str, Any]:
        from sqlalchemy import text

        conn = self._conn
        head = conn.execute(text("SELECT max(version) FROM km.schema_migrations")).scalar_one()
        n = conn.execute(text("SELECT count(*) FROM km.schema_migrations")).scalar_one()
        return {
            "current_database": str(conn.execute(text("SELECT current_database()")).scalar_one()),
            "migration_head": str(head),
            "migrations_applied": int(n),
            "transaction_isolation": self._iso,
            "transaction_read_only": self._ro,
            "statement_timeout_s": self.timeout,
        }

    def candidate_rows(self, languages: Sequence[str]) -> list[DocRow]:
        from sqlalchemy import text

        from km.claims.extract import ELIGIBLE_KINDS

        got = self._conn.execute(
            text(_CANDIDATE_SQL), {"kinds": list(ELIGIBLE_KINDS), "langs": list(languages)}
        )
        acc: dict[str, dict[str, Any]] = {}
        for r in got.mappings():
            a = acc.setdefault(
                str(r["doc_id"]),
                {
                    "language": str(r["language"]),
                    "source_type": str(r["source_type"]),
                    "status": str(r["status"]),
                    "claim_eligible": bool(r["claim_eligible"]),
                    "chunks": {},
                },
            )
            if r["chunk_language"] is not None and int(r["n"]):
                a["chunks"][str(r["chunk_language"])] = int(r["n"])
        return [
            DocRow(
                doc_id=k,
                language=v["language"],
                source_type=v["source_type"],
                status=v["status"],
                claim_eligible=v["claim_eligible"],
                chunk_languages=dict(sorted(v["chunks"].items())),
            )
            for k, v in sorted(acc.items())
        ]

    def flagged_rows(self) -> list[FlaggedRow]:
        """Stratum F's census (card 3.2) inside the snapshot: every document carrying the extract_gate flag, with its
        eligible chunks by language (counts only; no text column)."""
        from sqlalchemy import text

        from km.claims.extract import ELIGIBLE_KINDS

        got = self._conn.execute(text(_FLAGGED_SQL), {"kinds": list(ELIGIBLE_KINDS)})
        acc: dict[str, dict[str, Any]] = {}
        for r in got.mappings():
            codes = json.loads(r["codes"]) if r["codes"] else []
            a = acc.setdefault(
                str(r["doc_id"]),
                {
                    "language": str(r["language"]),
                    "source_type": str(r["source_type"]),
                    "status": str(r["status"]),
                    "claim_eligible": bool(r["claim_eligible"]),
                    "code": None if r["code"] is None else str(r["code"]),
                    "codes": tuple(str(c) for c in codes) if isinstance(codes, list) else (),
                    "chunks": {},
                },
            )
            if r["chunk_language"] is not None and int(r["n"]):
                a["chunks"][str(r["chunk_language"])] = int(r["n"])
        return [
            FlaggedRow(
                row=DocRow(
                    doc_id=k,
                    language=v["language"],
                    source_type=v["source_type"],
                    status=v["status"],
                    claim_eligible=v["claim_eligible"],
                    chunk_languages=dict(sorted(v["chunks"].items())),
                ),
                code=v["code"],
                codes=v["codes"],
            )
            for k, v in sorted(acc.items())
        ]

    def doc_sha256s(self, doc_ids: Sequence[str]) -> dict[str, str]:
        """doc id -> km.documents.sha256 (the canonical text's file name) inside the snapshot."""
        from sqlalchemy import text

        ids = [uuid.UUID(d) for d in sorted(set(doc_ids))]
        if not ids:
            return {}
        got = self._conn.execute(text(_SHA_SQL), {"ids": ids}).mappings()
        return {str(r["doc_id"]): str(r["sha256"]) for r in got}

    def load(self, doc_id: str) -> Loaded:
        from sqlalchemy import text

        from km.claims.extract import load_extract_doc
        from km.common.spanmap import canon_paths, read_canon_file
        from km.orchestrator.core import Job

        job = Job(
            job_id=0, stage="extract", doc_id=uuid.UUID(doc_id), payload={}, attempts=1, priority=5
        )
        doc = load_extract_doc(self._conn, job, self.cfg)
        canon_text = canon_path = None
        if doc is not None:
            p = canon_paths(self.derived, doc.sha256)[0]
            canon_path = str(p)
            canon_text = read_canon_file(p) if p.is_file() else None
        stored = [
            {
                "chunk_id": str(r["chunk_id"]),
                "extractor_version": r["extractor_version"],
                "payload": r["payload"],
                "group_meta": r["group_meta"],
                "extracted_at": r["extracted_at"].isoformat()
                if r["extracted_at"] is not None
                else None,
            }
            for r in self._conn.execute(text(_STORED_SQL), {"d": uuid.UUID(doc_id)}).mappings()
        ]
        return Loaded(doc=doc, canon_text=canon_text, canon_path=canon_path, stored=stored)


# ------------------------------------------------------------------------------------------------------ the kept copy
#: the live store's name: a kept-copy freeze never reads it (R-147-107 (d): the frozen sample comes from a KEPT copy of
#: the store as it stood before the reset, never from the store the reset rebuilt)
LIVE_DB = "km"
#: CARD-REPEAT r1 9 S0-8: a kept copy is a CLONE of the pre-reset store; no other database name is read as one
KEPT_COPY_NAME_RE = re.compile(r"^km_clone_[a-z0-9_]+$")
#: the identity door's tables (REVIEW-FRZ-code m2): EVERY row of the identity record's ROW COUNTS table (the
#: K0-CLONE-IDENTITY template's ten, k0_clone_restore.sh's VERIFY SQL, claims_superseded included) and the migration
#: ledger; a write to the copy at equal document / chunk counts (a stage run on it) moves one of these
IDENTITY_SQL: dict[str, str] = {
    "documents": "SELECT count(*) FROM km.documents",
    "chunks": "SELECT count(*) FROM km.chunks",
    "claims": "SELECT count(*) FROM km.claims",
    "pages": "SELECT count(*) FROM km.pages",
    "entities": "SELECT count(*) FROM km.entities",
    "tensions": "SELECT count(*) FROM km.tensions",
    "relations": "SELECT count(*) FROM km.relations",
    "chunk_extractions": "SELECT count(*) FROM km.chunk_extractions",
    "retrieval_traces": "SELECT count(*) FROM km.retrieval_traces",
    "claims_superseded": "SELECT count(*) FROM km.claims WHERE superseded_by IS NOT NULL",
    "schema_migrations": "SELECT count(*) FROM km.schema_migrations",
}
#: counted into the kept copy's row counts, REPORT-ONLY (the identity record does not carry them, so no door holds them):
#: km.attributes is the attribute registry the freeze's known-attribute read loads (CARD-REPEAT r1 2.4 (h)): every row,
#: and the canonical rows the loader itself counts against its read limit (km.claims.extract's registry-capped check)
REPORT_SQL: dict[str, str] = {
    "attributes": "SELECT count(*) FROM km.attributes",
    "attributes_canonical": "SELECT count(*) FROM km.attributes WHERE status = 'canonical'",
}
_COMMENT_SQL = "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()"
_SHA256_LINE = re.compile(r"^([0-9a-f]{64}) [ *](.+)$")
_ID_CLONE_RE = re.compile(r"^CLONE\s+name=(\S+)\s*$", re.M)
_ID_LEDGER_RE = re.compile(r"^LEDGER\s+schema_migrations clone=(\d+)\b", re.M)
_ID_ROW_RE = re.compile(r"^\s+([a-z_]+) \| (\d+) \| (\d+) \| (?:yes|no)\s*$", re.M)
#: the template's COMMENT line: ``COMMENT <the database comment the restore read back> ... [restore.out COMMENT]``
_ID_COMMENT_RE = re.compile(r"^COMMENT[ ]+(\S.*?)[ ]+\[restore\.out COMMENT\][ ]*$", re.M)
#: the template's value for a field its outputs did not carry: never read as a value
NOT_READ = "NOT READ"


def kept_copy_problem(name: str) -> str | None:
    """Why ``name`` may not be read as a kept copy (None = it may): the live ``km`` refuses, and so does every name
    that is not a clone (``km_test*``, ``km_e2e*``, ``km_personal*``, an empty name ...)."""
    if name == LIVE_DB:
        return (
            "the live store km: a kept-copy freeze never reads it (R-147-107 (d): a KEPT copy of the pre-reset "
            "store)"
        )
    if not KEPT_COPY_NAME_RE.match(name or ""):
        return f"{name!r} is not a kept copy (a km_clone_<name> database)"
    return None


def kept_copy_dsn(base: str, name: str) -> str:
    """``base`` (the process environment's ``KM_DATABASE_URL``) with its database replaced by the kept copy ``name``.
    The result must name ``name`` by BOTH SQLAlchemy's and libpq's parse (``km.common.config.dsn_database``), so a base
    DSN whose ``dbname`` parameter would win over the path, or one that does not parse, REFUSES. Never printed."""
    from km.common.config import dsn_database

    why = kept_copy_problem(name)
    if why:
        raise DrawRefused(why)
    if not base or "/" not in base:
        raise DrawRefused(
            "KM_DATABASE_URL is unset or names no database (set -a; . /etc/km/env; set +a)"
        )
    head, _, tail = base.rpartition("/")
    query = tail.split("?", 1)[1] if "?" in tail else ""
    dsn = f"{head}/{name}" + (f"?{query}" if query else "")
    if dsn_database(dsn) != name:
        raise DrawRefused(
            f"the DSN built for {name!r} does not name it (a dbname parameter, or a DSN that does not parse)"
        )
    return dsn


def read_sha256sum_manifest(data: bytes) -> dict[str, str]:
    """A ``sha256sum`` listing (``<64 hex>  <path>`` or ``<64 hex> *<path>``) as {relative path: sha256}. A malformed
    line, an absolute path, a path that climbs out (``..``) or a path listed twice REFUSES."""
    out: dict[str, str] = {}
    for n, line in enumerate(data.decode("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        m = _SHA256_LINE.match(line)
        if not m:
            raise DrawRefused(f"the canon manifest's line {n} is not a sha256sum line")
        rel = m.group(2)
        if rel.startswith("/") or ".." in Path(rel).parts:
            raise DrawRefused(f"the canon manifest's line {n} names a path outside its root")
        if rel in out:
            raise DrawRefused(f"the canon manifest lists line {n}'s path twice")
        out[rel] = m.group(1)
    if not out:
        raise DrawRefused("the canon manifest lists no file")
    return out


def identity_record_counts(text_: str) -> dict[str, Any]:
    """The kept clone's identity record (the K0-CLONE-IDENTITY template of k0_identity_fill.py): its clone name, its
    database COMMENT, its ``schema_migrations`` count and the CLONE column of EVERY row of its ROW COUNTS table (the
    identity door's tables, :data:`IDENTITY_SQL`). A record that lacks any of them, or carries a row count the door
    cannot read, REFUSES (a field the record reads NOT READ is never guessed)."""
    clone = _ID_CLONE_RE.search(text_)
    ledger = _ID_LEDGER_RE.search(text_)
    comment = _ID_COMMENT_RE.search(text_)
    rows = {m.group(1): int(m.group(2)) for m in _ID_ROW_RE.finditer(text_)}
    missing = [t for t in IDENTITY_SQL if t != "schema_migrations" and t not in rows]
    unknown = sorted(t for t in rows if t not in IDENTITY_SQL or t == "schema_migrations")
    if unknown:
        raise DrawRefused(
            "the identity record carries a row count the identity door does not read: "
            + ", ".join(unknown)
        )
    comment_text = None if comment is None or comment.group(1) == NOT_READ else comment.group(1)
    if clone is None or ledger is None or comment_text is None or missing:
        raise DrawRefused(
            "the identity record lacks "
            + ", ".join(
                (["its CLONE name"] if clone is None else [])
                + (["its COMMENT"] if comment_text is None else [])
                + (["its schema_migrations count"] if ledger is None else [])
                + [f"the {t} row count" for t in missing]
            )
        )
    counts = {t: rows[t] for t in IDENTITY_SQL if t != "schema_migrations"}
    counts["schema_migrations"] = int(ledger.group(1))
    return {"clone": clone.group(1), "comment": comment_text, "counts": counts}


class KeptCopyStore(DbStore):
    """S0-8 (CARD-REPEAT r1 9; owner R-147-107 route (d); controller D-2059): the freeze's ONE snapshot over a NAMED
    KEPT COPY of the pre-reset store. Doors, each before the first document read: the name is a clone and never the
    live ``km`` (:func:`kept_copy_problem`); the DSN names it (:func:`kept_copy_dsn`); the database reached is it
    (``assert_current_database``); the transaction is REPEATABLE READ READ ONLY (the base class); the canon root is not
    the live derived tree and holds ``canon/``; the keep's sha256sum manifest parses; with an identity record, the
    record is this clone's and the copy still holds every row count and the database COMMENT it carries (else it moved
    since it was kept). Every document
    the snapshot loads has its canonical text checked BY HASH against the keep's manifest (:meth:`verify_canon`)."""

    kept_copy = True

    def __init__(
        self,
        cfg: Any,
        source_db: str,
        *,
        canon_root: Path,
        canon_manifest: Path,
        identity_record: Path | None = None,
        statement_timeout_s: int = 120,
    ) -> None:
        why = kept_copy_problem(source_db)
        if why:
            raise DrawRefused(why)
        self._setup(
            cfg, source_db, canon_root, canon_manifest, identity_record, statement_timeout_s
        )

    def _setup(
        self,
        cfg: Any,
        source_db: str,
        canon_root: Path,
        canon_manifest: Path,
        identity_record: Path | None,
        statement_timeout_s: int,
    ) -> None:
        root = Path(canon_root).resolve()
        live = Path(cfg.paths.get("derived", "/srv/km/derived")).resolve()
        if root == live or live in root.parents:
            raise DrawRefused(
                "--canon-root is the LIVE derived tree (rebuilt by the reset): name the keep's canon root"
            )
        if not (root / "canon").is_dir():
            raise DrawRefused(f"{root}/canon is not a directory: not a canon root")
        mpath = Path(canon_manifest)
        if not mpath.is_file():
            raise DrawRefused(f"the canon manifest {mpath} is not a file")
        mbytes = mpath.read_bytes()
        self.canon_manifest = read_sha256sum_manifest(mbytes)
        self.canon_manifest_record: dict[str, Any] = {
            "path": str(mpath),
            "sha256": sha256_bytes(mbytes),
            "entries": len(self.canon_manifest),
            "canon_txt_entries": sum(
                1 for r in self.canon_manifest if r.startswith("canon/") and r.endswith(".txt")
            ),
        }
        self.identity_record: dict[str, Any] | None = None
        self.identity_record_record: dict[str, Any] | None = None
        if identity_record is not None:
            ipath = Path(identity_record)
            if not ipath.is_file():
                raise DrawRefused(f"the identity record {ipath} is not a file")
            ibytes = ipath.read_bytes()
            rec = identity_record_counts(ibytes.decode("utf-8"))
            if rec["clone"] != source_db:
                raise DrawRefused(
                    f"the identity record is clone {rec['clone']!r}'s, not {source_db!r}'s"
                )
            self.identity_record = rec
            self.identity_record_record = {"path": str(ipath), "sha256": sha256_bytes(ibytes)}
        DbStore.__init__(
            self,
            cfg,
            expect_db=source_db,
            statement_timeout_s=statement_timeout_s,
            derived_dir=root,
        )
        self.canon_root = root
        self.source: dict[str, Any] | None = None

    @classmethod
    def over_test_connection(
        cls,
        conn: Any,
        cfg: Any,
        *,
        canon_root: Path,
        canon_manifest: Path,
        identity_record: Path | None = None,
    ) -> KeptCopyStore:
        """TESTS ONLY (TST.01: a lane / km_test database): this class's reads over the CALLER's connection and
        transaction (the base class's ``over_connection`` form). A test database is not asked the clone NAME pattern;
        the live ``km`` still refuses."""
        from sqlalchemy import text

        db = str(conn.execute(text("SELECT current_database()")).scalar_one())
        if db == LIVE_DB:
            raise DrawRefused(str(kept_copy_problem(db)))
        store = cls.__new__(cls)
        store._setup(cfg, db, canon_root, canon_manifest, identity_record, 120)
        store._given = conn
        return store

    def _dsn(self) -> str:
        return kept_copy_dsn(os.environ.get("KM_DATABASE_URL") or "", self.expect_db)

    @contextlib.contextmanager
    def snapshot(self) -> Iterator[DbStore]:
        with super().snapshot() as snap:
            self.source = self._read_source()
            yield snap

    def _read_source(self) -> dict[str, Any]:
        """The kept copy's identity (counts and sha256 only) and THE IDENTITY DOOR, inside the snapshot: with an
        identity record, every row count it carries (:data:`IDENTITY_SQL`) and its database COMMENT must still hold
        (REVIEW-FRZ-code m2); the :data:`REPORT_SQL` counts are recorded beside them, report-only."""
        from sqlalchemy import text

        conn = self._conn
        counts = {t: int(conn.execute(text(sql)).scalar_one()) for t, sql in IDENTITY_SQL.items()}
        reported = {t: int(conn.execute(text(sql)).scalar_one()) for t, sql in REPORT_SQL.items()}
        comment = conn.execute(text(_COMMENT_SQL)).scalar_one_or_none()
        door = None
        if self.identity_record is not None:
            want = self.identity_record["counts"]
            moved = sorted(t for t in want if counts.get(t) != want[t])
            if moved:
                raise DrawRefused(
                    "the kept copy no longer holds its identity record's row counts ("
                    + ", ".join(f"{t} {counts.get(t)} against {want[t]}" for t in moved)
                    + "): it moved since it was kept"
                )
            if comment is None or str(comment) != self.identity_record["comment"]:
                raise DrawRefused(
                    "the kept copy's database comment is not its identity record's COMMENT (sha256 "
                    + (
                        "none"
                        if comment is None
                        else sha256_bytes(str(comment).encode("utf-8"))[:16]
                    )
                    + " against "
                    + sha256_bytes(str(self.identity_record["comment"]).encode("utf-8"))[:16]
                    + "): it moved since it was kept, or is another copy"
                )
            door = "SAME"
        return {
            "source_db": self.expect_db,
            "row_counts": {**counts, **reported},
            "database_comment_sha256": None
            if comment is None
            else sha256_bytes(str(comment).encode("utf-8")),
            "canon_root": str(self.canon_root),
            "canon_manifest": dict(self.canon_manifest_record),
            "identity_record": None
            if self.identity_record_record is None
            else {**self.identity_record_record, "door": door},
        }

    def identity(self) -> dict[str, Any]:
        got = super().identity()
        got["kept_copy"] = self.source
        return got

    def verify_canon(self, sha256: str, data: bytes) -> None:
        """THE CANON DOOR: the canonical text's bytes hash to the keep manifest's line for ``canon/<sha256>.txt``."""
        want = self.canon_manifest.get(f"canon/{sha256}.txt")
        if want is None:
            raise DrawRefused(
                "a document's canonical text is not listed in the keep's canon manifest"
            )
        if sha256_bytes(data) != want:
            raise DrawRefused(
                "a document's canonical text differs from the keep's canon manifest (sha256)"
            )

    def load(self, doc_id: str) -> Loaded:
        return self.verified(super().load(doc_id))

    def verified(self, got: Loaded) -> Loaded:
        """``got`` once its canonical text passed :meth:`verify_canon` (the bytes hashed are the bytes frozen:
        ``read_canon_file`` decodes the file's bytes as UTF-8, so encoding the text gives them back)."""
        if got.doc is not None and got.canon_text is not None:
            self.verify_canon(got.doc.sha256, got.canon_text.encode("utf-8"))
        return got

    def canon_check(self, shas: Mapping[str, str]) -> dict[str, int]:
        """THE FIRMING CHECK of the keep's canon (D-2059), BY HASH, for every document given (doc id -> sha256): its
        ``.txt`` (what the freeze reads) and its ``.spanmap.json`` under the canon root, listed in the keep's manifest,
        bytes hashing to the listed sha256. Counts only."""
        c: Counter[str] = Counter()
        for sha in shas.values():
            for kind, suffix in (("txt", ".txt"), ("spanmap", ".spanmap.json")):
                rel = f"canon/{sha}{suffix}"
                p = self.canon_root / rel
                want = self.canon_manifest.get(rel)
                if not p.is_file():
                    c[f"{kind}_missing"] += 1
                elif want is None:
                    c[f"{kind}_not_listed"] += 1
                elif sha256_bytes(p.read_bytes()) != want:
                    c[f"{kind}_differs"] += 1
                else:
                    c[f"{kind}_ok"] += 1
        out = {
            k: 0
            for kind in ("txt", "spanmap")
            for k in (f"{kind}_ok", f"{kind}_missing", f"{kind}_not_listed", f"{kind}_differs")
        }
        out.update(c)
        out["documents"] = len(shas)
        return dict(sorted(out.items()))
