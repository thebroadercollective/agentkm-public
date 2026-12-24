"""OI-487 lane R row R.3 (a) (session 109) — the YEAR-IN-LABEL strip at resolve's claim-staging choke point.

**The class.** The extractor sometimes bakes the year into the ATTRIBUTE label ("добыча угля 1922",
"выработка электроэнергии, 2018", "coal output in 2018"). Each year then mints its own attribute name, so one property
fragments into one registry row per year (lane R p03: 225 of 6,360 sampled registry names carry a year form) and the
cross-document (entity, attribute) groups the contradiction engine reads never form. On the claims themselves the year
is almost always already in the scope (p03: 24 of 26 year-labelled pack claims carry the same year in scope).

**The rule — a closed form set, the label's TAIL only.** A label whose tail matches one form has the year (and the
form's glue: "в … году", "(…)", ", …") removed:

  * scope has NO year-family key            -> strip, and add ``{"year": "<YYYY>"}`` to scope ("strip_to_scope");
  * a scope year-family value CONTAINS the year (equal, a date, a range) -> strip only ("strip");
  * scope carries a DIFFERENT year          -> REFUSE, label kept ("refuse_scope_differs");
  * the tail is a RANGE (1990-2000)          -> REFUSE ("refuse_range") — a range is not one scope value;
  * the stripped label keeps < 2 letters     -> REFUSE ("refuse_empty").

A year anywhere else in the label (an identifier "ISO 9001:2015", a mid-label year) is NOT a form and is never touched
("no_year_form" / counted as ``year_elsewhere``). The form set is a PARSE-FRAGILE lexicon by the fix plan's own
standard: its miss and false-hit rates are READINGS (lane R's R.3 (c)), never assumptions.

**The scope value is a STRING** (branch review r1 MAJOR-2). Scope values are free-form JSON and compare by
canonical-JSON equality (``compare.scope_compatibility``), so ``2018`` and ``"2018"`` read INCOMPATIBLE unless lane Q2's
``[claims].value_canon_enabled`` is on — a false ``scope_mismatch`` between two claims that agree. The store's year
scopes are mostly strings (reviewer's census, km.claims TABLESAMPLE SYSTEM (2) REPEATABLE (7): string 300 / number 85;
SYSTEM (5) REPEATABLE (31): string 770 / number 253), and design F9's constrained wire schema types every scope value
as a string (src/km/claims/prompt.py). So the strip writes the F9 string form. The remaining int-year minority is the
pre-existing mixed-type class Q2's L1 canon exists for; the strip adds nothing to it.

**Identity.** ``claim_id`` is NOT re-minted (it is the staged payload's). No site re-derives an identity key from a
stored ``attribute_surface`` (``norm_key`` excludes it; cluster repair keys on ``attribute_id``), so the polarity
lever's ordering hazard does not apply. The verbatim label stays in ``km.chunk_extractions``.

**It ships DARK** (``[claims].write_time_label_year_strip``, km.toml-only, code default FALSE). The decision is computed
in EVERY lever state and one ``claim.label_year_strip`` census row is written per resolved document, so a dark deploy
shows what the strip WOULD do. Like every staging lever it acts on FRESH mints (the mint is ``ON CONFLICT DO NOTHING``).

**The two small extensions (OI-564, R-118-29, W9-G C13)** — ``(qualifier YYYY)`` (``paren_qualifier``: "(before 1938)",
"(March 18, 2020)") and ``-YYYY)`` (``hyphen_paren``: "(post-2011)") — are tested only AFTER the shipped form set finds
nothing, so no shipped decision moves. The qualifier is MEANING ("before 1938" is not "1938"), so these forms move the
WHOLE parenthetical phrase into scope verbatim (``scope["year"] = "post-2011"``), never a bare year; with a year-family
scope key they strip the label only when a scope value already CONTAINS the phrase (casefolded, whitespace-collapsed),
otherwise they refuse (``refuse_scope_differs``); a second year in the parenthetical is a period (``refuse_range``); a
unit / currency / quarter / fiscal-period / model prefix before the year ('USD 2019', 'Q4 2019', 'Model 3 2019') is not a
qualifier and refuses (``refuse_qualifier_class``, Fable c13 r1 MINOR-2).
They have their OWN km.toml-only lever ``[claims].write_time_label_year_strip_extended`` (code default FALSE; applied
only when the base lever is on too), and the census records what they WOULD do in every lever state
(``ext_by_action`` / ``ext_by_form``). R-118-29 requires each extension's wrong-strip reading before it ships
(D-IMPL-191): the lane-c13 offline replay is the first; a labelled wrong-strip reading over a store population is owed
before the lever is flipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from km.claims.compare import canonical_scope_key

CONFIG_KEY = "claims.write_time_label_year_strip"
STRIP_DEFAULT: bool = False
EXT_CONFIG_KEY = "claims.write_time_label_year_strip_extended"
EXT_DEFAULT: bool = False
VERSION = "label-year-strip-v1"
AUDIT_ACTION = "claim.label_year_strip"
MAX_EXAMPLES = 8

_Y = r"(?<!\d)(1[5-9]\d\d|20\d\d)(?!\d)"
#: (form, regex over the label's tail). ORDER MATTERS: the range form is tested first so "1990-2000" is refused, never
#: stripped as a bare trailing "2000". Every regex is anchored at the end and captures the glue it removes.
FORMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "range",
        re.compile(
            rf"[\s,(]*{_Y}\s*[-–—/]\s*(?:{_Y}|\d\d)\s*(?:гг?\.?|годы|years?)?\s*\)?\s*$", re.I
        ),
    ),
    ("paren", re.compile(rf"\s*\(\s*{_Y}\s*(?:г\.?|год|year)?\s*\)\s*$", re.I)),
    ("ru_prep", re.compile(rf"[\s,]+(?:в|за|на)\s+{_Y}\s*(?:г\.?|году|год|года)?\s*$", re.I)),
    ("ru_g", re.compile(rf"[\s,]+{_Y}\s*(?:г\.|г|года|году|год)\s*$", re.I)),
    ("en_prep", re.compile(rf"[\s,]+(?:in|for|as of)\s+{_Y}\s*$", re.I)),
    ("zh_nian", re.compile(rf"\s*{_Y}\s*年度?\s*$")),
    ("bare", re.compile(rf"[\s,_]+{_Y}\s*$")),
)
#: OI-564 / R-118-29: the two extension forms, tested only after FORMS finds nothing (``decide(..., extended=True)``).
#: Group ``q`` is the whole parenthetical phrase (qualifier + year) that moves into scope verbatim.
EXT_FORMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # "(before 1938)", "(army until 1938)", "(March 18, 2020)": a qualifier, whitespace, the year, ")".
    ("paren_qualifier", re.compile(rf"\s*\(\s*(?P<q>[^()]*?[^\W\d_][^()]*?\s{_Y})\s*\)\s*$", re.I)),
    # "(post-2011)", "(pre–2005)": a LETTER-ended qualifier glued to the year by a dash, ")". A digit before the
    # dash is a range (FORMS' "range" refuses it first) or an identifier, never this form.
    ("hyphen_paren", re.compile(rf"\s*\(\s*(?P<q>[^()]*?[^\W\d_]\s*[-–—]\s*{_Y})\s*\)\s*$", re.I)),
)
EXT_FORM_NAMES = frozenset(name for name, _ in EXT_FORMS)
_YEAR_ANY = re.compile(_Y)
#: scope keys that NAME a year: every alias the compare-time table maps to "year", plus date-like keys whose value
#: carries the year as a substring.
_DATE_KEYS = frozenset({"date", "period", "fiscal_year", "fy", "дата", "период"})
_MIN_LETTERS = 2


def enabled(cfg: Any) -> bool:
    """``[claims].write_time_label_year_strip`` from the RAW toml (km.toml-only)."""
    toml = getattr(cfg, "toml", cfg)
    node = toml.get("claims") if isinstance(toml, dict) else None
    val = (node or {}).get("write_time_label_year_strip", STRIP_DEFAULT)
    if not isinstance(val, bool):
        raise ValueError(f"[claims].write_time_label_year_strip must be a boolean, got {val!r}")
    return val


def extended_enabled(cfg: Any) -> bool:
    """``[claims].write_time_label_year_strip_extended`` from the RAW toml (km.toml-only, OI-564)."""
    toml = getattr(cfg, "toml", cfg)
    node = toml.get("claims") if isinstance(toml, dict) else None
    val = (node or {}).get("write_time_label_year_strip_extended", EXT_DEFAULT)
    if not isinstance(val, bool):
        raise ValueError(
            f"[claims].write_time_label_year_strip_extended must be a boolean, got {val!r}"
        )
    return val


@dataclass(frozen=True)
class Decision:
    action: (
        str  # none | strip | strip_to_scope | refuse_range | refuse_scope_differs | refuse_empty
        # | refuse_qualifier_class (extension forms only, OI-564)
    )
    form: str | None = None
    label: str | None = None  # the stripped label (strip / strip_to_scope only)
    year: int | None = None
    #: OI-564: the verbatim parenthetical phrase an extension form moves into scope (None for the shipped forms)
    scope_value: str | None = None

    @property
    def strips(self) -> bool:
        return self.action in ("strip", "strip_to_scope")


def _year_keys(scope: dict) -> list[str]:
    out = []
    for k in scope:
        if not isinstance(k, str):
            continue
        if canonical_scope_key(k) == "year" or k.strip().casefold() in _DATE_KEYS:
            out.append(k)
    return out


def _collapse(v: Any) -> str:
    return " ".join(str(v).split()).casefold()


#: Fable c13 r1 MINOR-2: the QUALIFIER CLASS. The word right before the year must be a temporal / qualifying WORD; a unit,
#: currency, quarter / half / fiscal-period or model prefix ('USD 2019', 'km2 2019', 'per 1000 2019', 'Q4 2019', 'FY 2019',
#: 'Model 3 2019') is NOT a qualifier of the year and refuses (``refuse_qualifier_class``, label kept). Closed lower-case
#: deny set for the letter-only prefixes a guard cannot see by shape; shapes handle the rest (all-caps 2-4 letters,
#: any digit), with ONE exemption: a day-of-month after a month name ('March 18, 2020', '18 марта 2020' is not this form).
#: A period-ABBREVIATION qualifier ('c. 2019', 'ca. 2019', 'est. 2019', 'd. 1950') IS a qualifier: its trailing dot is
#: dropped before the word test (Fable c13 r2 MINOR-A).
_PREFIX_DENY = frozenset(
    {
        "per",
        "model",
        "version",
        "ver",
        "v",
        "q",
        "h",
        "fy",
        "cy",
        "km",
        "m",
        "kg",
        "t",
        "mt",
        "usd",
        "eur",
        "rub",
        "руб",
    }
)
_MONTHS = frozenset(
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec "
    "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
)


def _qualifier_class_ok(before_year: str) -> bool:
    """True when the token right before the year (``before_year`` = the phrase minus its year and dash glue) is a
    qualifying WORD — see :data:`_PREFIX_DENY`."""
    toks = before_year.replace("–", " ").replace("—", " ").replace("-", " ").split()
    if not toks:
        return False
    w = toks[-1]
    if any(ch.isdigit() for ch in w):
        # a day-of-month after a month name is a DATE, the one digit-bearing exemption
        day = w.rstrip(",")
        return (
            day.isdecimal()  # never isdigit: int('3²') raises (D-581)
            and 1 <= int(day) <= 31
            and len(toks) >= 2
            and toks[-2].rstrip(".,").casefold() in _MONTHS
        )
    # Fable c13 r2 MINOR-A: a period ABBREVIATION is a qualifier ('c. 2019', 'ca. 2019', 'est. 2019', 'd. 1950') —
    # its trailing dot is dropped before the word test.
    w = w.rstrip(".")
    if not w.isalpha():
        return False
    if w.isupper() and 2 <= len(w) <= 4:  # USD / EUR / FY / CY …
        return False
    return w.casefold() not in _PREFIX_DENY


def _decide_extended(s: str, scope: dict | None) -> Decision:
    for form, rx in EXT_FORMS:
        m = rx.search(s)
        if m is None:
            continue
        phrase = " ".join(m.group("q").split())
        years = _YEAR_ANY.findall(phrase)
        year = int(years[-1])
        if len(years) > 1:
            return Decision("refuse_range", form, year=year)
        if not _qualifier_class_ok(phrase[: phrase.rfind(years[-1])]):
            return Decision("refuse_qualifier_class", form, year=year)
        rest = s[: m.start()].rstrip(" ,_-–—:;")
        if sum(ch.isalpha() for ch in rest) < _MIN_LETTERS:
            return Decision("refuse_empty", form, year=year)
        keys = _year_keys(scope or {})
        if not keys:
            return Decision("strip_to_scope", form, rest, year, phrase)
        if any(_collapse(phrase) in _collapse((scope or {})[k]) for k in keys):
            return Decision("strip", form, rest, year, phrase)
        return Decision("refuse_scope_differs", form, year=year)
    return Decision("none")


def decide(label: str | None, scope: dict | None, *, extended: bool = False) -> Decision:
    """Pure: what the strip would do to one (label, scope). ``extended`` (OI-564) adds EXT_FORMS, tested only after
    the shipped FORMS find nothing — with it False the decision is the shipped rule's, byte for byte."""
    s = label or ""
    for form, rx in FORMS:
        m = rx.search(s)
        if m is None:
            continue
        if form == "range":
            return Decision("refuse_range", form)
        year = int(m.group(1))
        rest = s[: m.start()].rstrip(" ,_-–—:;")
        if sum(ch.isalpha() for ch in rest) < _MIN_LETTERS:
            return Decision("refuse_empty", form, year=year)
        keys = _year_keys(scope or {})
        if not keys:
            return Decision("strip_to_scope", form, rest, year)
        if any(str(year) in str((scope or {})[k]) for k in keys):
            return Decision("strip", form, rest, year)
        return Decision("refuse_scope_differs", form, year=year)
    if extended:
        return _decide_extended(s, scope)
    return Decision("none")


def staging_decisions(
    label: str | None, scope: dict | None, *, strip: bool, extended: bool
) -> tuple[Decision, Decision]:
    """resolve's per-claim pair ``(decision, ext_decision)``. ``decision`` — what the census's by_action / by_form record
    and what is applied when the base lever is on — is the EXTENDED rule only when BOTH levers are on, otherwise the BASE
    rule (Fable c13 r1 MINOR-3: with the extension lever on and the base lever off, by_action must stay the base rule's
    would-do; the extension's would-do is ``ext_decision``, counted in ext_by_*)."""
    ext = decide(label, scope, extended=True)
    return (ext if (strip and extended) else decide(label, scope)), ext


@dataclass
class LabelYearReport:
    """Per-document tally -> the ``claim.label_year_strip`` audit ref. Pure and DB-free."""

    seen: int = 0
    year_elsewhere: int = 0
    by_action: dict[str, int] = field(default_factory=dict)
    by_form: dict[str, int] = field(default_factory=dict)
    applied: int = 0
    examples: list[dict] = field(default_factory=list)
    flags: dict[str, bool] = field(default_factory=dict)
    #: OI-564: what the EXTENSION forms would do (or did), in every lever state — counted only for decisions an
    #: extension form reached (the shipped forms found nothing).
    ext_by_action: dict[str, int] = field(default_factory=dict)
    ext_by_form: dict[str, int] = field(default_factory=dict)

    def configure(self, *, strip: bool, extended: bool = False) -> None:
        self.flags = {"strip": bool(strip), "extended": bool(extended)}

    def record(
        self,
        claim: dict,
        d: Decision,
        *,
        applied: bool,
        label: str | None,
        ext: Decision | None = None,
    ) -> None:
        self.seen += 1
        if ext is not None and ext.form in EXT_FORM_NAMES:
            self.ext_by_action[ext.action] = self.ext_by_action.get(ext.action, 0) + 1
            self.ext_by_form[ext.form] = self.ext_by_form.get(ext.form, 0) + 1
        self.by_action[d.action] = self.by_action.get(d.action, 0) + 1
        if d.form:
            self.by_form[d.form] = self.by_form.get(d.form, 0) + 1
        elif _YEAR_ANY.search(label or ""):
            self.year_elsewhere += 1
        if applied:
            self.applied += 1
        if d.action != "none" and len(self.examples) < MAX_EXAMPLES:
            self.examples.append(
                {
                    "claim_id": str(claim.get("claim_id")),
                    "action": d.action,
                    "form": d.form,
                    "applied": bool(applied),
                }
            )

    def audit_ref(self, *, doc_id: Any, run_id: Any, rv: str) -> dict:
        return {
            "doc_id": str(doc_id),
            "run_id": str(run_id) if run_id else None,
            "resolver_version": rv,
            "label_year_strip_version": VERSION,
            "flags": dict(self.flags),
            "seen": self.seen,
            "applied": self.applied,
            "by_action": dict(self.by_action),
            "by_form": dict(self.by_form),
            "year_elsewhere": self.year_elsewhere,
            "examples": list(self.examples),
            "ext_by_action": dict(self.ext_by_action),
            "ext_by_form": dict(self.ext_by_form),
        }


#: the staging-record key carrying the extractor's own label on a stripped record (in memory only)
RECORD_KEY = "attribute_surface_extractor"


def apply_to_record(rec: dict, d: Decision) -> bool:
    """Apply a stripping decision IN PLACE (label, and scope for strip_to_scope). Returns True when applied."""
    if not d.strips or d.label is None:
        return False
    rec[RECORD_KEY] = rec.get("attribute_surface")
    rec["attribute_surface"] = d.label
    if d.action == "strip_to_scope":
        scope = dict(rec.get("scope") or {})
        # the F9 string form — see the module docstring; an extension form writes its verbatim phrase (OI-564)
        scope["year"] = d.scope_value if d.scope_value is not None else str(d.year)
        rec["scope"] = scope
    return True
