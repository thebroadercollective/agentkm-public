"""OI-757 (lane h-ruled, session 142) — the rp_capture EMPTY-VISUAL-ARM guard, registered through the plugin seam.

The defect (OI-757, filed session 136): rp_capture flags only a SHORT dense_text arm (``knear_flags``), so a capture whose
dense_visual base arm came back EMPTY passed silently — the STORE-W re-pool S3 capture ran before migration 0061 with an
empty visual arm on 34 of 94 questions and was used as one instrument. This read hook flags every question whose
dense_visual base arm is empty (or absent) with ``visual_arm_empty``; rp_capture's own flag rule then refuses the capture
(exit 4 without ``--allow-flagged``) and lists the flagged questions in its report.

Why a plugin: rp_capture.py is hash-recorded by the session-130 pre-registration draft
(eval/reports/session-130/csbuild/PREREG-A-draft.txt) and its docstring says a lane extends it "in its own
rp_arms_<lane>.py plugin ... never by editing this file". The hook reads no ``--arm-input`` (always on), registers no arm
and no slot, and returns flags only — no ``record`` — so a clean question's row keeps its shape (no ``plugin_records``).
REPORT-ONLY instrument code: no database write, no model call, never imports its host.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

HOOK = "visual_guard"
FLAG = "visual_arm_empty"


def visual_guard_hook(ctx: Any) -> dict[str, Any]:
    """Flags the question when the dense_visual base arm is empty or missing; {} otherwise."""
    from km.retrieval.types import ARM_DENSE_VISUAL

    base: Mapping[str, Any] = ctx.base or {}
    if not base.get(ARM_DENSE_VISUAL):
        return {"flags": [FLAG]}
    return {}


def register_arms(reg: Any) -> None:
    reg.register_read_hook(HOOK, visual_guard_hook)
