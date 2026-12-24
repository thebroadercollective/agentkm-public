"""What a suite asks, scores and judges, as one sha: the fingerprint that lets a baseline outlive a km pin.

Every publish installs another km commit. Most commits change nothing a suite measures, and then the runs made
before and after may be compared; a km sha alone cannot tell. The fingerprint can. ``measure`` drives the real
daemon, worker and scorer over one pack against a fixed stub model and stub judge, and hashes, part by part:

* ``requests``: every request body km built, by item and step (without the alias), and every body on the wire;
* ``artefacts``: what km made of the stub's answers (faulty ones among them), item by item;
* ``scores``: every unit's metrics and score, the suite's metrics and its issues, with the pack's calibration
  left out;
* ``judge``: every judge request (the rubric, the units, the canaries) and the pack's judge;
* ``scorer``: the scorer version; ``items`` / ``canaries``: the pack's own files; ``prompts``: its prompt
  shas;
* ``settings``: the km.toml tables the suite reads (:data:`SETTINGS`), because a threshold the stub does not
  come near would change no hash above.

The CALIBRATION is no part of the sha, on purpose: it is measured on the baseline runs and written into the
pack after them. Compare refuses two scorings under different calibrations by itself.

What the fingerprint cannot see is a change of code that neither the stub's answers nor the settings reach.
The fingerprint therefore carries the files the run really loaded, and ``packbuilder.publish --keep`` refuses
while one of them has changed, until somebody has read them and says so.

A CHANGE OF THE STUBS ENDS EVERY BASELINE. The faulty stub (:class:`FaultyStub`, ``testing.stub_llm``) and
the stub judge (:class:`HashJudge`) are part of every sha: edit them only when the baselines may be run again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from kmeval.packs import Manifest, Pack, SuiteFingerprint
from kmeval.testing import stub_llm as S
from kmeval.testing.stub_judge import StubJudge

#: Raised when the parts or the stub change their meaning: fingerprints of two versions are never equal.
VERSION = 1
ROOT = "Cand/Under-Test"
#: The km.toml tables a suite's own code reads (a dotted path). Requests, prompts and D1 / D2 are seen anyway.
SETTINGS: dict[str, tuple[str, ...]] = {
    "extract": ("extraction", "claims", "languages"),
    "generate": ("composer", "conversation", "router", "retrieval.redesign", "languages"),
    "adjudication": ("adjudication", "graph.link", "graph.merge", "languages"),
}
#: Where a call goes, how long it may take, who certified it: not what is asked or scored.
_NOT_MEASURED = (
    "endpoint",
    "endpoints",
    "retrieval_endpoint",
    "certified_root",
    "dev_mode",
    "claim_capture_dir",
)
_NOT_MEASURED_END = ("_timeout_s", "_heartbeat_s", "_lease_s", "_poll_s")
#: Behind every suite without being opened by the run: the declared shapes, the installed libraries, and the
#: source of the run's own km.toml (its tables outside SETTINGS are in no part) with the two modules that
#: make that file in the daemon's process.
ALWAYS = (
    "km.toml",
    "modeleval/kmeval/kmpin.py",
    "modeleval/kmeval/runner/daemon.py",
    "schemas",
    "uv.lock",
)
#: Every label a judge can give, by the place it has in a verdict. All of them must reach the scored units: a
#: rule for a label that never came would change no score here.
LABELS: dict[str, dict[str, tuple[str, ...]]] = {
    "extract": {
        "fact": ("matched", "partial", "missing"),
        "claim": ("S", "P", "U", "J"),
        "reason": ("polarity", "scope", "normalisation", "other"),
        "rescued": ("S", "P", "U", "J"),  # a claim label on a claim km's own support judge had saved
    },
    "generate": {
        "checklist": ("covered", "partial", "contradicted", "absent"),
        "statement": ("supported", "unsupported", "contradicted"),
        "abstention": ("answered", "abstained-clean", "abstained-with-fabrication"),
    },
    "adjudication": {},
}


class HashJudge(StubJudge):
    """A judge that knows nothing and says everything: each label is picked by a hash of what it is given to.
    The plain stub judge finds nearly every answer right, and under it most of a scoring formula is never
    reached."""

    def reply(self, payload: dict[str, Any]) -> dict[str, Any]:
        whole = _dump(payload)

        def pick(place: str, labels: tuple[str, ...], what: Any) -> str:
            digest = hashlib.sha256(f"{place}|{_dump(what)}|{whole}".encode()).hexdigest()
            return labels[int(digest[:8], 16) % len(labels)]

        if "claims" in payload and "facts" in payload:
            of = LABELS["extract"]
            n = len(payload["claims"])
            facts = []
            for f in payload["facts"]:
                verdict = pick("fact", of["fact"] if n else ("missing",), f)
                claim = None if verdict == "missing" else int(pick("which", tuple(map(str, range(n))), f))
                facts.append({"fact_id": f["fact_id"], "verdict": verdict, "claim": claim})
            claims = []
            for c in payload["claims"]:
                label = pick("claim", of["claim"], c)
                reason = pick("reason", of["reason"], c) if label == "P" else None
                claims.append({"claim": c["claim"], "label": label, "reason": reason})
            return {"facts": facts, "claims": claims}
        of = LABELS["generate"]
        return {
            "checklist": [
                {"id": f["id"], "label": pick("checklist", of["checklist"], f)} for f in payload["checklist"]
            ],
            "statements": [
                {"id": x["id"], "label": pick("statement", of["statement"], x)} for x in payload["statements"]
            ],
            "abstention": pick("abstention", of["abstention"], payload["question"]),
        }


def _supported(body: dict, reply: str) -> str:
    """The support judge's answers with the unsupported claims called supported, each on the line that shares
    most words with it: km then rescues some claims, right ones and wrong ones."""
    parts: dict[str, list[str]] = {"LINES:": [], "CLAIMS:": []}
    into: list[str] = []
    for row in S._first_user(body).split("\n"):
        if row in parts:
            into = parts[row]
        elif row.startswith("[") and "] " in row:
            into.append(row.split("] ", 1)[1].casefold())
    lines, claims = parts["LINES:"], parts["CLAIMS:"]
    answers = json.loads(reply)
    for a in answers["answers"]:
        if a["line"] < 0 and lines and a["claim"] < len(claims):
            words = claims[a["claim"]].replace('"', " ").split()
            shared = [sum(w in line for w in words) for line in lines]
            a.update(verdict="SUPPORTED", line=shared.index(max(shared)))
    return S._dump(answers)


class FaultyStub(S.StubServer):
    """The stub with faults chosen by the request's messages: the same request fails the same way every
    time."""

    def _build(self, body: dict, step: S.Step, fired: list, call_no: int) -> Any:
        r = super()._build(body, step, [], call_no)
        k = int(S._sha(S._dump(S._messages(body)))[:8], 16)
        c = r.content or ""
        many = c.count('"entities"') > 1
        if step == S.Step.EXTRACT:
            d = json.loads(c)
            for chunk in d[
                "chunks"
            ].values():  # one paraphrased claim a chunk, so that the support judge is asked
                unit = next((e for key, e in chunk.items() if key[0] == "u" and e["claims"]), None)
                if unit is not None:
                    more = {"value_raw": "paraphrased", "attribute_surface": "description"}
                    unit["claims"].append({**unit["claims"][0], **more})
            c = S._dump(d)
            if k % 5 == 0 and not self._is_repair(body):
                c = c[:-2] + ",,"
            elif k % 5 == 1 and many:
                c, r.finish = c[: len(c) // 2], "length"
        elif step == S.Step.RELATIONS and k % 4 == 0 and many:
            c, r.finish = c[: len(c) // 2], "length"
        elif step == S.Step.SUPPORT_JUDGE and k % 4:
            c = _supported(body, c)
        elif step == S.Step.COMPOSER and k % 3 == 0 and not S.has_correction(body):
            c = S.composer_reply(body, uncited=True)
        elif step in (S.Step.MERGE, S.Step.VERIFIER, S.Step.HYPERNYM):
            ids = [str(i["id"]) for i in S._adjudication_items(body)]
            # a lost row in one batch of five; one pair alone in seven is not heard at all
            lost = (len(ids) > 1 and k % 5 == 0) or (len(ids) == 1 and k % 7 == 0)
            c = S.adjudication_reply(body, step, drop_id=ids[-1] if lost else None)
        r.content = c
        return r


# ------------------------------------------------------------------------------------------ the stub run


@contextlib.contextmanager
def _environment(values: Mapping[str, str]) -> Iterator[None]:
    before = dict(os.environ)
    for k in ("KM_DATABASE_URL", "KM_DISPATCH_URL", "KMEVAL_JUDGE_KEY_FILE"):
        os.environ.pop(k, None)
    os.environ.update(values)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


@contextlib.contextmanager
def stub_run(
    packs_dir: Path, pack_ids: Mapping[str, str], work: Path, km_root: Path
) -> Iterator[tuple[sqlite3.Connection, list[dict], list[dict]]]:
    """Drive run ``fid`` over the packs: (its store, the candidate's bodies, the judge's bodies). ``work`` is
    made anew and holds corpus text."""
    from kmeval import db, kmpin
    from kmeval.runner import daemon

    shutil.rmtree(work, ignore_errors=True)
    for x in ("runs", "keys", "db"):
        (work / x).mkdir(parents=True)
    text = (km_root / "km.toml").read_text(encoding="utf-8")
    snap = kmpin.snapshot_toml(text, km_root=km_root, store_root=str(work / "store"))
    (work / "km.toml").write_text(snap.text, encoding="utf-8")
    (work / "km.record.json").write_text(json.dumps(snap.record()), encoding="utf-8")
    with FaultyStub(root=ROOT, max_model_len=131072) as stub, HashJudge() as judge:
        env = {
            "KMEVAL_DB": str(work / "db" / "k.sqlite"),
            "KMEVAL_RUNS": str(work / "runs"),
            "KMEVAL_KEYS": str(work / "keys"),
            "KMEVAL_PACKS": str(packs_dir),
            "KMEVAL_SNAPSHOT": str(work / "km.toml"),
            "KMEVAL_JUDGE_BASE_URL": judge.base_url + "/v1",
            "KMEVAL_JUDGE_API_KEY": "stub",
            "KMEVAL_ALLOW_KM_ENV_FILE": "1",
            # the worker and the scorer import THIS kmeval and the km of km_root
            "PYTHONPATH": f"{Path(__file__).resolve().parents[1]}{os.pathsep}{km_root / 'src'}",
            "PYTHONSAFEPATH": "1",  # and not whatever lies in the current directory
            "KMEVAL_PYTHON": sys.executable,
            "KMEVAL_TRACE_ROOT": os.path.realpath(km_root),
        }
        conn = db.connect(work / "db" / "k.sqlite")
        row = {
            "id": "fid",
            "created_at": db.now(),
            "status": "queued",
            "model_name": "stub",
            "quantization": "none",
            "endpoint_url": stub.base_url + "/v1",
            "candidate_model": S.SERVED_NAME,
            "suites": json.dumps(list(pack_ids)),
            "pack_ids": json.dumps(dict(pack_ids)),
            "km_sha": "0" * 12,
            "concurrency": 1,
        }
        with db.tx(conn):
            marks = ",".join("?" * len(row))
            conn.execute(f"INSERT INTO runs ({','.join(row)}) VALUES ({marks})", tuple(row.values()))
        try:
            with _environment(env):
                status = daemon.drive_run(conn, "fid", poll_s=0.1)
            undone = conn.execute("SELECT COUNT(*) FROM item_status WHERE status != 'done'").fetchone()[0]
            if status != "complete" or undone:
                raise RuntimeError(f"the stub run is {status}, {undone} items not done: see {work}")
            yield conn, stub.requests, judge.requests
        finally:
            conn.close()


# ----------------------------------------------------------------------------------------- the fingerprint


def _rounded(obj: Any) -> Any:
    """Floats to 9 digits: the last bits of a mean may differ between two machines."""
    if isinstance(obj, float):
        return round(obj, 9)
    if isinstance(obj, Mapping):
        return {k: _rounded(v) for k, v in obj.items()}
    return [_rounded(v) for v in obj] if isinstance(obj, list | tuple) else obj


def _dump(obj: Any) -> str:
    return json.dumps(_rounded(obj), ensure_ascii=False, sort_keys=True)


def _sha(rows: Iterable[Any]) -> str:
    """One sha of the rows whatever their order (km sends several calls at once)."""
    return hashlib.sha256("\n".join(sorted(_dump(r) for r in rows)).encode("utf-8")).hexdigest()


def _timeless(obj: Any) -> Any:
    """An artefact without the time a prompt file was read at."""
    if isinstance(obj, dict):
        return {k: _timeless(v) for k, v in obj.items() if k != "read_utc"}
    return [_timeless(v) for v in obj] if isinstance(obj, list) else obj


def settings_of(suite: str, toml: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path in SETTINGS[suite]:
        table: Any = toml
        for key in path.split("."):
            table = table.get(key, {}) if isinstance(table, Mapping) else {}
        out[path] = {
            k: v for k, v in table.items() if k not in _NOT_MEASURED and not k.endswith(_NOT_MEASURED_END)
        }
    return out


def pack_parts(root: Path, m: Manifest) -> dict[str, str]:
    """The parts that are the pack's own files."""
    canaries = root / "judge" / "canaries.jsonl"
    judge = m.judge.model_dump(exclude={"locality"}) if m.judge else None
    return {
        "items": m.items_sha256,
        "canaries": hashlib.sha256(canaries.read_bytes() if canaries.is_file() else b"").hexdigest(),
        "prompts": _sha([m.prompt_shas, judge]),
    }


def _hash_run(
    conn: sqlite3.Connection, suite: str, wire: list[dict], judged: list[dict], places: Mapping[Path, str]
) -> dict[str, str]:
    def placeless(text: str) -> str:
        for path, name in places.items():
            text = text.replace(str(path), name)
        return text

    def rows(sql: str) -> list[list[Any]]:
        return [list(r) for r in conn.execute(sql, (suite,))]

    calls = [
        [item, step, {k: v for k, v in json.loads(body).items() if k != "model"}]
        for item, step, body in rows("SELECT item_id, step, request FROM calls WHERE suite = ?")
    ]
    outputs = [
        [item, _timeless(json.loads(placeless(out)))]
        for item, out in rows("SELECT item_id, output FROM item_status WHERE suite = ?")
    ]
    units = [
        [unit, json.loads(metrics), json.loads(judge or "null"), score]
        for unit, metrics, judge, score in rows(
            "SELECT unit_id, metrics, judge, score FROM item_results WHERE suite = ?"
        )
    ]
    metrics = rows(
        "SELECT language, metric, value, ci_lo, ci_hi, n FROM run_metrics"
        " WHERE suite = ? AND metric != '_calib_sha'"
    )
    issues = rows("SELECT issue_id, severity, count, rates, examples FROM issues WHERE suite = ?")
    (version,) = conn.execute("SELECT scorer_version FROM scorings WHERE current = 1").fetchone()
    return {
        "requests": _sha([*calls, *({"wire": b} for b in wire)]),
        "artefacts": _sha(outputs),
        "scores": _sha([*units, *metrics, *issues]),
        "judge": _sha(judged),
        "scorer": str(version),
    }


def missing_labels(conn: sqlite3.Connection, suite: str) -> list[str]:
    """The judge labels no scored unit got (canaries do not count: they move no score)."""
    seen: set[tuple[str, str]] = set()
    rows = conn.execute(
        "SELECT judge, metrics FROM item_results WHERE suite = ? AND judge NOT NULL", (suite,)
    )
    for rec, metrics in ((json.loads(r[0]), json.loads(r[1])) for r in rows):
        if suite == "extract":
            seen |= {("rescued", x) for x in LABELS[suite]["rescued"] if metrics.get(f"rescued_{x}")}
            seen |= {("fact", f["verdict"]) for f in (rec.get("facts") or {}).values()}
            seen |= {
                (k, c[v])
                for c in rec.get("claims") or []
                for k, v in (("claim", "label"), ("reason", "reason"))
            }
        elif v := rec.get("verdict"):
            seen |= {("checklist", x["label"]) for x in v["checklist"]}
            seen |= {("statement", x["label"]) for x in v["statements"]}
            seen.add(("abstention", v["abstention"]))
    want = [(place, label) for place, labels in LABELS[suite].items() for label in labels]
    return [f"{place} {label}" for place, label in want if (place, label) not in seen]


def _files(run_directory: Path) -> list[str]:
    """What the worker and the scorer loaded (``kmeval.runner.common.trace_files``)."""
    traced = sorted(run_directory.glob("*.files.json"))
    if len(traced) != 2:
        raise RuntimeError(f"{len(traced)} file lists of 2 (worker, scorer) under {run_directory}")
    return sorted({*ALWAYS, *(f for t in traced for f in json.loads(t.read_text(encoding="utf-8")))})


def measure(pack: Path, work: Path, km_root: Path, *, every_label: bool = True) -> SuiteFingerprint:
    """The fingerprint of one pack under the km tree and the kmeval code this process runs. A pack too small
    to draw every judge label is refused (``every_label``: the tiny test packs)."""
    m = Pack(pack).manifest
    packs = work / "packs"
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(pack, packs / m.pack_id)
    bare = m.model_copy(update={"calibration": {}})
    (packs / m.pack_id / "MANIFEST.json").write_text(bare.model_dump_json(), encoding="utf-8")
    with stub_run(packs, {m.suite: m.pack_id}, work / "run", km_root) as (conn, wire, judged):
        parts = _hash_run(conn, m.suite, wire, judged, {work: "<work>", km_root: "<km>"})
        if every_label and (never := missing_labels(conn, m.suite)):
            raise RuntimeError(
                f"{m.pack_id}: no scored unit got the label {', '.join(never)}: a changed rule for it"
                " would not be seen"
            )
    toml = tomllib.loads((km_root / "km.toml").read_text(encoding="utf-8"))
    parts |= {**pack_parts(pack, m), "settings": _sha([settings_of(m.suite, toml)])}
    return SuiteFingerprint.of(VERSION, parts, _files(work / "run" / "runs" / "fid"))


def differing(a: SuiteFingerprint, b: SuiteFingerprint) -> list[str]:
    """The parts in which two fingerprints differ ("version" when they were made by other rules)."""
    if a.version != b.version:
        return ["version"]
    return sorted(k for k in {*a.parts, *b.parts} if a.parts.get(k) != b.parts.get(k))


def by_suite(manifests: Iterable[Manifest]) -> dict[str, str]:
    """``{suite: sha}`` as a run stores it (packs without a fingerprint left out)."""
    out: dict[str, str] = defaultdict(str)
    for m in manifests:
        if m.suite_fingerprint is not None:
            out[m.suite] = m.suite_fingerprint.sha
    return dict(out)
