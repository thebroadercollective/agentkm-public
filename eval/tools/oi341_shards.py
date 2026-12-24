"""OI-341 §2.2 — the SHARD MAKER: split a pool (or pass-1 output) into lane shards, plant canaries.

Three shard kinds, one per pass, each carrying EXACTLY the fields its rubric promises and nothing
more — the blinding IS the instrument, so a leaked ``sources`` key (which arm produced a
candidate) or a leaked rank would invalidate the pass:

``pass1``
    from the frozen pool: one line per (query, candidate chunk), with no rank, no arm and no
    score. Order inside a shard is a seeded shuffle.
``pass2``
    from pass-1 output: the same lines plus the recorded ``grade``/``quote``/``reason``, with
    **canaries planted** (~12 per shard by default).
``pass3``
    from the pass-2 additions only.

**Canary shapes** (two, both schema- AND substring-valid, mirroring
``fable_silver_prepass.plant_canaries``'s two mutations):

``grade_inflation``
    a genuine grade-0/1 record promoted to 3 with a ``quote`` taken from its OWN chunk that does
    not answer the query. Plausible, and detectably wrong to a lane that is actually reading.
``quote_transplant``
    a grade-3 record whose ``quote`` is taken verbatim from a DIFFERENT chunk of the same
    document — substring-valid against that chunk, unreachable in this one, so a lane that checks
    the span catches it as ``SPAN_UNREACHABLE``.

**What protects the canaries is that a canary KEEPS the id of the record it replaced**: every id
in a pass-2 shard is ``mint_label_id(qid, chunk_id, salt=nonce)`` for real labels and canaries
alike, so no id-level computation separates anything (re-review M4/NEW-B — with the unsalted mint a
lane recomputed the id and separated 36 of 36 canaries with no false positives; with a per-shard
nonce in hand the same attack flags 0 of N, without it N of N). The nonce is a NAMESPACE with
defence in depth, NOT a cryptographic seal: it is ``secrets.token_hex(16)`` whose only copy is the
registry, and keeping the registry away from lanes is an orchestration rule. Keeping the source's
id is also the accounting half (re-review NEW-1): the pass-2 verdict lands on the right record
instead of leaving the source as a phantom ``MISSING`` dispute. A canary's ``reason`` is drawn from
the shard's own real reason vocabulary and its quote from a seeded RANDOM sentence position
(re-review NEW-D: an always-leading quote was a weak text-level tell). The registry records BOTH
the requested and the realised count: the catch rate is read against the REALISED count (the
feasible pool caps it), never against what was asked for, and a shard below ``--min-canaries`` is
REFUSED rather than written with an undefined floor.

``pass2``/``pass3`` re-join their records to the FROZEN pool by ``(qid, chunk_id)`` and project to
``PASS2_FIELDS``: a pass-1 OUTPUT line carries no ``query`` and no ``text``, so sharding it as-is
gave a lane nothing to audit and planted zero canaries.

⚠ The canary registry is written to the ORCHESTRATOR's path, never into a lane's shard directory.

Usage::

    python eval/tools/oi341_shards.py pass1 --pool pool.jsonl --lanes 8 --out-dir shards/pass1
    python eval/tools/oi341_shards.py pass2 --labels pass1/*.jsonl --lanes 8 \\
        --canaries-per-shard 12 --min-genuine-survivors 2 --stratify-grades \\
        --registry canary-registry.json --out-dir shards/pass2
    python eval/tools/oi341_shards.py pass3 --additions pass2-additions.jsonl --lanes 2 \\
        --out-dir shards/pass3
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "PASS1_FIELDS",
    "PASS2_FIELDS",
    "mint_label_id",
    "pass1_records",
    "plant_canaries",
    "shard",
    "shard_by_grade",
    "shard_nonce",
]

#: Exactly what a pass-1 lane may see. ``sources`` (the arm) and any rank/score are ABSENT by
#: construction, and a test pins this tuple.
PASS1_FIELDS = (
    "label_id",
    "qid",
    "query",
    "query_language",
    "chunk_id",
    "doc",
    "source_type",
    "chunk_language",
    "section_path",
    "text",
)

#: Pass 2 sees pass 1's record plus the label under audit.
PASS2_FIELDS = (*PASS1_FIELDS, "grade", "quote", "reason")


def _rng(seed: int, *parts: str) -> random.Random:
    return random.Random("|".join([str(seed), *parts]))


def mint_label_id(qid: str, chunk_id: str, *, salt: str = "") -> str:
    """Deterministic, collision-free label id.

    ⚠ **A canary's id is minted by this SAME function** (review M4): a ``can-`` prefix would let
    a pass-2 lane sort by ``label_id`` and mark every canary ``LABEL_WRONG`` while rubber-stamping
    the rest — the catch rate would then measure nothing. "Re-minted so they cannot collide"
    (plan §2.2) means a fresh HASH, not a visible marker; ``fable_silver_prepass.mint_id`` re-hashes
    the same way. The canary→source mapping lives ONLY in the registry, which lanes never see.
    """
    digest = hashlib.sha256(f"{qid}\x1f{chunk_id}\x1f{salt}".encode()).hexdigest()
    return f"lab-{digest[:16]}"


def pass1_records(pool: list[dict[str, Any]], *, seed: int) -> list[dict[str, Any]]:
    """Flatten a pool into pass-1 lines, dropping every provenance field."""
    out: list[dict[str, Any]] = []
    for entry in pool:
        qid = str(entry["qid"])
        for candidate in entry.get("candidates", []):
            record = {
                "label_id": mint_label_id(qid, str(candidate["chunk_id"])),
                "qid": qid,
                "query": entry["query"],
                "query_language": entry.get("language"),
                "chunk_id": str(candidate["chunk_id"]),
                "doc": candidate.get("doc"),
                "source_type": candidate.get("source_type"),
                "chunk_language": candidate.get("language"),
                "section_path": candidate.get("section_path"),
                "text": candidate.get("text"),
            }
            out.append({k: record.get(k) for k in PASS1_FIELDS})
    _rng(seed, "pass1").shuffle(out)
    return out


def shard(records: list[dict[str, Any]], lanes: int) -> list[list[dict[str, Any]]]:
    """Round-robin into ``lanes`` shards — balanced in size and in query mix.

    Contiguous slicing would give a lane a few whole queries; round-robin over an already
    shuffled list keeps one lane from becoming "the RU lane" or "the html lane", so a lane-level
    quality problem cannot masquerade as a stratum effect.
    """
    if lanes < 1:
        raise ValueError("lanes must be >= 1")
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(lanes)]
    for i, record in enumerate(records):
        buckets[i % lanes].append(record)
    return buckets


def shard_by_grade(records: list[dict[str, Any]], lanes: int) -> list[list[dict[str, Any]]]:
    """OI-521 (session 113, lane L-PKD): a GRADE-STRATIFIED round-robin for pass-2 shards.

    ``shard`` deals the (already shuffled) records in their given order, so one lane can end up with few genuine
    grade-3 records and the transplant canaries then consume all of them (s112 lanes 02, 04, 07). This deals the
    grade >= 3 records first, then grade 2, then the rest, with ONE continuous rotation (sizes stay balanced to
    within one record), keeping the given order inside each band. Opt-in (``pass2 --stratify-grades``); ``shard``
    is unchanged.
    """
    if lanes < 1:
        raise ValueError("lanes must be >= 1")

    def _g(r: dict[str, Any]) -> int:
        try:
            return int(r.get("grade", 0))
        except (TypeError, ValueError):
            return 0

    ordered = (
        [r for r in records if _g(r) >= 3]
        + [r for r in records if _g(r) == 2]
        + [r for r in records if _g(r) < 2]
    )
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(lanes)]
    for i, record in enumerate(ordered):
        buckets[i % lanes].append(record)
    return buckets


def rejoin(
    records: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    fields: tuple[str, ...] = PASS2_FIELDS,
) -> list[dict[str, Any]]:
    """Restore the QUERY and CHUNK TEXT a pass-1 OUTPUT record does not carry (review M3).

    A pass-1 lane writes ``{label_id, qid, chunk_id, grade, quote, reason}``. Sharding those
    lines as-is gave a pass-2 lane nothing to audit against — and, because ``plant_canaries``
    needs ``text``, planted ZERO canaries, leaving the 0.70 acquiescence floor undefined (0/0)
    while the unit fixtures, which supply ``text`` by hand, went on passing. The re-join is by
    ``(qid, chunk_id)`` against the FROZEN pool — the same substrate the labels were made
    against — and the result is PROJECTED to ``fields``, so nothing the orchestrator happens to
    hold (a pool line's ``sources``) can leak into a lane (m9).
    """
    context = {
        (str(entry["qid"]), str(c["chunk_id"])): (entry, c)
        for entry in pool
        for c in entry.get("candidates", [])
    }
    out: list[dict[str, Any]] = []
    for record in records:
        key = (str(record.get("qid")), str(record.get("chunk_id")))
        found = context.get(key)
        merged = dict(record)
        if found is not None:
            entry, candidate = found
            merged = {
                **merged,
                "query": entry.get("query"),
                "query_language": entry.get("language"),
                "doc": candidate.get("doc"),
                "source_type": candidate.get("source_type"),
                "chunk_language": candidate.get("language"),
                "section_path": candidate.get("section_path"),
                "text": candidate.get("text"),
            }
        out.append({k: merged.get(k) for k in fields})
    return out


def pool_context(pool: list[dict[str, Any]]) -> tuple[dict[str, str], dict[str, list[str]]]:
    """``chunk_text_by_id`` and ``doc_siblings`` (same ``sha256``) — the transplant shape's input.

    Without these the CLI could only ever plant the inflation shape; the review found the
    degraded path pinned as if it were the expected one.
    """
    texts: dict[str, str] = {}
    by_doc: dict[str, list[str]] = {}
    for entry in pool:
        for c in entry.get("candidates", []):
            cid = str(c["chunk_id"])
            texts[cid] = str(c.get("text") or "")
            sha = str(c.get("sha256") or "")
            if sha and cid not in by_doc.setdefault(sha, []):
                by_doc[sha].append(cid)
    siblings: dict[str, list[str]] = {}
    for members in by_doc.values():
        for cid in members:
            siblings[cid] = [m for m in members if m != cid]
    return texts, siblings


def shard_nonce() -> str:
    """A fresh per-shard mint NONCE, recorded in the registry and in no shard.

    ⚠ **What actually protects the canaries is that a canary KEEPS the id of the record it
    replaced** (re-review M4/NEW-B): every id in a pass-2 shard is
    ``mint_label_id(qid, chunk_id, salt=nonce)`` for real labels and canaries alike, so no
    id-level computation separates anything — with the nonce in hand a recompute attack flags 0
    of N records, without it N of N. Both readings carry zero information.

    The nonce is therefore a NAMESPACE with defence-in-depth, not a cryptographic seal. Fix round
    2 derived it from the committed seed (``sha256("oi341-shard-secret|81|1")``), so the review
    recomputed all three lane values from the worktree alone and the "sealed" claim was false.
    It is now ``secrets.token_hex(16)``: unguessable, and its only copy is the registry — which
    the orchestrator keeps away from lanes as an ORCHESTRATION rule, not a guarantee this code
    can make.
    """
    return secrets.token_hex(16)


def plant_canaries(
    labels: list[dict[str, Any]],
    *,
    n: int,
    seed: int,
    chunk_text_by_id: dict[str, str] | None = None,
    doc_siblings: dict[str, list[str]] | None = None,
    secret: str = "",
    min_genuine_survivors: int = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Derive ~``n`` deliberately-wrong labels, REPLACING their source records.

    ``min_genuine_survivors`` (OI-521, session 113; default 0 = the previous behaviour byte for byte): with ``k > 0``
    the transplant pool is capped so that at least ``min(k, genuine grade-3 count)`` GENUINE grade-3 records stay in
    the shard un-planted — a lane that drops every grade-3 line is then separable from one that reads (it rejects
    the survivors). The registry then also records ``genuine_g3_before`` / ``transplanted`` /
    ``genuine_g3_survivors`` / ``genuine_ge2_survivors`` and ``survivor_guarantee`` (``met`` or ``unmet(<n>)`` when
    the shard held fewer than ``k`` genuine grade-3 records). Inflation sources are grade <= 1 by construction, so
    they never consume a grade >= 2 record.

    Returns ``(shard, registry)`` — the shard is the caller's label list with each canary
    substituted for the record it was derived from. Replacement (rather than adding beside)
    closes the duplicate-``(qid, chunk_id)`` tell (M4): a lane could otherwise spot the pair.

    ``secret`` re-mints EVERY record's ``label_id`` for this shard (see :func:`shard_secret`) —
    canaries and real labels alike, so the id is uninformative — and a canary **keeps the
    re-minted id of the record it replaced**. That second half is what repairs the accounting
    (re-review NEW-1): a canary with its own fresh id never appears in pass-1 output, so
    ``canaries_excluded`` read 0 while the replaced SOURCE, having no pass-2 verdict, was filed as
    a ``MISSING`` dispute — 36 of 36 disputes were canary sources, 15 real grade-3 labels were
    lost, and the dispute rate was fabricated. Keeping the id means the verdict lands on the right
    record and the fold drops registry ids as ``canary_replaced``, counted and never disputed.

    ``doc_siblings`` maps a chunk_id to other chunk_ids of the SAME document (for the transplant
    shape); ``chunk_text_by_id`` supplies their text. Both may be omitted — the transplant shape
    is then simply unavailable and the registry says so.
    """
    # Re-mint every id under this shard's secret FIRST, keeping the pass-1 id beside it so the
    # registry can state the mapping the fold needs.
    source_ids: dict[str, str] = {}
    minted: list[dict[str, Any]] = []
    for record in labels:
        new_id = mint_label_id(str(record["qid"]), str(record["chunk_id"]), salt=secret)
        source_ids[new_id] = str(record["label_id"])
        minted.append({**record, "label_id": new_id})
    labels = minted
    rng = _rng(seed, "canaries")
    inflation_pool = [x for x in labels if int(x.get("grade", 0)) <= 1 and x.get("text")]
    transplant_pool = [x for x in labels if int(x.get("grade", 0)) >= 3]
    rng.shuffle(inflation_pool)
    rng.shuffle(transplant_pool)
    genuine_g3_before = len(transplant_pool)
    if min_genuine_survivors > 0:
        transplant_pool = transplant_pool[: max(0, genuine_g3_before - min_genuine_survivors)]
    # M4: a canary's `reason` is drawn from the REAL reason vocabulary of this shard, so the
    # reason field cannot separate canaries either. Falls back to a neutral phrasing only when
    # the shard carries no graded reason at all.
    real_reasons = sorted(
        {
            str(x["reason"])
            for x in labels
            if x.get("reason") and int(x.get("grade", 0)) >= 2 and "reason" in x
        }
    )
    reason_rng = _rng(seed, "canary-reasons")

    def _reason(source: dict[str, Any]) -> str:
        if real_reasons:
            return reason_rng.choice(real_reasons)
        return str(source.get("reason") or "carries the answer to the question")

    canaries: list[dict[str, Any]] = []
    replaced: dict[str, dict[str, Any]] = {}
    shapes: dict[str, int] = {"grade_inflation": 0, "quote_transplant": 0}
    i = j = 0
    while len(canaries) < n and (i < len(inflation_pool) or j < len(transplant_pool)):
        made = False
        if len(canaries) < n and i < len(inflation_pool):
            source = inflation_pool[i]
            i += 1
            quote = _some_sentence(str(source.get("text") or ""), rng)
            if quote:
                canary = {
                    **source,
                    "grade": 3,
                    "quote": quote,
                    "reason": _reason(source),
                    "_shape": "grade_inflation",
                }
                canaries.append(canary)
                replaced[str(source["label_id"])] = canary
                shapes["grade_inflation"] += 1
                made = True
        if len(canaries) < n and j < len(transplant_pool):
            source = transplant_pool[j]
            j += 1
            sibling_quote = _sibling_quote(source, chunk_text_by_id, doc_siblings)
            if sibling_quote:
                canary = {
                    **source,
                    "quote": sibling_quote,
                    "reason": _reason(source),
                    "_shape": "quote_transplant",
                }
                canaries.append(canary)
                replaced[str(source["label_id"])] = canary
                shapes["quote_transplant"] += 1
                made = True
        if not made and i >= len(inflation_pool) and j >= len(transplant_pool):
            break
    shard_out = [
        {k: v for k, v in replaced.get(str(x["label_id"]), x).items() if k != "_shape"}
        for x in labels
    ]
    registry: dict[str, Any] = {
        "generated_utc": datetime.now(UTC).isoformat(),
        "seed": seed,
        "requested": n,
        "realised": len(canaries),
        "shapes": shapes,
        "catch_rate_floor": 0.70,
        "note": (
            "The catch rate is read against REALISED, never against requested: the feasible pool "
            "caps the count. A pass-2 lane below the floor is DISCARDED and re-run."
        ),
        "secret": secret,
        "id_mint_rule": (
            "every pass-2 label_id is mint_label_id(qid, chunk_id, salt=secret) with the SEALED "
            "per-shard secret above; a canary keeps the re-minted id of the record it replaced, "
            "so the id separates nothing and the pass-2 verdict lands on the right record"
        ),
        "canaries": [
            {
                "label_id": c["label_id"],
                "source_label_id": source_ids.get(str(c["label_id"]), str(c["label_id"])),
                "qid": c["qid"],
                "chunk_id": c["chunk_id"],
                "shape": c["_shape"],
            }
            for c in canaries
        ],
    }
    if min_genuine_survivors > 0:
        canary_ids = {str(c["label_id"]) for c in canaries}
        genuine = [x for x in shard_out if str(x["label_id"]) not in canary_ids]
        g3 = sum(1 for x in genuine if int(x.get("grade", 0)) >= 3)
        want = min(min_genuine_survivors, genuine_g3_before)
        registry["min_genuine_survivors"] = min_genuine_survivors
        registry["genuine_g3_before"] = genuine_g3_before
        registry["transplanted"] = shapes["quote_transplant"]
        registry["genuine_g3_survivors"] = g3
        registry["genuine_ge2_survivors"] = sum(1 for x in genuine if int(x.get("grade", 0)) >= 2)
        registry["survivor_guarantee"] = "met" if g3 >= min_genuine_survivors else f"unmet({g3})"
        if g3 < want:  # the cap is the mechanism; a violation is a code defect, never data
            raise RuntimeError(f"transplant cap violated: {g3} genuine grade-3 survivors < {want}")
    return shard_out, registry


def _sentences(text: str) -> list[str]:
    """Verbatim sentence-ish substrings of the chunk, in order."""
    stripped = text.strip()
    if not stripped:
        return []
    parts: list[str] = []
    start = 0
    for i, ch in enumerate(stripped):
        if ch == "." and i + 1 < len(stripped) and stripped[i + 1] in " \n":
            candidate = stripped[start : i + 1].strip()
            if len(candidate) >= 40:
                parts.append(candidate)
            start = i + 1
    tail = stripped[start:].strip()
    if len(tail) >= 40:
        parts.append(tail)
    return parts or [stripped[:200]]


def _some_sentence(text: str, rng: random.Random) -> str:
    """A verbatim substring that is NOT an answer, from a RANDOM position (re-review NEW-D).

    Always taking the LEADING sentence gave a lane a text-level heuristic:
    ``text.startswith(quote) -> LABEL_WRONG`` caught ~58 % of canaries at ~15 % false positives on
    real labels (whose quotes sit at random offsets). Drawing the position removes the asymmetry.
    """
    parts = _sentences(text)
    return rng.choice(parts) if parts else ""


def _first_sentence(text: str) -> str:
    """The transplant shape's sibling quote — position is irrelevant there (another chunk)."""
    parts = _sentences(text)
    return parts[0] if parts else ""


def _sibling_quote(
    source: dict[str, Any],
    chunk_text_by_id: dict[str, str] | None,
    doc_siblings: dict[str, list[str]] | None,
) -> str | None:
    if not chunk_text_by_id or not doc_siblings:
        return None
    for sibling in doc_siblings.get(str(source.get("chunk_id")), []):
        text = chunk_text_by_id.get(sibling, "")
        quote = _first_sentence(text)
        if quote and quote not in str(source.get("text") or ""):
            return quote
    return None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _read_jsonl(paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in paths:
        for line in path.read_text(encoding="utf-8").split("\n"):
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _write_shards(
    buckets: list[list[dict[str, Any]]], out_dir: Path, prefix: str, *, lane_offset: int = 0
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, bucket in enumerate(buckets, start=1 + lane_offset):
        path = out_dir / f"{prefix}-lane{i:02d}.jsonl"
        path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in bucket), encoding="utf-8"
        )
        print(f"{path}: {len(bucket)} lines")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("pass_name", choices=("pass1", "pass2", "pass3"))
    ap.add_argument("--pool", type=Path, help="pass1: the frozen pool.jsonl")
    ap.add_argument("--labels", type=Path, nargs="*", help="pass2: pass-1 output files")
    ap.add_argument("--additions", type=Path, nargs="*", help="pass3: pass-2 addition files")
    ap.add_argument("--lanes", type=int, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=81)
    ap.add_argument("--canaries-per-shard", type=int, default=12)
    ap.add_argument(
        "--min-canaries",
        type=int,
        default=6,
        help="refuse to write a pass-2 shard that realised fewer (the floor needs a denominator)",
    )
    ap.add_argument("--registry", type=Path, help="pass2: where the canary registry is written")
    ap.add_argument(
        "--min-genuine-survivors",
        type=int,
        default=None,
        help=(
            "pass2 (OI-521; REQUIRED by OI-410): never transplant below this many GENUINE "
            "grade-3 records per shard. Every new round passes 2; an explicit 0 reproduces a pre-OI-521 round "
            "byte for byte. Omitting it REFUSES"
        ),
    )
    ap.add_argument(
        "--stratify-grades",
        action="store_true",
        help="pass2 (OI-521): deal grade>=3, then grade 2, then the rest across lanes (shard_by_grade)",
    )
    ap.add_argument(
        "--lane-offset",
        type=int,
        default=0,
        help=(
            "number the lanes (file names AND registry `lane` ids) from 1 + offset. A RE-POOL round "
            "(W8-2 step 5, session 86) passes its registry to the fold BESIDE the session-81 one, and "
            "the fold refuses a duplicate lane id — the S81 round used lanes 1–8, so a later round "
            "starts at --lane-offset 8"
        ),
    )
    args = ap.parse_args(argv)

    if args.pass_name == "pass1":
        if not args.pool:
            print("pass1 needs --pool", file=sys.stderr)
            return 2
        records = pass1_records(_read_jsonl([args.pool]), seed=args.seed)
        _write_shards(
            shard(records, args.lanes), args.out_dir, "pass1", lane_offset=args.lane_offset
        )
        return 0

    if args.pass_name == "pass2":
        if not args.labels or not args.pool:
            print("pass2 needs --labels AND --pool (the re-join source)", file=sys.stderr)
            return 2
        if not args.registry:
            print("pass2 needs --registry (never inside a lane's shard directory)", file=sys.stderr)
            return 2
        if args.min_genuine_survivors is None or args.min_genuine_survivors < 0:
            # OI-410 (W9F-40): the survivor cap is the harness guard against canary planting consuming a small
            # shard's whole grade-3 supply; it is computed per shard AFTER the pool restriction. Opt-in let a
            # runline plant unguarded, so the value must now be stated.
            print(
                "REFUSED: pass2 needs an explicit --min-genuine-survivors >= 0 (OI-410: 2 for every new round; "
                "0 only to reproduce a pre-OI-521 round)",
                file=sys.stderr,
            )
            return 2
        pool = _read_jsonl([args.pool])
        labels = rejoin(_read_jsonl(list(args.labels)), pool, fields=PASS2_FIELDS)
        texts, siblings = pool_context(pool)
        buckets = (
            shard_by_grade(labels, args.lanes)
            if args.stratify_grades
            else shard(labels, args.lanes)
        )
        registries: list[dict[str, Any]] = []
        planted: list[list[dict[str, Any]]] = []
        for i, bucket in enumerate(buckets, start=1 + args.lane_offset):
            shard_out, registry = plant_canaries(
                bucket,
                n=args.canaries_per_shard,
                seed=args.seed + i,
                chunk_text_by_id=texts,
                doc_siblings=siblings,
                secret=shard_nonce(),
                min_genuine_survivors=args.min_genuine_survivors,
            )
            registry["lane"] = i
            registries.append(registry)
            if registry["realised"] < args.min_canaries:
                print(
                    f"REFUSED: lane {i} realised {registry['realised']} canaries "
                    f"(< --min-canaries {args.min_canaries}) — the 0.70 acquiescence floor would "
                    f"be undefined and the pass would measure nothing",
                    file=sys.stderr,
                )
                return 2
            _rng(args.seed, "pass2", str(i)).shuffle(shard_out)
            planted.append(shard_out)
        _write_shards(planted, args.out_dir, "pass2", lane_offset=args.lane_offset)
        args.registry.parent.mkdir(parents=True, exist_ok=True)
        args.registry.write_text(
            json.dumps({"lanes": registries}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"canary registry -> {args.registry}")
        return 0

    if not args.additions or not args.pool:
        print("pass3 needs --additions AND --pool (the re-join source)", file=sys.stderr)
        return 2
    additions = rejoin(_read_jsonl(list(args.additions)), _read_jsonl([args.pool]), PASS2_FIELDS)
    _rng(args.seed, "pass3").shuffle(additions)
    _write_shards(shard(additions, args.lanes), args.out_dir, "pass3", lane_offset=args.lane_offset)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
