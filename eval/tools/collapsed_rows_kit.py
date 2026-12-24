"""OI-1226 deterministic TEST KIT for the collapsed-rows search-only rule (owner R-147-122 (a); R-147-13 two directions).

Design: DESIGN-OI1226-r0 section 4 (V1 - V4, C1, C3); review REVIEW-DESIGN-OI1226-r0 m-11 (e), m-12. Card:
eval/reports/session-147/lanes/s147-oi1226/CARD-OI1226.txt. FORM (SENS.02): DETERMINISTIC — the verdict is a pure
function of stored chunk text; no sampled, model or reader noise. ZERO model calls, zero labels.

    PYTHONPATH=$PWD/src python eval/tools/collapsed_rows_kit.py pins --store new=km --store old=km_clone_s147_k0 \
        --canary ec788f3e --out PINS.json
    PYTHONPATH=$PWD/src python eval/tools/collapsed_rows_kit.py run --pins PINS.json --store new=km \
        --store old=km_clone_s147_k0 --out RUN.out

``pins`` writes the PINNED LISTS with the REVIEWED REFERENCE RULE (:func:`ref_has_run`, the design's probe s10b rule r1
as reviewed, vendored here verbatim in logic) — never with the production code, so V3 / V4's equality is a
conformance check of the production rule against the reviewed one — plus each store's FRAME (a digest over every
text / table chunk's document sha256, seq, kind and text sha256: the kit's own staleness key, EVAL.35's purpose).
``run`` reads the stores again and prints, for the known-good arm (the rule as specified, lever on) and the three
known-bad arms of the design's C3 (lever off; the discarded one-word rule; the discarded any-letter rule), V1 - V4 and
a verdict each, the C1 irrelevance audit, the C2 item audit and the counts. Its output is byte-deterministic (no clock,
sorted keys): run it twice and ``cmp`` the files.

VERDICT RULE (pinned in the card before the run; all four must hold on BOTH stores for PASS; counts are PRINTED, never
bars):
  V1 GAIN, real: the canary's chunks that land newly search-only through the PRODUCTION landing
     (``chunk.mark_collapsed_rows`` + ``chunk.insert_params`` under the arm's lever) EQUAL the pinned gain chunks, and
     there is at least one on each store; the facts stored on them (every one no longer made) are printed.
  V2 LOSS, real: no other chunk of either store lands newly search-only (0); printed apart: the other
     presentation-form documents, the documents holding stored equal-halves values, the documents holding raw
     shape values in their capture, the near-miss chunks (3+ ROW-LINEs, no run) and the numbered-list chunks.
  V3 GAIN, planted: the flagged collapsed plants of real pipe tables EQUAL the pinned list; counter-less flags are
     printed as a DECLARED MISS line.
  V4 LOSS, planted: the flagged one-space plants EQUAL the pinned list.
  NO READING (a fault, never expected): a store unreadable, the canary absent, the pins missing or a store's FRAME
     differing from its pin (STALE).
Read-only (BEGIN READ ONLY + statement_timeout; current_database() asserted); counts and ids only (document sha256
prefixes, chunk seqs): no corpus text is printed or written (LANE.09, INV.06).
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from km.common.jsonl import read_jsonl
from km.ingest import collapsed_rows as cr
from km.ingest.chunk import ChunkDraft, insert_params, mark_collapsed_rows

KIT_VERSION = "collapsed-rows-kit-r1"
STATEMENT_TIMEOUT_S = 300
SPREADSHEET_EXTS = ("xlsx", "xls", "ods")
DIG = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
SEP = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
#: Arabic presentation-form letters (the controller's doubled.sql watch, D-2086): the broken-PDF-text kind.
PF_RE = re.compile("[ﭐ-﻿]")
HALVES_RE = re.compile(r"^(\d{2,3})\1$")
BARE_DIGITS_RE = re.compile(r"^\s*[0-9۰-۹٠-٩]{1,6}\s*$")
ARMS = ("good", "lever_off", "one_word", "any_letter")
#: What each known-bad arm must break (the design's C3): the field that reads FAIL.
ARM_BREAKS = {"lever_off": "V1", "one_word": "V2", "any_letter": "V4"}


class Refused(RuntimeError):
    """A guard refused (wrong database, not read-only, no DSN)."""


# ---------------------------------------------------------------------------------------------------------------------
# the REVIEWED reference rule (DESIGN-OI1226-r0 probe s10b, rule r1; never the production code)
# ---------------------------------------------------------------------------------------------------------------------
_REF_LEAD = re.compile(r"^\s*(\d+)(.?)")
_REF_TRAIL = re.compile(r"(.?)(\d+)\s*$")


def _ref_spaced_letter(ch: str) -> bool:
    return ch.isalpha() and not (
        "⺀" <= ch <= "鿿" or "가" <= ch <= "힯" or "฀" <= ch <= "๿" or "豈" <= ch <= "﫿"
    )


def _ref_rowline(t: str) -> tuple[str, str] | None:
    if len(t) > 400:
        return None
    a = _REF_LEAD.match(t)
    b = _REF_TRAIL.search(t)
    if not a or not b or a.end(1) > b.start(2):
        return None
    if sum(1 for w in t[a.end(1) : b.start(2)].split() if any(ch.isalpha() for ch in w)) < 2:
        return None
    if not (_ref_spaced_letter(a.group(2)) or _ref_spaced_letter(b.group(1))):
        return None
    return (a.group(1), b.group(2))


def ref_has_run(text: str) -> bool:
    """The reviewed rule r1 of probe s10b (T-ROW r1.1), logic verbatim: no mark strip (review m-11 (e) is production's)."""
    lines = [ln for ln in text.translate(DIG).split("\n") if ln.strip()]
    rl: list[tuple[int, str, str]] = []
    for i, ln in enumerate(lines):
        got = _ref_rowline(ln)
        if got is not None:
            rl.append((i, got[0], got[1]))
    for end in (0, 1):
        i = 0
        while i < len(rl):
            j = i
            while (
                j + 1 < len(rl)
                and rl[j + 1][0] == rl[j][0] + 1
                and len(rl[j + 1][1 + end]) <= 4
                and len(rl[j][1 + end]) <= 4
                and int(rl[j + 1][1 + end]) == int(rl[j][1 + end]) + 1
            ):
                j += 1
            if j - i + 1 >= 3:
                return True
            i = j + 1
    return False


# ---------------------------------------------------------------------------------------------------------------------
# arms (the production rule and the design's two discarded rules; the lever arm goes through the production reader)
# ---------------------------------------------------------------------------------------------------------------------
def _any_letter(ch: str) -> bool:
    return len(ch) == 1 and ch.isalpha()


def arm_detector(arm: str) -> Callable[[str], bool]:
    if arm in ("good", "lever_off"):
        return cr.has_run
    if arm == "one_word":
        return lambda t: bool(cr.find_runs(t, min_letter_words=1))
    if arm == "any_letter":
        return lambda t: bool(cr.find_runs(t, glue=_any_letter))
    raise ValueError(f"unknown arm {arm!r}")


def arm_cfg(arm: str) -> dict[str, Any]:
    """The arm's km.toml view: the lever ON for every arm but ``lever_off`` (the kit tests the rule as it would run
    once switched on; km.toml itself ships the lever OFF)."""
    return {cr.LEVER_SECTION: {cr.LEVER_KEY: arm != "lever_off"}}


# ---------------------------------------------------------------------------------------------------------------------
# store data
# ---------------------------------------------------------------------------------------------------------------------
@dataclasses.dataclass
class TextChunk:
    doc_id: str
    seq: int
    text: str
    extract_eligible: bool
    char_start: int
    char_end: int
    page: int | None
    language: str
    token_count: int


@dataclasses.dataclass
class Store:
    label: str
    db: str
    docs: dict[str, tuple[str, str, str, str]]  # doc_id -> (sha256, ext, language, source_type)
    text_chunks: list[TextChunk]
    table_chunks: list[tuple[str, int, str]]  # (doc_id, seq, text)
    pf_docs: set[str]
    halves_docs: dict[str, int]
    facts: dict[tuple[str, int], tuple[int, int]]  # (doc_id, seq) -> (facts, advisory)
    values: dict[tuple[str, int], list[str]]  # (doc_id, seq) -> bare-digit stored values (ASCII)
    raw_shape: dict[str, int]  # doc_id -> capture claim records with a shape value
    capture_files: tuple[int, int]  # (read, named)

    def sha(self, doc_id: str) -> str:
        return self.docs[doc_id][0]

    def key(self, doc_id: str, seq: int) -> str:
        return f"{self.sha(doc_id)[:16]}:{seq}"


def _dsn_for(db: str) -> str:
    dsn = os.environ.get("KM_DATABASE_URL")
    if not dsn or "/" not in dsn:
        raise Refused("KM_DATABASE_URL is not set")
    return dsn.rsplit("/", 1)[0] + "/" + db


@contextlib.contextmanager
def ro_session(db: str) -> Iterator[Any]:
    """One psycopg connection inside BEGIN READ ONLY with a statement timeout; refuses unless current_database() is
    ``db`` and the transaction is read-only. ROLLBACK at exit. The DSN is never printed."""
    import psycopg

    with psycopg.connect(_dsn_for(db)) as conn:
        conn.execute("BEGIN READ ONLY")
        conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")
        got = conn.execute("SELECT current_database()").fetchone()
        if got is None or got[0] != db:
            raise Refused(f"current_database() is not {db!r}")
        ro = conn.execute("SHOW transaction_read_only").fetchone()
        if ro is None or ro[0] != "on":
            raise Refused("the session is not read-only")
        try:
            yield conn
        finally:
            conn.execute("ROLLBACK")


def _norm_value(v: object) -> str:
    """A whole value as the drain review's methods read it (probe s8): outer white space stripped, digits ASCII. Inner
    white space is KEPT, so a space-grouped number ("12 345") is not a bare-digit value."""
    return str(v or "").strip().translate(DIG)


def shape_value(v: str) -> bool:
    """A bare-digit whole value of 4-6 digits outside 1000-2099 (the drain review's SHAPE). ASCII digits only
    (the census's rule, code review c-3: ``isdigit`` alone accepts superscript digits, on which ``int`` raises)."""
    return (
        v.isascii()
        and v.isdigit()
        and 4 <= len(v) <= 6
        and not (len(v) == 4 and 1000 <= int(v) <= 2099)
    )


def load_store(label: str, db: str) -> Store:
    docs: dict[str, tuple[str, str, str, str]] = {}
    caps: dict[str, str] = {}
    text_chunks: list[TextChunk] = []
    table_chunks: list[tuple[str, int, str]] = []
    pf_docs: set[str] = set()
    halves: collections.Counter[str] = collections.Counter()
    facts: dict[tuple[str, int], tuple[int, int]] = {}
    values: dict[tuple[str, int], list[str]] = collections.defaultdict(list)
    with ro_session(db) as conn:
        for did, sha, ext, lang, st, cap in conn.execute(
            "SELECT doc_id::text, sha256, coalesce(ext, ''), coalesce(language, ''), source_type::text,"
            " meta->'extract_capture'->>'path' FROM km.documents ORDER BY doc_id"
        ):
            docs[did] = (sha, ext, lang, st)
            if cap:
                caps[did] = cap
        with conn.cursor(name="kit_chunks") as cur:
            cur.itersize = 5000
            cur.execute(
                "SELECT doc_id::text, seq, kind, text, extract_eligible, char_start, char_end, page,"
                " coalesce(language, 'und'), coalesce(token_count, 0) FROM km.chunks"
                " WHERE kind IN ('text', 'table') AND NOT graphic_dropped ORDER BY doc_id, seq"
            )
            for did, seq, kind, body, el, cs, ce, page, lang, tok in cur:
                body = body or ""
                if PF_RE.search(body):
                    pf_docs.add(did)
                if kind == "text":
                    text_chunks.append(
                        TextChunk(
                            did, int(seq), body, bool(el), int(cs), int(ce), page, lang, int(tok)
                        )
                    )
                else:
                    table_chunks.append((did, int(seq), body))
        for did, seq, n, adv in conn.execute(
            "SELECT c.doc_id::text, c.seq, count(*), count(*) FILTER (WHERE k.advisory)"
            " FROM km.claims k JOIN km.chunks c USING (chunk_id) GROUP BY 1, 2"
        ):
            facts[(did, int(seq))] = (int(n), int(adv))
        with conn.cursor(name="kit_values") as cur:
            cur.itersize = 20000
            cur.execute(
                "SELECT c.doc_id::text, c.seq, k.value_raw FROM km.claims k JOIN km.chunks c USING (chunk_id)"
                r" WHERE k.value_raw ~ '^\s*[0-9۰-۹٠-٩]{1,6}\s*$'"
            )
            for did, seq, vr in cur:
                v = _norm_value(vr)
                values[(did, int(seq))].append(v)
                if HALVES_RE.match(v) and not (len(v) == 4 and 1000 <= int(v) <= 2099):
                    halves[did] += 1
    raw_shape: collections.Counter[str] = collections.Counter()
    read = 0
    for did, path in sorted(caps.items()):
        try:
            fh = open(path, encoding="utf-8")  # noqa: SIM115 — closed below; a missing file is counted, never fatal
        except OSError:
            continue
        read += 1
        with fh:
            for line in fh:
                if '"claim"' not in line:
                    continue
                rec = json.loads(line)
                if rec.get("type") != "claim":
                    continue
                if shape_value(_norm_value((rec.get("fields") or {}).get("value_raw"))):
                    raw_shape[did] += 1
    return Store(
        label,
        db,
        docs,
        text_chunks,
        table_chunks,
        pf_docs,
        dict(halves),
        facts,
        dict(values),
        dict(raw_shape),
        (read, len(caps)),
    )


# ---------------------------------------------------------------------------------------------------------------------
# frame, plants, landing
# ---------------------------------------------------------------------------------------------------------------------
def frame(store: Store) -> dict[str, Any]:
    h = hashlib.sha256()
    rows = [(store.sha(c.doc_id), c.seq, "text", c.text) for c in store.text_chunks]
    rows += [(store.sha(d), s, "table", t) for d, s, t in store.table_chunks]
    for sha, seq, kind, body in sorted(rows, key=lambda r: (r[0], r[1])):
        h.update(
            f"{sha}:{seq}:{kind}:{hashlib.sha256(body.encode('utf-8')).hexdigest()}\n".encode()
        )
    return {
        "text_chunks": len(store.text_chunks),
        "table_chunks": len(store.table_chunks),
        "digest": h.hexdigest(),
    }


@dataclasses.dataclass(frozen=True)
class Plant:
    key: str
    counter: bool
    collapsed: str
    spaced: str


def table_rows(body: str) -> list[list[str]]:
    rows = []
    for ln in body.translate(DIG).split("\n"):
        if not ln.strip().startswith("|") or SEP.match(ln):
            continue
        rows.append([c.strip() for c in re.split(r"(?<!\\)\|", ln.strip().strip("|"))])
    return rows


def has_counter_column(body_rows: list[list[str]]) -> bool:
    """A column whose cells are whole numbers rising by exactly 1 over >= 3 consecutive body rows (probe s7)."""
    ncol = max(len(r) for r in body_rows)
    for ci in range(ncol):
        col = [r[ci].rstrip(".)") if ci < len(r) else "" for r in body_rows]
        run = 1
        for a, b in zip(col, col[1:], strict=False):
            if a.isdecimal() and b.isdecimal() and len(a) <= 4 and int(b) == int(a) + 1:
                run += 1
                if run >= 3:
                    return True
            else:
                run = 1
    return False


def plants(store: Store) -> list[Plant]:
    """Every real pipe table with >= 3 body rows (spreadsheets excluded, as the design's probes), collapsed (cells
    joined with nothing between them) and one-space joined (R-139-13: known-worse outputs made from real ones)."""
    out = []
    for did, seq, body in store.table_chunks:
        if store.docs[did][1] in SPREADSHEET_EXTS:
            continue
        body_rows = table_rows(body)[1:]
        if len(body_rows) < 3:
            continue
        out.append(
            Plant(
                store.key(did, seq),
                has_counter_column(body_rows),
                "\n".join("".join(r) for r in body_rows),
                "\n".join(" ".join(x for x in r if x) for r in body_rows),
            )
        )
    return sorted(out, key=lambda p: p.key)


def land(store: Store, arm: str) -> list[TextChunk]:
    """The PRODUCTION landing over every stored text chunk under the arm: drafts -> (the lever through the production
    reader) ``mark_collapsed_rows`` -> ``insert_params``; returns the chunks that land NEWLY search-only (stored
    eligible, landed ineligible). Regions are not re-read: a flip is a property of the chunk text alone."""
    detect = arm_detector(arm)
    on = cr.collapsed_rows_enabled(arm_cfg(arm))
    by_doc: dict[str, list[TextChunk]] = collections.defaultdict(list)
    for c in store.text_chunks:
        by_doc[c.doc_id].append(c)
    newly: list[TextChunk] = []
    for did in sorted(by_doc):
        chunks = by_doc[did]
        drafts = [
            ChunkDraft(
                seq=c.seq,
                kind="text",
                text=c.text,
                char_start=c.char_start,
                char_end=c.char_end,
                page=c.page,
                language=c.language,
                token_count=c.token_count,
                extract_eligible=c.extract_eligible,
            )
            for c in chunks
        ]
        if on:
            mark_collapsed_rows(drafts, detect=detect)
        params = insert_params(uuid.UUID(did), drafts, [])
        for c, p in zip(chunks, params, strict=True):
            if c.extract_eligible and not p["extract_eligible"]:
                newly.append(c)
    return newly


def joined_values(c: TextChunk, vals: list[str]) -> int:
    """Stored values equal to a 4+-digit end run of one of the chunk's ROW-LINEs (s2c's JOINED)."""
    rows, _n = cr.row_lines(c.text)
    ends = {x for r in rows for x in (r.lead, r.trail) if len(x) >= 4}
    return sum(1 for v in vals if v in ends)


def numbered_list(text: str) -> bool:
    """>= 3 consecutive non-blank lines whose leading (or trailing) number of <= 4 digits rises by 1 (a numbered list,
    a contents page): the loss population the glue and word conditions guard."""
    lines = cr.normalized_lines(text)
    for rx in (re.compile(r"^\s*(\d{1,4})(?!\d)"), re.compile(r"(?<!\d)(\d{1,4})\s*$")):
        nums = [m.group(1) if (m := rx.search(ln)) else None for ln in lines]
        run = 1
        for a, b in zip(nums, nums[1:], strict=False):
            if a is not None and b is not None and int(b) == int(a) + 1:
                run += 1
                if run >= 3:
                    return True
            else:
                run = 1
    return False


# ---------------------------------------------------------------------------------------------------------------------
# pins (reference rule) and the verdict (production rule)
# ---------------------------------------------------------------------------------------------------------------------
def canary_doc(store: Store, prefix: str) -> str | None:
    hits = [d for d, v in store.docs.items() if v[0].startswith(prefix)]
    return hits[0] if len(hits) == 1 else None


def make_pins(stores: list[Store], canary_prefix: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kit": KIT_VERSION,
        "canary_prefix": canary_prefix,
        "rule": "s10b r1 (T-ROW r1.1)",
    }
    for s in stores:
        cd = canary_doc(s, canary_prefix)
        if cd is None:
            raise Refused(f"store {s.label}: canary {canary_prefix} not found exactly once")
        real = sorted(s.key(c.doc_id, c.seq) for c in s.text_chunks if ref_has_run(c.text))
        pl = plants(s)
        out[s.label] = {
            "db": s.db,
            "frame": frame(s),
            "canary_sha256": s.sha(cd),
            "gain_chunks": sorted(
                c.seq for c in s.text_chunks if c.doc_id == cd and ref_has_run(c.text)
            ),
            "real_flagged": real,
            "plants": len(pl),
            "plants_counter": sum(1 for p in pl if p.counter),
            "collapsed_flagged": sorted(p.key for p in pl if ref_has_run(p.collapsed)),
            "spaced_flagged": sorted(p.key for p in pl if ref_has_run(p.spaced)),
        }
    return out


def _yn(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def _sub_line(
    arm: str,
    label: str,
    name: str,
    docs: set[str],
    by_doc: collections.Counter[str],
    extra: str = "",
) -> str:
    """One printed-apart V2 line: a loss population and the chunks the arm flagged in it."""
    fl = sum(by_doc[d] for d in docs)
    return f"V2-SUB arm={arm} store={label} {name}: docs={len(docs)}{extra} chunks_flagged={fl}"


def evaluate(stores: list[Store], pins: dict[str, Any], arm: str) -> tuple[str, list[str]]:
    """V1 - V4 on every store for one arm. Returns (verdict word, the printed lines)."""
    lines: list[str] = []
    ok = {"V1": True, "V2": True, "V3": True, "V4": True}
    detect = arm_detector(arm)
    for s in stores:
        p = pins[s.label]
        cd = canary_doc(s, pins["canary_prefix"])
        assert cd is not None
        newly = land(s, arm)
        gain = sorted(c.seq for c in newly if c.doc_id == cd)
        other = [c for c in newly if c.doc_id != cd]
        f_tot = sum(s.facts.get((cd, q), (0, 0))[0] for q in gain)
        f_adv = sum(s.facts.get((cd, q), (0, 0))[1] for q in gain)
        joined = sum(
            joined_values(c, s.values.get((c.doc_id, c.seq), [])) for c in newly if c.doc_id == cd
        )
        v1 = gain == p["gain_chunks"] and len(gain) >= 1
        ok["V1"] &= v1
        lines.append(
            f"V1 arm={arm} store={s.label} canary={p['canary_sha256'][:16]} gain_chunks_landed={len(gain)}"
            f" pinned={len(p['gain_chunks'])} equal={'yes' if gain == p['gain_chunks'] else 'no'}"
            f" facts_no_longer_made={f_tot} (canonical {f_tot - f_adv}, advisory {f_adv})"
            f" joined_values_among_them={joined} -> {_yn(v1)}"
        )
        other_keys = {s.key(c.doc_id, c.seq) for c in other}
        other_docs = sorted({s.sha(c.doc_id)[:16] for c in other})
        v2 = not other
        ok["V2"] &= v2
        lines.append(
            f"V2 arm={arm} store={s.label} other_text_chunks={len(s.text_chunks) - sum(1 for c in s.text_chunks if c.doc_id == cd)}"
            f" newly_search_only_outside_canary={len(other)} in_docs={len(other_docs)} {','.join(other_docs) or '-'}"
            f" -> {_yn(v2)}"
        )
        by_doc = collections.Counter(c.doc_id for c in other)
        pf = s.pf_docs - {cd}
        lines.append(
            _sub_line(arm, s.label, "presentation-form documents other than the canary", pf, by_doc)
        )
        hd = set(s.halves_docs) - {cd}
        lines.append(
            _sub_line(
                arm,
                s.label,
                "documents holding stored equal-halves values (not the canary)",
                hd,
                by_doc,
                f" values={sum(s.halves_docs[d] for d in hd)}",
            )
        )
        rd = set(s.raw_shape) - {cd}
        lines.append(
            _sub_line(
                arm,
                s.label,
                "documents holding raw shape values in their capture (not the canary)",
                rd,
                by_doc,
                f" records={sum(s.raw_shape[d] for d in rd)}"
                f" max_per_doc={max((s.raw_shape[d] for d in rd), default=0)}",
            )
        )
        rpf = rd & pf
        lines.append(
            _sub_line(
                arm,
                s.label,
                "presentation-form documents holding raw shape values (the reviewed techdoc among them)",
                rpf,
                by_doc,
                f" records={sum(s.raw_shape[d] for d in rpf)}"
                f" max_per_doc={max((s.raw_shape[d] for d in rpf), default=0)}",
            )
        )
        near = [
            c
            for c in s.text_chunks
            if c.doc_id != cd and len(cr.row_lines(c.text)[0]) >= 3 and not cr.has_run(c.text)
        ]
        nl = [c for c in s.text_chunks if c.doc_id != cd and numbered_list(c.text)]
        lines.append(
            f"V2-SUB arm={arm} store={s.label} near-miss chunks (3+ ROW-LINEs, no run): chunks={len(near)}"
            f" chunks_flagged={sum(1 for c in near if s.key(c.doc_id, c.seq) in other_keys)}"
        )
        lines.append(
            f"V2-SUB arm={arm} store={s.label} numbered-list / contents chunks (3+ lines, a rising counter):"
            f" chunks={len(nl)} chunks_flagged={sum(1 for c in nl if s.key(c.doc_id, c.seq) in other_keys)}"
        )
        pl = plants(s)
        col = sorted(x.key for x in pl if detect(x.collapsed))
        spa = sorted(x.key for x in pl if detect(x.spaced))
        cset = set(col)
        n_ctr = sum(1 for x in pl if x.counter)
        f_ctr = sum(1 for x in pl if x.counter and x.key in cset)
        f_noc = sum(1 for x in pl if not x.counter and x.key in cset)
        v3 = col == p["collapsed_flagged"]
        v4 = spa == p["spaced_flagged"]
        ok["V3"] &= v3
        ok["V4"] &= v4
        lines.append(
            f"V3 arm={arm} store={s.label} collapsed_plants_flagged={len(col)} of {len(pl)} pinned={len(p['collapsed_flagged'])}"
            f" equal={'yes' if v3 else 'no'} counter_tables_flagged={f_ctr} of {n_ctr} -> {_yn(v3)}"
        )
        lines.append(
            f"V3-DECLARED-MISS arm={arm} store={s.label} counter-less collapsed plants flagged={f_noc} of {len(pl) - n_ctr}"
            " (a collapsed table without a counter is outside the rule's reach: declared)"
        )
        lines.append(
            f"V4 arm={arm} store={s.label} spaced_plants_flagged={len(spa)} of {len(pl)} pinned={len(p['spaced_flagged'])}"
            f" equal={'yes' if v4 else 'no'} -> {_yn(v4)}"
        )
    verdict = "PASS" if all(ok.values()) else "FAIL"
    fails = ",".join(k for k, v in ok.items() if not v) or "-"
    lines.append(
        f"VERDICT arm={arm} V1={_yn(ok['V1'])} V2={_yn(ok['V2'])} V3={_yn(ok['V3'])} V4={_yn(ok['V4'])}"
        f" failing={fails} verdict={verdict}"
    )
    return verdict, lines


# ---------------------------------------------------------------------------------------------------------------------
# C1: irrelevant differences score equal
# ---------------------------------------------------------------------------------------------------------------------
_RUN = re.compile(r"[0-9۰-۹٠-٩]+")
_TO_FA = str.maketrans("0123456789٠١٢٣٤٥٦٧٨٩", "۰۱۲۳۴۵۶۷۸۹۰۱۲۳۴۵۶۷۸۹")
_TO_AR = str.maketrans("0123456789۰۱۲۳۴۵۶۷۸۹", "٠١٢٣٤٥٦٧٨٩٠١٢٣٤٥٦٧٨٩")


def _space_beside_runs(text: str, sp: str) -> str:
    return re.sub(r"(?<=[0-9۰-۹٠-٩]) | (?=[0-9۰-۹٠-٩])", sp, text)


#: The irrelevant differences of the design's C1 (the C1 whitespace-codepoint audit is named for the reviewer).
VARIANTS: dict[str, Callable[[str], str]] = {
    "digits_persian": lambda t: t.translate(_TO_FA),
    "digits_arabic_indic": lambda t: t.translate(_TO_AR),
    "digits_ascii": lambda t: t.translate(DIG),
    "rlm_around_numbers": lambda t: _RUN.sub(lambda m: "‏" + m.group(0) + "‏", t),
    "isolates_around_numbers": lambda t: _RUN.sub(lambda m: "⁧" + m.group(0) + "⁩", t),
    "zwnj_zwsp_around_numbers": lambda t: _RUN.sub(lambda m: "‌" + m.group(0) + "​", t),
    "bom_lrm_around_numbers": lambda t: _RUN.sub(lambda m: "﻿" + m.group(0) + "‎", t),
    # Code review c-4: U+061C (production canon keeps it) and U+2060, two marks detector r1.2 did not strip.
    "alm_wj_around_numbers": lambda t: _RUN.sub(lambda m: "\u061c" + m.group(0) + "\u2060", t),
    "nbsp_beside_numbers": lambda t: _space_beside_runs(t, " "),
    "thin_space_beside_numbers": lambda t: _space_beside_runs(t, " "),
    "crlf": lambda t: t.replace("\n", "\r\n"),
    "trailing_spaces": lambda t: t.replace("\n", "  \n") + "  ",
    # Review m-6: rule pj1 writes a join as ONE line break in place of the blank line between two items
    # (km.ingest.pdf_paragraphs.join_markdown); the detector reads non-blank lines only.
    "blank_lines_joined_pj1_form": lambda t: re.sub(r"\n[ \t]*\n", "\n", t),
}


def c1_audit(stores: list[Store]) -> list[str]:
    """Every real text chunk and every plant, each variant: the production verdict must not move. The reviewed
    reference rule is run on the same pairs to show the audit's teeth (it moves on the mark variants: m-11 (e))."""
    lines = []
    tot_pairs = tot_diff = ref_diff = 0
    by_variant: collections.Counter[str] = collections.Counter()
    ref_by_variant: collections.Counter[str] = collections.Counter()
    flagged_texts = 0
    for s in stores:
        texts = [c.text for c in s.text_chunks]
        for x in plants(s):
            texts.extend((x.collapsed, x.spaced))
        for t in texts:
            base = cr.has_run(t)
            rbase = ref_has_run(t)
            flagged_texts += base
            for name, fn in VARIANTS.items():
                v = fn(t)
                tot_pairs += 1
                if cr.has_run(v) != base:
                    tot_diff += 1
                    by_variant[name] += 1
                if ref_has_run(v) != rbase:
                    ref_diff += 1
                    ref_by_variant[name] += 1
    lines.append(
        f"C1-IRRELEVANT-PAIRS production pairs={tot_pairs} differing={tot_diff} variants={len(VARIANTS)}"
        f" texts_flagged_at_base={flagged_texts} by_variant={json.dumps(dict(sorted(by_variant.items())))}"
        f" -> {'EQUAL' if tot_diff == 0 else 'NOT-EQUAL'}"
    )
    lines.append(
        f"C1-TEETH reference-rule (no mark strip) pairs={tot_pairs} differing={ref_diff}"
        f" by_variant={json.dumps(dict(sorted(ref_by_variant.items())))}"
    )
    return lines


# ---------------------------------------------------------------------------------------------------------------------
# the run
# ---------------------------------------------------------------------------------------------------------------------
def check_frames(stores: list[Store], pins: dict[str, Any]) -> list[str]:
    """[] when every store's frame equals its pin; else the STALE reasons."""
    bad = []
    for s in stores:
        p = pins.get(s.label)
        if p is None:
            bad.append(f"store {s.label}: no pin")
            continue
        if p["db"] != s.db:
            bad.append(f"store {s.label}: pinned db {p['db']} != {s.db}")
        if frame(s) != p["frame"]:
            bad.append(f"store {s.label}: frame differs from its pin (STALE)")
    return bad


def pj1_replay(stores: list[Store], joins_path: Path, canary_prefix: str) -> list[str]:
    """Review m-6: rule pj1 ([pdf_paragraphs].join) rewrites the line breaks of native PDF pages. Replay ITS recorded
    joins (the W1-6 landing census's joins.jsonl: canon offsets per document and setting) on the STORED text chunks of
    each document it names, in the store whose document ids it carries, and re-run the production detector: the
    canary's gain chunks must still flag and no other chunk may start to. A join replaces the blank line at its offset
    by one line break. The chunker's re-pack under pj1 is not replayed (NOT SHOWN here: the post-re-read check)."""
    recs = read_jsonl(joins_path)
    lines = []
    for s in stores:
        mine = [r for r in recs if str(r.get("doc")) in s.docs]
        if not mine:
            continue
        cd = canary_doc(s, canary_prefix)
        by_doc: dict[str, list[TextChunk]] = collections.defaultdict(list)
        for c in s.text_chunks:
            by_doc[c.doc_id].append(c)
        settings = sorted({k for r in mine for k in (r.get("joins") or {})})
        for setting in settings:
            applied = unplaced = 0
            gain: list[int] = []
            other = 0
            for r in mine:
                did = str(r["doc"])
                offs = sorted(int(o) for o in (r.get("joins") or {}).get(setting, []))
                for c in by_doc.get(did, []):
                    body = c.text
                    for o in reversed(
                        [o - c.char_start for o in offs if c.char_start <= o < c.char_end]
                    ):
                        if body[o : o + 2] == "\n\n":
                            body = body[:o] + "\n" + body[o + 2 :]
                            applied += 1
                        else:
                            unplaced += 1
                    if cr.has_run(body):
                        if did == cd:
                            gain.append(c.seq)
                        else:
                            other += 1
            lines.append(
                f"PJ1-REPLAY store={s.label} setting={setting} documents={len(mine)} joins_applied={applied}"
                f" unplaced={unplaced} canary_chunks_flagged={sorted(gain)} other_chunks_flagged={other}"
            )
    return lines


def run(
    stores: list[Store], pins: dict[str, Any], pj1_joins: Path | None = None
) -> tuple[int, list[str]]:
    out = [
        f"# {KIT_VERSION} detector={cr.DETECTOR_VERSION} rule-pins={pins.get('rule')} canary={pins.get('canary_prefix')};"
        " READ ONLY; counts and ids only; model_calls=0"
    ]
    stale = check_frames(stores, pins)
    for s in stores:
        f = frame(s)
        out.append(
            f"FRAME store={s.label} db={s.db} text_chunks={f['text_chunks']} table_chunks={f['table_chunks']}"
            f" digest={f['digest'][:16]} pinned={'match' if not stale else 'see NO-READING'}"
        )
    if stale:
        out.append(
            "NO-READING " + "; ".join(stale) + " (the instrument is re-pinned; never a verdict)"
        )
        return 5, out
    for s in stores:
        cd = canary_doc(s, pins["canary_prefix"])
        if cd is None:
            out.append(f"NO-READING store {s.label}: the canary is absent")
            return 5, out
        gain = [c for c in s.text_chunks if c.doc_id == cd and cr.has_run(c.text)]
        rl = sum(len(cr.row_lines(c.text)[0]) for c in gain)
        runs = sum(len(cr.find_runs(c.text)) for c in gain)
        stats = [cr.chunk_stats(c.text) for c in gain]
        pl = plants(s)
        out.append(
            f"ITEM-AUDIT store={s.label} canary_chunks={sum(1 for c in s.text_chunks if c.doc_id == cd)}"
            f" gain_chunks={len(gain)} row_lines={rl} runs={runs} run_rows={sum(x['run_rows'] for x in stats)}"
            f" other_lines={sum(x['other_lines'] for x in stats)} plants_min_body_rows=3"
            f" plants={len(pl)} counter_plants={sum(1 for x in pl if x.counter)}"
            f" capture_files_read={s.capture_files[0]} of {s.capture_files[1]}"
        )
        out.append(
            f"COUNTS store={s.label} documents={len(s.docs)} text_chunks={len(s.text_chunks)}"
            f" table_chunks={len(s.table_chunks)} plants={len(pl)} counter_tables={sum(1 for x in pl if x.counter)}"
            f" pinned_gain_chunks={len(pins[s.label]['gain_chunks'])} pinned_collapsed={len(pins[s.label]['collapsed_flagged'])}"
            f" pinned_spaced={len(pins[s.label]['spaced_flagged'])}"
        )
    verdicts: dict[str, str] = {}
    for arm in ARMS:
        v, lines = evaluate(stores, pins, arm)
        verdicts[arm] = v
        out.extend(lines)
    real_flagged = sum(1 for s in stores for c in s.text_chunks if cr.has_run(c.text))
    canary_flagged = sum(
        1
        for s in stores
        for c in s.text_chunks
        if c.doc_id == canary_doc(s, pins["canary_prefix"]) and cr.has_run(c.text)
    )
    pl_all = [(x, cr.has_run(x.collapsed)) for s in stores for x in plants(s)]
    out.append(
        f"ATTRIBUTION real_chunks_flagged={real_flagged} on_the_canary={canary_flagged}"
        f" elsewhere={real_flagged - canary_flagged}; collapsed_plants_flagged={sum(f for _x, f in pl_all)}"
        f" with_a_counter_column={sum(1 for x, f in pl_all if f and x.counter)}"
        f" counter_less={sum(1 for x, f in pl_all if f and not x.counter)} (declared miss class)"
    )
    out.extend(c1_audit(stores))
    if pj1_joins is not None:
        out.extend(pj1_replay(stores, pj1_joins, pins["canary_prefix"]))
    bad_ok = all(verdicts[a] == "FAIL" for a in ARM_BREAKS)
    out.append(
        "C3-KNOWN-BAD "
        + " ".join(f"{a}={verdicts[a]}(breaks {ARM_BREAKS[a]})" for a in ARM_BREAKS)
        + f" all_known_bad_fail={'yes' if bad_ok else 'no'}"
    )
    out.append(f"C3-KNOWN-GOOD arm=good verdict={verdicts['good']}")
    out.append("STAGING model_calls=0 labels=0 stores=read-only C0-C2 at zero model cost")
    rc = 0 if verdicts["good"] == "PASS" and bad_ok else 4
    out.append(f"KIT-RESULT rc={rc}")
    return rc, out


def _parse_stores(items: list[str]) -> list[tuple[str, str]]:
    out = []
    for it in items:
        label, _, db = it.partition("=")
        if not label or not db:
            raise SystemExit(f"--store wants LABEL=DB, got {it!r}")
        out.append((label, db))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    p1 = sub.add_parser("pins")
    p1.add_argument("--store", action="append", required=True)
    p1.add_argument("--canary", required=True, help="the canary document's sha256 prefix")
    p1.add_argument("--out", required=True)
    p2 = sub.add_parser("run")
    p2.add_argument("--pins", required=True)
    p2.add_argument("--store", action="append", required=True)
    p2.add_argument("--out", required=True)
    p2.add_argument(
        "--pj1-joins",
        default=None,
        help="optional: the W1-6 landing census's joins.jsonl (local-only) for the review m-6 replay",
    )
    args = ap.parse_args(argv)
    out_path = Path(args.out).resolve()
    try:
        stores = [load_store(label, db) for label, db in _parse_stores(args.store)]
    except Refused as e:
        print(f"NO-READING refused: {e}", file=sys.stderr)
        return 5
    if args.verb == "pins":
        out_path.write_text(
            json.dumps(make_pins(stores, args.canary), indent=1, sort_keys=True) + "\n"
        )
        print(f"pins written: {out_path}")
        return 0
    pins_path = Path(args.pins)
    if not pins_path.is_file():
        out_path.write_text("NO-READING the pins file is missing\n")
        return 5
    joins = Path(args.pj1_joins) if args.pj1_joins else None
    rc, lines = run(stores, json.loads(pins_path.read_text()), joins)
    out_path.write_text("\n".join(lines) + "\n")
    print(lines[-1])
    return rc


if __name__ == "__main__":
    sys.exit(main())
