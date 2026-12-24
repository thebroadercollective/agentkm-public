"""E6 Task 3 — the OI-144 scope probe RUNNER: production extraction path, k replicates,
cap-8 self-load per served engine.

The sitting this feeds is unrepeatable owner time, so the runner's job is to put the model
under the right load, record everything raw, and score off the file — never to hold a
measurement in memory.

Five decisions that are the measurement, not implementation detail:

* **ONE pool, replicate varying fastest `[M3]`.** All k × batches go into a single
  ``self_load`` pool of width ``8 × served extract engines``. Queuing replicate 3 behind
  replicates 1-2 would run it at the tail's lower concurrency, and nondeterminism is
  load-dependent (OI-69) — the symmetry number would then be comparing passes taken under
  different conditions.
* **Batch COMPOSITION is fixed across replicates by DEFAULT** (window 1's pre-registration).
  Production's ``_plan_batches`` rotates composition per pass, so the default UNDER-approximates
  production and ``load_note`` says so in every ``scored.json`` `[N4]`. Round 1b adds
  ``--rotate`` (plan §2.1 `[B3][V14]`), which rotates composition per replicate as a PURE
  function of (item set, ``--seed``, replicate index) `[W10]` and appends `ROTATE_NOTE` to the
  load note. ``--seed`` alone cannot do this: `build_batches` shuffles only the batch ORDER.
* **Every batch is STRATUM-HOMOGENEOUS (M1).** The plan groups items by
  ``(language, family)`` and slices 4-per-batch INSIDE each group, so no batch straddles two
  languages. Slicing a globally sorted list instead put an ``en/w2-anchor`` pair and a
  ``ru/control`` pair in one request — a cross-language batch is a different extraction
  condition, and it would be a condition only SOME items experienced.
* **The plan is a pure function of the item SET**: group, slice, then shuffle the batch ORDER
  with ``--seed`` (default 0), and record ``batch_plan_sha256``. Two arms that record the same
  sha saw the same batches; a ``--resume`` whose recorded plan sha differs from today's exits 4
  (M8). Under ``--rotate`` there is no single plan, so ``batch_plan_sha256`` is a sha over ALL
  k plans (`replicate_plan_sha256`) — k identical plans collapse to the legacy single-plan sha,
  so a window-1 run re-planned by this code records what window 1 recorded `[Y4]`.
* **``--rescore`` never calls a model `[F4]`.** It re-runs only the scorer over the existing
  ``raw.jsonl`` under the CURRENT overlay and stamps ``overlay_used_sha`` + ``raw_sha256``, so
  the incumbent (scored before the overlay was populated) and the candidates (scored after)
  are provably scored under the same instrument.

The anchor leg is a same-day W2 reading, never a historical comparison (design §1.3 Fable
F4): the pack's 10 ``w2-anchor`` items join ``eval/gold/extraction/passages.jsonl`` on
``source_doc == "ext-NNNN"`` and are scored with the shipped ``km.evalx.scoring.extraction``.
``anchor_delta`` appears ONLY when ``--against`` names the incumbent's scored file, is refused
when the two runs are not comparable (M3/m3), and is DIRECTIONAL — 10 passages is not a
decision-grade extraction reading (n1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from extract_engines import extract_alias_csv

from model_validator import PACK_DIR
from model_validator.arms import (
    ArmMissing,
    ArmRecord,
    bars_path_for,
    load_arm,
    overlay_path_for,
    stamp,
)
from model_validator.common import (
    DEFAULT_WINDOW,
    LOAD_NOTE,
    WINDOWS,
    RunPaths,
    body_expected_width,
    default_width,
    engine_identity,
    extract_batch,
    load_note,
    make_chunk,
    open_raw_log,
    placement,
    read_jsonl,
    self_load,
    served_extract_engines,
    sha256_file,
    stamp_width_basis,
    unresolved_failures,
    write_json,
)
from model_validator.scope_scorer import (
    DIRECTIONAL_FAMILY_N,
    canonical_scope,
    claim_quote,
    load_overlay,
    score_pack,
)

__all__ = [
    "GOLD_PASSAGES",
    "SCOPE_PACK",
    "anchor_delta",
    "batch_plan_sha256",
    "build_batches",
    "build_batches_for_replicate",
    "build_replicate_plans",
    "build_units",
    "check_against_comparable",
    "check_overlay_frozen",
    "check_resume_plan",
    "default_width",
    "discover_overlay",
    "identity_drift",
    "load_note",
    "load_pack",
    "pinned_directional_family_n",
    "require_arm",
    "resolve_overlay_path",
    "replicate_plan_sha256",
    "rescore",
    "run_scope",
    "score_anchor",
    "scope_load_note",
]

SCOPE_PACK = PACK_DIR / "oi144-scope"
#: Window 1's overlay FILENAME — kept for readers of the historical path only. It is NOT a
#: default: every overlay resolution goes through `resolve_overlay_path` (OI-294).
OVERLAY_FILE = "aliases-overlay.json"
GOLD_PASSAGES = PACK_DIR.parents[1] / "gold" / "extraction" / "passages.jsonl"

#: Production's batch size (`[extraction].batch_chunks_max`), pinned here because the probe
#: measures the production shape, not a convenient one.
BATCH_SIZE = 4

#: The family whose items anchor the probe to the re-validated W2 instrument (design §1.2).
ANCHOR_FAMILY = "w2-anchor"

#: The replicate the anchor HEADLINE reads. ONE pass, pinned: the anchor number is an
#: extraction F1 against W2 gold, and averaging or vote-counting k passes would make it a
#: different instrument from the suite it is anchoring to. Every replicate's reading is
#: reported alongside it as ``anchor_by_replicate`` (n1) so the spread is visible.
ANCHOR_REPLICATE = 0

#: n1: 10 W2 passages. §1.5's statistical-honesty rule applies to the anchor leg too.
ANCHOR_NOTE = (
    "same-day W2 reading; NEVER compared against a historical number (§1.3 F4). DIRECTIONAL: "
    "the anchor family is ~10 passages, below the n>=10-per-cell decision-grade line (§1.5), "
    "so anchor_delta is a regression TRIPWIRE, not an extraction verdict."
)


def _die(code: int, message: str) -> None:
    print(f"scope: {message}", file=sys.stderr)
    raise SystemExit(code)


# ------------------------------------------------------------------------- the pack


def load_pack(pack_dir: Path | str) -> tuple[list[dict], list[dict]]:
    """``(items, label rows)`` from ``pack.jsonl`` + ``labels-final.jsonl``."""
    d = Path(pack_dir)
    items = read_jsonl(d / "pack.jsonl")
    labels_path = d / "labels-final.jsonl"
    labels = read_jsonl(labels_path) if labels_path.exists() else []
    return items, labels


def _stratum(item: dict) -> tuple[str, str]:
    return (str(item.get("language") or ""), str(item.get("family") or ""))


def build_batches(items: list[dict], *, size: int = BATCH_SIZE, seed: int = 0) -> list[list[dict]]:
    """Group items by ``(language, family)``, slice ``size``-per-batch INSIDE each group, then
    shuffle the batch ORDER with ``seed``.

    M1: slicing a globally sorted list by 4 makes batches STRADDLE strata — a 2-item language
    group leaves two slots that the next language fills, so some items are extracted in a
    mixed-language request and others are not. Grouping first makes every batch homogeneous
    (the way a real document's batch is); shuffling the order stops every replicate from
    starting with the same stratum's work; sorting inside the group makes the plan a pure
    function of the item SET, so a ``--limit`` run and a full run produce comparable (and
    hashable) plans.
    """
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for item in items:
        groups[_stratum(item)].append(item)
    batches: list[list[dict]] = []
    for key in sorted(groups):
        ordered = sorted(groups[key], key=lambda i: str(i.get("item_id")))
        batches.extend(ordered[i : i + size] for i in range(0, len(ordered), size))
    random.Random(seed).shuffle(batches)
    return batches


def batch_plan_sha256(batches: list[list[dict]]) -> str:
    """sha256 over the plan's item ids — the record that two arms saw the same batches."""
    plan = [[str(i.get("item_id")) for i in batch] for batch in batches]
    return hashlib.sha256(
        json.dumps(plan, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _derived_seed(*parts: Any) -> int:
    """A seed that is a PURE function of its parts `[W10]`: no clock, no PID, no set iteration
    order. Every part is JSON-serialised with sorted keys, so the same inputs always hash the
    same way on any interpreter run."""
    payload = json.dumps(list(parts), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return int.from_bytes(hashlib.sha256(payload.encode("utf-8")).digest()[:8], "big")


def build_batches_for_replicate(
    items: list[dict], *, size: int = BATCH_SIZE, seed: int = 0, replicate: int = 0, rotate: bool
) -> list[list[dict]]:
    """One replicate's batch plan. ``rotate=False`` is `build_batches` verbatim `[Y4]`.

    `[B3][V14]` ``--seed`` ALONE cannot rotate composition: `build_batches` slices each
    ``(language, family)`` group deterministically and shuffles only the batch ORDER, so the
    composition is seed-invariant and every replicate extracts the same four items together.
    Production's ``_plan_batches`` rotates composition per pass, so a fixed-composition probe
    under-approximates production and metric B (`presence_stability`) reads a strictly easier
    condition than the one the model meets in the pipeline.

    ``rotate=True`` permutes the items INSIDE each stratum before slicing — batches stay
    stratum-homogeneous (M1: a cross-language batch is a different extraction condition, and
    would be one only some items experienced) — then shuffles the batch order. Both
    permutations are seeded from `_derived_seed` over (stratum, the stratum's item ids,
    ``seed``, ``replicate``), so the plan is a PURE function of (item set, seed, replicate index)
    `[W10]`. BOTH arms run the same ``--seed``; a second arm run under a different seed produces
    a different combined `replicate_plan_sha256` and the cross-arm check exits 4.
    """
    if not rotate:
        return build_batches(items, size=size, seed=seed)
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for item in items:
        groups[_stratum(item)].append(item)
    batches: list[list[dict]] = []
    for key in sorted(groups):
        ordered = sorted(groups[key], key=lambda i: str(i.get("item_id")))
        ids = [str(i.get("item_id")) for i in ordered]
        random.Random(_derived_seed("stratum", list(key), ids, seed, replicate)).shuffle(ordered)
        batches.extend(ordered[i : i + size] for i in range(0, len(ordered), size))
    all_ids = sorted(str(i.get("item_id")) for i in items)
    random.Random(_derived_seed("order", all_ids, seed, replicate)).shuffle(batches)
    return batches


def build_replicate_plans(
    items: list[dict], *, size: int = BATCH_SIZE, seed: int = 0, k: int = 3, rotate: bool = False
) -> list[list[list[dict]]]:
    """The k per-replicate batch plans, replicate index fastest-varying downstream."""
    return [
        build_batches_for_replicate(items, size=size, seed=seed, replicate=replicate, rotate=rotate)
        for replicate in range(max(int(k), 1))
    ]


def replicate_plan_sha256(plans: list[list[list[dict]]]) -> str:
    """``batch_plan_sha256`` over ALL k plans `[B3][V14]`.

    The cross-arm identity check (PREREG §0 item 7, exit 4) compares ONE sha, and with
    ``--rotate`` there is no longer one plan to hash — so this is the combined record and the
    check's semantics are unchanged (equal sha <=> both arms saw the same batches, in the same
    replicates).

    When the k plans are IDENTICAL (the no-rotate case, and the shape every window-1 arm ran)
    this returns the legacy single-plan sha byte-for-byte, so a w1 run re-planned by this code
    records the value w1 recorded and every w1 render stays unchanged `[Y4]`. The rotated form
    is domain-separated by its wrapper, so it can never collide with a single-plan sha.
    """
    ids = [[[str(i.get("item_id")) for i in batch] for batch in plan] for plan in plans]
    if not ids:
        return hashlib.sha256(b"[]").hexdigest()
    if all(plan == ids[0] for plan in ids):
        return batch_plan_sha256(plans[0])
    body = {"kind": "replicate-plans", "plans": ids}
    return hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


#: `common.LOAD_NOTE` ends "batch composition fixed across replicates, production rotates it";
#: with ``--rotate`` that sentence is FALSE, and the load note is printed beside every symmetry
#: and presence number. `common.py` belongs to another lane, so the correction is appended here.
ROTATE_NOTE = (
    " — CORRECTION for this run: --rotate is ON, so batch COMPOSITION was rotated per "
    "replicate (a pure function of item set + --seed + replicate index), which is production's "
    "condition; presence/symmetry readings from a fixed-composition run are NOT on this scale"
)


def scope_load_note(width: int, served: int, *, rotate: bool, expected: int | None = None) -> str:
    """`common.load_note` plus the `--rotate` correction when it applies `[N4][V14]`.

    ``expected`` rides through to `common.load_note` (OI-434): full self-load is the served
    engines' dispatcher cap SUM, which stopped being ``8 x served`` on the tensor-parallel
    serve. Omitted, the pre-registered product stands.
    """
    return load_note(int(width), int(served), expected=expected) + (ROTATE_NOTE if rotate else "")


def build_units(*, n_batches: int, k: int) -> list[tuple[int, int]]:
    """``[(replicate, batch_index)]`` with the REPLICATE varying fastest `[M3]`."""
    return [(r, b) for b in range(n_batches) for r in range(k)]


def require_arm(paths: RunPaths) -> ArmRecord:
    """`load_arm`, or exit 3 `[N-2a]`. Only tier 0 is exempt."""
    try:
        return load_arm(paths)
    except ArmMissing as exc:
        _die(3, str(exc))
        raise  # unreachable; keeps the return type honest


def resolve_overlay_path(window: str, overlay: str | Path | None = None) -> Path:
    """The overlay the scope probe scores under: explicit ``--overlay``, else the WINDOW's.

    `[B1]`: the default used to be ``<pack>/aliases-overlay.json`` — a pack-directory constant
    that predates the per-window bars/overlay map. Window 1's file lives at exactly that path,
    so once round 1b existed a ``--window w1b-ingestion`` run silently scored under window 1's
    populated overlay (session 73: the 1b incumbent had to be re-scored). ``arm-register`` and
    the scorecard already resolve the canonical overlay through ``bars.overlay_rel``; this is
    the same resolution, so all three agree on which instrument a window is measured with.

    An explicit path still wins — it exists for non-canonical copies, and the canonicality
    refusals live where they belong (`check_overlay_frozen` here, `is_canonical` at
    registration and in the scorecard).
    """
    return Path(overlay) if overlay else overlay_path_for(window)


def check_overlay_frozen(arm: ArmRecord, overlay_path: Path) -> None:
    """A CANDIDATE must be scored under the overlay its arm record froze `[N-5][F5]`.

    The incumbent registers before the pin exists, so a ``None`` recorded sha is expected and
    is not a mismatch (F3).
    """
    if not arm.is_candidate or arm.overlay_sha256 is None:
        return
    if not Path(overlay_path).exists():
        _die(4, f"the frozen overlay {overlay_path} does not exist")
    actual = sha256_file(overlay_path)
    if actual != arm.overlay_sha256:
        _die(
            4,
            f"overlay sha mismatch for candidate {arm.arm!r}: {overlay_path} is {actual}, the "
            f"arm record froze {arm.overlay_sha256}. Both arms must be scored under the SAME "
            "overlay — re-score the incumbent instead of moving the instrument.",
        )


def identity_drift(before: dict | None, after: dict | None) -> dict:
    """m4: aliases whose served identity moved between arm-register and the end of the run.

    A candidate re-served mid-sitting (a different quantization, a different
    ``max_model_len``) silently makes the k replicates two different measurements. The runner
    cannot stop that from happening; it can refuse to let it go unrecorded.
    """
    before = before or {}
    after = after or {}
    drift: dict[str, dict] = {}
    for alias in sorted(set(before) | set(after)):
        a, b = before.get(alias), after.get(alias)
        fields = {}
        for field in ("weights", "max_model_len", "served"):
            av = (a or {}).get(field) if isinstance(a, dict) else None
            bv = (b or {}).get(field) if isinstance(b, dict) else None
            if av != bv:
                fields[field] = {"registered": av, "at_run": bv}
        if (a is None) != (b is None) or fields:
            drift[alias] = fields or {"presence": {"registered": a, "at_run": b}}
    return drift


# ------------------------------------------------------------------ the resume plan


def _plan_row(
    *,
    plan_sha: str,
    k: int,
    limit: int | None,
    n_batches: int,
    width: int,
    size: int,
    seed: int = 0,
    rotate: bool = False,
    plan_shas: list[str] | None = None,
    batch_plans: list[list[list[str]]] | None = None,
) -> dict:
    """The ``kind:"plan"`` row `[B3][V14]`.

    ``batch_plans`` is the per-replicate plan LIST the plan §2.1 (iii) asks for: for each
    replicate, for each batch INDEX, the item ids that batch held. The digests
    (``batch_plan_shas``) cannot be inverted, and the scorer NEEDS the composition: under
    ``--rotate`` the same ``bNN`` names DIFFERENT items in different replicates, so an R8
    failed slot can only be resolved to its items through this list (fold round 1,
    `R8-under-rotate`). A window-1 ``plan`` row carries no such key and is read as legacy.
    """
    return {
        "kind": "plan",
        "batch_plan_sha256": plan_sha,
        "k": int(k),
        "limit": limit,
        "n_batches": int(n_batches),
        "width": int(width),
        "batch_size": int(size),
        # Round 1b `[B3][V14]`: what the plan was rotated FROM, recorded per replicate so a
        # reader can see the composition each pass actually ran, not just its digest.
        "seed": int(seed),
        "rotate": bool(rotate),
        "batch_plan_shas": list(plan_shas or []),
        "batch_plans": [[list(b) for b in plan] for plan in (batch_plans or [])],
    }


def check_resume_plan(rows: list[dict], plan: dict) -> None:
    """M8: a ``--resume`` must continue the SAME plan, or it is a different measurement.

    Without this, resuming after a ``--limit`` change (or a pack edit) silently mixes units
    taken under two batch plans into one ``raw.jsonl`` and one symmetry number. Exit 4.

    The plan is recorded as its own ``kind:"plan"`` row rather than inside the header row:
    ``common.open_raw_log`` owns the header's shape (Task 1) and this lane does not edit it.
    """
    recorded = next((r for r in rows if r.get("kind") == "plan"), None)
    if recorded is None:
        _die(
            4,
            "this raw.jsonl carries no kind:'plan' row, so the batch plan it was written "
            "under cannot be verified. Resuming would mix two plans into one measurement — "
            "finish the run in a fresh --run-root, or --rescore this one.",
        )
        return
    # `seed`/`rotate` are round-1b keys: a window-1 `plan` row carries neither, and its run was
    # by construction seed 0 / no rotation, so an ABSENT key reads as that legacy default
    # rather than as a mismatch — resuming a w1 run must keep working `[Y4]`.
    legacy = {"seed": 0, "rotate": False}
    diffs = {
        key: (recorded.get(key, legacy.get(key)), plan[key])
        for key in ("batch_plan_sha256", "k", "limit", "n_batches", "seed", "rotate")
        if recorded.get(key, legacy.get(key)) != plan[key]
    }
    if diffs:
        _die(
            4,
            "--resume plan mismatch (recorded -> requested): "
            + "; ".join(f"{k}: {v[0]!r} -> {v[1]!r}" for k, v in sorted(diffs.items()))
            + ". The recorded units were taken under a different plan.",
        )


# ------------------------------------------------------------------ the --against gate


def _against_path(against: Path | str) -> Path:
    p = Path(against)
    return p / "scored.json" if p.is_dir() else p


def check_against_comparable(body: dict, meta: dict, path: Path) -> None:
    """m3: ``--against`` compares two arms, so it must first prove they are comparable.

    ``batch_plan_sha256`` (same batches), ``k`` (same replicate count) and
    ``overlay_used_sha`` (same scoring instrument, `[F4]`/`[N-5]`) must agree. A missing key
    on either side is a MISMATCH, not a pass: an incumbent that was never re-scored under the
    pinned overlay is exactly the case this refuses.
    """
    diffs = {
        key: (body.get(key, "<absent>"), meta.get(key, "<absent>"))
        for key in ("batch_plan_sha256", "k", "overlay_used_sha")
        if body.get(key, "<absent>") != meta.get(key, "<absent>")
    }
    if diffs:
        _die(
            4,
            f"--against {path} is not comparable with this run (theirs -> ours): "
            + "; ".join(f"{k}: {v[0]!r} -> {v[1]!r}" for k, v in sorted(diffs.items()))
            + ". Re-score the other arm under the same overlay/plan before reading a delta.",
        )


# ------------------------------------------------------------------------ anchor leg


def _anchor_items(items: list[dict], gold_by_id: dict[str, dict]) -> list[dict]:
    return [
        i
        for i in items
        if i.get("family") == ANCHOR_FAMILY and str(i.get("source_doc")) in gold_by_id
    ]


def _score_anchor_replicate(
    anchors: list[dict], raw_rows: list[dict], gold_by_id: dict[str, dict], replicate: int
) -> dict:
    from km.evalx.adapters import ExtractionPrediction
    from km.evalx.adapters_live_claims import _to_claims
    from km.evalx.goldset import ExtractionPassage
    from km.evalx.scoring.extraction import score_extraction

    claims_by_item: dict[str, list[dict]] = {str(i["item_id"]): [] for i in anchors}
    offsets: dict[str, int] = {}
    for row in raw_rows:
        if row.get("kind") != "extract" or int(row.get("replicate", -1)) != replicate:
            continue
        offsets.update({str(k): int(v) for k, v in (row.get("item_offsets") or {}).items()})
        for claim in row.get("claims") or []:
            item_id = str(claim.get("_item_id") or "")
            if item_id in claims_by_item:
                claims_by_item[item_id].append(claim)

    dropped = 0
    passages: list[ExtractionPassage] = []
    preds: dict[str, ExtractionPrediction] = {}
    for item in anchors:
        item_id = str(item["item_id"])
        gold_id = str(item["source_doc"])
        passages.append(ExtractionPassage(**gold_by_id[gold_id]))
        base = offsets.get(item_id, 0)
        rebased: list[dict] = []
        for claim in claims_by_item[item_id]:
            start = int(claim.get("char_start", 0)) - base
            end = int(claim.get("char_end", 0)) - base
            if start < 0 or end <= start:
                dropped += 1
                continue
            rebased.append(dict(claim, char_start=start, char_end=end))
        preds[gold_id] = ExtractionPrediction(entities=[], relations=[], claims=_to_claims(rebased))

    scores = score_extraction(passages, preds)
    return {
        "anchor_score": scores.metrics.get("f1"),
        "metrics": dict(scores.metrics),
        "n_passages": len(passages),
        "replicate": replicate,
        "claims_dropped_off_passage": dropped,
    }


def score_anchor(items: list[dict], raw_rows: list[dict], gold_path: Path | str) -> dict:
    """Score the ``w2-anchor`` items with the shipped extraction scorer.

    Claims carry CANONICAL offsets into the batch canon; the gold's spans are passage-local,
    so each claim is rebased by the item's ``char_start`` (recorded per row as
    ``item_offsets``). A claim whose rebased span would be negative is dropped and counted —
    never silently shifted.

    n1: the HEADLINE is replicate ``ANCHOR_REPLICATE``, and every replicate present in the log
    is reported in ``anchor_by_replicate`` so a reader can see whether the anchor number is
    stable across the k passes before treating a delta as signal.
    """
    gold_by_id = {row["id"]: row for row in read_jsonl(gold_path)}
    anchors = _anchor_items(items, gold_by_id)
    if not anchors:
        return {
            "anchor_score": None,
            "n_passages": 0,
            "note": "no w2-anchor item joined the gold",
            "anchor_by_replicate": {},
        }

    replicates = sorted(
        {int(r.get("replicate", 0)) for r in raw_rows if r.get("kind") == "extract"}
    )
    by_replicate = {
        str(r): _score_anchor_replicate(anchors, raw_rows, gold_by_id, r)["anchor_score"]
        for r in replicates
    }
    head = _score_anchor_replicate(anchors, raw_rows, gold_by_id, ANCHOR_REPLICATE)
    head["anchor_by_replicate"] = by_replicate
    head["note"] = ANCHOR_NOTE
    return head


def anchor_delta(
    score: float | None, against: Path | str | None, *, meta: dict | None = None
) -> float | None:
    """``candidate − incumbent`` anchor score, or None when ``--against`` is absent.

    DIRECTIONAL (n1): ~10 passages. When ``meta`` is given the two runs must first prove
    comparable (m3) — that check runs even when this arm has no anchor score of its own.
    """
    if against is None:
        return None
    p = _against_path(against)
    if not p.exists():
        _die(4, f"--against {p} does not exist")
    body = json.loads(p.read_text(encoding="utf-8"))
    if meta is not None:
        check_against_comparable(body, meta, p)
    if score is None:
        return None
    other = (body.get("anchor") or {}).get("anchor_score")
    if other is None:
        _die(4, f"--against {p} carries no anchor.anchor_score")
    return float(score) - float(other)


# ------------------------------------------------------------- the overlay discovery


def discover_overlay(raw_rows: list[dict], overlay: dict[str, str] | None = None) -> dict:
    """M7: the unmappable-key table, WITHOUT scoring anything.

    An overlay pinned from the incumbent's keys alone is biased against every candidate: a
    candidate that emits a genuine alias the incumbent never used scores those values as
    misses through no fault of its own. The pin itself stays the controller's act (L8
    pre-registers the disposition), but the evidence it needs — which keys THIS arm emitted
    that no mapping covers, with example values — has to be readable per arm, before the pin.
    """
    counters: dict = {}
    keys: dict[str, list[dict]] = defaultdict(list)
    for row in raw_rows:
        if row.get("kind") != "extract" or row.get("error"):
            continue
        for claim in row.get("claims") or []:
            _canonical, unmappable = canonical_scope(claim.get("scope"), overlay or {}, counters)
            scope = claim.get("scope") or {}
            for key in unmappable:
                value = next(
                    (v for k, v in scope.items() if str(k).strip().casefold() == key), None
                )
                keys[key].append(
                    {
                        "item_id": str(claim.get("_item_id") or ""),
                        "value": value,
                        "quote": claim_quote(claim)[:80],
                    }
                )
    return {
        "unmappable_keys": {k: len(v) for k, v in sorted(keys.items())},
        "examples": {k: v[:3] for k, v in sorted(keys.items())},
        "scope_keys_dropped": counters.get("scope_keys_dropped", 0),
        "note": (
            "candidate-only keys are NOT evidence of a bad model — they are overlay input. "
            "The disposition (which of these are genuine aliases of a SCOPE_KEYS member) is "
            "pre-registered by the controller before any candidate is scored [N-5]."
        ),
    }


def pinned_directional_family_n(
    bars_path: Path | str | None = None, *, window: str = DEFAULT_WINDOW
) -> int:
    """`[scope].directional_family_n` from ``window``'s bars file, or the fallback `M10`.

    The scorer takes the cut-off as an argument and defaults to `DIRECTIONAL_FAMILY_N`, but
    the AUTHORITY is the pinned bar — and neither `run_scope` nor `rescore` was passing it, so
    a bars file that moved the cut-off would have been scored under the fallback while the
    scorecard's equality check compared the two and refused. The read is DEFENSIVE, exactly as
    `resolve_min_decode_tps` is: the bars file may not exist yet in a dry run, and anything
    unreadable or non-integral falls back rather than taking the probe down. The scorecard's
    equality check is what turns a genuine mismatch into a refusal.
    """
    import tomllib

    # `[B1]`: per window — reading window 1's frozen file while running 1b would score the
    # directional cut-off against the wrong pre-registration.
    bars_path = Path(bars_path) if bars_path is not None else bars_path_for(window)
    try:
        with Path(bars_path).open("rb") as fh:
            section = tomllib.load(fh).get("scope")
        raw = section.get("directional_family_n") if isinstance(section, dict) else None
        if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
            return int(raw)
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        pass
    return int(DIRECTIONAL_FAMILY_N)


# --------------------------------------------------------------------------- the run


def _score(
    items: list[dict],
    labels: list[dict],
    raw_rows: list[dict],
    *,
    k: int,
    overlay: dict[str, str],
    against: Path | str | None,
    meta: dict | None = None,
    directional_family_n: int | None = None,
) -> dict:
    scored = score_pack(
        items,
        labels,
        raw_rows,
        k=k,
        overlay=overlay,
        **({} if directional_family_n is None else {"directional_family_n": directional_family_n}),
    )
    anchor = score_anchor(items, raw_rows, GOLD_PASSAGES)
    delta = anchor_delta(anchor.get("anchor_score"), against, meta=meta)
    scored["anchor"] = anchor
    scored["anchor_score"] = anchor.get("anchor_score")
    if delta is not None:
        scored["anchor_delta"] = delta
        scored["anchor_delta_note"] = ANCHOR_NOTE
    # Round 1b reads the anchor as `anchor.delta` (a REPORTED tripwire, never a rating term,
    # `[V12][W1]`); the flat `anchor_delta` stays exactly where schema-1 readers expect it.
    # `tripped` is deliberately NOT computed here: the tripwire's bound lives in the bars
    # file, and a second copy of it in the scorer is a second source of truth.
    anchor["delta"] = delta
    return scored


def run_scope(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    pack_dir: Path | str = SCOPE_PACK,
    k: int = 3,
    width: int = 8,
    limit: int | None = None,
    resume: bool = False,
    overlay: dict[str, str] | None = None,
    overlay_path: Path | None = None,
    against: Path | str | None = None,
    aliases: list[str] | None = None,
    dispatch_url: str | None = None,
    identity: dict | None = None,
    placement_value: str | None = None,
    arm_identity: dict | None = None,
    seed: int = 0,
    rotate: bool = False,
) -> dict:
    """Run the probe and return the scored body (unstamped, UNWRITTEN).

    ``overlay`` is the alias overlay to score under; ``overlay_path`` is only used to record
    which file it came from and to stamp ``overlay_used_sha``. Neither stamping nor writing
    ``scored.json`` happens here (m8): the CLI writes the file ONCE, after stamping, so there
    is never a moment where an unstamped body is on disk under the same name.
    """
    items, labels = load_pack(pack_dir)
    if limit:
        items = sorted(items, key=lambda i: str(i.get("item_id")))[:limit]
    plans = build_replicate_plans(items, size=BATCH_SIZE, seed=seed, k=k, rotate=rotate)
    plan_sha = replicate_plan_sha256(plans)
    plan_shas = [batch_plan_sha256(p) for p in plans]
    n_batches = len(plans[0])
    aliases = list(aliases or [])
    overlay = dict(overlay or {})
    plan = _plan_row(
        plan_sha=plan_sha,
        k=k,
        limit=limit,
        n_batches=n_batches,
        width=int(width),
        size=BATCH_SIZE,
        seed=seed,
        rotate=rotate,
        plan_shas=plan_shas,
        batch_plans=[[[str(i["item_id"]) for i in batch] for batch in plan] for plan in plans],
    )

    # The raw log is the FROZEN record, and `common.LOAD_NOTE`'s last clause ("batch
    # composition fixed across replicates") is false under `--rotate`; the correction has to
    # be in the header, not only in `scored.json` (fold round 1, `raw-log-header-note`).
    log = open_raw_log(
        paths.tier("scope"),
        probe="e6-scope",
        endpoints=aliases,
        resume=resume,
        load_note=LOAD_NOTE + (ROTATE_NOTE if rotate else ""),
    )
    if resume:
        check_resume_plan(log.rows, plan)  # M8
    elif not any(r.get("kind") == "plan" for r in log.rows):
        log.append(dict(plan))
    units = build_units(n_batches=n_batches, k=k)

    def work(unit: tuple[int, int]) -> dict:
        replicate, batch_index = unit
        # Round 1b: the batch is the one THIS replicate's plan names. Without `--rotate` every
        # plan is the same list, so this is the pre-1b behaviour exactly.
        batch = plans[replicate][batch_index]
        # FRESH chunk dicts per unit: `build_batch_canon` rewrites char_start/char_end in
        # place, and two pool threads sharing one dict would corrupt each other's grounding.
        chunks = [
            make_chunk(str(i["item_id"]), str(i.get("text") or ""), str(i.get("language") or "en"))
            for i in batch
        ]
        claims, meta = extract_batch(client, cfg, chunks)
        endpoints = meta.get("endpoints") or []
        return {
            "kind": "extract",
            "replicate": replicate,
            "batch_id": f"b{batch_index:02d}",
            "item_ids": [str(i["item_id"]) for i in batch],
            "item_offsets": {str(c["item_id"]): int(c["char_start"]) for c in chunks},
            "claims": claims,
            "endpoint": (endpoints[0] or {}).get("endpoint") if endpoints else None,
            "endpoints": endpoints,
            "usage": meta.get("last_usage"),
            "wall_s": meta.get("wall_s"),
            "counters": meta.get("counters"),
            "request_shape": meta.get("request_shape"),
        }

    self_load(
        units,
        work,
        width=int(width),
        log=log,
        unit_id=lambda u: f"r{u[0]}/b{u[1]:02d}",
    )

    ident = identity if identity is not None else engine_identity(dispatch_url)
    place = placement_value if placement_value is not None else placement(dispatch_url)
    served = served_extract_engines(ident, aliases)
    overlay_sha = (
        sha256_file(overlay_path) if overlay_path and Path(overlay_path).exists() else None
    )
    scored = _score(
        items,
        labels,
        log.rows,
        k=k,
        overlay=overlay,
        against=against,
        meta={"batch_plan_sha256": plan_sha, "k": k, "overlay_used_sha": overlay_sha},
        directional_family_n=pinned_directional_family_n(window=paths.window),
    )
    drift = identity_drift(arm_identity, ident)
    scored.update(
        {
            "tier": "scope",
            "k": k,
            "width": int(width),
            "limit": limit,
            "batch_plan_sha256": plan_sha,
            "batch_plan_shas": plan_shas,
            "seed": int(seed),
            "rotate": bool(rotate),
            "batch_size": BATCH_SIZE,
            "n_batches": n_batches,
            "pack_dir": str(pack_dir),
            "overlay_path": str(overlay_path) if overlay_path else None,
            "overlay_used_sha": overlay_sha,
            "overlay_keys": sorted(overlay),
            "aliases": aliases,
            "identity": ident,
            "identity_drift": drift,
            "placement": place,
            "served_extract_engines": served,
            # m7: the header is metadata, not a unit. Counting it made every run report one
            # more unit than it ran.
            "units_recorded": len([r for r in log.rows if r.get("kind") not in ("header", "plan")]),
            "units_failed": unresolved_failures(log.rows),
            "error_rows_written": len(log.errors()),
            "units_resumed": log.resumed,
        }
    )
    # F3: stamp the basis this run actually loaded at, then note against the STAMPED value.
    scored["load_note"] = scope_load_note(
        int(width), len(served), rotate=rotate, expected=stamp_width_basis(scored, served)
    )
    log.close()
    return scored


def rescore(
    paths: RunPaths,
    *,
    pack_dir: Path | str = SCOPE_PACK,
    overlay_path: Path | None = None,
    against: Path | str | None = None,
    k: int | None = None,
) -> dict:
    """Re-run ONLY the scorer over an existing ``raw.jsonl`` under the current overlay `[F4]`.

    Deterministic and model-free: this is how the incumbent, scored before the overlay was
    populated, is brought under the SAME instrument as the candidates. Returns the body; the
    CLI writes it (m8).
    """
    raw_path = paths.tier("scope") / "raw.jsonl"
    if not raw_path.exists():
        _die(4, f"--rescore needs an existing {raw_path}; this arm has no recorded scope run")
    raw_rows = read_jsonl(raw_path)
    items, labels = load_pack(pack_dir)
    prior_path = paths.tier("scope") / "scored.json"
    prior = json.loads(prior_path.read_text(encoding="utf-8")) if prior_path.exists() else {}
    # The item set and k come from the run being re-scored, never from today's defaults: a
    # --limit run must re-score as the limited run it was.
    recorded = {str(i) for row in raw_rows for i in (row.get("item_ids") or [])}
    if recorded:
        items = [i for i in items if str(i.get("item_id")) in recorded]
    plan_row = next((r for r in raw_rows if r.get("kind") == "plan"), {})
    k_eff = int(
        k
        or plan_row.get("k")
        or prior.get("k")
        or (max(int(r.get("replicate", 0)) for r in raw_rows if r.get("kind") == "extract") + 1)
    )

    overlay_file = resolve_overlay_path(paths.window, overlay_path)
    overlay = load_overlay(overlay_file)
    # None, not "": a MISSING overlay file is not the empty-string overlay, and a sha column
    # that quietly reads "" would compare equal across two absent files.
    overlay_sha = sha256_file(overlay_file) if overlay_file.exists() else None
    plan_sha = plan_row.get("batch_plan_sha256") or prior.get("batch_plan_sha256")
    scored = _score(
        items,
        labels,
        raw_rows,
        k=k_eff,
        overlay=overlay,
        against=against,
        meta={"batch_plan_sha256": plan_sha, "k": k_eff, "overlay_used_sha": overlay_sha},
        directional_family_n=pinned_directional_family_n(window=paths.window),
    )
    scored.update(
        {
            "tier": "scope",
            "k": k_eff,
            "rescored": True,
            "pack_dir": str(pack_dir),
            "overlay_path": str(overlay_file),
            "overlay_keys": sorted(overlay),
            "overlay_used_sha": overlay_sha,
            "raw_sha256": sha256_file(raw_path),
            "units_recorded": len([r for r in raw_rows if r.get("kind") not in ("header", "plan")]),
            "units_failed": unresolved_failures(raw_rows),
            "error_rows_written": len([r for r in raw_rows if r.get("error")]),
        }
    )
    for key in (
        "width",
        "limit",
        "n_batches",
        "aliases",
        "identity",
        "identity_drift",
        "placement",
        "served_extract_engines",
        "batch_size",
        # Round 1b: a re-score must report the protocol the RUN was taken under, never
        # today's defaults — `rotate` in particular changes what metric B means.
        "seed",
        "rotate",
        "batch_plan_shas",
    ):
        if key in prior:
            scored[key] = prior[key]
    # The `plan` row is the RUN's own record and outranks a prior `scored.json` for the
    # protocol keys: a body scored before these keys existed carries none of them.
    for key in ("seed", "rotate", "batch_plan_shas"):
        if key in plan_row:
            scored[key] = plan_row[key]
    if plan_sha is not None:
        scored["batch_plan_sha256"] = plan_sha
    served = scored.get("served_extract_engines") or []
    # F3: the body's OWN stamped basis wins over a fresh config read — a re-score must not
    # re-derive what full load was from a serve the run never saw.
    scored["load_note"] = scope_load_note(
        int(scored.get("width") or 0),
        len(served),
        rotate=bool(scored.get("rotate")),
        expected=body_expected_width(scored, served),
    )
    return scored


# ------------------------------------------------------------------------------- CLI


def _cmd_scope(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    arm = require_arm(paths)
    pack_dir = Path(args.pack)
    overlay_file = resolve_overlay_path(paths.window, args.overlay)
    check_overlay_frozen(arm, overlay_file)
    scored_path = paths.tier("scope") / "scored.json"

    if args.overlay_discovery:
        raw_path = paths.tier("scope") / "raw.jsonl"
        if not raw_path.exists():
            _die(4, f"--overlay-discovery needs an existing {raw_path}")
        body = discover_overlay(read_jsonl(raw_path))
        out = paths.tier("scope") / "overlay-discovery.json"
        write_json(out, body)
        print(f"OVERLAY DISCOVERY {arm.key} -> {out}")
        _print_unmappable(body["unmappable_keys"], body["examples"])
        return 0

    if args.rescore:
        scored = rescore(paths, pack_dir=pack_dir, overlay_path=overlay_file, against=args.against)
        stamp(
            paths,
            scored,
            overlay_used_sha=scored.get("overlay_used_sha"),
            raw_sha256=scored.get("raw_sha256"),
        )
        write_json(scored_path, scored)
        used = scored.get("overlay_used_sha")
        print(
            f"RESCORED {arm.key}: overlay {used[:12] if used else '(none on disk)'} "
            f"raw {scored['raw_sha256'][:12]}"
        )
        _print_headline(scored)
        return 0

    from km.common.config import load_config
    from km.common.llm import LLMClient

    cfg = load_config()
    client = LLMClient(cfg)
    client.require_ready()
    aliases = [a.strip() for a in str(args.aliases or extract_alias_csv()).split(",") if a.strip()]
    dispatch_url = args.dispatch_url or client.dispatch_url
    identity = engine_identity(dispatch_url)
    width = int(args.width or default_width(identity, aliases))

    scored = run_scope(
        paths,
        client=client,
        cfg=cfg,
        pack_dir=pack_dir,
        k=int(args.k),
        width=width,
        limit=args.limit,
        resume=args.resume,
        overlay=load_overlay(overlay_file),
        overlay_path=overlay_file,
        against=args.against,
        aliases=aliases,
        dispatch_url=dispatch_url,
        identity=identity,
        arm_identity=arm.identity,
        seed=int(args.seed),
        rotate=bool(args.rotate),
    )
    raw_path = paths.tier("scope") / "raw.jsonl"
    stamp(
        paths,
        scored,
        overlay_used_sha=scored.get("overlay_used_sha"),
        raw_sha256=sha256_file(raw_path),
    )
    write_json(scored_path, scored)
    _print_headline(scored)
    return 0 if scored["units_failed"] == 0 else 1


def _print_unmappable(counts: dict, examples: dict | None = None) -> None:
    """M7: the unmappable-key table is a HEADLINE, not a counter buried in the file — it is
    the overlay's only input, and a candidate's keys are invisible until someone reads it."""
    if not counts:
        print("  unmappable_keys      : none")
        return
    print(f"  unmappable_keys      : {sum(counts.values())} value(s) over {len(counts)} key(s)")
    for key, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        sample = ""
        if examples:
            values = [str(e.get("value")) for e in (examples.get(key) or [])]
            if values:
                sample = "  e.g. " + ", ".join(values[:3])
        print(f"      {key:<24} {n}{sample}")


def _print_headline(scored: dict) -> None:
    print(f"  emission_recall      : {scored['emission_recall']['pooled']}")
    print(f"  emission_precision   : {scored['emission_precision']}")
    print(f"      verbatim-only    : {scored.get('emission_precision_verbatim')}")
    print(f"  symmetry             : {scored['symmetry']}")
    print(f"  symmetry_all_labels  : {scored['symmetry_all_labels']}")
    print(f"  control_leakage      : {scored['control_leakage']}")
    metric_a = scored.get("metric_a")
    if isinstance(metric_a, dict):
        per100 = metric_a.get("unscoped_collisions_per100")
        layerskip = (metric_a.get("family") or {}).get("layerskip") or {}
        print(
            f"  metric A unscoped    : {metric_a.get('unscoped_collisions_abs')} abs / "
            f"{'n/a' if per100 is None else f'{per100:.2f}'} per 100 scope-item claims "
            f"(n={metric_a.get('scope_item_claims')}); layerskip "
            f"{layerskip.get('unscoped_collisions_abs', 0)} (k=5 items)"
        )
        print(
            f"      groups (ceiling) : {metric_a.get('distinct_fact_groups_abs')} abs / "
            f"{metric_a.get('distinct_fact_groups_per100')} per 100; "
            f"fragmentation {metric_a.get('group_fragmentation_rate')}"
        )
    metric_b = scored.get("metric_b")
    if isinstance(metric_b, dict):
        print(
            f"  metric B presence    : {metric_b.get('presence_stability')}  n={metric_b.get('n')}"
        )
    if "symmetry_conditional" in scored:
        terms = scored.get("symmetry_conditional_terms") or {}
        print(
            f"  symmetry_conditional : {scored['symmetry_conditional']} "
            f"(∅/∅ share of agreement {terms.get('empty_empty_share_of_agreement')})"
        )
    if "discriminator_in_entity_rate" in scored:
        print(f"  discriminator_entity : {scored['discriminator_in_entity_rate']}")
    print(f"  anchor_score         : {scored.get('anchor_score')}")
    if "anchor_delta" in scored:
        print(f"  anchor_delta         : {scored['anchor_delta']}  (DIRECTIONAL, n≈10)")
    _print_unmappable((scored.get("counters") or {}).get("unmappable_keys") or {})
    if scored.get("identity_drift"):
        print(f"  ⚠ identity_drift     : {sorted(scored['identity_drift'])}")
    if scored.get("incomplete"):
        print(
            f"  ⚠ INCOMPLETE         : {scored['n'].get('replicate_slots_dropped')} slot(s) dropped"
        )
    print(f"  units_failed         : {scored['units_failed']}  width={scored.get('width')}")
    print(f"  TRUST: {scored['trust_label']}")
    print(f"  LOAD : {scored['load_note']}")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("scope", help="OI-144 scope probe (k replicates at cap-8 self-load)")
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.add_argument("--k", type=int, default=3, help="replicates (design §1.3: 3)")
    p.add_argument(
        "--aliases",
        default=None,
        help="the extract engines to read. DEFAULT: `[extraction].endpoints` from km.toml (OI-434, 2026-09-20 — it was the literal km-extract-1,km-extract-2, and that alias is now retired). Resolved when the command RUNS, never when the parser is built: an argparse default that reads config makes every sibling subcommand and --help hostage to it.",
    )
    p.add_argument("--dispatch-url", default=None)
    p.add_argument(
        "--width",
        type=int,
        default=None,
        help="pool width; default = the served extract engines' dispatcher cap SUM "
        "(OI-434: it was '8 x served engines', true only while every engine was capped 8)",
    )
    p.add_argument(
        "--against",
        default=None,
        help="the incumbent's scope/scored.json (or its dir) — enables anchor_delta",
    )
    p.add_argument(
        "--seed",
        type=int,
        default=0,
        help="batch-plan seed; BOTH arms must pass the same one (it is recorded in the PREREG "
        "and folded into batch_plan_sha256, so a mismatched arm exits 4 at the cross-arm check)",
    )
    p.add_argument(
        "--rotate",
        action="store_true",
        help="rotate batch COMPOSITION per replicate — production's condition. A pure function "
        "of (item set, --seed, replicate index); makes batch_plan_sha256 a sha over all k plans",
    )
    p.add_argument("--limit", type=int, default=None, help="first N items by item_id (dry runs)")
    p.add_argument("--resume", action="store_true")
    p.add_argument(
        "--rescore",
        action="store_true",
        help="re-score the existing raw.jsonl under the current overlay; no model calls",
    )
    p.add_argument(
        "--overlay-discovery",
        action="store_true",
        help="score NOTHING; print/write this arm's unmappable-key table (overlay input, M7)",
    )
    p.add_argument(
        "--pack",
        default=str(SCOPE_PACK),
        help="scope ITEMS + labels only; the overlay comes from --overlay / the window map",
    )
    p.add_argument(
        "--overlay",
        default=None,
        help="default: this --window's canonical overlay (bars.overlay_rel)",
    )
    p.set_defaults(func=_cmd_scope)
