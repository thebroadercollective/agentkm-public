"""OI-975 — the serve-arrangement record's UNREAD identities (``ops.arrangement_identity_unread``).

A ``km serve-arrangement set`` whose identity read fails stores ``identity: null`` (since OI-964 with the reason in
``identity_unread``). The dispatcher then reports ``cap_stale="unread"`` for that alias's stated cap and a sitting's
PRE refuses on it, but the staleness check is BLIND for the alias: there is no identity baseline to compare the engine
against. Before OI-975 nothing alerted (2026-11-17 03:55Z: three aliases held null identity for about 27 h, found only
when a kit printed ``max_model_len None``).

OI-1320 follow-up (lane s147-hostreads2; owner R-147-263 / R-147-264): the entry is judged against the owner's MODEL
STATEMENT (:func:`km.dispatch.arrangement.stated_identity_verdict` over the endpoint -> model record), never against an
engine host and never by the stored ``identity_unread`` text the retired engine read wrote: the class reads WARN for an
alias whose model is ``not_stated`` or whose cap must be ``restate``d (no model recorded with the cap and the model
stated after it); an entry with no identity whose model was stated before the cap reads clean (the cap was stated for
it).

State-shaped: the home is the record FILE itself (``km.dispatch.arrangement.arrangement_path`` of the km.toml the
services load, read with ``load_arrangement``). It runs NO SQL. The class reads WARN while any SEQ-CAPPED alias of
km.toml's ``[dispatch.engines]`` (the aliases whose cap the record states) has an entry whose verdict is
``not_stated`` or ``restate``; it clears when the model is stated (``km models state``) or the cap restated.
An alias with no entry is not this class (that is the km.toml fallback, the dispatcher's caps row and its
DISPATCH_CAP_FALLBACK alert). No record: OK, said so. A malformed or unreadable record RAISES, so the runner renders
"probe FAILED — posture UNKNOWN" (never OK). Detect, record, notify — act never: nothing here restates or refuses.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["IdentityReading", "read_identities"]

#: ``(km.toml path, its mtime and size, KM_SERVE_ARRANGEMENT)`` -> ``(record path, seq-capped aliases)``. Parsing
#: km.toml is the expensive step (the disk class measured ~7 ms); the record itself is re-read on every call, so a
#: restatement clears the class at the next read.
_TOML_CACHE: dict[tuple[Any, ...], tuple[Path, tuple[str, ...], Any]] = {}


@dataclass(frozen=True)
class IdentityReading:
    #: ``ok`` (a record, every seq-capped entry judged against a statement) | ``missing`` (no record file) | ``unread``
    #: (>= 1 entry ``not_stated`` / ``restate``)
    state: str
    path: str
    #: ``(alias, verdict, note)`` of every seq-capped alias whose verdict is ``not_stated`` or ``restate``, sorted
    unread: tuple[tuple[str, str, str], ...]
    #: the seq-capped aliases of km.toml that have an entry in the record
    stated: tuple[str, ...]
    #: the seq-capped aliases whose recorded root the statement does not name (``stale``: the dispatcher's STALE row
    #: and alert own them, not this class; named here so the OK detail never claims they match)
    stale: tuple[str, ...] = ()

    def detail(self) -> str:
        if self.state == "missing":
            return f"no serve-arrangement record at {self.path} (the caps row reports the km.toml fallback)"
        stale_note = (
            f"; STALE (recorded for another model than the one stated now — the dispatcher's caps row and alert): "
            f"{', '.join(self.stale)}"
            if self.stale
            else ""
        )
        if not self.unread:
            matched = len(self.stated) - len(self.stale)
            return (
                f"{matched} of {len(self.stated)} stated seq-capped caps match a stated model{stale_note}"
                if self.stale
                else f"every stated seq-capped alias's cap matches a stated model ({len(self.stated)} stated)"
            )
        from km.dispatch.arrangement import VERDICT_NOT_STATED

        parts: list[str] = []
        unstated = [a for a, st, _ in self.unread if st == VERDICT_NOT_STATED]
        if unstated:
            parts.append(
                f"model NOT STATED for {', '.join(unstated)} (state it: `km models state --alias <a> --model <root> "
                "--source ...`, R-147-264)"
            )
        parts.extend(
            f"{a}: {note or st}" for a, st, note in self.unread if st != VERDICT_NOT_STATED
        )
        return (
            "; ".join(parts)
            + " — the cap staleness check has no statement to compare for them"
            + stale_note
        )

    def value(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "path": self.path,
            "unread": [{"alias": a, "identity_status": st} for a, st, _ in self.unread],
            "stated": list(self.stated),
            "stale": list(self.stale),
        }


def _record_path_and_aliases() -> tuple[Path, tuple[str, ...], Any]:
    """``(record path, seq-capped aliases, the loaded Config)`` — the Config is what the statement is read with."""
    from km.common import config as config_mod
    from km.dispatch import arrangement as darr

    toml_path = Path(os.environ.get("KM_TOML") or config_mod.DEFAULT_TOML)
    try:
        st = toml_path.stat()
        stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    key = (str(toml_path), stamp, os.environ.get(darr.ENV_PATH))
    hit = _TOML_CACHE.get(key)
    if hit is None:
        cfg = config_mod.load_config()
        toml = cfg.toml
        engines = ((toml.get("dispatch") or {}).get("engines")) or {}
        aliases = tuple(
            sorted(
                name
                for name, row in engines.items()
                if isinstance(row, dict) and row.get("capability") in darr.SEQ_CAPPED_CAPABILITIES
            )
        )
        hit = (darr.arrangement_path(toml), aliases, cfg)
        _TOML_CACHE.clear()
        _TOML_CACHE[key] = hit
    return hit


def read_identities() -> IdentityReading:
    """The reading. Raises :class:`km.dispatch.arrangement.ArrangementError` on a malformed / unreadable record."""
    from km.dispatch import arrangement as darr

    path, aliases, cfg = _record_path_and_aliases()
    arr = darr.load_arrangement(path)
    if arr is None:
        return IdentityReading("missing", str(path), (), ())
    unread: list[tuple[str, str, str]] = []
    stated: list[str] = []
    stale: list[str] = []
    for alias in aliases:
        entry = arr.entry(alias)
        if entry is None:
            continue
        stated.append(alias)
        # OI-1320 (lane s147-hostreads2): the entry against the owner's MODEL statement (records only; no engine host),
        # never the stored ``identity_unread`` text the retired engine read wrote at ``set``.
        status, note = darr.stated_identity_verdict(
            alias, entry, darr.stated_cap_identity(alias, cfg)
        )
        if status in darr.VERDICTS_UNBASED:
            unread.append((alias, status, (note or "")[:200]))
        elif status == darr.VERDICT_STALE:
            stale.append(alias)
    return IdentityReading(
        "unread" if unread else "ok",
        str(path),
        tuple(sorted(unread)),
        tuple(stated),
        tuple(sorted(stale)),
    )
