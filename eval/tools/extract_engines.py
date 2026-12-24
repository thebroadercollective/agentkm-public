"""The EXTRACT ENGINE SET, read from ``km.toml`` — never hardcoded (OI-434, 2026-09-20).

Why this module exists. Until 2026-09-20 the machine served TWO extract engines
(``km-extract-1`` on gpu-a, ``km-extract-2`` on gpu-b) and a dozen eval tools carried that
pair as a literal: ``--aliases`` defaults, sampler alias lists, "8 x served engines" width
arithmetic. The owner then re-served extraction as ONE tensor-parallel engine spanning both
GPUs at ``--max-num-seqs 16`` and retired ``km-extract-2`` (OI-434, session 100). Every one of
those literals became a false statement about the plane, and two of them became silent
defects: a default alias list naming an engine nothing answers on, and a width derived as
``8 x engines`` on an engine whose cap is 16.

The rule this module implements is the one
:func:`km.claims.adjudication.campaign.phase_endpoints` already states for the adjudication
plane ("v1 hardcoded ``km-extract-2`` with a comment naming a machine that no longer exists;
this resolves ``[extraction].endpoints``"): **the served set is a CONFIG READING**, so a
re-serve moves the tools with it and no tool has to be edited again.

Two readings, kept apart on purpose:

* :func:`configured_extract_aliases` — WHICH engines (``[extraction].endpoints``), the same
  key ``km.claims.extract`` routes on;
* :func:`engine_caps` / :func:`pool_width` — HOW WIDE, from the DISPATCHER's own configuration
  (``km.dispatch.config.load_dispatch``, via `campaign.cap_of`), because admission is the
  dispatcher's and a per-engine 8 was only ever true of the old serve.

Nothing here probes the plane or the running dispatcher. The RUNNING ``km-dispatch`` carries
whatever it loaded at its last restart and can disagree with km.toml (CLAUDE.md); these are
CONFIG readings and every caller that needs the live picture still takes its own
``/status`` snapshot.

READ-ONLY: no database, no model call, no network.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "RETIRED_ALIASES",
    "ExtractEnginesUnreadable",
    "configured_extract_aliases",
    "engine_caps",
    "extract_alias_csv",
    "pool_width",
    "retired_note",
]

#: Aliases that ONCE served extraction and no longer do. A frozen record (a run manifest, a
#: gateway ledger, an endpoint pin) may legitimately name one; a LIVE runline may not, and a
#: tool that meets one in a live position says so by name rather than silently substituting
#: the surviving engine — the substitution would break exactly the endpoint control
#: (OI-69/OI-319) the pin exists to hold. ⚠ R-118-1 (owner, session 118) RE-SERVED km-extract-2
#: (one engine per gpu-host GPU): every caller asks :func:`retired_note` only for an alias that is
#: NOT in the live ``[extraction].endpoints`` (``ab_extract_driver._endpoint_refusal``), so while
#: km.toml lists it the note never fires; the tuple stays as the record of the OI-434 window.
#: R-146-25 (owner, session 146, 2026-12-06): km.toml no longer lists km-extract-2 (one data-parallel
#: km-extract-1 engine across both GPUs), so the note fires again for a live position naming it.
RETIRED_ALIASES: tuple[str, ...] = ("km-extract-2",)

#: What a cap falls back to when the dispatcher configuration cannot answer for an engine.
#: `hostprobe.DEFAULT_HOST_CEILING`'s value and km.toml's "an engine on an unlisted unit
#: defaults to 8" — the conservative direction: under-admitting is a slow run, over-admitting
#: is a measurement of vLLM's queue.
FALLBACK_CAP = 8


class ExtractEnginesUnreadable(RuntimeError):
    """``[extraction].endpoints`` could not be read — never silently defaulted."""


def _toml(toml: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The parsed km.toml: the caller's mapping, else `load_config`'s.

    A `Config` OBJECT carries the parse on ``.toml``; a caller (or a test) that has stubbed
    `km.common.config.load_config` may hand back the parsed mapping itself. Both are read,
    because the alternative is an ``AttributeError`` from inside an argparse default.
    """
    if toml is not None:
        return dict(toml)
    from km.common.config import load_config

    cfg = load_config()
    data = getattr(cfg, "toml", None)
    if data is None and isinstance(cfg, Mapping):
        data = cfg
    return dict(data or {})


def configured_extract_aliases(toml: Mapping[str, Any] | None = None) -> tuple[str, ...]:
    """``[extraction].endpoints``, in file order — the engines extraction is served on.

    ``[extraction].endpoint`` (the pre-OI-102 single-endpoint spelling) is accepted as a
    fallback because `km.claims.extract` still honours it. An EMPTY set raises: a tool that
    invented an alias here would run against a name the dispatcher has no cap or placement
    for, which is the "no cap, no placement" hole OI-382 names.
    """
    ext = dict(_toml(toml).get("extraction") or {})
    raw = ext.get("endpoints")
    # W9EA-455: a STRING (or any non-sequence) would iterate as characters / fail obscurely —
    # `endpoints = "km-extract-1"` used to read as twelve one-letter engines. Refuse by name.
    if raw is not None and (isinstance(raw, str | bytes) or not isinstance(raw, Sequence)):
        raise ExtractEnginesUnreadable(
            f"km.toml `[extraction].endpoints` must be a list of aliases, got "
            f"{type(raw).__name__} {raw!r}. Refusing to read it as an engine set."
        )
    eps = list(raw or [])
    if not eps and ext.get("endpoint"):
        eps = [ext["endpoint"]]
    aliases = tuple(str(e) for e in eps if str(e))
    if not aliases:
        raise ExtractEnginesUnreadable(
            "km.toml carries no `[extraction].endpoints` (nor a legacy `endpoint`) — there is "
            "no extract engine set to read. Refusing to invent one."
        )
    return aliases


def extract_alias_csv(toml: Mapping[str, Any] | None = None) -> str:
    """:func:`configured_extract_aliases` as the comma-separated form every ``--aliases`` flag
    takes.

    Called in the COMMAND BODY (``args.aliases or extract_alias_csv()``), never as an argparse
    ``default=``: `model_validator.__main__.build_parser` builds every subcommand, so a default
    that reads config would make ``--help`` and every sibling subcommand hostage to the config
    being readable (round-1 F5 corrects an earlier docstring here that said the opposite)."""
    return ",".join(configured_extract_aliases(toml))


def engine_caps(
    aliases: Sequence[str],
    toml: Mapping[str, Any] | None = None,
    *,
    phase: str | None = None,
    fallback: int = FALLBACK_CAP,
) -> dict[str, int]:
    """``{alias: the dispatcher's own per-engine cap}``.

    Resolved exactly as ``km-dispatch`` resolves it (`campaign.cap_of`: an explicit
    ``[dispatch.engines].<alias>.cap`` wins, else the engine's GPU row in
    ``[hosts.ceilings]``). An alias the phase's engine map does not carry — a RETIRED one, or
    a retrieval alias read under the ingestion phase — has no cap, and that is reported as
    ``fallback`` rather than raised: these callers are measuring harnesses whose width is a
    posture, not an admission authority (the dispatcher refuses over-admission itself).
    """
    from km.claims.adjudication.campaign import cap_of

    out: dict[str, int] = {}
    for alias in aliases:
        try:
            out[alias] = int(cap_of(alias, toml, phase=phase))
        except Exception:  # noqa: BLE001 — a width reading, never a gate (campaign raises ValueError)
            out[alias] = int(fallback)
    return out


def pool_width(
    aliases: Sequence[str],
    toml: Mapping[str, Any] | None = None,
    *,
    phase: str | None = None,
    fallback: int = FALLBACK_CAP,
) -> int:
    """The self-load width that saturates ``aliases`` — the SUM of their dispatcher caps.

    Until OI-434 every caller wrote ``8 * len(aliases)``, which was the same number while both
    extract engines were capped at 8 and is wrong on a cap-16 engine in BOTH directions (a
    two-engine set of caps 8+16 would be under-loaded; the one-engine set would be loaded to
    half its cap). Never below one engine's cap: a width of 0 is not a posture.
    """
    caps = engine_caps(aliases, toml, phase=phase, fallback=fallback)
    return max(sum(caps.values()), int(fallback)) if caps else int(fallback)


def retired_note(alias: str) -> str:
    """The one sentence a tool prints when a LIVE position names a retired alias, or ``""``."""
    if alias not in RETIRED_ALIASES:
        return ""
    return (
        f"{alias} is not in the configured [extraction].endpoints (it was RETIRED by OI-434 "
        "2026-09-20 .. 2026-10-02, re-served by R-118-1 and removed again by R-146-25 on 2026-12-06; "
        "this km.toml does not list it). "
        "Nothing answers on an unconfigured alias, and "
        "nothing here substitutes the surviving engine for it — a substituted endpoint breaks "
        "the endpoint control (OI-69 / OI-319) a pin exists to hold."
    )
