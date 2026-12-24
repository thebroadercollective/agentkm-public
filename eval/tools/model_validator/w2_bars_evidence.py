"""W8-2 step 5b — the window-2 bars EVIDENCE script (lane B).

The owner's **construct-validity rule** (session 70, D-IMPL-246) says every evaluation criterion
must be shown to sit on a firm foundation BEFORE it is pinned or read: (a) what property of the
MEASURED THING moves it; (b) what else moves it; (c) its ceiling/floor under the arms' REAL
emissions, **computed from frozen logs by a committed script, never assumed**; (d) evidence it
separates a known-better from a known-worse case. This is that committed script for the window-2
candidate bars of ``eval/packs/model-validator/PREREG-e6-w2.md`` §4.

**What it is, and what it is not.** It is PURE over FROZEN files — no model plane, no harness, no
mutation. Its ONE database read is the optional retrieval-bound ceiling of §4.2, bounded per
OI-201 (index-backed on ``retrieval_traces``' primary key, a short ``statement_timeout``, a
conservative ``work_mem``, keyed by the task legs' own trace ids) on a ``--dsn`` that must not be
``km``. It produces a **RECOMMENDATION for owner acts 14a/14b** — ``gateable_candidate:
true|false`` plus a reason, per bar — and **never a verdict**: no bar is pinned here, no PASS/FAIL
is rendered (D-IMPL-278 decision 1; OI-386 — "a PASS printed on a report-only bar is not a
reading"). An EMPTY gated set is a legitimate outcome (window plan §7b).

**Provenance or nothing.** Every input is named explicitly on the command line as
``--input <name>=<path>``, every name comes from :data:`INPUT_SPECS`, and every given input's
sha256 lands in ``bars-evidence.json``. An input the script was not given is REFUSED (an unknown
name is an error, never a silent no-op); ``--expect-sha <name>=<sha256>`` pins an input's CONTENT
so a right-named wrong FILE is refused rather than reported under the wrong label (lane review
round 1, MAJOR-3); and a bar whose input is absent renders :data:`NOT_YET_AVAILABLE` rather than a
number. The CLI is stable across re-runs: the controller runs it once on today's substrate into a
``bars-evidence-draft/`` directory and again, unchanged, on the final inputs after the pin.

Usage::

    source .venv/bin/activate
    export PYTHONPATH=$PWD/src:$PWD/eval/tools
    python eval/tools/model_validator/w2_bars_evidence.py \\
        --out-dir eval/reports/session-86/e6-w2/bars-evidence-draft \\
        --input task_s81_per_question=eval/reports/session-81/oi341/task-per-question-fact-scores.json \\
        --input task_s81_report=eval/reports/session-81/oi341/task-report.json \\
        --input task_questions=eval/real/gold/task/questions.jsonl \\
        --input g10_answers=eval/reports/session-78/e-final/g10/ask \\
        --input g10_language_artifact=eval/reports/session-81/oi341/answer-language-ceiling-g10.json \\
        --input surge_run3_raw=eval/reports/session-85/surge/run3/grade/raw.jsonl \\
        --input surge_run2_raw=eval/reports/session-85/surge/run2/grade/raw.jsonl \\
        --input silver=eval/silver/retrieval-oi341/silver/silver-final.jsonl \\
        --input queries=eval/real/gold/retrieval/queries.jsonl \\
        --input seeds=eval/silver/retrieval-oi341/draw/subject-seeds.jsonl \\
        --input pool_manifest=eval/silver/retrieval-oi341/pool/pool-manifest.json \\
        --expect-sha surge_run3_raw=fe54c08f2685a2d7...   # D-IMPL-282's pinned run sha
        --ttft-p50-self-check 8.7                         # the S85 handoff's cited run-3 p50

The later inputs (``task_prefix_*``, ``task_postfix_*``, ``task_postfix_trace_ids``,
``task_postfix_gateway_ledger``) are REGISTERED NOW and tolerated absent, so the same runline
serves both passes.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from km.retrieval.coverage import answer_body
from model_validator.common import sha256_file, utc_now, write_json

# ---------------------------------------------------------------------------
# the input registry — the ONLY names this script accepts
# ---------------------------------------------------------------------------

#: What a section prints in place of a number when its input was not given.
NOT_YET_AVAILABLE = "not yet available"


class InputError(ValueError):
    """A refusal about the inputs — an unknown name, a missing path, a wrong kind/sha, a `km` DSN."""


class InputSpec:
    """One registered input: its kind, whether it is a directory, and what it feeds."""

    __slots__ = ("name", "kind", "what")

    def __init__(self, name: str, kind: str, what: str) -> None:
        self.name = name
        self.kind = kind  # "file" | "dir"
        self.what = what

    def __repr__(self) -> str:  # pragma: no cover - debugging only
        return f"InputSpec({self.name!r}, {self.kind!r})"


def _spec(name: str, kind: str, what: str) -> tuple[str, InputSpec]:
    return name, InputSpec(name, kind, what)


#: Every accepted ``--input`` name. Registered now for the legs that have not run yet
#: (``task_prefix_*`` / ``task_postfix_*``) so the CLI does not move between the two passes.
INPUT_SPECS: dict[str, InputSpec] = dict(
    [
        _spec(
            "task_s81_per_question",
            "file",
            "session-81 run 1 per-question fact scores (task-per-question-fact-scores.json)",
        ),
        _spec(
            "task_s81_report",
            "dir",
            "session-81 run 1 km-eval task report directory (task-report.json/*.json)",
        ),
        _spec(
            "task_s81_answers", "file", "session-81 run 1 answers jsonl {qid, answer} (optional)"
        ),
        _spec(
            "task_prefix_per_question", "file", "task-prefix (secondary known-worse) per-question"
        ),
        _spec("task_prefix_report", "dir", "task-prefix km-eval report directory"),
        _spec("task_prefix_answers", "file", "task-prefix answers jsonl {qid, answer}"),
        _spec("task_postfix_per_question", "file", "task-postfix (known-better) per-question"),
        _spec("task_postfix_report", "dir", "task-postfix km-eval report directory"),
        _spec("task_postfix_answers", "file", "task-postfix answers jsonl {qid, answer}"),
        _spec(
            "task_postfix_trace_ids",
            "file",
            "jsonl {qid, trace_id} of the task-postfix leg — the retrieval-bound ceiling's key",
        ),
        _spec(
            "task_postfix_gateway_ledger",
            "dir",
            "gateway_ledger.ledger_dir() root of the serial task-postfix leg (ttft_ms rows)",
        ),
        _spec("task_questions", "file", "eval/real/gold/task/questions.jsonl"),
        _spec("g10_answers", "dir", "the 31 frozen §G.10 answers (session-78 e-final g10/ask)"),
        _spec(
            "g10_language_artifact",
            "file",
            "session-81 answer-language-ceiling-g10.json — the fastText WITNESS readings",
        ),
        _spec("surge_run3_raw", "file", "session-85 surge run 3 grade/raw.jsonl (frozen config)"),
        _spec("surge_run2_raw", "file", "session-85 surge run 2 grade/raw.jsonl"),
        _spec("silver", "file", "the OI-341 retrieval silver (silver-final.jsonl)"),
        _spec("queries", "file", "the OI-341 retrieval queries (queries.jsonl, carries `pair`)"),
        _spec("seeds", "file", "the OI-341 subject seeds (subject-seeds.jsonl)"),
        _spec(
            "pool_manifest",
            "file",
            "the pool manifest whose `pool_sha256` IDENTIFIES the recall reading's pool",
        ),
        _spec(
            "corpus_manifest",
            "file",
            "eval/real/corpus/manifest.json — sha256 → gold doc path (retrieval-bound ceiling)",
        ),
    ]
)

#: The task RUNS this script knows, in report order, with the label every reading must carry.
TASK_RUNS: dict[str, str] = {
    "task_s81": "different serve (no reasoning parser), session 81",
    "task_prefix": "pre-fix prompt + default thinking under a 2048 shared budget — three variables",
    "task_postfix": "the frozen code (D-IMPL-282), HEAD — the known-better side",
}

#: PREREG-e6-w2 §4.5 / plan MINOR-2: the ONE label the run 2 → run 3 pair may carry.
TTFT_PAIR_LABEL = (
    "metric responsiveness — different pack, k = 8 sibling-loaded plane, mover = the thinking "
    "switch; NOT a model-separation (d)"
)

#: The recommendation rule for `task_fact_score` (d), PRE-REGISTERED here so it is visible in the
#: artefact BEFORE the branch that uses it can be taken (lane review round 1, MINOR-1).
FACT_SCORE_D_RULE = (
    "RECOMMENDATION RULE, pre-registered here before any pair exists: recommend gateable only "
    "when the PAIRED mean delta over the identical questions exceeds 2 x its own standard error "
    "(sample sd / sqrt n) — i.e. the separation is larger than the metric's per-question spread. "
    "The exact sign test over the non-tied questions is computed and reported BESIDE it, never "
    "as the rule: fact_score is a coarse ratio with heavy ties. This rule is a recommendation "
    "input to owner acts 14a/14b, not a pin."
)

#: Section order in both artefacts.
BAR_ORDER = (
    "task_fact_score",
    "task_provenance_score",
    "provenance_verified_fraction",
    "answer_language_violations",
    "ttft_p90",
    "answer_length",
    "recall_at_k",
)

#: (a) and (b) per bar, in PREREG-e6-w2 §4's words (the citation is beside each).
CLAUSES: dict[str, dict[str, str]] = {
    "task_fact_score": {
        "cite": "PREREG-e6-w2 §4.1",
        "a": (
            "whether the composer, on the SAME retrieved candidates, states the facts "
            "`expected_facts` names."
        ),
        "b": (
            "the pack's own list, carried: **regex authoring style** (a loose regex inflates it, a "
            "tight one deflates it), **answer length**, the composer's **post-check strip** (7 of 31 "
            "§G.10 answers shipped with sentences removed — OI-369), retrieval itself, and the "
            "composer prompt. **A 27B is longer-winded than an 8B under the same prompt**, and a "
            "coverage-rewarding scorer reads that as quality — `[OPEN-3]` owns the length control. "
            "And the SCORER GENERATION moves it: a paired reading across two scorer generations, "
            "or across two `gold_manifest_content_hash` values, is not a paired reading."
        ),
    },
    "task_provenance_score": {
        "cite": "PREREG-e6-w2 §4.2",
        "a": ("whether the shipped answer cites the documents the fact is not obtainable without."),
        "b": (
            "the 22-citation cap (12 chunks + 10 pages, OI-370) MECHANICALLY BOUNDS this metric "
            "whenever |required documents| approaches it; plus the post-check strip (OI-369), "
            "answer length and retrieval. **And the DENOMINATOR moves it**: before OI-387 a "
            "question requiring no citation document scored a free 1.0, so the reported macro was "
            "taken over 44 rows of which 22 were vacuous; the current scorer scores `None` there "
            "and macros over the 22 real rows. The reachable ceiling is further bounded by the "
            "adapter's own credit rule: only CHUNK-kind citations count (page-kind citations never "
            "reach `cited_docs` — 256 of the 572 §G.10 citations were page-kind), the document is "
            "credited through `documents.meta.intake_relpath` or, absent that, the corpus "
            "manifest's sha256 index, and a canonical span resolving to False is dropped (NFR-5)."
        ),
    },
    "provenance_verified_fraction": {
        "cite": "PREREG-e6-w2 §4.2, the reading reported BESIDE `task_provenance_score`",
        "a": (
            "whether the citations the answer DID emit resolve byte-exactly to a raw span — a "
            "deterministic invariant-1 reading at the answer surface. It is the one metric in this "
            "window with a genuine NON-MODEL enforcement mechanism behind it (`km.common.spanmap`)."
        ),
        "b": (
            "how many chunk-kind citations the answer emits at all (the denominator), the "
            "availability of the derived canonical text (an unverifiable citation is counted "
            "`unverified` rather than as a resolution error), and the post-check strip. It does "
            "NOT measure coverage of "
            "the required set and is **never merged with `task_provenance_score`**."
        ),
    },
    "answer_language_violations": {
        "cite": "PREREG-e6-w2 §4.3",
        "a": "the language policy: *answers in the query language* (CLAUDE.md; a standing invariant).",
        "b": (
            "the instrument. E-final's \"29/31\" measured the ROUTER's `query_language` against the "
            "seed label, and `answers.answer_language` is copied from the router — so nothing "
            "measured the emitted answer. THE GATE'S MECHANISM IS `tier2.language_policy_count` "
            "(`dominant_script` vs `script_of_code` through `km.common.lang` — script-level, no "
            "model in the loop); `km.ingest.langdetect.predict_top_label` is the FINER reported "
            "second witness and is NOT a non-model mechanism. Short answers, mixed-script technical "
            "answers and quoted source spans all move a script-share reading. **The decision rule "
            "is a bare MAJORITY of letter shares (`lang.dominant_script`, no threshold)**, so "
            "anything that moves an answer's script mix across 0.5 moves the verdict: quoted "
            "source spans in the other script, Latin technical vocabulary, formulae, titles."
        ),
    },
    "ttft_p90": {
        "cite": "PREREG-e6-w2 §4.5, as restated for this serve (plan §2 lane B, MINOR-2)",
        "a": (
            'the PREREG says "the served model\'s prefill cost at the production prompt shape". '
            "⚠ RESTATED for THIS serve and THIS instrument: the surge driver's `ttft_ms` is "
            "`perf_counter` from `ask()` ENTRY to the first streamed delta, so the window contains "
            "**dispatcher admission + the whole retrieval stack (embeds, ANN, FTS, rerank) + the "
            "reasoning trace + the first emitted token** — and on the frozen configuration nothing "
            "streams until the trace ends. It is not prefill, and a 27B with a different thinking "
            "verbosity moves it for reasons unrelated to prefill."
        ),
        "b": (
            "co-residency, the retrieval stack's own latency, prompt length, streaming buffer size, "
            "and whether anything else is served. Read on an idle plane, serially, by the controller."
        ),
    },
    "answer_length": {
        "cite": "PREREG-e6-w2 §4.1 (b) / window plan §7b `[OPEN-3]`",
        "a": (
            "`[OPEN-3]` is a CONTROL, not a bar: answer length is the confound a coverage-rewarding "
            "scorer reads as quality when a larger model is simply longer-winded."
        ),
        "b": (
            "the composer prompt, the reasoning budget, the retrieved pool's size, the post-check "
            "strip and the abstention vocabulary — all of them, which is why it is a control."
        ),
    },
    "recall_at_k": {
        "cite": "PREREG-e6-w2 §4.7",
        "a": (
            "nothing on the candidate side: **a generation swap cannot move retrieval recall at "
            "all**. The reading has exactly one job here — it must NOT move."
        ),
        "b": (
            "pooled recall is 1.0 by construction for any query whose only relevant judgment is the "
            "subject seed and whose seed is retrieved, so the ceiling is an artefact of the DRAW, "
            "not of the stack. A movement is a TRIPWIRE on §2's pool-validity rule, not a candidate "
            "reading. Every figure carries its POOL IDENTITY and depth (PREREG-oi341 §3 rule 3), "
            "and no figure from one pool is compared with one from another (refusal 8)."
        ),
    },
}


# ---------------------------------------------------------------------------
# small pure helpers
# ---------------------------------------------------------------------------


def sha256_dir(path: Path | str) -> str:
    """A deterministic sha256 over a DIRECTORY: sorted ``relpath\\0filesha`` lines, hashed.

    Directory inputs (the frozen §G.10 answers, a km-eval report directory, a gateway-ledger
    root) need a provenance token exactly as much as a file input does, and a token that moves
    when any member's bytes move.
    """
    import hashlib

    root = Path(path)
    lines: list[str] = []
    for p in sorted(q for q in root.rglob("*") if q.is_file()):
        lines.append(f"{p.relative_to(root).as_posix()}\0{sha256_file(p)}")
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def read_jsonl(path: Path | str) -> list[dict]:
    """Every non-empty JSON object line of ``path``."""
    out: list[dict] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def pctl(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile on the sorted values (``None`` on an empty sequence).

    Stated because a percentile convention is part of a reading: index
    ``floor(q*(n-1) + 0.5)`` — round HALF UP, not Python's banker's rounding — into the ascending
    order, no interpolation. It is the same convention the session-85 handoff's TTFT p50 was read
    with, which is why :func:`build_evidence`'s ``ttft_p50_self_check_s`` can reproduce it.
    """
    if not values:
        return None
    s = sorted(values)
    idx = math.floor(q * (len(s) - 1) + 0.5)  # round HALF UP, not Python's banker's rounding
    return s[max(0, min(len(s) - 1, idx))]


def describe(values: Sequence[float]) -> dict:
    """n / macro (mean) / p10 / p50 / p90 / min / max — the distribution shape a (c) needs."""
    vals = [float(v) for v in values]
    if not vals:
        return {"n": 0, "macro": None, "p10": None, "p50": None, "p90": None}
    return {
        "n": len(vals),
        "macro": sum(vals) / len(vals),
        "sd": statistics.pstdev(vals) if len(vals) > 1 else 0.0,
        "p10": pctl(vals, 0.10),
        "p50": pctl(vals, 0.50),
        "p90": pctl(vals, 0.90),
        "min": min(vals),
        "max": max(vals),
    }


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Spearman's rho (Pearson over average ranks). ``None`` when undefined."""
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def sign_test_p(n_better: int, n_worse: int) -> float | None:
    """Two-sided exact sign-test p over the non-tied pairs (``None`` when there are none)."""
    n = n_better + n_worse
    if n == 0:
        return None
    k = max(n_better, n_worse)
    tail = sum(math.comb(n, i) for i in range(k, n + 1)) / (2.0**n)
    return min(1.0, 2.0 * tail)


#: A decimal point between digits is not a sentence end (``1.5 m``) — masked before counting.
_DECIMAL_RE = re.compile(r"(?<=\d)[.,](?=\d)")
#: A terminator run that is actually followed by whitespace or the end of the text.
_TERMINATOR_RE = re.compile(r"[.!?…]+(?=\s|$)")
_CITE_MARKER_RE = re.compile(r"\[\d{1,3}\]")


def sentence_count(markdown: str) -> int:
    """APPROXIMATE sentence count: terminator runs followed by whitespace/end, decimals masked.

    Approximate on purpose and labelled as such wherever it is rendered — abbreviations, list
    markers and ellipses in quoted prose all move it. It is a report-only length control
    (`[OPEN-3]`), never a bar.
    """
    text = _DECIMAL_RE.sub("•", markdown).rstrip()
    if not text.strip():
        return 0
    n = len(_TERMINATOR_RE.findall(text))
    if text[-1] not in ".!?…":
        n += 1  # an unterminated trailing fragment is one more sentence
    return n


def citation_marker_count(markdown: str) -> int:
    return len(_CITE_MARKER_RE.findall(markdown))


# ---------------------------------------------------------------------------
# input parsing
# ---------------------------------------------------------------------------


def parse_inputs(pairs: Iterable[str]) -> dict[str, Path]:
    """``name=path`` pairs → ``{name: Path}``, refusing anything not in :data:`INPUT_SPECS`."""
    known = ", ".join(sorted(INPUT_SPECS))
    out: dict[str, Path] = {}
    for raw in pairs:
        if "=" not in raw:
            raise InputError(f"--input wants name=path, got {raw!r}; known names: {known}")
        name, _, value = raw.partition("=")
        name, value = name.strip(), value.strip()
        spec = INPUT_SPECS.get(name)
        if spec is None:
            raise InputError(f"unknown input name {name!r}; known names: {known}")
        if name in out:
            raise InputError(f"input {name!r} given twice")
        path = Path(value)
        if not path.exists():
            raise InputError(f"input {name!r}: no such path {value!r}")
        if spec.kind == "dir" and not path.is_dir():
            raise InputError(f"input {name!r} must be a DIRECTORY, got a file: {value!r}")
        if spec.kind == "file" and not path.is_file():
            raise InputError(f"input {name!r} must be a FILE, got a directory: {value!r}")
        out[name] = path
    return out


def parse_expect_shas(pairs: Iterable[str]) -> dict[str, str]:
    """``name=sha256`` pairs → ``{name: sha}``; the CONTENT pin of :func:`input_shas`."""
    out: dict[str, str] = {}
    for raw in pairs:
        if "=" not in raw:
            raise InputError(f"--expect-sha wants name=sha256, got {raw!r}")
        name, _, sha = raw.partition("=")
        name, sha = name.strip(), sha.strip().lower()
        if name not in INPUT_SPECS:
            raise InputError(f"--expect-sha names an unknown input {name!r}")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise InputError(f"--expect-sha {name!r}: {sha!r} is not a sha256 hex digest")
        out[name] = sha
    return out


def input_shas(inputs: dict[str, Path], expect: dict[str, str] | None = None) -> dict[str, dict]:
    """Every given input's sha, with ``--expect-sha`` enforced (MAJOR-3: a wrong FILE is refused)."""
    expect = expect or {}
    unknown = sorted(set(expect) - set(inputs))
    if unknown:
        raise InputError(f"--expect-sha given for inputs that were not supplied: {unknown}")
    rows: dict[str, dict] = {}
    for name, path in sorted(inputs.items()):
        spec = INPUT_SPECS[name]
        sha = sha256_dir(path) if spec.kind == "dir" else sha256_file(path)
        want = expect.get(name)
        if want is not None and want != sha:
            raise InputError(
                f"input {name!r} sha mismatch: expected {want}, {path} is {sha} — a right-named "
                "wrong file would have been reported under this label"
            )
        rows[name] = {
            "path": str(path),
            "kind": spec.kind,
            "what": spec.what,
            "sha256": sha,
            "expected_sha256": want,
            "sha_pinned": want is not None,
        }
    return rows


def database_of(dsn: str) -> str:
    """The database name of a DSN, without importing a driver."""
    tail = dsn.rsplit("/", 1)[-1]
    return tail.split("?", 1)[0]


# ---------------------------------------------------------------------------
# readers over the frozen artefacts
# ---------------------------------------------------------------------------


def load_per_question(path: Path) -> list[dict]:
    """The per-question fact-score rows (a JSON list, as session 81 wrote it)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):  # tolerate a {"readings": [...]} wrapper
        for key in ("readings", "rows", "questions"):
            if isinstance(data.get(key), list):
                return list(data[key])
        raise InputError(f"{path}: a per-question file must be a list of rows")
    return list(data)


def load_task_report(path: Path, *, run_id: str | None = None) -> dict:
    """The suite metrics of a km-eval task report DIRECTORY (``<dir>/<run_id>.json``).

    More than one report in one directory is REFUSED unless ``run_id`` names which — the earlier
    ``sorted(glob)[-1]`` picked the lexically-last uuid in silence (lane review round 1, NOTE).
    """
    files = sorted(Path(path).glob("*.json"))
    if not files:
        raise InputError(f"{path}: no report JSON inside")
    if run_id is not None:
        files = [f for f in files if f.stem == run_id]
        if not files:
            raise InputError(f"{path}: no report with run_id {run_id!r}")
    if len(files) > 1:
        raise InputError(
            f"{path}: {len(files)} report files ({[f.name for f in files]}) — name one with "
            "--report-run-id rather than letting the lexically-last uuid win"
        )
    data = json.loads(files[0].read_text(encoding="utf-8"))
    suites = data.get("suites") or []
    task = next((s for s in suites if s.get("suite") == "task"), suites[0] if suites else {})
    scores = task.get("scores") or {}
    return {
        "file": files[0].name,
        "run_id": data.get("run_id"),
        "gold_manifest": task.get("gold_manifest", {}),
        "metrics": scores.get("metrics", {}),
        "details": scores.get("details", {}) or {},
    }


def load_g10_answers(directory: Path) -> tuple[list[dict], int]:
    """The frozen §G.10 answers, loaded the way ``oi341_answer_language.ceiling`` loads them.

    Same files, same keys: ``answer_markdown`` is the prose, ``language`` is the SEED's query
    language (the thing the policy compares against) and ``query_language`` is the ROUTER's copy —
    kept apart here for the same reason that tool keeps them apart. fastText is NOT called: the
    witness readings are read from ``g10_language_artifact`` instead. Returns the rows AND the
    count of files skipped for an empty ``answer_markdown`` (an abstain in a future leg must not
    vanish from the denominator unseen).
    """
    rows: list[dict] = []
    skipped_empty = 0
    for path in sorted(Path(directory).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        markdown = data.get("answer_markdown")
        if markdown is None:
            continue  # not an answer file at all
        # Session 112 lane L-COV: the composer's answer (the code-appended coverage line removed iff post_check
        # carries "coverage"; the frozen pre-flip §G.10 files are read byte-identically).
        markdown = answer_body(markdown, data.get("post_check"))
        if not str(markdown).strip():
            skipped_empty += 1
            continue
        rows.append(
            {
                "item_id": data.get("qid"),
                "query_language": data.get("language"),
                "router_query_language": data.get("query_language"),
                "kind": data.get("intent"),
                "answer": markdown,
                "citations": data.get("citations") or [],
            }
        )
    return rows, skipped_empty


def load_sha_to_gold(manifest_path: Path | None) -> dict[str, str]:
    """``{sha256: gold doc path}`` through the SCORER'S OWN reader, never a hand parser.

    Lane review round 2, MAJOR-N1: a hand-rolled ``documents``/``entries``/dict-keyed parser read
    the PROMOTED real manifest (``eval/real/corpus/manifest.json``, ``manifest_version`` 2, whose
    entries live under a ``files`` LIST) as EMPTY — re-making the OI-341 R1 bug on the one frame a
    real-corpus document actually has. :func:`km.evalx.goldset.corpus_sha_index` is the reader the
    live task adapter uses, so calling it here makes the two agree by construction rather than by
    a second implementation kept in step by hope.

    It takes the corpus ROOT and appends ``manifest.json`` itself, so the input must be that file;
    anything else is refused rather than silently read by a different rule.
    """
    if manifest_path is None:
        return {}
    if manifest_path.name != "manifest.json":
        raise InputError(
            f"input 'corpus_manifest' must be a file named manifest.json (it is read through "
            f"km.evalx.goldset.corpus_sha_index, the adapter's own reader); got {manifest_path}"
        )
    from km.evalx.goldset import corpus_sha_index

    return corpus_sha_index(manifest_path.parent)


def load_surge_raw(path: Path) -> tuple[list[dict], dict]:
    """The surge driver's per-item rows PLUS the run's header identity.

    The header carries ``run_id`` / ``code_sha`` / ``composer_reasoning`` / ``pack_sha256`` /
    ``width`` — identity that makes a mislabelled file visible in the artefact (MAJOR-3).
    """
    rows = read_jsonl(path)
    header = next((r for r in rows if r.get("kind") == "header"), {})
    items = [r for r in rows if r.get("kind") != "header"]
    identity = {
        k: header.get(k)
        for k in (
            "run_id",
            "code_sha",
            "composer_reasoning",
            "pack_sha256",
            "width",
            "dsn_database",
            "started_utc",
        )
    }
    return items, identity


def load_ledger_rows(root: Path, bracket: str | None) -> tuple[list[dict], dict]:
    """Streaming ``ttft_ms`` rows from a gateway-ledger tree, bracketed by ``pid,start,end``.

    The ledger is a per-PROCESS JSONL under ``gateway_ledger.ledger_dir()`` — ``<date>/<host>-<pid>.jsonl``
    — and ``ttft_ms`` is written on the STREAMING path only, so a leg's rows are identified by its
    pid and its wall-clock window, never by "everything in the directory".
    """
    pid: int | None = None
    start: str | None = None
    end: str | None = None
    if bracket:
        parts = [p.strip() for p in bracket.split(",")]
        if len(parts) != 3:
            raise InputError("--ledger-bracket wants pid,start_iso,end_iso")
        pid = int(parts[0])
        start, end = parts[1], parts[2]
    rows: list[dict] = []
    for path in sorted(Path(root).rglob("*.jsonl")):
        for rec in read_jsonl(path):
            if rec.get("ttft_ms") is None or not rec.get("stream"):
                continue
            if pid is not None and int(rec.get("pid", -1)) != pid:
                continue
            ts = str(rec.get("ts") or "")
            if start is not None and not (start <= ts <= str(end)):
                continue
            rows.append(rec)
    return rows, {"pid": pid, "start": start, "end": end}


# ---------------------------------------------------------------------------
# the retrieval-bound ceiling (the one DB read)
# ---------------------------------------------------------------------------

#: OI-201: bounded, index-backed on the PRIMARY KEY, timeout + conservative work_mem.
_TRACE_GUARDS = ("SET LOCAL statement_timeout = '120s'", "SET LOCAL work_mem = '32MB'")


def fetch_candidate_docs_pg(dsn: str, trace_ids: list[str]) -> dict[str, dict[str, set[str]]]:
    """``{trace_id: {"stages": {doc}, "selected": {doc}}}`` for what each trace retrieved.

    Two readings, never merged (lane review round 1, MINOR-4): ``stages`` is the UNION of every
    arm's candidates (dense, FTS, the page arm) and is therefore "retrieved by any arm"; ``selected``
    is what was actually handed to the composer, which is the ceiling the composer faced. A document
    reachable only through the ``sha256:`` frame is returned under the ``sha256:`` prefix so the
    caller can resolve it through the corpus manifest and REPORT it separately: the task adapter
    credits a document through ``documents.meta.intake_relpath`` OR, absent that, the manifest's
    sha256 index (``_ensure_chunk_meta``: ``gold_doc_for(rel) if rel else sha_to_gold.get(sha)``),
    and on this corpus the sha frame is the only one that resolves.

    Bounded per OI-201: one ``= ANY`` read on ``km.retrieval_traces``' PRIMARY KEY, then one
    ``= ANY`` read on ``km.chunks`` joined to ``km.documents`` by ``doc_id`` — both index-backed,
    both inside a READ ONLY transaction with a statement timeout and a conservative ``work_mem``.
    Never a scan, never a sort of a vector column.
    """
    from sqlalchemy import create_engine, text

    from km.common.db import _to_sqlalchemy_url
    from km.evalx.adapters_live_retrieval import gold_doc_for

    # the project is psycopg3: a bare `postgresql://` URL makes SQLAlchemy reach for psycopg2,
    # which is not installed. Reuse the ONE normalizer rather than re-deriving the scheme here.
    engine = create_engine(
        _to_sqlalchemy_url(dsn), connect_args={"options": "-csearch_path=km,public"}
    )
    per_trace: dict[str, dict[str, set[str]]] = {}
    meta: dict[str, tuple[str | None, str | None]] = {}
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        for stmt in _TRACE_GUARDS:
            conn.execute(text(stmt))
        rows = conn.execute(
            text(
                "SELECT trace_id::text AS trace_id, stages, selected"
                "  FROM km.retrieval_traces WHERE trace_id = ANY(:ids)"
            ),
            {"ids": list(trace_ids)},
        ).all()
        wanted: set[str] = set()
        raw: dict[str, dict[str, set[str]]] = {}
        for r in rows:
            stages_ids = _collect_chunk_ids(r.stages)
            selected_ids = _collect_chunk_ids(r.selected)
            raw[r.trace_id] = {"stages": stages_ids | selected_ids, "selected": selected_ids}
            wanted |= stages_ids | selected_ids
        if wanted:
            crows = conn.execute(
                text(
                    "SELECT c.chunk_id::text AS chunk_id,"
                    "       d.meta ->> 'intake_relpath' AS rel, d.sha256 AS sha256"
                    "  FROM km.chunks c JOIN km.documents d USING (doc_id)"
                    " WHERE c.chunk_id = ANY(:ids)"
                ),
                {"ids": sorted(wanted)},
            ).all()
            meta = {r.chunk_id: (r.rel, r.sha256) for r in crows}
    for trace_id, arms in raw.items():
        out: dict[str, set[str]] = {}
        for arm, ids in arms.items():
            docs: set[str] = set()
            for cid in ids:
                rel, sha = meta.get(cid, (None, None))
                if rel:
                    docs.add(gold_doc_for(rel))
                elif sha:
                    docs.add(f"sha256:{sha}")
            out[arm] = docs
        per_trace[trace_id] = out
    return per_trace


def _collect_chunk_ids(blob: Any) -> set[str]:
    """Every ``chunk_id`` anywhere inside a trace's ``stages`` / ``selected`` JSON."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("chunk_id", "chunk_ids") and isinstance(value, str):
                    found.add(value)
                elif key == "chunk_ids" and isinstance(value, list):
                    found.update(str(v) for v in value if isinstance(v, str))
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(blob)
    return found


# ---------------------------------------------------------------------------
# the bar sections
# ---------------------------------------------------------------------------


def _clauses(bar: str) -> dict:
    c = CLAUSES[bar]
    return {"cite": c["cite"], "a": c["a"], "b": c["b"]}


def section_task_fact_score(inputs: dict[str, Path], *, report_run_id: str | None = None) -> dict:
    sec: dict[str, Any] = {
        "bar": "task_fact_score",
        "clauses": _clauses("task_fact_score"),
        "run_labels": dict(TASK_RUNS),
        "recommendation_rule": FACT_SCORE_D_RULE,
        "distributions": {},
        "macro_from_report": {},
        "paired_deltas": {},
        "pack_identity": {},
        "not_available": {},
    }
    per_q: dict[str, list[dict]] = {}
    for run in TASK_RUNS:
        key = f"{run}_per_question"
        if key in inputs:
            rows = load_per_question(inputs[key])
            per_q[run] = rows
            scores = [r.get("fact_score") for r in rows]
            missing = sum(1 for s in scores if s is None)
            d = describe([float(s) for s in scores if s is not None])
            d["label"] = TASK_RUNS[run]
            d["rows"] = len(rows)
            d["null_fact_scores"] = missing
            sec["distributions"][run] = d
        else:
            sec["not_available"][run] = NOT_YET_AVAILABLE
        rkey = f"{run}_report"
        if rkey in inputs:
            rep = load_task_report(inputs[rkey], run_id=report_run_id)
            sec["macro_from_report"][run] = {
                "fact_score": rep["metrics"].get("fact_score"),
                "gold_manifest_version": rep["gold_manifest"].get("version"),
                "gold_manifest_content_hash": rep["gold_manifest"].get("content_hash"),
                "label": TASK_RUNS[run],
            }
            sec["pack_identity"][run] = rep["gold_manifest"].get("content_hash")

    hashes = {r: h for r, h in sec["pack_identity"].items() if h}
    sec["pack_identity_equal"] = len(set(hashes.values())) <= 1
    sec["pack_identity_note"] = (
        "PREREG-e6-w2 §4.1 requires the pair to be paired over identical questions on the "
        "IDENTICAL frozen pack; the two runs' `gold_manifest_content_hash` values are compared "
        "here and a difference makes the pair unusable as (d)."
    )

    runs = [r for r in TASK_RUNS if r in per_q]
    for i, a in enumerate(runs):
        for b in runs[i + 1 :]:
            sec["paired_deltas"][f"{a}__vs__{b}"] = _paired(per_q[a], per_q[b], a, b)

    separates = sec["paired_deltas"].get("task_prefix__vs__task_postfix") or sec[
        "paired_deltas"
    ].get("task_s81__vs__task_postfix")
    if "task_postfix" not in per_q:
        sec["d"] = (
            "NOT COMPUTED — the known-better side (task-postfix, the frozen code) has not run. "
            f"Known-worse PRIMARY available: {'yes' if 'task_s81' in per_q else 'no'}."
        )
        sec["gateable_candidate"] = False
        sec["gateable_reason"] = (
            "(d) is absent: the known-better side (task-postfix) has not run, so nothing shows the "
            "metric separates a known-better from a known-worse case on this substrate. "
            "PREREG-e6-w2 §4.1 (d) records it as untested and the bar stays report-only."
        )
    elif not sec["pack_identity_equal"]:
        sec["d"] = {
            "pair": separates,
            "question": "REFUSED as a pair: the two runs name different gold_manifest_content_hash values",
        }
        sec["gateable_candidate"] = False
        sec["gateable_reason"] = (
            "the two task runs were scored on DIFFERENT pack bytes "
            f"(gold_manifest_content_hash {sorted(set(hashes.values()))}), so the paired reading is "
            "not the paired reading PREREG-e6-w2 §4.1 requires — report-only until both legs read "
            "the same frozen pack."
        )
    else:
        clears = bool(
            separates
            and separates.get("se_delta")
            and abs(separates["mean_delta"]) > 2.0 * float(separates["se_delta"])
        )
        sec["d"] = {
            "pair": separates,
            "question": (
                "does the macro delta exceed the per-question paired spread (SE of the paired "
                "deltas, and the exact sign test over non-tied questions)?"
            ),
            "rule": FACT_SCORE_D_RULE,
            "rule_clears": clears,
        }
        sec["gateable_candidate"] = clears
        sec["gateable_reason"] = (
            "the paired known-worse/known-better delta exceeds twice its own standard error over "
            "the identical questions (the pre-registered recommendation rule), so the metric "
            "separates the pair beyond its per-question spread — RECOMMENDED as gateable, to be "
            "ruled by the owner"
            if clears
            else "the paired delta does not exceed twice its own standard error over the identical "
            "questions (the pre-registered recommendation rule), so the reading does not separate "
            "the pair beyond its per-question spread — report-only recommended"
        )
    return sec


def _paired(rows_a: list[dict], rows_b: list[dict], name_a: str, name_b: str) -> dict:
    def index(rows: list[dict]) -> tuple[dict[str, float], list[str]]:
        vals: dict[str, float] = {}
        nulls: list[str] = []
        for r in rows:
            qid = r.get("qid")
            if not qid:
                continue
            score = r.get("fact_score")
            if score is None:
                nulls.append(str(qid))
                continue
            vals[str(qid)] = float(score)
        return vals, nulls

    a, nulls_a = index(rows_a)
    b, nulls_b = index(rows_b)
    common = sorted(set(a) & set(b))
    deltas = [b[q] - a[q] for q in common]
    n_better = sum(1 for d in deltas if d > 0)
    n_worse = sum(1 for d in deltas if d < 0)
    sd = statistics.stdev(deltas) if len(deltas) > 1 else 0.0  # SAMPLE sd for a paired SE
    return {
        "a": name_a,
        "b": name_b,
        "a_label": TASK_RUNS[name_a],
        "b_label": TASK_RUNS[name_b],
        "n": len(common),
        "questions_only_in_a": sorted(set(a) - set(b)),
        "questions_only_in_b": sorted(set(b) - set(a)),
        "null_fact_scores_a": nulls_a,
        "null_fact_scores_b": nulls_b,
        "mean_delta": (sum(deltas) / len(deltas)) if deltas else None,
        "sd_delta": sd,
        "sd_convention": "sample sd (statistics.stdev), n-1",
        "se_delta": (sd / math.sqrt(len(deltas))) if len(deltas) > 1 else None,
        "n_better": n_better,
        "n_worse": n_worse,
        "n_tied": len(deltas) - n_better - n_worse,
        "sign_test_p": sign_test_p(n_better, n_worse),
        "per_question": [{"qid": q, "delta": b[q] - a[q]} for q in common],
    }


def _provenance_reading(rep: dict, n_scored: int, n_all: int) -> dict:
    """One run's provenance reading, with its SCORER GENERATION named (MAJOR-2).

    The pre-OI-387 scorer macro-averaged 44 rows of which 22 were VACUOUS free 1.0s; the current
    scorer scores those `None` and macros over the 22 real rows, reporting the split in
    ``details.provenance_scored`` / ``provenance_vacuous``. A number from one generation and a
    number from the other are not comparable, and a pair across them would read a phantom delta.
    """
    metrics = rep["metrics"]
    details = rep["details"]
    reported = metrics.get("provenance_score")
    scored = details.get("provenance_scored")
    vacuous = details.get("provenance_vacuous")
    if scored is not None:
        return {
            "provenance_score": reported,
            "scorer_generation": "current (post-OI-387)",
            "denominator": scored,
            "vacuous_rows": vacuous,
            "recomputed_on_scored_denominator": reported,
            "note": "the report already macros over the non-vacuous rows; no recomputation needed",
        }
    honest = None
    if reported is not None and n_scored:
        honest = (float(reported) * n_all - (n_all - n_scored)) / n_scored
    return {
        "provenance_score": reported,
        "scorer_generation": "pre-OI-387: macro over all rows, the vacuous ones scored a free 1.0",
        "denominator": n_all,
        "vacuous_rows": n_all - n_scored,
        "recomputed_on_scored_denominator": honest,
        "note": (
            f"the reported {reported} is a {n_all}-row macro that includes {n_all - n_scored} "
            "vacuous free wins (OI-387). Recomputed on the "
            f"{n_scored} scored questions: {honest}. The CURRENT scorer would report the "
            "recomputation, so a pair that puts this reported number against a leg scored today "
            "reads a phantom delta."
        ),
    }


def section_task_provenance(
    inputs: dict[str, Path],
    *,
    dsn: str | None,
    fetch_candidate_docs: Callable[[str, list[str]], dict[str, dict[str, set[str]]]] | None,
    report_run_id: str | None = None,
) -> dict:
    sec: dict[str, Any] = {
        "bar": "task_provenance_score",
        "clauses": _clauses("task_provenance_score"),
        "readings": {},
        "not_available": {},
    }
    if "task_questions" not in inputs:
        sec["not_available"]["task_questions"] = NOT_YET_AVAILABLE
        sec["required_citation_docs_sizes"] = None
        sec["scored_questions"] = None
        sec["cap"] = {"status": NOT_YET_AVAILABLE}
        sec["retrieval_bound"] = {"status": "not computed (no traces given)"}
        sec["scorer_generations"] = []
        sec["cross_generation_pair"] = False
        sec["gateable_candidate"] = False
        sec["gateable_reason"] = (
            "(c) is not computable without the pack: neither the cap reading nor the "
            "retrieval-bound ceiling exists, and PREREG-e6-w2 §4.2 keeps the bar report-only "
            "until (c) and (d) land."
        )
        return sec

    questions = read_jsonl(inputs["task_questions"])
    sizes: dict[str, int] = {}
    scored: list[dict] = []
    for q in questions:
        reqs = q.get("required_citation_docs") or []
        sizes[str(len(reqs))] = sizes.get(str(len(reqs)), 0) + 1
        if reqs:
            scored.append(q)
    sec["required_citation_docs_sizes"] = dict(sorted(sizes.items(), key=lambda kv: int(kv[0])))
    sec["scored_questions"] = len(scored)
    max_req = max((len(q.get("required_citation_docs") or []) for q in questions), default=0)
    sizes_of_scored = {k: v for k, v in sec["required_citation_docs_sizes"].items() if k != "0"}
    sec["cap"] = {
        "cap_citations": 22,
        "composition": "12 chunks + 10 pages (OI-370)",
        "scored_question_size_histogram": sizes_of_scored,
        "max_required_docs_on_this_pack": max_req,
        "binding": bool(max_req > 22),
        "ceiling_per_scored_question": 1.0,
        "note": (
            "the 22-citation cap does NOT bind on this pack: the scored questions' "
            f"|required_citation_docs| histogram is {sizes_of_scored}, so min(1, 22/|required|) is "
            f"1.0 for every one of the {len(scored)} scored questions. Recorded NON-BINDING with "
            "the sizes, per plan MINOR-1 — a cap-bound ceiling of 1.0 computes nothing."
        ),
    }

    generations: list[str] = []
    for run in TASK_RUNS:
        rkey = f"{run}_report"
        if rkey in inputs:
            rep = load_task_report(inputs[rkey], run_id=report_run_id)
            reading = _provenance_reading(rep, len(scored), len(questions))
            reading["label"] = TASK_RUNS[run]
            reading["provenance_verified_fraction"] = rep["metrics"].get(
                "provenance_verified_fraction"
            )
            reading["pvf_note"] = (
                "provenance_verified_fraction is reported BESIDE provenance_score and never "
                "merged with it (PREREG-e6-w2 §4.2) — it has its own section below"
            )
            sec["readings"][run] = reading
            generations.append(reading["scorer_generation"])
        else:
            sec["not_available"][rkey] = NOT_YET_AVAILABLE
    sec["scorer_generations"] = sorted(set(generations))
    sec["cross_generation_pair"] = len(set(generations)) > 1
    if sec["cross_generation_pair"]:
        sec["cross_generation_flag"] = (
            "⚠ the readings above come from DIFFERENT scorer generations — a delta across them is "
            "a scorer artefact, not a model difference. Compare the "
            "`recomputed_on_scored_denominator` column, never the reported column."
        )

    sec["retrieval_bound"] = _retrieval_bound(
        inputs, scored, dsn=dsn, fetch_candidate_docs=fetch_candidate_docs
    )
    sec["d"] = (
        "the same known-worse / known-better TASK pair as §4.1; unavailable until task-postfix runs"
        if "task_postfix_report" not in inputs
        else "the pair's provenance_score readings, above — compared on ONE scorer generation only"
    )
    sec["gateable_candidate"] = False
    sec["gateable_reason"] = (
        "(c) as the PREREG names it is VACUOUS on this pack — the 22-citation cap does not bind — "
        "and the real ceiling is the retrieval-bound one, whose status is "
        f'"{sec["retrieval_bound"]["status"]}"; (d) is the task pair, which is '
        f"{'not yet available' if 'task_postfix_report' not in inputs else 'available but not yet shown to separate'}"
        + (
            "; and the readings available today span two SCORER GENERATIONS, which no pairing may "
            "cross"
            if sec["cross_generation_pair"]
            else ""
        )
        + ". PREREG-e6-w2 §4.2 keeps the bar report-only until (c) and (d) land."
    )
    return sec


def _retrieval_bound(
    inputs: dict[str, Path],
    scored: list[dict],
    *,
    dsn: str | None,
    fetch_candidate_docs: Callable[[str, list[str]], dict[str, dict[str, set[str]]]] | None,
) -> dict:
    other_bounds = [
        "only CHUNK-kind citations reach `cited_docs` — a page-kind citation never credits its "
        "document (adapters_live_task.audit_citations, the `page` branch `continue`s)",
        "a cited chunk whose canonical span RESOLVES to False is excluded (NFR-5); an "
        "UNVERIFIABLE (None) span is still counted",
        "a document is credited through `documents.meta.intake_relpath` OR, when that is absent, "
        "through the corpus manifest's sha256 index — `adapters_live_task._ensure_chunk_meta` "
        "reads `gold_doc_for(rel) if rel else sha_to_gold.get(sha256)`, and on THIS corpus the "
        "sha frame is the only one that resolves (measured: every candidate document of two "
        "km_surge traces came back sha-only). A chunk whose sha is not in the manifest is "
        "credited by NEITHER frame and is counted here as `unmapped`",
        "the 22-citation cap, which does not bind on this pack",
    ]
    if "task_postfix_trace_ids" not in inputs or dsn is None:
        return {
            "status": "not computed (no traces given)",
            "other_ceiling_bounds": other_bounds,
            "why": (
                "needs --input task_postfix_trace_ids=<jsonl {qid, trace_id}> AND a --dsn naming "
                "the clone; the read is index-backed on retrieval_traces' primary key (OI-201)"
            ),
        }
    traces = read_jsonl(inputs["task_postfix_trace_ids"])
    by_qid = {
        str(t["qid"]): str(t["trace_id"]) for t in traces if t.get("qid") and t.get("trace_id")
    }
    fetch = fetch_candidate_docs or fetch_candidate_docs_pg
    docs_by_trace = fetch(dsn, sorted(set(by_qid.values())))
    sha_to_gold = load_sha_to_gold(inputs.get("corpus_manifest"))

    arms = {"stages_union": "stages", "selected_only": "selected"}
    result: dict[str, Any] = {
        "status": "computed",
        "scored": len(scored),
        "other_ceiling_bounds": other_bounds,
        "arms_note": (
            "`stages_union` is 'retrieved by ANY arm' (dense, FTS, page arm, plus selected); "
            "`selected_only` is what was handed to the composer and is THE ceiling the composer "
            "faced. They are reported separately and never merged."
        ),
    }
    no_trace = [str(q.get("id")) for q in scored if str(q.get("id")) not in by_qid]
    denom = len(scored) - len(no_trace)
    result["with_trace"] = denom
    result["without_trace"] = no_trace
    for arm_name, arm_key in arms.items():
        hits = 0
        misses: list[str] = []
        via_relpath: list[str] = []
        via_sha: list[str] = []
        unmapped_shas = 0
        for q in scored:
            qid = str(q.get("id"))
            trace_id = by_qid.get(qid)
            if trace_id is None:
                continue
            got_raw = (docs_by_trace.get(trace_id) or {}).get(arm_key, set())
            by_relpath = {d for d in got_raw if not d.startswith("sha256:")}
            by_sha: set[str] = set()
            for d in got_raw:
                if not d.startswith("sha256:"):
                    continue
                mapped = sha_to_gold.get(d.split(":", 1)[1])
                if mapped:
                    by_sha.add(mapped)
                else:
                    unmapped_shas += 1
            required = set(q.get("required_citation_docs") or [])
            if required & by_relpath:
                hits += 1
                via_relpath.append(qid)
            elif required & by_sha:
                hits += 1  # the adapter's OWN second frame — a real credit, not a courtesy
                via_sha.append(qid)
            else:
                misses.append(qid)
        result[arm_name] = {
            "in_candidate_set": hits,
            "credited_via_intake_relpath": via_relpath,
            "credited_via_corpus_manifest_sha256": via_sha,
            "candidate_chunks_with_an_unmapped_sha256": unmapped_shas,
            "misses": misses,
            "ceiling": (hits / denom) if denom else None,
            "reading": (
                f"retrieval-bound ({arm_name}): {hits}/{denom} of the scored questions with a "
                "trace had their required document in that candidate set, by the two-frame credit "
                "rule the task adapter actually applies. A provenance_score above this is "
                "unreachable."
            ),
        }
    result["ceiling"] = result["selected_only"]["ceiling"]
    result["reading"] = result["selected_only"]["reading"]
    return result


def section_provenance_verified_fraction(
    inputs: dict[str, Path], *, report_run_id: str | None = None
) -> dict:
    """The reading PREREG §4.2 names as the gateable `abs-min` in this family — its own (a)-(d)."""
    sec: dict[str, Any] = {
        "bar": "provenance_verified_fraction",
        "clauses": _clauses("provenance_verified_fraction"),
        "readings": {},
        "not_available": {},
    }
    for run in TASK_RUNS:
        rkey = f"{run}_report"
        if rkey not in inputs:
            sec["not_available"][rkey] = NOT_YET_AVAILABLE
            continue
        rep = load_task_report(inputs[rkey], run_id=report_run_id)
        m = rep["metrics"]
        sec["readings"][run] = {
            "label": TASK_RUNS[run],
            "provenance_verified_fraction": m.get("provenance_verified_fraction"),
            "chunk_cites": m.get("provenance_chunk_cites"),
            "raw_span_ok": m.get("provenance_raw_span_ok"),
            "raw_span_unverified": m.get("provenance_raw_span_unverified"),
            "raw_span_failed": m.get("provenance_raw_span_failed"),
        }
    if "g10_answers" in inputs:
        rows, _ = load_g10_answers(inputs["g10_answers"])
        kinds: dict[str, int] = {}
        for r in rows:
            for c in r["citations"]:
                k = str(c.get("kind"))
                kinds[k] = kinds.get(k, 0) + 1
        sec["g10_citation_kind_census"] = dict(sorted(kinds.items()))
        sec["g10_citation_note"] = (
            "the frozen §G.10 answers' citation mix, because only CHUNK-kind citations enter this "
            "reading's denominator at all — a page-heavy answer has a thin denominator"
        )
    sec["c"] = (
        "ceiling 1.0 and floor 0.0 by construction (a ratio of resolved to emitted chunk "
        "citations). The incumbent's own reading is in the table above; a 1.0 reading with a "
        "denominator of N means N of N emitted chunk citations resolved byte-exactly."
    )
    sec["d"] = {
        "available": False,
        "construction": (
            "the cheap known-worse case is a PERTURBED citation — take one frozen answer's cited "
            "chunk, move its canonical offsets, and show the reading drops below 1.0. It needs the "
            "spanmap and the derived canonical text, which are NOT frozen files, so it is outside "
            "this pure script and is named here rather than faked."
        ),
    }
    sec["gateable_candidate"] = False
    sec["gateable_reason"] = (
        "PREREG-e6-w2 §4.2 names this as the gateable `abs-min` in this family and it is the one "
        "reading here with a genuine NON-MODEL enforcement mechanism — but its (d) is NOT computed "
        "by this script (the perturbation needs the spanmap, not a frozen file), so lane B "
        "recommends report-only and names the construction the owner can fund."
    )
    return sec


def _letters(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def synthetic_mixed_script_control(rows: list[dict], shares: Sequence[float] = ()) -> dict:
    """(d)'s SECOND control: mixed-script answers CONSTRUCTED from the frozen ones.

    The label-swap control only ever presents pure-script text, so it is caught by construction and
    never touches the gate's decision boundary. `dominant_script` decides by a bare MAJORITY of
    letter shares, so the cases that matter are the mixed ones:

    * **known-worse that can be MISSED** — an English answer to a Russian query that quotes Russian
      source spans: once the quoted Cyrillic passes ~50 % the dominant script is Cyrillic and the
      violation is not flagged;
    * **false positive** — a correct Russian answer dense in Latin titles, terms and formulae: once
      the Latin share passes ~50 % it is flagged at a zero-tolerance bar.

    Both are CONSTRUCTED from frozen text (an EN answer's prose and an RU answer's prose), not
    emitted — labelled as such everywhere. Reported: the share at which the verdict flips.
    """
    from model_validator.tier2 import language_policy_count

    shares = shares or (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8)
    en = [r for r in rows if r.get("query_language") == "en"]
    ru = [r for r in rows if r.get("query_language") == "ru"]
    if not en or not ru:
        return {"status": "not computed (need both an en and a ru frozen answer)"}
    base_en = max(en, key=lambda r: len(str(r["answer"])))
    base_ru = max(ru, key=lambda r: len(str(r["answer"])))

    def blend(base: str, donor: str, target: float) -> str:
        """``base`` plus enough ``donor`` text that donor letters are ~``target`` of the total."""
        base_n = _letters(base)
        want = int(round(target / (1.0 - target) * base_n)) if target < 1.0 else base_n * 10
        taken: list[str] = []
        count = 0
        while count < want:
            for ch in donor:
                taken.append(ch)
                if ch.isalpha():
                    count += 1
                    if count >= want:
                        break
            else:
                continue
            break
        return base + "\n\n" + "".join(taken)

    def leg(base: dict, donor: dict, claimed: str, expect_violation: bool) -> dict:
        points = []
        flip_at = None
        for target in shares:
            text = blend(str(base["answer"]), str(donor["answer"]), target)
            reading = language_policy_count(
                [{"item_id": f"synthetic-{target}", "query_language": claimed, "answer": text}]
            )
            row = reading["rows"][0]
            flagged = bool(row["mismatch"])
            points.append(
                {
                    "donor_letter_share_target": target,
                    "answer_script": row["answer_script"],
                    "answer_script_share": row["answer_script_share"],
                    "flagged": flagged,
                    "correct": flagged == expect_violation,
                }
            )
            if flip_at is None and flagged != expect_violation:
                flip_at = target
        return {
            "base": base["item_id"],
            "donor": donor["item_id"],
            "claimed_query_language": claimed,
            "expected_violation": expect_violation,
            "flip_at_donor_share": flip_at,
            "points": points,
        }

    return {
        "status": "computed",
        "label": "CONSTRUCTED from frozen answers, not emitted",
        "known_worse_missed": leg(base_en, base_ru, "ru", True),
        "false_positive": leg(base_ru, base_en, "ru", False),
        "note": (
            "leg 1 is an ENGLISH answer to a RUSSIAN query with Russian source spans quoted "
            "beneath it — a real violation that the gate stops flagging once the quotes dominate. "
            "Leg 2 is a correct RUSSIAN answer carrying Latin-script technical text — a correct "
            "answer the gate starts flagging once the Latin share dominates. The mechanism is the "
            "script MAJORITY rule, not the vocabulary."
        ),
    }


def section_answer_language(inputs: dict[str, Path]) -> dict:
    sec: dict[str, Any] = {
        "bar": "answer_language_violations",
        "clauses": _clauses("answer_language_violations"),
        "gating_instrument": "model_validator.tier2.language_policy_count (script-level, model-free)",
        "witness_instrument": "km.ingest.langdetect.predict_top_label (fastText lid.176) — a MODEL",
        "not_available": {},
    }
    if "g10_answers" not in inputs:
        sec["not_available"]["g10_answers"] = NOT_YET_AVAILABLE
        sec["false_positive_rate"] = None
        sec["control_catch_rate"] = None
        sec["mixed_script_control"] = {"status": NOT_YET_AVAILABLE}
        sec["gateable_candidate"] = False
        sec["gateable_reason"] = (
            "(c) and (d) are not computed: the 31 frozen §G.10 answers were not given, so the "
            "gating instrument's false-positive rate and the controls' catch rates are absent. "
            "PREREG-e6-w2 §4.3 keeps the bar report-only until they land."
        )
        return sec

    from model_validator.tier2 import language_policy_count

    rows, skipped_empty = load_g10_answers(inputs["g10_answers"])
    sec["answers_loaded"] = len(rows)
    sec["skipped_empty_answers"] = skipped_empty
    gate_raw = language_policy_count(rows)
    sec["gate_raw_markdown"] = _gate_summary(gate_raw)

    # (c)'s real margin: how far each answer sits from the 0.5 majority boundary.
    margins: dict[str, list[tuple[str, float]]] = {}
    for row in gate_raw["rows"]:
        lang = str(row.get("query_language") or "?")
        share = row.get("answer_script_share")
        if share is None or not row.get("comparable"):
            continue
        margins.setdefault(lang, []).append((str(row.get("item_id")), float(share)))
    sec["script_share_margin"] = {}
    for lang, pairs in sorted(margins.items()):
        shares = [s for _, s in pairs]
        worst = min(pairs, key=lambda p: p[1])
        sec["script_share_margin"][lang] = {
            "n": len(shares),
            "min": min(shares),
            "p10": pctl(shares, 0.10),
            "p50": pctl(shares, 0.50),
            "min_item": worst[0],
            "distance_to_majority_boundary": min(shares) - 0.5,
        }
    sec["script_share_note"] = (
        "the decision boundary is a bare majority (0.5). These are the DOMINANT script's shares on "
        "the frozen answers: the smallest one is how close the accepted substrate ever came to "
        "flipping — the real (c) margin, which '0 of 31' does not show."
    )

    try:  # the same pre-clean the S81 witness artefact used, reported as a SECOND reading
        from oi341_answer_language import clean_answer  # type: ignore[import-not-found]

        cleaned = [dict(r, answer=clean_answer(str(r["answer"]))) for r in rows]
        sec["gate_cleaned_prose"] = _gate_summary(language_policy_count(cleaned))
        sec["gate_cleaned_prose"]["note"] = (
            "the same rows after oi341_answer_language.clean_answer (fenced blocks, pinned notes, "
            "link targets, [N] markers and numeral/unit lines removed) — reported because markup "
            "and quoted source spans are exactly what move a script-share reading"
        )
    except Exception as exc:  # pragma: no cover - only if the S81 tool is unavailable
        sec["gate_cleaned_prose"] = {"status": f"not computed ({exc})"}

    fp = gate_raw["mismatches"]
    comparable = gate_raw["comparable"]
    sec["false_positive_rate"] = (fp / comparable) if comparable else None
    sec["false_positive_note"] = (
        "the 31 §G.10 answers are an ACCEPTED substrate — each is in its query language — so every "
        "mismatch the GATING instrument reports on them is a false positive. That rate is (c)."
    )

    swapped = []
    for r in rows:
        lang = str(r.get("query_language") or "")
        if lang not in ("en", "ru"):
            continue
        swapped.append(dict(r, query_language=("ru" if lang == "en" else "en")))
    ctl = language_policy_count(swapped) if swapped else None
    caught = ctl["mismatches"] if ctl else 0
    ctl_comparable = ctl["comparable"] if ctl else 0
    sec["control_label_swap"] = {
        "n": len(swapped),
        "comparable": ctl_comparable,
        "caught": caught,
        "missed": [
            r["item_id"]
            for r, row in zip(swapped, (ctl or {}).get("rows", []), strict=False)
            if row.get("comparable") and not row.get("mismatch")
        ],
        "note": (
            "(d) leg 1, the MIS-LANGUAGED CONTROL: the same answers with query_language swapped "
            "en↔ru. It is a control on PURE-SCRIPT text only — the swap never moves an answer "
            "across the 0.5 majority boundary, so being caught 31/31 is caught by construction."
        ),
    }
    sec["control_catch_rate"] = (caught / ctl_comparable) if ctl_comparable else None
    sec["mixed_script_control"] = synthetic_mixed_script_control(rows)

    sec["witness"] = {"status": NOT_YET_AVAILABLE}
    sec["disagreements"] = []
    if "g10_language_artifact" in inputs:
        art = json.loads(inputs["g10_language_artifact"].read_text(encoding="utf-8"))
        readings = art.get("readings") or []
        by_qid = {str(r.get("qid")): r for r in readings}
        measurable = sum(1 for r in readings if r.get("measurable"))
        disagreements = sum(1 for r in readings if r.get("measurable") and r.get("agrees") is False)
        sec["witness"] = {
            "source": str(inputs["g10_language_artifact"]),
            "instrument": art.get("instrument"),
            "readings": len(readings),
            "measurable": measurable,
            "unmeasurable": len(readings) - measurable,
            "disagreements": disagreements,
            "note": (
                "read from the session-81 artefact, not re-run: fastText is the WITNESS, never the "
                "gate (PREREG-e6-w2 §4.3, D-IMPL-191 — a zero-tolerance rule needs a NON-MODEL "
                "mechanism)"
            ),
        }
        gate_rows = {str(r.get("item_id")): r for r in gate_raw["rows"]}
        for qid, w in sorted(by_qid.items()):
            g = gate_rows.get(qid)
            if g is None or not g.get("comparable") or not w.get("measurable"):
                continue
            gate_says_violation = bool(g.get("mismatch"))
            witness_says_violation = w.get("agrees") is False
            if gate_says_violation != witness_says_violation:
                sec["disagreements"].append(
                    {
                        "qid": qid,
                        "gate_mismatch": gate_says_violation,
                        "witness_disagrees": witness_says_violation,
                        "witness_label": w.get("detected_label"),
                        "query_language": g.get("query_language"),
                    }
                )

    mixed = sec["mixed_script_control"]
    blind_spot = (
        "the gate's decision rule is a script MAJORITY, so an English answer quoting more than "
        "~50 % Russian is MISSED and a Russian answer more than ~50 % Latin is a FALSE POSITIVE — "
        "constructed cases, which NO frozen emission exercises"
    )
    if mixed.get("status") == "computed":
        kw_leg = mixed["known_worse_missed"]
        fp_leg = mixed["false_positive"]
        blind_spot = (
            "the gate's decision rule is a script MAJORITY: on constructed blends of TWO NAMED "
            f"frozen answers (base `{kw_leg['base']}` + donor `{kw_leg['donor']}`, and base "
            f"`{fp_leg['base']}` + donor `{fp_leg['donor']}` — the longest EN and RU rows, so "
            "these flip points are those two rows' and not a distribution) the known-worse case "
            f"stops being flagged at a donor share of {kw_leg['flip_at_donor_share']} and a "
            "CORRECT Russian answer starts being flagged at a Latin donor share of "
            f"{fp_leg['flip_at_donor_share']}. No frozen emission exercises either case."
        )
    sec["majority_rule_blind_spot"] = blind_spot

    clean = (
        sec["false_positive_rate"] == 0.0
        and sec["control_catch_rate"] == 1.0
        and gate_raw["not_comparable"] == 0
    )
    worst_share = min((m["min"] for m in sec["script_share_margin"].values()), default=None)
    sec["gateable_candidate"] = bool(clean)
    sec["gateable_reason"] = (
        "(c) the GATING instrument reports no violation on the accepted §G.10 substrate "
        f"(false-positive rate {_fmt(sec['false_positive_rate'])}, every row comparable, smallest "
        f"dominant-script share {_fmt(worst_share)}) and (d) "
        "the label-swap control is caught on every swapped answer — RECOMMENDED gateable for the "
        "zero-tolerance abs-max, SUBJECT TO: " + blind_spot.rstrip(".") + "; and to the "
        "instrument's own stated limit (`comparable: false` once a second Latin-script language is "
        "activated). The owner rules it at act 14a/14b with that limit in view"
        if clean
        else "(c)/(d) do not both clear: "
        f"false-positive rate {_fmt(sec['false_positive_rate'])}, label-swap catch rate "
        f"{_fmt(sec['control_catch_rate'])}, non-comparable rows {gate_raw['not_comparable']} — "
        "report-only recommended until the instrument reads clean on frozen emissions"
    )
    return sec


def _gate_summary(reading: dict) -> dict:
    return {
        "answers": reading["answers"],
        "comparable": reading["comparable"],
        "not_comparable": reading["not_comparable"],
        "mismatches": reading["mismatches"],
        "rate": reading["rate"],
        "active_languages": reading["active_languages"],
        "ambiguous_scripts": reading["ambiguous_scripts"],
        "method": reading["method"],
    }


def section_ttft(
    inputs: dict[str, Path],
    *,
    ledger_bracket: str | None,
    ttft_p50_self_check_s: float | None,
) -> dict:
    sec: dict[str, Any] = {
        "bar": "ttft_p90",
        "clauses": _clauses("ttft_p90"),
        "readings": {},
    }
    for run, key in (("surge_run2", "surge_run2_raw"), ("surge_run3", "surge_run3_raw")):
        if key not in inputs:
            sec["readings"][run] = {"status": NOT_YET_AVAILABLE}
            continue
        rows, identity = load_surge_raw(inputs[key])
        ttfts = [float(r["ttft_ms"]) / 1000.0 for r in rows if r.get("ttft_ms") is not None]
        compls = [
            float(r["completion_ms"]) / 1000.0 for r in rows if r.get("completion_ms") is not None
        ]
        gaps = [
            (float(r["completion_ms"]) - float(r["ttft_ms"])) / 1000.0
            for r in rows
            if r.get("ttft_ms") is not None and r.get("completion_ms") is not None
        ]
        missing = [r for r in rows if r.get("ttft_ms") is None]
        empty_selection = sum(
            1 for r in missing if (r.get("post_check") or {}).get("empty_selection")
        )
        imputed = [
            float(r["ttft_ms"]) / 1000.0
            if r.get("ttft_ms") is not None
            else float(r.get("completion_ms") or 0.0) / 1000.0
            for r in rows
        ]
        sec["readings"][run] = {
            "status": "computed",
            "run_identity": identity,
            "items": len(rows),
            "n": len(ttfts),
            "items_without_ttft": len(missing),
            "items_without_ttft_empty_selection": empty_selection,
            "items_without_ttft_cause": (
                "an abstention with `post_check.empty_selection` and zero citations: no generate "
                "call was made, so there is no first token. They are EXCLUDED from the percentiles, "
                "not imputed."
            ),
            "ttft_p50_s": pctl(ttfts, 0.50),
            "ttft_p90_s": pctl(ttfts, 0.90),
            "ttft_p90_s_if_abstentions_imputed": pctl(imputed, 0.90),
            "exclusion_sensitivity_note": (
                "p90 with the abstentions imputed at their own completion time is reported beside "
                "the excluded reading so the exclusion is visible, not assumed immaterial"
            ),
            "completion_p50_s": pctl(compls, 0.50),
            "completion_p90_s": pctl(compls, 0.90),
            "completion_minus_ttft_p50_s": pctl(gaps, 0.50),
            "completion_minus_ttft_p90_s": pctl(gaps, 0.90),
            "gap_note": (
                "completion − TTFT is how much time remains AFTER the first token: a small gap is "
                "the evidence that nothing streams until the reasoning trace ends"
            ),
            "percentile_convention": "nearest rank, index floor(q*(n-1) + 0.5) — round HALF UP — on the ascending order",
        }

    r3 = sec["readings"].get("surge_run3", {})
    if ttft_p50_self_check_s is not None and r3.get("ttft_p50_s") is not None:
        sec["self_check"] = {
            "expected_p50_s": ttft_p50_self_check_s,
            "computed_p50_s": r3["ttft_p50_s"],
            "tolerance_s": 0.2,
            "reproduced": abs(r3["ttft_p50_s"] - ttft_p50_self_check_s) <= 0.2,
            "note": (
                "the session-85 handoff cites run 3's TTFT p50 as ~8.7 s; this script recomputes it "
                "from the same frozen raw.jsonl as its own self-check. The expected value is a CLI "
                "argument, never a default — a future run-3 input may legitimately differ."
            ),
        }
    else:
        sec["self_check"] = {
            "status": "not requested — give --ttft-p50-self-check the handoff's cited value to reproduce it"
        }

    r2 = sec["readings"].get("surge_run2", {})
    if r2.get("status") == "computed" and r3.get("status") == "computed":
        sec["run2_to_run3"] = {
            "label": TTFT_PAIR_LABEL,
            "run2_p90_s": r2["ttft_p90_s"],
            "run3_p90_s": r3["ttft_p90_s"],
            "delta_p90_s": r3["ttft_p90_s"] - r2["ttft_p90_s"],
            "delta_p50_s": r3["ttft_p50_s"] - r2["ttft_p50_s"],
        }
    else:
        sec["run2_to_run3"] = {"status": NOT_YET_AVAILABLE, "label": TTFT_PAIR_LABEL}

    if "task_postfix_gateway_ledger" in inputs:
        rows, bracket = load_ledger_rows(inputs["task_postfix_gateway_ledger"], ledger_bracket)
        ttfts = [float(r["ttft_ms"]) / 1000.0 for r in rows]
        sec["readings"]["task_postfix_gateway_ledger"] = {
            "status": "computed",
            "bracket": bracket,
            "bracket_argument": "--ledger-bracket",
            "n": len(ttfts),
            "ttft_p50_s": pctl(ttfts, 0.50),
            "ttft_p90_s": pctl(ttfts, 0.90),
            "source": (
                "per-PROCESS JSONL under gateway_ledger.ledger_dir() (<date>/<host>-<pid>.jsonl); "
                "ttft_ms is written on the STREAMING path only"
            ),
        }
    else:
        sec["readings"]["task_postfix_gateway_ledger"] = {
            "status": NOT_YET_AVAILABLE,
            "input_name": "task_postfix_gateway_ledger",
            "bracket_argument": "--ledger-bracket",
            "design": (
                "the serial task-postfix leg's own TTFT reading: point the input at "
                "gateway_ledger.ledger_dir() and bracket the leg with --ledger-bracket "
                "<pid>,<start_iso>,<end_iso>. Rows are kept only where stream is true and ttft_ms "
                "is present. This is the reading that could supply (d) on an idle plane, serially."
            ),
        }

    sec["d"] = {
        "available": False,
        "why": (
            "the only pair on the frozen substrate is run 2 → run 3, and it is labelled "
            f'"{TTFT_PAIR_LABEL}". It evidences that the metric responds to a latency change, '
            "not that it separates a slower MODEL at the bar's own read (serial, idle, OI-341 "
            "queries). A p90 over ~31 queries is a thin tail, and a bar on a thin tail reads "
            "sampling noise as a regression (PREREG-e6-w2 §4.5 (d))."
        ),
    }
    sec["gateable_candidate"] = False
    sec["gateable_reason"] = (
        "recommended report-only: (a) does not hold as the PREREG states it on this serve or this "
        "instrument (the window is admission + the retrieval stack + the trace + the first token, "
        "not prefill) and the only pair available is metric responsiveness, NOT a "
        "model-separation (d). Gateable only if the bracket's own serial, idle-plane reading "
        "supplies (d); the tolerance itself is `[OPEN-5]`, ruled at the bracket's pre-execution "
        "review, never here."
    )
    return sec


def section_answer_length(inputs: dict[str, Path]) -> dict:
    sec: dict[str, Any] = {
        "bar": "answer_length",
        "clauses": _clauses("answer_length"),
        "sentence_count_note": (
            "sentence counts are APPROXIMATE (terminator runs followed by whitespace, decimals "
            "masked); abbreviations and list markers move them. A report-only control, never a bar."
        ),
        "distributions": {},
        "fact_score_vs_length_spearman": {},
        "not_available": {},
    }
    for run in TASK_RUNS:
        key = f"{run}_per_question"
        akey = f"{run}_answers"
        chars: list[float] = []
        sentences: list[float] = []
        cites: list[float] = []
        facts: list[float] = []
        if key in inputs:
            rows = load_per_question(inputs[key])
            for r in rows:
                if r.get("answer_chars") is not None and r.get("fact_score") is not None:
                    chars.append(float(r["answer_chars"]))
                    facts.append(float(r["fact_score"]))
        if akey in inputs:
            for r in read_jsonl(inputs[akey]):
                text_ = answer_body(r.get("answer") or r.get("markdown"), r.get("post_check"))
                if not text_:
                    continue
                sentences.append(float(sentence_count(text_)))
                cites.append(float(citation_marker_count(text_)))
        if not chars and not sentences:
            sec["not_available"][run] = NOT_YET_AVAILABLE
            continue
        sec["distributions"][run] = {
            "label": TASK_RUNS[run],
            "chars": describe(chars),
            "sentences": describe(sentences)
            if sentences
            else {"n": 0, "status": NOT_YET_AVAILABLE},
            "citation_markers": describe(cites) if cites else {"n": 0, "status": NOT_YET_AVAILABLE},
        }
        if len(chars) >= 3 and len(facts) == len(chars):
            sec["fact_score_vs_length_spearman"][run] = {
                "rho": spearman(facts, chars),
                "n": len(chars),
                "note": (
                    "Spearman of per-question fact_score against answer length in characters — the "
                    "`[OPEN-3]` control: a positive rho is the confound the PREREG names"
                ),
            }

    for run, key in (("surge_run2", "surge_run2_raw"), ("surge_run3", "surge_run3_raw")):
        if key not in inputs:
            continue
        rows, _ = load_surge_raw(inputs[key])
        chars, sentences, cites = [], [], []
        for r in rows:
            md = answer_body(r.get("markdown"), r.get("post_check"))
            if not md:
                continue
            chars.append(float(len(md)))
            sentences.append(float(sentence_count(md)))
            cites.append(float(citation_marker_count(md)))
        if chars:
            sec["distributions"][run] = {
                "label": "the surge pack (report-only by charter, D-IMPL-278 decision 1)",
                "chars": describe(chars),
                "sentences": describe(sentences),
                "citation_markers": describe(cites),
            }

    sec["d"] = "not applicable — `[OPEN-3]` is a CONTROL, not a candidate bar"
    sec["gateable_candidate"] = False
    sec["gateable_reason"] = (
        "`[OPEN-3]` is the length CONTROL for `task_fact_score`, not a bar of its own. It is "
        "recorded report-only by construction; a criterion more sensitive to the implementation "
        "than to the thing measured is not a criterion (owner rule, session 70)."
    )
    return sec


def section_recall(inputs: dict[str, Path]) -> dict:
    sec: dict[str, Any] = {
        "bar": "recall_at_k",
        "clauses": _clauses("recall_at_k"),
        "relevance_threshold": "grade >= 2",
        "not_available": {},
    }
    missing = [n for n in ("silver", "queries", "seeds") if n not in inputs]
    if missing:
        for n in missing:
            sec["not_available"][n] = NOT_YET_AVAILABLE
        sec["pool_identity"] = {"status": NOT_YET_AVAILABLE}
        sec["per_pair"] = {}
        sec["overall"] = {"status": NOT_YET_AVAILABLE}
        sec["d_clause"] = "unavailable"
        sec["gateable_candidate"] = False
        sec["gateable_reason"] = (
            "not computed (silver/queries/seeds not given); and it is a TRIPWIRE by "
            "PREREG-e6-w2 §4.7 in any case, never a bar."
        )
        return sec

    silver = read_jsonl(inputs["silver"])
    queries = read_jsonl(inputs["queries"])
    seeds = read_jsonl(inputs["seeds"])

    pool: dict[str, Any] = {
        "status": "declared by the inputs only",
        "silver_sha_input": "silver",
        "queries_sha_input": "queries",
        "note": (
            "PREREG-oi341 §3 rule 3 / refusal 8: every recall figure carries its POOL IDENTITY and "
            "depth, and no figure is compared across pools. The shas are in the inputs table."
        ),
    }
    if "pool_manifest" in inputs:
        man = json.loads(inputs["pool_manifest"].read_text(encoding="utf-8"))
        pool.update(
            {
                "status": "from the pool manifest",
                "label": man.get("label"),
                "pool_sha256": man.get("pool_sha256"),
                "seed": man.get("seed"),
                "generated_utc": man.get("generated_utc"),
                "pooling_bias": man.get("pooling_bias"),
            }
        )
    sec["pool_identity"] = pool

    rel: dict[str, set[str]] = {}
    for row in silver:
        if int(row.get("grade") or 0) >= 2:
            rel.setdefault(str(row.get("qid")), set()).add(str(row.get("chunk_id")))
    graded: dict[tuple[str, str], int] = {
        (str(r.get("qid")), str(r.get("chunk_id"))): int(r.get("grade") or 0) for r in silver
    }
    seed_chunks: dict[str, set[str]] = {}
    for row in seeds:
        seed_chunks.setdefault(str(row.get("qid")), set()).add(str(row.get("chunk_id")))

    qids = {str(q.get("id") or q.get("qid")) for q in queries}
    silver_qids = {str(r.get("qid")) for r in silver}
    sec["coverage"] = {
        "queries": len(qids),
        "silver_qids": len(silver_qids),
        "silver_qids_not_in_queries": sorted(silver_qids - qids),
        "queries_without_silver": sorted(qids - silver_qids),
        "flag": (
            "⚠ the silver and the queries file do not cover each other; the reading is over the "
            "INTERSECTION and the pool identity above says which pool the silver belongs to"
            if (silver_qids - qids) or (qids - silver_qids)
            else "the silver and the queries file cover each other"
        ),
    }
    seeds_below_threshold = sorted(
        qid for qid in qids for cid in seed_chunks.get(qid, set()) if graded.get((qid, cid), 0) < 2
    )
    sec["seeds_graded_below_threshold"] = {
        "n": len(seeds_below_threshold),
        "qids": seeds_below_threshold,
        "note": (
            "a query whose own subject seed is graded < 2 can never be counted 'seed-only' — it is "
            "in the denominator as 'not seed-only' by construction, which makes the share below a "
            "LOWER bound on the artefactual part of the ceiling"
        ),
    }

    per_pair: dict[str, dict] = {}
    seed_only_qids: list[str] = []
    for q in queries:
        qid = str(q.get("id") or q.get("qid"))
        pair = str(q.get("pair") or "unknown")
        bucket = per_pair.setdefault(
            pair,
            {"queries": 0, "queries_with_relevant": 0, "seed_only": 0, "zero_relevant": 0},
        )
        bucket["queries"] += 1
        relevant = rel.get(qid, set())
        if not relevant:
            bucket["zero_relevant"] += 1
            continue
        bucket["queries_with_relevant"] += 1
        if relevant <= seed_chunks.get(qid, set()):
            bucket["seed_only"] += 1
            seed_only_qids.append(qid)
    for bucket in per_pair.values():
        denom = bucket["queries_with_relevant"]
        bucket["seed_only_share"] = (bucket["seed_only"] / denom) if denom else None

    total_with = sum(b["queries_with_relevant"] for b in per_pair.values())
    total_seed_only = sum(b["seed_only"] for b in per_pair.values())
    sec["per_pair"] = dict(sorted(per_pair.items()))
    sec["overall"] = {
        "queries": sum(b["queries"] for b in per_pair.values()),
        "queries_with_relevant": total_with,
        "seed_only": total_seed_only,
        "zero_relevant": sum(b["zero_relevant"] for b in per_pair.values()),
        "seed_only_share": (total_seed_only / total_with) if total_with else None,
    }
    sec["seed_only_qids"] = sorted(seed_only_qids)
    sec["repooled_pack"] = (
        "not yet available (silver pending) — the session-86 re-pool has no labelled silver yet, "
        "so this reading is on the pool named above and is NOT compared with any other pool "
        "(PREREG-oi341 refusal 8)"
    )
    sec["c"] = (
        "the per-pair share of queries whose ONLY relevant judgment (grade >= 2) is the subject "
        "seed: for those queries pooled recall is 1.0 by construction whenever the seed is "
        "retrieved, so that share IS the artefactual part of the ceiling."
    )
    sec["d_clause"] = "unavailable"
    sec["gateable_candidate"] = False
    sec["gateable_reason"] = (
        "a generation swap cannot move retrieval recall, so this reading is a TRIPWIRE on the "
        "pool-validity rule and never a bar (PREREG-e6-w2 §4.7); (d) is recorded unavailable — "
        "there is no known-better/known-worse retrieval pair on this corpus."
    )
    return sec


# ---------------------------------------------------------------------------
# assembly + rendering
# ---------------------------------------------------------------------------


def build_evidence(
    inputs: dict[str, Path],
    *,
    out_dir: Path | str | None = None,
    dsn: str | None = None,
    fetch_candidate_docs: Callable[[str, list[str]], dict[str, dict[str, set[str]]]] | None = None,
    ledger_bracket: str | None = None,
    ttft_p50_self_check_s: float | None = None,
    expect_sha: dict[str, str] | None = None,
    report_run_id: str | None = None,
) -> dict:
    """Every section, plus the provenance header. Pure except the optional retrieval-bound read."""
    if dsn is not None and database_of(dsn) == "km":
        raise InputError(
            "--dsn names the production database `km`; the retrieval-bound ceiling reads a CLONE "
            "only (the task legs ran on km_surge)"
        )
    evidence: dict[str, Any] = {
        "tool": "eval/tools/model_validator/w2_bars_evidence.py",
        "utc": utc_now(),
        "purpose": (
            "W8-2 step 5b — construct-validity evidence (a)-(d) per candidate window-2 bar, from "
            "FROZEN files. A RECOMMENDATION for owner acts 14a/14b, never a verdict and never a pin."
        ),
        "governing": [
            "eval/packs/model-validator/PREREG-e6-w2.md §4",
            "docs/plans/wave-8/w8-2-retrieval-window-plan.md §7b",
            "docs/plans/wave-8/w8-2-step5-window2-prep-plan.md lane B (as folded: MINOR-1, MINOR-2)",
            "eval/reports/session-86/reviews/lane-B-round1.md (as folded: MAJOR-1..3, MINOR-1..5)",
            "CLAUDE.md — construct-validity review (D-IMPL-246)",
        ],
        "report_only": True,
        "verdict": None,
        "dsn_database": database_of(dsn) if dsn else None,
        "inputs": input_shas(inputs, expect_sha),
        "inputs_registry": {n: {"kind": s.kind, "what": s.what} for n, s in INPUT_SPECS.items()},
        "bars": {},
    }
    evidence["bars"]["task_fact_score"] = section_task_fact_score(
        inputs, report_run_id=report_run_id
    )
    evidence["bars"]["task_provenance_score"] = section_task_provenance(
        inputs,
        dsn=dsn,
        fetch_candidate_docs=fetch_candidate_docs,
        report_run_id=report_run_id,
    )
    evidence["bars"]["provenance_verified_fraction"] = section_provenance_verified_fraction(
        inputs, report_run_id=report_run_id
    )
    evidence["bars"]["answer_language_violations"] = section_answer_language(inputs)
    evidence["bars"]["ttft_p90"] = section_ttft(
        inputs, ledger_bracket=ledger_bracket, ttft_p50_self_check_s=ttft_p50_self_check_s
    )
    evidence["bars"]["answer_length"] = section_answer_length(inputs)
    evidence["bars"]["recall_at_k"] = section_recall(inputs)
    evidence["recommendations"] = {
        bar: {
            "gateable_candidate": evidence["bars"][bar]["gateable_candidate"],
            "reason": evidence["bars"][bar]["gateable_reason"],
        }
        for bar in BAR_ORDER
    }
    if out_dir is not None:
        evidence["out_dir"] = str(out_dir)
    return evidence


def _fmt(value: Any, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _dist_line(label: str, d: dict) -> str:
    if not d or d.get("n") in (0, None):
        return f"- {label}: {NOT_YET_AVAILABLE}"
    return (
        f"- {label}: n = {d['n']}, macro {_fmt(d.get('macro'))}, "
        f"p10 {_fmt(d.get('p10'))} / p50 {_fmt(d.get('p50'))} / p90 {_fmt(d.get('p90'))}"
    )


def render_md(evidence: dict) -> str:
    """The human artefact. One section per bar, (a)-(d) then a RECOMMENDATION — never a verdict."""
    out: list[str] = []
    out.append("# W8-2 step 5b — window-2 bars: construct-validity evidence")
    out.append("")
    out.append(f"Generated {evidence['utc']} by `{evidence['tool']}` over FROZEN files.")
    out.append("")
    out.append(
        "**This document is report-only.** Each section ends with `gateable_candidate: true|false` "
        "and a reason — a RECOMMENDATION for owner acts 14a/14b. Nothing here pins a bar, and no "
        "verdict token is rendered (D-IMPL-278 decision 1; OI-386). An EMPTY gated set is a "
        "legitimate outcome and makes window 2 a report-only window (window plan §7b)."
    )
    out.append("")
    out.append("## Inputs (every sha256 recorded)")
    out.append("")
    out.append("| input | kind | sha256 | pinned | path |")
    out.append("|---|---|---|---|---|")
    for name, row in evidence["inputs"].items():
        out.append(
            f"| `{name}` | {row['kind']} | `{row['sha256'][:16]}…` | "
            f"{_fmt(row['sha_pinned'])} | `{row['path']}` |"
        )
    if not evidence["inputs"]:
        out.append("| — | — | — | — | (no inputs given) |")
    out.append("")
    out.append(
        "Inputs registered but not given on this run are listed per section as "
        f'"{NOT_YET_AVAILABLE}"; an input name outside the registry is refused; an input whose '
        "`--expect-sha` does not match its bytes is refused (a right-named wrong FILE would "
        "otherwise be reported under the wrong label)."
    )
    out.append("")

    for bar in BAR_ORDER:
        sec = evidence["bars"][bar]
        cl = sec["clauses"]
        out.append(f"## {bar}")
        out.append("")
        out.append(f"*{cl['cite']}*")
        out.append("")
        out.append(f"**(a)** {cl['a']}")
        out.append("")
        out.append(f"**(b)** {cl['b']}")
        out.append("")
        out.append("**(c)**")
        out.append("")
        out.extend(_render_c(bar, sec))
        out.append("")
        out.append("**(d)**")
        out.append("")
        out.extend(_render_d(bar, sec))
        out.append("")
        out.append(
            f"`gateable_candidate: {_fmt(sec['gateable_candidate'])}` — {sec['gateable_reason']}"
        )
        out.append("")

    out.append("## RECOMMENDATION for owner acts 14a/14b")
    out.append("")
    out.append("| bar | gateable_candidate | reason |")
    out.append("|---|---|---|")
    for bar in BAR_ORDER:
        rec = evidence["recommendations"][bar]
        reason = " ".join(str(rec["reason"]).split()).replace("|", "/")
        out.append(f"| `{bar}` | {_fmt(rec['gateable_candidate'])} | {reason} |")
    out.append("")
    out.append(
        "The owner rules the gated set (acts 14a `[OPEN-6]`, 14b `[OPEN-11]`). This script "
        "computes; it does not decide."
    )
    out.append("")
    return "\n".join(out)


def _render_c(bar: str, sec: dict) -> list[str]:
    out: list[str] = []
    if bar == "task_fact_score":
        for run, label in TASK_RUNS.items():
            d = sec["distributions"].get(run)
            line = _dist_line(f"`{run}` ({label})", d or {})
            if d and d.get("null_fact_scores"):
                line += f" — {d['null_fact_scores']} row(s) with a null fact_score, EXCLUDED"
            out.append(line)
        for key, pair in sec["paired_deltas"].items():
            out.append(
                f"- paired delta `{key}`: n = {pair['n']}, mean {_fmt(pair['mean_delta'])}, "
                f"sd {_fmt(pair['sd_delta'])} ({pair['sd_convention']}), "
                f"se {_fmt(pair['se_delta'])}, "
                f"better/worse/tied {pair['n_better']}/{pair['n_worse']}/{pair['n_tied']}, "
                f"sign-test p {_fmt(pair['sign_test_p'])}"
            )
        if sec["pack_identity"]:
            out.append(
                f"- pack identity (`gold_manifest_content_hash`): {sec['pack_identity']} — "
                f"equal across the runs given: {_fmt(sec['pack_identity_equal'])}"
            )
            out.append(f"- {sec['pack_identity_note']}")
    elif bar == "task_provenance_score":
        cap = sec["cap"]
        if cap.get("status"):
            out.append(f"- cap reading: {cap['status']}")
        else:
            out.append(
                f"- `required_citation_docs` sizes: {sec['required_citation_docs_sizes']}; "
                f"scored questions {sec['scored_questions']}"
            )
            out.append(f"- cap-bound ceiling: **non-binding** — {cap['note']}")
        rb = sec["retrieval_bound"]
        if rb["status"] == "computed":
            for arm in ("selected_only", "stages_union"):
                a = rb[arm]
                out.append(
                    f"- retrieval-bound `{arm}`: {a['in_candidate_set']}/{rb['with_trace']} "
                    f"(ceiling {_fmt(a['ceiling'])}) — credited via `intake_relpath` "
                    f"{len(a['credited_via_intake_relpath'])}, via the manifest's sha256 frame "
                    f"{len(a['credited_via_corpus_manifest_sha256'])}; misses {a['misses']}; "
                    f"candidate chunks whose sha256 is in NEITHER frame: "
                    f"{a['candidate_chunks_with_an_unmapped_sha256']}"
                )
            out.append(f"- {rb['arms_note']}")
        else:
            out.append(f"- retrieval-bound: {rb['status']} ({rb.get('why', '')})")
        out.append("- other bounds on the reachable ceiling, all of them below 1.0:")
        for b in rb.get("other_ceiling_bounds", []):
            out.append(f"    - {b}")
        for run, reading in sec["readings"].items():
            out.append(
                f"- `{run}` reading: provenance_score {_fmt(reading['provenance_score'])} "
                f"[{reading['scorer_generation']}, denominator {reading['denominator']}, "
                f"{reading['vacuous_rows']} vacuous] → recomputed on the scored denominator "
                f"{_fmt(reading['recomputed_on_scored_denominator'])} ({reading['label']})"
            )
        if sec.get("cross_generation_flag"):
            out.append(f"- {sec['cross_generation_flag']}")
    elif bar == "provenance_verified_fraction":
        for run, r in sec["readings"].items():
            out.append(
                f"- `{run}`: PVF {_fmt(r['provenance_verified_fraction'])} over "
                f"{_fmt(r['chunk_cites'], 0)} chunk citations "
                f"(`raw_span_ok` {_fmt(r['raw_span_ok'], 0)}, `raw_span_unverified` "
                f"{_fmt(r['raw_span_unverified'], 0)}, `raw_span_failed` "
                f"{_fmt(r['raw_span_failed'], 0)}) ({r['label']})"
            )
        if sec.get("g10_citation_kind_census"):
            out.append(
                f"- §G.10 citation kinds: {sec['g10_citation_kind_census']} — "
                f"{sec['g10_citation_note']}"
            )
        out.append(f"- {sec['c']}")
        for run, state in sec["not_available"].items():
            out.append(f"- `{run}`: {state}")
    elif bar == "answer_language_violations":
        if sec.get("not_available"):
            out.append(f"- {NOT_YET_AVAILABLE}: {sorted(sec['not_available'])}")
        else:
            g = sec["gate_raw_markdown"]
            out.append(
                f"- GATE (`{sec['gating_instrument']}`) over {g['answers']} frozen §G.10 answers "
                f"({sec['skipped_empty_answers']} empty-answer file(s) skipped): comparable "
                f"{g['comparable']}, non-comparable {g['not_comparable']}, violations reported "
                f"{g['mismatches']} → **false-positive rate {_fmt(sec['false_positive_rate'])}**"
            )
            for lang, m in sec["script_share_margin"].items():
                out.append(
                    f"- dominant-script share, `{lang}` answers: n = {m['n']}, min "
                    f"{_fmt(m['min'])} (`{m['min_item']}`), p10 {_fmt(m['p10'])}, p50 "
                    f"{_fmt(m['p50'])} — margin to the 0.5 majority boundary "
                    f"{_fmt(m['distance_to_majority_boundary'])}"
                )
            out.append(f"- {sec['script_share_note']}")
            gc = sec.get("gate_cleaned_prose", {})
            if gc.get("mismatches") is not None:
                out.append(
                    f"- GATE on the pre-cleaned prose: violations reported {gc['mismatches']} of "
                    f"{gc['comparable']} comparable"
                )
            w = sec["witness"]
            if w.get("readings") is not None:
                out.append(
                    f"- WITNESS ({w['instrument']}): {w['measurable']} measurable, "
                    f"{w['unmeasurable']} unmeasurable, {w['disagreements']} disagreeing with the "
                    "seed label — read from the session-81 artefact, not re-run"
                )
            else:
                out.append(f"- WITNESS: {NOT_YET_AVAILABLE}")
            out.append(f"- disagreements gate↔witness: {sec['disagreements'] or 'none'}")
            out.append(f"- {sec['false_positive_note']}")
    elif bar == "ttft_p90":
        for run, r in sec["readings"].items():
            if r.get("status") != "computed":
                out.append(f"- `{run}`: {r['status']}")
                continue
            ident = r.get("run_identity") or {}
            out.append(
                f"- `{run}`: n = {r['n']}, TTFT p50 {_fmt(r['ttft_p50_s'], 2)} s / p90 "
                f"{_fmt(r['ttft_p90_s'], 2)} s"
                + (
                    f", completion p50 {_fmt(r.get('completion_p50_s'), 2)} s / p90 "
                    f"{_fmt(r.get('completion_p90_s'), 2)} s"
                    if r.get("completion_p50_s") is not None
                    else ""
                )
            )
            if ident.get("run_id"):
                out.append(
                    f"    - identity: run_id `{ident['run_id']}`, code_sha "
                    f"`{str(ident.get('code_sha'))[:12]}…`, composer_reasoning "
                    f"{_fmt(ident.get('composer_reasoning'))}, width {ident.get('width')}, db "
                    f"`{ident.get('dsn_database')}`"
                )
            if r.get("items_without_ttft") is not None:
                out.append(
                    f"    - {r['items_without_ttft']} of {r['items']} items carry no `ttft_ms` "
                    f"({r['items_without_ttft_empty_selection']} of them with "
                    f"`post_check.empty_selection`): {r['items_without_ttft_cause']} "
                    f"Sensitivity: p90 with them imputed at their own completion time is "
                    f"{_fmt(r['ttft_p90_s_if_abstentions_imputed'], 2)} s."
                )
                out.append(
                    f"    - completion − TTFT: p50 {_fmt(r['completion_minus_ttft_p50_s'], 2)} s / "
                    f"p90 {_fmt(r['completion_minus_ttft_p90_s'], 2)} s — {r['gap_note']}"
                )
        sc = sec["self_check"]
        if sc.get("expected_p50_s") is not None:
            out.append(
                f"- self-check: the session-85 handoff cites run 3 TTFT p50 ≈ "
                f"{sc['expected_p50_s']} s; recomputed {_fmt(sc['computed_p50_s'], 2)} s — "
                f"reproduced: {_fmt(sc['reproduced'])}"
            )
        else:
            out.append(f"- self-check: {sc['status']}")
        out.append(
            "- percentile convention: nearest rank, index floor(q·(n−1) + 0.5) (round half up) on the ascending order"
        )
    elif bar == "answer_length":
        out.append(f"- {sec['sentence_count_note']}")
        for run, d in sec["distributions"].items():
            out.extend(
                [
                    f"- `{run}` ({d['label']}):",
                    f"    {_dist_line('chars', d['chars'])[2:]}",
                    f"    {_dist_line('sentences (approximate)', d['sentences'])[2:]}",
                    f"    {_dist_line('citation markers', d['citation_markers'])[2:]}",
                ]
            )
        for run, corr in sec["fact_score_vs_length_spearman"].items():
            out.append(
                f"- Spearman(fact_score, answer chars) on `{run}`: rho {_fmt(corr['rho'])} "
                f"(n = {corr['n']})"
            )
        for run, state in sec["not_available"].items():
            out.append(f"- `{run}`: {state}")
    elif bar == "recall_at_k":
        if sec.get("not_available"):
            out.append(f"- {NOT_YET_AVAILABLE}: {sorted(sec['not_available'])}")
        else:
            p = sec["pool_identity"]
            out.append(
                f"- POOL IDENTITY: {p.get('label') or p['status']}"
                + (f", `pool_sha256` `{p['pool_sha256']}`" if p.get("pool_sha256") else "")
                + (f", draw seed {p['seed']}" if p.get("seed") is not None else "")
            )
            if p.get("pooling_bias"):
                out.append(f"    - pooling bias / depth: {p['pooling_bias']}")
            out.append(f"- {sec['repooled_pack']}")
            cov = sec["coverage"]
            out.append(
                f"- coverage: {cov['queries']} queries, {cov['silver_qids']} silver qids; "
                f"{len(cov['silver_qids_not_in_queries'])} silver qid(s) outside the queries file, "
                f"{len(cov['queries_without_silver'])} query(ies) with no silver row. "
                f"{cov['flag']}"
            )
            sb = sec["seeds_graded_below_threshold"]
            out.append(f"- {sb['n']} quer(ies) whose own subject seed is graded < 2 — {sb['note']}")
            out.append(f"- {sec['c']}")
            out.append("")
            out.append("| pair | queries | with a relevant judgment | seed-only | share |")
            out.append("|---|---|---|---|---|")
            for pair, b in sec["per_pair"].items():
                out.append(
                    f"| {pair} | {b['queries']} | {b['queries_with_relevant']} | "
                    f"{b['seed_only']} | {_fmt(b['seed_only_share'])} |"
                )
            o = sec["overall"]
            out.append(
                f"| **all** | {o['queries']} | {o['queries_with_relevant']} | {o['seed_only']} | "
                f"{_fmt(o['seed_only_share'])} |"
            )
    return out


def _render_d(bar: str, sec: dict) -> list[str]:
    d = sec.get("d")
    if bar == "answer_language_violations":
        ctl = sec.get("control_label_swap")
        if not ctl:
            return [f"- {NOT_YET_AVAILABLE}"]
        lines = [
            f"- {ctl['note']}",
            f"- leg 1 (label swap): {ctl['caught']} of {ctl['comparable']} comparable swapped "
            f"answers caught → **catch rate {_fmt(sec['control_catch_rate'])}**"
            + (f"; missed: {ctl['missed']}" if ctl["missed"] else ""),
        ]
        mixed = sec.get("mixed_script_control") or {}
        if mixed.get("status") == "computed":
            lines.append(f"- leg 2 ({mixed['label']}): {mixed['note']}")
            for key, title in (
                (
                    "known_worse_missed",
                    "EN answer to a RU query with RU quoted spans (a real violation)",
                ),
                ("false_positive", "correct RU answer carrying Latin technical text"),
            ):
                legd = mixed[key]
                lines.append(
                    f"    - {title}: base `{legd['base']}` + donor `{legd['donor']}`, claimed "
                    f"`{legd['claimed_query_language']}` — the gate's verdict flips at a donor "
                    f"letter share of {legd['flip_at_donor_share']}"
                )
                lines.append(
                    "        "
                    + "; ".join(
                        f"{pt['donor_letter_share_target']:.1f}→"
                        f"{pt['answer_script']} {pt['answer_script_share']:.3f} "
                        f"(flagged {str(pt['flagged']).lower()})"
                        for pt in legd["points"]
                    )
                )
        else:
            lines.append(
                f"- leg 2 (mixed-script control): {mixed.get('status', NOT_YET_AVAILABLE)}"
            )
        lines.append(
            f"- **blind spot carried into the recommendation:** {sec['majority_rule_blind_spot']}"
        )
        return lines
    if bar == "recall_at_k":
        return [
            "- **unavailable**, and recorded as such: there is no known-better/known-worse "
            "retrieval pair on this corpus, and a generation swap cannot move retrieval recall "
            "(PREREG-e6-w2 §4.7). This reading is a TRIPWIRE, never a bar."
        ]
    if isinstance(d, str):
        return [f"- {d}"]
    if isinstance(d, dict):
        if bar in ("ttft_p90",):
            return [f"- available: {_fmt(d['available'])}", f"- {d['why']}"]
        if bar == "provenance_verified_fraction":
            return [f"- available: {_fmt(d['available'])}", f"- {d['construction']}"]
        pair = d.get("pair")
        lines = [f"- {d.get('question', '')}"]
        if d.get("rule"):
            lines.append(f"- {d['rule']}")
        if pair:
            lines.append(
                f"- pair `{pair['a']}` ({pair['a_label']}) → `{pair['b']}` ({pair['b_label']}): "
                f"n = {pair['n']}, mean delta {_fmt(pair['mean_delta'])}, se {_fmt(pair['se_delta'])}"
            )
        return lines
    return [f"- {NOT_YET_AVAILABLE}"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="w2_bars_evidence",
        description=(
            "W8-2 step 5b — construct-validity evidence (a)-(d) per candidate window-2 bar, "
            "computed from FROZEN files. Report-only: a recommendation, never a verdict."
        ),
    )
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="a registered input (see --list-inputs); an unregistered name is refused",
    )
    ap.add_argument(
        "--expect-sha",
        action="append",
        default=[],
        metavar="NAME=SHA256",
        help="pin an input's CONTENT; a mismatch refuses (exit 2)",
    )
    ap.add_argument("--list-inputs", action="store_true", help="print the input registry and exit")
    ap.add_argument(
        "--dsn",
        default=None,
        help="clone DSN for the retrieval-bound ceiling only; a `km` DSN is refused",
    )
    ap.add_argument(
        "--report-run-id",
        default=None,
        help="which km-eval report to read when a report directory holds more than one",
    )
    ap.add_argument(
        "--ledger-bracket",
        default=None,
        metavar="PID,START_ISO,END_ISO",
        help="bracket for task_postfix_gateway_ledger rows (per-process JSONL, streaming ttft_ms)",
    )
    ap.add_argument(
        "--ttft-p50-self-check",
        type=float,
        default=None,
        dest="ttft_p50_self_check_s",
        help=(
            "the handoff's cited run-3 TTFT p50 in seconds, reproduced as a self-check. No "
            "default: a hand-cited number must be passed deliberately, never applied silently to "
            "a future input whose p50 is legitimately different."
        ),
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list_inputs:
        for name, spec in sorted(INPUT_SPECS.items()):
            print(f"{name}\t{spec.kind}\t{spec.what}")
        return 0
    try:
        inputs = parse_inputs(args.input)
        expect = parse_expect_shas(args.expect_sha)
        evidence = build_evidence(
            inputs,
            out_dir=args.out_dir,
            dsn=args.dsn,
            ledger_bracket=args.ledger_bracket,
            ttft_p50_self_check_s=args.ttft_p50_self_check_s,
            expect_sha=expect,
            report_run_id=args.report_run_id,
        )
    except InputError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "bars-evidence.json", evidence)
    (out_dir / "bars-evidence.md").write_text(render_md(evidence), encoding="utf-8")
    for bar in BAR_ORDER:
        rec = evidence["recommendations"][bar]
        print(f"{bar}\tgateable_candidate={str(rec['gateable_candidate']).lower()}")
    print(f"wrote {out_dir / 'bars-evidence.json'} and {out_dir / 'bars-evidence.md'}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
