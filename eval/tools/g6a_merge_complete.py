#!/usr/bin/env python
"""Is a Fable-silver pack's labelling MERGE complete? — a CONTRACT check, not a gate (session 116, lane G6A).

W9-1 step 0 (docs/runbooks/wave-9-opening-act.md) used to test only that ``silver-labels.jsonl`` exists, which is
true right after ``merge`` even when pass 3 never ran. This tool checks the whole chain
(``fable_silver_leg2_pipeline.py`` rekey -> merge -> pass 3 -> finalize) finished and is internally consistent. It
refuses or passes on COMPLETENESS, never on label quality. It reads files only: no DB, no model, no network.

Asserts (each failure is one printed problem; exit 1 on any):
  1. ``silver-labels.jsonl`` and ``silver-final.jsonl`` exist.
  2. The pass-2 partition. The real non-empty pass-1 labels (``prepass/labels-validated.jsonl`` minus ``empty`` minus
     canaries) are split EXACTLY into core (``silver-labels``), ``excluded-disputed`` and ``pending-rejudge`` (the
     s108 re-key overlay, when present). The three sets are pairwise disjoint; pending ∩ core = ∅ in particular.
  3. Pass-3 coverage. The ids in ``pass3-additions-verdicts.jsonl`` equal the ids in ``pass3-input/shard-*.jsonl``
     exactly: no missing, no extra, no duplicate.
  4. Every pass-3-OK addition's ``mint_id`` is in ``silver-final``. Every pending label is in exactly one of
     ``silver-final`` (verdict OK) / ``excluded-rejudged`` (otherwise).
  5. |silver-final| = |core| + OK additions + OK re-judged − id-dedupe, and silver-final ids are unique.
  6. ``silver-final.sha256``, when present, matches the file.

Usage:  python eval/tools/g6a_merge_complete.py --pack eval/silver/strata-w8-5     (exit 0 complete · 1 not)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from fable_silver_leg2_pipeline import PENDING_FILE, REJUDGE_EXCLUDED_FILE, mint_id

ADDITION_ID = re.compile(r"^(additions-shard-\d+)-(\d{3})$")


def _rj(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _ids(rows: list[dict[str, Any]]) -> list[str]:
    return [str(r["id"]) for r in rows]


def check(pack: Path) -> tuple[list[str], dict[str, int]]:
    problems: list[str] = []
    counts: dict[str, int] = {}
    need = ["silver-labels.jsonl", "silver-final.jsonl", "prepass/labels-validated.jsonl"]
    missing = [n for n in need if not (pack / n).exists()]
    if missing:
        return [f"missing file(s): {', '.join(missing)}"], counts

    labels = _rj(pack / "prepass/labels-validated.jsonl")
    canaries = (
        set(_ids(_rj(pack / "prepass/canaries.jsonl")))
        if (pack / "prepass/canaries.jsonl").exists()
        else set()
    )
    real = {str(r["id"]) for r in labels if r.get("kind") != "empty"} - canaries
    core_rows = _rj(pack / "silver-labels.jsonl")
    core = set(_ids(core_rows))
    disputed = (
        set(_ids(_rj(pack / "excluded-disputed.jsonl")))
        if (pack / "excluded-disputed.jsonl").exists()
        else set()
    )
    pending_rows = _rj(pack / PENDING_FILE) if (pack / PENDING_FILE).exists() else []
    pending = set(_ids(pending_rows))
    counts.update(
        real_nonempty=len(real), core=len(core), disputed=len(disputed), pending=len(pending)
    )

    # 2. the pass-2 partition
    for a_name, a, b_name, b in (
        ("pending", pending, "core", core),
        ("pending", pending, "excluded-disputed", disputed),
        ("core", core, "excluded-disputed", disputed),
    ):
        if a & b:
            problems.append(f"{a_name} ∩ {b_name} is not empty ({len(a & b)})")
    if core | disputed | pending != real:
        problems.append(
            f"core ∪ excluded-disputed ∪ pending != real non-empty labels "
            f"(missing {len(real - (core | disputed | pending))}, extra {len((core | disputed | pending) - real)})"
        )

    # 3. pass-3 coverage
    item_ids: list[str] = []
    for f in sorted((pack / "pass3-input").glob("shard-*.jsonl")):
        item_ids += _ids(_rj(f))
    vpath = pack / "pass3-additions-verdicts.jsonl"
    verdict_rows = _rj(vpath) if vpath.exists() else []
    v_ids = _ids(verdict_rows)
    verdict = {str(r["id"]): str(r.get("verdict")) for r in verdict_rows}
    additions: dict[str, list[dict[str, Any]]] = {
        f.stem: _rj(f) for f in sorted((pack / "pass2").glob("additions-shard-*.jsonl"))
    }
    n_additions = sum(len(v) for v in additions.values())
    if (n_additions or pending) and not item_ids:
        problems.append(
            "pass 3 has not been sharded (pass3-input/ empty) but there are items to judge"
        )
    if item_ids and not verdict_rows:
        problems.append(
            "pass-3 verdicts absent (pass3-additions-verdicts.jsonl) — pass 3 not run or not collected"
        )
    if len(v_ids) != len(set(v_ids)):
        problems.append(f"duplicate pass-3 verdict ids ({len(v_ids) - len(set(v_ids))})")
    if len(item_ids) != len(set(item_ids)):
        problems.append(f"duplicate pass-3 item ids ({len(item_ids) - len(set(item_ids))})")
    if verdict_rows and set(v_ids) != set(item_ids):
        problems.append(
            f"pass-3 verdicts do not cover the items exactly "
            f"(missing {len(set(item_ids) - set(v_ids))}, extra {len(set(v_ids) - set(item_ids))})"
        )
    expected_items = {
        f"{stem}-{i:03d}" for stem, rows in additions.items() for i in range(len(rows))
    } | pending
    if item_ids and set(item_ids) != expected_items:
        problems.append(
            f"pass-3 items != additions ∪ pending (missing {len(expected_items - set(item_ids))}, "
            f"extra {len(set(item_ids) - expected_items)})"
        )

    # 4. folds
    final_rows = _rj(pack / "silver-final.jsonl")
    final_ids = _ids(final_rows)
    final = set(final_ids)
    ok_add_ids: list[str] = []
    for item in item_ids:
        m = ADDITION_ID.match(item)
        if not m or verdict.get(item) != "OK":
            continue
        rows = additions.get(m.group(1), [])
        pos = int(m.group(2))
        if pos < len(rows):
            ok_add_ids.append(mint_id(rows[pos]))
    missing_adds = [i for i in ok_add_ids if i not in final]
    if missing_adds:
        problems.append(f"{len(missing_adds)} pass-3-OK addition(s) not in silver-final")
    ex_path = pack / REJUDGE_EXCLUDED_FILE
    excluded_rj = set(_ids(_rj(ex_path))) if ex_path.exists() else set()
    ok_rj = 0
    for pid in pending:
        in_final, in_ex = pid in final, pid in excluded_rj
        if in_final == in_ex:
            problems.append(
                "a pending label is in neither or both of silver-final / excluded-rejudged"
            )
            break
        want_ok = verdict.get(pid) == "OK"
        if want_ok != in_final:
            problems.append("a pending label's placement disagrees with its pass-3 verdict")
            break
        ok_rj += int(in_final)
    counts.update(
        ok_additions=len(ok_add_ids), ok_rejudged=ok_rj, excluded_rejudged=len(excluded_rj)
    )

    # 5. arithmetic + uniqueness
    if len(final_ids) != len(final):
        problems.append(
            f"silver-final ids are not unique ({len(final_ids) - len(final)} duplicate)"
        )
    union_n = len(core | set(ok_add_ids) | {p for p in pending if p in final})
    dedupe = len(core) + len(ok_add_ids) + ok_rj - union_n
    counts.update(silver_final=len(final_ids), dedupe=dedupe)
    if len(final_ids) != len(core) + len(ok_add_ids) + ok_rj - dedupe:
        problems.append(
            f"|silver-final| {len(final_ids)} != core {len(core)} + OK additions {len(ok_add_ids)} "
            f"+ OK re-judged {ok_rj} - dedupe {dedupe}"
        )
    if final - (core | set(ok_add_ids) | pending):
        problems.append(
            f"silver-final carries {len(final - (core | set(ok_add_ids) | pending))} id(s) of no known origin"
        )

    # 6. sha file
    sha_path = pack / "silver-final.sha256"
    if sha_path.exists():
        want = sha_path.read_text(encoding="utf-8").split()[0]
        got = hashlib.sha256((pack / "silver-final.jsonl").read_bytes()).hexdigest()
        if want != got:
            problems.append("silver-final.sha256 does not match silver-final.jsonl")
    return problems, counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--pack", type=Path, required=True)
    args = ap.parse_args(argv)
    problems, counts = check(args.pack)
    print(json.dumps(counts, sort_keys=True))
    for p in problems:
        print(f"PROBLEM: {p}", file=sys.stderr)
    print(
        f"g6a_merge_complete: {'COMPLETE' if not problems else f'NOT COMPLETE ({len(problems)} problem(s))'}"
    )
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
