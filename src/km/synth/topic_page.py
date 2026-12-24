"""Topic-page composer (Wave 5 Task 6; Design §6).

``render_topic_page`` mirrors the entity-page composer but drives the topic-specific
mechanical renderer (``render_topic_sections`` — one ``## <attribute>`` section per advisory
principle/finding cluster) instead of the properties table. It wraps a single LLM section-
prose block (``prompts/synth/topic-page-v3.md`` → ``km-generate``, temp 0) around the
deterministic mechanical sections and a ``# {entity_name}`` title:

    # <entity_name>

    <LLM section prose, every assertive sentence cited with [[c:...]]/[[claim:...]]>

    <render_topic_sections>      (mechanical, self-citing)

    <render_tensions>            (mechanical callouts, all non-dismissed)

    <render_provenance_footer>   (byte-stable, no wall-clock)

Like the entity composer this performs NO writes and NO lint (Task 7's ``prepare_regen``
lints the assembled markdown and re-generates once on failure). The advisory-promotion
primitive ``promote_topic_advisory`` lives in ``km.synth.project`` (it is a pure DB write,
grouped with the other projection-layer reads/writes; imported here for re-export).
"""

from __future__ import annotations

import html
import re
from functools import lru_cache, partial
from typing import TYPE_CHECKING

from km.common.config import REPO_ROOT, generate_model
from km.common.llm import is_context_overflow_400, thinking_kwargs
from km.synth.cite_ids import expand_cite_ids, page_cite_id_map
from km.synth.entity_page import admit_claims_within_budget  # shared OI-92 claims arm (fix 2)
from km.synth.project import (
    overview_input,
    promote_topic_advisory,  # re-export (Task 6 API surface)
)
from km.synth.render import (
    POLARITY_RULE,
    any_negating,
    model_value,
    negating_quote,
    render_provenance_footer,
    render_tensions,
    render_topic_sections,
    select_overview_context,
)
from km.synth.types import RenderResult

if TYPE_CHECKING:  # pragma: no cover
    from km.common.config import Config
    from km.common.llm import LLMClient
    from km.synth.cite_ids import CiteIdMap
    from km.synth.types import ClusterView, PageInput, TensionView, UnclusteredClaimView

__all__ = ["render_topic_page", "promote_topic_advisory"]

_PROMPT_PATH = REPO_ROOT / "prompts" / "synth" / "topic-page-v4.md"

#: FR-R1 / Global 10 — page prose in the page (majority claim) language.
_LANGUAGE_INSTRUCTION = {
    "ru": "Write the page in Russian.",
    "en": "Write the page in English.",
    "zh": "Write the page in Chinese.",  # E9 B1 (Simplified); the instruction stays English
    # OI-1039 (D-608 (4), R-143-39; Farsi review F16): the entity page's fa row, in this map's
    # wording. NEEDS NATIVE CHECK (fa).
    "fa": (
        "Write the page in Persian (\u0641\u0627\u0631\u0633\u06cc). Use Persian \u06cc/\u06a9 "
        "and the half-space: write Persian kaf \u06a9 "
        "(U+06A9) and Persian yeh \u06cc (U+06CC), never Arabic \u0643 (U+0643) or \u064a "
        "(U+064A), names and transliterations included, except inside quotations. Write every "
        "citation marker exactly as supplied, with ASCII digits, as [[c:3]]."
    ),
}
_LANGUAGE_INSTRUCTION_FALLBACK = "Write the page in the concept's majority claim language."

#: A supplied field (concept name, description, value) derives from ingested content — an
#: embedded ``<cluster ...>``/``<claim ...>`` tag could forge/close a block boundary in the
#: model-facing prompt (prompt-injection surface); break the tag name (mirrors the
#: composer/extractor).
_CLUSTER_TAG_RE = re.compile(r"<(/?)(clusters?|claims?)", re.IGNORECASE)


@lru_cache(maxsize=1)
def _system_prompt() -> str:
    """The topic-page system prompt, with the leading ``SYSTEM`` label line stripped."""
    raw = _PROMPT_PATH.read_text(encoding="utf-8").strip()
    first, _, rest = raw.partition("\n")
    return rest.strip() if first.strip() == "SYSTEM" else raw


def _neutralize(value: object) -> str:
    return _CLUSTER_TAG_RE.sub(r"<\1\\\2", str(value))


def _attr(value: object) -> str:
    return html.escape(_neutralize(value), quote=True)


def _polarity_attrs(view: ClusterView | UnclusteredClaimView, negates: bool) -> str:
    """N2 (s147-n2): `` polarity="negates"`` on a negating fact's line, with the source's own words (OI-1289); nothing on
    an affirming one (byte-identical)."""
    quote = negating_quote(view)
    return (' polarity="negates"' if negates else "") + (
        f' quote="{_attr(quote)}"' if quote else ""
    )


def _cluster_line(c: ClusterView, cite_ids: CiteIdMap) -> str:
    """A citable ``<cluster>`` line under its SHORT cite id (OI-96 — never the raw UUID). N2: a negating fact carries
    ``polarity="negates"`` and its verbatim pre-strip value (:func:`km.synth.render.model_value`)."""
    value, negates = model_value(c)
    return (
        f'  <cluster id="{cite_ids.cluster_short(c.cluster_id)}"'
        f' attribute="{_attr(c.attribute_name)}"'
        f"{' advisory="true"' if c.advisory else ''}{_polarity_attrs(c, negates)}>"
        f"{_neutralize(value)}</cluster>"
    )


def _tension_line(t: TensionView) -> str:
    return f'  <tension type="{_attr(t.ttype)}">{_neutralize(t.engine_rationale)}</tension>'


def _render_clusters(clusters: tuple[ClusterView, ...], cite_ids: CiteIdMap) -> str:
    """The supported principle/finding clusters, each with its citable SHORT cite id."""
    if not clusters:
        return "<clusters>(none)</clusters>"
    rows = "\n".join(_cluster_line(c, cite_ids) for c in clusters)
    return f"<clusters>\n{rows}\n</clusters>"


def _render_tensions_block(tensions: tuple[TensionView, ...]) -> str:
    live = [t for t in tensions if not t.dismissed_spurious]
    if not live:
        return "<tensions>(none)</tensions>"
    rows = "\n".join(_tension_line(t) for t in live)
    return f"<tensions>\n{rows}\n</tensions>"


def _claim_line(cl: UnclusteredClaimView, cite_ids: CiteIdMap) -> str:
    """A text/unclustered claim as a citable ``<claim>`` line (session-11 fix 2 parity).

    OI-96: supplied under its SHORT cite id, never the 64-char sha256 claim_id. N2: as :func:`_cluster_line`.
    """
    value, negates = model_value(cl)
    return (
        f'  <claim id="{cite_ids.claim_short(cl.claim_id)}"'
        f' attribute="{_attr(cl.attribute_name)}"{_polarity_attrs(cl, negates)}>'
        f"{_neutralize(value)}</claim>"
    )


def _render_claims_block(claims: tuple[UnclusteredClaimView, ...], cite_ids: CiteIdMap) -> str:
    if not claims:
        return "<claims>(none)</claims>"
    rows = "\n".join(_claim_line(cl, cite_ids) for cl in claims)
    return f"<claims>\n{rows}\n</claims>"


def _render_user_message(
    page_input: PageInput,
    cite_ids: CiteIdMap,
    *,
    clusters: tuple[ClusterView, ...],
    tensions: tuple[TensionView, ...],
    claims: tuple[UnclusteredClaimView, ...] = (),
) -> str:
    """Build the topic model prompt. ``clusters``/``tensions``/``claims`` are the Layer-1
    budgeted subset (OI-92); the mechanical sections rendered by the caller still project the
    FULL sets. OI-96: facts carry SHORT cite ids — no raw cluster_id/claim_id reaches the
    model; ``_generate_prose`` expands the answer's tokens back to real ids."""
    instruction = _LANGUAGE_INSTRUCTION.get(page_input.language, _LANGUAGE_INSTRUCTION_FALLBACK)
    parts = [
        f"<concept>{_neutralize(page_input.entity_name)}</concept>",
        f"<description>{_neutralize(page_input.description or '')}</description>",
        # N2 (s147-n2): the polarity rule, only on a page that carries a negating fact (decided on the FULL page, so
        # the budget's base overhead counts it): every other page's message is byte-identical.
        *((POLARITY_RULE,) if any_negating(page_input) else ()),
        _render_clusters(clusters, cite_ids),
        _render_claims_block(claims, cite_ids),
        _render_tensions_block(tensions),
        instruction,
    ]
    return "\n\n".join(parts)


def _generate_prose(
    llm: LLMClient, cfg: Config, page_input: PageInput
) -> tuple[str, tuple[int, int] | None, bool]:
    """Generate the bounded topic section prose. Returns ``(prose, capped, overflow)``.

    Same two-layer contract as the entity composer (OI-92): Layer 1 bounds the prompt to the
    highest-authority facts that fit ``min(quality_cap, window_ceiling)``; Layer 2 catches ONLY
    a body-matched context-overflow 400 → empty prose + ``overflow=True`` (caller does NOT
    publish). Topic pages have no relations block, so the relations arm is empty; the
    text/unclustered claims arm (session-11 fix 2) joins at lowest priority, mirroring the
    entity composer.
    """
    synth = cfg.toml.get("synth", {})
    max_tokens = int(synth.get("overview_max_tokens", 900))
    system_prompt = _system_prompt()
    live_tensions = tuple(t for t in page_input.tensions if not t.dismissed_spurious)
    # OI-96: numbering covers the WHOLE page, never just the budgeted subset (the budget is
    # computed FROM the rendered line lengths, so it must not feed back into the short ids).
    cite_ids = page_cite_id_map(page_input)
    cluster_line = partial(_cluster_line, cite_ids=cite_ids)
    claim_line = partial(_claim_line, cite_ids=cite_ids)
    base_overhead = _render_user_message(page_input, cite_ids, clusters=(), tensions=(), claims=())
    budget = select_overview_context(
        clusters=page_input.clusters,
        relations=(),
        tensions=live_tensions,
        cluster_line=cluster_line,
        relation_line=lambda _r: "",
        tension_line=_tension_line,
        base_overhead=base_overhead,
        system_prompt=system_prompt,
        cfg_synth=synth,
    )
    claims = admit_claims_within_budget(
        page_input.unclustered_claims,
        budget,
        claim_line=claim_line,
        fact_lines=(
            (budget.clusters, cluster_line),
            (budget.tensions, _tension_line),
        ),
        base_overhead=base_overhead,
        system_prompt=system_prompt,
        cfg_synth=synth,
    )
    shown = budget.shown + len(claims)
    total = budget.total + len(page_input.unclustered_claims)
    capped = (shown, total) if shown < total else None
    messages = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": _render_user_message(
                page_input,
                cite_ids,
                clusters=budget.clusters,
                tensions=budget.tensions,
                claims=claims,
            ),
        },
    ]
    try:
        prose = llm.generate(
            messages,
            model=generate_model(cfg),
            max_tokens=max_tokens,
            temperature=0.0,
            # Owner ruling 2026-09-14: explicit OFF, for the same reasons as the entity-page
            # overview (its twin) — a reasoning-ON candidate whose flip is a behavioural delta
            # owing a D-IMPL-191 demonstration, and whose per-regen volume makes the cost the
            # binding consideration. See km.common.llm.thinking_kwargs.
            extra_body=thinking_kwargs(False),
        ).strip()
    except Exception as exc:  # noqa: BLE001 — narrowed immediately by the body-matched guard
        if is_context_overflow_400(exc):
            return "", capped, True
        raise
    # OI-96: expand the short cite ids back to real ids BEFORE assembly, restricted to the facts
    # this call supplied. Topic tensions carry no pole ids, so only clusters/claims are
    # expandable; anything else stays verbatim for the citation lint to reject.
    supplied = cite_ids.supplying(
        cluster_ids=[c.cluster_id for c in budget.clusters],
        claim_ids=[cl.claim_id for cl in claims],
    )
    return expand_cite_ids(prose, supplied), capped, False


def render_topic_page(llm: LLMClient, cfg: Config, page_input: PageInput) -> RenderResult:
    """Assemble a topic page: LLM section prose + mechanical sections under a title.

    The LLM writes ONLY the synthesized section prose (temp 0, ``[synth].overview_max_tokens``
    budget), grounded in the Layer-1 budgeted advisory clusters; every mechanical section is
    rendered deterministically from the FULL ``page_input`` (NO LLM). NO writes, NO lint (Task 7
    lints). Returns a :class:`RenderResult` carrying the markdown + overflow/cap signals.

    Session-11 fix 1: when the projection yields NO resolvable cite id (no clusters, no
    tensions, no citable claims — the T mode: empty reference-plane projections), the model
    call is SKIPPED — demanding cited prose with nothing legal to cite guaranteed a lint
    failure by construction.
    """
    # W1-7 / OI-1132 S8 (b), (c): the prose is composed from the view without the rows a recovered fact leads, and called
    # only when that view holds something to cite (km.synth.project.overview_input; no such row: today's test)
    view = overview_input(page_input)
    if view is None:
        prose, cap, overflow = "", None, False
    else:
        prose, cap, overflow = _generate_prose(llm, cfg, view)
    sections = [
        f"# {page_input.entity_name}",
        prose,
        render_topic_sections(page_input),
        render_tensions(page_input),
        render_provenance_footer(page_input, overview_cap=cap),
    ]
    return RenderResult.of(sections, overview_at=1, overview_overflow=overflow, capped=cap)
