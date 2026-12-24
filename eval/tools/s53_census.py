"""S53 R5 censuses — the D-IMPL-209 re-demonstration read-out (contract §R5).

Reads the session-53 wire run (`eval/tools/session32_ask_driver.py` per-query JSON
records) plus the traces/answers those asks persisted, and produces the six
pre-registered censuses **exactly** as §R5 of
``docs/plans/session-53/redemonstration-contract.md`` registers them:

* **FR-R1** — answer-language equality per row (``mixed``/``und`` graded against the
  ``ask.py:304–306`` coercion rule, separately); the 6-query crossing OBSERVATION
  (cite → ``chunks.doc_id`` → ``documents.language``/filename, with the pre-named
  expected carriers marked hit/miss — never a recall number); OI-217 lever-B evidence
  read from the traces only (``stages.rerank_query_language``).
* **FR-R2** — structural census (three arms, fused list, rerank rows, cutoff record,
  ≥1 selected chunk), ``router.path`` × ``router.classified_mode`` cross-tab, the six
  NE queries' outcomes (point CLASSIFICATION vs DOWNGRADE — ``trace.py:157–168``), and
  ``km.degradations`` rows in the run window.
* **FR-R4** — (a) citation resolution over the wire: every ``kind:'chunk'`` cite through
  ``GET /chunks/{id}/view`` with the **in-bounds + non-blank** test (NOT the length test —
  the endpoint returns a ±400-char context excerpt with excerpt-relative offsets), every
  ``kind:'page'`` cite against ``km.pages``; (b) the byte-exact deep sample (seed 53,
  n=10, format/language quotas) against ``/srv/km/derived/canon/<sha256>.txt``;
  (c) the confirm/flag/replace/append census by intent × language plus the OI-212
  attempt-history census — the persisted ``post_check`` SHAPE is inspected and printed,
  never assumed.
* **FR-R5** — carrier-by-carrier callout census (``TENSION_CALLOUT_PREFIX`` pinned,
  pole bullets with value/tier/date, ``tensions_rendered``, coverage-check vacuity,
  terminal status, ``kind:'tension'`` rows in the trace) and the review-F7 grading.
* **FR-R6** — key-set census over ANSWERED traces (answerless reported separately),
  against the August table PLUS ``stages.rerank_query{,_language}``; per-trace
  ``iterative_scan``/``ef_search`` as loaded-code proof.
* **NFR-4** — client-frame TTFT/completion median/p90/max by intent (and by executed
  path when ``path='point'`` fires), server funnel medians from ``stages.timings_ms``,
  progress-frame counts, and the environment stanza as a template for the controller.

Every ground-truth DB read runs under the OI-201 guards: one short transaction per
query, ``BEGIN READ ONLY`` + ``SET LOCAL statement_timeout='10s'`` + a conservative
``work_mem``, id-bounded batches, and **no vector column is ever selected or grouped**.

Usage::

    python eval/tools/s53_census.py eval/reports/session-53/redemo/run \\
        --out eval/reports/session-53/redemo/census \\
        --cookie-jar /path/to/km_cookie.txt

Without ``--cookie-jar`` the FR-R4(a) chunk-view leg is SKIPPED and said so in the
report (the endpoint is auth-gated); ``--no-db`` skips every DB-backed leg. Missing
rows degrade to a recorded gap, never to a silent pass — a partial run censuses fine.

Exits 2 when the run directory holds no usable records, 3 when a DB leg failed (the
markdown is still written, with the failure recorded).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import statistics
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from km.common.spanmap import read_canon_file

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_DERIVED = Path("/srv/km/derived")
DEFAULT_BASE = "http://127.0.0.1:8080"

#: Deep-sample seed and size — pre-registered in contract §R5 FR-R4(b).
SAMPLE_SEED = 53
SAMPLE_N = 10
SAMPLE_MIN_PER_FORMAT = 1
SAMPLE_MIN_PER_LANGUAGE = 3

#: post_checks.py:37 / :33 — the pinned answer-side anchors.
TENSION_CALLOUT_PREFIX = "> ⚖ **Conflicting sources:**"
FLAG_NOTE = "> ⚠ Some statements were removed because they lacked resolvable citations."
#: post_checks._render_pole_bullet: "> - **<value>** — <source>, authority tier <t>[, <date>] [[claim:<id>]]"
_POLE_BULLET_RE = re.compile(r"^> - \*\*(?P<value>.+?)\*\* — .*?authority tier .*?\[\[claim:", re.M)
_BARE_POLE_RE = re.compile(r"^> - \[\[claim:", re.M)

#: Contract §R3: the six queries verified to name no resolvable entity.
NE_QIDS = ("s53-07", "s53-08", "s53-09", "s53-20", "s53-22", "s53-24")

#: Contract §R3: the cross-lingual subset and its PRE-NAMED expected carrier documents
#: (a trailing ``*`` is a filename prefix). The observation is per-citation language
#: attribution — counts and hit/miss, never a recall number.
CROSSING_EXPECTED: dict[str, tuple[str, ...]] = {
    "s53-06": ("seismo_ru_spitakskoe_zemletryasenie.html",),
    "s53-09": ("crypto_ru_aes-wikipedia.html",),
    "s53-15": ("energy_ru_lng-oversupply-fief.html", "energy_ru_lng-market-q3-2025-seala.html"),
    "s53-28": ("robotics_en_*",),
    "s53-29": ("crypto_en_aes-fips197.pdf",),
    "s53-30": ("aiinference_*",),
}

#: FR-R6: the August key set (dossier §5, `s3-audits.md:24–32`) PLUS the two additive
#: OI-217 keys the S53 run must also carry (`trace.py:127–128`).
EXPECTED_KEYS: dict[str, frozenset[str]] = {
    "trace": frozenset({"query", "query_language", "router", "stages", "selected", "answer_id"}),
    "router": frozenset(
        {"path", "classified_mode", "normalized_query", "query_language", "signals"}
    ),
    "router.signals": frozenset(
        {"path", "patterns", "matched_by", "probe_hits", "query_language", "normalized_query"}
    ),
    "stages": frozenset(
        {
            "arms",
            "fusion",
            "rerank",
            "cutoff",
            "ef_search",
            "iterative_scan",
            "timings_ms",
            "fusion_params",
            "answer_timings",
            "rerank_query",
            "rerank_query_language",
            # Session 111 lane rr: WHICH reranker scored the trace (engine-reported root,
            # profile, template id + sha, max_model_len, per-root tau + query_mode).
            "rerank_model",
        }
    ),
    "stages.arms": frozenset({"fts", "dense_text", "dense_visual"}),
    "stages.cutoff": frozenset({"tau", "keep_top", "kept"}),
    "stages.timings_ms": frozenset(
        {"fts", "dense_text", "dense_visual", "embed", "fuse", "rerank"}
    ),
}

#: Session 112 lane KT (redesign row 4, DARK): keys a LEVER-ON trace adds — ``stages.selection`` (document-first
#: selection: its ceiling + admission order) and ``stages.claim_table`` (the claim-table tier). ADMITTED, never
#: required: a lever-off trace lacks both and still reads "no delta", and a lever-on trace is not a key-set deviation.
#: Under document-first ``stages.cutoff.keep_top`` records the CEILING, so the structural census names the cut from
#: ``stages.selection`` (``selection_cut``) instead of letting ``cutoff.keep_top`` read as a head cap.
OPTIONAL_KEYS: dict[str, frozenset[str]] = {"stages": frozenset({"selection", "claim_table"})}

#: Keys of the persisted trace ROW that are row identity, not the FR-R6 payload.
TRACE_IDENTITY_KEYS = frozenset({"trace_id", "user_id", "ts"})

#: `stages.timings_ms` order for the server-funnel table.
FUNNEL_STAGES = ("embed", "dense_text", "dense_visual", "fts", "fuse", "rerank")

ENVIRONMENT_STANZA = """<!-- CONTROLLER: fill this stanza before publishing (NFR-4 requires it). -->
| field | value |
|---|---|
| host | agentkm (Ubuntu 24.04 LXC, 20 GiB / 16 cores) |
| model plane | gpu-host.local — RETRIEVAL set (km-generate, km-rerank, km-embed-{text,visual}-retrieval) |
| corpus census | TODO — `km status` documents / chunks / claims / entities |
| pinned configuration | TODO — τ, rerank_keep_top, below_cutoff_top, hnsw.ef_search, dense_top_k_{text,visual}, rerank_translate_query |
| driver + wire posture | `eval/tools/session32_ask_driver.py`, sequential, one run per unique query, real wire through km-api |
| km-api processes | TODO — single process? (`systemctl status km-api`) |
| `ask_max_concurrent` | TODO — expected 2, untouched |
| run window (UTC) | {window} |
"""


# ---------------------------------------------------------------------------
# records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Cite:
    """One citation off an /ask `final` frame."""

    qid: str
    cite_id: int
    kind: str
    ref_id: str
    title: str
    source_type: str | None
    language: str | None
    #: OI-509 residual (session 114 lane L-FIX): a claim_row cite's OWN span off the wire (``api/ask.py``
    #: ``_cite_payload``: claim_id + the claim's canonical char_start/char_end). None on every other kind.
    claim_id: str | None = None
    char_start: int | None = None
    char_end: int | None = None


@dataclass
class Record:
    """One driver per-query record (`<out-dir>/<qid>.json`)."""

    qid: str
    path: Path
    raw: dict[str, Any]

    @property
    def intent(self) -> str:
        return str(self.raw.get("intent") or "?")

    @property
    def language(self) -> str:
        return str(self.raw.get("language") or "?")

    @property
    def tension(self) -> str | None:
        t = self.raw.get("tension")
        return str(t) if t else None

    @property
    def ok(self) -> bool:
        return bool(self.raw.get("ok"))

    @property
    def markdown(self) -> str:
        return str(self.raw.get("answer_markdown") or "")

    @property
    def trace_id(self) -> str | None:
        t = self.raw.get("trace_id")
        return str(t) if t else None

    @property
    def answer_id(self) -> str | None:
        a = self.raw.get("answer_id")
        return str(a) if a else None

    def cites(self) -> list[Cite]:
        out: list[Cite] = []
        for c in self.raw.get("citations") or []:
            out.append(
                Cite(
                    qid=self.qid,
                    cite_id=int(c.get("cite_id", 0)),
                    kind=str(c.get("kind", "")),
                    ref_id=str(c.get("ref_id", "")),
                    title=str(c.get("title") or ""),
                    source_type=(str(c["source_type"]) if c.get("source_type") else None),
                    language=(str(c["language"]) if c.get("language") else None),
                    **(_row_span_fields(c) if c.get("kind") == "claim_row" else {}),
                )
            )
        return out


def _row_span_fields(c: dict[str, Any]) -> dict[str, Any]:
    """The claim span a claim_row wire citation carries (OI-509 residual) — ints or None, never guessed."""

    def _int(v: Any) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) else None

    cid = c.get("claim_id")
    return {
        "claim_id": str(cid) if cid else None,
        "char_start": _int(c.get("char_start")),
        "char_end": _int(c.get("char_end")),
    }


def load_records(run_dir: Path, limit: int | None) -> list[Record]:
    records: list[Record] = []
    for path in sorted(run_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"WARNING: skipping {path}: {exc}", file=sys.stderr)
            continue
        if not isinstance(raw, dict) or "qid" not in raw:
            continue
        records.append(Record(qid=str(raw["qid"]), path=path, raw=raw))
    records.sort(key=lambda r: r.qid)
    if limit is not None:
        records = records[:limit]
    return records


# ---------------------------------------------------------------------------
# database (OI-201: READ ONLY, statement_timeout, id-bounded, no vector columns)
# ---------------------------------------------------------------------------


@dataclass
class DbFacts:
    """Everything read from live `km`, or the reason it could not be read."""

    dsn_name: str = ""
    error: str = ""
    traces: dict[str, dict[str, Any]] = field(default_factory=dict)
    answers: dict[str, dict[str, Any]] = field(default_factory=dict)
    chunks: dict[str, dict[str, Any]] = field(default_factory=dict)
    pages: set[str] = field(default_factory=set)
    degradations: list[dict[str, Any]] = field(default_factory=list)
    #: OI-509 residual: the claim-store rows of the run's claim_row cites (claim_id, chunk_id, offsets, quote). The
    #: quote stays in memory — leg (d) writes ids, verdicts and counts only.
    claims: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return not self.error


def _batched(items: list[str], size: int = 100) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def read_db(
    dsn: str,
    trace_ids: list[str],
    answer_ids: list[str],
    chunk_ids: list[str],
    page_ids: list[str],
    window: tuple[str, str] | None,
    claim_ids: list[str] | None = None,
) -> DbFacts:
    """One bounded READ ONLY transaction per statement batch (OI-201)."""
    import sqlalchemy as sa

    url = dsn if "+psycopg" in dsn else dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    facts = DbFacts(dsn_name=url.rsplit("/", 1)[-1])
    engine = sa.create_engine(url)

    def run(sql: str, params: dict[str, Any]) -> list[Any]:
        stmt = sa.text(sql)
        for key, value in params.items():
            if isinstance(value, list):
                stmt = stmt.bindparams(sa.bindparam(key, expanding=True))
        with engine.connect() as conn, conn.begin():
            conn.execute(sa.text("SET TRANSACTION READ ONLY"))
            conn.execute(sa.text("SET LOCAL statement_timeout = '10s'"))
            conn.execute(sa.text("SET LOCAL work_mem = '32MB'"))
            return list(conn.execute(stmt, params).mappings())

    try:
        for batch in _batched(trace_ids):
            for row in run(
                "SELECT trace_id, user_id, ts, query, query_language, router, stages,"
                "       selected, answer_id"
                "  FROM km.retrieval_traces WHERE trace_id IN :ids",
                {"ids": batch},
            ):
                facts.traces[str(row["trace_id"])] = dict(row)
        for batch in _batched(answer_ids):
            for row in run(
                "SELECT answer_id, trace_id, composer_version, post_check, answer_language,"
                "       tensions_rendered, created_at, markdown"
                "  FROM km.answers WHERE answer_id IN :ids",
                {"ids": batch},
            ):
                facts.answers[str(row["answer_id"])] = dict(row)
        for batch in _batched(chunk_ids):
            # Never selects `embedding`/`embedding_v` (OI-201).
            for row in run(
                "SELECT c.chunk_id, c.doc_id, c.kind, c.char_start, c.char_end, c.text, c.language,"
                "       c.retrievable, d.sha256, d.filename, d.ext, d.source_type,"
                "       d.language AS doc_language, d.status"
                "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                " WHERE c.chunk_id IN :ids",
                {"ids": batch},
            ):
                facts.chunks[str(row["chunk_id"])] = dict(row)
        for batch in _batched(sorted(set(claim_ids or []))):
            # OI-509 residual: primary-key bounded; no vector column.
            for row in run(
                "SELECT claim_id, chunk_id, doc_id, char_start, char_end, quote"
                " FROM km.claims WHERE claim_id IN :ids",
                {"ids": batch},
            ):
                facts.claims[str(row["claim_id"])] = dict(row)
        for batch in _batched(page_ids):
            for row in run("SELECT page_id FROM km.pages WHERE page_id IN :ids", {"ids": batch}):
                facts.pages.add(str(row["page_id"]))
        if window is not None:
            for row in run(
                "SELECT id, ts, class, plane, severity, subject_type, subject_id, oi, detail"
                "  FROM km.degradations WHERE ts >= :t0 AND ts <= :t1"
                " ORDER BY ts LIMIT 500",
                {"t0": window[0], "t1": window[1]},
            ):
                facts.degradations.append(dict(row))
    except Exception as exc:  # noqa: BLE001 — a DB gap is recorded, never fatal
        facts.error = f"{type(exc).__name__}: {exc}"
    finally:
        engine.dispose()
    return facts


# ---------------------------------------------------------------------------
# HTTP (the FR-R4(a) wire leg)
# ---------------------------------------------------------------------------


def session_cookie(cookie_jar: Path) -> str:
    """Read the `km_session` cookie out of a curl cookie jar (driver `:52–58`)."""
    for line in cookie_jar.read_text().splitlines():
        if "km_session" in line and (not line.startswith("#") or line.startswith("#HttpOnly_")):
            return line.split()[-1]
    raise SystemExit(f"no km_session cookie in {cookie_jar}")


def fetch_chunk_views(base: str, cookie: str, chunk_ids: list[str]) -> dict[str, dict[str, Any]]:
    """`GET /chunks/{id}/view` for every unique cited chunk (auth-gated endpoint)."""
    import httpx

    out: dict[str, dict[str, Any]] = {}
    with httpx.Client(cookies={"km_session": cookie}, timeout=60) as client:
        for cid in chunk_ids:
            try:
                resp = client.get(f"{base}/chunks/{cid}/view")
            except Exception as exc:  # noqa: BLE001 — one bad fetch is a recorded row
                out[cid] = {"http_status": None, "error": f"{type(exc).__name__}: {exc}"}
                continue
            entry: dict[str, Any] = {"http_status": resp.status_code}
            if resp.status_code == 200:
                try:
                    entry["payload"] = resp.json()
                except ValueError as exc:
                    entry["error"] = f"non-JSON body: {exc}"
            else:
                entry["error"] = resp.text[:300]
            out[cid] = entry
    return out


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def pct(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile (no interpolation) — stated in the report."""
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return ordered[idx]


def median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def fmt(value: float | None, digits: int = 2) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def matches_carrier(filename: str, pattern: str) -> bool:
    return filename.startswith(pattern[:-1]) if pattern.endswith("*") else filename == pattern


def filename_language(filename: str) -> str | None:
    """The `_ru_` / `_en_` infix the corpus-A filenames carry, when present."""
    for lang in ("ru", "en", "de"):
        if f"_{lang}_" in filename:
            return lang
    return None


def md_table(header: list[str], rows: list[list[str]], align: str = "") -> list[str]:
    sep = align or "|".join(["---"] * len(header))
    return ["| " + " | ".join(header) + " |", "|" + sep + "|"] + [
        "| " + " | ".join(r) + " |" for r in rows
    ]


def post_check_of(rec: Record, db: DbFacts) -> dict[str, Any]:
    aid = rec.answer_id
    if aid and aid in db.answers:
        pc = db.answers[aid].get("post_check")
        if isinstance(pc, dict):
            return pc
    return {}


def citation_ok_of(pc: dict[str, Any]) -> bool | None:
    """Synthesis persists `citation_ok`; the point path persists `ok` (`ask.py:600`)."""
    for key in ("citation_ok", "ok"):
        if key in pc:
            return bool(pc[key])
    return None


# ---------------------------------------------------------------------------
# FR-R1
# ---------------------------------------------------------------------------


def census_fr_r1(records: list[Record], db: DbFacts) -> tuple[dict[str, Any], list[str]]:
    out: list[str] = ["# FR-R1 — bilingual query handling + answer language", ""]
    out.append(
        "Scored leg WAIVED (D-IMPL-209 §13(i)): the session-33 100-query recall reading and "
        "OI-217's 340-query lever measurement bind the retired 616-doc corpus and are NOT "
        "quoted as corpus-A evidence. Crossing below is an OBSERVATION, never a recall number "
        "(corpus A carries 0 twin pairs)."
    )
    out.append("")

    # --- answer language ----------------------------------------------------
    rows: list[list[str]] = []
    equal = total = 0
    coerced: list[list[str]] = []
    for rec in records:
        trace = db.traces.get(rec.trace_id or "", {})
        ans = db.answers.get(rec.answer_id or "", {})
        qlang = str(trace.get("query_language") or rec.raw.get("query_language") or "?")
        alang = str(ans.get("answer_language") or "—")
        if qlang in ("mixed", "und"):
            # The coercion applies ONLY on the empty-selection branches (`ask.py:304–306`,
            # `:362–364`: `lang = "ru" if query_language == "ru" else "en"` → EN for
            # mixed/und). Off those branches `answer_language = result.query_language`
            # (`ask.py:287`), so a mixed/und row legitimately persists 'mixed'/'und'.
            empty_sel = bool(post_check_of(rec, db).get("empty_selection"))
            expected = "en" if empty_sel else qlang
            verdict = (
                ("OK (coercion rule)" if alang == expected else "MISMATCH")
                if empty_sel
                else ("OK (`ask.py:287` passthrough)" if alang == expected else "MISMATCH")
            )
            coerced.append(
                [
                    rec.qid,
                    rec.language,
                    qlang,
                    alang,
                    "yes" if empty_sel else "no",
                    expected,
                    verdict,
                ]
            )
            continue
        total += 1
        same = alang == qlang
        equal += int(same)
        rows.append([rec.qid, rec.intent, rec.language, qlang, alang, "✓" if same else "**✗**"])
    out.append("## Answer-language clause")
    out.append("")
    out.append(f"**{equal}/{total}** rows with `answer_language == query_language`.")
    out.append("")
    out.extend(
        md_table(["qid", "intent", "declared", "query_language", "answer_language", "="], rows)
    )
    out.append("")
    if coerced:
        out.append(
            "### `mixed`/`und` rows — graded SEPARATELY (contract §R3 language-detection rule)"
        )
        out.append("")
        out.extend(
            md_table(
                [
                    "qid",
                    "declared",
                    "query_language",
                    "answer_language",
                    "empty selection",
                    "expected",
                    "verdict",
                ],
                coerced,
            )
        )
        out.append("")
        out.append(
            "These rows are excluded from the N/N equality count above and are not defects: the "
            "detector (`qlang.py:42–62`) read the query as `mixed`/`und`, and the answer language "
            "follows `ask.py:287` off the empty-selection branches, the coercion rule on them."
        )
        out.append("")
    else:
        out.append("No `mixed`/`und` query language detected — the coercion rule never applied.")
        out.append("")

    # --- crossing observation ----------------------------------------------
    out.append("## Crossing observation — the pre-registered 6-query subset")
    out.append("")
    out.append(
        "Per-citation attribution: `kind:'chunk'` cite → `chunks.doc_id` → "
        "`documents.language` (filename `_ru_`/`_en_` infix as corroboration). "
        "German (`foreign`) documents are outside policy scope and are recorded as "
        "observations only."
    )
    out.append("")
    crossing: dict[str, Any] = {}
    crows: list[list[str]] = []
    for qid, expected in CROSSING_EXPECTED.items():
        rec = next((r for r in records if r.qid == qid), None)
        if rec is None:
            crows.append([qid, "—", "—", "—", "—", "—", "record absent"])
            crossing[qid] = {"present": False}
            continue
        qlang = str(
            db.traces.get(rec.trace_id or "", {}).get("query_language")
            or rec.raw.get("query_language")
            or rec.language
        )
        chunk_cites = [c for c in rec.cites() if c.kind == "chunk"]
        same = opp = other = 0
        seen_files: list[str] = []
        dist: Counter[str] = Counter()
        for c in chunk_cites:
            row = db.chunks.get(c.ref_id)
            fname = str(row["filename"]) if row else c.title
            dlang = (
                str(row["doc_language"])
                if row and row.get("doc_language")
                else (filename_language(fname) or (c.language or "?"))
            )
            seen_files.append(fname)
            dist[dlang] += 1
            if dlang == qlang:
                same += 1
            elif dlang in ("ru", "en"):
                opp += 1
            else:
                other += 1
        hits = [(pat, any(matches_carrier(f, pat) for f in seen_files)) for pat in expected]
        crossing[qid] = {
            "query_language": qlang,
            "chunk_cites": len(chunk_cites),
            "same_language": same,
            "opposite_language": opp,
            "out_of_scope_language": other,
            "expected_carriers": {pat: hit for pat, hit in hits},
            "cited_document_languages": dict(dist),
            "cited_files": sorted(set(seen_files)),
        }
        # A `mixed`/`und` query has no single "opposite" language, so the same/opposite
        # split is not meaningful for it — the per-document language distribution is.
        meaningful = qlang in ("ru", "en")
        crows.append(
            [
                qid,
                qlang,
                str(len(chunk_cites)),
                str(same) if meaningful else "n/a",
                f"**{opp}**" if meaningful else "n/a",
                ", ".join(f"{k}={v}" for k, v in sorted(dist.items())) or "—",
                ", ".join(f"`{p}` {'HIT' if h else 'MISS'}" for p, h in hits),
            ]
        )
    out.extend(
        md_table(
            [
                "qid",
                "q-lang",
                "chunk cites",
                "same-lang",
                "opposite-lang",
                "cited doc languages",
                "expected carriers",
            ],
            crows,
        )
    )
    out.append("")
    if any(
        isinstance(v, dict) and v.get("query_language") not in ("ru", "en")
        for v in crossing.values()
    ):
        out.append(
            "⚠ A subset query detected as `mixed`/`und` has no single opposite language: its "
            "same/opposite cells read `n/a` and the observation is the language distribution "
            "column (recorded, not scored)."
        )
        out.append("")
    if any(v.get("out_of_scope_language") for v in crossing.values() if isinstance(v, dict)):
        out.append(
            "⚠ One or more citations resolve to a document whose language is neither `ru` nor "
            "`en` (DE / `foreign` / `und`) — recorded as an observation outside policy scope."
        )
        out.append("")

    # --- lever B ------------------------------------------------------------
    out.append("## OI-217 lever B (`rerank_translate_query='ru'`) — trace evidence only")
    out.append("")
    out.append(
        "A SUCCESSFUL translation has no `/ask` surface (dossier §11.6): the only evidence is "
        "`stages.rerank_query{,_language}`. Lever FIRED ⇔ `rerank_query_language` is non-null "
        "(`hybrid.py:259`, `rerank_translate.py:81`)."
    )
    out.append("")
    lrows: list[list[str]] = []
    fired_ru = ru_total = fired_en = en_total = 0
    for rec in records:
        trace = db.traces.get(rec.trace_id or "")
        if trace is None:
            lrows.append([rec.qid, rec.language, "—", "—", "trace absent"])
            continue
        stages = trace.get("stages") or {}
        rq = str(stages.get("rerank_query") or "")
        rql = stages.get("rerank_query_language")
        nq = str((trace.get("router") or {}).get("normalized_query") or "")
        qlang = str(trace.get("query_language") or "?")
        fired = rql is not None
        if qlang == "ru":
            ru_total += 1
            fired_ru += int(fired)
        elif qlang == "en":
            en_total += 1
            fired_en += int(fired)
        lrows.append(
            [
                rec.qid,
                qlang,
                str(rql) if rql is not None else "null",
                "FIRED" if fired else "not fired",
                "rerank_query ≠ normalized_query" if rq != nq else "rerank_query == normalized",
            ]
        )
    out.append(
        f"Lever fired on **{fired_ru}/{ru_total}** RU traces and **{fired_en}/{en_total}** EN traces "
        "(expected: all RU, no EN)."
    )
    out.append("")
    out.extend(
        md_table(["qid", "query_language", "rerank_query_language", "lever", "rerank query"], lrows)
    )
    out.append("")

    return (
        {
            "answer_language": {"equal": equal, "total": total, "rows": rows, "coerced": coerced},
            "crossing": crossing,
            "lever_b": {
                "ru_fired": fired_ru,
                "ru_total": ru_total,
                "en_fired": fired_en,
                "en_total": en_total,
                "rows": lrows,
            },
        },
        out,
    )


# ---------------------------------------------------------------------------
# FR-R2
# ---------------------------------------------------------------------------


def census_fr_r2(records: list[Record], db: DbFacts) -> tuple[dict[str, Any], list[str]]:
    out: list[str] = ["# FR-R2 — the point path always runs; synthesis adds on", ""]
    rows: list[list[str]] = []
    structural: dict[str, Any] = {}
    ok_count = 0
    for rec in records:
        trace = db.traces.get(rec.trace_id or "")
        if trace is None:
            rows.append([rec.qid, "—", "—", "—", "—", "—", "**trace absent**"])
            structural[rec.qid] = {"trace": False}
            continue
        stages = trace.get("stages") or {}
        arms = stages.get("arms") or {}
        cutoff = stages.get("cutoff") or {}
        selected = trace.get("selected") or []
        n_chunk_sel = sum(1 for s in selected if s.get("kind") is None or s.get("kind") == "chunk")
        three_arms = set(EXPECTED_KEYS["stages.arms"]) <= set(arms)
        cutoff_ok = set(EXPECTED_KEYS["stages.cutoff"]) <= set(cutoff)
        n_rerank = len(stages.get("rerank") or [])
        n_fused = len(stages.get("fusion") or [])
        row_ok = three_arms and cutoff_ok and n_rerank > 0 and n_fused > 0 and n_chunk_sel >= 1
        ok_count += int(row_ok)
        structural[rec.qid] = {
            "three_arms": three_arms,
            "arm_depths": {k: len(v) for k, v in arms.items()},
            "fused": n_fused,
            "rerank_rows": n_rerank,
            "cutoff": cutoff,
            **_selection_cut(stages),
            "selected_chunks": n_chunk_sel,
            "selected_pages": sum(1 for s in selected if s.get("kind") == "page"),
            "selected_tensions": sum(1 for s in selected if s.get("kind") == "tension"),
            "pass": row_ok,
        }
        rows.append(
            [
                rec.qid,
                "✓" if three_arms else "**✗**",
                str(n_fused),
                str(n_rerank),
                "✓" if cutoff_ok else "**✗**",
                str(n_chunk_sel),
                "✓" if row_ok else "**✗**",
            ]
        )
    out.append(
        f"Structural census: **{ok_count}/{len(records)}** traces carry three arms, a fused list, "
        "rerank rows, a `cutoff` record and ≥1 selected chunk."
    )
    out.append("")
    out.extend(
        md_table(
            ["qid", "3 arms", "fused", "rerank rows", "cutoff", "selected chunks", "pass"], rows
        )
    )
    out.append("")

    # --- cross-tab ----------------------------------------------------------
    tab: Counter[tuple[str, str]] = Counter()
    for rec in records:
        trace = db.traces.get(rec.trace_id or "")
        if trace is None:
            continue
        router = trace.get("router") or {}
        tab[(str(router.get("path")), str(router.get("classified_mode")))] += 1
    out.append("## `router.path` × `router.classified_mode`")
    out.append("")
    out.extend(
        md_table(
            ["executed path", "classified_mode", "n"],
            [[p, c, str(n)] for (p, c), n in sorted(tab.items())],
        )
    )
    out.append("")

    # --- NE queries ---------------------------------------------------------
    out.append("## The six NE queries (no resolvable entity)")
    out.append("")
    out.append(
        "`path='point'` with `classified_mode='point'` = a genuine point CLASSIFICATION (the "
        "FR-R2 branch evidence). `path='point'` with `classified_mode='point+synthesis'` = a "
        "DOWNGRADE (`trace.py:157–168`) and is reported separately, never as the same evidence."
    )
    out.append("")
    ne_rows: list[list[str]] = []
    ne_summary = Counter()
    for qid in NE_QIDS:
        rec = next((r for r in records if r.qid == qid), None)
        trace = db.traces.get(rec.trace_id or "") if rec else None
        if rec is None or trace is None:
            ne_rows.append([qid, "—", "—", "—", "record/trace absent"])
            ne_summary["absent"] += 1
            continue
        router = trace.get("router") or {}
        path = str(router.get("path"))
        mode = str(router.get("classified_mode"))
        probe_hits = (router.get("signals") or {}).get("probe_hits")
        if path == "point" and mode == "point":
            verdict = "point CLASSIFICATION"
        elif path == "point":
            verdict = "DOWNGRADE"
        else:
            verdict = "point+synthesis executed"
        ne_summary[verdict] += 1
        ne_rows.append([qid, path, mode, json.dumps(probe_hits, ensure_ascii=False)[:60], verdict])
    out.extend(md_table(["qid", "path", "classified_mode", "probe_hits", "outcome"], ne_rows))
    out.append("")
    if not ne_summary.get("point CLASSIFICATION") and not ne_summary.get("DOWNGRADE"):
        out.append(
            "**Finding:** zero of the NE queries produced `path='point'` — FR-R2's point-only "
            "branch is reported query-set-unreachable again (contract §R3), not silently absorbed."
        )
        out.append("")

    # --- degradations -------------------------------------------------------
    out.append("## `km.degradations` in the run window")
    out.append("")
    if not db.available:
        out.append(f"_Not read: {db.error}_")
    elif not db.degradations:
        out.append("**0 rows** in the window.")
    else:
        out.append(f"**{len(db.degradations)} row(s)** — a finding, not a failure (contract §R5).")
        out.append("")
        out.extend(
            md_table(
                ["ts", "class", "plane", "severity", "subject", "oi"],
                [
                    [
                        str(d["ts"]),
                        str(d["class"]),
                        str(d["plane"]),
                        str(d["severity"]),
                        f"{d['subject_type']}:{d['subject_id']}",
                        str(d.get("oi") or ""),
                    ]
                    for d in db.degradations
                ],
            )
        )
    out.append("")
    return (
        {
            "structural": structural,
            "structural_pass": ok_count,
            "structural_total": len(records),
            "path_cross_tab": {f"{p}|{c}": n for (p, c), n in tab.items()},
            "ne_queries": ne_rows,
            "ne_summary": dict(ne_summary),
            "degradations": [{k: str(v) for k, v in d.items()} for d in db.degradations],
        },
        out,
    )


# ---------------------------------------------------------------------------
# FR-R4
# ---------------------------------------------------------------------------


def _pick_deep_sample(chunk_cites: list[Cite], db: DbFacts) -> tuple[list[Cite], dict[str, Any]]:
    """Seeded shuffle (seed 53) of ALL chunk citations, walked with quotas (review F11).

    Quotas: ≥1 per source format PRESENT among the run's chunk citations and ≥3 per
    POLICY language present ({ru, en} — the two languages the contract names; a chunk
    whose own detected language is `mixed`/`und` is attributed to its document's language
    when that is ru/en, and otherwise carries no language quota). Each quota is reserved
    by the FIRST candidate in the shuffled order that carries it (formats then languages,
    each key sorted), and the remaining slots are filled by walking the same shuffled
    order — so the pick is a pure function of the seed and a scarce format appearing late
    cannot lose its slot. A chunk already sampled is skipped (a second citation of the
    same chunk adds no byte-exactness evidence). Quotas the pool cannot satisfy are
    RECORDED in the plan, never silently dropped.
    """
    # VISUAL chunks are excluded from the byte-exact pool BY CONSTRUCTION, not by
    # convenience: a `kind='visual'` chunk stores the VLM figure description while its
    # canon span holds the `[[FIGURE …]]` placeholder (`km.ingest.pagetext`), so the
    # canon-slice identity the sample tests does not apply to them. The exclusion is
    # counted and reported.
    excluded_visual = [
        c for c in chunk_cites if (db.chunks.get(c.ref_id) or {}).get("kind") == "visual"
    ]
    visual_ids = {c.ref_id for c in excluded_visual}
    pool = [c for c in chunk_cites if c.ref_id not in visual_ids]
    random.Random(SAMPLE_SEED).shuffle(pool)

    def fmt_of(c: Cite) -> str:
        row = db.chunks.get(c.ref_id)
        return str(row["ext"]) if row and row.get("ext") else "?"

    def lang_of(c: Cite) -> str:
        row = db.chunks.get(c.ref_id)
        for value in (
            str(row["language"]) if row and row.get("language") else "",
            str(row["doc_language"]) if row and row.get("doc_language") else "",
            c.language or "",
        ):
            if value in ("ru", "en"):
                return value
        return str(row["language"]) if row and row.get("language") else (c.language or "?")

    formats = {fmt_of(c) for c in pool}
    languages = {lang_of(c) for c in pool}
    need_fmt = {f: SAMPLE_MIN_PER_FORMAT for f in formats}
    need_lang = {ln: SAMPLE_MIN_PER_LANGUAGE for ln in languages if ln in ("ru", "en")}

    taken: list[Cite] = []
    seen: set[str] = set()

    def take(cand: Cite) -> None:
        taken.append(cand)
        seen.add(cand.ref_id)
        f, ln = fmt_of(cand), lang_of(cand)
        if need_fmt.get(f):
            need_fmt[f] -= 1
        if need_lang.get(ln):
            need_lang[ln] -= 1

    # Pass 1 — QUOTA RESERVATION, in a fixed key order (formats then languages, each
    # sorted), each need filled by the FIRST candidate in the shuffled order that carries
    # it. A greedy single walk cannot guarantee the quotas (a scarce format appearing late
    # loses its slot), so the reservation is explicit — still a pure function of the seed.
    for key_kind, keys in (("fmt", sorted(need_fmt)), ("lang", sorted(need_lang))):
        for key in keys:
            need = need_fmt if key_kind == "fmt" else need_lang
            of = fmt_of if key_kind == "fmt" else lang_of
            while need.get(key, 0) > 0 and len(taken) < SAMPLE_N:
                cand = next(
                    (c for c in pool if c.ref_id not in seen and of(c) == key),
                    None,
                )
                if cand is None:  # pool cannot satisfy this quota — recorded below
                    break
                take(cand)
    # Pass 2 — fill the remaining slots in the shuffled order.
    for cand in pool:
        if len(taken) >= SAMPLE_N:
            break
        if cand.ref_id in seen:
            continue
        take(cand)
    plan = {
        "seed": SAMPLE_SEED,
        "n_requested": SAMPLE_N,
        "pool_size": len(pool),
        "distinct_chunks_in_pool": len({c.ref_id for c in pool}),
        "excluded_visual_citations": len(excluded_visual),
        "excluded_visual_chunks": len(visual_ids),
        "formats_present": sorted(formats),
        "languages_present": sorted(languages),
        "quota_languages": sorted(need_lang),
        "unmet_format_quota": {k: v for k, v in need_fmt.items() if v},
        "unmet_language_quota": {k: v for k, v in need_lang.items() if v},
    }
    return taken, plan


def _claim_row_span_leg(
    row_cites: list[Cite], db: DbFacts, derived: Path
) -> tuple[dict[str, Any], list[str]]:
    """FR-R4 leg (d), OI-509 residual (session 114 lane L-FIX): each claim_row cite's OWN span.

    Per row: the wire span must be the claim store's (claim id resolves, stored chunk == the cited holding chunk,
    stored offsets == wire offsets), non-empty, inside the holding chunk's stored bounds, and carry the stored quote in
    every readable frame — the canonical text (``<derived>/canon/<sha>.txt``; not for a visual chunk) and the stored
    chunk text in the chunk frame — both through :func:`km.claims.grounding.ground_claim`, the write path's predicate.
    Writes ids, verdicts and counts only: the quote never leaves memory (LANE-RULES 9).
    """
    from km.claims.grounding import ground_claim

    res: dict[str, Any] = {
        "rows": len(row_cites),
        "ok": 0,
        "failed": 0,
        "unverified": 0,
        "store_mismatch": 0,
        "empty": 0,
        "outside_chunk": 0,
        "quote_mismatch_canon": 0,
        "quote_mismatch_chunk": 0,
        "unverified_reasons": {},
        "failed_claim_ids": [],
    }
    canon_cache: dict[str, str | None] = {}

    def unverified(reason: str) -> None:
        res["unverified"] += 1
        res["unverified_reasons"][reason] = res["unverified_reasons"].get(reason, 0) + 1

    def failed(c: Cite, *reasons: str) -> None:
        res["failed"] += 1
        for r in reasons:
            res[r] += 1
        res["failed_claim_ids"].append(c.claim_id)

    for c in row_cites:
        if c.claim_id is None or c.char_start is None or c.char_end is None:
            unverified("no claim span on the wire")
            continue
        if not db.available:
            unverified(f"db not read: {db.error}")
            continue
        stored = db.claims.get(c.claim_id)
        if (
            stored is None
            or str(stored["chunk_id"]) != c.ref_id
            or (int(stored["char_start"]), int(stored["char_end"])) != (c.char_start, c.char_end)
        ):
            failed(c, "store_mismatch")
            continue
        cs, ce, quote = c.char_start, c.char_end, str(stored["quote"] or "")
        if (
            cs >= ce or not quote
        ):  # an empty / inverted span or an EMPTY quote (ground_claim's rule; Fable r2 NIT 3)
            failed(c, "empty")
            continue
        chunk = db.chunks.get(c.ref_id)
        if chunk is None:
            unverified("holding chunk not read")
            continue
        chs, che = int(chunk["char_start"]), int(chunk["char_end"])
        if not (chs <= cs and ce <= che):
            failed(c, "outside_chunk")
            continue
        bad: list[str] = []
        if not ground_claim(str(chunk["text"] or ""), cs - chs, ce - chs, quote):
            bad.append("quote_mismatch_chunk")
        sha = str(chunk.get("sha256") or "")
        if sha and chunk.get("kind") != "visual":
            if sha not in canon_cache:
                path = derived / "canon" / f"{sha}.txt"
                canon_cache[sha] = read_canon_file(path) if path.is_file() else None  # OI-641
            canon = canon_cache[sha]
            if canon is not None and not ground_claim(canon, cs, ce, quote):
                bad.append("quote_mismatch_canon")
        if bad:
            failed(c, *bad)
        else:
            res["ok"] += 1
    lines = [
        "## (d) The claim-row span (OI-509 residual)",
        "",
        f"`kind:'claim_row'` cites **{res['rows']}**: span ok **{res['ok']}**, failed **{res['failed']}** "
        f"(store mismatch {res['store_mismatch']}, empty {res['empty']}, outside the holding chunk "
        f"{res['outside_chunk']}, quote mismatch canon {res['quote_mismatch_canon']} / chunk "
        f"{res['quote_mismatch_chunk']}), unverified **{res['unverified']}** {res['unverified_reasons'] or ''}.",
        "",
    ]
    if res["failed_claim_ids"]:
        lines += ["Failed claim ids: " + ", ".join(f"`{i}`" for i in res["failed_claim_ids"]), ""]
    return res, lines


def census_fr_r4(
    records: list[Record],
    db: DbFacts,
    views: dict[str, dict[str, Any]],
    views_note: str,
    derived: Path,
) -> tuple[dict[str, Any], list[str]]:
    out: list[str] = ["# FR-R4 — citations resolve to exact raw spans; post-check census", ""]
    out.append(
        "No comparison to August's rates (contract §0 rule 1): different corpus, different "
        "advisory topology, sanitized composer prose. Absolute census only."
    )
    out.append("")
    all_cites = [c for rec in records for c in rec.cites()]
    chunk_cites = [c for c in all_cites if c.kind == "chunk"]
    page_cites = [c for c in all_cites if c.kind == "page"]
    # OI-509 instrument half (session 113 lane L-FIX): a claim-table ROW cite (redesign row 4, DARK) resolves through
    # the chunk holding its primary claim (``ref_id``) — it joins the resolution leg (a) and is counted apart; the
    # byte-exact deep sample (b) stays chunk-only (a row's text is its claim's quote, not the chunk's). Absent every
    # row, (a) walks exactly the chunk ids it walked before and no new key is written.
    row_cites = [c for c in all_cites if c.kind == "claim_row"]
    unique_chunks = sorted({c.ref_id for c in chunk_cites})
    unique_pages = sorted({c.ref_id for c in page_cites})
    resolve_ids = sorted(set(unique_chunks) | {c.ref_id for c in row_cites})

    # --- (a) resolution -----------------------------------------------------
    out.append("## (a) Mechanical citation resolution, over the wire")
    out.append("")
    out.append(
        f"citations total **{len(all_cites)}** — `kind:'chunk'` **{len(chunk_cites)}** "
        f"({len(unique_chunks)} unique) / `kind:'page'` **{len(page_cites)}** "
        f"({len(unique_pages)} unique)"
        + (
            f" / `kind:'claim_row'` **{len(row_cites)}** (resolved through the chunk holding the claim)."
            if row_cites
            else "."
        )
    )
    out.append("")
    out.append(
        "⚠ `/chunks/{id}/view` returns a ±400-char context excerpt with **excerpt-relative** "
        "offsets (`api/ask.py:348–356`). The test is `0 ≤ char_start ≤ char_end ≤ len(text)` "
        "AND `text[char_start:char_end]` non-blank — **not** the length equality, which fails by "
        "construction."
    )
    out.append("")
    resolve_fail: list[list[str]] = []
    http_ok = in_bounds = non_blank = 0
    if views:
        for cid in resolve_ids:
            entry = views.get(cid)
            if entry is None:
                resolve_fail.append([cid, "—", "not fetched"])
                continue
            if entry.get("http_status") != 200:
                resolve_fail.append(
                    [cid, str(entry.get("http_status")), str(entry.get("error"))[:120]]
                )
                continue
            http_ok += 1
            payload = entry.get("payload") or {}
            text = str(payload.get("text") or "")
            cs = int(payload.get("char_start", -1))
            ce = int(payload.get("char_end", -1))
            if 0 <= cs <= ce <= len(text):
                in_bounds += 1
                if text[cs:ce].strip():
                    non_blank += 1
                else:
                    resolve_fail.append([cid, "200", "span is blank"])
            else:
                resolve_fail.append(
                    [cid, "200", f"offsets out of bounds cs={cs} ce={ce} len={len(text)}"]
                )
        out.extend(
            md_table(
                ["check", "result"],
                [
                    ["unique chunks fetched HTTP 200", f"{http_ok}/{len(resolve_ids)}"],
                    ["excerpt offsets in bounds", f"{in_bounds}/{len(resolve_ids)}"],
                    ["span non-blank", f"{non_blank}/{len(resolve_ids)}"],
                    ["resolution failures", f"**{len(resolve_fail)}**"],
                ],
            )
        )
    else:
        out.append(f"_Chunk-view leg SKIPPED: {views_note}_")
    out.append("")
    page_missing = [p for p in unique_pages if db.available and p not in db.pages]
    if db.available:
        out.append(
            f"Page citations resolving in `km.pages` by unique `page_id`: "
            f"**{len(unique_pages) - len(page_missing)}/{len(unique_pages)}**."
        )
    else:
        out.append(f"_Page-citation leg not read: {db.error}_")
    out.append("")
    if resolve_fail:
        out.extend(md_table(["chunk_id", "http", "failure"], resolve_fail))
        out.append("")
    if page_missing:
        out.append("Missing page ids: " + ", ".join(f"`{p}`" for p in page_missing))
        out.append("")

    # --- (d) claim-row span (OI-509 residual) — written ONLY when a row cite exists ---------------
    row_span: dict[str, Any] | None = None
    if row_cites:
        row_span, span_md = _claim_row_span_leg(row_cites, db, derived)
        out.extend(span_md)

    # --- (b) byte-exact deep sample ----------------------------------------
    out.append("## (b) Byte-exact deep sample (seed 53, n=10)")
    out.append("")
    sample, plan = _pick_deep_sample(chunk_cites, db)
    out.append(
        f"Seeded shuffle (seed {SAMPLE_SEED}) of ALL {plan['pool_size']} TEXT chunk citations "
        f"({plan['excluded_visual_citations']} `kind='visual'` citations excluded — their stored "
        "text is the VLM figure description while the canon span holds the `[[FIGURE …]]` "
        "placeholder, so the canon-slice identity does not apply to them), walked "
        f"taking the first {SAMPLE_N} subject to ≥{SAMPLE_MIN_PER_FORMAT} per source format present "
        f"({', '.join(plan['formats_present'])}) and ≥{SAMPLE_MIN_PER_LANGUAGE} per policy language "
        f"present ({', '.join(plan['quota_languages'])}). Reproducible from the seed alone. "
        f"Chunk languages seen in the pool: {', '.join(plan['languages_present'])} — a chunk "
        "detected `mixed`/`und` is attributed to its document's language when that is ru/en."
    )
    out.append("")
    if plan["unmet_format_quota"] or plan["unmet_language_quota"]:
        out.append(
            f"⚠ Quota not fully satisfiable from the pool — unmet format {plan['unmet_format_quota']}, "
            f"unmet language {plan['unmet_language_quota']} (recorded, not silently dropped)."
        )
        out.append("")
    srows: list[list[str]] = []
    exact = 0
    sample_json: list[dict[str, Any]] = []
    for c in sample:
        row = db.chunks.get(c.ref_id)
        if row is None:
            srows.append([c.qid, c.ref_id[:8], "—", "—", "—", "**chunk row not read**"])
            sample_json.append({"chunk_id": c.ref_id, "verdict": "chunk row not read"})
            continue
        sha = str(row["sha256"])
        canon = derived / "canon" / f"{sha}.txt"
        cs, ce = int(row["char_start"]), int(row["char_end"])
        stored = str(row["text"])
        if not canon.is_file():
            verdict = f"**canon artifact missing** ({canon})"
        else:
            canon_text = read_canon_file(canon)  # verbatim bytes (OI-641)
            slice_ = canon_text[cs:ce]
            if slice_ == stored:
                exact += 1
                verdict = "byte-exact ✓"
            else:
                verdict = f"**MISMATCH** (canon slice {len(slice_)} chars vs stored {len(stored)})"
        srows.append(
            [
                c.qid,
                f"`{c.ref_id[:8]}`",
                str(row["filename"])[:44],
                f"{row['ext']}/{row['language']}",
                f"{cs}–{ce}",
                verdict,
            ]
        )
        sample_json.append(
            {
                "qid": c.qid,
                "cite_id": c.cite_id,
                "chunk_id": c.ref_id,
                "filename": str(row["filename"]),
                "ext": str(row["ext"]),
                "language": str(row["language"]),
                "sha256": sha,
                "char_start": cs,
                "char_end": ce,
                "verdict": srows[-1][-1],
            }
        )
    out.extend(md_table(["qid", "chunk", "document", "fmt/lang", "canon span", "verdict"], srows))
    out.append("")
    out.append(f"**{exact}/{len(sample)}** byte-exact against `{derived}/canon/<sha256>.txt`.")
    out.append("")

    # --- (c) post-check census ---------------------------------------------
    out.append("## (c) Post-check census")
    out.append("")
    shapes: Counter[tuple[str, ...]] = Counter()
    attempt_shapes: Counter[tuple[str, ...]] = Counter()
    for rec in records:
        pc = post_check_of(rec, db)
        if pc:
            shapes[tuple(sorted(pc))] += 1
            for det in pc.get("attempt_details") or []:
                attempt_shapes[tuple(sorted(det))] += 1
    out.append("### Persisted `answers.post_check` shape as FOUND (inspected, not assumed)")
    out.append("")
    if shapes:
        out.extend(
            md_table(
                ["key set", "n answers"],
                [[", ".join(f"`{k}`" for k in keys), str(n)] for keys, n in shapes.most_common()],
            )
        )
        out.append("")
        out.extend(
            md_table(
                ["`attempt_details[]` key set", "n attempts"],
                [
                    [", ".join(f"`{k}`" for k in keys), str(n)]
                    for keys, n in attempt_shapes.most_common()
                ],
            )
        )
    else:
        out.append("_No persisted post_check rows were read._")
    out.append("")
    out.append(
        "⚠ The point path persists the citation verdict as `ok`, the synthesis path as "
        "`citation_ok` (`retrieval/ask.py:600` vs `:825`) — the census reads whichever is present."
    )
    out.append("")

    status_tab: Counter[tuple[str, str, str]] = Counter()
    for rec in records:
        status_tab[(str(rec.raw.get("status") or "—"), rec.intent, rec.language)] += 1
    out.append("### Terminal status × intent × language")
    out.append("")
    out.extend(
        md_table(
            ["status", "intent", "language", "n"],
            [[s, i, ln, str(n)] for (s, i, ln), n in sorted(status_tab.items())],
        )
    )
    out.append("")
    totals = Counter(k[0] for k in status_tab.elements())
    out.append(
        "Totals: "
        + " / ".join(
            f"**{totals.get(s, 0)}** {s}" for s in ("confirmed", "replaced", "flagged", "appended")
        )
        + f" (records censused: {len(records)})."
    )
    out.append("")

    # attempt-1 reason census (OI-212)
    out.append("### Attempt-history census (OI-212 — August could not take this)")
    out.append("")
    a1_rows: list[list[str]] = []
    a1_fail = 0
    reasons: Counter[str] = Counter()
    unresolved_total = 0
    for rec in records:
        pc = post_check_of(rec, db)
        details = pc.get("attempt_details") or []
        if not details:
            continue
        first = details[0]
        cok = first.get("citation_ok")
        why: list[str] = []
        if first.get("unresolved_refs"):
            why.append("unresolved_refs")
        if first.get("uncited_sentences_total"):
            why.append("uncited_sentences")
        if first.get("dialect_markers"):
            why.append("dialect_markers")
        if first.get("tension_ok") is False:
            why.append("tension_coverage")
        if cok is False or why:
            a1_fail += 1
            for w in why or ["unclassified"]:
                reasons[w] += 1
        unresolved_total += len(pc.get("unresolved_refs") or [])
        a1_rows.append(
            [
                rec.qid,
                str(pc.get("attempts")),
                "✓" if cok else "**✗**",
                str(first.get("uncited_sentences_total", 0)),
                str(len(first.get("unresolved_refs") or [])),
                str(len(first.get("dialect_markers") or [])),
                str(first.get("tension_ok")),
                str(rec.raw.get("status")),
            ]
        )
    out.append(
        f"Attempt-1 failed a check on **{a1_fail}/{len(a1_rows)}** answers carrying attempt history; "
        f"reason census: {dict(reasons) or '{}'}."
    )
    out.append("")
    out.extend(
        md_table(
            [
                "qid",
                "attempts",
                "a1 citation_ok",
                "a1 uncited",
                "a1 unresolved",
                "a1 dialect",
                "a1 tension_ok",
                "terminal",
            ],
            a1_rows,
        )
    )
    out.append("")
    out.append(
        f"`unresolved_refs` on the DELIVERED attempt: **{unresolved_total}** across all answers."
    )
    out.append("")

    flagged = [r for r in records if r.raw.get("status") == "flagged"]
    with_note = [r for r in flagged if FLAG_NOTE in r.markdown]
    out.append(
        f"Pinned strip note (`post_checks.FLAG_NOTE`) present on **{len(with_note)}/{len(flagged)}** "
        "`flagged` answers."
    )
    out.append("")
    rejected: list[list[str]] = []
    for rec in records:
        pc = post_check_of(rec, db)
        for det in pc.get("attempt_details") or []:
            for sentence in det.get("uncited_sentences") or []:
                rejected.append(
                    [rec.qid, str(det.get("attempt")), sentence.replace("|", "\\|")[:180]]
                )
    out.append(
        f"### Rejected sentences ({len(rejected)}) — replay these through the live `post_checks` "
        "predicates (contract §R5; the tool records them, the replay is the controller's step)"
    )
    out.append("")
    if rejected:
        out.extend(md_table(["qid", "attempt", "sentence"], rejected))
    else:
        out.append("_None recorded._")
    out.append("")

    citations: dict[str, Any] = {
        "total": len(all_cites),
        "chunk": len(chunk_cites),
        "chunk_unique": len(unique_chunks),
        "page": len(page_cites),
        "page_unique": len(unique_pages),
        "http_200": http_ok,
        "in_bounds": in_bounds,
        "non_blank": non_blank,
        "failures": resolve_fail,
        "page_missing": page_missing,
        "views_note": views_note,
    }
    if row_cites:  # OI-509: only when a row cite exists (byte-identity otherwise)
        citations["claim_row"] = len(row_cites)
        citations["claim_row_holding_chunks_unique"] = len({c.ref_id for c in row_cites})
        citations["claim_row_span"] = row_span
    return (
        {
            "citations": citations,
            "deep_sample": {"plan": plan, "byte_exact": exact, "samples": sample_json},
            "post_check": {
                "shapes": [[list(k), v] for k, v in shapes.most_common()],
                "attempt_detail_shapes": [[list(k), v] for k, v in attempt_shapes.most_common()],
                "status_by_intent_language": {
                    f"{s}|{i}|{ln}": n for (s, i, ln), n in status_tab.items()
                },
                "attempt1_failures": a1_fail,
                "attempt1_reasons": dict(reasons),
                "unresolved_refs_delivered": unresolved_total,
                "flagged": len(flagged),
                "flagged_with_note": len(with_note),
                "rejected_sentences": rejected,
            },
        },
        out,
    )


# ---------------------------------------------------------------------------
# FR-R5
# ---------------------------------------------------------------------------


def census_fr_r5(records: list[Record], db: DbFacts) -> tuple[dict[str, Any], list[str]]:
    out: list[str] = ["# FR-R5 — tension callouts + coverage post-check", ""]
    out.append(
        "Weaknesses restated (contract §R2): no planted-gold corroboration exists on corpus A — "
        "the owner's genuineness ruling is the only ground; no cross-lingual tension exists "
        "(recorded as absence, never manufactured); the mechanical-append branch is recorded if "
        "it fires, never forced."
    )
    out.append("")
    carriers = [r for r in records if r.tension]
    rows: list[list[str]] = []
    per_carrier: dict[str, Any] = {}
    full_shape_any = False
    nonvacuous_synth_any = False
    nonvacuous_path_any = False
    for rec in carriers:
        ans = db.answers.get(rec.answer_id or "", {})
        pc = post_check_of(rec, db)
        trace = db.traces.get(rec.trace_id or "", {})
        rendered = [str(t) for t in (ans.get("tensions_rendered") or [])]
        md = rec.markdown or str(ans.get("markdown") or "")
        prefix = TENSION_CALLOUT_PREFIX in md
        rich_poles = len(_POLE_BULLET_RE.findall(md))
        bare_poles = len(_BARE_POLE_RE.findall(md))
        carrier_hit = any(t.startswith(rec.tension or "~") for t in rendered)
        path = str((trace.get("router") or {}).get("path") or "—")
        selected = trace.get("selected") or []
        n_tension_rows = sum(1 for s in selected if s.get("kind") == "tension")
        nonvacuous = bool(rendered)
        full_shape = prefix and rich_poles >= 2 and carrier_hit
        full_shape_any = full_shape_any or full_shape
        # Contract §R5/review F2 reads "SYNTHESIS carrier" as a synthesis-INTENT carrier
        # (only those were pre-registered to evidence a composer-rendered callout with a
        # non-vacuous coverage check). The looser executed-path reading is reported beside
        # it, never substituted for it.
        if nonvacuous and rec.intent == "synthesis":
            nonvacuous_synth_any = True
        if nonvacuous and path == "point+synthesis":
            nonvacuous_path_any = True
        branch = (
            "mechanical append (point path is never shown tensions — `ask.py:543–545`)"
            if path == "point" and rendered
            else (
                "mechanical append observed"
                if rec.raw.get("status") == "appended"
                else "composer-rendered"
            )
        )
        per_carrier[rec.qid] = {
            "tension": rec.tension,
            "path": path,
            "intent": rec.intent,
            "status": rec.raw.get("status"),
            "callout_prefix": prefix,
            "rich_pole_bullets": rich_poles,
            "bare_pole_bullets": bare_poles,
            "tensions_rendered": rendered,
            "carrier_tension_rendered": carrier_hit,
            "tension_ok": pc.get("tension_ok"),
            "missing_tension_ids": pc.get("missing_tension_ids"),
            "coverage_non_vacuous": nonvacuous,
            "trace_kind_tension_rows": n_tension_rows,
            "branch": branch,
        }
        rows.append(
            [
                rec.qid,
                f"`{rec.tension}`",
                f"{rec.intent}/{path}",
                "✓" if prefix else "✗",
                f"{rich_poles}/{bare_poles}",
                "✓" if carrier_hit else "✗",
                str(len(rendered)),
                str(pc.get("tension_ok")),
                "non-vacuous" if nonvacuous else "**vacuous (0 gathered)**",
                str(n_tension_rows),
                str(rec.raw.get("status")),
            ]
        )
    out.append(f"Carriers censused: **{len(carriers)}** (records carrying a `tension` field).")
    out.append("")
    out.extend(
        md_table(
            [
                "qid",
                "tension",
                "intent/path",
                "⚖ prefix",
                "poles rich/bare",
                "carrier rendered",
                "tensions_rendered",
                "tension_ok",
                "coverage",
                "`kind:'tension'` rows",
                "status",
            ],
            rows,
        )
    )
    out.append("")
    out.append(
        "Coverage vacuity: `tension_coverage_check` runs over the tensions GATHERED for the "
        "answer, so a carrier with empty `tensions_rendered` exercised it vacuously "
        "(`post_checks.py:872–886`). Per review F7 a zero-gathered carrier is an OBSERVATION "
        "(a retrieval miss), not a mechanism failure."
    )
    out.append("")
    vacuous = [q for q, v in per_carrier.items() if not v["coverage_non_vacuous"]]
    out.append("## F7 grading")
    out.append("")
    out.extend(
        md_table(
            ["leg", "result"],
            [
                [
                    "≥1 promoted tension renders with the full ⚖/poles/tiers/values shape on ≥1 carrier",
                    "**PASS**" if full_shape_any else "**FAIL**",
                ],
                [
                    "coverage check fires non-vacuously on ≥1 SYNTHESIS-intent carrier",
                    "**PASS**" if nonvacuous_synth_any else "**FAIL**",
                ],
                [
                    "(reported beside it) non-vacuous on ≥1 carrier that EXECUTED point+synthesis",
                    "yes" if nonvacuous_path_any else "no",
                ],
                [
                    "carriers gathering ZERO tensions (observation only)",
                    ", ".join(vacuous) or "none",
                ],
                [
                    "row callout leg",
                    "**PASS**" if (full_shape_any and nonvacuous_synth_any) else "**FAIL**",
                ],
            ],
        )
    )
    out.append("")
    appended = [q for q, v in per_carrier.items() if v["status"] == "appended"]
    out.append(
        "Mechanical-append branch (`append_tension_callouts`, `ask.py:595`/`:709`/`:805`): "
        + (
            f"OBSERVED on {', '.join(appended)}"
            if appended
            else "NOT observed — recorded, never forced"
        )
        + "."
    )
    out.append("")
    out.append(
        "FR-R6 cross-claim: `kind:'tension'` rows in carrier traces are new evidence August could "
        "not take (all tensions were `visibility='admin'` then)."
    )
    out.append("")
    return (
        {
            "carriers": per_carrier,
            "full_shape_any": full_shape_any,
            "nonvacuous_synthesis_any": nonvacuous_synth_any,
            "nonvacuous_executed_path_any": nonvacuous_path_any,
            "mechanical_append_carriers": appended,
            "vacuous_carriers": vacuous,
            "leg_pass": full_shape_any and nonvacuous_synth_any,
        },
        out,
    )


# ---------------------------------------------------------------------------
# FR-R6
# ---------------------------------------------------------------------------


def _keyset_delta(
    actual: set[str], expected: frozenset[str], optional: frozenset[str] = frozenset()
) -> dict[str, list[str]]:
    return {"missing": sorted(expected - actual), "extra": sorted(actual - expected - optional)}


def _selection_cut(stages: dict[str, Any]) -> dict[str, Any]:
    """``{"selection_cut": {mode, ceiling}}`` for a document-first trace; ``{}`` otherwise (lever-off: unchanged)."""
    selection = stages.get("selection")
    if not selection:
        return {}
    return {
        "selection_cut": {
            "mode": selection.get("mode"),
            "ceiling": selection.get("ceiling"),
            "note": "cutoff.keep_top is the document-first ceiling here, not a head cap",
        }
    }


def census_fr_r6(records: list[Record], db: DbFacts) -> tuple[dict[str, Any], list[str]]:
    out: list[str] = ["# FR-R6 — retrieval trace persistence", ""]
    out.append(
        "Population per review F6: the census runs over traces WITH answers; an answerless trace "
        "lacks `stages.answer_timings` by construction and is reported separately, not as a "
        "key-set FAIL. The ratified `kind:'claim'` deviation (MET-AS-BUILT) is restated, not "
        "re-litigated: `trace.py:132–149` writes chunk/page/tension rows only."
    )
    out.append("")
    answered: list[tuple[Record, dict[str, Any]]] = []
    answerless: list[str] = []
    missing_trace: list[str] = []
    for rec in records:
        trace = db.traces.get(rec.trace_id or "")
        if trace is None:
            missing_trace.append(rec.qid)
            continue
        if trace.get("answer_id"):
            answered.append((rec, trace))
        else:
            answerless.append(rec.qid)

    identical = 0
    deltas: list[list[str]] = []
    per_trace: dict[str, Any] = {}
    markers: list[list[str]] = []
    for rec, trace in answered:
        groups: dict[str, dict[str, list[str]]] = {}
        payload_keys = set(trace) - set(TRACE_IDENTITY_KEYS)
        groups["trace"] = _keyset_delta(payload_keys, EXPECTED_KEYS["trace"])
        router = trace.get("router") or {}
        groups["router"] = _keyset_delta(set(router), EXPECTED_KEYS["router"])
        groups["router.signals"] = _keyset_delta(
            set(router.get("signals") or {}), EXPECTED_KEYS["router.signals"]
        )
        stages = trace.get("stages") or {}
        groups["stages"] = _keyset_delta(
            set(stages), EXPECTED_KEYS["stages"], OPTIONAL_KEYS["stages"]
        )
        groups["stages.arms"] = _keyset_delta(
            set(stages.get("arms") or {}), EXPECTED_KEYS["stages.arms"]
        )
        groups["stages.cutoff"] = _keyset_delta(
            set(stages.get("cutoff") or {}), EXPECTED_KEYS["stages.cutoff"]
        )
        groups["stages.timings_ms"] = _keyset_delta(
            set(stages.get("timings_ms") or {}), EXPECTED_KEYS["stages.timings_ms"]
        )
        differing = {g: d for g, d in groups.items() if d["missing"] or d["extra"]}
        per_trace[rec.qid] = {"trace_id": rec.trace_id, "delta": differing}
        if differing:
            for group, delta in differing.items():
                deltas.append(
                    [
                        rec.qid,
                        group,
                        ", ".join(f"`{k}`" for k in delta["missing"]) or "—",
                        ", ".join(f"`{k}`" for k in delta["extra"]) or "—",
                    ]
                )
        else:
            identical += 1
        markers.append(
            [
                rec.qid,
                str(stages.get("iterative_scan")),
                str(stages.get("ef_search")),
                str(len(trace.get("selected") or [])),
                str(sum(1 for s in (trace.get("selected") or []) if s.get("kind") == "tension")),
            ]
        )
    out.append(
        f"Key-set census: **{identical}/{len(answered)}** answered traces carry EXACTLY the August "
        "key set plus `stages.rerank_query` + `stages.rerank_query_language`."
    )
    out.append("")
    if deltas:
        out.append("### Traces whose key set differs")
        out.append("")
        out.extend(md_table(["qid", "group", "missing", "extra"], deltas))
    else:
        out.append("No trace deviates in any group.")
    out.append("")
    if answerless:
        out.append(
            f"**Answerless traces ({len(answerless)}):** {', '.join(answerless)} — reported as a "
            "finding (a failed compose leaves a trace without `stages.answer_timings`; "
            "`retrieval/ask.py:279–280` commits the trace before composition)."
        )
        out.append("")
    if missing_trace:
        out.append(f"**Records with no trace row read:** {', '.join(missing_trace)}.")
        out.append("")
    out.append("### Loaded-code markers + `selected` composition")
    out.append("")
    out.extend(
        md_table(
            ["qid", "iterative_scan", "ef_search", "selected rows", "`kind:'tension'` rows"],
            markers,
        )
    )
    out.append("")
    scans = Counter(m[1] for m in markers)
    efs = Counter(m[2] for m in markers)
    out.append(f"`iterative_scan` values: {dict(scans)} · `ef_search` values: {dict(efs)}.")
    out.append("")
    return (
        {
            "answered": len(answered),
            "identical_key_set": identical,
            "answerless": answerless,
            "records_without_trace": missing_trace,
            "deltas": per_trace,
            "iterative_scan": dict(scans),
            "ef_search": dict(efs),
        },
        out,
    )


# ---------------------------------------------------------------------------
# NFR-4
# ---------------------------------------------------------------------------


def _latency_block(label: str, rows: list[Record]) -> list[str]:
    body: list[str] = []
    for metric in ("ttft_s", "tt_final_s", "total_s"):
        values = [float(r.raw[metric]) for r in rows if r.raw.get(metric) is not None]
        body.append(
            [
                label,
                metric,
                str(len(values)),
                fmt(median(values)),
                fmt(pct(values, 0.9)),
                fmt(max(values) if values else None),
            ]
        )
    return body


def census_nfr4(
    records: list[Record], db: DbFacts, window: tuple[str, str] | None
) -> tuple[dict[str, Any], list[str]]:
    out: list[str] = ["# NFR-4 — query latency", ""]
    out.append(
        "Targets, not hard gates (`Requirements-Spec.md:73`): begin streaming within ~10 s, "
        'complete typical answers within ~60 s. **"Typical" = the MEDIAN**, per the spec\'s own '
        "wording; p90 and max are disclosed beside it. Percentiles are nearest-rank (no "
        "interpolation). No comparison to August's numbers (different stack, corpus and posture)."
    )
    out.append("")
    out.append("## Environment stanza (mandatory)")
    out.append("")
    # str.replace, not str.format — the stanza contains literal braces (`km-embed-{…}`).
    out.append(
        ENVIRONMENT_STANZA.replace("{window}", f"{window[0]} → {window[1]}" if window else "TODO")
    )
    out.append("")

    rows: list[list[str]] = []
    by_intent: dict[str, Any] = {}
    for intent in sorted({r.intent for r in records}):
        subset = [r for r in records if r.intent == intent and r.ok]
        rows.extend(_latency_block(f"intent={intent}", subset))
        by_intent[intent] = {
            metric: {
                "n": len([r for r in subset if r.raw.get(metric) is not None]),
                "median": median(
                    [float(r.raw[metric]) for r in subset if r.raw.get(metric) is not None]
                ),
                "p90": pct(
                    [float(r.raw[metric]) for r in subset if r.raw.get(metric) is not None], 0.9
                ),
                "max": max(
                    [float(r.raw[metric]) for r in subset if r.raw.get(metric) is not None],
                    default=None,
                ),
            }
            for metric in ("ttft_s", "tt_final_s", "total_s")
        }
    out.append("## Client frame (the verdict frame) — wall clock from request start")
    out.append("")
    out.extend(md_table(["segment", "metric", "n", "median s", "p90 s", "max s"], rows))
    out.append("")

    # executed-path split, only when path='point' actually fired
    paths = {
        rec.qid: str((db.traces.get(rec.trace_id or "", {}).get("router") or {}).get("path") or "")
        for rec in records
    }
    if "point" in paths.values():
        prows: list[list[str]] = []
        for path in sorted({p for p in paths.values() if p}):
            subset = [r for r in records if paths.get(r.qid) == path and r.ok]
            prows.extend(_latency_block(f"path={path}", subset))
        out.append("## Client frame by EXECUTED path (the point-only branch fired)")
        out.append("")
        out.extend(md_table(["segment", "metric", "n", "median s", "p90 s", "max s"], prows))
        out.append("")
    else:
        out.append(
            "Executed-path split not reported: no trace ran `path='point'`, so the split has one "
            "cell (the August situation, restated)."
        )
        out.append("")

    # server funnel
    funnel: dict[str, list[float]] = {s: [] for s in FUNNEL_STAGES}
    totals: list[float] = []
    for rec in records:
        stages = (db.traces.get(rec.trace_id or "", {}).get("stages") or {}).get("timings_ms") or {}
        if not stages:
            continue
        total = 0.0
        for stage in FUNNEL_STAGES:
            if stages.get(stage) is not None:
                funnel[stage].append(float(stages[stage]))
                total += float(stages[stage])
        totals.append(total)
    out.append("## Server funnel (diagnosis frame) — `stages.timings_ms` medians")
    out.append("")
    out.extend(
        md_table(
            ["stage", "n", "median ms", "p90 ms", "max ms"],
            [
                [
                    stage,
                    str(len(funnel[stage])),
                    fmt(median(funnel[stage]), 1),
                    fmt(pct(funnel[stage], 0.9), 1),
                    fmt(max(funnel[stage]) if funnel[stage] else None, 1),
                ]
                for stage in FUNNEL_STAGES
            ]
            + [
                [
                    "**funnel total**",
                    str(len(totals)),
                    fmt(median(totals), 1),
                    fmt(pct(totals, 0.9), 1),
                    fmt(max(totals) if totals else None, 1),
                ]
            ],
        )
    )
    out.append("")

    # progress frames + transport
    prog = [(r.qid, len(r.raw.get("progress_frames") or [])) for r in records]
    zero = [q for q, n in prog if n < 1]
    out.append("## Streams-progress clause + transport")
    out.append("")
    out.append(
        f"≥1 `progress` SSE frame on the wire: **{len(prog) - len(zero)}/{len(prog)}**"
        + (f" — missing on {', '.join(zero)}" if zero else "")
        + "."
    )
    out.append("")
    http = Counter(str(r.raw.get("http_status")) for r in records)
    out.append(f"HTTP status census: {dict(http)}.")
    n429 = http.get("429", 0)
    if n429:
        out.append("")
        out.append(
            f"⚠ **{n429} × HTTP 429** — recorded, never retried (contract §0 rule 3). This is an "
            "**OI-243 finding**, not necessarily an NFR-4 failure."
        )
    errs = [(r.qid, r.raw.get("error")) for r in records if r.raw.get("error")]
    if errs:
        out.append("")
        out.append("Per-query errors recorded: " + ", ".join(f"`{q}`" for q, _ in errs) + ".")
    out.append("")
    return (
        {
            "by_intent": by_intent,
            "executed_paths": paths,
            "funnel_median_ms": {s: median(v) for s, v in funnel.items()},
            "funnel_total_median_ms": median(totals),
            "progress_frames": dict(prog),
            "http_status": dict(http),
            "errors": [q for q, _ in errs],
        },
        out,
    )


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def run_window(records: list[Record]) -> tuple[str, str] | None:
    stamps: list[datetime] = []
    for rec in records:
        raw = rec.raw.get("t0_wall")
        if not raw:
            continue
        try:
            stamps.append(datetime.fromisoformat(str(raw)))
        except ValueError:
            continue
    if not stamps:
        return None
    return min(stamps).isoformat(), max(stamps).isoformat()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("run_dir", type=Path, help="driver out-dir with the per-query JSON records")
    ap.add_argument("--out", type=Path, required=True, help="report directory (created)")
    ap.add_argument("--cookie-jar", type=Path, default=None, help="curl cookie jar (km_session)")
    ap.add_argument("--base", default=DEFAULT_BASE, help=f"km-api base (default {DEFAULT_BASE})")
    ap.add_argument("--derived", type=Path, default=DEFAULT_DERIVED, help="derived root (canon/)")
    ap.add_argument("--limit", type=int, default=None, help="census only the first N records")
    ap.add_argument("--no-db", action="store_true", help="skip every DB-backed leg")
    ap.add_argument("--no-http", action="store_true", help="skip the /chunks/{id}/view leg")
    args = ap.parse_args(argv)

    records = load_records(args.run_dir, args.limit)
    if not records:
        print(f"ERROR: no usable records in {args.run_dir}", file=sys.stderr)
        return 2
    window = run_window(records)

    trace_ids = sorted({r.trace_id for r in records if r.trace_id})
    answer_ids = sorted({r.answer_id for r in records if r.answer_id})
    cites = [c for rec in records for c in rec.cites()]
    # OI-509: a claim_row cite's holding chunk is read and fetched like a chunk cite's (the resolution leg needs it).
    chunk_ids = sorted({c.ref_id for c in cites if c.kind in ("chunk", "claim_row")})
    page_ids = sorted({c.ref_id for c in cites if c.kind == "page"})

    rc = 0
    dsn = os.environ.get("KM_DATABASE_URL", "")
    if args.no_db:
        db = DbFacts(error="--no-db")
    elif not dsn:
        db = DbFacts(error="KM_DATABASE_URL is unset (source /etc/km/env)")
    else:
        claim_ids = sorted({c.claim_id for c in cites if c.kind == "claim_row" and c.claim_id})
        db = read_db(
            dsn,
            trace_ids,
            answer_ids,
            chunk_ids,
            page_ids,
            window,
            **({"claim_ids": claim_ids} if claim_ids else {}),
        )
    if db.error and not args.no_db:
        print(f"WARNING: DB legs degraded: {db.error}", file=sys.stderr)
        rc = 3

    views: dict[str, dict[str, Any]] = {}
    views_note = ""
    if args.no_http:
        views_note = "--no-http"
    elif args.cookie_jar is None:
        views_note = "no --cookie-jar given (the endpoint is auth-gated)"
    else:
        try:
            cookie = session_cookie(args.cookie_jar)
            views = fetch_chunk_views(args.base, cookie, chunk_ids)
        except Exception as exc:  # noqa: BLE001 — recorded, never fatal
            views_note = f"chunk-view fetch failed: {type(exc).__name__}: {exc}"
            print(f"WARNING: {views_note}", file=sys.stderr)
            rc = rc or 3

    r1, md1 = census_fr_r1(records, db)
    r2, md2 = census_fr_r2(records, db)
    r4, md4 = census_fr_r4(records, db, views, views_note, args.derived)
    r5, md5 = census_fr_r5(records, db)
    r6, md6 = census_fr_r6(records, db)
    n4, mdn = census_nfr4(records, db, window)

    header = [
        "",
        "---",
        "",
        f"_Source: `{args.run_dir}` ({len(records)} records"
        + (f", window {window[0]} → {window[1]}" if window else "")
        + f"); DB `{db.dsn_name or 'not read'}`"
        + (f" ({db.error})" if db.error else "")
        + "; generated by `eval/tools/s53_census.py`._",
        "",
    ]
    args.out.mkdir(parents=True, exist_ok=True)
    files = {
        "fr-r1.md": md1,
        "fr-r2.md": md2,
        "fr-r4.md": md4,
        "fr-r5.md": md5,
        "fr-r6.md": md6,
        "nfr-4.md": mdn,
    }
    for name, body in files.items():
        (args.out / name).write_text("\n".join(body + header), encoding="utf-8")
        print(f"wrote {args.out / name}")

    payload = {
        "run_dir": str(args.run_dir),
        "records": len(records),
        "window": window,
        "db": {"name": db.dsn_name, "error": db.error},
        "views_note": views_note,
        "fr_r1": r1,
        "fr_r2": r2,
        "fr_r4": r4,
        "fr_r5": r5,
        "fr_r6": r6,
        "nfr_4": n4,
    }
    out_json = args.out / "census.json"
    out_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    print(f"wrote {out_json}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
