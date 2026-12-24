"""THE REPLAY LOG, km.graph_replay_log (MG-10; DESIGN-KG r1.6 1.11 THE ADDRESSES and step (4); CONTRACT-K3 3.6; lane L9b
owns its rows): what a recorded rebuild writes, and the replay source that reads it.

FOUR KINDS OF ROW (km.graph.contract.vocab.REPLAY_KINDS), each under its run id and the contract's one key spelling
(km.graph.contract.replay.lookup_key):

  mint    the run's own ADDRESS MAP: per subject row the run minted, its store-independent address (the founding mention
          key, or a holder's key) and the row's id ON THIS COPY. Written by the driver after each document's resolve,
          relate and admit (the order rule fixes when), read only by the run that wrote it (resolution is SCOPED TO THE
          CURRENT RUN: a retired row of an earlier rebuild of the same copy is never a hit). Never exported.
  vector  per (document, embed request, sha256 of the embed input) the vector the serve returned. Recorded AT THE CLIENT
          SEAM (km.graph.rebuild.jobs), so that every embed call of the routine is logged whatever code path made it;
          the key's middle part is the request's model tag, never a surface (no text enters a key).
  guard   per (mention, candidate address) the namesake guard's outcome and cosine (lane L2's hook writes it through
          :class:`Recorder`; with every vector replayed exactly the cosine is reproduced as well).
  gvec    per (query address, ordinal) the G-VEC neighbour list as addresses (lane L3b's GvecCall, through L3a's
          link_store ``record``).

THE ADDRESS COLUMN holds, beside the parts, the passages and documents the row names (``chunks``, ``docs``): the removal
rule (km.graph.rebuild.removal) deletes by them. TEXT-BEARING (surfaces in mint and guard keys, vectors of document
text): LANE.09. Nothing here prints a key or a vector.

A MISS raises :class:`km.graph.errors.ReplayMiss` (its message carries the kind and the key's sha256 only)."""

from __future__ import annotations

import hashlib
import json
import struct
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, Engine, text

from km.graph.contract.replay import EntityAddress, GuardOutcome, lookup_key
from km.graph.errors import ReplayMiss

__all__ = [
    "KIND_GUARD",
    "KIND_GVEC",
    "KIND_MINT",
    "KIND_VECTOR",
    "LogSource",
    "MintMap",
    "Recorder",
    "VectorRow",
    "address_parts",
    "as_f32",
    "embed_tag",
    "input_sha256",
    "log_digest",
    "new_run_id",
    "run_counts",
    "vector_key",
]

KIND_MINT: Final = "mint"
KIND_VECTOR: Final = "vector"
KIND_GUARD: Final = "guard"
KIND_GVEC: Final = "gvec"
#: The kinds a replay READS from the recorded run (mint rows are the run's own and are never exported or compared).
REPLAYED_KINDS: Final = (KIND_GUARD, KIND_GVEC, KIND_VECTOR)


def new_run_id() -> str:
    """A run id: ``rb-`` and 32 hex. No time and no host in it (equal runs need not share anything but their inputs)."""
    return "rb-" + uuid.uuid4().hex


def input_sha256(value: str) -> str:
    """The sha256 of one embed input (UTF-8)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def embed_tag(model: str | None, dimensions: int | None) -> str:
    """The middle part of a vector row's key: the embed request's model alias and dimensions (an endpoint NAME, never a
    model name: R-146-14). The client seam knows no surface; the input's hash is the key's last part."""
    return f"embed:{model or '-'}:{dimensions if dimensions is not None else '-'}"


def vector_key(doc_id: uuid.UUID, tag: str, sha: str) -> str:
    return lookup_key(KIND_VECTOR, [str(doc_id), tag, sha])


def address_parts(address: EntityAddress) -> list[str]:
    """The parts of a canonical entity address (km.graph.contract.replay.entity_address) without its tag: a founding
    mention's [chunk id, surface] or a holder's [document id, language, name key]. Refuses anything else."""
    try:
        got = json.loads(address)
    except (TypeError, ValueError) as exc:
        raise ValueError("not an entity address") from exc
    if (
        not isinstance(got, list)
        or not got
        or got[0] not in ("m", "h")
        or len(got) != (3 if got[0] == "m" else 4)
        or not all(isinstance(p, str) and p for p in got[1:])
    ):
        raise ValueError("not an entity address")
    return got[1:]


def _mint_key(address: EntityAddress) -> str:
    return lookup_key(KIND_MINT, address_parts(address))


def _names(address: EntityAddress) -> tuple[list[str], list[str]]:
    """The passages and documents an address names: a founding mention names its chunk, a holder its document."""
    got = json.loads(address)
    return ([got[1]], []) if got[0] == "m" else ([], [got[1]])


def _address_json(parts: Sequence[str], chunks: Iterable[str], docs: Iterable[str]) -> str:
    return json.dumps(
        {"parts": list(parts), "chunks": sorted(set(chunks)), "docs": sorted(set(docs))},
        ensure_ascii=False,
        sort_keys=True,
    )


_INSERT_SQL = text(
    "INSERT INTO km.graph_replay_log (run_id, kind, lookup_key, doc_id, address, input_sha256, vector, outcome)"
    " VALUES (:run, :kind, :key, :doc, CAST(:address AS jsonb), :sha, CAST(:vector AS vector), CAST(:outcome AS jsonb))"
    " ON CONFLICT (run_id, kind, lookup_key) DO NOTHING"
)
_OUTCOME_SQL = text(
    "SELECT outcome FROM km.graph_replay_log WHERE run_id = :run AND kind = :kind AND lookup_key = :key"
)
_SET_OUTCOME_SQL = text(
    "UPDATE km.graph_replay_log SET outcome = CAST(:outcome AS jsonb)"
    " WHERE run_id = :run AND kind = :kind AND lookup_key = :key"
)


def as_f32(values: Iterable[float]) -> tuple[float, ...]:
    """The values rounded to float32, as Python floats: what a vector(1024) column holds. The client seam hands the
    stages these in BOTH modes, so that a recorded run and its replay compute from bit-equal inputs (the column's text
    form round-trips them exactly once rounded again: probed on the lane database)."""
    vals = [float(x) for x in values]
    return struct.unpack(f"<{len(vals)}f", struct.pack(f"<{len(vals)}f", *vals))


def _parse_vector(raw: str) -> tuple[float, ...]:
    return as_f32(float(x) for x in raw.strip("[]").split(","))


def _vector_text(vector: Sequence[float] | None) -> str | None:
    return None if vector is None else "[" + ",".join(repr(float(x)) for x in vector) + "]"


@dataclass(frozen=True)
class VectorRow:
    """One embed input as the client seam saw it (no text: the input's hash only)."""

    doc_id: uuid.UUID
    tag: str
    sha: str
    vector: tuple[float, ...]


class Recorder:
    """THE WRITER of one recorded run's rows (--record). Every method writes in the CALLER's transaction and never commits.
    A second row under one key is not written: for a vector the first is kept and a DIFFERENT second one is counted
    (``conflicts``); for a mint the key becomes AMBIGUOUS (both ids kept), which a replay reads as a miss."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.counts: dict[str, int] = {}

    def _bump(self, label: str, n: int = 1) -> None:
        self.counts[label] = self.counts.get(label, 0) + n

    def _insert(
        self,
        conn: Connection,
        kind: str,
        key: str,
        *,
        doc_id: uuid.UUID | None,
        address: str,
        sha: str | None = None,
        vector: Sequence[float] | None = None,
        outcome: Any = None,
    ) -> bool:
        done = conn.execute(
            _INSERT_SQL,
            {
                "run": self.run_id,
                "kind": kind,
                "key": key,
                "doc": doc_id,
                "address": address,
                "sha": sha,
                "vector": _vector_text(vector),
                "outcome": None if outcome is None else json.dumps(outcome, sort_keys=True),
            },
        ).rowcount
        return bool(done)

    def mint(
        self, conn: Connection, address: EntityAddress, entity_id: uuid.UUID, doc_id: uuid.UUID
    ) -> bool:
        """One row of the run's address map. Returns False when the key was already written (then AMBIGUOUS)."""
        key = _mint_key(address)
        chunks, docs = _names(address)
        outcome = {"entity_ids": [str(entity_id)]}
        if self._insert(
            conn,
            KIND_MINT,
            key,
            doc_id=doc_id,
            address=_address_json(address_parts(address), chunks, [*docs, str(doc_id)]),
            outcome=outcome,
        ):
            self._bump("mint")
            return True
        had = conn.execute(
            _OUTCOME_SQL, {"run": self.run_id, "kind": KIND_MINT, "key": key}
        ).scalar_one()
        ids = sorted({*had.get("entity_ids", ()), str(entity_id)})
        conn.execute(
            _SET_OUTCOME_SQL,
            {
                "run": self.run_id,
                "kind": KIND_MINT,
                "key": key,
                "outcome": json.dumps({"entity_ids": ids}),
            },
        )
        self._bump("mint.ambiguous")
        return False

    def vectors(self, conn: Connection, rows: Iterable[VectorRow]) -> int:
        """The embed inputs of one job, in order. Returns the rows written."""
        written = 0
        for r in rows:
            key = vector_key(r.doc_id, r.tag, r.sha)
            if self._insert(
                conn,
                KIND_VECTOR,
                key,
                doc_id=r.doc_id,
                address=_address_json([str(r.doc_id), r.tag, r.sha], [], [str(r.doc_id)]),
                sha=r.sha,
                vector=r.vector,
            ):
                written += 1
                continue
            same = conn.execute(
                text(
                    "SELECT vector = CAST(:v AS vector) FROM km.graph_replay_log"
                    " WHERE run_id = :run AND kind = :kind AND lookup_key = :key"
                ),
                {"v": _vector_text(r.vector), "run": self.run_id, "kind": KIND_VECTOR, "key": key},
            ).scalar_one()
            if not same:
                self._bump("vector.conflicts")
        self._bump("vector", written)
        return written

    def guard(
        self,
        conn: Connection,
        *,
        doc_id: uuid.UUID,
        chunk_id: uuid.UUID,
        surface: str,
        candidate: EntityAddress,
        outcome: GuardOutcome,
    ) -> bool:
        """Lane L2's hook: the namesake guard's outcome for one (mention, candidate)."""
        key = lookup_key(KIND_GUARD, [str(chunk_id), surface, candidate])
        chunks, docs = _names(candidate)
        wrote = self._insert(
            conn,
            KIND_GUARD,
            key,
            doc_id=doc_id,
            address=_address_json(
                [str(chunk_id), surface, candidate], [str(chunk_id), *chunks], [*docs, str(doc_id)]
            ),
            outcome={"namesake": outcome.namesake, "cosine": outcome.cosine, "read": outcome.read},
        )
        self._bump("guard", int(wrote))
        return wrote

    def gvec(
        self,
        conn: Connection,
        *,
        doc_id: uuid.UUID | None,
        query: EntityAddress,
        ordinal: int,
        neighbours: Sequence[EntityAddress],
    ) -> bool:
        """One G-VEC list as it was used, best first, as addresses."""
        if ordinal < 0:
            raise ValueError("ordinal: >= 0")
        key = lookup_key(KIND_GVEC, [query, str(ordinal)])
        chunks: list[str] = []
        docs: list[str] = [] if doc_id is None else [str(doc_id)]
        for a in (query, *neighbours):
            c, d = _names(a)
            chunks += c
            docs += d
        wrote = self._insert(
            conn,
            KIND_GVEC,
            key,
            doc_id=doc_id,
            address=_address_json([query, str(ordinal)], chunks, docs),
            outcome={"neighbours": list(neighbours)},
        )
        self._bump("gvec", int(wrote))
        return wrote


# ------------------------------------------------------------------------------------------------------ the address map

_MINTS_SQL = text(
    "SELECT lookup_key, address -> 'parts' AS parts, outcome FROM km.graph_replay_log"
    " WHERE run_id = :run AND kind = 'mint'"
)


def _address_of_parts(parts: Sequence[str]) -> EntityAddress:
    tag = "m" if len(parts) == 2 else "h"
    return json.dumps([tag, *parts], ensure_ascii=False, separators=(",", ":"))


@dataclass
class MintMap:
    """One run's address map in memory (loaded from its mint rows and kept in step by the driver's writes)."""

    run_id: str
    by_address: dict[EntityAddress, tuple[uuid.UUID, ...]] = field(default_factory=dict)
    by_id: dict[uuid.UUID, EntityAddress] = field(default_factory=dict)

    @classmethod
    def load(cls, conn: Connection, run_id: str) -> MintMap:
        out = cls(run_id)
        for r in conn.execute(_MINTS_SQL, {"run": run_id}):
            out.add(_address_of_parts(r.parts), [uuid.UUID(x) for x in r.outcome["entity_ids"]])
        return out

    def add(self, address: EntityAddress, ids: Iterable[uuid.UUID]) -> None:
        got = tuple(sorted({*self.by_address.get(address, ()), *ids}, key=str))
        self.by_address[address] = got
        for i in got:
            self.by_id.setdefault(i, address)


_FOLLOW_SQL = text(
    "WITH RECURSIVE up AS (SELECT entity_id, merged_into, 0 AS depth FROM km.entities WHERE entity_id = :e"
    " UNION ALL SELECT e.entity_id, e.merged_into, up.depth + 1 FROM km.entities e JOIN up"
    " ON e.entity_id = up.merged_into WHERE up.depth < 64)"
    " SELECT entity_id FROM up WHERE merged_into IS NULL ORDER BY depth DESC LIMIT 1"
)


class LogSource:
    """THE REPLAY SOURCE (km.graph.contract.replay.ReplaySource) over km.graph_replay_log: the recorded run's vectors,
    guard outcomes and G-VEC lists (``source_run``), resolved through THIS run's own address map (``run_id``).

    The vector rows of a document are read once, when the driver says which document a job works on (:meth:`focus`):
    an embed call may come from a worker thread, which then reads a dictionary only."""

    def __init__(
        self,
        engine: Engine,
        *,
        source_run: str,
        run_id: str,
        mints: MintMap | None = None,
        embed: str | None = None,
    ) -> None:
        self._engine = engine
        self.source_run = source_run
        self.run_id = run_id
        self.mints = mints or MintMap(run_id)
        #: the embed tag description vectors are looked up under (lane L2's description_vector)
        self.embed = embed
        self._vectors: dict[str, tuple[float, ...]] = {}
        self._doc: uuid.UUID | None = None
        self._lock = threading.Lock()
        self.misses: list[ReplayMiss] = []

    # ---- the driver's side
    def focus(self, doc_id: uuid.UUID | None) -> None:
        """Load the recorded vectors of ``doc_id`` (``None``: no document, no vector)."""
        loaded: dict[str, tuple[float, ...]] = {}
        if doc_id is not None:
            with self._engine.connect() as conn:
                for r in conn.execute(
                    text(
                        "SELECT lookup_key, vector::text AS vector_text FROM km.graph_replay_log"
                        " WHERE run_id = :run AND kind = 'vector' AND doc_id = :d"
                    ),
                    {"run": self.source_run, "d": doc_id},
                ):
                    loaded[r.lookup_key] = _parse_vector(r.vector_text)
        with self._lock:
            self._vectors = loaded
            self._doc = doc_id

    def _miss(self, kind: str, key: str) -> ReplayMiss:
        miss = ReplayMiss(kind, key)
        with self._lock:
            self.misses.append(miss)
        return miss

    def vector_by_input(self, tag: str, sha: str) -> tuple[float, ...]:
        """The recorded vector of one embed input of the focused document (the client seam's read)."""
        doc = self._doc
        key = (
            vector_key(doc, tag, sha)
            if doc is not None
            else lookup_key(KIND_VECTOR, ["-", tag, sha])
        )
        with self._lock:
            got = self._vectors.get(key)
        if got is None:
            raise self._miss(KIND_VECTOR, key)
        return got

    # ---- km.graph.contract.replay.ReplaySource
    def description_vector(
        self, doc_id: uuid.UUID, surface: str, input_sha256: str
    ) -> Sequence[float]:
        """Lane L2's read. The vector depends on the input alone, so the surface is not part of the look-up: the input's
        hash under the description embed tag (``embed``)."""
        if not surface:
            raise ValueError("surface: non-empty")
        key = vector_key(doc_id, self.embed or embed_tag(None, None), input_sha256)
        if doc_id == self._doc:
            with self._lock:
                got = self._vectors.get(key)
            if got is not None:
                return got
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT vector::text FROM km.graph_replay_log WHERE run_id = :run AND kind = 'vector'"
                    " AND lookup_key = :key"
                ),
                {"run": self.source_run, "key": key},
            ).scalar()
        if row is None:
            raise self._miss(KIND_VECTOR, key)
        return _parse_vector(row)

    def _outcome(self, kind: str, key: str) -> Any:
        with self._engine.connect() as conn:
            got = conn.execute(
                _OUTCOME_SQL, {"run": self.source_run, "kind": kind, "key": key}
            ).scalar()
        if got is None:
            raise self._miss(kind, key)
        return got

    def guard_outcome(
        self, chunk_id: uuid.UUID, surface: str, candidate: EntityAddress
    ) -> GuardOutcome:
        o = self._outcome(KIND_GUARD, lookup_key(KIND_GUARD, [str(chunk_id), surface, candidate]))
        return GuardOutcome(bool(o["namesake"]), o.get("cosine"), bool(o["read"]))

    def gvec_candidates(self, query: EntityAddress, ordinal: int) -> Sequence[EntityAddress]:
        if not query:
            raise self._miss(KIND_GVEC, lookup_key(KIND_GVEC, ["-", str(ordinal)]))
        o = self._outcome(KIND_GVEC, lookup_key(KIND_GVEC, [query, str(ordinal)]))
        return tuple(o["neighbours"])

    def resolve_address(self, address: EntityAddress) -> uuid.UUID:
        """The row that stands for ``address`` on this copy: this run's minted row, followed through merged_into. A MISS:
        no row, two rows (an ambiguous mint), or a survivor whose own address is another."""
        key = _mint_key(address) if address else lookup_key(KIND_MINT, ["-"])
        ids = self.mints.by_address.get(address, ())
        if len(ids) != 1:
            raise self._miss(KIND_MINT, key)
        with self._engine.connect() as conn:
            stands = conn.execute(_FOLLOW_SQL, {"e": ids[0]}).scalar()
        if stands is None or self.mints.by_id.get(stands) != address:
            raise self._miss(KIND_MINT, key)
        return stands

    def address_of(self, entity_id: uuid.UUID) -> EntityAddress | None:
        """This run's address of a row it minted (lane L3b asks it first, km.graph.link.generators.vectors)."""
        return self.mints.by_id.get(entity_id)


# --------------------------------------------------------------------------------------------- counts and the digest


def run_counts(conn: Connection, run_id: str) -> dict[str, int]:
    """Rows of one run by kind."""
    return {
        r.kind: int(r.n)
        for r in conn.execute(
            text(
                "SELECT kind, count(*) AS n FROM km.graph_replay_log WHERE run_id = :run GROUP BY kind"
            ),
            {"run": run_id},
        )
    }


def log_rows(conn: Connection, run_id: str) -> Iterator[Mapping[str, Any]]:
    """The REPLAYED rows of a run (no mint row) in key order, as plain values."""
    for r in conn.execute(
        text(
            "SELECT kind, lookup_key, doc_id, address, input_sha256, vector::text AS vector, outcome"
            " FROM km.graph_replay_log WHERE run_id = :run AND kind = ANY(CAST(:kinds AS text[]))"
            " ORDER BY kind, lookup_key"
        ),
        {"run": run_id, "kinds": list(REPLAYED_KINDS)},
    ).mappings():
        yield {
            "kind": r["kind"],
            "lookup_key": r["lookup_key"],
            "doc_id": None if r["doc_id"] is None else str(r["doc_id"]),
            "address": r["address"],
            "input_sha256": r["input_sha256"],
            "vector": r["vector"],
            "outcome": r["outcome"],
        }


def row_line(row: Mapping[str, Any]) -> str:
    """The canonical JSON line of one row (the digest's and the export's one spelling)."""
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def log_digest(conn: Connection, run_id: str) -> tuple[int, str]:
    """(rows, sha256) over the run's replayed rows: what the record's end row holds and what a replay checks first."""
    h = hashlib.sha256()
    n = 0
    for row in log_rows(conn, run_id):
        h.update(row_line(row).encode("utf-8"))
        h.update(b"\n")
        n += 1
    return n, h.hexdigest()
