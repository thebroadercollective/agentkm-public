"""OI-341 §4 (R-21) — the EMITTED-ANSWER-language check, plus the OI-369/OI-370 post-check read.

**The defect being closed.** E-final §G.10's "29/31 answers in the query language" measured the
ROUTER's ``query_language`` against the seed label, and ``km.answers.answer_language`` was then
*copied from the router* — so nothing in the system had ever measured the language of the text that
shipped. This tool measures the ANSWER TEXT and reports the three language columns side by side,
never collapsed: the seed's ``query_language``, the router's ``retrieval_traces.query_language``,
and the stored ``answers.answer_language``.

⚠ **Since session 116 (OI-545) the stored column is no longer the router's copy for a composed
answer:** P14 (lane SW3, merge ``78d809692``, deployed deploy-80) stores the language
``km.retrieval.ask.delivered_answer_language`` reads off the DELIVERED text (lid.176's top label at
>= ``ANSWER_LANG_MIN_CHARS`` characters and qlang's confidence floor, boilerplate notes stripped;
otherwise the query language, marked ``assumed`` in ``post_check.answer_language``); empty-selection
answers store their template's language (as they did before P14). COMPOSED rows written before
deploy-80 — the §G.10 frozen answers included — still carry the router's copy, which is why
``--ceiling`` fills the column from each frozen file's ``query_language`` (the router's reading).

**Instrument, stated out loud.** :func:`km.ingest.langdetect.predict_top_label` — fastText
``lid.176``'s raw top-1 label + confidence over a whole text, no ``{en, ru}`` mapping. It is a
MODEL, and it is the WITNESS here, not a deterministic verifier: the same detector the corpus is
labelled with, so the check compares like with like. There is no non-model instrument for "what
language is this prose" (``tier2.language_policy_count`` counts policy *violations* found by the
composer's own post-check, not the language of the emitted text), so every reading this tool
produces is REPORT-ONLY on run 1 — plan §4 pins that, pending (c) the offline ceiling over the 31
frozen §G.10 answers (``--ceiling``) and (d) a mis-languaged control.

**Pre-clean (plan §4, with ONE stated deviation).** Plan §4 pre-registers the order *fenced blocks →
inline ``[N]`` → link targets → the pinned note → numeral/unit lines*. :func:`clean_answer` runs the
NOTE removal BEFORE the ``[N]`` and link passes — *fenced blocks → the pinned notes → link targets →
inline ``[N]`` → numeral/unit lines* — so that a future note carrying a citation marker or a link
still matches the constant it is removed by. The two orders are result-identical on this run's
substrate (neither :data:`km.retrieval.post_checks.FLAG_NOTE` nor ``EMPTY_ANSWER_NOTE`` contains a
``[N]`` marker or link syntax, ``post_checks.py:45,51``); the deviation is recorded in the readings
rather than left silent. The notes are removed **by importing the constants**, never by a typed
string, and there is NO RU twin — both are EN-only. Plan §4 also names ``km.common.lang``
(``script_shares`` / ``dominant_script``) as pre-clean vocabulary; this tool does not use it, and the
readings say so. If fewer than :data:`MIN_CHARS` characters remain the answer is **unmeasurable**
and lands in its own bucket — never silently scored.

**The two DERIVED readings are emitted here too** (review r1 F1), so run 2 over the same frozen pack
can re-take them by the same rule: :func:`terminal_status` (the OI-369/OI-370 post-check split,
``ask.py``'s own precedence including the synthesis ``zero_assertion`` arm) and :func:`fact_scores`
(the per-question fact score, **importing** ``km.evalx.scoring.task._fact_score`` — the regex rule is
never re-typed).

Reads only; never writes. The DSN it is pointed at is the CLONE (``km_task_demo``) for the task
leg — the live task adapter persists answers, so a clone is the only legal target (D-IMPL-180); the
tool REFUSES a DSN whose database is ``km``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from km.evalx.scoring.task import _fact_score
from km.ingest.langdetect import predict_top_label
from km.retrieval.coverage import answer_body
from km.retrieval.post_checks import EMPTY_ANSWER_NOTE, FLAG_NOTE

#: Minimum cleaned prose length for a measurable reading (plan §4).
MIN_CHARS = 200

_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_CITE_RE = re.compile(r"\[\d{1,3}\]")
_LINK_RE = re.compile(r"\[([^\]]*)\]\((?:[^)\s]+)(?:\s+\"[^\"]*\")?\)")
#: Alphabetic runs of a line (Unicode letters only — no digits, no underscore).
_ALPHA_RUN_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def _is_numeral_or_units_line(line: str) -> bool:
    """Pre-registered "bare numerals/units-only line" rule (plan §4).

    A line is dropped when it carries fewer than three letters in total (``2026-01-01``, ``40 %``,
    a table rule, a bullet) **or** when it carries a digit and every alphabetic run in it is at
    most three characters long (``12.5 mm``, ``5 мм/с``, ``1.2 kg``). Prose keeps at least one
    word longer than three letters, so no sentence is reachable by this rule; the point is that a
    units ladder is not evidence about the language the answer was written in.
    """
    runs = _ALPHA_RUN_RE.findall(line)
    if sum(len(r) for r in runs) < 3:
        return True
    return any(ch.isdigit() for ch in line) and max(len(r) for r in runs) <= 3


def clean_answer(markdown: str) -> str:
    """The pre-clean. Order matters; see the module docstring for the ONE stated deviation from
    plan §4's order (the pinned notes are removed BEFORE the marker and link passes)."""
    out = _FENCE_RE.sub(" ", markdown)
    out = out.replace(FLAG_NOTE, " ").replace(EMPTY_ANSWER_NOTE, " ")
    out = _LINK_RE.sub(r"\1", out)
    out = _CITE_RE.sub(" ", out)
    kept: list[str] = []
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("> ⚠") or stripped.startswith("> ⚖"):
            continue  # any other pinned callout shape: markup, not prose
        if _is_numeral_or_units_line(stripped):
            continue  # bare numerals / units / rules
        kept.append(stripped)
    return "\n".join(kept).strip()


def measure(
    markdown: str,
    *,
    seed_language: str | None = None,
    router_query_language: str | None = None,
    answer_language: str | None = None,
    qid: str | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    """One answer's reading. The three language columns stay separate — that IS the fix."""
    cleaned = clean_answer(markdown)
    measurable = len(cleaned) >= MIN_CHARS
    label: str | None = None
    conf: float | None = None
    if measurable:
        label, conf = predict_top_label(cleaned)
    return {
        "qid": qid,
        "kind": kind,
        "query_language": seed_language,
        "router_query_language": router_query_language,
        "answer_language": answer_language,
        "detected_label": label,
        "detected_confidence": conf,
        "measurable": measurable,
        "cleaned_chars": len(cleaned),
        "raw_chars": len(markdown),
        "agrees": (None if not measurable or seed_language is None else label == seed_language),
    }


# ---------------------------------------------------------------------------
# readers
# ---------------------------------------------------------------------------

_SELECT = """
    SELECT a.answer_id::text AS answer_id,
           a.markdown        AS markdown,
           a.answer_language AS answer_language,
           a.post_check      AS post_check,
           a.created_at      AS created_at,
           t.query           AS query,
           t.query_language  AS router_query_language,
           t.selected        AS selected
      FROM km.answers a
      JOIN km.retrieval_traces t ON t.trace_id = a.trace_id
     WHERE a.created_at > :since
     ORDER BY a.created_at
     LIMIT :limit
"""


def database_of(dsn: str) -> str:
    """The database name a DSN names — used to REFUSE `km` (the task leg's PREREG refusal 4)."""
    return dsn.rsplit("/", 1)[-1].split("?", 1)[0]


def load_answers(dsn: str, since: str, limit: int = 500) -> list[dict[str, Any]]:
    if database_of(dsn) == "km":
        raise SystemExit(
            "refusing the live `km` DSN: this reading belongs to the CLONE (D-IMPL-180) — "
            "the live task adapter PERSISTS answers"
        )
    engine = create_engine(dsn)
    try:
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '30s'"))
            conn.execute(text("SET LOCAL work_mem = '16MB'"))
            rows = conn.execute(text(_SELECT), {"since": since, "limit": limit}).mappings().all()
    finally:
        engine.dispose()
    # Session 112 lane L-COV: every reading here is of the COMPOSER's answer — strip the code-appended coverage line
    # at load (present iff post_check carries "coverage"; a pre-flip row is returned byte-identical).
    return [{**dict(r), "markdown": answer_body(r["markdown"], r["post_check"])} for r in rows]


def load_gold(gold_root: Path) -> dict[str, dict[str, Any]]:
    """Task gold keyed by the QUESTION TEXT (the only join key the trace carries)."""
    path = gold_root / "task" / "questions.jsonl"
    out: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.strip():
            item = json.loads(line)
            out[item["question"].strip()] = item
    return out


def is_synthesis(post_check: Any) -> bool:
    """The synthesis path writes ``citation_ok``; the point path writes ``ok``
    (``ask.py`` ``_compose_synthesis`` vs ``_compose_point``:657-668). There is no path column."""
    return isinstance(post_check, dict) and "citation_ok" in post_check


def terminal_status(post_check: Any) -> str:
    """``ask.py``'s terminal status, re-derived from the durable ``km.answers.post_check``.

    ``km.answers`` carries NO status column (migration 0001), so the status of a persisted answer is
    necessarily re-derived. The rule is ``ask.py``'s own, precedence
    **flagged > appended > replaced > confirmed** (``:889-899`` synthesis, ``:642-656`` point):

    * ``flagged``   — the citation verdict is False **or** ``zero_assertion`` is True. ⚠ The
      ``zero_assertion`` arm is part of the rule on BOTH paths (``ask.py:891``); it is vacuous on the
      OI-341 task run (0 of 44) and is implemented anyway, because a rule stated only where it fires
      is not a rule.
    * ``appended``  — a user-visible tension callout was mechanically appended. Synthesis records it
      as ``missing_tension_ids``; the point path records the same act as ``tension_ok = False``.
    * ``replaced``  — the answer is the regeneration (``attempts == 2``) and it passed.
    * ``confirmed`` — first draft, clean.

    An ``empty_selection`` answer is the M29 template: ``confirmed`` by construction, reported under
    its own name so it is never read as a composed answer.
    """
    if not isinstance(post_check, dict):
        return "unknown"
    if post_check.get("empty_selection"):
        return "confirmed(empty_selection)"
    citation_ok = (
        post_check.get("citation_ok") if is_synthesis(post_check) else post_check.get("ok")
    )
    if citation_ok is False or bool(post_check.get("zero_assertion")):
        return "flagged"
    if post_check.get("missing_tension_ids") or post_check.get("tension_ok") is False:
        return "appended"
    try:
        attempts = int(post_check.get("attempts") or 1)
    except (TypeError, ValueError):
        attempts = 1
    return "replaced" if attempts == 2 else "confirmed"


def postcheck_rows(
    rows: list[dict[str, Any]], gold: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """OI-369/OI-370: the per-answer terminal status + class detail, from ``post_check`` DIRECTLY.

    ``km status``'s "flagged answers" line is never the reader (it was blind to the uncited-sentence
    strip class until session 81, OI-369). ``trace_citations`` is the number of selected cite blocks
    on the answer's trace — the cap OI-370 names (22 = 12 pages + 10 chunks) shows up as its maximum.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        pc = row["post_check"] if isinstance(row["post_check"], dict) else {}
        item = gold.get((row["query"] or "").strip(), {})
        selected = row.get("selected")
        out.append(
            {
                "answer_id": row["answer_id"],
                "qid": item.get("id"),
                "kind": item.get("kind"),
                "language": item.get("language"),
                "status": terminal_status(row["post_check"]),
                "path": "synthesis" if is_synthesis(row["post_check"]) else "point",
                "attempts": pc.get("attempts"),
                "uncited_sentences": len(pc.get("uncited_sentences") or []),
                "unresolved_refs": len(pc.get("unresolved_refs") or []),
                "zero_assertion": bool(pc.get("zero_assertion")),
                "dialect_markers": len(pc.get("dialect_markers") or []),
                "trace_citations": len(selected) if isinstance(selected, list) else 0,
            }
        )
    return out


def fact_scores(
    rows: list[dict[str, Any]], gold: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Per-question ``fact_score``, re-derived offline from the PERSISTED answer text.

    The scoring rule is **imported** (``km.evalx.scoring.task._fact_score``), never re-typed, so this
    cannot drift from the harness: its macro average must reproduce the suite's ``fact_score``, which
    is also a check that the text scored is the text persisted. ``flagged`` rides along so the
    strip-class split (readings §4.4) is emitted by code rather than asserted in prose.
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        item = gold.get((row["query"] or "").strip())
        if not item:
            continue
        facts = list(item["expected_facts"])
        markdown = row["markdown"]
        matched = [p for p in facts if _fact_score([p], markdown) == 1.0]
        out.append(
            {
                "qid": item["id"],
                "kind": item["kind"],
                "language": item["language"],
                "fact_score": _fact_score(facts, markdown),
                "n_facts": len(facts),
                "missed": [p for p in facts if p not in matched],
                "flagged": terminal_status(row["post_check"]) == "flagged",
                "answer_chars": len(markdown),
            }
        )
    return out


def ceiling(frozen_dir: Path) -> list[dict[str, Any]]:
    """Plan §4(c) — the OFFLINE ceiling over the 31 frozen §G.10 answers.

    Those files are an already-accepted substrate (``eval/reports/session-78/e-final/g10/ask/``),
    so the distribution of ``detected_confidence`` and the real disagreement rate on them is what
    a floor would have to clear. Nothing here touches a database or a model endpoint beyond
    lid.176 itself.
    """
    readings: list[dict[str, Any]] = []
    for path in sorted(frozen_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        markdown = answer_body(data.get("answer_markdown") or "", data.get("post_check"))
        if not markdown:
            continue
        readings.append(
            measure(
                markdown,
                seed_language=data.get("language"),
                router_query_language=data.get("query_language"),
                answer_language=data.get("query_language"),  # §G.10 stored the router's copy
                qid=data.get("qid"),
                kind=data.get("intent"),
            )
        )
    return readings


def control(frozen_dir: Path) -> list[dict[str, Any]]:
    """Plan §4(d), in its DETERMINISTIC form — a LABEL-SWAP control, not a translation control.

    The plan proposes machine-translating three RU answers to EN and confirming the check fires.
    There is no local translation instrument that is not itself a model call, so the control here
    swaps the CLAIMED language of each frozen answer to the other member of ``{en, ru}`` and
    asserts ``agrees`` flips to False. It demonstrates the same property the plan asks about — the
    check separates "the text is in the claimed language" from "it is not" — on real emitted text,
    and it is reported as the weaker control that it is.
    """
    out: list[dict[str, Any]] = []
    for reading in ceiling(frozen_dir):
        if not reading["measurable"] or reading["query_language"] not in ("en", "ru"):
            continue
        swapped = "ru" if reading["query_language"] == "en" else "en"
        out.append(
            {
                **reading,
                "control_claimed_language": swapped,
                "control_fires": reading["detected_label"] != swapped,
            }
        )
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dsn", help="the CLONE's DSN — never `km`")
    ap.add_argument("--since", help="ISO timestamp: answers created after this")
    ap.add_argument("--gold", default=Path("eval/real/gold"), type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument(
        "--ceiling",
        type=Path,
        help="plan §4(c)/(d): read the frozen §G.10 answers in this directory instead of a DB",
    )
    ap.add_argument(
        "--postcheck-out",
        type=Path,
        help="OI-369/OI-370: write the per-answer terminal status + class detail here",
    )
    ap.add_argument(
        "--fact-scores-out",
        type=Path,
        help="write the per-question fact scores (km.evalx.scoring.task._fact_score) here",
    )
    ap.add_argument(
        "--allow-duplicate-qids",
        action="store_true",
        help="proceed even when the --since window catches one question twice (exit 4 otherwise)",
    )
    args = ap.parse_args(argv)

    if args.ceiling is not None:
        readings = ceiling(args.ceiling)
        controls = control(args.ceiling)
        payload = {
            "instrument": "km.ingest.langdetect.predict_top_label (fastText lid.176) — a MODEL",
            "frozen_dir": str(args.ceiling),
            "readings": readings,
            "control_label_swap": controls,
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        measurable = [r for r in readings if r["measurable"]]
        agree = [r for r in measurable if r["agrees"]]
        fired = [c for c in controls if c["control_fires"]]
        print(
            f"ceiling: {len(readings)} frozen answers; measurable {len(measurable)}; "
            f"detected==seed {len(agree)}; control fired {len(fired)}/{len(controls)}"
        )
        return 0

    if not args.dsn or not args.since:
        ap.error("--dsn and --since are required unless --ceiling is given")

    gold = load_gold(args.gold)
    rows = load_answers(args.dsn, args.since)
    readings: list[dict[str, Any]] = []
    for row in rows:
        item = gold.get((row["query"] or "").strip())
        reading = measure(
            row["markdown"],
            seed_language=(item or {}).get("language"),
            router_query_language=row["router_query_language"],
            answer_language=row["answer_language"],
            qid=(item or {}).get("id"),
            kind=(item or {}).get("kind"),
        )
        reading["answer_id"] = row["answer_id"]
        reading["created_at"] = str(row["created_at"])
        reading["post_check"] = row["post_check"]
        readings.append(reading)

    # A WIDER --since silently double-counts: the E-final task leg's aborted first attempt left two
    # orphan answers in the clone, and the gold join is by question TEXT. Mark and refuse (review r1
    # F2) rather than emit a headline nobody can distinguish from the clean one.
    seen: dict[str, int] = {}
    for reading in readings:
        qid = reading.get("qid")
        if qid is not None:
            seen[qid] = seen.get(qid, 0) + 1
    duplicates = sorted(q for q, n in seen.items() if n > 1)
    for reading in readings:
        reading["duplicate_qid"] = reading.get("qid") in duplicates

    envelope = {
        "instrument": "km.ingest.langdetect.predict_top_label (fastText lid.176) — a MODEL",
        "database": database_of(args.dsn),
        "since": args.since,
        "rows": len(readings),
        "duplicate_qids": duplicates,
        "readings": readings,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(envelope, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.postcheck_out is not None:
        args.postcheck_out.parent.mkdir(parents=True, exist_ok=True)
        args.postcheck_out.write_text(
            json.dumps(postcheck_rows(rows, gold), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    if args.fact_scores_out is not None:
        args.fact_scores_out.parent.mkdir(parents=True, exist_ok=True)
        args.fact_scores_out.write_text(
            json.dumps(fact_scores(rows, gold), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    measurable = [r for r in readings if r["measurable"]]
    agree = [r for r in measurable if r["agrees"]]
    print(f"answers {len(readings)}; measurable {len(measurable)}; detected==seed {len(agree)}")
    if duplicates:
        print(f"WARN duplicate qids in the window: {', '.join(duplicates)}")
        if not args.allow_duplicate_qids:
            print("refusing: widen/narrow --since, or pass --allow-duplicate-qids deliberately")
            return 4
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
