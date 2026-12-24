"""OI-113 replacement semantic-contradiction producer — S1′ SKELETON.

Session-29 sprint wave 4, lane SP. Implements
``docs/plans/session-29/sprint-wave-2/oi113-replacement-producer-design.md`` stage S1′ and the
design-of-record ``docs/plans/2026-07-21-oi113-semantic-contradiction-redesign.md`` §3 (candidate
rule), §4 (adjudication) and §5.4 (activation coupling).

**INERT BY CONSTRUCTION.** Nothing here mints, writes or spends a model call unless
:func:`semantic_gate_state` reports ``active``, which requires BOTH

1. the km.toml-only flag ``[contradiction] semantic_producer_enabled`` (default ``False``,
   :data:`SEMANTIC_PRODUCER_ENABLED_DEFAULT`), and
2. three ``passing`` ``km.strata_gates`` rows carrying an ``eval_run_id``
   (:data:`GATE_FLOORS`) — written only by a LIVE ``km-eval run --suite contradiction``.

Both are gated on activation items A2/A3/A5, which are **Gate W7-ACCEPT / owner** work. A config
flag alone can never turn this on: that asymmetry is the whole point (design §4 part 3).

Why this module exists at all — the incident it replaces
--------------------------------------------------------
The DEPLOYED producer decided contradiction by ``cosine(embed(value_raw_a), embed(value_raw_b))
>= 0.80`` over opposite-polarity text claims of the same entity. Measured on the first live
corpus: **183 minted tensions, 0/183 genuine** — every pair joined claims about DIFFERENT
attributes of a hub entity. No separating threshold exists (the only structurally plausible
positives scored 0.51-0.69, *below* the unrelated-pair mass), so it was not a tuning bug. That
code path is EXCISED in the same commit that adds this module (design §5 G1): the semantic path
is single-homed here, exactly as the H3 same-pass vote guard was landed.

Cosine is **never** a verdict input in this design (DoR §3.4). It survives only as an optional
pre-ranking knob if candidate volume ever forces triage — and even then it must embed ``quote``,
not ``value_raw``, and be validated on gold before it discards anything.

Endpoint (design §2, DEFINITIVE)
--------------------------------
The verdict engine resolves its endpoint through :func:`km.common.config.generate_model` and
MUST NOT hardcode ``km-generate``. ``contradict`` is an ingestion-plane stage, so ingestion-phase
operation is the CORRECT phase, not a degraded fallback — and in both phases the verdict is
produced by the same Qwen3.6-35B weights on the same host:port; only the LiteLLM alias differs.
Hardcoding the alias here would re-create, in a new module, the exact defect OI-122 was filed for.

Import direction
----------------
This module MUST NOT import :mod:`km.claims.contradict` (contradict imports it). The candidate
rule is therefore written against the structural :class:`ClaimLike` protocol rather than
contradict's private ``_Claim`` dataclass, which satisfies it.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from sqlalchemy import text

from km.claims.compare import dedupe_key, scope_compatibility
from km.common.config import REPO_ROOT, ConfigError, generate_model
from km.common.llm import thinking_kwargs

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.engine import Connection

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# identity constants
# ---------------------------------------------------------------------------

#: ``km.tensions.producer`` values (migration 0027 / design §1.2). ``semantic_advisory`` as a
#: *ttype* is overloaded — 927 open rows carry it from the structured modality matrix — so the
#: discriminator, not the ttype, is what scopes retraction, precision sampling and any census.
STRUCTURED_PRODUCER = "structured"
SEMANTIC_PRODUCER = "semantic_llm"

#: The minted ttype stays ``semantic_advisory`` (DoR §4.2): the LLM never promotes into the
#: structured type lattice. ``hard``/``governance``/… remain the deterministic matrix's exclusive
#: outputs (addendum #6; invariant 3's spirit — the model proposes, humans and the matrix decide).
SEMANTIC_TTYPE = "semantic_advisory"

#: Versioned prompt (DoR §4.2). A bump deliberately re-opens every pair: the verdict table's
#: UNIQUE (pair_key, prompt_version) is the idempotence key.
PROMPT_VERSION = "semantic-verdict-v1"
PROMPT_PATH = REPO_ROOT / "prompts" / "contradiction" / "semantic-verdict-v1.md"


# ---------------------------------------------------------------------------
# G0/G2 — retired keys of the excised cosine producer
# ---------------------------------------------------------------------------

#: The excised producer's config keys, WITHOUT the section prefix. Design §5 G2: neither may
#: silently resurrect anything. See :func:`check_retired_keys` for the exact firing rule.
RETIRED_CONTRADICTION_KEYS: tuple[str, ...] = (
    "semantic_advisory_enabled",
    "semantic_advisory_cosine",
)

#: Dotted form, as they appear in ``km.config`` and in ``ADMIN_EDITABLE_EXCLUDE``.
RETIRED_CONTRADICTION_KEYS_DOTTED: tuple[str, ...] = tuple(
    f"contradiction.{k}" for k in RETIRED_CONTRADICTION_KEYS
)

#: Keys of the REPLACEMENT producer that must never become admin-editable or seeded (design §5
#: G0 + §4 part 3): the enable flag follows the ``polarity_fold_enabled`` insulation pattern, and
#: ``semantic_gate_override`` must never be seeded because ``effective_config`` would then overlay
#: it forever and editing km.toml would do nothing (the CLAUDE.md ON CONFLICT DO NOTHING trap).
TOML_ONLY_CONTRADICTION_KEYS_DOTTED: tuple[str, ...] = (
    "contradiction.semantic_producer_enabled",
    "contradiction.semantic_gate_override",
)

_RETIRED_KEY_DOC = (
    "OI-113 / docs/plans/session-29/sprint-wave-2/oi113-replacement-producer-design.md §5. "
    "The cosine semantic-advisory producer was EXCISED (measured precision 0.000 — 183 minted, "
    "0 genuine). Its keys are retired: delete them from km.toml and from km.config "
    "(migration 0027 de-seeds the km.config row). The replacement flag is "
    "[contradiction] semantic_producer_enabled, which is km.toml-ONLY and additionally "
    "gated on measured km.strata_gates rows."
)

_retired_key_warned: set[str] = set()


def check_retired_keys(cfg: Any, *, config_rows: dict | None = None) -> None:
    """G2 — fail loud on any state that could re-enable the excised cosine producer.

    Firing rule, chosen so the guard is live from the moment it lands yet cannot take the
    pipeline down before the orchestrator applies the km.toml deletion (see the lane-SP patch
    file, sequencing note):

    * **raise** :class:`~km.common.config.ConfigError` when a retired key carries a
      *re-enabling* value — ``semantic_advisory_enabled`` truthy anywhere (km.toml or a
      ``km.config`` row). That is the actual live exposure the design names: one
      ``PUT /admin/config/contradiction.semantic_advisory_enabled {value: true}`` + a worker
      restart. It cannot fire on the shipped km.toml, which carries ``false``.
    * **raise** when ``semantic_advisory_cosine`` is present in a ``km.config`` overlay AFTER
      migration 0027 has de-seeded it — i.e. someone re-created a row for a mechanism that no
      longer exists. (``config_rows`` is the overlay; pass ``None`` to skip that half.)
    * **warn once per key** when a retired key is merely PRESENT and inert (the pre-deletion
      km.toml state). The warning names this document and the deletion, so the state is
      discoverable rather than silent (the OI-29 class).
    * **tolerate absence** — the post-deletion steady state is silent.

    ``config_rows`` is a flat ``{dotted_key: value}`` view of ``km.config`` (what
    ``effective_config`` overlays), NOT the merged config.
    """
    section = _contradiction_section(cfg)
    enabled_toml = section.get("semantic_advisory_enabled")
    if enabled_toml:
        raise ConfigError(
            "[contradiction].semantic_advisory_enabled = "
            f"{enabled_toml!r} is a RETIRED key and cannot re-enable anything: the cosine "
            "semantic-advisory producer no longer exists in the code. " + _RETIRED_KEY_DOC
        )
    if config_rows:
        row_enabled = config_rows.get("contradiction.semantic_advisory_enabled")
        if row_enabled:
            raise ConfigError(
                "km.config row 'contradiction.semantic_advisory_enabled' = "
                f"{row_enabled!r} — a RETIRED key seeded into the admin-editable overlay. "
                + _RETIRED_KEY_DOC
            )
        if "contradiction.semantic_advisory_cosine" in config_rows:
            raise ConfigError(
                "km.config row 'contradiction.semantic_advisory_cosine' exists, but migration "
                "0027 de-seeded it and the mechanism it configured is deleted. " + _RETIRED_KEY_DOC
            )
    for key in RETIRED_CONTRADICTION_KEYS:
        if key in section and key not in _retired_key_warned:
            _retired_key_warned.add(key)
            log.warning(
                "contradict: km.toml still carries the RETIRED key [contradiction].%s "
                "(inert — the code path is excised). Delete it. %s",
                key,
                _RETIRED_KEY_DOC,
            )


# ---------------------------------------------------------------------------
# G0 — the replacement flag, km.toml-ONLY (polarity_fold_enabled insulation pattern)
# ---------------------------------------------------------------------------

#: Code default OFF. Dark-by-code, exactly like every other session-27/29 lever.
SEMANTIC_PRODUCER_ENABLED_DEFAULT = False
SEMANTIC_GATE_OVERRIDE_DEFAULT = False


def _raw_toml(cfg: Any) -> dict:
    """The RAW km.toml mapping — never the ``effective_config`` overlay.

    ``Config.toml`` is the parsed km.toml; a bare dict is assumed to already be one. Callers that
    hold an *effective* dict are the bug this helper exists to prevent, and there is no way to
    detect that from here — which is why the rule is stated in every reader's docstring and
    pinned by :mod:`tests.unit.claims.test_semantic_producer_guards`.
    """
    toml = getattr(cfg, "toml", cfg) or {}
    return toml if isinstance(toml, dict) else {}


def _contradiction_section(cfg: Any) -> dict:
    section = _raw_toml(cfg).get("contradiction", {})
    return section if isinstance(section, dict) else {}


def semantic_producer_enabled(cfg: Any) -> bool:
    """``[contradiction] semantic_producer_enabled`` — the replacement producer's kill switch.

    ⚠ **km.toml-ONLY, by rule** (design §5 G0, the ``polarity_fold_enabled`` insulation pattern
    at ``resolve.py:123-135``). Every reader resolves the flag through THIS helper over the raw
    ``config.toml``, never the ``effective_config`` overlay. Other ``contradiction.*`` keys ARE
    seeded into ``km.config`` and ARE admin-editable; this one must not be — the retired key it
    replaces was one ``PUT /admin/config/...`` and a worker restart away from re-minting 183+
    false tensions on a 502-document corpus. The key is additionally listed in
    ``config.ADMIN_EDITABLE_EXCLUDE`` so ``seed_config_table`` can never create the row and the
    admin PUT 404s.

    And the flag is NOT sufficient on its own: see :func:`semantic_gate_state`.
    """
    return bool(
        _contradiction_section(cfg).get(
            "semantic_producer_enabled", SEMANTIC_PRODUCER_ENABLED_DEFAULT
        )
    )


def semantic_gate_override(cfg: Any) -> bool:
    """``[contradiction] semantic_gate_override`` — the dev-only bypass of the measured gate.

    km.toml-ONLY (same rule as :func:`semantic_producer_enabled`; design §4 part 3 states it
    explicitly: *"must NOT be seeded into km.config"*). Emits a WARNING and, at stage level, an
    audit row. Never a default, never a production posture.
    """
    return bool(
        _contradiction_section(cfg).get("semantic_gate_override", SEMANTIC_GATE_OVERRIDE_DEFAULT)
    )


# ---------------------------------------------------------------------------
# A5 / §4 — the stage-time gate read
# ---------------------------------------------------------------------------

#: The three gate metrics and their floors (design §3 A5). ``semantic_precision`` is FR-E3 parity.
GATE_FLOORS: dict[str, float] = {
    "semantic_precision": 0.70,
    "semantic_recall": 0.60,
    "semantic_candidate_coverage": 0.80,
}

#: ``km.strata_gates`` keys for the contradiction suite (report.py hard-codes both to ``'*'``).
GATE_SOURCE_TYPE = "*"
GATE_LANGUAGE = "*"
GATE_STAGE = "contradiction"

_SEEDED_KEYS_SQL = text("SELECT key FROM km.config WHERE key = ANY(:keys)")


def check_seeded_keys(conn: Connection) -> None:
    """G0's live half — prove from the DB that no ``km.config`` row can overlay these flags.

    The insulation in this tree is *structural*: a key that is never seeded has no
    ``km.config`` row, so ``effective_config``'s overlay is a no-op for it and every reader —
    whether it holds the raw toml or the effective view — lands on the km.toml value. That is
    exactly how ``resolution.polarity_fold_enabled`` is insulated. ``ADMIN_EDITABLE_EXCLUDE``
    plus ``seed_config_table``'s ``is_admin_editable`` call is what keeps the row from ever being
    created, and the admin PUT 404s for the same reason.

    This function checks the *consequence* rather than trusting it, because a row created
    out-of-band (a hand-run INSERT, an old ``deploy/seed-config.sql``) would silently re-open the
    overlay path:

    * a row for either replacement flag, or for ``semantic_advisory_enabled`` ⇒ ``ConfigError``.
      Neither has any legitimate reason to exist and both are re-enable levers.
    * a row for ``semantic_advisory_cosine`` ⇒ WARNING only, because that is the PRE-0027 live
      state (migration 0027 deletes it, G3) and raising would make the guard fail during its own
      deployment window — the exact self-inflicted outage the design's deploy order avoids.
    """
    keys = list(TOML_ONLY_CONTRADICTION_KEYS_DOTTED) + list(RETIRED_CONTRADICTION_KEYS_DOTTED)
    from km.common.db import allowlist_read

    # PUS-P2-H1: km.config is corpus-global; on the personal plane it is read from the corpus
    with allowlist_read(conn) as cfg_conn:
        present = {r.key for r in cfg_conn.execute(_SEEDED_KEYS_SQL, {"keys": keys})}
    fatal = sorted(present - {"contradiction.semantic_advisory_cosine"})
    if fatal:
        raise ConfigError(
            f"km.config carries seeded row(s) {fatal} — these keys are km.toml-ONLY and must "
            "never be overlayable (they are in config.ADMIN_EDITABLE_EXCLUDE). Delete the "
            "row(s). " + _RETIRED_KEY_DOC
        )
    if "contradiction.semantic_advisory_cosine" in present and (
        "contradiction.semantic_advisory_cosine" not in _retired_key_warned
    ):
        _retired_key_warned.add("contradiction.semantic_advisory_cosine")
        log.warning(
            "contradict: km.config still carries the RETIRED row "
            "'contradiction.semantic_advisory_cosine' — migration 0027 deletes it (OI-113 G3). "
            "Inert: the mechanism it configured is excised."
        )


_GATE_ROWS_SQL = text(
    """
    SELECT metric, measured, threshold, passing, eval_run_id
      FROM km.strata_gates
     WHERE source_type = :st AND language = :lang AND stage = :stage
       AND metric = ANY(:metrics)
    """
)


@dataclass(frozen=True)
class SemanticGateState:
    """Why the semantic producer did or did not run — persisted, not inferred from config.

    ``blocked_reason`` is written into the ``contradict.run`` audit ref so the blocked state is
    readable from state (the OI-29 discoverability contract), never only from a config file.
    """

    flag_on: bool
    override: bool
    gate_rows: dict[str, dict] = field(default_factory=dict)
    missing_metrics: tuple[str, ...] = ()
    failing_metrics: tuple[str, ...] = ()
    unidentified_metrics: tuple[str, ...] = ()

    @property
    def gate_passing(self) -> bool:
        return not (self.missing_metrics or self.failing_metrics or self.unidentified_metrics)

    @property
    def active(self) -> bool:
        """The ONLY predicate any caller may use to decide whether to run the producer."""
        return self.flag_on and (self.gate_passing or self.override)

    @property
    def blocked_reason(self) -> str | None:
        if self.active:
            return None
        if not self.flag_on:
            return "flag_off"
        if self.unidentified_metrics:
            return "gate_row_without_eval_run_id"
        if self.missing_metrics:
            return "gate_rows_missing"
        return "gate_failing"

    def audit_ref(self) -> dict:
        return {
            "flag_on": self.flag_on,
            "override": self.override,
            "gate_passing": self.gate_passing,
            "active": self.active,
            "blocked_reason": self.blocked_reason,
            "missing_metrics": list(self.missing_metrics),
            "failing_metrics": list(self.failing_metrics),
            "unidentified_metrics": list(self.unidentified_metrics),
        }


def semantic_gate_state(conn: Connection | None, cfg: Any) -> SemanticGateState:
    """Design §4 part 3 — activation is a stage-time READ of measured state, not a config read.

    ``config_flag_on AND all three gate rows passing``. Config-on with the gate absent or failing
    ⇒ the pass is skipped and ``blocked_reason`` is persisted. **Fail-safe, mirroring OI-42's
    unmeasured-degrades rule: a gate row with no ``eval_run_id`` is treated as ABSENT** — a
    hand-inserted row is indistinguishable from a measurement and would reproduce the original
    0.000-precision failure in a new place (design §4 part 1: "no manual seeding, ever").

    ``conn=None`` (bare-dict / unit callers) means "no measured state available" ⇒ never active.
    """
    flag_on = semantic_producer_enabled(cfg)
    override = semantic_gate_override(cfg)
    if override:
        log.warning(
            "contradict: [contradiction].semantic_gate_override = true — the MEASURED semantic "
            "gate is bypassed. Dev-only; never a production posture (design §4 part 3)."
        )
    rows: dict[str, dict] = {}
    if conn is not None:
        from km.common.db import allowlist_read

        check_seeded_keys(conn)
        # PUS-P2-H1: km.strata_gates is corpus-global; on the personal plane it is read from the corpus
        with allowlist_read(conn) as gates:
            for r in gates.execute(
                _GATE_ROWS_SQL,
                {
                    "st": GATE_SOURCE_TYPE,
                    "lang": GATE_LANGUAGE,
                    "stage": GATE_STAGE,
                    "metrics": list(GATE_FLOORS),
                },
            ).mappings():
                rows[r["metric"]] = dict(r)
    missing = tuple(m for m in GATE_FLOORS if m not in rows)
    unidentified = tuple(m for m, r in sorted(rows.items()) if not r.get("eval_run_id"))
    failing = tuple(
        m for m, r in sorted(rows.items()) if r.get("eval_run_id") and not r.get("passing")
    )
    return SemanticGateState(
        flag_on=flag_on,
        override=override,
        gate_rows=rows,
        missing_metrics=missing,
        failing_metrics=failing,
        unidentified_metrics=unidentified,
    )


# ---------------------------------------------------------------------------
# §3.2 — the candidate rule (R)
# ---------------------------------------------------------------------------

#: DoR §3.2 clause 2 (option O3): attribute-name trigram floor. Config seam
#: ``[contradiction] semantic_attr_sim``. Mitigates OI-72 attribute fragmentation
#: ("binder validation failure action" vs "action on binder validation failure"); it does NOT
#: bridge languages (``определение`` ↛ ``definition``) — that needs OI-72 proper.
DEFAULT_ATTR_SIM = 0.5

#: DoR §3.2 clause 6: per-group pair budget. Measured headroom on the 11-doc corpus: max group
#: 16 claims → 120 pairs. The skip is PERSISTED, never silent (OI-29).
DEFAULT_MAX_GROUP_PAIRS = 2000


@runtime_checkable
class ClaimLike(Protocol):
    """The subset of ``contradict._Claim`` the candidate rule reads. Structural on purpose —
    this module must not import :mod:`km.claims.contradict` (that direction is a cycle)."""

    claim_id: str
    value_type: str
    quote: str
    value_raw: str

    @property
    def entity_id(self) -> Any: ...

    @property
    def attribute_id(self) -> Any: ...

    @property
    def scope(self) -> dict: ...

    @property
    def doc_id(self) -> Any: ...


@dataclass(frozen=True)
class SemanticPair:
    """One adjudicable candidate pair. ``pair_key`` is byte-identical to the tension
    ``dedupe_key`` a mint would use, so verdict and tension join without a second recipe."""

    a: Any
    b: Any
    pair_key: str
    cross_doc: bool
    same_attribute: bool


@dataclass(frozen=True)
class CandidateSet:
    pairs: list[SemanticPair]
    groups_skipped: int
    #: DoR §3.2 clause 4 / §4.5: identical-quote pairs are OI-80 surface jitter or OI-109
    #: polarity defects. They route to the defect lane and are NEVER adjudicated.
    defect_pairs: list[SemanticPair]


def _same_quote_defect(a: Any, b: Any, *, support_validator: str = "v1") -> bool:
    """DoR §3.2 clause 4's identical-quote defect test, re-specified for v2 rows (OI-603 lane L2,
    PLAN-r5 Q15 (a)).

    ⚠ TEST- AND REPLAY-ONLY TODAY (Fable o3l2 r1 MINOR-1): its one caller, :func:`candidate_pairs`,
    has NO production call site (contradict imports only ``semantic_gate_state``); its callers are
    the unit tests and the OI-113 negative-corpus replay. Do not count it as a live invariant.

    A v1 row's quote IS the fact's own slice, so quote equality meant "one source span read twice".
    A v2 row's quote is the whole sentence / table row holding the value, so two DIFFERENT facts of
    one row share it: when BOTH rows carry a support record the test is (chunk_id, VALUE ANCHOR,
    value_raw) equality — the value anchor REQUIRED (a v2 record without one raises SupportSpanError,
    never a fallback to the quote). The duck-typing is EXPLICIT: with ``support_validator = "v2"``
    every claim object MUST carry a non-None ``support`` and ``chunk_id`` (a caller wiring this into
    production under v2 with objects that lack them is refused, never silently reverted to quote
    equality); otherwise a row without a record compares by quote, unchanged."""
    from km.claims.extract import support_key_span  # lazy: keeps this module's import graph light
    from km.claims.support import SupportSpanError

    sa = getattr(a, "support", None)
    sb = getattr(b, "support", None)
    if support_validator == "v2":
        for x, s in ((a, sa), (b, sb)):
            if s is None or getattr(x, "chunk_id", None) is None:
                raise SupportSpanError(
                    f"support_validator v2: claim {getattr(x, 'claim_id', '?')} carries no "
                    "support record / chunk_id — the Q15 (a) defect test refuses"
                )
    if sa is None or sb is None:
        return a.quote == b.quote
    ka = support_key_span(sa, getattr(a, "char_start", 0), getattr(a, "char_end", 0))
    kb = support_key_span(sb, getattr(b, "char_start", 0), getattr(b, "char_end", 0))
    return (getattr(a, "chunk_id", None), ka, a.value_raw) == (
        getattr(b, "chunk_id", None),
        kb,
        b.value_raw,
    )


_TRIGRAM_WORD_RE = re.compile(r"[a-z0-9Ѐ-ӿ]+")


def _trigrams(value: str) -> set[str]:
    """pg_trgm's trigram set: lowercase, split on non-alphanumerics, pad each word with two
    leading and one trailing space, take every 3-gram."""
    out: set[str] = set()
    for word in _TRIGRAM_WORD_RE.findall((value or "").lower()):
        padded = f"  {word} "
        for i in range(len(padded) - 2):
            out.add(padded[i : i + 3])
    return out


def trigram_similarity(a: str, b: str) -> float:
    """Python mirror of ``pg_trgm.similarity`` (|A∩B| / |A∪B| over trigram sets).

    ⚠ The PRODUCTION candidate query runs ``similarity()`` in Postgres, where the operator is
    index-backed. This mirror exists so the rule is unit-testable without a database and so
    bare-dict callers land on the same number; it is not a substitute for the SQL. Any future
    divergence is a defect — pin it with a DB-backed parity test before trusting it at scale.
    """
    ta, tb = _trigrams(a), _trigrams(b)
    if not ta or not tb:
        return 0.0
    union = len(ta | tb)
    return len(ta & tb) / union if union else 0.0


def candidate_pairs(
    claims: list[Any],
    *,
    attribute_names: dict | None = None,
    attr_sim: float = DEFAULT_ATTR_SIM,
    max_group_pairs: int = DEFAULT_MAX_GROUP_PAIRS,
    support_validator: str = "v1",
) -> CandidateSet:
    """DoR §3.2's chosen rule (R), pure over in-memory claims.

    An unordered pair of live **text** claims (the caller supplies the production eligibility
    filter: canonical attribute, active/degraded doc, unsuperseded, non-advisory) such that:

    1. same ``entity_id``;
    2. same ``attribute_id`` **OR** ``trigram_similarity`` of the two canonical attribute names
       ``>= attr_sim`` (O3 — the OI-72 fragmentation mitigation);
    3. ``scope_compatibility(a.scope, b.scope) == "comparable"`` — incompatible/incomparable
       scopes are the structured pass's ``scope_mismatch`` territory and a measured
       false-positive shape (rule-vs-exception pairs differ in conditions);
    4. **distinct quotes** — identical-quote pairs (24% of the O2 pool) are OI-80 jitter or
       OI-109 polarity defects; they go to :attr:`CandidateSet.defect_pairs`, never to a verdict;
    5. **no polarity condition** — O1's measured basis: polarity keeps only the 1.1% of text
       claims that negate and discards the class this hunts (real prose conflicts are typically
       affirm×affirm), and polarity is extractor-unreliable (OI-109: opposite polarity minted
       from the IDENTICAL span);
    6. per-group pair cap, with the skip counted (never silent).

    ``support_validator`` (OI-603 L2, Q15 (a)): "v2" makes clause 4 key on the value anchor and
    REQUIRES every claim object to carry ``support`` / ``chunk_id`` (see :func:`_same_quote_defect`).
    ⚠ This function has NO production caller today (tests and the OI-113 replay only).

    ``cross_doc`` is computed per pair and carried, NOT gated on (DoR §3.3): a hard cross-doc
    gate would permanently blind the producer to real within-document errata. It orders
    adjudication and must stratify the weekly precision sample.
    """
    attribute_names = attribute_names or {}
    by_entity: dict[Any, list[Any]] = {}
    for c in claims:
        if c.value_type != "text":
            continue
        by_entity.setdefault(c.entity_id, []).append(c)

    pairs: list[SemanticPair] = []
    defects: list[SemanticPair] = []
    groups_skipped = 0

    for members in by_entity.values():
        ordered = sorted(members, key=lambda c: c.claim_id)
        n = len(ordered)
        if n * (n - 1) // 2 > max_group_pairs:
            groups_skipped += 1
            log.warning(
                "contradict/semantic: entity group of %d text claims exceeds the "
                "max_group_pairs=%d budget — candidate pairs NOT generated (persisted as "
                "groups_skipped, OI-29)",
                n,
                max_group_pairs,
            )
            continue
        for i in range(n):
            for j in range(i + 1, n):
                a, b = ordered[i], ordered[j]
                same_attr = a.attribute_id == b.attribute_id
                if not same_attr:
                    na = attribute_names.get(a.attribute_id, "")
                    nb = attribute_names.get(b.attribute_id, "")
                    if trigram_similarity(na, nb) < attr_sim:
                        continue
                if scope_compatibility(a.scope, b.scope) != "comparable":
                    continue
                pair = SemanticPair(
                    a=a,
                    b=b,
                    pair_key=dedupe_key(False, [a.claim_id, b.claim_id]),
                    cross_doc=a.doc_id != b.doc_id,
                    same_attribute=same_attr,
                )
                if _same_quote_defect(a, b, support_validator=support_validator):
                    defects.append(pair)
                    continue
                pairs.append(pair)

    # DoR §3.3: cross-doc first — the prior is strongly cross-doc, so the adjudication budget
    # buys the most there. Deterministic tiebreak on pair_key keeps runs replayable.
    pairs.sort(key=lambda p: (not p.cross_doc, p.pair_key))
    return CandidateSet(pairs=pairs, groups_skipped=groups_skipped, defect_pairs=defects)


# ---------------------------------------------------------------------------
# §4 — the verdict engine
# ---------------------------------------------------------------------------

#: DoR §4.2 output contract. ``uncertain`` and ``error`` are ENGINE labels, never model output:
#: ``uncertain`` is a non-unanimous vote outcome, ``error`` is the fail-closed trail (§4.4).
MODEL_VERDICTS = frozenset(
    {"contradiction", "compatible", "unrelated", "same_statement", "underspecified"}
)
ENGINE_VERDICTS = frozenset({"uncertain", "error"})
ALL_VERDICTS = MODEL_VERDICTS | ENGINE_VERDICTS

#: DoR §4.3: k independent calls, mint on unanimity. Requiring unanimity biases the noise
#: AGAINST minting — the correct direction, because a missed pair is recoverable on the next
#: re-run while a minted false tension spends irreversible review budget. The shipped operating
#: point (2/3 vs 3/3) is chosen AT GATE TIME from the §5 gold measurement, not now.
DEFAULT_VOTES = 3
DEFAULT_MINT_VOTES = 3
DEFAULT_VERDICT_MAX_TOKENS = 200

_prompt_cache: str | None = None


def load_verdict_prompt() -> str:
    global _prompt_cache
    if _prompt_cache is None:
        _prompt_cache = PROMPT_PATH.read_text(encoding="utf-8").strip()
    return _prompt_cache


def verdict_model(cfg: Any) -> str:
    """Design §2, DEFINITIVE: the phase-resolved generation endpoint.

    NEVER a literal ``km-generate``. ``[contradiction] verdict_endpoint`` is an optional override
    seam (mirroring ``KM_EXTRACT_ENDPOINT``'s precedence pattern) that defaults to
    :func:`km.common.config.generate_model`; it is not needed at v1 and is unset by default.
    """
    override = _contradiction_section(cfg).get("verdict_endpoint")
    return str(override) if override else generate_model(cfg)


def _claim_block(label: str, c: Any) -> str:
    return (
        f"{label}:\n"
        f"  attribute: {getattr(c, 'attribute_name', '') or ''}\n"
        f"  modality: {getattr(c, 'modality', '')}\n"
        f"  polarity: {getattr(c, 'polarity', '')}\n"
        f"  value: {getattr(c, 'value_raw', '')!r}\n"
        f"  document: {getattr(c, 'doc_title', '')!r}\n"
        f"  document date: {getattr(c, 'asserted_at', None)}\n"
        f"  authority tier: {getattr(c, 'authority_tier', '')}\n"
        f"  scope: {json.dumps(getattr(c, 'scope', {}) or {}, ensure_ascii=False, sort_keys=True)}\n"
        f"  quote: {getattr(c, 'quote', '')!r}"
    )


def render_verdict_messages(pair: SemanticPair, *, entity_name: str = "") -> list[dict]:
    """DoR §4.2 input contract. Bilingual pairs are presented VERBATIM — no translation
    (language policy: surface/quote fields keep their source language)."""
    body = "\n".join(
        [
            f"Entity: {entity_name}",
            f"Same attribute: {'yes' if pair.same_attribute else 'no'}",
            f"Cross-document: {'yes' if pair.cross_doc else 'no'}",
            "",
            _claim_block("Claim A", pair.a),
            "",
            _claim_block("Claim B", pair.b),
        ]
    )
    return [
        {"role": "system", "content": load_verdict_prompt()},
        {"role": "user", "content": body},
    ]


@dataclass(frozen=True)
class VerdictRecord:
    """One ``km.semantic_verdicts`` row, pre-write."""

    pair_key: str
    claim_ids: list[str]
    prompt_version: str
    model: str
    verdict: str
    votes: list[dict]
    cross_doc: bool

    @property
    def is_error(self) -> bool:
        return self.verdict == "error"


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_verdict_json(raw: str) -> dict:
    """Strict-ish boundary parse of DoR §4.2's JSON. Raises ``ValueError`` on anything the
    contract does not allow — the caller's ONE repair retry then applies (§4.2), and a second
    failure is a model failure that fails CLOSED (§4.4)."""
    text_ = (raw or "").strip()
    if text_.startswith("```"):
        text_ = text_.strip("`")
        text_ = text_.split("\n", 1)[1] if "\n" in text_ else text_
    match = _JSON_RE.search(text_)
    if not match:
        raise ValueError("no JSON object in verdict response")
    obj = json.loads(match.group(0))
    if not isinstance(obj, dict):
        raise ValueError("verdict response is not a JSON object")
    verdict = obj.get("verdict")
    if verdict not in MODEL_VERDICTS:
        raise ValueError(f"verdict {verdict!r} is not one of {sorted(MODEL_VERDICTS)}")
    kind = obj.get("conflict_kind")
    if verdict == "contradiction":
        if kind not in ("value", "norm", "condition"):
            raise ValueError(f"conflict_kind {kind!r} invalid for a contradiction verdict")
    elif kind not in (None, ""):
        raise ValueError("conflict_kind is only permitted on a contradiction verdict")
    return {
        "verdict": verdict,
        "conflict_kind": kind or None,
        "rationale": str(obj.get("rationale") or ""),
    }


def adjudicate_pair(
    llm: Any,
    cfg: Any,
    pair: SemanticPair,
    *,
    entity_name: str = "",
    votes: int = DEFAULT_VOTES,
    mint_votes: int = DEFAULT_MINT_VOTES,
) -> VerdictRecord:
    """DoR §4.3/§4.4: k independent temp-0 calls, unanimity to mint, fail CLOSED and loud.

    km-extract's GDN batch non-determinism is config-unfixable (OI-69) and the generation stack
    shares the MoE/FP8 variance class, so a single temp-0 call is not a stable function of its
    input. Repetition converts per-call noise into a stable statistic — the Part-A saturation
    insight applied to a verdict instead of a sighting.

    A pair whose votes cannot be completed mints NOTHING and records ``verdict='error'``: those
    rows are the next run's work queue (errors are transient by assumption, never permanent
    verdicts). Fail-open is exactly the shipped bug; fail-closed *silently* is the project's
    named meta-risk — hence the persisted row AND the WARNING.
    """
    model = verdict_model(cfg)
    messages = render_verdict_messages(pair, entity_name=entity_name)
    recorded: list[dict] = []
    errored = False
    for i in range(votes):
        parsed: dict | None = None
        last_error = ""
        for attempt in range(2):  # one malformed-JSON repair retry (§4.2)
            try:
                raw = llm.generate(
                    messages,
                    model=model,
                    max_tokens=DEFAULT_VERDICT_MAX_TOKENS,
                    temperature=0.0,
                    # Owner ruling 2026-09-14: a 200-token JSON verdict. A reasoning trace
                    # both starves the budget and would precede the JSON the parser reads;
                    # every failure here fails CLOSED (§4.2), so a trace would silently zero
                    # the semantic arm. Claim-plane — see km.common.llm.thinking_kwargs.
                    extra_body=thinking_kwargs(False),
                )
                parsed = parse_verdict_json(raw)
                break
            except Exception as exc:  # noqa: BLE001 — every failure shape fails closed
                last_error = f"{type(exc).__name__}: {exc}"
                log.warning(
                    "contradict/semantic: verdict call %d/%d attempt %d failed for pair %s — %s",
                    i + 1,
                    votes,
                    attempt + 1,
                    pair.pair_key,
                    last_error,
                )
        if parsed is None:
            errored = True
            recorded.append({"vote": i + 1, "error": last_error})
        else:
            recorded.append({"vote": i + 1, **parsed})

    if errored:
        return VerdictRecord(
            pair_key=pair.pair_key,
            claim_ids=sorted([pair.a.claim_id, pair.b.claim_id]),
            prompt_version=PROMPT_VERSION,
            model=model,
            verdict="error",
            votes=recorded,
            cross_doc=pair.cross_doc,
        )

    contradiction_votes = sum(1 for v in recorded if v.get("verdict") == "contradiction")
    if contradiction_votes >= mint_votes:
        verdict = "contradiction"
    elif contradiction_votes > 0:
        verdict = "uncertain"  # visible, never minted (§4.3)
    else:
        # Unanimous non-contradiction: report the modal model label so the negative verdict is
        # first-class and queryable (§4.6 purpose (b)), not flattened to "not a contradiction".
        labels = [v.get("verdict") for v in recorded]
        verdict = max(set(labels), key=labels.count) or "unrelated"
    return VerdictRecord(
        pair_key=pair.pair_key,
        claim_ids=sorted([pair.a.claim_id, pair.b.claim_id]),
        prompt_version=PROMPT_VERSION,
        model=model,
        verdict=str(verdict),
        votes=recorded,
        cross_doc=pair.cross_doc,
    )


def should_mint(record: VerdictRecord) -> bool:
    """G5's mint predicate. The ONLY thing that may cause a ``producer='semantic_llm'`` row."""
    return record.verdict == "contradiction"


# ---------------------------------------------------------------------------
# G5 — producer-scoped persistence
# ---------------------------------------------------------------------------

_INSERT_VERDICT_SQL = text(
    """
    INSERT INTO km.semantic_verdicts
        (pair_key, claim_ids, prompt_version, model, verdict, votes, cross_doc, tension_id)
    VALUES
        (:pair_key, :claim_ids, :prompt_version, :model, :verdict,
         CAST(:votes AS jsonb), :cross_doc, :tension_id)
    ON CONFLICT (store_id, pair_key, prompt_version) DO UPDATE SET
        verdict    = EXCLUDED.verdict,
        votes      = EXCLUDED.votes,
        model      = EXCLUDED.model,
        cross_doc  = EXCLUDED.cross_doc,
        tension_id = COALESCE(EXCLUDED.tension_id, km.semantic_verdicts.tension_id)
    RETURNING verdict_id
    """
)

_ADJUDICATED_PAIRS_SQL = text(
    "SELECT pair_key FROM km.semantic_verdicts "
    "WHERE prompt_version = :pv AND verdict <> 'error' AND pair_key = ANY(:keys)"
)


def already_adjudicated(conn: Connection, pair_keys: list[str], *, prompt_version: str) -> set[str]:
    """DoR §4.6 purpose (a) — idempotence. ``verdict='error'`` rows are deliberately NOT
    included: they are the re-run's work queue."""
    if not pair_keys:
        return set()
    return {
        r.pair_key
        for r in conn.execute(_ADJUDICATED_PAIRS_SQL, {"pv": prompt_version, "keys": pair_keys})
    }


def write_verdict(conn: Connection, record: VerdictRecord, *, tension_id: Any = None) -> Any:
    """Persist one verdict row inside the CALLER'S transaction (the orchestrator's core
    guarantee: a stage's DB writes and its job-state transition are one transaction).

    G5: a mint must pass ``tension_id`` here, so a ``producer='semantic_llm'`` tension without a
    verdict back-reference is impossible by construction and any stray mint is detectable from
    state alone.
    """
    return conn.execute(
        _INSERT_VERDICT_SQL,
        {
            "pair_key": record.pair_key,
            "claim_ids": record.claim_ids,
            "prompt_version": record.prompt_version,
            "model": record.model,
            "verdict": record.verdict,
            "votes": json.dumps(record.votes, default=str),
            "cross_doc": record.cross_doc,
            "tension_id": tension_id,
        },
    ).scalar_one()


ORPHAN_MINT_CENSUS_SQL = text(
    """
    SELECT count(*) FROM km.tensions t
     WHERE t.producer = :producer
       AND NOT EXISTS (
             SELECT 1 FROM km.semantic_verdicts v WHERE v.tension_id = t.tension_id
           )
    """
)


def orphan_semantic_mints(conn: Connection) -> int:
    """G5's verification query: must always be 0."""
    return int(conn.execute(ORPHAN_MINT_CENSUS_SQL, {"producer": SEMANTIC_PRODUCER}).scalar_one())
