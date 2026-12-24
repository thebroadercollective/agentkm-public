"""export_embeddings: vector parsing, local-only refusal, the doc_title drift guard and a read-only km_test
session.

DB tests run against ``km_test`` ONLY (never ``km``); they skip when /etc/km/env or the server is absent."""

from __future__ import annotations

import inspect
from pathlib import Path

import numpy as np
import pytest
import sqlalchemy as sa
from sqlalchemy import exc as sa_exc

from packbuilder import export_clone as ec
from packbuilder import export_embeddings as ee

ENV = Path("/etc/km/env")


def test_parse_vector_roundtrip() -> None:
    v = ee.parse_vector("[0.5,-1,2.25e-3]")
    assert v.dtype == np.float32 and v.tolist() == pytest.approx([0.5, -1.0, 0.00225])
    with pytest.raises(ValueError):
        ee.parse_vector("(1,2)")


def test_write_export_refuses_outside_local_only(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="local-only"):
        ee.write_export(tmp_path / "x", {}, {}, requested=0, docs=0, db="km_test")


def test_write_export_files_and_counts(tmp_path: Path) -> None:
    out = tmp_path / "local-only" / "embeddings"
    vecs = {"b": np.ones(ee.DIMS, dtype=np.float32), "a": np.zeros(ee.DIMS, dtype=np.float32)}
    meta = ee.write_export(out, vecs, {"d": "Title"}, requested=3, docs=1, db="km_test")
    z = np.load(out / "chunk_embeddings.npz")
    assert list(z["ids"]) == ["a", "b"] and z["mat"].shape == (2, ee.DIMS)
    assert meta["chunks_without_embedding"] == 1 and set(meta["files"]) == {
        "chunk_embeddings.npz",
        "doc_titles.json",
    }


def test_title_expression_is_the_composers() -> None:
    from km.retrieval import composer

    assert ee.TITLE_EXPR in str(composer._BLOCKS_SQL)  # pyright: ignore[reportPrivateUsage]


def test_export_never_builds_a_km_dsn() -> None:
    with pytest.raises(ec.ProductionRefused):
        ee.export(database="km", bundle=Path("/nonexistent"), candidates=Path("/nonexistent"), out=Path("/x"))


def test_export_reads_nothing_aggregated() -> None:
    src = inspect.getsource(ee)
    for agg in ("avg(", "sum(embedding", "AVG(", "SUM(embedding"):
        assert agg not in src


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


def test_reads_run_read_only_on_km_test(km_test_engine: sa.Engine) -> None:
    with ec.ro_connection(km_test_engine) as (conn, db):
        assert db == "km_test"
        assert ee.read_embeddings(conn, ["00000000-0000-0000-0000-000000000000"]) == {}
        assert ee.read_titles(conn, ["00000000-0000-0000-0000-000000000000"]) == {}
        assert conn.execute(sa.text("SHOW transaction_read_only")).scalar_one() == "on"
