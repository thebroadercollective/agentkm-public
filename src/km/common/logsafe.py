"""Log a piece of document or model text by its SHAPE, never its content (OI-1188 G2; controller D-1696).

The journal sits outside every personal store and no purge reaches it (owner R-141b-3, R-141b-10), and corpus text in
it is a hygiene gap on the corpus plane too. A log line that needs to say WHICH text it is about names it by its row
id where one exists (a claim id, a document sha with its page) and otherwise by its LENGTH. :func:`text_shape` (the
length and a short sha256 prefix, so two lines about the same text can be matched) is for LONG free text only, a model
reply: an unsalted hash of a SHORT string (an entity name, an identifier of a known kind) could be reversed by
enumerating candidates, so such strings are logged by length alone.

An exception's MESSAGE is such text (OI-1196): a stage failure's message can quote a model reply, a chunk or an HTTP
body, so a journal line names an exception by :func:`exc_shape` (one line) or :func:`exc_trace` (a traceback whose
frames, classes and text-free codes are kept and every message is withheld, its length alone kept). A raise that
must describe an HTTP body names it by :func:`text_shape` and its status code, never by a slice of the body.

LIMIT (stated; REVIEW-PRIV2 F-7): the three HTTP bodies named by :func:`text_shape` in ``km.common.llm`` (a malformed
SSE frame, a non-JSON rerank body, a visual-embed 400 body) can be SHORT, against the rule above. Accepted: a vLLM SSE
frame carries a random completion id and a timestamp, so its digest cannot be enumerated, and an error body is server
text; a short body that IS a short secret would be enumerable from its digest.
"""

from __future__ import annotations

import errno
import hashlib
import re
from collections import deque

__all__ = ["detach", "exc_shape", "exc_trace", "text_shape", "value_shape"]


def text_shape(value: object) -> str:
    """``"<n> chars, sha256 <12 hex>"`` for a string (``"None"`` for None, ``"<type>"`` for any other object). Never
    raises: a lone surrogate is hashed with backslash escapes."""
    if value is None:
        return "None"
    if not isinstance(value, str):
        return f"<{type(value).__name__}>"
    digest = hashlib.sha256(value.encode("utf-8", "backslashreplace")).hexdigest()[:12]
    return f"{len(value)} chars, sha256 {digest}"


def value_shape(value: object) -> str:
    """A scalar read from a response, for a message: a number, a bool or None as itself; a string by its LENGTH alone
    (``"<str: n chars>"``: a field expected to be a number is short, and a short string is never hashed, see above);
    anything else by its type (``"<dict>"``). For a field the caller expected to be a number (a rerank index or
    score) and must report when it is not. Never raises."""
    if value is None or isinstance(value, bool | int | float):
        return repr(value)
    if isinstance(value, str):
        return f"<str: {len(value)} chars>"
    return f"<{type(value).__name__}>"


def exc_shape(exc: BaseException) -> str:
    """An exception by its CLASS, plus the errno name of an ``OSError`` (``"OSError ENOSPC"``: ENOSPC told apart from
    EACCES without any text). Never ``str(exc)`` / ``repr(exc)``: a ``UnicodeEncodeError``'s repr quotes the whole
    string it failed on, and an ``OSError``'s message can carry a path. Never raises."""
    name = type(exc).__name__
    code = getattr(exc, "errno", None) if isinstance(exc, OSError) else None
    if isinstance(code, int):
        return f"{name} {errno.errorcode.get(code, str(code))}"
    return name


#: :func:`exc_trace`'s bounds: chain links (``__cause__`` / ``__context__``), frames per link, sub-exceptions per group.
#: Past a bound it keeps the HEAD and the TAIL, never only the head (REVIEW-PRIV2 F-1): of the frames, the outermost
#: :data:`TRACE_HEAD_FRAMES` and the innermost rest (the RAISE SITE is the innermost frame, the operator's main clue once
#: the message is withheld); of the links, the newest ``TRACE_MAX_LINKS - 1`` and the OLDEST one (the root cause), found
#: by a walk bounded at :data:`TRACE_WALK_LINKS`.
TRACE_MAX_LINKS = 8
TRACE_MAX_FRAMES = 40
TRACE_HEAD_FRAMES = 5
TRACE_WALK_LINKS = 256
TRACE_MAX_GROUP = 8
_SQLSTATE = re.compile(r"[0-9A-Z]{5}")


def _codes(exc: BaseException) -> list[str]:
    """The text-free codes an operator reads a failure by: the errno name of an ``OSError``, the HTTP status of an
    exception carrying a response (``httpx.HTTPStatusError``), the SQLSTATE of a database error (psycopg's
    ``sqlstate``, or SQLAlchemy's wrapped ``orig.sqlstate``). Each is read defensively and VALIDATED to its code shape
    (an int, five upper-case alphanumerics), so a text-bearing attribute can never pass as a code."""
    out: list[str] = []
    code = getattr(exc, "errno", None) if isinstance(exc, OSError) else None
    if isinstance(code, int) and not isinstance(code, bool):
        out.append(errno.errorcode.get(code, str(code)))
    try:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    except Exception:  # noqa: BLE001 -- httpx raises RuntimeError for a response it was never given
        status = None
    if isinstance(status, int) and not isinstance(status, bool):
        out.append(f"HTTP {status}")
    for holder in (exc, getattr(exc, "orig", None)):
        try:
            state = getattr(holder, "sqlstate", None)
        except Exception:  # noqa: BLE001 -- a code read never fails the line
            state = None
        if isinstance(state, str) and _SQLSTATE.fullmatch(state):
            out.append(f"SQLSTATE {state}")
            break
    return out


def _qualname(exc: BaseException) -> str:
    cls = type(exc)
    mod = getattr(cls, "__module__", None)
    name = getattr(cls, "__qualname__", None) or cls.__name__
    return name if mod in (None, "builtins") else f"{mod}.{name}"


def _withheld(exc: BaseException) -> str:
    """``"<Class> [codes]: <message withheld: n chars>"``. ``str(exc)`` is called only to measure it (a raising
    ``__str__`` is reported, never propagated); notes are counted, never printed."""
    try:
        size = f"{len(str(exc))} chars"
    except Exception:  # noqa: BLE001 -- an unprintable message is still a failure to report
        size = "unreadable"
    notes = getattr(exc, "__notes__", None)
    tail = f", {len(notes)} note(s) withheld" if isinstance(notes, list) and notes else ""
    codes = " ".join(_codes(exc))
    return f"{_qualname(exc)}{' ' + codes if codes else ''}: <message withheld: {size}{tail}>"


def _frames(exc: BaseException) -> list[str]:
    """The link's frames, outermost first; past :data:`TRACE_MAX_FRAMES`, the outermost :data:`TRACE_HEAD_FRAMES` and
    the innermost rest (the raise site included), with the count omitted between them."""
    head: list[str] = []
    tail: deque[str] = deque(maxlen=TRACE_MAX_FRAMES - TRACE_HEAD_FRAMES)
    tb = exc.__traceback__
    seen = 0
    while tb is not None:
        seen += 1
        code = tb.tb_frame.f_code
        name = getattr(code, "co_qualname", code.co_name)
        line = f'  File "{code.co_filename}", line {tb.tb_lineno}, in {name}'
        if seen <= TRACE_HEAD_FRAMES:
            head.append(line)
        else:
            tail.append(line)
        tb = tb.tb_next
    if seen <= TRACE_MAX_FRAMES:
        return head + list(tail)
    return [
        *head,
        f"  ... {seen - TRACE_MAX_FRAMES} frame(s) omitted (the outermost {TRACE_HEAD_FRAMES} and the innermost "
        f"{TRACE_MAX_FRAMES - TRACE_HEAD_FRAMES} are kept)",
        *tail,
    ]


def exc_trace(exc: BaseException) -> str:
    """A traceback in Python's own layout (oldest link first, "the above exception was the direct cause of ..."),
    with every frame's file, line and function and every link's class and :func:`_codes`, and EVERY MESSAGE WITHHELD:
    its length alone is kept (OI-1196: an exception message can quote a model reply, a chunk or an HTTP body, and a
    short one must not be hashed, see the module docstring). No source line is printed (the file on disk may differ
    from the code the worker runs). An exception group lists its members by class, codes and length.

    Total: never raises (a raising ``__str__``, a cyclic chain, a missing traceback, an attribute that raises), and
    bounded (:data:`TRACE_MAX_LINKS` links: the root cause and the newest ones; :data:`TRACE_MAX_FRAMES` frames per
    link: the outermost few and the innermost, the raise site included; :data:`TRACE_MAX_GROUP` members), so the
    failure path that logs it can always go on to its transition."""
    try:
        return _trace(exc)
    except Exception:  # noqa: BLE001 -- last resort: the class alone
        return f"{type(exc).__name__}: <message withheld; the trace could not be rendered>"


def detach(raised: BaseException, target: BaseException) -> None:
    """Cut the link through which Python's default printer (an uncaught exception's traceback, ``log.exception``)
    would reach ``target`` from ``raised``: walking the path that printer follows (``__cause__``, else an unsuppressed
    ``__context__``), the first link pointing at ``target`` loses it (a context is suppressed; a cause is cleared
    and the context suppressed). For an exception raised while ``target`` was being handled, whose message must not
    be printed (OI-1196: a library error re-raised FROM a driver error that was itself raised inside the handler
    carries ``target`` one or more links down, not on the outer exception). Bounded, cycle-guarded; never raises;
    nothing else about ``raised`` changes.

    LIMITS (stated; REVIEW-PRIV2 F-8): the MEMBERS of an exception group are not walked, and Python's printer prints
    them, so a group raised while ``target`` was handled can still print ``target`` through a member's context
    (unreachable today: no ExceptionGroup / TaskGroup under src/km, and the transitions it guards are sync SQLAlchemy
    and httpx); and the walk stops after ``4 * TRACE_MAX_LINKS`` links (a chain that deep is not realistic)."""
    try:
        seen: set[int] = set()
        link: BaseException | None = raised
        while (
            link is not None
            and link is not target
            and id(link) not in seen
            and len(seen) < 4 * TRACE_MAX_LINKS
        ):
            seen.add(id(link))
            if link.__cause__ is target:
                link.__cause__ = None
                link.__suppress_context__ = True
                return
            if link.__cause__ is None and link.__context__ is target:
                link.__suppress_context__ = True
                return
            if link.__cause__ is not None:
                link = link.__cause__
            elif not link.__suppress_context__:
                link = link.__context__
            else:
                link = None
    except Exception:  # noqa: BLE001 -- a printing aid never fails the raise it rides on
        return


_CAUSE = "\nThe above exception was the direct cause of the following exception:\n"
_CONTEXT = "\nDuring handling of the above exception, another exception occurred:\n"


def _trace(exc: BaseException) -> str:
    # newest first: (link, the separator printed AFTER it, leading to the next-newer link)
    chain: list[tuple[BaseException, str]] = [(exc, "")]
    seen = {id(exc)}
    unwalked = False  # the walk bound was reached: the oldest link found is not the root cause
    while True:
        link = chain[-1][0]
        if link.__cause__ is not None:
            older, sep = link.__cause__, _CAUSE
        elif link.__context__ is not None and not link.__suppress_context__:
            older, sep = link.__context__, _CONTEXT
        else:
            break
        if id(older) in seen:  # a cycle: Python's own printer stops here too
            break
        if len(chain) >= TRACE_WALK_LINKS:
            unwalked = True
            break
        seen.add(id(older))
        chain.append((older, sep))
    out: list[str] = []
    if unwalked:
        out.append(
            f"(the chain continues beyond {TRACE_WALK_LINKS} links: the oldest link below is not its root)"
        )
    kept = chain
    if (
        len(chain) > TRACE_MAX_LINKS
    ):  # the oldest link (the root cause) and the newest TRACE_MAX_LINKS - 1
        kept = chain[: TRACE_MAX_LINKS - 1]
        root = chain[-1][0]
        out.extend(_link(root))
        out.append(
            f"\n({len(chain) - TRACE_MAX_LINKS} chained exception(s) omitted between the root cause above and the "
            "newer links below)\n"
        )
    for link, sep in reversed(kept):
        out.extend(_link(link))
        if sep:
            out.append(sep)
    return "\n".join(out)


def _link(link: BaseException) -> list[str]:
    """One link: its frames, its class / codes / withheld message, and a group's members by shape."""
    out: list[str] = []
    frames = _frames(link)
    if frames:
        out.append("Traceback (most recent call last), messages withheld:")
        out.extend(frames)
    out.append(_withheld(link))
    if isinstance(link, BaseExceptionGroup):
        members = link.exceptions
        for i, sub in enumerate(members[:TRACE_MAX_GROUP], 1):
            out.append(f"  +-- member {i}: {_withheld(sub)}")
        if len(members) > TRACE_MAX_GROUP:
            out.append(f"  +-- ... {len(members) - TRACE_MAX_GROUP} more member(s)")
    return out
