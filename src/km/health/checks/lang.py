"""E8 §A8 — the two config-plane language checks.

`lang.registry_lockstep`: the live stemmer wiring, the FTS trigger and the eval frames must
agree with `km.common.lang`. Activating a language is a PROCEDURE (registry row +
`km.toml [languages].active` + one migration + `schema-snapshot.sh --rebuild` in the same
commit, OI-115). Half of it landing is the failure this check exists to make visible: a chunk
whose language has no stemmer branch is indexed by the both-stemmer ELSE arm — retrievable,
not obviously broken, and wrong.

**Two trigger shapes, read from the catalog rather than assumed.** Migration 0039 replaces
0001's two-branch `km.chunks_tsv_update` with one that calls a generated `km.lang_regconfig(
code)` map. Both are legitimate postures during E8 (0039 is applied per database, not
globally), so the check reads `pg_get_functiondef` FIRST and asserts the property that shape
actually carries:

* **`lang_regconfig` shape** — the live map must equal `REGCONFIG_BY_CODE` code for code, must
  answer NULL for the frame-only/no-stemmer controls, and the trigger must call it.
* **`legacy` shape (0001)** — the trigger's own `NEW.language = '<code>'` branches must be
  exactly `first_class()`, each with that code's registry regconfig, and no ACTIVE mapped code
  may be left without one. A regression from the 0039 shape back to this one is caught by the
  migration ledger and the schema fingerprint (`km status`), not here — this check's job is to
  keep the REGISTRY and whatever is deployed in lockstep.

Clause (vii) (E9 B1) is shape-independent and sits on top of both: an ACTIVE language with no
stemmer takes the BIGRAM path, so its branch must actually CALL `km.han_bigrams` and that
function must be deployed. A `zh` branch that exists but indexes through the russian||english
union is exactly the half-landed state migration 0040 exists to leave no room for.

Clause (x) (Farsi DESIGN §2.9, session 141b) is the fold-path analogue of (vii): an ACTIVE language in `FOLD_PATH`
(fa) must have a trigger branch that CALLS each of its fold functions (`km.fa_fold`, `km.fa_fold_solid`, migration
0065), and each must be deployed. fa's regconfig is 'simple' (not NULL), so it is NOT on the bigram path and
(iv)/(vii) never demand km.han_bigrams of it; clause (i) demands the 0065 map row `fa -> simple` on every database.

Clause (viii) (OI-266 m11) is pure and DB-free: the certified extractor prompt's RENDERED bytes
(the template file with the chunk-tag `language` list re-rendered from `first_class`, minus the codes
`km.claims.prompt.PROMPT_ENUMERATION_HELD_OUT` holds out of it: fa, R-142-200 / D-393) must hash
to the sha `EXTRACTOR_VERSION` was pinned to (`km.claims.prompt.EXTRACTOR_PROMPT_SHA256`). The
R-3 staleness rule retires a spot-check row by version alone, so a `first_class` edit that
changes the prompt without a version bump would leave every row reading "current" against a
prompt the model never saw when the row was measured. Both shas are recorded in `measured`, so
the persisted snapshot carries the comparison and not just its verdict.

`lang.spot_check_due`: the 2026-09-02 ruling makes every Latin/Cyrillic-script language
canonical by default; this names the ones whose instrument is missing or STALE.

Nothing here writes and nothing here degrades: FAIL takes the standard admin-notification
path (D-IMPL-200 r5 — detect, record, notify; act never).

Cost (OI-201): `ctx.bound()` on both, one 34-row function-map query + one catalog read for the
first, two bounded aggregates for the second. The enum clause is pure `typing.get_args` over
already-imported annotations — no I/O at all.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, get_args

from sqlalchemy import text

from km.claims.prompt import (
    PROMPT_ENUMERATION_HELD_OUT,
    live_extractor_version,
    prompt_version_lockstep,
)
from km.claims.spot_check import due_languages
from km.common.config import ConfigError
from km.common.lang import (
    KNOWN,
    REGCONFIG_BY_CODE,
    Tier,
    active,
    first_class,
    query_detect_extra,
    spec,
    tier_of,
)
from km.health import deferral as deferral_mod
from km.health.context import HealthContext
from km.health.types import FAIL, OK, WARN, CheckResult

__all__ = [
    "FOLD_PATH",
    "LEGACY_SHAPE",
    "MAP_SHAPE",
    "check_registry_lockstep",
    "check_spot_check_due",
    "legacy_branch_map",
    "trigger_branches",
]

PLANE = "config"

#: Codes the live map MUST answer NULL for: the frame-only labels, a Cyrillic language with
#: no config on this cluster, and the three that E9/E8 care about. NULL is 0001's ELSE arm
#: (russian || english), which is what those chunks get today.
_NULL_CONTROLS: tuple[str, ...] = ("mixed", "und", "uk", "ja", "zh", "foreign")

#: `regproc` rather than a name literal: it resolves through search_path exactly the way the
#: trigger itself does, so this cannot silently read a different schema's function.
_TRIGGER_SQL = text("SELECT pg_get_functiondef('km.chunks_tsv_update'::regproc) AS src")

#: Clause (vii): the bigram path's own function must be DEPLOYED, not just branched to.
_HAN_BIGRAMS_EXISTS_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname = 'km' AND p.proname = 'han_bigrams')"
)

#: Clause (x) (Farsi DESIGN §2.9, session 141b FA-1d.2): an ACTIVE fold-path language's trigger branch must CALL
#: every one of its fold functions, and each must be DEPLOYED. fa indexes 'simple' over BOTH km.fa_fold (ZWNJ ->
#: space) and km.fa_fold_solid (ZWNJ deleted), migration 0065; a branch over the raw text, or no branch at all (fa
#: then falls to the generic mapped-code arm, 'simple' || english over the unfolded text), is the half-landed state
#: clause (vii) exists for on the bigram path.
FOLD_PATH: dict[str, tuple[str, ...]] = {"fa": ("km.fa_fold", "km.fa_fold_solid")}

#: Clause (x): which of the fold functions are deployed in schema km (one read for all of them).
_FOLD_FUNCTIONS_SQL = text(
    "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname = 'km' AND p.proname = ANY(CAST(:names AS text[]))"
)

#: One query for the whole map: unnest the codes, ask the live function about each.
_REGCONFIG_SQL = text(
    "SELECT code, km.lang_regconfig(code)::text AS cfg  FROM unnest(CAST(:codes AS text[])) AS code"
)

#: Frame-only labels. `mixed` is a rollup and `und` an abstention; neither is ever a registry
#: code, so neither may be demanded of `first_class()`.
_FRAME_ONLY = frozenset({"mixed", "und"})

#: The two trigger shapes this check knows how to read (see the module docstring).
MAP_SHAPE = "lang_regconfig"
LEGACY_SHAPE = "legacy"

_BRANCH_RE = re.compile(r"NEW\.language\s*=\s*'([a-z]{2,3})'")
#: A legacy branch and the regconfig its arm stems with — the `'<code>' ... to_tsvector('<cfg>'`
#: pair, non-greedy so a branch binds to the FIRST to_tsvector after it (its own arm).
_LEGACY_PAIR_RE = re.compile(
    r"NEW\.language\s*=\s*'([a-z]{2,3})'.*?to_tsvector\(\s*'([a-z_]+)'", re.DOTALL
)


def _strip_comments(body: str) -> str:
    """``--`` line comments removed: a commented-out branch does not execute, and counting it
    would report coverage that is not there (a false NEGATIVE — the wrong direction for a check
    whose job is to notice a half-landed activation)."""
    return re.sub(r"--[^\n]*", "", body)


def trigger_branches(body: str) -> frozenset[str]:
    """Language codes the trigger body branches on (`NEW.language = '<code>'`).

    Under migration 0039 a STEMMER language has no branch at all — the trigger calls
    `km.lang_regconfig`. Branches remain the mechanism for a language that needs its own
    indexing path (the bigram/Han arm E9 B1 adds for `zh`), and under the LEGACY shape they are
    the whole stemmer map.
    """
    return frozenset(_BRANCH_RE.findall(_strip_comments(body)))


def legacy_branch_map(body: str) -> dict[str, str]:
    """`{code: regconfig}` for 0001's hand-written branches — the legacy shape's stemmer map."""
    out: dict[str, str] = {}
    for code, cfg in _LEGACY_PAIR_RE.findall(_strip_comments(body)):
        out.setdefault(code, cfg)
    return out


#: OI-394 / W8-1: the gold models that answer the QUERY-side question. Their `language`
#: Literal is measured against ``first_class() | query_detect_extra()``, not against
#: ``first_class()`` alone: a query language the detector may NAME must be expressible in the
#: gold that measures it, and naming one is deliberately NOT activation (D-IMPL-235). Every
#: other frame here is CLAIM-side and stays keyed on ``first_class()``.
_QUERY_SIDE_FRAMES: frozenset[str] = frozenset(
    {"km.evalx.goldset.RetrievalQuery.language", "km.evalx.goldset.TaskQuestion.language"}
)


def _answer_map_languages() -> dict[str, frozenset[str]]:
    """The two QUERY-side answer maps, by dotted name (OI-394 clause (ix)). Imported lazily,
    like the goldset: this module is config-plane and must not pull km.retrieval at import."""
    from km.retrieval.ask import EMPTY_SELECTION_ANSWER
    from km.retrieval.composer import _LANGUAGE_INSTRUCTION

    return {
        "ask.EMPTY_SELECTION_ANSWER": frozenset(EMPTY_SELECTION_ANSWER),
        "composer._LANGUAGE_INSTRUCTION": frozenset(_LANGUAGE_INSTRUCTION),
    }


def _goldset_enums() -> dict[str, frozenset[str]]:
    """The three `language` Literals in the gold-set schema, by dotted name."""
    from km.evalx.goldset import ExtractionPassage, RetrievalQuery, TaskQuestion

    out: dict[str, frozenset[str]] = {}
    for model in (ExtractionPassage, RetrievalQuery, TaskQuestion):
        annotation = model.model_fields["language"].annotation
        out[f"km.evalx.goldset.{model.__name__}.language"] = frozenset(get_args(annotation))
    return out


def check_registry_lockstep(ctx: HealthContext) -> list[CheckResult]:
    """Spec §A8 Rev 3, reported as separate `measured` keys because the remedies differ."""
    ctx.bound()
    codes = sorted(active(ctx.cfg.toml))
    gold_langs = sorted(first_class(ctx.cfg.toml))

    # Shape first: which property is even askable of this database.
    body = ctx.conn.execute(_TRIGGER_SQL).scalar_one()
    calls_map = "km.lang_regconfig" in _strip_comments(body)
    shape = MAP_SHAPE if calls_map else LEGACY_SHAPE
    branches = trigger_branches(body)

    regconfig_mismatches: list[dict[str, Any]] = []
    control_not_null: list[dict[str, Any]] = []
    legacy_unstemmed_active: list[str] = []

    if calls_map:
        # (i) + (ii): the live map, one query over the registry's codes plus the NULL controls.
        wanted = sorted(set(REGCONFIG_BY_CODE) | set(_NULL_CONTROLS))
        live = {row.code: row.cfg for row in ctx.conn.execute(_REGCONFIG_SQL, {"codes": wanted})}
        regconfig_mismatches = [
            {"code": code, "registry": REGCONFIG_BY_CODE[code], "sql": live.get(code)}
            for code in sorted(REGCONFIG_BY_CODE)
            if live.get(code) != REGCONFIG_BY_CODE[code]
        ]
        control_not_null = [
            {"code": code, "sql": live[code]}
            for code in _NULL_CONTROLS
            if live.get(code) is not None
        ]
    else:
        # LEGACY (0001): the branches ARE the map, and 0001 only ever stems the first-class
        # languages. Anything else the registry maps is indexed by the russian||english union.
        legacy = legacy_branch_map(body)
        expected = {c: REGCONFIG_BY_CODE[c] for c in gold_langs if c in REGCONFIG_BY_CODE}
        regconfig_mismatches = [
            {"code": code, "registry": expected.get(code), "sql": legacy.get(code)}
            for code in sorted(set(expected) | set(legacy))
            if legacy.get(code) != expected.get(code)
        ]
        legacy_unstemmed_active = [
            code
            for code in codes
            if code in REGCONFIG_BY_CODE and code not in gold_langs and code not in legacy
        ]

    # (iv): an ACTIVE bigram-path language must carry its own branch under EITHER shape.
    missing_bigram = [
        code for code in codes if spec(code).regconfig is None and code not in branches
    ]

    # (vii) E9 B1: an ACTIVE bigram-path language's branch must CALL km.han_bigrams, and the
    # function must exist — a branch that exists but indexes through the union is the
    # half-landed state this check is for.
    bigram_branch_not_wired: list[str] = []
    han_bigrams_missing = False
    bigram_codes = [code for code in codes if spec(code).regconfig is None]
    if bigram_codes:
        han_bigrams_missing = not ctx.conn.execute(_HAN_BIGRAMS_EXISTS_SQL).scalar_one()
        stripped = _strip_comments(body)
        for code in bigram_codes:
            # m-4: the capture stops at the FIRST `ELSIF|ELSE|END IF`, so a future body with a
            # nested IF inside the zh branch would false-FAIL this clause. The anchor is
            # deliberate — it fails visibly and in the safe direction, where a greedy match
            # would accept `km.han_bigrams` from a LATER branch.
            branch = re.search(
                rf"NEW\.language\s*=\s*'{code}'\s+THEN(.*?)(?:ELSIF|ELSE|END IF)",
                stripped,
                re.DOTALL,
            )
            if branch is None or "km.han_bigrams" not in branch.group(1):
                bigram_branch_not_wired.append(code)

    # (x) Farsi DESIGN §2.9: an ACTIVE fold-path language's branch must CALL each fold function, and each must be
    # deployed. Same capture anchor as (vii) (m-4): it fails visibly and in the safe direction. A function name is
    # matched as a CALL (`name(`), because km.fa_fold is a prefix of km.fa_fold_solid.
    fold_branch_not_wired: list[str] = []
    fold_functions_missing: list[str] = []
    fold_codes = [code for code in codes if code in FOLD_PATH]
    if fold_codes:
        wanted_fns = sorted({fn for code in fold_codes for fn in FOLD_PATH[code]})
        deployed = {
            f"km.{row.proname}"
            for row in ctx.conn.execute(
                _FOLD_FUNCTIONS_SQL, {"names": [fn.removeprefix("km.") for fn in wanted_fns]}
            )
        }
        fold_functions_missing = [fn for fn in wanted_fns if fn not in deployed]
        stripped = _strip_comments(body)
        for code in fold_codes:
            branch = re.search(
                rf"NEW\.language\s*=\s*'{code}'\s+THEN(.*?)(?:ELSIF|ELSE|END IF)",
                stripped,
                re.DOTALL,
            )
            if branch is None or any(
                re.search(rf"{re.escape(fn)}\s*\(", branch.group(1)) is None
                for fn in FOLD_PATH[code]
            ):
                fold_branch_not_wired.append(code)

    # (v): the eval frames, keyed on first_class() — NOT active(). OI-394 / W8-1 SPLITS the
    # comparison: the CLAIM-side frames (ExtractionPassage, FRAME_LANGUAGES) still answer "what
    # does gold measure" = first_class(); the QUERY-side gold models answer "what query language
    # can the gold express" = first_class() | query_detect_extra(). Both directions still bite:
    # a query language the lever names but no gold frame carries is drift (missing), and a
    # frame naming a language neither first_class nor the lever declares is drift (extra).
    enum_mismatches: list[dict[str, Any]] = []
    frames = dict(_goldset_enums())
    from km.evalx.strata_seed import FRAME_LANGUAGES

    frames["km.evalx.strata_seed.FRAME_LANGUAGES"] = FRAME_LANGUAGES
    # Fold 4 (finding 4): a mistyped lever value must FAIL this check by name rather than
    # raise out of it — the runner would then record the whole check UNKNOWN ("did not run"),
    # which is the one surface that should be naming the key.
    config_error = ""
    try:
        query_extra = sorted(query_detect_extra(ctx.cfg.toml))
    except ConfigError as exc:
        config_error = str(exc)
        query_extra = []
    query_langs = frozenset(gold_langs) | frozenset(query_extra)

    def _leverable(code: str) -> bool:
        """Fold 3: a code the lever WOULD accept — SUPPORTED tier and not active. A query-side
        Literal member outside this set can never be lit by any toml, so it is drift, not
        capacity awaiting its line."""
        try:
            return (
                code in KNOWN
                and code not in codes
                and tier_of(code, cfg=ctx.cfg.toml) is (Tier.SUPPORTED)
            )
        except ConfigError:
            return False

    #: A query-side code the gold can express but the deployed lever does not name: inert (the
    #: detector can never produce it), so it is REPORTED, never failed — the check must not go
    #: red on a code-only deploy whose km.toml has not been edited yet. Failing it would also
    #: red `km_test` and every fresh checkout. Drift that IS silent — a query language the
    #: lever names that no gold frame can carry, or a member no registry row knows (a typo) —
    #: still fails below.
    query_frame_unlevered: list[str] = []
    #: The BOTH-SIDES mirror of `query_frame_unlevered`: enum members (claim-side OR
    #: query-side) that are ACTIVE but not yet first-class. Legal during the interval between
    #: the B3 enum opening and the B7 `first_class` flip; reported, never failed.
    enum_active_not_first_class: list[str] = []
    for source, values in sorted(frames.items()):
        declared = values - _FRAME_ONLY
        # W8-3 lane Z (B3 W3.4): an ACTIVE language that is not yet FIRST-CLASS is a legal,
        # EXPECTED member of ANY frame during the interval the wave plan schedules — §4 W8-5
        # reads "`lang.registry_lockstep` green — the enum opening already landed with B3",
        # i.e. the goldset opening PRECEDES the `first_class` flip by design. It is subtracted
        # from `extra` on BOTH sides and REPORTED instead (`measured.
        # enum_active_not_first_class` + the detail line), never failed — the same
        # treatment the query side already gives a code the lever has not yet named.
        pre_first_class = {c for c in declared - frozenset(gold_langs) if c in set(codes)}
        if pre_first_class:
            enum_active_not_first_class = sorted(set(enum_active_not_first_class) | pre_first_class)
        if source in _QUERY_SIDE_FRAMES:
            missing = sorted(query_langs - declared)
            # EXTRA on the query side is measured against the REGISTRY: a code KNOWN to
            # km.common.lang is a legal, inert enum member awaiting its toml line; anything
            # else is a typo that no lever could ever light.
            inert = {c for c in declared - query_langs if _leverable(c)}
            extra = sorted(declared - query_langs - inert - pre_first_class)
            query_frame_unlevered = sorted(set(query_frame_unlevered) | inert)
            expected_set = "first_class|query_detect_extra (extra: leverable registry codes)"
        else:
            # What still FAILS, both directions: a first-class language MISSING from a frame
            # (gold cannot measure what the system calls first-class), and a member that is
            # NEITHER active nor first-class — drift, or a typo no activation could ever light.
            missing = sorted(frozenset(gold_langs) - declared)
            extra = sorted(declared - frozenset(gold_langs) - pre_first_class)
            expected_set = "first_class (extra: ACTIVE languages awaiting the first_class flip)"
        if missing or extra:
            enum_mismatches.append(
                {
                    "source": source,
                    "expected_set": expected_set,
                    "missing": missing,
                    "extra": extra,
                }
            )

    # (ix) OI-394 fold 2: every LEVERED language must have BOTH answer-map rows. km.common.lang
    # cannot check this (it may not import km.retrieval), and the lever's tier refusal does not
    # cover the "a KNOWN, SUPPORTED code is added tomorrow without its two rows" case — which is
    # exactly the query_language/answer_language lie the lever exists to remove.
    answer_maps = _answer_map_languages()
    query_answer_map_gaps = [
        {
            "code": code,
            "missing": sorted(name for name, langs in answer_maps.items() if code not in langs),
        }
        for code in query_extra
        if any(code not in langs for langs in answer_maps.values())
    ]

    # (vi): pure — the two registry tables agree with each other.
    spec_map_mismatches = [
        {"code": code, "spec": spec(code).regconfig, "map": REGCONFIG_BY_CODE.get(code)}
        for code in sorted(KNOWN)
        if spec(code).regconfig != REGCONFIG_BY_CODE.get(code)
    ]

    # (viii) OI-266 m11: pure — the rendered extractor prompt (THIS toml's first_class) is the
    # prompt EXTRACTOR_VERSION was pinned to. Rendered from ctx.cfg.toml, not the loader's
    # process cache, so the check answers about the config in front of it.
    prompt = prompt_version_lockstep(ctx.cfg.toml)
    prompt_version_mismatch = not prompt["in_lockstep"]
    # ADOPT-XP2A (R-146-47; DESIGN-ADOPT-XP2A D3 / 4.4): with the unit-indexed mode ON the claim stamp must be the one
    # paired with the prompt lever (unit_extract.PROMPT_STAMPS) — a lever flipped or a stamp renamed alone FAILS
    prompt_stamp_mismatch = bool(prompt.get("unit_mode")) and not prompt.get(
        "stamp_matches_variant", False
    )

    ok = not (
        config_error
        or query_answer_map_gaps
        or regconfig_mismatches
        or control_not_null
        or legacy_unstemmed_active
        or missing_bigram
        or han_bigrams_missing
        or bigram_branch_not_wired
        or fold_branch_not_wired
        or fold_functions_missing
        or enum_mismatches
        or spec_map_mismatches
        or prompt_version_mismatch
        or prompt_stamp_mismatch
    )
    if ok:
        stemmers = (
            f"{len(REGCONFIG_BY_CODE)} regconfig codes agree with km.lang_regconfig; "
            "trigger reads the map"
            if shape == MAP_SHAPE
            else f"legacy trigger stems exactly first_class ({', '.join(gold_langs)}); "
            "km.lang_regconfig not deployed here (migration 0039 pending)"
        )
        query_frame = (
            f"query frame >= first_class|query_detect_extra {{{', '.join(sorted(query_langs))}}}"
            if query_extra
            else f"query frame >= first_class {{{', '.join(gold_langs)}}} "
            "(query_detect_extra absent)"
        )
        if query_frame_unlevered:
            query_frame += (
                f" [gold can express {', '.join(query_frame_unlevered)}; "
                "[languages].query_detect_extra does not name them, so the detector never "
                "returns them]"
            )
        claim_frame = f"claim frame == first_class {{{', '.join(gold_langs)}}}"
        if enum_active_not_first_class:
            claim_frame += (
                f" [gold can express {', '.join(enum_active_not_first_class)}; "
                "ACTIVE but not yet [languages].first_class, so the enum opening is ahead of "
                "the flip, as the wave plan schedules]"
            )
        detail = f"{stemmers}; {claim_frame}; {query_frame}; " + (
            f"unit-indexed extractor prompt {prompt['extractor_version']} (prompt_variant "
            f"{prompt.get('prompt_variant')}) renders its pinned bytes "
            f"(sha256 {prompt['unit_prompt_sha256'][:12]}…)"
            if prompt.get("unit_mode")
            else f"extractor prompt {prompt['extractor_version']} renders its pinned bytes "
            f"(sha256 {prompt['rendered_prompt_sha256'][:12]}…)"
        )
    else:
        parts: list[str] = []
        if regconfig_mismatches:
            source = "km.lang_regconfig" if shape == MAP_SHAPE else "the legacy FTS trigger"
            parts.append(
                f"{source} disagrees with the registry for "
                + ", ".join(
                    f"{m['code']} (registry {m['registry']}, sql {m['sql']})"
                    for m in regconfig_mismatches
                )
            )
        if control_not_null:
            parts.append(
                "km.lang_regconfig should return NULL for "
                + ", ".join(f"{m['code']} (got {m['sql']})" for m in control_not_null)
            )
        if legacy_unstemmed_active:
            parts.append(
                "activated with no stemmer branch under the legacy (pre-0039) trigger: "
                + ", ".join(legacy_unstemmed_active)
            )
        if missing_bigram:
            parts.append(
                "no FTS trigger branch for "
                + ", ".join(f"{c} (bigram path)" for c in missing_bigram)
            )
        if han_bigrams_missing:
            parts.append("km.han_bigrams is not deployed")
        if bigram_branch_not_wired:
            parts.append(
                "; ".join(
                    f"bigram branch for {c} does not call km.han_bigrams"
                    for c in bigram_branch_not_wired
                )
            )
        if fold_branch_not_wired:
            parts.append(
                "; ".join(
                    f"fold branch for {c} does not call {', '.join(FOLD_PATH[c])}"
                    for c in fold_branch_not_wired
                )
            )
        for fn in fold_functions_missing:
            parts.append(f"{fn} is not deployed")
        for mismatch in enum_mismatches:
            parts.append(
                f"{mismatch['source']} (vs {mismatch['expected_set']}) "
                f"missing {mismatch['missing']} extra {mismatch['extra']}"
            )
        if config_error:
            parts.append(config_error)
        for gap in query_answer_map_gaps:
            parts.append(
                f"[languages].query_detect_extra names {gap['code']}, which has no row in "
                + ", ".join(gap["missing"])
                + " — a query in it would be answered in English while answer_language "
                f"records {gap['code']}"
            )
        for mismatch in spec_map_mismatches:
            parts.append(
                f"registry disagrees with itself for {mismatch['code']}: "
                f"spec {mismatch['spec']} vs REGCONFIG_BY_CODE {mismatch['map']}"
            )
        if prompt_stamp_mismatch:
            parts.append(
                f"[extraction.unit_indexed].claim_extractor_version {prompt['extractor_version']} is not the stamp "
                f"paired with prompt_variant {prompt.get('prompt_variant')!r} (km.claims.unit_extract.PROMPT_STAMPS) "
                "— a lever flipped or a stamp renamed alone: claims of one prompt would carry another prompt's R-3 "
                "key; change the two together (km.toml, then the restart)"
            )
        if prompt_version_mismatch and prompt.get("unit_mode"):
            parts.append(
                "[extraction.unit_indexed] is ON but its prompts do not render their pins (prompt_variant "
                f"{prompt.get('prompt_variant')}; unit-indexed "
                f"claims prompt sha256 {prompt['unit_prompt_sha256']} vs pin {prompt['unit_prompt_pin']}; "
                f"relation step {prompt.get('relation_step_prompt_sha256')} vs pin "
                f"{prompt.get('relation_step_prompt_pin')}) — every spot_check row stamped "
                f"{prompt['extractor_version']} reads current against a prompt it never measured; the "
                "extract stage refuses the mode on these bytes"
            )
        elif prompt_version_mismatch:
            parts.append(
                f"the rendered extractor prompt (sha256 {prompt['rendered_prompt_sha256']}, "
                f'chunk tag language="{prompt["chunk_language_values"]}" from first_class '
                f"{{{', '.join(gold_langs)}}} minus the prompt-held-out "
                f"{{{', '.join(sorted(PROMPT_ENUMERATION_HELD_OUT))}}}) is NOT the prompt "
                f"EXTRACTOR_VERSION {prompt['extractor_version']} was pinned to (EXTRACTOR_PROMPT_SHA256 "
                f"{prompt['pinned_prompt_sha256']}) — every spot_check row stamped "
                f"{prompt['extractor_version']} reads current against a prompt it never measured; bump "
                "EXTRACTOR_VERSION + re-pin EXTRACTOR_PROMPT_SHA256 together, or revert the "
                "template / first_class edit"
            )
        detail = "language activation is NOT in lockstep — " + "; ".join(parts)

    return [
        CheckResult(
            check_id="lang.registry_lockstep",
            plane=PLANE,
            status=OK if ok else FAIL,
            measured={
                "active": codes,
                "first_class": gold_langs,
                "query_detect_extra": query_extra,
                "query_frame_unlevered": query_frame_unlevered,
                "enum_active_not_first_class": enum_active_not_first_class,
                "query_answer_map_gaps": query_answer_map_gaps,
                "config_error": config_error,
                "trigger_shape": shape,
                "regconfig_mismatches": regconfig_mismatches,
                "control_not_null": control_not_null,
                "trigger_calls_lang_regconfig": calls_map,
                "trigger_branches": sorted(branches),
                "legacy_unstemmed_active": legacy_unstemmed_active,
                "missing_bigram_branches": missing_bigram,
                "han_bigrams_present": not han_bigrams_missing,
                "bigram_branch_not_wired": bigram_branch_not_wired,
                "fold_branch_not_wired": fold_branch_not_wired,
                "fold_functions_missing": fold_functions_missing,
                "enum_mismatches": enum_mismatches,
                "spec_map_mismatches": spec_map_mismatches,
                # (viii): persisted with the snapshot so the comparison itself is on record.
                "extractor_version": prompt["extractor_version"],
                "rendered_prompt_sha256": prompt["rendered_prompt_sha256"],
                "pinned_prompt_sha256": prompt["pinned_prompt_sha256"],
                "chunk_language_values": prompt["chunk_language_values"],
                "prompt_version_mismatch": prompt_version_mismatch,
                # D-383 F1: with [extraction.unit_indexed] ON, the unit / relation-step prompt shas and pins too
                # (ADOPT-XP2A: and the lever with its stamp pairing)
                **(
                    {"prompt_stamp_mismatch": prompt_stamp_mismatch}
                    if prompt.get("unit_mode")
                    else {}
                ),
                **{
                    k: prompt[k]
                    for k in (
                        "unit_mode",
                        "prompt_variant",
                        "stamp_matches_variant",
                        "unit_prompt_sha256",
                        "unit_prompt_pin",
                        "relation_step_prompt_sha256",
                        "relation_step_prompt_pin",
                    )
                    if k in prompt
                },
            },
            evidence=(
                "pg_get_functiondef('km.chunks_tsv_update'::regproc) for the shape, then either "
                "km.lang_regconfig(code) over km.common.lang.REGCONFIG_BY_CODE + the NULL "
                "controls (migration 0039) or the legacy trigger's own branch map; plus "
                "typing.get_args over km.evalx.goldset's three language Literals and "
                "km.evalx.strata_seed.FRAME_LANGUAGES vs km.common.lang.first_class(); plus "
                "pg_proc for the FOLD_PATH functions of active fold-path languages (fa); plus "
                "sha256(km.claims.prompt.render_extractor_prompt(toml)) vs "
                "EXTRACTOR_PROMPT_SHA256 (OI-266 m11)"
            ),
            undo_hint="lang_activation_lockstep",
            detail=detail,
        )
    ]


def check_spot_check_due(ctx: HealthContext) -> list[CheckResult]:
    """A SUPPORTED, non-first-class language past the corpus chunk threshold whose silver
    spot check is missing or STALE is a trust grant with no live instrument behind it
    (spec §A6.3).

    Change-triggered by construction: it answers only when a language has CROSSED the
    threshold, and it NOTIFIES — it never degrades anything and there is no timer
    (D-IMPL-200, and the owner's no-recurring-QA rule). The admin decides when the spot check
    runs; while it is outstanding the language stays SUPPORTED and the signal stays visible.

    R-142-104 (3) / H1: an audited DEFERRAL (``km health-defer``; :mod:`km.health.deferral`) turns
    the FAIL into a WARN while it holds — for the languages it names, each while its chunk count is
    <= the recorded figure, until its expiry date. Anything it does not cover (an unnamed or grown
    language, any STALE row, an expired or revoked deferral) FAILs as before, with the lapse named.
    ``measured`` carries the due set AND the deferral, so the WARN hides nothing.
    """
    ctx.bound()
    reading = due_languages(ctx.conn, ctx.cfg.toml)
    measured: dict[str, Any] = {
        "threshold": reading.threshold,
        "chunk_counts": reading.chunk_counts,
        "due": reading.due,
        "stale": reading.stale,
    }
    evidence = (
        "km.claims.spot_check.due_languages: chunks per language over active|degraded "
        "documents vs the newest spot_check% row per language in km.strata_gates; the newest "
        "health.deferral audit row for this check (R-142-104 H1)"
    )
    if reading.names:
        parts = [f"{c} ({n} chunks)" for c, n in sorted(reading.due.items())]
        parts += [
            f"{c} (STALE — row {v['eval_run_id']}, live {live_extractor_version(ctx.cfg.toml)})"
            for c, v in sorted(reading.stale.items())
        ]
        detail = "silver spot check due: " + ", ".join(parts)
        status = FAIL
        deferral = _read_spot_check_deferral(ctx, measured)
        if deferral is not None:
            verdict = deferral_mod.evaluate(
                deferral, reading.due, reading.stale, ctx.now.astimezone(_dt.UTC).date()
            )
            measured["deferral"] = {
                **deferral.as_measured(),
                "holds": verdict.holds,
                "deferred": verdict.deferred,
                "lapsed": verdict.lapsed,
            }
            if verdict.holds:
                status = WARN
                until = (
                    f"until {deferral.expires.isoformat()} or " if deferral.expires else "until "
                )
                figures = ", ".join(f"{c} <= {n}" for c, n in sorted(deferral.languages.items()))
                detail += (
                    f" — DEFERRED by {deferral.ruling} (audit {deferral.audit_id}, "
                    f"{deferral.actor}) {until}a count grows past its recorded figure "
                    f"({figures})"
                )
            else:
                detail += f" — deferral {deferral.ruling} does not hold: " + "; ".join(
                    verdict.lapsed
                )
        return [
            CheckResult(
                check_id="lang.spot_check_due",
                plane=PLANE,
                status=status,
                measured=measured,
                evidence=evidence,
                undo_hint="lang_spot_check",
                detail=detail,
            )
        ]
    return [
        CheckResult(
            check_id="lang.spot_check_due",
            plane=PLANE,
            status=OK,
            measured=measured,
            evidence=evidence,
            undo_hint="lang_spot_check",
            detail=(
                f"no supported language past {reading.threshold} chunks without a current "
                "spot check"
            ),
        )
    ]


def _read_spot_check_deferral(ctx: HealthContext, measured: dict[str, Any]) -> Any:
    """The newest ``health.deferral`` row for this check, or None. A failed read is recorded in
    ``measured`` and reads as NO deferral (fail-safe: the check stays FAIL), inside a savepoint so
    it cannot abort the transaction the other checks share."""
    try:
        with ctx.conn.begin_nested():
            return deferral_mod.read_deferral(ctx.conn, "lang.spot_check_due")
    except Exception as exc:  # noqa: BLE001 — an unreadable deferral never costs the check
        measured["deferral_error"] = str(exc).splitlines()[0][:200]
        return None
