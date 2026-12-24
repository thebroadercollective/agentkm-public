"""Byte-budgeted authoring / audit SHARDS with a canary shard first (plan §5 CARDS+PACK row 2; the s136 lesson: size
rater shards by measured bytes, canaries first, pre-flight refuse).

A unit is one passage set rendered for the author: its turn plan, its languages and its passages under opaque ids
``p1..pN`` (document families ``d1..d3``). The author never sees a chunk id or a run-time number; the assembler maps
``pK`` back to the chunk id from the seed file.

Shard files (render + prompt) are TEXT-BEARING and are written under ``local-only/`` only.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from convask.pack.draw import EVIDENCE_LANGUAGES, TEMPLATES, SeedSet

REPO = Path(__file__).resolve().parents[4]
AUTHOR_RULES = REPO / "prompts/eval/convask-authoring-v1.md"
AUDIT_RULES = REPO / "prompts/eval/convask-audit-v1.md"

#: Render bytes per shard (UTF-8, the JSONL render file) and units per shard.
SHARD_MAX_BYTES = 80_000
SHARD_MAX_UNITS = 4


class ShardBudgetError(ValueError):
    """A single unit's render exceeds the shard byte budget: refused before anything is dispatched."""


def passage_ids(seed: SeedSet) -> dict[str, str]:
    """``pK`` -> chunk id, in the seed's reading order."""
    return {f"p{i + 1}": c.chunk_id for i, c in enumerate(seed.chunks)}


def render_unit(seed: SeedSet) -> dict[str, Any]:
    fam = {d: f"d{i + 1}" for i, d in enumerate(seed.doc_ids)}
    return {
        "unit_id": seed.seed_id,
        "conversation_language": seed.conversation_language,
        "evidence_language": seed.evidence_language,
        "plan": list(seed.plan),
        "passages": [
            {
                "passage_id": f"p{i + 1}",
                "family": fam[c.doc_id],
                "title": c.title,
                "text": c.text,
            }
            for i, c in enumerate(seed.chunks)
        ],
    }


def _line(obj: Mapping[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n"


def pack(
    lines: Sequence[tuple[str, str]],
    max_bytes: int = SHARD_MAX_BYTES,
    max_units: int = SHARD_MAX_UNITS,
) -> list[list[tuple[str, str]]]:
    """Greedy in-order packing of (unit_id, jsonl line) into shards under both budgets; refuses an oversize unit."""
    shards: list[list[tuple[str, str]]] = []
    cur: list[tuple[str, str]] = []
    size = 0
    for uid, ln in lines:
        b = len(ln.encode("utf-8"))
        if b > max_bytes:
            raise ShardBudgetError(f"unit {uid} renders to {b} bytes > shard budget {max_bytes}")
        if cur and (size + b > max_bytes or len(cur) >= max_units):
            shards.append(cur)
            cur, size = [], 0
        cur.append((uid, ln))
        size += b
    if cur:
        shards.append(cur)
    return shards


#: Conversation-language classes of R-114-5/6 that are NATIVE (the question is not English): the canary carries one.
NATIVE_PCLASSES = frozenset({"P2", "P3"})


class CanaryCoverageError(ValueError):
    """No one-seed-per-language canary covers every follow-up type and a native-language conversation."""


def canary_required_types() -> frozenset[str]:
    """Every follow-up type the turn plans use (the canary must exercise each one, review r2 N3)."""
    return frozenset(t for tpl in TEMPLATES for t in tpl)


def canary_split(seeds: Sequence[SeedSet]) -> tuple[list[SeedSet], list[SeedSet]]:
    """The canary = ONE seed per evidence language present, chosen so that together they cover every follow-up type
    (:func:`canary_required_types`) and at least one native-language conversation (:data:`NATIVE_PCLASSES`), so the
    pre-paid look reaches the ``{focus_n}`` path, the not-applicable rule and the non-English user-text path (review
    r2 N3, R-136-54). Among the covering choices the earliest in draw order wins (smallest sum of per-language draw
    positions, then the position tuple). Refuses (:class:`CanaryCoverageError`) when no choice covers. The rest follow
    in draw order."""
    langs = [lg for lg in EVIDENCE_LANGUAGES if any(s.evidence_language == lg for s in seeds)]
    cands: list[list[tuple[int, SeedSet]]] = []
    for lg in langs:
        seen: set[tuple[tuple[str, ...], bool]] = set()
        row: list[tuple[int, SeedSet]] = []
        for pos, s in enumerate(x for x in seeds if x.evidence_language == lg):
            sig = (tuple(s.plan), s.pclass in NATIVE_PCLASSES)
            if (
                sig not in seen
            ):  # a later seed with the same plan and class can never beat the earlier one
                seen.add(sig)
                row.append((pos, s))
        cands.append(row)
    need = canary_required_types()
    best: tuple[tuple[int, tuple[int, ...]], list[SeedSet]] | None = None
    for combo in itertools.product(*cands):
        pick = [s for _p, s in combo]
        types = {t for s in pick for t in s.plan[1:]}
        if not need <= types or not any(s.pclass in NATIVE_PCLASSES for s in pick):
            continue
        pos = tuple(p for p, _s in combo)
        key = (sum(pos), pos)
        if best is None or key < best[0]:
            best = (key, pick)
    if best is None:
        have = {t for s in seeds for t in s.plan[1:]}
        raise CanaryCoverageError(
            f"no one-seed-per-language canary covers {sorted(need)} with a native conversation "
            f"(types missing from every seed: {sorted(need - have)}; native seeds: "
            f"{sum(1 for s in seeds if s.pclass in NATIVE_PCLASSES)})"
        )
    canary = best[1]
    ids = {s.seed_id for s in canary}
    return canary, [s for s in seeds if s.seed_id not in ids]


@dataclass(frozen=True)
class ShardFiles:
    name: str
    render: Path
    prompt: Path
    output: Path
    units: int
    bytes: int


def _require_local(path: Path) -> None:
    if "local-only" not in path.resolve().parts:
        raise ValueError(
            f"shard files are text-bearing: write them under a local-only/ directory, not {path}"
        )


def write_shards(
    lines: Sequence[tuple[str, str]],
    out_dir: Path,
    rules: str,
    prefix: str,
    max_bytes: int = SHARD_MAX_BYTES,
    max_units: int = SHARD_MAX_UNITS,
) -> list[ShardFiles]:
    """Write ``<prefix>-NN.render.jsonl`` + ``<prefix>-NN.prompt.md`` per shard; outputs are expected at
    ``<prefix>-NN.out.jsonl``. ``rules`` is the prompt template ({RENDER_PATH}, {OUTPUT_PATH}, {N_UNITS})."""
    _require_local(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files: list[ShardFiles] = []
    for i, shard in enumerate(pack(lines, max_bytes, max_units)):
        name = f"{prefix}-{i:02d}"
        render = out_dir / f"{name}.render.jsonl"
        output = out_dir / f"{name}.out.jsonl"
        prompt = out_dir / f"{name}.prompt.md"
        body = "".join(ln for _u, ln in shard)
        render.write_text(body, encoding="utf-8")
        prompt.write_text(
            rules.replace("{RENDER_PATH}", str(render))
            .replace("{OUTPUT_PATH}", str(output))
            .replace("{N_UNITS}", str(len(shard))),
            encoding="utf-8",
        )
        files.append(
            ShardFiles(name, render, prompt, output, len(shard), len(body.encode("utf-8")))
        )
    return files


def author_shards(
    seeds: Sequence[SeedSet],
    out_dir: Path,
    rules_path: Path = AUTHOR_RULES,
    max_bytes: int = SHARD_MAX_BYTES,
    max_units: int = SHARD_MAX_UNITS,
) -> dict[str, list[ShardFiles]]:
    """Canary shard(s) first (``canary-NN``), then the main shards (``author-NN``)."""
    rules = rules_path.read_text(encoding="utf-8")
    canary, rest = canary_split(seeds)

    def lines(ss: Sequence[SeedSet]) -> list[tuple[str, str]]:
        return [(s.seed_id, _line(render_unit(s))) for s in ss]

    return {
        "canary": write_shards(lines(canary), out_dir, rules, "canary", max_bytes, max_units),
        "main": write_shards(lines(rest), out_dir, rules, "author", max_bytes, max_units),
    }


def audit_unit(seed: SeedSet, authored: Mapping[str, Any]) -> dict[str, Any]:
    """One audit unit: the passages exactly as the author saw them + the authored record to keep / fix / drop."""
    u = render_unit(seed)
    u["authored"] = dict(authored)
    return u


def audit_shards(
    pairs: Sequence[tuple[SeedSet, Mapping[str, Any]]],
    out_dir: Path,
    rules_path: Path = AUDIT_RULES,
    max_bytes: int = SHARD_MAX_BYTES,
    max_units: int = SHARD_MAX_UNITS,
) -> list[ShardFiles]:
    rules = rules_path.read_text(encoding="utf-8")
    lines = [(s.seed_id, _line(audit_unit(s, a))) for s, a in pairs]
    return write_shards(lines, out_dir, rules, "audit", max_bytes, max_units)


def manifest(files: Mapping[str, Sequence[ShardFiles]] | Sequence[ShardFiles]) -> dict[str, Any]:
    """Counts-only shard manifest (names, units and bytes; no unit id, no text)."""
    groups: Mapping[str, Sequence[ShardFiles]] = (
        files if isinstance(files, Mapping) else {"shards": files}
    )
    out: dict[str, Any] = {}
    for g, fs in groups.items():
        out[g] = [{"name": f.name, "units": f.units, "bytes": f.bytes} for f in fs]
    return out
