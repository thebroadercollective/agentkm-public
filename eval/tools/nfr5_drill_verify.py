#!/usr/bin/env python3
"""NFR-5 merge-reversal drill: read-only snapshot / compare harness.

WHY THIS EXISTS
---------------
The NFR-5 drill (session 36, task G1) merges ONE real entity pair through the human
review queue and then reverses it with ``eval/tools/nfr5_unmerge.py``. The requirement is
that **provenance survives the round trip**: every claim's ``quote`` must still resolve
byte-exact to ``canonical_text[char_start:char_end]``, before the merge, while merged, and
after the unmerge — and everything else (relations, aliases, identifiers, entity rows,
pages) must come back to where it started.

This tool takes the evidence. It **writes nothing** — no DB writes, no LLM calls.

    --winner <uuid> --loser <uuid> --phase pre|merged|unmerged [--pin-from pre.json] --out snap.json
    --compare pre.json unmerged.json [--allow-unresolvable]

``--compare`` prints a human diff and exits **nonzero on any provenance byte-mismatch**
(in either snapshot). Structural differences are informational: between ``pre`` and
``merged`` the claim census is SUPPOSED to move, and even ``pre`` vs ``unmerged`` carries
documented, expected inequalities (``seen_count`` sums on pre-existing winner aliases are
not un-summed — ``src/km/claims/merge.py:451-452``; cluster tombstones stay, M30). Only
provenance is a hard gate.

THE GATE MUST NEVER BE VACUOUSLY PASSABLE (Fable review, session 36)
-------------------------------------------------------------------
Two ways a naive version of this tool said "PROVENANCE OK" while verifying nothing:

1. **Nothing was actually byte-verified.** Zero claims checked, or every span
   ``UNRESOLVABLE`` (canon artifact missing), still printed OK. ``--compare`` now exits
   **nonzero with INCONCLUSIVE** when either snapshot has ``pass == 0`` or any
   ``unresolvable > 0``. ``--allow-unresolvable`` is the explicit, loud override for a
   corpus where some canon artifacts are genuinely absent — never use it to make a red
   drill go green.
2. **The moved claims were never in the sample.** The census sample is
   ``WHERE entity_id = <pole> ORDER BY claim_id LIMIT 20`` — i.e. by CURRENT assignment.
   After the merge the loser's sample is empty and the winner's first 20 may contain zero
   claims that actually moved, so the central NFR-5 property (a MOVED claim still resolves
   byte-exact) could go unverified. Every snapshot therefore also records a **pinned set**:
   pass ``--pin-from <pre.json>`` on the ``merged``/``unmerged`` snapshots and the SAME
   ``claim_id``s are re-queried by id (``claim_id = ANY(...)``) regardless of where they now
   live, each with its CURRENT ``entity_id``. The pinned set is the **verdict-bearing** view;
   the current-assignment sample is kept because both views are useful. ``--compare`` FAILS
   when the pinned sets of the two phases do not overlap at all.

QUERY SAFETY (OI-201 — a read-only ``GROUP BY`` over a ``vector(1024)`` column OOM-killed
the postmaster on 2026-08-04). Every query here is index-backed and ``LIMIT``-bounded, the
transaction opens with ``SET LOCAL statement_timeout='30s'`` and a conservative
``work_mem``, and **no vector column is ever selected, grouped, ordered or aggregated** —
``km.pages.embedding`` and ``km.entities.description_embedding`` are reported only as
``IS NOT NULL`` booleans.

PROVENANCE RESOLUTION reuses the canon seam the API's citation path uses
(``km.common.spanmap.canon_paths`` over ``load_config().paths['derived']``, exactly as
``src/km/api/ask.py:349``): ``km.claims.char_start/char_end`` index into the CANONICAL text
(``/srv/km/derived/canon/<sha256>.txt``), not the raw file.

USAGE
-----
    set -a; . /etc/km/env; set +a
    .venv/bin/python eval/tools/nfr5_drill_verify.py \\
        --winner <uuid> --loser <uuid> --phase pre --out /path/pre.json
    .venv/bin/python eval/tools/nfr5_drill_verify.py \\
        --winner <uuid> --loser <uuid> --phase unmerged \\
        --pin-from /path/pre.json --out /path/unmerged.json
    .venv/bin/python eval/tools/nfr5_drill_verify.py --compare /path/pre.json /path/unmerged.json
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

SAMPLE_CLAIMS = 20
SAMPLE_RELATIONS = 50
AUDIT_ROWS = 5
STATEMENT_TIMEOUT = "30s"
WORK_MEM = "16MB"


# ---------------------------------------------------------------------------
# provenance
# ---------------------------------------------------------------------------
def _canon_text(cache: dict[str, str | None], derived_dir: Path, sha256: str) -> str | None:
    """Canonical text for a document sha, cached. ``None`` when the artifact is absent."""
    from km.common.spanmap import canon_paths, read_canon_file

    if sha256 not in cache:
        txt_path, _ = canon_paths(derived_dir, sha256)
        cache[sha256] = read_canon_file(txt_path) if txt_path.is_file() else None
    return cache[sha256]


def _check_provenance(cache: dict[str, str | None], derived_dir: Path, row: dict) -> dict:
    """Byte-exact ``quote == canon[char_start:char_end]`` for one claim row.

    The PASS/FAIL verdict is delegated to ``km.claims.grounding.ground_claim`` — the same
    function the write path gates on (invariant 1) — so this tool can never report PASS
    where the real code path returns False. The reason/excerpt fields below are reporting
    detail only; they never decide the verdict.
    """
    from km.claims.grounding import ground_claim

    out: dict[str, Any] = {
        "claim_id": row["claim_id"],
        "entity_id": str(row["entity_id"]),
        "doc_id": str(row["doc_id"]),
        "chunk_id": str(row["chunk_id"]),
        "sha256": row["sha256"],
        "char_start": row["char_start"],
        "char_end": row["char_end"],
        "quote_len": len(row["quote"]),
    }
    canon = _canon_text(cache, derived_dir, row["sha256"])
    if canon is None:
        out["provenance"] = "UNRESOLVABLE"
        out["reason"] = "canon artifact missing"
        return out
    if ground_claim(canon, row["char_start"], row["char_end"], row["quote"]):
        out["provenance"] = "PASS"
        return out

    out["provenance"] = "FAIL"
    if not row["quote"]:
        out["reason"] = "empty quote (ground_claim rejects it)"
    elif (
        row["char_start"] < 0 or row["char_end"] > len(canon) or row["char_start"] > row["char_end"]
    ):
        out["reason"] = f"span out of range (canon len {len(canon)})"
    else:
        out["reason"] = "byte mismatch"
        out["span_excerpt"] = canon[row["char_start"] : row["char_end"]][:120]
        out["quote_excerpt"] = row["quote"][:120]
    return out


# ---------------------------------------------------------------------------
# snapshot
# ---------------------------------------------------------------------------
_CLAIM_COLS = (
    "SELECT c.claim_id, c.entity_id, c.doc_id, c.chunk_id, c.char_start,"
    "       c.char_end, c.quote, d.sha256"
    "  FROM km.claims c JOIN km.documents d USING (doc_id)"
)


def _summarize(checked: list[dict]) -> dict[str, int]:
    return {
        "checked": len(checked),
        "pass": sum(1 for c in checked if c["provenance"] == "PASS"),
        "fail": sum(1 for c in checked if c["provenance"] == "FAIL"),
        "unresolvable": sum(1 for c in checked if c["provenance"] == "UNRESOLVABLE"),
    }


def pinned_ids_from(snap: dict) -> list[str]:
    """The claim_ids a later phase must re-verify, read out of an earlier snapshot.

    Prefers the earlier snapshot's own pinned set (so a chain pre -> merged -> unmerged keeps
    ONE pinned set), falling back to its current-assignment sample for snapshots written
    before pinning existed.
    """
    pinned = snap.get("pinned_claims")
    if pinned:
        return [str(c["claim_id"]) for c in pinned]
    return [str(c["claim_id"]) for lst in (snap.get("claims") or {}).values() for c in lst]


def snapshot(
    conn,
    *,
    winner: str,
    loser: str,
    phase: str,
    derived_dir: Path,
    pin_claim_ids: list[str] | None = None,
) -> dict:
    pair = [winner, loser]
    snap: dict[str, Any] = {"phase": phase, "winner": winner, "loser": loser}

    # entity rows (PK-backed). description_embedding reported as a boolean ONLY.
    ents = (
        conn.execute(
            text(
                "SELECT entity_id, canonical_name, entity_class, entity_type, status,"
                "       merged_into, merged_from, claim_count, identifiers,"
                "       (description_embedding IS NOT NULL) AS has_description_embedding"
                "  FROM km.entities WHERE entity_id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": pair},
        )
        .mappings()
        .all()
    )
    snap["entities"] = {
        str(r["entity_id"]): {
            "canonical_name": r["canonical_name"],
            "entity_class": str(r["entity_class"]),
            "entity_type": r["entity_type"],
            "status": r["status"],
            "merged_into": str(r["merged_into"]) if r["merged_into"] else None,
            "merged_from": sorted(str(x) for x in (r["merged_from"] or [])),
            "claim_count": r["claim_count"],
            "identifiers": r["identifiers"],
            "has_description_embedding": r["has_description_embedding"],
        }
        for r in ents
    }

    # claim counts (claims_entity_idx).
    counts = conn.execute(
        text(
            "SELECT entity_id, count(*) AS n FROM km.claims"
            " WHERE entity_id = ANY(CAST(:ids AS uuid[])) GROUP BY entity_id"
        ),
        {"ids": pair},
    ).all()
    snap["claim_counts"] = {str(eid): int(n) for eid, n in counts}
    for eid in pair:
        snap["claim_counts"].setdefault(eid, 0)

    # claim sample + provenance byte-check (index-backed, LIMIT-bounded).
    cache: dict[str, str | None] = {}
    snap["claims"] = {}
    for eid in pair:
        rows = (
            conn.execute(
                text(
                    _CLAIM_COLS + " WHERE c.entity_id = CAST(:e AS uuid)"
                    " ORDER BY c.claim_id LIMIT :lim"
                ),
                {"e": eid, "lim": SAMPLE_CLAIMS},
            )
            .mappings()
            .all()
        )
        snap["claims"][eid] = [_check_provenance(cache, derived_dir, dict(r)) for r in rows]

    checked = [c for lst in snap["claims"].values() for c in lst]
    snap["provenance_summary"] = _summarize(checked)

    # PINNED claim set — the verdict-bearing view. Re-queried BY ID, so a claim the merge
    # re-pointed to the winner (or the unmerge moved back to the loser) is still verified,
    # which the current-assignment sample above cannot guarantee. Defaults to this phase's
    # own sample, so a `pre` snapshot is a usable --pin-from source.
    snap["pinned_from"] = "self-sample" if pin_claim_ids is None else "argument"
    if pin_claim_ids is None:
        pin_claim_ids = [str(c["claim_id"]) for c in checked]
    pin_claim_ids = sorted(set(pin_claim_ids))
    pin_rows = (
        conn.execute(
            text(_CLAIM_COLS + " WHERE c.claim_id = ANY(CAST(:ids AS text[])) ORDER BY c.claim_id"),
            {"ids": pin_claim_ids},
        )
        .mappings()
        .all()
        if pin_claim_ids
        else []
    )
    snap["pinned_claims"] = [_check_provenance(cache, derived_dir, dict(r)) for r in pin_rows]
    found = {str(c["claim_id"]) for c in snap["pinned_claims"]}
    snap["pinned_missing"] = [cid for cid in pin_claim_ids if cid not in found]
    snap["pinned_summary"] = _summarize(snap["pinned_claims"])
    snap["pinned_summary"]["requested"] = len(pin_claim_ids)
    snap["pinned_summary"]["missing"] = len(snap["pinned_missing"])

    # relations touching either pole (relations_subj_idx / relations_obj_idx).
    rel_count = conn.execute(
        text(
            "SELECT count(*) FROM km.relations"
            " WHERE subj_id = ANY(CAST(:ids AS uuid[])) OR obj_id = ANY(CAST(:ids AS uuid[]))"
        ),
        {"ids": pair},
    ).scalar_one()
    rels = (
        conn.execute(
            text(
                "SELECT relation_id, subj_id, predicate, obj_id FROM km.relations"
                " WHERE subj_id = ANY(CAST(:ids AS uuid[])) OR obj_id = ANY(CAST(:ids AS uuid[]))"
                " ORDER BY relation_id LIMIT :lim"
            ),
            {"ids": pair, "lim": SAMPLE_RELATIONS},
        )
        .mappings()
        .all()
    )
    snap["relations"] = {
        "count": int(rel_count),
        "sample": [
            {
                "relation_id": str(r["relation_id"]),
                "subj_id": str(r["subj_id"]),
                "predicate": r["predicate"],
                "obj_id": str(r["obj_id"]),
            }
            for r in rels
        ],
    }

    # aliases (entity_aliases PK prefix) — full list per entity.
    aliases = (
        conn.execute(
            text(
                "SELECT entity_id, alias, language, seen_count FROM km.entity_aliases"
                " WHERE entity_id = ANY(CAST(:ids AS uuid[])) ORDER BY entity_id, alias"
            ),
            {"ids": pair},
        )
        .mappings()
        .all()
    )
    snap["aliases"] = {eid: [] for eid in pair}
    for r in aliases:
        snap["aliases"].setdefault(str(r["entity_id"]), []).append(
            {"alias": r["alias"], "language": r["language"], "seen_count": r["seen_count"]}
        )

    # identifiers are carried on the entity rows above; surfaced separately for the diff.
    snap["identifiers"] = {
        eid: (snap["entities"].get(eid, {}) or {}).get("identifiers") or {} for eid in pair
    }

    # pages. ⚠ km.pages has NO status/published column — publication state is
    # (current_rev, embedding IS NOT NULL) plus the page_revisions ladder. current_rev 0 +
    # NULL embedding is the RETIRED shape the merge leaves on the loser (merge.py:376-382).
    pages = (
        conn.execute(
            text(
                "SELECT page_id, kind, entity_id, current_rev,"
                "       (embedding IS NOT NULL) AS has_embedding"
                "  FROM km.pages WHERE entity_id = ANY(CAST(:ids AS uuid[])) AND kind = 'entity'"
            ),
            {"ids": pair},
        )
        .mappings()
        .all()
    )
    snap["pages"] = {}
    for r in pages:
        rev = (
            conn.execute(
                text(
                    "SELECT rev, diff_flagged, generator_version, claim_set_hash"
                    "  FROM km.page_revisions WHERE page_id = :p ORDER BY rev DESC LIMIT 1"
                ),
                {"p": r["page_id"]},
            )
            .mappings()
            .first()
        )
        snap["pages"][str(r["entity_id"])] = {
            "page_id": str(r["page_id"]),
            "kind": r["kind"],
            "current_rev": r["current_rev"],
            "has_embedding": r["has_embedding"],
            "retired_shape": (r["current_rev"] == 0 and not r["has_embedding"]),
            "latest_revision": (
                {
                    "rev": rev["rev"],
                    "diff_flagged": rev["diff_flagged"],
                    "generator_version": rev["generator_version"],
                    "claim_set_hash": rev["claim_set_hash"],
                }
                if rev
                else None
            ),
        }
    for eid in pair:
        snap["pages"].setdefault(eid, None)

    # audit rows for the pair (km.audit_log has only a PK btree; the backward scan is
    # bounded by statement_timeout and reported as a soft miss if it trips).
    try:
        audits = (
            conn.execute(
                text(
                    "SELECT id, ts, actor, action FROM km.audit_log"
                    " WHERE action IN ('entity.merge', 'entity.unmerge')"
                    "   AND (ref->>'winner' = ANY(CAST(:ids AS text[]))"
                    "        OR ref->>'loser' = ANY(CAST(:ids AS text[])))"
                    " ORDER BY id DESC LIMIT :lim"
                ),
                {"ids": pair, "lim": AUDIT_ROWS},
            )
            .mappings()
            .all()
        )
        snap["audit"] = [
            {"id": r["id"], "ts": str(r["ts"]), "actor": r["actor"], "action": r["action"]}
            for r in audits
        ]
    except Exception as exc:  # timeout / scan cost — never a reason to lose the snapshot
        snap["audit"] = None
        snap["audit_error"] = f"{type(exc).__name__}: {exc}"

    return snap


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------
def _prov_failures(snap: dict, label: str) -> list[str]:
    out = []
    for eid, claims in (snap.get("claims") or {}).items():
        for c in claims:
            if c.get("provenance") == "FAIL":
                out.append(
                    f"{label}: claim {c['claim_id']} (entity {eid}) — {c.get('reason', 'mismatch')}"
                )
    for c in snap.get("pinned_claims") or []:
        if c.get("provenance") == "FAIL":
            out.append(
                f"{label}[pinned]: claim {c['claim_id']} (entity {c.get('entity_id')}) — "
                f"{c.get('reason', 'mismatch')}"
            )
    return out


def _pinned_ids(snap: dict) -> set[str]:
    return {str(c["claim_id"]) for c in (snap.get("pinned_claims") or [])}


def _inconclusive(snap: dict, label: str) -> list[str]:
    """Reasons this snapshot verified nothing. Empty list == the snapshot carries a verdict."""
    reasons = []
    for name in ("provenance_summary", "pinned_summary"):
        s = snap.get(name) or {}
        if not s:
            reasons.append(f"{label}: no {name} in snapshot")
            continue
        if not s.get("pass"):
            reasons.append(
                f"{label}: {name} byte-verified 0 claims "
                f"({s.get('checked', 0)} checked, {s.get('unresolvable', 0)} unresolvable)"
            )
        if s.get("unresolvable"):
            reasons.append(
                f"{label}: {name} has {s['unresolvable']} UNRESOLVABLE span(s) "
                "(canon artifact missing — provenance was NOT verified for them)"
            )
    return reasons


def compare(a: dict, b: dict, *, allow_unresolvable: bool = False) -> int:
    la, lb = a.get("phase", "a"), b.get("phase", "b")
    print(f"=== NFR-5 drill compare: {la} -> {lb} ===")
    print(f"winner {a.get('winner')}  loser {a.get('loser')}")
    if (a.get("winner"), a.get("loser")) != (b.get("winner"), b.get("loser")):
        print("!! snapshots are for DIFFERENT pairs — the structural diff below is meaningless")

    # --- hard gate: provenance ------------------------------------------------
    fails = _prov_failures(a, la) + _prov_failures(b, lb)
    for s, lab in ((a, la), (b, lb)):
        for name in ("provenance_summary", "pinned_summary"):
            ps = s.get(name) or {}
            extra = ""
            if name == "pinned_summary":
                extra = (
                    f" [pinned from {s.get('pinned_from', '?')}; "
                    f"{ps.get('missing', 0)} requested id(s) not found]"
                )
            print(
                f"{name}[{lab}]: {ps.get('pass', 0)} pass / {ps.get('fail', 0)} fail / "
                f"{ps.get('unresolvable', 0)} unresolvable of {ps.get('checked', 0)} checked{extra}"
            )

    inconclusive = _inconclusive(a, la) + _inconclusive(b, lb)

    # The pinned sets must intersect, or no single claim was followed across the phases and
    # the NFR-5 property (a MOVED claim still resolves byte-exact) is untested.
    overlap = _pinned_ids(a) & _pinned_ids(b)
    print(f"pinned overlap: {len(overlap)} claim id(s) verified in BOTH phases")
    no_overlap = not overlap

    # --- informational: structure --------------------------------------------
    print("\n-- claim counts --")
    for eid in {*(a.get("claim_counts") or {}), *(b.get("claim_counts") or {})}:
        na = (a.get("claim_counts") or {}).get(eid)
        nb = (b.get("claim_counts") or {}).get(eid)
        flag = "" if na == nb else "   <- CHANGED"
        print(f"  {eid}: {na} -> {nb}{flag}")

    print("\n-- entity rows --")
    for eid in {*(a.get("entities") or {}), *(b.get("entities") or {})}:
        ea = (a.get("entities") or {}).get(eid) or {}
        eb = (b.get("entities") or {}).get(eid) or {}
        for field in ("status", "merged_into", "merged_from", "claim_count", "identifiers"):
            if ea.get(field) != eb.get(field):
                print(f"  {eid}.{field}: {ea.get(field)!r} -> {eb.get(field)!r}")

    print("\n-- claim -> entity assignment (sampled) --")
    map_a = {c["claim_id"]: c["entity_id"] for lst in (a.get("claims") or {}).values() for c in lst}
    map_b = {c["claim_id"]: c["entity_id"] for lst in (b.get("claims") or {}).values() for c in lst}
    moved = [k for k in map_a.keys() & map_b.keys() if map_a[k] != map_b[k]]
    print(f"  sampled in both: {len(map_a.keys() & map_b.keys())}; re-pointed: {len(moved)}")
    for k in sorted(moved)[:10]:
        print(f"    {k}: {map_a[k]} -> {map_b[k]}")

    print("\n-- claim -> entity assignment (PINNED — the verdict-bearing set) --")
    pin_a = {str(c["claim_id"]): c.get("entity_id") for c in (a.get("pinned_claims") or [])}
    pin_b = {str(c["claim_id"]): c.get("entity_id") for c in (b.get("pinned_claims") or [])}
    pin_moved = [k for k in overlap if pin_a.get(k) != pin_b.get(k)]
    print(f"  pinned in both: {len(overlap)}; re-pointed: {len(pin_moved)}")
    for k in sorted(pin_moved)[:10]:
        print(f"    {k}: {pin_a.get(k)} -> {pin_b.get(k)}")

    print("\n-- relations --")
    ra, rb = a.get("relations") or {}, b.get("relations") or {}
    print(f"  count: {ra.get('count')} -> {rb.get('count')}")
    ea = {
        r["relation_id"]: (r["subj_id"], r["predicate"], r["obj_id"]) for r in ra.get("sample", [])
    }
    eb = {
        r["relation_id"]: (r["subj_id"], r["predicate"], r["obj_id"]) for r in rb.get("sample", [])
    }
    for rid in sorted(ea.keys() & eb.keys()):
        if ea[rid] != eb[rid]:
            print(f"    {rid}: {ea[rid]} -> {eb[rid]}")
    for rid in sorted(ea.keys() - eb.keys()):
        print(f"    {rid}: present in {la}, absent in {lb}")
    for rid in sorted(eb.keys() - ea.keys()):
        print(f"    {rid}: absent in {la}, present in {lb}")

    print("\n-- aliases (seen_count sums on PRE-EXISTING winner aliases are NOT un-summed) --")
    for eid in {*(a.get("aliases") or {}), *(b.get("aliases") or {})}:
        aa = {x["alias"]: x["seen_count"] for x in (a.get("aliases") or {}).get(eid) or []}
        bb = {x["alias"]: x["seen_count"] for x in (b.get("aliases") or {}).get(eid) or []}
        for al in sorted(aa.keys() - bb.keys()):
            print(f"  {eid}: alias {al!r} present in {la}, absent in {lb}")
        for al in sorted(bb.keys() - aa.keys()):
            print(f"  {eid}: alias {al!r} absent in {la}, present in {lb}")
        for al in sorted(aa.keys() & bb.keys()):
            if aa[al] != bb[al]:
                print(f"  {eid}: alias {al!r} seen_count {aa[al]} -> {bb[al]}")

    print(
        "\n-- pages (km.pages has no status column; retired == current_rev 0 + NULL embedding) --"
    )
    for eid in {*(a.get("pages") or {}), *(b.get("pages") or {})}:
        pa = (a.get("pages") or {}).get(eid)
        pb = (b.get("pages") or {}).get(eid)
        if pa != pb:
            print(f"  {eid}: {pa} -> {pb}")

    print("\n-- audit (entity.merge / entity.unmerge, last 5) --")
    for s, lab in ((a, la), (b, lb)):
        rows = s.get("audit")
        if rows is None:
            print(f"  [{lab}] unavailable: {s.get('audit_error')}")
        else:
            for r in rows:
                print(f"  [{lab}] {r['id']} {r['action']} by {r['actor']} at {r['ts']}")

    print()
    if fails:
        print(f"PROVENANCE FAIL — {len(fails)} byte-mismatch(es):")
        for f in fails:
            print(f"  {f}")
        return 1

    if no_overlap:
        print(
            "PROVENANCE FAIL — the two snapshots share NO pinned claim id, so not one claim was\n"
            "  followed across the phases. Re-take the later snapshot with "
            "--pin-from <earlier>.json."
        )
        return 1

    if inconclusive:
        if allow_unresolvable:
            print("PROVENANCE OK (--allow-unresolvable) — the gate was OVERRIDDEN despite:")
            for r in inconclusive:
                print(f"  ! {r}")
            print(
                "  This run is weaker evidence than a clean PASS. Record the override in the "
                "drill record."
            )
            return 0
        print("PROVENANCE INCONCLUSIVE — nothing byte-mismatched, but nothing was proven either:")
        for r in inconclusive:
            print(f"  ! {r}")
        print(
            "  Fix the cause (missing canon artifacts, empty sample, unpinned later phase) and "
            "re-take.\n  --allow-unresolvable overrides this deliberately and loudly."
        )
        return 1

    print("PROVENANCE OK — no byte-mismatch, and both snapshots byte-verified real claims.")
    return 0


# ---------------------------------------------------------------------------
# cli
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="nfr5_drill_verify.py",
        description=(
            "Read-only snapshot/compare harness for the NFR-5 entity merge-reversal drill. "
            "Writes nothing to any database."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  nfr5_drill_verify.py --winner W --loser L --phase pre --out pre.json\n"
            "  nfr5_drill_verify.py --winner W --loser L --phase unmerged \\\n"
            "                       --pin-from pre.json --out unmerged.json\n"
            "  nfr5_drill_verify.py --compare pre.json unmerged.json\n"
        ),
    )
    p.add_argument("--winner", help="winner entity uuid (snapshot mode).")
    p.add_argument("--loser", help="loser entity uuid (snapshot mode).")
    p.add_argument("--phase", choices=("pre", "merged", "unmerged"), help="snapshot phase label.")
    p.add_argument("--out", help="path to write the snapshot json (snapshot mode).")
    p.add_argument(
        "--pin-from",
        metavar="EARLIER.json",
        help=(
            "re-verify THE SAME claim_ids this earlier snapshot checked, by id, regardless of "
            "current entity assignment. Use it on every post-merge snapshot: without it the "
            "moved claims may never be sampled and the NFR-5 property goes untested."
        ),
    )
    p.add_argument(
        "--compare",
        nargs=2,
        metavar=("A.json", "B.json"),
        help="compare two snapshots; exits nonzero on any provenance byte-mismatch.",
    )
    p.add_argument(
        "--allow-unresolvable",
        action="store_true",
        help=(
            "compare mode: override the INCONCLUSIVE gate (0 claims byte-verified, or spans "
            "whose canon artifact is missing). Loud, explicit, and recorded in the output."
        ),
    )
    return p.parse_args(argv)


def _norm_uuid(value: str, flag: str) -> str:
    """Canonical lowercase uuid text, so snapshot dict keys match across phases (advisory 6)."""
    try:
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError) as exc:
        raise SystemExit(f"{flag}: {value!r} is not a valid uuid ({exc})") from exc


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.compare:
        a = json.loads(Path(args.compare[0]).read_text(encoding="utf-8"))
        b = json.loads(Path(args.compare[1]).read_text(encoding="utf-8"))
        return compare(a, b, allow_unresolvable=args.allow_unresolvable)

    missing = [f for f in ("winner", "loser", "phase", "out") if not getattr(args, f)]
    if missing:
        print(
            "snapshot mode needs --winner --loser --phase --out (missing: "
            + ", ".join("--" + m for m in missing)
            + "); or use --compare A.json B.json",
            file=sys.stderr,
        )
        return 2

    winner = _norm_uuid(args.winner, "--winner")
    loser = _norm_uuid(args.loser, "--loser")

    pin_claim_ids: list[str] | None = None
    if args.pin_from:
        earlier = json.loads(Path(args.pin_from).read_text(encoding="utf-8"))
        if (earlier.get("winner"), earlier.get("loser")) != (winner, loser):
            print(
                f"refusing: --pin-from snapshot is for pair "
                f"({earlier.get('winner')}, {earlier.get('loser')}), not ({winner}, {loser})",
                file=sys.stderr,
            )
            return 2
        pin_claim_ids = pinned_ids_from(earlier)
        if not pin_claim_ids:
            print(
                f"refusing: --pin-from snapshot {args.pin_from} checked no claims — "
                "there is nothing to pin",
                file=sys.stderr,
            )
            return 2

    from km.common.config import load_config
    from km.common.db import get_engine

    derived_dir = Path(load_config().paths["derived"])

    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect() as conn:
        # OI-201 guard rails, in the same transaction as every read.
        conn.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"))
        conn.execute(text(f"SET LOCAL work_mem = '{WORK_MEM}'"))
        snap = snapshot(
            conn,
            winner=winner,
            loser=loser,
            phase=args.phase,
            derived_dir=derived_dir,
            pin_claim_ids=pin_claim_ids,
        )
        conn.rollback()  # read-only by construction; make it explicit

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snap, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    ps = snap["provenance_summary"]
    pin = snap["pinned_summary"]
    print(f"snapshot[{args.phase}] -> {out}")
    print(f"  claim counts     : {snap['claim_counts']}")
    print(
        f"  provenance       : {ps['pass']} pass / {ps['fail']} fail / "
        f"{ps['unresolvable']} unresolvable of {ps['checked']} checked"
    )
    print(
        f"  pinned ({snap['pinned_from']}) : {pin['pass']} pass / {pin['fail']} fail / "
        f"{pin['unresolvable']} unresolvable of {pin['checked']} checked "
        f"({pin['requested']} requested, {pin['missing']} not found)"
    )
    if not pin["pass"] and not ps["pass"]:
        print(
            "  ⚠ NOTHING was byte-verified in this snapshot — --compare will call it INCONCLUSIVE"
        )
    print(f"  relations        : {snap['relations']['count']}")
    print(f"  aliases          : { {k: len(v) for k, v in snap['aliases'].items()} }")
    print(
        f"  pages            : { {k: (v or {}).get('current_rev') for k, v in snap['pages'].items()} }"
    )
    print(f"  audit rows       : {len(snap['audit']) if snap.get('audit') is not None else 'n/a'}")
    return 1 if (ps["fail"] or pin["fail"]) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
