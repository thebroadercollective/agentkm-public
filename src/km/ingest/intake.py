"""Intake — raw store, dedupe, doc_links, versioning, watcher (Task 5).

FR-I1 with addendum resolutions: M33 (file-stability rule + rename-in
protocol), M8 (versioning via logical-identity key), M19 (deterministic
authority tiers), #10 (doc_links multi-parent provenance).

`ingest_file` is CONNECTION-taking (review P-9): it runs inside the CALLER's
transaction so Task 13's attachment expansion can call it from identify's
commit phase. The engine-taking wrapper `ingest_path` serves CLI/watcher/
upload. The raw-store copy is written (temp + rename + fsync) BEFORE the
documents insert can commit — the artifact always exists by the time the row
is visible. Hash and copy are ONE streaming pass (T5-DA-1): the raw object's
content-addressed name is derived from the sha256 of the bytes actually
stored, so a source mutating mid-ingest can never desync `documents.sha256`
from the stored object.

W11-DEL DEL-5 adds two behaviours, both OFF by lever (`[intake]`, read through `km.graph.contract.levers`):

* `version_hold` (R-147-74; OI-1214): a newer version of a stored document is HELD. It gets its documents row (with the
  marker `HELD_META_KEY` in `meta`), its stored copy and an open 'supersession' review item, and nothing else: no job,
  no `supersedes` pointer, no change of the stored version. A person directs it (`km.removal.versions`). Corpus only: a
  personal store's own version path is unchanged (PLAN-W11DEL CD-9).
* `source_mode = "readonly"` (R-147-72; OI-1213): the watched directory holds source ORIGINALS. The watcher deletes
  nothing there, survives every file, and remembers what it took (`IntakeMemory`).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Protocol

from sqlalchemy import text

from km.common.config import cfg_value, effective_config, load_config
from km.common.jsonl import jsonl_lines
from km.graph.contract.levers import intake_levers
from km.ingest.manifest import manifest_source_type
from km.orchestrator.core import enqueue

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

log = logging.getLogger(__name__)

SYSTEM_ACTOR = "system"

# Pinned extension fallbacks (wave plan / M5): consulted after the glob rules.
_EXT_SOURCE_TYPES = {
    "eml": "email",
    "xlsx": "spreadsheet",
    "xls": "spreadsheet",
    "ods": "spreadsheet",
    "ots": "spreadsheet",
    "fods": "spreadsheet",
    "numbers": "spreadsheet",
    "html": "html",
    "htm": "html",
    # A saved web page IS a web page — reuses the existing enum value, no migration.
    "mhtml": "html",
    "mht": "html",
    # png/jpg/jpeg deliberately absent → _DEFAULT_SOURCE_TYPE ('other', tier 4). A
    # scanned image carries no intrinsic source_type: the same PNG could be a scanned
    # contract or a scanned textbook page. The real value comes from the corpus
    # manifest via `km ingest submit --source-type`, and it must be right on FIRST
    # ingest — a duplicate sha256 no-ops without re-running map_source_type.
}
_DEFAULT_SOURCE_TYPE = "other"
_DEFAULT_TIER = 4

#: `documents.meta` key of a HELD newer version: {"of": <the stored document's id>, "priority": <its identify priority>}.
#: Present = held: no stage works on the row (`km.ingest.identify` skips it) until a person directs it.
HELD_META_KEY = "held_version"

#: The audit action of a shared removal (`km.removal.contract.AUDIT_ACTION_REMOVE`; pinned equal by a test).
_REMOVED_ACTION = "document.remove"

# M33: two scans >= 10 s apart — a hard floor regardless of scan_interval_s.
_MIN_STABLE_SECONDS = 10.0


# ---------------------------------------------------------------------------
# source-type mapping (M19, M5)
# ---------------------------------------------------------------------------


def _glob_match_depth(relpath: str, pattern: str) -> int | None:
    """Shallowest path-segment index at which `pattern` matches, else None."""
    parts = PurePosixPath(relpath).parts
    for i in range(len(parts)):
        if fnmatchcase("/".join(parts[i:]), pattern):
            return i
    return None


def glob_match(relpath: str, pattern: str) -> bool:
    """fnmatch semantics over the posix relpath, anchored at any path segment.

    `contract*/**` matches `contract/x.md`, `contracts-2024/a/b.pdf`, and
    `eval/corpus/docs/contract/x.md` (segment-suffix anchoring), but never a
    bare `contract-notes.md`. Case-sensitive (fnmatchcase — no platform
    normcase surprises).
    """
    return _glob_match_depth(relpath, pattern) is not None


def _tier_for(source_type: str, cfg: dict) -> int:
    tiers = cfg_value(cfg, "authority_tier_by_source_type", default={})
    return int(tiers.get(source_type, _DEFAULT_TIER))


def map_source_type_detailed(relpath: str | None, ext: str, cfg: dict) -> tuple[str, int, str]:
    """(source_type, authority_tier, origin): glob rules, then the pinned extension
    fallbacks, default 'other'. Tier via the M19 map from config key
    `authority_tier_by_source_type` (migration-seeded). ``origin`` records WHICH
    branch classified the file — one of ``{glob, ext, default}`` — so intake can
    persist ``meta.source_type_origin`` (OI-66); the ``explicit``, ``manifest`` and
    ``inherited`` (generated children, D-IMPL-140) origins are stamped by the
    caller, not here.

    Across rules, the match anchored at the SHALLOWEST path segment wins;
    rule order breaks ties only at equal depth (T5-DA-4: with any-segment
    anchoring, plain rule order would let the shipped `contract*/**` rule
    claim `email/contract-drafts/x.md` and silently promote email-tree
    content to authority tier 1)."""
    ext = ext.lstrip(".").lower()
    source_type: str | None = None
    origin = "default"
    if relpath:
        best: tuple[int, int] | None = None  # (segment depth, rule index)
        for idx, rule in enumerate(cfg_value(cfg, "intake.mapping", default=None) or []):
            depth = _glob_match_depth(relpath, rule["match_glob"])
            if depth is not None and (best is None or (depth, idx) < best):
                best = (depth, idx)
                source_type = rule["source_type"]
                origin = "glob"
    if source_type is None:
        source_type = _EXT_SOURCE_TYPES.get(ext)
        if source_type is not None:
            origin = "ext"
    if source_type is None and ext in (
        cfg_value(cfg, "intake.code_extensions", default=None) or []
    ):
        source_type = "code"
        origin = "ext"
    if source_type is None:
        source_type = _DEFAULT_SOURCE_TYPE
        origin = "default"
    return source_type, _tier_for(source_type, cfg), origin


def map_source_type(relpath: str | None, ext: str, cfg: dict) -> tuple[str, int]:
    """(source_type, authority_tier) — the 2-tuple wrapper over
    :func:`map_source_type_detailed` (signature preserved for existing callers/tests)."""
    st, tier, _origin = map_source_type_detailed(relpath, ext, cfg)
    return st, tier


# ---------------------------------------------------------------------------
# raw store
# ---------------------------------------------------------------------------


def stage_raw(src: Path, raw_dir: Path) -> tuple[str, Path]:
    """Stream `src` ONCE into a private temp file under `raw_dir`, hashing
    exactly the bytes written, and fsync the temp. Returns (sha256, temp path).

    Single-pass by construction (T5-DA-1): the content-addressed name is
    later derived from the hash of the bytes actually persisted, so a source
    that mutates mid-ingest (e.g. a stalled transfer resuming after M33's
    stability window, or an unguarded CLI/upload submit of a file still being
    written) can never produce a raw object whose sha256 differs from its
    name or from `documents.sha256`.
    """
    raw_dir.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    tmp = raw_dir / f".ingest.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with src.open("rb") as inp, tmp.open("wb") as out:
            while chunk := inp.read(1 << 20):
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return h.hexdigest(), tmp


def finalize_raw(tmp: Path, raw_dir: Path, sha: str, ext: str) -> Path:
    """Move a staged temp (whose content hashes to `sha`) into
    `raw/<sha[0:2]>/<sha>.<ext>` atomically (os.replace) and fsync the
    directory. Idempotent: an existing raw object (immutable,
    content-addressed) wins and the temp is discarded."""
    dest_dir = raw_dir / sha[:2]
    dest = dest_dir / (f"{sha}.{ext}" if ext else sha)
    try:
        if dest.exists():
            return dest
        dest_dir.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    dirfd = os.open(dest_dir, os.O_DIRECTORY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)
    return dest


# ---------------------------------------------------------------------------
# ingest
# ---------------------------------------------------------------------------


def _audit(conn: Connection, actor: str, action: str, ref: dict) -> None:
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref)"
            " VALUES (:actor, :action, CAST(:ref AS jsonb))"
        ),
        {"actor": actor, "action": action, "ref": json.dumps(ref, default=str)},
    )


def _file_version_item(conn: Connection, *, new: uuid.UUID, old: uuid.UUID) -> None:
    """The 'supersession' review item of a newer version: a person decides."""
    conn.execute(
        text(
            "INSERT INTO km.review_items (kind, ref) VALUES ('supersession', CAST(:ref AS jsonb))"
        ),
        {"ref": json.dumps({"new": str(new), "old": str(old)})},
    )


def _insert_doc_link(
    conn: Connection,
    parent_doc_id: uuid.UUID,
    child_doc_id: uuid.UUID,
    link_kind: str,
    meta: dict | None,
) -> None:
    """ON CONFLICT DO NOTHING against the (parent, child, kind) PK — retry-safe
    (D-IMPL-5: identical attachments on the same parent collapse to one row)."""
    conn.execute(
        text(
            "INSERT INTO km.doc_links (parent_doc_id, child_doc_id, link_kind, meta)"
            " VALUES (:p, :c, :k, CAST(:m AS jsonb)) ON CONFLICT DO NOTHING"
        ),
        {"p": parent_doc_id, "c": child_doc_id, "k": link_kind, "m": json.dumps(meta or {})},
    )


def _append_aka(
    conn: Connection, doc_id: uuid.UUID, filename: str, intake_relpath: str | None
) -> None:
    """Append an alternate-name entry to documents.meta['aka'] (deduped) so
    every duplicate re-arrival keeps its provenance, not just the first one
    the self doc_links row can hold (T5-DA-3, addendum #10)."""
    entry = json.dumps([{"filename": filename, "intake_relpath": intake_relpath}])
    conn.execute(
        text(
            "UPDATE km.documents SET meta = jsonb_set(coalesce(meta, '{}'::jsonb), '{aka}',"
            " coalesce(meta->'aka', '[]'::jsonb) || CAST(:e AS jsonb))"
            " WHERE doc_id = :d AND NOT coalesce(meta->'aka', '[]'::jsonb) @> CAST(:e AS jsonb)"
        ),
        {"e": entry, "d": doc_id},
    )


def _effective_cfg(conn: Connection, personal: bool) -> dict:
    """The effective configuration. On the personal plane ``km.config`` is read from the CORPUS (the read
    allowlist; the personal database's copy is global-empty), never through the caller's personal connection."""
    if not personal:
        return effective_config(conn, load_config().toml)
    from km.common.db import get_corpus_engine

    with get_corpus_engine().connect() as corpus:
        return effective_config(corpus, load_config().toml)


def _personal_raw_dir(conn: Connection, cfg: dict, raw_dir: Path | None) -> Path:
    """PUS-T2.5: a personal file is written under its OWN store's raw tree (the store of the caller's scoped
    transaction), never the corpus raw tree. A ``raw_dir`` that is not that tree is refused."""
    from km.pus import files
    from km.pus.settings import personal_settings

    own = files.store_paths(personal_settings(cfg).root, files.scoped_store(conn)).raw
    if raw_dir is not None and Path(raw_dir).resolve() != own.resolve():
        raise ValueError("a personal file is written under its own store's raw tree only")
    return own


def _version_head(conn: Connection, doc_id: uuid.UUID) -> uuid.UUID | None:
    """The newest version of `doc_id`: the end of the kept-beside chain (`version_kept_of` names the newer version).
    The row is locked FOR KEY SHARE, so a removal of it that is under way is waited for; None when it is gone."""
    seen: set[uuid.UUID] = set()
    at = doc_id
    while True:
        seen.add(at)
        row = conn.execute(
            text("SELECT version_kept_of FROM km.documents WHERE doc_id = :d FOR KEY SHARE"),
            {"d": at},
        ).one_or_none()
        if row is None:
            return None
        if row[0] is None or row[0] in seen:
            return at
        at = row[0]


def _path_predecessor(conn: Connection, intake_relpath: str) -> uuid.UUID | None:
    """The newest document of this intake path (M8). A held version is none: nothing has directed it yet."""
    return conn.execute(
        text(
            "SELECT doc_id FROM km.documents"
            " WHERE meta->>'intake_relpath' = :rel AND status <> 'superseded'"
            " AND NOT meta ? :held"
            " ORDER BY ingested_at DESC, doc_id LIMIT 1"
        ),
        {"rel": intake_relpath, "held": HELD_META_KEY},
    ).scalar_one_or_none()


def _held_against(
    conn: Connection,
    *,
    new_version_of: uuid.UUID | None,
    intake_relpath: str | None,
    path_doc: uuid.UUID | None,
) -> uuid.UUID | None:
    """Under the hold: the stored document this file is a newer version of, or None (a new document).

    The answer is the newest KEPT version. A directed replacement that is committing meanwhile is waited for and the
    path is read again, so a file is never held against a version that is already gone while its successor stands.
    `path_doc`, the document the watcher took from this path before, answers when no stored document claims the path:
    a changed file at a known path is a newer version even after that document was removed (nothing is then replaced,
    but a person decides whether it comes in)."""
    if new_version_of is not None:
        held = conn.execute(
            text("SELECT meta ? :held FROM km.documents WHERE doc_id = :d"),
            {"d": new_version_of, "held": HELD_META_KEY},
        ).scalar_one_or_none()
        if held:
            raise ValueError(
                f"new_version_of names a held version {new_version_of}: direct it first"
            )
        head = _version_head(conn, new_version_of)
        if head is None:  # removed since the caller named it
            raise ValueError(f"new_version_of references unknown document {new_version_of}")
        return head
    if intake_relpath is None:
        return None
    for _ in range(8):
        found = _path_predecessor(conn, intake_relpath)
        if found is None:
            break
        head = _version_head(conn, found)
        if head is not None:
            return head
    if path_doc is None:
        # the stored version is gone while a newer one of this path still waits: this one waits beside it
        path_doc = conn.execute(
            text(
                "SELECT CAST(meta -> :held ->> 'of' AS uuid) FROM km.documents"
                " WHERE meta->>'intake_relpath' = :rel AND meta ? :held ORDER BY ingested_at DESC, doc_id LIMIT 1"
            ),
            {"rel": intake_relpath, "held": HELD_META_KEY},
        ).scalar_one_or_none()
    if path_doc is None:
        return None
    return _version_head(conn, path_doc) or path_doc


def _removed_before(conn: Connection, sha: str) -> bool:
    """Was a document with these bytes removed (or replaced) by a person? Read under intake's lock on the sha, which a
    removal holds until it commits."""
    return (
        conn.execute(
            text("SELECT 1 FROM km.audit_log WHERE action = :a AND ref ->> 'sha256' = :s LIMIT 1"),
            {"a": _REMOVED_ACTION, "s": sha},
        ).first()
        is not None
    )


def ingest_file(
    conn: Connection,
    path: Path | str,
    *,
    source_type: str | None = None,
    source_type_origin: str = "explicit",
    priority: int = 5,
    new_version_of: uuid.UUID | None = None,
    intake_relpath: str | None = None,
    classify_relpath: str | None = None,
    parent_link: tuple[uuid.UUID, str, dict] | None = None,
    cfg: dict | None = None,
    raw_dir: Path | None = None,
    skip_removed: bool = False,
    path_doc: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """Single intake entry point; runs inside the CALLER's transaction (P-9).

    Duplicate sha256 → no new row and no jobs, but the `doc_links` row is
    still recorded when `parent_link` is given (#10), or a self 'duplicate'
    link plus a `meta.aka` entry when a watcher re-arrival carries a
    different filename (every alternate name is kept — T5-DA-3). Fresh file →
    raw-store copy, documents row (status 'intake'), M8 version handling, and
    the `identify` job — all in the one transaction.

    `intake_relpath` is the M8 logical-identity key and MUST only be passed
    for paths genuinely relative to the intake dir; `classify_relpath` feeds
    mapping rules only (stored as `meta.submit_path`, never version
    detection) for CLI/upload submits from elsewhere (T5-DA-2).

    With `[intake].version_hold` on, a newer version is HELD instead (module docstring).

    `skip_removed` and `path_doc` are the read-only watcher's (nobody else passes them): a file whose bytes belong to
    a REMOVED document is not taken again by machine (None is returned, nothing is written); `path_doc` is the document
    it took from this path before (`_held_against`).

    `cfg`/`raw_dir` are optional overrides (tests, watcher); by default the
    effective config (config-table merge) and km.toml paths are used.
    """
    path = Path(path)
    from km.common.db import current_plane

    personal = current_plane() == "personal"
    if cfg is None:
        cfg = _effective_cfg(conn, personal)
    if personal:
        raw_dir = _personal_raw_dir(conn, cfg, raw_dir)
    elif raw_dir is None:
        raw_dir = Path(cfg_value(cfg, "paths.raw", default=None) or load_config().paths["raw"])

    ext = path.suffix.lstrip(".").lower()
    filename = path.name

    # ONE streaming pass computes the hash of the exact bytes staged for the
    # raw store (T5-DA-1); the temp is discarded on every non-fresh path.
    sha, staged = stage_raw(path, raw_dir)
    try:
        # Serialize same-content races on a sha-derived advisory lock: two
        # transactions ingesting the same NEW content would otherwise both
        # pass the dedupe SELECT and the loser would hit the sha256 UNIQUE
        # IntegrityError (T5-DA-5). Transaction-scoped — released at
        # commit/rollback of the caller's transaction.
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:sha))"), {"sha": sha})

        existing = conn.execute(
            text("SELECT doc_id, filename FROM km.documents WHERE sha256 = :sha"), {"sha": sha}
        ).one_or_none()
        if existing is not None:
            if parent_link is not None:
                parent_id, link_kind, meta = parent_link
                _insert_doc_link(conn, parent_id, existing.doc_id, link_kind, meta)
            elif filename != existing.filename:
                # Watcher re-arrival under a different name: keep the
                # provenance as a self doc_links row (only one document
                # exists — #10) AND accumulate the alternate name in
                # meta.aka — the self-link's (parent, child, kind) PK can
                # hold only the FIRST alternate (T5-DA-3).
                _insert_doc_link(
                    conn,
                    existing.doc_id,
                    existing.doc_id,
                    "duplicate",
                    {"filename": filename, "intake_relpath": intake_relpath},
                )
                _append_aka(conn, existing.doc_id, filename, intake_relpath)
            if personal:
                # PUS-P2-H2: the personal variant names ids only (no filename, no relpath, no hash)
                log.info("duplicate (personal store) → existing doc %s", existing.doc_id)
            else:
                log.info(
                    "duplicate sha256 %s (%s) → existing doc %s",
                    sha[:12],
                    filename,
                    existing.doc_id,
                )
            return existing.doc_id

        if skip_removed and _removed_before(conn, sha):
            return None

        # Raw store BEFORE the insert — the caller's commit can only ever
        # expose a documents row whose raw artifact is already durable.
        finalize_raw(staged, raw_dir, sha, ext)
    finally:
        staged.unlink(missing_ok=True)

    # Source-type precedence (OI-66): explicit arg > sha256-keyed manifest > glob/ext/
    # default. The manifest lookup sits AFTER the duplicate-sha short-circuit (a dup
    # returned early above) and BEFORE the documents INSERT; keying by `sha` — already
    # the content-addressed name of the stored bytes — makes it free and desync-proof.
    # A configured-but-unreadable manifest RAISES here (fail-loud, by design).
    if source_type is not None:
        # ``source_type_origin`` is honoured only alongside an explicit type —
        # 'inherited' when a generated child takes its parent's resolved type
        # (OI-66 / D-IMPL-140); every other caller keeps the 'explicit' default.
        tier = _tier_for(source_type, cfg)
    elif source_type_origin != "explicit":
        # Fail loud rather than stamp an audit-trail lie: a caller-supplied
        # origin is meaningless when the type is resolved by manifest/glob/ext.
        raise ValueError("source_type_origin requires an explicit source_type")
    else:
        manifest_st = manifest_source_type(cfg, sha)
        if manifest_st is not None:
            source_type = manifest_st
            source_type_origin = "manifest"
            tier = _tier_for(source_type, cfg)
        else:
            source_type, tier, source_type_origin = map_source_type_detailed(
                intake_relpath or classify_relpath or filename, ext, cfg
            )

    # M8 versioning: logical identity = same intake_relpath, or an explicit
    # new-version-of target; with a differing sha (guaranteed here — duplicate
    # hashes short-circuited above).
    predecessor: uuid.UUID | None = None
    held_against: uuid.UUID | None = None
    exact_match = False
    hold = not personal and intake_levers(cfg).version_hold
    if new_version_of is not None:
        pred = conn.execute(
            text("SELECT doc_id, filename, meta FROM km.documents WHERE doc_id = :d"),
            {"d": new_version_of},
        ).one_or_none()
        if pred is None:
            raise ValueError(f"new_version_of references unknown document {new_version_of}")
        predecessor = pred.doc_id
        pred_relpath = (pred.meta or {}).get("intake_relpath")
        exact_match = (
            intake_relpath is not None and pred_relpath == intake_relpath
        ) or pred.filename == filename
    elif intake_relpath is not None:
        predecessor = _path_predecessor(conn, intake_relpath)
        exact_match = predecessor is not None
    if hold:
        # R-147-74: no replacement by machine, an exact match included
        held_against = _held_against(
            conn, new_version_of=new_version_of, intake_relpath=intake_relpath, path_doc=path_doc
        )
        predecessor = None

    meta: dict = {"source_type_origin": source_type_origin}
    if intake_relpath is not None:
        meta["intake_relpath"] = intake_relpath
    elif classify_relpath is not None:
        # Classification provenance only — deliberately NOT intake_relpath,
        # which is the M8 identity key (T5-DA-2).
        meta["submit_path"] = classify_relpath
    if held_against is not None:
        meta[HELD_META_KEY] = {"of": str(held_against), "priority": priority}

    doc_id = conn.execute(
        text(
            "INSERT INTO km.documents"
            " (sha256, filename, ext, source_type, authority_tier, status, supersedes, meta)"
            " VALUES (:sha, :fn, :ext, CAST(:st AS km.source_type), :tier, 'intake', :sup,"
            " CAST(:meta AS jsonb)) RETURNING doc_id"
        ),
        {
            "sha": sha,
            "fn": filename,
            "ext": ext,
            "st": source_type,
            "tier": tier,
            "sup": predecessor,
            "meta": json.dumps(meta),
        },
    ).scalar_one()

    if parent_link is not None:
        parent_id, link_kind, link_meta = parent_link
        _insert_doc_link(conn, parent_id, doc_id, link_kind, link_meta)

    if held_against is not None:
        _file_version_item(conn, new=doc_id, old=held_against)
        log.info("intake: newer version %s of document %s held for a person", doc_id, held_against)
        return doc_id  # nothing is enqueued: km.removal.versions does that when a person directs it

    if predecessor is not None:
        if exact_match:
            # Auto-supersede on exact filename/path match (M8), audit-logged.
            conn.execute(
                text(
                    "UPDATE km.documents SET status = 'superseded'"
                    " WHERE doc_id = :d AND status <> 'rejected'"
                ),
                {"d": predecessor},
            )
            # C-7 (DESIGN-CONTRADICT-RETURN r1.2): the older version's facts leave the candidates now; the new version's
            # chain compares only its own subjects, so the older one's are queued (nothing while the conflict plane's acts
            # are off, and nothing on a personal store, C-0)
            from km.graph.conflicts import recheck

            recheck.subjects_where(
                conn,
                "SELECT DISTINCT entity_id FROM km.claims WHERE doc_id = :d",
                {"d": predecessor},
                nonce=f"supersede-{predecessor}-{doc_id}",
            )
            _audit(
                conn,
                SYSTEM_ACTOR,
                "supersede",
                # PUS-P2-H2: a personal audit reference carries ids only
                {"new": doc_id, "old": predecessor}
                if personal
                else {"new": doc_id, "old": predecessor, "intake_relpath": intake_relpath},
            )
        else:
            # Non-exact logical identity: humans adjudicate the status flip.
            _file_version_item(conn, new=doc_id, old=predecessor)

    enqueue(conn, "identify", doc_id=doc_id, payload={}, priority=priority)
    return doc_id


def ingest_path(
    engine: Engine,
    path: Path | str,
    *,
    source_type: str | None = None,
    priority: int = 5,
    new_version_of: uuid.UUID | None = None,
    intake_relpath: str | None = None,
    classify_relpath: str | None = None,
    parent_link: tuple[uuid.UUID, str, dict] | None = None,
    cfg: dict | None = None,
    raw_dir: Path | None = None,
    skip_removed: bool = False,
    path_doc: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """Engine-taking wrapper around `ingest_file` (CLI / watcher / upload)."""
    with engine.begin() as conn:
        return ingest_file(
            conn,
            path,
            source_type=source_type,
            priority=priority,
            new_version_of=new_version_of,
            intake_relpath=intake_relpath,
            classify_relpath=classify_relpath,
            parent_link=parent_link,
            cfg=cfg,
            raw_dir=raw_dir,
            skip_removed=skip_removed,
            path_doc=path_doc,
        )


# ---------------------------------------------------------------------------
# the read-only watcher's memory (OI-1213; OQ-W1 unanswered: form (b), a file)
# ---------------------------------------------------------------------------


class IntakeMemory(Protocol):
    """THE SEAM of OQ-W1: what the read-only watcher remembers of the files it has dealt with. Built as (b), a file
    under the system's own tree (:class:`FileMemory`); (a), one added table, is another class with these three methods
    and one line changed in :func:`open_memory`."""

    def known(self, relpath: str, size: int, mtime_ns: int) -> bool:
        """Was the file at this path dealt with as it stands (same size, same modification time)?"""
        ...

    def doc_of(self, relpath: str) -> uuid.UUID | None:
        """The document last taken from this path (it may have been removed since)."""
        ...

    def record(
        self, relpath: str, size: int, mtime_ns: int, doc_id: uuid.UUID | None = None
    ) -> None:
        """The file at this path is dealt with; `doc_id` None keeps the document known before. Durable on return."""
        ...


#: Beside the stored copies: `deploy/backup.sh` copies it and `deploy/reset-dev.sh` clears it with them.
_MEMORY_DIR = ".intake-memory"
_MEMORY_FILE = "taken.jsonl"
#: One audit row per memory made: the database's own word on which file is its memory.
_MEMORY_ACTION = "intake.memory"
_LOST = "; nothing was read. See km.ingest.intake.renew_memory (a person's act)"


def _path_key(relpath: str) -> str:
    """A path as the memory holds it: its hash, so the file names no source document."""
    return hashlib.sha256(os.fsencode(relpath)).hexdigest()


@dataclass
class FileMemory:
    """OQ-W1 (b): an append-only file, one line per file dealt with, flushed to disk line by line.

    It REFUSES to open (RuntimeError: the unit fails, visibly) when it cannot be trusted: the file is gone while the
    database says one was made, it is another database's (or from before a reset), it is damaged, or another watcher
    holds it. What it remembers is not what keeps a removed document out: that is decided by the file's bytes against
    the removal's audit rows (`_removed_before`), so renewing a lost memory takes nothing back in."""

    path: Path
    _out: IO[bytes]
    _lock: IO[bytes]
    _taken: dict[str, tuple[int, int, uuid.UUID | None]] = field(default_factory=dict)

    @classmethod
    def open(cls, engine: Engine, raw_dir: Path) -> FileMemory:
        home = _memory_home(raw_dir)
        lock = _memory_lock(home)
        try:
            path = home / _MEMORY_FILE
            with engine.connect() as conn:
                known = conn.execute(
                    text(
                        "SELECT ref ->> 'memory' FROM km.audit_log WHERE action = :a ORDER BY id DESC LIMIT 1"
                    ),
                    {"a": _MEMORY_ACTION},
                ).scalar_one_or_none()
            if path.exists():
                ident, taken, good = _read_memory(path)
                if known is None and not taken:
                    # a first start that was killed before its audit row
                    _make_memory(engine, path, actor=SYSTEM_ACTOR)
                    taken, good = {}, path.stat().st_size
                elif known != ident:
                    raise RuntimeError("the intake memory is not this database's" + _LOST)
            elif known is not None:
                raise RuntimeError("the intake memory is gone" + _LOST)
            else:
                _make_memory(engine, path, actor=SYSTEM_ACTOR)
                taken, good = {}, path.stat().st_size
            out = path.open("r+b")
            out.truncate(good)  # a line a killed watcher left half written
            out.seek(good)
        except BaseException:
            lock.close()
            raise
        return cls(path=path, _out=out, _lock=lock, _taken=taken)

    def known(self, relpath: str, size: int, mtime_ns: int) -> bool:
        was = self._taken.get(_path_key(relpath))
        return was is not None and was[:2] == (size, mtime_ns)

    def doc_of(self, relpath: str) -> uuid.UUID | None:
        was = self._taken.get(_path_key(relpath))
        return was[2] if was is not None else None

    def record(
        self, relpath: str, size: int, mtime_ns: int, doc_id: uuid.UUID | None = None
    ) -> None:
        doc = doc_id if doc_id is not None else self.doc_of(relpath)
        row = [_path_key(relpath), size, mtime_ns, str(doc) if doc is not None else None]
        at = self._out.tell()
        try:
            self._out.write(json.dumps(row).encode() + b"\n")
            self._out.flush()
            os.fsync(self._out.fileno())
        except OSError:  # a full disk: no half line stays in front of the next one
            self._out.seek(at)
            self._out.truncate(at)
            raise
        self._taken[row[0]] = (size, mtime_ns, doc)

    def __enter__(self) -> FileMemory:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._out.close()
        self._lock.close()


def _memory_home(raw_dir: Path) -> Path:
    """The memory's directory. It lies in the CORPUS's tree, which no personal store's purge reaches: the personal plane
    is refused before anything is made (the watcher is the corpus's alone)."""
    from km.common.db import on_corpus_plane

    if not on_corpus_plane():
        raise RuntimeError(
            "the intake memory is the corpus watcher's: refused on the personal plane"
        )
    home = raw_dir / _MEMORY_DIR
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home


def _memory_lock(home: Path) -> IO[bytes]:
    lock = (home / "lock").open("wb")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise RuntimeError("another intake watcher holds the intake memory") from None
    return lock


def _make_memory(engine: Engine, path: Path, *, actor: str) -> str:
    """A new, empty memory and the audit row that names it. The file first: without its row it is made again."""
    ident = uuid.uuid4().hex
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("wb") as out:
        out.write(json.dumps({"memory": ident}).encode() + b"\n")
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)
    dirfd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)
    with engine.begin() as conn:
        _audit(conn, actor, _MEMORY_ACTION, {"memory": ident})
    return ident


def _read_memory(path: Path) -> tuple[str, dict[str, tuple[int, int, uuid.UUID | None]], int]:
    """`(its id, what it remembers, the length of its whole lines)`; RuntimeError when a whole line is damaged."""
    data = path.read_bytes()
    good = data.rfind(b"\n") + 1
    taken: dict[str, tuple[int, int, uuid.UUID | None]] = {}
    try:
        head, *rows = jsonl_lines(data[:good].decode())
        ident = json.loads(head)["memory"]
        for line in rows:
            key, size, mtime_ns, doc = json.loads(line)
            taken[key] = (int(size), int(mtime_ns), uuid.UUID(doc) if doc else None)
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("the intake memory is damaged" + _LOST) from None
    return str(ident), taken, good


def _raw_dir_of(cfg: dict) -> Path:
    return Path(cfg_value(cfg, "paths.raw", default=None) or load_config().paths["raw"])


def open_memory(engine: Engine, cfg: dict) -> FileMemory:
    """The read-only watcher's memory (OQ-W1's answer (a) changes this function)."""
    return FileMemory.open(engine, _raw_dir_of(cfg))


def renew_memory(engine: Engine, cfg: dict, *, actor: str) -> str:
    """A PERSON'S act after :class:`FileMemory` refused to open: the old file, if any, is set aside (never deleted) and
    a new, empty one is made and audited. The next scan looks at every file once more: a stored document's is
    recognised by its bytes, a removed document's is not taken again. Returns the new memory's id."""
    if not actor.strip() or actor.split(":")[0] == SYSTEM_ACTOR:
        raise ValueError("renewing the intake memory is a person's act")
    home = _memory_home(_raw_dir_of(cfg))
    lock = _memory_lock(home)
    try:
        path = home / _MEMORY_FILE
        if path.exists():
            path.rename(path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.old"))
        return _make_memory(engine, path, actor=actor)
    finally:
        lock.close()


# ---------------------------------------------------------------------------
# watcher (M33)
# ---------------------------------------------------------------------------

#: Read-only mode: a file that cannot be taken is tried again after this long, doubling up to the cap (or at once when
#: it changes).
_RETRY_FIRST_S = 60.0
_RETRY_MAX_S = 3600.0


def _accepted_extensions(cfg: dict) -> set[str]:
    accepted = cfg_value(cfg, "intake.accepted_extensions", default=None) or []
    code = cfg_value(cfg, "intake.code_extensions", default=None) or []
    return {e.lstrip(".").lower() for e in [*accepted, *code]}


def scan_intake_once(
    engine: Engine, cfg: dict, state: dict, *, now: float | None = None
) -> list[uuid.UUID]:
    """One watcher pass over the intake dir. Returns ingested doc_ids.

    M33 eligibility: (size, mtime) unchanged across two scans >= 10 s apart,
    OR the file appeared after a SAME-NAME, SAME-SIZE entry was seen in
    `intake/.staging/` on the previous scan (rename-in protocol — eligible on
    first sighting; the size correlation stops a different, still-copying
    file with a coincidental basename from bypassing the stability rule —
    T5-DA-6). Any path with a dot-prefixed component is skipped (dotfiles,
    `.staging/`, hidden sync-tool temp trees like `x/.syncing/` — T5-DA-6).
    The source file is removed only after the raw-store fsync and the ingest
    transaction commit.

    `state` is watcher-private mutable memory between scans:
      {"seen": {relpath: {"size", "mtime", "at"}}, "staging": {name: size}}.
    `now` is injectable for tests (defaults to time.time()).

    With `[intake].source_mode = "readonly"` the directory holds source originals (R-147-72): nothing in it is
    removed, a file or directory that cannot be read is passed over, and `state["memory"]` (opened on first use)
    says which files were dealt with.
    """
    if intake_levers(cfg).source_mode == "readonly" and state.get("memory") is None:
        state["memory"] = open_memory(engine, cfg)
    memory: IntakeMemory | None = state.get("memory")
    failed: dict[str, dict] = state.setdefault("failed", {})
    t = time.time() if now is None else now
    intake_dir = Path(cfg_value(cfg, "paths.intake", default="/srv/km/intake"))
    stable_s = max(_MIN_STABLE_SECONDS, float(cfg_value(cfg, "intake.scan_interval_s", default=10)))
    accepted = _accepted_extensions(cfg)
    seen: dict[str, dict] = state.setdefault("seen", {})
    staging_prev: dict[str, int] = state.get("staging") or {}

    staging_dir = intake_dir / ".staging"
    staging_now: dict[str, int] = {}
    if staging_dir.is_dir():
        for sp in staging_dir.iterdir():
            try:
                if sp.is_file():
                    staging_now[sp.name] = sp.stat().st_size
            except OSError:
                continue

    eligible: list[tuple[Path, str]] = []
    present: set[str] = set()
    if intake_dir.is_dir():
        for p in sorted(intake_dir.rglob("*")):
            try:
                if not p.is_file():
                    continue
            except OSError:
                if memory is None:
                    raise
                continue
            rel_parts = p.relative_to(intake_dir).parts
            if any(part.startswith(".") for part in rel_parts):
                continue  # dotfiles, .staging/, hidden sync-temp dirs (T5-DA-6)
            rel = "/".join(rel_parts)
            if p.suffix.lstrip(".").lower() not in accepted:
                continue
            present.add(rel)
            try:
                st = p.stat()
            except OSError:
                continue
            if memory is not None:
                if memory.known(rel, st.st_size, st.st_mtime_ns):
                    seen.pop(rel, None)
                    continue
                bad = failed.get(rel)
                if bad is not None and bad["file"] == (st.st_size, st.st_mtime_ns):
                    if t < bad["until"]:
                        continue
                elif bad is not None:
                    del failed[rel]
            prev = seen.get(rel)
            if (
                prev is not None
                and prev["size"] == st.st_size
                and prev["mtime"] == st.st_mtime
                and t - prev["at"] >= stable_s
            ):
                eligible.append((p, rel))
            elif prev is None and staging_prev.get(p.name) == st.st_size:
                # Renamed in from .staging (single scan): same basename AND
                # same size as the staged entry (T5-DA-6).
                eligible.append((p, rel))
            elif prev is None or prev["size"] != st.st_size or prev["mtime"] != st.st_mtime:
                seen[rel] = {"size": st.st_size, "mtime": st.st_mtime, "at": t}
            # else: unchanged but not yet stable long enough — keep original "at".

    for gone in [rel for rel in seen if rel not in present]:
        del seen[gone]
    for gone in [rel for rel in failed if rel not in present]:
        del failed[gone]
    state["staging"] = staging_now

    doc_ids: list[uuid.UUID] = []
    for p, rel in eligible:
        if memory is not None:
            doc_id = _take_readonly(engine, cfg, memory, p, rel, failed, t)
            if rel not in failed:
                seen.pop(rel, None)
            if doc_id is not None:
                doc_ids.append(doc_id)
            continue
        try:
            doc_id = ingest_path(engine, p, intake_relpath=rel, cfg=cfg)
        except Exception:
            log.exception("intake watcher: failed to ingest %s", p)
            continue
        # Source removed only after raw-store fsync + txn commit (M33).
        p.unlink(missing_ok=True)
        seen.pop(rel, None)
        if doc_id is not None:
            doc_ids.append(doc_id)
    return doc_ids


def _take_readonly(
    engine: Engine,
    cfg: dict,
    memory: IntakeMemory,
    p: Path,
    rel: str,
    failed: dict[str, dict],
    t: float,
) -> uuid.UUID | None:
    """Take one file of a read-only source and remember it; a failure is logged, kept in `failed` and tried again later.
    Never raises: one file does not end the watcher. The file is only ever opened for reading."""
    size = mtime_ns = -1
    try:
        st = (
            p.stat()
        )  # BEFORE the bytes are read: a later change is another modification time, looked at again
        size, mtime_ns = st.st_size, st.st_mtime_ns
        doc_id = ingest_path(
            engine,
            p,
            intake_relpath=rel,
            cfg=cfg,
            skip_removed=True,
            path_doc=memory.doc_of(rel),
        )
        memory.record(rel, size, mtime_ns, doc_id)
    except Exception:
        log.exception("intake watcher: failed to take %s (source left as it is)", p)
        wait = min(_RETRY_MAX_S, 2 * failed[rel]["wait"]) if rel in failed else _RETRY_FIRST_S
        failed[rel] = {"file": (size, mtime_ns), "wait": wait, "until": t + wait}
        return None
    failed.pop(rel, None)
    if doc_id is None:
        log.info("intake watcher: %s holds a removed document's bytes: not taken again", p)
    return doc_id


def watch(engine: Engine, cfg: dict, *, once: bool = False) -> None:
    """Poll loop over `scan_intake_once` at `intake.scan_interval_s` (M33).

    Read-only mode: the memory is opened before the first scan, and one that cannot be trusted ends the watcher there
    (the unit fails, visibly); after that no scan ends it."""
    interval = float(cfg_value(cfg, "intake.scan_interval_s", default=10))
    state: dict = {}
    if intake_levers(cfg).source_mode == "readonly":
        with open_memory(engine, cfg) as memory:
            state["memory"] = memory
            while True:
                try:
                    docs = scan_intake_once(engine, cfg, state)
                except Exception:
                    log.exception("intake watcher: the scan failed; the next one follows")
                    docs = []
                for d in docs:
                    log.info("intake watcher: ingested %s", d)
                if once:
                    return
                time.sleep(interval)
    while True:
        docs = scan_intake_once(engine, cfg, state)
        for d in docs:
            log.info("intake watcher: ingested %s", d)
        if once:
            return
        time.sleep(interval)
