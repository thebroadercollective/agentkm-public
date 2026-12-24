"""Prompt variant ``xp1`` of the unit-indexed extraction mode (DESIGN-XPROMPT r1.1, sections 5.2-5.4; session 146
build step B1) and its candidates. PRODUCTION since ADOPT-XP2A (owner R-146-47, DESIGN-ADOPT-XP2A): the candidate
``xp2a`` is a value of the production lever; xp1 is the family base (its files are the module's default paths) and
xp1 / xp2b / xp2c stay eval-only. R-147-54 (owner; controller D-1853; lane s147-noref): ``xp2d`` = xp2a's claims prompt
WITHOUT the reference-plane rule and the KNOWN_CONCEPTS context line (``prompts/extractor/unit-xp2d.md``; every other
byte xp2a's), with xp2a's relation-step prompt FILE (``relation-step-xp2a.md``: it carries no such rule), is a value of
the production lever too; ``unit_extract.NO_REFERENCE_PLANE`` names it. (The name ``xp2b`` the controller proposed is
taken: xc3's candidate B, its file shas pinned in ``eval/tools/xprompt/arms/xc3-arms-index.json``.)

SELECTION. One resolution point, ``km.claims.unit_extract.effective_variant``: the km.toml lever
``[extraction.unit_indexed].prompt_variant`` (allowed values ``unit_extract.PROMPT_STAMPS``: "r5a" = the base prompts,
"xp2a"), or an eval caller's explicit keyword ``prompt_variant=`` on ``extract.prepare_extract`` /
``extract.extract_chunks`` ("r5a" or a name of :data:`VARIANTS`); no environment variable and no code default
selects it. Under the base prompts every request, payload and counter is today's (pinned by
``tests/unit/claims/test_unit_extract_parity.py`` and ``tests/unit/claims/test_unit_extract_xp1.py``).

CANDIDATE VARIANTS (owner R-146-46; controller D-1516 / D-1517; DESIGN-XC3 1.4 B-VAR; lane s146-xc3arms): the
variant TABLE :data:`VARIANTS` maps a name to its (unit prompt file, relation-step prompt file, pins file) under
``prompts/extractor/``: xp1 and the candidates xp2a, xp2b, xp2c. A candidate is the SAME variant code with other
prompt TEXT: everything else is xp1's, byte for byte (the guided schemas and their names, the translation, the drops,
the ``xp1.*`` counters). Its pins file is written by ``eval/tools/xprompt/xp1_pins.py write --variant <name>``, never
by hand; :func:`check_variant` accepts a table name only once its two prompt files and its pins file exist.

WHAT THE VARIANT CHANGES (DESIGN 5.1-5.3):

* the two system prompts are ``prompts/extractor/unit-xp1.md`` and ``prompts/extractor/relation-step-xp1.md``,
  rendered by the production renderer and checked against ``prompts/extractor/xp1-pins.json`` (DATA, not code: a
  later byte change is the pins command's job, ``eval/tools/xprompt/xp1_pins.py``, never a code edit);
* the MODEL-FACING guided schemas are this module's builders (:func:`unit_schema`, :func:`relstep_schema`): an
  entity carries ``id`` (``e<number>``), ``kind`` (named | generic) and ``type`` (the ten closed types or null); a
  claim names its subject by id (``subject`` where v2 has ``entity_surface``); a relation names its ends by id
  (``subj`` / ``obj``) and carries ``unit``. They are DEEP COPIES built in code: the shared
  ``schemas/extractor-output.schema.json`` is NOT changed (DESIGN 5.3 put the keys in that file; review r1 m6 showed
  that the v2 unit and relation-step builders copy its ``$defs`` into today's requests, and the v1 rollback path sends
  the file whole, so the keys live here instead and reach only the variant's requests);
* the answer is TRANSLATED into production's envelope before production validates it (:func:`translate_answer`,
  :func:`translate_graph`): ids -> surfaces, the drops and counters of DESIGN 5.2, ``type`` -> ``coarse_type``; the
  envelope is validated by :func:`validate_output` (a deep copy of production's schema, built in code, with four keys
  REQUIRED that no schema file holds: ``kind``, ``coarse_type``, ``unit``, ``quote_located``), so validation,
  grounding, the support validator and judge, the claim_id recipe (it hashes ``entity_surface``) and staging stay
  production's.

DISPOSITIONS (EVAL.33; DESIGN 5.2, plus two the design did not fix, marked NEW):

* a claim whose subject id is not an id of its own chunk's entities: DROPPED, ``claims_subject_dangling``;
* a relation with an end id not in its chunk: DROPPED, ``relations_end_dangling``; the same id at both ends: DROPPED,
  ``relations_self_loop`` (by id: one thing listed under two ids passes, relate's reject catches it by entity);
* a relation whose ``unit`` is not a unit of its chunk: KEPT with ``unit = None``, ``relations_unit_out_of_range``;
* a relation quote not found by today's rule (exact, exactly once, in its own chunk): KEPT, ``quote_located = False``,
  ``relations_quote_unlocated`` (counted on the model's spelling, BEFORE the recovery that relate stores: not the number of
  relations left without a source text, D-IMPL-431);
* a generic entry with a type: type set to None, ``generic_with_type``; a named entry with no type (R-146-21: "no
  type when none fits, counted"): kept, ``named_type_null``;
* NEW: an id listed more than once in one chunk: every entry is still staged, ``entities_duplicate_id``; an id whose
  entries carry DIFFERENT surfaces resolves to the FIRST entry, ``refs_to_conflicting_id`` per reference (first wins:
  a guess the counter makes visible; the design has no disposition for it).

Every counter is a per-pass key ``xp1.<name>``, seeded only in the variant, pooled over the valid passes into
``prep.doc_counters`` (``extract._aggregate_doc_counters``) and, for the relation step, into its record's ``xp1``
block. A count is an EVENT count summed over the generations whose translation ran (three passes, a repair re-send
and a bisected half each count again), never a count of distinct facts.

Pure string / JSON assembly; no DB access, no model call.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import jsonschema

from km.claims import unit_extract as U
from km.claims.prompt import (
    ExtractorOutputError,
    load_extractor_output_schema,
    render_extractor_prompt,
)
from km.claims.types import StagedEntity, StagedRelation
from km.common.config import REPO_ROOT
from km.synth.relation_span import locate_relation_span

#: The variant's name (xp1): the default of every helper below.
VARIANT = "xp1"
#: THE VARIANT TABLE (DESIGN-XC3 1.4): name -> (unit prompt file, relation-step prompt file, pins file), file names
#: under ``prompts/extractor/``. The candidates (owner R-146-46) share everything else with xp1.
VARIANTS: dict[str, tuple[str, str, str]] = {
    "xp1": ("unit-xp1.md", "relation-step-xp1.md", "xp1-pins.json"),
    "xp2a": ("unit-xp2a.md", "relation-step-xp2a.md", "xp2a-pins.json"),
    "xp2b": ("unit-xp2b.md", "relation-step-xp2b.md", "xp2b-pins.json"),
    "xp2c": ("unit-xp2c.md", "relation-step-xp2c.md", "xp2c-pins.json"),
    # R-147-54 (D-1853): xp2a minus the reference-plane rule; xp2a's relation-step FILE, shared (not a copy)
    "xp2d": ("unit-xp2d.md", "relation-step-xp2a.md", "xp2d-pins.json"),
}
_PROMPT_DIR = REPO_ROOT / "prompts" / "extractor"
UNIT_PROMPT_PATH = _PROMPT_DIR / "unit-xp1.md"
RELATION_STEP_PROMPT_PATH = _PROMPT_DIR / "relation-step-xp1.md"
#: The pins file (data): per prompt its file sha256, its rendered sha256 under the tree's km.toml, its source draft;
#: and the variant's guided-schema sha256 for a fixed reference shape. Written by ``eval/tools/xprompt/xp1_pins.py``.
PINS_PATH = _PROMPT_DIR / "xp1-pins.json"
#: Guided-JSON schema names (request bytes; distinct from v2's so a ledger row names the variant).
UNIT_SCHEMA_NAME = "km_xp1_unit_extract"
RELSTEP_SCHEMA_NAME = "km_xp1_relstep"
#: The closed type list under test (owner R-146-21: the ten types as drafted). The prompt's OUTPUT line names the same
#: ten (a test reads both).
TYPES: tuple[str, ...] = (
    "person",
    "organization",
    "place",
    "product",
    "system",
    "standard",
    "document",
    "project",
    "event",
    "concept",
)
KINDS: tuple[str, ...] = ("named", "generic")
#: A local entity id: ``e`` and a number; local to one chunk of one answer, never stored.
ID_PATTERN = "^e[0-9]+$"
COUNTER_PREFIX = "xp1."
COUNTER_NAMES: tuple[str, ...] = (
    "claims_kept",
    "claims_subject_dangling",
    "relations_kept",
    "relations_end_dangling",
    "relations_self_loop",
    "relations_unit_out_of_range",
    "relations_quote_unlocated",
    "entities_named",
    "entities_generic",
    "generic_with_type",
    "named_type_null",
    "entities_duplicate_id",
    "refs_to_conflicting_id",
)
COUNTERS: tuple[str, ...] = tuple(COUNTER_PREFIX + n for n in COUNTER_NAMES)
#: The fixed reference shape the pins file hashes the guided schemas on (two chunks, three and two units).
REFERENCE_CHUNK_UNITS: tuple[tuple[str, tuple[int, ...]], ...] = (("0", (0, 1, 2)), ("1", (0, 1)))


def _entry(variant: str) -> tuple[str, str, str]:
    if variant not in VARIANTS:
        raise ValueError(
            f"unknown extraction prompt variant {variant!r} (known: {sorted(VARIANTS)})"
        )
    return VARIANTS[variant]


def prompt_path(which: str, variant: str = VARIANT) -> Path:
    """The prompt FILE of ``variant`` for ``which`` (unit | relation_step), by the table (xp1: the module's paths)."""
    if which not in ("unit", "relation_step"):
        raise ValueError(f"unknown prompt {which!r} (unit | relation_step)")
    if variant == VARIANT:
        return UNIT_PROMPT_PATH if which == "unit" else RELATION_STEP_PROMPT_PATH
    unit, rel, _pins = _entry(variant)
    return _PROMPT_DIR / (unit if which == "unit" else rel)


def pins_path(variant: str = VARIANT) -> Path:
    """The pins file of ``variant``, by the table (xp1: :data:`PINS_PATH`)."""
    return PINS_PATH if variant == VARIANT else _PROMPT_DIR / _entry(variant)[2]


def known_variants() -> tuple[str, ...]:
    """The table's names (sorted)."""
    return tuple(sorted(VARIANTS))


def check_variant(name: str | None) -> str | None:
    """``name`` when it is a variant of the table whose files exist (or None); anything else refuses before any model
    call. A variant's two prompt files and its pins file must exist (the pins command wrote them); since ADOPT-XP2A
    (DESIGN-ADOPT-XP2A D5) that holds for the family base xp1 too."""
    if name is None:
        return None
    if not isinstance(name, str) or name not in VARIANTS:
        raise ValueError(
            f"unknown extraction prompt variant {name!r} (known: {list(known_variants())})"
        )
    missing = [
        p.name
        for p in (prompt_path("unit", name), prompt_path("relation_step", name), pins_path(name))
        if not p.is_file()
    ]
    if missing:
        raise ValueError(
            f"extraction prompt variant {name!r}: {missing} missing (install its prompt files and run "
            "eval/tools/xprompt/xp1_pins.py write --variant)"
        )
    return name


# ---------------------------------------------------------------------------------------------------- prompts + pins
def load_pins(path: Path | None = None, variant: str = VARIANT) -> dict[str, Any]:
    return json.loads((path or pins_path(variant)).read_text(encoding="utf-8"))


def render_unchecked(cfg: Any, which: str, variant: str = VARIANT) -> str:
    """The rendered system prompt ``which`` (unit | relation_step) of ``variant`` by the PRODUCTION renderer (the
    chunk-tag anchor substitution and ``.strip()``), with no pin check (the pins command's own read)."""
    return render_extractor_prompt(cfg, path=prompt_path(which, variant))


def _render_checked(cfg: Any, which: str, variant: str = VARIANT) -> str:
    text = render_unchecked(cfg, which, variant)
    pins = load_pins(variant=variant)
    if pins.get("variant") != variant:
        raise ValueError(
            f"{pins_path(variant).name} pins variant {pins.get('variant')!r}, not {variant!r}"
        )
    pin = pins["prompts"][which]["rendered_sha256"]
    got = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if got != pin:
        raise ValueError(
            f"{variant} {which} prompt renders {got[:12]} under this config, not the pinned {pin[:12]} "
            f"({pins_path(variant).name}; re-run eval/tools/xprompt/xp1_pins.py after a byte change)"
        )
    return text


def render_unit_prompt(cfg: Any, variant: str = VARIANT) -> str:
    return _render_checked(cfg, "unit", variant)


def render_relation_step_prompt(cfg: Any, variant: str = VARIANT) -> str:
    return _render_checked(cfg, "relation_step", variant)


def relation_step_prompt_sha256(variant: str = VARIANT) -> str:
    return str(load_pins(variant=variant)["prompts"]["relation_step"]["rendered_sha256"])


# ---------------------------------------------------------------------------------------------------- schemas
def _id_def() -> dict[str, Any]:
    return {"type": "string", "pattern": ID_PATTERN}


def _type_def() -> dict[str, Any]:
    return {"enum": [*TYPES, None]}


def entity_def() -> dict[str, Any]:
    """The MODEL-FACING entity: ``{id, surface, kind, type, entity_class, type_guess, identifiers}`` in the prompt's
    OUTPUT order; surface / entity_class / type_guess / identifiers are production's own definitions (deep copies),
    identifiers optional as in production."""
    prod = copy.deepcopy(load_extractor_output_schema()["$defs"]["entity"])
    p = prod["properties"]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["id", "surface", "kind", "type", "entity_class", "type_guess"],
        "properties": {
            "id": _id_def(),
            "surface": p["surface"],
            "kind": {"type": "string", "enum": list(KINDS)},
            "type": _type_def(),
            "entity_class": p["entity_class"],
            "type_guess": p["type_guess"],
            "identifiers": p["identifiers"],
        },
    }


def relation_def() -> dict[str, Any]:
    """The MODEL-FACING relation: ``{subj, predicate, obj, unit, quote}`` (ends by id; predicate and quote are
    production's definitions)."""
    p = copy.deepcopy(load_extractor_output_schema()["$defs"]["relation"])["properties"]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["subj", "predicate", "obj", "unit", "quote"],
        "properties": {
            "subj": _id_def(),
            "predicate": p["predicate"],
            "obj": _id_def(),
            "unit": {"type": "integer", "minimum": 0},
            "quote": p["quote"],
        },
    }


def claim_def(claim: Mapping[str, Any]) -> dict[str, Any]:
    """``claim`` (the unit schema's claim: production's, minus span, with the per-document hint enum) with
    ``entity_surface`` replaced IN PLACE (same position) by ``subject``, an entity id."""
    out = copy.deepcopy(dict(claim))
    out["properties"] = {
        ("subject" if k == "entity_surface" else k): (_id_def() if k == "entity_surface" else v)
        for k, v in claim["properties"].items()
    }
    out["required"] = [("subject" if r == "entity_surface" else r) for r in claim["required"]]
    return out


def unit_schema(
    chunk_units: Sequence[tuple[str, Sequence[int]]], production_schema: Mapping[str, Any]
) -> dict[str, Any]:
    """The variant's unit-indexed guided schema: v2's builder (:func:`km.claims.unit_extract.unit_schema`, which
    returns fresh copies) with its claim / entity / relation ``$defs`` swapped for the variant's. Same structure,
    same ``$defs`` order; v2's builder and the cached production schema are never mutated."""
    schema = U.unit_schema(chunk_units, production_schema)
    defs = schema["$defs"]
    defs["claim"] = claim_def(defs["claim"])
    defs["entity"] = entity_def()
    defs["relation"] = relation_def()
    return schema


def relstep_schema(chunk_ids: Sequence[str]) -> dict[str, Any]:
    """The variant's relation-step guided schema: v2's builder with the entity / relation ``$defs`` swapped."""
    schema = U.relstep_schema(chunk_ids)
    schema["$defs"]["entity"] = entity_def()
    schema["$defs"]["relation"] = relation_def()
    return schema


def schema_sha256() -> dict[str, str]:
    """sha256 of the two guided schemas on :data:`REFERENCE_CHUNK_UNITS` (unit: on the BASE production schema, no hint
    enum), serialised as the request body serialises them (no key sorting). The pins file records these."""

    def sha(o: Any) -> str:
        return hashlib.sha256(json.dumps(o, ensure_ascii=False).encode("utf-8")).hexdigest()

    return {
        "unit": sha(unit_schema(REFERENCE_CHUNK_UNITS, load_extractor_output_schema())),
        "relation_step": sha(relstep_schema([c for c, _ in REFERENCE_CHUNK_UNITS])),
    }


@functools.lru_cache(maxsize=2)
def output_schema(scope_constrained: bool = False) -> dict[str, Any]:
    """Production's envelope schema (a deep copy of the base or the scope-constrained variant) with the variant's
    staged keys REQUIRED on entities (kind, coarse_type) and relations (unit, quote_located). Validates ONLY what
    :func:`translate_answer` / :func:`translate_graph` emit; never sent to a model; the cached base is never mutated."""
    s = copy.deepcopy(load_extractor_output_schema(scope_constrained=scope_constrained))
    ent = s["$defs"]["entity"]
    ent["properties"]["kind"] = {"type": "string", "enum": list(KINDS)}
    ent["properties"]["coarse_type"] = _type_def()
    ent["required"] = [*ent["required"], "kind", "coarse_type"]
    rel = s["$defs"]["relation"]
    rel["properties"]["unit"] = {"type": ["integer", "null"], "minimum": 0}
    rel["properties"]["quote_located"] = {"type": "boolean"}
    rel["required"] = [*rel["required"], "unit", "quote_located"]
    return s


@functools.lru_cache(maxsize=2)
def _envelope_validator(scope_constrained: bool) -> Any:
    return jsonschema.Draft202012Validator(output_schema(scope_constrained))


@functools.lru_cache(maxsize=2)
def record_validator(kind: str) -> Any:
    """A validator for ONE staged-shape record (entity | relation) of :func:`output_schema` (the relation step)."""
    return jsonschema.Draft202012Validator(
        {"$ref": f"#/$defs/{kind}", "$defs": output_schema(False)["$defs"]}
    )


def validate_output(raw: str, *, scope_constrained: bool = False) -> dict:
    """:func:`km.claims.prompt.validate_extractor_output`'s contract (parse, collect every error, raise
    ``ExtractorOutputError``) against :func:`output_schema`."""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ExtractorOutputError(
            f"extractor output is not valid JSON: {exc}", errors=[f"$: not valid JSON ({exc})"]
        ) from exc
    errors = sorted(
        _envelope_validator(scope_constrained).iter_errors(parsed),
        key=lambda e: list(e.absolute_path),
    )
    if errors:
        messages = [
            "$"
            + "".join(f"[{p!r}]" if isinstance(p, str) else f"[{p}]" for p in e.absolute_path)
            + f": {e.message}"
            for e in errors
        ]
        raise ExtractorOutputError(
            f"extractor output failed schema ({len(messages)} error(s))", errors=messages
        )
    return parsed


# ---------------------------------------------------------------------------------------------------- translation
def _bump(counters: dict | None, name: str, n: int = 1) -> None:
    U._bump(counters, COUNTER_PREFIX + name, n)


def _resolver(entities: Sequence[Any], counters: dict | None) -> tuple[dict[str, str], set[str]]:
    """id -> surface (FIRST entry wins) and the ids whose entries carry different surfaces."""
    first: dict[str, str] = {}
    conflicting: set[str] = set()
    seen: set[str] = set()
    for e in entities:
        if not isinstance(e, Mapping):
            continue
        eid, surface = e.get("id"), e.get("surface")
        if not isinstance(eid, str):
            continue
        if eid in seen:
            _bump(counters, "entities_duplicate_id")
        seen.add(eid)
        if not isinstance(surface, str):
            continue
        if eid not in first:
            first[eid] = surface
        elif first[eid] != surface:
            conflicting.add(eid)
    return first, conflicting


def _resolve(
    eid: Any, table: Mapping[str, str], conflicting: set[str], counters: dict | None
) -> str | None:
    if not isinstance(eid, str) or eid not in table:
        return None
    if eid in conflicting:
        _bump(counters, "refs_to_conflicting_id")
    return table[eid]


def _entity(e: Any, counters: dict | None) -> Any:
    """One model entity as production's envelope entity plus ``kind`` / ``coarse_type`` (``id`` dropped). A key the
    model left out stays out (the envelope validator then refuses the answer, as production does for a missing
    field); a non-object passes through unchanged for the same reason."""
    if not isinstance(e, Mapping):
        return e
    out: dict[str, Any] = {k: e[k] for k in ("surface", "entity_class", "type_guess") if k in e}
    if "identifiers" in e:
        out["identifiers"] = e["identifiers"]
    if "kind" in e:
        out["kind"] = e["kind"]
    if "type" in e:
        coarse = e["type"]
        if e.get("kind") == "generic" and coarse is not None:
            _bump(counters, "generic_with_type")
            coarse = None
        if e.get("kind") == "named" and coarse is None:
            _bump(counters, "named_type_null")
        out["coarse_type"] = coarse
    if e.get("kind") == "named":
        _bump(counters, "entities_named")
    elif e.get("kind") == "generic":
        _bump(counters, "entities_generic")
    return out


def translate_graph(
    entities: Any,
    relations: Any,
    text: str,
    n_units: int,
    counters: dict | None,
) -> tuple[list[Any], list[Any], dict[str, str], set[str]]:
    """One chunk's model entities and relations as production's envelope records (DESIGN 5.2): returns (entities,
    relations, the id -> surface table, the conflicting ids). ``text`` is the chunk's ORIGINAL text (no markers),
    chunk-local; ``n_units`` its unit count."""
    ents_in = list(entities) if isinstance(entities, list) else []
    rels_in = list(relations) if isinstance(relations, list) else []
    table, conflicting = _resolver(ents_in, counters)
    ents_out = [_entity(e, counters) for e in ents_in]
    rels_out: list[Any] = []
    for r in rels_in:
        if not isinstance(r, Mapping):
            rels_out.append(r)
            continue
        subj = _resolve(r.get("subj"), table, conflicting, counters)
        obj = _resolve(r.get("obj"), table, conflicting, counters)
        if subj is None or obj is None:
            _bump(counters, "relations_end_dangling")
            continue
        if r.get("subj") == r.get("obj"):
            _bump(counters, "relations_self_loop")
            continue
        out: dict[str, Any] = {"subj_surface": subj}
        if "predicate" in r:
            out["predicate"] = r["predicate"]
        out["obj_surface"] = obj
        if "quote" in r:
            out["quote"] = r["quote"]
        if "unit" in r:
            unit = r["unit"]
            if not (isinstance(unit, int) and not isinstance(unit, bool) and 0 <= unit < n_units):
                _bump(counters, "relations_unit_out_of_range")
                unit = None
            out["unit"] = unit
        quote = r.get("quote")
        located = isinstance(quote, str) and (
            locate_relation_span(
                chunk_text=text, chunk_char_start=0, chunk_char_end=len(text), quote=quote
            )
            is not None
        )
        if not located:
            _bump(counters, "relations_quote_unlocated")
        out["quote_located"] = located
        _bump(counters, "relations_kept")
        rels_out.append(out)
    return ents_out, rels_out, table, conflicting


def translate_answer(
    raw: str | None, ids: Sequence[str], ctx: U.UnitContext, counters: dict | None = None
) -> str | None:
    """The variant's :func:`km.claims.unit_extract.translate_answer`: the same envelope, the same unit-key counters and
    spans, plus :func:`translate_graph` and the subject-id resolution of every claim (DESIGN 5.2)."""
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
            U._bump(counters, "unit_chunks_missing", 1)
            continue
        n_units = len(uc.units)
        want = {f"u{k}" for k in range(n_units)}
        keys = {str(k) for k in entries}
        U._bump(counters, "unit_units_missing", len(want - keys))
        U._bump(counters, "unit_units_extra", len(keys - want - {"entities", "relations"}))
        ents, rels, table, conflicting = translate_graph(
            entries.get("entities"), entries.get("relations"), uc.text, n_units, counters
        )
        out_claims: list[Any] = []
        for key, entry in entries.items():
            k = U._parse_mark(str(key))
            if k is None or k >= n_units:
                continue
            s, e = uc.units[k]
            for c in (entry or {}).get("claims") or [] if isinstance(entry, Mapping) else []:
                if not isinstance(c, Mapping):
                    out_claims.append(c)
                    continue
                surface = _resolve(c.get("subject"), table, conflicting, counters)
                if surface is None:
                    _bump(counters, "claims_subject_dangling")
                    continue
                c2: dict[str, Any] = {"entity_surface": surface}
                c2.update((ck, cv) for ck, cv in c.items() if ck != "subject")
                c2["span"] = {"quote": uc.text[s:e], "char_start": s, "char_end": e}
                _bump(counters, "claims_kept")
                out_claims.append(c2)
        env["chunks"][cid] = {"entities": ents, "relations": rels, "claims": out_claims}
    return json.dumps(env, ensure_ascii=False)


def stage_relstep_chunk(
    val: Mapping[str, Any], text: str, n_units: int, counters: dict | None
) -> tuple[list[dict], list[dict], int]:
    """One chunk of a relation-step answer, translated (:func:`translate_graph`) and staged record by record with the
    variant's record validators (a malformed record is DROPPED, never coerced: v2's rule). Returns (staged entities,
    staged relations, records dropped)."""
    ents, rels, _t, _c = translate_graph(
        val.get("entities"), val.get("relations"), text, n_units, counters
    )
    se = [_staged_entity(e) for e in ents]
    sr = [_staged_relation(r) for r in rels]
    dropped = sum(1 for x in se if x is None) + sum(1 for x in sr if x is None)
    return [x for x in se if x is not None], [x for x in sr if x is not None], dropped


def _staged_entity(e: Any) -> dict | None:
    if not isinstance(e, Mapping) or not record_validator("entity").is_valid(dict(e)):
        return None
    try:
        return U.staged_entity_dict(
            StagedEntity(
                surface=str(e["surface"]),
                entity_class=str(e["entity_class"]),
                type_guess=str(e["type_guess"]),
                identifiers=dict(e.get("identifiers") or {}),
                kind=str(e["kind"]),
                coarse_type=None if e["coarse_type"] is None else str(e["coarse_type"]),
            )
        )
    except (KeyError, TypeError, ValueError):
        return None


def _staged_relation(r: Any) -> dict | None:
    if not isinstance(r, Mapping) or not record_validator("relation").is_valid(dict(r)):
        return None
    try:
        return U.staged_relation_dict(
            StagedRelation(
                subj_surface=str(r["subj_surface"]),
                predicate=str(r["predicate"]),
                obj_surface=str(r["obj_surface"]),
                quote=str(r["quote"]),
                extraction_conf=float(r.get("extraction_conf", 1.0)),
                unit=None if r["unit"] is None else int(r["unit"]),
                quote_located=bool(r["quote_located"]),
            )
        )
    except (KeyError, TypeError, ValueError):
        return None


def counter_block(counters: Mapping[str, Any]) -> dict[str, int]:
    """The ``xp1.*`` keys of ``counters`` (sorted), as the relation step's record carries them."""
    return {k: int(counters.get(k, 0)) for k in COUNTERS}
