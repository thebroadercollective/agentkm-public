"""Writes the three synthetic TRIVIAL packs (no corpus text) the P1 stub e2e tests run.

Re-run after a contract change: `PYTHONPATH=modeleval:src python modeleval/tests/packs/make_trivial.py`.
"""

from __future__ import annotations

import tomllib
import uuid
from pathlib import Path
from typing import Any, cast

from kmeval.packs import (
    AdjudicationItem,
    BlockRec,
    ChecklistItem,
    ChunkRec,
    ExtractItem,
    GenerateItem,
    KeyFact,
    PageRec,
    PairRec,
    write_pack,
)

HERE = Path(__file__).resolve().parent
NS = uuid.UUID("6f1c2a2e-7b7e-4b8a-9a50-000000000139")


def uid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


TEXTS = {
    "en": "Pump P-101 has a rated flow of 120 m3/h. The pump is not rated for seawater.",
    "ru": "Насос Н-101 имеет номинальную подачу 120 м3/ч. Насос не предназначен для морской воды.",
    "zh": "水泵P-101的额定流量为120立方米每小时。该水泵不适用于海水。",
}
COMMON = {"version": 1, "km_sha": "trivial", "budget_output_tokens": 1000, "notes": "synthetic trivial pack"}


def extract_pack() -> None:
    items = []
    for lang, text in TEXTS.items():
        cid = uid(f"x-{lang}")
        anchor = text.split("。")[0] if lang == "zh" else text.split(". ")[0]
        items.append(
            ExtractItem(
                item_id=f"x-{lang}",
                doc_id=uid(f"doc-{lang}"),
                doc_sha256=("0" * 63) + str(len(lang)),
                source_type="techdoc",
                language=lang,  # type: ignore[arg-type]
                topic="synthetic",
                canon_text=text,
                chunks=[
                    ChunkRec(
                        chunk_id=cid,
                        seq=0,
                        kind="text",
                        language=lang,
                        section="Spec",
                        text=text,
                        char_start=0,
                        char_end=len(text),
                        token_count=40,
                    )
                ],
                scored_chunk_ids=[cid],
                gold=[
                    KeyFact(
                        fact_id=f"f-{lang}-1",
                        chunk_id=cid,
                        entity="P-101",
                        attribute="rated flow",
                        value="120 m3/h",
                        anchor=anchor,
                        anchor_start=0,
                        anchor_end=len(anchor),
                    )
                ],
            )
        )
    write_pack(
        HERE / "extract-trivial", {**COMMON, "pack_id": "kmeval-extract-trivial", "suite": "extract"}, items
    )


def generate_pack() -> None:
    items = []
    for lang, text in TEXTS.items():
        b = BlockRec(
            chunk_id=uid(f"g-{lang}"),
            doc_id=uid(f"doc-{lang}"),
            text=text,
            doc_title=f"Spec {lang}",
            source_type="techdoc",
            language=lang,
            char_start=0,
            char_end=len(text),
            gold_evidence=True,
        )
        ck = ChecklistItem(
            fact_id=f"c-{lang}-1",
            text="rated flow is 120 m3/h",
            anchor_doc_sha256="0" * 64,
            anchor_start=0,
            anchor_end=10,
            anchor=text[:10],
            family="quantity",
        )
        items.append(
            GenerateItem(
                item_id=f"g-point-{lang}",
                family="point",
                language=lang,  # type: ignore[arg-type]
                question_language=lang,
                target_language=lang,
                topic="synthetic",
                question={
                    "en": "What is the rated flow of pump P-101?",
                    "ru": "Какова подача насоса Н-101?",
                    "zh": "水泵P-101的额定流量是多少？",
                }[lang],
                blocks=[b],
                checklist=[ck],
                secondary=["keywords", "translate", "router", "title"],
            )
        )
        items.append(
            GenerateItem(
                item_id=f"g-synth-{lang}",
                family="synthesis",
                language=lang,  # type: ignore[arg-type]
                question_language=lang,
                target_language=lang,
                topic="synthetic",
                question={
                    "en": "Summarise what the sources say about pump P-101.",
                    "ru": "Что источники говорят о насосе Н-101?",
                    "zh": "资料中关于水泵P-101有哪些信息？",
                }[lang],
                blocks=[b],
                pages=[
                    PageRec(
                        page_id=uid(f"p-{lang}"), kind="entity", title="P-101", markdown="P-101 is a pump."
                    )
                ],
                checklist=[ck],
                secondary=["map"],
            )
        )
    write_pack(
        HERE / "generate-trivial",
        {**COMMON, "pack_id": "kmeval-generate-trivial", "suite": "generate"},
        items,
    )


def link_side(which: str, name: str, lang: str, text: str) -> Any:
    from km.claims.adjudication.features import SideFacts
    from km.graph.link.packs import LinkSidePack

    claim = {
        "quote": text[:20],
        "attribute_surface": "rated flow",
        "value_raw": "120 m3/h",
        "filename": f"spec-{lang}.txt",
        "doc_sha256": "0" * 64,
    }
    return LinkSidePack(
        facts=SideFacts(uid(f"e-{which}-{name}"), name, "instance", "equipment", "active", 1, (name,), {}),
        description="",
        claims=(claim,),
        passages=({"name": name, "language": lang, "doc": f"spec-{lang}.txt", "text": text},),
    )


def link_of(left: str, right: str, lang: str) -> dict[str, Any]:
    """The frozen link pack of two names, as ``packbuilder.build_link`` stores one."""
    from km.graph.link.packs import LinkPack

    from kmeval.suites.adjudication import linkpack

    toml = tomllib.loads((HERE.parents[2] / "km.toml").read_text(encoding="utf-8"))
    evidence = {"found_by": ["g_trgm"], "passages_naming_both": [], "related_to_both": []}
    pack = LinkPack(
        "",
        link_side("left", left, lang, TEXTS[lang]),
        link_side("right", right, lang, TEXTS[lang]),
        extra={"code_evidence": evidence},
    )
    return {
        "pack": linkpack.freeze(pack),
        "built": linkpack.built_under(toml),
        "generators": ["g_trgm"],
        "cell": lang,
        "passages": {"left": {"chunk": 1}, "right": {"chunk": 1}},
    }


def adjudication_pack() -> None:
    items = []
    for lang, (a, b) in {
        "en": ("Pump P-101", "P-101 pump"),
        "ru": ("Насос Н-101", "Н-101"),
        "zh": ("水泵P-101", "P-101水泵"),
    }.items():
        pairs = [
            PairRec(
                item_id=uid(f"a-{lang}-{k}"),
                pair_key=uid(f"pk-{lang}-{k}"),
                link=link_of(a, b if gold == "accept" else f"{b}-X", lang),
                gold=cast(Any, gold),
                trust="synthetic",
                script_class=cast(Any, lang),
                signal=False,
                combined_claims=2,
            )
            for k, gold in enumerate(("accept", "reject"))
        ]
        items.append(AdjudicationItem(item_id=f"a-batch-{lang}", language=cast(Any, lang), pairs=pairs))
    write_pack(
        HERE / "adjudication-trivial",
        {**COMMON, "pack_id": "kmeval-adjudication-trivial", "suite": "adjudication"},
        items,
    )


if __name__ == "__main__":
    extract_pack()
    generate_pack()
    adjudication_pack()
    print("trivial packs written")
