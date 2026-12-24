"""The candidate-fix test loop (session-41 design §2) — autonomous, structurally read-only.

Reads ``eval/candidates/session-41/candidates.toml``, scores each declared candidate
against the DEV half of the burned gold (plus the canary population), applies the
PRE-DECLARED disqualifiers and the pre-declared lexicographic ranking, and writes a
leaderboard. Nothing in here can change the plane: the objective is a *ranking + evidence
packet*, and certification happens elsewhere, on fresh gold.

Four structural guarantees, each pinned by a test:

1. **Cannot apply.** This module imports neither ``writeback`` nor ``qa_gate``, never
   constructs an engine, and has no apply flag. GPU scoring goes through
   ``run_campaign(packs_by_id=…, apply=False, engine=None)``, which *raises* if anyone ever
   passes ``apply=True`` with offline packs. Canaries are scored with ``score_canaries``
   only; ``darken_on_halt`` is never imported.
2. **Cannot touch the holdout by accident.** Every manifest and every gold dir the default
   path builds has ``holdout.keys`` filtered out. Scoring the holdout requires an explicit
   ``--finalist ID`` invocation, which appends to ``holdout-ledger.jsonl`` and refuses a
   second attempt on the same candidate or a third finalist in the sweep.
3. **Cannot measure a cached reply.** ``campaign.NO_CACHE`` is checked intact at startup and
   an explicit ``RuntimeError`` — not an assert, which ``python -O`` strips — stops the loop
   (OI-57 has silently invalidated measurements twice).
4. **Cannot move the rules after seeing a number.** Disqualifiers and rank terms are
   constants in this file, printed next to every row of the leaderboard.

Usage::

    python eval/tools/adjudication_candidate_loop.py --replay-only
    python eval/tools/adjudication_candidate_loop.py --only f1-m1-subset-narrow --force
    python eval/tools/adjudication_candidate_loop.py --finalist f6-m1-m2-stack
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import subprocess
import tomllib
from collections import Counter
from dataclasses import asdict, dataclass, field
from dataclasses import fields as dataclass_fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import adjudication_calibrate as CAL
import adjudication_replay as RP
import adjudication_verifier as VF
import candidate_floors as CF
from candidate_floors import resolve_floors

from km.claims.adjudication import campaign as _campaign
from km.claims.adjudication import canary as _canary
from km.claims.adjudication import packs as _packs
from km.claims.adjudication import verdict as V

DEFAULT_CANDIDATES = Path("eval/candidates/session-41/candidates.toml")
DEFAULT_OUT = Path("eval/reports/session-41/candidate-loop")
HOLDOUT_LEDGER = "holdout-ledger.jsonl"
SCORED_KEYS = "scored-keys.txt"

# --------------------------------------------------------------------------- pre-declared
#: Disqualifiers (design §2, "Auto-rank"). ANY one of these puts a candidate out, whatever
#: its headline numbers. They are hard CONSTRAINTS, not rank terms, because the cheap way
#: to reach zero false merges is to stop merging — and that failure re-floods the human
#: queue, which is the problem this plane exists to solve.
MIN_COVERAGE = 0.70
#: OWNER-RULED 2026-08-20 (replaces the absolute ``MAX_CANARY_MISSED_MERGES = 2``): the
#: missed-merges disqualifier is RELATIVE — a candidate is out only if it misses MORE
#: same-labelled canary merges than the BASELINE configuration (no floors, no verifier,
#: default thresholds) counts on the same records. Measured trigger: the absolute bar's
#: assumption (baseline ≈ 0) was false — the production prompt's own canary pass misses 3
#: (oi149-6d5414ab, oi149-20bbec90, bv2-001), so the old bar excluded the baseline itself
#: and charged candidates for misses they did not cause. Record:
#: eval/reports/session-41/candidate-loop/canary-rulings.md.
MISSED_MERGES_BAR = "relative-to-baseline (owner-ruled 2026-08-20)"

#: The one schema variant with a real src seam behind it (F3, plan amendment):
#: replicate_extra_fields=("distinction",) + decide_kwargs distinction_demote=True.
SCHEMA_DISTINCTION_FIELD = "distinction_field"

#: The PAYLOAD variants with a real src seam behind them (F2, session-42 plan §1):
#: ``packs.as_model_json`` discloses the computed ``name_relation`` inside the features
#: block. Named from ``packs`` so the loop and the seam can never disagree on the strings.
#: ``containment_v1`` is PROBE-REFUTED (``eval/reports/session-42/f2-probe/probe-f2.md``)
#: and stays wired only so its scored artifacts remain reproducible; ``plural_v1`` is
#: iteration 2, the clean channel alone.
PAYLOAD_CONTAINMENT_V1 = _packs.PAYLOAD_VARIANT_CONTAINMENT
PAYLOAD_PLURAL_V1 = _packs.PAYLOAD_VARIANT_PLURAL
SUPPORTED_PAYLOAD_VARIANTS = (PAYLOAD_CONTAINMENT_V1, PAYLOAD_PLURAL_V1)

#: Rank terms, in order. Printed with the leaderboard so nothing can move afterwards.
RANK_TERMS = (
    "1. dev claim-bearing false merges, ascending (target 0)",
    "2. confident-reject precision, descending",
    "3. overall confident agreement, descending",
    "4. coverage of scored overlaps, descending",
    "5. simpler candidate wins (replay before GPU; fewer components before more)",
)

#: A prompt token is CONTAMINATED if it appears in the gold surfaces of at most this many
#: pairs (a rare, pair-identifying fragment) and is not already in the production prompt.
CONTAMINATION_MAX_GOLD_PAIRS = 3
_TOKEN_RE = re.compile(r"[^\W\d_]{4,}", flags=re.UNICODE)


# --------------------------------------------------------------------------- spec model
@dataclass(frozen=True)
class Candidate:
    id: str
    family: str
    kind: str = "replay"
    status: str = "ready"
    rationale: str = ""
    merge_floors: tuple[str, ...] = ()
    merge_threshold: float = V.DEFAULT_MERGE_THRESHOLD
    reject_threshold: float = V.DEFAULT_REJECT_THRESHOLD
    base_stream: str = ""
    prompt_file: str = ""
    payload_variant: str = ""
    schema_variant: str = ""
    verifier: bool = False
    hypernym_prompt_file: str = ""
    #: D-IMPL-194 (a): tokens the contamination lint may ignore for THIS candidate —
    #: honored ONLY when ``lint_exemption_ruling`` names the recorded owner ruling.
    lint_exempt_tokens: tuple[str, ...] = ()
    lint_exemption_ruling: str = ""
    baseline: bool = False

    @property
    def components(self) -> int:
        # Every GPU lever counts toward the simplicity tiebreak (plan amendment A8).
        return (
            len(self.merge_floors)
            + bool(self.prompt_file)
            + bool(self.payload_variant)
            + bool(self.schema_variant)
            + bool(self.verifier)
            + bool(self.hypernym_prompt_file)
        )


@dataclass(frozen=True)
class Family:
    id: str
    budget: int
    rationale: str = ""
    kind: str = "replay"


@dataclass
class Spec:
    meta: dict[str, Any]
    families: list[Family]
    candidates: list[Candidate]

    def family(self, fid: str) -> Family | None:
        return next((f for f in self.families if f.id == fid), None)


def load_spec(path: Path) -> Spec:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    fams = [Family(**f) for f in data.get("family", [])]
    cands: list[Candidate] = []
    for row in data.get("candidate", []):
        row = dict(row)
        row["merge_floors"] = tuple(row.get("merge_floors") or ())
        row["lint_exempt_tokens"] = tuple(row.get("lint_exempt_tokens") or ())
        cands.append(Candidate(**row))
    ids = [c.id for c in cands]
    dupes = [i for i, n in Counter(ids).items() if n > 1]
    if dupes:
        raise ValueError(f"duplicate candidate id(s) {dupes} — a cursor cannot be ambiguous")
    known = {f.id for f in fams}
    orphans = sorted({c.family for c in cands} - known)
    if orphans:
        raise ValueError(
            f"candidate(s) declare undeclared famil(ies) {orphans}. A new family requires a "
            "committed declaration (id, rationale, budget) BEFORE its first score (§1 rule 1)."
        )
    return Spec(meta=dict(data.get("meta") or {}), families=fams, candidates=cands)


# --------------------------------------------------------------------------- metrics
@dataclass
class Metrics:
    overlaps: int = 0
    confident_scored: int = 0
    coverage: float = 0.0
    reject_precision: float = 0.0
    confident_rejects: int = 0
    agreement: float = 0.0
    false_merges: int = 0
    confident_merges: int = 0
    demoted_correct_merges: int = 0
    floor_fires: dict[str, int] = field(default_factory=dict)
    canary_status: str = "not_evaluated"
    canary_false_merges: int = 0
    canary_flips: int = 0
    canary_missed_merges: int = 0
    #: Labelled-SAME canaries a merge-side floor demoted to abstain (the floor's cost —
    #: invisible in ``missed_merges``, which only counts confident REJECTs).
    canary_demoted_same: int = 0
    unresolved: int = 0


@dataclass
class Outcome:
    candidate: Candidate
    metrics: Metrics
    disqualifiers: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def ok(self) -> bool:
        return not self.disqualifiers

    def rank_key(self) -> tuple:
        m = self.metrics
        return (
            m.false_merges,
            -m.reject_precision,
            -m.agreement,
            -m.coverage,
            0 if self.candidate.kind == "replay" else 1,
            self.candidate.components,
            self.candidate.id,
        )


def _floor_fires(stream: Path) -> dict[str, int]:
    """Merge-floor attributions carried on a written stream (``override``, M-namespace)."""
    fires: dict[str, int] = {}
    for rec in V.read_decisions(stream):
        label = rec.override
        if label and V.is_merge_floor_label(label):
            fires[label] = fires.get(label, 0) + 1
    return fires


def _demoted_same(records: list[V.DecisionRecord], canaries: list[Any]) -> int:
    """Labelled-SAME canaries a merge-side floor demoted — the floor's canary-side cost.

    NOT the same event as ``missed_merges`` (a confident REJECT on a same pair): a floored
    merge abstains, so it never shows up there, and a floor that quietly stops the plane
    closing true twins would otherwise read as a clean canary pass. This is the cheap error
    class, but "cheap" is a claim that needs a number next to it.
    """
    same = {c.canary_id for c in canaries if c.label == _canary.LABEL_SAME}
    return sum(
        1
        for r in records
        if r.item_id in same
        and (
            V.is_merge_floor_label(r.override)
            or (r.extra.get(RP.REPLAY_MARKER) or {}).get("merge_floor")
        )
    )


def _machine_by_key(gold_dir: Path, decisions: Path, *, mt: float, rt: float):
    gold = CAL.load_gold(gold_dir)
    recs = V.read_decisions(decisions)
    overlaps, unmatched, _ = CAL.build_overlaps(gold, recs, merge_threshold=mt, reject_threshold=rt)
    return gold, recs, overlaps, unmatched


def score_stream(
    gold_dir: Path,
    decisions: Path,
    *,
    merge_threshold: float,
    reject_threshold: float,
    baseline_correct_merges: set[str] | None = None,
) -> tuple[CAL.Scorecard, Metrics, set[str]]:
    """Score one decision stream with the UNCHANGED calibration scorer."""
    gold, recs, overlaps, unmatched = _machine_by_key(
        gold_dir, decisions, mt=merge_threshold, rt=reject_threshold
    )
    card = CAL.score(overlaps, merge_threshold=merge_threshold, reject_threshold=reject_threshold)
    card.unmatched_gold = unmatched
    card.threshold_curve = CAL.threshold_curve(
        overlaps, recs, gold, merge_threshold=merge_threshold
    )
    c = card.counts
    correct_merges = {
        o.pair_key for o in overlaps if o.machine == V.ACTION_MERGE and o.human == CAL.HUMAN_ACCEPT
    }
    m = Metrics(
        overlaps=int(c["overlaps"]),
        confident_scored=int(c["confident_scored"]),
        coverage=round(int(c["confident_scored"]) / int(c["overlaps"]), 4)
        if c["overlaps"]
        else 0.0,
        confident_rejects=int(c["confident_rejects"]),
        reject_precision=round(
            int(c["confident_reject_agreements"]) / int(c["confident_rejects"]), 4
        )
        if c["confident_rejects"]
        else 0.0,
        agreement=round(int(c["agreements"]) / int(c["confident_scored"]), 4)
        if c["confident_scored"]
        else 0.0,
        false_merges=int(c["claim_bearing_false_merges"]),
        confident_merges=int(c["confident_merges"]),
        demoted_correct_merges=len((baseline_correct_merges or set()) - correct_merges),
        unresolved=len(unmatched),
    )
    return card, m, correct_merges


# --------------------------------------------------------------------------- lints
def gold_surface_tokens(gold_dirs: list[Path]) -> dict[str, int]:
    """token -> number of gold PAIRS whose surfaces contain it (names, aliases, quotes)."""
    counts: Counter[str] = Counter()
    for d in gold_dirs:
        items = d / "items.jsonl"
        if not items.exists():
            continue
        for line in items.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("_header"):
                continue
            blob: list[str] = []
            for side in ("left", "right"):
                s = row.get(side) or {}
                blob.append(str(s.get("canonical_name") or ""))
                blob.append(str(s.get("description") or ""))
                for a in s.get("aliases") or ():
                    blob.append(a.get("alias", "") if isinstance(a, dict) else str(a))
                for cl in s.get("claims") or ():
                    blob.append(str(cl.get("quote") or ""))
            counts.update({t.casefold() for t in _TOKEN_RE.findall(" ".join(blob))})
    return dict(counts)


def contamination_lint(prompt_text: str, gold_tokens: dict[str, int]) -> list[str]:
    """Rare gold-surface tokens leaking into a candidate prompt (§1 rule 3).

    Tokens already present in the PRODUCTION prompt are exempt — a candidate is allowed to
    keep the vocabulary the deployed system already uses; what it may not do is quote the
    development set's own surfaces back at the model.
    """
    baseline = {t.casefold() for t in _TOKEN_RE.findall(_packs.MERGE_SYSTEM_PROMPT)}
    hits = []
    for tok in {t.casefold() for t in _TOKEN_RE.findall(prompt_text)}:
        n = gold_tokens.get(tok)
        if n is not None and n <= CONTAMINATION_MAX_GOLD_PAIRS and tok not in baseline:
            hits.append(tok)
    return sorted(hits)


# --------------------------------------------------------------------------- the serve door
def screen_candidate_cfg(
    hand_built: Any, *, permitted: bool, log: Any = print, live: Any = None
) -> Any:
    """OI-424 — carry the PRODUCTION serve-identity door onto a hand-built candidate config.

    The eval-side runners (this loop and ``adjudication_slice_run``) build their
    ``CampaignConfig`` by hand, and a hand-built config has ``certified_root == ""`` — which is
    ``screen_serve``'s "no door" (``campaign.py``). So these runners scored on the live plane
    with NO serve-identity check and their records carried NO engine-reported root: two runs on
    two different weights were indistinguishable by their own journals (the OI-424 finding,
    OI-421's family).

    This copies the door's four fields from the production reader (``CampaignConfig.load``:
    ``certified_root``, ``extraction_endpoints``, ``phase``) plus the explicit permission, and
    runs the SAME library door (:func:`km.claims.adjudication.campaign.screen_serve`):

    * every endpoint reports ``[adjudication].certified_root`` ⇒ proceeds, ``serve_certified``;
    * a KNOWN different root ⇒ REFUSES unless ``permitted`` (``--allow-uncertified-endpoint``),
      in which case the config carries the marker, its ``scoring_sha`` MOVES, and every record
      ``run_campaign`` journals says so;
    * an UNREADABLE or ambiguous root ⇒ REFUSES even when permitted (no bypass).

    The returned config carries the reading (``serve_roots``), which ``run_campaign`` stamps on
    every decision record and :meth:`CandidateLoop.score_canaries` stamps on the canary records.
    """
    live = live if live is not None else _campaign.CampaignConfig.load()
    carried = dataclasses.replace(
        hand_built,
        extraction_endpoints=tuple(live.extraction_endpoints),
        phase=str(live.phase),
        certified_root=str(live.certified_root),
        permit_uncertified=bool(permitted),
        uncertified_endpoint="",
        serve_certified=False,
    )
    if not carried.certified_root:
        # `load` always fills the field (falling back to DEFAULT_CERTIFIED_ROOT), so an empty
        # one here means the reader was bypassed — and an empty root IS "no door". Refuse
        # rather than silently score door-less again.
        raise ValueError(
            "refusing to score: the production config carries no [adjudication].certified_root, "
            "so the serve-identity door (OI-421/OI-424) would be silently absent"
        )
    return _campaign.screen_serve(carried, log=log)


def stamp_serve_records(records: list[Any], cfg: Any, *, endpoint: str) -> None:
    """Stamp config sha + alias + engine-reported root on records ``run_campaign`` never saw.

    The canary path (``canary.score_canaries``) journals decision records outside
    ``run_campaign``, so they would carry no root. Uses the plane's own stamp
    (``campaign._stamp_serve``) so the keys cannot drift from the campaign journal's.
    """
    res = _campaign.RunResult(campaign_id="", config_sha=cfg.scoring_sha())
    res.serve_roots = cfg.serve_roots_dict()
    res.endpoint_uncertified = bool(cfg.uncertified_endpoint)
    for rec in records:
        _campaign._stamp_serve(rec, res=res, endpoint=endpoint)


# --------------------------------------------------------------------------- seams
def seam_kwargs(cand: Candidate) -> dict[str, Any]:
    """The candidate's src-seam arguments: ``system_prompt`` + ``decide_kwargs``
    + ``replicate_extra_fields`` (F3 ``distinction_field``) + ``payload_variant``
    (F2 ``containment_v1``/``plural_v1``).

    This is where a GPU candidate stops being a description and becomes a run. A variant
    with no seam behind it RAISES rather than scoring as if it were applied — a candidate
    silently scored under the production configuration would enter the leaderboard as
    evidence about a change that never happened.

    Module-level and self-contained (it reads nothing off the loop) so the session-42
    slice runner drives the SAME seam resolution: two spellings of "what this candidate
    changes" is exactly how an arm gets scored without its delta.
    """
    supported: dict[str, tuple[str, ...]] = {
        "payload_variant": SUPPORTED_PAYLOAD_VARIANTS,
        "schema_variant": (SCHEMA_DISTINCTION_FIELD,),
    }
    unsupported = [
        name
        for name, value in (
            ("payload_variant", cand.payload_variant),
            ("schema_variant", cand.schema_variant),
        )
        if value and value not in supported[name]
    ]
    if unsupported:
        raise NotImplementedError(
            f"candidate {cand.id!r} declares {unsupported}, and no src seam exists for "
            "them yet (packs.build_prompt takes system_prompt= and payload_variant in "
            f"{list(SUPPORTED_PAYLOAD_VARIANTS)}; verdict.decide takes merge_floors= and "
            "distinction_demote=). Land the seam before scoring this row — a candidate "
            "scored without its delta is a lie in the leaderboard."
        )
    if cand.verifier and cand.schema_variant:
        raise NotImplementedError(
            f"candidate {cand.id!r} combines verifier with schema_variant — an "
            "untested composition; declare it as its own family attempt once one "
            "component has been scored alone (the F6 no-unscored-components rule)."
        )
    if cand.verifier and not cand.prompt_file:
        raise ValueError(
            f"candidate {cand.id!r} declares verifier=true with no prompt_file — the "
            "prompt file IS the second-pass interrogation prompt."
        )
    if cand.hypernym_prompt_file and not cand.verifier:
        raise ValueError(
            f"candidate {cand.id!r} declares hypernym_prompt_file without verifier=true — "
            "the hypernym question is a THIRD stage on merges the swap verifier confirmed "
            "(F7); it never runs alone."
        )
    if cand.lint_exempt_tokens and not cand.lint_exemption_ruling:
        raise ValueError(
            f"candidate {cand.id!r} declares lint_exempt_tokens with no "
            "lint_exemption_ruling — a lint exemption exists only as a RECORDED owner "
            "ruling (D-IMPL-194); an unreferenced exemption is a bypassed disqualifier."
        )
    kwargs: dict[str, Any] = {}
    decide_kwargs: dict[str, Any] = {}
    if cand.prompt_file and not cand.verifier:
        # A verifier candidate's prompt_file is the SECOND-pass interrogation prompt
        # (plan amendment MF-4): its FIRST pass runs the production system prompt, so
        # nothing is routed here — _gpu_run reads the file for the verify step.
        kwargs["system_prompt"] = Path(cand.prompt_file).read_text(encoding="utf-8")
    if cand.merge_floors:
        decide_kwargs["merge_floors"] = RP.seam_floors(cand.merge_floors)
    if cand.payload_variant in SUPPORTED_PAYLOAD_VARIANTS:
        # F2: the model payload discloses the computed name relation. The FIRST pass
        # (and the canary first pass) carry it; the F4 verifier's second pass does NOT
        # (plan amendment MF-4) — a merge minted under disclosure is confirmed without
        # it, which is what makes the second pass an independent presentation.
        kwargs["payload_variant"] = cand.payload_variant
    if cand.schema_variant == SCHEMA_DISTINCTION_FIELD:
        # F3: retain the model's 'distinction' reply key on every replicate and demote
        # any reconciled merge whose replicates named one (M4, abstain — never reject).
        kwargs["replicate_extra_fields"] = ("distinction",)
        decide_kwargs["distinction_demote"] = True
    if decide_kwargs:
        kwargs["decide_kwargs"] = decide_kwargs
    return kwargs


def append_scored_keys(path: Path, stream: Path) -> int:
    """Accumulate every scored pair_key into ``path`` (deduped). Returns how many are new.

    The certification draw takes this file as its exclusion set, so EVERY scoring path —
    the loop, the holdout, the session-42 slice runner — appends through this one
    function: a path that forgets to append is a pair the next draw can hand back as if
    it were fresh.
    """
    seen = set(path.read_text(encoding="utf-8").split()) if path.exists() else set()
    new = {r.pair_key for r in V.read_decisions(stream) if r.pair_key} - seen
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for k in sorted(new):
                fh.write(k + "\n")
    return len(new)


# --------------------------------------------------------------------------- the runner
class CandidateLoop:
    """Owns paths, the cursor, and the two scoring paths. Holds no DB handle, ever."""

    def __init__(
        self,
        spec: Spec,
        *,
        out_dir: Path,
        llm: Any = None,
        log=print,
        permit_uncertified: bool = False,
    ) -> None:
        if _campaign.NO_CACHE != {"cache": {"no-cache": True}}:
            # An explicit raise, not an assert: asserts vanish under ``python -O`` and this
            # guard is the difference between measuring a model and measuring a cache.
            raise RuntimeError(
                "campaign.NO_CACHE is not intact — a cached gateway reply would make every "
                "replicate and every A/B measure nothing (OI-57)"
            )
        self.spec = spec
        self.out = out_dir
        self.llm = llm
        self.log = log
        #: OI-424: ``--allow-uncertified-endpoint``. Permission to score on a serve reporting a
        #: KNOWN different root; it is RECORDED (moved sha on every record), never silent.
        self.permit_uncertified = bool(permit_uncertified)
        self.meta = spec.meta
        self.dev_gold = Path(self.meta["dev_gold"])
        self.dev_manifest = Path(self.meta["dev_manifest"])
        self.holdout_gold = Path(self.meta.get("holdout_gold", ""))
        #: One or MANY canary files: the boundary set (``canaries-boundary-v2.jsonl``) was
        #: authored precisely for the shapes that failed twice, and a canary disqualifier
        #: that never reads it is blind on the only class under test.
        raw_canaries = self.meta.get("canaries") or []
        if isinstance(raw_canaries, str):
            raw_canaries = [raw_canaries] if raw_canaries else []
        self.canary_paths = [Path(p) for p in raw_canaries]
        self.canary_stream = (
            Path(self.meta["canary_stream"]) if self.meta.get("canary_stream") else None
        )
        self.out.mkdir(parents=True, exist_ok=True)

    # -- candidate configuration -------------------------------------------
    def seam_kwargs(self, cand: Candidate) -> dict[str, Any]:
        """The candidate's src-seam arguments — see :func:`seam_kwargs`."""
        return seam_kwargs(cand)

    def canaries(self) -> list[Any]:
        out: list[Any] = []
        for p in self.canary_paths:
            if p.exists():
                out.extend(_canary.load_canaries(p))
        return out

    # -- guards ------------------------------------------------------------
    def holdout_keys(self) -> set[str]:
        path = self.holdout_gold / "holdout.keys"
        if not path.exists():
            return set()
        return {ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()}

    def dev_packs(self) -> dict[str, _packs.Pack]:
        """Offline packs for the DEV half only — holdout keys are filtered out here."""
        packs = RP.packs_by_pair_key(self.dev_manifest)
        blocked = self.holdout_keys()
        return {k: p for k, p in packs.items() if k not in blocked}

    def dev_records(self, stream: Path) -> list[V.DecisionRecord]:
        blocked = self.holdout_keys()
        return [r for r in V.read_decisions(stream) if r.pair_key not in blocked]

    # -- paths -------------------------------------------------------------
    def dir_for(self, cand: Candidate) -> Path:
        return self.out / cand.id

    def done(self, cand: Candidate) -> bool:
        return (self.dir_for(cand) / "scorecard.json").exists()

    def archive(self, cand: Candidate) -> Path:
        """Move a scored candidate's dir aside so ``--force`` REPLACES nothing silently."""
        cdir = self.dir_for(cand)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        dest = self.out / "_superseded" / f"{cand.id}-{stamp}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        cdir.rename(dest)
        return dest

    def write_note(self, cand: Candidate, note: str) -> None:
        """Persist a not-scored reason so the disk-built leaderboard can still show it."""
        cdir = self.dir_for(cand)
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "not-scored.json").write_text(
            json.dumps({"candidate": asdict(cand), "note": note}, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    # -- the leaderboard's source of truth: the artifacts on disk -----------
    def outcomes_on_disk(self) -> tuple[list[Outcome], Outcome | None]:
        """Every scorecard (and every persisted not-scored note) under the out dir."""
        outcomes: list[Outcome] = []
        baseline: Outcome | None = None
        for cdir in sorted(p for p in self.out.iterdir() if p.is_dir() and p.name != "_superseded"):
            card = cdir / "scorecard.json"
            note = cdir / "not-scored.json"
            if card.exists():
                data = json.loads(card.read_text(encoding="utf-8"))
                cand = Candidate(
                    **{
                        **data["candidate"],
                        "merge_floors": tuple(data["candidate"].get("merge_floors") or ()),
                    }
                )
                oc = Outcome(
                    cand,
                    Metrics(**data["metrics"]),
                    list(data.get("disqualifiers") or []),
                )
                outcomes.append(oc)
                if cand.baseline:
                    baseline = oc
            elif note.exists():
                data = json.loads(note.read_text(encoding="utf-8"))
                cand = Candidate(
                    **{
                        **data["candidate"],
                        "merge_floors": tuple(data["candidate"].get("merge_floors") or ()),
                    }
                )
                outcomes.append(Outcome(cand, Metrics(), note=data.get("note", "")))
        return outcomes, baseline

    def baseline_correct_merges(self) -> set[str] | None:
        """The baseline's correct confident merges, from its stream on disk (if scored)."""
        cand = next((c for c in self.spec.candidates if c.baseline), None)
        if cand is None:
            return None
        stream = self.dir_for(cand) / "decisions.jsonl"
        if not stream.exists():
            return None
        _card, _m, correct = score_stream(
            self.dev_gold,
            stream,
            merge_threshold=cand.merge_threshold,
            reject_threshold=cand.reject_threshold,
        )
        return correct

    def assert_within_budget(self, cand: Candidate) -> None:
        """Family attempt budgets, counted from the artifacts on disk (§1 rule 1).

        A budget that is only written down is not a budget. The baseline does not consume
        one — it is the denominator, not an attempt.
        """
        if cand.baseline:
            return
        fam = self.spec.family(cand.family)
        if fam is None:
            raise ValueError(f"candidate {cand.id!r} has undeclared family {cand.family!r}")
        by_id = {c.id: c for c in self.spec.candidates}
        spent = {
            p.name
            for p in self.out.iterdir()
            if p.is_dir()
            and (p / "scorecard.json").exists()
            and (c := by_id.get(p.name)) is not None
            and c.family == cand.family
            and not c.baseline
        }
        if cand.id not in spent and len(spent) >= fam.budget:
            raise PermissionError(
                f"family {fam.id} has spent its declared budget ({fam.budget} attempts: "
                f"{sorted(spent)}). No quiet top-ups — raise the budget in candidates.toml "
                "with a committed rationale, or stop the family."
            )

    # -- scoring paths -----------------------------------------------------
    def run_replay(self, cand: Candidate, cdir: Path) -> tuple[Path, dict[str, int], int]:
        if cand.verifier:
            raise NotImplementedError(
                f"candidate {cand.id!r}: verifier candidates are GPU-only — F4 demotions "
                "come from a second model pass and cannot be replayed (plan amendment MF-1)"
            )
        if cand.schema_variant and cand.schema_variant != SCHEMA_DISTINCTION_FIELD:
            raise NotImplementedError(
                f"candidate {cand.id!r} declares schema_variant {cand.schema_variant!r} "
                "with no seam behind it — a replay scored without its delta is a lie in "
                "the leaderboard."
            )
        if cand.payload_variant:
            raise NotImplementedError(
                f"candidate {cand.id!r}: payload variants are GPU-only — the payload is what "
                "the MODEL judged, and a replay re-decides journaled replicates without ever "
                "building one, so a replayed payload candidate would score its delta as if "
                "it had never been applied."
            )
        stream = Path(cand.base_stream or self.meta["base_stream"])
        cfg = RP.ReplayConfig(
            floors=tuple(resolve_floors(cand.merge_floors)),
            merge_threshold=cand.merge_threshold,
            reject_threshold=cand.reject_threshold,
            distinction_demote=cand.schema_variant == SCHEMA_DISTINCTION_FIELD,
        )
        res = RP.replay(self.dev_records(stream), self.dev_packs(), cfg)
        out = cdir / "decisions.jsonl"
        RP.write_stream(out, res.records)
        if res.unresolved:
            self.log(
                f"  ! {len(res.unresolved)} stream rows had no snapshot pack and were NOT "
                "scored (they will surface as unmatched gold, never as agreement)"
            )
        return out, res.floor_fires, len(res.unresolved)

    def campaign_cfg(self, cand: Candidate) -> Any:
        """The campaign config for a candidate: production endpoints, candidate thresholds —
        SCREENED by the production serve-identity door (OI-424, :func:`screen_candidate_cfg`)."""
        cfg = _campaign.CampaignConfig.load()
        hand_built = _campaign.CampaignConfig(
            enabled=False,
            merge_threshold=cand.merge_threshold,
            reject_threshold=cand.reject_threshold,
            replicates=cfg.replicates,
            residue_max_combined_claims=cfg.residue_max_combined_claims,
            batch_size=cfg.batch_size,
            endpoints=cfg.endpoints,
        )
        return screen_candidate_cfg(
            hand_built, permitted=self.permit_uncertified, log=self.log, live=cfg
        )

    def _gpu_run(
        self, cand: Candidate, *, manifest_path: Path, keys: set[str] | None, out: Path
    ) -> dict[str, int]:
        """One offline GPU scoring pass with the candidate's seams wired in.

        ``engine=None``, ``apply=False``, ``packs_by_id=`` — ``run_campaign`` refuses the
        seams alongside ``apply=True``, so this path is structurally score-only twice over.
        """
        from km.common.llm import LLMClient

        llm = self.llm or LLMClient()
        cfg = self.campaign_cfg(cand)
        packs = RP.packs_by_pair_key(manifest_path)
        if keys is not None:
            packs = {
                k: v for k, v in packs.items() if k in keys or _campaign.pack_pair_key(v) in keys
            }
        _header, rows = _campaign.read_manifest(manifest_path)
        wanted = [r for r in rows if (keys is None or r.pair_key in keys) and r.item_id in packs]
        by_id = {r.item_id: packs[r.item_id] for r in wanted}
        _campaign.run_campaign(
            None,
            campaign_id=f"loop-{cand.id}",
            manifest=wanted,
            cfg=cfg,
            log_path=out,
            llm=llm,
            apply=False,
            packs_by_id=by_id,
            log=self.log,
            **self.seam_kwargs(cand),
        )
        if cand.verifier:
            # F4 second pass, HERE so the finalist/holdout path inherits it (plan
            # amendment MF-3) — a holdout scored without the verifier would spend one of
            # two irreplaceable attempts on the wrong config. The pre-rewrite stream is
            # journaled first: verifier demotions are unreconstructible afterwards.
            records = V.read_decisions(out)
            if any((r.extra or {}).get(VF.VERIFIER_MARKER) for r in records):
                raise RuntimeError(
                    f"{out} already carries verifier markers — a previous run was "
                    f"interrupted after the rewrite; delete {cand.id}'s candidate dir and "
                    "re-run rather than double-verifying a rewritten stream (a second "
                    "verification roll can demote what the first confirmed)."
                )
            RP.write_stream(out.with_name(f"{out.stem}-firstpass.jsonl"), records)
            vres = VF.verify_confident_merges(
                llm,
                records,
                by_id,
                cfg,
                system_prompt=Path(cand.prompt_file).read_text(encoding="utf-8"),
                merge_threshold=cand.merge_threshold,
                reject_threshold=cand.reject_threshold,
                model=cfg.endpoints[0] if cfg.endpoints else "km-extract-1",
                log=self.log,
            )
            RP.write_stream(out, vres.rewritten_records)
            VF.write_journal(out.with_name(f"{out.stem}-verifier.jsonl"), vres.reask_journal)
        if cand.hypernym_prompt_file:
            # F7 THIRD stage (session-43, owner-ruled 2026-08-21): the containment-gated
            # hypernym question on merges that SURVIVED pass 1. Runs here so the
            # finalist/holdout path inherits it, exactly like the F4 block above.
            records = V.read_decisions(out)
            if any((r.extra or {}).get(VF.HYPERNYM_MARKER) for r in records):
                raise RuntimeError(
                    f"{out} already carries hypernym-pass markers — delete {cand.id}'s "
                    "candidate dir and re-run (no-resume rule; a second roll can demote "
                    "what the first confirmed)."
                )
            vres2 = VF.verify_confident_merges(
                llm,
                records,
                by_id,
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
            RP.write_stream(out, vres2.rewritten_records)
            VF.write_journal(out.with_name(f"{out.stem}-hypernym.jsonl"), vres2.reask_journal)
        return _floor_fires(out)

    def run_gpu(self, cand: Candidate, cdir: Path) -> tuple[Path, dict[str, int], int]:
        """Score a GPU candidate offline on the DEV half, holdout keys filtered out."""
        _header, rows = _campaign.read_manifest(self.dev_manifest)
        blocked = self.holdout_keys()
        dev_keys = {r.pair_key for r in rows if r.pair_key and r.pair_key not in blocked}
        out = cdir / "decisions.jsonl"
        fires = self._gpu_run(cand, manifest_path=self.dev_manifest, keys=dev_keys, out=out)
        return out, fires, 0

    def score_canaries(self, cand: Candidate, cdir: Path, *, gpu: bool) -> Metrics:
        """Canary evaluation. Returns a Metrics carrying ONLY the canary fields.

        With no journaled canary decision stream on disk a REPLAY candidate cannot be
        canary-evaluated at all (the raw replicates were never written), and this reports
        ``not_evaluated`` rather than a pass. An unmeasured disqualifier is not a satisfied
        disqualifier — that conflation is exactly what let s40b through.
        """
        m = Metrics()
        canaries = self.canaries()
        if gpu:
            if not canaries:
                m.canary_status = "not_evaluated"
                return m
            from km.common.llm import LLMClient

            llm = self.llm or LLMClient()
            cfg = self.campaign_cfg(cand)
            model = cfg.endpoints[0] if cfg.endpoints else "km-extract-1"
            res = _canary.score_canaries(
                llm,
                canaries,
                cfg=cfg,
                model=model,
                log=self.log,
                **self.seam_kwargs(cand),
            )
            # OI-424: canary records are journaled outside run_campaign — stamp them BEFORE any
            # rewrite (the verifier preserves `extra`) so every canary stream names its serve.
            stamp_serve_records(res.records, cfg, endpoint=model)
            if cand.verifier:
                # MF-2/MF-3: journal the PRE-rewrite records — a production-prompt,
                # production-PAYLOAD firstpass is the only canary stream eligible for
                # meta.canary_stream promotion (a payload-variant firstpass is marked
                # and replay() refuses it — F2 seam review SHOULD-FIX-2) — then verify,
                # recount every metric from the REWRITTEN records, and journal those
                # as the candidate's canary result.
                RP.write_stream(cdir / "canary-records-firstpass.jsonl", res.records)
                vres = VF.verify_confident_merges(
                    llm,
                    res.records,
                    {c.canary_id: c.as_pack() for c in canaries},
                    cfg,
                    system_prompt=Path(cand.prompt_file).read_text(encoding="utf-8"),
                    merge_threshold=cand.merge_threshold,
                    reject_threshold=cand.reject_threshold,
                    model=cfg.endpoints[0] if cfg.endpoints else "km-extract-1",
                    log=self.log,
                )
                VF.write_journal(cdir / "canary-verifier.jsonl", vres.reask_journal)
                rewritten = vres.rewritten_records
                if cand.hypernym_prompt_file:
                    # F7 review MUST-FIX 1: the canary result must score the SAME
                    # configuration as the dev block — the gated hypernym third stage
                    # runs on the canary stream too (its demotions feed
                    # canary_demoted_same; without it a surviving distinct-canary merge
                    # would DQ a candidate on a config it does not run).
                    vres2 = VF.verify_confident_merges(
                        llm,
                        rewritten,
                        {c.canary_id: c.as_pack() for c in canaries},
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
                    VF.write_journal(cdir / "canary-hypernym.jsonl", vres2.reask_journal)
                    rewritten = vres2.rewritten_records
                RP.write_stream(cdir / "canary-records.jsonl", rewritten)
                return self._canary_metrics_from_records(rewritten, canaries, cand)
            RP.write_stream(cdir / "canary-records.jsonl", res.records)
            m.canary_false_merges = len(res.false_merges)
            m.canary_flips = len(res.flips)
            m.canary_missed_merges = len(res.missed_merges)
            m.canary_demoted_same = _demoted_same(res.records, canaries)
            m.canary_status = "halt" if res.halt else "pass"
            return m
        if self.canary_stream is None or not self.canary_stream.exists() or not canaries:
            m.canary_status = "not_evaluated"
            return m
        cfg = RP.ReplayConfig(
            floors=tuple(resolve_floors(cand.merge_floors)),
            merge_threshold=cand.merge_threshold,
            reject_threshold=cand.reject_threshold,
            distinction_demote=cand.schema_variant == SCHEMA_DISTINCTION_FIELD,
        )
        packs = {c.canary_id: c.as_pack() for c in canaries}
        res = RP.replay(V.read_decisions(self.canary_stream), packs, cfg)
        RP.write_stream(cdir / "canary-records.jsonl", res.records)
        return self._canary_metrics_from_records(res.records, canaries, cand)

    def canary_missed_baseline(self, cand: Candidate, cdir: Path) -> int | None:
        """The baseline configuration's missed-merge count on the SAME records (the
        owner-ruled relative bar). Verifier candidates compare against their OWN
        first-pass journal (exact pairing — same roll); everything else against a bare
        baseline replay of the promoted canary stream. ``None`` = no comparator exists
        (pre-stream era) — the disqualifier then cannot fire, matching ``not_evaluated``
        semantics: an unmeasured comparator is not a passed one, and those candidates
        already carry the not_evaluated canary status."""
        canaries = self.canaries()
        if not canaries:
            return None
        baseline_cand = dataclasses.replace(
            cand,
            merge_threshold=V.DEFAULT_MERGE_THRESHOLD,
            reject_threshold=V.DEFAULT_REJECT_THRESHOLD,
        )
        if cand.kind == "gpu" and cand.verifier:
            fp = cdir / "canary-records-firstpass.jsonl"
            if not fp.exists():
                return None
            records = V.read_decisions(fp)
            return self._canary_metrics_from_records(
                records, canaries, baseline_cand
            ).canary_missed_merges
        if self.canary_stream is None or not self.canary_stream.exists():
            return None
        packs = {c.canary_id: c.as_pack() for c in canaries}
        res = RP.replay(V.read_decisions(self.canary_stream), packs, RP.ReplayConfig())
        return self._canary_metrics_from_records(
            res.records, canaries, baseline_cand
        ).canary_missed_merges

    def _canary_metrics_from_records(
        self, records: list[V.DecisionRecord], canaries: list[Any], cand: Candidate
    ) -> Metrics:
        """Canary metrics recomputed from a record stream (replay recipe, MF-3).

        The single counting path for every stream that was not scored live by
        ``canary.score_canaries`` — the replay branch and the verifier's rewritten
        records — so the two can never diverge on what a false merge or a flip is.
        """
        m = Metrics()
        labels = {c.canary_id: c.label for c in canaries}
        for rec in records:
            label = labels.get(rec.item_id)
            confident = V.confident_action(
                rec, merge_threshold=cand.merge_threshold, reject_threshold=cand.reject_threshold
            )
            if rec.replicate_flip:
                m.canary_flips += 1
            if label == _canary.LABEL_DISTINCT and confident == V.ACTION_MERGE:
                m.canary_false_merges += 1
            if label == _canary.LABEL_SAME and confident == V.ACTION_REJECT:
                m.canary_missed_merges += 1
        m.canary_demoted_same = _demoted_same(records, canaries)
        m.canary_status = "halt" if (m.canary_false_merges or m.canary_flips) else "pass"
        return m

    # -- one candidate -----------------------------------------------------
    def run_candidate(
        self, cand: Candidate, *, baseline_correct: set[str] | None, gold_tokens: dict[str, int]
    ) -> Outcome | None:
        self.assert_within_budget(cand)
        cdir = self.dir_for(cand)
        cdir.mkdir(parents=True, exist_ok=True)
        dq: list[str] = []

        # Review caf5403 SF-6 + MF-2: the hypernym prompt gets the SAME existence and
        # contamination-lint treatment as prompt_file — a pre-declared disqualifier
        # cannot be bypassed by arriving through a different candidate field.
        for pf in filter(None, (cand.prompt_file, cand.hypernym_prompt_file)):
            p = Path(pf)
            if not p.exists():
                note = f"PENDING: prompt file {p} does not exist"
                self.write_note(cand, note)
                return Outcome(cand, Metrics(), note=note)
        if cand.prompt_file or cand.hypernym_prompt_file:
            combined = "\n".join(
                Path(pf).read_text(encoding="utf-8")
                for pf in filter(None, (cand.prompt_file, cand.hypernym_prompt_file))
            )
            hits = contamination_lint(combined, gold_tokens)
            if hits and cand.lint_exempt_tokens and cand.lint_exemption_ruling:
                exempt = sorted(set(hits) & set(cand.lint_exempt_tokens))
                hits = [h for h in hits if h not in set(cand.lint_exempt_tokens)]
                if exempt:
                    self.log(
                        f"lint: {len(exempt)} hit(s) exempt per {cand.lint_exemption_ruling} "
                        f"({exempt[:6]}…) — residual hits: {len(hits)}"
                    )
            if hits:
                # Short-circuit BEFORE any GPU spend (review-2 advisory 1): the lint
                # disqualifier is pre-declared and a linted prompt can be fixed and
                # re-submitted — burning a full two-pass run to record an already-known
                # DQ is a dead loss. No scorecard is written, so no budget is spent —
                # mirroring the probe-refused path.
                note = f"DISQUALIFIED-BY-LINT (not scored): rare gold tokens in prompt {hits[:8]}"
                self.write_note(cand, note)
                return Outcome(cand, Metrics(), [note], note=note)

        if cand.kind == "replay":
            stream, fires, unresolved = self.run_replay(cand, cdir)
        elif cand.kind == "gpu":
            stream, fires, unresolved = self.run_gpu(cand, cdir)
        else:
            return Outcome(cand, Metrics(), note=f"unknown kind {cand.kind!r}")

        card, m, correct = score_stream(
            self.dev_gold,
            stream,
            merge_threshold=cand.merge_threshold,
            reject_threshold=cand.reject_threshold,
            baseline_correct_merges=baseline_correct,
        )
        m.floor_fires = fires
        m.unresolved = max(m.unresolved, unresolved)
        cm = self.score_canaries(cand, cdir, gpu=cand.kind == "gpu")
        # Copy EVERY canary field by name: the hand-listed version silently dropped
        # canary_demoted_same, i.e. a floor's canary-side cost read as zero.
        for fname in (f.name for f in dataclass_fields(Metrics) if f.name.startswith("canary_")):
            setattr(m, fname, getattr(cm, fname))

        if m.coverage < MIN_COVERAGE:
            dq.append(f"dev coverage {m.coverage:.3f} < {MIN_COVERAGE}")
        if m.canary_status == "halt":
            dq.append(
                f"canary halt: {m.canary_false_merges} confident merge(s) on labelled-distinct, "
                f"{m.canary_flips} replicate flip(s)"
            )
        if m.canary_status == "pass":
            base_missed = self.canary_missed_baseline(cand, cdir)
            if base_missed is not None and m.canary_missed_merges > base_missed:
                dq.append(
                    f"canary missed_merges {m.canary_missed_merges} > baseline {base_missed} "
                    "(relative bar, owner-ruled 2026-08-20)"
                )

        (cdir / "spec.json").write_text(
            json.dumps({**asdict(cand), "git_sha": _git_sha()}, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        (cdir / "scorecard.md").write_text(CAL.render_scorecard(card), encoding="utf-8")
        (cdir / "scorecard.json").write_text(
            json.dumps(
                {
                    "candidate": asdict(cand),
                    "metrics": asdict(m),
                    "disqualifiers": dq,
                    "stage1_passed": card.stage1_passed,
                    "counts": card.counts,
                    "by_stratum": card.by_stratum,
                    "scored_at": datetime.now(UTC).isoformat(),
                },
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (cdir / "not-scored.json").unlink(missing_ok=True)
        self._record_scored_keys(stream)
        return Outcome(cand, m, dq)

    def _record_scored_keys(self, stream: Path) -> None:
        """Accumulate every scored pair_key — the certification draw takes it as --exclude."""
        append_scored_keys(self.out / SCORED_KEYS, stream)

    # -- holdout (guarded) -------------------------------------------------
    def _holdout_manifest(self) -> Path:
        """A gold-draw manifest for the holdout half, from its own evidence snapshots."""
        path = self.out / "holdout-manifest.jsonl"
        items = self.holdout_gold / "items.jsonl"
        rows = [json.loads(x) for x in items.read_text(encoding="utf-8").splitlines() if x.strip()]
        with path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps({"_header": {"half": "holdout"}}, sort_keys=True) + "\n")
            for row in rows:
                if row.get("_header"):
                    continue
                row.pop("_non_durable", None)
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        return path

    def _assert_finalist_eligible(self, cand: Candidate) -> None:
        """A finalist must have EARNED the holdout: scored, clean, and canary-evaluated.

        The design says the holdout goes to finalists; prose does not stop a tired operator
        typing ``--finalist`` at a candidate that was never scored, was disqualified, or
        whose canary disqualifier is UNMEASURED. Each of those spends one of two irreplaceable
        attempts on a candidate that cannot be certified anyway.
        """
        card = self.dir_for(cand) / "scorecard.json"
        if not card.exists():
            raise PermissionError(
                f"{cand.id} has no scorecard — score it on dev before spending a holdout attempt"
            )
        data = json.loads(card.read_text(encoding="utf-8"))
        if data.get("disqualifiers"):
            raise PermissionError(
                f"{cand.id} is DISQUALIFIED ({data['disqualifiers']}) — a disqualified candidate "
                "cannot be certified, so the holdout attempt would buy nothing"
            )
        if (data.get("metrics") or {}).get("canary_status") != "pass":
            raise PermissionError(
                f"{cand.id} has canary_status "
                f"{(data.get('metrics') or {}).get('canary_status')!r} — an UNMEASURED canary "
                "disqualifier is not a satisfied one, and a finalist must have a green canary "
                "pass under its own configuration"
            )

    def score_holdout(self, cand: Candidate) -> dict[str, Any]:
        """Score the holdout ONCE for a finalist. Refuses without a clean ledger slot."""
        ledger = self.out / HOLDOUT_LEDGER
        entries = [
            json.loads(x)
            for x in (ledger.read_text(encoding="utf-8").splitlines() if ledger.exists() else [])
            if x.strip()
        ]
        if any(e.get("candidate_id") == cand.id for e in entries):
            raise PermissionError(
                f"{cand.id} already scored the holdout ({ledger}); a holdout scored twice is a "
                "development set"
            )
        if len(entries) >= 2:
            raise PermissionError(
                f"{len(entries)} finalists already scored the holdout this sweep (max 2, §1)"
            )
        self._assert_finalist_eligible(cand)
        keys = self.holdout_keys()
        cdir = self.dir_for(cand)
        cdir.mkdir(parents=True, exist_ok=True)
        out = cdir / "holdout-decisions.jsonl"

        if cand.kind == "gpu":
            # A GPU candidate's delta lives in the model call: replaying the s40b stream
            # would score the BASELINE's verdicts under the candidate's name and call it a
            # holdout pass. Run the candidate's own configuration over the holdout packs,
            # or refuse — never substitute a stream that answers a different question.
            manifest = self._holdout_manifest()
            try:
                self._gpu_run(cand, manifest_path=manifest, keys=keys, out=out)
            except RuntimeError as exc:  # endpoint probe failure inside run_campaign
                raise RuntimeError(
                    f"holdout scoring for GPU candidate {cand.id!r} needs the model plane and "
                    f"the endpoints did not answer ({exc}). The attempt is NOT spent: rerun "
                    "when the ingestion stack is up."
                ) from exc
        else:
            # The holdout's own evidence snapshots — the dev manifest deliberately has none
            # of these rows, and falling back to it would score an EMPTY holdout and report
            # it as a clean sheet.
            packs = RP.packs_by_pair_key(self.holdout_gold / "items.jsonl")
            if self.dev_manifest.exists():
                packs = {**RP.packs_by_pair_key(self.dev_manifest), **packs}
            recs = [
                r
                for r in V.read_decisions(Path(cand.base_stream or self.meta["base_stream"]))
                if r.pair_key in keys
            ]
            cfg = RP.ReplayConfig(
                floors=tuple(resolve_floors(cand.merge_floors)),
                merge_threshold=cand.merge_threshold,
                reject_threshold=cand.reject_threshold,
            )
            res = RP.replay(recs, packs, cfg)
            if not res.records:
                raise ValueError(
                    f"no holdout rows resolved for {cand.id} — refusing to burn the one attempt "
                    "on an empty scoring (an unmeasured holdout is not a passed holdout)"
                )
            RP.write_stream(out, res.records)
        card, m, _ = score_stream(
            self.holdout_gold,
            out,
            merge_threshold=cand.merge_threshold,
            reject_threshold=cand.reject_threshold,
        )
        (cdir / "holdout-scorecard.md").write_text(CAL.render_scorecard(card), encoding="utf-8")
        # Belt and braces on top of the split-time seeding: whatever this path scored is
        # certification-poisoned and must be in the exclude file.
        self._record_scored_keys(out)
        entry = {
            "candidate_id": cand.id,
            "scored_at": datetime.now(UTC).isoformat(),
            "git_sha": _git_sha(),
            "metrics": asdict(m),
            "attempt": len(entries) + 1,
        }
        with ledger.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry


def _git_sha() -> str:
    try:
        return subprocess.run(  # noqa: S603,S607 - fixed argv, no shell, repo-local
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:
        return ""


# --------------------------------------------------------------------------- leaderboard
def render_leaderboard(outcomes: list[Outcome], *, baseline: Outcome | None) -> str:
    # A candidate that was never scored has no numbers: ranking it on its zero-filled
    # Metrics would put "not run" at the top of a table ordered by false merges ascending.
    scored = [o for o in outcomes if not o.note and o.metrics.overlaps]
    ranked = sorted([o for o in scored if o.ok], key=lambda o: o.rank_key())
    out_rows = [o for o in scored if not o.ok]
    lines = [
        "# candidate loop — leaderboard (session 41)",
        "",
        "Objective is PRE-DECLARED and lexicographic; disqualifiers are hard constraints,",
        "not rank terms. Every rule is printed here so nothing can move after the fact.",
        "",
        "**Disqualifiers (any one → out):** canary halt (confident merge on labelled-distinct,",
        f"or any replicate flip); dev coverage < {MIN_COVERAGE}; canary missed_merges "
        "GREATER THAN the baseline configuration's count on the same records "
        "(relative bar, owner-ruled 2026-08-20 — the absolute ≤2 bar measured as "
        "excluding the baseline itself); gold-contamination lint failure.",
        "",
        "**Rank terms:**",
        "",
    ]
    lines += [f"{t}" for t in RANK_TERMS]
    lines += [
        "",
        "| # | candidate | family | kind | FM | reject prec | agreement | coverage | "
        "conf. merges | demoted correct merges | floor fires | canary |",
        "|---:|---|---|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]

    def _row(i: str, o: Outcome) -> str:
        m = o.metrics
        fires = ", ".join(f"{k}={v}" for k, v in sorted(m.floor_fires.items())) or "—"
        canary = m.canary_status
        if m.canary_status != "not_evaluated":
            canary += f" (missed {m.canary_missed_merges}, demoted-same {m.canary_demoted_same})"
        return (
            f"| {i} | `{o.candidate.id}` | {o.candidate.family} | {o.candidate.kind} | "
            f"{m.false_merges} | {m.reject_precision:.4f} | {m.agreement:.4f} | "
            f"{m.coverage:.4f} | {m.confident_merges} | {m.demoted_correct_merges} | {fires} | "
            f"{canary} |"
        )

    if baseline is not None:
        lines.append(_row("b", baseline))
    for i, o in enumerate(ranked, 1):
        if baseline is not None and o.candidate.id == baseline.candidate.id:
            continue
        lines.append(_row(str(i), o))
    if out_rows:
        lines += ["", "## Disqualified", "", "| candidate | reason |", "|---|---|"]
        for o in out_rows:
            lines.append(f"| `{o.candidate.id}` | {'; '.join(o.disqualifiers)} |")
    pending = [o for o in outcomes if o.note]
    if pending:
        lines += ["", "## Not scored", "", "| candidate | note |", "|---|---|"]
        for o in pending:
            lines.append(f"| `{o.candidate.id}` | {o.note} |")
    if any(o.metrics.canary_status == "not_evaluated" for o in outcomes):
        lines += [
            "",
            "> ⚠ **`canary: not_evaluated` is not a pass.** No journaled canary decision",
            "> stream exists on disk, so a REPLAY candidate cannot be canary-scored offline",
            "> (the raw replicates were never written). Those candidates carry an UNMEASURED",
            "> disqualifier and cannot become finalists until a canary stream is produced on",
            "> the GPU path.",
        ]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--candidates", type=Path, default=DEFAULT_CANDIDATES)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--only", action="append", default=[], help="candidate id(s) to run")
    ap.add_argument("--replay-only", action="store_true", help="skip GPU candidates")
    ap.add_argument(
        "--force", action="store_true", help="re-run candidates that already have a dir"
    )
    ap.add_argument(
        "--finalist",
        default="",
        help="score the HOLDOUT once for this candidate (ledgered; max 2 per sweep)",
    )
    ap.add_argument(
        "--allow-uncertified-endpoint",
        action="store_true",
        help="OI-424: score on a serve whose engine reports a KNOWN non-certified root; the "
        "config sha MOVES and every record says so (an unreadable root still refuses)",
    )
    args = ap.parse_args(argv)

    spec = load_spec(args.candidates)
    loop = CandidateLoop(spec, out_dir=args.out, permit_uncertified=args.allow_uncertified_endpoint)

    if args.finalist:
        cand = next((c for c in spec.candidates if c.id == args.finalist), None)
        if cand is None:
            print(f"no such candidate: {args.finalist}")
            return 2
        entry = loop.score_holdout(cand)
        print(json.dumps(entry, indent=2, sort_keys=True))
        return 0

    gold_tokens = gold_surface_tokens([loop.dev_gold, loop.holdout_gold])
    baseline_correct: set[str] | None = loop.baseline_correct_merges()

    # The baseline goes first: every delta column is measured against it.
    ordered = sorted(spec.candidates, key=lambda c: (not c.baseline, c.family, c.id))
    for cand in ordered:
        if args.only and cand.id not in args.only:
            continue
        if cand.status != "ready":
            loop.write_note(cand, f"declared `{cand.status}`")
            continue
        if cand.kind == "gpu" and args.replay_only:
            loop.write_note(cand, "skipped (--replay-only)")
            continue
        if loop.done(cand):
            if not args.force:
                # A CURSOR, not a comment: re-running a scored candidate re-spends GPU and
                # silently replaces a frozen artifact other numbers were compared against.
                print(f"= {cand.id}: already scored — skipping (cursor: {loop.dir_for(cand)})")
                continue
            archived = loop.archive(cand)
            print(f"! {cand.id}: --force, previous run archived to {archived}")
        print(f"> {cand.id} ({cand.family}, {cand.kind})")
        oc = loop.run_candidate(cand, baseline_correct=baseline_correct, gold_tokens=gold_tokens)
        if oc is None:
            continue
        if cand.baseline and oc.metrics.overlaps:
            baseline_correct = loop.baseline_correct_merges()

    # The leaderboard is rebuilt from EVERY scorecard on disk, not from this invocation's
    # outcomes: `--only one-candidate` must not clobber a full sweep's table down to one row.
    outcomes, baseline_outcome = loop.outcomes_on_disk()
    board = render_leaderboard(outcomes, baseline=baseline_outcome)
    (args.out / "leaderboard.md").write_text(board, encoding="utf-8")
    print(board)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
