#!/usr/bin/env python3
"""Wave 10 e-Smoke review (plan r4 section 7.0.2, P0b): the card's store reads and its outcome rule. READ ONLY.

FORK FOR CARD r10 (session 145 lane s145-pages, OI-1083; D-753 (A)): ``eval/tools/esmoke_review_w10.py`` plus ONE OWN
CHANGE, the EMBED arm's visual class counts LIVE documents only (``LIVE``): a document-scope quarantined document's
visual chunks never reach the embed stage by design (OI-468 / OI-349), so on the e-Final they read INVESTIGATE as "18
visual chunks without an image vector and no skip record" (D-751). Their count is kept beside the arm as
``visual_no_vector_not_live`` (PASS), never dropped. Forked from git blob f429c3123e8e of the base, which this fork did
not edit (D-959 forks pinned instruments). EVERY LATER EDIT OF THE BASE IS MIRRORED HERE, so this file carries BOTH fix
sets: the base's D3 arm (lane s146-dpol, EVAL.34) and the base's OI-1088 items (1) (L5 leaves a held line out only for
a pair owner R-109-11 ruled, recorded as ``l5_prereg=``) and (6) (HV's scorer branch REPORTED as ``hv_branch=``)
(lane s147-w19, controller D-1683), beside its own EMBED change. The fork differs from the base ONLY by this header and
the EMBED change, pinned by ``tests/integration/test_esmoke_review_w10_r10_db.py``: a base edit that is not mirrored
here fails that test.

The instrument of ``eval/reports/session-143/lanes/s143-smokecard/ESMOKE-REVIEW-CARD.txt`` (r3; r7 adds the subset /
clone-leg secf forms and the PASS3 / FA-ENT report arms). Five subcommands:

``read``    one READ ONLY transaction on the e-Smoke store (``--expect-database`` asserted) over the PINNED sample's
            population (P0a's sample file, sha256 checked, plus the attachment children of its e-mails) and the
            store-wide dark planes. Each arm emits CLASSES (name -> count + the reading that class carries); the
            arm's reading is the worst class (DEFECT > INVESTIGATE > NO_READING > PASS), or NO_READING when its
            population is below its minimum n or the population is incomplete (a pinned row absent, or a document
            not terminal). Arms:
              ANY-ZC   every live (active / degraded) document put in ONE cause class when it holds no live claim:
                       d562_resolve_embed_integrity, stage_failed, stage_open, no_chunks (DEFECT unless a quarantine or
                       region code is stored: no_chunks_coded INVESTIGATE), source_type_ineligible / only_quoted_text
                       (the designed skips: PASS; the latter capped), no_eligible_chunks, extract_skipped,
                       extract_ran_no_claims (INVESTIGATE), no_extract_done (DEFECT); plus the cross-checks (the D-562
                       pattern on a document that kept claims, the three claim_stage_failed mark classes);
              TEN      every km.tensions row (AR-06: any row is a DEFECT, never deleted, INV.03);
              EML      the e-mail plane (OI-916, OI-917): the shape reading on every e-mail, the dark switch, the info
                       flag, OI-917's RESIDUAL silent class (no C1 control, 1-2 signatures), the dark repair acting
                       (encoding_repair.double_utf8_runs), the live remap (c1_as_cp1252), heuristic-only quarantines,
                       attachments and their name bound;
              SUP      claim capture on every extract that RAN (>= 1 extraction pass) and judge-acted claims > 0;
              INV01    every claim (the whole store by default) grounds against its canon file (``ground_claim``);
              COVER    each path exercised by a document that HOLDS a retrievable chunk;
              OCR      the drawn scan rows (manifest scan_params): an ocr job done, text chunks, every page touched by a
                       text / table chunk's canon span through the spanmap or carrying an OCR page code (exact);
              LANG     sampled documents of the named groups stored in another language (LANG-FA: the fa group);
              EMBED    retrievable text / table chunks without a text vector, visual chunks without an image vector;
              D3       km.decide_records + the hook counters against the GO's site list, pin and languages (arguments);
                       r8: disambig's NOT EXERCISED form (CALL SIDE over IN-SAMPLE documents by the imported
                       km.decide.sites.in_sample, the GO lever list's seed and share; HOOK SIDE without sampled_out);
              FA-W     fa strata_gates rows written in the bracket (the fa write hold);
              DEG      km.degradations by class x severity in the bracket (each class becomes an R-ANY finding);
                       r8: the OI-1062 classes' reason rule; their rates are SLOT C8-4 (``--routine-rates``);
              KIT      r8 (``--kit-docs-made``): the marker kit's two documents, left out of every bracket-wide arm
                       by sha256 and read on R-DRAIN's own line (kit_document_off_path INVESTIGATE).
            Counts only to ``--out``; per-document keys only to ``--keys-out`` under a ``local-only`` directory.
``lev``     R-LEV: the GO's lever list (pinned JSON {dotted key: value}; it must hold every REQUIRED_LEVERS key)
            against the EFFECTIVE config (km.toml + km.config) and two code constants of the tree on the path, whose
            git HEAD is written so the card can require it equal to the DEP.09 marker sha. Strict type equality.
            ``read`` also takes the GO's d3 recording sites and pin digest (never the deployed km.toml's own list).
``secf``    one ``f-scorecard.json`` of ``score_f_w8`` + the scorer's exit code -> R-SECF. The registry file must have
            the pinned sha256 AND its ids and classes must equal REGISTRY_ROWS (63: 39 gate, 24 report), else REFUSED.
            Reading = the worst gate reading by RANK; every non-PASS gate row is an item; report-row findings listed.
``sheet``   the draft review sheet from the tool outputs: tool-fed rows carry their floor reading, their items and
            the reads still OWED; DEG classes and scorer report findings are seeded as R-ANY findings (severity
            unset); every other row starts NO_READING / open.
``decide``  the outcome rule over a filled sheet, re-reading the tool outputs by sha256: a row or item better than
            its tool floor, a missing evidence key, an unset severity or an out-of-vocabulary value REFUSES (exit 2);
            else ``ESMOKE_REVIEW verdict=PASS|FAIL|NO_READING`` (exit 0 / 3 / 5), the line ending (r8) with
            ``not_exercised=<R-D3/site,...|->`` at every verdict.

r9, THE e-FINAL FORM (card ``eval/reports/session-143/lanes/s143-rb16/EFINAL-REVIEW-CARD-r9-DRAFT.txt``, section 0.2
SLOT C9-4; ``--venue efinal`` on ``read`` and ``secf``; the default venue ``esmoke`` is r8's form and every one of its
outputs is unchanged):
  population  EVERY row of the promoted list (the pinned ``--manifest``; no ``--sample``), with the attachment
              children of its e-mails (``--expect-attachments 9``); N of the routine ceilings is that population's;
  registry    ``scripts/w8-5/f_rows_w9_storep.toml`` by its own sha256: the same 63 ids and classes (lockstep test);
              ``secf`` takes the full list (``--manifest``) as L5's population;
  ceilings    the two OI-1062 classes LIKE FOR LIKE: rate x the bracket's documents with a done job of the class's
              stage (ROUTINE_DEG_SLOT_STAGE; ``DEG.stage_documents``), never x all documents;
  owed reads  r9's (OWED_EFINAL): AR-13's duties (struck by the controller's D-725 (1)) and the OI-686 leg are
              gone, the ledger reconciliation, Gate C by its full key path and the first dup scan are present;
  ``state``   R-MEM and R-UNITS from the runbook's [DS] samples (``ds-index.txt``: drain start, every wake, T0; the
              series ends at the last t0 line and its timestamps must rise, D-725 (4)) and
              the three unit entries of scorer row HV by name; a fifth tool output that ``sheet`` and ``decide``
              re-read by sha256 (``--state``, required at the e-Final, refused at the e-Smoke);
  ``rates``   SLOT C9-5's read: the two OI-1062 classes' rows and stage documents of a bracket, written in the
              routine-rates file's exact form, with the reference record beside each rate (counts only).

OI-1088 (session 147 lane s147-w19; the e-Final card r9's notes (1)-(7), owed before the small re-ingest's e-Smoke,
D-1632). Of the seven, two touch this tool; the rest are card / runbook text or were fixed elsewhere:
  (1)  L5: a HELD document's failing line is left out as pre-registered only when the scorer flags it AND its pair is
       ruled expected by owner R-109-11 (``L5_RULED_EXPECTED``: es E2, ar E4; lockstep with the scorer's
       ``L5_EXPECTED_FAILURES``); a flag on another pair is a held failure. The lines left out are recorded
       (``l5_population.held_preregistered``, ``l5_prereg=`` on the ESMOKE_SECF line, a sheet REPORT line).
  (6)  HV's scorer branch (``hv_branch``: a km-health.timer snapshot inside the drain puts HV on its pre-registered
       extra-prior-snapshot branch) is REPORTED in secf.json, on the ESMOKE_SECF line and as a sheet REPORT line;
       never an item.

No model call, no write, no corpus text on stdout or in ``--out``. Pinned by
``tests/unit/eval_tools/test_esmoke_review_w10.py``, ``tests/unit/eval_tools/test_esmoke_review_w10_efinal.py``,
``tests/integration/test_esmoke_review_w10_db.py`` and ``tests/integration/test_esmoke_review_w10_efinal_db.py``.
EVERY EDIT OF THIS FILE IS MIRRORED into its fork ``eval/tools/esmoke_review_w10_r10.py`` (controller D-1683):
``tests/integration/test_esmoke_review_w10_r10_db.py`` fails while the two differ by more than the fork's own header
and EMBED hunks.
"""

from __future__ import annotations

import argparse
import bisect
import contextlib
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from km.ingest.mojibake import C1_DEGRADE_MAX, SIGNATURE_MIN

PASS, DEFECT, INVESTIGATE, NO_READING = "PASS", "DEFECT", "INVESTIGATE", "NO_READING"
READINGS = (PASS, DEFECT, INVESTIGATE, NO_READING)
#: The worse of two readings (a defect outranks an open investigation, which outranks a missing reading).
RANK = {PASS: 0, NO_READING: 1, INVESTIGATE: 2, DEFECT: 3}

#: Lockstep copies of product constants whose modules import the model client (pinned equal by unit tests):
#: km.claims.extract.INELIGIBLE_SOURCE_TYPES, load_extract_doc's chunk predicate, km.decide.sites.REFUSED_SITES.
INELIGIBLE_SOURCE_TYPES = ("code", "spreadsheet")
ELIGIBLE = "kind IN ('text', 'table') AND NOT quoted AND extract_eligible AND retrievable"
REFUSED_SITES = ("figure_gate",)
#: A file-name component longer than this many UTF-8 bytes cannot be written (OI-916).
FILENAME_MAX_BYTES = 255
#: km.decide.state: an answer is a POSITIONAL label (yes / no, an option id cN or none, a language code). The closed
#: vocabulary below is the card's text rule (stricter than L4's > 64 characters, which reads beside it).
ANSWER_FIXED = frozenset({"yes", "no", "none"})
ANSWER_OPTION = re.compile(r"^c[0-9]{1,3}$")
#: The d3 outcomes (km.decide.sites): recorded is the only answer-bearing terminal outcome.
D3_FAILURE_OUTCOMES = (
    "rejected",
    "response_contract",
    "state_mismatch",
    "plane_attempts",
    "client_error",
    "lost",
)
D3_OPEN = ("pending", "running")
GROUPS = ("en", "ru", "zh", "es", "fa", "other")
#: OCR region codes that account for a page with no text (km.ingest.gates / quarantine).
OCR_PAGE_CODES = ("OCR_NO_TEXT", "OCR_NEAR_BLANK")
#: r2 T1: one page with no text / table chunk span and no OCR page code reads INVESTIGATE (exact count, the spanmap).
OCR_UNACCOUNTED_MIN_PAGES = 1
#: r3 U8: pages accounted by an OCR page code ALONE (no text / table span), as a share of all live drawn scan pages;
#: above it INVESTIGATE. Reference: 1 of 49 = 0.020 on today's store (probes/u1_u8_reference.out); line = 5 x that.
OCR_CODE_ALONE_MAX_SHARE = 0.10
#: r4 V4: the same share PER SCAN, so one mostly-coded scan cannot pass behind healthy ones (reference worst scan
#: 1 of 14 = 0.071; the line ~3.5 x that).
OCR_CODE_ALONE_MAX_SHARE_PER_SCAN = 0.25
#: r5 W5: the per-scan line applies to scans of at least this many pages (shorter scans: the pooled line only).
OCR_PER_SCAN_MIN_PAGES = 4
#: Live statuses and terminal ones.
LIVE = ("active", "degraded")
NOT_TERMINAL = ("intake", "processing")

#: The 63 rows of the w9-storep-smoke registry (lane L4 071bd454f; the same ids and classes at L4's head 1ff6710e1) and their
#: classes. A registry whose ids or classes differ REFUSES (card section 4).
REGISTRY_GATE = (
    "P1 P1b P1c P2 P3 P4 P5b P6f P6b P8 C332 X1 T1 T2 T3 T4 T5 T6 L0 L1 L2 L2a L3 L4 ZH-L0 V1 V2 V3 V4 V5 I2b I3 I5 "
    "I8 I9 HV TL2 OR1 OR3"
).split()
REGISTRY_REPORT = (
    "P5 P6 P7 P7-N L5 ZH-L0s V6 I4 I7 I8L TL1 TL3 OR2 OR4 PF2 PF3 PF4 PF5 PF6 S2 F.7 F.8 TO1 TU1"
).split()
REGISTRY_ROWS: dict[str, str] = {
    **dict.fromkeys(REGISTRY_GATE, "gate"),
    **dict.fromkeys(REGISTRY_REPORT, "report"),
}

#: The GO lever list must name each of these (card R-LEV); `lev` refuses a list without one.
#: The d3 recorder sites of km.decide.sites.SITES (lockstep test); each one's mode AND share is a REQUIRED lever, so a
#: half-done GO flip (the master switch on, a site row left at its shipped "off" / 0.0) reads DEFECT in `lev` (r1 S1).
D3_SITES: tuple[str, ...] = (
    "disambig",
    "support",
    "figure_gate",
    "route_fallback",
    "query_lang",
    "subfloor_rel",
    "cite_precheck",
    "tension_order",
)
REQUIRED_LEVERS: tuple[str, ...] = (
    "extraction.claim_capture",
    "extraction.support_judge",
    "adjudication.enabled",
    "decide.record.enabled",
    "code.R5D_ENABLED",
    "code.SHAPE_HEURISTIC_ENABLED",
    # D-580 / R-143-34: the GO lists this key's value (option C: successor_designator ON, latin_cyrillic_end_letter
    # OFF), so latin_cyrillic_end_letter appearing without an owner ruling, or successor_designator missing, reads
    # DEFECT in `lev` (RUNBOOK-STOREP r8 PG4)
    "resolution.one_char_guard_classes",
    *(f"decide.record.sites.{s}.{k}" for s in D3_SITES for k in ("mode", "share")),
)
#: The GO's expected value of resolution.one_char_guard_classes: owner ruling R-143-34 (OI-457 option C, D-599):
#: successor_designator ON, latin_cyrillic_end_letter OFF (lockstep test against km.toml).
ONE_CHAR_GUARD_CLASSES_EXPECTED: list[str] = ["arabic_script_end_letter", "successor_designator"]
#: r2 T6 (a): the sites whose hook fires during an INGEST (km.decide.sites.INGEST_SITES, lockstep test). A GO site
#: outside it (a retrieval site records on an ask; tension_order has no hook) owes no row in an ingest-only bracket.
D3_INGEST_SITES: tuple[str, ...] = ("disambig", "support", "figure_gate")
#: d3 drop-outcome shares of a recording site's rows (CONVENTIONS, card R-D3) and every outcome the sink can write.
D3_DROP_STALE_INVESTIGATE = 0.05
D3_DROP_STALE_DEFECT = 0.50
D3_DROP_THINNED_INVESTIGATE = 0.50
D3_OUTCOMES = frozenset(
    {"pending", "running", "recorded", "rejected", "response_contract", "state_mismatch", "plane_attempts",
     "client_error", "dropped_stale", "dropped_thinned", "lost", "pin_disabled"}
)  # fmt: skip
#: r8 (card R-D3 NOT EXERCISED; D-660 (1), D-672): the site whose row is owed only when its stage made an IN-SAMPLE
#: call in the bracket. The recorder samples DOCUMENTS (km.decide.hooks.collecting asks km.decide.sites.in_sample on
#: the document's sha256); the call side is the resolver's audit row (one per committed resolve of a document that
#: made >= 1 call, ref.calls), lockstep km.claims.resolve.DISAMBIG_AUDIT_ACTION.
D3_CALL_SITES: tuple[str, ...] = ("disambig",)
DISAMBIG_AUDIT_ACTION = "resolver.disambiguator"
#: The HOOK SIDE: km.decide.sites.HOOK_COUNTERS without sampled_out (one bump per out-of-sample document PREPARE, so it
#: sits on neither side of a call equality; it is reported). Lockstep test. R-143-61 (lane s143-d3rec2): oversize and
#: build_failed were split out of capped, so each call still lands on exactly one hook-side counter.
D3_HOOK_SIDE: tuple[str, ...] = (
    "enqueued",
    "capped",
    "oversize",
    "build_failed",
    "refused_full",
    "enqueue_failed",
)
#: Routine degradation classes x severities (card R-ANY (c), ROUTINE-DEG): seeded PRE-FILLED severity MINOR,
#: filed_lesser, evidence the card's key, only at or under the class's CEILING and its event-size line; else UNSET.
#: r3 U1 (b): the ceiling is a RATE per document of the read population, from today's store with the RIGHT
#: denominator (probes/u1_u8_reference.out: the rows are store-wide in the bracket, made by 54 documents chunked and
#: 86 extracted there, not by the 65 sample documents): ceiling = max(ROUTINE_DEG_MIN, ceil(3 x rate x N)), N = the
#: population's documents (152 at the e-Smoke; a P3 subset's own size, so C3-7's subset scaling is the same rule).
#: The rows are THROTTLED (one per class x severity per worker per 300 s): a ceiling bounds rows, not events (U1 (a)).
ROUTINE_DEG_RATE: dict[str, float] = {
    "claims.attribute_filler_language_fallback|info": 34 / 86,
    "claims.attribute_registry_capped|warn": 68 / 86,
    "ingest.chunk_oversized|warn": 2 / 54,
    "ingest.figure_text_analyzer_withheld|warn": 2 / 54,
    "ingest.figure_text_scaffold_only|warn": 3 / 54,
    "ingest.figure_text_searchable_only|info": 3 / 54,
    "ingest.figure_text_unparsed|warn": 6 / 54,
    "ingest.graphics_dropped|info": 2 / 54,
    "ingest.graphics_dropped|warn": 1 / 54,
    "ingest.visual_embed_too_long|warn": 1 / 54,
}
ROUTINE_DEG_MIN = 3
#: r4 V1 (D-614); r5 W1 / W2 (D-621): the EVENT-SIZE lines read the fields AS THE PRODUCT WRITES THEM, on BOTH bases
#: whenever each has data (never one dropped for the other):
#:   "counters": the UNCAPPED per-document documents.meta counters over the READ POPULATION (OI-576 P6:
#:               figure_refused_n / figure_scaffold_only_n / figure_analyzer_withheld_n over figure_total_n), over the
#:               population documents that carry the denominator;
#:   "ledger":   the bracket's ledger rows (store-wide), numerator = jsonb_array_length of a LIST field (_unparsed_detail
#:               writes detail.refused as one record per refused figure) or an integer, denominator an integer.
#: A present field that is not an integer (or a list for a numerator), a negative value, a numerator with no
#: denominator, or a basis entry without its counts is MALFORMED and seeds the finding UNSET: never a pass.
#: References (today's store): counters basis, the a8 verdict basis (scripts/a8/report.py; probes/
#: w1b_population_reference.out): refused 39 of 155 verdicts on the sample (0.252), 1,059 of 4,739 store-wide (0.223);
#: scaffold_only 0.120 / 0.094, analyzer_withheld 0.013 / 0.007 (of the wide basis). Ledger basis (probes/
#: v1_refusal_reference.out): refused 50 of 81 (0.617), scaffold_only 14 of 81, withheld 2 of 39, over REFUSING
#: documents only; oversized 2 of 154 chunks (affected documents only). The lines are COLLAPSE lines (W1 (a)): they
#: read "nearly every figure refused" per class; a partial regression, a loss split across the three classes, or one
#: dead document among healthy ones reads under them and is REPORTED (the shares and figure_refused_by_reason).
ROUTINE_DEG_SIZE: dict[str, dict[str, tuple[str, str, float]]] = {
    "ingest.figure_text_unparsed|warn": {
        "counters": ("figure_refused_n", "figure_total_n", 0.50),
        "ledger": ("refused", "figures", 0.90),
    },
    "ingest.figure_text_scaffold_only|warn": {
        "counters": ("figure_scaffold_only_n", "figure_total_n", 0.30),
        "ledger": ("scaffold_only", "figures", 0.60),
    },
    "ingest.figure_text_analyzer_withheld|warn": {
        "counters": ("figure_analyzer_withheld_n", "figure_total_n", 0.10),
        "ledger": ("analyzer_withheld", "figures", 0.50),
    },
    "ingest.chunk_oversized|warn": {"ledger": ("oversized_chunks", "chunks", 0.10)},
}


#: r8 (OI-1062, D-647 (2), D-650 (6); card R-ANY (c)): the two DESIGNED classes that join the routine list. Their
#: RATES are SLOT C8-4 (the controller's READ ONLY read of the reference store before reset 1): they are a CONFIG
#: INPUT of `read` (``--routine-rates``, sha256-pinned, written into readings.json so `sheet` and `decide` see the same
#: values), never a constant here. A class absent from that input is UNSET: it seeds like any unlisted class.
#: The formula is fixed here: rate = rows / documents (the DISTINCT documents of its stage in the reference window).
ROUTINE_DEG_SLOT: tuple[str, ...] = (
    "ingest.figure_text_furniture_only|info",
    "ingest.ocr_hybrid_fallback|warn",
)
#: km.ingest.ocr.HYBRID_FALLBACK_REASONS (lockstep test): the closed vocabulary of the hybrid fallback reasons.
HYBRID_FALLBACK_REASONS: tuple[str, ...] = (
    "dots_layout_failed",
    "dots_layout_not_array",
    "dots_layout_unreadable",
    "dots_layout_degenerate",
)
#: r8 REASON RULE: a class pre-fills only when EVERY bracket row's reason is in its vocabulary. The ledger row the
#: product writes (km.ingest.ocr._persist_ocr_hybrid_fallback) carries ``detail.reasons`` = {reason: page count}, an
#: absent page reason written as "unknown"; a missing, empty or non-object ``reasons``, or any key outside the
#: vocabulary, makes the row non-conforming. furniture_only's rule is its key itself (severity info).
ROUTINE_DEG_REASON_RULE: dict[str, tuple[str, ...]] = {
    "ingest.ocr_hybrid_fallback|warn": HYBRID_FALLBACK_REASONS,
}


#: r9 (card r9 section 0.2, SLOT C9-4): the tool's VENUES. ``esmoke`` is r8's form, unchanged in every output byte:
#: the pinned sample, r8's owed reads, r8's ceilings. ``efinal`` is the e-Final's: the population is EVERY row of the
#: promoted list (the pinned ``--manifest``), the owed reads are r9's, the two OI-1062 classes use the like-for-like
#: ceiling, and R-MEM / R-UNITS are read from the [DS] samples by ``state``. A readings / secf file carries the key
#: ``venue`` ONLY at the e-Final (absent = esmoke), so no e-Smoke output moves.
ESMOKE, EFINAL = "esmoke", "efinal"
VENUES: tuple[str, ...] = (ESMOKE, EFINAL)
#: r9 (REVIEW-ESMOKE-SCORE-fable m7; card r9 C9-5): the STAGE whose DISTINCT done-job documents are a SLOT class's
#: denominator: in the rates file (the reference window) AND, at the e-Final, in the ceiling:
#:   ceiling = max(ROUTINE_DEG_MIN, ceil(3 x rows / documents x the READ bracket's documents with a done job of it)).
#: r8 multiplied the per-stage-document rate by ALL population documents (70 and 32 at N = 151, where like for like
#: reads 16 and 6 on 34 figure and 28 ocr documents).
ROUTINE_DEG_SLOT_STAGE: dict[str, str] = {
    "ingest.figure_text_furniture_only|info": "figure",
    "ingest.ocr_hybrid_fallback|warn": "ocr",
}


def load_routine_rates(path: Path, expect_sha256: str | None) -> dict[str, dict[str, int]]:
    """SLOT C8-4's input: ``{class|severity: {"rows": int >= 0, "documents": int >= 1}}`` over ROUTINE_DEG_SLOT keys
    only (a key outside it, another field or a non-integer REFUSES); a slot key absent stays UNSET."""
    raw = json.loads(_pinned(path, expect_sha256, "routine rates"))
    if not isinstance(raw, Mapping):
        raise Refused("REFUSED: routine rates must be a JSON object")
    out: dict[str, dict[str, int]] = {}
    for k, v in raw.items():
        if k not in ROUTINE_DEG_SLOT:
            raise Refused(f"REFUSED: routine rates name {k!r}, not a SLOT C8-4 class")
        if (
            not isinstance(v, Mapping)
            or set(v) != {"rows", "documents"}
            or type(v["rows"]) is not int
            or type(v["documents"]) is not int
            or v["rows"] < 0
            or v["documents"] < 1
        ):
            raise Refused(
                f"REFUSED: routine rate {k!r} is not {{rows: int >= 0, documents: int >= 1}}"
            )
        out[str(k)] = {"rows": int(v["rows"]), "documents": int(v["documents"])}
    return out


def routine_rate(key: str, slot_rates: Mapping[str, Any] | None = None) -> float | None:
    """The rate of a routine class: the fixed list's, or SLOT C8-4's from the read's input; None = not routine."""
    if key in ROUTINE_DEG_RATE:
        return ROUTINE_DEG_RATE[key]
    got = (slot_rates or {}).get(key) if key in ROUTINE_DEG_SLOT else None
    if not isinstance(got, Mapping):
        return None
    rows, docs = got.get("rows"), got.get("documents")
    if type(rows) is not int or type(docs) is not int or rows < 0 or docs < 1:
        return None  # fails closed: a malformed slot reads UNSET, never routine
    return rows / docs


def routine_ceiling(
    key: str,
    n_docs: int,
    slot_rates: Mapping[str, Any] | None = None,
    stage_docs: Mapping[str, Any] | None = None,
) -> int:
    """The row ceiling of a routine class for a population of ``n_docs`` documents (-1: not routine).

    r9: with ``stage_docs`` (the e-Final form: ``DEG.stage_documents`` of the read) a SLOT class's ceiling is LIKE FOR
    LIKE: its per-stage-document rate x the read bracket's documents of that stage. A SLOT class whose stage count is
    absent or not a non-negative integer is NOT routine (-1: it fails closed and seeds UNSET). ``stage_docs`` None is
    r8's form (x ``n_docs``), kept for the e-Smoke venue."""
    rate = routine_rate(key, slot_rates)
    if rate is None:
        return -1
    if stage_docs is not None and key in ROUTINE_DEG_SLOT_STAGE:
        n_stage = stage_docs.get(key)
        if type(n_stage) is not int or n_stage < 0:
            return -1
        return max(ROUTINE_DEG_MIN, math.ceil(3 * rate * n_stage))
    return max(ROUTINE_DEG_MIN, math.ceil(3 * rate * n_docs))


ROUTINE_DEG_EVIDENCE = (
    "eval/reports/session-143/lanes/s143-smokecard/ESMOKE-REVIEW-CARD.txt#ROUTINE-DEG"
)
#: r9: the same key at the e-Final venue (the e-Final card's R-ANY (c)). The card is a DRAFT at this path today; if it
#: is bound at another path, this constant moves with the tool sha taken at the binding (card r9 SLOT C9-1).
ROUTINE_DEG_EVIDENCE_EFINAL = (
    "eval/reports/session-143/lanes/s143-rb16/EFINAL-REVIEW-CARD-r9-DRAFT.txt#ROUTINE-DEG"
)
#: The claim stages (km.orchestrator.stages.CLAIM_STAGES, lockstep test): a final failure of one of them on a live
#: document is marked documents.meta.claim_stage_failed {stage, reason_code, job_id, attempts, at} (D-584, s143-failmark).
CLAIM_STAGES: tuple[str, ...] = (
    "extract",
    "resolve",
    "relate",
    "admit",  # session 147 K3 CF-1: the new graph's two stages (inert stubs until lanes L2 / L3a), the lockstep
    "link",
    "contradict",
    "cluster",
    "advisory_sweep",
    "regen_pages",
)
#: ANY-ZC classes that are cross-checks, not zero-claim causes (a document may sit in one of them AND in a cause class).
ZC_CROSS_CHECKS = frozenset(
    {"d562_with_claims", "claim_stage_failed_mark_with_claims", "claim_stage_failed_unmarked",
     "claim_stage_failed_mark_without_job", "only_quoted_text_over_cap"}
)  # fmt: skip
#: LANG: a document stored 'und' holding exactly this many text chunks (S10 trace) is the short-text case: EXPECTED.
#: r2 T2: exactly the traced shape: ONE text chunk, itself labelled 'und'; never the fa group (no fa trace).
LANG_UND_SHORT_MAX_CHUNKS = 1
#: r2 T2: caps on the two EXPECTED classes (reference rates 2 of 55 and 1 of 65 on today's store, probes/
#: s10_trace.out); above a cap the class reads INVESTIGATE, so a PASS class can never swallow a population.
LANG_UND_SHORT_CAP = 3
ONLY_QUOTED_CAP = 2


#: This file's own sha256, written into every output so the instrument that produced it is visible (r1 S9).
TOOL_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


class Refused(SystemExit):
    """A refusal (exit 2): the input is not the pinned one, or a sheet breaks the card's vocabulary or floor."""

    def __init__(self, msg: str):
        super().__init__(2)
        self.msg = msg

    def __str__(self) -> str:
        return self.msg


# ------------------------------------------------------------------------------------------------- inputs
def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pinned(path: Path, expect: str | None, what: str) -> bytes:
    raw = path.read_bytes()
    got = hashlib.sha256(raw).hexdigest()
    if expect is None or got != expect:
        raise Refused(f"REFUSED: {what} sha256 {got[:12]} is not the pinned one")
    return raw


def load_sample(path: Path, expect_sha256: str) -> list[dict[str, str]]:
    """The pinned P0a sample rows ``{sha256, route, group}``; refuses a file whose sha256 is not the pin."""
    rows = json.loads(_pinned(path, expect_sha256, "sample"))["rows"]
    out = []
    for r in rows:
        cell = str(r["cell"]).split("/")
        group = cell[1] if len(cell) > 1 else "other"
        out.append(
            {
                "sha256": str(r["sha256"]),
                "route": Path(str(r["path"])).suffix.lower().lstrip(".") or "none",
                "group": group if group in GROUPS else "other",
            }
        )
    return out


def load_full_list(path: Path, expect_sha256: str | None) -> list[dict[str, str]]:
    """r9 (card r9 C9-3 / C9-4): the e-Final population, EVERY row of the pinned promoted list (``files``), in the
    sample's shape ``{sha256, route, group}``: the route from the row's path suffix, the group from its ``group``.
    REFUSES a list with no rows, a row without a sha256 / path, or a sha256 listed twice."""
    files = json.loads(_pinned(path, expect_sha256, "manifest")).get("files")
    if not isinstance(files, list) or not files:
        raise Refused("REFUSED: the promoted list holds no files rows")
    out: list[dict[str, str]] = []
    for r in files:
        if not isinstance(r, Mapping) or not r.get("sha256") or not r.get("path"):
            raise Refused("REFUSED: a promoted-list row without sha256 / path")
        group = str(r.get("group") or "other")
        out.append(
            {
                "sha256": str(r["sha256"]),
                "route": Path(str(r["path"])).suffix.lower().lstrip(".") or "none",
                "group": group if group in GROUPS else "other",
            }
        )
    if len({r["sha256"] for r in out}) != len(out):
        raise Refused("REFUSED: the promoted list names a sha256 twice")
    return out


def load_shalist(path: Path, expect_sha256: str | None) -> set[str]:
    raw = _pinned(path, expect_sha256, f"list {path.name}")
    return {ln.strip() for ln in raw.decode("ascii").splitlines() if ln.strip()}


def load_scan_shas(path: Path, expect_sha256: str | None) -> set[str]:
    """The manifest's scan rows (``scan_params`` non-null), the population the scorer's P2 reads."""
    files = json.loads(_pinned(path, expect_sha256, "manifest"))["files"]
    return {str(r["sha256"]) for r in files if r.get("scan_params")}


def load_scan_pages(path: Path, expect_sha256: str | None) -> dict[str, int]:
    """r3 U4: the manifest's ``scanned_pages`` per scan row (P2's page basis; never scan_params.native_page_count)."""
    files = json.loads(_pinned(path, expect_sha256, "manifest"))["files"]
    return {
        str(r["sha256"]): int(r["scanned_pages"])
        for r in files
        if r.get("scan_params") and type(r.get("scanned_pages")) is int
    }


_KIT_SHA = re.compile(r"(?<![0-9A-Za-z])sha256=([0-9a-f]{64})(?![0-9A-Za-z])")


def load_kit_docs(path: Path) -> list[str]:
    """r8 B5 (D-672 (d)): the worker deploy-marker kit's record ``<kit run root>/docs.made`` (one line per document,
    ``<kind> path=... sha256=<hex> nonce=...``, scripts/deploy/ingest-marker.sh ``make``). REFUSES a file that does
    not hold exactly two lines, each with exactly one sha256, the two distinct."""
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    shas = [_KIT_SHA.findall(ln) for ln in lines]
    if len(lines) != 2 or any(len(s) != 1 for s in shas) or shas[0] == shas[1]:
        raise Refused(
            f"REFUSED: {path.name} must hold exactly two lines with one distinct sha256= each (the kit's docs.made)"
        )
    return sorted(s[0] for s in shas)


def d3_sample_levers(
    levers: Mapping[str, Any], record_sites: Sequence[str] = ()
) -> tuple[str | None, dict[str, float]]:
    """r8 B1: the seed and the per-site shares of the GO's lever list (the file `lev` checks against the deployed
    km.toml). Every call site's share is required; the seed ``decide.record.seed`` is required whenever a share lies
    strictly between 0 and 1 (km.decide.sites.in_sample reads no seed at 0 or 1). ONE predicate for `lev` (at drain
    start) and `read` (at T0) (REVIEW-card8-fable m2, D-677). r8 m1: a call site the GO RECORDS (``record_sites``)
    with a list share <= 0 is an inconsistent GO and REFUSES (it would read every document out of the sample)."""
    shares: dict[str, float] = {}
    for site in D3_CALL_SITES:
        v = levers.get(f"decide.record.sites.{site}.share")
        if type(v) not in (int, float) or not 0.0 <= float(v) <= 1.0:
            raise Refused(
                f"REFUSED: the lever list holds no numeric decide.record.sites.{site}.share in [0, 1]"
            )
        shares[site] = float(v)
        if site in record_sites and shares[site] <= 0.0:
            raise Refused(
                f"REFUSED: the GO records {site} but its lever list share is {shares[site]} (an inconsistent GO)"
            )
    seed = levers.get("decide.record.seed")
    if seed is not None and not isinstance(seed, str):
        raise Refused("REFUSED: decide.record.seed in the lever list is not a string")
    if seed is None and any(0.0 < s < 1.0 for s in shares.values()):
        raise Refused(
            "REFUSED: a d3 call site's share lies strictly between 0 and 1 and the lever list names no"
            " decide.record.seed (the in-sample documents cannot be told)"
        )
    return seed, shares


def derived_root(km_toml: Path, explicit: Path | None) -> Path:
    """OI-1059 (P3-1, D-638): the ONE derived root of a read — the given (deployed) km.toml's [paths].derived, with
    the store's own default (``/srv/km/derived``, km.common.config.load_config) only when the key is absent. An
    explicit ``--derived-dir`` must name the SAME directory (resolved) or the read REFUSES: on a clone the clone's
    km.toml names the clone's tree, and a constant default silently read production's canon."""
    cfg = tomllib.loads(km_toml.read_text(encoding="utf-8"))
    root = Path(str(cfg.get("paths", {}).get("derived", "/srv/km/derived"))).resolve()
    if explicit is not None and Path(explicit).resolve() != root:
        raise Refused(
            f"REFUSED: --derived-dir {explicit} is not the km.toml's paths.derived {root} (OI-1059)"
        )
    return root


def contained_capture(raw: str, derived_dir: Path) -> Path | None:
    """OI-1072 (D-700 n-4): the capture path ``raw`` resolved, ONLY when it lies inside the read's derived tree; else None.

    Containment is tested LEXICALLY first (``os.path.normpath``, no filesystem call): a path outside ``derived_dir``
    is refused before anything stats, resolves or opens it, so a store whose rows carry another tree's capture paths
    (a clone restored from production, a copy keeping its source's paths) never touches that tree. A relative path
    is refused (a capture path is written absolute). Only a lexically contained path is resolved, and the resolved
    path is tested again (a symlink inside the tree that leads out of it is refused too)."""
    root = Path(derived_dir)
    real_root = root.resolve()  # the read's OWN tree (its own ancestors only)
    roots = {Path(os.path.normpath(root)), real_root}
    cand = Path(raw)
    if not cand.is_absolute() or not root.is_absolute():
        return None
    lexical = Path(os.path.normpath(cand))
    if not any(lexical.is_relative_to(r) for r in roots):
        return None
    resolved = lexical.resolve()
    return resolved if resolved.is_relative_to(real_root) else None


def record_sites(km_toml: Path) -> list[str]:
    """Sites the deployed km.toml records at share > 0 (``[decide.record]`` enabled); [] when it records none."""
    cfg = tomllib.loads(km_toml.read_text(encoding="utf-8"))
    rec = cfg.get("decide", {}).get("record", {})
    if rec.get("enabled") is not True:
        return []
    sites = rec.get("sites", {})
    return sorted(
        s
        for s, row in sites.items()
        if isinstance(row, Mapping)
        and row.get("mode") == "record"
        and float(row.get("share", 0) or 0) > 0
    )


def deployed_languages(km_toml: Path) -> list[str]:
    """r3 N4: the deployed [languages].active, compared with the GO's (--expect-languages)."""
    cfg = tomllib.loads(km_toml.read_text(encoding="utf-8"))
    return sorted(str(x) for x in cfg.get("languages", {}).get("active", []))


def parse_sites(arg: str) -> list[str]:
    """The GO's site list: comma-separated, names stripped; an unknown name is REFUSED (r2 T6 (b))."""
    names = [x.strip() for x in arg.split(",") if x.strip()]
    bad = sorted(set(names) - set(D3_SITES))
    if bad:
        raise Refused(f"REFUSED: unknown d3 site(s) {bad} in --expect-record-sites")
    return sorted(set(names))


def answer_ok(answer: str, languages: Sequence[str]) -> bool:
    """The closed answer vocabulary of the d3 sink (no text): yes / no / none, cN, or an active language code."""
    return answer in ANSWER_FIXED or bool(ANSWER_OPTION.match(answer)) or answer in set(languages)


# ------------------------------------------------------------------------------------------------- the read
@contextlib.contextmanager
def read_only(dsn: str, want_db: str) -> Iterator[Any]:
    """ONE READ ONLY transaction (MIG.12: asserted by SHOW, never PGOPTIONS), bounded, always rolled back; refuses
    unless ``current_database()`` is ``want_db``."""
    if "+psycopg" not in dsn:
        dsn = dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    eng = create_engine(dsn)
    try:
        with eng.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            if conn.execute(text("SHOW transaction_read_only")).scalar_one() != "on":
                raise Refused("REFUSED: transaction not read only")
            db = conn.execute(text("SELECT current_database()")).scalar_one()
            if db != want_db:
                raise Refused(f"REFUSED: current_database() = {db!r}, wanted {want_db!r}")
            conn.execute(text("SET LOCAL statement_timeout = '120s'"))
            conn.execute(text("SET LOCAL work_mem = '32MB'"))
            try:
                yield conn
            finally:
                conn.rollback()
    finally:
        eng.dispose()


def arm(
    classes: Mapping[str, tuple[int, str]],
    rule: str,
    *,
    n: int,
    min_n: int,
    complete: bool = True,
    **fields: Any,
) -> dict[str, Any]:
    """One arm: its non-zero classes, its reading (the worst class), its counts. Below min n, and on an incomplete
    population, a NO_READING class is ALWAYS added (it never drops when another class fired)."""
    live = {k: {"n": c, "reading": r} for k, (c, r) in sorted(classes.items()) if c}
    if n < min_n:
        live["population_below_min_n"] = {"n": n, "reading": NO_READING}
    if not complete:  # r1 S8: never dropped, whatever else fired
        live["population_incomplete"] = {"n": n, "reading": NO_READING}
    worst = max((v["reading"] for v in live.values()), key=RANK.__getitem__, default=PASS)
    return {"reading": worst, "classes": live, "n": n, "min_n": min_n, "rule": rule, **fields}


def _jint(src: str, field: str) -> str:
    """r7: an int of documents.meta.extract_grounding (raw_claims) or of its unsupported_by_reason (entity), NULL
    when absent or not an integer."""
    path = (
        f"{src} -> 'extract_grounding'"
        if field == "raw_claims"
        else f"{src} -> 'extract_grounding' -> 'unsupported_by_reason'"
    )
    return (
        f"CASE WHEN jsonb_typeof({path} -> '{field}') = 'number' AND ({path} ->> '{field}')::numeric % 1 = 0"
        f" THEN ({path} ->> '{field}')::int END"
    )


def read_store(
    conn: Any,
    sample: Sequence[Mapping[str, str]],
    *,
    since_ts: str,
    since_audit_id: int,
    derived_dir: Path,
    expect_attachments: int,
    expected_sites: Sequence[str],
    deployed_sites: Sequence[str],
    expect_pin: str,
    languages: Sequence[str],
    stay_whole: set[str] | None = None,
    scan_shas: set[str] | None = None,
    scan_pages: Mapping[str, int] | None = None,
    deployed_languages: Sequence[str] | None = None,
    inv01_scope: str = "store",
    kit_shas: Sequence[str] | None = None,
    d3_seed: str | None = None,
    d3_shares: Mapping[str, float] | None = None,
    venue: str = ESMOKE,
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Every arm over one connection (the caller makes it read only). Returns ``(readings, keys)``: readings are
    counts only; keys map ``<arm>.<class>`` to sorted document sha256s (local-only).

    r9: ``venue`` EFINAL adds ``DEG.stage_documents`` (the like-for-like denominators of the SLOT classes: the
    bracket's distinct documents with a done job of each class's stage, the kit's left out); ``sample`` is then the
    full list (the CLI's ``load_full_list``). ESMOKE adds nothing: r8's readings, key for key.

    r8 B5: ``kit_shas`` (the marker kit's two documents) are left out of EVERY bracket-wide arm by km.documents.sha256
    and read on the KIT arm alone (None: no kit given, the arms count whatever is there). r8 B1: ``d3_seed`` /
    ``d3_shares`` are the GO's d3 sample levers (None: every document reads in-sample, the share-1.0 form)."""
    from km.claims.grounding import ground_claim
    from km.common.spanmap import read_canon_text

    keys: dict[str, list[str]] = defaultdict(list)
    by_sha = {r["sha256"]: r for r in sample}
    # --- r8 B5: the kit's documents, by identity -------------------------------------------------------
    kit = sorted(set(kit_shas or ()))
    kit_docs: dict[str, dict[str, Any]] = {}
    kit_jobs: list[str] = []
    if kit:
        kit_docs = {
            str(r["doc_id"]): dict(r)
            for r in conn.execute(
                text(
                    "SELECT doc_id, sha256, status::text AS status, quarantine_code FROM km.documents"
                    " WHERE sha256 = ANY(:k)"
                ),
                {"k": kit},
            ).mappings()
        }
        if kit_docs:
            kit_jobs = [
                str(r[0])
                for r in conn.execute(
                    text("SELECT job_id FROM km.jobs WHERE doc_id = ANY(CAST(:d AS uuid[]))"),
                    {"d": sorted(kit_docs)},
                )
            ]
    #: the exclusion every bracket-wide arm applies (empty arrays when no kit: `<> ALL('{}')` is true)
    kx = {
        "kx_shas": kit,
        "kx_docs": sorted(kit_docs),
        "kx_subjects": sorted(kit_docs) + kit_jobs,
    }
    deg_kx = (
        " AND (coalesce(subject_type, '') NOT IN ('document', 'job')"
        " OR coalesce(subject_id, '') <> ALL(CAST(:kx_subjects AS text[])))"
        " AND coalesce(detail ->> 'sha256', '') <> ALL(CAST(:kx_shas AS text[]))"
    )
    doc_cols = (
        "d.doc_id, d.sha256, d.status::text AS status, lower(d.ext) AS ext,"
        " d.source_type::text AS source_type, d.language, d.page_count, d.quarantine_code,"
        " octet_length(d.filename) AS fn_bytes, d.meta ? 'mojibake_shape' AS has_shape,"
        " d.meta -> 'mojibake_shape' AS shape, coalesce((d.meta -> 'mojibake' ->> 'c1_controls')::int, 0) AS c1,"
        " coalesce((d.meta -> 'encoding_repair' ->> 'double_utf8_runs')::int, 0) AS rep_runs,"
        " coalesce((d.meta -> 'encoding_repair' ->> 'c1_as_cp1252')::int, 0) AS rep_c1,"
        " d.meta ? 'extract_capture' AS has_capture, d.meta -> 'extract_capture' ->> 'error' AS capture_error,"
        " d.meta ? 'visual_embed_too_long' AS visual_skip_record,"
        " coalesce((d.meta -> 'extract_batch_shrink' ->> 'isolated_n')::int, 0) AS isolated_n,"
        " d.meta -> 'claim_stage_failed' ->> 'stage' AS stage_failed_mark"
    )
    docs = {
        str(r["doc_id"]): dict(r)
        for r in conn.execute(
            text(f"SELECT {doc_cols} FROM km.documents d WHERE d.sha256 = ANY(:shas)"),  # noqa: S608
            {"shas": sorted(by_sha)},
        ).mappings()
    }
    children: dict[str, dict] = {}
    if docs:
        for r in conn.execute(
            text(
                f"SELECT {doc_cols} FROM km.doc_links l JOIN km.documents d ON d.doc_id = l.child_doc_id"  # noqa: S608
                " WHERE l.link_kind = 'attachment' AND l.parent_doc_id = ANY(CAST(:p AS uuid[]))"
            ),
            {"p": list(docs)},
        ).mappings():
            children[str(r["doc_id"])] = dict(r)
    pop = {**docs, **children}
    ids = sorted(pop)
    not_terminal = sum(1 for p in pop.values() if p["status"] in NOT_TERMINAL)
    complete = len(docs) == len(sample) and not_terminal == 0

    jobs: dict[str, Counter] = defaultdict(Counter)
    chunks: dict[str, dict[str, int]] = {}
    text_spans: dict[str, list[tuple[int, int]]] = defaultdict(list)
    claims: dict[str, tuple[int, int, int, int]] = {}
    ran: set[str] = set()
    regions: dict[str, list[tuple[str, int | None, int | None]]] = defaultdict(list)
    if ids:
        p = {"ids": ids}
        for r in conn.execute(
            text(
                "SELECT doc_id, stage, status, coalesce(reason_code, '') AS reason, count(*) AS n FROM km.jobs"
                " WHERE doc_id = ANY(CAST(:ids AS uuid[])) GROUP BY 1, 2, 3, 4"
            ),
            p,
        ).mappings():
            jobs[str(r["doc_id"])][(r["stage"], r["status"], r["reason"])] += int(r["n"])
        for r in conn.execute(
            text(
                "SELECT doc_id, count(*) AS n,"
                f" count(*) FILTER (WHERE {ELIGIBLE}) AS elig,"  # noqa: S608 — a fixed predicate
                " count(*) FILTER (WHERE kind IN ('text', 'table') AND quoted) AS quoted,"
                " count(*) FILTER (WHERE kind IN ('text', 'table')) AS tt,"
                " count(*) FILTER (WHERE kind = 'text' AND NOT graphic_dropped AND language = 'und') AS txt_und,"
                " count(*) FILTER (WHERE retrievable) AS retr,"
                " count(*) FILTER (WHERE kind = 'text' AND NOT graphic_dropped) AS txt,"
                " count(*) FILTER (WHERE kind = 'visual') AS vis,"
                " count(*) FILTER (WHERE kind IN ('text', 'table') AND retrievable AND NOT graphic_dropped"
                "                  AND embedding IS NULL) AS no_vec,"
                " count(*) FILTER (WHERE kind = 'visual' AND NOT graphic_dropped AND embedding_v IS NULL) AS no_vvec"
                " FROM km.chunks WHERE doc_id = ANY(CAST(:ids AS uuid[])) GROUP BY 1"
            ),
            p,
        ).mappings():
            chunks[str(r["doc_id"])] = {
                k: int(r[k])
                for k in (
                    "n",
                    "elig",
                    "quoted",
                    "tt",
                    "txt",
                    "txt_und",
                    "retr",
                    "vis",
                    "no_vec",
                    "no_vvec",
                )
            }
        for r in conn.execute(
            text(
                "SELECT doc_id, char_start, char_end FROM km.chunks WHERE doc_id = ANY(CAST(:ids AS uuid[]))"
                " AND kind IN ('text', 'table') AND NOT graphic_dropped AND char_end > char_start"
            ),
            p,
        ):
            text_spans[str(r[0])].append((int(r[1]), int(r[2])))
        for r in conn.execute(
            text(
                "SELECT doc_id, count(*) AS n, count(*) FILTER (WHERE superseded_by IS NULL) AS live,"
                " count(*) FILTER (WHERE support ? 'judge') AS judged,"
                " count(*) FILTER (WHERE (support #>> '{judge,acted}') = 'true') AS acted"
                " FROM km.claims WHERE doc_id = ANY(CAST(:ids AS uuid[])) GROUP BY 1"
            ),
            p,
        ).mappings():
            claims[str(r["doc_id"])] = (
                int(r["n"]),
                int(r["live"]),
                int(r["judged"]),
                int(r["acted"]),
            )
        ran = {
            str(r[0])
            for r in conn.execute(
                text(
                    "SELECT DISTINCT doc_id FROM km.extraction_passes WHERE doc_id = ANY(CAST(:ids AS uuid[]))"
                ),
                p,
            )
        }
        for r in conn.execute(
            text(
                "SELECT doc_id, quarantine_code, page_start, page_end FROM km.doc_regions"
                " WHERE doc_id = ANY(CAST(:ids AS uuid[]))"
            ),
            p,
        ):
            regions[str(r[0])].append((str(r[1] or ""), r[2], r[3]))

    def has(d: str, stage: str, status: str, reason: str | None = None) -> bool:
        return any(
            k[0] == stage and k[1] == status and (reason is None or k[2] == reason) and n
            for k, n in jobs[d].items()
        )

    def sha(d: str) -> str:
        return str(pop[d]["sha256"])

    def ch(d: str, k: str) -> int:
        return chunks.get(d, {}).get(k, 0)

    out: dict[str, Any] = {
        "population": {
            "sample_rows": len(sample),
            "present": len(docs),
            "absent": len(sample) - len(docs),
            "attachment_children": len(children),
            "documents": len(pop),
            "not_terminal": not_terminal,
            "complete": complete,
            "status": dict(sorted(Counter(p["status"] for p in pop.values()).items())),
        }
    }

    # --- ANY-ZC (R-ANY; D-562; review finding 4) ------------------------------------------------------
    live_docs = [d for d in ids if pop[d]["status"] in LIVE]
    zc: Counter = Counter()
    marked: Counter = Counter()
    for d in live_docs:
        d562 = has(d, "resolve", "failed", "EmbedIntegrityError") and not has(d, "resolve", "done")
        live = claims.get(d, (0, 0, 0, 0))[1]
        mark = pop[d]["stage_failed_mark"]
        if mark:
            marked[str(mark)] += 1
        # D-584 / D-587: the mark is a CROSS-CHECK of the job rows (D-581 keeps the job rows as the evidence)
        final_failed = [
            st for st in CLAIM_STAGES if has(d, st, "failed") and not has(d, st, "done")
        ]
        if final_failed and not mark:
            zc["claim_stage_failed_unmarked"] += 1
            keys["ANY-ZC.claim_stage_failed_unmarked"].append(sha(d))
        if mark and not any(
            has(d, str(mark), s2) for s2 in ("failed", "queued", "running", "blocked")
        ):
            zc["claim_stage_failed_mark_without_job"] += 1
            keys["ANY-ZC.claim_stage_failed_mark_without_job"].append(sha(d))
        if live:
            if d562:
                zc["d562_with_claims"] += 1
                keys["ANY-ZC.d562_with_claims"].append(sha(d))
            if mark:  # D-584: a later claim stage (relate / contradict) failed for good on a document that kept claims
                zc["claim_stage_failed_mark_with_claims"] += 1
                keys["ANY-ZC.claim_stage_failed_mark_with_claims"].append(sha(d))
            continue
        if d562:
            cls = "d562_resolve_embed_integrity"
        elif any(k[1] == "failed" and n for k, n in jobs[d].items()):
            cls = "stage_failed"
        elif any(k[1] in ("queued", "running", "blocked") and n for k, n in jobs[d].items()):
            cls = "stage_open"
        elif ch(d, "n") == 0:
            cls = (
                "no_chunks_coded" if (pop[d]["quarantine_code"] or regions.get(d)) else "no_chunks"
            )
        elif pop[d]["source_type"] in INELIGIBLE_SOURCE_TYPES:
            cls = "source_type_ineligible"
        elif ch(d, "elig") == 0:
            # S10 trace: an e-mail holding only its quoted reply (load_extract_doc reads NOT quoted) is designed
            # r2 T2: an e-mail, and EVERY text / table chunk quoted (one count against the same count)
            only_quoted = (
                pop[d]["ext"] == "eml" and ch(d, "tt") > 0 and ch(d, "quoted") == ch(d, "tt")
            )
            cls = "only_quoted_text" if only_quoted else "no_eligible_chunks"
        elif not has(d, "extract", "done"):
            cls = "no_extract_done"
        elif d not in ran:
            cls = "extract_skipped"
        else:
            cls = "extract_ran_no_claims"
        zc[cls] += 1
        keys[f"ANY-ZC.{cls}"].append(sha(d))
    zc_reading = {
        "d562_resolve_embed_integrity": DEFECT,
        "d562_with_claims": DEFECT,
        "claim_stage_failed_mark_with_claims": DEFECT,
        "claim_stage_failed_unmarked": DEFECT,
        "claim_stage_failed_mark_without_job": INVESTIGATE,
        "stage_failed": DEFECT,
        "stage_open": DEFECT,
        "no_chunks": DEFECT,
        "no_extract_done": DEFECT,
        "no_chunks_coded": INVESTIGATE,
        "no_eligible_chunks": INVESTIGATE,
        "extract_skipped": INVESTIGATE,
        "extract_ran_no_claims": INVESTIGATE,
        "source_type_ineligible": PASS,
        "only_quoted_text": PASS,
        "only_quoted_text_over_cap": INVESTIGATE,
    }
    zc["only_quoted_text_over_cap"] = int(zc["only_quoted_text"] > ONLY_QUOTED_CAP)
    out["ANY-ZC"] = arm(
        {k: (zc[k], r) for k, r in zc_reading.items()},
        "each live document without a live claim in ONE cause class (classes carry their own reading)",
        n=len(live_docs),
        min_n=1,
        complete=complete,
        live_documents=len(live_docs),
        zero_claim_by_cause={k: v for k, v in sorted(zc.items()) if k not in ZC_CROSS_CHECKS},
        claim_stage_failed_marks_by_stage=dict(sorted(marked.items())),
    )

    # --- TEN (R-TENSION) ------------------------------------------------------------------------------
    t = (
        conn.execute(
            text(
                "SELECT count(*) AS n, count(*) FILTER (WHERE created_at >= CAST(:s AS timestamptz)) AS in_bracket,"
                " count(*) FILTER (WHERE visibility = 'user') AS user_visible FROM km.tensions"
            ),
            {"s": since_ts},
        )
        .mappings()
        .one()
    )
    out["TEN"] = arm(
        {"tension_rows": (int(t["n"]), DEFECT)},
        "AR-06: any tension row, store-wide, is a DEFECT",
        n=1,
        min_n=1,
        tension_rows=int(t["n"]),
        in_bracket=int(t["in_bracket"]),
        user_visible=int(t["user_visible"]),
    )

    # --- EML (R-EMAIL) --------------------------------------------------------------------------------
    eml = [d for d in docs if pop[d]["ext"] == "eml"]
    e: Counter = Counter()
    for d in eml:
        pd = pop[d]
        if pd["rep_runs"] > 0:
            e["dark_repair_runs"] += 1
            keys["EML.dark_repair_runs"].append(sha(d))
        if pd["rep_c1"] > 0:
            e["live_remap"] += 1
            keys["EML.live_remap"].append(sha(d))
        if not pd["has_shape"]:
            e["shape_missing"] += 1
            keys["EML.shape_missing"].append(sha(d))
            continue
        s = pd["shape"]
        if not isinstance(s, Mapping):
            e["shape_null_no_body"] += 1
            continue
        if s.get("heuristic_enabled") is True:
            e["heuristic_enabled"] += 1
            keys["EML.heuristic_enabled"].append(sha(d))
        raw = int(s.get("raw_signatures") or 0)
        if s.get("suspect") is True or raw >= SIGNATURE_MIN:
            e["suspect_flagged"] += 1
            keys["EML.suspect_flagged"].append(sha(d))
        elif raw >= 1 and int(pd["c1"]) == 0:
            e["residual_silent"] += 1
            keys["EML.residual_silent"].append(sha(d))
        if int(s.get("would_repair_runs") or 0) > 0:
            e["would_repair_runs"] += 1
            keys["EML.would_repair_runs"].append(sha(d))
    for r in conn.execute(
        text(
            "SELECT ref ->> 'doc_id' AS d, coalesce((ref -> 'detail' ->> 'c1_controls')::int, 0) AS c1"
            " FROM km.audit_log WHERE id > :a AND action = 'quarantine' AND ref ->> 'code' = 'ENCODING'"
            " AND ref -> 'detail' ->> 'reason' = 'mojibake'"
        ),
        {"a": since_audit_id},
    ).mappings():
        if r["d"] in pop:
            cls = "heuristic_quarantine" if int(r["c1"]) <= C1_DEGRADE_MAX else "c1_quarantine"
            e[cls] += 1
            keys[f"EML.{cls}"].append(sha(str(r["d"])))
    e["encoding_residue_documents"] = sum(
        1 for d in ids if any(c == "ENCODING_RESIDUE" for c, _, _ in regions.get(d, []))
    )
    ledger = int(
        conn.execute(
            text(
                "SELECT count(*) FROM km.degradations WHERE class = 'ingest.eml_mojibake_suspect'"
                " AND ts >= CAST(:s AS timestamptz)" + deg_kx
            ),
            {"s": since_ts, **kx},
        ).scalar_one()
    )
    e["ledger_differs_from_flag"] = int(ledger != e["suspect_flagged"])
    e["attachment_filename_over_255_bytes"] = sum(
        1 for c in children.values() if int(c["fn_bytes"] or 0) > FILENAME_MAX_BYTES
    )
    e["attachments_lost"] = max(0, expect_attachments - len(children))
    e["attachments_extra"] = max(0, len(children) - expect_attachments)
    eml_reading = {
        "heuristic_enabled": DEFECT,
        "heuristic_quarantine": DEFECT,
        "dark_repair_runs": DEFECT,
        "attachments_lost": DEFECT,
        "attachment_filename_over_255_bytes": DEFECT,
        "shape_missing": INVESTIGATE,
        "suspect_flagged": INVESTIGATE,
        "residual_silent": INVESTIGATE,
        "would_repair_runs": INVESTIGATE,
        "live_remap": INVESTIGATE,
        "c1_quarantine": INVESTIGATE,
        "encoding_residue_documents": INVESTIGATE,
        "ledger_differs_from_flag": INVESTIGATE,
        "attachments_extra": INVESTIGATE,
        "shape_null_no_body": PASS,
    }
    out["EML"] = arm(
        {k: (e[k], r) for k, r in eml_reading.items()},
        "OI-916 / OI-917: the dark switch and the dark repair never act; every flag and C1 event is examined",
        n=len(eml),
        min_n=1,
        complete=complete,
        emails=len(eml),
        suspect_ledger_rows=ledger,
        attachments_expected=expect_attachments,
        attachments_found=len(children),
    )

    # --- SUP (R-SUPPORT; AR-05) -----------------------------------------------------------------------
    ext_done = [d for d in ids if has(d, "extract", "done") and d in ran]
    ext_skipped = sum(1 for d in ids if has(d, "extract", "done") and d not in ran)
    s_cls: Counter = Counter()
    for d in ext_done:
        if not pop[d]["has_capture"]:
            s_cls["capture_missing"] += 1
            keys["SUP.capture_missing"].append(sha(d))
        elif pop[d]["capture_error"]:
            s_cls["capture_error"] += 1
            keys["SUP.capture_error"].append(sha(d))
    judged = sum(claims.get(d, (0, 0, 0, 0))[2] for d in ids)
    acted = sum(claims.get(d, (0, 0, 0, 0))[3] for d in ids)
    s_cls["judge_not_reached"] = int(bool(ext_done) and acted == 0)
    out["SUP"] = arm(
        {k: (s_cls[k], DEFECT) for k in ("capture_missing", "capture_error", "judge_not_reached")},
        "AR-05: capture on every extract that RAN; judge-acted claims > 0 (accept mode, a reach test)",
        n=len(ext_done),
        min_n=1,
        complete=complete,
        extract_ran_documents=len(ext_done),
        extract_done_skipped=ext_skipped,
        judged_claims=judged,
        judge_acted_claims=acted,
    )

    # --- INV01 (R-EXTRACT) ----------------------------------------------------------------------------
    checked = mismatch = 0
    missing_canon: set[str] = set()
    if inv01_scope == "store":
        q = text(
            "SELECT c.doc_id, d.sha256, c.char_start, c.char_end, c.quote FROM km.claims c"
            " JOIN km.documents d ON d.doc_id = c.doc_id"
            " WHERE d.sha256 <> ALL(CAST(:kx_shas AS text[])) ORDER BY c.doc_id, c.claim_id"
        ).execution_options(yield_per=2000)
        res = conn.execute(q, {"kx_shas": kit})
    else:
        q = text(
            "SELECT c.doc_id, d.sha256, c.char_start, c.char_end, c.quote FROM km.claims c"
            " JOIN km.documents d ON d.doc_id = c.doc_id WHERE c.doc_id = ANY(CAST(:ids AS uuid[]))"
            " ORDER BY c.doc_id, c.claim_id"
        ).execution_options(yield_per=2000)
        res = conn.execute(q, {"ids": ids or ["00000000-0000-0000-0000-000000000000"]})
    cur_doc: str | None = None
    body: str | None = None
    bad_docs: set[str] = set()
    for r in res:
        if str(r[0]) != cur_doc:
            cur_doc = str(r[0])
            try:
                body = read_canon_text(derived_dir, str(r[1]))
            except FileNotFoundError:
                body = None
        if body is None:
            missing_canon.add(str(r[1]))
            continue
        checked += 1
        if not ground_claim(body, int(r[2]), int(r[3]), str(r[4])):
            mismatch += 1
            bad_docs.add(str(r[1]))
    keys["INV01.mismatch_documents"] = sorted(bad_docs)
    keys["INV01.canon_missing"] = sorted(missing_canon)
    out["INV01"] = arm(
        {"mismatches": (mismatch, DEFECT), "documents_canon_missing": (len(missing_canon), DEFECT)},
        "INV.01: every claim's canon[char_start:char_end] == quote; a claim-bearing document without canon is a"
        " DEFECT; NO_READING at 0 claims checked",
        n=checked,
        min_n=1,
        scope=inv01_scope,
        claims_checked=checked,
        mismatches=mismatch,
        documents_canon_missing=len(missing_canon),
    )

    # --- COVER (R-COVER) ------------------------------------------------------------------------------
    usable = {d for d in ids if pop[d]["status"] in LIVE and ch(d, "retr") > 0}
    scans = scan_shas or set()
    paths: dict[str, int] = {}
    for route in sorted({r["route"] for r in sample}):
        paths[f"route.{route}"] = sum(
            1 for d in usable if d in docs and by_sha[sha(d)]["route"] == route
        )
    for g in GROUPS:
        in_g = [d for d in usable if d in docs and by_sha[sha(d)]["group"] == g]
        paths[f"group.{g}"] = len(in_g)
        if scan_shas is not None:
            paths[f"ocr.{g}"] = sum(
                1 for d in in_g if sha(d) in scans and has(d, "ocr", "done") and ch(d, "tt") > 0
            )
    if stay_whole is not None:
        paths["whole_document"] = sum(1 for d in usable if sha(d) in stay_whole and d in ran)
    paths["batch_shrink_isolated"] = sum(1 for d in usable if int(pop[d]["isolated_n"] or 0) > 0)
    paths["attachment"] = sum(1 for d in usable if d in children)
    paths["figure_chunk"] = sum(1 for d in usable if ch(d, "vis") > 0)
    zeros = sorted(k for k, v in paths.items() if v == 0)
    # r5 W4, D-621 (R-143-38): a Farsi-only coverage gap never holds the verdict; the fa paths are a REPORT arm
    fa_zeros = [z for z in zeros if z in COVER_FA_PATHS]
    zeros = [z for z in zeros if z not in COVER_FA_PATHS]
    out["COVER-FA"] = arm(
        {f"zero.{z}": (1, NO_READING) for z in fa_zeros},
        "REPORT (R-143-38): the fa coverage paths; a zero is listed for the controller, never verdict-holding",
        n=1,
        min_n=0,
        paths={z: paths[z] for z in sorted(COVER_FA_PATHS) if z in paths},
    )
    out["COVER"] = arm(
        {f"zero.{z}": (1, NO_READING) for z in zeros},
        "each path >= 1 document that ended live AND holds a retrievable chunk; a zero is NO_READING for that path",
        n=len(usable),
        min_n=1,
        paths=paths,
        zero_paths=zeros,
    )

    # --- OCR (R-OCR) ----------------------------------------------------------------------------------
    o: Counter = Counter()
    scan_docs = [d for d in docs if sha(d) in scans]
    pages_total = pages_unacc = pages_code_alone = 0
    page_rows: list[dict[str, int]] = []
    for d in scan_docs:
        if pop[d]["status"] not in LIVE:
            o["scan_not_live"] += 1
            keys["OCR.scan_not_live"].append(sha(d))
            continue
        if not has(d, "ocr", "done"):
            o["scan_no_ocr_done"] += 1
            keys["OCR.scan_no_ocr_done"].append(sha(d))
        if (
            ch(d, "tt") == 0
        ):  # r3 N6: a text OR table chunk is text on the scan (a one-page all-table scan is fine)
            o["scan_live_no_text"] += 1
            keys["OCR.scan_live_no_text"].append(sha(d))
            continue
        pc = int(pop[d]["page_count"] or 0)
        if pc < 1:  # r3 U4: the arm would read nothing; never a vacuous PASS
            o["scan_page_count_missing"] += 1
            keys["OCR.scan_page_count_missing"].append(sha(d))
            continue
        want = (scan_pages or {}).get(sha(d))
        if (
            isinstance(want, int) and want != pc
        ):  # r3 U4: the manifest's scanned_pages (P2's basis) disagrees
            o["scan_page_count_differs_manifest"] += 1
            keys["OCR.scan_page_count_differs_manifest"].append(sha(d))
        coded: set[int] = set()
        for code, ps, pe in regions.get(d, []):
            if code not in OCR_PAGE_CODES:
                continue
            # r3 N3: an open bound is unbounded (the product's bounds test, OI-315); both NULL = the whole document
            lo = int(ps) if ps is not None else 1
            hi = int(pe) if pe is not None else pc
            coded.update(range(lo, hi + 1))
        # r2 T1: EXACT page accounting. A text or table chunk covers every page whose spanmap segments its
        # [char_start, char_end) touches (chunks.page is only the chunk's first page; the T1 trace on today's store
        # found the last 2 such pages held by table chunks: probes/t1_page_trace.out).
        try:
            from km.common.spanmap import read_spanmap

            sm = read_spanmap(derived_dir, sha(d))
            segments = sm.segments
            # r3 U3 / N2: a page must be an int; the spanmap must name THIS document
            if sm.sha256 != sha(d) or not all(type(g.page) is int for g in segments):
                raise ValueError("spanmap of another document or a non-integer page")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            o["scan_spanmap_unreadable"] += 1
            keys["OCR.scan_spanmap_unreadable"].append(sha(d))
            continue
        spans = sorted(text_spans.get(d, []))
        starts = [x[0] for x in spans]
        covered: set[int] = set()
        for seg in segments:
            i = bisect.bisect_left(starts, seg.canon_end)  # spans starting before the segment's end
            if any(e > seg.canon_start for _, e in spans[:i]):
                covered.add(seg.page)
        accounted = {pg for pg in covered | coded if 1 <= pg <= pc}
        unacc = max(0, pc - len(accounted))
        code_alone = len({pg for pg in coded - covered if 1 <= pg <= pc})
        if code_alone:
            keys["OCR.scan_pages_code_alone"].append(
                sha(d)
            )  # r5 M8: the scans behind the pooled share
        # r4 V4; r5 W5: only a scan of at least OCR_PER_SCAN_MIN_PAGES pages (one blank page of a 2-3 page scan is ordinary)
        if pc >= OCR_PER_SCAN_MIN_PAGES and code_alone / pc > OCR_CODE_ALONE_MAX_SHARE_PER_SCAN:
            o["scan_code_alone_over_share"] += 1
            keys["OCR.scan_code_alone_over_share"].append(sha(d))
        if (
            segments and max(g.page for g in segments) > pc
        ):  # r4 N4: the spanmap holds pages past page_count
            o["scan_page_count_differs_spanmap"] += 1
            keys["OCR.scan_page_count_differs_spanmap"].append(sha(d))
        pages_total += pc
        pages_unacc += unacc
        pages_code_alone += code_alone
        page_rows.append(
            {
                "page_count": pc,
                "unaccounted": unacc,
                "by_chunk": len({pg for pg in covered if 1 <= pg <= pc}),
                "by_code_alone": code_alone,
            }
        )
        if unacc >= OCR_UNACCOUNTED_MIN_PAGES:
            o["scan_pages_without_text"] += 1
            keys["OCR.scan_pages_without_text"].append(sha(d))
    out["OCR"] = arm(
        {
            "scan_live_no_text": (o["scan_live_no_text"], DEFECT),
            "scan_no_ocr_done": (o["scan_no_ocr_done"], DEFECT),
            "scan_not_live": (o["scan_not_live"], INVESTIGATE),
            # r2 T1: a page no text chunk's span touches and no OCR page code covers, counted exactly
            "scan_pages_without_text": (o["scan_pages_without_text"], INVESTIGATE),
            "scan_spanmap_unreadable": (o["scan_spanmap_unreadable"], DEFECT),
            "scan_page_count_missing": (o["scan_page_count_missing"], INVESTIGATE),
            "scan_page_count_differs_manifest": (
                o["scan_page_count_differs_manifest"],
                INVESTIGATE,
            ),
            "scan_page_count_differs_spanmap": (o["scan_page_count_differs_spanmap"], INVESTIGATE),
            "scan_code_alone_over_share": (o["scan_code_alone_over_share"], INVESTIGATE),
            # r3 U8: the share of scan pages accounted by an OCR page code alone
            "scan_pages_code_alone_over_share": (
                int(
                    bool(pages_total) and pages_code_alone / pages_total > OCR_CODE_ALONE_MAX_SHARE
                ),
                INVESTIGATE,
            ),
        },
        "every drawn scan that ended live has an ocr job done, a usable page count and >= 1 text / table chunk; every"
        " page is touched by a text or table chunk's canon span (through the spanmap) or carries an OCR page code; the"
        f" pages a code alone accounts are at most {OCR_CODE_ALONE_MAX_SHARE} of all scan pages",
        n=len(scan_docs),
        min_n=1 if scan_shas is not None else 10**9,
        complete=complete,
        scan_documents=len(scan_docs),
        pages_total=pages_total,
        pages_unaccounted=pages_unacc,
        pages_by_code_alone=pages_code_alone,
        per_scan_pages=sorted(page_rows, key=lambda x: (x["unaccounted"], x["page_count"])),
    )

    # --- LANG / LANG-FA (R-ANY / R-FARSI) -------------------------------------------------------------
    lang: Counter = Counter()
    lang_n: Counter = Counter()
    for d in docs:
        g = by_sha[sha(d)]["group"]
        if g == "other" or pop[d]["status"] not in LIVE:
            continue
        lang_n[g] += 1
        if (pop[d]["language"] or "") != g:
            if (
                g != "fa"
                and pop[d]["language"] == "und"
                and ch(d, "txt") == LANG_UND_SHORT_MAX_CHUNKS
                and ch(d, "txt_und") == ch(d, "txt")
            ):
                lang["und_short"] += (
                    1  # S10 trace: a one-chunk text the detector cannot place: EXPECTED
                )
                keys[f"LANG.{g}_stored_und_short"].append(sha(d))
            else:
                lang[g] += 1
                keys[f"LANG.{g}_stored_other"].append(sha(d))
    out["LANG"] = arm(
        {
            **{f"{g}_stored_other": (lang[g], INVESTIGATE) for g in ("en", "ru", "zh", "es")},
            "stored_und_short": (lang["und_short"], PASS),
            "stored_und_short_over_cap": (int(lang["und_short"] > LANG_UND_SHORT_CAP), INVESTIGATE),
        },
        "a live sampled document of group en / ru / zh / es stored under another documents.language: traced",
        n=sum(lang_n[g] for g in ("en", "ru", "zh", "es")),
        min_n=1,
        complete=complete,
        by_group={g: {"n": lang_n[g], "stored_other": lang[g]} for g in ("en", "ru", "zh", "es")},
    )
    out["LANG-FA"] = arm(
        {"fa_stored_other": (lang["fa"], INVESTIGATE)},
        "a live sampled fa-group document stored under another documents.language: traced (R-FARSI)",
        n=lang_n["fa"],
        min_n=1,
        complete=complete,
        fa_documents=lang_n["fa"],
    )

    # --- EMBED (R-EMBED) ------------------------------------------------------------------------------
    no_vec = sum(ch(d, "no_vec") for d in ids)
    # OI-1083 (card r10): a visual chunk without an image vector is owed a skip record only on a LIVE document. A
    # document-scope quarantine (CHUNK_STATS, ...) stops the pipeline before embed, by design; its count stays visible.
    embed_live = [d for d in ids if pop[d]["status"] in LIVE]
    vnot_live = sum(ch(d, "no_vvec") for d in ids if pop[d]["status"] not in LIVE)
    vdocs_unrec = [d for d in embed_live if ch(d, "no_vvec") and not pop[d]["visual_skip_record"]]
    vrec = sum(ch(d, "no_vvec") for d in embed_live if pop[d]["visual_skip_record"])
    for d in ids:
        if ch(d, "no_vec"):
            keys["EMBED.text_chunks_no_vector"].append(sha(d))
    for d in vdocs_unrec:
        keys["EMBED.visual_no_vector_unrecorded"].append(sha(d))
    out["EMBED"] = arm(
        {
            "text_chunks_no_vector": (no_vec, INVESTIGATE),
            "visual_no_vector_unrecorded": (
                sum(ch(d, "no_vvec") for d in vdocs_unrec),
                INVESTIGATE,
            ),
            "visual_no_vector_recorded_skip": (vrec, PASS),
            "visual_no_vector_not_live": (vnot_live, PASS),
        },
        "retrievable text / table chunks all carry a text vector; a visual chunk of a live document without an image"
        " vector carries the embed stage's skip record (OI-615); a non-live document's are counted, not owed (OI-1083)",
        n=sum(ch(d, "n") for d in ids),
        min_n=1,
        complete=complete,
    )

    # --- D3 (R-D3; review finding 5; L4 CARD-D3-RECORDER-SITES) ----------------------------------------
    # EVAL.34 (owner R-146-32; s146-dpol B2): pins are read as MODELS — a legacy full-pin digest maps to its model digest
    # through km.common.config.decide_pin_canon, so a window that spans an engine-BUILD move raises no pin defect and
    # one that spans a root or setting move still does; the builds are named (report-only). engine_build (migration
    # 0077) is read only when the column exists: on a clone taken before 0077 every row's build reads "unrecorded".
    from km.common.config import decide_pin_canon

    present = conn.execute(text("SELECT to_regclass('km.decide_records') IS NOT NULL")).scalar_one()
    has_build = bool(present) and bool(
        conn.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'km'"
                " AND table_name = 'decide_records' AND column_name = 'engine_build')"
            )
        ).scalar_one()
    )
    build_col = "engine_build" if has_build else "CAST(NULL AS text)"
    by_site: dict[str, Counter] = defaultdict(Counter)
    pins_by_site: dict[str, set[str]] = defaultdict(set)
    builds: Counter = Counter()
    recorded_no_pin = answer_bad = 0
    counters: dict[str, int] = {}
    if present:
        for r in conn.execute(
            text(
                f"SELECT site, outcome, pin_digest, answer, {build_col} FROM km.decide_records"  # noqa: S608 — one of two fixed literals
                " WHERE enqueued_at >= CAST(:s AS timestamptz)"
                " AND coalesce(doc_sha256, '') <> ALL(CAST(:kx_shas AS text[]))"
            ),
            {"s": since_ts, **kx},
        ):
            site, outcome, pin, ans = str(r[0]), str(r[1]), r[2], r[3]
            by_site[site][outcome] += 1
            if outcome == "recorded":
                if pin:
                    model, build = decide_pin_canon(str(pin), r[4])
                    pins_by_site[site].add(str(model))
                    builds[str(build) if build else "unrecorded"] += 1
                else:
                    recorded_no_pin += 1
                if ans is None or not answer_ok(str(ans), languages):
                    answer_bad += 1
    # r8: the hook counters are read whether or not the sink table exists (km.ingest_session_metrics, 0059)
    for r in conn.execute(
        text(
            "SELECT key, sum(value)::bigint AS n FROM km.ingest_session_metrics WHERE metric = 'decide_record'"
            " AND updated_at >= CAST(:s AS timestamptz) AND doc_id <> ALL(CAST(:kx_docs AS uuid[]))"
            " GROUP BY key"
        ),
        {"s": since_ts, **kx},
    ):
        counters[str(r[0])] = int(r[1])
    # r8 (card R-D3 NOT EXERCISED, D-660 (1); REVIEW-r15-r8-fable C-M1, D-672): the CALL SIDE over IN-SAMPLE
    # documents. The recorder samples DOCUMENTS by km.decide.sites.in_sample (IMPORTED, never re-implemented: t9).
    from km.decide import sites as d3_sites

    def d3_in_sample(site: str, doc_sha: str) -> bool:
        if d3_shares is None:
            return True  # no sample levers given: the share-1.0 form
        share_ = float(d3_shares.get(site, 0.0))
        if d3_seed is None and 0.0 < share_ < 1.0:
            raise Refused(
                f"REFUSED: no d3 seed for {site}'s share {share_} (the sample cannot be told)"
            )
        return d3_sites.in_sample(d3_seed or "", site, doc_sha, share_)

    call_rows: list[tuple[str | None, int | None]] = [
        (None if r[0] is None else str(r[0]), None if r[1] is None else int(r[1]))
        for r in conn.execute(
            text(
                "SELECT doc.sha256, CASE WHEN jsonb_typeof(a.ref -> 'calls') = 'number'"
                " AND (a.ref ->> 'calls')::numeric % 1 = 0 AND (a.ref ->> 'calls')::numeric >= 0"
                " THEN (a.ref ->> 'calls')::bigint END"
                " FROM km.audit_log a LEFT JOIN km.documents doc ON doc.doc_id::text = a.ref ->> 'doc_id'"
                " WHERE a.id > :a AND a.action = :act ORDER BY a.id"
            ),
            {"a": since_audit_id, "act": DISAMBIG_AUDIT_ACTION},
        )
    ]
    call_rows = [(s, c) for s, c in call_rows if s is None or s not in kit]
    resolve_jobs = Counter(
        str(r[0])
        for r in conn.execute(
            text(
                "SELECT d.sha256 FROM km.jobs j JOIN km.documents d ON d.doc_id = j.doc_id"
                " WHERE j.stage = 'resolve' AND j.status = 'done'"
                " AND j.finished_at >= CAST(:s AS timestamptz)"
                " AND d.sha256 <> ALL(CAST(:kx_shas AS text[]))"
            ),
            {"s": since_ts, **kx},
        )
    )
    resolved = sorted(resolve_jobs)
    calls: dict[str, dict[str, Any]] = {}
    for site in D3_CALL_SITES:
        call_docs = {s for s, _ in call_rows if s is not None}
        insample = {s: d3_in_sample(site, s) for s in sorted(call_docs | set(resolved))}
        # r8 m3 (D-677): at share >= 1.0 every document is in-sample, so a row whose document cannot be joined is
        # in the sampled side too (no hash is needed); below 1.0 it cannot be classified (an INVESTIGATE item)
        all_in = d3_shares is None or float(d3_shares.get(site, 0.0)) >= 1.0
        calls[site] = {
            "call_side_sampled": sum(
                c or 0 for s, c in call_rows if (insample[s] if s is not None else all_in)
            ),
            "call_side_all": sum(c or 0 for _, c in call_rows),
            "hook_side": sum(counters.get(f"{site}.{k}", 0) for k in D3_HOOK_SIDE),
            "row_side": sum(by_site[site].values()),
            "enqueued": counters.get(f"{site}.enqueued", 0),
            "sampled_out": counters.get(f"{site}.sampled_out", 0),
            # REPORT only: sampled_out's expected value is one bump per committed resolve prepare of an out-of-sample
            # document; the done resolve jobs are cut to the bracket by km.jobs.finished_at (n1, D-677)
            "resolve_done_jobs_out_of_sample": sum(
                n for s, n in resolve_jobs.items() if not insample[s]
            ),
            "call_documents": {
                "in_sample": sum(1 for s in call_docs if insample[s]),
                "out_of_sample": sum(1 for s in call_docs if not insample[s]),
            },
            "resolved_documents": {
                "in_sample": sum(1 for s in resolved if insample[s]),
                "out_of_sample": sum(1 for s in resolved if not insample[s]),
            },
            "call_rows_unjoined": sum(1 for s, _ in call_rows if s is None),
            "call_rows_calls_malformed": sum(1 for _, c in call_rows if c is None),
            "unjoined_in_sampled": all_in,
        }
    pins = set().union(*pins_by_site.values()) if pins_by_site else set()
    exp = sorted(set(expected_sites))
    dc: Counter = Counter()
    # r1 S1: the sites that SHOULD record come from the GO (never from the deployed km.toml under measurement)
    dc["go_records_no_site"] = int(not exp)  # R-143-11: record at every site of meaningful value
    dc["sites_differ_from_go"] = int(sorted(set(deployed_sites)) != exp)
    # r3 U5: a GO list with no ingest site that can record cannot exercise the recorder in an ingest bracket
    dc["go_no_recordable_ingest_site"] = int(
        bool(exp) and not (set(exp) & (set(D3_INGEST_SITES) - set(REFUSED_SITES)))
    )
    # r3 N4: the vocabulary's languages are the GO's; the deployed list differing is read here too
    dc["languages_differ_from_go"] = int(
        deployed_languages is not None and sorted(set(deployed_languages)) != sorted(set(languages))
    )
    share: dict[str, dict[str, float]] = {}
    d3_unexercised: list[str] = []
    for s in exp:
        tot = sum(by_site[s].values())
        cs = calls.get(s)
        if cs is not None:
            # r8 the form's three lines: (1) HOOK SIDE == CALL SIDE (sampled); (2) ROW SIDE == enqueued; (3) CALL SIDE
            # (sampled) == 0 with nothing on the other two sides reads NOT EXERCISED (a PASS-class item), whatever
            # CALL SIDE (all) reads. A failed (1) or (2) at CALL SIDE (sampled) 0 carries its INVESTIGATE, no token.
            dc["site_calls_differ_from_hook"] += int(cs["hook_side"] != cs["call_side_sampled"])
            dc["site_rows_differ_from_enqueued"] += int(cs["row_side"] != cs["enqueued"])
            # r8 m3 (D-677): FAIL CLOSED on call rows the tool cannot classify: a non-integer ref.calls, or (below
            # share 1.0) a row whose document joins no km.documents row; then no NOT EXERCISED token
            unclassified = cs["call_rows_calls_malformed"] + (
                0 if cs["unjoined_in_sampled"] else cs["call_rows_unjoined"]
            )
            dc["site_call_rows_unclassified"] += int(unclassified > 0)
            if (
                cs["call_side_sampled"] == 0
                and cs["hook_side"] == 0
                and cs["row_side"] == 0
                and cs["call_rows_unjoined"] == 0
                and cs["call_rows_calls_malformed"] == 0
            ):
                dc["site_not_exercised"] += 1
                d3_unexercised.append(s)
        # r2 T6 (a): only an ingest site owes a row; r8: disambig only when its CALL SIDE (sampled) is > 0
        owes_row = s in D3_INGEST_SITES and (cs is None or cs["call_side_sampled"] > 0)
        if by_site[s]["recorded"] == 0 and owes_row:
            dc["site_recorded_zero"] += 1
        dc["open_at_t0"] += sum(by_site[s][o] for o in D3_OPEN)
        dc["failure_outcomes"] += sum(by_site[s][o] for o in D3_FAILURE_OUTCOMES)
        st = by_site[s]["dropped_stale"] / tot if tot else 0.0
        th = by_site[s]["dropped_thinned"] / tot if tot else 0.0
        share[s] = {"dropped_stale": round(st, 4), "dropped_thinned": round(th, 4)}
        dc["dropped_stale_over_defect_share"] += int(st > D3_DROP_STALE_DEFECT)
        dc["dropped_stale_over_investigate_share"] += int(
            D3_DROP_STALE_INVESTIGATE < st <= D3_DROP_STALE_DEFECT
        )
        dc["dropped_thinned_over_half"] += int(th > D3_DROP_THINNED_INVESTIGATE)
    dc["unknown_outcome_rows"] = sum(
        n for c in by_site.values() for o, n in c.items() if o not in D3_OUTCOMES
    )
    dc["pin_disabled_rows"] = sum(c["pin_disabled"] for c in by_site.values())
    dc["recorded_without_pin"] = recorded_no_pin
    dc["more_than_one_pin"] = int(len(pins) > 1)  # more than one MODEL (EVAL.34)
    dc["pin_not_go"] = int(bool(pins) and pins != {str(decide_pin_canon(expect_pin)[0])})
    dc["answer_not_in_vocabulary"] = answer_bad
    dc["refused_site_rows"] = sum(sum(by_site.get(s, Counter()).values()) for s in REFUSED_SITES)
    dc["rows_on_unrecorded_site"] = sum(
        sum(c.values()) for s, c in by_site.items() if s not in exp and s not in REFUSED_SITES
    )
    dc["enqueue_failed"] = sum(v for k, v in counters.items() if k.endswith(".enqueue_failed"))
    dc["table_absent"] = int(not present)
    out["D3"] = arm(
        {
            "go_records_no_site": (dc["go_records_no_site"], DEFECT),
            "go_no_recordable_ingest_site": (dc["go_no_recordable_ingest_site"], NO_READING),
            "languages_differ_from_go": (dc["languages_differ_from_go"], DEFECT),
            "sites_differ_from_go": (dc["sites_differ_from_go"], DEFECT),
            "site_recorded_zero": (dc["site_recorded_zero"], DEFECT),
            "pin_disabled_rows": (dc["pin_disabled_rows"], DEFECT),
            "recorded_without_pin": (dc["recorded_without_pin"], DEFECT),
            "more_than_one_pin": (dc["more_than_one_pin"], DEFECT),
            "pin_not_go": (dc["pin_not_go"], DEFECT),
            "answer_not_in_vocabulary": (dc["answer_not_in_vocabulary"], DEFECT),
            "refused_site_rows": (dc["refused_site_rows"], DEFECT),
            "dropped_stale_over_defect_share": (dc["dropped_stale_over_defect_share"], DEFECT),
            "dropped_stale_over_investigate_share": (
                dc["dropped_stale_over_investigate_share"],
                INVESTIGATE,
            ),
            "dropped_thinned_over_half": (dc["dropped_thinned_over_half"], INVESTIGATE),
            "unknown_outcome_rows": (dc["unknown_outcome_rows"], INVESTIGATE),
            "rows_on_unrecorded_site": (dc["rows_on_unrecorded_site"], INVESTIGATE),
            "open_at_t0": (dc["open_at_t0"], INVESTIGATE),
            "failure_outcomes": (dc["failure_outcomes"], INVESTIGATE),
            "enqueue_failed": (dc["enqueue_failed"], INVESTIGATE),
            "site_calls_differ_from_hook": (dc["site_calls_differ_from_hook"], INVESTIGATE),
            "site_rows_differ_from_enqueued": (dc["site_rows_differ_from_enqueued"], INVESTIGATE),
            "site_call_rows_unclassified": (dc["site_call_rows_unclassified"], INVESTIGATE),
            "site_not_exercised": (dc["site_not_exercised"], PASS),
            "table_absent": (dc["table_absent"], NO_READING),
        },
        "the GO's recording sites = the deployed ones, non-empty; per GO site >= 1 recorded row (disambig only when"
        " its CALL SIDE (sampled) is > 0, else NOT EXERCISED); every recorded row carries the GO's model digest"
        " (a legacy full-pin digest read as its model; the engine build is report-only, EVAL.34);"
        " answers in the closed vocabulary; no pin_disabled row; D4 refused; drop shares"
        f" under {D3_DROP_STALE_INVESTIGATE} (stale) / {D3_DROP_THINNED_INVESTIGATE} (thinned); disambig's hook"
        " side = its in-sample call side and its rows = its enqueued count",
        n=len(exp),
        min_n=0,
        go_sites=exp,
        deployed_sites=sorted(set(deployed_sites)),
        drop_shares=share,
        rows_by_site_outcome={k: dict(sorted(v.items())) for k, v in sorted(by_site.items())},
        pin_digests=sorted(pins),
        engine_builds=dict(sorted(builds.items())),
        hook_counters=dict(sorted(counters.items())),
        # r8 B1: the NOT EXERCISED form's sides and reports (card R-D3; the readings.json keys 11.B B1 names)
        d3_call_side_sampled={s: v["call_side_sampled"] for s, v in calls.items()},
        d3_call_side_all={s: v["call_side_all"] for s, v in calls.items()},
        d3_sampled_out={s: v["sampled_out"] for s, v in calls.items()},
        d3_not_exercised=d3_unexercised,
        d3_sides=calls,
        d3_sample={
            "seed": d3_seed,
            "shares": None if d3_shares is None else dict(sorted(d3_shares.items())),
        },
    )

    # --- FA-W (R-FARSI) -------------------------------------------------------------------------------
    faw = int(
        conn.execute(
            text(
                "SELECT count(*) FROM km.strata_gates WHERE language = 'fa' AND updated_at >= CAST(:s AS timestamptz)"
            ),
            {"s": since_ts},
        ).scalar_one()
    )
    out["FA-W"] = arm(
        {"fa_strata_gate_writes": (faw, DEFECT)},
        "the fa write hold (STORE-P section 6): any fa strata_gates row written in the bracket is a DEFECT",
        n=1,
        min_n=1,
        fa_strata_gate_writes=faw,
    )

    # --- PASS3 (R-EXTRACT report, R-143-43) ------------------------------------------------------------
    # Per live document of the read population, on the document's LATEST run: three shares of what valid pass 3 added
    # (card R-EXTRACT REPORT, r7.1 m4 limits): claims_new (the Tier-1.5 key; keyed on the model's WORDING and counted
    # before resolve, so biased UPWARD by re-carved text), spans_new (new text touched) and the stored first-sighting
    # share (km.claim_sightings: stored assertions first sighted in valid pass 3). Report-only; the 0.10 / 0.25 bands
    # are a CONVENTION, unruled. r7.1 n5: each report arm reads under its own savepoint, so its failure never aborts
    # the gating read.
    live_ids = [d for d in ids if pop[d]["status"] in LIVE]

    def _report_arm(name: str, fn: Any) -> None:
        try:
            with conn.begin_nested():
                out[name] = fn()
        except Exception as exc:  # noqa: BLE001 — a report arm never aborts the gating read
            out[name] = arm(
                {"read_failed": (1, NO_READING)},
                f"report-only arm {name}: its read raised {type(exc).__name__}",
                n=0,
                min_n=1,
            )

    def _pass3() -> dict[str, Any]:
        c = dict.fromkeys(("docs", "ge10", "ge25", "num", "den", "snum", "sden", "lt3", "multi"), 0)
        if live_ids:
            for r in conn.execute(
                text(
                    "WITH runs AS (SELECT doc_id, run_id, max(created_at) AS t FROM km.extraction_passes"
                    "              WHERE doc_id = ANY(CAST(:ids AS uuid[])) GROUP BY doc_id, run_id),"
                    " latest AS (SELECT DISTINCT ON (doc_id) doc_id, run_id FROM runs ORDER BY doc_id, t DESC),"
                    " nruns AS (SELECT doc_id, count(*) AS n FROM runs GROUP BY doc_id)"
                    " SELECT p.doc_id, max(n.n) AS nruns,"
                    "  max(p.valid_pass_no) AS vmax,"
                    "  coalesce(sum(p.claims_new) FILTER (WHERE p.valid_pass_no = 3), 0) AS p3,"
                    "  coalesce(sum(p.claims_new) FILTER (WHERE p.valid_pass_no IS NOT NULL), 0) AS total,"
                    "  coalesce(sum(p.spans_new) FILTER (WHERE p.valid_pass_no = 3), 0) AS s3,"
                    "  coalesce(sum(p.spans_new) FILTER (WHERE p.valid_pass_no IS NOT NULL), 0) AS stotal"
                    " FROM km.extraction_passes p JOIN latest l ON l.doc_id = p.doc_id AND l.run_id = p.run_id"
                    " JOIN nruns n ON n.doc_id = p.doc_id GROUP BY p.doc_id"
                ),
                {"ids": live_ids},
            ).mappings():
                c["multi"] += int(int(r["nruns"]) > 1)
                if (r["vmax"] or 0) < 3:
                    c["lt3"] += 1
                    continue
                num, den = int(r["p3"]), int(r["total"])
                c["snum"] += int(r["s3"])
                c["sden"] += int(r["stotal"])
                if den <= 0:
                    continue
                c["docs"] += 1
                c["num"] += num
                c["den"] += den
                c["ge10"] += int(num / den >= 0.10)
                c["ge25"] += int(num / den >= 0.25)
        first = conn.execute(
            text(
                "WITH runs AS (SELECT doc_id, run_id, max(created_at) AS t FROM km.extraction_passes"
                "              WHERE doc_id = ANY(CAST(:ids AS uuid[])) GROUP BY doc_id, run_id),"
                " latest AS (SELECT DISTINCT ON (doc_id) doc_id, run_id FROM runs ORDER BY doc_id, t DESC),"
                " firsts AS (SELECT s.assertion_key, min(p.valid_pass_no) AS v FROM km.claim_sightings s"
                "            JOIN latest l ON l.run_id = s.run_id AND l.doc_id = s.doc_id"
                "            JOIN km.extraction_passes p ON p.run_id = s.run_id AND p.doc_id = s.doc_id"
                "                 AND p.valid_pass_no = s.pass_no"
                "            GROUP BY s.run_id, s.assertion_key)"
                " SELECT count(*) FILTER (WHERE v = 3), count(*) FROM firsts"
            ),
            {"ids": live_ids or []},
        ).one()
        return arm(
            {
                "documents_read": (c["docs"], PASS),
                "documents_without_valid_pass3": (c["lt3"], PASS),
                "documents_with_more_than_one_run": (c["multi"], PASS),
                "pass3_share_ge_0.10": (c["ge10"], INVESTIGATE),
                "pass3_share_ge_0.25": (c["ge25"], INVESTIGATE),
            },
            "report-only (R-143-43): on each live document's latest run, the share of new facts (claims_new;"
            " biased upward: wording-keyed, pre-resolve) first produced by valid pass 3, beside spans_new and"
            " the stored first-sighting share; the 0.10 / 0.25 bands are a convention (unruled) and"
            " INVESTIGATE is what a class WOULD read if gated: it never gates",
            n=c["docs"],
            min_n=1,
            pooled_pass3_new=c["num"],
            pooled_new=c["den"],
            pooled_share=(c["num"] / c["den"]) if c["den"] else None,
            pooled_spans_share=(c["snum"] / c["sden"]) if c["sden"] else None,
            stored_first_sighting_pass3=int(first[0]),
            stored_assertions=int(first[1]),
            stored_first_sighting_share=(int(first[0]) / int(first[1])) if int(first[1]) else None,
        )

    _report_arm("PASS3", _pass3)

    # --- FA-ENT (R-FARSI report, R-143-41: OI-982 cause A, the deployed-prompt side) ----------------------------
    # r7.1 m5: an UPPER BOUND on cause A — every support-v2 entity drop, of any cause, in ANY chunk of a live fa
    # document (documents.meta.extract_grounding), over the document's raw_claims; split by whether the document carries
    # a table chunk. Beside it the EXACT table-chunk count where the claim capture is on: the latest run's capture file
    # (documents.meta.extract_capture.path, read only under --derived-dir) holds every dropped claim with its chunk's
    # kind and its support_v2 reason. fa documents without a v2 record are counted, never dropped silently.
    def _fa_ent() -> dict[str, Any]:
        agg: dict[str, list[int]] = {"fa": [0, 0, 0], "fa_table": [0, 0, 0]}
        no_record = cap_docs = cap_unread = cap_table_entity = 0
        rows = (
            conn.execute(
                text(
                    "SELECT d.doc_id, d.meta -> 'extract_grounding' ->> 'rule' AS rule,"
                    " d.meta -> 'extract_capture' ->> 'path' AS cpath,"
                    " EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id AND c.kind = 'table') AS has_table,"
                    f" {_jint('d.meta', 'raw_claims')} AS raw, {_jint('d.meta', 'entity')} AS ent"
                    " FROM km.documents d WHERE d.doc_id = ANY(CAST(:ids AS uuid[])) AND d.language = 'fa'"
                ),
                {"ids": live_ids},
            ).mappings()
            if live_ids
            else []
        )
        outside = 0  # OI-1072: capture paths outside the read's derived tree, never statted (in fa_capture_files_unread)
        for r in rows:
            if r["rule"] != "doc_grounding.v2":
                no_record += 1
                continue
            raw, ent = int(r["raw"] or 0), int(r["ent"] or 0)
            for k in ("fa", "fa_table") if r["has_table"] else ("fa",):
                agg[k][0] += 1
                agg[k][1] += ent
                agg[k][2] += raw
            if not r["cpath"]:
                continue
            cap_docs += 1
            try:
                # OI-1072: containment BEFORE any filesystem call (contained_capture); outside -> unread, unstatted
                cp = contained_capture(str(r["cpath"]), Path(derived_dir))
                if cp is None:
                    outside += 1
                    raise ValueError("capture outside the read's derived tree")
                kinds: dict[str, str] = {}
                from km.common.jsonl import iter_jsonl  # OI-740: the one JSONL reader

                for rec in iter_jsonl(cp):
                    if not isinstance(rec, dict):
                        continue
                    if rec.get("type") == "chunk":
                        kinds[str(rec.get("chunk_id"))] = str(rec.get("kind"))
                    elif rec.get("type") == "claim":
                        sv = rec.get("support_v2") or {}
                        owner = str(sv.get("v2_owner_chunk_id") or rec.get("chunk_id"))
                        if (
                            sv.get("v2_outcome") == "grounding_failure"
                            and sv.get("reason") == "entity"
                            and kinds.get(owner, kinds.get(str(rec.get("chunk_id")))) == "table"
                        ):
                            cap_table_entity += 1
            except (OSError, ValueError, TypeError):
                cap_unread += 1
        return arm(
            {
                "fa_documents_read": (agg["fa"][0], PASS),
                "fa_table_documents_read": (agg["fa_table"][0], PASS),
                "fa_documents_without_v2_record": (no_record, PASS),
                "fa_capture_files_unread": (cap_unread, NO_READING),
            },
            "report-only (R-143-41): an UPPER BOUND on OI-982 cause A — all support-v2 entity drops in live fa"
            " documents (all, and those with a table chunk) over raw_claims, deployed prompt; beside it the"
            " EXACT table-chunk entity-drop count from the claim capture where it is on",
            n=agg["fa"][0],
            min_n=1,
            capture_documents=cap_docs,
            capture_table_chunk_entity_drops=cap_table_entity,
            capture_files_outside_derived=outside,
            **{
                f"{k}_{f}": v
                for k, (nd, ent, raw) in agg.items()
                for f, v in (
                    ("entity_drops", ent),
                    ("raw_claims", raw),
                    ("share", (ent / raw) if raw else None),
                )
            },
        )

    _report_arm("FA-ENT", _fa_ent)

    # --- DEG (R-ANY findings) -------------------------------------------------------------------------
    deg: dict[str, int] = {}
    for r in conn.execute(
        text(
            "SELECT class, severity, count(*) AS n FROM km.degradations WHERE ts >= CAST(:s AS timestamptz)"
            + deg_kx
            + " GROUP BY 1, 2"
        ),
        {"s": since_ts, **kx},
    ).mappings():
        deg[f"{r['class']}|{r['severity']}"] = int(r["n"])
    event_size: dict[str, dict[str, Any]] = {}
    pop_ids = sorted(pop)

    def _int_sql(src: str, field: str) -> str:
        """An integer value of a jsonb number, else NULL (non-integer numbers are counted as malformed)."""
        return (
            f"CASE WHEN jsonb_typeof({src} -> {field}) = 'number' AND ({src} ->> {field})::numeric % 1 = 0"
            f" THEN ({src} ->> {field})::numeric END"
        )

    def _bad_sql(src: str, field: str, lists: bool) -> str:
        """A present value that is not a non-negative int4-range integer (or a list, for a numerator)."""
        ok_list = f"jsonb_typeof({src} -> {field}) = 'array' OR " if lists else ""
        return (
            f"({src} ? {field} AND NOT ({ok_list}(jsonb_typeof({src} -> {field}) = 'number'"
            f" AND ({src} ->> {field})::numeric % 1 = 0 AND ({src} ->> {field})::numeric >= 0"
            f" AND ({src} ->> {field})::numeric < 2147483648)))"
        )

    for key, bases in sorted(ROUTINE_DEG_SIZE.items()):
        cls, sev = key.split("|")
        got: dict[str, Any] = {}
        if "counters" in bases and pop_ids:
            num_k, den_k, _line = bases["counters"]
            row = conn.execute(
                text(
                    "SELECT count(*) FILTER (WHERE meta ? :b),"
                    f" coalesce(sum({_int_sql('meta', ':a')}) FILTER (WHERE meta ? :b), 0),"
                    f" coalesce(sum({_int_sql('meta', ':b')}), 0),"
                    f" count(*) FILTER (WHERE {_bad_sql('meta', ':a', False)} OR {_bad_sql('meta', ':b', False)}"
                    "                  OR (meta ? :a AND NOT meta ? :b))"
                    " FROM km.documents WHERE doc_id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"a": num_k, "b": den_k, "ids": pop_ids},
            ).one()
            if int(row[0]) or int(row[3]):
                got["counters"] = {
                    "documents": int(row[0]),
                    "num": int(row[1]),
                    "den": int(row[2]),
                    "malformed": int(row[3]),
                }
        num_k, den_k, _line = bases["ledger"]
        row = conn.execute(
            text(
                "SELECT count(*),"
                " coalesce(sum(CASE WHEN jsonb_typeof(detail -> :a) = 'array' THEN jsonb_array_length(detail -> :a)"
                f"                  ELSE {_int_sql('detail', ':a')} END), 0),"
                f" coalesce(sum({_int_sql('detail', ':b')}), 0),"
                f" count(*) FILTER (WHERE NOT detail ? :a OR NOT detail ? :b OR {_bad_sql('detail', ':a', True)}"
                f"                  OR {_bad_sql('detail', ':b', False)})"
                " FROM km.degradations WHERE ts >= CAST(:s AS timestamptz) AND class = :c AND severity = :v"
                + deg_kx
            ),
            {"a": num_k, "b": den_k, "s": since_ts, "c": cls, "v": sev, **kx},
        ).one()
        if int(row[0]):
            got["ledger"] = {
                "rows": int(row[0]),
                "num": int(row[1]),
                "den": int(row[2]),
                "malformed": int(row[3]),
            }
        event_size[key] = got
    for r in conn.execute(  # r4 N6: the subject documents of every routine row, for evidence per document
        text(
            "SELECT DISTINCT d.class || '|' || d.severity, doc.sha256 FROM km.degradations d"
            " JOIN km.documents doc ON doc.doc_id::text = d.subject_id"
            " WHERE d.ts >= CAST(:s AS timestamptz) AND d.subject_type = 'document' AND d.class = ANY(:c)"
            + deg_kx
        ),
        {
            "s": since_ts,
            "c": sorted({k.split("|")[0] for k in (*ROUTINE_DEG_RATE, *ROUTINE_DEG_SLOT)}),
            **kx,
        },
    ):
        keys[f"DEG.{r[0]}"].append(str(r[1]))
    # r8 B2: the REASON RULE of a slot class, read as the product writes the row (detail.reasons {reason: pages})
    reason_check: dict[str, dict[str, int]] = {}
    for key, vocab in sorted(ROUTINE_DEG_REASON_RULE.items()):
        cls, sev = key.split("|")
        row = conn.execute(
            text(
                "SELECT count(*), count(*) FILTER (WHERE jsonb_typeof(detail -> 'reasons') IS DISTINCT FROM 'object'"
                " OR detail -> 'reasons' = '{}'::jsonb"
                " OR EXISTS (SELECT 1 FROM jsonb_object_keys(CASE WHEN jsonb_typeof(detail -> 'reasons') = 'object'"
                "            THEN detail -> 'reasons' ELSE '{}'::jsonb END) AS k(name)"
                "            WHERE k.name <> ALL(CAST(:voc AS text[]))))"
                " FROM km.degradations WHERE ts >= CAST(:s AS timestamptz) AND class = :c AND severity = :v"
                + deg_kx
            ),
            {"s": since_ts, "c": cls, "v": sev, "voc": list(vocab), **kx},
        ).one()
        reason_check[key] = {"rows": int(row[0]), "nonconforming": int(row[1])}
    out["DEG"] = {
        "reading": INVESTIGATE if deg else PASS,
        "by_class_severity": dict(sorted(deg.items())),
        "event_size": event_size,
        "reason_check": reason_check,
        "rule": "each class x severity seen becomes one R-ANY finding (severity set by the controller)",
    }
    if venue == EFINAL:
        # r9 (C m7): the like-for-like denominators, read as the rates file's own formula reads them (DISTINCT
        # documents with a done job of the stage), over the bracket and without the kit's two documents
        out["DEG"]["stage_documents"] = {
            key: int(
                conn.execute(
                    text(
                        "SELECT count(DISTINCT doc_id) FROM km.jobs WHERE stage = :st AND status = 'done'"
                        " AND doc_id IS NOT NULL AND finished_at >= CAST(:s AS timestamptz)"
                        " AND doc_id::text <> ALL(CAST(:kx_docs AS text[]))"
                    ),
                    {"st": stage, "s": since_ts, "kx_docs": kx["kx_docs"]},
                ).scalar_one()
            )
            for key, stage in sorted(ROUTINE_DEG_SLOT_STAGE.items())
        }

    # --- KIT (r8 B5, R-DRAIN's own line; D-672 (d)) ---------------------------------------------------
    if kit_shas is not None:
        k_cls: Counter = Counter()
        off_by: Counter = Counter()
        found = {str(v["sha256"]): d for d, v in kit_docs.items()}
        held = {
            str(r[0])
            for r in conn.execute(
                text("SELECT doc_id FROM km.job_holds WHERE doc_id = ANY(CAST(:d AS uuid[]))"),
                {"d": sorted(kit_docs)},
            )
        }
        audited = {
            str(r[0])
            for r in conn.execute(
                text(
                    "SELECT ref ->> 'doc_id' FROM km.audit_log WHERE id > :a AND action = 'quarantine'"
                    " AND ref ->> 'code' = 'ENCODING' AND jsonb_typeof(ref -> 'pages') IS DISTINCT FROM 'array'"
                    " AND ref ->> 'doc_id' = ANY(:d)"
                ),
                {"a": since_audit_id, "d": sorted(kit_docs)},
            )
        }
        kjobs: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
        for r in conn.execute(
            text(
                "SELECT doc_id, stage, status, coalesce(reason_code, '') FROM km.jobs"
                " WHERE doc_id = ANY(CAST(:d AS uuid[]))"
            ),
            {"d": sorted(kit_docs)},
        ):
            kjobs[str(r[0])].append((str(r[1]), str(r[2]), str(r[3])))
        terminal = 0
        for s in kit:
            d = found.get(s)
            why: list[str] = []
            if d is None:
                why.append("absent")
            else:
                v = kit_docs[d]
                if v["status"] != "quarantined" or v["quarantine_code"] != "ENCODING":
                    why.append("not_quarantined_encoding")
                # a job after parse, a failed / open job, or a parse not ENCODING
                # n2 (D-677): compared as the kit's own S list, so a duplicate job row is off path too
                if sorted(kjobs[d]) != [("identify", "done", ""), ("parse", "done", "ENCODING")]:
                    why.append("jobs_off_path")
                if d not in audited:
                    why.append("no_doc_scope_quarantine_audit")
                if d in held:
                    why.append("held")
            if why:
                k_cls["kit_document_off_path"] += 1
                keys["KIT.kit_document_off_path"].append(s)
                off_by.update(why)
            else:
                terminal += 1
        out["KIT"] = arm(
            {"kit_document_off_path": (k_cls["kit_document_off_path"], INVESTIGATE)},
            "R-DRAIN (r8): the marker kit's two documents, set apart from every bracket-wide arm by sha256: each"
            " QUARANTINED ENCODING at parse with its doc-scope quarantine audit, no job after parse, no hold",
            n=len(found),
            min_n=0,
            kit_documents_expected=len(kit),
            kit_documents_found=len(found),
            quarantined_encoding_on_path=terminal,
            off_path_by_reason=dict(sorted(off_by.items())),
        )
    return out, {k: sorted(set(v)) for k, v in sorted(keys.items()) if v}


# ------------------------------------------------------------------------------------------------- R-LEV
#: Code constants the GO states beside the km.toml levers (both default OFF; a flip is a code change, REV.01).
CODE_LEVERS: dict[str, tuple[str, str]] = {
    "code.R5D_ENABLED": ("km.ingest.langdetect", "R5D_ENABLED"),
    "code.SHAPE_HEURISTIC_ENABLED": ("km.ingest.mojibake", "SHAPE_HEURISTIC_ENABLED"),
}
_ABSENT = "<absent>"


def lever_values(effective: Mapping[str, Any], keys: Sequence[str]) -> dict[str, Any]:
    """The value of each dotted key in the EFFECTIVE config, and of each ``code.*`` constant of the tree on the
    import path; ``<absent>`` when missing."""
    import importlib

    from km.common.config import cfg_value

    out: dict[str, Any] = {}
    for k in keys:
        if k in CODE_LEVERS:
            mod, name = CODE_LEVERS[k]
            out[k] = getattr(importlib.import_module(mod), name, _ABSENT)
        else:
            out[k] = cfg_value(dict(effective), k, _ABSENT)
    return out


def _same(a: Any, b: Any) -> bool:
    """Strict equality: 1 is not True and 0 is not False (review NIT 25)."""
    return type(a) is type(b) and a == b


def lev(values: Mapping[str, Any], expected: Mapping[str, Any]) -> dict[str, Any]:
    """R-LEV: every lever the GO lists equals its stated value (any difference, or an absent key, is a DEFECT)."""
    missing = sorted(set(REQUIRED_LEVERS) - set(expected))
    if missing:
        raise Refused(f"REFUSED: the lever list lacks required keys {missing}")
    diff = sorted(k for k in expected if not _same(values.get(k, _ABSENT), expected[k]))
    return {
        "reading": DEFECT if diff else PASS,
        "levers": len(expected),
        "differ": diff,
        "values": {k: values.get(k, _ABSENT) for k in sorted(expected)},
    }


def tree_head() -> str:
    """The git HEAD of the tree ``km`` is imported from (DEP.07: R-LEV compares it with the DEP.09 marker sha)."""
    import km

    root = Path(km.__file__).resolve().parents[2]
    try:
        return subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return _ABSENT


# ------------------------------------------------------------------------------------------------- R-SECF
#: score_f_w8 verdict -> the card's reading (card section 4).
SCORER_MAP = {
    "OK": PASS,
    "WARN-legit": PASS,
    "FAIL-legit": PASS,
    "REPORT": PASS,
    "FAIL": DEFECT,
    "INVESTIGATE": INVESTIGATE,
    "VACUOUS": NO_READING,
    "UNKNOWN": NO_READING,
    "FAIL-on-instrument": NO_READING,
}

#: r7 (P3 F7, D-638; r7.1 fold of REVIEW-card7-fable m2): the SUBSET form of R-SECF. A pre-declared subset of the pinned
#: sample (C3-2) can never meet the registry's sample-POPULATION literals (P1's N, L0's / ZH-L0's floors). With
#: ``--subset`` (pinned, a PROPER subset of the pinned sample, bound to the leg's readings.json) and ONLY then:
#:   P1   its LONE n_short_of_preregistered arm reads PASS when the scorer's own identity holds at the subset's N (N =
#:        readings.population.sample_rows + readings.EML.attachments_expected: derived, never typed);
#:   L0   a floor arm reads NO_READING (``subset_min_n:L0``) only when the subset's own German population is below the
#:        floor AND every German document the store holds is still labelled de (observed == present); a lost label
#:        keeps its DEFECT;
#:   ZH-L0  the chunk-floor arm reads NO_READING only when the subset holds NONE of its expected document(s)
#:        (population 0); with the document present the floor is that document's and applies;
#:   VACUOUS gate rows (no population on the subset: T5, L3, ...) read as ``subset_vacuous:<row>`` NO_READING items;
#:   L5   (a report row) is listed, not seeded, only when the subset holds NONE of its ten pre-registered documents.
#: V2 is never relieved (its one arm is byte_mismatch, INV.01). Without ``--subset`` none of this runs.
SUBSET_N_ARM = ("P1", "n_short_of_preregistered")
L0_FLOOR_ARMS = frozenset({"de_docs_below", "de_chunks_below"})
ZH_FLOOR_ARMS = frozenset({"zh_chunks_below"})
OTHER_LANG_ROWS = Path(__file__).resolve().parents[2] / "eval" / "other-lang" / "manifest-rows.json"
#: r7 (P3 F8; r7.1 m3): the CLONE-LEG form. A clone pair runs no km timers and no systemd units. With ``--clone-leg`` and
#: ONLY then: I3 UNKNOWN because no canary row is in the window (status UNKNOWN, n_total 0, no error), I9 UNKNOWN because
#: no host_probe.run row exists (status UNKNOWN, no error) and no engine-down event, and HV whose ONLY dirty entry is
#: units.drift observed WARN (the status a unit-less clone gives), become ``clone_gap:<row>`` NO_READING items. Anything
#: that fired, raised or read another status keeps its reading. (S2 / L5 are NOT clone gaps: r7.1 M1.)
CLONE_GAP_STATUS: dict[str, str] = {"units.drift": "WARN"}
#: r7.1 (REVIEW-card7-fable M1 (i)/(ii)): report rows that read UNKNOWN AT EVERY VENUE by a ruling or for want of a
#: standing writer. Valid at the leg AND the e-Smoke: such a row, when UNKNOWN for its missing files, is seeded as a
#: MINOR / filed_lesser finding with this evidence key (the ROUTINE-DEG pattern), never an open finding.
RULED_UNKNOWN_REPORT: dict[str, str] = {
    "PF5": "R-142-124: no producer by ruling (drain-reads.sh 128-130, drain-reads-clone.sh 169-171)",
    "PF6": "R-142-124: no producer by ruling (drain-reads.sh 128-130, drain-reads-clone.sh 169-171)",
    "PF2": "no standing writer: the per-engine prefix-cache probe was the session-120 serve runline's inline step"
    " (eval/reports/session-120/w9d/runlines/02-serve.sh:105-140), in no STORE-P kit; card 2.4 R-SECF",
}


def registry_rows(path: Path, expect_sha256: str | None = None) -> dict[str, str]:
    """``{row id: class}`` of a score_f_w8 registry toml; with ``expect_sha256``, refuses a file that is not the pin
    or whose ids / classes differ from REGISTRY_ROWS."""
    raw = path.read_bytes() if expect_sha256 is None else _pinned(path, expect_sha256, "registry")
    reg = tomllib.loads(raw.decode("utf-8"))
    rows = {str(r["id"]): str(r.get("class", "")) for r in reg.get("row", [])}
    if expect_sha256 is not None and rows != REGISTRY_ROWS:
        raise Refused("REFUSED: the registry's row ids / classes are not the card's 63 (section 4)")
    return rows


def _fired(row: Mapping[str, Any]) -> set[str]:
    m = row.get("measured")
    af = m.get("arms_fired") if isinstance(m, Mapping) else None
    return {str(k) for k, v in af.items() if v} if isinstance(af, Mapping) else set()


def _subset_relief(rid: str, row: Mapping[str, Any], subset: Mapping[str, Any]) -> str | None:
    """r7 F7 / r7.1 m2: the reading a subset leg gives this FAIL gate row, or None (the row keeps its reading)."""
    fired = _fired(row)
    m = row.get("measured") or {}
    if not isinstance(m, Mapping) or not fired:
        return None
    if rid == SUBSET_N_ARM[0] and fired == {SUBSET_N_ARM[1]}:
        ok = (
            m.get("population") == subset["n_expected"]
            and not m.get("identity_broken_stages")
            and not m.get("unexplained")
            and not m.get("queued_or_running")
            and not m.get("multi_status_docs")
        )
        return PASS if ok else None
    if rid == "L0" and fired <= L0_FLOOR_ARMS:
        try:
            present = int(m["manifest_german_rows"]) - len(
                m["manifest_german_rows_missing_from_km"]
            )
            observed = int(m["german_documents_observed"])
            floor = int(m["german_document_floor"])
        except (KeyError, TypeError, ValueError):
            return None
        per_doc = m.get("de_marker_free_per_document") or {}
        lost_chunks = any(int((v or {}).get("marker_free") or 0) == 0 for v in per_doc.values())
        if present < floor and observed == present and not lost_chunks:
            return NO_READING
        return None
    if rid == "ZH-L0" and fired <= ZH_FLOOR_ARMS:
        return NO_READING if m.get("population") == 0 and m.get("documents_present") == 0 else None
    return None


def _clone_gap(rid: str, row: Mapping[str, Any]) -> bool:
    """r7 F8 / r7.1 m3: a row that cannot read on a clone pair because its only producer is absent there."""
    v, fired, m = str(row.get("verdict")), _fired(row), row.get("measured") or {}
    if not isinstance(m, Mapping):
        return False
    if rid == "I3" and v == "UNKNOWN" and not fired:
        inner = m.get("measured") or {}
        return (
            m.get("status") == "UNKNOWN"
            and not m.get("error")
            and not (isinstance(inner, Mapping) and inner.get("error"))
            and isinstance(inner, Mapping)
            and inner.get("n_total") == 0
            and "no canary result" in str(m.get("detail") or "")
        )
    if rid == "I9" and v == "UNKNOWN" and not fired:
        hp = m.get("host.probe") or {}
        return (
            isinstance(hp, Mapping)
            and hp.get("status") == "UNKNOWN"
            and not (hp.get("measured") or {}).get("error")
            and "no host_probe.run row" in str(hp.get("detail") or "")
            and not m.get("dispatch_engine_down_events")
        )
    if rid == "HV" and v == "FAIL" and fired == {"status_not_preregistered"}:
        bad = (m.get("arms_fired") or {}).get("status_not_preregistered") or []
        return bool(bad) and all(
            isinstance(b, Mapping)
            and CLONE_GAP_STATUS.get(str(b.get("check_id"))) == b.get("observed")
            for b in bad
        )
    return False


#: r7.2 (REVIEW-card7-r2-fable R2-M1): L5's ten documents are read BY SHA with no venue population, so a document the
#: venue never held reads C1 FAIL "not in km.documents" by construction (the pinned e-Smoke sample holds 1 of the ten;
#: so does P3-1's drain set). Where the venue's pinned population holds fewer than all ten, L5 is LISTED with held / 10
#: and seeds a finding ONLY for a failing line of a HELD document (its per-document section); the corpus-level lines
#: (C2, C3, E7: about the SET) are by construction there. With all ten held, L5 reads as before.
#: r7.3 R3-m3: only C3 (a supported AND an unsupported document held) is about the SET's composition; C2 reads the
#: manifest and E7 the store at any population, so they stay findings.
L5_CORPUS_EXPECTATIONS = frozenset({"C3"})
L5_CORPUS_FINDINGS = frozenset({"C2", "E7"})
#: OI-1088 (1) (REVIEW-EFINAL-SHEET-fable m8; the e-Final was the first venue to hold es and ar): card r9 C3-8 (a) seeds a
#: finding for "a failing line of a HELD document's own section" with no exception, while this tool left out every line
#: the scorer flags ``pre_registered_expected``. The tool's direction stands, by owner R-109-11 (es E2 = expected site
#: chrome, ar E4 = expected bilingual headings; the scorer's PD-4 ``l5_decide`` reads the row OK on that pair alone), and
#: is now narrowed and made visible: a held document's flagged line is left out ONLY when its (document language,
#: expectation) pair is one of these, the keys of the scorer's ``L5_EXPECTED_FAILURES`` (lockstep test); a flag on any
#: other pair is a held failure (fail-closed: a flag the tool cannot trace to the ruling is never trusted). Each line
#: left out is recorded (``l5_population.held_preregistered``, the ESMOKE_SECF line's ``l5_prereg=``), never silent.
L5_RULED_EXPECTED: frozenset[tuple[str, str]] = frozenset({("es", "E2"), ("ar", "E4")})


def _l5_population(population: Mapping[str, Any]) -> dict[str, Any] | None:
    """The ten L5 documents' languages held by the venue's pinned population, or None (unreadable rows file)."""
    try:
        rows = json.loads(OTHER_LANG_ROWS.read_text(encoding="utf-8"))["rows"]
        ten = {str(r["sha256"]): str(r["lang"]) for r in rows}
    except (OSError, KeyError, TypeError, ValueError):
        return None
    shas: set[str] = {str(x) for x in (population.get("shas") or [])}
    held = sorted(lang for sha, lang in ten.items() if sha in shas)
    return {
        "held": len(held),
        "of": len(ten),
        "held_languages": held,
        "ten_languages": sorted(ten.values()),
        "population_sha256": population.get("sha256"),
        "source": population.get("source"),
    }


def _l5_listable(
    row: Mapping[str, Any], l5pop: Mapping[str, Any], ten_langs: Sequence[str]
) -> bool:
    """r7.3 R3-m2 (fail-CLOSED): with fewer than ten held, L5 may be LISTED only when the report RAN and says exactly
    what the venue's population implies: verdict INVESTIGATE, no row-level scorer finding, a findings_named LIST that
    carries a C1 line for EVERY absent document (and no other C1 line), every entry well-formed. Anything else (a
    crash, FAIL-on-instrument, VACUOUS, OK from zero lines, a malformed or missing list) stays an open finding."""
    if str(row.get("verdict")) != "INVESTIGATE" or row.get("findings"):
        return False
    m = row.get("measured") or {}
    named = m.get("findings_named") if isinstance(m, Mapping) else None
    if not isinstance(named, list) or not all(
        isinstance(f, Mapping)
        and isinstance(f.get("document"), str)
        and isinstance(f.get("expectation"), str)
        for f in named
    ):
        return False
    absent = set(ten_langs) - set(l5pop.get("held_languages") or ())
    c1 = {str(f["document"]).split(" ", 1)[0] for f in named if f["expectation"] == "C1"}
    n_c1 = sum(1 for f in named if f["expectation"] == "C1")
    return c1 == absent and n_c1 == len(absent) == int(l5pop["of"]) - int(l5pop["held"])


def _l5_ruled_line(f: Mapping[str, Any]) -> bool:
    """OI-1088 (1): a findings_named entry the scorer flags pre-registered (exactly ``True``) whose (document language,
    expectation) pair is ruled expected (L5_RULED_EXPECTED, owner R-109-11)."""
    pair = (str(f.get("document") or "").split(" ", 1)[0], str(f.get("expectation") or ""))
    return f.get("pre_registered_expected") is True and pair in L5_RULED_EXPECTED


def _l5_held_preregistered(row: Mapping[str, Any], held_languages: Sequence[str]) -> list[str]:
    """OI-1088 (1): the failing lines of a HELD document that ``_l5_held_failures`` leaves out (a ruled, flagged line),
    as ``lang:exp``; recorded beside held_failures so the exemption is never silent."""
    m = row.get("measured") or {}
    named = m.get("findings_named") if isinstance(m, Mapping) else None
    out: list[str] = []
    for f in named if isinstance(named, list) else []:
        if not isinstance(f, Mapping) or not _l5_ruled_line(f):
            continue
        lang = str(f.get("document") or "").split(" ", 1)[0]
        if lang in held_languages:
            out.append(f"{lang}:{f.get('expectation')}")
    return out


def _l5_held_failures(row: Mapping[str, Any], held_languages: Sequence[str]) -> list[str]:
    """The failing L5 lines that belong to a HELD document (never a corpus-level line, never an absent document).
    OI-1088 (1): a line is left out as pre-registered only when the scorer flags it AND its pair is ruled
    (``_l5_ruled_line``); a flagged line of any other pair counts here exactly as an unflagged one."""
    m = row.get("measured") or {}
    named = m.get("findings_named") if isinstance(m, Mapping) else None
    out: list[str] = []
    for f in named or []:
        if not isinstance(f, Mapping) or _l5_ruled_line(f):
            continue
        lang = str(f.get("document") or "").split(" ", 1)[0]
        exp = str(f.get("expectation") or "")
        if exp in L5_CORPUS_FINDINGS:
            # a corpus-level line sits under the LAST document's section in the report: never attributed by language
            out.append(f"corpus:{exp}")
        elif lang in held_languages and exp not in L5_CORPUS_EXPECTATIONS:
            out.append(f"{lang}:{exp}")
    return out


def _ruled_unknown(rid: str, row: Mapping[str, Any]) -> bool:
    """r7.1 M1 (ii) / r7.2 R2-m2: a RULED_UNKNOWN_REPORT row reading UNKNOWN because EVERY one of its run-root files
    is ABSENT (none present, empty or unreadable), with no scorer finding."""
    if (
        rid not in RULED_UNKNOWN_REPORT
        or str(row.get("verdict")) != "UNKNOWN"
        or row.get("findings")
    ):
        return False
    m = row.get("measured") or {}
    if not isinstance(m, Mapping):
        return False
    if "missing" in m:
        missing = m.get("missing") or []
        files = m.get("files") or []
        return (
            bool(missing)
            and not m.get("per_file")
            and len(missing) == len(files)
            and all(str(x).startswith("absent:") for x in missing)
        )
    return str(m.get("file") or "").startswith("absent:")


def secf(
    scorecard: Mapping[str, Any] | None,
    scorer_rc: int,
    registry: Mapping[str, str],
    *,
    subset: Mapping[str, Any] | None = None,
    clone_leg: bool = False,
    population: Mapping[str, Any] | None = None,
    readings_database: str | None = None,
) -> dict:
    """The R-SECF reading. Any scorer exit other than 0 (notably 4, 5, 9) is an INSTRUMENT DEFECT, never a pass.
    Else the worst gate reading by RANK; each non-PASS gate row is an item; report findings are listed.
    ``subset`` / ``clone_leg`` (r7, rehearsal legs only): see SUBSET_N_ARM and CLONE_GAP_STATUS. RULED_UNKNOWN_REPORT
    rows (r7.1) are listed in ``ruled_unknown`` at every venue, never as open findings."""
    mode = {
        "subset_sha256": subset["sha256"] if subset else None,
        "subset_n_expected": subset["n_expected"] if subset else None,
        "readings_database": (subset.get("database") if subset else None) or readings_database,
        "clone_leg": bool(clone_leg),
    }
    mode["full"] = not subset and not clone_leg
    if scorer_rc != 0 or scorecard is None:
        return {
            "reading": DEFECT,
            "scorer_rc": scorer_rc,
            "items": {"scorer_exit": DEFECT},
            "report_findings": [],
            "rule": "scorer exit != 0 (or no scorecard) -> instrument defect",
            "mode": mode,
        }
    rows = {str(r["id"]): r for r in scorecard.get("rows", [])}
    items: dict[str, str] = {}
    findings: list[str] = []
    relieved: dict[str, dict[str, Any]] = {}
    ruled: list[str] = []
    population_listed: list[str] = []
    venue = (
        subset if subset else population
    )  # r7.2 R2-M1: the venue's pinned population (subset on a leg)
    l5pop = _l5_population(venue) if venue else None
    for rid in sorted(set(registry) - set(rows)):
        items[f"missing:{rid}"] = NO_READING
    for rid in sorted(set(rows) - set(registry)):
        items[f"extra:{rid}"] = NO_READING
    hv_m = (rows.get("HV") or {}).get("measured")
    if isinstance(hv_m, Mapping) and int(hv_m.get("snapshots_after_s1_other_than_s2") or 0) > 0:
        # r7.3 R3-n5 (card 2.2: no third snapshot): a snapshot after S1 other than S2 is an item at both venues
        items["third_snapshot:HV"] = INVESTIGATE
    for rid in sorted(set(rows) & set(registry)):
        v = str(rows[rid].get("verdict"))
        reading = SCORER_MAP.get(v)
        evidence = {k: rows[rid]["measured"]["arms_fired"][k] for k in _fired(rows[rid])}
        if registry[rid] == "gate":
            if reading is None:
                items[f"unmapped:{rid}"] = NO_READING
            elif reading == PASS:
                continue
            elif (
                subset
                and v == "FAIL"
                and (got := _subset_relief(rid, rows[rid], subset)) is not None
            ):
                relieved[rid] = {"reading": got, "form": "subset", "fired": evidence}
                if got != PASS:
                    items[f"subset_min_n:{rid}"] = got
            elif subset and v == "VACUOUS":
                relieved[rid] = {"reading": NO_READING, "form": "subset_vacuous", "fired": evidence}
                items[f"subset_vacuous:{rid}"] = NO_READING
            elif clone_leg and rid in ("I3", "I9", "HV") and _clone_gap(rid, rows[rid]):
                relieved[rid] = {"reading": NO_READING, "form": "clone_gap", "fired": evidence}
                items[f"clone_gap:{rid}"] = NO_READING
            else:
                items[rid] = reading
        elif _ruled_unknown(rid, rows[rid]):
            ruled.append(rid)
        elif rid == "L5" and l5pop is not None and l5pop["held"] < l5pop["of"]:
            held_fail = _l5_held_failures(rows[rid], l5pop["held_languages"])
            l5pop["held_failures"] = held_fail
            if not held_fail and _l5_listable(rows[rid], l5pop, l5pop["ten_languages"]):
                population_listed.append(rid)
            else:
                findings.append(
                    rid
                )  # a HELD document failed, or the report is not the venue's expected shape
        elif v in ("INVESTIGATE", "FAIL", "UNKNOWN", "VACUOUS", "FAIL-on-instrument") or rows[
            rid
        ].get("findings"):
            findings.append(rid)
    if l5pop is not None and "L5" in rows:
        # OI-1088 (1): the held documents' ruled, flagged lines the tool leaves out, at every population (never silent)
        l5pop["held_preregistered"] = _l5_held_preregistered(rows["L5"], l5pop["held_languages"])
    reading = max(items.values(), key=RANK.__getitem__, default=PASS)
    return {
        "reading": reading,
        "scorer_rc": scorer_rc,
        "rows_scored": len(rows),
        "rows_registered": len(registry),
        "items": dict(sorted(items.items())),
        "report_findings": sorted(findings),
        "relieved": dict(sorted(relieved.items())),
        "ruled_unknown": sorted(ruled),
        "population_listed_report": sorted(population_listed),
        "l5_population": l5pop,
        "hv_branch": hv_branch(hv_m),
        "mode": mode,
    }


#: OI-1088 (6) (e-Final REPORT item 10; REVIEW-EFINAL-SHEET-fable n5): km-health.timer writes a health.snapshot at 06:20Z
#: and 18:20Z, so a drain that spans either time leaves a snapshot between the reset and S1, and the scorer reads row HV
#: on its PRE-REGISTERED extra-prior-snapshot branch (score_f_w8.score_hv: ``measured.branch``, registry
#: ``deviation_extra`` widens quarantine.census / advisory.rate_drift / ingest.outlier). The branch is the scorer's and
#: pre-registered, so the tool never makes it an item or a finding: it is REPORTED (secf.json ``hv_branch``, the
#: ESMOKE_SECF line's ``hv_branch=``, a REPORT line of the sheet), so the reviewer sees which allowed set HV was read on.
HV_DEVIATION_MARK = "DEVIATION"


def hv_branch(hv_measured: Any) -> dict[str, Any] | None:
    """OI-1088 (6), REPORT-ONLY: HV's branch as the scorer recorded it, or None when HV carries no branch (no S1
    snapshot read, or no HV row)."""
    if not isinstance(hv_measured, Mapping) or not isinstance(hv_measured.get("branch"), str):
        return None
    b = str(hv_measured["branch"])
    rows_n = hv_measured.get("health_snapshot_rows")
    return {
        "branch": b,
        "deviation": HV_DEVIATION_MARK in b,
        "health_snapshot_rows": rows_n if type(rows_n) is int else None,
    }


def secf_line(got: Mapping[str, Any], scorer_rc: int) -> str:
    """The ESMOKE_SECF line (r7.1 n1: tokens are only ever ADDED). OI-1088 adds ``l5_prereg=`` beside ``l5_held=``
    (the held documents' ruled lines left out, (1)) and ``hv_branch=`` (deviation / planned / -, (6)), both report-only."""
    rel = ",".join(f"{k}:{v['form']}" for k, v in (got.get("relieved") or {}).items()) or "-"
    l5 = got.get("l5_population")
    hv = got.get("hv_branch")
    return (
        f"ESMOKE_SECF reading={got['reading']} scorer_rc={scorer_rc}"
        f" mode={'full' if got['mode']['full'] else 'rehearsal'} relieved={rel}"
        f" ruled_unknown={','.join(got.get('ruled_unknown', [])) or '-'}"
        f" population_listed={','.join(got.get('population_listed_report', [])) or '-'}"
        + (
            f" l5_held={l5['held']}/{l5['of']}"
            f" l5_prereg={','.join(l5.get('held_preregistered') or []) or '-'}"
            if l5
            else ""
        )
        + f" hv_branch={('deviation' if hv['deviation'] else 'planned') if hv else '-'}"
    )


# ------------------------------------------------------------------------------------------------- r9: the [DS] state
#: Card r9 R-MEM: the 8 GiB PostgreSQL BUDGET (a figure computed from settings, D-542: packet A needs 7.70 GiB; never
#: a cgroup limit) against the LARGEST anon + shmem over the samples; MemAvailable under BG.02's 4 GiB floor and a
#: non-zero memory.pressure `some avg60` are INVESTIGATE lines r9 CHOSE (its 12.C: no ruling set them).
PG_BUDGET_BYTES = 8 * 1024**3
MEMAVAILABLE_FLOOR_KB = 4 * 1024**2
#: Card r9 R-MEM NO READING: fewer than 3 samples in all (start, a wake, T0). COUNTED: START once, T0 once and every
#: complete wake between them (REVIEW-CARD9-opus M-1, D-725 (4)), so 3 always holds a wake.
DS_MIN_SAMPLES = 3
#: [DS.1] writes ``date -u +%FT%TZ`` into at-utc.txt.
DS_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
DS_LABELS = ("start", "wake", "t0")
#: The slice's memory.events counters the row reads as T0 MINUS START (cumulative since the slice was made).
DS_EVENT_FIELDS = ("low", "high", "max", "oom", "oom_kill")
#: RUNBOOK-STOREP r16 [DS.1]'s seven units (card r9 R-UNITS; OI-996), in its order.
RECORDER_UNIT = "km-decide-recorder.service"
DS_UNITS: tuple[str, ...] = (
    RECORDER_UNIT,
    "km-backup.timer",
    "km-workers@personal-1.service",
    "km-workers@personal-2.service",
    "km-workers@personal-3.service",
    "km-workers@personal-4.service",
    "km-workers@personal-ddl.service",
)
#: Card r9 R-UNITS: the three entries of scorer row HV that are about units, BY NAME (HV as a whole is R-SECF's).
HV_UNIT_ENTRIES: tuple[str, ...] = ("units.drift", "pus.personal_lockstep", "pus.personal_purge")
#: The `km status` lines R-D3's and R-MEM's owed reads name (their PRESENCE in the start and T0 samples is reported).
_STATUS_LINES = {
    "d3_recorders": re.compile(r"^ *\[.\] d3 recorders ", re.MULTILINE),
    "pg_profile_matches": re.compile(
        r"^ *\[.\] pg profile \(km\.conf\) +matches live cluster", re.MULTILINE
    ),
}
STATE_ARM_TO_ROW: dict[str, str] = {"MEM": "R-MEM", "UNITS": "R-UNITS"}


def read_ds_index(path: Path) -> list[tuple[str, Path]]:
    """``ds-index.txt`` ([DS.1] appends one ``<label> <folder>`` line per sample, in the order typed). REFUSES a line
    whose label is not start / wake / t0 or that names no folder."""
    out: list[tuple[str, Path]] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        label, _, folder = ln.strip().partition(" ")
        if label not in DS_LABELS or not folder.strip():
            raise Refused(f"REFUSED: {path.name}: a line that is not '<start|wake|t0> <folder>'")
        out.append((label, Path(folder.strip())))
    return out


def parse_ds_memory(body: str) -> dict[str, Any] | None:
    """One sample's ``memory.txt`` as [DS.1] writes it (sections in square brackets). None when any read [DS.2]
    checks is missing or malformed: an incomplete sample is never read as zeros."""
    sections: dict[str, list[str]] = {}
    cur: str | None = None
    for ln in body.splitlines():
        t = ln.strip()
        if t.startswith("[") and t.endswith("]"):
            cur = t[1:-1]
            sections[cur] = []
        elif cur is not None and t:
            sections[cur].append(t)
    try:
        events = {k: int(v) for k, v in (x.split() for x in sections["memory.events"])}
        pg = {k: int(v) for k, v in (x.split() for x in sections["postgres memory.stat"])}
        swap = int(sections["memory.swap.current"][0])
        some = next(x for x in sections["memory.pressure"] if x.startswith("some "))
        avg60 = re.search(r"\bavg60=([0-9.]+)", some)
        meminfo = {
            m.group(1): int(m.group(2))
            for x in sections["meminfo"]
            if (m := re.match(r"^(MemAvailable|SwapFree):\s+(\d+) kB$", x))
        }
        slice_ = dict(x.split("=", 1) for x in sections["slice"])
    except (KeyError, ValueError, IndexError, StopIteration):
        return None
    if (
        avg60 is None
        or not set(DS_EVENT_FIELDS) <= set(events)
        or not {"anon", "shmem", "file"} <= set(pg)
        or set(meminfo) != {"MemAvailable", "SwapFree"}
        or not {"MemoryPeak", "MemoryHigh", "MemoryMax"} <= set(slice_)
    ):
        return None
    return {
        "events": events,
        "pg_anon_plus_shmem": pg["anon"] + pg["shmem"],
        "pg_file": pg["file"],
        "swap_current": swap,
        "pressure_some_avg60": float(avg60.group(1)),
        "mem_available_kb": meminfo["MemAvailable"],
        "swap_free_kb": meminfo["SwapFree"],
        "slice_memory_peak": slice_["MemoryPeak"],
    }


def parse_ds_units(body: str) -> dict[str, str]:
    """``units.txt``: one ``<unit> <systemctl is-active word>`` line per unit."""
    out: dict[str, str] = {}
    for ln in body.splitlines():
        unit, _, word = ln.strip().partition(" ")
        if unit:
            out[unit] = word.strip()
    return out


def _ds_sample(label: str, folder: Path) -> dict[str, Any]:
    def body(name: str) -> str | None:
        try:
            return (folder / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    mem_body, units_body, status = body("memory.txt"), body("units.txt"), body("km-status.txt")
    return {
        "label": label,
        "at_utc": (body("at-utc.txt") or "").strip() or None,
        "memory": parse_ds_memory(mem_body) if mem_body is not None else None,
        "units": parse_ds_units(units_body) if units_body else None,
        "status_lines": {k: bool(status and rx.search(status)) for k, rx in _STATUS_LINES.items()},
    }


def _ds_time(at_utc: str | None) -> datetime | None:
    """A sample's at-utc.txt as [DS.1] writes it; None when absent or not in that form."""
    try:
        return datetime.strptime(at_utc or "", DS_TIME_FORMAT)
    except ValueError:
        return None


def hv_unit_entries(scorecard: Mapping[str, Any] | None) -> dict[str, str | None]:
    """``{entry: observed}`` for HV_UNIT_ENTRIES from the scorecard's row HV (``measured.vector``, one
    ``{check_id, observed, ...}`` per entry); None for an entry (or a scorecard, or a row) that is not there."""
    out: dict[str, str | None] = {k: None for k in HV_UNIT_ENTRIES}
    rows = (scorecard or {}).get("rows") if isinstance(scorecard, Mapping) else None
    hv = next((r for r in rows or [] if isinstance(r, Mapping) and r.get("id") == "HV"), None)
    measured = hv.get("measured") if isinstance(hv, Mapping) else None
    vector = measured.get("vector") if isinstance(measured, Mapping) else None
    for e in vector if isinstance(vector, list) else []:
        if (
            isinstance(e, Mapping)
            and e.get("check_id") in out
            and isinstance(e.get("observed"), str)
        ):
            out[str(e["check_id"])] = str(e["observed"])
    return out


def read_state(
    index: Sequence[tuple[str, Path]],
    scorecard: Mapping[str, Any] | None,
    record_sites: Sequence[str],
) -> dict[str, Any]:
    """Card r9's R-MEM and R-UNITS from the [DS] samples (2.1b) and HV's three unit entries. The build choices the
    card does not state are ruled by the controller's D-725 (2), lettered as card 12.D letters them.

    THE EPOCHS. START = the LAST complete sample labelled ``start`` (a DS-INCOMPLETE start is typed again before
    the submit: the runbook's rule); every ``start`` line must stand BEFORE the first ``wake`` / ``t0`` line, else
    the bracket has no single start (``start_sample_out_of_order``, NO_READING: a start typed mid-drain would hide
    what came before it; (a)). T0 = the LAST complete sample labelled ``t0``.
    THE BRACKET (REVIEW-CARD9-opus M-2, D-725 (4)) is the series from START to the LAST ``t0`` LINE of the index,
    and nothing after it is read: a ``wake`` or ``start`` line listed after the last t0 line is ``sample_after_t0``,
    NO_READING (a sample outside the bracket never enters a delta or a per-sample line, and never passes
    silently). The index is in typing order, and the samples' own stamps must agree: a listed sample whose
    at-utc.txt is absent, unreadable, or NOT LATER than every sample listed before it is
    ``samples_out_of_time_order``, NO_READING.
    R-MEM. The slice's counters are cumulative, so the bracket's delta is the LARGEST value any complete sample
    of the bracket after START holds minus START's (= T0 minus START when nothing was reset; (g)); a later value
    BELOW START's means the slice was re-made inside the bracket (``counters_reset``, NO_READING: the delta has no
    meaning; (b)).
      DEFECT       oom_kill delta > 0
      INVESTIGATE  high or max delta > 0; the largest PostgreSQL anon + shmem above the 8 GiB budget; MemAvailable
                   under 4 GiB or memory.pressure `some avg60` above 0, in any complete sample OF THE BRACKET
      NO READING   no complete START sample; no complete T0 sample ((e)); fewer than 3 samples COUNTED: the START
                   sample once (a start typed twice is one start), the T0 sample once (a t0 typed twice is one
                   T0: M-1) and every complete WAKE sample of the bracket, so start, t0, t0 is two samples; a
                   sample after the last t0 line; samples out of time order
    R-UNITS. Each of the seven units active at START and at T0; the recorder active exactly when the GO's site list
    (``record_sites``, the GO's value, never the deployed state) is non-empty ((f): inactive when it is empty);
    the three HV entries OK.
      DEFECT       a unit not active or absent at either epoch; the recorder not as the GO says; an HV entry FAIL
      INVESTIGATE  an HV entry neither OK nor FAIL nor UNKNOWN: WARN ((c), D-725) and any other token
      NO READING   no START units file; no T0 units file ((e)); an HV entry absent or UNKNOWN (no scorecard given)
    Swap, sock_throttled, SwapFree and the file cache are FIGURES (named in the evidence, never a class)."""
    samples = [_ds_sample(lbl, folder) for lbl, folder in index]
    first_later = next((i for i, x in enumerate(samples) if x["label"] != "start"), len(samples))
    out_of_order = any(x["label"] == "start" for x in samples[first_later:])
    # M-2: the bracket ends at the LAST t0 line; with no t0 line every listed sample is in it (and T0 is unread)
    last_t0_line = max((i for i, x in enumerate(samples) if x["label"] == "t0"), default=None)
    bracket = samples if last_t0_line is None else samples[: last_t0_line + 1]
    after_t0 = len(samples) - len(bracket)
    time_disorder, latest = 0, None
    for x in samples:
        at = _ds_time(x["at_utc"])
        if at is None or (latest is not None and at <= latest):
            time_disorder += 1
        if at is not None and (latest is None or at > latest):
            latest = at
    listed_complete = sum(1 for x in samples if x["memory"] is not None)
    complete = [x for x in bracket if x["memory"] is not None]
    start = next((x for x in reversed(samples[:first_later]) if x["memory"] is not None), None)
    t0 = next(
        (x for x in reversed(samples) if x["label"] == "t0" and x["memory"] is not None), None
    )
    after = [x for x in complete if x["label"] != "start"]
    wakes = sum(1 for x in complete if x["label"] == "wake")
    mem: dict[str, tuple[int, str]] = {}
    figures: dict[str, Any] = {
        "samples_listed": len(samples),
        "samples_complete": listed_complete,
        "samples_by_label": dict(sorted(Counter(x["label"] for x in samples).items())),
        "samples_incomplete": len(samples) - listed_complete,
        "samples_in_bracket": len(bracket),
        "samples_after_last_t0_line": after_t0,
        "samples_counted": (1 if start is not None else 0) + wakes + (1 if t0 is not None else 0),
        "start_at_utc": start["at_utc"] if start else None,
        "t0_at_utc": t0["at_utc"] if t0 else None,
    }
    if out_of_order:
        mem["start_sample_out_of_order"] = (1, NO_READING)
    mem["sample_after_t0"] = (after_t0, NO_READING)
    mem["samples_out_of_time_order"] = (time_disorder, NO_READING)
    if start is None:
        mem["no_start_sample"] = (1, NO_READING)
    if t0 is None:
        mem["no_t0_sample"] = (1, NO_READING)
    if start is not None and after:
        s_ev = start["memory"]["events"]
        delta = {k: max(x["memory"]["events"][k] for x in after) - s_ev[k] for k in DS_EVENT_FIELDS}
        reset = sum(1 for x in after for k in DS_EVENT_FIELDS if x["memory"]["events"][k] < s_ev[k])
        figures["events_delta"] = delta
        if reset:
            mem["counters_reset"] = (reset, NO_READING)
        mem["oom_kill"] = (max(delta["oom_kill"], 0), DEFECT)
        mem["slice_throttle"] = (max(delta["high"], 0) + max(delta["max"], 0), INVESTIGATE)
        throttled = [x["memory"]["events"].get("sock_throttled") for x in (start, after[-1])]
        if all(type(v) is int for v in throttled):
            figures["sock_throttled_delta"] = throttled[1] - throttled[0]
    if complete:
        pg = [x["memory"]["pg_anon_plus_shmem"] for x in complete]
        avail = [x["memory"]["mem_available_kb"] for x in complete]
        figures.update(
            pg_anon_plus_shmem_max_bytes=max(pg),
            pg_budget_bytes=PG_BUDGET_BYTES,
            mem_available_min_kb=min(avail),
            swap_free_min_kb=min(x["memory"]["swap_free_kb"] for x in complete),
            slice_swap_current_max_bytes=max(x["memory"]["swap_current"] for x in complete),
            pressure_some_avg60_max=max(x["memory"]["pressure_some_avg60"] for x in complete),
            slice_memory_peak_last=complete[-1]["memory"]["slice_memory_peak"],
        )
        mem["pg_over_budget"] = (sum(1 for v in pg if v > PG_BUDGET_BYTES), INVESTIGATE)
        mem["memavailable_under_floor"] = (
            sum(1 for v in avail if v < MEMAVAILABLE_FLOOR_KB),
            INVESTIGATE,
        )
        mem["pressure_some_avg60"] = (
            sum(1 for x in complete if x["memory"]["pressure_some_avg60"] > 0),
            INVESTIGATE,
        )
    # the [DS] start and T0 samples' `km status` lines the owed reads name (presence only)
    figures["status_lines"] = {
        lbl: (x["status_lines"] if x else None) for lbl, x in (("start", start), ("t0", t0))
    }
    mem_arm = arm(
        mem,
        "R-MEM (card r9): the slice's events T0 minus START, the largest PostgreSQL anon + shmem against the budget,"
        " MemAvailable and pressure in every [DS] sample of the bracket (START to the last t0 line)",
        n=figures["samples_counted"],
        min_n=DS_MIN_SAMPLES,
        figures=figures,
    )

    # --- R-UNITS ---------------------------------------------------------------------------------------
    want_recorder = bool(record_sites)
    units: dict[str, tuple[int, str]] = {}
    by_epoch: dict[str, Any] = {}
    u_start = next((x for x in reversed(samples[:first_later]) if x["units"]), None)
    u_t0 = next((x for x in reversed(samples) if x["label"] == "t0" and x["units"]), None)
    not_active = absent = recorder_bad = 0
    for lbl, x in (("start", u_start), ("t0", u_t0)):
        if x is None:
            units[f"no_{lbl}_units_file"] = (1, NO_READING)
            by_epoch[lbl] = None
            continue
        got = x["units"]
        by_epoch[lbl] = {
            "listed": len(got),
            "active": sum(1 for u in DS_UNITS if got.get(u) == "active"),
        }
        for u in DS_UNITS:
            if u not in got:
                absent += 1
            elif u == RECORDER_UNIT:
                recorder_bad += (got[u] == "active") != want_recorder
            elif got[u] != "active":
                not_active += 1
    units["unit_absent"] = (absent, DEFECT)
    units["unit_not_active"] = (not_active, DEFECT)
    units["recorder_not_as_go"] = (recorder_bad, DEFECT)
    hv = hv_unit_entries(scorecard)
    units["hv_entry_fail"] = (sum(1 for v in hv.values() if v == "FAIL"), DEFECT)
    units["hv_entry_unread"] = (sum(1 for v in hv.values() if v in (None, "UNKNOWN")), NO_READING)
    units["hv_entry_not_ok"] = (
        sum(1 for v in hv.values() if v not in (None, "UNKNOWN", "OK", "FAIL")),
        INVESTIGATE,
    )
    units_arm = arm(
        units,
        "R-UNITS (card r9): the seven units active at START and T0 (the recorder as the GO's site list says); the"
        " three HV entries about units OK",
        n=sum(1 for v in by_epoch.values() if v is not None),
        min_n=0,
        figures={
            "epochs": by_epoch,
            "recorder_expected_active": want_recorder,
            "hv_entries": hv,
        },
    )
    return {"venue": EFINAL, "MEM": mem_arm, "UNITS": units_arm}


def read_rates(
    conn: Any, since_ts: str, until_ts: str | None, kit_shas: Sequence[str] | None = None
) -> tuple[dict[str, dict[str, int]], dict[str, Any]]:
    """r9, SLOT C9-5's read (card R-ANY (c) (ii)'s formula, fixed before the data): for each SLOT class its rows in
    the window and the DISTINCT documents with a done job of its stage in the SAME window. Returns ``(the file,
    the record)``: the file in ``load_routine_rates``'s exact form (a class whose stage ran on no document is ABSENT:
    UNSET), the record the counts the card states beside each rate (what ran, and whether km-ocr-dots answered)."""
    from km.ingest.ocr_hybrid import DOTS_ABSENT_ACTION

    kit = sorted(set(kit_shas or ()))
    kit_docs = (
        [
            str(r[0])
            for r in conn.execute(
                text("SELECT doc_id FROM km.documents WHERE sha256 = ANY(:k)"), {"k": kit}
            )
        ]
        if kit
        else []
    )
    win = " >= CAST(:s AS timestamptz) AND {c} <= coalesce(CAST(:u AS timestamptz), 'infinity')"
    p = {"s": since_ts, "u": until_ts, "kx_docs": kit_docs}
    not_kit = " AND {c}::text <> ALL(CAST(:kx_docs AS text[]))"
    deg_not_kit = (
        " AND (coalesce(subject_type, '') <> 'document'"
        " OR coalesce(subject_id, '') <> ALL(CAST(:kx_docs AS text[])))"
    )

    def one(sql: str, **extra: Any) -> int:
        return int(conn.execute(text(sql), {**p, **extra}).scalar_one())

    rates: dict[str, dict[str, int]] = {}
    record: dict[str, Any] = {"window": {"since": since_ts, "until": until_ts}, "classes": {}}
    for key, stage in sorted(ROUTINE_DEG_SLOT_STAGE.items()):
        cls, sev = key.split("|")
        rows = one(
            "SELECT count(*) FROM km.degradations WHERE class = :c AND severity = :v AND ts"  # noqa: S608
            + win.format(c="ts")
            + deg_not_kit,
            c=cls,
            v=sev,
        )
        rows_any = one(
            "SELECT count(*) FROM km.degradations WHERE class = :c AND ts"  # noqa: S608
            + win.format(c="ts")
            + deg_not_kit,
            c=cls,
        )
        subjects = one(
            "SELECT count(DISTINCT subject_id) FROM km.degradations WHERE class = :c AND severity = :v"  # noqa: S608
            " AND subject_type = 'document' AND ts" + win.format(c="ts") + deg_not_kit,
            c=cls,
            v=sev,
        )
        docs = one(
            "SELECT count(DISTINCT doc_id) FROM km.jobs WHERE stage = :st AND status = 'done' AND doc_id IS NOT NULL"  # noqa: S608
            " AND finished_at" + win.format(c="finished_at") + not_kit.format(c="doc_id"),
            st=stage,
        )
        if docs >= 1:
            rates[key] = {"rows": rows, "documents": docs}
        record["classes"][key] = {
            "stage": stage,
            "rows": rows,
            "rows_any_severity": rows_any,
            "distinct_subject_documents": subjects,
            "stage_documents": docs,
            "rate": (rows / docs) if docs else None,
            "in_file": docs >= 1,
        }
    ocr_docs_sql = (
        "SELECT DISTINCT doc_id FROM km.jobs WHERE stage = 'ocr' AND status = 'done' AND doc_id IS NOT NULL"
        " AND finished_at" + win.format(c="finished_at") + not_kit.format(c="doc_id")
    )
    record["km_ocr_dots"] = {
        "documents_with_dots_absent_pages": one(
            "SELECT count(*) FROM km.documents d WHERE d.meta ? 'ocr_hybrid_dots_absent_pages'"  # noqa: S608
            f" AND d.doc_id IN ({ocr_docs_sql})"
        ),
        "dots_absent_ledger_rows": one(
            "SELECT count(*) FROM km.degradations WHERE class = :c AND ts" + win.format(c="ts"),  # noqa: S608
            c=DOTS_ABSENT_ACTION,
        ),
        "dots_absent_audit_rows": one(
            "SELECT count(*) FROM km.audit_log WHERE action = :c AND ts" + win.format(c="ts"),  # noqa: S608
            c=DOTS_ABSENT_ACTION,
        ),
    }
    record["note"] = (
        "rate = rows / stage_documents (DISTINCT documents with a done job of the class's stage in the window); the"
        " ledger rows are throttled (one per class x severity per worker per 300 s): rows bound events from below"
    )
    return rates, record


# ------------------------------------------------------------------------------------------------- the sheet
#: The card's rows (section 3) and whether each blocks reset 2 (R-COST never blocks by itself).
CARD_ROWS: dict[str, bool] = {
    "R-DRAIN": True,
    "R-SECF": True,
    "R-AR12": True,
    "R-EXTRACT": True,
    "R-SUPPORT": True,
    "R-TENSION": True,
    "R-STAND": True,
    "R-FARSI": True,
    "R-EMAIL": True,
    "R-LEV": True,
    "R-D3": True,
    "R-COST": False,
    "R-X": True,
    "R-COVER": True,
    "R-OCR": True,
    "R-EMBED": True,
    "R-MEM": True,
    "R-MNT": True,
    "R-UNITS": True,
    "R-WATCH": True,
    "R-RESOLVE": True,
    "R-ANY": True,
}
#: Which card row each store arm feeds (DEG feeds R-ANY's findings, not its reading).
ARM_TO_ROW: dict[str, str] = {
    "ANY-ZC": "R-ANY",
    "LANG": "R-ANY",
    "TEN": "R-TENSION",
    "EML": "R-EMAIL",
    "SUP": "R-SUPPORT",
    "INV01": "R-EXTRACT",
    "COVER": "R-COVER",
    "OCR": "R-OCR",
    "EMBED": "R-EMBED",
    "D3": "R-D3",
    "FA-W": "R-FARSI",
}
#: r4 (D-614, R-143-38 "never gate anything"): arms whose classes are REPORT items, listed in the sheet's "report"
#: section for the controller's disposition in the review and NEVER entering the verdict (by value or by presence).
REPORT_ARMS: dict[str, str] = {
    "LANG-FA": "R-FARSI",
    "COVER-FA": "R-FARSI",
    "PASS3": "R-EXTRACT",  # r7: R-143-43, report-only
    "FA-ENT": "R-FARSI",  # r7: R-143-41 (OI-982 cause A), report-only
}
#: r5 W4 (a): rows whose reading may not be entered worse than the tool's floor, nor carry an owed read.
REPORT_ONLY_ROWS = frozenset({"R-FARSI"})
#: r5 W4, D-621: the Farsi coverage paths read in the COVER-FA report arm, not in COVER.
COVER_FA_PATHS = frozenset({"group.fa", "ocr.fa"})
#: Report-only reads listed beside them (never owed: an owed read holds the verdict by its absence).
REPORT_READS: dict[str, tuple[str, ...]] = {
    "R-FARSI": (
        "OI-983 census share (eval/tools/oi983_census.py), beside the pilot arm of the same lever state",
        "FA-REPORT lines 1-13 (the Farsi review 4.2)",
        "OI-982 cause A under the B-F17 prompt candidate: THIS tool's FA-ENT arm run on the B-F17 clone arm over the"
        " SAME fa documents (its clone-arm kit, D-618), beside the deployed-prompt FA-ENT (R-143-41); adopting B-F17"
        " is the owner's decision after the e-Smoke review",
    ),
    "R-EXTRACT": (
        "pass-3 new-fact yield (PASS3, R-143-43): a large share returns to the owner as a new question",
    ),
}
#: Reads a tool-fed row still OWES beyond its arms (card section 3); the row cannot be PASS while one is owed.
OWED: dict[str, tuple[str, ...]] = {
    "R-ANY": ("findings ledger read (R-ANY (e))",),
    "R-EXTRACT": (
        "extractor version (V2 marker read, REC.08)",
        "P4 cards OI-981 Gate C and OI-686 rehearsal",
    ),
    "R-FARSI": (),
    "R-D3": (
        "L4 d3_recorder_read --counters output",
        "km status d3 recorders line, start and T0",
        "--expect-record-sites given to read equals the GO D-row's site list",
        "--expect-pin-digest given to read equals decide_pin_digest of the GO's [decide.pin] (GO D-row)",
        "--expect-languages given to read equals the GO's [languages].active",
    ),
    "R-OCR": ("the km-ocr-dots text probe line (RUNBOOK-STOREP SV.5b) before the submit",),
    "R-EMAIL": (),
    "R-SUPPORT": (),
    "R-TENSION": (),
    "R-COVER": (),
    "R-EMBED": (),
    "R-SECF": (),
    "R-LEV": (
        "lev's tree_head (both epochs) equals the DEP.09 marker sha",
        "the lever list file is the GO D-row's",
    ),
    # r8 B5: R-DRAIN is fed by the tool ONLY when the kit's line fires (KIT_ROW); its other reads stay owed then
    "R-DRAIN": (
        "km status at T0: every document terminal, the kit's two included (the card's count; the tool counts no"
        " store total, RC-n3), 0 failed jobs, 0 queued / running",
        "gateway census cut to the BRACKET: 0 non-OK",
        "deployed sha at drain start and at T0, equal",
        "the marker assert at T0 (the kit's RECORDED PASS, RUNBOOK-STOREP [k7] / R1.23.1)",
        "km serve-arrangement show at start and T0, identical",
        "AR-13's e-Smoke duties by their own runlines",
    ),
}
#: r9 (card r9 0.2 C9-4; its rows R-DRAIN r9 (1)-(2), R-EXTRACT r9 (1)-(2), R-ANY r9 (e), R-MEM, R-UNITS): the owed
#: reads AT THE e-FINAL. Against OWED: "AR-13's e-Smoke duties" and the "OI-686 rehearsal" leg are STRUCK (no read of
#: this card; the AR-13 strike rewords plan 7.2 and stands on the controller's D-row D-725 (1), card R-DRAIN r9 (2));
#: the census read is the RECONCILIATION (a lower bound, its gap stated); Gate C is owed BY ITS KEY alone, the FULL
#: path where the census file holds the count (REVIEW-CARD9-opus M-6: at top level the key is absent, which is what
#: made the e-Smoke's fill record it "not found"; byte-equal to card R-EXTRACT r9 (1)); the first dup scan is
#: owed beside the findings ledger. R-MEM and R-UNITS are tool-fed at the e-Final (``state``): what the [DS] samples
#: cannot show stays OWED, so a clean ``state`` never passes either row alone. The [DS] START sample itself is not
#: an owed line: its absence is the arms' NO_READING class, which no sheet entry can lift.
OWED_EFINAL: dict[str, tuple[str, ...]] = {
    **OWED,
    "R-ANY": (
        "findings ledger read (R-ANY (e))",
        "the first dup scan after the reset (km.embed_probe kind dup_scan and the `km status` embed dup scan line,"
        " RUNBOOK-STOREP [R2.6.7]), read after the timer's first run and before the freeze",
    ),
    "R-EXTRACT": (
        "extractor version (V2 marker read, REC.08)",
        "OI-981 Gate C (oi980-lost-census.json#ledger_extract_chunk_lost.gate_fired_rows)",
    ),
    "R-DRAIN": (
        "km status at T0: every document terminal, the kit's two included (the card's count; the tool counts no"
        " store total, RC-n3), 0 failed jobs, 0 queued / running",
        "the ledger reconciliation at T0 (scripts/store-p/efinal_reads.py reconcile, RUNBOOK-STOREP [R2.6.6]): 0"
        " non-OK final among the WRITTEN rows, WITHIN-BOUND, the gap stated",
        "deployed sha at drain start and at T0, equal",
        "the marker assert at T0 (the kit's RECORDED PASS, RUNBOOK-STOREP [k7] / R1.23.1)",
        "km serve-arrangement show at start and T0, identical",
    ),
    "R-MEM": (
        "scorer I5 (oom_in_bracket) and `journalctl -k --since <epoch ts>`: 0 OOM in the bracket",
        "`km status` 'pg profile (km.conf) matches live cluster' in the start and T0 [DS] samples",
    ),
    "R-UNITS": (
        "km-decide-recorder.service started only after the d3 pin-match read (RUNBOOK-STOREP [RC.0])",
    ),
}
#: r8 B5: the KIT arm's items land on R-DRAIN, and only when it does not read PASS: a clean kit line leaves R-DRAIN
#: drafted NO_READING / open as every card-read row (the tool reads no other part of R-DRAIN).
KIT_ROW = "R-DRAIN"
#: The disposition that RESOLVES each reading.
RESOLVES: dict[str, frozenset[str]] = {
    PASS: frozenset({"none", "recorded"}),
    DEFECT: frozenset({"fixed_shown", "owner_disposed"}),
    INVESTIGATE: frozenset({"explained_benign", "fixed_shown", "owner_disposed"}),
    NO_READING: frozenset({"reread_pass", "owner_accepted_gap"}),
}
DISPOSITIONS = frozenset().union(*RESOLVES.values(), {"open", "filed_lesser"})
#: owner_accepted_gap closes a NO READING on R-COVER only (a coverage zero); reread_pass needs a reviewed instrument.
GAP_ROWS = frozenset({"R-COVER"})
SEVERITIES = ("BLOCKER", "CRITICAL", "MAJOR", "MINOR", "NIT")
BLOCKING_SEVERITIES = frozenset({"BLOCKER", "CRITICAL", "MAJOR"})
LESSER_RESOLVE = frozenset({"filed_lesser", "fixed_shown", "owner_disposed"})


def routine_prefill(readings: Mapping[str, Any], key: str, n_rows: int) -> bool:
    """r3 U1: a routine class is pre-filled only at or under its row ceiling for the read population AND under its
    event-size line (when the class carries one)."""
    n_docs = int(readings.get("population", {}).get("documents", 0) or 0)
    slot = (readings.get("routine_rates") or {}).get("classes")
    stage_docs: Mapping[str, Any] | None = None
    if readings.get("venue") == EFINAL:
        # r9: like for like; a missing read fails closed (never r8's x N)
        got_stage = readings.get("DEG", {}).get("stage_documents")
        stage_docs = got_stage if isinstance(got_stage, Mapping) else {}
    ceiling = routine_ceiling(key, n_docs, slot if isinstance(slot, Mapping) else None, stage_docs)
    if ceiling < 0 or n_rows > ceiling:
        return False
    if key in ROUTINE_DEG_REASON_RULE:  # r8 B2: EVERY bracket row's reason in the closed vocabulary
        rc = readings.get("DEG", {}).get("reason_check", {}).get(key)
        if (
            not isinstance(rc, Mapping)
            or type(rc.get("rows")) is not int
            or type(rc.get("nonconforming")) is not int
            or rc["rows"] != n_rows
            or rc["nonconforming"] != 0
        ):
            return False
    if key in ROUTINE_DEG_SIZE:
        size = readings.get("DEG", {}).get("event_size", {}).get(key)
        if not isinstance(size, Mapping) or not size or set(size) - set(ROUTINE_DEG_SIZE[key]):
            return False  # r4 V1: no size read is never a pass
        for basis, got in size.items():  # r5 W2: EVERY basis that has data must be under its line
            if not isinstance(got, Mapping) or not {"num", "den", "malformed"} <= set(got):
                return False  # r5 M4: a basis entry without its counts
            num, den, bad = (int(got.get(k, 0) or 0) for k in ("num", "den", "malformed"))
            if bad or num < 0 or den < 0:
                return False  # r4 V1 (d), r5 M3 / M4: fails closed
            if num and not den:
                return False
            if den and num / den > ROUTINE_DEG_SIZE[key][basis][2]:
                return False
    return True


def floors(
    readings: Mapping[str, Any],
    secf_reading: Mapping[str, Any],
    lev_start: Mapping[str, Any],
    lev_t0: Mapping[str, Any],
    state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What the tool outputs fix: per tool-fed row its floor reading and items, and the seeded R-ANY findings.

    r9: the venue is the READINGS' (``venue``: efinal, absent = esmoke). At the e-Final the owed reads are
    OWED_EFINAL, ``state``'s MEM / UNITS arms feed R-MEM / R-UNITS (an absent arm is ``<arm>:unread``, NO_READING),
    and a secf made for another venue is ``secf.venue_differs_from_read`` (NO_READING on R-SECF)."""
    venue = EFINAL if readings.get("venue") == EFINAL else ESMOKE
    owed_map = OWED_EFINAL if venue == EFINAL else OWED
    rows: dict[str, dict[str, Any]] = {}

    def add(row: str, item: str, reading: str) -> None:
        r = rows.setdefault(row, {"reading": PASS, "items": {}})
        if reading != PASS:
            r["items"][item] = reading
        if RANK[reading] > RANK[r["reading"]]:
            r["reading"] = reading

    for a, row in ARM_TO_ROW.items():
        got = readings.get(a)
        if not isinstance(got, Mapping):
            add(row, f"{a}:unread", NO_READING)
            continue
        rows.setdefault(row, {"reading": PASS, "items": {}})
        for cls, v in got.get("classes", {}).items():
            add(row, f"{a}.{cls}", v["reading"])
        add(row, f"{a}:arm", got["reading"])
    kit = readings.get("KIT")
    if isinstance(kit, Mapping) and kit.get("reading") != PASS:
        for cls, v in kit.get("classes", {}).items():
            add(KIT_ROW, f"KIT.{cls}", v["reading"])
        add(KIT_ROW, "KIT:arm", str(kit.get("reading")))
    rows.setdefault("R-SECF", {"reading": PASS, "items": {}})
    for item, reading in secf_reading.get("items", {}).items():
        add("R-SECF", item, reading)
    add("R-SECF", "secf:arm", secf_reading["reading"])
    if (EFINAL if secf_reading.get("venue") == EFINAL else ESMOKE) != venue:
        add("R-SECF", "secf.venue_differs_from_read", NO_READING)
    if venue == EFINAL:
        for a, row in STATE_ARM_TO_ROW.items():
            got = (state or {}).get(a)
            if not isinstance(got, Mapping):
                add(row, f"{a}:unread", NO_READING)
                continue
            rows.setdefault(row, {"reading": PASS, "items": {}})
            for cls, v in got.get("classes", {}).items():
                add(row, f"{a}.{cls}", v["reading"])
            add(row, f"{a}:arm", got["reading"])
        if isinstance(state, Mapping):
            # `state` is bound to the read and to the secf it sits beside (the pattern of
            # lev.*_levers_differ_from_read): the GO's site list it judged the recorder by must be the one `read`
            # was given, and the scorecard it read HV's unit entries from must be the one `secf` hashed
            st_sites = (state.get("go_arguments") or {}).get("record_sites")
            if st_sites != (readings.get("go_arguments") or {}).get("record_sites"):
                add("R-UNITS", "state.record_sites_differ_from_read", NO_READING)
            st_card = (state.get("inputs_sha256") or {}).get("scorecard")
            if st_card != secf_reading.get("scorecard_sha256"):
                add("R-UNITS", "state.scorecard_differs_from_secf", NO_READING)
    rows.setdefault("R-LEV", {"reading": PASS, "items": {}})
    for label, lv in (("start", lev_start), ("t0", lev_t0)):
        add("R-LEV", f"lev.{label}", lv["reading"])
    if lev_start.get("values") != lev_t0.get("values"):
        add("R-LEV", "lev.start_t0_differ", DEFECT)
    if lev_start.get("tree_head") != lev_t0.get("tree_head"):
        add("R-LEV", "lev.tree_head_differs", DEFECT)
    # r8 m1 (REVIEW-card8-fable, D-677): the lever list `read` sampled d3 with must be the one `lev` read
    read_levers = (readings.get("inputs_sha256") or {}).get("levers")
    for label, lv in (("start", lev_start), ("t0", lev_t0)):
        if read_levers != lv.get("levers_sha256"):
            add("R-D3", f"lev.{label}_levers_differ_from_read", NO_READING)
    for row in rows.values():
        row["items"] = {k: v for k, v in sorted(row["items"].items()) if not k.endswith(":arm")}
    for row, r in rows.items():
        r["owed"] = list(owed_map.get(row, ()))
    routine_evidence = ROUTINE_DEG_EVIDENCE_EFINAL if venue == EFINAL else ROUTINE_DEG_EVIDENCE
    findings = (
        [
            (
                {
                    "id": f"DEG:{k}",
                    "severity": "MINOR",
                    "disposition": "filed_lesser",
                    "evidence": routine_evidence,
                }
                if routine_prefill(readings, k, n)
                else {"id": f"DEG:{k}", "severity": None, "disposition": "open", "evidence": ""}
            )
            for k, n in sorted(readings.get("DEG", {}).get("by_class_severity", {}).items())
        ]
        + [
            {"id": f"SECF-REPORT:{rid}", "severity": None, "disposition": "open", "evidence": ""}
            for rid in secf_reading.get("report_findings", [])
        ]
        + [
            # r7.1 M1 (ii): a report row UNKNOWN at every venue by a ruling / for want of a standing writer: pre-filled
            {
                "id": f"SECF-REPORT:{rid}",
                "severity": "MINOR",
                "disposition": "filed_lesser",
                "evidence": RULED_UNKNOWN_REPORT[rid],
            }
            for rid in secf_reading.get("ruled_unknown", [])
            if rid in RULED_UNKNOWN_REPORT
        ]
    )
    return {"rows": rows, "findings": findings, "not_exercised": not_exercised(readings)}


def not_exercised(readings: Mapping[str, Any]) -> list[str]:
    """r8 (card 5.1): the R-D3 sites read NOT EXERCISED, as ``R-D3/<site>`` (from the re-read readings, never the
    sheet)."""
    d3 = readings.get("D3")
    got = d3.get("d3_not_exercised") if isinstance(d3, Mapping) else None
    return [f"R-D3/{s}" for s in sorted(got)] if isinstance(got, list) else []


def draft_sheet(
    readings: Mapping[str, Any],
    secf_reading: Mapping[str, Any],
    lev_start: Mapping[str, Any],
    lev_t0: Mapping[str, Any],
    inputs: Mapping[str, str],
    state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The draft sheet: tool-fed rows at their floor with their items (each item open unless PASS) and the reads
    they still owe; every other row NO_READING / open; R-ANY findings seeded with no severity. r9: ``state`` (the
    e-Final's fifth tool output) feeds R-MEM and R-UNITS, and its figures are listed in the REPORT section."""
    fl = floors(readings, secf_reading, lev_start, lev_t0, state)
    rows: dict[str, dict[str, Any]] = {}
    for r in CARD_ROWS:
        if r in fl["rows"]:
            f = fl["rows"][r]
            rows[r] = {
                "reading": f["reading"],
                "disposition": "none" if f["reading"] == PASS and not f["items"] else "open",
                "evidence": f"esmoke_review_w10 outputs ({r})",
                "owed": {o: "" for o in f["owed"]},
                "items": {
                    k: {"reading": v, "disposition": "open", "evidence": ""}
                    for k, v in f["items"].items()
                },
            }
        else:
            rows[r] = {
                "reading": NO_READING,
                "disposition": "open",
                "evidence": "",
                "owed": {},
                "items": {},
            }
    report = [
        {
            "id": f"{a}.{cls}",
            "row": row,
            "n": v["n"],
            "reading_if_gated": v["reading"],
            "disposition": "open",
        }
        for a, row in sorted(REPORT_ARMS.items())
        if isinstance(readings.get(a), Mapping)
        for cls, v in sorted(readings[a].get("classes", {}).items())
    ] + [
        {
            "id": f"read:{x}",
            "row": row,
            "n": None,
            "reading_if_gated": "REPORT",
            "disposition": "open",
        }
        for row, xs in sorted(REPORT_READS.items())
        for x in xs
    ]
    # r8 B1: a NOT EXERCISED site is a PASS-class item (no sheet item, no disposition); never silent, so the REPORT
    # section lists it with both call sides and the documents in and out of the sample
    d3 = readings.get("D3") if isinstance(readings.get("D3"), Mapping) else {}
    for tok in fl["not_exercised"]:
        site = tok.split("/", 1)[1]
        sides = (d3.get("d3_sides") or {}).get(site) or {}
        report.append(
            {
                "id": f"D3.site_not_exercised.{site}",
                "row": "R-D3",
                "n": None,
                "reading_if_gated": "NOT_EXERCISED",
                "disposition": "open",
                "call_side_sampled": sides.get("call_side_sampled"),
                "call_side_all": sides.get("call_side_all"),
                "sampled_out": sides.get("sampled_out"),
                "call_documents": sides.get("call_documents"),
                "resolved_documents": sides.get("resolved_documents"),
            }
        )
    # n4 (D-677): the kit's own line (R-DRAIN), clean or not, with its counts as the controller's evidence key
    kit = readings.get("KIT")
    if isinstance(kit, Mapping):
        report.append(
            {
                "id": "KIT.kit_documents",
                "row": KIT_ROW,
                "n": kit.get("kit_documents_found"),
                "reading_if_gated": kit.get("reading"),
                "disposition": "open",
                "kit_documents_expected": kit.get("kit_documents_expected"),
                "quarantined_encoding_on_path": kit.get("quarantined_encoding_on_path"),
                "off_path_by_reason": kit.get("off_path_by_reason"),
            }
        )
    # OI-1088 (1) / (6): R-SECF's two report-only lines, listed when they carry something (never a class, never an item)
    l5 = secf_reading.get("l5_population")
    prereg = l5.get("held_preregistered") if isinstance(l5, Mapping) else None
    if isinstance(prereg, list) and prereg:
        report.append(
            {
                "id": "SECF.l5_held_preregistered",
                "row": "R-SECF",
                "n": len(prereg),
                "reading_if_gated": "REPORT",
                "disposition": "open",
                "lines": list(prereg),
                "rule": "a HELD document's failing line left out of L5's held failures: flagged by the scorer AND a"
                " pair owner R-109-11 ruled expected (L5_RULED_EXPECTED)",
            }
        )
    hv = secf_reading.get("hv_branch")
    if isinstance(hv, Mapping) and hv.get("deviation") is True:
        report.append(
            {
                "id": "SECF.hv_deviation_branch",
                "row": "R-SECF",
                "n": hv.get("health_snapshot_rows"),
                "reading_if_gated": "REPORT",
                "disposition": "open",
                "branch": hv.get("branch"),
                "rule": "HV was read on the scorer's pre-registered extra-prior-snapshot branch (a health snapshot"
                " between the reset and S1, e.g. km-health.timer inside the drain): its widened allowed set applies",
            }
        )
    # r9: the [DS] figures the card NAMES in R-MEM's / R-UNITS' evidence (swap, pressure, MemAvailable, the epochs'
    # unit counts, the three HV entries): listed, never a class
    if readings.get("venue") == EFINAL and isinstance(state, Mapping):
        for a, row in sorted(STATE_ARM_TO_ROW.items()):
            got = state.get(a)
            if isinstance(got, Mapping):
                report.append(
                    {
                        "id": f"STATE.{a}",
                        "row": row,
                        "n": got.get("n"),
                        "reading_if_gated": got.get("reading"),
                        "disposition": "open",
                        "figures": got.get("figures"),
                    }
                )
    return {
        "inputs": dict(inputs),
        "tool_sha256": TOOL_SHA256,
        "rows": rows,
        "findings": fl["findings"],
        "report": report,  # r4 (R-143-38): listed for the controller; decide never reads it
    }


def _resolved(rid: str, reading: str, disp: str) -> bool:
    if reading == PASS:
        return True
    if reading == NO_READING and disp == "owner_accepted_gap":
        return rid in GAP_ROWS
    if rid == "R-X":
        return disp == "reread_pass"
    return disp in RESOLVES[reading]


def decide(sheet: Mapping[str, Any], floor: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The outcome rule (card section 5). Refuses (Refused) a sheet out of vocabulary, without an evidence key, with
    an unset severity, or better than its tool floor; else FAIL / NO_READING / PASS."""
    rows = sheet.get("rows")
    if not isinstance(rows, Mapping) or set(rows) != set(CARD_ROWS):
        got = set(rows) if isinstance(rows, Mapping) else set()
        raise Refused(
            f"row set != card rows: missing {sorted(set(CARD_ROWS) - got)}, extra {sorted(got - set(CARD_ROWS))}"
        )
    if "findings" not in sheet or not isinstance(sheet["findings"], list):
        raise Refused("the sheet has no findings list")
    fail: list[str] = []
    noread: list[str] = []
    for rid in sorted(rows):
        r = rows[rid]
        reading, disp = r.get("reading"), r.get("disposition", "none")
        if reading not in READINGS or disp not in DISPOSITIONS:
            raise Refused(
                f"{rid}: reading {reading!r} / disposition {disp!r} not in the card's vocabulary"
            )
        if reading == PASS and disp not in RESOLVES[PASS]:
            raise Refused(f"{rid}: a PASS row carries disposition {disp!r}")
        if not str(r.get("evidence") or "").strip():
            raise Refused(f"{rid}: no evidence key")
        items = r.get("items") or {}
        for iid, it in items.items():
            if (
                it.get("reading") not in READINGS
                or it.get("disposition", "open") not in DISPOSITIONS
            ):
                raise Refused(f"{rid}/{iid}: item out of vocabulary")
            if (
                it.get("disposition", "open") not in ("open", "none")
                and not str(it.get("evidence") or "").strip()
            ):
                raise Refused(f"{rid}/{iid}: a disposition without an evidence key")
            if (
                rid == "R-D3"
                and it.get("reading") == DEFECT
                and it.get("disposition") == "owner_disposed"
            ):
                # r4 V7 (C3-7): a d3 DEFECT closes only by fixed_shown; an owner ruling that records nothing is put
                # to the owner as its own line, never filed inside the sheet
                raise Refused(f"{rid}/{iid}: a D3 DEFECT item cannot be owner_disposed")
        if rid == "R-D3" and reading == DEFECT and disp == "owner_disposed":
            raise Refused(f"{rid}: a D3 DEFECT row cannot be owner_disposed (r5 W3 (c))")
        owed = r.get("owed") or {}
        if not isinstance(owed, Mapping):
            raise Refused(f"{rid}: owed reads must map each read to its evidence key")
        if rid in REPORT_ONLY_ROWS and floor is not None and rid in floor["rows"]:
            # r5 W4 (a), D-614 / R-143-38: a Farsi line can never be entered to hold the verdict by hand
            if RANK[reading] > RANK[floor["rows"][rid]["reading"]] or owed:
                raise Refused(f"{rid}: only the tool's config items may hold this row (R-143-38)")
        if floor is not None and rid in floor["rows"]:
            f = floor["rows"][rid]
            gone = sorted(set(f.get("owed", ())) - set(owed))
            if gone:
                raise Refused(f"{rid}: the floor's owed reads {gone} are missing from the sheet")
            if RANK[reading] < RANK[f["reading"]]:
                raise Refused(
                    f"{rid}: reading {reading} is better than the tool floor {f['reading']}"
                )
            for iid, fr in f["items"].items():
                it = items.get(iid)
                if it is None or RANK[it["reading"]] < RANK[fr]:
                    raise Refused(f"{rid}/{iid}: the tool's item {fr} is missing or lifted")
        if not CARD_ROWS[rid]:
            continue
        open_items = [
            (iid, it["reading"])
            for iid, it in items.items()
            if not _resolved(rid, it["reading"], it.get("disposition", "open"))
        ]
        for o, ev in owed.items():
            if not str(ev or "").strip():  # r1 S3: an owed read clears only by its evidence key
                noread.append(f"{rid}:owed:{o}")
        worst_item = max(
            (it["reading"] for it in items.values()), key=RANK.__getitem__, default=PASS
        )
        for iid, ir in open_items:
            (noread if ir == NO_READING else fail).append(f"{rid}/{iid}")
        # the row's own reading needs its own disposition when it is worse than every item (a read beyond the tool)
        if RANK[reading] > RANK[worst_item] and not _resolved(rid, reading, disp):
            (noread if reading == NO_READING else fail).append(rid)
    if floor is not None:
        missing = sorted(
            {f["id"] for f in floor["findings"]} - {f.get("id") for f in sheet["findings"]}
        )
        if missing:  # r1 S2: a seeded finding cannot be deleted from the sheet
            raise Refused(f"the floor's findings {missing} are missing from the sheet")
    for i, f in enumerate(sheet["findings"]):
        sev, disp = f.get("severity"), f.get("disposition", "open")
        fid = str(f.get("id", i))
        if (
            fid.startswith("DEG:")
            and fid.endswith("|fail")
            and sev not in BLOCKING_SEVERITIES
            and not str(f.get("downgrade_evidence") or "").strip()
        ):
            raise Refused(
                f"finding {fid}: a fail-severity class below MAJOR needs its downgrade_evidence"
            )
        if sev not in SEVERITIES:
            raise Refused(f"finding {f.get('id', i)}: severity unset or out of vocabulary")
        if disp not in DISPOSITIONS:
            raise Refused(f"finding {f.get('id', i)}: disposition {disp!r} out of vocabulary")
        if disp != "open" and not str(f.get("evidence") or "").strip():
            raise Refused(f"finding {f.get('id', i)}: a disposition without an evidence key")
        ok = (
            disp in ("fixed_shown", "owner_disposed")
            if sev in BLOCKING_SEVERITIES
            else disp in LESSER_RESOLVE
        )
        if not ok:
            fail.append(f"R-ANY:{f.get('id', i)}")
    verdict = "FAIL" if fail else (NO_READING if noread else PASS)
    return {
        "verdict": verdict,
        "unresolved_fail": fail,
        "unresolved_no_reading": noread,
        # r8 (card 5.1): carried at EVERY verdict, from the floor (the re-read tool outputs), never the sheet
        "not_exercised": list((floor or {}).get("not_exercised") or []),
    }


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str)


# ------------------------------------------------------------------------------------------------- CLI
def _local_only(path: Path) -> Path:
    if "local-only" not in path.resolve().parts:
        raise Refused(f"REFUSED: {path} is not under a local-only directory (LANE.09)")
    return path


def _dsn() -> str:
    dsn = os.environ.get("KM_DATABASE_URL", "")
    if not dsn:
        raise Refused("KM_DATABASE_URL unset")
    return dsn


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read")
    r.add_argument("--expect-database", required=True)
    r.add_argument(
        "--venue",
        choices=VENUES,
        default=ESMOKE,
        help="r9: efinal = the e-Final form (the population is EVERY row of --manifest; no --sample)",
    )
    r.add_argument("--sample", type=Path, default=None, help="the pinned P0a sample (esmoke only)")
    r.add_argument("--expect-sample-sha256", default=None)
    r.add_argument("--stay-whole", type=Path, required=True)
    r.add_argument("--expect-stay-whole-sha256", required=True)
    r.add_argument("--manifest", type=Path, required=True, help="the pinned list (its scan rows)")
    r.add_argument("--expect-manifest-sha256", required=True)
    r.add_argument(
        "--since", required=True, help="bracket start (ISO, the reset-1 census epoch's ts)"
    )
    r.add_argument(
        "--since-audit-id", type=int, required=True, help="the reset-1 census epoch audit id"
    )
    r.add_argument("--expect-attachments", type=int, required=True)
    r.add_argument("--km-toml", type=Path, required=True, help="the DEPLOYED km.toml")
    r.add_argument(
        "--expect-record-sites",
        required=True,
        help="the GO D-row's d3 recording sites, comma-separated ('' = none, itself a DEFECT under R-143-11)",
    )
    r.add_argument(
        "--expect-pin-digest", required=True, help="the GO's [decide.pin] digest (GO D-row)"
    )
    r.add_argument(
        "--expect-languages",
        required=True,
        help="the GO's [languages].active, comma-separated: the d3 answer vocabulary (r2 T6 (d))",
    )
    r.add_argument(
        "--derived-dir",
        type=Path,
        default=None,
        help="OI-1059: asserted against --km-toml's [paths].derived (the default); a different directory REFUSES",
    )
    r.add_argument("--inv01-scope", choices=("store", "population"), default="store")
    r.add_argument(
        "--expect-levers",
        type=Path,
        required=True,
        help="r8 B1: the GO's lever list (the file `lev` reads): the d3 sample's shares and seed",
    )
    r.add_argument("--expect-levers-sha256", required=True)
    r.add_argument(
        "--kit-docs-made",
        type=Path,
        default=None,
        help="r8 B5: the marker kit's <run root>/docs.made; its two documents are set apart by sha256",
    )
    r.add_argument(
        "--routine-rates",
        type=Path,
        default=None,
        help="r8 B2: SLOT C8-4's rates of the two OI-1062 classes (absent: both UNSET)",
    )
    r.add_argument("--expect-routine-rates-sha256", default=None)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--keys-out", type=Path, required=True)
    lv = sub.add_parser("lev")
    lv.add_argument("--expect-database", required=True)
    lv.add_argument("--km-toml", type=Path, required=True)
    lv.add_argument("--expect-levers", type=Path, required=True)
    lv.add_argument("--expect-levers-sha256", required=True)
    lv.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("secf")
    s.add_argument("--scorecard", type=Path)
    s.add_argument("--scorer-rc", type=int, required=True)
    s.add_argument(
        "--venue",
        choices=VENUES,
        default=ESMOKE,
        help="r9: efinal = the e-Final form (L5's population is the full list: --manifest)",
    )
    s.add_argument("--manifest", type=Path, help="with --venue efinal: the pinned promoted list")
    s.add_argument("--expect-manifest-sha256")
    s.add_argument("--registry", type=Path, required=True)
    s.add_argument("--expect-registry-sha256", required=True)
    s.add_argument(
        "--subset", type=Path, help="r7 F7: a P3 subset leg's declared subset file (rehearsal only)"
    )
    s.add_argument("--expect-subset-sha256")
    s.add_argument(
        "--readings",
        type=Path,
        help="with --subset / --clone-leg: the leg's own readings.json (r7.1 m1)",
    )
    s.add_argument(
        "--sample", type=Path, help="with --subset: the pinned sample the subset is drawn from"
    )
    s.add_argument("--expect-sample-sha256")
    s.add_argument(
        "--clone-leg",
        action="store_true",
        help="r7 F8: the scored store is a clone pair (no timers)",
    )
    s.add_argument("--out", type=Path, required=True)
    st = sub.add_parser("state")
    st.add_argument(
        "--ds-index",
        type=Path,
        required=True,
        help="<run root>/ds-index.txt: one '<start|wake|t0> <folder>' line per [DS] sample (RUNBOOK-STOREP r16)",
    )
    st.add_argument("--scorecard", type=Path, help="f-scorecard.json: row HV's three unit entries")
    st.add_argument(
        "--expect-record-sites",
        required=True,
        help="the GO D-row's d3 recording sites, comma-separated ('' = none): the recorder is expected active"
        " exactly when the list is non-empty",
    )
    st.add_argument("--out", type=Path, required=True)
    rt = sub.add_parser("rates")
    rt.add_argument("--expect-database", required=True)
    rt.add_argument("--since", required=True, help="the reference bracket's start (ISO)")
    rt.add_argument(
        "--until", default=None, help="the reference bracket's end (ISO; default: open)"
    )
    rt.add_argument("--kit-docs-made", type=Path, default=None)
    rt.add_argument(
        "--out", type=Path, required=True, help="the routine-rates file (SLOT C9-5's form)"
    )
    rt.add_argument(
        "--record-out", type=Path, required=True, help="the reference record (counts only)"
    )
    sh = sub.add_parser("sheet")
    for p in (sh,):
        p.add_argument("--readings", type=Path, required=True)
        p.add_argument("--secf", type=Path, required=True)
        p.add_argument("--lev-start", type=Path, required=True)
        p.add_argument("--lev-t0", type=Path, required=True)
        p.add_argument(
            "--state", type=Path, help="r9: the `state` output (required at the e-Final)"
        )
    sh.add_argument("--out", type=Path, required=True)
    d = sub.add_parser("decide")
    d.add_argument("--sheet", type=Path, required=True)
    d.add_argument("--readings", type=Path, required=True)
    d.add_argument("--secf", type=Path, required=True)
    d.add_argument("--lev-start", type=Path, required=True)
    d.add_argument("--lev-t0", type=Path, required=True)
    d.add_argument("--state", type=Path, help="r9: the `state` output (required at the e-Final)")
    d.add_argument(
        "--rehearsal",
        action="store_true",
        help="r7: accept a subset / clone-leg secf reading (P3 legs only)",
    )
    a = ap.parse_args(argv)
    try:
        return _run(a)
    except Refused as exc:
        print(f"ESMOKE {a.cmd.upper()} {exc.msg}")
        return 2


REHEARSAL_DB = re.compile(r"^km_(clone|test)_[a-z0-9_]+$")


def _rehearsal_database(readings: Mapping[str, Any]) -> None:
    """r7.1 m1: a rehearsal form reads a CLONE / lane test database, never km or km_personal."""
    db = str(readings.get("database") or "")
    if not REHEARSAL_DB.fullmatch(db) or db.endswith(("_pers", "_personal")):
        raise Refused(
            f"REFUSED: a rehearsal form needs a clone database's readings (database {db!r})"
        )


def _inputs(a: argparse.Namespace) -> dict[str, str]:
    out = {k: sha256_file(getattr(a, k)) for k in ("readings", "secf", "lev_start", "lev_t0")}
    if getattr(a, "state", None) is not None:  # r9: the e-Final's fifth output, bound like the four
        out["state"] = sha256_file(a.state)
    return out


def _state_for(a: argparse.Namespace, readings: Mapping[str, Any]) -> dict[str, Any] | None:
    """r9: ``--state`` goes with the e-Final venue and only with it (the venue is the readings')."""
    efinal = readings.get("venue") == EFINAL
    if efinal and a.state is None:
        raise Refused(
            "REFUSED: the readings are the e-Final's: --state (the `state` output) is required"
        )
    if not efinal and a.state is not None:
        raise Refused(
            "REFUSED: --state belongs to the e-Final venue; these readings are the e-Smoke form's"
        )
    if a.state is None:
        return None
    st = _load_json(a.state)
    if not isinstance(st, Mapping) or st.get("venue") != EFINAL:
        raise Refused("REFUSED: --state is not a `state` output")
    return dict(st)


def _run(a: argparse.Namespace) -> int:
    if a.cmd == "read":
        _local_only(a.keys_out)
        if a.venue == EFINAL:
            if a.sample is not None or a.expect_sample_sha256 is not None:
                raise Refused(
                    "REFUSED: --venue efinal reads the FULL LIST (--manifest): it takes no --sample"
                )
            sample = load_full_list(a.manifest, a.expect_manifest_sha256)
        else:
            if a.sample is None or a.expect_sample_sha256 is None:
                raise Refused(
                    "REFUSED: --sample and --expect-sample-sha256 are required (the e-Smoke form; the e-Final"
                    " form is --venue efinal)"
                )
            sample = load_sample(a.sample, a.expect_sample_sha256)
        stay = load_shalist(a.stay_whole, a.expect_stay_whole_sha256)
        scans = load_scan_shas(a.manifest, a.expect_manifest_sha256)
        scan_pages = load_scan_pages(a.manifest, a.expect_manifest_sha256)
        go_sites = parse_sites(a.expect_record_sites)
        languages = [x.strip() for x in a.expect_languages.split(",") if x.strip()]
        if not languages:
            raise Refused("REFUSED: --expect-languages is empty")
        go_levers = json.loads(_pinned(a.expect_levers, a.expect_levers_sha256, "lever list"))
        if not isinstance(go_levers, Mapping):
            raise Refused("REFUSED: the lever list is not a JSON object")
        d3_seed, d3_shares = d3_sample_levers(go_levers, go_sites)
        kit = load_kit_docs(a.kit_docs_made) if a.kit_docs_made is not None else None
        if kit is not None and set(kit) & {r["sha256"] for r in sample}:
            raise Refused("REFUSED: a kit document is in the pinned sample")
        if (a.routine_rates is None) != (a.expect_routine_rates_sha256 is None):
            raise Refused("REFUSED: --routine-rates and --expect-routine-rates-sha256 go together")
        rates = (
            load_routine_rates(a.routine_rates, a.expect_routine_rates_sha256)
            if a.routine_rates is not None
            else None
        )
        with read_only(_dsn(), a.expect_database) as conn:
            readings, keys = read_store(
                conn,
                sample,
                since_ts=a.since,
                since_audit_id=a.since_audit_id,
                derived_dir=derived_root(a.km_toml, a.derived_dir),
                expect_attachments=a.expect_attachments,
                expected_sites=go_sites,
                deployed_sites=record_sites(a.km_toml),
                expect_pin=a.expect_pin_digest,
                languages=languages,
                stay_whole=stay,
                scan_shas=scans,
                scan_pages=scan_pages,
                deployed_languages=deployed_languages(a.km_toml),
                inv01_scope=a.inv01_scope,
                kit_shas=kit,
                d3_seed=d3_seed,
                d3_shares=d3_shares,
                venue=a.venue,
            )
        if a.venue == EFINAL:
            # r9: written at the e-Final only (absent = the e-Smoke form, byte for byte)
            readings["venue"] = EFINAL
            readings["population_source"] = {
                "source": "full-list",
                "manifest_sha256": a.expect_manifest_sha256,
                "rows": len(sample),
            }
        # r8 B2: bound into readings.json, so `sheet` and `decide` read the same values
        if rates is not None:
            readings["routine_rates"] = {"sha256": a.expect_routine_rates_sha256, "classes": rates}
        readings["database"] = a.expect_database
        readings["sample_sha256"] = a.expect_sample_sha256
        readings["tool_sha256"] = TOOL_SHA256
        readings["go_arguments"] = {  # r2 T6 (c): the owed reads compare these with the GO D-row
            "record_sites": go_sites,
            "pin_digest": a.expect_pin_digest,
            "languages": languages,
        }
        readings["inputs_sha256"] = {
            "stay_whole": a.expect_stay_whole_sha256,
            "manifest": a.expect_manifest_sha256,
            "km_toml": sha256_file(a.km_toml),
            "levers": a.expect_levers_sha256,
            "kit_docs_made": sha256_file(a.kit_docs_made) if a.kit_docs_made is not None else None,
            "routine_rates": a.expect_routine_rates_sha256,
        }
        a.out.write_text(json.dumps(readings, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        a.keys_out.write_text(json.dumps(keys, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        line = " ".join(
            f"{k}={v['reading']}"
            for k, v in sorted(readings.items())
            if isinstance(v, dict) and "reading" in v
        )
        print(
            f"ESMOKE_READ {line} readings_sha256={hashlib.sha256(canonical(readings).encode()).hexdigest()}"
        )
        return 0
    if a.cmd == "lev":
        expected = json.loads(_pinned(a.expect_levers, a.expect_levers_sha256, "lever list"))
        if not isinstance(expected, Mapping):
            raise Refused("REFUSED: the lever list is not a JSON object")
        # r8 m2 (D-677): the seed rule refuses at drain start, as `read` does at T0
        d3_sample_levers(expected)
        toml = tomllib.loads(a.km_toml.read_text(encoding="utf-8"))
        from km.common.config import effective_config

        with read_only(_dsn(), a.expect_database) as conn:
            values = lever_values(effective_config(conn, toml), sorted(expected))
        got = lev(values, expected)
        got["km_toml_sha256"] = sha256_file(a.km_toml)
        got["tree_head"] = tree_head()
        got["levers_sha256"] = a.expect_levers_sha256
        got["tool_sha256"] = TOOL_SHA256
        a.out.write_text(
            json.dumps(got, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
        )
        print(
            f"ESMOKE_LEV reading={got['reading']} levers={got['levers']} differ={','.join(got['differ']) or '-'}"
        )
        return 0
    if a.cmd == "state":
        index = read_ds_index(a.ds_index)
        card = _load_json(a.scorecard) if a.scorecard else None
        got = read_state(index, card, parse_sites(a.expect_record_sites))
        got["go_arguments"] = {"record_sites": parse_sites(a.expect_record_sites)}
        got["inputs_sha256"] = {
            "ds_index": sha256_file(a.ds_index),
            "scorecard": sha256_file(a.scorecard) if a.scorecard else None,
        }
        got["tool_sha256"] = TOOL_SHA256
        a.out.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        fig = got["MEM"]["figures"]
        print(
            f"ESMOKE_STATE MEM={got['MEM']['reading']} UNITS={got['UNITS']['reading']}"
            f" samples={fig['samples_complete']}/{fig['samples_listed']}"
            f" start={fig['start_at_utc'] or '-'} t0={fig['t0_at_utc'] or '-'}"
            f" pg_anon_plus_shmem_max_bytes={fig.get('pg_anon_plus_shmem_max_bytes', '-')}"
        )
        return 0
    if a.cmd == "rates":
        kit = load_kit_docs(a.kit_docs_made) if a.kit_docs_made is not None else None
        with read_only(_dsn(), a.expect_database) as conn:
            rates_file, record = read_rates(conn, a.since, a.until, kit)
        body = json.dumps(rates_file, indent=1, sort_keys=True) + "\n"
        a.out.write_text(body, encoding="utf-8")
        record["database"] = a.expect_database
        record["rates_file_sha256"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
        record["kit_docs_made_sha256"] = (
            sha256_file(a.kit_docs_made) if a.kit_docs_made is not None else None
        )
        record["tool_sha256"] = TOOL_SHA256
        a.record_out.write_text(
            json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        # the file just written is in the form `read` takes (else this refuses)
        load_routine_rates(a.out, record["rates_file_sha256"])
        line = " ".join(
            f"{k}={v['rows']}/{v['stage_documents']}" for k, v in sorted(record["classes"].items())
        )
        print(f"ESMOKE_RATES {line} rates_file_sha256={record['rates_file_sha256']}")
        return 0
    if a.cmd == "secf":
        reg = registry_rows(a.registry, a.expect_registry_sha256)
        card = _load_json(a.scorecard) if a.scorecard else None
        subset = None
        rdg: dict[str, Any] = {}
        if a.venue == EFINAL and (a.subset is not None or a.clone_leg or a.sample is not None):
            raise Refused(
                "REFUSED: --venue efinal takes no --sample / --subset / --clone-leg (its population is --manifest)"
            )
        if a.venue == EFINAL and not (a.manifest and a.expect_manifest_sha256):
            raise Refused(
                "REFUSED: --venue efinal needs --manifest and --expect-manifest-sha256 (the full list)"
            )
        if a.venue != EFINAL and (a.manifest is not None or a.expect_manifest_sha256):
            raise Refused("REFUSED: --manifest goes with --venue efinal")
        if a.subset is not None or a.clone_leg:
            # r7.1 m1: a rehearsal form is bound to the leg's own readings.json (a clone database, never km)
            if a.readings is None:
                raise Refused(
                    "REFUSED: --subset / --clone-leg need --readings (the leg's readings.json)"
                )
            rdg = _load_json(a.readings)
            _rehearsal_database(rdg)
        if a.subset is not None:
            if not (a.expect_subset_sha256 and a.sample and a.expect_sample_sha256):
                raise Refused(
                    "REFUSED: --subset needs --expect-subset-sha256, --sample and --expect-sample-sha256"
                )
            rows_s = load_sample(a.subset, a.expect_subset_sha256)
            pinned = {r["sha256"] for r in load_sample(a.sample, a.expect_sample_sha256)}
            got_s = [r["sha256"] for r in rows_s]
            if not got_s or len(set(got_s)) != len(got_s) or not set(got_s) < pinned:
                raise Refused(
                    "REFUSED: the subset must be a non-empty, duplicate-free, PROPER subset of the pinned sample"
                )
            pop = rdg.get("population") or {}
            if rdg.get("sample_sha256") != a.expect_subset_sha256 or pop.get("sample_rows") != len(
                got_s
            ):
                raise Refused(
                    "REFUSED: the readings.json was not read on this subset (sample_sha256 / sample_rows)"
                )
            k = (rdg.get("EML") or {}).get("attachments_expected")
            if not isinstance(k, int) or k < 0:
                raise Refused("REFUSED: the readings.json carries no EML.attachments_expected")
            subset = {
                "sha256": a.expect_subset_sha256,
                "n_expected": len(got_s) + k,  # derived from the read, never typed (r7.1 m1)
                "database": rdg.get("database"),
                "shas": sorted(got_s),
            }
        elif a.expect_subset_sha256:
            raise Refused("REFUSED: subset pins without --subset")
        population = None
        if subset is None and a.sample is not None:
            # r7.2 R2-M1: the e-Smoke form names its venue's pinned population (the P0a sample) for L5
            if not a.expect_sample_sha256:
                raise Refused("REFUSED: --sample needs --expect-sample-sha256")
            population = {
                "shas": sorted(r["sha256"] for r in load_sample(a.sample, a.expect_sample_sha256)),
                "source": "sample",
                "sha256": a.expect_sample_sha256,
            }
        elif subset is not None:
            subset = dict(subset, source="subset")
        if a.venue == EFINAL:
            # r9: the e-Final's pinned population is the WHOLE promoted list (L5 reads its ten documents there)
            population = {
                "shas": sorted(
                    r["sha256"] for r in load_full_list(a.manifest, a.expect_manifest_sha256)
                ),
                "source": "full-list",
                "sha256": a.expect_manifest_sha256,
            }
        got = secf(
            card,
            a.scorer_rc,
            reg,
            subset=subset,
            clone_leg=a.clone_leg,
            population=population,
            readings_database=rdg.get("database")
            if (a.subset is not None or a.clone_leg)
            else None,
        )
        got["registry_sha256"] = a.expect_registry_sha256
        got["scorecard_sha256"] = sha256_file(a.scorecard) if a.scorecard else None
        got["tool_sha256"] = TOOL_SHA256
        if a.venue == EFINAL:  # r9: written at the e-Final only
            got["venue"] = EFINAL
        a.out.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(secf_line(got, a.scorer_rc))
        return 0
    rd, sf, ls, lt = (
        _load_json(getattr(a, k)) for k in ("readings", "secf", "lev_start", "lev_t0")
    )
    st = _state_for(a, rd)
    if a.cmd == "sheet":
        a.out.write_text(
            json.dumps(draft_sheet(rd, sf, ls, lt, _inputs(a), st), indent=1, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        print(f"ESMOKE_SHEET draft -> {a.out}")
        return 0
    sheet = _load_json(a.sheet)
    if sheet.get("inputs") != _inputs(a):
        raise Refused("the sheet's inputs sha256 are not the tool outputs given")
    mode = sf.get("mode") or {"full": True}
    if not mode.get("full", True) and not a.rehearsal:
        # r7: a subset / clone-leg R-SECF reading never decides the e-Smoke itself
        raise Refused(
            "REFUSED: the secf reading is a subset / clone-leg form; give --rehearsal (a P3 leg only)"
        )
    if a.rehearsal:
        # r7.1 m1: --rehearsal decides only a clone database's leg, bound to the same read
        _rehearsal_database(rd)
        if mode.get("readings_database") not in (None, rd.get("database")):
            # r7.2 R2-n1: the secf was made on another clone's readings
            raise Refused("REFUSED: the secf reading was made on another database's readings")
        if not mode.get("full", True) and mode.get("readings_database") is None:
            raise Refused("REFUSED: a rehearsal secf that records no readings database")
        if mode.get("subset_sha256") is not None:
            pop = rd.get("population") or {}
            n = (pop.get("sample_rows") or 0) + (
                (rd.get("EML") or {}).get("attachments_expected") or 0
            )
            if (
                mode["subset_sha256"] != rd.get("sample_sha256")
                or mode.get("subset_n_expected") != n
            ):
                raise Refused(
                    "REFUSED: the secf subset is not the readings.json's sample (sha / N)"
                )
    got = decide(sheet, floors(rd, sf, ls, lt, st))
    print(
        f"ESMOKE_REVIEW verdict={got['verdict']} unresolved_fail={','.join(got['unresolved_fail']) or '-'}"
        f" unresolved_no_reading={','.join(got['unresolved_no_reading']) or '-'} sheet_sha256={sha256_file(a.sheet)}"
        f" tool_sha256={TOOL_SHA256} secf_mode={'full' if mode.get('full', True) else 'rehearsal'}"
        f" not_exercised={','.join(got['not_exercised']) or '-'}"
        + (" venue=efinal" if rd.get("venue") == EFINAL else "")
    )
    return {"PASS": 0, "FAIL": 3, NO_READING: 5}[got["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
