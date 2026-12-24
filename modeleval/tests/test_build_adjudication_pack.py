"""build_adjudication: frozen batches, production load check, pack write, canary pack."""

from __future__ import annotations

from pathlib import Path

import pytest

from kmeval.packs import Pack
from packbuilder import build_adjudication as B
from tests.test_build_adjudication_select import _gold_pool, row


def test_batches_are_eight_homogeneous_seeded() -> None:
    pool = _gold_pool(20)
    items = B.make_batches(pool, "en", seed="s")
    assert [len(i.pairs) for i in items] == [8, 8, 4]
    assert {i.language for i in items} == {"en"} and len({i.item_id for i in items}) == 3
    assert B.make_batches(pool[::-1], "en", seed="s") == items
    assert B.make_batches(pool, "en", seed="t") != items


def test_production_load_and_duplicate_item_ids() -> None:
    pool = _gold_pool(9)
    items = B.make_batches(pool, "en")
    assert B.check_production_load(items) == 9
    dup = B.make_pair({**row(1, "Pump 1", "Pump 1x"), "item_id": pool[0].item_id}, "accept", "human-gold")
    with pytest.raises(B.BuildError, match="duplicate"):
        B.check_production_load(B.make_batches([*pool, dup], "en"))


def test_write_pack_round_trip(tmp_path: Path) -> None:
    items = B.make_batches(_gold_pool(16), "en") + B.make_batches(_gold_pool(8, "ru", offset=500), "ru")
    root, m = B.write_adjudication_pack(
        tmp_path / "local-only" / "packs", items, km_sha="abc", source_bundle_sha="f" * 64
    )
    assert m.pack_id == f"kmeval-adjudication-v1-{m.items_sha256[:8]}" and root.name == m.pack_id
    assert m.counts == {"en/-/-": 2, "ru/-/-": 1}
    assert [d.id for d in m.deviations] == ["D7"]  # D8 only when zh pairs are present
    assert set(m.prompt_shas) == {"MERGE_SYSTEM_PROMPT", "adj_label_v1", "adj_adjudicate_v1"}
    assert m.budget_output_tokens == int(3 * 2 * 660 + 24 * 20_000 / 600 + 0.999)
    loaded = Pack(root)
    assert [i.item_id for i in loaded] == [i.item_id for i in items]
    with pytest.raises(B.BuildError, match="local-only"):
        B.write_adjudication_pack(tmp_path / "packs", items, km_sha="abc", source_bundle_sha=None)


def test_canary_pack_from_committed_files(tmp_path: Path) -> None:
    items, comp = B.canary_items()
    pairs = [p for i in items for p in i.pairs]
    assert comp["pairs"] == len(pairs) == 218 + 21
    assert all(i.canary for i in items) and {p.trust for p in pairs} == {"synthetic"}
    assert {p.gold for p in pairs} == {"accept", "reject"}
    for i in items:
        sc = {p.script_class for p in i.pairs}
        assert len(sc) == 1  # homogeneous in script class
        assert i.language == ("en" if sc == {"mixed"} else next(iter(sc)))
    root, m = B.write_adjudication_pack(
        tmp_path / "local-only" / "packs",
        items,
        km_sha="abc",
        source_bundle_sha=None,
        name="adjudication-canaries",
    )
    assert m.pack_id.startswith("kmeval-adjudication-canaries-v1-")
    assert len(Pack(root).items) == len(items)
