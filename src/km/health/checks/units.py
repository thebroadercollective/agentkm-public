"""OI-376 (absorbing OI-395) — installed systemd units vs `deploy/systemd/` (W8-3 lane H).

WHY. `/etc/systemd/system/km-adjudicate.service` was STALE: it still passed `--manifest` /
`--decisions` under `--standing`, which the CLI refuses with exit 2. Enabling the timer would have
yielded a nightly usage error and zero adjudication — SILENTLY, because a timer firing and its unit
failing look identical from `km status`. The repo unit was correct the whole time. The general gap is
the one this check closes: **nothing systematically detected unit-vs-repo drift**, and Wave 8 touches
units three times (the km-ocr-dots serve, the W8-5 reset, the standing-stage re-enable).

IT IS A READ — NEVER A TIMER, and never a write (D-IMPL-200 ruling 4/5: no recurring machine QA, and
detectors NOTIFY, they do not act). It runs `systemctl` not at all: it compares FILES. Nothing here
installs, enables, disables or restarts anything.

WHY A BYTE DIFF IS NOT A STATUS. Most real drift on this host is prose — a `Description=` that was
reworded, a comment block that grew a ruling citation — and a check that turns red for a comment is a
check an operator learns to ignore within a week, which is the failure mode OI-29 documents. So the
comparison is CLASSIFIED, and only the class that can change what a unit DOES is a failure:

* ``ABSENT``   — in the repo, not installed. WARN, named. (A unit that exists only on disk is a
  deploy that did not happen; it cannot be a FAIL because some units are deliberately repo-only.)
* ``SEMANTIC`` — a difference in any directive outside :data:`NON_SEMANTIC_DIRECTIVES`. **FAIL**,
  with the directive named: this is the OI-376 defect class exactly (a wrong ``ExecStart`` runs the
  wrong command, a re-pointed ``Unit=`` fires the wrong service). The rule is INVERTED on purpose —
  see that constant.
* ``DESCRIPTIVE`` — only ``Description=`` / ``Documentation=`` differ. WARN: it is what an operator READS in
  ``systemctl status``, and on this host it is how a ruling ("PERMANENTLY DISABLED, D-IMPL-200")
  reaches the person looking at the unit — so it is worth a line, but it changes no behaviour.
* ``COSMETIC``  — comments and blank lines only. Counted, never a status.
* ``UNREADABLE`` — the installed tree cannot be read. UNKNOWN, never OK (the §5.2 rule-3 discipline:
  a check nobody could run is not a check that passed).

A unit installed that is NOT in the repo is reported too (``EXTRA``, WARN): that is how a hand-rolled
unit or a leftover from a deleted feature becomes visible. So is a **drop-in directory**
(``DROPIN``, WARN): ``/etc/systemd/system/<unit>.d/*.conf`` overrides the fragment while leaving it
byte-identical, which is exactly how a runtime ``systemctl set-property`` becomes durable — the
failure mode ``system-km\x2dworkers.slice``'s own header warns about (OI-330).

**The parser's boundaries, stated rather than discovered.** ``_directives`` is SECTION-BLIND (a
directive moved from ``[Unit]`` to ``[Service]`` compares equal and reads COSMETIC) and
CONTINUATION-BLIND (a backslash-continued ``ExecStart=`` yields a spurious key from its second line).
Neither shape exists in any repo or installed unit on this host — both were grepped — and both would
need a real systemd parser to handle, which is not what a drift READ should carry.

**And the status chain's:** ``UNREADABLE`` fires on a per-file ``OSError`` (a permission-denied file
does reach it). A ``installed_dir`` that does not exist at all instead makes every unit ``ABSENT`` →
WARN. Neither is OK, which is the property that matters, but "an unreadable tree is UNKNOWN" would
overstate by that one case.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from km.health.context import HealthContext
from km.health.types import FAIL, OK, UNKNOWN, WARN, CheckResult

__all__ = [
    "CHECK_IDS",
    "NON_SEMANTIC_DIRECTIVES",
    "PLANE",
    "check_unit_drift",
    "classify_unit",
]

PLANE = "infra"
CHECK_IDS: tuple[str, ...] = ("units.drift",)

#: Where the host keeps installed units. A parameter so the check is testable without a host.
INSTALLED_DIR = Path("/etc/systemd/system")

#: The ONLY directives whose value does not change what a unit does. **The rule is INVERTED**:
#: everything else is behaviour-bearing, so a directive nobody thought of is SEMANTIC by default.
#:
#: The first version of this check kept the opposite — a closed list of directives to WATCH — and a
#: reviewer drove a timer re-pointed at another service past it: `Unit=` was not in the list, so
#: `km-dup-scan.timer` firing `km-b.service` instead of `km-dup-scan.service` read DESCRIPTIVE, the
#: class reserved for "changes no behaviour". That is the OI-376 defect shape one step removed (the
#: timer fired; the wrong thing ran). Seven more in-use directives were outside it too
#: (`AccuracySec`, `Backlog`, `NoDelay`, `NoNewPrivileges`, `PrivateTmp`, `StartLimitBurst`,
#: `StartLimitIntervalSec`). A watch-list has to be completed by whoever adds the next directive;
#: this set only has to be completed by whoever adds the next PURELY DOCUMENTARY one, and there are
#: two of those in all of systemd. It is also the rule this module's own argument always implied:
#: the reason not to fail on any byte is `Documentation=`, and that is now the exemption itself.
NON_SEMANTIC_DIRECTIVES: frozenset[str] = frozenset({"Description", "Documentation"})


def _directives(body: str) -> dict[str, list[str]]:
    """Directive -> its values, in file order. Comments and blank lines are dropped.

    systemd allows a directive to repeat (``Environment=``, ``ExecStartPre=``), and the ORDER of
    repeats is meaningful, so the value is a list and it is compared as a list.
    """
    out: dict[str, list[str]] = {}
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        key, _, value = line.partition("=")
        out.setdefault(key.strip(), []).append(value.strip())
    return out


def classify_unit(repo_body: str, installed_body: str | None) -> dict[str, Any]:
    """Classify one unit. Pure — no filesystem, no systemctl — so it is testable from fixtures."""
    if installed_body is None:
        return {"klass": "ABSENT", "differing": []}
    repo, live = _directives(repo_body), _directives(installed_body)
    differing = sorted(k for k in set(repo) | set(live) if repo.get(k) != live.get(k))
    semantic = [k for k in differing if k not in NON_SEMANTIC_DIRECTIVES]
    if semantic:
        return {"klass": "SEMANTIC", "differing": differing, "semantic": semantic}
    if differing:
        # A non-semantic directive that differs — `Description=` is the one that happens on this
        # host, and it is what an operator reads in `systemctl status`.
        return {"klass": "DESCRIPTIVE", "differing": differing, "semantic": []}
    if repo_body != installed_body:
        return {"klass": "COSMETIC", "differing": [], "semantic": []}
    return {"klass": "IDENTICAL", "differing": [], "semantic": []}


#: Unit file suffixes the sweep compares. ``.slice`` is here because of ONE file:
#: ``system-km\x2dworkers.slice`` carries the OI-330 durable memory bound
#: (``MemoryHigh``/``MemoryMax``) and its own header records that a persistent ``set-property``
#: drop-in silently diverges from it — i.e. the one unit whose drift the repo already documents as a
#: failure mode was the one the first version of this sweep could not see, because its name does not
#: start with ``km-``.
UNIT_SUFFIXES: frozenset[str] = frozenset({".service", ".timer", ".socket", ".slice"})


def _unit_files(d: Path) -> list[Path]:
    """Every km unit file in a directory: the ``km-*`` family plus the escaped slice name."""
    seen = {p for p in d.glob("km-*") if p.suffix in UNIT_SUFFIXES}
    seen |= {p for p in d.glob("*km*.slice") if p.is_file()}
    return sorted(seen)


def sweep(repo_dir: Path, installed_dir: Path = INSTALLED_DIR) -> dict[str, Any]:
    """Compare every km unit in the repo against the installed tree. READ-ONLY."""
    repo_units = _unit_files(repo_dir)
    rows: list[dict[str, Any]] = []
    for unit in repo_units:
        live = installed_dir / unit.name
        try:
            installed_body = live.read_text(encoding="utf-8") if live.is_file() else None
        except OSError as exc:
            rows.append({"unit": unit.name, "klass": "UNREADABLE", "error": str(exc)})
            continue
        row: dict[str, Any] = {
            "unit": unit.name,
            **classify_unit(unit.read_text(encoding="utf-8"), installed_body),
        }
        # A drop-in overrides the fragment while leaving it byte-identical, so it is reported
        # BESIDE the class, never instead of it: a unit can be IDENTICAL and still overridden.
        dropin = installed_dir / f"{unit.name}.d"
        try:
            confs = sorted(p.name for p in dropin.glob("*.conf")) if dropin.is_dir() else []
        except OSError:
            confs = []
        if confs:
            row["dropins"] = confs
        rows.append(row)
    extra: list[str] = []
    try:
        repo_names = {p.name for p in repo_units}
        extra = sorted(p.name for p in _unit_files(installed_dir) if p.name not in repo_names)
    except OSError:
        pass
    by_class: dict[str, int] = {}
    for r in rows:
        by_class[r["klass"]] = by_class.get(r["klass"], 0) + 1
    return {
        "units": rows,
        "extra_installed": extra,
        "units_with_dropins": sorted(r["unit"] for r in rows if r.get("dropins")),
        "by_class": by_class,
        "repo_n": len(repo_units),
        "installed_n": len(rows) - by_class.get("ABSENT", 0),
    }


def check_unit_drift(ctx: HealthContext) -> list[CheckResult]:
    """``units.drift`` — the installed units vs the repo. No DB, no systemctl, no write."""
    repo_dir = Path(__file__).resolve().parents[3].parent / "deploy" / "systemd"
    installed = Path(str(ctx.cfg.paths.get("systemd_units", INSTALLED_DIR)))
    if not repo_dir.is_dir():
        return [
            CheckResult(
                check_id="units.drift",
                plane=PLANE,
                status=UNKNOWN,
                measured={"repo_dir": str(repo_dir)},
                evidence="deploy/systemd/ is not readable from this process",
                detail="unit sources unreadable — not OK, UNKNOWN",
            )
        ]
    result = sweep(repo_dir, installed)
    rows = result["units"]
    semantic = [r for r in rows if r["klass"] == "SEMANTIC"]
    absent = [r["unit"] for r in rows if r["klass"] == "ABSENT"]
    unreadable = [r["unit"] for r in rows if r["klass"] == "UNREADABLE"]
    # ⚠ WARN-level facts are CONCATENATED, not shadowed. The first version returned on the first
    # WARN reason it found, so today's live reading said only "2 in the repo, not installed" and the
    # three Description= drifts were visible in `measured` alone — the status was right and the line
    # an operator reads was incomplete.
    descriptive = [r["unit"] for r in rows if r["klass"] == "DESCRIPTIVE"]
    dropins = result["units_with_dropins"]
    warn_parts: list[str] = []
    if absent:
        warn_parts.append(f"{len(absent)} in the repo, not installed ({', '.join(absent[:5])})")
    if result["extra_installed"]:
        warn_parts.append(
            f"{len(result['extra_installed'])} installed, not in the repo "
            f"({', '.join(result['extra_installed'][:5])})"
        )
    if descriptive:
        warn_parts.append(
            f"{len(descriptive)} differ only in Description=/Documentation= "
            f"({', '.join(descriptive[:5])})"
        )
    if dropins:
        warn_parts.append(
            f"{len(dropins)} carry a DROP-IN that overrides the fragment ({', '.join(dropins[:5])})"
        )

    if unreadable:
        status = UNKNOWN
        detail = f"{len(unreadable)} unit(s) unreadable: {', '.join(unreadable[:5])}"
    elif semantic:
        status = FAIL
        detail = "; ".join(f"{r['unit']}: {', '.join(r['semantic'])}" for r in semantic[:5])
        detail = f"{len(semantic)} unit(s) differ in a behaviour-bearing directive — {detail}"
        if warn_parts:
            detail = f"{detail}; also {'; '.join(warn_parts)}"
    elif warn_parts:
        status = WARN
        detail = "; ".join(warn_parts)
    else:
        status = OK
        detail = f"{result['repo_n']} repo units match the installed tree"
    return [
        CheckResult(
            check_id="units.drift",
            plane=PLANE,
            status=status,
            measured=result,
            evidence=(
                "deploy/systemd/km-* compared to the installed unit files, directive by directive "
                "(a READ — no systemctl is invoked, nothing is installed, enabled or restarted)"
            ),
            undo_hint=None,
            detail=detail,
        )
    ]
