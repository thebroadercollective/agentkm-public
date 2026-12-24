"""The excerpt tool's command line (session 142, plan step M0.8).

    python eval/tools/excerpt_tool.py cut --parent <file> [--parent <file> ...] --out-dir <dir>
        [--apply] [--seed S] [--cap-pe N] [--format pdf|html|htm|txt|md]
        [--pages A-B | --byte-range A:B]                       (one parent only)
        [--parent-rows <manifest or rows json>] [--row-defaults <json>]
        [--bucket B --provenance P [--stage S] [--staging-dir <dir>]]
        [--toml km.toml] [--scratch-dir <dir>] [--pdf-method auto|select|insert_pdf]
        [--min-fill 0..1]
    python eval/tools/excerpt_tool.py verify --record <json> --parent <file> --excerpt <file>
        [--toml km.toml] [--scratch-dir <dir>]

`cut` is a DRY RUN unless `--apply` is given: it computes every excerpt (in a scratch directory
that is removed) and prints what it would write, and writes nothing under `--out-dir`. A dry run
also runs the checks `--apply` makes on the FILES it plans (a planned file that git tracks, one
that exists already, a planned file that is itself a symlink): where `--apply` would be refused
for one of those, the dry run still exits 0, says so on stderr and carries the reason in the
summary key `apply_would_be_refused` (null when nothing stands in the way). A DIRECTORY below
`--out-dir` that is a symlink leading outside it (local-only, local-only/excerpts, records) is
stricter: the dry run itself is refused with exit 2 and prints no summary, as `--apply` is.
`--out-dir` may be inside a git work tree (a run root under eval/reports/ with its local-only/
ignored): only a PLANNED output file that git tracks is refused.

The size of a txt / md / html excerpt is counted under the parent row's source type and language
(`--parent-rows`; `--row-defaults` fills what the row lacks, or stands in when there is no row;
otherwise "other" / "en"); the record states both.

With `--apply` it writes, under `--out-dir` only:
    local-only/excerpts/<name>     the excerpt files (document text: the directory must be one git
                                   ignores when --out-dir is inside a work tree)
    records/<name>.json            one record per excerpt (ids, hashes, ranges; no document text)
    fragment.json                  when --bucket is given: the rows for build_run_manifest's stage
    run.json                       the printed summary
It never writes the manifest, never writes under /srv/km, never overwrites a file and never
changes directory; every path is resolved before any work starts, and a symlink below `--out-dir`
that leads outside it is a refusal (checked before the run and again at each write).

`verify` re-derives an excerpt from its record and its parent (`excerpt.verify`): for a txt / md /
html record that includes MEASURING THE EXCERPT AGAIN under `--toml`.

Exit: 0 every parent cut; 2 a usage or safety refusal (nothing written); 3 at least one parent
refused (the others are written)."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from . import fragment, htmlcut, pdfcut, sizing, textcut
from .meter import ProjectMeter, project_meter
from .model import (
    CAP_PE,
    FORMATS,
    HTML_FORMATS,
    PDF_FORMATS,
    TEXT_FORMATS,
    TOOL,
    TOOL_VERSION,
    Excerpt,
    ExcerptRefused,
)
from .verify import verify_record

REPO_ROOT = Path(__file__).resolve().parents[3]
LIVE_MANIFEST = REPO_ROOT / "eval" / "real" / "corpus" / "manifest.json"
FORBIDDEN_ROOT = Path("/srv/km")


class Usage(Exception):
    """A usage or safety refusal: nothing is written."""


def _resolve(p: str) -> Path:
    return Path(p).expanduser().resolve()


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _git_top(path: Path) -> Path | None:
    probe = path
    while not probe.exists():
        probe = probe.parent
    r = subprocess.run(
        ["git", "-C", str(probe), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    top = r.stdout.strip()
    return Path(top).resolve() if r.returncode == 0 and top else None


def _git_ignored(top: Path, path: Path) -> bool:
    r = subprocess.run(
        ["git", "-C", str(top), "check-ignore", "-q", "--no-index", str(path)],
        capture_output=True,
        check=False,
    )
    return r.returncode == 0


def _git_tracked(top: Path, paths: list[Path]) -> list[str]:
    """Which of `paths` git tracks. No path asks nothing: `git ls-files --` with no path lists the
    WHOLE repository (review round 1, finding 1: every run inside a work tree was refused)."""
    if not paths:
        return []
    r = subprocess.run(
        ["git", "-C", str(top), "ls-files", "--", *[str(p) for p in paths]],
        capture_output=True,
        text=True,
        check=False,
    )
    return [ln for ln in r.stdout.splitlines() if ln.strip()]


def _load_rows(paths: list[Path]) -> dict[str, dict[str, Any]]:
    """Parent rows by sha256, from a manifest (`files`), a fragment (`rows`), a list or one row."""
    out: dict[str, dict[str, Any]] = {}
    for p in paths:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Usage(f"--parent-rows {p}: {exc}") from None
        if isinstance(data, dict) and isinstance(data.get("files"), list):
            rows = data["files"]
        elif isinstance(data, dict) and isinstance(data.get("rows"), list):
            rows = data["rows"]
        elif isinstance(data, list):
            rows = data
        else:
            rows = [data]
        for r in rows:
            if isinstance(r, dict) and isinstance(r.get("sha256"), str):
                out[r["sha256"]] = r
    return out


def _load_defaults(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Usage(f"--row-defaults {path}: {exc}") from None
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        raise Usage('--row-defaults must be {"*": {...}} and / or {"<parent sha256>": {...}}')
    extra = sorted({k for v in data.values() for k in v} - set(fragment.INHERITED))
    if extra:
        raise Usage(
            f"--row-defaults {path}: {extra} are not keys an excerpt row inherits "
            f"(allowed: {list(fragment.INHERITED)})"
        )
    return data


def _parse_pair(text: str | None, sep: str, what: str) -> tuple[int, int] | None:
    if text is None:
        return None
    a, s, b = text.partition(sep)
    try:
        if not s:
            raise ValueError
        return int(a), int(b)
    except ValueError:
        raise Usage(f"{what} must be two whole numbers joined by {sep!r}, got {text!r}") from None


_SAME_FORMAT = {"htm": "html"}


def _format_of(path: Path, forced: str | None) -> str:
    suffix = path.suffix.lstrip(".").lower()
    fmt = (forced or suffix).lower()
    if fmt not in FORMATS:
        raise ExcerptRefused(
            "bad-format", f"format {fmt!r} is not one of {FORMATS} (give --format to override)"
        )
    # --format names the format of a parent whose suffix states none (an .eml cut as txt); it
    # cannot name ANOTHER format than the suffix states: `verify` holds a record's format to
    # its parent's file name, and the tool writes no record its own verify refuses (finding S6)
    if suffix in FORMATS and _SAME_FORMAT.get(suffix, suffix) != _SAME_FORMAT.get(fmt, fmt):
        raise ExcerptRefused(
            "bad-format",
            f"--format {fmt} for a parent whose file name states {suffix}: a record's format is "
            "held to its parent's file name",
        )
    return fmt


def _forbidden(path: Path) -> bool:
    return _within(path, FORBIDDEN_ROOT) or _within(path, FORBIDDEN_ROOT.resolve())


def _contained(directory: Path, out_dir: Path) -> None:
    """`directory` (existing or not) must RESOLVE to a place inside the resolved `out_dir` and
    outside /srv/km: a symlink below the out-dir must not take a write elsewhere."""
    real = directory.resolve()
    if not _within(real, out_dir) or _forbidden(real):
        raise Usage(
            f"{directory} resolves to {real}, outside --out-dir {out_dir} (a symlink below the "
            "out-dir): this tool writes only under --out-dir"
        )


def _safety(out_dir: Path, rows_paths: list[Path], planned: list[Path]) -> None:
    if _forbidden(out_dir):
        raise Usage(f"--out-dir {out_dir} is under {FORBIDDEN_ROOT}: this tool never writes there")
    for d in {
        out_dir / "local-only" / "excerpts",
        out_dir / "records",
        *(p.parent for p in planned),
    }:
        _contained(d, out_dir)
    for m in [*rows_paths, LIVE_MANIFEST, LIVE_MANIFEST.resolve()]:
        if _within(m, out_dir):
            raise Usage(
                f"--out-dir {out_dir} holds the manifest / rows file {m}: this tool never writes "
                "beside a manifest"
            )
    top = _git_top(out_dir)
    if top is not None:
        excerpts = out_dir / "local-only" / "excerpts" / "probe"
        if not _git_ignored(top, excerpts):
            raise Usage(
                f"--out-dir {out_dir} is inside the work tree {top} and its local-only/ directory "
                "is not ignored by git: excerpt files hold document text and must not be "
                "committable (use a directory under eval/reports/**/local-only's parent, or "
                "outside any work tree)"
            )
        tracked = _git_tracked(top, planned)
        if tracked:
            raise Usage(f"refusing to write a tracked file: {tracked}")
    existing = [str(p) for p in planned if p.exists() or p.is_symlink()]
    if existing:
        raise Usage(f"refusing to overwrite: {existing}")


def _cut_one(
    parent: Path,
    fmt: str,
    *,
    meter: ProjectMeter | None,
    scratch: Path,
    args: argparse.Namespace,
    pages: tuple[int, int] | None,
    byte_range: tuple[int, int] | None,
) -> Excerpt:
    if fmt in PDF_FORMATS:
        if byte_range is not None:
            raise ExcerptRefused("bad-range", "a PDF is cut by --pages, not --byte-range")
        return pdfcut.excerpt_pdf(
            parent,
            scratch=scratch,
            seed=args.seed,
            cap_pe=args.cap_pe,
            pages=pages,
            method=args.pdf_method,
        )
    if pages is not None:
        raise ExcerptRefused("bad-range", f"a {fmt} file has no pages: use --byte-range")
    try:
        data = parent.read_bytes()
    except OSError as exc:
        raise ExcerptRefused("unreadable-parent", f"cannot read the parent: {exc}") from None
    if meter is None:
        raise ExcerptRefused("bad-format", f"no meter was built for format {fmt!r}")
    if fmt in HTML_FORMATS:
        return htmlcut.excerpt_html(
            data,
            parent_path=str(parent),
            meter=meter,
            seed=args.seed,
            cap_pe=args.cap_pe,
            byte_range=byte_range,
            min_fill=args.min_fill,
            fmt=fmt,
        )
    assert fmt in TEXT_FORMATS
    return textcut.excerpt_text(
        data,
        fmt,
        parent_path=str(parent),
        meter=meter,
        seed=args.seed,
        cap_pe=args.cap_pe,
        byte_range=byte_range,
        min_fill=args.min_fill,
    )


def _cmd_cut(args: argparse.Namespace) -> int:
    # every path is resolved here, before any work; the tool never changes directory
    parents = [_resolve(p) for p in args.parent]
    out_dir = _resolve(args.out_dir)
    rows_paths = [_resolve(p) for p in args.parent_rows or []]
    defaults_path = _resolve(args.row_defaults) if args.row_defaults else None
    toml_path = _resolve(args.toml) if args.toml else REPO_ROOT / "km.toml"
    staging = _resolve(args.staging_dir) if args.staging_dir else None
    scratch_root = _resolve(args.scratch_dir) if args.scratch_dir else None
    pages = _parse_pair(args.pages, "-", "--pages")
    byte_range = _parse_pair(args.byte_range, ":", "--byte-range")
    if (pages or byte_range) and len(parents) != 1:
        raise Usage("--pages / --byte-range name one range: give exactly one --parent")
    if pages and byte_range:
        raise Usage("give --pages or --byte-range, not both")
    if args.bucket and not args.provenance:
        raise Usage("--bucket needs --provenance")
    if len(set(parents)) != len(parents):
        raise Usage("the same parent is named twice: one excerpt per parent (R-142-31)")
    try:
        sizing.check_min_fill(args.min_fill)
    except ExcerptRefused as exc:
        raise Usage(f"--min-fill: {exc.detail}") from None
    excerpts_dir = out_dir / "local-only" / "excerpts"
    _safety(out_dir, rows_paths, [])
    if scratch_root is not None and _forbidden(scratch_root):
        raise Usage(f"--scratch-dir {scratch_root} is under {FORBIDDEN_ROOT}")
    rows = _load_rows(rows_paths)
    defaults = _load_defaults(defaults_path)
    try:
        cfg = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise Usage(f"--toml {toml_path}: {exc}") from None
    if args.bucket and not fragment.known_bucket(args.bucket):
        print(
            f"WARNING: bucket {args.bucket!r} is not in build_run_manifest.STAGING_BUCKETS: "
            "load_fragment refuses this fragment until the manifest tool names the bucket",
            file=sys.stderr,
        )

    # a scratch root this run has to create is removed again when the run leaves it empty
    made_root = scratch_root is not None and not scratch_root.exists()
    if scratch_root is not None:
        scratch_root.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="excerpt-", dir=scratch_root))
    results: list[dict[str, Any]] = []
    made: list[tuple[Excerpt, dict[str, Any] | None]] = []
    seen_sha: dict[str, Path] = {}
    try:
        base_meter: ProjectMeter | None = None
        for parent in parents:
            entry: dict[str, Any] = {"parent_path": str(parent)}
            results.append(entry)
            try:
                if not parent.is_file():
                    raise ExcerptRefused("unreadable-parent", "the parent is not a file")
                fmt = _format_of(parent, args.format)
                sha = hashlib.sha256(parent.read_bytes()).hexdigest()
                entry.update(parent_sha256=sha, format=fmt)
                if sha in seen_sha:
                    raise ExcerptRefused(
                        "duplicate-parent",
                        f"the same bytes as {seen_sha[sha]}: one excerpt per parent (R-142-31)",
                    )
                seen_sha[sha] = parent
                parent_row = rows.get(sha)
                row_defaults = {**defaults.get("*", {}), **defaults.get(sha, {})}
                if base_meter is None and fmt not in PDF_FORMATS:
                    base_meter = ProjectMeter(cfg, scratch=scratch)
                meter = base_meter
                if meter is not None:
                    # the count runs under what the excerpt's ROW will say: the parent row's
                    # source type and language, the defaults filling what it lacks
                    known = fragment.inherited(parent_row, row_defaults)
                    st, lang = known.get("source_type"), known.get("language")
                    meter = meter.with_document(
                        source_type=st if isinstance(st, str) and st else None,
                        language=lang if isinstance(lang, str) and lang else None,
                    )
                ex = _cut_one(
                    parent,
                    fmt,
                    meter=meter,
                    scratch=scratch,
                    args=args,
                    pages=pages,
                    byte_range=byte_range,
                )
                rec = ex.record
                file_path = (staging or excerpts_dir) / rec.excerpt_filename
                row = None
                if args.bucket:
                    row = fragment.build_row(
                        rec,
                        parent_row,
                        path=file_path,
                        bucket=args.bucket,
                        provenance=args.provenance,
                        stage=args.stage,
                        defaults=row_defaults,
                    )
                made.append((ex, row))
                entry.update(
                    status="ok",
                    excerpt_filename=rec.excerpt_filename,
                    excerpt_sha256=rec.excerpt_sha256,
                    excerpt_bytes=rec.excerpt_bytes,
                    pe=rec.pe,
                    parent_pe=rec.parent_pe,
                    method=rec.method,
                    range=rec.range,
                    boundaries=rec.boundaries,
                    measure_source_type=rec.measure_source_type,
                    measure_language=rec.measure_language,
                    checks=rec.checks,
                    row_path=str(file_path),
                )
            except ExcerptRefused as exc:
                entry.update(status="refused", code=exc.code, detail=exc.detail)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        if made_root and scratch_root is not None:
            try:
                scratch_root.rmdir()  # only when empty: nothing of anyone else's is removed
            except OSError:
                pass

    written: list[str] = []
    summary: dict[str, Any] = {
        "tool": TOOL,
        "tool_version": TOOL_VERSION,
        "mode": "apply" if args.apply else "dry-run",
        "out_dir": str(out_dir),
        "seed": args.seed,
        "cap_pe": args.cap_pe,
        "min_fill": args.min_fill,
        "bucket": args.bucket,
        "parents": results,
        "apply_would_be_refused": None,
        "written": written,
    }
    if made:
        frag_rows = [row for _ex, row in made if row is not None]
        targets: list[tuple[Path, bytes]] = []
        for ex, _row in made:
            name = ex.record.excerpt_filename
            targets.append((excerpts_dir / name, ex.data))
            rec_json = json.dumps(ex.record.to_dict(), indent=1, ensure_ascii=False) + "\n"
            targets.append((out_dir / "records" / f"{name}.json", rec_json.encode("utf-8")))
        if frag_rows:
            frag = fragment.build_fragment(
                frag_rows, bucket=args.bucket, provenance=args.provenance
            )
            targets.append(
                (
                    out_dir / "fragment.json",
                    (json.dumps(frag, indent=1, ensure_ascii=False) + "\n").encode("utf-8"),
                )
            )
        run_path = out_dir / "run.json"
        planned = [p for p, _b in targets] + [run_path]
        if args.apply:
            _safety(out_dir, rows_paths, planned)
            for path, data in targets:
                _contained(path.parent, out_dir)
                path.parent.mkdir(parents=True, exist_ok=True)
                _contained(path.parent, out_dir)  # again, now that the directory exists
                with open(path, "xb") as fh:  # exclusive: never overwrites, never follows a link
                    fh.write(data)
                written.append(str(path))
            _contained(run_path.parent, out_dir)
            written.append(str(run_path))
            with open(run_path, "x", encoding="utf-8") as fh:
                fh.write(json.dumps(summary, indent=1, ensure_ascii=False) + "\n")
        else:
            # the checks --apply makes on its planned files, reported here and never enforced: a
            # dry run plans (exit 0) and says what would stop the run it rehearses (finding N6)
            try:
                _safety(out_dir, rows_paths, planned)
            except Usage as exc:
                summary["apply_would_be_refused"] = str(exc)
                print(f"WARNING: --apply would be refused: {exc}", file=sys.stderr)
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    return 0 if all(r["status"] == "ok" for r in results) else 3


def _cmd_verify(args: argparse.Namespace) -> int:
    record_path, parent, excerpt = (
        _resolve(args.record),
        _resolve(args.parent),
        _resolve(args.excerpt),
    )
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Usage(f"--record {record_path}: {exc}") from None
    if isinstance(record, dict) and isinstance(record.get("excerpt"), dict):
        record = record["excerpt"]  # a fragment row was given
    toml_path = _resolve(args.toml) if args.toml else REPO_ROOT / "km.toml"
    scratch_root = _resolve(args.scratch_dir) if args.scratch_dir else None
    if scratch_root is not None and _forbidden(scratch_root):
        raise Usage(f"--scratch-dir {scratch_root} is under {FORBIDDEN_ROOT}")
    if scratch_root is not None and not scratch_root.is_dir():
        raise Usage(f"--scratch-dir {scratch_root} is not a directory")
    rng = record.get("range") if isinstance(record, dict) else None
    if isinstance(rng, dict) and rng.get("unit") == "bytes":
        # an unpaged excerpt is MEASURED AGAIN: the dry chunker under --toml
        try:
            with project_meter(toml_path, scratch_dir=scratch_root) as meter:
                problems = verify_record(record, parent, excerpt, meter=meter)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise Usage(f"--toml {toml_path}: {exc}") from None
    else:
        problems = verify_record(record, parent, excerpt)
    print(json.dumps({"record": str(record_path), "problems": problems}, indent=1))
    return 0 if not problems else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="excerpt_tool", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    cut = sub.add_parser("cut", help="make excerpts (a dry run unless --apply)")
    cut.add_argument("--parent", action="append", required=True, help="a parent file (repeatable)")
    cut.add_argument("--out-dir", required=True, help="the only directory written to")
    cut.add_argument("--apply", action="store_true", help="write the outputs (default: dry run)")
    cut.add_argument("--seed", default="0", help="the seed of the range rule (default 0)")
    cut.add_argument("--cap-pe", type=int, default=CAP_PE, help=f"the cap in pe (<= {CAP_PE})")
    cut.add_argument("--format", choices=FORMATS, help="override the format read off the suffix")
    cut.add_argument("--pages", help="A-B: an explicit PDF page range (1-based, inclusive)")
    cut.add_argument("--byte-range", help="A:B: an explicit byte range of a txt/md/html parent")
    cut.add_argument(
        "--min-fill",
        type=float,
        default=sizing.MIN_FILL,
        help="the END rule's fill floor, 0 to 1 (recorded)",
    )
    cut.add_argument("--pdf-method", choices=pdfcut.METHODS, default="auto")
    cut.add_argument("--parent-rows", action="append", help="a manifest / rows json (read only)")
    cut.add_argument(
        "--row-defaults",
        help="json of row keys to fill where a parent row lacks them (only keys a row inherits)",
    )
    cut.add_argument("--bucket", help="emit fragment.json with this bucket")
    cut.add_argument("--provenance", help="the fragment's provenance (required with --bucket)")
    cut.add_argument("--stage", help="the rows' stage (default: the loader's)")
    cut.add_argument("--staging-dir", help="the directory the rows' `path` names (default: out)")
    cut.add_argument("--toml", help="km.toml (default: this checkout's)")
    cut.add_argument("--scratch-dir", help="where measurement files go (default: the system tmp)")
    cut.set_defaults(func=_cmd_cut)
    ver = sub.add_parser("verify", help="re-derive an excerpt from its record and its parent")
    ver.add_argument("--record", required=True)
    ver.add_argument("--parent", required=True)
    ver.add_argument("--excerpt", required=True)
    ver.add_argument("--toml", help="km.toml the size is measured under (default: this checkout's)")
    ver.add_argument("--scratch-dir", help="where measurement files go (default: the system tmp)")
    ver.set_defaults(func=_cmd_verify)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except Usage as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
