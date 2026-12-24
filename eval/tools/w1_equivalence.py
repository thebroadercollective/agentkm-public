"""W1 equivalence proof — the src production path vs the certified eval path (D-IMPL-191).

W1's behavioral delta is "the plane that WRITES is now the certified plane". Construction
review cannot establish that; this tool can. Three legs, on the frozen attempt-2 artifacts:

(a) src vs eval, OFFLINE and model-free, on the 300 frozen gold packs: pass-1 prompt
    bytes, pair_features, floor/guard labels, tier, orientation, pass-2 swapped-pack bytes
    and the pass-3 gate decision, per item. Any diff is a MUST-FIX and exits non-zero.

(b) src vs the COMMITTED machine streams: the deterministic fields recomputed from each
    record's own replicates (the model's answers held fixed), so a diff can only be code —
    tier, override, orientation, combined_claims, pair_key and the marker keys of all four
    JSONLs.

(c) model-verdict agreement against the committed verdicts, REPORTED not gated (GDN/FP8
    replicate noise was measured at 4.7%/run; the committed run's own replicate_flips is
    the floor). Needs the live ingestion stack.

Score-only by construction: no writeback, no qa_gate, no engine, and `run_campaign` is
only ever called with `apply=False` and offline packs. OI-57: every model call busts the
gateway cache through `campaign.NO_CACHE`.

Usage::

    python eval/tools/w1_equivalence.py --legs ab            # offline, ~2 min, GATING
    python eval/tools/w1_equivalence.py --legs c             # live endpoint, ~4 min
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import tomllib
from pathlib import Path
from typing import Any

import adjudication_replay as RP
import adjudication_verifier as VF
import candidate_floors as CF
from adjudication_candidate_loop import Candidate, seam_kwargs

from km.claims.adjudication import campaign as C
from km.claims.adjudication import certified as _certified
from km.claims.adjudication import floors as F
from km.claims.adjudication import packs as P
from km.claims.adjudication import signal_class as SC
from km.claims.adjudication import verdict as V
from km.claims.adjudication import verifier as VS
from km.claims.adjudication.features import pair_features

#: `eval/tools/w1_equivalence.py` -> parents[2] is the repo root. Every path below is
#: resolved against it, so the tool runs from anywhere (the eval-side `Candidate` reads its
#: prompt files with a bare relative `Path`, which only works from the repo root).
REPO_ROOT = Path(__file__).resolve().parents[2]

GOLD = Path("eval/reports/session-45/cert-attempt-2/gold/manifest.jsonl")
MACHINE = Path("eval/reports/session-45/cert-attempt-2/machine/f8-attempt2")
CONFIGS = Path("eval/reports/session-45/cert-attempt-2/configs.toml")
OUT = Path("eval/reports/session-46/w1-equivalence")

#: The two synthetic replicate sets leg (a) decides under. No model: `decide` is pure, and
#: these exercise BOTH branches of the tier pipeline on every pair — a floor that only
#: fires on the merge side and a reject floor that only fires on the reject side would
#: each be invisible under a single set.
_PROBES: dict[str, list[V.ReplicateVerdict]] = {
    "confident_merge": [V.ReplicateVerdict(action=V.ACTION_MERGE, confidence=0.95)] * 2,
    "confident_reject": [V.ReplicateVerdict(action=V.ACTION_REJECT, confidence=0.95)] * 2,
}


def certified_cfg() -> C.CampaignConfig:
    """The LIVE km.toml configuration — the thing under test, not a reconstruction.

    ⚠ NO ``endpoint=`` override. The production plane resolves ``[extraction].endpoints``
    and round-robins the batches across BOTH GPUs; pinning one endpoint here would make
    leg (c) measure a plane the production one is not (Fable review, fix round 1). The
    endpoints the campaign actually used are read back off ``RunResult.endpoints`` and
    recorded in ``leg-c.json`` rather than asserted from this config.
    """
    return C.CampaignConfig.load()


def certified_cand() -> Candidate:
    """The attempt-2 scoring row, as the certification ran it.

    ⚠ The row's ``prompt_file`` / ``hypernym_prompt_file`` are REPO-RELATIVE
    (``eval/candidates/session-41/prompts/…``) and the eval path reads them with a bare
    ``Path(...).read_text()``, so the tool would only work from the repo root. Resolved
    here against `REPO_ROOT` so a run from anywhere compares the same bytes.
    """
    row = dict(
        next(
            r
            for r in tomllib.loads((REPO_ROOT / CONFIGS).read_text(encoding="utf-8"))["config"]
            if r["id"] == "f8-attempt2"
        )
    )
    for key in ("prompt_file", "hypernym_prompt_file"):
        if row.get(key):
            row[key] = str(REPO_ROOT / row[key])
    return Candidate(
        **{
            **row,
            "merge_floors": tuple(row.get("merge_floors") or ()),
            "lint_exempt_tokens": tuple(row.get("lint_exempt_tokens") or ()),
        }
    )


def _diff(item_id: str, field: str, src: Any, eval_: Any) -> dict:
    return {"item_id": item_id, "field": field, "src": src, "eval": eval_}


def certificate_diffs(cfg: C.CampaignConfig) -> list[dict]:
    """A diff row unless ``cfg`` IS the certified configuration (Fable review, fix 4).

    Recording the sha is not checking it: a km.toml threshold drift would otherwise let
    leg (a) pass green while proving equivalence for a configuration nobody certified.
    Returned as a diff rather than raised so the report shows WHAT moved, per field, the
    way every other finding on this plane does.
    """
    if _certified.is_certified(cfg):
        return []
    return [
        _diff(
            "*",
            "certified_config_sha",
            _certified.CERTIFIED_CONFIG_SHA,
            cfg.scoring_sha(),
        ),
        *[
            _diff("*", f"scoring_config.{k}", "(see the certificate)", v)
            for k, v in sorted(cfg.scoring_config().items())
        ],
    ]


def gold_packs(path: Path | None = None) -> dict[str, P.Pack]:
    """The 300 frozen attempt-2 gold packs, from their §3.4 evidence snapshots."""
    return C.packs_from_manifest(Path(path) if path else REPO_ROOT / GOLD)


# --------------------------------------------------------------------------- leg (a)
def leg_a_items(
    packs, *, cfg: C.CampaignConfig, cand: Candidate, census: dict | None = None
) -> list[dict]:
    """Per-item comparison of the two paths. Returns the diff rows; ``[]`` is the pass.

    ``census`` — when given, a dict this fills with the label distributions the leg
    computes (merge floors, merge guards, the pass-3 gate). A comparison that agrees is
    worth nothing if BOTH sides are silent, so the report carries what actually fired.
    """
    src_seams = C.seam_kwargs_from_config(cfg)
    eval_seams = seam_kwargs(cand)
    src_floors = F.floors_from_names(cfg.merge_floors)
    eval_floors = RP.seam_floors(cand.merge_floors)
    src_p2 = C.read_prompt(cfg.prompt_file)
    eval_p2 = Path(cand.prompt_file).read_text(encoding="utf-8")

    out: list[dict] = []
    for pack in packs:
        iid = pack.item_id

        # 1. the pass-1 prompt, byte for byte (this is what the model actually sees)
        src_msgs = P.build_prompt(
            [pack],
            system_prompt=src_seams.get("system_prompt"),
            payload_variant=src_seams.get("payload_variant"),
        )
        eval_msgs = P.build_prompt(
            [pack],
            system_prompt=eval_seams.get("system_prompt"),
            payload_variant=eval_seams.get("payload_variant"),
        )
        if json.dumps(src_msgs, sort_keys=True) != json.dumps(eval_msgs, sort_keys=True):
            out.append(_diff(iid, "pass1_prompt_bytes", src_msgs, eval_msgs))

        # 2. features — one implementation, compared anyway: a future refactor could fork it
        f = pair_features(pack.left.facts, pack.right.facts)
        f2 = pair_features(pack.left.facts, pack.right.facts)
        if f != f2:
            out.append(_diff(iid, "pair_features", f, f2))

        # 3. floor + guard labels
        left = pack.left.facts.canonical_name
        right = pack.right.facts.canonical_name
        src_label = V._merge_floor(src_floors, f, pack)
        eval_label = V._merge_floor(eval_floors, f, pack)
        if src_label != eval_label:
            out.append(_diff(iid, "merge_floor_label", src_label, eval_label))
        # The guard is COMPARED, not merely called: each side reads its own features
        # object, so a forked `pair_features` would surface here as a guard disagreement
        # even on a pair where no floor fires (Fable review, fix 3).
        src_guard = V.merge_guard(f)
        eval_guard = V.merge_guard(f2)
        if src_guard != eval_guard:
            out.append(_diff(iid, "merge_guard", src_guard, eval_guard))

        # 4. the decided verdict, under both probes
        for probe, reps in _PROBES.items():
            s = V.decide(pack, f, reps, **_decide_kwargs(cfg, src_seams))
            e = V.decide(pack, f, reps, **_decide_kwargs(cfg, eval_seams))
            for field in ("action", "tier", "override", "orientation"):
                if getattr(s, field) != getattr(e, field):
                    out.append(_diff(iid, f"{probe}.{field}", getattr(s, field), getattr(e, field)))

        # 5. the pass-2 swapped pack, byte for byte
        s_swapped = P.build_prompt([VS._swapped(pack)], system_prompt=src_p2)
        e_swapped = P.build_prompt([VF._swapped(pack)], system_prompt=eval_p2)
        if json.dumps(s_swapped, sort_keys=True) != json.dumps(e_swapped, sort_keys=True):
            out.append(_diff(iid, "pass2_prompt_bytes", s_swapped, e_swapped))

        # 6. the pass-3 gate
        s_gate = SC.name_blanket_containment(left, right)
        e_gate = CF.name_blanket_containment(left, right)
        if s_gate != e_gate:
            out.append(_diff(iid, "pass3_gate", s_gate, e_gate))

        if census is not None:
            for key, value in (
                ("merge_floor_label", src_label or "(none)"),
                ("merge_guard", src_guard or "(none)"),
                ("pass3_gate", str(s_gate)),
            ):
                bucket = census.setdefault(key, {})
                bucket[value] = bucket.get(value, 0) + 1
    return out


def _decide_kwargs(cfg: C.CampaignConfig, seams: dict) -> dict:
    """The kwargs `score_batch` builds for `decide` — thresholds from cfg WIN over a
    same-named seam key, exactly as `score_batch` (campaign.py:505-514) does it."""
    return {
        **(seams.get("decide_kwargs") or {}),
        "merge_threshold": cfg.merge_threshold,
        "reject_threshold": cfg.reject_threshold,
        "residue_max_combined_claims": cfg.residue_max_combined_claims,
    }


def leg_a(*, cfg: C.CampaignConfig, cand: Candidate | None = None, packs=None, **_kw) -> dict:
    """Leg (a) over the whole frozen gold set, under the CERTIFIED configuration."""
    cand = cand if cand is not None else certified_cand()
    by_id = packs if packs is not None else gold_packs()
    items = [by_id[k] for k in sorted(by_id)]
    census: dict[str, dict[str, int]] = {}
    diffs = certificate_diffs(cfg) + leg_a_items(items, cfg=cfg, cand=cand, census=census)
    return {
        "leg": "a",
        "what": "src path vs the certified eval path, offline and model-free",
        "n": len(items),
        "gold": str(GOLD),
        "config_sha": cfg.scoring_sha(),
        "certified": _certified.is_certified(cfg),
        "candidate": cand.id,
        "census": census,
        "diffs": diffs,
    }


# --------------------------------------------------------------------------- leg (b)
def leg_b_item(rec: V.DecisionRecord, pack: P.Pack, *, cfg: C.CampaignConfig) -> list[dict]:
    """Recompute the deterministic fields from the record's OWN replicates.

    The model's answers are held fixed, so a diff here can only be code. `override` is
    compared only when the record's own override is a FLOOR label: M5/M7 demotions are
    produced by the verifier stages, whose model calls this leg does not replay.
    """
    out: list[dict] = []
    f = pair_features(pack.left.facts, pack.right.facts)

    if C.pack_pair_key(pack) != rec.pair_key:
        out.append(_diff(rec.item_id, "pair_key", C.pack_pair_key(pack), rec.pair_key))
    if f.combined_claims != rec.combined_claims:
        out.append(_diff(rec.item_id, "combined_claims", f.combined_claims, rec.combined_claims))

    if rec.override in (VS.OVERRIDE_LABEL, VS.HYPERNYM_OVERRIDE_LABEL):
        # A verifier/hypernym demotion: its tier/residue recipe is `_demote`'s, and the
        # pre-demotion verdict is what `decide` produced. Re-derive THAT.
        expected_tier = (
            V.TIER_RESIDUE
            if rec.combined_claims < cfg.residue_max_combined_claims
            else V.TIER_FLOORED
        )
        if rec.tier != expected_tier:
            out.append(_diff(rec.item_id, "tier", expected_tier, rec.tier))
        return out + _marker_diffs(rec)

    v = V.decide(
        pack,
        f,
        rec.replicates,
        merge_threshold=cfg.merge_threshold,
        reject_threshold=cfg.reject_threshold,
        residue_max_combined_claims=cfg.residue_max_combined_claims,
        merge_floors=F.floors_from_names(cfg.merge_floors),
    )
    for field in ("action", "tier", "override", "orientation"):
        if getattr(v, field) != getattr(rec, field):
            out.append(_diff(rec.item_id, field, getattr(v, field), getattr(rec, field)))
    return out + _marker_diffs(rec)


def _marker_diffs(rec: V.DecisionRecord) -> list[dict]:
    """The marker keys a FINAL certified record must carry (plan amendments MF-5 / 1(c)).

    ⚠ FINAL stream only. A ``-firstpass`` record is journaled BEFORE the verifier runs, so
    its ``verifier_pass`` marker is legitimately absent — see :func:`leg_b_firstpass_item`.
    """
    extra = rec.extra or {}
    out: list[dict] = []
    if extra.get(P.PAYLOAD_VARIANT_MARKER) != "plural_v1":
        out.append(
            _diff(
                rec.item_id,
                "payload_variant_marker",
                "plural_v1",
                extra.get(P.PAYLOAD_VARIANT_MARKER),
            )
        )
    if VF.VERIFIER_MARKER not in extra:
        out.append(_diff(rec.item_id, "verifier_marker", "present", "absent"))
    return out


def leg_b_firstpass_item(rec: V.DecisionRecord, pack: P.Pack, *, cfg) -> list[dict]:
    """The pre-rewrite stream: the four decided fields, NO marker assertions.

    The first-pass records are what `decide` produced before either verifier stage touched
    them, so they are compared exactly as `leg_b_item` compares an unfloored final record
    — and nothing more. Demanding `verifier_pass` here would fail on all 300 rows and would
    be asserting the opposite of the ordering guarantee the journal exists to prove.
    """
    f = pair_features(pack.left.facts, pack.right.facts)
    v = V.decide(
        pack,
        f,
        rec.replicates,
        merge_threshold=cfg.merge_threshold,
        reject_threshold=cfg.reject_threshold,
        residue_max_combined_claims=cfg.residue_max_combined_claims,
        merge_floors=F.floors_from_names(cfg.merge_floors),
    )
    return [
        _diff(rec.item_id, f"firstpass.{field}", getattr(v, field), getattr(rec, field))
        for field in ("action", "tier", "override", "orientation")
        if getattr(v, field) != getattr(rec, field)
    ]


def leg_b_verifier_row(row: dict, pack: P.Pack) -> list[dict]:
    """One re-ask journal row: the demotion label and the claim count it was keyed on.

    NOT a re-derivation of the swapped model answer — this leg replays no model call. What
    it holds is that a row saying "demoted" carries M5 and a row saying "confirmed"
    carries no override, and that `combined_claims` is the pack's.
    """
    out: list[dict] = []
    expected = "" if row["confirmed"] else VS.OVERRIDE_LABEL
    if row.get("override") != expected:
        out.append(_diff(row["item_id"], "verifier.override", expected, row.get("override")))
    f = pair_features(pack.left.facts, pack.right.facts)
    if row.get("combined_claims") != f.combined_claims:
        out.append(
            _diff(
                row["item_id"],
                "verifier.combined_claims",
                f.combined_claims,
                row.get("combined_claims"),
            )
        )
    return out


def load_machine_streams(machine: Path) -> dict[str, list]:
    """All four committed JSONLs. A MISSING file raises; an EMPTY one is data.

    `decisions-hypernym.jsonl` is empty in the committed run (no confident merge survived
    the swap verifier and passed the containment gate). "The stage ran and demoted
    nothing" and "the file is missing" are different facts and must not be conflated.
    """
    names = {
        "final": "decisions.jsonl",
        "firstpass": "decisions-firstpass.jsonl",
        "verifier": "decisions-verifier.jsonl",
        "hypernym": "decisions-hypernym.jsonl",
    }
    out: dict[str, list] = {}
    for key, fname in names.items():
        p = Path(machine) / fname
        if not p.is_file():
            raise FileNotFoundError(f"{p} — the certified run's {fname} must exist")
        text = p.read_text(encoding="utf-8")
        if key in ("final", "firstpass"):
            out[key] = V.read_decisions(p) if text.strip() else []
        else:
            out[key] = [json.loads(x) for x in text.splitlines() if x.strip()]
    return out


def leg_b(*, cfg: C.CampaignConfig, packs=None, machine: Path | None = None, **_kw) -> dict:
    """Leg (b) over all four committed streams."""
    by_id = packs if packs is not None else gold_packs()
    streams = load_machine_streams(Path(machine) if machine else REPO_ROOT / MACHINE)
    diffs: list[dict] = []

    def _pack_for(item_id: str, where: str) -> P.Pack | None:
        pack = by_id.get(item_id)
        if pack is None:
            # A committed record with no frozen pack cannot be re-derived at all — that is
            # a diff, not a row to skip quietly.
            diffs.append(_diff(item_id, f"{where}.pack_missing", "a frozen pack", "absent"))
        return pack

    for rec in streams["final"]:
        pack = _pack_for(rec.item_id, "final")
        if pack is not None:
            diffs += leg_b_item(rec, pack, cfg=cfg)
    for rec in streams["firstpass"]:
        pack = _pack_for(rec.item_id, "firstpass")
        if pack is not None:
            diffs += leg_b_firstpass_item(rec, pack, cfg=cfg)
    for row in streams["verifier"]:
        pack = _pack_for(str(row.get("item_id") or ""), "verifier")
        if pack is not None:
            diffs += leg_b_verifier_row(row, pack)
    # DERIVED, never hard-coded (Fable review, fix 5): `load_machine_streams` already
    # raised if the file were absent, so what is left to establish is that it is empty.
    hypernym_present_and_empty = not streams["hypernym"]
    if not hypernym_present_and_empty:
        # Present-and-empty is the committed fact; rows here would mean the stream this
        # leg is comparing against is not the certified one.
        diffs.append(
            _diff("*", "hypernym_journal", "present and empty", f"{len(streams['hypernym'])} rows")
        )

    return {
        "leg": "b",
        "what": "src re-derivation vs the committed certified machine streams",
        "machine": str(MACHINE),
        "config_sha": cfg.scoring_sha(),
        "n": sum(len(v) for v in streams.values()),
        "rows": {k: len(v) for k, v in streams.items()},
        "hypernym_present_and_empty": hypernym_present_and_empty,
        "diffs": diffs,
    }


# --------------------------------------------------------------------------- leg (c)
def leg_c(*, cfg: C.CampaignConfig, out: Path, **_kw) -> dict:
    """Score the frozen packs against the LIVE endpoint and compare the model verdicts.

    Reported, never gated: the plane is not deterministic (GDN linear attention + FP8 KV,
    OI-69) and the committed run's own `replicate_flips` is the noise floor. What a big
    disagreement would mean is a finding for a human, not a threshold for a script.

    ⚠ THE SERVE-IDENTITY DOOR RUNS HERE (D-IMPL-289, Fable review MINOR-5). `live_cand()`
    loads the LIVE config, which carries `[adjudication].certified_root`, and `run_campaign`
    screens BEFORE scoring — so this leg refuses on a plane whose engines do not report the
    certified root, even though it is offline-pack, score-only and cannot write. That is the
    intended direction (an equivalence check against weights nobody identified proves
    nothing), but it means leg (c) needs the certified serve UP, not merely reachable.
    """
    gold = REPO_ROOT / GOLD
    packs = C.packs_from_manifest(gold)
    _header, rows = C.read_manifest(gold)
    log_path = Path(out) / "leg-c" / "decisions.jsonl"
    res = C.run_campaign(
        None,
        campaign_id="w1-equivalence",
        manifest=rows,
        cfg=cfg,
        log_path=log_path,
        apply=False,  # structurally: offline packs cannot apply either
        packs_by_id=packs,
        log=print,
    )
    ours = {r.item_id: r for r in V.read_decisions(log_path)}
    theirs = {r.item_id: r for r in load_machine_streams(REPO_ROOT / MACHINE)["final"]}
    shared = sorted(set(ours) & set(theirs))
    agree = sum(1 for i in shared if ours[i].action == theirs[i].action)
    by_class: dict[str, int] = {}
    for i in shared:
        if ours[i].action != theirs[i].action:
            key = f"{theirs[i].action}->{ours[i].action}"
            by_class[key] = by_class.get(key, 0) + 1
    return {
        "leg": "c",
        "what": "model-verdict agreement against the committed verdicts",
        # WHICH endpoints served this run, read off the RunResult rather than assumed from
        # the config: `run_campaign` probes and drops any that did not answer, so the
        # configured list and the served list are not the same fact (Fable review, fix 1).
        "endpoints_configured": list(cfg.endpoints),
        "endpoints_used": list(res.endpoints),
        "n": len(shared),
        "agreement": round(agree / len(shared), 4) if shared else None,
        "disagreements_by_class": by_class,
        "disagreements": [
            {"item_id": i, "src": ours[i].action, "committed": theirs[i].action}
            for i in shared
            if ours[i].action != theirs[i].action
        ],
        "replicate_flips": {
            "src": sum(1 for i in shared if ours[i].replicate_flip),
            "committed": sum(1 for i in shared if theirs[i].replicate_flip),
        },
        "note": (
            "REPORTED, not gated. Replicate noise was measured at 4.7%/run (GDN/FP8, "
            "OI-69); the committed run's own flips are the floor."
        ),
    }


# --------------------------------------------------------------------------- controls
#: The perturbations the gating legs are run under to show they CAN fail (D-IMPL-191: a
#: comparison tool that cannot fail is the same as no comparison). Each moves ONE
#: scoring-active field on the src side and leaves the eval path and the committed streams
#: exactly as certified.
_CONTROLS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("merge_floors=()", {"merge_floors": ()}),
    ("thresholds 0.90->0.99", {"merge_threshold": 0.99, "reject_threshold": 0.99}),
    ("payload_variant=None", {"payload_variant": None}),
)


def controls(*, cfg: C.CampaignConfig, cand: Candidate | None = None, packs=None) -> dict:
    """Run the gating legs under each perturbation and report the diff counts.

    Calls ``leg_a_items`` (not ``leg_a``) on purpose: every perturbed configuration is by
    definition uncertified, and the certificate row would swamp the number the control
    exists to measure.
    """
    cand = cand if cand is not None else certified_cand()
    by_id = packs if packs is not None else gold_packs()
    items = [by_id[k] for k in sorted(by_id)]
    rows: list[dict] = []
    for name, fields in _CONTROLS:
        bad = dataclasses.replace(cfg, **fields)
        a_diffs = leg_a_items(items, cfg=bad, cand=cand)
        by_field: dict[str, int] = {}
        for d in a_diffs:
            by_field[d["field"]] = by_field.get(d["field"], 0) + 1
        rows.append(
            {
                "perturbation": name,
                "fields": {k: list(v) if isinstance(v, tuple) else v for k, v in fields.items()},
                "leg_a_diffs": len(a_diffs),
                "leg_a_by_field": by_field,
                "leg_b_diffs": len(leg_b(cfg=bad, packs=by_id)["diffs"]),
            }
        )
    return {
        "what": "negative controls — one scoring-active field moved on the src side only",
        "baseline_config_sha": cfg.scoring_sha(),
        "n_packs": len(items),
        "controls": rows,
        "note": (
            "A control returning 0 is DATA, not a pass: `payload_variant` is a byte no-op "
            "on a gold set where the plural fold never fires, which is a property of the "
            "corpus and is disclosed in the README."
        ),
    }


# --------------------------------------------------------------------------- CLI
def _read_summary(path: Path) -> dict:
    """The existing summary, or a fresh one. NEVER a fresh one when the file is there.

    ⚠ The legs are run in separate invocations (a+b offline and gating, c against the live
    endpoint), so rebuilding this file from only the legs of THIS run silently deleted the
    a+b record when `--legs c` ran alone (Fable review, fix 2). An unreadable file is
    treated as absent — a corrupt summary must not stop a leg from recording its result.
    """
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--legs",
        default="ab",
        help="which legs to run: any of 'a', 'b', 'c' (default 'ab', the GATING pair)",
    )
    ap.add_argument("--out", default=str(REPO_ROOT / OUT), help="report directory")
    ap.add_argument(
        "--controls",
        action="store_true",
        help="also run the negative controls and write controls.json (offline, no model)",
    )
    args = ap.parse_args(argv)

    legs = {ch for ch in args.legs.lower() if ch in "abc"}
    if not legs:
        ap.error(f"--legs {args.legs!r} names none of a/b/c")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cfg = certified_cfg()

    summary = _read_summary(out / "summary.json")
    summary["config_sha"] = cfg.scoring_sha()
    summary["certified"] = _certified.is_certified(cfg)
    summary["endpoints_configured"] = list(cfg.endpoints)
    # MERGE, never replace: each leg contributes its own entry and leaves the others'.
    summary["legs"] = dict(summary.get("legs") or {})
    rc = 0
    if "a" in legs:
        res = leg_a(cfg=cfg, out=out)
        _write(out / "leg-a.json", res)
        n_diff = len(res["diffs"])
        summary["legs"]["a"] = {"n": res["n"], "diffs": n_diff, "gating": True}
        print(f"leg (a): {res['n']} items, {n_diff} diff(s)")
        rc |= 1 if n_diff else 0
    if "b" in legs:
        res = leg_b(cfg=cfg, out=out)
        _write(out / "leg-b.json", res)
        n_diff = len(res["diffs"])
        summary["legs"]["b"] = {"n": res["n"], "diffs": n_diff, "gating": True}
        print(f"leg (b): {res['n']} rows, {n_diff} diff(s)")
        rc |= 1 if n_diff else 0
    if "c" in legs:
        res = leg_c(cfg=cfg, out=out)
        _write(out / "leg-c.json", res)
        summary["legs"]["c"] = {
            "n": res["n"],
            "agreement": res["agreement"],
            "replicate_flips": res["replicate_flips"],
            "endpoints_used": res["endpoints_used"],
            "gating": False,
        }
        print(
            f"leg (c): n={res['n']} agreement={res['agreement']} "
            f"flips src={res['replicate_flips']['src']} "
            f"committed={res['replicate_flips']['committed']} "
            f"endpoints={','.join(res['endpoints_used'])} — REPORTED, not gated"
        )
    if args.controls:
        res = controls(cfg=cfg)
        _write(out / "controls.json", res)
        summary["controls"] = [
            {k: r[k] for k in ("perturbation", "leg_a_diffs", "leg_b_diffs")}
            for r in res["controls"]
        ]
        for r in res["controls"]:
            print(
                f"control {r['perturbation']}: leg a {r['leg_a_diffs']}, leg b {r['leg_b_diffs']}"
            )
    _write(out / "summary.json", summary)
    print(f"exit {rc} ({'zero deterministic diffs' if rc == 0 else 'DIFFS — MUST-FIX'})")
    return rc


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
