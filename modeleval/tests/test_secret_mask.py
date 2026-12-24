"""OI-1398: kmeval's suite reports no password either. The helper's tests: tests/unit/test_secret_mask.py."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PW = "Zq7vKx2mWt9rLp4sHd8nBc3f"  # invented


def test_a_failing_run_shows_the_password_only_without_the_hook(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    body = "import os\ndef test_x():\n    u = os.environ['MASKTEST_URL']\n    print(u)\n    assert not u\n"
    (tmp_path / "test_x.py").write_text(body, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env["PYTHONPATH"] = f"{_ROOT}{os.pathsep}{_ROOT.parent / 'src'}"
    env["MASKTEST_URL"] = f"postgresql://km:{_PW}@db.invalid/x"
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-c",
        "pytest.ini",
        "-p",
        "tests.conftest",
        "-p",
        "no:cacheprovider",
    ]
    for extra, leaks in (([], False), (["-p", "no:km-secretmask"], True)):
        done = subprocess.run(
            [*cmd, *extra, "-ra", "--junitxml=junit.xml", "test_x.py"],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120,
        )  # fmt: skip
        junit = (tmp_path / "junit.xml").read_text("utf-8")
        assert done.returncode == 1
        assert (_PW[:8] in done.stdout + done.stderr, _PW[:8] in junit) == (leaks, leaks)
