"""The merging pairs' builder (OI-1361): production packs a pair, the pack file keeps it, and a request made
from the file is the one production makes from the store. The store half needs a km_test database and is
skipped without one."""

from __future__ import annotations

import dataclasses
import json
import os
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from kmeval.packs import AdjudicationItem, PairRec
from kmeval.testing import StubServer
from packbuilder import build_adjudication as BA
from packbuilder import build_link as BL
from packbuilder import link_store as LS

pytestmark = pytest.mark.usefixtures("clear_canaries")
REAL_CLEAR = BL.CLEAR

SHA = {"en": "a" * 64, "zh": "b" * 64}
CHUNKS = {
    "en": "Pump P-17 has a rated flow of 120 m3/h. The Pump P17 was serviced in May.",
    "zh": "离心泵 P-17 的额定流量为 120 立方米每小时。离心泵 P17 于五月检修。",
}
PAIRS = {
    "en": (("Pump P-17", "Pump P-17 has a rated flow"), ("Pump P17", "The Pump P17 was serviced in May")),
    "zh": (("离心泵 P-17", "离心泵 P-17 的额定流量为 120"), ("离心泵 P17", "离心泵 P17 于五月检修")),
}


def _side(lang: str, name: str, quote: str, sha: str, file: str) -> dict[str, Any]:
    claim = {
        "quote": quote,
        "attribute_surface": "a",
        "value_raw": quote,
        "filename": file,
        "doc_sha256": sha,
    }
    return {
        "entity_id": f"00000000-0000-0000-0000-{sum(name.encode()):012d}",
        "canonical_name": name,
        "entity_class": "instance",
        "entity_type": "equipment",
        "status": "active",
        "claim_count": 1,
        "description": "",
        "identifiers": {},
        "aliases": [{"alias": name, "language": lang}],
        "claims": [claim],
    }


def _pair(lang: str, sha: str | None = None, gold: str = "accept") -> PairRec:
    a, b = PAIRS[lang]
    files = (f"{lang}.txt", f"{lang}.txt" if sha is None else f"{lang}-other.txt")
    row = {
        "item_id": f"i-{lang}",
        "left": _side(lang, *a, SHA[lang] if sha is None else sha, files[0]),
        "right": _side(lang, *b, SHA[lang] if sha is None else sha, files[1]),
    }
    return PairRec.model_validate(
        {
            "item_id": f"i-{lang}",
            "pair_key": f"k-{lang}",
            "row": row,
            "gold": gold,
            "trust": "human-gold",
            "script_class": lang,
            "signal": False,
            "combined_claims": 2,
        }
    )


def _bundle(root: Path) -> LS.Bundle:
    (root / "clone").mkdir(parents=True)
    docs = [
        {"sha256": SHA[x], "doc_id": f"00000000-0000-0000-0000-00000000000{i}", "source_type": "techdoc"}
        for i, x in enumerate(SHA, 1)
    ]
    chunks = [
        {
            "chunk_id": f"00000000-0000-0000-0001-00000000000{i}",
            "doc_sha256": SHA[x],
            "seq": 0,
            "kind": "text",
            "language": x,
            "page": None,
            "text": CHUNKS[x],
            "production_extract_eligible": True,
        }
        for i, x in enumerate(SHA, 1)
    ]
    for name, rows in (("docs", docs), ("chunks", chunks)):
        (root / "clone" / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return LS.Bundle(root, SHA.values())


@pytest.fixture
def db() -> Any:
    url = os.environ.get("KM_DATABASE_URL", "")
    if not LS.TEST_DB.match(url.rsplit("/", 1)[-1].split("?")[0]):
        pytest.skip("no km_test database")
    eng = BL.engine()
    yield eng
    eng.dispose()


@pytest.fixture
def toml() -> dict[str, Any]:
    import tomllib

    return tomllib.loads((BA.REPO / "km.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("bare", [False, True])
@pytest.mark.parametrize("lang", ["en", "zh"])
def test_the_frozen_request_is_the_stores(
    db: Any, toml: dict[str, Any], lang: str, bare: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``bare``: the first question leaves the facts out ([graph.link].first_without_claims)."""
    from kmeval.suites import run_item_for
    from kmeval.suites.base import SuiteContext
    from kmeval.testing.stub_llm import km_client_for

    toml["graph"]["link"]["first_without_claims"] = ["en", "zh"] if bare else []
    bundle, pair = _bundle(tmp_path / "b"), _pair(lang)
    with BL.stated_model():
        with BL.test_store(db) as conn:
            reason, asked = BL.ask_one(conn, bundle, pair, lang, toml)
        assert reason == "asked" and asked is not None
        path = tmp_path / "pairs.jsonl"
        BL._write(path, [BL._as_row(asked)])
        (back,) = BL.load_pairs(path)
        assert back.pair.row == {} and back.mentions == asked.mentions and back.order == asked.order
        (item,) = BL.batches([back], canary=False)
        item = AdjudicationItem.model_validate(json.loads(json.dumps(item.model_dump(), sort_keys=True)))

        monkeypatch.setenv("KM_SYSTEM_PHASE", "retrieval")
        toml["system"]["phase"] = "retrieval"
        with StubServer() as s:
            llm, cfg = km_client_for(s.base_url + "/v1", monkeypatch)
            cfg = dataclasses.replace(cfg, toml={**cfg.toml, "graph": toml["graph"]})
            run_item_for("adjudication")(item, SuiteContext(cfg=cfg, llm=llm, item_dir=tmp_path, run_id="r"))
            ours = list(s.requests)
            with BL.test_store(db) as conn:
                seeded = LS.seed(conn, bundle, pair.row, lang, toml, LS.attribute(conn))
                BL.plan_store(conn, [seeded], toml, llm)
            theirs = s.requests[len(ours) :]
            llm.close()
    assert ours and ours == theirs
    shown = json.loads(ours[0]["messages"][1]["content"])[0]
    names = {p["name"] for w in ("left", "right") for p in shown[w]["passages"]}
    assert names == {n for n, _q in PAIRS[lang]}
    assert [bool(shown[w]["claims"]) for w in ("left", "right")] == [not bare] * 2


def test_why_a_pair_is_left_out(db: Any, toml: dict[str, Any], tmp_path: Path) -> None:
    bundle = _bundle(tmp_path / "b")
    silent = _pair("en")
    silent.row["left"]["claims"] = []
    odd = _pair("en")
    odd.row["left"]["entity_class"] = "class"
    far = _pair("en")
    far.row["right"].update(canonical_name="Zebra", aliases=[{"alias": "Zebra", "language": "en"}])
    far.row["right"]["claims"][0].update(quote="Zebra stripes", doc_sha256="c" * 64)
    with BL.stated_model(), BL.test_store(db) as conn:
        assert BL.ask_one(conn, bundle, silent, "en", toml) == ("no_passage", None)
        assert BL.ask_one(conn, bundle, odd, "en", toml) == ("not_a_row", None)
    with BL.stated_model(), BL.test_store(db) as conn:
        assert BL.ask_one(conn, bundle, far, "en", toml) == ("not_proposed", None)


def test_nothing_stays_in_the_database(db: Any, toml: dict[str, Any], tmp_path: Path) -> None:
    import sqlalchemy as sa

    count = sa.text("SELECT count(*) FROM km.entities WHERE canonical_name = 'Pump P17'")
    with BL.stated_model(), BL.test_store(db) as conn:
        BL.ask_one(conn, _bundle(tmp_path / "b"), _pair("en"), "en", toml)
        assert conn.execute(count).scalar_one() == 1
    with db.connect() as conn:
        assert conn.execute(count).scalar_one() == 0


def test_two_files_without_a_hash_are_two_documents() -> None:
    """The canaries name files and give no hash: one shared document would show both sides one file name."""
    row = _pair("en", sha="").row
    left, right = (LS._sha(row[w]["claims"][0]) for w in ("left", "right"))
    assert left != right and len(left) == 64


def _asked(k: int, lang: str = "en") -> BL.Asked:
    from tests.packs.make_trivial import link_of

    # the even ones are known to be different: another name, and the text says so
    link = link_of(f"Unit {k}", f"Unit-{k}" if k % 2 else f"Tank-{k}", lang)
    link["passages"] = {"left": {"quote": 1}, "right": {"quote": 1}}
    pair = _pair(lang, gold="accept" if k % 2 else "reject").model_copy(
        update={"item_id": f"i{k}", "pair_key": f"k{k}", "link": link}
    )
    return BL.Asked(pair, lang, ((k,), (k,)), frozenset({("chunk", f"n{k // 2}")}))


def test_batches_never_mix_languages_or_share_a_mention() -> None:
    kept = [_asked(k) for k in range(20)] + [_asked(k, "zh") for k in range(20, 23)]
    items = BL.batches(kept, canary=False)
    assert sum(len(i.pairs) for i in items) == 23 and all(len(i.pairs) <= BL.BATCH for i in items)
    at = {a.pair.item_id: a for a in kept}
    for i in items:
        assert {at[p.item_id].language for p in i.pairs} == {i.language}
        ks = [int(p.item_id[1:]) for p in i.pairs]
        assert ks == sorted(ks)  # the order production's plan asks them in
        assert len({k // 2 for k in ks}) == len(ks)
    assert BL.batches(kept, canary=False) == items


def test_label_round_from_the_link_evidence(tmp_path: Path) -> None:
    """The two blind readers see the passages, and never the former label."""
    out = tmp_path / "local-only" / "L3d"
    main, canaries = [_asked(k) for k in range(12)], [_asked(k) for k in range(100, 130)]
    BL.stage(main, canaries, out)
    key = json.loads((out / "key" / "a1-key.json").read_text(encoding="utf-8"))
    units = {uid for uid, u in key["units"].items()}
    assert {u["pair_key"] for u in key["units"].values()} == {a.pair.pair_key for a in main}
    assert {c["expected"] for c in key["controls"].values()} == {"same", "different"}
    for which in ("a", "b"):
        seen = set()
        for f in sorted((out / "out" / f"A1-{which}").glob("*.render.jsonl")):
            text = f.read_text(encoding="utf-8")
            assert "accept" not in text and "reject" not in text and "human-gold" not in text
            for r in map(json.loads, text.splitlines()):
                assert set(r) == {"unit_id", "left", "right"} and r["left"]["passages"][0]["text"]
                seen.add(r["unit_id"])
        assert units < seen  # every pair, and controls beside them
    prompt = (out / "out" / "A1-a" / "shard-01.prompt.md").read_text(encoding="utf-8")
    assert "adj_label_v2" in prompt and "`passages`" in prompt


def _read(out: Path, which: str, label: Any) -> None:
    """A reader: ``label(unit)`` for every unit of a wave."""
    for f in sorted((out / "out").glob(f"{which}/*.render.jsonl")):
        units = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
        rows = [{"unit_id": u["unit_id"], "label": label(u), "basis": "other", "note": "x"} for u in units]
        f.with_name(f.name.replace(".render.", ".labels.")).write_text("\n".join(map(json.dumps, rows)))


def _right(u: dict[str, Any]) -> str:
    return "different" if u["right"]["name"].startswith("Tank") else "same"


def _staged(tmp: Path, *more: str) -> Path:
    out = tmp / "local-only" / "L3d"
    out.mkdir(parents=True, exist_ok=True)
    BL._write(out / BL.PAIRS, [BL._as_row(_asked(k)) for k in range(12)])
    BL._write(out / BL.CANARIES, [BL._as_row(_asked(k)) for k in range(100, 130)])
    (out / "pairs-report.json").write_text(json.dumps({"source_bundle_sha": "s"}))
    assert BL.main(["stage", "--out", str(out), *more]) == 0
    return out


def test_the_label_round_ends_in_items(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """stage -> labels -> reconcile -> labels -> finish, through the command line; ``unsure`` is dropped."""
    out = _staged(tmp_path)
    _read(out, "A1-a", _right)
    _read(out, "A1-b", lambda u: "unsure" if u["left"]["name"] == "Unit 0" else _right(u))
    assert BL.main(["reconcile", "--out", str(out)]) == 0
    _read(out, "A2", lambda _u: "unsure")
    assert BL.main(["finish", "--out", str(out)]) == 0
    items = [AdjudicationItem.model_validate_json(x) for x in (out / BL.ITEMS).read_text().splitlines()]
    main = {p.pair_key: (p.gold, p.trust) for i in items if not i.canary for p in i.pairs}
    assert main == {f"k{k}": ("accept" if k % 2 else "reject", "silver") for k in range(1, 12)}
    assert sum(len(i.pairs) for i in items if i.canary) == 30
    report = json.loads((out / BL.REPORT).read_text())
    assert report["labels"]["dropped_unsure"] == 1 and report["source_bundle_sha"] == "s"
    assert report["labels"]["moved"] == {"accept->same": 6, "reject->different": 5, "reject->unsure": 1}
    capsys.readouterr()


@pytest.mark.parametrize(("wrong", "refused"), [(0, False), (1, False), (2, True)])
def test_a_pass_is_refused_under_15_of_16(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: int, refused: bool
) -> None:
    out = tmp_path / "local-only" / "L3d"
    known = [_asked(k) for k in range(100, 130)]
    monkeypatch.setattr(BA, "stage_labels", partial(BA.stage_labels, controls_per_shard=16))
    BL.stage([_asked(k) for k in range(12)], known, out)
    key = json.loads((out / "key" / "a1-key.json").read_text())
    shown = [u for u, c in key["controls"].items() if c["pass"] == "a"]
    assert len(shown) == 16
    _read(out, "A1-*", _right)
    _read(out, "A1-a", lambda u: "unsure" if u["unit_id"] in shown[:wrong] else _right(u))
    if refused:
        with pytest.raises(BA.BuildError, match="pass a is not good enough: 14 of 16"):
            BL.check_controls(out)
    else:
        assert BL.check_controls(out)["a"] == {"shown": 16, "right": 16 - wrong, "false_same": 0}


def test_a_pass_that_joins_two_known_different_things_is_refused(tmp_path: Path) -> None:
    out = _staged(tmp_path)
    _read(out, "A1-*", _right)
    assert BL.check_controls(out)["b"]["false_same"] == 0
    _read(out, "A1-b", lambda _u: "same")
    with pytest.raises(BA.BuildError, match="pass b .* different pairs called the same"):
        BL.main(["reconcile", "--out", str(out)])


def test_labels_belong_to_what_was_shown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = _staged(tmp_path)
    _read(out, "A1-*", _right)
    assert BL.main(["reconcile", "--out", str(out)]) == 0
    assert BL.main(["finish", "--out", str(out)]) == 0
    # a pair that shows something else now is not finished on the old label
    rows = [_asked(k) for k in range(12)]
    changed = _asked(3, "en")
    changed.pair.link["pack"] = changed.pair.link["pack"].replace("rated flow", "rated head")  # type: ignore[index]
    rows[3] = changed
    BL._write(out / BL.PAIRS, [BL._as_row(a) for a in rows])
    with pytest.raises(BA.BuildError, match="other pairs"):
        BL.main(["finish", "--out", str(out)])
    # a new round keeps the labels of the eleven that show the same
    kept = BL.carried(rows, out / BL.LABELS)
    assert set(kept) == {f"k{k}" for k in range(12)} - {"k3"} and kept["k1"] == "same"
    again = tmp_path / "local-only" / "again"
    BL.stage(rows, [_asked(k) for k in range(100, 130)], again, out / BL.LABELS)
    units = json.loads((again / "key" / "a1-key.json").read_text())["units"]
    assert [u["pair_key"] for u in units.values()] == ["k3"]
    _read(again, "A1-*", _right)
    _pairs, stats = BL.labelled(rows, again)
    assert stats["carried"] == 11 and stats["final_label_counts"] == {"same": 1}
    capsys.readouterr()


def test_publish_packs_the_pairs_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The labelled pairs must be the ones today's km makes, each showing the same."""
    out = _staged(tmp_path)
    _read(out, "A1-*", _right)
    BL.main(["reconcile", "--out", str(out)])
    BL.main(["finish", "--out", str(out)])
    main, canaries = [_asked(k) for k in range(12)], [_asked(k) for k in range(100, 130)]
    monkeypatch.setattr(BL, "collect", lambda *_a: (main, canaries, {}))
    why = lambda: BL.why_not_these(out, tmp_path, tmp_path, {})  # noqa: E731
    assert why() is None
    gone = main.pop()
    assert "pairs are not those that were labelled: 0 new, 1 gone" in str(why())
    main += [gone, _asked(50)]
    assert "1 new, 0 gone" in str(why())
    main.pop()
    canaries[0] = BL.Asked(
        canaries[0].pair.model_copy(update={"link": {**(canaries[1].pair.link or {})}}),
        "en",
        canaries[0].order,
        canaries[0].mentions,
    )
    assert "canaries are not those" in str(why()) and "1 show something else" in str(why())


def test_controls_come_from_the_invented_texts(tmp_path: Path) -> None:
    canaries = [_asked(k) for k in range(100, 130)]
    real = canaries[4]
    real.pair.link["passages"] = {"left": {"chunk": 1}, "right": {"quote": 1}}  # type: ignore[index]
    out = tmp_path / "local-only" / "L3d"
    BL.stage([_asked(k) for k in range(12)], canaries, out)
    key = json.loads((out / "key" / "a1-key.json").read_text())
    assert real.pair.pair_key not in {c["pair_key"] for c in key["controls"].values()}


def test_the_clear_list_names_real_canaries_and_who_marked_them() -> None:
    doc = json.loads(REAL_CLEAR.read_text(encoding="utf-8"))
    known = {
        json.loads(x)["canary_id"]
        for f in BA.CANARY_FILES
        for x in (BA.GOLD_ROOT / f).read_text(encoding="utf-8").splitlines()
    }
    assert set(doc["clear"]) <= known and len(set(doc["clear"])) == len(doc["clear"])
    assert len(doc["clear"]) >= 2 * BL.CONTROLS_OF and doc["marked_by"] and doc["marked_at"]


def test_controls_are_drawn_from_the_clear_pairs_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    some = tmp_path / "clear.json"
    some.write_text(json.dumps({"clear": ["i101", "i102", "i103", "i104"]}))
    monkeypatch.setattr(BL, "CLEAR", some)
    out = _staged(tmp_path)
    key = json.loads((out / "key" / "a1-key.json").read_text())
    assert {c["pair_key"] for c in key["controls"].values()} == {"k101", "k102", "k103", "k104"}
    some.write_text(json.dumps({"clear": []}))
    with pytest.raises(BA.BuildError, match="names none"):
        _staged(tmp_path / "other")


def test_two_controls_of_one_pair_key_are_two_units(tmp_path: Path) -> None:
    """The canaries repeat a pair key (one name pair, other sentences): their unit ids must differ."""
    known = [_asked(k) for k in range(100, 104)]
    for a in known:
        a.pair = a.pair.model_copy(update={"pair_key": "one"})
    out = tmp_path / "local-only" / "L3d"
    BL.stage([_asked(k) for k in range(12)], known, out)
    key = json.loads((out / "key" / "a1-key.json").read_text())
    assert all(len(set(s["controls"])) == 4 for ps in key["passes"].values() for s in ps)
    _read(out, "A1-*", _right)
    assert BL.check_controls(out)["a"]["shown"] == 4


def _failed_round(tmp: Path) -> Path:
    """Every pair is answered, and reader a missed too many controls. The key is of the former builder: no
    draw number, one origin for all."""
    out = _staged(tmp)
    BL._write(out / BL.CANARIES, [BL._as_row(_asked(k)) for k in range(100, 160)])
    path = out / "key" / "a1-key.json"
    key = json.loads(path.read_text())
    for c in key["controls"].values():
        assert "draw" not in c
        c["origin"] = "canary"
    path.write_text(json.dumps(key))
    _read(out, "A1-b", _right)
    _read(out, "A1-a", lambda u: "unsure" if u["unit_id"] in key["controls"] else _right(u))
    return out


def _bytes(out: Path) -> dict[str, bytes]:
    return {str(p.relative_to(out)): p.read_bytes() for p in sorted((out / "out").rglob("*")) if p.is_file()}


def test_a_second_set_of_controls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = _failed_round(tmp_path)
    old_key, before = json.loads((out / "key" / "a1-key.json").read_text()), _bytes(out)
    with pytest.raises(BA.BuildError, match="pass a is not good enough: 0 of 4"):
        BL.main(["reconcile", "--out", str(out)])
    capsys.readouterr()
    assert BL.main(["recontrol", "--out", str(out)]) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["draw"] == 2 and set(said["passes"]) == {"a", "b"}
    for p in said["passes"].values():
        assert p["new_controls"] == 16 and p["same"] + p["different"] == 16 and p["shown_before"] == 0
    # what was there is there still, answers included
    key = json.loads((out / "key" / "a1-key.json").read_text())
    assert key["units"] == old_key["units"]
    assert {u: c for u, c in key["controls"].items() if "draw" not in c} == old_key["controls"]
    assert before.items() <= _bytes(out).items()
    new = {
        ps: [c["pair_key"] for c in key["controls"].values() if c.get("draw") == 2 and c["pass"] == ps]
        for ps in "ab"
    }
    assert len({*new["a"], *new["b"]}) == 32  # no pair twice, none of the first draw
    assert not {*new["a"], *new["b"]} & {c["pair_key"] for c in old_key["controls"].values()}
    render = (out / "out" / "A1-a" / "draw2.render.jsonl").read_text()
    assert all(set(json.loads(x)) == {"unit_id", "left", "right"} for x in render.splitlines())
    # not believed before the new ones are answered
    with pytest.raises(BA.BuildError, match="output missing"):
        BL.main(["reconcile", "--out", str(out)])
    with pytest.raises(BA.BuildError, match="a third is not allowed"):
        BL.main(["recontrol", "--out", str(out)])
    for ps in "ab":
        _answer_draw2(out, ps, _right)
    assert BL.main(["reconcile", "--out", str(out)]) == 0
    assert BL.main(["finish", "--out", str(out)]) == 0
    controls = json.loads((out / BL.REPORT).read_text())["labels"]["controls"]
    assert controls["a"] == {
        "shown": 16,
        "right": 16,
        "false_same": 0,
        "draw": 2,
        "earlier_draws": [{"shown": 4, "right": 0, "false_same": 0}],
    }
    assert controls["b"]["earlier_draws"][0]["right"] == 4


def _answer_draw2(out: Path, ps: str, label: Any) -> None:
    f = out / "out" / f"A1-{ps}" / "draw2.render.jsonl"
    units = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
    rows = [{"unit_id": u["unit_id"], "label": label(u), "basis": "other", "note": "x"} for u in units]
    f.with_name("draw2.labels.jsonl").write_text("\n".join(map(json.dumps, rows)))


@pytest.mark.parametrize("fault", ["two unsure", "one joined"])
def test_the_bar_of_the_second_set_is_the_same(tmp_path: Path, fault: str) -> None:
    out = _failed_round(tmp_path)
    BL.main(["recontrol", "--out", str(out)])
    _answer_draw2(out, "a", _right)
    left = [2 if fault == "two unsure" else 1]

    def worse(u: dict[str, Any]) -> str:
        if left[0] and (fault == "two unsure" or _right(u) == "different"):
            left[0] -= 1
            return "unsure" if fault == "two unsure" else "same"
        return _right(u)

    _answer_draw2(out, "b", worse)
    with pytest.raises(BA.BuildError, match="pass b is not good enough: 1[45] of 16"):
        BL.check_controls(out)
    with pytest.raises(BA.BuildError, match="a third is not allowed"):
        BL.recontrol(BL.load_pairs(out / BL.CANARIES), out)


def test_when_controls_are_not_drawn_again(tmp_path: Path) -> None:
    good = _staged(tmp_path / "good")
    known = [_asked(k) for k in range(100, 160)]
    with pytest.raises(BA.BuildError, match="output missing"):  # the main pairs are not all answered
        BL.recontrol(known, good)
    _read(good, "A1-*", _right)
    with pytest.raises(BA.BuildError, match="nothing to draw again"):
        BL.recontrol(known, good)
    with pytest.raises(BA.BuildError, match="this round has answers"):  # no hidden second draw
        BL.main(["stage", "--out", str(good)])
    bad = _failed_round(tmp_path / "bad")
    with pytest.raises(BA.BuildError, match="too few"):
        BL.recontrol(known[:31], bad)
    (bad / "key" / "a2-key.json").write_text("{}")
    with pytest.raises(BA.BuildError, match="have been read"):
        BL.recontrol(known, bad)


def test_a_side_is_named_as_km_stores_it_now() -> None:
    """The gold holds a Cyrillic name romanised; km stores the documents' spelling (OI-1395)."""
    side = {"canonical_name": "Zadvizhka", "aliases": [{"alias": "задвижки"}, {"alias": "Задвижка"}]}
    assert LS.own_name(side) == "Задвижка"
    assert LS.side_names(side) == ["задвижки", "Задвижка"]
    latin = {"canonical_name": "Gate valve", "aliases": [{"alias": "valve"}]}
    assert LS.side_names(latin) == ["valve", "Gate valve"]
    quoted = {"canonical_name": "orvel.net", "aliases": ["орвел.net"], "claims": [{"quote": "on orvel.net."}]}
    assert LS.own_name(quoted) == "orvel.net"
