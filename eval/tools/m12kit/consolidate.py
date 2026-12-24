"""M12 KIT: THE LABEL FILE (B2; CONTRACT-S3A section 4.5; CARD-XPROMPT 7.1 READS / MAP; the pinned m12 schema).

label_file(rules, units_doc, fold, plants_result) -> the pinned "xp-m12-labels/1" document the pinned m12.score reads:
  {"schema", "addendum_sha256": rules m12.addendum_sha256, "units": [{"chunk_id", "surface", "reads": [{"kind",
  "type"}, ...]}], "known_answer": {"planted", "missed", "stop"}}
  - one row a REAL item the fold read (plants are never a row): its chunk_id and surface from units.label_key, its
    reads in slot order 1, 2, 3 (a third only where one was read);
  - the final label is NOT computed here: the pinned m12.final_label / m12.score consolidate (no re-implementation);
    each row is passed through m12.final_label once so a malformed read refuses before anything is written;
  - known_answer from plants.check (the ROWS kit's stop rule, N7).
REFUSES (nothing written) when the fold is not complete (a shard unaudited or pending, a re-issue or a third read owed,
an EXHAUSTED item: a STOP to the controller, never a default label), when a (chunk, surface) would be labelled twice,
or when the known-answer check is not ready. write(lo, doc) writes local-only/labels/labels.json (LANE.09).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from m12kit import collect, plants, trigger
from m12kit.common import Refused, dumps, write_text

LABEL_KEYS = ("schema", "addendum_sha256", "units", "known_answer")


def label_file(
    rules: Mapping[str, Any],
    units_doc: Mapping[str, Any],
    fold: Mapping[str, Any],
    plants_result: Mapping[str, Any],
) -> dict[str, Any]:
    M = trigger.m12()
    MG = trigger.margins()
    why = collect.complete(fold)
    if why:
        raise Refused("consolidate: the fold is not complete: " + "; ".join(why))
    lk = collect.label_key(units_doc)
    reads = fold.get("reads") or {}
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for lang in sorted(units_doc.get("by_language") or {}):
        for u in units_doc["by_language"][lang]:
            for it in u["items"]:
                k = collect.key(str(u["uid"]), str(it["sid"]))
                if k not in reads:
                    continue
                cid, surface, _lang = lk[(str(u["uid"]), str(it["sid"]))]
                r = reads[k]
                if "1" not in r or "2" not in r:
                    raise Refused(
                        "consolidate: an item lacks read 1 or read 2 (the fold is not complete)"
                    )
                row_reads = [
                    {"kind": str(r[s]["kind"]), "type": str(r[s]["type"])}
                    for s in ("1", "2", "3")
                    if s in r
                ]
                try:
                    M.final_label(rules, row_reads)
                except MG.Refused as exc:
                    raise Refused(f"consolidate: {exc}") from exc
                if (cid, surface) in seen:
                    raise Refused("consolidate: a (chunk, surface) would be labelled twice")
                seen.add((cid, surface))
                rows.append({"chunk_id": cid, "surface": surface, "reads": row_reads})
    stray = set(reads) - {collect.key(str(u), str(s)) for (u, s) in lk}
    if stray:
        raise Refused(f"consolidate: {len(stray)} read items are not in units.json (kit defect)")
    try:
        addendum = str(MG.get(rules, "m12", "addendum_sha256"))
    except MG.Refused as exc:
        raise Refused(str(exc)) from exc
    return {
        "schema": M.LABELS_SCHEMA,
        "addendum_sha256": addendum,
        "units": rows,
        "known_answer": plants.known_answer(plants_result),
    }


def write(lo: Path, doc: Mapping[str, Any]) -> str:
    """local-only/labels/labels.json; returns its sha256. The document keeps exactly the pinned schema's keys."""
    if tuple(sorted(doc)) != tuple(sorted(LABEL_KEYS)):
        raise Refused("consolidate: a label file carries exactly the pinned schema's keys")
    return write_text(Path(lo) / "labels" / "labels.json", dumps(doc))


def summary_lines(doc: Mapping[str, Any]) -> list[str]:
    """Counts only."""
    units = doc.get("units") or []
    third = sum(1 for u in units if len(u["reads"]) >= 3)
    ka = doc.get("known_answer") or {}
    return [
        f"CONSOLIDATE M12 label rows {len(units)} | with a third read {third} | known answers planted "
        f"{ka.get('planted')} missed {ka.get('missed')} stop {ka.get('stop')}",
    ]
