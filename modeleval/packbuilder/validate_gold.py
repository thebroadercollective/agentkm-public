"""Code validation of every P3 gold wave (plan Rev 2 §5 item 1; DESIGN §5.1 "anchors are verified
deterministically").

Two layers:

* a GENERIC core every suite reuses: JSONL reading that never echoes a line, closed-schema parsing,
  :func:`check_anchor` (``text[s:e] == anchor`` AND the anchor occurs exactly once, overlapping matches
  counted; wrong offsets on a unique anchor are REPAIRED and counted), :func:`check_completeness`
  (every unit answered once, no unknown ids) and a counts-only :class:`Report`;
* the EXTRACT part: the key-fact author record (waves W-X1 / W-X2) and the reconcile record (W-X3).

Nothing here prints or returns corpus text in a report: reports are counts keyed by reason class.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

# ============================================================================================ generic core


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class UnitRef:
    """What the validator knows about one rendered unit (the text is checked against, never reported)."""

    unit_id: str
    text: str
    language: str
    kind: str = "text"


def occurrences(text: str, sub: str) -> list[int]:
    """Every start offset of ``sub`` in ``text``, OVERLAPPING matches included ("aa" in "aaa" -> [0, 1])."""
    if not sub:
        return []
    out: list[int] = []
    i = text.find(sub)
    while i != -1:
        out.append(i)
        i = text.find(sub, i + 1)
    return out


@dataclass(frozen=True)
class AnchorCheck:
    ok: bool
    start: int
    end: int
    repaired: bool = False
    reason: str | None = None  # empty | not_found | not_unique


def check_anchor(text: str, anchor: str, start: int | None, end: int | None) -> AnchorCheck:
    """``text[start:end] == anchor`` and the anchor is UNIQUE in ``text``. A unique anchor whose given
    offsets are wrong (or missing) is repaired to its one true position (``repaired=True``)."""
    if not anchor or not anchor.strip():
        return AnchorCheck(False, -1, -1, reason="empty")
    hits = occurrences(text, anchor)
    if not hits:
        return AnchorCheck(False, -1, -1, reason="not_found")
    if len(hits) > 1:
        return AnchorCheck(False, -1, -1, reason="not_unique")
    s = hits[0]
    e = s + len(anchor)
    return AnchorCheck(True, s, e, repaired=(start, end) != (s, e))


def read_jsonl(path: Path) -> tuple[list[dict[str, Any]], int]:
    """(records, n lines that were not a JSON object). A missing file reads as no records. Never echoes."""
    if not Path(path).is_file():
        return [], 0
    recs: list[dict[str, Any]] = []
    bad = 0
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(obj, dict):
            recs.append(obj)
        else:
            bad += 1
    return recs, bad


@dataclass
class Report:
    """Counts only. ``c`` = flat reason counters; ``per`` = per-language counters."""

    c: Counter[str] = field(default_factory=Counter)
    per: dict[str, Counter[str]] = field(default_factory=dict)

    def lang(self, lg: str, key: str, n: int = 1) -> None:
        self.per.setdefault(lg, Counter())[key] += n

    def as_dict(self) -> dict[str, Any]:
        return {
            "counts": dict(sorted(self.c.items())),
            "per_language": {k: dict(sorted(v.items())) for k, v in sorted(self.per.items())},
        }


def check_completeness(
    expected: Iterable[str], got: Sequence[str], report: Report, prefix: str = "units"
) -> tuple[set[str], set[str]]:
    """Every expected unit answered exactly once. Returns (answered-once ids, missing ids); counts
    ``<prefix>_missing``, ``<prefix>_duplicate`` (every copy past the first, and the unit is then
    treated as NOT answered — two different answers cannot be told apart) and ``<prefix>_unknown``."""
    exp = set(expected)
    n = Counter(got)
    report.c[f"{prefix}_expected"] += len(exp)
    report.c[f"{prefix}_unknown"] += sum(v for k, v in n.items() if k not in exp)
    dup = {k for k, v in n.items() if k in exp and v > 1}
    report.c[f"{prefix}_duplicate"] += sum(n[k] - 1 for k in dup)
    once = {k for k, v in n.items() if k in exp and v == 1}
    missing = exp - set(n)
    report.c[f"{prefix}_missing"] += len(missing)
    return once, missing


def parse_closed[M: BaseModel](model: type[M], rec: Mapping[str, Any]) -> M | None:
    try:
        return model.model_validate(dict(rec))
    except ValidationError:
        return None


# ============================================================================================ extract

EmptyReason = Literal["navigation", "boilerplate", "bibliography", "toc", "code_only", "no_factual_content"]
RefusalClass = Literal["unreadable", "other"]
RejectReason = Literal[
    "not_salient", "unsupported", "duplicate", "not_atomic", "anchor_invalid", "wrong_value"
]
Basis = Literal["both", "a_only", "b_only", "merged_edit", "added"]
MAX_FACTS_PER_CHUNK = 16


class AuthorFact(_Closed):
    entity: str = Field(min_length=1)
    attribute: str = Field(min_length=1)
    value: str = Field(min_length=1)
    polarity: Literal["affirms", "negates"] = "affirms"
    scope: dict[str, str] = Field(default_factory=dict)
    anchor: str = Field(min_length=1)
    anchor_start: int | None = None
    anchor_end: int | None = None
    table_borne: bool = False

    @field_validator("entity", "attribute", "value")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("blank")
        return v


class _ExtractRecord(_Closed):
    unit_id: str = Field(min_length=1)
    empty: bool = False
    empty_reason: EmptyReason | None = None
    refusal: RefusalClass | None = None

    def _shape(self, facts: Sequence[object]) -> None:
        if self.refusal is not None:
            if self.empty or facts or self.empty_reason:
                raise ValueError("a refusal carries no facts and no empty flag")
        elif self.empty:
            if facts or self.empty_reason is None:
                raise ValueError("an empty record carries an empty_reason and no facts")
        else:
            if not facts or self.empty_reason is not None:
                raise ValueError("a non-empty record carries >= 1 fact and no empty_reason")
        if len(facts) > MAX_FACTS_PER_CHUNK:
            raise ValueError("too many facts")


class AuthorRecord(_ExtractRecord):
    """One W-X1 / W-X2 line (rubric prompts/extract_keyfacts_v1.md)."""

    facts: list[AuthorFact] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> AuthorRecord:
        self._shape(self.facts)
        return self


class ReconcileFact(AuthorFact):
    sources: list[str] = Field(default_factory=list)  # author fact labels "A1", "B3", ...
    basis: Basis

    @model_validator(mode="after")
    def _check(self) -> ReconcileFact:
        if any(not (s[:1] in ("A", "B") and s[1:].isdigit()) for s in self.sources):
            raise ValueError("bad source label")
        if (self.basis == "added") != (not self.sources):
            raise ValueError("'added' iff no sources")
        return self


class Rejection(_Closed):
    source: str
    reason: RejectReason


class ReconcileRecord(_ExtractRecord):
    """One W-X3 line (rubric prompts/extract_reconcile_v1.md)."""

    facts: list[ReconcileFact] = Field(default_factory=list)
    rejected: list[Rejection] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> ReconcileRecord:
        self._shape(self.facts)
        return self


@dataclass
class AcceptedChunk:
    unit_id: str
    language: str
    empty: bool
    empty_reason: str | None
    refusal: str | None
    facts: list[dict[str, Any]]  # AuthorFact / ReconcileFact dumps with VERIFIED offsets


def _fact_key(f: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        " ".join(str(f["entity"]).casefold().split()),
        " ".join(str(f["attribute"]).casefold().split()),
        " ".join(str(f["value"]).split()),
        str(f["polarity"]),
    )


def check_facts(
    unit: UnitRef, facts: Sequence[AuthorFact], report: Report
) -> tuple[list[dict[str, Any]], int]:
    """Anchor-check, value-in-anchor check and de-duplication of one record's facts. Returns (kept facts
    with verified offsets, n dropped). Hard (drop): anchor empty / not found / not unique, value not
    verbatim inside the anchor, duplicate. Soft (counted only): entity not verbatim in the text,
    ``table_borne`` on a non-table chunk."""
    kept: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    dropped = 0
    for f in facts:
        report.c["facts_in"] += 1
        a = check_anchor(unit.text, f.anchor, f.anchor_start, f.anchor_end)
        if not a.ok:
            report.c[f"fact_drop_anchor_{a.reason}"] += 1
            dropped += 1
            continue
        if f.value not in f.anchor:
            report.c["fact_drop_value_not_in_anchor"] += 1
            dropped += 1
            continue
        d = f.model_dump()
        k = _fact_key(d)
        if k in seen:
            report.c["fact_drop_duplicate"] += 1
            dropped += 1
            continue
        seen.add(k)
        if a.repaired:
            report.c["fact_offsets_repaired"] += 1
        if f.entity not in unit.text:
            report.c["soft_entity_not_verbatim"] += 1
        if f.table_borne and unit.kind != "table":
            report.c["soft_table_borne_on_text_chunk"] += 1
        d.update(anchor_start=a.start, anchor_end=a.end)
        kept.append(d)
        report.c["facts_accepted"] += 1
    return kept, dropped


def _validate_extract(
    units: Mapping[str, UnitRef],
    records: Sequence[Mapping[str, Any]],
    model: type[AuthorRecord] | type[ReconcileRecord],
    report: Report,
    *,
    bad_json: int = 0,
) -> tuple[dict[str, AcceptedChunk], dict[str, Any]]:
    report.c["records_read"] += len(records) + bad_json
    report.c["records_bad_json"] += bad_json
    parsed: list[AuthorRecord | ReconcileRecord] = []
    for r in records:
        p = parse_closed(model, r)
        if p is None:
            report.c["records_schema_invalid"] += 1
            uid = r.get("unit_id")
            if isinstance(uid, str) and uid in units:
                report.lang(units[uid].language, "schema_invalid")
            continue
        parsed.append(p)
    once, _missing = check_completeness(units, [p.unit_id for p in parsed], report)
    accepted: dict[str, AcceptedChunk] = {}
    for p in parsed:
        if p.unit_id not in once:
            continue
        u = units[p.unit_id]
        if p.refusal is not None:
            report.c[f"refusal_{p.refusal}"] += 1
            report.lang(u.language, "refusals")
            continue
        if p.empty:
            report.c[f"empty_{p.empty_reason}"] += 1
            report.lang(u.language, "empty")
            report.lang(u.language, "accepted")
            accepted[p.unit_id] = AcceptedChunk(p.unit_id, u.language, True, p.empty_reason, None, [])
            continue
        facts, dropped = check_facts(u, p.facts, report)
        if not facts:
            report.c["records_all_facts_invalid"] += 1
            report.lang(u.language, "all_facts_invalid")
            continue
        if dropped:
            report.c["records_with_dropped_facts"] += 1
        if isinstance(p, ReconcileRecord):
            for f in facts:
                report.c[f"basis_{f['basis']}"] += 1
            for rj in p.rejected:
                report.c[f"rejected_{rj.reason}"] += 1
        report.lang(u.language, "accepted")
        report.lang(u.language, "facts", len(facts))
        report.lang(u.language, "table_borne_facts", sum(1 for f in facts if f["table_borne"]))
        report.c["table_borne_facts"] += sum(1 for f in facts if f["table_borne"])
        accepted[p.unit_id] = AcceptedChunk(p.unit_id, u.language, False, None, None, facts)
    for uid, u in units.items():
        report.lang(u.language, "units")
        if uid not in accepted:
            report.lang(u.language, "not_accepted")
    report.c["units_accepted"] += len(accepted)
    return accepted, report.as_dict()


def validate_extract_authors(
    units: Mapping[str, UnitRef],
    records: Sequence[Mapping[str, Any]],
    *,
    bad_json: int = 0,
) -> tuple[dict[str, AcceptedChunk], dict[str, Any]]:
    """Validate one author wave (W-X1 or W-X2) over ALL its shards' records. Returns (accepted chunks by
    unit id, counts report). A refused, schema-invalid, duplicated or all-facts-invalid unit is NOT
    accepted (it goes back to its shard or is dropped by the controller); counts say which."""
    return _validate_extract(units, records, AuthorRecord, Report(), bad_json=bad_json)


def validate_extract_reconcile(
    units: Mapping[str, UnitRef],
    records: Sequence[Mapping[str, Any]],
    labels: Mapping[str, set[str]] | None = None,
    *,
    bad_json: int = 0,
) -> tuple[dict[str, AcceptedChunk], dict[str, Any]]:
    """Validate the W-X3 reconcile records. ``labels`` = unit id -> the author fact labels rendered
    for it ("A1".."Bn"); when given, every label must be accounted for exactly once across kept
    ``sources`` and ``rejected`` (counted: ``labels_unaccounted``, ``labels_double``,
    ``labels_unknown``; soft — the anchors, not the bookkeeping, decide acceptance)."""
    report = Report()
    accepted, _ = _validate_extract(units, records, ReconcileRecord, report, bad_json=bad_json)
    if labels is not None:
        for r in records:
            p = parse_closed(ReconcileRecord, r)
            if p is None or p.unit_id not in labels:
                continue
            want = labels[p.unit_id]
            got = Counter([s for f in p.facts for s in f.sources] + [rj.source for rj in p.rejected])
            report.c["labels_unaccounted"] += len(want - set(got))
            report.c["labels_unknown"] += sum(v for k, v in got.items() if k not in want)
            report.c["labels_double"] += sum(v - 1 for k, v in got.items() if k in want and v > 1)
    return accepted, report.as_dict()
