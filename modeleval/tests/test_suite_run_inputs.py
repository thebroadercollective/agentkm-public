"""The production inputs each suite builds from a pack item carry exactly what km reads (no DB, no
services)."""

from __future__ import annotations

import uuid
from pathlib import Path

from kmeval.packs import Pack
from kmeval.suites import SUITES, run_item_for
from kmeval.suites.base import SuiteContext, jsonable

PACKS = Path(__file__).resolve().parent / "packs"


class _Cfg:
    paths = {"derived": "/srv/kmeval/km/derived", "raw": "/srv/kmeval/km/raw"}
    toml: dict = {}


def test_registry_resolves_every_suite() -> None:
    for s in SUITES:
        assert callable(run_item_for(s))


def test_extract_inputs() -> None:
    from km.claims.extract import ExtractChunk, ExtractDoc
    from km.orchestrator.core import Job, StageContext

    from kmeval.suites.extract.run import build_inputs

    item = Pack(PACKS / "extract-trivial").items[0]
    ctx = SuiteContext(cfg=_Cfg(), llm=object(), item_dir=Path("/nonexistent"), run_id="r")
    doc, canon, sctx, job = build_inputs(item, ctx)
    assert isinstance(doc, ExtractDoc) and isinstance(sctx, StageContext) and isinstance(job, Job)
    (c,) = doc.chunks
    assert isinstance(c, ExtractChunk) and c.chunk_id == uuid.UUID(item.chunks[0].chunk_id)
    assert canon[c.char_start : c.char_end] == c.text
    assert sctx.llm is ctx.llm and job.payload == {}


def test_extract_canon_base_padding_keeps_offsets() -> None:
    from kmeval.suites.extract.run import build_inputs

    item = Pack(PACKS / "extract-trivial").items[0]
    ch = item.chunks[0]
    shifted = item.model_copy(
        update={
            "canon_base": 100,
            "chunks": [ch.model_copy(update={"char_start": 100, "char_end": 100 + len(ch.text)})],
        }
    )
    ctx = SuiteContext(cfg=_Cfg(), llm=object(), item_dir=Path("/nonexistent"), run_id="r")
    doc, canon, _s, _j = build_inputs(shifted, ctx)
    assert canon[doc.chunks[0].char_start : doc.chunks[0].char_end] == ch.text


def test_generate_inputs() -> None:
    from km.retrieval.composer import CiteBlock
    from km.retrieval.types import PageRef, SynthContext

    from kmeval.suites.generate.run import build_blocks, build_synth, path_for

    pack = Pack(PACKS / "generate-trivial")
    point = pack.by_id("g-point-ru")
    synth = pack.by_id("g-synth-ru")
    blocks = build_blocks(point)
    assert [b.cite_id for b in blocks] == [1] and isinstance(blocks[0], CiteBlock)
    assert blocks[0].page is None  # text chunks never carry a page (composer.build_blocks)
    sc = build_synth(synth)
    assert isinstance(sc, SynthContext) and isinstance(sc.pages[0], PageRef) and sc.tensions == ()
    assert (path_for(point), path_for(synth)) == ("point", "synthesis")


def test_jsonable_is_deterministic() -> None:
    u = uuid.uuid4()
    assert jsonable({"s": {3, 1, 2}, "u": u, "t": (1, 2)}) == {"s": [1, 2, 3], "u": str(u), "t": [1, 2]}
