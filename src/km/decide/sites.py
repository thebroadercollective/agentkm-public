"""The d3 recorders' closed vocabularies, levers, sample and questions (DESIGN r1 §3, §5, §6).

Everything here is PURE: no SQL, no network, no model call. A hook reads its lever through :func:`levers`
(parsed once per toml object and cached) and never raises on a malformed row: that row reads as OFF and is
listed in :attr:`RecordLevers.invalid`, which the drainer and the status probe report. The strict reader for
the config-tier check (DEP.02) is :func:`validate_levers`.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from km.common.llm import (
    DecideQuestion,
    decide_choice,
    decide_question_sha256,
    decide_yesno,
)

# ------------------------------------------------------------------------------------------- closed vocabularies

#: Every recorder site (DESIGN r1 §5). Closed in CODE, not in a CHECK list (migration 0074 header).
INGEST_SITES: tuple[str, ...] = ("disambig", "support", "figure_gate")
RETRIEVAL_SITES: tuple[str, ...] = ("route_fallback", "query_lang", "subfloor_rel", "cite_precheck")
#: The tension-queue ordering recorder: an API and a lever row only, NO live hook (no producer today; INV.03).
API_ONLY_SITES: tuple[str, ...] = ("tension_order",)
SITES: tuple[str, ...] = INGEST_SITES + RETRIEVAL_SITES + API_ONLY_SITES

#: The drainer's claim priority (review m7): the every-document site first.
CLAIM_PRIORITY: tuple[str, ...] = (
    "disambig",
    "support",
    "figure_gate",
    "cite_precheck",
    "subfloor_rel",
    "route_fallback",
    "query_lang",
    "tension_order",
)

#: Sites whose d3 input is CARRIED in the transient ``state`` column (review Q3): it is not re-derivable.
CARRIED_STATE_SITES: frozenset[str] = frozenset({"disambig", "support"})

#: Sites whose lever is REFUSED at config load in this build (review Q4): the image state shape is unbuilt.
REFUSED_SITES: dict[str, str] = {"figure_gate": "figure_state_shape_unbuilt"}

#: The open outcomes. ⚠ The SQL literal below is the SAME text as migration 0074's partial-index predicate.
OPEN_OUTCOMES: tuple[str, ...] = ("pending", "running")
OPEN_OUTCOMES_SQL = "outcome IN ('pending', 'running')"
#: Terminal outcomes a d3 call produced for THIS row (DESIGN r1 §8.3).
ROW_TERMINAL_OUTCOMES: tuple[str, ...] = (
    "recorded",
    "rejected",
    "response_contract",
    "state_mismatch",
    "plane_attempts",
    "client_error",
)
#: Terminal outcomes that end a row without a d3 answer.
DROP_OUTCOMES: tuple[str, ...] = ("dropped_stale", "dropped_thinned", "lost", "pin_disabled")
OUTCOMES: tuple[str, ...] = OPEN_OUTCOMES + ROW_TERMINAL_OUTCOMES + DROP_OUTCOMES

#: Fallback causes (km.common.llm.DECIDE_FALLBACK_CAUSES) that are about the PLANE, not the row: they end no
#: row (review m3) — the drainer stops claiming and backs off.
PLANE_CAUSES: frozenset[str] = frozenset(
    {
        "not_configured",
        "admission",
        "transport",
        "http_5xx",
        "http_408",
        "http_429",
        "identity_unread",
    }
)
#: Row-level fallback causes -> the row's terminal outcome.
ROW_CAUSE_OUTCOME: dict[str, str] = {
    "rejected": "rejected",
    "response_contract": "response_contract",
    # code review n3: an exception of the call itself (a caller bug or a teardown), kept apart from a d3 refusal
    "client_error": "client_error",
}

#: Hook-side counter names (session metrics family ``decide_record``, key ``<site>.<counter>``). ``capped`` is ONLY
#: the per-document / per-ask cap (``max_per_doc`` / ``max_per_ask``). Session 143 lane s143-d3rec2 (R-143-61) split
#: out ``oversize`` (a state over ``state_max_bytes``, or more candidates than a question can show) and
#: ``build_failed`` (a row the hook could not build: a swallowed exception); both used to be counted as ``capped``.
HOOK_COUNTERS: tuple[str, ...] = (
    "enqueued",
    "capped",
    "oversize",
    "build_failed",
    "refused_full",
    "enqueue_failed",
    "sampled_out",
)

#: ``production_detail`` (migration 0075, R-143-61): what production DID after the recorded decision point, as closed
#: TEXT-FREE codes (never corpus text, never a model reply), set at hook time. NULL on a row of an earlier build and
#: on every site that does not carry one. It is NOT part of ``state`` and NOT covered by ``state_sha256``.
#:
#: disambig — ``{"post_guard": <code>}``: the outcome of km.claims.decide.decide_with_llm on the disambiguator's reply,
#: i.e. AFTER the pre-accept vetoes and the LLM-accept guard: ``bound`` (path two_high_llm), ``new`` (llm_new: a NEW,
#: unparsed or empty reply, or a pick outside the candidates), or ``vetoed:<path>`` for a guard path of
#: km.claims.decide.VETO_PATHS (pinned equal by a test). The later AC-5 / divert dedup steps of resolve.py
#: (provisional_dedup, divert_dedup), which re-point a MINT to an earlier provisional, are NOT covered.
DISAMBIG_POST_GUARD_VETO_PATHS: tuple[str, ...] = (
    "year_veto",
    "designator_veto",
    "llm_accept_veto",
)
DISAMBIG_POST_GUARD: tuple[str, ...] = ("bound", "new") + tuple(
    f"vetoed:{p}" for p in DISAMBIG_POST_GUARD_VETO_PATHS
)
#: support — ``{"judge_acted", "judge_would_act", "post_check", "refused", "final", "floored"}``: the judge record's
#: own flags (km.claims.support_judge.apply: ``acted`` = accept mode upgraded the verdict, which needs the post-check
#: to PASS; ``post_check`` "pass" or a POSTCHECK_CAUSES code, None when the answer never reached it; ``refused`` the
#: upgrade refusal code or None), the claim's FINAL extract outcome (:data:`SUPPORT_FINAL`) and whether the FA-GUARD
#: floor replaced the judged decision (``floored``). The claim id production minted rides in ``subject_ids``.
#: READER RULE (review MINOR-2): "the judge acted in production" = ``judge_acted AND NOT floored`` (on a floored row
#: the judge's upgrade is not what production stored).
SUPPORT_FINAL: tuple[str, ...] = ("kept", "grounding_failure", "overlap_dropped")

# ------------------------------------------------------------------------------------------- the levers

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "seed": "s143-d3rec-v1",
    "read_timeout_s": 30.0,
    "call_deadline_s": 60.0,
    "width": 4,
    "state_max_bytes": 16384,
    "lock_timeout_ms": 500,
    "statement_timeout_ms": 2000,
    "max_plane_attempts": 5,
}
SITE_DEFAULTS: dict[str, Any] = {
    "mode": "off",
    "share": 0.0,
    "max_per_doc": 64,
    "max_per_ask": 16,
    "hard_max_pending": 2000,
    "soft_max_pending": 1500,
    "max_age_s": 3600.0,
}
SITE_MODES: tuple[str, ...] = ("off", "record")


@dataclass(frozen=True)
class SiteLever:
    site: str
    mode: str = "off"
    share: float = 0.0
    max_per_doc: int = 64
    max_per_ask: int = 16
    hard_max_pending: int = 2000
    soft_max_pending: int = 1500
    max_age_s: float = 3600.0

    @property
    def on(self) -> bool:
        return self.mode == "record" and self.share > 0.0


@dataclass(frozen=True)
class RecordLevers:
    enabled: bool = False
    seed: str = DEFAULTS["seed"]
    read_timeout_s: float = DEFAULTS["read_timeout_s"]
    call_deadline_s: float = DEFAULTS["call_deadline_s"]
    width: int = DEFAULTS["width"]
    state_max_bytes: int = DEFAULTS["state_max_bytes"]
    lock_timeout_ms: int = DEFAULTS["lock_timeout_ms"]
    statement_timeout_ms: int = DEFAULTS["statement_timeout_ms"]
    max_plane_attempts: int = DEFAULTS["max_plane_attempts"]
    sites: dict[str, SiteLever] = field(default_factory=dict)
    #: ``(site or "*", reason)`` for every row that read as OFF because it was malformed or refused.
    invalid: tuple[tuple[str, str], ...] = ()

    def site(self, name: str) -> SiteLever | None:
        """The site's lever when recording is ON for it, else None (the hooks' one question)."""
        if not self.enabled:
            return None
        lever = self.sites.get(name)
        return lever if lever is not None and lever.on else None

    def any_on(self) -> bool:
        return self.enabled and any(s.on for s in self.sites.values())


OFF = RecordLevers()


def _table(toml: Mapping[str, Any] | None) -> Any:
    decide = (toml or {}).get("decide")
    if not isinstance(decide, Mapping):
        return None
    return decide.get("record")


def _is_num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(float(v))


def _check_top(table: Mapping[str, Any]) -> list[str]:
    errs: list[str] = []
    for key, value in table.items():
        if key == "sites":
            continue
        if key not in DEFAULTS:
            errs.append(f"[decide.record].{key} is not a known key")
            continue
        default = DEFAULTS[key]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                errs.append(f"[decide.record].{key} must be a boolean")
        elif isinstance(default, str):
            if not isinstance(value, str) or not value.strip():
                errs.append(f"[decide.record].{key} must be a non-empty string")
        elif isinstance(default, int):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                errs.append(f"[decide.record].{key} must be a positive integer")
        elif not _is_num(value) or float(value) <= 0:
            errs.append(f"[decide.record].{key} must be a positive number")
    return errs


def _check_site(name: str, row: Any) -> list[str]:
    where = f"[decide.record.sites.{name}]"
    if name not in SITES:
        return [f"{where} is not a known site (known: {', '.join(SITES)})"]
    if not isinstance(row, Mapping):
        return [f"{where} must be a table"]
    errs: list[str] = []
    for key, value in row.items():
        if key not in SITE_DEFAULTS:
            errs.append(f"{where}.{key} is not a known key")
            continue
        if key == "mode":
            if value not in SITE_MODES:
                errs.append(f"{where}.mode must be one of {SITE_MODES}")
        elif key == "share":
            if not _is_num(value) or not 0.0 <= float(value) <= 1.0:
                errs.append(f"{where}.share must be a number in [0, 1]")
        elif key == "max_age_s":
            if not _is_num(value) or float(value) <= 0:
                errs.append(f"{where}.max_age_s must be a positive number")
        elif isinstance(value, bool) or not isinstance(value, int) or value < 1:
            errs.append(f"{where}.{key} must be a positive integer")
    if not errs:
        hard = int(row.get("hard_max_pending", SITE_DEFAULTS["hard_max_pending"]))
        soft = int(row.get("soft_max_pending", SITE_DEFAULTS["soft_max_pending"]))
        per_doc = int(row.get("max_per_doc", SITE_DEFAULTS["max_per_doc"]))
        if soft > hard:
            errs.append(f"{where}: soft_max_pending ({soft}) is above hard_max_pending ({hard})")
        if per_doc > hard:
            errs.append(f"{where}: max_per_doc ({per_doc}) is above hard_max_pending ({hard})")
    return errs


def validate_levers(toml: Mapping[str, Any] | None) -> list[str]:
    """Every problem of the ``[decide.record]`` table, as messages (empty = valid or absent). STRICT: the
    config-tier check reads this before a deploy (review n2); the hooks never call it."""
    table = _table(toml)
    if table is None:
        return []
    if not isinstance(table, Mapping):
        return ["[decide.record] must be a table"]
    errs = _check_top(table)
    sites = table.get("sites", {})
    if not isinstance(sites, Mapping):
        return [*errs, "[decide.record.sites] must be a table"]
    for name, row in sites.items():
        errs.extend(_check_site(str(name), row))
        # code review m2 (D-513): a site refused at load in this build fails the config tier too, so a GO flip
        # naming it cannot pass the value-only check while the hooks would read it OFF
        if isinstance(row, Mapping) and row.get("mode") == "record" and str(name) in REFUSED_SITES:
            errs.append(
                f'[decide.record.sites.{name}].mode = "record" is refused in this build: {REFUSED_SITES[str(name)]}'
            )
    return errs


def parse_levers(toml: Mapping[str, Any] | None) -> RecordLevers:
    """The levers as the hooks read them. NEVER raises: an absent table is OFF; a malformed top-level table is
    OFF everywhere; a malformed or refused site row is OFF for that site. Each such row is listed in
    ``invalid``."""
    try:
        table = _table(toml)
        if table is None:
            return OFF
        if not isinstance(table, Mapping):
            return RecordLevers(invalid=(("*", "not_a_table"),))
        top_errs = _check_top(table)
        if top_errs:
            return RecordLevers(invalid=tuple(("*", e) for e in top_errs))
        top = {k: table.get(k, v) for k, v in DEFAULTS.items()}
        invalid: list[tuple[str, str]] = []
        sites: dict[str, SiteLever] = {}
        raw_sites = table.get("sites", {})
        if not isinstance(raw_sites, Mapping):
            raw_sites = {}
            invalid.append(("*", "sites_not_a_table"))
        for name, row in raw_sites.items():
            errs = _check_site(str(name), row)
            if errs:
                invalid.extend((str(name), e) for e in errs)
                continue
            vals = {k: row.get(k, v) for k, v in SITE_DEFAULTS.items()}
            lever = SiteLever(
                site=str(name),
                mode=str(vals["mode"]),
                share=float(vals["share"]),
                max_per_doc=int(vals["max_per_doc"]),
                max_per_ask=int(vals["max_per_ask"]),
                hard_max_pending=int(vals["hard_max_pending"]),
                soft_max_pending=int(vals["soft_max_pending"]),
                max_age_s=float(vals["max_age_s"]),
            )
            if lever.mode == "record" and str(name) in REFUSED_SITES:
                invalid.append((str(name), REFUSED_SITES[str(name)]))
                lever = SiteLever(site=str(name))
            sites[str(name)] = lever
        return RecordLevers(
            enabled=bool(top["enabled"]),
            seed=str(top["seed"]),
            read_timeout_s=float(top["read_timeout_s"]),
            call_deadline_s=float(top["call_deadline_s"]),
            width=int(top["width"]),
            state_max_bytes=int(top["state_max_bytes"]),
            lock_timeout_ms=int(top["lock_timeout_ms"]),
            statement_timeout_ms=int(top["statement_timeout_ms"]),
            max_plane_attempts=int(top["max_plane_attempts"]),
            sites=sites,
            invalid=tuple(invalid),
        )
    except Exception:  # noqa: BLE001 — a recorder lever never fails a production path
        return RecordLevers(invalid=(("*", "unreadable"),))


_CACHE: list[tuple[Any, RecordLevers]] = []
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 8


def levers(toml: Mapping[str, Any] | None) -> RecordLevers:
    """:func:`parse_levers`, cached per toml OBJECT (identity; the entry holds the object, so an id is never
    reused while cached). A process reads its km.toml once; tests hand in fresh dicts and get fresh levers."""
    if toml is None:
        return OFF
    with _CACHE_LOCK:
        for obj, parsed in _CACHE:
            if obj is toml:
                return parsed
    parsed = parse_levers(toml)
    with _CACHE_LOCK:
        _CACHE.insert(0, (toml, parsed))
        del _CACHE[_CACHE_MAX:]
    return parsed


def levers_cache_clear() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


# ------------------------------------------------------------------------------------------- hashing and sample


def sha256_hex(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def canonical_json(obj: Any) -> str:
    """Compact, key-sorted JSON (non-ASCII as written) — the one serialisation every hash in this package uses."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def subject_key(site: str, *parts: Any) -> str:
    """The site's subject key: the sha256 of the site name and its subject tuple (hashes and offsets only)."""
    return sha256_hex(canonical_json([site, *[str(p) for p in parts]]))


def unit_hash(seed: str, *parts: str) -> float:
    """A deterministic number in [0, 1) from the seed and the parts (the first 16 hex digits of a sha256)."""
    digest = sha256_hex("\x1f".join((seed, *parts)))
    return int(digest[:16], 16) / float(1 << 64)


def in_sample(seed: str, site: str, key_sha: str, share: float) -> bool:
    """The seeded document (or query) sample: independent per site, deterministic per key."""
    if share <= 0.0:
        return False
    if share >= 1.0:
        return True
    return unit_hash(seed, site, key_sha) < share


def strip_nul(obj: Any) -> Any:
    """``obj`` with every U+0000 removed from every string (jsonb refuses it; review m4)."""
    if isinstance(obj, str):
        return obj.replace("\x00", "")
    if isinstance(obj, Mapping):
        return {strip_nul(k): strip_nul(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [strip_nul(v) for v in obj]
    return obj


# ------------------------------------------------------------------------------------------- the questions
#
# The wording of every question is a VERSION: its id names it and its sha256 (decide_question_sha256) is stamped
# on every row. The options are BARE labels (review m10): the candidates travel in the state, so the stamp is
# exact per option count. No wording here is fitted; a site that later DECIDES gets its own card and row.

QUESTION_IDS: dict[str, str] = {
    "disambig": "disambig.choice.v1",
    # v2 (session 143 lane s143-d3rec2, R-143-61): the state shows the SECTION heading the incumbent judge is shown;
    # a v1 row (no section in its state) ends state_mismatch at drain (km.decide.state.build), never asked v2.
    "support": "support.verdict.v2",
    "figure_gate": "figure.text_bearing.v1",
    "route_fallback": "route.synthesis.v1",
    "query_lang": "query_lang.choice.v1",
    "subfloor_rel": "subfloor.relevant.v1",
    "cite_precheck": "cite.supported.v1",
    "tension_order": "tension.genuine.v1",
}

#: The languages the query-language question offers (km.toml [languages] at the Wave 9 close) plus "other".
QUERY_LANG_OPTIONS: tuple[str, ...] = ("en", "ru", "zh", "fa", "other")
#: The most candidates a disambiguation question shows (options c1..cN + none).
MAX_CANDIDATES = 8


def disambig_question(n_candidates: int) -> DecideQuestion:
    if not 1 <= n_candidates <= MAX_CANDIDATES:
        raise ValueError(
            f"disambig question: {n_candidates} candidates is outside 1..{MAX_CANDIDATES}"
        )
    options: dict[str, str | None] = {f"c{i}": None for i in range(1, n_candidates + 1)}
    options["none"] = None
    return decide_choice(
        "The state shows a MENTION of an entity with its CONTEXT and numbered CANDIDATES (c1, c2, ...), each "
        "with its name, type and description. Which candidate is the entity the MENTION refers to? Answer "
        "none if it is none of them.",
        options,
    )


SUPPORT_QUESTION = decide_yesno(
    "The state shows a CLAIM (its fields), the SECTION heading the passage sits under, and the numbered lines of "
    "a PASSAGE. Does the passage, read under that section, state the claim, with the same subject, attribute and "
    "value?"
)
FIGURE_QUESTION = decide_yesno(
    "Does the figure contain printed text that carries information (labels, values, a legend, a table)?"
)
ROUTE_QUESTION = decide_yesno(
    "The state is a question a user asked a document collection. Does answering it need an overview drawn "
    "from many documents, rather than one specific fact?"
)
QUERY_LANG_QUESTION = decide_choice(
    "The state is a question a user typed. In which language is it written? Answer other for any language "
    "not listed.",
    {code: None for code in QUERY_LANG_OPTIONS},
)
SUBFLOOR_QUESTION = decide_yesno(
    "The state shows a QUESTION and a PASSAGE. Does the passage contain information that helps answer the "
    "question?"
)
CITE_QUESTION = decide_yesno(
    "The state shows a SENTENCE of an answer and the SOURCE passage it cites. Does the source support the "
    "sentence?"
)
TENSION_QUESTION = decide_yesno(
    "The state shows two statements. Do they genuinely contradict each other (they cannot both be true of "
    "the same thing at the same time)?"
)


def question_for(site: str, *, option_count: int | None = None) -> DecideQuestion:
    """The question a site asks (a disambiguation question needs its candidate count)."""
    if site == "disambig":
        if option_count is None or option_count < 2:
            raise ValueError("disambig question: option_count (candidates + none) is required")
        return disambig_question(option_count - 1)
    fixed = {
        "support": SUPPORT_QUESTION,
        "figure_gate": FIGURE_QUESTION,
        "route_fallback": ROUTE_QUESTION,
        "query_lang": QUERY_LANG_QUESTION,
        "subfloor_rel": SUBFLOOR_QUESTION,
        "cite_precheck": CITE_QUESTION,
        "tension_order": TENSION_QUESTION,
    }
    if site not in fixed:
        raise ValueError(f"unknown recorder site {site!r}")
    return fixed[site]


def question_stamp(site: str, *, option_count: int | None = None) -> tuple[str, str]:
    """``(question_id, question_sha256)`` of the question the site asks."""
    q = question_for(site, option_count=option_count)
    return QUESTION_IDS[site], decide_question_sha256(q)
