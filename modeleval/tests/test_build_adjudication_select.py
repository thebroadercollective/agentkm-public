"""build_adjudication: script class, owner-gold pool, en/ru proportional draw, zh over-draw + selection."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from packbuilder import build_adjudication as B


def side(name: str, *, aliases: tuple[str, ...] = (), quote: str = "q", n_claims: int = 1) -> dict[str, Any]:
    return {
        "entity_id": "e-" + name,
        "canonical_name": name,
        "entity_class": "instance",
        "entity_type": "equipment",
        "status": "active",
        "claim_count": n_claims,
        "description": "d",
        "identifiers": {},
        "aliases": [{"alias": a, "language": ""} for a in aliases],
        "claims": [
            {
                "doc_sha256": "0" * 64,
                "filename": "f.txt",
                "quote": quote,
                "attribute_surface": "a",
                "value_raw": "v",
            }
        ][:n_claims],
    }


def row(
    i: int,
    left: str,
    right: str,
    *,
    path: str = "middle_band",
    claims: int = 2,
    quote: str = "q",
    pair_script: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    from km.claims.adjudication.pair_key import pair_key_from_sides

    lft = side(left, quote=quote, n_claims=1 if claims else 0)
    rgt = side(right, quote=quote, n_claims=1 if claims else 0)
    r = {
        "item_id": f"00000000-0000-0000-0000-{i:012d}",
        "stratum": f"resolver:{path}",
        "decile": None,
        "score": 0.9,
        "decision_path": path,
        "source": "resolver",
        "combined_claims": claims,
        "left": lft,
        "right": rgt,
        "pair_key": pair_key_from_sides(lft, rgt),
        **extra,
    }
    if pair_script:
        r["pair_script"] = pair_script
    return r


def test_script_class_rules() -> None:
    assert B.script_class(row(1, "水泵", "pump")) == "zh"
    assert B.script_class(row(2, "pump", "Насос")) == "ru"
    r = row(3, "pump", "pump unit")
    r["left"]["aliases"] = [{"alias": "泵", "language": "zh"}]
    assert B.script_class(r) == "zh"  # an alias counts
    assert B.script_class(row(4, "pump", "pump unit", quote="насос подаёт воду")) == "mixed"
    assert B.script_class(row(5, "pump", "pump unit", quote="水泵")) == "en"  # quote-only Han is not zh
    assert B.script_class(row(6, "pump", "pump unit")) == "en"
    # Han beats Cyrillic
    assert B.script_class(row(7, "Насос", "水泵")) == "zh"


def test_han_class_pair_script_rule() -> None:
    r = row(1, "pump", "pump unit", pair_script="han")
    assert B.han_class(r, "names") == "en"
    assert B.han_class(r, "pair_script") == "zh"
    assert B.han_class(row(2, "pump", "x"), "pair_script") == "en"  # only journaled Han rows move


def test_signal_is_production_predicate() -> None:
    assert B.is_signal(row(1, "Pump", "Pump P-101"))  # token subset
    assert not B.is_signal(row(2, "Pump", "Valve"))


def _write_gold(root: Path, name: str, rows: list[tuple[dict[str, Any], str, str]]) -> None:
    d = root / name
    d.mkdir(parents=True)
    (d / "items.jsonl").write_text("".join(json.dumps(r) + "\n" for r, _, _ in rows), "utf-8")
    (d / "verdicts.jsonl").write_text(
        "".join(
            json.dumps({"pair_key": r["pair_key"], "verdict": v, "decided_at": t, "actor": "owner"}) + "\n"
            for r, v, t in rows
        ),
        "utf-8",
    )


def test_owner_gold_dedupes_by_pair_key_most_recent_wins(tmp_path: Path) -> None:
    a, b, c = row(1, "Pump", "Pump P-1"), row(2, "Насос", "Насос Н-1"), row(3, "Valve", "Gate")
    _write_gold(
        tmp_path, "gold-2026-08", [(a, "reject", "2026-08-20T00:00"), (b, "accept", "2026-08-20T00:01")]
    )
    _write_gold(
        tmp_path, "gold-2026-08-cert", [(a, "accept", "2026-08-21T00:00"), (c, "unsure", "2026-08-21T00:01")]
    )
    _write_gold(
        tmp_path, "gold-2026-08-cert-attempt2", [(b, "unsure", "2026-08-19T00:00")]
    )  # OLDER than set 1
    _write_gold(tmp_path, "gold-2026-08-dev", [(a, "accept", "x")])
    pool, census = B.load_owner_gold(tmp_path)
    got = {p.pair_key: p.gold for p in pool}
    assert got == {a["pair_key"]: "accept", b["pair_key"]: "accept", c["pair_key"]: "unsure"}
    assert census.union_rows == 5 and census.distinct_pair_keys == 3 and census.duplicates_resolved == 2
    assert {p.trust for p in pool} == {"human-gold"}
    assert census.by_script == {"en": 2, "ru": 1}


def test_owner_gold_subset_check_refuses(tmp_path: Path) -> None:
    a = row(1, "Pump", "Pump P-1")
    for n in B.GOLD_SETS:
        _write_gold(tmp_path, n, [(a, "accept", "t")] if n == "gold-2026-08" else [])
    _write_gold(tmp_path, "gold-2026-08-holdout", [(row(9, "x", "y"), "accept", "t")])
    with pytest.raises(B.BuildError, match="subset"):
        B.load_owner_gold(tmp_path)


def test_committed_owner_gold_census() -> None:
    pool, census = B.load_owner_gold()
    assert census.union_rows == 1020 and census.distinct_pair_keys == 1020
    assert census.by_script["ru"] == 287  # DESIGN §4.3: Cyrillic in name or alias
    assert sum(census.by_script.values()) == 1020
    enru, comp = B.select_en_ru(pool)
    assert len(enru["en"]) == len(enru["ru"]) == 200
    assert {p.script_class for p in enru["en"]} == {"en"} and {p.script_class for p in enru["ru"]} == {"ru"}
    assert enru == B.select_en_ru(list(reversed(pool)))[0]  # input-order independent


def _gold_pool(n: int, lang: str = "en", offset: int = 0) -> list[Any]:
    out = []
    for i in range(n):
        nm = f"Насос {i}" if lang == "ru" else f"Pump {i}"
        r = row(
            offset + i,
            nm,
            nm + (" unit" if i % 3 == 0 else "x"),
            path=("two_high_llm" if i % 5 == 0 else "middle_band"),
        )
        out.append(B.make_pair(r, "accept" if i % 4 == 0 else "reject", "human-gold"))
    return out


def test_proportional_draw_matches_pool_shares() -> None:
    pool = _gold_pool(400)
    got = B.select_proportional(pool, 100, cell=B.enru_cell, key=lambda p: p.pair_key, seed="s")
    assert len(got) == 100 and len({p.pair_key for p in got}) == 100
    pool_acc = sum(p.gold == "accept" for p in pool) / 400
    assert abs(sum(p.gold == "accept" for p in got) / 100 - pool_acc) <= 0.02
    assert abs(sum(p.signal for p in got) / 100 - sum(p.signal for p in pool) / 400) <= 0.02
    assert got == B.select_proportional(pool[::-1], 100, cell=B.enru_cell, key=lambda p: p.pair_key, seed="s")
    assert got != B.select_proportional(pool, 100, cell=B.enru_cell, key=lambda p: p.pair_key, seed="t")


def test_select_en_ru_refuses_a_short_pool() -> None:
    with pytest.raises(B.BuildError, match="pool"):
        B.select_en_ru(_gold_pool(50) + _gold_pool(300, "ru"), n=60)


# ---------------------------------------------------------------------------------------------- zh


def _zh(i: int, *, sig: bool, llm: bool, gold: str = "accept", trust: str = "silver") -> Any:
    left = f"水泵{i}"
    right = left + " 系统" if sig else f"阀门{i}"
    r = row(i, left, right, path="two_high_llm" if llm else "middle_band", pair_script="han")
    assert B.is_signal(r) == sig
    return B.make_pair(r, gold, trust)  # type: ignore[arg-type]


def test_select_zh_floors_and_owner_maximised() -> None:
    owner = [_zh(i, sig=False, llm=False, trust="human-gold") for i in range(150)]
    owner.append(_zh(150, sig=False, llm=False, gold="reject", trust="human-gold"))  # the confirmed FM
    silver = [_zh(1000 + i, sig=True, llm=True, gold="reject" if i % 2 else "accept") for i in range(30)]
    silver += [_zh(2000 + i, sig=True, llm=False, gold="reject") for i in range(40)]
    silver += [_zh(3000 + i, sig=False, llm=True, gold="reject") for i in range(40)]
    silver += [_zh(4000 + i, sig=False, llm=False, gold="reject") for i in range(40)]
    got, comp = B.select_zh(owner, silver, n=200, target_accept_share=0.3, seed="s")
    assert len(got) == 200 and comp["floors_met"]
    assert comp["signal"] >= 50 and comp["llm_decided"] >= 50
    # silver needed = 50 signal + 50 llm with 30 'both' -> 70 silver, so 130 owner (the max that fits)
    assert comp["silver_included"] == 70 and comp["owner_included"] == 130
    assert any(p.gold == "reject" and p.trust == "human-gold" for p in got)  # the FM is kept
    assert (
        got
        == B.select_zh(
            list(reversed(owner)), list(reversed(silver)), n=200, target_accept_share=0.3, seed="s"
        )[0]
    )


def test_select_zh_accept_share_steering_and_max_owner() -> None:
    silver = [
        _zh(i, sig=i % 2 == 0, llm=i % 3 == 0, gold="accept" if i % 2 else "reject") for i in range(400)
    ]
    got, comp = B.select_zh([], silver, n=200, target_accept_share=0.3, seed="s")
    assert comp["floors_met"] and abs(comp["accept_share"] - 0.3) <= 0.02
    owner = [_zh(5000 + i, sig=False, llm=False, trust="human-gold") for i in range(100)]
    _, c2 = B.select_zh(owner, silver, n=200, max_owner=20, seed="s")
    assert c2["owner_included"] == 20


def test_select_zh_infeasible_floors_reported() -> None:
    silver = [_zh(i, sig=False, llm=False) for i in range(300)]
    got, comp = B.select_zh([], silver, n=200, seed="s")
    assert len(got) == 200 and comp["floors_met"] is False


def test_select_zh_refuses_non_zh() -> None:
    with pytest.raises(B.BuildError):
        B.select_zh([], [B.make_pair(row(1, "Pump", "Valve"), "accept", "silver")], n=1)


def test_zh_overdraw_primary_secondary_and_exclusions() -> None:
    q = [
        row(i, f"水泵{i}", f"水泵{i} 系统" if i % 4 == 0 else f"阀门{i}", pair_script="han")
        for i in range(40)
    ]
    q += [
        row(100 + i, f"Pump {i}", f"Pump {i} unit" if i % 2 else f"Valve {i}", pair_script="han")
        for i in range(30)
    ]
    q.append(dict(q[0]))  # a duplicate pair_key
    chosen, census = B.zh_overdraw(q, n=50, exclude_keys=[q[1]["pair_key"]], seed="s")
    assert census["drawn"] == 50 and census["drawn_names_zh"] == 39
    assert census["drawn_secondary_pair_script_han"] == 11
    assert census["secondary_signal"] == 11  # signal first
    assert census["excluded"]["owner_judged"] == 1 and census["excluded"]["duplicate_pair_key"] == 1
    assert q[1]["pair_key"] not in {r["pair_key"] for r in chosen}
    only_primary, c2 = B.zh_overdraw(q, n=50, secondary=False, seed="s")
    assert c2["drawn"] == 40 and {B.script_class(r) for r in only_primary} == {"zh"}


def test_zh_overdraw_deterministic_under_reordering() -> None:
    q = [
        row(i, f"水泵{i}", f"阀门{i}", path=["middle_band", "two_high_llm"][i % 2], pair_script="han")
        for i in range(80)
    ]
    a, _ = B.zh_overdraw(q, n=30, seed="s")
    b, _ = B.zh_overdraw(list(reversed(q)), n=30, seed="s")
    assert [r["pair_key"] for r in a] == [r["pair_key"] for r in b]


# ---------------------------------------------------------------------------------------------- bundle


def make_bundle(root: Path, queue: list[dict[str, Any]], owner: list[dict[str, Any]] | None) -> Path:
    files: dict[str, dict[str, Any]] = {}
    for rel, rows in (("clone/han_queue.jsonl", queue), ("han/han_owner_pairs.jsonl", owner)):
        if rows is None:
            continue
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps({"_header": True}) + "\n" + "".join(json.dumps(r) + "\n" for r in rows), "utf-8"
        )
        files[rel] = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size}
    (root / "MANIFEST.json").write_text(json.dumps({"bundle_sha256": "f" * 64, "files": files}), "utf-8")
    return root


def test_owner_absent_warns_and_returns_none(tmp_path: Path) -> None:
    b = make_bundle(tmp_path, [row(1, "水泵", "阀门", pair_script="han")], None)
    msgs: list[str] = []
    assert B.load_han_owner(b, warn=msgs.append) is None
    assert msgs == [B.OWNER_MISSING_WARNING]
    assert len(B.load_han_queue(b)) == 1


def test_owner_present_dedupes_and_is_human_gold(tmp_path: Path) -> None:
    o1 = {
        **row(1, "水泵", "水泵 系统", pair_script="han"),
        "gold": "accept",
        "owner_decided_at": "2026-10-01",
    }
    o1b = {**o1, "item_id": "x", "gold": "reject", "owner_decided_at": "2026-10-02"}  # same pair_key, newer
    o2 = {
        **row(2, "pump", "pump unit", pair_script="han"),
        "gold": "accept",
        "owner_decided_at": "2026-10-01",
    }
    b = make_bundle(tmp_path, [], [o1, o1b, o2])
    got = B.load_han_owner(b)
    assert got is not None and len(got) == 2
    assert {p.trust for p in got} == {"human-gold"}
    assert {p.pair_key: p.gold for p in got}[o1["pair_key"]] == "reject"
    assert sorted(p.script_class for p in got) == ["en", "zh"]
    got_ps = B.load_han_owner(b, rule="pair_script")
    assert got_ps is not None and {p.script_class for p in got_ps} == {"zh"}


def test_bundle_sha_mismatch_refuses(tmp_path: Path) -> None:
    b = make_bundle(tmp_path, [row(1, "水泵", "阀门")], None)
    (b / "clone" / "han_queue.jsonl").write_text("{}\n", "utf-8")
    with pytest.raises(B.BuildError, match="sha"):
        B.load_han_queue(b)
