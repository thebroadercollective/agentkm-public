"""Adapter protocols + stub adapters for the km-eval harness (Wave 1, Task 4).

Each eval suite scores a ``SystemAdapter`` — a small protocol the real stack
implements in later waves. Wave 1 ships deterministic ``StubPerfect<Suite>``
adapters that return the gold answer (proving plumbing; gates trivially pass).
Stubs make zero network calls (NFR-1) and do no I/O beyond the given gold item
and the corpus manifest.

Registry: :func:`get_adapter(suite, name, *, gold=None, corpus_root=None)`
with ``"stub-perfect"`` registered for all six suites.

Retrieval invariant #8: required dense arms (``dense_text`` always,
``dense_visual`` iff ``pair == "visual"``) return exactly
``min(dense_top_k[arm], universe_size)`` candidates, where ``universe_size``
is the corpus-manifest document count in Wave 1. The stub cannot receive
``dense_top_k`` through the pinned registry signature, so it defaults to the
``km.toml [retrieval]`` values (``dense_top_k_text = 100``,
``dense_top_k_visual = 10`` since R-110-8, session 112); construct :class:`StubPerfectRetrieval` directly
to override.
"""

from __future__ import annotations

import base64
import copy
import json as _json
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel

from km.common.deadline import client_ceiling_s
from km.evalx.goldset import (
    AdapterInfo,
    ContradictionPair,
    ExtractionPassage,
    GoldClaim,
    GoldEntity,
    GoldItem,
    GoldRelation,
    GoldSuite,
    OCRPage,
    RelevanceJudgment,
    ResolutionPair,
    RetrievalQuery,
    TaskQuestion,
    _load_corpus_manifest,
)
from km.evalx.ocr_normalize import dots_json_to_markdown, normalize_ocr_markdown

logger = logging.getLogger(__name__)

#: Version stamp for the Wave-1 stub adapters (reported in AdapterInfo).
STUB_VERSION = "1.0.0"

#: Mirrors km.toml [retrieval] dense_top_k_text / dense_top_k_visual (see module docstring).
DEFAULT_DENSE_TOP_K: dict[str, int] = {"dense_text": 100, "dense_visual": 10}


# ---------------------------------------------------------------------------
# prediction models
# ---------------------------------------------------------------------------


class ExtractionPrediction(BaseModel):
    entities: list[GoldEntity]
    relations: list[GoldRelation]
    claims: list[GoldClaim]


class RetrievalArm(BaseModel):
    arm: Literal["dense_text", "dense_visual", "fts"]
    candidates: list[RelevanceJudgment]  # grade field ignored on predictions; ordered by rank


class RetrievalResult(BaseModel):
    arms: list[RetrievalArm]
    fused: list[RelevanceJudgment]  # final ranking, ordered


class TaskAnswer(BaseModel):
    text: str
    cited_docs: list[str]
    surfaced_tensions: list[str]  # anomaly ids


# ---------------------------------------------------------------------------
# adapter protocols (each also exposes  info: AdapterInfo)
# ---------------------------------------------------------------------------


@runtime_checkable
class ExtractionAdapter(Protocol):
    info: AdapterInfo

    def extract(self, passage: ExtractionPassage) -> ExtractionPrediction: ...


@runtime_checkable
class ResolutionAdapter(Protocol):
    info: AdapterInfo

    def decide(self, pair: ResolutionPair) -> Literal["merge", "split"]: ...


@runtime_checkable
class ContradictionAdapter(Protocol):
    info: AdapterInfo

    def classify(self, pair: ContradictionPair) -> str: ...  # tension_type value or "none"


@runtime_checkable
class RetrievalAdapter(Protocol):
    info: AdapterInfo

    def retrieve(self, query: RetrievalQuery, k: int) -> RetrievalResult: ...


@runtime_checkable
class TaskAdapter(Protocol):
    info: AdapterInfo

    def answer(self, q: TaskQuestion) -> TaskAnswer: ...


@runtime_checkable
class OCRAdapter(Protocol):
    info: AdapterInfo

    def transcribe(self, page: OCRPage, image_path: Path) -> str: ...  # transcript markdown


def _stub_info() -> AdapterInfo:
    return AdapterInfo(name="stub-perfect", kind="stub", version=STUB_VERSION)


# ---------------------------------------------------------------------------
# gold stripping for live adapters (gate finding G19)
# ---------------------------------------------------------------------------

#: Per-suite gold-label blanks applied by :func:`strip_gold`. Required
#: Literal/str fields cannot be removed, so they get documented SENTINELS.
_GOLD_LABEL_BLANKS: dict[str, dict[str, object]] = {
    "extraction": {"entities": [], "relations": [], "claims": []},
    "resolution": {"label": "same"},  # sentinel
    "contradiction": {"expected": "none", "anomaly_id": None},  # sentinels
    "retrieval": {"judgments": []},
    "task": {
        "gold_answer": "",
        "expected_facts": [],
        "required_citation_docs": [],
        "required_tensions": [],
    },
    "ocr": {"transcript": "", "tables": []},
}


def strip_gold(suite: str, item: GoldItem) -> GoldItem:
    """Deep copy of a gold item with every gold-label field blanked.

    LIVE ADAPTERS MUST NEVER SEE GOLD LABELS (gate finding G19): the runner
    applies this to every item before handing it to an adapter whose
    ``info.kind == "live"``. Stub adapters are exempt — they return the gold
    answer by design to prove the plumbing.

    Blanked fields per suite (sentinel values marked — those fields are
    required by the item models, so a documented in-vocabulary placeholder is
    used instead of removal; live adapters must treat them as absent):

    ==============  ===========================================================
    suite           blanked fields
    ==============  ===========================================================
    extraction      ``entities=[]``, ``relations=[]``, ``claims=[]``
    resolution      ``label="same"``                    (SENTINEL)
    contradiction   ``expected="none"`` (SENTINEL), ``anomaly_id=None``
    retrieval       ``judgments=[]``
    task            ``gold_answer=""``, ``expected_facts=[]``,
                    ``required_citation_docs=[]``, ``required_tensions=[]``
    ocr             ``transcript=""``, ``tables=[]``
    ==============  ===========================================================
    """
    blanks = _GOLD_LABEL_BLANKS.get(suite)
    if blanks is None:
        raise ValueError(f"unknown suite {suite!r}; expected one of {list(_GOLD_LABEL_BLANKS)}")
    return item.model_copy(deep=True, update=copy.deepcopy(blanks))


# ---------------------------------------------------------------------------
# perfect stubs — return the gold answer
# ---------------------------------------------------------------------------


class StubPerfectExtraction:
    def __init__(self) -> None:
        self.info = _stub_info()

    def extract(self, passage: ExtractionPassage) -> ExtractionPrediction:
        return ExtractionPrediction(
            entities=list(passage.entities),
            relations=list(passage.relations),
            claims=list(passage.claims),
        )


class StubPerfectResolution:
    def __init__(self) -> None:
        self.info = _stub_info()

    def decide(self, pair: ResolutionPair) -> Literal["merge", "split"]:
        return "merge" if pair.label == "same" else "split"


class StubPerfectContradiction:
    def __init__(self) -> None:
        self.info = _stub_info()

    def classify(self, pair: ContradictionPair) -> str:
        return pair.expected


class StubPerfectTask:
    def __init__(self) -> None:
        self.info = _stub_info()

    def answer(self, q: TaskQuestion) -> TaskAnswer:
        return TaskAnswer(
            text=q.gold_answer,
            cited_docs=list(q.required_citation_docs),
            surfaced_tensions=list(q.required_tensions),
        )


class StubPerfectOCR:
    def __init__(self) -> None:
        self.info = _stub_info()

    def transcribe(self, page: OCRPage, image_path: Path) -> str:
        return page.transcript


class StubPerfectRetrieval:
    """Perfect retrieval stub over the Wave-1 document universe.

    fused = judged spans with grade >= 2 (ranked by grade desc, then gold
    order), padded to ``k`` with filler spans — one per corpus doc, skipping
    judged docs, in sorted-path order (padding stops when the universe is
    exhausted). Required dense arms return exactly
    ``min(dense_top_k[arm], universe_size)`` candidates (invariant #8);
    ``dense_visual`` is present only for ``pair == "visual"`` queries. The
    ``fts`` arm returns the fused list (its count is not asserted).
    """

    def __init__(self, *, corpus_root: Path, dense_top_k: dict[str, int] | None = None) -> None:
        self.info = _stub_info()
        self.dense_top_k = (
            dict(dense_top_k) if dense_top_k is not None else dict(DEFAULT_DENSE_TOP_K)
        )
        corpus = _load_corpus_manifest(corpus_root)
        if not corpus:
            raise ValueError(
                f"retrieval stub needs the corpus manifest: no readable manifest.json "
                f"with document entries under {corpus_root!r}"
            )
        self._corpus_docs: list[str] = sorted(corpus)

    @property
    def universe_size(self) -> int:
        """Wave-1 universe: number of documents in eval/corpus/manifest.json."""
        return len(self._corpus_docs)

    @staticmethod
    def _filler(doc: str) -> RelevanceJudgment:
        return RelevanceJudgment(doc=doc, char_start=0, char_end=1, grade=0)

    def retrieve(self, query: RetrievalQuery, k: int) -> RetrievalResult:
        judged_docs = {j.doc for j in query.judgments}
        # stable sort: grade desc, gold order preserved within a grade
        ranked = sorted(query.judgments, key=lambda j: -j.grade)
        relevant = [j for j in ranked if j.grade >= 2]
        fillers = [self._filler(d) for d in self._corpus_docs if d not in judged_docs]

        fused = (relevant + fillers)[: max(k, 0)]

        # dense arms: all judged spans (rank order) first, then fillers, cut to
        # exactly min(dense_top_k[arm], universe_size)  (invariant #8)
        dense_pool = ranked + fillers
        arms = [
            RetrievalArm(
                arm="dense_text",
                candidates=dense_pool[: min(self.dense_top_k["dense_text"], self.universe_size)],
            )
        ]
        if query.pair == "visual":
            arms.append(
                RetrievalArm(
                    arm="dense_visual",
                    candidates=dense_pool[
                        : min(self.dense_top_k["dense_visual"], self.universe_size)
                    ],
                )
            )
        arms.append(RetrievalArm(arm="fts", candidates=list(fused)))
        return RetrievalResult(arms=arms, fused=fused)


# ---------------------------------------------------------------------------
# live OCR adapters (Wave 2 bake-off) — direct-to-port, NOT via km.common.llm
# ---------------------------------------------------------------------------
#
# Documented exception to the "model calls only via LiteLLM (km.common.llm)"
# convention (see CLAUDE.md): the bake-off talks directly to the gpu-node-4
# vLLM/model servers on their raw ports so per-candidate serving knobs (e.g.
# dots.ocr layout mode, MinerU's vlm-http-client bridge) can be tuned without
# threading them through the gateway. This is eval-only code. Live adapters
# (``kind="live"``) are handed gold-stripped items by the runner (``strip_gold``,
# gate finding G19) — they only ever see the image + id + stratum.

#: Version stamp for the Wave-2 live OCR bake-off adapters (reported in AdapterInfo).
LIVE_OCR_VERSION = "bakeoff-1.0.0"

# Held constant across candidates (spec §3 decision 4); promoted to prompts/ in the stage build.
_MD_PROMPT = (
    "Transcribe this page to GitHub-flavored Markdown in natural reading order. "
    "Use # / ## for headings and GFM pipe tables for tables. Output only the Markdown."
)

# EXACT dots.ocr prompt_layout_all_en — verified to yield bbox+category+TEXT (a paraphrase
# silently falls into layout-only mode with no text). Keep verbatim.
_DOTS_PROMPT = """Please output the layout information from the PDF image, including each layout element's bbox, its category, and the corresponding text content within the bbox.

1. Bbox format: [x1, y1, x2, y2]

2. Layout Categories: The possible categories are ['Caption', 'Footnote', 'Formula', 'List-item', 'Page-footer', 'Page-header', 'Picture', 'Section-header', 'Table', 'Text', 'Title'].

3. Text Extraction & Formatting Rules:
    - Picture: For the 'Picture' category, the text field should be omitted.
    - Formula: Format its text as LaTeX.
    - Table: Format its text as HTML.
    - All Others (Text, Title, etc.): Format their text as Markdown.

4. Constraints:
    - The output text must be the original text from the image, with no translation.
    - All layout elements must be sorted according to human reading order.

5. Final Output: The entire output must be a single JSON object."""


def _b64_data_uri(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode()


#: VLMs sometimes wrap their JSON output in a markdown code fence
#: (```json ... ``` or ``` ... ```) despite being asked for raw JSON.
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL)


def _strip_json_fence(text: str) -> str:
    """Strip a leading/trailing markdown code fence from ``text``, if present."""
    stripped = text.strip()
    m = _CODE_FENCE_RE.match(stripped)
    return m.group(1) if m else stripped


def _decode_stderr(stderr: bytes | str | None) -> str:
    if stderr is None:
        return ""
    if isinstance(stderr, bytes):
        return stderr.decode("utf-8", errors="replace")
    return stderr


#: The declared engine-direct OCR transport's read timeout (no gateway on that path): mirrors
#: [ocr].llm_read_timeout_s. The gateway path derives its timeout instead (client_ceiling_s).
ENGINE_DIRECT_TIMEOUT_S = 1000.0


class _ChatOCRAdapter:
    """Shared OpenAI-compatible chat-completions transport for the two VLM-served
    candidates (qwen3-vl, dots).

    OI-560 (R-118-26 / R-135-6 / R-136-4 — "always use the LiteLLM gateway"): the DEFAULT target is the
    gateway (``KM_LLM_BASE_URL`` + bearer ``KM_LLM_API_KEY``, resolved through ``km.common.config``) under the
    stable alias, cache-busted (OI-57). Setting ``url_env`` (``KM_OCR_QWEN_URL`` / ``KM_OCR_DOTS_URL``) to an
    engine base is a DECLARED deviation (``transport`` reads ``engine-direct:<env>``) for a deployment that
    allows it — never the default. Before OI-560 the default was a hard-coded ``gpu-host.local`` engine port."""

    def __init__(self, name: str, model: str, url_env: str) -> None:
        self.info = AdapterInfo(name=name, kind="live", version=LIVE_OCR_VERSION)
        self._model = model
        explicit = os.environ.get(url_env)
        self._headers: dict[str, str] = {}
        if explicit:
            self._base = explicit.rstrip("/")
            self.transport = f"engine-direct:{url_env}"
        else:
            from km.common.config import load_config

            cfg = load_config()
            if not cfg.llm_base_url:
                raise ValueError(
                    f"{name}: no gateway (KM_LLM_BASE_URL unset) and no {url_env} override"
                )
            self._base = str(cfg.llm_base_url).rstrip("/")
            if cfg.llm_api_key:
                self._headers = {"Authorization": f"Bearer {cfg.llm_api_key}"}
            self.transport = "gateway"
        #: OI-487 lane Q2 (E16): page id -> failure CLASS for every page that came back "".
        self.failures: dict[str, str] = {}

    def _post_chat(self, prompt: str, image_path: Path) -> str:
        import httpx

        payload = {
            "model": self._model,
            "temperature": 0.1,
            "max_tokens": 8192,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": _b64_data_uri(image_path)}},
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }
        # OI-560: through the GATEWAY by default (cache-busted, OI-57 — a cached reply would
        # silently score the same page twice). It goes direct to the gateway, NOT through
        # km-dispatch's /acquire: a bake-off driver states its own client concurrency (OI-390).
        # On a declared engine-direct override (``transport`` = engine-direct:<env>) the
        # gateway's settings (its timeout, cancel_on_disconnect, routing) do NOT apply, and a
        # measurement taken there must never be cited as evidence about gateway behaviour or
        # production OCR latency.
        # Timeout (Fable r1 MINOR-1, OI-620's rule): on the GATEWAY path the client read timeout is
        # the gateway mirror + 100 (km.common.deadline.client_ceiling_s(), read per call), so the
        # gateway's own 408 ends a doomed generation before the client gives up — a fixed 1000 s
        # behind a 3700 s gateway would invert that. On the declared engine-direct path there is no
        # gateway: ENGINE_DIRECT_TIMEOUT_S (1000) mirrors [ocr].llm_read_timeout_s so a slow
        # full-page VLM transcription is measured rather than clipped by the harness.
        if self.transport == "gateway":
            payload["cache"] = {"no-cache": True}
            r = httpx.post(
                f"{self._base}/chat/completions",
                json=payload,
                timeout=client_ceiling_s(),
                headers=self._headers,
            )
        else:
            r = httpx.post(
                f"{self._base}/chat/completions", json=payload, timeout=ENGINE_DIRECT_TIMEOUT_S
            )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


#: OI-487 lane Q2 (E16): the failure classes a live OCR adapter records per page. Both still
#: return "" (the CER mean is unchanged, so closed bake-off readings stay comparable); the class
#: is REPORTED beside it (``score_ocr``'s ``ocr_page_failures_*``), never folded into CER alone.
OCR_FAILURE_TRANSPORT = "transport"
OCR_FAILURE_PARSE = "parse"


def _note_failure(adapter: object, page: OCRPage, cls: str, exc: Exception) -> str:
    failures = getattr(adapter, "failures", None)
    if isinstance(failures, dict):
        failures[page.id] = cls
    logger.warning("OCR page %s failed (%s): %s", page.id, cls, exc)
    return ""


class Qwen3VLOCRAdapter(_ChatOCRAdapter):
    def transcribe(self, page: OCRPage, image_path: Path) -> str:
        try:
            return normalize_ocr_markdown(self._post_chat(_MD_PROMPT, image_path))
        except Exception as exc:  # noqa: BLE001 - resilience: one bad page must not abort the run
            return _note_failure(self, page, OCR_FAILURE_TRANSPORT, exc)


class DotsOCRAdapter(_ChatOCRAdapter):
    def transcribe(self, page: OCRPage, image_path: Path) -> str:
        """The OCR bake-off's dots CANDIDATE: always the legacy table writer (``dots_json_to_markdown`` with no
        ``table_grid``), whatever ``[ocr].dots_structured_tables`` says — OI-433 r1 MINOR-7: a reference written without
        the grid's repeats would count the fill against the candidate, so any readout after an OI-433 switch-on must
        state that this arm is the legacy render, not the ingest dots route (``km.ingest.ocr.dots_route_render``)."""
        try:
            raw = self._post_chat(_DOTS_PROMPT, image_path)
        except Exception as exc:  # noqa: BLE001 - resilience: one bad page must not abort the run
            return _note_failure(self, page, OCR_FAILURE_TRANSPORT, exc)
        try:
            md = dots_json_to_markdown(_json.loads(_strip_json_fence(raw)))
            return normalize_ocr_markdown(md)
        except Exception as exc:  # noqa: BLE001 - a non-JSON / off-schema reply is a PARSE failure
            return _note_failure(self, page, OCR_FAILURE_PARSE, exc)


class MinerUOCRAdapter:
    """Shells out to the ``mineru`` client in vlm-http-client mode, bridging to
    a MinerU model server (gpu-node-4-hosted during the Wave-2 bake-off; unserved
    anywhere since the 2026-08-16 relocation — set ``KM_OCR_MINERU_URL`` to use).
    Not an HTTP-chat candidate, so it does not subclass ``_ChatOCRAdapter``."""

    def __init__(self) -> None:
        self.info = AdapterInfo(name="mineru", kind="live", version=LIVE_OCR_VERSION)
        self._url = os.environ.get("KM_OCR_MINERU_URL", "http://gpu-node-4:8007").rstrip("/")
        #: OI-487 lane Q2 (E16): page id -> failure class (see ``OCR_FAILURE_*``).
        self.failures: dict[str, str] = {}
        self._bin = os.environ.get("KM_MINERU_BIN", ".venv-ocr-bakeoff/bin/mineru")

    def _run_mineru(self, image_path: Path) -> str:
        with tempfile.TemporaryDirectory() as out:
            try:
                subprocess.run(
                    [
                        self._bin,
                        "-p",
                        str(image_path),
                        "-o",
                        out,
                        "-b",
                        "vlm-http-client",
                        "-u",
                        self._url,
                    ],
                    check=True,
                    capture_output=True,
                    timeout=600,
                    env={
                        **os.environ,
                        "MINERU_MODEL_SOURCE": "huggingface",
                        "OMP_NUM_THREADS": "4",
                    },
                )
            except subprocess.CalledProcessError as exc:
                stderr = _decode_stderr(exc.stderr)
                raise RuntimeError(f"mineru exited with status {exc.returncode}: {stderr}") from exc
            except subprocess.TimeoutExpired as exc:
                stderr = _decode_stderr(exc.stderr)
                raise RuntimeError(f"mineru timed out after {exc.timeout}s: {stderr}") from exc
            md = sorted(Path(out).rglob("*.md"))
            if not md:
                raise RuntimeError(f"mineru produced no .md output under {out}")
            return md[0].read_text(encoding="utf-8")

    def transcribe(self, page: OCRPage, image_path: Path) -> str:
        try:
            return normalize_ocr_markdown(self._run_mineru(image_path))
        except Exception as exc:  # noqa: BLE001 - resilience: one bad page must not abort the run
            return _note_failure(self, page, OCR_FAILURE_TRANSPORT, exc)


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------


def _make_stub_perfect(suite: str, gold: GoldSuite | None, corpus_root: Path | None) -> object:
    if suite == "extraction":
        return StubPerfectExtraction()
    if suite == "resolution":
        return StubPerfectResolution()
    if suite == "contradiction":
        return StubPerfectContradiction()
    if suite == "task":
        return StubPerfectTask()
    if suite == "ocr":
        return StubPerfectOCR()
    # suite == "retrieval" (guarded by the registry key)
    if corpus_root is None:
        raise ValueError("retrieval stub-perfect requires corpus_root (corpus manifest)")
    return StubPerfectRetrieval(corpus_root=corpus_root)


_REGISTRY: dict[tuple[str, str], object] = {
    (suite, "stub-perfect"): _make_stub_perfect
    for suite in ("ocr", "extraction", "resolution", "contradiction", "retrieval", "task")
}

# Live OCR bake-off candidates (Wave 2). Each factory ignores gold/corpus_root —
# live adapters never see gold labels (the runner applies strip_gold beforehand).
# OI-560: both default to the LiteLLM gateway under the stable alias (no engine host:port in code);
# KM_OCR_QWEN_URL / KM_OCR_DOTS_URL remain as DECLARED engine-direct overrides.
_REGISTRY[("ocr", "qwen3-vl")] = lambda s, g, c: Qwen3VLOCRAdapter(
    "qwen3-vl", "km-ocr", "KM_OCR_QWEN_URL"
)
_REGISTRY[("ocr", "dots")] = lambda s, g, c: DotsOCRAdapter(
    "dots", "km-ocr-dots", "KM_OCR_DOTS_URL"
)
_REGISTRY[("ocr", "mineru")] = lambda s, g, c: MinerUOCRAdapter()


def _make_live_retrieval(suite: str, gold, corpus_root) -> object:  # noqa: ARG001
    """Live retrieval adapter (Wave 3b Task 12, OI-3): real point path against
    KM_DATABASE_URL (the ingested km_e2e corpus). Lazy import — the module pulls
    in km.retrieval, which stub-only harness runs must not require."""
    from km.evalx.adapters_live_retrieval import LiveRetrievalAdapter

    if corpus_root is None:
        raise ValueError("retrieval live adapter requires corpus_root (gold source files)")
    # OI-341 R2: the pack's own manifest declares the offset frame; the adapter must read
    # it rather than assume "source", or a canonical-frame pack is re-located against
    # source files that cannot even be decoded (.mhtml/.pdf/scans).
    gold_frame = gold.manifest.gold_frame if gold is not None else "source"
    return LiveRetrievalAdapter(corpus_root=corpus_root, gold_frame=gold_frame)


_REGISTRY[("retrieval", "live")] = _make_live_retrieval


def _make_live_extraction(suite, gold, corpus_root) -> object:  # noqa: ARG001
    """Live extraction adapter (Wave 4 Task 14, OI-6): the deployed
    ``extract_chunks`` path against the LiteLLM gateway. Lazy import — the module
    pulls in km.claims, which stub-only harness runs must not require."""
    from km.evalx.adapters_live_claims import LiveExtractionClaimAdapter

    return LiveExtractionClaimAdapter()


def _make_live_resolution(suite, gold, corpus_root) -> object:  # noqa: ARG001
    """Live resolution adapter (Wave 4 Task 14): real ``resolve_entity`` in a
    rolled-back SAVEPOINT on the integration DB (KM_DATABASE_URL)."""
    from km.evalx.adapters_live_claims import LiveResolutionClaimAdapter

    return LiveResolutionClaimAdapter()


def _make_live_contradiction(suite, gold, corpus_root) -> object:  # noqa: ARG001
    """Live contradiction adapter (Wave 4 Task 14, OI-6): the engine's own
    per-pair classification helpers (AC-3 confusion matrix = real engine path)."""
    from km.evalx.adapters_live_claims import LiveContradictionClaimAdapter

    return LiveContradictionClaimAdapter()


_REGISTRY[("extraction", "live")] = _make_live_extraction
_REGISTRY[("resolution", "live")] = _make_live_resolution
_REGISTRY[("contradiction", "live")] = _make_live_contradiction


def get_adapter(
    suite: str,
    name: str,
    *,
    gold: GoldSuite | None = None,
    corpus_root: Path | None = None,
) -> object:
    """Look up and construct a registered adapter for a suite.

    Raises :class:`KeyError` for an unknown (suite, name) combination. Live
    adapters are registered by later waves; Wave 1 ships only ``stub-perfect``.
    """
    factory = _REGISTRY.get((suite, name))
    if factory is None:
        raise KeyError(f"no adapter {name!r} registered for suite {suite!r}")
    return factory(suite, gold, corpus_root)  # type: ignore[operator]
