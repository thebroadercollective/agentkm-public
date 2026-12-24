"""The capture's REHEARSAL plane (REVIEW-CAPTURE-code MAJOR-1 fix, D-1960; CARD-B1-EXT E-6 / STAGING / C3): the live
leg's own wiring (``capture._live`` / ``_live_ctx`` / ``pins.leg_pins``) run END TO END on a seeded lane database
with no model plane behind it.

What is stubbed, and nothing else:
  the gateway       the REAL ``LLMClient`` is built over an ``httpx.MockTransport`` (:class:`MockGateway`): every
                    request the client would send is answered here and recorded (method, path, body bytes); an
                    unknown path RAISES. The config's base URL and key are replaced by sentinels and the dispatcher
                    URL is dropped, so nothing can reach a real gateway or dispatcher. The client's own retry, SSE
                    consumer (``_stream_chat``) and gateway-ledger rows are therefore the production ones.
  the identities    the engine identity reader (:func:`stub_identity`), the gateway's ``/model/info`` body
                    (:func:`model_info_body`, which carries ``max_tokens`` and a key so the settings digest is
                    exercised) and the rerank identity rows (:func:`rerank_rows`).
  F3 (a)            the reference probe needs the real sentinel pins and the real models: a stub record (``ok``
                    unless the injected fault is ``f3a``).
F3 (b) runs the REAL :func:`convask.pins.embed_store_check` against the seeded rows: the seeder stores each chunk's
vector from :func:`stub_vector` over the ingest stage's own input builder, and the mock's ``/embeddings`` answers with
the same function, so the check passes; with the injected fault ``f3b`` the mock perturbs every vector and the check
refuses (X-3, both ways). The seeded draw is narrowed to the seeded documents (a lane database may hold other rows).

A rehearsal runs only on a ``km_test_*`` database (the inverse of the leg's refusal), never on a personal twin, never on
a shard clone's parent by accident: refused BY PATTERN before any connection (:func:`refuse_rehearse_database`).
Synthetic text only. A rehearsal root carries ``adapter: rehearse`` in its run.json and is never B1 evidence (the
freeze rule reads it as NO READING outside ``freeze rehearse``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import random
import re
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

REHEARSE_ADAPTER = "rehearse"
#: Sentinel endpoints: an .invalid host (RFC 6761) can never resolve, so a request that escaped the mock fails closed.
MOCK_BASE_URL = "http://rehearse.mock.invalid:4000/v1"
MOCK_API_KEY = "rehearse-not-a-key"
#: The start readings a rehearsal can fail on purpose (each must refuse the leg before its first unit).
REHEARSE_FAULTS: tuple[str, ...] = (
    "f3a",
    "f3b",
    "gateway",
    "identity",
    "host_local",
    "environment",
    "pin_tree",
    "pgvector",
    "unreachable",
)
_DB = re.compile(r"km_test_[a-z0-9_]+")
#: The rehearsal's synthetic answer: one cited sentence (the canary's "answered with a citation").
ANSWER = "Synthetic rehearsal answer: the pump P-1 is rated for 16 bar [1]."
#: The rehearsal's text embedding width (km.chunks.embedding is vector(1024)).
TEXT_DIM = 1024
#: The rerank root the stub reports (a registered profile; its tokenizer is a host-local models/ file).
RERANK_ROOT = "BAAI/bge-reranker-v2-m3"


def refuse_rehearse_database(name: str) -> str | None:
    """Why a database may not carry a rehearsal (None = it may): only a ``km_test_*`` name, never a personal twin."""
    if not _DB.fullmatch(name or ""):
        return f"refusing rehearsal database {name!r}: a rehearsal runs only on a km_test_* lane database"
    if name.endswith(("_pers", "_personal")) or "_personal_" in name:
        return f"refusing rehearsal database {name!r}: a personal twin never carries a rehearsal"
    return None


def stub_vector(text: str, dim: int = TEXT_DIM) -> list[float]:
    """A deterministic unit vector per (text, dim): the seeder's stored vector and the mock's answer agree."""
    seed = int.from_bytes(hashlib.sha256(f"{dim}\x00{text}".encode()).digest()[:8], "big")
    rng = random.Random(seed)
    v = [rng.gauss(0.0, 1.0) for _ in range(dim)]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _perturb(v: list[float], text: str) -> list[float]:
    """The ``f3b`` fault: a vector far from the stored one (another model's answer, in effect)."""
    w = stub_vector("perturbed\x00" + text, len(v))
    m = [0.5 * a + b for a, b in zip(v, w, strict=True)]
    n = math.sqrt(sum(x * x for x in m)) or 1.0
    return [x / n for x in m]


# ------------------------------------------------------------------------------------------------ identities


def stub_identity(alias: str) -> dict[str, Any]:
    """An engine identity record with every compared field read (the same at every read)."""
    return {
        "alias": alias,
        "served_id": f"rehearse/{alias}",
        "root": f"/models/rehearse/{alias}",
        "max_model_len": 8192,
        "vllm_version": "rehearse",
        "cache_dtype": "auto",
        "block_size": 16,
        "enable_prefix_caching": True,
        "engine": "rehearse.mock.invalid",
        "read_at": "rehearse",
    }


def model_info_body(aliases: Iterable[str]) -> dict[str, Any]:
    """The gateway's ``/model/info`` as the rehearsal serves it: one route per alias, with a ``max_tokens`` (kept in the
    settings digest) and an ``api_key`` (dropped from it)."""
    rows = []
    for a in sorted(set(aliases)):
        rows.append(
            {
                "model_name": a,
                "litellm_params": {
                    "model": f"hosted_vllm/rehearse-{a}",
                    "api_base": "http://rehearse.mock.invalid:8000/v1",
                    "api_key": "rehearse-not-a-key",
                    "max_tokens": 4096,
                    "timeout": 1800,
                },
                "model_info": {"id": f"rehearse-{a}"},
            }
        )
    return {"data": rows}


def rerank_rows(alias: str, base_url: str, api_key: str) -> list[dict[str, Any]]:
    """The rerank identity reader's rows (``LLMClient(rerank_identity_reader=...)``): one registered root."""
    return [{"root": RERANK_ROOT, "max_model_len": 8192}]


def embed_reference_stub(
    aliases: Sequence[str], *, floor: float, fault: str | None
) -> list[dict[str, Any]]:
    """F3 (a) in a rehearsal: a stub record per alias (the reference probe needs the real pins and models)."""
    ok = fault != "f3a"
    return [
        {
            "alias": a,
            "stub": REHEARSE_ADAPTER,
            "floor": floor,
            "head_cos": 1.0 if ok else 0.0,
            "ok": ok,
        }
        for a in aliases
    ]


# ------------------------------------------------------------------------------------------------ the mock gateway


class MockGatewayError(RuntimeError):
    """A request the rehearsal gateway does not know (it never guesses an answer)."""


@dataclasses.dataclass
class Sent:
    method: str
    path: str
    body: bytes


class MockGateway:
    """An ``httpx.MockTransport`` handler standing in for the LiteLLM gateway. Answers:

    ``GET  .../model/info``        :func:`model_info_body`
    ``POST .../embeddings``        :func:`stub_vector` per input (``dimensions`` honoured); ``f3b`` perturbs
    ``POST .../rerank``            descending relevance scores in input order (every document above any tau)
    ``POST .../chat/completions``  streamed: :data:`ANSWER` as SSE frames ending in ``finish`` (default ``stop``);
                                   not streamed: ``point`` for a choice-constrained call or the router's prompt, else
                                   ``{"keywords": [...]}``
    Every request is recorded in order (thread-safe). Anything else raises :class:`MockGatewayError`."""

    def __init__(
        self,
        aliases: Iterable[str],
        *,
        fault: str | None = None,
        finish: str = "stop",
        answer: str = ANSWER,
        router_prompt: Callable[[], str] | None = None,
        chat_finish: str = "stop",
        regen_answer: str = ANSWER,
    ) -> None:
        self.aliases = sorted(set(aliases))
        self.fault = fault
        #: the streamed draft's finish reason and text
        self.finish = finish
        self.answer = answer
        #: the NON-streamed regeneration's (a request carrying the composer's <correction>) finish reason and text
        self.chat_finish = chat_finish
        self.regen_answer = regen_answer
        self._router_prompt = router_prompt
        self.sent: list[Sent] = []
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- transport
    def transport(self) -> Any:
        import httpx

        return httpx.MockTransport(self.handle)

    def handle(self, request: Any) -> Any:
        import httpx

        body = bytes(request.content or b"")
        path = request.url.path
        with self._lock:
            self.sent.append(Sent(request.method, path, body))
        if request.method == "GET" and path.endswith("/model/info"):
            return httpx.Response(200, json=model_info_body(self.aliases))
        if request.method != "POST":
            raise MockGatewayError(f"rehearsal gateway: unknown {request.method} {path}")
        payload = json.loads(body.decode("utf-8") or "{}")
        if path.endswith("/embeddings"):
            return httpx.Response(200, json=self._embeddings(payload))
        if path.endswith("/rerank"):
            docs = payload.get("documents") or []
            results = [
                {"index": i, "relevance_score": round(0.95 - 0.01 * i, 4)} for i in range(len(docs))
            ]
            return httpx.Response(200, json={"results": results})
        if path.endswith("/chat/completions"):
            if payload.get("stream"):
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=self._sse(),
                )
            return httpx.Response(200, json=self._completion(payload))
        raise MockGatewayError(f"rehearsal gateway: unknown POST {path}")

    # ---------------------------------------------------------------- answers
    def _embeddings(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        inputs = payload.get("input")
        texts = [inputs] if isinstance(inputs, str) else list(inputs or [])
        dim = int(payload.get("dimensions") or TEXT_DIM)
        data = []
        for i, t in enumerate(texts):
            v = stub_vector(str(t), dim)
            if self.fault == "f3b":
                v = _perturb(v, str(t))
            data.append({"object": "embedding", "index": i, "embedding": v})
        return {
            "object": "list",
            "data": data,
            "model": payload.get("model"),
            "usage": {"prompt_tokens": sum(len(str(t)) // 4 + 1 for t in texts), "total_tokens": 0},
        }

    def _reply(self, payload: Mapping[str, Any]) -> tuple[str, str]:
        """(content, finish reason) of a non-streamed call: the composer's regeneration (its request carries the
        ``<correction>`` turn), the router's verdict, else a keyword-draw reply."""
        msgs = payload.get("messages") or []
        if any("<correction>" in str((m or {}).get("content") or "") for m in msgs):
            return self.regen_answer, self.chat_finish
        so = payload.get("structured_outputs")
        if isinstance(so, Mapping) and so.get("choice"):
            choices = list(so["choice"])
            return ("point" if "point" in choices else str(choices[0])), "stop"
        first = str((msgs[0] or {}).get("content") or "") if msgs else ""
        if self._router_prompt is not None and first == self._router_prompt():
            return "point", "stop"
        return json.dumps({"keywords": ["pump", "rating"]}), "stop"

    def _completion(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        content, finish = self._reply(payload)
        return {
            "id": "rehearse",
            "object": "chat.completion",
            "model": payload.get("model"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish,
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    def _sse(self) -> bytes:
        words = self.answer.split(" ")
        frames = []
        for i, w in enumerate(words):
            frag = w if i == 0 else " " + w
            frames.append(
                {"choices": [{"index": 0, "delta": {"content": frag}, "finish_reason": None}]}
            )
        frames.append({"choices": [{"index": 0, "delta": {}, "finish_reason": self.finish}]})
        out = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
        return out.encode("utf-8")

    # ---------------------------------------------------------------- reads
    def requests(self) -> list[Sent]:
        with self._lock:
            return list(self.sent)

    def count(self, suffix: str) -> int:
        return sum(1 for s in self.requests() if s.path.endswith(suffix))


def rehearse_cfg(base_cfg: Any) -> Any:
    """The client config of a rehearsal: the gateway and key replaced by sentinels, no dispatcher."""
    return dataclasses.replace(
        base_cfg, llm_base_url=MOCK_BASE_URL, llm_api_key=MOCK_API_KEY, dispatch_url=None
    )


# ------------------------------------------------------------------------------------------------ the seed


SEED_VERSION = "convask-rehearse-seed-v1"
_NS = uuid.UUID("6a1f3c5e-0b1c-4d2e-9f3a-11650b1ca9e0")


def seed_ids(
    tag: str, docs: int, chunks_per_doc: int
) -> tuple[list[uuid.UUID], list[list[uuid.UUID]]]:
    """Fixed ids per (tag, position): a re-run of the same seed sends the same request bodies."""
    doc_ids = [uuid.uuid5(_NS, f"{tag}/doc/{d}") for d in range(docs)]
    chunk_ids = [
        [uuid.uuid5(_NS, f"{tag}/doc/{d}/chunk/{c}") for c in range(chunks_per_doc)]
        for d in range(docs)
    ]
    return doc_ids, chunk_ids


def seed_text(d: int, c: int) -> str:
    return (
        f"Synthetic rehearsal passage {d}.{c}: pump P-{d + 1} is rated for {10 + c} bar working pressure "
        f"and weighs {100 + 5 * d + c} kg."
    )


def page_ids(tag: str, n: int) -> list[uuid.UUID]:
    return [uuid.uuid5(_NS, f"{tag}/page/{i}") for i in range(n)]


def seed(
    conn: Any,
    *,
    tag: str,
    docs: int = 8,
    chunks_per_doc: int = 5,
    user_id: str,
    synthesis_questions: Sequence[str] = (),
) -> dict[str, Any]:
    """Insert ``docs`` x ``chunks_per_doc`` synthetic text chunks on the caller's transaction, each chunk's stored
    vector = :func:`stub_vector` of the ingest stage's own embedding input; and, per ``synthesis_questions`` entry,
    one published topic page whose vector is :func:`stub_vector` of the router's own normalisation of that question,
    so the router's page probe hits it (cosine 1.0) and the ON arm composes on the SYNTHESIS path (REVIEW-CAPTURE-fold
    m-R5 (ii); the graph-off arm switches the probe off and stays on the point path). Returns the seed record (ids and
    the degradation / audit marks the unseed deletes above). The caller asserted the database (TST.01)."""
    from sqlalchemy import text

    from km.ingest.embed import stored_embed_inputs, vector_literal

    marks = {
        t: int(conn.execute(text(f"SELECT COALESCE(max(id), 0) FROM {t}")).scalar_one())
        for t in ("km.degradations", "km.audit_log")
    }
    doc_ids, chunk_ids = seed_ids(tag, docs, chunks_per_doc)
    present = conn.execute(
        text("SELECT count(*) FROM km.documents WHERE doc_id = ANY(:d)"), {"d": doc_ids}
    ).scalar_one()
    if present:
        raise RuntimeError(
            f"the rehearsal seed {tag!r} is already present ({present} documents): unseed first"
        )
    for d, doc_id in enumerate(doc_ids):
        conn.execute(
            text(
                "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, language,"
                " status, meta) VALUES (:id, :sha, :fn, 'txt', CAST('techdoc' AS km.source_type), 2, 'en',"
                " CAST('active' AS km.doc_status), CAST('{}' AS jsonb))"
            ),
            {
                "id": doc_id,
                "sha": hashlib.sha256(f"{tag}/{d}".encode()).hexdigest(),
                "fn": f"rehearse-{d}.txt",
            },
        )
        pos = 0
        for c, chunk_id in enumerate(chunk_ids[d]):
            body = seed_text(d, c)
            conn.execute(
                text(
                    "INSERT INTO km.chunks (chunk_id, doc_id, seq, kind, text, page, char_start, char_end, language,"
                    " token_count, retrievable, graphic_dropped) VALUES (:id, :d, :seq, 'text', :t, NULL, :s, :e,"
                    " 'en', :tc, true, false)"
                ),
                {
                    "id": chunk_id,
                    "d": doc_id,
                    "seq": c,
                    "t": body,
                    "s": pos,
                    "e": pos + len(body),
                    "tc": max(1, len(body) // 4),
                },
            )
            pos += len(body) + 1
        built = stored_embed_inputs(conn, doc_id)
        for cid, inp in built.items():
            conn.execute(
                text("UPDATE km.chunks SET embedding = CAST(:v AS vector) WHERE chunk_id = :id"),
                {"v": vector_literal(stub_vector(inp)), "id": cid},
            )
    from km.retrieval.qlang import normalize_query

    pids = page_ids(tag, len(synthesis_questions))
    for i, (pid, q) in enumerate(zip(pids, synthesis_questions, strict=True)):
        conn.execute(
            text(
                "INSERT INTO km.pages (page_id, kind, topic_slug, current_rev, embedding) VALUES (:id, 'topic', :slug,"
                " 1, CAST(:v AS vector))"
            ),
            {
                "id": pid,
                "slug": f"rehearse-{tag}-{i}",
                "v": vector_literal(stub_vector(normalize_query(q))),
            },
        )
        conn.execute(
            text(
                "INSERT INTO km.page_revisions (page_id, rev, markdown, claim_set_hash, generator_version) VALUES"
                " (:id, 1, :md, 'rehearse', 'rehearse')"
            ),
            {
                "id": pid,
                "md": f"# Rehearsal topic {i}\n\nSynthetic overview page {i}: pumps P-1 to P-8 and their ratings.",
            },
        )
    return {
        "seed_version": SEED_VERSION,
        "tag": tag,
        "user_id": user_id,
        "page_ids": [str(x) for x in pids],
        "doc_ids": [str(x) for x in doc_ids],
        "chunk_ids": [str(x) for row in chunk_ids for x in row],
        "marks": marks,
    }


def vacuum_chunks(engine: Any) -> None:
    """``VACUUM (INDEX_CLEANUP ON) km.chunks`` before the seed (OI-1065, as tests/integration/retrieval_fixtures does):
    dead HNSW entries left by earlier test rows can keep a small seed out of the dense arms' walk."""
    from sqlalchemy import text

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        owns = c.execute(
            text(
                "SELECT tableowner = current_user FROM pg_tables WHERE schemaname = 'km' AND tablename = 'chunks'"
            )
        ).scalar_one()
        if owns:
            c.execute(text("VACUUM (INDEX_CLEANUP ON) km.chunks"))


#: The tables a rehearsal changes and the unseed restores (the counts the gate's db_rows check reads).
SEED_TABLES: tuple[str, ...] = (
    "km.documents",
    "km.chunks",
    "km.pages",
    "km.page_revisions",
    "km.conversations",
    "km.conversation_sources",
    "km.retrieval_traces",
    "km.answers",
    "km.degradations",
    "km.audit_log",
)


def row_counts(conn: Any, tables: Sequence[str] = SEED_TABLES) -> dict[str, int]:
    from sqlalchemy import text

    return {t: int(conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one()) for t in tables}


def unseed(conn: Any, record: Mapping[str, Any]) -> dict[str, int]:
    """Delete what a rehearsal wrote (the rehearsal user's conversations, traces, answers and sources; degradation /
    audit rows above the seed's marks) and the seeded chunks and documents, FK-safe. Returns rows deleted per table."""
    from sqlalchemy import text

    uid = str(record["user_id"])
    docs = [uuid.UUID(x) for x in record.get("doc_ids") or ()]
    out: dict[str, int] = {}

    def run(name: str, sql: str, params: Mapping[str, Any]) -> None:
        out[name] = out.get(name, 0) + int(conn.execute(text(sql), dict(params)).rowcount or 0)

    traces = "SELECT trace_id FROM km.retrieval_traces WHERE user_id = :u"
    convs = "SELECT conversation_id FROM km.conversations WHERE user_id = :u"
    conn.execute(
        text("UPDATE km.retrieval_traces SET answer_id = NULL WHERE user_id = :u"), {"u": uid}
    )
    run(
        "km.conversation_sources",
        f"DELETE FROM km.conversation_sources WHERE conversation_id IN ({convs})",
        {"u": uid},
    )
    run("km.answers", f"DELETE FROM km.answers WHERE trace_id IN ({traces})", {"u": uid})
    run("km.retrieval_traces", "DELETE FROM km.retrieval_traces WHERE user_id = :u", {"u": uid})
    run("km.conversations", "DELETE FROM km.conversations WHERE user_id = :u", {"u": uid})
    for t, mark in sorted((record.get("marks") or {}).items()):
        run(t, f"DELETE FROM {t} WHERE id > :m", {"m": int(mark)})
    pages = [uuid.UUID(x) for x in record.get("page_ids") or ()]
    if pages:
        run(
            "km.page_revisions",
            "DELETE FROM km.page_revisions WHERE page_id = ANY(:p)",
            {"p": pages},
        )
        run("km.pages", "DELETE FROM km.pages WHERE page_id = ANY(:p)", {"p": pages})
    if docs:
        run("km.chunks", "DELETE FROM km.chunks WHERE doc_id = ANY(:d)", {"d": docs})
        run("km.documents", "DELETE FROM km.documents WHERE doc_id = ANY(:d)", {"d": docs})
    return out
