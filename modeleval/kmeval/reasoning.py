"""kmeval's reading of km's ONE-place reasoning profile (OI-799, the kmeval half; owner R-142-144).

km decides a chat body's reasoning fields in ONE place, ``km.common.reasoning``: a per-model (gateway alias)
profile table, the code default overlaid by km.toml ``[llm.reasoning]``. Inside a kmeval worker km builds
every body under its PRODUCTION alias (``km-generate``, ``km-extract-1`` ...) and
:class:`~kmeval.capture.CaptureTransport` only rewrites ``model`` afterwards, so the profile a run sends is
the one the run's km.toml gives each alias. This module reads that same table (never a copy of it) so that

* the preflight sends the thinking switch the run will send (:func:`render_fields`; no kmeval module writes a
  reasoning key itself — pinned by ``tests/test_reasoning_profile.py``);
* the daemon REFUSES a run whose profile cannot be resolved (:class:`ReasoningUnresolved`: the pinned km tree
  has no ``km.common.reasoning``, the km.toml cannot be parsed, or its ``[llm.reasoning]`` is malformed);
* the run records which profile each alias got: its name and a digest of all of its fields (:func:`resolve`).

The aliases are :data:`kmeval.capture.identity.ALIASES` — every alias the snapshot can emit (the identity
listener answers for exactly these), so a run's record covers each model its suites use.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kmeval.capture.identity import ALIASES

if TYPE_CHECKING:  # the pinned km tree is imported lazily: an older tree without the module is a refusal
    from km.common.reasoning import ReasoningProfile, ReasoningTable

#: The module the profile comes from (recorded, so a record names its one source).
SOURCE = "km.common.reasoning"
#: alias -> the suite that sends it (``kmeval.capture.invariants``: extract + support-judge on km-extract-*,
#: the
#: composer and the small calls on km-generate, the adjudication passes on km-adjudication).
ALIAS_SUITE: dict[str, str] = {
    "km-extract-1": "extract",
    "km-extract-2": "extract",
    "km-generate": "generate",
    "km-adjudication": "adjudication",
}


class ReasoningUnresolved(RuntimeError):
    """The reasoning profile of a run's aliases cannot be resolved; the run must not start."""


def _plain(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_plain(x) for x in v]
    return v


def profile_fields(profile: ReasoningProfile) -> dict[str, Any]:
    """EVERY field of ``profile`` (``dataclasses.fields``, so a field added later cannot be left out of the
    digest)."""
    return {f.name: _plain(getattr(profile, f.name)) for f in dataclasses.fields(profile)}


def profile_digest(profile: ReasoningProfile) -> str:
    """sha256 of the canonical JSON of :func:`profile_fields` (sorted keys, no whitespace)."""
    raw = json.dumps(profile_fields(profile), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_table(km_toml: str | Path | None) -> ReasoningTable:
    """The table km builds from ``km_toml`` (TOML text, a path to read, or ``None`` = no km.toml: the code
    default).

    Raises :class:`ReasoningUnresolved` — never anything else — when it cannot be built."""
    try:
        from km.common.reasoning import load_reasoning_table
    except ImportError as exc:
        raise ReasoningUnresolved(
            f"the km tree has no {SOURCE} ({type(exc).__name__}: {exc}); a kmeval run needs a km tree that "
            "carries the one-place reasoning profile (OI-799)"
        ) from exc
    data: Mapping[str, Any] | None = None
    if km_toml is not None:
        try:
            text = km_toml.read_text(encoding="utf-8") if isinstance(km_toml, Path) else km_toml
            data = tomllib.loads(text)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise ReasoningUnresolved(f"the km.toml cannot be read: {type(exc).__name__}: {exc}") from exc
    try:
        return load_reasoning_table(data)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ReasoningUnresolved(f"[llm.reasoning] is malformed: {exc}") from exc


def profiles_for(table: ReasoningTable, aliases: tuple[str, ...] = ALIASES) -> dict[str, ReasoningProfile]:
    """alias -> the profile ``table`` gives it. Raises :class:`ReasoningUnresolved` on an alias with no
    profile."""
    out: dict[str, ReasoningProfile] = {}
    for alias in aliases:
        try:
            out[alias] = table.profile_for(alias)
        except (KeyError, TypeError, AttributeError) as exc:
            raise ReasoningUnresolved(f"no reasoning profile resolves for {alias!r}: {exc}") from exc
    return out


def record(table: ReasoningTable, aliases: tuple[str, ...] = ALIASES) -> dict[str, Any]:
    """The run's reasoning record: ``{source, aliases: {alias: {profile, digest}}, profiles: {name: {digest,
    fields}}}``. Plain JSON; the wire fields are configuration, never corpus text."""
    by_alias = profiles_for(table, aliases)
    profiles: dict[str, Any] = {}
    out_aliases: dict[str, Any] = {}
    for alias, p in by_alias.items():
        digest = profile_digest(p)
        out_aliases[alias] = {"profile": p.name, "digest": digest}
        profiles[p.name] = {"digest": digest, "fields": profile_fields(p)}
    return {"source": SOURCE, "aliases": out_aliases, "profiles": profiles}


def resolve(km_toml: str | Path | None, aliases: tuple[str, ...] = ALIASES) -> dict[str, Any]:
    """:func:`record` of the table ``km_toml`` gives (raises :class:`ReasoningUnresolved`)."""
    return record(load_table(km_toml), aliases)


def alias_digests(rec: Mapping[str, Any] | None) -> dict[str, str]:
    """``{alias: digest}`` of a record (empty for ``None`` / a record without aliases)."""
    if not isinstance(rec, Mapping):
        return {}
    aliases = rec.get("aliases")
    if not isinstance(aliases, Mapping):
        return {}
    return {str(a): str(v.get("digest")) for a, v in aliases.items() if isinstance(v, Mapping)}


def render_fields(
    table: ReasoningTable, alias: str, enabled: bool, budget: int | None = None
) -> dict[str, Any]:
    """The reasoning fields a body stating ``enabled`` gets for ``alias`` under ``table`` — km's own render
    applied to km's own intent fragment (plus the profile's budget field when ``budget`` is given)."""
    from km.common.reasoning import intent_fragment, render

    body = intent_fragment(enabled)
    render(body, alias, budget=budget, table=table)
    return body
