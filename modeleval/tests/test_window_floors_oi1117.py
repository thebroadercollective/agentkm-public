"""OI-1117 / D-850: kmeval's D9 window floor is PER KEY, each equal to the production value of that key.

Before: one floor (65535) for all three window keys, so a candidate served at 65535..98303 got no D9
override for extraction ([extraction].context_window_tokens 98304 after R-144-15) and its extract calls
overflowed; the composer (131072) had the same gap. Floors are read from the km.toml the run uses; the pinned
``PRODUCTION_WINDOWS`` stand in only where no km.toml is given, and must equal the repository km.toml.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from kmeval import kmpin
from kmeval.preflight import PreflightReport
from kmeval.preflight.core import window_floors_for

KM_TOML_PATH = Path(__file__).resolve().parents[2] / "km.toml"
EXTRACT = ("extraction", "context_window_tokens")
COMPOSER = ("composer", "context_window_tokens")
OVERVIEW = ("synth", "overview_context_window_tokens")


@pytest.fixture(scope="module")
def km() -> dict:
    return tomllib.loads(KM_TOML_PATH.read_text(encoding="utf-8"))


def test_the_pinned_floors_equal_the_repository_km_toml(km: dict) -> None:
    assert set(kmpin.PRODUCTION_WINDOWS) == set(kmpin.WINDOW_KEYS)
    assert kmpin.window_floors(km) == kmpin.PRODUCTION_WINDOWS
    assert kmpin.window_floors(None) == kmpin.PRODUCTION_WINDOWS


def test_floors_are_read_from_the_given_km_toml_not_the_constants(km: dict) -> None:
    km2 = tomllib.loads(KM_TOML_PATH.read_text(encoding="utf-8"))
    km2["extraction"]["context_window_tokens"] = 40000
    del km2["synth"]["overview_context_window_tokens"]
    got = kmpin.window_floors(km2)
    assert (
        got[EXTRACT] == 40000 and got[OVERVIEW] == kmpin.PRODUCTION_WINDOWS[OVERVIEW]
    )  # m5: absent -> pinned
    assert got[COMPOSER] == km["composer"]["context_window_tokens"]


@pytest.fixture(scope="module")
def snap() -> kmpin.SnapshotResult:
    return kmpin.snapshot_toml(
        KM_TOML_PATH.read_text(encoding="utf-8"),
        km_root=str(KM_TOML_PATH.parent),
        store_root="/srv/kmeval/km",
    )


def _d9(per: kmpin.SnapshotResult) -> dict[str | None, tuple[str | None, str | None]]:
    return {d.key: (d.production, d.kmeval) for d in per.deviations if d.id == "D9"}


def test_a_window_between_the_extract_floor_and_the_composer_floor_overrides_the_composer_only(
    snap: kmpin.SnapshotResult, km: dict
) -> None:
    w = km["extraction"]["context_window_tokens"]
    per = kmpin.per_run_toml(snap.text, "A/B", w)
    got = tomllib.loads(per.text)
    assert set(_d9(per)) == {"composer.context_window_tokens"}
    assert got["composer"]["context_window_tokens"] == w
    assert got["extraction"]["context_window_tokens"] == w  # unchanged: equal to its floor


def test_a_window_below_the_extract_floor_overrides_extraction_and_composer_not_the_overview(
    snap: kmpin.SnapshotResult, km: dict
) -> None:
    per = kmpin.per_run_toml(snap.text, "A/B", 65535)
    d9 = _d9(per)
    assert set(d9) == {"composer.context_window_tokens", "extraction.context_window_tokens"}
    assert d9["extraction.context_window_tokens"][0] == str(km["extraction"]["context_window_tokens"])
    assert tomllib.loads(per.text)["extraction"]["context_window_tokens"] == 65535


def test_a_window_at_every_floor_has_no_d9(snap: kmpin.SnapshotResult) -> None:
    per = kmpin.per_run_toml(snap.text, "A/B", max(kmpin.PRODUCTION_WINDOWS.values()))
    assert _d9(per) == {}


def test_preflight_floors_come_from_the_km_toml_text_or_path(km: dict, tmp_path: Path) -> None:
    text = KM_TOML_PATH.read_text(encoding="utf-8").replace(
        "context_window_tokens = 98304", "context_window_tokens = 50000", 1
    )
    assert window_floors_for(text)[EXTRACT] == 50000
    p = tmp_path / "km.toml"
    p.write_text(text, encoding="utf-8")
    assert window_floors_for(p)[EXTRACT] == 50000
    assert window_floors_for(None) == kmpin.PRODUCTION_WINDOWS
    assert window_floors_for("not [valid toml") == kmpin.PRODUCTION_WINDOWS


def _proposed(window: int) -> list[dict]:
    from kmeval.api.routes_misc import preflight_json
    from kmeval.preflight.core import CheckResult

    rep = PreflightReport(base_url="http://x", model="m")
    below = kmpin.below_floors(window, kmpin.PRODUCTION_WINDOWS)
    if below:
        rep.d9_override = window
        rep.d9_floors = {".".join(k): v for k, v in below.items()}
    data = {"root": "R", "max_model_len": window}
    rep.checks.append(CheckResult(id="models", status="ok", detail="", data=data))
    return preflight_json(rep)["proposed_deviations"]


def test_the_api_proposes_one_d9_per_key_below_its_floor() -> None:
    got = {d["key"]: (d["production"], d["kmeval"]) for d in _proposed(65535)}
    assert got == {
        "[composer].context_window_tokens": ("131072", "65535"),
        "[extraction].context_window_tokens": ("98304", "65535"),
    }
    assert _proposed(131072) == []
