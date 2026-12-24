"""The SEED DRAW: salted-hash passage sets for scripted conversations (DESIGN §11 Card A; plan §5 CARDS+PACK row 2).

READ ONLY on a populated clone (``BEGIN READ ONLY`` + ``statement_timeout``; bounded, index-backed queries; the
embedding column is only ever used as an ORDER BY distance under ``LIMIT``, never aggregated). Deterministic: every
ordering is ``sha256(salt | key)``.

A passage set = 3-6 retrievable prose chunks from 1-3 documents of ONE evidence language: the anchor chunk (hash
order), its in-document neighbours by ``seq`` and, for a 2- or 3-document set, the nearest dense neighbours of the
anchor from OTHER documents above a cosine floor ("related"). No document appears in two sets.

Per set the draw also assigns, by hash: the CONVERSATION language (R-114-5/6: an English conversation over
first-class non-English evidence is P1; a native-language conversation is P2; English over English is the base cell),
and the follow-up TURN PLAN (one of :data:`TEMPLATES`, balanced per language).

Text goes ONLY to ``<out>/local-only/``; the committed output is counts only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from km.common.jsonl import jsonl_lines

SALT = "s141-convask-pack-v1"
EVIDENCE_LANGUAGES: tuple[str, ...] = ("en", "ru", "zh", "es")
#: The share of non-English evidence sets whose conversation is English (P1, R-114-5/6), as (numerator, denominator).
P1_SHARE = (2, 3)
MIN_TOKENS = 60
MAX_TOKENS = 1400
SET_MIN = 3
SET_MAX = 6
DOCS_MAX = 3
#: Total passage text per set (UTF-8 bytes): bounds one authoring unit inside a shard.
SET_MAX_BYTES = 24_000
#: Cosine similarity floor for a chunk of ANOTHER document to count as related to the anchor.
RELATED_MIN_COSINE = 0.60
RELATED_K = 40
NEIGHBOUR_WINDOW = 3

#: Follow-up types at turn positions 1, 2, 3 (turn 0 is always ``initial``). Twelve templates: a correction only at
#: position 1 (it corrects turn 0's reading), a topic switch only last; per cycle of twelve, correction 6 and every
#: other follow-up type 5 (36 follow-ups). Correction (C) and no-correction (N) templates ALTERNATE, so an over-draw
#: beyond a whole cycle stays half corrections.
TEMPLATES: tuple[tuple[str, str, str], ...] = (
    ("correction", "drilldown", "reshape"),
    ("clarification", "new_aspect", "reshape"),
    ("correction", "clarification", "topic_switch"),
    ("drilldown_named", "reshape", "topic_switch"),
    ("correction", "drilldown_named", "new_aspect"),
    ("drilldown", "clarification", "topic_switch"),
    ("correction", "new_aspect", "reshape"),
    ("new_aspect", "drilldown_named", "reshape"),
    ("correction", "drilldown_named", "topic_switch"),
    ("drilldown", "new_aspect", "topic_switch"),
    ("correction", "clarification", "drilldown"),
    ("drilldown_named", "drilldown", "clarification"),
)


def assign_templates(multi_doc: Sequence[bool]) -> list[int]:
    """Template index per set (rank order). The planned sequence is ``rank % 12``; templates that end in a topic switch
    go to MULTI-document sets first (a second subject is likelier there), the others to single-document sets first.
    The multiset of templates is exactly the planned one."""
    planned = [r % len(TEMPLATES) for r in range(len(multi_doc))]
    ts = [t for t in planned if TEMPLATES[t][-1] == "topic_switch"]
    other = [t for t in planned if TEMPLATES[t][-1] != "topic_switch"]
    out: list[int] = []
    for multi in multi_doc:
        first, second = (ts, other) if multi else (other, ts)
        out.append((first or second).pop(0))
    return out


def order_key(key: str, salt: str = SALT) -> str:
    return hashlib.sha256(f"{salt}|{key}".encode()).hexdigest()


def pclass(conversation_language: str, evidence_language: str) -> str:
    """The R-114-5/6 priority class of a (question language -> evidence language) cell."""
    if conversation_language == "en":
        return "base" if evidence_language == "en" else "P1"
    return "P3" if evidence_language == "en" else "P2"


@dataclass(frozen=True)
class ChunkRow:
    chunk_id: str
    doc_id: str
    seq: int
    language: str
    token_count: int
    text: str
    title: str = ""


@dataclass
class SeedSet:
    seed_id: str
    evidence_language: str
    conversation_language: str
    pclass: str
    template: int
    plan: tuple[str, ...]
    chunks: list[ChunkRow] = field(default_factory=list)

    @property
    def doc_ids(self) -> list[str]:
        seen: list[str] = []
        for c in self.chunks:
            if c.doc_id not in seen:
                seen.append(c.doc_id)
        return seen

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["plan"] = list(self.plan)
        return d


class ChunkSource(Protocol):
    """What the draw reads. ``DbChunkSource`` reads a clone; tests pass a fake."""

    def anchors(self, language: str, limit: int, salt: str) -> list[ChunkRow]: ...

    def in_doc(self, doc_id: str, seq: int, window: int) -> list[ChunkRow]: ...

    def related(self, chunk_id: str, k: int) -> list[tuple[ChunkRow, float]]: ...


def eligible(c: ChunkRow, language: str) -> bool:
    return (
        c.language == language
        and MIN_TOKENS <= c.token_count <= MAX_TOKENS
        and bool(c.text.strip())
    )


def _bytes(chunks: Iterable[ChunkRow]) -> int:
    return sum(len(c.text.encode("utf-8")) for c in chunks)


def build_set(
    src: ChunkSource, anchor: ChunkRow, target_docs: int, used_docs: set[str]
) -> tuple[list[ChunkRow] | None, str]:
    """One passage set around ``anchor`` (None + a skip reason when it cannot reach :data:`SET_MIN` chunks)."""
    lang = anchor.language
    in_doc_target = SET_MAX - 1 if target_docs == 1 else SET_MIN
    neigh = [
        c
        for c in src.in_doc(anchor.doc_id, anchor.seq, NEIGHBOUR_WINDOW)
        if c.chunk_id != anchor.chunk_id and eligible(c, lang)
    ]
    neigh.sort(key=lambda c: (abs(c.seq - anchor.seq), c.seq))
    chosen = [anchor]
    for c in neigh:
        if len(chosen) >= in_doc_target or _bytes([*chosen, c]) > SET_MAX_BYTES:
            break
        chosen.append(c)
    docs = {anchor.doc_id}
    if target_docs > 1:
        rel = sorted(
            src.related(anchor.chunk_id, RELATED_K), key=lambda rc: (-rc[1], rc[0].chunk_id)
        )
        for c, cos in rel:
            if len(docs) >= target_docs or len(chosen) >= SET_MAX:
                break
            if cos < RELATED_MIN_COSINE or not eligible(c, lang):
                continue
            if c.doc_id in docs or c.doc_id in used_docs:
                continue
            if _bytes([*chosen, c]) > SET_MAX_BYTES:
                continue
            chosen.append(c)
            docs.add(c.doc_id)
    if len(chosen) < SET_MIN:
        # a short document: top up from the anchor's own document before giving up
        for c in neigh:
            if c not in chosen and len(chosen) < SET_MIN and _bytes([*chosen, c]) <= SET_MAX_BYTES:
                chosen.append(c)
    if len(chosen) < SET_MIN:
        return None, "too_few_chunks"
    # reading order: by document (anchor's first), then seq
    order = {
        d: i
        for i, d in enumerate(
            [anchor.doc_id, *[c.doc_id for c in chosen if c.doc_id != anchor.doc_id]]
        )
    }
    chosen.sort(key=lambda c: (order[c.doc_id], c.seq))
    return chosen[:SET_MAX], "ok"


@dataclass
class DrawResult:
    seeds: list[SeedSet]
    skips: Counter[str]
    anchors_read: dict[str, int]


def draw(
    src: ChunkSource,
    per_language: Mapping[str, int],
    salt: str = SALT,
    anchor_pool: int = 400,
) -> DrawResult:
    """Draw ``per_language[lang]`` passage sets per evidence language (hash order, no document reused)."""
    seeds: list[SeedSet] = []
    skips: Counter[str] = Counter()
    read: dict[str, int] = {}
    used_docs: set[str] = set()
    for lang in EVIDENCE_LANGUAGES:
        want = per_language.get(lang, 0)
        if want <= 0:
            continue
        anchors = sorted(
            src.anchors(lang, anchor_pool, salt), key=lambda c: order_key(c.chunk_id, salt)
        )
        read[lang] = len(anchors)
        got: list[tuple[ChunkRow, list[ChunkRow]]] = []
        for a in anchors:
            if len(got) >= want:
                break
            if a.doc_id in used_docs:
                skips["doc_used"] += 1
                continue
            if not eligible(a, lang):
                skips["anchor_ineligible"] += 1
                continue
            target_docs = 1 + int(order_key(a.chunk_id + "|docs", salt), 16) % DOCS_MAX
            chunks, why = build_set(src, a, target_docs, used_docs)
            if chunks is None:
                skips[why] += 1
                continue
            got.append((a, chunks))
            used_docs.update(c.doc_id for c in chunks)
        if len(got) < want:
            skips[f"short_{lang}"] += want - len(got)
        # turn plan: balanced by rank in anchor-hash order; conversation language: by rank in a SECOND hash order
        lang_rank = {
            a.chunk_id: r
            for r, (a, _c) in enumerate(
                sorted(got, key=lambda ac: order_key(ac[0].chunk_id + "|lang", salt))
            )
        }
        tpls = assign_templates([len({c.doc_id for c in ch}) > 1 for _a, ch in got])
        for rank, (a, chunks) in enumerate(got):
            if lang == "en":
                conv = "en"
            else:
                num, den = P1_SHARE
                conv = "en" if lang_rank[a.chunk_id] % den < num else lang
            tpl = tpls[rank]
            seeds.append(
                SeedSet(
                    seed_id="cv-" + order_key(a.chunk_id, salt)[:12],
                    evidence_language=lang,
                    conversation_language=conv,
                    pclass=pclass(conv, lang),
                    template=tpl,
                    plan=("initial", *TEMPLATES[tpl]),
                    chunks=chunks,
                )
            )
    return DrawResult(seeds, skips, read)


def counts(res: DrawResult) -> dict[str, Any]:
    """The COMMITTABLE summary: counts only (no ids, no text)."""
    by_lang = Counter(s.evidence_language for s in res.seeds)
    cells = Counter(f"{s.conversation_language}->{s.evidence_language}" for s in res.seeds)
    pcl = Counter(s.pclass for s in res.seeds)
    ndocs = Counter(str(len(s.doc_ids)) for s in res.seeds)
    nchunks = Counter(str(len(s.chunks)) for s in res.seeds)
    types = Counter(t for s in res.seeds for t in s.plan)
    set_bytes = sorted(_bytes(s.chunks) for s in res.seeds)
    return {
        "salt": SALT,
        "seeds": len(res.seeds),
        "by_evidence_language": dict(sorted(by_lang.items())),
        "by_cell": dict(sorted(cells.items())),
        "by_pclass": dict(sorted(pcl.items())),
        "docs_per_set": dict(sorted(ndocs.items())),
        "chunks_per_set": dict(sorted(nchunks.items())),
        "turn_types_planned": dict(sorted(types.items())),
        "set_bytes_max": set_bytes[-1] if set_bytes else 0,
        "set_bytes_median": set_bytes[len(set_bytes) // 2] if set_bytes else 0,
        "anchors_read": res.anchors_read,
        "skips": dict(sorted(res.skips.items())),
    }


# --------------------------------------------------------------------------------------------- the clone reader

_ANCHORS_SQL = """
SELECT c.chunk_id::text, c.doc_id::text, c.seq, c.language, c.token_count, c.text, d.filename
FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id
WHERE c.retrievable AND c.kind = 'text' AND NOT c.graphic_dropped AND c.language = %(lang)s
  AND d.status IN ('active', 'degraded') AND d.language = %(lang)s
  AND c.token_count BETWEEN %(tmin)s AND %(tmax)s
ORDER BY md5(%(salt)s || c.chunk_id::text)
LIMIT %(limit)s
"""
_IN_DOC_SQL = """
SELECT c.chunk_id::text, c.doc_id::text, c.seq, c.language, c.token_count, c.text, d.filename
FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id
WHERE c.doc_id = %(doc)s::uuid AND c.seq BETWEEN %(lo)s AND %(hi)s
  AND c.retrievable AND c.kind = 'text' AND NOT c.graphic_dropped
ORDER BY c.seq
"""
_EMBEDDING_SQL = (
    "SELECT embedding::text, doc_id::text FROM km.chunks WHERE chunk_id = %(cid)s::uuid"
)
#: The anchor's vector is passed as a PARAMETER so the planner can use the partial HNSW index (a vector taken from a
#: CTE / sub-select is not an index-usable constant); the distance is only an ORDER BY under LIMIT.
_RELATED_SQL = """
SELECT c.chunk_id::text, c.doc_id::text, c.seq, c.language, c.token_count, c.text, d.filename,
       1 - (c.embedding <=> %(e)s::vector) AS cos
FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id
WHERE c.retrievable AND c.kind = 'text' AND NOT c.graphic_dropped AND c.doc_id <> %(doc)s::uuid
  AND d.status IN ('active', 'degraded')
ORDER BY c.embedding <=> %(e)s::vector
LIMIT %(k)s
"""


def _row(r: Sequence[Any]) -> ChunkRow:
    return ChunkRow(
        chunk_id=str(r[0]),
        doc_id=str(r[1]),
        seq=int(r[2]),
        language=str(r[3] or ""),
        token_count=int(r[4] or 0),
        text=str(r[5] or ""),
        title=str(r[6] or ""),
    )


class DbChunkSource:
    """Reads a populated clone through ONE psycopg connection held in a READ ONLY transaction."""

    def __init__(self, conn: Any, statement_timeout_ms: int = 30_000) -> None:
        self.conn = conn
        conn.execute("BEGIN READ ONLY")
        conn.execute(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
        db = conn.execute("SELECT current_database()").fetchone()[0]
        self.database = str(db)

    def anchors(self, language: str, limit: int, salt: str) -> list[ChunkRow]:
        rows = self.conn.execute(
            _ANCHORS_SQL,
            {
                "lang": language,
                "tmin": MIN_TOKENS,
                "tmax": MAX_TOKENS,
                "salt": salt,
                "limit": limit,
            },
        ).fetchall()
        return [_row(r) for r in rows]

    def in_doc(self, doc_id: str, seq: int, window: int) -> list[ChunkRow]:
        rows = self.conn.execute(
            _IN_DOC_SQL, {"doc": doc_id, "lo": seq - window, "hi": seq + window}
        ).fetchall()
        return [_row(r) for r in rows]

    def related(self, chunk_id: str, k: int) -> list[tuple[ChunkRow, float]]:
        er = self.conn.execute(_EMBEDDING_SQL, {"cid": chunk_id}).fetchone()
        if er is None or er[0] is None:
            return []
        rows = self.conn.execute(_RELATED_SQL, {"e": er[0], "doc": er[1], "k": k}).fetchall()
        return [(_row(r), float(r[7])) for r in rows]

    def close(self) -> None:
        self.conn.execute("ROLLBACK")


def write_seeds(path: Path, seeds: Sequence[SeedSet]) -> None:
    """Text-bearing: refuses any path outside a ``local-only`` directory."""
    if "local-only" not in path.parts:
        raise ValueError(f"seed text may only be written under a local-only/ directory, not {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for s in seeds:
            fh.write(json.dumps(s.to_json(), ensure_ascii=False, sort_keys=True) + "\n")


def read_seeds(path: Path) -> list[SeedSet]:
    out: list[SeedSet] = []
    for line in jsonl_lines(path.read_text(encoding="utf-8")):
        if not line.strip():
            continue
        d = json.loads(line)
        out.append(
            SeedSet(
                seed_id=d["seed_id"],
                evidence_language=d["evidence_language"],
                conversation_language=d["conversation_language"],
                pclass=d["pclass"],
                template=int(d["template"]),
                plan=tuple(d["plan"]),
                chunks=[ChunkRow(**c) for c in d["chunks"]],
            )
        )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="convask pack seed draw (READ ONLY on a clone)")
    ap.add_argument(
        "--dsn",
        default=None,
        help="clone DSN (default: $KM_DATABASE_URL); refused on database 'km'",
    )
    ap.add_argument("--per-language", type=int, required=True)
    ap.add_argument("--anchor-pool", type=int, default=400)
    ap.add_argument(
        "--local-out", type=Path, required=True, help="seeds.jsonl (text) — under local-only/"
    )
    ap.add_argument("--counts-out", type=Path, required=True, help="counts-only JSON (committable)")
    a = ap.parse_args(argv)
    import psycopg

    dsn = a.dsn or os.environ["KM_DATABASE_URL"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        src = DbChunkSource(conn)
        if src.database == "km":
            print("refused: the draw reads a CLONE, never the working database km", file=sys.stderr)
            return 2
        res = draw(
            src, dict.fromkeys(EVIDENCE_LANGUAGES, a.per_language), anchor_pool=a.anchor_pool
        )
        src.close()
    write_seeds(a.local_out, res.seeds)
    c = counts(res)
    c["database"] = src.database
    a.counts_out.parent.mkdir(parents=True, exist_ok=True)
    a.counts_out.write_text(json.dumps(c, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(c, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
