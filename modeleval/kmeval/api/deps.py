"""Settings, the installed-pack store, the per-request DB connection and the auth dependency."""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import threading
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException, Request
from pydantic import ValidationError

from kmeval import db
from kmeval.api.auth import COOKIE, SessionSigner
from kmeval.packs import Manifest, Pack
from kmeval.preflight import PreflightReport, run_preflight
from kmeval.scoring import SuiteScorer

ScorerFactory = Callable[[str, Pack], SuiteScorer]
PreflightFn = Callable[[str, str, str], PreflightReport]


class ScorerUnavailable(LookupError):
    """No suite scorer is installed for a suite (the rescore route answers 501)."""


def default_scorer_factory(suite: str, pack: Pack) -> SuiteScorer:
    """``kmeval.scoring.<suite>.make_scorer(pack)`` — the hook the per-suite scorer lanes are expected to
    provide. Until they land, rescore answers 501."""
    try:
        mod = importlib.import_module(f"kmeval.scoring.{suite}")
        make = mod.make_scorer
    except (ImportError, AttributeError) as e:
        raise ScorerUnavailable(
            f"no scorer installed for suite {suite!r} (expected kmeval.scoring.{suite}.make_scorer(pack))"
        ) from e
    return make(pack)


def default_preflight(endpoint_url: str, model: str, api_key: str) -> PreflightReport:
    """The live preflight, its reasoning fields rendered from the frozen snapshot's table
    (``KMEVAL_SNAPSHOT``): every per-run km.toml is the snapshot plus D3 / D9 rows, so the run sends the
    switch the preflight verified (OI-799). An unreadable snapshot fails the ``reasoning_profile`` check."""
    from kmeval.runner.common import snapshot_path

    return run_preflight(endpoint_url, model, api_key, km_toml=snapshot_path())


@dataclass
class Settings:
    db_path: Path | None = None
    packs_dir: Path | None = None
    keys_dir: Path | None = None
    admin_password_hash: str | None = None
    session_secret: str | None = None
    ui_dist: Path | None = None
    runs_dir: Path | None = None
    km_tree: Path | None = None

    def pinned_sha(self) -> str | None:
        """The km sha of the installed tree (``kmpin``'s marker); None where there is none."""
        try:
            raw = ((self.km_tree or Path("/nonexistent")) / ".kmeval-pin.json").read_text(encoding="utf-8")
            sha = json.loads(raw)["sha"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return sha if isinstance(sha, str) else None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = dict(os.environ) if env is None else env

        def p(k: str) -> Path | None:
            v = e.get(k)
            return Path(v) if v else None

        return cls(
            db_path=p("KMEVAL_DB"),
            packs_dir=p("KMEVAL_PACKS"),
            keys_dir=p("KMEVAL_KEYS"),
            admin_password_hash=e.get("KMEVAL_ADMIN_PASSWORD_HASH") or None,
            session_secret=e.get("KMEVAL_SESSION_SECRET") or None,
            ui_dist=p("KMEVAL_UI_DIST"),
            runs_dir=p("KMEVAL_RUNS"),
            km_tree=p("KMEVAL_KM_TREE"),
        )


@dataclass
class InstalledPack:
    manifest: Manifest
    path: Path
    installed_at: float


@dataclass
class PackStore:
    """Packs installed under ``KMEVAL_PACKS/*/MANIFEST.json``, looked up by ``manifest.pack_id`` (not by the
    directory name). Loaded packs are cached until their MANIFEST/items files change."""

    root: Path | None
    _cache: dict[str, tuple[tuple[float, float], Pack]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def installed(self) -> list[InstalledPack]:
        if self.root is None or not self.root.is_dir():
            return []
        out: list[InstalledPack] = []
        for mf in sorted(self.root.glob("*/MANIFEST.json")):
            try:
                m = Manifest.model_validate_json(mf.read_text(encoding="utf-8"))
            except (OSError, ValidationError, ValueError):
                continue  # a half-copied or foreign directory is not an installed pack
            out.append(InstalledPack(m, mf.parent, mf.stat().st_mtime))
        return out

    def find(self, pack_id: str) -> InstalledPack | None:
        return next((p for p in self.installed() if p.manifest.pack_id == pack_id), None)

    def newest(self, suite: str) -> InstalledPack | None:
        # A pilot / known-bad SUBSET (subset-pack) is never the default pack; it is only pinned explicitly
        # (session 139 P6: a freshly cut subset was "newest" and would have been picked for every new run).
        cands = [p for p in self.installed() if p.manifest.suite == suite and not _is_subset(p.manifest)]
        if not cands:
            return None
        return max(cands, key=lambda p: (p.manifest.version, p.installed_at, p.manifest.pack_id))

    def load(self, pack_id: str) -> Pack | None:
        ip = self.find(pack_id)
        if ip is None:
            return None
        items = ip.path / "items.jsonl"
        stamp = (
            (ip.path / "MANIFEST.json").stat().st_mtime,
            items.stat().st_mtime if items.exists() else 0.0,
        )
        with self._lock:
            hit = self._cache.get(pack_id)
            if hit is not None and hit[0] == stamp:
                return hit[1]
        pack = Pack(ip.path)
        with self._lock:
            self._cache[pack_id] = (stamp, pack)
        return pack


@dataclass
class AppState:
    settings: Settings
    signer: SessionSigner
    packs: PackStore
    scorer_factory: ScorerFactory = default_scorer_factory
    preflight_fn: PreflightFn = default_preflight


def state(request: Request) -> AppState:
    return request.app.state.kmeval


def get_conn(request: Request) -> Generator[sqlite3.Connection]:
    st = state(request)
    if st.settings.db_path is None:
        raise HTTPException(503, "KMEVAL_DB is not configured")
    conn = db.connect(st.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def require_auth(request: Request) -> None:
    if not state(request).signer.verify(request.cookies.get(COOKIE)):
        raise HTTPException(401, "login required")


def _is_subset(m: Manifest) -> bool:
    return bool(m.calibration.get("subset_note")) or m.notes.startswith("PILOT subset")
