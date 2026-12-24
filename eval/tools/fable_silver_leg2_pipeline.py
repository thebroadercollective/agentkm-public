"""L2 leg-2 deterministic pipeline — merge, candidates, matcher, finalize (session 60).

This file commits the exact deterministic machinery the session-60 orchestrator ran
inline between the Fable lanes (whole-change review finding 1: the F2/merge code must
be reviewable and re-runnable). Every subcommand is a pure function of committed
inputs under ``eval/silver/fable-real/`` and reproduces the committed outputs
byte-for-byte (verified at commit time; see the leg-2 report).

Subcommands, in execution order:

* ``rekey`` (session 116, lane G6A) — applies the session-108 controller ruling on relation /
  tension_candidate ``value_raw`` (``eval/reports/session-107/g6a/RELATION-VALUE-RULING-s108.txt``, grounded in
  the owner's R-108-4 exact-match ban): a pass-2 ``SPAN_UNREACHABLE`` verdict on a NON-fact label whose
  ``entity_surface`` and ``quote`` ARE exact substrings of the chunk text and whose ``value_raw`` is NOT — so the
  only possible span ground is a value_raw the rubric requires verbatim for ``kind=fact`` only — is re-keyed to
  ``NEEDS-CONTENT-JUDGEMENT``. The predicate is MECHANICAL (kind + substring facts; no reason string is read).
  Lane output is never edited: the re-key is an OVERLAY file (``pass2-rekeyed.jsonl``, predicate id
  ``s108-relation-value-v1`` on every row). ABSENT overlay ⇒ every subcommand behaves byte-identically to before.
* ``merge`` — pass-2 verdict merge over the validated pass-1 labels (+canaries):
  coverage must be exact (every non-``empty`` label and every canary audited exactly
  once, nothing extra — hard assert, the "merge fails loudly" contract); canary catch
  rate computed against the registry; real flagged labels → ``excluded-disputed.jsonl``
  (excluded-and-counted, never orchestrator-decided); silver core →
  ``silver-labels.jsonl``. When the re-key overlay is present, its labels go to NEITHER file but to
  ``pending-rejudge.jsonl``, and ``fable_silver_shard.py pass3 --rejudge`` puts them in front of the pass-3 lanes.
* ``candidates`` — the T3(b) cross-document contradiction candidate builder (review
  delta F6): exact-key volume on (entity casefold, attribute casefold) is measured
  and printed; the emitted file uses the containment relaxation (equal OR substring
  either way) on same-attribute cross-doc fact pairs.
* ``match`` — the L2-T4 deterministic silver↔claim matcher (review delta F2):
  candidates share ``chunk_id`` (never corpus-wide); a match needs value AND entity
  agreement under whitespace-collapsed casefold with substring-either-way tolerance.
  Emits ``t4-matched.jsonl`` + ``t4-unmatched.jsonl`` and the per-stratum unmatched
  table.
* ``adjudication-sample`` — the seeded 150-item split (75/75) of the unmatched set
  handed to the two Fable match-adjudication lanes, with per-chunk claim dedupe on
  (entity, value) so lane payloads stay bounded.
* ``finalize`` — folds pass-3-confirmed additions (minting their ids with the same
  6-field hash the prepass uses) into the silver core → ``silver-final.jsonl``. (No
  ``silver-manifest.json`` is written — an earlier docstring said so; the chain runline writes
  ``silver-final.sha256``.) Pending re-judged labels keep their EXISTING prepass id (never re-minted): pass-3 OK →
  ``silver-final.jsonl`` (provenance ``pass1-rejudged``), otherwise → ``excluded-rejudged.jsonl``.
  ⚠ ``mint_id`` here maps a ``None`` / absent field to ``""``; the prepass's ``mint_id`` maps it to ``"None"`` /
  ``""``. Same fields, same hash otherwise. The prepass mints PASS-1 ids and this module mints PASS-2 ADDITION ids,
  so the difference can only matter for an addition with a null field; ``g6a_merge_complete`` recomputes addition
  ids with THIS function, the one ``finalize`` uses.

No endpoint, no DB: the one DB-derived input (``pipeline-claims.jsonl`` +
``tension-pairs.jsonl``) was produced by a bounded, doc_id-index-backed read
(``SET statement_timeout``, claims fetched by ``doc_id = ANY(sampled)``, tensions
filtered in-process) — the invocation is recorded in the leg-2 report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

ID_FIELDS = ("kind", "entity_surface", "attribute", "value_raw", "quote")

#: The s108 re-key overlay and its downstream files (session 116, lane G6A).
REKEY_FILE = "pass2-rekeyed.jsonl"
PENDING_FILE = "pending-rejudge.jsonl"
REJUDGE_EXCLUDED_FILE = "excluded-rejudged.jsonl"
REKEY_FROM = "SPAN_UNREACHABLE"
REKEY_TO = "NEEDS-CONTENT-JUDGEMENT"
REKEY_PREDICATE_ID = "s108-relation-value-v1"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip().casefold()


def mint_id(label: dict[str, Any]) -> str:
    basis = "|".join([label["chunk_id"], *[label.get(f) or "" for f in ID_FIELDS]])
    return hashlib.sha256(basis.encode()).hexdigest()[:12]


def rekey_applies(label: dict[str, Any], verdict: str, text: str) -> bool:
    """The s108 predicate: SPAN_UNREACHABLE, non-fact, entity + quote exact substrings, value_raw NOT one."""

    def sub(field: str) -> bool:
        value = label.get(field)
        return bool(value) and str(value) in text

    return (
        verdict == REKEY_FROM
        and label.get("kind") not in ("fact", "empty")
        and sub("entity_surface")
        and sub("quote")
        and not sub("value_raw")
    )


def _audit_verdicts(base: Path) -> dict[str, dict[str, Any]]:
    verdicts: dict[str, dict[str, Any]] = {}
    for f in sorted((base / "pass2").glob("audit-shard-*.jsonl")):
        for r in _read_jsonl(f):
            if r["id"] in verdicts:
                raise SystemExit(f"duplicate verdict for {r['id']} in {f}")
            verdicts[r["id"]] = r
    return verdicts


def cmd_rekey(args: argparse.Namespace) -> int:
    base = Path(args.base)
    out = base / REKEY_FILE
    if out.exists():
        raise SystemExit(f"{out} exists — the overlay is written once, never overwritten")
    text = {
        str(c["chunk_id"]): str(c.get("text") or "")
        for c in _read_jsonl(base / "sample-chunks.jsonl")
    }
    labels = _read_jsonl(base / "prepass/labels-validated.jsonl")
    verdicts = _audit_verdicts(base)
    rows = [
        {"id": lab["id"], "from": REKEY_FROM, "to": REKEY_TO, "predicate": REKEY_PREDICATE_ID}
        for lab in sorted(labels, key=lambda r: r["id"])
        if lab["id"] in verdicts
        and rekey_applies(
            lab, str(verdicts[lab["id"]]["verdict"]), text.get(str(lab["chunk_id"]), "")
        )
    ]
    _write_jsonl(out, rows)
    kinds = Counter(lab["kind"] for lab in labels if lab["id"] in {r["id"] for r in rows})
    print(
        f"rekeyed={len(rows)} by_kind={dict(sorted(kinds.items()))} predicate={REKEY_PREDICATE_ID}"
    )
    return 0


def cmd_merge(args: argparse.Namespace) -> int:
    base = Path(args.base)
    labels = {r["id"]: r for r in _read_jsonl(base / "prepass/labels-validated.jsonl")}
    canary_ids = {r["id"] for r in _read_jsonl(base / "prepass/canaries.jsonl")}
    verdicts = _audit_verdicts(base)
    nonempty = {i for i, lab in labels.items() if lab["kind"] != "empty"}
    missing = (nonempty | canary_ids) - set(verdicts)
    extra = set(verdicts) - (nonempty | canary_ids)
    if missing or extra:
        raise SystemExit(
            f"merge coverage broken: missing={sorted(missing)[:5]} extra={sorted(extra)[:5]}"
        )
    caught = sum(1 for i in canary_ids if verdicts[i]["verdict"] != "OK")
    overlay = base / REKEY_FILE
    rekeyed: set[str] = set()
    if overlay.exists():
        for r in _read_jsonl(overlay):
            i = r["id"]
            if i not in nonempty or i in canary_ids or verdicts[i]["verdict"] != r["from"]:
                raise SystemExit(
                    f"overlay row {i} does not name a real label whose pass-2 verdict is {r['from']}"
                )
            rekeyed.add(i)
    real_wrong = sorted(
        i
        for i in nonempty
        if i not in canary_ids and i not in rekeyed and verdicts[i]["verdict"] != "OK"
    )
    silver = [labels[i] for i in sorted(nonempty - set(real_wrong) - canary_ids - rekeyed)]
    _write_jsonl(base / "silver-labels.jsonl", silver)
    if overlay.exists():
        _write_jsonl(base / PENDING_FILE, [labels[i] for i in sorted(rekeyed)])
    _write_jsonl(
        base / "excluded-disputed.jsonl",
        [
            {
                **labels[i],
                "pass2_verdict": verdicts[i]["verdict"],
                "pass2_reason": verdicts[i].get("reason"),
            }
            for i in real_wrong
        ],
    )
    print(
        f"audited={len(verdicts)} canary_catch={caught}/{len(canary_ids)} "
        f"real_flagged={len(real_wrong)} silver_core={len(silver)}"
        + (f" pending_rejudge={len(rekeyed)}" if overlay.exists() else "")
    )
    return 0


def _facts_with_docs(base: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    chunks = {r["chunk_id"]: r for r in _read_jsonl(base / "sample-chunks.jsonl")}
    silver = _read_jsonl(base / "silver-labels.jsonl")
    return [s for s in silver if s["kind"] == "fact"], chunks


def cmd_candidates(args: argparse.Namespace) -> int:
    base = Path(args.base)
    facts, chunks = _facts_with_docs(base)
    exact: dict[tuple[str, str], set[str]] = defaultdict(set)
    for s in facts:
        exact[(s["entity_surface"].casefold(), s["attribute"].casefold())].add(
            chunks[s["chunk_id"]]["doc_id"]
        )
    exact_pairs = sum(1 for docs in exact.values() if len(docs) > 1)
    by_attr: dict[str, list[tuple[str, str, dict[str, Any]]]] = defaultdict(list)
    for s in facts:
        by_attr[s["attribute"].casefold()].append(
            (s["entity_surface"].casefold(), chunks[s["chunk_id"]]["doc_id"], s)
        )
    out = []
    for attr, lst in by_attr.items():
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                e1, d1, s1 = lst[i]
                e2, d2, s2 = lst[j]
                if d1 != d2 and (e1 == e2 or e1 in e2 or e2 in e1):
                    pid = hashlib.sha256((s1["id"] + "|" + s2["id"]).encode()).hexdigest()[:12]
                    out.append(
                        {
                            "pair_id": pid,
                            "attribute": attr,
                            "poles": [
                                {
                                    "entity_surface": s["entity_surface"],
                                    "attribute": s["attribute"],
                                    "value_raw": s["value_raw"],
                                    "quote": s["quote"],
                                    "doc_id": chunks[s["chunk_id"]]["doc_id"],
                                    "chunk_id": s["chunk_id"],
                                    "filename": chunks[s["chunk_id"]]["filename"],
                                }
                                for s in (s1, s2)
                            ],
                        }
                    )
    _write_jsonl(base / "silver-candidate-pairs.jsonl", out)
    print(f"exact_key_cross_doc_keys={exact_pairs} containment_pairs={len(out)}")
    return 0


def _row_stratum(row: dict[str, Any]) -> tuple[Any, ...]:
    """Default stratum for a silver row that carries its own ``source_type``/``language``.

    The leg-2 CLI overrides this with a chunk-table lookup — its silver rows deliberately
    carry no stratum fields, and writing them in would change ``t4-unmatched.jsonl`` byte
    for byte. The E6 real-corpus leg enriches its rows and uses this default.
    """
    return (row.get("source_type", "unknown"), row.get("language", "unknown"))


def match_rows(
    silver: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    *,
    stratum_of: Callable[[dict[str, Any]], tuple[Any, ...]] = _row_stratum,
) -> tuple[list[tuple[dict[str, Any], dict[str, Any]]], list[dict[str, Any]], dict[str, Any]]:
    """THE L2-T4 deterministic silver-fact ↔ pipeline-claim matcher (review delta F2).

    Candidates share ``chunk_id`` — never corpus-wide: two documents can carry the same
    value for the same entity, and a corpus-wide match would credit the extractor for a
    fact it never read here. A match needs value AND entity agreement under
    whitespace-collapsed casefold with substring-either-way tolerance.

    Returns ``(matched, unmatched, table)``: ``matched`` is ``(silver_row, claim_row)``
    pairs in silver order, ``unmatched`` the silver rows with no candidate, ``table`` the
    counts overall and per stratum. Nothing is read from disk and nothing is written —
    ``cmd_match`` and the E6 Tier-2 real-corpus leg both call this ONE function, so the E6
    arm's recall is computed by exactly the machinery that produced the session-60 number
    rather than by a second implementation free to drift from it.
    """
    claims_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in claims:
        claims_by_chunk[c["chunk_id"]].append(c)
    matched: list[tuple[dict[str, Any], dict[str, Any]]] = []
    unmatched: list[dict[str, Any]] = []
    for s in silver:
        sv, se = _norm(s["value_raw"]), _norm(s["entity_surface"])
        hit = None
        for c in claims_by_chunk.get(s["chunk_id"], []):  # F2: same chunk only
            cv, ce = _norm(c["value_raw"]), _norm(c["entity_surface"])
            if (
                sv
                and cv
                and (sv == cv or sv in cv or cv in sv)
                and se
                and ce
                and (se == ce or se in ce or ce in se)
            ):
                hit = c
                break
        if hit is None:
            unmatched.append(s)
        else:
            matched.append((s, hit))

    strat_all = Counter(stratum_of(s) for s in silver)
    strat_um = Counter(stratum_of(s) for s in unmatched)
    table = {
        "facts": len(silver),
        "matched": len(matched),
        "unmatched": len(unmatched),
        "recall": (len(matched) / len(silver)) if silver else None,
        "by_stratum": [
            {
                "stratum": list(key),
                "facts": strat_all[key],
                "matched": strat_all[key] - strat_um.get(key, 0),
                "unmatched": strat_um.get(key, 0),
                "recall": (strat_all[key] - strat_um.get(key, 0)) / strat_all[key],
            }
            for key in sorted(strat_all, key=lambda t: tuple(str(x) for x in t))
        ],
    }
    return matched, unmatched, table


def cmd_match(args: argparse.Namespace) -> int:
    base = Path(args.base)
    facts, chunks = _facts_with_docs(base)
    matched, unmatched, table = match_rows(
        facts,
        _read_jsonl(base / "pipeline-claims.jsonl"),
        stratum_of=lambda s: (
            chunks[s["chunk_id"]]["source_type"],
            chunks[s["chunk_id"]]["language"],
        ),
    )
    _write_jsonl(
        base / "t4-matched.jsonl",
        [{"silver_id": s["id"], "claim_id": h["claim_id"]} for s, h in matched],
    )
    _write_jsonl(base / "t4-unmatched.jsonl", unmatched)
    print(f"facts={table['facts']} matched={table['matched']} unmatched={table['unmatched']}")
    for row in table["by_stratum"]:
        print(f"  {tuple(row['stratum'])}: unmatched {row['unmatched']}/{row['facts']}")
    return 0


def cmd_adjudication_sample(args: argparse.Namespace) -> int:
    base = Path(args.base)
    unmatched = _read_jsonl(base / "t4-unmatched.jsonl")
    claims_by_chunk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in _read_jsonl(base / "pipeline-claims.jsonl"):
        claims_by_chunk[c["chunk_id"]].append(c)
    rng = random.Random(args.seed)
    sample = rng.sample(unmatched, args.n)
    half = args.n // 2
    for lane, part in (("A", sample[:half]), ("B", sample[half:])):
        rows = []
        for s in part:
            uniq: dict[tuple[str, str], dict[str, Any]] = {}
            for c in claims_by_chunk.get(s["chunk_id"], []):
                uniq.setdefault((_norm(c["entity_surface"]), _norm(c["value_raw"])), c)
            rows.append(
                {
                    "silver_id": s["id"],
                    "chunk_id": s["chunk_id"],
                    "fact": {
                        k: s[k]
                        for k in ("kind", "entity_surface", "attribute", "value_raw", "quote")
                    },
                    "pipeline_claims": [
                        {
                            "claim_id": c["claim_id"],
                            "entity_surface": c["entity_surface"],
                            "attribute_surface": c["attribute_surface"],
                            "value_raw": c["value_raw"],
                            "quote": c["quote"][:200] if c["quote"] else None,
                        }
                        for c in uniq.values()
                    ],
                }
            )
        _write_jsonl(base / f"t4-adjudication-input-{lane}.jsonl", rows)
        print(f"lane {lane}: {len(rows)}")
    return 0


def cmd_finalize(args: argparse.Namespace) -> int:
    base = Path(args.base)
    verdicts = {r["id"]: r for r in _read_jsonl(base / "pass3-additions-verdicts.jsonl")}
    adds = []
    for f in sorted((base / "pass2").glob("additions-shard-*.jsonl")):
        for i, r in enumerate(_read_jsonl(f)):
            if verdicts[f"{f.stem}-{i:03d}"]["verdict"] == "OK":
                r["id"] = mint_id(r)
                r["provenance"] = "pass2-addition"
                adds.append(r)
    core = _read_jsonl(base / "silver-labels.jsonl")
    for c in core:
        c["provenance"] = "pass1-confirmed"
    pending_path = base / PENDING_FILE
    rejudged: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    if pending_path.exists():
        for lab in _read_jsonl(pending_path):
            v = verdicts[lab["id"]]  # a missing verdict raises, exactly as for an addition
            if v["verdict"] == "OK":
                rejudged.append({**lab, "provenance": "pass1-rejudged"})
            else:
                rejected.append(
                    {**lab, "pass3_verdict": v["verdict"], "pass3_reason": v.get("reason")}
                )
    seen: set[str] = set()
    final = [
        lab for lab in core + adds + rejudged if not (lab["id"] in seen or seen.add(lab["id"]))
    ]
    _write_jsonl(base / "silver-final.jsonl", final)
    if pending_path.exists():
        _write_jsonl(base / REJUDGE_EXCLUDED_FILE, rejected)
    print(
        f"final={len(final)} by_kind={dict(Counter(lab['kind'] for lab in final))} additions_folded={len(adds)}"
        + (
            f" rejudged_ok={len(rejudged)} rejudged_excluded={len(rejected)}"
            if pending_path.exists()
            else ""
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base", default="eval/silver/fable-real")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("rekey").set_defaults(func=cmd_rekey)
    sub.add_parser("merge").set_defaults(func=cmd_merge)
    sub.add_parser("candidates").set_defaults(func=cmd_candidates)
    sub.add_parser("match").set_defaults(func=cmd_match)
    p = sub.add_parser("adjudication-sample")
    p.add_argument("--seed", type=int, default=60)
    p.add_argument("--n", type=int, default=150)
    p.set_defaults(func=cmd_adjudication_sample)
    sub.add_parser("finalize").set_defaults(func=cmd_finalize)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
