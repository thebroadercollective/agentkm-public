#!/usr/bin/env python3
"""Session-28 factorial A/B campaign runner — one arm-run over the 25-doc stratum (plan §2 D2).

Authority: ``docs/plans/session-28/2026-08-06-scope-polarity-factorial-ab-plan.md`` §1
(the three slices) + §2 D2; design ``docs/plans/session-27/2026-08-05-scope-polarity-joint-
design.md`` §6.

    session28_run_campaign.py --arm {v1,v1.1,v1.1-force,v1.2,v1.3} --run-tag <tag> \
        --out-dir docs/progress/session-28/scope-ab/runs/<tag>/ \
        [--passes 6] [--concurrency 8] [--resume] [--dry-run]

A THIN WRAPPER over ``oi144_run_campaign.py``, which is deliberately left byte-untouched so
the session-16 campaign stays reproducible. Everything operational is INHERITED from it
unchanged: lanes partitioned via the driver's own ``pin_endpoint``, strictly-sequential
execution per lane, the ≤8-in-flight-per-host owner ceiling, ``--resume`` completeness
checking (arm-matched), the campaign manifest/log layout, and live ``km`` READ-ONLY. What
this wrapper swaps is exactly the plan's two deltas:

  * ``--arm`` choices are the GPU arms (A0=v1, A1=v1.1, A2=v1.1-force, plus the session-29
    OI-205 rescue arm v1.2 — the driver's
    ``ARM_EXTRACTION_FLAGS`` / ``use_a2_schema`` / force-block carry the per-arm config);
  * the doc set is plan §1's three slices, ALL FULL-DOC (no Tier-B ``--only-chunks``):

      - **slice H** (13 hard-pair docs, top-13 by pole count): resolved BY FILENAME against
        live ``km`` exactly like ``CAMPAIGN_DOCS``; a filename carried by MORE THAN ONE
        active document must be pinned by a plan-listed ``doc_id`` prefix (the
        interim-clinical differential twins 420da67a/bbc7024f, and the post-quantum digital
        doc 1e5fdb3c whose scan twin shares the filename — the pinned doc is the one
        contributing the tcf-pairs hard poles, reproduced from
        ``eval/reports/session-27/tcf-pairs.jsonl``);
      - **slice W** (8 W2 gold-scope F4 docs): basename → sha256 via the corpus manifest
        (``eval/real/corpus/manifest.json``, the live ``[intake].manifest_path``) →
        ``km.documents`` by content sha;
      - **slice C** (4 D-IMPL-118 controls; ``Linear_Algebra_Review`` dropped per plan §1):
        by filename, except GOST-70177-22 whose scan twin shares the filename — it resolves
        via the manifest's ``pair_role == "digital"`` row (content-keyed, the same identity
        the driver's pinned canon sha detects as the gold-band reference).

  Any unresolved / ambiguous / missing doc FAILS LOUDLY (frozen corpus ⇒ consistency check,
  not tolerance). The campaign manifest persists doc_id, slug, slice and — for slice H —
  the contributing pair count.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
from pathlib import Path

_REPO_BOOTSTRAP = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_BOOTSTRAP / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi144_run_campaign as rc  # noqa: E402  (the inherited machinery — see module docstring)
from ab_extract_driver import ARM_EXTRACTION_FLAGS, HOST_STREAM_CAP, _ext_cfg  # noqa: E402

from km.claims.extract import ELIGIBLE_KINDS  # noqa: E402
from km.common.config import REPO_ROOT, effective_config, load_config  # noqa: E402
from km.common.db import get_engine  # noqa: E402

#: The GPU arms (design §6 + the OI-205 rescue arm, D-IMPL-141). The vote rules × polarity fold are OFFLINE factors
#: computed by the scorer from every arm's raw outputs — never a GPU arm here.
ARM_CHOICES: tuple[str, ...] = ("v1", "v1.1", "v1.1-force", "v1.2", "v1.3")

#: The live intake manifest — the corpus sha256 authority (CLAUDE.md: the manifest IS the
#: source_type authority; here it is the relpath→sha256 resolver for slices W and C-GOST).
CORPUS_MANIFEST_PATH = REPO_ROOT / "eval/real/corpus/manifest.json"

die = rc.die


# --------------------------------------------------------------------------- slice registry


@dataclasses.dataclass(frozen=True)
class SliceDoc:
    """One row of the plan-§1 doc registry (resolution recipe, not a resolved doc)."""

    filename: str  #: km.documents.filename (H/C) — also the manifest basename (W / C-GOST)
    slice: str  #: "H" | "W" | "C"
    pair_count: int | None = None  #: slice-H only: contributing hard-pair pole count
    doc_id_prefix: str | None = None  #: pin when the filename maps to >1 active document
    via_manifest: bool = False  #: resolve basename→sha256 via the corpus manifest
    manifest_role: str | None = None  #: manifest ``pair_role`` filter (C-GOST: "digital")


#: Slice H — top-13 hard-pair docs by pole count (plan §1, resolved on live km 2026-08-06).
#: The two interim-clinical rows are the differential TWINS (plan-pinned doc_id prefixes);
#: post-quantum is pinned to the hard-pair doc because its SCAN twin shares the filename.
#: TIE-BREAK AT POLE COUNT 6 (Fable review finding 4, verified by enumeration): six docs
#: tie at ×6 and only four seats remain; the plan's chosen four (bbc7024f, 06aeba98
#: avtoblokirovka, c8a11e46 rfc791, 1e5fdb3c post-quantum) MAXIMIZE the in-stratum
#: ASYMMETRIC pair coverage — the cell that arbitrates the vote rule — and every swap for
#: a dropped tier-6 doc (2f32d490 relsovaya-tsep, a04c6e44 rfc2104-hmac) loses asymmetric
#: pairs. The set is plan-frozen; do not re-derive it here.
SLICE_H: tuple[SliceDoc, ...] = (
    SliceDoc("schumacher_en_2002-season.html", "H", pair_count=28),
    SliceDoc("schumacher_en_2004-season.html", "H", pair_count=27),
    SliceDoc("hydro_en_grand-coulee-dam-wikipedia.html", "H", pair_count=22),
    SliceDoc("schumacher_en_1995-season.html", "H", pair_count=21),
    SliceDoc("hydro_ru_krasnoyarskaya-ges-wikipedia.html", "H", pair_count=20),
    SliceDoc("energy_ru_lng-market-q3-2025-seala.html", "H", pair_count=16),
    SliceDoc("hydro_ru_bratskaya-ges-wikipedia.html", "H", pair_count=16),
    SliceDoc("interim-clinical-considerations.pdf", "H", pair_count=12, doc_id_prefix="420da67a"),
    SliceDoc("hydro_ru_sayano-shushenskaya-ges-wikipedia.html", "H", pair_count=10),
    SliceDoc("interim-clinical-considerations.pdf", "H", pair_count=6, doc_id_prefix="bbc7024f"),
    SliceDoc("hsr_ru_avtoblokirovka-wikipedia.html", "H", pair_count=6),
    SliceDoc("rfc791.mhtml", "H", pair_count=6),
    SliceDoc("crypto_en_post-quantum-wikipedia.pdf", "H", pair_count=6, doc_id_prefix="1e5fdb3c"),
)

#: Slice W — the F4 gold-scope family (81 of 94 scoped worldspec gold facts, plan §1).
SLICE_W: tuple[SliceDoc, ...] = tuple(
    SliceDoc(fn, "W", via_manifest=True)
    for fn in (
        "f4-polarwatch-scope-notes-en.md",
        "f4-kv880-matritsa-rezhimov-ru.md",
        "f4-kv880-duty-matrix-en.md",
        "f4-genset-gx40-rukovodstvo-rezhimov-ru.md",
        "f4-genset-gx40-scope-manual-en.md",
        "f4-brimfjord-oblast-primeneniya-ru.eml",
        "f4-quay-scope-watch-en.txt",
        "f4-brimfjord-scope-thread-en.eml",
    )
)

#: Slice C — D-IMPL-118 controls minus ``Linear_Algebra_Review.pdf`` (plan §1). GOST is
#: content-keyed to the DIGITAL corpus row (its scan-sim twin shares the filename).
SLICE_C: tuple[SliceDoc, ...] = (
    SliceDoc("GOST-70177-22.pdf", "C", via_manifest=True, manifest_role="digital"),
    SliceDoc("crypto_en_rfc3447-rsa-pkcs1.txt", "C"),
    SliceDoc("schumacher_en_mercedes-comeback.html", "C"),
    SliceDoc("rfc768.mhtml", "C"),
)

SLICE_DOCS: tuple[SliceDoc, ...] = SLICE_H + SLICE_W + SLICE_C


@dataclasses.dataclass
class SliceDocPlan(rc.DocPlan):
    """A :class:`oi144_run_campaign.DocPlan` carrying its plan-§1 slice + pair count, both
    persisted in the campaign manifest (plan §2 D2)."""

    slice: str = ""
    pair_count: int | None = None

    def as_dict(self) -> dict:
        d = super().as_dict()
        d["slice"] = self.slice
        d["pair_count"] = self.pair_count
        return d


def doc_slug(sd: SliceDoc, doc_id: str) -> str:
    """Filesystem slug; twin-safe: a doc_id-pinned row appends its pin so two documents
    sharing one filename never share one ``.jsonl``."""
    base = rc.slugify(sd.filename)
    return f"{base}-{sd.doc_id_prefix}" if sd.doc_id_prefix else base


# --------------------------------------------------------------------------- resolution


def _db_rows(conn, sql: str, **params):
    """Module-level seam over :func:`oi144_run_campaign._rows` (unit tests fake it)."""
    return rc._rows(conn, sql, **params)


def load_corpus_manifest(path: Path = CORPUS_MANIFEST_PATH) -> dict:
    import json

    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die(f"corpus manifest unreadable: {path}: {exc}")
        raise  # unreachable


def manifest_sha_for(sd: SliceDoc, manifest: dict) -> str:
    """Resolve a via-manifest row's basename (+ optional ``pair_role``) to its raw sha256.

    Exactly-one rule, fail-loud: a basename missing from the manifest, or matching more
    than one row after the role filter, stops the campaign."""
    hits = []
    for f in manifest.get("files", []):
        if str(f.get("path", "")).rsplit("/", 1)[-1] != sd.filename:
            continue
        if sd.manifest_role is not None and f.get("pair_role") != sd.manifest_role:
            continue
        hits.append(str(f["sha256"]))
    if len(hits) != 1:
        role = f" (pair_role={sd.manifest_role})" if sd.manifest_role else ""
        die(
            f"slice-{sd.slice} doc {sd.filename!r}{role} resolved to {len(hits)} corpus-"
            f"manifest rows {hits} — expected exactly one ({CORPUS_MANIFEST_PATH})"
        )
    return hits[0]


def resolve_slice_plans(
    conn, *, batch_max: int, manifest: dict | None = None
) -> list[SliceDocPlan]:
    """Resolve plan §1's 25-doc stratum from live ``km`` (READ-ONLY) into plans.

    ALL slices run FULL-DOC (``only_chunks=None`` — plan §1: no Tier-B; slice H needs
    whole-doc emissions for the counterfactual). Every failure mode is a hard stop."""
    manifest = load_corpus_manifest() if manifest is None else manifest

    # --- via-manifest rows (W + C-GOST): basename → sha256 → km.documents ---------------
    sha_by_row: dict[int, str] = {
        i: manifest_sha_for(sd, manifest) for i, sd in enumerate(SLICE_DOCS) if sd.via_manifest
    }
    sha_rows = (
        _db_rows(
            conn,
            "SELECT doc_id::text AS doc_id, sha256, filename FROM km.documents"
            " WHERE sha256 = ANY(:shas) AND status = 'active'",
            shas=sorted(set(sha_by_row.values())),
        )
        if sha_by_row
        else []
    )
    docs_by_sha: dict[str, list[dict]] = {}
    for r in sha_rows:
        docs_by_sha.setdefault(r["sha256"], []).append(dict(r))

    # --- by-filename rows (H + the rest of C) --------------------------------------------
    fn_names = sorted({sd.filename for sd in SLICE_DOCS if not sd.via_manifest})
    fn_rows = _db_rows(
        conn,
        # OI-319: `sha256` is selected here too — the LANE PIN is content-keyed, so every
        # resolved document must carry its content sha, not only the via-manifest ones.
        "SELECT doc_id::text AS doc_id, sha256, filename FROM km.documents"
        " WHERE filename = ANY(:fns) AND status = 'active'",
        fns=fn_names,
    )
    docs_by_name: dict[str, list[dict]] = {}
    for r in fn_rows:
        docs_by_name.setdefault(r["filename"], []).append(dict(r))

    resolved: list[tuple[SliceDoc, str, str]] = []  # (row, doc_id, doc_sha256)
    problems: list[str] = []
    for i, sd in enumerate(SLICE_DOCS):
        if sd.via_manifest:
            hits = docs_by_sha.get(sha_by_row[i], [])
            if len(hits) != 1:
                problems.append(
                    f"[{sd.slice}] {sd.filename!r} sha256={sha_by_row[i][:12]}… -> "
                    f"{len(hits)} active documents {[h['doc_id'] for h in hits]}"
                )
                continue
            resolved.append((sd, hits[0]["doc_id"], str(hits[0]["sha256"])))
            continue
        hits = docs_by_name.get(sd.filename, [])
        if sd.doc_id_prefix is not None:
            pinned = [h for h in hits if h["doc_id"].startswith(sd.doc_id_prefix)]
            if len(pinned) != 1:
                problems.append(
                    f"[{sd.slice}] {sd.filename!r} doc_id prefix {sd.doc_id_prefix!r} -> "
                    f"{len(pinned)} of {len(hits)} active documents "
                    f"{[h['doc_id'] for h in hits]} — the frozen corpus moved under the plan"
                )
                continue
            resolved.append((sd, pinned[0]["doc_id"], str(pinned[0]["sha256"])))
            continue
        if len(hits) != 1:
            problems.append(
                f"[{sd.slice}] {sd.filename!r} -> {len(hits)} active documents "
                f"{[h['doc_id'] for h in hits]} (an ambiguous filename needs a plan-listed "
                "doc_id pin)"
            )
            continue
        resolved.append((sd, hits[0]["doc_id"], str(hits[0]["sha256"])))
    if problems:
        die(
            "slice resolution failed (every doc must resolve to exactly ONE active "
            "document):\n  " + "\n  ".join(problems)
        )

    # --- slugs (twin-safe) + eligible-chunk counts ---------------------------------------
    slugs = [doc_slug(sd, did) for sd, did, _ in resolved]
    if len(set(slugs)) != len(slugs):
        die(f"slug collision in the resolved slice set: {sorted(slugs)}")
    dup_ids = {
        d for d in (did for _, did, _ in resolved) if [x for _, x, _ in resolved].count(d) > 1
    }
    if dup_ids:
        die(f"two slice rows resolved to the SAME document: {sorted(dup_ids)}")

    ids = [did for _, did, _ in resolved]
    elig_rows = _db_rows(
        conn,
        "SELECT doc_id::text AS doc_id, count(*) AS n FROM km.chunks"
        " WHERE doc_id = ANY(CAST(:ids AS uuid[])) AND kind = ANY(:kinds) AND NOT quoted"
        " AND extract_eligible AND retrievable GROUP BY 1",
        ids=ids,
        kinds=list(ELIGIBLE_KINDS),
    )
    elig_by_doc = {r["doc_id"]: int(r["n"]) for r in elig_rows}

    plans: list[SliceDocPlan] = []
    for (sd, did, doc_sha), slug in zip(resolved, slugs, strict=False):
        n_eligible = elig_by_doc.get(did, 0)
        if n_eligible == 0:
            die(f"{sd.filename!r} ({did}) has 0 eligible chunks — the driver would exit")
        plans.append(
            SliceDocPlan(
                filename=sd.filename,
                doc_id=did,
                doc_sha256=doc_sha,
                tier=sd.slice,  # DocPlan's tier column carries the slice for lane printing
                slug=slug,
                only_chunks=None,  # ALL full-doc (plan §1)
                pole_chunks=None,
                n_eligible=n_eligible,
                n_batches=rc.batches_per_pass(n_eligible, batch_max),
                slice=sd.slice,
                pair_count=sd.pair_count,
            )
        )
    return plans


# --------------------------------------------------------------------------- CLI


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="session-28 factorial A/B campaign runner — one arm-run over the "
        "25-doc stratum (13 H + 8 W + 4 C)"
    )
    ap.add_argument("--arm", required=True, choices=ARM_CHOICES, help="GPU arm (design §6)")
    ap.add_argument("--run-tag", required=True, help="replicate label, e.g. a0-r1")
    ap.add_argument("--out-dir", required=True, help="directory for this arm-run's artifacts")
    ap.add_argument(
        "--passes",
        type=int,
        default=6,
        help="PINNED at 6 for every measured run (plan D4 / review C1); 2 for the rfc768 "
        "shakedown only",
    )
    ap.add_argument(
        "--concurrency",
        type=int,
        default=8,
        help=f"within-document fan-out inside ONE driver process; ceiling {HOST_STREAM_CAP} "
        "(owner per-host rule; one process per lane, so this IS the per-host width)",
    )
    ap.add_argument("--resume", action="store_true", help="continue an existing --out-dir")
    ap.add_argument("--dry-run", action="store_true", help="resolve + print the plan, run nothing")
    args = ap.parse_args(argv)

    if args.passes < 1:
        die(f"--passes must be >= 1, got {args.passes}")
    if not 1 <= args.concurrency <= HOST_STREAM_CAP:
        die(
            f"--concurrency must be in 1..{HOST_STREAM_CAP} (owner per-host ceiling); "
            f"got {args.concurrency}"
        )
    if args.passes != 6:
        print(
            f"WARNING: --passes {args.passes} != 6. Measured runs are PINNED at 6 "
            "(plan D4); this run is a shakedown, not a replicate.",
            file=sys.stderr,
        )
    print(
        f"arm={args.arm} extraction-flag deltas (driver-injected): "
        f"{ARM_EXTRACTION_FLAGS[args.arm]}",
        flush=True,
    )

    out_dir = Path(args.out_dir).resolve()
    if not args.dry_run:
        rc.check_out_dir(out_dir, resume=args.resume)
    if not rc.VENV_PYTHON.exists():
        die(f"interpreter not found: {rc.VENV_PYTHON}")
    if not rc.DRIVER.exists():
        die(f"driver not found: {rc.DRIVER}")

    cfg = load_config()
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        eff = effective_config(conn, cfg.toml)
        ext = _ext_cfg(dataclasses.replace(cfg, toml=eff))
        endpoints = list(ext.get("endpoints") or []) or [str(ext["endpoint"])]
        batch_max = int(ext.get("batch_chunks_max") or 4)
        plans = resolve_slice_plans(conn, batch_max=batch_max)

    lanes = rc.assign_lanes(plans, endpoints)
    ordered = [p for members in lanes.values() for p in members]
    return rc.execute_campaign(
        ordered,
        arm=args.arm,
        run_tag=args.run_tag,
        passes=args.passes,
        concurrency=args.concurrency,
        out_dir=out_dir,
        resume=args.resume,
        dry_run=args.dry_run,
        endpoints=endpoints,
    )


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:  # pragma: no cover
        print("\ninterrupted", file=sys.stderr)
        raise SystemExit(130) from None
