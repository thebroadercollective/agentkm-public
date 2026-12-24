"""ADMISSION, STEP 1: THE CODE RULES (DESIGN-KG r1.6 1.4; 1.2 DEMOTION AND PROMOTION; R-147-32 (b), R-147-33, R-147-90;
D-1816 (a): the CODE-ONLY arm is the default). Lane L2's; run by the `admit` stage (km.graph.subjects.admit_stage) for every
subject row a document touched, after relate, only on the graph's chain ([graph].enabled on).

FOR EACH ROW, in this order, the first rule that speaks gives the verdict (each writes its rule id):

  R-E3   no fact and no relation: a GUARD (under R-147-32 (b) resolve and relate make no such row). The row is not
         admitted and is COUNTED; only retirement's writers retire a row (km.graph.subjects.retire, AL-2.1), behind
         [removal].retire_unevidenced.
  R-N2   every MARKED mention of the row is marked 'generic' -> holder (resolve and relate mint it so already, 1.2). A
         mention with no mark (its passage's entity list does not name the surface in that spelling: extraction lists
         entities, facts and relations apart) does not disagree; 'named' beside 'generic' does (the residue).
  R-N6   a relation end that no staged record marks named, on a document whose records carry marks (xp2a) -> holder
         (N-6: a program artefact). A NAMED relation end keeps the entity road.
  R-N5   a layout label as such (km.claims.decide.section_label_reason; and a figure or table label whose numeral is
         roman, alphanumeric or dashed, 'Table IV', 'Figure 2b', 'Table 3-1': :func:`_caption_label`) -> holder.
  R-N3   a value shape (no letter of any script: a number, an amount, a date, a quantity, a symbol run) -> holder.
  R-N4   a pointing word (a closed per-language list) -> holder; a surface WRITTEN IN CAPITALS ('IT', 'WE') is left
         alone (an acronym, not a pointing word), and so is a row that a mention marks 'named' (OI-1370).
  R-N1   a context-bound reference: a head word from a closed per-language list of version, part and position words
         (THE DESIGN'S THREE CLASSES ONLY, D-2397: no kind word such as model, type, class or group) and an ordinal,
         number, letter or date, and nothing else -> holder; UNLESS corroborated as a designation (the row holds an
         identifier of its own, or it is the object of a conforms_to / implements relation from two or more documents,
         COUNTED BY ITS (language, name key) across documents: a document whose own row of that key is such an object
         counts, REVIEW-L2-FOLD F-2), which goes to the residue. THE VERSION RULE (a parent's name + a version word + an ordinal binds to the parent
         under claims.subject_scope) is NOT BUILT in this first build: such a surface is read by R-N1 alone and counted.
  R-OK   named on every mention, none of the above, and a type that is not 'concept' -> entity.
  else   THE RESIDUE (mixed marks, a 'concept' type, an R-N1 look-alike with an identifier, a row whose records carry no
         marks): the cell's [graph.admit.cells.<cell>].residue mode. 'rules': no call, the row keeps the ENTITY road,
         recorded 'residue_unread' (today's behaviour). 'shadow' / 'apply': the model arm (km-decide, D-1816 (a)) is NOT
         BUILT here, so the row is recorded 'residue_unread' under the cell's mode and keeps the entity road (the
         fail-safe side: never an unread decision applied; counted). On a PERSONAL store the residue is never asked
         (R-147-80): 'rules' whatever the cell says.

THE LANGUAGE AND CELL of a row (the ENTITY-TO-CELL RULE, KG-REQ 4.0): the language that holds most of its facts, counting
only codes that have a cell (km.graph.contract.cells: a cell of their own, or the pooled 'p_latin'); a row with no such
fact takes its mentions' languages by the same count; none: 'und'. Ties go to the code-point-first language.

WHAT A VERDICT WRITES. Every admitted row gets an admission_ledger row (version :data:`VERSION`) WHEN ITS READING
CHANGED: a new verdict, rule, language or evidence digest since its latest row (a re-run over the same evidence writes
none). standing is set: 'entity' for R-OK and the residue, 'holder' for a holder rule. A DEMOTION (an entity-road row that
a rule makes a holder) of a row whose facts, relations and mentions all come from ONE document is applied in place: its
alias rows, vector and identifiers go, their before-image in the ledger row (``before_image``, ``before_vector``), as a
retirement's do. A row held by MORE than one document is not demoted here: the detach act moves it apart per document
first (1.2), and the detach is a person's act or a later build's; its ledger row says 'holder' with ``applied`` false in
its evidence and the row keeps the entity road (standing 'entity', counted 'demotion.detach_owed'). A row that IS a
holder is never set 'entity' by the residue (1.2 H-1 .. H-5; REVIEW-L2-continuation M-A): where only the residue reads it
its ledger row carries ``applied`` false, the row keeps the holder road, counted 'promotion.owed'. Where the CODE reads it
on the entity road (R-OK, or R-N1's corroborated designation) it is PROMOTED here (km.graph.subjects.promote, m-5: its
latest demotion's before-image restored, or one name row), counted 'promotion.applied'; and when R-N1's count by key
reaches two, the earlier documents' R-N1 holders of that key (the admit job's KIN, locked by the stage) are read again
and promoted the same way (F-2; the stage queues their documents' link jobs). A demotion applied in place takes the
row's page off (lane L6's withdraw_pages, behind [graph.pages].withdraw_on_nonpublish) or queues its rebuild; a person's
promotion stands: a row a person promoted is not demoted (its reading is written with ``applied`` false, counted
'demotion.person_kept'); so does a person's undo of a machine promotion (km.graph.subjects.promote.undo_promotion): the
row is not promoted again (``applied`` false, counted 'promotion.person_held'). Ids, labels and counts only (LANE.09)."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.decide import section_label_keywords, section_label_reason
from km.claims.translit import romanised_name
from km.common.config import cfg_value
from km.graph.contract.cells import OWN_CELL_LANGUAGES, P_LATIN_LANGUAGES, admit_cell_of
from km.graph.contract.levers import GraphLevers
from km.graph.contract.name_key import name_key

__all__ = [
    "VERSION",
    "Reading",
    "admit_rows",
    "language_now",
    "read_row",
    "rule_of",
    "written_name",
]

#: admission_ledger.version of the code rules' rows (bump when a rule or a list changes: rows are read again).
#:   admit-code-v1  the first build (ee2675b22 and before): R-N1's lists held kind words (model, type, class, ...),
#:                  'figure' / 'table' and 'rev'; R-N2 read every mention.
#:   admit-code-v2  the fold of REVIEW-L2-continuation (D-2397) with REVIEW-L2-FOLD's m-3 / 'rev' (D-2425): R-N2 reads
#:                  the MARKED mentions and a holder is never set 'entity' (promotion owed); R-N1's lists cut to the
#:                  design's three classes, 'rev' a version word, a dotted number one ordinal; R-N1's relation arm;
#:                  R-N4 leaves a surface written in capitals alone. Never left the lane.
#:   admit-code-v3  fold-2 (D-2425): R-N5 widened to figure / table labels with a roman, alphanumeric or dashed
#:                  numeral (F-3 (a), :func:`_caption_label`); built with resolve's hard-identifier owners counted
#:                  inside the mention's cell and an ambiguous token handed over (F-1, km.graph.subjects.identity),
#:                  which change no admission verdict: a v3 row names the build that wrote it.
#:   admit-code-v4  K3 lane s147-l2f (D-2475): R-N1's relation arm counts its documents by (language, name key) across
#:                  documents (REVIEW-L2-FOLD F-2); a holder the code reads on the entity road is promoted, the earlier
#:                  documents' R-N1 holders of a corroborated key with it (REVIEW-L2-continuation m-5); a demotion's
#:                  page line; a person's promotion stands.
#:   admit-code-v5  OI-1370: the rules read the name as written (:func:`written_name`), so the Russian lists of R-N1, R-N4
#:                  and R-N5 speak; a Cyrillic row was read by its romanised name until then. The word for an article of
#:                  a law left R-N1's Russian list (D-3752); R-N4 leaves a row alone that a mention marks 'named'.
VERSION: Final = "admit-code-v5"

# --- the closed lists (where a language has no list a rule does not fire: K-R13) -----------------------------------
#: R-N4: pointing words, casefolded, per language.
POINTING: Final[Mapping[str, frozenset[str]]] = {
    "en": frozenset(
        {
            "it",
            "this",
            "that",
            "these",
            "those",
            "they",
            "them",
            "he",
            "she",
            "we",
            "you",
            "here",
            "there",
            "the former",
            "the latter",
            "the above",
            "the following",
            "the same",
        }
    ),
    "ru": frozenset(
        {
            "он",
            "она",
            "оно",
            "они",
            "это",
            "этот",
            "эта",
            "эти",
            "тот",
            "та",
            "те",
            "то",
            "здесь",
            "там",
            "вышеуказанный",
            "указанный",
            "данный",
            "данная",
            "данное",
            "данные",
        }
    ),
}
#: R-N1: the heads of a context-bound reference, casefolded, per language: THE DESIGN'S THREE CLASSES ONLY (DESIGN-KG
#: 1.4 R-N1 "version, part and position words"; the controller's ruling on REVIEW-L2-continuation m-4, D-2397, until
#: T-S1 has read the lists): version words, part words, position words. No KIND word (model, type, class, group, level,
#: option, case, variant, example, phase, stage, number): with a one-letter, roman or numeric second word that is the
#: shape of a real designation. (figure / table: a label of those is R-N5's, section_label_reason and
#: :func:`_caption_label`.) A dotted number is one ordinal ('version 2.1', 'section 4.2.1': :data:`_WORD_STOP`,
#: REVIEW-L2-continuation m-3).
REFERENCE_HEADS: Final[Mapping[str, frozenset[str]]] = {
    "en": frozenset(
        {
            # version words ('rev': the abbreviation of 'revision', 'Rev. 3' / 'rev 3'; the controller's ruling on the
            # L2 fold's re-review: an abbreviation of a version word is a version word; _words strips its full stop)
            "version",
            "revision",
            "rev",
            "release",
            "edition",
            "issue",
            "draft",
            # part words
            "part",
            "section",
            "chapter",
            "clause",
            "paragraph",
            "item",
            "step",
            # position words
            "page",
            "line",
            "row",
            "column",
            "point",
            "appendix",
            "annex",
        }
    ),
    "ru": frozenset(
        {
            # version words (version, revision / edition, revision, release / issue, edition)
            "версия",
            "редакция",
            "ревизия",
            "выпуск",
            "издание",
            # part words (part, section, chapter, item / clause / point, sub-item, step)
            # no word for an article of a law (D-3752): no other language's list has one; one question for all ten
            "часть",
            "раздел",
            "глава",
            "пункт",
            "подпункт",
            "шаг",
            # position words (page, line / row, column, appendix / annex)
            "страница",
            "строка",
            "столбец",
            "приложение",
        }
    ),
}
_ORDINAL = re.compile(
    r"^(?:\d+(?:[.\-/]\d+)*[a-z]?|[ivxlcdm]+|[a-z]|[а-я]|\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|"
    r"первый|первая|второй|вторая|третий|третья)$"
)


@dataclass(frozen=True)
class Reading:
    """What admission read of one row and what its rules say. ``verdict``: one of vocab.ADMISSION_VERDICTS."""

    entity_id: uuid.UUID
    verdict: str
    rule_id: str
    n_class: str | None
    language: str
    cell: str
    mode: str | None
    name_key: str
    evidence: Mapping[str, Any]
    #: rows of more than one document whose demotion waits for the detach act
    detach_owed: bool = False
    #: a row that IS a holder and that only the residue reads on the entity road: an unread decision is never applied,
    #: the row keeps the holder road (REVIEW-L2-continuation M-A)
    promotion_owed: bool = False
    #: a row that IS a holder and that the CODE reads on the entity road (R-OK, or R-N1's corroborated designation): it
    #: is promoted (km.graph.subjects.promote; 1.2 PROMOTION, m-5, F-2)
    promote: bool = False
    #: a row a PERSON promoted (km.graph.subjects.promote.person_promoted) that the rules read as a holder: not demoted
    person_kept: bool = False
    #: a holder whose machine promotion a PERSON undid (km.graph.subjects.promote.person_unpromoted) that the code reads
    #: on the entity road: not promoted again (REVIEW-L2F F-10)
    person_held: bool = False

    @property
    def standing(self) -> str:
        return "holder" if self.verdict == "holder" else "entity"


# ---------------------------------------------------------------------------------------------------------- reading

#: R-N1's relation arm (REVIEW-L2-FOLD F-2): the documents in which THIS row, or a row whose mention IN THAT DOCUMENT
#: carries one of this row's (language, name key) pairs, is the object of a conforms_to / implements relation. In the
#: rebuild's order each document's 'Part 15' is a row of its own (H-1: a demoted holder has no alias row, so the next
#: document cannot join it), so a count by the row alone never reached two. Served by entity_mentions_entity_idx (this
#: row's keys), migration 0090's entity_mentions_bound_lang_key_idx (the bound rows of a key) and relations_obj_idx.
#: REVIEW-L2F P-5: the row's own (language, name key) pairs are read DISTINCT first (a row named in N passages has N
#: mention rows of one key: joined to the N bound rows of that key the read was N x N, 11 s and 9 million buffers at
#: N = 1,500), and it is read ONLY for a row of R-N1's shape (:func:`read_row`), the one rule that reads the count.
_DESIGNATED_IN: Final = (
    "SELECT count(DISTINCT x.d) FROM (SELECT r.doc_id AS d FROM km.relations r WHERE r.obj_id = :e"
    " AND r.predicate IN ('conforms_to', 'implements')"
    " UNION SELECT m.doc_id FROM (SELECT DISTINCT k.language, k.name_key FROM km.entity_mentions k"
    " WHERE k.entity_id = :e AND k.listed_attach_id IS NULL) kk"
    " JOIN km.entity_mentions m ON m.language = kk.language AND m.name_key = kk.name_key"
    " AND m.entity_id IS NOT NULL AND m.listed_attach_id IS NULL"
    " WHERE EXISTS (SELECT 1 FROM km.relations r WHERE r.obj_id = m.entity_id"
    " AND r.doc_id = m.doc_id AND r.predicate IN ('conforms_to', 'implements'))) x"
)
_DESIGNATED_IN_SQL = text(_DESIGNATED_IN)
_ROW_SQL = text(
    "SELECT e.entity_id, e.canonical_name, e.entity_type, e.standing, e.merged_into, e.identifiers,"
    " (SELECT count(*) FROM km.claims k WHERE k.entity_id = e.entity_id) AS facts,"
    " (SELECT count(*) FROM km.relations r WHERE r.subj_id = e.entity_id OR r.obj_id = e.entity_id) AS relations,"
    " (SELECT count(DISTINCT r.doc_id) FROM km.relations r WHERE r.obj_id = e.entity_id"
    " AND r.predicate IN ('conforms_to', 'implements')) AS designated_in"
    " FROM km.entities e WHERE e.entity_id = :e"
)
#: R-N1's second corroboration: the object of a conforms_to / implements relation from this many documents or more
DESIGNATED_IN_MIN: Final = 2
_FACT_LANGUAGES_SQL = text(
    "SELECT language, count(*) AS n FROM km.claims WHERE entity_id = :e GROUP BY language"
)
_MENTIONS_SQL = text(
    "SELECT m.doc_id, m.language, m.surface, m.name_key, m.kinds, m.coarse_types, m.source,"
    " EXISTS (SELECT 1 FROM km.entity_mentions o WHERE o.doc_id = m.doc_id AND o.kinds <> '{}'::text[]) AS marked_doc"
    # A swept listing is not the entity's own evidence. marked_doc above is
    # about the document's extraction marks, independent of any binding.
    " FROM km.entity_mentions m WHERE m.entity_id = :e AND m.listed_attach_id IS NULL"
    ' ORDER BY m.chunk_id, m.surface COLLATE "C"'
)
_DOCS_SQL = text(
    "SELECT count(DISTINCT d) FROM (SELECT doc_id AS d FROM km.claims WHERE entity_id = :e"
    " UNION SELECT doc_id FROM km.relations WHERE subj_id = :e OR obj_id = :e"
    " UNION SELECT doc_id FROM km.entity_mentions WHERE entity_id = :e AND listed_attach_id IS NULL) x"
)


def _language(fact_langs: Mapping[str, int], mention_langs: Iterable[str]) -> str:
    def best(counts: Mapping[str, int]) -> str | None:
        ok = {k: n for k, n in counts.items() if k in OWN_CELL_LANGUAGES or k in P_LATIN_LANGUAGES}
        if not ok:
            return None
        return sorted(ok.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    return best(fact_langs) or best(Counter(mention_langs)) or "und"


#: a full stop that ends a word ("rev. 3", "Rev.3", "the above."), never one between two digits ("version 2.1")
_WORD_STOP = re.compile(r"(?<!\d)\.|\.(?!\d)")


def language_now(conn: Connection, entity_id: uuid.UUID) -> str:
    """The ENTITY-TO-CELL RULE's language of a row as its facts and mentions stand NOW: what admission will write for
    it. For a row no ledger row names yet (km.graph.subjects.identity: the cell rule L-6 of a hard-identifier hit must
    hand such a row over, never bind it by code; this language chooses only the hand-over's cell, D-2397)."""
    fact_langs = {r.language: r.n for r in conn.execute(_FACT_LANGUAGES_SQL, {"e": entity_id})}
    mentions = conn.execute(_MENTIONS_SQL, {"e": entity_id}).all()
    return _language(fact_langs, (m.language for m in mentions))


def written_name(canonical_name: str, surfaces: Iterable[str]) -> str:
    """The row's name AS ITS DOCUMENTS WRITE IT: the canonical name, or, where a store from before OI-1395 holds a Cyrillic
    name romanised, the mention whose surface gives it: the rules' lists are in the written script, so read on such a
    name no Russian list ever spoke (OI-1370). Read from the mentions, never from the alias rows: a demotion drops those,
    and the next reading must give the same answer."""
    return next((s for s in surfaces if romanised_name(s) == canonical_name), canonical_name)


def _words(s: str) -> list[str]:
    t = unicodedata.normalize("NFKC", s).casefold().replace(":", " ")
    return _WORD_STOP.sub(" ", t).split()


#: R-N5's CAPTION heads (the controller's ruling on REVIEW-L2-FOLD F-3 (a), D-2425): a figure or table label is a
#: layout label whatever the form of its numeral. km.claims.decide.section_label_reason reads ONE letter or digit run
#: (+ '.n' segments) and is today's resolve's too (the lever-off divert), so it is left as it is and admission reads the
#: other forms here. Only these four heads (v1's: R-N1 held them until v2), and only where the layout-label rule reads
#: them (its keywords, [resolution].section_label_keywords; off with [resolution].section_label_guard).
CAPTION_HEADS: Final = frozenset({"table", "figure", "таблица", "рисунок"})
#: a caption numeral: digits with a short letter prefix or a letter suffix and dotted / dashed / slashed segments ('2b',
#: 'S12', 'A-1', '3-1', '3.1a'), or a roman numeral below 400 ('iv', 'xii'; strict: 'mill', 'civil', 'mix' are not).
_CAPTION_NUMERAL = re.compile(
    r"^(?:[a-zа-яё]{0,2}-?\d+[a-zа-яё]?(?:[.\-\u2010\u2011\u2013\u2014/]\d+[a-zа-яё]?)*"
    r"|(?=[ivxlc])c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3}))$"
)


def _caption_label(s: str, cfg: Mapping[str, Any] | None) -> bool:
    """R-N5 widened (F-3 (a)): a caption head and ONE numeral of :data:`_CAPTION_NUMERAL`, nothing else."""
    if cfg is not None and not bool(cfg_value(dict(cfg), "resolution.section_label_guard", True)):
        return False
    w = _words(s)
    if len(w) != 2 or w[0] not in CAPTION_HEADS.intersection(section_label_keywords(cfg)):
        return False
    return _CAPTION_NUMERAL.match(w[1]) is not None


def _value_shape(s: str) -> bool:
    """R-N3: no letter of any script (a number, amount, date, quantity, symbol or formula without a word)."""
    t = s.strip()
    return bool(t) and not any(unicodedata.category(ch).startswith("L") for ch in t)


def _in_capitals(s: str) -> bool:
    """A surface written in capitals ('IT', 'WE', 'ОН'): every cased letter upper case (R-N4 leaves it alone)."""
    return unicodedata.normalize("NFKC", s).isupper()


def _reference(s: str, language: str) -> bool:
    """R-N1's pattern: a head word of the language's closed list and ONE ordinal, number, letter or date, nothing else."""
    heads = REFERENCE_HEADS.get(language)
    if not heads:
        return False
    w = _words(s)
    return len(w) == 2 and w[0] in heads and _ORDINAL.match(w[1]) is not None


def rule_of(
    *,
    name: str,
    language: str,
    entity_type: str | None,
    identifiers: Mapping[str, Any],
    facts: int,
    relations: int,
    kinds: list[tuple[str, ...]],
    sources: list[str],
    marked_doc: bool,
    cfg: Mapping[str, Any] | None = None,
    designated_in: int = 0,
) -> tuple[str, str, str | None]:
    """(verdict, rule id, n_class) by STEP 1 for one row (the module text); 'residue' for what code cannot settle. PURE.
    ``designated_in``: the documents in which the row is the object of a conforms_to / implements relation (R-N1)."""
    if facts == 0 and relations == 0:
        return "none", "R-E3", None
    marks = [set(k) for k in kinds]
    # a mention with NO mark (its passage's entity list does not name the surface) does not DISAGREE: R-N2 reads the
    # marked mentions (a holder resolve minted keeps its road when another passage states a fact about it unlisted)
    marked = [m for m in marks if m]
    if marked and all(m == {"generic"} for m in marked):
        return "holder", "R-N2", "N-2"
    if (
        marked_doc
        and sources
        and all(s == "relation_end" for s in sources)
        and not any("named" in m for m in marks)
    ):
        return "holder", "R-N6", "N-6"
    if section_label_reason(name, cfg) is not None or _caption_label(name, cfg):
        return "holder", "R-N5", "N-5"
    if _value_shape(name):
        return "holder", "R-N3", "N-3"
    if (
        not _in_capitals(name)
        and " ".join(_words(name)) in POINTING.get(language, frozenset())
        and not any("named" in m for m in marks)
    ):
        return "holder", "R-N4", "N-4"
    if _reference(name, language):
        if identifiers or designated_in >= DESIGNATED_IN_MIN:
            return "residue", "R-N1", "N-1"
        return "holder", "R-N1", "N-1"
    named_everywhere = bool(marks) and all("named" in m and "generic" not in m for m in marks)
    if named_everywhere and (entity_type or "").casefold() != "concept":
        return "entity", "R-OK", None
    return "residue", "residue", None


def read_row(
    conn: Connection,
    levers: GraphLevers,
    entity_id: uuid.UUID,
    *,
    personal: bool,
    cfg: Mapping[str, Any] | None = None,
) -> Reading | None:
    """The reading of one live row, or None when there is none to admit (gone, merged away, retired: the caller follows a
    merge first). R-E3's guard returns a Reading with verdict 'none'."""
    row = conn.execute(_ROW_SQL, {"e": entity_id}).first()
    if row is None or row.merged_into is not None or row.standing == "retired":
        return None
    mentions = conn.execute(_MENTIONS_SQL, {"e": entity_id}).all()
    fact_langs = {r.language: r.n for r in conn.execute(_FACT_LANGUAGES_SQL, {"e": entity_id})}
    language = _language(fact_langs, (m.language for m in mentions))
    cell = admit_cell_of(language)
    name = written_name(row.canonical_name or "", (m.surface for m in mentions))
    designated_in = int(row.designated_in)
    if designated_in < DESIGNATED_IN_MIN and _reference(name, language):
        # R-N1's relation arm counted BY KEY across documents (F-2), read only where R-N1 reads it (REVIEW-L2F P-5)
        designated_in = int(conn.execute(_DESIGNATED_IN_SQL, {"e": entity_id}).scalar_one())
    verdict, rule_id, n_class = rule_of(
        name=name,
        language=language,
        entity_type=row.entity_type,
        identifiers=row.identifiers or {},
        facts=row.facts,
        relations=row.relations,
        kinds=[tuple(m.kinds or ()) for m in mentions],
        sources=[m.source for m in mentions],
        marked_doc=any(m.marked_doc for m in mentions),
        cfg=cfg,
        designated_in=designated_in,
    )
    mode: str | None = None
    if verdict == "residue":
        mode = "rules" if personal else levers.admit_residue[cell]
        verdict = "residue_unread"
    documents = conn.execute(_DOCS_SQL, {"e": entity_id}).scalar_one()
    key = next((m.name_key for m in mentions), None) or name_key(row.canonical_name or "") or "-"
    kinds = Counter(k for m in mentions for k in (m.kinds or ()))
    evidence: dict[str, Any] = {
        "facts": int(row.facts),
        "relations": int(row.relations),
        "mentions": len(mentions),
        "documents": int(documents),
        "kinds": dict(sorted(kinds.items())),
        "designated_in": designated_in,
    }
    from km.graph.subjects.promote import person_promoted, person_unpromoted

    promote = row.standing == "holder" and (
        verdict == "entity" or (verdict == "residue_unread" and rule_id == "R-N1")
    )
    person_held = promote and person_unpromoted(conn, entity_id)
    promote = promote and not person_held
    promotion_owed = (
        row.standing == "holder"
        and verdict not in ("holder", "none")
        and not promote
        and not person_held
    )
    person_kept = (
        verdict == "holder" and row.standing != "holder" and person_promoted(conn, entity_id)
    )
    detach_owed = (
        verdict == "holder" and row.standing != "holder" and documents > 1 and not person_kept
    )
    if detach_owed or promotion_owed or person_kept or person_held:
        evidence["applied"] = False
    if person_kept or person_held:
        evidence["kept_by"] = "person"
    return Reading(
        entity_id,
        verdict,
        rule_id,
        n_class,
        language,
        cell,
        mode,
        key,
        evidence,
        detach_owed,
        promotion_owed,
        promote,
        person_kept,
        person_held,
    )


# ---------------------------------------------------------------------------------------------------------- writing

_LATEST_SQL = text(
    "SELECT verdict, rule_id, language, version, evidence FROM km.admission_ledger WHERE entity_id = :e"
    " ORDER BY ledger_id DESC LIMIT 1"
)
_IMAGE_SQL = text(
    "SELECT e.standing, e.identifiers, e.description_embedding::text AS vector,"
    " COALESCE((SELECT jsonb_agg(jsonb_build_object('alias', a.alias, 'language', a.language, 'name_key', a.name_key,"
    " 'alias_translit', a.alias_translit, 'alias_translit_en', a.alias_translit_en, 'alias_translit_pinyin',"
    " a.alias_translit_pinyin, 'alias_key_fa', a.alias_key_fa, 'alias_translit_fa', a.alias_translit_fa,"
    " 'seen_count', a.seen_count, 'resolver_version', a.resolver_version) ORDER BY a.alias COLLATE \"C\")"
    " FROM km.entity_aliases a WHERE a.entity_id = e.entity_id), '[]'::jsonb) AS aliases"
    " FROM km.entities e WHERE e.entity_id = :e"
)
_LEDGER_SQL = text(
    "INSERT INTO km.admission_ledger (entity_id, name_key, language, verdict, rule_id, n_class, cell, mode, evidence,"
    " before_image, before_vector, version) VALUES (:e, :k, :l, :v, :r, :n, :c, :m, CAST(:ev AS jsonb),"
    " CAST(:bi AS jsonb), CAST(:bv AS vector), :ver) RETURNING ledger_id"
)
_SET_STANDING_SQL = text(
    "UPDATE km.entities SET standing = :s WHERE entity_id = :e AND standing IS DISTINCT FROM :s"
)
_DEMOTE_SQL = text(
    "UPDATE km.entities SET standing = 'holder', description_embedding = NULL, identifiers = '{}'::jsonb"
    " WHERE entity_id = :e"
)
_DROP_ALIASES_SQL = text("DELETE FROM km.entity_aliases WHERE entity_id = :e")


def _digest(evidence: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()


def _changed(conn: Connection, r: Reading) -> bool:
    last = conn.execute(_LATEST_SQL, {"e": r.entity_id}).first()
    if last is None:
        return True
    return (last.verdict, last.rule_id, last.language, last.version) != (
        r.verdict,
        r.rule_id,
        r.language,
        VERSION,
    ) or _digest(last.evidence or {}) != _digest(r.evidence)


def _write(
    conn: Connection, r: Reading, *, image: Mapping[str, Any] | None, vector: str | None
) -> int:
    return conn.execute(
        _LEDGER_SQL,
        {
            "e": r.entity_id,
            "k": r.name_key,
            "l": r.language,
            "v": r.verdict,
            "r": r.rule_id,
            "n": r.n_class,
            "c": r.cell,
            "m": r.mode,
            "ev": json.dumps(dict(r.evidence), sort_keys=True),
            "bi": json.dumps(dict(image), sort_keys=True) if image is not None else None,
            "bv": vector,
            "ver": VERSION,
        },
    ).scalar_one()


@dataclass
class Admitted:
    """What one admit job did: counts by label; the rows read; the rows promoted (the kin among them: rows of other
    documents, whose link jobs the stage queues)."""

    counts: Counter[str] = field(default_factory=Counter)
    rows: list[uuid.UUID] = field(default_factory=list)
    promoted: list[uuid.UUID] = field(default_factory=list)
    kin_promoted: list[uuid.UUID] = field(default_factory=list)


#: who admission names on the records of its page line and its promotions
ACTOR: Final = "system:admit"


def _page_line(conn: Connection, levers: GraphLevers, entity_id: uuid.UUID, out: Admitted) -> None:
    """A demotion applied in place (1.2 H-4: a holder has no page; REVIEW-L2-continuation m-5): the row's entity page
    that is ON is taken off through lane L6's withdraw_pages when [graph.pages].withdraw_on_nonpublish is on (its
    automatic callers ask that lever first), else its rebuild is queued (lane L6's regen reads standing): retirement's
    line, km.graph.subjects.retire."""
    from km.graph.subjects.retire import _LIVE_PAGES_SQL, _withdraw_pages

    pages = [str(p) for p in conn.execute(_LIVE_PAGES_SQL, {"r": [str(entity_id)]}).scalars()]
    if not pages:
        return
    withdraw = _withdraw_pages() if levers.pages_withdraw_on_nonpublish else None
    if withdraw is not None:
        got = withdraw(conn, pages, actor=ACTOR, reason="entities.demoted")
        out.counts["pages.withdrawn"] += len(got.ids.get("pages.withdrawn", ()))
        return
    from km.synth.regen_pages import enqueue_regen_pages  # lane L6's frozen entry (CONTRACT-K3 3.7)

    out.counts["pages.queued"] += enqueue_regen_pages(conn, [entity_id])


def _promote(
    conn: Connection, r: Reading, out: Admitted, done: list[Any], ledger: list[int]
) -> bool:
    """Promote a holder the code reads on the entity road (km.graph.subjects.promote.restore): its reading's ledger row
    (the holder as it stood in before_image), then the restore."""
    from km.graph.subjects import promote

    image = promote.holder_image(conn, r.entity_id)
    if image is None:
        return False
    ledger.append(_write(conn, r, image=image, vector=None))
    got = promote.restore(conn, r.entity_id)
    if got is None:
        return False
    done.append(got)
    out.counts["promotion.applied"] += 1
    if got.image_ledger_id is None:
        out.counts["promotion.no_image"] += 1
    out.promoted.append(r.entity_id)
    return True


def admit_rows(
    conn: Connection,
    levers: GraphLevers,
    entity_ids: Iterable[uuid.UUID],
    *,
    personal: bool,
    cfg: Mapping[str, Any] | None = None,
    kin: Iterable[uuid.UUID] = (),
) -> Admitted:
    """STEP 1 over ``entity_ids`` (live rows, merges followed by the caller), in the caller's transaction; the caller holds
    their M31 locks, and those of ``kin`` (the R-N1 holders of other documents that share a name key with them: read
    again after the rows and promoted where the code now reads them on the entity road, F-2; nothing else is written for
    them). Writes standing, the ledger rows, an in-place demotion and its page line, and the promotions (module text)."""
    out = Admitted()
    done: list[Any] = []
    ledger: list[int] = []
    given = set(entity_ids)
    for eid in sorted(given, key=str):
        r = read_row(conn, levers, eid, personal=personal, cfg=cfg)
        if r is None:
            out.counts["rows.gone"] += 1
            continue
        out.rows.append(eid)
        if r.rule_id == "R-E3":
            out.counts["rows.unevidenced"] += 1
            continue
        out.counts[f"verdict.{r.verdict}"] += 1
        if r.mode is not None and r.mode != "rules":
            out.counts["residue.model_not_built"] += 1
        if r.detach_owed:
            out.counts["demotion.detach_owed"] += 1
        if r.promotion_owed:
            out.counts["promotion.owed"] += 1
        if r.person_kept:
            out.counts["demotion.person_kept"] += 1
        if r.person_held:
            out.counts["promotion.person_held"] += 1
        if r.promote:
            _promote(conn, r, out, done, ledger)
            continue
        if not _changed(conn, r):
            continue
        demote = r.verdict == "holder" and not r.detach_owed and not r.person_kept
        image: dict[str, Any] | None = None
        vector: str | None = None
        if demote:
            img = conn.execute(_IMAGE_SQL, {"e": eid}).first()
            if img is not None and img.standing != "holder":
                image = {
                    "standing": img.standing,
                    "identifiers": img.identifiers or {},
                    "aliases": img.aliases or [],
                }
                vector = img.vector
        _write(conn, r, image=image, vector=vector)
        if demote and image is not None:
            conn.execute(_DEMOTE_SQL, {"e": eid})
            conn.execute(_DROP_ALIASES_SQL, {"e": eid})
            out.counts["demotion.applied"] += 1
            _page_line(conn, levers, eid, out)
        elif r.person_kept or r.person_held:
            # a person's promotion, or a person's undo of a machine promotion, stands: its reading is written (applied
            # false), its standing is not touched
            pass
        elif not r.promotion_owed:
            # a holder is never set 'entity' here (H-1 .. H-5): its ledger row says what was read. A demotion that
            # waits for the detach keeps the entity road meanwhile (never NULL once a rule has read it)
            conn.execute(
                _SET_STANDING_SQL, {"e": eid, "s": "entity" if r.detach_owed else r.standing}
            )
    for eid in sorted(set(kin) - given, key=str):
        out.counts["kin.read"] += 1
        r = read_row(conn, levers, eid, personal=personal, cfg=cfg)
        if r is not None and r.promote and _promote(conn, r, out, done, ledger):
            out.counts["promotion.kin_applied"] += 1
            out.kin_promoted.append(eid)
    if done:
        from km.graph.subjects.promote import record

        record(
            conn, done, actor=ACTOR, reason="entities.promoted", by="admission", ledger_ids=ledger
        )
    return out
