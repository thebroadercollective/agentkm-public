"""XC2 STEP 1 — RUN: one gateway alias through the FULL production document path on every XC2-DS-1 passage.

    PYTHONPATH=<km>/src:<km>/eval/tools python -m xc2.run run --model <alias> --label <name> --reps 2 \\
        --out <run root> [--dry-run] [--derived-toml PATH] [--deployed-toml PATH]
    PYTHONPATH=... python -m xc2.run run --base-url http://<lan host>:<port>/v1 --model <served model name> \\
        --label <name> --reps 2 --out <run root> [--max-concurrency N] [--reasoning-off-body JSON] [--dry-run]
    PYTHONPATH=... python -m xc2.run export-fmg --predictions <file> --view union|pass1 --out <file>

CANDIDATE MODE (owner R-144-13, session 144; ``--base-url``): an ad-hoc evaluation of ANY OpenAI-compatible engine
on the local network, gateway or direct. Production's own extraction path and prompts (D3 unchanged); the extraction
endpoint is moved IN PROCESS (a derived config object: the served model name as [extraction].endpoint, the URL as
the client's base, no dispatcher); nothing in km.toml, an alias, a dispatcher row or the serve record changes. The
production-routing doors are not run (CANDIDATE_DOORS lists what is removed and kept); the identity and window
doors read the engine itself (``candidate_identity``). ``--max-concurrency`` is a HARD ceiling on in-flight requests
(a semaphore every call passes, the support judge's included); without it the engine-reported max_num_seqs, else
DEFAULT_MAX_CONCURRENCY. The per-call record (``calls.jsonl``: model, url, finish / stop reason, token counts,
request and system sha256; no text) and the gateway-ledger module's own rows sit in the run directory as on the
production path. Runbook: eval/tools/xc2/CANDIDATE-RUNBOOK.txt.

Owner R-143-92 / R-143-96 (the full production path for the baseline of record and every candidate), R-143-94 (the
current production prompt, by mechanism). Binding text: PREREG-xc2-two-readings-DRAFT.txt sections 3, 7 and 12 and
REUSE-DESIGN-R-143-92.txt section 3 (lane s143-xcheck2). Build lane: s143-xc2run (B1 + B4).

THE PATH (path P). Each passage is a ONE-CHUNK document built exactly as kmeval's extract run builds its documents
(``modeleval/kmeval/suites/extract/run.py:build_inputs``, imported, never copied) and handed to production's
``km.claims.extract.prepare_extract``: the deployed mode decides the passes (today three unit-indexed claim passes at
phases 0, 1, 2 and the relation step), the support validator and judge run as deployed, and the STORED UNION (the
converged ``chunk_extractions`` payload, pre-resolve) is what is persisted. Each union claim carries its
``sighting_passes``, so PASS 1 alone is the union's claims sighted in valid pass 1 (defined only while the scope vote
and the canonicaliser are off, which run.json records). The doc and chunk ids are uuid5 of the dataset id and the
passage id: the chunk id is rendered into the prompt, so the request bytes are the same for every model and run.
No database is opened (the config's DSN is dropped and ``psycopg.connect`` refuses in-process); nothing is written
under /srv/km (the gateway ledger and the claim capture are pointed into the run directory).

THE DOORS (PREREG section 12; each a refusal before any model call unless marked VOID, each result in run.json):
  D2 the model is the only variable: the run's km.toml is DERIVED from the deployed one (``km.common.config``'s
     DEFAULT_TOML of the imported tree unless ``--deployed-toml``) by setting [extraction].endpoint / endpoints to the
     alias (left as deployed when the alias IS the deployed endpoint) and [extraction].claim_capture_dir into the run
     directory; ``--derived-toml`` may supply one instead. The structural diff of the two parsed documents may hold
     ONLY those keys, an ADDED row keyed by the alias in [hosts.map] / [hosts.urls] / [dispatch.engines] /
     [llm.reasoning.models], and an ADDED [llm.reasoning.profiles.<new name>] whose off / on tables carry reasoning
     keys only (chat_template_kwargs, reasoning_effort, thinking_token_budget); any other key refuses. "Deployed" is
     the MAIN checkout at its HEAD (review ruling 1): without ``--deployed-toml`` the imported tree's km.toml must
     equal the main checkout's byte for byte, and a non-dry run refuses a dirty tool tree; the import closure (every
     km.* / kmeval.* module loaded, with its sha256) is in run.json for the compare step's D1. The alias rows of
     the deployed endpoint and of the alias are printed side by side.
  D3 same prompt, same mode, by mechanism: production's own functions render the claims-pass and relation-step
     prompts and read the claim stamp, pass count, support levers and scope levers from the DEPLOYED config and from
     the DERIVED one; any difference refuses. At run time every claims-pass request's system message must hash to the
     deployed render and every relation-step request's to its render, else the run is VOID.
  D4 the support judge's model: every judge call's requested model and placed engine are recorded and stated (the
     judge follows [extraction].endpoint, so a candidate is "extractor + its own judge" — the PIPELINE arm; PREREG r2
     adds the EXTRACTOR-ONLY arm, ``--support-judge production``: the judge's calls go to the deployed
     [extraction].endpoint alias, each admitted and placed by km-dispatch (PLANE.06; review M1) on their own client
     and stated cap, and a judge call that names or lands on anything outside production's routed set, or whose
     placed engine is unread, voids).
  PLACEMENT (VOID): the dispatcher places a request on any engine of the requested alias's CAPABILITY, so a
     candidate that shares production's capability could be served by production's engine. Every call's placed
     engine (the client's X-KM-Endpoint read, and every row of the run's own gateway ledger) must be one of the
     routed aliases, else the run is VOID.
  IDENTITY (PLANE.24): each routed alias's ENGINE-REPORTED identity (``km.common.serving.engine_serve_identity``) is
     read before the first call (unread refuses) and after the last; a moved compared field, an unread end read, or
     a compared field read at the start and unread at the end makes the run VOID. The reads are GETs to the engine
     host (no inference), a recorded deviation from PLANE.10 accepted for this dev-box tool (review ruling 3; a REV.08
     proposal is in the lane REPORT); on a gateway-only deployment the read fails and the run refuses.
  ADMISSION (PLANE.06): KM_DISPATCH_URL must be set (every request self-admits); KM_EXTRACT_ENDPOINT,
     KM_WORKER_INSTANCE must be unset and KM_SYSTEM_PHASE unset or equal to the run's [system].phase (each moves
     the path otherwise); the gateway ledger must be on. A candidate routes to its alias ALONE and the production alias
     keeps the deployed routing (anything else would let the placement door accept another engine).

  WINDOW (review M1): every routed alias's engine-reported max_model_len must be at least the deployed
     [extraction].context_window_tokens (production budgets every request from it), else the run refuses: a serve
     below the window answers every claims request with a context-overflow 400 that production contains, and the run
     would read as "extracted nothing".

OUTCOMES (PREREG section 7; the dispositions the review ruled):
  * a transport or gateway error, ANY failed call other than an empty answer (a contained context-overflow 400
    included: on XC2-DS-1 no 400 can be a property of the model when the engine holds the window), any final non-ok
    row in the run's ledger: the run is VOID (NO READING); submission stops, work in flight drains, the predictions
    are kept, run.json and a ``VOID`` file beside them say so, and ``export-fmg`` refuses the run;
  * a call that failed and then succeeded on the client's retry: NOT void (the answer is the model's, the retry is
    production's client); counted per call class and alias in run.json (``retried_attempts``);
  * an empty answer after the budget retry (``LLMEmptyAnswer`` out of ``prepare_extract``): a counted CUT, the
    passage an EMPTY ITEM (its key facts MISSED), printed per language; the passage's earlier passes are NOT kept
    (production fails the job there, so nothing was staged); an empty answer inside the support judge is
    production's no-answer (the claim keeps its validator verdict), counted in the staging block;
  * a call cut at the token budget or stopped by the repetition guard: NOT void; the passage keeps what was staged;
    counted per language (review m13 / fold F9: running away is the model's property; no re-run);
  * a passage with fewer valid passes than the deployed count: counted per language.

WHAT A CANDIDATE NEEDS SERVED (review ruling 2; the production baseline needs none of it):
  (a) its weights on their own engine behind the LiteLLM gateway under a stable alias;
  (b) the alias in the DEPLOYED km.toml [hosts.map] / [hosts.urls] / [dispatch.engines] with a dispatcher CAPABILITY
      no production extract engine carries. ``km.dispatch.config.CAPABILITIES`` is code-closed, so a new capability
      is a FULL-tier src change plus the km-dispatch restart (DEP.07); a row added only in a derived km.toml reaches
      the client, never the running dispatcher (which answers 409 and voids). The plan REFUSES a candidate with no
      deployed [dispatch.engines] row or one that shares a production extract engine's capability;
  (c) a serve-arrangement entry stating its max_num_seqs (`km serve-arrangement set`);
  (d) max_model_len >= [extraction].context_window_tokens (the WINDOW door);
  (e) a reasoning profile if its serve does not read the Qwen chat-template switch (an added profile may carry
      reasoning keys only: D2).

FAN-OUT (OI-390, PLANE.13): (passage, rep) units run through ``km.common.bounded_run`` at k = the SUM of the stated
``max_num_seqs`` of the routed aliases in the serve arrangement (``km serve-arrangement``'s record; an alias with no
entry refuses); k, its source and the peak in-flight are in run.json. Each unit holds about one request at a time
(one chunk = one request per pass), so k units keep each engine at its stated width.

OUTPUT (LANE.09: text-bearing, under local-only): ``<out>/local-only/<label>/<run id>/`` holds
``<run id>.xc2-predictions.jsonl`` (HARNESS SHAPE, one line per (passage, rep): the FM-G fields + polarity, scope,
the passes that produced each fact, the stage counters and the staging block: emitted, dropped by grounding / the
support validator, judged / kept by the judge, stored), ``<run id>.calls.jsonl`` (one row per model call: unit,
model, placed engine, system/request sha256, finish/stop reason — no text), ``run.json``, the derived km.toml,
``gateway-ledger/`` and ``claimcapture/``. A run directory is never overwritten.

``--dry-run`` makes ZERO model calls and no network read at all (PLANE.18: the identity and dispatcher reads are
listed as skipped): it runs the dataset door, D2, D3's config half and the width, and prints what would run.

PROMPT-ARM MODE (TASKPLAN-XB2 r2 3.1, 3.2; session 146 B2, task XB2-A; ``--arm-file F --arm T|X``): Leg S of the
extraction-prompt test. The arm file (``xprompt.arms``, schema xp-arms/1) is CHECKED under the deployed km.toml
before any call (``Arms.check``: each arm's renders and schemas re-made by the arm's own functions hash to the file;
a problem refuses, exit 2). ``prepare_extract`` gets the arm's ``prompt_variant``, and arm T the base by name ("r5a",
ADOPT-XP2A D1: under a base lever arm T sends today's request bytes, the same request-sha set and the same predictions
bytes as a run without ``--arm-file``; under a variant lever it still sends the base prompts). D3's
per-call half reads the ARM (``Arms.d3_problems``: every claims and relation-step call's system sha AND guided-schema
name; a call carrying the other arm's prompt or schema name makes the run VOID). Every call's response text is kept
for ``<run id>.raw.jsonl`` and each (passage, rep) gets an ``xp-side/1`` row in ``<run id>.side.jsonl``
(``xprompt.sidefile``); the predictions file keeps the harness shape unchanged. run.json adds the arm, the arm
file's sha256, the adapter (``live``; a test seam says ``stub``), ``of_record``, the peak of in-flight requests and the
LAUNCH STAMP (deployed km.toml sha256, lane head, and with ``--prereg-tag T --prereg-path P`` the sha256 of
``git show T:P``). ``--limit-units N`` runs the first N units of a seeded order that interleaves the languages (a
THROWAWAY root only: run.json ``limit_units`` N and ``of_record`` false; every read tool refuses it without
``--not-a-reading``). Without ``--arm-file`` nothing of the above runs and the tool is today's.

CANDIDATE ARMS (owner R-146-46; lane s146-xc3arms): a candidate's arm file (``xprompt.arms write --variant``) makes
arm X the candidate; ``--arm X`` runs it exactly as xp1's X. ``--reference-identity F`` (repeatable; a run.json or
leg.json of the runs this one is read beside) compares the engine identity read at the start with each file's
``identity_start``, field by field: a difference, an alias missing or unread, prints every compared field and REFUSES
before any call (exit 2, for the controller to rule; PLANE.07, PLANE.24, EVAL.28); run.json records the reading.
``--ceiling-waived-by R-146-46`` (the owner: no spend cap on local models): the runtime door counts and prints, and
refuses no call (recorded in run.json ``call_ceiling.waived_by``).

THE RUNTIME CALL DOOR (prompt-arm mode; card r1 m8, rules ``call_ceiling.runtime``, D-1391): ``--spent N`` (REQUIRED in
a live arm run and in the CLI's ``--dry-run`` of one, else exit 2) = the calls this test already spent at this serve (``xb2_launch.sh spent``). Every call
passes ``xprompt.legr_run.BudgetGate`` (XB2-B's ``CallBudget`` and ledger count, reused): a call is counted when SENT
and none starts when ledger rows + in flight + 1 would pass ``call_ceiling.approved_calls`` (read from the rules data,
``--rules``). A unit whose call was refused is CEILING-CUT (never a raise, never a void: its sent calls stay in
calls.jsonl, it writes no prediction, side or raw row); no new unit starts; in-flight units finish; the run ends
INCOMPLETE (run.json ``incomplete`` true, ``of_record`` false, ``call_ceiling`` the count; every read tool refuses it:
Leg S's NO READING; exit 3) and the count prints (OWN.01). The door adds no byte to any request.

CALL ROWS (every mode): besides the fields above, each row of ``calls.jsonl`` carries the guided-schema name, the
repetition guard sent, the latency in ms, the response sha256 and, on a length end, production's extraction cut screen
(an enum family and run tokens, never text); a call that RAISED keeps its row (``ok`` false, ``error`` its class,
``raised`` true) and, for the client's empty-content length end (``LLMEmptyAnswer``), the finish reason and retry
budget the exception names.

Exit: 0 done (a VOID run, and a run the runtime call door cut INCOMPLETE, exit 3); 2 refused before any model call.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import hashlib
import importlib
import json
import os
import re
import secrets
import sys
import threading
import time
import tomllib
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from xc2 import dataset as ds

REPO = Path(__file__).resolve().parents[3]
MODELEVAL = REPO / "modeleval"

SCHEMA = "xc2-harness-1"
UUID_NS = uuid.uuid5(uuid.NAMESPACE_URL, f"agentkm:xc2:{ds.DATASET_ID}")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

#: D2: the keys that route the extraction call, and the one output-location key
ROUTE_KEYS: tuple[tuple[str, ...], ...] = (("extraction", "endpoint"), ("extraction", "endpoints"))
OUTPUT_KEYS: tuple[tuple[str, ...], ...] = (("extraction", "claim_capture_dir"),)
#: D2: tables in which an ADDED row keyed by the alias is allowed (never a changed row)
ALIAS_TABLES: tuple[tuple[str, ...], ...] = (
    ("hosts", "map"),
    ("hosts", "urls"),
    ("dispatch", "engines"),
    ("llm", "reasoning", "models"),
)
#: D2: an ADDED profile (a name the deployed table does not hold) is allowed
NEW_PROFILE_TABLE: tuple[str, ...] = ("llm", "reasoning", "profiles")
#: D2 (review m2): the request-body keys an ADDED profile's off / on tables may carry (reasoning switches only: a
#: sampling field there would be a second variable)
REASONING_BODY_KEYS = frozenset(
    {"chat_template_kwargs", "reasoning_effort", "thinking_token_budget"}
)
REASONING_PROFILE_KEYS = frozenset({"can_disable", "budget_field"})
#: env that moves the path (refused)
REFUSED_ENV = ("KM_EXTRACT_ENDPOINT", "KM_WORKER_INSTANCE", "KM_SYSTEM_PHASE")
#: the ledger unit classes of the extraction path
CLAIMS_PREFIX = "extract:p"
RELSTEP_PREFIX = "extract:step:"
JUDGE_PREFIX = "support_judge:"

_MISSING = object()


class Refusal(Exception):
    """A refusal before any model call (exit 2)."""


def kmeval(name: str) -> Any:
    """A kmeval module (``modeleval/`` is its own tool tree on km's venv, not on km's path; convask's pattern)."""
    if str(MODELEVAL) not in sys.path:
        sys.path.insert(0, str(MODELEVAL))
    return importlib.import_module(name)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ======================================================================================================== D2: config


def leaves(doc: Any, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    """Every leaf of a parsed TOML document (a list is a leaf), keyed by its dotted path."""
    if isinstance(doc, Mapping):
        out: dict[tuple[str, ...], Any] = {}
        for k, v in doc.items():
            out.update(leaves(v, (*path, str(k))))
        if not doc and path:
            out[path] = {}
        return out
    return {path: doc}


def config_diff(deployed: Mapping[str, Any], derived: Mapping[str, Any]) -> list[dict[str, Any]]:
    a, b = leaves(deployed), leaves(derived)
    out = []
    for key in sorted(set(a) | set(b)):
        va, vb = a.get(key, _MISSING), b.get(key, _MISSING)
        if va is _MISSING or vb is _MISSING or type(va) is not type(vb) or va != vb:
            out.append(
                {
                    "key": ".".join(key),
                    "path": list(key),
                    "deployed": None if va is _MISSING else va,
                    "derived": None if vb is _MISSING else vb,
                    "added": va is _MISSING,
                    "removed": vb is _MISSING,
                }
            )
    return out


def _get(doc: Mapping[str, Any], path: Sequence[str]) -> Any:
    cur: Any = doc
    for p in path:
        if not isinstance(cur, Mapping) or p not in cur:
            return _MISSING
        cur = cur[p]
    return cur


def d2_problems(
    diff: Sequence[Mapping[str, Any]], alias: str, deployed: Mapping[str, Any]
) -> list[str]:
    """Every differing key that is not allowed (D2). Empty = the model is the only variable."""
    problems = []
    for row in diff:
        key = tuple(row["path"])
        if key in ROUTE_KEYS or key in OUTPUT_KEYS:
            continue
        ok = False
        for t in ALIAS_TABLES:
            if (
                key[: len(t)] == t
                and len(key) > len(t)
                and key[len(t)] == alias
                and _get(deployed, key[: len(t) + 1]) is _MISSING
            ):
                ok = True
        t = NEW_PROFILE_TABLE
        if (
            key[: len(t)] == t
            and len(key) > len(t) + 1
            and _get(deployed, key[: len(t) + 1]) is _MISSING
        ):
            field_ = key[len(t) + 1]
            if field_ in REASONING_PROFILE_KEYS and len(key) == len(t) + 2:
                ok = True
            elif (
                field_ in ("off", "on")
                and len(key) > len(t) + 2
                and key[len(t) + 2] in REASONING_BODY_KEYS
            ):
                ok = True
        if not ok:
            problems.append(
                f"{row['key']}: deployed {row['deployed']!r} -> derived {row['derived']!r}"
            )
    return problems


def derive(deployed: Mapping[str, Any], alias: str, capture_dir: str) -> dict[str, Any]:
    """The run's km.toml document: the deployed one with ONLY the routing (and the capture location) moved."""
    doc = copy.deepcopy(dict(deployed))
    ext = doc.setdefault("extraction", {})
    if alias != ext.get("endpoint"):
        ext["endpoint"] = alias
        ext["endpoints"] = [alias]
    ext["claim_capture_dir"] = capture_dir
    return doc


def routed_aliases(doc: Mapping[str, Any]) -> tuple[str, ...]:
    ext = doc.get("extraction") or {}
    names = [
        str(ext.get("endpoint") or "km-extract-1"),
        *[str(x) for x in ext.get("endpoints") or []],
    ]
    return tuple(dict.fromkeys(names))


def alias_rows(doc: Mapping[str, Any], alias: str) -> dict[str, Any]:
    """The alias-keyed rows the D2 report prints side by side (deployed endpoint vs the run's alias)."""
    out = {}
    for t in ALIAS_TABLES:
        v = _get(doc, (*t, alias))
        out[".".join(t)] = None if v is _MISSING else v
    return out


def dumps_toml(doc: Mapping[str, Any], header: str) -> str:
    """kmeval's proven serialiser (round-trips or raises)."""
    return kmeval("kmeval.kmpin").dumps_toml(doc, header)


# ======================================================================================================== D3: profile


def extraction_profile(doc: Mapping[str, Any], prompt_variant: str | None = None) -> dict[str, Any]:
    """What production's own functions say the extraction call is under ``doc`` (D3, by mechanism; R-143-94).

    ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A D4 and its registry row (i)): the claims prompt is resolved by
    production's ONE resolution point, ``unit_extract.effective_variant(ext, prompt_variant)``: ``None`` follows the
    km.toml lever (what a call with no keyword sends: production's path); ``unit_extract.BASE_PROMPT`` ("r5a") is the
    base prompts whatever the lever says (arm T of the prompt-arm tools); a variant name is that variant."""
    from km.claims import extract as ex
    from km.claims import unit_extract as ue
    from km.claims.prompt import render_extractor_prompt

    toml = dict(doc)
    ext = ex._ext_cfg(toml)  # the stage's own [extraction] reader
    mode = ue.unit_mode(ext)
    # refuses an unknown name, or a variant with the mode off (before any render)
    variant = ue.effective_variant(ext, prompt_variant)
    if mode is not None and variant is not None:
        from km.claims import unit_extract_xp1 as xp1

        ue.require_preconditions(ext)
        claims_prompt = xp1.render_unit_prompt(toml, variant)
        relstep = xp1.render_relation_step_prompt(toml, variant) if mode.relation_step else None
    elif mode is not None:
        ue.require_preconditions(ext)
        claims_prompt = ue.render_unit_prompt(toml)
        relstep = (
            ue.render_relation_step_prompt(toml, mode.relation_step_prompt)
            if mode.relation_step
            else None
        )
    else:
        claims_prompt = render_extractor_prompt(toml)
        relstep = None
    validator, judge = ex._support_levers(ext)
    scope_vote = bool(ext.get("scope_vote_enabled"))
    canonicalize = scope_vote or bool(ext.get("scope_vocabulary_enforced"))
    return {
        "unit_indexed": mode is not None,
        "claims_prompt_sha256": sha256_text(claims_prompt),
        "relation_step": bool(mode and mode.relation_step),
        "relation_step_prompt": mode.relation_step_prompt if mode else None,
        "relation_step_prompt_sha256": sha256_text(relstep) if relstep is not None else None,
        "claim_stamp": str(ext["extractor_version"]),
        "passes_min": int(ext["passes_min"]),
        "passes_max": int(ext["passes_max"]),
        "batch_chunks_max": int(ext["batch_chunks_max"]),
        "temperature": float(ext["temperature"]),
        # R-144-15: the output budget is the window alone (window - margin - prompt); no fixed cap
        "context_window_tokens": int(ext["context_window_tokens"]),
        "context_margin_tokens": int(ext["context_margin_tokens"]),
        "guided_json_enabled": bool(ext.get("guided_json_enabled")),
        "support_validator": validator,
        "support_judge": judge,
        "scope_vote_enabled": scope_vote,
        "scope_canonicalizer": canonicalize,
        "pass1_view_defined": not scope_vote and not canonicalize,
    }


# ======================================================================================================== width


def width_from_arrangement(
    aliases: Sequence[str], doc: Mapping[str, Any], arrangement_file: Path | None = None
) -> dict[str, Any]:
    """k = the sum of the stated ``max_num_seqs`` over the routed aliases (the owner's stated serve, R-142-98)."""
    from km.dispatch.arrangement import ArrangementError, arrangement_path, load_arrangement

    path = arrangement_file or arrangement_path(doc)
    try:
        arr = load_arrangement(path)
    except ArrangementError as exc:
        raise Refusal(f"the serve arrangement is unusable: {exc}") from exc
    if arr is None:
        raise Refusal(
            f"no serve arrangement at {path} (`km serve-arrangement set` states each engine's cap)"
        )
    caps, entries = {}, {}
    for a in aliases:
        e = arr.entry(a)
        if e is None:
            raise Refusal(
                f"{a!r} has no entry in the serve arrangement {path}: the owner states its serve first "
                "(`km serve-arrangement set`); no width is invented"
            )
        caps[a] = int(e.max_num_seqs)
        entries[a] = {
            "max_num_seqs": e.max_num_seqs,
            "stated_at": e.stated_at,
            "source": e.source,
            "identity": dict(e.identity) if e.identity else None,
        }
    return {
        "k": sum(caps.values()),
        "source": "serve-arrangement",
        "arrangement_path": str(path),
        "arrangement_updated_at": arr.updated_at,
        "caps": caps,
        "entries": entries,
    }


# ======================================================================================================== the document


def passage_item(p: ds.Passage) -> Any:
    """The passage as a kmeval ``ExtractItem`` (unvalidated construct: kmeval's Language literal has no fa / mixed;
    ``build_inputs`` reads attributes only). Ids are uuid5 of the dataset and passage, so the request bytes are stable."""
    packs = kmeval("kmeval.packs")
    doc_id = uuid.uuid5(UUID_NS, f"doc:{p.pid}")
    chunk_id = uuid.uuid5(UUID_NS, f"chunk:{p.pid}")
    chunk = packs.ChunkRec.model_construct(
        chunk_id=str(chunk_id),
        seq=0,
        kind="text",
        language=p.language,
        section=None,
        text=p.text,
        char_start=0,
        char_end=len(p.text),
        token_count=None,
        page=None,
    )
    return packs.ExtractItem.model_construct(
        suite="extract",
        item_id=p.pid,
        doc_id=str(doc_id),
        doc_sha256=sha256_text(p.text),
        source_type=p.source_type,
        reference_plane=False,
        language=p.language,
        topic="synthetic",
        canon_text=p.text,
        canon_base=0,
        chunks=[chunk],
        known_attributes=[],
        known_concepts=None,
        scored_chunk_ids=[str(chunk_id)],
        empty_expected=[],
        gold=[],
        tags=[],
    )


# ======================================================================================================== the client


def call_class(unit: str | None) -> str:
    if not unit:
        return "unknown"
    if unit.startswith(RELSTEP_PREFIX):
        return "relation_step"
    if unit.startswith(CLAIMS_PREFIX):
        return "claims"
    if unit.startswith(JUDGE_PREFIX):
        return "judge"
    return "other"


class RecordingLLM:
    """One passage's view of the shared client: forces the gateway cache bypass (EVAL.18) and records every call
    (unit, model, placed engine, system / request sha256, finish / stop reason; never text). Calls made on the
    extraction path's own pool threads reach it too, so the record is per passage. ``last_endpoint`` is delegated
    both ways (``extract._clear_last_endpoint`` assigns it): a shadowing attribute would blind the attribution."""

    def __init__(
        self,
        inner: Any,
        gate: ConcurrencyGate | None = None,
        url: str | None = None,
        judge: JudgeRoute | None = None,
        *,
        capture: bool = False,
        inflight: InFlight | None = None,
    ) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_lock", threading.Lock())
        object.__setattr__(self, "calls", [])
        #: candidate mode: the hard in-flight ceiling every call passes, and the engine URL each row records
        object.__setattr__(self, "_gate", gate)
        object.__setattr__(self, "_url", url)
        #: PREREG r2 extractor-only arm: the support judge's calls go to production's model on their own client
        object.__setattr__(self, "_judge", judge)
        #: prompt-arm mode (TASKPLAN-XB2 3.2): keep each call's response TEXT and request shape for raw.jsonl
        object.__setattr__(self, "_capture", capture)
        #: an observational in-flight counter shared by every unit's recorder (the run's peak; no ceiling)
        object.__setattr__(self, "_inflight", inflight)

    @property
    def last_endpoint(self) -> str | None:
        return self._inner.last_endpoint

    @last_endpoint.setter
    def last_endpoint(self, value: str | None) -> None:
        self._inner.last_endpoint = value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "last_endpoint":
            self._inner.last_endpoint = value
        else:
            setattr(self._inner, name, value)

    def generate_verbose(
        self, messages: list[dict], *, extra_body: dict | None = None, **kw: Any
    ) -> Any:
        from xprompt import sidefile

        from km.common import gateway_ledger

        body = dict(extra_body or {})
        body["cache"] = {"no-cache": True}
        system = next((m.get("content") for m in messages if m.get("role") == "system"), None)
        shape = sidefile.request_shape(messages, extra_body)
        rec: dict[str, Any] = {
            "unit": gateway_ledger._unit.get(),  # the extract path's own request-unit tag
            "model": kw.get("model"),
            "system_sha256": sha256_text(system) if isinstance(system, str) else None,
            "request_sha256": sha256_text(json.dumps(messages, sort_keys=True, ensure_ascii=False)),
            "max_tokens": kw.get("max_tokens"),
            "schema_name": shape["schema_name"],
            "guard_sent": shape["guard_sent"],
        }
        if self._capture:
            rec.update(
                chunk_ids=shape["chunk_ids"],
                schema_units=shape["schema_units"],
                marker_units=shape["marker_units"],
            )
        rec["class"] = call_class(rec["unit"])
        client, gate = self._inner, self._gate
        if self._judge is not None and rec["class"] == "judge":
            # the extractor-only arm (PREREG r2 section 12 D4): production's alias on the gateway client, under
            # production's stated cap; the requested model is rewritten, everything else of the call is the path's
            client, gate = self._judge.client, self._judge.gate
            kw = {**kw, "model": self._judge.model}
            rec["model"] = self._judge.model
            rec["url"] = self._judge.url
            rec["judge_arm"] = "production"
        elif self._url is not None:
            rec["url"] = self._url
        client.last_endpoint = None  # a reused pool thread never lends this call a stale engine
        t0 = time.monotonic()
        inflight = self._inflight
        if inflight is not None:
            inflight.enter()
        try:
            if gate is not None:
                with gate:
                    out = client.generate_verbose(messages, extra_body=body, **kw)
                    usage = getattr(client, "last_usage", None)
            else:
                out = client.generate_verbose(messages, extra_body=body, **kw)
                usage = getattr(client, "last_usage", None)
        except Exception as exc:
            # a call that RAISED keeps its row (card XPROMPT 13 C3): its class, and what an empty-content length end
            # still names (the finish reason, the retry budget)
            rec.update(ok=False, error=type(exc).__name__, engine=client.last_endpoint)
            rec.update(sidefile.raised_fields(exc))
            rec["latency_s"] = round(time.monotonic() - t0, 3)
            rec["latency_ms"] = round((time.monotonic() - t0) * 1000)
            with self._lock:
                self.calls.append(rec)
            raise
        finally:
            if inflight is not None:
                inflight.exit()
        text, finish, stop = out
        usage = usage if isinstance(usage, Mapping) else {}
        rec.update(
            ok=True,
            error=None,
            finish_reason=finish,
            stop_reason=stop,
            engine=client.last_endpoint,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            response_sha256=sha256_text(text) if isinstance(text, str) else None,
            cut_screen=sidefile.cut_screen(text, finish),
        )
        rec["latency_s"] = round(time.monotonic() - t0, 3)
        rec["latency_ms"] = round((time.monotonic() - t0) * 1000)
        if self._capture:
            rec["response"] = text
        with self._lock:
            self.calls.append(rec)
        return out

    def generate(self, messages: list[dict], *, extra_body: dict | None = None, **kw: Any) -> str:
        text, _f, _s = self.generate_verbose(messages, extra_body=extra_body, **kw)
        return text


# ======================================================================================================== one unit


HARNESS_CLAIM_FIELDS = (
    "entity_surface",
    "attribute_surface",
    "value_raw",
    "value_type",
    "modality",
    "quote",
    "char_start",
    "char_end",
    "polarity",
    "scope",
    "attribute_hint",
    "value_norm",
    "source_confidence",
)
FMG_FIELDS = (
    "entity_surface",
    "attribute_surface",
    "value_raw",
    "value_type",
    "modality",
    "quote",
    "char_start",
    "char_end",
)


def harness_claim(staged: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: staged.get(k) for k in HARNESS_CLAIM_FIELDS}
    out["scope"] = dict(staged.get("scope") or {})
    out["passes"] = sorted(int(x) for x in staged.get("sighting_passes") or [])
    sup = staged.get("support")
    out["support_verdict"] = sup.get("verdict") if isinstance(sup, Mapping) else None
    return out


def staging(counters: Mapping[str, Any], n_stored: int) -> dict[str, int]:
    """What production's staging did to the model's claims, from the stage's own counters (summed over the passes;
    a key absent from the counters is zero): emitted, dropped by grounding, dropped by the support validator,
    judged and kept (acted) by the support judge, and stored in the union."""

    def n(key: str) -> int:
        return int(counters.get(key) or 0)

    return {
        "emitted": n("raw_claims"),
        "grounding_failures": n("grounding_failures"),
        # of which (validator v2 counts its drops among the grounding failures)
        "support_dropped": sum(
            int(v or 0) for k, v in counters.items() if str(k).startswith("support_drop.")
        ),
        "support_partial": n("support_partial"),
        "judge_calls": n("support_judge.calls"),
        "judge_judged": n("support_judge.judged"),
        "judge_kept": n("support_judge.acted"),
        "stored_in_union": int(n_stored),
    }


def _numeric(d: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        str(k): v
        for k, v in (d or {}).items()
        if isinstance(v, int | float) and not isinstance(v, bool)
    }


def call_summary(calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_class = Counter(str(c.get("class")) for c in calls)
    return {
        "n": len(calls),
        "by_class": dict(sorted(by_class.items())),
        # over the calls that RETURNED: a raised call's row may name the finish its exception reports (an empty-
        # content length end, TASKPLAN-XB2 3.2), which today's counts never held
        "length_cuts": sum(1 for c in calls if c.get("ok") and c.get("finish_reason") == "length"),
        "repetition_stops": sum(
            1 for c in calls if c.get("ok") and c.get("stop_reason") == "repetition_detected"
        ),
        "errors": sum(1 for c in calls if not c.get("ok")),
    }


def unit_row(
    p: ds.Passage, rep: int, label: str, alias: str, prep: Any, calls: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The HARNESS-SHAPE line of one (passage, rep) from production's ExtractPrep."""
    claims: list[dict[str, Any]] = []
    for _cid, payload in sorted(prep.payloads.items(), key=lambda kv: str(kv[0])):
        claims.extend(harness_claim(c) for c in payload.get("claims") or [])
    claims.sort(
        key=lambda c: (
            c["char_start"],
            c["char_end"],
            json.dumps(c, sort_keys=True, ensure_ascii=False),
        )
    )
    passes = [
        {
            "pass_no": r.pass_no,
            "valid_pass_no": r.valid_pass_no,
            "phase": r.phase,
            "invalid_pass": r.invalid_pass,
            "claims_emitted": r.claims_emitted,
            "claims_new": r.claims_new,
            "truncation_failures": r.truncation_failures,
        }
        for r in prep.pass_records
    ]
    rel = prep.relation_step if isinstance(prep.relation_step, Mapping) else None
    return {
        "schema": SCHEMA,
        "dataset": ds.DATASET_ID,
        "pid": p.pid,
        "rep": rep,
        "arm": label,
        "model": alias,
        "language": p.language,
        "source_type": p.source_type,
        "claims": claims,
        "n_passes": int(prep.n_passes),
        "stop_reason": prep.stop_reason,
        "pass_records": passes,
        "counters": _numeric(prep.doc_counters),
        "staging": staging(_numeric(prep.doc_counters), len(claims)),
        "relation_step": _numeric(rel) if rel is not None else None,
        "support_validator": prep.support_validator,
        "claim_stamps": sorted(
            {
                str(pl.get("extractor_version"))
                for pl in prep.payloads.values()
                if isinstance(pl, Mapping)
            }
        ),
        "calls": call_summary(calls),
        "error": None,
        "cut": None,
    }


def fmg_view(row: Mapping[str, Any], view: str) -> dict[str, Any]:
    """The FM-G line the r3 scorer reads (``eval/tools/t1_w1_rescore.py:load_predictions``): the union, or the
    claims sighted in valid pass 1."""
    if view not in ("union", "pass1"):
        raise ValueError(f"view must be union or pass1, got {view!r}")
    claims = [c for c in row.get("claims") or [] if view == "union" or 1 in (c.get("passes") or [])]
    return {
        "pid": row["pid"],
        "rep": int(row["rep"]),
        "arm": f"{row['arm']}:{view}",
        "claims": [{k: c.get(k) for k in FMG_FIELDS} for c in claims],
    }


# ======================================================================================================== the checks


def d3_call_problems(calls: Sequence[Mapping[str, Any]], profile: Mapping[str, Any]) -> list[str]:
    out = []
    for c in calls:
        if c.get("class") not in ("claims", "relation_step", "judge"):
            out.append(
                f"call of unknown class {c.get('class')!r} (unit {c.get('unit')!r}): D3 cannot read it"
            )
        if c.get("class") == "claims" and c.get("system_sha256") != profile["claims_prompt_sha256"]:
            out.append(f"claims call {c.get('unit')} system sha {str(c.get('system_sha256'))[:12]}")
        if (
            c.get("class") == "relation_step"
            and c.get("system_sha256") != profile["relation_step_prompt_sha256"]
        ):
            out.append(
                f"relation-step call {c.get('unit')} system sha {str(c.get('system_sha256'))[:12]}"
            )
    return out


def _allowed(
    unit: str | None, routed: Sequence[str], judge_routed: Sequence[str] | None
) -> Sequence[str]:
    """The aliases a call of this unit may name and land on: the run's routed set, except the support judge's calls
    in the extractor-only arm, which go to production's routed set ALONE (a judge call on the candidate voids)."""
    return judge_routed if judge_routed is not None and call_class(unit) == "judge" else routed


def placement_problems(
    calls: Sequence[Mapping[str, Any]],
    routed: Sequence[str],
    require_engine: bool,
    judge_routed: Sequence[str] | None = None,
    *,
    judge_require_engine: bool = False,
) -> list[str]:
    """``judge_require_engine`` (the extractor-only arm, review m8): a judge call goes through km-dispatch, so its
    placed engine is READ and must be in production's routed set — an unread one is a problem, like on the
    production path."""
    out = []
    for c in calls:
        ok_set = _allowed(c.get("unit"), routed, judge_routed)
        judge = judge_routed is not None and call_class(c.get("unit")) == "judge"
        if c.get("model") not in ok_set:
            out.append(f"{c.get('unit')}: requested model {c.get('model')!r} not routed")
        eng = c.get("engine")
        if eng is None:
            if (judge_require_engine if judge else require_engine) and c.get("ok"):
                out.append(f"{c.get('unit')}: placed engine unread")
        elif eng not in ok_set:
            out.append(f"{c.get('unit')}: placed on {eng!r}, outside {list(ok_set)}")
    return out


def ledger_problems(
    rows: Sequence[Mapping[str, Any]],
    routed: Sequence[str],
    require_engine: bool,
    judge_routed: Sequence[str] | None = None,
    *,
    judge_require_engine: bool = False,
) -> list[str]:
    out = []
    for r in rows:
        if "chat" not in str(r.get("route") or ""):
            continue  # not a model call (the dispatcher control plane writes no row today; never judged here)
        ok_set = _allowed(r.get("unit"), routed, judge_routed)
        judge = judge_routed is not None and call_class(r.get("unit")) == "judge"
        if r.get("model") not in ok_set:
            out.append(f"ledger row model {r.get('model')!r} not routed")
        eng = r.get("engine")
        if eng is None:
            if (
                (judge_require_engine if judge else require_engine)
                and r.get("outcome") == "ok"
                and r.get("final")
            ):
                out.append("ledger row placed engine unread")
        elif eng not in ok_set:
            out.append(f"ledger row placed on {eng!r}")
        if r.get("final") and r.get("outcome") != "ok":
            # EVERY final non-ok row voids, an HTTP 400 included (review M1): production contains a context-overflow
            # 400 (bisect, then the chunk is lost), and on XC2-DS-1 one only arises from a serve below the window
            out.append(
                f"ledger final row outcome {r.get('outcome')!r} status {r.get('status')!r} ({r.get('error')})"
            )
    return out


def failed_call_problems(calls: Sequence[Mapping[str, Any]]) -> list[str]:
    """Every recorded call that FAILED, other than an empty answer after the budget retry (review M1 (b)): the
    path may contain the failure (a context-overflow 400 is bisected, a judge empty answer is a no-answer), the run
    does not."""
    return [
        f"{c.get('class')} call {c.get('unit')} failed: {c.get('error')}"
        for c in calls
        if not c.get("ok") and c.get("error") != "LLMEmptyAnswer"
    ]


def retried_attempts(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Non-final, non-ok ledger attempts (a failure the client's retry recovered), by call class and model (m5)."""
    c: Counter[str] = Counter()
    for r in rows:
        if "chat" in str(r.get("route") or "") and not r.get("final") and r.get("outcome") != "ok":
            c[f"{call_class(r.get('unit'))}:{r.get('model')}:{r.get('outcome')}"] += 1
    return dict(sorted(c.items()))


def per_language(rows: Sequence[Mapping[str, Any]], expected_passes: int) -> dict[str, Any]:
    out: dict[str, Counter[str]] = {}
    for r in rows:
        if r.get("error"):
            continue
        d = out.setdefault(str(r["language"]), Counter())
        d["units"] += 1
        d["claims"] += len(r.get("claims") or [])
        d["empty_items"] += 0 if r.get("claims") else 1
        d["empty_answer_cuts"] += 1 if r.get("cut") else 0
        calls = r.get("calls") or {}
        d["length_cuts"] += int(calls.get("length_cuts") or 0)
        d["repetition_stops"] += int(calls.get("repetition_stops") or 0)
        d["units_with_cut_or_stop"] += (
            1 if (calls.get("length_cuts") or calls.get("repetition_stops")) else 0
        )
        d["fewer_valid_passes"] += 1 if int(r.get("n_passes") or 0) < expected_passes else 0
        for k, v in (r.get("staging") or {}).items():
            d[f"staging.{k}"] += int(v or 0)
    return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


# ======================================================================================================== plan


@dataclass
class Plan:
    """Everything the run (and the dry run) decides before any model call."""

    alias: str
    label: str
    reps: int
    deployed_toml: Path
    deployed_sha256: str
    deployed_doc: dict[str, Any]
    derived_doc: dict[str, Any]
    derived_source: str
    diff: list[dict[str, Any]]
    routed: tuple[str, ...]
    profile_deployed: dict[str, Any]
    profile_derived: dict[str, Any]
    width: dict[str, Any]
    dataset: ds.Dataset
    alias_rows: dict[str, Any] = field(default_factory=dict)
    main_toml_sha256: str | None = None
    context_window_tokens: int = 0
    reference_plane_passages: int = 0
    reasoning_rows: dict[str, Any] = field(default_factory=dict)
    #: CANDIDATE MODE (owner R-144-13): the engine URL, served name, concurrency ceiling etc.; None = production path
    candidate: CandidateSpec | None = None
    #: PROMPT-ARM MODE (TASKPLAN-XB2 3.1): the checked arm file (``xprompt.arms.Arms``) and the arm run; None = today
    arms: Any = None
    arm: str | None = None
    #: ``--limit-units N`` (a throwaway root: of_record false): the explicit (rep, pid) units; None = every unit
    limit_units: int | None = None
    unit_list: list[tuple[int, str]] | None = None
    #: the LAUNCH STAMP's PREREG part (``--prereg-tag`` / ``--prereg-path``): {tag, path, sha256}; None = not given
    prereg: dict[str, Any] | None = None
    #: the RUNTIME CALL DOOR (``--spent``; rules ``call_ceiling``): {approved, spent, rules, rules_sha256}; None = off
    call_budget: dict[str, Any] | None = None
    #: R-146-46 candidate runs: the recorded identities (``load_reference_identity``) the start identity must equal
    reference_identity: list[dict[str, Any]] | None = None

    @property
    def units(self) -> int:
        if self.unit_list is not None:
            return len(self.unit_list)
        return len(self.dataset.passages) * self.reps

    def all_units(self) -> list[tuple[int, str]]:
        if self.unit_list is not None:
            return list(self.unit_list)
        return [(rep, p.pid) for rep in range(self.reps) for p in self.dataset.passages]

    @property
    def arm_spec(self) -> Any:
        return self.arms.arm(self.arm) if self.arms is not None and self.arm is not None else None

    @property
    def planned_calls_floor(self) -> int:
        """Claims passes + the relation step per (passage, rep), before any judge call, repair or bisect."""
        per = self.profile_deployed["passes_max"] + (
            1 if self.profile_deployed["relation_step"] else 0
        )
        return per * self.units


# ======================================================================================================== candidate mode


#: R-144-13 candidate mode: the conservative concurrency ceiling when neither the flag nor the engine states one
DEFAULT_MAX_CONCURRENCY = 8
#: the added [llm.reasoning] profile a ``--reasoning-off-body`` becomes (a D2-allowed added row)
CANDIDATE_REASONING_PROFILE = "xc2-candidate"
#: env var holding the candidate engine's API key (never recorded); unset = no key unless the URL is the gateway's
CANDIDATE_KEY_ENV = "XC2_CANDIDATE_API_KEY"
#: what candidate mode removes / keeps of the production path's doors (stated in run.json and the plan print)
CANDIDATE_DOORS = {
    "removed": [
        "dispatcher admission (KM_DISPATCH_URL ignored: a direct client, no /acquire)",
        "deployed [dispatch.engines] row and own-capability check (production routing only)",
        "serve-arrangement width (replaced by --max-concurrency / engine-reported max_num_seqs / default)",
        "placement by X-KM-Endpoint (no dispatcher places the call; every call goes to --base-url)",
        "gateway-alias requirement (the URL may be the gateway or the engine itself)",
    ],
    "kept": [
        "dataset manifest door",
        "D2 the model is the only variable (route keys, capture dir, an added reasoning profile only)",
        "D3 same prompt, same mode (config half and every call's system-prompt sha)",
        "D4 the support judge's model recorded (pipeline arm: it follows [extraction].endpoint = the candidate; "
        "extractor-only arm, --support-judge production: the deployed alias, every judge call ADMITTED and PLACED "
        "by km-dispatch (PLANE.06; KM_DISPATCH_URL required), its routed set and placed engine enforced per call and "
        "per ledger row, the judge alias's identity and WINDOW read like the candidate's)",
        "IDENTITY (PLANE.24) read from the engine before the first call and after the last",
        "WINDOW max_model_len >= [extraction].context_window_tokens",
        "env doors KM_EXTRACT_ENDPOINT / KM_WORKER_INSTANCE / KM_SYSTEM_PHASE",
        "deployed km.toml = the main checkout's; a clean tool tree",
        "no database (psycopg refuses in-process)",
        "outcome classes of PREREG section 7 (a failed call or a final non-ok ledger row voids)",
        "the LAN-only rule (INV.06: a public host refuses)",
    ],
}


@dataclass
class CandidateSpec:
    """An ad-hoc candidate engine by URL (R-144-13): no km.toml, alias, dispatcher row or serve record changes."""

    base_url: str
    model: str
    max_concurrency: int | None
    reasoning_off_body: dict[str, Any] | None
    host_addresses: list[str] = field(default_factory=list)
    #: PREREG r2 section 12 D4: "candidate" = the pipeline arm (the judge follows [extraction].endpoint = the
    #: candidate); "production" = the extractor-only arm (the judge on the deployed [extraction].endpoint alias
    #: through the gateway, its routed set and its stated cap)
    support_judge: str = "candidate"
    judge_alias: str | None = None
    judge_routed: tuple[str, ...] = ()
    judge_width: dict[str, Any] | None = None

    @property
    def arm(self) -> str:
        return "extractor-only" if self.support_judge == "production" else "pipeline"


@dataclass
class JudgeRoute:
    """The extractor-only arm's support-judge route: production's alias on its own client and gate."""

    client: Any
    gate: ConcurrencyGate
    model: str
    url: str | None


SUPPORT_JUDGE_ARMS = ("candidate", "production")


def judge_line(c: CandidateSpec) -> str:
    """The one sentence every record carries about who ran the support judge (PREREG r2 section 12 D4)."""
    if c.support_judge == "production":
        return (
            f"the production model {c.judge_alias!r} admitted and placed by km-dispatch (routed {list(c.judge_routed)}), "
            "on its own client and stated cap (extractor-only arm: READING A and B measure the candidate EXTRACTOR)"
        )
    return "follows [extraction].endpoint = the candidate (pipeline arm: extractor + its own judge)"


def lan_addresses(base_url: str) -> list[str]:
    """The URL's host must be on the local network (INV.06: nothing leaves it): every resolved address loopback or
    private, else Refusal. Returns the resolved addresses."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit

    u = urlsplit(base_url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Refusal(f"--base-url {base_url!r}: an http(s)://host:port/v1 URL")
    if u.username or u.password or u.query or u.fragment:
        raise Refusal("--base-url carries credentials, a query or a fragment: pass the key by env")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    except OSError as exc:
        raise Refusal(f"--base-url host {u.hostname!r} does not resolve: {exc}") from exc
    addrs = sorted({str(i[4][0]) for i in infos})

    def lan(a: str) -> bool:
        ip = ipaddress.ip_address(a.split("%")[0])
        return (ip.is_private or ip.is_loopback) and not (ip.is_unspecified or ip.is_link_local)

    bad = [a for a in addrs if not lan(a)]
    if not addrs or bad:
        raise Refusal(
            f"--base-url host {u.hostname!r} resolves outside the local network {bad or addrs} (INV.06; R-144-13 "
            "allows any LAN engine, never an outside one)"
        )
    return addrs


def reasoning_off_rows(model: str, off_body: Mapping[str, Any]) -> dict[str, Any]:
    """``--reasoning-off-body`` as an ADDED [llm.reasoning] profile + model row (D2 allows exactly that). Only the
    reasoning keys D2 lets a profile carry: a sampling or core key there would be a second variable."""
    if not isinstance(off_body, Mapping) or not off_body:
        raise Refusal("--reasoning-off-body must be a non-empty JSON object")
    extra = sorted(set(off_body) - REASONING_BODY_KEYS)
    if extra:
        raise Refusal(
            f"--reasoning-off-body keys {extra} are not reasoning switches (allowed: {sorted(REASONING_BODY_KEYS)}): "
            "a sampling or core field would be a second variable (D2)"
        )
    from km.common.reasoning import intent_fragment

    return {
        "profiles": {
            CANDIDATE_REASONING_PROFILE: {
                "off": copy.deepcopy(dict(off_body)),
                "on": intent_fragment(True),
            }
        },
        "models": {model: CANDIDATE_REASONING_PROFILE},
    }


def derive_candidate(
    deployed: Mapping[str, Any], model: str, capture_dir: str, off_body: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The candidate run's config DOCUMENT (in memory; written only into the run dir): the deployed one with the
    extraction route set to the served model name, the capture dir, and the optional reasoning profile."""
    doc = derive(deployed, model, capture_dir)
    if off_body is not None:
        rows = reasoning_off_rows(model, off_body)
        reasoning = doc.setdefault("llm", {}).setdefault("reasoning", {})
        if CANDIDATE_REASONING_PROFILE in (reasoning.get("profiles") or {}):
            raise Refusal(
                f"the deployed km.toml already names a profile {CANDIDATE_REASONING_PROFILE!r}"
            )
        reasoning.setdefault("profiles", {}).update(rows["profiles"])
        reasoning.setdefault("models", {}).update(rows["models"])
    return doc


def candidate_identity(
    base_url: str, model: str, api_key: str | None, *, timeout_s: float = 8.0
) -> dict[str, Any] | None:
    """The candidate's serve identity read off the ENGINE behind ``base_url`` (GETs only, no inference): the same
    record shape as ``km.common.serving.engine_serve_identity`` (so the IDENTITY and WINDOW doors read it unchanged),
    plus ``engine_max_num_seqs`` (a labelled ``vllm:*_info`` metric, else None). A direct engine URL is read at
    its ``/v1/models`` + ``/version`` + ``/metrics``; a URL whose ``/models`` row carries no ``max_model_len`` (a
    LiteLLM gateway) is read through the gateway's route (``engine_serve_identity``). Never raises; None = unread."""
    from km.common import serving
    from km.dispatch.arrangement import engine_max_num_seqs

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    base = base_url.rstrip("/")

    def get(url: str) -> Any:
        return serving.http_get_json(url, headers=headers, timeout_s=timeout_s)

    try:
        rows = serving.engine_model_rows(
            base, model, served_name=model, get=get, timeout_s=timeout_s
        )
        if len(rows) == 1 and rows[0]["max_model_len"]:
            root_url = serving._engine_root(base)
            vbody = get(root_url + serving.VERSION_PATH)
            version = vbody.get("version") if isinstance(vbody, dict) else None
            metrics = serving.http_get_text(root_url + serving.METRICS_PATH, timeout_s=timeout_s)
            samples = serving.parse_cache_config_info(metrics)
            rec: dict[str, Any] = {
                "schema": serving.SERVE_IDENTITY_SCHEMA,
                "alias": model,
                "served_id": model,
                "root": rows[0]["root"],
                "max_model_len": rows[0]["max_model_len"],
                "vllm_version": str(version) if version else None,
                "engine": root_url,
                "read_source": "direct: engine /v1/models + /version + /metrics",
                "read_at": utc_now(),
                "unreadable_residual": list(serving.SERVE_IDENTITY_UNREADABLE_RESIDUAL),
            }
            for label in ("cache_dtype", "block_size", "enable_prefix_caching"):
                values = {s.get(label) for s in samples}
                rec[label] = values.pop() if len(values) == 1 else None
            rec["engine_max_num_seqs"] = engine_max_num_seqs(metrics)
        else:
            gw = serving.engine_serve_identity(
                model, base_url=base, api_key=api_key, timeout_s=timeout_s
            )
            if gw is None:
                return None
            rec = dict(gw)
            rec["read_source"] = "gateway: " + str(rec.get("read_source"))
            metrics = (
                serving.http_get_text(
                    str(rec.get("engine") or "") + serving.METRICS_PATH, timeout_s=timeout_s
                )
                if rec.get("engine")
                else None
            )
            rec["engine_max_num_seqs"] = engine_max_num_seqs(metrics)
        rec["unread_fields"] = [
            f for f in serving.SERVE_IDENTITY_COMPARED_FIELDS if rec.get(f) is None
        ]
        return rec
    except Exception:  # noqa: BLE001 — an unreadable identity is an absence (the door refuses on it)
        return None


def candidate_width(spec: CandidateSpec, identity: Mapping[str, Any] | None) -> dict[str, Any]:
    """The HARD concurrency ceiling (owner, session 144): --max-concurrency, else the engine-reported max_num_seqs,
    else DEFAULT_MAX_CONCURRENCY. It is both the unit width and a semaphore every model call passes."""
    if spec.max_concurrency is not None:
        n, src = int(spec.max_concurrency), "flag --max-concurrency"
    elif isinstance((identity or {}).get("engine_max_num_seqs"), int):
        n, src = int(identity["engine_max_num_seqs"]), "engine-reported max_num_seqs"  # type: ignore[index]
    else:
        n, src = DEFAULT_MAX_CONCURRENCY, "default (no flag; the engine reports no max_num_seqs)"
    if n < 1:
        raise Refusal(f"max concurrency {n} < 1")
    return {
        "k": n,
        "source": src,
        "max_concurrency": n,
        "hard_ceiling": True,
        "caps": {spec.model: n},
    }


class InFlight:
    """An OBSERVATIONAL in-flight counter (no ceiling): the run's peak of concurrent model requests (PLANE.13)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.in_flight = 0
        self.peak = 0

    def enter(self) -> None:
        with self._lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)

    def exit(self) -> None:
        with self._lock:
            self.in_flight -= 1


class ConcurrencyGate:
    """A hard ceiling on in-flight model requests across every pass, the relation step and the support judge
    (all of them go through ``RecordingLLM.generate_verbose``), with the observed peak."""

    def __init__(self, n: int) -> None:
        self._sem = threading.BoundedSemaphore(n)
        self._lock = threading.Lock()
        self.n = n
        self.in_flight = 0
        self.peak = 0

    def __enter__(self) -> ConcurrencyGate:
        self._sem.acquire()
        with self._lock:
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        return self

    def __exit__(self, *_exc: Any) -> None:
        with self._lock:
            self.in_flight -= 1
        self._sem.release()


def candidate_capability_problem(deployed: Mapping[str, Any], alias: str) -> str | None:
    """Review m7 / ruling 2: a candidate needs a DEPLOYED [dispatch.engines] row whose capability no production extract
    engine carries (else the running dispatcher 409s it, or places it on production's engines and production's work
    on it)."""
    engines = _get(deployed, ("dispatch", "engines"))
    engines = engines if isinstance(engines, Mapping) else {}
    row = engines.get(alias)
    if not isinstance(row, Mapping):
        return (
            f"{alias!r} has no row in the DEPLOYED [dispatch.engines]: the running dispatcher does not serve it "
            "(see 'WHAT A CANDIDATE NEEDS SERVED' in this tool's docstring)"
        )
    prod = {
        str((engines.get(a) or {}).get("capability"))
        for a in routed_aliases(deployed)
        if isinstance(engines.get(a), Mapping)
    }
    cap = str(row.get("capability"))
    if cap in prod:
        return (
            f"{alias!r} shares the dispatcher capability {cap!r} with a production extract engine: its calls could be "
            "placed on production's engines and production's work on it (a capability of its own is a FULL-tier "
            "src change, km.dispatch.config.CAPABILITIES)"
        )
    return None


def main_checkout(repo: Path) -> Path | None:
    """The MAIN checkout of ``repo``'s repository (a lane worktree's common git dir's parent)."""
    import subprocess

    try:
        p = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if p.returncode != 0 or not p.stdout.strip():
        return None
    return Path(p.stdout.strip()).parent


def import_closure() -> dict[str, str]:
    """``{module: sha256 of its file}`` of every km.* / kmeval.* module loaded (the compare step's D1 input)."""
    out: dict[str, str] = {}
    for name, mod in sorted(sys.modules.items()):
        if not (name == "km" or name.startswith(("km.", "kmeval"))):
            continue
        f = getattr(mod, "__file__", None)
        if f and str(f).endswith(".py") and Path(f).is_file():
            out[name] = hashlib.sha256(Path(f).read_bytes()).hexdigest()
    return out


def tree_state(repo: Path) -> dict[str, Any]:
    """``{path, head, dirty}`` of a checkout (the deployed one and the tool's own tree are both recorded)."""
    import subprocess

    out: dict[str, Any] = {"path": str(repo), "head": git_head(repo), "dirty": None}
    try:
        p = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return out
    if p.returncode == 0:
        out["dirty"] = bool(p.stdout.strip())
    return out


def git_head(repo: Path) -> str | None:
    import subprocess

    try:
        p = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return (p.stdout.strip() or None) if p.returncode == 0 else None


def make_plan(
    *,
    alias: str,
    label: str,
    reps: int,
    capture_dir: str,
    deployed_toml: Path | None = None,
    derived_toml: Path | None = None,
    dataset_dir: Path = ds.DS_DIR,
    arrangement_file: Path | None = None,
    base_url: str | None = None,
    max_concurrency: int | None = None,
    reasoning_off_body: dict[str, Any] | None = None,
    support_judge: str = "candidate",
    arm_file: Path | None = None,
    arm: str | None = None,
    limit_units: int | None = None,
    prereg_tag: str | None = None,
    prereg_path: str | None = None,
    spent: int | None = None,
    rules_path: Path | None = None,
    reference_identity: Sequence[Path] | None = None,
    ceiling_waived_by: str | None = None,
) -> Plan:
    """The plan. With ``base_url`` the run is a CANDIDATE run (R-144-13): ``alias`` is the engine's served model
    name, the client goes straight to ``base_url`` (no dispatcher), and the production-routing doors are not run.
    With ``arm_file`` and ``arm`` it is a PROMPT-ARM run (TASKPLAN-XB2 3.1): the arm file is checked under the
    deployed km.toml before anything else is decided."""
    if (arm_file is None) != (arm is None):
        raise Refusal("--arm-file and --arm go together (prompt-arm mode)")
    if arm_file is not None and base_url is not None:
        raise Refusal("prompt-arm mode runs the production path: --arm-file excludes --base-url")
    if (prereg_tag is None) != (prereg_path is None):
        raise Refusal("--prereg-tag and --prereg-path go together (the launch stamp)")
    if limit_units is not None and limit_units < 1:
        raise Refusal(f"--limit-units {limit_units} < 1")
    if ceiling_waived_by is not None and spent is None:
        raise Refusal("--ceiling-waived-by goes with --spent (the runtime door it waives)")
    call_budget = (
        runtime_call_door(spent, rules_path, ceiling_waived_by) if spent is not None else None
    )
    refs = [load_reference_identity(Path(r)) for r in reference_identity or ()]
    if call_budget is not None and arm_file is None:
        raise Refusal(
            "--spent is the prompt-arm mode's runtime call door (TASKPLAN-XB2; rules call_ceiling.runtime)"
        )
    candidate: CandidateSpec | None = None
    if base_url is not None:
        if derived_toml is not None:
            raise Refusal(
                "--derived-toml and --base-url exclude each other (candidate mode derives in process)"
            )
        if max_concurrency is not None and max_concurrency < 1:
            raise Refusal(f"--max-concurrency {max_concurrency} < 1")
        candidate = CandidateSpec(
            base_url=base_url.rstrip("/"),
            model=alias,
            max_concurrency=max_concurrency,
            reasoning_off_body=reasoning_off_body,
            host_addresses=lan_addresses(base_url),
        )
    elif max_concurrency is not None or reasoning_off_body is not None:
        raise Refusal("--max-concurrency and --reasoning-off-body need --base-url (candidate mode)")
    if support_judge not in SUPPORT_JUDGE_ARMS:
        raise Refusal(f"--support-judge {support_judge!r}: one of {list(SUPPORT_JUDGE_ARMS)}")
    if support_judge != "candidate" and candidate is None:
        raise Refusal("--support-judge production needs --base-url (an arm of candidate mode)")
    if not LABEL_RE.match(label):
        raise Refusal(
            f"--label {label!r}: letters, digits, '.', '_', '-' only (it names a directory)"
        )
    if reps < 1:
        raise Refusal("--reps must be >= 1")
    if not alias or alias != alias.strip():
        raise Refusal(f"--model {alias!r} is empty or padded")
    from km.common.config import DEFAULT_TOML

    dpath = Path(deployed_toml or DEFAULT_TOML)
    dbytes = dpath.read_bytes()
    deployed = tomllib.loads(dbytes.decode("utf-8"))
    main = main_checkout(REPO)
    main_sha = (
        hashlib.sha256((main / "km.toml").read_bytes()).hexdigest()
        if main and (main / "km.toml").is_file()
        else None
    )
    if deployed_toml is None and main_sha != hashlib.sha256(dbytes).hexdigest():
        raise Refusal(
            f"the imported tree's km.toml ({dpath}) is not the main checkout's ({main}): 'deployed' is the main "
            "checkout at its HEAD (review ruling 1); run from it, or name --deployed-toml"
        )
    if derived_toml is not None:
        derived = tomllib.loads(Path(derived_toml).read_text(encoding="utf-8"))
        derived.setdefault("extraction", {})["claim_capture_dir"] = capture_dir
        source = str(derived_toml)
    elif candidate is not None:
        derived = derive_candidate(deployed, alias, capture_dir, reasoning_off_body)
        source = "derived in process by xc2.run.derive_candidate (candidate mode, R-144-13)"
    else:
        derived = derive(deployed, alias, capture_dir)
        source = "derived by xc2.run.derive"
    if (derived.get("extraction") or {}).get("endpoint") != alias:
        raise Refusal(f"the derived [extraction].endpoint is not --model {alias!r}")
    diff = config_diff(deployed, derived)
    problems = d2_problems(diff, alias, deployed)
    if problems:
        raise Refusal("D2 (the model is the only variable) refused: " + "; ".join(problems))
    routed = routed_aliases(derived)
    deployed_routed = routed_aliases(deployed)
    if candidate is not None:
        if routed != (alias,):
            raise Refusal(f"a candidate run routes to {alias!r} alone (got {routed})")
    elif alias == str((deployed.get("extraction") or {}).get("endpoint")):
        if routed != deployed_routed:
            raise Refusal(
                f"the production alias {alias!r} must keep the deployed routing {deployed_routed}, got {routed}"
            )
    elif routed != (alias,):
        raise Refusal(
            f"a candidate run routes to {alias!r} alone (got {routed}): any other routed alias would let the "
            "placement door accept another engine"
        )
    else:
        problem = candidate_capability_problem(deployed, alias)
        if problem:
            raise Refusal(problem)
    try:
        prof_dep = extraction_profile(deployed)
        prof_der = extraction_profile(derived)
    except ValueError as exc:
        raise Refusal(f"D3: production refuses this extraction config: {exc}") from exc
    if prof_dep != prof_der:
        moved = {
            k: [prof_dep[k], prof_der.get(k)] for k in prof_dep if prof_dep[k] != prof_der.get(k)
        }
        raise Refusal(f"D3 (same prompt, same mode) refused: {moved}")
    arms_obj: Any = None
    if arm_file is not None:
        from xprompt import arms as xarms

        try:
            arms_obj = xarms.load(arm_file)
            arms_obj.arm(str(arm))
        except (OSError, ValueError, KeyError) as exc:
            raise Refusal(f"the arm file refuses: {exc}") from exc
        problems = arms_obj.check(deployed)
        if problems:
            raise Refusal(
                f"the arm file does not hold under the deployed km.toml ({dpath}): "
                + "; ".join(problems)
            )
    if candidate is not None:
        # resolved at run start from the engine's own report unless the flag states it (candidate_width)
        width: dict[str, Any] = (
            candidate_width(candidate, None)
            if max_concurrency is not None
            else {
                "k": None,
                "source": "resolved at run start (engine-reported max_num_seqs, else "
                f"default {DEFAULT_MAX_CONCURRENCY})",
                "hard_ceiling": True,
            }
        )
        width |= {"arrangement_path": None, "arrangement_updated_at": None}
        if support_judge == "production":
            # review A2 (D-898): only in the ingestion phase is km-dispatch ADMITTING (retrieval = observe-only,
            # PLANE.06: an uncounted grant and no placed engine), so the arm refuses in any other phase
            phase = str((derived.get("system") or {}).get("phase") or "ingestion")
            if phase != "ingestion":
                raise Refusal(
                    f"--support-judge production: the run's [system].phase is {phase!r}; the extractor-only arm runs "
                    "only in the ingestion phase, where km-dispatch admits the judge's calls (PLANE.06)"
                )
            # the extractor-only arm: production's alias, its deployed routed set and the owner's stated cap for it
            candidate.support_judge = "production"
            candidate.judge_alias = str((deployed.get("extraction") or {}).get("endpoint"))
            candidate.judge_routed = deployed_routed
            if alias in deployed_routed:
                raise Refusal(
                    f"--support-judge production: the candidate {alias!r} is a production alias (no second arm)"
                )
            # every judge call names the ONE deployed endpoint alias and no dispatcher spreads them: its own
            # stated cap (one engine), never the sum over the routed set
            candidate.judge_width = width_from_arrangement(
                (candidate.judge_alias,), deployed, arrangement_file
            )
    else:
        width = width_from_arrangement(routed, derived, arrangement_file)
    data = ds.load(dataset_dir)
    dep_ep = str((deployed.get("extraction") or {}).get("endpoint"))
    rows = {dep_ep: alias_rows(deployed, dep_ep), alias: alias_rows(derived, alias)}
    from km.claims.extract import _ext_cfg

    ext = _ext_cfg(deployed)
    ref_types = set(ext.get("reference_plane_source_types") or [])
    unit_list = limited_units(data, reps, limit_units) if limit_units is not None else None
    return Plan(
        alias=alias,
        label=label,
        reps=reps,
        deployed_toml=dpath,
        deployed_sha256=hashlib.sha256(dbytes).hexdigest(),
        deployed_doc=deployed,
        derived_doc=derived,
        derived_source=source,
        diff=diff,
        routed=routed,
        profile_deployed=prof_dep,
        profile_derived=prof_der,
        width=width,
        dataset=data,
        alias_rows=rows,
        main_toml_sha256=main_sha,
        context_window_tokens=int(ext["context_window_tokens"]),
        reference_plane_passages=sum(1 for p in data.passages if p.source_type in ref_types),
        reasoning_rows={
            "models": _get(derived, ("llm", "reasoning", "models", alias)),
            "default": _get(derived, ("llm", "reasoning", "default")),
        },
        candidate=candidate,
        arms=arms_obj,
        arm=arm,
        limit_units=limit_units,
        unit_list=unit_list,
        prereg=prereg_stamp(prereg_tag, prereg_path) if prereg_tag is not None else None,
        call_budget=call_budget,
        reference_identity=refs or None,
    )


#: the rules data the runtime call door reads ``call_ceiling.approved_calls`` from (contract 3.4: no constant here)
DEFAULT_RULES = REPO / "eval" / "tools" / "xprompt" / "rules" / "xp-rules.json"


def runtime_call_door(
    spent: int, rules_path: Path | None, waived_by: str | None = None
) -> dict[str, Any]:
    """The RUNTIME CALL DOOR's numbers (card r1 m8; rules ``call_ceiling``): the approved calls from the rules data and
    what this test already spent at this serve (``--spent``: the ledger's count of L5, the other Leg S arm, a voided
    leg). Refuses an unreadable figure and a ``--spent`` that leaves no call. ``waived_by`` (a ruling id; R-146-46: no
    spend cap on local models): the door counts and prints but refuses nothing, so ``--spent`` past the figure is
    no refusal."""
    if waived_by is not None and not RULING_RE.match(waived_by):
        raise Refusal(f"--ceiling-waived-by {waived_by!r}: a ruling id (R-<session>-<n>)")
    rp = Path(rules_path or DEFAULT_RULES)
    try:
        raw = rp.read_bytes()
        approved = (json.loads(raw.decode("utf-8")).get("call_ceiling") or {}).get("approved_calls")
    except (OSError, ValueError) as exc:
        raise Refusal(f"--rules {rp}: unreadable ({exc})") from exc
    if not isinstance(approved, int) or isinstance(approved, bool) or approved <= 0:
        raise Refusal(
            f"--rules {rp}: call_ceiling.approved_calls is not a positive number ({approved!r})"
        )
    if not (json.loads(raw.decode("utf-8")).get("call_ceiling") or {}).get("runtime"):
        raise Refusal(
            f"--rules {rp}: the rules data carries no call_ceiling.runtime: the runtime door cannot be read"
        )
    if spent < 0:
        raise Refusal(f"--spent {spent} < 0")
    if spent >= approved and waived_by is None:
        raise Refusal(
            f"--spent {spent} leaves no call under the approved {approved} (R-146-18): nothing is sent"
        )
    return {
        "approved": approved,
        "spent": int(spent),
        "limit": approved - int(spent),
        "rules": str(rp),
        "rules_sha256": hashlib.sha256(raw).hexdigest(),
    } | ({"waived_by": waived_by} if waived_by else {})


#: ``--limit-units``' seeded order (a throwaway content canary, never of record; TASKPLAN-XB2 m6)
LIMIT_SEED = "xb2-legs-limit-1"


def limited_units(data: ds.Dataset, reps: int, n: int) -> list[tuple[int, str]]:
    """The first ``n`` units of a seeded order that interleaves the languages: passages by sha256 of
    ``"<pid>:<LIMIT_SEED>"`` within each language, the languages taken in turn (sorted), each passage at every rep
    before the next; refuses an ``n`` whose units do not hold every language of the dataset."""
    by_lang: dict[str, list[ds.Passage]] = {}
    for p in sorted(data.passages, key=lambda p: (sha256_text(f"{p.pid}:{LIMIT_SEED}"), p.pid)):
        by_lang.setdefault(p.language, []).append(p)
    langs = sorted(by_lang)
    order: list[ds.Passage] = []
    while any(by_lang.values()):
        for lang in langs:
            if by_lang[lang]:
                order.append(by_lang[lang].pop(0))
    units = [(rep, p.pid) for p in order for rep in range(reps)][:n]
    lang_of = {p.pid: p.language for p in data.passages}
    missing = sorted(set(langs) - {lang_of[pid] for _r, pid in units})
    if missing:
        raise Refusal(
            f"--limit-units {n}: the first {n} units hold no {missing} (the order interleaves {len(langs)} languages at "
            f"{reps} rep(s) a passage: at least {(len(langs) - 1) * reps + 1} units)"
        )
    return units


def prereg_stamp(tag: str, path: str) -> dict[str, Any]:
    """The launch stamp's PREREG part (TASKPLAN-XB2 3.6): the sha256 of ``git show <tag>:<path>`` read from this tree's
    repository; an unreadable tag or path refuses."""
    import subprocess

    try:
        p = subprocess.run(
            ["git", "-C", str(REPO), "show", f"{tag}:{path}"], capture_output=True, check=False
        )
    except OSError as exc:
        raise Refusal(f"--prereg-tag {tag!r}: git is not runnable ({exc})") from exc
    if p.returncode != 0 or not p.stdout:
        raise Refusal(f"--prereg-tag {tag!r} --prereg-path {path!r}: not readable by git show")
    return {"tag": tag, "path": path, "sha256": hashlib.sha256(p.stdout).hexdigest()}


def plan_lines(plan: Plan, env_notes: Sequence[str]) -> list[str]:
    c = plan.dataset.manifest["counts"]
    lines = [
        f"XC2RUN PLAN model={plan.alias} label={plan.label} reps={plan.reps} units={plan.units} "
        f"planned_calls_floor={plan.planned_calls_floor} (claims passes + relation step; judge calls, repairs and "
        "bisects come on top)",
        f"XC2RUN DATASET {plan.dataset.dataset_id} v{plan.dataset.version} manifest_sha256="
        f"{plan.dataset.manifest_sha256} passages={c['passages_total']} {json.dumps(c['passages'], sort_keys=True)}",
        f"XC2RUN DEPLOYED toml={plan.deployed_toml} sha256={plan.deployed_sha256[:16]} "
        f"deployed_tree={json.dumps(tree_state(plan.deployed_toml.parent))} "
        f"tool_tree={json.dumps(tree_state(REPO))}",
        f"XC2RUN D2 PASS derived={plan.derived_source} differing_keys={[d['key'] for d in plan.diff]}",
        f"XC2RUN D2 alias_rows {json.dumps(plan.alias_rows, sort_keys=True, default=str)}",
        f"XC2RUN ROUTED {list(plan.routed)} context_window_tokens={plan.context_window_tokens} (every routed "
        "engine's max_model_len must reach it: read at run start)",
        f"XC2RUN MAIN-TOML sha256={str(plan.main_toml_sha256)[:16]} (deployed = the main checkout at HEAD)",
        f"XC2RUN DIFFERENCES reference-plane passages run outside selective mode={plan.reference_plane_passages} "
        "(continuity with D-755 / r3); one chunk per request (the passes send byte-identical requests: the union adds "
        "run-to-run non-determinism only); no known-attribute list; bench lane; cache buster (EVAL.18)",
        "XC2RUN D3 PASS "
        + " ".join(
            f"{k}={str(plan.profile_deployed[k])[:16]}"
            for k in (
                "unit_indexed",
                "claims_prompt_sha256",
                "relation_step_prompt",
                "relation_step_prompt_sha256",
                "claim_stamp",
                "passes_min",
                "passes_max",
                "support_validator",
                "support_judge",
                "pass1_view_defined",
            )
        ),
        f"XC2RUN WIDTH k={plan.width['k']} source={plan.width['source']} caps={plan.width.get('caps')} "
        f"arrangement={plan.width['arrangement_path']} updated_at={plan.width['arrangement_updated_at']}",
    ]
    if plan.arms is not None:
        a = plan.arm_spec
        lines.append(
            f"XC2RUN ARM {plan.arm} prompt_variant={a.prompt_variant} arm_file={plan.arms.path} "
            f"sha256={plan.arms.sha256[:16]} check=PASS claims_sha={a.claims_rendered_sha256[:16]} "
            f"relstep_sha={str(a.relation_step_rendered_sha256)[:16]} schema_names={list(a.schema_names)} "
            "(D3 per call by the arm; raw + side files under local-only)"
        )
    if plan.limit_units is not None:
        langs = Counter(plan.dataset.by_id()[pid].language for _r, pid in plan.all_units())
        lines.append(
            f"XC2RUN LIMIT-UNITS {plan.limit_units} by language {dict(sorted(langs.items()))}: a THROWAWAY run, "
            "of_record false (every read tool refuses it without --not-a-reading)"
        )
    if plan.call_budget is not None:
        b = plan.call_budget
        lines.append(
            f"XC2RUN CALL-DOOR runtime approved={b['approved']} spent={b['spent']} limit={b['limit']} (a call is "
            "counted when SENT; at the ceiling no new unit starts, in-flight calls finish, the run ends INCOMPLETE = NO "
            f"READING; rules {b['rules']} sha256={b['rules_sha256'][:16]})"
        )
        if b.get("waived_by"):
            lines.append(
                f"XC2RUN CALL-DOOR WAIVED by {b['waived_by']}: the door counts and prints, and refuses no call"
            )
    if plan.reference_identity:
        lines.append(
            "XC2RUN IDENTITY-REF the start identity must equal "
            + ", ".join(f"{r['path']} (sha256 {r['sha256'][:16]})" for r in plan.reference_identity)
            + " (compared at the start, before any call; a dry run reads no identity)"
        )
    if plan.prereg is not None:
        lines.append(
            f"XC2RUN PREREG tag={plan.prereg['tag']} path={plan.prereg['path']} sha256={plan.prereg['sha256']}"
        )
    if plan.candidate is not None:
        c = plan.candidate
        lines.append(
            f"XC2RUN CANDIDATE (R-144-13) base_url={c.base_url} served_model={c.model} host_addresses="
            f"{c.host_addresses} max_concurrency={plan.width['k']} ({plan.width['source']}; a HARD ceiling on "
            "in-flight requests: every pass, the relation step and the support judge) reasoning_off_body="
            + (
                json.dumps(c.reasoning_off_body, sort_keys=True)
                if c.reasoning_off_body
                else "Qwen chat-template switch (default)"
            )
        )
        lines.append(f"XC2RUN CANDIDATE ARM {c.arm} support judge: {judge_line(c)}")
        if c.judge_width is not None:
            lines.append(
                f"XC2RUN CANDIDATE JUDGE alias={c.judge_alias} routed={list(c.judge_routed)} cap="
                f"{c.judge_width['k']} source={c.judge_width['source']} caps={c.judge_width.get('caps')} (a HARD "
                "ceiling on the judge's in-flight requests; identity and WINDOW read at run start and end like the "
                "candidate's; the gateway key goes only to the gateway)"
            )
        lines.extend(f"XC2RUN CANDIDATE door removed: {d}" for d in CANDIDATE_DOORS["removed"])
        lines.extend(f"XC2RUN CANDIDATE door kept: {d}" for d in CANDIDATE_DOORS["kept"])
    lines.extend(f"XC2RUN ENV {n}" for n in env_notes)
    return lines


# ======================================================================================================== env


def env_problems(
    environ: Mapping[str, str],
    dispatch_url: str | None,
    require_dispatch: bool,
    toml_phase: str | None = None,
) -> list[str]:
    out = []
    for k in REFUSED_ENV:
        v = environ.get(k)
        if not v:
            continue
        if k == "KM_SYSTEM_PHASE" and toml_phase is not None and v == toml_phase:
            continue  # the phase the run's km.toml states (the INSTR shell sets it): moves nothing
        out.append(f"{k} is set (it moves the extraction path)")
    led = environ.get("KM_GATEWAY_LEDGER")
    if led is not None and led.strip().lower() in ("0", "false", "no", "off"):
        out.append("KM_GATEWAY_LEDGER is off: the placement door reads the run's own ledger")
    if require_dispatch and not dispatch_url:
        out.append(
            "KM_DISPATCH_URL is not set (env or env file): every request self-admits (PLANE.06)"
        )
    return out


DB_GUARD: dict[str, int] = {"attempts": 0}


def install_no_db_guard() -> None:
    """In-process: any psycopg connect raises (the run opens no database; TST.01 needs none). Every attempt is
    COUNTED (a hook on the path may swallow the error) and a run with any attempt is VOID."""
    import psycopg

    def refuse(*_a: Any, **_k: Any) -> Any:
        DB_GUARD["attempts"] += 1
        raise RuntimeError("xc2.run: a database connection was attempted; this run opens none")

    setattr(psycopg, "connect", refuse)  # noqa: B010 - a module attribute replaced on purpose
    setattr(psycopg.Connection, "connect", classmethod(refuse))  # noqa: B010


# ======================================================================================================== run


@dataclass
class Seams:
    """Test seams (production values by default)."""

    env_file: Path | None = None
    require_dispatch: bool = True
    require_engine: bool = True
    identity_reader: Callable[[str], dict | None] | None = None
    client_factory: Callable[[Any], Any] | None = None
    require_clean_tree: bool = True
    #: prompt-arm mode: the adapter run.json and the side rows name (live | stub; TASKPLAN-XB2 3.4)
    adapter: str = "live"


def _identity(alias: str, cfg: Any) -> dict | None:
    from km.common.serving import engine_serve_identity

    return engine_serve_identity(alias, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)


def identity_moved(
    before: Mapping[str, dict | None], after: Mapping[str, dict | None]
) -> tuple[bool, dict[str, Any]]:
    from km.common.serving import compare_serve_identity

    detail: dict[str, Any] = {}
    for a in before:
        b, e = before.get(a), after.get(a)
        if not b or not e or not b.get("root") or not e.get("root"):
            detail[a] = "unread"
            continue
        changed, unread = compare_serve_identity(b, e)
        lost = [
            f for f in unread if b.get(f) is not None
        ]  # read at the start, unread at the end (m8)
        if changed or lost:
            detail[a] = {"changed": changed, "unread_at_end": lost}
    return bool(detail), detail


#: a ruling id as the owner-rulings file writes it (the waiver flags name one)
RULING_RE = re.compile(r"^R-[0-9]+-[0-9]+$")


def load_reference_identity(path: Path) -> dict[str, Any]:
    """A RECORDED engine identity a new run's start identity is compared with (R-146-46 candidate runs; PLANE.07,
    PLANE.24, EVAL.28): a run.json or leg.json, its ``identity_start`` (alias -> identity, each with a root), or the
    xb2 launcher's identity file (schema ``xb2-identity/1``: ``{endpoint: identity}``, e.g. DESIGN-XC3 1.2 R1's
    identity of record). Returns ``{path, sha256, identity}``; refuses a file without one."""
    p = Path(path)
    try:
        raw = p.read_bytes()
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise Refusal(f"--reference-identity {p}: unreadable ({exc})") from exc
    ident = doc.get("identity_start") if isinstance(doc, Mapping) else None
    if (
        ident is None
        and isinstance(doc, Mapping)
        and doc.get("schema") == "xb2-identity/1"
        and isinstance(doc.get("endpoint"), str)
    ):
        ident = {doc["endpoint"]: doc.get("identity")}
    if (
        not isinstance(ident, Mapping)
        or not ident
        or not all(isinstance(v, Mapping) and v.get("root") for v in ident.values())
    ):
        raise Refusal(
            f"--reference-identity {p}: no read identity_start (a run.json or leg.json of the reference runs)"
        )
    return {
        "path": str(p.resolve()),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "identity": {str(k): dict(v) for k, v in ident.items()},
    }


def reference_identity_reading(
    refs: Sequence[Mapping[str, Any]],
    now: Mapping[str, dict | None],
    routed: Sequence[str],
    prefix: str,
) -> tuple[bool, list[str], list[dict[str, Any]]]:
    """``now`` (this run's start identity) against every reference: the reference names exactly the ``routed``
    aliases, and :func:`identity_moved` (reference -> now) finds nothing. Returns (same, the printed lines: EVERY
    compared field of every alias, reference and now, PLANE.24, then one verdict line a reference, the records)."""
    from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS

    lines: list[str] = []
    recs: list[dict[str, Any]] = []
    same_all = True
    for ref in refs:
        ident = ref["identity"]
        detail: dict[str, Any] = {}
        if sorted(ident) != sorted(routed):
            detail["aliases"] = {"reference": sorted(ident), "now": sorted(routed)}
        moved, md = identity_moved(ident, now)
        if moved:
            detail.update(md)
        for alias in sorted(set(ident) | set(routed)):
            r, n = ident.get(alias) or {}, now.get(alias) or {}
            for f in SERVE_IDENTITY_COMPARED_FIELDS:
                a, b = r.get(f), n.get(f)
                word = "UNREAD" if a is None or b is None else ("SAME" if a == b else "DIFFERS")
                lines.append(
                    f"{prefix} IDENTITY-REF {alias} {f} reference={json.dumps(a, sort_keys=True)} "
                    f"now={json.dumps(b, sort_keys=True)} {word}"
                )
        same = not detail
        same_all = same_all and same
        lines.append(
            f"{prefix} IDENTITY-REF {'SAME' if same else 'DIFFERENT'} against {ref['path']} "
            f"(sha256 {ref['sha256'][:16]}) detail={json.dumps(detail, sort_keys=True, default=str)}"
        )
        recs.append(
            {
                "path": ref["path"],
                "sha256": ref["sha256"],
                "verdict": "SAME" if same else "DIFFERENT",
                "detail": detail,
            }
        )
    return same_all, lines, recs


def execute(plan: Plan, out_root: Path, seams: Seams | None = None) -> tuple[int, Path]:
    """The run. Returns (exit code, run directory). The process env it points at the run (KM_TOML, the ledger dir)
    is restored on return."""
    saved = {k: os.environ.get(k) for k in ("KM_TOML", "KM_GATEWAY_LEDGER_DIR", "KM_DISPATCH_URL")}
    try:
        return _execute(plan, out_root, seams or Seams())
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _execute(plan: Plan, out_root: Path, seams: Seams) -> tuple[int, Path]:
    km_toml = os.environ.get("KM_TOML")
    if km_toml and Path(km_toml).resolve() != plan.deployed_toml.resolve():
        raise Refusal(f"KM_TOML is set to {km_toml}, not the deployed km.toml (n6): unset it")
    if plan.arms is not None and plan.call_budget is None and seams.adapter == "live":
        raise Refusal(
            "a live prompt-arm run needs --spent (the runtime call door against R-146-18's approved calls; rules "
            "call_ceiling.runtime): the ledger's count of what this test already spent at this serve"
        )
    if seams.require_clean_tree and tree_state(REPO).get("dirty") is not False:
        raise Refusal(
            f"the tool tree {REPO} is dirty or unreadable: a run of record runs committed code (m1)"
        )
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    run_dir = (out_root / "local-only" / plan.label / run_id).resolve()
    if run_dir.exists():
        raise Refusal(f"{run_dir} exists: a run directory is never overwritten")
    capture_dir = run_dir / "claimcapture"
    plan.derived_doc.setdefault("extraction", {})["claim_capture_dir"] = str(capture_dir)
    plan.diff = config_diff(plan.deployed_doc, plan.derived_doc)
    problems = d2_problems(plan.diff, plan.alias, plan.deployed_doc)
    if problems:
        raise Refusal("D2 refused: " + "; ".join(problems))
    run_dir.mkdir(parents=True)
    toml_path = run_dir / "km.derived.toml"
    toml_path.write_text(
        dumps_toml(
            plan.derived_doc,
            f"xc2.run derived km.toml — model {plan.alias}, label {plan.label}, run {run_id}\n"
            f"deployed {plan.deployed_toml} sha256 {plan.deployed_sha256}",
        ),
        encoding="utf-8",
    )
    # BEFORE the client exists: the config, the ledger and every km.toml reader of this process read these
    os.environ["KM_TOML"] = str(toml_path)
    os.environ["KM_GATEWAY_LEDGER_DIR"] = str(run_dir / "gateway-ledger")
    from km.common import gateway_ledger
    from km.common.bounded_run import bounded_run
    from km.common.config import DEFAULT_ENV_FILE, load_config
    from km.common.llm import LLMClient

    gateway_ledger.reset()
    cfg = load_config(env_file=seams.env_file or DEFAULT_ENV_FILE, toml_path=toml_path)
    cfg = dataclasses.replace(cfg, database_url=None)
    #: the gateway config as loaded (its URL and key, no dispatcher): the identity reads of production's engines
    cfg_gateway = dataclasses.replace(cfg, dispatch_url=None)
    #: the extractor-only arm's JUDGE client keeps the dispatcher (review M1, D-877): every judge call self-admits
    #: at km-dispatch against production's per-engine caps (PLANE.06) and is placed by it (X-KM-Endpoint)
    cfg_judge = cfg
    cand = plan.candidate
    judge_arm = cand is not None and cand.support_judge == "production"
    if judge_arm and not cfg_judge.dispatch_url:
        raise Refusal(
            "--support-judge production: KM_DISPATCH_URL is not set (env or env file): the judge's calls to the "
            "production model must be admitted by km-dispatch (PLANE.06; review M1)"
        )
    key_source = None
    dispatch_env_ignored = False
    if cand is not None:
        cand.host_addresses = lan_addresses(
            cand.base_url
        )  # re-resolved at run start (review MINOR)
        # R-144-13: a DIRECT client on the candidate URL (no dispatcher admission); the derived config OBJECT carries
        # the URL — no km.toml, alias, dispatcher row or serve record changes. The gateway's key is sent only to the
        # gateway's own URL; a key is never recorded.
        key = os.environ.get(CANDIDATE_KEY_ENV)
        key_source = f"env {CANDIDATE_KEY_ENV}" if key else None
        if not key and cfg.llm_api_key and (cfg.llm_base_url or "").rstrip("/") == cand.base_url:
            key, key_source = (
                cfg.llm_api_key,
                "the gateway's KM_LLM_API_KEY (the URL is the gateway's)",
            )
        if not key:
            key, key_source = (
                "EMPTY",
                "none (placeholder 'EMPTY'; set XC2_CANDIDATE_API_KEY for a keyed engine)",
            )
        dispatch_env_ignored = bool(cfg.dispatch_url or os.environ.get("KM_DISPATCH_URL"))
        os.environ.pop("KM_DISPATCH_URL", None)  # no reader of this process finds a dispatcher
        cfg = dataclasses.replace(
            cfg, llm_base_url=cand.base_url, llm_api_key=key, dispatch_url=None
        )
    probs = env_problems(
        os.environ,
        cfg.dispatch_url,
        seams.require_dispatch and cand is None,
        str((plan.derived_doc.get("system") or {}).get("phase") or "ingestion"),
    )
    if probs:
        raise Refusal("; ".join(probs))
    install_no_db_guard()
    DB_GUARD["attempts"] = 0
    if cand is not None:
        cand_identity = seams.identity_reader or (
            lambda a: candidate_identity(cand.base_url, a, cfg.llm_api_key)
        )
        judge_set = set(cand.judge_routed) if judge_arm else set()

        def read_identity(a: str) -> dict | None:
            if a in judge_set:  # the extractor-only arm's judge engines, read through the gateway
                return (seams.identity_reader or (lambda x: _identity(x, cfg_gateway)))(a)
            return cand_identity(a)
    else:
        read_identity = seams.identity_reader or (lambda a: _identity(a, cfg))
    judge_routed: tuple[str, ...] | None = cand.judge_routed if judge_arm and cand else None
    watched = (*plan.routed, *(judge_routed or ()))
    #: review m4: the identity / WINDOW doors REQUIRE the run's routed aliases and the judge's own alias; another
    #: engine of production's routed set is read if it can be — unread at the start it is optional, and a judge
    #: call the dispatcher places on it voids (its identity was never read)
    required = {*plan.routed, *((str(cand.judge_alias),) if judge_arm and cand else ())}
    ident_before = {a: read_identity(a) for a in watched}
    unread = [a for a, v in ident_before.items() if a in required and not (v or {}).get("root")]
    if unread:
        raise Refusal(f"engine identity unreadable for {unread} (PLANE.24)")
    optional_unread = {a for a, v in ident_before.items() if not (v or {}).get("root")}
    short = {
        a: (v or {}).get("max_model_len")
        for a, v in ident_before.items()
        if a not in optional_unread
        and (
            not isinstance((v or {}).get("max_model_len"), int)
            or int((v or {}).get("max_model_len") or 0) < plan.context_window_tokens
        )
    }
    if short:
        raise Refusal(
            f"WINDOW: engine max_model_len {short} is unread or below the deployed [extraction].context_window_tokens "
            f"{plan.context_window_tokens} (review M1): production budgets every request from that window"
        )
    identity_reference: list[dict[str, Any]] | None = None
    if plan.reference_identity:
        # R-146-46 candidate runs: the start identity equals the reference runs' (printed in full), else NO call
        same, ref_lines, identity_reference = reference_identity_reading(
            plan.reference_identity, ident_before, plan.routed, "XC2RUN"
        )
        for line in ref_lines:
            print(line, flush=True)
        if not same:
            raise Refusal(
                "IDENTITY: the engine identity read at the start differs from the reference runs' (every compared "
                "field printed above): no call made; the controller rules (PLANE.24, EVAL.28)"
            )
    gate: ConcurrencyGate | None = None
    if cand is not None:
        plan.width = candidate_width(cand, ident_before.get(cand.model)) | {
            "arrangement_path": None,
            "arrangement_updated_at": None,
        }
        gate = ConcurrencyGate(int(plan.width["k"]))
        print(
            f"XC2RUN CANDIDATE max_concurrency={plan.width['k']} source={plan.width['source']} (hard ceiling on "
            f"in-flight requests) base_url={cand.base_url} served_model={cand.model} "
            f"engine_root={(ident_before.get(cand.model) or {}).get('root')}",
            flush=True,
        )
    factory = seams.client_factory or (lambda c: LLMClient(c, purpose=gateway_ledger.PURPOSE_EVAL))
    inner = factory(cfg)
    judge_route: JudgeRoute | None = None
    if judge_arm and cand is not None and cand.judge_width is not None:
        judge_route = JudgeRoute(
            client=factory(cfg_judge),
            gate=ConcurrencyGate(int(cand.judge_width["k"])),
            model=str(cand.judge_alias),
            url=cfg_judge.dispatch_url,
        )
        print(
            f"XC2RUN CANDIDATE JUDGE extractor-only arm: alias={cand.judge_alias} cap={cand.judge_width['k']} "
            f"url={cfg_gateway.llm_base_url} engine_root={(ident_before.get(str(cand.judge_alias)) or {}).get('root')}",
            flush=True,
        )
    run_inputs = kmeval("kmeval.suites.extract.run")
    base = kmeval("kmeval.suites.base")
    from km.claims.extract import prepare_extract
    from km.claims.unit_extract import BASE_PROMPT

    # candidate mode: a direct client names no placed engine (no dispatcher): the call's URL is the placement
    require_engine = seams.require_engine and cand is None
    by_id = plan.dataset.by_id()
    units = plan.all_units()
    void: list[str] = []
    void_lock = threading.Lock()
    rows: dict[tuple[int, str], dict[str, Any]] = {}
    call_rows: list[dict[str, Any]] = []
    #: prompt-arm mode (TASKPLAN-XB2 3.2): the arm, its variant, the side rows and the raw rows per unit
    arm_spec = plan.arm_spec
    arm_mode = arm_spec is not None
    # ADOPT-XP2A D1 / D4: arm T is today's prompt BY NAME (the base, "r5a"), never the km.toml lever's value
    variant_kw: dict[str, Any] = (
        {"prompt_variant": arm_spec.prompt_variant or BASE_PROMPT} if arm_mode else {}
    )
    side_rows: dict[tuple[int, str], dict[str, Any]] = {}
    raw_rows: dict[tuple[int, str], list[dict[str, Any]]] = {}
    unit_call_rows: dict[tuple[int, str], list[dict[str, Any]]] = {}
    inflight = InFlight() if arm_mode else None
    if arm_mode:
        from xprompt import sidefile

        if not sidefile.adapter_ok(seams.adapter):
            raise Refusal(f"adapter {seams.adapter!r} unknown")
    #: the RUNTIME CALL DOOR (prompt-arm mode, --spent): XB2-B's CallBudget / BudgetGate / counting_ledger, reused
    budget: Any = None
    budget_mod: Any = None
    ceiling_cut: list[str] = []
    restore_ledger: Callable[[], None] | None = None
    if plan.call_budget is not None:
        from xprompt import legr_run as budget_mod

        budget = budget_mod.CallBudget(
            plan.call_budget["approved"],
            plan.call_budget["spent"],
            waived_by=plan.call_budget.get("waived_by"),
        )
        gate = budget_mod.BudgetGate(int(plan.width["k"]), budget)

    def add_void(reason: str) -> None:
        with void_lock:
            void.append(reason)

    def call_checks(pid: str, rep: int, calls: Sequence[Mapping[str, Any]]) -> None:
        # D3's per-call half: the deployed render (today), or the ARM's render and schema name (prompt-arm mode)
        d3 = (
            plan.arms.d3_problems(calls, arm_spec)
            if arm_mode
            else d3_call_problems(calls, plan.profile_deployed)
        )
        for prob in d3:
            add_void(f"D3 {pid} rep {rep}: {prob}")
        for c in calls:  # review m4: a judge call on an engine whose identity was never read
            if c.get("class") == "judge" and c.get("engine") in optional_unread:
                add_void(
                    f"IDENTITY {pid} rep {rep}: judge call placed on {c.get('engine')!r}, unread at start"
                )
        for prob in failed_call_problems(calls):
            add_void(f"CALL {pid} rep {rep}: {prob}")
        for prob in placement_problems(
            calls, plan.routed, require_engine, judge_routed, judge_require_engine=judge_arm
        ):
            add_void(f"PLACEMENT {pid} rep {rep}: {prob}")

    def ceiling_refused(calls: Sequence[Mapping[str, Any]]) -> bool:
        return any(c.get("error") == budget_mod.CEILING_ERROR for c in calls)

    def ceiling_unit(unit: tuple[int, str], calls: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """The runtime call door refused a call of this unit: the unit is CEILING-CUT (incomplete; never a raise, never
        a void). Its SENT calls stay in calls.jsonl (they were spent); no prediction, side or raw row is written."""
        rep, pid = unit
        sent = [c for c in calls if c.get("error") != budget_mod.CEILING_ERROR]
        call_checks(pid, rep, sent)
        unit_calls, _raw = sidefile.split_calls(sent, pid, rep)
        with void_lock:
            ceiling_cut.append(f"{pid}#r{rep}")
            unit_call_rows[unit] = [
                {"pid": pid, "rep": rep, "unit_id": pid, "run": rep, **c} for c in unit_calls
            ]
        return {"pid": pid, "rep": rep, "ceiling_cut": True}

    def one(unit: tuple[int, str]) -> dict[str, Any]:
        rep, pid = unit
        p = by_id[pid]
        llm = RecordingLLM(
            inner,
            gate,
            cand.base_url if cand is not None else None,
            judge_route,
            capture=arm_mode,
            inflight=inflight,
        )
        ctx = base.SuiteContext(cfg=cfg, llm=llm, item_dir=run_dir / "items", run_id=run_id)
        doc, canon, sctx, job = run_inputs.build_inputs(passage_item(p), ctx)
        prep = None
        try:
            with gateway_ledger.purpose(gateway_ledger.PURPOSE_EVAL):
                prep = prepare_extract(doc, canon, sctx, job, **variant_kw)
        except Exception as exc:
            from km.common.llm import LLMEmptyAnswer

            if budget is not None and (
                isinstance(exc, budget_mod.CallCeilingReached) or ceiling_refused(llm.calls)
            ):
                return ceiling_unit(unit, llm.calls)
            cut = isinstance(exc, LLMEmptyAnswer)
            if not cut:
                add_void(
                    f"{pid} rep {rep}: {type(exc).__name__}: {str(exc)[:200]} (a plane error: VOID)"
                )
            row = {
                "schema": SCHEMA,
                "dataset": ds.DATASET_ID,
                "pid": pid,
                "rep": rep,
                "arm": plan.label,
                "model": plan.alias,
                "language": p.language,
                "source_type": p.source_type,
                "claims": [],
                "calls": call_summary(llm.calls),
                # an empty answer after the budget retry: the passage is an EMPTY ITEM (its key facts MISSED) and a
                # counted cut, never a void (PREREG section 7, review m13 / fold F9); production fails the job here
                "error": None if cut else {"class": type(exc).__name__},
                "cut": {"class": type(exc).__name__} if cut else None,
            }
        else:
            if budget is not None and ceiling_refused(llm.calls):
                # a refused call the path swallowed (the support judge's no-answer): the output is not the arm's
                return ceiling_unit(unit, llm.calls)
            row = unit_row(p, rep, plan.label, plan.alias, prep, llm.calls)
            want_stamp = arm_spec.claim_stamp if arm_mode else plan.profile_deployed["claim_stamp"]
            if row["claim_stamps"] and row["claim_stamps"] != [want_stamp]:
                add_void(f"D3 {pid} rep {rep}: stored claim stamp {row['claim_stamps']}")
        call_checks(pid, rep, llm.calls)
        if arm_mode:
            side = sidefile.side_row(
                leg="S",
                arm=str(plan.arm),
                run=rep,
                unit_id=pid,
                language=p.language,
                source_type=p.source_type,
                chunks=[c.as_dict() for c in doc.chunks],
                prep=prep,
                adapter=seams.adapter,
                error=row.get("error"),
                cut=row.get("cut"),
            )
            unit_calls, unit_raw = sidefile.split_calls(llm.calls, pid, rep)
            with void_lock:
                rows[unit] = row
                side_rows[unit] = side
                raw_rows[unit] = unit_raw
                unit_call_rows[unit] = [
                    {"pid": pid, "rep": rep, "unit_id": pid, "run": rep, **c} for c in unit_calls
                ]
            return {"pid": pid, "rep": rep}
        with void_lock:
            rows[unit] = row
            call_rows.extend({"pid": pid, "rep": rep, **c} for c in llm.calls)
        return {"pid": pid, "rep": rep}

    log: list[dict[str, Any]] = []
    started = utc_now()
    if budget is not None:
        # every final chat-route ledger row of a call is counted against it (the unit of `xb2_launch.sh spent`)
        restore_ledger = budget_mod.counting_ledger(budget)
    try:
        stats = bounded_run(
            units,
            one,
            k=int(plan.width["k"]),
            log_append=log.append,
            decided_ids=set,
            # at the call ceiling no new unit starts (rules call_ceiling.runtime); in-flight units finish
            should_halt=lambda: bool(void) or bool(budget is not None and budget.reached),
            unit_id=lambda u: f"{u[1]}#r{u[0]}",
        )
    finally:
        if restore_ledger is not None:
            restore_ledger()
    finished = utc_now()
    ident_after = {a: read_identity(a) for a in watched}
    moved, moved_detail = identity_moved(
        {a: v for a, v in ident_before.items() if a not in optional_unread},
        {a: v for a, v in ident_after.items() if a not in optional_unread},
    )
    if moved:
        add_void(f"IDENTITY moved or unread at the end: {moved_detail}")
    gateway_ledger.flush()
    ledger_rows = list(gateway_ledger.read(run_dir / "gateway-ledger"))
    for prob in sorted(
        set(
            ledger_problems(
                ledger_rows,
                plan.routed,
                require_engine,
                judge_routed,
                judge_require_engine=judge_arm,
            )
        )
    ):
        add_void(f"LEDGER {prob}")
    for r in log:
        if r.get("error"):
            add_void(f"unit {r.get('unit_id')}: {r['error']}")
    if DB_GUARD["attempts"]:
        add_void(f"{DB_GUARD['attempts']} database connection attempt(s) (the run opens none)")
    done_rows = [rows[u] for u in units if u in rows]
    pred = run_dir / f"{run_id}.xc2-predictions.jsonl"
    pred.write_text(
        "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in done_rows),
        encoding="utf-8",
    )
    arm_files: dict[str, Any] = {}
    if arm_mode:
        # prompt-arm mode: the unit order of the plan, each unit's calls numbered (deterministic); text only in raw
        call_rows = [c for u in units for c in unit_call_rows.get(u, [])]
        names = sidefile.file_names(run_id)
        arm_files = {
            "side": names["side"],
            "raw": names["raw"],
            "side_sha256": sidefile.write_jsonl(
                run_dir / names["side"], [side_rows[u] for u in units if u in side_rows]
            ),
            "raw_sha256": sidefile.write_jsonl(
                run_dir / names["raw"], [r for u in units for r in raw_rows.get(u, [])]
            ),
            "derived": names["derived"],
        }
    calls_path = run_dir / f"{run_id}.calls.jsonl"
    calls_path.write_text(
        "".join(json.dumps(c, sort_keys=True, ensure_ascii=False) + "\n" for c in call_rows),
        encoding="utf-8",
    )
    judge_models = Counter(str(c.get("model")) for c in call_rows if c.get("class") == "judge")
    judge_engines = Counter(str(c.get("engine")) for c in call_rows if c.get("class") == "judge")
    run_json = {
        "schema": "xc2-run-1",
        "run_id": run_id,
        "label": plan.label,
        "model": plan.alias,
        "reps": plan.reps,
        "started": started,
        "finished": finished,
        "void": bool(void),
        "void_reasons": sorted(set(void))[:200],
        "dataset": {
            "id": plan.dataset.dataset_id,
            "version": plan.dataset.version,
            "manifest_sha256": plan.dataset.manifest_sha256,
            "dir": str(plan.dataset.ds_dir),
        },
        "deployed_toml": {"path": str(plan.deployed_toml), "sha256": plan.deployed_sha256},
        "tool_tree": tree_state(REPO),
        "deployed_tree": tree_state(plan.deployed_toml.parent),
        "derived_toml": {
            "path": str(toml_path),
            "sha256": hashlib.sha256(toml_path.read_bytes()).hexdigest(),
            "source": plan.derived_source,
        },
        "d2": {"differing_keys": plan.diff, "alias_rows": plan.alias_rows, "verdict": "PASS"},
        "d3": {
            "profile": plan.profile_deployed,
            "config_verdict": "PASS",
            "observed_system_sha256": dict(
                Counter(f"{c.get('class')}:{c.get('system_sha256')}" for c in call_rows)
            ),
        },
        "d4_support_judge": {
            "follows": "[extraction].endpoint"
            if not judge_arm
            else f"the production alias {cand.judge_alias if cand else None!r} (extractor-only arm)",
            "requested_models": dict(judge_models),
            "placed_engines": dict(judge_engines),
        },
        "routed_aliases": list(plan.routed),
        "width": plan.width,
        "fanout": {**stats.as_dict(), "k": int(plan.width["k"])},
        "identity_start": ident_before,
        "identity_end": ident_after,
        "identity_moved": moved,
        "identity_detail": moved_detail,
        "identity_reference": identity_reference,
        "dispatch_url_set": bool(cfg.dispatch_url),
        "mode": "candidate" if cand is not None else "production-path",
        "candidate": None
        if cand is None
        else {
            "ruling": "R-144-13 (ad-hoc evaluation: any LAN OpenAI-compatible engine by URL; no km.toml, alias, "
            "dispatcher row or serve record changed)",
            "base_url": cand.base_url,
            "served_model": cand.model,
            "host_addresses": cand.host_addresses,
            "api_key_source": key_source,
            "dispatcher": "none (direct client)"
            + (
                "; KM_DISPATCH_URL was set and IGNORED for the candidate's client"
                + (" (used by the judge's, see judge_engine)" if judge_arm else "")
                if dispatch_env_ignored
                else ""
            ),
            "max_concurrency": plan.width["k"],
            "max_concurrency_source": plan.width["source"],
            "peak_in_flight_requests": gate.peak if gate is not None else None,
            "reasoning": (
                {"profile": CANDIDATE_REASONING_PROFILE, "off_body": cand.reasoning_off_body}
                if cand.reasoning_off_body
                else "Qwen chat-template switch (km.common.reasoning default profile)"
            ),
            "support_judge": judge_line(cand),
            "support_judge_arm": cand.arm,
            "judge_engine": None
            if not judge_arm
            else {
                "alias": cand.judge_alias,
                "routed": list(cand.judge_routed),
                "url": cfg_judge.dispatch_url,
                "admission": "km-dispatch /acquire (PLANE.06; review M1)",
                "width": cand.judge_width,
                "peak_in_flight_requests": judge_route.gate.peak if judge_route else None,
                "identity_start": {a: ident_before.get(a) for a in cand.judge_routed},
                "identity_end": {a: ident_after.get(a) for a in cand.judge_routed},
            },
            "engine_identity_start": ident_before.get(cand.model),
            "engine_identity_end": ident_after.get(cand.model),
            "doors": CANDIDATE_DOORS,
        },
        "per_language": per_language(done_rows, int(plan.profile_deployed["passes_max"])),
        "calls": call_summary(call_rows),
        "ledger_rows": len(ledger_rows),
        "ledger_final_status_400": sum(
            1 for r in ledger_rows if r.get("final") and r.get("status") == 400
        ),
        "retried_attempts": retried_attempts(ledger_rows),
        "main_toml_sha256": plan.main_toml_sha256,
        "context_window_tokens": plan.context_window_tokens,
        "reasoning_rows": plan.reasoning_rows,
        "reference_plane_passages_outside_selective_mode": plan.reference_plane_passages
        * plan.reps,
        "import_closure": import_closure(),
        "db_connect_attempts": DB_GUARD["attempts"],
        "pass1_view": (
            "claims whose sighting_passes hold valid pass 1 (the first VALID pass: phase 0 unless it was invalid)"
            if plan.profile_deployed["pass1_view_defined"]
            else None
        ),
        "limits": [
            "each passage is its own one-chunk request (production's first-pass requests mostly carry four chunks)",
            "no known-attribute list and no known-concept list (no store): the "
            f"{plan.reference_plane_passages} textbook / paper passages per rep are not run in reference-plane "
            "selective mode (continuity with D-755 and the r3 readings)",
            "on a one-chunk document the passes send byte-identical requests (batch permutation is a no-op at n = 1): "
            "the union adds the engine's run-to-run non-determinism only, not batch-composition diversity",
            "the gateway cache buster rides every call (EVAL.18)",
            "a mixed chunk carries no paragraph-vote plurality (build_inputs does not carry it)",
            "the dispatcher lane is 'bench' (no worker instance), not 'extract'",
        ],
        "files": {"predictions": pred.name, "calls": calls_path.name},
        "predictions_sha256": hashlib.sha256(pred.read_bytes()).hexdigest(),
    }
    if plan.limit_units is not None:
        run_json["limit_units"] = plan.limit_units
        run_json["of_record"] = False
    incomplete = False
    if budget is not None:
        not_run = [
            f"{pid}#r{rep}"
            for rep, pid in units
            if (rep, pid) not in rows and f"{pid}#r{rep}" not in ceiling_cut
        ]
        incomplete = bool(budget.refused or ceiling_cut or (budget.reached and not_run))
        run_json["call_ceiling"] = {
            **budget.as_dict(),
            # beside "used": the process ledger's own count (a live mismatch shows at once)
            "ledger_final_chat_rows": sum(
                1 for r in ledger_rows if r.get("final") and "chat" in str(r.get("route") or "")
            ),
            "rules": plan.call_budget["rules"],
            "rules_sha256": plan.call_budget["rules_sha256"],
            "ceiling_cut_units": sorted(ceiling_cut),
            "units_not_started": len(not_run) if budget.reached else 0,
        }
        run_json["incomplete"] = incomplete
        print(
            f"XC2RUN CALLS runtime door: total={budget.spent + budget.used} (spent {budget.spent} + this run "
            f"{budget.used}) approved={budget.approved} refused_calls={budget.refused} reached={budget.reached}",
            flush=True,
        )
        if incomplete:
            # OWN.01: the owner gets the count (rules call_ceiling.runtime: Leg S ends incomplete, NO READING)
            print(
                f"XC2RUN CALL-CEILING REACHED total={budget.spent + budget.used} (spent {budget.spent} + this run "
                f"{budget.used} ledger rows) approved={budget.approved} refused_calls={budget.refused} "
                f"overshoot={max(0, budget.spent + budget.used - budget.approved)} (CI-10 empty-length second requests "
                f"{budget.extra_rows}) cut_units={len(ceiling_cut)} units_not_started="
                f"{run_json['call_ceiling']['units_not_started']}: no new unit was launched, in-flight calls finished, "
                "the run is INCOMPLETE (NO READING)",
                flush=True,
            )
    if arm_mode:
        run_json.update(
            {
                "leg": "S",
                "arm": plan.arm,
                "prompt_variant": arm_spec.prompt_variant,
                "arm_file": {"path": str(plan.arms.path), "sha256": plan.arms.sha256},
                "arm_check": "PASS (xprompt.arms.Arms.check under the deployed km.toml, before any call)",
                "adapter": seams.adapter,
                "of_record": seams.adapter == "live"
                and plan.limit_units is None
                and not void
                and not incomplete,
                "limit_units": plan.limit_units,
                "peak_in_flight_requests": inflight.peak if inflight is not None else None,
                "launch_stamp": {
                    "deployed_toml_sha256": plan.deployed_sha256,
                    "lane_head": run_json["tool_tree"].get("head"),
                    "lane_dirty": run_json["tool_tree"].get("dirty"),
                    "prereg": plan.prereg,
                },
            }
        )
        run_json["files"].update(
            side=arm_files["side"], raw=arm_files["raw"], derived=arm_files["derived"]
        )
        run_json["side_sha256"] = arm_files["side_sha256"]
        run_json["raw_sha256"] = arm_files["raw_sha256"]
        run_json["calls_sha256"] = hashlib.sha256(calls_path.read_bytes()).hexdigest()
    (run_dir / "run.json").write_text(
        json.dumps(run_json, indent=1, sort_keys=True, default=str) + "\n", "utf-8"
    )
    if void:
        (run_dir / "VOID").write_text(
            "NO READING: this run is VOID; see run.json void_reasons\n"
            + "".join(f"{r}\n" for r in sorted(set(void))[:50]),
            encoding="utf-8",
        )
    print(
        f"XC2RUN DONE run_id={run_id} void={bool(void)} units={len(done_rows)}/{len(units)} "
        f"calls={len(call_rows)} k={plan.width['k']} peak={stats.max_in_flight_at_submit} dir={run_dir}"
    )
    for reason in sorted(set(void))[:20]:
        print(f"XC2RUN VOID {reason}")
    return (3 if void or incomplete else 0), run_dir


# ======================================================================================================== CLI


def export_fmg(predictions: Path, view: str, out: Path) -> int:
    from km.common.jsonl import jsonl_lines

    if out.exists():
        raise Refusal(f"{out} exists")
    if "local-only" not in out.resolve().parts:
        raise Refusal(
            f"{out}: an FM-G export carries passage text; write it under a local-only/ directory (LANE.09)"
        )
    run_json = predictions.parent / "run.json"
    if not run_json.is_file():
        raise Refusal(f"{run_json}: no run record beside the predictions")
    rec = json.loads(run_json.read_text(encoding="utf-8"))
    if rec.get("void", True):
        raise Refusal(f"{run_json}: the run is VOID (NO READING); nothing is exported")
    if rec.get("incomplete"):
        raise Refusal(
            f"{run_json}: the runtime call door cut the run INCOMPLETE (NO READING); nothing is exported"
        )
    rows = [
        json.loads(ln) for ln in jsonl_lines(predictions.read_text(encoding="utf-8")) if ln.strip()
    ]
    bad = [f"{r.get('pid')}#r{r.get('rep')}" for r in rows if r.get("error")]
    if bad:
        raise Refusal(
            f"{len(bad)} row(s) carry a plane error (e.g. {bad[0]}): a void run is never scored"
        )
    out.write_text(
        "".join(
            json.dumps(fmg_view(r, view), sort_keys=True, ensure_ascii=False) + "\n" for r in rows
        ),
        encoding="utf-8",
    )
    return len(rows)


def dry_run_env_notes(env_file: Path | None) -> list[str]:
    """Presence only, read from the process env and the env file (no network, no value printed)."""
    from km.common.config import DEFAULT_ENV_FILE, load_config

    cfg = load_config(env_file=env_file or DEFAULT_ENV_FILE)
    notes = [
        f"{k}=unset" if not os.environ.get(k) else f"{k}=SET (refused at run)" for k in REFUSED_ENV
    ]
    notes.append(f"KM_DISPATCH_URL={'set' if cfg.dispatch_url else 'UNSET (refused at run)'}")
    notes.append(f"KM_LLM_BASE_URL={'set' if cfg.llm_base_url else 'UNSET'}")
    notes.append(
        "SKIPPED (dry run, PLANE.18): the engine identity read of every routed alias, the dispatcher read, "
        "every model call"
    )
    return notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m xc2.run", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument(
        "--model",
        required=True,
        help="the gateway alias to run (the only variable); with --base-url, the engine's SERVED model name",
    )
    r.add_argument(
        "--base-url",
        default=None,
        help="CANDIDATE MODE (R-144-13): any LAN OpenAI-compatible engine or gateway, http://host:port/v1",
    )
    r.add_argument(
        "--max-concurrency",
        "--width",
        dest="max_concurrency",
        type=int,
        default=None,
        help="candidate mode: HARD ceiling on in-flight requests (every pass and the support judge); default the "
        f"engine-reported max_num_seqs, else {DEFAULT_MAX_CONCURRENCY}",
    )
    r.add_argument(
        "--reasoning-off-body",
        default=None,
        help="candidate mode: the JSON request fields that turn reasoning OFF on this serve (reasoning keys only), "
        'e.g. \'{"reasoning_effort": "none"}\'; default the Qwen chat-template switch',
    )
    r.add_argument(
        "--support-judge",
        choices=SUPPORT_JUDGE_ARMS,
        default="candidate",
        help="candidate mode (PREREG r2 section 12 D4): 'candidate' = the PIPELINE arm (the support judge follows "
        "[extraction].endpoint = the candidate; the default, as r1); 'production' = the EXTRACTOR-ONLY arm (the judge "
        "on the deployed [extraction].endpoint alias through the gateway, under its stated serve-arrangement cap)",
    )
    r.add_argument("--label", required=True)
    r.add_argument("--reps", type=int, default=1)
    r.add_argument(
        "--out", required=True, help="the run root (outputs go under <out>/local-only/<label>/)"
    )
    r.add_argument("--deployed-toml", default=None)
    r.add_argument("--derived-toml", default=None)
    r.add_argument("--dataset-dir", default=str(ds.DS_DIR))
    r.add_argument(
        "--arrangement", default=None, help="the serve-arrangement record (default: km's own path)"
    )
    r.add_argument(
        "--arm-file",
        default=None,
        help="PROMPT-ARM MODE (TASKPLAN-XB2 3.1): the xprompt arm file (xp-arms/1), checked before any call",
    )
    r.add_argument(
        "--arm", choices=("T", "X"), default=None, help="prompt-arm mode: the arm this run sends"
    )
    r.add_argument(
        "--limit-units",
        type=int,
        default=None,
        help="the first N units of a seeded order that holds every language (a THROWAWAY root: of_record false)",
    )
    r.add_argument(
        "--prereg-tag", default=None, help="the launch stamp: the PREREG's tag (with --prereg-path)"
    )
    r.add_argument(
        "--prereg-path", default=None, help="the launch stamp: the PREREG's path in that tag"
    )
    r.add_argument(
        "--spent",
        type=int,
        default=None,
        help="prompt-arm mode, REQUIRED live: calls this test already spent at this serve (the runtime call door "
        "counts each call when sent against the rules data's call_ceiling.approved_calls)",
    )
    r.add_argument(
        "--rules",
        default=None,
        help="the rules data (default eval/tools/xprompt/rules/xp-rules.json)",
    )
    r.add_argument(
        "--reference-identity",
        action="append",
        default=None,
        help="R-146-46 candidate runs (repeatable): a run.json / leg.json whose identity_start this run's start "
        "identity must equal, field by field; a difference prints every field and refuses before any call",
    )
    r.add_argument(
        "--ceiling-waived-by",
        default=None,
        help="a ruling id (R-146-46: no spend cap on local models): the runtime call door counts and prints, and "
        "refuses no call",
    )
    r.add_argument("--dry-run", action="store_true")
    e = sub.add_parser("export-fmg")
    e.add_argument("--predictions", required=True)
    e.add_argument("--view", choices=("union", "pass1"), required=True)
    e.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "export-fmg":
            n = export_fmg(Path(a.predictions), a.view, Path(a.out))
            print(f"XC2RUN EXPORT view={a.view} lines={n} out={a.out}")
            return 0
        out_root = Path(a.out).resolve()
        off_body = None
        if a.reasoning_off_body is not None:
            try:
                off_body = json.loads(a.reasoning_off_body)
            except json.JSONDecodeError as exc:
                raise Refusal(f"--reasoning-off-body is not JSON: {exc}") from exc
        plan = make_plan(
            alias=a.model,
            label=a.label,
            reps=a.reps,
            capture_dir=str(out_root / "local-only" / a.label / "<run id>" / "claimcapture"),
            deployed_toml=Path(a.deployed_toml) if a.deployed_toml else None,
            derived_toml=Path(a.derived_toml) if a.derived_toml else None,
            dataset_dir=Path(a.dataset_dir),
            arrangement_file=Path(a.arrangement) if a.arrangement else None,
            base_url=a.base_url,
            max_concurrency=a.max_concurrency,
            reasoning_off_body=off_body,
            support_judge=a.support_judge,
            arm_file=Path(a.arm_file) if a.arm_file else None,
            arm=a.arm,
            limit_units=a.limit_units,
            prereg_tag=a.prereg_tag,
            prereg_path=a.prereg_path,
            spent=a.spent,
            rules_path=Path(a.rules) if a.rules else None,
            reference_identity=[Path(x) for x in a.reference_identity or ()],
            ceiling_waived_by=a.ceiling_waived_by,
        )
        if plan.arms is not None and plan.call_budget is None:
            # the CLI has no stub adapter: an arm run is a live run, and its dry run is the live argv's (rc 2 both)
            raise Refusal(
                "a live prompt-arm run needs --spent (the runtime call door against R-146-18's approved calls; rules "
                "call_ceiling.runtime): the ledger's count of what this test already spent at this serve"
            )
        if a.dry_run:
            for line in plan_lines(plan, dry_run_env_notes(None)):
                print(line)
            print("XC2RUN DRY-RUN zero model calls made; nothing written")
            return 0
        for line in plan_lines(plan, []):
            print(line)
        code, _ = execute(plan, out_root)
        return code
    except (Refusal, ds.DatasetRefused) as exc:
        print(f"XC2RUN REFUSED {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
