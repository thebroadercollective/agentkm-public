"""R-108-8 proof test: are single-sighting claims measurably less accurate than corroborated ones?

Session 108, lane T0 (OI-487 fix plan W4 (d); plan eval/reports/session-108/lanes/t0/PLAN.txt rows T0-1 / T0-2).
REPORT-ONLY (D-IMPL-278 decision 1): this tool never writes km, never writes km.strata_gates and prints no verdict
word. The one rule it can apply (R-108-8's, the owner's O-1 ruling) is applied only to a reading of record, and a
reading of record is REFUSED unless the pre-registration, a non-interim re-sighting key and an M4-pinned matcher are
all present (check_of_record).

Subcommands
  freeze  one READ ONLY pass over km for the pack's own ids -> a frame of ids + numbers (no corpus text), its sha256,
          the read timestamp and current_database(). Every later reading reads the frame, never km.
  votes   per-key vote histograms over the frame (no precision, no gap).
  read    the stratified precision difference between groups, its document-cluster CI, the arms. Without
          --of-record every output is stamped interim and carries no rule outcome.
  prerun  (session 109) the NULL + WIDTH-ONLY pre-run: CI half-widths, design effect, permutation-null band and
          per-group counts on the same instruments as ``read`` — the group difference is never computed on the
          actual labels, so it cannot be printed (prerun_widths; t21-t23).

No identity here is a string equality of LLM output: spans are source offsets (SOURCE-VERBATIM), typed values go
through the deterministic recompute (km.claims.identity.recompute_value), and the remaining text tests are
normalised containment of at least MIN_CONTAIN characters — the INTERIM key and matcher, labelled so everywhere,
replaced by lane R's production key (R.2) and lane M's pinned matcher (M1/M4) through the two seams below.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib
import inspect
import json
import os
import random
import sys
import tomllib
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from km.claims.identity import recompute_value

TOOL_VERSION = "sighting-precision-1"

#: Status stamp of every reading that is not of record.
INTERIM = "interim - not the R-108-8 reading"
#: The two rule outcomes (R-108-8: keep demoting, otherwise fall back to report-only).
KEEP = "keep-demoting"
FALL_BACK = "fall-back-to-report-only"

#: Containment below this many characters is refused (eval E1(c): short containment accepts wrong pairs).
MIN_CONTAIN = 3
#: Span range-Jaccard floor for a re-sighting (the extract-side notion, src/km/claims/extract.py _range_jaccard).
SPAN_JACCARD = 0.5
#: The demote predicate's eligibility (src/km/claims/resolve.py: demote needs n_eff >= 3).
MIN_EFFECTIVE_N = 3

#: Conventions (named, not derived — PLAN §8 #8). The owner's margin M and the per-group floor live in PREREG.
DEFAULT_B = 3000  # eval/tools/silver_strata_score.py BOOTSTRAP_B
DEFAULT_PERMUTATIONS = 200
DEFAULT_SWAP_FRACTION = 0.30
PLANT_VOID_FRACTION = 0.10
#: Session 109 (Fable r1 #2): a WORSE arm needs at least this many CORRUPTED victims in a language (victims with a
#: donor), else that language's arm is "underpowered" and its d_ok is False. A convention.
MIN_CORRUPTED = 30
#: The PREREG's floor_breach values (Fable r1 #1; the owner rules which one the PREREG carries).
FLOOR_BREACH_MODES = ("drop", "no-reading", "none")

#: The frame's fields — ids and numbers only; corpus text stays in the committed pack (t5 pins this list).
FRAME_FIELDS: tuple[str, ...] = (
    "claim_id",
    "chunk_id",
    "doc_id",
    "source_type",
    "language",
    "value_type",
    "modality",
    "polarity",
    "entity_id",
    "attribute_id",
    "cluster_id",
    "single_sighting",
    "sighting_votes",
    "strict_sighting_votes",
    "effective_n",
    "span",
    "sighting_passes",
    "resolve_corroborated",
)

FRAME_FILE = "frame.jsonl"
FRAME_META = "frame-meta.json"
FRAME_SHA = "frame.sha256"


class FreezeRefused(RuntimeError):
    """The freeze cannot produce a trustworthy frame."""


class TwoMatchers(RuntimeError):
    """Two groups were scored by different matchers (fix plan §4: the gap would be a matcher artefact)."""


class PreregRefused(RuntimeError):
    """The pre-registration is absent or moved."""


class OfRecordRefused(RuntimeError):
    """A reading of record was requested without its preconditions."""


class FloorNotMet(RuntimeError):
    """PREREG floor_breach = "no-reading": a pre-registered language is below min_n_per_group, so there is NO reading
    of record and no rule outcome — the decision goes back to the owner (Fable r1 #1)."""


# ------------------------------------------------------------------------------------------------ io


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------------ freeze


def freeze(cur: Any, pack: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build the frame from km for the pack's own claim ids. ``cur`` is a DB-API cursor on a READ ONLY session.

    Refuses unless the session reports transaction_read_only = on and names its database, every pack claim is
    found in km.claims, and every pack claim sits in its chunk's extraction payload with sighting_passes.
    """
    chunks = {c["chunk_id"]: c for c in _read_jsonl(pack / "sample-chunks.jsonl")}
    claims = _read_jsonl(pack / "pipeline-claims.jsonl")
    ids = [c["claim_id"] for c in claims]

    cur.execute("SELECT current_setting('transaction_read_only'), current_database()")
    row = cur.fetchone()
    if not row or row[0] != "on":
        raise FreezeRefused(
            f"the session is not read only (transaction_read_only = {row and row[0]!r})"
        )
    if not row[1]:
        raise FreezeRefused("the session does not name its database")
    cur.execute("SET LOCAL statement_timeout = '30s'")

    cur.execute(
        "SELECT claim_id, advisory_reason, sighting_votes, strict_sighting_votes, entity_id::text,"
        " attribute_id::text, cluster_id::text, value_type FROM km.claims WHERE claim_id = ANY(%s)",
        (ids,),
    )
    km_rows = {r[0]: r for r in cur.fetchall()}
    missing = [i for i in ids if i not in km_rows]
    if missing:
        raise FreezeRefused(
            f"{len(missing)} pack claim(s) not found in km.claims (first: {missing[0]})"
        )

    chunk_ids = sorted(chunks)
    cur.execute(
        "SELECT chunk_id::text, char_start FROM km.chunks WHERE chunk_id = ANY(%s::uuid[])",
        (chunk_ids,),
    )
    chunk_start = dict(cur.fetchall())
    cur.execute(
        "SELECT chunk_id::text, (group_meta->>'effective_n')::int, payload->'claims'"
        " FROM km.chunk_extractions WHERE chunk_id = ANY(%s::uuid[])",
        (chunk_ids,),
    )
    effective_n: dict[str, int] = {}
    passes: dict[str, list[int]] = {}
    for ch, n, payload in cur.fetchall():
        effective_n[ch] = int(n or 0)
        for pc in payload or []:
            sp_ = pc.get("sighting_passes")
            if not isinstance(sp_, list):
                raise FreezeRefused(
                    f"payload claim {pc.get('claim_id')} carries no sighting_passes list"
                )
            passes[pc["claim_id"]] = sorted(int(p) for p in sp_)
    absent = [i for i in ids if i not in passes]
    if absent:
        raise FreezeRefused(
            f"{len(absent)} pack claim(s) absent from their extraction payload (first: {absent[0]})"
        )

    # Today's multi-document recompute — a DIVERGENCE line only (G.6b's stratum_gate rows made members advisory
    # after resolve ran, so it answers a different question than the resolve-time test did).
    cluster_ids = sorted({r[6] for r in km_rows.values() if r[6]})
    cur.execute(
        "SELECT cluster_id::text, count(DISTINCT doc_id) FROM km.claims WHERE cluster_id = ANY(%s::uuid[])"
        " AND NOT COALESCE(advisory, false) AND superseded_by IS NULL GROUP BY cluster_id",
        (cluster_ids,),
    )
    multidoc_today = {c for c, n in cur.fetchall() if int(n) >= 2}

    rows: list[dict[str, Any]] = []
    for c in claims:
        cid = c["claim_id"]
        _cid, reasons, votes, strict, eid, aid, clid, vt = km_rows[cid]
        ch = c["chunk_id"]
        start = chunk_start.get(ch)
        if start is None:
            raise FreezeRefused(f"chunk {ch} not found in km.chunks")
        single = "single_sighting" in (reasons or [])
        n_eff = effective_n.get(ch, 0)
        rows.append(
            {
                "claim_id": cid,
                "chunk_id": ch,
                "doc_id": c["doc_id"],
                "source_type": chunks[ch]["source_type"],
                "language": chunks[ch]["language"],
                "value_type": vt,
                "modality": c.get("modality"),
                "polarity": c.get("polarity"),
                "entity_id": eid,
                "attribute_id": aid,
                "cluster_id": clid,
                "single_sighting": single,
                "sighting_votes": votes,
                "strict_sighting_votes": strict,
                "effective_n": n_eff,
                "span": [int(c["char_start"]) - int(start), int(c["char_end"]) - int(start)],
                "sighting_passes": passes[cid],
                # the resolve-time exemption, read from resolve's own outcome (PLAN T0-1, r1 #4)
                "resolve_corroborated": (votes == 1 and n_eff >= MIN_EFFECTIVE_N and not single),
            }
        )
    meta = {
        "tool_version": TOOL_VERSION,
        "pack": str(pack),
        "pack_sha256": {
            "pipeline-claims.jsonl": _sha256_file(pack / "pipeline-claims.jsonl"),
            "sample-chunks.jsonl": _sha256_file(pack / "sample-chunks.jsonl"),
        },
        "read_utc": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "current_database": row[1],
        "transaction_read_only": row[0],
        "claims": len(rows),
        "chunks": len(chunks),
        "payload_rows": len(effective_n),
        "divergence_multidoc_today_clusters": len(multidoc_today),
        "resolve_corroborated_claims": sum(1 for r in rows if r["resolve_corroborated"]),
    }
    return rows, meta


def write_frame(
    out_dir: Path, rows: list[dict[str, Any]], meta: dict[str, Any], *, supersede: str | None = None
) -> str:
    """Write the frame; a second freeze into the same place must name the sha it supersedes (PLAN DD-6)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sha_path = out_dir / FRAME_SHA
    if sha_path.exists():
        old = sha_path.read_text(encoding="utf-8").split()[0]
        if supersede != old:
            raise FreezeRefused(
                f"a frame {old[:12]}... already exists here; pass supersede=<its sha> to replace it"
            )
    for r in rows:
        extra = set(r) - set(FRAME_FIELDS)
        if extra:
            raise FreezeRefused(f"frame row carries fields outside the allow-list: {sorted(extra)}")
    body = "".join(
        json.dumps({f: r.get(f) for f in FRAME_FIELDS}, sort_keys=True) + "\n" for r in rows
    )
    (out_dir / FRAME_FILE).write_text(body, encoding="utf-8")
    sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    (out_dir / FRAME_META).write_text(
        json.dumps(meta | {"frame_sha256": sha}, indent=2, sort_keys=True) + "\n"
    )
    sha_path.write_text(f"{sha}  {FRAME_FILE}\n", encoding="utf-8")
    return sha


def read_frame(out_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    body = (out_dir / FRAME_FILE).read_bytes()
    sha = hashlib.sha256(body).hexdigest()
    recorded = (out_dir / FRAME_SHA).read_text(encoding="utf-8").split()[0]
    if sha != recorded:
        raise FreezeRefused(f"frame sha {sha[:12]}... != recorded {recorded[:12]}...")
    rows = [json.loads(line) for line in body.decode("utf-8").splitlines() if line.strip()]
    meta = json.loads((out_dir / FRAME_META).read_text(encoding="utf-8"))
    return rows, meta, sha


# ------------------------------------------------------------------------------------------------ comparisons


def norm(s: str | None) -> str:
    """NFKC + casefold + non-alphanumerics to space + whitespace collapse."""
    t = unicodedata.normalize("NFKC", s or "").casefold()
    return " ".join("".join(ch if ch.isalnum() or ch.isspace() else " " for ch in t).split())


def contain(a: str | None, b: str | None) -> bool:
    """INTERIM text agreement: normalised equality, or containment when the shorter side has >= MIN_CONTAIN chars."""
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    if x == y:
        return True
    short, long_ = (x, y) if len(x) <= len(y) else (y, x)
    return len(short) >= MIN_CONTAIN and short in long_


def value_agree(value_type: str | None, a: str | None, b: str | None) -> bool:
    """Typed values through the deterministic recompute; otherwise INTERIM containment."""
    if value_type in ("quantity", "date"):
        ra, rb = recompute_value(value_type, a), recompute_value(value_type, b)
        if ra is not None and rb is not None:
            return ra == rb
    return contain(a, b)


def span_jaccard(a: Sequence[int], b: Sequence[int]) -> float:
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    if inter <= 0:
        return 0.0
    union = (a[1] - a[0]) + (b[1] - b[0]) - inter
    return inter / union if union > 0 else 0.0


def _entity_agree(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    if a.get("entity_id") and b.get("entity_id"):
        return a["entity_id"] == b["entity_id"]
    return contain(a.get("entity_surface"), b.get("entity_surface"))


# ------------------------------------------------------------------------------------------------ the key seam

#: A re-sighting key: records of ONE chunk -> {claim_id: votes}. ``is_interim`` / ``key_name`` label it.
KeyFn = Callable[[list[dict[str, Any]]], dict[str, int]]


def interim_t1_votes(records: list[dict[str, Any]]) -> dict[str, int]:
    """INTERIM tier-1 re-sighting key for one chunk: union-find over span J >= 0.5 + same modality/polarity/type +
    entity + value agreement; votes = distinct passes over the group. The attribute is NOT read (PLAN F7): the key
    merges more than one that reads it, so singletons can only rise when M1's tier-2 attribute band is added."""
    parent = list(range(len(records)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            a, b = records[i], records[j]
            if (
                span_jaccard(a["span"], b["span"]) >= SPAN_JACCARD
                and a.get("modality") == b.get("modality")
                and a.get("polarity") == b.get("polarity")
                and a.get("value_type") == b.get("value_type")
                and _entity_agree(a, b)
                and value_agree(a.get("value_type"), a.get("value_raw"), b.get("value_raw"))
            ):
                parent[find(i)] = find(j)
    union: dict[int, set[int]] = defaultdict(set)
    for i, r in enumerate(records):
        union[find(i)].update(int(p) for p in r.get("sighting_passes") or [])
    return {r["claim_id"]: len(union[find(i)]) for i, r in enumerate(records)}


def interim_t1_key(records: list[dict[str, Any]]) -> dict[str, int]:
    return interim_t1_votes(records)


interim_t1_key.is_interim = True  # type: ignore[attr-defined]
interim_t1_votes.is_interim = True  # type: ignore[attr-defined]  # r1 branch #1: every module-level key
interim_t1_key.key_name = "interim_t1"  # type: ignore[attr-defined]

FRAME_KEYS = {"shipped": "sighting_votes", "strict_oi80": "strict_sighting_votes"}


def frame_votes(frame: Iterable[Mapping[str, Any]], key: str) -> dict[str, int]:
    """The two keys whose votes are already in the frame: today's shipped key and OI-80's strict telemetry key."""
    if key not in FRAME_KEYS:
        raise ValueError(f"{key!r} is not a frame key ({sorted(FRAME_KEYS)})")
    col = FRAME_KEYS[key]
    return {r["claim_id"]: int(r[col] or 0) for r in frame}


def _frame_key(name: str) -> KeyFn:
    def fn(records: list[dict[str, Any]]) -> dict[str, int]:
        return frame_votes(records, name)

    fn.is_interim = True  # type: ignore[attr-defined]  # a reference key, never the production semantic key
    fn.key_name = name  # type: ignore[attr-defined]
    return fn


def resolve_key(spec: str) -> KeyFn:
    """``shipped`` / ``strict_oi80`` / ``interim_t1`` or ``package.module:function`` (lane R's R.2 key)."""
    if spec in FRAME_KEYS:
        return _frame_key(spec)
    if spec == "interim_t1":
        return interim_t1_key
    mod, _, fn = spec.partition(":")
    if not fn:
        raise ValueError(f"key spec {spec!r} is neither a built-in key nor module:function")
    key = getattr(importlib.import_module(mod), fn)
    return key


def resolve_matcher(spec: str) -> MatcherFn:
    """``interim_t1`` (this tool's interim matcher) or ``package.module:function`` (lane M's M1). Built-in KEY names
    are refused here: a key function is not a matcher (branch review #8)."""
    if spec == "interim_t1":
        return interim_t1_matcher
    if spec in FRAME_KEYS:
        raise ValueError(f"{spec!r} is a re-sighting key, not a matcher")
    mod, _, fn = spec.partition(":")
    if not fn:
        raise ValueError(f"matcher spec {spec!r} is neither interim_t1 nor module:function")
    return getattr(importlib.import_module(mod), fn)


def votes_for(
    frame: list[dict[str, Any]], records_by_chunk: Mapping[str, list[dict[str, Any]]], key: KeyFn
) -> dict[str, int]:
    out: dict[str, int] = {}
    for recs in records_by_chunk.values():
        out.update(key(recs))
    missing = {r["claim_id"] for r in frame} - set(out)
    if missing:
        raise ValueError(f"the key returned no votes for {len(missing)} claim(s)")
    return out


def assign_groups(
    frame: Iterable[Mapping[str, Any]], votes: Mapping[str, int]
) -> tuple[dict[str, bool], dict[str, int]]:
    """{claim_id: is_single} over ELIGIBLE claims; resolve-time corroborated votes-1 claims are in neither group."""
    groups: dict[str, bool] = {}
    excluded: Counter[str] = Counter()
    for r in frame:
        if int(r.get("effective_n") or 0) < MIN_EFFECTIVE_N:
            excluded["ineligible_effective_n"] += 1
            continue
        if r.get("resolve_corroborated"):
            excluded["resolve_corroborated"] += 1
            continue
        groups[r["claim_id"]] = votes[r["claim_id"]] == 1
    return groups, dict(excluded)


# ------------------------------------------------------------------------------------------------ the matcher seam

MatcherFn = Callable[[Mapping[str, Any], Mapping[str, Any], str], bool]


@dataclass(frozen=True)
class MatchSet:
    matcher_name: str
    results: dict[str, bool]


def require_one_matcher(*sets: MatchSet) -> str:
    names = {s.matcher_name for s in sets}
    if len(names) != 1:
        raise TwoMatchers(f"groups scored by different matchers: {sorted(names)}")
    return names.pop()


def _quote_spans(quote: str, text: str) -> list[tuple[int, int]]:
    out, k = [], text.find(quote) if quote else -1
    while k >= 0:
        out.append((k, k + len(quote)))
        k = text.find(quote, k + 1)
    return out


def interim_t1_matcher(
    silver: Mapping[str, Any], claim: Mapping[str, Any], chunk_text: str
) -> bool:
    """INTERIM tier-1 matcher: the silver quote's occurrence overlaps the claim span, value and entity agree."""
    span = claim["span"]
    if not any(
        min(span[1], e) - max(span[0], b) > 0
        for b, e in _quote_spans(silver.get("quote") or "", chunk_text)
    ):
        return False
    return value_agree(
        claim.get("value_type"), silver.get("value_raw"), claim.get("value_raw")
    ) and contain(silver.get("entity_surface"), claim.get("entity_surface"))


interim_t1_matcher.m4_pin_sha = None  # type: ignore[attr-defined]
interim_t1_matcher.is_interim = True  # type: ignore[attr-defined]
interim_t1_matcher.matcher_name = "interim_t1"  # type: ignore[attr-defined]


def match_claims(
    claims: Iterable[Mapping[str, Any]],
    silver_by_chunk: Mapping[str, list[Mapping[str, Any]]],
    chunk_text: Mapping[str, str],
    matcher: MatcherFn,
    *,
    value_override: Mapping[str, str] | None = None,
) -> MatchSet:
    res: dict[str, bool] = {}
    for c in claims:
        cc = dict(c)
        if value_override and c["claim_id"] in value_override:
            cc["value_raw"] = value_override[c["claim_id"]]
        res[c["claim_id"]] = any(
            matcher(s, cc, chunk_text[c["chunk_id"]])
            for s in silver_by_chunk.get(c["chunk_id"], [])
        )
    return MatchSet(getattr(matcher, "matcher_name", getattr(matcher, "__name__", "?")), res)


# ------------------------------------------------------------------------------------------------ estimator


def _prec(rows: Sequence[Mapping[str, Any]], matched: Mapping[str, bool]) -> float:
    return sum(1 for r in rows if matched[r["claim_id"]]) / len(rows) if rows else float("nan")


def stratified_delta(
    rows: Sequence[Mapping[str, Any]], single: Mapping[str, bool], matched: Mapping[str, bool]
) -> float:
    """sum_k w_k (P_corr,k - P_single,k) / sum_k w_k over k = (language, value_type), w_k = ns nc / (ns + nc)."""
    cells: dict[tuple[str, str], tuple[list, list]] = defaultdict(lambda: ([], []))
    for r in rows:
        cells[(r["language"], r["value_type"])][0 if single[r["claim_id"]] else 1].append(r)
    num = den = 0.0
    for s, c in cells.values():
        if s and c:
            w = len(s) * len(c) / (len(s) + len(c))
            num += w * (_prec(c, matched) - _prec(s, matched))
            den += w
    return num / den if den else float("nan")


def pooled_delta(
    rows: Sequence[Mapping[str, Any]], single: Mapping[str, bool], matched: Mapping[str, bool]
) -> float:
    s = [r for r in rows if single[r["claim_id"]]]
    c = [r for r in rows if not single[r["claim_id"]]]
    return _prec(c, matched) - _prec(s, matched)


def cluster_ci(
    rows: Sequence[Mapping[str, Any]],
    single: Mapping[str, bool],
    matched: Mapping[str, bool],
    *,
    b: int = DEFAULT_B,
    seed: int = 108,
) -> tuple[float, float]:
    """95 % document-cluster bootstrap CI of the stratified estimator (OI-346: the document is the unit)."""
    draws = _bootstrap_draws(rows, single, matched, unit="doc_id", b=b, seed=seed)
    return draws[int(0.025 * b)], draws[max(0, int(0.975 * b) - 1)]


def _bootstrap_draws(
    rows: Sequence[Mapping[str, Any]],
    single: Mapping[str, bool],
    matched: Mapping[str, bool],
    *,
    unit: str,
    b: int,
    seed: int,
) -> list[float]:
    """Sorted bootstrap draws of the stratified estimator, resampling ``unit`` (``doc_id`` = the cluster bootstrap,
    ``claim_id`` = the iid bootstrap)."""
    rng = random.Random(seed)
    by_unit: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        by_unit[r[unit]].append(r)
    units = sorted(by_unit)
    return sorted(
        stratified_delta(
            [r for u in (rng.choice(units) for _ in units) for r in by_unit[u]], single, matched
        )
        for _ in range(b)
    )


def per_language(
    rows: Sequence[Mapping[str, Any]], single: Mapping[str, bool], matched: Mapping[str, bool]
) -> dict[str, float]:
    by: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        by[r["language"]].append(r)
    return {lang: stratified_delta(rs, single, matched) for lang, rs in sorted(by.items())}


def null_arm(
    rows: Sequence[Mapping[str, Any]],
    single: Mapping[str, bool],
    matched: Mapping[str, bool],
    *,
    n_perm: int = DEFAULT_PERMUTATIONS,
    seed: int = 108,
) -> list[float]:
    """Labels permuted within (language, value_type): checks CENTRING only (it understates the cluster noise)."""
    rng = random.Random(seed)
    strata: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        strata[(r["language"], r["value_type"])].append(r)
    out = []
    for _ in range(n_perm):
        lab: dict[str, bool] = {}
        for rs in strata.values():
            flags = [single[r["claim_id"]] for r in rs]
            rng.shuffle(flags)
            lab.update({r["claim_id"]: f for r, f in zip(rs, flags, strict=True)})
        out.append(stratified_delta(rows, lab, matched))
    return out


def worse_arms(
    rows: Sequence[Mapping[str, Any]],
    single: Mapping[str, bool],
    matched: Mapping[str, bool],
    *,
    rematch: Callable[[list[str]], Mapping[str, bool]],
    frac: float = DEFAULT_SWAP_FRACTION,
    seed: int = 108,
    min_corrupted: int = MIN_CORRUPTED,
) -> dict[str, Any]:
    """WORSE-S / WORSE-C per language: corrupt ``frac`` of one group (``rematch`` re-scores the corrupted claims) and
    require the gap to move the right way — up for WORSE-S, down for WORSE-C — in EVERY language (strict, r2 N1).
    ``rematch`` returns results ONLY for victims it could corrupt (a victim with no donor is absent and stays as it
    was); a language with fewer than ``min_corrupted`` corrupted victims in either arm is "underpowered" and its d_ok
    is False (session 109, Fable r1 #2)."""
    rng = random.Random(seed)
    base = per_language(rows, single, matched)
    lang_of = {r["claim_id"]: r["language"] for r in rows}
    out: dict[str, Any] = {"base": base, "corrupted_n": {}, "no_donor_n": {}}
    for arm, victim_single in (("worse_s", True), ("worse_c", False)):
        victims = [
            r["claim_id"]
            for r in rows
            if single[r["claim_id"]] is victim_single and rng.random() < frac
        ]
        m2 = dict(matched)
        got = rematch(victims)
        m2.update(got)
        out[arm] = per_language(rows, single, m2)
        corrupted = Counter(lang_of[c] for c in got)
        attempted = Counter(lang_of[c] for c in victims)
        out["corrupted_n"][arm] = {lang: corrupted.get(lang, 0) for lang in base}
        out["no_donor_n"][arm] = {
            lang: attempted.get(lang, 0) - corrupted.get(lang, 0) for lang in base
        }
    out["underpowered"] = {
        lang: any(out["corrupted_n"][a][lang] < min_corrupted for a in ("worse_s", "worse_c"))
        for lang in base
    }
    out["d_ok"] = {
        lang: (not out["underpowered"][lang])
        and out["worse_s"][lang] > base[lang]
        and out["worse_c"][lang] < base[lang]
        for lang in base
    }
    return out


def value_script(value: str | None) -> str:
    """The dominant script of a value's letters: ``han`` / ``cyrillic`` / ``latin`` / ``other`` (``none`` when it has
    no letters, e.g. a bare number). Unicode character names, no model."""
    counts: Counter[str] = Counter()
    for ch in value or "":
        if not ch.isalpha():
            continue
        name = unicodedata.name(ch, "")
        if name.startswith("CJK"):
            counts["han"] += 1
        elif name.startswith("CYRILLIC"):
            counts["cyrillic"] += 1
        elif name.startswith("LATIN"):
            counts["latin"] += 1
        else:
            counts["other"] += 1
    return counts.most_common(1)[0][0] if counts else "none"


def swap_rematch(
    records: Sequence[Mapping[str, Any]],
    elig: Sequence[Mapping[str, Any]],
    silver_by_chunk: Mapping[str, list[Mapping[str, Any]]],
    chunk_text: Mapping[str, str],
    matcher: MatcherFn,
    *,
    rng: random.Random,
    pool_scope: str = "language",
) -> Callable[[list[str]], Mapping[str, bool]]:
    """The known-worse arms' corruption (PREREG [known_worse]): each victim's value_raw is replaced by a DONOR value
    drawn with ``rng``, and the corrupted victims are re-matched through the SAME matcher. Donor order (session 109,
    Fable r1 #2): a claim of the SAME language and value_type in ANOTHER chunk; else the same value script
    (``value_script``) and value_type in another chunk; else NO donor — the victim is left out of the result (not
    counted as corrupted). A candidate that value_agree()s with the victim's own value is never a donor.
    ``pool_scope="any"`` is the pre-session-109 pool (same value_type, any language) — kept ONLY as t24's known-worse
    instrument, never used by the CLI. Module-level so the PREREG pins it."""
    if pool_scope not in ("language", "any"):
        raise ValueError(f"unknown pool_scope {pool_scope!r}")
    by_lang: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    by_script: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    by_type: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for r in records:
        item = (r["chunk_id"], r["value_raw"])
        by_lang[(r["language"], r["value_type"])].append(item)
        by_script[(value_script(r["value_raw"]), r["value_type"])].append(item)
        by_type[r["value_type"]].append(item)
    by_id = {r["claim_id"]: r for r in elig}

    def donors(r: Mapping[str, Any], pool: list[tuple[str, str]]) -> list[str]:
        return [
            v
            for ch, v in pool
            if ch != r["chunk_id"] and not value_agree(r["value_type"], v, r["value_raw"])
        ]

    def rematch(cids: list[str]) -> Mapping[str, bool]:
        override = {}
        for cid in cids:
            r = by_id[cid]
            if pool_scope == "any":
                cands = donors(r, by_type[r["value_type"]])
            else:
                cands = donors(r, by_lang[(r["language"], r["value_type"])]) or donors(
                    r, by_script[(value_script(r["value_raw"]), r["value_type"])]
                )
            if cands:
                override[cid] = rng.choice(cands)
        return match_claims(
            [by_id[c] for c in override],
            silver_by_chunk,
            chunk_text,
            matcher,
            value_override=override,
        ).results

    return rematch


# ------------------------------------------------------------------------------------------------ the gap-hidden pre-run

#: The ONLY keys a pre-run output may carry (t21 pins the list). No precision, no gap, no CI bound, no arm reading.
PRERUN_FIELDS: tuple[str, ...] = (
    "mode",
    "status",
    "frame_sha256",
    "key",
    "matcher",
    "silver_mode",
    "b",
    "seed",
    "margin_assumed",
    "excluded",
    "counts",
    "widths",
    "null",
    "power",
)
PRERUN_MODE = "prerun-gap-hidden"


def _half_width(draws: Sequence[float]) -> float:
    """(q97.5 - q2.5) / 2 of SORTED draws: the width only; neither quantile leaves this function."""
    b = len(draws)
    return (draws[max(0, int(0.975 * b) - 1)] - draws[int(0.025 * b)]) / 2


def group_counts(
    rows: Sequence[Mapping[str, Any]], single: Mapping[str, bool]
) -> dict[str, dict[str, int]]:
    """Per language (and ``all``): claims per group and documents — label-free (no match result is read)."""
    out: dict[str, dict[str, int]] = {}
    by: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        by[r["language"]].append(r)
        by["all"].append(r)
    for lang, rs in sorted(by.items()):
        out[lang] = {
            "n_single": sum(1 for r in rs if single[r["claim_id"]]),
            "n_corr": sum(1 for r in rs if not single[r["claim_id"]]),
            "n_docs": len({r["doc_id"] for r in rs}),
        }
    return out


def prerun_widths(
    rows: Sequence[Mapping[str, Any]],
    single: Mapping[str, bool],
    matched: Mapping[str, bool],
    *,
    b: int = DEFAULT_B,
    seed: int = 108,
    n_perm: int = DEFAULT_PERMUTATIONS,
    margin: float = 0.05,
) -> dict[str, Any]:
    """The NULL + WIDTH-ONLY pre-run (session 109, PREREG before R-a): for ``all`` and each language, the 95 %
    document-cluster and iid bootstrap HALF-WIDTHS of the stratified estimator on the ACTUAL labels, the design
    effect, and the permutation-null band. By construction it cannot report the gap: it never calls
    stratified_delta on the unresampled actual labels, never calls pooled_delta / per_language / worse_arms (a
    (d) arm's shift is ~ the swap fraction x a group's match rate, so it would leak the gap), and returns only the
    PRERUN_FIELDS keys. ``power`` turns the widths into what the rule then demands (margin + half-width overall;
    1.645 SE for a positive per-language point reading) — arithmetic on widths, never on a centre."""
    by: dict[str, list[Mapping[str, Any]]] = {"all": list(rows)}
    for r in rows:
        by.setdefault(r["language"], []).append(r)
    widths: dict[str, dict[str, float]] = {}
    null: dict[str, list[float]] = {}
    for scope in sorted(by):
        rs = by[scope]
        hw_doc = _half_width(_bootstrap_draws(rs, single, matched, unit="doc_id", b=b, seed=seed))
        hw_iid = _half_width(_bootstrap_draws(rs, single, matched, unit="claim_id", b=b, seed=seed))
        widths[scope] = {
            "half_width_doc_cluster": hw_doc,
            "half_width_iid": hw_iid,
            "design_effect": (hw_doc / hw_iid) ** 2 if hw_iid else float("nan"),
        }
        perm = sorted(null_arm(rs, single, matched, n_perm=n_perm, seed=seed))
        null[scope] = [
            perm[int(0.025 * len(perm))],
            perm[len(perm) // 2],
            perm[max(0, int(0.975 * len(perm)) - 1)],
        ]
    power = {
        "rule_i_point_gap_needed_approx": margin + widths["all"]["half_width_doc_cluster"],
        "per_language_true_gap_for_95pct_positive_point": {
            lang: 1.645 * w["half_width_doc_cluster"] / 1.96
            for lang, w in widths.items()
            if lang != "all"
        },
    }
    return {"widths": widths, "null": null, "power": power}


# ------------------------------------------------------------------------------------------------ PREREG + rule


@dataclass(frozen=True)
class Prereg:
    margin: float
    min_n_per_group: int
    languages: tuple[str, ...]
    sha: str
    floor_breach: str = "no-reading"
    pins: Mapping[str, Any] | None = None


def load_prereg(path: Path, *, expected_sha: str | None = None) -> Prereg:
    """PREREG.txt is TOML-syntax text: margin (the owner's O-1 convention), min_n_per_group, languages, floor_breach
    (one of FLOOR_BREACH_MODES — required, session 109 Fable r1 #1) and, for a reading of record, a [pins] table."""
    if not path.is_file():
        raise PreregRefused(f"no PREREG at {path}")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if expected_sha is not None and sha != expected_sha:
        raise PreregRefused(f"PREREG sha {sha[:12]}... != recorded {expected_sha[:12]}...")
    d = tomllib.loads(raw.decode("utf-8"))
    floor_breach = d.get("floor_breach")
    if floor_breach not in FLOOR_BREACH_MODES:
        raise PreregRefused(
            f"floor_breach must be one of {FLOOR_BREACH_MODES}, not {floor_breach!r}"
        )
    return Prereg(
        margin=float(d["margin"]),
        min_n_per_group=int(d["min_n_per_group"]),
        languages=tuple(d["languages"]),
        sha=sha,
        floor_breach=floor_breach,
        pins=d.get("pins"),
    )


def apply_rule(reading: Mapping[str, Any], prereg: Prereg) -> dict[str, Any]:
    """R-108-8 as pre-registered: (i) CI lower bound > M; (ii) every pre-registered language has a positive point gap
    and its (d) — a language without its (d) makes (ii) false (strict). The per-group floor acts by the PREREG's
    floor_breach: "drop" = below the floor makes (ii) false; "no-reading" = raise FloorNotMet (no rule outcome, the
    owner decides); "none" = no floor clause. The blind check never enters (record-only, R-108-22)."""
    rule_i = float(reading["ci_low"]) > prereg.margin
    rows_ii = {}
    below: list[str] = []
    for lang in prereg.languages:
        pl = reading["per_language"].get(lang)
        floor_ok = bool(
            pl
            and pl["n_single"] >= prereg.min_n_per_group
            and pl["n_corr"] >= prereg.min_n_per_group
        )
        if not floor_ok:
            below.append(lang)
        ok = bool(pl and pl["delta"] > 0 and reading.get("d_ok", {}).get(lang) is True)
        if prereg.floor_breach == "drop":
            ok = ok and floor_ok
        rows_ii[lang] = ok
    if below and prereg.floor_breach == "no-reading":
        raise FloorNotMet(
            f"floor not met in {below} (min_n_per_group {prereg.min_n_per_group}): no reading of record"
        )
    rule_ii = all(rows_ii.values()) and bool(rows_ii)
    return {
        "rule_i": rule_i,
        "rule_ii": rule_ii,
        "rule_ii_by_language": rows_ii,
        "margin": prereg.margin,
        "floor_breach": prereg.floor_breach,
        "floor_not_met": below,
        "prereg_sha256": prereg.sha,
        "rule_outcome": KEEP if (rule_i and rule_ii) else FALL_BACK,
    }


def _defined_in_this_tool(fn: Any) -> bool:
    """SOURCE identity (branch review #1): under the CLI this module is ``__main__`` and a ``module:function`` spec
    imports a SECOND module object, so ``__module__`` cannot tell the tool's own callables apart. A callable whose
    source file cannot be read is treated as the tool's own (refused), never waved through."""
    try:
        src = inspect.getsourcefile(inspect.unwrap(fn))
    except TypeError:
        return True
    if src is None:
        return True
    return Path(src).resolve() == Path(__file__).resolve()


def _sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_of_record(
    *,
    prereg_path: Path | None,
    recorded_sha: str,
    key: Any,
    matcher: Any,
    m4_prereg_path: Path | None,
    m4_prereg_sha: str,
    silver_mode: str = "final",
    frame_sha: str | None = None,
    pack: Path | None = None,
) -> None:
    """A reading of record needs: the committed O-1 PREREG at its recorded sha; a re-sighting key that is neither
    flagged interim nor defined in this tool (source identity); and a matcher whose ``m4_pin_sha`` EQUALS the sha of
    a NAMED M4 PREREG file, which itself equals the sha recorded on the command line (a truthy pin is not a pin)."""
    if silver_mode != "final":
        raise OfRecordRefused(
            f"silver: an of-record reading reads the G.6a silver-final facts, not {silver_mode!r} (PREREG [rule] iii)"
        )
    if prereg_path is None:
        raise OfRecordRefused("PREREG: an of-record reading names its PREREG (--prereg)")
    try:
        load_prereg(prereg_path, expected_sha=recorded_sha)
    except PreregRefused as exc:
        raise OfRecordRefused(f"PREREG: {exc}") from exc
    if getattr(key, "is_interim", False) or _defined_in_this_tool(key):
        raise OfRecordRefused(
            "the re-sighting key is interim or built in; the reading of record needs R.2's key"
        )
    if getattr(matcher, "is_interim", False) or _defined_in_this_tool(matcher):
        raise OfRecordRefused(
            "the matcher is this tool's interim matcher; the reading of record needs M1 (M4-pinned)"
        )
    if m4_prereg_path is None or not m4_prereg_path.is_file():
        raise OfRecordRefused("M4: an of-record reading names the M4 PREREG file (--m4-prereg)")
    m4_sha = _sha256_path(m4_prereg_path)
    if m4_sha != m4_prereg_sha:
        raise OfRecordRefused(f"M4 PREREG sha {m4_sha[:12]}... != recorded {m4_prereg_sha[:12]}...")
    if getattr(matcher, "m4_pin_sha", None) != m4_sha:
        raise OfRecordRefused(
            "M4: the matcher's m4_pin_sha does not equal the named M4 PREREG's sha; readings through W1 are "
            "report-only until pinned"
        )
    check_pins(load_prereg(prereg_path).pins, frame_sha=frame_sha, pack=pack)


def tool_sha256() -> str:
    """sha256 of THIS file's bytes — the whole-blob pin of the reading of record (Fable r1 #3)."""
    return _sha256_path(Path(__file__))


def check_pins(pins: Mapping[str, Any] | None, *, frame_sha: str | None, pack: Path | None) -> None:
    """The PREREG's [pins] against what this reading actually reads: the tool's own bytes (tool_sha256), the frame's
    sha (frame_sha256) and every pack file named in [pins.pack_sha256]. Any miss refuses (Fable r1 #3 (i)-(ii))."""
    if not pins:
        raise OfRecordRefused("pins: the PREREG carries no [pins] table")
    if pins.get("tool_sha256") != tool_sha256():
        raise OfRecordRefused("pins: this tool's bytes differ from [pins].tool_sha256")
    if frame_sha is None or pins.get("frame_sha256") != frame_sha:
        raise OfRecordRefused("pins: the frame's sha differs from [pins].frame_sha256")
    pack_pins = pins.get("pack_sha256") or {}
    if pack is None or not pack_pins:
        raise OfRecordRefused("pins: [pins.pack_sha256] and the pack are both required")
    for name, want in sorted(pack_pins.items()):
        f = pack / name
        if not f.is_file() or _sha256_path(f) != want:
            raise OfRecordRefused(f"pins: pack file {name} differs from [pins.pack_sha256]")


def finalise_output(
    body: dict[str, Any], *, of_record: bool, rule: dict[str, Any] | None
) -> dict[str, Any]:
    if not of_record:
        return {k: v for k, v in body.items() if k != "rule_outcome"} | {"status": INTERIM}
    if rule is None:
        raise OfRecordRefused("a reading of record carries its rule outcome")
    return body | {"status": "of record (R-108-8)"} | rule


def blind_check_row(
    *, labels: Sequence[tuple[str, str]], plants: Sequence[str], matcher_delta: float
) -> dict[str, Any]:
    """The O-2 blind check, REPORT-ONLY: supported rate per group ("partial" = not supported; the other reading
    beside it), sign agreement with the matcher reading, and VOID when > PLANT_VOID_FRACTION of plants read yes."""

    def rate(group: str, partial_ok: bool) -> float:
        vs = [v for g, v in labels if g == group]
        ok = {"yes", "partial"} if partial_ok else {"yes"}
        return sum(1 for v in vs if v in ok) / len(vs) if vs else float("nan")

    ps, pc = rate("single", False), rate("corr", False)
    plant_yes = sum(1 for v in plants if v == "yes") / len(plants) if plants else float("nan")
    d = pc - ps
    return {
        "p_single": ps,
        "p_corr": pc,
        "p_single_partial_as_supported": rate("single", True),
        "p_corr_partial_as_supported": rate("corr", True),
        "delta_blind": d,
        "sign_agrees": (d > 0) == (matcher_delta > 0),
        "plant_yes_rate": plant_yes,
        "void": plant_yes > PLANT_VOID_FRACTION,
        "report_only": True,
    }


def render_text(body: Mapping[str, Any]) -> str:
    lines = [f"status: {body.get('status')}"]
    for row in body.get("rows", []):
        lines.append("  " + json.dumps(row, sort_keys=True))
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------ pack loading


def load_silver(pack: Path, mode: str) -> list[dict[str, Any]]:
    """``final`` = silver-final facts; ``prefinal`` = pass-1 facts minus pass-2 non-OK; ``prefinal+additions`` adds
    the unconfirmed pass-2 fact additions (an upper bracket)."""
    if mode == "final":
        return [r for r in _read_jsonl(pack / "silver-final.jsonl") if r.get("kind") == "fact"]
    from fable_silver_leg2_pipeline import mint_id

    verdict = {
        r["id"]: r["verdict"]
        for f in sorted((pack / "pass2").glob("audit-shard-*.jsonl"))
        for r in _read_jsonl(f)
    }
    facts = [
        r
        for f in sorted((pack / "pass1").glob("shard-*.jsonl"))
        for r in _read_jsonl(f)
        if r.get("kind") == "fact" and verdict.get(mint_id(r)) == "OK"
    ]
    if mode == "prefinal+additions":
        facts += [
            r
            for f in sorted((pack / "pass2").glob("additions-shard-*.jsonl"))
            for r in _read_jsonl(f)
            if r.get("kind") == "fact"
        ]
    elif mode != "prefinal":
        raise ValueError(f"unknown silver mode {mode!r}")
    return facts


def join_pack(frame: list[dict[str, Any]], pack: Path) -> list[dict[str, Any]]:
    """Frame rows + the pack's text fields by claim_id, for the key and the matcher. JOIN_TEXT_FIELDS carries what
    lane R's R.2 key reads (attribute_surface, quote) as well as what the interim key/matcher read (entity_surface,
    value_raw), so R-c needs no change to this pinned file (session 109, Fable r1 #5)."""
    text = {c["claim_id"]: c for c in _read_jsonl(pack / "pipeline-claims.jsonl")}
    return [r | {k: text[r["claim_id"]].get(k) for k in JOIN_TEXT_FIELDS} for r in frame]


#: The pack text fields join_pack adds to each frame row (the frame itself carries no corpus text).
JOIN_TEXT_FIELDS: tuple[str, ...] = ("entity_surface", "attribute_surface", "value_raw", "quote")


# ------------------------------------------------------------------------------------------------ cli


def _cmd_freeze(args: argparse.Namespace) -> int:
    import psycopg

    dsn = (args.dsn or os.environ.get("KM_DATABASE_URL", "")).replace(
        "postgresql+psycopg://", "postgresql://"
    )
    if not dsn:
        print("no DSN", file=sys.stderr)
        return 3
    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        rows, meta = freeze(conn.cursor(), Path(args.pack))
        conn.rollback()
    sha = write_frame(Path(args.out_dir), rows, meta, supersede=args.supersede)
    print(json.dumps(meta | {"frame_sha256": sha}, indent=2, sort_keys=True))
    return 0


def _cmd_votes(args: argparse.Namespace) -> int:
    frame, meta, sha = read_frame(Path(args.frame))
    records = join_pack(frame, Path(args.pack))
    by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_chunk[r["chunk_id"]].append(r)
    out: dict[str, Any] = {"frame_sha256": sha, "status": INTERIM}
    for spec in args.key:
        key = resolve_key(spec)
        votes = votes_for(records, by_chunk, key)
        groups, excluded = assign_groups(records, votes)
        out[spec] = {
            "votes_histogram": dict(sorted(Counter(votes.values()).items())),
            "eligible_single": sum(1 for v in groups.values() if v),
            "eligible_corroborated": sum(1 for v in groups.values() if not v),
            "excluded": excluded,
            "interim_key": bool(getattr(key, "is_interim", False)),
        }
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


def _cmd_read(args: argparse.Namespace) -> int:
    # R-a waits on the owner's O-1 ruling and the PREREG; R-b/R-c wait on the M4 pin (PLAN §6). The read path is
    # built and tested; an of-record reading refuses without its preconditions.
    frame, meta, sha = read_frame(Path(args.frame))
    key = resolve_key(args.key)
    matcher: Any = resolve_matcher(args.matcher)
    prereg = None
    if args.of_record:
        check_of_record(
            prereg_path=Path(args.prereg) if args.prereg else None,
            recorded_sha=args.prereg_sha,
            key=key,
            matcher=matcher,
            m4_prereg_path=Path(args.m4_prereg) if args.m4_prereg else None,
            m4_prereg_sha=args.m4_prereg_sha,
            silver_mode=args.silver,
            frame_sha=sha,
            pack=Path(args.pack),
        )
        prereg = load_prereg(Path(args.prereg), expected_sha=args.prereg_sha)
    pack = Path(args.pack)
    records = join_pack(frame, pack)
    by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_chunk[r["chunk_id"]].append(r)
    votes = votes_for(records, by_chunk, key)
    groups, excluded = assign_groups(records, votes)
    silver = load_silver(pack, args.silver)
    silver_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in silver:
        silver_by_chunk[s["chunk_id"]].append(s)
    chunk_text = {c["chunk_id"]: c["text"] for c in _read_jsonl(pack / "sample-chunks.jsonl")}
    elig = [r for r in records if r["claim_id"] in groups]
    ms = match_claims(elig, silver_by_chunk, chunk_text, matcher)
    lo, hi = cluster_ci(elig, groups, ms.results, b=args.b, seed=args.seed)
    pl = per_language(elig, groups, ms.results)
    rematch = swap_rematch(
        records, elig, silver_by_chunk, chunk_text, matcher, rng=random.Random(args.seed)
    )
    arms = worse_arms(elig, groups, ms.results, rematch=rematch, seed=args.seed)
    nulls = sorted(null_arm(elig, groups, ms.results, seed=args.seed))
    per_lang_counts = {
        lang: {
            "n_single": sum(1 for r in elig if r["language"] == lang and groups[r["claim_id"]]),
            "n_corr": sum(1 for r in elig if r["language"] == lang and not groups[r["claim_id"]]),
            "delta": pl[lang],
        }
        for lang in pl
    }
    body: dict[str, Any] = {
        "frame_sha256": sha,
        "key": getattr(key, "key_name", args.key),
        "matcher": ms.matcher_name,
        "silver_mode": args.silver,
        "excluded": excluded,
        "delta_stratified": stratified_delta(elig, groups, ms.results),
        "delta_pooled": pooled_delta(elig, groups, ms.results),
        "ci_low": lo,
        "ci_high": hi,
        "per_language": per_lang_counts,
        "d_ok": arms["d_ok"],
        "arms": {
            k: arms[k] for k in ("worse_s", "worse_c", "corrupted_n", "no_donor_n", "underpowered")
        },
        "b": args.b,
        "seed": args.seed,
        "tool_sha256": tool_sha256(),
        "prereg": {"path": args.prereg, "sha256": args.prereg_sha} if args.of_record else None,
        "key_source": _source_stamp(key),
        "matcher_source": _source_stamp(matcher),
        "null_centre_2_5_50_97_5": [
            nulls[int(0.025 * len(nulls))],
            nulls[len(nulls) // 2],
            nulls[int(0.975 * len(nulls)) - 1],
        ],
    }
    rule = apply_rule(body, prereg) if prereg is not None else None
    out = finalise_output(body, of_record=bool(args.of_record), rule=rule)
    Path(args.out).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": out["status"], "out": args.out}))
    return 0


def _source_stamp(fn: Any) -> dict[str, Any]:
    """Module + source-file sha256 of a key or matcher callable (the reading stamps its own instruments)."""
    try:
        src = inspect.getsourcefile(inspect.unwrap(fn))
    except TypeError:
        src = None
    return {
        "module": getattr(fn, "__module__", None),
        "name": getattr(fn, "__name__", None),
        "source_sha256": _sha256_path(Path(src)) if src and Path(src).is_file() else None,
    }


def _cmd_prerun(args: argparse.Namespace) -> int:
    """Gap-hidden pre-run: the same key / matcher / silver as ``read`` but only PRERUN_FIELDS leave (t21-t23)."""
    frame, meta, sha = read_frame(Path(args.frame))
    key = resolve_key(args.key)
    matcher: Any = resolve_matcher(args.matcher)
    pack = Path(args.pack)
    records = join_pack(frame, pack)
    by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_chunk[r["chunk_id"]].append(r)
    groups, excluded = assign_groups(records, votes_for(records, by_chunk, key))
    counts = {}
    for spec in ("shipped", "strict_oi80", "interim_t1"):
        g_other, _ = assign_groups(records, votes_for(records, by_chunk, resolve_key(spec)))
        counts[spec] = group_counts([r for r in records if r["claim_id"] in g_other], g_other)
    silver_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in load_silver(pack, args.silver):
        silver_by_chunk[s["chunk_id"]].append(s)
    chunk_text = {c["chunk_id"]: c["text"] for c in _read_jsonl(pack / "sample-chunks.jsonl")}
    elig = [r for r in records if r["claim_id"] in groups]
    ms = match_claims(elig, silver_by_chunk, chunk_text, matcher)
    body = {
        "mode": PRERUN_MODE,
        "status": INTERIM,
        "frame_sha256": sha,
        "key": getattr(key, "key_name", args.key),
        "matcher": ms.matcher_name,
        "silver_mode": args.silver,
        "b": args.b,
        "seed": args.seed,
        "margin_assumed": args.margin,
        "excluded": excluded,
        "counts": counts,
    } | prerun_widths(elig, groups, ms.results, b=args.b, seed=args.seed, margin=args.margin)
    out = {k: body[k] for k in PRERUN_FIELDS}
    Path(args.out).write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--pack", required=True)
    f.add_argument("--out-dir", required=True)
    f.add_argument("--dsn", default=None)
    f.add_argument("--supersede", default=None, help="the sha of the frame this freeze replaces")
    f.set_defaults(func=_cmd_freeze)
    v = sub.add_parser("votes")
    v.add_argument("--pack", required=True)
    v.add_argument("--frame", required=True)
    v.add_argument("--key", action="append", default=None)
    v.set_defaults(func=_cmd_votes)
    r = sub.add_parser("read")
    r.add_argument("--pack", required=True)
    r.add_argument("--frame", required=True)
    r.add_argument("--key", default="interim_t1")
    r.add_argument("--matcher", default="interim_t1")
    r.add_argument(
        "--silver", default="prefinal", choices=["final", "prefinal", "prefinal+additions"]
    )
    r.add_argument("--b", type=int, default=DEFAULT_B)
    r.add_argument("--seed", type=int, default=108)
    r.add_argument("--of-record", action="store_true")
    r.add_argument("--prereg", default=None)
    r.add_argument("--prereg-sha", default="")
    r.add_argument(
        "--m4-prereg", default=None, help="lane M's pinned M4 PREREG file (of-record only)"
    )
    r.add_argument("--m4-prereg-sha", default="", help="its recorded sha256 (of-record only)")
    r.add_argument("--out", required=True)
    r.set_defaults(func=_cmd_read)
    q = sub.add_parser(
        "prerun",
        help="NULL + WIDTH-ONLY pre-run: CI half-widths, design effect, null band, counts; never the gap",
    )
    q.add_argument("--pack", required=True)
    q.add_argument("--frame", required=True)
    q.add_argument("--key", default="interim_t1")
    q.add_argument("--matcher", default="interim_t1")
    q.add_argument(
        "--silver", default="prefinal", choices=["final", "prefinal", "prefinal+additions"]
    )
    q.add_argument("--b", type=int, default=DEFAULT_B)
    q.add_argument("--seed", type=int, default=108)
    q.add_argument(
        "--margin", type=float, default=0.05, help="R-108-21's M, for the power arithmetic only"
    )
    q.add_argument("--out", required=True)
    q.set_defaults(func=_cmd_prerun)
    args = ap.parse_args(argv)
    if getattr(args, "key", None) is None and args.cmd == "votes":
        args.key = ["shipped", "strict_oi80", "interim_t1"]
    return int(args.func(args))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OfRecordRefused, PreregRefused, FreezeRefused) as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
    except FloorNotMet as exc:
        print(f"FloorNotMet: {exc}", file=sys.stderr)
        sys.exit(3)
