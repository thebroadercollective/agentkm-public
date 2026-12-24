"""A SMALL STORE for one merge pair, so that production's own link code reads it (OI-1361).

The link stage's request is built from store rows: a side's names, facts and PASSAGES
(``km.entity_mentions``), and the code evidence of the pair. The frozen merge pairs carry names and up to
four quoted facts a side, no passage. This module writes one pair into a TEST database as resolve would have
left it, inside a transaction the caller rolls back; ``km.graph.link`` then proposes, vetoes and packs it.
Nothing of km's selection or rendering is copied here.

WHERE A PASSAGE COMES FROM (no name search, which would guess which thing a passage means): only from a fact
the pair already carries. The fact's quote names its document, and its passage is

* ``chunk``: the frozen bundle's chunk that holds the quote; else
* ``quote``: the quote itself, a real but short excerpt (the document is not in the bundle, or was cut
  otherwise).

The passage counts for the side only when one of the side's own names is written in it; the longest such name
is the mention's surface. A side with no such passage cannot be asked about as production asks, so its pair
is left out.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlalchemy as sa

TEST_DB = re.compile(r"^km_test(_[a-z0-9_]+)?$")
_NS = uuid.UUID("5b0c1a52-6d1e-4c7e-9f0a-0c1361000000")


_DOCUMENT = sa.text(
    "INSERT INTO km.documents (doc_id, sha256, filename, ext, source_type, authority_tier, language,"
    " status) VALUES (:i, :s, :f, :x, CAST(:t AS km.source_type), 1, :l, 'active') ON CONFLICT DO"
    " NOTHING"
)
_ENTITY = sa.text(
    "INSERT INTO km.entities (entity_id, canonical_name, entity_class, entity_type, description,"
    " identifiers, status) VALUES (:e, :n, CAST(:c AS km.plane), :t, :d, CAST(:i AS jsonb),"
    " 'provisional')"
)
_ALIAS = sa.text(
    "INSERT INTO km.entity_aliases (entity_id, alias, alias_translit, alias_translit_en, language,"
    " seen_count, name_key) VALUES (:e, :a, :t, :te, :l, :s, :k)"
)
_CHUNK = sa.text(
    "INSERT INTO km.chunks (chunk_id, doc_id, seq, kind, text, char_start, char_end, language, page)"
    " VALUES (:c, :d, (SELECT COALESCE(max(seq), -1) + 1 FROM km.chunks WHERE doc_id = :d), :k, :t, 0,"
    " :n, :l, :p) ON CONFLICT DO NOTHING"
)
_CLAIM = sa.text(
    "INSERT INTO km.claims (claim_id, doc_id, chunk_id, char_start, char_end, quote, entity_id,"
    " entity_surface, attribute_id, attribute_surface, value_type, value_raw, modality, source_type,"
    " authority_tier, source_confidence, extraction_conf, language, extractor_version,"
    " resolver_version) VALUES (:i, :d, :k, 0, 1, :q, :e, '-', :a, :s, 'text', :v, 'observation',"
    " 'other', 1, 'high', :f, :l, 'kmeval', 'kmeval')"
)
_ATTRIBUTE = sa.text(
    "INSERT INTO km.attributes (attribute_id, canonical_name, value_type) VALUES (:a, 'kmeval', 'text')"
    " ON CONFLICT DO NOTHING"
)


def assert_test_database(conn: sa.Connection) -> str:
    """The rows are only ever written to a pytest database (and rolled back there)."""
    name = str(conn.execute(sa.text("SELECT current_database()")).scalar_one())
    if not TEST_DB.match(name):
        raise RuntimeError(f"refusing: {name!r} is not a km_test database")
    return name


def norm(s: str) -> str:
    return " ".join(s.split())


def own_name(side: Mapping[str, Any]) -> str:
    """The side's name as km stores one now: as the documents write it. The gold was drawn from a store that
    held a Cyrillic name romanised (OI-1395); the spelling is then the alias that gives it. A name one of the
    side's own quotes writes in Latin letters is no romanised one."""
    from km.graph.subjects.admit import written_name

    if any(named_in(str(c.get("quote") or ""), [side["canonical_name"]]) for c in side.get("claims") or ()):
        return str(side["canonical_name"])
    aliases = [a["alias"] if isinstance(a, Mapping) else str(a) for a in side.get("aliases") or ()]
    return written_name(side["canonical_name"], aliases)


def side_names(side: Mapping[str, Any]) -> list[str]:
    """The side's names in the frozen order (aliases by how often they were seen), the canonical name
    included."""
    names = [a["alias"] if isinstance(a, Mapping) else str(a) for a in side.get("aliases") or ()]
    names.append(own_name(side))
    return [n for n in dict.fromkeys(names) if n]


class Bundle:
    """The frozen bundle's chunks and documents, for the documents the pairs quote."""

    def __init__(self, root: Path, want: Iterable[str]) -> None:
        keep = set(want)
        self.docs = {
            d["sha256"]: d
            for line in (root / "clone" / "docs.jsonl").open(encoding="utf-8")
            if (d := json.loads(line))["sha256"] in keep
        }
        self.chunks: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        for line in (root / "clone" / "chunks.jsonl").open(encoding="utf-8"):
            c = json.loads(line)
            if c["doc_sha256"] in keep:
                self.chunks[c["doc_sha256"]].append((norm(c["text"]), c))

    def chunk_of(self, sha: str, quote: str) -> dict[str, Any] | None:
        """The first chunk (extractable ones first) of the document that holds the quote."""
        q = norm(quote)
        hits = [c for t, c in self.chunks.get(sha, ()) if q and q in t]
        return min(hits, key=lambda c: (not c["production_extract_eligible"], c["seq"]), default=None)


@dataclass(frozen=True)
class Passage:
    chunk_id: uuid.UUID
    sha: str
    source: str  # "chunk" | "quote"
    language: str
    row: Mapping[str, Any]


def _script_language(text: str, fallback: str) -> str:
    if re.search(r"[\u3400-\u9fff]", text):
        return "zh"
    if re.search(r"[\u0400-\u04ff]", text):
        return "ru"
    return "en" if re.search(r"[A-Za-z]{2}", text) else fallback


def passage_of(bundle: Bundle, claim: Mapping[str, Any], fallback_language: str) -> Passage:
    sha, quote = _sha(claim), str(claim["quote"])
    c = bundle.chunk_of(sha, quote)
    if c is not None:
        return Passage(uuid.UUID(c["chunk_id"]), sha, "chunk", c["language"], c)
    cid = uuid.uuid5(_NS, f"{sha}|{quote}")
    return Passage(cid, sha, "quote", _script_language(quote, fallback_language), {"text": quote})


def named_in(text: str, names: Sequence[str]) -> str | None:
    """The longest of the side's names that stands in ``text`` as a word of its own (Han: anywhere)."""
    from km.graph.link.generators.stated import places

    for n in sorted(names, key=lambda n: (-len(n), n)):
        if places(text, [(None, n)]):
            return n
    return None


@dataclass
class Seeded:
    left: uuid.UUID
    right: uuid.UUID
    docs: list[uuid.UUID]
    #: per side: the sources of its named passages, "chunk" / "quote" (empty: the pair cannot be asked)
    sources: dict[str, list[str]]


def _sha(claim: Mapping[str, Any]) -> str:
    """The document's hash. The synthetic canaries name a file and give none; two files stay two documents."""
    given = str(claim["doc_sha256"] or "")
    return given or hashlib.sha256(str(claim.get("filename") or "").encode("utf-8")).hexdigest()


def _doc(conn: sa.Connection, bundle: Bundle, sha: str, filename: str, language: str) -> uuid.UUID:
    d = bundle.docs.get(sha)
    doc_id = uuid.UUID(d["doc_id"]) if d else uuid.uuid5(_NS, sha)
    conn.execute(
        _DOCUMENT,
        {
            "i": doc_id,
            "s": sha,
            "f": filename,
            "x": Path(filename).suffix.lstrip(".") or "txt",
            "t": d["source_type"] if d else "other",
            "l": (d or {}).get("db_language") or language,
        },
    )
    return doc_id


def seed(
    conn: sa.Connection,
    bundle: Bundle,
    pair: Mapping[str, Any],
    language: str,
    toml: Mapping[str, Any],
    attribute_id: uuid.UUID,
) -> Seeded:
    """Write one frozen pair (its manifest row) as resolve leaves two entities, then let admission read
    them."""
    from km.claims.translit import bgn_pcgn, gost_779b, has_cyrillic
    from km.graph.contract.levers import graph_levers
    from km.graph.subjects.admit import admit_rows
    from km.graph.subjects.mentions import CLAIM_SUBJECT, collect, key_of, write_mentions

    out = Seeded(uuid.UUID(int=0), uuid.UUID(int=0), [], {})
    for which in ("left", "right"):
        side = pair[which]
        eid = uuid.uuid5(_NS, f"{pair['item_id']}|{which}")
        setattr(out, which, eid)
        names = side_names(side)
        conn.execute(
            _ENTITY,
            {
                "e": eid,
                "n": own_name(side),
                "c": side.get("entity_class") or "instance",
                "t": side.get("entity_type") or "unknown",
                "d": side.get("description") or "",
                "i": json.dumps(side.get("identifiers") or {}, ensure_ascii=False),
            },
        )
        langs = {
            str(a.get("alias")): a.get("language")
            for a in side.get("aliases") or ()
            if isinstance(a, Mapping)
        }
        for i, n in enumerate(names):
            conn.execute(
                _ALIAS,
                {
                    "e": eid,
                    "a": n,
                    "t": gost_779b(n) if has_cyrillic(n) else None,
                    "te": bgn_pcgn(n) if has_cyrillic(n) else None,
                    "l": langs.get(n) or _script_language(n, language),
                    "s": len(names) - i,
                    "k": key_of(n)[1],
                },
            )
        found: list[str] = []
        claims = list(side.get("claims") or ())
        total = max(int(side.get("claim_count") or 0), len(claims))
        first: tuple[Passage, uuid.UUID] | None = None
        for i, c in enumerate(claims):
            p = passage_of(bundle, c, language)
            doc_id = _doc(conn, bundle, p.sha, str(c.get("filename") or ""), p.language)
            if doc_id not in out.docs:
                out.docs.append(doc_id)
            body = str(p.row["text"])
            conn.execute(
                _CHUNK,
                {
                    "c": p.chunk_id,
                    "d": doc_id,
                    "k": p.row.get("kind") or "text",
                    "t": body,
                    "n": len(body),
                    "l": p.language,
                    "p": p.row.get("page"),
                },
            )
            first = first or (p, doc_id)
            _claim(conn, f"{eid}:{i}", eid, p, doc_id, c, attribute_id, conf=0.99 - i * 0.01)
            surface = named_in(body, names)
            if surface is not None:
                payload = {
                    "claims": [{"entity_surface": surface, "language": p.language}],
                    "entities": [{"surface": surface, "kind": "named"}],
                }
                rows = collect(
                    [(p.chunk_id, payload)], chunk_language={p.chunk_id: p.language}, source=CLAIM_SUBJECT
                )
                write_mentions(conn, doc_id, rows, {r.plan_key: eid for r in rows})
                found.append(p.source)
        # the facts beyond the four a pair carries count in claims_total; they are never shown
        if first is not None:
            for i in range(len(claims), total):
                _claim(conn, f"{eid}:{i}", eid, *first, {"quote": "-"}, attribute_id, conf=0.0)
        out.sources[which] = found
    admit_rows(conn, graph_levers(toml), [out.left, out.right], personal=False, cfg=toml)
    return out


def _claim(
    conn: sa.Connection,
    claim_id: str,
    eid: uuid.UUID,
    p: Passage,
    doc_id: uuid.UUID,
    c: Mapping[str, Any],
    attribute_id: uuid.UUID,
    *,
    conf: float,
) -> None:
    conn.execute(
        _CLAIM,
        {
            "i": claim_id,
            "d": doc_id,
            "k": p.chunk_id,
            "q": c.get("quote") or "",
            "e": eid,
            "a": attribute_id,
            "s": c.get("attribute_surface") or "",
            "v": c.get("value_raw") or "",
            "f": conf,
            "l": p.language,
        },
    )


def attribute(conn: sa.Connection) -> uuid.UUID:
    aid = uuid.uuid5(_NS, "attribute")
    conn.execute(
        _ATTRIBUTE,
        {"a": aid},
    )
    return aid


def candidates(conn: sa.Connection, s: Seeded, toml: Mapping[str, Any]) -> tuple[Any, ...]:
    """The pair's candidate rows as resolve (one name, two live rows) and the generators write them."""
    from collections import Counter

    from km.graph.contract.levers import graph_levers
    from km.graph.contract.rows import Evidence
    from km.graph.link.run import built_parts
    from km.graph.subjects.identity import Handover, member_keys, write_handovers

    levers = graph_levers(toml)
    if set(member_keys(conn, s.left)) & set(member_keys(conn, s.right)):
        langs = {
            r.entity_id: r.language
            for r in conn.execute(
                sa.text("SELECT entity_id, language FROM km.admission_ledger WHERE entity_id = ANY(:ids)"),
                {"ids": [s.left, s.right]},
            )
        }
        chunks = conn.execute(
            sa.text("SELECT chunk_id FROM km.entity_mentions WHERE entity_id = :e ORDER BY 1"), {"e": s.right}
        ).scalars()
        write_handovers(
            conn,
            s.right,
            langs[s.right],
            [Handover("g_namesake", s.left, langs[s.left])],
            Evidence(chunk_ids=tuple(chunks)),
            Counter(),
            corpus=True,
        )
    rows: dict[Any, Any] = {}
    pair = {s.left, s.right}
    for doc in s.docs:
        for r in built_parts().propose(conn, doc, sorted(pair, key=str), levers).rows:
            rows.setdefault((frozenset((r.entity_a, r.entity_b)), r.generator), r)
    return tuple(r for (ids, _g), r in rows.items() if ids == pair)
