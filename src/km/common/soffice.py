"""The one launcher for headless LibreOffice — always inside an EMPTY network namespace, always on a FRESH profile.

Locality (NFR-1, invariant 6; registry row OI-915): LibreOffice fetches an address that a document names (a linked
picture, an OLE link) while it loads the document. The conversion route therefore never starts ``soffice`` on the host
network: every command line built here is prefixed with :data:`NO_NETWORK_PREFIX`, which starts the process as the
calling user in a new network namespace that has no interface up and no route. A lookup or a connect inside it fails
at once (errno 101) and nothing is sent; a listener on the host's own loopback is not reachable either. ``unshare``
without ``--fork`` replaces itself with the command, so the pid, the exit status and the timeout kill are those of
``soffice`` exactly as before.

A fresh profile per call: LibreOffice hands a second start on the SAME profile directory to the instance that already
runs there, over a pipe in the file system, which a network namespace does not close. If that instance was started
outside the namespace, the "isolated" conversion would be served by it, with network. :func:`run_convert` therefore
creates a new, empty profile directory for every conversion and removes it afterwards: no conversion can meet a
running instance, no caller can hand it a shared profile, and no profile directory is left behind.

A timeout ends the WHOLE conversion (registry row OI-945): ``soffice`` is a wrapper that starts ``soffice.bin`` as its
own child, and a kill of the started process alone left a hung ``soffice.bin`` alive for minutes, holding memory and its
profile directory until the worker unit restarted. Every conversion therefore starts in a SESSION OF ITS OWN (its
process group id is its pid, never the worker's), and on a timeout - or any other way out of the wait - the launcher
sends SIGKILL to that recorded process group (``os.killpg`` on the pgid it started; never a name or a pattern) before
the started process is reaped, so the group id cannot have been reused. A process that left the group by starting a
session of its own would escape this kill; LibreOffice does not: on this host (2026-11-17) ``oosplash`` and both
``soffice.bin`` processes of a real conversion carried the started pid as their pgid, and none was left after a forced
timeout (lane psp-ing REPORT, OI-945).

Fail closed: a host that cannot create the namespace (or has no ``soffice``) raises :class:`ConverterUnavailable`.
It is a HOST fault, never a document fault: a caller must not turn it into a CORRUPT quarantine. ``unshare`` never
starts the command when it cannot create the namespaces, so a conversion this module STARTS never has a network.
The namespace forms raise the subclass :class:`ConverterIsolationUnavailable` (owner ruling R-142-75: "converter
isolation unavailable" joins R-131-1's closed set of pause-without-penalty faults — the job waits without spending an
attempt, one admin alert, and resumes when isolation is back; ``km.orchestrator.outage`` reads its ``config_fault``).

Host requirement: ``unshare`` from util-linux 2.34 or later (``--map-current-user``) and user namespaces that an
unprivileged user may create. ``km status`` reports it (the line "converter network isolation").

Every start of LibreOffice in this repository goes through :func:`run_convert`;
``tests/unit/test_soffice_call_sites.py`` keeps new call sites out.
"""

from __future__ import annotations

import errno
import logging
import os
import signal
import subprocess
import tempfile
from pathlib import Path

_log = logging.getLogger(__name__)

#: Starts the command that follows as the calling user in a new user namespace and a new, empty network namespace.
#: Needs no privilege and works under ``NoNewPrivileges=true``.
NO_NETWORK_PREFIX: tuple[str, ...] = ("unshare", "--user", "--map-current-user", "--net", "--")

#: Prefix of the per-call profile directory (under the process's temporary directory: the private /tmp in a worker).
PROFILE_DIR_PREFIX = "km-lo-profile-"

#: ``unshare`` exits with these when it could not execute the command it was given (126 not executable, 127 not found).
_EXEC_FAILED = frozenset({126, 127})
#: How every message of ``unshare`` itself begins (util-linux prints its own name first). It execs the command only
#: after the namespaces exist, so a non-zero exit with this on stderr means LibreOffice was never started.
_UNSHARE_SAID = b"unshare: "
_PROBE_TIMEOUT_S = 30
#: errno values with which ``execve`` refuses to RUN a binary (review r1 MAJOR-1: not only ENOENT — an AppArmor or
#: no-exec denial is EACCES / EPERM). ``subprocess`` reports such a child exec failure with the executable as
#: ``filename``; a FORK failure in the parent (EAGAIN / ENOMEM) carries none and is a host resource fault, not this.
_EXEC_ERRNOS = frozenset(
    {
        errno.ENOENT,
        errno.EACCES,
        errno.EPERM,
        errno.ENOEXEC,
        errno.ENOTDIR,
        errno.ELOOP,
        errno.ENAMETOOLONG,
        errno.ELIBBAD,
    }
)
_TAIL_CHARS = 300
#: After the group kill, how long the launcher still reads the pipes. Every holder of the pipes is in the killed group,
#: so they close at once; a holder that escaped the group cannot block the worker past this.
_DRAIN_AFTER_KILL_S = 10


#: Owner ruling R-142-75: the configuration-fault name of "converter isolation unavailable" — a member of the closed
#: set ``km.orchestrator.outage.CONFIG_FAULTS`` and the tail of its admin alert key
#: (``orchestrator.config:converter_isolation_unavailable``).
ISOLATION_FAULT = "converter_isolation_unavailable"


class ConverterUnavailable(RuntimeError):
    """LibreOffice cannot be started without network on this host (no ``unshare``, user namespaces refused, or no
    ``soffice``). A host configuration fault: the document is untouched and is NEVER quarantined for it. This plain
    class (no ``soffice`` inside the namespace) fails the attempt, charged; the namespace forms raise
    :class:`ConverterIsolationUnavailable`."""


class ConverterIsolationUnavailable(ConverterUnavailable):
    """The empty network namespace could not be made on this host (``unshare`` missing or not executable,
    ``unshare`` refused, or the namespace probe fails), so LibreOffice was NOT started. Owner ruling R-142-75: a
    ruled configuration fault of ours — the job re-queues FREE (attempts unchanged), paced at ``hold_s``, one admin
    alert; the first conversion started in the namespace afterwards closes the alert. ``config_fault`` is what
    ``km.orchestrator.outage`` classifies by."""

    config_fault: str = ISOLATION_FAULT


def convert_argv(
    src: Path, target: str, outdir: Path, *, profile_dir: Path, isolate: bool = True
) -> list[str]:
    """The pinned command line: ``[unshare …] soffice --headless -env:UserInstallation=… --convert-to T --outdir D SRC``.

    Pure: it builds the list and starts nothing. Conversions are started by :func:`run_convert`, which owns the
    profile directory; the one other caller is the control leg of the locality test, which needs a command line
    WITHOUT the prefix on a profile of its own. ``isolate=False`` exists only for that control leg: no call under
    ``src/``, ``eval/tools/`` or ``scripts/`` passes it (pinned by ``tests/unit/test_soffice_call_sites.py``).
    """
    cmd = [
        "soffice",
        "--headless",
        # A file URI, percent-encoded: LibreOffice decodes the argument, so a bare path with a blank, a '#' or a
        # '%' in it names another directory (or none). For a path of plain characters the two are the same text.
        f"-env:UserInstallation={profile_dir.absolute().as_uri()}",
        "--convert-to",
        target,
        "--outdir",
        str(outdir),
        str(src),
    ]
    return [*NO_NETWORK_PREFIX, *cmd] if isolate else cmd


def _tail(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").strip()[-_TAIL_CHARS:]


def _exec_failed(exc: OSError, argv0: str) -> bool:
    """True when ``exc`` says the binary ``argv0`` could not be EXECUTED (never a fork / resource failure)."""
    return exc.errno in _EXEC_ERRNOS and exc.filename == argv0


def sandbox_fault() -> str | None:
    """None when this process can start a command in an empty network namespace, else the reason. Never raises."""
    try:
        proc = subprocess.run(
            [*NO_NETWORK_PREFIX, "true"], capture_output=True, timeout=_PROBE_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return _tail(proc.stderr) or f"exit status {proc.returncode}"
    return None


def _kill_group(pgid: int) -> None:
    """SIGKILL every process of the conversion's own group (``pgid`` is the pid the launcher started). Never raises
    for a group that has already ended."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        # a member we may not signal (review D-114 N1): logged, never raised over the conversion's own outcome
        _log.warning("converter process group %d: SIGKILL refused (%s)", pgid, exc)


def _run_group(
    cmd: list[str], *, capture_output: bool, timeout: float, check: bool
) -> subprocess.CompletedProcess[bytes]:
    """``subprocess.run`` for one conversion, with the started process leading a NEW SESSION (so a new process group
    whose id is its pid), and the WHOLE group killed on a timeout or any other exception (OI-945).

    The kill comes BEFORE the started process is reaped: until then its pid cannot be handed to another process, so the
    recorded pgid still names this conversion's group and nothing else. ``subprocess.TimeoutExpired`` is re-raised
    with the same command and timeout as ``subprocess.run`` gives (callers depend on that contract), carrying whatever
    output was read. An ``OSError`` from the start (a binary that cannot be executed) propagates unchanged: nothing was
    started, so there is no group to kill.
    """
    pipe = subprocess.PIPE if capture_output else None
    with subprocess.Popen(cmd, stdout=pipe, stderr=pipe, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_group(proc.pid)
            try:
                out, err = proc.communicate(timeout=_DRAIN_AFTER_KILL_S)
            except subprocess.TimeoutExpired:
                out, err = exc.output, exc.stderr
            raise subprocess.TimeoutExpired(proc.args, timeout, output=out, stderr=err) from None
        except BaseException:
            _kill_group(proc.pid)
            raise
    retcode = proc.returncode
    if check and retcode:
        raise subprocess.CalledProcessError(retcode, proc.args, output=out, stderr=err)
    return subprocess.CompletedProcess(proc.args, retcode, out, err)


def run_convert(
    src: Path, target: str, outdir: Path, *, timeout_s: int, isolate: bool = True
) -> subprocess.CompletedProcess[bytes]:
    """Run one conversion on a fresh profile directory and return the finished process. The caller judges the exit
    status and looks for the output file. The profile directory is removed on every way out.

    Raises :class:`ConverterUnavailable` when the failure is the HOST's: the first binary of the command line cannot
    be executed (missing, EACCES, ENOEXEC, …; a fork failure propagates unchanged), ``unshare`` could not execute
    ``soffice`` (exit 126 / 127), ``unshare`` itself reported a failure on stderr, or — checked only after a non-zero
    exit, so a healthy conversion pays nothing — the empty-namespace probe fails. All but the 126 / 127 form (the
    namespace WAS made) raise the subclass :class:`ConverterIsolationUnavailable` (R-142-75). With ``isolate`` True, a
    RETURN means no isolation fault was SEEN: either the namespace was made, or a transient refusal whose stderr did
    not begin with ``unshare: `` was followed by a healthy probe (review r1 NIT-4). ``subprocess.TimeoutExpired``
    propagates unchanged, after the conversion's whole process group was killed (OI-945). It takes no profile argument
    on purpose.
    """
    with tempfile.TemporaryDirectory(
        prefix=PROFILE_DIR_PREFIX, ignore_cleanup_errors=True
    ) as profile:
        cmd = convert_argv(src, target, outdir, profile_dir=Path(profile), isolate=isolate)
        try:
            proc = _run_group(cmd, capture_output=True, timeout=timeout_s, check=False)
        except OSError as exc:
            if not _exec_failed(exc, cmd[0]):
                raise  # a fork / resource failure: not an isolation fault (review r1 MAJOR-1), unchanged
            # With the prefix the first binary is `unshare` and it could not be executed (missing, EACCES, ENOEXEC, …):
            # no namespace can be made (R-142-75). Without it (the locality test's control leg only) it is `soffice`,
            # the plain host fault.
            cls = ConverterIsolationUnavailable if isolate else ConverterUnavailable
            raise cls(f"cannot start the converter: {type(exc).__name__}: {exc}") from exc
    if proc.returncode in _EXEC_FAILED:
        raise ConverterUnavailable(
            f"the converter could not be executed (exit {proc.returncode}): {_tail(proc.stderr)}"
        )
    if proc.returncode != 0 and isolate:
        if proc.stderr.lstrip().startswith(_UNSHARE_SAID):
            # also when the refusal was TRANSIENT and the probe below would find the host healthy again
            raise ConverterIsolationUnavailable(
                f"`unshare` itself failed, so LibreOffice was NOT started: {_tail(proc.stderr)}"
            )
        fault = sandbox_fault()
        if fault is not None:
            raise ConverterIsolationUnavailable(
                f"no empty network namespace on this host, so LibreOffice was NOT run with network: {fault}"
            )
    return proc
