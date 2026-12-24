"""Which files a leg opens (DESIGN-OI1165 7.3 / 7.5, T-A8; CARD-B1-EXT F5): a Python audit hook over the ``open``
event records every file the process opens for WRITING outside the run root and every file it opens UNDER the watched
trees (the [paths] roots: canon, pagetext, converted, raw, pages). The hook is process-wide once added (an audit hook
cannot be removed) and acts only while a :class:`PathsWatch` is entered. Bytecode caches (``__pycache__``) are counted
apart. File opens made by C libraries outside Python's ``open`` / ``os.open`` (libpq) are not seen: a stated limit.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

_ACTIVE: list[PathsWatch] = []
_HOOKED = False
_LOCK = threading.Lock()
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _hook(event: str, args: tuple[Any, ...]) -> None:
    if event != "open" or not _ACTIVE:
        return
    path, mode, flags = (list(args) + [None, None, None])[:3]
    if isinstance(path, int) or path is None:
        return
    try:
        p = os.fsdecode(path)
    except TypeError:
        return
    writes = False
    if isinstance(mode, str) and any(ch in mode for ch in "wax+"):
        writes = True
    if isinstance(flags, int) and flags & _WRITE_FLAGS:
        writes = True
    for w in list(_ACTIVE):
        w._seen(p, writes)


def _ensure_hook() -> None:
    global _HOOKED
    with _LOCK:
        if not _HOOKED:
            sys.addaudithook(_hook)
            _HOOKED = True


def _under(p: Path, roots: Iterable[Path]) -> bool:
    for r in roots:
        try:
            p.relative_to(r)
            return True
        except ValueError:
            continue
    return False


class PathsWatch:
    """``with PathsWatch(run_root, watched=[...], allowed_write_roots=[...]) as w:`` then ``w.record()``."""

    def __init__(
        self,
        run_root: Path,
        *,
        watched: Iterable[Path] = (),
        allowed_write_roots: Iterable[Path] = (),
    ) -> None:
        self.run_root = Path(run_root).resolve()
        self.watched = [Path(w).resolve() for w in watched]
        self.allowed = [self.run_root, *(Path(a).resolve() for a in allowed_write_roots)]
        self._lock = threading.Lock()
        self.outside: set[str] = set()
        self.watched_opens: set[str] = set()
        self.pycache = 0

    def _seen(self, raw: str, writes: bool) -> None:
        p = Path(os.path.abspath(raw))
        with self._lock:
            if writes:
                if "__pycache__" in p.parts:
                    self.pycache += 1
                elif not _under(p, self.allowed) and not str(p).startswith(("/dev/", "/proc/")):
                    self.outside.add(str(p))
            if self.watched and _under(p, self.watched):
                self.watched_opens.add(str(p))

    def __enter__(self) -> PathsWatch:
        _ensure_hook()
        with _LOCK:
            _ACTIVE.append(self)
        return self

    def __exit__(self, *exc: object) -> None:
        with _LOCK:
            if self in _ACTIVE:
                _ACTIVE.remove(self)

    def record(self) -> dict[str, Any]:
        with self._lock:
            return {
                "run_root": str(self.run_root),
                "watched": [str(w) for w in self.watched],
                "outside_run_root": sorted(self.outside),
                "watched_opens": sorted(self.watched_opens),
                "pycache_writes": self.pycache,
                "limit": "Python-level opens only (open / os.open); C-library file access is not seen",
            }
