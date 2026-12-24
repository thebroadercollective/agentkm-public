"""The final SET BUILDER and the ITEM AUDIT of the S1 passage read (card sections 3 and 4; stage 2).

The sets themselves are built by the card's pinned first form (card-s1/c2_items.py: `build`, `b_chunks`, `bplus`,
`is_p1`, `h`), imported, never copied. What this module adds is what the first form left to the real pack:

  arm reads     B and B+ need the store. They are read ONCE on a read-only session (the first form's own statements)
                and written to a local-only file, so the build itself is pure and can be repeated byte for byte.
  dispositions  (card section 4, the same words)
                capture outcome "ok" -> used; "empty_selection" (an empty pool) -> the question holds no BASE, SIB, A
                or T pair, whatever it does hold is read as usual; "error" (after its one re-capture) -> the question
                is left out and counted, more than 5 left out returns to the controller; any other outcome refuses.
                Either capture counts: today's levers or K's. The "one re-capture" of an erroring question is
                the controller's own step before this builder runs: the builder trusts the capture file it is
                given and cannot tell that a re-capture happened, so the run log records it.
                an item with no block, an empty text or over 20,000 bytes -> left out of EVERY set and counted; it is
                dropped after the pick and is not replaced. "Empty" is read as empty to a reader: nothing left once
                whitespace and format codepoints are removed (the first form tested ASCII whitespace only).
                a likely-not-covered (NC) question holds the ARM sets only (A, T, B, B+, K), as cost.py counts it.
  the items     one row per (question, passage) with ALL its set marks (a passage reached through two sets is one
                item, labelled once), its language-pair class and the question's style.
  the volumes   the per-question counts carry.py, c4_power.py and cost.py read, AFTER the drops.

Outputs: `local-only/items.jsonl` (text), `set-manifest.json` (ids, set marks, shas, counts; no text),
`set-volumes.json` and `set-audit.txt` (counts only)."""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from . import pins
from .pins import Refused

STRATA = ("DOC", "SUBJ", "NC")
SCOPES = ("planned", "doc-block", "subj-block")
METER_SCOPES = (
    *SCOPES,
    "repair",
)  # a rescue is staged under "repair": outside every block and the planned read
ARM_SETS = ("A", "T", "B", "B+", "K")
MAX_LEFT_OUT = 5  # more than this many questions left out returns to the controller
AUDIT_STOP = 0.02  # more than 2 failing items in 100 stops the step
STATEMENT_TIMEOUT = "60s"


def item_fault(blk: Mapping[str, Any] | None, max_bytes: int) -> str | None:
    """Why an item cannot be shown to a reader, or None."""
    if blk is None:
        return "no block"
    t = str(blk.get("text") or "")
    if not any(not ch.isspace() and unicodedata.category(ch) != "Cf" for ch in t):
        return "empty"
    if len(t.encode("utf-8")) > max_bytes:
        return "over 20,000 bytes"
    return None


def arm_read(conn: Any, row: Mapping[str, Any], expect_db: str) -> dict[str, Any]:
    """B's and B+'s passages for one question, with the blocks the pool does not already hold. Read-only; the first
    form's statements (c2_items.audit), one transaction a question, rolled back."""
    from sqlalchemy import text

    c2 = pins.c2()
    pool = {x["chunk_id"] for x in row["pool"]}
    seld = {x["block"].get("doc_id") for x in row["pool"] if x["selected"]}
    c2.assert_read_only(conn, expect_db)
    conn.execute(text(f"SET LOCAL statement_timeout='{STATEMENT_TIMEOUT}'"))
    ms = c2.match_entities(conn, [c2.normalize_query(row["question"])], None, c2.MATCH)
    b_ids = c2.b_chunks(conn, [m for m in ms if m.admitted], seld)
    bp_ids = c2.b_chunks(conn, c2.bplus(ms), seld)
    need = list(dict.fromkeys(cid for cid in (*b_ids, *bp_ids) if cid not in pool))
    fetched: dict[str, Any] = {}
    if need:
        try:
            fetched = {
                str(b.chunk_id): c2.block_record(b)
                for b in c2.build_blocks(conn, [UUID(x) for x in need])
            }
        except LookupError:
            fetched = {}
    conn.rollback()
    return {"qid": row["qid"], "B": b_ids, "B+": bp_ids, "blocks": fetched}


def question_sets(
    row: Mapping[str, Any],
    krow: Mapping[str, Any] | None,
    arm: Mapping[str, Any],
    stratum: str,
) -> dict[str, Any]:
    """One question's sets after the registered drops. Pure.
    Returns {sets, blocks, notes, faults {pid: why}, picked {set: n before the drops}, record (the volume row)}."""
    c2 = pins.c2()
    sets, blocks, notes = c2.build(row, krow, arm["B"], arm["B+"], arm["blocks"])
    if stratum == "NC":
        sets = {s: (list(v) if s in ARM_SETS else []) for s, v in sets.items()}
    picked = {s: len(sets[s]) for s in c2.ORDER}
    faults: dict[str, str] = {}
    fault_marks: Counter[tuple[str, str]] = Counter()
    for s in c2.ORDER:
        for cid in sets[s]:
            why = item_fault(blocks.get(cid), c2.MAX_B)
            if why is not None:
                faults[cid] = why
                fault_marks[(s, why)] += 1
    kept = {s: [cid for cid in sets[s] if cid not in faults] for s in c2.ORDER}
    qlang = row.get("query_language")
    rec: dict[str, Any] = {
        "nc": bool((row.get("top_score") or 0) < 0.1),
        "sel_docs": notes["sel_docs"],
        "sel_p1": notes["sel_p1"],
        "clean_p1": notes["clean_p1"],
        "capcut_p1": notes["capcut_p1"],
        "sib_p1": notes["sib_p1"],
        "rest_all": notes["rest_all"],
        "order": c2.h("interim", row["qid"]),
    }
    seen: dict[str, list[str]] = {}
    for s in c2.ORDER:
        rec[s] = len(kept[s])
        rec[s + "_p1"] = sum(c2.is_p1(qlang, blocks[cid]) for cid in kept[s])
        for cid in kept[s]:
            seen.setdefault(cid, []).append(s)
    rec["pairs"] = len(seen)
    rec["pairs_no_base"] = len(set(seen) - set(kept["BASE"]))
    return {
        "sets": kept,
        "marks": seen,
        "blocks": blocks,
        "notes": notes,
        "faults": faults,
        "fault_marks": fault_marks,
        "picked": picked,
        "record": rec,
    }


def _index(rows: Sequence[Mapping[str, Any]], what: str) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for r in rows:
        if r["qid"] in out:
            raise Refused(f"{what}: a question occurs twice")
        out[r["qid"]] = r
    return out


def build(
    pack: Sequence[Mapping[str, Any]],
    capture: Sequence[Mapping[str, Any]],
    k_capture: Sequence[Mapping[str, Any]],
    arm_reads: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The frozen sets of a pack. ``pack`` rows: {qid, question, stratum, scope}, in the pack's pinned order.
    Returns {items (text-bearing rows), manifest_rows (ids and marks), volumes, audit (counts), lines}."""
    c2 = pins.c2()
    cap, kcap, arms = (
        _index(capture, "capture"),
        _index(k_capture, "K capture"),
        _index(arm_reads, "arm reads"),
    )
    if len({q["qid"] for q in pack}) != len(pack):
        raise Refused("pack: a question occurs twice")
    items: list[dict[str, Any]] = []
    manifest_rows: list[dict[str, Any]] = []
    volumes: dict[str, list[dict[str, Any]]] = {}
    left_out: Counter[str] = Counter()
    n_items: Counter[str] = Counter()
    faults: Counter[tuple[str, str]] = Counter()
    notes: Counter[tuple[str, str]] = Counter()
    lang: Counter[str] = Counter()
    by_stratum: Counter[str] = Counter()
    question_docs: dict[str, list[str]] = {}
    empty_pool = 0
    for q in pack:
        qid, stratum, scope = q["qid"], q["stratum"], q["scope"]
        if stratum not in STRATA or scope not in SCOPES:
            raise Refused("pack: an unknown stratum or scope")
        if not str(q.get("question") or "").strip():
            raise Refused("pack: an empty question")
        row, krow = cap.get(qid), kcap.get(qid)
        if row is None or krow is None:
            raise Refused(
                "a pack question has no capture row (today's levers or K's): capture it first"
            )
        if row["question"] != q["question"] or krow["question"] != q["question"]:
            raise Refused("a capture row holds another question text than the pack's")
        gone = False
        for which, r in (("today's levers", row), ("K's levers", krow)):
            if r["outcome"] == "error":
                left_out[f"capture error ({which})"] += 1
                gone = True
            elif r["outcome"] not in ("ok", "empty_selection"):
                raise Refused(f"capture outcome {r['outcome']!r} has no registered disposition")
        if gone:
            continue
        if qid not in arms:
            raise Refused("a pack question has no arm read (B, B+): run the arm reads first")
        empty_pool += not row["pool"]
        qs = question_sets(row, krow, arms[qid], stratum)
        by_stratum[stratum] += 1
        # every document the question's pool or an arm reached: what a planted passage must stay clear of
        question_docs[qid] = sorted(
            {str(b["doc_id"]) for b in qs["blocks"].values() if b.get("doc_id")}
        )
        volumes.setdefault(stratum, []).append(qs["record"])
        for s in c2.ORDER:
            n_items[s] += qs["picked"][s]
        faults.update(qs["fault_marks"])
        qlang = row.get("query_language")
        for pid, marks in qs["marks"].items():
            blk = qs["blocks"][pid]
            text = str(blk.get("text") or "")
            lang[blk.get("language") or "?"] += 1
            for s in marks:
                if blk.get("visual"):
                    notes[(s, "visual")] += 1
                if len(text.encode("utf-8")) < c2.THIN_B:
                    notes[(s, "thin")] += 1
            mrow = {
                "qid": qid,
                "pid": pid,
                "stratum": stratum,
                "scope": scope,
                "pclass": "P1" if c2.is_p1(qlang, blk) else "P2",
                "sets": list(marks),
            }
            manifest_rows.append(mrow)
            items.append(
                {
                    **mrow,
                    "question": q["question"],
                    "query_language": qlang or "en",
                    "doc_id": blk.get("doc_id"),
                    "doc": blk.get("doc_title"),
                    "source_type": blk.get("source_type"),
                    "chunk_language": blk.get("language"),
                    "text": text,
                }
            )
    n_all, n_bad = sum(n_items.values()), sum(faults.values())
    n_left = sum(left_out.values())
    audit = {
        "questions": len(pack),
        "questions_built": sum(by_stratum.values()),
        "by_stratum": dict(sorted(by_stratum.items())),
        "left_out": dict(sorted(left_out.items())),
        "empty_pool": empty_pool,
        "items": n_all,
        "failing": n_bad,
        "failing_share": (n_bad / n_all) if n_all else 0.0,
        "failing_by_set_and_class": {f"{s} {why}": n for (s, why), n in sorted(faults.items())},
        "pairs": len(manifest_rows),
        "pairs_by_stratum": dict(sorted(Counter(r["stratum"] for r in manifest_rows).items())),
        "p1_pairs": sum(r["pclass"] == "P1" for r in manifest_rows),
    }
    order = c2.ORDER
    lines = [
        f"S1 SETS questions in the pack {len(pack)} | built {audit['questions_built']} "
        + " ".join(f"{s} {n}" for s, n in sorted(by_stratum.items()))
        + f" | left out {n_left}"
        + (
            ""
            if not left_out
            else " (" + "; ".join(f"{k} {v}" for k, v in sorted(left_out.items())) + ")"
        )
        + f" | questions with an empty pool {empty_pool}",
        "S1 SETS items per set, as picked: " + " ".join(f"{s} {n_items[s]}" for s in order),
        f"S1 ITEM AUDIT items failing {n_bad} of {n_all}"
        + (
            ""
            if not faults
            else " | " + " | ".join(f"{s} {why} {n}" for (s, why), n in sorted(faults.items()))
        )
        + " | each is left out of every set and counted, never replaced",
        "S1 ITEM AUDIT counted, not failed: visual passages "
        + " ".join(f"{s} {notes[(s, 'visual')]}" for s in order)
        + " | thin passages (under 200 bytes) "
        + " ".join(f"{s} {notes[(s, 'thin')]}" for s in order),
        f"S1 SETS distinct pairs kept {len(manifest_rows)} "
        + " ".join(f"{s} {n}" for s, n in audit["pairs_by_stratum"].items())
        + f" | P1 pairs {audit['p1_pairs']} | passage languages: "
        + " ".join(f"{k} {v}" for k, v in sorted(lang.items(), key=lambda kv: (-kv[1], kv[0]))),
    ]
    if n_left > MAX_LEFT_OUT:
        raise Refused(
            f"{n_left} questions left out on a capture error (more than {MAX_LEFT_OUT}): the pack returns to the controller"
        )
    return {
        "items": items,
        "manifest_rows": manifest_rows,
        "volumes": volumes,
        "question_docs": question_docs,
        "audit": audit,
        "lines": lines,
    }


def write(out_dir: Path, built: Mapping[str, Any], inputs: Mapping[str, str]) -> dict[str, Any]:
    """Freeze a build: written once. ``inputs`` {name: sha256} of the pack, the two captures and the arm reads."""
    import json

    out_dir = out_dir.resolve()
    items_p = pins.local_only(out_dir / "local-only" / "items.jsonl")
    pins.excl_write(items_p, pins.dump_jsonl(built["items"]))
    docs_p = pins.local_only(out_dir / "local-only" / "question-docs.json")
    pins.excl_write(docs_p, json.dumps(built["question_docs"], sort_keys=True))
    vol_p = out_dir / "set-volumes.json"
    pins.excl_write(vol_p, json.dumps(built["volumes"], sort_keys=True))
    pins.excl_write(out_dir / "set-audit.txt", "\n".join(built["lines"]) + "\n")
    manifest = {
        "card_sha256": pins.PINS[pins.CARD],
        "builder_sha256": pins.PINS[f"{pins.CARD_REL}/c2_items.py"],
        "kit_sha256": pins.kit_sha(),
        "inputs": dict(sorted(inputs.items())),
        "items_sha256": pins.sha_file(items_p),
        "question_docs_sha256": pins.sha_file(docs_p),
        "volumes_sha256": pins.sha_file(vol_p),
        "audit": built["audit"],
        "pairs": built["manifest_rows"],
    }
    man_p = out_dir / "set-manifest.json"
    pins.excl_write(man_p, json.dumps(manifest, sort_keys=True, indent=1) + "\n")
    return {"manifest": str(man_p), "manifest_sha256": pins.sha_file(man_p), **built["audit"]}
