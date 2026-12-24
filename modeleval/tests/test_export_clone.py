"""export_clone: refusal of ``km``, read-only sessions, predicates, the Han draw, and SQL drift guards.

DB tests run against ``km_test`` ONLY (never ``km``); they skip when /etc/km/env or the server is absent."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

from packbuilder import export_clone as ec

ENV = Path("/etc/km/env")


def test_dsn_for_refuses_km_without_connecting() -> None:
    with pytest.raises(ec.ProductionRefused):
        ec.dsn_for("km", base="postgresql://u:p@h:5432/km_ui")


def test_dsn_for_swaps_database_only() -> None:
    got = ec.dsn_for("km_ui", base="postgresql://u:p@h:5432/km")
    assert got == "postgresql+psycopg://u:p@h:5432/km_ui"


@pytest.fixture
def km_test_engine() -> sa.Engine:
    if not ENV.is_file():
        pytest.skip("/etc/km/env not readable")
    eng = ec.ro_engine(ec.dsn_for("km_test"))
    try:
        with eng.connect() as c:
            assert c.execute(sa.text("SELECT current_database()")).scalar_one() == "km_test"
    except sa_exc.OperationalError as exc:  # pragma: no cover - environment
        pytest.skip(f"km_test unreachable: {exc}")
    return eng


def test_guard_reads_the_reached_database(km_test_engine: sa.Engine) -> None:
    with ec.ro_connection(km_test_engine) as (_conn, db):
        assert db == "km_test"
    # the refusal path, exercised on km_test by naming it refused (the check is current_database(), not
    # the DSN)
    with pytest.raises(ec.ProductionRefused, match="km_test"):
        with ec.ro_connection(km_test_engine, refused={"km_test"}):
            pass


def test_session_is_read_only_with_timeout(km_test_engine: sa.Engine) -> None:
    with ec.ro_connection(km_test_engine) as (conn, _db):
        assert conn.execute(sa.text("SHOW transaction_read_only")).scalar_one() == "on"
        assert conn.execute(sa.text("SHOW statement_timeout")).scalar_one() == "1min"
        with pytest.raises(sa_exc.DBAPIError, match="read-only"):
            conn.execute(sa.text("CREATE TEMP TABLE kmeval_should_fail (x int)"))


def test_export_refuses_non_local_only_out(tmp_path: Path, km_test_engine: sa.Engine) -> None:
    with pytest.raises(ValueError, match="local-only"):
        ec.export_clone(km_test_engine, tmp_path / "m.json", tmp_path / "out")


@pytest.mark.parametrize(
    ("row", "ok"),
    [
        ({"provenance": "documents", "bucket": "A"}, True),
        ({"provenance": "documents", "pair_role": "digital"}, True),
        ({"provenance": "scan-converted", "pair_role": "scan", "scan_of": "x"}, False),
        ({"provenance": "zh-scan-converted"}, False),
        ({"provenance": "synthetic", "bucket": "E"}, False),
        ({"provenance": "documents-run", "bucket": "D"}, False),
        ({"provenance": "x", "bucket": "T4"}, False),
    ],
)
def test_candidate_predicate(row: dict, ok: bool) -> None:
    assert ec.born_digital_non_synthetic(row) is ok


def _chunk(**kw: object) -> dict:
    base = {
        "chunk_id": "c",
        "doc_id": "d",
        "seq": 0,
        "kind": "text",
        "language": "en",
        "section_path": None,
        "text": "t",
        "char_start": 0,
        "char_end": 1,
        "token_count": 1,
        "page": None,
        "quoted": False,
        "extract_eligible": True,
        "retrievable": True,
        "graphic_dropped": False,
        "code_share": 0.0,
    }
    return {**base, **kw}


@pytest.mark.parametrize(
    ("kw", "ok"),
    [
        ({}, True),
        ({"kind": "table"}, True),
        ({"kind": "visual"}, False),
        ({"quoted": True}, False),
        ({"extract_eligible": False}, False),
        ({"retrievable": False}, False),
    ],
)
def test_chunk_eligibility_is_the_production_conjunction(kw: dict, ok: bool) -> None:
    rec = ec.chunk_record(_chunk(**kw), "s" * 64)
    assert rec["production_extract_eligible"] is ok
    assert {"quoted", "extract_eligible", "retrievable", "kind_eligible"} <= rec.keys()


def test_production_chunk_predicate_unchanged() -> None:
    """Drift guard: the conjunction above is load_extract_doc's WHERE clause."""
    from km.claims import extract

    src = inspect.getsource(extract.load_extract_doc)
    assert "kind = ANY(:kinds) AND NOT quoted" in src and "AND extract_eligible AND retrievable" in src
    assert extract.ELIGIBLE_KINDS == ("text", "table")


def test_the_exported_list_is_the_one_km_offers(monkeypatch: pytest.MonkeyPatch) -> None:
    """OI-1369: no copy of km's registry read. Over one store's answer the export and km's loader give one
    list, and both ask km's reader the same question."""
    from km.claims import attribute_candidates, extract

    asked: list[tuple[object, ...]] = []

    def reader(*args: object) -> tuple[list[dict], dict]:
        asked.append(args)
        rows = [
            {
                "canonical_name": n,
                "value_type": "quantity",
                "canonical_unit": None,
                "aliases": [],
                "claim_count": c,
            }
            for n, c in (("rated flow", 3), ("flow", 9), ("colour", 40), ("mass", 1))
        ]
        return rows, {"n_evidenced": 2, "filler_read": True}

    monkeypatch.setattr(attribute_candidates, "load_candidates", reader)
    ext = {**extract._EXT_DEFAULTS, "known_attributes_cap": 3}
    conn: Any = object()
    chunks = [_chunk(text="The rated flow is 5 m3/h."), _chunk(text="Its mass is 9 kg.")]
    got = ec.known_attributes_for_doc(conn, chunks, ext)
    assert got == extract._load_known_attributes(conn, ext, [c["text"] for c in chunks], ["en", "en"])
    assert asked[0] == asked[1]
    assert [a["canonical_name"] for a in got[0]] == ["flow", "rated flow", "mass"]
    assert got[1]["filler_read"] is True


def test_the_export_reads_the_store_read_only(km_test_engine: sa.Engine) -> None:
    from km.claims import extract

    with ec.ro_connection(km_test_engine) as (conn, _db):
        ec.known_attributes_for_doc(conn, [_chunk(text="rated flow")], dict(extract._EXT_DEFAULTS))


def _cand(i: int, *, stratum: str, signal: bool) -> ec.HanCandidate:
    source, path = stratum.split(":")
    return ec.HanCandidate(
        item_id=f"{i:08d}-0000-0000-0000-000000000000",
        ref={},
        impact=0.0,
        l_name="a",
        r_name="b",
        combined_claims=2,
        source=source,
        decision_path=path,
        signal=signal,
    )


def test_han_draw_caps_reserves_and_is_deterministic() -> None:
    pop = (
        [_cand(i, stratum="relate:two_high_llm", signal=False) for i in range(500)]
        + [_cand(1000 + i, stratum="resolver:middle_band", signal=False) for i in range(700)]
        + [_cand(3000 + i, stratum="resolver:middle_band", signal=True) for i in range(90)]
        + [_cand(4000 + i, stratum="resolver:year_veto", signal=False) for i in range(3)]
    )
    a, census = ec.stratified_han_draw(pop, cap=300)
    b, _ = ec.stratified_han_draw(list(reversed(pop)), cap=300)
    assert [c.item_id for c in a] == [c.item_id for c in b]
    assert len(a) == 300 and len({c.item_id for c in a}) == 300
    assert sum(c.signal for c in a) == 90  # the signal group's whole population fits its third
    assert sum(c.llm_decided and not c.signal for c in a) >= 100
    assert sum(c.decision_path == "year_veto" for c in a) == 3  # the per-stratum floor keeps rare strata
    assert census["population"] == len(pop)


def test_han_draw_takes_everything_under_cap() -> None:
    pop = [_cand(i, stratum="resolver:llm_new", signal=bool(i % 2)) for i in range(20)]
    got, _ = ec.stratified_han_draw(pop, cap=600)
    assert len(got) == 20


def test_largest_remainder_exact_quota() -> None:
    alloc = ec._largest_remainder({"a": 100, "b": 50, "c": 3}, 60, 5)
    assert sum(alloc.values()) == 60 and alloc["c"] == 3 and alloc["a"] > alloc["b"]
