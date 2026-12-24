"""THE REMOVING PROCESS'S TEXT-WRITER ROOTS, read in that process's own environment (RUN-ORDER-R1 E-6; the clone setup's
[E6c]; REVIEW-DEL8-merge4 R-d).

The removal core refuses every request when a writer of a document's text writes outside the derived tree
(km.removal.core:_captures_outside: [extraction].claim_capture_dir, [ocr].capture_cut_bodies_dir, the runaway
captures' root). This reads the SAME function with the toml the process loads (KM_TOML, the clone toml a launcher
sets; else the path given) and the file roots given, in the environment it is run in (run it through the launcher,
never beside it). Prints ``CAPTURES-OUTSIDE none`` (exit 0) or the refusal's word (exit 1); exit 2 on a usage error.
Reads only: no database, no file written.

    python <this file> <file root holding raw/, derived/, intake/> [<km.toml>]
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print("usage: rootcheck.py <file root> [<km.toml>]", file=sys.stderr)
        return 2
    here = Path(__file__).resolve()
    sys.path.insert(0, str(here.parents[3] / "src"))  # this checkout's own product code
    from km.removal import core, files

    root = Path(argv[1]).resolve()
    toml_path = os.environ.get("KM_TOML") or (argv[2] if len(argv) == 3 else "")
    if not toml_path:
        print("rootcheck: no KM_TOML in the environment and no km.toml given", file=sys.stderr)
        return 2
    with open(toml_path, "rb") as fh:
        toml = tomllib.load(fh)
    fr = files.FileRoots.checked(root / "raw", root / "derived", root / "intake")
    why = core._captures_outside(toml, fr)
    print(
        "CAPTURES-OUTSIDE",
        why or "none",
        "toml_from=" + ("env" if os.environ.get("KM_TOML") else "arg"),
    )
    return 1 if why else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
