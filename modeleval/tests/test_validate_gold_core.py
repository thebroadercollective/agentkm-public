"""packbuilder.validate_gold: the generic anchor/schema/completeness core + the extract wave checks
(synthetic units only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from packbuilder import validate_gold as vg

TEXT = "The weir is 12 m high. The weir is old. Inflow: 3 m3/s in May.\n| gauge | 4.5 m |"
UNITS = {
    "u1": vg.UnitRef("u1", TEXT, "en", "text"),
    "u2": vg.UnitRef("u2", "Contents\nHome\nNext", "en", "text"),
    "u3": vg.UnitRef("u3", "Плотина имеет высоту 40 м.", "ru", "table"),
}


def fact(anchor: str, value: str, **kw: Any) -> dict[str, Any]:
    s = TEXT.find(anchor)
    return {
        "entity": kw.pop("entity", "weir"),
        "attribute": kw.pop("attribute", "height"),
        "value": value,
        "polarity": "affirms",
        "scope": {},
        "anchor": anchor,
        "anchor_start": kw.pop("s", s),
        "anchor_end": kw.pop("e", s + len(anchor)),
        "table_borne": kw.pop("table_borne", False),
        **kw,
    }


def test_occurrences_counts_overlaps() -> None:
    assert vg.occurrences("aaa", "aa") == [0, 1]
    assert vg.occurrences("abc", "") == []
    assert vg.occurrences("abcabc", "bc") == [1, 4]


def test_check_anchor_classes() -> None:
    ok = vg.check_anchor(TEXT, "12 m high", TEXT.find("12 m high"), TEXT.find("12 m high") + 9)
    assert ok.ok and not ok.repaired
    rep = vg.check_anchor(TEXT, "12 m high", 0, 3)
    assert rep.ok and rep.repaired and TEXT[rep.start : rep.end] == "12 m high"
    assert vg.check_anchor(TEXT, "12 m high", None, None).repaired
    assert vg.check_anchor(TEXT, "The weir is", 0, 11).reason == "not_unique"
    assert vg.check_anchor(TEXT, "13 m", 0, 4).reason == "not_found"
    assert vg.check_anchor(TEXT, "  ", 0, 2).reason == "empty"
    # whitespace and case are exact: a normalised copy is not found
    assert vg.check_anchor(TEXT, "12  m high", 0, 0).reason == "not_found"
    assert vg.check_anchor(TEXT, "12 M high", 0, 0).reason == "not_found"


def test_completeness_missing_duplicate_unknown() -> None:
    r = vg.Report()
    once, missing = vg.check_completeness(["a", "b", "c"], ["a", "b", "b", "z"], r)
    assert once == {"a"} and missing == {"c"}
    assert r.c["units_duplicate"] == 1 and r.c["units_unknown"] == 1 and r.c["units_missing"] == 1


def test_read_jsonl_counts_bad_lines(tmp_path: Path) -> None:
    p = tmp_path / "o.jsonl"
    p.write_text('{"a": 1}\nnot json\n[1]\n\n{"b": 2}\n', encoding="utf-8")
    recs, bad = vg.read_jsonl(p)
    assert len(recs) == 2 and bad == 2
    assert vg.read_jsonl(tmp_path / "absent.jsonl") == ([], 0)


def test_author_record_shapes() -> None:
    good = {"unit_id": "u1", "empty": False, "facts": [fact("12 m high", "12 m")]}
    assert vg.parse_closed(vg.AuthorRecord, good) is not None
    assert vg.parse_closed(vg.AuthorRecord, {**good, "extra": 1}) is None
    assert vg.parse_closed(vg.AuthorRecord, {"unit_id": "u1", "empty": False, "facts": []}) is None
    assert vg.parse_closed(vg.AuthorRecord, {"unit_id": "u2", "empty": True, "facts": []}) is None
    assert (
        vg.parse_closed(vg.AuthorRecord, {"unit_id": "u2", "empty": True, "empty_reason": "toc"}) is not None
    )
    assert vg.parse_closed(vg.AuthorRecord, {"unit_id": "u2", "empty": True, "empty_reason": "junk"}) is None
    assert vg.parse_closed(vg.AuthorRecord, {"unit_id": "u2", "refusal": "unreadable"}) is not None
    assert vg.parse_closed(vg.AuthorRecord, {**good, "refusal": "other"}) is None
    bad_pol = {"unit_id": "u1", "facts": [fact("12 m high", "12 m", polarity="maybe")]}
    assert vg.parse_closed(vg.AuthorRecord, bad_pol) is None
    blank = {"unit_id": "u1", "facts": [fact("12 m high", "12 m", entity="  ")]}
    assert vg.parse_closed(vg.AuthorRecord, blank) is None
    many = {"unit_id": "u1", "facts": [fact("12 m high", "12 m")] * 17}
    assert vg.parse_closed(vg.AuthorRecord, many) is None


def test_validate_authors_accepts_repairs_and_drops() -> None:
    recs = [
        {
            "unit_id": "u1",
            "facts": [
                fact("12 m high", "12 m"),
                fact("12 m high", "12 m"),  # duplicate
                fact(
                    "3 m3/s in May", "3 m3/s", attribute="inflow", entity="river inflow", s=0, e=1
                ),  # repaired
                fact("The weir is", "old", attribute="age"),  # not unique
                fact("is old", "ancient", attribute="age"),  # value not in anchor
                fact("| gauge | 4.5 m |", "4.5 m", entity="gauge", attribute="stage", table_borne=True),
            ],
        },
        {"unit_id": "u2", "empty": True, "empty_reason": "navigation", "facts": []},
        {"unit_id": "u3", "refusal": "unreadable"},
        {"unit_id": "zz", "empty": True, "empty_reason": "toc"},
    ]
    acc, rep = vg.validate_extract_authors(UNITS, recs, bad_json=1)
    c = rep["counts"]
    assert set(acc) == {"u1", "u2"}
    assert len(acc["u1"].facts) == 3 and acc["u2"].empty
    assert c["fact_drop_duplicate"] == 1 and c["fact_drop_anchor_not_unique"] == 1
    assert c["fact_drop_value_not_in_anchor"] == 1 and c["fact_offsets_repaired"] == 1
    assert c["refusal_unreadable"] == 1 and c["units_unknown"] == 1 and c["records_bad_json"] == 1
    assert c["soft_table_borne_on_text_chunk"] == 1 and c["table_borne_facts"] == 1
    assert c["soft_entity_not_verbatim"] == 1  # "river inflow" is not written in the text
    for f in acc["u1"].facts:
        assert TEXT[f["anchor_start"] : f["anchor_end"]] == f["anchor"]
    assert rep["per_language"]["ru"]["refusals"] == 1 and rep["per_language"]["ru"]["not_accepted"] == 1


def test_all_facts_invalid_is_not_accepted() -> None:
    recs = [{"unit_id": "u1", "facts": [fact("nope", "nope")]}]
    acc, rep = vg.validate_extract_authors(UNITS, recs)
    assert not acc and rep["counts"]["records_all_facts_invalid"] == 1
    assert rep["counts"]["units_missing"] == 2


def test_reports_never_carry_text() -> None:
    recs = [
        {"unit_id": "u1", "facts": [fact("12 m high", "12 m"), fact("bogus anchor", "bogus")]},
        {"unit_id": "u3", "facts": [{**fact("x", "x"), "anchor": "высоту 40 м", "value": "40 м"}]},
    ]
    _acc, rep = vg.validate_extract_authors(UNITS, recs)
    blob = json.dumps(rep, ensure_ascii=False)
    for needle in ("12 m", "weir", "высоту", "bogus", "u1", "u3"):
        assert needle not in blob


def test_reconcile_record_and_label_accounting() -> None:
    f = {**fact("12 m high", "12 m"), "sources": ["A1", "B1"], "basis": "both"}
    rec = {
        "unit_id": "u1",
        "empty": False,
        "facts": [f],
        "rejected": [{"source": "A2", "reason": "not_salient"}],
    }
    acc, rep = vg.validate_extract_reconcile(UNITS, [rec], {"u1": {"A1", "A2", "B1", "B2"}})
    assert set(acc) == {"u1"}
    assert rep["counts"]["labels_unaccounted"] == 1 and rep["counts"]["basis_both"] == 1
    assert rep["counts"]["rejected_not_salient"] == 1
    added_with_src = {**f, "basis": "added"}
    assert vg.parse_closed(vg.ReconcileRecord, {**rec, "facts": [added_with_src]}) is None
    bad_label = {**f, "sources": ["C1"]}
    assert vg.parse_closed(vg.ReconcileRecord, {**rec, "facts": [bad_label]}) is None
    added = {**f, "sources": [], "basis": "added"}
    assert vg.parse_closed(vg.ReconcileRecord, {**rec, "facts": [added]}) is not None
