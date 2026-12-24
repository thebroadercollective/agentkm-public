"""ING-2 O-8: the TC-FA-4 per-arm LAUNCHER. ``python -m tcfa4.launch <command>`` with ``PYTHONPATH=src:eval/tools``.

The card (TEST-CARD-TC-FA-4.md Rev 0.7 section 1; ``tcfa4.arms``) makes an arm a (prompt file, km.toml) pair and runs
ONE ARM PER PROCESS with ``KM_TOML`` = the arm's km.toml. A sitting's arm-runs (A1 A2 B1 B2 A01 A02) take 53-60 min
typical, 105-120 at the bound (TC section 5), so they cannot run as one foreground loop: BG.07 needs a detached
``setsid nohup`` process with its own pidfile, polled in the foreground in loops of 9 minutes or less. This is that
launcher. ``tcfa4.cli run`` stays the ONLY interface to the model plane (RUNBOOK-ING2-r2 O-8): every arm-run is one
child ``python -m tcfa4.cli run`` process; the children reach the plane only through ``km.common.llm`` inside
``tcfa4.drive`` (self-admitted at km-dispatch ``/acquire``); the launcher itself makes no model call.

Commands:

* ``plan --arms F --binding with-d2|d2-out``  ZERO COST. (1) Every arm's declared ``rendered_sha256`` must be the CARD's
  pinned sha for that binding (:data:`PINS`; ``with-d2`` = section 5 m1's three arms, ``d2-out`` = the re-pin the card
  states for the case the D2 kit takes D2 out: A = A0's bytes, B = the Farsi-only arm file (v1.md minus the D2
  sentence), A0 collapses), and the arm set must be the binding's. (2) ``tcfa4.arms.check_arms`` (each prompt renders to its sha under its own toml; toml sha256; the
  allowed toml diffs). (3) For EACH arm a separate identity child under ``KM_TOML`` = the arm's km.toml
  (``identity``, below): the process renders the arm's sha, reads the arm's toml sha and first-class set, and reports
  ``EXTRACTOR_VERSION`` (the code constant the tree carries) and ``[extraction].extractor_version`` (the toml stamp;
  it differs per arm by design). ``--expect-extractor-version`` pins the code constant. Any problem refuses (rc 2).
* ``start --arms F --binding B --out ROOT [--tags A1,A2,...] -- <tcfa4.cli run arguments>``  takes the O_EXCL
  start lock ``ROOT/.tcfa4-launch-start.lock`` (a second concurrent start is refused; a stale lock is removed by
  hand), runs ``plan``, and refuses: a tag whose run file exists (a run is never overwritten); a live supervisor, a
  live recorded child pid (``launch/*.pid``) or a ``running`` launch record whose pid is alive (named by tag and pid,
  never signalled); a tracked file under ROOT (BG.03); a live adapter without ``KM_DISPATCH_URL``; passed arguments
  that the REAL ``tcfa4.cli.parser()`` does not accept, or that move any of ``--arms --arm --run --out`` (the
  launcher sets them; an abbreviation such as ``--ou`` or ``--arm=`` is caught by the parser itself). Then it
  detaches the supervisor with ``setsid nohup`` and prints its pid. A ``--rehearse`` launch writes under
  ``ROOT/rehearse`` so it can never block or mix with the reading's run files.
* ``status --out ROOT``  reads ONLY the launcher's files and recorded pids (never a process-name match, BG.01, BG.11).
* ``wait --out ROOT [--max-s 530]``  polls ``status`` every 30 s until ``LAUNCH-DONE`` or the bound (BG.07: <= 9 min).
* ``identity --arms F --arm X`` / ``supervise --state FILE``  internal: the per-arm identity child; the detached
  supervisor.

THE SUPERVISOR writes its own pid (BG.08) to ``ROOT/launch/supervisor.pid`` and re-reads the arm file's sha256 (at
start and before every tag: a changed arm file stops it, rc 2), then for each tag IN ORDER: an identity
child (refused -> stop), then the arm-run child with ``KM_TOML`` = the arm's toml (its pid in ``<tag>.pid``, its console
under ``ROOT/local-only/launch/``), and records ``<tag>.launch.json`` (arm identity, argv, pid, rc, UTC times). It STOPS
at the first non-zero rc (never retries: a re-run is the controller's act on a NEW tag set) and always ends with
``ROOT/launch/LAUNCH-DONE`` (``complete`` / ``stopped <tag> rc=<n>`` / ``aborted`` / ``aborted exception <type>``,
the last written by a ``finally``). SIGTERM to the supervisor is forwarded to the CURRENT child's recorded pid only;
the abort is re-checked before a child is started and again once its pid is recorded (a signal landing between
the two still reaches the child).

WIDTH (PLANE.13, OI-390): the arm-runs are SEQUENTIAL by design: each child already fans out to the sum of the
dispatcher's per-engine caps for ``[extraction].endpoints`` (``tcfa4.drive`` at ``passrecall.drive.
resolve_extract_width``; ``--width`` in the passed arguments may only lower it). A second concurrent child would only
queue at ``/acquire`` behind the first. The launcher passes ``--width`` through untouched and never sets one.

EXIT CODES. plan / start: 0 ok (start: detached), 2 refused; start 4: the supervisor wrote no pidfile within 20 s
(read ``local-only/launch/supervisor.console.log``). status / wait: 0 complete (every tag rc 0), 1 running, 3 stopped
(a tag's rc was non-zero), 4 supervisor gone without LAUNCH-DONE, 5 not started.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines
from tcfa4 import arms as arms_mod

#: The card's pinned rendered system-prompt shas, per binding (TEST-CARD-TC-FA-4.md section 5 m1 — the prefixes —
#: and the committed eval/reports/session-142/lanes/ing2-inst/b3/probes/candidate-tree/arms.json — the full values;
#: the d2-out B is the card's section-0 re-pin, the D2 kit's MINUS_D2_SHA, D-187). A binding is a NAME, never a
#: free-form sha: an arm file whose sha is not the card's is refused, whatever the operator types.
PINS: dict[str, dict[str, str]] = {
    "with-d2": {
        "A0": "a0450d6d2b8440608af74329a870e1f5901cc53f7d88c02854eac74c57759253",
        "A": "174710dc6d66dba59829b40b082052792b37a64cc7f4e98d6df6a94a9977814d",
        "B": "3ca6a498e90fdab584f8214fa201594adb85296d08702f291604aab2e5137da5",
    },
    "d2-out": {
        "A": "a0450d6d2b8440608af74329a870e1f5901cc53f7d88c02854eac74c57759253",
        "B": "3eed703b2ed0847697891981785204886ec11481fdcdf6688e2a0e0b60e7e5c5",
    },
}
#: The runbook's order (RUNBOOK-ING2-r2 S6.2: arms A, B, then A0; each twice).
DEFAULT_ORDER: dict[str, tuple[str, ...]] = {
    "with-d2": ("A1", "A2", "B1", "B2", "A01", "A02"),
    "d2-out": ("A1", "A2", "B1", "B2"),
}
#: The ``tcfa4.cli run`` options the launcher owns.
OWNED_OPTIONS = ("--arms", "--arm", "--run", "--out")
#: The O_EXCL start lock, at the run root (outside launch/, which a start rotates).
START_LOCK = ".tcfa4-launch-start.lock"
WAIT_BOUND_S = 530
POLL_S = 30.0

RC_OK, RC_RUNNING, RC_REFUSED, RC_STOPPED, RC_DEAD, RC_NOT_STARTED = 0, 1, 2, 3, 4, 5


class Refused(RuntimeError):
    pass


def _utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dump(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def split_tag(tag: str) -> tuple[str, int]:
    """``A01`` -> (``A0``, 1); ``B2`` -> (``B``, 2)."""
    arm, run = tag[:-1], tag[-1:]
    if arm not in arms_mod.ARM_NAMES or run not in ("1", "2"):
        raise Refused(f"tag {tag!r} is not <arm><run> with arm in {arms_mod.ARM_NAMES} and run 1|2")
    return arm, int(run)


# ---------------------------------------------------------------- identity (runs INSIDE the arm's own process)


def process_identity(arms_file: Path, arm_name: str) -> dict[str, Any]:
    """The identity of THIS process as arm ``arm_name``: what it renders, which toml it loaded, the version names."""
    from km.claims.prompt import EXTRACTOR_PROMPT_SHA256, EXTRACTOR_VERSION, render_extractor_prompt
    from km.common.config import DEFAULT_TOML, load_config
    from km.common.lang import first_class

    arms = arms_mod.load_arms(arms_file)
    if arm_name not in arms:
        raise Refused(f"arm {arm_name!r} is not in {arms_file}")
    arm = arms[arm_name]
    cfg = load_config()
    toml_path = Path(os.environ.get("KM_TOML") or DEFAULT_TOML)
    rendered = hashlib.sha256(
        render_extractor_prompt(None, path=arm.prompt).encode("utf-8")
    ).hexdigest()
    return {
        "arm": arm.name,
        "pid": os.getpid(),
        "km_toml": str(toml_path.resolve()),
        "toml_sha256": hashlib.sha256(toml_path.read_bytes()).hexdigest(),
        "rendered_sha256": rendered,
        "first_class": sorted(first_class(None)),
        "extractor_version_code": EXTRACTOR_VERSION,
        "extractor_version_toml": (cfg.toml.get("extraction") or {}).get("extractor_version"),
        "extractor_prompt_sha256_code": EXTRACTOR_PROMPT_SHA256,
        "problems": arms_mod.check_process_arm(arm, cfg.toml, toml_path),
    }


def identity_problems(
    ident: Mapping[str, Any],
    arm: arms_mod.Arm,
    pin: str,
    expect_extractor_version: str | None,
) -> list[str]:
    """What an identity child's report must say for arm ``arm`` under its pinned sha. Pure."""
    out = [f"{arm.name}: {p}" for p in ident.get("problems") or []]
    if ident.get("rendered_sha256") != pin:
        out.append(
            f"{arm.name}: the process renders {ident.get('rendered_sha256')}, the card pins {pin}"
        )
    if ident.get("toml_sha256") != arm.toml_sha256:
        out.append(
            f"{arm.name}: the process read km.toml sha256 {ident.get('toml_sha256')}, the arm file declares "
            f"{arm.toml_sha256}"
        )
    if Path(str(ident.get("km_toml"))).resolve() != Path(arm.toml).resolve():
        out.append(
            f"{arm.name}: the process loaded {ident.get('km_toml')}, the arm's toml is {arm.toml}"
        )
    if tuple(ident.get("first_class") or ()) != arm.first_class:
        out.append(
            f"{arm.name}: the process first_class {ident.get('first_class')} != {list(arm.first_class)}"
        )
    if expect_extractor_version and ident.get("extractor_version_code") != expect_extractor_version:
        out.append(
            f"{arm.name}: EXTRACTOR_VERSION {ident.get('extractor_version_code')!r} != expected "
            f"{expect_extractor_version!r}"
        )
    return out


def _child_env(arm: arms_mod.Arm, base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(base if base is not None else os.environ)
    env["KM_TOML"] = str(Path(arm.toml).resolve())
    return env


def spawn_identity(
    arms_file: Path, arm: arms_mod.Arm, *, python: str = sys.executable
) -> dict[str, Any]:
    """Run the identity child for ``arm`` in its OWN process under the arm's KM_TOML; return its report."""
    p = subprocess.run(
        [
            python,
            "-B",
            "-m",
            "tcfa4.launch",
            "identity",
            "--arms",
            str(arms_file),
            "--arm",
            arm.name,
        ],
        capture_output=True,
        text=True,
        env=_child_env(arm),
        check=False,
    )
    lines = [ln for ln in jsonl_lines(p.stdout) if ln.startswith("TCFA4_IDENTITY ")]
    if p.returncode != 0 or len(lines) != 1:
        tail = jsonl_lines((p.stderr or p.stdout).strip())[-3:]
        return {
            "arm": arm.name,
            "problems": [f"identity child rc={p.returncode}: {' | '.join(tail)}"],
        }
    return json.loads(lines[0][len("TCFA4_IDENTITY ") :])


# ---------------------------------------------------------------- plan (zero cost)


def plan(
    arms_file: Path,
    binding: str,
    *,
    expect_extractor_version: str | None = None,
    pins: Mapping[str, Mapping[str, str]] = PINS,
    python: str = sys.executable,
) -> dict[str, Any]:
    if binding not in pins:
        raise Refused(f"binding {binding!r} is not one of {sorted(pins)}")
    pin = pins[binding]
    arms = arms_mod.load_arms(arms_file)
    problems: list[str] = []
    if set(arms) != set(pin):
        problems.append(
            f"the arm file has arms {sorted(arms)}, binding {binding} has {sorted(pin)}"
        )
    for name, arm in sorted(arms.items()):
        want = pin.get(name)
        if want is not None and arm.rendered_sha256 != want:
            problems.append(
                f"{name}: the arm file declares rendered {arm.rendered_sha256}, the card pins {want} ({binding})"
            )
    checked = arms_mod.check_arms(arms)
    problems += checked["problems"]
    identities: dict[str, Any] = {}
    if not problems:
        for name in sorted(arms):
            ident = spawn_identity(arms_file, arms[name], python=python)
            identities[name] = ident
            problems += identity_problems(ident, arms[name], pin[name], expect_extractor_version)
    return {
        "binding": binding,
        "arms_file": str(arms_file.resolve()),
        "arms_file_sha256": hashlib.sha256(arms_file.read_bytes()).hexdigest(),
        "pins": dict(pin),
        "toml_diffs": checked.get("toml_diffs"),
        "identity": identities,
        "expect_extractor_version": expect_extractor_version,
        "problems": problems,
        "utc": _utc(),
    }


# ---------------------------------------------------------------- start


def _tracked_under(root: Path) -> list[str]:
    """Tracked files under ``root`` (BG.03: a runline never writes a tracked file); [] outside any git checkout."""
    probe = root
    while not probe.exists():
        probe = probe.parent
    p = subprocess.run(
        ["git", "-C", str(probe if probe.is_dir() else probe.parent), "ls-files", "--", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    return [ln for ln in p.stdout.splitlines() if ln.strip()] if p.returncode == 0 else []


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _pid(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def paths(root: Path) -> dict[str, Path]:
    return {
        "launch": root / "launch",
        "state": root / "launch" / "state.json",
        "pid": root / "launch" / "supervisor.pid",
        "done": root / "launch" / "LAUNCH-DONE",
        "logs": root / "local-only" / "launch",
    }


def _opt_value(args: Sequence[str], opt: str) -> str | None:
    """The value of ``opt`` in an argv list (``--opt v`` or ``--opt=v``); the last one wins, as argparse reads it."""
    val: str | None = None
    for i, a in enumerate(args):
        if a == opt and i + 1 < len(args):
            val = args[i + 1]
        elif a.startswith(opt + "="):
            val = a.split("=", 1)[1]
    return val


def parse_child_args(arms_file: Path, root: Path, pt: Sequence[str]) -> argparse.Namespace:
    """Parse a child's argv with the REAL ``tcfa4.cli.parser()`` (review L3): the passed arguments must parse, and
    the launcher-owned values must survive them unchanged (an abbreviation such as ``--ou`` would move ``--out``)."""
    from tcfa4 import cli as cli_mod

    probe_arm, probe_run, probe_out = "A", "1", str(root)
    argv = [
        "run",
        "--arms",
        str(arms_file),
        "--arm",
        probe_arm,
        "--run",
        probe_run,
        "--out",
        probe_out,
        *pt,
    ]
    try:
        ns = cli_mod.parser().parse_args(argv)
    except SystemExit as exc:
        raise Refused(
            f"tcfa4.cli rejects the passed arguments {list(pt)} (argparse exit {exc.code})"
        ) from None
    moved = {
        k: v
        for k, v, want in (
            ("--arms", ns.arms, str(arms_file)),
            ("--arm", ns.arm, probe_arm),
            ("--run", str(ns.run), probe_run),
            ("--out", ns.out, probe_out),
        )
        if v != want
    }
    if moved:
        raise Refused(f"the passed arguments move launcher-owned options {moved}")
    return ns


def build_state(
    arms_file: Path,
    binding: str,
    root: Path,
    tags: Sequence[str],
    passthrough: Sequence[str],
    the_plan: Mapping[str, Any],
    *,
    python: str = sys.executable,
) -> dict[str, Any]:
    """Validate a launch and return its state document. Pure but for file existence reads."""
    pt = list(passthrough)
    if pt and pt[0] == "--":
        pt = pt[1:]
    owned = [o for o in OWNED_OPTIONS if any(a == o or a.startswith(o + "=") for a in pt)]
    if owned:
        raise Refused(f"the launcher sets {owned}; remove them from the passed arguments")
    parsed = parse_child_args(arms_file, root, pt)
    adapter = parsed.adapter
    if adapter == "live" and not os.environ.get("KM_DISPATCH_URL"):
        raise Refused(
            "a live launch needs KM_DISPATCH_URL in this shell (PLANE.06; BG.09: load /etc/km/env)"
        )
    rehearse = bool(parsed.rehearse)
    pin = the_plan["pins"]
    for tag in tags:
        arm, _ = split_tag(tag)
        if arm not in pin:
            raise Refused(f"tag {tag}: arm {arm} is not in binding {binding}")
    if len(set(tags)) != len(tags):
        raise Refused(f"a tag repeats in {list(tags)}")
    cli_out = (root / "rehearse") if rehearse else root
    for tag in tags:
        for f in (cli_out / f"{tag}.run.json", cli_out / "local-only" / f"{tag}.jsonl"):
            if f.exists():
                raise Refused(
                    f"{f} exists: a run is never overwritten; launch the remaining tags only"
                )
    return {
        "arms_file": str(arms_file.resolve()),
        "binding": binding,
        "root": str(root),
        "cli_out": str(cli_out),
        "rehearse": rehearse,
        "tags": list(tags),
        "passthrough": pt,
        "python": python,
        "cwd": os.getcwd(),
        "created_utc": _utc(),
        "plan": dict(the_plan),
    }


def rotate_previous(root: Path) -> Path | None:
    """Move a previous launch's records (state, LAUNCH-DONE, pidfiles, per-tag records, console logs) into
    ``launch/prev-<utc>/`` and ``local-only/launch/prev-<utc>/``: a rehearsal launch on the same root stays readable
    (it is the BG.15 evidence) and ``status`` of the next launch never reads its tags as finished."""
    p = paths(root)
    if not p["launch"].exists():
        return None
    old = [f for f in p["launch"].iterdir() if f.is_file()]
    logs = [f for f in p["logs"].iterdir() if f.is_file()] if p["logs"].exists() else []
    if not old and not logs:
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    dest = p["launch"] / f"prev-{stamp}"
    dest.mkdir()
    for f in old:
        f.replace(dest / f.name)
    if logs:
        ldest = p["logs"] / f"prev-{stamp}"
        ldest.mkdir()
        for f in logs:
            f.replace(ldest / f.name)
    return dest


def start(
    arms_file: Path,
    binding: str,
    root: Path,
    tags: Sequence[str],
    passthrough: Sequence[str],
    *,
    expect_extractor_version: str | None = None,
    pins: Mapping[str, Mapping[str, str]] = PINS,
    python: str = sys.executable,
    pid_wait_s: float = 20.0,
) -> int:
    root = root.resolve()  # every path absolute before anything else (TST.06)
    arms_file = arms_file.resolve()
    tracked = _tracked_under(root)  # before the lock file is written anywhere (BG.03)
    if tracked:
        raise Refused(
            f"{len(tracked)} tracked file(s) under {root} (BG.03): use an untracked run root"
        )
    root.mkdir(parents=True, exist_ok=True)
    lock = root / START_LOCK
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        raise Refused(
            f"the start lock {lock} exists: another start is running (or crashed: remove it by hand)"
        ) from None
    try:
        os.write(fd, f"{os.getpid()} {_utc()}\n".encode())
        os.close(fd)
        return _start_locked(
            arms_file,
            binding,
            root,
            tags,
            passthrough,
            expect_extractor_version=expect_extractor_version,
            pins=pins,
            python=python,
            pid_wait_s=pid_wait_s,
        )
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock.unlink()


def live_recorded_pids(root: Path) -> list[str]:
    """Alive pids the launcher recorded under ``root``: the supervisor's, every ``launch/<tag>.pid`` and every
    ``running`` launch record's (review L2). Read only; nothing is signalled."""
    p = paths(root)
    out: list[str] = []
    if not p["launch"].exists():
        return out
    for f in sorted(p["launch"].glob("*.pid")):
        pid = _pid(f)
        if _pid_alive(pid):
            out.append(f"{f.stem} pid {pid}")
    for f in sorted(p["launch"].glob("*.launch.json")):
        rec = _read(f) or {}
        pid = rec.get("pid")
        if rec.get("state") == "running" and _pid_alive(pid):
            out.append(f"{f.name.removesuffix('.launch.json')} pid {pid} (running)")
    return out


def _start_locked(
    arms_file: Path,
    binding: str,
    root: Path,
    tags: Sequence[str],
    passthrough: Sequence[str],
    *,
    expect_extractor_version: str | None,
    pins: Mapping[str, Mapping[str, str]],
    python: str,
    pid_wait_s: float,
) -> int:
    p = paths(root)
    alive = live_recorded_pids(root)
    if alive:
        raise Refused(f"a recorded launcher process is alive on {root}: {alive}")
    tracked = _tracked_under(root)
    if tracked:
        raise Refused(
            f"{len(tracked)} tracked file(s) under {root} (BG.03): use an untracked run root"
        )
    the_plan = plan(
        arms_file,
        binding,
        expect_extractor_version=expect_extractor_version,
        pins=pins,
        python=python,
    )
    if the_plan["problems"]:
        _print_plan(the_plan)
        raise Refused("the plan has problems; nothing launched")
    state = build_state(arms_file, binding, root, tags, passthrough, the_plan, python=python)
    rotate_previous(root)
    _dump(p["state"], state)
    p["logs"].mkdir(parents=True, exist_ok=True)
    log = (p["logs"] / "supervisor.console.log").open("ab")
    proc = subprocess.Popen(
        [
            "setsid",
            "nohup",
            python,
            "-B",
            "-m",
            "tcfa4.launch",
            "supervise",
            "--state",
            str(p["state"]),
        ],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        close_fds=True,
    )
    log.close()
    deadline = time.monotonic() + pid_wait_s
    while time.monotonic() < deadline and _pid(p["pid"]) is None and proc.poll() is None:
        time.sleep(0.1)
    sup = _pid(p["pid"])
    print(
        f"TCFA4_LAUNCH started supervisor_pid={sup if sup else 'none'} binding={binding} "
        f"tags={','.join(tags)} rehearse={int(state['rehearse'])} root={root}"
    )
    return RC_OK if sup else RC_DEAD


# ---------------------------------------------------------------- supervise (the detached process)

_CURRENT: dict[str, int] = {}


def _on_term(signum: int, _frame: Any) -> None:
    _CURRENT["aborted"] = signum
    _terminate_current()


def _arms_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _terminate_current() -> None:
    child = _CURRENT.get("pid")
    if child:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGTERM)  # the recorded pid only (BG.01)


def supervise(state_file: Path) -> int:
    state = json.loads(state_file.read_text(encoding="utf-8"))
    root = Path(state["root"])
    p = paths(root)
    p["pid"].write_text(f"{os.getpid()}\n", encoding="utf-8")  # BG.08
    signal.signal(signal.SIGTERM, _on_term)
    result = "aborted exception (unknown)"
    try:
        result = _supervise_loop(state, p)
    except BaseException as exc:
        result = f"aborted exception {type(exc).__name__}"
        raise
    finally:
        p["done"].write_text(f"{result} {_utc()}\n", encoding="utf-8")
    return RC_OK if result == "complete" else RC_STOPPED


def _spawn_child(argv: Sequence[str], **kw: Any) -> subprocess.Popen[bytes]:
    """The one place an arm-run child is started (a seam for the abort tests)."""
    return subprocess.Popen(list(argv), **kw)


def _supervise_loop(state: Mapping[str, Any], p: Mapping[str, Path]) -> str:
    arms_file = Path(state["arms_file"])
    want_sha = state["plan"].get("arms_file_sha256")
    pins = state["plan"]["pins"]
    expect_ev = state["plan"].get("expect_extractor_version")
    if _arms_sha(arms_file) != want_sha:
        return f"stopped {state['tags'][0]} rc={RC_REFUSED} (the arms file changed since the plan)"
    arms = arms_mod.load_arms(arms_file)
    for tag in state["tags"]:
        if _CURRENT.get("aborted"):
            return "aborted"
        if _arms_sha(arms_file) != want_sha:
            return f"stopped {tag} rc={RC_REFUSED} (the arms file changed since the plan)"
        name, run = split_tag(tag)
        arm = arms[name]
        rec_path = p["launch"] / f"{tag}.launch.json"
        ident = spawn_identity(arms_file, arm, python=state["python"])
        probs = identity_problems(ident, arm, pins[name], expect_ev)
        argv = [
            state["python"], "-B", "-m", "tcfa4.cli", "run",
            "--arms", state["arms_file"], "--arm", name, "--run", str(run), "--out", state["cli_out"],
            *state["passthrough"],
        ]  # fmt: skip
        rec: dict[str, Any] = {
            "tag": tag,
            "arm": name,
            "run": run,
            "identity": ident,
            "identity_problems": probs,
            "argv": argv,
            "env_km_toml": str(Path(arm.toml).resolve()),
            "started_utc": _utc(),
        }
        if probs:
            rec.update(state="refused", rc=RC_REFUSED, finished_utc=_utc())
            _dump(rec_path, rec)
            return f"stopped {tag} rc={RC_REFUSED}"
        if _CURRENT.get("aborted"):  # review L1: the signal landed during the identity child
            return "aborted"
        p["logs"].mkdir(parents=True, exist_ok=True)
        log = (p["logs"] / f"{tag}.console.log").open("ab")
        child = _spawn_child(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=_child_env(arm),
            cwd=state["cwd"],
        )
        log.close()
        _CURRENT["pid"] = child.pid
        (p["launch"] / f"{tag}.pid").write_text(f"{child.pid}\n", encoding="utf-8")
        rec.update(state="running", pid=child.pid)
        _dump(rec_path, rec)
        if _CURRENT.get("aborted"):  # review L1: the signal landed before the pid was recorded
            _terminate_current()
        rc = child.wait()
        _CURRENT.pop("pid", None)
        rec.update(state="finished", rc=rc, finished_utc=_utc())
        _dump(rec_path, rec)
        if _CURRENT.get("aborted"):
            return "aborted"
        if rc != 0:
            return f"stopped {tag} rc={rc}"
    return "complete"


# ---------------------------------------------------------------- status / wait (files and recorded pids only)


def status(root: Path) -> tuple[int, list[str]]:
    root = root.resolve()
    p = paths(root)
    state = _read(p["state"])
    if not isinstance(state, dict):
        return RC_NOT_STARTED, [f"TCFA4_LAUNCH state=not_started root={root}"]
    lines: list[str] = []
    stopped = False
    for tag in state["tags"]:
        rec = _read(p["launch"] / f"{tag}.launch.json") or {}
        run = _read(Path(state["cli_out"]) / f"{tag}.run.json") or {}
        st = rec.get("state", "pending")
        alive = _pid_alive(rec.get("pid")) if st == "running" else False
        ledger = run.get("ledger") or {}
        rc = rec.get("rc")
        if rc not in (None, 0):
            stopped = True
        lines.append(
            f"TCFA4_LAUNCH_TAG tag={tag} state={st} rc={'-' if rc is None else rc} "
            f"child_alive={int(alive)} run_state={run.get('state', '-')} calls={ledger.get('calls', '-')} "
            f"voids={len(run.get('voids') or []) if run else '-'}"
        )
    sup = _pid(p["pid"])
    sup_alive = _pid_alive(sup)
    done = p["done"].read_text(encoding="utf-8").strip() if p["done"].exists() else ""
    if done.startswith("complete"):
        rc_all = RC_OK
    elif done:
        rc_all = RC_STOPPED
    elif sup_alive:
        rc_all = RC_RUNNING
    else:
        rc_all = RC_DEAD
    if stopped and rc_all == RC_OK:
        rc_all = RC_STOPPED
    lines.append(
        f"TCFA4_LAUNCH supervisor_pid={sup or '-'} supervisor_alive={int(sup_alive)} "
        f"done={done.replace(' ', '_') or 'no'} rc={rc_all}"
    )
    return rc_all, lines


def wait(
    root: Path,
    max_s: float = WAIT_BOUND_S,
    poll_s: float = POLL_S,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    if max_s > WAIT_BOUND_S:
        raise Refused(
            f"--max-s {max_s} > {WAIT_BOUND_S}: a foreground poll stays under 9 minutes (BG.07)"
        )
    end = clock() + max_s
    rc, lines = status(root)
    while rc == RC_RUNNING and clock() < end:
        time.sleep(min(poll_s, max(0.0, end - clock())))
        rc, lines = status(root)
    print("\n".join(lines))
    return rc


# ---------------------------------------------------------------- the runline


def _print_plan(res: Mapping[str, Any]) -> None:
    for name, ident in sorted((res.get("identity") or {}).items()):
        print(
            f"TCFA4_ARM_IDENTITY arm={name} pid={ident.get('pid')} rendered={ident.get('rendered_sha256')} "
            f"toml_sha256={ident.get('toml_sha256')} first_class={','.join(ident.get('first_class') or [])} "
            f"EXTRACTOR_VERSION={ident.get('extractor_version_code')} "
            f"toml_extractor_version={ident.get('extractor_version_toml')}"
        )
    for prob in res.get("problems") or []:
        print(f"PROBLEM: {prob}")
    print(
        f"TCFA4_LAUNCH_PLAN binding={res.get('binding')} arms={','.join(sorted(res.get('pins') or {}))} "
        f"problems={len(res.get('problems') or [])}"
    )


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tcfa4.launch")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "start"):
        s = sub.add_parser(name)
        s.add_argument("--arms", required=True, type=Path)
        s.add_argument("--binding", required=True, choices=sorted(PINS))
        s.add_argument("--expect-extractor-version")
        if name == "plan":
            s.add_argument("--out", type=Path, help="also write the plan JSON here")
        else:
            s.add_argument("--out", required=True, type=Path, help="the tcfa4 run root (cli --out)")
            s.add_argument("--tags", help="comma list, default the binding's runbook order")
            s.add_argument(
                "passthrough", nargs=argparse.REMAINDER, help="-- <tcfa4.cli run arguments>"
            )
    i = sub.add_parser("identity")
    i.add_argument("--arms", required=True, type=Path)
    i.add_argument("--arm", required=True, choices=arms_mod.ARM_NAMES)
    v = sub.add_parser("supervise")
    v.add_argument("--state", required=True, type=Path)
    for name in ("status", "wait"):
        s = sub.add_parser(name)
        s.add_argument("--out", required=True, type=Path)
        if name == "wait":
            s.add_argument("--max-s", type=float, default=WAIT_BOUND_S)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.cmd == "identity":
            ident = process_identity(args.arms, args.arm)
            print("TCFA4_IDENTITY " + json.dumps(ident, sort_keys=True))
            return RC_OK if not ident["problems"] else RC_REFUSED
        if args.cmd == "plan":
            res = plan(
                args.arms, args.binding, expect_extractor_version=args.expect_extractor_version
            )
            if args.out:
                _dump(args.out.resolve(), res)
            _print_plan(res)
            return RC_OK if not res["problems"] else RC_REFUSED
        if args.cmd == "start":
            tags = args.tags.split(",") if args.tags else list(DEFAULT_ORDER[args.binding])
            return start(
                args.arms,
                args.binding,
                args.out,
                tags,
                args.passthrough,
                expect_extractor_version=args.expect_extractor_version,
            )
        if args.cmd == "supervise":
            return supervise(args.state)
        if args.cmd == "status":
            rc, lines = status(args.out)
            print("\n".join(lines))
            return rc
        if args.cmd == "wait":
            return wait(args.out, args.max_s)
    except (Refused, ValueError, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return RC_REFUSED
    return RC_REFUSED


if __name__ == "__main__":
    sys.exit(main())
