"""Pure re-scorer: replay a journaled decision stream under new floors/thresholds.

The decision stream journals RAW PER-REPLICATE verdicts (``DecisionRecord.replicates``) and
``verdict.decide()`` is pure. Consequence, and the whole reason the candidate loop can move
fast: **any candidate that changes only floors, tiers or thresholds re-scores from an
existing stream in milliseconds, with zero GPU and zero DB**. Only prompt/payload/schema
changes need a model run.

The output is a synthetic decision stream in the SAME schema, so
``adjudication_calibrate.py`` scores it unchanged — no second scorer, no drift between what
the loop measures and what the gate would measure.

Merge-side floors are applied through ``verdict.decide(merge_floors=...)`` WHEN that seam
exists in ``src`` (Package-4 follow-up), and otherwise by an equivalent emulation here. The
seam is not assumed: :func:`seam_status` probes it at runtime with a recording predicate
and only uses it if the probe actually demotes a confident merge, so a seam whose call
protocol differs from ours degrades to the emulation instead of silently not firing.

Usage::

    python eval/tools/adjudication_replay.py \\
        --decisions eval/reports/session-40/calibration-s40b/decisions.jsonl \\
        --manifest  eval/reports/session-41/gold-split/dev-manifest.jsonl \\
        --floor M1_token_subset:year,number,version_word --floor M2_uri_literal_asymmetry \\
        --out /tmp/replayed.jsonl
"""

from __future__ import annotations

import argparse
import dataclasses
import inspect
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from adjudication_verifier import HYPERNYM_MARKER, VERIFIER_MARKER
from candidate_floors import Floor, compose, resolve_floors

from km.claims.adjudication import campaign as _campaign
from km.claims.adjudication import canary as _canary
from km.claims.adjudication import packs as _packs
from km.claims.adjudication import verdict as V
from km.claims.adjudication.features import SideFacts, pair_features

#: Recorded on every replayed record so a synthetic stream can never be mistaken for a
#: model run six weeks later.
REPLAY_MARKER = "replay"


@dataclass(frozen=True)
class ReplayConfig:
    """Everything a replay candidate can change without a model call."""

    floors: tuple[Floor, ...] = ()
    merge_threshold: float = V.DEFAULT_MERGE_THRESHOLD
    reject_threshold: float = V.DEFAULT_REJECT_THRESHOLD
    residue_max_combined_claims: int = V.DEFAULT_RESIDUE_MAX_COMBINED_CLAIMS
    #: F3 replay consistency (plan amendment MF-1b): a stream journaled under the
    #: ``distinction_field`` schema variant must replay with the same M4 demotion the GPU
    #: pass applied, or re-scoring it (thresholds, stacks) silently resurrects the merges
    #: the candidate demoted.
    distinction_demote: bool = False

    @property
    def floor_ids(self) -> tuple[str, ...]:
        return tuple(f.floor_id for f in self.floors)


@dataclass
class ReplayResult:
    records: list[V.DecisionRecord] = field(default_factory=list)
    #: pair_key/item_id of stream rows with no pack (never scored — reported, never hidden).
    unresolved: list[str] = field(default_factory=list)
    #: floor_id -> how many decisions it demoted.
    floor_fires: dict[str, int] = field(default_factory=dict)
    #: item_ids whose action changed vs the input stream.
    changed: list[str] = field(default_factory=list)
    seam: str = ""


# --------------------------------------------------------------------------- the seam probe
#: The label a probe floor returns. Must satisfy ``verdict.MERGE_FLOOR_LABEL_RE``.
PROBE_LABEL = "M0_seam_probe"


class _Recorder:
    """A floor that records how it was called and always fires (returns a valid label)."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def __call__(self, *args: Any, **kwargs: Any) -> str:
        self.calls.append(len(args) + len(kwargs))
        return PROBE_LABEL


def _probe_features():
    left = SideFacts(
        entity_id="L",
        canonical_name="Alpha One",
        entity_class="instance",
        entity_type="unknown",
        status="active",
        claim_count=5,
    )
    right = SideFacts(
        entity_id="R",
        canonical_name="Alpha",
        entity_class="instance",
        entity_type="unknown",
        status="active",
        claim_count=5,
    )
    return pair_features(left, right)


def seam_status() -> tuple[str, int]:
    """``("src", arity)`` when ``decide(merge_floors=…)`` exists AND demotes; else emulation.

    Verified, not assumed: the probe runs a confident merge through ``decide`` with a
    recording predicate and checks that the verdict actually became an abstain. A seam that
    exists but takes a different callable protocol would otherwise be a floor that never
    fires — the exact silent-no-op class this project keeps getting bitten by.
    """
    if "merge_floors" not in inspect.signature(V.decide).parameters:
        return ("emulated", 3)
    rec = _Recorder()
    reps = [V.ReplicateVerdict(action=V.ACTION_MERGE, confidence=0.99)] * 2
    try:
        out = V.decide(None, _probe_features(), reps, merge_floors=[rec])  # type: ignore[call-arg]
    except Exception:  # noqa: BLE001 - a seam we cannot drive is a seam we do not use
        return ("emulated", 3)
    if out.action != V.ACTION_ABSTAIN or not rec.calls:
        return ("emulated", 3)
    return ("src", max(rec.calls))


def _adapt(floor: Floor, arity: int):
    """Wrap a boolean floor predicate into the src seam's LABEL protocol.

    ``verdict.MergeFloor`` is ``(features, left, right) -> str | None``: a label, not a
    bool, and the label rides into ``DecisionRecord.override``. The eval-side registry keeps
    boolean predicates (they are easier to test in both directions) and the label is the
    floor's spec id — which is what the src docstring names as the example.
    """

    def _labelled(features: Any, *names: Any) -> str | None:
        left = str(names[0]) if arity >= 3 and names else ""
        right = str(names[1]) if arity >= 3 and len(names) > 1 else ""
        return floor.floor_id if floor.fn(features, left, right) else None

    return _labelled


def seam_floors(specs: Sequence[str]) -> list[Any]:
    """Resolve floor spec strings into callables the src ``merge_floors=`` seam accepts.

    The one place the eval-side registry meets ``verdict.MergeFloor``. The GPU path and the
    holdout path both go through here, so a floor cannot reach one scoring path and miss
    the other.
    """
    mode, arity = seam_status()
    if mode != "src":
        raise RuntimeError(
            "verdict.decide(merge_floors=) is not drivable in this tree — a GPU candidate "
            "cannot be scored with merge-side floors until it is (the replay path emulates; "
            "a model run cannot)"
        )
    return [_adapt(f, arity) for f in resolve_floors(specs)]


# --------------------------------------------------------------------------- replay core
def _floor_verdict(base: V.Verdict, floor_id: str, *, combined_claims: int, residue_max: int):
    """The demotion an applied merge-side floor produces.

    Byte-identical to what ``decide``'s own ``_merged`` + Tier-5 fall-through produce, so a
    replay scored under the emulation and one scored through the seam are the same numbers.
    """
    tier = V.TIER_RESIDUE if combined_claims < residue_max else V.TIER_FLOORED
    return dataclasses.replace(
        base,
        action=V.ACTION_ABSTAIN,
        tier=tier,
        override=floor_id,
        why=f"model merge overridden by {floor_id}",
    )


def decide_with_floors(
    pack: Any,
    features: Any,
    replicates: Sequence[Any],
    *,
    cfg: ReplayConfig,
    seam: str = "",
    arity: int = 3,
    left_name: str = "",
    right_name: str = "",
) -> tuple[V.Verdict, str]:
    """``decide`` plus the candidate's merge-side floors. Returns ``(verdict, floor_id)``.

    ``floor_id`` is the attribution for reporting and is computed here in BOTH modes, so
    the leaderboard's fire-rate column means the same thing whether the seam is live or
    emulated.
    """
    kwargs: dict[str, Any] = {
        "merge_threshold": cfg.merge_threshold,
        "reject_threshold": cfg.reject_threshold,
        "residue_max_combined_claims": cfg.residue_max_combined_claims,
    }
    if seam == "src" and (cfg.floors or cfg.distinction_demote):
        if cfg.floors:
            kwargs["merge_floors"] = [_adapt(f, arity) for f in cfg.floors]
        if cfg.distinction_demote:
            kwargs["distinction_demote"] = True
        v = V.decide(pack, features, list(replicates), **kwargs)  # type: ignore[call-arg]
        # The seam reports its own attribution in ``override`` — read it rather than
        # re-deriving it, so the fire count is the pipeline's, not the loop's opinion of it.
        fired = v.override if V.is_merge_floor_label(v.override) else ""
        return v, fired
    v = V.decide(pack, features, list(replicates), **kwargs)
    hit = compose(cfg.floors)(features, left_name, right_name) if cfg.floors else ""
    if not hit and cfg.distinction_demote and V.names_a_distinction(replicates):
        # Emulated mirror of the src ``distinction_demote`` seam, same shape as the
        # emulated floors below — only ever demotes a MERGE, never converts to reject.
        hit = V.DEMOTE_NAMED_DISTINCTION
    if hit and v.action == V.ACTION_MERGE:
        return (
            _floor_verdict(
                v,
                hit,
                combined_claims=int(getattr(features, "combined_claims", 0)),
                residue_max=cfg.residue_max_combined_claims,
            ),
            hit,
        )
    return v, ""


def packs_by_pair_key(manifest_path: Path) -> dict[str, _packs.Pack]:
    """Offline packs from a gold-draw manifest, keyed by CONTENT key (§3.4).

    ``packs_from_manifest`` keys by ``item_id``, which does not survive a reset; the
    calibration scorer matches gold to decisions on ``pair_key`` for exactly that reason,
    and a replay that keyed on item_id would quietly score nothing after the next reset.
    """
    by_id = _campaign.packs_from_manifest(manifest_path)
    out: dict[str, _packs.Pack] = {}
    for item_id, pack in by_id.items():
        out[_campaign.pack_pair_key(pack)] = pack
        out.setdefault(item_id, pack)
    return out


def packs_from_canaries(canaries_path: Path) -> dict[str, _packs.Pack]:
    """Packs for the labelled canary population, keyed by ``canary_id`` (their item_id)."""
    return {c.canary_id: c.as_pack() for c in _canary.load_canaries(canaries_path)}


def replay(
    records: Sequence[V.DecisionRecord],
    packs: dict[str, _packs.Pack],
    cfg: ReplayConfig,
    *,
    seam: tuple[str, int] | None = None,
) -> ReplayResult:
    """Re-score a journaled stream. Pure: no I/O, no model, no DB.

    REFUSES a verifier-marked stream (plan amendment MF-1c): F4's M5 demotions are
    decided by a SECOND model pass whose replicates are not in this stream — re-deciding
    from the first-pass replicates would silently resurrect every demoted merge, so a
    stream that went through the swap verifier can never serve as ``base_stream``.

    REFUSES a PAYLOAD-VARIANT-marked stream too (session-42 plan amendment MF-5): those
    replicates answered a different evidence surface, so every replay candidate re-scored
    off them — and every canary stream promoted to ``meta.canary_stream`` — would be
    attributing an F2 disclosure effect to floors and thresholds that never caused it. The
    baseline stream a replay stands on must be the production prompt AND the production
    payload.
    """
    for rec in records:
        for marker, label, why in (
            (
                VERIFIER_MARKER,
                "verifier-marked",
                "F4 demotions come from a second model pass and are unreconstructible from "
                "the journaled first-pass replicates",
            ),
            (
                HYPERNYM_MARKER,
                "hypernym-verifier-marked",
                "F7 demotions come from a gated third model pass and are unreconstructible "
                "from the journaled first-pass replicates (a gated pass marks only what it "
                "examined, so partial coverage still refuses)",
            ),
            (
                _packs.PAYLOAD_VARIANT_MARKER,
                "payload-variant-marked",
                "its replicates judged a NON-PRODUCTION model payload, so anything replayed "
                "off them measures the disclosure and not the replay candidate",
            ),
        ):
            if (rec.extra or {}).get(marker):
                raise ValueError(
                    f"refusing to replay a {label} stream: {why} (record "
                    f"{rec.item_id!r} carries {marker!r})"
                )
    mode, arity = seam or seam_status()
    res = ReplayResult(seam=mode)
    for rec in records:
        pack = packs.get(rec.pair_key) or packs.get(rec.item_id)
        if pack is None:
            res.unresolved.append(rec.pair_key or rec.item_id)
            continue
        feats = pair_features(pack.left.facts, pack.right.facts)
        v, hit = decide_with_floors(
            pack,
            feats,
            rec.replicates,
            cfg=cfg,
            seam=mode,
            arity=arity,
            left_name=pack.left.facts.canonical_name,
            right_name=pack.right.facts.canonical_name,
        )
        if hit:
            res.floor_fires[hit] = res.floor_fires.get(hit, 0) + 1
        if v.action != rec.action:
            res.changed.append(rec.item_id)
        res.records.append(
            V.DecisionRecord(
                item_id=rec.item_id,
                action=v.action,
                pair_key=rec.pair_key,
                campaign_id=rec.campaign_id,
                stratum=rec.stratum,
                producer=rec.producer,
                confidence=v.confidence,
                tier=v.tier,
                override=v.override,
                replicate_flip=v.replicate_flip,
                orientation=v.orientation,
                combined_claims=feats.combined_claims,
                replicates=list(rec.replicates),
                why=v.why,
                extra={
                    **dict(rec.extra or {}),
                    REPLAY_MARKER: {
                        "of": rec.campaign_id or str(rec.item_id),
                        "seam": mode,
                        "floors": list(cfg.floor_ids),
                        "merge_threshold": cfg.merge_threshold,
                        "reject_threshold": cfg.reject_threshold,
                        "merge_floor": hit,
                        "base_action": rec.action,
                    },
                },
            )
        )
    return res


def write_stream(path: Path, records: Sequence[V.DecisionRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in records:
            fh.write(r.to_json() + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--decisions", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, help="gold-draw manifest (evidence snapshots)")
    ap.add_argument("--canaries", type=Path, help="canaries.jsonl, for a canary record stream")
    ap.add_argument("--floor", action="append", default=[], dest="floors")
    ap.add_argument("--merge-threshold", type=float, default=V.DEFAULT_MERGE_THRESHOLD)
    ap.add_argument("--reject-threshold", type=float, default=V.DEFAULT_REJECT_THRESHOLD)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if not args.manifest and not args.canaries:
        ap.error("one of --manifest / --canaries is required (features come from the packs)")

    packs: dict[str, _packs.Pack] = {}
    if args.manifest:
        packs |= packs_by_pair_key(args.manifest)
    if args.canaries:
        packs |= packs_from_canaries(args.canaries)

    cfg = ReplayConfig(
        floors=tuple(resolve_floors(args.floors)),
        merge_threshold=args.merge_threshold,
        reject_threshold=args.reject_threshold,
    )
    res = replay(V.read_decisions(args.decisions), packs, cfg)
    write_stream(args.out, res.records)
    print(
        json.dumps(
            {
                "replayed": len(res.records),
                "unresolved": len(res.unresolved),
                "changed": len(res.changed),
                "floor_fires": res.floor_fires,
                "seam": res.seam,
                "out": str(args.out),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
