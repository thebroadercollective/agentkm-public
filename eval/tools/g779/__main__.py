"""``python -m g779 leg --units U --config A1 --out-dir D [--width K] [--repeat-share S]`` (see g779/leg.py)."""

from __future__ import annotations

import argparse
import sys

from g779.configs import CONFIGS
from g779.leg import REPEAT_SHARE, main_leg


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="g779")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("leg", help="one configuration's judge over a units file")
    g.add_argument("--units", required=True)
    g.add_argument("--config", required=True, choices=sorted(CONFIGS))
    g.add_argument("--out-dir", required=True)
    g.add_argument("--width", type=int)
    g.add_argument("--repeat-share", type=float, default=REPEAT_SHARE)
    a = ap.parse_args(argv)
    return main_leg(a.units, CONFIGS[a.config], a.out_dir, a.width, a.repeat_share)


if __name__ == "__main__":
    sys.exit(main())
