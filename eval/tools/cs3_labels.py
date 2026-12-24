"""Codesplit Row 4 (session 130, lane CSBUILD): the OPTION-B pool-labelling tooling (owner R-130-13 "Go, option B": label only
the five verdict-bearing arms' heads; PLAN eval/reports/session-130/card3/PLAN-r5.txt Row 4 + section 5). No model call here:
the Fable 5.1 labelling sitting itself is a controller dispatch over the shards this writes.

``draw``  after every leg of record: per question the reranked head-12 (score_row3.head12, tau 0.50, keep_top 12 — the scorer's
          own selection) of EXACTLY the verdict-bearing legs AA, AA_CAP, AA_BLD, ON, KW0 (+ the re-run slice's SLICE_AA /
          SLICE_ON); a report-only leg (KW1, KW2, T128, OFF) is REFUSED (option B: they are scored on this label set as LOWER
          bounds, PLAN-r5 L4). The union is de-duplicated BY SPAN (doc, char_start, char_end) — the same chunk in several legs is
          one judgement — and every span the pack already judges at that exact span is dropped. Records carry exactly
          oi341_shards.PASS1_FIELDS + ``needs`` (the question's need-groups, so the labeller grades each): NO role, rank or score
          field — BLIND TO ARM; the role map (label_id -> roles) is written orchestrator-side only. Records are shuffled by
          sha256(seed | label_id) and dealt round-robin into ``--lanes`` shards under a local-only/ dir (corpus text; the
          controller mints per-lane scratch with eval/tools/oi341x_labelkit.py, pass ``need`` (renders every field) and runs
          its ``check`` before every prepass). Label ids are oi341_shards.mint_label_id(qid, chunk_id, salt "cs3").
          METER (PLAN-r5 section 5 HARD STOP, option B 18,125 judgements): authoring judgements (4a, ``--authoring-judgements``)
          + every judgement already metered + this draw's items > the stop => REFUSED before any shard is written. The
          item-audit gate (item_audit_row3.require_pass) runs first.
``fold``  the labellers' answers ({label_id, grades: {need_group: 0..3}}, every need-group of the question graded) -> one
          judgment per (span, need-group) {doc, doc_id, char_start, char_end, grade, need_group, need_kind, source "pool",
          label_id} appended to the pack (a local-only labelled pack); every drawn id answered EXACTLY once, no unknown id,
          grades in 0..3 over exactly the question's groups — else REFUSED. Writes the PREREG-B record: the label set's sha256
          + count, the labelled pack's sha256, the draw record's sha256 — COUNTS ONLY, no label id (a branch that commits a
          label id is squash-merged).
Prints counts only. Exit 0 ok | 3 refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

#: PLAN-r5 section 5: option B's hard stop (1.25 x the upper end of ~11,300-14,500)
OPTION_B_HARD_STOP = 18125
#: the legs option B labels (the verdict roles + the re-run slice's re-captures)
LABELLED_LEGS = ("AA", "AA_CAP", "AA_BLD", "ON", "KW0", "SLICE_AA", "SLICE_ON")
REPORT_ONLY_LEGS = ("KW1", "KW2", "T128", "OFF")
SALT = "cs3"
GRADES = (0, 1, 2, 3)


class LabelsRefused(RuntimeError):
    """A pre-condition does not hold; nothing was written."""


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(
        "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
        encoding="utf-8",
    )


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def meter_spent(path: Path) -> int:
    if not Path(path).is_file():
        return 0
    return sum(
        int(json.loads(x).get("judgements", 0))
        for x in Path(path).read_text().splitlines()
        if x.strip()
    )


def _span(c: Mapping[str, Any]) -> tuple[str, int, int]:
    return (str(c.get("doc")), int(c["char_start"]), int(c["char_end"]))


def judged_spans(item: Mapping[str, Any]) -> set[tuple[str, int, int]]:
    return {_span(j) for j in item.get("judgments", []) if j.get("doc") is not None}


def head_spans(
    pack: Mapping[str, Mapping[str, Any]], roles: Mapping[str, tuple[Path, str]]
) -> dict[tuple[str, tuple[str, int, int]], dict[str, Any]]:
    """(qid, span) -> {chunk record, chunk_id, roles} over every labelled role's head-12."""
    import score_row3 as S

    out: dict[tuple[str, tuple[str, int, int]], dict[str, Any]] = {}
    for role, (path, arm) in sorted(roles.items()):
        cap = S.load_capture(str(path), arm)
        for q, (rec, chunks) in sorted(cap.items()):
            if q not in pack:
                continue
            for cid in S.head12(q, arm, rec, chunks, frozenset()):
                c = chunks[cid]
                key = (q, _span(c))
                slot = out.setdefault(key, {"chunk": dict(c), "chunk_id": str(cid), "roles": set()})
                slot["roles"].add(role)
    return out


def draw(
    *,
    pack: Path,
    queries: Path,
    manifest: Path,
    derived: Path,
    roles: Mapping[str, tuple[Path, str]],
    audit_record: Path,
    authoring_judgements: int,
    meter: Path,
    hard_stop: int,
    lanes: int,
    seed: int,
    out_dir: Path,
    record: Path | None = None,
) -> dict[str, Any]:
    import item_audit_row3 as IA
    from oi341_shards import PASS1_FIELDS, mint_label_id

    from km.common.spanmap import canon_paths, read_canon_file

    if "local-only" not in Path(out_dir).parts:
        raise LabelsRefused(
            f"--out-dir {out_dir} carries corpus text: write it under a local-only/ directory"
        )
    bad = sorted(set(roles) - set(LABELLED_LEGS))
    if bad:
        raise LabelsRefused(
            f"option B labels only {LABELLED_LEGS}; {bad} are report-only legs (R-130-13)"
        )
    try:
        IA.require_pass(Path(audit_record), Path(pack))
    except IA.AuditRefused as exc:
        raise LabelsRefused(f"item-audit gate: {exc}") from exc
    items = {str(r["id"]): r for r in _read_jsonl(pack)}
    for it in items.values():
        groups = {
            str(j.get("need_group")) for j in it.get("judgments", []) if int(j.get("grade", 0)) >= 2
        }
        needs = {str(n.get("need_group")) for n in it.get("needs") or []}
        if not needs or not groups <= needs:
            raise LabelsRefused(
                "a pack item carries no `needs` list covering its gold need-groups (4a must emit it)"
            )
    qtext = {str(r["qid"]): r for r in _read_jsonl(queries)}
    by_path = {
        str(e.get("path")): e
        for e in json.loads(Path(manifest).read_text(encoding="utf-8")).get("files", [])
    }
    heads = head_spans(items, roles)
    head_slots = sum(len(v["roles"]) for v in heads.values())
    judged = {q: judged_spans(it) for q, it in items.items()}
    todo = {k: v for k, v in heads.items() if k[1] not in judged[k[0]]}
    already = len(heads) - len(todo)
    spent = meter_spent(meter)
    # CSAUTHOR: the 4a sitting books its judgements ON this meter (cs3_author admit, step "4a authoring <step> <wave>");
    # passing them again as --authoring-judgements would count them twice
    booked_4a = sum(
        int(json.loads(x).get("judgements", 0))
        for x in (Path(meter).read_text().splitlines() if Path(meter).is_file() else [])
        if x.strip() and str(json.loads(x).get("step", "")).startswith("4a authoring")
    )
    if booked_4a and int(authoring_judgements):
        raise LabelsRefused(
            f"double count: the meter already books {booked_4a} 4a authoring judgements — pass --authoring-judgements 0"
        )
    total = int(authoring_judgements) + spent + len(todo)
    if total > hard_stop:
        raise LabelsRefused(
            f"hard stop: authoring {authoring_judgements} + metered {spent} + this draw {len(todo)} = {total} > {hard_stop}"
            " — no shard written"
        )
    canon_cache: dict[str, str] = {}
    recs: list[dict[str, Any]] = []
    label_map: dict[str, dict[str, Any]] = {}
    for (q, span), v in sorted(todo.items()):
        doc, s, e = span
        entry = by_path.get(doc) or {}
        sha = str(entry.get("sha256") or "")
        if sha not in canon_cache:
            cp, _ = canon_paths(Path(derived), sha)
            if not sha or not cp.exists():
                raise LabelsRefused(
                    "a head chunk's document has no canon on this host (manifest path -> sha -> canon)"
                )
            canon_cache[sha] = read_canon_file(cp)
        lid = mint_label_id(q, v["chunk_id"], salt=SALT)
        qr = qtext.get(q) or {}
        rec = {
            "label_id": lid,
            "qid": q,
            "query": qr.get("query"),
            "query_language": qr.get("qlang")
            or str(qr.get("pair") or "").partition("-")[0]
            or None,
            "chunk_id": v["chunk_id"],
            "doc": doc,
            "source_type": entry.get("source_type"),
            "chunk_language": v["chunk"].get("language"),
            "section_path": v["chunk"].get("section_path"),
            "text": canon_cache[sha][s:e],
            "needs": list(items[q].get("needs") or []),
        }
        assert set(rec) == set(PASS1_FIELDS) | {"needs"}
        recs.append(rec)
        label_map[lid] = {"qid": q, "doc": doc, "doc_id": v["chunk"].get("doc_id"), "char_start": s, "char_end": e,
                          "roles": sorted(v["roles"])}  # fmt: skip
    recs.sort(key=lambda r: hashlib.sha256(f"{seed}|{r['label_id']}".encode()).hexdigest())
    out_dir = Path(out_dir)
    shard_shas = {}
    for i in range(max(1, int(lanes))):
        p = out_dir / f"shard-{i + 1:02d}.jsonl"
        _write_jsonl(p, recs[i :: max(1, int(lanes))])
        shard_shas[p.name] = _sha(p)
    (out_dir / "label-map.json").write_text(
        json.dumps(label_map, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    Path(meter).parent.mkdir(parents=True, exist_ok=True)
    with Path(meter).open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({"step": "row4 pool-label draw (option B)", "judgements": len(recs)}) + "\n"
        )
    rep = {
        "items": len(recs),
        "head_slots": head_slots,
        "unique_spans": len(heads),
        "already_judged": already,
        "by_role_count": {
            r: sum(1 for v in todo.values() if r in v["roles"]) for r in sorted(roles)
        },
        "authoring_judgements": int(authoring_judgements),
        "metered_before": spent,
        "total_after": total,
        "hard_stop": hard_stop,
        "lanes": max(1, int(lanes)),
        "shard_sha256": shard_shas,
        "label_map_sha256": _sha(out_dir / "label-map.json"),
        "pack_sha256": _sha(pack),
    }
    if record:
        Path(record).parent.mkdir(parents=True, exist_ok=True)
        Path(record).write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return rep


def fold(
    *,
    pack: Path,
    label_map: Path,
    answers: Sequence[Path],
    out: Path,
    record: Path,
    draw_record: Path | None = None,
) -> dict[str, Any]:
    if "local-only" not in Path(out).parts:
        raise LabelsRefused(
            f"--out {out} carries label ids: write it under a local-only/ directory"
        )
    lm: dict[str, dict[str, Any]] = json.loads(Path(label_map).read_text(encoding="utf-8"))
    items = {str(r["id"]): r for r in _read_jsonl(pack)}
    seen: dict[str, dict[str, int]] = {}
    for p in answers:
        for row in _read_jsonl(Path(p)):
            lid = str(row.get("label_id"))
            if lid not in lm:
                raise LabelsRefused("an answer carries a label id the draw did not mint")
            if lid in seen:
                raise LabelsRefused("a label id is answered twice")
            grades = row.get("grades")
            if not isinstance(grades, dict):
                raise LabelsRefused("an answer has no grades mapping")
            seen[lid] = grades
    missing = set(lm) - set(seen)
    if missing:
        raise LabelsRefused(f"{len(missing)} drawn label ids are unanswered")
    added = 0
    for lid, grades in sorted(seen.items()):
        m = lm[lid]
        it = items[m["qid"]]
        needs = {str(n["need_group"]): str(n.get("need_kind") or "") for n in it.get("needs") or []}
        if set(map(str, grades)) != set(needs):
            raise LabelsRefused(
                "an answer does not grade exactly the question's need-groups (need-group mismatch)"
            )
        for g, grade in sorted(grades.items()):
            if isinstance(grade, bool) or not isinstance(grade, int) or grade not in GRADES:
                raise LabelsRefused(f"a grade outside {GRADES}")
            it.setdefault("judgments", []).append(
                {"doc": m["doc"], "doc_id": m["doc_id"], "char_start": m["char_start"], "char_end": m["char_end"],
                 "grade": grade, "need_group": str(g), "need_kind": needs[str(g)], "source": "pool", "label_id": lid}
            )  # fmt: skip
            added += 1
    _write_jsonl(Path(out), [items[q] for q in sorted(items)])
    canon = json.dumps(sorted([{"label_id": k, "grades": v} for k, v in seen.items()], key=lambda r: r["label_id"]),
                       sort_keys=True).encode()  # fmt: skip
    body = {
        "schema": "cs3-prereg-b-v1",
        "labels_n": len(seen),
        "labels_sha256": hashlib.sha256(canon).hexdigest(),
        "judgments_added": added,
        "labelled_pack_sha256": _sha(Path(out)),
        "source_pack_sha256": _sha(pack),
        "label_map_sha256": _sha(Path(label_map)),
        **({"draw_record_sha256": _sha(Path(draw_record))} if draw_record else {}),
    }
    Path(record).parent.mkdir(parents=True, exist_ok=True)
    Path(record).write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {"labels": len(seen), "judgments_added": added, "record": str(record)}


def _roles(specs: Sequence[str]) -> dict[str, tuple[Path, str]]:
    out: dict[str, tuple[Path, str]] = {}
    for spec in specs:
        role, _, rest = spec.partition("=")
        path, _, arm = rest.rpartition(":")
        out[role] = (Path(path), arm)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw")
    for k in (
        "--pack",
        "--queries",
        "--manifest",
        "--derived",
        "--audit-record",
        "--meter",
        "--out-dir",
        "--record",
    ):
        d.add_argument(k, type=Path, required=k != "--record")
    d.add_argument("--role", action="append", required=True, help="LEG=<capture.jsonl>:<arm>")
    d.add_argument("--authoring-judgements", type=int, required=True)
    d.add_argument("--hard-stop", type=int, default=OPTION_B_HARD_STOP)
    d.add_argument("--lanes", type=int, default=8)
    d.add_argument("--seed", type=int, default=1303)
    f = sub.add_parser("fold")
    for k in ("--pack", "--label-map", "--out", "--record"):
        f.add_argument(k, type=Path, required=True)
    f.add_argument("--draw-record", type=Path, default=None)
    f.add_argument("--answers", type=Path, action="append", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "draw":
            rep = draw(pack=a.pack, queries=a.queries, manifest=a.manifest, derived=a.derived, roles=_roles(a.role),
                       audit_record=a.audit_record, authoring_judgements=a.authoring_judgements, meter=a.meter,
                       hard_stop=a.hard_stop, lanes=a.lanes, seed=a.seed, out_dir=a.out_dir, record=a.record)  # fmt: skip
            print(
                json.dumps(
                    {
                        k: rep[k]
                        for k in (
                            "items",
                            "head_slots",
                            "already_judged",
                            "total_after",
                            "hard_stop",
                        )
                    }
                )
            )
        else:
            rep = fold(pack=a.pack, label_map=a.label_map, answers=a.answers, out=a.out, record=a.record,
                       draw_record=a.draw_record)  # fmt: skip
            print(json.dumps({k: rep[k] for k in ("labels", "judgments_added")}))
    except LabelsRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
