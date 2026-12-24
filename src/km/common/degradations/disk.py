"""OI-792 — free disk space, read ONCE and classified against two thresholds above the floor.

THE INCIDENT THIS EXISTS FOR. On 2026-11-02 the one volume this host has reached 0 bytes free:
the nightly ``pg_dump`` failed ("No space left on device") and the standing adjudication pass
crashed writing its capture journal. Cause: lane worktrees, a dev clone and lane test databases
accumulating beside production Postgres. ``km status`` already carried a 30 GB free-space floor
— but that line only turns red AT the floor, and only for whoever runs the command at that
moment. Nothing said anything on the way down.

WHAT THIS MODULE IS. The one reading every surface shares: the degradation catalog's
``ops.disk_space_low`` probe (``km status``'s Degradations section, ``km degradations``, the admin
API and UI) and, through that catalog row, ``km health``'s roll-up and its alert. One function
takes the measurement, so two surfaces cannot disagree about the number.

DETECT, RECORD, NOTIFY — ACT NEVER (D-IMPL-200 ruling 5; owner ruling, session 46: the admin is
notified, there are no auto-kill switches). Nothing here deletes, stops or signals anything. The
remedy is a documented command the administrator runs (``km.health.levers``).

THE THRESHOLDS ARE CONVENTIONS, NOT MEASURED FLOORS, and are stated as such:

* ``DISK_FREE_WARN_GB = 60`` — the floor plus 30 GB. One lane worktree is ~3.4 GB (the OI-792
  record: 20 worktrees, 69 GB), so 30 GB is roughly a nine-lane wave: the admin hears about it
  while one more wave still fits above the floor.
* ``DISK_FREE_FAIL_GB = 40`` — the floor plus 10 GB, roughly three lane worktrees: the point at
  which starting another lane wave, a clone or a pre-reset dump is no longer safe.

They live here as constants rather than in ``km.toml [health]`` on purpose: that block is in
lockstep with ``HealthThresholds`` by test, and this reading is taken by the degradation probe,
which has no thresholds object. Moving them is a code change with a reason, like the floor itself.

NO SQL, NO NETWORK. ``statvfs`` on a handful of paths, deduplicated by device, so it cannot be the
query that hurts the database (OI-201). Its cost is the ONE parse of km.toml a fresh process pays
for the configured paths (milliseconds — every ``km status`` / ``km health`` call is a fresh
process); a long-lived process pays it once and then microseconds a call (``_PATHS_CACHE``).

WHAT IT DOES NOT DO. No hysteresis: a reading that hovers on a threshold raises and clears each
time a ``km health`` run finds it on the other side. A figure exactly on a threshold is not below
it, and the line prints two decimals so a figure just under one is not printed AS it.
"""

from __future__ import annotations

import math
import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "DISK_FREE_FAIL_GB",
    "DISK_FREE_WARN_GB",
    "LEVEL_FAIL",
    "LEVEL_OK",
    "LEVEL_WARN",
    "STATUS_FLOOR_GB",
    "DiskReading",
    "classify",
    "read_disk",
    "validate_thresholds",
    "watched_paths",
]

_GIB = 1024**3

#: ``km status``'s own free-space floor (``km.cli.main.MIN_FREE_GB``). Mirrored rather than
#: imported — this is a leaf module and the CLI is the heaviest import in the package — and held
#: in lockstep by ``tests/unit/common/degradations/test_disk.py``.
STATUS_FLOOR_GB = 30
#: Below this the reading is FAIL. Above the floor by construction (see the module docstring).
DISK_FREE_FAIL_GB = 40
#: Below this the reading is WARN.
DISK_FREE_WARN_GB = 60

LEVEL_OK = "ok"
LEVEL_WARN = "warn"
LEVEL_FAIL = "fail"
_RANK = {LEVEL_OK: 0, LEVEL_WARN: 1, LEVEL_FAIL: 2}

#: ``deploy/backup.sh``'s default staging directory (``KM_BACKUP_DIR``). pg_dump writes there, and
#: it is the write that failed first on 2026-11-02.
_DEFAULT_BACKUP_DIR = "/backup/km"
#: The Postgres data root on this distribution (Ubuntu's ``/var/lib/postgresql/<ver>/<cluster>``).
#: The incident was production Postgres running out of room on a volume it SHARES with lane
#: worktrees and lane databases, so its volume is watched by name. A constant, not a setting: a
#: path that does not exist is read at its nearest existing ancestor, so a host that keeps
#: PGDATA elsewhere degrades to reading ``/``, never to an error.
_DEFAULT_PGDATA_ROOT = "/var/lib/postgresql"
#: The checkout this module was imported from. Its PARENT is where the lane worktrees
#: (``<parent>/agentkm-wt/<lane>``) and the main checkout both sit.
_CHECKOUT = Path(__file__).resolve().parents[4]


def validate_thresholds(*, floor_gb: float, fail_gb: float, warn_gb: float) -> None:
    """Refuse a threshold set that cannot warn before the floor.

    ``0 < floor < fail < warn``, all finite. Anything else makes the alert silent (a FAIL on or
    under the floor says nothing ``km status`` does not already say) or removes the escalation
    step (WARN == FAIL).
    """
    values = (floor_gb, fail_gb, warn_gb)
    if not all(isinstance(v, int | float) and math.isfinite(v) for v in values):
        raise ValueError(f"disk thresholds must be finite numbers, got {values!r}")
    if not 0 < floor_gb < fail_gb < warn_gb:
        raise ValueError(
            "disk thresholds must satisfy 0 < floor < fail < warn so the alert fires BEFORE the "
            f"km status floor (floor={floor_gb}, fail={fail_gb}, warn={warn_gb})"
        )


# Import-time: a mis-edited constant must not ship as an alert that never fires.
validate_thresholds(floor_gb=STATUS_FLOOR_GB, fail_gb=DISK_FREE_FAIL_GB, warn_gb=DISK_FREE_WARN_GB)


def classify(free_gb: float) -> str:
    """``ok`` / ``warn`` / ``fail`` for one volume's free space.

    Same boundary rule as ``km status`` (``free >= floor`` is OK): a volume exactly ON a threshold
    is not below it. A value that is not a free-space reading (NaN, infinite, negative) is
    REFUSED — ``nan < 60`` is False, so a bare comparison chain would read it as OK.
    """
    if not isinstance(free_gb, int | float) or not math.isfinite(free_gb) or free_gb < 0:
        raise ValueError(f"not a free-space reading: {free_gb!r}")
    if free_gb < DISK_FREE_FAIL_GB:
        return LEVEL_FAIL
    if free_gb < DISK_FREE_WARN_GB:
        return LEVEL_WARN
    return LEVEL_OK


def watched_paths(
    cfg_paths: Mapping[str, Any],
    environ: Mapping[str, str] | None = None,
    *,
    checkout: Path | None = None,
) -> tuple[tuple[str, Path], ...]:
    """The paths whose filesystems are read: ``km status``'s set (``/``, raw, derived), the backup
    staging directory, the Postgres data root and the directory the checkout and its lane
    worktrees sit in (``checkout``'s parent; default: the checkout this module runs from).

    On this host they are one device and collapse to one volume. On a host that splits the
    mounts each device is read on its own and the emptiest leads the line."""
    env = os.environ if environ is None else environ
    return (
        ("/", Path("/")),
        ("raw", Path(str(cfg_paths.get("raw") or "/srv/km/raw"))),
        ("derived", Path(str(cfg_paths.get("derived") or "/srv/km/derived"))),
        ("backup", Path(env.get("KM_BACKUP_DIR") or _DEFAULT_BACKUP_DIR)),
        ("pgdata", Path(_DEFAULT_PGDATA_ROOT)),
        ("worktrees", (checkout or _CHECKOUT).parent),
    )


#: The configured path set, cached on ``(km.toml path, its mtime and size, KM_BACKUP_DIR)``. Parsing
#: km.toml is the ONLY expensive step in this module — ~7 ms a call, measured, against microseconds
#: for the ``statvfs`` calls (``eval/reports/session-142/lanes/ops/probes/p03_probe_timing.out``) —
#: and the paths only change when the file does. One entry: a changed km.toml REPLACES it.
_PATHS_CACHE: dict[tuple[Any, ...], tuple[tuple[str, Path], ...]] = {}


def _configured_paths() -> tuple[tuple[tuple[str, Path], ...], str]:
    """``(paths, config_error)``. An unreadable config falls back to the default locations and
    SAYS so — the caller then reports the reading as partial, never as a clean OK. A failure is
    never cached."""
    try:
        from km.common import config as config_mod

        toml_path = Path(os.environ.get("KM_TOML") or config_mod.DEFAULT_TOML)
        try:
            st = toml_path.stat()
            stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None  # no km.toml at all: load_config's own defaults apply
        key = (str(toml_path), stamp, os.environ.get("KM_BACKUP_DIR"))
        cached = _PATHS_CACHE.get(key)
        if cached is None:
            cached = watched_paths(config_mod.load_config().paths)
            _PATHS_CACHE.clear()
            _PATHS_CACHE[key] = cached
        return cached, ""
    except Exception as exc:  # noqa: BLE001 — the fallback IS the reported state
        return watched_paths({}), f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"


@dataclass(frozen=True)
class DiskReading:
    """One run's reading. ``level`` is the WORST volume's level (lifted to at least ``warn`` when
    the read was partial); the per-volume rows and the unreadable paths ride in ``value()``."""

    #: One row per distinct device, emptiest first: ``{labels, path, free_gb, total_gb, level}``.
    #: The figures are UNROUNDED here (the level was decided on them); ``value()`` rounds.
    volumes: tuple[dict[str, Any], ...]
    #: Paths that could not be read: ``{label, error}``.
    unreadable: tuple[dict[str, str], ...]
    level: str

    @property
    def partial(self) -> bool:
        return bool(self.unreadable)

    @property
    def min_free_gb(self) -> float:
        return float(self.volumes[0]["free_gb"])

    @staticmethod
    def _where(volume: dict[str, Any]) -> str:
        labels = list(volume["labels"])
        more = f" (+{', '.join(labels[1:])})" if len(labels) > 1 else ""
        # Two decimals (review r1 finding 8): at one, 59.96 GB printed "60.0 GB free — BELOW the
        # 60 GB warn threshold". The level is decided on the unrounded figure.
        return f"{volume['free_gb']:.2f} GB free on {labels[0]}{more}"

    def detail(self) -> str:
        """The one line every surface renders. Leads with the emptiest volume."""
        lead = self.volumes[0]
        free = float(lead["free_gb"])
        bounds = f"fail below {DISK_FREE_FAIL_GB} GB; km status floor {STATUS_FLOOR_GB} GB"
        if lead["level"] == LEVEL_OK:
            line = f"{self._where(lead)}; warn below {DISK_FREE_WARN_GB} GB, {bounds}"
        elif lead["level"] == LEVEL_WARN:
            line = (
                f"{self._where(lead)} — BELOW the {DISK_FREE_WARN_GB} GB warn threshold "
                f"({bounds}) — OI-792"
            )
        elif free >= STATUS_FLOOR_GB:
            line = (
                f"{self._where(lead)} — BELOW the {DISK_FREE_FAIL_GB} GB fail threshold, "
                f"{free - STATUS_FLOOR_GB:.2f} GB above the km status floor "
                f"({STATUS_FLOOR_GB} GB) — OI-792"
            )
        else:
            line = (
                f"{self._where(lead)} — BELOW the km status floor ({STATUS_FLOOR_GB} GB) — OI-792"
            )
        if len(self.volumes) > 1:
            line += "; also " + ", ".join(self._where(v) for v in self.volumes[1:])
        if self.unreadable:
            named = ", ".join(f"{u['label']}: {u['error']}" for u in self.unreadable)
            line += (
                f"; ⚠ {len(self.unreadable)} watched path(s) UNREADABLE ({named}) — "
                "the reading is partial"
            )
        return line

    def value(self) -> dict[str, Any]:
        """Everything a consumer computes on. JSON-serialisable."""
        return {
            "level": self.level,
            "min_free_gb": round(self.min_free_gb, 2),
            "warn_gb": DISK_FREE_WARN_GB,
            "fail_gb": DISK_FREE_FAIL_GB,
            "floor_gb": STATUS_FLOOR_GB,
            "below_floor": self.min_free_gb < STATUS_FLOOR_GB,
            "partial": self.partial,
            "volumes": [
                {**v, "free_gb": round(v["free_gb"], 2), "total_gb": round(v["total_gb"], 2)}
                for v in self.volumes
            ],
            "unreadable": [dict(u) for u in self.unreadable],
        }


def _nearest_existing(path: Path, exists: Callable[[Path], bool]) -> Path:
    """``path``, or its nearest ancestor that exists — a directory not created yet is still on
    its parent's filesystem."""
    cur = path
    while not exists(cur) and cur != cur.parent:
        cur = cur.parent
    return cur


def read_disk(
    paths: Sequence[tuple[str, Path]] | None = None,
    *,
    usage: Callable[[Path], Any] | None = None,
    stat_dev: Callable[[Path], int] | None = None,
    exists: Callable[[Path], bool] | None = None,
) -> DiskReading:
    """Read free space on every watched path's filesystem, once per device.

    ``paths=None`` reads the configured set (:func:`watched_paths` over ``load_config().paths``).
    ``usage`` / ``stat_dev`` / ``exists`` default to the real filesystem and exist so the reading
    is testable without one.

    ⚠ There is deliberately NO environment override of the measurement (``km status`` has a test
    seam for its floor line and announces it; an alert with one could be switched off unseen).

    Raises ``OSError`` when NOTHING could be read: the probe runner renders that as "probe FAILED
    — posture UNKNOWN", which is the honest line. A PARTIAL read (some paths unreadable) returns,
    with the level lifted to at least ``warn`` and the unreadable paths named.
    """
    usage_fn = usage or shutil.disk_usage
    dev_fn = stat_dev or (lambda p: p.stat().st_dev)
    exists_fn = exists or (lambda p: p.exists())

    unreadable: list[dict[str, str]] = []
    if paths is None:
        paths, config_error = _configured_paths()
        if config_error:
            unreadable.append({"label": "config", "error": config_error})

    by_dev: dict[int, dict[str, Any]] = {}
    for label, raw_path in paths:
        try:
            path = _nearest_existing(Path(raw_path), exists_fn)
            dev = int(dev_fn(path))
            if dev in by_dev:
                by_dev[dev]["labels"].append(label)
                continue
            got = usage_fn(path)
            free_gb = float(got.free) / _GIB
            level = classify(free_gb)  # refuses NaN / negative: unreadable, never OK
            by_dev[dev] = {
                "labels": [label],
                "path": str(path),
                "free_gb": free_gb,
                "total_gb": float(got.total) / _GIB,
                "level": level,
            }
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            # TypeError / AttributeError: a usage result of the wrong shape (no ``.free``, a
            # ``None`` figure). Not reachable with ``shutil.disk_usage``; caught so that ONE bad
            # path is one unreadable path and never costs the volumes that did read.
            unreadable.append({"label": label, "error": f"{type(exc).__name__}: {exc}"[:200]})

    if not by_dev:
        named = "; ".join(f"{u['label']}: {u['error']}" for u in unreadable) or "no path given"
        raise OSError(f"free disk space unreadable on every watched path ({named})")

    volumes = tuple(sorted(by_dev.values(), key=lambda v: v["free_gb"]))
    level = max((v["level"] for v in volumes), key=_RANK.__getitem__)
    if unreadable and level == LEVEL_OK:
        level = LEVEL_WARN  # a partial read is never a clean OK
    return DiskReading(volumes=volumes, unreadable=tuple(unreadable), level=level)
