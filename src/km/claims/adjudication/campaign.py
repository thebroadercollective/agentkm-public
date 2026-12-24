"""Campaign runner: snapshot manifest, scoring, apply, incremental report (§5.6-§5.7, §8).

Four decisions in here are not obvious, and all four are the plan's:

**The manifest is a SNAPSHOT.** A campaign touches ONLY the items frozen at start. The
queue churns underneath it — Packages 1-3 file and close, ingest mints more — and a
campaign selecting live at each batch would be measuring a moving population, could not
resume exactly, and could not be re-run for comparison. The expensive human-audit screen
therefore runs ONCE, at snapshot time (``km.audit_log`` has no ``(action, ts)`` index and
is 263 MB; a per-batch screen would seq-scan it).

**The report is INCREMENTAL.** v1 assembled its report in memory and a crash at 44k items
lost the whole run. One JSONL line per decision, flushed per batch; the summary is
regenerated from the file and resume reads it as a cursor.

**Endpoints are CONFIG-RESOLVED and probed before the first batch.** v1 hardcoded
``km-extract-2`` with a comment naming a machine that no longer exists. This resolves
``[extraction].endpoints`` and refuses to start if the stack it needs is not serving —
the machine serves EITHER the ingestion set OR the retrieval set, never both.

**The gate is checked at start AND between batches.** A gate that only gates the first
batch does not gate a campaign.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from km.claims.adjudication import actors as _actors
from km.claims.adjudication import packs as _packs
from km.claims.adjudication import verdict as V
from km.claims.adjudication import writeback as _wb
from km.claims.adjudication.features import SideFacts, pair_features
from km.claims.adjudication.pair_key import pair_key, side_key
from km.common.deadline import client_ceiling_s
from km.common.jsonl import append_jsonl_lines, ends_mid_row, jsonl_lines
from km.common.llm import thinking_kwargs

if TYPE_CHECKING:
    from km.claims.adjudication.certified import ScopeSide
    from km.common.lang import Script

#: OI-57 — the LiteLLM response cache has silently invalidated measurements twice. Every
#: call busts it; a cached reply would make the replicate design measure nothing.
NO_CACHE: dict[str, Any] = {"cache": {"no-cache": True}}

#: Repo root, for resolving relative prompt paths out of ``km.toml``.
#: ``src/km/claims/adjudication/campaign.py`` -> parents[4].
_REPO_ROOT = Path(__file__).resolve().parents[4]


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
#: The fields that change WHAT THE MACHINE SCORES. Identical set to
#: ``eval/tools/adjudication_cert_scorecard.SCORING_ACTIVE_FIELDS`` (:131-141) — the tuple
#: the attempt-2 ``pins`` gate asserted field-by-field between the scoring configs.toml and
#: the candidates.toml row. One spelling, tested equal on both sides.
SCORING_ACTIVE_FIELDS: tuple[str, ...] = (
    "verifier",
    "prompt_file",
    "hypernym_prompt_file",
    "payload_variant",
    "merge_floors",
    "merge_threshold",
    "reject_threshold",
    "lint_exempt_tokens",
    "lint_exemption_ruling",
)


#: km.toml key naming the RETRIEVAL-phase adjudication endpoint. Owner ruling 2026-09-16
#: (session 91): "Claim merge adjudication should use km-adjudicate when the system is in
#: retrieval phase rather than km-generate" — the alias the gateway serves is
#: ``km-adjudication`` (``km-adjudicate`` is the CLI's name and 403s at the gateway). The key
#: is km.toml-only, like every other ``[adjudication]`` key.
RETRIEVAL_ENDPOINT_KEY = "adjudication.retrieval_endpoint"

#: The weights the certificate covers (D-IMPL-198/201): the CERTIFIED adjudication model.
#: ``[adjudication].certified_root`` overrides it; :meth:`CampaignConfig.load` falls back to
#: this constant so deleting the key from km.toml cannot silently remove the door.
DEFAULT_CERTIFIED_ROOT = "Qwen/Qwen3.6-35B-A3B-FP8"

#: What :func:`read_serve_roots` records when no root is stated for an endpoint (no record
#: entry). It is a REFUSAL case, never a pass: a serve nobody stated is not evidence that the
#: certified weights are behind the alias. (The value is kept from the engine-read era.)
SERVE_ROOT_UNREADABLE = "<unreadable>"
#: HOW the door's roots are taken since lane s147-stated (owner R-147-263 / R-147-264): the
#: owner's statement in the endpoint -> model record, never an engine read. Stamped on every
#: run's config / records as ``serve_read_source``.
STATED_READ_SOURCE = "stated: the endpoint -> model record (km.common.modelmap.stated; R-147-264)"


def phase_endpoints(toml: dict) -> tuple[str, tuple[str, ...]]:
    """``(phase, endpoints)`` for the adjudication plane — the THIRD phase-resolved consumer.

    The machine serves EITHER the ingestion set OR the retrieval set, never both, and which
    one is up changes session to session (CLAUDE.md / R12). Pinning this plane to
    ``[extraction].endpoints`` is what makes a nightly standing stage fail its probe on every
    day the box is on the other set — so the endpoint set follows ``[system].phase``, exactly
    as the embed endpoints and the claim plane already do:

    * ``ingestion``  → ``[extraction].endpoints`` — both extract engines, the serves the
      certificate's leg (c) proved agreement on (D-IMPL-201);
    * ``retrieval``  → ``[adjudication].retrieval_endpoint``, i.e. ``km-adjudication``: the
      CERTIFIED Qwen3.6-35B adjudication weights, served on gpu-b beside ``km-generate`` with
      exactly the extract endpoints' configuration (owner ruling 2026-09-16).

    ⚠ It used to be ``config.generate_model`` — ``km-generate``, described here as "the SAME
    Qwen3.6-35B weights as km-extract-1". **That sentence is now false**: ``km-generate``
    serves Qwen3.8-27B-FP8 (D-IMPL-288), which no certificate covers and which the OI-423 A/B
    measured as a different adjudicator. Hence the owner's ruling, and hence the REFUSAL
    below: an ABSENT key must not fall back to the generation serve, because the whole point
    is that this plane never adjudicates on ``km-generate`` by accident.
    """
    from km.common.config import system_phase

    phase = system_phase(toml)
    if phase == "retrieval":
        ep = str((dict(toml.get("adjudication") or {})).get("retrieval_endpoint") or "")
        if not ep:
            raise ValueError(
                f"[system].phase is 'retrieval' and `[{RETRIEVAL_ENDPOINT_KEY}]` is not set "
                "— refusing to resolve an adjudication endpoint. There is NO fallback: "
                "km-generate is the 27B generation serve, not the certified adjudication "
                "weights (owner ruling 2026-09-16). Set "
                '`[adjudication] retrieval_endpoint = "km-adjudication"` in km.toml '
                "(km.toml-only; the full worker restart applies it)."
            )
        return phase, (ep,)
    ext = dict(toml.get("extraction") or {})
    return phase, tuple(ext.get("endpoints") or ([ext["endpoint"]] if ext.get("endpoint") else []))


#: OI-736 design D4 — the canary's replicate-flip HALT rule, ``[adjudication].canary_flip_rule``
#: (km.toml-only, like every ``adjudication.`` key; an OWNER lever, default = today's rule).
#:
#: * ``any`` — TODAY'S rule: any cross-replicate flip on a canary halts.
#: * ``exclude_mixed`` — a flip counts only when every replicate of the item was scored at the
#:   SAME granularity (all batch-parsed, or all re-asked alone); a mixed-granularity
#:   disagreement is reported (``flips_mixed_granularity``) and never halts. Imperfection
#:   (HAN682 §4 D4): it HIDES a genuine flip that lands on a mixed item.
#: * ``rescore_mixed`` — the preferred form: the batch-parsed replicate of every mixed item is
#:   re-asked ALONE (one extra call per mixed item) and the flip is read singleton-vs-singleton,
#:   so like is compared with like and nothing is hidden.
#:
#: None of the three moves :meth:`CampaignConfig.scoring_sha` (it is not a scoring input — the
#: canary's halt is a gate on the plane, not a verdict the plane writes).
CANARY_FLIP_ANY = "any"
CANARY_FLIP_EXCLUDE_MIXED = "exclude_mixed"
CANARY_FLIP_RESCORE_MIXED = "rescore_mixed"
CANARY_FLIP_RULES: tuple[str, ...] = (
    CANARY_FLIP_ANY,
    CANARY_FLIP_EXCLUDE_MIXED,
    CANARY_FLIP_RESCORE_MIXED,
)

#: The granularity a replicate verdict was scored at (OI-736 D4): parsed out of a multi-item
#: BATCH reply, or from a request carrying that ONE item (the OI-231 retry, a one-item batch,
#: the D4 re-score). Recorded on ``DecisionRecord.extra["replicate_granularity"]`` ONLY when an
#: item's replicates are MIXED, so a uniform record's journal line is byte-identical.
GRANULARITY_BATCH = "batch"
GRANULARITY_SINGLETON = "singleton"
REPLICATE_GRANULARITY_KEY = "replicate_granularity"


@dataclass(frozen=True)
class CampaignConfig:
    """Resolved ``[adjudication]`` + the endpoints. All-dark defaults mirror km.toml.

    **The nine scoring-active fields (RS-5 §1, D-IMPL-200).** Before W1 this class carried
    NONE of them: ``verifier``, the two prompts, the payload variant and the merge floors
    reached the model only through the candidate-loop seams, and ``run_campaign`` refuses
    every seam with ``apply=True`` — so ``km adjudicate run --apply`` ran the uncertified
    BASE plane while ``f8-attempt2`` was the certified one. They are config now, and
    :meth:`scoring_sha` is the machine-checkable answer to "which configuration is this".

    The four ``qa_1c_*`` / ``rule_1c_*`` numbers are W2's (RS-5 §3.8) and are loaded here
    so there is ONE reader of ``[adjudication]``.
    """

    enabled: bool = False
    merge_threshold: float = V.DEFAULT_MERGE_THRESHOLD
    reject_threshold: float = V.DEFAULT_REJECT_THRESHOLD
    replicates: int = 2
    max_loser_claims: int = 2
    residue_max_combined_claims: int = V.DEFAULT_RESIDUE_MAX_COMBINED_CLAIMS
    batch_size: int = 8
    endpoints: tuple[str, ...] = ()

    # --- the scoring-active seven (with merge_threshold/reject_threshold above) --------
    #: Run the F4 swap verifier as a second pass over every confident merge.
    verifier: bool = False
    #: The PASS-2 interrogation prompt. NEVER pass 1: pass 1 runs the production
    #: ``packs.MERGE_SYSTEM_PROMPT`` (candidate-loop ``seam_kwargs``:420-424).
    prompt_file: str = ""
    #: The PASS-3 hypernym prompt, gated by ``signal_class.name_blanket_containment``.
    hypernym_prompt_file: str = ""
    #: ``packs.PAYLOAD_VARIANTS`` member or ``None``. Pass 1 only — the verifier's second
    #: pass runs WITHOUT it on purpose (``seam_kwargs``:426-431).
    payload_variant: str | None = None
    #: Declaration order is load-bearing: first firing floor wins.
    merge_floors: tuple[str, ...] = ()
    #: A ``scoring_sha`` input only — the contamination lint is an eval-side gate.
    lint_exempt_tokens: tuple[str, ...] = ()
    lint_exemption_ruling: str = ""

    # --- W2's numbers (RS-5 §3.8), read here so one module reads [adjudication] --------
    qa_1c_reject_ratio: float = 2.2
    qa_1c_merge_budget: int = 110
    rule_1c_pool_target: int = 150
    rule_1c_wilson_max: float = 0.05
    #: Root of the campaign manifest tree the standing draw screens against (§10).
    manifest_dir: str = "/srv/km/adjudication"

    #: ``[extraction].endpoints`` — the serves the certificate's leg (c) proved agreement on.
    #: Kept BESIDE :attr:`endpoints`, which is PHASE-RESOLVED (see :func:`phase_endpoints`)
    #: and is therefore not the same tuple in the retrieval phase. It is what the uncertified
    #: screen compares against, and it must be readable from the config alone so the screen
    #: can live in the library rather than only in the CLI. Empty on a hand-built config ⇒
    #: ``__post_init__`` takes ``endpoints`` (a config that declares its own serves declares
    #: them as its certified set).
    extraction_endpoints: tuple[str, ...] = ()

    #: The ``[system].phase`` the endpoints were resolved under, for the record. NOT a
    #: scoring-active field: the phase does not change what the machine scores, it changes
    #: WHICH SERVE answers — and that is recorded by ``uncertified_endpoint`` when it is not
    #: the certified one.
    phase: str = ""

    #: ``[adjudication].dev_mode`` — km.toml-only (the ``adjudication.`` table is neither an
    #: admin-editable prefix nor read through ``effective_config``, so it is mirrored
    #: NOWHERE), default FALSE. It is PERMISSION, not behaviour: under ``--standing`` it is
    #: what lets the stage apply on a phase-resolved endpoint outside
    #: ``[extraction].endpoints`` without the named campaign's explicit flag. Deliberately
    #: NOT a ``scoring_sha`` input — it changes nothing the machine scores, and hashing it
    #: would un-certify an ingestion-phase run that is on the certified serves anyway.
    dev_mode: bool = False

    #: ``[adjudication].certified_root`` — the engine-reported WEIGHTS ROOT the certificate
    #: covers (OI-421 (a)). The serve-identity door (:func:`screen_serve`) compares what the
    #: resolved endpoint's engine actually reports against this string, which is the only
    #: question a NAME cannot answer: ``km-generate`` is an alias whose weights changed under
    #: it (35B → 27B, D-IMPL-288), and ``km-adjudication`` is an alias outside
    #: ``[extraction].endpoints`` whose weights ARE the certified ones.
    #:
    #: EMPTY means "no door" and is the HAND-BUILT config's value (tests, the candidate loop,
    #: the eval slice runners): those configs declare their own serves and never read the live
    #: plane. :meth:`load` — the production reader — always fills it, falling back to
    #: :data:`DEFAULT_CERTIFIED_ROOT` when km.toml omits the key, so the door cannot be
    #: removed by deleting a line. NOT a :meth:`scoring_sha` input: it is the question asked,
    #: not a thing the machine scores.
    certified_root: str = ""

    #: PERMISSION to run on a serve the door refuses, carried on the config so the library
    #: screen can read it (``--allow-uncertified-endpoint`` for a named campaign,
    #: ``[adjudication].dev_mode`` for the standing stage). Set by :meth:`load` from its
    #: ``allow_uncertified`` argument. NOT a scoring input — like ``dev_mode``, it is
    #: permission, never behaviour; what gets recorded is the SERVE, via
    #: :attr:`uncertified_endpoint`.
    permit_uncertified: bool = False

    #: The door's READING: every resolved endpoint reported :attr:`certified_root`. Set by
    #: :func:`screen_serve` alone (default False = "not read yet"), and it is what lets an
    #: endpoint OUTSIDE ``[extraction].endpoints`` — ``km-adjudication`` — apply without a
    #: dev-mode marker: the certificate is about the WEIGHTS, and the weights are the ones
    #: leg (c) proved agreement on. A config whose door never ran keeps the old, name-based
    #: refusal.
    serve_certified: bool = False

    #: The DOOR's READING ITSELF, as ``((endpoint, root), …)`` — what every resolved
    #: endpoint's engine reported when :func:`screen_serve` asked (Fable review MAJOR-2:
    #: before this the reading existed only in a log line, so an applied campaign's durable
    #: record said "certified sha, alias km-adjudication" and the weights behind the alias
    #: were reconstructible from nothing). Carried on the config because the door returns a
    #: config and the run records what the door read. Pairs, not a dict: this dataclass is
    #: frozen. NOT a :meth:`scoring_sha` input — it is a READING, and the thing the sha must
    #: move on is the marker (:attr:`uncertified_endpoint`).
    serve_roots: tuple[tuple[str, str], ...] = ()

    #: HOW :attr:`serve_roots` was read (:data:`STATED_READ_SOURCE`). A
    #: number whose provenance is not written down is a number that cannot be re-taken.
    serve_read_source: str = ""

    #: DEV MODE (owner ruling R-D2, session 81). The endpoint this run was pointed at when
    #: it is NOT one of ``[extraction].endpoints`` — the serve the certificate's leg (c)
    #: proved agreement on. Set ONLY by ``load(..., allow_uncertified=True)``, which the CLI
    #: reaches under ``--allow-uncertified-endpoint`` (named) or ``dev_mode`` (standing).
    #:
    #: ⚠ It is a :meth:`scoring_sha` INPUT (see :meth:`scoring_config`), so the identity of
    #: the configuration MOVES the moment it is set: every decision, every QA verdict and
    #: every 1c pool read under this run carries a sha that is visibly not
    #: ``CERTIFIED_CONFIG_SHA``. That is the point — the record must not be able to claim
    #: the certified serve produced these merges. The consequence is deliberate and stated
    #: here rather than discovered later: **verdicts written under this sha do not join the
    #: certified configuration's rule-1c pool** (``_RULE_1C_POOL_SQL`` filters on the sha).
    uncertified_endpoint: str = ""

    #: THE HAN FENCE LIFT (owner ruling R-104-5, W8-5 lane Z). The scripts (``Script`` values,
    #: sorted) a NAMED campaign was permitted to adjudicate although the certificate does not
    #: cover them (``--lift-adjudication-fence``). Refused under ``--standing``.
    #:
    #: ⚠ Like :attr:`uncertified_endpoint` it is a CONDITIONAL :meth:`scoring_sha` input: absent
    #: on every ordinary config (so ``CERTIFIED_CONFIG_SHA`` does not move and en/ru stay
    #: certified), present on a lifted one (so every decision, verdict and 1c read under it
    #: carries a sha that is visibly not the certified one and never joins the certified
    #: rule-1c pool). The per-script pool reads rows under exactly this sha AND ``pair_script``.
    fence_lifted: tuple[str, ...] = ()

    #: OI-682 design D2 — ``[adjudication].batch_parse_salvage`` (km.toml-only OWNER lever,
    #: default FALSE = today's parser). When True a SHORT batch reply is salvaged ROW BY ROW
    #: (:func:`packs.parse_batch_decisions`) before the OI-231 singleton retry runs.
    #:
    #: ⚠ A CONDITIONAL :meth:`scoring_sha` input (Fable r1 MAJOR-1 on lane SBFIX), like
    #: :attr:`fence_lifted` / :attr:`uncertified_endpoint`: ABSENT from :meth:`scoring_config`
    #: while False (so ``CERTIFIED_CONFIG_SHA`` does not move), PRESENT when True. Salvage changes
    #: WHICH reply becomes an item's verdict (a batch-parsed row instead of the OI-231 one-item
    #: retry, and the two can disagree), and the certificate was taken on the all-or-nothing
    #: parser — so a salvage-ON plane carries a moved sha: ``--apply`` refuses, ``km status``
    #: renders the configuration as differing, and its rows never join the certified rule-1c
    #: pool until the owner re-certifies or holds the change-triggered sitting (RS-5 ruling 4).
    batch_parse_salvage: bool = False

    #: OI-736 design D4 — :data:`CANARY_FLIP_RULES`; default :data:`CANARY_FLIP_ANY` (today's).
    canary_flip_rule: str = CANARY_FLIP_ANY

    def __post_init__(self) -> None:
        if self.canary_flip_rule not in CANARY_FLIP_RULES:
            raise ValueError(
                f"[adjudication].canary_flip_rule {self.canary_flip_rule!r} is not one of "
                f"{list(CANARY_FLIP_RULES)} (OI-736 D4)"
            )
        if not isinstance(self.batch_parse_salvage, bool):
            raise ValueError(
                f"[adjudication].batch_parse_salvage must be a boolean "
                f"(got {self.batch_parse_salvage!r}) — OI-682 D2"
            )
        # The candidate loop's own refusals (``seam_kwargs``:406-423), moved to load time:
        # a config that cannot be run must fail before the first model call, not at batch
        # 40 with half a campaign scored.
        if self.verifier and not self.prompt_file:
            raise ValueError(
                "[adjudication] declares verifier = true with no prompt_file — the prompt "
                "file IS the second-pass interrogation prompt"
            )
        if self.hypernym_prompt_file and not self.verifier:
            raise ValueError(
                "[adjudication] declares hypernym_prompt_file without verifier = true — the "
                "hypernym question is a THIRD stage on merges the swap verifier confirmed; "
                "it never runs alone"
            )
        if self.lint_exempt_tokens and not self.lint_exemption_ruling:
            raise ValueError(
                "[adjudication] declares lint_exempt_tokens with no lint_exemption_ruling — "
                "a lint exemption exists only as a RECORDED owner ruling (D-IMPL-194); an "
                "unreferenced exemption is a bypassed disqualifier"
            )
        if self.payload_variant is not None and self.payload_variant not in _packs.PAYLOAD_VARIANTS:
            raise ValueError(
                f"unknown payload_variant {self.payload_variant!r} — known "
                f"{sorted(_packs.PAYLOAD_VARIANTS)}"
            )
        if self.merge_floors:
            from km.claims.adjudication import floors as _floors

            _floors.floors_from_names(self.merge_floors)  # raises on unknown/reserved
        if self.fence_lifted:
            from km.claims.adjudication.certified import liftable_scripts

            allowed = {s.value for s in liftable_scripts()}
            bad = [s for s in self.fence_lifted if s not in allowed]
            if bad:
                raise ValueError(
                    f"fence_lifted {bad} cannot be lifted — only a script whose machinery is "
                    f"ready but whose adjudication is not certified may be ({sorted(allowed)}); "
                    "R-104-5"
                )
            object.__setattr__(self, "fence_lifted", tuple(sorted(set(self.fence_lifted))))
        if not self.extraction_endpoints:
            # A hand-built config (tests, the candidate loop) declares its own serves; take
            # them as its certified set so the uncertified screen is a no-op rather than a
            # refusal of everything. `load` always populates this field explicitly.
            object.__setattr__(self, "extraction_endpoints", tuple(self.endpoints))
        if self.uncertified_endpoint and self.uncertified_endpoint not in self.endpoints:
            # The marker names the endpoint this run ACTUALLY calls. A marker naming an
            # endpoint the run does not use would move the sha (so the record reads
            # "uncertified") while the calls went somewhere else entirely — a record that
            # is wrong in both directions at once.
            raise ValueError(
                f"uncertified_endpoint {self.uncertified_endpoint!r} is not among the "
                f"resolved endpoints {list(self.endpoints)} — the marker must name the "
                "endpoint the run calls"
            )

    @classmethod
    def load(
        cls,
        toml: dict | None = None,
        *,
        endpoint: str | None = None,
        allow_uncertified: bool = False,
        lift: Sequence[str] = (),
    ) -> CampaignConfig:
        """Resolve ``[adjudication]`` + the PHASE-RESOLVED endpoints.

        **The endpoint set follows ``[system].phase``** (controller ruling, session 81), for
        the same reason the claim plane does (D-IMPL-74/77, R12): the machine serves EITHER
        the ingestion set OR the retrieval set, and an adjudication stage pinned to
        ``[extraction].endpoints`` simply fails its probe every night the box is on the other
        one. ``ingestion`` → ``[extraction].endpoints`` (both extract engines);
        ``retrieval`` → ``[adjudication].retrieval_endpoint`` (``km-adjudication``, the
        certified adjudication weights — owner ruling 2026-09-16, D-IMPL-289; an ABSENT key
        REFUSES by name and never falls back to ``km-generate``, which since D-IMPL-288 is a
        different model). See :func:`phase_endpoints`, which reads the phase through ONE
        reader, and :func:`screen_serve`, which asks the ENGINE rather than trusting either
        name.

        ``allow_uncertified=True`` is PERMISSION to write on a resolved endpoint that is not
        one of ``[extraction].endpoints``. Permission alone is not a label: the marker (and
        with it the moved ``scoring_sha``) is set only when the resolved set actually
        contains such an endpoint, so passing it beside a certified serve changes nothing.
        WITHOUT permission the marker stays empty and the config still resolves — the refusal
        belongs to the APPLY path (:func:`run_campaign`), which is where it cannot be
        bypassed by calling one layer lower.
        """
        from km.common.config import load_config

        cfg = toml if toml is not None else load_config().toml
        adj = dict(cfg.get("adjudication") or {})
        ext = dict(cfg.get("extraction") or {})
        ext_eps = tuple(ext.get("endpoints") or ([ext["endpoint"]] if ext.get("endpoint") else []))
        phase, phase_eps = phase_endpoints(cfg)
        eps: tuple[str, ...] = (endpoint,) if endpoint else phase_eps
        # The endpoints of the resolved set that the certificate never covered. First one
        # names the marker; the whole set rides into `scoring_config` beside it.
        uncertified = tuple(e for e in eps if e not in ext_eps)
        if int(adj.get("replicates", 2)) < 2:
            # ≥2 is MANDATORY (§4.2): GDN/FP8 replicate noise was measured at 4.7% per run,
            # larger than the entire 2% margin the calibration gate certifies.
            raise ValueError("[adjudication].replicates must be >= 2 — see plan §4.2")
        variant = adj.get("payload_variant") or None
        return cls(
            enabled=bool(adj.get("enabled", False)),
            merge_threshold=float(adj.get("merge_threshold", V.DEFAULT_MERGE_THRESHOLD)),
            reject_threshold=float(adj.get("reject_threshold", V.DEFAULT_REJECT_THRESHOLD)),
            replicates=int(adj.get("replicates", 2)),
            max_loser_claims=int(adj.get("max_loser_claims", 2)),
            residue_max_combined_claims=int(
                adj.get("residue_max_combined_claims", V.DEFAULT_RESIDUE_MAX_COMBINED_CLAIMS)
            ),
            batch_size=int(adj.get("batch_size", 8)),
            endpoints=eps,
            verifier=bool(adj.get("verifier", False)),
            prompt_file=str(adj.get("prompt_file") or ""),
            hypernym_prompt_file=str(adj.get("hypernym_prompt_file") or ""),
            payload_variant=str(variant) if variant else None,
            merge_floors=tuple(adj.get("merge_floors") or ()),
            lint_exempt_tokens=tuple(adj.get("lint_exempt_tokens") or ()),
            lint_exemption_ruling=str(adj.get("lint_exemption_ruling") or ""),
            qa_1c_reject_ratio=float(adj.get("qa_1c_reject_ratio", 2.2)),
            qa_1c_merge_budget=int(adj.get("qa_1c_merge_budget", 110)),
            rule_1c_pool_target=int(adj.get("rule_1c_pool_target", 150)),
            rule_1c_wilson_max=float(adj.get("rule_1c_wilson_max", 0.05)),
            manifest_dir=str(adj.get("manifest_dir") or "/srv/km/adjudication"),
            extraction_endpoints=ext_eps,
            phase=phase,
            dev_mode=bool(adj.get("dev_mode", False)),
            certified_root=str(adj.get("certified_root") or DEFAULT_CERTIFIED_ROOT),
            permit_uncertified=bool(allow_uncertified),
            uncertified_endpoint=uncertified[0] if (uncertified and allow_uncertified) else "",
            fence_lifted=tuple(lift),
            # A non-boolean is passed through so __post_init__ refuses it by name (a string
            # "false" must never read as True).
            batch_parse_salvage=adj.get("batch_parse_salvage", False),
            canary_flip_rule=str(adj.get("canary_flip_rule") or CANARY_FLIP_ANY),
        )

    # ------------------------------------------------------------------ scoring sha
    def _prompt_sha(self, rel: str) -> str:
        """Full sha256 of a prompt file, resolved against the repo root.

        RAISES when the file is missing. Hashing an absent prompt as ``""`` would let a
        broken config produce a stable-looking sha AND let a run start with no
        interrogation prompt — the failure mode the F4 stage exists to prevent.
        """
        if not rel:
            return ""
        p = Path(rel)
        if not p.is_absolute():
            p = _REPO_ROOT / rel
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def scoring_config(self) -> dict:
        """The canonical, JSON-able view of the nine scoring-active fields.

        Prompts enter by CONTENT sha, never by path (RS-5 §1): moving a prompt file must
        not change the identity of the configuration, and editing one must. List order is
        preserved for both list-valued fields — the first firing floor wins, so a reordered
        stack is a different plane.

        ⚠ ``uncertified_endpoint`` is the ONE key that is present CONDITIONALLY, and the
        condition is load-bearing: ``CERTIFIED_CONFIG_SHA`` is a pinned constant over the
        nine fields as ``f8-attempt2`` has them, so an unconditional tenth key — even
        ``None`` — would move the certified sha and un-certify the plane at import. Absent
        means "ordinary run"; present means "this record is NOT the certified serve".
        """
        out = self._scoring_nine()
        if self.uncertified_endpoint:
            out = {
                **out,
                "uncertified_endpoint": self.uncertified_endpoint,
                # The whole resolved SET, not only the first uncertified member: two
                # different uncertified serves are two different planes, and a sha that
                # could not tell them apart would let one run's merges be attributed to the
                # other's record.
                "endpoints": list(self.endpoints),
            }
        if self.fence_lifted:
            # R-104-5: conditional for the same reason as the endpoint marker — an
            # unconditional key would move CERTIFIED_CONFIG_SHA and de-certify en/ru.
            out = {**out, "fence_lifted": list(self.fence_lifted)}
        if self.batch_parse_salvage:
            # OI-682 D2 (Fable r1 MAJOR-1): conditional for the same reason — absent while OFF
            # (the certified parser), present when ON (a different scoring behaviour).
            out = {**out, "batch_parse_salvage": True}
        return out

    def uncertified_in_use(self) -> tuple[str, ...]:
        """Resolved endpoints the certificate never covered. Empty ⇒ an ordinary plane.

        Asked by the APPLY path, not by ``load``: resolving a config is always allowed, and
        it is WRITING under an uncertified serve that needs permission.
        """
        return tuple(e for e in self.endpoints if e not in self.extraction_endpoints)

    def serve_roots_dict(self) -> dict[str, str]:
        """The door's reading as a plain dict — the shape the records and the audit refs use."""
        return dict(self.serve_roots)

    def _scoring_nine(self) -> dict:
        """The nine scoring-active fields — the certified identity, unconditionally."""
        return {
            "verifier": bool(self.verifier),
            "prompt_sha256": self._prompt_sha(self.prompt_file),
            "hypernym_prompt_sha256": self._prompt_sha(self.hypernym_prompt_file),
            "payload_variant": self.payload_variant,
            "merge_floors": list(self.merge_floors),
            "merge_threshold": float(self.merge_threshold),
            "reject_threshold": float(self.reject_threshold),
            "lint_exempt_tokens": list(self.lint_exempt_tokens),
            "lint_exemption_ruling": str(self.lint_exemption_ruling),
        }

    def scoring_sha(self) -> str:
        """sha256 hex of the canonical JSON of :meth:`scoring_config`.

        THE identity of a configuration on this plane. ``certified.CERTIFIED_CONFIG_SHA``
        is this value for ``f8-attempt2``; ``--apply`` requires the match; every applied
        decision carries it (so a stream can be attributed to a configuration six weeks
        later without a scorecard); and a mismatch is the "a relevant change was made"
        signal ruling 4 turns into a change-triggered QA sitting.
        """
        canon = json.dumps(
            self.scoring_config(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def read_serve_roots(
    endpoints,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    get: Any = None,
    timeout_s: float = 8.0,
    config: Any = None,
) -> dict[str, str]:
    """``{endpoint: STATED weights root}`` — the owner's statement of the serve, never an engine read.

    Owner R-147-264 ("the model ... is never something the system should have to figure out on its
    own") and R-147-263 (no production dependence on reaching an engine host): the root behind each
    endpoint is the record's entry (``km.common.modelmap.stated``; written by ``km models state``
    only), read with NO network call whatever
    ``[models].engine_reads`` says. RULE D-CERT as amended (km.common.modelmap's docstring).

    An endpoint the record states nothing for records :data:`SERVE_ROOT_UNREADABLE`, and
    :func:`screen_serve` turns it into a refusal with no bypass, exactly as an unreadable engine
    root did: the door must never pass on "nobody said".

    ``base_url`` / ``api_key`` / ``get`` / ``timeout_s`` are NOT USED since lane s147-stated (no
    request is made); they stay in the signature so the existing callers' calls stand. ``config``
    (a ``Config`` or a km.toml mapping) names the record; None loads the configuration.
    """
    from km.common import modelmap

    del base_url, api_key, get, timeout_s  # kept for the callers' calls only (docstring)
    if config is None:
        from km.common.config import load_config

        config = load_config()
    out: dict[str, str] = {}
    for ep in endpoints:
        model = modelmap.stated(str(ep), config=config).model
        out[str(ep)] = model or SERVE_ROOT_UNREADABLE
    return out


def classify_serve_roots(
    endpoints, roots: Mapping[str, str], certified_root: str
) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    """``(mismatched, unreadable, shown)`` — THE root comparison both adjudication planes share.

    Extracted from :func:`screen_serve` (OI-380 lane, session 109) so the machine TENSION plane's
    door asks exactly the same question with the same bytes instead of a duck-typed second
    config that could drift from this one. ``mismatched`` is every endpoint whose reading is not
    ``certified_root`` (an unreadable reading included); ``unreadable`` is the subset that could
    not be read at all; ``shown`` is the one-line reading both refusals print.
    """
    mismatched = tuple(ep for ep in endpoints if roots.get(ep) != certified_root)
    unreadable = tuple(
        ep for ep in endpoints if roots.get(ep, SERVE_ROOT_UNREADABLE) == SERVE_ROOT_UNREADABLE
    )
    shown = ", ".join(f"{ep} -> {roots.get(ep, SERVE_ROOT_UNREADABLE)}" for ep in endpoints)
    return mismatched, unreadable, shown


def screen_serve(
    cfg: CampaignConfig,
    *,
    permitted: bool | None = None,
    log: Any = None,
    get: Any = None,
) -> CampaignConfig:
    """THE SERVE-IDENTITY DOOR (OI-421 (a)/(b)). Returns the cfg the run may proceed under.

    ``[extraction].endpoints`` is a list of NAMES, and a name is not an identity: the weights
    behind ``km-generate`` changed under the alias (Qwen3.6-35B → Qwen3.8-27B, D-IMPL-288)
    without a single config key moving, while ``km-adjudication`` — a name no certificate
    list mentions — serves exactly the weights leg (c) proved agreement on. So the question
    the door asks is: **is this endpoint STATED to serve** :attr:`CampaignConfig.certified_root`?
    Since lane s147-stated the root is the owner's statement of the serve (R-147-264), read from
    the endpoint -> model record by :func:`read_serve_roots` with no engine read (R-147-263).

    * every endpoint reports it  ⇒ a CERTIFIED serve. :attr:`CampaignConfig.serve_certified`
      is set and any provisional (name-based) ``uncertified_endpoint`` marker is CLEARED, so
      an ordinary ``km-adjudication`` run records the certified ``config_sha``;
    * some endpoint reports a DIFFERENT root ⇒ REFUSAL, unless ``permitted``
      (``--allow-uncertified-endpoint`` / ``[adjudication].dev_mode``), in which case the
      existing dev-mode path applies: the marker names that endpoint, the ``scoring_sha``
      MOVES, ``run_campaign`` writes its ``adjudication.uncertified_endpoint`` audit row, and
      the WARN names the ROOT that was actually read. Notification, never an auto-kill: the
      administrator decides;
    * some endpoint has NO STATED ROOT (no record entry) ⇒ **REFUSAL REGARDLESS OF PERMISSION** (Fable review
      MAJOR-2). Permission covers a KNOWN different root — R-D2's case was a serve the
      operator could name — and "could not ask" is not that case: a permitted run on an
      unreadable root adjudicates blind and records a serve nobody read. The fix is to serve
      it readably, not to wave it through.

    Whatever it returns, the returned config carries the reading itself
    (:attr:`CampaignConfig.serve_roots` / :attr:`CampaignConfig.serve_read_source`), which is
    what the run then stamps on its records and its audit rows.

    ``cfg.certified_root == ""`` ⇒ NO DOOR. That is the hand-built config (tests, the
    candidate loop, the eval slice runners), which declares its own serves and must not reach
    for the live plane; :meth:`CampaignConfig.load`, the production reader, always fills the
    field. ``permitted`` defaults to :attr:`CampaignConfig.permit_uncertified` so the library
    screen cannot be softened by a caller that simply omits the argument.
    """
    if not cfg.certified_root:
        return cfg
    permit = cfg.permit_uncertified if permitted is None else bool(permitted)
    roots = read_serve_roots(cfg.endpoints, get=get)
    # The reading rides on the config from here on: the door is the only place that asks, and
    # every later record of the run has to be able to say what it was told (MAJOR-2).
    cfg = dataclasses.replace(
        cfg,
        serve_roots=tuple((ep, roots.get(ep, SERVE_ROOT_UNREADABLE)) for ep in cfg.endpoints),
        serve_read_source=STATED_READ_SOURCE,
    )
    mismatched, unreadable, shown = classify_serve_roots(cfg.endpoints, roots, cfg.certified_root)
    if not mismatched:
        out = (
            cfg
            if not cfg.uncertified_endpoint
            else dataclasses.replace(cfg, uncertified_endpoint="")
        )
        return dataclasses.replace(out, serve_certified=True)
    if unreadable:
        # ⚠ BEFORE the permission branch, and it has no bypass (MAJOR-2). `permitted` names a
        # serve; an unreadable identity names nothing, so there is nothing to permit and
        # nothing the record could carry. A gateway whose /model/info is 403 while
        # /chat/completions answers would otherwise let a permitted campaign run with no idea
        # what answered — both faults have been seen on this project.
        raise ValueError(
            f"refusing to adjudicate on {list(unreadable)}: the stated weights root "
            f"could not be read (the endpoint -> model record has no entry for it).\n"
            f"  read: {shown}  ({STATED_READ_SOURCE})\n"
            f"  certified root: {cfg.certified_root}  ([adjudication].certified_root)\n"
            f"  phase {cfg.phase!r}; resolved endpoints {list(cfg.endpoints)}\n"
            "  This refusal has NO bypass: --allow-uncertified-endpoint and "
            "[adjudication].dev_mode permit a KNOWN different serve, not an unknown one — "
            "'could not ask' is not evidence about any weights at all.\n"
            "  State the serve first (`km models state <endpoint> --model <root> --source "
            "<the owner's words>`), then re-run."
        )
    if not permit:
        raise ValueError(
            f"refusing to adjudicate on {list(mismatched)}: the stated weights root "
            f"is not the certified one.\n"
            f"  read: {shown}  ({STATED_READ_SOURCE})\n"
            f"  certified root: {cfg.certified_root}  ([adjudication].certified_root)\n"
            f"  phase {cfg.phase!r}; resolved endpoints {list(cfg.endpoints)}\n"
            "  An unstated root is a refusal too — 'nobody said' is not "
            "evidence the certified weights are serving.\n"
            "  Serve the certified adjudication weights (km-adjudication, "
            "docs/runbooks/adjudication-relight.md), or — on a development corpus — permit "
            "it explicitly with `--allow-uncertified-endpoint` (named campaign) or "
            "`[adjudication].dev_mode = true` (standing stage), which RECORDS the uncertified "
            "serve in the config sha."
        )
    marker = mismatched[0]
    if log:
        log(
            f"!! WARN: UNCERTIFIED SERVE — {shown} != certified {cfg.certified_root} "
            f"([adjudication].certified_root), permitted explicitly; config_sha MOVES and one "
            "adjudication.uncertified_endpoint audit row declares the run."
        )
    return dataclasses.replace(cfg, uncertified_endpoint=marker, serve_certified=False)


def probe_endpoints(llm, endpoints, *, timeout_s: float = 60.0) -> list[str]:
    """One 1-token generation per endpoint. Returns the endpoints that answered.

    Refusing to start beats discovering at batch 400 that half the run went to a dead
    endpoint: the machine serves EITHER the ingestion set OR the retrieval set, and which
    one is up changes session to session.

    ``enable_thinking: false`` is LOAD-BEARING here (owner ruling 2026-09-14). The budget is
    ONE token: on a serve that thinks by default the reply is `finish_reason='length'` with
    empty content, ``LLMEmptyAnswer`` is raised, the ``except Exception`` below books it as a
    probe failure and EVERY endpoint is reported dead — a live plane reads as an outage and
    the campaign refuses to start with no named cause. See ``km.common.llm.thinking_kwargs``.
    """
    alive: list[str] = []
    for ep in endpoints:
        try:
            llm.generate(
                [{"role": "user", "content": "ok"}],
                model=ep,
                max_tokens=1,
                temperature=0.0,
                extra_body={**NO_CACHE, **thinking_kwargs(False)},
                read_timeout_s=timeout_s,
            )
            alive.append(ep)
        except Exception:  # noqa: BLE001 - a probe failure is data, not an error to raise
            continue
    return alive


# ---------------------------------------------------------------------------
# the snapshot manifest (§8.2)
# ---------------------------------------------------------------------------
@dataclass
class ManifestRow:
    item_id: str
    #: ``ref->>'source'`` x ``ref->>'decision_path'``. Defaults to ``""`` so a caller that
    #: only has ids (a resume list, a test) can name a row without inventing a stratum.
    stratum: str = ""
    decision_path: str | None = None
    score: float | None = None
    producer: str = ""
    pair_key: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)


#: Candidate population. Deliberately includes ``system:%``-closed rows behind a flag
#: (AD-3): residue keep-split closes are re-drawable, and a campaign that only ever looked
#: at open items would have no way to revisit its own keep-splits.
#:
#: ``:langs`` (R-143-104): an UNLIFTED draw passes ``certified.ADJUDICATION_LANGUAGES`` so the
#: language-code clause of ``certified.scope_refusal`` runs in SQL and ``LIMIT`` counts rows
#: that can still pass (en/ru is ~38 % of the pool, so a post-filter on the old over-draw would
#: under-fill); ``NULL`` (a lifted draw) reads every language. The Python predicate still runs
#: on every row — this clause only narrows what is read, never what is admitted. ``OFFSET`` is
#: the page cursor :func:`draw_manifest` advances until ``n`` rows are admitted.
_CANDIDATE_SQL = """
SELECT ri.item_id, ri.ref, ri.impact, ri.status, ri.decided_by
  FROM km.review_items ri
 WHERE ri.kind = 'entity_merge'
   AND ri.decision IS NULL
   AND (ri.status = 'open' OR (:include_closed AND ri.decided_by LIKE 'system:%'))
   AND (CAST(:langs AS text[]) IS NULL
        OR lower(btrim(COALESCE(ri.ref->>'language', ''))) = ANY(CAST(:langs AS text[])))
 ORDER BY md5(ri.item_id::text || :seed)
 LIMIT :n OFFSET :off
"""

#: The three keyed reads :func:`load_scope_sides` makes for a batch of entity ids (R-143-104):
#: the registry row (name + status), every alias with its language (``entity_aliases_pkey``
#: leads on ``entity_id``) and the DISTINCT language codes of the live claims
#: (``claims_entity_idx``). No text leaves the process; no vector is read.
_SCOPE_NAMES_SQL = """
SELECT e.entity_id::text AS entity_id, e.canonical_name, e.status
  FROM km.entities e
 WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))
"""
_SCOPE_ALIASES_SQL = """
SELECT a.entity_id::text AS entity_id, a.alias, a.language
  FROM km.entity_aliases a
 WHERE a.entity_id = ANY(CAST(:ids AS uuid[]))
"""
_SCOPE_CLAIM_LANGS_SQL = """
SELECT c.entity_id::text AS entity_id, c.language
  FROM km.claims c
 WHERE c.entity_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL
 GROUP BY 1, 2
"""

#: The human-touched screen, run ONCE at snapshot time. AM-4: "human" is the ONE allowlist
#: in ``actors.py``, not an inline LIKE — ``dev-llm-adjudication`` is a MACHINE actor
#: without the ``system:`` prefix, and a prefix-only screen would classify every v1-audited
#: item as human-touched, permanently and silently excluding them from the plane.
_HUMAN_TOUCHED_SQL = f"""
SELECT DISTINCT ref->>'item_id' AS item_id
  FROM km.audit_log
 WHERE action LIKE 'review.%'
   AND {_actors.HUMAN_ACTOR_SQL}
   AND ref->>'item_id' = ANY(:ids)
"""


def human_touched(conn, item_ids: list[str]) -> set[str]:
    """Item ids carrying a ``review.%`` audit row written by a PERSON (AM-4)."""
    if not item_ids:
        return set()
    rows = conn.execute(text(_HUMAN_TOUCHED_SQL), {"ids": [str(i) for i in item_ids]}).scalars()
    return {str(r) for r in rows if r}


def pair_script(ref: dict, *, names: Sequence[str] = ()) -> Script | None:
    """The SCRIPT the language-scope fence resolves for a review item, or ``None``.

    Three steps, in order: the item's own ``ref.language`` (its script); else the dominant
    script of ``ref.surface``; else — the twin_sweep shape, which carries no language and an
    empty surface (lane Z probe 07) — the dominant script of the two entities' canonical
    ``names`` when the caller has them. ``Script.OTHER`` at a surface/name step means "no
    letters to read" and continues; ``None`` means unreadable. It never guesses.
    """
    from km.common.lang import Script, dominant_script, script_of_code

    code = str(ref.get("language") or "").strip()
    script = script_of_code(code) if code else None
    if script is not None:
        return script
    for text_ in (str(ref.get("surface") or ""), " ".join(n for n in names if n)):
        if not text_.strip():
            continue
        dom = dominant_script(text_)[0]
        if dom is not Script.OTHER:
            return dom
    return None


def script_unready_pair(
    ref: dict, *, lifted: frozenset[Script] = frozenset(), names: Sequence[str] = ()
) -> bool:
    """The LANGUAGE-SCOPE fence on the machine-accept candidate pool. True → this pair is NOT
    an eligible candidate. W8-3 lane Z (E9 B4 W4.4); re-keyed by W8-5 lane Z (R-104-5).

    **Ordinary run** (``lifted`` empty): a pair is fenced unless its script is ready for
    ADJUDICATION — ``certified.script_ready_for_adjudication``, i.e. ``ADJUDICATION_READY``
    AND ``SCRIPT_READY``. Keying on ``SCRIPT_READY`` alone (the W8-3 shape) let the
    D-IMPL-309 Han flip admit Han pairs to the certified pool with no Han rule-1c sample. An
    unreadable script is NOT fenced here: the unlifted fence never guesses.

    **Lifted run** (``lifted`` = the scripts a NAMED campaign was permitted): TWO-SIDED — ONLY
    a pair whose script is in ``lifted`` is admitted; every other pair (ready en/ru included,
    and anything unreadable) is fenced. A lifted campaign is isolated by SCRIPT, not by sha
    alone (Fable r1 M1): an en/ru pair scored under the lifted sha would join the Han pool.

    Two things this deliberately does NOT do:

    * it does not touch ``SCORING_ACTIVE_FIELDS`` or ``CERTIFIED_CONFIG_SHA`` — an eligibility
      screen cannot move the scoring hash, and the en/ru certificate stands;
    * **a fenced pair produces NO decision row at all** — not a "skipped" row. A row stamped
      with the certified config sha would enter the rule-1c pool, which is precisely the
      contamination the fence exists to prevent.

    Lifting the fence for the standing plane needs a Han-script rule-1c sample of **n >= 150**
    passing at the certified bound — see ``docs/runbooks/adjudication-relight.md``, §8b.
    """
    script = pair_script(ref, names=names)
    if lifted:
        return script is None or script not in lifted
    if script is None:
        return False  # nothing to read — the unlifted fence never guesses
    from km.claims.adjudication.certified import script_ready_for_adjudication

    return not script_ready_for_adjudication(script)


def load_scope_sides(conn, entity_ids: Iterable[object]) -> dict[str, ScopeSide]:
    """``{entity_id: ScopeSide}`` for every id that resolves to a registry row (R-143-104).

    Three keyed reads for the whole batch (:data:`_SCOPE_NAMES_SQL` and its two siblings). An
    id that is not a UUID, or names no row, is simply absent — and an absent side is OUT under
    ``certified.scope_refusal`` (``entity:missing``).
    """
    from km.claims.adjudication.certified import ScopeSide
    from km.claims.adjudication.features import LIVE_STATUSES

    ids = sorted({i for i in (_as_uuid(x) for x in entity_ids) if i})
    if not ids:
        return {}
    rows: dict[str, tuple[str, bool]] = {}
    for row in conn.execute(text(_SCOPE_NAMES_SQL), {"ids": ids}).mappings():
        rows[str(row["entity_id"])] = (
            str(row["canonical_name"] or ""),
            str(row["status"] or "") in LIVE_STATUSES,
        )
    aliases: dict[str, list[str]] = {}
    langs: dict[str, set[str]] = {}
    for row in conn.execute(text(_SCOPE_ALIASES_SQL), {"ids": ids}).mappings():
        eid = str(row["entity_id"])
        aliases.setdefault(eid, []).append(str(row["alias"] or ""))
        langs.setdefault(eid, set()).add(str(row["language"] or ""))
    for row in conn.execute(text(_SCOPE_CLAIM_LANGS_SQL), {"ids": ids}).mappings():
        langs.setdefault(str(row["entity_id"]), set()).add(str(row["language"] or ""))
    return {
        eid: ScopeSide(
            canonical_name=name,
            aliases=tuple(sorted(aliases.get(eid, ()))),
            evidence_languages=frozenset(langs.get(eid, ())),
            live=live,
        )
        for eid, (name, live) in rows.items()
    }


def scope_refusals(conn, refs: Mapping[str, dict]) -> dict[str, str]:
    """``{item_id: reason}`` for every ``{item_id: ref}`` that ``certified.scope_refusal`` puts
    OUT of the R-143-104 language scope; an item absent from the result is IN. One batched
    :func:`load_scope_sides` read for all of them."""
    from km.claims.adjudication.certified import scope_refusal

    eids = [ref.get(k) for ref in refs.values() for k in ("left_entity_id", "right_entity_id")]
    sides = load_scope_sides(conn, eids)
    out: dict[str, str] = {}
    for iid, ref in refs.items():
        why = scope_refusal(ref, sides)
        if why is not None:
            out[iid] = why
    return out


def draw_manifest(
    conn,
    *,
    n: int,
    seed: str,
    include_system_closed: bool = True,
    exclude: set[str] | None = None,
    lifted: frozenset[Script] = frozenset(),
) -> list[ManifestRow]:
    """Freeze the campaign's population. Deterministic from ``seed`` (auditable re-draw).

    ``lifted`` (R-104-5): a NAMED campaign's permitted scripts. A lifted draw admits ONLY
    pairs of those scripts and reads the WHOLE candidate pool (``LIMIT NULL``) in the same
    seeded order before taking ``n`` — the ordinary ``max(2n, n+50)`` over-draw would present
    only a random slice of a minority script (316 of 1,150 Han at ``--n 1200``, lane Z probe
    16). The pool is small and the read is cheap (8,703 rows, ~31 ms measured, Fable r2).

    An UNLIFTED draw (R-143-104) admits a pair only when the script fence passes AND
    ``certified.scope_refusal`` puts it in the en/ru scope. It reads PAGES of
    ``max(2n, n+50)`` rows in the seeded order (the language-code clause in SQL, the full
    predicate in Python) until ``n`` are admitted or the pool is exhausted, so a strict scope
    cannot silently under-fill the manifest.
    """
    from km.claims.adjudication.certified import ADJUDICATION_LANGUAGES

    page = None if lifted else max(n * 2, n + 50)
    langs = None if lifted else sorted(ADJUDICATION_LANGUAGES)
    out: list[ManifestRow] = []
    # Every id already read on an earlier page: each page is its own OFFSET statement, so a row
    # inserted between pages shifts the order and could otherwise be handed out twice.
    seen: set[str] = set()
    offset = 0
    while True:
        rows = (
            conn.execute(
                text(_CANDIDATE_SQL),
                # Over-draw: the human screen, the exclusion set and the scope all remove
                # rows, and an arm that silently comes up short is an unpowered campaign.
                {
                    "n": page,
                    "off": offset,
                    "seed": seed,
                    "include_closed": include_system_closed,
                    "langs": langs,
                },
            )
            .mappings()
            .all()
        )
        ids = [str(r["item_id"]) for r in rows]
        skip = set(exclude or set()) | human_touched(conn, ids)
        admitted: dict[str, dict] = {}
        for r in rows:
            iid = str(r["item_id"])
            if iid in skip or iid in seen:
                continue
            seen.add(iid)
            ref = r["ref"] or {}
            # W8-3 lane Z (E9 B4 W4.4): the language-scope fence, BEFORE CampaignConfig is
            # consulted. A fenced pair leaves no trace downstream — no decision row, no
            # "skipped" row stamped with the certified sha.
            if script_unready_pair(ref, lifted=lifted):
                continue
            admitted[iid] = ref
        # R-143-104: the en/ru scope, unlifted only (a lifted campaign is scoped by script) —
        # one batched entity read per page. An out-of-scope pair leaves no trace either.
        out_of_scope = {} if lifted else scope_refusals(conn, admitted)
        for iid, ref in admitted.items():
            if iid in out_of_scope:
                continue
            out.append(
                ManifestRow(
                    item_id=iid,
                    stratum=f"{ref.get('source') or ''}:{ref.get('decision_path')}",
                    decision_path=ref.get("decision_path"),
                    score=ref.get("score"),
                    producer=ref.get("producer") or "",
                )
            )
            if len(out) >= n:
                return out
        if page is None or len(rows) < page:
            return out
        offset += page


#: A campaign directory is DONE only when its state file says so. Everything else — no
#: state file, ``"halted"``, an unreadable file — is treated as still running: an item a
#: live campaign is about to judge (or must resume against) may not be drawn by a second
#: one. ``run_cmd --standing`` is what writes the file; see :func:`write_campaign_state`.
TERMINAL_PHASES: frozenset[str] = frozenset({"complete"})


def write_campaign_state(
    root: str | Path, campaign_id: str, *, phase: str, subdir: str | None = None, **extra
) -> Path:
    """Write ``<root>/<campaign_id>/state.json``. THE thing that releases a campaign's items.

    Without this call every campaign directory reads non-terminal forever and its manifest
    permanently excludes its items from later standing draws — the population would shrink
    by one week's draw every week and nothing would say why.

    ``subdir`` overrides the directory component and ``""`` writes straight into ``root``
    (OI-377): a NAMED campaign's state belongs BESIDE ITS MANIFEST, wherever that is, and
    writing it under the standing stage's root instead would leave a manifest-less directory
    there for :func:`non_terminal_manifest_items` to walk. The recorded ``campaign`` is always
    the real id, whatever the directory is called.
    """
    p = Path(root) / (campaign_id if subdir is None else subdir) / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"campaign": campaign_id, "phase": phase, **extra}, sort_keys=True, default=str)
        + "\n",
        encoding="utf-8",
    )
    return p


def _phase_of(cdir: Path) -> str:
    """A campaign directory's recorded phase, or ``""`` when there is none to read.

    Unreadable is deliberately the SAME answer as absent: an unparseable state file is a
    campaign whose fate is unknown, and unknown is treated as still running.
    """
    state_path = cdir / "state.json"
    if not state_path.is_file():
        return ""
    try:
        return str(json.loads(state_path.read_text(encoding="utf-8")).get("phase") or "")
    except (OSError, ValueError):
        return ""


def newest_non_terminal_standing(root: str | Path) -> str | None:
    """The newest ``standing-*`` campaign that has not finished, or ``None``.

    ⚠ THE anti-stranding read. A ``merge_budget`` halt is the DESIGNED outcome of the
    first relight run (§3.6), and halts do not respect ISO-week boundaries. Resolving the
    CURRENT week unconditionally would leave the halted week's manifest non-terminal
    forever — and ``non_terminal_manifest_items`` would then exclude its items from every
    later draw, shrinking the drawable population by one week's draw every week with
    nothing saying why. ``run_cmd --standing`` RESUMES what this returns.

    Newest by campaign id, which is why the id is ``standing-<ISOyear>-W<ww>``: it sorts
    lexically in calendar order (AD-E).
    """
    base = Path(root)
    if not base.is_dir():
        return None
    for cdir in sorted(
        (p for p in base.iterdir() if p.is_dir() and p.name.startswith("standing-")),
        key=lambda p: p.name,
        reverse=True,
    ):
        if not (cdir / "manifest.jsonl").is_file():
            continue
        if _phase_of(cdir) in TERMINAL_PHASES:
            continue
        return cdir.name
    return None


def non_terminal_manifest_items(root: str | Path) -> set[str]:
    """Item ids frozen into the manifest of a campaign that has not finished.

    Layout (created by this plane, mirroring the slice runner's):
    ``<root>/<campaign_id>/{manifest.jsonl,decisions.jsonl,state.json}``.

    A missing ``root`` is not an error — the first standing run on a fresh box has no
    campaign tree yet.
    """
    base = Path(root)
    if not base.is_dir():
        return set()
    out: set[str] = set()
    for cdir in sorted(p for p in base.iterdir() if p.is_dir()):
        man = cdir / "manifest.jsonl"
        if not man.is_file():
            continue
        if _phase_of(cdir) in TERMINAL_PHASES:
            continue
        try:
            out |= {r.item_id for r in read_manifest(man)[1]}
        except (OSError, ValueError) as exc:
            # A manifest we cannot read is a population we cannot exclude. Refuse rather
            # than draw over it — two campaigns deciding one pair is the failure here.
            raise ValueError(f"{man}: unreadable campaign manifest — {exc}") from exc
    return out


def draw_standing_manifest(conn, *, n: int, seed: str, manifest_dir: str) -> list[ManifestRow]:
    """The standing stage's §10 draw, which it has never had.

    NEW open items (``status = 'open'``, ``decision IS NULL`` — both already enforced by
    ``_CANDIDATE_SQL``), minus the human-touched screen (AM-4, inside
    :func:`draw_manifest`), minus every item frozen into a non-terminal campaign's
    manifest. ``include_system_closed=False``: re-drawing this plane's OWN keep-split
    residue is a campaign decision (AD-3), not something a weekly timer should do by
    itself.
    """
    return draw_manifest(
        conn,
        n=n,
        seed=seed,
        include_system_closed=False,
        exclude=non_terminal_manifest_items(manifest_dir),
    )


def write_manifest(path: Path, rows: list[ManifestRow], *, header: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({"_header": header}, ensure_ascii=False, sort_keys=True) + "\n")
        for r in rows:
            fh.write(r.to_json() + "\n")


def read_manifest(path: Path) -> tuple[dict, list[ManifestRow]]:
    """Tolerant of richer manifests: the gold draw's rows carry §3.4 evidence snapshots
    and pack pointers on top of the campaign fields — extras are simply not modelled here
    (``packs_from_manifest`` is what reads them)."""
    header: dict = {}
    rows: list[ManifestRow] = []
    known = {f.name for f in dataclass_fields(ManifestRow)}
    for line in jsonl_lines(Path(path).read_text(encoding="utf-8")):
        if not line.strip():
            continue
        data = json.loads(line)
        if "_header" in data:
            # Two conventions: write_manifest nests ({"_header": {...}}); the gold draw
            # flags ({"_header": true, ...fields...}).
            h = data["_header"]
            header = h if isinstance(h, dict) else {k: v for k, v in data.items() if k != "_header"}
            continue
        rows.append(ManifestRow(**{k: v for k, v in data.items() if k in known}))
    return header, rows


def packs_from_manifest(path: Path) -> dict[str, _packs.Pack]:
    """Offline packs from a gold-draw manifest's evidence snapshots (plan §4.3, MF-3).

    No DB: each row's ``left``/``right`` snapshot renders through the same
    ``side_from_snapshot`` the canary harness uses, so the machine judges EXACTLY the
    evidence the owner judged — post-sitting, the live rows are decided and the accepted
    losers are hollowed out by the real merges.
    """
    out: dict[str, _packs.Pack] = {}
    for line in jsonl_lines(Path(path).read_text(encoding="utf-8")):
        if not line.strip():
            continue
        data = json.loads(line)
        if "_header" in data:
            continue
        if not data.get("left") or not data.get("right"):
            raise ValueError(
                f"manifest row {data.get('item_id')!r} has no evidence snapshot — "
                "offline packs need a gold-draw manifest (§3.4), not a campaign manifest"
            )
        out[str(data["item_id"])] = _packs.Pack(
            item_id=str(data["item_id"]),
            left=_packs.side_from_snapshot(data["left"]),
            right=_packs.side_from_snapshot(data["right"]),
            stratum=str(data.get("stratum") or ""),
            # The FIELD, not just extra: verdict._reject_floor keys the homonym-divert
            # Tier-3 floor on Pack.decision_path — dropping it would calibrate a pipeline
            # that is not the production pipeline (Fable review MF-A; 20/270 gold rows).
            decision_path=data.get("decision_path"),
            extra={"offline": True, "producer": data.get("source") or ""},
        )
    return out


def manifest_has_snapshots(path: Path) -> bool:
    """True when any row carries a §3.4 evidence snapshot (a gold-draw manifest).

    Guard for the live path (Fable review MF-B): post-sitting, live pack builds on a
    gold manifest render hollowed post-merge evidence, the accepts silently abstain via
    ``left_live``, and the calibration gate could PASS having never tested merge-side
    behavior — so a snapshot-bearing manifest must refuse to run without offline packs.
    """
    for line in jsonl_lines(Path(path).read_text(encoding="utf-8")):
        if not line.strip():
            continue
        data = json.loads(line)
        if "_header" in data:
            continue
        if data.get("left") or data.get("right"):
            return True
    return False


# ---------------------------------------------------------------------------
# the incremental decision stream (§5.7)
# ---------------------------------------------------------------------------
class DecisionLog:
    """Append-only JSONL of :class:`~...verdict.DecisionRecord`, flushed per write.

    Resume is the file itself: :meth:`decided_ids` is the cursor. Flushing per record
    rather than per run is the whole point — the run this replaces lost 44k decisions to
    one crash.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def decided_ids(self) -> set[str]:
        if not self.path.exists():
            return set()
        return {r.item_id for r in V.read_decisions(self.path)}

    def append(self, rec: V.DecisionRecord) -> None:
        # OI-1006: the OI-903 torn-tail guard — a torn last row is ended with LF first, so it stays ONE malformed
        # line (``read_decisions`` still refuses it loudly) and never swallows this record.
        append_jsonl_lines(self.path, [rec.to_json()])


def summarize(records: list[V.DecisionRecord]) -> dict:
    """Regenerate the summary block from the JSONL — the OI-173 disclosure shape.

    Every field here exists because its absence once hid something: ``reject_overrides``
    (10,395 silent floor-overrides on the v1 run), ``fallbacks`` (items that took a default
    because no verdict arrived), ``replicate_flips`` (noise that would otherwise average
    into a confident verdict).
    """
    by_action: dict[str, int] = {}
    by_tier: dict[str, int] = {}
    by_floor: dict[str, int] = {}
    by_stratum: dict[str, dict[str, int]] = {}
    fallbacks = flips = 0
    for r in records:
        by_action[r.action] = by_action.get(r.action, 0) + 1
        by_tier[r.tier] = by_tier.get(r.tier, 0) + 1
        if r.override:
            by_floor[r.override] = by_floor.get(r.override, 0) + 1
        by_stratum.setdefault(r.stratum, {})
        by_stratum[r.stratum][r.action] = by_stratum[r.stratum].get(r.action, 0) + 1
        if any(getattr(rep, "fallback", False) for rep in r.replicates):
            fallbacks += 1
        if r.replicate_flip:
            flips += 1
    return {
        "decisions": len(records),
        "by_action": by_action,
        "by_tier": by_tier,
        "reject_overrides": {"count": sum(by_floor.values()), "by_floor": by_floor},
        "fallbacks": fallbacks,
        "replicate_flips": flips,
        "by_stratum": by_stratum,
    }


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------
def _facts_from_side(side: _packs.PackSide) -> SideFacts:
    return side.facts


def pack_pair_key(pack: _packs.Pack) -> str:
    """The reset-survivable content key for a pack (§3.4)."""

    def _sk(side: _packs.PackSide) -> str:
        return side_key(
            canonical_name=side.facts.canonical_name,
            entity_class=side.facts.entity_class,
            aliases=side.facts.aliases,
            doc_sha256s=[c.get("doc_sha256", "") for c in side.claims],
        )

    return pair_key(_sk(pack.left), _sk(pack.right))


def _singleton_retry(
    llm,
    pack: _packs.Pack,
    *,
    model: str,
    max_tokens: int,
    read_timeout_s: float,
    system_prompt: str | None = None,
    payload_variant: str | None = None,
) -> dict | None:
    """Re-send ONE pack alone and return its parsed row, or ``None`` (OI-231).

    The batch is the unit that fails: a single poisoned reply loses every item in it, and
    the lost population is not random (calibration-s40 batch 22 and 7 of the 28 canary
    batches were all dominated by near-empty evidence packs). Re-asking item-by-item takes
    the batch out of the failure's blast radius.

    An exception here is DATA, not an error to raise: the items that did parse must keep
    their verdicts, and an unrecovered item falls through to the OI-173 abstain — the
    terminal posture is unchanged, only the coverage improves.

    ``system_prompt`` AND ``payload_variant`` are both carried: a retried item scored under
    the production prompt or the production PAYLOAD while its batch-mates were scored under
    a candidate's is a silent, non-random hole in the measurement (session-42 plan §1).
    """
    try:
        raw = llm.generate(
            _packs.build_prompt(
                [pack], system_prompt=system_prompt, payload_variant=payload_variant
            ),
            model=model,
            max_tokens=max_tokens,
            temperature=0.0,
            extra_body={**NO_CACHE, **thinking_kwargs(False)},
            read_timeout_s=read_timeout_s,
        )
    except Exception:  # noqa: BLE001 - see docstring
        return None
    return _packs.parse_decisions(raw).get(pack.item_id)


def score_batch(
    llm,
    batch: list[_packs.Pack],
    *,
    cfg: CampaignConfig,
    model: str,
    batch_index: int = 0,
    max_tokens: int = 4096,
    read_timeout_s: float | None = None,
    log=print,
    decide_kwargs: dict | None = None,
    system_prompt: str | None = None,
    replicate_extra_fields: tuple[str, ...] = (),
    payload_variant: str | None = None,
    raw_capture: list[dict] | None = None,
) -> list[V.DecisionRecord]:
    """Score ONE batch across all replicates and reconcile (§4.2 / §5.1).

    Every replicate is a full, cache-busted call (OI-57). The per-item replicate list is
    kept on the record: a reconciled abstain and two disagreeing replicates are different
    events, and only the raw list can tell them apart afterwards.

    A replicate whose batch reply parses SHORT re-sends each unheard item as a one-item
    request before anything falls back (OI-231, :func:`_singleton_retry`) — bounded to one
    retry per item per replicate. The abstain fallback stays the terminal posture (OI-173).

    ``decide_kwargs`` is the candidate-loop seam (D-IMPL-191): extra keyword arguments
    forwarded verbatim to :func:`km.claims.adjudication.verdict.decide` (e.g.
    ``merge_floors=``). ``None`` — every production caller — forwards nothing, so the
    verdicts are byte-identical to the pipeline without the seam. The thresholds this
    function already resolves from ``cfg`` win over a same-named key, so a candidate can
    never silently re-point the campaign's own gate; pass a different ``cfg`` for that.

    ``replicate_extra_fields`` is the F3 ``distinction_field`` seam: declared reply keys
    retained onto every replicate (:func:`packs.replicate_from_row`). ``()`` — every
    production caller — is byte-identical to the plane without the seam. It reaches the
    OI-231 singleton retry as well, because the retry hands its recovered ROW back into the
    SAME ``parse -> replicate_from_row`` step the batch reply takes: there is exactly one
    call site, so a recovered item can never be built from a different payload than its
    batch-mates.

    ``payload_variant`` is the F2 seam (session-42 plan §1): the MODEL PAYLOAD variant the
    packs are rendered into, batch call and OI-231 singleton retry alike. ``None`` — every
    production caller — is byte-identical to the plane without the seam. Records produced
    under a variant carry :data:`packs.PAYLOAD_VARIANT_MARKER` in ``extra`` (MF-5), so a
    stream judged on a non-production payload is self-identifying downstream.

    OI-682 / OI-736 (lane SBFIX):

    * the reply is read against the SENT ids (:func:`packs.parse_batch_decisions`), so the SHORT
      line counts sent ids only — a foreign id that replaced a sent one no longer nets out the
      loss (the latent under-report at the old ``first_pass = len(parsed)``);
    * ``cfg.batch_parse_salvage`` (D2, default off) salvages a short reply row by row before the
      singleton retry; a salvaged batch prints its own ``SALVAGED BATCH`` line;
    * ``raw_capture`` (D1, report-only): a list the caller owns; every SHORT reply (strict parse
      short of the sent ids) appends one dict — the raw reply, the counts, the engine
      (``llm.last_endpoint``) and usage when the client exposes them. ``None`` — the default —
      captures nothing. The CALLER writes it (a worker thread here does no file I/O), to a
      ``local-only`` path: a reply can quote corpus names;
    * an item whose replicates were scored at DIFFERENT granularities (one batch-parsed, one
      re-asked alone) carries ``extra["replicate_granularity"]`` (D4's input); a uniform item
      carries nothing, so its journal line is byte-identical.
    """
    if read_timeout_s is None:
        # OI-620: the gateway mirror + 100, read at call time (was a literal 1900.0).
        read_timeout_s = client_ceiling_s()
    messages = _packs.build_prompt(
        batch, system_prompt=system_prompt, payload_variant=payload_variant
    )
    per_item: dict[str, list] = {p.item_id: [] for p in batch}
    per_item_gran: dict[str, list[str]] = {p.item_id: [] for p in batch}
    sent_ids = [p.item_id for p in batch]
    salvage = bool(getattr(cfg, "batch_parse_salvage", False))
    for rep in range(cfg.replicates):
        raw = llm.generate(
            messages,
            model=model,
            max_tokens=max_tokens,
            temperature=0.0,
            extra_body={**NO_CACHE, **thinking_kwargs(False)},
            read_timeout_s=read_timeout_s,
        )
        bp = _packs.parse_batch_decisions(raw, sent_ids, salvage=salvage)
        parsed = dict(bp.rows)
        # Counted on SENT ids (OI-682 lane SBFIX): a foreign id never nets out a loss.
        first_pass = len(parsed)
        if raw_capture is not None and bp.strict_matched < len(batch):
            raw_capture.append(
                {
                    "batch_index": batch_index,
                    "replicate": rep + 1,
                    "replicates": cfg.replicates,
                    "model": model,
                    "endpoint": getattr(llm, "last_endpoint", None),
                    "usage": getattr(llm, "last_usage", None),
                    "sent": len(batch),
                    "sent_ids": list(sent_ids),
                    "strict_matched": bp.strict_matched,
                    "matched": first_pass,
                    "salvaged": list(bp.salvaged),
                    "foreign_ids": list(bp.foreign_ids),
                    "ambiguous_ids": list(bp.ambiguous_ids),
                    "raw_reply": raw,
                }
            )
        if bp.salvaged:
            log(
                f"  !! SALVAGED BATCH {batch_index}: strict parse matched {bp.strict_matched} of "
                f"{len(batch)}, per-row salvage recovered {len(bp.salvaged)} (OI-682 D2). "
                f"(replicate {rep + 1}/{cfg.replicates})"
            )
        batch_gran = GRANULARITY_BATCH if len(batch) > 1 else GRANULARITY_SINGLETON
        for p in batch:
            if p.item_id in parsed:
                per_item_gran[p.item_id].append(batch_gran)
        # OI-231 singleton retry: ONE re-send per unparsed item per replicate, no
        # recursion. Each replicate retries its OWN failures, so a recovered verdict that
        # disagrees with the other replicate is still a flip.
        missing = [p for p in batch if p.item_id not in parsed]
        recovered = 0
        for p in missing:
            row = _singleton_retry(
                llm,
                p,
                model=model,
                max_tokens=max_tokens,
                read_timeout_s=read_timeout_s,
                system_prompt=system_prompt,
                payload_variant=payload_variant,
            )
            if row is not None:
                parsed[p.item_id] = row
                recovered += 1
            # The item was asked ALONE whether or not the retry recovered it.
            per_item_gran[p.item_id].append(GRANULARITY_SINGLETON)
        line = _packs.short_batch_diagnostic(batch_index, sent=len(batch), parsed=first_pass)
        if line:
            foreign = (
                f" ({len(bp.foreign_ids)} foreign id(s) never sent were ignored.)"
                if bp.foreign_ids
                else ""
            )
            log(
                f"{line} SINGLETON RETRY (OI-231): recovered {recovered}, "
                f"{len(missing) - recovered} finally abstained. "
                f"(replicate {rep + 1}/{cfg.replicates}){foreign}"
            )
        for p in batch:
            per_item[p.item_id].append(
                _packs.replicate_from_row(
                    parsed.get(p.item_id), extra_fields=tuple(replicate_extra_fields)
                )
            )

    out: list[V.DecisionRecord] = []
    for p in batch:
        feats = pair_features(_facts_from_side(p.left), _facts_from_side(p.right))
        v = V.decide(
            p,
            feats,
            per_item[p.item_id],
            **{
                **(decide_kwargs or {}),
                "merge_threshold": cfg.merge_threshold,
                "reject_threshold": cfg.reject_threshold,
                "residue_max_combined_claims": cfg.residue_max_combined_claims,
            },
        )
        out.append(
            V.DecisionRecord(
                item_id=p.item_id,
                action=v.action,
                pair_key=pack_pair_key(p),
                stratum=p.stratum,
                producer=str(p.extra.get("producer") or ""),
                confidence=v.confidence,
                tier=v.tier,
                override=v.override,
                replicate_flip=v.replicate_flip,
                orientation=v.orientation,
                combined_claims=feats.combined_claims,
                replicates=list(per_item[p.item_id]),
                why=v.why,
                # MF-5: no marker at all under the production payload, so a production line
                # is byte-identical; a variant makes EVERY record it produced say so.
                extra={
                    **({_packs.PAYLOAD_VARIANT_MARKER: payload_variant} if payload_variant else {}),
                    # OI-736 D4: present ONLY when mixed — a uniform line stays byte-identical.
                    **(
                        {REPLICATE_GRANULARITY_KEY: list(per_item_gran[p.item_id])}
                        if len(set(per_item_gran[p.item_id])) > 1
                        else {}
                    ),
                },
            )
        )
    return out


# ---------------------------------------------------------------------------
# the configured stack: prompts, seams, journals, the budget quantity
# ---------------------------------------------------------------------------
def _dispatch_config(toml: Mapping[str, Any] | None = None, *, phase: str | None = None):
    """``km-dispatch``'s own view of the engines, from km.toml or from a supplied mapping.

    The dispatcher is the admission authority; this reads ITS configuration rather than
    re-deriving caps, so a change to ``[dispatch.engines]`` moves the driver's bound too.
    """
    import dataclasses as _dc

    from km.common.config import load_config
    from km.dispatch.config import load_dispatch

    cfg_obj = load_config()
    if toml is not None:
        cfg_obj = _dc.replace(cfg_obj, toml=dict(toml))
    return load_dispatch(cfg_obj, phase=phase)


def _running_caps() -> dict[str, dict[str, Any]]:
    """Post-ING-1 (A-11): ``{alias: {"cap", "cap_source", "arrangement_stated_at"}}`` from the RUNNING dispatcher's
    /status, or ``{}`` when it does not answer. A process runs the caps it loaded; the width follows them."""
    snap = _running_dispatch_status()
    out: dict[str, dict[str, Any]] = {}
    for name, e in ((snap or {}).get("engines") or {}).items():
        if (
            isinstance(e, Mapping)
            and isinstance(e.get("cap"), int)
            and not isinstance(e.get("cap"), bool)
        ):
            out[str(name)] = {
                "cap": int(e["cap"]),
                "cap_source": e.get("cap_source"),
                "arrangement_stated_at": e.get("arrangement_stated_at"),
            }
    return out


def cap_of(alias: str, toml: Mapping[str, Any] | None = None, *, phase: str | None = None) -> int:
    """The dispatcher's OWN cap for ``alias``, resolved exactly as ``km-dispatch`` resolves it.

    An explicit ``[dispatch.engines].<alias>.cap`` wins; otherwise the engine's GPU row in
    ``[hosts.ceilings]``. ``load_dispatch`` builds its engine map only from the names the PHASE
    serves, so an alias outside that set has no ``EngineSpec`` and therefore no cap — that is a
    REFUSAL by name, never a silent default: a width invented for an unmodelled engine is exactly
    the "no cap, no placement" hole OI-382 warns about.

    Post-ING-1 (A-11): with NO ``toml`` and NO ``phase`` the RUNNING dispatcher's cap is used when it answers (the
    caps follow the stated serve it loaded); otherwise the file resolver (same precedence: record > km.toml).
    """
    if toml is None and phase is None:
        running = _running_caps().get(alias)
        if running is not None:
            return int(running["cap"])
    dc = _dispatch_config(toml, phase=phase)
    spec = dc.engines.get(alias)
    if spec is None:
        raise ValueError(
            f"{alias!r} is not in the {dc.phase!r} served set "
            f"({', '.join(sorted(dc.engines)) or 'no engines'}) — no cap to bound k"
        )
    return int(spec.cap)


def resolve_width(
    aliases: Sequence[str],
    *,
    requested: int | None = None,
    toml: Mapping[str, Any] | None = None,
    phase: str | None = None,
) -> tuple[int, dict[str, int], str]:
    """``(k, {alias: cap}, dispatcher mode)`` for the RESOLVED endpoint set (OI-390).

    ``k`` defaults to the sum of the engines' own caps. ``requested`` may LOWER it and is REFUSED
    above it: a width above the dispatcher's ceiling is the only direction in which ``k`` could
    act as a second admission authority, and that is the one thing the owner rule forbids.
    """
    dc = _dispatch_config(toml, phase=phase)
    caps = {a: cap_of(a, toml, phase=phase) for a in aliases}
    ceiling = sum(caps.values())
    if requested is None:
        return ceiling, caps, dc.mode
    if requested < 1:
        raise ValueError(f"--k must be at least 1, got {requested}")
    if requested > ceiling:
        raise ValueError(
            f"--k {requested} exceeds the dispatcher's own ceiling for this endpoint set "
            f"({ceiling} = {' + '.join(f'{a}:{c}' for a, c in caps.items())}) — k may LOWER the "
            "width, never raise it above the per-engine caps (OI-390: k is not a second "
            "admission authority)"
        )
    return requested, caps, dc.mode


def _running_dispatch_status() -> dict:
    """The RUNNING ``km-dispatch`` /status body, or ``{}`` when it cannot be asked (a run-log / width reading,
    never a gate). The suite stubs it (tests/conftest.py, OI-476)."""
    import os

    url = os.environ.get("KM_DISPATCH_URL") or ""
    if not url:
        return {}
    try:
        import httpx

        root = url[: -len("/v1")] if url.endswith("/v1") else url
        with httpx.Client(timeout=5.0) as client:
            data = client.get(root.rstrip("/") + "/status").json()
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — a run-log reading, never a gate
        return {}


def _running_dispatch_mode() -> str:
    """The mode the RUNNING ``km-dispatch`` reports, or ``""`` when it cannot be asked.

    ``load_dispatch`` parses THIS process's km.toml; the dispatcher runs whatever it loaded at
    its last restart, and the two can disagree (CLAUDE.md: processes run the code and config they
    loaded). ``GET /status`` carries the scheduler snapshot's ``mode``. A failure to reach it is
    not an error here — it is recorded as unread and the local parse is used — because this is a
    RUN-LOG reading, never a gate.
    """
    return str(_running_dispatch_status().get("mode") or "")


def read_prompt(rel: str) -> str:
    """Read a prompt file, resolving a relative path against the repo root.

    ``km.toml`` names prompts repo-relative (``prompts/adjudication/verifier-v2.md``) and
    the plane runs from systemd with an arbitrary working directory; resolving here means
    the same config file works from a shell, a timer and a test.
    """
    p = Path(rel)
    if not p.is_absolute():
        p = _REPO_ROOT / rel
    return p.read_text(encoding="utf-8")


def prompt_id(rel: str) -> str:
    """The id a verifier pass records (its marker's and journal rows' ``prompt``) for the
    prompt file it reads with :func:`read_prompt` and SENDS: the file's stem
    (``prompts/adjudication/verifier-v2.md`` -> ``verifier-v2``).

    OI-1181: the ONE source of both verifier passes' ids, pass 2 (``prompt_file``) and pass
    3 (``hypernym_prompt_file``), in ``_run_batches`` and in the canary's configured passes.
    Pass 2 used to take ``verifier.DEFAULT_PROMPT_ID`` ("verifier-v1", the session-41
    prompt) while ``verifier-v2.md`` was sent. That default stays as it is: the module is
    the eval original byte for byte (``test_adjudication_verifier_port``) and it is the
    eval callers' default. No reader keys on the value (journal rows written before the
    fix still say "verifier-v1").
    """
    return Path(rel).stem


def seam_kwargs_from_config(cfg: CampaignConfig) -> dict[str, Any]:
    """The configuration's PASS-1 seam arguments — a port of the candidate loop's
    ``seam_kwargs`` (``eval/tools/adjudication_candidate_loop.py``:424-435).

    This is the one place a declared configuration becomes a run, and the mapping is not
    re-derived here — it is the mapping the certified arm was SCORED under:

    * ``prompt_file`` WITH ``verifier`` is the SECOND-pass interrogation prompt and is
      NOT routed to pass 1 (:420-424). Pass 1 runs ``packs.MERGE_SYSTEM_PROMPT``;
    * ``prompt_file`` WITHOUT ``verifier`` IS pass 1's system prompt;
    * ``merge_floors`` become ``decide_kwargs["merge_floors"]``;
    * ``payload_variant`` rides pass 1 only. The verifier's second pass deliberately runs
      without it (:426-431) — a merge minted under disclosure is confirmed without it,
      which is what makes the second pass an independent presentation.

    The F3 ``schema_variant`` seam is NOT mapped: no certified configuration declares one,
    and the loop refuses ``verifier + schema_variant`` outright as an untested composition
    (:400-405). A config that grew one would fail :meth:`CampaignConfig.__post_init__`'s
    validation before reaching here.

    Returns ``{}`` for the base configuration, so a pre-W1 ``km.toml`` drives a plane that
    is byte-identical to the one it always drove.
    """
    kwargs: dict[str, Any] = {}
    decide_kwargs: dict[str, Any] = {}
    if cfg.prompt_file and not cfg.verifier:
        kwargs["system_prompt"] = read_prompt(cfg.prompt_file)
    if cfg.merge_floors:
        from km.claims.adjudication import floors as _floors

        decide_kwargs["merge_floors"] = _floors.floors_from_names(cfg.merge_floors)
    if cfg.payload_variant:
        kwargs["payload_variant"] = cfg.payload_variant
    if decide_kwargs:
        kwargs["decide_kwargs"] = decide_kwargs
    return kwargs


def _journal_path(log_path: Path, suffix: str) -> Path:
    """``decisions.jsonl`` + ``"-firstpass"`` -> ``decisions-firstpass.jsonl``.

    The slice runner's own shapes (``adjudication_slice_run.py``:482/499/544), so a
    production run's journals and a certification run's are read by the same tooling.
    """
    p = Path(log_path)
    return p.with_name(f"{p.stem}-{suffix}{p.suffix}")


#: Confident merges applied by ANY campaign actor that no QA verdict has been recorded
#: against. THE budget quantity (§3.6): it counts what the owner still OWES a sitting, it
#: reads the DATABASE rather than the run (a crashed run's merges count), and W2's draw
#: sizes its `merges` arm from the same population.
_UNJUDGED_MERGES_SQL = f"""
SELECT count(*)
  FROM km.review_items ri
 WHERE ri.decided_by LIKE '{_actors.CAMPAIGN_ACTOR_PREFIX}%'
   AND ri.decision->>'reason' = '{_wb.REASON_MACHINE_MERGE}'
   AND NOT EXISTS (
        SELECT 1 FROM km.audit_log al
         WHERE al.action = :qa_verdict
           AND al.ref->>'item_id' = ri.item_id::text
       )
"""


def unjudged_applied_merges(conn, *, actor: str | None = None) -> int:
    """Confident merges applied by the machine plane that no QA verdict has judged yet.

    ``actor`` (W8-5 lane Z, R-104-5) scopes the count to ONE campaign actor. A LIFTED (Han)
    campaign's budget counts only its own merges: the plane-wide count carries every en/ru
    campaign's owed merges (6,335 on the 2026-09-23 ``km``, Fable r1), so a budgeted lifted
    run would halt at record 0, and — the other way round — Han merges would consume the
    en/ru relight's budget. The ordinary reading (``actor=None``) is unchanged.
    """
    from km.review import qa_gate

    sql, params = _UNJUDGED_MERGES_SQL, {"qa_verdict": qa_gate.QA_VERDICT_AUDIT_ACTION}
    if actor is not None:
        needle = f"ri.decided_by LIKE '{_actors.CAMPAIGN_ACTOR_PREFIX}%'"
        if needle not in sql:
            # Code review r1 m3: a no-op replace would WIDEN the lifted budget to the plane.
            raise RuntimeError(
                f"unjudged_applied_merges(actor=...): the plane-wide predicate {needle!r} is not "
                "in _UNJUDGED_MERGES_SQL — refusing to count an unscoped budget as the actor's"
            )
        sql = sql.replace(needle, "ri.decided_by = :actor")
        params = {**params, "actor": actor}
    return int(conn.execute(text(sql), params).scalar_one())


# ---------------------------------------------------------------------------
# the run
# ---------------------------------------------------------------------------
@dataclass
class RunResult:
    campaign_id: str
    scored: int = 0
    applied: int = 0
    outcomes: dict[str, int] = field(default_factory=dict)
    #: Human-readable halt sentence (unchanged field; still printed by the CLI).
    halted: str = ""
    endpoints: list[str] = field(default_factory=list)
    #: MACHINE-readable halt cause: ``""`` | ``"dark"`` | ``"merge_budget"``. W2 keys the
    #: post-run draw on it; prose is not a predicate.
    halted_reason: str = ""
    #: Confident merges this run APPLIED (not scored). Sizes the owed sitting.
    merges_applied: int = 0
    #: The configuration every applied record was produced under.
    config_sha: str = ""
    #: DEV MODE (R-D2): the run wrote under an endpoint outside ``[extraction].endpoints``.
    endpoint_uncertified: bool = False
    #: ``km.audit_log.id`` of the one ``adjudication.uncertified_endpoint`` row this run
    #: wrote, or ``None``. Named so the operator's log points at the record, not at prose.
    uncertified_audit_id: int | None = None
    #: DEV MODE: merge-budget halts were disabled for this run (``--unbounded``).
    unbounded: bool = False
    #: THE DOOR'S READING, ``{endpoint: stated root}`` (MAJOR-2). Empty on a
    #: hand-built config, which has no door. The operator's log should point at the weights,
    #: not at the alias: an alias is not an identity.
    serve_roots: dict[str, str] = field(default_factory=dict)
    #: How :attr:`serve_roots` was read (:data:`STATED_READ_SOURCE`).
    serve_read_source: str = ""
    #: The door's ANSWER: every resolved endpoint reported ``[adjudication].certified_root``.
    serve_certified: bool = False
    # ---- OI-390: the fan-out reading ------------------------------------------------------
    #: The driver's in-flight bound for this run: ``sum`` of the RESOLVED engines' dispatcher
    #: caps (or an operator ``--k`` at or below it). NOT an admission authority — every request
    #: still self-admits at ``km-dispatch /acquire``; in the retrieval phase the dispatcher runs
    #: ``observe`` and admits unconditionally, so THIS number is the effective limit there.
    width: int = 0
    #: The highest occupancy any unit saw at submission — the width the driver ACHIEVED, which
    #: is the OI-390 reading. A serial regression shows up here as 1.
    max_in_flight: int = 0
    #: Units whose model work RAISED. One is enough to halt (``halted_reason='engine_error'``).
    errors: int = 0
    #: Units whose results arrived after the halt was observed and were therefore DISCARDED
    #: rather than journaled. Their items stay ``todo`` and a resume re-scores them: re-scoring
    #: costs model calls, journaling-without-applying costs decisions.
    dropped_after_halt: int = 0
    #: Units that entered the scorer after the halt flag was already raised — the racing window
    #: between ``bounded_run``'s pre-submission check and a halt observed inside ``log_append``.
    submitted_after_halt: int = 0
    #: The dispatcher's mode as the RUNNING dispatcher reports it (``admit``/``observe``), or
    #: ``""`` when it was not read. A process runs the config it loaded; the local toml is a
    #: second opinion, not the answer.
    dispatch_mode: str = ""
    #: Error classes seen, ``{class: count}`` — an engine that died reads differently from a
    #: pack that would not build.
    error_classes: dict[str, int] = field(default_factory=dict)
    #: True when :attr:`dispatch_mode` came from the RUNNING dispatcher's ``/status`` rather than
    #: from this process's own km.toml parse. A silent fallback would make "could not ask" and
    #: "asked, and it agrees" indistinguishable.
    dispatch_mode_read: bool = False
    #: Item ids of every unit whose model work RAISED. They stay ``todo`` and a resume re-scores
    #: them; naming them means "which batch died" needs no cross-reference to the driver's WARN.
    unjournaled_ids: list[str] = field(default_factory=list)
    # ---- W8-5 lane Z (R-104-5): the run-time language-scope screen ------------------------
    #: Manifest items the RUN-TIME fence screened OUT (no decision row, no journal line). The
    #: draw-time fence alone is bypassed by a resumed standing manifest or a manifest FILE; this
    #: count makes the second screen visible. On a lifted run it should be 0 — the lifted draw
    #: admits only the lifted script — so a non-zero value there means the manifest was mixed.
    fenced_at_run: int = 0
    fenced_ids: list[str] = field(default_factory=list)
    #: The ``Script`` values a NAMED campaign lifted (``--lift-adjudication-fence``), or ``()``.
    fence_lifted: tuple[str, ...] = ()
    #: ``km.audit_log.id`` of the one ``adjudication.fence_lifted`` row an applying lifted run
    #: wrote, or ``None``.
    fence_lifted_audit_id: int | None = None


#: A seam's parameter DEFAULT — i.e. "the caller did not pass this one". Mirrors
#: ``run_campaign``'s signature exactly. The pre-W1 refusal keyed on ``is not None`` /
#: ``bool(...)``, so an EXPLICIT empty value counted as a seam; that must stay true.
_SEAM_DEFAULTS: dict[str, Any] = {
    "decide_kwargs": None,
    "system_prompt": None,
    "replicate_extra_fields": (),
    "payload_variant": None,
}


def _seam_conflicts(cfg: CampaignConfig, explicit: dict[str, Any]) -> list[str]:
    """Explicit caller seams that DIFFER from what the loaded configuration says.

    A caller restating the config's own seams is fine — the calibration harness and the
    canary both do it. A caller passing something ELSE with ``apply=True`` is an
    experimental candidate trying to write, which is the thing the original refusal
    (``campaign.py``:596-610, "candidate seams never apply") exists to prevent. W1 keeps
    that refusal and narrows it from "any seam" to "any DIFFERENT seam", because after W1
    the production seams ARE the config.

    ⚠ **"Not passed" means EQUAL TO THE PARAMETER DEFAULT, not "falsy".** The pre-W1
    refusal fired on ``decide_kwargs is not None``, so an explicit ``decide_kwargs={}``
    was a seam — and
    ``tests/unit/claims/test_adjudication_campaign.py:520-534`` passes exactly that,
    with the BASE config, and expects "never apply". Skipping empty containers here would
    let that call fall through to the certificate check and fail on the wrong message.
    An explicitly-passed seam is a conflict unless it is EXACTLY the config-derived value.
    """
    from_cfg = seam_kwargs_from_config(cfg)
    conflicts: list[str] = []
    for name, value in explicit.items():
        if value == _SEAM_DEFAULTS[name]:
            continue  # not passed at all
        want = from_cfg.get(name)
        if name == "decide_kwargs":
            # Compare floor LABELS, not callable identity: two resolutions of the same
            # declared floor list are the same plane. ``want`` is None when the config
            # declares no floors, and an explicit ``{}`` is NOT None — hence a conflict,
            # which is the pre-W1 behaviour the five existing tests are written against.
            if want is None:
                conflicts.append(name)
                continue
            got_l = [getattr(f, "__name__", "") for f in (value or {}).get("merge_floors", ())]
            want_l = [getattr(f, "__name__", "") for f in (want or {}).get("merge_floors", ())]
            if got_l != want_l or set(value) - {"merge_floors"}:
                conflicts.append(name)
        elif value != want:
            conflicts.append(name)
    return conflicts


def load_packs(conn, item_ids: list[str]) -> list[_packs.Pack]:
    """Build packs for a manifest slice, skipping items that have since disappeared."""
    out: list[_packs.Pack] = []
    for iid in item_ids:
        row = (
            conn.execute(
                text("SELECT item_id, ref FROM km.review_items WHERE item_id = :i"), {"i": iid}
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            continue
        try:
            out.append(_packs.build_pack(conn, row))
        except ValueError:
            # A side no longer exists. Tier 0 would block it anyway; skipping here saves
            # the model call and keeps the batch full of judgeable pairs.
            continue
    return out


_SCREEN_REFS_SQL = """
SELECT ri.item_id::text AS item_id, ri.ref
  FROM km.review_items ri
 WHERE ri.item_id = ANY(CAST(:ids AS uuid[]))
"""

_SCREEN_NAMES_SQL = """
SELECT e.entity_id::text AS entity_id, e.canonical_name
  FROM km.entities e
 WHERE e.entity_id = ANY(CAST(:ids AS uuid[]))
"""


def _as_uuid(value: Any) -> str | None:
    import uuid as _uuid_mod

    try:
        return str(_uuid_mod.UUID(str(value)))
    except (TypeError, ValueError):
        return None


def screen_manifest(
    conn,
    manifest: list[ManifestRow],
    *,
    lifted: frozenset[Script] = frozenset(),
    languages: dict[str, str] | None = None,
) -> tuple[list[ManifestRow], dict[str, str], list[str]]:
    """THE RUN-TIME LANGUAGE-SCOPE SCREEN (W8-5 lane Z, R-104-5; R-143-104).
    ``(kept, scripts, fenced)``, and ``languages`` filled in place when the caller passes one
    (the 3-tuple is kept so the committed probes that unpack it still type-check).

    The draw-time fence (:func:`draw_manifest`) is bypassed by two paths the plane already
    has: the standing stage RESUMES a frozen manifest (``newest_non_terminal_standing``), and
    a named campaign runs a manifest FILE (``--manifest``). Neither re-screens, so a manifest
    frozen before the re-key, or hand-made, would bring fenced pairs to the apply. This screen
    re-reads each item's CURRENT ref, resolves its script with the SAME resolver
    (:func:`pair_script`, the two entities' canonical names as the last step) and applies the
    SAME fence — two-sided under a lift — and, UNLIFTED, the SAME en/ru scope predicate the
    draw applies (``certified.scope_refusal`` over :func:`load_scope_sides`, R-143-104).

    * ``kept`` — the manifest minus every fenced or out-of-scope item, in order. A screened
      item writes NO decision row and no journal line: exactly the draw fence's "no trace" rule.
    * ``scripts`` — ``{item_id: Script value}`` for every resolved item, stamped as
      ``pair_script`` on the decision ref at apply.
    * ``fenced`` — the screened-out ids (script fence and scope alike).
    * ``languages`` (out-parameter) — ``{item_id: language code}`` for every KEPT item with a
      code, stamped as
      ``pair_language`` on the decision ref at apply. Unlifted, every kept item's code is in
      ``certified.ADJUDICATION_LANGUAGES``; the QA draw and the rule-1c pool read this stamp.

    An item whose row is gone is KEPT (``load_packs`` skips it, as it always has) — the screen
    decides eligibility, not existence. Keyed reads per call, never a scan.
    """
    from km.claims.adjudication.certified import normalise_language

    ids = [r.item_id for r in manifest]
    valid = [i for i in (_as_uuid(x) for x in ids) if i]
    refs: dict[str, dict] = {}
    if valid:
        for row in conn.execute(text(_SCREEN_REFS_SQL), {"ids": valid}).mappings():
            refs[str(row["item_id"])] = dict(row["ref"] or {})
    # The blind spot: no language AND an empty surface. Only those rows need the names.
    need: set[str] = set()
    for ref in refs.values():
        if not str(ref.get("language") or "").strip() and not str(ref.get("surface") or ""):
            for side in ("left_entity_id", "right_entity_id"):
                eid = _as_uuid(ref.get(side))
                if eid:
                    need.add(eid)
    names: dict[str, str] = {}
    if need:
        for row in conn.execute(text(_SCREEN_NAMES_SQL), {"ids": sorted(need)}).mappings():
            names[str(row["entity_id"])] = str(row["canonical_name"] or "")
    # R-143-104: the en/ru scope, unlifted only — ONE batched entity read for the manifest.
    out_of_scope = {} if lifted else scope_refusals(conn, refs)
    kept: list[ManifestRow] = []
    scripts: dict[str, str] = {}
    fenced: list[str] = []
    if languages is None:
        languages = {}
    for r in manifest:
        key = _as_uuid(r.item_id) or r.item_id
        ref = refs.get(key)
        if ref is None:
            kept.append(r)
            continue
        side_names = tuple(
            names.get(_as_uuid(ref.get(s)) or "", "") for s in ("left_entity_id", "right_entity_id")
        )
        script = pair_script(ref, names=side_names)
        if script is not None:
            scripts[r.item_id] = script.value
        if script_unready_pair(ref, lifted=lifted, names=side_names) or key in out_of_scope:
            fenced.append(r.item_id)
            continue
        lang = normalise_language(ref.get("language"))
        if lang:
            languages[r.item_id] = lang
        kept.append(r)
    return kept, scripts, fenced


def run_campaign(
    engine,
    *,
    campaign_id: str,
    manifest: list[ManifestRow],
    cfg: CampaignConfig,
    log_path: Path,
    llm=None,
    apply: bool = False,
    model: str | None = None,
    packs_by_id: dict[str, _packs.Pack] | None = None,
    log=print,
    decide_kwargs: dict | None = None,
    system_prompt: str | None = None,
    replicate_extra_fields: tuple[str, ...] = (),
    payload_variant: str | None = None,
    merge_budget: int | None = None,
    unbounded: bool = False,
    width: int | None = None,
    on_tick=None,
) -> RunResult:
    """Score (and optionally apply) one campaign's manifest, running the CONFIGURED stack.

    **Per batch: pass 1 -> verifier -> hypernym -> apply** (RS-5 §1). Before W1 this
    scored and applied in one step with no second pass, because the verifier reached only
    the eval scoring path. The three streams are journaled beside ``log_path`` in the slice
    runner's shapes — ``-firstpass`` BEFORE any rewrite, because verifier demotions are
    unreconstructible from the first pass's replicates afterwards.

    ``log_path`` (the FINAL stream) remains the resume cursor: an item lands there only
    after all three passes, so a crash mid-stack re-scores that batch rather than resuming
    with an unverified merge.

    **Both halts stop the run rather than degrading it.** A gate that goes DARK between
    batches and a reached ``merge_budget`` each return immediately, before anything is
    appended: ``decisions.jsonl`` is the resume cursor, so a record journaled and not
    applied would be skipped forever once the gate is re-lit or the sitting is done. The
    pre-W1 code flipped ``apply = False`` and kept scoring, which was safe only while the
    append and the write were independent.

    ``apply=False`` is the SCORING mode the canary and the calibration use. ``packs_by_id``
    is the offline mode and can NEVER drive writes. The candidate seams
    (``decide_kwargs`` / ``system_prompt`` / ``replicate_extra_fields`` /
    ``payload_variant``) may now be RESTATED by a caller that agrees with the loaded
    configuration; anything DIFFERENT is still refused alongside ``apply=True``.

    ``unbounded`` is DEV MODE's declaration (R-D2) that the caller deliberately disabled
    the merge-budget halt; it is RECORDED, never acted on — ``merge_budget=None`` is what
    actually disables the halt, and passing ``unbounded=True`` beside a budget is refused
    rather than silently believed. The DARK-gate halt and the engine-down refusal are NOT
    reachable from it: an unsupervised campaign must still stop when the administrator
    darkens the plane or the serve dies.

    ``merge_budget`` (§3.6, ruling 2) stops applying when
    :func:`unjudged_applied_merges` reaches it — read from the DATABASE once per batch and
    tracked per record inside the apply loop, so a batch cannot overshoot the sitting's
    size. ⚠ It counts EVERY campaign-actor confident merge with no QA verdict row, not
    only this run's and not only "since the relight": there is no relight epoch in the
    data. On the development substrate that is exact, because ``reset-dev.sh`` dissolves
    the prior merges; on a long-lived substrate it would over-count and stop early, which
    is the safe direction and is stated here rather than discovered later.
    """
    explicit = {
        "decide_kwargs": decide_kwargs,
        "system_prompt": system_prompt,
        "replicate_extra_fields": tuple(replicate_extra_fields),
        "payload_variant": payload_variant,
    }
    # ⚠ CHECK ORDER IS PART OF THE CONTRACT, and three tests depend on it:
    #   1. seam conflict      -> "…differ from the loaded configuration — candidate seams
    #                             never apply…"   (five EXISTING tests match "never apply")
    #   2. offline packs      -> "offline packs never apply…"
    #                             (test_offline_packs_still_never_apply)
    #   3. the certificate    -> "…NOT the certified one…"
    #                             (test_an_uncertified_config_is_refused_last_and_says_so)
    # 1 and 2 are refusals about the CALL; 3 is about the CONFIGURATION, and it comes last
    # so a structurally-impossible call never gets a message about its config instead.
    conflicts = _seam_conflicts(cfg, explicit)
    if conflicts and apply:
        # The wording is load-bearing: five existing tests match on the substring
        # "never apply" (tests/unit/claims/test_adjudication_campaign.py:525/657/729/757,
        # tests/unit/eval_tools/test_adjudication_candidate_loop.py:87). The message may
        # GROW — after W1 it must also say WHICH seams and against what — but it may not
        # lose the words those tests are written against.
        raise ValueError(
            f"caller seams {sorted(conflicts)} differ from the loaded configuration — "
            "candidate seams never apply; experimental verdicts must not write. Change "
            "km.toml (and re-certify), or run with apply=False."
        )
    if packs_by_id is not None and apply:
        raise ValueError("offline packs never apply — snapshot evidence must not drive writes")
    # ⚠ THE SERVE-IDENTITY DOOR, before ANY scoring (OI-421 (a)): a campaign that scores on
    # the wrong weights has produced verdicts nothing can attribute, whether or not it wrote
    # them. It reads the STATED root behind each name (R-147-264), not the name — and it is here,
    # in the library, for `light_gate`'s reason: a screen that exists only in the CLI is a
    # screen bypassed by calling one layer lower. No door on a hand-built config
    # (`certified_root == ""`), which declares its own serves.
    cfg = screen_serve(cfg, log=log)
    if apply:
        # ⚠ THE SCREEN THAT CANNOT LIVE IN THE CLI ALONE (`light_gate`'s reasoning). The
        # endpoint set is PHASE-RESOLVED, so a retrieval-phase config resolves
        # `[adjudication].retrieval_endpoint` with no flag typed by anyone — and without
        # this (before D-IMPL-289 it resolved `km-generate`), an `--apply` would
        # write under a serve the certificate never covered while `scoring_sha` still said
        # CERTIFIED, which is the exact hole the `--endpoint` guard was built to close.
        # Permission (the flag, or dev_mode under --standing) is what sets the marker; the
        # marker is what moves the sha; no marker plus an uncertified serve = refuse.
        # ⚠ `serve_certified` is the DOOR's answer and it governs the NAME list: an
        # endpoint outside [extraction].endpoints whose engine reports the certified
        # root IS the certified plane (km-adjudication, owner ruling 2026-09-16), and
        # an endpoint inside it that has been re-served is not. The name check survives
        # for configs with no door (`certified_root == ""`), where it is all there is.
        unc = cfg.uncertified_in_use()
        if unc and not cfg.uncertified_endpoint and not cfg.serve_certified:
            raise ValueError(
                f"refusing to apply on {list(unc)}: the resolved endpoint set is not within "
                f"[extraction].endpoints {list(cfg.extraction_endpoints)} (phase "
                f"{cfg.phase!r}), and the certificate's leg (c) (D-IMPL-201) proved "
                "agreement on those endpoints only. Score without apply, run in the "
                "ingestion phase, or — on a development corpus — permit it explicitly "
                "(`--allow-uncertified-endpoint`, or `[adjudication].dev_mode = true` for "
                "the standing stage), which RECORDS the uncertified serve in the config sha."
            )
        # THE gap this plan closes: only the CERTIFIED plane may write. ``_scoring`` —
        # identical to ``assert_certified`` for every ordinary config, and relaxed for the
        # ENDPOINT alone when dev mode set ``uncertified_endpoint`` (R-D2).
        from km.claims.adjudication import certified as _certified

        _certified.assert_scoring_certified(cfg)

    from km.common import gateway_ledger
    from km.common.llm import LLMClient

    res = RunResult(campaign_id=campaign_id, config_sha=cfg.scoring_sha())
    res.fence_lifted = tuple(cfg.fence_lifted)
    # ⚠ THE RUN-TIME LANGUAGE-SCOPE SCREEN (W8-5 lane Z, R-104-5), before ANY model call: a
    # resumed or hand-made manifest must not bring a fenced pair to the scorer, let alone to
    # the apply. Offline packs never apply and carry no ref to read, so they are not screened.
    from km.common.lang import Script as _Script

    lifted = frozenset(_Script(s) for s in cfg.fence_lifted)
    pair_scripts: dict[str, str] = {}
    pair_languages: dict[str, str] = {}
    if packs_by_id is None and engine is not None:
        with engine.connect() as conn:
            manifest, pair_scripts, fenced = screen_manifest(
                conn, manifest, lifted=lifted, languages=pair_languages
            )
        res.fenced_at_run, res.fenced_ids = len(fenced), fenced
        if fenced and lifted and apply:
            # Code review r1 m1: a LIFTED draw admits ONLY the lifted script, so a screened
            # item here means the manifest was mixed or tampered with. Refuse before any
            # model call — nothing has been written. An UNLIFTED run keeps warning below: a
            # resumed pre-re-key manifest (W37's frozen `ja` items) is the designed case.
            raise ValueError(
                f"REFUSING the lifted run {campaign_id!r}: {len(fenced)} manifest item(s) are "
                f"not {','.join(cfg.fence_lifted)} (e.g. {', '.join(fenced[:4])}) — a lifted "
                "manifest must hold only the lifted script (R-104-5). Re-draw it with "
                "`km adjudicate draw --lift-adjudication-fence`."
            )
        if fenced:
            log(
                f"  !! language-scope fence: {len(fenced)} manifest item(s) screened OUT at "
                f"run time ({'lifted ' + ','.join(cfg.fence_lifted) if lifted else 'unlifted'}"
                f"; e.g. {', '.join(fenced[:4])}) — no decision row is written for them"
            )
    # MAJOR-2: the reading the door took, carried out of the run rather than only logged.
    res.serve_roots = cfg.serve_roots_dict()
    res.serve_read_source = cfg.serve_read_source
    res.serve_certified = bool(cfg.serve_certified)
    llm = llm or LLMClient(purpose=gateway_ledger.PURPOSE_ADJUDICATE)  # OI-363
    endpoints = list(cfg.endpoints)
    if not endpoints:
        raise ValueError("no adjudication endpoints resolved from [extraction] — refusing to run")
    alive = probe_endpoints(llm, endpoints)
    if not alive:
        raise RuntimeError(
            f"none of the resolved endpoints answered a 1-token probe: {endpoints}. The model "
            "host serves EITHER the ingestion set OR the retrieval set — ask the owner to "
            "switch, or pass --endpoint."
        )
    res.endpoints = alive
    if len(alive) < len(endpoints):
        log(f"  ! only {len(alive)}/{len(endpoints)} endpoints answered: using {alive}")

    res.endpoint_uncertified = bool(cfg.uncertified_endpoint)
    res.unbounded = bool(unbounded)
    if apply:
        # ⚠ AFTER the probe, so the row records a run that actually started, and before the
        # first batch, so a crash mid-run still leaves the declaration behind. Written only
        # under `apply`: a scoring run writes nothing anywhere, and a marker for a run that
        # changed nothing is a record with no act behind it.
        res.uncertified_audit_id = _record_dev_mode(
            engine, res, campaign_id=campaign_id, cfg=cfg, merge_budget=merge_budget, log=log
        )
        # ⚠ ONE row per APPLYING run, unconditionally — including the ordinary certified run,
        # which is exactly the case `_record_dev_mode` says nothing about (Fable review
        # MAJOR-3). The certified sha now spans SERVES, proved by a runtime read: without
        # this row an applied campaign's durable record says "certified sha, alias
        # km-adjudication" and relies on the alias never having been re-served. Same shape as
        # E6's five-key serving attestation, arriving on the write plane.
        _record_serve_screened(engine, res, campaign_id=campaign_id, cfg=cfg)
        if cfg.fence_lifted:
            res.fence_lifted_audit_id = _record_fence_lifted(
                engine, res, campaign_id=campaign_id, cfg=cfg, log=log
            )

    # Explicit seams win when the caller restated them; otherwise the CONFIG is the seam.
    # An explicit seam counts as passed unless it equals its parameter DEFAULT — the same
    # rule _seam_conflicts applies (an explicit {} is a seam, not an omission).
    seams = {
        **seam_kwargs_from_config(cfg),
        **{k: v for k, v in explicit.items() if v != _SEAM_DEFAULTS[k]},
    }
    # ---- OI-390: the fan-out width, resolved from the RESOLVED endpoint set -----------
    # k defaults to the sum of the engines' own dispatcher caps; an operator --k may lower it
    # and is refused above it. Not a second admission authority: every request still
    # self-admits at km-dispatch /acquire. In the retrieval phase the dispatcher runs
    # `observe` and admits unconditionally, so this number is the effective limit there — and
    # the mode is read from the RUNNING dispatcher, because a process runs the config it
    # loaded, not the one on disk.
    try:
        k, caps, mode = resolve_width(alive, requested=width)
    except ValueError as exc:
        # The endpoint set is not modelled by the dispatcher — a hand-built config, or an alias
        # outside the phase's served set. There is no ceiling to check a width against here.
        #
        # ⚠ The REFUSAL for an operator-named alias lives at the CLI boundary, where the person
        # who typed `--endpoint`/`--k` can be told which phase serves what (`km adjudicate run`
        # calls `resolve_width` itself and refuses). At the LIBRARY seam the caller is a harness
        # with its own config, so this degrades rather than raising — loudly, both ways:
        caps, mode = {}, ""
        if width is None:
            # Fail SAFE to serial: today's behaviour, byte-identical in the rows it appends. A
            # serial regression must be VISIBLE, which is what `k=1 max_in_flight=1` makes it.
            k = 1
            log(f"  ! fan-out UNBOUNDED BY THE DISPATCHER ({exc}) — falling back to k=1 (serial)")
        else:
            k = max(1, int(width))
            log(
                f"  ! width {k} requested but the endpoint set is NOT MODELLED by the dispatcher "
                f"({exc}) — there is no per-engine ceiling to check it against; running at the "
                "requested width and recording that it was unchecked"
            )
    # ⚠ The RUNNING dispatcher's mode and the local parse print SEPARATELY, and a failed read
    # prints `running=unread` rather than silently borrowing the local value (work review
    # MINOR-3): a process runs the config it loaded, so "we could not ask" and "we asked and it
    # agrees" must not render identically.
    running = _running_dispatch_mode()
    res.dispatch_mode = running or mode
    res.dispatch_mode_read = bool(running)
    res.width = k
    log(
        f"  dispatch: running={running or 'unread'} local={mode or 'unresolved'} caps="
        + (", ".join(f"{a}:{c}" for a, c in caps.items()) or "none")
        + f" k={k}"
    )
    if running and mode and running != mode:
        log(
            f"  ! dispatcher MODE DISAGREES: running={running} local-config={mode} "
            "— the running dispatcher loaded its config at its last restart"
        )
    # Post-ING-1 (A-1): where each width cap came from (the stated serve, the engine, or the km.toml fallback).
    rc = _running_caps()
    if caps:
        log(
            "  caps from: "
            + ", ".join(
                f"{a}:{(rc.get(a) or {}).get('cap_source') or 'file'}"
                f"@{(rc.get(a) or {}).get('arrangement_stated_at') or '-'}"
                for a in caps
            )
        )

    return _run_batches(
        engine,
        res=res,
        campaign_id=campaign_id,
        manifest=manifest,
        cfg=cfg,
        log_path=Path(log_path),
        llm=llm,
        apply=apply,
        model=model,
        packs_by_id=packs_by_id,
        log=log,
        alive=alive,
        seams=seams,
        merge_budget=merge_budget,
        width=k,
        on_tick=on_tick,
        pair_scripts=pair_scripts,
        pair_languages=pair_languages,
    )


#: W8-5 lane Z (R-104-5): the durable declaration of a NAMED campaign that lifted the
#: language-scope fence. ONE row per applying lifted run.
FENCE_LIFTED_AUDIT_ACTION = "adjudication.fence_lifted"


def _record_fence_lifted(
    engine, res: RunResult, *, campaign_id: str, cfg: CampaignConfig, log
) -> int:
    """Write the ``adjudication.fence_lifted`` row and WARN. Called only under ``apply``."""
    from km.claims.adjudication.certified import CERTIFIED_CONFIG_SHA

    ref = {
        "campaign_id": campaign_id,
        "fence_lifted": list(cfg.fence_lifted),
        "config_sha": res.config_sha,
        "certified_config_sha": CERTIFIED_CONFIG_SHA,
        "fenced_at_run": res.fenced_at_run,
        "ruling": "owner ruling R-104-5 (session 104): Han entity-merge items leave the "
        "machine-accept pool until a Han-script rule 1c exists; a NAMED dev campaign may "
        "lift the fence for itself only, on the development corpus (invariant 3's dev rule, "
        "never production). Its rows carry a moved config_sha and never join the certified "
        "rule-1c pool.",
    }
    log(
        f"  !! WARN: LANGUAGE-SCOPE FENCE LIFTED for {list(cfg.fence_lifted)} (R-104-5) — "
        f"config_sha {res.config_sha[:16]}… (certified {CERTIFIED_CONFIG_SHA[:16]}…); only "
        "these scripts are adjudicated by this run"
    )
    with engine.begin() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref)"
                    " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
                ),
                {
                    "a": _actors.campaign_actor(campaign_id),
                    "ac": FENCE_LIFTED_AUDIT_ACTION,
                    "r": json.dumps(ref, ensure_ascii=False, default=str),
                },
            ).scalar_one()
        )


#: DEV MODE's durable declaration (owner ruling R-D2, session 81). ONE row per applying run
#: that lifted a default: the uncertified serve, the disabled merge-budget halt, or both.
#: A separate action rather than a key on every decision row, because it is a fact about
#: the RUN and an operator asking "under what did this campaign write?" should not have to
#: reconstruct it from 29,000 decision refs.
DEV_MODE_AUDIT_ACTION = "adjudication.uncertified_endpoint"

#: THE SERVE ATTESTATION (Fable review MAJOR-3, OI-421/OI-424). ONE row per APPLYING run,
#: written whatever the door answered — the certified case included, because that is the case
#: whose only other trace is a sha that a NAME could once have earned. What it records is the
#: RUNTIME reading: which aliases were called, what weights their engines reported, what the
#: certified root was, and how the reading was taken.
SERVE_SCREENED_AUDIT_ACTION = "adjudication.serve_screened"

#: The owner's attestation about HOW the certified adjudication weights are served — the part
#: of the E6 five-key serving attestation the code CANNOT read (``/v1/models`` gives ``root``,
#: never ``max_model_len`` / quantization / kv-cache dtype). Recorded as a quoted claim with a
#: date and a ruling, never as a measurement.
SERVE_ATTESTATION = (
    "owner 2026-09-16 (D-IMPL-289): km-adjudication is served with EXACTLY the extract "
    "endpoints' configuration; the stated weights root (R-147-264) is the part this code checks."
)


def _record_serve_screened(engine, res: RunResult, *, campaign_id: str, cfg: CampaignConfig) -> int:
    """Write the one ``adjudication.serve_screened`` row for an applying run.

    Separate from :data:`DEV_MODE_AUDIT_ACTION`, which fires only when something was LIFTED.
    This row fires on every apply, so "what was serving when this campaign wrote?" has an
    answer for the ordinary certified run too.
    """
    ref = {
        "campaign_id": campaign_id,
        "endpoints": list(res.endpoints),
        "roots": res.serve_roots,
        "certified_root": cfg.certified_root,
        "serve_certified": bool(res.serve_certified),
        "read_source": res.serve_read_source,
        "config_sha": res.config_sha,
        "phase": cfg.phase,
        "attestation": SERVE_ATTESTATION,
    }
    with engine.begin() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref)"
                    " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
                ),
                {
                    "a": _actors.campaign_actor(campaign_id),
                    "ac": SERVE_SCREENED_AUDIT_ACTION,
                    "r": json.dumps(ref, ensure_ascii=False, default=str),
                },
            ).scalar_one()
        )


def _record_dev_mode(
    engine,
    res: RunResult,
    *,
    campaign_id: str,
    cfg: CampaignConfig,
    merge_budget: int | None,
    log,
) -> int | None:
    """Write the dev-mode declaration and WARN, or return ``None`` when nothing was lifted."""
    if res.unbounded and merge_budget is not None:
        raise ValueError(
            f"unbounded=True was declared beside merge_budget={merge_budget} — the budget "
            "halt is disabled by passing merge_budget=None, and a declaration that does "
            "not match the run is worse than no declaration"
        )
    if not (res.endpoint_uncertified or res.unbounded):
        return None
    from km.claims.adjudication.certified import CERTIFIED_CONFIG_SHA

    ref = {
        "campaign_id": campaign_id,
        "endpoint_uncertified": res.endpoint_uncertified,
        "endpoint": cfg.uncertified_endpoint,
        "endpoints_run": list(res.endpoints),
        # The phase is what RESOLVED the serve when no --endpoint was typed, so a reader
        # asking "why was this run on THAT alias?" does not have to reconstruct it.
        "phase": cfg.phase,
        # MAJOR-2: the ROOTS the door actually read and HOW, not only the alias — the alias
        # is the thing that was shown not to be an identity.
        "serve_roots": res.serve_roots,
        "serve_read_source": res.serve_read_source,
        "certified_root": cfg.certified_root,
        "dev_mode": cfg.dev_mode,
        "unbounded": res.unbounded,
        "config_sha": res.config_sha,
        "certified_config_sha": CERTIFIED_CONFIG_SHA,
        "ruling": "owner ruling R-D2 (session 81): the development corpus adjudicates "
        "without artificial constraints. The nine scoring-active fields are still the "
        "certified ones; the SERVE and the merge-budget halt are what this row lifts.",
    }
    if res.endpoint_uncertified:
        # L12 TP-4 (R-146-24): a PERMITTED development run behaves as today — its rule-1c reading did not ask which
        # model earned the record; `serve_roots` above names the model that answered.
        ref["rule_1c_model_test"] = "not asked (permitted development run)"
    if res.endpoint_uncertified:
        log(
            f"  !! WARN: UNCERTIFIED SERVE — writing under endpoint "
            f"{cfg.uncertified_endpoint!r}, which is not in [extraction].endpoints; "
            f"config_sha {res.config_sha[:16]}… (certified {CERTIFIED_CONFIG_SHA[:16]}…); "
            f"roots read: {res.serve_roots} ({res.serve_read_source}) vs certified "
            f"{cfg.certified_root} "
            "— these merges are NOT attributable to the certified serve"
        )
    if res.unbounded:
        log("  !! WARN: UNBOUNDED — the merge-budget halt is disabled for this run (R-D2)")
    with engine.begin() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref)"
                    " VALUES (:a, :ac, CAST(:r AS jsonb)) RETURNING id"
                ),
                {
                    "a": _actors.campaign_actor(campaign_id),
                    "ac": DEV_MODE_AUDIT_ACTION,
                    "r": json.dumps(ref, ensure_ascii=False, default=str),
                },
            ).scalar_one()
        )


def _stamp_serve(rec, *, res: RunResult, endpoint: str) -> None:
    """Stamp the CONFIGURATION and the SERVE on one journaled decision record.

    ADDITIVE, and it runs before the record is appended anywhere: the record and the audit
    ref must agree, and a record journaled without the marker and applied with it would make
    the stream and the ledger disagree about which configuration produced it.

    * ``config_sha`` — moved when the serve is not the certified one, so the record cannot be
      read as the certified plane's;
    * ``endpoint`` — the alias this batch's calls went to (round-robin across the alive set);
    * ``serve_root`` — what that alias's ENGINE reported (``""`` on a hand-built config,
      which has no door);
    * ``endpoint_uncertified`` — beside the sha in the DECISION STREAM as well as in the one
      dev-mode audit row, so a reader holding ``decisions.jsonl`` alone can see the serve was
      uncertified without a database. The sha already says it, but only to someone who knows
      what the certified sha is.
    """
    extra = {**(rec.extra or {}), "config_sha": res.config_sha, "endpoint": endpoint}
    root = res.serve_roots.get(endpoint, "")
    if root:
        extra["serve_root"] = root
    if res.endpoint_uncertified:
        extra["endpoint_uncertified"] = True
    rec.extra = extra


#: The dark gate is a DB read. Today's loop takes it once per batch; under fan-out the predicate is
#: consulted before every submission AND before every record's apply, so it is cached for this long
#: (seconds) rather than opening a connection per consultation. "Between batches, not only at start"
#: (the pre-W1 ruling) is preserved in substance: the number of reads is recorded in the run log.
_DARK_TTL_S = 5.0

#: Batches whose packs are materialised together before a fan-out window, in units of ``k``. The
#: calling thread loads packs (``db_on_workers=False``), so the run cannot hold every pack of a
#: 29,000-item campaign at once on a 20 GiB host. The cost is an occupancy dip at each boundary,
#: bounded by one window's tail and RECORDED.
_SUPER_BATCH_WINDOWS = 8


def _run_batches(  # noqa: PLR0912, PLR0915 - one linear pipeline; splitting it hides the order
    engine,
    *,
    res: RunResult,
    campaign_id: str,
    manifest: list[ManifestRow],
    cfg: CampaignConfig,
    log_path: Path,
    llm,
    apply: bool,
    model: str | None,
    packs_by_id: dict[str, _packs.Pack] | None,
    log,
    alive: list[str],
    seams: dict[str, Any],
    merge_budget: int | None,
    width: int = 1,
    on_tick=None,
    pair_scripts: dict[str, str] | None = None,
    pair_languages: dict[str, str] | None = None,
) -> RunResult:
    """The per-batch pipeline: pass 1 -> verifier -> hypernym -> (append + apply), per record.

    OI-390: the MODEL half of each batch is a UNIT submitted through
    :func:`km.common.bounded_run.bounded_run` at width ``width``; everything that touches the
    database stays on the CALLING thread, in SUBMISSION order, which is why ``db_on_workers`` is
    False and why ``decisions.jsonl`` is still the append-only resume cursor. A record enters that
    cursor only once it is fully handled, exactly as the pre-fan-out loop guaranteed.

    Three halts, all decided on the calling thread:

    * ``engine_error`` — a unit whose model work RAISED. ``bounded_run`` turns an exception into an
      error ROW and would otherwise keep refilling from the manifest until it was exhausted, so a
      dead serve would produce a run of error rows and release as ``complete``. One error halts:
      this preserves ``run_campaign``'s own contract that "an unsupervised campaign must still stop
      when the administrator darkens the plane or the serve dies".
    * ``dark`` — the gate went dark. Read with a TTL (:data:`_DARK_TTL_S`) rather than per
      consultation, and re-checked before EVERY record's apply, because ``bounded_run`` consults
      ``should_halt`` only at submission, refills before it drains, and never asks again after the
      last submission.
    * ``merge_budget`` — unchanged arithmetic, still STOPPING BEFORE THE APPEND.

    Rows that complete after a halt are DISCARDED rather than journaled, with their three journal
    fragments, and counted in ``res.dropped_after_halt``: their items stay ``todo`` and a resume
    re-scores them. Re-scoring costs model calls; journaling-without-applying costs decisions.

    ⚠ ``verifier`` is imported HERE, not at module level. ``verifier.py`` carries
    ``from km.claims.adjudication import campaign as _campaign`` at module scope (the
    byte-identical eval line, pinned by the port test), so a module-level import here
    would be a cycle. ``test_either_module_imports_first_without_a_cycle`` pins both entry
    orders.
    """
    import threading

    from km.claims.adjudication import verifier as _verifier
    from km.common.bounded_run import bounded_run

    dlog = DecisionLog(log_path)
    first_log = DecisionLog(_journal_path(log_path, "firstpass"))
    verifier_journal = _journal_path(log_path, "verifier")
    hypernym_journal = _journal_path(log_path, "hypernym")
    # OI-682 D1: raw replies of SHORT batches, report-only, LOCAL-ONLY (a reply can quote corpus
    # names). Created on the first capture only.
    capture_journal = short_reply_capture_path(log_path)

    pass2_prompt = read_prompt(cfg.prompt_file) if cfg.verifier else ""
    pass3_prompt = read_prompt(cfg.hypernym_prompt_file) if cfg.hypernym_prompt_file else ""
    # Present-but-empty beats absent FOR A CONFIGURED STAGE: "the stage ran and demoted
    # nothing" and "the stage examined nothing" are different facts, and an absent file
    # cannot tell them apart. A stage the configuration does not declare writes no
    # artifact at all — an unconfigured verifier's empty journal would read as a verifier
    # pass that found nothing, and `test_adjudication_slice_run` asserts exactly that
    # absence for a baseline arm.
    for jp, configured in ((verifier_journal, cfg.verifier), (hypernym_journal, pass3_prompt)):
        if configured:
            jp.parent.mkdir(parents=True, exist_ok=True)
            jp.touch(exist_ok=True)

    todo = [r.item_id for r in manifest if r.item_id not in dlog.decided_ids()]
    decided_items = len(manifest) - len(todo)
    log(f"campaign {campaign_id}: {len(todo)} of {len(manifest)} manifest items still to score")

    batches = [todo[i : i + cfg.batch_size] for i in range(0, len(todo), cfg.batch_size)]
    k = max(1, int(width))
    res.width = k
    log(
        f"campaign {campaign_id}: fan-out k={k} over {len(alive)} engine(s) "
        f"({', '.join(alive)}); {len(batches)} batch(es) of {cfg.batch_size}; "
        f"decided_items={decided_items}"
    )

    # TWO flags, and the difference is load-bearing (work review MINOR-2):
    #   "stop"  — stop SUBMITTING. Raised by a worker the moment its own model work fails, so the
    #             next refill sees it rather than waiting for the failing unit's row to reach
    #             `log_append` behind every slower unit submitted before it.
    #   "flag"  — the JOURNALING cut. Raised only on the calling thread, in submission order, when
    #             the failing row (or a dark/budget halt) is actually reached. Units that were
    #             submitted BEFORE the failure and succeeded are fully handled and must still be
    #             journaled — stopping submission must not discard completed work.
    halt: dict[str, bool] = {"flag": False, "stop": False}
    submit_lock = threading.Lock()
    dark_cache: dict[str, float | bool] = {"at": -1e9, "value": False}
    dark_reads = {"n": 0}
    #: The packs the CURRENT window was given, materialised on the calling thread.
    packs_now: dict[str, _packs.Pack] = {}
    #: unit id -> its item ids. ``bounded_run``'s error row carries ``unit_id`` and the exception
    #: and nothing else, so this is how a failed unit names the items it left unjournaled.
    ids_by_uid: dict[str, list[str]] = {}

    def _dark_now(*, fresh: bool = False) -> bool:
        """The gate, read from the database. ``fresh`` skips the cache.

        The cache exists for ``should_halt``, which ``bounded_run`` consults before EVERY
        submission — a connection per consultation would be a new cost the pre-fan-out loop
        never paid. It must NOT be used before an apply: ``writeback.apply_decision`` carries
        its own dark guard and RAISES, and a stale "lit" would let a record be journaled and
        then blow up on the write — journaled-but-unapplied, the exact stranding the
        interleave exists to prevent. So every apply re-reads, as the pre-fan-out loop did
        (it read once per batch; this reads once per record, which is a small indexed read
        beside the per-batch ``unjudged_applied_merges`` seq scan it sits next to).
        """
        if not apply:
            return False
        now = time.monotonic()
        if fresh or now - float(dark_cache["at"]) >= _DARK_TTL_S:
            with engine.connect() as conn:
                dark_cache["value"] = _is_dark(conn)
            dark_cache["at"] = now
            dark_reads["n"] += 1
        return bool(dark_cache["value"])

    def _raise_halt(reason: str, sentence: str) -> None:
        # Guarded on the REASON, not on the flag: a worker may already have raised "stop", and the
        # run would then have no recorded cause at all.
        if res.halted_reason:
            return
        halt["flag"] = True
        halt["stop"] = True
        res.halted_reason = reason
        res.halted = sentence
        log(f"  !! {sentence}")

    def should_halt() -> bool:
        if halt["stop"] or halt["flag"]:
            return True
        if apply and _dark_now():
            _raise_halt(
                "dark",
                "gate went DARK mid-campaign — the run stopped before this batch; "
                "nothing was scored into the decision stream, so a re-lit resume "
                "picks up exactly here",
            )
            return True
        return False

    def unit_id(unit: tuple[int, list[str]]) -> str:
        return f"{campaign_id}:b{unit[0]}"

    def score_unit(unit: tuple[int, list[str]]) -> dict[str, Any]:
        """WORKER THREAD. Model I/O only — no database, no file writes (``db_on_workers=False``).

        ⚠ A failure raises the halt flag HERE, before it propagates. ``bounded_run`` emits rows in
        SUBMISSION order, and the flag would otherwise rise only when the failing unit's row reaches
        ``log_append`` — behind every slower unit submitted before it. Measured (work review
        MINOR-2): with one unit delayed 1.5 s ahead of the failure, **32 of 40 units were sent to
        the plane** before the run stopped. Nothing was journaled or applied, so correctness held,
        but on a HUNG serve (one request at the 1900 s read timeout, later ones failing fast) a
        standing run would burn its whole manifest against a dead engine before noticing. Setting
        the flag in the worker means the very next refill sees it.
        """
        bi, ids = unit
        with submit_lock:
            if halt["stop"] or halt["flag"]:
                # The racing window between bounded_run's pre-submission check and a halt raised
                # after it. Recorded, not prevented: the result is dropped.
                res.submitted_after_halt += 1
        batch = [packs_now[i] for i in ids if i in packs_now]
        short = len(ids) - len(batch)
        if not batch:
            return {"bi": bi, "ids": ids, "empty": True, "short": short}

        endpoint = alive[(bi - 1) % len(alive)]  # round-robin: one GPU each, per-GPU caps
        called = model or endpoint  # the alias this batch's calls actually went to
        by_id = {p.item_id: p for p in batch}

        try:
            return _score_unit_body(bi, ids, batch, by_id, called, short)
        except BaseException:
            with submit_lock:
                # STOP SUBMITTING now; the journaling cut stays with log_append, in submission
                # order, so units that already succeeded are still journaled.
                halt["stop"] = True
            raise

    def _score_unit_body(bi, ids, batch, by_id, called, short) -> dict[str, Any]:
        # ---- pass 1 ------------------------------------------------------------
        captures: list[dict] = []
        records = score_batch(
            llm,
            batch,
            cfg=cfg,
            model=called,
            batch_index=bi,
            log=log,
            raw_capture=captures,
            **seams,
        )
        # Stamped HERE, as the pre-fan-out pipeline stamped before `first_log.append`: the
        # `-firstpass` snapshot is serialised in `log_append` BEFORE the final records are
        # stamped, so a record that reached the file unstamped would lose the configuration,
        # the alias and the root it was produced under (OI-424). Re-stamping the survivors in
        # `log_append` is idempotent.
        for rec in records:
            rec.campaign_id = campaign_id
            _stamp_serve(rec, res=res, endpoint=called)
        firstpass = {rec.item_id: rec for rec in records}

        reasks: dict[str, list[dict]] = {"verifier": [], "hypernym": []}

        # ---- pass 2: the F4 swap verifier --------------------------------------
        if cfg.verifier:
            vres = _verifier.verify_confident_merges(
                llm,
                records,
                by_id,
                cfg,
                system_prompt=pass2_prompt,
                merge_threshold=cfg.merge_threshold,
                reject_threshold=cfg.reject_threshold,
                model=called,
                log=log,
                prompt_id=prompt_id(cfg.prompt_file),  # OI-1181: the file read into pass2_prompt
            )
            records = vres.rewritten_records
            reasks["verifier"] = list(vres.reask_journal)

        # ---- pass 3: the F7 hypernym stage, containment-gated -------------------
        if pass3_prompt:
            hres = _verifier.verify_confident_merges(
                llm,
                records,
                by_id,
                cfg,
                system_prompt=pass3_prompt,
                merge_threshold=cfg.merge_threshold,
                reject_threshold=cfg.reject_threshold,
                model=called,
                log=log,
                prompt_id=prompt_id(cfg.hypernym_prompt_file),
                gate=lambda pack: pack.names_contained,
                override_label=_verifier.HYPERNYM_OVERRIDE_LABEL,
                marker_key=_verifier.HYPERNYM_MARKER,
            )
            records = hres.rewritten_records
            reasks["hypernym"] = list(hres.reask_journal)

        return {
            "bi": bi,
            "ids": ids,
            "records": records,
            "firstpass": firstpass,
            "reasks": reasks,
            "by_id": by_id,
            "called": called,
            "short": short,
            "captures": captures,
        }

    def log_append(row: dict[str, Any]) -> None:
        """CALLING THREAD, submission order, once per unit. Every DB act lives here."""
        if row.get("captures"):
            # FIRST, before any halt/drop branch: a capture is a diagnostic of a reply the plane
            # already received, and a dropped unit's reply is exactly as informative (OI-682 D1).
            append_short_reply_captures(capture_journal, row["captures"], campaign_id=campaign_id)
        if row.get("error"):
            res.errors += 1
            cls = str((row.get("error") or {}).get("class") or "Error")
            detail = str((row.get("error") or {}).get("detail") or "")
            res.error_classes[cls] = res.error_classes.get(cls, 0) + 1
            # NOTE-2: name the UNIT and its items. They stay `todo` and are recoverable either
            # way, but "which batch died" should not need a cross-reference to bounded_run's WARN.
            uid = str(row.get("unit_id") or "")
            unjournaled = list(row.get("ids") or ids_by_uid.get(uid) or [])
            res.unjournaled_ids.extend(unjournaled)
            _raise_halt(
                "engine_error",
                f"a batch FAILED on the model plane ({cls}: {detail}) — unit {uid!r}, "
                f"{len(unjournaled)} item(s) left UNJOURNALED "
                f"({', '.join(unjournaled[:4])}{'…' if len(unjournaled) > 4 else ''}); the run "
                "stopped and journaled nothing for it. An unsupervised campaign must stop when "
                "the serve dies rather than fill the manifest with error rows. Resume re-scores "
                "exactly the unjournaled items.",
            )
            return
        if halt["flag"]:
            res.dropped_after_halt += 1
            return
        if row.get("short"):
            # Loud: these ids never enter decided_ids, so they would be "still to
            # score" forever and surface only as ⚠ unmatched in the scorecard.
            log(
                f"  !! OFFLINE SHORT BATCH: {row['short']} manifest item(s) "
                "have no snapshot pack and will NEVER be scored"
            )
        if row.get("empty"):
            return

        # The budget quantity is read ONCE per batch and tracked locally from there:
        # ``km.audit_log`` has no index on ``action`` for the QA verdict action, so a
        # per-record re-count is a seq scan of a 263 MB table per record. Only a MERGED
        # outcome can move the number, so incrementing on exactly that is equivalent.
        owed = 0
        if apply and merge_budget is not None:
            with engine.connect() as conn:
                # W8-5 lane Z: a LIFTED campaign's budget counts its OWN merges only.
                owed = unjudged_applied_merges(
                    conn,
                    actor=_actors.campaign_actor(campaign_id) if cfg.fence_lifted else None,
                )

        # The three journal fragments, for the WHOLE unit, before the apply loop — exactly
        # where the pre-fan-out pipeline wrote them. A unit that is handled at all records
        # everything the model emitted for it, which is the property
        # `test_the_budget_stops_the_run_inside_the_batch_not_at_its_boundary` pins: on a
        # mid-unit budget halt all N items stay in `-firstpass` even though fewer reached the
        # cursor, "so the re-score on resume is visible rather than silent". A unit DROPPED
        # after a halt writes nothing at all — it was never handled, and its items are
        # re-scored intact rather than duplicated (the round-1 MINOR-3 concern).
        for fp in row["firstpass"].values():
            first_log.append(fp)
        if row["reasks"]["verifier"]:
            _append_journal(verifier_journal, row["reasks"]["verifier"])
        if row["reasks"]["hypernym"]:
            _append_journal(hypernym_journal, row["reasks"]["hypernym"])

        for rec in row["records"]:
            rec.campaign_id = campaign_id
            # ⚠ OI-424's FIX, and it is BEFORE the `if not apply` branch on purpose: until
            # now `config_sha` was stamped only inside the apply arm, so two score-only runs
            # on two different serves were indistinguishable by their own records.
            _stamp_serve(rec, res=res, endpoint=row["called"])

            # The halt is re-evaluated HERE, per record — not only at submission. bounded_run
            # refills before it drains and stops asking once the manifest is exhausted, so a
            # gate that darkens during the final drain would otherwise apply every in-flight
            # batch, where the pre-fan-out loop read the gate before EVERY batch.
            if apply and _dark_now(fresh=True):
                _raise_halt(
                    "dark",
                    "gate went DARK mid-campaign — the run stopped before this record; "
                    "nothing further was scored into the decision stream, so a re-lit "
                    "resume picks up exactly here",
                )
                return
            if apply and merge_budget is not None and owed >= merge_budget:
                # STOP BEFORE THE APPEND. The remaining records of this batch are neither
                # journaled nor applied, so the next run re-scores them — the correct
                # trade: re-scoring costs model calls, stranding costs decisions.
                _raise_halt(
                    "merge_budget",
                    f"merge budget reached ({owed} unjudged applied merges >= "
                    f"{merge_budget}) — a QA sitting is owed before applies resume; the "
                    "rest of this batch and every later item stay open for the normal "
                    "resume",
                )
                return

            if not apply:
                dlog.append(rec)
                res.scored += 1
                continue
            dlog.append(rec)
            res.scored += 1
            out = _wb.apply_decision(
                engine,
                rec,
                campaign_id=campaign_id,
                max_loser_claims=cfg.max_loser_claims,
                model=model or row["called"],
                config_sha=res.config_sha,
                # W2 §3.1: the pack the pair was SCORED from. A record can be rewritten by
                # pass 2 or pass 3, but its item_id never is, so this still resolves the
                # evidence the owner must see. ``.get`` because ``load_packs`` silently
                # skips items whose row vanished — pack=None is the documented degraded
                # case, not an error.
                pack=row["by_id"].get(rec.item_id),
                # W8-5 lane Z (R-104-5): the script the run-time screen resolved.
                pair_script=(pair_scripts or {}).get(rec.item_id, ""),
                # R-143-104: the language code the run-time screen admitted.
                pair_language=(pair_languages or {}).get(rec.item_id, ""),
            )
            res.outcomes[out.outcome] = res.outcomes.get(out.outcome, 0) + 1
            if out.applied:
                res.applied += 1
            if out.outcome == _wb.MERGED:
                res.merges_applied += 1
                owed += 1

    stride = max(1, _SUPER_BATCH_WINDOWS * k)
    windows = 0
    for start in range(0, len(batches), stride):
        if halt["flag"]:
            break
        chunk = batches[start : start + stride]
        packs_now.clear()
        if packs_by_id is not None:
            packs_now.update(packs_by_id)
        else:
            needed = [item for ids in chunk for item in ids]
            with engine.connect() as conn:
                packs_now.update({p.item_id: p for p in load_packs(conn, needed)})
        units = [(start + offset + 1, ids) for offset, ids in enumerate(chunk)]
        ids_by_uid.update({unit_id(u): list(u[1]) for u in units})
        stats = bounded_run(
            units,
            score_unit,
            k=k,
            log_append=log_append,
            # The resume cursor is applied at ``todo`` above and is keyed on ITEM ids, while a
            # unit is a BATCH: handing it to bounded_run could never match and would render a
            # count of decided ITEMS beside submitted/done in BATCHES.
            decided_ids=set,
            should_halt=should_halt,
            on_tick=on_tick,
            db_on_workers=False,
            unit_id=unit_id,
        )
        windows += 1
        res.max_in_flight = max(res.max_in_flight, stats.max_in_flight_at_submit)

    log(
        f"campaign {campaign_id}: fan-out done — k={k} max_in_flight={res.max_in_flight} "
        f"scored={res.scored} errors={res.errors} dropped_after_halt={res.dropped_after_halt} "
        f"submitted_after_halt={res.submitted_after_halt} windows={windows} "
        f"dark_reads={dark_reads['n']} decided_items={decided_items}"
        + (f" halted={res.halted_reason}" if res.halted_reason else "")
    )
    return res


def short_reply_capture_path(log_path: Path) -> Path:
    """``<dir>/decisions.jsonl`` -> ``<dir>/local-only/decisions-short-replies.jsonl`` (OI-682 D1).

    Under ``local-only/`` by name: a raw model reply can quote corpus names, and every
    ``local-only`` directory under ``eval/reports`` is gitignored — a capture copied into a run
    root keeps that property by its path.
    """
    p = Path(log_path)
    return p.parent / "local-only" / f"{p.stem}-short-replies{p.suffix}"


#: OI-903's guard, now shared with every append-only log of the plane (OI-1006, :mod:`km.common.jsonl`).
_ends_mid_row = ends_mid_row


def append_short_reply_captures(path: Path, rows, *, campaign_id: str = "") -> int:
    """Append ``score_batch(raw_capture=…)`` rows, one JSON object per line. Returns the count.

    Report-only (OI-682 D1): the first capture after this lands names the exact malformed shape
    that HAN682 could only class. Each row is stamped with the UTC time of the write and the
    campaign id, so it can be joined to the gateway ledger (which carries the call id) by time,
    engine and completion size.
    """
    rows = list(rows or ())
    if not rows:
        return 0
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    torn = _ends_mid_row(path)
    with path.open("a", encoding="utf-8") as fh:
        if torn:
            # OI-903: end the torn row first, so it stays ONE malformed line and never swallows
            # the whole row appended after it.
            fh.write("\n")
        for row in rows:
            out = {**dict(row), "captured_utc": ts}
            if campaign_id:
                out["campaign_id"] = campaign_id
            fh.write(json.dumps(out, ensure_ascii=False, sort_keys=True, default=str) + "\n")
    return len(rows)


@dataclass(frozen=True)
class ShortReplyCaptureRead:
    """What :func:`read_short_reply_captures` read. ``malformed`` = (1-based physical line, bytes of the malformed
    part); ``salvaged`` = (line, whole rows recovered from behind a torn row on that same line)."""

    rows: list[dict]
    malformed: list[tuple[int, int]]
    salvaged: list[tuple[int, int]]


def _whole_rows_from(line: str, start: int, *, stamp: str = "") -> list[dict] | None:
    """The JSON objects that fill ``line[start:]`` exactly (whitespace between them allowed), or None. With
    ``stamp``, every object must carry that key (a writer-stamped row, not an object nested inside a torn one)."""
    dec = json.JSONDecoder()
    out: list[dict] = []
    pos, end = start, len(line)
    while pos < end:
        try:
            obj, nxt = dec.raw_decode(line, pos)
        except ValueError:
            return None
        if not isinstance(obj, dict) or (stamp and stamp not in obj):
            return None
        out.append(obj)
        pos = nxt
        while pos < end and line[pos] in " \t\r":
            pos += 1
    return out or None


def read_short_reply_captures(path: Path) -> ShortReplyCaptureRead:
    """Read a short-reply capture file for a replay, never stopping on a malformed row (OI-903).

    A row cut by a torn append (ENOSPC, a kill) shared its physical line with the next whole row until the writer
    ended a torn tail with LF (:func:`append_short_reply_captures`); standing-2026-W45's line 11 has that shape. For a
    line that does not parse as whole objects, the reader takes the EARLIEST ``{`` from which the rest of the line is
    whole WRITER rows only (each carries the writer's ``captured_utc`` stamp, so an object nested inside the torn row
    is never taken for a row), keeps those rows (``salvaged``) and counts the part before it as ONE malformed row.
    Whole rows run together with nothing torn are all kept (``salvaged`` counts the extra ones; nothing malformed). A
    line with nothing whole behind it is one malformed row. Lines split on "\\n" only (D-IMPL-351); bytes that are not
    UTF-8 (a character cut in two) are kept, not raised on. A missing file reads empty. Two torn rows on ONE line count
    as one malformed row (an undercount by one; standing-2026-W44..W46 have no such line).
    """
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return ShortReplyCaptureRead([], [], [])
    rows: list[dict] = []
    malformed: list[tuple[int, int]] = []
    salvaged: list[tuple[int, int]] = []
    for n, line in enumerate(jsonl_lines(raw.decode("utf-8", errors="surrogateescape")), start=1):
        if not line.strip():
            continue
        whole = _whole_rows_from(line, 0)
        if whole is not None:
            rows.extend(whole)
            if len(whole) > 1:
                salvaged.append((n, len(whole) - 1))
            continue
        cut, behind = len(line), []
        i = line.find("{", 1)
        while i != -1:
            got = _whole_rows_from(line, i, stamp="captured_utc")
            if got is not None:
                cut, behind = i, got
                break
            i = line.find("{", i + 1)
        malformed.append((n, len(line[:cut].encode("utf-8", errors="surrogateescape"))))
        if behind:
            rows.extend(behind)
            salvaged.append((n, len(behind)))
    return ShortReplyCaptureRead(rows, malformed, salvaged)


def _append_journal(path: Path, rows) -> None:
    """Append re-ask journal rows, one JSON object per line.

    ``verifier.write_journal``'s shape with append rather than truncate — a run has many
    batches and one journal.
    """
    if not rows:
        return
    # OI-1006: the OI-903 torn-tail guard (a torn last row stays one malformed line, never merged with the next).
    append_jsonl_lines(
        path, [json.dumps(dict(row), ensure_ascii=False, sort_keys=True) for row in rows]
    )


def _is_dark(conn) -> bool:
    from km.review import qa_gate

    return qa_gate.is_dark(conn, _wb.GATE_SCOPE)


def standing_campaign_id(when=None) -> str:
    """``standing-<ISOyear>-W<ww>`` — one spelling everywhere (AD-E)."""
    return _actors.standing_campaign_id(when)


def timed_probe(llm, packs_: list[_packs.Pack], *, cfg: CampaignConfig, model: str) -> dict:
    """AD-B: a small timed pass that re-derives per-batch latency BEFORE an off-peak window
    is booked with the owner. Scores only; writes nothing."""
    t0 = time.monotonic()
    n = 0
    for i in range(0, len(packs_), cfg.batch_size):
        batch = packs_[i : i + cfg.batch_size]
        score_batch(llm, batch, cfg=cfg, model=model, batch_index=i // cfg.batch_size + 1)
        n += len(batch)
    elapsed = time.monotonic() - t0
    return {
        "items": n,
        "seconds": round(elapsed, 1),
        "seconds_per_item": round(elapsed / n, 3) if n else None,
        "replicates": cfg.replicates,
    }
