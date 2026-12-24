"""A baseline outlives a km pin when, and only when, the suite asks, scores and judges the same."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from kmeval import db
from kmeval import fingerprint as F
from kmeval.compare import compare
from kmeval.packs import Manifest, Pack, SuiteFingerprint
from packbuilder import publish as P
from tests.runner_harness import PACKS
from tests.test_compare_core import CMP, _scored

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def generate(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """The fingerprint parts of the trivial answers pack, measured through the real runner."""
    work = tmp_path_factory.mktemp("fp") / "local-only"
    return F.measure(PACKS / "generate-trivial", work, REPO, every_label=False).parts


def _measure(pack: Path, tmp: Path) -> dict[str, str]:
    return F.measure(pack, tmp / "fp", REPO, every_label=False).parts


def _changed(a: dict[str, str], b: dict[str, str]) -> set[str]:
    return set(F.differing(SuiteFingerprint.of(1, a), SuiteFingerprint.of(1, b)))


def test_the_same_suite_has_the_same_fingerprint(generate: dict[str, str], tmp_path: Path) -> None:
    """Measured again elsewhere, under another pack id, version, pin and calibration."""
    dst = tmp_path / "pack"
    shutil.copytree(PACKS / "generate-trivial", dst)
    m = Pack(dst).manifest.model_copy(
        update={"pack_id": "other", "version": 9, "km_sha": "f" * 12, "calibration": {"noise_floor": 3.0}}
    )
    (dst / "MANIFEST.json").write_text(m.model_dump_json())
    assert _changed(generate, _measure(dst, tmp_path)) == set()


def test_one_byte_of_a_request_changes_it(generate: dict[str, str], tmp_path: Path) -> None:
    """The workers run in their own process, so the change is made in a copy of km."""
    km = tmp_path / "km"
    for d in ("src", "prompts", "schemas"):
        shutil.copytree(REPO / d, km / d, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO / "km.toml", km / "km.toml")
    (km / "models").symlink_to((REPO / "models").resolve())
    prompt = km / "prompts" / "composer" / "conv-point-v1.md"
    prompt.write_text(prompt.read_text(encoding="utf-8").replace(".", ";", 1), encoding="utf-8")
    parts = F.measure(PACKS / "generate-trivial", tmp_path / "fp", km, every_label=False).parts
    assert "requests" in _changed(generate, parts)
    assert parts["items"] == generate["items"] and parts["scorer"] == generate["scorer"]


def test_an_item_a_rubric_and_a_setting_change_it(generate: dict[str, str], tmp_path: Path) -> None:
    from kmeval.packs import write_pack

    pack = Pack(PACKS / "generate-trivial")
    fields = {k: v for k, v in pack.manifest.model_dump().items() if k not in ("items_sha256", "counts")}
    items = [i.model_copy(update={"topic": "hydro"}) if n == 0 else i for n, i in enumerate(pack.items)]
    write_pack(tmp_path / "item", fields, items)
    m = Pack(tmp_path / "item").manifest
    assert F.pack_parts(tmp_path / "item", m)["items"] != generate["items"]
    rubric = pack.manifest.model_copy(update={"prompt_shas": {"generate_judge_rubric": "0" * 64}})
    assert F.pack_parts(PACKS / "generate-trivial", rubric)["prompts"] != generate["prompts"]
    canary = tmp_path / "canary"
    (canary / "judge").mkdir(parents=True)
    (canary / "judge" / "canaries.jsonl").write_text("{}\n")
    assert F.pack_parts(canary, pack.manifest)["canaries"] != generate["canaries"]
    toml = {"composer": {"max_tokens": 1, "x_timeout_s": 1}, "adjudication": {"merge_threshold": 0.9}}
    base = F.settings_of("generate", toml)
    assert base["composer"] == {"max_tokens": 1} and base["retrieval.redesign"] == {}
    toml["retrieval"] = {"redesign": {"claim_table_mode": "rows"}}
    assert F.settings_of("generate", toml) != base
    for suite in F.SETTINGS:
        assert F.settings_of(suite, toml) != F.settings_of(suite, {**toml, "languages": {"active": ["en"]}})
    assert F.settings_of("adjudication", toml)["adjudication"] == {"merge_threshold": 0.9}


def test_the_stored_run_decides_the_scorer_part(tmp_path: Path) -> None:
    """A changed score, judge request or scorer version is a changed part, whatever the requests say."""
    conn = db.connect(tmp_path / "k.db")
    _scored(conn, "a", tmp_path)
    before = F._hash_run(conn, "extract", [], [], {})
    assert before == F._hash_run(conn, "extract", [], [], {})
    assert F._hash_run(conn, "extract", [], [{"x": 1}], {})["judge"] != before["judge"]
    assert F._hash_run(conn, "extract", [{"wire": 1}], [], {})["requests"] != before["requests"]
    conn.execute("UPDATE item_results SET score = score + 0.001 WHERE rowid = 1")
    assert F._hash_run(conn, "extract", [], [], {})["scores"] != before["scores"]
    conn.execute("UPDATE scorings SET scorer_version = 'extract=v9'")
    assert F._hash_run(conn, "extract", [], [], {})["scorer"] != before["scorer"]


def test_the_sha_is_that_of_the_parts() -> None:
    fp = SuiteFingerprint.of(1, {"items": "x"})
    with pytest.raises(ValueError, match="not that of the parts"):
        SuiteFingerprint.model_validate({**fp.model_dump(), "parts": {"items": "y"}})
    assert F.differing(fp, SuiteFingerprint.of(2, {"items": "x"})) == ["version"]


def _wide_pack(root: Path) -> Path:
    """Forty questions of invented text: enough to draw every judge label."""
    from kmeval.packs import write_pack

    pack = Pack(PACKS / "generate-trivial")
    fields = {k: v for k, v in pack.manifest.model_dump().items() if k not in ("items_sha256", "counts")}
    base = [i for i in pack.items if i.item_id.endswith("-en")]
    items = []
    for n in range(40):
        i = base[n % len(base)]
        facts = [i.checklist[0].model_copy(update={"text": f"fact {n}.{k}"}) for k in range(1 + n % 4)]
        question = f"{i.question} Case {n}?"
        items.append(
            i.model_copy(
                update={"item_id": f"w{n}", "question": question, "checklist": facts, "secondary": []}
            )
        )
    write_pack(root, fields, items)
    return root


#: The scoring changes the first stub judge could not see (review of 22 December), each as an edit of the
#: scorer.
SCORING = {
    "headline weights": ("(0.5 * comp + 0.5 * faith)", "(0.6 * comp + 0.4 * faith)"),
    "a contradicted statement scores 0": ('if m.get("contradicted_statements") or m', "if m"),
    "a partly covered fact counts half": ("(covered + 0.5 * partial)", "(covered + 0.4 * partial)"),
}


def test_a_changed_scoring_formula_changes_it(tmp_path: Path) -> None:
    """Measured by copies of kmeval, each in its own process, over a pack that draws every label."""
    pack = _wide_pack(tmp_path / "pack")
    code = (
        "import json, sys; from pathlib import Path; from kmeval.fingerprint import measure\n"
        "fp = measure(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))\n"
        "Path(sys.argv[4]).write_text(json.dumps([fp.parts, fp.files]))"
    )

    def go(name: str) -> tuple[dict[str, str], list[str]]:
        tree = tmp_path / name.replace(" ", "-")
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(REPO / "modeleval" / "kmeval", tree / "kmeval", ignore=ignore)
        scorer = tree / "kmeval" / "scoring" / "generate.py"
        old, new = SCORING.get(name, ("", ""))
        text = scorer.read_text(encoding="utf-8")
        assert text.count(old) == 1 or not old
        scorer.write_text(text.replace(old, new) if old else text, encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": f"{tree}{os.pathsep}{REPO / 'src'}"}
        out = tree / "out.json"
        args = [str(pack), str(tree / "work"), str(REPO), str(out)]
        cmd = [sys.executable, "-c", code, *args]
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=tree)
        assert p.returncode == 0, p.stderr[-800:]
        parts, files = json.loads(out.read_text())
        return parts, files

    with ThreadPoolExecutor(4) as ex:
        got = dict(zip(["as it is", *SCORING], ex.map(go, ["as it is", *SCORING]), strict=True))
    base, files = got.pop("as it is")
    for name, (parts, _files) in got.items():
        assert _changed(base, parts) == {"scores"}, name
    # what the run really loaded, code and prompts, and nothing of another suite's own code
    want = {"src/km/conversation/turn.py", "prompts/composer/conv-point-v1.md", "uv.lock", "schemas"}
    # the run's km.toml is made before the worker starts, by these two
    want |= {"km.toml", "modeleval/kmeval/kmpin.py", "modeleval/kmeval/runner/daemon.py"}
    assert want <= set(files) and all((REPO / f).exists() for f in F.ALWAYS)
    assert not [f for f in files if f.startswith("/") or "claims/extract.py" in f or "__pycache__" in f]


def test_a_pack_that_cannot_draw_every_label_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no scored unit got the label .* would not be seen"):
        F.measure(PACKS / "generate-trivial", tmp_path / "fp", REPO)


def test_the_hash_judge_gives_every_label() -> None:
    from kmeval.scoring.extract import ExtractJudgement, check_judgement
    from kmeval.scoring.generate import GenerateVerdict

    judge, seen = F.HashJudge(), set()
    for n in range(80):
        view = {"question": f"q{n}", "checklist": [{"id": "F1"}], "statements": [{"id": "S1"}]}
        v = GenerateVerdict.model_validate(judge.reply(view))
        seen |= {v.checklist[0].label, v.statements[0].label + "!", v.abstention}
        payload = {"chunk": n, "facts": [{"fact_id": "a"}], "claims": [{"claim": 0}, {"claim": 1}]}
        j = ExtractJudgement.model_validate(judge.reply(payload))
        assert check_judgement(payload, j) is None and judge.reply(payload) == judge.reply(payload)
        seen |= {j.facts[0].verdict, *(c.label for c in j.claims), *(c.reason for c in j.claims if c.reason)}
        assert all((c.label == "P") == (c.reason is not None) for c in j.claims)
    want = {x for s in ("extract", "generate") for k, v in F.LABELS[s].items() if k != "statement" for x in v}
    assert want | {x + "!" for x in F.LABELS["generate"]["statement"]} <= seen
    # nothing stored: every fact is missing and points nowhere
    assert judge.reply({"facts": [{"fact_id": "a"}], "claims": []})["facts"][0]["claim"] is None


def test_the_last_bits_of_a_float_do_not_count() -> None:
    assert F._sha([[0.1 + 0.2, {"a": 1 / 3}]]) == F._sha([[0.3, {"a": 0.333333333333}]])
    assert F._sha([[0.3]]) != F._sha([[0.300001]])


# ---------------------------------------------------------------------------------------------- keeping a
# pack


def _pack(root: Path, fp: SuiteFingerprint | None, **update: Any) -> Path:
    shutil.copytree(PACKS / "generate-trivial", root)
    m = Pack(root).manifest
    if fp is not None:
        fp = SuiteFingerprint.of(fp.version, {**fp.parts, **F.pack_parts(root, m)}, fp.files)
    m = m.model_copy(update={"suite_fingerprint": fp, **update})
    (root / "MANIFEST.json").write_text(m.model_dump_json())
    return root


def test_an_unchanged_pack_is_kept_with_its_id_and_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fp = SuiteFingerprint.of(1, {"requests": "r", "scores": "s"})
    old = _pack(
        tmp_path / "server", fp, pack_id="v3", km_sha="a" * 12, calibration={"noise_floor": 1.5}, version=3
    )
    out = tmp_path / "out"
    monkeypatch.setattr(P, "_changed", lambda *_a: [])
    new = _pack(out / "v4", fp, pack_id="v4", km_sha="b" * 12, version=4)
    got = P._keep(new, Pack(new).manifest, old, out)
    assert got["pack_id"] == "v3" and got["pins"] == ["a" * 12, "b" * 12] and not new.exists()
    kept = Pack(out / "v3").manifest
    assert (kept.version, kept.calibration) == (3, {"noise_floor": 1.5})
    assert kept.accepts("b" * 40) and kept.accepts("a" * 40) and not kept.accepts("c" * 40)
    # kept again by the same pin: nothing is added twice
    new = _pack(out / "v4", fp, pack_id="v4", km_sha="b" * 12, version=4)
    assert P._keep(new, Pack(new).manifest, tmp_path / "out" / "v3", tmp_path / "out2")["pins"] == got["pins"]


def test_changed_files_must_be_read_by_somebody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fp = SuiteFingerprint.of(1, {"requests": "r"}, ["src/km/a.py"])
    old = _pack(tmp_path / "server", fp, pack_id="v3", km_sha="a" * 12, also_km_shas=["b" * 12])
    out, asked = tmp_path / "out", []

    def changed(last: str, new: str, files: Any) -> list[str]:
        asked.append((last, new, sorted(set(files))))
        return ["src/km/a.py"]

    monkeypatch.setattr(P, "_changed", changed)
    today = SuiteFingerprint.of(1, {"requests": "r"}, ["src/km/b.py"])
    new = _pack(out / "v4", today, pack_id="v4", km_sha="c" * 12)
    m = Pack(new).manifest
    for nobody in (None, "  "):
        with pytest.raises(SystemExit, match="(?s)changed since the pin bbbbbbbbbbbb:.*src/km/a.py.*--read"):
            P._keep(new, m, old, out, nobody)
    assert new.exists() and not (out / "v3").exists()
    # asked from the last pin somebody vouched for, over the files of both runs
    assert asked[0] == ("b" * 12, "c" * 12, ["src/km/a.py", "src/km/b.py"])
    P._keep(new, m, old, out, "Opus 5.6: a log line")
    kept = Pack(out / "v3").manifest
    assert [k.model_dump() for k in kept.kept] == [
        {"pin": "c" * 12, "files": ["src/km/a.py"], "read": "Opus 5.6: a log line"}
    ]
    assert kept.also_km_shas == ["b" * 12, "c" * 12]


@pytest.mark.parametrize("part", ["requests", "artefacts", "scores", "judge", "scorer", "settings"])
def test_a_changed_part_refuses_the_keep(tmp_path: Path, part: str) -> None:
    fp = SuiteFingerprint.of(1, {part: "x"})
    old = _pack(tmp_path / "server", fp, pack_id="v3")
    new = _pack(tmp_path / "out" / "v4", SuiteFingerprint.of(1, {part: "y"}), pack_id="v4")
    with pytest.raises(SystemExit, match=f"{part} changed. Publish a new version"):
        P._keep(new, Pack(new).manifest, old, tmp_path / "out")
    assert new.exists()


def test_a_pack_without_a_fingerprint_or_with_other_files_is_not_kept(tmp_path: Path) -> None:
    fp = SuiteFingerprint.of(1, {"requests": "r"})
    new = _pack(tmp_path / "out" / "v4", fp, pack_id="v4")
    m = Pack(new).manifest
    with pytest.raises(SystemExit, match="before kmeval kept a fingerprint"):
        P._keep(new, m, _pack(tmp_path / "s1", None, pack_id="v2"), tmp_path / "out")
    old = _pack(tmp_path / "s2", fp, pack_id="v3")
    (old / "judge").mkdir(exist_ok=True)
    (old / "judge" / "canaries.jsonl").write_text("")
    raw = json.loads((old / "MANIFEST.json").read_text())
    raw["prompt_shas"] = {"generate_judge_rubric": "0" * 64}
    (old / "MANIFEST.json").write_text(json.dumps(raw))
    with pytest.raises(SystemExit, match="files are not those"):
        P._keep(new, m, old, tmp_path / "out")


# ------------------------------------------------------------------------------------------------- compare


def _two(tmp: Path, a: str | None, b: str | None, pack: str | None = None) -> dict[str, Any]:
    conn: sqlite3.Connection = db.connect(tmp / "k.db")
    _scored(conn, "ref", tmp, name="Before")
    _scored(conn, "cand", tmp, name="After")
    for run, pin, fp in (("ref", "a" * 12, a), ("cand", "b" * 12, b)):
        prints = json.dumps({"extract": fp}) if fp else None
        conn.execute("UPDATE runs SET km_sha = ?, suite_fingerprints = ? WHERE id = ?", (pin, prints, run))
    if pack:
        conn.execute("UPDATE runs SET pack_ids = ? WHERE id = 'cand'", (json.dumps({"extract": pack}),))
    return compare(conn, ["ref", "cand"], "ref", **CMP)


def test_an_unchanged_suite_compares_across_pins(tmp_path: Path) -> None:
    out = _two(tmp_path, "same", "same")
    assert "refused" not in out and out["suites"]["extract"]["verdicts"][0]["verdict"] == "no_difference"


def test_a_changed_suite_is_refused(tmp_path: Path) -> None:
    out = _two(tmp_path, "one", "two")
    assert (
        out["suites"] == {} and "what the test asks or how it is scored changed" in out["refused"]["reason"]
    )


def test_the_same_test_in_another_pack_is_refused(tmp_path: Path) -> None:
    assert "different pack ids" in _two(tmp_path, "same", "same", pack="other")["refused"]["reason"]


def test_a_run_from_before_the_fingerprint_stays_refused(tmp_path: Path) -> None:
    said = _two(tmp_path, None, "new")["refused"]["reason"]
    assert "kmeval did not record yet what the version of Before asks" in said and "sha" not in said


def test_one_pin_needs_no_fingerprint(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "k.db")
    _scored(conn, "ref", tmp_path, name="A")
    _scored(conn, "cand", tmp_path, name="B")
    assert "refused" not in compare(conn, ["ref", "cand"], "ref", **CMP)


def test_an_older_store_gets_the_column(tmp_path: Path) -> None:
    raw = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    raw.executescript("BEGIN;" + db.MIGRATIONS[0] + "PRAGMA user_version=1;COMMIT;")
    raw.execute(
        "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url, candidate_model,"
        " suites, pack_ids, km_sha) VALUES ('r', 0, 'complete', 'm', 'q', 'u', 'c', '[]', '{}', 's')"
    )
    raw.close()
    row = db.connect(tmp_path / "old.db").execute("SELECT * FROM runs").fetchone()
    assert row["id"] == "r" and row["suite_fingerprints"] is None


def test_two_processes_that_start_together_migrate_once(tmp_path: Path) -> None:
    """The API and the runner after a publish: both open an older store at the same moment."""
    for n in range(20):
        path = tmp_path / f"{n}.db"
        raw = sqlite3.connect(path, isolation_level=None)
        raw.execute("PRAGMA journal_mode=WAL")
        raw.executescript("BEGIN;" + db.MIGRATIONS[0] + "PRAGMA user_version=1;COMMIT;")
        raw.close()
        gate = threading.Barrier(4)

        def go(p: Path = path, g: threading.Barrier = gate) -> int:
            conn = sqlite3.connect(p, timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            g.wait()
            return db.migrate(conn)

        with ThreadPoolExecutor(4) as ex:
            assert [f.result() for f in [ex.submit(go) for _ in range(4)]] == [len(db.MIGRATIONS)] * 4
        conn = db.connect(path)
        assert [r["name"] for r in conn.execute("PRAGMA table_info(runs)")].count("suite_fingerprints") == 1


def test_manifest_accepts() -> None:
    m = Manifest.model_validate_json((PACKS / "extract-trivial" / "MANIFEST.json").read_text())
    assert m.accepts("trivial") and not m.accepts("other")
    m = m.model_copy(update={"km_sha": "a" * 12, "also_km_shas": ["b" * 12]})
    assert m.accepts("a" * 40) and m.accepts("b" * 40) and not m.accepts("c" * 40)
