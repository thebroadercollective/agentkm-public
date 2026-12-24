"""Extractor prompt v1: loader, batch renderer, and output-schema validation (Task 1).

The claim extractor is driven by the versioned system prompt in
``prompts/extractor/v1.md`` (Rev-2 base + the M16 amendments: bilingual English/SI
normalization, selective reference-plane mode with ``KNOWN_CONCEPTS``, the OI-5
bare-surface rule). ``render_extractor_call`` packs N chunk blocks plus the injected
``KNOWN_ATTRIBUTES`` (and, in reference-plane mode, ``KNOWN_CONCEPTS``) into one chat
call; ``validate_extractor_output`` parses + jsonschema-validates the pinned envelope
``{"chunks": {"<i>": {entities, relations, claims}}}`` and raises
``ExtractorOutputError`` carrying error paths that Task 6 feeds into the repair retry.

Everything model-facing here is deterministic string assembly — no LLM calls (the stage
handler owns those via ``km.common.llm``).
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import re
from functools import lru_cache
from pathlib import Path

# `jsonschema.protocols` / `jsonschema.validators` are SUBMODULES: plain `import jsonschema`
# only exposes them by accident (the package imports validators internally), which is not a
# documented contract and is invisible to static analysis — import them explicitly.
import jsonschema
import jsonschema.protocols
import jsonschema.validators

from km.claims.scope_vote import SCOPE_KEYS
from km.common.config import REPO_ROOT
from km.common.lang import first_class as cfg_first_class

#: File-version stamp; the full ``extractor_version`` (with quant) comes from km.toml.
#: v1 → v1.3 flipped 2026-08-16 (session 30, owner decision on the a4-r1 verdict —
#: eval/reports/session-30/v13-score/verdict-final.md): v1.md revised IN PLACE to the
#: v1.3 content (v1 + the two quoting HARD RULE blocks ONLY), per the design §1.3 flip
#: contract. The loader still reads v1.md — the FILE is the deployed prompt; v1.3.md
#: remains as the arm/history copy (byte-identical since the flip).
#: extractor-v1.3 → extractor-v1.3-zh at the W8-5 G.6c zh FLIP (`[languages].first_class += zh`,
#: OI-429 act (i), D-IMPL-308 decision 7): the template FILE is UNCHANGED (still the v1.3 content,
#: D-IMPL-309 "v1.3 stays the §G prompt"); only the RENDERED chunk-tag `language` list moves
#: (`ru|en` → `zh|ru|en`), so the version moves with the rendered bytes it names. Deliberately
#: NOT the next minor number: that one names the undeployed ARM COPY (a different text), and the
#: inertness guards forbid its version/file strings in src/km. The ':'-delimited LIKE in the
#: staleness filter keeps `extractor-v1.3` and `extractor-v1.3-zh` disjoint in both directions
#: (pinned by test).
#: extractor-v1.3-zh → extractor-v1.3-zh-hintenum at the Wave 9 opening act row 7 (R-108-18:
#: "adopt the attribute_hint enum at the Wave 9 re-ingest, with the EXTRACTOR_VERSION + prompt-sha
#: bump at the same moment"). The change is SCHEMA-only — `[extraction].attribute_hint_enum` binds
#: claim.attribute_hint in the per-document response_format — so the template FILE and the RENDERED
#: system prompt are unchanged and EXTRACTOR_PROMPT_SHA256 keeps the zh-flip pin (the render does not
#: read the lever). Named like the zh flip: a suffix naming the change on the same file lineage, NOT
#: the next minor number (that name is the undeployed arm copy, see above); no `_`, `%` or `:` (the LIKE staleness
#: filter below). The stamp claims carry comes from km.toml `[extraction].extractor_version`, which
#: must move WITH this constant (T18 D3; pinned by test_extractor_prompt_version_pin.py).
#: extractor-v1.3-zh-hintenum → extractor-v1.3-zh-hintenum-fa at the Farsi first-class change (FA-21 / FA-FC-B,
#: session 142 lane fa-pkg patches 0001-0003, composed by lane H-VERSION into ONE version and checksum commit): the
#: template FILE v1.md moves IN PLACE to the bytes of prompts/extractor/v1.3-fa.md (the session-30 pattern,
#: D-IMPL-166: v1.md stays the deployed file, v1.3-fa.md is its byte-identical arm/history copy, v1.3.md keeps the
#: pre-Farsi text), which adds ONE HARD RULES bullet (Persian copied exactly as printed) and TWO Persian worked
#: examples; and `[languages].first_class += fa` moves the rendered chunk-tag list (`zh|ru|en` → `zh|ru|fa|en`).
#: Lane H-VERSION (session 142, handoff B6) composes into the SAME bump: the OI-303 D2 (a) bare-negation sentence
#: (owner R-142-120, "ride the change"; v1.md = v1.3-fa.md + prompts/extractor/D2-BARE-NEGATION.diff, pinned by
#: test_prompt_v11_inert.py), the extract call's explicit thinking-off flag (OI-798, controller D-83; it changes the
#: request, not the rendered prompt), and the Jalali date key (FA-27 wiring, fa-pkg INDEX P6; identity/compare code,
#: not the prompt). OI-793's outcome is NOT in it (its reading is at ING-2).
#: R-142-200 then dropped the three Farsi prompt hunks (the copy-Persian-exactly rule, the fa chunk-tag entry, the
#: two Persian worked examples); applied by the session-142 CAND rebuild lane (controller D-393, rollback path f1):
#: v1.md is now v1.3.md + the D2 bullet (prompts/extractor/D2-BARE-NEGATION.diff applies to v1.3.md, offset -7) and
#: the chunk-tag list holds fa out (:data:`PROMPT_ENUMERATION_HELD_OUT`), so nothing Farsi is left in this prompt.
#: v1.3-fa.md stays the archived Farsi arm copy, read by no live path. The -fa1 NAME is kept (R-142-161, D-393).
#: Since R-142-217/218 (extraction Version 2) this prompt is the ROLLBACK path only
#: (``[extraction.unit_indexed].enabled = false``); the live claims prompt is unit_extract.UNIT_PROMPT_PATH.
#: THE NAME is the owner's: R-142-161 named it extractor-v1.3-zh-hintenum-fa1 (FA-FC-B B5; the R-108-3 precedent). This constant is
#: the ONE importable source (extract._EXT_DEFAULTS and the golden fixture derive from it); km.toml
#: `[extraction].extractor_version`, the one 03b-flips grep literal in test_extractor_prompt_version_pin.py and
#: scripts/fa/f1_mixed_requests.py's GUARDED_EXTRACTOR_VERSIONS are literals by design (tests red when any of them
#: disagrees with this constant). It keeps the zh-flip style (a suffix on the same lineage; no `_`, `%` or `:`) and,
#: deliberately, not the next minor number: that name is the undeployed arm copy (D-IMPL-309, see above) and two
#: inertness guards refuse it.
EXTRACTOR_VERSION = "extractor-v1.3-zh-hintenum-fa1"

#: sha256 of the RENDERED system prompt (:func:`render_extractor_prompt` on the shipped
#: ``[languages].first_class``) that ``EXTRACTOR_VERSION`` was declared against (OI-266 m11).
#: The version is what the R-3 staleness mechanism keys on (D-IMPL-235 §2: a spot-check row is
#: current iff its ``eval_run_id`` carries the live version), but the bytes the model sees are
#: not the FILE's bytes — the chunk-tag `language` list is re-rendered from the registry — so a
#: ``first_class`` edit (or a template edit) could change the prompt with nothing forcing a
#: bump. This pin closes that: ``km health``'s ``lang.registry_lockstep`` FAILS by name when
#: the rendered sha and this pin disagree (:func:`prompt_version_lockstep`), and
#: ``tests/unit/claims/test_extractor_prompt_version_pin.py`` refuses a commit that moves one
#: without the other. BUMP THE TWO TOGETHER: a new version gets a new pin (re-derive with
#: ``rendered_prompt_sha256()``), and every ``spot_check%`` row stamped with the old version
#: retires — that is the intended effect, not a side effect.
#: Re-derived OFFLINE by `scripts/w8-5/zhflip/rendered_prompt_sha.py` on the committed km.toml
#: (first_class {en, ru, zh}); the pre-flip pin of "extractor-v1.3" was ec9523629338….
#: The H-VERSION bump (lane fa-pkg patches 0001-0003 + the OI-303 D2 sentence) pinned 3ca6a498e90f… (the
#: Farsi v1.md on first_class {en, ru, zh, fa}, fa enumerated); the zh-flip pin of "extractor-v1.3-zh-hintenum"
#: was a0450d6d2b84…. R-142-200 applied (D-393, see EXTRACTOR_VERSION): re-derived as rendered_prompt_sha256() on
#: v1.md = v1.3.md + D2 and the shipped first_class {en, ru, zh, fa} with fa held out of the list (the same bytes
#: as on {en, ru, zh}: the R-142-200 / TC-FA-4 arm-A acceptance sha 174710dc…). Taking the D2 sentence back out
#: (R-142-120) is v1.md := v1.3.md and this pin := a0450d6d2b84… (pinned by test_extractor_prompt_version_pin.py).
EXTRACTOR_PROMPT_SHA256 = "174710dc6d66dba59829b40b082052792b37a64cc7f4e98d6df6a94a9977814d"

#: Repo-relative path to the output JSON Schema (also used by tests / tooling).
EXTRACTOR_SCHEMA_PATH = "schemas/extractor-output.schema.json"

_PROMPT_PATH = REPO_ROOT / "prompts" / "extractor" / "v1.md"
_SCHEMA_PATH = REPO_ROOT / EXTRACTOR_SCHEMA_PATH

#: An embedded ``<chunk .../>`` tag in ingested content could forge/close a block
#: boundary in the model-facing user message (prompt-injection surface) — break the
#: tag name so it can never be parsed as a real boundary (mirrors the composer).
_CHUNK_TAG_RE = re.compile(r"<(/?)chunk", re.IGNORECASE)


class ExtractorOutputError(Exception):
    """Raised when extractor output is not JSON or fails the output schema.

    ``errors`` is a list of human-readable ``<path>: <message>`` strings; Task 6's
    repair retry appends them to the prompt and asks for corrected JSON only.
    """

    def __init__(self, message: str, *, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors: list[str] = errors or []


#: The chunk-tag `language` value list as the FROZEN v1.3 template spells it. The loader
#: re-renders this from the registry (see :func:`chunk_language_values`). The certified prompt
#: FILE stays frozen and its identity pins (v1.md == v1.3.md, v2 ⊇ every v1 line) all still
#: hold; since the W8-5 G.6c zh flip the substitution is NO LONGER a no-op on the shipped
#: first-class set (`ru|en` → `zh|ru|en`), which is why that flip bumped EXTRACTOR_VERSION.
CHUNK_LANGUAGE_ANCHOR = 'language="ru|en"'

#: First-class languages HELD OUT of every extraction prompt's chunk-tag `language` enumeration (the claims
#: prompt v1.md, the unit-indexed claims prompt and the relation-step prompts all render through
#: :func:`render_extractor_prompt`). Owner ruling R-142-200 dropped "the fa chunk-tag entry" from the extraction
#: prompt (with the copy-Persian-exactly rule and the two Persian worked examples) while leaving the first-class
#: config alone; controller D-393 (option C) therefore decouples the enumeration from ``[languages].first_class``
#: for exactly that code: fa is first-class in config (R-142-5 / R-142-8 / R-142-23) but the prompts enumerate
#: en/ru/zh, the render R5C measured and the V2 unit prompt pin (UNIT_PROMPT_SHA256) names. Only the ENUMERATION
#: in the system prompt moves: a fa chunk's own block still says ``language="fa"`` (:func:`_render_chunk`), and
#: nothing that reads ``first_class`` elsewhere (claim tier, strata, retrieval) reads this set. Every other
#: first-class edit still moves the render (and so the pins and ``lang.registry_lockstep``) as before. Adding a
#: code here, or removing fa, is a change to the certified extraction plane's prompt: it needs its own ruling.
PROMPT_ENUMERATION_HELD_OUT: frozenset[str] = frozenset({"fa"})


def chunk_language_values(cfg: dict | None = None) -> str:
    """The `language="…"` value list the extractor's INPUT schema line advertises.

    R-142-200 / D-393: the first-class codes MINUS :data:`PROMPT_ENUMERATION_HELD_OUT` (fa), so the
    list stays `zh|ru|en` while fa is first-class in config.

    Registry-driven (E8 §A2 step 11c): the first-class codes, joined by `|`. The ORDER is
    descending code order, and that choice is not aesthetic — it reproduces the pinned literal
    `ru|en` BYTE FOR BYTE on the pre-flip first-class set {en, ru} (on today's {en, ru, zh} it
    renders `zh|ru|en`, the G.6c flip's re-pinned bytes). The order carries no meaning to the model
    (it is a value enumeration), while an unmeasured byte change to the certified extraction
    plane's system prompt does (D-IMPL-191). The non-model mechanism that enforces the identity
    is the rendering diff in `tests/unit/claims/test_extractor_prompt_language_list.py` — a
    prompt is never its own enforcement mechanism.
    """
    enumerated = (c for c in cfg_first_class(cfg) if c not in PROMPT_ENUMERATION_HELD_OUT)
    return "|".join(sorted(enumerated, reverse=True))


def render_extractor_prompt(cfg: dict | None = None, *, path: Path | None = None) -> str:
    """Render the extractor system prompt from the template FILE and ``cfg``'s
    ``[languages].first_class`` — UNCACHED, so a caller holding its own toml (``km health``)
    sees the bytes THAT toml renders rather than the process-lifetime cache.

    The one substitution is the chunk tag's `language` value list — see
    :func:`chunk_language_values`. On the pre-flip first-class set {en, ru} it was a byte-for-byte
    no-op; since the G.6c zh flip it renders `zh|ru|en`.

    ``path`` (session 102, W8-4 step 5 row 2) renders an ARBITRARY prompt file through the
    SAME renderer instead of the deployed ``prompts/extractor/v1.md`` — the B3 effect leg's
    arm seam. It is never read by the pipeline: the stage handler and every production caller
    leave it ``None`` and get ``_PROMPT_PATH`` byte for byte. It exists so a measured arm's
    bytes are the bytes the renderer would ship (anchor substitution + ``.strip()``), never a
    raw file read — raw bytes differ from rendered bytes by the file's trailing newline
    (Fable round-3 F-R3-1).
    """
    src = _PROMPT_PATH if path is None else Path(path)
    return (
        src.read_text(encoding="utf-8")
        .replace(CHUNK_LANGUAGE_ANCHOR, f'language="{chunk_language_values(cfg)}"')
        .strip()
    )


@lru_cache(maxsize=1)
def load_extractor_prompt() -> str:
    """Return the extractor system prompt (``prompts/extractor/v1.md``), cached.

    Cached so a batch loop reads the file once; the same object is returned on every
    call (identity-stable — relied on by callers and tests). The render itself is
    :func:`render_extractor_prompt` on the live toml; it stays cached with the prompt because
    `[languages].first_class` is toml-governed, so changing it needs a worker restart exactly
    as a prompt edit does.
    """
    return render_extractor_prompt(None)


def rendered_prompt_sha256(cfg: dict | None = None) -> str:
    """sha256 (hex) of :func:`render_extractor_prompt` for ``cfg`` — the value
    ``EXTRACTOR_PROMPT_SHA256`` pins, and what the health snapshot records for comparison."""
    return hashlib.sha256(render_extractor_prompt(cfg).encode("utf-8")).hexdigest()


def extractor_prompt_stamp(path) -> dict[str, str]:
    """Identify an ARM prompt file the way the report header records it.

    ``{path, id, sha256, file_sha256}`` — ``sha256`` is the RENDERED system message
    (what the model sees, and what :data:`EXTRACTOR_PROMPT_SHA256` pins for the default),
    ``file_sha256`` the file's raw bytes so a pre-registration's frozen-input sha can be
    re-asserted against the file that actually ran. The two differ in general: the renderer
    substitutes the chunk-tag language list and ``.strip()``s a trailing newline.
    """
    src = Path(path)
    raw = src.read_bytes()
    return {
        "path": str(src),
        "id": src.stem,
        "sha256": hashlib.sha256(
            render_extractor_prompt(None, path=src).encode("utf-8")
        ).hexdigest(),
        "file_sha256": hashlib.sha256(raw).hexdigest(),
    }


def live_extractor_version(toml: dict | None = None) -> str:
    """The extractor version the R-3 staleness rule keys on, for ``toml`` (None = the process km.toml).

    D-378 / D-383 (F1): with ``[extraction.unit_indexed]`` ON the claims carry the MODE's stamp
    (``claim_extractor_version``), so the live version is that stamp's file part (after the quant);
    otherwise it is :data:`EXTRACTOR_VERSION`. EVERY R-3 reader resolves the version through THIS
    function at call time (``km.claims.strata``'s census and stratum binds, the degradations probes,
    ``km.claims.spot_check`` / ``km.claims.silver_promote``'s run ids and refusals, the ``km health``
    lockstep), so a spot-check row measured under v1.3 reads STALE the moment the mode is flipped, and a
    new row is stamped with the mode's version. A malformed mode table raises (fail loud)."""
    if toml is None:
        from km.common.lang import _loaded_toml

        toml = _loaded_toml()
    from km.claims.unit_extract import unit_mode

    ext = toml.get("extraction") if isinstance(toml, dict) else None
    mode = unit_mode(ext) if isinstance(ext, dict) else None
    if mode is None:
        return EXTRACTOR_VERSION
    return mode.extractor_version.split("/", 1)[-1]


def prompt_version_lockstep(cfg: dict | None = None) -> dict:
    """Are the rendered prompt bytes the ones the LIVE extractor version was pinned to? Pure.

    Returns the comparison as data (``in_lockstep`` plus both shas, the version and the
    rendered chunk-tag value list) so the health check can persist it verbatim in its
    ``measured`` payload. This is the D-IMPL-191 non-model mechanism behind the R-3 staleness
    rule: a spot-check row is only evidence about the prompt it was measured against, and the
    version field it carries is only trustworthy while the version still names these bytes.

    D-383 (F1): with ``[extraction.unit_indexed]`` ON the prompts in use are the unit-indexed claims
    prompt and (when the step runs) the relation-step prompt, so ``in_lockstep`` reads THEIR pins in
    place of v1.md's and ``extractor_version`` is the mode's (:func:`live_extractor_version`); the
    reading gains ``unit_mode`` and the unit / relation-step shas. Mode off: the reading is today's.

    ADOPT-XP2A (owner R-146-47; DESIGN-ADOPT-XP2A 4.4): the prompts in use are read from
    :func:`km.claims.unit_extract.live_prompt_pins` — under a prompt-variant lever THE VARIANT'S files and pins, so the
    reading can never stay green on the base pins while production sends other bytes. With the mode on it gains
    ``prompt_variant`` (the lever) and ``stamp_matches_variant`` (the claim stamp's file part is
    ``unit_extract.PROMPT_STAMPS[prompt_variant]``); ``in_lockstep`` stays about the prompt BYTES, and the
    ``km health`` check fails on either.
    """
    rendered = rendered_prompt_sha256(cfg)
    out: dict = {
        "extractor_version": EXTRACTOR_VERSION,
        "rendered_prompt_sha256": rendered,
        "pinned_prompt_sha256": EXTRACTOR_PROMPT_SHA256,
        "chunk_language_values": chunk_language_values(cfg),
        "in_lockstep": rendered == EXTRACTOR_PROMPT_SHA256,
    }
    from km.claims import unit_extract

    toml = cfg if cfg is not None else None
    if toml is None:
        from km.common.lang import _loaded_toml

        toml = _loaded_toml()
    ext = toml.get("extraction") if isinstance(toml, dict) else None
    mode = unit_extract.unit_mode(ext) if isinstance(ext, dict) else None
    if mode is None:
        return out
    # the renderer's cfg as before (None = the process toml's languages): the pins reading renders with the same one
    pins = unit_extract.live_prompt_pins(toml if cfg is None or not isinstance(cfg, dict) else cfg)
    unit = pins["unit"]
    ok = unit["rendered_sha256"] == unit["pin"]
    out.update(
        extractor_version=live_extractor_version(toml),
        unit_mode=True,
        prompt_variant=pins["prompt_variant"],
        stamp_matches_variant=pins["stamp_matches_variant"],
        unit_prompt_sha256=unit["rendered_sha256"],
        unit_prompt_pin=unit["pin"],
    )
    rel = pins["relation_step"]
    if rel is not None:
        out.update(
            relation_step_prompt_sha256=rel["rendered_sha256"],
            relation_step_prompt_pin=rel["pin"],
        )
        ok = ok and rel["rendered_sha256"] == rel["pin"]
    out["in_lockstep"] = ok
    return out


@lru_cache(maxsize=1)
def _schema() -> dict:
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _constrained_schema() -> dict:
    """The scope-vocabulary-CONSTRAINED schema variant (session 27, design §1.0 World G).

    Built by **deep-copying** the lru-cached base — the base dict is serialized straight
    into request bodies with a never-mutate contract (``extract.py`` wire-shape note), so
    mutating it here would silently corrupt every unconstrained request AND the base
    validator. The variant: explicit optional ``properties`` (one string-typed entry per
    frozen vocabulary key, ``km.claims.scope_vote.SCOPE_KEYS``) + ``additionalProperties:
    false``, scope values typed as strings (design F9), and ``maxProperties: 3`` (the
    prompt's ECONOMY rule). ``$defs/scopeKey`` stays as the vocabulary marker.

    ⚠ ENCODING IS LOAD-BEARING (F1 probe, session 28): vLLM/xgrammar REJECTS
    ``propertyNames`` and ``patternProperties`` at grammar compile (upstream HTTP 500,
    both Spark endpoints, reproduced deterministically) — the constraint MUST stay in the
    explicit-properties form, which the probe verified is both accepted and adversarially
    enforced. Deliberately NO ``minProperties`` — required-presence is arm A2 ONLY, built
    by the A/B arm driver, never by this default variant.
    """
    schema = copy.deepcopy(_schema())
    schema["$defs"]["scopeKey"] = {"type": "string", "enum": list(SCOPE_KEYS)}
    scope = schema["$defs"]["claim"]["properties"]["scope"]
    scope["properties"] = {k: {"type": "string"} for k in SCOPE_KEYS}
    scope["additionalProperties"] = False
    scope["maxProperties"] = 3
    return schema


def _build_validator(schema: dict) -> jsonschema.protocols.Validator:
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    return cls(schema)


@lru_cache(maxsize=1)
def _validator() -> jsonschema.protocols.Validator:
    return _build_validator(_schema())


@lru_cache(maxsize=1)
def _constrained_validator() -> jsonschema.protocols.Validator:
    return _build_validator(_constrained_schema())


def _neutralize_chunk_tags(text: str) -> str:
    return _CHUNK_TAG_RE.sub(r"<\1\\chunk", text)


def _attr(value: object) -> str:
    """Escape a chunk-block attribute value (id/language/section derive from ingested
    content — a hostile heading must not be able to close the block or forge a new
    ``<chunk ...>`` opener). Mirrors ``retrieval.composer._attr``; the tag-name break
    is applied first as defense-in-depth before HTML-escaping ``<`` `>` `"` `&` `'``."""
    return html.escape(_neutralize_chunk_tags(str(value)), quote=True)


def _render_known_attributes(known_attributes: list[dict]) -> str:
    if not known_attributes:
        return "KNOWN_ATTRIBUTES = (none)"
    lines = ["KNOWN_ATTRIBUTES ="]
    for attr in known_attributes:
        name = attr.get("canonical_name", "")
        value_type = attr.get("value_type", "")
        unit = attr.get("unit")
        aliases = attr.get("aliases") or []
        spec = value_type if not unit else f"{value_type}, {unit}"
        line = f"  - {name} ({spec})"
        if aliases:
            line += f" [aliases: {', '.join(str(a) for a in aliases)}]"
        lines.append(line)
    return "\n".join(lines)


def _render_known_concepts(known_concepts: list[str] | None) -> str:
    # Reference-plane mode is signaled by the PRESENCE of this block, which is keyed on
    # the doc's source_type (reference_plane flag), NOT on registry population. On a
    # cold start (empty concept registry) we still render an explicit ``(none)`` block so
    # selective mode stays active and extraction is gated to section-subject concepts
    # only (Design §5.1) instead of silently flooding the store with general claims.
    if not known_concepts:
        return "KNOWN_CONCEPTS = (none)"
    lines = ["KNOWN_CONCEPTS ="]
    lines.extend(f"  - {c}" for c in known_concepts)
    return "\n".join(lines)


def _render_chunk(chunk: dict) -> str:
    cid = _attr(chunk.get("id", ""))
    language = _attr(chunk.get("language", ""))
    section = _attr(chunk.get("section", "") or "")
    text = _neutralize_chunk_tags(str(chunk.get("text", "")))
    return f'<chunk id="{cid}" language="{language}" section="{section}">{text}</chunk>'


def render_extractor_call(
    chunks: list[dict],
    *,
    known_attributes: list[dict],
    known_concepts: list[str] | None,
    reference_plane: bool,
    system_prompt: str | None = None,
) -> list[dict]:
    """Build the chat messages for ONE extraction batch.

    Returns ``[{"role": "system", ...}, {"role": "user", ...}]``. The user message
    carries the injected ``KNOWN_ATTRIBUTES`` block, the ``KNOWN_CONCEPTS`` block
    (reference-plane mode only — rendered whenever ``reference_plane`` is True, as an
    explicit ``KNOWN_CONCEPTS = (none)`` when the concept list is empty so cold-start
    reference docs stay section-subject gated; omitted entirely off-plane), and one
    ``<chunk id="i" language=".." section="..">text</chunk>`` block per input chunk. Each
    chunk dict provides ``id`` (matches the output envelope key), ``language``,
    ``section`` (section path), and ``text``. All three chunk attributes are
    HTML-escaped + tag-neutralized (``_attr``) so document-derived headings cannot forge
    or close a block boundary.

    ``system_prompt`` (session 102, the B3 arm seam) REPLACES the loaded
    ``prompts/extractor/v1.md`` system message with already-rendered bytes. ``None`` — the
    default and the only value any production caller passes — is the deployed loader,
    byte for byte; ``tests/unit/claims/test_extractor_arm_seam.py`` pins the argument-absent
    rendered system message against the stored ``EXTRACTOR_PROMPT_SHA256``. It is NOT an arm
    NAME and no arm registry lives in ``src/km``: callers hand over bytes (or a path, through
    :func:`render_extractor_prompt`), so nothing under ``src/km`` ever names an arm file.
    """
    parts: list[str] = [_render_known_attributes(known_attributes)]
    if reference_plane:
        parts.append(_render_known_concepts(known_concepts))
    chunk_blocks = "\n".join(_render_chunk(c) for c in chunks)
    parts.append(chunk_blocks)
    user = "\n\n".join(parts)
    system = load_extractor_prompt() if system_prompt is None else system_prompt
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _format_error(err: jsonschema.ValidationError) -> str:
    path = "$" + "".join(f"[{p!r}]" if isinstance(p, str) else f"[{p}]" for p in err.absolute_path)
    return f"{path}: {err.message}"


def validate_extractor_output(raw: str, *, scope_constrained: bool = False) -> dict:
    """Parse ``raw`` as JSON and validate against the extractor output schema.

    Returns the parsed object on success; raises ``ExtractorOutputError`` (with
    ``.errors`` carrying JSON-path-annotated messages) on a JSON parse error or any
    schema violation. Collects ALL schema errors so the repair retry sees every fault.

    ``scope_constrained`` (session 27, keyword-only, default False == byte-identical
    pre-session-27 behaviour) selects the scope-vocabulary variant validator — passed by
    the extract stage ONLY in World G (``scope_vocabulary_enforced`` on AND
    ``scope_enforcement_world == "grammar"``). In World V the BASE validator is used even
    with enforcement on (design G3: a constrained validator over base decode would recreate
    F1's rejection loop through the back door; enforcement is canonicalizer-only there).
    """
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ExtractorOutputError(
            f"extractor output is not valid JSON: {exc}", errors=[f"$: not valid JSON ({exc})"]
        ) from exc
    validator = _constrained_validator() if scope_constrained else _validator()
    errors = sorted(validator.iter_errors(parsed), key=lambda e: list(e.absolute_path))
    if errors:
        messages = [_format_error(e) for e in errors]
        raise ExtractorOutputError(
            f"extractor output failed schema ({len(messages)} error(s))", errors=messages
        )
    return parsed


def load_extractor_output_schema(
    *, scope_constrained: bool = False, attribute_hint_enum: tuple[str, ...] | None = None
) -> dict:
    """The extractor output JSON schema (Draft 2020-12), cached. Public alias of the
    module-private ``_schema`` so callers outside prompt.py (the guided-decoding path,
    the salvage sub-validator) share ONE source of truth for the envelope shape.

    ``scope_constrained=True`` returns the scope-vocabulary variant (``_constrained_schema``
    — a deep copy; the cached base is never mutated). The SALVAGE sub-validator deliberately
    never takes the variant (design §1.0): truncation recovery must never drop content, so
    salvaged off-vocabulary scopes flow through and are canonicalized at staging.

    ``attribute_hint_enum`` (session 108 lane X row X.1, OI-487 claims-S3; ``None`` == the
    pre-X.1 object, byte for byte) returns a per-DOCUMENT variant whose
    ``claim.attribute_hint`` is bound to ``[*names, "new"]`` — the injected KNOWN_ATTRIBUTES
    canonical names the extractor may echo. A deep copy of whichever base variant is selected;
    the returned object is cached per ``(scope_constrained, names)`` and, like the base, must
    never be mutated by a caller. The grammar is STEERING only: the guarantee is the staging
    set test in ``km.claims.extract.extract_chunks`` (salvage validates with the base)."""
    if attribute_hint_enum is None:
        return _constrained_schema() if scope_constrained else _schema()
    return _hint_enum_schema(scope_constrained, tuple(attribute_hint_enum))


@lru_cache(maxsize=16)
def _hint_enum_schema(scope_constrained: bool, names: tuple[str, ...]) -> dict:
    """The X.1 per-document variant (see :func:`load_extractor_output_schema`). Cached so the
    passes and batches of one document share one object; maxsize bounds the per-process cost."""
    schema = copy.deepcopy(_constrained_schema() if scope_constrained else _schema())
    enum = list(dict.fromkeys(names))
    if "new" not in enum:
        enum.append("new")
    schema["$defs"]["claim"]["properties"]["attribute_hint"] = {"type": "string", "enum": enum}
    return schema


@lru_cache(maxsize=1)
def _chunk_extraction_validator() -> jsonschema.protocols.Validator:
    """A validator for ONE chunk's extraction (``#/$defs/chunkExtraction``), used by
    :func:`salvage_truncated_envelope` to accept/reject an individually-decoded chunk object.
    Built by pointing a ``$ref`` at the shared ``$defs`` so ``$ref``s inside chunkExtraction
    (entity/relation/claim/span) resolve exactly as in the full-envelope validator.

    ALWAYS the BASE schema, in every enforcement world (session 27, design §1.0): salvage is
    truncation recovery and must never drop content over a scope key — an off-vocabulary
    scope in a salvaged chunk is canonicalized at staging (``km.claims.scope_vote``), the
    same choke point everything else goes through."""
    schema = _schema()
    sub = {"$ref": "#/$defs/chunkExtraction", "$defs": schema["$defs"]}
    return jsonschema.Draft202012Validator(sub)


def salvage_truncated_envelope(raw: str) -> dict:
    """Recover the COMPLETE chunk entries from a truncated extractor response.

    The envelope is ``{"chunks": {"<id>": {entities, relations, claims}, ...}}``. A
    ``finish_reason=="length"`` truncation cuts mid-object, so every ``"<id>": {...}`` pair
    that fully closed BEFORE the cut is intact and recoverable. Scans the ``chunks`` object
    key-by-key with ``json.JSONDecoder.raw_decode`` (which stops cleanly at the first
    incomplete value) and keeps only entries whose decoded object passes the chunkExtraction
    subschema. Returns ``{"chunks": {<recovered ids>: ...}}`` (possibly empty). NEVER raises —
    a salvage failure must degrade to "recovered nothing", never crash the batch loop. That
    contract is why every decode/validate guard also names ``RecursionError``, which is NOT a
    ``ValueError`` subclass: ``raw_decode`` raises it (not ``JSONDecodeError``) once nesting
    exceeds the C scanner's depth budget, and a degenerate repetition-loop generation — exactly
    the truncated/``repetition_detected`` input class this function is called on — can emit
    thousands of unclosed brackets well inside the output-token cap.

    Provenance (invariant 1) is preserved downstream, NOT here: salvaged chunk objects flow
    through the UNCHANGED ``_stage_claim`` -> ``ground_claim`` byte-exact grounding path, so a
    salvaged claim that does not resolve to an exact raw span is dropped exactly as any other.
    """
    if not isinstance(raw, str):  # never-raises contract: a None/bytes body salvages nothing
        return {"chunks": {}}
    decoder = json.JSONDecoder()
    match = re.search(r'"chunks"\s*:\s*\{', raw)
    if not match:
        return {"chunks": {}}
    i = match.end()
    n = len(raw)
    recovered: dict = {}
    validator = _chunk_extraction_validator()
    while True:
        while i < n and raw[i] in " \t\r\n,":
            i += 1
        if i >= n or raw[i] == "}":
            break
        if raw[i] != '"':
            break  # not positioned at a string key -> truncated/malformed; stop
        try:
            key, i = decoder.raw_decode(raw, i)
        except (json.JSONDecodeError, ValueError, RecursionError):
            break
        while i < n and raw[i] in " \t\r\n":
            i += 1
        if i >= n or raw[i] != ":":
            break
        i += 1
        while i < n and raw[i] in " \t\r\n":
            i += 1
        try:
            value, i = decoder.raw_decode(raw, i)
        except (json.JSONDecodeError, ValueError, RecursionError):
            break  # this value is the truncated one -> everything after is unusable
        if not isinstance(value, dict):
            continue  # non-object chunk value -> drop it; the scan position is still sound
        try:
            keep = validator.is_valid(value)
        except RecursionError:  # near-limit-depth instance -> treat as invalid, keep scanning
            keep = False
        if keep:
            recovered[str(key)] = value
    return {"chunks": recovered}
