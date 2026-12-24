"""Identity-demonstration legs for ``eval/tools/lang_identity_check.py`` (E8, session 64)."""

from __future__ import annotations

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]


def load_km_toml() -> dict:
    """The DEPLOYED `km.toml`, parsed. Every leg reads its thresholds from this one place.

    Honours ``KM_TOML`` exactly as ``km.common.config.load_config`` does (fold verification N-3):
    "deployed" means the file the workers loaded, which is that variable when it is set.
    """
    import os
    import tomllib

    path = Path(os.environ.get("KM_TOML") or _REPO_ROOT / "km.toml")
    return tomllib.loads(path.read_text(encoding="utf-8"))


def langdetect_bars(cfg: dict | None) -> tuple[float, int]:
    """`(min_confidence, foreign_min_chars)` from `[langdetect]`, falling back to the code
    defaults (review m-3).

    Both on-switch legs (`paragraphs` T-5 and `tsv_replay` T-2b) claim to run "the DEPLOYED
    rule"; reading the bars in one leg and taking the library defaults in the other would make
    that claim true of only one of them, silently, whenever the toml diverges.
    """
    from km.ingest.langdetect import DEFAULT_FOREIGN_MIN_CHARS, DEFAULT_MIN_CONFIDENCE

    ld = (cfg or {}).get("langdetect", {}) or {}
    return (
        float(ld.get("min_confidence", DEFAULT_MIN_CONFIDENCE)),
        int(ld.get("foreign_min_chars", DEFAULT_FOREIGN_MIN_CHARS)),
    )
