"""T-M4 — build the LPT submit order for the run campaign.

Plan: ``docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md`` Track M:
"Resolve by sha256; longest-processing-time-first (Bitwig, Allen-Strange, the big scans)
to compress the makespan; verify every path exists before the first submit."

Reads the PROMOTED manifest (default ``eval/real/corpus/manifest.json``) and refuses a
staging or gate-failed one — the submit order must be derived from the frozen corpus
authority, not a draft (D-10). Every row is re-verified (path exists + bytes re-hash to
the declared sha256) so drift between freeze and submit fails loudly BEFORE the first
document enters the pipeline. The cost key is T-M1's ``projected_chunks`` — the measured
per-format model — sorted descending with a deterministic path tiebreak.

Output: ``submit-order.json`` (ranked rows with projections, for the record) and
``submit-order.txt`` (one absolute path per line, the exact `km ingest submit` sequence).

``--subset smoke-subset.json`` additionally writes ``smoke-submit-order.json`` /
``smoke-submit-order.txt`` beside them: the SAME LPT order, filtered to the subset's rows
**by sha256** (E-smoke plan §E rule 6 forbids a basename join — the corpus carries
same-named scan/digital pairs, so a basename join would silently submit the wrong half).
The full order is still built first, so the manifest's path/hash re-verification covers
every row, not just the subset's. The subset file's ``manifest_sha256`` must equal the
manifest actually read — a subset derived against a different manifest is a REFUSAL
(``--allow-subset-manifest-drift`` overrides, for dry runs only), and a subset carrying **no**
``manifest_sha256`` stamp at all is the same refusal: the stamp is the only enforcement of the
E-smoke §D1 ordering (backfill → re-derive the subset → build the order), so an unstamped file
must never bypass it silently (Fable round 1, m1). Session 77, E-smoke pre-execution review M3.

STORE-P (session 143, lane s143-runbook; plan r4 7.0.1, review REVIEW-PLAN-r4-scoped-fable MINOR-3, controller D-549):
two narrow acceptances for a list promoted by ``build_run_manifest.py promote``, each checked on the manifest read here.
  (a) FAIL gates accepted by the promotion. promote() keeps the build's FAIL rows and records what it accepted under
      ``promotion_acceptances`` (key ``gate``; the gates' key is ``gate_id``). A FAIL manifest is accepted ONLY when
      ``staging`` is the JSON value false, ``promoted_from_sha256`` is a full 64-hex sha256, no gate id repeats, and the
      set of FAIL gate ids EQUALS the set of accepted gate ids (an acceptance with no FAIL, a FAIL with no acceptance,
      an extra or a repeated acceptance: each refused). Never under ``--allow-staging``. A manifest with no FAIL and a
      non-empty ``promotion_acceptances`` is refused too; an absent or empty list with no FAIL is the legacy path.
  (b) A subset bound to the promoted list. promote() rewrites header fields, so the promoted file's sha256 is not the
      staged one the subset was drawn from. A subset is accepted when its ``manifest_sha256`` equals the manifest's
      ``promoted_from_sha256`` (``staging`` false) AND its ``files_digest`` equals the digest of the manifest's
      ``files[]`` computed here (eval/tools/manifest_files_digest.py, files_digest_v1). A ``files_digest`` that is
      present is checked on every path, the exact-sha path included. The exact-sha path, the no-stamp refusal and
      ``--allow-subset-manifest-drift`` (dry runs only) are unchanged. The output files' shape is unchanged.
  (d) The pinned sample (s143-esmoke REVIEW-esmoke-opus finding 1): rows are joined to the manifest by rows[].sha256
      ONLY; a row's own ``path`` is never read (the emitted paths are the manifest's). ``--expect-subset-sha256``
      refuses a subset file whose bytes do not hash to the pinned sha256, and it is REQUIRED on the promoted path.
  (c) Gates are READ, never re-run (D-559): only the recorded ``gates[]`` verdicts are consulted; no gate function
      (G-X1 included, which FAILs under main's km.toml since OI-1014) is called and no km.toml is read.

Run:
    python eval/tools/build_submit_order.py \
        --manifest eval/real/corpus/manifest.json \
        --out-dir eval/reports/session-20/tm4
    python eval/tools/build_submit_order.py \
        --subset eval/reports/session-77/e-smoke/smoke-subset.json \
        --out-dir eval/reports/session-77/e-smoke
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_run_manifest import projected_chunks  # noqa: E402
from manifest_files_digest import DIGEST_NAME, files_digest  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


class SubmitOrderError(RuntimeError):
    """Any condition under which submitting would be unsafe. Always fail-loud."""


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _hex64(v: object) -> bool:
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def check_gates(data: dict, manifest_path: Path, *, allow_staging: bool = False) -> str:
    """Refuse a manifest's gates unless every FAIL is one its promotion accepted (module docstring, STORE-P (a)).

    Returns "no-fail" or "fail-accepted". Every refusal message names the FAIL gates ("carries FAIL gates")."""
    gate_ids = [g["gate_id"] for g in data.get("gates", [])]
    failed = [g["gate_id"] for g in data.get("gates", []) if g.get("verdict") == "FAIL"]
    acc = data.get("promotion_acceptances")
    if acc is not None and not isinstance(acc, list):
        raise SubmitOrderError(f"{manifest_path}: promotion_acceptances is not a list")
    acc = acc or []
    if not failed:
        if acc:
            names = ", ".join(str(a.get("gate") if isinstance(a, dict) else a) for a in acc)
            raise SubmitOrderError(
                f"{manifest_path} carries FAIL gates: none, but promotion_acceptances names {names} — "
                "an acceptance for a gate that is not FAIL is refused"
            )
        return "no-fail"
    where = f"{manifest_path} carries FAIL gates: {', '.join(failed)}"
    if allow_staging:
        raise SubmitOrderError(f"{where} — a FAIL is never accepted under --allow-staging")
    if data.get("staging") is not False:
        raise SubmitOrderError(
            f"{where} — accepted only on a promoted manifest (staging is not false)"
        )
    if not _hex64(data.get("promoted_from_sha256")):
        raise SubmitOrderError(f"{where} — no full promoted_from_sha256 (not a promote() output)")
    if len(set(gate_ids)) != len(gate_ids):
        raise SubmitOrderError(f"{where} — a gate id repeats in gates[]")
    accepted = [a.get("gate") if isinstance(a, dict) else None for a in acc]
    if not accepted or not all(isinstance(g, str) and g for g in accepted):
        raise SubmitOrderError(
            f"{where} — not accepted (promotion_acceptances names no gate for every record)"
        )
    if len(set(accepted)) != len(accepted):
        raise SubmitOrderError(f"{where} — a gate is accepted twice in promotion_acceptances")
    if set(accepted) != set(failed):
        raise SubmitOrderError(
            f"{where} — the accepted set ({', '.join(sorted(accepted))}) is not the FAIL set "
            f"({', '.join(sorted(failed))})"
        )
    return "fail-accepted"


def build_order(manifest_path: Path, *, allow_staging: bool = False) -> list[dict]:
    """Load, verify, and LPT-order the manifest rows. Raises SubmitOrderError on any
    staging/gate/path/hash problem — a partial submit list must never be produced."""
    manifest_path = Path(manifest_path)
    data = json.loads(manifest_path.read_text(encoding="utf-8"))

    if data.get("staging") and not allow_staging:
        raise SubmitOrderError(
            f"{manifest_path} is a staging manifest — promote it first "
            "(build_run_manifest.py promote); --allow-staging is for dry runs only"
        )
    check_gates(data, manifest_path, allow_staging=allow_staging)

    rows = data["files"]
    missing = [r["path"] for r in rows if not Path(r["path"]).is_file()]
    if missing:
        raise SubmitOrderError(
            f"{len(missing)} manifest path(s) missing on disk (first: {missing[0]})"
        )
    drifted = [r["path"] for r in rows if _sha256_file(Path(r["path"])) != r["sha256"]]
    if drifted:
        raise SubmitOrderError(
            f"{len(drifted)} file(s) no longer re-hash to their declared sha256 "
            f"(first: {drifted[0]}) — the corpus drifted after the freeze"
        )

    ordered = []
    for r in rows:
        chunks, basis = projected_chunks(r)
        ordered.append(
            {
                "path": r["path"],
                "sha256": r["sha256"],
                "bucket": r.get("bucket"),
                "source_type": r.get("source_type"),
                "projected_chunks": round(chunks, 2),
                "projection_basis": basis,
            }
        )
    ordered.sort(key=lambda r: (-r["projected_chunks"], r["path"]))
    for i, r in enumerate(ordered, start=1):
        r["rank"] = i
    return ordered


def check_subset_stamp(
    data: dict,
    subset_path: Path,
    *,
    manifest_sha256: str,
    manifest: dict | None = None,
    allow_drift: bool = False,
) -> str:
    """Bind a subset to the manifest read here; returns the path taken: "exact", "promoted" or "drift-allowed".

    exact     the subset's ``manifest_sha256`` is the sha256 of the manifest's bytes (the old path);
    promoted  it is the manifest's ``promoted_from_sha256`` (``staging`` false) and the subset's ``files_digest``
              equals files_digest_v1 of the manifest's files[] (module docstring, STORE-P (b)).
    A ``files_digest`` the subset carries is checked on both paths."""
    stamped = data.get("manifest_sha256")
    if allow_drift:
        return "drift-allowed"
    if not stamped:
        # m1: the stamp is the ONLY enforcement of the D1 ordering (backfill → re-derive →
        # order). An unstamped subset must fail loudly, not slip through the guard.
        raise SubmitOrderError(
            f"{subset_path} carries no `manifest_sha256` stamp — the stamp is what pins the "
            "subset to the manifest it was derived from; re-derive it "
            "(eval/tools/e_smoke_subset.py) or pass --allow-subset-manifest-drift"
        )
    has_digest = "files_digest" in data
    if has_digest:
        if manifest is None or not isinstance(manifest.get("files"), list):
            raise SubmitOrderError(
                f"{subset_path} carries a files_digest but no manifest files[] was given to check it against"
            )
        want = files_digest(manifest["files"])
        if data.get("files_digest") != want:
            raise SubmitOrderError(
                f"{subset_path} files_digest {data.get('files_digest')!s:.16}... is not the {DIGEST_NAME} of the "
                f"manifest read here ({want[:16]}...) — the subset and the manifest's rows disagree"
            )
    if stamped == manifest_sha256:
        return "exact"
    if (
        has_digest
        and manifest is not None
        and manifest.get("staging") is False
        and _hex64(manifest.get("promoted_from_sha256"))
        and stamped == manifest.get("promoted_from_sha256")
    ):
        return "promoted"
    raise SubmitOrderError(
        f"{subset_path} was derived against manifest sha256 {stamped}, but the "
        f"manifest read here hashes to {manifest_sha256}"
        + (
            ""
            if has_digest
            else " (a subset of a promoted list must also carry the files_digest of its rows)"
        )
        + " — re-derive the subset (eval/tools/e_smoke_subset.py) or pass --allow-subset-manifest-drift"
    )


def filter_subset(
    ordered: list[dict],
    subset_path: Path,
    *,
    manifest_sha256: str,
    allow_drift: bool = False,
    manifest: dict | None = None,
    subset_data: dict | None = None,
) -> list[dict]:
    """Filter the LPT order to the subset's rows, joined by sha256 ONLY.

    Refuses on: a subset whose stamp binds it to no manifest read here (:func:`check_subset_stamp`); a subset row
    whose sha256 is in no ordered row; a duplicate sha256 inside the subset. Order is the full order's order — the
    returned rows carry the full-order ``rank`` unchanged plus a 1-based ``subset_rank``. ``manifest`` is the parsed
    manifest whose bytes hash to ``manifest_sha256``; without it only the exact-sha path can pass. ``subset_data`` is
    the subset already parsed from the bytes the caller pinned (main() passes it, so the pinned bytes and the
    filtered bytes are ONE read); without it the file is read here."""
    subset_path = Path(subset_path)
    data = (
        subset_data
        if subset_data is not None
        else json.loads(subset_path.read_text(encoding="utf-8"))
    )
    check_subset_stamp(
        data,
        subset_path,
        manifest_sha256=manifest_sha256,
        manifest=manifest,
        allow_drift=allow_drift,
    )
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        raise SubmitOrderError(f"{subset_path}: no `rows` list")
    wanted: list[str] = []
    for r in rows:
        sha = r.get("sha256")
        if not sha:
            raise SubmitOrderError(f"{subset_path}: a subset row carries no sha256")
        wanted.append(sha)
    dupes = sorted({s for s in wanted if wanted.count(s) > 1})
    if dupes:
        raise SubmitOrderError(f"{subset_path}: duplicate sha256 in subset: {', '.join(dupes)}")
    by_sha = {r["sha256"]: r for r in ordered}
    missing = [s for s in wanted if s not in by_sha]
    if missing:
        raise SubmitOrderError(
            f"{len(missing)} subset sha256 not present in the manifest order "
            f"(first: {missing[0]}) — the subset and the manifest disagree"
        )
    picked = [dict(r) for r in ordered if r["sha256"] in set(wanted)]
    for i, r in enumerate(picked, start=1):
        r["subset_rank"] = i
    return picked


def emit(
    ordered: list[dict],
    *,
    out_json: Path,
    out_list: Path,
    extra: dict | None = None,
) -> None:
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(
        json.dumps(
            {
                "generated": datetime.now(UTC).isoformat(),
                "generated_by": "eval/tools/build_submit_order.py (T-M4)",
                "policy": "LPT by projected_chunks desc, path asc tiebreak",
                **(extra or {}),
                "count": len(ordered),
                "order": ordered,
            },
            indent=1,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    out_list.parent.mkdir(parents=True, exist_ok=True)
    out_list.write_text("\n".join(r["path"] for r in ordered) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", type=Path, default=REPO_ROOT / "eval/real/corpus/manifest.json")
    ap.add_argument("--out-dir", type=Path, default=REPO_ROOT / "eval/reports/session-20/tm4")
    ap.add_argument(
        "--allow-staging",
        action="store_true",
        help="dry-run against a staging manifest (NEVER for the real submit)",
    )
    ap.add_argument(
        "--subset",
        type=Path,
        help=(
            "smoke-subset.json (eval/tools/e_smoke_subset.py --out); also writes "
            "smoke-submit-order.json/.txt, the same LPT order filtered by sha256"
        ),
    )
    ap.add_argument(
        "--allow-subset-manifest-drift",
        action="store_true",
        help=(
            "accept a subset stamped with a different manifest sha256, or carrying no "
            "stamp at all (dry runs only — never at D2)"
        ),
    )
    ap.add_argument(
        "--expect-subset-sha256",
        help=(
            "the pinned sha256 of the --subset file's bytes; a different file is refused. Required when the subset "
            "binds to a promoted list or carries a files_digest, also under --allow-subset-manifest-drift; refused "
            "without --subset"
        ),
    )
    args = ap.parse_args(argv)
    try:
        ordered = build_order(args.manifest, allow_staging=args.allow_staging)
        subset_rows = None
        stamp_path = None
        if args.expect_subset_sha256 and not args.subset:
            raise SubmitOrderError(
                "--expect-subset-sha256 is given without --subset: nothing to pin"
            )
        if args.subset:
            sub_raw = Path(args.subset).read_bytes()
            sub_sha = hashlib.sha256(sub_raw).hexdigest()
            want_sub = (args.expect_subset_sha256 or "").strip().lower()
            if want_sub and sub_sha != want_sub:
                raise SubmitOrderError(
                    f"{args.subset} hashes to {sub_sha[:16]}..., not the pinned sample's {want_sub[:16]}... — "
                    "the subset file is not the one pinned"
                )
            raw = Path(args.manifest).read_bytes()
            man_sha = hashlib.sha256(raw).hexdigest()
            man = json.loads(raw.decode("utf-8"))
            sub_data = json.loads(sub_raw.decode("utf-8"))
            stamp_path = check_subset_stamp(
                sub_data,
                args.subset,
                manifest_sha256=man_sha,
                manifest=man,
                allow_drift=args.allow_subset_manifest_drift,
            )
            # the pin is required on the promoted path, and for any subset stamped with a files_digest (a subset of a
            # promoted list by the contract) even under --allow-subset-manifest-drift: the drift flag never waives it
            if (stamp_path == "promoted" or "files_digest" in sub_data) and not want_sub:
                raise SubmitOrderError(
                    f"{args.subset} binds to a promoted list: pass its pinned sha256 as --expect-subset-sha256 "
                    "(required on that path; --allow-subset-manifest-drift does not waive it)"
                )
            subset_rows = filter_subset(
                ordered,
                args.subset,
                manifest_sha256=man_sha,
                allow_drift=args.allow_subset_manifest_drift,
                manifest=man,
                subset_data=sub_data,
            )
    except SubmitOrderError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    emit(
        ordered,
        out_json=args.out_dir / "submit-order.json",
        out_list=args.out_dir / "submit-order.txt",
    )
    top = ordered[:5]
    print(f"rows={len(ordered)} -> {args.out_dir}")
    for r in top:
        print(f"  #{r['rank']:>3} {r['projected_chunks']:>8} chunks  {Path(r['path']).name}")
    if subset_rows is not None:
        emit(
            subset_rows,
            out_json=args.out_dir / "smoke-submit-order.json",
            out_list=args.out_dir / "smoke-submit-order.txt",
            extra={
                "subset": str(args.subset),
                "subset_join": "sha256 (never basename — e-smoke plan §E rule 6)",
                "manifest": str(args.manifest),
            },
        )
        print(
            f"subset rows={len(subset_rows)} stamp={stamp_path} -> "
            f"{args.out_dir}/smoke-submit-order.{{json,txt}}"
        )
        for r in subset_rows[:5]:
            print(
                f"  #{r['subset_rank']:>3} (full #{r['rank']}) "
                f"{r['projected_chunks']:>8} chunks  {Path(r['path']).name}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
