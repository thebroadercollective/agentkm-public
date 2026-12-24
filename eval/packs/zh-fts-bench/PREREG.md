# PRE-REGISTRATION — zh FTS bench (E9 B1, leg 2)

**Written and committed BEFORE the runner was written and BEFORE any number was read.**
Session 65, 2026-09-02. Plan: `docs/plans/evolution-2/e9-b1-task-plan.md` Task 7.
Instrument: `eval/tools/zh_fts_bench.py`. Pack: this directory (`passages.jsonl`,
`queries.jsonl`, `README.md`).

## 1. What is being measured

Whether the E9 B1 zh FTS plane — migration `0040`'s `km.han_bigrams` trigger branch at index
time plus `km.retrieval.hybrid.fts_arm`'s Han-keyed bigram leg at query time — retrieves
Chinese technical passages for **sub-run** queries: query strings that are 2–8 characters and
are NOT whole passages, i.e. exactly the case a whitespace/stemmer FTS plane cannot serve for a
script with no word delimiters.

The **FTS arm ALONE** is measured. No dense arm, no reranker, no fusion, no model endpoint of
any kind is involved; the bench is deterministic and repeatable at a fixed pack + fixed schema.

## 2. Corpus and queries (frozen)

- 200 synthetic Simplified-Chinese technical passages, 80–300 characters each, 8 topics ×
  25 (`chiller`, `pump`, `valve`, `heat_exchanger`, `fan_ahu`, `compressor`,
  `piping_insulation`, `control_instrumentation`), engineering register (equipment, GB/T
  standard numbers, model codes, temperatures, pressures, tolerances). Every passage text is
  unique. Near-topic distractors are deliberate: passages that discuss the same equipment
  without carrying the query term, and passages carrying a *different* compound that shares
  bigrams with the query term (e.g. `冷水机组` vs `制冷机组`, `冷凝水` vs `冷凝器`).
- 40 queries: 30 `sub-run` (2–6 characters here; the pack floor is 2–8), 5 `designator`
  (GB/T numbers and model codes, pure ASCII), 5 `quoted-phrase` (a Han phrase inside ASCII
  double quotes, which `websearch_to_tsquery` turns into `<->` phrase semantics).
- Mean relevant passages per query: 3.15 (min 1, max 8) — every relevant set is well below the
  cut-off k = 20, so recall is not capped by k.

**Relevance rule (the labelling I applied, stated so it can be checked):** a passage is
relevant to a query iff the query string — quotes stripped for the `quoted-phrase` kind —
occurs as an **exact substring** of the passage text. Passages on the same topic that do not
carry the term are NOT relevant and are expected to appear as false positives when the
bigram bag happens to be satisfied; that is the known precision cost (R-8), reported not gated.

The pack is FROZEN at the commit that adds this file. If the runner produces a FAIL, the FAIL
is the verdict: the bench is not edited, re-labelled, or re-drawn to obtain a PASS.

## 3. Metrics (defined before execution)

For each query, the runner takes the top **k = 20** of the FTS arm
(`retrieval.fts_top_k = 20`), with the pack's passages loaded as active `zh` chunks in
`km_test` through the real trigger:

- `recall@20 = |relevant ∩ top20| / |relevant|`, averaged over the queries of a kind
  (macro-average, each query weighted equally).
- `precision@20 = |relevant ∩ top20| / |top20 actually returned|`, macro-averaged; a query
  that returns nothing scores 0.

## 4. Pre-registered criterion

| # | criterion | bar | disposition |
|---|---|---|---|
| 1 | `recall@20` on the **sub-run** kind | **≥ 0.60** | **PASS/FAIL — the leg-2 verdict** |
| 2 | `precision@20` (all kinds, and per kind) | none | reported only (R-8 is a known cost) |
| 3 | `recall@20` on `designator` and `quoted-phrase` | none | reported only |
| 4 | per-chunk INSERT-through-trigger wall time (m-5) | none | informational; expectation ≤ 400 ms per chunk, reported as `max` and `p95` over the 200 inserts |

Criterion 4 exists because `km.han_bigrams` is quadratic in the length of a Han run (measured
238 ms per 10k Han chars, 2.2 s per 30k in the Task-1 plan note); the chunk stage runs the
insert inside one transaction, so the per-chunk cost is the number that matters. The bench's
passages are short (80–300 chars), so this reading is a floor, not a hard-cap probe: it
demonstrates the timing line exists and is recorded, and a regression against it would be
visible. No gate.

**The RU/EN precision clause is NOT measured here.** It is discharged by T-1's byte-identity
assertion over the 108 frozen RU/EN gold queries (`tests/unit/retrieval/test_fts_sql_identity.py`):
for a Han-free query the assembled SQL is byte-identical to the pre-B1 statement, so RU/EN
retrieval cannot have moved. An assertion, not a hope.

## 5. Verdict line (exact form the runner prints)

```
LEG2 recall@20(sub-run) = 0.xx (target ≥ 0.60) · precision@20 = 0.xx · PASS|FAIL
LEG2 trigger p95 = N ms over 200 inserts
```

## 6. Execution conditions

- Database: `km_test` ONLY. The runner refuses any DSN whose path is not `/km_test`.
- The 200 passages are inserted as one document + 200 active, retrievable `zh` chunks inside
  ONE transaction that is **rolled back** at the end: the bench leaves no rows behind.
- Migration `0040` must be applied to `km_test` (Task 1) and `fts_arm`'s zh leg must be in
  place (Task 2). Running against a schema without them is not a FAIL of this criterion — it is
  a bench that could not run, and the runner says so.
- Output: `eval/reports/session-65/e9-b1/leg2-zh-fts-bench.json` plus the verdict lines.
