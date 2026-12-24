"""Assemble the record a test card scores from the result lines of every leg of one split.

The record is the card's rows (d3card's row shape) and the reading context its guards read (d3card.CONTEXT_KEYS):
``identity_start`` / ``identity_end`` (the pinned fields of the serve at the first leg's start and, when every leg
saw that same MODEL at both ends (root and settings; an engine-build move is report-only, EVAL.34: the builds are then
listed in ``engine_builds``), the same; otherwise the differing identity, or None when a leg was void, when a
leg opened and never closed (killed hard: its answers have no end identity), or when a result line names no closed
leg),
``request_errors`` (request errors plus unscorable answers), ``reader_agreement`` (from the manifest; held-out only),
``second_calls`` and ``variant_calls`` (rows of the two slices). Beside them: the per-language strata of the card's
languages (every one named, 0 rows included), the personal-plane row, the call counts, the legs, and the stamps.

The record carries ids, labels, probabilities and diagnostics only: no state, no raw engine JSON, no corpus text.
It is written under the run root's local-only folder all the same (item ids of a gold pack are label ids).
It is canonical JSON, so two runs of the same pack give the same bytes outside the ``legs`` entry.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from d3trials.contract import SIGNATURE_BRANCH, SIGNATURE_COMMIT, SIGNATURE_PATH
from d3trials.driver import leg_dir, plan_calls, read_lines, read_stages, result_lines
from d3trials.pack import Pack
from d3trials.spec import Row, TrialSpec, Unscorable, load_questions, wire_sha256
from km.common.config import DECIDE_PIN_BUILD_FIELDS, decide_same_model


class RecordIncomplete(RuntimeError):
    """Some planned call of the split has no result line yet (a shard not run, or an interrupted leg)."""


@dataclass(frozen=True)
class _Answer:
    type: str
    probabilities: dict[str, float]
    confidence: float | None
    p_yes: float | None
    choice: str | None
    label_mass: float | None
    argmax_is_label: bool | None


def record_bytes(rec: dict[str, Any]) -> bytes:
    return (json.dumps(rec, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def _legs(lines: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], set[str]]:
    """The legs of a split from legs.jsonl: every close line, then every leg that opened and never closed (marked
    ``unclosed``); and the ids of the closed legs."""
    closed = [ln for ln in lines if ln.get("event") == "close"]
    shut = {ln.get("leg") for ln in closed}
    unclosed = [
        {**ln, "unclosed": True}
        for ln in lines
        if ln.get("event") == "open" and ln.get("leg") not in shut
    ]
    return closed + unclosed, {str(x) for x in shut}


def _identity(legs: list[dict[str, Any]], unbracketed: bool) -> tuple[Any, Any]:
    """(identity_start, identity_end) of the record. EVAL.34 (owner R-146-32): legs that saw the same MODEL (root and
    settings) are one serve whatever their engine builds, so the end is the start; the builds stay in each leg's
    whole identity and in the record's ``engine_builds`` (:func:`_engine_builds`)."""
    if not legs:
        return None, None
    start = legs[0]["identity_start"]
    if unbracketed or any(lg.get("unclosed") for lg in legs):
        return start, None
    if start is not None and all(
        decide_same_model(lg["identity_start"], start)
        and decide_same_model(lg["identity_end"], start)
        for lg in legs
    ):
        return start, start
    if any(lg["void"] or lg["identity_end"] is None for lg in legs):
        return start, None
    other = next(
        x
        for lg in legs
        for x in (lg["identity_start"], lg["identity_end"])
        if not decide_same_model(x, start)
    )
    return start, other


def _engine_builds(legs: list[dict[str, Any]]) -> list[str] | None:
    """The distinct engine builds the legs' identities name, or None when there is at most one (a single-build
    record keeps its bytes: the key is added only when the legs saw more than one build, EVAL.34)."""
    seen = {
        str(ident[k])
        for lg in legs
        for ident in (lg.get("identity_start"), lg.get("identity_end"))
        if isinstance(ident, dict)
        for k in DECIDE_PIN_BUILD_FIELDS
        if ident.get(k) is not None
    }
    return sorted(seen) if len(seen) > 1 else None


def assemble(spec: TrialSpec, pack: Pack, split: str, run_root: Path) -> dict[str, Any]:
    out = leg_dir(run_root, spec, split)
    plan_file = out / "plan.json"
    if not plan_file.exists():
        raise RecordIncomplete(f"{spec.trial} {split}: no leg was run in this run root")
    stored = json.loads(plan_file.read_text(encoding="utf-8"))
    stages = read_stages(out)
    try:
        planned = plan_calls(spec, pack, split, stages)
    except ValueError as exc:
        raise ValueError(
            f"{spec.trial} {split}: the run root's plan is not this pack's ({exc})"
        ) from exc
    if stored.get("pack") != pack.name or stored.get("calls") != [
        [c.cid, c.item_id, c.kind] for c in planned
    ]:
        raise ValueError(f"{spec.trial} {split}: the run root's plan is not this pack's")
    by: dict[str, dict[str, Any]] = {}
    for ln in result_lines(out):
        if ln["cid"] in by:
            raise ValueError(f"{spec.trial} {split}: two result lines for call {ln['cid']}")
        by[ln["cid"]] = ln
    missing = [c for c in planned if c.cid not in by]
    if missing:
        raise RecordIncomplete(
            f"{spec.trial} {split}: {len(missing)} of {len(planned)} planned calls have no result line"
        )
    items = {it["id"]: it for it in pack.split(split)}
    errors: Counter[str] = Counter()
    sliced: dict[str, list[Row]] = {k: [] for k in ("main", "second", "variant")}
    for c in planned:
        ln = by[c.cid]
        if "error" in ln:
            errors[str(ln["error"])] += 1
            continue
        try:
            answers = {q: _Answer(**a) for q, a in ln["answers"].items()}
            r = spec.row(items[c.item_id], answers)
        except (Unscorable, KeyError):
            errors["unscorable"] += 1
            continue
        sliced[c.kind].append(r)
    for rows in sliced.values():
        rows.sort(key=lambda r: r["id"])
    lines = read_lines(out / "legs.jsonl") if (out / "legs.jsonl").exists() else []
    legs, shut = _legs(lines)
    # an answer is bracketed only when the leg that sent it closed (CLAUDE.md recurring mistake 5)
    unbracketed = any(str(ln.get("leg")) not in shut for ln in by.values())
    id_start, id_end = _identity(legs, unbracketed)
    builds = _engine_builds(legs)
    questions = load_questions(spec)
    filed = {qid: wire_sha256(q) for qid, q in questions.items()}
    built = [lg.get("question_sha256") for lg in legs]
    if any(b != filed for b in built):
        raise ValueError(
            f"{spec.trial} {split}: a leg sent questions whose wire stamps are not the card's {filed}: {built}"
        )
    requests = {k: sum(1 for c in planned if c.kind == k) for k in ("main", "second", "variant")}
    variant_differs = sum(
        1 for c in planned if c.kind == "variant" and by[c.cid].get("variant_differs")
    )
    rows = sliced["main"]
    langs = list(spec.langs) + sorted({r["lang"] for r in rows} - set(spec.langs))
    strata = {
        lang: {
            "rows": sum(1 for r in rows if r["lang"] == lang),
            "by_cls": dict(sorted(Counter(r["cls"] for r in rows if r["lang"] == lang).items())),
        }
        for lang in langs
    }
    return {
        "trial": spec.trial,
        "card": spec.card,
        "card_stamp": spec.card_stamp,
        "site": spec.site,
        "split": split,
        "signature": {"branch": SIGNATURE_BRANCH, "path": SIGNATURE_PATH},
        "signature_commit": SIGNATURE_COMMIT,
        "question_sha256": filed,
        "pack": {
            "name": pack.name,
            "manifest_sha256": pack.manifest_sha256,
            "dev_sha256": pack.split_sha256("dev") if spec.needs_fit else None,
            "split_sha256": pack.split_sha256(split),
        },
        "variant_slice": spec.variant_note if split == spec.scored_split else None,
        "calls": {
            "planned": len(planned),
            "requests": requests,
            "passes": len(planned) * len(questions),
            "answered": sum(len(v) for v in sliced.values()),
            "errors": dict(sorted(errors.items())),
            "stages": [len(x) for x in stages] if stages else [len(pack.split(split))],
            # variant calls whose wire bytes differ from their main call's (report-only; finding 7 of review r1)
            "variant_differs": variant_differs,
        },
        "rows": rows,
        "context": {
            "identity_start": id_start,
            "identity_end": id_end,
            "request_errors": sum(errors.values()),
            "reader_agreement": pack.reader_agreement if split == spec.scored_split else None,
            "second_calls": sliced["second"],
            "variant_calls": sliced["variant"],
            # EVAL.34: the builds pooled in this record, named (only when there is more than one)
            **({"engine_builds": builds} if builds is not None else {}),
        },
        "strata": strata,
        "personal_plane": {
            "pack_store": "corpus",
            "personal_items": sum(1 for it in pack.items if it.get("store", "corpus") != "corpus"),
            "rule": "frozen CORPUS pack only (card section 7): no personal content is read, sent or recorded; "
            "a pack item of another store is refused at load",
        },
        "latency": "client wall time only, per leg; latency of record comes from the gateway ledger",
        "legs": legs,
    }


def write_record(rec: dict[str, Any], run_root: Path) -> Path:
    p = Path(run_root) / "local-only" / f"record-{rec['trial']}-{rec['split']}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(record_bytes(rec))
    return p
