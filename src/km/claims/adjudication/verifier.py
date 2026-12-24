"""The F4 swap verifier and the F7 hypernym stage — production copy (RS-5 §1, W1).

`f8-attempt2` — STAGE-1 CERTIFIED (D-IMPL-198) — is ``verifier = true`` with a hypernym
third stage. Both lived only in `eval/tools/adjudication_verifier.py`, driven only by
`adjudication_slice_run.py:489-555`, i.e. only on the SCORING path: `run_campaign` refuses
every candidate seam with ``apply=True``, so the plane that WROTE was the plane without
them. This module is that code, byte for byte, on the production import path.

`eval/tools/adjudication_verifier.py` is NOT edited — its structural tests and the frozen
F4/F7 streams depend on it as it stands, and `eval/tools` is not a production import path.
`tests/unit/claims/test_adjudication_verifier_port.py` compares `inspect.getsource` of
every function here against the eval original; the ONE exception is `_find_pack`'s
docstring, which names eval modules that do not exist in src.

Three properties this file exists to keep (unchanged from the original):

* **the demotion is code, not prompt compliance** (D-IMPL-191). Non-confirm is computed
  from the second pass's own raw replicates — any replicate that is not a merge, or a
  cross-replicate flip — and the rewrite copies ``adjudication_replay._floor_verdict``'s
  tier/residue recipe verbatim, so a verifier demotion and a merge-floor demotion are the
  same event shape on the stream and score identically;
* **an F4 stream is self-identifying.** EVERY output record of an ungated pass carries
  ``extra["verifier_pass"]``, including records that were never re-asked;
* **it cannot see a pair it cannot verify.** A confident merge with no pack is a hard
  refusal BEFORE any model call, not a silent skip — a skipped verification is an
  unverified merge wearing a verified stream's clothes.

Structurally score-only: no writeback, no qa_gate, no engine. `run_campaign` owns the
sequencing and the writes; this module only ever REMOVES a merge.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from km.claims.adjudication import campaign as _campaign
from km.claims.adjudication import verdict as V
from km.common.deadline import client_ceiling_s

#: The override label a non-confirmed merge carries. It lives in the merge-floor namespace
#: (``verdict.MERGE_FLOOR_LABEL_RE``) so the loop's ``_floor_fires`` attributes it on the
#: leaderboard next to the M1/M2/M3 floors; ``candidate_floors`` reserves the M5 prefix so
#: nobody can list it as a floor spec.
OVERRIDE_LABEL = "M5_verifier_nonconfirm"

#: The F7 hypernym second pass's label (session-43; owner ruling 2026-08-21). Same
#: namespace rules as M5: leaderboard-attributable, reserved in ``candidate_floors``.
HYPERNYM_OVERRIDE_LABEL = "M7_hypernym_nonconfirm"

#: The key every output record carries in ``DecisionRecord.extra`` (plan amendment 1(c)).
VERIFIER_MARKER = "verifier_pass"

#: The F7 second pass marks under its OWN key so it can never clobber pass-1's marker.
HYPERNYM_MARKER = "verifier_hypernym"

#: Sentinel for a confident merge a gated pass deliberately does not examine.
_GATED_OUT = object()

#: Identifies WHICH interrogation prompt produced the marker. The caller passes the real id
#: when it is not the session-41 v1 prompt.
DEFAULT_PROMPT_ID = "verifier-v1"


@dataclass
class VerifierResult:
    """The rewritten stream plus the re-ask journal (one row per re-ask)."""

    rewritten_records: list[V.DecisionRecord] = field(default_factory=list)
    reask_journal: list[dict] = field(default_factory=list)

    @property
    def reasked(self) -> int:
        return len(self.reask_journal)

    @property
    def demoted(self) -> int:
        return sum(1 for r in self.reask_journal if r["demoted"])

    @property
    def confirmed(self) -> int:
        return sum(1 for r in self.reask_journal if r["confirmed"])


def _find_pack(packs: Mapping[str, Any], rec: V.DecisionRecord):
    """The pack for one record. ``None`` when neither key resolves.

    Both keyings are accepted because both exist: ``run_campaign`` keys packs by
    ``item_id``, and a content-keyed offline source keys them by ``pair_key``. Accepting
    both is not laxity — the refusal for "no pack at all" is unconditional.
    """
    return packs.get(rec.item_id) or (packs.get(rec.pair_key) if rec.pair_key else None)


def _swapped(pack: Any) -> Any:
    """The same pack with the two sides exchanged.

    ``pack_pair_key`` is order-independent, so the swapped re-ask keeps its join key, and
    ``item_id`` is untouched so the parsed reply still addresses the same item.
    """
    return dataclasses.replace(pack, left=pack.right, right=pack.left)


def _replicate_rows(rec: V.DecisionRecord) -> list[dict]:
    return [dataclasses.asdict(r) for r in rec.replicates]


def _is_confirmed(second: V.DecisionRecord | None) -> bool:
    """Confirm = a heard, unanimous, unflipped MERGE on the swapped pack.

    Anything else refuses: a reject, an abstain, a fallback abstain (the model was never
    heard), a flip, or no record at all. The asymmetry is the point — the verifier can only
    ever remove a merge, and silence is not consent.
    """
    if second is None or not second.replicates:
        return False
    if second.replicate_flip:
        return False
    return all(r.action == V.ACTION_MERGE and not r.fallback for r in second.replicates)


def _demote(
    rec: V.DecisionRecord,
    *,
    combined_claims: int,
    residue_max: int,
    label: str = OVERRIDE_LABEL,
) -> V.DecisionRecord:
    """``adjudication_replay._floor_verdict``'s recipe, applied to a DecisionRecord.

    Byte-identical routing to a fired merge-side floor: abstain, the floor's own label in
    ``override``, and Tier-5 residue below ``residue_max_combined_claims`` (a low-stakes
    pair becomes a keep-split residue rather than a human item).
    """
    tier = V.TIER_RESIDUE if combined_claims < residue_max else V.TIER_FLOORED
    return dataclasses.replace(
        rec,
        action=V.ACTION_ABSTAIN,
        tier=tier,
        override=label,
        why=f"model merge overridden by {label}",
    )


def _marked(rec: V.DecisionRecord, marker: dict, *, key: str = VERIFIER_MARKER) -> V.DecisionRecord:
    return dataclasses.replace(rec, extra={**dict(rec.extra or {}), key: marker})


def verify_confident_merges(
    llm,
    records: Sequence[V.DecisionRecord],
    packs_by_item_id: Mapping[str, Any],
    cfg: _campaign.CampaignConfig,
    *,
    system_prompt: str,
    merge_threshold: float,
    reject_threshold: float,
    model: str,
    log=None,
    prompt_id: str = DEFAULT_PROMPT_ID,
    max_tokens: int = 4096,
    read_timeout_s: float | None = None,
    gate=None,
    override_label: str = OVERRIDE_LABEL,
    marker_key: str = VERIFIER_MARKER,
) -> VerifierResult:
    """Re-ask every confident merge with the sides swapped; demote the ones that do not hold.

    ``records`` is a first-pass decision stream (production prompt). ``system_prompt`` is
    the SECOND-pass interrogation prompt — this function never runs the production prompt
    itself. ``cfg`` supplies the replicate count, the thresholds the second pass's own
    ``decide`` uses and ``residue_max_combined_claims``; ``merge_threshold`` /
    ``reject_threshold`` are the CANDIDATE's thresholds and define which first-pass records
    count as confident (``verdict.confident_action`` — the one definition).

    Returns the rewritten stream in input order plus one journal row per re-ask. Input
    records are never mutated.

    Raises ``KeyError`` — before any model call — when a confident merge has no pack.
    """
    # Defaults to ``print``, like ``score_batch``'s own ``log``: the second pass inherits
    # the OI-231 short-batch diagnostics, and a verifier that swallowed them would hide
    # exactly the degradation (unheard replicates) that decides its verdicts.
    emit = print if log is None else log
    if read_timeout_s is None:
        # OI-620: the gateway mirror + 100, read once per call (was a literal 1900.0).
        read_timeout_s = client_ceiling_s()
    residue_max = cfg.residue_max_combined_claims

    plan: list[tuple[V.DecisionRecord, Any]] = []
    missing: list[str] = []
    for rec in records:
        if (
            V.confident_action(
                rec, merge_threshold=merge_threshold, reject_threshold=reject_threshold
            )
            != V.ACTION_MERGE
        ):
            plan.append((rec, None))
            continue
        pack = _find_pack(packs_by_item_id, rec)
        if pack is None:
            missing.append(rec.pair_key or rec.item_id)
        elif gate is not None and not gate(pack):
            # A GATED pass (F7): a confident merge outside the gate is out of scope —
            # passed through byte-identical, no marker (its pass-1 marker stays intact).
            plan.append((rec, _GATED_OUT))
            continue
        plan.append((rec, pack))
    if missing:
        raise KeyError(
            f"no pack for {len(missing)} confident merge(s) {missing[:5]} — a verifier that "
            "cannot see the pack cannot verify it, and an unverified merge must never be "
            "written into an F4 stream as a verified one; supply complete packs"
        )

    res = VerifierResult()
    for rec, pack in plan:
        if pack is _GATED_OUT:
            res.rewritten_records.append(rec)
            continue
        if pack is None:
            if gate is not None:
                # gated pass: non-confident records pass through unmarked too — the
                # second pass annotates only what it actually examined.
                res.rewritten_records.append(rec)
                continue
            res.rewritten_records.append(
                _marked(
                    rec,
                    {"prompt": prompt_id, "reasked": False, "not_reasked": True, "confirmed": None},
                )
            )
            continue

        batch = [_swapped(pack)]
        second_records = _campaign.score_batch(
            llm,
            batch,
            cfg=cfg,
            model=model,
            max_tokens=max_tokens,
            read_timeout_s=read_timeout_s,
            log=emit,
            system_prompt=system_prompt,
        )
        second = second_records[0] if second_records else None
        confirmed = _is_confirmed(second)
        combined_claims = int(getattr(pack.features, "combined_claims", rec.combined_claims))

        out = (
            rec
            if confirmed
            else _demote(
                rec,
                combined_claims=combined_claims,
                residue_max=residue_max,
                label=override_label,
            )
        )
        marker = {
            "prompt": prompt_id,
            "reasked": True,
            "confirmed": confirmed,
            "demoted": not confirmed,
            "swapped_action": second.action if second else "",
            "swapped_confidence": second.confidence if second else None,
        }
        res.rewritten_records.append(_marked(out, marker, key=marker_key))
        res.reask_journal.append(
            {
                "item_id": rec.item_id,
                "pair_key": rec.pair_key,
                "prompt": prompt_id,
                "original_action": rec.action,
                "original_confidence": rec.confidence,
                "original_tier": rec.tier,
                "combined_claims": combined_claims,
                "swapped_action": second.action if second else "",
                "swapped_confidence": second.confidence if second else None,
                "swapped_replicate_flip": bool(second.replicate_flip) if second else False,
                "swapped_replicates": _replicate_rows(second) if second else [],
                "confirmed": confirmed,
                "demoted": not confirmed,
                "override": "" if confirmed else override_label,
            }
        )
        if not confirmed:
            emit(
                f"verifier[{prompt_id}]: {rec.item_id} ({rec.pair_key}) NOT confirmed on "
                f"the swap → demoted to abstain / {override_label}"
            )
    return res


def write_journal(path, rows: Sequence[Mapping[str, Any]]) -> None:
    """One JSON object per line — the verifier sub-log (plan Deliverable 2 item 1)."""
    import json
    import pathlib

    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n")


__all__ = [
    "DEFAULT_PROMPT_ID",
    "HYPERNYM_MARKER",
    "HYPERNYM_OVERRIDE_LABEL",
    "OVERRIDE_LABEL",
    "VERIFIER_MARKER",
    "VerifierResult",
    "verify_confident_merges",
    "write_journal",
]
