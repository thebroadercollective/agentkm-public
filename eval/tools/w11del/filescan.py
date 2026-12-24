"""The file reads of the OI-1148 card (R-147-72, R-147-73; PLAN-W11DEL r0 D-03, D-14; D-2167 (2)).

Three trees: the SOURCE ORIGINALS (never written by a removal), the system's RAW tree (its own content-addressed
intake copy: deleted with the record) and its DERIVED tree (every per-document entry deleted, the runaway captures
whose record names the document included). The reads open files for READING only and never write under any of the
three roots; a manifest holds paths, sizes, times and hashes, so it is a local-only artefact (file names can be corpus
text; LANE.09). A capture file is opened to read the ONE key that names its document; its body is never kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat as stat_mod
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from w11del import NOREAD, PASS
from w11del.model import Result, count_result

#: manifest entry: [kind, size, mtime_ns, mode, sha256 or link target or ""]
KINDS = ("file", "dir", "link", "special", "unreadable")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def entry_of(p: Path, *, hashes: bool) -> list[Any]:
    """One path as a manifest entry. A link is never followed; a FIFO, socket or device is never opened (kind
    ``special``); a file that cannot be read is recorded as ``unreadable``, never raised."""
    st = p.lstat()
    if stat_mod.S_ISLNK(st.st_mode):
        return ["link", 0, st.st_mtime_ns, st.st_mode, os.readlink(p)]
    if stat_mod.S_ISDIR(st.st_mode):
        return ["dir", 0, 0, st.st_mode, ""]
    if not stat_mod.S_ISREG(st.st_mode):
        return ["special", 0, st.st_mtime_ns, st.st_mode, ""]
    if not hashes:
        return ["file", st.st_size, st.st_mtime_ns, st.st_mode, ""]
    try:
        return ["file", st.st_size, st.st_mtime_ns, st.st_mode, _sha256(p)]
    except OSError:
        return ["unreadable", st.st_size, st.st_mtime_ns, st.st_mode, ""]


def manifest(root: Path, *, hashes: bool = True) -> dict[str, list[Any]]:
    """Every entry under ``root`` (links are not followed): relative path -> its entry. Directory times are left
    out (a directory's mtime moves when a sibling is added, which the file rows already show)."""
    out: dict[str, list[Any]] = {}
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted([*dirnames, *filenames]):
            p = Path(dirpath) / name
            try:
                out[str(p.relative_to(root))] = entry_of(p, hashes=hashes)
            except OSError:
                out[str(p.relative_to(root))] = ["unreadable", 0, 0, 0, ""]
    return out


def manifest_diff(
    before: Mapping[str, Sequence[Any]], after: Mapping[str, Sequence[Any]], *, upto: int = 5
) -> dict[str, int]:
    """Counts of entries gone, added and changed between two manifests of one tree (``upto``: how many leading
    fields of an entry are compared; 4 = kind, size, time and mode, without the hash)."""
    gone = sum(1 for k in before if k not in after)
    added = sum(1 for k in after if k not in before)
    changed = sum(
        1 for k, v in before.items() if k in after and list(after[k])[:upto] != list(v)[:upto]
    )
    return {"gone": gone, "added": added, "changed": changed}


def names_document(relpath: str, keys: Iterable[str]) -> bool:
    """Whether a path belongs to one of the documents: some path component starts with its file hash or its id
    (derived entries are named ``<sha256>.<ext>`` or kept in a ``<sha256>/`` directory)."""
    parts = Path(relpath).parts
    return any(part.startswith(k) for k in keys for part in parts)


def raw_copies(raw_root: Path, sha256s: Iterable[str]) -> list[Path]:
    """The system's intake copies of the given file hashes: ``raw/<sha[0:2]>/<sha>[.<ext>]``
    (src/km/ingest/intake.py:finalize_raw)."""
    out: list[Path] = []
    for sha in sorted(set(sha256s)):
        d = Path(raw_root) / sha[:2]
        if d.is_dir():
            out.extend(sorted(p for p in d.iterdir() if p.name.startswith(sha)))
    return out


def read_captures(derived_root: Path, subtrees: Sequence[str], key: str) -> dict[str, list[Any]]:
    """The per-record entries (the runaway captures): relative path -> [size, sha256, doc id or "", state]. ``state``
    is ``ok`` (the record names a document), ``nodoc`` (it parses and names none), ``unreadable`` or ``link``. Only
    the one key is read out of a record."""
    out: dict[str, list[Any]] = {}
    for sub in subtrees:
        base = Path(derived_root) / sub
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames.sort()
            for name in sorted(filenames):
                p = Path(dirpath) / name
                rel = str(p.relative_to(derived_root))
                if p.is_symlink():
                    out[rel] = [0, "", "", "link"]
                    continue
                if not name.endswith(".json") or name.startswith("."):
                    continue  # a write in flight (a dot-temporary name) is not a record yet
                try:
                    raw = p.read_bytes()
                    rec = json.loads(raw)
                    doc = rec.get(key) if isinstance(rec, dict) else None
                    out[rel] = [
                        len(raw),
                        hashlib.sha256(raw).hexdigest(),
                        str(doc) if doc else "",
                        "ok" if doc else "nodoc",
                    ]
                except (OSError, ValueError):
                    out[rel] = [0, "", "", "unreadable"]
    return out


def read_originals(
    recorded: Mapping[str, Sequence[Any]], source_roots: Sequence[Path]
) -> list[dict[str, Any]]:
    """Each scope document's RECORDED original (km.documents.meta: the submitted path, or the path relative to the
    intake directory), as it stands on disk at the snapshot. ``recorded`` = doc id -> [sha256, submit path or None,
    intake-relative path or None]. state: ``present`` (under a given root, holding the document's bytes), ``absent``
    (the file is not there: the watcher's drop mode removes it at ingest), ``nopath`` (none recorded), ``outside``
    (it exists, under no given root), ``differs`` (it exists and does not hold the document's sha256), ``special``.
    """
    out: list[dict[str, Any]] = []
    roots = [Path(r).resolve() for r in source_roots]
    for doc, (sha, submit, rel) in sorted(recorded.items()):
        cands: list[Path] = []
        if submit:
            cands.append(
                Path(str(submit)) if str(submit).startswith("/") else Path("/" + str(submit))
            )
        if rel:
            cands.extend(r / str(rel) for r in roots)
        if not cands:
            out.append({"doc": doc, "state": "nopath", "path": None, "entry": None})
            continue
        found = next((c for c in cands if c.is_symlink() or c.exists()), None)
        if found is None:
            out.append({"doc": doc, "state": "absent", "path": None, "entry": None})
            continue
        entry = entry_of(found, hashes=True)
        real = found.resolve() if entry[0] == "file" else found
        under = any(real == r or r in real.parents for r in roots)
        if entry[0] != "file":
            state = "special"
        elif not under:
            state = "outside"
        elif entry[4] != sha:
            state = "differs"
        else:
            state = "present"
        out.append({"doc": doc, "state": state, "path": str(found), "entry": entry})
    return out


def take_file_snapshot(
    *,
    source_roots: Sequence[Path],
    raw_root: Path | None,
    derived_root: Path | None,
    recorded: Mapping[str, Sequence[Any]] | None = None,
    record_subtrees: Sequence[str] = (),
    record_key: str = "doc_id",
    hash_sources: bool = False,
    hash_system_trees: bool = False,
) -> dict[str, Any]:
    """The BEFORE reading of the three trees. The recorded originals are always hashed; the rest of a source root is
    read by name, size, time and mode (``hash_sources`` hashes every file: for a small root). The system's own trees
    are hashed only on request (names, sizes and times show a collateral delete)."""
    return {
        "source": {str(r): manifest(Path(r), hashes=hash_sources) for r in source_roots},
        "source_hashed": bool(hash_sources),
        "originals": read_originals(recorded or {}, source_roots),
        "raw_root": str(raw_root) if raw_root else None,
        "raw": manifest(Path(raw_root), hashes=hash_system_trees) if raw_root else {},
        "derived_root": str(derived_root) if derived_root else None,
        "derived": manifest(Path(derived_root), hashes=hash_system_trees) if derived_root else {},
        "captures": read_captures(Path(derived_root), record_subtrees, record_key)
        if derived_root
        else {},
    }


def file_exposure(
    files: Mapping[str, Any] | None, doc_rows: Sequence[Sequence[str]]
) -> dict[str, int]:
    """The file-side exposure counts of a snapshot (C2): what the file reads can show at all."""
    if files is None:
        return {}
    shas = {r[1] for r in doc_rows}
    keys = sorted(shas | {r[0] for r in doc_rows})
    docs = {r[0] for r in doc_rows}
    originals = files.get("originals", [])
    return {
        "originals_present": sum(1 for o in originals if o["state"] == "present"),
        "originals_absent_at_snapshot": sum(
            1 for o in originals if o["state"] in ("absent", "nopath")
        ),
        "originals_unreadable": sum(
            1 for o in originals if o["state"] in ("outside", "differs", "special")
        ),
        "raw_copies": sum(
            1 for sha in shas if any(Path(k).name.startswith(sha) for k in files.get("raw", {}))
        ),
        "derived_entries": sum(1 for k in files.get("derived", {}) if names_document(k, keys)),
        "runaway_captures": sum(1 for v in files.get("captures", {}).values() if v[2] in docs),
        "captures_other": sum(1 for v in files.get("captures", {}).values() if v[2] not in docs),
    }


def check_files(
    before: Mapping[str, Any] | None,
    *,
    act: str,
    phase: str,
    doc_rows: Sequence[Sequence[str]],
    per_document_subtrees: Sequence[str],
    not_per_document_subtrees: Sequence[str],
    record_subtrees: Sequence[str] = (),
    record_key: str = "doc_id",
    watched_source: bool = False,
    hold_copy: str = "kept",
) -> list[Result]:
    """FILE.1 .. FILE.9. ``doc_rows`` = [doc_id, sha256, ext, status] of the act's documents."""
    if before is None:
        return [Result("FILE.0", NOREAD, 0, 0, "no file snapshot was taken before the act")]
    out: list[Result] = []
    shas = [r[1] for r in doc_rows]
    docs = {r[0] for r in doc_rows}
    keys = sorted(set(shas) | docs)
    removing = act == "remove" and phase != "resubmitted"
    # ---- FILE.1 / FILE.9 the source originals
    originals = list(before.get("originals", []))
    wrong_root = sum(1 for o in originals if o["state"] in ("outside", "differs", "special"))
    present = [o for o in originals if o["state"] == "present"]
    hashed = bool(before.get("source_hashed", False))
    entries = special = added = 0
    upto = 5 if hashed else 4
    bad: set[str] = set()
    for root, man in sorted(before["source"].items()):
        entries += len(man)
        now = manifest(Path(root), hashes=hashed)
        special += sum(1 for v in now.values() if v[0] in ("special", "unreadable"))
        added += sum(1 for k in now if k not in man)
        bad.update(
            str(Path(root).resolve() / k)
            for k, v in man.items()
            if k not in now or list(now[k])[:upto] != list(v)[:upto]
        )
    for o in present:  # the recorded originals: read by name, bytes included
        p = Path(o["path"])
        try:
            now_entry = entry_of(p, hashes=True)
        except OSError:
            now_entry = ["gone", 0, 0, 0, ""]
        if list(now_entry) != list(o["entry"]):
            bad.add(str(p.resolve()))
    moved = len(bad)
    if not before["source"]:
        out.append(Result("FILE.1", NOREAD, 0, 0, "no source root was given: originals unread"))
    elif entries == 0:
        out.append(
            Result("FILE.1", NOREAD, 0, 0, "the source roots hold no entry: originals unread")
        )
    elif wrong_root:
        out.append(
            Result(
                "FILE.1",
                NOREAD,
                wrong_root,
                0,
                "recorded originals that exist outside the given roots or do not hold the document's bytes",
            )
        )
    elif special:
        out.append(
            Result(
                "FILE.1",
                NOREAD,
                special,
                0,
                "source entries that cannot be read (special or unreadable)",
            )
        )
    else:
        out.append(
            count_result(
                "FILE.1",
                moved,
                0,
                "source originals gone or changed (the recorded originals by their bytes)",
                scope=len(present),
            )
        )
    if before["source"] and entries:
        if watched_source:
            out.append(
                Result(
                    "FILE.9",
                    PASS,
                    added,
                    added,
                    "files added under a watched source root (counted, not the act's)",
                    scope=entries,
                )
            )
        else:
            out.append(
                count_result("FILE.9", added, 0, "files added under a source root", scope=entries)
            )
    # ---- FILE.2 / FILE.4 the raw tree
    raw_root = before.get("raw_root")
    if raw_root is None:
        out.append(
            Result("FILE.2", NOREAD, 0, 0, "no raw root was given: the intake copy is unread")
        )
    else:
        had = sum(
            1 for sha in set(shas) if any(Path(k).name.startswith(sha) for k in before["raw"])
        )
        left = len(raw_copies(Path(raw_root), shas))
        if removing:
            out.append(
                count_result(
                    "FILE.2", left, 0, "intake copies of removed documents still on disk", scope=had
                )
            )
        elif phase == "resubmitted" and left == 0:
            out.append(
                Result(
                    "FILE.2",
                    NOREAD,
                    0,
                    len(set(shas)),
                    "no intake copy is back: the re-submission has not run",
                )
            )
        else:
            # a document that stays (ACT-I, keep-beside) or is back (re-submission) keeps its intake copy; a held
            # version by the hold's contract line
            want = 0 if (act == "hold" and hold_copy == "none") else len(set(shas))
            out.append(
                count_result(
                    "FILE.2",
                    left,
                    want,
                    "intake copies of documents that stay or are back",
                    scope=want,
                )
            )
        now = manifest(Path(raw_root), hashes=False)
        others = {
            k: v for k, v in before["raw"].items() if not names_document(k, keys) and v[0] == "file"
        }
        diff = manifest_diff(others, {k: v for k, v in now.items() if k in others})
        out.append(
            count_result(
                "FILE.4",
                diff["gone"] + diff["changed"],
                0,
                "intake copies of OTHER documents gone or changed",
                scope=len(others),
            )
        )
    # ---- FILE.3 / FILE.5 .. FILE.8 the derived tree
    derived_root = before.get("derived_root")
    if derived_root is None:
        out.append(
            Result("FILE.3", NOREAD, 0, 0, "no derived root was given: derived entries unread")
        )
        return out
    now = manifest(Path(derived_root), hashes=False)
    by_name = tuple(per_document_subtrees)
    had = sum(
        1 for k in before["derived"] if names_document(k, keys) and Path(k).parts[0] in by_name
    )
    left = sum(1 for k in now if names_document(k, keys) and Path(k).parts[0] in by_name)
    unknown = sorted(
        {Path(k).parts[0] for k in now if Path(k).parts}
        - set(per_document_subtrees)
        - set(not_per_document_subtrees)
        - set(record_subtrees)
    )
    if removing:
        out.append(
            count_result(
                "FILE.3", left, 0, "derived entries of removed documents still on disk", scope=had
            )
        )
    else:
        out.append(
            Result(
                "FILE.3",
                PASS,
                left,
                left,
                "derived entries of documents that stay (not judged)",
                scope=0,
            )
        )
    out.append(
        Result(
            "FILE.6",
            NOREAD if unknown else PASS,
            len(unknown),
            0,
            "derived subtrees the card does not class (card fix, never a product FAIL)",
        )
    )
    others = {
        k: v
        for k, v in before["derived"].items()
        if v[0] == "file" and not names_document(k, keys) and Path(k).parts[0] in by_name
    }
    diff = manifest_diff(
        {k: v[:2] for k, v in others.items()},
        {k: v[:2] for k, v in now.items() if k in others},
    )
    out.append(
        count_result(
            "FILE.5",
            diff["gone"] + diff["changed"],
            0,
            "derived entries of OTHER documents gone or resized",
            scope=len(others),
        )
    )
    # the per-record entries: a removed document's captures go with it; another document's stay untouched
    caps_before: Mapping[str, Sequence[Any]] = before.get("captures", {})
    caps_now = read_captures(Path(derived_root), record_subtrees, record_key)
    mine_before = {k for k, v in caps_before.items() if v[2] in docs}
    unreadable = sum(1 for v in caps_now.values() if v[3] in ("unreadable", "link"))
    mine_left = sum(1 for v in caps_now.values() if v[2] in docs)
    if unreadable:
        out.append(
            Result(
                "FILE.7",
                NOREAD,
                unreadable,
                0,
                "captures that cannot be read: which document they belong to is unknown",
            )
        )
    elif act in ("remove",):
        out.append(
            count_result(
                "FILE.7",
                mine_left,
                0,
                "captures whose record names a removed document, still on disk",
                scope=len(mine_before),
            )
        )
    else:
        out.append(
            Result(
                "FILE.7",
                PASS,
                mine_left,
                mine_left,
                "captures of documents that stay (not judged)",
                scope=0,
            )
        )
    kept = {k: v for k, v in caps_before.items() if k not in mine_before}
    harmed = sum(
        1 for k, v in kept.items() if k not in caps_now or list(caps_now[k])[:2] != list(v)[:2]
    )
    out.append(
        count_result(
            "FILE.8", harmed, 0, "captures of OTHER documents gone or changed", scope=len(kept)
        )
    )
    return out
