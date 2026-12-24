"""E8 §A9 / ruling R-2 — verify the ten other-language documents are handled by TIER.

READ-ONLY. OI-201 discipline throughout: `SET LOCAL statement_timeout`, every read
index-backed (`documents.sha256` UNIQUE, `chunks_doc_idx`, `claims_doc_idx`,
`doc_regions_doc_idx`) and LIMIT-bounded; nothing aggregates a `vector(1024)` column.

The expectations are PRE-REGISTERED in `eval/other-lang/expectation-sheet.md` and are not
re-litigated here: this file only decides whether the persisted state matches them. The
evaluation half is pure (`evaluate` / `evaluate_corpus` take observations, not a connection)
so it is unit-tested without a database — a checker that mis-computes its own gate is worse
than no checker.

Under the owner ruling of 2026-09-02 the sheet has TWO signs: a SUPPORTED language (Latin or
Cyrillic script) is expected to produce CANONICAL claims and an UNSUPPORTED one (Han, Arabic,
Kana/Hangul) ADVISORY ones, in every source type. Which side a row is on is computed by
`tier_is_unsupported`, never restated per language in the sheet.

Usage:
    python eval/tools/other_lang_check.py --merge-manifest   # owner step 3
    python eval/tools/other_lang_check.py --report           # post-drain census
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ROWS_PATH = REPO_ROOT / "eval" / "other-lang" / "manifest-rows.json"
CORPUS_MANIFEST = REPO_ROOT / "eval" / "real" / "corpus" / "manifest.json"

#: The four gate reason codes a document can trip FOR BEING IN A THIRD LANGUAGE.
#: `PARSE_COVERAGE` is in the list because its 375-char norm is the measured quarantine
#: hazard for dense scripts (E4 probe P5). Every other code in
#: `km.ingest.gates.REASON_CODES` is reported but does not fail expectation E6.
LANGUAGE_ATTRIBUTABLE_CODES: frozenset[str] = frozenset(
    {"ENCODING", "GARBLED", "OCR_LANG_MISMATCH", "PARSE_COVERAGE"}
)

#: Formats whose ingest has bytes to detect an encoding for (expectation E5).
#: Every one of these that the pipeline can actually ingest now RECORDS that charset
#: (OI-272: `text`/`code` always did; html/mhtml take it from the decode BeautifulSoup
#: performs, eml from its MIME body part, written at identify time). `csv`/`json`/`xml`
#: stay listed but are unreachable for a different reason — `parse.normalize_format` maps
#: no parser to them, so such a document never becomes an active row (intake refuses the
#: extension; a forced submit errors in parse) and fails C1 before E5 is ever asked. The set
#: is NOT narrowed on that account: it is the sheet's own list. Do not put one in the pack.
TEXT_FORMATS: frozenset[str] = frozenset(
    {"txt", "md", "csv", "html", "htm", "mhtml", "eml", "json", "xml"}
)

#: E2 Rev 4 (owner ruling 2026-09-03, D-IMPL-239): on a MONOLINGUAL row, `en`/`mixed` chunks
#: are tolerated up to this share of the document's chunks (an English bibliography, code
#: comments or a navigation preamble). Any other off-target label still fails E2.
E2_MAX_EN_CHUNK_SHARE: float = 0.10

#: The OI-52-exempt strata. C3 requires BOTH an unsupported and a supported document outside
#: them, because inside them the two tiers are indistinguishable from the exemption.
EXEMPT_SOURCE_TYPES: frozenset[str] = frozenset({"html", "other"})

#: The retired label (spec §A2.4). Nothing mints it; seeing it anywhere on these ten
#: documents means Task 2 did not deploy, which would make the rest of the sheet meaningless.
RETIRED_LABEL = "foreign"

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"


def tier_is_unsupported(code: str) -> bool:
    """True when ``code``'s TIER is UNSUPPORTED, i.e. every one of its claims must carry
    `stratum_gate` in `advisory_reason`.

    Delegates to `km.common.lang.tier_of`. An UNKNOWN code is UNSUPPORTED — fail-safe: a
    language nobody registered must never acquire canonical trust by default.
    """
    from km.common.lang import Tier, tier_of

    return tier_of(code) is Tier.UNSUPPORTED


def _script_of_code(code: str | None) -> str | None:
    """The script a language CODE is written in, or None if unknown."""
    if not code:
        return None
    from km.common.lang import script_of_code

    script = script_of_code(code)
    return None if script is None else str(script)


def _uniquely_owned_scripts() -> set[str]:
    """The scripts a single language OWNS — {HAN, ARABIC}.

    LATIN and CYRILLIC are shared by many languages and OTHER is a bucket, so
    `language_for_script` returns None for all three and text in them can never be attributed
    by script alone. Only the owned ones count towards E4's laundering share, or every
    bilingual EN/RU chunk would read as "laundering".
    """
    from km.common.lang import UNIQUE_SCRIPT_OWNER

    return {str(s) for s in UNIQUE_SCRIPT_OWNER}


@dataclass(frozen=True)
class DocExpectation:
    """One pre-registered row. Built from `manifest-rows.json`, never hand-typed twice."""

    lang: str
    sha256: str
    bilingual: bool
    text_format: bool
    source_type: str
    #: True when the language's TIER is UNSUPPORTED, i.e. every one of its claims must carry
    #: `stratum_gate` in `advisory_reason`. Computed by `load_expectations` from
    #: `tier_is_unsupported`, so the sheet cannot drift from the registry.
    expect_stratum_gate: bool


@dataclass(frozen=True)
class DocObservation:
    """What the database actually holds for one document. All fields persisted state."""

    sha256: str
    filename: str
    ingested: bool
    status: str | None
    doc_language: str | None
    quarantine_code: str | None
    region_quarantine_codes: tuple[str, ...]
    chunk_languages: dict[str, int]
    #: Claims whose OWN `claims.language` is the row's ISO code, and how many of them carry
    #: `stratum_gate` in `advisory_reason`. Never `claims.advisory`: that flag is also set by
    #: single_sighting and friends (34 % of live `(html, und)` claims), which has nothing to
    #: do with the tier rule this sheet measures.
    lang_claims: int
    lang_claims_stratum_gate: int
    #: (chunk_id, language, HAN+ARABIC word-unit share) for every chunk labelled with a
    #: Latin/Cyrillic-script language at or over `[languages].foreign_script_share`.
    laundered_chunks: tuple[tuple[str, str, float], ...]
    encoding: str | None
    paragraph_langs_raw: bool
    #: OI-378 (ii): how many REAL (non-marker) chunks the laundering scan actually read, and
    #: whether it stopped at its ceiling rather than at the end of the document. A truncated
    #: scan is a coverage statement, so it is DATA on the observation and it is RENDERED — the
    #: defect this replaces was a bound nobody could see from the output.
    chunks_scanned: int = 0
    scan_truncated: bool = False


@dataclass(frozen=True)
class Finding:
    expectation: str
    status: str
    detail: str
    lang: str = ""


def evaluate(obs: DocObservation, exp: DocExpectation) -> list[Finding]:
    """PASS/FAIL/UNKNOWN per expectation for one document. Pure — no I/O."""
    out: list[Finding] = []

    def add(expectation: str, status: str, detail: str) -> None:
        out.append(Finding(expectation, status, detail, exp.lang))

    if not obs.ingested:
        add("C1", FAIL, f"{exp.lang}: sha {obs.sha256[:12]} is not in km.documents")
        for expectation in ("E1", "E2", "E3", "E4", "E5", "E6"):
            add(expectation, UNKNOWN, "document never ingested — nothing to evaluate")
        return out
    if obs.status not in ("active", "degraded"):
        add("C1", FAIL, f"status {obs.status!r} (expected active|degraded)")
    else:
        add("C1", PASS, f"status {obs.status}")

    # --- E1: document label ------------------------------------------------------
    allowed = (exp.lang, "en", "mixed") if exp.bilingual else (exp.lang,)
    if obs.doc_language in allowed:
        add("E1", PASS, f"documents.language = {obs.doc_language}")
    else:
        add(
            "E1",
            FAIL,
            f"documents.language = {obs.doc_language!r}, expected one of {allowed} "
            f"({'bilingual' if exp.bilingual else 'monolingual'} row)",
        )

    # --- E2: chunk labels --------------------------------------------------------
    # `und` is correct where no confident paragraph label overlaps a chunk (all-structural
    # chunks); `foreign` is RETIRED and is a failure wherever it appears.
    # Rev 4 (owner ruling 2026-09-03, session 66, D-IMPL-239): the literal "every chunk"
    # rule was unmeetable on real technical documents (a bibliography, code comments, a
    # navigation preamble each mint one to three `en` chunks). On a MONOLINGUAL row, `en` and
    # `mixed` chunks are now TOLERATED up to `E2_MAX_EN_CHUNK_SHARE` of the document's chunks
    # and reported; every OTHER off-target label (a `ru` chunk on the Ukrainian document, `pt`
    # on Spanish) is still a FAIL — that is a detector-confusion signal, not an English
    # section. Bilingual rows are unchanged (`en`/`mixed` on-target). `foreign` fails anywhere.
    allowed_chunk = {exp.lang, "und"} | ({"en", "mixed"} if exp.bilingual else set())
    total_chunks = sum(obs.chunk_languages.values())
    tolerated = (
        {}
        if exp.bilingual
        else {code: n for code, n in obs.chunk_languages.items() if code in ("en", "mixed")}
    )
    tolerated_share = (sum(tolerated.values()) / total_chunks) if total_chunks else 0.0
    bad_chunk = sorted(set(obs.chunk_languages) - allowed_chunk - set(tolerated))
    if not bad_chunk and tolerated_share > E2_MAX_EN_CHUNK_SHARE:
        bad_chunk = sorted(tolerated)
    if bad_chunk:
        note = (
            " — `foreign` is RETIRED (spec §A2.4); its presence means Task 2 did not deploy"
            if RETIRED_LABEL in bad_chunk
            else (
                f" — en/mixed share {tolerated_share:.3f} exceeds the Rev-4 tolerance "
                f"{E2_MAX_EN_CHUNK_SHARE:.2f}"
                if tolerated and set(bad_chunk) <= set(tolerated)
                else ""
            )
        )
        add(
            "E2",
            FAIL,
            "chunk languages outside "
            + str(sorted(allowed_chunk))
            + ": "
            + ", ".join(f"{code}×{obs.chunk_languages[code]}" for code in bad_chunk)
            + note,
        )
    else:
        tolerated_note = (
            f"; tolerated en/mixed share {tolerated_share:.3f} ≤ {E2_MAX_EN_CHUNK_SHARE:.2f} (Rev 4)"
            if tolerated
            else ""
        )
        add(
            "E2",
            PASS,
            f"chunk languages {dict(sorted(obs.chunk_languages.items()))}{tolerated_note}",
        )

    # --- E3: the tier rule -------------------------------------------------------
    gated, total = obs.lang_claims_stratum_gate, obs.lang_claims
    if total == 0:
        if exp.expect_stratum_gate:
            # An unsupported row with no claims observed NOTHING. Reporting PASS here would
            # convert "we never saw the degrade path" into "the degrade path works".
            add("E3", UNKNOWN, f"no {exp.lang} claims — the degrade path was not exercised")
        else:
            add("E3", PASS, f"no {exp.lang} claims (vacuous — see C1/C3)")
    elif exp.expect_stratum_gate and gated == total:
        add("E3", PASS, f"{gated}/{total} {exp.lang} claims carry stratum_gate (unsupported)")
    elif not exp.expect_stratum_gate and gated == 0:
        add("E3", PASS, f"0/{total} {exp.lang} claims carry stratum_gate (supported → canonical)")
    elif exp.expect_stratum_gate:
        add(
            "E3",
            FAIL,
            f"{gated}/{total} {exp.lang} claims carry stratum_gate — "
            f"{total - gated} CANONICAL claim(s) in an UNSUPPORTED language",
        )
    else:
        add(
            "E3",
            FAIL,
            f"{gated}/{total} {exp.lang} claims carry stratum_gate — a SUPPORTED language "
            "is canonical by tier, so a single gated claim means the predicate or the label "
            "is wrong",
        )

    # --- E4: laundering ----------------------------------------------------------
    # OI-378 (ii): every E4 verdict now states its COVERAGE. "No finding" over a truncated scan
    # and "no finding" over the whole document are different statements, and the old rendering
    # could not tell them apart.
    coverage = f" [scanned {obs.chunks_scanned} real chunk(s)"
    coverage += (
        "; ⚠ SCAN TRUNCATED at the ceiling — this is a PREFIX reading]"
        if obs.scan_truncated
        else "; whole document]"
    )
    if obs.laundered_chunks:
        add(
            "E4",
            FAIL,
            "Latin/Cyrillic-labelled chunks over the uniquely-owned-script share: "
            + ", ".join(f"{cid} ({code}, {share:.2f})" for cid, code, share in obs.laundered_chunks)
            + coverage,
        )
    else:
        add(
            "E4",
            PASS,
            "no Latin/Cyrillic-labelled chunk over the HAN+ARABIC unit share" + coverage,
        )

    # --- E5: encoding + raw paragraph labels --------------------------------------
    if not obs.paragraph_langs_raw:
        add("E5", FAIL, "documents.meta->'paragraph_langs_raw' is missing (§A2.3)")
    elif not exp.text_format:
        add("E5", PASS, "paragraph_langs_raw present; binary format — encoding half exempt")
    elif obs.encoding:
        add("E5", PASS, f"paragraph_langs_raw present; encoding = {obs.encoding}")
    else:
        add("E5", FAIL, "documents.meta->>'encoding' is NULL on a text-format document")

    # --- E6: quarantine ----------------------------------------------------------
    codes = tuple(c for c in (obs.quarantine_code, *obs.region_quarantine_codes) if c)
    language_codes = [c for c in codes if c in LANGUAGE_ATTRIBUTABLE_CODES]
    if language_codes:
        add(
            "E6",
            FAIL,
            "language-attributable quarantine: " + ", ".join(sorted(set(language_codes))),
        )
    elif codes:
        add("E6", PASS, "quarantined, but not for language: " + ", ".join(sorted(set(codes))))
    else:
        add("E6", PASS, "no quarantine")
    return out


def evaluate_corpus(
    expectations: list[DocExpectation],
    e3_satisfied: dict[str, bool],
    *,
    due: dict[str, int],
    computed_due: dict[str, int],
) -> list[Finding]:
    """C2/C3/E7 — the expectations that are about the SET, not any one document.

    ``e3_satisfied`` maps `lang` -> whether that document's E3 finding passed. ``due`` is what
    `km.claims.spot_check.due_languages` names; ``computed_due`` is what this checker derives
    from its own observed chunk counts. E7 is about the two AGREEING.
    """
    out: list[Finding] = []
    source_types = {e.source_type for e in expectations}
    out.append(
        Finding(
            "C2",
            PASS if len(source_types) >= 3 else FAIL,
            f"{len(source_types)} distinct source_type(s): {sorted(source_types)} "
            "(sourcing rule §4 requires >= 3)",
        )
    )
    eligible = [e for e in expectations if e.source_type not in EXEMPT_SOURCE_TYPES]
    degrade_ok = sorted(
        e.lang for e in eligible if e.expect_stratum_gate and e3_satisfied.get(e.lang)
    )
    canonical_ok = sorted(
        e.lang for e in eligible if not e.expect_stratum_gate and e3_satisfied.get(e.lang)
    )
    out.append(
        Finding(
            "C3",
            PASS if degrade_ok and canonical_ok else FAIL,
            "outside html/other — unsupported half: "
            + (", ".join(degrade_ok) or "NONE")
            + "; supported half: "
            + (", ".join(canonical_ok) or "NONE"),
        )
    )
    if due == computed_due:
        out.append(
            Finding(
                "E7",
                PASS,
                "km health's lang.spot_check_due agrees with the corpus: "
                + (", ".join(f"{c} ({n})" for c, n in sorted(due.items())) or "no language due")
                + " (pre-registered expectation: none of these ten crosses the threshold)",
            )
        )
    else:
        out.append(
            Finding(
                "E7",
                FAIL,
                f"lang.spot_check_due names {sorted(due)} but the corpus says "
                f"{sorted(computed_due)} — the notification and the chunks disagree",
            )
        )
    return out


# ---------------------------------------------------------------------------
# expectation loading
# ---------------------------------------------------------------------------
def load_expectations(path: Path = ROWS_PATH) -> list[DocExpectation]:
    """The ten pre-registered rows. Raises on any unfilled field — an incomplete row must
    never silently become a default (the OI-66 fail-loud rule applied to this sheet).

    The tier side of each row is COMPUTED, not written down: `tier_is_unsupported` decides, so
    the sheet and the registry cannot disagree, and promoting a script later moves this sheet
    with it.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[DocExpectation] = []
    for row in data["rows"]:
        for required in ("sha256", "source_type", "format", "path"):
            if not row.get(required):
                raise SystemExit(
                    f"{path}: row {row['lang']!r} has no {required!r} — fill "
                    "manifest-rows.json (see eval/other-lang/README.md) before running."
                )
        out.append(
            DocExpectation(
                lang=row["lang"],
                sha256=row["sha256"],
                bilingual=bool(row["bilingual"]),
                text_format=str(row["format"]).lower() in TEXT_FORMATS,
                source_type=row["source_type"],
                expect_stratum_gate=tier_is_unsupported(row["lang"]),
            )
        )
    return out


# ---------------------------------------------------------------------------
# observation — READ-ONLY, bounded (OI-201)
# ---------------------------------------------------------------------------
_DOC_SQL = """
SELECT doc_id, filename, status::text AS status, language, quarantine_code,
       meta->>'encoding' AS encoding,
       (meta ? 'paragraph_langs_raw') AS has_raw_langs
  FROM km.documents WHERE sha256 = :sha
"""  # documents.sha256 is UNIQUE

_REGION_SQL = """
SELECT quarantine_code FROM km.doc_regions
 WHERE doc_id = :d AND quarantine_code IS NOT NULL LIMIT :lim
"""  # doc_regions_doc_idx

# OI-356: an A8 drop-marker chunk (`[[GRAPHIC-DROPPED ...]]`, `graphic_dropped = true`) is a
# CANON RECORD, never a search or embed unit (OI-323 / D-IMPL-272), and its marker-only text is
# language `und` by design. Counting markers in the E2 histogram inflates `und` (E-final read
# `ar und 423` against 50 real chunks + 373 markers) and feeds meaningless text to the E5
# laundering scan. BOTH reads carry `NOT graphic_dropped`, the same predicate every tally in
# `src/km` uses — never the `[[GRAPHIC-DROPPED` text predicate.
#
# OI-582 (session 120, lane SCORER): BOTH reads also carry `kind <> 'visual'`. A figure caption /
# transcription chunk (`chunks.kind = 'visual'`) is labelled by its OWN text's language, so on a
# monolingual document it read as a foreign chunk in the E2 histogram and failed rows whose prose
# is clean (the W9 smoke's fr / ja / ar lines). The scorer's own language read carries the same
# guard (OI-506, `score_f_w8.marker_free_language_counts`).
_CHUNK_HIST_SQL = """
SELECT language, count(*) AS n FROM km.chunks
 WHERE doc_id = :d AND NOT graphic_dropped AND kind <> 'visual' GROUP BY language
"""  # chunks_doc_idx; GROUP BY a short text column, never a vector

#: ⚠ OI-378 (ii). This used to be a single `ORDER BY seq LIMIT 400` — a COVERAGE BOUND wearing
#: the shape of a query plan. On the E-final corpus an `ar` document held 580 chunks, 373 of them
#: `graphic_dropped` markers, and the third laundering finding sat at rank 425 of 580: outside
#: the window, therefore invisible. Excluding markers fixed THAT document (207 real chunks) but
#: left the bound in place for any document with more than 400 real ones.
#:
#: It is now a KEYSET (seq-strided) scan: the same index (`chunks_doc_id_seq_key (doc_id, seq)`),
#: the same page size, repeated until the document is exhausted or the stated ceiling is hit —
#: and the ceiling is REPORTED rather than silently truncating, which is the whole complaint.
_CHUNK_TEXT_SQL = """
SELECT chunk_id::text AS chunk_id, seq, language, text FROM km.chunks
 WHERE doc_id = :d AND NOT graphic_dropped AND kind <> 'visual' AND seq > :after
 ORDER BY seq LIMIT :lim
"""  # chunks_doc_id_seq_key

_CLAIM_SQL = """
SELECT count(*) AS total,
       count(*) FILTER (WHERE 'stratum_gate' = ANY(advisory_reason)) AS gated
  FROM km.claims WHERE doc_id = :d AND language = :lang
"""  # claims_doc_idx (+ claims_advisory_reason_idx for the FILTER)


#: OI-378 (ii): the laundering scan's page size (one index-backed keyset page) and its stated
#: CEILING. The ceiling exists so a pathological document cannot turn a bounded census into an
#: unbounded scan (OI-201) — it is not a coverage choice, and when it binds the observation says
#: so out loud. 5,000 is ~8× the largest document on the E-final corpus (580 chunks).
CHUNK_SCAN_PAGE = 400
CHUNK_SCAN_CEILING = 5000


def observe(
    conn,
    exp: DocExpectation,
    *,
    chunk_limit: int = CHUNK_SCAN_PAGE,
    region_limit: int = 200,
    max_chunks: int = CHUNK_SCAN_CEILING,
) -> DocObservation:
    """One document's persisted state. Read-only; the caller sets the statement timeout."""
    from sqlalchemy import text as sql

    from km.common.config import load_config
    from km.common.lang import foreign_script_share, script_unit_shares

    cfg = load_config()
    row = conn.execute(sql(_DOC_SQL), {"sha": exp.sha256}).one_or_none()
    if row is None:
        return DocObservation(
            sha256=exp.sha256,
            filename="",
            ingested=False,
            status=None,
            doc_language=None,
            quarantine_code=None,
            region_quarantine_codes=(),
            chunk_languages={},
            lang_claims=0,
            lang_claims_stratum_gate=0,
            laundered_chunks=(),
            encoding=None,
            paragraph_langs_raw=False,
        )
    doc_id = row.doc_id
    regions = tuple(
        r.quarantine_code
        for r in conn.execute(sql(_REGION_SQL), {"d": doc_id, "lim": region_limit}).all()
    )
    hist = {r.language: int(r.n) for r in conn.execute(sql(_CHUNK_HIST_SQL), {"d": doc_id}).all()}
    threshold = foreign_script_share(cfg.toml)
    # A2 R5's own arithmetic, ACTIVE-SET INDEPENDENT: only scripts a single language OWNS
    # count (HAN -> zh, ARABIC -> fa). Cyrillic inside an `en` chunk is a shared script and
    # must NOT count, or every bilingual EN/RU chunk fails as "laundering".
    owned = _uniquely_owned_scripts()
    flagged: list[tuple[str, str, float]] = []
    # The keyset walk (OI-378 ii). Each page is one index-backed read on
    # `chunks_doc_id_seq_key`; `after` is the last seq seen, so pages never overlap and never
    # gap. The loop ends at the document's end, or at the stated ceiling — and which one it was
    # is recorded, because a truncated scan that does not SAY it is truncated is the defect.
    after, scanned, truncated = -1, 0, False
    while True:
        page = conn.execute(
            sql(_CHUNK_TEXT_SQL), {"d": doc_id, "lim": chunk_limit, "after": after}
        ).all()
        if not page:
            break
        for chunk in page:
            after = int(chunk.seq)
            scanned += 1
            if _script_of_code(chunk.language) not in ("latin", "cyrillic"):
                continue
            shares = script_unit_shares(chunk.text)
            share = sum(v for script, v in shares.items() if str(script) in owned)
            if share >= threshold:
                flagged.append((chunk.chunk_id, chunk.language, share))
        if scanned >= max_chunks:
            truncated = True
            break
    claims = conn.execute(sql(_CLAIM_SQL), {"d": doc_id, "lang": exp.lang}).one()
    return DocObservation(
        sha256=exp.sha256,
        filename=row.filename,
        ingested=True,
        status=row.status,
        doc_language=row.language,
        quarantine_code=row.quarantine_code,
        region_quarantine_codes=regions,
        chunk_languages=hist,
        lang_claims=int(claims.total or 0),
        lang_claims_stratum_gate=int(claims.gated or 0),
        laundered_chunks=tuple(flagged),
        encoding=row.encoding,
        paragraph_langs_raw=bool(row.has_raw_langs),
        chunks_scanned=scanned,
        scan_truncated=truncated,
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def merge_manifest(rows_path: Path = ROWS_PATH, manifest_path: Path = CORPUS_MANIFEST) -> int:
    """Append the completed rows to the run manifest's `files` list, idempotently.

    Drops any existing `provenance == "other-lang"` rows first, exactly as
    `eval/tools/add_scan_manifest_rows.py:36` does for `scan-converted`, so re-running after
    a correction never duplicates a sha (a duplicate sha256 makes
    `km.ingest.manifest.load_manifest` RAISE at ingest time — fail-loud, mid-run).
    """
    load_expectations(rows_path)  # fail-loud on any unfilled field

    from km.common.config import SOURCE_TYPES

    rows = json.loads(rows_path.read_text(encoding="utf-8"))["rows"]
    seen: dict[str, str] = {}
    for row in rows:
        if row["source_type"] not in SOURCE_TYPES:
            raise SystemExit(
                f"row {row['lang']!r}: source_type {row['source_type']!r} is not in the "
                f"km.source_type enum {sorted(SOURCE_TYPES)}"
            )
        # Two rows sharing a sha are the same FILE staged twice under two language names —
        # the handover script's most likely mis-fill. Caught here rather than mid-run, where
        # `km.ingest.manifest.load_manifest` raises on the duplicate and the drain is already
        # under way.
        if row["sha256"] in seen:
            raise SystemExit(
                f"row {row['lang']!r}: sha {row['sha256']} is ALSO row {seen[row['sha256']]!r} "
                "— the same file is staged under two languages; re-stage, never de-duplicate."
            )
        seen[row["sha256"]] = row["lang"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"] = [f for f in manifest["files"] if f.get("provenance") != "other-lang"]
    existing = {f["sha256"] for f in manifest["files"]}
    for row in rows:
        if row["sha256"] in existing:
            raise SystemExit(
                f"row {row['lang']!r}: sha {row['sha256']} is ALREADY in the manifest under a "
                "different provenance — resolve by hand, never by overwriting."
            )
        manifest["files"].append({k: v for k, v in row.items() if k not in ("lang", "bilingual")})
    # The header's per-bucket counts are part of the manifest's truth claim, so they are
    # RECOMPUTED from the rows rather than incremented. Verified 2026-09-02: the shipped
    # header already lied (`F: 30` against 136 actual `bucket: "F"` rows), so a merge that
    # only appended would leave a header that lies twice.
    before = dict(manifest.get("bucket_counts") or {})
    counts: dict[str, int] = {}
    for f in manifest["files"]:
        counts[str(f.get("bucket"))] = counts.get(str(f.get("bucket")), 0) + 1
    manifest["bucket_counts"] = {k: counts[k] for k in sorted(counts)}
    # the header's expected document count = rows + eml attachment children (S67 scrub: the
    # merge left it at 661 while the rows went 659 -> 669)
    children = sum(
        len(c.get("attachments") or []) for c in manifest.get("eml_attachment_children") or []
    )
    manifest["expected_ingested_documents"] = len(manifest["files"]) + children
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"merged {len(rows)} other-lang rows into {manifest_path} "
        f"({len(manifest['files'])} files total)"
    )
    for bucket in sorted(set(before) | set(manifest["bucket_counts"])):
        was, now = before.get(bucket), manifest["bucket_counts"].get(bucket)
        if was != now:
            print(f"  bucket_counts {bucket}: {was} -> {now}")
    print("NEXT: km ingest manifest-check   # mandatory before any corpus ingest")
    return 0


def _spot_check_chunk_threshold(cfg_toml: dict) -> int:
    """`[languages].spot_check_chunk_threshold`."""
    from km.common.lang import spot_check_chunk_threshold

    return int(spot_check_chunk_threshold(cfg_toml))


def newest_rows(conn) -> dict[str, str]:
    """The newest recorded `spot_check%` row per language, as `{code: eval_run_id}`.

    OI-378 (i). The STATEMENT is imported from `km.claims.spot_check`, never re-typed: a second
    copy of the staleness SQL is a copy to keep in step, which is the drift OI-375 is about.
    """
    from km.claims.spot_check import NEWEST_ROW_SQL

    return {row.language: row.eval_run_id for row in conn.execute(NEWEST_ROW_SQL)}


def compute_due_from_corpus(
    chunk_counts: dict[str, int],
    newest: dict[str, str],
    cfg_toml: dict,
    codes: set[str] | None = None,
) -> dict[str, int]:
    """The checker's OWN side of E7: which languages the CORPUS says are due or stale.

    ⚠ OI-378 (i) — E7 was broken BY CONSTRUCTION. This side used to be threshold-only
    (`n > threshold and code in codes`) while `km health`'s side (`due_languages`) also excludes
    a language carrying a NON-STALE `spot_check%` row. So the moment any supported language was
    spot-checked the two sides disagreed and E7 FAILED on a healthy corpus: the E-final report
    read 71 PASS / 2 FAIL, and the 2026-09-11 re-run read 3 FAIL / 70 PASS with E7 among them,
    purely because the German row had been RECORDED in between.

    What is imported and what stays the checker's own is deliberate (round-1 MINOR-7): the
    staleness PREDICATE (`run_id_carries_version`) and the row STATEMENT (`NEWEST_ROW_SQL`) are
    imported, because two copies of a rule drift; the ARITHMETIC — the threshold comparison, the
    tier and first-class exclusions, the `codes` restriction — stays here, because E7's value is
    that two independently-computed sides AGREE. Consuming `reading.due` wholesale would make E7
    compare a value with itself, and an expectation that cannot fail is not an expectation
    (`tests/unit/eval_tools/test_other_lang_check.py` pins a case where it still FAILS).
    """
    from km.claims.prompt import live_extractor_version
    from km.claims.spot_check import run_id_carries_version
    from km.common.lang import Tier, first_class, tier_of

    # the live version off the SAME toml due_languages(conn, cfg.toml) reads (R-142-217: with the unit-indexed mode
    # on it is the mode's stamp), never the process toml, so the two sides of E7 key on one version
    live = live_extractor_version(cfg_toml)
    threshold = _spot_check_chunk_threshold(cfg_toml)
    fc = first_class(cfg_toml)
    out: dict[str, int] = {}
    for code, n in sorted(chunk_counts.items()):
        if codes is not None and code not in codes:
            continue
        if code in fc or code in ("und", "mixed"):
            continue
        if n <= threshold:
            continue
        if tier_of(code, cfg=cfg_toml) is not Tier.SUPPORTED:
            continue
        run_id = newest.get(code)
        if run_id is not None and run_id_carries_version(run_id, live):
            continue  # a LIVE reading exists — not due, and not stale either
        out[code] = n
    return out


def report(statement_timeout: str = "30s") -> int:
    # Loaded FIRST so an unfilled sheet fails on the sheet, not on an import: no report can be
    # produced from a template, and the message must say which row is unfilled.
    expectations = load_expectations()

    from sqlalchemy import text as sql

    from km.common.config import load_config
    from km.common.db import get_engine

    try:
        # TODO(Task 1b merge / Task 10): km.claims.spot_check is Task 10's module.
        from km.claims.spot_check import due_languages
    except ImportError as exc:  # pragma: no cover - exercised only before Task 10 merges
        raise SystemExit(
            "km.claims.spot_check.due_languages is not available yet (Task 10 builds it). "
            f"--report needs it for expectation E7. Original error: {exc}"
        ) from exc

    cfg = load_config()
    findings: list[Finding] = []
    observations: dict[str, DocObservation] = {}
    e3_satisfied: dict[str, bool] = {}
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(sql(f"SET LOCAL statement_timeout = '{statement_timeout}'"))
        for exp in expectations:
            obs = observe(conn, exp)
            observations[exp.lang] = obs
            doc_findings = evaluate(obs, exp)
            findings.extend(doc_findings)
            e3_satisfied[exp.lang] = any(
                f.expectation == "E3" and f.status == PASS for f in doc_findings
            )
        reading = due_languages(conn, cfg.toml)
        newest = newest_rows(conn)
    # E7's second side: what the corpus says, computed from the same observations this
    # report already holds — so a disagreement means the check and the chunks disagree, not
    # that two different queries ran at two different moments.
    computed = compute_due_from_corpus(
        reading.chunk_counts, newest, cfg.toml, {e.lang for e in expectations}
    )
    codes = {e.lang for e in expectations}
    due = {c: reading.chunk_counts.get(c, 0) for c in reading.names}
    corpus = evaluate_corpus(
        expectations,
        e3_satisfied,
        due={c: n for c, n in due.items() if c in codes},
        computed_due=computed,
    )

    width = max(len(e.lang) for e in expectations)
    for exp in expectations:
        tier = "unsupported" if exp.expect_stratum_gate else "supported"
        print(
            f"\n{exp.lang.rjust(width)}  ({exp.source_type}, {tier}"
            f"{', bilingual' if exp.bilingual else ''})"
        )
        for f in (f for f in findings if f.lang == exp.lang):
            print(f"    [{f.status:7}] {f.expectation}  {f.detail}")
    print("\ncorpus-level")
    for f in corpus:
        print(f"    [{f.status:7}] {f.expectation}  {f.detail}")
    failed = [f for f in (*findings, *corpus) if f.status == FAIL]
    unknown = [f for f in (*findings, *corpus) if f.status == UNKNOWN]
    print(
        f"\n{len(failed)} FAIL, {len(unknown)} UNKNOWN, "
        f"{len(findings) + len(corpus) - len(failed) - len(unknown)} PASS"
    )
    print("sheet: eval/other-lang/expectation-sheet.md (pre-registered 2026-09-02)")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--merge-manifest",
        action="store_true",
        help="append the completed rows to eval/real/corpus/manifest.json",
    )
    group.add_argument(
        "--report",
        action="store_true",
        help="evaluate the pre-registered sheet against the live database",
    )
    parser.add_argument("--statement-timeout", default="30s")
    args = parser.parse_args(argv)
    if args.merge_manifest:
        return merge_manifest()
    return report(args.statement_timeout)


if __name__ == "__main__":
    sys.exit(main())
