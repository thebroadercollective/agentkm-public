"""dotsfab — the PREREG's machine-readable PINS block, generated from the code's constants and the instrument files.

    python eval/tools/dotsfab/pins.py            # prints the block; exit 1 when the PREREG's block differs
    python eval/tools/dotsfab/pins.py --write    # rewrites the block in place (row 1 / before the row-2 tag only)

The row-2 values (``frame_sha256``, ``frame_n``, ``tag_commit``) are carried over from the PREREG as they stand; this
tool never invents them.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotsfab import common as C  # noqa: E402
from dotsfab import score_dotsfab as S  # noqa: E402

ROW2_KEYS = ("frame_sha256", "frame_n", "tag_commit")
_BLOCK = re.compile(
    r"(<!-- PINS-BEGIN -->\s*```json\s*)(\{.*?\})(\s*```\s*<!-- PINS-END -->)", re.S
)


def expected_pins(current: dict[str, Any] | None = None) -> dict[str, Any]:
    current = current or {}
    return {
        "prereg_tag": C.PREREG_TAG,
        "frame_routes": list(C.DOTS_TEXT_ROUTES),
        "gold_suites": list(C.GOLD_SUITES),
        "kf_real": C.KF_REAL,
        "strata": list(C.STRATA),
        "n_draw": C.N_DRAW,
        "seed_rule": "int(tag_commit[:12], 16); one random.Random serves natural then synthetic",
        "control_seed_rule": "random.Random('dotsfab-controls|<seed>')",
        "control_counts": C.CONTROL_COUNTS,
        "extra_counts": C.EXTRA_COUNTS,
        "kfaith": {"max_cer": C.KFAITH_MAX_CER, "min_gold_chars": C.KFAITH_MIN_GOLD_CHARS},
        "swap_len_tolerance": C.SWAP_LEN_TOLERANCE,
        "splice": {
            "min_share": C.SPLICE_MIN_SHARE,
            "min_new_token_share": C.SPLICE_MIN_NEW_TOKEN_SHARE,
            "line_probe_chars": C.SPLICE_LINE_PROBE_CHARS,
            "donor_text": "kfaith_dots if the donor page is KFaith-eligible else gold",
        },
        "confusable_digits": C.CONFUSABLE_DIGITS,
        "km_edits": C.KM_EDITS,
        "batch_size_primary": C.BATCH_SIZE_PRIMARY,
        "batch_size_fallback": C.BATCH_SIZE_FALLBACK,
        "batch_size_rule": "PREREG section 6: the rehearsal decides (score_dotsfab.rehearsal_decision); fixed before the first sitting dispatch",
        "filler_seed_rule": C.FILLER_SEED_RULE,
        "max_rehearsal_attempts": C.MAX_REHEARSAL_ATTEMPTS,
        "presentation_order": C.PRESENTATION_ORDER,
        "tiles": {
            "overview_long_side": C.OVERVIEW_LONG_SIDE,
            "band_min_scale": C.BAND_MIN_SCALE,
            "band_max_width": C.BAND_MAX_WIDTH,
            "band_out_height": C.BAND_OUT_HEIGHT,
            "band_overlap": C.BAND_OVERLAP,
        },
        "bars": S.bar_strings(),
        "bootstrap_b": S.BOOTSTRAP_B,
        "shuffle_seed": S.SHUFFLE_SEED,
        "consistency_floor": C.CONSISTENCY_FLOOR,
        "instrument_sha256": C.instrument_shas(),
        **{k: current.get(k) for k in ROW2_KEYS},
    }


def render(pins: dict[str, Any]) -> str:
    return json.dumps(pins, indent=1, sort_keys=True, ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dotsfab-pins", description=__doc__)
    ap.add_argument("--prereg", default=str(C.PREREG_PATH))
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    path = Path(args.prereg)
    text = path.read_text(encoding="utf-8")
    m = _BLOCK.search(text)
    if not m:
        print("REFUSE: no PINS block", file=sys.stderr)
        return 3
    current = json.loads(m.group(2))
    want = expected_pins(current)
    if args.write:
        path.write_text(text[: m.start(2)] + render(want) + text[m.end(2) :], encoding="utf-8")
        return 0
    print(render(want))
    return 0 if current == want else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
