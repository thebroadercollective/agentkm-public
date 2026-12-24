"""THE CATEGORY LIST (DESIGN-KG 1.7; OQ-10 ruled (a), R-147-52): the 56 categories and the three outcomes a wording can
get, as CARD-PROPLABEL r1.2 section 2 froze them. One line an option is BOTH the reader's definition in the labelled
check (OI-1208) and the option text a mapper is shown: the same bytes (:data:`OPTIONS_SHA256`, pinned by
tests/unit/graph/properties/test_categories_and_wordings.py), so that what the check reads is what runs. All text is invented (LANE.09).

VALUE (km.property_categories.value), from the card's tags: HIGH = kept; LOW = the kinds that MAY be put on the hide list
(his two, R-147-18, and the two the card proposes); UNRATED = everything the card says no rule hides: facts about a WORK
(decided with the entity, REVIEW-PROPS MAJOR-1), the document kinds whose value carries content, and the verb-phrase
route. LOW alone hides nothing: :mod:`km.graph.properties.hide`.

MULTI-VALUED (read by the conflict plane's C-MULTI, which sets a pair aside as no conflict) is in no frozen text and in
no ruling. :data:`MULTI_VALUED` is EMPTY until a controller row fills it: a category wrongly marked would put real
conflicts aside, an unmarked one costs a call of the verifier."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from sqlalchemy import Connection, text

from km.common.db import allowlist_read, current_plane
from km.graph.errors import ContractViolation

__all__ = [
    "AMBIGUOUS",
    "CATEGORIES",
    "CATEGORY_IDS",
    "GROUP",
    "LIST_VERSION",
    "MULTI_VALUED",
    "NONE_FITS",
    "NOT_A_PROPERTY",
    "NOT_CATEGORIES",
    "OPTIONS_SHA256",
    "OPTION_IDS",
    "OUTCOMES",
    "UNCLASSED",
    "VALUE",
    "Category",
    "fill_categories",
    "option_line",
    "options_block",
    "read_categories",
]

#: km.property_categories.version and km.property_map.version. A change of the list or of a definition raises it: every
#: machine row of an older version is then mapped again (:mod:`km.graph.properties.wordmap`).
LIST_VERSION = 1

#: (id, group, tag, definition). Tags as the card's: HIGH, OWNER-LOW, CAND-LOW, ENT, KEEP-L, ROUTE.
CATEGORIES: tuple[tuple[str, str, str, str], ...] = (
    (
        "NAME_ALIAS",
        "identity",
        "HIGH",
        "what the thing is called: its name, alternative, former or shortened names in general use.",
    ),
    (
        "IDENTIFIER_CODE",
        "identity",
        "HIGH",
        "a code, number or key that identifies THE THING ITSELF (not a cited publication's record).",
    ),
    ("TYPE_CLASS", "identity", "HIGH", "what kind of thing it is; an is-a statement."),
    ("DEFINITION_MEANING", "identity", "HIGH", "what a term or concept means."),
    ("FUNCTION_PURPOSE", "function", "HIGH", "what the thing does or is for, in general."),
    (
        "USE_APPLICATION",
        "function",
        "HIGH",
        "where, by whom or for which cases it is applied; the scope it applies to.",
    ),
    (
        "CAPABILITY_FEATURE",
        "function",
        "HIGH",
        "what it can do, offers or supports (yes / no support facts belong here).",
    ),
    (
        "METHOD_MECHANISM",
        "function",
        "HIGH",
        "how it works or how something is done: a procedure or a principle of operation.",
    ),
    (
        "ACTION_ACTIVITY",
        "function",
        "HIGH",
        "what a named actor did or does: an act or event with an actor.",
    ),
    (
        "INTERFACE_IO",
        "function",
        "HIGH",
        "what goes in and comes out: inputs, outputs, parameters, the syntax of a command.",
    ),
    ("COMPOSITION_PARTS", "structure", "HIGH", "what it is made of or contains."),
    ("STRUCTURE_DESIGN", "structure", "HIGH", "how it is built or arranged."),
    ("MEMBERSHIP_PART_OF", "structure", "HIGH", "the larger whole, group or series it belongs to."),
    ("DIMENSION_SIZE", "quantity", "HIGH", "spatial extent: length, area, volume, distance."),
    ("MASS_LOAD", "quantity", "HIGH", "how heavy or how loaded."),
    ("ELECTRICAL_ENERGY", "quantity", "HIGH", "electrical and energy quantities."),
    ("THERMAL_PRESSURE_FLOW", "quantity", "HIGH", "temperature, pressure and flow quantities."),
    ("TIME_DURATION_RATE", "quantity", "HIGH", "how long, how often, how fast."),
    (
        "CAPACITY_PERFORMANCE",
        "quantity",
        "HIGH",
        "how much it can handle and how well it performs.",
    ),
    ("COUNT_AMOUNT", "quantity", "HIGH", "how many of something that the wording names."),
    ("STATISTIC_ECONOMIC", "quantity", "HIGH", "shares, money, prices and output figures."),
    ("LIMIT_RANGE_THRESHOLD", "quantity", "HIGH", "a bound a value must stay within."),
    (
        "RANK_SCORE_RESULT",
        "quantity",
        "HIGH",
        "a standing in a ranking, a score, a result of a contest or test.",
    ),
    (
        "DATE_TIME",
        "time-place",
        "HIGH",
        "when it happened, began, ended or applies (not a citation's access or archive date).",
    ),
    ("LOCATION_PLACE", "time-place", "HIGH", "where it is, comes from or goes."),
    (
        "AGENT_MAKER_OWNER",
        "agents",
        "HIGH",
        "who makes, runs, owns or issues THE THING (not who wrote or published a cited work).",
    ),
    ("PERSON_POSITION", "agents", "HIGH", "a person's job, office or affiliation."),
    ("REQUIREMENT_OBLIGATION", "normative", "HIGH", "what must be done or met."),
    ("RIGHT_PERMISSION_PROHIBITION", "normative", "HIGH", "what may or may not be done."),
    ("CONDITION_CRITERIA", "normative", "HIGH", "when something applies or qualifies."),
    ("PENALTY_LIABILITY", "normative", "HIGH", "the consequence imposed for a breach."),
    ("COMPLIANCE_CONFORMANCE", "normative", "HIGH", "conformance to a named standard or rule."),
    ("RECOMMENDATION_GUIDANCE", "normative", "HIGH", "what is advised."),
    (
        "PLAN_POLICY_MEASURE",
        "normative",
        "HIGH",
        "an intended course of action or a governing principle.",
    ),
    ("EFFECT_IMPACT", "cause-effect", "HIGH", "what it causes or changes."),
    ("CAUSE_REASON_BASIS", "cause-effect", "HIGH", "why it is so; what it rests on."),
    ("RESULT_OUTCOME_FINDING", "cause-effect", "HIGH", "what was found or achieved."),
    ("ADVANTAGE_LIMITATION_RISK", "cause-effect", "HIGH", "pros, cons and dangers."),
    (
        "EVALUATION_QUALITY",
        "cause-effect",
        "HIGH",
        "a judgement of worth, importance or difficulty.",
    ),
    (
        "COMPARISON_RELATION",
        "cause-effect",
        "HIGH",
        "how it relates to or differs from another thing.",
    ),
    ("CHANGE_TREND_HISTORY", "cause-effect", "HIGH", "how it changed over time."),
    (
        "STATUS_STATE",
        "state",
        "HIGH",
        "its present condition or stage (a task's degree of completion belongs here).",
    ),
    ("STANCE_STATEMENT", "state", "HIGH", "what a party said or holds."),
    ("MEDICAL_USE", "domain", "HIGH", "clinical use and dosing."),
    (
        "FORMULA_EQUATION",
        "reference",
        "HIGH",
        "a mathematical expression or the mathematical form of a relation.",
    ),
    ("UNIT_OF_MEASURE", "reference", "HIGH", "the unit a quantity is expressed in."),
    (
        "CITATION_RECORD",
        "record-and-document",
        "CAND-LOW",
        "a field of the bibliographic RECORD of a cited source or web page, about the reference entry and not about the "
        "work or the subject: an access, retrieval or archive date; a catalogue or persistent identifier of the publication "
        "record; a page, volume or issue locator; a reference pointer; a keyword list.",
    ),
    (
        "CITATION_PUBLICATION",
        "record-and-document",
        "ENT",
        "a fact about a WORK: who wrote, edited, published or issued it, when and where it appeared, its venue, its title. "
        "Never on a hide list from this card.",
    ),
    (
        "DOC_NUMBERING",
        "record-and-document",
        "CAND-LOW",
        "a row, serial, item, clause or list-position number that only orders entries inside the source document or table.",
    ),
    (
        "DOC_ANNOTATION",
        "record-and-document",
        "KEEP-L",
        "a remark, note, annotation, procedure step or cross-reference whose VALUE carries content.",
    ),
    (
        "NOTATION_SYMBOL",
        "record-and-document",
        "OWNER-LOW",
        "HOW SOMETHING IS WRITTEN in the source: which symbol, letter or typographic convention denotes it. NOT this kind: "
        "a name or abbreviation in general use (NAME_ALIAS); the syntax of a command or construct (INTERFACE_IO); the "
        "mathematical form of a relation (FORMULA_EQUATION); how a thing is modelled, depicted or represented in any other "
        "sense (by its meaning).",
    ),
    (
        "COMPLETENESS",
        "record-and-document",
        "OWNER-LOW",
        "a claim that something IS COMPLETE or exhaustive (or is not), where WHAT IT IS COMPLETE ABOUT IS NOT IN THE CLAIM. "
        "NOT this kind: integrity as a quality of data or a system (CAPABILITY_FEATURE or by meaning); how far a task is "
        "done (STATUS_STATE); what a set contains (COMPOSITION_PARTS).",
    ),
    ("EXAMPLE_ILLUSTRATION", "record-and-document", "KEEP-L", "an illustrative instance."),
    (
        "GENERIC_PLACEHOLDER",
        "record-and-document",
        "KEEP-L",
        "an unnamed property: the wording says there is some value or trait, not which.",
    ),
    ("CONTENT_SUBJECT", "record-and-document", "KEEP-L", "what a document or section covers."),
    (
        "VERBAL_PREDICATE",
        "route",
        "ROUTE",
        "a verb phrase used as a property that no category above fits by its meaning (a verb phrase that does fit one is "
        "labelled with that category).",
    ),
)
#: OUTCOMES, not categories: every reader and every mapper may answer them (card section 2).
OUTCOMES: tuple[tuple[str, str], ...] = (
    (
        "AMBIGUOUS",
        "the wording cannot be settled from (language, wording, value type) and the shown uses: two senses, a provenance or "
        "link word that can name a data source or a cited work, a locator that can be physical or bibliographic, or uses "
        "that fall in different categories. With one closed reason (SENSE / SOURCE-LINK / LOCATOR / MIXED-USE) and up to "
        "two candidate ids. NEVER hidden.",
    ),
    (
        "NONE_FITS",
        "a real property wording that no category describes (the reader may add a three-word kind note).",
    ),
    (
        "NOT_A_PROPERTY",
        "empty, garbled, a value or a sentence in the property field, or the wrong language for its claims.",
    ),
)

AMBIGUOUS, NONE_FITS, NOT_A_PROPERTY = (o[0] for o in OUTCOMES)
#: What claims.property_category holds for a wording that is mapped and is no category (NULL = not mapped yet): the three
#: outcomes, and the rule tier's own "no rule places it".
UNCLASSED = "UNCLASSED"
NOT_CATEGORIES: tuple[str, ...] = (AMBIGUOUS, NONE_FITS, NOT_A_PROPERTY, UNCLASSED)

CATEGORY_IDS: tuple[str, ...] = tuple(c[0] for c in CATEGORIES)
OPTION_IDS: tuple[str, ...] = CATEGORY_IDS + tuple(o[0] for o in OUTCOMES)
GROUP: dict[str, str] = {c[0]: c[1] for c in CATEGORIES}
_VALUE_OF_TAG = {"HIGH": "HIGH", "OWNER-LOW": "LOW", "CAND-LOW": "LOW"}
VALUE: dict[str, str] = {c[0]: _VALUE_OF_TAG.get(c[2], "UNRATED") for c in CATEGORIES}
MULTI_VALUED: frozenset[str] = frozenset()
_LINE = {c[0]: c[3] for c in CATEGORIES} | dict(OUTCOMES)


def option_line(option: str) -> str:
    return f"{option}: {_LINE[option]}"


def options_block() -> str:
    """Every option line, grouped: the bytes of the labelled check's rubric and of the mapper's prompt."""
    out: list[str] = []
    group = None
    for cid, grp, _tag, _definition in CATEGORIES:
        if grp != group:
            out.append(f"GROUP {grp}")
            group = grp
        out.append("  " + option_line(cid))
    out.append("OUTCOMES (not categories)")
    out.extend("  " + option_line(o) for o, _definition in OUTCOMES)
    return "\n".join(out) + "\n"


OPTIONS_SHA256 = hashlib.sha256(options_block().encode("utf-8")).hexdigest()


# --- the table ------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Category:
    category_id: str
    group: str
    value: str
    multi_valued: bool
    version: int


def fill_categories(conn: Connection) -> int:
    """Write the list as this code holds it; the number of rows written or changed (0 = the table is equal). The corpus
    plane only: a personal store reads km's (CONTRACT-K3 2.2)."""
    if current_plane() != "corpus":
        raise ContractViolation("property_categories is written on the corpus plane only")
    rows = [
        {
            "i": cid,
            "n": cid.replace("_", " ").lower(),
            "g": grp,
            "v": VALUE[cid],
            "m": cid in MULTI_VALUED,
            "d": definition,
            "ver": LIST_VERSION,
        }
        for cid, grp, _tag, definition in CATEGORIES
    ]
    changed = 0
    for r in rows:
        changed += conn.execute(
            text(
                "INSERT INTO km.property_categories AS p"
                " (category_id, name, category_group, value, multi_valued, definition, version)"
                " VALUES (:i, :n, :g, :v, :m, :d, :ver) ON CONFLICT (category_id) DO UPDATE SET name = EXCLUDED.name,"
                " category_group = EXCLUDED.category_group, value = EXCLUDED.value,"
                " multi_valued = EXCLUDED.multi_valued, definition = EXCLUDED.definition, version = EXCLUDED.version"
                " WHERE (p.name, p.category_group, p.value, p.multi_valued, p.definition, p.version) IS DISTINCT FROM"
                " (EXCLUDED.name, EXCLUDED.category_group, EXCLUDED.value, EXCLUDED.multi_valued, EXCLUDED.definition,"
                " EXCLUDED.version)"
            ),
            r,
        ).rowcount
    changed += conn.execute(
        text("DELETE FROM km.property_categories WHERE category_id <> ALL(:ids)"),
        {"ids": list(CATEGORY_IDS)},
    ).rowcount
    return changed


def read_categories(conn: Connection) -> dict[str, Category]:
    """The stored list, on either plane, through the contract's one road to it (CONTRACT-K3 2.2, C-2)."""
    with allowlist_read(conn) as c:
        rows = c.execute(
            text(
                "SELECT category_id, category_group, value, multi_valued, version FROM km.property_categories"
            )
        ).all()
    return {
        r.category_id: Category(
            r.category_id, r.category_group, r.value, bool(r.multi_valued), int(r.version)
        )
        for r in rows
    }
