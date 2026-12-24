"""E6 Tier 1 — the OI-123 polarity / ``value_raw`` probe (Task 6).

What it measures and why it is a BENEFIT probe (design §2.3): OI-123 is a class the incumbent
measurably fails — 65.3 % of its ``negates`` claims double-encode the negation, carrying the
negation token in ``value_raw`` as well as in ``polarity`` (boolean 77 %, text 21 %, 1,143
triple-encoded). Two numbers come out of one production extraction pass over ~30 frozen items:

* ``polarity_accuracy`` — of the labelled facts the model actually quoted, how many carry the
  polarity the label says. This is the model's reading of the sentence.
* ``double_encoding_rate`` — of the ``negates`` claims it produced, how many ALSO carry a
  negation token in ``value_raw`` (`scope_vote.has_neg_token`, the production predicate). This
  is the defect itself, and it is deliberately **label-blind**: OI-123 defines it over the
  arm's own emissions. A label may legitimately expect the negation to stay in ``value_raw``
  (``expected_value_raw_excludes_negation: false`` — one such row in the polarity pack), so a
  label-aware definition would mark the same claim CORRECT and DOUBLE-ENCODED at once.
  ``value_raw_accuracy`` is that label-aware twin: it scores
  ``expected_value_raw_excludes_negation`` per labelled fact.
  ``double_encoding_rate_anchored`` is the label-blind ratio restricted to anchored labelled
  facts, reported so the two populations can be compared rather than confused.

All are reported next to ``anchor_rate``, because an arm that quotes nothing scores a vacuous
100 % on the label-aware ones.

Deliberate mechanics:

* **The production path, unmodified.** Items go through `common.extract_batch` →
  `km.claims.extract.extract_chunks` with the two pre-registered `DEVIATIONS`. The probe never
  asks the model about polarity; it reads the polarity the pipeline would have stored.
* **Anchoring is by TEXT, never by claim index** (`common.anchor_matches`, N-6): a label binds
  to a verbatim substring of the item, so the same labels score any arm regardless of how many
  claims it emits or in what order.
* **Disputed FACTS leave the denominator, item by anchor** (`pack_common.split_labels`,
  D-IMPL-226) — scoring disputes resolve by EXCLUSION, never by relabeling, and the merge lane
  applies that anchor by anchor: an item's agreed labels survive a dispute about a different
  sentence in the same item. The scorer re-excludes nothing; it reports what the merge did
  (``n_excluded_labels`` / ``excluded_by_reason``, read from ``labels-excluded.jsonl``).
* **Scoring reads the FILE.** ``raw.jsonl`` is the record; ``--score-only`` re-derives
  ``scored.json`` from it with no model call, so a scoring fix never costs serving time.

The interval arm (OI-249) is DEFERRED to the window-2 preparation session (M13) and is not
built here — under the production schema it would measure prompt absence, not model capability.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from model_validator import PACK_DIR
from model_validator.arms import ArmMissing, load_arm, stamp
from model_validator.common import (
    DEFAULT_WINDOW,
    DEVIATIONS,
    LOAD_NOTE,
    WINDOWS,
    RunPaths,
    anchor_matches,
    extract_batch,
    leg_width,
    load_note,
    make_chunk,
    open_raw_log,
    read_jsonl,
    self_load,
    served_extract_engines,
    sha256_file,
    unresolved_failures,
    width_basis,
    write_json,
)
from model_validator.pack_common import Pack, batches, claim_quote, load_pack

__all__ = ["TIER", "TRUST_POLARITY", "register", "run_polarity", "score_polarity"]

LOG = logging.getLogger("model_validator.polarity")

TIER = "polarity"
TRUST_POLARITY = "Fable-silver pack (polarity)"
DEFAULT_PACK = PACK_DIR / "polarity"

#: `m11`: the fixed honesty note every polarity number carries. Under merge rule (b) (owner ruling
#: D-IMPL-243 #4, session 68) the yardstick is n = 34 labels over 22 items — 32 `negates` / 2 `affirms`
#: (manifest.md "Merge rule (b)"); only the two `control` cells are empty (by design). Two `affirms`
#: labels do not make it an over-negation detector: it measures under-negation and double-encoding.
#: It is a constant rather than prose in the scorecard because a rate whose directional caveat lives
#: somewhere else is a rate that gets read without it. The strict exact-agreement merge (n = 14, all
#: `negates`) is preserved at git d0348886 and reproducible with `pack_merge --rule exact`.
DIRECTIONAL_NOTE = (
    "DIRECTIONAL: n = 34 labels over 22 items (merge rule (b), D-IMPL-243), 32 `negates` / 2 "
    "`affirms` — this pack measures under-negation and double-encoding and is NOT an over-negation "
    "detector; only the two control cells are empty (polarity/manifest.md)"
)

BATCH_SIZE = 4

#: Printed in every scored body so the two rates are never read as one number.
RATE_NOTE = (
    "polarity_accuracy and value_raw_accuracy are over labelled facts the arm ANCHORED "
    "(anchor_rate says how many that was); double_encoding_rate is LABEL-BLIND — every "
    "`negates` claim the arm emitted for an item that ran, which is OI-123's own denominator "
    "and the only definition that cannot contradict a label expecting the negation IN "
    "value_raw. double_encoding_rate_anchored is the same ratio restricted to the anchored "
    "labelled facts, and value_raw_accuracy is the label-aware twin. Items the run never sent "
    "(--limit) are excluded from every denominator; labelled_items_not_run names them. "
    "An arm that quotes little scores the label-aware rates on little — read anchor_rate first."
)


# ------------------------------------------------------------------------------ scoring


def _blank_family() -> dict[str, Any]:
    return {
        "n": 0,
        "polarity_hits": 0,
        "value_raw_hits": 0,
        # LABEL-BLIND (MINOR-3): every `negates` claim the arm emitted for an item of this
        # family, anchored or not, labelled or not — OI-123's own denominator.
        "n_negates_emitted": 0,
        "double_encoded_emitted": 0,
        # Label-aware companions, over the anchored labelled facts only.
        "n_negates_anchored": 0,
        "double_encoded_anchored": 0,
        "n_unanchored": 0,
    }


def _rate(numerator: int, denominator: int) -> float | None:
    """``None``, never 0.0, when there is nothing to divide — a missing number must read as
    missing (silent-degradation discoverability), not as a perfect or a failing score."""
    return None if denominator <= 0 else numerator / denominator


def score_polarity(rows: list[dict], pack: Pack) -> dict:
    """Score raw rows against ``pack``'s labels. Pure: no model, no DB, no files."""
    from km.claims.scope_vote import has_neg_token

    claims_by_item: dict[str, list[dict]] = {}
    ran_items: set[str] = set()
    n_claims = 0
    for row in rows:
        if row.get("error") or row.get("kind") != "extract":
            continue
        # MINOR-2: the items this run actually SENT. A `--limit`ed dry-run leaves the rest of
        # the pack un-run, and counting an un-run item's labels as "unanchored" would report a
        # short run as an arm that quotes nothing.
        for item_id in row.get("item_ids") or []:
            ran_items.add(str(item_id))
        for claim in row.get("claims") or []:
            item_id = str(claim.get("_item_id") or "")
            if not item_id:
                continue
            ran_items.add(item_id)
            claims_by_item.setdefault(item_id, []).append(claim)
            n_claims += 1

    families: dict[str, dict[str, Any]] = {}
    totals = _blank_family()
    per_label: list[dict] = []
    items = pack.by_id
    scored_items = [i for i in sorted(pack.labels) if i in ran_items]
    not_run = [i for i in sorted(pack.labels) if i not in ran_items]

    # LABEL-BLIND double-encoding (MINOR-3), over every `negates` claim the arm emitted for an
    # item that RAN — labelled or not, anchored or not. It has to stay label-blind because a
    # label may legitimately expect the negation IN value_raw
    # (`expected_value_raw_excludes_negation: false`, one such row in labels-a): under a
    # label-aware definition that claim would be `value_raw_ok` AND `double_encoded` at once,
    # which is a contradiction, not a measurement. `value_raw_accuracy` is the label-aware twin.
    for item_id in sorted(ran_items):
        family = str((items.get(item_id) or {}).get("family") or "unknown")
        fam = families.setdefault(family, _blank_family())
        for claim in claims_by_item.get(item_id, []):
            if str(claim.get("polarity") or "") != "negates":
                continue
            value_raw = claim.get("value_raw")
            neg = bool(has_neg_token(value_raw if isinstance(value_raw, str) else None))
            for bucket in (fam, totals):
                bucket["n_negates_emitted"] += 1
                bucket["double_encoded_emitted"] += int(neg)

    for item_id in scored_items:
        item = items.get(item_id, {})
        family = str(item.get("family") or "unknown")
        fam = families.setdefault(family, _blank_family())
        for label in pack.labels[item_id]:
            matched = [
                c for c in claims_by_item.get(item_id, []) if anchor_matches(claim_quote(c), label)
            ]
            if not matched:
                fam["n_unanchored"] += 1
                totals["n_unanchored"] += 1
                per_label.append({"item_id": item_id, "family": family, "anchored": False})
                continue
            # Deterministic pick: the FIRST claim in emission order that anchors. Picking the
            # "best" one would let the scorer choose the arm's most flattering claim.
            claim = matched[0]
            polarity = str(claim.get("polarity") or "")
            value_raw = claim.get("value_raw")
            neg_in_value = bool(has_neg_token(value_raw if isinstance(value_raw, str) else None))
            polarity_ok = polarity == str(label.get("expected_polarity") or "")
            expects_exclusion = bool(label.get("expected_value_raw_excludes_negation"))
            value_raw_ok = (not neg_in_value) == expects_exclusion

            for bucket in (fam, totals):
                bucket["n"] += 1
                bucket["polarity_hits"] += int(polarity_ok)
                bucket["value_raw_hits"] += int(value_raw_ok)
                if polarity == "negates":
                    bucket["n_negates_anchored"] += 1
                    bucket["double_encoded_anchored"] += int(neg_in_value)
            per_label.append(
                {
                    "item_id": item_id,
                    "family": family,
                    "anchored": True,
                    "polarity": polarity,
                    "expected_polarity": label.get("expected_polarity"),
                    "polarity_ok": polarity_ok,
                    "value_raw": value_raw,
                    "value_raw_ok": value_raw_ok,
                    "double_encoded": polarity == "negates" and neg_in_value,
                    "quote": claim_quote(claim),
                    "n_matched_claims": len(matched),
                }
            )

    def _summary(bucket: dict[str, Any]) -> dict[str, Any]:
        return dict(
            bucket,
            polarity_accuracy=_rate(bucket["polarity_hits"], bucket["n"]),
            value_raw_accuracy=_rate(bucket["value_raw_hits"], bucket["n"]),
            double_encoding_rate=_rate(
                bucket["double_encoded_emitted"], bucket["n_negates_emitted"]
            ),
            double_encoding_rate_anchored=_rate(
                bucket["double_encoded_anchored"], bucket["n_negates_anchored"]
            ),
            anchor_rate=_rate(bucket["n"], bucket["n"] + bucket["n_unanchored"]),
        )

    body: dict[str, Any] = dict(_summary(totals))
    body.update(
        {
            "tier": TIER,
            "by_family": {name: _summary(b) for name, b in sorted(families.items())},
            # The MERGE excluded these; the scorer re-excludes nothing (anchor-scoped rule).
            # An item can carry an uncertain anchor AND surviving labels, so the item count
            # and the excluded-label count are different questions and both are printed.
            "n_excluded_labels": len(pack.excluded),
            "excluded_by_reason": pack.excluded_by_reason,
            "n_uncertain_anchor_items": len(pack.uncertain),
            "uncertain_anchor_items": sorted(pack.uncertain),
            "items_with_no_surviving_label": sorted(
                i for i in pack.uncertain if not pack.labels.get(i)
            ),
            "n_claims": n_claims,
            "n_labelled_items": len(pack.labels),
            "n_labelled_items_scored": len(scored_items),
            "n_labelled_items_not_run": len(not_run),
            "labelled_items_not_run": not_run,
            "n_items_run": len(ran_items),
            "labels": per_label,
            "trust_label": TRUST_POLARITY,
            "anchor_pick": (
                "matched[0] — the FIRST claim in emission order whose quote anchors the label "
                "(PRE-REGISTERED). Never the best-scoring match: picking that would let the "
                "scorer choose the arm's most flattering claim."
            ),
            "rate_note": RATE_NOTE,
            "load_note": LOAD_NOTE,
            "deviations": DEVIATIONS,
            "pack": pack.to_json(),
        }
    )
    return body


# ------------------------------------------------------------------------------- runner


def run_polarity(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    pack_dir: Path | str = DEFAULT_PACK,
    width: int | None = None,
    limit: int | None = None,
    resume: bool = False,
    batch_size: int = BATCH_SIZE,
    score_only: bool = False,
    labels_name: str | None = None,
) -> dict:
    """Run the polarity probe (k=1) and write ``polarity/raw.jsonl`` + ``scored.json``.

    Raises `ArmMissing` when this window/arm was never registered — the CLI turns that into
    exit 3 (N-2a): a tier that ran before registration was measured against nothing.
    """
    record = load_arm(paths)  # exit-3 gate, BEFORE any model work
    # M4: 8 x the engines the ARM RECORD saw served, exactly as the scope probe resolves it —
    # an argparse default of 8 silently halved the self-load on a two-engine serve, and with no
    # `served_extract_engines` in the body the scorecard could not tell.
    served = served_extract_engines(record.identity, record.aliases)
    # Fable r2 MAJOR-1 (session 118): a --score-only re-score keeps the width the leg RAN at (the
    # existing scored.json's self_load_width); only a run derives default_width from today's caps.
    width = leg_width(
        width,
        record.identity,
        record.aliases,
        score_only=score_only,
        prior_scored=paths.tier(TIER) / "scored.json",
    )
    kwargs: dict[str, Any] = {} if labels_name is None else {"labels_name": labels_name}
    # MAJOR-2: a RUN must be possible against a pack that has items and no merged labels —
    # that is the state the pack sits in between the draw and the merge lane, and the probe's
    # model time is the scarce half. Unlabelled, scoring yields n = 0 and rates None (nothing
    # is silently scored as a pass). `--score-only` stays STRICT: re-deriving scored.json with
    # no labels file would be a re-score against nothing.
    pack = load_pack(pack_dir, require_labels=bool(score_only), **kwargs)
    out_dir = paths.tier(TIER)

    if not score_only:
        items = pack.items[:limit] if limit else list(pack.items)
        units = list(enumerate(batches(items, size=batch_size)))
        log = open_raw_log(out_dir, probe="e6-polarity", resume=resume)
        # MINOR-1: the header's `pack` comes from the shared PACK_DIR constant, so it names the
        # pack ROOT and not the directory this run read. The real one, with the sha256 of every
        # file actually loaded, goes in as its own row.
        if not any(r.get("kind") == "inputs" for r in log.rows):
            log.append(
                {
                    "kind": "inputs",
                    "probe": "e6-polarity",
                    "n_items_sent": len(items),
                    "limit": limit,
                    **pack.to_json(),
                }
            )
        try:

            def work(unit: tuple[int, list[dict]]) -> dict:
                index, batch = unit
                chunks = [
                    make_chunk(
                        str(row["item_id"]),
                        str(row.get("text") or ""),
                        str(row.get("language") or "und"),
                    )
                    for row in batch
                ]
                claims, meta = extract_batch(client, cfg, chunks)
                return {
                    "kind": "extract",
                    "batch_index": index,
                    "item_ids": [str(r["item_id"]) for r in batch],
                    "claims": claims,
                    "endpoints": meta["endpoints"],
                    "usage": meta["last_usage"],
                    "wall_s": meta["wall_s"],
                    "counters": meta["counters"],
                    "n_grounding_failures": len(meta["grounding_failures"]),
                    "request_shape": meta["request_shape"],
                }

            self_load(units, work, width=width, log=log, unit_id=lambda u: f"b{u[0]:03d}")
        finally:
            log.close()

    raw_path = out_dir / "raw.jsonl"
    rows = read_jsonl(raw_path) if raw_path.exists() else []
    body = score_polarity(rows, pack)
    body["inputs"] = pack.to_json()
    body["units_recorded"] = len(rows)
    # M5: unresolved HOLES only — a healed `--resume` still carries its old error row (R8).
    body["units_failed"] = unresolved_failures(rows)
    body["error_rows_written"] = sum(1 for r in rows if r.get("error"))
    body["self_load_width"] = width
    body["served_extract_engines"] = served
    # OI-434 / round-1 F3 + lane SERVE (session 118, Fable r1 MAJOR-1): a leg that RAN stamps the
    # basis it ran at; a `--score-only` re-score carries the EXISTING scored.json's stamp over and
    # reads it (None = the pre-registered 8 x served when unstamped) — never a km.toml that has moved.
    expected = width_basis(
        body, served, score_only=score_only, prior_scored=out_dir / "scored.json"
    )
    body["load_note"] = load_note(width, len(served), expected=expected)
    body["directional_note"] = DIRECTIONAL_NOTE
    stamp(paths, body, raw_sha256=sha256_file(raw_path) if raw_path.exists() else None)
    write_json(out_dir / "scored.json", body)
    return body


# ---------------------------------------------------------------------------------- CLI


def _cmd_polarity(args: argparse.Namespace) -> int:
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    if args.width is not None and int(args.width) < 1:
        # `N3`: `--width 0` fell through `if args.width` and silently became the DEFAULT
        # (8 x the served engines), so a run asked for one stream was read under full
        # self-load and its numbers stamped with a load posture it never had.
        print(
            "polarity: --width must be >= 1 (or omitted for the default: 8 x the extract "
            "engines the arm record saw served)",
            file=sys.stderr,
        )
        raise SystemExit(2)
    client: Any = None
    cfg: Any = None
    if not args.score_only:
        from km.common.config import load_config
        from km.common.llm import LLMClient

        cfg = load_config()
        client = LLMClient(cfg)
        client.require_ready()
    try:
        body = run_polarity(
            paths,
            client=client,
            cfg=cfg,
            pack_dir=Path(args.pack),
            width=int(args.width) if args.width else None,
            limit=args.limit,
            resume=bool(args.resume),
            score_only=bool(args.score_only),
            labels_name=args.labels,
        )
    except ArmMissing as exc:
        print(f"polarity: {exc}", file=sys.stderr)
        raise SystemExit(3) from exc
    print(
        f"polarity: n={body['n']} accuracy={body['polarity_accuracy']} "
        f"value_raw_accuracy={body['value_raw_accuracy']} "
        f"double_encoding={body['double_encoding_rate']} "
        f"(label-blind, over {body['n_negates_emitted']} negates claims) "
        f"anchor_rate={body['anchor_rate']} labels_file={body['pack']['labels_file']} "
        f"not_run={body['n_labelled_items_not_run']} "
        f"excluded_by_merge={body['n_excluded_labels']} {body['excluded_by_reason']}"
    )
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(TIER, help="tier 1: OI-123 polarity / value_raw probe")
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True)
    p.add_argument("--pack", default=str(DEFAULT_PACK), help="pack DIR (pack.jsonl + labels)")
    p.add_argument("--labels", default=None, help="labels filename (default labels-final.jsonl)")
    p.add_argument(
        "--width",
        type=int,
        default=None,
        help="self-load width; default 8 x the extract engines the ARM RECORD saw served [M4]",
    )
    p.add_argument("--limit", type=int, default=None, help="first N items (dry-runs only)")
    p.add_argument("--resume", action="store_true", help="keep raw.jsonl, retry only errors")
    p.add_argument("--score-only", action="store_true", help="re-score raw.jsonl, no model call")
    p.set_defaults(func=_cmd_polarity)
