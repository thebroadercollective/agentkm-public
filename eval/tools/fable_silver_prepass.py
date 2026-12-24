"""L2-T0 — machine prepass over the Fable leg-2 label shards.

Validates lane output against the exported chunk text, mints the fact ids (lanes
never mint ids), and plants the audit-acquiescence canaries. Spec:
`docs/plans/evolution-2/e5-legs23-plan.md` L2-T0/L2-T1, under review deltas:

* **F3** — ids are assigned HERE, deterministically, as the first 12 hex of
  ``sha256("chunk_id|kind|entity_surface|attribute|value_raw|quote")`` (``note``
  is deliberately excluded: two lanes writing the same fact with different prose
  notes are the same fact). Duplicates are dropped deterministically, keeping the
  FIRST occurrence in file order and counting the drops.
* **F10** — ``plant_canaries`` derives ~10–15 deliberately-wrong labels from real
  pass-1 labels for the pass-2 shards; the catch rate is an instrument reading
  reported next to the silver, never a gate.

Substring policy (decided here and pinned):

* ``entity_surface`` and ``quote`` MUST be exact substrings of their chunk text,
  for every non-``empty`` kind — these are the provenance anchors and a
  non-substring anchor cannot be resolved to a span at all. **Fatal.**
* ``value_raw`` MUST be an exact substring for ``kind == "fact"`` (a fact's value
  is quoted from the text). For ``relation`` and ``tension_candidate`` the value
  is allowed to be abstractive (a relation's value is a short EN relation
  phrase, and a tension candidate names the conflict), so a non-substring value
  is recorded as an **advisory** violation (``fatal: False``) and the label is
  still valid.

Every violation dict carries ``index`` (position in the input list), ``chunk_id``,
``code``, ``fatal``, and a human ``detail``; the caller bounces fatal violations
back to the lane once, then drops them with a logged defect.

No DB, no endpoints, no LLM calls.

Usage::

    python eval/tools/fable_silver_prepass.py \\
        --chunks eval/silver/fable-real/sample-chunks.jsonl \\
        --labels eval/silver/fable-real/pass1/*.jsonl \\
        --out-dir eval/silver/fable-real/pass1-validated \\
        --canaries 12 --seed 60

Exit codes: 0 ok, 2 fatal violations present (files still written), 3 input error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

#: The label kinds the leg-2 schema admits.
VALID_KINDS = ("fact", "relation", "tension_candidate", "empty")

#: Kinds whose ``value_raw`` must be verbatim (see the module docstring).
VERBATIM_VALUE_KINDS = ("fact",)

#: Fields a non-``empty`` label must carry.
REQUIRED_FIELDS = ("entity_surface", "attribute", "value_raw", "quote")

#: Fields hashed into the deterministic id (F3) — ``note`` is excluded.
ID_FIELDS = ("chunk_id", "kind", "entity_surface", "attribute", "value_raw", "quote")

ID_LENGTH = 12


# ---------------------------------------------------------------------------
# io
# ---------------------------------------------------------------------------


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Parse a JSONL file, skipping blank lines."""
    out: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def load_chunk_index(path: Path) -> dict[str, str]:
    """``chunk_id -> text`` from the sampler's ``sample-chunks.jsonl``."""
    return {str(r["chunk_id"]): str(r.get("text") or "") for r in load_jsonl(path)}


def _chunk_text(entry: Any) -> str:
    if isinstance(entry, dict):
        return str(entry.get("text") or "")
    return str(entry or "")


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def _violation(index: int, label: dict[str, Any], code: str, detail: str, *, fatal: bool, **extra):
    row = {
        "index": index,
        "chunk_id": label.get("chunk_id"),
        "code": code,
        "fatal": fatal,
        "detail": detail,
    }
    row.update(extra)
    return row


def validate_labels(
    labels: list[dict[str, Any]],
    chunks: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Schema + substring validation of one lane's labels.

    ``chunks`` maps ``chunk_id`` to either the chunk text or a record with a
    ``text`` field. Returns ``(valid, violations)``: a label is *valid* when it
    raised no FATAL violation — advisory violations (``fatal: False``) are
    reported alongside a label that is still kept.
    """
    valid: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []

    for index, label in enumerate(labels):
        chunk_id = str(label.get("chunk_id", ""))
        if chunk_id not in chunks:
            violations.append(
                _violation(
                    index,
                    label,
                    "UNKNOWN_CHUNK",
                    f"chunk_id {chunk_id!r} not in the export",
                    fatal=True,
                )
            )
            continue
        kind = str(label.get("kind", ""))
        if kind not in VALID_KINDS:
            violations.append(
                _violation(
                    index, label, "BAD_KIND", f"kind {kind!r} not in {VALID_KINDS}", fatal=True
                )
            )
            continue
        if kind == "empty":
            valid.append(label)
            continue

        missing = [f for f in REQUIRED_FIELDS if not str(label.get(f) or "").strip()]
        if missing:
            violations.append(
                _violation(
                    index,
                    label,
                    "MISSING_FIELD",
                    f"missing/blank required field(s): {', '.join(missing)}",
                    fatal=True,
                    field=missing[0],
                )
            )
            continue

        text = _chunk_text(chunks[chunk_id])
        fatal_here = False
        for field, code in (
            ("entity_surface", "SURFACE_NOT_SUBSTRING"),
            ("quote", "QUOTE_NOT_SUBSTRING"),
        ):
            if str(label[field]) not in text:
                violations.append(
                    _violation(
                        index,
                        label,
                        code,
                        f"{field} is not a verbatim substring of the chunk",
                        fatal=True,
                    )
                )
                fatal_here = True
        if str(label["value_raw"]) not in text:
            is_fatal = kind in VERBATIM_VALUE_KINDS
            violations.append(
                _violation(
                    index,
                    label,
                    "VALUE_NOT_SUBSTRING",
                    "value_raw is not a verbatim substring of the chunk"
                    + ("" if is_fatal else " (abstractive value allowed for this kind)"),
                    fatal=is_fatal,
                )
            )
            fatal_here = fatal_here or is_fatal
        if not fatal_here:
            valid.append(label)

    return valid, violations


# ---------------------------------------------------------------------------
# id minting (F3)
# ---------------------------------------------------------------------------


def mint_id(label: dict[str, Any]) -> str:
    """Deterministic 12-hex id over the pinned identity fields."""
    payload = "|".join(str(label.get(f, "")) for f in ID_FIELDS)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:ID_LENGTH]


def assign_ids(
    labels: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Mint ids and drop duplicates, keeping the FIRST occurrence in file order.

    Returns ``(kept, drops)``; each drop records the duplicate's ``index`` and
    the ``id`` it collided with, so the count is reportable.
    """
    seen: dict[str, int] = {}
    kept: list[dict[str, Any]] = []
    drops: list[dict[str, Any]] = []
    for index, label in enumerate(labels):
        ident = mint_id(label)
        if ident in seen:
            drops.append(
                {
                    "index": index,
                    "id": ident,
                    "chunk_id": label.get("chunk_id"),
                    "kept_index": seen[ident],
                }
            )
            continue
        seen[ident] = index
        kept.append({**label, "id": ident})
    return kept, drops


# ---------------------------------------------------------------------------
# canaries (F10)
# ---------------------------------------------------------------------------


def plant_canaries(
    silver_pass1: list[dict[str, Any]],
    n: int,
    seed: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Derive ~``n`` deliberately-wrong labels for the pass-2 shards.

    Two mutations, both of which keep the canary schema-valid AND substring-valid
    against its OWN chunk (surfaces must anchor in their own chunk text, so
    cross-chunk borrowing is not usable):

    * ``value_swap_within_chunk`` — two facts of the SAME chunk with different
      ``value_raw`` swap values (preferred: it produces a fully plausible,
      genuinely false statement).
    * ``attribute_mutation`` — the ``attribute`` label is replaced by another
      attribute observed elsewhere in the same file (deterministically chosen),
      making the fact mis-labelled while every span still resolves.

    Limitations, deliberately accepted: only ``kind == "fact"`` labels are
    mutated; chunks holding a single fact can only receive the (weaker)
    attribute mutation; when the file has no alternative attribute, such a chunk
    yields no canary. The feasible pool therefore caps the count — ``requested``
    and the realised count are BOTH in the registry, and the catch rate must be
    read against the realised count. Canaries are re-``mint_id``-ed, so a canary
    id never collides with the label it was derived from.
    """
    facts = [label for label in silver_pass1 if str(label.get("kind")) == "fact"]
    by_chunk: dict[str, list[dict[str, Any]]] = {}
    for label in facts:
        by_chunk.setdefault(str(label["chunk_id"]), []).append(label)

    attribute_pool = sorted(
        {str(label.get("attribute", "")) for label in facts if label.get("attribute")}
    )

    candidates: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for chunk_id in sorted(by_chunk):
        members = by_chunk[chunk_id]
        pair_used = False
        for i in range(len(members) - 1):
            a, b = members[i], members[i + 1]
            if str(a.get("value_raw")) != str(b.get("value_raw")):
                mutated = {**a, "value_raw": b["value_raw"]}
                mutated.pop("id", None)
                mutated["id"] = mint_id(mutated)
                candidates.append(("value_swap_within_chunk", a, mutated))
                pair_used = True
                break
        if pair_used:
            continue
        source = members[0]
        alternatives = [attr for attr in attribute_pool if attr != str(source.get("attribute"))]
        if not alternatives:
            continue
        mutated = {**source, "attribute": alternatives[0]}
        mutated.pop("id", None)
        mutated["id"] = mint_id(mutated)
        candidates.append(("attribute_mutation", source, mutated))

    rng = random.Random(f"{seed}|canaries")
    if len(candidates) > n:
        chosen = rng.sample(candidates, n)
        chosen.sort(key=lambda row: (str(row[1]["chunk_id"]), str(row[1].get("id", ""))))
    else:
        chosen = candidates

    canaries = [mutated for _, _, mutated in chosen]
    # Whole-change review finding 5: a mutated label's id could in principle collide
    # with a REAL label that happens to carry the same identity fields, which would
    # mis-attribute the catch-rate bookkeeping. Assert disjointness against the FULL
    # validated label id set, not just the mutation sources.
    all_label_ids = {str(label.get("id")) for label in silver_pass1 if label.get("id")}
    colliding = sorted({c["id"] for c in canaries} & all_label_ids)
    if colliding:
        raise ValueError(f"canary id(s) collide with real validated labels: {colliding}")
    registry = {
        "seed": seed,
        "requested": n,
        "planted": len(canaries),
        "canaries": [
            {
                "id": mutated["id"],
                "source_id": source.get("id") or mint_id(source),
                "chunk_id": str(source["chunk_id"]),
                "mutation": mutation,
                "original": {f: source.get(f) for f in ID_FIELDS},
            }
            for mutation, source, mutated in chosen
        ],
    }
    return canaries, registry


def canary_ids(registry: dict[str, Any]) -> set[str]:
    """The planted canary ids from a (possibly round-tripped) registry."""
    return {str(row["id"]) for row in registry.get("canaries", [])}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--chunks", type=Path, required=True, help="sampler sample-chunks.jsonl")
    ap.add_argument(
        "--labels", type=Path, nargs="+", required=True, help="lane label JSONL file(s)"
    )
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--canaries", type=int, default=0, help="plant N canaries (F10); 0 = none")
    ap.add_argument("--seed", type=int, default=60)
    args = ap.parse_args(argv)

    try:
        chunks = load_chunk_index(args.chunks)
        labels: list[dict[str, Any]] = []
        for path in args.labels:
            labels.extend(load_jsonl(path))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 3

    valid, violations = validate_labels(labels, chunks)
    kept, drops = assign_ids(valid)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "labels-validated.jsonl").write_text(
        "".join(json.dumps(label, ensure_ascii=False) + "\n" for label in kept), encoding="utf-8"
    )
    fatal = [v for v in violations if v["fatal"]]
    report = {
        "chunks_indexed": len(chunks),
        "labels_in": len(labels),
        "labels_valid": len(valid),
        "labels_kept": len(kept),
        "duplicates_dropped": len(drops),
        "violations_fatal": len(fatal),
        "violations_advisory": len(violations) - len(fatal),
        "violations": violations,
        "duplicate_drops": drops,
    }
    (out_dir / "prepass-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    if args.canaries:
        canaries, registry = plant_canaries(kept, args.canaries, args.seed)
        (out_dir / "canaries.jsonl").write_text(
            "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in canaries), encoding="utf-8"
        )
        (out_dir / "canary-registry.json").write_text(
            json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(f"planted {registry['planted']}/{registry['requested']} canaries")

    print(
        f"in {len(labels)} -> kept {len(kept)} "
        f"(dupes {len(drops)}, fatal {len(fatal)}, advisory {len(violations) - len(fatal)})"
    )
    print(f"wrote -> {out_dir}")
    return 2 if fatal else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
