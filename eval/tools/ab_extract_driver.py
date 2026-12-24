"""A/B extraction driver — prompt-arm selector + per-arm accounting.

PROMOTED from ``docs/progress/session-10/ab_extract_driver.py`` (SP1-P0, banked + reviewed)
for the OI-144 scope-key A/B (plan ``docs/plans/session-16/2026-07-28-oi144-scope-ab-plan.md``
Task 4). The session-10 file stays where it is, unmodified; this copy carries FOUR deltas and
a new CLI/output surface. Everything else — the persisted-canon precondition, the transparent
``GfailRecorder``/``PerPassCountersRecorder``/``GenerateRecorder``/``BatchPlanRecorder``
instruments, the smoke stub and its non-vacuity faults, the "NO DB writes" guarantee — is
inherited verbatim.

THE FOUR DELTAS (plan Task 4)
-----------------------------
1. **Arm registry.** :data:`ARMS` is now a ``{name: repo-relative prompt path}`` MAP
   (``v1`` -> ``prompts/extractor/v1.md``, ``v1-scope`` -> ``prompts/extractor/v1-scope.md``)
   instead of a name tuple, because the OI-144 arm's filename is not ``<arm>.md``
   (``v2.md`` is TAKEN by the inert OI-20 draft — instr. §2.2). The arm file's existence is
   asserted at STARTUP, before any model work. ``prompt_sha`` (sha256 over the served text,
   captured once at ``use_prompt`` entry) rides on EVERY emitted JSONL record, not just the
   manifest. ONE ARM PER PROCESS is now enforced, not merely documented: the
   ``load_extractor_prompt`` ``lru_cache`` seam (instr. §2.2) makes a second arm in one
   process a silent-contamination hazard, so :func:`use_prompt` dies on re-entry with a
   different arm.
2. **Concurrency.** ``--concurrency N`` (default 4) drives the production within-document
   fan-out by patching ``km.claims.extract.EXTRACT_FANOUT_K`` for the invocation
   (:func:`driver_fanout_width` — the OI-102 cut-over deleted ``DriverBudget`` and the
   budget plumbing); the realized width is recorded in the manifest. Each invocation is
   PINNED to ONE endpoint for all its passes
   (:func:`pin_endpoint`, review M1) — the doc set splits deterministically across
   ``[extraction].endpoints`` by ``sha256(doc_sha256)`` (OI-319 route (a) — content-keyed, so a
   throwaway database cannot silently re-pin the engine), mirroring production's per-worker
   ``worker_plan.endpoint_for_instance`` pin, so a doc's arm-runs are never contaminated by
   the E4 cross-endpoint variance (0.180 vs 0.036 within). Each endpoint is held under
   :data:`HOST_STREAM_CAP` in-flight streams by its own semaphore (owner rule: ~8 concurrent
   per HOST); ``--concurrency`` above that is a startup FATAL, not a clamp.
3. **``--only-chunks``.** Passed straight through as ``job.payload["only_chunks"]``, which
   the production ``load_extract_doc`` already honours (``extract.py:2179``). This is how the
   plan's Tier-B "pole chunks ± 2" docs are scoped.
4. **Request-shape assertion.** EVERY outgoing generation is checked to carry the production
   ``response_format`` (``json_schema``, ``strict: true``) AND the OI-57
   ``extra_body={"cache": {"no-cache": true}}`` cache-bust. A missing either HARD-FAILS the
   run (``RuntimeError`` out of the ``generate_verbose`` wrapper — ``_generate_or_none`` only
   swallows context-overflow 400s, so it propagates). Both are assembled by the production
   ``_extract_extra_body``; the assertion exists so a config/gateway regression can never
   silently produce an unconstrained, cache-replayed measurement (instr. §2.5 item 5, OI-57).

It runs a NAMED prompt arm for ``--passes`` vote-counted saturation passes and records
per-arm counters + per-claim ``sighting_passes``, so a ``base(k<passes)`` subset can be
derived post-hoc from a ``base(passes)`` run.

⚠ ``--passes`` is PINNED at 6 for every MEASURED run (plan review C1): production runs
``passes_min=2/passes_max=6``, the walk baselines came from epsilon-stopped 2–6-pass
saturation, and the OI-144 asymmetry defect accrues ACROSS passes. The flag exists for the
rfc768 shakedown (use 2 there).

The whole go/no-go decision rides on this harness, so the divergences from the batch-1 driver
are deliberate and load-bearing:

  * **Arm selection** = a context manager ``use_prompt(arm)`` that clears the
    ``load_extractor_prompt`` lru_cache, monkeypatches the module-global
    ``km.claims.prompt.load_extractor_prompt`` to return the arm file's text, yields, then
    restores + clears again. ``render_extractor_call`` resolves ``load_extractor_prompt``
    from module globals at call time, so the swap fully re-heads every batch of every pass —
    schema + user-message shape are unchanged, so no renderer rewrite is needed.

  * **Multi-pass with ROTATED phase** (THE key divergence). The batch-1 driver forces
    ``passes_min == passes_max == 1`` and pins phase 0. This driver sets
    ``passes_min == passes_max == <passes>`` and DOES NOT pin phase: ``run_saturation`` rotates
    the batch composition phase across passes, and at conc-1 that rotation is the ONLY diversity
    source (a repeated phase-0 pass is bit-exact). ``passes == 1`` naturally runs the single
    phase-0 characterization pass, exactly like the batch-1 reference.

  * **Fan-out concurrency** (delta 2). ``--concurrency 1`` reproduces the session-10 conc-1
    serial path byte-for-byte (``extract_chunks`` takes its ``k<=1`` branch). ``> 1`` engages
    the production ``run_fanout`` path. Whatever is chosen must be IDENTICAL across arms and
    is recorded in the manifest (``invocation.concurrency``).

  * **Per-arm counters** ``citation_fail_rate`` / ``truncation_failures`` / ``json_validity``
    / ``repair_retries`` are added to the manifest, each derived from a REAL field (see the
    ``counter_sources`` block in the emitted manifest for the field->counter mapping).

Everything else is inherited from the batch-1 driver: the persisted-canon precondition
(byte-diff vs the oi77 clean-canon reference for the GOST doc), the transparent
``GfailRecorder`` over the UNMODIFIED production ``_stage_claim``, and the "NO DB writes"
guarantee — only ``prepare_extract`` (prepare-side) is ever driven; ``commit()`` is never
invoked, so ``run`` mode leaves the km DB untouched.

Usage (``source .venv/bin/activate`` + ``set -a; . /etc/km/env; set +a`` first):

    python eval/tools/ab_extract_driver.py --arm {v1,v1-scope} --doc <alias|uuid>
        [--only-chunks <uuid>,<uuid>,...] [--passes 6] [--concurrency 4]
        --run-tag <tag> --out <path.jsonl> [--smoke [--smoke-fault ...]]

      --arm         : key of :data:`ARMS`; its prompt file must exist (asserted at startup)
      --passes      : saturation passes (PINNED at 6 for measured runs; 2 for the shakedown)
      --concurrency : within-document batch fan-out width, round-robined over the endpoints
      --doc         : alias ('gost') or a raw doc_id UUID. For a non-GOST doc the GOST
                      clean-canon reference comparison is skipped (no gold); the
                      self-consistent persisted-canon-sha check is kept.
      --only-chunks : comma/whitespace-separated chunk_id UUIDs -> job.payload["only_chunks"]
      --run-tag     : free-form label stamped on every record (e.g. "v1-r1")
      --out         : the ONE output file (see below)
      --smoke       : NO endpoint; canned schema-valid envelope through the real staging chain
                      (proves arm swap + cache-clear + counters + DB-untouched).
      --allow-db    : A8 D2 — the driver READS the corpus it scores, so it refuses a
                      ``KM_DATABASE_URL`` naming ``km``/``km_e2e`` (:data:`REFUSED_DBS`)
                      unless this flag names that database. A8 D2 runs against the
                      throwaway ``km_a8`` (``scripts/a8/prepare-db.sh``) and needs no flag.

Output — ONE newline-delimited JSON file (``--out``), four record kinds, ``record`` first key:

    {"record": "manifest",   ...}                    # exactly one, FIRST line
    {"record": "chunk_pass", run_tag, arm, prompt_sha, doc_id, chunk_id, pass, phase,
                             invalid_pass, endpoint, endpoints_seen, claims: [...],
                             json_valid, truncation, salvage, citation_checks, timing}
    {"record": "converged",  ... chunk_id, claims: [...with sighting_passes...]}
    {"record": "gfail",      ... classify_gfail() taxonomy for one grounding failure,
                             ALWAYS with the OI-162 model-free discriminator
                             (in_shown_chunk / in_canon / fabricated) beside it}

``manifest.per_arm_counters`` is the PINNED home for the per-arm production counters a
downstream scorer resolves by recursive key search (T4 leg §7 delta 4). Alongside the existing
CFR / truncation / repair fields it carries, ALWAYS,
``per_arm_counters.sibling_reattributed`` — OI-161 batch cross-attribution recoveries, pooled
from ``ExtractPrep.doc_counters`` — and, ONLY when the dark
``[extraction].table_header_injection`` arm ran, ``per_arm_counters.header_injections`` /
``header_injection_skipped`` (MAX over passes; they are document-level constants). Those three
keys also appear inside ``per_pass_counters[i]``, which is exactly why the pinned block exists:
a key search disambiguates on the ``per_arm_counters.*`` path. ``counter_sources`` documents
every one of them.

``chunk_pass`` is one record per chunk per EXECUTED pass (valid or invalid) — the per-pass
grain the scorer (plan Task 5) needs for within-arm noise-floor statistics; ``converged`` is
the vote-counted union the scope graft consumes. ``json_valid``/``truncation``/``salvage`` are
that PASS's batch-level counters (they have no per-chunk grain in production);
``citation_checks`` is the per-chunk raw/grounded/grounding-failure triple.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import uuid
from collections import Counter
from pathlib import Path

# m4: no hard-coded absolute repo path. The bootstrap is derived from THIS file's location
# (``<repo>/eval/tools/ab_extract_driver.py``) purely so ``src`` is importable; once
# ``km.common.config`` is in, ``REPO_ROOT`` is the single authority and is cross-checked below.
_REPO_BOOTSTRAP = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_BOOTSTRAP / "src"))

import km.claims.extract as X  # noqa: E402  (patch target must be the module object)
import km.claims.prompt as P  # noqa: E402  (arm-swap target must be the module object)
from km.claims.extract import (  # noqa: E402
    EXTRACT_FANOUT_K,
    ExtractPrep,
    _ext_cfg,
    _ws_insensitive_locate,
    load_extract_doc,
    prepare_extract,
)
from km.claims.grounding import to_canonical_span  # noqa: E402
from km.claims.scope_vote import SCOPE_KEYS  # noqa: E402  (per-arm check_shape expectation)
from km.common.config import REPO_ROOT, effective_config, load_config  # noqa: E402
from km.common.db import get_engine  # noqa: E402
from km.common.spanmap import canon_paths  # noqa: E402
from km.orchestrator.core import Job, StageContext  # noqa: E402

if _REPO_BOOTSTRAP != REPO_ROOT:  # m4: the two must agree, else paths below are ambiguous
    raise RuntimeError(
        f"repo-root disagreement: file-derived {_REPO_BOOTSTRAP} != km.common.config.REPO_ROOT "
        f"{REPO_ROOT}. Run the driver from its own checkout."
    )

# --- pinned GOST target (default doc; session-9 Phase C — see phase-c-protocol.md §2e) -----
GOST_DOC_ID = uuid.UUID("ff30947d-9db0-49eb-bbbe-8027019ab60d")  # GOST-70177
GOST_CANON_SHA256 = "7b7c23785840c55c6e32cb04ecd75c35b5c511627177f1d1af72b326f43d7071"
GOST_REF_CANON = REPO_ROOT / "docs/progress/session-8/oi77_out/RU_clean_canon.txt"
GOST_GOLD_REGION = (705, 38007)  # gold-covered canon char region (MF-2)

#: --doc alias map. 'gost' is the default pinned reference doc. A non-aliased --doc value is
#: accepted as a raw doc_id UUID (e.g. the EN aes-fips197 doc, once persisted). No gold /
#: clean-canon reference exists for a non-GOST doc, so it is claim-count only.
DOC_ALIASES: dict[str, uuid.UUID] = {"gost": GOST_DOC_ID}

#: DELTA 1 — the arm registry. A MAP, not a name tuple: the OI-144 arm's file is NOT
#: ``prompts/extractor/<arm>.md`` derivable, because ``v2.md`` is already taken by the inert
#: OI-20 draft (instr. §2.2) and the plan (D2) names the new arm ``v1-scope.md``. Paths are
#: repo-relative and resolved against ``REPO_ROOT`` so the driver runs from anywhere.
#: The session-10 v3 arms are deliberately NOT carried over — SP1-P0 concluded NO-GO (R13)
#: and no code path loads them; re-adding one is a plan decision, not an edit here.
ARMS: dict[str, str] = {
    # ⚠ session-30 flip (D-IMPL-166): v1.md was revised IN PLACE to the v1.3 content, so
    # arm "v1" now serves the v1.3 prompt (== v1.3.md). A future A/B needing the TRUE
    # pre-flip v1 baseline must recover it from git blob
    # b4dafbf59e4c39d502644c505fec66a032c3e3cb (`git show e0b0dc9:prompts/extractor/v1.md`)
    # and register it as its own arm file — do not repurpose this entry.
    "v1": "prompts/extractor/v1.md",
    "v1-scope": "prompts/extractor/v1-scope.md",
    # session-28 factorial A/B (plan §2 D1): A1 and A2 SHARE the v1.1 file — A2's prompt
    # delta is the driver-side FORCE-BLOCK constant appended at use_prompt time (a separate
    # .md would trip the v1.1-inert pin's arm-driver-only rule and duplicate 300 lines).
    "v1.1": "prompts/extractor/v1.1.md",
    "v1.1-force": "prompts/extractor/v1.1.md",
    # session-29 OI-205 rescue arm (D-IMPL-141): v1.1 + the unique-span/whole-row table
    # quoting rule. Own .md (the delta is IN the prompt text, unlike A2's driver-side
    # force block); same World-G extraction flags as v1.1 — the ONLY delta is the prompt.
    "v1.2": "prompts/extractor/v1.2.md",
    # session-29 D-IMPL-142 re-specified assessment arm: DEPLOYED v1 + the quoting HARD
    # RULES (unique-span/whole-row + verbatim-punctuation clause) and NOTHING else — v1
    # flags (plain guided JSON, NO World-G scope levers), so the arm isolates the quoting
    # lever against the same baselines. Gated behind OI-208 (its replay decides funding).
    "v1.3": "prompts/extractor/v1.3.md",
    # session-59 T4 build leg (§7 delta 8): the table-header-injection arm SHARES v1's file —
    # the two arms differ by ONE extraction flag (``table_header_injection``) and nothing else,
    # so the measured delta is attributable to the injection alone. No .md of its own, by design.
    "v1-thi": "prompts/extractor/v1.md",
    # A8 D2 (design `docs/plans/evolution-2/a8-figure-recovery-design.md` §8): the arm run
    # through the CHANGED (figure-recovery) pipeline. It SHARES v1's file and v1's flags —
    # the ONLY difference between arms `v1` and `a8` is the corpus the pipeline produced, so
    # a recall delta is attributable to figure recovery and to nothing in the prompt plane.
    # No .md of its own, by design (the `v1-thi` precedent).
    "a8": "prompts/extractor/v1.md",
    # W8-3 lane Z, E9 B3 W3.1 items 9-11 (step 0): the zh arm. Its OWN file, created as a
    # BYTE COPY of v1.3.md and edited only in lane Z's Z9 commit. It is an ARM COPY ONLY:
    # `prompt.py` loads `v1.md` and nothing else, so nothing in `src/km` may ever name this
    # file (asserted by `test_no_source_reference_to_v14` and by the lane's fold gate).
    "v1.4": "prompts/extractor/v1.4.md",
}

#: The arm whose served prompt gains :data:`V11_FORCE_BLOCK` and whose wire schema gains
#: ``minProperties: 1`` via :func:`use_a2_schema` (design §6 arm A2).
V11_FORCE_ARM = "v1.1-force"

#: A2's forced-emission instruction (plan §0): appended VERBATIM to v1.1.md's stripped text
#: by ``use_prompt(V11_FORCE_ARM)`` — the served-text sha therefore covers it, and the
#: manifest records both that sha and this block's own sha. The ``none`` sentinel strips at
#: canonicalization (≡ ``{}``); G-S2 scores it as empty.
V11_FORCE_BLOCK = """\
FORCED SCOPE (this run only)
- Every claim's scope object must carry at least one key.
- When no scoping condition applies, emit "none": "true" as the scope's only entry.\
"""

#: Session-28 D1 — per-arm ``[extraction]`` flag deltas, applied by :func:`build_context`
#: onto the DEEP-COPIED effective toml (the only mutation point; no km.toml edit, no
#: ``km.config`` write, no worker exposure) and recorded in the emitted manifest next to
#: ``config_source``. ``guided_json_enabled`` is forced True for ALL arms including v1 —
#: production parity (plan §0 table): an unconstrained-decode baseline would not be the
#: production v1. The v1.1 arms additionally turn on the Change-A surface in World G
#: (F1 probe RECORDED OUTCOME, design §1.0).
_V11_ARM_FLAGS: dict = {
    "guided_json_enabled": True,
    "scope_vocabulary_enforced": True,
    "scope_enforcement_world": "grammar",
}
ARM_EXTRACTION_FLAGS: dict[str, dict] = {
    "v1": {"guided_json_enabled": True},
    "v1-scope": {"guided_json_enabled": True},
    "v1.1": dict(_V11_ARM_FLAGS),
    "v1.1-force": dict(_V11_ARM_FLAGS),
    "v1.2": dict(_V11_ARM_FLAGS),
    "v1.3": {"guided_json_enabled": True},
    # session-59 T4 build leg (§7 delta 8): v1's flags + the dark ``table_header_injection``
    # lever. The forced-True guided key is written out explicitly, like every arm above.
    "v1-thi": {"guided_json_enabled": True, "table_header_injection": True},
    # A8 D2: byte-identical to "v1" on purpose (see the ARMS entry).
    "a8": {"guided_json_enabled": True},
    # W8-3 lane Z (E9 B3 item 10): v1.3's flags exactly — the arm isolates the PROMPT
    # delta, so no lever moves with it.
    "v1.4": {"guided_json_enabled": True},
}

#: DELTA 2 — owner rule (2026-07-24, memory `dgx-spark-8-concurrent-per-host-ceiling`):
#: ~8 concurrent requests per HOST is the ceiling; beyond it timeouts dominate. Each
#: ``[extraction].endpoints`` entry is one vLLM engine on one host, so this is enforced as a
#: per-ENDPOINT in-flight semaphore AND as a startup ceiling on ``--concurrency``.
#: ⚠ If a future plane ever maps two aliases onto ONE host, this per-endpoint accounting
#: over-permits by 2× — re-derive before running the A/B on such a plane.
HOST_STREAM_CAP = 8

#: A8 D2 delta — the databases this driver refuses to read unless the caller names one
#: explicitly with ``--allow-db``. `km` is production and `km_e2e` is the empty, migrations-
#: behind trap CLAUDE.md warns about; D2's protocol ("never `km`, never `km_e2e`, never
#: `km_test`") is a statement about WHICH CORPUS is measured, and the driver is the process
#: that chooses it. The driver writes nothing, so this is not a data-safety guard — it is a
#: measurement-identity guard: a `v1` or `a8` arm run against production `km` silently scores
#: the wrong 500-odd documents and the JSONL records carry no hint of it.
#: Everything else (`km_a8`, `km_test*`, `km_e6`, …) is allowed with no flag.
REFUSED_DBS: frozenset[str] = frozenset({"km", "km_e2e"})


class DriverDatabaseRefused(RuntimeError):
    """The resolved ``KM_DATABASE_URL`` names a database this driver will not read."""


class DriverStoreRefused(RuntimeError):
    """The resolved derived store would be the PRODUCTION one for a non-production DSN."""


#: A8 D2 (round-1 MAJOR-6). The DSNs whose runs must NOT ground against ``/srv/km/derived``.
#: Named, not inferred: this driver has legitimate uses against `km_test*` fixtures that carry
#: no separate store, and widening the rule to "every non-production DSN" would refuse them.
#: The general form of the same rule lives in ``scripts/a8/prepare-db.sh`` (it refuses any
#: store under ``/srv/km``); this is the read-side half, at the one place the driver picks the
#: canon it grounds against.
ISOLATED_STORE_DBS: frozenset[str] = frozenset({"km_a8"})


def assert_canon_store_isolated(db_name: str, derived_dir: str | Path) -> None:
    """Refuse a run that would read the PRODUCTION canon while writing an isolated database.

    ``load_doc_and_canon`` reads ``<derived>/canon/<sha>.txt`` and, for a non-GOST document
    (every T4 document is one), compares it against NOTHING in the database — it only records
    the sha. ``derived`` comes from ``cfg.paths``, i.e. from ``KM_TOML``. So a shell that lost
    ``KM_TOML`` but kept ``KM_DATABASE_URL=…/km_a8`` loads ``km_a8``'s chunks and grounds every
    quote against the PRE-A8 production canon — no figure fences — and the emitted JSONL
    carries no hint of it. The grounding, the gfail taxonomy and the ``in_canon``/``fabricated``
    split would then be wrong for exactly the figure-text claims D2 exists to read.

    Component-wise containment, the same rule (and the same reason) as
    ``scripts/a8/prepare-db.sh``'s store refusal.
    """
    if db_name not in ISOLATED_STORE_DBS:
        return
    if not os.environ.get("KM_TOML"):
        raise DriverStoreRefused(
            f"KM_DATABASE_URL names {db_name!r} but KM_TOML is unset, so `[paths].derived` is "
            "the repo default and this run would ground against the PRODUCTION canon. Source "
            "the generated run env (eval/reports/session-76/d2/env.sh)."
        )
    resolved = Path(derived_dir).resolve()
    production = Path("/srv/km")
    if resolved == production or production in resolved.parents:
        raise DriverStoreRefused(
            f"KM_DATABASE_URL names {db_name!r} but `[paths].derived` resolves to {resolved}, "
            f"inside the PRODUCTION store {production}. The canon there is the PRE-A8 text for "
            "the same sha256 keys: every quote would be grounded against a document body that "
            "has no figure fences in it. Point KM_TOML at the generated run toml."
        )


def db_name_from_dsn(dsn: str) -> str:
    """The database name of a libpq URL DSN (``''`` when there is none).

    Round-1 MINOR-2: the path is PERCENT-DECODED (``…/k%6D`` is ``km`` to libpq, and a guard
    that reads it as ``k%6D`` waves production through), and a DSN with no ``://`` scheme — the
    libpq keyword form ``dbname=km host=…`` — yields ``''`` rather than the whole string, so
    :func:`assert_db_allowed` refuses it as unreadable instead of failing to match a name in it.
    ``scripts/a8/prepare-db.sh``/``env.sh`` ask python3 this same question (MINOR-1), pinned
    equal by ``tests/unit/deploy/test_a8_prepare_db.py::test_the_shell_and_python_dsn_parsers_agree``.
    """
    if "://" not in (dsn or ""):
        return ""
    path = urllib.parse.unquote(urllib.parse.urlsplit(dsn).path)
    return path.lstrip("/").split("/")[0]


def assert_db_allowed(dsn: str, allow_db: str | None = None) -> str:
    """Refuse a production DSN; return the database name otherwise.

    ``allow_db`` must NAME the database it permits — a bare boolean opt-out would be a flag
    an operator could carry across runs without re-reading it, which is exactly the mistake
    it exists to prevent.
    """
    name = db_name_from_dsn(dsn)
    if not name:
        raise DriverDatabaseRefused(
            f"cannot read a database name out of KM_DATABASE_URL {dsn!r} — refusing to run "
            "rather than measure an unidentified corpus."
        )
    if name in REFUSED_DBS and allow_db != name:
        raise DriverDatabaseRefused(
            f"KM_DATABASE_URL points at {name!r}, which this driver refuses "
            f"(REFUSED_DBS = {sorted(REFUSED_DBS)}). An A/B arm reads the corpus it scores: "
            "point it at the run's own database (A8 D2 uses the throwaway `km_a8`, prepared "
            f"by scripts/a8/prepare-db.sh), or pass --allow-db {name} to say you meant it."
        )
    return name


#: DELTA 1 — one arm per process. ``load_extractor_prompt`` is an ``@lru_cache(maxsize=1)``
#: zero-arg loader read through module globals (instr. §2.2); running two arms in one process
#: means the second arm's text can only be right if every cache-clear ordering is right, and a
#: mistake is SILENT (a v1-labelled record served the v1-scope head). Refuse it structurally.
_ARM_LOCK: dict[str, str] = {}


def die(msg: str) -> None:
    print(f"\nFATAL: {msg}", file=sys.stderr, flush=True)
    sys.exit(2)


# ---------------------------------------------------------------------------------------
# arm selection — prompt-file resolver + monkeypatch context manager
# ---------------------------------------------------------------------------------------


def arm_prompt_path(arm: str) -> Path:
    """Map an arm name to its registered prompt file (guards an unknown arm)."""
    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm!r}; expected one of {sorted(ARMS)}")
    return REPO_ROOT / ARMS[arm]


def assert_arm_available(arm: str) -> Path:
    """STARTUP precondition (delta 1): the arm's prompt file exists and is non-empty.

    Checked before the DB, the endpoints and any model work, so a missing/typo'd arm file
    costs a second instead of an hour. (``use_prompt`` re-checks — this one exists so the
    failure lands at argument-parse time, and so a parallel-authored arm file that has not
    landed yet is reported as such rather than as a mid-run FileNotFoundError.)"""
    path = arm_prompt_path(arm)
    if not path.exists():
        die(
            f"arm {arm!r} prompt file not found: {path} — the arm registry (ARMS) points at "
            "a file that does not exist yet (v1-scope is authored by plan Task 3)"
        )
    if not path.read_text(encoding="utf-8").strip():
        die(f"arm {arm!r} prompt file is empty: {path}")
    return path


@dataclasses.dataclass(frozen=True)
class ArmPrompt:
    """The arm prompt text captured ONCE at ``use_prompt`` entry (review I1).

    ``text`` is the exact string served to every batch of every pass; ``sha256`` is over that
    served text (utf-8) — NOT re-read from the file at manifest-emit time, so a mid-run edit of
    the arm file can never silently swap the served prompt out from under the recorded sha."""

    arm: str
    path: Path
    text: str
    sha256: str


@contextlib.contextmanager
def use_prompt(arm: str, *, allow_fallback: bool = False):
    """Swap the extractor system prompt to ``arm`` for the duration of the block.

    ``render_extractor_call`` calls the module-global ``load_extractor_prompt()``; this CM
    (a) clears its lru_cache, (b) replaces the module attribute with a function returning the
    arm file's stripped text — read ONCE here and closed over, so a mid-run edit of the arm
    file cannot silently mix prompt texts under one arm label (review I1) — yields an
    :class:`ArmPrompt` (path + the captured text + its sha256), then (c) restores the original
    attribute and clears the cache again so no downstream reader sees the swapped prompt.

    ``allow_fallback`` (smoke only): if the arm file does not exist yet — a new arm may be
    authored by a parallel task — fall back to ``v1.md``'s text so the smoke run can still
    exercise the swap machinery. A REAL run requires the arm file to exist.

    DELTA 1: ONE ARM PER PROCESS is enforced here. Re-entering with a DIFFERENT arm is fatal
    (the lru_cache seam, instr. §2.2); re-entering with the SAME arm is allowed (nesting is
    a no-op in effect).
    """
    if _ARM_LOCK.get("arm", arm) != arm:
        die(
            f"one arm per process (lru_cache seam, instr. §2.2): this process already ran "
            f"arm {_ARM_LOCK['arm']!r}; refusing to also run {arm!r}. Start a new process."
        )
    _ARM_LOCK["arm"] = arm
    path = arm_prompt_path(arm)
    if not path.exists():
        if allow_fallback:
            print(
                f"NOTE: arm file {path} absent — smoke fallback to prompts/extractor/v1.md text",
                flush=True,
            )
            path = arm_prompt_path("v1")
        else:
            die(f"arm prompt file not found: {path} (real run requires the arm file to exist)")

    # I1: read + hash the served text exactly ONCE, at CM entry. The sha recorded in the
    # manifest is over THIS captured string, so it always matches what every batch was served.
    text = path.read_text(encoding="utf-8").strip()
    if arm == V11_FORCE_ARM:
        # A2 (plan §2 D1): the FORCE-BLOCK rides the SERVED text, so prompt_sha covers it
        # and v1.1 vs v1.1-force records are sha-distinguishable despite sharing one file.
        text = text + "\n\n" + V11_FORCE_BLOCK
    sha256 = hashlib.sha256(text.encode("utf-8")).hexdigest()
    arm_prompt = ArmPrompt(arm=arm, path=path, text=text, sha256=sha256)

    orig = P.load_extractor_prompt
    P.load_extractor_prompt.cache_clear()

    def _patched() -> str:
        return text  # closed-over captured text — never re-reads the file

    P.load_extractor_prompt = _patched
    try:
        yield arm_prompt
    finally:
        P.load_extractor_prompt = orig
        orig.cache_clear()


@contextlib.contextmanager
def use_a2_schema(arm: str):
    """A2 schema hook (plan §2 D1 item 3): for arm ``v1.1-force`` ONLY, serve a wire schema
    whose claim scope node carries ``minProperties: 1`` (the F1 probe verified vLLM/xgrammar
    honors it — design §1.0 RECORDED OUTCOME).

    Mechanism: monkeypatch ``km.claims.prompt.load_extractor_output_schema`` so
    ``scope_constrained=True`` returns a DEEP-COPIED constrained variant with the added
    ``minProperties`` — the lru-cached base objects are NEVER mutated (they are serialized
    into request bodies under a never-mutate contract, and the shipped
    ``_constrained_schema()`` is PINNED to never carry ``minProperties`` itself).
    ``extract.py`` binds the loader by name at import time, so the extract-module binding is
    patched too; ``scope_constrained=False`` delegates to the original untouched.

    For every other arm this CM is a NO-OP (yields ``None``), so ``main`` can wrap it
    unconditionally. Shares the one-arm-per-process lock with :func:`use_prompt` (the same
    silent-contamination hazard: a second arm in one process could observe the patched
    schema).
    """
    if arm != V11_FORCE_ARM:
        yield None
        return
    if _ARM_LOCK.get("arm", arm) != arm:
        die(
            f"one arm per process (lru_cache seam, instr. §2.2): this process already ran "
            f"arm {_ARM_LOCK['arm']!r}; refusing to also run {arm!r}. Start a new process."
        )
    _ARM_LOCK["arm"] = arm

    orig = P.load_extractor_output_schema
    variant = copy.deepcopy(orig(scope_constrained=True))
    variant["$defs"]["claim"]["properties"]["scope"]["minProperties"] = 1

    def _patched(*, scope_constrained: bool = False) -> dict:
        if scope_constrained:
            return variant  # identity-stable within the CM, like the caches it stands in for
        return orig(scope_constrained=False)

    P.load_extractor_output_schema = _patched
    X.load_extractor_output_schema = _patched  # extract.py's import-time binding (line 49)
    try:
        yield variant
    finally:
        P.load_extractor_output_schema = orig
        X.load_extractor_output_schema = orig


# ---------------------------------------------------------------------------------------
# value_norm English lint (spec §8.1) — guards the qualifier-carry / RU-examples changes
# ---------------------------------------------------------------------------------------


#: SI / typographic glyphs that are legitimately non-ASCII in an English/SI ``value_norm``
#: and must NOT read as a Cyrillic "RU leak" (review M1). Deliberately small — only symbols
#: that appear in normalized SI values / units. Cyrillic (and everything else non-ASCII) stays
#: flagged, so ``test_value_norm_english_lint_flags_cyrillic`` (``ПРИНЯТ``) is unaffected.
_SI_TYPOGRAPHIC_WHITELIST = frozenset(
    "°"  # ° degree sign
    "µ"  # µ micro sign
    "μ"  # μ Greek small mu (alt micro)
    "Ω"  # Ω Greek capital omega (ohm)
    "Ω"  # Ω ohm sign
    "±"  # ± plus-minus
    "²"  # ² superscript two
    "³"  # ³ superscript three
    "¹"  # ¹ superscript one
    "×"  # × multiplication sign
    "≤"  # ≤ less-than-or-equal
    "≥"  # ≥ greater-than-or-equal
    "·"  # · middle dot
    "−"  # − minus sign
)


def _has_non_ascii(s: str) -> bool:
    """True iff ``s`` has a non-ASCII char that is NOT a whitelisted SI/typographic glyph.

    ``°C`` / ``µm`` / ``Ω`` / ``±`` / ``³`` etc. are legitimate normalized SI text and are
    exempt; a Cyrillic character (an actual RU leak) still returns True (review M1)."""
    return any(ord(ch) > 0x7F and ch not in _SI_TYPOGRAPHIC_WHITELIST for ch in s)


def value_norm_nonenglish(claims: list[dict]) -> list[dict]:
    """Return the claims whose ``value_norm`` is a STRING carrying any non-ASCII character.

    ``value_norm`` is the normalized (English/SI) value; a Cyrillic string there is an RU
    leak (a prompt regression the v3 arms must not introduce). A dict-valued (structured) or
    ``None`` ``value_norm`` is not a leak and is never flagged.
    """
    out = []
    for c in claims:
        vn = c.get("value_norm")
        if isinstance(vn, str) and _has_non_ascii(vn):
            out.append(c)
    return out


# ---------------------------------------------------------------------------------------
# gfail classification (adapted from docs/progress/session-8/oi77_gfail_diag.py)
# ---------------------------------------------------------------------------------------


def _ws_collapse(s: str) -> str:
    return " ".join(s.split())


def _codepoint_dump(s: str, limit: int = 40) -> str:
    return " ".join(f"{ch!r}=U+{ord(ch):04X}({unicodedata.category(ch)})" for ch in s[:limit])


def _diff_codepoints(a: str, b: str) -> str:
    out = []
    for i in range(max(len(a), len(b))):
        ca = a[i] if i < len(a) else None
        cb = b[i] if i < len(b) else None
        if ca != cb:
            sa = f"{ca!r}=U+{ord(ca):04X}" if ca is not None else "<end>"
            sb = f"{cb!r}=U+{ord(cb):04X}" if cb is not None else "<end>"
            out.append(f"[{i}] {sa} vs {sb}")
            if len(out) >= 6:
                break
    return " ; ".join(out) if out else "(no positional diff — length/other)"


def _line_is_table(canon: str, pos: int) -> bool:
    if pos < 0 or pos > len(canon):
        return False
    ls = canon.rfind("\n", 0, pos) + 1
    le = canon.find("\n", pos)
    if le == -1:
        le = len(canon)
    return "|" in canon[ls:le]


def _chunk_has_table(text: str) -> bool:
    for ln in text.splitlines():
        s = ln.lstrip()
        if s.startswith("|") and "|" in s[1:]:
            return True
    return False


def _locate_normalized(canon: str, quote: str):
    """(kind, canon_slice) under progressively looser normalization, else (None, None)."""
    loc = _ws_insensitive_locate(canon, quote)
    if loc is not None:
        return "ws", canon[loc[0] : loc[1]]
    for form in ("NFC", "NFKC"):
        nq = unicodedata.normalize(form, quote)
        nc = unicodedata.normalize(form, canon)
        loc2 = _ws_insensitive_locate(nc, nq)
        if loc2 is not None:
            return form.lower(), nc[loc2[0] : loc2[1]]
    return None, None


def _present_normalized(haystack: str, quote: str) -> bool:
    """Is ``quote`` PRESENT in ``haystack`` under ws/NFC/NFKC-insensitive containment?

    Deliberately NOT :func:`_locate_normalized`: that one wraps ``_ws_insensitive_locate``,
    which adopts a UNIQUE normalized match only and returns ``None`` on an ambiguous one —
    correct for *locating* a span (production must not guess which occurrence a claim meant),
    wrong for *asking whether the text exists*. A value printed in two table rows (the T4 C8
    class, and any long table) would otherwise read as absent → ``fabricated=True`` for text
    that is verbatim in the document. OI-99 §3 asks presence, so this asks presence.
    A blank/whitespace-only quote is never present.
    """
    nq = _ws_collapse(quote)
    if not nq:
        return False
    if nq in _ws_collapse(haystack):
        return True
    return any(
        _ws_collapse(unicodedata.normalize(form, quote))
        in _ws_collapse(unicodedata.normalize(form, haystack))
        for form in ("NFC", "NFKC")
    )


def classify_gfail(canon: str, chunk: dict, raw_claim: dict, gold_region: tuple | None) -> dict:
    """oi77_gfail_diag taxonomy for ONE production grounding failure."""
    span = raw_claim.get("span") or {}
    quote = str(span.get("quote", ""))
    local_start = int(span.get("char_start", 0))
    local_end = int(span.get("char_end", 0))
    chunk_text = str(chunk["text"])
    cbase = int(chunk["char_start"])
    cend = int(chunk["char_end"])
    cs, ce = to_canonical_span(cbase, local_start, local_end)

    crosses = (local_end > len(chunk_text)) or (cbase + local_end > cend + 1)
    kind, canon_slice = _locate_normalized(canon, quote)
    in_table_chunk = _chunk_has_table(chunk_text)
    chunk_loc = _ws_insensitive_locate(chunk_text, quote)
    table_here = False
    if chunk_loc is not None:
        table_here = _line_is_table(canon, cbase + chunk_loc[0])

    # OI-162 — the MODEL-FREE canon/chunk discriminator, computed under the same
    # ws/NFC/NFKC-insensitive machinery as the taxonomy itself (classification-run report §3):
    # (a) is the quote in the chunk text the model was actually SHOWN, (b) is it anywhere in
    # canon, (c) neither → the model composed it. The standing rule (owner, 2026-08-01) is that
    # the taxonomy may never travel without these three, so they ride EVERY record below.
    # ⚠ PRESENCE, not unique location (:func:`_present_normalized`) — `kind`/`near_canon_slice`
    # below still use the unique-match locate, because naming a SPAN and asking whether TEXT
    # EXISTS are different questions and only the first may refuse an ambiguous match.
    in_shown_chunk = _present_normalized(chunk_text, quote)
    in_canon = _present_normalized(canon, quote)
    fabricated = not in_canon

    near = diff = None
    if kind is not None:
        near = canon_slice
        diff = _diff_codepoints(quote, canon_slice)
        if not in_shown_chunk:
            # OI-99 §4.3: real document text emitted under the WRONG chunk (batch
            # cross-attribution across a table/chunk boundary). It is a mis-attribution, not
            # canonicalizer damage — calling it "table-region" is exactly the mislabel the
            # report named, so the located-elsewhere case is separated out first.
            cls = "cross-chunk"
        else:
            cls = (
                "table-region"
                if (table_here or _line_is_table(canon, cs))
                else f"ws-typography({kind})"
            )
    elif table_here:
        # OI-162 FIX (session 59, T4 build leg §0.1): ``in_table_chunk`` is CHUNK-level — it is
        # true if the chunk holds any table line at all — so it laundered fabricated cell values
        # into a *defect* class purely by their neighbours (measured: 5.5 % real defect rate read
        # as 97.5 %, classification-run §4.2/§5). Only the QUOTE-anchored ``table_here`` may fire
        # this branch now; a former ``in_table_chunk``-only case falls through to the honest
        # classes below (cross-chunk / not-in-canon / other) and its ``fabricated`` flag says so.
        # ⚠ The historical copies of this function (docs/progress/session-9, -10, -12;
        # eval/reports/session-55) still carry the defect and are annotated, not fixed.
        cls = "table-region(not-located)"
    elif crosses:
        cls = "cross-chunk"
    elif quote and _ws_collapse(quote):
        cls = "not-in-canon"
    else:
        cls = "other"

    in_gold = False
    if gold_region is not None:
        in_gold = gold_region[0] <= cs < gold_region[1] or (
            gold_region[0] <= cbase < gold_region[1]
        )

    return {
        "cls": cls,
        "chunk_id": str(chunk["chunk_id"]),
        "chunk_char_start": cbase,
        "chunk_char_end": cend,
        "quote": quote,
        "model_local_start": local_start,
        "model_local_end": local_end,
        "canon_span_as_claimed": [cs, ce],
        "in_gold_region": in_gold,
        "entity_surface": raw_claim.get("entity_surface"),
        "attribute_surface": raw_claim.get("attribute_surface"),
        "value_raw": raw_claim.get("value_raw"),
        "value_type": raw_claim.get("value_type"),
        "crosses_chunk_end": crosses,
        "table_chunk": in_table_chunk,
        "table_here": table_here,
        # OI-162 discriminator (see above) — three model-independent booleans, on every record.
        "in_shown_chunk": in_shown_chunk,
        "in_canon": in_canon,
        "fabricated": fabricated,
        "near_canon_slice": near,
        "codepoint_diff": diff,
        "quote_codepoints": _codepoint_dump(quote),
    }


# ---------------------------------------------------------------------------------------
# grounding-failure recorder — transparent wrapper over the PRODUCTION _stage_claim
# ---------------------------------------------------------------------------------------


class GfailRecorder:
    """Patches km.claims.extract._stage_claim with a delegating recorder.

    The production function is called UNMODIFIED (same args, same return, same counter
    mutations) — the wrapper only observes the grounding_failures counter delta and, on a
    bump, records + classifies the failed raw claim. Across a multi-pass saturation run a
    fabricated claim fails EVERY pass, so a given failure can be recorded once per pass.
    Restore via __exit__ (always)."""

    def __init__(self, canon: str, gold_region: tuple | None):
        self.canon = canon
        self.gold_region = gold_region
        self.failures: list[dict] = []
        self._orig = None

    def __enter__(self):
        self._orig = X._stage_claim
        orig = self._orig
        rec = self

        def wrapper(
            raw_claim, chunk, canon_text, prev_text_end, *, reference_plane, counters, confs
        ):
            before = counters.get("grounding_failures", 0)
            result = orig(
                raw_claim,
                chunk,
                canon_text,
                prev_text_end,
                reference_plane=reference_plane,
                counters=counters,
                confs=confs,
            )
            if result is None and counters.get("grounding_failures", 0) > before:
                rec.failures.append(classify_gfail(rec.canon, chunk, raw_claim, rec.gold_region))
            return result

        X._stage_claim = wrapper
        return self

    def __exit__(self, *exc):
        X._stage_claim = self._orig
        return False


class PerPassCountersRecorder:
    """Patches ``km.claims.extract.extract_chunks`` with a delegating recorder (review C1+C2).

    ``prepare_extract``'s ``pass_runner`` calls the module-global ``extract_chunks`` once per
    executed pass (valid, or wholly json-invalid/truncated) and gets back that pass's
    BATCH-LEVEL doc counters. The wrapper calls the real function UNMODIFIED and appends a COPY
    of each pass's returned ``counters`` dict to :attr:`per_pass`. That list is the ONLY honest
    source for two headline per-arm counters:

      * ``repair_retries`` = Σ over ALL passes of ``counters['repair_retries']`` — batch-level,
        so it has NONE of the ×batch-size per-chunk replication (``extract.py:449-451,812``) and
        NONE of the last-valid-pass-only loss (``_merge_aux``, ``extract.py:1017``) that make the
        old per-chunk sum quantitatively meaningless.
      * ``truncation_failures`` = Σ over ALL passes (valid AND invalid) — so a pass in which
        every chunk truncated after bisect (excluded by ``_aggregate_doc_counters``'s
        ``valid_counters or invalid_counters``, ``extract.py:1039``) still contributes.

    An optional ``pass_probe`` dict is incremented (``pass_probe['i']`` = 1-based current pass)
    BEFORE delegating, so a smoke stub can inject a fault scoped to a specific pass ordinal.
    Restore via __exit__ (always).

    OI-144 delta: the wrapper ALSO deep-copies each pass's per-chunk ``payloads`` into
    :attr:`per_pass_payloads` and records the pass's wall-clock into :attr:`per_pass_timing`.
    That is the ONLY place per-chunk-per-PASS claims exist — ``prepare_extract`` returns the
    vote-counted UNION, and ``run_saturation`` discards an invalid pass's claims entirely — so
    without this capture the plan's ``chunk_pass`` record grain (and the scorer's within-arm
    noise floor over passes) is unreachable. Deep-copied because the union merge downstream
    mutates the aux dicts it is handed."""

    def __init__(self, pass_probe: dict | None = None):
        self.per_pass: list[dict] = []
        self.per_pass_payloads: list[dict] = []
        self.per_pass_timing: list[dict] = []
        self.pass_probe = pass_probe
        self._orig = None

    def __enter__(self):
        self._orig = X.extract_chunks
        orig = self._orig
        rec = self

        def wrapper(*args, **kwargs):
            if rec.pass_probe is not None:
                rec.pass_probe["i"] = rec.pass_probe.get("i", 0) + 1
            t0 = time.time()
            payloads, counters = orig(*args, **kwargs)
            t1 = time.time()
            rec.per_pass.append(dict(counters))  # copy — later passes must not mutate history
            rec.per_pass_payloads.append(
                {str(cid): copy.deepcopy(p) for cid, p in payloads.items()}
            )
            rec.per_pass_timing.append(
                {"started_at": t0, "finished_at": t1, "elapsed_s": round(t1 - t0, 3)}
            )
            return payloads, counters

        X.extract_chunks = wrapper
        return self

    def __exit__(self, *exc):
        X.extract_chunks = self._orig
        return False

    @property
    def repair_retries_sum(self) -> int:
        return sum(int(c.get("repair_retries", 0)) for c in self.per_pass)

    @property
    def truncation_failures_sum(self) -> int:
        return sum(int(c.get("truncation_failures", 0)) for c in self.per_pass)


class GenerateRecorder:
    """Patches the LLM instance's ``generate_verbose`` with a counting delegator (review C1/I1).

    This is the ONLY honest observation point for C1's laundering path (1): a bisect-recovered
    truncation ERASES the per-pass counter (``extract.py:439`` resets ``truncation_failures``),
    so the batch/pass counter can read 0 while a real failure occurred. The wrapper delegates
    UNMODIFIED and counts, visible regardless of any downstream bisect recovery, TWO DISTINCT
    truncation-class signals:

      * ``truncation_events`` — every call whose RETURNED tuple had ``finish_reason=='length'``
        (output cut mid-object) or ``stop_reason=='repetition_detected'`` (degenerate-loop
        abort). An OUTPUT-truncation class.
      * ``context_overflow_events`` — every call that RAISED a context-overflow HTTP 400
        (``X._is_context_overflow_400``). ``_generate_or_none`` (``extract.py:331-335``) handles
        this on the EXCEPTION path — it never returns a tuple — so the tuple-only signal above
        is BLIND to it (review I-1). This is an INPUT-sizing / bisect trigger (the prompt+budget
        overflowed the window), NOT an output truncation, so it is kept SEPARATE — but both are
        surfaced for the §7(d) "zero truncation/JSON failures" read (design §10:
        ``context_overflow_events > 0`` means an arm needed sub-batch sizing, e.g. v3-agg's
        longer prompt+output pushing a batch past the context ceiling). The exception is
        re-raised UNCHANGED so the production bisect path is unaffected.

    Patches the bound method on the ``llm`` INSTANCE (both ``SmokeLLM`` and the real
    ``LLMClient`` define ``generate_verbose`` on the class, never the instance), restoring the
    class method on exit."""

    def __init__(self, llm: object):
        self.llm = llm
        self.calls = 0
        self.truncation_events = 0
        self.context_overflow_events = 0
        #: A8 D2 report-only item (design §8, round-1 MAJOR-5): the per-call ``finish_reason``
        #: DISTRIBUTION, not just the ``length`` count `truncation_events` folds into one
        #: number with ``repetition_detected``. Both raw vocabularies are kept separate and
        #: unmapped — the emitter never double-maps (D-IMPL-262).
        self.finish_reasons: Counter = Counter()
        self.stop_reasons: Counter = Counter()
        self._had_instance_attr = False
        self._orig = None

    def __enter__(self):
        self._had_instance_attr = "generate_verbose" in vars(self.llm)
        self._orig = self.llm.generate_verbose
        orig = self._orig
        rec = self

        def wrapper(*args, **kwargs):
            rec.calls += 1
            try:
                result = orig(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                # I-1: a context-overflow 400 is handled by _generate_or_none on the EXCEPTION
                # path (never returned), so it would slip past the tuple inspection below and
                # get erased by bisect recovery. Count it as a DISTINCT signal, then re-raise
                # UNCHANGED so production bisecting is untouched.
                if X._is_context_overflow_400(exc):
                    rec.context_overflow_events += 1
                raise
            _raw, finish_reason, stop_reason = result
            rec.finish_reasons[str(finish_reason)] += 1
            if stop_reason is not None:
                rec.stop_reasons[str(stop_reason)] += 1
            if finish_reason == "length" or stop_reason == "repetition_detected":
                rec.truncation_events += 1
            return result

        self.llm.generate_verbose = wrapper
        return self

    def __exit__(self, *exc):
        if self._had_instance_attr:
            self.llm.generate_verbose = self._orig
        else:
            del self.llm.generate_verbose
        return False


class BatchPlanRecorder:
    """Patches ``km.claims.extract._plan_batches`` to record batches-per-pass (review M3).

    ``_plan_batches`` runs once per pass inside ``extract_chunks``; its batch count is
    arm-dependent (a longer v3 prompt raises ``head_est`` and can change packing), so recording
    ``len(batches)`` per call gives the real per-pass batch count in RUN mode too (previously
    only a smoke-mode estimate). Delegates UNMODIFIED. Restore via __exit__ (always)."""

    def __init__(self):
        self.batches_per_pass: list[int] = []
        self._orig = None

    def __enter__(self):
        self._orig = X._plan_batches
        orig = self._orig
        rec = self

        def wrapper(*args, **kwargs):
            batches, overflow = orig(*args, **kwargs)
            rec.batches_per_pass.append(len(batches))
            return batches, overflow

        X._plan_batches = wrapper
        return self

    def __exit__(self, *exc):
        X._plan_batches = self._orig
        return False


# ---------------------------------------------------------------------------------------
# DELTA 2 + DELTA 4 — concurrency / endpoint round-robin / request-shape assertion
# ---------------------------------------------------------------------------------------


# DriverBudget (the duck-typed EndpointBudget stand-in that set delta 2's width) is RETIRED
# with the budgets themselves — OI-102 task 10: ``prepare_extract`` takes no budget and reads
# the module-global ``km.claims.extract.EXTRACT_FANOUT_K`` inside its per-pass runner.
# :func:`driver_fanout_width` is the replacement, and it is the SAME mechanism this driver
# already uses for the arm swap (patch the module object, restore on exit).


@contextlib.contextmanager
def driver_fanout_width(k: int):
    """Patch ``km.claims.extract.EXTRACT_FANOUT_K`` to ``k`` for this invocation.

    WHY a patch and not a parameter: production has no width knob any more (admission belongs
    to the km-dispatch proxy), so the width is a module constant read as a global inside
    ``prepare_extract.pass_runner``. An A/B still needs width to be a CONTROLLED variable —
    the conc-1 arm is the deterministic baseline every D-IMPL-191 offline comparison rests on,
    and it cannot be produced at the proxy.

    The alternative considered and rejected was "accept only the production width": with one
    pinned endpoint and :data:`HOST_STREAM_CAP` permits, 16 fan-out threads would realize a
    width of 8 while the manifest recorded 16 — precisely the uncontrolled-variable
    dishonesty this flag exists to prevent, plus the loss of conc-1 entirely.

    Restores the original on exit so a driver run cannot leak a width into anything else in
    the process (the eval suites import this module).
    """
    original = X.EXTRACT_FANOUT_K
    X.EXTRACT_FANOUT_K = int(k)
    try:
        yield int(k)
    finally:
        X.EXTRACT_FANOUT_K = original


#: Chunk ids in a rendered extractor user message (``prompt.render_extractor_call``), used to
#: attribute a generation's endpoint back to the chunks it carried.
_CHUNK_ID_RE = re.compile(r'<chunk id="([0-9a-fA-F-]{36})"')


def check_arm_scope_shape(arm: str, schema: dict) -> None:
    """Per-arm request-schema expectation on the claim SCOPE node (plan §2 D1 item 4).

    Asserts the ENFORCING keys, never a dangling marker like ``$defs/scopeKey`` (plan review
    round-3 finding 4: the marker would survive a dropped constraint). A config-injection
    regression can therefore never silently run an unconstrained arm (OI-148 class) — nor a
    constrained baseline:

      * ``v1.1`` / ``v1.1-force``: ``scope["additionalProperties"] is False`` AND
        ``set(scope["properties"]) == set(SCOPE_KEYS)`` AND ``scope["maxProperties"] == 3``
        (Fable review finding 5: maxProperties is an ENFORCING key — probe leg (c) measured
        it honored — and a dropped/drifted value silently changes the arm's grammar);
      * ``v1.1-force`` additionally: ``scope["minProperties"] == 1``;
      * ``v1.1`` (and the unconstrained arms): ``minProperties`` must be ABSENT — A2's
        forced-presence leaking into another arm is the same silent-swap class;
      * ``v1`` / ``v1-scope``: ``scope["additionalProperties"] is True`` (the base schema's
        explicit value — the production baseline is deliberately unconstrained), and
        neither ``minProperties`` nor ``maxProperties`` may be present.

    Raises ``RuntimeError`` (propagates like the delta-4 checks: ``_generate_or_none``
    swallows only context-overflow 400s).
    """

    def fail(msg: str) -> None:
        raise RuntimeError(f"REQUEST-SHAPE FAILURE (arm-scope, arm={arm!r}): {msg}")

    try:
        scope = schema["$defs"]["claim"]["properties"]["scope"]
    except (KeyError, TypeError):
        fail("served schema has no $defs/claim/properties/scope node")
        return  # unreachable; keeps type-checkers honest
    if arm in ("v1.1", V11_FORCE_ARM, "v1.2"):
        if scope.get("additionalProperties") is not False:
            fail(
                f"scope.additionalProperties is {scope.get('additionalProperties')!r}, "
                "expected False — the constrained (World G) variant is not being served"
            )
        got_keys = set(scope.get("properties") or {})
        if got_keys != set(SCOPE_KEYS):
            fail(
                f"scope.properties != SCOPE_KEYS: missing={sorted(set(SCOPE_KEYS) - got_keys)} "
                f"unexpected={sorted(got_keys - set(SCOPE_KEYS))}"
            )
        if scope.get("maxProperties") != 3:
            fail(
                f"scope.maxProperties is {scope.get('maxProperties')!r}, expected 3 — an "
                "enforcing key of the constrained variant (probe leg (c)); dropped or "
                "drifted, the arm's grammar silently changes (finding 5)"
            )
        if arm == V11_FORCE_ARM:
            if scope.get("minProperties") != 1:
                fail(
                    f"scope.minProperties is {scope.get('minProperties')!r}, expected 1 — "
                    "the A2 forced-presence variant (use_a2_schema) is not being served"
                )
        elif "minProperties" in scope:
            fail(
                f"scope carries minProperties={scope['minProperties']!r} — A2's "
                "forced-presence variant leaked into the A1 arm"
            )
    else:
        if scope.get("additionalProperties") is not True:
            fail(
                f"scope.additionalProperties is {scope.get('additionalProperties')!r}, "
                "expected True — the BASELINE arm was served a constrained schema"
            )
        if "minProperties" in scope:
            fail(f"baseline scope carries minProperties={scope['minProperties']!r}")
        if "maxProperties" in scope:
            fail(
                f"baseline scope carries maxProperties={scope['maxProperties']!r} — a "
                "constrained-variant key on the deliberately unconstrained baseline"
            )


def endpoint_override_refusal(endpoint: str, endpoints: list[str]) -> str | None:
    """``--endpoint``'s refusal reason, or None when the override is legal.

    A FUNCTION rather than three lines inside `main`, so the branch can be EXECUTED by a test:
    in `main` it sits after the DSN guard and the document load, where no unit test reaches it,
    and an unexecuted refusal is a refusal nobody has seen work (round-1 F2).

    OI-434 (2026-09-20): the commonest way to get here is reproducing a FROZEN arm whose pin
    names ``km-extract-2``, retired with the owner's re-serve. The message NAMES that case,
    because the one thing that must not happen is the leg running on the surviving engine
    instead — a substituted endpoint silently breaks the endpoint control (OI-69) the pin
    exists to hold, and `t4_score.py`'s exit-2 cross-arm pin check would then be comparing two
    arms that never ran on one engine.
    """
    if endpoint in endpoints:
        return None
    from extract_engines import retired_note

    note = retired_note(endpoint)
    return f"--endpoint {endpoint!r} not in [extraction].endpoints {list(endpoints)}" + (
        f". {note}" if note else ""
    )


def pin_endpoint(key: str, endpoints: list[str]) -> str:
    """Deterministically assign ONE endpoint to a document from an OPAQUE key (review M1, OI-319).

    Production pins an endpoint per WORKER PROCESS
    (``worker_plan.endpoint_for_instance``) and a document is extracted by one process, so
    **every pass of a given doc's walk baseline came from a single endpoint**. E4 measured
    cross-endpoint single-pass Jaccard at 0.180 against within-endpoint 0.036 — an order of
    magnitude more disagreement — so a per-REQUEST round-robin would inject cross-endpoint
    variance into every document, depressing G0's per-doc match rate against those
    single-endpoint baselines and inflating the within-arm noise floor for free. Pin instead.

    The pin is a stable hash of ``key``, so the doc set splits deterministically and evenly-ish
    across the endpoints, the SAME way for every replicate and every arm. That is what makes
    arm-to-arm and replicate-to-replicate comparisons endpoint-controlled rather than
    endpoint-confounded. The chosen endpoint and the mechanism are recorded in the manifest.

    **OI-319, route (a) — ``key`` is the document's CONTENT sha256, never its ``doc_id``.**
    A throwaway comparison database mints FRESH ``doc_id``s, so a ``doc_id``-derived pin is a
    function of a value that changes with the database: at the A8 D2 window **10 of 21 shared
    documents landed on the opposite engine from the frozen `v1` arm**, violating the S59 design's
    binding rule that both arms of a document run on the SAME engine (the OI-69 control, because
    byte-parity across the two extract endpoints is an invalid gate). ``eval/tools/t4_score.py``
    caught it and REFUSED at exit 2 — that refusal is the non-model mechanism and it stays.

    ``key`` is deliberately OPAQUE (a plain ``str``): every consumer — this driver and the two
    campaign runners that partition lanes — passes the SAME content key, so a lane label can never
    disagree with the engine the driver actually uses.
    ``sha256`` is used rather than :func:`hash`, which is PYTHONHASHSEED-salted and would differ
    between replicate processes.

    ⚠ Route (a) does NOT retro-fit a frozen arm: every arm already on record (session-59 ``v1``,
    session-76/77 D2) was pinned by ``doc_id``, and those pins are reproduced only with
    ``--endpoint`` from ``scripts/a8/v1_endpoint_pins.py``.
    """
    digest = hashlib.sha256(str(key).encode("utf-8")).hexdigest()
    return endpoints[int(digest[:8], 16) % len(endpoints)]


class EndpointRouter:
    """Patches the LLM instance's ``generate_verbose`` to (a) PIN the endpoint, (b) hold each
    endpoint under :data:`HOST_STREAM_CAP` in-flight streams, (c) ASSERT the production
    request shape, and (d) attribute endpoints to chunks. Deltas 2 + 4.

    **(a) Pinning (delta 2, review M1).** ``pinned`` is the ONE endpoint every generation of
    this invocation is sent to — see :func:`pin_endpoint` for why per-request round-robin was
    wrong. ``model=`` is overridden with it (``_generate_batch`` otherwise passes the
    process-wide ``ext["endpoint"]``, which is whatever ``KM_EXTRACT_ENDPOINT`` / the toml
    default resolved to and is NOT the A/B's assignment). Concurrency then parallelizes
    WITHIN this doc on its pinned endpoint, and ACROSS docs by running several driver
    processes whose docs hash to different endpoints. The endpoint rides into every
    ``chunk_pass`` record so the scorer can verify what actually served each pass.

    **(b) Cap (delta 2).** One ``threading.Semaphore(HOST_STREAM_CAP)`` per endpoint,
    acquired around the delegated call. With ``--concurrency`` ceilinged at
    :data:`HOST_STREAM_CAP` at startup (one process now uses ONE host) this should never
    block; it is the structural backstop (bisection can fire extra sequential requests inside
    one fan-out slot, and a future caller might raise the width without re-reading the rule).
    Blocked acquisitions are counted (``waits``) so a silent throttle shows up in the manifest
    rather than as unexplained wall-clock. ⚠ It is PER-PROCESS: N concurrent driver processes
    pinned to the same endpoint can still exceed 8/host, so the orchestrator must keep the
    per-endpoint sum of ``--concurrency`` at or under 8 (manifest ``host_coresidency_note``).

    **(c) Request-shape assertion (delta 4).** Every call must carry
    ``extra_body["cache"] == {"no-cache": True}`` (OI-57 — the gateway replays byte-identical
    requests, which has silently invalidated measurements twice) AND
    ``extra_body["response_format"]`` as a ``json_schema`` with ``strict: true`` and a
    non-empty schema (D-IMPL-115 constrained decoding — a v1-scope measured unconstrained is
    not representative, and per OI-153 ``response_format`` is IN the LiteLLM cache key while
    ``extra_body`` is not, so dropping it silently re-enables cache hits too). Either missing
    raises ``RuntimeError``, which propagates: ``_generate_or_none`` swallows only
    context-overflow 400s. ``assert_shape=False`` disables ONLY for a deliberate
    negative-control smoke; the run manifest records which.

    Patches the bound method on the ``llm`` INSTANCE (as :class:`GenerateRecorder` does),
    restoring on exit. Enter this BEFORE ``GenerateRecorder`` so the recorder observes the
    routed call (LIFO restore keeps both correct)."""

    def __init__(
        self,
        llm: object,
        endpoints: list[str],
        pinned: str,
        *,
        assert_shape: bool = True,
        pass_probe: dict | None = None,
        verbose: bool = True,
        arm: str | None = None,
    ):
        if not endpoints:
            raise ValueError("EndpointRouter needs at least one endpoint")
        if pinned not in endpoints:
            raise ValueError(f"pinned endpoint {pinned!r} not in {endpoints}")
        self.llm = llm
        self.endpoints = list(endpoints)
        self.pinned = pinned
        self.assert_shape = assert_shape
        #: session-28 D1 item 4: when set, every request's served schema must carry THIS
        #: arm's ENFORCING scope keys (see :func:`check_arm_scope_shape`). ``None`` keeps
        #: the pre-session-28 semantics (selftest base cases, external constructions).
        self.arm = arm
        self.pass_probe = pass_probe
        self.verbose = verbose
        self.calls = 0
        self.shape_ok = 0
        self.waits = 0
        self.by_endpoint: Counter = Counter()
        #: (1-based pass ordinal, chunk_id) -> ordered endpoints that served it
        self.chunk_endpoints: dict[tuple[int, str], list[str]] = {}
        self._sem = {e: threading.Semaphore(HOST_STREAM_CAP) for e in self.endpoints}
        self._lock = threading.Lock()
        self._had_instance_attr = False
        self._orig = None

    # -- delta 4 ---------------------------------------------------------------------
    def check_shape(self, extra_body: dict | None) -> None:
        """Raise unless BOTH the OI-57 cache-bust and the D-IMPL-115 ``response_format``
        (json_schema, strict) are present. Called on every outgoing generation."""
        if not self.assert_shape:
            return
        if not isinstance(extra_body, dict):
            raise RuntimeError(
                f"REQUEST-SHAPE FAILURE: extra_body is {type(extra_body).__name__}, not a dict "
                "— neither the OI-57 cache-bust nor response_format can be present"
            )
        cache = extra_body.get("cache")
        if cache != {"no-cache": True}:
            raise RuntimeError(
                f"REQUEST-SHAPE FAILURE (OI-57): extra_body['cache'] is {cache!r}, expected "
                "{'no-cache': True}. A cached measurement is not a measurement."
            )
        rf = extra_body.get("response_format")
        if not isinstance(rf, dict) or rf.get("type") != "json_schema":
            raise RuntimeError(
                f"REQUEST-SHAPE FAILURE (D-IMPL-115): extra_body['response_format'] is {rf!r}, "
                "expected {'type': 'json_schema', ...}. Is [extraction].guided_json_enabled "
                "true in the EFFECTIVE config (km.config overlay included)?"
            )
        js = rf.get("json_schema")
        if not isinstance(js, dict) or js.get("strict") is not True or not js.get("schema"):
            raise RuntimeError(
                "REQUEST-SHAPE FAILURE (D-IMPL-115): response_format.json_schema must carry "
                f"strict=True and a non-empty schema; got strict={(js or {}).get('strict')!r} "
                f"schema_keys={sorted((js or {}).get('schema') or {})[:5]}"
            )
        # session-28 D1 item 4: the served schema's scope node must match THIS arm.
        if self.arm is not None:
            check_arm_scope_shape(self.arm, js["schema"])

    def __enter__(self):
        self._had_instance_attr = "generate_verbose" in vars(self.llm)
        self._orig = self.llm.generate_verbose
        orig = self._orig
        rec = self

        def wrapper(messages, *, model, **kwargs):
            rec.check_shape(kwargs.get("extra_body"))
            endpoint = rec.pinned  # M1: pinned per (doc, invocation), never round-robined
            with rec._lock:
                rec.calls += 1
                rec.shape_ok += 1 if rec.assert_shape else 0
                rec.by_endpoint[endpoint] += 1
                call_no = rec.calls
            pass_i = rec.pass_probe.get("i", 1) if rec.pass_probe is not None else 1
            blob = "\n".join(m.get("content", "") for m in messages)
            cids = _CHUNK_ID_RE.findall(blob)
            with rec._lock:
                for cid in cids:
                    rec.chunk_endpoints.setdefault((pass_i, cid), []).append(endpoint)
            sem = rec._sem[endpoint]
            if not sem.acquire(blocking=False):
                with rec._lock:
                    rec.waits += 1
                sem.acquire()
            t0 = time.time()
            try:
                # `model` is REPLACED: _generate_batch passes ext["endpoint"] (one value for
                # the whole process); the round-robin is the point of this wrapper.
                return orig(messages, model=endpoint, **kwargs)
            finally:
                sem.release()
                if rec.verbose:
                    print(
                        f"\n  [req {call_no:04d}] pass={pass_i} endpoint={endpoint} "
                        f"chunks={len(cids)} shape_ok={rec.assert_shape} "
                        f"was_model={model} {time.time() - t0:.1f}s",
                        flush=True,
                    )

        self.llm.generate_verbose = wrapper
        return self

    def __exit__(self, *exc):
        if self._had_instance_attr:
            self.llm.generate_verbose = self._orig
        else:
            del self.llm.generate_verbose
        return False

    def endpoints_for(self, pass_i: int, chunk_id: str) -> list[str]:
        return list(self.chunk_endpoints.get((pass_i, str(chunk_id)), []))


# ---------------------------------------------------------------------------------------
# smoke-mode LLM stub (NO endpoint) — canned schema-valid envelope through the real chain
# ---------------------------------------------------------------------------------------


class _SmokeOverflowResponse:
    """Minimal stand-in for the ``exc.response`` that ``X._is_context_overflow_400`` inspects:
    a 400 whose body carries vLLM's "maximum context length" wording (review I-1 fault)."""

    status_code = 400
    text = (
        "This model's maximum context length is 8192 tokens. "
        "However, your request asked for more — reduce the input or max_tokens."
    )


class _SmokeContextOverflow400(Exception):
    """A synthetic context-overflow 400: exactly what ``_generate_or_none`` catches + bisects on
    (``exc.response.status_code == 400`` + a matching body). Used only by the 'overflow' smoke
    fault to prove ``GenerateRecorder.context_overflow_events`` moves 0->>0 (review I-1)."""

    def __init__(self):
        super().__init__("synthetic context-window overflow (smoke fault)")
        self.response = _SmokeOverflowResponse()


class SmokeLLM:
    """Stands in for km.common.llm.LLMClient in smoke mode.

    Returns a schema-valid extractor envelope for every batch of every pass. For the doc's
    FIRST in-gold chunk it fabricates three claims that exercise the full production staging
    chain: (1) verbatim quote + exact offsets -> grounds (survivor); (2) whitespace-mangled
    quote of a real span -> offset-recovers then grounds; (3) a quote absent from canon ->
    FAILS grounding (gfail capture path). Every other chunk gets a valid zero-claim
    extraction. The stub is phase-agnostic, so across passes the same claims converge (the
    saturation store dedups them) while the gfail recorder fires once per pass."""

    def __init__(
        self,
        chunks: list,
        gold_region: tuple | None,
        *,
        fault: str | None = None,
        pass_probe: dict | None = None,
    ):
        self.calls = 0
        self.models_seen: set[str] = set()
        self.text_by_id = {str(c.chunk_id): c.text for c in chunks}
        if gold_region is not None:
            target = next(
                (c for c in chunks if gold_region[0] <= c.char_start < gold_region[1]), chunks[0]
            )
        else:
            target = chunks[0]
        self.target_id = str(target.chunk_id)
        self.expected_grounded, self.expected_gfail = 0, 0
        self._target_claims = self._build_target_claims(target.text)
        # --- non-vacuity fault injection (proves the new guards MOVE; review C1/C2/I2) -------
        #   'truncate' : first non-repair generation returns finish_reason=='length'
        #                (→ _generate_or_none bumps + the caller BISECTS, erasing the per-pass
        #                 truncation counter — yet GenerateRecorder still counts the event).
        #   'overflow' : first non-repair generation RAISES a context-overflow 400
        #                (→ _generate_or_none handles it on the EXCEPTION path + the caller
        #                 BISECTS — the tuple-only truncation signal is BLIND to it, yet
        #                 GenerateRecorder.context_overflow_events still counts the event; I-1).
        #   'repair'   : first non-repair generation returns a COMPLETE-but-malformed envelope
        #                (finish_reason 'stop') → repair-once path bumps repair_retries; the
        #                repair call returns valid JSON.
        #   'invalid'  : on pass 1 EVERY generation (first AND repair) returns unparseable JSON →
        #                no chunk parses → run_saturation records a wholly json-invalid pass
        #                (invalid_reason 'json_failure'), retries, pass 2 is clean (surfaced by
        #                passes_executed / invalid_passes / invalid_reasons). Re-expressed in
        #                session 123 (plan citefail R1): the old CFR==1.0 'cfr_ceiling' invalid
        #                pass no longer exists — R-122-13 keeps a JSON-valid pass at any rate.
        self.fault = fault
        self.pass_probe = pass_probe
        self._truncate_pending = fault == "truncate"
        self._overflow_pending = fault == "overflow"
        self._repair_pending = fault == "repair"

    def _claim(self, quote: str, start: int, end: int, attr: str) -> dict:
        return {
            "entity_surface": "SMOKE-ENTITY",
            "attribute_surface": attr,
            "attribute_hint": "new",
            "value_type": "text",
            "value_raw": quote[:60],
            "value_norm": None,
            "modality": "specification",
            "polarity": "affirms",
            "scope": {},
            "source_confidence": "asserted",
            "extraction_conf": 0.9,
            "span": {"quote": quote, "char_start": start, "char_end": end},
        }

    def _build_target_claims(self, text: str) -> list[dict]:
        claims = []
        # 1. verbatim slice, exact offsets — grounds with no recovery.
        s = 0
        e = min(80, len(text))
        claims.append(self._claim(text[s:e], s, e, "smoke-verbatim"))
        self.expected_grounded += 1
        # 2. ws-mangled quote of a real span containing a newline — exercises
        #    _ws_insensitive_locate recovery; grounds with quote replaced by the slice.
        nl = text.find("\n", 10)
        if 10 < nl < len(text) - 40:
            span = text[nl - 10 : nl + 40]
            mangled = " ".join(span.split())
            if mangled and mangled != span:
                claims.append(self._claim(mangled, 0, len(mangled), "smoke-ws-recovered"))
                self.expected_grounded += 1
        # 3. fabricated quote — absent from canon; must be dropped + captured as gfail.
        claims.append(
            self._claim("SMOKE-FABRICATED никогда не в каноне 0xDEADBEEF", 5, 15, "smoke-gfail")
        )
        self.expected_gfail += 1
        return claims

    def _envelope(self, blob: str) -> dict:
        """Build a schema-valid envelope for whichever chunk ids appear in ``blob`` (the joined
        message text — a repair call keeps the original user message with the ``<chunk id=...>``
        tags, so scanning ALL messages locates them for both first and repair calls)."""
        env: dict = {"chunks": {}}
        for cid in self.text_by_id:
            if f'<chunk id="{cid}"' in blob:
                if cid == self.target_id:
                    claims = self._target_claims
                else:
                    claims = []
                env["chunks"][cid] = {"entities": [], "relations": [], "claims": claims}
        return env

    def generate_verbose(
        self,
        messages,
        *,
        model,
        max_tokens,
        temperature,
        extra_body=None,
        read_timeout_s=None,
        max_retry_tokens=None,  # added post-session-10 by _generate_batch (D-IMPL-13 cap)
    ):
        self.calls += 1
        self.models_seen.add(model)
        is_repair = any(m.get("role") == "assistant" for m in messages)
        blob = "\n".join(m.get("content", "") for m in messages)
        pass_i = self.pass_probe.get("i", 1) if self.pass_probe is not None else 1

        # --- fault injection (one-shot / pass-scoped; see __init__) ----------------------
        if self._truncate_pending and not is_repair:
            self._truncate_pending = False
            return "", "length", None  # truncated generation — bisect erases the batch counter
        if self._overflow_pending and not is_repair:
            self._overflow_pending = False
            # RAISES (never returns a tuple) — _generate_or_none catches it as a context-overflow
            # 400, bumps truncation_failures + bisects. The tuple-only path is blind; only
            # GenerateRecorder's except-arm sees it (review I-1).
            raise _SmokeContextOverflow400()
        if self._repair_pending and not is_repair:
            self._repair_pending = False
            return "{ this envelope is not valid json", "stop", None  # complete → repair-once
        if self.fault == "invalid" and pass_i == 1:
            # every call of pass 1 (first and repair) is unparseable → a wholly json-invalid pass
            return "{ smoke: pass 1 is not valid json", "stop", None

        env = self._envelope(blob)
        return json.dumps(env, ensure_ascii=False), "stop", None


# ---------------------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------------------


def resolve_doc_id(doc_arg: str | None) -> tuple[uuid.UUID, bool]:
    """Return (doc_id, is_gost). ``None`` -> default GOST. An alias resolves via DOC_ALIASES;
    otherwise the value must parse as a raw doc_id UUID."""
    if doc_arg is None:
        return GOST_DOC_ID, True
    if doc_arg in DOC_ALIASES:
        did = DOC_ALIASES[doc_arg]
        return did, did == GOST_DOC_ID
    try:
        did = uuid.UUID(doc_arg)
    except ValueError:
        die(f"--doc {doc_arg!r} is neither a known alias {sorted(DOC_ALIASES)} nor a UUID")
    return did, did == GOST_DOC_ID


def build_context(mode: str, passes: int, concurrency: int = 1, arm: str | None = None):
    """Production-faithful config + context (mirrors `km worker`'s construction).

    Config deltas vs the worker: ``passes_min == passes_max == <passes>`` (the A/B pass
    count). Delta 2 no longer travels through config: ``[extraction].fanout_k_max`` is gone,
    and the width is applied by :func:`driver_fanout_width` patching
    ``km.claims.extract.EXTRACT_FANOUT_K`` around the run. Phase is NOT pinned:
    ``run_saturation`` rotates batch composition across passes, the only diversity source at
    conc-1.

    Session-28 D1: when ``arm`` is given, :data:`ARM_EXTRACTION_FLAGS`\\ [arm] is applied
    onto the deep-copied ``toml["extraction"]`` — the ONLY mutation point (no km.toml edit,
    no ``km.config`` write, no worker exposure); recorded in the manifest next to
    ``config_source``. An arm missing from the registry is a KeyError, deliberately loud."""
    from km.common.config import driver_dsn

    cfg = load_config()
    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    # M5: enforce no-writes structurally — the txn is READ ONLY at the PG level, so an
    # accidental write raises instead of silently committing.
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        eff_toml = effective_config(conn, cfg.toml)

    toml = copy.deepcopy(eff_toml)
    toml.setdefault("extraction", {})
    toml["extraction"]["passes_min"] = passes
    toml["extraction"]["passes_max"] = passes
    # `concurrency` is recorded here but APPLIED elsewhere: the [extraction].fanout_k_max
    # override this used to write is gone with the key (OI-102 task 10), so main() wraps the
    # run in driver_fanout_width(args.concurrency) instead.
    if arm is not None:
        toml["extraction"].update(ARM_EXTRACTION_FLAGS[arm])

    run_cfg = dataclasses.replace(cfg, toml=toml)
    hb_state = {"n": 0}

    def heartbeat():
        hb_state["n"] += 1
        print(".", end="", flush=True)

    if mode == "run":
        from km.common.llm import LLMClient

        llm = LLMClient(run_cfg)
    else:
        llm = None  # bound to SmokeLLM after chunks are loaded

    ctx = StageContext(
        config=run_cfg,
        llm=llm,
        derived_dir=Path(cfg.paths["derived"]),
        raw_dir=Path(cfg.paths["raw"]),
        heartbeat=heartbeat,
    )
    return engine, ctx, hb_state


def load_doc_and_canon(engine, ctx, doc_id: uuid.UUID, is_gost: bool, only_chunks=None):
    """(i) persisted chunks via the PRODUCTION loader; (iii) canon byte gate.

    GOST: assert the pinned sha AND byte-identity to the oi77 clean-canon reference (gold
    offsets depend on it). Non-GOST: no pinned reference — record the self-consistent
    persisted-canon sha only (claim-count only, no gold).

    DELTA 3: ``only_chunks`` rides in the synthetic job's payload exactly as ``reextract``
    sends it; ``load_extract_doc`` (``extract.py:2179``) already restricts the chunk SELECT to
    ``chunk_id = ANY(:only)``. Nothing else in the pipeline needs to know. ``prepare_extract``
    also echoes it back on ``ExtractPrep.only_chunks``."""
    payload: dict = {"only_chunks": [str(c) for c in only_chunks]} if only_chunks else {}
    job = Job(job_id=0, stage="extract", doc_id=doc_id, payload=payload, attempts=0, priority=5)
    with engine.connect().execution_options(postgresql_readonly=True) as conn:  # M5: PG READ ONLY
        doc = load_extract_doc(conn, job, ctx.config)
    if doc is None:
        die("load_extract_doc returned None — doc ineligible or zero eligible chunks")
    # REVIEW-OI1250-FA-fold f-2: with [extraction].overlap_admit on, production's reader hands the admission the STORE's
    # staged rows (ExtractDoc.stored_by_chunk, OI-1250 F-A m-2); an ARM measures its own extraction, so a chunk that
    # fails every pass of the arm must not lend the arm the store's earlier row. Dropped: a fresh-ingest kept set, as the
    # LEGR replay from frozen bytes has (a --only-chunks arm still compares with the untouched chunks: stored_claims).
    # (getattr: a stub reader in a test may hand back a bare namespace)
    if getattr(doc, "stored_by_chunk", None):
        print(
            f"arm kept set: {len(doc.stored_by_chunk)} staged row(s) of the store left out (fresh-ingest)",
            flush=True,
        )
        doc = dataclasses.replace(doc, stored_by_chunk={})

    canon_txt, _ = canon_paths(ctx.derived_dir, doc.sha256)  # exact handler.prepare path
    if not canon_txt.exists():
        die(f"persisted canon not found: {canon_txt}")
    canon_bytes = canon_txt.read_bytes()
    got_sha = hashlib.sha256(canon_bytes).hexdigest()
    byte_identical = None
    # GOST identity is CONTENT-keyed, not UUID-keyed: doc_ids change on every dev reset
    # (the session-9 pinned UUID went stale exactly that way — campaign-runner finding,
    # 2026-07-28), but the pinned canon sha survives re-ingest byte-for-byte. A doc whose
    # persisted canon matches the pin IS the gold-backed GOST doc, whatever its UUID.
    if not is_gost and got_sha == GOST_CANON_SHA256:
        is_gost = True
        print(
            "GOST reference detected by canon sha (UUID-independent) — gold gates active",
            flush=True,
        )
    if is_gost:
        if got_sha != GOST_CANON_SHA256:
            die(f"canon sha drift: persisted {got_sha} != pinned {GOST_CANON_SHA256}")
        ref_bytes = GOST_REF_CANON.read_bytes()
        byte_identical = canon_bytes == ref_bytes
        if not byte_identical:
            die(f"persisted canon NOT byte-identical to {GOST_REF_CANON} — re-map gold offsets")
        print(
            f"canon OK: {len(canon_bytes)} bytes, sha256={got_sha[:16]}… byte-identical to oi77 ref",
            flush=True,
        )
    else:
        print(
            f"canon OK (non-GOST, no gold): {len(canon_bytes)} bytes, sha256={got_sha[:16]}…",
            flush=True,
        )
    canon_text = canon_bytes.decode("utf-8")
    return doc, canon_text, job, got_sha, byte_identical, is_gost


def _sum_repair_retries_perchunk_replicated(prep: ExtractPrep) -> int:
    """DIAGNOSTIC-ONLY: the OLD per-chunk sum of ``repair_retries``. It is NOT the honest total
    (review C2) — ``_extract_batch_bisecting`` replicates a batch's repair count onto EVERY
    chunk in the batch (``extract.py:449-451``, up to ×batch_size inflation) and ``_merge_aux``
    keeps only the LAST valid pass's per-chunk counters (``extract.py:1017``, earlier-pass
    repairs vanish). Kept in the manifest, explicitly labelled, only so the honest per-pass sum
    can be compared against it. The headline ``repair_retries`` uses the per-pass recorder."""
    return sum(int(p.get("counters", {}).get("repair_retries", 0)) for p in prep.payloads.values())


def build_chunk_pass_records(prep: ExtractPrep, meta: dict, stamp: dict, chunk_by_id: dict):
    """One record per chunk per EXECUTED pass — the plan's ``chunk_pass`` grain.

    Sources, and why each is the honest one:

    * ``claims`` / per-chunk ``citation_checks`` come from
      :attr:`PerPassCountersRecorder.per_pass_payloads` — the raw ``extract_chunks`` return
      for THAT pass. ``prep.payloads`` is the converged union and ``run_saturation`` throws an
      invalid pass's claims away, so neither can supply per-pass claims.
    * ``json_valid`` / ``truncation`` / ``salvage`` are that pass's BATCH-level counters
      (``per_pass_counters``). They have no per-chunk grain in production — a truncation is a
      property of the batch — so they are stamped identically on every chunk of the pass and
      labelled as such here rather than silently implying a per-chunk measurement.
    * ``endpoint`` is attributed by :class:`EndpointRouter` from the chunk ids present in each
      request's rendered message. Bisection/repair can send one chunk to more than one
      request, hence ``endpoints_seen``.
    * ``phase`` / ``invalid_pass`` join by executed-pass ordinal to ``prep.pass_records``
      (``pass_no`` is 1-based over ALL executed passes — the same ordering
      ``PerPassCountersRecorder`` observes, since both hang off the one ``pass_runner`` call).
    """
    by_pass_no = {int(pr.pass_no): pr for pr in prep.pass_records}
    per_pass_payloads = meta["per_pass_payloads"]
    per_pass_counters = meta["per_pass_counters"]
    per_pass_timing = meta["per_pass_timing"]
    router_endpoints = meta.get("chunk_endpoints") or {}

    records = []
    for idx, payloads in enumerate(per_pass_payloads):
        pass_no = idx + 1
        pr = by_pass_no.get(pass_no)
        counters = per_pass_counters[idx] if idx < len(per_pass_counters) else {}
        timing = per_pass_timing[idx] if idx < len(per_pass_timing) else {}
        for cid, payload in sorted(
            payloads.items(), key=lambda kv: chunk_by_id[kv[0]].seq if kv[0] in chunk_by_id else 0
        ):
            eps = router_endpoints.get((pass_no, cid), [])
            cn = payload.get("counters", {})
            records.append(
                {
                    "record": "chunk_pass",
                    **stamp,
                    "chunk_id": cid,
                    "seq": chunk_by_id[cid].seq if cid in chunk_by_id else None,
                    "pass": pass_no,
                    "phase": pr.phase if pr is not None else None,
                    "valid_pass_no": pr.valid_pass_no if pr is not None else None,
                    "invalid_pass": bool(pr.invalid_pass) if pr is not None else None,
                    "invalid_reason": pr.invalid_reason if pr is not None else None,
                    "endpoint": eps[0] if eps else None,
                    "endpoints_seen": eps,
                    "claims": payload.get("claims", []),
                    "relations": payload.get("relations", []),
                    "entities": payload.get("entities", []),
                    # pass-level (batch-grain) health — see the docstring
                    "json_valid": counters.get("json_validity"),
                    "json_failures": counters.get("json_failures"),
                    "truncation": counters.get("truncation_failures"),
                    "salvage": counters.get("salvaged_chunks"),
                    "budget_overflow": counters.get("budget_overflow"),
                    "pass_level_health": True,
                    # per-chunk grain
                    "citation_checks": {
                        "raw_claims": cn.get("raw_claims", 0),
                        "grounded": len(payload.get("claims", [])),
                        "grounding_failures": cn.get("grounding_failures", 0),
                        "overlap_dropped": cn.get("overlap_dropped", 0),
                        "repair_retries": cn.get("repair_retries", 0),
                        "pass_citation_fail_rate": counters.get("citation_fail_rate"),
                    },
                    "timing": timing,
                }
            )
    return records


def emit_outputs(mode, arm, passes, doc, canon_text, ctx, prep: ExtractPrep, gfails, extras, meta):
    """Build the manifest and write the ONE ``--out`` JSONL (manifest + chunk_pass +
    converged + gfail records). The session-10 three-file / gitignored ``ab_out/`` layout is
    retired: OI-144 run artifacts are committed under ``docs/progress/session-16/oi144-ab/``
    and the scorer (plan Task 5) consumes one file per arm-run."""
    out_path = Path(meta["out_path"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    run_tag = meta["run_tag"]
    gold_region = meta["gold_region"]  # tuple | None

    chunk_by_id = {str(c.chunk_id): c for c in doc.chunks}

    def _in_gold(cstart: int) -> bool:
        return gold_region is not None and gold_region[0] <= cstart < gold_region[1]

    # --- survivors (converged grounded claims; each carries sighting_passes) -------------
    survivors = []
    for chunk_id, payload in sorted(
        prep.payloads.items(), key=lambda kv: chunk_by_id[str(kv[0])].seq
    ):
        for c in payload.get("claims", []):
            survivors.append(
                {
                    "chunk_id": str(chunk_id),
                    "claim_id": c["claim_id"],
                    "entity_surface": c["entity_surface"],
                    "attribute_surface": c["attribute_surface"],
                    "attribute_hint": c["attribute_hint"],
                    "value_raw": c["value_raw"],
                    "value_norm": c["value_norm"],
                    "value_type": c["value_type"],
                    "quote": c["quote"],
                    "char_start": c["char_start"],
                    "char_end": c["char_end"],
                    "modality": c["modality"],
                    "polarity": c["polarity"],
                    "scope": c["scope"],
                    "language": c["language"],
                    # REQUIRED: the set of valid-pass indices this claim was seen in, so a
                    # base(k<passes) subset can be derived post-hoc from a base(passes) run.
                    "sighting_passes": c.get("sighting_passes", []),
                    "in_gold_region": _in_gold(c["char_start"]),
                }
            )

    # --- RU-leak lint over the surviving value_norms (spec §8.1) ------------------------
    ru_leaks = value_norm_nonenglish(survivors)

    # --- manifest ------------------------------------------------------------------------
    ext = _ext_cfg(ctx.config)
    dc = prep.doc_counters

    # HONEST per-arm counters, derived from the per-pass recorder (review C1+C2) — NOT the
    # per-chunk payload (×batch replication + last-valid-pass-only loss) and NOT
    # doc_counters['truncation_failures'] (valid-passes-only, and 0 after bisect recovery).
    per_pass_counters = meta["per_pass_counters"]
    repair_retries = sum(int(c.get("repair_retries", 0)) for c in per_pass_counters)
    truncation_failures = sum(int(c.get("truncation_failures", 0)) for c in per_pass_counters)
    repair_retries_perchunk = _sum_repair_retries_perchunk_replicated(prep)
    # T4 leg / §7 delta 4 — the injection-collision pair's counter half. An injected header
    # EXISTS in canon (at group 1), so a quote that collided with it grounds normally and the
    # gfail discriminator is blind to it; OI-161's sibling retry (extract.py:1440-1460) can
    # silently re-attribute it with NO gfail at all. The counter is therefore the ONLY route
    # to that class, and it is emitted UNCONDITIONALLY: the scorer reads an absent counter as
    # PENDING (never 0), and a silent 0 would read as "no collisions" when nothing was measured.
    # Source: prep.doc_counters, POOLED over the same passes as the CITATION_FAIL triple
    # (_aggregate_doc_counters' whitelist, extract.py:2222) — NOT a per-pass sum.
    sibling_reattributed = int(prep.doc_counters.get("sibling_reattributed", 0) or 0)
    # The dark header-injection counters exist ONLY on the injecting arm (extract.py:1677-1680),
    # so an ABSENT key here is the honest "this arm did not inject" and the flags-off manifest
    # shape is unchanged. Both are DOCUMENT-level constants recomputed identically each pass
    # (the mapping is built from the full seq-ordered chunk list before batching), so the
    # honest per-arm reduction is MAX, not Σ — summing would report 5 headers as 30 over 6 passes.
    injection_counters: dict[str, int] = {}
    for key in ("header_injections", "header_injection_skipped"):
        seen = [int(c[key]) for c in per_pass_counters if key in c]
        if seen:
            injection_counters[key] = max(seen)
    generate_calls = meta["generate_calls"]
    finish_reasons = meta.get("finish_reasons", {})
    stop_reasons = meta.get("stop_reasons", {})
    generation_truncation_events = meta["generation_truncation_events"]
    context_overflow_events = meta["context_overflow_events"]

    # Invalid-pass churn surfacing (review I2) — wholly json-invalid / truncated passes that
    # retries hide from the median-over-valid-passes headline block (the 'cfr_ceiling' class
    # is retired, R-122-13).
    passes_executed = len(prep.pass_records)
    invalid_passes = sum(1 for pr in prep.pass_records if pr.invalid_pass)
    invalid_reasons = dict(
        Counter(pr.invalid_reason for pr in prep.pass_records if pr.invalid_pass)
    )

    per_chunk = {}
    for chunk_id, payload in prep.payloads.items():
        cn = payload.get("counters", {})
        ch = chunk_by_id[str(chunk_id)]
        per_chunk[str(chunk_id)] = {
            "seq": ch.seq,
            "char_start": ch.char_start,
            "char_end": ch.char_end,
            "kind": ch.kind,
            "language": ch.language,
            "raw_claims": cn.get("raw_claims", 0),
            "grounded": len(payload.get("claims", [])),
            "grounding_failures": cn.get("grounding_failures", 0),
            "overlap_dropped": cn.get("overlap_dropped", 0),
            "repair_retries": cn.get("repair_retries", 0),
            "in_gold_region": gold_region is not None
            and ch.char_start < gold_region[1]
            and ch.char_end > gold_region[0],
        }

    head = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    prompt_path = meta["prompt_path"]

    warnings = []
    valid_pass_phases = [str(pr.phase) for pr in prep.pass_records if not pr.invalid_pass]
    if len(valid_pass_phases) != passes:
        warnings.append(
            f"valid passes = {len(valid_pass_phases)} (phases {valid_pass_phases}) != "
            f"requested passes = {passes} — invalid-pass retries or early saturation stop"
        )
    if dc.get("json_validity", 1.0) < float(ext["gate_json_validity_min"]):
        warnings.append(
            f"json_validity {dc.get('json_validity'):.4f} below gate "
            f"{ext['gate_json_validity_min']} — arm output quality suspect"
        )
    if ru_leaks:
        warnings.append(
            f"{len(ru_leaks)} survivor(s) have non-English value_norm (RU leak, spec §8.1) — "
            "the arm regressed English/SI normalization"
        )
    # §7(d) requires ZERO truncation/JSON failures. The generation-level count is the honest
    # gate signal — a bisect-recovered truncation still shows here even when the per-pass /
    # doc-level truncation_failures counter is 0 (review C1 path 1).
    if generation_truncation_events > 0:
        warnings.append(
            f"{generation_truncation_events} generation truncation/repetition event(s) across "
            f"{generate_calls} generate calls (§7(d) gate signal) — the per-pass "
            f"truncation_failures sum is {truncation_failures}; a lower/zero batch counter "
            "means bisect recovery masked events. §7(d) must read generation_truncation_events."
        )
    # §7(d)/§10: a context-overflow 400 is handled on _generate_or_none's EXCEPTION path (never a
    # returned tuple), so generation_truncation_events is BLIND to it (review I-1). This DISTINCT
    # counter survives bisect recovery; context_overflow_events > 0 means this arm needed sub-batch
    # sizing (its prompt+output overflowed the context window — v3-agg's longer-prompt signature).
    if context_overflow_events > 0:
        warnings.append(
            f"{context_overflow_events} context-overflow-400 event(s) across {generate_calls} "
            "generate calls (§7(d)/§10 signal, DISTINCT from generation_truncation_events "
            f"{generation_truncation_events}) — the arm needed sub-batch sizing (prompt+output "
            "overflowed the context window; the per-pass truncation_failures counter is erased by "
            "bisect recovery). §7(d) must read context_overflow_events too."
        )
    if invalid_passes > 0:
        warnings.append(
            f"{invalid_passes} invalid pass(es) {invalid_reasons} of {passes_executed} executed "
            "— discarded+retried, so the median-over-valid-passes headline block (cfr, "
            "json_validity) does NOT reflect them (review I2)"
        )

    manifest = {
        "record": "manifest",
        "run_tag": run_tag,
        "mode": mode,
        "purpose": "OI-144 A/B extraction measurement — per-arm scope emission + accounting",
        "arm": arm,
        "prompt_sha": meta["prompt_sha256"],
        "passes_requested": passes,
        "doc_id": str(doc.doc_id),
        "is_gost_reference_doc": meta["is_gost"],
        "doc_sha256": doc.sha256,
        "source_type": doc.source_type,
        "reference_plane": doc.reference_plane,
        "git_head": head,
        "prompt": {
            "arm": arm,
            "path": str(prompt_path.relative_to(REPO_ROOT)),
            "resolved_from_arm_file": meta["arm_file_used"],
            # I1: sha over the served text captured ONCE at use_prompt entry — NOT re-read from
            # the file here, so a mid-run edit cannot desync the recorded sha from what was sent.
            "sha256": meta["prompt_sha256"],
            "sha256_over": "served_stripped_text_utf8 (captured at use_prompt entry, review I1)",
            # session-28 A2: v1.1-force appends the FORCE-BLOCK constant to the served text
            # (so prompt_sha above covers it); the block's own sha rides here (plan §0).
            "force_block_appended": arm == V11_FORCE_ARM,
            "force_block_sha256": (
                hashlib.sha256(V11_FORCE_BLOCK.encode("utf-8")).hexdigest()
                if arm == V11_FORCE_ARM
                else None
            ),
        },
        # MAJOR-6: WHICH canon this run read, recorded beside its sha. Without these two the
        # JSONL cannot say whether a quote was grounded against the run's canon or production's.
        "stores": {
            "derived_dir": meta.get("derived_dir"),
            "km_toml": meta.get("km_toml"),
            "database": meta.get("database"),
        },
        "canon": {
            "chars": len(canon_text),
            "sha256": meta["canon_sha"],
            "byte_identical_to_oi77_ref": meta["byte_identical"],  # None for non-GOST
            "ref_file": str(GOST_REF_CANON) if meta["is_gost"] else None,
        },
        "invocation": {
            "production_callable": "km.claims.extract.prepare_extract (wraps run_saturation)",
            "config_source": "load_config() + effective_config(km.config overlay), worker-identical",
            # session-28 D1 item 2: the per-arm [extraction] flag deltas applied by
            # build_context onto the deep-copied effective toml (driver-injected, never
            # km.toml — plan §0 table).
            "arm_extraction_flags": meta.get("arm_extraction_flags", {}),
            "config_overrides": {
                "extraction.passes_min": passes,
                "extraction.passes_max": passes,
            },
            "phase_pinned": False,
            "phase_rotation_note": "run_saturation rotates batch phase across passes — the only "
            "diversity source at conc-1 (a repeated phase-0 pass is bit-exact)",
            # DELTA 2 — realized fan-out width + the round-robin split actually achieved.
            "concurrency": meta["concurrency"],
            # The width prepare_extract ACTUALLY ran at, read back off the prep rather than
            # restated from the flag: if the two ever disagree, the manifest says so.
            "realized_fanout_k": prep.fanout_k_max_seen,
            "realized_fanout_k_samples": list(prep.fanout_samples),
            "concurrency_mechanism": (
                "driver_fanout_width patches km.claims.extract.EXTRACT_FANOUT_K -> "
                "prepare_extract -> extract_chunks(k) -> run_fanout. Production has no width "
                "knob (the km-dispatch proxy admits); this patch exists so an A/B can hold "
                "width as a CONTROLLED variable, and conc-1 remains the deterministic arm"
            ),
            "only_chunks": meta["only_chunks"],
            # T4 leg §7 delta 3 — the DISPATCH POSTURE, read off this process's own environment
            # at emit time. The comparison is pre-registered to run DARK: with KM_DISPATCH_URL
            # unset the LLM client is byte-identical (llm.py:599-600) and the ≤8/engine owner cap
            # is honored by the driver's own per-endpoint semaphore + pin instead of by
            # km-dispatch admission. A run's posture must be readable off its OWN manifest —
            # never inferred from a plan written before it ran.
            "dispatch": "dark" if not os.environ.get("KM_DISPATCH_URL") else "proxied",
            "endpoints": meta["router_endpoints"],
            # review M1 — one endpoint per (doc, invocation), as production pins one per worker.
            "endpoint_pinned": meta["pinned_endpoint"],
            "endpoint_pin_mechanism": meta["pin_mechanism"],
            "host_stream_cap": HOST_STREAM_CAP,
            "requests_by_endpoint": meta["requests_by_endpoint"],
            "endpoint_semaphore_waits": meta["endpoint_semaphore_waits"],
            "config_endpoint_unused": ext["endpoint"],
            "endpoint": ext["endpoint"] if mode == "run" else "SMOKE-STUB (no endpoint)",
            # DELTA 4 — the per-request response_format + OI-57 no-cache assertion.
            "request_shape_asserted": meta["request_shape_asserted"],
            "request_shape_checks_passed": meta["request_shape_checks_passed"],
            "guided_json_enabled": ext.get("guided_json_enabled"),
            "extractor_version": ext["extractor_version"],
            "batch_chunks_max": ext["batch_chunks_max"],
            "temperature": ext["temperature"],
            "passes_min": ext["passes_min"],
            "passes_max": ext["passes_max"],
            "saturation_epsilon": ext["saturation_epsilon"],
            "invalid_pass_retry_max": ext["invalid_pass_retry_max"],
            "max_tokens_per_batch": ext["max_tokens_per_batch"],
            "repetition_detection": ext["repetition_detection"],
            "llm_read_timeout_s": ext["llm_read_timeout_s"],
        },
        "chunks": {"loaded_by_production_filter": len(doc.chunks)},
        "registry_context": {
            "known_attributes_injected": len(doc.known_attributes),
            "known_concepts_injected": (
                len(doc.known_concepts) if doc.known_concepts is not None else None
            ),
        },
        "run": {
            "run_id": str(prep.run_id),
            "n_valid_passes": prep.n_passes,
            "stop_reason": prep.stop_reason,
            "saturation_alert": prep.saturation_alert,
            "pass_records": [
                {
                    "pass_no": pr.pass_no,
                    "phase": pr.phase,
                    "invalid": pr.invalid_pass,
                    "invalid_reason": pr.invalid_reason,
                    "valid_pass_no": pr.valid_pass_no,
                    "citation_fail_rate": pr.citation_fail_rate,
                    "claims_emitted": pr.claims_emitted,
                    "claims_new": pr.claims_new,
                }
                for pr in prep.pass_records
            ],
            # M3: real arm-dependent batch count per pass (RUN mode too), from _plan_batches.
            "n_batches_per_pass": meta["n_batches_per_pass"],
        },
        # --- honest per-arm counters (field->counter mapping in counter_sources) ----------
        "per_arm_counters": {
            "citation_fail_rate": dc.get("citation_fail_rate", 0.0),
            "json_validity": dc.get("json_validity", 1.0),
            # C2: honest per-pass batch-level sum (no ×batch replication, no last-pass loss).
            "repair_retries": repair_retries,
            "repair_retries_perchunk_replicated": repair_retries_perchunk,  # diagnostic only
            # C1: per-pass sum over ALL passes (valid + invalid). Still 0 after bisect recovery
            # — read generation_truncation_events for the §7(d) hard-gate signal.
            "truncation_failures": truncation_failures,
            "generation_truncation_events": generation_truncation_events,
            # I-1: context-overflow-400 truncation class — handled on the exception path, so
            # SEPARATE from generation_truncation_events but ALSO a §7(d) zero-truncation signal.
            "context_overflow_events": context_overflow_events,
            "generate_calls": generate_calls,
            # I2: invalid-pass churn the median-over-valid headline block hides.
            "passes_executed": passes_executed,
            "invalid_passes": invalid_passes,
            "invalid_reasons": invalid_reasons,
            # T4 §7 delta 4 — this block is ALSO the pinned home the scorer's recursive key
            # search prefers (``per_arm_counters.*``); ``per_pass_counters`` carries its own
            # copies of both keys below, and the preference rule is what disambiguates.
            "sibling_reattributed": sibling_reattributed,
            **injection_counters,
        },
        "per_pass_counters": per_pass_counters,  # one batch-level counters dict per executed pass
        "counter_sources": {
            "citation_fail_rate": "ExtractPrep.doc_counters['citation_fail_rate'] "
            "(median CFR across valid passes; _aggregate_doc_counters)",
            "json_validity": "ExtractPrep.doc_counters['json_validity'] "
            "(median across valid passes)",
            "repair_retries": "Σ over ALL passes of per_pass_counters[i]['repair_retries'] "
            "(batch-level, from the extract_chunks return; review C2). NOT the per-chunk "
            "payload value, which is batch-replicated and last-valid-pass-only.",
            "repair_retries_perchunk_replicated": "OLD/diagnostic: Σ prep.payloads[cid]"
            "['counters']['repair_retries'] — inflated ×batch_size and lossy across passes.",
            "truncation_failures": "Σ over ALL passes (valid + invalid) of "
            "per_pass_counters[i]['truncation_failures']; a bisect-recovered truncation is "
            "ERASED here (extract.py:439), so this can read 0 while truncations occurred.",
            "generation_truncation_events": "COUNT of ctx.llm.generate_verbose outcomes with "
            "finish_reason=='length' or stop_reason=='repetition_detected' (GenerateRecorder). "
            "An OUTPUT-truncation §7(d) gate signal — survives bisect recovery (review C1).",
            "finish_reason_distribution": "COUNT per RAW finish_reason of every returned "
            "ctx.llm.generate_verbose tuple (A8 D2 report-only item, design §8). Never mapped "
            "or bucketed here — the emitter does not double-map (D-IMPL-262).",
            "stop_reason_distribution": "COUNT per RAW stop_reason (None omitted), same rule.",
            "context_overflow_events": "COUNT of ctx.llm.generate_verbose calls that RAISED a "
            "context-overflow 400 (X._is_context_overflow_400; GenerateRecorder except-arm). "
            "_generate_or_none handles this on the EXCEPTION path, so generation_truncation_events "
            "is blind to it (review I-1). DISTINCT §7(d)/§10 signal: >0 means the arm needed "
            "sub-batch sizing (prompt+output overflowed the window). Survives bisect recovery.",
            "per_arm_counters.sibling_reattributed": "ExtractPrep.doc_counters"
            "['sibling_reattributed'] — OI-161 batch cross-attribution recoveries, POOLED over "
            "the valid passes (_aggregate_doc_counters whitelist, extract.py:2222). Delta-4 (ii): "
            "an injected-header quote can be silently re-attributed to a sibling chunk with NO "
            "gfail, so this counter is the only witness to that class. ALWAYS emitted — the "
            "scorer treats an absent key as PENDING, not as zero.",
            "per_arm_counters.header_injections / header_injection_skipped": "MAX over "
            "per_pass_counters (a document-level constant recomputed per pass, extract.py:"
            "1677-1680) — never Σ. Present ONLY when [extraction].table_header_injection was on, "
            "so an absent key means this arm did not inject.",
            "passes_executed / invalid_passes / invalid_reasons": "derived from "
            "ExtractPrep.pass_records — surfaces wholly json-invalid/truncated passes the "
            "valid!=requested warning misses when retries succeed (review I2).",
        },
        "counters": {
            "raw_claims": dc.get("raw_claims", 0),
            "grounded_claims": dc.get("grounded_claims", 0),
            "grounding_failures": dc.get("grounding_failures", 0),
            "citation_fail_rate": dc.get("citation_fail_rate", 0.0),
            "json_validity": dc.get("json_validity", 1.0),
            "json_failures": dc.get("json_failures", 0),
            "truncation_failures": truncation_failures,  # honest per-pass sum (C1)
            "truncation_failures_doc_counter_valid_passes": dc.get("truncation_failures", 0),
            "generation_truncation_events": generation_truncation_events,  # §7(d) signal (C1)
            "context_overflow_events": context_overflow_events,  # §7(d)/§10 signal (I-1)
            "generate_calls": generate_calls,
            # A8 D2 report-only: the RAW per-call distributions, unmapped (D-IMPL-262).
            "finish_reason_distribution": finish_reasons,
            "stop_reason_distribution": stop_reasons,
            "repair_retries": repair_retries,  # honest per-pass sum (C2)
            "repair_retries_perchunk_replicated": repair_retries_perchunk,  # diagnostic
            "total_chunks": dc.get("total_chunks", 0),
            "converged_survivors": len(survivors),
            "captured_gfails": len(gfails),
            "gfail_classes": dict(Counter(g["cls"] for g in gfails)),
            "value_norm_ru_leaks": len(ru_leaks),
        },
        "per_chunk": dict(sorted(per_chunk.items(), key=lambda kv: kv[1]["seq"])),
        "db_writes": "NONE — prepare-side only; commit() never invoked",
        # m2 — the measured-run precondition. The ≤8-concurrent-per-HOST rule is a HOST budget,
        # and this driver's semaphore is only per-process, so it cannot enforce it alone.
        "host_coresidency_note": (
            "MEASURED-RUN PRECONDITION: the extract host serving this run must carry NO other "
            "model traffic. Keep the 42 workers up but the queue EMPTY (walk drained) — if any "
            "ingest/OCR job is live, PAUSE the measured run rather than share the host (plan "
            "§Global constraints). CO-RESIDENCY, as of OI-434 (2026-09-20): extraction is ONE "
            "tensor-parallel engine spanning BOTH GPUs, so km-ocr (gpu-b) and km-ocr-dots "
            "(gpu-a) are co-resident with it on either side — a single OCR job silently eats "
            "this run's stream budget on whichever GPU it lands. (Until that re-serve the "
            "sentence here read: the topology co-locates km-extract-2 with km-ocr on one host.) "
            "The per-GPU ceiling owner rule (2026-07-24) is breached without any error "
            "surfacing here. This driver "
            "caps only ITS OWN in-flight streams per endpoint (host_stream_cap), per process: "
            "the orchestrator must keep the SUM of --concurrency over all driver processes "
            "pinned to one endpoint at or under that cap, and confirm zero co-resident traffic."
        ),
        "warnings": warnings,
        **extras,
    }

    if gold_region is not None:
        region_surv = [s for s in survivors if s["in_gold_region"]]
        region_gf = [g for g in gfails if g["in_gold_region"]]
        region_raw = sum(pc["raw_claims"] for pc in per_chunk.values() if pc["in_gold_region"])
        manifest["gold_region"] = {
            "char_range": list(gold_region),
            "survivors": len(region_surv),
            "raw_claims_in_region_chunks": region_raw,
            "gfails": len(region_gf),
            "gfail_classes": dict(Counter(g["cls"] for g in region_gf)),
        }

    # ------------------------------------------------------------------------------------
    # the ONE output file: manifest, then chunk_pass (per chunk per EXECUTED pass), then
    # converged (the vote-counted union the scope graft consumes), then gfails.
    # ------------------------------------------------------------------------------------
    stamp = {
        "run_tag": run_tag,
        "arm": arm,
        "prompt_sha": meta["prompt_sha256"],
        "doc_id": str(doc.doc_id),
    }
    chunk_pass_records = build_chunk_pass_records(prep, meta, stamp, chunk_by_id)
    surv_by_chunk: dict[str, list] = {}
    for s in survivors:
        surv_by_chunk.setdefault(s["chunk_id"], []).append(s)
    converged_records = [
        {
            "record": "converged",
            **stamp,
            "chunk_id": str(chunk_id),
            "seq": chunk_by_id[str(chunk_id)].seq,
            "extractor_version": payload.get("extractor_version"),
            "counters": payload.get("counters", {}),
            "claims": surv_by_chunk.get(str(chunk_id), []),
        }
        for chunk_id, payload in sorted(
            prep.payloads.items(), key=lambda kv: chunk_by_id[str(kv[0])].seq
        )
    ]
    gfail_records = [{"record": "gfail", **stamp, **g} for g in gfails]

    # Review m2: atomic write (tmp + replace) — a kill mid-write must never leave a
    # line-boundary-truncated file that parses as "complete but gfail-less" for --resume.
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        for rec in [manifest, *chunk_pass_records, *converged_records, *gfail_records]:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=False) + "\n")
    os.replace(tmp_path, out_path)

    print(
        f"\nout       : {out_path}\n"
        f"  records : 1 manifest + {len(chunk_pass_records)} chunk_pass + "
        f"{len(converged_records)} converged + {len(gfail_records)} gfail"
    )
    print(f"survivors : {len(survivors)} converged grounded claims")
    pac = manifest["per_arm_counters"]
    print(
        f"per-arm counters: cfr={pac['citation_fail_rate']} "
        f"trunc_perpass={pac['truncation_failures']} "
        f"gen_trunc_events={pac['generation_truncation_events']}/{pac['generate_calls']} "
        f"ctx_overflow_events={pac['context_overflow_events']} "
        f"json_validity={pac['json_validity']} "
        f"repair_retries={pac['repair_retries']} (perchunk={pac['repair_retries_perchunk_replicated']}) "
        f"invalid_passes={pac['invalid_passes']}/{pac['passes_executed']} {pac['invalid_reasons']}"
    )
    # delta 4 — visible on the console too, so an operator sees the collision counters without
    # opening the manifest. The header pair prints only on the arm that actually injected.
    inj = " ".join(
        f"{k}={pac[k]}" for k in ("header_injections", "header_injection_skipped") if k in pac
    )
    print(f"delta-4 counters: sibling_reattributed={pac['sibling_reattributed']} {inj}".rstrip())
    for w in warnings:
        print(f"WARNING: {w}")
    return manifest


#: m3 — the delta-4 guard's non-vacuity fixtures. A well-formed body plus every way the two
#: mandatory request features can go missing. Kept as data so the evidence the plan's shakedown
#: step claims ("the response_format / no-cache asserts actually fired") is REPRODUCIBLE in the
#: repo rather than a one-off transcript: ``--selftest-shape``.
_GOOD_EXTRA_BODY = {
    "repetition_detection": {"enabled": True},
    "cache": {"no-cache": True},
    "response_format": {
        "type": "json_schema",
        "json_schema": {
            "name": "km_extractor_output",
            "schema": {"type": "object"},
            "strict": True,
        },
    },
}
_BAD_EXTRA_BODIES: list[tuple[str, object]] = [
    ("extra_body is None", None),
    ("cache key absent (OI-57)", {k: v for k, v in _GOOD_EXTRA_BODY.items() if k != "cache"}),
    ("cache not busted (OI-57)", {**_GOOD_EXTRA_BODY, "cache": {"no-cache": False}}),
    (
        "response_format absent (D-IMPL-115)",
        {k: v for k, v in _GOOD_EXTRA_BODY.items() if k != "response_format"},
    ),
    (
        "response_format not json_schema",
        {**_GOOD_EXTRA_BODY, "response_format": {"type": "json_object"}},
    ),
    (
        "json_schema strict=False",
        {
            **_GOOD_EXTRA_BODY,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"schema": {"type": "object"}, "strict": False},
            },
        },
    ),
    (
        "json_schema empty schema",
        {
            **_GOOD_EXTRA_BODY,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"schema": {}, "strict": True},
            },
        },
    ),
]


#: session-28 D1 item 4 — per-arm scope-node fixtures for ``--selftest-shape``. For every
#: arm: ONE positive scope node (the shape that arm's requests must serve) and the negative
#: nodes a config-injection regression could produce. Kept as data so the shakedown evidence
#: is reproducible in-repo, exactly like :data:`_BAD_EXTRA_BODIES`.
_ARM_SCOPE_GOOD: dict[str, dict] = {
    "v1": {"type": "object", "additionalProperties": True},
    "v1-scope": {"type": "object", "additionalProperties": True},
    "v1.1": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in SCOPE_KEYS},
        "additionalProperties": False,
        "maxProperties": 3,
    },
    "v1.1-force": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in SCOPE_KEYS},
        "additionalProperties": False,
        "maxProperties": 3,
        "minProperties": 1,
    },
    "v1.2": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in SCOPE_KEYS},
        "additionalProperties": False,
        "maxProperties": 3,
    },
    "v1.3": {"type": "object", "additionalProperties": True},
    # session-59: v1-thi is v1's prompt + a dark extraction flag — UNCONSTRAINED scope, so a
    # leaked World-G node must be rejected for it exactly as it is for v1.
    "v1-thi": {"type": "object", "additionalProperties": True},
}
_ARM_SCOPE_BAD: list[tuple[str, str, dict]] = [
    ("v1", "constrained schema leaked into the baseline", _ARM_SCOPE_GOOD["v1.1"]),
    ("v1-thi", "constrained schema leaked into the injection arm", _ARM_SCOPE_GOOD["v1.1"]),
    ("v1.2", "A2 minProperties leaked into the rescue arm", _ARM_SCOPE_GOOD["v1.1-force"]),
    ("v1", "additionalProperties dropped", {"type": "object", "additionalProperties": False}),
    ("v1.1", "base (unconstrained) schema served", _ARM_SCOPE_GOOD["v1"]),
    (
        "v1.1",
        "additionalProperties true despite properties",
        {**_ARM_SCOPE_GOOD["v1.1"], "additionalProperties": True},
    ),
    (
        "v1.1",
        "vocabulary key missing",
        {
            **_ARM_SCOPE_GOOD["v1.1"],
            "properties": {k: {"type": "string"} for k in SCOPE_KEYS[:-1]},
        },
    ),
    ("v1.1", "A2 minProperties leaked into A1", _ARM_SCOPE_GOOD["v1.1-force"]),
    (
        "v1.1",
        "maxProperties dropped (finding 5)",
        {k: v for k, v in _ARM_SCOPE_GOOD["v1.1"].items() if k != "maxProperties"},
    ),
    (
        "v1.1",
        "maxProperties drifted (finding 5)",
        {**_ARM_SCOPE_GOOD["v1.1"], "maxProperties": 4},
    ),
    ("v1.1-force", "minProperties missing (A2 hook not applied)", _ARM_SCOPE_GOOD["v1.1"]),
    (
        "v1.1-force",
        "wrong minProperties",
        {**_ARM_SCOPE_GOOD["v1.1-force"], "minProperties": 2},
    ),
    (
        "v1.1-force",
        "maxProperties dropped (finding 5)",
        {k: v for k, v in _ARM_SCOPE_GOOD["v1.1-force"].items() if k != "maxProperties"},
    ),
    ("v1.1-force", "base schema served", _ARM_SCOPE_GOOD["v1"]),
    (
        "v1",
        "maxProperties on the baseline (finding 5)",
        {**_ARM_SCOPE_GOOD["v1"], "maxProperties": 3},
    ),
]


def _extra_body_with_scope(scope: dict) -> dict:
    body = copy.deepcopy(_GOOD_EXTRA_BODY)
    body["response_format"]["json_schema"]["schema"] = {
        "type": "object",
        "$defs": {"claim": {"properties": {"scope": scope}}},
    }
    return body


class _NullLLM:
    """Minimal ``generate_verbose`` holder so :class:`EndpointRouter` can be constructed for
    the self-test without a gateway, a stub corpus or a DB."""

    def generate_verbose(self, *args, **kwargs):  # pragma: no cover - never called
        raise AssertionError("selftest must not reach the model plane")


def selftest_shape() -> None:
    """m3: prove the delta-4 guard is not vacuous — in-process, no DB, no model, no output.

    Both halves of the proof are required: the guard ACCEPTS a production-shaped body (so it
    is not simply rejecting everything, which would make every measured run impossible rather
    than merely unmeasured) and REJECTS each way the two mandatory features can be missing
    (so a config/gateway regression cannot slip through). Session-28 D1: the per-arm scope
    expectations get the same two-sided proof. Exits non-zero on any miss."""
    router = EndpointRouter(_NullLLM(), ["selftest-endpoint"], "selftest-endpoint", verbose=False)
    router.check_shape(_GOOD_EXTRA_BODY)
    print("selftest-shape: OK   production-shaped extra_body ACCEPTED")
    failures = []
    for label, body in _BAD_EXTRA_BODIES:
        try:
            router.check_shape(body)
        except RuntimeError as exc:
            print(f"selftest-shape: OK   rejected [{label}] -> {str(exc).splitlines()[0][:78]}")
        else:
            failures.append(label)
            print(f"selftest-shape: FAIL accepted [{label}] — THE GUARD IS VACUOUS")

    # --- per-arm scope expectations (plan §2 D1 item 4) ----------------------------------
    def _arm_router(arm: str) -> EndpointRouter:
        return EndpointRouter(
            _NullLLM(), ["selftest-endpoint"], "selftest-endpoint", verbose=False, arm=arm
        )

    for arm, scope in _ARM_SCOPE_GOOD.items():
        try:
            _arm_router(arm).check_shape(_extra_body_with_scope(scope))
            print(f"selftest-shape: OK   arm={arm} ACCEPTED its own scope shape")
        except RuntimeError as exc:
            failures.append(f"arm={arm} rejected its own shape")
            print(f"selftest-shape: FAIL arm={arm} rejected its own shape -> {exc}")
    for arm, label, scope in _ARM_SCOPE_BAD:
        try:
            _arm_router(arm).check_shape(_extra_body_with_scope(scope))
        except RuntimeError as exc:
            print(
                f"selftest-shape: OK   arm={arm} rejected [{label}] -> "
                f"{str(exc).splitlines()[0][:70]}"
            )
        else:
            failures.append(f"arm={arm}: {label}")
            print(f"selftest-shape: FAIL arm={arm} accepted [{label}] — THE GUARD IS VACUOUS")

    # The disabled path must stay permissive (it is the deliberate smoke negative control).
    off = EndpointRouter(
        _NullLLM(), ["selftest-endpoint"], "selftest-endpoint", assert_shape=False, verbose=False
    )
    off.check_shape(None)
    print("selftest-shape: OK   assert_shape=False is a no-op (smoke negative control intact)")
    if failures:
        die(f"selftest-shape FAILED for {len(failures)} fixture(s): {failures}")
    print(
        f"selftest-shape: PASS ({len(_BAD_EXTRA_BODIES)} bad shapes + "
        f"{len(_ARM_SCOPE_BAD)} bad arm-scopes rejected; 1 good body + "
        f"{len(_ARM_SCOPE_GOOD)} good arm-scopes accepted)"
    )


def parse_only_chunks(raw: str | None) -> list[str] | None:
    """``--only-chunks`` -> a list of chunk_id UUID strings (delta 3).

    Comma and/or whitespace separated. Every token must parse as a UUID: a typo here would
    otherwise silently produce an EMPTY chunk set, ``load_extract_doc`` would return None, and
    the arm-run would look like an ineligible document instead of a bad argument."""
    if raw is None:
        return None
    toks = [t for t in re.split(r"[,\s]+", raw.strip()) if t]
    if not toks:
        die("--only-chunks was given but parsed to zero chunk ids")
    out = []
    for t in toks:
        try:
            out.append(str(uuid.UUID(t)))
        except ValueError:
            die(f"--only-chunks: {t!r} is not a UUID")
    return out


def build_arg_parser() -> argparse.ArgumentParser:
    """The CLI surface, built separately so the arm registry and the ``--allow-db`` default
    are unit-testable without reaching a DB, an endpoint or a prompt file."""
    ap = argparse.ArgumentParser(description="OI-144 A/B extraction driver")
    # not argparse-`required` so --selftest-shape (which touches no arm) can stand alone;
    # enforced right after the self-test short-circuit below.
    ap.add_argument("--arm", default=None, choices=sorted(ARMS), help="prompt arm (ARMS key)")
    ap.add_argument(
        "--passes",
        type=int,
        default=6,
        help="saturation passes. PINNED at 6 for every MEASURED run (plan review C1); use 2 "
        "for the rfc768 shakedown only.",
    )
    ap.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="within-document batch fan-out width, applied by patching "
        f"km.claims.extract.EXTRACT_FANOUT_K (production default {EXTRACT_FANOUT_K}). Hard "
        f"ceiling {HOST_STREAM_CAP} per endpoint/host (owner rule) — this invocation is "
        "pinned to ONE endpoint and EndpointRouter holds that many permits, so a larger "
        "value could not be realized; 1 == the deterministic single-stream arm.",
    )
    ap.add_argument(
        "--only-chunks",
        default=None,
        help="comma/whitespace-separated chunk_id UUIDs -> job.payload['only_chunks'] "
        "(the plan's Tier-B pole±2 scoping)",
    )
    ap.add_argument(
        "--endpoint",
        default=None,
        help="override the deterministic per-doc endpoint pin (review M1). Must be one of "
        "[extraction].endpoints. Use only to hand-balance a doc set, or to reproduce a FROZEN arm "
        "that was pinned before OI-319 (scripts/a8/v1_endpoint_pins.py). The default content-keyed "
        "sha256(doc_sha256) pin is what keeps arms and replicates endpoint-controlled.",
    )
    ap.add_argument(
        "--selftest-shape",
        action="store_true",
        help="run the delta-4 guard's in-process non-vacuity self-test (no DB, no model, no "
        "output file) and exit: asserts a well-formed body is accepted and that each bad "
        "shape raises. Every other flag is ignored.",
    )
    ap.add_argument("--run-tag", default=None, help="label stamped on every record (e.g. v1-r1)")
    ap.add_argument("--out", default=None, help="output JSONL path (required unless --smoke)")
    ap.add_argument("--smoke", action="store_true", help="no endpoint; canned envelope")
    ap.add_argument("--doc", default=None, help="doc alias ('gost') or raw doc_id UUID")
    ap.add_argument(
        "--no-shape-assert",
        action="store_true",
        help="SMOKE-ONLY negative control: disable the delta-4 response_format / OI-57 "
        "no-cache assertion (recorded in the manifest as request_shape_asserted=false)",
    )
    ap.add_argument(
        "--smoke-fault",
        choices=("truncate", "overflow", "repair", "invalid"),
        default=None,
        help="SMOKE-ONLY non-vacuity fault injection: 'truncate' forces a length-truncated "
        "generation (proves generation_truncation_events moves), 'overflow' raises a "
        "context-overflow 400 on one generation (proves context_overflow_events moves; I-1), "
        "'repair' forces a malformed-then-valid response (proves repair_retries moves), "
        "'invalid' forces a wholly json-invalid pass then a clean retry (proves "
        "invalid_passes/invalid_reasons move).",
    )
    ap.add_argument(
        "--allow-db",
        default=None,
        metavar="NAME",
        help="permit a database this driver refuses by default "
        f"({', '.join(sorted(REFUSED_DBS))}). Must NAME the database, so the allowance cannot "
        "be carried unread across runs.",
    )
    return ap


def main(argv: list[str]) -> None:
    ap = build_arg_parser()
    args = ap.parse_args(argv)

    if args.selftest_shape:
        selftest_shape()
        return
    if args.arm is None:
        ap.error("--arm is required (unless --selftest-shape)")

    if args.passes < 1:
        die(f"--passes must be >= 1, got {args.passes}")
    if args.concurrency < 1:
        die(f"--concurrency must be >= 1, got {args.concurrency}")
    if args.smoke_fault is not None and not args.smoke:
        die("--smoke-fault is a smoke-only non-vacuity harness; pass --smoke")
    if args.no_shape_assert and not args.smoke:
        die("--no-shape-assert is a smoke-only negative control; a measured run must assert")
    mode = "smoke" if args.smoke else "run"

    # DELTA 1: fail on a missing arm file BEFORE the DB, the endpoints and any model work.
    arm_path = assert_arm_available(args.arm)
    # A8 D2: and fail on the WRONG corpus before the same. `get_engine()` reads this env var,
    # so this is the value the run would actually have used.
    try:
        db_name = assert_db_allowed(os.environ.get("KM_DATABASE_URL", ""), args.allow_db)
    except DriverDatabaseRefused as exc:
        die(str(exc))
        raise  # unreachable (die exits) — keeps the type checker honest about db_name
    print(f"database OK: {db_name} (allow_db={args.allow_db!r})", flush=True)
    only_chunks = parse_only_chunks(args.only_chunks)
    run_tag = args.run_tag or f"{args.arm}-p{args.passes}-c{args.concurrency}"
    out_path = Path(args.out) if args.out else None
    if out_path is None:
        if mode == "run":
            die("--out <path.jsonl> is required for a measured run")
        out_path = REPO_ROOT / f"docs/progress/session-16/oi144-ab/{run_tag}.smoke.jsonl"
    print(f"arm file OK: {arm_path} (registry ARMS[{args.arm!r}] = {ARMS[args.arm]})", flush=True)

    # A8 D2 / MAJOR-6: the DSN and the CANON STORE must belong to the same world. BEFORE
    # `build_context`, which opens the engine — a guard that fires after the connection has
    # already spent the operator's attention on the wrong error.
    try:
        assert_canon_store_isolated(db_name, load_config().paths["derived"])
    except DriverStoreRefused as exc:
        die(str(exc))
    print(
        f"canon store OK: {load_config().paths['derived']} "
        f"(KM_TOML={os.environ.get('KM_TOML') or '<unset>'})",
        flush=True,
    )

    doc_id, is_gost = resolve_doc_id(args.doc)

    engine, ctx, hb_state = build_context(mode, args.passes, args.concurrency, arm=args.arm)
    # is_gost may be PROMOTED inside load_doc_and_canon (content-keyed detection by the
    # pinned canon sha — the UUID is reset-unstable); derive gold_region AFTER the load.
    doc, canon_text, job, canon_sha, byte_identical, is_gost = load_doc_and_canon(
        engine, ctx, doc_id, is_gost, only_chunks
    )
    gold_region = GOST_GOLD_REGION if is_gost else None

    # DELTA 2 / review M1: resolve the endpoint set, PIN one endpoint for this (doc,
    # invocation), and enforce the owner's per-host ceiling BEFORE running.
    ext0 = _ext_cfg(ctx.config)
    router_endpoints = list(ext0.get("endpoints") or []) or [str(ext0["endpoint"])]
    if args.endpoint:
        refusal = endpoint_override_refusal(args.endpoint, router_endpoints)
        if refusal:
            die(refusal)
        pinned, pin_mechanism = args.endpoint, "explicit --endpoint override"
    else:
        # OI-319 route (a): the pin is keyed on the document's CONTENT sha, which is stable across
        # databases — a throwaway DB re-mints doc_id and would silently re-pin the engine.
        pinned = pin_endpoint(doc.sha256, router_endpoints)
        pin_mechanism = (
            "sha256(doc_sha256)[:8] % n_endpoints (content-keyed, stable across databases)"
        )
    # ONE process now drives ONE endpoint (M1), so the ceiling is one host's worth, not the
    # pool's. ⚠ Sibling driver processes pinned to the SAME endpoint add up — see
    # host_coresidency_note in the manifest. This gate is load-bearing again after the OI-102
    # cut-over: EndpointRouter hands out HOST_STREAM_CAP permits on the pinned endpoint, so a
    # --concurrency above it would REALIZE HOST_STREAM_CAP while the manifest recorded the
    # larger number — the same dishonesty in the opposite direction.
    if args.concurrency > HOST_STREAM_CAP:
        die(
            f"--concurrency {args.concurrency} exceeds {HOST_STREAM_CAP} per HOST (owner rule "
            f"2026-07-24); this invocation is pinned to a single endpoint ({pinned}). "
            "Refusing to clamp silently — an A/B's concurrency must be the number you meant."
        )
    print(
        f"arm={args.arm} passes={args.passes} conc={args.concurrency} mode={mode} "
        f"doc={doc.doc_id} source_type={doc.source_type} "
        f"reference_plane={doc.reference_plane} chunks={len(doc.chunks)} "
        f"known_attrs={len(doc.known_attributes)} only_chunks={only_chunks} "
        f"endpoints={router_endpoints} PINNED={pinned} ({pin_mechanism}) out={out_path}",
        flush=True,
    )

    # pass_probe: PerPassCountersRecorder writes the 1-based current pass ordinal here BEFORE
    # each extract_chunks call, so a smoke fault can be scoped to a pass (the 'invalid' fault).
    pass_probe: dict = {"i": 0}
    extras: dict = {}
    if mode == "smoke":
        stub = SmokeLLM(doc.chunks, gold_region, fault=args.smoke_fault, pass_probe=pass_probe)
        ctx.llm = stub

    # ---- production saturation loop under the arm swap (NO DB handle in scope) ----------
    #   GenerateRecorder wraps ctx.llm (the stub OR the real LLMClient) — the honest §7(d)
    #   truncation signal, survives bisect recovery. PerPassCountersRecorder + BatchPlanRecorder
    #   patch extract module globals (same delegation pattern as GfailRecorder).
    #   EndpointRouter (deltas 2+4) is entered BEFORE GenerateRecorder so the recorder observes
    #   the routed call; ExitStack's LIFO unwind restores both instance attributes correctly.
    with use_prompt(args.arm, allow_fallback=(mode == "smoke")) as arm:
        arm_file_used = arm.path == arm_prompt_path(args.arm)
        print(f"arm prompt swapped in: {arm.path} (arm_file_used={arm_file_used})", flush=True)
        with contextlib.ExitStack() as stack:
            # session-28 D1 item 3: A2's minProperties wire-schema hook (no-op unless
            # the arm is v1.1-force); entered FIRST so every request the router shape-
            # checks below was built against the hooked loader.
            stack.enter_context(use_a2_schema(args.arm))
            rec = stack.enter_context(GfailRecorder(canon_text, gold_region))
            ppc = stack.enter_context(PerPassCountersRecorder(pass_probe=pass_probe))
            router = stack.enter_context(
                EndpointRouter(
                    ctx.llm,
                    router_endpoints,
                    pinned,
                    assert_shape=not args.no_shape_assert,
                    pass_probe=pass_probe,
                    arm=args.arm,
                )
            )
            gen = stack.enter_context(GenerateRecorder(ctx.llm))
            bpr = stack.enter_context(BatchPlanRecorder())
            stack.enter_context(driver_fanout_width(args.concurrency))
            prep = prepare_extract(doc, canon_text, ctx, job)

    # --- honest derived counters (see emit_outputs / counter_sources) --------------------
    passes_executed = len(prep.pass_records)
    invalid_passes = sum(1 for pr in prep.pass_records if pr.invalid_pass)
    invalid_reasons = dict(
        Counter(pr.invalid_reason for pr in prep.pass_records if pr.invalid_pass)
    )

    if mode == "smoke":
        n_batches = -(-len(doc.chunks) // int(_ext_cfg(ctx.config)["batch_chunks_max"]))
        checks = {
            "arm": args.arm,
            "derived_dir": str(ctx.derived_dir),
            "km_toml": os.environ.get("KM_TOML"),
            "database": db_name,
            "arm_prompt_path": str(arm.path),
            "arm_prompt_sha256": arm.sha256,
            "arm_file_used": arm_file_used,
            "smoke_fault": args.smoke_fault,
            "n_batches_per_pass_estimate": n_batches,
            "n_batches_per_pass_observed": bpr.batches_per_pass,
            "stub_calls": stub.calls,
            "generate_calls": gen.calls,
            "generation_truncation_events": gen.truncation_events,
            "context_overflow_events": gen.context_overflow_events,
            "finish_reasons": dict(sorted(gen.finish_reasons.items())),
            "stop_reasons": dict(sorted(gen.stop_reasons.items())),
            "repair_retries_perpass_sum": ppc.repair_retries_sum,
            "truncation_failures_perpass_sum": ppc.truncation_failures_sum,
            "passes_executed": passes_executed,
            "invalid_passes": invalid_passes,
            "invalid_reasons": invalid_reasons,
            "n_valid_passes": prep.n_passes,
            "pass_phases": [(pr.pass_no, pr.phase, pr.invalid_pass) for pr in prep.pass_records],
            "expected_grounded": stub.expected_grounded,
            "observed_grounded_converged": prep.doc_counters.get("grounded_claims"),
            "expected_gfail_per_pass": stub.expected_gfail,
            "observed_gfail_captured": len(rec.failures),
            "models_seen_by_stub": sorted(stub.models_seen),
            "heartbeats": hb_state["n"],
            # deltas 2 + 4
            "concurrency": args.concurrency,
            "router_endpoints": router_endpoints,
            "pinned_endpoint": pinned,
            "requests_by_endpoint": dict(router.by_endpoint),
            "endpoint_semaphore_waits": router.waits,
            "request_shape_asserted": router.assert_shape,
            "request_shape_checks_passed": router.shape_ok,
            "only_chunks": only_chunks,
            "prep_only_chunks_echo": prep.only_chunks,
        }
        extras["smoke_checks"] = checks

        if args.smoke_fault is None:
            # DEFAULT clean path — the pre-existing strict invariants, UNCHANGED.
            assert prep.n_passes == args.passes, (
                f"expected {args.passes} valid passes, got {prep.n_passes}"
            )
            # No invalid passes with a clean stub -> exactly n_batches calls per valid pass.
            assert stub.calls == n_batches * prep.n_passes, (
                f"expected {n_batches * prep.n_passes} calls, got {stub.calls}"
            )
            # Convergence: identical claims across passes dedup to the same converged set.
            assert prep.doc_counters.get("grounded_claims") == stub.expected_grounded, (
                f"grounded {prep.doc_counters.get('grounded_claims')} != {stub.expected_grounded}"
            )
            # The fabricated claim fails grounding once per valid pass.
            assert len(rec.failures) == stub.expected_gfail * prep.n_passes, (
                f"gfail capture {len(rec.failures)} != {stub.expected_gfail * prep.n_passes}"
            )
            assert rec.failures[0]["cls"] == "not-in-canon", rec.failures[0]["cls"]
            # NON-VACUITY baseline: with NO fault, every new guard reads 0 (the "bug reintroduced"
            # / counter==0-without-the-condition half of the proof).
            assert gen.truncation_events == 0, gen.truncation_events
            assert gen.context_overflow_events == 0, gen.context_overflow_events  # I-1 baseline
            assert ppc.repair_retries_sum == 0, ppc.repair_retries_sum
            assert ppc.truncation_failures_sum == 0, ppc.truncation_failures_sum
            assert invalid_passes == 0, invalid_reasons
            # Generation-call count matches the stub's own call count (no bisect/repair churn).
            assert gen.calls == stub.calls == n_batches * prep.n_passes, (gen.calls, stub.calls)
            if gold_region is not None:
                region_grounded = sum(
                    1
                    for p in prep.payloads.values()
                    for c in p.get("claims", [])
                    if gold_region[0] <= c["char_start"] < gold_region[1]
                )
                checks["grounded_in_gold_region"] = region_grounded
                assert region_grounded == stub.expected_grounded, (
                    "gold-region subtotal not exercised"
                )
        elif args.smoke_fault == "truncate":
            # C1 path (1): the generation-level count MOVES even though bisect recovery may
            # erase the per-pass truncation_failures counter.
            assert gen.truncation_events > 0, (
                f"truncate fault did not register a generation truncation event: {gen.truncation_events}"
            )
            print(
                f"NON-VACUITY[truncate]: generation_truncation_events={gen.truncation_events} "
                f"(per-pass truncation_failures sum={ppc.truncation_failures_sum} — "
                "bisect recovery can mask it; the generation count is the honest §7(d) signal)"
            )
        elif args.smoke_fault == "overflow":
            # I-1: a context-overflow 400 is handled on _generate_or_none's EXCEPTION path (never
            # a returned tuple) and then erased by bisect recovery — yet the DISTINCT
            # generation-level counter MOVES. It must stay separate from the output-truncation
            # counter (it is an input-sizing/bisect trigger, design §10 sub-batch signal).
            assert gen.context_overflow_events > 0, (
                f"overflow fault did not register a context_overflow event: "
                f"{gen.context_overflow_events}"
            )
            print(
                f"NON-VACUITY[overflow]: context_overflow_events={gen.context_overflow_events} "
                f"(generation_truncation_events={gen.truncation_events}; per-pass "
                f"truncation_failures sum={ppc.truncation_failures_sum} — bisect recovery can "
                "mask both; context_overflow_events is the distinct §7(d)/§10 sub-batch signal)"
            )
        elif args.smoke_fault == "repair":
            # C2: the honest per-pass repair sum MOVES.
            assert ppc.repair_retries_sum > 0, (
                f"repair fault did not register a repair_retry: {ppc.repair_retries_sum}"
            )
            print(
                f"NON-VACUITY[repair]: repair_retries(per-pass sum)={ppc.repair_retries_sum} "
                f"(per-chunk-replicated={_sum_repair_retries_perchunk_replicated(prep)})"
            )
        elif args.smoke_fault == "invalid":
            # I2: a json-invalid pass is surfaced (retries hide it from the headline block).
            assert invalid_passes >= 1 and "json_failure" in invalid_reasons, (
                f"invalid fault not surfaced: invalid_passes={invalid_passes} reasons={invalid_reasons}"
            )
            assert prep.n_passes == args.passes, (
                f"retry did not recover the requested valid-pass count: {prep.n_passes}"
            )
            print(
                f"NON-VACUITY[invalid]: invalid_passes={invalid_passes}/{passes_executed} "
                f"reasons={invalid_reasons}, n_valid_passes={prep.n_passes}"
            )
        print(f"\nSMOKE CHECKS PASS: {json.dumps(checks, ensure_ascii=False)}")

    meta = {
        "is_gost": is_gost,
        "gold_region": gold_region,
        "canon_sha": canon_sha,
        "byte_identical": byte_identical,
        "prompt_path": arm.path,
        "prompt_sha256": arm.sha256,
        "arm_file_used": arm_file_used,
        "per_pass_counters": ppc.per_pass,
        "per_pass_payloads": ppc.per_pass_payloads,
        "per_pass_timing": ppc.per_pass_timing,
        "generate_calls": gen.calls,
        "generation_truncation_events": gen.truncation_events,
        "context_overflow_events": gen.context_overflow_events,
        "n_batches_per_pass": bpr.batches_per_pass,
        # deltas 2 + 3 + 4
        "out_path": out_path,
        "run_tag": run_tag,
        "concurrency": args.concurrency,
        "only_chunks": only_chunks,
        "router_endpoints": router_endpoints,
        "pinned_endpoint": pinned,
        "pin_mechanism": pin_mechanism,
        "requests_by_endpoint": dict(router.by_endpoint),
        "endpoint_semaphore_waits": router.waits,
        "chunk_endpoints": router.chunk_endpoints,
        "request_shape_asserted": router.assert_shape,
        "request_shape_checks_passed": router.shape_ok,
        # session-28 D1 item 2 — the per-arm [extraction] deltas build_context applied.
        "arm_extraction_flags": ARM_EXTRACTION_FLAGS[args.arm],
    }
    if router.assert_shape and router.shape_ok != router.calls:
        die(
            f"request-shape accounting mismatch: {router.shape_ok} checks passed vs "
            f"{router.calls} routed calls — the delta-4 guard did not cover every request"
        )
    if mode == "run" and router.assert_shape and router.shape_ok == 0:
        die(
            "VACUOUS delta-4 guard: zero requests were shape-checked. A run that made no "
            "generation is not a measurement."
        )
    print(
        f"\nrequest shape: {router.shape_ok}/{router.calls} generations carried "
        f"response_format(json_schema,strict) + cache:{{no-cache:true}}; "
        f"endpoint split {dict(router.by_endpoint)}; semaphore waits {router.waits}",
        flush=True,
    )
    emit_outputs(
        mode, args.arm, args.passes, doc, canon_text, ctx, prep, rec.failures, extras, meta
    )
    print("done.", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
