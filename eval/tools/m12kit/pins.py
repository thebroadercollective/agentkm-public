"""M12 KIT pins (XB2-ORCH; CONTRACT-S3A section 3): every file the kit reads or imports and is not its own, with its
sha256. A moved byte refuses the load (re-review). The pinned xprompt tools are imported as packages (they are in the
lane at the r4 pinned head); the reused modules outside the import path are loaded by path. The orchestrator owns this
file: a builder that needs a new pin asks for it.

  check()         -> the problems (empty = PINS OK)
  module(name)    -> the loaded module of a reused file (sha checked first)
  text(name)      -> the bytes of a pinned input file as text (sha checked first)
  path(name)      -> its path (no check)
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from m12kit.common import LANE, Refused, sha_file

GQ3KIT = Path("/home/user/km-runs/s146/gq3-kit")
GQ3A = Path("/home/user/km-runs/s146/gq3a")
CARD = Path("/home/user/km-runs/s146/xb2r4/card")
MAIN = Path("/home/user/source/agentkm")

#: (path, sha256, how): how = "pkg:<module>" (imported by its package name), "path" (loaded by path), "file" (read)
#: RE-PINNED at the session-146 close-out landing (s146-land-close; DESIGN-ADOPT-XP2A D1): four pinned files moved when the
#: sibling lanes landed together, so the table holds the LANDED bytes. The M12 round of record (D-1513) and the xc3
#: names round read the bytes of lane head 03610f69b: sidefile e10a5659..., legr_score 6f552bef..., xc2_score
#: bdae5a94..., xc2_kit 42524e04... (s146-xc3arms moved legr_score; s146-xc3legs moved xc2/score.py and xc2_kit.py; the
#: close-out's arm-T adaptation moved sidefile). A new round on this kit re-reads them (a re-pin is a kit revision).
PINS: dict[str, tuple[Path, str, str]] = {
    # the PINNED xprompt tools (PREREG-xc2-r4 R8; imported, never edited)
    "m12": (
        LANE / "eval/tools/xprompt/m12.py",
        "ed9cb85fd3a0310fda0b81f567f718be4cfbde97767312666f3c0a776c93bc81",
        "pkg:xprompt.m12",
    ),
    "verdict": (
        LANE / "eval/tools/xprompt/verdict.py",
        "bd8af80c83a559041d173fe3bfa22023316c04943c9a719980945d41c74ce18c",
        "pkg:xprompt.verdict",
    ),
    "c3c4": (
        LANE / "eval/tools/xprompt/c3c4.py",
        "2d0e026b7fe57983100b21ea3a213730b40b0e480921f1ef714059e345ee9b36",
        "pkg:xprompt.c3c4",
    ),
    "synth": (
        LANE / "eval/tools/xprompt/synth.py",
        "c08265cd1dcdbc80f6aa920b2e351e0b815ec8f74a77ecc940db6dd83e7d7cae",
        "pkg:xprompt.synth",
    ),
    "margins": (
        LANE / "eval/tools/xprompt/margins.py",
        "3538d7bb0ac4486cfba32e7049f04ce4103061766d3a5e802d309f801d19b7fe",
        "pkg:xprompt.margins",
    ),
    "sidefile": (
        LANE / "eval/tools/xprompt/sidefile.py",
        "57f5a88844f2bb980d4365dcbcc0ada83d2b26367919867fc7d1bddd2df6c346",
        "pkg:xprompt.sidefile",
    ),
    "legs_labels": (
        LANE / "eval/tools/xprompt/legs_labels.py",
        "e7a1738b8e786773f615159e21b316ec1da222c94e0d71361756a8f97b46f9a9",
        "pkg:xprompt.legs_labels",
    ),
    "legr_score": (
        LANE / "eval/tools/xprompt/legr_score.py",
        "50263fe634655402c763d4d0a5900d480b8c108fd637152e6d0719eb6d485c7b",
        "pkg:xprompt.legr_score",
    ),
    "xc2_score": (
        LANE / "eval/tools/xc2/score.py",
        "f38c9dd60d24a395581145d5a861198b61564b3f961f5fdd61bd39855398ba90",
        "pkg:xc2.score",
    ),
    "rules": (
        LANE / "eval/tools/xprompt/rules/xp-rules.json",
        "75c5c6fafec728eba8026f1e61f2b321b2a15fcd752418d3a32c70a20225a78b",
        "file",
    ),
    # the reader-facing inputs (card 7.1; PREREG R8)
    "rubric_rows": (
        GQ3KIT / "tools/rubric-gq3-rows-r0.txt",
        "1186f6c86c9cb2fa1969d9227dc9cb24408b482629a720c61e5b7c08634350bb",
        "file",
    ),
    "addendum": (
        CARD / "m12-addendum-r0.txt",
        "d47c4d5c6f46948556e0f059b9369d683650db766006f94f5fb260b23bf05282",
        "file",
    ),
    "unit_xp1": (
        LANE / "prompts/extractor/unit-xp1.md",
        "6637e9bec075344f8667c0228f615e4a959be4c819854f1dcd97e19c9c95b70e",
        "file",
    ),
    "reader_parent": (
        MAIN / ".claude/agents/gq3-rows-labeller-opus.md",
        # re-pinned for R-147-300 (the model line and the description version words only)
        "d4ae21a73ee41a691012929c5f10f774e3321dfc80655ccf3531e9a6ab87627d",
        "file",
    ),
    # the reused modules (the same bytes the GQ3 kit pins; REV.03: imported, never copied)
    "shard_budget": (
        LANE / "eval/tools/gradekit/shard_budget.py",
        "87a1d8c07ecfb79d91d57c8352416d832c100c61a97f62a9372a8936488adbed",
        "pkg:gradekit.shard_budget",
    ),
    "attrlabel_lib": (
        LANE / "eval/tools/attrlabel/lib.py",
        # re-pinned for R-147-300 (the model constant only)
        "804a87485da809a54c9e36fa4cb6c82a7927530e7f355b6a559b7fc82155ec06",
        "pkg:attrlabel.lib",
    ),
    "meter": (
        LANE / "eval/tools/oi791s1/meter.py",
        "68a425c68249df0f1ff21baf81b08e9f2d59dd0f828617dd073f62a4b7096dc8",
        "pkg:oi791s1.meter",
    ),
    # the meter's own text-token reader (the kit's canary projection calls it, A-19)
    "meter_stagekit": (
        LANE / "eval/tools/oi791s1/stagekit.py",
        "b8adff3a4dd0afcb8d92f9be37d39f2c6a232cbeb2afbbb1412d379a3c8244b1",
        "pkg:oi791s1.stagekit",
    ),
    "round_audit": (
        LANE / "scripts/fa/gold/round_audit.py",
        # re-pinned for R-147-300 (the model allowlist only)
        "d7a3ad6b9ec89e00a6d9b7ebe828e06df0c80672953f17e65178a8154aaeabaa",
        "path",
    ),
    "rater_kit": (
        LANE / "scripts/oi603/card/rater_kit.py",
        "91a18d2ee3032612286bf39ba5f21e4cbdd9c156f31052eda8292d8bfffb59f2",
        "path",
    ),
    "xc2_kit": (
        LANE / "scripts/xc2/xc2_kit.py",
        "803306bd48253b3e58a3f156a8d74eaf8c3c8661622e1405acffce05e847b4d1",
        "path",
    ),
    "rows_rule": (
        GQ3A / "tools/rows_rule.py",
        "cdb5ec867a412706ef32b83aa4c2175bf3f081b2a8625d40e0a34c3c21b6a53c",
        "path",
    ),
    # the ROWS kit's planted items (CARD-GQ3-ROWS section 7; pure data, loaded by path)
    "gq3_plants_data": (
        GQ3KIT / "tools/gq3kit/plants_data.py",
        "f5694255b1b857e11e80d5b43215971f01de8f8d1d528fb9dc5098f4b98abc99",
        "path",
    ),
}
#: lines 31-68 of unit-xp1.md (the ten type definitions; card appendix A m12.addendum_definitions)
UNIT_XP1_LINES = (31, 68)
UNIT_XP1_LINES_SHA256 = "3ba4f6d6ddcb3cdf899ddc75dae54e5a7ae2415fa71791f0e532d8eec357af59"


def path(name: str) -> Path:
    return PINS[name][0]


def _checked(name: str) -> Path:
    p, want, _how = PINS[name]
    if not p.is_file() or sha_file(p) != want:
        raise Refused(
            f"pin {name}: {p} is missing or not the pinned bytes (sha256 differs): re-review"
        )
    return p


def check() -> list[str]:
    out = [
        f"pin {k}: missing or sha256 differs ({p})"
        for k, (p, s, _h) in PINS.items()
        if not p.is_file() or sha_file(p) != s
    ]
    try:
        lines_sha = unit_xp1_lines_sha()
    except Refused as exc:
        return [*out, str(exc)]
    if lines_sha != UNIT_XP1_LINES_SHA256:
        out.append("pin unit_xp1 lines 31-68: sha256 differs from m12.addendum_definitions")
    return out


def text(name: str) -> str:
    return _checked(name).read_text(encoding="utf-8")


def unit_xp1_lines() -> str:
    """Lines 31-68 of unit-xp1.md, byte for byte, each with its newline."""
    lines = text("unit_xp1").splitlines(keepends=True)
    a, b = UNIT_XP1_LINES
    return "".join(lines[a - 1 : b])


def unit_xp1_lines_sha() -> str:
    import hashlib

    return hashlib.sha256(unit_xp1_lines().encode("utf-8")).hexdigest()


def module(name: str) -> ModuleType:
    p, _want, how = PINS[name]
    _checked(name)
    if how.startswith("pkg:"):
        return importlib.import_module(how[4:])
    if how != "path":
        raise Refused(f"pin {name}: a {how} pin is not a module")
    key = f"_m12kit_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, p)
    if spec is None or spec.loader is None:
        raise Refused(f"pin {name}: cannot load {p}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod
