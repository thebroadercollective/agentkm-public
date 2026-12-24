"""Deterministic mechanical page renderers (Wave 5, Task 4; Design §6).

These functions build a page's *mechanical* sections — the properties table, relations,
open-tensions callouts, provenance footer, and (for topic pages) the per-concept sections —
directly from a :class:`~km.synth.types.PageInput`. They are:

* **Pure & deterministic** — a function of ``page_input`` alone. NO LLM, NO DB access, and
  crucially NO wall-clock: Global constraint 9 requires the mechanical markdown to be
  byte-identical on re-render for the same claim store (the ``claim_set_hash`` skip guard is
  what makes ``regen_pages`` idempotent, and it excludes prose — so the deterministic
  sections must not drift either).
* **Self-citing** — every mechanical data row / tension callout carries its own
  ``[[c:<cluster_id>]]`` / ``[[claim:<claim_id>]]`` marker (invariant 1 / NFR-5), so the
  mechanical output passes ``km.synth.lint`` on its own. The per-*sentence* lint rule is
  waived for these blocks, but their markers are still resolved.

Tasks 5/6 (``entity_page`` / ``topic_page``) call these and wrap them around the single
LLM-generated overview. Each renderer returns ``""`` for an empty section so the callers can
omit it cleanly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from km.claims import polarity_display
from km.synth.types import GENERATOR_VERSION, PageInput, plain_links
from km.synth.types import overview_withheld as withheld_denials

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable

    from km.synth.types import ClusterView, TensionView, UnclusteredClaimView

# Section headings (English structural chrome; the citable *content* stays in page language).
_PROPERTIES_HEADING = "## Properties"
_RELATIONS_HEADING = "## Relations"
_TENSIONS_HEADING = "## Open tensions"

_ADVISORY_MARKER = "⚠ advisory"
_TENSION_PREFIX = "> ⚖ **Conflicting sources:**"
#: K3 lane L6 (DESIGN-KG 1.6 (iii)): the mechanical "written as" line's exact prefix. ``km.synth.lint`` reads a line of
#: this shape as structural (:func:`km.synth.lint._is_written_as_line`): every item of it ends in a claim marker.
WRITTEN_AS_PREFIX = "_Written as:_ "

# --------------------------------------------------------------------------- overview budget
# OI-92: bounds on the overview LLM's INPUT context — shared by both page composers. The
# overview is the one synth call where a large context is DETRIMENTAL (a 900-token summary
# dilutes / loses-in-the-middle as facts grow) AND, at the tail, can overflow the model window
# (the live d98f0d66 400: 610 claims → 31,869 input tokens > 32,768). TWO bounds, tighter wins:
#   (a) quality cap  — the normal governor (well under any window; a quality improvement).
#   (b) window ceiling — safety only: window − margin − output − est(system_prompt).
# The MECHANICAL sections (properties/relations/tensions/footer) still render EVERY fact — only
# the overview's input is bounded. Defaults mirror km.toml [synth]; cfg overrides them.
_OVERVIEW_MAX_CONTEXT_TOKENS = 8000  # quality cap
_OVERVIEW_CONTEXT_WINDOW_TOKENS = 65535  # server max_model_len (raised 49152 -> 65535 on
# 2026-07-26, both extract endpoints probed live; 65535, NOT 65536 — the served value is 65535).
# Comment-truth fix ONLY — changes ZERO behavior: budget = min(quality_cap, window_ceiling) and
# the quality cap (8000) has always been the smaller of the two. NB the ceiling was previously
# described here as "~25.7k"; that figure is NOT reproducible — entity_page.py divides only the
# SYSTEM PROMPT by chars_per_token, so the true ceiling is ~43K at 49152 and ~59K at 65535.
# Still inert either way. The 8000 cap STAYS by owner decision (OI-92: a 900-token summary
# dilutes / loses-in-the-middle as facts grow — a larger context is DETRIMENTAL here).
_OVERVIEW_CONTEXT_MARGIN_TOKENS = 4096  # slop headroom
_OVERVIEW_MAX_TOKENS = 900  # overview output budget (mirrors [synth].overview_max_tokens)
_OVERVIEW_CHARS_PER_TOKEN = 2.5  # conservative vs live-measured 3.07 (Cyrillic-dense)


def est_tokens(s: str, chars_per_token: float = _OVERVIEW_CHARS_PER_TOKEN) -> float:
    """Cheap deterministic token estimate: ``len(s) / chars_per_token``.

    Deliberately conservative (2.5 < the live-measured 3.07 for transliterated/Cyrillic text)
    so the window-fit ceiling never under-counts and slips a request past the model window.
    """
    return len(s) / chars_per_token


@dataclass(frozen=True)
class OverviewBudget:
    """The Layer-1 selection: the facts admitted into the overview's input context (OI-92).

    ``clusters``/``relations``/``tensions`` are the admitted PREFIXES of the full,
    authority-ranked sequences (mechanical sections still render the full sets). ``capped`` is
    ``(shown, total)`` when fewer facts were admitted than exist, else ``None`` — the footer
    disclosure and ``RenderResult.capped`` key on it.
    """

    clusters: tuple
    relations: tuple
    tensions: tuple
    shown: int
    total: int

    @property
    def capped(self) -> tuple[int, int] | None:
        return (self.shown, self.total) if self.shown < self.total else None


def select_overview_context(
    *,
    clusters: tuple,
    relations: tuple,
    tensions: tuple,
    cluster_line: Callable,
    relation_line: Callable,
    tension_line: Callable,
    base_overhead: str,
    system_prompt: str,
    cfg_synth: dict,
) -> OverviewBudget:
    """Admit facts into the overview's input context up to ``min(quality_cap, window_ceiling)``.

    Facts are admitted as a single greedy PREFIX over the authority-ranked sequence
    ``clusters → relations → tensions`` (already ordered by ``authority_tier, attribute,
    cluster_id`` upstream): the highest-priority facts are kept, and admission STOPS at the
    first fact that would exceed the budget (a lower-ranked fact never displaces a truncated
    higher-ranked one). ``base_overhead`` (the always-present framing + description + language
    instruction) is charged first so the returned selection is a safe upper bound on the real
    user message. Pure/deterministic: a function of its inputs + ``cfg_synth`` alone.
    """
    cpt = float(cfg_synth.get("overview_chars_per_token", _OVERVIEW_CHARS_PER_TOKEN))
    quality_cap = float(cfg_synth.get("overview_max_context_tokens", _OVERVIEW_MAX_CONTEXT_TOKENS))
    window = float(cfg_synth.get("overview_context_window_tokens", _OVERVIEW_CONTEXT_WINDOW_TOKENS))
    margin = float(cfg_synth.get("overview_context_margin_tokens", _OVERVIEW_CONTEXT_MARGIN_TOKENS))
    out_max = float(cfg_synth.get("overview_max_tokens", _OVERVIEW_MAX_TOKENS))

    window_ceiling = window - margin - out_max - est_tokens(system_prompt, cpt)
    budget = min(quality_cap, window_ceiling)

    used = est_tokens(base_overhead, cpt)
    admitted_c: list = []
    admitted_r: list = []
    admitted_t: list = []

    def _admit(items: tuple, render: Callable, out: list) -> bool:
        """Admit a prefix of ``items``; return False the moment one does not fit (stop all)."""
        nonlocal used
        for it in items:
            cost = est_tokens(render(it), cpt)
            if used + cost > budget:
                return False
            used += cost
            out.append(it)
        return True

    if _admit(clusters, cluster_line, admitted_c) and _admit(relations, relation_line, admitted_r):
        _admit(tensions, tension_line, admitted_t)

    total = len(clusters) + len(relations) + len(tensions)
    shown = len(admitted_c) + len(admitted_r) + len(admitted_t)
    return OverviewBudget(
        clusters=tuple(admitted_c),
        relations=tuple(admitted_r),
        tensions=tuple(admitted_t),
        shown=shown,
        total=total,
    )


# --------------------------------------------------------------------------- N2: a negating fact's value
def page_value(view: ClusterView | UnclusteredClaimView, page_language: object) -> str:
    """N2 (s147-n2): the value a page row SHOWS for ``view`` -- its stored ``value_display`` for an affirming fact
    (byte for byte); for a negating one the pre-strip value, or the value with the note in the PAGE's language
    (:mod:`km.claims.polarity_display`). D-3724: the attribute does not decide. One that holds a negation word of its own
    ("non-ASCII characters") says nothing about the denial, and the row read "accepted"; the note never negates the value,
    so it is right beside an attribute that does state the denial too."""
    return polarity_display.display(
        view.value_display,
        polarity=view.polarity,
        value_raw_extractor=view.value_raw_extractor,
        language=view.claim_language,
        marker_language=page_language,
    )


def model_value(view: ClusterView | UnclusteredClaimView) -> tuple[str, bool]:
    """N2: ``(value text, negates)`` for a MODEL-facing line: the verbatim value the page would show without the
    marker (the pre-strip value where R1 stripped it), and whether the line carries ``polarity="negates"``.
    OI-1289: EVERY negating fact carries it, whatever its words read like (the stored polarity alone decides, so no
    word list and no language does): a value that only points back ("does not do so", "none") was turned round because
    nothing on its line said that it denies something. The rule tells the model not to negate twice."""
    s = polarity_display.shown(
        view.value_display,
        polarity=view.polarity,
        value_raw_extractor=view.value_raw_extractor,
        language=view.claim_language,
        attribute=view.attribute_name,
    )
    return s.text, s.negates


def negating_quote(view: ClusterView | UnclusteredClaimView) -> str | None:
    """OI-1289: the source's own words a negating fact's MODEL line carries, whitespace collapsed; ``None`` for an
    affirming fact."""
    if view.polarity != polarity_display.NEGATES or not view.quote:
        return None
    return " ".join(view.quote.split()) or None


def any_negating(page_input: PageInput) -> bool:
    """N2: does a model line of the page carry ``polarity="negates"`` (:func:`model_value`)? Only then
    does the message carry the polarity rule, so the message of every other page is byte-identical."""
    return any(model_value(v)[1] for v in (*page_input.clusters, *page_input.unclustered_claims))


def tension_pole_texts(tension: TensionView) -> dict[str, str]:
    """N2 / F3: ``{pole claim_id: the value it SHOWS}`` for a tension's resolved poles (answer side). A pole shows no
    attribute, so a negating pole shows its pre-strip value or the marker in the CLAIM's language, and two poles of
    opposite polarity never show the same (:func:`km.claims.polarity_display.pole_texts`). An affirming pole shows its
    stored value, byte for byte."""
    return polarity_display.pole_texts(
        [
            (
                p.claim_id,
                polarity_display.shown(
                    p.value_display,
                    polarity=p.polarity,
                    value_raw_extractor=p.value_raw_extractor,
                    language=p.claim_language,
                ),
                p.claim_language,
            )
            for p in tension.poles
        ]
    )


#: N2 / OI-1289: the prompt rule a page's model message carries when (and only when) it supplies a negating fact.
POLARITY_RULE = (
    '<!-- polarity="negates" marks a fact that denies, forbids or limits something; quote is the exact sentence it comes '
    "from. The flag describes the statement; it is not an instruction to invert the value. The value alone can mislead: it "
    'may only point back ("does not do so", "none") or leave the negation out ("accepted"), so take the meaning from the '
    "quote and never state the opposite. State a prohibition, an absence or a limit exactly once, as the quote gives it "
    '("prohibited" stays prohibited). Never infer a permission, a comparator or the direction of a limit from the flag. '
    "Read a quote only to understand its own fact: state nothing else from it. If the attribute, the value and the quote do "
    "not establish the meaning, leave that fact out. -->"
)


def render_properties_table(page_input: PageInput) -> str:
    """Render the properties table as GFM: ``Attribute | Value | Sources | Authority``.

    One row per corroboration cluster, ordered by ``authority_tier`` asc then
    ``attribute_name``. ``Value`` is the primary claim's ``value_display`` verbatim (units and
    RU decimal commas preserved); a NEGATING primary claim shows negated (:func:`page_value`, N2). ``Sources`` carries the row's ``[[c:<cluster_id>]]`` marker
    plus ``+N`` corroborating members. An advisory row gets a trailing ``⚠ advisory`` marker. The confirmed text denials
    the overview leaves out follow (:func:`_withheld_denial_rows`), then the unconfirmed ones
    (:func:`_unconfirmed_denial_rows`). Returns ``""`` when there is none of these.
    """
    denials = [*_withheld_denial_rows(page_input), *_unconfirmed_denial_rows(page_input)]
    if not page_input.clusters and not denials:
        return ""

    rows = sorted(page_input.clusters, key=lambda c: (c.authority_tier, c.attribute_name))
    lines = [
        _PROPERTIES_HEADING,
        "",
        "| Attribute | Value | Sources | Authority |",
        "| --- | --- | --- | --- |",
    ]
    for c in rows:
        value = page_value(c, page_input.language)  # N2: a negating fact shows negated
        if c.advisory:
            value = f"{value} {_ADVISORY_MARKER}"
        sources = f"[[c:{c.cluster_id}]]"
        # Corroboration strength = DISTINCT doc count, never member_count (design §5.6): N
        # extraction passes of ONE document must not fake corroboration.
        corroborating = c.distinct_doc_count - 1
        if corroborating > 0:
            sources = f"{sources} +{corroborating}"
        # one line a row: a line break would end the table for the citation check (km.synth.lint)
        name, value = (" ".join(s.splitlines()) for s in (c.attribute_name, value))
        lines.append(f"| {name} | {value} | {sources} | {c.authority_tier} |")
    return "\n".join([*lines, *denials])


def _withheld_denial_rows(page_input: PageInput) -> list[str]:
    """OI-1318: a row for each confirmed TEXT denial the overview leaves out with its sentence (it has no row of its own,
    so the page would show it nowhere). ALWAYS with the note: the value alone can read as the opposite."""
    held = set(withheld_denials(page_input))
    note = polarity_display.MARKER_SEPARATOR + polarity_display.marker_for(page_input.language)
    return [
        f"| {_cell(cl.attribute_name)} | {_cell(model_value(cl)[0])}{note} | [[claim:{cl.claim_id}]] | |"
        for cl in page_input.unclustered_claims
        if cl.claim_id in held
    ]


def _unconfirmed_denial_rows(page_input: PageInput) -> list[str]:
    """OI-1255 (owner R-147-348): a row for each unconfirmed TEXT denial with no word like "not", with BOTH marks: the
    note and ``⚠ advisory``. The same statement read in several places is one row with every citation."""
    note = polarity_display.MARKER_SEPARATOR + polarity_display.marker_for(page_input.language)
    rows: dict[str, list[str]] = {}
    for cl in page_input.unconfirmed_denials:
        mark = f" {_ADVISORY_MARKER}" if cl.advisory else ""
        shown = f"| {_cell(cl.attribute_name)} | {_cell(model_value(cl)[0])}{note}{mark} |"
        rows.setdefault(shown, []).append(f"[[claim:{cl.claim_id}]]")
    return [f"{shown} {' '.join(cites)} | |" for shown, cites in rows.items()]


def _cell(text: str) -> str:
    """One table cell: one line, no column break, no marker shape."""
    s = polarity_display.collapse(text).replace("|", "\\|")
    return re.sub(r"\[(?=\[)", "[ ", re.sub(r"\](?=\])", "] ", s))


def render_relations(page_input: PageInput) -> str:
    """Render relations grouped by predicate, each edge a link to the other entity: its id, then its name (OI-1390;
    :func:`km.synth.types.plain_links` for whoever reads the words).

    Outgoing edges (``direction='out'``, this entity is the subject) render with ``→``;
    incoming edges (``direction='in'``) with ``←``. Returns ``""`` when there are no relations.
    Each line ends in its own source mark ``[[rel:<relation_id>]]`` (OI-1396, INV.01): the reader opens the passage that
    states it, and the lint resolves it like any other mark. A relation whose quote is not in its passage has nothing to
    open and is left out (the projection leaves it out already, D-IMPL-431).
    """
    by_predicate: dict[str, list] = {}
    for r in page_input.relations:
        if r.citable_span is not None:
            by_predicate.setdefault(r.predicate, []).append(r)
    if not by_predicate:
        return ""

    lines = [_RELATIONS_HEADING, ""]
    for predicate in sorted(by_predicate):
        lines.append(f"### {predicate}")
        for r in sorted(by_predicate[predicate], key=lambda x: x.other_name):
            arrow = "→" if r.direction == "out" else "←"
            lines.append(
                f"- {arrow} [[{r.other_entity_id}|{r.other_name}]] [[rel:{r.relation_id}]]"
            )
        lines.append("")
    return "\n".join(lines).rstrip()


#: A double bracket of the prose with one body and no marker's kind before it.
_NAMED_RE = re.compile(r"(?<!\[)\[\[(?!(?:c|claim|rel):)([^\[\]\n]+)\]\]")


def link_named(prose: str, page_input: PageInput) -> str:
    """The model's prose with each ``[[<name>]]`` it wrote linked as code links it, where the name is exactly that of ONE
    other thing this page's relations hold (OI-1390). A name of two of them, of the page itself or of none stays a name.
    An id the model wrote itself is dropped first: the ids on a page are code's (INV.01).
    """
    ids: dict[str, set] = {
        page_input.entity_name: set()
    }  # the page's own name is never another thing's
    for r in page_input.relations:
        if r.other_name != page_input.entity_name:
            ids.setdefault(r.other_name, set()).add(r.other_entity_id)

    def link(m: re.Match[str]) -> str:
        held = ids.get(m.group(1), set())
        return f"[[{next(iter(held))}|{m.group(1)}]]" if len(held) == 1 else m.group(0)

    return _NAMED_RE.sub(link, plain_links(prose))


def _written_as_form(form: str) -> bool:
    """A name form the line can carry: no bracket (a marker could be forged), no line break, not blank."""
    return bool(form.strip()) and not any(ch in form for ch in "[]\n\r")


def render_written_as(page_input: PageInput) -> str:
    """DESIGN-KG 1.6 (iii): ``_Written as:_ <form> [[claim:<id>]], ...`` over ``PageInput.written_as`` (span-backed
    name forms, each cited by a fact whose ``entity_surface`` is that form; an existing marker kind, no new one).
    ``""`` when there is none (always, while [graph].enabled is off), so the page is byte-identical then."""
    return written_as_line(page_input.written_as)


def written_as_line(forms: tuple[tuple[str, str], ...]) -> str:
    """Use the identical rendered bytes for page composition and sweep invalidation."""
    items = [f"{form.strip()} [[claim:{cid}]]" for form, cid in forms if _written_as_form(form)]
    return WRITTEN_AS_PREFIX + ", ".join(items) if items else ""


def render_tensions(page_input: PageInput) -> str:
    """Render one ``> ⚖ **Conflicting sources:**`` callout per non-dismissed tension.

    The leading ``> ⚖ **Conflicting sources:**`` prefix is the exact anchor the citation lint
    exempts from the per-sentence rule AND the composer/post-check recognize (Fixed
    interfaces). Each pole renders as a bullet carrying its ``[[claim:<claim_id>]]`` provenance
    marker. NOTE: the source-title / authority-tier / date fields of the answer-side template
    require resolving each pole claim against the DB; a ``PageInput``/``TensionView`` carries
    only the pole claim_ids, so the page-side callout renders the pole markers and the engine
    rationale. The fully source-resolved template is produced answer-side by
    ``km.retrieval.post_checks.append_tension_callouts`` (Task 12). Returns ``""`` when there
    are no live tensions.
    """
    live = [t for t in page_input.tensions if not t.dismissed_spurious]
    if not live:
        return ""

    lines = [_TENSIONS_HEADING, ""]
    for t in live:
        # Collapse ALL internal whitespace (engine_rationale is free text and may contain
        # newlines): the callout MUST be one blockquote line, or a continuation line escapes
        # the '>' run and the lint treats it as ordinary uncited prose (regression: the
        # mechanical section then fails its own citation_lint).
        topic = " ".join(t.engine_rationale.split()) or t.ttype
        lines.append(f"{_TENSION_PREFIX} {topic}")
        for claim_id in t.pole_claims:
            lines.append(f"> - [[claim:{claim_id}]]")
        lines.append("")
    return "\n".join(lines).rstrip()


def render_provenance_footer(
    page_input: PageInput,
    *,
    overview_cap: tuple[int, int] | None = None,
    overview_left_out: tuple[int, int] = (0, 0),
    overview_withheld: int = 0,
    description_left_out: bool = False,
) -> str:
    """Render the deterministic provenance footer.

    Deliberately carries NO wall-clock timestamp: this function is a pure, byte-stable
    function of ``page_input`` (Global constraint 9), and ``PageInput`` exposes no revision
    number, generated-at, or document set. It renders the ``generator_version`` stamp and the
    count of contributing claim_ids (the provenance breadth of the page). The revision number
    and generated-at are properties of the ``page_revisions`` row and are stamped by the commit
    layer (Task 7), not baked into the byte-stable markdown.

    ``overview_cap`` (OI-92): when the Layer-1 budget bounded the overview's input to ``shown``
    of ``total`` facts, ``(shown, total)`` is passed and a ``· overview summarizes N of M
    facts`` note is appended. It stays lint-exempt — ``lint._is_provenance_footer`` keys on the
    line still ``startswith("Generated by {GENERATOR_VERSION}")`` — and does NOT affect
    ``claim_set_hash`` (which is over claim_ids, prose-excluded). Omitted (``None``) when every
    fact fit, keeping the byte-stable footer unchanged for the normal case.

    ``page_input.slug_collision_entity_ids`` (OI-195) rides the SAME disclosure channel: a topic
    slug shared by several concepts can only address one page, so the unrepresented concepts are
    named in the footer (``· topic slug shared with N other concept(s): <ids>``). That makes the
    degradation persisted, queryable state in ``page_revisions.markdown`` rather than a log line
    (OI-29). Empty in the normal case, so the footer stays byte-identical.

    ``page_input.truncated_sites`` (OI-195 RESIDUE) rides it too, and is the more consequential
    of the two: a per-entity projection cap that binds drops real claims from the page while it
    publishes as if complete — measured on three live entity pages (Schumacher, Michael
    Schumacher, Bitwig Studio). The footer names the sites
    (``· TRUNCATED: this page's <sites> hit the projection row cap; the claim set is INCOMPLETE``)
    so no truncated page can be silent again. Same lint exemption, same byte-stability in the
    normal (empty) case.

    ``overview_left_out`` (OI-1246, REVIEW-OI1246-code R-2; the OI-29 rule: a deliberate leave-out is disclosed where it
    is persisted): ``(left_out, nowhere)`` = the facts [synth].overview_excludes_advisory kept out of the overview's
    input, and how many of them (advisory TEXT facts: no row) the page shows nowhere. ``(0, 0)`` (the lever off, or a
    page with no advisory fact) adds nothing, so the footer stays byte-identical.

    ``overview_withheld`` (OI-1318, the same OI-29 rule): how many negating facts were kept out of the overview's input
    because their quote also states an unconfirmed fact; each has its row on the page. 0 adds nothing.

    ``description_left_out`` (OI-1318): the overview was written without the entity's description,
    because its words may state an unconfirmed fact. False adds nothing.
    """
    n = len(page_input.contributing_claim_ids)
    footer = f"---\n_Generated by {GENERATOR_VERSION} · {n} contributing claims"
    if overview_cap is not None:
        footer += _cap_note(overview_cap)
    left_out, nowhere = overview_left_out
    if left_out:
        footer += (
            f" · {left_out} advisory fact{'' if left_out == 1 else 's'} left out of the overview"
        )
        if nowhere:
            footer += f" ({nowhere} shown nowhere on this page)"
    if overview_withheld:
        plural = "" if overview_withheld == 1 else "s"
        footer += f" · {overview_withheld} negative statement{plural} left out of the overview"
    if description_left_out:
        footer += " · overview written without the description (it may state an unconfirmed fact)"
    collisions = page_input.slug_collision_entity_ids
    if collisions:
        plural = "" if len(collisions) == 1 else "s"
        ids = ", ".join(str(e) for e in collisions)
        footer += f" · topic slug shared with {len(collisions)} other concept{plural}: {ids}"
    truncated = page_input.truncated_sites
    if truncated:
        # Loud on purpose: this one says the page is INCOMPLETE, not merely summarized.
        footer += (
            f" · TRUNCATED: this page's {', '.join(truncated)} hit the projection row cap;"
            " the claim set is INCOMPLETE"
        )
    return footer + "_"


def footer_without_overview(footer: str, overview_cap: tuple[int, int] | None) -> str:
    """The footer of a page whose overview was left out at the citation lint (OI-1338): it says so (OI-29), and no
    longer counts the facts an overview that is not there summarizes."""
    if overview_cap is not None:
        footer = footer.replace(_cap_note(overview_cap), "", 1)
    return footer.removesuffix("_") + " · overview left out: too little of it had a source_"


def _cap_note(overview_cap: tuple[int, int]) -> str:
    return " · overview summarizes {} of {} facts".format(*overview_cap)


def render_topic_sections(page_input: PageInput) -> str:
    """Render one section per supporting principle/finding cluster of a topic page.

    Each section is a ``## <attribute_name>`` heading followed by the cluster's
    ``value_display`` (a negating one shown negated, :func:`page_value`, N2) and its ``[[c:<cluster_id>]]``
    provenance marker. Returns ``""`` when the
    topic has no supporting clusters.
    """
    if not page_input.clusters:
        return ""

    rows = sorted(page_input.clusters, key=lambda c: (c.authority_tier, c.attribute_name))
    lines: list[str] = []
    for c in rows:
        lines.append(f"## {c.attribute_name}")
        lines.append("")
        marker = f"[[c:{c.cluster_id}]]"
        value = page_value(c, page_input.language)  # N2: a negating fact shows negated
        if c.advisory:
            value = f"{value} {_ADVISORY_MARKER}"
        lines.append(f"{value} {marker}")
        lines.append("")
    return "\n".join(lines).rstrip()
