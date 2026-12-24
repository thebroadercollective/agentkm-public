"""FA-B2 retrieval-set probes for Farsi (OI-868, plan step C-RET): P-RERANK-FA and P-GENERATE-FA.

Session 142 lane s142-c-ret. The Farsi sibling of the E9 B2 zh probes (eval/tools/zh_probe_pack.py, PREREG
eval/packs/model-validator/zh-scope/PREREG.md sections 3 and 6), re-built for this lane because the zh driver is
SERIAL (one unit at a time: a defect under PLANE.13 / OI-390) and its chat calls do not state ``enable_thinking``
(PLANE.16). The readout rules are pre-registered in eval/packs/model-validator/fa-scope/PREREG.md and are module
constants here; nothing in this file reads a number off a run to set a bar.

Inputs (AUTHORED, never corpus text): the zh-scope pack's English / Russian sentences and glosses
(p-embed/pairs.jsonl, p-rerank/queries.jsonl, p-generate/queries.jsonl) and their Persian renderings
(fa-scope/fa_text.json).

Every call goes through ``km.common.llm.LLMClient`` (the LiteLLM gateway, self-admitted at km-dispatch), busts the
response cache, and every chat call states ``enable_thinking`` (False) through ``thinking_kwargs``. Units fan out at
the dispatcher's per-engine cap for the alias (``resolve_fanout_width``), and the achieved width is logged. The engine
identity of the alias (``km.common.serving.engine_serve_identity``, never ``id == alias``) is read at the start and the
end; any compared field that moves voids the run. km-rerank is refused when its engine reports prefix caching on.

  python eval/tools/fa_probe_pack.py self-test --out DIR          # zero model cost: C3 / C4 evidence
  python eval/tools/fa_probe_pack.py rerank --out DIR             # live, km-rerank
  python eval/tools/fa_probe_pack.py generate --out DIR           # live, km-generate
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ZH_PACK = REPO_ROOT / "eval" / "packs" / "model-validator" / "zh-scope"
FA_PACK = REPO_ROOT / "eval" / "packs" / "model-validator" / "fa-scope"

RERANK_ENDPOINT = "km-rerank"
GENERATE_ENDPOINT = "km-generate"
NO_CACHE: dict[str, Any] = {"cache": {"no-cache": True}}

# ------------------------------------------------------------------ PRE-REGISTERED (fa-scope/PREREG.md)
#: P-RERANK-FA: nDCG@10 per (fa query x doc language); sanity floors (uncalibrated) as the zh pack's.
RERANK_DOC_LANGS = ("fa", "en", "ru")
RERANK_MIN_NDCG = {"fa": 0.80, "en": 0.65, "ru": 0.55}
#: The verdict-bearing clause: nDCG(fa-q, fa-doc) >= nDCG(en-q, en-doc same-day control) - 0.10.
RERANK_MAX_EN_CONTROL_DEFICIT = 0.10
#: P-GENERATE-FA: citation-fail rate of the fa arm <= the same-day EN control + 0.05 ...
GENERATE_MAX_CITATION_FAIL_DEFICIT = 0.05
#: ... and at least 27 of 30 fa answers pass the fa answer-language clause.
GENERATE_MIN_ANSWER_LANGUAGE_OK = 27
GENERATE_MIN_ARABIC_SHARE = 0.30
GENERATE_MAX_TOKENS = 512
#: Arabic yeh / kaf (TC-FA-8 criterion O): a Persian answer writes U+06CC / U+06A9.
ARABIC_YEH_KAF = ("ي", "ك")

VERDICT_OK, VERDICT_NOT, VERDICT_INCOMPLETE = "SERVED-ADEQUATELY", "NOT-ADEQUATE", "INCOMPLETE"

COMPOSER_SYSTEM = (
    "You answer strictly from the numbered sources below. Answer in the SAME language as "
    "the question. Every sentence that asserts a fact must end with a citation marker of "
    "the form [n] naming the source it came from. Do not assert anything the sources do "
    "not say."
)


# ------------------------------------------------------------------------------------------------ pack


def _jsonl(path: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import read_jsonl

    return read_jsonl(path)


def load_pack() -> dict[str, Any]:
    fa = json.loads((FA_PACK / "fa_text.json").read_text(encoding="utf-8"))
    pairs = {p["pair_id"]: dict(p) for p in _jsonl(ZH_PACK / "p-embed" / "pairs.jsonl")}
    for pid, text in fa["pairs"].items():
        pairs[pid]["fa"] = text
    rr = _jsonl(ZH_PACK / "p-rerank" / "queries.jsonl")
    gen = _jsonl(ZH_PACK / "p-generate" / "queries.jsonl")
    for r in rr:
        r["query_fa"] = fa["rerank_queries"][r["query_id"]]
        for pid in r["candidate_pair_ids"]:
            for lang in RERANK_DOC_LANGS:
                if lang not in pairs[pid]:
                    raise SystemExit(f"pack: {pid} has no {lang} text")
    for g in gen:
        g["query_fa"] = fa["generate_queries"][g["query_id"]]
        for pid in g["context_pair_ids"]:
            if "fa" not in pairs[pid]:
                raise SystemExit(f"pack: {pid} has no fa text")
    return {"pairs": pairs, "rerank": rr, "generate": gen}


# ------------------------------------------------------------------------------------------- scoring


def ndcg_single(rank: int) -> float:
    return 1.0 / math.log2(rank + 1)


def gold_rank(scores: Sequence[float]) -> int:
    """Rank of candidate 0 (the gold, first in the pack); ties go AGAINST the gold (conservative)."""
    return 1 + sum(1 for j, s in enumerate(scores) if j != 0 and s >= scores[0])


def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def score_rerank(rows: Sequence[dict[str, Any]], n_expected: int) -> dict[str, Any]:
    cells = {
        lang: _mean([ndcg_single(int(r[f"rank_faq_{lang}doc"])) for r in rows])
        for lang in RERANK_DOC_LANGS
    }
    control = _mean([ndcg_single(int(r["rank_enq_endoc"])) for r in rows])
    enq_fadoc = _mean([ndcg_single(int(r["rank_enq_fadoc"])) for r in rows])
    numbers: dict[str, Any] = {f"ndcg_faq_{k}doc": v for k, v in cells.items()}
    numbers.update(
        ndcg_enq_endoc_control=control,
        ndcg_enq_fadoc_report_only=enq_fadoc,
        n_queries=n_expected,
        n_queries_scored=len(rows),
    )
    numbers["fa_vs_en_control_deficit"] = (control or 0.0) - (cells["fa"] or 0.0)
    clauses = {f"faq_{k}doc": (cells[k] or 0.0) >= RERANK_MIN_NDCG[k] for k in RERANK_DOC_LANGS}
    clauses["fa_vs_en_control"] = (
        numbers["fa_vs_en_control_deficit"] <= RERANK_MAX_EN_CONTROL_DEFICIT + 1e-12
    )
    clauses["complete"] = len(rows) == n_expected
    weakest = min(RERANK_DOC_LANGS, key=lambda k: cells[k] or 0.0)
    verdict = (
        VERDICT_INCOMPLETE
        if not clauses["complete"]
        else (VERDICT_OK if all(clauses.values()) else VERDICT_NOT)
    )
    return {"numbers": numbers, "clauses": clauses, "weakest_cell": weakest, "verdict": verdict}


def fa_answer_language(answer: str) -> tuple[bool, dict[str, Any]]:
    """The fa answer-language clause: Arabic-script letter share >= 0.30, zero Cyrillic, zero Han, and zero Arabic
    yeh / kaf (Latin is NOT vetoed: designators and units are Latin inside correct Persian)."""
    from km.common.lang import script_shares

    shares = {s.value: v for s, v in script_shares(answer).items()}
    yeh_kaf = sum(answer.count(c) for c in ARABIC_YEH_KAF)
    ok = (
        shares.get("arabic", 0.0) >= GENERATE_MIN_ARABIC_SHARE
        and shares.get("cyrillic", 0.0) == 0.0
        and shares.get("han", 0.0) == 0.0
        and yeh_kaf == 0
    )
    return ok, {"shares": shares, "arabic_yeh_kaf": yeh_kaf}


class _Block:
    def __init__(self, cite_id: int) -> None:
        self.cite_id = cite_id


BLOCKS = [_Block(i + 1) for i in range(3)]


def check_answer(answer: str) -> dict[str, Any]:
    from km.retrieval.post_checks import citation_check

    c = citation_check(answer, BLOCKS)
    return {
        "ok": bool(c.ok),
        "unresolved_refs": len(list(c.unresolved_refs)),
        "uncited_sentences": len(list(c.uncited_sentences)),
    }


def score_generate(rows: Sequence[dict[str, Any]], n_expected: int) -> dict[str, Any]:
    n = len(rows) or 1
    fa_fail = sum(1 for r in rows if not r["fa"]["citation"]["ok"])
    en_fail = sum(1 for r in rows if not r["en_control"]["citation"]["ok"])
    lang_ok = sum(1 for r in rows if r["fa"]["language_ok"])
    cross_lang_ok = sum(1 for r in rows if r.get("fa_q_en_src", {}).get("language_ok"))
    cross_fail = sum(
        1 for r in rows if "fa_q_en_src" in r and not r["fa_q_en_src"]["citation"]["ok"]
    )
    yeh_kaf = sum(1 for r in rows if r["fa"]["language"]["arabic_yeh_kaf"] > 0)
    numbers = {
        "n_queries": n_expected,
        "n_queries_scored": len(rows),
        "fa_citation_fail": fa_fail,
        "en_control_citation_fail": en_fail,
        "fa_citation_fail_rate": fa_fail / n,
        "en_control_citation_fail_rate": en_fail / n,
        "fa_answer_language_ok": lang_ok,
        "fa_answers_with_arabic_yeh_kaf": yeh_kaf,
        "report_only_fa_q_en_src_language_ok": cross_lang_ok,
        "report_only_fa_q_en_src_citation_fail": cross_fail,
    }
    deficit = numbers["fa_citation_fail_rate"] - numbers["en_control_citation_fail_rate"]
    clauses = {
        "citation_parity": deficit <= GENERATE_MAX_CITATION_FAIL_DEFICIT + 1e-12,
        "answer_language": lang_ok >= GENERATE_MIN_ANSWER_LANGUAGE_OK,
        "complete": len(rows) == n_expected,
    }
    verdict = (
        VERDICT_INCOMPLETE
        if not clauses["complete"]
        else (VERDICT_OK if all(clauses.values()) else VERDICT_NOT)
    )
    return {
        "numbers": numbers,
        "citation_fail_deficit": deficit,
        "clauses": clauses,
        "verdict": verdict,
    }


def answer_record(answer: str) -> dict[str, Any]:
    ok, lang = fa_answer_language(answer)
    return {
        "citation": check_answer(answer),
        "language_ok": ok,
        "language": lang,
        "chars": len(answer),
    }


# ------------------------------------------------------------------------------------- plane helpers


def read_identity(alias: str) -> dict[str, Any] | None:
    from km.common.serving import engine_serve_identity

    rec = engine_serve_identity(
        alias, base_url=os.environ.get("KM_LLM_BASE_URL"), api_key=os.environ.get("KM_LLM_API_KEY")
    )
    if rec is not None:
        rec.pop("read_at", None)
    return rec


def identity_or_stop(alias: str) -> dict[str, Any]:
    rec = read_identity(alias)
    if rec is None or rec.get("unread_fields"):
        raise SystemExit(
            f"STOP: the engine identity of {alias} is unreadable: {rec and rec.get('unread_fields')}"
        )
    return rec


def fanout_k(alias: str) -> tuple[int, dict[str, int], str]:
    from km.common.config import load_config
    from km.evalx.adapters_live_retrieval import resolve_fanout_width

    return resolve_fanout_width([alias], load_config().toml, None)


def run_units(
    units: Sequence[dict[str, Any]],
    fn: Callable[[dict[str, Any]], dict[str, Any]],
    k: int,
    unit_key: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from km.common.bounded_run import bounded_run

    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    def append(row: dict[str, Any]) -> None:
        (errors if row.get("error") else rows).append(row)

    stats = bounded_run(
        units, fn, k=k, log_append=append, decided_ids=set, unit_id=lambda u: str(u[unit_key])
    )
    return rows, {
        **stats.as_dict(),
        "error_rows": len(errors),
        "error_classes": sorted({str(e["error"].get("class")) for e in errors}),
    }


def header(
    probe: str, alias: str, ident: dict[str, Any], k: int, caps: dict[str, int], mode: str
) -> dict[str, Any]:
    return {
        "probe": probe,
        "endpoint": alias,
        "adapter": "live",
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "cache": "busted on every call (extra_body cache.no-cache)",
        "fanout": {"k": k, "caps": caps, "dispatcher_mode": mode},
        "identity_start": ident,
        "dispatch_url_set": bool(os.environ.get("KM_DISPATCH_URL")),
        "trust_label": "fa probe pack (authored), single-sitting reading",
    }


def finish(
    out: Path, alias: str, head: dict[str, Any], scored: dict[str, Any], rows: list[dict[str, Any]]
) -> int:
    from km.common.serving import compare_serve_identity

    end = identity_or_stop(alias)
    changed, unread = compare_serve_identity(head["identity_start"], end)
    head["identity_end"] = end
    head["identity_changed"] = changed
    head["identity_unread"] = unread
    if changed:
        scored["verdict"] = "VOID"
    (out / "local-only").mkdir(parents=True, exist_ok=True)
    with (out / "local-only" / "raw.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    (out / "scored.json").write_text(
        json.dumps({**head, **scored}, indent=1, sort_keys=True, default=str) + "\n"
    )
    return 0 if scored["verdict"] == VERDICT_OK else 1


# ----------------------------------------------------------------------------------------- live legs


def cmd_rerank(args: argparse.Namespace) -> int:
    from km.common.llm import LLMClient

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    pack = load_pack()
    ident = identity_or_stop(RERANK_ENDPOINT)
    if str(ident.get("enable_prefix_caching")).lower() != "false":
        raise SystemExit(
            f"REFUSE: {RERANK_ENDPOINT} reports enable_prefix_caching={ident.get('enable_prefix_caching')!r} (EVAL.19)"
        )
    k, caps, mode = fanout_k(RERANK_ENDPOINT)
    if args.limit:
        k = min(k, args.limit)
    print(f"fa-probe rerank: fan-out k={k} caps={caps} mode={mode}", flush=True)
    client = LLMClient()
    client.require_ready()
    pairs = pack["pairs"]
    units = pack["rerank"][: args.limit] if args.limit else pack["rerank"]

    def one(row: dict[str, Any]) -> dict[str, Any]:
        rec: dict[str, Any] = {"query_id": row["query_id"]}
        ids = row["candidate_pair_ids"]
        arms = [(f"faq_{lang}doc", row["query_fa"], lang) for lang in RERANK_DOC_LANGS]
        arms += [("enq_endoc", row["query_en"], "en"), ("enq_fadoc", row["query_en"], "fa")]
        for name, q, lang in arms:
            scores = client.rerank(
                q, [pairs[p][lang] for p in ids], model=RERANK_ENDPOINT, extra_body=dict(NO_CACHE)
            )
            rec[f"rank_{name}"] = gold_rank(scores)
            rec[f"scores_{name}"] = scores
        return rec

    started = time.monotonic()
    rows, stats = run_units(units, one, k, "query_id")
    scored = score_rerank(rows, len(units))
    scored["run_stats"] = stats
    scored["elapsed_s"] = round(time.monotonic() - started, 2)
    head = header("P-RERANK-FA (OI-868)", RERANK_ENDPOINT, ident, k, caps, mode)
    rc = finish(out, RERANK_ENDPOINT, head, scored, rows)
    n = scored["numbers"]
    print(
        f"VERDICT P-RERANK-FA {scored['verdict']}: "
        + " ".join(f"faq-{x}doc={n[f'ndcg_faq_{x}doc']:.4f}" for x in RERANK_DOC_LANGS)
        + f" en-control={n['ndcg_enq_endoc_control']:.4f} weakest={scored['weakest_cell']}"
        + f" max_in_flight={stats.get('max_in_flight_at_submit')} [{RERANK_ENDPOINT}]",
        flush=True,
    )
    return rc


def cmd_generate(args: argparse.Namespace) -> int:
    from km.common.lang import active
    from km.common.llm import LLMClient, thinking_kwargs

    if "fa" not in active():
        raise SystemExit(
            "P-GENERATE-FA requires fa in [languages].active: the sentence splitter is built from the active set"
        )
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    pack = load_pack()
    ident = identity_or_stop(GENERATE_ENDPOINT)
    k, caps, mode = fanout_k(GENERATE_ENDPOINT)
    if args.limit:
        k = min(k, args.limit)
    print(
        f"fa-probe generate: fan-out k={k} caps={caps} mode={mode} enable_thinking=False",
        flush=True,
    )
    client = LLMClient()
    client.require_ready()
    pairs = pack["pairs"]
    units = pack["generate"][: args.limit] if args.limit else pack["generate"]

    def ask(question: str, src_lang: str, ids: Sequence[str]) -> str:
        sources = "\n".join(f"[{i + 1}] {pairs[p][src_lang]}" for i, p in enumerate(ids))
        return client.generate(
            [
                {"role": "system", "content": COMPOSER_SYSTEM},
                {"role": "user", "content": f"{sources}\n\n{question}"},
            ],
            model=GENERATE_ENDPOINT,
            max_tokens=GENERATE_MAX_TOKENS,
            temperature=0.0,
            extra_body={**NO_CACHE, **thinking_kwargs(False)},
        )

    def one(row: dict[str, Any]) -> dict[str, Any]:
        ids = row["context_pair_ids"]
        rec: dict[str, Any] = {"query_id": row["query_id"]}
        for arm, q, lang in (
            ("fa", row["query_fa"], "fa"),
            ("en_control", row["query_en"], "en"),
            ("fa_q_en_src", row["query_fa"], "en"),
        ):
            answer = ask(q, lang, ids)
            rec[arm] = {**answer_record(answer), "answer": answer}
        return rec

    started = time.monotonic()
    rows, stats = run_units(units, one, k, "query_id")
    scored = score_generate(rows, len(units))
    scored["run_stats"] = stats
    scored["elapsed_s"] = round(time.monotonic() - started, 2)
    scored["active_languages"] = sorted(active())
    head = header("P-GENERATE-FA (OI-868)", GENERATE_ENDPOINT, ident, k, caps, mode)
    head["enable_thinking"] = False
    rc = finish(out, GENERATE_ENDPOINT, head, scored, rows)
    n = scored["numbers"]
    print(
        f"VERDICT P-GENERATE-FA {scored['verdict']}: fa_citation_fail={n['fa_citation_fail']}/{n['n_queries_scored']}"
        f" en_control={n['en_control_citation_fail']}/{n['n_queries_scored']}"
        f" answer_lang_ok={n['fa_answer_language_ok']}/{n['n_queries_scored']}"
        f" max_in_flight={stats.get('max_in_flight_at_submit')} [{GENERATE_ENDPOINT}]",
        flush=True,
    )
    return rc


# ------------------------------------------------------------------------------------------ self-test


def _binom_tail_ge(n: int, k: int, p: float) -> float:
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1))


def self_test(out: Path) -> int:
    """Zero model cost. C3: synthesized known-good outputs PASS and known-bad outputs FAIL the WHOLE verdict rule of
    each probe (R-139-13: plant into outputs, never into model input). C4: the scorers run twice give byte-identical
    verdicts; the 27-of-30 bar's decisiveness by the exact binomial."""
    pack = load_pack()
    pairs = pack["pairs"]
    lines: list[str] = []
    ok_all = True

    def rr_rows(gold_first: bool, fa_broken: bool = False) -> list[dict[str, Any]]:
        rows = []
        for r in pack["rerank"]:
            good = [1.0] + [0.1] * 9
            bad = [0.1] + [0.9] + [0.2] * 8  # the gold ranked second
            rec = {"query_id": r["query_id"]}
            for name in ("faq_fadoc", "faq_endoc", "faq_rudoc", "enq_endoc", "enq_fadoc"):
                s = good if gold_first and not (fa_broken and name.startswith("faq")) else bad
                rec[f"rank_{name}"] = gold_rank(s)
            rows.append(rec)
        return rows

    n_rr = len(pack["rerank"])
    for label, rows, want in (
        ("KNOWN-GOOD all gold first", rr_rows(True), VERDICT_OK),
        (
            "KNOWN-BAD fa cells gold second, en control gold first",
            rr_rows(True, fa_broken=True),
            VERDICT_NOT,
        ),
        ("KNOWN-BAD 29 of 30 scored", rr_rows(True)[:-1], VERDICT_INCOMPLETE),
    ):
        sc = score_rerank(rows, n_rr)
        got = sc["verdict"]
        ok_all &= got == want
        word = "PASS" if got == VERDICT_OK else "FAIL"
        lines.append(
            f"FA-PROBE SELF-TEST P-RERANK {label}: whole rule {word} (verdict={got}, as expected={int(got == want)})"
        )
        failing = sorted(k for k, v in sc["clauses"].items() if not v)
        lines.append(f"FA-PROBE SELF-TEST ATTRIBUTION P-RERANK {label}: failing clauses={failing}")
    # ties go against the gold
    tie = gold_rank([0.5, 0.5, 0.1])
    ok_all &= tie == 2
    lines.append(f"FA-PROBE SELF-TEST P-RERANK tie-against-gold: rank={tie} ok={int(tie == 2)}")

    def cite(sentence: str) -> str:
        """The marker INSIDE the sentence (``... [1].``); a marker after the full stop attaches to the next sentence."""
        return sentence.rstrip(".") + " [1]."

    def gen_rows(kind: str) -> list[dict[str, Any]]:
        rows = []
        for g in pack["generate"]:
            fa_src = pairs[g["context_pair_ids"][0]]["fa"]
            en_src = pairs[g["context_pair_ids"][0]]["en"]
            fa_answer = {
                "good": cite(fa_src),
                "english": cite(en_src),
                "arabic_yeh_kaf": cite(
                    fa_src.replace(chr(0x6CC), chr(0x64A)).replace(chr(0x6A9), chr(0x643))
                ),
                "uncited": f"{fa_src} {pairs[g['context_pair_ids'][1]]['fa']}",
                # the zh M-1 lesson: a splitter that cannot split Persian would let the second sentence ride on the
                # first one's marker (a vacuous pass); this known-bad fails only if the splitter splits Persian
                "second_uncited": f"{cite(fa_src)} {pairs[g['context_pair_ids'][1]]['fa']}",
            }[kind]
            rows.append(
                {
                    "query_id": g["query_id"],
                    "fa": answer_record(fa_answer),
                    "en_control": answer_record(cite(en_src)),
                    "fa_q_en_src": answer_record(cite(fa_src)),
                }
            )
        return rows

    n_g = len(pack["generate"])
    for label, kind, want in (
        ("KNOWN-GOOD fa source sentence cited [1]", "good", VERDICT_OK),
        ("KNOWN-BAD answer in English", "english", VERDICT_NOT),
        ("KNOWN-BAD Arabic yeh/kaf orthography", "arabic_yeh_kaf", VERDICT_NOT),
        ("KNOWN-BAD two fa sentences, no marker", "uncited", VERDICT_NOT),
        (
            "KNOWN-BAD second fa sentence uncited (splitter splits Persian)",
            "second_uncited",
            VERDICT_NOT,
        ),
    ):
        sc = score_generate(gen_rows(kind), n_g)
        got = sc["verdict"]
        ok_all &= got == want
        word = "PASS" if got == VERDICT_OK else "FAIL"
        lines.append(
            f"FA-PROBE SELF-TEST P-GENERATE {label}: whole rule {word} (verdict={got}, as expected={int(got == want)})"
        )
        failing = sorted(k for k, v in sc["clauses"].items() if not v)
        lines.append(
            f"FA-PROBE SELF-TEST ATTRIBUTION P-GENERATE {label}: failing clauses={failing}"
        )

    # C1: differences that must not move a score — Persian vs ASCII digits, NBSP / narrow NBSP / thin space vs space,
    # ZWNJ vs space in the answer body; and the gold's rank under a permutation of the negatives.
    from km.common import fa_fold as ff

    to_ascii = {ord(k): v for k, v in ff.DIGIT_TO_ASCII.items()}
    variants = {
        "ascii_digits": lambda t: t.translate(to_ascii),
        "nbsp": lambda t: t.replace(" ", "\u00a0"),
        "narrow_nbsp": lambda t: t.replace(" ", "\u202f"),
        "thin_space": lambda t: t.replace(" ", "\u2009"),
        "zwnj_as_space": lambda t: t.replace("\u200c", " "),
    }
    base = gen_rows("good")
    base_sc = json.dumps(score_generate(base, n_g)["numbers"], sort_keys=True)
    for vname, fn in variants.items():
        rows_v = []
        for g in pack["generate"]:
            fa_src = pairs[g["context_pair_ids"][0]]["fa"]
            en_src = pairs[g["context_pair_ids"][0]]["en"]
            rows_v.append(
                {
                    "query_id": g["query_id"],
                    "fa": answer_record(fn(cite(fa_src))),
                    "en_control": answer_record(cite(en_src)),
                    "fa_q_en_src": answer_record(cite(fa_src)),
                }
            )
        same = int(json.dumps(score_generate(rows_v, n_g)["numbers"], sort_keys=True) == base_sc)
        ok_all &= bool(same)
        lines.append(
            f"FA-PROBE SELF-TEST C1 P-GENERATE variant {vname}: scores equal to the original={same}"
        )
    perm_same = int(
        all(
            gold_rank(sc) == gold_rank([sc[0], *reversed(sc[1:])])
            for sc in ([0.9, 0.1, 0.95, 0.3], [0.2, 0.1, 0.0], [0.5, 0.5, 0.6])
        )
    )
    ok_all &= bool(perm_same)
    lines.append(
        f"FA-PROBE SELF-TEST C1 P-RERANK gold rank invariant under a permutation of the negatives={perm_same}"
    )
    # C2: the pack audit (counts executed, orthography checked)
    fa_strings = [pairs[pid]["fa"] for pid in pairs if "fa" in pairs[pid]]
    fa_strings += [r["query_fa"] for r in pack["rerank"]] + [
        g["query_fa"] for g in pack["generate"]
    ]
    joined = "".join(fa_strings)
    yk = sum(joined.count(c) for c in ARABIC_YEH_KAF)
    rr_full = all(
        all(lang in pairs[pid] for lang in RERANK_DOC_LANGS)
        for r in pack["rerank"]
        for pid in r["candidate_pair_ids"]
    )
    gold_first = all(
        r["candidate_pair_ids"][0] == r["gold_pair_id"] for r in pack["rerank"]
    ) and all(g["context_pair_ids"][0] == g["gold_pair_id"] for g in pack["generate"])
    audit_ok = (
        yk == 0
        and rr_full
        and gold_first
        and len(pack["rerank"]) == 30
        and len(pack["generate"]) == 30
    )
    ok_all &= audit_ok
    lines.append(
        f"FA-PROBE SELF-TEST C2 PACK AUDIT: fa_pairs={sum(1 for p in pairs.values() if 'fa' in p)} rerank_queries={len(pack['rerank'])}"
        f" generate_queries={len(pack['generate'])} arabic_yeh_kaf={yk} zwnj={joined.count(chr(0x200C))}"
        f" rerank_candidates_in_fa_en_ru={int(rr_full)} gold_first={int(gold_first)} clean={int(audit_ok)}"
    )
    a = json.dumps(score_generate(gen_rows("good"), n_g), sort_keys=True)
    b = json.dumps(score_generate(gen_rows("good"), n_g), sort_keys=True)
    c = json.dumps(score_rerank(rr_rows(True, True), n_rr), sort_keys=True)
    d = json.dumps(score_rerank(rr_rows(True, True), n_rr), sort_keys=True)
    det = int(a == b and c == d)
    ok_all &= bool(det)
    lines.append(f"FA-PROBE SELF-TEST DETERMINISM scorers twice byte-identical={det}")
    for p in (0.97, 0.95, 0.90):
        lines.append(
            f"FA-PROBE SELF-TEST DECISIVENESS answer_language bar 27/30: P(pass | per-answer ok rate {p})="
            f"{_binom_tail_ge(30, 27, p):.3f}"
        )
    for p in (0.80, 0.75):
        lines.append(
            f"FA-PROBE SELF-TEST DECISIVENESS answer_language bar 27/30: P(fail | per-answer ok rate {p})="
            f"{1 - _binom_tail_ge(30, 27, p):.3f}"
        )
    lines.append(f"FA-PROBE SELF-TEST VERDICT: {'PASS' if ok_all else 'FAIL'}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "self-test.out").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if ok_all else 1


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("self-test", "rerank", "generate"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        if name != "self-test":
            p.add_argument(
                "--limit",
                type=int,
                default=0,
                help="rehearsal: the first N units only (never a reading)",
            )
    args = ap.parse_args(argv)
    if args.cmd == "self-test":
        return self_test(Path(args.out))
    return cmd_rerank(args) if args.cmd == "rerank" else cmd_generate(args)


if __name__ == "__main__":
    sys.exit(main())
