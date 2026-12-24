"""Configuration loading for the KM system.

Precedence (highest first):
1. process environment (systemd injects /etc/km/env for services);
2. /etc/km/env (parsed here for dev/CLI convenience when not already in the environment);
3. km.toml (version-controlled non-secret defaults: paths, thresholds, connection-pool budget).

Secrets live ONLY in the environment / /etc/km/env, never in km.toml or the repo.

⚠ OI-570: the /etc/km/env fallback means an UNSET (or empty) ``KM_DATABASE_URL`` resolves PRODUCTION ``km`` (the
file's DSN) — unsetting the variable is never a guard. A driver, probe or lane tool that must not touch ``km``
resolves its DSN through :func:`driver_dsn` (process environment only; production refused unless declared) and
asserts the database it reached with :func:`assert_current_database`. ``Config.database_url_source`` names where
``load_config`` found the DSN (``"env"`` | ``"env_file"`` | None).
"""

from __future__ import annotations

import copy
import json
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeGuard

from sqlalchemy import Connection, Engine, text

if TYPE_CHECKING:
    from tokenizers import Tokenizer

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILE = Path("/etc/km/env")
DEFAULT_TOML = REPO_ROOT / "km.toml"

# LiteLLM stable model names — the ONLY handles workers may use (Design §2). The
# embedding + extraction endpoints are phase-/pool-split per docs/model-mapping.md:
# the two embed families resolve to -ingestion/-retrieval via system_phase(); km-extract-1
# is THE extract engine of the ingestion set since R-146-25 (owner, session 146, 2026-12-06: one
# data-parallel engine across both gpu-host GPUs; km.toml [extraction].endpoints / [hosts.map]
# say what is SERVED). km-extract-2 STAYS in this tuple as stable-name VOCABULARY (as it stays
# in km.dispatch.config._INGESTION): it was the second extract engine from R-118-1 (session 118,
# one engine per GPU) to R-146-25, RETIRED once before by OI-434 (session 100, 2026-09-20, when
# this tuple dropped it) and RE-ADDED by R-118-1 (2026-10-02); the dated docs that name its
# engine key (KM_ENGINE_API_KEY_<ALIAS>, tests/lint/test_doc_lint.py) stay valid. The tuple is
# TEN handles (km-ocr-dots is deliberately outside it — eleven gateway names in all).
# Session 138 lane L-B (owner R-138-13, plan PLAN-UI-r1 B8.0 / review B-2): `km-verify` joins as the
# ELEVENTH handle — the TWELFTH gateway name — the admin-only, opt-in OI-785 second-opinion verifier.
MODEL_NAMES = (
    "km-generate",
    "km-extract-1",
    "km-extract-2",
    "km-embed-text-ingestion",
    "km-embed-text-retrieval",
    "km-embed-visual-ingestion",
    "km-embed-visual-retrieval",
    "km-rerank",
    "km-ocr",
    # Added by the owner ruling of 2026-09-16: the certified adjudication weights, served
    # in the RETRIEVAL phase beside km-generate. The adjudication plane resolves to it via
    # `[adjudication].retrieval_endpoint` (km.toml-only) — never to km-generate, which is
    # the 27B generation serve (D-IMPL-288).
    "km-adjudication",
    # R-138-13 (owner, session 138): the OI-785 "Verify this answer" second opinion — an audited, admin-only,
    # opt-in exception that MAY route to an external provider. Called only by km.api.verify when
    # deploy/local/verify.toml exists; never by a pipeline stage. The provider key lives in the owner's
    # LiteLLM route (OWNER ACT: create the route), never in agentkm.
    "km-verify",
    # Session 142 lane d3-plumb (plan lane F-PLUMB; owner R-142-14 / R-142-15): the d3 decision route — the TWELFTH
    # handle of this tuple and the THIRTEENTH stable name. It is the FIRST that is a gateway PATH ROUTE and not a
    # gateway model alias: the gateway refuses this name in a request body, so it is never sent there. It names the
    # route for dispatcher admission, the gateway ledger and the km.toml keys; `LLMClient.decide()` sends the path
    # DECIDE_ROUTE_PATH and, in the body, the engine's own model name from km.toml `[decide].engine_model` (the one
    # STATED EXCEPTION to "stable names are the only model identifiers"; see the end of this module).
    "km-decide",
)

# The system runs in exactly ONE of these mutually-exclusive phases at a time
# (docs/model-mapping.md); the phase resolves the embedding endpoints.
SYSTEM_PHASES = ("ingestion", "retrieval")

# km.source_type enum values (migration 0001). Single home for the tuple — the CLI's
# --source-type Choice validator (km.cli.main.SOURCE_TYPES re-exports this) and the
# manifest loader's source_type validation both consume it, so an intake-layer module
# importing from the CLI would be a layering inversion (OI-66). Keep this list in sync
# with the km.source_type DDL enum.
SOURCE_TYPES = (
    "contract",
    "standard",
    "techdoc",
    "textbook",
    "paper",
    "email",
    "chat",
    "code",
    "spreadsheet",
    "html",
    "other",
)


def loaded_toml_dir() -> Path:
    """Directory of the km.toml that :func:`load_config` would load right now.

    KM_TOML-aware (env override wins, mirroring :func:`load_config`), so relative
    config paths (e.g. ``[intake].manifest_path``) resolve against the directory of
    the loaded toml — NOT the process cwd, which differs between the CLI and the
    workers. Tests that point KM_TOML at a tmp toml therefore resolve relatives
    against that tmp directory.
    """
    return Path(os.environ.get("KM_TOML") or DEFAULT_TOML).resolve().parent


def _is_production_env_file(path: Path) -> bool:
    """A file under /etc/km (the production env files: /etc/km/env, /etc/km/personal-maint.env)."""
    try:
        return Path(path).resolve().is_relative_to(Path("/etc/km"))
    except (OSError, ValueError):
        return True


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse a systemd-style KEY=value env file. Ignores blanks and # comments.

    An unreadable file (e.g. /etc/km/env is 0640 root:km and we are neither) behaves like a
    missing one — callers such as `km status` must degrade, not crash.

    s143 clone-tools review MINOR-1: inside a STORE-P clone child (``KM_CLONE_SPEC`` set by
    scripts/store-p/clone_pair.py) a PRODUCTION env file under /etc/km reads as EMPTY, so a key the
    launcher left dark (KM_DISPATCH_URL, the engine keys, the personal-maint DSN) stays dark in
    every process the child starts too, not only in the one whose parse the launcher blinds.
    """
    out: dict[str, str] = {}
    if os.environ.get("KM_CLONE_SPEC") and _is_production_env_file(path):
        return out
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, sep, val = line.partition("=")
        if not sep:
            continue
        val = val.strip()
        # Strip exactly ONE enclosing quote pair (systemd semantics); never runs of quotes,
        # never a mismatched pair.
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        out[key.strip()] = val
    return out


def _source(key: str, env_file: dict[str, str]) -> str | None:
    """Where :func:`_resolve` finds ``key``: ``"env"`` | ``"env_file"`` | None (OI-570)."""
    if os.environ.get(key):
        return "env"
    if env_file.get(key):
        return "env_file"
    return None


def _resolve(key: str, env_file: dict[str, str], default: str | None = None) -> str | None:
    """Environment wins; then the env file; then default."""
    if key in os.environ and os.environ[key] != "":
        return os.environ[key]
    if key in env_file and env_file[key] != "":
        return env_file[key]
    return default


#: The personal twin rule (item pus2-t3, controller decisions B1a/B5b): deploy/apply-migrations.sh fans the migration
#: chain out only into the migrated database's PERSONAL TWIN, its name plus one of these suffixes (production: km ->
#: km_personal; a lane pair: <db> -> <db>_pers). The Python resolvers of the two personal DSNs apply the same rule to
#: the value whatever its source (the process environment, /etc/km/env, /etc/km/personal-maint.env), so a lane whose
#: corpus DSN names its own database never uses production's personal DSNs from the shared files.
PERSONAL_TWIN_SUFFIXES = ("_personal", "_pers")


def personal_twin_refusal(corpus_dsn: str | None, personal_dsn: str) -> str | None:
    """None when ``personal_dsn`` names the personal twin of the database ``corpus_dsn`` names
    (:data:`PERSONAL_TWIN_SUFFIXES`); otherwise the reason, naming databases only (never a DSN or a password). No corpus
    DSN, or one that names no database, refuses every personal DSN (fail closed)."""
    corpus_db = dsn_database(corpus_dsn) if corpus_dsn else None
    personal_db = dsn_database(personal_dsn)
    if corpus_db is None:
        return "the corpus DSN (KM_DATABASE_URL) names no database, so no personal database is its twin"
    if personal_db is None:
        return "it names no database"
    if personal_db in tuple(corpus_db + s for s in PERSONAL_TWIN_SUFFIXES):
        return None
    twins = " or ".join(corpus_db + s for s in PERSONAL_TWIN_SUFFIXES)
    return f"it names {personal_db!r}, not the personal twin of the corpus database {corpus_db!r} ({twins})"


def resolve_personal_dsn(key: str, env_file: dict[str, str]) -> tuple[str | None, str | None]:
    """``(dsn, ignored)`` for a personal DSN ``key``: resolved like every key (:func:`_resolve`: the process environment,
    then ``env_file``), and used only when it names the twin of the corpus database resolved the same way
    (:func:`personal_twin_refusal`). ``ignored`` says why a resolved value was not used; it is None otherwise."""
    raw = _resolve(key, env_file)
    if not raw:
        return None, None
    why = personal_twin_refusal(_resolve("KM_DATABASE_URL", env_file), raw)
    if why is None:
        return raw, None
    return None, f"{key} ignored: {why}"


@dataclass(frozen=True)
class Config:
    database_url: str | None = field(repr=False)  # OI-1398: the three fields that carry a secret
    llm_base_url: str | None
    llm_api_key: str | None = field(repr=False)
    paths: dict[str, str]
    # OI-102 dispatcher: the base URL of the dispatcher's own HTTP endpoint (worker
    # /acquire /release clients). Resolved exactly like llm_base_url; None means the
    # dispatcher process is not configured (Part A stays dark).
    dispatch_url: str | None = None
    # Connection-pool budget (single-profile collapse, wave-6b phase 2): worker role
    # defaults give a deterministic per-process footprint (no threading); API role
    # threads per /ask request so it gets a larger pool. See km.toml [database] for
    # the full connection budget rationale.
    pool_size: int = 2
    pool_max_overflow: int = 0
    api_pool_size: int = 10
    api_pool_max_overflow: int = 5
    toml: dict = field(default_factory=dict)
    env_file_present: bool = False
    #: OI-570: where database_url came from — "env" (process environment), "env_file" (the /etc/km/env FALLBACK, i.e.
    #: the variable was unset or empty) or None.
    database_url_source: str | None = None
    #: PUS T1.5 (DESIGN §1.7): the ``km_personal`` DSN (role ``km_pus``), resolved exactly like
    #: ``database_url`` from KM_PERSONAL_DATABASE_URL, and kept only when it names the corpus database's personal twin
    #: (:func:`resolve_personal_dsn`). None = no personal plane configured; a personal
    #: plane caller then FAILS (km.common.db never falls back to the corpus DSN).
    personal_database_url: str | None = field(default=None, repr=False)
    #: item pus2-t3 (B1a): set when KM_PERSONAL_DATABASE_URL resolved to a database that is not the corpus database's
    #: personal twin, so ``personal_database_url`` is None; the reason names databases only (`km status` prints it).
    personal_database_url_ignored: str | None = None
    #: DESIGN §1.6 pools: personal worker 2/0 (F9: 1/0 deadlocks), personal API 3+2, and a personal
    #: worker's corpus allowlist engine 1/0. Optional km.toml [database] keys; defaults are the design's.
    personal_pool_size: int = 2
    personal_pool_max_overflow: int = 0
    personal_api_pool_size: int = 3
    personal_api_pool_max_overflow: int = 2
    corpus_allowlist_pool_size: int = 1
    corpus_allowlist_pool_max_overflow: int = 0

    @property
    def canon_dir(self) -> Path:
        return Path(self.paths.get("derived", "/srv/km/derived")) / "canon"


def load_config(env_file: Path = DEFAULT_ENV_FILE, toml_path: Path | None = None) -> Config:
    if toml_path is None:
        # KM_TOML (Wave 3a Task 15): lets test/E2E subprocesses (`km worker`,
        # `km ingest submit`) run against a tmp toml — tmp paths, dedicated DB —
        # without touching /srv/km or the dev config. Explicit argument wins.
        toml_path = Path(os.environ.get("KM_TOML") or DEFAULT_TOML)
    envf = _parse_env_file(env_file)
    toml_data: dict = {}
    if toml_path.exists():
        toml_data = tomllib.loads(toml_path.read_text(encoding="utf-8"))

    paths = dict(toml_data.get("paths", {}))
    paths.setdefault("intake", "/srv/km/intake")
    paths.setdefault("raw", "/srv/km/raw")
    paths.setdefault("derived", "/srv/km/derived")

    db_cfg = toml_data.get("database", {})

    personal_dsn, personal_ignored = resolve_personal_dsn("KM_PERSONAL_DATABASE_URL", envf)
    return Config(
        database_url=_resolve("KM_DATABASE_URL", envf),
        llm_base_url=_resolve("KM_LLM_BASE_URL", envf),
        llm_api_key=_resolve("KM_LLM_API_KEY", envf),
        paths=paths,
        dispatch_url=_resolve("KM_DISPATCH_URL", envf),
        pool_size=db_cfg.get("pool_size", 2),
        pool_max_overflow=db_cfg.get("pool_max_overflow", 0),
        api_pool_size=db_cfg.get("api_pool_size", 10),
        api_pool_max_overflow=db_cfg.get("api_pool_max_overflow", 5),
        toml=toml_data,
        env_file_present=env_file.exists(),
        database_url_source=_source("KM_DATABASE_URL", envf),
        personal_database_url=personal_dsn,
        personal_database_url_ignored=personal_ignored,
        personal_pool_size=db_cfg.get("personal_pool_size", 2),
        personal_pool_max_overflow=db_cfg.get("personal_pool_max_overflow", 0),
        personal_api_pool_size=db_cfg.get("personal_api_pool_size", 3),
        personal_api_pool_max_overflow=db_cfg.get("personal_api_pool_max_overflow", 2),
        corpus_allowlist_pool_size=db_cfg.get("corpus_allowlist_pool_size", 1),
        corpus_allowlist_pool_max_overflow=db_cfg.get("corpus_allowlist_pool_max_overflow", 0),
    )


# ---------------------------------------------------------------------------
# km.toml ↔ config-table mirror (M18) — Wave 3a Task 1.
#
# km.toml is the version-controlled seed. On startup, keys absent from km.config are
# inserted (namespaced `section.key`); for admin_editable keys the CONFIG VALUE WINS at
# runtime and is never overwritten by a re-seed; non-editable keys are read from km.toml
# only (their config rows are visibility, not authority).
# ---------------------------------------------------------------------------


class ConfigError(RuntimeError):
    """A configuration key/artifact is missing or invalid — fail loud, with instructions."""


# Pinned admin-editable allowlist (wave-3a plan, Task 1). Everything else is toml-only.
ADMIN_EDITABLE_KEYS = frozenset(
    {
        "intake.upload_limit_mb",
        "intake.mapping",
        "orchestrator.lane_gate_open",
        # Wave 6b Phase 2 T1 (OI-53 / R11 J1 / D-IMPL-74): the M32 lane-gate mode is a real,
        # audited, admin-editable lever (enum {"steady","bulk"}, guarded in km.api.config).
        # Dev defaults to "bulk" (gate inert); real deployment flips to "steady" via the
        # admin PUT. Once seeded, the config row wins over km.toml forever (M18 precedence).
        # Workers snapshot config at start — a PUT applies on km-workers@* restart.
        "orchestrator.mode",
        "ocr.conf_min",
    }
)
# "retrieval." (Wave 3b Task 1) reconciles the migration-seeded admin_editable=true
# retrieval rows with this allowlist — the [retrieval] tunables are admin-editable.
# "resolution." / "contradiction." (Wave 4 Task 3): resolver decide bands and the
# contradiction engine's tunables are admin-editable (Task 15 tunes thresholds).
# "gates." / "synth." (Wave 6a Task B1): the Design §11 standing-eval thresholds (the
# burn-in bar + f1/accuracy/recall/false-merge floors) and the [synth] diff-gate
# thresholds become admin-editable via the thresholds editor (migration 0008 +
# deploy/seed-config.sql INSERT the mirror rows). "reports." stays toml-only.
ADMIN_EDITABLE_PREFIXES = (
    "gates_ingest.",
    "retrieval.",
    "resolution.",
    "contradiction.",
    "gates.",
    "synth.",
)


# Keys captured by an admin-editable PREFIX that must NOT be editable through the
# thresholds editor: version stamps are NFR-7 code constants (mirrors of a Python
# constant, never read back from config at runtime), not tunable thresholds. Excluding
# them keeps the editor scoped to thresholds and keeps `seed_config_table` from
# re-seeding them as `admin_editable=true` (B1 review, Wave 6a). `reports.generator_version`
# is already toml-only; `synth.generator_version` slipped in via the `synth.` prefix.
#
# OI-113 G0 (session-29 sprint wave 4 — the design's "land this alone, immediately" guard,
# docs/plans/session-29/sprint-wave-2/oi113-replacement-producer-design.md §5 G0 / §6 S0′):
# the semantic-contradiction producer's flags are NOT admin-editable and are NOT seeded.
#
# The exposure this closes was live and one API call wide. `"contradiction."` is an
# ADMIN_EDITABLE_PREFIX (the comment above was written when the [contradiction] section held
# only thresholds); `seed_config_table` seeds every flattened km.toml key it finds missing, as
# admin-editable; the worker hands handlers the *effective overlaid* view (cli/main.py, M18);
# and `validate_config_value` only type-checks the bool — there is no key-level denylist. So
# `PUT /admin/config/contradiction.semantic_advisory_enabled {value:true}` + a worker restart
# would have re-enabled a producer measured at precision 0.000 (183 minted tensions, 0 genuine)
# — on a corpus that has grown from 11 to 502 documents since the census. The key happened to
# be un-seeded, which is luck, not a guard.
#
# Two classes here:
#   * the RETIRED cosine producer's keys — their code path is excised (G1) and migration 0027
#     de-seeds `semantic_advisory_cosine` from km.config (G3). Excluding them means
#     `seed_config_table` can never put the rows back and the admin PUT 404s.
#   * the REPLACEMENT producer's flags — km.toml-ONLY by rule, read off the raw config.toml by
#     `km.claims.semantic_producer` (the `resolve._polarity_fold_enabled` insulation pattern).
#     `semantic_gate_override` in particular must never be seeded: once a row exists,
#     `effective_config` overlays it and editing km.toml does nothing, forever.
ADMIN_EDITABLE_EXCLUDE = frozenset(
    {
        "synth.generator_version",
        # OI-1246 (session 147, lane s147-oi1246): whether the entity-page overview is composed without the page's
        # advisory facts, and without source text that also states one (OI-1318; the reader is
        # km.synth.project.overview_excludes_advisory). It decides whether facts the store marks
        # advisory (INV.05) can be stated as plain cited prose, so an admin PUT must never seed a row that
        # effective_config then overlays forever (the ON CONFLICT trap): km.toml + the full restart, both directions.
        "synth.overview_excludes_advisory",
        "contradiction.semantic_advisory_enabled",
        "contradiction.semantic_advisory_cosine",
        "contradiction.semantic_producer_enabled",
        "contradiction.semantic_gate_override",
        # R-133-10 (session 133, lane TOFF): the tension PRODUCER switch and the user-VISIBILITY
        # switch (km.common.tension_levers). Under the admin-editable `contradiction.` prefix, so
        # without this an admin PUT would seed a row `effective_config` overlays forever (the ON
        # CONFLICT trap) and one PUT + restart could re-light a producer measured at 0 genuine of
        # 300 (the OI-380 L0 reading). km.toml + the full restart is the only path, both directions.
        "contradiction.producer_enabled",
        "contradiction.user_visible",
        # Session 147 K3 lane L1a (PLAN-W11DEL r1 LEVERS, D-2133): the two removal-routine keys of [intake]. `intake.`
        # is not an admin-editable prefix (only intake.upload_limit_mb and intake.mapping are editable keys): belt
        # and braces, so the watcher's source mode and the version hold stay km.toml-only.
        "intake.source_mode",
        "intake.version_hold",
        # OI-151 (session-29 wave-4 review MUST-FIX): the two resolver flip levers sit
        # under the admin-editable `resolution.` prefix — without this exclusion, first
        # seeding transfers governance from km.toml to admin PUT (the ON CONFLICT trap),
        # and one PUT + restart flips resolver ordering, breaking replay parity.
        "resolution.candidate_order_salted_tiebreak",
        "resolution.llm_accept_guard",
        # OI-604 (session 127, plan numbered row 1): the member-of-parent veto. Same reasoning
        # as llm_accept_guard — a review-item producer under the admin-editable `resolution.`
        # prefix must never be switched by an admin PUT (the ON CONFLICT trap); km.toml + a
        # worker restart is the only path, both directions.
        "resolution.member_of_parent_veto",
        # OI-457 (session 142, lane h-ruled, fold F3 of REVIEW-r1): the one-character-bind guard's
        # class list (km.claims.one_char_guard). A review-item producer under the admin-editable
        # `resolution.` prefix, like member_of_parent_veto above: without this line the first
        # seed after the key reaches km.toml would mint an admin-editable row that overrides
        # km.toml forever (the ON CONFLICT trap). km.toml + a worker restart is the only path.
        "resolution.one_char_guard_classes",
        # OI-675 (session 131 lane F1S (b) precondition P1; session 142 lane psp-nv1): the three
        # 2a translit auto-bind levers (km.claims.translit_bind). km.toml's comment above them
        # says this list guards them; it did not. Without these lines a seeded row would let one
        # admin PUT + restart move `translit_bind_dry_run` — audit-only would-bind vs a real
        # cross-script bind, a merge-direction change (invariant 4) — with no km.toml commit
        # (the ON CONFLICT trap). km.toml + a worker restart is the only path, both directions.
        "resolution.translit_bind_enabled",
        "resolution.translit_bind_dry_run",
        "resolution.translit_bind_bgn_tier",
        # OI-131 (session 34): the dark `hint='new'` duplicate-detect lever and its MEASURED
        # band (eval/reports/session-34/oi131-false-merge-bands.md). Same reasoning as the two
        # above — they sit under the admin-editable `resolution.` prefix, and an admin PUT must
        # never be able to turn a review-item producer on, or move a threshold whose value is
        # backed by a measurement, without going through km.toml + a worker restart.
        # W8-3 lane Z (Q14, GRANTED): E9 B4 W4.1 pre-registers the Han trigram floor at 0.6
        # and moves it only on B6 Han-name-pack evidence. Without this line the `resolution.`
        # prefix would make it admin-editable and one PUT could move a pre-registered floor.
        "resolution.han_trgm_floor",
        # Session 101 round-1 review F2 (MAJOR, one-file exception GRANTED): the OI-71
        # invariant-4 cross-script cap is lifted by `resolution.cross_script_auto_accept`, and
        # that cap is the ENTIRE non-model refusal behind B5's recall-only pinyin alias
        # (D-IMPL-191's companion rule: a zero-tolerance rule must name a non-model mechanism).
        # "There is no km.config row" was never the guard — under the `resolution.` prefix one
        # admin PUT SEEDS the row, `effective_config` overlays it from then on (the ON CONFLICT
        # trap) and EVERY `CROSS_SCRIPT_VIAS` hit — translit, ann_cross_script and pinyin —
        # auto-accepts at its raw score, which is 1.0 on an exact pinyin homophone (史/使/始).
        # km.toml + a worker restart is the only sanctioned path, in both directions.
        "resolution.cross_script_auto_accept",
        # OI-71 arm 4 (owner R-132-2, session 132; Fable relay review r1 MAJOR-2): the
        # cross-lingual ANN blocking arm's kill switch, flipped ON with relabel-on-tie
        # (R-131-26). It is a review-item PRODUCER (its `ann_cross_script` hits are a
        # corroborated filing via), so the same reasoning as every sibling above: one admin PUT
        # must never seed a row that `effective_config` then overlays forever (the ON CONFLICT
        # trap), which would also make the flip's km.toml reversal silently do nothing.
        # km.toml + the full worker restart is the only path, both directions.
        "resolution.cross_script_ann_arm",
        "resolution.attribute_new_hint_detect",
        "resolution.attribute_new_hint_band",
        # Session-39 Package 1 (redesign contract §2): the born-canonical mint policy. This
        # is the strongest reason yet for the exclusion — an admin PUT would otherwise let a
        # non-owner decide, with no restart and no commit, that extractor output enters
        # canonical vocabulary WITHOUT human review (invariant 3's governance boundary).
        # km.toml + a worker restart is the only sanctioned path, in both directions.
        "resolution.attribute_born_canonical",
        # Package 3 (session 39): the entity_merge file-on-evidence flag and its three
        # thresholds. Same reasoning as every lever above — one admin PUT plus a worker restart
        # must never be able to stop a review-item producer from filing, nor move a floor whose
        # value is backed by a measurement (0.78 from the live cross-script twin cosine
        # distribution; 10 from the OI-110 impact weight). km.toml + the DEP.07 restart is the
        # only sanctioned path, and `km.claims.filing` mirrors the defaults in-module so a stale
        # km.toml cannot crash a stage.
        "resolution.entity_merge_file_on_evidence",
        "resolution.entity_merge_filing_floor",
        "resolution.entity_merge_filing_impact_floor",
        "resolution.entity_merge_filing_corroborated_vias",
        # OI-217 lever B (session 35): a PUT-zeroed translation timeout constantly fail-opens
        # (= silent disable). km.toml + restart is the only sanctioned path.
        "retrieval.rerank_translate_read_timeout_s",
        # RETIRED keys (session 111 lane rr, RR PLAN row 2 / R-110-14): the rerank cutoff and
        # the lever-B query mode moved into the per-ENGINE-REPORTED-root table
        # [retrieval.rerank_by_model."<root>"] (km.toml-only by the prefix below). No code reads
        # either key any more; they stay EXCLUDED so a stale km.config row or an admin PUT can
        # never re-seed a model-blind override, and km-api's boot check
        # (km.common.rerank_profiles.validate_rerank_config) refuses either one in km.toml.
        # `retrieval.tau` thereby LEAVES the wave-plan pinned admin-editable allowlist
        # (tests/unit/test_config_mirror.py — a recorded pin move).
        "retrieval.tau",
        "retrieval.rerank_translate_query",
        # OI-147 (session 54): the interval value-shape compare lever. It sits under the
        # admin-editable `contradiction.` prefix, but unlike its OI-20/OI-140/OI-142
        # neighbours it feeds `norm_key` — it changes claim IDENTITY, not just a verdict.
        # That is exactly the OI-204 reason `resolution.polarity_fold_enabled` is km.toml-only:
        # one admin PUT plus a worker restart must never be able to re-key clusters, in either
        # direction. km.toml + the DEP.07 restart is the only sanctioned path.
        "contradiction.interval_compare_enabled",
        # OI-123/OI-169 (session 75, D-IMPL-258 decision 3b): the compare-time polarity fold is
        # FLIPPED ON, and `resolution.` is an admin-editable PREFIX — so without this line
        # `seed_config_table` would seed the key as admin-editable the first time it runs
        # against a km.toml that carries it. Every fold reader resolves the flag off the RAW
        # toml through `resolve._polarity_fold_enabled` (OI-204's rule), so a seeded row would
        # be silently ignored: an admin could PUT it false, see a 200, and the fold would still
        # be folding. It re-keys clusters and sighting votes in both directions; km.toml + the
        # DEP.07 restart is the only sanctioned path.
        "resolution.polarity_fold_enabled",
        # OI-332 (session 81, review r1 MINOR-1): the two contradict CAPS. They sit under the
        # admin-editable `contradiction.` prefix beside `max_group_claims`, and the tempting
        # reading — "a cap is a resource knob, not a governance lever" — is wrong in the
        # direction that matters. `PUT max_group_pairs = 1` plus a worker restart makes every
        # (entity, attribute) group mint at MOST ONE tension and silently withhold the rest,
        # `hard` cross-document ones included, behind a throttled warn-tier ledger row.
        # `PUT max_group_rationales = 0` is benign by comparison (0 disables the cap), but a
        # cap that can starve the admin inbox of conflicts belongs on the same side of the line
        # as `resolution.entity_merge_filing_*`: "one admin PUT plus a worker restart must never
        # be able to stop a review-item producer from filing." Both are km.toml + the full
        # worker restart.
        #
        # `contradiction.same_document_scope_mismatch_suppression` is deliberately NOT here and
        # stays admin-editable, like OI-109's `same_span_artifact_suppression` kill switch: it
        # is a default-ON SUPPRESSION, so the only thing a PUT can do is make the engine
        # NOISIER — restore a class of admin-inbox rows — which is loud, self-announcing in the
        # audit-ref counters, and reversible by another PUT. Nothing about it can hide a
        # conflict.
        "contradiction.max_group_pairs",
        "contradiction.max_group_rationales",
        # C-2 / W-2 / U-5 (DESIGN-CONTRADICT-RETURN r1.2, lanes s147-contra and s147-p1b): the conflict plane's comparison
        # budget and K (caps of one job, out of the plane's identity) and the delta-only mode key (in it), km.toml-only
        # like the two caps above.
        "contradiction.max_neighbour_comparisons",
        "contradiction.max_ask_pairs",
        "contradiction.compare_delta_only",
        # C3(b) (W8-4 step 4.3, D-IMPL-297 / R45): the rationale fan-out WIDTH is a measurement
        # lever flipped per arm with a worker restart — km.toml-only like the two caps above.
        "contradiction.rationale_width",
        # W8-2 step 4 fix F1 (session 85, Fable MINOR-1): the composer's page-only regen lever.
        # `composer.` is not an admin-editable PREFIX today, so this line is belt AND braces —
        # it states the governance rather than resting on the prefix tuple staying as it is. It
        # is a BEHAVIOURAL lever that enters an unrepeatable paired measurement (surge run 2 vs
        # run 1): one admin PUT must never be able to move the composer between the two sides of
        # a pair, in either direction. km.toml + a `km-api` restart is the only sanctioned path.
        "composer.page_only_regen",
        # W8-2 step 4 lane A4 (session 85): the composer's reasoning-mode levers. Same
        # governance and the same reason — `[composer].reasoning` decides WHICH serving mode
        # produced a run, so an admin PUT moving it mid-measurement would silently mislabel the
        # paired reading (run 3 vs run 2 differ by this lever and nothing else). The budget goes
        # with it: it is read only where the lever is read, and it is also the cap on the
        # D-IMPL-13 retry, so a PUT could push a request past the served window.
        "composer.reasoning",
        "composer.reasoning_max_tokens",
        # Session 90 lane P (OI-420, plan Rev 2 fold F1): the citation-check PRECISION profile.
        # Strongest of the three `composer.` rows: it selects the INSTRUMENT the deterministic
        # citation guard runs — the mechanism invariant 1 rests on for every `/ask` answer — so
        # an admin PUT must never be able to widen it, nor to move it between the two sides of an
        # unrepeatable paired measurement. km.toml + a `km-api` restart is the only path, and the
        # value is resolved at boot (`app._composer_lever_boot_check`).
        "composer.citation_check_profile",
        # Session 145 lane s145-oi779 (OI-779 source fix, owner ruling R-145-29): the citation-hold
        # ADDENDUM lever (`km.retrieval.composer.citation_hold_id`). It changes the system prompt of
        # every answer-composing role; switching it on is a measured act, so an admin PUT must never
        # move it. km.toml + a `km-api` restart is the only path; resolved at boot.
        "composer.citation_hold",
        # OI-603 lane L2 (PLAN-r5 Q14, session 131): the claim-validation redesign's levers.
        # `extraction.` is not an admin-editable PREFIX today, so these lines are belt AND braces
        # (the composer precedent above): they state the governance rather than resting on the
        # prefix tuple. `support_validator` decides which validator mints every stored claim (and
        # its claim_id), `support_judge` whether a model judge may upgrade a verdict, and the
        # capture kept rate what the card's G3 evidence holds — an admin PUT must never move any of
        # them; km.toml + the full worker restart is the only path, read strictly at stage start.
        "extraction.support_validator",
        "extraction.support_judge",
        # R-131-18 (session 131): the owner override that lets support_judge pass the CARD_PASSED
        # refusal (a code-closed allow-list of ruling ids) — an admin PUT must never grant it.
        "extraction.support_judge_owner_override",
        "extraction.claim_capture_kept_rate",
        # W1-7 / OI-1132 (owner R-147-149): the Farsi glued-number SAFE FORM lever (km.claims.extract
        # fa_script_boundary_lever) — what may be stored PARTIAL from a refused Farsi claim; km.toml + the full
        # worker restart only.
        "extraction.fa_script_boundary",
        # OI-1255 (owner R-147-325): whether a denying fact refused for having no word like "not" is kept as unconfirmed
        # (km.claims.extract.unworded_denials_lever); km.toml + the full worker restart only.
        "extraction.unworded_denials",
        # OI-1392: whether a passage's curly quotes are shown to the extraction model as bracket stand-ins
        # (km.claims.unit_extract.QUOTE_LEVER); it changes every such request: km.toml + the full worker restart only.
        "extraction.quote_stand_ins",
        # OI-1394: whether a passage's relations are checked against it, and whether only confirmed ones go on to
        # km.relations (km.claims.relation_check.LEVER); km.toml + the full worker restart only.
        "extraction.relation_check",
    }
)

#: Whole SUBTREES that are never admin-editable, however many keys they grow.
#:
#: `prompts.` (W8-2 session 90 lane R): the per-endpoint, model-specific prompt registry
#: (`km.common.prompts`). Its leaf set is open-ended by design — one row per approved model per
#: role — so an exact-key exclusion would have to be extended every time a model is approved,
#: and the one that was forgotten would be the editable one. Governance: the composer's system
#: prompt IS the answer contract the deterministic post-checks enforce (the [n] citation
#: dialect, the rule-6 tension callout), so an admin PUT must never be able to swap it with no
#: commit, no review and no restart. km.toml + a `km-api`/worker restart is the only path.
#: `prompts.*` rows in `km.config` are VISIBILITY only, exactly like `languages.*`.
#:
#: `retrieval.rerank_by_model.` and `retrieval.redesign.` (session 111 step 0): the reranker's
#: per-ENGINE-REPORTED-root table (tau, query mode — keyed by weights, so a PUT row would apply
#: one model's value to every model) and every lever of the session-110 retrieval redesign.
#: `retrieval.` is an admin-editable PREFIX, so without these a new key is seeded at the next
#: restart and a PUT then overrides km.toml forever. Measurement instruments read km.toml only
#: (R-110-8), so a km.toml-only lever keeps /ask and every instrument on ONE path.
#:
#: `gates_ingest.region.` and `gates_ingest.pptx_structural.` (session 125 plan pcov, R-120-3 as ruled
#: by R-122-10 / R-125-1): the two PARSE_COVERAGE-redesign levers. `gates_ingest.` is an admin-editable
#: PREFIX (the coverage thresholds stay editable), so without these a new key would be seeded and a PUT
#: could flip a ruled lever with no commit, no review and no restart. The flip is the owner's act.
ADMIN_EDITABLE_EXCLUDE_PREFIXES = (
    "prompts.",
    "retrieval.rerank_by_model.",
    "retrieval.redesign.",
    "gates_ingest.region.",
    "gates_ingest.pptx_structural.",
    # W1-6 / OI-1131 (DESIGN-W16 r1 2.9; owner R-147-27): rule pj1's lever (`km.ingest.pdf_paragraphs.join_lever`).
    # Not admin-editable today; belt and braces, so no km.config row can ever shadow it: the lever decides which rule
    # made every PDF's canon. km.toml + a restart of the parse workers is the only path.
    "pdf_paragraphs.",
    # OI-1230 (owner R-147-125): the PDF digit-map repair's lever (`km.ingest.pdf_digit_map.digit_map_lever`); the same
    # belt and braces: it decides which characters every later PDF's canon holds.
    "pdf_text.",
    # Session 141 (R-141-1 / R-141-2; docs/plans/session-141/conv-ask/DESIGN.md §7.3): the conversational-Ask lever
    # and its limits (`km.conversation.config`). `conversation.` is not an admin-editable prefix today, so this is
    # belt AND braces, exactly like the `composer.` reasoning keys: the lever decides whether /ask runs the
    # single-shot path or the conversation pipeline, and the limits shape every follow-up's context — an admin PUT
    # must never move either with no commit, no review and no restart. km.toml + a restart is the only path.
    "conversation.",
    # D-378 (session 142): the unit-indexed extraction candidate's lever table (`km.claims.unit_extract`). `extraction.`
    # is not an admin-editable prefix today, so this is belt AND braces: the table decides which prompt, schema, pass
    # count and relation step mint every stored claim — km.toml + the full worker restart is the only path.
    "extraction.unit_indexed.",
    # Session 147 K3 lane L1a (CF-1; DESIGN-KG r1.5 A-5 / 5.4; PLAN-W11DEL r1 LEVERS): the new knowledge graph's levers
    # and the removal routine's. Neither prefix is admin-editable today, so this is belt AND braces, as for
    # `conversation.`: every one decides what the graph merges, hides, shows or retires, or whether a document is
    # removed; an admin PUT must never move one with no commit, no review and no restart (DEP.11's ON CONFLICT trap).
    # km.toml + the full restart is the only path; tests/unit/graph/contract/test_levers.py pins it.
    "graph.",
    "removal.",
)


def is_admin_editable(key: str) -> bool:
    if key in ADMIN_EDITABLE_EXCLUDE or key.startswith(ADMIN_EDITABLE_EXCLUDE_PREFIXES):
        return False
    return key in ADMIN_EDITABLE_KEYS or key.startswith(ADMIN_EDITABLE_PREFIXES)


def value_type_of(value: object) -> str:
    """`km.config.value_type` housekeeping tag: json|int|float|bool|string."""
    if isinstance(value, bool):  # bool BEFORE int — bool subclasses int
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "string"
    return "json"


def flatten_toml(toml: dict) -> dict[str, Any]:
    """Flatten nested sections to dotted `section.key` leaves.

    Dicts recurse; anything else — scalars, scalar lists, and arrays-of-tables like
    `[[intake.mapping]]` — is a single leaf (stored as one jsonb value).
    """
    flat: dict[str, Any] = {}

    def walk(prefix: str, node: dict) -> None:
        for k, v in node.items():
            key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                walk(key, v)
            else:
                flat[key] = v

    walk("", toml)
    return flat


def seed_config_table(engine: Engine | Connection, toml: dict) -> int:
    """Insert km.toml keys absent from `km.config`; never overwrite existing rows (M18).

    Returns the number of rows inserted. Accepts an Engine (own transaction) or an open
    Connection (caller's transaction — used by tests and startup paths alike).
    """
    stmt = text(
        "INSERT INTO km.config (key, value, value_type, description, admin_editable) "
        "VALUES (:key, CAST(:value AS jsonb), :vt, '', :ae) "
        "ON CONFLICT (key) DO NOTHING"
    )

    def _seed(conn: Connection) -> int:
        inserted = 0
        for key, value in flatten_toml(toml).items():
            res = conn.execute(
                stmt,
                {
                    "key": key,
                    "value": json.dumps(value),
                    "vt": value_type_of(value),
                    "ae": is_admin_editable(key),
                },
            )
            inserted += res.rowcount
        return inserted

    if isinstance(engine, Engine):
        with engine.begin() as conn:
            return _seed(conn)
    return _seed(engine)


def merge_effective(toml: dict, admin_rows: dict[str, Any]) -> dict:
    """Pure half of effective_config: overlay admin-editable config rows onto a toml copy.

    Dotted keys create nested paths; keys with no toml counterpart (migration-seeded,
    e.g. `authority_tier_by_source_type`) surface at their dotted location.
    """
    out = copy.deepcopy(toml)
    for key, value in admin_rows.items():
        parts = key.split(".")
        node = out
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value
    return out


def effective_config(conn: Connection, toml: dict) -> dict:
    """Deep-merged runtime view: admin_editable keys from `km.config`, the rest from km.toml."""
    rows = conn.execute(text("SELECT key, value FROM km.config WHERE admin_editable")).all()
    return merge_effective(toml, {r.key: r.value for r in rows})


_MISSING = object()


def cfg_value(cfg: dict, dotted_key: str, default: Any = _MISSING) -> Any:
    """Typed getter over a (merged) config dict using dotted keys; fail-loud without default."""
    node: Any = cfg
    for part in dotted_key.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            if default is _MISSING:
                raise ConfigError(f"missing config key: {dotted_key}")
            return default
    return node


# ---------------------------------------------------------------------------
# System phase → embedding endpoint resolution (docs/model-mapping.md).
#
# The system runs in ONE of two mutually-exclusive phases — "ingestion" or "retrieval".
# The two embedding families (text + visual) are the SAME weights served on different
# GPUs per phase (gpu-host-gpu-a/-b since 2026-08-16; separate Sparks before), so vectors
# stay comparable; the single system phase drives which
# endpoint every embed call resolves to. There is NO per-call phase argument.
# ---------------------------------------------------------------------------


def system_phase(config: Config | dict) -> str:
    """Resolve the system's single operating phase (docs/model-mapping.md).

    Precedence: env ``KM_SYSTEM_PHASE`` (if set & nonempty) > toml ``[system].phase`` >
    ``"ingestion"``. Accepts a Config OR a plain toml dict (mirroring get_tokenizer /
    cfg_value flexibility). Fail-loud (ConfigError) on a value outside SYSTEM_PHASES.
    """
    toml = config.toml if isinstance(config, Config) else config
    env = os.environ.get("KM_SYSTEM_PHASE")
    phase = env if env else cfg_value(toml, "system.phase", default="ingestion")
    if phase not in SYSTEM_PHASES:
        raise ConfigError(
            f"invalid system phase {phase!r}; expected one of {SYSTEM_PHASES} "
            "(env KM_SYSTEM_PHASE or km.toml [system].phase)."
        )
    return phase


def embed_text_model(config: Config | dict) -> str:
    """Phase-resolved text-embedding endpoint (``km-embed-text-{ingestion|retrieval}``).

    docs/model-mapping.md: same weights per phase on different GPUs (gpu-host-gpu-a/-b
    since 2026-08-16; separate Sparks before). Accepts a Config OR a plain toml dict.
    """
    return f"km-embed-text-{system_phase(config)}"


def embed_visual_model(config: Config | dict) -> str:
    """Phase-resolved visual-embedding endpoint (``km-embed-visual-{ingestion|retrieval}``).

    Used for IMAGE embeds and for visual-model TEXT-query embeds (retrieval side).
    Accepts a Config OR a plain toml dict.
    """
    return f"km-embed-visual-{system_phase(config)}"


def generate_model(config: Config | dict) -> str:
    """Phase-resolved generation endpoint.

    ``km-generate`` is served ONLY in the retrieval phase (docs/model-mapping.md / R12).
    But the claim plane runs during INGESTION and generates text — the resolve
    disambiguator (``claims/resolve.py``), the contradict rationale (``claims/contradict.py``)
    and entity/topic page synthesis (``synth/*``). During ingestion those calls must
    resolve to a generation-capable endpoint that IS served — the co-located extraction
    endpoint (``[extraction].endpoint``, default ``km-extract-1``) — whatever weights the owner
    serves there (read at the point of use, R-146-14): since R-146-25 (session 146, 2026-12-06)
    ONE data-parallel engine across both gpu-host GPUs (unit gpu-host-gpu-ab); at R-146-27 (the owner's
    re-serve, 2026-12-06) it serves Qwen/Qwen4-35B-A3B-FP8 (a dated record). History: gpu-host GPU0
    (unit gpu-host-gpu-a) from R-118-1 (session 118, two extract engines, km-extract-2 on GPU1) to
    R-146-25; ONE tensor-parallel engine across both GPUs (unit gpu-host-gpu-ab) under OI-434
    (2026-09-20 .. 2026-10-02); gpu-host-gpu-a alone from the 2026-08-16 relocation until then
    (gpu-node-3:8001 before that); the Qwen3.6-35B weights throughout that history.
    Retrieval → ``km-generate``. Accepts a Config OR a plain toml dict (mirroring
    ``embed_text_model``).
    """
    if system_phase(config) == "retrieval":
        return "km-generate"
    toml = config.toml if isinstance(config, Config) else config
    return cfg_value(toml, "extraction.endpoint", default="km-extract-1")


# ---------------------------------------------------------------------------
# BGE-M3 tokenizer (chunk token counting) — fetched at setup like lid.176.bin.
# ---------------------------------------------------------------------------


def get_tokenizer(config: Config | dict) -> Tokenizer:
    """Load the BGE-M3 tokenizer from `chunk.tokenizer_path` (fail-loud when absent)."""
    toml = config.toml if isinstance(config, Config) else config
    rel = cfg_value(
        toml,
        "chunk.tokenizer_path",
        default=None,
    )
    if not rel:
        raise ConfigError(
            "chunk.tokenizer_path is not set in km.toml — expected "
            "'models/bge-m3-tokenizer.json' (fetched by deploy/fetch-models.sh)."
        )
    path = Path(rel)
    if not path.is_absolute():
        path = REPO_ROOT / path
    if not path.exists():
        raise ConfigError(
            f"BGE-M3 tokenizer not found at {path}. models/ is gitignored and fetched at "
            "setup time — run deploy/fetch-models.sh to download it."
        )
    from tokenizers import Tokenizer  # lazy: keep config importable without the wheel

    return Tokenizer.from_file(str(path))


def count_tokens(text_: str, tokenizer: Tokenizer) -> int:
    """BGE-M3 token count including special tokens (matches the server-side limit check)."""
    return len(tokenizer.encode(text_).ids)


# ---------------------------------------------------------------------------
# OI-570 (W9-G C13): the driver-side DSN seam. load_config's env-file fallback is right for services and the operator
# CLI, and wrong for a driver meant for a clone: run with the variable unset it silently reaches production km.
# ---------------------------------------------------------------------------
#: the production working database (CLAUDE.md "Databases — four")
PRODUCTION_DB = "km"


class DsnRefused(ConfigError):
    """OI-570: a driver DSN that is unset, unparseable or production ``km`` without a declaration — or a connection
    that reached a database other than the one the driver declared."""


def dsn_database(dsn: str) -> str | None:
    """The database a DSN connects to (None when it does not parse or names none). No connection is made.

    A ``dbname`` query parameter wins over the path, as libpq and both drivers read it (SQLAlchemy's psycopg dialect
    passes ``postgresql+psycopg://u@h/a?dbname=b`` as ``dbname='b'``; psycopg's conninfo too; item pus2-t3 fold r3,
    review NIT-7). A repeated or empty ``dbname`` names no database (fail closed).

    OI-953: the answer is cross-checked against libpq's own parse of the same DSN (``PQconninfoParse`` through
    psycopg's ``conninfo_to_dict``; no connection, no environment defaults), and any disagreement names no database.
    SQLAlchemy keeps a percent-encoded path verbatim (``/%6Bm`` reads ``'%6Bm'``) where libpq decodes it to ``km``, so
    without the cross-check a crafted DSN passes every name guard and a caller that hands it to ``psycopg.connect``
    reaches production. A DSN libpq cannot parse (an unknown query parameter, say) names none as well: neither driver
    could connect with it."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError

    try:
        url = make_url(dsn)
    except (ArgumentError, ValueError):
        return None
    # an empty dbname is dropped by make_url (SQLAlchemy then connects to the path's database) but kept by libpq
    # (its default database): the two disagree, so it names none. Read after the user info, which holds no '@'.
    if re.search(r"[?&]dbname=(&|#|$)", dsn.split("@", 1)[-1]):
        return None
    if "dbname" in url.query:
        q = url.query["dbname"]
        db = q if isinstance(q, str) and q else None
    else:
        db = url.database or None
    if db is None:
        return None
    return db if _libpq_dbname(dsn) == db else None


def _libpq_dbname(dsn: str) -> str | None:
    """The database libpq reads from ``dsn`` (None when it names none or does not parse). The SQLAlchemy driver
    suffix (``postgresql+psycopg://``) is dropped first: libpq knows only the bare schemes. Nothing from the parser's
    error is kept: it can echo parts of the DSN."""
    from psycopg import Error as PsycopgError
    from psycopg.conninfo import conninfo_to_dict

    bare = re.sub(r"^(postgres(?:ql)?)\+[^:/]*://", r"\1://", dsn)
    try:
        params = conninfo_to_dict(bare)
    except (PsycopgError, ValueError):
        return None
    got = params.get("dbname")
    return got if isinstance(got, str) and got else None


def driver_dsn(*, allow_production: bool = False, var: str = "KM_DATABASE_URL") -> str:
    """The DSN a driver / probe / lane tool may use (OI-570).

    Read from the PROCESS ENVIRONMENT ONLY — never the /etc/km/env fallback ``load_config`` applies — so an unset or
    empty variable REFUSES instead of resolving production. A DSN naming production ``km`` refuses unless the caller
    declares ``allow_production=True`` (an operator tool that is meant to read km). Raises :class:`DsnRefused`.
    """
    dsn = os.environ.get(var) or ""
    if not dsn:
        raise DsnRefused(
            f"{var} is unset or empty — a driver never falls back to /etc/km/env (that file's DSN is production "
            f"{PRODUCTION_DB!r}); export the clone/lane DSN explicitly (OI-570)"
        )
    db = dsn_database(dsn)
    if db is None:
        raise DsnRefused(f"{var} does not parse to a database name (OI-570)")
    if db == PRODUCTION_DB and not allow_production:
        raise DsnRefused(
            f"{var} names the production database {PRODUCTION_DB!r}; this driver did not declare "
            "allow_production (OI-570)"
        )
    return dsn


class PlaneUrlsRefused(ConfigError):
    """OI-959: a driver's model-plane URL (gateway or dispatcher) is not set in the process environment."""


#: OI-959: the two model-plane variables a driver binds to, by role.
PLANE_URL_VARS = {"gateway": "KM_LLM_BASE_URL", "dispatcher": "KM_DISPATCH_URL"}


@dataclass(frozen=True)
class PlaneUrls:
    """The model-plane URLs a driver may use, read from the PROCESS ENVIRONMENT only (OI-959).

    ``None`` means the variable is not set in the process environment (a role the caller did not require). ``source``
    is always ``"process-env"``: the /etc/km/env fallback is never a source here."""

    gateway: str | None
    dispatcher: str | None
    source: str = "process-env"

    def describe(self) -> str:
        """One line naming the plane and where it came from (URLs only; never a key or a DSN)."""
        return f"gateway={self.gateway or '-'} dispatcher={self.dispatcher or 'dark'} source={self.source}"

    def apply(self, config: Config) -> Config:
        """``config`` with its two plane URLs replaced by these, so a client built from it binds to the exported plane
        and never to a value ``load_config`` took from /etc/km/env (an unexported dispatcher becomes dark)."""
        return replace(config, llm_base_url=self.gateway, dispatch_url=self.dispatcher)


def driver_plane_urls(*, gateway: bool = True, dispatcher: bool = True) -> PlaneUrls:
    """The gateway / dispatcher URLs a driver, probe or lane tool may use (OI-959; modelled on :func:`driver_dsn`).

    Read from the PROCESS ENVIRONMENT ONLY. ``load_config`` falls back to /etc/km/env, so on a host that has that file a
    guard written as ``if not cfg.dispatch_url`` can never fire, and a tool meant to run plane-free silently binds to
    production's model plane (D-229: one unintended live call). Each role passed as required (``gateway`` /
    ``dispatcher``, both by default) REFUSES with :class:`PlaneUrlsRefused` when its variable is unset or empty; a role
    not required is read the same way and is ``None`` when unset. Export the plane explicitly (``set -a; . /etc/km/env;
    set +a`` exports production's). No network.
    """
    found = {role: os.environ.get(var) or None for role, var in PLANE_URL_VARS.items()}
    required = {"gateway": gateway, "dispatcher": dispatcher}
    missing = [PLANE_URL_VARS[r] for r in PLANE_URL_VARS if required[r] and not found[r]]
    if missing:
        raise PlaneUrlsRefused(
            f"{' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not set in this process's environment — "
            "a driver never takes its model plane from the /etc/km/env fallback; export the plane it is meant to use "
            "(OI-959)"
        )
    return PlaneUrls(gateway=found["gateway"], dispatcher=found["dispatcher"])


def assert_current_database(conn: Any, expected: str) -> None:
    """Refuse unless ``current_database()`` on ``conn`` is ``expected`` (CLAUDE.md: a driver asserts the database it
    REACHED, never the variable it set). Raises :class:`DsnRefused`."""
    got = conn.execute(text("SELECT current_database()")).scalar_one()
    if got != expected:
        raise DsnRefused(f"connected to {got!r}, expected {expected!r} (OI-570)")


# ---------------------------------------------------------------------------
# The d3 decision route (session 142, lane d3-plumb; plan lane F-PLUMB; owner rulings R-142-14, R-142-15, R-142-17).
#
# d3 is a small model that answers a fixed question about a text with a probability. It is reached through ONE gateway
# path route. In Wave 9 it only RECORDS beside existing decisions in offline readings: nothing in a live path calls it,
# and turning a d3 lever on in a live path is the owner's act (R-142-13).
#
# THE STATED EXCEPTION. Every other stable name is a gateway MODEL alias, so AgentKM never names an engine's own model.
# The d3 route is a path pass-through: the gateway forwards the body untouched and the engine accepts only its own
# model name there. That name therefore lives in AgentKM CONFIGURATION (km.toml `[decide].engine_model`) — in
# configuration only: no engine model name is written in this package (pinned by tests/unit/common/test_decide_config).
# It ends if the owner adds a gateway alias for the engine.
#
# Everything under `[decide]` is km.toml-ONLY: `decide.` is not an admin-editable prefix (pinned by the same test), so
# a threshold, the identity pin and the engine's model name move by commit, review and restart — never by an admin PUT.
# ---------------------------------------------------------------------------

#: The stable name of the d3 route: dispatcher admission, gateway-ledger rows, km.toml keys. NEVER a body model name.
DECIDE_ALIAS = "km-decide"
#: The gateway's pass-through prefix for the d3 engine (owner R-142-15; the live path was read by the controller's probe).
DECIDE_ROUTE_PREFIX = "/km/decide"
#: The ONLY path a decision call is ever sent to (gateway root + this). The dispatcher forwards the same constant.
DECIDE_ROUTE_PATH = DECIDE_ROUTE_PREFIX + "/v1/systemone"
#: Where the engine's identity is read. `engine_host` is the owner's ruling "for now" (R-142-17: the route forwards no
#: identity path); `gateway` is the same three reads under DECIDE_ROUTE_PREFIX, for when the owner forwards them;
#: `stated` (lane s147-stated; owner R-147-263 / R-147-264) reads NOTHING: the root is the endpoint -> model record's
#: entry for km-decide (km.common.modelmap.stated) and the settings are the owner's statement that they did not move
#: (R-147-262), i.e. [decide.pin]'s own. OI-1320 (R-147-263 / R-147-264 supersede R-142-17): the CODE DEFAULT is
#: `stated` (the first member); `engine_host` is read only where km.toml names it explicitly (nothing ships it, and with
#: no [hosts.urls] row for km-decide it reads nothing).
DECIDE_IDENTITY_SOURCES = ("stated", "gateway", "engine_host")
#: The identity pin: the weights root, the engine version and the prefix-caching flag (plan lane F-PLUMB item 5).
DECIDE_PIN_FIELDS = ("root", "vllm_version", "enable_prefix_caching")
#: The pin fields that name the ENGINE BUILD only. They are REPORT-ONLY (EVAL.34, owner R-146-32): a km-decide result
#: stays trusted across a build move on the same weights and settings, so a build difference never refuses, latches or
#: voids anything; it is read, recorded and named. The key stays in [decide.pin] and is still REQUIRED (decide_pin), and
#: an UNREAD build is still an unread identity (a partial read is not a move, and it is never a match either).
DECIDE_PIN_BUILD_FIELDS: tuple[str, ...] = ("vllm_version",)
#: The pin fields that GATE: every pin field that is not a build field. A field added to DECIDE_PIN_FIELDS later gates
#: by default. NOTE (review n5): adding one moves the MODEL digest of the same model (decide_pin_digest hashes these),
#: so rows and fitted_pins stamped before it then read as another model: fail-closed, never mis-pooled.
DECIDE_PIN_GATING_FIELDS: tuple[str, ...] = tuple(
    f for f in DECIDE_PIN_FIELDS if f not in DECIDE_PIN_BUILD_FIELDS
)
#: The smallest margin a site row may state. Measured run-to-run drift of P on this serve reached 0.037 near P 0.78
#: (session-141 characterisation, determinism leg); its report asks for "a margin of at least 0.05".
DECIDE_MIN_MARGIN = 0.05


@dataclass(frozen=True)
class DecideRoute:
    """How `LLMClient.decide()` reaches d3 and how its identity is read (km.toml `[decide]` + `[hosts.urls]`)."""

    #: The engine's OWN model name, sent in the request body — the stated exception (module comment above).
    engine_model: str
    #: One of :data:`DECIDE_IDENTITY_SOURCES`.
    identity_source: str
    #: `scheme://host:port` of the engine, from `[hosts.urls]` — for IDENTITY READS ONLY. No decision call is ever
    #: sent here (owner R-142-17). None when the row is absent.
    engine_host: str | None


def _decide_toml(config: Config | dict) -> dict:
    return config.toml if isinstance(config, Config) else config


def _decide_table(config: Config | dict) -> dict:
    table = _decide_toml(config).get("decide")
    if not isinstance(table, dict):
        raise ConfigError(
            "km.toml has no [decide] table — the d3 decision route is not configured in this deployment "
            "(expected [decide] engine_model, identity_source and [decide.pin])"
        )
    return table


def _decide_engine_spec(config: Config | dict) -> Any | None:
    """The DISPATCHER'S OWN engine row for the d3 engine (its ``EngineSpec``), from whichever serving set carries
    it — or None when no set does.

    The engine's host and cap are read through :func:`km.dispatch.config.load_dispatch` and through nothing else: that
    loader is the ONE reader of ``[hosts]`` and ``[dispatch.engines]`` in ``src`` (pinned by
    ``tests/unit/test_host_probe_ceilings.py``), so admission and this module can never disagree about either. The
    import is lazy because that module imports this one. Until the dispatcher knows the alias (lane dispatch-d3) this
    returns None: the identity cannot be read from the engine host and no fan-out width can be resolved — the route
    is then unusable by construction, never half-configured.
    """
    from km.dispatch.arrangement import ArrangementError
    from km.dispatch.config import load_dispatch

    cfg = (
        config
        if isinstance(config, Config)
        else Config(database_url=None, llm_base_url=None, llm_api_key=None, paths={}, toml=config)
    )
    for phase in SYSTEM_PHASES:
        try:
            try:
                spec = load_dispatch(cfg, phase=phase).engines.get(DECIDE_ALIAS)
            except ArrangementError:
                # post-ING-1 (A-3): this runs on worker / request paths (the d3 route) — a MALFORMED serve-arrangement
                # record is treated like a missing one (the ruled km.toml cap; the record can only LOWER d3's cap), never
                # a failure of every decide call. The dispatcher alerts on the malformed record.
                spec = load_dispatch(cfg, phase=phase, arrangement=None).engines.get(DECIDE_ALIAS)
        except ValueError as exc:
            raise ConfigError(
                f"the dispatcher configuration does not load ({phase}): {exc}"
            ) from exc
        if spec is not None:
            return spec
    return None


def decide_route(config: Config | dict) -> DecideRoute:
    """The d3 route as configured, or :class:`ConfigError`. Reads km.toml only; makes no network call."""
    table = _decide_table(config)
    engine_model = table.get("engine_model")
    if not isinstance(engine_model, str) or not engine_model.strip():
        raise ConfigError(
            "[decide].engine_model must be a non-empty string (the engine's own model name)"
        )
    if engine_model in MODEL_NAMES and engine_model != DECIDE_ALIAS:
        # The route's OWN stable name is allowed (lane s147-stated, owner R-147-261): the engine re-served on
        # 2026-12-20 answers to `km-decide` as its served name (D-3535), so the body names the endpoint and no engine
        # model name has to be configured. Every OTHER stable name is still refused: it names another endpoint.
        raise ConfigError(
            f"[decide].engine_model is {engine_model!r}, ANOTHER endpoint's STABLE NAME — the route is a path "
            f"pass-through and the engine accepts only its own served name in the body (its own, {DECIDE_ALIAS!r}, "
            "or the engine's model name)"
        )
    source = table.get("identity_source", DECIDE_IDENTITY_SOURCES[0])
    if source not in DECIDE_IDENTITY_SOURCES:
        raise ConfigError(
            f"[decide].identity_source must be one of {DECIDE_IDENTITY_SOURCES}, got {source!r}"
        )
    spec = _decide_engine_spec(config)
    url = getattr(spec, "url", None)
    engine_host = url.strip().rstrip("/") if isinstance(url, str) and url.strip() else None
    return DecideRoute(engine_model=engine_model, identity_source=source, engine_host=engine_host)


def decide_pin(config: Config | dict) -> dict[str, str]:
    """The identity pin `[decide.pin]`: exactly the :data:`DECIDE_PIN_FIELDS`, each a non-empty string.

    The values are written by whoever re-reads the serve after a re-serve; the engine reports the prefix-caching flag
    as the text ``"False"`` / ``"True"`` and it is pinned as that text. Raises :class:`ConfigError`.
    """
    pin = _decide_table(config).get("pin")
    if not isinstance(pin, dict):
        raise ConfigError(f"km.toml has no [decide.pin] table (expected {DECIDE_PIN_FIELDS})")
    out: dict[str, str] = {}
    for name in DECIDE_PIN_FIELDS:
        value = pin.get(name)
        if not isinstance(value, str) or not value:
            raise ConfigError(f"[decide.pin].{name} must be a non-empty string, got {value!r}")
        out[name] = value
    return out


def decide_pin_digest(pin: Any) -> str:
    """16 hex characters naming one MODEL: the pin's :data:`DECIDE_PIN_GATING_FIELDS` only (root and settings),
    order-free. The engine build (:data:`DECIDE_PIN_BUILD_FIELDS`) is not in it (EVAL.34, owner R-146-32).

    A site row records the digest of the pin its threshold was fitted under, and :func:`decide_site` COMPARES it with
    the digest of the configured pin: a row that still carries the old digest after the root or a setting moved does
    not load. The recorder stamps the same digest on every recorded row (``km.decide_records.pin_digest``). Rows
    stamped before the split carry a FULL-pin digest: :func:`decide_pin_canon` maps those.
    """
    import hashlib

    canon = json.dumps(
        {k: str(pin[k]) for k in DECIDE_PIN_GATING_FIELDS}, sort_keys=True, ensure_ascii=False
    )
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


#: THE LEGACY TABLE, CLOSED at the deploy of the pin split (EVAL.34, owner R-146-32; D-IMPL-416): every FULL-pin digest
#: (all three DECIDE_PIN_FIELDS hashed by the canon above) the recorder stamped, or could have stamped, before the split,
#: mapped to (the MODEL digest of that pin, its engine build). After the split no full-pin digest is ever stamped
#: again, so the table never grows. tests/unit/common/test_decide_pin_split.py pins its exact key set and RECOMPUTES
#: every key and model digest from the six historical [decide.pin] values (km.toml's [decide.pin] comment keeps the
#: history). Those values name an engine's weights, which this module never writes, so the table carries digests and
#: builds only. One model throughout: root and prefix caching never moved, only the build did.
DECIDE_LEGACY_PINS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "79d4ee65f2878e7d": ("3db388a605885a02", "0.33.0rc1.dev1030+gcf5cea2da"),
        "0cb352956abffdbe": ("3db388a605885a02", "0.34.0rc1.dev206+gf5d93296c"),
        "e34f565d2943a6f1": ("3db388a605885a02", "0.34.0rc1.dev935+g885cce754.d20261119"),
        "0e68ee28a8a3c4df": ("3db388a605885a02", "0.34.1rc1.dev141+gb3fc38ca7.d20261125"),
        "dc0b8d9f1d621648": ("3db388a605885a02", "0.34.1rc1.dev391+ga05c55ecb.d20261130"),
        "5d537fb446780cff": ("3db388a605885a02", "0.35.0rc1.dev58+gdf2accab4.d20261202"),
    }
)


def decide_pin_canon(digest: str | None, build: str | None = None) -> tuple[str | None, str | None]:
    """``(model digest, engine build)`` of one stored ``pin_digest``: THE one function readers pool rows with.

    A legacy full-pin digest (:data:`DECIDE_LEGACY_PINS`) gives the model digest of its pin and the build it named;
    anything else (a model digest, an unknown value, ``None``) passes through as ``(digest, build)``. ``None`` is
    never a pin: it comes back as ``(None, build)``. Never raises."""
    if isinstance(digest, str) and digest in DECIDE_LEGACY_PINS:
        return DECIDE_LEGACY_PINS[digest]
    return digest, build


def decide_same_model(a: Mapping[str, Any] | None, b: Mapping[str, Any] | None) -> bool:
    """True when two identity mappings (``DecideIdentity.pinned()``, a recorded leg's ``identity_start`` ...) are
    equal on every :data:`DECIDE_PIN_GATING_FIELDS` field (a missing key reads as ``None``), whatever their builds.

    ``None`` on either side is never the same model (no identity was read). Two mappings whose gating fields are all
    ``None`` ARE equal to each other: a recorded label such as d3trials.t3.RECORDED_IDENTITY stays equal to itself
    and never to a read serve. EVAL.34: only a root or setting move separates results."""
    if a is None or b is None:
        return False
    return all(a.get(k) == b.get(k) for k in DECIDE_PIN_GATING_FIELDS)


def decide_engine_cap(config: Config | dict) -> int:
    """The d3 engine's cap as the DISPATCHER'S loader resolves it — the requests it may hold in flight (owner-ruled).

    A driver's fan-out width never exceeds it. Raises :class:`ConfigError` when no serving set carries the engine or
    its cap is not a positive integer (a cap is never guessed)."""
    spec = _decide_engine_spec(config)
    if spec is None:
        raise ConfigError(
            f"no serving set of the dispatcher configuration carries {DECIDE_ALIAS!r} — the engine's cap is unknown "
            "(the km.toml rows and the dispatcher capability arrive with lane dispatch-d3)"
        )
    cap = getattr(spec, "cap", None)
    if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
        raise ConfigError(
            f"the dispatcher's cap for {DECIDE_ALIAS!r} is not a positive integer: {cap!r}"
        )
    return cap


def _is_number(value: Any) -> TypeGuard[float]:
    """A finite int or float that is not a bool (a bool is an int in Python and is never a probability)."""
    import math

    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def decide_wire_sha256(body: Any) -> str:
    """The sha256 of ONE question's wire object: its compact JSON, keys and options in the order given, non-ASCII as
    written. This is the version stamp a site row carries (``question_sha256``); the model client's
    ``decide_question_sha256`` is this function applied to a question's ``body()``, so there is one definition of
    the stamp and the row's check below cannot drift from it."""
    import hashlib

    wire = json.dumps(dict(body), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(wire.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DecideSite:
    """One site's threshold row `[decide.sites.<site>]` — the per-site threshold convention (plan F-PLUMB item 8).

    * the threshold belongs to ONE site and ONE question text, and is fitted on that site's own gold;
    * **the margin rule**: the row states the FITTED threshold and a margin >= :data:`DECIDE_MIN_MARGIN`; the site
      acts only at ``P >= fitted_threshold + margin`` (:attr:`threshold`), so a decision that drifts by the margin
      between two runs is still at or above the fitted threshold;
    * never the bare argmax, and never an answer with missing or bad diagnostics (:meth:`accepts`);
    * the question is named by id and by its sha256 stamp, and the pin the threshold was fitted under by its digest:
      a new wording or a moved pin makes the row unusable until it is fitted again.

    BOTH BINDINGS ARE ENFORCED (review r1 of lane d3-plumb, MAJOR-1), not only recorded:

    * the PIN: :func:`decide_site` refuses a row whose ``fitted_pin`` is not the digest of the configured
      ``[decide.pin]`` (the MODEL digest: root and settings, :func:`decide_pin_digest`) — after the root or a setting
      moved, every row fitted under the old model stops; an engine-build move alone stops nothing (EVAL.34);
    * the QUESTION: a row decides nothing until it has been checked against the question the site asks
      (:meth:`for_question`, or ``decide_site(..., question=...)``). :meth:`accepts` on an unchecked row RAISES —
      the check cannot be skipped by leaving it out, and a forgotten check is loud in the site's first test instead
      of a lever that is on and never acts.
    """

    site: str
    question_id: str
    question_sha256: str
    fitted_threshold: float
    margin: float
    min_label_mass: float
    fitted_on: str
    fitted_pin: str
    #: True only on a row returned by :meth:`for_question`: its stamp equals the stamp of the question the site asks.
    question_checked: bool = False

    def for_question(self, question: Any) -> DecideSite:
        """This row, CHECKED against the question the site is about to ask — or :class:`ConfigError`.

        ``question`` is the model client's question object (anything whose ``body()`` is the wire object). Its stamp
        (:func:`decide_wire_sha256`) must equal the row's ``question_sha256``: a threshold is never carried to another
        wording, another option set or another option order. ``TypeError`` for anything that is not a question."""
        import dataclasses

        body_of = getattr(question, "body", None)
        if not callable(body_of):
            raise TypeError(
                f"[decide.sites.{self.site}]: for_question takes the question object the site asks, "
                f"got {type(question).__name__}"
            )
        body = body_of()
        if not isinstance(body, dict):
            raise TypeError(
                f"[decide.sites.{self.site}]: the question's body() must be its wire object (a dict), "
                f"got {type(body).__name__}"
            )
        stamp = decide_wire_sha256(body)
        if stamp != self.question_sha256:
            raise ConfigError(
                f"[decide.sites.{self.site}].question_sha256 is {self.question_sha256}, but the question the site asks "
                f"has the stamp {stamp} — the threshold was fitted for another wording (question_id "
                f"{self.question_id!r}); the row is unusable until it is fitted again for this one"
            )
        return dataclasses.replace(self, question_checked=True)

    @property
    def threshold(self) -> float:
        """The operating point: the fitted threshold plus the margin.

        Rounded to nine places so that binary floating point cannot move it (0.80 + 0.05 is 0.8500000000000001 in
        floats; a P of exactly 0.85 must be accepted). Nine places is five orders below the measured drift."""
        return round(self.fitted_threshold + self.margin, 9)

    def accepts(self, p: Any, *, label_mass: Any, argmax_is_label: Any) -> bool:
        """True only for a probability at or above the operating point WITH good diagnostics.

        ``False`` for anything else — a value that is not a probability, a missing diagnostic, an argmax that is not
        a label, a label mass below the row's. ``False`` always means "today's path", never "the opposite decision".

        Raises ``ValueError`` on a row that was not checked against its question (:meth:`for_question`): that is a
        bug of the calling site, never a property of an answer.
        """
        if not self.question_checked:
            raise ValueError(
                f"[decide.sites.{self.site}]: this row was not checked against the question the site asks — load it "
                "with decide_site(config, site, question=...) or call for_question(question) first"
            )
        if not _is_number(p) or not 0.0 <= float(p) <= 1.0:
            return False
        if argmax_is_label is not True:
            return False
        if not _is_number(label_mass) or float(label_mass) < self.min_label_mass:
            return False
        return float(p) >= self.threshold


def decide_site(config: Config | dict, site: str, *, question: Any = None) -> DecideSite:
    """Load and validate ONE site row, or :class:`ConfigError`. Nothing is defaulted: a threshold is never guessed.

    THE PIN BINDING is checked here, always: the row's ``fitted_pin`` must be the digest of the configured
    ``[decide.pin]`` (:func:`decide_pin_digest`: root and settings), else the row does not load — a threshold fitted
    on one model never applies to another, and a row with no pin to compare with never loads either. An engine-build
    move alone moves no digest (EVAL.34). A row still stamped with a legacy FULL-pin digest (:data:`DECIDE_LEGACY_PINS`)
    is refused like any other mismatch (fail-closed): re-stamp it with the model digest, no re-fit is owed.
    THE QUESTION BINDING is checked here when ``question`` is given (the row comes back checked,
    :meth:`DecideSite.for_question`); a row loaded without it must be checked before it can decide.
    """
    sites = _decide_table(config).get("sites")
    known = sorted(sites) if isinstance(sites, dict) else []
    row = sites.get(site) if isinstance(sites, dict) else None
    if not isinstance(row, dict):
        raise ConfigError(f"km.toml has no [decide.sites.{site}] row (known sites: {known})")
    where = f"[decide.sites.{site}]"

    def text_key(name: str) -> str:
        value = row.get(name)
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where}.{name} must be a non-empty string, got {value!r}")
        return value

    def number_key(name: str) -> float:
        value = row.get(name)
        if not _is_number(value):
            raise ConfigError(f"{where}.{name} must be a number, got {value!r}")
        return float(value)

    sha = text_key("question_sha256")
    if len(sha) != 64 or any(ch not in "0123456789abcdef" for ch in sha):
        raise ConfigError(f"{where}.question_sha256 must be 64 lower-case hex characters")
    fitted = number_key("fitted_threshold")
    if not 0.0 < fitted < 1.0:
        raise ConfigError(
            f"{where}.fitted_threshold must lie strictly between 0 and 1, got {fitted!r}"
        )
    margin = number_key("margin")
    if margin < DECIDE_MIN_MARGIN:
        raise ConfigError(
            f"{where}.margin is {margin!r}, below the floor {DECIDE_MIN_MARGIN} (run-to-run drift)"
        )
    if round(fitted + margin, 9) > 1.0:
        raise ConfigError(
            f"{where}: fitted_threshold + margin = {round(fitted + margin, 9)!r} is above 1 — no answer could ever be "
            "accepted; the site's bar does not hold with a drift margin on this gold"
        )
    mass = number_key("min_label_mass")
    if not 0.0 < mass <= 1.0:
        raise ConfigError(f"{where}.min_label_mass must lie in (0, 1], got {mass!r}")
    fitted_pin = text_key("fitted_pin")
    serving_pin = decide_pin_digest(decide_pin(config))
    if fitted_pin != serving_pin:
        raise ConfigError(
            f"{where}.fitted_pin is {fitted_pin!r}, but the digest of [decide.pin] is {serving_pin!r} — the threshold "
            "was fitted under another model (the root or a setting moved since: the digest covers root and settings, "
            "never the engine build, EVAL.34); the row is unusable until it is fitted again or confirmed on the "
            "pinned serve and its fitted_pin re-written"
        )
    row_site = DecideSite(
        site=site,
        question_id=text_key("question_id"),
        question_sha256=sha,
        fitted_threshold=fitted,
        margin=margin,
        min_label_mass=mass,
        fitted_on=text_key("fitted_on"),
        fitted_pin=fitted_pin,
    )
    return row_site if question is None else row_site.for_question(question)
