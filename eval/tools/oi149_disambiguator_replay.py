"""OI-149 / OI-151 disambiguator prompt-experiment REPLAY HARNESS (session 29, sprint wave 5).

Replays the deployed entity disambiguator over the run's own ``resolver.bind`` audit ledger
under a factorial of **prompt** × **candidate-order** variants, and scores the result against
the OI-149 hand labels. It exists to answer two open, falsifiable questions on data that
already exists:

1. **OI-149 recommendation 2** — does an explicit hypernym/meronym instruction in
   ``prompts/disambiguator/v1.md`` split the whole↔part collapses (5 of the 7 labelled false
   binds went through ``two_high_llm``) without splitting true synonyms?
2. **OI-151 residual (1) flip gate** — does ``resolution.candidate_order_salted_tiebreak``
   actually move the measured slot-1 concentration (65.7 / 42.6 / 38.4 / 26.6 % on tie groups
   of 2 / 3 / 4 / 5, against chance 50 / 33.3 / 25 / 20) toward chance?

**Fidelity.** The replay measures the DEPLOYED mechanism, not an approximation:

* the USER message is built by :func:`km.claims.resolve.render_disambiguator_call` — the same
  function the worker calls — from the same display fields (``canonical_name`` /
  ``entity_type`` / ``description``) read out of ``km.entities``;
* the baseline SYSTEM message is :func:`km.claims.resolve.load_disambiguator_prompt` verbatim;
  a prompt variant is that text plus an APPENDED, printed delta — never a rewrite;
* the reply is parsed by :func:`km.claims.resolve.parse_disambiguator_pick`;
* the call is ``llm.generate(model=generate_model(cfg), max_tokens=[resolution]
  .llm_max_tokens)`` with the same ``LLMEmptyAnswer`` → ``NEW`` degradation ``_disambiguate``
  applies;
* the salted-order arm calls the real :func:`km.claims.blocking.order_candidates` under the
  flag, not a local re-implementation.

**Deliberate deviations** (all reported in the summary's ``meta.deviations``):

* ``extra_body={"cache": {"no-cache": True}}`` is added — mandatory for any gateway
  measurement (OI-57); the deployed worker does not send it.
* Candidate display rows (``canonical_name`` / ``description``) are read TODAY; the ledger
  bind happened before the session-24 machine merge campaign and the condition-4 re-extract,
  so a candidate's description may have changed since. The candidate *set*, *scores*, *order*
  and *pick* come from the ledger row and are exact.
* The ledger stores at most ``decide._CANDIDATES_MAX`` = 5 candidates and the disambiguator
  is shown ``[resolution].disambiguation_max_candidates`` = 5 — today these are EQUAL, so the
  stored list is exactly the list the model saw. The harness asserts this at startup and
  refuses to run if the two ever diverge.
* The salted re-order is applied to the stored top-5 only. When the exact-score tie group
  reaches slot 5 AND ``candidate_count`` > 5, a full re-order could have pulled a different
  entity into the prompt; those rows are counted as ``order_truncation_affected`` and are
  excluded from the salted arm's flip-gate rates.
* ``CONTEXT`` is reconstructed from ``km.chunk_extractions`` (the staged extractor payload the
  resolve stage itself reads) — first claim of the ledgered chunk whose
  ``entity_surface``/``language`` match the bind row, exactly as ``build_resolve_prep`` picks
  its representative. Rows whose staged payload no longer resolves a context are SKIPPED and
  counted, never guessed.

**Read-only + OI-201-safe.** ``default_transaction_read_only = on`` plus SQLAlchemy's
``postgresql_readonly``; bounded ``statement_timeout`` / ``work_mem``; no vector column is
selected, grouped, ordered or aggregated anywhere; no ``km`` write of any kind.

Usage (post-drain, endpoints up)::

    source .venv/bin/activate && set -a && . /etc/km/env && set +a
    # 0. shape check, no model plane touched, prints 3 prompts per arm:
    python eval/tools/oi149_disambiguator_replay.py --labelled-only --dry-run
    # 1. the cheap, decisive arm: the 43 hand-labelled two_high_llm binds, 4 variants:
    python eval/tools/oi149_disambiguator_replay.py --labelled-only --concurrency 4 \
        --out eval/reports/session-29/lane-dx/oi149-replay-labelled
    # 2. the OI-151 flip gate: a stratified sample of the tied population:
    python eval/tools/oi149_disambiguator_replay.py --sample 400 --seed 20260807 \
        --variants baseline:ledger,baseline:salted,hypernym:ledger,hypernym:salted \
        --concurrency 4 --out eval/reports/session-29/lane-dx/oi149-replay-flipgate
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import random
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from sqlalchemy import text  # noqa: E402

from km.claims.blocking import Candidate, order_candidates  # noqa: E402
from km.claims.decide import _CANDIDATES_MAX, BIND_ACTION  # noqa: E402
from km.claims.resolve import (  # noqa: E402
    _DISAMBIG_MAX_TOKENS_DEFAULT,
    load_disambiguator_prompt,
    parse_disambiguator_pick,
    render_disambiguator_call,
)
from km.common.config import (  # noqa: E402
    cfg_value,
    effective_config,
    generate_model,
    load_config,
)
from km.common.llm import LLMClient, LLMEmptyAnswer, thinking_kwargs  # noqa: E402

logger = logging.getLogger("oi149_replay")

#: OI-57. Every gateway measurement busts the LiteLLM response cache; the deployed worker
#: does not, which is the one request-shape difference between replay and production.
CACHE_BUST: dict[str, Any] = {"cache": {"no-cache": True}}

DEFAULT_LABELS_PATH = REPO_ROOT / "eval" / "reports" / "session-29" / "lane-e" / "oi149-sample.json"

# ---------------------------------------------------------------------------
# OI-149 hand labels (eval/reports/session-29/oi149-sample-classification.md §2)
# ---------------------------------------------------------------------------
#: entity_id -> class, transcribed from the lane-E classification table. Keyed by entity_id
#: (never by position) so a re-run of the sampler cannot silently re-point a label. The
#: harness cross-checks every key against the sample JSON and fails loud on a mismatch.
OI149_LABELS: dict[str, str] = {
    "0d7939c1-d63d-4191-8bb8-97c6bf6b01bb": "synonym",  # 1  Brátskaya GE`S (diacritic)
    "7e151391-38d3-420e-a6c3-a4ed2ef784d1": "false_bind",  # 2  Антарктида ← Станция
    "8a07235c-7dba-4eeb-ad4d-638fea1c99e8": "extraction_variant",  # 3
    "adb97793-8d0a-44b6-9496-e4d57a00131e": "synonym",  # 4  G. Morbidelli
    "15eccb9a-0db9-4a86-96fd-b1dfa50d9bc4": "synonym",  # 5  reefer containers
    "7557c9d8-070b-4e54-bbfd-f91653aba8f7": "synonym",  # 6  Heckflügel
    "a767ef26-9fbc-42e0-9760-522b2d2dc94d": "false_bind",  # 7  KV-880S ↔ KV-880 (designator)
    "b9c3cd3d-235a-4d85-9cca-1cc9a6c931c1": "synonym",  # 8  Efimenko A. I.
    "6d5414ab-acf7-4c6f-90a1-79f513b4178c": "synonym",  # 9  dam's foundation
    "b6466761-fa3a-4098-8f39-2c7cb65b27f9": "false_bind",  # 10 Funkschlüssel C ↔ M
    "8af387d7-a2c8-477f-9f90-599b7b767934": "extraction_variant",  # 11
    "1c658d24-384e-45d7-9d78-3ace1a23c636": "extraction_variant",  # 12
    "1f22ed81-aa1d-4322-9612-230aae48231f": "synonym",  # 13 Ferrari 375 MM
    "ee61b7f0-6726-45ed-913f-59241d880fc1": "false_bind",  # 14 IPv6 ← IPv6 ID field (part)
    "d07287af-6990-46d9-b1f3-c9cfc71ed292": "extraction_variant",  # 15
    "52ef974a-21b0-4adc-96ae-be32dda4be95": "false_bind",  # 16 Mamba ↔ Mamba-2
    "d1553f90-a944-4efd-833f-0ab1d5bae3ee": "synonym",  # 17 UN Security Council
    "eef46cca-2395-4149-ab1b-2807bf92f1ca": "extraction_variant",  # 18 Appendix A
    "37424599-4ed3-4c27-b267-d6563716169a": "synonym",  # 19 Algeria ↔ Алжир
    "20bbec90-773d-498d-91d3-74f041bb16a7": "synonym",  # 20 higher level protocols
    "f6480372-8db7-479e-a37d-6e380fcdd3aa": "extraction_variant",  # 21 All teams
    "c2bcddac-de25-4e4f-b638-cfc9697177d0": "synonym",  # 22 Open Quantum Safe
    "a596033f-3e9e-43ac-817f-8d9aacee1589": "synonym",  # 23 Benetton-Ford B194
    "cb43f9a3-3afa-4917-954d-1b8b9ab3d54c": "synonym",  # 24 ECDLP
    "160a5947-0df1-4f11-aab9-ef5b5e2bb589": "synonym",  # 25 Großer Preis von Belgien
    "a54845e0-2a65-44e9-99bc-3a6056e187d2": "synonym",  # 26 Sauber-Team
    "e1ddc79c-732e-4af2-9e94-9087c7eedf1c": "false_bind",  # 27 MoEs ← paper (whole↔part)
    "d808e32e-5649-4400-a881-17cf14c1416f": "synonym",  # 28 1964 Alaskan earthquake
    "d20e2269-dc66-42f2-a7f8-e932c5dd6eba": "false_bind",  # 29 conjunction surface
    "d417c204-d315-48b4-b9ef-9a244b2a5c91": "synonym",  # 30 C. Fittipaldi
}
LABEL_CLASSES = ("false_bind", "synonym", "extraction_variant")


def load_labels(path: Path) -> dict[str, str]:
    """Return ``entity_id -> class``, cross-checked against the lane-E sample JSON.

    Fails loud if the JSON's entity set and the transcribed table disagree: a silently
    re-sampled JSON would otherwise score the experiment against the wrong entities.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    sampled = {str(row["entity_id"]) for row in data["sample"]}
    missing = sampled - set(OI149_LABELS)
    extra = set(OI149_LABELS) - sampled
    if missing or extra:
        raise SystemExit(
            f"OI-149 label set does not match {path}: {len(missing)} unlabelled sampled "
            f"entities, {len(extra)} labels with no sampled entity. Re-transcribe the "
            f"classification table before scoring."
        )
    return dict(OI149_LABELS)


# ---------------------------------------------------------------------------
# the config plane the replay must read (M18 / effective_config)
# ---------------------------------------------------------------------------
def effective_settings(conn, toml: dict, *, model_override: str | None = None) -> dict:
    """Resolve every replay-governing setting on the **EFFECTIVE** plane, and run the stop.

    ⚠ This must not read raw ``km.toml``. ``km worker`` snapshots
    ``dataclasses.replace(cfg, toml=effective_config(conn, cfg.toml))`` into
    ``StageContext.config`` at start-up, so every ``cfg_value`` the resolve stage makes —
    including ``resolution.disambiguation_max_candidates`` and
    ``resolution.llm_max_tokens`` — is served by the km.toml ∪ ``km.config``
    (``admin_editable``) overlay, and ``disambiguation_max_candidates`` is a LIVE seeded
    ``admin_editable`` row. Reading the toml here would let one admin PUT change production
    truncation while the fidelity stop below still passed.

    (``resolution.polarity_fold_enabled`` is the documented inverse — km.toml-ONLY by rule —
    but the replay never reads it, and the three keys it does read are all overlay-served.)

    **THE FIDELITY STOP.** The replay is only exact while the bind ledger stores every
    candidate the model was shown: ``decide._CANDIDATES_MAX`` truncates what is written,
    ``[resolution].disambiguation_max_candidates`` truncates what is sent. They are equal
    today (5 and 5). If they ever diverge the stored list is no longer the prompted list, so
    the replay would silently measure a different prompt — refuse rather than report.
    """
    eff = effective_config(conn, toml)
    shown = int(cfg_value(eff, "resolution.disambiguation_max_candidates"))
    if shown != _CANDIDATES_MAX:
        raise SystemExit(
            f"FIDELITY STOP: the disambiguator is shown {shown} candidates (effective config: "
            f"km.toml ∪ km.config admin_editable overlay) but the bind ledger stores "
            f"{_CANDIDATES_MAX} (decide._CANDIDATES_MAX). The stored candidate list is no "
            f"longer the list the model saw, so this replay would measure a different prompt. "
            f"Reconcile the two before replaying."
        )
    toml_shown = cfg_value(toml, "resolution.disambiguation_max_candidates", None)
    return {
        "config_plane": "effective (km.toml ∪ km.config admin_editable) — as km worker snapshots it",
        "disambiguation_max_candidates": shown,
        "llm_max_tokens": int(
            cfg_value(eff, "resolution.llm_max_tokens", _DISAMBIG_MAX_TOKENS_DEFAULT)
        ),
        "model": model_override or generate_model(eff),
        "model_override": model_override,
        # Drift visibility: when the overlay has moved a key off its km.toml seed, say so in
        # the summary rather than leaving the reader to assume the repo value was used.
        "overlay_overrides_toml": {
            k: {"toml": tv, "effective": ev}
            for k, tv, ev in (
                ("resolution.disambiguation_max_candidates", toml_shown, shown),
                (
                    "resolution.llm_max_tokens",
                    cfg_value(toml, "resolution.llm_max_tokens", None),
                    cfg_value(eff, "resolution.llm_max_tokens", _DISAMBIG_MAX_TOKENS_DEFAULT),
                ),
            )
            if tv != ev
        },
    }


# ---------------------------------------------------------------------------
# prompt variants
# ---------------------------------------------------------------------------
#: OI-149 recommendation 2, verbatim intent: "a candidate that is a PART of, an INSTANCE of,
#: or a GENERALISATION of the surface is NOT the same entity — answer NEW". Appended to the
#: deployed system prompt, never substituted for it, so the arm measures ONE delta.
HYPERNYM_RULE = """
Additional rule — WHOLE vs PART, GENERAL vs SPECIFIC:

- A part, field, component, station, section, subsystem, chapter or property OF a candidate
  is NOT that candidate. A part, field, station, or component of X is NOT X.
- A category, family or generalisation that a candidate belongs to is NOT that candidate, and
  a specific instance or numbered member of a candidate family is NOT that family.
- A work that describes, introduces or specifies a thing is NOT that thing.
- A surface that names TWO OR MORE entities (a conjunction, e.g. `A and B`) is not either of
  them: answer `NEW`.
- Being *about* the same subject, system or topic is not being the same entity.

If the mention and a candidate stand in any of these relations, answer `NEW`.
"""

#: The CONTROL arm. It strengthens the decline instruction the deployed prompt ALREADY has
#: (`NEW`, plus "when in doubt, answer NEW") without naming hypernymy at all. Without this arm
#: any gain from HYPERNYM_RULE is confounded with a plain shift in the NEW rate — this is the
#: arm that tells the two apart, and it is why no separate "add a decline option" variant
#: exists: the deployed prompt is not missing one.
DECLINE_RULE = """
Additional rule — the bar for CANDIDATE:

- `NEW` is a full, expected answer, not a failure. Most mentions are new entities.
- Answer `CANDIDATE N` only if you could justify the merge to a reviewer from the CONTEXT
  line alone. Any residual doubt, any missing distinguishing detail: answer `NEW`.
"""

#: Worked examples in the exact output contract. DELIBERATELY SYNTHETIC — none is drawn from
#: the OI-149 labelled sample, so the agreement metric is not contaminated by leaking its
#: answers into the prompt.
HYPERNYM_EXAMPLES = """
Examples:

MENTION: `TCP checksum field` / CANDIDATES: `1. TCP [protocol] — transport protocol`
→ `NEW`  (a field of the protocol is not the protocol)

MENTION: `Compressor Station 7` / CANDIDATES: `1. Yamal pipeline [facility] — gas pipeline`
→ `NEW`  (a station on the pipeline is not the pipeline)

MENTION: `ЗД-25` / CANDIDATES: `1. ZD-25 [equipment] — shut-off valve`
→ `CANDIDATE 1`  (Cyrillic and Latin spellings of one designator)
"""

PROMPT_VARIANTS: dict[str, str] = {
    "baseline": "",
    "decline_bias": DECLINE_RULE,
    "hypernym": HYPERNYM_RULE,
    "hypernym_examples": HYPERNYM_RULE + HYPERNYM_EXAMPLES,
}
ORDER_VARIANTS = ("ledger", "salted")

#: The four arms that answer both questions at minimum cost: the deployed control, the
#: NEW-bias control, the OI-149 lever, and the OI-151 flip gate.
DEFAULT_VARIANTS = (
    "baseline:ledger",
    "decline_bias:ledger",
    "hypernym:ledger",
    "baseline:salted",
)


def system_prompt(prompt_variant: str) -> str:
    """Deployed prompt + the variant's appended delta (baseline = byte-identical)."""
    if prompt_variant not in PROMPT_VARIANTS:
        raise ValueError(f"unknown prompt variant {prompt_variant!r}")
    base = load_disambiguator_prompt()
    delta = PROMPT_VARIANTS[prompt_variant]
    return base if not delta else f"{base}\n{delta.rstrip()}"


def build_messages(
    *, surface: str, context: str, display: list[dict], prompt_variant: str
) -> list[dict]:
    """Chat messages for one replayed disambiguation.

    Only the SYSTEM message carries the variant delta; the USER message is produced by the
    production renderer itself.

    ⚠ Precisely what is byte-identical: the BUILDERS. ``render_disambiguator_call`` is the
    function the worker calls, and for ``baseline`` the system text is the deployed prompt
    verbatim — so the prompt *template*, field order, truncation and formatting are exact. The
    INPUTS are not all archival: ``display`` is read from ``km.entities`` today (descriptions
    have moved since the bind) and ``context`` is reconstructed from ``km.chunk_extractions``
    rather than read off the bind row. So the rendered string is a faithful re-derivation, not
    a recovered transcript. See ``meta.deviations`` in the summary.
    """
    messages = render_disambiguator_call(surface, context, display)
    messages[0] = {"role": "system", "content": system_prompt(prompt_variant)}
    return messages


# ---------------------------------------------------------------------------
# ledger rows
# ---------------------------------------------------------------------------
@dataclass
class BindRow:
    """One replayable ``resolver.bind`` ledger row."""

    audit_id: int
    surface: str
    language: str
    entity_id: str  # the entity the deployed run BOUND to
    decision_path: str
    doc_id: str | None
    chunk_id: str | None
    llm_pick_index: int | None  # 1-based, into `candidates`
    candidate_count: int  # candidates BEFORE the _CANDIDATES_MAX truncation
    candidates: list[dict]  # ordered exactly as the model saw them
    context: str = ""
    display: list[dict] = field(default_factory=list)

    @property
    def tie_group_size(self) -> int:
        """How many of the stored candidates share candidate 1's EXACT score.

        Exact equality, not a tolerance: lane RP's measurement is about ties the tie-break
        (not the score) resolved, and those are bit-identical floats by construction.
        """
        if not self.candidates:
            return 0
        top = self.candidates[0].get("score")
        return sum(1 for c in self.candidates if c.get("score") == top)

    @property
    def order_truncation_affected(self) -> bool:
        """True when a FULL re-order could have changed which entities reach the prompt."""
        return self.tie_group_size >= len(self.candidates) and self.candidate_count > len(
            self.candidates
        )


def parse_bind_row(audit_id: int, ref: dict) -> BindRow | None:
    """Validate + project one audit ``ref``. Returns None for a row that cannot be replayed.

    Unreplayable = no candidate list (paths E/F/G), or no surface. A missing
    ``llm_pick_index`` is allowed (non-LLM paths are legal fetch targets), a malformed one
    is not.
    """
    if not isinstance(ref, dict):
        return None
    surface = ref.get("surface")
    candidates = ref.get("candidates")
    if not surface or not isinstance(candidates, list) or not candidates:
        return None
    idx = ref.get("llm_pick_index")
    if idx is not None:
        if not isinstance(idx, int) or not 1 <= idx <= len(candidates):
            return None
    return BindRow(
        audit_id=audit_id,
        surface=str(surface),
        language=str(ref.get("language") or ""),
        entity_id=str(ref.get("entity_id")),
        decision_path=str(ref.get("decision_path") or ""),
        doc_id=ref.get("doc_id"),
        chunk_id=ref.get("chunk_id"),
        llm_pick_index=idx,
        candidate_count=int(ref.get("candidate_count") or len(candidates)),
        candidates=[dict(c) for c in candidates],
    )


def fetch_bind_rows(
    conn,
    *,
    decision_path: str | None,
    require_llm_pick: bool,
    entity_ids: list[str] | None = None,
    hard_limit: int = 50_000,
) -> list[BindRow]:
    """Read ``resolver.bind`` rows. Read-only, bounded, vector-free.

    OI-201 discipline. ``km.audit_log`` has no index on ``action`` (0025 added only two
    partial indexes for other actions), so this IS a sequential scan of ~392k rows / 210 MB —
    that is accepted and bounded, but two things are deliberately avoided:

    * **no server-side ``ORDER BY``.** A top-N sort over tens of thousands of matched rows
      would hold their full ``jsonb`` in ``work_mem`` or spill; the ordering is done in Python
      on ``id`` instead, which is free and gives the same deterministic sample frame.
    * **no ``SELECT ref``.** Only the keys :class:`BindRow` needs are projected, so the bulky
      ``thresholds`` / score fields never cross the wire. ``LIMIT`` still caps the scan.
    """
    sql = [
        "SELECT id, ref->>'surface' AS surface, ref->>'language' AS language,",
        "       ref->>'entity_id' AS entity_id, ref->>'decision_path' AS decision_path,",
        "       ref->>'doc_id' AS doc_id, ref->>'chunk_id' AS chunk_id,",
        "       (ref->>'llm_pick_index')::int AS llm_pick_index,",
        "       (ref->>'candidate_count')::int AS candidate_count,",
        "       ref->'candidates' AS candidates",
        "  FROM km.audit_log WHERE action = :action",
    ]
    params: dict[str, Any] = {"action": BIND_ACTION, "lim": hard_limit}
    if decision_path:
        sql.append(" AND ref->>'decision_path' = :dp")
        params["dp"] = decision_path
    if require_llm_pick:
        sql.append(" AND ref->>'llm_pick_index' IS NOT NULL")
    if entity_ids:
        sql.append(" AND ref->>'entity_id' = ANY(:eids)")
        params["eids"] = list(entity_ids)
    sql.append(" LIMIT :lim")
    rows = conn.execute(text(" ".join(sql)), params).all()
    out: list[BindRow] = []
    for r in rows:
        parsed = parse_bind_row(
            int(r.id),
            {
                "surface": r.surface,
                "language": r.language,
                "entity_id": r.entity_id,
                "decision_path": r.decision_path,
                "doc_id": r.doc_id,
                "chunk_id": r.chunk_id,
                "llm_pick_index": r.llm_pick_index,
                "candidate_count": r.candidate_count,
                "candidates": r.candidates,
            },
        )
        if parsed is not None:
            out.append(parsed)
    out.sort(key=lambda b: b.audit_id)
    return out


def stratified_sample(rows: list[BindRow], n: int, seed: int) -> list[BindRow]:
    """Seeded, stratified draw by (tie-group size, winning ``via``).

    Round-robin across strata so the small, decision-relevant strata (4- and 5-way ties, the
    ``ann`` arm) are represented rather than swamped by the 2-way ``trgm`` majority.
    """
    if n <= 0 or len(rows) <= n:
        return list(rows)
    rnd = random.Random(seed)
    strata: dict[tuple[int, str], list[BindRow]] = collections.defaultdict(list)
    for row in rows:
        via = ""
        if row.llm_pick_index is not None:
            via = str(row.candidates[row.llm_pick_index - 1].get("via") or "")
        strata[(row.tie_group_size, via)].append(row)
    for bucket in strata.values():
        rnd.shuffle(bucket)
    picked: list[BindRow] = []
    keys = sorted(strata)
    while len(picked) < n:
        progressed = False
        for key in keys:
            bucket = strata[key]
            if bucket:
                picked.append(bucket.pop())
                progressed = True
                if len(picked) == n:
                    break
        if not progressed:
            break
    picked.sort(key=lambda r: r.audit_id)
    return picked


# ---------------------------------------------------------------------------
# context + display reconstruction
# ---------------------------------------------------------------------------
def hydrate_display(conn, rows: list[BindRow]) -> None:
    """Fill ``BindRow.display`` from ``km.entities`` — the exact dicts ``_disambiguate`` builds.

    Includes the production fallback: an entity row that no longer exists renders as
    ``str(entity_id)`` with empty type/description (this is what the worker would do, and it
    matters for candidates the merge campaign has since retired).
    """
    ids = {c["entity_id"] for r in rows for c in r.candidates}
    if not ids:
        return
    found = {
        str(r.entity_id): r
        for r in conn.execute(
            text(
                "SELECT entity_id, canonical_name, entity_type, description "
                "FROM km.entities WHERE entity_id = ANY(:ids)"
            ),
            {"ids": [UUID(i) for i in ids]},
        ).all()
    }
    for row in rows:
        row.display = [
            {
                "canonical_name": found[c["entity_id"]].canonical_name
                if c["entity_id"] in found
                else c["entity_id"],
                "entity_type": found[c["entity_id"]].entity_type if c["entity_id"] in found else "",
                "description": found[c["entity_id"]].description if c["entity_id"] in found else "",
            }
            for c in row.candidates
        ]


def context_from_payload(payload: dict, surface: str, language: str) -> str | None:
    """The representative ``quote`` ``build_resolve_prep`` would have used for this surface.

    Mirrors ``surf_meta.setdefault`` exactly: FIRST claim in payload order whose
    ``(entity_surface.casefold(), language)`` key matches. Falls back to a casefold-only match
    (language is stamped per claim and can differ across the doc's chunks) and reports which.
    """
    claims = payload.get("claims") or []
    key = (surface.casefold(), language)
    for c in claims:
        surf = c.get("entity_surface")
        if surf is None:
            continue
        if (str(surf).casefold(), str(c.get("language") or "")) == key:
            return str(c.get("quote") or "") or None
    for c in claims:
        surf = c.get("entity_surface")
        if surf is not None and str(surf).casefold() == surface.casefold():
            return str(c.get("quote") or "") or None
    return None


def hydrate_context(conn, rows: list[BindRow]) -> dict[str, int]:
    """Fill ``BindRow.context`` from ``km.chunk_extractions``. Returns skip-reason counts."""
    stats: collections.Counter[str] = collections.Counter()
    chunk_ids = sorted({r.chunk_id for r in rows if r.chunk_id})
    payloads: dict[str, dict] = {}
    for i in range(0, len(chunk_ids), 500):
        batch = chunk_ids[i : i + 500]
        for r in conn.execute(
            text("SELECT chunk_id, payload FROM km.chunk_extractions WHERE chunk_id = ANY(:ids)"),
            {"ids": [UUID(c) for c in batch]},
        ).all():
            payloads[str(r.chunk_id)] = r.payload or {}
    for row in rows:
        if not row.chunk_id:
            stats["no_chunk_id"] += 1
            continue
        payload = payloads.get(row.chunk_id)
        if payload is None:
            stats["chunk_extraction_missing"] += 1
            continue
        ctx = context_from_payload(payload, row.surface, row.language)
        if not ctx:
            stats["surface_not_in_payload"] += 1
            continue
        row.context = ctx
        stats["ok"] += 1
    return dict(stats)


# ---------------------------------------------------------------------------
# ordering
# ---------------------------------------------------------------------------
def as_candidates(records: list[dict]) -> list[Candidate]:
    return [
        Candidate(
            entity_id=UUID(c["entity_id"]),
            score=float(c.get("score") or 0.0),
            via=str(c.get("via") or ""),
            ann_cosine=c.get("ann_cosine"),
        )
        for c in records
    ]


def apply_order(row: BindRow, order_variant: str) -> list[int]:
    """Return the candidate positions (0-based into ``row.candidates``) in prompt order.

    ``ledger`` is the stored order — which IS the deployed ``(-score, entity_id.hex)`` order.
    ``salted`` re-orders through the real ``blocking.order_candidates`` with
    ``resolution.candidate_order_salted_tiebreak = true``.
    """
    if order_variant == "ledger":
        return list(range(len(row.candidates)))
    if order_variant != "salted":
        raise ValueError(f"unknown order variant {order_variant!r}")
    pos_by_id = {c["entity_id"]: i for i, c in enumerate(row.candidates)}
    ordered = order_candidates(
        as_candidates(row.candidates),
        surface=row.surface,
        cfg={"resolution": {"candidate_order_salted_tiebreak": True}},
    )
    return [pos_by_id[str(c.entity_id)] for c in ordered]


# ---------------------------------------------------------------------------
# replay
# ---------------------------------------------------------------------------
@dataclass
class ReplayResult:
    audit_id: int
    variant: str
    prompt_variant: str
    order_variant: str
    surface: str
    ledger_entity_id: str
    ledger_pick_index: int | None
    tie_group_size: int
    candidate_count: int
    order_truncation_affected: bool
    ordered_entity_ids: list[str]
    reply: str | None
    picked_entity_id: str | None
    picked_index: int | None  # 1-based, in the VARIANT's ordering
    label: str | None
    error: str | None = None
    #: Did the pick land INSIDE the exact-score tie group? Derived, never passed in.
    #: Score always dominates every ordering (ledger and salted alike), so the tie group
    #: occupies slots ``1..tie_group_size`` under BOTH — which is what makes this a
    #: one-comparison test rather than a set membership lookup.
    picked_in_tie_set: bool = False

    def __post_init__(self) -> None:
        self.picked_in_tie_set = (
            self.picked_index is not None and self.picked_index <= self.tie_group_size
        )


def replay_one(
    llm,
    row: BindRow,
    *,
    prompt_variant: str,
    order_variant: str,
    model: str,
    max_tokens: int,
    labels: dict[str, str],
) -> ReplayResult:
    positions = apply_order(row, order_variant)
    display = [row.display[p] for p in positions]
    ids = [UUID(row.candidates[p]["entity_id"]) for p in positions]
    messages = build_messages(
        surface=row.surface,
        context=row.context,
        display=display,
        prompt_variant=prompt_variant,
    )
    reply: str | None = None
    error: str | None = None
    picked: UUID | None = None
    try:
        reply = llm.generate(
            messages,
            model=model,
            max_tokens=max_tokens,
            # Owner ruling 2026-09-14 (Fable round-2 MAJOR-1): the TWIN of the production
            # disambiguator (`resolve._disambiguate`, 64 tokens). Without the flag every
            # replayed row reads `empty_answer` on a thinking-by-default serve — a
            # non-reading dressed as a measurement.
            extra_body={**CACHE_BUST, **thinking_kwargs(False)},
        )
        picked = parse_disambiguator_pick(reply, ids)
    except LLMEmptyAnswer:
        # Same degradation `_disambiguate` applies: a model that cannot answer is never read
        # as agreement to merge (invariant 4, split over merge).
        error = "empty_answer"
    except Exception as exc:  # noqa: BLE001 — one bad row must not lose the campaign
        error = f"{type(exc).__name__}: {exc}"
    picked_index = None
    if picked is not None:
        picked_index = ids.index(picked) + 1
    return ReplayResult(
        audit_id=row.audit_id,
        variant=f"{prompt_variant}:{order_variant}",
        prompt_variant=prompt_variant,
        order_variant=order_variant,
        surface=row.surface,
        ledger_entity_id=row.entity_id,
        ledger_pick_index=row.llm_pick_index,
        tie_group_size=row.tie_group_size,
        candidate_count=row.candidate_count,
        order_truncation_affected=row.order_truncation_affected,
        ordered_entity_ids=[str(i) for i in ids],
        reply=reply,
        picked_entity_id=str(picked) if picked is not None else None,
        picked_index=picked_index,
        label=labels.get(row.entity_id),
        error=error,
    )


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------
def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def summarize(results: list[ReplayResult], rows: list[BindRow]) -> dict:
    """Per-variant pick distribution, slot-1 rate by tie size, label agreement, pairwise."""
    by_variant: dict[str, list[ReplayResult]] = collections.defaultdict(list)
    for r in results:
        by_variant[r.variant].append(r)

    variants: dict[str, dict] = {}
    for name, rs in sorted(by_variant.items()):
        ok = [r for r in rs if r.error is None]
        picks = [r for r in ok if r.picked_entity_id is not None]
        hist = collections.Counter(r.picked_index for r in picks)
        # Slot-1 concentration by tie-group size — the OI-151 flip-gate number.
        #
        # ⚠ THE DENOMINATOR IS THE WHOLE MEASUREMENT. ``chance = 1/size`` is the probability
        # of slot 1 *given that the pick landed in the tie group at all*; a candidate outside
        # the tie group was never a 1/size draw. Dividing slot-1 hits by ALL picks therefore
        # falls whenever a variant simply moves picks onto non-tied candidates — which reads
        # as de-biasing when nothing about the position bias has changed. ``within_tie`` is
        # the flip-gate metric and is the one to compare against ``chance``; ``rate`` (all
        # picks) is kept as a secondary, and ``n_outside_tie`` makes the difference legible.
        #
        # Rows whose tie group runs past the stored top-5 are excluded entirely (a full
        # re-order could have changed the candidate SET, which this replay cannot rebuild).
        slot1: dict[str, dict] = {}
        eligible = [r for r in ok if not r.order_truncation_affected]
        for size in sorted({r.tie_group_size for r in eligible if r.tie_group_size >= 2}):
            grp = [r for r in eligible if r.tie_group_size == size]
            bound = [r for r in grp if r.picked_index is not None]
            within = [r for r in bound if r.picked_in_tie_set]
            hits = sum(1 for r in bound if r.picked_index == 1)
            slot1[str(size)] = {
                "n": len(grp),
                "n_picked": len(bound),
                "n_within_tie": len(within),
                "n_outside_tie": len(bound) - len(within),
                "slot1": hits,
                # PRIMARY: conditional on picking inside the tie set — comparable to `chance`.
                "within_tie_slot1_rate": _rate(hits, len(within)),
                # SECONDARY: over every pick. NOT comparable to `chance`.
                "rate": _rate(hits, len(bound)),
                "chance": round(1.0 / size, 4),
            }
        # agreement with the deployed ledger bind (the non-determinism / drift floor).
        agree = sum(1 for r in ok if r.picked_entity_id == r.ledger_entity_id)
        labelled: dict[str, dict] = {}
        for cls in LABEL_CLASSES:
            grp = [r for r in ok if r.label == cls]
            rebind = sum(1 for r in grp if r.picked_entity_id == r.ledger_entity_id)
            labelled[cls] = {
                "n": len(grp),
                "rebound_same_entity": rebind,
                "split": len(grp) - rebind,
                # For false_bind rows a SPLIT is the desired outcome; for synonym rows a
                # rebind is. Both are reported raw so the trade-off is visible, never a
                # single collapsed "accuracy".
                "desired_rate": _rate(len(grp) - rebind, len(grp))
                if cls == "false_bind"
                else _rate(rebind, len(grp)),
            }
        variants[name] = {
            "calls": len(rs),
            "errors": len(rs) - len(ok),
            "error_kinds": dict(collections.Counter(r.error for r in rs if r.error)),
            "new_rate": _rate(len(ok) - len(picks), len(ok)),
            "pick_index_hist": {str(k): v for k, v in sorted(hist.items())},
            "agreement_with_ledger": _rate(agree, len(ok)),
            "slot1_rate_by_tie_size": slot1,
            "labelled": labelled,
        }

    # pairwise variant agreement on the rows both variants answered without error
    pairwise: dict[str, dict] = {}
    names = sorted(by_variant)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            ma = {r.audit_id: r for r in by_variant[a] if r.error is None}
            mb = {r.audit_id: r for r in by_variant[b] if r.error is None}
            shared = sorted(set(ma) & set(mb))
            same = sum(1 for k in shared if ma[k].picked_entity_id == mb[k].picked_entity_id)
            pairwise[f"{a}|{b}"] = {
                "n": len(shared),
                "same": same,
                "rate": _rate(same, len(shared)),
            }

    return {
        "flip_gate_metric": (
            "variants[*].slot1_rate_by_tie_size[*].within_tie_slot1_rate vs .chance — "
            "conditional on the pick landing inside the tie set. '.rate' (all picks) is "
            "secondary and is NOT comparable to chance."
        ),
        "rows_replayed": len(rows),
        "tie_size_distribution": dict(
            sorted(collections.Counter(r.tie_group_size for r in rows).items())
        ),
        "order_truncation_affected_rows": sum(1 for r in rows if r.order_truncation_affected),
        "labelled_rows": dict(
            sorted(collections.Counter(r.label for r in results if r.label).items())
        ),
        "variants": variants,
        "pairwise_agreement": pairwise,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_variants(spec: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        prompt, _, order = item.partition(":")
        order = order or "ledger"
        if prompt not in PROMPT_VARIANTS:
            raise SystemExit(f"unknown prompt variant {prompt!r}; known: {sorted(PROMPT_VARIANTS)}")
        if order not in ORDER_VARIANTS:
            raise SystemExit(f"unknown order variant {order!r}; known: {list(ORDER_VARIANTS)}")
        if (prompt, order) not in out:
            out.append((prompt, order))
    if not out:
        raise SystemExit("--variants selected nothing")
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--decision-path", default="two_high_llm", help="'' for every bind path")
    p.add_argument(
        "--labelled-only",
        action="store_true",
        help="restrict to binds onto the 30 OI-149 hand-labelled entities (the ~43 rows)",
    )
    p.add_argument("--labels", type=Path, default=DEFAULT_LABELS_PATH)
    p.add_argument("--sample", type=int, default=0, help="stratified seeded sample size (0 = all)")
    p.add_argument("--seed", type=int, default=20260807)
    p.add_argument("--limit", type=int, default=200, help="hard cap on replayed rows")
    p.add_argument("--concurrency", type=int, default=4, help="≤8 per Spark host (owner rule)")
    p.add_argument("--variants", default=",".join(DEFAULT_VARIANTS))
    p.add_argument("--model", default=None, help="override the generate_model() resolution")
    p.add_argument("--out", type=Path, default=None, help="output prefix (.jsonl + .summary.json)")
    p.add_argument("--dry-run", action="store_true", help="print 3 prompts per variant, no calls")
    p.add_argument("--verbose", action="store_true")
    return p


def _load_rows(
    args, toml: dict, labels: dict[str, str]
) -> tuple[list[BindRow], dict[str, int], dict]:
    from km.common.db import get_engine

    if args.sample and args.limit and args.limit < args.sample:
        # --limit is the safety cap on model-plane spend; silently trimming a stratified
        # sample to it would drop whole strata off the tail and quietly bias the campaign.
        raise SystemExit(
            f"--limit {args.limit} is below --sample {args.sample}; raise --limit (it is the "
            f"hard cap on replayed rows, applied AFTER stratification)"
        )

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        conn.execute(text("SET default_transaction_read_only = on"))
        conn.execute(text("SET statement_timeout = '300s'"))
        conn.execute(text("SET work_mem = '32MB'"))
        # The FIDELITY STOP runs on the EFFECTIVE plane and BEFORE any row is read, so a
        # divergent km.config overlay costs one query rather than a whole campaign.
        settings = effective_settings(conn, toml, model_override=args.model)
        rows = fetch_bind_rows(
            conn,
            decision_path=args.decision_path or None,
            require_llm_pick=bool(args.decision_path == "two_high_llm"),
            entity_ids=sorted(labels) if args.labelled_only else None,
        )
        if args.sample:
            rows = stratified_sample(rows, args.sample, args.seed)
        if args.limit and len(rows) > args.limit:
            rows = rows[: args.limit]
        hydrate_display(conn, rows)
        ctx_stats = hydrate_context(conn, rows)
    replayable = [r for r in rows if r.context]
    return replayable, ctx_stats, settings


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s"
    )
    cfg = load_config()
    labels = load_labels(args.labels)
    variants = parse_variants(args.variants)

    # Every replay-governing setting (candidate cap, output budget, endpoint) is resolved on
    # the EFFECTIVE plane inside _load_rows — the plane `km worker` snapshots.
    rows, ctx_stats, settings = _load_rows(args, cfg.toml, labels)
    model = settings["model"]
    max_tokens = settings["llm_max_tokens"]
    logger.info(
        "rows replayable=%d (context reconstruction %s); variants=%s; model=%s; max_tokens=%d; "
        "config plane=%s%s",
        len(rows),
        ctx_stats,
        [f"{p}:{o}" for p, o in variants],
        model,
        max_tokens,
        settings["config_plane"],
        f"; OVERLAY OVERRIDES km.toml: {settings['overlay_overrides_toml']}"
        if settings["overlay_overrides_toml"]
        else "",
    )
    if not rows:
        logger.error("no replayable rows — nothing to do")
        return 1

    if args.dry_run:
        for prompt_variant, order_variant in variants:
            print(f"\n{'=' * 78}\nVARIANT {prompt_variant}:{order_variant}\n{'=' * 78}")
            for row in rows[:3]:
                positions = apply_order(row, order_variant)
                messages = build_messages(
                    surface=row.surface,
                    context=row.context,
                    display=[row.display[p] for p in positions],
                    prompt_variant=prompt_variant,
                )
                print(
                    f"\n--- audit_id={row.audit_id} surface={row.surface!r} "
                    f"tie_group={row.tie_group_size} ledger_pick={row.llm_pick_index} ---"
                )
                for m in messages:
                    print(f"[{m['role']}]\n{m['content']}")
        print(
            f"\nDRY RUN — no model call was made. {len(rows)} rows would be replayed "
            f"× {len(variants)} variants = {len(rows) * len(variants)} calls."
        )
        return 0

    llm = LLMClient(cfg)
    llm.require_ready()
    lock = threading.Lock()
    done = [0]
    total = len(rows) * len(variants)

    def work(item: tuple[BindRow, str, str]) -> ReplayResult:
        row, prompt_variant, order_variant = item
        res = replay_one(
            llm,
            row,
            prompt_variant=prompt_variant,
            order_variant=order_variant,
            model=model,
            max_tokens=max_tokens,
            labels=labels,
        )
        with lock:
            done[0] += 1
            if done[0] % 25 == 0 or done[0] == total:
                logger.info("… %d/%d calls", done[0], total)
        return res

    jobs = [(row, p, o) for p, o in variants for row in rows]
    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        results = list(pool.map(work, jobs))
    llm.close()

    summary = summarize(results, rows)
    summary["meta"] = {
        "model": model,
        "max_tokens": max_tokens,
        "variants": [f"{p}:{o}" for p, o in variants],
        "decision_path": args.decision_path,
        "labelled_only": args.labelled_only,
        "sample": args.sample,
        "seed": args.seed,
        "limit": args.limit,
        "concurrency": args.concurrency,
        "context_reconstruction": ctx_stats,
        "settings": settings,
        "prompt_deltas": {p: PROMPT_VARIANTS[p] for p, _ in variants},
        "deviations": [
            "extra_body cache-bust (OI-57) added; the deployed worker does not send it",
            "candidate display fields (canonical_name/entity_type/description) read TODAY, "
            "not as of bind time",
            "salted re-order applied to the stored top-5 only; rows whose tie group reaches "
            "slot 5 with candidate_count>5 are excluded from the flip-gate rates",
            "CONTEXT reconstructed from km.chunk_extractions, not stored on the bind row",
            "config plane: candidate cap, llm_max_tokens and the endpoint are all resolved on "
            "the EFFECTIVE config (km.toml ∪ km.config admin_editable overlay), the plane "
            "`km worker` snapshots into StageContext — NOT raw km.toml; "
            f"overlay_overrides_toml={settings['overlay_overrides_toml']}",
        ],
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        jsonl = args.out.with_suffix(".jsonl")
        with jsonl.open("w", encoding="utf-8") as fh:
            for r in results:
                fh.write(json.dumps(r.__dict__, ensure_ascii=False) + "\n")
        args.out.with_suffix(".summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        logger.info("wrote %s and %s", jsonl, args.out.with_suffix(".summary.json"))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
