"""E8/A3 (spec §A3 accepted drift) — ``answers-replay``: OLD vs NEW ``post_checks._exempt``,
and (``--compare-openers``, E8 Task 2 step 11b) OLD vs NEW sentence SPLITTING.

``_exempt``'s letter test moved from ``[A-Za-zА-Яа-яЁё]`` to ``str.isalpha()``. On RU/EN
sentences with ordinary letters the verdict is identical; on a sentence whose only letters are
Latin-1/Greek/extended-Cyrillic (Ø, Σ, ª, ѝ) it flips exempt -> checkable, in the fail-safe
direction. This leg exists so a future change is SEEN rather than assumed: it is a
MEASUREMENT, not a gate that must read zero. What must hold — and what the exit code
enforces — is that every change it finds is a sentence with no legacy-class letter moving
exempt -> checkable.

``--compare-openers`` measures the SECOND accepted drift on the same bodies: step 11b replaced
the hard-coded opener class ``[A-ZА-ЯЁ«"\\d]`` with ``lang.sentence_opener_class()``, so a
sentence opening ``Ørsted``/``Émile``/``Łódź``/``Єдиний`` now opens a split instead of being
swallowed into its predecessor and inheriting that sentence's citation. Same shape of
measurement, same admissibility rule: every changed paragraph must be one where the NEW split
is a refinement of the OLD (sentences only ever split further, never merge) and every
newly-visible sentence opens with a character OUTSIDE the legacy class.

Read-only. OI-201 discipline: LIMIT-bounded, ``SET LOCAL statement_timeout``/``work_mem``.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from km.common.db import make_engine
from km.retrieval import post_checks

_LEGACY_LETTER_RE = re.compile(r"[A-Za-zА-Яа-яЁё]")
#: The pre-step-11b opener class, as a matcher for the admissibility rule below.
_LEGACY_OPENER_RE = re.compile(r'[A-ZА-ЯЁ«"\d]')


def _legacy_exempt(sentence: str) -> bool:
    """``post_checks._exempt`` as it stood at ``post_checks.py:748-765`` before E8."""
    if sentence.rstrip("»”\"')").endswith("?"):
        return True
    if not _LEGACY_LETTER_RE.search(sentence):
        return True
    if len(post_checks._CITE_RE.sub(" ", sentence).split()) < 4:
        return True
    if post_checks._is_bold_label(sentence):
        return True
    if post_checks._is_framing(sentence):
        return True
    clause = post_checks._strip_bold_label_prefix(sentence)
    return clause is not None and post_checks._is_framing(clause)


def replay_answer_exempt(bodies: list[tuple[str, str]]) -> tuple[list[dict], dict[str, int]]:
    """OLD vs NEW ``_exempt``, sentence by sentence. Pure — no DB. ``split_sentences`` is the
    SHIPPED splitter for both sides, so the only variable left in this comparison is the letter
    test itself. (Since step 11b the shipped splitter is no longer byte-identical to the pre-E8
    one — that drift is measured separately by ``--compare-openers``, not folded in here.)"""
    changes: list[dict] = []
    totals = {
        "answers": 0,
        "sentences": 0,
        "checkable_new": 0,
        "checkable_old": 0,
        "changed": 0,
    }
    for key, markdown in bodies:
        totals["answers"] += 1
        for paragraph in markdown.split("\n\n"):
            for sentence in post_checks.split_sentences(paragraph):
                totals["sentences"] += 1
                old = _legacy_exempt(sentence)
                new = post_checks._exempt(sentence)
                totals["checkable_old"] += not old
                totals["checkable_new"] += not new
                if old != new:
                    totals["changed"] += 1
                    changes.append(
                        {
                            "key": key,
                            "old_exempt": old,
                            "new_exempt": new,
                            "has_legacy_letter": bool(_LEGACY_LETTER_RE.search(sentence)),
                            "sentence": sentence[:200],
                        }
                    )
    return changes, totals


def _legacy_opener_split(paragraph: str) -> list[str]:
    """``post_checks.split_sentences`` with the PRE-step-11b opener class, everything else
    (terminators, closing quotes, the abbreviation guard) taken from the shipped code."""
    rx = re.compile(
        post_checks._build_split_pattern(
            post_checks._active_codes(), post_checks._LEGACY_SPLIT_OPENER
        )
    )
    spans: list[tuple[int, int]] = []
    prev = 0
    for m in rx.finditer(paragraph):
        if post_checks._no_split_after(paragraph[: m.start()], paragraph[m.end() :]):
            continue
        spans.append((prev, m.start()))
        prev = m.end()
    spans.append((prev, len(paragraph)))
    return [p for p in (paragraph[a:b].strip() for a, b in spans) if p]


def replay_answer_openers(bodies: list[tuple[str, str]]) -> tuple[list[dict], dict[str, int]]:
    """OLD vs NEW sentence SPLIT, paragraph by paragraph (E8 Task 2 step 11b). Pure — no DB."""
    changes: list[dict] = []
    totals = {
        "answers": 0,
        "paragraphs": 0,
        "sentences_old": 0,
        "sentences_new": 0,
        "changed_paragraphs": 0,
        "new_sentences": 0,
        "inadmissible": 0,
    }
    for key, markdown in bodies:
        totals["answers"] += 1
        for paragraph in markdown.split("\n\n"):
            totals["paragraphs"] += 1
            old = _legacy_opener_split(paragraph)
            new = post_checks.split_sentences(paragraph)
            totals["sentences_old"] += len(old)
            totals["sentences_new"] += len(new)
            if old == new:
                continue
            totals["changed_paragraphs"] += 1
            appeared = [s for s in new if s not in old]
            disappeared = [s for s in old if s not in new]
            totals["new_sentences"] += len(appeared)
            # Admissible ONLY as a refinement: the new sentences must reassemble the old ones
            # (nothing merged, no text lost), and every sentence that is newly VISIBLE must
            # either open OUTSIDE the legacy class (it is the second half of a formerly-merged
            # pair — the drift) or be the leading fragment of an old sentence that got split
            # (its opener is unchanged; only its tail moved away).
            refinement = len(new) > len(old) and "".join("".join(new).split()) == "".join(
                "".join(old).split()
            )
            bad_openers = [
                s
                for s in appeared
                if _LEGACY_OPENER_RE.match(s) and not any(o.startswith(s) for o in disappeared)
            ]
            admissible = refinement and not bad_openers
            totals["inadmissible"] += 0 if admissible else 1
            changes.append(
                {
                    "key": key,
                    "admissible": admissible,
                    "refinement": refinement,
                    "old_n": len(old),
                    "new_n": len(new),
                    "appeared": [s[:200] for s in appeared],
                    "disappeared": [s[:200] for s in disappeared],
                    "bad_openers": [s[:200] for s in bad_openers],
                }
            )
    return changes, totals


#: Newest N answers. Bounded sort over a small table; `markdown` is carried because the
#: bodies ARE the measurement (OI-201: LIMIT-bounded + SET LOCAL statement_timeout/work_mem).
_ANSWERS_SQL = sa.text(
    "SELECT answer_id, markdown FROM km.answers ORDER BY created_at DESC LIMIT :n"
)


def cmd_answers_replay(args: argparse.Namespace) -> int:
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = make_engine()
    with engine.connect() as conn, conn.begin():
        conn.execute(sa.text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(sa.text("SET LOCAL work_mem = '32MB'"))
        rows = conn.execute(_ANSWERS_SQL, {"n": args.limit}).all()
    bodies = [(str(answer_id), str(markdown or "")) for answer_id, markdown in rows]

    if args.compare_openers:
        return _report_openers(bodies, args)

    changes, totals = replay_answer_exempt(bodies)
    print(
        f"answers-replay · answers {totals['answers']} · sentences {totals['sentences']} · "
        f"checkable OLD {totals['checkable_old']} NEW {totals['checkable_new']} · "
        f"CHANGED {totals['changed']}"
    )
    for c in changes[:40]:
        print(f"  {c['key'][:8]} exempt {c['old_exempt']} -> {c['new_exempt']}: {c['sentence']!r}")
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"totals": totals, "changes": changes}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    # Every change MUST be the accepted §A3 drift: a sentence with no legacy-class letter,
    # moving exempt -> checkable. Anything else is a regression.
    unexpected = [c for c in changes if c["has_legacy_letter"] or not c["old_exempt"]]
    if unexpected:
        print(f"FAIL: {len(unexpected)} change(s) outside the accepted §A3 drift")
        return 1
    return 0


def _report_openers(bodies: list[tuple[str, str]], args: argparse.Namespace) -> int:
    changes, totals = replay_answer_openers(bodies)
    print(
        f"answers-replay --compare-openers · answers {totals['answers']} · "
        f"paragraphs {totals['paragraphs']} · sentences OLD {totals['sentences_old']} "
        f"NEW {totals['sentences_new']} · CHANGED paragraphs {totals['changed_paragraphs']} "
        f"· newly-visible sentences {totals['new_sentences']}"
    )
    for c in changes[:40]:
        print(f"  {c['key'][:8]} {c['old_n']} -> {c['new_n']} admissible={c['admissible']}")
        for s in c["appeared"]:
            print(f"    + {s!r}")
        for s in c["disappeared"]:
            print(f"    - {s!r}")
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"totals": totals, "changes": changes}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    if totals["inadmissible"]:
        print(f"FAIL: {totals['inadmissible']} paragraph(s) changed outside the step-11b drift")
        return 1
    return 0


def register(sub: argparse._SubParsersAction[Any]) -> None:
    p = sub.add_parser(
        "answers-replay",
        help="OLD vs NEW post_checks._exempt over the newest N persisted answers (E8/A3)",
    )
    p.add_argument("--limit", type=int, default=200, help="newest N km.answers rows")
    p.add_argument("--json-out", default=None, help="write the full report as JSON")
    p.add_argument(
        "--compare-openers",
        action="store_true",
        help="measure the E8 Task 2 step 11b sentence-opener drift instead of the _exempt drift",
    )
    p.set_defaults(func=cmd_answers_replay)
