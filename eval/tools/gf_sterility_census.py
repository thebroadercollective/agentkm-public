"""G-F SCAFFOLD-STERILITY CENSUS — one real extractor pass over every sterility rendering.

``tests/llm/test_w2_scaffold_sterility.py`` answers a yes/no question per template and
stops at the first failure it is asked about. The per-template *authoring* wave
(sterilize-or-declare, §2.1.1(b)) needs the opposite: a PERSISTED, complete record of what
the real extractor emits from every facts-removed rendering, including the exact claim
payloads, so a human can decide each template's disposition without re-burning GPU time.

This driver is that census. It reproduces the fixed test's call shape EXACTLY —
``render_extractor_call`` over a single chunk, ``km-extract-1``, ``temperature=0.0``, the
PRODUCTION output budget (the window alone since R-144-15; was ``[extraction].max_output_tokens``), and the OI-57 cache defeat
(``cache: {no-cache: true}`` in the request body) — then records, per template:

* the raw envelope's shape (``finish_reason``, ``raw_len``, ``parse_ok``),
* the FULL claims list as emitted, and
* per claim, ``quote_in_rendering``: an exact, case-sensitive substring check of the
  claim's ``span.quote`` against the rendering text.

That last field is the discriminator that matters. A *groundable* leak is real scaffold
text the extractor legitimately read — it is fixable by rewriting the scaffold, or
enumerable verbatim in the worldspec's ``render.scaffold_sterility``. A leak whose quote is
NOT in the rendering is model fabrication: it CANNOT be declared (the offline gate requires
verbatim grounding) and rewriting the scaffold may not remove it.

Two deliberate deviations from the test, both in failure paths only, neither able to change
what the model emits:

* ``read_timeout_s`` = ``[extraction].llm_read_timeout_s`` (1900 s) instead of the client
  default 300 s, so a slow generation is recorded rather than lost to a client timeout.
* ``max_retry_tokens`` = the output cap, so ``generate_verbose``'s empty-``length`` retry
  cannot double past the 65535 context window into a 400.

Concurrency is capped (default 6, owner rule: ~8 concurrent requests per Spark HOST) and a
failed request is retried once before an error row is written; the census never crashes on
one bad template.

Usage::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    python eval/tools/gf_sterility_census.py --round round1

Outputs (under ``--out-dir``):
    census-<round>.jsonl        one row per template, full claim payloads
    summary-<round>.json        totals, leak table, groundable fraction
    authoring-plan-<round>.md   DRAFT per-template disposition table for the orchestrator
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from km.claims.extract import _ext_cfg  # noqa: E402
from km.claims.prompt import render_extractor_call  # noqa: E402
from km.common.config import PlaneUrlsRefused, driver_plane_urls, load_config  # noqa: E402
from km.common.llm import LLMClient  # noqa: E402

LOG = logging.getLogger("gf_sterility_census")

EXTRACT_ENDPOINT = "km-extract-1"
DEFAULT_MANIFEST = REPO_ROOT / "eval" / "synthetic-run" / "gold" / "sterility" / "manifest.json"
DEFAULT_OUT_DIR = REPO_ROOT / "eval" / "reports" / "session-20" / "gf"
RETRY_SLEEP_S = 5.0

#: The test's language rule, verbatim: the doc id's suffix is the only signal.
_RU_SUFFIXES = ("-ru.md", "-ru.txt", "-ru.eml")

#: Markup/enumeration openers: markdown headings, list bullets, numbered items, bold runs.
_MARKUP_LINE = re.compile(r"^\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s|\*\*|={2,}|-{3,})")
#: ``Key: value`` shape — email headers, contract front matter, chat speaker turns, spec rows.
_KV_LINE = re.compile(r"^\s*[^\s:][^:]{0,60}:\s*\S")
#: Sentence-final punctuation, Latin + Cyrillic prose.
_SENTENCE_END = re.compile(r"[.!?…](?:[\"'»)\]]*)\s*$")


# ------------------------------------------------------------------------------- inputs
def load_templates(manifest_path: Path, only_doc: str | None) -> list[dict[str, Any]]:
    """Return manifest template rows (BOTH modes), optionally filtered by substring."""
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    templates: list[dict[str, Any]] = payload["templates"]
    if only_doc:
        templates = [t for t in templates if only_doc in t["doc"]]
    return templates


def language_for(doc: str) -> str:
    """The extractor chunk language, by the rule the fixed sterility test uses."""
    return "ru" if doc.endswith(_RU_SUFFIXES) else "en"


def family_of(doc: str) -> str:
    """The worldspec fact-family lane (``f1``..``f9``) encoded in the doc's basename."""
    name = doc.rsplit("/", 1)[-1]
    match = re.match(r"(f\d+)-", name)
    return match.group(1) if match else "base"


def lane_of(doc: str) -> str:
    """The document-type lane (``chat``, ``paper``, ``textbook``, ...)."""
    parts = doc.split("/")
    return parts[1] if len(parts) > 2 else parts[0]


# ------------------------------------------------------------------- claim inspection
def claim_quote(claim: Any) -> str | None:
    """The verbatim span the extractor claims to have read (``span.quote``).

    Falls back to a top-level ``quote`` so a shape drift degrades to a weaker check
    instead of silently scoring every claim ungroundable.
    """
    if not isinstance(claim, dict):
        return None
    span = claim.get("span")
    if isinstance(span, dict) and isinstance(span.get("quote"), str):
        return span["quote"]
    return claim["quote"] if isinstance(claim.get("quote"), str) else None


def line_containing(text: str, needle: str) -> str | None:
    """The full source line the first occurrence of ``needle`` starts on."""
    idx = text.find(needle)
    if idx < 0:
        return None
    start = text.rfind("\n", 0, idx) + 1
    end = text.find("\n", idx)
    return text[start:] if end < 0 else text[start:end]


def leak_character(text: str, quote: str | None) -> str:
    """Classify ONE leaked claim's source text: ``metadata``, ``narrative`` or ``ungrounded``.

    The distinction drives the disposition: header/metadata scaffolding (titles, ``Key:
    value`` front matter, email headers, chat speaker prefixes) is scaffolding a rewrite can
    sterilize; a narrative prose sentence is usually load-bearing for the template's shape,
    so declaring it is cheaper than rewriting it. ``ungrounded`` means the quote is not in
    the rendering at all — the claim is fabricated and can be neither declared (the offline
    gate needs verbatim grounding) nor reliably removed by editing the scaffold.
    """
    if not quote:
        return "ungrounded"
    line = line_containing(text, quote)
    if line is None:
        return "ungrounded"
    stripped = line.strip()
    if _MARKUP_LINE.match(line):
        # A heading is metadata; a bullet carrying a full sentence is prose in a list.
        return "narrative" if _SENTENCE_END.search(stripped) and len(stripped) >= 60 else "metadata"
    if _SENTENCE_END.search(stripped) and len(stripped) >= 60:
        return "narrative"
    if _KV_LINE.match(line):
        return "metadata"
    return "metadata" if len(stripped) < 60 else "narrative"


# ------------------------------------------------------------------------ one request
def build_messages(text: str, language: str) -> list[dict[str, Any]]:
    """The exact extractor call the fixed sterility test builds."""
    return render_extractor_call(
        [{"id": "0", "language": language, "section": "", "text": text}],
        known_attributes=[],
        known_concepts=None,
        reference_plane=False,
    )


#: Bare control characters that are illegal inside a JSON string literal.
_BARE_CONTROL = re.compile(r"[\x00-\x1f]")


def repair_control_chars(raw: str) -> str:
    """Escape bare control characters that sit INSIDE a JSON string literal.

    A rendering whose lines are tab-separated (the xlsx register sheets) makes the
    extractor quote a whole row verbatim, TABs and all, and it emits them raw — the
    envelope is then invalid JSON for one character's sake and the whole row would be
    scored as if the model had said nothing. This walks the raw text tracking whether
    it is inside a string, and escapes only the control characters found there;
    structural whitespace between tokens is untouched, so a genuinely malformed
    envelope still fails.
    """
    out: list[str] = []
    in_string = False
    escaped = False
    for ch in raw:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            elif _BARE_CONTROL.match(ch):
                out.append({"\t": "\\t", "\n": "\\n", "\r": "\\r"}.get(ch, f"\\u{ord(ch):04x}"))
                continue
        elif ch == '"':
            in_string = True
        out.append(ch)
    return "".join(out)


def parse_envelope(raw: str) -> tuple[bool, str | None, list, list, list]:
    """Parse the pinned ``{"chunks": {"<id>": {...}}}`` envelope.

    Returns ``(parse_ok, parse_error, entities, relations, claims)``. Iterating
    ``payload.values()`` instead of ``payload["chunks"].values()`` is the session-19 G-F
    defect that made the shipped gate vacuous — the envelope is unwrapped explicitly here
    and any other shape is an error, never an empty claim list.
    """
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        return False, f"json: {exc}", [], [], []
    if not isinstance(payload, dict):
        return False, f"top-level is {type(payload).__name__}, not object", [], [], []
    chunks = payload.get("chunks")
    if not isinstance(chunks, dict):
        return False, f"missing 'chunks' envelope (keys={sorted(payload)!r})", [], [], []
    entities: list = []
    relations: list = []
    claims: list = []
    for block in chunks.values():
        if not isinstance(block, dict):
            continue
        entities.extend(block.get("entities") or [])
        relations.extend(block.get("relations") or [])
        claims.extend(block.get("claims") or [])
    return True, None, entities, relations, claims


def census_one(
    client: LLMClient,
    template: dict[str, Any],
    sterility_dir: Path,
    output_cap: int,
    read_timeout_s: float,
) -> dict[str, Any]:
    """Run ONE template through the real extractor and build its census row."""
    doc = template["doc"]
    rendering_path = sterility_dir / template["rendering"]
    text = rendering_path.read_text(encoding="utf-8")
    language = language_for(doc)
    messages = build_messages(text, language)
    # R-144-15: production's budget for this prompt — the ceiling less a char/4 prompt estimate
    budget = max(1, output_cap - sum(len(str(m.get("content", ""))) for m in messages) // 4)

    row: dict[str, Any] = {
        "doc": doc,
        "mode": template["mode"],
        "rendering": template["rendering"],
        "language": language,
        "family": family_of(doc),
        "lane": lane_of(doc),
        "rendering_chars": len(text),
        "declared_scaffold_claims": template.get("expected_scaffold_claims") or [],
        # Optional manifest passthroughs (the D-D d3d5 manifest carries them; the
        # generator's sterility manifest does not, and `.get` keeps that a no-op).
        "source_type": template.get("source_type"),
        "format": template.get("format"),
        "worldspec_doc_path": template.get("worldspec_doc_path"),
        "endpoint": EXTRACT_ENDPOINT,
        "max_tokens": budget,
        "temperature": 0.0,
    }

    raw = ""
    finish_reason: str | None = None
    stop_reason: str | None = None
    error: str | None = None
    attempts = 0
    started = time.monotonic()
    for attempt in (1, 2):
        attempts = attempt
        try:
            raw, finish_reason, stop_reason = client.generate_verbose(
                messages,
                model=EXTRACT_ENDPOINT,
                max_tokens=budget,
                temperature=0.0,
                # OI-57: a cached "zero claims" would prove nothing. Same body key the
                # fixed test injects, via the sanctioned extra_body path (OI-68 merge
                # order guarantees it cannot override model/temperature/max_tokens).
                extra_body={"cache": {"no-cache": True}},
                read_timeout_s=read_timeout_s,
                max_retry_tokens=budget,
            )
            error = None
            break
        except Exception as exc:  # noqa: BLE001 — an error ROW beats a dead census
            error = f"{type(exc).__name__}: {exc}"
            LOG.warning("%s attempt %d failed: %s", doc, attempt, error)
            if attempt == 1:
                time.sleep(RETRY_SLEEP_S)
    row["elapsed_s"] = round(time.monotonic() - started, 2)
    row["attempts"] = attempts
    row["error"] = error
    row["ok"] = error is None
    row["finish_reason"] = finish_reason
    row["stop_reason"] = stop_reason
    row["raw_len"] = len(raw)

    if error is not None:
        row.update(parse_ok=False, parse_error=None, n_entities=0, n_relations=0, n_claims=0)
        row["claims"] = []
        row["character_counts"] = {}
        row["groundable_n"] = 0
        return row

    parse_ok, parse_error, entities, relations, claims = parse_envelope(raw)
    # Second chance ONLY for the bare-control-character class (see repair_control_chars).
    # Recorded, never silent: a repaired row is measured, but the report says so.
    row["parse_repaired"] = False
    if not parse_ok:
        repaired = repair_control_chars(raw)
        if repaired != raw:
            r_ok, r_err, r_ent, r_rel, r_claims = parse_envelope(repaired)
            if r_ok:
                row["parse_repaired"] = True
                row["parse_error_original"] = parse_error
                parse_ok, parse_error, entities, relations, claims = (
                    r_ok,
                    r_err,
                    r_ent,
                    r_rel,
                    r_claims,
                )
    annotated: list[Any] = []
    characters: Counter[str] = Counter()
    groundable = 0
    for claim in claims:
        quote = claim_quote(claim)
        in_rendering = bool(quote) and quote in text
        character = leak_character(text, quote)
        characters[character] += 1
        groundable += int(in_rendering)
        if isinstance(claim, dict):
            annotated.append(
                {**claim, "quote_in_rendering": in_rendering, "leak_character": character}
            )
        else:
            annotated.append(
                {
                    "_non_object_claim": claim,
                    "quote_in_rendering": False,
                    "leak_character": "ungrounded",
                }
            )

    row.update(
        parse_ok=parse_ok,
        parse_error=parse_error,
        n_entities=len(entities),
        n_relations=len(relations),
        n_claims=len(claims),
        claims=annotated,
        groundable_n=groundable,
        character_counts=dict(characters),
    )
    if not parse_ok:
        row["raw_head"] = raw[:2000]
    return row


# --------------------------------------------------------------------------- reporting
#: A narrative leak this large is a template whose PROSE is the fixture; enumerating it is
#: cheaper and safer than rewriting the document's substance. Below it, a rewrite is usually
#: one or two sentences of work — which is why the small-N tier is only ``medium`` confidence.
BULK_NARRATIVE_N = 6


#: `INELIGIBLE_SOURCE_TYPES` — these source types are never extracted in the run, so a
#: leak measured on one cannot reach the precision denominator. Kept as a literal (this
#: is a standalone repo tool); asserted against the real tuple by `_check_ineligible`.
INELIGIBLE_SOURCE_TYPES = ("code", "spreadsheet")


def _rewrite_only_disposition(row: dict[str, Any]) -> tuple[str, str, str]:
    """Disposition under D-D's REWRITE-ONLY rule (brief §2 D-D, OI-166).

    The `declared` branch does not exist for `owner="authored"` rows: the
    sterility-manifest/carve machinery is generator-only, and D5's OCR-noised run-time
    quotes would defeat quote-grounding anyway. So every leak is either rewritten, or
    ACCEPTED WITH A NUMBER — and the two accept classes are named, not implied.
    """
    n = row["n_claims"]
    if row.get("source_type") in INELIGIBLE_SOURCE_TYPES:
        return (
            "accept-ineligible",
            "high",
            f"source_type={row['source_type']} is in extract.INELIGIBLE_SOURCE_TYPES — these "
            f"{n} claim(s) are measured on a facts-removed rendering but the run NEVER extracts "
            "this document, so they cannot reach the precision denominator. Contorting the "
            "format to silence them would change what the D3 parse/table path exercises.",
        )
    counts = row.get("character_counts") or {}
    if counts.get("metadata", 0) == n and n:
        return (
            "accept-floor-or-rewrite",
            "medium",
            f"all {n} claim(s) sit on header/metadata lines. If they are the title/Subject/"
            "chat-prefix class the wave treats as unauthorable, ACCEPT WITH THE NUMBER; if the "
            "line is scaffold the builder owns (a quoted-reply block, a synthetic signature), "
            "rewrite it.",
        )
    return (
        "sterilize",
        "medium" if n <= 5 else "low",
        f"{n} claim(s) on builder-owned text — rewrite it. `declared` is NOT available for "
        "authored rows (D-D rewrite-only).",
    )


def disposition_for(row: dict[str, Any]) -> tuple[str, str, str]:
    """DRAFT disposition for one leaking template: ``(recommendation, confidence, note)``.

    ``sterilize`` = rewrite the builder's scaffold so the claim-bearing text is gone.
    ``declared``  = enumerate the claims verbatim in ``render.scaffold_sterility`` and carve
    them out of the precision denominator by name.

    Confidence is ``high`` / ``medium`` / ``low`` and is the honest part of this function.
    ``high`` = the evidence points one way (F6 fixture prose, a pure header/title leak, a
    bulk prose leak). ``medium`` = both dispositions are defensible and the recommendation is
    a cost judgement, not a finding. ``low`` = the evidence CONFLICTS (mixed character, an
    ungroundable claim in the set, an even split) — read the claims before acting.
    """
    n = row["n_claims"]
    counts = row.get("character_counts") or {}
    narrative = counts.get("narrative", 0)
    metadata = counts.get("metadata", 0)
    ungrounded = counts.get("ungrounded", 0)
    is_f6 = row["family"] == "f6"
    ung_note = f"; {ungrounded} claim(s) are NOT verbatim in the rendering and cannot be declared"

    if row["groundable_n"] == 0:
        return (
            "sterilize",
            "low",
            "no quote is verbatim in the rendering — declaring is IMPOSSIBLE (the offline "
            "gate requires verbatim grounding); a rewrite may not remove a fabricated claim "
            "either, so this row needs eyes",
        )
    if is_f6:
        return (
            "declared",
            "low" if ungrounded else "high",
            "F6 homonym/textbook lane — the prose IS the fixture (the family exists to make "
            "one surface mean two things); rewriting it changes what W2 measures"
            + (ung_note if ungrounded else ""),
        )
    if narrative > metadata and n >= BULK_NARRATIVE_N:
        return (
            "declared",
            "low" if (ungrounded or metadata) else "high",
            f"{narrative}/{n} claims sit on narrative prose — too much substance to rewrite "
            "safely; enumerate it"
            + (
                f"; {metadata} metadata-shaped leak(s) could be sterilized first"
                if metadata
                else ""
            )
            + (ung_note if ungrounded else ""),
        )
    if narrative > metadata:
        return (
            "sterilize",
            "low" if (ungrounded or metadata) else "medium",
            f"only {narrative} narrative sentence(s) leak — a targeted scaffold rewrite is "
            "usually cheaper than a verbatim enumeration, BUT declare instead if the sentence "
            "is load-bearing for the template's shape (this is a cost call, not a finding)"
            + (f"; plus {metadata} metadata-shaped leak(s)" if metadata else "")
            + (ung_note if ungrounded else ""),
        )
    if metadata > narrative:
        return (
            "sterilize",
            "low" if (ungrounded or narrative) else "high",
            f"{metadata}/{n} claims sit on header/metadata lines (titles, Key: value front "
            "matter, chat acknowledgements) — a scaffold rewrite removes them outright"
            + (f"; {narrative} narrative leak(s) may survive the rewrite" if narrative else "")
            + (ung_note if ungrounded else ""),
        )
    return (
        "sterilize",
        "low",
        f"even split ({metadata} metadata / {narrative} narrative) — read the claims before "
        "choosing; a partial sterilize may still leave a declared remainder"
        + (ung_note if ungrounded else ""),
    )


def build_summary(rows: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    """Totals, leak table (sorted by ``n_claims`` desc) and the groundable fraction."""
    sterile = [r for r in rows if r["mode"] == "sterile"]
    declared = [r for r in rows if r["mode"] == "declared"]
    leaking = [r for r in sterile if r["n_claims"] > 0]
    errors = [r for r in rows if not r["ok"]]
    parse_failures = [r for r in rows if r["ok"] and not r["parse_ok"]]
    # M-2: a row whose envelope did not parse said NOTHING WE CAN READ — it is
    # UNMEASURED, not clean. The previous `clean = sterile - leaking` arithmetic
    # silently counted every parse failure as a zero-claim pass (sp-b14 was
    # reported clean in four consecutive rounds while failing to parse in all four).
    unmeasured = [r for r in sterile if not r["ok"] or not r["parse_ok"]]
    clean_rows = [r for r in sterile if r["ok"] and r["parse_ok"] and r["n_claims"] == 0]
    repaired = [r for r in rows if r.get("parse_repaired")]

    total_claims = sum(r["n_claims"] for r in sterile)
    total_groundable = sum(r["groundable_n"] for r in sterile)
    characters: Counter[str] = Counter()
    for row in sterile:
        characters.update(row.get("character_counts") or {})

    rewrite_only = bool(meta.get("rewrite_only"))
    table = []
    for row in sorted(leaking, key=lambda r: (-r["n_claims"], r["doc"])):
        rec, confidence, note = (
            _rewrite_only_disposition(row) if rewrite_only else disposition_for(row)
        )
        table.append(
            {
                "doc": row["doc"],
                "family": row["family"],
                "lane": row["lane"],
                "language": row["language"],
                "n_claims": row["n_claims"],
                "groundable_n": row["groundable_n"],
                "character_counts": row.get("character_counts") or {},
                "finish_reason": row["finish_reason"],
                "recommended_disposition": rec,
                "confidence": confidence,
                "uncertain": confidence != "high",
                "note": note,
            }
        )

    return {
        **meta,
        "totals": {
            "templates": len(rows),
            "sterile_mode": len(sterile),
            "declared_mode": len(declared),
            "requests_ok": len(rows) - len(errors),
            "request_errors": len(errors),
            "parse_failures": len(parse_failures),
        },
        "leak_count": len(leaking),
        # clean = measured AND silent. unmeasured is its own bucket and the three
        # must add up: leak + clean + unmeasured == sterile.
        "clean_count": len(clean_rows),
        "unmeasured_count": len(unmeasured),
        "unmeasured_docs": [
            {
                "doc": r["doc"],
                "ok": r["ok"],
                "parse_ok": r["parse_ok"],
                "reason": r["error"] or r.get("parse_error"),
            }
            for r in unmeasured
        ],
        "parse_repaired_count": len(repaired),
        "parse_repaired_docs": [r["doc"] for r in repaired],
        "total_claims": total_claims,
        "total_groundable": total_groundable,
        "groundable_fraction": round(total_groundable / total_claims, 4) if total_claims else None,
        "claim_character_counts": dict(characters),
        "entities_total": sum(r["n_entities"] for r in sterile),
        "relations_total": sum(r["n_relations"] for r in sterile),
        "disposition_counts": dict(Counter(r["recommended_disposition"] for r in table)),
        "confidence_counts": dict(Counter(r["confidence"] for r in table)),
        "uncertain_count": sum(1 for r in table if r["uncertain"]),
        "leaks_by_lane": {
            lane: {
                "templates": sum(1 for r in table if r["lane"] == lane),
                "claims": sum(r["n_claims"] for r in table if r["lane"] == lane),
                "sterilize": sum(
                    1
                    for r in table
                    if r["lane"] == lane and r["recommended_disposition"] == "sterilize"
                ),
                "declared": sum(
                    1
                    for r in table
                    if r["lane"] == lane and r["recommended_disposition"] == "declared"
                ),
            }
            for lane in sorted({r["lane"] for r in table})
        },
        "error_docs": [{"doc": r["doc"], "error": r["error"]} for r in errors],
        "parse_failure_docs": [
            {"doc": r["doc"], "parse_error": r["parse_error"]} for r in parse_failures
        ],
        "declared_mode_rows": [
            {
                "doc": r["doc"],
                "n_claims": r["n_claims"],
                "groundable_n": r["groundable_n"],
                "declared_scaffold_claims": r["declared_scaffold_claims"],
            }
            for r in declared
        ],
        "leak_table": table,
    }


def _md_escape(value: str) -> str:
    return value.replace("|", "\\|")


def render_authoring_plan(summary: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    """The DRAFT per-template disposition markdown the orchestrator adjudicates."""
    table = summary["leak_table"]
    counts = summary["disposition_counts"]
    by_doc = {r["doc"]: r for r in rows}
    out: list[str] = []
    out.append(f"# G-F sterility — DRAFT authoring plan ({summary['round']})")
    out.append("")
    out.append(
        f"Generated {summary['generated_at']} from `{summary['census_file']}` — one real "
        f"`{EXTRACT_ENDPOINT}` pass per template at the production output cap "
        f"({summary['max_tokens']} tokens, temperature 0.0, cache defeated per OI-57)."
    )
    out.append("")
    out.append("**This is a DRAFT.** Every recommendation below is a heuristic over where the")
    out.append("leaked claim's quote sits in the rendering; the orchestrator decides. The")
    out.append("`conf` column is the honest part: `high` = the evidence points one way;")
    out.append("`med` = both dispositions are defensible and the pick is a COST judgement, not")
    out.append("a finding; `low` = the evidence conflicts (mixed character, an ungroundable")
    out.append("claim in the set, an even split) — read the claims in the census before acting.")
    out.append("")
    out.append("## Headline")
    out.append("")
    out.append(
        f"- templates measured: **{summary['totals']['templates']}** "
        f"({summary['totals']['sterile_mode']} declared `sterile`, "
        f"{summary['totals']['declared_mode']} already `declared`)"
    )
    out.append(
        f"- sterile templates that LEAK: **{summary['leak_count']}** "
        f"(clean: {summary['clean_count']})"
    )
    out.append(
        f"- spurious claims emitted: **{summary['total_claims']}**, of which "
        f"**{summary['total_groundable']}** are verbatim-groundable in the rendering "
        f"(fraction {summary['groundable_fraction']})"
    )
    out.append(f"- claim character mix: {summary['claim_character_counts']}")
    out.append(
        f"- draft dispositions: **{counts.get('sterilize', 0)} sterilize**, "
        f"**{counts.get('declared', 0)} declared** "
        f"(confidence {summary['confidence_counts']}; "
        f"{summary['uncertain_count']} are NOT high-confidence)"
    )
    out.append(f"- leaks by lane: {summary['leaks_by_lane']}")
    if summary["totals"]["request_errors"]:
        out.append(
            f"- ⚠ request errors: {summary['totals']['request_errors']} "
            f"(see `error_docs` in the summary JSON — these templates are UNMEASURED)"
        )
    if summary["totals"]["parse_failures"]:
        out.append(
            f"- ⚠ unparseable extractor output: {summary['totals']['parse_failures']} "
            f"(see `parse_failure_docs`)"
        )
    out.append("")
    out.append("## Disposition table")
    out.append("")
    out.append("`sterilize` = rewrite the builder's scaffold so the claim-bearing text is gone.")
    out.append("`declared` = enumerate the claims verbatim in the worldspec's")
    out.append("`render.scaffold_sterility` so they are carved out of the precision denominator")
    out.append("by name. A claim whose quote is not verbatim in the rendering CANNOT be declared.")
    out.append("")
    out.append("| doc | fam | n_claims | groundable | leak character | disposition | conf | note |")
    out.append("|---|---|---:|---:|---|---|---|---|")
    for entry in table:
        chars = entry["character_counts"]
        char_cell = ", ".join(f"{k} {v}" for k, v in sorted(chars.items())) or "—"
        fam = entry["family"] + (" **F6**" if entry["family"] == "f6" else "")
        conf = {"high": "high", "medium": "med ⚠", "low": "**low** ⚠"}[entry["confidence"]]
        out.append(
            f"| `{_md_escape(entry['doc'])}` | {fam} | {entry['n_claims']} | "
            f"{entry['groundable_n']} | {char_cell} | **{entry['recommended_disposition']}** | "
            f"{conf} | {_md_escape(entry['note'])} |"
        )
    out.append("")

    f6 = [e for e in table if e["family"] == "f6"]
    out.append("## F6 family (homonym / textbook lane)")
    out.append("")
    if f6:
        out.append(
            "These templates exist to make one surface mean two things. Their narrative prose "
            "is the fixture, not decoration — rewriting it changes what W2 measures, so the "
            "default here is `declared`."
        )
        out.append("")
        for entry in f6:
            out.append(
                f"- `{entry['doc']}` — {entry['n_claims']} claim(s), "
                f"{entry['groundable_n']} groundable → **{entry['recommended_disposition']}**"
            )
    else:
        out.append("No F6-family template leaks in this round.")
    out.append("")

    out.append("## Clean templates (no action)")
    out.append("")
    # M-2: parse_ok is REQUIRED. A row whose envelope did not parse is unmeasured and
    # gets its own section below — it must never appear here.
    clean = [
        r["doc"]
        for r in rows
        if r["mode"] == "sterile" and r["ok"] and r["parse_ok"] and r["n_claims"] == 0
    ]
    out.append(f"{len(clean)} sterile template(s) parsed cleanly and emitted zero claims:")
    out.append("")
    for doc in sorted(clean):
        out.append(f"- `{doc}`")
    out.append("")

    out.append("## UNMEASURED templates (never 'clean')")
    out.append("")
    unmeasured = summary.get("unmeasured_docs") or []
    if unmeasured:
        out.append(
            f"**{len(unmeasured)}** sterile template(s) produced no readable answer (request "
            "error or unparseable envelope). Their leak state is UNKNOWN — not zero."
        )
        out.append("")
        for entry in unmeasured:
            out.append(
                f"- `{_md_escape(entry['doc'])}` — ok={entry['ok']} parse_ok={entry['parse_ok']}"
                f" — {_md_escape(str(entry['reason']))}"
            )
    else:
        out.append("None — every sterile template returned a parseable envelope.")
    out.append("")
    if summary.get("parse_repaired_count"):
        out.append(
            f"{summary['parse_repaired_count']} row(s) parsed only after the bare-control-"
            "character repair (tab/newline inside a quoted span); they ARE measured, and are "
            f"listed here for audit: {', '.join('`' + d + '`' for d in summary['parse_repaired_docs'])}"
        )
        out.append("")

    out.append("## Already-declared templates (verify, do not author)")
    out.append("")
    for entry in summary["declared_mode_rows"]:
        row = by_doc.get(entry["doc"], {})
        quotes = [
            c.get("span", {}).get("quote") for c in row.get("claims", []) if isinstance(c, dict)
        ]
        out.append(
            f"- `{entry['doc']}` — extractor emitted {entry['n_claims']} claim(s) "
            f"({entry['groundable_n']} groundable); worldspec enumerates "
            f"{len(entry['declared_scaffold_claims'])}."
        )
        for quote in quotes:
            out.append(f"  - emitted quote: `{_md_escape(str(quote))}`")
        for quote in entry["declared_scaffold_claims"]:
            out.append(f"  - worldspec declares: `{_md_escape(str(quote))}`")
    out.append("")

    if summary["error_docs"] or summary["parse_failure_docs"]:
        out.append("## Unmeasured / unparseable")
        out.append("")
        for entry in summary["error_docs"]:
            out.append(f"- ERROR `{entry['doc']}` — {_md_escape(entry['error'])}")
        for entry in summary["parse_failure_docs"]:
            out.append(f"- PARSE-FAIL `{entry['doc']}` — {_md_escape(str(entry['parse_error']))}")
        out.append("")
    return "\n".join(out) + "\n"


# -------------------------------------------------------------------------------- main
def driver_config() -> Any:
    """The loaded configuration bound to the plane EXPORTED in this process (OI-959): ``KM_LLM_BASE_URL`` and
    ``KM_DISPATCH_URL`` from the process environment only, never the /etc/km/env fallback (where the old
    ``cfg.llm_base_url`` guard could never fire); both are required because every request self-admits through the
    dispatcher (PLANE.06). SystemExit when either URL or the key is unset."""
    try:
        cfg = driver_plane_urls().apply(load_config())
    except PlaneUrlsRefused as exc:
        raise SystemExit(f"{exc} — run `set -a; . /etc/km/env; set +a` first.") from exc
    if not cfg.llm_api_key:
        raise SystemExit("KM_LLM_API_KEY is not set — run `set -a; . /etc/km/env; set +a` first.")
    return cfg


def build_client() -> LLMClient:
    return LLMClient(driver_config())


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--round", default="round1", help="tag for the output filenames")
    parser.add_argument(
        "--concurrency",
        type=int,
        default=6,
        help="in-flight extractor requests (owner rule: ~8 per Spark host; leave headroom)",
    )
    parser.add_argument("--only-doc", default=None, help="substring filter over the doc id")
    parser.add_argument(
        "--rewrite-only",
        action="store_true",
        help=(
            "D-D / OI-166 mode for owner='authored' rows: the `declared` disposition does "
            "NOT exist (the carve machinery is generator-only), so every leak is dispositioned "
            "sterilize / accept-ineligible / accept-floor-or-rewrite"
        ),
    )
    parser.add_argument(
        "--rebuild-from",
        type=Path,
        default=None,
        help=(
            "re-render summary + authoring plan from an EXISTING census jsonl and make NO "
            "model calls (use after tuning the disposition heuristic — the measurement is "
            "the expensive half and must not be re-burned to change a recommendation)"
        ),
    )
    return parser.parse_args(argv)


def rebuild(args: argparse.Namespace) -> int:
    """Re-render the derived artifacts from a persisted census. No model calls."""
    census_path: Path = args.rebuild_from.resolve()
    rows = [
        json.loads(line) for line in census_path.read_text(encoding="utf-8").splitlines() if line
    ]
    out_dir: Path = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = out_dir / f"summary-{args.round}.json"
    plan_path = out_dir / f"authoring-plan-{args.round}.md"
    prior = summary_path.read_text(encoding="utf-8") if summary_path.is_file() else "{}"
    meta = {
        k: v
        for k, v in json.loads(prior).items()
        if k
        in {
            "round",
            "manifest",
            "endpoint",
            "max_tokens",
            "temperature",
            "read_timeout_s",
            "concurrency",
            "cache_defeated",
            "only_doc",
            "rewrite_only",
            "worldspec_version",
            "wall_s",
            "measured_at",
            "generated_at",
        }
    }
    # The MEASUREMENT time is a property of the census; only the rendering is new.
    meta["measured_at"] = meta.get("measured_at") or meta.get("generated_at")
    meta.update(
        round=args.round,
        rewrite_only=bool(args.rewrite_only) or bool(meta.get("rewrite_only")),
        census_file=census_path.name,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        rebuilt_from=str(census_path.name),
    )
    summary = build_summary(rows, meta)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    plan_path.write_text(render_authoring_plan(summary, rows), encoding="utf-8")
    LOG.info(
        "rebuilt from %s: leak %d/%d, %d claims (%d groundable) — wrote %s, %s",
        census_path.name,
        summary["leak_count"],
        summary["totals"]["sterile_mode"],
        summary["total_claims"],
        summary["total_groundable"],
        summary_path.name,
        plan_path.name,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.rebuild_from is not None:
        return rebuild(args)

    manifest = args.manifest.resolve()
    sterility_dir = manifest.parent
    templates = load_templates(manifest, args.only_doc)
    if not templates:
        raise SystemExit(f"no templates in {manifest} (filter={args.only_doc!r})")

    cfg = load_config()
    ext = _ext_cfg(cfg)
    # R-144-15: no fixed output cap — the ceiling is window - margin; each call sends it less its prompt estimate
    output_cap = int(ext["context_window_tokens"]) - int(ext["context_margin_tokens"])
    read_timeout_s = float(ext["llm_read_timeout_s"])
    client = build_client()

    out_dir: Path = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    census_path = out_dir / f"census-{args.round}.jsonl"
    summary_path = out_dir / f"summary-{args.round}.json"
    plan_path = out_dir / f"authoring-plan-{args.round}.md"

    LOG.info(
        "census: %d template(s), endpoint=%s cap=%d timeout=%.0fs concurrency=%d -> %s",
        len(templates),
        EXTRACT_ENDPOINT,
        output_cap,
        read_timeout_s,
        args.concurrency,
        census_path,
    )

    rows: list[dict[str, Any]] = []
    lock = threading.Lock()
    started = time.monotonic()

    # Rows are appended as they land (a long census must survive a crash), then re-sorted
    # into manifest order for the committed artifact.
    with census_path.open("w", encoding="utf-8") as handle:

        def run(template: dict[str, Any]) -> dict[str, Any]:
            row = census_one(client, template, sterility_dir, output_cap, read_timeout_s)
            with lock:
                rows.append(row)
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                handle.flush()
                LOG.info(
                    "[%3d/%3d] %-58s claims=%-3d groundable=%-3d finish=%s%s",
                    len(rows),
                    len(templates),
                    row["doc"],
                    row["n_claims"],
                    row["groundable_n"],
                    row["finish_reason"],
                    "" if row["ok"] else f" ERROR {row['error']}",
                )
            return row

        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            list(pool.map(run, templates))

    order = {t["doc"]: i for i, t in enumerate(templates)}
    rows.sort(key=lambda r: order[r["doc"]])
    census_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )

    meta = {
        "round": args.round,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "manifest": str(manifest.relative_to(REPO_ROOT)),
        "census_file": census_path.name,
        "endpoint": EXTRACT_ENDPOINT,
        "max_tokens": output_cap,
        "temperature": 0.0,
        "read_timeout_s": read_timeout_s,
        "concurrency": args.concurrency,
        "cache_defeated": True,
        "only_doc": args.only_doc,
        "rewrite_only": bool(args.rewrite_only),
        "worldspec_version": json.loads(manifest.read_text(encoding="utf-8")).get(
            "worldspec_version"
        ),
        "wall_s": round(time.monotonic() - started, 1),
    }
    summary = build_summary(rows, meta)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    plan_path.write_text(render_authoring_plan(summary, rows), encoding="utf-8")

    LOG.info(
        "leak %d/%d sterile templates, %d claims (%d groundable) — wrote %s, %s, %s",
        summary["leak_count"],
        summary["totals"]["sterile_mode"],
        summary["total_claims"],
        summary["total_groundable"],
        census_path.name,
        summary_path.name,
        plan_path.name,
    )
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
