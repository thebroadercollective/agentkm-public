"""OI-1118: a kmeval pytest run never resolves km's production gateway-ledger root (tests/conftest.py)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from km.common import gateway_ledger as gl

PRODUCTION_ROOT = Path("/srv/km/derived/gateway-ledger")


def test_popping_both_variables_never_resolves_the_production_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KM_GATEWAY_LEDGER", raising=False)
    monkeypatch.delenv("KM_GATEWAY_LEDGER_DIR", raising=False)
    gl.reset()
    try:
        assert not gl.ledger_dir().resolve().is_relative_to(PRODUCTION_ROOT)
        assert os.environ.get("KM_GATEWAY_LEDGER_REFUSE_DEFAULT") == "1"
        gl.record_attempt(
            model="km-probe", route="/chat/completions", outcome="ok", attempt=0, attempts_total=1,
            final=True, latency_ms=1.0,
        )  # fmt: skip
        # refused: the pinned root is this process's default
        assert gl.flush() == 0 and gl.refused_total() == 1
    finally:
        gl.reset()
