"""The identity listener answers km's OWN identity readers (serving.py) for every
alias the snapshot can emit."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from kmeval.capture import identity
from kmeval.capture.identity import ALIASES, IdentityServer


@pytest.fixture
def ident():
    s = IdentityServer("Org/Cand-9B", max_model_len=32768)
    s.start()
    yield s
    s.stop()


def test_serving_reads_every_alias(ident: IdentityServer) -> None:
    from km.common import serving

    base = ident.base_url + "/v1"
    for alias in ALIASES:
        assert serving.served_model_roots(alias, base_url=base, api_key="x") == ["Org/Cand-9B"]
        assert serving.served_model_rows(alias, base_url=base, api_key="x") == [
            {"root": "Org/Cand-9B", "max_model_len": 32768}
        ]
    assert "km-generate" not in serving.alias_timeouts_from_model_info(ident.model_info())  # km fallback


def test_prompt_registry_and_door_read_the_candidate(tmp_path: Path, monkeypatch) -> None:
    """km reads the model behind an alias from the stated record alone (R-147-264): with the run's own record
    the candidate selects the live prompt and passes the adjudication door; without one it selects nothing."""
    from km.claims.adjudication import campaign
    from km.common import modelmap, prompts
    from km.common.config import load_config

    assert (identity.MODEL_MAP_ENV, identity.MODEL_MAP_SCHEMA) == (modelmap.ENV_PATH, modelmap.SCHEMA)
    cfg = load_config(env_file=Path("/nonexistent"))
    cfg.toml["prompts"]["composer"] = {"default": "v4", "by_model": {"Org/Cand-9B": "v5-lite"}}
    monkeypatch.setenv(identity.MODEL_MAP_ENV, str(tmp_path / "absent.json"))
    assert set(identity.unstated_aliases(cfg, "Org/Cand-9B")) >= {
        "km-extract-1",
        "km-generate",
        "km-adjudication",
    }
    prompts.cache_clear()
    rp = prompts.resolve_prompt(cfg, "composer", "km-generate")
    assert (rp.id, rp.source) == ("v4", "identity-unread")

    path = identity.write_model_map(tmp_path / "model-map.json", "Org/Cand-9B", 32768)
    monkeypatch.setenv(identity.MODEL_MAP_ENV, str(path))
    assert identity.unstated_aliases(cfg, "Org/Cand-9B") == {}
    assert set(identity.unstated_aliases(cfg, "Org/Other")) >= {"km-extract-1", "km-generate"}
    roots = campaign.read_serve_roots(["km-adjudication"], config=cfg)
    assert roots == {"km-adjudication": "Org/Cand-9B"}
    rp = prompts.resolve_prompt(cfg, "composer", "km-generate")
    assert (rp.id, rp.source, rp.model_root) == ("v5-lite", "by_model", "Org/Cand-9B")
    prompts.cache_clear()


def test_post_is_a_counted_bypass(ident: IdentityServer) -> None:
    r = httpx.post(ident.base_url + "/v1/chat/completions", json={"model": "km-generate"})
    assert r.status_code == 502
    assert ident.bypass == ["/v1/chat/completions"]
    assert httpx.get(ident.base_url + "/nope").status_code == 404
