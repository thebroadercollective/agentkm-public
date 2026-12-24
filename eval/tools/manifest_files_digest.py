"""The ONE canonical digest of a manifest's ``files[]`` (plan r4 7.0.1; review REVIEW-PLAN-r4-scoped-fable MINOR-1 (c)
and MINOR-3 (b); controller D-549). Lane s143-storeread, session 143.

Why a second stamp beside the file sha256: promote() rewrites the manifest's HEADER fields and leaves ``files``
unchanged (eval/tools/build_run_manifest.py promote), so after reset 1's promotion the live file's sha256 is no longer
the staged 6a9110da. A sample (L2), a population baseline (L1, scripts/w8-5/sheet/population_baseline.py), the floors
builders (L4) and the submit-order builder (L6) bind to the approved rows through THIS digest, which promote() cannot
move, plus the staged sha (= the promoted file's ``promoted_from_sha256``).

Definition (the contract; never re-implemented elsewhere): SHA-256, lower-case hex, over the UTF-8 bytes of
``json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(",", ":"))``, where ``files`` is the manifest's
``files`` list exactly as parsed (whole rows, list order kept). Computed over the manifest the tool reads, never copied
from a field.

CLI: ``python eval/tools/manifest_files_digest.py <manifest.json>`` prints the file sha256, the row count and the digest.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

DIGEST_NAME = "files_digest_v1"


def files_digest(files: list[Any]) -> str:
    """The canonical digest of a manifest's ``files`` list (definition in the module docstring)."""
    if not isinstance(files, list):
        raise TypeError("files must be the manifest's `files` list")
    blob = json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def read_manifest(path: Path) -> tuple[str, dict[str, Any], str]:
    """(file sha256, parsed manifest, files digest) of one manifest file."""
    raw = Path(path).read_bytes()
    data = json.loads(raw)
    return hashlib.sha256(raw).hexdigest(), data, files_digest(data["files"])


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: manifest_files_digest.py <manifest.json>", file=sys.stderr)
        return 2
    sha, data, dig = read_manifest(Path(args[0]))
    print(f"manifest_sha256: {sha}")
    print(f"files: {len(data['files'])}")
    print(f"{DIGEST_NAME}: {dig}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
