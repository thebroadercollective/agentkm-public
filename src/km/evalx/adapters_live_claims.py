"""Live claim-layer eval adapters — extraction, resolution, contradiction (Wave 4, Task 14).

Registered as ``("extraction","live")``, ``("resolution","live")``,
``("contradiction","live")`` in ``km.evalx.adapters._REGISTRY`` (mirroring the
Wave-3b ``("retrieval","live")`` pattern). Each drives the REAL deployed code
path so the km-eval confusion matrices / rates measure what actually ships
(OI-6, D-IMPL-7 alignment), not a re-implementation:

- **extraction** calls the pinned ``km.claims.extract.extract_chunks`` (the
  single code path the extract stage also uses — "measured == deployed") over a
  one-chunk pseudo-canonical of the gold passage, and translates the grounded
  ``chunk_extractions`` payload into the extraction scorer's prediction shape;
- **resolution** runs the real ``km.claims.resolve.resolve_entity`` (blocking +
  hard-id + LLM disambiguation + decide bands) for both mentions of a gold pair
  inside a rolled-back SAVEPOINT on the integration DB (plan decision 13) —
  ``predicted_merge = (entity_B == entity_A)``; nothing persists;
- **contradiction** replays the engine's OWN per-pair classification helpers
  (``km.claims.contradict._structured_ttype`` for clustered pairs, the
  semantic-advisory cosine path for opposite-polarity text pairs) so AC-3's
  confusion matrix is the real engine path.

Live adapters (``info.kind == "live"``) are handed gold-stripped items by the
runner (:func:`km.evalx.adapters.strip_gold`, gate finding G19 / D-IMPL-11):
extraction sees ``entities/relations/claims=[]``; resolution keeps the mentions
(only ``label`` is a gold label, blanked to a sentinel); contradiction keeps the
two claim payloads + ``scope_compatible``/``bounds_exceeded`` inputs (only
``expected``/``anomaly_id`` are gold labels, blanked). None of the kept fields
leak the answer.

Locality (NFR-1): every model call goes through ``km.common.llm.LLMClient`` →
LiteLLM (``km-extract-1`` / ``km-generate`` / phase-resolved
``km-embed-text-{ingestion|retrieval}``); no direct vLLM.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import Counter
from typing import Any, Literal

from pydantic import ValidationError

from km.evalx.goldset import (
    AdapterInfo,
    ContradictionPair,
    ExtractionPassage,
    GoldClaim,
    GoldEntity,
    GoldRelation,
    GoldSpan,
    MentionSide,
    ResolutionPair,
)

logger = logging.getLogger(__name__)

#: Version stamp for the Wave-4 live claim-layer adapters (reported in AdapterInfo).
LIVE_CLAIMS_VERSION = "live-claims-1.0.0"

#: Nil UUID for the in-memory ``_Claim`` fields the classification path ignores.
_NIL_UUID = uuid.UUID(int=0)


# ---------------------------------------------------------------------------
# lazy plumbing shared by the three adapters
# ---------------------------------------------------------------------------


class _NoCacheLLM:
    """Wraps a real ``LLMClient`` so every eval model call bypasses the LiteLLM
    gateway response cache (``cache: {no-cache: True}``).

    An eval must never be served a stale cached completion: the OI-23 quant
    bake-off swaps the served model (FP8 ↔ NVFP4) **under the same km-extract-1
    name**, and LiteLLM caching is ON (keyed on model-name + messages), so a cache
    hit would replay the *other* quant's answer for identical gold passages and
    silently invalidate the comparison.

    All four inference entry points force the bypass: ``generate`` /
    ``generate_verbose`` **and** ``embed_texts`` / ``rerank``. The last two are not
    decoration — the retrieval live suite calls ONLY embed + rerank
    (``km.retrieval.hybrid`` 184-185 / 248), so before session 33 wrapping the
    client bought that suite exactly zero immunity, while the recorded incident
    class here is the EMBED cache (OI-118: LiteLLM merged partial embedding cache
    hits by list position and returned another input's vector in a slot). The
    client itself already sends the buster on those two routes; re-asserting it
    here means an EVAL's immunity does not silently depend on that default staying
    true (OI-57 has invalidated measurements twice).

    Everything else delegates straight through via ``__getattr__``.
    """

    def __init__(self, inner) -> None:
        self._inner = inner

    def generate(self, messages, *, extra_body: dict | None = None, **kw) -> str:
        forced = dict(extra_body or {})
        forced["cache"] = {"no-cache": True}
        return self._inner.generate(messages, extra_body=forced, **kw)

    def generate_verbose(
        self, messages: list[dict], *, extra_body: dict | None = None, **kw
    ) -> tuple[str, str | None, str | None]:
        # Explicit (not __getattr__) so the wrapper satisfies ExtractorLLM statically,
        # and so the extraction path gets the same cache bypass as generate().
        forced = dict(extra_body or {})
        forced["cache"] = {"no-cache": True}
        return self._inner.generate_verbose(messages, extra_body=forced, **kw)

    def embed_texts(
        self, texts: list[str], *, extra_body: dict | None = None, **kw
    ) -> list[list[float]]:
        forced = dict(extra_body or {})
        forced["cache"] = {"no-cache": True}
        return self._inner.embed_texts(texts, extra_body=forced, **kw)

    def rerank(
        self, query: str, documents: list[str], *, extra_body: dict | None = None, **kw
    ) -> list[float]:
        forced = dict(extra_body or {})
        forced["cache"] = {"no-cache": True}
        return self._inner.rerank(query, documents, extra_body=forced, **kw)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _LiveClaimsBase:
    """Lazy engine/cfg/llm accessors (mirrors LiveRetrievalAdapter); injectable for tests."""

    def __init__(self, *, engine=None, cfg: dict | None = None, llm=None) -> None:
        self._engine = engine
        self._cfg = cfg
        self._llm = llm

    @property
    def engine(self):
        if self._engine is None:
            from km.common.config import driver_dsn
            from km.common.db import make_engine

            driver_dsn(
                allow_production=True
            )  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
            self._engine = make_engine()
        return self._engine

    @property
    def cfg(self) -> dict:
        if self._cfg is None:
            from km.common.config import load_config

            self._cfg = load_config().toml
        return self._cfg

    @property
    def llm(self):
        if self._llm is None:
            from km.common import gateway_ledger
            from km.common.llm import LLMClient

            # Wrap so eval generations always bypass the gateway response cache
            # (see _NoCacheLLM — required for the OI-23 quant swap comparison).
            self._llm = _NoCacheLLM(LLMClient(purpose=gateway_ledger.PURPOSE_EVAL))
        return self._llm


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------


class LiveExtractionClaimAdapter(_LiveClaimsBase):
    """Extraction adapter over the deployed ``extract_chunks`` path.

    A gold passage becomes a single ``text`` pseudo-chunk whose canonical text
    IS the passage (``char_start = 0``), so the grounded claims' canonical
    offsets are passage offsets and map straight onto the scorer's ``GoldSpan``.
    ``known_attributes=[]`` / ``known_concepts=None`` (no live registry, and
    reference-plane selective mode would suppress claims not in a KNOWN_CONCEPTS
    list and depress recall against the full gold) — recorded as a Task-14
    decision.
    """

    #: This adapter's ``extract`` opens NO DB connection (it builds a pseudo-chunk in
    #: memory and calls the model), which is exactly ``km.common.fanout.run_fanout``'s
    #: contract — so the runner may map it over threads (OI-390: never leave the engine
    #: idle behind a serial loop). Adapters that touch the DB must NOT set this.
    fanout_safe = True

    def __init__(self, *, engine=None, cfg: dict | None = None, llm=None) -> None:
        super().__init__(engine=engine, cfg=cfg, llm=llm)
        self.info = AdapterInfo(name="live", kind="live", version=LIVE_CLAIMS_VERSION)
        #: The B3 arm seam (session 102): already-rendered extractor system prompt bytes,
        #: or None = the deployed ``prompts/extractor/v1.md`` loader, byte for byte.
        self._system_prompt: str | None = None
        #: The stamp of the arm in force, for the report header (path / id / sha256).
        self.extractor_prompt: dict[str, str] | None = None
        #: Session 142 lane H-VERSION: ``extract_chunks``' own counters, summed over every passage this adapter
        #: extracted (truncation_failures, json_failures, grounding_failures, ...), so a caller can tell a PLANE fault
        #: (a truncated or overflowed request) from a quality reading instead of scoring it as missing claims
        #: (ING.16). Additive and thread-safe (the runner may fan the adapter out); nothing in the scoring reads it.
        self.extract_counters: Counter[str] = Counter()
        #: ...and the truncation count per passage id (non-zero only), so a caller can read faults per stratum.
        self.truncations_by_item: dict[str, int] = {}
        self._counters_lock = threading.Lock()

    def set_extractor_prompt_path(self, path) -> dict[str, str]:
        """Render an ARM prompt FILE through the production renderer and use it.

        Takes a PATH, never an arm name: the arm registry stays in eval tooling
        (``eval/tools/ab_extract_driver.py``'s ``ARMS``) so nothing under ``src/km`` names
        an arm file — ``tests/unit/claims/test_extractor_arm_seam.py`` enforces that.
        Returns the stamp the report header carries.
        """
        from km.claims.prompt import extractor_prompt_stamp, render_extractor_prompt

        stamp = extractor_prompt_stamp(path)
        # Rendered, not raw: the renderer strips and substitutes the chunk-tag language
        # list, so raw file bytes are NOT what the model would see.
        self._system_prompt = render_extractor_prompt(None, path=path)
        self.extractor_prompt = stamp
        return stamp

    def warm_up(self) -> None:
        """Build the lazy cfg/llm on the CALLING thread before any fan-out.

        The lazy properties are not thread-safe under a first concurrent touch; every
        worker thread must find them already built.
        """
        _ = self.cfg
        _ = self.llm

    def extract(self, passage: ExtractionPassage):
        from km.claims.extract import extract_chunks
        from km.claims.unit_extract import BASE_PROMPT
        from km.evalx.adapters import ExtractionPrediction

        chunk_id = uuid.uuid4()
        chunk = {
            "id": "0",
            "chunk_id": chunk_id,
            "language": passage.language,
            "section": "",
            "text": passage.text,
            "char_start": 0,
            "char_end": len(passage.text),
            "kind": "text",
            "token_count": None,
        }
        # ADOPT-XP2A (R-146-47; DESIGN-ADOPT-XP2A 4.3 / D4): an ARM prompt of this seam is of the BASE family (today's
        # behaviour under the unit-indexed mode), so it says so explicitly — under a variant lever it never inherits
        # the variant's schema and translation. With no arm prompt it passes neither and follows the lever.
        arm_kw: dict[str, Any] = (
            {}
            if self._system_prompt is None
            else {"system_prompt": self._system_prompt, "prompt_variant": BASE_PROMPT}
        )
        payloads, counters = extract_chunks(
            self.llm,
            self.cfg,
            [chunk],
            known_attributes=[],
            known_concepts=None,
            canon_text=passage.text,
            **arm_kw,
        )
        with self._counters_lock:
            self.extract_counters.update(
                {k: int(v) for k, v in (counters or {}).items() if isinstance(v, int | float)}
            )
            trunc = int((counters or {}).get("truncation_failures", 0) or 0)
            if trunc:
                self.truncations_by_item[passage.id] = (
                    self.truncations_by_item.get(passage.id, 0) + trunc
                )
        payload = payloads.get(chunk_id) or {"claims": [], "relations": [], "entities": []}
        return ExtractionPrediction(
            entities=_to_entities(payload.get("entities", [])),
            relations=_to_relations(payload.get("relations", [])),
            claims=_to_claims(payload.get("claims", [])),
        )


def _to_claims(staged: list[dict]) -> list[GoldClaim]:
    out: list[GoldClaim] = []
    for sc in staged:
        try:
            out.append(
                GoldClaim(
                    entity_surface=sc["entity_surface"],
                    attribute_surface=sc["attribute_surface"],
                    attribute_hint=sc.get("attribute_hint"),
                    value_type=sc["value_type"],
                    value_raw=sc["value_raw"],
                    value_norm=sc.get("value_norm"),
                    modality=sc["modality"],
                    polarity=sc.get("polarity", "affirms"),
                    scope=sc.get("scope") or {},
                    source_confidence=sc.get("source_confidence", "asserted"),
                    span=GoldSpan(
                        quote=sc["quote"],
                        char_start=sc["char_start"],
                        char_end=sc["char_end"],
                    ),
                )
            )
        except (ValidationError, KeyError) as exc:  # pragma: no cover - schema-validated upstream
            logger.warning("live extraction: dropping unmappable staged claim: %s", exc)
    return out


def _to_entities(staged: list[dict]) -> list[GoldEntity]:
    out: list[GoldEntity] = []
    for se in staged:
        try:
            out.append(
                GoldEntity(
                    surface=se["surface"],
                    entity_class=se["entity_class"],
                    type_guess=se.get("type_guess", ""),
                    identifiers=se.get("identifiers") or {},
                )
            )
        except (ValidationError, KeyError) as exc:
            logger.warning("live extraction: dropping unmappable staged entity: %s", exc)
    return out


def _to_relations(staged: list[dict]) -> list[GoldRelation]:
    out: list[GoldRelation] = []
    for sr in staged:
        try:
            out.append(
                GoldRelation(
                    subj_surface=sr["subj_surface"],
                    predicate=sr["predicate"],
                    obj_surface=sr["obj_surface"],
                    quote=sr["quote"],
                )
            )
        except (ValidationError, KeyError) as exc:
            logger.warning("live extraction: dropping unmappable staged relation: %s", exc)
    return out


# ---------------------------------------------------------------------------
# resolution
# ---------------------------------------------------------------------------


class LiveResolutionClaimAdapter(_LiveClaimsBase):
    """Resolution adapter over the real ``resolve_entity`` (blocking + decide bands).

    Each gold mention pair is resolved inside a SAVEPOINT that is ALWAYS rolled
    back (plan decision 13) — mention A is minted, mention B then resolves
    against a registry that now contains A, and ``predicted_merge`` is whether
    B resolved to A's entity_id. Nothing persists to the integration DB.
    """

    def __init__(self, *, engine=None, cfg: dict | None = None, llm=None) -> None:
        super().__init__(engine=engine, cfg=cfg, llm=llm)
        self.info = AdapterInfo(name="live", kind="live", version=LIVE_CLAIMS_VERSION)

    def decide(self, pair: ResolutionPair) -> Literal["merge", "split"]:
        with self.engine.connect() as conn:
            outer = conn.begin()
            try:
                return self._decide_on_conn(conn, pair)
            finally:
                # Roll the whole probe back: the resolution eval never persists.
                outer.rollback()

    def _decide_on_conn(self, conn, pair: ResolutionPair) -> Literal["merge", "split"]:
        savepoint = conn.begin_nested()
        try:
            entity_a = self._resolve(conn, pair.a)
            entity_b = self._resolve(conn, pair.b)
            return "merge" if entity_a == entity_b else "split"
        finally:
            savepoint.rollback()

    def _resolve(self, conn, mention: MentionSide):
        from km.claims.hardid import harvest_identifiers
        from km.claims.resolve import resolve_entity

        identifiers = harvest_identifiers(mention.surface, mention.context)
        entity_id, _review_items = resolve_entity(
            conn,
            self.cfg,
            self.llm,
            surface=mention.surface,
            context=mention.context,
            language=mention.language,
            identifiers=identifiers,
            extraction_conf=1.0,
            plane_hint=None,
            staged_entities={},
        )
        return entity_id


# ---------------------------------------------------------------------------
# contradiction
# ---------------------------------------------------------------------------


class LiveContradictionClaimAdapter(_LiveClaimsBase):
    """Contradiction adapter replaying the engine's per-pair classification.

    Reuses the exact engine helpers (``_structured_ttype`` for clustered pairs,
    ``_bounds_exceeded`` inside it) so the confusion matrix IS the real engine
    path — not a parallel re-implementation that could drift. Text claims carry
    ``cluster_id NULL`` and never enter the structured pass, so a pair is:

    - both non-text  -> structured classification (or ``"none"`` when values
      agree under true tolerance);
    - both text      -> ``"none"``;
    - mixed          -> ``"none"`` (no shared comparison path exists).

    ⚠ **OI-113 G1 (session-29 sprint wave 4): text/text pairs now classify ``"none"``.**
    They used to run the engine's cosine semantic-advisory path (opposite polarity +
    ``cosine(embed(value_raw)) >= semantic_advisory_cosine``). That producer measured
    precision 0.000 and is EXCISED from the engine, so replaying it here would have made
    this adapter stop mirroring the engine — which is the one property it exists for.
    Its replacement (:mod:`km.claims.semantic_producer`) is inert until activation gates
    A1-A5 pass and is scored by the three new ``semantic_*`` gate metrics, not by this
    per-pair ttype matrix. The current contradiction gold is entirely structured
    (quantity/date), so this changes no measured number today — but the A5 gate row must
    still be taken AFTER this change, never carried over.

    Attribute tolerance is unknown outside the DB, so quantity comparisons use
    ``values_conflict``'s default relative band (5%) — the same value the engine
    uses for an attribute that pins no tolerance (recorded limitation).
    """

    def __init__(self, *, engine=None, cfg: dict | None = None, llm=None) -> None:
        super().__init__(engine=engine, cfg=cfg, llm=llm)
        self.info = AdapterInfo(name="live", kind="live", version=LIVE_CLAIMS_VERSION)

    def classify(self, pair: ContradictionPair) -> str:
        from km.claims.contradict import _structured_ttype

        a = pair.a.claim
        b = pair.b.claim
        a_text = a.value_type == "text"
        b_text = b.value_type == "text"

        if not a_text and not b_text:
            ttype = _structured_ttype(_mk_claim(a), _mk_claim(b), self.cfg)
            return ttype if ttype is not None else "none"

        # Text/text and mixed text/non-text: no engine comparison path exists (OI-113 G1 —
        # the cosine semantic path is excised; its replacement is gated off and scored
        # separately). See the class docstring.
        return "none"


def _mk_claim(claim: GoldClaim):
    """Build the engine's in-memory ``_Claim`` from a gold claim (only the
    classification-relevant fields are meaningful; the rest are inert)."""
    from km.claims.contradict import _Claim

    return _Claim(
        claim_id="",
        entity_id=_NIL_UUID,
        attribute_id=_NIL_UUID,
        value_type=claim.value_type,
        value_norm=claim.value_norm,
        modality=claim.modality,
        polarity=claim.polarity,
        scope=claim.scope or {},
        cluster_id=None,
        authority_tier=0,
        asserted_at=None,
        created_at=None,
        quote=claim.span.quote,
        value_raw=claim.value_raw,
        doc_id=_NIL_UUID,
        # OI-109 span fields are inert here: this adapter calls _structured_ttype pairwise and
        # never reaches the member-level same-span guard, so 0/0 is safe (see the docstring's
        # "inert fields" note).
        char_start=0,
        char_end=0,
        doc_title="",
        tolerance={},
    )
