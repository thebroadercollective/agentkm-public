#!/usr/bin/env python3
"""OI-983 — the English-attribute-surface census on fa-chunk claims (Wave 10 charter 3.7). READ ONLY.

The instrument of ``eval/reports/session-143/lanes/s143-oi983/CARD-measure.txt`` (Rev 2). On one store (a clone arm):
how many claims on fa-labelled chunks (the chunks the lever acts on) carry a Latin-script ``attribute_surface`` that their
own chunk does not write, and how many of them resolve bound to an attribute an English document also uses (the
cross-document link D-422 counted). Beside it, the DESIGNED path the lever also removes (an Arabic-script surface bound to
an English-document attribute) and the Persian-quote claims on chunks the lever does not act on.

OUTPUTS (LANE.09). ``census`` writes per-class counts AND one row per document keyed by the document's ``sha256`` (the
pairing key between arms; no text, no surface, no doc_id), so it REFUSES an ``--out`` with no ``local-only`` directory
component. ``verdict`` reads two census files and writes counts, rates, dispositions, the verdict and its bootstrap
repeatability only (no key): that file may be committed. ``synth-good`` / ``synth-bad`` write the C3 cases derived from a
baseline census (keys kept: local-only too).

DEFINITIONS (pinned by ``tests/integration/test_oi983_census.py`` and ``tests/unit/eval_tools/test_oi983_verdict.py``):
  * population: every document with a ``fa`` chunk (any status), plus any active/degraded document holding a
    Persian-quote claim; class ``fa`` (fa chunks only), ``mixed`` (fa and another language), ``other`` (no fa chunk);
  * a live claim: ``superseded_by IS NULL``; a Persian-quote claim: its quote carries an Arabic-script letter
    (``km.common.fa_fold.ARABIC_LETTER``: category L only, so digits, marks and separators do not count);
  * PRIMARY claims (``p_*``): live claims on ``fa``-labelled chunks. OFF-SCOPE claims (``o_*``): Persian-quote claims on
    chunks with another label (the lever does not act there);
  * LATIN surface (D-416 / D-422's measure): carries an ASCII letter and no Arabic-script letter;
  * FOREIGN surface (the card's primary): a Latin surface that its own chunk does not write — compared after folding case
    and whitespace (every Unicode space / line break -> one space, zero-width characters removed, ends trimmed);
  * an English document: an ``en`` chunk and no ``fa`` chunk; "en-shared": the claim's attribute_id is also the
    attribute of a live claim on an English document; DESIGNED (``p_designed_en_shared``): an Arabic-script surface
    that is en-shared — the convergence path (Persian surface + English attribute_hint) the lever removes too;
  * marker: ``documents.meta.extract_known_attributes`` absent -> ``none`` (extract skipped the document), present with
    an ``evidenced_only`` object -> ``evidenced``, else ``plain``; ``hint_enum`` read from the same object;
  * status class: ``ok`` (active/degraded), ``lever_loss`` (quarantined with a code in LEVER_LOSS_CODES: an extraction
    outcome the lever can cause), ``plane_loss`` (any other status or code);
  * chunks: only the chunks extract reads (``load_extract_doc``: kind text/table, not quoted, extract_eligible,
    retrievable) class a document and count as fa, exactly the chunks the lever acts on (r2 MINOR-2); FOREIGN compares
    with the chunk text AND its section path (the model sees both);
  * a partial re-extract (``only_chunks``) of non-fa chunks rewrites the marker without ``evidenced_only``: not reachable
    on fresh arms (every arm is a whole-document drain).

COST: aggregate passes over km.claims joined to km.chunks (by primary key) and km.documents; at the ING-2 clone size
(~166k claims) seconds. READ ONLY transaction, ``statement_timeout = '600s'``. MIG.06/07 apply before pointing it at a
production-size store.

Usage:  python eval/tools/oi983_census.py census --expect-db <database name> --out <run-root>/local-only/<arm>.json
        (KM_DATABASE_URL names the arm's store; refused unless current_database() equals --expect-db)
        python eval/tools/oi983_census.py verdict --base <A.json> --fix <B.json> --profile main|pilot --out <json>
        python eval/tools/oi983_census.py synth-good|synth-bad|synth-bad-recall --base <A.json> --out <local-only/x.json>
        python eval/tools/oi983_census.py noise --base <A.json> --rerun <A2.json> --out <json>
        python eval/tools/oi983_census.py power --base <A.json> --n-fa 70 --out <json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from pathlib import Path

from sqlalchemy import text


def _class_of(chars: frozenset[str]) -> str:
    """A regex bracket class for ``chars``, as code-point ranges (no invisible code point in this source)."""
    cps = sorted(ord(c) for c in chars)
    parts: list[str] = []
    i = 0
    while i < len(cps):
        j = i
        while j + 1 < len(cps) and cps[j + 1] == cps[j] + 1:
            j += 1
        parts.append(chr(cps[i]) if i == j else f"{chr(cps[i])}-{chr(cps[j])}")
        i = j + 1
    return "[" + "".join(parts) + "]"


def _arabic_letters() -> frozenset[str]:
    from km.common.fa_fold import ARABIC_LETTER

    return ARABIC_LETTER


LATIN_LETTER_CLASS = "[A-Za-z]"
#: Whitespace folded to one space before the verbatim test (EVAL.03): ASCII space/controls, NBSP, the U+2000 run,
#: line/paragraph separators, narrow NBSP, medium math space, ideographic space. Zero-width characters are removed.
_SPACE_CPS = (
    0x09,
    0x0A,
    0x0B,
    0x0C,
    0x0D,
    0x20,
    0x85,
    0xA0,
    *range(0x2000, 0x200B),
    0x2028,
    0x2029,
    0x202F,
    0x205F,
    0x3000,
)
_ZW_CPS = (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF)
SPACE_CLASS = _class_of(frozenset(chr(c) for c in _SPACE_CPS)) + "+"
ZW_CLASS = _class_of(frozenset(chr(c) for c in _ZW_CPS))
#: Quarantine codes the lever can cause (an extraction outcome); every other non-ok state is a plane loss.
LEVER_LOSS_CODES = ("EXTRACT_JSON", "CITATION_FAIL", "EXTRACT_CONF")
#: Controller rulings D-562 / D-581 (s143, pre-B, disposition-only card amendments A1 / A2): an active/degraded document
#: whose resolve job FAILED (every attempt) with ANY reason code and never completed is a plane loss, read from the job
#: rows themselves (never from its claim count); counted under ``plane_loss_resolve_<code>`` (code in snake case).
RESOLVE_LOSS_PREFIX = "plane_loss_resolve_"
RESOLVE_EMBED_INTEGRITY = "plane_loss_resolve_embed_integrity"


def resolve_loss_class(code: str | None) -> str:
    """PURE: the status class of a failed-resolve plane loss, keyed by the job's reason code (D-562 / D-581)."""
    c = (code or "unknown").strip()
    if c == "EmbedIntegrityError":
        return RESOLVE_EMBED_INTEGRITY
    snake = "".join(f"_{ch.lower()}" if ch.isupper() else ch for ch in c).lstrip("_")
    return RESOLVE_LOSS_PREFIX + "".join(ch if ch.isalnum() else "_" for ch in snake)


def _fold(expr: str) -> str:
    return f"btrim(regexp_replace(regexp_replace(lower({expr}), :zw, '', 'g'), :sp, ' ', 'g'))"


_CTE = f"""
WITH elig AS (
    -- the chunks extract reads (load_extract_doc's own predicate): the lever acts on these only
    SELECT c.* FROM km.chunks c
     WHERE c.kind IN ('text', 'table') AND NOT c.quoted AND c.extract_eligible AND c.retrievable
),
doc_langs AS (
    SELECT d.doc_id, d.sha256, d.status::text AS status, d.quarantine_code,
           bool_or(c.language = 'fa') AS has_fa,
           bool_or(c.language <> 'fa') AS has_other,
           bool_or(c.language = 'en') AS has_en,
           d.meta ? 'extract_known_attributes' AS has_marker,
           coalesce(d.meta -> 'extract_known_attributes' ? 'evidenced_only', false) AS evidenced,
           coalesce((d.meta -> 'extract_known_attributes' ->> 'hint_enum')::boolean, false) AS hint_enum,
           CASE WHEN NOT EXISTS (SELECT 1 FROM km.jobs j WHERE j.doc_id = d.doc_id AND j.stage = 'resolve'
                                   AND j.status = 'done')
                THEN (SELECT coalesce(min(j.reason_code), 'unknown') FROM km.jobs j
                       WHERE j.doc_id = d.doc_id AND j.stage = 'resolve' AND j.status = 'failed'
                      HAVING count(*) > 0)
           END AS resolve_failed_code
      FROM km.documents d
      JOIN elig c ON c.doc_id = d.doc_id
     GROUP BY d.doc_id
),
en_attrs AS (
    SELECT DISTINCT cl.attribute_id
      FROM km.claims cl
      JOIN doc_langs dl ON dl.doc_id = cl.doc_id
     WHERE cl.superseded_by IS NULL AND dl.status IN ('active', 'degraded') AND dl.has_en AND NOT dl.has_fa
),
cl AS (
    SELECT cl.doc_id,
           (ch.language = 'fa') AS primary_scope,
           (cl.quote ~ :arabic) AS persian_quote,
           (cl.attribute_surface ~ :latin AND cl.attribute_surface !~ :arabic) AS latin,
           (cl.attribute_surface ~ :latin AND cl.attribute_surface !~ :arabic
              AND strpos({_fold("ch.text || ' ' || coalesce(ch.section_path, '')")},
                         {_fold("cl.attribute_surface")}) = 0) AS foreign_surface,
           (cl.attribute_surface ~ :arabic) AS arabic_surface,
           (ea.attribute_id IS NOT NULL) AS en_shared,
           cl.attribute_id
      FROM km.claims cl
      JOIN km.chunks ch ON ch.chunk_id = cl.chunk_id
      LEFT JOIN en_attrs ea ON ea.attribute_id = cl.attribute_id
     WHERE cl.superseded_by IS NULL
),
classed AS (
    SELECT dl.*,
           CASE WHEN dl.has_fa AND NOT dl.has_other THEN 'fa'
                WHEN dl.has_fa THEN 'mixed'
                ELSE 'other' END AS doc_class
      FROM doc_langs dl
     WHERE dl.has_fa
        OR (dl.status IN ('active', 'degraded')
            AND EXISTS (SELECT 1 FROM cl WHERE cl.doc_id = dl.doc_id AND cl.persian_quote))
)
"""

#: One row per population document (zero-claim documents included, so an arm that loses a document's claims is seen).
PER_DOC_SQL = (
    _CTE
    + """
SELECT k.sha256 AS doc_key, k.doc_class, k.status, k.quarantine_code, k.has_marker, k.evidenced, k.hint_enum,
       k.resolve_failed_code,
       count(c.doc_id) FILTER (WHERE c.primary_scope) AS p_claims,
       count(c.doc_id) FILTER (WHERE c.primary_scope AND c.latin) AS p_latin,
       count(c.doc_id) FILTER (WHERE c.primary_scope AND c.foreign_surface) AS p_foreign,
       count(c.doc_id) FILTER (WHERE c.primary_scope AND c.foreign_surface AND c.en_shared) AS p_foreign_en_shared,
       count(c.doc_id) FILTER (WHERE c.primary_scope AND c.arabic_surface AND c.en_shared) AS p_designed_en_shared,
       count(c.doc_id) FILTER (WHERE c.primary_scope AND c.en_shared) AS p_all_en_shared,
       count(c.doc_id) FILTER (WHERE NOT c.primary_scope AND c.persian_quote) AS o_claims,
       count(c.doc_id) FILTER (WHERE NOT c.primary_scope AND c.persian_quote AND c.latin) AS o_latin,
       count(c.doc_id) FILTER (WHERE NOT c.primary_scope AND c.persian_quote AND c.foreign_surface) AS o_foreign,
       count(c.doc_id) FILTER (WHERE NOT c.primary_scope AND c.persian_quote AND c.foreign_surface AND c.en_shared)
           AS o_foreign_en_shared
  FROM classed k
  LEFT JOIN cl c ON c.doc_id = k.doc_id
 GROUP BY k.doc_id, k.sha256, k.doc_class, k.status, k.quarantine_code, k.has_marker, k.evidenced, k.hint_enum,
          k.resolve_failed_code
"""
)

CLASSES = ("fa", "mixed", "other")
#: A ``per_doc`` row is ``[doc_key, doc_class, marker, hint_enum, status_class, *DOC_FIELDS]``.
DOC_FIELDS = (
    "p_claims",
    "p_latin",
    "p_foreign",
    "p_foreign_en_shared",
    "p_designed_en_shared",
    "p_all_en_shared",
    "o_claims",
    "o_latin",
    "o_foreign",
    "o_foreign_en_shared",
)
_IX = {f: k + 5 for k, f in enumerate(DOC_FIELDS)}
FIELDS = ("docs", "docs_with_p_latin", "evidenced_docs", *DOC_FIELDS)

# ------------------------------------------------------------------------------------------- the pre-registered rule
#: CARD-measure.txt Rev 2 section 4. The pilot slice and the main draw share every bar; only the size floors differ.
PROFILES = {
    "main": {"MIN_ARM_CLAIMS": 5000, "MIN_BASE_FOREIGN": 100, "MIN_BASE_LINKS": 30},
    "pilot": {"MIN_ARM_CLAIMS": 1000, "MIN_BASE_FOREIGN": 30, "MIN_BASE_LINKS": 10},
}
#: MIN_BASE_LINKS (r2 MINOR-6): under this many baseline foreign en-shared claims the link bar is REPORTED, not gated.
#: The A' noise bands of CARD P1 (iv): a ratio outside its band stops the pilot.
NOISE_CLAIMS_BAND = (0.97, 1.03)
NOISE_FOREIGN_BAND = (0.70, 1.43)
#: The P1 (v) power rule: the main draw's fa documents resampled WITH replacement from arm A's fa documents (the mixed
#: documents kept as they are), the fix thinned to POWER_KEEP of each primary foreign / foreign en-shared count, seeds
#: 0..POWER_REPS-1; the main draw stands when at least POWER_MIN_PASS read PASS.
POWER_KEEP = 0.10
POWER_REPS = 20
POWER_MIN_PASS = 19
MIN_BASE_FOREIGN_RATE = 0.005
MAX_FIX_SHARE = 0.30
MIN_CLAIMS_PER_DOC_RATIO = 0.95
#: NO READING when more than this share of the baseline's documents is excluded (skipped or plane-lost in either arm,
#: or missing from the fix arm), or the fix arm holds more than this share of documents the baseline lacks.
MAX_EXCLUDED_SHARE = 0.05
MIN_P_SAME = 0.95
BOOTSTRAP_REPS = 2000
BOOTSTRAP_SEED = 983


def status_class(status: str, code: str | None, resolve_failed_code: str | None = None) -> str:
    """PURE: ``ok`` / ``lever_loss`` / ``plane_loss`` for a document's status and quarantine code; an active/degraded
    document whose resolve failed on every attempt (any code) is ``resolve_loss_class(code)``, a plane loss
    (D-562 / D-581)."""
    if status in ("active", "degraded") and resolve_failed_code is not None:
        return resolve_loss_class(resolve_failed_code)
    if status in ("active", "degraded"):
        return "ok"
    if status == "quarantined" and code in LEVER_LOSS_CODES:
        return "lever_loss"
    return "plane_loss"


def aggregate(per_doc: list[list]) -> dict:
    """PURE: per-class and total counts and the headline rates from ``per_doc`` rows (the key is ignored)."""
    out: dict[str, dict[str, int]] = {c: dict.fromkeys(FIELDS, 0) for c in CLASSES}
    for row in per_doc:
        b = out[row[1]]
        b["docs"] += 1
        b["evidenced_docs"] += int(row[2] == "evidenced")
        b["docs_with_p_latin"] += int(row[_IX["p_latin"]] > 0)
        for f in DOC_FIELDS:
            b[f] += int(row[_IX[f]])
    total = {f: sum(out[c][f] for c in CLASSES) for f in FIELDS}
    return {"by_class": out, "total": total, "rates": rates(out)}


def rates(by_class: dict[str, dict[str, int]]) -> dict[str, float | None]:
    """PURE: the card's headline rates (None where the denominator is 0)."""

    def r(num: int, den: int) -> float | None:
        return round(num / den, 6) if den else None

    def s(f: str) -> int:
        return sum(by_class[c][f] for c in CLASSES)

    pc = s("p_claims")
    out = {
        "p_latin_rate": r(s("p_latin"), pc),
        "p_foreign_rate": r(s("p_foreign"), pc),
        "p_foreign_en_shared_rate": r(s("p_foreign_en_shared"), pc),
        "p_designed_en_shared_rate": r(s("p_designed_en_shared"), pc),
        "p_all_en_shared_rate": r(s("p_all_en_shared"), pc),
        "o_foreign_rate": r(s("o_foreign"), s("o_claims")),
    }
    for c in CLASSES:
        out[f"p_foreign_rate_{c}"] = r(by_class[c]["p_foreign"], by_class[c]["p_claims"])
    return out


def census(conn) -> dict:
    """The census on ``conn`` (any transaction; the caller decides READ ONLY). ``per_doc`` is sorted, so the output is
    byte-deterministic for a given store."""
    params = {
        "latin": LATIN_LETTER_CLASS,
        "arabic": _class_of(_arabic_letters()),
        "sp": SPACE_CLASS,
        "zw": ZW_CLASS,
    }
    per_doc = []
    for r in conn.execute(text(PER_DOC_SQL), params).mappings():
        marker = "none" if not r["has_marker"] else ("evidenced" if r["evidenced"] else "plain")
        per_doc.append(
            [
                str(r["doc_key"]),
                str(r["doc_class"]),
                marker,
                bool(r["hint_enum"]),
                status_class(str(r["status"]), r["quarantine_code"], r["resolve_failed_code"]),
                *(int(r[f]) for f in DOC_FIELDS),
            ]
        )
    per_doc.sort()
    return {**aggregate(per_doc), "per_doc": per_doc}


# ------------------------------------------------------------------------------------------- pairing and dispositions
def _zero(row: list) -> list:
    return [*row[:5], *([0] * len(DOC_FIELDS))]


def dispositions(
    base_rows: list[list], fix_rows: list[list]
) -> tuple[list[tuple[list, list]], dict[str, int]]:
    """PURE (EVAL.33): the paired (baseline row, fix row) documents of the gated scope (classes fa and mixed) and the
    count of every disposition. A document is EXCLUDED from both arms when it is ``plane_loss`` in either arm, has no
    marker in either arm while ``ok`` (``skipped``: extract did not run on it), or is absent from the fix arm
    (``missing_in_fix``); it COUNTS AS 0 primary claims in an arm where it is ``lever_loss``."""
    bm = {r[0]: r for r in base_rows if r[1] in ("fa", "mixed")}
    fm = {r[0]: r for r in fix_rows if r[1] in ("fa", "mixed")}
    counts = {
        "baseline_docs": len(bm),
        "paired": 0,
        "skipped": 0,
        "plane_loss": 0,
        RESOLVE_EMBED_INTEGRITY: 0,
        "missing_in_fix": 0,
        "lever_loss_base": 0,
        "lever_loss_fix": 0,
        "fix_not_in_base": sum(1 for k in fm if k not in bm),
    }
    pairs: list[tuple[list, list]] = []
    for k in sorted(bm):
        a, b = bm[k], fm.get(k)
        if b is None:
            counts["missing_in_fix"] += 1
            continue
        if any(str(s).startswith("plane_loss") for s in (a[4], b[4])):
            counts["plane_loss"] += 1
            for reason in sorted(
                {str(s) for s in (a[4], b[4]) if str(s).startswith(RESOLVE_LOSS_PREFIX)}
            ):
                counts[reason] = counts.get(reason, 0) + 1
            continue
        if (a[4] == "ok" and a[2] == "none") or (b[4] == "ok" and b[2] == "none"):
            counts["skipped"] += 1
            continue
        if a[4] == "lever_loss":
            counts["lever_loss_base"] += 1
            a = _zero(a)
        if b[4] == "lever_loss":
            counts["lever_loss_fix"] += 1
            b = _zero(b)
        pairs.append((a, b))
    counts["paired"] = len(pairs)
    return pairs, counts


def _point(
    pairs: list[tuple[list, list]], counts: dict[str, int], profile: dict
) -> tuple[str, list[str]]:
    """PURE: the CARD-measure.txt Rev 2 C0 rule over paired documents."""
    a = aggregate([p[0] for p in pairs])["total"]
    b = aggregate([p[1] for p in pairs])["total"]
    reasons: list[str] = []
    n_base = counts["baseline_docs"]
    excluded = counts["skipped"] + counts["plane_loss"] + counts["missing_in_fix"]
    if n_base and excluded / n_base > MAX_EXCLUDED_SHARE:
        reasons.append(
            f"{excluded} of {n_base} baseline documents excluded (skipped / plane loss / missing)"
        )
    n_fix = n_base - counts["missing_in_fix"] + counts["fix_not_in_base"]
    if n_fix and counts["fix_not_in_base"] / n_fix > MAX_EXCLUDED_SHARE:
        reasons.append(
            f"{counts['fix_not_in_base']} fix-arm documents are not in the baseline (not the same draw)"
        )
    ok_a = [p[0] for p in pairs if p[0][4] == "ok"]
    ok_b = [p[1] for p in pairs if p[1][4] == "ok"]
    if any(r[2] == "evidenced" for r in ok_a):
        reasons.append("baseline arm has evidenced_only documents (not the lever-off arm)")
    if any(r[2] != "evidenced" for r in ok_b):
        reasons.append("fix arm has fa documents extracted without evidenced_only")
    if not all(r[3] for r in ok_a + ok_b):
        reasons.append("hint_enum is not on for every extracted document of both arms")
    if a["p_claims"] < profile["MIN_ARM_CLAIMS"] or b["p_claims"] < profile["MIN_ARM_CLAIMS"]:
        reasons.append(f"an arm has fewer than {profile['MIN_ARM_CLAIMS']} primary claims")
    a_rate = a["p_foreign"] / a["p_claims"] if a["p_claims"] else 0.0
    if a_rate < MIN_BASE_FOREIGN_RATE or a["p_foreign"] < profile["MIN_BASE_FOREIGN"]:
        reasons.append(
            f"baseline foreign {a['p_foreign']} (rate {a_rate:.4f}) under the floor "
            f"({profile['MIN_BASE_FOREIGN']}, {MIN_BASE_FOREIGN_RATE}): defect not reproduced"
        )
    if reasons:
        return "NO READING", reasons
    b_rate = b["p_foreign"] / b["p_claims"]
    a_link, b_link = (
        a["p_foreign_en_shared"] / a["p_claims"],
        b["p_foreign_en_shared"] / b["p_claims"],
    )
    a_cpd, b_cpd = a["p_claims"] / len(pairs), b["p_claims"] / len(pairs)
    if b_rate > MAX_FIX_SHARE * a_rate:
        reasons.append(f"foreign rate {b_rate:.4f} > {MAX_FIX_SHARE} x {a_rate:.4f}")
    # The link bar is gated only above the profile's floor of baseline links (r2 MINOR-6); below it, reported.
    if a["p_foreign_en_shared"] >= profile["MIN_BASE_LINKS"] and b_link > MAX_FIX_SHARE * a_link:
        reasons.append(f"foreign en-shared rate {b_link:.4f} > {MAX_FIX_SHARE} x {a_link:.4f}")
    if b_cpd < MIN_CLAIMS_PER_DOC_RATIO * a_cpd:
        reasons.append(
            f"primary claims per document {b_cpd:.1f} < {MIN_CLAIMS_PER_DOC_RATIO} x {a_cpd:.1f}"
        )
    return ("FAIL" if reasons else "PASS"), reasons


def _tool_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def verdict(
    base: dict,
    fix: dict,
    *,
    profile: str = "main",
    reps: int = BOOTSTRAP_REPS,
    seed: int = BOOTSTRAP_SEED,
) -> dict:
    """The point verdict and P(same verdict) under a PAIRED document bootstrap (the same documents resampled in both
    arms; seeded, so byte-deterministic). The result carries no document key; it records the tool's own sha256."""
    prof = PROFILES[profile]
    pairs, counts = dispositions(base["per_doc"], fix["per_doc"])
    point, reasons = _point(pairs, counts, prof)
    rng = random.Random(seed)
    same = 0
    for _ in range(reps):
        sample = [pairs[rng.randrange(len(pairs))] for _ in pairs] if pairs else []
        same += _point(sample, counts, prof)[0] == point
    p_same = round(same / reps, 4) if reps else None
    final = point
    base_links = aggregate([p[0] for p in pairs])["total"]["p_foreign_en_shared"]
    link_gated = base_links >= prof["MIN_BASE_LINKS"]
    if point != "NO READING" and (p_same is None or p_same < MIN_P_SAME):
        final = "NO READING"
        reasons = [
            *reasons,
            f"p_same {p_same} < {MIN_P_SAME}: the point verdict {point} is too close to call",
        ]
    return {
        "verdict": final,
        "point_verdict": point,
        "reasons": reasons,
        "p_same": p_same,
        "profile": profile,
        "link_bar_gated": link_gated,
        "dispositions": counts,
        "paired_base": aggregate([p[0] for p in pairs]),
        "paired_fix": aggregate([p[1] for p in pairs]),
        # Report-only: every class of each arm over ALL its documents (off-scope chunks and class "other" included).
        "report_only_base_all": aggregate(base["per_doc"]),
        "report_only_fix_all": aggregate(fix["per_doc"]),
        "tool_sha256": _tool_sha256(),
        "rule": {
            **prof,
            "MIN_BASE_FOREIGN_RATE": MIN_BASE_FOREIGN_RATE,
            "MAX_FIX_SHARE": MAX_FIX_SHARE,
            "MIN_CLAIMS_PER_DOC_RATIO": MIN_CLAIMS_PER_DOC_RATIO,
            "MAX_EXCLUDED_SHARE": MAX_EXCLUDED_SHARE,
            "MIN_P_SAME": MIN_P_SAME,
            "LEVER_LOSS_CODES": list(LEVER_LOSS_CODES),
            "BOOTSTRAP_REPS": reps,
            "BOOTSTRAP_SEED": seed,
        },
    }


def synth_known_good(doc: dict) -> dict:
    """PURE (C3, R-139-13: a synthesized OUTPUT, never a manipulated input) — the LEVER-CEILING case: the baseline
    census as if every PRIMARY foreign-surface claim (on a fa chunk, where the lever acts) had carried a Persian surface
    on an unshared attribute, every extracted fa / mixed document marked evidenced. Off-scope claims, class "other"
    and the claims per document are unchanged."""
    rows = []
    for row in doc["per_doc"]:
        r = list(row)
        if r[1] in ("fa", "mixed") and r[2] != "none":
            r[2] = "evidenced"
        f, fs = r[_IX["p_foreign"]], r[_IX["p_foreign_en_shared"]]
        r[_IX["p_latin"]] -= f
        r[_IX["p_all_en_shared"]] -= fs
        r[_IX["p_foreign"]] = 0
        r[_IX["p_foreign_en_shared"]] = 0
        rows.append(r)
    rows.sort()
    return {
        **aggregate(rows),
        "per_doc": rows,
        "synthesized": "known-good (lever ceiling) from the baseline (OI-983 C3)",
    }


def synth_known_bad(doc: dict) -> dict:
    """PURE (C3 known-bad): the baseline census with every extracted fa / mixed document marked evidenced and NO count
    changed — a fix arm whose lever ran and changed nothing."""
    rows = sorted(
        [r[0], r[1], "evidenced" if r[1] in ("fa", "mixed") and r[2] != "none" else r[2], *r[3:]]
        for r in doc["per_doc"]
    )
    return {
        **aggregate(rows),
        "per_doc": rows,
        "synthesized": "known-bad from the baseline (OI-983 C3)",
    }


def synth_known_bad_recall(doc: dict, loss: float = 0.10) -> dict:
    """PURE (C3 known-bad for the claims bar, r2 MINOR-9): the lever ceiling (synth-good) with ``loss`` of every fa /
    mixed document's primary claims removed (rounded down, the foreign counts already 0) — must read FAIL."""
    good = synth_known_good(doc)
    rows = []
    for row in good["per_doc"]:
        r = list(row)
        if r[1] in ("fa", "mixed"):
            lost = int(r[_IX["p_claims"]] * loss)
            r[_IX["p_claims"]] -= lost
            r[_IX["p_latin"]] = max(0, r[_IX["p_latin"]] - lost)
            r[_IX["p_all_en_shared"]] = min(r[_IX["p_all_en_shared"]], r[_IX["p_claims"]])
            r[_IX["p_designed_en_shared"]] = min(r[_IX["p_designed_en_shared"]], r[_IX["p_claims"]])
        rows.append(r)
    rows.sort()
    return {
        **aggregate(rows),
        "per_doc": rows,
        "synthesized": f"known-bad (ceiling, {loss:.0%} claims lost) (OI-983 C3)",
    }


def noise(a: dict, a2: dict) -> dict:
    """PURE (CARD P1 (iv)): the two drain-to-drain ratios of two LEVER-OFF arms over their paired documents (the same
    dispositions as the verdict): primary claims per document A'/A and foreign rate A'/A, each against its band."""
    pairs, counts = dispositions(a["per_doc"], a2["per_doc"])
    x = aggregate([p[0] for p in pairs])["total"]
    y = aggregate([p[1] for p in pairs])["total"]
    claims_ratio = (y["p_claims"] / x["p_claims"]) if x["p_claims"] else None
    xr = x["p_foreign"] / x["p_claims"] if x["p_claims"] else 0.0
    yr = y["p_foreign"] / y["p_claims"] if y["p_claims"] else 0.0
    foreign_ratio = (yr / xr) if xr else None

    def inside(v: float | None, band: tuple[float, float]) -> bool:
        return v is not None and band[0] <= v <= band[1]

    ok = inside(claims_ratio, NOISE_CLAIMS_BAND) and inside(foreign_ratio, NOISE_FOREIGN_BAND)
    return {
        "noise": "IN-BAND" if ok else "OUT-OF-BAND",
        "claims_per_doc_ratio": None if claims_ratio is None else round(claims_ratio, 4),
        "foreign_rate_ratio": None if foreign_ratio is None else round(foreign_ratio, 4),
        "bands": {"claims": list(NOISE_CLAIMS_BAND), "foreign": list(NOISE_FOREIGN_BAND)},
        "dispositions": counts,
        "tool_sha256": _tool_sha256(),
    }


def _thin(rows: list[list], keep: float, seed: int) -> list[list]:
    rng = random.Random(seed)
    out = []
    for row in rows:
        r = list(row)
        if r[1] in ("fa", "mixed"):
            r[2] = "evidenced" if r[2] != "none" else r[2]
            f, fs = r[_IX["p_foreign"]], r[_IX["p_foreign_en_shared"]]
            f2 = sum(1 for _ in range(f) if rng.random() < keep)
            fs2 = min(f2, sum(1 for _ in range(fs) if rng.random() < keep))
            r[_IX["p_latin"]] += f2 - f
            r[_IX["p_all_en_shared"]] += fs2 - fs
            r[_IX["p_foreign"]], r[_IX["p_foreign_en_shared"]] = f2, fs2
        out.append(r)
    return sorted(out)


def power(
    a: dict, *, n_fa: int, keep: float = POWER_KEEP, reps: int = POWER_REPS, profile: str = "main"
) -> dict:
    """PURE (CARD P1 (v)): the main draw's power on arm A's REAL per-document shape — ``n_fa`` fa documents resampled
    with replacement from A's fa documents (each resample re-keyed), A's mixed documents kept, the fix thinned to ``keep``;
    the verdict of each resample, and whether at least POWER_MIN_PASS of ``reps`` read PASS."""
    fa = [r for r in a["per_doc"] if r[1] == "fa"]
    mixed = [r for r in a["per_doc"] if r[1] == "mixed"]
    tally: dict[str, int] = {}
    for seed in range(reps):
        rng = random.Random(seed)
        draw = (
            [[f"r{seed}-{i}", *fa[rng.randrange(len(fa))][1:]] for i in range(n_fa)] if fa else []
        )
        base_rows = sorted(draw + [list(r) for r in mixed])
        v = verdict(
            {"per_doc": base_rows},
            {"per_doc": _thin(base_rows, keep, seed)},
            profile=profile,
            reps=300,
            seed=seed,
        )
        tally[v["verdict"]] = tally.get(v["verdict"], 0) + 1
    need = POWER_MIN_PASS * reps // POWER_REPS
    return {
        "power": "SUFFICIENT" if tally.get("PASS", 0) >= need else "INSUFFICIENT",
        "tally": tally,
        "n_fa": n_fa,
        "keep": keep,
        "reps": reps,
        "min_pass": need,
        "profile": profile,
        "tool_sha256": _tool_sha256(),
    }


def _local_only(path: Path) -> bool:
    return "local-only" in path.resolve().parts


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("census", help="read one arm's store (READ ONLY)")
    c.add_argument(
        "--expect-db", required=True, help="the database name KM_DATABASE_URL must resolve to"
    )
    c.add_argument("--out", required=True, type=Path)
    v = sub.add_parser("verdict", help="the pre-registered rule on two census files")
    v.add_argument("--base", required=True, type=Path)
    v.add_argument("--fix", required=True, type=Path)
    v.add_argument("--profile", required=True, choices=sorted(PROFILES))
    v.add_argument("--out", required=True, type=Path)
    for name in ("synth-good", "synth-bad", "synth-bad-recall"):
        g = sub.add_parser(name, help="a C3 case synthesized from a baseline census")
        g.add_argument("--base", required=True, type=Path)
        g.add_argument("--out", required=True, type=Path)
    nz = sub.add_parser(
        "noise", help="CARD P1 (iv): the A' vs A drain-to-drain ratios and their bands"
    )
    nz.add_argument("--base", required=True, type=Path)
    nz.add_argument("--rerun", required=True, type=Path)
    nz.add_argument("--out", required=True, type=Path)
    pw = sub.add_parser(
        "power", help="CARD P1 (v): the main draw's power on arm A's real per-document shape"
    )
    pw.add_argument("--base", required=True, type=Path)
    pw.add_argument("--n-fa", required=True, type=int)
    pw.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    out_path = a.out.resolve()
    if a.cmd == "noise":
        res = noise(
            json.loads(a.base.read_text(encoding="utf-8")),
            json.loads(a.rerun.read_text(encoding="utf-8")),
        )
        _write(out_path, res)
        print(
            f"OI983-NOISE {res['noise']} claims_ratio={res['claims_per_doc_ratio']} "
            f"foreign_ratio={res['foreign_rate_ratio']}"
        )
        return 0
    if a.cmd == "power":
        res = power(json.loads(a.base.read_text(encoding="utf-8")), n_fa=a.n_fa)
        _write(out_path, res)
        print(f"OI983-POWER {res['power']} tally={res['tally']} n_fa={res['n_fa']}")
        return 0
    if a.cmd == "verdict":
        res = verdict(
            json.loads(a.base.read_text(encoding="utf-8")),
            json.loads(a.fix.read_text(encoding="utf-8")),
            profile=a.profile,
        )
        _write(out_path, res)
        print(
            f"OI983-VERDICT {res['verdict']} p_same={res['p_same']} reasons={len(res['reasons'])}"
        )
        return 0
    if not _local_only(out_path):
        print(
            f"OI983 REFUSED: {a.cmd} writes document keys; --out must be under a local-only/ directory",
            file=sys.stderr,
        )
        return 2
    if a.cmd in ("synth-good", "synth-bad", "synth-bad-recall"):
        fn = {
            "synth-good": synth_known_good,
            "synth-bad": synth_known_bad,
            "synth-bad-recall": synth_known_bad_recall,
        }[a.cmd]
        res = fn(json.loads(a.base.read_text(encoding="utf-8")))
        _write(out_path, res)
        t = res["total"]
        print(f"OI983-{a.cmd.upper()} p_claims={t['p_claims']} p_foreign={t['p_foreign']}")
        return 0
    if not os.environ.get("KM_DATABASE_URL"):
        print("OI983-CENSUS REFUSED: KM_DATABASE_URL is not set", file=sys.stderr)
        return 2
    from km.common.db import make_engine

    eng = make_engine()
    with eng.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SET LOCAL statement_timeout = '600s'"))
        db = conn.execute(text("SELECT current_database()")).scalar_one()
        if db != a.expect_db:
            print(
                f"OI983-CENSUS REFUSED: connected to {db!r}, expected {a.expect_db!r}",
                file=sys.stderr,
            )
            return 2
        result = {"database": db, **census(conn)}
        conn.rollback()
    _write(out_path, result)
    t = result["total"]
    print(
        f"OI983-CENSUS db={db} docs={t['docs']} p_claims={t['p_claims']} p_latin={t['p_latin']} "
        f"p_foreign={t['p_foreign']} p_foreign_en_shared={t['p_foreign_en_shared']} "
        f"p_designed_en_shared={t['p_designed_en_shared']} o_claims={t['o_claims']} "
        f"evidenced_docs={t['evidenced_docs']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
