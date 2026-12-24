"""E8/A3 (OI-260) — ``lint-replay``: OLD vs NEW page lint over live page bodies.

Replays the PAGE LINT over the newest N published page bodies twice — with the pre-E8
rules and with the shipped ones — and requires the two LintResults to be equal. This is
the D-IMPL-191 demonstrated-effect leg for A3 on REAL data: the unit pins prove identity
on 22 curated sentences, this proves it on every sentence the corpus actually contains.

Since **E8 Task 2 step 11b** this leg carries a SECOND accepted drift: ``_LEGACY_SPLIT_RE``
below is the pre-E8 opener class ``[A-ZА-ЯЁ«"\\d]``, while the shipped splitter derives its
opener from the registry — so a page sentence opening ``Ørsted``/``Émile``/``Єдиний`` splits
now and did not before. The leg therefore reads 0 differing pages only while no live page
body contains such a sentence; a difference it does report must be inspected (fail-safe:
silently-inherited citation -> visible uncited sentence), not tuned away.

Only the sentence-COVERAGE rule moved, so the replay pins the pool: markers are resolved
against a permissive pool built from the body itself, making ``unresolved_markers`` and
``unknown_kind_markers`` equal in both runs by construction. Rebuilding each page's real
resolvable pool would re-project 2,000 pages against the live DB for no added signal.

Read-only. OI-201 discipline: every read is LIMIT-bounded and wrapped in
``SET LOCAL statement_timeout``/``work_mem``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from km.common.db import make_engine
from km.common.lang import script_shares
from km.retrieval import post_checks
from km.synth import lint
from km.synth.lint import citation_lint
from km.synth.types import CITE_MARKER_RE, ResolvableIds

_LEGACY_SPLIT_RE = re.compile(
    r'(?<=[.!?…])\s+(?=[A-ZА-ЯЁ«"\d])' r'|(?<=[.!?…][»”"\'])\s+(?=[A-ZА-ЯЁ«"\d])'
)


def _legacy_split_sentences(paragraph: str) -> list[str]:
    """``post_checks.split_sentences`` as it stood before E8 (pre-registry regex, same
    abbreviation guard — ``_no_split_after`` is untouched by A3)."""
    spans: list[tuple[int, int]] = []
    prev = 0
    for m in _LEGACY_SPLIT_RE.finditer(paragraph):
        if post_checks._no_split_after(paragraph[: m.start()], paragraph[m.end() :]):
            continue
        spans.append((prev, m.start()))
        prev = m.end()
    spans.append((prev, len(paragraph)))
    parts = [paragraph[a:b].strip() for a, b in spans]
    return [p for p in parts if p]


def _legacy_is_assertive(sentence: str) -> bool:
    """``lint._is_assertive`` as it stood before E8."""
    if sentence.rstrip("»”\"')").endswith("?"):
        return False
    stripped = CITE_MARKER_RE.sub(" ", sentence)
    return len([t for t in stripped.split() if any(ch.isalnum() for ch in t)]) >= 3


@contextlib.contextmanager
def legacy_lint() -> Iterator[None]:
    """Swap the two A3-changed rules in ``km.synth.lint`` for their pre-E8 copies.

    ``lint`` imports ``split_sentences`` INTO its own namespace and calls ``_is_assertive``
    as a module global, so rebinding both module attributes is sufficient and exact.
    """
    saved_split = lint.split_sentences
    saved_assertive = lint._is_assertive
    lint.split_sentences = _legacy_split_sentences
    lint._is_assertive = _legacy_is_assertive
    try:
        yield
    finally:
        lint.split_sentences = saved_split
        lint._is_assertive = saved_assertive


def permissive_pool(markdown: str) -> ResolvableIds:
    """Every WELL-FORMED marker present in the body resolves — see the note above."""
    pools: dict[str, set[str]] = {"c": set(), "claim": set(), "rel": set()}
    for m in CITE_MARKER_RE.finditer(markdown):
        pools[m.group(1)].add(m.group(2))
    return ResolvableIds(
        cluster_ids=frozenset(pools["c"]),
        claim_ids=frozenset(pools["claim"]),
        relation_ids=frozenset(pools["rel"]),
    )


def replay_bodies(bodies: list[tuple[str, str]]) -> tuple[list[dict], dict[str, int]]:
    """Lint each ``(key, markdown)`` twice and report the differences. Pure — no DB."""
    diffs: list[dict] = []
    totals = {"pages": 0, "old_uncited": 0, "new_uncited": 0, "differing": 0}
    for key, markdown in bodies:
        pool = permissive_pool(markdown)
        new = citation_lint(markdown, pool)
        with legacy_lint():
            old = citation_lint(markdown, pool)
        totals["pages"] += 1
        totals["old_uncited"] += len(old.uncited_sentences)
        totals["new_uncited"] += len(new.uncited_sentences)
        if old != new:
            totals["differing"] += 1
            only_new = [s for s in new.uncited_sentences if s not in old.uncited_sentences]
            only_old = [s for s in old.uncited_sentences if s not in new.uncited_sentences]
            diffs.append(
                {
                    "key": key,
                    "old_ok": old.ok,
                    "new_ok": new.ok,
                    "only_new": only_new[:3],
                    "only_old": only_old[:3],
                    # A difference is only ever expected on non-Latin/Cyrillic text; the
                    # script mix is the first thing an operator needs to see.
                    "scripts": {
                        str(k): round(v, 3)
                        for k, v in script_shares(" ".join(only_new + only_old)).items()
                    },
                }
            )
    return diffs, totals


#: Newest N PUBLISHED revisions. NOT index-backed: EXPLAIN on `km` shows a hash join of two
#: sequential scans (`page_revisions` ~30.8k rows, `pages` ~26.2k) plus a SORT of ~23.6k rows ×
#: 28 B under the LIMIT — ~1 MB, which is acceptable under OI-201's "LIMIT-bounded" clause WITH
#: the SET LOCAL statement_timeout/work_mem below, and is why only two small columns (uuid, int)
#: are selected: the sort never carries a markdown payload. Bodies are then fetched one PK
#: lookup at a time so nothing large is ever sorted or buffered server-side.
_LINT_REPLAY_KEYS_SQL = sa.text(
    "SELECT pr.page_id, pr.rev"
    " FROM km.pages p"
    " JOIN km.page_revisions pr ON pr.page_id = p.page_id AND pr.rev = p.current_rev"
    " WHERE p.current_rev > 0"
    " ORDER BY pr.created_at DESC"
    " LIMIT :n"
)
_LINT_REPLAY_BODY_SQL = sa.text(
    "SELECT markdown FROM km.page_revisions WHERE page_id = :page_id AND rev = :rev"
)


def cmd_lint_replay(args: argparse.Namespace) -> int:
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = make_engine()
    bodies: list[tuple[str, str]] = []
    with engine.connect() as conn:
        with conn.begin():
            conn.execute(sa.text("SET LOCAL statement_timeout = '60s'"))
            conn.execute(sa.text("SET LOCAL work_mem = '32MB'"))
            keys = conn.execute(_LINT_REPLAY_KEYS_SQL, {"n": args.limit}).all()
        for page_id, rev in keys:
            with conn.begin():
                conn.execute(sa.text("SET LOCAL statement_timeout = '60s'"))
                md = conn.execute(
                    _LINT_REPLAY_BODY_SQL, {"page_id": page_id, "rev": rev}
                ).scalar_one()
            bodies.append((f"{page_id}#{rev}", str(md or "")))

    diffs, totals = replay_bodies(bodies)
    print(f"lint-replay · pages {totals['pages']} · DIFFERING {totals['differing']}")
    print(f"  uncited sentences  OLD {totals['old_uncited']}  NEW {totals['new_uncited']}")
    for d in diffs[:20]:
        print(f"  DIFF {d['key']} old_ok={d['old_ok']} new_ok={d['new_ok']} scripts={d['scripts']}")
        for s in d["only_new"]:
            print(f"    + {s[:160]}")
        for s in d["only_old"]:
            print(f"    - {s[:160]}")
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps({"totals": totals, "diffs": diffs}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return 0 if totals["differing"] == 0 else 1


def register(sub: argparse._SubParsersAction[Any]) -> None:
    p = sub.add_parser(
        "lint-replay",
        help="OLD vs NEW page lint over the newest N published page bodies (E8/A3, OI-260)",
    )
    p.add_argument("--limit", type=int, default=2000, help="newest N published revisions")
    p.add_argument("--json-out", default=None, help="write the full report as JSON")
    p.set_defaults(func=cmd_lint_replay)
