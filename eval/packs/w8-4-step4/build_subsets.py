#!/usr/bin/env python3
"""Generate the three pinned W8-4 step-4 subsets under ``eval/packs/w8-4-step4/subset/``.

THE DRAW RULES ARE NOT NEW. They are the rules of the plan's ONE committed pin producer,
``eval/reports/session-100/step4-plan/probes/subset_pins.py`` (round-2 finding N1), COPIED here
so this directory carries a self-contained producer for the files the arms actually read. The
copy is asserted against the plan's PINS, so a drift in either direction fails:

    main      sha256 1e6e6d15700fa3da88ed4a1e7448f6857b817365f83e34e1aed67225dd973ce8
    companion sha256 e7ef73c32606242f0aabe28859d42ff844df9e7e407bb183df7c3061cbf9e6d7

⚠ **The pin digest is NOT the digest of the tracked tsv.** The pins are taken over the drawn
MANIFEST ROWS, and main's body carries the manifest ``path`` — which the tracked tsv deliberately
omits (``submit.sh`` resolves the path from the manifest by sha and re-hashes it on disk, so a
moved or drifted file is caught there, not by a stale pin). The two digest definitions are
:func:`pin_body_main` / :func:`pin_body_companion` (the pin) and :func:`render` (the file), and
both are asserted by ``tests/unit/eval_tools/test_w8_4_step4_subsets.py``.

Rendering differs between them too, on purpose and visibly:
  * the PIN renders an absent language through ``str()``  -> the four characters ``None``
    (that is what ``subset_pins.py`` computed the published pins with);
  * the FILE renders an absent language as ``null`` (the ``scripts/ocr-bakeoff/docs.tsv``
    convention, so the two tracked tables read the same way).

Re-runnable; a unit test asserts every tracked file reproduces byte for byte:

    python eval/packs/w8-4-step4/build_subsets.py --write
    python eval/packs/w8-4-step4/build_subsets.py --check      # exit 1 if any file is stale

Read-only over committed artefacts. No verdict, no threshold, no gate row.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
SUBSET_DIR = Path(__file__).resolve().parent / "subset"

#: The FROZEN E-final job census — the eligibility and duration source (plan §2.1).
CENSUS_JSON = REPO_ROOT / "eval/reports/session-92/w8-3/lane-P/census-B-jobs.json"
#: The manifest the plan's §2.1 pins were drawn over — FROZEN and content-addressed. The draw
#: was taken over the then-promoted RUN manifest (`[intake].manifest_path`, the `source_type`
#: AUTHORITY), 669 rows (`eval/reports/session-100/step4-plan/probes/R12-subset-pins.txt`: "promoted
#: manifest rows 669"). That live file is gitignored and MOVES at every promotion (session 102:
#: 669 -> 704; W8-5 `c6e666c5`: OI-288 re-key + top-up -> 733), and a CLOSED instrument's pins must
#: not move with it. Its byte-exact committed copy is the session-102 pre-promotion backup, sha
#: `fa41421a…` (commit `0f14c231`); `load()` refuses any other bytes.
MANIFEST_JSON = REPO_ROOT / "eval/reports/session-102/zh-rehearsal/row1/manifest.backup.json"
# NOTE (lane Q code review r1, session 104): the rendered tsv HEADER below still names the live
# `eval/real/corpus/manifest.json` — that is the arms' SUBMIT-TIME authority (submit.sh resolves
# rows there); the DRAW reads the frozen, sha-pinned copy named here. The header bytes are pinned
# by the byte-for-byte reproduction test and are deliberately left unchanged.
MANIFEST_SHA256 = "fa41421a67655360bde19c6414ecf9a7bcfb40e18db3d853887765aa516ba7da"

MAIN_N = 24
MAIN_SEED = "w8-4-step4-subset-v1"
COMPANION_EXTRA = 7  # + the census-max contradict document that anchors it => n = 8
COMPANION_SEED = "w8-4-step4-companion-v1"
COMPANION_FLOOR_MS = 60_000  # the Q9 population line

#: The plan's pins (§2.1 table), re-derived here and asserted.
PIN_MAIN = "1e6e6d15700fa3da88ed4a1e7448f6857b817365f83e34e1aed67225dd973ce8"
PIN_COMPANION = "e7ef73c32606242f0aabe28859d42ff844df9e7e407bb183df7c3061cbf9e6d7"

#: Leg 0 — the two cheapest-chain census documents that still do contradict work, named by
#: R11 (`eval/reports/session-100/step4-plan/probes/R11-leg0-sizing.txt`) as 12-char prefixes.
#: They are resolved to full sha256 HERE, from the census, and the resolution must be unique.
LEG0_PREFIXES = ("4a1021f0febc", "44af75c9bc88")


# --------------------------------------------------------------------------- load


def load() -> tuple[dict[str, dict[str, int]], list[dict[str, Any]]]:
    """``({sha256: {stage: dur_ms}}, manifest rows)`` — both from committed, frozen files."""
    census = json.loads(CENSUS_JSON.read_text(encoding="utf-8"))
    dur = {
        d["sha256"]: {k: int(v["dur_ms"]) for k, v in d["stages"].items()}
        for d in census["documents"]
    }
    raw = MANIFEST_JSON.read_bytes()
    got = hashlib.sha256(raw).hexdigest()
    if got != MANIFEST_SHA256:
        raise SystemExit(
            f"frozen manifest {MANIFEST_JSON} hashes to {got}, not "
            f"{MANIFEST_SHA256} — the pinned draw's input changed"
        )
    man = json.loads(raw.decode("utf-8"))["files"]
    return dur, man


# --------------------------------------------------------------------------- the draws


def census_max_contradict(dur: dict[str, dict[str, int]]) -> str:
    """The single document carrying the maximum ``contradict`` duration in the frozen census.

    Excluded from the MAIN draw by RULE (plan §2.1): it is 82.7 % of the Rev-1 draw's contradict
    wall and, because ``contradict`` is a POOL-1 serial stage, it added ~2.7 h to every arm
    including the three that are about extract batching. It is not discarded — it ANCHORS the
    companion subset, where it is the point.
    """
    return max(dur, key=lambda s: dur[s].get("contradict", 0))


def draw(
    man: list[dict[str, Any]],
    dur: dict[str, dict[str, int]],
    n: int,
    seed: str,
    exclude: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """The seeded stratified draw — `subset_pins.py` -> `arm_wall.draw`, copied verbatim in rule.

    Eligibility: the sha has an EXTRACT job in the frozen census (and is not excluded).
    Ordering: by ``sha256`` before the draw, so the rng consumes a deterministic sequence.
    Quota: proportional per ``source_type``, at least 1 each.
    """
    elig = [
        r
        for r in man
        if dur.get(r["sha256"], {}).get("extract", 0) > 0 and r["sha256"] not in exclude
    ]
    rng = random.Random(seed)
    by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in sorted(elig, key=lambda r: r["sha256"]):
        by[r["source_type"]].append(r)
    quota = {st: max(1, round(n * len(v) / len(elig))) for st, v in by.items()}
    pick: list[dict[str, Any]] = []
    for st in sorted(by):
        pick += rng.sample(by[st], min(quota[st], len(by[st])))
    pick = sorted(pick, key=lambda r: r["sha256"])
    return pick[:n] if len(pick) > n else pick


def companion_shas(dur: dict[str, dict[str, int]], by_sha: dict[str, Any]) -> list[str]:
    """The census-max contradict document + a seeded draw from the OTHERS over 60,000 ms."""
    top = census_max_contradict(dur)
    pool = sorted(
        s
        for s in dur
        if dur[s].get("contradict", 0) > COMPANION_FLOOR_MS and s in by_sha and s != top
    )
    rng = random.Random(COMPANION_SEED)
    return sorted([top] + rng.sample(pool, COMPANION_EXTRA))


def leg0_shas(dur: dict[str, dict[str, int]], by_sha: dict[str, Any]) -> list[str]:
    """R11's two prefixes, resolved against the census; a non-unique resolution is fatal."""
    out: list[str] = []
    for prefix in LEG0_PREFIXES:
        hits = sorted(s for s in dur if s.startswith(prefix))
        if len(hits) != 1:
            raise SystemExit(
                f"leg 0: prefix {prefix!r} resolves to {len(hits)} census document(s) "
                f"({hits[:4]}) — the rehearsal population is not pinned"
            )
        if hits[0] not in by_sha:
            raise SystemExit(f"leg 0: {hits[0]} has no promoted-manifest row")
        out.append(hits[0])
    return out


# --------------------------------------------------------------------------- the PIN digests


def pin_body_main(rows: list[dict[str, Any]]) -> str:
    """`subset_pins.py:body_main` — sha, source_type, language, PATH; ``str()`` rendering."""
    return "".join(
        f"{r['sha256']}\t{r['source_type']}\t{r['language']}\t{r['path']}\n" for r in rows
    )


def pin_body_companion(shas: list[str], by_sha: dict[str, Any]) -> str:
    """`subset_pins.py:body_companion` — sha, source_type, language; ``str()`` rendering."""
    return "".join(f"{s}\t{by_sha[s]['source_type']}\t{by_sha[s]['language']}\n" for s in shas)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# --------------------------------------------------------------------------- the tracked files

HEADER = """\
# W8-4 step-4 subset: {title}
#
# Columns: sha256\tsource_type\tlanguage        (language absent in the manifest -> `null`)
#
# {rule}
#
# n = {n}
# source_type {st_census}
# language    {lang_census}
#
# RE-RUNNABLE (tests/unit/eval_tools/test_w8_4_step4_subsets.py asserts this file reproduces
# byte for byte):   python eval/packs/w8-4-step4/build_subsets.py --write
#
# `source_type` is the promoted RUN manifest's (eval/real/corpus/manifest.json) — the AUTHORITY
# under OI-66 / D-IMPL-89. `submit.sh` passes NO --source-type and asserts
# source_type_origin = manifest on every submitted row, so a row here that disagreed with the
# manifest is caught at submit rather than masking a manifest regression.
#
# The FILE PATH is deliberately absent: submit.sh resolves it from the manifest by sha256 and
# re-hashes it on disk, so content drift under a pinned sha is caught before the arm runs.
{pin_note}"""

PIN_NOTE_MAIN = """\
#
# ⚠ The plan's §2.1 PIN for this subset, {pin}, is taken over the drawn MANIFEST ROWS
# (sha, source_type, language, PATH; an absent language rendered `None`) — NOT over this file.
# build_subsets.py computes and asserts both.
"""
PIN_NOTE_COMPANION = """\
#
# ⚠ The plan's §2.1 PIN for this subset, {pin}, is taken over the drawn MANIFEST ROWS
# (sha, source_type, language; an absent language rendered `None`) — NOT over this file.
# build_subsets.py computes and asserts both.
"""
PIN_NOTE_NONE = """\
#
# REHEARSAL POPULATION — never scored (plan §2.1, §2.4 leg 0). It carries no §2.1 sha pin;
# its identity is the two R11 prefixes resolved uniquely against the frozen census.
"""


def render(title: str, rule: str, rows: list[dict[str, Any]], pin_note: str) -> str:
    body = "".join(
        f"{r['sha256']}\t{r['source_type']}\t{r.get('language') or 'null'}\n" for r in rows
    )
    header = HEADER.format(
        title=title,
        rule=rule,
        n=len(rows),
        st_census=dict(sorted(collections.Counter(r["source_type"] for r in rows).items())),
        lang_census=dict(
            sorted(collections.Counter(r.get("language") or "null" for r in rows).items())
        ),
        pin_note=pin_note,
    )
    return header + body


def build() -> dict[str, str]:
    """``{filename: text}`` for the three tracked subset files, with both pins asserted."""
    dur, man = load()
    by_sha = {r["sha256"]: r for r in man}
    top = census_max_contradict(dur)

    main_rows = draw(man, dur, MAIN_N, MAIN_SEED, (top,))
    got_main = sha256_text(pin_body_main(main_rows))
    if got_main != PIN_MAIN:
        raise SystemExit(
            f"MAIN subset pin moved: {got_main} != {PIN_MAIN} (plan §2.1). The draw, the census "
            "or the manifest changed — do not re-pin without an owner ruling."
        )
    if len(main_rows) != MAIN_N:
        raise SystemExit(f"MAIN subset drew {len(main_rows)} rows, expected {MAIN_N}")

    comp = companion_shas(dur, by_sha)
    got_comp = sha256_text(pin_body_companion(comp, by_sha))
    if got_comp != PIN_COMPANION:
        raise SystemExit(f"COMPANION subset pin moved: {got_comp} != {PIN_COMPANION} (plan §2.1)")
    comp_rows = [by_sha[s] for s in comp]

    leg0_rows = [by_sha[s] for s in leg0_shas(dur, by_sha)]

    return {
        "main.tsv": render(
            "the MAIN performance population (plan §2.1)",
            "seeded stratified draw over the manifest rows with an EXTRACT job in the frozen "
            f"E-final census, seed {MAIN_SEED!r}, proportional per-source_type quota, the\n"
            f"# census-max contradict document ({top[:12]}) EXCLUDED BY RULE.",
            main_rows,
            PIN_NOTE_MAIN.format(pin=PIN_MAIN),
        ),
        "companion.tsv": render(
            "the CONTRADICT-WEIGHTED companion population (plan §2.1, owner ruling D3.3)",
            f"the census-max contradict document ({top[:12]}) + a seeded draw of "
            f"{COMPANION_EXTRA} from the other census\n"
            f"# documents over {COMPANION_FLOOR_MS:,} ms of contradict, seed {COMPANION_SEED!r}.",
            comp_rows,
            PIN_NOTE_COMPANION.format(pin=PIN_COMPANION),
        ),
        "leg0.tsv": render(
            "the LEG-0 rehearsal pair (plan §2.4 leg 0)",
            "the two cheapest-chain census documents with contradict >= 10,000 ms, named by R11\n"
            f"# as the prefixes {', '.join(LEG0_PREFIXES)} and resolved uniquely here.",
            leg0_rows,
            PIN_NOTE_NONE,
        ),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--write", action="store_true", help="write the three tracked subset files")
    ap.add_argument("--check", action="store_true", help="compare only; exit 1 if any is stale")
    args = ap.parse_args(argv)

    files = build()
    print(f"pins OK: main {PIN_MAIN[:12]}… companion {PIN_COMPANION[:12]}… (both re-derived)")
    stale = 0
    for name, text in files.items():
        path = SUBSET_DIR / name
        digest = sha256_text(text)
        if args.write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(
                f"wrote {path.relative_to(REPO_ROOT)} ({text.count(chr(10))} lines, sha256 {digest})"
            )
            continue
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if current != text:
            stale += 1
            print(f"STALE: {path.relative_to(REPO_ROOT)} — re-run with --write", file=sys.stderr)
        else:
            print(f"{path.relative_to(REPO_ROOT)} reproduces (sha256 {digest})")
    if not args.write and not args.check:
        print("(read-only: pass --write to update the tracked files)")
    return 1 if stale else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
