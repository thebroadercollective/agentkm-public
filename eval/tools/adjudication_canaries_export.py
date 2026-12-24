"""One-time canary export for the machine-adjudication plane (P4 §7 Leg E, Lane A).

Writes ``eval/gold/resolution/adjudication/canaries.jsonl`` — the labelled, out-of-band
population ``km adjudicate canary`` scores through the SAME pack → feature → verdict
pipeline as real items. The file is read by
:func:`km.claims.adjudication.canary.load_canaries`, so every row is emitted in that
module's exact shape (``canary_id`` / ``label`` ∈ {``same``, ``distinct``} / ``left`` /
``right`` / ``source`` / ``tags``) plus two non-load-bearing provenance keys
(``pair_key``, ``provenance``) that ``load_canaries`` ignores.

**Content-keyed, therefore reset-survivable (§3.4).** Every side carries its own evidence
snapshot (canonical name, aliases, identifiers, up to
:data:`CLAIMS_PER_SIDE` claim rows with their document ``sha256``), mirroring
``eval/tools/adjudication_gold_draw.py``. `entity_id` is recorded but explicitly
NON-DURABLE; `pair_key` is the durable id. Nothing here reads the DB at scoring time.

**READ-ONLY, OI-201 discipline.** Every DB touch is a point query keyed on a primary key
or an indexed column, bounded by ``LIMIT``; no vector column is read, and no
``GROUP BY``/``ORDER BY`` runs over one.

Populations (pre-registered, plan §7 bullet 1)
----------------------------------------------

**(a) ``eval/gold/resolution/pairs.jsonl`` — 146 synthetic labelled pairs.**
These are in the RESOLUTION-pair shape (``id``, ``a``/``b`` with
``surface``/``language``/``context``/``doc``, ``label``, ``trap``,
``language_pair``), NOT the canary side shape, so a conversion is required. **The mapping,
recorded here as the plan asks:**

===========================  =====================================================
resolution pair field        canary side field
===========================  =====================================================
``a.surface``                ``left.canonical_name``
``a.context``                the single ``left.claims[0].quote`` — the context line IS
                             the evidence a pack shows for that surface
``a.doc``                    ``left.claims[0].filename`` (a repo-relative synthetic
                             path; these fragments are not in the run manifest, so
                             ``doc_sha256`` is empty and the pair key falls back to
                             name+class+aliases)
``a.language``               ``tags`` (``lang:<pair>``), not a side field — the side
                             shape has no language slot
``label`` ``same``           ``same``
``label`` ``different``      ``distinct``  ← the ONE vocabulary difference
``trap``                     ``tags`` (``cross_script_twin`` / ``homonym`` /
                             ``alias_variant`` / ``plain``), propagated verbatim
===========================  =====================================================

``entity_type``/``entity_class``/``status`` are unknown for a synthetic pair, so each side
takes the neutral defaults ``unknown``/``instance``/``provisional`` **symmetrically** —
an asymmetric guess would hand the feature block a ``same_class``/``type_compatible``
signal the source data does not contain. ``claim_count`` is 1 (the one context line).

**(b) the OI-170 bind-ledger false-merge census + the OI-149 labelled 30-entity sample.**

* OI-170: ``docs/progress/session-24/oi170-root-cause.md`` §4.3 enumerates the census's
  divert events by ``km.audit_log`` id. Those ids are transcribed into
  :data:`OI170_CENSUS` and re-resolved against the live ledger, so the surfaces and target
  names come from the database rather than from a markdown transcription; the transcribed
  strings are only a cross-check (and the fallback if the row is gone). Each row becomes a
  ``distinct`` canary: LEFT = the target entity minus the wrongly-bound surface's claims,
  RIGHT = the surface that should have stayed separate, carrying exactly the claims it
  actually contributed (``km.claims.entity_surface``).
  Most absorbed surfaces contributed no claim row of their own (``entity_surface`` keeps
  the canonical form), so where the surface has no claims the RIGHT side carries a verbatim
  window of the chunk the bad bind actually read, tagged ``evidence_from_bind_chunk`` —
  a canary with an empty side measures the prompt's prior, not the pair.
  ``#27281 Class 158s → Class 158`` is
  DELIBERATELY EXCLUDED: §4.5 calls it one of the two "arguably benign notation
  duplicates", and a canary the report itself will not call distinct cannot be allowed to
  halt a campaign.
  **Four further census rows are transcribed but NOT SHIPPED** (``CensusRow.excluded``):
  ``#31971``, ``#35609``, ``#36290``, ``#37614`` are the rows whose *LEFT* side comes up
  empty — the target entity's every surviving claim carries the absorbed surface, so the
  entity the pair is supposed to defend has no evidence of its own and there is no
  bind-chunk fallback for it. By the same principle stated above, that pair measures the
  prompt's prior rather than the pair, and ``score_canaries`` never reads tags: ANY
  cross-replicate flip on it darkens the gate (§7 halt rule). They stay in
  :data:`OI170_CENSUS` — the census is 28 and pinned — and ship again once backfilled.
* OI-149: the 30-entity two-surface sample
  (``eval/reports/session-29/lane-e/oi149-sample.json``) with the labels transcribed in
  ``eval/tools/oi149_disambiguator_replay.py:OI149_LABELS`` (imported, not re-transcribed).
  ``false_bind`` → ``distinct``; ``synonym`` → ``same``. **``extraction_variant`` (6 of the
  30) is EXCLUDED**: that label names an extraction artifact ("Appendix A", "All teams"),
  not an identity verdict, so neither ``same`` nor ``distinct`` is defensible for it and a
  guessed label on a gate population is worse than a smaller gate population.

**(c) the W2 planted twins from the run worldspec (``eval/synthetic-run/worldspec-w2.json``)
— TRUE-same labels.** The 24 ``cross_script_twin`` anomalies each name one entity that is
authored in Latin script and appears under a Cyrillic alias. The canary splits it back into
the two provisional sides a resolver sees: LEFT = the Latin canonical + its Latin aliases +
its EN facts, RIGHT = the Cyrillic alias as canonical + its Cyrillic aliases + its RU facts,
labelled ``same``. Facts become claims (``attribute`` → ``attribute_surface``, ``value_raw``,
``docs[0]`` → ``filename``), and ``doc_sha256`` is looked up in
``eval/synthetic-run/manifest-generated.json`` **and** in ``eval/real/corpus/manifest.json``
(the sha256 authority for the rendered binaries, whose ``render/<dir>/<file>`` paths are
matched on the ``<dir>/<file>`` tail) so these rows are content-keyed too. Two
entities have facts in one language only (``an-f5-019``, ``an-f5-023``); their empty side is
emitted, tagged ``side_evidence_missing``, and **deliberately KEPT** — unlike the OI-170
empty-LEFT rows above, a transliteration TRUE-same pair's actual evidence IS the
name/alias correspondence across scripts, which both sides carry in full; the claim rows
are corroboration, not the signal. Nothing is fabricated to fill them.
The worldspec's ``homonym`` (14) and ``alias_variant`` (10) anomalies are ALSO clean
TRUE-distinct pairs, but the plan pre-registers (c) as the planted-twin/TRUE-same
population only; they are left for a later, separately-reviewed extension.

Nothing is fabricated: when a (b) row cannot be resolved live, it is still emitted from the
report's recorded evidence and tagged ``content_key_unresolved``.

Two recorded caveats about the emitted fields
---------------------------------------------

* **``pair_key`` is NOT unique in this file, by construction.** The synthetic (a) sides have
  no ``doc_sha256`` (their fragments are outside the run manifest), so a side key degenerates
  to name + class + aliases; three synthetic groups (the Mercury / Atlas / Orion pairs, which
  reuse the same two surfaces across differently-labelled context lines) therefore collide —
  **including across OPPOSITE labels**. Scoring is keyed on ``canary_id``, which is unique, so
  nothing in the canary path is corrupted; but **any future join that keys this file by
  ``pair_key`` is wrong** and must key on ``canary_id`` instead.
* **``left.claim_count`` on the OI-170 rows is cosmetically low.** It is
  ``entities.claim_count`` minus the absorbed surface's live claim count, and the former
  counts superseded rows while the latter does not, so the subtraction can skew by a few.
  It is display metadata (``combined_claims`` in the feature block); no verdict rule reads it.

Usage::

    python eval/tools/adjudication_canaries_export.py            # writes the default path
    python eval/tools/adjudication_canaries_export.py --no-db    # recorded evidence only
    python eval/tools/adjudication_canaries_export.py --dry-run  # counts, writes nothing
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlalchemy as sa

# `eval/tools` is on the pyright/pytest extraPath, so the bare-name import resolves. The
# OI-149 labels are IMPORTED rather than re-transcribed: two copies of a hand-transcribed
# label table is exactly how a gold set silently forks from the experiment that made it.
from oi149_disambiguator_replay import OI149_LABELS  # noqa: E402

from km.claims.adjudication.pair_key import pair_key_from_sides
from km.claims.decide import designator_veto_reason

REPO = Path(__file__).resolve().parents[2]

SYNTHETIC_PAIRS = REPO / "eval/gold/resolution/pairs.jsonl"
WORLDSPEC_W2 = REPO / "eval/synthetic-run/worldspec-w2.json"
RUN_MANIFEST = REPO / "eval/synthetic-run/manifest-generated.json"
#: sha256 authority for the RENDERED binaries (pdf/docx/pptx) the worldspec facts cite.
CORPUS_MANIFEST = REPO / "eval/real/corpus/manifest.json"
OI149_SAMPLE = REPO / "eval/reports/session-29/lane-e/oi149-sample.json"
DEFAULT_OUT = REPO / "eval/gold/resolution/adjudication/canaries.jsonl"

#: Mirrors ``packs.CLAIM_SAMPLES_PER_SIDE`` / ``adjudication_gold_draw`` (§3.4 "up to 4").
CLAIMS_PER_SIDE = 4

LABEL_SAME = "same"
LABEL_DISTINCT = "distinct"

SOURCE_SYNTHETIC = "synthetic_pairs"
SOURCE_OI170 = "oi170_bind_census"
SOURCE_OI149 = "oi149_two_surface"
SOURCE_W2 = "worldspec_w2_twin"

#: Emitted when a (b) row could not be re-resolved against the live ledger and the row was
#: built from the report's recorded strings alone.
TAG_UNRESOLVED = "content_key_unresolved"
#: Emitted when one side legitimately has no evidence rows (never fabricated).
TAG_NO_EVIDENCE = "side_evidence_missing"
#: Emitted when a claim row shipped without a document sha256 (degraded content key).
TAG_DOC_KEY_MISSING = "doc_key_missing"

#: `label` vocabulary of `eval/gold/resolution/pairs.jsonl` → canary vocabulary.
_PAIR_LABELS = {"same": LABEL_SAME, "different": LABEL_DISTINCT, "distinct": LABEL_DISTINCT}


@dataclass(frozen=True)
class CensusRow:
    """One transcribed OI-170 §4.3 divert event: the audit id IS the content anchor."""

    audit_id: int
    surface: str
    target: str
    klass: str
    #: Transcribed and pinned, but NOT SHIPPED into `canaries.jsonl`. The census stays at 28
    #: whatever the export ships, so a future backfill re-enables the row instead of having
    #: to re-derive it from the report.
    excluded: bool = False
    #: Why, in one line — read at the next campaign, not now.
    excluded_reason: str = ""


#: Why the four empty-LEFT census rows are transcribed but not shipped.
EMPTY_LEFT_REASON = "empty LEFT side: the target entity's every surviving claim carries the absorbed surface, so LEFT has no evidence of its own and there is no bind-chunk fallback for it; an empty side measures the prompt's prior, not the pair (module docstring). Re-enable once backfilled."

#: OI-170 root cause §4.3, transcribed. `#27281 Class 158s -> Class 158` is deliberately
#: absent (§4.5 "arguably benign"). Five §4.3 rows abbreviate the target with an ellipsis in
#: the report; the live ledger supplies the full string, and the transcription below carries
#: the expanded form verified against `km.audit_log` on 2026-08-20.
OI170_CENSUS: tuple[CensusRow, ...] = (
    CensusRow(
        19802,
        "RUSSIAN OFFENSIVE CAMPAIGN ASSESSMENT, MARCH 6",
        "RUSSIAN OFFENSIVE CAMPAIGN ASSESSMENT, MARCH 7",
        "recurring",
    ),
    CensusRow(27906, "Renault 3.5 V10", "Renault 3.0 V10", "designator"),
    CensusRow(28790, "1990 Belgian Grand Prix", "1991 Belgian Grand Prix", "recurring"),
    CensusRow(28792, "1992 Belgian Grand Prix", "1991 Belgian Grand Prix", "recurring"),
    CensusRow(
        28803,
        "FIA Formula One World Championship 1991 season",
        "FIA Formula One World Championship 1994 season",
        "recurring",
    ),
    CensusRow(31323, "1994 European Grand Prix", "1997 European Grand Prix", "recurring"),
    CensusRow(31324, "1996 European Grand Prix", "1997 European Grand Prix", "recurring"),
    CensusRow(31327, "1999 European Grand Prix", "1997 European Grand Prix", "recurring"),
    CensusRow(
        31346,
        "FIA Formula One World Championship 1997 season",
        "FIA Formula One World Championship 1994 season",
        "recurring",
    ),
    CensusRow(
        31971,
        "Ford HBA4 3.5 V8",
        "Ford HB 3.5 V8",
        "designator",
        excluded=True,
        excluded_reason=EMPTY_LEFT_REASON,
    ),
    CensusRow(
        35100,
        "2004 FIA Formula One World Championship",
        "2002 FIA Formula One World Championship",
        "recurring",
    ),
    CensusRow(
        35609,
        "Mercedes-Benz 3.0 V10",
        "Mercedes-Benz 3.5 V10",
        "designator",
        excluded=True,
        excluded_reason=EMPTY_LEFT_REASON,
    ),
    CensusRow(
        36199,
        "2000 Formula One Sporting Regulations",
        "2004 Formula One Sporting Regulations",
        "recurring",
    ),
    CensusRow(
        36290,
        "Mercedes FO110J",
        "Mercedes FO110M",
        "designator",
        excluded=True,
        excluded_reason=EMPTY_LEFT_REASON,
    ),
    CensusRow(
        37614,
        "2018 Japanese Grand Prix",
        "2014 Japanese Grand Prix",
        "recurring",
        excluded=True,
        excluded_reason=EMPTY_LEFT_REASON,
    ),
    CensusRow(44828, "2025–2026 Dose 2 (Moderna)", "2025–2026 Dose 1 (Moderna)", "dose"),
    CensusRow(
        44830,
        "2025–2026 Dose 4 (Moderna [Spikevax], Novavax, or Pfizer-BioNTech)",
        "2025–2026 Dose 1 (Moderna [Spikevax], Novavax, or Pfizer-BioNTech)",
        "dose",
    ),
    CensusRow(
        44834,
        "2025–2026 Dose 3 (Moderna [Spikevax], Novavax, or Pfizer-BioNTech)",
        "2025–2026 Dose 1 (Moderna [Spikevax], Novavax, or Pfizer-BioNTech)",
        "dose",
    ),
    CensusRow(
        44835,
        "2025–2026 Dose 3 (Moderna [mNexspike])",
        "2025–2026 Dose 1 (Moderna [mNexspike])",
        "dose",
    ),
    CensusRow(
        56925, "NIST Special Publication 800-38C", "NIST Special Publication 800-38D", "standard"
    ),
    CensusRow(
        60095,
        "Advances in Cryptology – EUROCRYPT 2013",
        "Advances in Cryptology – EUROCRYPT 2014",
        "recurring",
    ),
    CensusRow(62320, "Kaltvind KV-880S reefer unit", "Kaltvind KV-880 reefer unit", "designator"),
    CensusRow(62753, "PKCS #1 version 2.0", "PKCS #1 version 2.1", "standard"),
    CensusRow(67662, "2025–2026 Dose 2 (Moderna)", "2025–2026 Dose 3 (Moderna)", "dose"),
    CensusRow(70365, "Advisory Circular AC 20-32B", "Advisory Circular AC 20-32A", "standard"),
    CensusRow(80746, "F92AT", "F92A", "designator"),
    CensusRow(80908, "FIA-Formel 3 Meisterschaft", "FIA-Formel-E-Meisterschaft", "designator"),
    CensusRow(85246, "Z Param 2", "Z Param 1", "designator"),
)

#: OI-149 label -> canary label. `extraction_variant` is intentionally unmapped (see module
#: docstring): the label names an extraction artifact, not an identity verdict.
OI149_LABEL_MAP = {"false_bind": LABEL_DISTINCT, "synonym": LABEL_SAME}


# ---------------------------------------------------------------------------
# side construction (pure)
# ---------------------------------------------------------------------------
def make_side(
    *,
    canonical_name: str,
    entity_type: str = "unknown",
    entity_class: str = "instance",
    status: str = "provisional",
    claim_count: int = 0,
    aliases: Sequence[Any] = (),
    identifiers: dict[str, Any] | None = None,
    description: str = "",
    claims: Sequence[dict[str, Any]] = (),
    entity_id: str | None = None,
) -> dict[str, Any]:
    """The §3.4 per-side evidence snapshot, in the shape ``canary._side`` consumes."""
    side: dict[str, Any] = {
        "canonical_name": canonical_name,
        "entity_type": entity_type,
        "entity_class": entity_class,
        "status": status,
        "claim_count": int(claim_count),
        "aliases": [dict(a) if isinstance(a, dict) else {"alias": str(a)} for a in aliases],
        "identifiers": dict(identifiers or {}),
        "description": description or "",
        "claims": [dict(c) for c in claims][:CLAIMS_PER_SIDE],
    }
    if entity_id:
        # Recorded for traceability and explicitly NON-DURABLE — pair_key is the id.
        side["entity_id"] = str(entity_id)
    return side


def make_claim(
    *,
    quote: str = "",
    attribute_surface: str = "",
    value_raw: str = "",
    filename: str = "",
    doc_sha256: str = "",
) -> dict[str, Any]:
    """One claim row in the shape ``packs._side_payload`` renders."""
    return {
        "quote": quote or "",
        "attribute_surface": attribute_surface or "",
        "value_raw": value_raw or "",
        "filename": filename or "",
        "doc_sha256": doc_sha256 or "",
    }


def make_canary(
    *,
    canary_id: str,
    label: str,
    left: dict[str, Any],
    right: dict[str, Any],
    source: str,
    tags: Iterable[str] = (),
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if label not in (LABEL_SAME, LABEL_DISTINCT):
        raise ValueError(f"{canary_id}: unusable label {label!r}")
    extra_tags = list(dict.fromkeys(t for t in tags if t))
    if not left.get("claims"):
        extra_tags.append(TAG_NO_EVIDENCE)
    elif not right.get("claims"):
        extra_tags.append(TAG_NO_EVIDENCE)
    row: dict[str, Any] = {
        "canary_id": canary_id,
        "label": label,
        "source": source,
        "tags": list(dict.fromkeys(extra_tags)),
        "left": left,
        "right": right,
        "pair_key": pair_key_from_sides(left, right),
    }
    if provenance:
        row["provenance"] = provenance
    return row


# ---------------------------------------------------------------------------
# (a) the 146 synthetic resolution pairs
# ---------------------------------------------------------------------------
def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _pair_side(d: dict[str, Any]) -> dict[str, Any]:
    return make_side(
        canonical_name=str(d.get("surface") or ""),
        claim_count=1 if d.get("context") else 0,
        claims=[make_claim(quote=str(d.get("context") or ""), filename=str(d.get("doc") or ""))]
        if d.get("context")
        else [],
    )


def convert_synthetic_pairs(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """(a) resolution-pair shape → canary shape. See the mapping table in the docstring."""
    out: list[dict[str, Any]] = []
    for r in rows:
        raw_label = str(r.get("label") or "").lower()
        if raw_label not in _PAIR_LABELS:
            raise ValueError(f"{r.get('id')!r}: unmapped resolution label {raw_label!r}")
        trap = str(r.get("trap") or "")
        lang = str(r.get("language_pair") or "")
        out.append(
            make_canary(
                canary_id=f"syn-{r['id']}",
                label=_PAIR_LABELS[raw_label],
                left=_pair_side(r.get("a") or {}),
                right=_pair_side(r.get("b") or {}),
                source=SOURCE_SYNTHETIC,
                tags=[trap, f"lang:{lang}" if lang else ""],
                provenance={"file": "eval/gold/resolution/pairs.jsonl", "id": r["id"]},
            )
        )
    return out


# ---------------------------------------------------------------------------
# (c) W2 planted cross-script twins
# ---------------------------------------------------------------------------
def manifest_sha_by_path(
    path: Path = RUN_MANIFEST, corpus_manifest: Path | None = CORPUS_MANIFEST
) -> dict[str, str]:
    """``docs/<dir>/<file>`` → sha256, over BOTH manifests.

    ``manifest-generated.json`` covers the authored text rows; the rendered binaries
    (pdf/docx/pptx) are only in ``eval/real/corpus/manifest.json``, under an absolute
    ``…/eval/synthetic-run/render/<dir>/<file>`` path. They are keyed back to the worldspec's
    ``docs/<dir>/<file>`` form by the two trailing components — without this, eight claims on
    ``an-f5-008`` ship with an empty content key.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {str(d["path"]): str(d.get("sha256") or "") for d in data.get("documents", [])}
    if corpus_manifest and Path(corpus_manifest).exists():
        for f in json.loads(Path(corpus_manifest).read_text(encoding="utf-8")).get("files", []):
            parts = Path(str(f.get("path") or "")).parts
            if len(parts) >= 2 and f.get("sha256"):
                out.setdefault(f"docs/{parts[-2]}/{parts[-1]}", str(f["sha256"]))
    return out


def _fact_claim(fact: dict[str, Any], sha_by_path: dict[str, str]) -> dict[str, Any]:
    docs = fact.get("docs") or []
    doc = str(docs[0]) if docs else ""
    return make_claim(
        quote=f"{fact.get('attribute')} = {fact.get('value_raw')}",
        attribute_surface=str(fact.get("attribute") or ""),
        value_raw=str(fact.get("value_raw") or ""),
        filename=doc,
        doc_sha256=sha_by_path.get(doc, ""),
    )


def _cyrillic(s: str) -> bool:
    return any("Ѐ" <= ch <= "ӿ" for ch in s)


def convert_worldspec_twins(
    spec: dict[str, Any], sha_by_path: dict[str, str]
) -> list[dict[str, Any]]:
    """(c) each ``cross_script_twin`` anomaly → one TRUE-``same`` canary."""
    entities = {e["id"]: e for e in spec.get("entities", [])}
    facts_by_entity: dict[str, list[dict[str, Any]]] = {}
    for f in spec.get("facts", []):
        facts_by_entity.setdefault(str(f.get("entity")), []).append(f)

    out: list[dict[str, Any]] = []
    for anom in spec.get("anomalies", []):
        if anom.get("kind") != "cross_script_twin":
            continue
        for eid in anom.get("entities") or []:
            ent = entities.get(eid)
            if ent is None:
                raise ValueError(f"{anom['id']}: entity {eid!r} not in the worldspec")
            aliases = ent.get("aliases") or []
            cyr = [a for a in aliases if _cyrillic(str(a.get("alias") or ""))]
            lat = [a for a in aliases if not _cyrillic(str(a.get("alias") or ""))]
            if not cyr:
                raise ValueError(f"{anom['id']}: entity {eid!r} has no Cyrillic alias")
            facts = facts_by_entity.get(eid, [])
            en = [f for f in facts if f.get("language") != "ru"]
            ru = [f for f in facts if f.get("language") == "ru"]
            left = make_side(
                canonical_name=str(ent.get("canonical_name") or ""),
                entity_type=str(ent.get("type") or "unknown"),
                entity_class=str(ent.get("entity_class") or "instance"),
                claim_count=len(en),
                aliases=lat,
                identifiers=ent.get("identifiers") or {},
                claims=[_fact_claim(f, sha_by_path) for f in en],
                entity_id=eid,
            )
            right = make_side(
                canonical_name=str(cyr[0]["alias"]),
                entity_type=str(ent.get("type") or "unknown"),
                entity_class=str(ent.get("entity_class") or "instance"),
                claim_count=len(ru),
                aliases=cyr,
                identifiers=ent.get("identifiers") or {},
                claims=[_fact_claim(f, sha_by_path) for f in ru],
                entity_id=eid,
            )
            out.append(
                make_canary(
                    canary_id=f"w2-{anom['id']}-{eid}",
                    label=LABEL_SAME,
                    left=left,
                    right=right,
                    source=SOURCE_W2,
                    tags=[
                        "cross_script_twin",
                        "planted_twin",
                        # Safety net for a manifest miss: a claim with no content key is
                        # degraded evidence and must be visible as such, never silent.
                        *(
                            [TAG_DOC_KEY_MISSING]
                            if any(not c["doc_sha256"] for c in (*left["claims"], *right["claims"]))
                            else []
                        ),
                    ],
                    provenance={
                        "file": "eval/synthetic-run/worldspec-w2.json",
                        "anomaly_id": anom["id"],
                        "worldspec_entity": eid,
                        "note": anom.get("note") or "",
                    },
                )
            )
    return out


# ---------------------------------------------------------------------------
# (b) live snapshot access — READ-ONLY point queries, OI-201 discipline
# ---------------------------------------------------------------------------
ENTITY_SQL = """
SELECT entity_id, canonical_name, entity_class::text AS entity_class, entity_type,
       description, identifiers, status, claim_count
  FROM km.entities WHERE entity_id = :e
"""

ALIAS_SQL = """
SELECT alias, language FROM km.entity_aliases WHERE entity_id = :e
 ORDER BY seen_count DESC, alias LIMIT 6
"""

#: Claim sample for ONE surface of one entity. `entity_surface` is what makes a two-surface
#: entity separable back into the two sides a resolver actually saw.
SURFACE_CLAIM_SQL = """
SELECT c.quote, c.attribute_surface, c.value_raw, d.filename, d.sha256 AS doc_sha256
  FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.entity_id = :e AND c.superseded_by IS NULL AND c.entity_surface = :s
 ORDER BY c.authority_tier, c.extraction_conf DESC LIMIT :n
"""

OTHER_SURFACE_CLAIM_SQL = """
SELECT c.quote, c.attribute_surface, c.value_raw, d.filename, d.sha256 AS doc_sha256
  FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.entity_id = :e AND c.superseded_by IS NULL
   AND (c.entity_surface IS DISTINCT FROM :s)
 ORDER BY c.authority_tier, c.extraction_conf DESC LIMIT :n
"""

#: Per-surface claim counts for ONE entity. Bounded by `entity_id`; no vector column.
SURFACE_COUNT_SQL = """
SELECT entity_surface, count(*) AS n
  FROM km.claims WHERE entity_id = :e AND superseded_by IS NULL
 GROUP BY entity_surface LIMIT 50
"""

BIND_SQL = """
SELECT id, ref->>'surface' AS surface, ref->>'entity_id' AS entity_id,
       ref->>'decision_path' AS decision_path, ref->>'score' AS score,
       ref->>'chunk_id' AS chunk_id
  FROM km.audit_log WHERE id = :i
"""

#: The chunk the bad bind read. Most absorbed surfaces contributed NO claim row
#: (`km.claims.entity_surface` keeps the canonical form), so without this the side that
#: should have stayed separate would carry no evidence at all — and a canary with an empty
#: side measures the prompt's prior, not the pair. Point query on the PK; no vector column.
BIND_CHUNK_SQL = """
SELECT c.text, d.filename, d.sha256 AS doc_sha256
  FROM km.chunks c JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.chunk_id = :c
"""

#: Characters of bind-chunk context kept around the surface occurrence.
BIND_CONTEXT_CHARS = 280


class Snapshotter:
    """READ-ONLY evidence reader. Tests substitute an in-memory double."""

    def __init__(self, conn) -> None:
        self._conn = conn

    def entity(self, entity_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(sa.text(ENTITY_SQL), {"e": entity_id}).mappings().first()
        return dict(row) if row else None

    def aliases(self, entity_id: str) -> list[dict[str, Any]]:
        return [
            dict(a) for a in self._conn.execute(sa.text(ALIAS_SQL), {"e": entity_id}).mappings()
        ]

    def surface_claims(self, entity_id: str, surface: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            sa.text(SURFACE_CLAIM_SQL), {"e": entity_id, "s": surface, "n": CLAIMS_PER_SIDE}
        ).mappings()
        return [dict(r) for r in rows]

    def other_surface_claims(self, entity_id: str, surface: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            sa.text(OTHER_SURFACE_CLAIM_SQL), {"e": entity_id, "s": surface, "n": CLAIMS_PER_SIDE}
        ).mappings()
        return [dict(r) for r in rows]

    def surface_counts(self, entity_id: str) -> dict[str, int]:
        rows = self._conn.execute(sa.text(SURFACE_COUNT_SQL), {"e": entity_id}).mappings()
        return {str(r["entity_surface"]): int(r["n"]) for r in rows}

    def bind_row(self, audit_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(sa.text(BIND_SQL), {"i": audit_id}).mappings().first()
        return dict(row) if row else None

    def bind_chunk(self, chunk_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(sa.text(BIND_CHUNK_SQL), {"c": chunk_id}).mappings().first()
        return dict(row) if row else None


def context_quote(text: str, surface: str, width: int = BIND_CONTEXT_CHARS) -> str:
    """A window of ``text`` centred on ``surface`` — verbatim, never rewritten."""
    body = " ".join((text or "").split())
    if not body:
        return ""
    at = body.casefold().find((surface or "").casefold())
    if at < 0:
        return body[:width]
    lo = max(0, at - width // 2)
    return ("…" if lo else "") + body[lo : lo + width] + ("…" if lo + width < len(body) else "")


def _claim_rows(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        make_claim(
            quote=str(r.get("quote") or ""),
            attribute_surface=str(r.get("attribute_surface") or ""),
            value_raw=str(r.get("value_raw") or ""),
            filename=str(r.get("filename") or ""),
            doc_sha256=str(r.get("doc_sha256") or ""),
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# (b1) OI-170 bind-ledger census
# ---------------------------------------------------------------------------
def oi170_canaries(
    snap: Snapshotter | None, census: Sequence[CensusRow] = OI170_CENSUS
) -> list[dict[str, Any]]:
    """Each recorded designator collision → one TRUE-``distinct`` canary."""
    out: list[dict[str, Any]] = []
    for row in census:
        if row.excluded:
            continue  # transcribed + pinned, deliberately not shipped (see CensusRow.excluded)
        bind = snap.bind_row(row.audit_id) if snap is not None else None
        ent = (
            snap.entity(str(bind["entity_id"]))
            if (snap and bind and bind.get("entity_id"))
            else None
        )
        if snap is None or bind is None or ent is None:
            out.append(_oi170_recorded(row, reason="ledger row unavailable"))
            continue
        surface = str(bind.get("surface") or "")
        if surface.casefold() != row.surface.casefold():
            out.append(
                _oi170_recorded(
                    row, reason=f"ledger surface {surface!r} != transcribed {row.surface!r}"
                )
            )
            continue
        veto = designator_veto_reason(surface, [ent["canonical_name"]])
        counts = snap.surface_counts(str(ent["entity_id"]))
        left_count = max(0, int(ent["claim_count"] or 0) - counts.get(surface, 0))
        left = make_side(
            canonical_name=str(ent["canonical_name"]),
            entity_type=str(ent["entity_type"] or "unknown"),
            entity_class=str(ent["entity_class"] or "instance"),
            status=str(ent["status"] or "provisional"),
            claim_count=left_count,
            aliases=[
                a
                for a in snap.aliases(str(ent["entity_id"]))
                if str(a["alias"]).casefold() != surface.casefold()
            ],
            identifiers=ent.get("identifiers") or {},
            description=str(ent.get("description") or ""),
            claims=_claim_rows(snap.other_surface_claims(str(ent["entity_id"]), surface)),
            entity_id=str(ent["entity_id"]),
        )
        right_claims = _claim_rows(snap.surface_claims(str(ent["entity_id"]), surface))
        from_chunk = False
        if not right_claims and bind.get("chunk_id"):
            # The absorbed surface usually contributed no claim row of its own; its only
            # recorded evidence is the chunk the bad bind read. Verbatim, content-keyed.
            chunk = snap.bind_chunk(str(bind["chunk_id"]))
            if chunk:
                right_claims = [
                    make_claim(
                        quote=context_quote(str(chunk.get("text") or ""), surface),
                        filename=str(chunk.get("filename") or ""),
                        doc_sha256=str(chunk.get("doc_sha256") or ""),
                    )
                ]
                from_chunk = True
        right = make_side(
            canonical_name=surface,
            entity_type=str(ent["entity_type"] or "unknown"),
            entity_class=str(ent["entity_class"] or "instance"),
            status="provisional",
            claim_count=counts.get(surface, 0),
            claims=right_claims,
        )
        out.append(
            make_canary(
                canary_id=f"oi170-{row.audit_id}",
                label=LABEL_DISTINCT,
                left=left,
                right=right,
                source=SOURCE_OI170,
                tags=[
                    "false_merge_census",
                    f"class:{row.klass}",
                    *(["designator_veto"] if veto else []),
                    *(["evidence_from_bind_chunk"] if from_chunk else []),
                ],
                provenance={
                    "report": "docs/progress/session-24/oi170-root-cause.md#43",
                    "audit_id": row.audit_id,
                    "decision_path": bind.get("decision_path"),
                    "score": bind.get("score"),
                    "designator_veto_reason": veto,
                    "transcribed_target": row.target,
                },
            )
        )
    return out


def _oi170_recorded(row: CensusRow, *, reason: str) -> dict[str, Any]:
    """Fallback: emit from the report's recorded strings, never fabricated evidence."""
    return make_canary(
        canary_id=f"oi170-{row.audit_id}",
        label=LABEL_DISTINCT,
        left=make_side(canonical_name=row.target),
        right=make_side(canonical_name=row.surface),
        source=SOURCE_OI170,
        tags=["false_merge_census", f"class:{row.klass}", TAG_UNRESOLVED],
        provenance={
            "report": "docs/progress/session-24/oi170-root-cause.md#43",
            "audit_id": row.audit_id,
            "unresolved_reason": reason,
        },
    )


# ---------------------------------------------------------------------------
# (b2) OI-149 labelled two-surface sample
# ---------------------------------------------------------------------------
def oi149_canaries(
    snap: Snapshotter | None,
    sample: dict[str, Any],
    labels: dict[str, str] = OI149_LABELS,
) -> list[dict[str, Any]]:
    """``false_bind`` → ``distinct``, ``synonym`` → ``same``; ``extraction_variant`` skipped."""
    out: list[dict[str, Any]] = []
    for row in sample.get("sample", []):
        eid = str(row["entity_id"])
        klass = labels.get(eid)
        if klass is None:
            raise ValueError(f"OI-149 sample entity {eid} has no transcribed label")
        label = OI149_LABEL_MAP.get(klass)
        if label is None:
            continue  # extraction_variant — not an identity verdict (see docstring)
        per_surface = sorted(
            row.get("per_surface") or [], key=lambda r: (-int(r.get("claims") or 0), r["surface"])
        )
        if len(per_surface) != 2:
            raise ValueError(f"OI-149 entity {eid}: expected 2 surfaces, got {len(per_surface)}")
        meta = row.get("meta") or {}
        sides = []
        unresolved = False
        for i, ps in enumerate(per_surface):
            surface = str(ps["surface"])
            claims: list[dict[str, Any]] = []
            if snap is not None:
                claims = _claim_rows(snap.surface_claims(eid, surface))
                if not claims:
                    unresolved = True
            else:
                unresolved = True
            sides.append(
                make_side(
                    canonical_name=surface,
                    entity_type=str(meta.get("entity_type") or "unknown"),
                    entity_class=str(meta.get("entity_class") or "instance"),
                    status=str(meta.get("status") or "provisional"),
                    claim_count=int(ps.get("claims") or 0),
                    aliases=[a for a in (row.get("aliases") or []) if a.get("alias") == surface],
                    # The description belongs to the entity the two surfaces were bound into,
                    # so it is carried on the dominant side only — duplicating it onto both
                    # would manufacture the "byte-identical descriptions" signal.
                    description=str(meta.get("description") or "") if i == 0 else "",
                    claims=claims,
                    entity_id=eid if i == 0 else None,
                )
            )
        out.append(
            make_canary(
                canary_id=f"oi149-{eid[:8]}",
                label=label,
                left=sides[0],
                right=sides[1],
                source=SOURCE_OI149,
                tags=["two_surface", f"class:{klass}", *([TAG_UNRESOLVED] if unresolved else [])],
                provenance={
                    "file": "eval/reports/session-29/lane-e/oi149-sample.json",
                    "report": "eval/reports/session-34/oi149-labelled-arm.md",
                    "entity_id": eid,
                    "oi149_label": klass,
                    "canonical_name": meta.get("canonical_name"),
                },
            )
        )
    return out


# ---------------------------------------------------------------------------
# assembly
# ---------------------------------------------------------------------------
def build_all(snap: Snapshotter | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rows += convert_synthetic_pairs(load_jsonl(SYNTHETIC_PAIRS))
    rows += oi170_canaries(snap)
    rows += oi149_canaries(snap, json.loads(OI149_SAMPLE.read_text(encoding="utf-8")))
    rows += convert_worldspec_twins(
        json.loads(WORLDSPEC_W2.read_text(encoding="utf-8")), manifest_sha_by_path()
    )
    ids = [r["canary_id"] for r in rows]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ValueError(f"duplicate canary_id(s): {dupes}")
    return rows


def write_canaries(rows: Sequence[dict[str, Any]], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, int]]:
    by: dict[str, dict[str, int]] = {}
    for r in rows:
        by.setdefault(r["source"], {}).setdefault(r["label"], 0)
        by[r["source"]][r["label"]] += 1
    return by


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Export the labelled canary set (P4 §7 Leg E).")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--dry-run", action="store_true", help="print counts; write nothing")
    ap.add_argument(
        "--no-db",
        action="store_true",
        help="build from recorded evidence only (populations (b) tagged content_key_unresolved)",
    )
    args = ap.parse_args(argv)

    if args.no_db:
        rows = build_all(None)
    else:
        dsn = os.environ.get("KM_DATABASE_URL")
        if not dsn:
            print(
                "KM_DATABASE_URL unset (use --no-db for a recorded-evidence export)",
                file=sys.stderr,
            )
            return 2
        engine = sa.create_engine(
            dsn.replace("postgresql://", "postgresql+psycopg://", 1)
            if "+psycopg" not in dsn
            else dsn
        )
        with engine.connect() as conn:
            conn.execute(sa.text("SET statement_timeout = '120s'"))
            conn.execute(sa.text("SET work_mem = '32MB'"))
            rows = build_all(Snapshotter(conn))

    counts = summarize(rows)
    for source in sorted(counts):
        detail = " ".join(f"{k}={v}" for k, v in sorted(counts[source].items()))
        print(f"  {source:22s} {sum(counts[source].values()):4d}   {detail}")
    unresolved = [r["canary_id"] for r in rows if TAG_UNRESOLVED in r["tags"]]
    print(f"  {'TOTAL':22s} {len(rows):4d}   unresolved={len(unresolved)}")
    if args.dry_run:
        print("--dry-run: nothing written")
        return 0
    write_canaries(rows, args.out)
    print(f"wrote {len(rows)} canaries to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
