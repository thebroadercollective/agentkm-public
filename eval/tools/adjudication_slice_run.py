"""Score ONE declared config against the 3k slice manifest — offline, score-only (MF-1).

The session-42 program needs three arms scored against a frozen 3,000-item manifest, and
**no existing tool can do it**: ``km adjudicate run --offline-packs`` applies ZERO candidate
seams (no ``decide_kwargs`` / ``system_prompt`` / ``payload_variant``, and no verifier pass
at all), so it can only ever score the production configuration; the candidate loop has all
the machinery but is wired to the dev manifest, the burned gold and its own budget-counted
output dir. This module is the missing seam: the loop's own
:func:`adjudication_candidate_loop.seam_kwargs` + ``run_campaign(None, packs_by_id=…,
apply=False)`` + :func:`adjudication_verifier.verify_confident_merges`, pointed at a slice
manifest and a session-42 output dir.

Structural guarantees, each pinned by a test:

1. **Cannot apply.** No ``writeback``/``qa_gate`` import, no engine, no apply flag. Scoring
   goes through ``run_campaign(None, …, apply=False, packs_by_id=…)``, which *raises* if
   anyone ever pairs seams or offline packs with ``apply=True``.
2. **Cannot measure a cached reply.** ``campaign.NO_CACHE`` is checked intact at startup
   with an explicit ``RuntimeError`` — not an assert, which ``python -O`` strips (OI-57).
3. **Cannot contaminate the candidate loop.** It REFUSES an output dir under
   ``candidate-loop/``: any ``scorecard.json``-bearing dir there enters the leaderboard and
   the family-attempt budget count (review A-5).
4. **Cannot score a manifest it cannot score offline.** A row without ``left``/``right``
   evidence snapshots or without a ``pair_key`` is a loud refusal, not a silent skip — the
   first would make the run DB-dependent mid-flight, the second would break the
   scored-keys accumulation the certification draw excludes on.

Coverage is the MF-3 formula, frozen pre-numbers::

    coverage = |records whose confident_action ∈ {merge, reject} at the config's own
                thresholds, POST-floors and POST-verifier| ÷ |manifest rows|

Verifier and floor demotions are abstains. Everything else the readout needs (stratum,
decision_path, floor label, verifier outcome, per-replicate raw) is journaled, so the
transition matrices and red flags compute offline, later, from these files alone.

Usage::

    python eval/tools/adjudication_slice_run.py --dry-run          # validate, no GPU
    python eval/tools/adjudication_slice_run.py --only baseline-production
    python eval/tools/adjudication_slice_run.py                    # all three, in order

Interrupted? Re-run the SAME command: the decision log is the per-batch cursor and the
state file pins the phase (review A-2, pause-not-skip).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import adjudication_replay as RP
import adjudication_verifier as VF
import candidate_floors as CF
from adjudication_candidate_loop import (
    Candidate,
    append_scored_keys,
    screen_candidate_cfg,
    seam_kwargs,
)

from km.claims.adjudication import campaign as _campaign
from km.claims.adjudication import verdict as V

DEFAULT_OUT = Path("eval/reports/session-42/slice-3k")
DEFAULT_CONFIGS = DEFAULT_OUT / "configs.toml"
DEFAULT_MANIFEST = DEFAULT_OUT / "manifest.jsonl"
#: The loop's accumulated scored pair_keys — appended to, never written into otherwise.
SCORED_KEYS = Path("eval/reports/session-41/candidate-loop/scored-keys.txt")
#: MF-3, frozen 2026-08-20 before any slice number existed.
COVERAGE_FORMULA = (
    "confident_action in {merge, reject} at the config's own thresholds, post-floors and "
    "post-verifier (demotions are abstains), divided by the manifest row count"
)
#: Phases of one config's run. The verifier REWRITES decisions.jsonl in place, so the
#: phase — not the file's existence — is what tells a resume where it is.
PHASE_FIRSTPASS = "firstpass"
PHASE_VERIFIED = "verified"
#: F7 (session-43): terminal phase for arms with a hypernym third stage.
PHASE_HYPERNYMED = "hypernymed"


# --------------------------------------------------------------------------- config rows
def load_configs(path: Path) -> tuple[dict[str, Any], list[Candidate]]:
    """The three declared arms. Reuses the loop's ``Candidate`` — one spelling of a config."""
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    rows = data.get("config") or []
    if not rows:
        raise ValueError(f"{path} declares no [[config]] rows")
    cands = [
        Candidate(**{**dict(r), "merge_floors": tuple(r.get("merge_floors") or ())}) for r in rows
    ]
    ids = [c.id for c in cands]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate config id(s) in {path}: {ids}")
    # The F7 hypernym third stage is implemented below (session-43, resume-pinned via
    # spec_sha) — the caf5403 MUST-FIX 4 refusal is retired by that implementation.
    return dict(data.get("meta") or {}), cands


# --------------------------------------------------------------------------- guards
def assert_out_dir_is_safe(out: Path) -> None:
    """Never write into the candidate loop's dir (review A-5).

    ``outcomes_on_disk`` sweeps every dir under ``candidate-loop/`` into the leaderboard,
    and ``assert_within_budget`` counts the same dirs as spent family attempts. A slice run
    landing there would silently invent leaderboard rows and consume budget it never asked
    for.
    """
    parts = {p.name for p in [Path(out).resolve(), *Path(out).resolve().parents]}
    if "candidate-loop" in parts:
        raise ValueError(
            f"refusing to write slice artifacts under a candidate-loop dir ({out}): the "
            "loop's leaderboard and family-budget count are built from the dirs there"
        )


def validate_manifest(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read the slice manifest, REFUSING loudly if it cannot be scored offline.

    Two hard requirements, both from the draw tool's contract: an evidence SNAPSHOT on
    each side (otherwise ``packs_from_manifest`` raises mid-run, after GPU has been spent)
    and a ``pair_key`` on every row (otherwise the scored-keys accumulation, and therefore
    the next certification draw's exclusion set, is silently incomplete).
    """
    header: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        data = json.loads(line)
        if data.get("_header"):
            h = data["_header"]
            header = h if isinstance(h, dict) else {k: v for k, v in data.items() if k != "_header"}
            continue
        if not data.get("left") or not data.get("right"):
            raise ValueError(
                f"{path}: row {data.get('item_id')!r} has NO evidence snapshot. The slice "
                "runner scores offline packs only — draw the slice with "
                "eval/tools/adjudication_slice_draw.py, never `km adjudicate draw`."
            )
        if not data.get("pair_key"):
            raise ValueError(
                f"{path}: row {data.get('item_id')!r} has NO pair_key. The pair_key is the "
                "reset-survivable key the certification draw excludes on; a manifest "
                "without it cannot be scored here."
            )
        rows.append(data)
    if not rows:
        raise ValueError(f"{path}: no manifest rows")
    return header, rows


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# --------------------------------------------------------------------------- metrics
@dataclass
class Coverage:
    """The MF-3 label-free readout for one population of records."""

    n: int = 0
    scored: int = 0
    confident_merges: int = 0
    confident_rejects: int = 0
    confident: int = 0
    abstains: int = 0
    coverage: float = 0.0
    replicate_flips: int = 0
    fallbacks: int = 0
    floor_fires: dict[str, int] = field(default_factory=dict)


def coverage_of(
    records: list[V.DecisionRecord], *, merge_threshold: float, reject_threshold: float, n: int
) -> Coverage:
    """MF-3, computed the one way. ``n`` is the DENOMINATOR — the manifest row count.

    Using the manifest count rather than ``len(records)`` is deliberate: an item the model
    never answered for is an abstain the humans still have to do, and a denominator that
    quietly shrinks to "items we managed to score" is precisely the chooseable denominator
    D-IMPL-193 exists to close.
    """
    c = Coverage(n=n, scored=len(records))
    for rec in records:
        act = V.confident_action(
            rec, merge_threshold=merge_threshold, reject_threshold=reject_threshold
        )
        if act == V.ACTION_MERGE:
            c.confident_merges += 1
        elif act == V.ACTION_REJECT:
            c.confident_rejects += 1
        if rec.replicate_flip:
            c.replicate_flips += 1
        if any(getattr(rep, "fallback", False) for rep in rec.replicates):
            c.fallbacks += 1
        if rec.override and V.is_merge_floor_label(rec.override):
            c.floor_fires[rec.override] = c.floor_fires.get(rec.override, 0) + 1
    c.confident = c.confident_merges + c.confident_rejects
    c.abstains = max(0, n - c.confident)
    c.coverage = round(c.confident / n, 4) if n else 0.0
    return c


def metrics_json(
    cand: Candidate,
    records: list[V.DecisionRecord],
    *,
    n: int,
    reask_journal: list[dict] | None = None,
    hypernym_journal: list[dict] | None = None,
) -> dict[str, Any]:
    """Per-config + per-stratum label-free metrics. No gold, no labels, no thresholds moved."""
    pooled = coverage_of(
        records,
        merge_threshold=cand.merge_threshold,
        reject_threshold=cand.reject_threshold,
        n=n,
    )
    by_stratum: dict[str, Any] = {}
    groups: dict[str, list[V.DecisionRecord]] = {}
    for rec in records:
        groups.setdefault(rec.stratum or "", []).append(rec)
    for stratum, recs in sorted(groups.items()):
        by_stratum[stratum] = asdict(
            coverage_of(
                recs,
                merge_threshold=cand.merge_threshold,
                reject_threshold=cand.reject_threshold,
                n=len(recs),
            )
        )
    by_tier: dict[str, int] = {}
    for rec in records:
        by_tier[rec.tier] = by_tier.get(rec.tier, 0) + 1
    verifier: dict[str, Any] = {}
    if reask_journal is not None:
        verifier = {
            "reasked": len(reask_journal),
            "confirmed": sum(1 for r in reask_journal if r.get("confirmed")),
            "demoted": sum(1 for r in reask_journal if r.get("demoted")),
        }
    return {
        "config": cand.id,
        "baseline": cand.baseline,
        "manifest_items": n,
        "thresholds": {
            "merge": cand.merge_threshold,
            "reject": cand.reject_threshold,
        },
        "coverage_formula": COVERAGE_FORMULA,
        "pooled": asdict(pooled),
        "by_stratum": by_stratum,
        "by_tier": by_tier,
        "verifier": verifier,
        "hypernym": (
            {
                "reasked": len(hypernym_journal),
                "confirmed": sum(1 for r in hypernym_journal if r.get("confirmed")),
                "demoted": sum(1 for r in hypernym_journal if r.get("demoted")),
            }
            if hypernym_journal is not None
            else {}
        ),
        "computed_at": datetime.now(UTC).isoformat(),
    }


# --------------------------------------------------------------------------- the runner
class SliceRunner:
    """One config, one slice manifest, one output dir. Holds no DB handle, ever."""

    def __init__(
        self,
        *,
        manifest: Path,
        out: Path,
        llm: Any = None,
        scored_keys: Path = SCORED_KEYS,
        replicates: int = 2,
        log=print,
        permit_uncertified: bool = False,
    ) -> None:
        if _campaign.NO_CACHE != {"cache": {"no-cache": True}}:
            # An explicit raise, not an assert: asserts vanish under ``python -O`` and this
            # guard is the difference between measuring a model and measuring a cache.
            raise RuntimeError(
                "campaign.NO_CACHE is not intact — a cached gateway reply would make every "
                "replicate and every arm of this slice measure nothing (OI-57)"
            )
        assert_out_dir_is_safe(out)
        if int(replicates) < 2:
            # ``CampaignConfig.load`` enforces this; ``campaign_cfg`` direct-constructs the
            # config and bypasses that check, so a typo'd ``replicates = 1`` in configs.toml
            # would score single-replicate silently — and >=2 is MANDATORY (§4.2: GDN/FP8
            # replicate noise was measured at 4.7%, larger than the whole certified margin).
            raise ValueError(
                f"[meta].replicates must be >= 2, got {replicates} — a single-replicate "
                "arm cannot see a cross-replicate flip, which is what makes a verdict "
                "confident (see plan §4.2 / campaign.CampaignConfig.load)"
            )
        self.manifest = Path(manifest)
        self.out = Path(out)
        self.llm = llm
        self.scored_keys = Path(scored_keys)
        self.replicates = int(replicates)
        self.log = log
        #: OI-424: ``--allow-uncertified-endpoint`` — recorded (moved sha), never silent.
        self.permit_uncertified = bool(permit_uncertified)
        self.header, self.rows = validate_manifest(self.manifest)
        self.manifest_sha256 = sha256_file(self.manifest)
        self.out.mkdir(parents=True, exist_ok=True)

    # -- configuration -----------------------------------------------------
    def campaign_cfg(self, cand: Candidate) -> _campaign.CampaignConfig:
        """The config's OWN campaign config: pinned replicates + pinned thresholds.

        Replicates are pinned from the committed configs.toml rather than inherited from a
        live km.toml (review A-3): the three arms run over ~3 h and a mid-window toml edit
        would otherwise change what "2 replicates" meant between them.
        """
        live = _campaign.CampaignConfig.load()
        hand_built = _campaign.CampaignConfig(
            enabled=False,
            merge_threshold=cand.merge_threshold,
            reject_threshold=cand.reject_threshold,
            replicates=self.replicates,
            residue_max_combined_claims=live.residue_max_combined_claims,
            batch_size=live.batch_size,
            endpoints=live.endpoints,
        )
        # OI-424: the production serve-identity door, carried onto the hand-built config.
        return screen_candidate_cfg(
            hand_built, permitted=self.permit_uncertified, log=self.log, live=live
        )

    def dir_for(self, cand: Candidate) -> Path:
        return self.out / cand.id

    def prompt_sha(self, cand: Candidate) -> str:
        """sha256 of the candidate's prompt FILE, or ``""``.

        For a verifier arm this is the second-pass interrogation prompt — the thing that
        decides which confident merges survive. Pinning the PATH is not enough: an edit to
        ``verifier-v1.md`` between arms, or across a resume, changes the interrogation with
        no artifact saying so (MF-C).
        """
        if not cand.prompt_file:
            return ""
        return sha256_file(Path(cand.prompt_file))

    def spec_sha(self, cand: Candidate) -> str:
        """The resume pin: the candidate row + the replicate count + the prompt content.

        Everything that changes what this arm MEASURES, and nothing that does not.
        """
        return hashlib.sha256(
            json.dumps(
                {
                    "candidate": asdict(cand),
                    "replicates": self.replicates,
                    "prompt_file_sha256": self.prompt_sha(cand),
                    # F7: the hypernym prompt CONTENT is part of what the arm measures
                    # (same MF-C rationale as the verifier prompt).
                    "hypernym_prompt_file_sha256": (
                        sha256_file(Path(cand.hypernym_prompt_file))
                        if cand.hypernym_prompt_file
                        else ""
                    ),
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()

    # -- checkpoint / resume ----------------------------------------------
    def state_path(self, cand: Candidate) -> Path:
        return self.dir_for(cand) / "state.json"

    def read_state(self, cand: Candidate) -> dict[str, Any]:
        p = self.state_path(cand)
        if not p.exists():
            return {}
        state = json.loads(p.read_text(encoding="utf-8"))
        if state.get("manifest_sha256") not in (None, self.manifest_sha256):
            raise RuntimeError(
                f"{p} was written against manifest {state['manifest_sha256'][:16]}… but this "
                f"run's manifest is {self.manifest_sha256[:16]}… — resuming across a changed "
                "manifest would mix two populations into one decision stream"
            )
        if state.get("spec_sha256") not in (None, self.spec_sha(cand)):
            raise RuntimeError(
                f"{p} was written under a DIFFERENT spec for {cand.id} — a resume must not "
                "silently change the arm mid-run; archive the dir or fix the config. The pin "
                "covers the candidate row, [meta].replicates AND the verifier prompt's "
                "CONTENT (Fable code review MF-C)"
            )
        return state

    def write_state(self, cand: Candidate, phase: str, **extra: Any) -> None:
        self.dir_for(cand).mkdir(parents=True, exist_ok=True)
        prior = {}
        p = self.state_path(cand)
        if p.exists():
            prior = json.loads(p.read_text(encoding="utf-8"))
        p.write_text(
            json.dumps(
                {
                    **prior,
                    "config": cand.id,
                    "phase": phase,
                    "manifest_sha256": self.manifest_sha256,
                    "spec_sha256": self.spec_sha(cand),
                    "replicates": self.replicates,
                    "prompt_file_sha256": self.prompt_sha(cand),
                    "updated_at": datetime.now(UTC).isoformat(),
                    **extra,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    # -- the run -----------------------------------------------------------
    def probe(self, cand: Candidate) -> list[str]:
        """Endpoint probe BEFORE anything is written. Empty list = pause, do not skip."""
        from km.common.llm import LLMClient

        llm = self.llm or LLMClient()
        cfg = self.campaign_cfg(cand)
        if not cfg.endpoints:
            raise ValueError("no adjudication endpoints resolved from [extraction]")
        return _campaign.probe_endpoints(llm, cfg.endpoints)

    def run(self, cand: Candidate) -> dict[str, Any]:
        """Score one config. Resumable: the decision log is the per-batch cursor."""
        from km.common.llm import LLMClient

        llm = self.llm or LLMClient()
        cdir = self.dir_for(cand)
        cdir.mkdir(parents=True, exist_ok=True)
        state = self.read_state(cand)
        started = datetime.now(UTC)
        decisions = cdir / "decisions.jsonl"
        packs = _campaign.packs_from_manifest(self.manifest)
        rows = [r for r in _campaign.read_manifest(self.manifest)[1] if r.item_id in packs]
        if len(rows) != len(self.rows):
            raise RuntimeError(
                f"{len(self.rows) - len(rows)} manifest row(s) built no pack — refusing to "
                "score a silently smaller slice than the one that was drawn"
            )
        cfg = self.campaign_cfg(cand)

        done_phases = {PHASE_VERIFIED, PHASE_HYPERNYMED}
        if state.get("phase") not in done_phases:
            if decisions.exists() and any(
                (r.extra or {}).get(VF.VERIFIER_MARKER) for r in V.read_decisions(decisions)
            ):
                raise RuntimeError(
                    f"{decisions} already carries verifier markers but the state file does "
                    f"not say {PHASE_VERIFIED!r} — delete {cdir} and re-run rather than "
                    "double-verifying a rewritten stream (a second roll can demote what the "
                    "first confirmed)"
                )
            self.write_state(cand, PHASE_FIRSTPASS, started_at=started.isoformat())
            _campaign.run_campaign(
                None,
                campaign_id=f"slice-{cand.id}",
                manifest=rows,
                cfg=cfg,
                log_path=decisions,
                llm=llm,
                apply=False,
                packs_by_id=packs,
                log=self.log,
                **seam_kwargs(cand),
            )
            self.write_state(cand, PHASE_FIRSTPASS, firstpass_done_at=_now())

        reask_journal: list[dict] | None = None
        if cand.verifier and state.get("phase") not in done_phases:
            # The pre-rewrite stream is journaled FIRST: verifier demotions are
            # unreconstructible from the first pass's replicates afterwards.
            records = V.read_decisions(decisions)
            RP.write_stream(cdir / "decisions-firstpass.jsonl", records)
            vres = VF.verify_confident_merges(
                llm,
                records,
                packs,
                cfg,
                system_prompt=Path(cand.prompt_file).read_text(encoding="utf-8"),
                merge_threshold=cand.merge_threshold,
                reject_threshold=cand.reject_threshold,
                model=cfg.endpoints[0] if cfg.endpoints else "km-extract-1",
                log=self.log,
            )
            RP.write_stream(decisions, vres.rewritten_records)
            VF.write_journal(cdir / "decisions-verifier.jsonl", vres.reask_journal)
            reask_journal = vres.reask_journal
            self.write_state(cand, PHASE_VERIFIED, verifier_done_at=_now())
        elif cand.verifier:
            journal_path = cdir / "decisions-verifier.jsonl"
            reask_journal = (
                [
                    json.loads(x)
                    for x in journal_path.read_text(encoding="utf-8").splitlines()
                    if x.strip()
                ]
                if journal_path.exists()
                else []
            )
        else:
            self.write_state(cand, PHASE_VERIFIED, verifier_done_at="n/a")

        hypernym_journal: list[dict] | None = None
        if cand.hypernym_prompt_file and state.get("phase") != PHASE_HYPERNYMED:
            # F7 third stage (session-43): the containment-gated hypernym question on
            # merges that SURVIVED the swap verifier — mirrors the loop's _gpu_run.
            records = V.read_decisions(decisions)
            if any((r.extra or {}).get(VF.HYPERNYM_MARKER) for r in records):
                raise RuntimeError(
                    f"{decisions} already carries hypernym-pass markers but the state file "
                    f"does not say {PHASE_HYPERNYMED!r} — delete {cdir} and re-run (a "
                    "second roll can demote what the first confirmed)"
                )
            vres2 = VF.verify_confident_merges(
                llm,
                records,
                packs,
                cfg,
                system_prompt=Path(cand.hypernym_prompt_file).read_text(encoding="utf-8"),
                merge_threshold=cand.merge_threshold,
                reject_threshold=cand.reject_threshold,
                model=cfg.endpoints[0] if cfg.endpoints else "km-extract-1",
                log=self.log,
                prompt_id=Path(cand.hypernym_prompt_file).stem,
                gate=lambda pack: CF.name_blanket_containment(
                    pack.left.facts.canonical_name, pack.right.facts.canonical_name
                ),
                override_label=VF.HYPERNYM_OVERRIDE_LABEL,
                marker_key=VF.HYPERNYM_MARKER,
            )
            RP.write_stream(decisions, vres2.rewritten_records)
            VF.write_journal(cdir / "decisions-hypernym.jsonl", vres2.reask_journal)
            hypernym_journal = vres2.reask_journal
            self.write_state(cand, PHASE_HYPERNYMED, hypernym_done_at=_now())
        elif cand.hypernym_prompt_file:
            hp = cdir / "decisions-hypernym.jsonl"
            hypernym_journal = (
                [json.loads(x) for x in hp.read_text(encoding="utf-8").splitlines() if x.strip()]
                if hp.exists()
                else []
            )

        final = V.read_decisions(decisions)
        metrics = metrics_json(
            cand,
            final,
            n=len(self.rows),
            reask_journal=reask_journal,
            hypernym_journal=hypernym_journal,
        )
        (cdir / "metrics.json").write_text(
            json.dumps(metrics, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        new_keys = append_scored_keys(self.scored_keys, decisions)
        journal = {
            "config": asdict(cand),
            "spec_sha256": self.spec_sha(cand),
            "slice": {
                "manifest": str(self.manifest),
                "manifest_sha256": self.manifest_sha256,
                "items": len(self.rows),
                "header": self.header,
            },
            "replicates": cfg.replicates,
            "thresholds": {"merge": cfg.merge_threshold, "reject": cfg.reject_threshold},
            "batch_size": cfg.batch_size,
            "endpoints": list(cfg.endpoints),
            "prompt_file_sha256": self.prompt_sha(cand),
            "git_sha": _git_sha(),
            "km_toml_sha256": _km_toml_sha(),
            "scored_keys_file": str(self.scored_keys),
            "scored_keys_added": new_keys,
            "started_at": started.isoformat(),
            "finished_at": _now(),
            "records": len(final),
            "coverage": metrics["pooled"]["coverage"],
        }
        (cdir / "run-journal.json").write_text(
            json.dumps(journal, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
        return journal


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _git_sha() -> str:
    import subprocess

    try:
        return subprocess.run(  # noqa: S603,S607 - fixed argv, no shell, repo-local
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        return ""


def _km_toml_sha() -> str:
    p = Path("km.toml")
    return sha256_file(p) if p.exists() else ""


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    ap.add_argument("--configs", type=Path, default=DEFAULT_CONFIGS)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--only", action="append", default=[], help="config id(s) to score")
    ap.add_argument("--scored-keys", type=Path, default=SCORED_KEYS)
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="validate manifest + configs + seams and print the plan; no model calls",
    )
    ap.add_argument(
        "--allow-uncertified-endpoint",
        action="store_true",
        help="OI-424: score on a serve whose engine reports a KNOWN non-certified root; the "
        "config sha MOVES and every record says so (an unreadable root still refuses)",
    )
    args = ap.parse_args(argv)

    meta, cands = load_configs(args.configs)
    runner = SliceRunner(
        manifest=args.manifest,
        out=args.out,
        scored_keys=args.scored_keys,
        replicates=int(meta.get("replicates", 2)),
        permit_uncertified=args.allow_uncertified_endpoint,
    )
    todo = [c for c in cands if not args.only or c.id in args.only]
    if not todo:
        print(f"no config matched --only {args.only}")
        return 2
    print(
        f"slice {args.manifest} · {len(runner.rows)} items · sha256 "
        f"{runner.manifest_sha256[:16]}… · {len(todo)} config(s)"
    )
    if args.dry_run:
        for cand in todo:
            kwargs = seam_kwargs(cand)  # raises if a declared seam does not exist
            print(
                f"  {cand.id:28s} verifier={cand.verifier} floors={list(cand.merge_floors)} "
                f"payload={cand.payload_variant or '-'} seams={sorted(kwargs)}"
            )
        print("--dry-run: nothing scored")
        return 0

    # The baseline goes first: every delta and every red flag is measured against it.
    for cand in sorted(todo, key=lambda c: (not c.baseline, c.id)):
        alive = runner.probe(cand)
        if not alive:
            print(
                f"! endpoints did not answer a 1-token probe — PAUSING before {cand.id}. "
                "Nothing is skipped: re-run the same command when the ingestion stack is up."
            )
            return 3
        print(f"> {cand.id} (endpoints alive: {alive})")
        journal = runner.run(cand)
        print(
            f"= {cand.id}: {journal['records']} records · coverage "
            f"{journal['coverage']} · +{journal['scored_keys_added']} scored pair_keys"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
