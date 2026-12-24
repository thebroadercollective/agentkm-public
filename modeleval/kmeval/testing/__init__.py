"""kmeval test support: the deterministic OpenAI-compatible stub endpoint (plan §3 item 3, p1-M7)."""

from kmeval.testing.stub_llm import (
    Fault,
    FaultKind,
    FaultPlan,
    Features,
    Step,
    StubServer,
    detect_step,
    km_client_for,
    post_chat,
)

__all__ = [
    "Fault",
    "FaultKind",
    "FaultPlan",
    "Features",
    "Step",
    "StubServer",
    "detect_step",
    "km_client_for",
    "post_chat",
]
