"""Command line of the d3 trial harnesses.

    python eval/tools/d3trials/cli.py count    --trial T1 --manifest M --pack-root R --manifest-sha256 H
    python eval/tools/d3trials/cli.py go-draft --trial T1 --size dev=239 --size heldout=450
    python eval/tools/d3trials/cli.py run      --trial T1 --split dev --manifest M --pack-root R \
                                                --manifest-sha256 H --run-root RUN [--shard 0/1] [--width K] [--fit F --fit-sha256 H]
                                                [--top-up]
    python eval/tools/d3trials/cli.py assemble --trial T1 --split dev --manifest M --pack-root R \
                                                --manifest-sha256 H --run-root RUN
    python eval/tools/d3trials/cli.py fit      --trial T1 --record RUN/local-only/record-T1-dev.json --out FIT
    python eval/tools/d3trials/cli.py score    --trial T1 --record REC [--fit FIT --fit-sha256 H] --deviations D \
                                                --deviations-sha256 H --out LINES
    python eval/tools/d3trials/cli.py t3-recorded-dev --items I --items-sha256 H --answers A --answers-sha256 H \
                                                --out RUN/local-only/record-T3-dev.json
    python eval/tools/d3trials/cli.py t3-pack  --draw frozen=DIR --draw topup=DIR --labels L --draw-manifest M \
                                                --topup-manifest M --seen-items S --out-root R [--name-field F] \
                                                [--reader-agreement X --reader-agreement-source TEXT]

T3 (the merge reject pre-filter, record only). ``t3-recorded-dev`` builds the card's DEV record from the session-141
recorded answers (no call); ``fit`` then fits it as for T1 / T2. ``t3-pack`` builds the held-out pack from the OI-193
frozen gold: it READS LABELS and is run BEFORE the PREREG tag (D-489 D2: a deterministic join that scores nothing and
prints counts only; the tagged PREREG names its manifest sha256). ``run --trial T3 --split heldout``
also needs ``--prereg-tag`` and ``--prereg-path``: the tagged PREREG must name the pack manifest's and the fit's
sha256, or the leg is REFUSED (exit 4) before any call (GOLD-SPECS.md section 5). ``run --trial T0 --split heldout``
needs them too and the tagged PREREG must name the pack manifest's sha256 (T0 fits nothing; card T0 Rev 4).

``run`` is the only subcommand that calls the plane. It needs the binding module ``d3trials.bind``, which is a
handoff patch of lane d3-harness until deploy train T2 (the shared client's decide()) is on main; without it,
``run`` refuses with exit status 2. Every other subcommand is offline.

Exit statuses of ``run``, so a runline can match them: 0 the leg closed; 2 no binding module on this tree, no call;
3 VOID (the serve was not the pinned one or moved: the run stops); 4 REFUSED before any call (no usable fit, another
plan in the run root, a bad shard or width); 5 INTERRUPTED (the plane went down, an interrupt, a job teardown: the
leg is logged; resume once the cause is gone).

``score`` writes the sha256 of the record, the fit, the deviation pool and the rule as its first four lines; the
record file must be the canonical bytes ``assemble`` writes, so the printed record hash is the file's.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from d3trials import driver, gocount, record, score, t3  # noqa: E402
from d3trials.pack import load_pack  # noqa: E402
from d3trials.registry import get_spec  # noqa: E402


def _pack(a: argparse.Namespace) -> Any:
    return load_pack(get_spec(a.trial), Path(a.manifest), Path(a.pack_root), a.manifest_sha256)


EXIT_NO_BINDING = 2
EXIT_VOID = 3
EXIT_REFUSED = 4
EXIT_INTERRUPTED = 5
#: the trials whose held-out leg needs a PREREG tag naming its pack (T3: GOLD-SPECS section 5; T0: card Rev 4, review
#: REVIEW-t0-prereg-fable D-4 — a second ``run`` on a fresh run root would otherwise be a silent second read)
TAG_GUARDED = ("T0", "T3")


def import_bind() -> Any:
    """The binding module (handoff patch 01): imported here so a test can stand in for it."""
    return importlib.import_module("d3trials.bind")


def read_fit(a: Any) -> dict[str, Any] | None:
    """The DEV fit file, read only with its sha256 pin (the thresholds are frozen before any held-out answer)."""
    if not a.fit:
        return None
    if not a.fit_sha256:
        raise ValueError("--fit needs --fit-sha256: the fit file is read only against its pin")
    data = Path(a.fit).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if got != a.fit_sha256:
        raise ValueError(f"fit file {a.fit} has sha256 {got}, not the pinned {a.fit_sha256}")
    return json.loads(data.decode("utf-8"))


def _shard(text: str) -> tuple[int, int]:
    i, _, n = text.partition("/")
    return int(i), int(n)


def _pack_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--manifest", required=True)
    p.add_argument("--pack-root", required=True)
    p.add_argument("--manifest-sha256", required=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="d3trials")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("count")
    p.add_argument("--trial", required=True)
    _pack_args(p)
    p = sub.add_parser("go-draft")
    p.add_argument("--trial", required=True)
    p.add_argument("--size", action="append", default=[], help="split=n")
    p = sub.add_parser("run")
    p.add_argument("--trial", required=True)
    p.add_argument("--split", required=True)
    _pack_args(p)
    p.add_argument("--run-root", required=True)
    p.add_argument("--shard", default="0/1")
    p.add_argument("--width", type=int, default=None)
    p.add_argument("--fit", default=None)
    p.add_argument("--fit-sha256", default=None)
    p.add_argument(
        "--top-up",
        action="store_true",
        help="the card's one pre-registered top-up of held-out items in the run root of the first read",
    )
    p.add_argument("--prereg-tag", default=None, help="T0 / T3 held-out only: the PREREG tag")
    p.add_argument(
        "--prereg-path", default=None, help="T0 / T3 held-out only: the PREREG file in that tag"
    )
    p = sub.add_parser("assemble")
    p.add_argument("--trial", required=True)
    p.add_argument("--split", required=True)
    _pack_args(p)
    p.add_argument("--run-root", required=True)
    p = sub.add_parser("fit")
    p.add_argument("--trial", required=True)
    p.add_argument("--record", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("score")
    p.add_argument("--trial", required=True)
    p.add_argument("--record", required=True)
    p.add_argument("--fit", default=None)
    p.add_argument("--fit-sha256", default=None)
    p.add_argument(
        "--compare-fit", default=None, help="T3: a recorded-DEV fit read beside, report-only"
    )
    p.add_argument("--compare-fit-sha256", default=None)
    p.add_argument("--deviations", required=True)
    p.add_argument("--deviations-sha256", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("t3-recorded-dev")
    p.add_argument("--trial", default="T3", choices=["T3"])
    p.add_argument("--items", required=True)
    p.add_argument("--items-sha256", required=True)
    p.add_argument("--answers", required=True)
    p.add_argument("--answers-sha256", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("t3-pack")
    p.add_argument("--trial", default="T3", choices=["T3"])
    p.add_argument(
        "--draw", action="append", required=True, help="name=lane dir (frozen=..., topup=...)"
    )
    p.add_argument("--labels", required=True)
    p.add_argument("--draw-manifest", required=True)
    p.add_argument("--topup-manifest", required=True)
    p.add_argument("--seen-items", required=True)
    p.add_argument("--out-root", required=True)
    p.add_argument("--name-field", default="canonical_name", choices=["canonical_name", "surface"])
    p.add_argument("--reader-agreement", type=float, default=None)
    p.add_argument("--reader-agreement-source", default=None)
    p.add_argument(
        "--dev-items",
        default=None,
        help="the session-141 resolution items: adds the CALLED DEV split (card Rev 3)",
    )
    a = ap.parse_args(argv)
    spec = get_spec(a.trial)

    if a.cmd == "t3-recorded-dev":
        rec = t3.recorded_dev_record(
            Path(a.items), a.items_sha256, Path(a.answers), a.answers_sha256
        )
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(record.record_bytes(rec))
        print(
            f"T3 recorded dev | rows={len(rec['rows'])} sets={rec['recorded_inputs']['sets']} "
            f"errors={rec['errors']} dev_sha256={rec['pack']['dev_sha256']}"
        )
        return 0
    if a.cmd == "t3-pack":
        draws = [(n, Path(d)) for n, _, d in (x.partition("=") for x in a.draw)]
        man = t3.build_heldout_pack(
            draws,
            Path(a.labels),
            Path(a.draw_manifest),
            Path(a.topup_manifest),
            Path(a.seen_items),
            Path(a.out_root),
            name_field=a.name_field,
            reader_agreement=a.reader_agreement,
            reader_agreement_source=a.reader_agreement_source,
            dev_items_path=Path(a.dev_items) if a.dev_items else None,
        )
        mbytes = (Path(a.out_root) / "manifest.json").read_bytes()
        print(
            f"T3 pack | splits={man['splits']} dropped={man['dropped']} "
            f"manifest_sha256={hashlib.sha256(mbytes).hexdigest()}"
        )
        return 0

    if a.cmd == "count":
        print(json.dumps(gocount.pack_counts(spec, _pack(a)), indent=1, sort_keys=True))
        return 0
    if a.cmd == "go-draft":
        sizes = {k: int(v) for k, _, v in (s.partition("=") for s in a.size)}
        sys.stdout.write(gocount.go_draft(spec, sizes))
        return 0
    if a.cmd == "run":
        try:
            bind = import_bind()
        except ModuleNotFoundError as exc:
            if exc.name != "d3trials.bind":
                raise  # a dependency of the binding is missing: not the same thing as no binding
            print(
                "REFUSE: d3trials.bind is not on this tree (handoff patch 01 of lane d3-harness; it lands with "
                "deploy train T2). No call was made.",
                file=sys.stderr,
            )
            return EXIT_NO_BINDING
        fit = read_fit(a)
        pack = _pack(a)
        if spec.trial in TAG_GUARDED and a.split == spec.scored_split:
            try:
                t3.check_prereg_tag(
                    Path(__file__).resolve().parents[3],
                    a.prereg_tag,
                    a.prereg_path,
                    pack.manifest_sha256,
                    score.fit_sha256(fit) if fit is not None else None,
                    trial=spec.trial,
                    needs_fit=spec.needs_fit,
                )
            except t3.TagRefused as exc:
                print(f"REFUSED: {exc}. No call was made.", file=sys.stderr)
                return EXIT_REFUSED
        try:
            leg = driver.run_leg(
                spec,
                pack,
                a.split,
                bind.real_plane(purpose=f"d3-trial-{spec.trial.lower()}"),
                Path(a.run_root),
                shard=_shard(a.shard),
                requested_width=a.width,
                fit_record=fit,
                top_up=a.top_up,
            )
        except driver.LegVoid as exc:
            print(f"VOID: {exc}. The leg is logged; the run stops.", file=sys.stderr)
            return EXIT_VOID
        except driver.LegRefused as exc:
            print(f"REFUSED: {exc}. No call was made.", file=sys.stderr)
            return EXIT_REFUSED
        except (driver.PlaneDown, KeyboardInterrupt) as exc:
            print(
                f"INTERRUPTED: {type(exc).__name__}: {exc}. The leg is logged; resume once the cause is gone.",
                file=sys.stderr,
            )
            return EXIT_INTERRUPTED
        print(json.dumps(leg, sort_keys=True))
        return 0
    if a.cmd == "assemble":
        rec = record.assemble(spec, _pack(a), a.split, Path(a.run_root))
        print(record.write_record(rec, Path(a.run_root)))
        return 0
    if a.cmd == "fit":
        rec = json.loads(Path(a.record).read_text(encoding="utf-8"))
        fit = score.fit_dev(spec, rec)
        Path(a.out).write_bytes(score.fit_bytes(fit))
        print(
            f"{spec.trial} dev fit | usable={fit['usable']} stopped={fit['stopped_verdict']} "
            f"thr={fit['thr']} sha256={score.fit_sha256(fit)}"
        )
        return 0
    if a.cmd == "score":
        raw = Path(a.record).read_bytes()
        rec = json.loads(raw.decode("utf-8"))
        if record.record_bytes(rec) != raw:
            raise ValueError(
                f"record {a.record} is not the canonical bytes assemble writes: its printed hash would not be the file's"
            )
        fit = read_fit(a)
        devs = score.load_deviations(Path(a.deviations), a.deviations_sha256)
        cmp = None
        if a.compare_fit:
            cdata = Path(a.compare_fit).read_bytes()
            if hashlib.sha256(cdata).hexdigest() != a.compare_fit_sha256:
                raise ValueError(f"compare fit {a.compare_fit} is not its pinned sha256")
            cmp = json.loads(cdata.decode("utf-8"))
        got = score.read_heldout(
            spec, rec, fit, devs, deviations_sha256=a.deviations_sha256, compare_fit=cmp
        )
        Path(a.out).write_text("\n".join(got.all_lines) + "\n", encoding="utf-8")
        print(got.lines[0])
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
