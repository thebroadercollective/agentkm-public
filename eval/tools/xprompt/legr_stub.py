"""Leg R's STUB client and SYNTHETIC store (TASKPLAN-XB2 r2 XB2-B, m4): zero model calls, zero store reads.

THE STUB (:class:`LegrStub`, adapted from ``DryStub`` of /home/user/km-runs/s146/xb1/tools/s0_smoke.py on top of the
GUARDED ``xprompt.stub`` and ``unit_extract_replay``, calling their pure ``answer`` functions on the request their own
clients would build, as ``xprompt.sidefile.GoldenStub`` does): the variant's schemas -> ``xprompt.stub.answer``,
today's schemas -> ``unit_extract_replay.answer``, anything else (the support judge) -> ``{}``. Arm T is
answered by a pure function of the request, so two T runs are EQUAL (the stub pair is a ZERO floor, K-9: it serves
absolute bars only). Every answer names ``endpoint`` as its placed engine (so the placement door runs as on the live
path) and reports a usage block. MODES (``legr run --dry-run MODE``):

* ``clean``    the known-good: no planted fault (``xprompt.stub`` with plant off).
* ``faults``   the lane stub's planted fault classes AND every multi-chunk variant claims request ends by length from
               the first call: arm X trips RS5 in the canary block -> CONTENT STOP, rc 3.
* ``late``     a clean canary, then degraded variant answers (both call classes): every second unit loses its facts and
               the kept ones point at an unlisted id; the relations of every second chunk of a request get an unlisted
               end, the others a quote that is not in the text (XB2-E's KB8: H1 by M7).
* ``late-rel`` a clean canary, then the RELATION STEP's variant answers alone degrade: every relation listed
               :data:`LATE_REL_COPIES` times with an unlisted end.
* ``kinds``    every variant entry named with no type, from the first call.
* ``runaway``  a clean canary, then every multi-chunk variant request of :data:`RUNAWAY_LANGUAGE` ends by length;
               halves and singles recover (XB2-E's KB9: H2 by M10).

The driver sets ``degraded`` after a clean canary block (``late``, ``late-rel``, ``runaway``). A per-document view
(:meth:`LegrStub.bind`) carries the language: context variables do not reach production's fan-out threads.

THE SYNTHETIC STORE (:class:`FakeStore`, :func:`synthetic_store`): documents made of the lane's SYNTHETIC document
(tests/unit/claims/fixtures/unit_extract/synthetic_item.json; its text is synthetic), each with its own doc and chunk
ids, its chunks relabelled to the document's language and repeated to the draw block's ``chunks_min``, so the REAL
``legr_dataset.freeze`` writes a real manifest from it (``python -m xprompt.legr_stub manifest``). Per language: more
candidates than the draw takes, one document in a synthetic S0 manifest, one in a synthetic closed list and one under
the chunk bounds, so every funnel step and both exclusion sources are exercised. A document's STORED rows are arm T's
stub answers through production's prepare half (the shape of a real ``chunk_extractions`` payload).

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m xprompt.legr_stub manifest --out DIR [--rules RULES]
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import dataclasses
import hashlib
import json
import sys
import threading
import uuid
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from xprompt import legr_draw as LD

REPO = Path(__file__).resolve().parents[3]
SYNTHETIC_ITEM = (
    REPO / "tests" / "unit" / "claims" / "fixtures" / "unit_extract" / "synthetic_item.json"
)
DEFAULT_RULES = Path(__file__).resolve().parent / "rules" / "xp-rules.json"
MODES = ("clean", "faults", "late", "late-rel", "kinds", "runaway")
#: the 'late-rel' known-bad (a stub mode, not a bound): each relation-step relation is listed this many times
LATE_REL_COPIES = 5
#: the 'runaway' known-bad (stub, not a bound): after a clean canary, every multi-chunk variant request of this language
#: ends by length
RUNAWAY_LANGUAGE = "en"
#: the truncated body a stub length cut returns (the lane stub's own)
CUT_BODY = '{"chunks": {"'
_NS = uuid.uuid5(uuid.NAMESPACE_URL, "agentkm:xprompt:legr-synthetic")


# ================================================================================================ the stub client
class LegrStub:
    """See the module docstring."""

    def __init__(self, mode: str = "clean", endpoint: str | None = None) -> None:
        if mode not in MODES:
            raise ValueError(f"stub mode {mode!r} not in {MODES}")
        self.plant = mode == "faults"
        self.mode = mode
        self.endpoint = endpoint
        self.degraded = mode == "kinds"
        self.last_endpoint: str | None = endpoint
        self.last_usage: dict[str, Any] | None = None

    def bind(self, language: str) -> _DocStub:
        return _DocStub(self, language)

    def _degrade(self, text: str) -> str:
        got = json.loads(text)
        for c_n, ch in enumerate(got.get("chunks", {}).values()):
            if self.mode == "late-rel":
                ch["relations"] = [
                    {**r, "obj": "e98"}
                    for r in ch.get("relations") or []
                    for _ in range(LATE_REL_COPIES)
                ]
                continue
            if self.mode == "kinds":
                for e in ch.get("entities") or []:
                    e["kind"], e["type"] = "named", None
                continue
            for r in ch.get("relations") or []:
                if c_n % 2 == 0:
                    r["obj"] = "e98"
                else:
                    r["quote"] = "~not in the text~"
            units = sorted(k for k in ch if k.startswith("u"))
            for n, k in enumerate(units):
                claims = ch[k].get("claims") or []
                if n % 2 == 1:
                    ch[k] = {"verdict": "none", "claims": []}
                elif claims:
                    claims[0]["subject"] = "e99"
                    ch[k]["claims"] = claims[:1]
        return json.dumps(got, ensure_ascii=False)

    def generate_verbose(
        self, messages: list[dict], **kw: Any
    ) -> tuple[str, str | None, str | None]:
        return self.answer(messages, kw, None)

    @staticmethod
    def request(messages: list[dict], kw: Mapping[str, Any]) -> dict[str, Any]:
        """The request as the lane stubs' ``generate_verbose`` builds it (a JSON round trip), so their pure
        ``answer`` functions answer it byte for byte as they would through their own clients."""
        req = {
            "messages": messages,
            "model": kw.get("model"),
            "max_tokens": kw.get("max_tokens"),
            "temperature": kw.get("temperature"),
            "extra_body": kw.get("extra_body"),
            "read_timeout_s": kw.get("read_timeout_s"),
            "max_retry_tokens": kw.get("max_retry_tokens"),
        }
        return json.loads(json.dumps(req, ensure_ascii=False))

    def answer(
        self, messages: list[dict], kw: dict[str, Any], doc: _DocStub | None
    ) -> tuple[str, str | None, str | None]:
        import unit_extract_replay as uer

        from xprompt import stub as xstub

        name = (
            ((kw.get("extra_body") or {}).get("response_format") or {}).get("json_schema") or {}
        ).get("name")
        req = self.request(messages, kw)
        if not str(name).startswith("km_xp1"):
            text, finish, stop = uer.answer(req)
            return self._usage(doc, text), finish, stop
        text, finish, stop = xstub.answer(req, self.plant)
        user = next((m["content"] for m in messages if m.get("role") == "user"), "")
        multi = len(uer._CHUNK_BLOCK.findall(user)) > 1
        if finish == "stop" and multi:
            if self.mode == "faults" and name == "km_xp1_unit_extract":
                return self._usage(doc, CUT_BODY), "length", None
            if (
                self.mode == "runaway"
                and self.degraded
                and doc is not None
                and doc.language == RUNAWAY_LANGUAGE
            ):
                return self._usage(doc, CUT_BODY), "length", None
        if self.mode == "late-rel" and name != "km_xp1_relstep":
            return self._usage(doc, text), finish, stop
        if self.mode in ("late", "late-rel", "kinds") and self.degraded and finish == "stop":
            text = self._degrade(text)
        return self._usage(doc, text), finish, stop

    def _usage(self, doc: _DocStub | None, text: str) -> str:
        usage = {"prompt_tokens": 100, "completion_tokens": max(1, len(text) // 4)}
        holder: Any = doc if doc is not None else self
        holder.last_usage = usage
        holder.last_endpoint = self.endpoint
        return text


class _DocStub:
    """One document's view of a :class:`LegrStub`: its language; answers through the shared stubs, reading the
    parent's mode and ``degraded`` live."""

    def __init__(self, parent: LegrStub, language: str) -> None:
        self._parent, self.language = parent, language
        self._lock = threading.Lock()
        self.last_endpoint: str | None = parent.endpoint
        self.last_usage: dict[str, Any] | None = None

    def generate_verbose(
        self, messages: list[dict], **kw: Any
    ) -> tuple[str, str | None, str | None]:
        return self._parent.answer(messages, kw, self)


# ================================================================================================ the synthetic store
def _item() -> Any:
    from unit_extract_replay import _load_item

    return _load_item(str(SYNTHETIC_ITEM))


def synthetic_doc(
    language: str, index: int, n_chunks: int, source_type: str, *, tag: str = "doc"
) -> tuple[Any, str]:
    """(ExtractDoc, canonical text) of one synthetic document: the synthetic item's chunks repeated to ``n_chunks``,
    every chunk relabelled ``language``, the item's fault triggers neutralised (the 'faults' mode cuts by itself)."""
    from km.claims.extract import ExtractChunk, ExtractDoc

    item = _item()
    swap = lambda s: s.replace("TRUNCATE-ME", "TRUNCATE-OK").replace("RELFAIL", "RELPASS")  # noqa: E731
    base_text = " " * item.canon_base + swap(item.canon_text)
    src = sorted(item.chunks, key=lambda c: c.seq)
    copies = -(-n_chunks // len(src))
    canon = base_text * copies
    doc_id = uuid.uuid5(_NS, f"{tag}:{language}:{index}")
    chunks = []
    for k in range(n_chunks):
        c = src[k % len(src)]
        shift = (k // len(src)) * len(base_text)
        chunks.append(
            ExtractChunk(
                chunk_id=uuid.uuid5(doc_id, f"chunk:{k}"),
                seq=k,
                kind=c.kind,
                language=language,
                section=c.section,
                text=swap(c.text),
                char_start=c.char_start + shift,
                char_end=c.char_end + shift,
                token_count=c.token_count,
                page=c.page,
            )
        )
    doc = ExtractDoc(
        doc_id=doc_id,
        sha256=hashlib.sha256(canon.encode("utf-8")).hexdigest(),
        source_type=source_type,
        reference_plane=False,
        chunks=chunks,
        known_attributes=[dict(a) for a in item.known_attributes],
        known_concepts=None,
        known_attributes_meta={
            "selector": "legr-synthetic",
            "n_selected": len(item.known_attributes),
        },
    )
    return doc, canon


def stored_rows(doc: Any, canon: str, cfg: Any) -> list[dict[str, Any]]:
    """Arm T's stub answers through production's prepare half, shaped as ``km.chunk_extractions`` rows."""
    from passrecall.capture import _jsonable

    from km.claims.extract import prepare_extract
    from km.orchestrator.core import Job, StageContext

    nowhere = Path("/nonexistent/legr-stub")
    ctx = StageContext(
        config=cfg,
        llm=LegrStub("clean", "km-extract-1").bind("en"),
        derived_dir=nowhere,
        raw_dir=nowhere,
        heartbeat=lambda: None,
    )
    job = Job(job_id=0, stage="extract", doc_id=doc.doc_id, payload={}, attempts=1, priority=5)
    prep = prepare_extract(doc, canon, ctx, job)
    return [
        {
            "chunk_id": str(cid),
            "extractor_version": p.get("extractor_version"),
            "payload": _jsonable(p),
            "group_meta": None,
            "extracted_at": None,
        }
        for cid, p in sorted(prep.payloads.items(), key=lambda kv: str(kv[0]))
    ]


class FakeStore:
    """A store snapshot over synthetic documents (the freeze's seam; no database)."""

    expect_db = "km"

    def __init__(self, docs: list[tuple[LD.DocRow, Any, str]], cfg: Any) -> None:
        self._docs = {row.doc_id: (row, doc, canon) for row, doc, canon in docs}
        self._cfg = cfg
        self.degradations = LD.DegradationCounter()
        self.loads: list[str] = []

    @contextlib.contextmanager
    def snapshot(self) -> Iterator[FakeStore]:
        yield self

    def identity(self) -> dict[str, Any]:
        return {
            "current_database": "km",
            "migration_head": "synthetic",
            "migrations_applied": 0,
            "transaction_isolation": "repeatable read",
            "transaction_read_only": "on",
            "statement_timeout_s": 0,
        }

    def candidate_rows(self, languages: list[str]) -> list[LD.DocRow]:
        return [row for row, _d, _c in self._docs.values() if row.language in languages]

    def load(self, doc_id: str) -> LD.Loaded:
        self.loads.append(doc_id)
        _row, doc, canon = self._docs[doc_id]
        return LD.Loaded(
            doc=doc,
            canon_text=canon,
            canon_path=f"synthetic:{doc_id}",
            stored=stored_rows(doc, canon, self._cfg),
        )


def synthetic_store(
    rules: Mapping[str, Any],
    cfg: Any,
    extra_per_language: int = 2,
    one_type: Sequence[str] = (),
) -> tuple[FakeStore, list[str], list[str]]:
    """(store, S0 doc ids, closed-list doc ids). Per language: its ``documents_per_language`` (CN-10: an int or
    {language: int}) + ``extra_per_language`` candidates at ``chunks_min`` chunks over eight source types (so a
    source-type cap of 3 or more never binds below 24 candidates), one candidate in the S0 set, one in the closed list,
    one document under the chunk bounds. A language in ``one_type`` gets every candidate as "techdoc" but every fifth
    (from the second) as "paper", so a cap of 4 leaves it short and the draw's FILL (DESIGN-S6B B1) completes it."""
    block = LD.draw_block(rules)
    d = block["legr_draw"]
    n_min = int(d["chunks_min"])
    want = LD.documents_per_language(block)
    types = ("techdoc", "paper", "standard", "report", "manual", "spec", "note", "slides")
    docs: list[tuple[LD.DocRow, Any, str]] = []
    s0_ids: list[str] = []
    closed_ids: list[str] = []
    for lang in block["languages.all"]:
        n_cand = want[lang] + extra_per_language
        if lang in one_type:
            specs = [(i, n_min, "paper" if i % 5 == 1 else "techdoc", "doc") for i in range(n_cand)]
        else:
            specs = [(i, n_min, types[i % len(types)], "doc") for i in range(n_cand)]
        specs += [
            (0, n_min, "techdoc", "s0"),
            (0, n_min, "techdoc", "closed"),
            (0, max(1, n_min - 1), "techdoc", "short"),
        ]
        for i, n, st, tag in specs:
            doc, canon = synthetic_doc(lang, i, n, st, tag=tag)
            row = LD.DocRow(
                doc_id=str(doc.doc_id),
                language=lang,
                source_type=st,
                status="active",
                claim_eligible=True,
                chunk_languages={lang: n},
            )
            docs.append((row, doc, canon))
            if tag == "s0":
                s0_ids.append(str(doc.doc_id))
            elif tag == "closed":
                closed_ids.append(str(doc.doc_id))
    return FakeStore(docs, cfg), s0_ids, closed_ids


def synthetic_rules(
    rules: Mapping[str, Any], s0_manifest: Path, closed_list: str | None = None
) -> dict[str, Any]:
    """The rules data with the draw block's S0 count door re-pointed at a synthetic S0 manifest and, when given, its
    controller closed list at a synthetic one (every other value unchanged)."""
    out = copy.deepcopy(dict(rules))
    if closed_list is not None:
        top, key = LD.CLOSED_LIST_RULING
        out.setdefault(top, {})[key] = closed_list
    data = s0_manifest.read_bytes()
    rows = json.loads(data.decode("utf-8"))
    out["legr_draw"]["s0_manifest_sha256"] = LD.sha256_bytes(data)
    out["legr_draw"]["s0_manifest_rows"] = len(rows)
    out["legr_draw"]["s0_manifest_distinct_doc_ids"] = len({r["doc_id"] for r in rows})
    return out


def stub_config(deployed_toml: Path | None = None) -> Any:
    """The deployed config with the claim capture off and no database (a stub run writes nowhere under /srv)."""
    from km.common.config import load_config

    cfg = load_config(toml_path=deployed_toml) if deployed_toml else load_config()
    toml = copy.deepcopy(cfg.toml)
    toml.setdefault("extraction", {})["claim_capture"] = False
    return dataclasses.replace(cfg, toml=toml, database_url=None)


def build_synthetic_manifest(
    out_dir: Path,
    rules_path: Path = DEFAULT_RULES,
    deployed_toml: Path | None = None,
    one_type: Sequence[str] = (),
) -> dict[str, Any]:
    """Write a REAL Leg R manifest (``legr_dataset.freeze`` on :class:`FakeStore`) under ``out_dir``: the synthetic
    S0 manifest, closed list and rules file beside it (``out_dir/inputs/``). Returns the freeze's summary + paths."""
    from xprompt import legr_dataset as LS

    out_dir = Path(out_dir).resolve()
    inputs = out_dir / "inputs"
    inputs.mkdir(parents=True, exist_ok=False)
    rules = json.loads(Path(rules_path).read_bytes().decode("utf-8"))
    cfg = stub_config(deployed_toml)
    store, s0_ids, closed_ids = synthetic_store(rules, cfg, one_type=one_type)
    s0_path = inputs / "s0-manifest.json"
    s0_path.write_text(
        json.dumps([{"n": i, "doc_id": d} for i, d in enumerate(s0_ids)], indent=1),
        encoding="utf-8",
    )
    closed_path = inputs / "closed-list.txt"
    closed_path.write_text(
        "# synthetic closed list\n" + "".join(f"{d}\n" for d in closed_ids), encoding="utf-8"
    )
    rules_out = inputs / "rules.json"
    rules_out.write_text(
        json.dumps(synthetic_rules(rules, s0_path, str(closed_path)), indent=1, ensure_ascii=False),
        encoding="utf-8",
    )
    got = LS.freeze(
        rules_path=rules_out,
        out_dir=out_dir / "legr",
        closed_list_arg=str(closed_path),
        s0_manifest=s0_path,
        cfg=cfg,
        store=store,
        deployed_toml=deployed_toml,
    )
    return {
        **got,
        "rules": str(rules_out),
        "s0_manifest": str(s0_path),
        "closed_list": str(closed_path),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xprompt.legr_stub")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser(
        "manifest",
        help="write a synthetic Leg R manifest through the real freeze (no DB, no model)",
    )
    m.add_argument("--out", required=True)
    m.add_argument("--rules", default=str(DEFAULT_RULES))
    m.add_argument("--deployed-toml", default=None)
    a = ap.parse_args(argv)
    got = build_synthetic_manifest(
        Path(a.out), Path(a.rules), Path(a.deployed_toml) if a.deployed_toml else None
    )
    print(
        f"LEGR STUB MANIFEST manifest={got['manifest']} sha256={got['manifest_sha256']} rules={got['rules']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
