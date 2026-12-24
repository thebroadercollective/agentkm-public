"""``kmeval set-password``: the password comes from stdin, only its bcrypt hash lands in the env file."""

from __future__ import annotations

import io
import os
import stat
import subprocess
import sys
from pathlib import Path

import bcrypt
import pytest

from kmeval.__main__ import HASH_KEY, read_password, set_env_value, set_password

MODELEVAL = Path(__file__).resolve().parents[1]


def test_set_password_replaces_the_hash_and_keeps_the_rest(tmp_path: Path) -> None:
    env = tmp_path / "env"
    env.write_text(f"KMEVAL_DB=/x\n{HASH_KEY}=__SET_ME__\nKMEVAL_PORT=8090\n")
    os.chmod(env, 0o600)
    set_password(env, "correct horse battery")
    text = env.read_text()
    assert "correct horse" not in text
    lines = dict(ln.split("=", 1) for ln in text.splitlines())
    assert lines["KMEVAL_DB"] == "/x" and lines["KMEVAL_PORT"] == "8090"
    assert bcrypt.checkpw(b"correct horse battery", lines[HASH_KEY].encode())
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert sum(1 for ln in text.splitlines() if ln.startswith(HASH_KEY)) == 1


def test_short_or_newline_values_are_refused(tmp_path: Path) -> None:
    env = tmp_path / "env"
    env.write_text("")
    with pytest.raises(ValueError):
        set_password(env, "short")
    with pytest.raises(ValueError):
        set_env_value(env, "K", "a\nb")


def test_cli_reads_stdin_never_argv(tmp_path: Path) -> None:
    env = tmp_path / "env"
    env.write_text("KMEVAL_DB=/x\n")
    r = subprocess.run(
        [sys.executable, "-m", "kmeval", "set-password", "--env-file", str(env)],
        input="a long enough password\n",
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(MODELEVAL)},
        check=False,
    )
    assert r.returncode == 0, r.stderr
    assert "a long enough password" not in r.stdout + r.stderr + env.read_text()
    assert read_password(io.StringIO("pw-from-stdin\n")) == "pw-from-stdin"
