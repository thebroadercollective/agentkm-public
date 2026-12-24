"""packbuilder.corpus: topic/exclusion rules, kept member, dedup drops, build (synthetic data)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from packbuilder import corpus
from packbuilder.corpus import Row

TOPICS, EXCL = corpus.load_rules()


def row(name: str, lang: str = "en", **kw: object) -> Row:
    base: dict[str, object] = dict(
        sha256=kw.pop("sha256", hashlib.sha256(f"{name}|{lang}".encode()).hexdigest()),
        name=name,
        bucket="E",
        language=lang,
        source_type="html",
        fmt=name.rsplit(".", 1)[-1],
        title="",
        pair_id=None,
        scanned=False,
        synthetic=False,
        ingested=True,
        has_canon=True,
        canon_chars=1000,
    )
    base.update(kw)
    r = Row(**base)  # type: ignore[arg-type]
    r.topic, r.topic_rule = corpus.classify_topic(r, TOPICS)
    r.row_exclusion = corpus.apply_row_exclusions(r, EXCL)
    return r


@pytest.mark.parametrize(
    ("name", "bucket", "title", "topic"),
    [
        ("hydro_zh_shuifa-2016.html", "S116", "", "hydro"),
        ("seismo_en_usbr-ds13-ch13-seismic-analysis-design.pdf", "S116", "", "seismo"),
        ("paper_ru_otsenka-posledstviy-zemletryaseniya-goroda-cyberleninka.pdf", "E", "", "seismo"),
        ("paper_ru_ges-urovni-vodohranilisch-bezopasnost-cyberleninka.pdf", "E", "", "hydro"),
        ("paper_en_plos-pruned-mlp-inference-efficiency.pdf", "E", "", "misc"),
        ("mdn-zh-status.html", "S110", "", "software"),
        ("wikibooks-ru-algo-quicksort.html", "S129C", "", "software"),
        ("s116_zh_linux101-ch01.md", "S116", "", "software"),
        ("antarctic_en_vostok-station-wikipedia.html", "E", "", "polar"),
        ("quantum_en_qubit.html", "F", "", "quantum"),
        ("s128v-c016.pdf", "S128V", "Espressif esp32_technical_reference_manual_cn.pdf", "electronics"),
        ("s128v-x.pdf", "S128V", "Bank of Russia annual report", "finance"),
        ("whatever.pdf", "A", "", "other"),
    ],
)
def test_topic_rules(name: str, bucket: str, title: str, topic: str) -> None:
    assert row(name, bucket=bucket, title=title).topic == topic


def test_family_key_strips_language_tokens() -> None:
    fam = EXCL["family_rules"]
    keys = {
        corpus.family_key(row(n, lg), fam)
        for n, lg in [
            ("mdn-en-status.html", "en"),
            ("mdn-zh-status.html", "zh"),
            ("mdn-de-status.html", "de"),
        ]
    }
    assert keys == {"doc:mdn-status"}
    assert corpus.family_key(row("kernel-coding-style-zh.txt", "zh"), fam) == corpus.family_key(
        row("kernel-coding-style-en.txt"), fam
    )
    esp_cn = row("a.pdf", "zh", title="Espressif esp32-c3_technical_reference_manual_cn.pdf")
    esp_en = row("b.pdf", "en", title="Espressif esp32-c3_technical_reference_manual_en.pdf")
    assert corpus.family_key(esp_cn, fam) == corpus.family_key(esp_en, fam) == "esp:esp32-c3_trm"
    assert corpus.family_key(row("hydro_en_hoover_dam.html"), fam) is None


def test_locale_mismatch_and_marker() -> None:
    assert row("mdn-pt-cors.html", "en", bucket="TU").row_exclusion == "locale-mismatch"
    assert row("mdn-de-cors.html", "de", bucket="TU").row_exclusion is None
    assert row("mdn-en-cors.html", "en").row_exclusion is None
    assert row("w9-4-marker.html", "ru", bucket="A").row_exclusion == "marker"


def test_render_key_merges_html_pdf_and_slug_styles() -> None:
    rd = EXCL["render_dup_rules"]
    a = corpus.render_key(row("hydro_en_hoover-dam-wikipedia.html"), rd)
    b = corpus.render_key(row("hydro_en_hoover_dam.pdf"), rd)
    assert a == b == "en:hydro:hoover-dam"
    assert corpus.render_key(row("hydro_ru_hoover_dam.html", "ru"), rd) != a


def _excl(**over: object) -> dict:
    e = {
        "family_rules": EXCL["family_rules"],
        "render_dup_rules": EXCL["render_dup_rules"],
        "manual_groups": [],
    }
    e.update(over)
    return e


def test_kept_member_balances_topic_supply() -> None:
    # software supply before groups: zh 2, en 0 -> the en/zh family keeps en
    rows = [
        row("vue-a-zh.html", "zh", sha256="a" * 64),
        row("vue-b-zh.html", "zh", sha256="b" * 64),
        row("k8s-en-pods.html", "en", sha256="c" * 64),
        row("k8s-zh-pods.html", "zh", sha256="d" * 64),
    ]
    g = corpus.derive_groups(rows, _excl())
    assert len(g) == 1 and g[0]["kept"] == "c" * 64 and g[0]["cross_language"]


def test_kept_member_tie_prefers_zh_and_skips_ineligible() -> None:
    rows = [row("k8s-en-pods.html", "en", sha256="c" * 64), row("k8s-zh-pods.html", "zh", sha256="d" * 64)]
    assert corpus.derive_groups(rows, _excl())[0]["kept"] == "d" * 64
    rows[1].ingested = False
    assert corpus.derive_groups(rows, _excl())[0]["kept"] == "c" * 64


def test_scanned_rows_never_join_a_group() -> None:
    rows = [
        row("kernel-readme-zh.txt", "zh", sha256="1" * 64),
        row("kernel-readme-zh.pdf", "zh", sha256="2" * 64, scanned=True),
    ]
    assert corpus.derive_groups(rows, _excl()) == []


def test_manual_group_unions_with_render_dups() -> None:
    rows = [
        row("hydro_en_hydroelectricity-wikipedia.html", sha256="1" * 64),
        row("hydro_en_hydroelectricity.html", sha256="2" * 64),
        row("hydro_ru_gidro.html", "ru", sha256="3" * 64),
    ]
    man = [
        {
            "id": "x",
            "kind": "same-subject-wiki",
            "members": ["hydro_en_hydroelectricity.html", "hydro_ru_gidro.html"],
        }
    ]
    g = corpus.derive_groups(rows, _excl(manual_groups=man))
    assert len(g) == 1 and len(g[0]["members"]) == 3
    assert set(g[0]["kinds"]) == {"render-dup", "same-subject-wiki"}


def test_manual_member_must_resolve_uniquely() -> None:
    rows = [row("a.html", sha256="1" * 64), row("a.html", "ru", sha256="2" * 64)]
    with pytest.raises(ValueError, match="resolves to 2"):
        corpus.derive_groups(
            rows, _excl(manual_groups=[{"id": "x", "kind": "k", "members": ["a.html", "b"]}])
        )


def test_dedup_drops_are_pairwise_not_transitive() -> None:
    rows = [row(f"hydro_en_d{i}.html", sha256=str(i) * 64) for i in range(1, 4)]
    a, b, c = (r.sha256 for r in rows)
    drops = corpus.dedup_screen_drops(rows, [], [[a, b, 0.7], [b, c, 0.7]])
    assert set(drops) == {b}  # the hub only; a and c are not duplicates of each other


def test_dedup_drops_prefer_the_abundant_language() -> None:
    rows = [
        row("hydro_en_x.html", sha256="1" * 64),
        row("hydro_en_y.html", sha256="3" * 64),
        row("hydro_zh_x.html", "zh", sha256="2" * 64),
    ]
    drops = corpus.dedup_screen_drops(rows, [], [[rows[0].sha256, rows[2].sha256, 0.8]])
    assert set(drops) == {rows[0].sha256}


def test_committed_exclusions_are_well_formed() -> None:
    groups = EXCL["groups"]
    assert groups, "exclusions.json groups must be generated (corpus build --write-exclusions)"
    fams = [g for g in groups if g["cross_language"] and "translation-family" in g["kinds"]]
    assert len(fams) == 37  # DESIGN 4.1: the 37 translation families
    for g in groups:
        shas = {m["sha256"] for m in g["members"]}
        assert g["kept"] is None or g["kept"] in shas
        assert g["reason"] and len(shas) >= 2
    ats = [g for g in groups if "man:ats-treaty" in g["relations"]]
    assert len(ats) == 1 and ats[0]["languages"] == ["en", "ru"]
    for p in EXCL.get("dedup_screen", {}).get("pairs", []):
        assert len(p) == 3 and p[0] < p[1]


# ------------------------------------------------------------------------- end-to-end build (tmp)


def _manifest(tmp: Path, files: list[dict]) -> Path:
    p = tmp / "manifest.json"
    p.write_text(json.dumps({"files": files}), encoding="utf-8")
    return p


def _f(sha: str, path: str, lang: str | None, bucket: str = "E", **kw: object) -> dict:
    d = {
        "sha256": sha,
        "path": f"/x/{path}",
        "bucket": bucket,
        "language": lang,
        "source_type": "html",
        "format": path.rsplit(".", 1)[-1],
        "provenance": "documents",
    }
    d.update(kw)
    return d


def test_build_end_to_end(tmp_path: Path) -> None:
    canon, pt, rules, out = tmp_path / "canon", tmp_path / "pt", tmp_path / "rules", tmp_path / "out"
    for d in (canon, pt, rules):
        d.mkdir()
    rules.joinpath("topics.json").write_text(json.dumps(TOPICS), encoding="utf-8")
    ex = dict(EXCL, manual_groups=[], groups=[])
    ex.pop("dedup_screen", None)
    rules.joinpath("exclusions.json").write_text(json.dumps(ex), encoding="utf-8")
    files = [
        _f("a" * 64, "k8s-en-pods.html", "en", "S110"),
        _f("b" * 64, "k8s-zh-pods.html", "zh", "S110"),
        _f("c" * 64, "hydro_zh_x.pdf", "zh", "S116"),
        _f("d" * 64, "hydro_en_scan.pdf", None, "C", pair_role="scan", provenance="scan-converted"),
        _f("e" * 64, "s128v-1.pdf", "en", "S128V", title="TI X datasheet"),
        _f("f" * 64, "seismo_ru_y.html", "ru"),
        _f("0" * 64, "syn.txt", "en", "D", provenance="synthetic"),
    ]
    for f in files:
        canon.joinpath(f"{f['sha256']}.txt").write_text("text " * 50, encoding="utf-8")
    # c: 3 of 4 pages OCR-routed -> mostly-ocr
    (pt / ("c" * 64)).mkdir()
    for i, src in enumerate(["ocr", "ocr", "ocr", "native"], 1):
        (pt / ("c" * 64) / f"{i:04d}.json").write_text(
            json.dumps({"page": i, "source": src}), encoding="utf-8"
        )
    m = _manifest(tmp_path, files)
    with pytest.raises(SystemExit, match="stale"):
        corpus.build(m, canon, pt, rules, out, None, write_exclusions=False)
    s = corpus.build(m, canon, pt, rules, out, None, write_exclusions=True)
    corpus.build(m, canon, pt, rules, out, None, write_exclusions=False)  # drift check now passes
    cands = {d["doc_sha256"]: d for d in json.loads((out / "corpus-candidates.json").read_text())["docs"]}
    assert cands["c" * 64]["exclusion_reasons"] == ["mostly-ocr"]
    assert "scanned" in cands["d" * 64]["exclusion_reasons"]
    assert "not-ingested-r135-4" in cands["e" * 64]["exclusion_reasons"]
    assert "synthetic" in cands["0" * 64]["exclusion_reasons"]
    kept = [x for x in ("a" * 64, "b" * 64) if cands[x]["candidate"]]
    assert len(kept) == 1 and cands["a" * 64]["group"] == cands["b" * 64]["group"]
    assert s["candidates"] == 2  # one k8s side + the ru seismo doc
    blob = (out / "corpus-candidates.json").read_text()
    assert "text text" not in blob and '"text"' not in blob
