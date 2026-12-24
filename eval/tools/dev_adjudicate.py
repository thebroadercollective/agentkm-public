#!/usr/bin/env python3
"""Machine-assisted review-queue adjudication (DEV UNBLOCK ONLY — scoped deviation).

WHY THIS EXISTS
---------------
The live ``km`` review queue holds 7,151 open ``attribute_proposal`` items and 873
open ``entity_merge`` items. Every single attribute row is ``status='proposed'``
(ZERO canonical), and ``km/claims/contradict.py`` joins
``km.attributes a ON ... a.status = 'canonical'`` — so the contradiction engine
currently loads **no candidate claims at all** and the tension engine is structurally
dark. Dev/test of tensions cannot proceed until attributes are canonicalized.

This tool drives an LLM over those queues and applies the decisions through the SAME
functions the human review API uses. **It is a recorded, scoped deviation from
invariant 3 (humans adjudicate)** — never a substitute for it. Two properties make
that deviation safe to carry:

1. Every write is tagged ``actor='dev-llm-adjudication'`` (:data:`ACTOR`) in
   ``km.review_items.decided_by`` AND in ``km.audit_log.actor``, plus a companion
   ``dev_adjudicate.decision`` audit row carrying the FULL pre-state, so the entire
   set is identifiable and revertible by the single script in :data:`REVERT_SQL`.
   No human user_id is ever written.
2. The policy is asymmetric, per owner direction and invariant 4:
   *canonicalize attributes freely, merge entities conservatively.*

POLICY
------
* **Attributes** — accept (``status='canonical'``) by default. A reject
  (``status='suppressed'``) requires an explicit high-confidence model verdict.
  Low risk: a wrongly-canonical attribute only makes an extra group visible to the
  contradiction engine; it destroys nothing and is one UPDATE away from reversal.
* **Entity merges** — a THREE-tier deterministic gate runs BEFORE the model, and the
  model can only ever *confirm*, never *originate*, a merge:
    - ``TIER_BLOCKED``  — never merged, no model call (names differ, self-merge, or
      the proposed winner is itself provisional).
    - ``TIER_HELD``     — name matches but the plane (``entity_class``) or a concrete
      ``entity_type`` conflicts; left open for a human unless ``--allow-held``.
    - ``TIER_ELIGIBLE`` — normalized-name-equal, same plane, compatible type; the
      model must return ``accept`` with confidence ≥ ``--merge-threshold``.
  A model ``reject`` verdict **defers** (leaves the item open) rather than closing it:
  closing a merge item as rejected is itself a judgment a machine should not make.

  MEASURED (2026-07-20, live ``km``): the resolver's ``ref.score`` is **not evidence**.
  It reads 1.0 for pairs like ``Cyanogen bromide`` / ``Cyclosarin`` and
  ``Ustyurt Plateau`` / ``V-series nerve agent``. The gate therefore ignores ``score``
  entirely and keys on canonical-name identity.

MODEL
-----
The adjudication plane's endpoint for the current ``[system].phase`` (s117:
``campaign.phase_endpoints`` — ``[extraction].endpoints[0]`` in ingestion,
``[adjudication].retrieval_endpoint`` in retrieval), SCREENED by the serve-identity door
(OI-474: the engine-reported root must be ``[adjudication].certified_root``, or
``--allow-uncertified-endpoint`` records the run), reached ONLY through
``km.common.llm.LLMClient`` / LiteLLM. No external API (invariant 6). Every request
carries ``{"cache": {"no-cache": true}}`` (OI-57: the LiteLLM response cache has
silently invalidated measurements twice).

USAGE
-----
    set -a; . /etc/km/env; set +a
    .venv/bin/python eval/tools/dev_adjudicate.py --limit 200            # dry run
    .venv/bin/python eval/tools/dev_adjudicate.py --kind merge --limit 50
    .venv/bin/python eval/tools/dev_adjudicate.py --apply --limit 500    # writes
    .venv/bin/python eval/tools/dev_adjudicate.py --apply --all          # whole queue

**Scope is explicit-or-error (OI-173).** Exactly one of ``--limit N`` / ``--all`` is
required on any adjudication run; there is no default. The 200-item default that used to
exist turned an unflagged "full pass" into a capped probe whose decisions had to be
separated out of the census afterwards by hand.

``--dry-run`` is the default and writes NOTHING. ``--apply`` commits one transaction
per item (matching ``POST /admin/review/batch``'s per-item isolation) and is
resumable: already-``decided`` items are skipped, so re-running continues where it
stopped.

REVERSAL ORDERING (G3, 2026-08-04)
----------------------------------
The reversal path retained by D-IMPL-131 term 1 is NOT unconditional any more. Human
attribute merges (D-IMPL-132 / OI-72) tombstone their loser as
``status='merged', merged_into=<winner>``, and this tool's revert restores the RECORDED
pre-state (``proposed``) without touching ``merged_into`` — so running it over a human
merge produces a tombstone neither ``unmerge_attributes`` nor a re-sweep can recover.
``--sweep`` and ``--print-revert`` therefore REFUSE while any dev-decision attribute is
``status='merged'``, and ``--verify-clean`` reports that state (and the wedged
``proposed`` + ``merged_into`` state) as a residual instead of blessing it. The rule is:
**replay the human ``attribute.unmerge`` reversals FIRST, then the machine sweep.**
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT))

from km.claims.adjudication import verdict as V  # noqa: E402  (needs the sys.path above)

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

#: The single actor tag identifying EVERY row this tool writes. Deliberately not a
#: username and not a role — it must never be mistakable for human judgment.
ACTOR = "dev-llm-adjudication"

#: Companion audit action carrying the pre-state needed for a self-contained revert.
DECISION_AUDIT_ACTION = "dev_adjudicate.decision"


def default_model(toml: dict | None = None) -> str:
    """``--model``'s default: the ADJUDICATION plane's endpoint for the current ``[system].phase``.

    s117 (F1, Fable r1 fold): it read ``[extraction].endpoints[0]`` in every phase, so in the
    retrieval phase the default named an engine nothing serves and the OI-474 door refused it as
    unreadable. It now resolves through the SAME reader the campaign uses for the plane's endpoint
    set, :func:`km.claims.adjudication.campaign.phase_endpoints` (ingestion ->
    ``[extraction].endpoints``; retrieval -> ``[adjudication].retrieval_endpoint``, no fallback),
    and takes its first member. History below.

    ⚠ It was the constant ``DEFAULT_MODEL = "km-extract-2"`` — "the idle second extract
    endpoint, so extraction/synthesis load is untouched". That engine was RETIRED on
    2026-09-20 (OI-434): extraction is ONE tensor-parallel engine spanning both GPUs, nothing
    answers on the old alias, and there is no idle sibling to hide behind any more. Read from
    `[extraction].endpoints` exactly as `km.claims.adjudication.campaign.phase_endpoints`
    does, so the next re-serve needs no edit here either.

    ⚠ Consequence to keep in mind, not a defect: in the ingestion phase this tool shares ONE
    engine with extraction. Run it when the extract queue is idle, or accept that it competes for the
    engine's 16 admission slots.
    """
    from km.claims.adjudication.campaign import phase_endpoints

    if toml is None:
        from km.common.config import load_config

        toml = load_config().toml
    _phase, endpoints = phase_endpoints(toml)
    if not endpoints:
        raise SystemExit(
            "no adjudication endpoint resolves for the current [system].phase "
            "(phase_endpoints returned none) — pass --model"
        )
    return endpoints[0]


#: OI-57 — bust the LiteLLM response cache on every call.
NO_CACHE: dict[str, Any] = {"cache": {"no-cache": True}}

TIER_ELIGIBLE = "eligible"
TIER_HELD = "held"
TIER_BLOCKED = "blocked"

#: OI-173 — the two deterministic floors that turn a model REJECT into an accept. They are
#: recorded on the Decision (and therefore in the report) instead of being buried in a
#: ``why`` substring: on the run, **10,395 of 41,217 model REJECTs (25.2%) were overridden to
#: accept by ``--reject-max-claims 1`` — 13.6% of the 76,471 attribute accepts — carrying
#: 47,994 claims**, and nothing in the summary block said so. (47,994 is the CLAIMS CARRIED,
#: not an accept count; the two were transposed here until 2026-08-04. D-IMPL-131 term 3.)
OVERRIDE_MULTI_CLAIM = "multi-claim"
OVERRIDE_NO_REJECT = "no-reject"

#: The ``why`` prefixes the two floors wrote BEFORE ``Decision.override`` existed. The
#: session-22 reports are committed evidence and carry no ``override`` key; without this
#: fallback :func:`summarize` would re-read them and report 0 overrides, which is exactly
#: the silence OI-173 is about. Keyed by prefix so a rewording of the suffix cannot break it.
_LEGACY_OVERRIDE_PREFIXES = (
    ("reject overridden (multi-claim", OVERRIDE_MULTI_CLAIM),
    ("reject suppressed (--no-reject)", OVERRIDE_NO_REJECT),
)


def decision_override(record: dict) -> str:
    """The override label for one decision record, tolerating pre-OI-173 report rows.

    New rows carry ``override`` explicitly. Old rows carry it only as a ``why`` prefix, so
    a committed report stays self-reporting when it is re-summarized.
    """
    explicit = record.get("override")
    if explicit:
        return str(explicit)
    if "override" in record:
        # Present and empty: the row was written by a version that records the field, so its
        # emptiness is a statement. Do NOT second-guess it from prose.
        return ""
    why = str(record.get("why") or "")
    for prefix, label in _LEGACY_OVERRIDE_PREFIXES:
        if why.startswith(prefix):
            return label
    return ""


#: Companion audit action recording that a sweep/revert ran (persisted marker, OI-107).
SWEEP_AUDIT_ACTION = "dev_adjudicate.sweep"

#: The revert actor tag. NB: excluded from reset-dev.sh guard 3 (it only ever writes
#: 'entity.unmerge' + 'dev_adjudicate.sweep', neither in the guard's action list).
REVERT_ACTOR = f"{ACTOR}-revert"

# The two SQL statements the sweep EXECUTES. They are module-level constants so the
# printable REVERT_SQL reference (below) and the executed sweep (sweep_review_state) share
# the exact same text and can never drift.  No trailing semicolon: executed one-per-call.
REVERT_ATTRIBUTES_SQL = f"""\
UPDATE km.attributes a
   SET status = al.ref->'prior_state'->>'status'
  FROM km.audit_log al
 WHERE al.actor  = '{ACTOR}'
   AND al.action = '{DECISION_AUDIT_ACTION}'
   AND al.ref->>'kind' = 'attribute_proposal'
   AND a.attribute_id = (al.ref->'prior_state'->>'attribute_id')::uuid"""

REVERT_REVIEW_ITEMS_SQL = f"""\
UPDATE km.review_items
   SET status = 'open', decided_by = NULL, decided_at = NULL, decision = NULL
 WHERE decided_by = '{ACTOR}'"""

REVERT_SQL = f"""
-- =====================================================================
-- REVERT the ENTIRE dev-llm-adjudication set.  Run inside one psql session,
-- OR simply run:  eval/tools/dev_adjudicate.py --sweep --apply
-- Step 1 MUST run before steps 2-3 (it needs the audit rows intact).
--
-- ORDERING PRECONDITION (G3, 2026-08-04).  Step 2 restores each attribute's RECORDED
-- pre-state and does NOT touch merged_into.  So before ANY of this runs, every HUMAN
-- 'attribute.merge' (D-IMPL-132 / OI-72) sitting on a dev-decision attribute must be
-- replayed back through km.claims.attribute_merge.unmerge_attributes:
--
--     km attributes unmerge --audit-id <attribute.merge audit id>   # newest first
--
-- Otherwise step 2 rewrites a human tombstone to status='proposed' with merged_into still
-- pointing at the winner, which unmerge_attributes then REFUSES to replay (it requires
-- status='merged') -- the human merge becomes unrecoverable.  `--print-revert` and
-- `--sweep` both refuse while any such row exists; `--verify-clean` reports both shapes.
-- =====================================================================

-- 1. ENTITY MERGES — SQL cannot reverse these; replay the merge's own reversal
--    record through km.claims.merge.unmerge_entities (it restores claims,
--    relation endpoints, dropped relations, aliases, identifiers, counts and
--    re-attaches clusters).  Enumerate them with:
--
--      SELECT id, ref FROM km.audit_log
--       WHERE actor = '{ACTOR}' AND action = 'entity.merge'
--       ORDER BY id DESC;              -- reverse chronological order matters
--
--    then, in Python (⚠ OI-204/OI-147: thread BOTH identity flags, or a post-flip
--    unmerge re-attaches claims on UNfolded / un-intervalled cluster keys):
--      from km.claims.merge import unmerge_entities
--      from km.claims.compare import interval_compare_enabled
--      from km.claims.resolve import _polarity_fold_enabled
--      from km.common.config import load_config
--      from km.graph.contract.levers import graph_levers
--      toml = load_config().toml
--      unmerge_entities(conn, audit_ref=<ref>, actor='{REVERT_ACTOR}', by='run', graph=graph_levers(toml),
--                       fold=_polarity_fold_enabled(toml),
--                       intervals=interval_compare_enabled(toml))
--    (eval/tools/dev_adjudicate.py --revert-merges does exactly this loop; --sweep
--     does the merges THEN steps 2-3 and writes a '{SWEEP_AUDIT_ACTION}' marker.)

BEGIN;

-- 2. ATTRIBUTES — restore the recorded pre-state (always 'proposed' in this run).
{REVERT_ATTRIBUTES_SQL};

-- 3. REVIEW ITEMS — reopen every item this tool decided.
{REVERT_REVIEW_ITEMS_SQL};

-- 4. Verify (or run --verify-clean). All must return 0 before an acceptance/run campaign.
--    SELECT count(*) FROM km.review_items WHERE decided_by = '{ACTOR}';
--    -- attributes: check the ones THIS TOOL canonicalized (join the decision audit
--    -- rows), NOT bare status='canonical' — at run scale humans legitimately
--    -- canonicalize attributes too, and a bare count would falsely flag those.
--    SELECT count(*) FROM km.attributes a
--      JOIN km.audit_log al ON a.attribute_id=(al.ref->'prior_state'->>'attribute_id')::uuid
--     WHERE al.actor='{ACTOR}' AND al.action='{DECISION_AUDIT_ACTION}'
--       AND al.ref->>'kind'='attribute_proposal' AND a.status='canonical';
--    SELECT count(*) FROM km.entities    WHERE status = 'merged'
--      AND entity_id IN (SELECT (ref->>'loser')::uuid FROM km.audit_log
--                         WHERE actor = '{ACTOR}' AND action = 'entity.merge');

COMMIT;

-- NOTE: the audit_log rows themselves are NEVER deleted (append-only trail).
--       Contradict jobs enqueued as a side effect are idempotent; re-running the
--       walk after a revert re-derives from whatever the attribute status then is.
"""


def decision_ref(
    *,
    kind: str,
    action: str,
    dec: Decision,
    model: str,
    no_model: bool,
    prior_state: dict,
    tier: str | None = None,
    serve: dict | None = None,
) -> dict:
    """Build the ``dev_adjudicate.decision`` audit ref, honestly (OI-107).

    ``serve`` (OI-474) is the serve-identity door's reading (:func:`screen_model_serve`):
    the engine-reported roots, whether they were the certified one, the permission marker and
    the ``config_sha`` that marker MOVES. Present only when a screen ran — i.e. when a model
    was consulted; a ``--no-model`` decision asked no serve and carries no key.

    When ``no_model`` is set the model was NEVER contacted, so ``model`` is recorded as
    ``None`` and ``model_consulted`` as ``False`` — the old code wrote the CONFIGURED model
    name unconditionally, which read (in three authoritative docs) as though a model had
    adjudicated 7,151 attributes that in fact got a blanket policy accept-all.
    """
    ref: dict[str, Any] = {
        "kind": kind,
        "action": action,
        "model": None if no_model else model,
        "model_consulted": not no_model,
        "confidence": dec.confidence,
        "fallback": dec.fallback,
        "why": dec.why,
        "prior_state": prior_state,
    }
    if tier is not None:
        ref["tier"] = tier
    if serve is not None:
        ref["serve"] = serve
    return ref


# ---------------------------------------------------------------------------
# the serve-identity door (OI-474, OI-421's family)
# ---------------------------------------------------------------------------
def screen_model_serve(
    model: str, *, allow_uncertified: bool, log: Any = print, toml: dict | None = None
) -> dict:
    """Ask the ENGINE which weights answer ``model``; refuse unless they are certified.

    This tool writes machine adjudication decisions through the human review API's own
    ``_apply_effect``, so the question OI-421's door asks of a campaign applies here too: a
    NAME is not an identity (the weights behind ``km-generate`` changed under the alias,
    D-IMPL-288). Nothing is re-implemented — the config is the production reader's
    (:meth:`CampaignConfig.load`, which always fills ``[adjudication].certified_root``, so
    there is no "no door" config here) with ``model`` as its one endpoint, and the door is the
    library's :func:`km.claims.adjudication.campaign.screen_serve`:

    * the engine reports ``[adjudication].certified_root`` => proceed, ``serve_certified``;
    * a KNOWN different root => REFUSE unless ``allow_uncertified``
      (``--allow-uncertified-endpoint``, campaign's flag of the same name), in which case the
      marker is set and the ``config_sha`` MOVES, so no row can claim the certified serve;
    * an UNREADABLE or ambiguous root => REFUSE whatever the permission (no bypass).

    ⚠ ``config_sha`` is CAMPAIGN's nine-field scoring identity read from km.toml, stamped so the
    record says WHICH serve answered (OI-474's named permission moves it; a certified serve leaves
    it at ``CERTIFIED_CONFIG_SHA``). It is NOT an identity of this tool's own prompts and policy.
    Pool eligibility is decided by ACTION NAME, not by this sha: ``dev_adjudicate.decision`` rows
    (:data:`DECISION_AUDIT_ACTION`) never join the ``adjudication.decision`` rule-1c pool (the
    ``km.claims.adjudication`` qa / writeback readers select only that action), certified serve
    or not.

    Returns the reading every decision ref of the run then carries (``serve``). Raises
    ``SystemExit`` with the door's own message on a refusal.
    """
    from km.claims.adjudication import campaign as C

    # load() errors (e.g. `[adjudication].replicates`) propagate with their own cause; only the
    # DOOR's refusal is relabelled.
    cfg = C.CampaignConfig.load(toml, endpoint=model, allow_uncertified=allow_uncertified)
    try:
        # log=None: the library's WARN names `run_campaign`'s run-level audit row, which this tool
        # does not write — the tool emits its OWN warning below, stating what THIS run records.
        cfg = C.screen_serve(cfg, permitted=allow_uncertified, log=None)
    except ValueError as exc:
        raise SystemExit(f"dev_adjudicate (OI-474): {exc}") from exc
    if cfg.uncertified_endpoint and log:
        shown = ", ".join(f"{ep} -> {root}" for ep, root in cfg.serve_roots_dict().items())
        log(
            f"!! WARN: UNCERTIFIED SERVE — {shown} != certified {cfg.certified_root} "
            "([adjudication].certified_root), permitted explicitly (--allow-uncertified-endpoint). "
            "Every dev_adjudicate.decision ref of this run carries `serve` with the marker "
            f"{cfg.uncertified_endpoint!r} and the MOVED config_sha."
        )
    return {
        "config_sha": cfg.scoring_sha(),
        "serve_certified": bool(cfg.serve_certified),
        "uncertified_endpoint": cfg.uncertified_endpoint,
        "serve_roots": cfg.serve_roots_dict(),
        "certified_root": cfg.certified_root,
        "serve_read_source": cfg.serve_read_source,
    }


# ---------------------------------------------------------------------------
# name normalization
# ---------------------------------------------------------------------------
_PUNCT_RE = re.compile(r"[^\w\s]+", flags=re.UNICODE)
_WS_RE = re.compile(r"[\s_\-]+")


def normalize_name(name: str | None) -> str:
    """Fold a canonical name to a comparison key.

    Case-, punctuation-, whitespace-, hyphen- and underscore-insensitive, with
    Cyrillic romanized through GOST 7.79-B so a Cyrillic surface compares equal to
    the registry's romanized canonical name (``команды`` == ``komandy```).

    Deliberately does NOT strip parentheticals or numeric suffixes:
    ``Ethyldichloroarsine`` and ``Ethyldichloroarsine (ED)`` stay DIFFERENT, and so do
    ``Lewisite 2`` / ``Lewisite (L)`` — collapsing those is exactly the false-merge
    class invariant 4 forbids.
    """
    if not name:
        return ""
    from km.claims.translit import gost_779b, has_cyrillic

    s = unicodedata.normalize("NFKC", name)
    if has_cyrillic(s):
        s = gost_779b(s)
    s = s.casefold()
    s = _PUNCT_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s)
    return s.strip()


# ---------------------------------------------------------------------------
# candidates
# ---------------------------------------------------------------------------
@dataclass
class MergeCandidate:
    item_id: str
    left_entity_id: str
    right_entity_id: str
    left_name: str
    right_name: str
    left_class: str
    right_class: str
    left_type: str
    right_type: str
    left_status: str
    right_status: str
    score: float | None = None
    left_claims: int = 0
    right_claims: int = 0
    surface: str | None = None
    left_aliases: list[str] = field(default_factory=list)
    right_aliases: list[str] = field(default_factory=list)
    left_desc: str = ""
    right_desc: str = ""


@dataclass
class AttributeCandidate:
    item_id: str
    attribute_id: str
    canonical_name: str
    value_type: str
    canonical_unit: str | None
    status: str
    n_claims: int = 0
    value_samples: list[str] = field(default_factory=list)
    quote_samples: list[str] = field(default_factory=list)
    entity_samples: list[str] = field(default_factory=list)


@dataclass
class Decision:
    action: str  # accept | reject | defer
    confidence: float | None = None
    why: str = ""
    fallback: bool = False  # True when the model gave nothing usable
    #: OI-173. Non-empty when a deterministic floor OVERRODE an explicit, at-threshold model
    #: reject: ``OVERRIDE_MULTI_CLAIM`` or ``OVERRIDE_NO_REJECT``. Empty on every decision
    #: the model actually agreed with — an accept with an override is not the same event as
    #: an accept, and the report must be able to tell them apart without parsing prose.
    override: str = ""


# ---------------------------------------------------------------------------
# deterministic merge gate  (runs BEFORE any model call)
# ---------------------------------------------------------------------------
def merge_gate(c: MergeCandidate, *, max_loser_claims: int = 0) -> tuple[str, str]:
    """Classify a merge candidate into eligible / held / blocked.

    ``score`` is intentionally unused — see the module docstring.

    ``max_loser_claims`` is the blast-radius fuse. HAND-AUDIT finding: this corpus
    already contains a resolver-conflated homonym (``Word`` = the AES 32-bit data unit
    AND Microsoft Word), so "identical canonical name" does NOT imply identity. Capping
    the LOSER's claim count at 0 makes an accepted merge claim-neutral — it unions
    aliases and closes the queue item but can never re-bind a claim to the wrong entity,
    which is the expensive, hard-to-detect half of a false merge.
    """
    if str(c.left_entity_id) == str(c.right_entity_id):
        return TIER_BLOCKED, "self-merge (left and right are the same entity)"
    if c.left_status != "active":
        # merge_entities folds RIGHT into LEFT; a provisional winner means we would be
        # consolidating onto an entity that itself has not been confirmed to exist.
        return TIER_BLOCKED, f"winner is provisional (left.status={c.left_status!r})"
    ln, rn = normalize_name(c.left_name), normalize_name(c.right_name)
    if not ln or not rn or ln != rn:
        return TIER_BLOCKED, "canonical name mismatch (score is not evidence — measured)"
    if c.left_class != c.right_class:
        return TIER_HELD, f"cross-plane: entity_class {c.left_class!r} vs {c.right_class!r}"
    if c.left_type != c.right_type and "unknown" not in (c.left_type, c.right_type):
        return TIER_HELD, f"entity_type conflict {c.left_type!r} vs {c.right_type!r}"
    if c.right_claims > max_loser_claims:
        return TIER_HELD, f"loser carries {c.right_claims} claims (> {max_loser_claims})"
    return TIER_ELIGIBLE, "name-identical, same plane, compatible type, claim-neutral loser"


def model_eligible(cands: list[MergeCandidate]) -> list[MergeCandidate]:
    """The subset worth spending a model call on (eligible + held)."""
    return [c for c in cands if merge_gate(c)[0] != TIER_BLOCKED]


# ---------------------------------------------------------------------------
# model response parsing
# ---------------------------------------------------------------------------
_ARRAY_RE = re.compile(r"\[.*\]", flags=re.DOTALL)


def parse_decisions(raw: str) -> dict[str, dict]:
    """Extract ``{id: row}`` from a model reply. Never raises — garbage yields ``{}``.

    A failure to parse is NOT an error condition here: the callers' fallbacks
    (accept-for-attributes, defer-for-merges) are both safe.
    """
    if not raw:
        return {}
    body = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", body, flags=re.DOTALL)
    if fenced:
        body = fenced.group(1).strip()
    m = _ARRAY_RE.search(body)
    if not m:
        return {}
    try:
        rows = json.loads(m.group(0))
    except (ValueError, TypeError):
        return {}
    if not isinstance(rows, list):
        return {}
    out: dict[str, dict] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("id"):
            out[str(row["id"])] = row
    return out


def _confidence(row: dict | None) -> float | None:
    if not row:
        return None
    try:
        return float(row.get("confidence"))
    except (TypeError, ValueError):
        return None


def attribute_action(
    row: dict | None,
    *,
    threshold: float,
    n_claims: int = 1,
    reject_max_claims: int = 1,
    no_reject: bool = False,
) -> Decision:
    """Accept by default; suppress only on a confident explicit reject.

    Two deterministic floors override the model, both from the MEASURED hand audit:
    ``no_reject`` disables suppression entirely, and ``reject_max_claims`` refuses to
    suppress an attribute carrying more claims than that — the model's rejects were
    anti-correlated with value, hitting multi-claim same-entity attributes (exactly the
    contradiction-eligible shape) at ~37%.
    """
    if not row:
        return Decision("accept", None, "no model verdict — default-accept policy", True)
    conf = _confidence(row)
    why = str(row.get("why") or "")[:400]
    if str(row.get("verdict")) == "reject" and conf is not None and conf >= threshold:
        if no_reject:
            return Decision(
                "accept",
                conf,
                f"reject suppressed (--no-reject): {why}",
                override=OVERRIDE_NO_REJECT,
            )
        if n_claims > reject_max_claims:
            return Decision(
                "accept",
                conf,
                f"reject overridden (multi-claim, n={n_claims}): {why}",
                override=OVERRIDE_MULTI_CLAIM,
            )
        return Decision("reject", conf, why)
    return Decision("accept", conf, why)


def merge_action(row: dict | None, *, threshold: float) -> Decision:
    """Merge ONLY on an explicit high-confidence accept; everything else defers."""
    if not row:
        return Decision("defer", None, "no model verdict — conservative default", True)
    conf = _confidence(row)
    why = str(row.get("why") or "")[:400]
    if str(row.get("verdict")) == "accept" and conf is not None and conf >= threshold:
        return Decision("accept", conf, why)
    # A model 'reject' does not close the item: leave it open for a human.
    return Decision("defer", conf, why)


# ---------------------------------------------------------------------------
# prompts
# ---------------------------------------------------------------------------
_ATTR_SYSTEM = (
    "You are triaging proposed ATTRIBUTE NAMES for a bilingual (Russian/English) "
    "technical knowledge base. Each attribute was proposed by an extractor from a "
    "document span. Your job is ONLY to spot names that are not attributes at all "
    "(extractor noise): OCR garbage, a sentence fragment, a bare value with no "
    "predicate, boilerplate, or a name that could never be compared across documents.\n"
    "Default to ACCEPT. Real predicates in either language (definition, определение, "
    "melting_point, publication date, allowed messages) are ACCEPT. Only REJECT what is "
    "clearly not an attribute name, and only when you are confident.\n"
    "Reply with a JSON array ONLY, one object per input id: "
    '[{"id": "<id>", "verdict": "accept"|"reject", "confidence": 0.0-1.0, '
    '"why": "<=15 words"}]'
)

_MERGE_SYSTEM = (
    "You are confirming ENTITY DUPLICATE pairs for a bilingual (Russian/English) "
    "technical knowledge base. Each pair has ALREADY passed a strict name-identity "
    "filter; you are the second opinion, not the proposer.\n"
    "Answer ACCEPT only if the two records denote THE SAME real-world thing and merging "
    "them cannot lose a distinction (same version, same standard, same person, same "
    "chemical). Answer REJECT if the identical name is a homonym, a different version or "
    "edition, a part vs its whole, a standard vs its implementation, or you are unsure.\n"
    "A wrong merge is far more costly than an unmerged pair. When in doubt, REJECT.\n"
    "Reply with a JSON array ONLY, one object per input id: "
    '[{"id": "<id>", "verdict": "accept"|"reject", "confidence": 0.0-1.0, '
    '"why": "<=15 words"}]'
)


def _clip(s: str | None, n: int) -> str:
    s = (s or "").replace("\n", " ").strip()
    return s[:n]


def build_attribute_prompt(batch: list[AttributeCandidate]) -> list[dict]:
    items = [
        {
            "id": c.item_id,
            "attribute_name": c.canonical_name,
            "value_type": c.value_type,
            "unit": c.canonical_unit,
            "claims": c.n_claims,
            "example_values": [_clip(v, 120) for v in c.value_samples[:4]],
            "example_quotes": [_clip(q, 200) for q in c.quote_samples[:2]],
            "example_entities": [_clip(e, 80) for e in c.entity_samples[:3]],
        }
        for c in batch
    ]
    return [
        {"role": "system", "content": _ATTR_SYSTEM},
        {"role": "user", "content": json.dumps(items, ensure_ascii=False, indent=1)},
    ]


def build_merge_prompt(batch: list[MergeCandidate]) -> list[dict]:
    items = [
        {
            "id": c.item_id,
            "left": {
                "name": c.left_name,
                "type": c.left_type,
                "plane": c.left_class,
                "claims": c.left_claims,
                "aliases": c.left_aliases[:6],
                "description": _clip(c.left_desc, 300),
            },
            "right": {
                "name": c.right_name,
                "type": c.right_type,
                "plane": c.right_class,
                "claims": c.right_claims,
                "aliases": c.right_aliases[:6],
                "description": _clip(c.right_desc, 300),
            },
            "mention_surface": c.surface,
        }
        for c in batch
    ]
    return [
        {"role": "system", "content": _MERGE_SYSTEM},
        {"role": "user", "content": json.dumps(items, ensure_ascii=False, indent=1)},
    ]


# ---------------------------------------------------------------------------
# DB loading (READ-ONLY)
# ---------------------------------------------------------------------------
_ATTR_SQL = """
SELECT ri.item_id, ri.impact, a.attribute_id, a.canonical_name, a.value_type,
       a.canonical_unit, a.status,
       (SELECT count(*) FROM km.claims c
         WHERE c.attribute_id = a.attribute_id AND c.superseded_by IS NULL) AS n_claims
  FROM km.review_items ri
  JOIN km.attributes a ON a.attribute_id = (ri.ref->>'attribute_id')::uuid
 WHERE ri.kind = 'attribute_proposal' AND ri.status = 'open'
 ORDER BY ri.impact DESC, ri.item_id
 LIMIT :lim OFFSET :off
"""

_ATTR_SAMPLES_SQL = """
SELECT c.value_raw, c.quote, e.canonical_name AS entity_name
  FROM km.claims c
  LEFT JOIN km.entities e ON e.entity_id = c.entity_id
 WHERE c.attribute_id = :a AND c.superseded_by IS NULL
 ORDER BY c.claim_id LIMIT 5
"""

_MERGE_SQL = """
SELECT ri.item_id, ri.ref,
       le.entity_id  AS l_id, le.canonical_name AS l_name, le.entity_class::text AS l_class,
       le.entity_type AS l_type, le.status AS l_status, le.claim_count AS l_claims,
       le.description AS l_desc,
       re.entity_id  AS r_id, re.canonical_name AS r_name, re.entity_class::text AS r_class,
       re.entity_type AS r_type, re.status AS r_status, re.claim_count AS r_claims,
       re.description AS r_desc
  FROM km.review_items ri
  JOIN km.entities le ON le.entity_id = (ri.ref->>'left_entity_id')::uuid
  JOIN km.entities re ON re.entity_id = (ri.ref->>'right_entity_id')::uuid
 WHERE ri.kind = 'entity_merge' AND ri.status = 'open'
 ORDER BY ri.impact DESC, ri.item_id
 LIMIT :lim OFFSET :off
"""

_ALIAS_SQL = (
    "SELECT alias FROM km.entity_aliases WHERE entity_id = :e"
    " ORDER BY seen_count DESC, alias LIMIT 6"
)


def load_attribute_candidates(conn, *, limit: int | None, offset: int) -> list[AttributeCandidate]:
    from sqlalchemy import text

    rows = conn.execute(text(_ATTR_SQL), {"lim": limit, "off": offset}).mappings().all()
    out: list[AttributeCandidate] = []
    for r in rows:
        samples = conn.execute(text(_ATTR_SAMPLES_SQL), {"a": r["attribute_id"]}).mappings().all()
        out.append(
            AttributeCandidate(
                item_id=str(r["item_id"]),
                attribute_id=str(r["attribute_id"]),
                canonical_name=r["canonical_name"],
                value_type=r["value_type"],
                canonical_unit=r["canonical_unit"],
                status=r["status"],
                n_claims=r["n_claims"],
                value_samples=[s["value_raw"] for s in samples if s["value_raw"]],
                quote_samples=[s["quote"] for s in samples if s["quote"]],
                entity_samples=[s["entity_name"] for s in samples if s["entity_name"]],
            )
        )
    return out


def load_merge_candidates(conn, *, limit: int | None, offset: int) -> list[MergeCandidate]:
    from sqlalchemy import text

    rows = conn.execute(text(_MERGE_SQL), {"lim": limit, "off": offset}).mappings().all()
    out: list[MergeCandidate] = []
    for r in rows:
        ref = r["ref"] or {}
        out.append(
            MergeCandidate(
                item_id=str(r["item_id"]),
                left_entity_id=str(r["l_id"]),
                right_entity_id=str(r["r_id"]),
                left_name=r["l_name"],
                right_name=r["r_name"],
                left_class=r["l_class"],
                right_class=r["r_class"],
                left_type=r["l_type"],
                right_type=r["r_type"],
                left_status=r["l_status"],
                right_status=r["r_status"],
                score=ref.get("score"),
                left_claims=r["l_claims"],
                right_claims=r["r_claims"],
                surface=ref.get("surface"),
                left_aliases=[x[0] for x in conn.execute(text(_ALIAS_SQL), {"e": r["l_id"]})],
                right_aliases=[x[0] for x in conn.execute(text(_ALIAS_SQL), {"e": r["r_id"]})],
                left_desc=r["l_desc"] or "",
                right_desc=r["r_desc"] or "",
            )
        )
    return out


# ---------------------------------------------------------------------------
# model driving
# ---------------------------------------------------------------------------
def _ask(llm, messages: list[dict], *, model: str, max_tokens: int, timeout_s: float) -> str:
    raw, finish, stop = llm.generate_verbose(
        messages,
        model=model,
        max_tokens=max_tokens,
        temperature=0.0,
        extra_body=NO_CACHE,
        read_timeout_s=timeout_s,
    )
    if finish == "length" or stop == "repetition_detected":
        # Truncated/looped reply: the parsed subset is still used, the rest falls back.
        print(f"  ! model reply finish={finish!r} stop={stop!r} — partial parse", flush=True)
    return raw


def short_batch_diagnostic(index: int, *, sent: int, parsed: int) -> str | None:
    """OI-173 — the loud line for a batch that came back SHORT, whatever the finish reason.

    The run's only partial-parse signal was :func:`_ask`'s finish/stop check, so a reply
    that simply omitted rows (``finish_reason='stop'``, well-formed JSON, fewer ids than
    were sent) produced no log line at all — and every omitted item silently took the
    default: accept for attributes, defer for merges. Returns ``None`` when nothing was
    lost; ``parsed > sent`` is a DIFFERENT defect (echoed ids that were never sent) and is
    deliberately not netted against a loss.
    """
    lost = sent - parsed
    if lost <= 0:
        return None
    return (
        f"  !! SHORT BATCH {index}: sent {sent} items, parsed {parsed} — {lost} item(s) got "
        f"NO model verdict and took the fallback default (attributes: default-accept; "
        f"merges: defer). OI-173."
    )


# ---------------------------------------------------------------------------
# write path — the REAL review-API functions, one txn per item
# ---------------------------------------------------------------------------
def apply_attribute(
    engine,
    cand: AttributeCandidate,
    dec: Decision,
    *,
    model: str,
    no_model: bool = False,
    serve: dict | None = None,
) -> None:
    """Commit one attribute decision exactly as ``POST /admin/review/{id}/decide`` does."""
    import uuid as _uuid

    from km.api.deps import audit
    from km.api.review import (
        DecideBody,
        _apply_effect,
        _fetch_item,
        _finalize,
        _require_open,
    )

    item_id = _uuid.UUID(cand.item_id)
    with engine.begin() as conn:
        item = _fetch_item(conn, item_id, lock=True)
        _require_open(item)
        body = DecideBody(action=dec.action, note=f"{ACTOR}: {dec.why}"[:500])
        _apply_effect(conn, item, dec.action, actor=ACTOR, by="machine", extra=body)
        _finalize(conn, item, dec.action, body.note, actor=ACTOR)
        audit(
            conn,
            actor=ACTOR,
            action="review.decide",
            ref={
                "item_id": cand.item_id,
                "kind": item["kind"],
                "action": dec.action,
                "note": body.note,
            },
        )
        ref = decision_ref(
            kind="attribute_proposal",
            action=dec.action,
            dec=dec,
            model=model,
            no_model=no_model,
            prior_state={
                "attribute_id": cand.attribute_id,
                "status": cand.status,
                "canonical_name": cand.canonical_name,
            },
            serve=serve,
        )
        ref["item_id"] = cand.item_id
        audit(conn, actor=ACTOR, action=DECISION_AUDIT_ACTION, ref=ref)


def apply_merge(
    engine,
    cand: MergeCandidate,
    dec: Decision,
    *,
    model: str,
    tier: str,
    no_model: bool = False,
    serve: dict | None = None,
) -> None:
    """Commit one merge decision exactly as the human decide route does."""
    import uuid as _uuid

    from km.api.deps import audit
    from km.api.review import _apply_effect, _fetch_item, _finalize, _require_open

    item_id = _uuid.UUID(cand.item_id)
    with engine.begin() as conn:
        item = _fetch_item(conn, item_id, lock=True)
        _require_open(item)
        note = f"{ACTOR}[{tier}]: {dec.why}"[:500]
        ref = decision_ref(
            kind="entity_merge",
            action=dec.action,
            dec=dec,
            model=model,
            no_model=no_model,
            prior_state={
                "winner": cand.left_entity_id,
                "loser": cand.right_entity_id,
                "left_name": cand.left_name,
                "right_name": cand.right_name,
            },
            tier=tier,
            serve=serve,
        )
        ref["item_id"] = cand.item_id
        audit(conn, actor=ACTOR, action=DECISION_AUDIT_ACTION, ref=ref)
        # merge_entities writes its own actor=ACTOR 'entity.merge' audit row holding the
        # FULL reversal record consumed by unmerge_entities.
        _apply_effect(conn, item, dec.action, actor=ACTOR, by="machine", extra=None)
        _finalize(conn, item, dec.action, note, actor=ACTOR)
        audit(
            conn,
            actor=ACTOR,
            action="review.decide",
            ref={
                "item_id": cand.item_id,
                "kind": item["kind"],
                "action": dec.action,
                "note": note,
            },
        )


def unmerge_one(conn, ref: dict, *, actor: str = REVERT_ACTOR) -> None:
    """Replay ONE merge's reversal record on the given connection (no commit of its own)."""
    # OI-204 + OI-147: the reversal re-attaches claims, so it must key them with the SAME
    # identity flags resolve ships (both read from km.toml, exactly as resolve reads them).
    from km.claims.compare import interval_compare_enabled
    from km.claims.merge import unmerge_entities
    from km.claims.resolve import _polarity_fold_enabled
    from km.common.config import load_config
    from km.graph.contract.levers import graph_levers

    toml = load_config().toml
    unmerge_entities(
        conn,
        audit_ref=ref,
        actor=actor,
        by="run",
        graph=graph_levers(toml),
        fold=_polarity_fold_enabled(toml),
        intervals=interval_compare_enabled(toml),
    )


def revert_merges(engine, *, actor: str = ACTOR) -> int:
    """Replay every ``entity.merge`` this tool made, newest first, via unmerge_entities.

    Commits per row (per-item isolation, matching the tool's contract). A mid-loop failure
    leaves merges PARTIALLY reverted — ``--verify-clean`` is the recovery probe.
    """
    from sqlalchemy import text

    with engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT id, ref FROM km.audit_log WHERE actor = :a AND action = 'entity.merge'"
                    " ORDER BY id DESC"
                ),
                {"a": actor},
            )
            .mappings()
            .all()
        )
    n = 0
    for r in rows:
        with engine.begin() as conn:
            unmerge_one(conn, r["ref"], actor=f"{actor}-revert")
        n += 1
    return n


#: Every dev-decision attribute the sweep may safely touch. Anything else means a LATER,
#: non-machine write is sitting on top of the row and the sweep's recorded pre-state is no
#: longer the whole truth about it.
MERGED_DEV_ATTRS_SQL = (
    "SELECT DISTINCT a.attribute_id::text AS attribute_id FROM km.attributes a"
    " JOIN km.audit_log al ON a.attribute_id = (al.ref->'prior_state'->>'attribute_id')::uuid"
    " WHERE al.actor = :a AND al.action = :dec"
    " AND al.ref->>'kind' = 'attribute_proposal' AND a.status = 'merged'"
    " ORDER BY 1"
)

#: The wedged shape the sweep itself would CREATE if it ran on merged rows: status restored
#: to the recorded pre-state while ``merged_into`` still points at a winner. Neither
#: ``unmerge_attributes`` (which requires status='merged') nor a re-run of the sweep can
#: recover from it, so verify_clean must be able to see it.
WEDGED_DEV_ATTRS_SQL = (
    "SELECT count(DISTINCT a.attribute_id) FROM km.attributes a"
    " JOIN km.audit_log al ON a.attribute_id = (al.ref->'prior_state'->>'attribute_id')::uuid"
    " WHERE al.actor = :a AND al.action = :dec"
    " AND al.ref->>'kind' = 'attribute_proposal'"
    " AND a.status = 'proposed' AND a.merged_into IS NOT NULL"
)


def merged_dev_attributes(conn, *, sample: int = 5) -> tuple[int, list[str]]:
    """``(count, first N attribute_ids)`` for dev-decision attributes now ``status='merged'``.

    A dev-decision attribute is only ever tombstoned by a HUMAN ``attribute.merge``
    (`km.claims.attribute_merge.merge_attributes` is the only writer of
    ``status='merged', merged_into=…`` on this table). Read-only.

    OBSERVED 2026-08-04, live ``km``, read-only: **175** — every one of the 175 net human
    attribute merges from Block 0 (D-IMPL-132: 178 ``attribute.merge`` minus 3
    ``attribute.unmerge``, all ``actor='owner'``) landed on an attribute this tool had
    already adjudicated. The guard below would refuse today, on all 175.
    """
    from sqlalchemy import text

    rows = conn.execute(
        text(MERGED_DEV_ATTRS_SQL), {"a": ACTOR, "dec": DECISION_AUDIT_ACTION}
    ).scalars()
    ids = [str(r) for r in rows]
    return len(ids), ids[:sample]


def merged_dev_attributes_message(count: int, sample: list[str]) -> str:
    """The fail-loud refusal text. Names the ORDERING RULE, the count, and sample ids."""
    return (
        f"REFUSING to revert the dev-llm-adjudication set: {count} attribute(s) carrying a "
        f"'{DECISION_AUDIT_ACTION}' audit row are currently status='merged'.\n"
        "Those tombstones are HUMAN attribute merges (D-IMPL-132 / OI-72), not machine "
        "adjudications. The sweep restores each attribute's RECORDED pre-state ('proposed') "
        "and does not touch merged_into, so it would leave a wedged tombstone that "
        "unmerge_attributes then refuses to replay (it requires status='merged') — "
        "corrupting the human merges instead of dissolving the machine deviation.\n"
        "ORDERING RULE: replay the human 'attribute.unmerge' reversals FIRST "
        "(`km attributes unmerge --audit-id <attribute.merge audit id>`, newest first), THEN "
        "run the machine sweep. D-IMPL-131 term 1 assumes that order.\n"
        f"offending attribute_ids (first {len(sample)} of {count}): {', '.join(sample)}"
    )


def assert_sweepable(conn) -> None:
    """Fail loud (``SystemExit``) if any dev-decision attribute is a human merge tombstone."""
    count, sample = merged_dev_attributes(conn)
    if count:
        raise SystemExit(merged_dev_attributes_message(count, sample))


def sweep_review_state(conn, *, merges_reverted: int = 0) -> dict[str, int]:
    """Reopen every review item this tool decided + restore attribute pre-states, on ONE
    connection, then write the persisted ``dev_adjudicate.sweep`` marker.

    Executes the SAME SQL text as REVERT_SQL steps 2-3 (shared module constants, so the
    printable reference and the executed statements can never drift). Returns the three
    counts and records them in the marker's ref. ``merges_reverted`` is threaded in because
    the merge loop runs in a SEPARATE phase (see :func:`sweep`) and this connection cannot
    observe it.
    """
    from sqlalchemy import text

    from km.api.deps import audit

    n_attr = conn.execute(text(REVERT_ATTRIBUTES_SQL)).rowcount
    n_items = conn.execute(text(REVERT_REVIEW_ITEMS_SQL)).rowcount
    counts = {
        "attributes": int(n_attr),
        "review_items": int(n_items),
        "merges_reverted": int(merges_reverted),
    }
    audit(conn, actor=REVERT_ACTOR, action=SWEEP_AUDIT_ACTION, ref=counts)
    return counts


def sweep(engine) -> dict[str, int]:
    """Full revert of the dev-llm-adjudication set, in TWO sequential phases.

    Phase 0 (:func:`assert_sweepable`): refuse outright if a HUMAN attribute merge is sitting
    on top of any dev-decision attribute. It runs BEFORE phase 1 on purpose — a sweep that
    unmerged half the entities and then aborted is itself the wedged state.
    Phase 1: ``revert_merges`` — unmerges every machine merge, committing PER ROW (keeps its
    own ``engine.begin()`` per row; NOT wrapped, or the nested begins would fail).
    Phase 2: one ``engine.begin()`` restoring attribute + review-item state and writing the
    marker.

    NOT atomic across the merge loop: a mid-loop unmerge failure leaves merges partially
    reverted with NO marker written. ``verify_clean`` is the recovery probe; take a pg_dump
    before running this for real.
    """
    with engine.connect() as conn:
        assert_sweepable(conn)
    merges = revert_merges(engine)
    with engine.begin() as conn:
        return sweep_review_state(conn, merges_reverted=merges)


def verify_clean_on(conn) -> int:
    """:func:`verify_clean` against an existing connection (read-only, no commit).

    Split out so the residual SQL is testable inside a rolled-back transaction — the
    engine-level entry point below is the one the CLI calls.
    """
    from sqlalchemy import text

    residual_items = "SELECT count(*) FROM km.review_items WHERE decided_by = :a"
    # NOT bare status='canonical': join the decision audit rows so a human-canonicalized
    # attribute at run scale is never falsely flagged as un-swept.
    residual_attrs = (
        "SELECT count(*) FROM km.attributes a"
        " JOIN km.audit_log al ON a.attribute_id = (al.ref->'prior_state'->>'attribute_id')::uuid"
        " WHERE al.actor = :a AND al.action = :dec"
        " AND al.ref->>'kind' = 'attribute_proposal' AND a.status = 'canonical'"
    )
    residual_merges = (
        "SELECT count(*) FROM km.entities WHERE status = 'merged' AND entity_id IN ("
        " SELECT (ref->>'loser')::uuid FROM km.audit_log"
        " WHERE actor = :a AND action = 'entity.merge')"
    )
    total = 0
    p = {"a": ACTOR, "dec": DECISION_AUDIT_ACTION}
    n_items = conn.execute(text(residual_items), {"a": ACTOR}).scalar_one()
    n_attrs = conn.execute(text(residual_attrs), p).scalar_one()
    n_merges = conn.execute(text(residual_merges), {"a": ACTOR}).scalar_one()
    # G3 — two states a dev-decision attribute must NOT be in when the set is called swept.
    # Neither is reachable by this tool: both mean a human attribute merge (D-IMPL-132 /
    # OI-72) is layered on top of a machine decision, and the old three signals reported a
    # corpus in either state as CLEAN.
    n_merged_attrs = merged_dev_attributes(conn, sample=0)[0]
    n_wedged_attrs = conn.execute(text(WEDGED_DEV_ATTRS_SQL), p).scalar_one()
    for label, n in (
        ("review_items still decided", n_items),
        ("attributes still canonical (this tool)", n_attrs),
        ("entities still merged (this tool)", n_merges),
        (
            "attributes status='merged' (a HUMAN attribute merge sits on a machine decision "
            "— unmerge those FIRST, then sweep)",
            n_merged_attrs,
        ),
        (
            "attributes status='proposed' with merged_into still set (WEDGED tombstone — a "
            "revert already ran over a human merge)",
            n_wedged_attrs,
        ),
    ):
        if n:
            print(f"  RESIDUAL: {n} {label}", flush=True)
        total += int(n)
    if total == 0:
        marker_ok = conn.execute(
            text(
                "SELECT count(*) FROM km.audit_log m"
                " WHERE m.action = :sweep AND m.actor = :ra"
                " AND m.id > COALESCE("
                "   (SELECT max(id) FROM km.audit_log WHERE actor = :a AND action = :dec), 0)"
            ),
            {
                "sweep": SWEEP_AUDIT_ACTION,
                "ra": REVERT_ACTOR,
                "a": ACTOR,
                "dec": DECISION_AUDIT_ACTION,
            },
        ).scalar_one()
        if not marker_ok:
            print(
                "  RESIDUAL: no dev_adjudicate.sweep marker postdates the newest"
                " dev_adjudicate.decision — residuals are 0 but no sweep was recorded",
                flush=True,
            )
            return 1
    return total


def verify_clean(engine) -> int:
    """Return the total residual count of the dev-llm-adjudication set; 0 == swept clean.

    Also verifies a ``dev_adjudicate.sweep`` marker exists and postdates the newest
    ``dev_adjudicate.decision`` row: 'residuals are zero' PLUS 'a sweep was recorded' is a
    strictly stronger pre-acceptance gate than residuals alone. Prints each non-zero signal.
    """
    with engine.connect() as conn:
        return verify_clean_on(conn)


# ---------------------------------------------------------------------------
# runs
# ---------------------------------------------------------------------------
def run_attributes(engine, llm, args) -> dict:
    cands = []
    with engine.connect() as conn:
        cands = load_attribute_candidates(conn, limit=args.limit, offset=args.offset)
    print(f"attribute_proposal: {len(cands)} open items loaded", flush=True)
    decisions: list[dict] = []
    batches: list[dict] = []
    for i in range(0, len(cands), args.batch_size):
        batch = cands[i : i + args.batch_size]
        rows: dict[str, dict] = {}
        if not args.no_model:
            t0 = time.time()
            raw = _ask(
                llm,
                build_attribute_prompt(batch),
                model=args.model,
                max_tokens=args.max_tokens,
                timeout_s=args.timeout_s,
            )
            rows = parse_decisions(raw)
            index = i // args.batch_size + 1
            print(
                f"  batch {index}: {len(batch)} items, {len(rows)} parsed, {time.time() - t0:.1f}s",
                flush=True,
            )
            batches.append({"index": index, "sent": len(batch), "parsed": len(rows)})
            msg = short_batch_diagnostic(index, sent=len(batch), parsed=len(rows))
            if msg:
                print(msg, flush=True)
        for c in batch:
            dec = attribute_action(
                rows.get(c.item_id),
                threshold=args.attr_threshold,
                n_claims=c.n_claims,
                reject_max_claims=args.reject_max_claims,
                no_reject=args.no_reject,
            )
            decisions.append(_attr_record(c, dec))
            if args.apply:
                try:
                    apply_attribute(
                        engine,
                        c,
                        dec,
                        model=args.model,
                        no_model=args.no_model,
                        serve=getattr(args, "serve", None),
                    )
                except Exception as exc:  # per-item isolation, like /admin/review/batch
                    decisions[-1]["error"] = str(exc)
    return {"kind": "attribute_proposal", "decisions": decisions, "batches": batches}


def _attr_record(c: AttributeCandidate, dec: Decision) -> dict:
    return {
        "item_id": c.item_id,
        "attribute_id": c.attribute_id,
        "name": c.canonical_name,
        "value_type": c.value_type,
        "n_claims": c.n_claims,
        "action": dec.action,
        "confidence": dec.confidence,
        "fallback": dec.fallback,
        "override": dec.override,  # OI-173
        "why": dec.why,
        "value_samples": c.value_samples[:3],
    }


def run_merges(engine, llm, args) -> dict:
    with engine.connect() as conn:
        cands = load_merge_candidates(conn, limit=args.limit, offset=args.offset)
    tiers = {c.item_id: merge_gate(c, max_loser_claims=args.max_loser_claims) for c in cands}
    to_ask = [c for c in cands if tiers[c.item_id][0] != TIER_BLOCKED]
    print(
        f"entity_merge: {len(cands)} open items; gate -> "
        f"{sum(1 for t, _ in tiers.values() if t == TIER_ELIGIBLE)} eligible, "
        f"{sum(1 for t, _ in tiers.values() if t == TIER_HELD)} held, "
        f"{sum(1 for t, _ in tiers.values() if t == TIER_BLOCKED)} blocked (no model call)",
        flush=True,
    )
    rows: dict[str, dict] = {}
    batches: list[dict] = []
    if to_ask and not args.no_model:
        for i in range(0, len(to_ask), args.batch_size):
            batch = to_ask[i : i + args.batch_size]
            t0 = time.time()
            raw = _ask(
                llm,
                build_merge_prompt(batch),
                model=args.model,
                max_tokens=args.max_tokens,
                timeout_s=args.timeout_s,
            )
            got = parse_decisions(raw)
            rows.update(got)
            index = i // args.batch_size + 1
            print(
                f"  batch {index}: {len(batch)} pairs, {len(got)} parsed, {time.time() - t0:.1f}s",
                flush=True,
            )
            batches.append({"index": index, "sent": len(batch), "parsed": len(got)})
            msg = short_batch_diagnostic(index, sent=len(batch), parsed=len(got))
            if msg:
                print(msg, flush=True)
    decisions: list[dict] = []
    for c in cands:
        tier, reason = tiers[c.item_id]
        if tier == TIER_BLOCKED:
            dec = Decision("defer", None, reason)
        else:
            dec = merge_action(rows.get(c.item_id), threshold=args.merge_threshold)
            if tier == TIER_HELD and dec.action == "accept" and not args.allow_held:
                dec = Decision("defer", dec.confidence, f"held tier ({reason}); {dec.why}")
        decisions.append(
            {
                "item_id": c.item_id,
                "tier": tier,
                "gate_reason": reason,
                "left": c.left_name,
                "right": c.right_name,
                "left_type": c.left_type,
                "right_type": c.right_type,
                "left_class": c.left_class,
                "right_class": c.right_class,
                "left_claims": c.left_claims,
                "right_claims": c.right_claims,
                "resolver_score": c.score,
                "action": dec.action,
                "confidence": dec.confidence,
                "fallback": dec.fallback,
                "override": dec.override,  # OI-173 (merges have no override floor today)
                "why": dec.why,
            }
        )
        if args.apply and dec.action == "accept":
            try:
                apply_merge(
                    engine,
                    c,
                    dec,
                    model=args.model,
                    tier=tier,
                    no_model=args.no_model,
                    serve=getattr(args, "serve", None),
                )
            except Exception as exc:
                decisions[-1]["error"] = str(exc)
        # action == 'defer' is a NO-OP by design: the item stays open. We deliberately
        # do NOT call the decide path for defers (that would write a decision note on
        # 873 items for no benefit and muddy the human queue).
    return {"kind": "entity_merge", "decisions": decisions, "batches": batches}


# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------
def summarize(result: dict) -> dict:
    """Per-kind summary block. **Additive only** — every pre-existing key keeps its name and
    meaning so the session-22 reports stay comparable.

    OI-173 added three disclosures that the run's summary block could not express:

    ``reject_overrides``
        accepts that were an explicit at-threshold model REJECT until a deterministic floor
        overrode it, with the number of CLAIMS those attributes carry (the floors key on
        claim count, so the carried volume is the thing being risked). Reads the ``override``
        field when present and falls back to the pre-OI-173 ``why`` prefix otherwise
        (:func:`decision_override`), so re-summarizing a committed session-22 report reports
        its overrides instead of zero.
    ``fallback_accepts``
        the subset of ``fallbacks`` that ACCEPTED. A fallback defer on a merge is inert; a
        fallback accept canonicalized an attribute with zero model judgment.
    ``short_batches``
        batches whose parsed row count came back below the count sent, and the number of
        items lost that way — every one of them took a default nobody chose. ``recorded``
        is False (and the counts ``None``) on a pre-OI-173 report, which carries no batch
        ledger: "nobody counted" must not render as "zero".
    """
    ds = result["decisions"]
    counts: dict[str, int] = {}
    for d in ds:
        counts[d["action"]] = counts.get(d["action"], 0) + 1
    confs = [d["confidence"] for d in ds if isinstance(d.get("confidence"), int | float)]
    buckets = {"<0.5": 0, "0.5-0.7": 0, "0.7-0.85": 0, "0.85-0.95": 0, ">=0.95": 0}
    for v in confs:
        if v < 0.5:
            buckets["<0.5"] += 1
        elif v < 0.7:
            buckets["0.5-0.7"] += 1
        elif v < 0.85:
            buckets["0.7-0.85"] += 1
        elif v < 0.95:
            buckets["0.85-0.95"] += 1
        else:
            buckets[">=0.95"] += 1
    overridden: list[dict] = []
    by_reason: dict[str, int] = {}
    for d in ds:
        label = decision_override(d)
        if label:
            overridden.append(d)
            by_reason[label] = by_reason.get(label, 0) + 1
    # A pre-OI-173 report carries no batch ledger at all. Report that as UNKNOWN, never as
    # zero: "0 short batches" and "nobody counted" are different claims, and the second one
    # is what the session-22 evidence actually supports.
    recorded_batches = result.get("batches")
    batches = recorded_batches or []
    short = [b for b in batches if (b.get("sent") or 0) > (b.get("parsed") or 0)]
    batches_recorded = recorded_batches is not None
    out = {
        "kind": result["kind"],
        "n": len(ds),
        "actions": counts,
        "fallbacks": sum(1 for d in ds if d.get("fallback")),
        "errors": sum(1 for d in ds if d.get("error")),
        "confidence_histogram": buckets,
        # --- OI-173 disclosures (additive) ---
        "fallback_accepts": sum(1 for d in ds if d.get("fallback") and d.get("action") == "accept"),
        "reject_overrides": {
            "count": len(overridden),
            "claims_carried": sum(int(d.get("n_claims") or 0) for d in overridden),
            "by_reason": by_reason,
            "note": (
                "accepts that were an explicit at-threshold model REJECT until a "
                "deterministic floor overrode it (--reject-max-claims / --no-reject). They "
                "are NOT model-agreed accepts."
            ),
        },
        "short_batches": {
            "recorded": batches_recorded,
            "batches": len(batches) if batches_recorded else None,
            "count": len(short) if batches_recorded else None,
            "items_lost": (
                sum((b["sent"] - b["parsed"]) for b in short) if batches_recorded else None
            ),
        },
    }
    if result["kind"] == "entity_merge":
        tiers: dict[str, int] = {}
        for d in ds:
            tiers[d["tier"]] = tiers.get(d["tier"], 0) + 1
        out["tiers"] = tiers
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--kind", choices=["attribute", "merge", "both"], default="both")
    # OI-173: NO silent default. The run was launched without --limit and the old default of
    # 200 quietly turned a "full queue" pass into a 200-item probe, which then had to be
    # separated out of the census by hand. Either say a number or say --all.
    p.add_argument(
        "--limit",
        type=int,
        default=None,
        help="items per kind (sampling cursor). REQUIRED unless --all is given.",
    )
    p.add_argument(
        "--all",
        action="store_true",
        help="no per-kind cap: adjudicate every open item (mutually exclusive with --limit)",
    )
    p.add_argument("--offset", type=int, default=0, help="resumable cursor offset")
    p.add_argument("--batch-size", type=int, default=8, help="items per model request")
    # Round-1 F7: LAZY, like every `--aliases` default the validator now carries — an
    # argparse default that reads km.toml raises inside `parse_args`, so even `--help`
    # would fail on an unreadable `[extraction]`. Resolved in `main`.
    p.add_argument("--model", default=None)
    p.add_argument("--max-tokens", type=int, default=4096)
    # 1200 s: this is the per-request client read timeout handed to
    # LLMClient.generate_verbose (see _ask). It runs a --batch-size batch of review
    # items at --max-tokens 4096 against a contended extract endpoint; at 600 s the
    # client gave up while the generation was still in flight, wasting all the GPU
    # already spent. Kept BELOW the 1800 s LiteLLM gateway timeout on purpose: this
    # is an interactive dev tool, not the extraction stage, so a wedged batch should
    # surface to the operator rather than sit for the full gateway window.
    p.add_argument("--timeout-s", type=float, default=1200.0)
    p.add_argument("--attr-threshold", type=float, default=0.7, help="min conf to SUPPRESS")
    # Tracks the plane's own default rather than a literal — a threshold change in
    # verdict.py must not leave this retired-but-runnable writer on the retired band.
    p.add_argument(
        "--merge-threshold",
        type=float,
        default=V.DEFAULT_MERGE_THRESHOLD,
        help="min conf to MERGE",
    )
    p.add_argument(
        "--no-reject",
        action="store_true",
        help="never suppress an attribute (pure canonicalize-everything mode)",
    )
    p.add_argument(
        "--reject-max-claims",
        type=int,
        default=1,
        help="never suppress an attribute with more claims than this (measured floor)",
    )
    p.add_argument(
        "--max-loser-claims",
        type=int,
        default=0,
        help="a merge whose LOSER carries more claims than this is held, not merged",
    )
    p.add_argument(
        "--allow-held",
        action="store_true",
        help="also merge TIER_HELD pairs (cross-plane / type conflict). OFF by default.",
    )
    p.add_argument("--no-model", action="store_true", help="gate only; skip all model calls")
    p.add_argument(
        "--allow-uncertified-endpoint",
        action="store_true",
        help="DEV MODE (OI-474, campaign's flag of the same name): proceed on a serve whose "
        "ENGINE reports a root that is not [adjudication].certified_root. The run is RECORDED: "
        "every decision ref carries the marker and a MOVED config_sha. It does NOT cover a "
        "root that cannot be READ — that refuses with no bypass.",
    )
    p.add_argument("--apply", action="store_true", help="WRITE. Default is dry-run.")
    p.add_argument("--report", type=Path, default=None, help="write the decision JSON here")
    p.add_argument(
        "--revert-merges", action="store_true", help="unmerge everything this tool merged"
    )
    p.add_argument(
        "--sweep",
        action="store_true",
        help="FULL revert: unmerge, reopen items, restore attributes, write a persisted marker",
    )
    p.add_argument(
        "--verify-clean",
        action="store_true",
        help="exit non-zero if any dev-llm-adjudication residual remains (read-only)",
    )
    p.add_argument(
        "--accept-all-ack",
        action="store_true",
        help="acknowledge the blanket accept-all policy required for --no-model --apply "
        "on attributes (OI-107)",
    )
    p.add_argument(
        "--print-revert",
        action="store_true",
        help="print the revert SQL and exit. Reads the DB: it REFUSES while any dev-decision "
        "attribute is a human merge tombstone (G3) — unmerge those first.",
    )
    args = p.parse_args(argv)
    args.dry_run = not args.apply
    return args


#: The three maintenance paths that never read ``args.limit`` (they act on the recorded
#: decision set, not on a queue slice), so requiring a limit for them would be noise.
_MAINTENANCE_FLAGS = ("revert_merges", "sweep", "verify_clean")


def validate_args(args: argparse.Namespace) -> None:
    """Fail LOUD on the footguns OI-107 and OI-173 found. Pure — no DB, no side effects."""
    if (args.revert_merges or args.sweep) and not args.apply:
        raise SystemExit(
            "refusing to mutate in dry-run mode: --revert-merges/--sweep WRITE to the "
            "database; pass --apply to proceed (OI-107 — the old --revert-merges path wrote "
            "BEFORE any --apply check, so a dry run would have destroyed all 125 merges)."
        )
    if (
        args.no_model
        and args.apply
        and args.kind in ("attribute", "both")
        and not args.accept_all_ack
    ):
        raise SystemExit(
            "--no-model --apply on attributes is a BLANKET accept-all policy: every open "
            "attribute_proposal is canonicalized with ZERO model judgment. This is the "
            "unconditional accept-all that produced 7,151 no-model canonicalizations "
            "(OI-107). Pass --accept-all-ack to acknowledge, or drop --no-model to consult "
            "the model."
        )
    if any(getattr(args, flag, False) for flag in _MAINTENANCE_FLAGS):
        return
    if getattr(args, "all", False) and args.limit is not None:
        raise SystemExit(
            "--all and --limit are mutually exclusive: --all means no cap, --limit N means "
            "exactly N per kind. Pass one."
        )
    if args.limit is None and not getattr(args, "all", False):
        raise SystemExit(
            "refusing to run without an explicit scope: pass --limit N or --all (OI-173). "
            "There used to be a silent default of 200, and the run was launched without the "
            "flag — what was recorded as a full adjudication pass was a capped 200-item "
            "probe, and the probe's decisions then had to be separated out of the census by "
            "hand. A scope this consequential is not a default."
        )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.print_revert:
        validate_args(args)

    # OI-474 — THE SERVE-IDENTITY DOOR, before the engine, the client and the first batch, on a
    # dry run as much as an apply (campaign screens before it SCORES: verdicts from unknown
    # weights are unattributable whether or not they are written). Not on the four maintenance
    # paths (they never touch the plane) and not on --no-model (no serve is consulted; its refs
    # record model=None). The reading rides on args into every decision ref (`serve`).
    args.serve = None
    maintenance = args.print_revert or any(getattr(args, f, False) for f in _MAINTENANCE_FLAGS)
    if not maintenance and not args.no_model:
        # Round-1 F7: the `--model` default is resolved HERE, not in `parse_args`, so `--help` and
        # every argv parse stay independent of km.toml. s117 r2: and ONLY on a path that consults a
        # serve — the maintenance paths and --no-model must not need an adjudication endpoint to
        # resolve (a retrieval toml lacking `retrieval_endpoint` would otherwise kill them).
        if args.model is None:
            args.model = default_model()
        from km.common.llm import LLMClient as _LLMClient

        # Invariant 6 first (a pure name check): a typo'd --model is refused as what it is, not
        # as an "unreadable root" by the door.
        if not _LLMClient.valid_model(args.model):
            raise SystemExit(f"{args.model!r} is not a LiteLLM stable name (invariant 6)")
        args.serve = screen_model_serve(
            args.model, allow_uncertified=args.allow_uncertified_endpoint
        )

    from km.common.config import driver_dsn
    from km.common.db import get_engine
    from km.common.llm import LLMClient

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    if args.print_revert:
        # G3: --print-revert hands an operator a script that would corrupt human attribute
        # merges. It now costs one read-only query to refuse instead of printing it.
        with engine.connect() as conn:
            assert_sweepable(conn)
        print(REVERT_SQL)
        return 0
    if args.verify_clean:
        residual = verify_clean(engine)
        if residual:
            print(f"NOT CLEAN: {residual} residual signal(s) — see above", flush=True)
            return 1
        print("clean: no dev-llm-adjudication residual and a sweep marker is on record")
        return 0
    if args.sweep:
        counts = sweep(engine)
        print(f"swept: {json.dumps(counts)}", flush=True)
        return 0
    if args.revert_merges:
        n = revert_merges(engine)
        print(f"unmerged {n} entity merges")
        return 0

    llm = None
    if not args.no_model:
        llm = LLMClient()  # the invariant-6 name check already ran before the door
        llm.require_ready()

    mode = "APPLY (writes)" if args.apply else "DRY RUN (no writes)"
    print(f"=== dev_adjudicate — {mode} — actor={ACTOR} model={args.model} ===", flush=True)
    if args.no_model and args.apply and args.kind in ("attribute", "both"):
        print("!! POLICY: blanket accept-all, NO model consulted (--no-model) !!", flush=True)

    results = []
    if args.kind in ("attribute", "both"):
        results.append(run_attributes(engine, llm, args))
    if args.kind in ("merge", "both"):
        results.append(run_merges(engine, llm, args))

    report = {
        "mode": "apply" if args.apply else "dry-run",
        "actor": ACTOR,
        "model": args.model,
        "serve": args.serve,  # OI-474: the door's reading (None = no model consulted)
        "args": {k: str(v) for k, v in vars(args).items() if k != "serve"},
        "summaries": [summarize(r) for r in results],
        "results": results,
    }
    for s in report["summaries"]:
        print(json.dumps(s, indent=2), flush=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(f"wrote {args.report}", flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
