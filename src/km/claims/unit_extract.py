"""The UNIT-INDEXED claims mode and the RELATION STEP (D-378 extraction candidate R5-ae / R5-ae2; DARK by lever).

This module is the production form of the extraction pilot's round-5 candidate (branch s142-extract-pilot, tool
``eval/tools/extract_pilot``: ``units.py``, ``wire.UnitLLM``, ``r5.relation_step`` at 7eca01d31; frozen spec
``eval/reports/session-142/extract-pilot/FREEZE-R5.txt``). Every request it builds is BYTE-IDENTICAL to the pilot's
request for the same document (pinned by ``tests/unit/claims/test_unit_extract_parity.py`` on a synthetic unit and by
``eval/tools/unit_extract_replay.py`` on stored pilot units). Nothing here runs unless
``[extraction.unit_indexed].enabled`` is true; with it false every request, payload and counter is today's.

THE CLAIMS PASSES (``[extraction.unit_indexed]``; the loop is production's own ``run_saturation``):

* every chunk's text is numbered by its validator LOCALITY UNITS — exactly ``km.claims.support.build_view`` with the
  chunk's per-language fold rules (what ``extract._SupportCtx.view`` builds) — by inserting ``[[u<k>]] `` before unit
  ``k``; nothing else in the text changes, and only the PROMPT carries markers (grounding, the validator and the judge
  read the original chunk text);
* the system prompt is ``prompts/extractor/unit-r5a.md`` rendered by the production renderer (pinned:
  :data:`UNIT_PROMPT_SHA256`); the guided-JSON schema is the unit-indexed one (:func:`unit_schema`): per chunk the
  entities and relations FIRST, then one entry per unit ``{"verdict": "fact" | "none", "claims": [claim minus
  span]}``, the claim definition taken from the request production built (so the per-document attribute_hint enum
  rides along);
* the answer is TRANSLATED into production's envelope before production validates it: every claim gets
  ``span = {quote: the unit's text, char_start, char_end: the unit's chunk-local offsets}``; production's support
  validator v2 then chooses the stored span from the value inside the unit (the unit start is the offset hint), its
  judge runs unchanged, and grounding is unchanged (INV.01);
* a truncated or loop-stopped answer is NOT salvaged (nothing is translated from it): production bisects; a
  schema-repair retry re-sends the original unit-indexed request (the pilot's behaviour).

THE RELATION STEP (``relation_step``; run once after the claims passes): one relation-only call per batch of 4 chunks
in seq order, given each chunk's text and, as KNOWN SUBJECTS, the first 40 distinct entity surfaces of the claims the
passes stored for it; it returns entities and relations only (no claims). A truncated, loop-stopped, unparseable or
context-overflowed multi-chunk answer is retried chunk by chunk; a single chunk that still fails stores nothing and
is counted. Its entities and relations are UNIONED into the stored payloads on production's de-dup keys (entity:
surface, entity_class, type_guess; relation: subj, predicate, obj, quote), the passes' record winning on a key —
only into chunks that HAVE a converged payload (a chunk the passes failed stays failed, so degraded regions are
unchanged). ``relation_step_prompt`` chooses R5-ae's prompt (``relation-step.md``) or R5-ae2's
(``relation-step-all-subjects.md``, which asks for one record for every known subject).

Pure string / JSON assembly plus the step's own generation loop; no DB access.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import jsonschema

from km.claims.output_budget import budget_after_overflow, window_output_budget
from km.claims.prompt import (
    _neutralize_chunk_tags,
    load_extractor_output_schema,
    render_extractor_prompt,
)
from km.claims.types import StagedEntity, StagedRelation
from km.common import gateway_ledger
from km.common.config import REPO_ROOT
from km.common.llm import context_overflow_prompt_tokens, is_context_overflow_400, thinking_kwargs

__all__ = [
    "BASE_PROMPT",
    "KNOWN_SUBJECTS_CAP",
    "MARK",
    "PROMPT_STAMPS",
    "RELATION_STEP_PROMPTS",
    "RELSTEP_BATCH",
    "RELSTEP_SCHEMA_NAME",
    "UNIT_PROMPT_SHA256",
    "UNIT_SCHEMA_NAME",
    "UnitContext",
    "UnitMode",
    "effective_variant",
    "live_prompt_pins",
    "numbered_text",
    "relation_step",
    "relstep_schema",
    "relstep_user",
    "translate_answer",
    "union_relation_step",
    "unit_mode",
    "unit_request",
    "unit_schema",
]

#: The marker inserted before every numbered unit (the pilot's ``units.MARK``).
MARK = "[[u{k}]] "
#: Conservative prompt-token cost of ONE marker (``[[u<k>]] ``: brackets, letter, digits, space — about 5-6 tokens on
#: the extract tokenizer; 8 bounds it). The markers are rendered AFTER the budget sees the chunk's chunker token_count,
#: so the budget adds them explicitly (R-144-15: with no fixed cap the margin is the only slack left).
MARK_TOKENS_EST = 8
#: Guided-JSON schema names. KEPT BYTE-EQUAL to the confirmed arm (they are request bytes: ``response_format.
#: json_schema.name``); a rename is cosmetic for decoding but moves every request off the confirmed bytes.
UNIT_SCHEMA_NAME = "d334_unit_extract"
RELSTEP_SCHEMA_NAME = "km_pilot_relstep"
RELSTEP_BATCH = 4
KNOWN_SUBJECTS_CAP = 40
#: The relation step's tag in the gateway ledger (``extract:<step>:b<batch>:n<chunks>:relstep[:s<seqs>]``), so
#: ``gateway_ledger.unit_class`` folds every request of the step into ONE ``extract:relstep`` class.
RELSTEP_UNIT_KIND = "relstep"

_PROMPT_DIR = REPO_ROOT / "prompts" / "extractor"
#: The claims-pass prompt file (byte-equal to the pilot's ``prompts/r5a.md``, file sha256 667c6534…).
UNIT_PROMPT_PATH = _PROMPT_DIR / "unit-r5a.md"
#: sha256 of the RENDERED claims-pass prompt under the deployed ``[languages].first_class`` minus
#: ``prompt.PROMPT_ENUMERATION_HELD_OUT`` (zh|ru|en; fa is first-class but held out, R-142-200 / D-393) — the bytes
#: the confirmation's R5-ae / R5-ae2 calls carried (ledger ``sys_sha`` 75a83190…). The mode REFUSES at stage start when
#: the render differs (a first_class or template change moves the bytes the confirmation measured).
UNIT_PROMPT_SHA256 = "75a8319037f5249ec4511350891eef2154bd069cb381778e60863ec32c0966e3"
#: ``relation_step_prompt`` value -> (file, sha256 of the RENDERED prompt the confirmation sent).
RELATION_STEP_PROMPTS: dict[str, tuple[Path, str]] = {
    # R5-ae (file sha256 bb1bff07…)
    "known_subjects": (
        _PROMPT_DIR / "relation-step.md",
        "21120d8526dd446c9dc4535c58a1053d6838fea924990e7600b28b9809e2d53c",
    ),
    # R5-ae2 (file sha256 0839cfbc…): one record for EVERY known subject the chunk names
    "every_known_subject": (
        _PROMPT_DIR / "relation-step-all-subjects.md",
        "5bad8d76f48f20111672b4b98eec6c84af239ddcb477f6e0439864f72dd97ed8",
    ),
}

#: Re-review r4 (R-142-217 flip): the FILE part of ``[extraction.unit_indexed].claim_extractor_version`` — the mode's
#: claim stamp and, with the mode on, the R-3 staleness key (:func:`km.claims.prompt.live_extractor_version`). The
#: km.toml string is what the stage stamps; this constant ties it to code beside the prompt pins
#: (``scripts/records/config_check.py`` refuses a km.toml whose stamp differs), so the stamp cannot drift by a
#: config-only edit. A prompt-FILE change moves a pin (the mode refuses, the lockstep fails); a config-only
#: ``relation_step_prompt`` / ``relation_step`` switch keeps this stamp, which is acceptable because the stamp keys
#: claim measurements and the relation step mints no claims (review f1). The name is descriptive and the OWNER may
#: rename it: change this constant and km.toml in ONE commit (every row stamped with the old name then reads stale).
#: R-142-220 (owner): renamed from the descriptive R5-ae2 name to "extractor-v2" (Version 2). The stamp names the
#: unit-indexed mode (UNIT_PROMPT_PATH + RELATION_STEP_PROMPTS), NOT the inert OI-20 envelope prompt file v2.md, which
#: stays unwired (tests/unit/claims/test_prompt_v2_envelope.py). Every R-3 matcher reads it as one whole ':'-field, so
#: it is disjoint from every v1.x stamp in both directions (tests/unit/claims/test_unit_extract_staleness.py).
UNIT_CLAIM_STAMP = "extractor-v2"

#: ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A D2): the lever value that names TODAY'S claims prompt (the base
#: family: :data:`UNIT_PROMPT_PATH` plus the file ``relation_step_prompt`` names, :data:`RELATION_STEP_PROMPTS`).
BASE_PROMPT = "r5a"
#: THE LEVER'S VALUES and the claim stamp each one is paired with (DESIGN-ADOPT-XP2A D2 / D3): the keys are exactly
#: the allowed values of ``[extraction.unit_indexed].prompt_variant``; the value is the FILE part the table's
#: ``claim_extractor_version`` must carry under that lever (``scripts/records/config_check.py`` pins the pair, the
#: ``km health`` lockstep reports and fails it). A variant value names a prompt of :mod:`km.claims.unit_extract_xp1`'s
#: table (its two files and its pins file). The eval-only variants (xp1, xp2b, xp2c) are NEVER lever values: they are
#: reachable by the ``prompt_variant=`` keyword of an eval caller only. "extractor-v3" is the next name of the owner's
#: own series (R-142-220 named Version 2 "extractor-v2"); a rename is the owner's (this table and km.toml in ONE
#: commit). The base stamp is :data:`UNIT_CLAIM_STAMP`.
PROMPT_STAMPS: dict[str, str] = {
    BASE_PROMPT: UNIT_CLAIM_STAMP,
    "xp2a": "extractor-v3",
    # R-147-54 (owner; controller D-1853, lane s147-noref): xp2a without the reference-plane rule and the KNOWN_CONCEPTS
    # context line. "extractor-v4" is the controller's proposal, the next name of the series (a rename is the owner's)
    "xp2d": "extractor-v4",
}

#: R-147-54 (owner; controller D-1853; R-142-226's direction): the claims prompts that carry NO reference-plane rule and
#: NO KNOWN_CONCEPTS context line. A PROPERTY of the prompt, declared beside the stamp table and read through
#: :func:`reference_plane_prompt` (never a name comparison at a call site). Under such a prompt the extract stage loads
#: no concept list (``extract.load_extract_doc``), hands none to a pass (``extract.prepare_extract`` drops one, and
#: ``extract.extract_chunks`` REFUSES one), so no request carries a KNOWN_CONCEPTS block (not even the cold-start
#: ``KNOWN_CONCEPTS = (none)``, OI-1204) and no staged claim is ``born_advisory`` (extract's reference_plane flag is
#: the list's presence). ``relate.reextract_check`` (the M22 runbook list) is inert under it. Every other prompt
#: (the base "r5a", xp1, xp2a) carries the rule; ``tests/unit/claims/test_no_reference_plane_variant.py`` reads the
#: prompt files to keep this set and their text in step.
NO_REFERENCE_PLANE: frozenset[str] = frozenset({"xp2d"})

_CHUNK_ID = re.compile(r'<chunk id="([^"]+)" language="')

#: D-383 F1 option B: the R-3 / INV.05 staleness key follows the mode's stamp. Every R-3 reader resolves the live
#: version through :func:`km.claims.prompt.live_extractor_version` (F1 option A, landed with this flag), so with the
#: mode on a spot-check / silver row measured under v1.3 reads STALE and a new row carries the mode's version.
#: :func:`require_preconditions` REFUSES the mode while this is False — a flip can never outrun the staleness rule.
STALENESS_FOLLOWS_MODE = True

#: D-383 m3: the per-pass counters the unit-indexed translation adds (seeded by extract_chunks only in the mode, so
#: the lever-off counter shape is unchanged).
UNIT_COUNTERS = (
    "unit_chunks_missing",
    "unit_units_missing",
    "unit_units_extra",
    "unit_requests_skipped",
)


# ---------------------------------------------------------------------------------------------------- the lever
@dataclass(frozen=True)
class UnitMode:
    """``[extraction.unit_indexed]`` read strictly (a typo'd value refuses before any model call)."""

    passes_min: int
    passes_max: int
    batch_chunks_max: int
    repetition_max_pattern_size: int
    extractor_version: str
    relation_step: bool
    relation_step_prompt: str
    #: ADOPT-XP2A (R-146-47): the claims prompt the mode runs, a key of :data:`PROMPT_STAMPS` (``BASE_PROMPT`` =
    #: today's prompts; a variant name = that variant's two files, ``relation_step_prompt`` recorded but not read).
    prompt_variant: str


#: The mode's own keys and their required types (every key is required: the table in km.toml is the one source).
_MODE_KEYS: dict[str, type] = {
    "enabled": bool,
    "claim_passes_min": int,
    "claim_passes_max": int,
    "claim_batch_chunks_max": int,
    "repetition_max_pattern_size": int,
    "claim_extractor_version": str,
    "relation_step": bool,
    "relation_step_prompt": str,
    # ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A D2): REQUIRED, no code default — a toml that does not say which
    # prompt it means refuses instead of meaning the old prompt
    "prompt_variant": str,
}


def unit_mode(ext: Mapping[str, Any]) -> UnitMode | None:
    """The mode when ``[extraction.unit_indexed].enabled`` is true, else None (absent table = off)."""
    tbl = ext.get("unit_indexed")
    if tbl is None:
        return None
    if not isinstance(tbl, Mapping):
        raise ValueError("[extraction.unit_indexed] must be a table")
    enabled = tbl.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError(f"[extraction.unit_indexed].enabled must be a boolean, got {enabled!r}")
    if not enabled:
        return None
    for key, typ in _MODE_KEYS.items():
        val = tbl.get(key)
        # bool is an int subclass: an int key never accepts a boolean
        if not isinstance(val, typ) or (typ is int and isinstance(val, bool)):
            raise ValueError(
                f"[extraction.unit_indexed].{key} must be a {typ.__name__}, got {val!r}"
            )
    unknown = set(tbl) - set(_MODE_KEYS)
    if unknown:
        raise ValueError(f"[extraction.unit_indexed]: unknown key(s) {sorted(unknown)}")
    if not 1 <= tbl["claim_passes_min"] <= tbl["claim_passes_max"]:
        raise ValueError(
            "[extraction.unit_indexed]: need 1 <= claim_passes_min <= claim_passes_max"
        )
    if tbl["claim_batch_chunks_max"] < 1 or tbl["repetition_max_pattern_size"] < 1:
        raise ValueError(
            "[extraction.unit_indexed]: claim_batch_chunks_max and the guard must be >= 1"
        )
    if tbl["relation_step_prompt"] not in RELATION_STEP_PROMPTS:
        raise ValueError(
            f"[extraction.unit_indexed].relation_step_prompt must be one of "
            f"{sorted(RELATION_STEP_PROMPTS)}, got {tbl['relation_step_prompt']!r}"
        )
    if tbl["prompt_variant"] not in PROMPT_STAMPS:
        # the eval-only variants (xp1, xp2b, xp2c) are never lever values (DESIGN-ADOPT-XP2A D5)
        raise ValueError(
            f"[extraction.unit_indexed].prompt_variant must be one of {sorted(PROMPT_STAMPS)}, "
            f"got {tbl['prompt_variant']!r}"
        )
    ver = tbl["claim_extractor_version"]
    stamp = ver.split("/", 1)[-1]
    # the ':'-delimited LIKE staleness filter (prompt.EXTRACTOR_VERSION): no `_`, `%` or `:` in the stamp
    if not stamp or any(ch in ver for ch in "_%:"):
        raise ValueError(
            "[extraction.unit_indexed].claim_extractor_version must be '<quant>/<stamp>' with a non-empty stamp and no "
            "'_', '%' or ':'"
        )
    return UnitMode(
        passes_min=tbl["claim_passes_min"],
        passes_max=tbl["claim_passes_max"],
        batch_chunks_max=tbl["claim_batch_chunks_max"],
        repetition_max_pattern_size=tbl["repetition_max_pattern_size"],
        extractor_version=ver,
        relation_step=tbl["relation_step"],
        relation_step_prompt=tbl["relation_step_prompt"],
        prompt_variant=tbl["prompt_variant"],
    )


def effective_variant(ext: Mapping[str, Any], override: str | None = None) -> str | None:
    """THE ONE RESOLUTION POINT of the claims prompt (DESIGN-ADOPT-XP2A D4): the prompt variant a call runs, or None
    for the base prompts (today's path, byte for byte). ``ext`` is the effective ``[extraction]`` section.

    * ``override`` None: the mode's lever value (None when the mode is off or the lever is :data:`BASE_PROMPT`);
    * ``override`` :data:`BASE_PROMPT`: None (the base path, whatever the lever says);
    * ``override`` a name of the variant table (:data:`km.claims.unit_extract_xp1.VARIANTS`): that name, after
      ``unit_extract_xp1.check_variant`` (its files must exist); refused with the mode off;
    * anything else: ``ValueError`` before any model call.

    Production's stage handler passes no override: production follows km.toml."""
    if override is None:
        mode = unit_mode(ext)
        if mode is None or mode.prompt_variant == BASE_PROMPT:
            return None
        override = mode.prompt_variant
    elif override == BASE_PROMPT:
        return None
    from km.claims import unit_extract_xp1

    # an unknown name refuses here (before the mode is read), naming the table
    unit_extract_xp1.check_variant(override)
    if unit_mode(ext) is None:
        raise ValueError(
            "prompt_variant needs [extraction.unit_indexed].enabled = true (the variant is of the unit-indexed mode)"
        )
    return override


def reference_plane_prompt(ext: Mapping[str, Any], override: str | None = None) -> bool:
    """Does the claims prompt this call resolves to (:func:`effective_variant`, ``override`` as there) carry the
    reference-plane rule, and so take a KNOWN_CONCEPTS list? False only for a prompt of :data:`NO_REFERENCE_PLANE`
    (R-147-54); True for the base prompts, the mode off (the legacy prompt) and every other variant. Refuses as
    :func:`effective_variant` refuses."""
    return effective_variant(ext, override) not in NO_REFERENCE_PLANE


def overlay(merged: dict) -> dict:
    """``extract._ext_cfg``'s overlay: with the mode ON, the loop's passes, batch ceiling, loop guard and stamp are the
    mode's (top-level keys stay what km.toml says — the six-pass default is untouched while the mode is off). The
    guard keeps the top-level dict's key order (only ``max_pattern_size`` moves). Mutates and returns ``merged``."""
    mode = unit_mode(merged)
    if mode is None:
        return merged
    merged["passes_min"] = mode.passes_min
    merged["passes_max"] = mode.passes_max
    merged["batch_chunks_max"] = mode.batch_chunks_max
    merged["batch_chunks_min"] = min(int(merged.get("batch_chunks_min", 1)), mode.batch_chunks_max)
    rd = dict(merged.get("repetition_detection") or {})
    rd["max_pattern_size"] = mode.repetition_max_pattern_size
    merged["repetition_detection"] = rd
    merged["extractor_version"] = mode.extractor_version
    return merged


def require_preconditions(ext: Mapping[str, Any]) -> None:
    """The mode's stage-start refusals (before any model call): the unit-indexed protocol needs guided JSON (the
    schema IS the protocol), support validator v2 (a translated claim's span is the WHOLE unit until the validator
    narrows it to the value; v1 would store whole-unit spans), no table-header injection (it rewrites the chunk text
    the markers index), and the pinned prompt bytes."""
    if not ext.get("guided_json_enabled"):
        raise ValueError("[extraction.unit_indexed] needs [extraction].guided_json_enabled = true")
    if str(ext.get("support_validator") or "v1") != "v2":
        raise ValueError("[extraction.unit_indexed] needs [extraction].support_validator = 'v2'")
    if ext.get("table_header_injection"):
        raise ValueError(
            "[extraction.unit_indexed] refuses [extraction].table_header_injection (it rewrites the numbered text)"
        )
    if not STALENESS_FOLLOWS_MODE:
        raise ValueError(
            "[extraction.unit_indexed] refused: the INV.05 / R-3 staleness key does not follow the mode stamp yet "
            "(D-383 F1: unit_extract.STALENESS_FOLLOWS_MODE is False)"
        )
    mode = unit_mode(ext)
    if mode is not None and mode.prompt_variant != BASE_PROMPT:
        # ADOPT-XP2A (DESIGN-ADOPT-XP2A 4.2): a variant lever needs its two prompt files and its pins file
        from km.claims import unit_extract_xp1

        unit_extract_xp1.check_variant(mode.prompt_variant)


def render_unit_prompt(cfg: Any) -> str:
    """The claims-pass system prompt, rendered by the production renderer; refuses unless it is the pinned bytes."""
    text = render_extractor_prompt(cfg, path=UNIT_PROMPT_PATH)
    got = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if got != UNIT_PROMPT_SHA256:
        raise ValueError(
            f"unit-indexed prompt renders {got[:12]} under this config, not the pinned {UNIT_PROMPT_SHA256[:12]}"
        )
    return text


def render_relation_step_prompt(cfg: Any, which: str) -> str:
    path, pin = RELATION_STEP_PROMPTS[which]
    text = render_extractor_prompt(cfg, path=path)
    got = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if got != pin:
        raise ValueError(
            f"relation-step prompt {which!r} renders {got[:12]}, not the pinned {pin[:12]}"
        )
    return text


def _prompt_reading(path: Path, text: str, pin: str, schema_name: str) -> dict[str, Any]:
    raw = text.encode("utf-8")
    try:
        rel = str(Path(path).resolve().relative_to(REPO_ROOT.resolve()))
    except ValueError:
        rel = str(path)
    return {
        "file": rel,
        "rendered_sha256": hashlib.sha256(raw).hexdigest(),
        "rendered_bytes": len(raw),
        "pin": pin,
        "schema_name": schema_name,
    }


def live_prompt_pins(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """THE ONE ANSWER to "which prompt bytes does this config send" (DESIGN-ADOPT-XP2A 4.2), for the km.toml dict
    ``cfg`` (None = the process km.toml). Used by the extract stage's prompt marker, the ``km health`` lockstep
    (``km.claims.prompt.prompt_version_lockstep``), ``scripts/ing2/v2_canary/v2mode.py`` and the deploy check
    (``scripts/deploy/extract_prompt_marker.py``).

    Returns, model-free and DB-free: ``unit_mode`` (the mode on); ``prompt_variant`` (the lever as the table states
    it, also with the mode off; None without a table); ``variant`` (:func:`effective_variant` with no override: None
    = the base prompts); the stamp pair (``claim_extractor_version``, its file part ``stamp``, ``stamp_expected`` =
    ``PROMPT_STAMPS[prompt_variant]``, ``stamp_matches_variant``); and per prompt (``unit``; ``relation_step``, None
    when the step is off; both None with the mode off) its ``file``, the ``rendered_sha256`` / ``rendered_bytes`` the
    PRODUCTION renderer gives under ``cfg`` now, its ``pin`` (the base: this module's pins; a variant: its pins file)
    and the guided-JSON ``schema_name`` its requests carry. A render that differs from its pin is REPORTED (both
    values), never raised: the stage's own render still refuses it. A malformed mode table raises (fail loud)."""
    if cfg is None:
        from km.common.lang import _loaded_toml

        cfg = _loaded_toml()
    ext = cfg.get("extraction") if isinstance(cfg, Mapping) else None
    ext = ext if isinstance(ext, Mapping) else {}
    tbl = ext.get("unit_indexed")
    tbl = tbl if isinstance(tbl, Mapping) else None
    mode = unit_mode(ext)
    lever = tbl.get("prompt_variant") if tbl is not None else None
    version = tbl.get("claim_extractor_version") if tbl is not None else None
    stamp = version.split("/", 1)[-1] if isinstance(version, str) else None
    expected = PROMPT_STAMPS.get(lever) if isinstance(lever, str) else None
    out: dict[str, Any] = {
        "unit_mode": mode is not None,
        "prompt_variant": lever,
        "variant": None,
        "claim_extractor_version": version,
        "stamp": stamp,
        "stamp_expected": expected,
        "stamp_matches_variant": expected is not None and stamp == expected,
        "unit": None,
        "relation_step": None,
    }
    if mode is None:
        return out
    render_cfg = cfg if isinstance(cfg, dict) and "languages" in cfg else None
    variant = effective_variant(ext)
    out["variant"] = variant
    if variant is None:
        out["unit"] = _prompt_reading(
            UNIT_PROMPT_PATH,
            render_extractor_prompt(render_cfg, path=UNIT_PROMPT_PATH),
            UNIT_PROMPT_SHA256,
            UNIT_SCHEMA_NAME,
        )
        if mode.relation_step:
            path, pin = RELATION_STEP_PROMPTS[mode.relation_step_prompt]
            out["relation_step"] = _prompt_reading(
                path, render_extractor_prompt(render_cfg, path=path), pin, RELSTEP_SCHEMA_NAME
            )
        return out
    from km.claims import unit_extract_xp1 as xp1

    pins = xp1.load_pins(variant=variant)["prompts"]
    out["unit"] = _prompt_reading(
        xp1.prompt_path("unit", variant),
        xp1.render_unchecked(render_cfg, "unit", variant),
        str(pins["unit"]["rendered_sha256"]),
        xp1.UNIT_SCHEMA_NAME,
    )
    if mode.relation_step:
        out["relation_step"] = _prompt_reading(
            xp1.prompt_path("relation_step", variant),
            xp1.render_unchecked(render_cfg, "relation_step", variant),
            str(pins["relation_step"]["rendered_sha256"]),
            xp1.RELSTEP_SCHEMA_NAME,
        )
    return out


# ---------------------------------------------------------------------------------------------------- units
def numbered_text(text: str, units: Sequence[tuple[int, int]]) -> str:
    """``text`` with ``[[u<k>]] `` inserted before every unit ``k`` (nothing else changes)."""
    out: list[str] = []
    cur = 0
    for k, (s, _e) in enumerate(units):
        out.append(text[cur:s])
        out.append(MARK.format(k=k))
        cur = s
    out.append(text[cur:])
    return "".join(out)


def _parse_mark(key: str) -> int | None:
    if key.startswith("u") and key[1:].isdecimal():  # never isdigit: int('²') raises (D-581)
        return int(key[1:])
    return None


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(props),
        "properties": props,
    }


def unit_schema(
    chunk_units: Sequence[tuple[str, Sequence[int]]], production_schema: Mapping[str, Any]
) -> dict[str, Any]:
    """The unit-indexed guided-JSON schema (the pilot's ``units.x1b_schema(full=True, graph_first=True)``, byte for
    byte): ``production_schema``'s ``$defs.claim`` minus ``span``; per chunk ``entities`` and ``relations`` FIRST,
    then ``u<k>`` entries in unit order."""
    defs = copy.deepcopy(dict(production_schema["$defs"]))
    claim = defs["claim"]
    claim["properties"].pop("span", None)
    claim["required"] = [r for r in claim["required"] if r != "span"]
    keep: dict[str, Any] = {"claim": claim}
    if "valueNormEnvelope" in defs:
        keep["valueNormEnvelope"] = defs["valueNormEnvelope"]
    keep["entry"] = _obj(
        {
            "verdict": {"type": "string", "enum": ["fact", "none"]},
            "claims": {"type": "array", "items": {"$ref": "#/$defs/claim"}},
        }
    )
    ref = {"$ref": "#/$defs/entry"}

    def chunk_obj(ks: Sequence[int]) -> dict[str, Any]:
        return _obj(
            {
                "entities": {"type": "array", "items": {"$ref": "#/$defs/entity"}},
                "relations": {"type": "array", "items": {"$ref": "#/$defs/relation"}},
                **{f"u{k}": ref for k in ks},
            }
        )

    keep["entity"] = defs["entity"]
    keep["relation"] = defs["relation"]
    schema = _obj({"chunks": _obj({cid: chunk_obj(ks) for cid, ks in chunk_units})})
    schema["$defs"] = keep
    return schema


@dataclass(frozen=True)
class _UnitChunk:
    text: str
    units: tuple[tuple[int, int], ...]


class UnitContext:
    """One ``extract_chunks`` call's unit table: envelope id -> (original chunk text, units). Read-only after
    construction (shared by the fan-out's worker threads)."""

    def __init__(
        self,
        chunks: Sequence[Mapping[str, Any]],
        units_of: Callable[[Mapping[str, Any]], Sequence[tuple[int, int]]],
        variant: str | None = None,
    ) -> None:
        """``units_of(chunk)`` = the chunk's validator locality units — ``extract._locality_units``, i.e. the ONE
        ``_SupportCtx.view`` path the v2 validator itself reads (``support.build_view`` with the chunk's per-language
        fold rules).

        ``variant`` (session 146 B1; ADOPT-XP2A, R-146-47): the prompt variant (:mod:`km.claims.unit_extract_xp1`)
        this call's requests are built and translated for, as :func:`effective_variant` resolved it (the lever or an
        eval caller's keyword); None = the base prompts (today's mode, byte for byte)."""
        self.variant = variant
        self._by_id: dict[str, _UnitChunk] = {}
        for c in chunks:
            self._by_id[str(c["id"])] = _UnitChunk(
                text=str(c.get("text", "")), units=tuple((int(s), int(e)) for s, e in units_of(c))
            )

    def get(self, cid: str) -> _UnitChunk:
        return self._by_id[cid]

    def marker_tokens(self, sub: Sequence[Mapping[str, Any]]) -> int:
        """Conservative prompt tokens :meth:`number` adds to ``sub``: :data:`MARK_TOKENS_EST` per numbered unit (a chunk
        the table does not carry adds none — :meth:`number` would refuse it anyway)."""
        n = 0
        for c in sub:
            uc = self._by_id.get(str(c.get("id")))
            if uc is not None:
                n += len(uc.units)
        return n * MARK_TOKENS_EST

    def number(self, sub: Sequence[Mapping[str, Any]]) -> list[dict]:
        """``sub`` with each chunk's text numbered (fresh dicts — the caller's chunks are never mutated)."""
        out: list[dict] = []
        for c in sub:
            uc = self._by_id[str(c["id"])]
            out.append({**c, "text": numbered_text(uc.text, uc.units)})
        return out


def unit_request(
    messages: Sequence[Mapping[str, Any]], extra_body: Mapping[str, Any], ctx: UnitContext
) -> tuple[list[dict], dict, list[str]]:
    """(messages, body, chunk ids) of the unit-indexed request for production's rendered batch request.

    ``messages`` are production's (system = the unit prompt, user = the numbered chunks, via ``extract_chunks``'
    render seam); a REPAIR request's assistant turn and repair instruction are dropped, so a repair re-sends the
    original request (the pilot's behaviour). ``extra_body`` is production's body: its ``response_format`` is
    replaced IN PLACE (key order kept) by the unit-indexed schema built from the claim definition it carries."""
    base = [dict(m) for m in messages if m.get("role") != "assistant"][:2]
    user = next(m for m in base if m.get("role") == "user")["content"]
    ids = _CHUNK_ID.findall(user)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("unit-indexed request: cannot read the request's chunk ids")
    rf = extra_body.get("response_format")
    if not isinstance(rf, Mapping):
        raise ValueError("unit-indexed request: production's body carries no guided-JSON schema")
    build, name = unit_schema, UNIT_SCHEMA_NAME
    if ctx.variant is not None:
        # session 146 B1: the variant's keys reach ONLY the variant's builder (review r1 m6)
        from km.claims import unit_extract_xp1 as xp1

        build, name = xp1.unit_schema, xp1.UNIT_SCHEMA_NAME
    schema = build(
        [(cid, range(len(ctx.get(cid).units))) for cid in ids], rf["json_schema"]["schema"]
    )
    body = copy.deepcopy(dict(extra_body))
    body["response_format"] = {
        "type": "json_schema",
        "json_schema": {"name": name, "schema": schema, "strict": True},
    }
    return base, body, ids


#: OI-1392: the switch, ``[extraction].quote_stand_ins``. NOT in ``extract._EXT_DEFAULTS`` nor (while off) in km.toml:
#: a key there would move the call journal's inputs digest and kmeval's settings before anything changed.
QUOTE_LEVER = "quote_stand_ins"


def quote_stand_ins(ext: Mapping[str, Any]) -> bool:
    """Are the passages :func:`_cuts_values` names shown with stand-ins for their curly double quotes in EVERY
    extraction request (claims pass, its repair, relation step)? Read strictly; absent = off = today's bytes."""
    on = ext.get(QUOTE_LEVER, False)
    if not isinstance(on, bool):
        raise ValueError(f"[extraction].{QUOTE_LEVER} must be a boolean, got {on!r}")
    return on


#: Bracket pairs that can stand in for curly double quotes, tried in this order: for ``“…”``, and for ``„…“``.
_STAND_INS_HIGH = ("「」", "『』", "‹›", "«»")
_STAND_INS_LOW = ("«»", "‹›", "『』", "「」")
_CHUNK_BLOCK = re.compile(r'(?=<chunk id=")')
_CHUNK_LANGUAGE = re.compile(r'<chunk id="[^"]*" language="([^"]*)"')
_HAN = re.compile(r"[\u4e00-\u9fff]")


def _low_high(block: str) -> bool:
    """Does the passage quote the low-high way (``„…“``: the character that OPENS elsewhere closes here)?"""
    return "„" in block and "“" in block and "”" not in block


def _cuts_values(block: str) -> bool:
    """The passages a FIRST request shows with stand-ins (OI-1392): curly quotes in Chinese, where the model breaks
    values off at the opening quote. Measured by language, plain twice against swapped: in the other languages it
    writes the quote escaped and the value is whole, and a stand-in only made it leave the quote marks out (Spanish,
    Italian, Portuguese, Persian). German ``„…“`` often misses its closing mark; a stand-in mends that, but both
    readings with it held about 6 % fewer facts, so it is left to the retry of a looped passage."""
    m = _CHUNK_LANGUAGE.match(block)
    language = m.group(1) if m else ""
    return ("“" in block or "”" in block) and (
        language == "zh" or (language == "mixed" and _HAN.search(block) is not None)
    )


@dataclass(frozen=True)
class QuoteSwap:
    """The curly double quotes of a request's passages written as bracket pairs, one character for one, and back
    (:func:`quote_swap`)."""

    high: str  # stands for “ ”
    low: str  # stands for „ “ in a low-high passage; "" = the request shows none
    every: bool  # every passage (a looped one's retry), or only those of :func:`_cuts_values`

    def messages(self, messages: Sequence[Mapping[str, Any]]) -> list[dict]:
        """The request's messages, the user turn's passages swapped one by one; the system prompt is not touched."""
        return [
            {**m, "content": "".join(self._block(b) for b in _CHUNK_BLOCK.split(m["content"]))}
            if m.get("role") == "user"
            else dict(m)
            for m in messages
        ]

    def _block(self, block: str) -> str:
        if not (self.every or _cuts_values(block)):
            return block
        if _low_high(block):
            return block.replace("„", self.low[0]).replace("“", self.low[1])
        return block.replace("“", self.high[0]).replace("”", self.high[1])

    def restore(self, raw: str) -> str:
        """The answer with the curly quotes put back, a stand-in written as a JSON escape (``\\u300c``) included."""
        for stand_in, quote in zip(self.high + self.low, "“”„“", strict=False):
            # an escaped backslash before "u300c" is the passage's own text (\\\\u300c), not an escape
            raw = re.sub(
                rf"(?<!\\)((?:\\\\)*)\\u(?i:{ord(stand_in):04x})", rf"\g<1>{quote}", raw
            ).replace(stand_in, quote)
        return raw


def quote_swap(
    messages: Sequence[Mapping[str, Any]], body: Mapping[str, Any], *, every: bool
) -> QuoteSwap | None:
    """How this request's curly double quotes can be shown another way, or None: nothing to swap.

    THE FAULT. The model copies ``…从“跟跑”…`` into a JSON value and writes the curly quote as a plain ``"``. That
    closes the string in the middle of the passage. Then either the answer goes on, and "stop at the opening quote" is
    stored as a verbatim piece of the passage, without a trace (OI-1392); or the guided JSON allows nothing the model
    wants to say and it writes white space until the loop stop (OI-980: all 30 kept replies of the ten passages no
    reading answered). A higher temperature or a repetition penalty leaves the quote where it is; guillemets and
    corner brackets are copied as they are.

    So the passage is shown with a bracket pair JSON knows nothing of, and :meth:`QuoteSwap.restore` puts the curly
    quotes back before anything reads the answer: every value is compared with the unchanged passage, at unchanged
    offsets (INV.01). The two pairs occur nowhere in the request, or a genuine bracket would come back as a quote.

    ``every`` True: the retry of a passage that looped (OI-980), whatever its language. False: a first request, only
    the passages of :func:`_cuts_values`."""
    everything = "".join(str(m.get("content")) for m in messages) + json.dumps(
        body.get("response_format"), ensure_ascii=False
    )

    def free(pairs: Sequence[str], taken: str = "") -> str | None:
        return next((p for p in pairs if p != taken and not any(c in everything for c in p)), None)

    low_high = any(
        _low_high(b) and (every or _cuts_values(b))
        for m in messages
        if m.get("role") == "user"
        for b in _CHUNK_BLOCK.split(str(m["content"]))
    )
    high = free(_STAND_INS_HIGH)
    low = free(_STAND_INS_LOW, taken=high or "") if low_high else ""
    if high is None or low is None:
        return None
    swap = QuoteSwap(high, low, every)
    return swap if swap.messages(messages) != [dict(m) for m in messages] else None


def _bump(counters: dict | None, key: str, n: int) -> None:
    if counters is not None and n:
        counters[key] = counters.get(key, 0) + n


def translate_answer(
    raw: str | None, ids: Sequence[str], ctx: UnitContext, counters: dict | None = None
) -> str | None:
    """A unit-indexed answer as production's envelope JSON, or ``raw`` unchanged when it does not parse (production's
    validator then refuses it and runs its repair once). Per requested chunk: entities and relations pass through;
    every claim of every numbered unit gets ``span = {quote: the unit's text, char_start, char_end}`` (chunk-local); an
    unknown unit key is ignored.

    D-383 m3 (wording corrected per re-review r1): a chunk MISSING from the answer (or not an object) is LEFT OUT of
    the envelope; on this clean-parse path production's batch branch is authoritative and DEFAULT-FILLS the omitted id
    with an empty entry (extract.py, the (B4) branch) — it is never re-queried (the coverage-set re-query runs only on
    the truncated / salvage path, which unit mode never reaches with an answer). That equals the pilot's empty entry;
    guided JSON requires every chunk key, so the case is near-impossible. ``counters`` (the pass's) counts missing
    chunks and missing / extra unit keys.

    A context with a prompt variant (session 146 B1; ADOPT-XP2A) is translated by the variant's own translator
    (:func:`km.claims.unit_extract_xp1.translate_answer`: ids -> surfaces, its drops and counters)."""
    if ctx.variant is not None:
        from km.claims import unit_extract_xp1 as xp1

        return xp1.translate_answer(raw, ids, ctx, counters)
    try:
        got = json.loads(raw or "")["chunks"]
    except (ValueError, KeyError, TypeError):
        return raw
    if not isinstance(got, Mapping):
        return raw
    env: dict[str, Any] = {"chunks": {}}
    for cid in ids:
        uc = ctx.get(cid)
        entries = got.get(cid)
        if not isinstance(entries, Mapping):
            _bump(counters, "unit_chunks_missing", 1)
            continue
        n_units = len(uc.units)
        want = {f"u{k}" for k in range(n_units)}
        keys = {str(k) for k in entries}
        _bump(counters, "unit_units_missing", len(want - keys))
        _bump(counters, "unit_units_extra", len(keys - want - {"entities", "relations"}))
        out_claims: list[Any] = []
        for key, entry in entries.items():
            k = _parse_mark(str(key))
            if k is None or k >= n_units:
                continue
            s, e = uc.units[k]
            for c in (entry or {}).get("claims") or [] if isinstance(entry, Mapping) else []:
                c2 = dict(c) if isinstance(c, Mapping) else c
                if isinstance(c2, dict):
                    c2["span"] = {"quote": uc.text[s:e], "char_start": s, "char_end": e}
                out_claims.append(c2)
        env["chunks"][cid] = {
            "entities": list(entries.get("entities") or []),
            "relations": list(entries.get("relations") or []),
            "claims": out_claims,
        }
    return json.dumps(env, ensure_ascii=False)


def empty_answer(ids: Sequence[str], ctx: UnitContext) -> str | None:
    """D-383 m1: the pilot's no-call answer — when EVERY chunk of a request has zero numbered units there is nothing to
    ask, so no call is made and every chunk gets an empty entry (the pilot's ``UnitLLM`` skip). None = ask."""
    if any(ctx.get(cid).units for cid in ids):
        return None
    return json.dumps({"chunks": {c: {"entities": [], "relations": [], "claims": []} for c in ids}})


# ---------------------------------------------------------------------------------------------------- relation step
def _attr(value: object) -> str:
    """A chunk-block attribute value as the confirmed relation step rendered it (RAW — ``>`` and ``&`` stay
    literal, unlike the claims render's ``html.escape``) with the two forgery guards only: the tag-name break and
    ``"`` -> ``&quot;`` (so a value can never close its attribute). Byte-equal to the pilot's render whenever the
    value carries neither ``<chunk`` nor ``"`` (none of the pilot packs' 300 chunks does)."""
    return _neutralize_chunk_tags(str(value)).replace('"', "&quot;")


def relstep_schema(chunk_ids: Sequence[str]) -> dict[str, Any]:
    """``{"chunks": {<id>: {"entities": [...], "relations": [...]}}}`` with the BASE schema's entity / relation
    ``$defs`` (the pilot's ``r5.relstep_schema``, byte for byte)."""
    prod = load_extractor_output_schema()
    defs = {
        "entity": copy.deepcopy(prod["$defs"]["entity"]),
        "relation": copy.deepcopy(prod["$defs"]["relation"]),
    }
    chunk = _obj(
        {
            "entities": {"type": "array", "items": {"$ref": "#/$defs/entity"}},
            "relations": {"type": "array", "items": {"$ref": "#/$defs/relation"}},
        }
    )
    schema = _obj({"chunks": _obj({cid: chunk for cid in chunk_ids})})
    schema["$defs"] = defs
    return schema


def relstep_user(chunks: Sequence[Mapping[str, Any]], subjects: Mapping[str, Sequence[str]]) -> str:
    """The relation step's user message: per chunk its block and its ``<known_subjects>`` line."""
    parts: list[str] = []
    for c in chunks:
        cid = str(c["id"])
        parts.append(
            f'<chunk id="{_attr(cid)}" language="{_attr(c.get("language") or "")}" '
            f'section="{_attr(c.get("section") or "")}">'
            f"{_neutralize_chunk_tags(str(c.get('text', '')))}</chunk>"
        )
        # D-383 m9: model-derived surfaces are tag-neutralised like chunk text (byte-equal unless one carries `<chunk`)
        subj = _neutralize_chunk_tags("; ".join(list(subjects.get(cid, ()))[:KNOWN_SUBJECTS_CAP]))
        parts.append(f'<known_subjects chunk="{_attr(cid)}">{subj}</known_subjects>')
    return "\n".join(parts)


def relstep_output_budget(
    ext: Mapping[str, Any],
    system_text: str,
    user: str,
    batch: Sequence[Mapping[str, Any]],
    extra_tokens: int = 0,
) -> int:
    """One relation-step request's ``max_tokens``: the window alone (owner ruling R-144-15; the step's former fixed
    ``relation_step_max_tokens`` 30720 is removed with ``[extraction].max_output_tokens``). The prompt estimate counts
    each chunk's text by its chunker ``token_count`` where one is given (the BGE-M3 tokenizer, not the extract model's:
    near, not exact; char/4 undercounts non-Latin text far more) and
    char/4 for the rest (system text, tags, known subjects); the margin absorbs the residual, and an overflow is the
    contained context-overflow 400 (the batch retries chunk by chunk). ``extra_tokens`` (session 146 B1, the prompt
    variant's numbered chunks: :meth:`UnitContext.marker_tokens`) is added to the estimate; 0 = today's."""
    exact = 0
    exact_chars = 0
    for c in batch:
        tc = c.get("token_count")
        if isinstance(tc, int) and not isinstance(tc, bool) and tc > 0:
            exact += tc
            exact_chars += len(str(c.get("text", "")))
    est_prompt = (
        (len(system_text) + max(0, len(user) - exact_chars)) // 4 + exact + int(extra_tokens)
    )
    return window_output_budget(ext, est_prompt)


def known_subjects(claims: Sequence[Mapping[str, Any]]) -> list[str]:
    """The distinct stripped ``entity_surface`` values of a chunk's stored claims, in claim order."""
    seen: list[str] = []
    for cl in claims:
        s = str(cl.get("entity_surface") or "").strip()
        if s and s not in seen:
            seen.append(s)
    return seen


def _relstep_tag(index: int, batch: Sequence[Mapping[str, Any]], singly: bool) -> str:
    tag = f"{gateway_ledger.EXTRACT_UNIT_PREFIX}step:b{index}:n{len(batch)}:{RELSTEP_UNIT_KIND}"
    if singly:
        seqs = [c.get("seq") for c in batch]
        if seqs and all(isinstance(q, int) and not isinstance(q, bool) for q in seqs):
            tag += ":s" + ",".join(str(q) for q in seqs)
    return tag


@functools.lru_cache(maxsize=2)
def _record_validator(kind: str) -> Any:
    """A validator for ONE relation-step record against the BASE schema's ``$defs.<kind>`` (entity | relation)."""
    defs = load_extractor_output_schema()["$defs"]
    return jsonschema.Draft202012Validator({"$ref": f"#/$defs/{kind}", "$defs": defs})


def _staged_entity(e: Any) -> dict | None:
    """D-383 m2: a record that fails the schema (a missing or non-string field) is DROPPED (counted by the caller),
    never coerced — a None must not become the string "None"."""
    if not isinstance(e, Mapping) or not _record_validator("entity").is_valid(dict(e)):
        return None
    try:
        return staged_entity_dict(
            StagedEntity(
                surface=str(e["surface"]),
                entity_class=str(e["entity_class"]),
                type_guess=str(e["type_guess"]),
                identifiers=dict(e.get("identifiers") or {}),
            )
        )
    except (KeyError, TypeError, ValueError):
        return None


def _staged_relation(r: Any) -> dict | None:
    """D-383 m2: schema-validated as :func:`_staged_entity`."""
    if not isinstance(r, Mapping) or not _record_validator("relation").is_valid(dict(r)):
        return None
    try:
        return staged_relation_dict(
            StagedRelation(
                subj_surface=str(r["subj_surface"]),
                predicate=str(r["predicate"]),
                obj_surface=str(r["obj_surface"]),
                quote=str(r["quote"]),
                extraction_conf=float(r.get("extraction_conf", 1.0)),
            )
        )
    except (KeyError, TypeError, ValueError):
        return None


def relation_step(
    llm: Any,
    ext: Mapping[str, Any],
    chunks: Sequence[Mapping[str, Any]],
    claims_by_id: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    system_text: str,
    k: int,
    heartbeat: Callable[[], None] | None = None,
    unit_ctx: UnitContext | None = None,
) -> tuple[dict[str, dict[str, list[dict]]], dict[str, Any]]:
    """Run the relation step over ``chunks`` (envelope dicts; sorted here by seq) — one request per batch of
    :data:`RELSTEP_BATCH`, fanned out at ``k``. Each request's output budget is the window alone
    (:func:`relstep_output_budget`, owner ruling R-144-15). Returns (envelope id -> {entities, relations} in production's staged
    shapes, the step's record: request outcomes, failed chunk ids, malformed records dropped).

    ``unit_ctx`` with a prompt variant (session 146 B1; ADOPT-XP2A: the lever's or an eval keyword's, resolved by
    :func:`effective_variant`; None = the base prompts): each chunk's text
    is numbered with the claims passes' unit markers, the request carries the variant's schema, and every answer is
    translated and staged by the variant (:func:`km.claims.unit_extract_xp1.stage_relstep_chunk`); the record gains
    the variant's counters under ``xp1``."""
    from km.common.fanout import run_fanout

    xp1: Any = None
    if unit_ctx is not None and unit_ctx.variant is not None:
        from km.claims import unit_extract_xp1 as xp1
    xp1_counters: dict[str, int] = {}

    ordered = sorted(chunks, key=lambda c: int(c.get("seq") or 0))
    subjects = {str(c["id"]): known_subjects(claims_by_id.get(str(c["id"])) or []) for c in ordered}
    rd = ext.get("repetition_detection")
    read_timeout = float(ext["llm_read_timeout_s"])
    temperature = float(ext["temperature"])
    model = ext["endpoint"]
    stand_ins = quote_stand_ins(ext)
    #: singleton context-overflow 400s self-healed by one retry (review m1/m2); recorded only when non-zero, so the
    #: step's record keeps its shape on every run that needed none
    overflow_retries = [0]
    overflow_lock = (
        threading.Lock()
    )  # relstep_request runs on run_fanout worker threads (re-review n1)

    def relstep_request(
        index: int, batch: Sequence[Mapping[str, Any]], singly: bool
    ) -> list[tuple[str, Any]]:
        ids = [str(c["id"]) for c in batch]
        body: dict[str, Any] = {}
        if rd:
            body["repetition_detection"] = dict(rd)
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": RELSTEP_SCHEMA_NAME if xp1 is None else xp1.RELSTEP_SCHEMA_NAME,
                "schema": relstep_schema(ids) if xp1 is None else xp1.relstep_schema(ids),
                "strict": True,
            },
        }
        body["cache"] = {"no-cache": True}
        if xp1 is None:
            user = relstep_user(batch, subjects)
            max_tokens = relstep_output_budget(ext, system_text, user, batch)
        else:
            assert unit_ctx is not None
            user = relstep_user(unit_ctx.number(batch), subjects)
            max_tokens = relstep_output_budget(
                ext, system_text, user, batch, unit_ctx.marker_tokens(batch)
            )
        messages = [
            {"role": "system", "content": system_text},
            {"role": "user", "content": user},
        ]
        swap = quote_swap(messages, body, every=False) if stand_ins else None
        if swap is not None:
            messages = swap.messages(messages)
        failed = False
        raw: str | None = None
        budget = max_tokens
        for attempt in (0, 1):
            try:
                with gateway_ledger.request_unit(_relstep_tag(index, batch, singly)):
                    raw, finish, stop = llm.generate_verbose(
                        messages,
                        model=model,
                        max_tokens=budget,
                        temperature=temperature,
                        # thinking stated OFF at the call (OI-407 census; the extract serve's request shape)
                        extra_body={**body, **thinking_kwargs(False)},
                        read_timeout_s=read_timeout,
                        max_retry_tokens=budget,
                    )
                failed = finish == "length" or stop == "repetition_detected"
                break
            except Exception as exc:  # noqa: BLE001 — only a context-overflow 400 is contained; anything else raises
                if not is_context_overflow_400(exc):
                    raise
                # s144-outbudget review m1/m2: a SINGLE-chunk request (nothing left to split) whose prompt estimate
                # missed is retried once at the budget the engine's own prompt count allows
                retry = (
                    budget_after_overflow(ext, budget, context_overflow_prompt_tokens(exc))
                    if len(batch) == 1 and attempt == 0
                    else None
                )
                if retry is None:
                    failed = True
                    break
                with overflow_lock:
                    overflow_retries[0] += 1
                budget = retry
        got: Any = None
        if not failed:
            if swap is not None and raw:
                raw = swap.restore(raw)
            try:
                got = json.loads(raw or "")["chunks"]
            except (ValueError, KeyError, TypeError):
                failed = True
            if not isinstance(got, Mapping):
                failed = True
        if failed:
            if len(batch) > 1:
                out: list[tuple[str, Any]] = [("req", "retried_singly")]
                for c in batch:
                    out.extend(relstep_request(index, [c], True))
                return out
            return [("req", "failed"), ("failed", ids[0])]
        assert isinstance(got, Mapping)
        res: list[tuple[str, Any]] = [("req", "ok")]
        for cid in ids:
            val = got.get(cid)
            res.append((cid, val if isinstance(val, Mapping) else {}))
        return res

    batches = [ordered[i : i + RELSTEP_BATCH] for i in range(0, len(ordered), RELSTEP_BATCH)]
    graph: dict[str, dict[str, list[dict]]] = {}
    outcomes = {"ok": 0, "retried_singly": 0, "failed": 0}
    failed_ids: list[str] = []
    dropped = 0
    for res in run_fanout(
        list(enumerate(batches)),
        lambda item: relstep_request(item[0], item[1], False),
        k=max(1, int(k)),
        on_tick=heartbeat,
        thread_name_prefix="km-relstep",
    ):
        for key, val in res:
            if key == "req":
                outcomes[val] += 1
            elif key == "failed":
                failed_ids.append(val)
            elif xp1 is not None:
                assert unit_ctx is not None
                uc = unit_ctx.get(key)
                ents_x, rels_x, n_drop = xp1.stage_relstep_chunk(
                    val, uc.text, len(uc.units), xp1_counters
                )
                dropped += n_drop
                graph[key] = {"entities": ents_x, "relations": rels_x}
            else:
                ents = [_staged_entity(e) for e in val.get("entities") or []]
                rels = [_staged_relation(r) for r in val.get("relations") or []]
                dropped += sum(1 for x in ents if x is None) + sum(1 for x in rels if x is None)
                graph[key] = {
                    "entities": [x for x in ents if x is not None],
                    "relations": [x for x in rels if x is not None],
                }
    record = {
        "requests": dict(outcomes),
        "n_batches": len(batches),
        "failed_chunks": sorted(failed_ids),
        "malformed_records_dropped": dropped,
    }
    if overflow_retries[0]:
        record["overflow_retries"] = overflow_retries[0]
    if xp1 is not None:
        record["xp1"] = xp1.counter_block(xp1_counters)
    return graph, record


def _ent_key(e: Mapping[str, Any]) -> tuple[Any, ...]:
    """Production's entity de-dup key (surface, entity_class, type_guess); a prompt-variant record (it carries
    ``kind``; session 146 B1, DESIGN-XPROMPT 5.4 row 7) adds (kind, coarse_type), so two passes that disagree on
    kind or type keep two records instead of overwriting each other. A v2 record's key is today's."""
    key: tuple[Any, ...] = (e.get("surface"), e.get("entity_class"), e.get("type_guess"))
    if "kind" in e:
        key += (e.get("kind"), e.get("coarse_type"))
    return key


#: the public name of the entity key (``extract._merge_aux`` unions the passes on it)
entity_key = _ent_key

#: The staged keys only a prompt-variant record carries (types.StagedEntity / StagedRelation, defaulted and LAST).
VARIANT_ENTITY_FIELDS = ("kind", "coarse_type", "passes")
VARIANT_RELATION_FIELDS = ("unit", "quote_located")


def staged_entity_dict(se: StagedEntity) -> dict:
    """``asdict(se)`` for the chunk_extractions payload — WITHOUT the variant keys when ``se.kind`` is None, so a
    v2 / v1 entity record is today's four keys byte for byte (the ``extract._staged_dict`` / support precedent)."""
    d = asdict(se)
    if se.kind is None:
        for k in VARIANT_ENTITY_FIELDS:
            d.pop(k, None)
    return d


def staged_relation_dict(sr: StagedRelation) -> dict:
    """``asdict(sr)`` — WITHOUT the variant keys when ``sr.quote_located`` is None (a v2 / v1 record: today's five
    keys byte for byte)."""
    d = asdict(sr)
    if sr.quote_located is None:
        for k in VARIANT_RELATION_FIELDS:
            d.pop(k, None)
    return d


def variant_entity_fields(e: Mapping[str, Any]) -> dict[str, Any]:
    """The variant keys of a VALIDATED envelope entity as StagedEntity kwargs (``{}`` for a v2 record)."""
    if "kind" not in e:
        return {}
    return {"kind": e["kind"], "coarse_type": e.get("coarse_type")}


def variant_relation_fields(r: Mapping[str, Any]) -> dict[str, Any]:
    """The variant keys of a VALIDATED envelope relation as StagedRelation kwargs (``{}`` for a v2 record)."""
    if "quote_located" not in r:
        return {}
    return {"unit": r.get("unit"), "quote_located": r["quote_located"]}


def _rel_key(r: Mapping[str, Any]) -> tuple[Any, ...]:
    return (r.get("subj_surface"), r.get("predicate"), r.get("obj_surface"), r.get("quote"))


def union_relation_step(
    payload: dict, add: Mapping[str, Sequence[Mapping[str, Any]]]
) -> tuple[int, int]:
    """Union ``add``'s entities / relations into ONE chunk payload on production's de-dup keys, FIRST SEEN WINS (the
    passes' record is kept on a key; the pilot's ``r5.union_graph``). Mutates ``payload`` (fresh lists); returns
    (entities added, relations added)."""
    ents = list(payload.get("entities") or [])
    rels = list(payload.get("relations") or [])
    seen_e = {_ent_key(e) for e in ents}
    seen_r = {_rel_key(r) for r in rels}
    n_e = n_r = 0
    for e in add.get("entities") or []:
        key = _ent_key(e)
        if key not in seen_e:
            ents.append(dict(e))
            seen_e.add(key)
            n_e += 1
    for r in add.get("relations") or []:
        key = _rel_key(r)
        if key not in seen_r:
            rels.append(dict(r))
            seen_r.add(key)
            n_r += 1
    payload["entities"] = ents
    payload["relations"] = rels
    return n_e, n_r
