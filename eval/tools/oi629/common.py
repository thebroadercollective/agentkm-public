"""OI-629 — the pinned constants every oi629 module reads. One place, so the PREREG pins ONE set of values.

Everything here is fixed by PLAN.txt r3 (eval/reports/session-129/oi629/PLAN.txt) BEFORE any CER exists: the arms, the seed, the
page cap, the pilot / test split (selected from p11's executed kept-page counts), R1's statistic and floors, the gate's
simulation size and seed, the meter's pause lines. Changing a value here is a PREREG change, never a tuning knob.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CORPUS_PREP = Path.home() / "source" / "corpus-prep"

#: the two arms: B = the shipped LIGHT tier, W = the shipped SEVERE tier (BadPhotoCopy stack, its documented fallback included)
ARMS: dict[str, str] = {"B": "light", "W": "severe"}
#: the zh pack's own render seed and page cap (zh-scan-manifest.json), so arm DPI and per-page augraphy seeds match the pack's
SEED = 20260902
PAGE_CAP = 8
DPI_RANGE = (200, 300)

#: PLAN section 1 — the TEST set (k = 12): the 7 pack sources + 5 held candidates with 8 kept pages each (p11)
TEST_SOURCES: tuple[str, ...] = (
    "dubbo-what-overview-zh.html",
    "echarts-concepts-dataset-zh.html",
    "kernel-coding-style-zh.txt",
    "kernel-readme-zh.txt",
    "kernel-submitting-patches-zh.txt",
    "vue-essentials-list-zh.html",
    "vue-essentials-reactivity-fundamentals-zh.html",
    "debian-install-guide-zh.txt",
    "dubbo-mannual-java-sdk-zh.html",
    "echarts-basics-import-zh.html",
    "echarts-concepts-axis-zh.html",
    "echarts-concepts-style-zh.html",
)
#: PLAN section 1 — the PILOT (held out, never in the test): every remaining candidate with >= 7 kept pages (p11)
PILOT_SOURCES: tuple[str, ...] = (
    "dubbo-what-core-features-zh.html",
    "echarts-concepts-chart-size-zh.html",
    "echarts-concepts-legend-zh.html",
    "echarts-get-started-zh.html",
    "echarts-how-to-data-dynamic-data-zh.html",
)
SPLITS: dict[str, tuple[str, ...]] = {"pilot": PILOT_SOURCES, "test": TEST_SOURCES}


def split_of(source_basename: str) -> str:
    for split, names in SPLITS.items():
        if source_basename in names:
            return split
    raise KeyError(f"{source_basename} is in neither the pilot nor the test split")


def arm_root(tier: str) -> str:
    """corpus-prep sub-directory prefix of one arm (scans / transcripts / scan manifest live beside each other)."""
    return f"zh-oi629-{tier}"


def scans_rel(tier: str) -> str:
    return f"{arm_root(tier)}-scans"


def transcripts_rel(tier: str) -> str:
    return f"{arm_root(tier)}-transcripts"


def scan_manifest_rel(tier: str) -> str:
    return f"{arm_root(tier)}-scan-manifest.json"


#: where the controller's stage-files phase copies the arm scans (the manifest rows' paths); a file's STAGED name carries its arm
STAGING_DIR = Path("/srv/km/intake-staging/oi629-s129")


def staged_name(stem: str, tier: str) -> str:
    return f"{stem}.oi629-{tier}.pdf"


BUCKET = "S129Z"
REGISTRY_DIR = REPO / "eval" / "real" / "gold" / "ocr-differential-zh-oi629"
STAGE_DIR = REPO / "eval" / "reports" / "session-129" / "oi629" / "stage"
#: gitignored (.gitignore) — every runline output and the meter state
RUN_DIR = REPO / "eval" / "reports" / "session-129" / "oi629" / "run"

# ---- R1 (PLAN section 2) ------------------------------------------------------------------------------------------------
DELTA_MIN = 0.10
ALPHA = 0.05
FLOOR_DOCS = 10
FLOOR_PAIRS = 60
THIN_UNDER = 50

# ---- THE GATE RULE (PLAN section 2, stated there once; this is its implementation's parameter set) -------------------------
GATE_SIMS = 300
GATE_SEED = 20261012
GATE_KW_DNS_MIN = 0.80
GATE_KW_SEP_MAX = 0.05
GATE_KB_SEP_MIN = 0.80
GATE_KB_DNS_MAX = 0.05
#: the render-null pool of record: p02's severe OLD(s102) - NEW(s126) page pairs, committed
NULL_ROWS = REPO / "eval" / "reports" / "session-129" / "oi629" / "probes" / "p02_paired_rows.json"

# ---- the meter (PLAN Row 4) ----------------------------------------------------------------------------------------------
PAUSE_PILOT = 600
PAUSE_TOTAL = 2200
LEDGER_ROOT = Path("/srv/km/derived/gateway-ledger")
