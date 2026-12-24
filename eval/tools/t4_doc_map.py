"""Build the sha256-keyed ``--doc-map`` for the T4 synthetic corpus (A8 D2).

``t4_score.py`` attributes a driver claim to a gold FILENAME through ``--doc-map``, whose
keys may be a ``doc_id`` OR a ``doc_sha256`` (``t4_score._doc_name``: the doc_id is tried
first, then the sha the driver stamped on the run manifest).

A8's D2 (``docs/plans/evolution-2/a8-figure-recovery-design.md`` §8) re-ingests the 23
``eval/synthetic-t4/corpus/`` documents into the THROWAWAY database ``km_a8``, so every
``doc_id`` in the ``a8`` arm is new (23 are INGESTED; the driver then runs **22** —
``c1-register-en.xlsx`` is ``spreadsheet``, i.e. in ``km.claims.extract.INELIGIBLE_SOURCE_TYPES``,
and the driver refuses it in both arms, which is why the map is built from the corpus rather
than from either arm's run) and the frozen session-59 doc_id map
(``eval/reports/session-59/t4-comparison/doc-map.json``) cannot resolve it. The raw-file
sha256 is the one key both arms share — documents are content-addressed at intake
(``/srv/km/raw/<sha256[0:2]>/<sha256>``) — so ONE sha-keyed map serves the frozen ``v1``
baseline and the fresh ``a8`` arm alike. That equivalence is not assumed: it is pinned in
``tests/unit/eval_tools/test_t4_doc_map.py`` against the frozen session-59 run files (21
documents, the two arms' shared coverage).

Usage::

    python eval/tools/t4_doc_map.py --out eval/reports/session-<N>/a8-d2/doc-map.json
    python eval/tools/t4_doc_map.py --out … --merge eval/reports/session-59/t4-comparison/doc-map.json

``--merge`` folds in an existing map's keys (e.g. the session-59 doc_id keys) so one file
can serve every arm; a key claiming two different filenames is a hard error, never a
silent last-writer-wins.

Read-only: no DB, no model calls, no writes outside ``--out``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CORPUS_DIR = REPO_ROOT / "eval/synthetic-t4/corpus"
GENERATOR_MANIFEST = REPO_ROOT / "eval/synthetic-t4/generator-manifest.json"


class DocMapError(RuntimeError):
    """The corpus and its pin disagree, or two sources claim one key for two documents."""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _manifest_shas(manifest_path: Path) -> dict[str, str]:
    """``{filename: sha256}`` from the generator manifest's byte pin."""
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    return {Path(f["path"]).name: str(f["sha256"]) for f in payload["files"]}


def build_sha_doc_map(
    corpus_dir: Path | str = CORPUS_DIR,
    manifest_path: Path | str = GENERATOR_MANIFEST,
    *,
    verify: bool = True,
) -> dict[str, str]:
    """``{sha256: filename}`` for every file in ``corpus_dir``.

    The shas are RE-HASHED from the files on disk, never copied out of the manifest: the map
    must describe the bytes D2 actually ingests. ``verify`` then compares them against the
    generator manifest's byte pin, so a corpus that has drifted from the gold it is scored
    against fails HERE rather than as an unexplained recall change.
    """
    corpus = Path(corpus_dir)
    files = sorted(p for p in corpus.iterdir() if p.is_file())
    if not files:
        raise DocMapError(f"no corpus files under {corpus}")

    out: dict[str, str] = {}
    for path in files:
        sha = sha256_of(path)
        if sha in out and out[sha] != path.name:
            raise DocMapError(
                f"two corpus files share sha256 {sha}: {out[sha]} and {path.name} — a "
                "sha-keyed doc map cannot tell them apart"
            )
        out[sha] = path.name

    if verify:
        pinned = _manifest_shas(Path(manifest_path))
        problems = []
        for sha, name in out.items():
            if name not in pinned:
                problems.append(f"{name}: not pinned in {Path(manifest_path).name}")
            elif pinned[name] != sha:
                problems.append(f"{name}: on disk {sha}, pinned {pinned[name]}")
        for name in sorted(set(pinned) - set(out.values())):
            problems.append(f"{name}: pinned but absent from {corpus}")
        if problems:
            raise DocMapError(
                "corpus/manifest disagreement (the gold is scored against these bytes):\n  "
                + "\n  ".join(problems)
            )
    return out


def merge_doc_maps(*maps: Mapping[str, str]) -> dict[str, str]:
    """Union of doc maps. A key claiming two different filenames is an ERROR."""
    out: dict[str, str] = {}
    for m in maps:
        for key, name in m.items():
            if key in out and out[key] != name:
                raise DocMapError(
                    f"doc-map key {key!r} claims two documents: {out[key]!r} and {name!r}"
                )
            out[key] = str(name)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="build the sha256-keyed T4 --doc-map (A8 D2)")
    ap.add_argument("--corpus", default=str(CORPUS_DIR), help="T4 corpus directory")
    ap.add_argument("--manifest", default=str(GENERATOR_MANIFEST), help="generator manifest")
    ap.add_argument(
        "--no-verify",
        action="store_true",
        help="skip the corpus-vs-manifest byte-pin comparison (for an unpinned corpus)",
    )
    ap.add_argument(
        "--merge",
        action="append",
        default=[],
        metavar="PATH",
        help="an existing doc-map JSON whose keys are folded in (repeatable) — e.g. the "
        "session-59 doc_id map, so one file serves both D2 arms",
    )
    ap.add_argument("--out", required=True, help="output JSON path")
    args = ap.parse_args(argv)

    built = build_sha_doc_map(args.corpus, args.manifest, verify=not args.no_verify)
    extra = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.merge]
    merged = merge_doc_maps(built, *extra)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(merged, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"wrote {out_path}: {len(built)} sha key(s) from {args.corpus}"
        + (f" + {len(merged) - len(built)} merged key(s)" if extra else "")
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
