"""Canary harness — SCORED, never APPLIED (Package 4 §7, MJ-1).

Labelled pairs run through the SAME pack → feature → verdict pipeline as real items, with
the campaign's exact config and replicate count, and are scored against a known answer.
Two failures write the gate DARK and stop the campaign applying:

1. a confident MERGE on a labelled-DISTINCT pair — the false-merge class invariant 4 tunes
   to ≈ 0;
2. ANY cross-replicate verdict flip on a canary. A flip FAILS; it never averages out. The
   whole reason the replicate design exists is that GDN/FP8 noise (4.7%/run) is larger
   than the margin being certified, so a plane that flips on a KNOWN pair is not measuring
   anything on unknown ones.

R-143-101: the door (``km adjudicate canary``) excuses the NAMED (pair, outcome) exceptions of
:data:`CERTIFIED_CANARY_BASELINE`, only on the plane they were read on (pack sha, root, flip
rule). Every other false merge or flip still halts.
:attr:`CanaryResult.halt` stays raw (baseline-blind); the door gates on ``gate_halt``.

**This module has NO import of ``writeback``, structurally, and a test pins that.** The
canary population is deliberately out-of-band: labelled pairs are never planted in the
production queue, so no code path exists by which a canary could be applied.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from km.claims.adjudication import packs as _packs
from km.claims.adjudication import verdict as V
from km.claims.adjudication.features import pair_features
from km.common.deadline import client_ceiling_s
from km.common.jsonl import jsonl_lines

#: The two labels a canary carries. ``same`` = merging is correct; ``distinct`` = merging
#: is a FALSE MERGE.
LABEL_SAME = "same"
LABEL_DISTINCT = "distinct"

GATE_SCOPE = "entity_merge_plane"


@dataclass
class Canary:
    """One labelled pair, carried in the §3.4 content-keyed export format."""

    canary_id: str
    label: str
    left: dict
    right: dict
    source: str = ""
    tags: tuple[str, ...] = ()

    def as_pack(self) -> _packs.Pack:
        """Render into the SAME pack shape a live item produces — no live rows involved."""
        return _packs.Pack(
            item_id=self.canary_id,
            left=_side(self.left),
            right=_side(self.right),
            stratum=f"canary:{self.source}",
            extra={"canary": True, "label": self.label},
        )


#: OI-737: the identity a canary side carries — a CONTENT key over the whole snapshot, never the snapshot's own
#: ``entity_id`` (non-durable, and identical on both sides of 24 planted twins) nor ``side_from_snapshot``'s
#: canonical_name fallback (two same-named homonyms collapsed to ONE id and were tier-0 blocked as self-pairs, so 58
#: of the 218 committed canaries never reached the model). Two byte-identical snapshots still share a key and stay
#: blocked (a genuine self-pair). ``entity_id`` feeds only the tier-0 ``self_pair`` feature and the human markdown —
#: never the model payload.
CANARY_SIDE_KEY_PREFIX = "canary-content:"


def canary_side_key(d: dict) -> str:
    """The OI-737 content key of one canary side snapshot (sha256 of its canonical JSON, first 16 hex)."""
    blob = json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return CANARY_SIDE_KEY_PREFIX + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


#: The two halt outcomes a baseline exception may name (R-143-101).
OUTCOME_FALSE_MERGE = "false_merge"
OUTCOME_FLIP = "flip"


@dataclass(frozen=True)
class CanaryBaseline:
    """The certified canary baseline: what a darkening canary may read and still not halt.

    Each exception is keyed to (PAIR, OUTCOME) on ONE PLANE, never a count:

    * :attr:`accepted` holds ``(canary_id, outcome)`` pairs, outcome ``false_merge`` or ``flip``.
      A pair is excused only in the outcomes listed for it. ANY other pair, or a listed pair in
      an unlisted outcome, still halts.
    * The plane is the canary pack's content sha, the engine-reported weights root, the
      canary flip rule and the SCORING configuration sha (:attr:`config_sha`) the reading was
      taken under. :func:`baseline_for` returns the baseline only when all four match;
      otherwise the raw zero rule applies. With the sha in the key the exceptions EXPIRE by
      themselves when a fix moves ``CERTIFIED_CONFIG_SHA`` (Fable review of s143-recert, m1).

    It is NOT a scoring input: it never enters :meth:`CampaignConfig.scoring_config`, so it
    cannot move ``certified.CERTIFIED_CONFIG_SHA`` (like ``canary_flip_rule``, it gates the
    plane; it is not a verdict the plane writes).
    """

    canaries_sha256: str
    root: str
    flip_rule: str
    #: ``CampaignConfig.scoring_sha()`` of the plane the reading was taken on — the certified
    #: sha (pinned equal to ``certified.CERTIFIED_CONFIG_SHA`` by test).
    config_sha: str
    scored: int
    accepted: frozenset[tuple[str, str]]
    #: The labelled-DISTINCT pass-1 merges the later passes demote at the baseline — the
    #: ``--warn-demoted-distinct`` WARN (never a halt) fires on any OTHER id or on more of them.
    demoted_distinct: frozenset[str]
    #: Recorded for comparison; no halt or warn reads them (none existed before R-143-101).
    demoted_same: frozenset[str]
    missed_merges_count: int
    record: str

    @property
    def accepted_false_merges(self) -> frozenset[str]:
        return frozenset(i for i, o in self.accepted if o == OUTCOME_FALSE_MERGE)

    @property
    def accepted_flips(self) -> frozenset[str]:
        return frozenset(i for i, o in self.accepted if o == OUTCOME_FLIP)


#: THE CERTIFIED CANARY BASELINE — owner ruling R-143-101 (2026-11-28, "Re-certify on today's
#: result"), re-taken on the FULL 218-pair canary (OI-737 scores every pair; the S47/S136
#: baselines were read on 160). Three identical readings 2026-11-28 (the halted relight canary
#: and two back-to-back ``--no-darken`` re-measures, D-774..D-776) on vLLM 0.34.1rc1.dev319,
#: root ``Qwen/Qwen3.6-35B-A3B-FP8``, flip rule ``rescore_mixed``, passes verifier + hypernym.
#:
#: * ``syn-res-0048`` (labelled DISTINCT, a look-alike-name pair, one of OI-737's 13 newly
#:   scored homonyms) read as a confident FALSE MERGE 3/3, via the singleton retry after its
#:   batch failed to parse. It WOULD read as a replicate FLIP if its batch parsed in both
#:   replicates: inferred from the unparsed replies (merge 0.90 vs abstain 0.5, 3 of 3
#:   captures; CANARY-HALT-DIAG Q2(b)), never observed. On today's serve the short-batch
#:   pattern was identical 3/3. Both outcomes are the same certified weakness, so both are
#:   excused; the owner was told the stage merges this pair wrongly. The rule-1c sitting stays
#:   the guard on real false merges.
#: * ``oi149-20bbec90`` (labelled SAME) read as a replicate FLIP 3/3 — reproducible on this
#:   serve, cause undetermined. A SAME pair can never be a false merge, so only the flip is
#:   named.
#:
#: Changing this constant is a FULL-tier code change with its own owner ruling, like
#: ``CERTIFIED_CONFIG_SHA``.
CERTIFIED_CANARY_BASELINE = CanaryBaseline(
    canaries_sha256="7f71b150269915ac4a0354e8b2eb06288d75f4bc81ed0e177162c4b131269f6f",
    root="Qwen/Qwen3.6-35B-A3B-FP8",
    flip_rule="rescore_mixed",
    config_sha="99732e68ddefd9ea97dd33ad8a8d7eb0b013acfccfdce866a9b6496d3ba597fe",
    scored=218,
    accepted=frozenset(
        {
            ("syn-res-0048", OUTCOME_FALSE_MERGE),
            ("syn-res-0048", OUTCOME_FLIP),
            ("oi149-20bbec90", OUTCOME_FLIP),
        }
    ),
    demoted_distinct=frozenset({"syn-res-0051", "oi149-e1ddc79c"}),
    demoted_same=frozenset(
        {
            "syn-res-0001",
            "syn-res-0019",
            "syn-res-0021",
            "syn-res-0022",
            "syn-res-0074",
            "syn-res-0075",
            "syn-res-0076",
            "syn-res-0116",
            "syn-res-0130",
        }
    ),
    missed_merges_count=8,
    record=(
        "R-143-101 · D-774..D-776 · eval/reports/session-143/recert/CANARY-BASELINE-R-143-101.json"
    ),
)


def baseline_for(
    path: Path, *, roots: Iterable[str], flip_rule: str, config_sha: str
) -> CanaryBaseline | None:
    """The certified baseline when the plane IS the one it was taken on, else ``None``.

    All four must match: ``path``'s content sha, EVERY engine-reported root in ``roots`` (an
    empty reading matches nothing), ``flip_rule`` and ``config_sha`` (the live
    ``CampaignConfig.scoring_sha()``: a moved threshold, prompt, floor or verifier — or
    ``batch_parse_salvage`` — is another plane). ``None`` means the raw zero rule: no false
    merge and no flip is excused.
    """
    b = CERTIFIED_CANARY_BASELINE
    read = list(roots)
    if not read or any(r != b.root for r in read) or flip_rule != b.flip_rule:
        return None
    if config_sha != b.config_sha:
        return None
    sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return b if sha == b.canaries_sha256 else None


def _side(d: dict) -> _packs.PackSide:
    side = _packs.side_from_snapshot(d)
    return dataclasses.replace(
        side, facts=dataclasses.replace(side.facts, entity_id=canary_side_key(d))
    )


def load_canaries(path: Path) -> list[Canary]:
    """Read ``canaries.jsonl`` (content-keyed, reset-survivable — §7 bullet 1)."""
    out: list[Canary] = []
    for line in jsonl_lines(Path(path).read_text(encoding="utf-8")):
        if not line.strip():
            continue
        d = json.loads(line)
        label = str(d.get("label") or "").lower()
        if label not in (LABEL_SAME, LABEL_DISTINCT):
            raise ValueError(f"canary {d.get('canary_id')!r} has unusable label {label!r}")
        out.append(
            Canary(
                canary_id=str(d["canary_id"]),
                label=label,
                left=d["left"],
                right=d["right"],
                source=str(d.get("source") or ""),
                tags=tuple(d.get("tags") or ()),
            )
        )
    return out


@dataclass
class CanaryResult:
    scored: int = 0
    false_merges: list[str] = field(default_factory=list)
    flips: list[str] = field(default_factory=list)
    missed_merges: list[str] = field(default_factory=list)
    #: The FINAL records (after any configured passes) — what the verdict is taken on.
    records: list[V.DecisionRecord] = field(default_factory=list)
    #: Pass-1 records before the configured passes rewrote them (== ``records`` when no
    #: pass ran). Kept so a demotion is visible instead of silent (D-IMPL-206).
    firstpass_records: list[V.DecisionRecord] = field(default_factory=list)
    #: Labelled-SAME pairs pass 1 merged and a configured pass demoted — the stack's cost
    #: (the certification scorecard's ``canary_demoted_same``).
    demoted_same: list[str] = field(default_factory=list)
    #: Labelled-DISTINCT pairs pass 1 merged and a configured pass demoted — the stack's
    #: keep; on a pass-1-only canary every one of these is a halt (the OI-237 gap).
    demoted_distinct: list[str] = field(default_factory=list)
    #: Which configured passes actually ran (``"verifier"``, ``"hypernym"``).
    passes_run: list[str] = field(default_factory=list)
    #: Pairs whose SECOND-pass (swapped) replicates disagreed. The verifier treats such a
    #: pair as unconfirmed (demoted), and the rewritten record keeps pass 1's
    #: ``replicate_flip``, so these never reach ``flips`` — certification counted flips
    #: on pass 1 only (``_canary_metrics_from_records``), and so does the halt here; this
    #: field makes the second pass's instability VISIBLE without moving the bar.
    pass2_flips: list[str] = field(default_factory=list)
    #: THE SERVE the canaries were scored on, ``{alias: engine-reported weights root}``, set
    #: by the CLI from the serve-identity door (Fable review MINOR-1). A canary halt writes
    #: the gate DARK, and a DARK row that names only an alias does not say which weights
    #: earned it — an alias is not an identity (D-IMPL-288/289).
    serve_roots: dict[str, str] = field(default_factory=dict)
    #: How :attr:`serve_roots` was read (``km.common.serving.SERVING_READ_SOURCE``).
    serve_read_source: str = ""
    #: OI-736 D4: the flip rule this pass counted under (``campaign.CANARY_FLIP_RULES``).
    flip_rule: str = "any"
    #: Pass-1 flips on items whose replicates were scored at MIXED granularity (one replicate
    #: batch-parsed, another re-asked alone — the OI-173/OI-231 composition the RC rehearsal
    #: halted on). Reported under EVERY rule; whether they halt is :attr:`flip_rule`'s business.
    flips_mixed_granularity: list[str] = field(default_factory=list)
    #: ``rescore_mixed`` only: mixed items COUNTED as flips whose pass-1 replicates did NOT flip —
    #: the D4 re-ask disagreed with the OI-231 retry (a genuine singleton instability). These are
    #: halts today's ``any`` rule would not have raised (Fable r1 MINOR-2: B is not monotone
    #: against A), listed so the evidence attributes them.
    flips_rescore_born: list[str] = field(default_factory=list)
    #: ``rescore_mixed``: how many one-item re-asks D4 spent (one per batch-parsed replicate of
    #: a mixed item).
    rescored: int = 0
    #: R-143-101: the certified baseline the DOOR (``km adjudicate canary``) applies — set by the
    #: CLI from :func:`baseline_for`, never by :func:`score_canaries`, so the eval candidate loop
    #: (which reads :attr:`halt`) never inherits the allowance.
    baseline: CanaryBaseline | None = None

    @property
    def halt(self) -> bool:
        """The RAW halt: any false merge or flip (§7). Baseline-blind by design — the
        candidate loop disqualifies on it; the door gates on :attr:`gate_halt`."""
        return bool(self.false_merges or self.flips)

    @property
    def halting_false_merges(self) -> list[str]:
        """False merges the baseline does NOT name (all of them when no baseline applies)."""
        accepted = self.baseline.accepted_false_merges if self.baseline else frozenset()
        return [i for i in self.false_merges if i not in accepted]

    @property
    def halting_flips(self) -> list[str]:
        """Replicate flips the baseline does NOT name (all of them when no baseline applies)."""
        accepted = self.baseline.accepted_flips if self.baseline else frozenset()
        return [i for i in self.flips if i not in accepted]

    @property
    def gate_halt(self) -> bool:
        """The door's halt: a false merge or flip OUTSIDE the named baseline. Equals
        :attr:`halt` when no baseline applies."""
        return bool(self.halting_false_merges or self.halting_flips)

    def demoted_distinct_warning(self, warn_above: int | None = None) -> bool:
        """The ``--warn-demoted-distinct`` WARN (never a halt): more demoted labelled-DISTINCT
        merges than the baseline count, or — under a baseline — any id it does not name.
        ``warn_above`` overrides the count (default: the baseline's, else the pre-R-143-101 1)."""
        if warn_above is None:
            warn_above = len(self.baseline.demoted_distinct) if self.baseline else 1
        if len(self.demoted_distinct) > warn_above:
            return True
        return bool(self.baseline and set(self.demoted_distinct) - self.baseline.demoted_distinct)

    def evidence(self) -> dict:
        return {
            "scored": self.scored,
            "false_merges": self.false_merges[:20],
            "false_merge_count": len(self.false_merges),
            "replicate_flips": self.flips[:20],
            "flip_count": len(self.flips),
            "missed_merges": len(self.missed_merges),
            "passes_run": list(self.passes_run),
            "demoted_same_count": len(self.demoted_same),
            "demoted_same": self.demoted_same[:20],
            "demoted_distinct_count": len(self.demoted_distinct),
            "demoted_distinct": self.demoted_distinct[:20],
            "pass2_flip_count": len(self.pass2_flips),
            "pass2_flips": self.pass2_flips[:20],
            "serve_roots": dict(self.serve_roots),
            "serve_read_source": self.serve_read_source,
            # OI-736 D4. Under the default rule with no mixed flip the evidence is byte-identical
            # to the pre-D4 shape; the keys appear when the rule is not today's or when a mixed
            # flip exists (the RC rehearsal's halt would have NAMED its cause).
            **(
                {
                    "flip_rule": self.flip_rule,
                    "mixed_granularity_flip_count": len(self.flips_mixed_granularity),
                    "mixed_granularity_flips": self.flips_mixed_granularity[:20],
                    "rescored": self.rescored,
                    "rescore_born_flip_count": len(self.flips_rescore_born),
                    "rescore_born_flips": self.flips_rescore_born[:20],
                }
                if (self.flip_rule != "any" or self.flips_mixed_granularity)
                else {}
            ),
            # R-143-101: present only when the door applied the certified baseline, so a raw
            # (baseline-less) pass keeps the pre-R-143-101 shape. The accepted pairs stay LISTED
            # in false_merges / replicate_flips above; these keys say which of them halted.
            **(
                {
                    "raw_halt": self.halt,
                    "baseline_record": self.baseline.record,
                    "halting_false_merges": self.halting_false_merges[:20],
                    "halting_flips": self.halting_flips[:20],
                    "baseline_accepted_false_merges": sorted(self.baseline.accepted_false_merges),
                    "baseline_accepted_flips": sorted(self.baseline.accepted_flips),
                    "baseline_demoted_distinct": sorted(self.baseline.demoted_distinct),
                    "baseline_demoted_same_count": len(self.baseline.demoted_same),
                    "baseline_missed_merges": self.baseline.missed_merges_count,
                }
                if self.baseline is not None
                else {}
            ),
        }


def score_canaries(
    llm,
    canaries: list[Canary],
    *,
    cfg,
    model: str,
    log=print,
    decide_kwargs: dict | None = None,
    system_prompt: str | None = None,
    replicate_extra_fields: tuple[str, ...] = (),
    payload_variant: str | None = None,
    run_configured_passes: bool = False,
    raw_capture: list[dict] | None = None,
) -> CanaryResult:
    """Score every canary through the real pipeline with the campaign's exact config.

    ``decide_kwargs`` / ``system_prompt`` are the candidate-loop seams (D-IMPL-191),
    forwarded verbatim to :func:`campaign.score_batch`. They exist because a canary pass
    scored under the PRODUCTION configuration says nothing about a candidate: the canary
    set is the regression harness for exactly the prompt/floor changes those seams carry,
    and a harness that cannot be pointed at the change it is guarding is decoration.
    ``None``/``None`` — every production caller — is byte-identical to the pipeline
    without the seams. ``payload_variant`` (F2, session-42) is forwarded for the same
    reason and marks every canary record it produced (MF-5).

    ``run_configured_passes`` (session 47, D-IMPL-206 — the OI-237 residual): when True,
    each chunk's pass-1 records are rewritten by the configuration's F4 swap verifier
    (pass 2, ``cfg.verifier`` + ``cfg.prompt_file``) and the containment-gated hypernym
    question (pass 3, ``cfg.hypernym_prompt_file``) — the SAME calls, prompts and gate
    ``campaign._run_batches`` makes on the production ``--apply`` path — and the verdict
    is taken on the FINAL record. ``km adjudicate canary`` sets it, so its halt is a
    verdict on the plane production runs. It is OPT-IN because the candidate loop
    (``eval/tools/adjudication_candidate_loop.py``) runs those passes ITSELF after this
    function and journals the pre-rewrite stream; the default is byte-identical to the
    pass-1-only behaviour. Relight canary halt 2026-08-23: ``oi149-e1ddc79c`` merged at
    pass 1 and was demoted by the verifier in the certified stream, yet the pass-1-only
    canary halted on it — by construction, on every run.

    OI-736 D4 (lane SBFIX): ``cfg.canary_flip_rule`` decides which pass-1 flips HALT —
    ``any`` (today's, the shipped default), ``exclude_mixed`` or ``rescore_mixed`` (see
    ``campaign.CANARY_FLIP_RULES``). A flip on a mixed-granularity item is listed in
    ``flips_mixed_granularity`` under every rule. ``raw_capture`` (D1) is forwarded to
    ``score_batch``; the caller writes it.
    """
    from km.claims.adjudication.campaign import (
        CANARY_FLIP_ANY,
        CANARY_FLIP_EXCLUDE_MIXED,
        CANARY_FLIP_RESCORE_MIXED,
        read_prompt,
        score_batch,
    )

    rule = str(getattr(cfg, "canary_flip_rule", CANARY_FLIP_ANY) or CANARY_FLIP_ANY)
    res = CanaryResult(flip_rule=rule)
    batch_size = max(1, int(getattr(cfg, "batch_size", 8)))
    verifier_on = bool(run_configured_passes and getattr(cfg, "verifier", False))
    pass2_prompt = read_prompt(cfg.prompt_file) if verifier_on else ""
    hypernym_file = str(getattr(cfg, "hypernym_prompt_file", "") or "") if verifier_on else ""
    pass3_prompt = read_prompt(hypernym_file) if hypernym_file else ""
    if verifier_on:
        res.passes_run.append("verifier")
    if pass3_prompt:
        res.passes_run.append("hypernym")
    for i in range(0, len(canaries), batch_size):
        chunk = canaries[i : i + batch_size]
        by_id = {c.canary_id: c for c in chunk}
        records = score_batch(
            llm,
            [c.as_pack() for c in chunk],
            cfg=cfg,
            model=model,
            batch_index=i // batch_size + 1,
            log=log,
            decide_kwargs=decide_kwargs,
            system_prompt=system_prompt,
            replicate_extra_fields=replicate_extra_fields,
            payload_variant=payload_variant,
            raw_capture=raw_capture,
        )
        firstpass = list(records)
        # D4 ``rescore_mixed``: the singleton-vs-singleton flip of every mixed item, computed
        # from the pass-1 records BEFORE the configured passes (they never touch replicates).
        rescored_flip: dict[str, bool] = {}
        if rule == CANARY_FLIP_RESCORE_MIXED:
            packs_by_id = {c.canary_id: c.as_pack() for c in chunk}
            for rec in firstpass:
                if not _is_mixed(rec):
                    continue
                flipped, calls = _rescore_flip(
                    llm,
                    rec,
                    packs_by_id[rec.item_id],
                    model=model,
                    system_prompt=system_prompt,
                    payload_variant=payload_variant,
                    replicate_extra_fields=replicate_extra_fields,
                )
                rescored_flip[rec.item_id] = flipped
                res.rescored += calls
        if verifier_on or pass3_prompt:
            records, pass2_flips = _run_configured_passes(
                llm,
                records,
                {c.canary_id: c.as_pack() for c in chunk},
                cfg,
                model=model,
                log=log,
                pass2_prompt=pass2_prompt,
                pass3_prompt=pass3_prompt,
                hypernym_file=hypernym_file,
            )
            res.pass2_flips.extend(pass2_flips)
        first_by_id = {r.item_id: r for r in firstpass}
        for rec in records:
            res.scored += 1
            res.records.append(rec)
            res.firstpass_records.append(first_by_id.get(rec.item_id, rec))
            label = by_id[rec.item_id].label
            first = first_by_id.get(rec.item_id, rec)
            # ``replicate_flip`` on the final record IS pass 1's (the verifier rewrites via
            # dataclasses.replace) — the halt bar is the certification's: pass-1 flips.
            mixed = _is_mixed(first)
            if first.replicate_flip and mixed:
                res.flips_mixed_granularity.append(rec.item_id)
            if rule == CANARY_FLIP_ANY:
                counted = first.replicate_flip
            elif rule == CANARY_FLIP_EXCLUDE_MIXED:
                counted = first.replicate_flip and not mixed
            else:  # CANARY_FLIP_RESCORE_MIXED
                counted = rescored_flip[rec.item_id] if mixed else first.replicate_flip
                if counted and mixed and not first.replicate_flip:
                    res.flips_rescore_born.append(rec.item_id)
            if counted:
                res.flips.append(rec.item_id)
            confident = V.confident_action(
                rec,
                merge_threshold=cfg.merge_threshold,
                reject_threshold=cfg.reject_threshold,
            )
            first_confident = V.confident_action(
                first,
                merge_threshold=cfg.merge_threshold,
                reject_threshold=cfg.reject_threshold,
            )
            demoted = first_confident == V.ACTION_MERGE and confident != V.ACTION_MERGE
            if label == LABEL_DISTINCT and confident == V.ACTION_MERGE:
                res.false_merges.append(rec.item_id)
            if label == LABEL_DISTINCT and demoted:
                res.demoted_distinct.append(rec.item_id)
            if label == LABEL_SAME and demoted:
                res.demoted_same.append(rec.item_id)
            if label == LABEL_SAME and confident == V.ACTION_REJECT:
                # Not a halt: a missed merge is the cheap error, and the plane is tuned to
                # make it. Reported so a drift toward over-rejection is visible.
                res.missed_merges.append(rec.item_id)
    return res


def _is_mixed(rec: V.DecisionRecord) -> bool:
    """True when the record's replicates were scored at MIXED granularity (OI-736 D4).

    ``score_batch`` writes ``extra["replicate_granularity"]`` only when mixed, so presence with
    more than one distinct value is the whole test.
    """
    from km.claims.adjudication.campaign import REPLICATE_GRANULARITY_KEY

    gran = (rec.extra or {}).get(REPLICATE_GRANULARITY_KEY) or ()
    return len(set(gran)) > 1


def _rescore_flip(
    llm,
    rec: V.DecisionRecord,
    pack: _packs.Pack,
    *,
    model: str,
    system_prompt: str | None,
    payload_variant: str | None,
    replicate_extra_fields: tuple[str, ...],
) -> tuple[bool, int]:
    """D4 ``rescore_mixed``: re-ask each BATCH-parsed replicate of a mixed item ALONE.

    The singleton replicates are kept as scored; each batch-parsed one is replaced by a fresh
    one-item answer (the same ``_singleton_retry`` call the OI-231 retry makes, so the same
    prompt, payload, budget and cache-bust). The flip is then read with :func:`verdict.reconcile`
    — the fold ``decide`` uses — over like-granularity replicates. A tier-0 BLOCKED record never
    flips (``decide`` returns before reconciling), so it is never re-asked. An unrecovered
    re-ask is an ABSTAIN fallback, exactly as an unrecovered retry is — and it disagrees with a
    heard verdict, so it COUNTS: the rule may only discount what it re-asked like with like.

    Returns ``(flipped, calls_spent)``.
    """
    from km.claims.adjudication.campaign import (
        GRANULARITY_BATCH,
        REPLICATE_GRANULARITY_KEY,
        _singleton_retry,
    )

    if rec.tier == V.TIER_BLOCKED:
        return False, 0
    gran = list((rec.extra or {}).get(REPLICATE_GRANULARITY_KEY) or ())
    reps = list(rec.replicates)
    calls = 0
    for k, g in enumerate(gran):
        if g != GRANULARITY_BATCH or k >= len(reps):
            continue
        row = _singleton_retry(
            llm,
            pack,
            model=model,
            max_tokens=SCORE_MAX_TOKENS,
            read_timeout_s=(
                SCORE_READ_TIMEOUT_S if SCORE_READ_TIMEOUT_S is not None else client_ceiling_s()
            ),
            system_prompt=system_prompt,
            payload_variant=payload_variant,
        )
        calls += 1
        reps[k] = _packs.replicate_from_row(row, extra_fields=tuple(replicate_extra_fields))
    _action, _conf, flipped = V.reconcile(reps)
    return bool(flipped), calls


#: ``score_batch``'s own defaults (``max_tokens=4096``, ``read_timeout_s=None`` — resolved at call
#: time to ``client_ceiling_s()``, OI-620) — the canary calls it without overriding either, so the
#: D4 re-ask runs on the same budget as the OI-231 retry it mirrors. Pinned equal to the signature
#: by test.
SCORE_MAX_TOKENS = 4096
SCORE_READ_TIMEOUT_S: float | None = None


def _run_configured_passes(
    llm,
    records: list[V.DecisionRecord],
    packs_by_id: dict[str, Any],
    cfg,
    *,
    model: str,
    log,
    pass2_prompt: str,
    pass3_prompt: str,
    hypernym_file: str,
) -> tuple[list[V.DecisionRecord], list[str]]:
    """Pass 2 (F4 swap verifier) then pass 3 (hypernym, containment-gated) — the exact
    calls ``campaign._run_batches`` makes, so the canary verdict is the production
    plane's verdict. Imported lazily like ``_run_batches`` does (``verifier`` imports
    ``campaign``). Returns the rewritten records and the item ids whose swapped-pass
    replicates flipped (from the re-ask journal; reported, never a halt)."""
    from km.claims.adjudication import verifier as _verifier
    from km.claims.adjudication.campaign import prompt_id

    pass2_flips: list[str] = []
    if pass2_prompt:
        vres = _verifier.verify_confident_merges(
            llm,
            records,
            packs_by_id,
            cfg,
            system_prompt=pass2_prompt,
            merge_threshold=cfg.merge_threshold,
            reject_threshold=cfg.reject_threshold,
            model=model,
            log=log,
            prompt_id=prompt_id(cfg.prompt_file),  # OI-1181: the file read into pass2_prompt
        )
        records = list(vres.rewritten_records)
        pass2_flips.extend(
            str(row["item_id"]) for row in vres.reask_journal if row.get("swapped_replicate_flip")
        )
    if pass3_prompt:
        hres = _verifier.verify_confident_merges(
            llm,
            records,
            packs_by_id,
            cfg,
            system_prompt=pass3_prompt,
            merge_threshold=cfg.merge_threshold,
            reject_threshold=cfg.reject_threshold,
            model=model,
            log=log,
            prompt_id=prompt_id(hypernym_file),
            gate=lambda pack: pack.names_contained,
            override_label=_verifier.HYPERNYM_OVERRIDE_LABEL,
            marker_key=_verifier.HYPERNYM_MARKER,
        )
        records = list(hres.rewritten_records)
        pass2_flips.extend(
            str(row["item_id"])
            for row in hres.reask_journal
            if row.get("swapped_replicate_flip") and str(row["item_id"]) not in pass2_flips
        )
    return records, pass2_flips


def darken_on_halt(conn, res: CanaryResult, *, campaign_id: str, actor: str) -> int | None:
    """Write the gate DARK when a canary pass halts. Returns the gate_id, or ``None``.

    The evidence is the canary ids themselves — six weeks later "the canary failed" is
    unreviewable, and this row is exactly what gets read then.
    """
    if not res.gate_halt:
        return None
    from km.review import qa_gate

    reason = (
        f"canary halt in campaign {campaign_id}: {len(res.halting_false_merges)} confident "
        f"merge(s) on labelled-DISTINCT pairs, {len(res.halting_flips)} cross-replicate flip(s)"
        + (f" outside the certified baseline ({res.baseline.record})" if res.baseline else "")
    )
    return qa_gate.write(
        conn,
        GATE_SCOPE,
        "dark",
        reason=reason,
        actor=actor,
        evidence={"campaign_id": campaign_id, **res.evidence()},
    )


def features_of(canary: Canary) -> Any:
    """The deterministic block for a canary — used by the offline (no-model) replay."""
    pack = canary.as_pack()
    return pair_features(pack.left.facts, pack.right.facts)
