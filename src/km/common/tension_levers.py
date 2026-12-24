"""R-133-10 — the two km.toml-only TENSION levers: the producer switch and user visibility.

Owner ruling R-133-10 (eval/reports/session-133/owner-rulings.txt): the OI-380 L0 reading found 0
genuine conflicts among 300 sampled open tensions, so the tension PRODUCER and tension VISIBILITY on
every user-facing surface are switched OFF until Wave 10 post-re-ingest — reversibly, deleting nothing
(invariant 3: a tension row is NEVER deleted).

``[contradiction] producer_enabled`` (code default TRUE — behaviour unchanged until km.toml flips it)
    False ⇒ :func:`km.orchestrator.core.enqueue` refuses every ``contradict`` enqueue, from EVERY site
    (relate's NextJob, the ``enqueue_contradict_for_entities`` helper and every direct ``enqueue(...,
    "contradict", ...)`` call — they all reach that one function), writing one
    :data:`SUPPRESSED_ENQUEUE_ACTION` audit row per refused enqueue inside the caller's transaction; and
    an ALREADY-QUEUED ``contradict`` job completes as an audited no-op (:data:`NOOP_ACTION`) with no
    model call and no tension write; it queues the page regen of its payload's ``entity_ids`` (OI-1138
    F-2: the producer-flip race), and those jobs drain in ``regen_pages`` — so job queues stay drainable. The
    contradict engine is the ONLY ``INSERT INTO km.tensions`` site in ``src/km`` (and the only caller of
    the semantic producer), so no new tension row of any kind is minted while the lever is off.

``[contradiction] user_visible`` (code default TRUE)
    False ⇒ every USER-facing tension reader returns none: the entity/topic page projection
    (``km.synth.project._tension_rows``), the /ask synthesis + point paths
    (``km.retrieval.synth_select._user_visible_tensions``) and ``GET /entities/{id}/tensions``. A
    READ-TIME lever: no row is written, reversal is instant (restart). Reviewer/admin surfaces
    (``/admin/tensions*``, ``/tensions/{id}/*``) are untouched.

Both keys are km.toml-ONLY: listed in :data:`km.common.config.ADMIN_EDITABLE_EXCLUDE` (they sit under
the admin-editable ``contradiction.`` prefix), so ``seed_config_table`` seeds them non-editable and
``effective_config`` never overlays them — an admin PUT cannot switch them; km.toml + the full restart
is the only path, both directions. A non-boolean value REFUSES loudly (``ValueError``) — at worker
start-up (``km worker``), at km-api boot, and at every reader.

Reader resolution: a caller holding a ``Config`` (or a raw toml dict) passes it; a caller without one
(``enqueue``, the /ask tension read, the entities route) reads the PROCESS-cached km.toml — the same
"restart after a km.toml change" contract every worker and km-api already live under.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

__all__ = [
    "NOOP_ACTION",
    "PERSONAL_REASON",
    "PERSONAL_RULING",
    "PRODUCER_DEFAULT",
    "PRODUCER_KEY",
    "SECTION",
    "SUPPRESSED_ENQUEUE_ACTION",
    "VISIBLE_DEFAULT",
    "VISIBLE_KEY",
    "contradict_runs",
    "producer_enabled",
    "refusal",
    "reset_cache",
    "status_rows",
    "tensions_shown",
    "user_visible",
    "validate",
]

SECTION = "contradiction"
PRODUCER_KEY = "producer_enabled"
VISIBLE_KEY = "user_visible"
#: Code defaults: TRUE, so a km.toml without the keys behaves exactly as before R-133-10.
PRODUCER_DEFAULT = True
VISIBLE_DEFAULT = True

#: One audit row per contradict enqueue refused while the producer is off (caller's transaction).
SUPPRESSED_ENQUEUE_ACTION = "contradict.enqueue_suppressed"
#: One audit row per already-queued contradict job completed as a no-op while the producer is off.
NOOP_ACTION = "contradict.producer_off_noop"
#: THE PLANE GUARD (C-0 of DESIGN-CONTRADICT-RETURN r1.2; owner R-147-287 O-5, under R-147-80): no conflict checking on a
#: personal store. Off the corpus plane a contradict enqueue is refused, a queued job is the audited no-op (its page regen
#: kept) and no user surface shows a tension, whatever the two levers say. The reason word of those audit rows:
PERSONAL_REASON = "personal_store_not_checked"
PERSONAL_RULING = "R-147-287"


@lru_cache(maxsize=1)
def _process_toml() -> dict:
    """km.toml as THIS process loaded it (KM_TOML-aware via ``load_config``). Cached for the process
    lifetime — a km.toml change reaches a process at its restart, like every other km.toml lever."""
    from km.common.config import load_config  # late: config is heavy and imports nothing from here

    toml = load_config().toml
    return toml if isinstance(toml, dict) else {}


def reset_cache() -> None:
    """Drop the process-cached km.toml (tests; never a production path)."""
    _process_toml.cache_clear()


def _section(cfg: Any) -> dict:
    toml = _process_toml() if cfg is None else (getattr(cfg, "toml", cfg) or {})
    if not isinstance(toml, dict):
        return {}
    node = toml.get(SECTION)
    return node if isinstance(node, dict) else {}


def _flag(cfg: Any, key: str, default: bool) -> bool:
    val = _section(cfg).get(key, default)
    if not isinstance(val, bool):
        raise ValueError(
            f"[{SECTION}].{key} must be a boolean (true/false), got {val!r} — R-133-10 lever; "
            "fix km.toml and restart"
        )
    return val


def producer_enabled(cfg: Any = None) -> bool:
    """``[contradiction] producer_enabled`` — False stops every contradict enqueue and no-ops queued jobs."""
    return _flag(cfg, PRODUCER_KEY, PRODUCER_DEFAULT)


def user_visible(cfg: Any = None) -> bool:
    """``[contradiction] user_visible`` — False hides every tension from every user-facing reader."""
    return _flag(cfg, VISIBLE_KEY, VISIBLE_DEFAULT)


def _corpus_plane() -> bool:
    from km.common.db import on_corpus_plane  # late: the plane reader imports the config module

    return on_corpus_plane()


def refusal(cfg: Any = None) -> str | None:
    """Why no contradict job may run in this process: ``"producer_disabled"`` while the producer lever is off (read FIRST,
    so every row written while it is off is the R-133-10 row it always was), :data:`PERSONAL_REASON` off the corpus plane
    (an unreadable plane included: fail closed), else ``None``."""
    if not producer_enabled(cfg):
        return "producer_disabled"
    if not _corpus_plane():
        return PERSONAL_REASON
    return None


def contradict_runs(cfg: Any = None) -> bool:
    """Does a contradict job run here: the producer on AND the corpus plane (C-0). Every site that queues contradict
    instead of its own page regen asks THIS, so on a personal store the regen is queued where the job is refused."""
    return refusal(cfg) is None


def tensions_shown(cfg: Any = None) -> bool:
    """May a USER surface show a tension: ``user_visible`` on AND the corpus plane (C-0; R-147-287 O-5)."""
    return user_visible(cfg) and _corpus_plane()


def validate(cfg: Any = None) -> tuple[bool, bool]:
    """Read BOTH levers (raising ``ValueError`` on a non-boolean) and return ``(producer, visible)``."""
    return producer_enabled(cfg), user_visible(cfg)


#: ``(status, label, detail)`` status words — equal to ``km.health.types`` OK / WARN and to the tension
#: plane block's STATUS_OK / STATUS_WARN.
_OK = "OK"
_WARN = "WARN"


def status_rows(cfg: Any = None) -> list[tuple[str, str, str]]:
    """``(status, label, detail)`` rows naming BOTH levers' state, for ``km status``'s ``Tension plane:``
    block and ``km health``'s ``tension.levers`` check. Pure (reads the config only).

    OFF reads WARN — a switched-off producer / hidden callouts are a deliberate degradation of FR-E3 /
    FR-R5 (R-133-10) and must never be silent (the OI-29 discoverability rule); ON reads OK. An invalid
    value reads WARN naming it (the worker and km-api refuse to start on it)."""
    try:
        producer, visible = validate(cfg)
    except ValueError as exc:
        return [(_WARN, "tension levers", f"INVALID — {exc}")]
    lever_p = f"[{SECTION}].{PRODUCER_KEY}"
    lever_v = f"[{SECTION}].{VISIBLE_KEY}"
    return [
        (
            (
                _OK,
                "tension producer switch",
                f"ON ({lever_p}) — contradict jobs enqueue and run on the shared store; personal stores: not checked,"
                f" by ruling ({PERSONAL_RULING})",
            )
            if producer
            else (
                _WARN,
                "tension producer switch",
                f"OFF ({lever_p} = false, R-133-10) — no contradict job is enqueued "
                f"({SUPPRESSED_ENQUEUE_ACTION} audit rows), a queued one completes as a no-op "
                f"({NOOP_ACTION}); no new tension rows",
            )
        ),
        (
            (_OK, "tension user visibility", f"ON ({lever_v}) — open user-visibility tensions show")
            if visible
            else (
                _WARN,
                "tension user visibility",
                f"OFF ({lever_v} = false, R-133-10) — no tension on any page, /ask answer or "
                "entity read; rows kept (reviewer surfaces unchanged); stored pages keep callouts "
                "until regenerated",
            )
        ),
    ]
