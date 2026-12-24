"""kmeval.degrade: synthesized known-worse outputs (owner ruling R-139-13) are deterministic and realistic."""

from __future__ import annotations

from kmeval.degrade import degrade

_CLAIM = {
    "entity_surface": "Dam",
    "attribute_surface": "height",
    "value_raw": "24.5 m",
    "polarity": "affirms",
}
EXTRACT = {"payloads": {"c1": {"claims": [{**_CLAIM, "language": "en"} for _ in range(40)]}}}
GENERATE = {"answer_language": "en", "markdown": "\n".join(f"- Fact {i} is 12 m [1]" for i in range(40))}
ADJ = {
    "streams": {
        "final": [{"item_id": f"p{i}", "action": "reject", "confidence": 1.0} for i in range(40)],
        "firstpass": [{"item_id": f"p{i}", "action": "reject"} for i in range(40)],
    }
}


def test_deterministic_and_zero_severity_is_identity() -> None:
    for suite, out in (("extract", EXTRACT), ("generate", GENERATE), ("adjudication", ADJ)):
        assert degrade(suite, out, 0.0, 1, "i") == out
        assert degrade(suite, out, 0.5, 1, "i") == degrade(suite, out, 0.5, 1, "i")
        assert degrade(suite, out, 0.5, 1, "i") != out


def test_extract_omits_and_corrupts() -> None:
    cl = degrade("extract", EXTRACT, 0.5, 7, "i")["payloads"]["c1"]["claims"]
    assert 0 < len(cl) < 40
    assert any(
        c["value_raw"] != "24.5 m" or c["polarity"] != "affirms" or c["entity_surface"] != "Dam" for c in cl
    )


def test_generate_keeps_citations_on_changed_lines() -> None:
    md = degrade("generate", GENERATE, 0.5, 7, "i")["markdown"]
    lines = md.split("\n")
    assert len(lines) != 40 or md != GENERATE["markdown"]
    assert all("[1]" in ln for ln in lines)


def test_adjudication_flips_confidently_and_consistently() -> None:
    d = degrade("adjudication", ADJ, 0.25, 7, "i")["streams"]
    flipped = {r["item_id"] for r in d["final"] if r["action"] == "merge"}
    assert 0 < len(flipped) < 40
    assert all(r["confidence"] >= 0.9 for r in d["final"] if r["item_id"] in flipped)
    assert {r["item_id"] for r in d["firstpass"] if r["action"] == "merge"} == flipped


def test_generate_sentence_grain_keeps_ordinals_citations_and_an_answer() -> None:
    """Review p6r3 MAJOR-R3-1: statements are hit one by one, list ordinals never move, citations are never
    relocated together, and an answer is never emptied."""
    md = (
        "The dam was completed in 1936 [1]. Its crest is 379 m long [2].\n"
        "1. The dam is 221 m high [1]\n2. It has 17 units [3]"
    )
    for seed in range(40):
        out = degrade("generate", {"markdown": md, "answer_language": "en"}, 0.6, seed, "i")["markdown"]
        for ln in out.split("\n"):
            if ln[:2] in ("1.", "2."):
                assert ln[:3] in ("1. ", "2. ")  # the ordinal itself is untouched
        assert "[1] [2]" not in out  # citations are never relocated together
    one = {"markdown": "Only statement [1].", "answer_language": "en"}
    assert all(degrade("generate", one, 1.0, s, "x")["markdown"].strip() for s in range(50))
    year = {"markdown": "Built in 1936 [1].", "answer_language": "en"}
    for s in range(60):
        y = degrade("generate", year, 1.0, s, "y")["markdown"]
        assert "1936" in y or any(f"19{n}" in y for n in range(27, 46))  # a year moves by 1-9 at most


def test_extract_judge_plants_rescues_on_unjudged_claims_only() -> None:
    claims = [{**_CLAIM, "support": {"tier": "sentence"}, "sighting_passes": [1, 2]} for _ in range(40)]
    claims[0]["support"] = {"tier": "judge:sentence", "judge": {"acted": True}}  # already rescued
    claims[1]["support"] = {"tier": "sentence", "judge": {"acted": False}}  # asked, not acted
    out = {"payloads": {"c1": {"claims": claims}}, "doc_counters": {"raw_claims": 80}}
    assert degrade("extract", out, 0.0, 1, "i", kind="extract-judge") == out
    d = degrade("extract", out, 0.5, 1, "i", kind="extract-judge")
    assert d == degrade("extract", out, 0.5, 1, "i", kind="extract-judge")
    got = d["payloads"]["c1"]["claims"]
    assert got[0] == claims[0] and got[1] == claims[1]
    planted = [c for c in got[2:] if (c["support"].get("judge") or {}).get("planted") == "known-worse"]
    assert 0 < len(planted) < 38 and all(c["support"]["tier"] == "judge:sentence" for c in planted)
    assert [{k: c[k] for k in _CLAIM} for c in got] == [{k: c[k] for k in _CLAIM} for c in claims]
    assert d["doc_counters"] == out["doc_counters"]
    assert degrade("extract", out, 0.5, 1, "i") != d  # the default extract degrader is unchanged
