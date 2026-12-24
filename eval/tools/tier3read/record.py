"""OI-744 step B — RECORDING + the t3-v3a CONTRACT, read by rule t3-v3b (PLAN-oi744-r4 section 3; r5 amendment "STEP-B CONTRACT LINE"; REVIEW-g3r4-fable-r2 MINOR-3).
Pure; tested; no DB, no model.

Per driver row (one (question, arm) ask) :func:`roles` classifies every DELIVERED citation block:
  * ``tier1``    a chunk block whose chunk is NOT one of the ask's tier-3 digest chunks -> its document is the chunk's
                 km.chunks.doc_id as build_blocks returned it (the TRUE key, r02), never a title;
  * ``digest``   a chunk block whose chunk IS a digest chunk (the composer cites the digest, the cite resolves to the RAW chunk);
  * ``page``     a synthesis page (an entity / topic page aggregates many documents: it NEVER yields a document — t3-v3a);
  * ``claim_row`` a fact-table row (claim rows are OFF today, R-136-54: any claim_row block under "off" REFUSES).
:func:`attribution` reads the answer BODY (coverage line stripped by the shipped km.retrieval.coverage.answer_body) and returns the
cited cite ids per role. ``docs_other`` — the documents an answer keeps through NON-chunk blocks — is EMPTY under "off" and, under
"rows" (dormant until rows return), ONLY the documents of CITED claim-row blocks (:func:`rows_docs_other`, asserted by
:func:`check_docs_other`): a page cite keeps nothing in either mode.
:func:`question_reading` joins OFF / OFF' / a treatment arm into the rule's QuestionReading over ONE canonical id space (tier-1
chunks in order of first appearance, OFF first; digests offset), so arms whose cite numbering differs (ON-DROP renumbers its
offered blocks) are compared by CHUNK and DOCUMENT, never by raw cite number.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
_PROBES = HERE.parents[2] / "reports" / "session-136" / "lanes"
for _p in (_PROBES / "g3sb2" / "probes", _PROBES / "g3r4" / "probes", _PROBES / "g3r3" / "probes"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def _load(name: str, path: Path) -> Any:
    """The pinned rule module by FILE (it lives with its plan's probes, never copied); returned untyped on purpose."""
    import importlib.util

    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


#: the verdict rule t3-v3b (PLAN-oi744-r5-amendment: t3-v3a with the tier-1 mismatch void keyed to the OFF' control); it
#: re-exports t3-v3a's whole surface (bars, Reading, attribution pin), so every reader goes through this one handle.
RULE = _load("verdict_t3_r5", _PROBES / "g3sb2" / "probes" / "verdict_t3_r5.py")

from km.retrieval.coverage import answer_body  # noqa: E402

#: the retrieval first-class evidence set ([retrieval.redesign] keyword_languages; r01 / l1_kit P1_EVIDENCE)
P1_EVIDENCE = frozenset({"en", "ru", "zh", "es"})
DIGEST_ID_OFFSET = 1_000_000


class AttributionError(RULE.AttributionError):
    """A row whose attribution breaks the t3-v3a contract (a claim row under "off", a docs_other the rows-mode rule forbids)."""


def pclass(qlang: str, evidence_lang: str) -> str:
    """R-114-5/6/8/9: P1 = en question -> en or first-class non-en evidence; P3 = non-en question -> en evidence; else P2."""
    if qlang == "en":
        return "P1" if evidence_lang in P1_EVIDENCE else "P2"
    return "P3" if evidence_lang == "en" else "P2"


def body(row: Mapping[str, Any]) -> str:
    has_cov = "coverage" in (row.get("post_check") or {}).get("keys", [])
    return answer_body(row["markdown"], {"coverage": {}} if has_cov else None)


def roles(row: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
    """{cite id: {role, ref, doc, lang}} for every delivered block of a driver row."""
    digest = set(row.get("digest_chunks") or [])
    meta = row.get("chunk_meta") or {}
    out: dict[int, dict[str, Any]] = {}
    for b in row["blocks"]:
        kind, ref = str(b["kind"]), str(b["ref_id"])
        if kind == "page":
            out[int(b["cite_id"])] = {"role": "page", "ref": ref, "doc": None, "lang": None}
        elif kind == "claim_row":
            out[int(b["cite_id"])] = {
                "role": "claim_row",
                "ref": ref,
                "doc": b.get("doc_id"),
                "lang": None,
            }
        else:
            m = meta.get(ref)
            if m is None:
                raise AttributionError(
                    f"chunk block {ref} has no captured doc (build_blocks capture missed it)"
                )
            out[int(b["cite_id"])] = {
                "role": "digest" if ref in digest else "tier1",
                "ref": ref,
                "doc": m["doc_id"],
                "lang": m["language"],
            }
    return out


def rows_docs_other(rl: Mapping[int, Mapping[str, Any]], cited: Iterable[int]) -> frozenset[str]:
    """Under "rows": the documents of CITED claim-row blocks only (a page keeps nothing)."""
    return frozenset(
        str(rl[i]["doc"])
        for i in cited
        if i in rl and rl[i]["role"] == "claim_row" and rl[i]["doc"]
    )


def check_docs_other(
    mode: str, docs_other: frozenset[str], rl: Mapping[int, Mapping[str, Any]], cited: Iterable[int]
) -> None:
    """REVIEW-g3r4-fable-r2 MINOR-3, instrument side: "off" -> no claim-row block offered at all and docs_other empty; "rows" ->
    docs_other a subset of the cited claim-row blocks' documents; any other mode refuses."""
    cited = list(cited)
    if mode == "off":
        if any(v["role"] == "claim_row" for v in rl.values()):
            raise AttributionError("claim_table_mode off yet a claim_row block was offered")
        if docs_other:
            raise AttributionError(
                "claim_table_mode off: a page cite keeps NO document; docs_other must be empty"
            )
        return
    if mode == "rows":
        allowed = rows_docs_other(rl, cited)
        if not docs_other <= allowed:
            raise AttributionError(
                f"claim_table_mode rows: {len(docs_other - allowed)} document(s) attributed beyond the cited claim rows"
            )
        return
    raise AttributionError(f"claim_table_mode {mode!r} not in {RULE.CLAIM_TABLE_MODES}")


@dataclass(frozen=True)
class Attribution:
    cited: frozenset[int]
    tier1: dict[int, tuple[str, str]]  # cited tier-1 cite id -> (chunk, doc)
    digest: dict[int, tuple[str, str]]  # cited digest cite id -> (chunk, lang)
    kinds: dict[str, int]  # cited block count per role
    docs_other: frozenset[str]
    unresolved: int


def attribution(row: Mapping[str, Any], mode: str = "off") -> Attribution:
    rl = roles(row)
    cited = RULE.cited_ids(body(row))
    docs_other = frozenset() if mode == "off" else rows_docs_other(rl, cited)
    check_docs_other(mode, docs_other, rl, cited)
    kinds: dict[str, int] = {}
    for i in cited:
        k = rl[i]["role"] if i in rl else "unresolved"
        kinds[k] = kinds.get(k, 0) + 1
    return Attribution(
        cited=cited,
        tier1={
            i: (rl[i]["ref"], rl[i]["doc"]) for i in cited if i in rl and rl[i]["role"] == "tier1"
        },
        digest={
            i: (rl[i]["ref"], rl[i]["lang"]) for i in cited if i in rl and rl[i]["role"] == "digest"
        },
        kinds=kinds,
        docs_other=docs_other,
        unresolved=sum(1 for i in cited if i not in rl),
    )


def labelled_relevant(
    labels: Mapping[str, Mapping[str, Any]], qlang: str, reference: Sequence[str]
) -> dict[str, str]:
    """{chunk: class} — the question's labelled-RELEVANT remainder passages that sit in the REFERENCE mapped set (the OFF
    arm's shadow plan: the drive's own OFF trace, I19). P1 iff the label's p1 flag (chunk language in P1_EVIDENCE)."""
    ref = set(reference)
    out: dict[str, str] = {}
    for c, lab in labels.items():
        if lab.get("relevant") and c in ref:
            out[c] = (
                "P1" if (qlang == "en" and lab.get("p1")) else ("P2" if qlang == "en" else "P3")
            )
    return out


def question_reading(
    qid: str,
    qlang: str,
    off: Mapping[str, Any],
    off2: Mapping[str, Any],
    treat: Mapping[str, Any],
    labels: Mapping[str, Mapping[str, Any]],
    mode: str = "off",
) -> tuple[Any, dict[tuple[str, str], str]]:
    """-> (the rule's QuestionReading, {(qid, treat digest chunk): class}). Canonical id space: tier-1 chunks numbered in
    order of first appearance over OFF, OFF', treat (cited ones); digests DIGEST_ID_OFFSET + i."""
    a = {name: attribution(r, mode) for name, r in (("off", off), ("off2", off2), ("t", treat))}
    canon: dict[str, int] = {}
    t1doc: dict[int, str] = {}
    for name in ("off", "off2", "t"):
        for _i, (chunk, doc) in sorted(a[name].tier1.items()):
            if chunk not in canon:
                canon[chunk] = len(canon) + 1
                t1doc[canon[chunk]] = doc
    dig: dict[int, str] = {}
    dcls: dict[tuple[str, str], str] = {}
    for j, (_i, (chunk, lang)) in enumerate(sorted(a["t"].digest.items())):
        dig[DIGEST_ID_OFFSET + j] = chunk
        dcls[(qid, chunk)] = pclass(qlang, lang)

    def ids(name: str) -> frozenset[int]:
        s = {canon[c] for c, _d in a[name].tier1.values()}
        if name == "t":
            s |= set(dig)
        return frozenset(s)

    ref = list((off.get("shadow") or {}).get("mapped") or [])
    sel = {
        n: tuple(r.get("tier1_selected") or ())
        for n, r in (("off", off), ("off2", off2), ("t", treat))
    }
    qr = RULE.QuestionReading(
        qid=qid,
        qlang=qlang,
        rel_passages=labelled_relevant(labels, qlang, ref),
        digest_chunk_of=dig,
        tier1_doc_of=t1doc,
        on_cited=ids("t"),
        off_cited=ids("off"),
        off2_cited=ids("off2"),
        on_docs_other=a["t"].docs_other,
        off2_docs_other=a["off2"].docs_other,
        tier1_identical=set(sel["off"]) == set(sel["t"]) == set(sel["off2"]),
        t_matches_off=set(sel["t"]) == set(sel["off"]),
        off2_matches_off=set(sel["off2"]) == set(sel["off"]),
    )
    return qr, dcls


def fall_open(rows: Iterable[Mapping[str, Any]]) -> tuple[int, int]:
    """(tier-3-triggered ON-shaped asks, of which with a fall-open: a failed batch or a remainder read failure)."""
    trig = fo = 0
    for r in rows:
        rec = r.get("tier3_record") or {}
        if not rec.get("triggered"):
            continue
        trig += 1
        fo += int(bool(rec.get("failed_batches")) or "read_failure" in rec)
    return trig, fo


FALL_OPEN_MAX = 0.05


def build_reading(
    rows: Sequence[Mapping[str, Any]],
    treat_arm: str,
    pack: Mapping[str, Mapping[str, Any]],
    faith_grades: Sequence[tuple[str, bool]],
    probe_flagged: int,
    void_reasons: Sequence[str] = (),
    mode: str = "off",
) -> tuple[Any, int]:
    """-> (the whole t3-v3a Reading, n stratum questions dropped unconfirmed). The Reading from driver rows (one per (qid, arm)) for treatment ``treat_arm``. A question missing any of
    OFF / OFF' / treat is a NO READING reason (never silently dropped); a stratum question whose OFF shadow plan does not
    trigger is DROPPED from the stratum (I19 re-confirmation) and counted."""
    by: dict[tuple[str, str], Mapping[str, Any]] = {(r["qid"], r["arm"]): r for r in rows}
    qs: list[Any] = []
    why = list(void_reasons)
    missing = dropped = 0
    for qid in sorted(pack):
        q = pack[qid]
        need = [(qid, "OFF"), (qid, "OFF2"), (qid, treat_arm)]
        if any(k not in by for k in need):
            missing += 1
            continue
        labels = q.get("labels") or {}
        if q.get("role") == "stratum" and not (by[(qid, "OFF")].get("shadow") or {}).get(
            "triggered"
        ):
            dropped += 1
            labels = {}
        qr, _ = question_reading(
            qid,
            q["language"],
            by[(qid, "OFF")],
            by[(qid, "OFF2")],
            by[(qid, treat_arm)],
            labels,
            mode,
        )
        qs.append(qr)
    if missing:
        why.append(f"{missing} question(s) without all of OFF / OFF' / {treat_arm}")
    trig, fo = fall_open(by[k] for k in by if k[1] == treat_arm)
    if trig and fo / trig > FALL_OPEN_MAX:
        why.append(f"tier-3 fall-opens {fo}/{trig} > {FALL_OPEN_MAX}")
    reading = RULE.Reading(
        questions=qs,
        faith_grades=list(faith_grades),
        probe_flagged=probe_flagged,
        void_reasons=why,
        claim_table_mode=mode,
    )
    return reading, dropped
