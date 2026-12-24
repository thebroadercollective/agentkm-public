"""kmpin: the km.toml snapshot + per-run copy against the REAL km.toml of this tree (read-only),
and the tree recipe."""

from __future__ import annotations

import io
import json
import os
import tarfile
import tomllib
from pathlib import Path

import pytest

from kmeval import kmpin

REPO = Path(os.environ.get("KMEVAL_KM_ROOT") or Path(__file__).resolve().parents[2])
KM_TOML = (REPO / "km.toml").read_text(encoding="utf-8")
ROOT = Path("/opt/kmeval/km-0123456789ab")


@pytest.fixture(scope="module")
def snap() -> kmpin.SnapshotResult:
    return kmpin.snapshot_toml(KM_TOML, km_root=ROOT, store_root="/srv/kmeval/km")


def test_snapshot_round_trips_and_keeps_everything_else(snap: kmpin.SnapshotResult) -> None:
    src = tomllib.loads(KM_TOML)
    got = tomllib.loads(snap.text)
    changed = {e.key for e in snap.edits} | {d.key for d in snap.deviations}
    flat_src = _flat(src)
    flat_got = _flat(got)
    assert set(flat_src) <= set(flat_got)
    for k, v in flat_src.items():
        if k not in changed:
            assert flat_got[k] == v, k


def test_d1_temperatures_are_zero(snap: kmpin.SnapshotResult) -> None:
    got = tomllib.loads(snap.text)
    assert got["composer"]["temperature"] == 0.0
    assert got["extraction"]["temperature"] == 0.0
    d1 = {d.key: d for d in snap.deviations if d.id == "D1"}
    assert (
        json.loads(d1["composer.temperature"].production or "null")
        == tomllib.loads(KM_TOML)["composer"]["temperature"]
    )


def test_d2_three_passes_in_force(snap: kmpin.SnapshotResult) -> None:
    """R-139-11: three passes, on the keys the extraction in force reads (what km's own resolver returns)."""
    from km.claims.extract import _ext_cfg  # pyright: ignore[reportPrivateUsage]

    got = tomllib.loads(snap.text)
    ext = _ext_cfg(got)
    assert ext["passes_min"] == ext["passes_max"] == 3
    assert {d.key for d in snap.deviations if d.id == "D2"} == {
        "extraction.unit_indexed.claim_passes_min",
        "extraction.unit_indexed.claim_passes_max",
    }
    src = tomllib.loads(KM_TOML)
    src["extraction"]["unit_indexed"]["claim_passes_max"] = 6
    forced = kmpin.snapshot_toml(kmpin.dumps_toml(src), km_root=ROOT)
    assert _ext_cfg(tomllib.loads(forced.text))["passes_max"] == 3
    # with the mode off the top-level keys are the ones in force
    src["extraction"]["unit_indexed"]["enabled"] = False
    old = kmpin.snapshot_toml(kmpin.dumps_toml(src), km_root=ROOT)
    ext = _ext_cfg(tomllib.loads(old.text))
    assert ext["passes_min"] == ext["passes_max"] == 3
    assert {d.key for d in old.deviations if d.id == "D2"} == {
        "extraction.passes_min",
        "extraction.passes_max",
    }


def test_live_root_without_a_row_takes_the_role_default() -> None:
    """Production composes with the role default for a root the role does not list (km.common.prompts)."""
    from km.common import prompts

    src = tomllib.loads(KM_TOML)
    ids = kmpin.live_prompt_ids(src, kmpin.DEFAULT_LIVE_ROOT)
    for role, pid in ids.items():
        default, by_model = prompts.role_config(src, role)
        assert pid == by_model.get(kmpin.DEFAULT_LIVE_ROOT, default), role


def test_paths_store_and_absolutised(snap: kmpin.SnapshotResult) -> None:
    got = tomllib.loads(snap.text)
    assert got["paths"] == {k: f"/srv/kmeval/km/{k}" for k in ("intake", "raw", "derived")}
    assert got["system"]["phase"] == "retrieval"
    assert got["adjudication"]["manifest_dir"] == "/srv/kmeval/km/adjudication"
    # review finding 17: the code-default claim capture dir is forced into the store as well
    assert got["extraction"]["claim_capture_dir"] == "/srv/kmeval/km/derived/claimcapture"
    assert got["extraction"]["claim_capture"] is False
    assert got["intake"]["manifest_path"] == str(ROOT / "eval/real/corpus/manifest.json")
    assert got["chunk"]["tokenizer_path"].startswith(str(ROOT))
    # REPO_ROOT-resolved and scoring-sha-bearing: untouched
    assert got["adjudication"]["prompt_file"] == "prompts/adjudication/verifier-v2.md"
    assert got["adjudication"]["certified_root"] == "Qwen/Qwen3.6-35B-A3B-FP8"
    for path, value in _flat(got).items():
        if isinstance(value, str):
            assert not value.startswith("/srv/km/"), path


def test_per_run_d3_rows_pin_the_live_prompt(snap: kmpin.SnapshotResult) -> None:
    per = kmpin.per_run_toml(snap.text, "Org/Candidate-7B")
    got = tomllib.loads(per.text)
    assert got["prompts"]["composer"]["by_model"]["Org/Candidate-7B"] == "v5-lite"
    assert got["prompts"]["retrieval_keywords"]["by_model"]["Org/Candidate-7B"] == "keywords-v2"
    assert {d.id for d in per.deviations} == {"D3"}
    # the per-run toml is valid for km's own prompt registry (boot check)
    from km.common import prompts

    prompts.validate_prompts_config(got)
    assert prompts.role_config(got, "composer")[1]["Org/Candidate-7B"] == "v5-lite"


def test_per_run_d3_overrides_a_production_row(snap: kmpin.SnapshotResult) -> None:
    per = kmpin.per_run_toml(snap.text, "Qwen/Qwen3.6-35B-A3B-FP8")
    got = tomllib.loads(per.text)
    assert got["prompts"]["composer"]["by_model"]["Qwen/Qwen3.6-35B-A3B-FP8"] == "v5-lite"
    d = next(d for d in per.deviations if d.key == "prompts.composer.by_model.Qwen/Qwen3.6-35B-A3B-FP8")
    assert d.production == '"v4"'


def test_d9_only_below_the_production_window(snap: kmpin.SnapshotResult) -> None:
    full = max(kmpin.PRODUCTION_WINDOWS.values())  # OI-1117: per-key floors (test_window_floors_oi1117)
    assert not [d for d in kmpin.per_run_toml(snap.text, "A/B", full).deviations if d.id == "D9"]
    per = kmpin.per_run_toml(snap.text, "A/B", 32768)
    got = tomllib.loads(per.text)
    assert got["composer"]["context_window_tokens"] == 32768
    assert got["extraction"]["context_window_tokens"] == 32768
    assert {d.key for d in per.deviations if d.id == "D9"} >= {
        "composer.context_window_tokens",
        "extraction.context_window_tokens",
    }


@pytest.mark.parametrize("bad", ["", " A/B", "A/B "])
def test_per_run_refuses_unusable_roots(snap: kmpin.SnapshotResult, bad: str) -> None:
    with pytest.raises(kmpin.SnapshotError):
        kmpin.per_run_toml(snap.text, bad)


def test_snapshot_refuses_missing_live_root() -> None:
    with pytest.raises(kmpin.SnapshotError, match="live root"):
        kmpin.snapshot_toml(KM_TOML, km_root=ROOT, live_root="Nope/Model")


def test_dumps_toml_hard_shapes() -> None:
    data = {
        "a": {"x": 1, "y": 0.5, "z": 1e20, "s": 'q"\\\né', "l": [1, 2], "t": True, "empty": {}},
        "dispatch": {"engines": {"km-generate": {"cap": 12, "capability": "generate"}}},
        "prompts": {"composer": {"by_model": {"Qwen/Qwen3.8-27B-FP8": "v5-lite"}}},
        "intake": {"mapping": [{"match_glob": "a*/**", "n": {"deep": 1}}, {"match_glob": "b*/**"}]},
        "inline": {"rows": [{"a": 1}, {"b": [1, {"c": 2}]}]},
        "nested_aot": {"outer": [{"inner": [{"k": 1}, {"k": 2}]}]},
    }
    text = kmpin.dumps_toml(data, "hdr")
    assert tomllib.loads(text) == data


def test_archive_command_is_the_runtime_subset() -> None:
    cmd = kmpin.archive_command("a" * 40, Path("/tmp/x.tar"))
    assert cmd[:4] == ["git", "-C", str(kmpin.REPO), "archive"]
    assert cmd[cmd.index("--") + 1 :] == list(kmpin.KM_TREE_PATHS)
    assert kmpin.install_commands(Path("/t.tar"), Path("/d"), "uv")[1] == [
        "uv",
        "sync",
        "--frozen",
        "--no-dev",
        "--project",
        "/d",
    ]


def test_install_km_tree_marker_and_refusal(tmp_path: Path) -> None:
    tar_path = tmp_path / "km.tar"
    with tarfile.open(tar_path, "w") as tf:
        data = b"[project]\nname='km'\n"
        info = tarfile.TarInfo("pyproject.toml")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    dest = tmp_path / "km-abc"
    kmpin.install_km_tree(tar_path, dest, sha="a" * 40, uv="true")  # `true sync …` = a no-op uv
    assert (dest / "pyproject.toml").exists()
    assert json.loads((dest / ".kmeval-pin.json").read_text())["sha"] == "a" * 40
    kmpin.install_km_tree(
        tar_path, dest, sha="a" * 40, uv="false"
    )  # idempotent: marker matches, nothing runs
    with pytest.raises(RuntimeError, match="pinned to"):
        kmpin.install_km_tree(tar_path, dest, sha="b" * 40, uv="true")


def test_sha12_rejects_non_sha() -> None:
    with pytest.raises(ValueError):
        kmpin.sha12("HEAD; rm -rf /")
    assert kmpin.default_tree_dir("0123456789abcdef") == Path("/opt/kmeval/km-0123456789ab")


def _flat(d: dict, prefix: str = "") -> dict:
    out: dict = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out
