"""sha256-keyed corpus manifest → source_type lookup (OI-66).

The corpus manifest (``eval/real/corpus/manifest.json``) is the curated, rubric-based
source_type classification for the walk corpus. The corpus sits FLAT (no type-dir
staging), so the glob rules in :func:`km.ingest.intake.map_source_type` classify most
of it ``other``/tier-4. This module lets intake key the manifest by **sha256** — the
only safe key: filenames collide across the two corpus roots (one basename exists twice
with different content) and the manifest's absolute ``path`` values break the moment the
corpus is copied or staged. sha256 is already computed by ``stage_raw`` one line before
classification, so the lookup is free and cannot desync from the bytes stored.

Fail-loud policy (deliberate — a silent revert to glob classification is the worse
failure, undetectable until 125 documents are mislabelled and — because
``claims.source_type`` is denormalised at resolve with no re-ingest path — unrepairable):

* a configured-but-unreadable/unparseable manifest path RAISES :class:`ConfigError`;
* a duplicate sha256 in the file RAISES;
* an invalid ``source_type`` value RAISES (never dropped-and-continue — that would let
  the file fall through to glob/ext, the exact branch this prevents).

An UNSET/empty ``[intake].manifest_path`` disables the lookup entirely (returns None,
no filesystem access). An unknown sha (a non-corpus file) returns None silently so the
system keeps ingesting normally; the pre-flight ``km ingest manifest-check`` — not a
runtime failure — enforces corpus coverage.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from km.common.config import SOURCE_TYPES, ConfigError, cfg_value, loaded_toml_dir

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

log = logging.getLogger(__name__)

_VALID_SOURCE_TYPES = frozenset(SOURCE_TYPES)

#: Module-level cache keyed by (resolved path, st_mtime_ns, st_size) -> {sha256:
#: source_type}. Re-reads only when the file's (mtime_ns, size) changes.
_MANIFEST_CACHE: dict[tuple[str, int, int], dict[str, str]] = {}


def load_manifest(path: Path) -> dict[str, str]:
    """Parse the manifest at ``path`` into ``{sha256: source_type}`` (cached).

    Raises :class:`ConfigError` when the file is missing/unparseable, contains a
    duplicate sha256, or carries a source_type outside the km.source_type enum.
    """
    try:
        st = path.stat()
    except OSError as e:
        raise ConfigError(
            f"corpus manifest not found or unreadable: {path} ({e}). "
            "[intake].manifest_path must point at a readable manifest.json, or be empty "
            "to disable manifest-driven classification."
        ) from e

    cache_key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
    cached = _MANIFEST_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"corpus manifest at {path} is not valid JSON: {e}") from e

    table: dict[str, str] = {}
    for entry in data.get("files", []):
        sha = entry.get("sha256")
        source_type = entry.get("source_type")
        if not sha:
            continue
        if source_type not in _VALID_SOURCE_TYPES:
            raise ConfigError(
                f"corpus manifest at {path}: sha {sha} has invalid source_type "
                f"{source_type!r} (not in km.source_type enum {SOURCE_TYPES})."
            )
        if sha in table:
            raise ConfigError(
                f"corpus manifest at {path}: duplicate sha256 {sha} — sha is the dedupe "
                "key and must be unique."
            )
        table[sha] = source_type

    _MANIFEST_CACHE[cache_key] = table
    return table


def _configured_manifest_path(cfg: dict) -> Path | None:
    """Resolve ``[intake].manifest_path`` to an absolute Path, or None when unset.

    Relative paths resolve against the directory of the loaded km.toml (KM_TOML-aware),
    never the process cwd — workers and the CLI run from different directories.
    """
    raw = cfg_value(cfg, "intake.manifest_path", default="")
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = loaded_toml_dir() / p
    return p


def manifest_source_type(cfg: dict, sha256: str) -> str | None:
    """Manifest source_type for ``sha256``, or None.

    None when ``[intake].manifest_path`` is unset/empty (no filesystem access) or the
    sha is absent from a configured manifest. A configured-but-unreadable manifest
    RAISES :class:`ConfigError` (fail-loud).
    """
    path = _configured_manifest_path(cfg)
    if path is None:
        return None
    return load_manifest(path).get(sha256)


def manifest_check(conn: Connection, manifest_path: Path, root: Path | None = None) -> dict:
    """Read-only pre-flight report for ``km ingest manifest-check`` (OI-66 step 9).

    Returns a dict with:

    * ``entry_count`` — manifest rows;
    * ``by_source_type`` — histogram;
    * ``present`` / ``missing`` — corpus files present/absent on disk;
    * ``sha_mismatch`` — present files whose bytes no longer hash to the manifest sha
      (a stale manifest vs an edited corpus — the manifest would then classify the
      WRONG bytes);
    * ``divergent_ingested`` — already-ingested sha whose live ``documents.source_type``
      differs from the manifest's (the UNREPAIRABLE case: ``claims.source_type`` is
      denormalised at resolve, so this cannot be fixed without re-extraction).

    Raises :class:`ConfigError` (via :func:`load_manifest`) on anything that would make
    intake's manifest lookup fail loud mid-run — unreadable/unparseable file, duplicate
    sha256, invalid ``source_type`` — so the pre-flight catches it FIRST.

    ``conn`` is used only to read ``documents.source_type`` by sha (no writes).
    """
    import hashlib

    from sqlalchemy import text as _text

    # Fail-loud validation first: everything that would abort ingest_file must be
    # caught here, at pre-flight time, not on the first corpus file.
    load_manifest(Path(manifest_path))

    data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    files = data.get("files", [])
    table: dict[str, str] = {}
    by_source_type: dict[str, int] = {}
    present: list[str] = []
    missing: list[str] = []
    sha_mismatch: list[dict] = []
    for entry in files:
        sha = entry.get("sha256")
        st = entry.get("source_type")
        if sha:
            table[sha] = st
        by_source_type[st] = by_source_type.get(st, 0) + 1
        p = entry.get("path")
        if p and Path(p).exists():
            present.append(p)
            if sha:
                actual = hashlib.sha256(Path(p).read_bytes()).hexdigest()
                if actual != sha:
                    sha_mismatch.append({"path": p, "manifest": sha, "actual": actual})
        elif p:
            missing.append(p)

    live: dict[str, str] = {}
    if table:
        rows = conn.execute(
            _text(
                "SELECT sha256, source_type::text AS source_type FROM km.documents "
                "WHERE sha256 = ANY(:shas)"
            ),
            {"shas": list(table.keys())},
        ).all()
        live = {r.sha256: r.source_type for r in rows}

    divergent = [
        {"sha256": sha, "live": live[sha], "manifest": table[sha]}
        for sha in table
        if sha in live and live[sha] != table[sha]
    ]

    return {
        "entry_count": len(files),
        "by_source_type": by_source_type,
        "present": present,
        "missing": missing,
        "sha_mismatch": sha_mismatch,
        "divergent_ingested": divergent,
    }
