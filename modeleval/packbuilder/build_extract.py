"""The km-extract pack build, P3 waves W-X1 / W-X2 / W-X3 (DESIGN §4.4a, §5.1; plan Rev 2 §5).

Steps (each a CLI subcommand; every text-bearing output goes under a ``local-only/`` directory):

1. ``draft``: from the frozen source bundle (``clone/chunks.jsonl``, ``docs.jsonl``,
   ``known_attributes.jsonl``, ``canon/``) and L2-corpus ``corpus-candidates.json``, select the batch items
   (:func:`packbuilder.select.select_extract_batches` with production ``_plan_batches`` and each doc's real
   KNOWN_ATTRIBUTES head), write the :class:`~kmeval.packs.ExtractItem` drafts (gold empty), and render the
   blind author shards for W-X1 (kmeval-author-opus) and W-X2 (kmeval-labeller-opus): one render file + one
   self-contained prompt file per shard, byte-budgeted with gradekit ``pack_by_bytes`` + ``preflight``.
2. ``validate --wave X1|X2|X3``: :mod:`packbuilder.validate_gold` over a wave's outputs (counts only).
3. ``reconcile``: from validated X1 + X2, render the W-X3 shards (kmeval-reconcile-fable).
4. ``finalize``: validate X3, attach gold to the drafts, write the final items + the counts-only C2 audit.

No model call, no DB, no network: the bundle is the only store-derived input (DESIGN §4.5).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kmeval.packs import ChunkRec, ExtractItem, KeyFact
from packbuilder import select
from packbuilder.validate_gold import (
    AcceptedChunk,
    UnitRef,
    occurrences,
    read_jsonl,
    validate_extract_authors,
    validate_extract_reconcile,
)

MODELEVAL_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = MODELEVAL_DIR.parent
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
KEYFACTS_RUBRIC = PROMPTS_DIR / "extract_keyfacts_v1.md"
RECONCILE_RUBRIC = PROMPTS_DIR / "extract_reconcile_v1.md"
DEFAULT_OUT = Path("/home/user/source/agentkm/modeleval/packs/local-only/L3a")
DEFAULT_BUNDLE = Path("/home/user/source/agentkm/modeleval/packs/local-only/source-bundle-83bb3a2e")
DEFAULT_CANDIDATES = REPO_DIR / "eval/reports/session-139/model-eval/lanes/L2-corpus/corpus-candidates.json"
DEFAULT_SEED = "kmeval-extract-v1"
WAVE_AGENT = {"X1": "kmeval-author-opus", "X2": "kmeval-labeller-opus", "X3": "kmeval-reconcile-fable"}
WAVE_ROLE = {
    "X1": "key-fact author A (blind)",
    "X2": "key-fact author B (blind, independent second list)",
    "X3": "key-fact reconciler",
}
PATH_ROOM = 600  # bytes reserved per prompt file for its two paths when estimating the shard's fixed bytes


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def require_local_only(p: Path) -> Path:
    if "local-only" not in Path(p).resolve().parts:
        raise ValueError(f"{p}: text-bearing outputs must live under a local-only/ directory")
    return Path(p)


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows]
    path.write_text("".join(x + "\n" for x in lines), encoding="utf-8")
    return len(lines)


# ============================================================================================ production


def production_ext(km_toml: Path = REPO_DIR / "km.toml") -> dict[str, Any]:
    """The effective production ``[extraction]`` dict (``extract._ext_cfg`` over km.toml; no DB)."""
    from km.claims.extract import _ext_cfg  # pyright: ignore[reportPrivateUsage]

    return _ext_cfg(tomllib.loads(km_toml.read_text(encoding="utf-8")))


def ext_sha(ext: Mapping[str, Any]) -> str:
    """Same digest as export_clone's ``extraction_cfg_sha256``."""
    return _sha(json.dumps(dict(ext), sort_keys=True, default=str).encode())


def production_head_len(
    known_attributes: list[dict[str, Any]],
    *,
    reference_plane: bool = False,
    known_concepts: list[str] | None = None,
) -> int:
    """``extract_chunks``' head_len: the rendered system + user head with no chunks (extract.py)."""
    from km.claims.prompt import render_extractor_call

    msgs = render_extractor_call(
        [], known_attributes=known_attributes, known_concepts=known_concepts, reference_plane=reference_plane
    )
    return sum(len(m["content"]) for m in msgs)


# ============================================================================================ sources


class SourceError(ValueError):
    pass


@dataclass
class Sources:
    root: Path
    bundle_sha: str
    docs: dict[str, dict[str, Any]]  # doc_sha256 -> candidate row merged with the bundle doc row
    chunks: list[dict[str, Any]]  # chunks of the pack-topic candidate docs only
    known_attributes: dict[str, dict[str, Any]]
    export_ext_sha: str | None
    _canon: dict[str, str] = field(default_factory=dict)

    def canon(self, sha: str) -> str:
        if sha not in self._canon:
            rel = f"canon/{sha}.txt"
            p = self.root / rel
            if _sha(p.read_bytes()) != self._files[rel]["sha256"]:
                raise SourceError(f"{rel}: sha differs from the bundle MANIFEST")
            self._canon[sha] = p.read_bytes().decode("utf-8")
        return self._canon[sha]

    @property
    def _files(self) -> dict[str, dict[str, Any]]:
        return json.loads((self.root / "MANIFEST.json").read_text(encoding="utf-8"))["files"]


def _verified_jsonl(root: Path, rel: str, files: Mapping[str, Mapping[str, Any]]) -> Iterable[dict[str, Any]]:
    p = root / rel
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while b := fh.read(1 << 22):
            h.update(b)
    if h.hexdigest() != files[rel]["sha256"]:
        raise SourceError(f"{rel}: sha differs from the bundle MANIFEST")
    with p.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def load_sources(bundle: Path, candidates: Path, *, topics: Sequence[str] = select.TOPIC_ORDER) -> Sources:
    """Read the bundle files this build needs (each sha-checked against the bundle MANIFEST) and merge the
    L2-corpus candidate rows with the bundle's production doc fields (doc_id, status, source_type,
    doc_extract_eligible). Only pack-topic candidate docs are kept."""
    bundle = Path(bundle)
    man = json.loads((bundle / "MANIFEST.json").read_text(encoding="utf-8"))
    files = man["files"]
    cand = {
        d["doc_sha256"]: d
        for d in json.loads(Path(candidates).read_text(encoding="utf-8"))["docs"]
        if d.get("candidate") and d.get("topic") in set(topics)
    }
    bdocs = {d["sha256"]: d for d in _verified_jsonl(bundle, "clone/docs.jsonl", files)}
    docs: dict[str, dict[str, Any]] = {}
    for s, c in cand.items():
        b = bdocs.get(s)
        if b is None:
            continue
        docs[s] = {
            **c,
            "doc_id": b["doc_id"],
            "status": b["status"],
            "doc_extract_eligible": b["doc_extract_eligible"],
            "source_type": b["source_type"],
            "candidate_source_type": c.get("source_type"),
        }
    chunks = [c for c in _verified_jsonl(bundle, "clone/chunks.jsonl", files) if c["doc_sha256"] in docs]
    ka = {
        k["doc_sha256"]: k
        for k in _verified_jsonl(bundle, "clone/known_attributes.jsonl", files)
        if k["doc_sha256"] in docs
    }
    meta = json.loads((bundle / "clone/export_meta.json").read_text(encoding="utf-8"))
    return Sources(bundle, man["bundle_sha256"], docs, chunks, ka, meta.get("extraction_cfg_sha256"))


# ============================================================================================ drafts


def head_len_fn(
    src: Sources, ext: Mapping[str, Any], known_concepts: list[str] | None = None
) -> Callable[[str], int]:
    cache: dict[str, int] = {}
    ref_types = tuple(ext["reference_plane_source_types"])

    def f(sha: str) -> int:
        if sha not in cache:
            ka = (src.known_attributes.get(sha) or {}).get("known_attributes") or []
            ref = src.docs[sha]["source_type"] in ref_types
            cache[sha] = production_head_len(
                ka, reference_plane=ref, known_concepts=(known_concepts if ref else None)
            )
        return cache[sha]

    return f


def build_item(
    pick: Mapping[str, Any],
    src: Sources,
    ext: Mapping[str, Any],
    *,
    known_concepts: list[str] | None = None,
) -> ExtractItem:
    """One draft item = one frozen production batch; every chunk scored; gold empty."""
    s = str(pick["doc_sha256"])
    rows = {str(c["chunk_id"]): c for c in src.chunks if c["doc_sha256"] == s}
    batch = [rows[i] for i in pick["chunk_ids"]]
    canon = src.canon(s)
    base = min(int(c["char_start"]) for c in batch)
    end = max(int(c["char_end"]) for c in batch)
    for c in batch:
        if canon[int(c["char_start"]) : int(c["char_end"])] != c["text"]:
            raise SourceError(f"chunk {c['chunk_id']}: text differs from its canon slice")
    kar = src.known_attributes.get(s)
    if kar is None or kar.get("known_attributes") is None:
        raise SourceError(f"doc {s[:12]}: no KNOWN_ATTRIBUTES block (production would not extract it)")
    d = src.docs[s]
    ref = d["source_type"] in tuple(ext["reference_plane_source_types"])
    if ref and known_concepts is None:
        raise SourceError(f"doc {s[:12]}: reference-plane doc needs a KNOWN_CONCEPTS snapshot")
    tags = [f"batch-index:{pick['batch_index']}", f"batch-size:{pick['size']}"]
    if pick.get("empty_slot"):
        tags.append("empty-slot")
    tags += [f"empty-candidate:{cid}" for cid in pick.get("empty_candidates", [])]
    return ExtractItem(
        item_id=str(pick["item_id"]),
        doc_id=str(d["doc_id"]),
        doc_sha256=s,
        source_type=str(d["source_type"]),
        reference_plane=ref,
        language=d["language"],
        topic=pick["topic"],
        canon_text=canon[base:end],
        canon_base=base,
        chunks=[
            ChunkRec(
                chunk_id=str(c["chunk_id"]),
                seq=int(c["seq"]),
                kind=c["kind"],
                language=str(c["language"]),
                section=c["section"],
                text=str(c["text"]),
                char_start=int(c["char_start"]),
                char_end=int(c["char_end"]),
                token_count=c["token_count"],
                page=c["page"],
            )
            for c in batch
        ],
        known_attributes=list(kar["known_attributes"]),
        known_concepts=list(known_concepts) if ref and known_concepts is not None else None,
        scored_chunk_ids=[str(c["chunk_id"]) for c in batch],
        tags=tags,
    )


def load_items(path: Path) -> list[ExtractItem]:
    return [
        ExtractItem.model_validate_json(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()
    ]


def write_items(path: Path, items: Sequence[ExtractItem]) -> None:
    write_jsonl(path, [i.model_dump(mode="json") for i in items])


def units_of(items: Sequence[ExtractItem]) -> dict[str, UnitRef]:
    return {
        c.chunk_id: UnitRef(c.chunk_id, c.text, it.language, c.kind)
        for it in items
        for c in it.chunks
        if c.chunk_id in set(it.scored_chunk_ids)
    }


# ============================================================================================ shards


@dataclass(frozen=True)
class Shard:
    wave: str
    shard_id: str
    agent: str
    language: str
    prompt_path: Path
    render_path: Path
    output_path: Path
    units: int
    render_bytes: int
    prompt_bytes: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "wave": self.wave,
            "shard_id": self.shard_id,
            "agent": self.agent,
            "language": self.language,
            "prompt_path": str(self.prompt_path),
            "render_path": str(self.render_path),
            "output_path": str(self.output_path),
            "units": self.units,
            "render_bytes": self.render_bytes,
            "prompt_bytes": self.prompt_bytes,
            "total_bytes": self.render_bytes + self.prompt_bytes,
        }


def prompt_text(wave: str, shard_id: str, render: Path, output: Path, n: int, rubric: str) -> str:
    agent = WAVE_AGENT[wave]
    counts = (
        "units received, records written, facts kept, empty confirmed, refusals by class"
        if wave == "X3"
        else "units received, records written, authored, empty, refusals by class"
    )
    return (
        f"# kmeval wave W-{wave}, shard {shard_id}: {WAVE_ROLE[wave]}\n\n"
        f"Agent type: `{agent}`. This file is your complete instruction set.\n\n"
        f"- RENDER file (Read it all, in parts if long): `{render}`\n"
        "- OUTPUT file (Write it: exactly one JSON object per line, one per unit, in render order): "
        f"`{output}`\n"
        f"- Units in this shard: {n}\n\n"
        "Read no other path. Write nothing else, anywhere. Hand back COUNTS ONLY "
        f"({counts}); never a unit id, a quote or a description of any text.\n\n"
        "---\n\n" + rubric
    )


def _rubric(wave: str) -> str:
    kf = KEYFACTS_RUBRIC.read_text(encoding="utf-8")
    if wave == "X3":
        return RECONCILE_RUBRIC.read_text(encoding="utf-8") + "\n" + kf
    return kf


def rubric_sha(wave: str) -> str:
    return _sha(_rubric(wave).encode("utf-8"))


GRADEKIT_SHARD_BUDGET = REPO_DIR / "eval/tools/gradekit/shard_budget.py"


def shard_budget() -> Any:
    """The CANONICAL gradekit shard-builder rule (R-136-69), loaded from its file: ``eval/tools`` is not on
    the kmeval gate's path, and a copy would drift."""
    import importlib.util

    name = "kmeval_gradekit_shard_budget"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, GRADEKIT_SHARD_BUDGET)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {GRADEKIT_SHARD_BUDGET}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def write_shards(
    wave: str,
    lines_by_language: Mapping[str, Sequence[tuple[str, str]]],
    out_root: Path,
    *,
    seed: str,
    budget: int | None = None,
) -> list[Shard]:
    """Pack each language's (unit_id, JSON line) units into byte-budgeted shards (gradekit
    ``pack_by_bytes``; the fixed bytes are the prompt file), order each shard's units by a seeded hash
    per wave, write render + prompt files, and run gradekit ``preflight`` on the written bytes (refuses
    on any problem; there are no canaries in a gold-authoring wave)."""
    sb = shard_budget()
    pack_by_bytes, preflight = sb.pack_by_bytes, sb.preflight
    budget = budget or int(sb.BYTE_BUDGET)
    out_root = require_local_only(out_root)
    rubric = _rubric(wave)
    fixed_est = len(prompt_text(wave, "X", Path(""), Path(""), 0, rubric).encode()) + PATH_ROOM
    shards: list[Shard] = []
    for lg in sorted(lines_by_language):
        units = list(lines_by_language[lg])
        if not units:
            continue
        line_of = dict(units)
        bins = pack_by_bytes(
            [(uid, len(line.encode()) + 1) for uid, line in units], budget=budget, fixed=fixed_est
        )
        for k, b in enumerate(bins, 1):
            sid = f"{wave}-{lg}-{k:02d}"
            order = sorted(b, key=lambda u: select._h(seed, wave, u))  # pyright: ignore[reportPrivateUsage]
            render = out_root / "render" / wave / f"{sid}.jsonl"
            prompt = out_root / "prompts" / wave / f"{sid}.md"
            output = out_root / "out" / wave / f"{sid}.jsonl"
            render.parent.mkdir(parents=True, exist_ok=True)
            prompt.parent.mkdir(parents=True, exist_ok=True)
            output.parent.mkdir(parents=True, exist_ok=True)
            rb = "".join(line_of[u] + "\n" for u in order).encode("utf-8")
            pb = prompt_text(wave, sid, render, output, len(order), rubric).encode("utf-8")
            problems = preflight(
                {sid: [line_of[u].encode("utf-8") for u in order]},
                lambda _x: False,
                fixed=len(pb),
                budget=budget,
                min_canaries=0,
            )
            if problems:
                raise ValueError(f"shard preflight refused: {problems}")
            render.write_bytes(rb)
            prompt.write_bytes(pb)
            shards.append(
                Shard(wave, sid, WAVE_AGENT[wave], lg, prompt, render, output, len(order), len(rb), len(pb))
            )
    return shards


def author_unit_line(c: ChunkRec) -> str:
    return json.dumps(
        {"unit_id": c.chunk_id, "language": c.language, "section": c.section, "kind": c.kind, "text": c.text},
        ensure_ascii=False,
    )


def render_author_waves(
    items: Sequence[ExtractItem], out_root: Path, *, seed: str, budget: int | None = None
) -> dict[str, list[Shard]]:
    by_lang: dict[str, list[tuple[str, str]]] = {}
    for it in items:
        scored = set(it.scored_chunk_ids)
        for c in it.chunks:
            if c.chunk_id in scored:
                by_lang.setdefault(it.language, []).append((c.chunk_id, author_unit_line(c)))
    return {w: write_shards(w, by_lang, out_root, seed=seed, budget=budget) for w in ("X1", "X2")}


def write_shard_manifest(path: Path, shards: Sequence[Shard], wave: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"wave": wave, "rubric_sha256": rubric_sha(wave), "shards": [s.as_dict() for s in shards]}
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def read_shard_manifest(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["shards"]


def read_wave_outputs(shards: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    """(records over all shards, bad JSON lines, shards with no output file)."""
    recs: list[dict[str, Any]] = []
    bad = absent = 0
    for s in shards:
        p = Path(s["output_path"])
        if not p.is_file():
            absent += 1
            continue
        r, b = read_jsonl(p)
        recs += r
        bad += b
    return recs, bad, absent


# ============================================================================================ reconcile


def _side(acc: AcceptedChunk | None, prefix: str) -> tuple[dict[str, Any], set[str]]:
    if acc is None:
        return {"missing": True}, set()
    if acc.empty:
        return {"empty": True, "empty_reason": acc.empty_reason}, set()
    facts = []
    for n, f in enumerate(acc.facts, 1):
        facts.append({"label": f"{prefix}{n}", **{k: v for k, v in f.items()}})
    return {"empty": False, "facts": facts}, {f["label"] for f in facts}


def render_reconcile(
    items: Sequence[ExtractItem],
    x1: Mapping[str, AcceptedChunk],
    x2: Mapping[str, AcceptedChunk],
    out_root: Path,
    *,
    seed: str,
    budget: int | None = None,
) -> tuple[list[Shard], dict[str, list[str]], Counter[str]]:
    """W-X3 shards: per chunk its text + both validated fact lists (labelled A1.. / B1..). A chunk neither
    author delivered is NOT rendered (it goes back to W-X1/W-X2; counted ``needs_reauthor``). Returns
    (shards, labels per unit, counts)."""
    by_lang: dict[str, list[tuple[str, str]]] = {}
    labels: dict[str, list[str]] = {}
    counts: Counter[str] = Counter()
    for it in items:
        scored = set(it.scored_chunk_ids)
        for c in it.chunks:
            if c.chunk_id not in scored:
                continue
            a, b = x1.get(c.chunk_id), x2.get(c.chunk_id)
            if a is None and b is None:
                counts["needs_reauthor"] += 1
                continue
            counts["one_side_missing"] += int(a is None or b is None)
            counts["both_empty"] += int(bool(a and a.empty and b and b.empty))
            counts["one_empty"] += int(bool(a and a.empty) != bool(b and b.empty))
            sa, la = _side(a, "A")
            sb, lb = _side(b, "B")
            labels[c.chunk_id] = sorted(la | lb)
            line = json.dumps(
                {
                    "unit_id": c.chunk_id,
                    "language": c.language,
                    "section": c.section,
                    "kind": c.kind,
                    "text": c.text,
                    "author_a": sa,
                    "author_b": sb,
                },
                ensure_ascii=False,
            )
            by_lang.setdefault(it.language, []).append((c.chunk_id, line))
            counts["rendered"] += 1
    return write_shards("X3", by_lang, out_root, seed=seed, budget=budget), labels, counts


# ============================================================================================ finalize


def finalize(
    items: Sequence[ExtractItem],
    x3: Mapping[str, AcceptedChunk],
) -> tuple[list[ExtractItem], dict[str, Any]]:
    """Attach the validated W-X3 gold to the drafts. An item is final only when EVERY scored chunk has an
    accepted X3 decision; the others are counted (``items_incomplete``) and left out. Returns (final items,
    the counts-only C2 audit: anchor uniqueness, canon cross-check, table-borne per language, the
    empty-expected share, facts per language)."""
    out: list[ExtractItem] = []
    c: Counter[str] = Counter()
    per: dict[str, Counter[str]] = {}
    for it in items:
        scored = list(it.scored_chunk_ids)
        if any(cid not in x3 for cid in scored):
            c["items_incomplete"] += 1
            c["chunks_in_incomplete_items"] += len(scored)
            continue
        chunk = {ch.chunk_id: ch for ch in it.chunks}
        gold: list[KeyFact] = []
        empty: list[str] = []
        reasons: list[str] = []
        pl = per.setdefault(it.language, Counter())
        for cid in scored:
            acc = x3[cid]
            ch = chunk[cid]
            pl["chunks"] += 1
            if acc.empty:
                empty.append(cid)
                reasons.append(f"empty-reason:{cid}:{acc.empty_reason}")
                pl["empty_expected"] += 1
                pl[f"empty_{acc.empty_reason}"] += 1
                continue
            for n, f in enumerate(acc.facts, 1):
                kf = KeyFact(
                    fact_id=f"{cid}:k{n:02d}",
                    chunk_id=cid,
                    entity=f["entity"],
                    attribute=f["attribute"],
                    value=f["value"],
                    polarity=f["polarity"],
                    scope=dict(f["scope"]),
                    anchor=f["anchor"],
                    anchor_start=int(f["anchor_start"]),
                    anchor_end=int(f["anchor_end"]),
                    table_borne=bool(f["table_borne"]),
                )
                unique = (
                    ch.text[kf.anchor_start : kf.anchor_end] == kf.anchor
                    and len(occurrences(ch.text, kf.anchor)) == 1
                )
                lo = ch.char_start - it.canon_base + kf.anchor_start
                canon_ok = it.canon_text[lo : lo + len(kf.anchor)] == kf.anchor
                c["facts"] += 1
                c["anchor_unique"] += int(unique)
                c["anchor_canon_match"] += int(canon_ok)
                pl["facts"] += 1
                pl["table_borne_facts"] += int(kf.table_borne)
                gold.append(kf)
            pl["content_chunks"] += 1
        candidates = {t.split(":", 1)[1] for t in it.tags if t.startswith("empty-candidate:")}
        c["empty_candidates"] += len(candidates)
        c["empty_candidates_confirmed"] += len(candidates & set(empty))
        c["empty_expected_not_candidate"] += len(set(empty) - candidates)
        pl["items"] += 1
        out.append(  # re-validated (ExtractItem checks every gold chunk id)
            ExtractItem.model_validate(
                {
                    **it.model_dump(),
                    "gold": [g.model_dump() for g in gold],
                    "empty_expected": empty,
                    "tags": [*it.tags, *reasons],
                }
            )
        )
    n_chunks = sum(v["chunks"] for v in per.values())
    n_empty = sum(v["empty_expected"] for v in per.values())
    audit = {
        "counts": dict(sorted(c.items())),
        "per_language": {k: dict(sorted(v.items())) for k, v in sorted(per.items())},
        "anchor_uniqueness_share": (c["anchor_unique"] / c["facts"]) if c["facts"] else None,
        "anchor_canon_match_share": (c["anchor_canon_match"] / c["facts"]) if c["facts"] else None,
        "empty_expected_share": (n_empty / n_chunks) if n_chunks else None,
        "table_borne_missing_languages": sorted(lg for lg, v in per.items() if not v["table_borne_facts"]),
        "items_final": len(out),
    }
    audit["c2_pass"] = bool(
        out
        and audit["anchor_uniqueness_share"] == 1.0
        and audit["anchor_canon_match_share"] == 1.0
        and not audit["table_borne_missing_languages"]
        and not c["items_incomplete"]
    )
    return out, audit


# ============================================================================================ CLI


def _accepted_from_wave(
    items: Sequence[ExtractItem], manifest: Path, *, reconcile_labels: Path | None = None
) -> tuple[dict[str, AcceptedChunk], dict[str, Any]]:
    shards = read_shard_manifest(manifest)
    recs, bad, absent = read_wave_outputs(shards)
    units = units_of(items)
    if reconcile_labels is not None:
        labels_raw = json.loads(reconcile_labels.read_text(encoding="utf-8"))
        rendered = {u: units[u] for u in labels_raw}
        acc, rep = validate_extract_reconcile(
            rendered, recs, {k: set(v) for k, v in labels_raw.items()}, bad_json=bad
        )
    else:
        acc, rep = validate_extract_authors(units, recs, bad_json=bad)
    rep["shards"] = len(shards)
    rep["shards_without_output"] = absent
    return acc, rep


def _selection_counts(sel: select.BatchSelection, items: Sequence[ExtractItem]) -> dict[str, Any]:
    return {
        "seed": sel.seed,
        "quotas_per_language": sel.quotas,
        "batches": len(sel.picks),
        "by_language_topic": sel.counts(),
        "batch_size_histogram": dict(sorted(Counter(str(p["size"]) for p in sel.picks).items())),
        "distinct_docs": len({p["doc_sha256"] for p in sel.picks}),
        "source_types": dict(sorted(Counter(p["source_type"] for p in sel.picks).items())),
        "shortfall": sel.shortfall,
        "reserve_batches": len(sel.reserve),
        "census": dict(sorted(sel.census.items())),
        "chunks_total": sum(len(i.scored_chunk_ids) for i in items),
        "known_attributes_per_item": sorted(len(i.known_attributes) for i in items),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.build_extract")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("draft", "validate", "reconcile", "finalize"):
        p = sub.add_parser(name)
        p.add_argument("--out", type=Path, default=DEFAULT_OUT)
        p.add_argument("--seed", default=DEFAULT_SEED)
        p.add_argument("--report", type=Path, default=None, help="counts-only JSON copy (committable)")
        if name == "draft":
            p.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
            p.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
            p.add_argument("--km-toml", type=Path, default=REPO_DIR / "km.toml")
        if name == "validate":
            p.add_argument("--wave", choices=["X1", "X2", "X3"], required=True)
    a = ap.parse_args(argv)
    out = require_local_only(a.out)
    drafts = out / "extract-drafts.jsonl"
    res: dict[str, Any]
    if a.cmd == "draft":
        ext = production_ext(a.km_toml)
        src = load_sources(a.bundle, a.candidates)
        sel = select.select_extract_batches(
            src.chunks, src.docs, seed=a.seed, ext=ext, head_len_of=head_len_fn(src, ext)
        )
        items = [build_item(p, src, ext) for p in sel.picks]
        write_items(drafts, items)
        (out / "selection.json").write_text(
            json.dumps({"picks": sel.picks, "reserve": sel.reserve}, indent=1, sort_keys=True) + "\n", "utf-8"
        )
        waves = render_author_waves(items, out, seed=a.seed)
        for w, sh in waves.items():
            write_shard_manifest(out / f"shards-{w}.json", sh, w)
        res = {
            "bundle_sha256": src.bundle_sha,
            "extraction_cfg_sha256": ext_sha(ext),
            "export_extraction_cfg_sha256": src.export_ext_sha,
            "selection": _selection_counts(sel, items),
            "shards": {
                w: [{k: v for k, v in s.as_dict().items() if k != "render_path"} for s in sh]
                for w, sh in waves.items()
            },
            "rubric_sha256": {w: rubric_sha(w) for w in ("X1", "X2", "X3")},
        }
    elif a.cmd == "validate":
        items = load_items(drafts)
        lbl = out / "x3-labels.json" if a.wave == "X3" else None
        _acc, res = _accepted_from_wave(items, out / f"shards-{a.wave}.json", reconcile_labels=lbl)
        res["wave"] = a.wave
    elif a.cmd == "reconcile":
        items = load_items(drafts)
        x1, r1 = _accepted_from_wave(items, out / "shards-X1.json")
        x2, r2 = _accepted_from_wave(items, out / "shards-X2.json")
        shards, labels, cnt = render_reconcile(items, x1, x2, out, seed=a.seed)
        write_shard_manifest(out / "shards-X3.json", shards, "X3")
        (out / "x3-labels.json").write_text(json.dumps(labels, indent=0, sort_keys=True) + "\n", "utf-8")
        res = {
            "X1": r1,
            "X2": r2,
            "render": dict(sorted(cnt.items())),
            "shards": [s.as_dict() for s in shards],
        }
    else:
        items = load_items(drafts)
        x3, r3 = _accepted_from_wave(items, out / "shards-X3.json", reconcile_labels=out / "x3-labels.json")
        final, audit = finalize(items, x3)
        write_items(out / "extract-final.jsonl", final)
        res = {"X3": r3, "c2_audit": audit}
    text = json.dumps(res, indent=1, sort_keys=True) + "\n"
    if a.report:
        a.report.parent.mkdir(parents=True, exist_ok=True)
        a.report.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
