"""OI-21 single-stream decode benchmark — thin CLI wrapper.

The implementation (and its unit-tested tok/s math) lives in
``km.evalx.decode_bench``; this is the ``eval/tools/`` entry point in the style
of the other evidence drivers. Run inside the venv:

    python eval/tools/decode_bench.py --help
    python eval/tools/decode_bench.py                       # km-extract + km-generate
    python eval/tools/decode_bench.py --out eval/reports/oi21/run.json

Equivalent to ``python -m km.evalx.decode_bench``.
"""

from __future__ import annotations

from km.evalx.decode_bench import main

if __name__ == "__main__":
    main()
