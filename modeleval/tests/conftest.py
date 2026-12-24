"""kmeval suite-wide guards. OI-1118: no kmeval pytest run writes the PRODUCTION gateway ledger.

The kmeval suite does not load agentkm's ``tests/conftest.py``, yet it drives km's real client against
stubs. The same three layers as there: the kill switch defaults off, every child process inherits the refusal
switch (a ledger that resolves to its own default root writes nothing), and in THIS process the default root
is pinned to a per-run temporary directory, so a test or tool that pops the variables never resolves /srv/km.
"""

from __future__ import annotations

import json
import os
import tempfile

import pytest


@pytest.fixture
def clear_canaries(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The invented canaries of the merging tests (``i100`` ...) may all be controls."""
    from packbuilder import build_link

    path = tmp_path_factory.mktemp("clear") / "clear.json"
    path.write_text(json.dumps({"clear": [f"i{k}" for k in range(100, 200)]}), encoding="utf-8")
    monkeypatch.setattr(build_link, "CLEAR", path)


def pytest_configure(config: pytest.Config) -> None:
    from km.common import secretmask

    secretmask.install_pytest(config)  # OI-1398: no password or key in anything this run reports
    os.environ.setdefault("KM_GATEWAY_LEDGER", "0")
    os.environ["KM_GATEWAY_LEDGER_REFUSE_DEFAULT"] = "1"
    from km.common import gateway_ledger

    gateway_ledger.DEFAULT_DIR = os.path.join(
        tempfile.gettempdir(), f"kmeval-pytest-no-gateway-ledger-{os.getpid()}"
    )
    gateway_ledger.reset()
