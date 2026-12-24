"""Plan RUNAWAY R4 — the cut-body CAPTURE lever (a rehearsal instrument; code default ABSENT = off).

``[ocr].capture_cut_bodies_dir`` (km.toml-only: ``[ocr]`` is not an admin-editable prefix). When set,
every FIRST-call cut body — a dots layout cut at ``length``, a km-ocr cut at ``length``, a figure answer
cut at ``length``, and the figure RETRY's cut body — is written as ONE JSON file under that directory:
``{sha256, page, call, route, finish_reason, completion_budget, screen, analyzer, decision, body,
body_sha256}``. The rehearsal points it at its run root's ``local-only/`` (gitignored — the body is
corpus text, never a tracked file).

WHEN: AT THE CUT, once the screen verdict and the DECISION (escalate | fallback | quarantine | refuse |
keep | retry) are known and BEFORE any escalation or retry call — so a page whose escalation then
times out still has its file. File names are DETERMINISTIC (``<sha256>-p<page>-<call>-<budget>.json``),
so a re-ask overwrites rather than duplicates. A file write is not a DB write (the stage transaction is
untouched), and a write failure is LOGGED and never fails the page.

A figure capture's ``keep`` means "parsed and passed the canon SCREEN at the cut" — written inside the call,
BEFORE the figure stage's disposition, so it cannot see the later guards (furniture, chart) or the R-123-3
analyzer withhold (lane W5): join it with ``PageText.figure_calls[path].decision`` before reading "in canon".

OI-1336 (c): which OCR reads are written. Every UNTRUSTWORTHY read, not the first ``length`` cut alone: a loop the engine
stopped (``repetition_detected``), a client-side degeneration hit, and the escalated retry that ran away again (``reason``
= the runaway label). The loops R-147-115 asks about were 8,192-token retries, which the first-cut rule never kept.

THE KEPT TREE (OI-1336 (c)), production's own lever: ``[ocr].keep_cut_bodies`` (strict bool, km.toml-only, code default
off). The same file goes to ``<[paths].derived>/pages/<sha256>/cut-bodies/``, inside the directory of the document's page
images: whatever takes that directory (a removal, by this code or older code; the dev reset) takes the kept pages with it, and
a removal does not refuse, as it still does for the rehearsal directory above. Nothing is written for a document whose page
directory is gone. Corpus plane only, like the lever above. Bounded: nothing is written under :data:`KEEP_MIN_FREE_GIB` of free disk; :func:`prune_kept` (after
every write, and from the OCR worker's housekeeping) deletes files older than :data:`KEEP_MAX_AGE_DAYS`, then the oldest until
at most :data:`KEEP_MAX_FILES` files and :data:`KEEP_MAX_BYTES` bytes are left.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from km.common.config import REPO_ROOT
from km.ingest.pagetext import atomic_write_text

log = logging.getLogger(__name__)

CAPTURE_KEY = "capture_cut_bodies_dir"
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")

KEEP_KEY = "keep_cut_bodies"
#: the kept files' directory inside the document's page directory, ``<[paths].derived>/pages/<sha256>/``
KEEP_SUBDIR = "cut-bodies"
KEEP_MAX_AGE_DAYS = 30
KEEP_MAX_FILES = 2000
KEEP_MAX_BYTES = 256 * 1024 * 1024
#: the runaway copy's own floor (the model client's ``RUNAWAY_CAPTURE_MIN_FREE_GIB``, REVIEW-WA5 R4-3)
KEEP_MIN_FREE_GIB = 20.0
_SHA256 = re.compile(r"[0-9a-f]{64}")


def capture_dir(toml: Mapping[str, Any]) -> Path | None:
    """The configured capture directory, or ``None`` when the lever is absent / empty / not a string
    (a non-string value is LOGGED and ignored — an instrument must never fail a page)."""
    raw = (toml.get("ocr") or {}).get(CAPTURE_KEY)
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        log.warning("[ocr].%s must be a path string, got %r — capture OFF", CAPTURE_KEY, raw)
        return None
    path = Path(raw)
    return path if path.is_absolute() else REPO_ROOT / path


def kept_root(toml: Mapping[str, Any], *, lever: bool = True) -> Path | None:
    """``<[paths].derived>/pages`` (each document keeps in its own directory there) when ``[ocr].keep_cut_bodies`` is true, else None. It is resolved from the same
    ``[paths].derived`` the removal's file step reads, so the two cannot name different trees; a missing or relative
    one, or a non-boolean lever, is logged and keeps nothing (an instrument never fails a page). ``lever=False`` names
    the tree whatever the lever says: files kept before it was switched off still age out."""
    raw = (toml.get("ocr") or {}).get(KEEP_KEY) if lever else True
    if raw is None or raw is False:
        return None
    derived = (toml.get("paths") or {}).get("derived")
    if raw is not True or not isinstance(derived, str) or not Path(derived).is_absolute():
        log.warning(
            "[ocr].%s needs a TOML boolean and an absolute [paths].derived: no page is kept",
            KEEP_KEY,
        )
        return None
    return Path(derived) / "pages"


def _free_bytes(path: Path) -> int:
    """Free bytes on the filesystem of ``path`` (its nearest existing ancestor)."""
    while not path.exists() and path != path.parent:
        path = path.parent
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def _kept_dir(toml: Mapping[str, Any], sha256: str) -> Path | None:
    """The document's kept directory, or None: lever off, a key that is not a document hash, no page directory of the
    document (never made here: it is the removal's and the page images'), or too little free disk."""
    root = kept_root(toml)
    if root is None:
        return None
    doc = root / sha256
    if not _SHA256.fullmatch(sha256) or doc.is_symlink() or not doc.is_dir():
        log.warning("kept cut page: no page directory of a document for this read: nothing is kept")
        return None
    if _free_bytes(root) < KEEP_MIN_FREE_GIB * 1024**3:
        log.warning(
            "kept cut page: under %.0f GiB of free disk: nothing is kept", KEEP_MIN_FREE_GIB
        )
        return None
    kept = doc / KEEP_SUBDIR
    kept.mkdir(mode=0o700, exist_ok=True)
    return kept


def prune_kept(toml: Mapping[str, Any], *, now: float | None = None) -> int:
    """Hold the kept tree to its bounds; return how many files were deleted. Corpus plane only; never raises. Only files
    in a document's ``cut-bodies`` are touched, never a page image, a link, or an entry a removal has set aside."""
    if not _plane_corpus():
        return 0
    try:
        root = kept_root(toml, lever=False)
        if root is None or root.is_symlink() or not root.is_dir():
            return 0
        files: list[tuple[float, int, Path]] = []
        for doc in root.iterdir():
            kept = doc / KEEP_SUBDIR
            if not _SHA256.fullmatch(doc.name) or doc.is_symlink() or kept.is_symlink():
                continue
            try:
                for f in kept.iterdir():
                    st = f.lstat()
                    files.append((st.st_mtime, st.st_size, f))
            except (FileNotFoundError, NotADirectoryError):
                continue  # none kept, or a removal or another worker took them meanwhile
        files.sort(key=lambda t: t[0], reverse=True)  # newest first
        oldest = (time.time() if now is None else now) - KEEP_MAX_AGE_DAYS * 86400
        gone = size = 0
        for i, (mtime, n, f) in enumerate(files):
            size += n
            if mtime >= oldest and i < KEEP_MAX_FILES and size <= KEEP_MAX_BYTES:
                continue
            f.unlink(missing_ok=True)
            gone += 1
            try:
                f.parent.rmdir()  # only an empty directory goes
            except OSError:
                pass
        if gone:
            log.info("kept cut pages: %d file(s) past the age or size bound deleted", gone)
        return gone
    except Exception as exc:  # noqa: BLE001 — housekeeping never fails a page or a worker
        log.warning("kept cut pages: pruning failed (%s)", type(exc).__name__)
        return 0


def _plane_corpus() -> bool:
    """True only on the CORPUS plane (``km.common.db.on_corpus_plane``, the one shared guard; imported lazily, the
    runaway copy's ``_capture_plane_corpus`` precedent in the LLM client). Never raises: an unreadable plane is never the
    corpus plane."""
    try:
        from km.common.db import on_corpus_plane

        return on_corpus_plane()
    except Exception:  # noqa: BLE001 — an unreadable plane is never the corpus plane
        return False


def page_key(image_path: Path) -> tuple[str, str]:
    """``(sha256, page)`` from a production render path ``pages/<sha256>/<NNNN>.png``; any other
    path falls back to (parent dir name, file stem)."""
    image_path = Path(image_path)
    return image_path.parent.name, image_path.stem


def capture_cut_body(
    toml: Mapping[str, Any],
    *,
    sha256: str,
    page: str,
    call: str,
    route: str | None,
    finish_reason: str | None,
    budget: int,
    screen: str | None,
    decision: str,
    body: str,
    analyzer: Mapping[str, Any] | None = None,
    reason: str | None = None,
) -> Path | None:
    """Write one capture file for each lever that is on (the rehearsal directory, the kept tree); return the path (the
    rehearsal one first; ``None`` when both are off or on a write failure, which is logged). Creates NOTHING when both
    are off. ``reason`` is the runaway label of a page read; on a figure answer ``repetition_detected`` (the
    engine stopped a loop; ``finish_reason`` then reads ``length``) or ``length``.

    OI-1188 G1 (owner R-141b-3, R-141b-10; the WA-5 capture guards' pattern, controller D-1696): the FIRST check, before
    the lever is read or any path built — a process (or request) not on the CORPUS plane writes NOTHING
    (``km.common.db.on_corpus_plane``; an unreadable plane fails closed). The lever's directory is absolute and is not
    the personal store's tree, so a personal page's OCR / figure body written there would outlive the store's purge.
    The skip is logged at DEBUG (it runs at every cut on a personal worker, the lever set or not) with no path, sha
    or text."""
    if not _plane_corpus():
        log.debug("cut-body capture: this process is not on the corpus plane: nothing written")
        return None
    root = capture_dir(toml)
    body = body or ""
    name = f"{_UNSAFE.sub('_', sha256)}-p{_UNSAFE.sub('_', page)}-{call}-{int(budget)}.json"
    written: Path | None = None
    # An instrument may NEVER fail the page (branch review MINOR-1): building the record or writing it can raise more
    # than OSError — a lone-surrogate body raises UnicodeEncodeError, a non-JSON-native analyzer mapping TypeError —
    # so every exception is caught, logged by CLASS NAME (never the message: it can quote model text) and dropped.
    for kept in (False, True):
        try:
            folder = _kept_dir(toml, sha256) if kept else root
            if folder is None:
                continue
            record = {
                "sha256": sha256,
                "page": page,
                "call": call,
                "route": route,
                "finish_reason": finish_reason,
                "reason": reason,
                "completion_budget": int(budget),
                "screen": screen,
                "analyzer": dict(analyzer) if analyzer is not None else None,
                "decision": decision,
                "body": body,
                "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            }
            atomic_write_text(folder / name, json.dumps(record, ensure_ascii=False, sort_keys=True))
            written = written or folder / name
        except Exception as exc:  # noqa: BLE001 - a capture failure must never reach the page
            log.warning(
                "cut-body capture failed for %s (%s); page result unchanged",
                name,
                type(exc).__name__,
            )
            continue
        if kept:
            prune_kept(toml)
    return written
