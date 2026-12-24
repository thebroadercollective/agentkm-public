"""Leg R's CLI (TASKPLAN-XB2 r2 XB2-B; contract 3.5). PYTHONPATH=<lane>/src:<lane>/eval/tools.

    set -a; . /etc/km/env; set +a       # the freeze's READ-ONLY production read (the DSN is never printed)
    python -m xprompt.legr freeze --rules RULES --out DIR --closed-list FILE|none:<D-row>
        [--s0-manifest P] [--deployed-toml T]
        [--source-db km_clone_<name> --canon-root DIR --canon-manifest SHA256SUMS --identity-record F]
    python -m xprompt.legr freeze --check --rules RULES --source-db km_clone_<name> --canon-root DIR
        --canon-manifest SHA256SUMS [--identity-record F] [--reader-probe] [--flagged-chunks LO:HI] [--d1-min N]
        [--deployed-toml T]
    python -m xprompt.legr verify --manifest M [--audit] [--rules RULES]
    python -m xprompt.legr plan --manifest M --rules RULES [--spent N] [--leg-r-only] [--deployed-toml T]
        [--arrangement F]
    python -m xprompt.legr run --manifest M --arm-file F --rules RULES --out R --spent N [--canary-only] [--limit-docs N]
        [--dry-run clean|faults|late|late-rel|kinds|runaway] [--deployed-toml T]
        [--runs X --reference-identity F [--reference-identity F2]] [--ceiling-waived-by R-146-46]
        [--canary-print-only RS5]          (R-146-46 / DESIGN-XC3 candidate runs: legr_run's docstring)
    python -m xprompt.legr canary-check --run-dir D --rules RULES

freeze: the ONE-SHOT draw on production ``km`` (legr_dataset.freeze; one REPEATABLE READ READ ONLY snapshot; no model
call; no store write). With ``--source-db`` the same freeze reads a NAMED KEPT COPY of the pre-reset store instead
(CARD-REPEAT r1 S0-8; owner R-147-107 route (d)): a ``km_clone_*`` database, never the live ``km``, its DSN the
environment's ``KM_DATABASE_URL`` with the database replaced (never printed), the canonical text from the keep's
``--canon-root`` checked by hash against ``--canon-manifest`` (a sha256sum listing relative to the root), and
``--identity-record`` (the clone's K0-CLONE-IDENTITY file; REQUIRED for a kept-copy freeze, optional for ``--check``)
holding every row count of the record and its database COMMENT to the copy's.
``freeze --check`` (needs ``--source-db``): the firming checks of D-2059 on that kept copy, NOTHING written, no seed
drawn (legr_dataset.check_copy: stratum C's candidate counts per language, stratum F's census, the canon by hash and,
with ``--reader-probe``, production's reader on every candidate); rc 0 CHECK-OK, 2 CHECK-PROBLEMS or refused.
verify: the dataset door, and with ``--audit`` the C2 item audit (text-free). plan: zero calls;
section 7's sizing from the manifest and the serve arrangement and THE CALL DOOR against the approved calls.
run: the Leg R driver (legr_run; --spent is required live: the runtime call door counts from it). canary-check:
RS1-RS6 on a run's canary rows (RS6: sidefile derive on its raw output).

Exit codes everywhere: 0 done, 2 refused / NO READING before any call, 3 VOID or a content STOP. Output is
text-free (counts, hashes, verdict lines); documents are named by their label (``en#1``), never by id.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
#: S0's live manifest (byte-identical in the three live S0 run dirs; its sha256 is the draw block's count door)
DEFAULT_S0_MANIFEST = Path(
    "/home/user/km-runs/s146/xb1/s0-20261207T081054Z/out/local-only/manifest.json"
)
#: ``freeze --check``'s stratum-F eligible-chunk band when --flagged-chunks is not given (legr_dataset.check_copy's own)
DEFAULT_FLAGGED_CHUNKS = "1:60"


def main_checkout_toml(repo: Path = REPO) -> Path | None:
    """The MAIN checkout's km.toml (the deployed one; a lane worktree's common git dir's parent)."""
    try:
        p = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if p.returncode != 0 or not p.stdout.strip():
        return None
    toml = Path(p.stdout.strip()).parent / "km.toml"
    return toml if toml.is_file() else None


def _deployed(arg: str | None) -> Path:
    path = Path(arg) if arg else main_checkout_toml()
    if path is None or not path.is_file():
        raise SystemExit("LEGR REFUSED: no deployed km.toml (pass --deployed-toml)")
    return path.resolve()


def cmd_freeze(a: argparse.Namespace) -> int:
    from km.common.config import load_config
    from xprompt import legr_dataset as LS
    from xprompt import legr_draw as LD

    deployed = _deployed(a.deployed_toml)
    km_toml = os.environ.get("KM_TOML")
    if km_toml and Path(km_toml).resolve() != deployed:
        print(
            f"LEGR FREEZE REFUSED KM_TOML is set to {km_toml}, not the deployed km.toml {deployed}",
            flush=True,
        )
        return 2
    problem = _freeze_args_problem(a)
    if problem:
        print(f"LEGR FREEZE REFUSED {problem}", flush=True)
        return 2
    os.environ["KM_TOML"] = str(
        deployed
    )  # every in-process reader reads the deployed km.toml (as S0 did)
    try:
        cfg = load_config(toml_path=deployed)
        if a.source_db is not None:
            store: Any = LD.KeptCopyStore(
                cfg,
                a.source_db,
                canon_root=Path(a.canon_root),
                canon_manifest=Path(a.canon_manifest),
                identity_record=None if a.identity_record is None else Path(a.identity_record),
            )
        else:
            store = LD.DbStore(cfg, expect_db=a.expect_db) if a.expect_db != "km" else None
        if a.check:
            lo, hi = _band(DEFAULT_FLAGGED_CHUNKS if a.flagged_chunks is None else a.flagged_chunks)
            rep = LS.check_copy(
                rules_path=Path(a.rules),
                store=store,
                flagged_band=(lo, hi),
                reader_probe=a.reader_probe,
                d1_min=a.d1_min,
            )
            for line in LS.check_lines(rep):
                print(line, flush=True)
            return 0 if not rep["problems"] else 2
        out = LS.freeze(
            rules_path=Path(a.rules),
            out_dir=Path(a.out),
            closed_list_arg=a.closed_list,
            s0_manifest=DEFAULT_S0_MANIFEST if a.s0_manifest is None else Path(a.s0_manifest),
            cfg=cfg,
            store=store,
            deployed_toml=deployed,
        )
    except (LS.LegRRefused, LD.DrawRefused) as exc:
        print(f"LEGR FREEZE REFUSED {exc}", flush=True)
        return 2
    finally:
        if km_toml is None:
            os.environ.pop("KM_TOML", None)
        else:
            os.environ["KM_TOML"] = km_toml
    print(out["twin"], end="", flush=True)
    print(f"LEGR FREEZE DONE manifest_sha256={out['manifest_sha256']}", flush=True)
    return 0


def _freeze_args_problem(a: argparse.Namespace) -> str | None:
    """Why the freeze's arguments do not combine (None = they do); checked before any read. An argument GIVEN counts
    as given even when its value is empty (``is not None``, REVIEW-FRZ-code m1): a runline whose variables are unset
    (``--source-db ""``) refuses here instead of falling through to the plain freeze on the environment's DSN."""
    from xprompt import legr_draw as LD

    if a.source_db is not None:
        why = LD.kept_copy_problem(a.source_db)
        if why:
            return why
        if a.expect_db != "km":
            return "--source-db (a kept copy) and --expect-db (a lane SQL check) do not combine"
        if a.canon_root is None or a.canon_manifest is None:
            return "--source-db needs --canon-root and --canon-manifest (the keep's canon, checked by hash)"
        for flag, value in (
            ("--canon-root", a.canon_root),
            ("--canon-manifest", a.canon_manifest),
            ("--identity-record", a.identity_record),
        ):
            if value is not None and not value.strip():
                return f"{flag} is empty"
        if not a.check and a.identity_record is None:
            # REVIEW-FRZ-code m2: a kept-copy FREEZE holds its identity door (S0-8: "its own READ ONLY and identity
            # doors"); only the check may read a copy without its record
            return "a kept-copy freeze needs --identity-record (the clone's K0-CLONE-IDENTITY file)"
    elif a.canon_root is not None or a.canon_manifest is not None or a.identity_record is not None:
        return "--canon-root / --canon-manifest / --identity-record are kept-copy arguments: name --source-db"
    if a.check:
        if a.source_db is None:
            return "--check reads a kept copy: name --source-db"
        # REVIEW-FRZ-code m4: a check writes nothing and draws nothing, so the freeze's own arguments mean nothing
        # to it: refused rather than silently ignored (a user may believe the check wrote or honoured them)
        given = [
            flag
            for flag, value in (
                ("--out", a.out),
                ("--closed-list", a.closed_list),
                ("--s0-manifest", a.s0_manifest),
            )
            if value is not None
        ]
        if given:
            return f"{' / '.join(given)}: a freeze's argument(s), not used by --check (it writes nothing)"
        if a.d1_min is not None and a.d1_min < 1:
            return "--d1-min is a whole number >= 1 (stratum F's in-band count is read against it)"
    else:
        if a.reader_probe or a.d1_min is not None or a.flagged_chunks is not None:
            return "--reader-probe / --flagged-chunks / --d1-min belong to --check"
        if not a.out:
            return "--out is REQUIRED for a freeze (a new, empty directory)"
    return None


def _band(text: str) -> tuple[int, int]:
    from xprompt import legr_draw as LD

    lo, sep, hi = str(text).partition(":")
    if not sep or not lo.strip().isdigit() or not hi.strip().isdigit():
        raise LD.DrawRefused("--flagged-chunks is LO:HI (two whole numbers)")
    return int(lo), int(hi)


def cmd_verify(a: argparse.Namespace) -> int:
    from xprompt import legr_dataset as LS

    try:
        legr = LS.load(Path(a.manifest), rules_path=Path(a.rules) if a.rules else None)
    except LS.LegRRefused as exc:
        print(f"LEGR VERIFY REFUSED {exc}", flush=True)
        return 2
    print(
        f"LEGR VERIFY OK manifest_sha256={legr.manifest_sha256} documents={len(legr.documents)} "
        f"draw_block_sha256={legr.manifest['draw_block_sha256']}",
        flush=True,
    )
    if not a.audit:
        return 0
    rep = LS.audit(legr)
    for row in rep["rows"]:
        print("LEGR AUDIT " + json.dumps(row, sort_keys=True), flush=True)
    for p in rep["problems"]:
        print(f"LEGR AUDIT PROBLEM {p}", flush=True)
    print(
        f"LEGR {rep['verdict']} documents={rep['documents']} "
        f"chunks_without_stored_payload={rep['chunks_without_stored_payload']}",
        flush=True,
    )
    return 0 if not rep["problems"] else 2


def cmd_plan(a: argparse.Namespace) -> int:
    from xprompt import legr_run as LR

    return LR.cmd_plan(a)


def cmd_run(a: argparse.Namespace) -> int:
    from xprompt import legr_run as LR

    return LR.cmd_run(a)


def cmd_canary_check(a: argparse.Namespace) -> int:
    from xprompt import legr_run as LR

    return LR.cmd_canary_check(a)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="xprompt.legr", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--rules", required=True)
    f.add_argument("--out", default=None, help="REQUIRED for a freeze; not used by --check")
    f.add_argument(
        "--closed-list",
        default=None,
        help="a file of doc ids, or the literal none:<D-row> (REQUIRED)",
    )
    f.add_argument(
        "--s0-manifest",
        default=None,
        help=f"a freeze's S0 manifest (default {DEFAULT_S0_MANIFEST}); not used by --check",
    )
    f.add_argument("--deployed-toml", default=None)
    f.add_argument(
        "--expect-db",
        default="km",
        help="km; another database = a read-only SQL check, never a freeze",
    )
    f.add_argument(
        "--source-db",
        default=None,
        help="S0-8 (R-147-107 (d)): freeze from this KEPT COPY (a km_clone_* database; the live km refuses)",
    )
    f.add_argument("--canon-root", default=None, help="the keep's canon root (holds canon/)")
    f.add_argument(
        "--canon-manifest",
        default=None,
        help="the keep's sha256sum listing, paths relative to --canon-root",
    )
    f.add_argument(
        "--identity-record",
        default=None,
        help="the kept clone's K0-CLONE-IDENTITY file (REQUIRED for a kept-copy freeze): its row counts and "
        "COMMENT must still hold",
    )
    f.add_argument(
        "--check",
        action="store_true",
        help="the firming checks on the kept copy (D-2059): nothing written, no seed drawn",
    )
    f.add_argument(
        "--reader-probe",
        action="store_true",
        help="--check: production's reader on every candidate",
    )
    f.add_argument(
        "--flagged-chunks",
        default=None,
        help=f"--check: stratum F's eligible-chunk band LO:HI (default {DEFAULT_FLAGGED_CHUNKS})",
    )
    f.add_argument(
        "--d1-min", type=int, default=None, help="--check: stratum F's in-band count against it"
    )
    f.set_defaults(fn=cmd_freeze)
    v = sub.add_parser("verify")
    v.add_argument("--manifest", required=True)
    v.add_argument("--audit", action="store_true")
    v.add_argument("--rules", default=None)
    v.set_defaults(fn=cmd_verify)
    p = sub.add_parser("plan")
    p.add_argument("--manifest", required=True)
    p.add_argument("--rules", required=True)
    p.add_argument("--spent", type=int, default=0)
    p.add_argument(
        "--leg-r-only",
        action="store_true",
        help="PREREG r4: a sitting that runs Leg R alone (Leg S stands; its calls are in --spent): projected = spent + "
        "Leg R's worst at the frozen manifest + l5_calls_max (rules call_ceiling.legr_only_sitting)",
    )
    p.add_argument("--deployed-toml", default=None)
    p.add_argument("--arrangement", default=None)
    p.set_defaults(fn=cmd_plan)
    r = sub.add_parser("run")
    r.add_argument("--manifest", required=True)
    r.add_argument("--arm-file", required=True)
    r.add_argument("--rules", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--canary-only", action="store_true")
    r.add_argument(
        "--spent",
        type=int,
        default=None,
        help="gateway-ledger rows this test already made at this serve (xb2_launch.sh spent): REQUIRED live; "
        "the runtime call door counts from it",
    )
    r.add_argument("--limit-docs", type=int, default=None)
    r.add_argument(
        "--dry-run",
        default=None,
        choices=["clean", "faults", "late", "late-rel", "kinds", "runaway"],
    )
    r.add_argument("--deployed-toml", default=None)
    r.add_argument("--arrangement", default=None)
    r.add_argument(
        "--prereg-tag",
        default=None,
        help="the PREREG tag (with --prereg-path): its bytes' sha256 is stamped",
    )
    r.add_argument("--prereg-path", default=None)
    r.add_argument(
        "--runs",
        default=None,
        help="a comma list of T1, X, T2 (default all three); R-146-46 candidate runs: X (one run a document)",
    )
    r.add_argument(
        "--reference-identity",
        action="append",
        default=None,
        help="a run.json / leg.json of the T / X runs (repeatable; REQUIRED live with a --runs subset): the start "
        "identity must equal its identity_start, else every field is printed and the leg refuses before any call",
    )
    r.add_argument(
        "--ceiling-waived-by",
        default=None,
        help="a ruling id (R-146-46: no spend cap on local models): the call door counts and prints, refuses none",
    )
    r.add_argument(
        "--canary-print-only",
        action="append",
        choices=["RS5"],
        default=None,
        help="DESIGN-XC3 1.5 / CD-3: a canary trip of ONLY these rules is printed and the main block runs; any "
        "other rule stops as before",
    )
    r.set_defaults(fn=cmd_run)
    c = sub.add_parser("canary-check")
    c.add_argument("--run-dir", required=True)
    c.add_argument("--rules", required=True)
    c.set_defaults(fn=cmd_canary_check)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    fn: Any = a.fn
    return int(fn(a))


if __name__ == "__main__":
    sys.exit(main())
