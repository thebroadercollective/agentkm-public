"""packbuilder.build_extract end to end on a SYNTHETIC source bundle: draft -> X1/X2 shards -> validate ->
X3 shards -> finalize + C2 audit. Simulated authors write records from the synthetic texts; no model call."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from kmeval.packs import ExtractItem
from packbuilder import build_extract as bx
from packbuilder import select
from packbuilder.validate_gold import read_jsonl

NAV = "Contents\nHome\nNext\nPrevious\nSee also\nReferences\nhttp://a\nhttp://b\nhttp://c\nCopyright"
WORD = {"en": ("Station", "depth"), "ru": ("Станция", "глубина"), "zh": ("测站", "水深")}
KA = [{"canonical_name": "depth", "value_type": "quantity", "unit": "m", "aliases": ["water depth"]}]


def chunk_text(lg: str, tag: str, s: int, kind: str) -> str:
    st, at = WORD[lg]
    if kind == "table":
        return f"| {st} | {at} |\n| {st} {tag}-{s} | {s}.5 m |"
    if kind == "nav":
        return NAV
    sent = f"{st} {tag}-{s} {at} {s + 1}.{len(tag)} m, year {1990 + s}. "
    return sent + (f"Filler sentence number {s} for {tag}. " * 8)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def make_bundle(root: Path, *, n_docs: int = 3, n_chunks: int = 6) -> tuple[Path, Path]:
    bundle = root / "local-only" / "bundle"
    (bundle / "clone").mkdir(parents=True)
    (bundle / "canon").mkdir()
    docs, chunks, kas, cands = [], [], [], []
    n = 0
    for lg in select.LANGUAGES:
        for t in select.TOPIC_ORDER:
            for d in range(n_docs):
                n += 1
                dsha = sha(f"{lg}{t}{d}".encode())
                doc_id = f"00000000-0000-4000-8000-{n:012d}"
                tag = f"{lg}{t[:2]}{d}"
                parts, off = [], 0
                for s in range(n_chunks):
                    kind = "table" if s == 2 else ("nav" if s == 3 else "text")
                    text = chunk_text(lg, tag, s, kind)
                    chunks.append(
                        {
                            "chunk_id": f"{n:08d}-0000-4000-8000-{s:012d}",
                            "doc_id": doc_id,
                            "doc_sha256": dsha,
                            "seq": s,
                            "kind": "table" if kind == "table" else "text",
                            "section": f"S{s}",
                            "language": lg,
                            "text": text,
                            "char_start": off,
                            "char_end": off + len(text),
                            "token_count": 25 if kind == "nav" else 120,
                            "page": 1,
                            "kind_eligible": True,
                            "quoted": False,
                            "extract_eligible": True,
                            "retrievable": True,
                            "graphic_dropped": False,
                            "code_share": 0.0,
                            "production_extract_eligible": True,
                        }
                    )
                    parts.append(text)
                    off += len(text) + 2
                canon = "\n\n".join(parts).encode("utf-8")
                (bundle / "canon" / f"{dsha}.txt").write_bytes(canon)
                docs.append(
                    {
                        "sha256": dsha,
                        "doc_id": doc_id,
                        "language": lg,
                        "status": "active",
                        "doc_extract_eligible": True,
                        "source_type": "html",
                        "canon_sha256": sha(canon),
                    }
                )
                kas.append(
                    {
                        "doc_id": doc_id,
                        "doc_sha256": dsha,
                        "language": lg,
                        "known_attributes": KA,
                        "known_attributes_meta": {},
                        "reason": None,
                    }
                )
                cands.append(
                    {
                        "doc_sha256": dsha,
                        "language": lg,
                        "topic": t,
                        "candidate": True,
                        "group": None,
                        "source_type": "html",
                        "flags": {"ocr_pages": []},
                        "exclusion_reasons": [],
                    }
                )
    for name, rows in (("docs", docs), ("chunks", chunks), ("known_attributes", kas)):
        (bundle / "clone" / f"{name}.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
    (bundle / "clone" / "export_meta.json").write_text(json.dumps({"extraction_cfg_sha256": "x"}), "utf-8")
    files = {
        p.relative_to(bundle).as_posix(): {"sha256": sha(p.read_bytes()), "bytes": p.stat().st_size}
        for p in sorted(bundle.rglob("*"))
        if p.is_file()
    }
    (bundle / "MANIFEST.json").write_text(json.dumps({"bundle_sha256": "synthetic", "files": files}), "utf-8")
    cpath = root / "candidates.json"
    cpath.write_text(json.dumps({"docs": cands}), encoding="utf-8")
    return bundle, cpath


def author(unit: dict[str, Any], variant: str) -> dict[str, Any]:
    """A simulated author: the first sentence's depth fact (+ the year fact for variant B); tables give a
    table-borne fact; navigation is empty."""
    text = unit["text"]
    if text.startswith("Contents"):
        return {"unit_id": unit["unit_id"], "empty": True, "empty_reason": "navigation", "facts": []}
    first = text.split(". ")[0] if unit["kind"] == "text" else text.splitlines()[1]
    words = first.split()
    value = f"{words[3]} m" if unit["kind"] == "text" else words[-3] + " m"
    facts = [
        {
            "entity": " ".join(words[1:3]) if unit["kind"] == "table" else " ".join(words[:2]),
            "attribute": "depth",
            "value": value,
            "polarity": "affirms",
            "scope": {},
            "anchor": first,
            "anchor_start": 0,
            "anchor_end": 1,  # wrong on purpose: the validator repairs a unique anchor
            "table_borne": unit["kind"] == "table",
        }
    ]
    if variant == "B" and unit["kind"] == "text":
        yr = first.split("year ")[1]
        facts.append({**facts[0], "attribute": "year", "value": yr, "anchor": f"year {yr}"})
    return {"unit_id": unit["unit_id"], "empty": False, "facts": facts}


def run_authors(manifest: Path, variant: str) -> None:
    for s in json.loads(manifest.read_text("utf-8"))["shards"]:
        units, _ = read_jsonl(Path(s["render_path"]))
        Path(s["output_path"]).write_text(
            "".join(json.dumps(author(u, variant), ensure_ascii=False) + "\n" for u in units), "utf-8"
        )


def reconcile(unit: dict[str, Any]) -> dict[str, Any]:
    a, b = unit["author_a"], unit["author_b"]
    if a.get("empty") and b.get("empty"):
        return {
            "unit_id": unit["unit_id"],
            "empty": True,
            "empty_reason": "navigation",
            "facts": [],
            "rejected": [],
        }
    out, rej = [], []
    bf = {(f["attribute"], f["value"]): f for f in b.get("facts", [])}
    for f in a.get("facts", []):
        g = bf.pop((f["attribute"], f["value"]), None)
        src = [f["label"]] + ([g["label"]] if g else [])
        keep = {k: v for k, v in f.items() if k != "label"}
        out.append({**keep, "sources": src, "basis": "both" if g else "a_only"})
    for g in bf.values():
        rej.append({"source": g["label"], "reason": "not_salient"})
    return {"unit_id": unit["unit_id"], "empty": False, "facts": out, "rejected": rej}


@pytest.fixture
def built(tmp_path: Path) -> dict[str, Any]:
    bundle, cands = make_bundle(tmp_path)
    out = tmp_path / "local-only" / "L3a"
    report = tmp_path / "report" / "draft.json"
    rc = bx.main(
        [
            "draft",
            "--bundle",
            str(bundle),
            "--candidates",
            str(cands),
            "--out",
            str(out),
            "--report",
            str(report),
        ]
    )
    assert rc == 0
    return {"out": out, "bundle": bundle, "cands": cands, "draft": json.loads(report.read_text("utf-8"))}


def test_draft_items_are_production_shaped(built: dict[str, Any]) -> None:
    items = bx.load_items(built["out"] / "extract-drafts.jsonl")
    sel = built["draft"]["selection"]
    assert sel["batches"] == 18 == len(items) and sel["chunks_total"] == 72
    assert sel["batch_size_histogram"] == {"4": 18}
    for lg in select.LANGUAGES:
        assert sel["by_language_topic"][lg]["chunks"] == 24
    for it in items:
        assert it.scored_chunk_ids == [c.chunk_id for c in it.chunks]
        assert it.known_attributes == KA and it.known_concepts is None and not it.reference_plane
        assert not it.gold
        for c in it.chunks:
            lo = c.char_start - it.canon_base
            assert it.canon_text[lo : lo + len(c.text)] == c.text
    # each language has its empty-slot and table batch
    for lg in select.LANGUAGES:
        mine = [i for i in items if i.language == lg]
        assert sum("empty-slot" in i.tags for i in mine) == 1
        assert any(c.kind == "table" for i in mine for c in i.chunks)


def test_head_len_is_production_render() -> None:
    from km.claims.prompt import render_extractor_call

    msgs = render_extractor_call([], known_attributes=KA, known_concepts=None, reference_plane=False)
    assert bx.production_head_len(KA) == sum(len(m["content"]) for m in msgs) > 0
    assert bx.production_head_len(KA, reference_plane=True, known_concepts=[]) > bx.production_head_len(KA)


def test_author_shards_blind_identical_units_and_budget(built: dict[str, Any]) -> None:
    out = built["out"]
    m1 = json.loads((out / "shards-X1.json").read_text("utf-8"))
    m2 = json.loads((out / "shards-X2.json").read_text("utf-8"))
    assert m1["rubric_sha256"] == m2["rubric_sha256"]
    assert {s["agent"] for s in m1["shards"]} == {"kmeval-author-opus"}
    assert {s["agent"] for s in m2["shards"]} == {"kmeval-labeller-opus"}
    for m in (m1, m2):
        units: set[str] = set()
        for s in m["shards"]:
            assert s["total_bytes"] <= 580_000
            prompt = Path(s["prompt_path"]).read_text("utf-8")
            assert s["render_path"] in prompt and s["output_path"] in prompt
            assert "/out/" + m["wave"] + "/" in s["output_path"]
            assert "## 2. What a KEY FACT is" in prompt
            recs, bad = read_jsonl(Path(s["render_path"]))
            assert bad == 0 and len(recs) == s["units"]
            assert all(set(r) == {"unit_id", "language", "section", "kind", "text"} for r in recs)
            assert {r["language"] for r in recs} == {s["language"]}
            units |= {r["unit_id"] for r in recs}
        assert len(units) == 72
    # the committed counts copy names no render path
    assert all("render_path" not in s for s in built["draft"]["shards"]["X1"])


def test_small_budget_splits_shards_and_preflight_holds(tmp_path: Path) -> None:
    bundle, cands = make_bundle(tmp_path)
    src = bx.load_sources(bundle, cands)
    ext = bx.production_ext()
    sel = select.select_extract_batches(
        src.chunks, src.docs, seed="s", ext=ext, head_len_of=bx.head_len_fn(src, ext)
    )
    items = [bx.build_item(p, src, ext) for p in sel.picks]
    rubric = len(bx.prompt_text("X1", "X", Path(""), Path(""), 0, bx._rubric("X1")).encode())  # pyright: ignore[reportPrivateUsage]
    waves = bx.render_author_waves(items, tmp_path / "local-only" / "o", seed="s", budget=rubric + 8_000)
    assert len(waves["X1"]) > 3
    for s in waves["X1"]:
        assert s.render_bytes + s.prompt_bytes <= rubric + 8_000
    with pytest.raises(ValueError, match="cannot be graded"):
        bx.render_author_waves(items, tmp_path / "local-only" / "p", seed="s", budget=rubric + 900)


def test_full_flow_validate_reconcile_finalize(built: dict[str, Any], tmp_path: Path) -> None:
    out = built["out"]
    run_authors(out / "shards-X1.json", "A")
    run_authors(out / "shards-X2.json", "B")
    rep = tmp_path / "report"
    assert bx.main(["validate", "--wave", "X1", "--out", str(out), "--report", str(rep / "x1.json")]) == 0
    v1 = json.loads((rep / "x1.json").read_text("utf-8"))
    assert v1["counts"]["units_accepted"] == 72 and v1["counts"]["fact_offsets_repaired"] == 54
    assert v1["counts"]["empty_navigation"] == 18 and v1["counts"]["table_borne_facts"] == 18
    assert bx.main(["reconcile", "--out", str(out), "--report", str(rep / "x3r.json")]) == 0
    r = json.loads((rep / "x3r.json").read_text("utf-8"))
    assert r["render"]["rendered"] == 72 and r["render"]["both_empty"] == 18
    m3 = json.loads((out / "shards-X3.json").read_text("utf-8"))
    assert {s["agent"] for s in m3["shards"]} == {"kmeval-reconcile-fable"}
    for s in m3["shards"]:
        assert "Appendix: the key-fact authoring rubric" in Path(s["prompt_path"]).read_text("utf-8")
        units, _ = read_jsonl(Path(s["render_path"]))
        Path(s["output_path"]).write_text(
            "".join(json.dumps(reconcile(u), ensure_ascii=False) + "\n" for u in units), "utf-8"
        )
    assert bx.main(["finalize", "--out", str(out), "--report", str(rep / "fin.json")]) == 0
    fin = json.loads((rep / "fin.json").read_text("utf-8"))
    audit = fin["c2_audit"]
    assert audit["c2_pass"] and audit["items_final"] == 18
    assert audit["anchor_uniqueness_share"] == 1.0 and audit["anchor_canon_match_share"] == 1.0
    assert audit["empty_expected_share"] == 18 / 72 and not audit["table_borne_missing_languages"]
    assert fin["X3"]["counts"]["labels_unaccounted"] == 0
    assert fin["X3"]["counts"]["rejected_not_salient"] == 36  # B's year facts on text chunks
    final = bx.load_items(out / "extract-final.jsonl")
    assert len(final) == 18 and all(isinstance(i, ExtractItem) for i in final)
    for it in final:
        texts = {c.chunk_id: c.text for c in it.chunks}
        assert len(it.empty_expected) == 1
        assert f"empty-reason:{it.empty_expected[0]}:navigation" in it.tags
        for g in it.gold:
            assert texts[g.chunk_id][g.anchor_start : g.anchor_end] == g.anchor
    # no report written by the flow carries chunk text
    for p in rep.glob("*.json"):
        blob = p.read_text("utf-8")
        assert "Filler sentence" not in blob and "Станция" not in blob and "测站" not in blob


def test_finalize_leaves_out_incomplete_items(built: dict[str, Any]) -> None:
    items = bx.load_items(built["out"] / "extract-drafts.jsonl")
    final, audit = bx.finalize(items, {})
    assert not final and audit["counts"]["items_incomplete"] == 18 and not audit["c2_pass"]


def test_reconcile_skips_units_neither_author_delivered(built: dict[str, Any]) -> None:
    out = built["out"]
    items = bx.load_items(out / "extract-drafts.jsonl")
    shards, labels, cnt = bx.render_reconcile(items, {}, {}, out, seed="s")
    assert not shards and not labels and cnt["needs_reauthor"] == 72


def test_sources_refuse_tampering_and_non_local_output(tmp_path: Path) -> None:
    bundle, cands = make_bundle(tmp_path)
    with (bundle / "clone" / "chunks.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("\n")
    with pytest.raises(bx.SourceError, match="chunks.jsonl"):
        bx.load_sources(bundle, cands)
    with pytest.raises(ValueError, match="local-only"):
        bx.require_local_only(tmp_path / "public")


def test_canon_tamper_detected(tmp_path: Path) -> None:
    bundle, cands = make_bundle(tmp_path)
    src = bx.load_sources(bundle, cands)
    s = next(iter(src.docs))
    p = bundle / "canon" / f"{s}.txt"
    p.write_bytes(p.read_bytes() + b"x")
    with pytest.raises(bx.SourceError, match="canon"):
        src.canon(s)


def test_reference_plane_doc_needs_concepts(tmp_path: Path) -> None:
    bundle, cands = make_bundle(tmp_path)
    src = bx.load_sources(bundle, cands)
    ext = bx.production_ext()
    for d in src.docs.values():
        d["source_type"] = "paper"
    assert not select.select_extract_batches(src.chunks, src.docs, seed="s", ext=ext).picks
    sel = select.select_extract_batches(src.chunks, src.docs, seed="s", ext=ext, allow_reference_plane=True)
    with pytest.raises(bx.SourceError, match="KNOWN_CONCEPTS"):
        bx.build_item(sel.picks[0], src, ext)
    it = bx.build_item(sel.picks[0], src, ext, known_concepts=["Reservoir"])
    assert it.reference_plane and it.known_concepts == ["Reservoir"]
