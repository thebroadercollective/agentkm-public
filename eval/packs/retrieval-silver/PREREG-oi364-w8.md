# PREREG — OI-364 W8-2 A/B: `(arm_weight_fts × FTS candidate depth)` under the OR relaxation

**Status: PINNED BY ITS OWN COMMIT.** This file is written and committed ALONE, before the sweep
runs. `eval/tools/oi364_w8_ab.py` records that commit's hash and committer date in `report.json`
and REFUSES to run unless its own `started_utc` is strictly later (the E6 `registered_utc`
pattern; MINOR-12 of the step-4 plan). No tag.

**Governing texts:** `docs/plans/wave-8/w8-2-retrieval-window-plan.md` §6.2b (the sitting ruling
that scheduled this A/B), `docs/plans/wave-8/w8-2-step4-fix-loop-plan.md` §2 lane E (what it
builds and what it may read), W8-0 owner ruling row OI-364 (`docs/plans/open-items.md:408`,
D-IMPL-279).

> **EVERY NUMBER THIS INSTRUMENT PRODUCES IS REPORT-ONLY** (charter decision 1, D-IMPL-278
> decision 1). It carries **no bar, no PASS/FAIL, no `km.strata_gates` row and no threshold**. Its
> only output with consequence is a RECOMMENDATION paragraph put to the owner as **act 9**; the
> adoption (a re-pin of `retrieval.arm_weight_fts` and/or `retrieval.fts_top_k`) is the owner's
> act, never this file's and never the tool's. The tool changes nothing under `src/km/`.

---

## 1. The question

OI-364: `websearch_to_tsquery`'s AND semantics returns **zero** lexical candidates on most
queries of this corpus (session 81: 63 of the 94-query OI-341 pack — every `ru-en` query and 18
of 20 `en-ru`), so "hybrid" retrieval runs dense-dominant. Session 81 measured the obvious
remedy — the OR relaxation at the incumbent weight (`arm_weight_fts = 1.0`) and the incumbent
depth (`fts_top_k = 100`) — and the result was **NOT RECOMMENDED**: the zero-candidate hole
closed 63 → 0, and fused-before-rerank recall@10 fell `0.7761 → 0.6200`, breaching the 0.02
tolerance in every `pair` (`eval/reports/session-81/oi341/fts-ab/fts-ab-run-record.md`).

That is ONE point of a two-dimensional space. A flooded 100-candidate OR arm entering RRF at
**full weight** re-ranks every dense candidate; the same arm at a quarter weight, or truncated to
20 candidates, may close part of the hole without displacing the dense ranking. **This A/B
measures that space.** It does not propose a value: it reports each cell and applies a
pre-registered recommendation rule.

## 2. The grid (pre-registered, closed)

| axis | values | why these |
|---|---|---|
| `arm_weight_fts` (the RRF weight the lexical arm enters at) | **0.25, 0.5, 1.0** | 1.0 is today's pin and session 81's measured point; 0.5 and 0.25 are the two halvings — the only two values of a weight ladder that can be read on a 94-query pack (§7 power) |
| FTS candidate depth (the `LIMIT` of the lexical arm) | **20, 50, 100** | 100 is today's `retrieval.fts_top_k` and session 81's point; 50 and 20 are the two truncations that reduce an OR arm's displacement pressure without emptying it |

**9 arm-B cells** (`b_w{weight}_d{depth}`), **plus the reference cell**:

| cell | lexical arm | depth | weight |
|---|---|---|---|
| `arm_a` (**REFERENCE — today's stack**) | `km.retrieval.hybrid.build_fts_sql`, imported verbatim (AND form) | `retrieval.fts_top_k` = 100 | `retrieval.arm_weight_fts` = 1.0 |
| `b_w0.25_d20` … `b_w1.0_d100` | the pinned OR relaxation | 20 / 50 / 100 | 0.25 / 0.5 / 1.0 |

`b_w1.0_d100` is, by construction, session 81's arm B; it is the built-in continuity check and
its pack readings are expected to reproduce `fts-ab.json` (any difference is a substrate or
harness difference and is reported as such, never silently).

**Everything else is held fixed at the stack's own configuration** and is recorded in
`report.json` under `config_pin`: `dense_top_k_text = 100`, `dense_top_k_visual = 50`,
`rrf_k = 60`, `arm_weight_dense_text = 1.0`, `arm_weight_dense_visual = 1.0`,
`hnsw_ef_search = 120`. The two dense arms are retrieved **ONCE per query** and reused byte-for-byte
across all ten cells, so the ONLY variable in the grid is the lexical arm and its weight.

## 3. The pinned arm-B transformation — IMPORTED, never re-implemented

Arm B is `eval/tools/oi341_fts_ab.arm_b_sql` + `eval/tools/oi341_fts_ab.relax_tsquery`, imported.
`arm_b_sql` is built by asserted substitution on the IMPORTED `build_fts_sql` output, so the
eligibility predicate, `numnode`, `ts_rank_cd`, the union/`max(score)` fold and the `LIMIT`
are identical to arm A by construction; a change of shape in `hybrid.py` raises instead of
silently measuring something else. `relax_tsquery` (PREREG-oi341 §3 rule 7, unchanged here):

1. remove every negated operand — `!'lexeme'` with any trailing `<->`/`<N>` phrase continuation,
   and the parenthesised `!( 'a' <-> 'b' )` form;
2. tidy the `&` left dangling by the removal;
3. replace the remaining `&` with `|`; phrase operators `<->` / `<N>` are NEVER touched.

A bare `replace('&','|')` is REFUSED (a negated operand under OR matches everything that lacks
the word). `n_negations_stripped` is reported **per leg, never summed** (the EN and RU legs strip
the same term, so a sum reads one negation as two).

The marker predicate `AND NOT c.graphic_dropped` is attached to BOTH arms' statements
(OI-323 / D-IMPL-272: every tally carries it), by the same `_marker_guard` session 81 used.

**Depth is applied as the SQL `LIMIT`**, not as a Python truncation of a depth-100 list: the
cell must be the statement the stack would run.

## 4. The three sets, and the scorer of each

### (a) The 94-query OI-341 pack with its SESSION-81 pool labels — the recall/precision set

* queries: `eval/real/gold/retrieval/queries.jsonl` (94 rows, `pair` ∈ {en-en, en-ru, ru-en,
  ru-ru, visual});
* labels: `eval/silver/retrieval-oi341/silver/silver-final.jsonl`
  (sha256 `f5cb8297664853e91906ea4cd83d1f9883315c8587b93ad3189fcdcb9337952a`, the committed
  `silver-final.sha256`), relevance = **silver grade ≥ 2** (PREREG-oi341 rule 1);
* ranking read: **fused-BEFORE-rerank top-10**, `km.retrieval.fuse.rrf_fuse` imported, at the
  cell's `arm_weight_fts` and the stack's own `rrf_k` (PREREG-oi341 rule 6 — an arm-level number
  may never carry this verdict; arm-level and fused numbers move in opposite directions here);
* scorers: pooled `recall@10` (denominator = the query's relevant set; a query with no relevant
  judgment is EXCLUDED), `precision@10` with the **constant denominator 10** (a short candidate
  list is a real precision cost of that cell, not perfect precision), `unjudged@10` (§5), the
  lexical arm's zero-candidate rate. Macro means, overall and per `pair`.

**This set is legal here and ONLY here.** It runs BEFORE the step-5 re-pool. Its numbers are
**NOT comparable with surge run 2 or with any post-re-pool OI-341 run** (different pool,
PREREG-oi341 refusal 8) — every table in `report.md` says so on its own line.

⚠ `pair` is the gold set's own axis (query language × intended answering-document language), NOT
a measured cross-language reading: session 81 found 43 of the 244 non-visual relevant judgments
sitting off their pair's nominal answering language. A per-pair drop is not evidence about
cross-language retrieval.

### (b) The surge set — the evidence-reachability set, REPORT-ONLY

* items: `eval/real/gold/surge/items.jsonl`, pack `1.0.0-full` (992 items; 842 answerable with
  authored evidence, 150 unanswerable with none);
* query = the item's `question`, normalised by `km.retrieval.qlang.normalize_query` (what the
  stack itself feeds the arms);
* ranking read: **fused-BEFORE-rerank top-12** — 12 because `retrieval.rerank_keep_top = 12` is
  the pool the composer can ever see; a chunk below fused rank 12 cannot reach an answer even in
  principle;
* scorers, over the **842 answerable items** (the 150 unanswerable carry no evidence and are
  excluded from both readings, counted separately):
  * `evidence_doc_in_top12` — ANY evidence document of the item appears as the `documents.sha256`
    of a fused top-12 chunk. An evidence span's `alternate_doc_sha256` (the pack's measured
    byte-identical twins, E10 finding 3) counts, mirroring `citecheck`'s twin rule at DOCUMENT
    level, and twin credits are sub-counted;
  * `evidence_doc_in_top12_all` — the same for EVERY evidence document of a multi-doc item;
  * `span_in_top12` — a fused top-12 chunk whose `[char_start, char_end)` in the canonical frame
    OVERLAPS an authored evidence span **of the same document**; for the 42 `frame = "chunk"`
    (visual) evidence rows the reading is `chunk_id` membership in the fused top-12.
    ⚠ **Twin credit is NOT extended to the span reading**: the authored offsets index the
    evidence document, not its twin, so a twin's span reading would be measured in the wrong
    frame. Doc-level twin credit and span-level non-credit are both stated in the report.
  * `span_in_top12_all` — every evidence span of the item.
  * broken out per item `language` (en 700 / ru 199 / es 50 / de 43) and per `evidence_strata`
    (`same_language` 521 / `other_language` 234 / `both` 87), plus the lexical arm's
    zero-candidate rate on the same axes.

**No bar, no tolerance and no verdict is attached to any surge number** (charter decision 1). It
is the breadth reading the recommendation paragraph must nevertheless quote, because the 94-query
pack is 94 queries of two languages and the corpus the system serves is four.

### (c) The negated subset — the OR relaxation's exclusion cost

The relaxation DROPS negated operands, so arm B stops honouring an exclusion the user expressed.
The subset is **re-derived by this committed regex** (NFC-normalised, case-insensitive, Unicode):

```
(?<![\w-])(?:not|never|without|no|non|neither|nor)(?![\w-])
|(?<![\w-])(?:не|нет|без|ни)(?![\w-])
|(?<![\w-])(?:nicht|kein[a-zäöüß]*|ohne)(?![\w-])
|(?<![\w-])(?:no|sin|ni|nunca|tampoco)(?![\w-])
|\B-"
```

(en / ru / de / es negation tokens, plus the `-"phrase"` websearch exclusion syntax.)

Applied to `items.jsonl` it selects exactly the **11** surge questions the step-4 plan names:
`surge-0091, surge-0144, surge-0279, surge-0322, surge-0398, surge-0406, surge-0590, surge-0752,
surge-0790, surge-0875, surge-0935`. Applied to the 94-query pack it selects **2**:
`ret-0065, ret-0098`. **M = 13.** The tool re-derives both lists at run time and REFUSES if the
surge list is not those 11 (a pack or regex change must be seen, not absorbed).

Reported per query: `n_negations_stripped` per leg, the cell readings of §4(a)/(b) for that
query, and — stated up front because it is the likely reading — **a natural-language negation is
not a tsquery negation**: `websearch_to_tsquery` mints `!` only from the `-term` / `-"phrase"`
syntax, so a question containing "without" or "не" strips NOTHING and arm B's honest exclusion
cost on THIS corpus may be exactly zero. Session 81 measured `n_negations_stripped = 0` across
all 94 pack queries. If that reproduces, the finding to record is that **neither arm honours a
natural-language exclusion**, and the relaxation's precision cost must be read from
`precision@10`, not from this subset.

## 5. How the session-81 pool was constructed, and why `unjudged@10` is reported (MAJOR-7)

**Read `eval/silver/retrieval-oi341/pool/pool-manifest.json` with every number below.**

The label set is a POOL, built by `eval/tools/oi341_pool_build.py` on 2026-09-11 (seed 81, 98
queries, pool sha256 `4837021f93f5d9c38af0e354eb9b7bd8313d9586584fee32095d77093f4f5a9f`) against
`km` at substrate fingerprint `{documents 671, doc_regions 136, eligible_chunks 21805}`. Per
query the pool is the UNION of the **top-10 of each of these sources** (`pool_depths` is 10 for
every arm — NOT the arms' full depth):

| source | depth pooled | note |
|---|---:|---|
| `dense_text` | 10 (of 100 retrieved) | truncated on all 98 queries |
| `dense_visual` | 10 (of 50) | truncated on all 98 |
| `fts_and` (today's arm) | 10 (of 100) | truncated on 0 — the arm rarely returns 10 |
| `fts_or_relaxed` (the OI-364 arm) | 10 (of 100) | truncated on all 98 |
| `fused_a` (fused top-10, arm A) | 10 | |
| `fused_b` (fused top-10, arm B **at weight 1.0, depth 100**) | 10 | |
| `subject_seed` | 1 | ≥ 1 anchor per query |
| random negatives, same document | 5 | grader calibration |
| random negatives, corpus-wide | 5 | grader calibration |

Pool sizes: min 29, max 49, mean 39.3; marker rows in pool 0. Everything pooled was graded by
the Fable-silver lanes; the frozen result is `silver-final.jsonl`: **3,746 graded `(qid, chunk_id)` rows over 98 queries**, of
which **3,581 rows on the 94 shipped queries**, **278** of them relevant at grade ≥ 2; every one of
the 94 queries has at least one relevant judgment (2,523 distinct chunks are graded overall).

**The bias this creates for THIS sweep, stated plainly.** Pooled recall's denominator is
"relevant chunks that SOME pooled source ranked in its first 10". A relevant chunk no source put
in a top-10 is invisible and can never count as a miss — recall is biased UPWARD for every cell.
Worse for a grid: the pool was built from exactly TWO fused rankings (arm A, and arm B at weight
1.0 / depth 100). **A new cell — say `b_w0.25_d50` — can rank into its fused top-10 a chunk that
no pooled source ranked in a top-10.** That chunk carries no label, and the pooled convention
scores an unlabelled candidate as NOT relevant. So the pool systematically **understates** any
cell that differs from the two pooled fusions, and the recommendation rule (a one-sided "does not
fall by more than 0.02") is biased toward **NO-ADOPT**.

The mitigation is not a correction — it is DISCLOSURE. For every cell the sweep reports

* **`unjudged@10`** — the mean fraction of the fused top-10 that carries NO silver label for that
  query (`judged` = every `(qid, chunk_id)` row of `silver-final.jsonl`, at any grade),
* `unjudged@10` for `arm_a` and for `b_w1.0_d100` as the two calibration points (the pooled
  fusions; their unjudged rate is the floor the pooling itself leaves),
* the per-cell count of queries whose recall differs from arm A's **and** whose top-10 carries at
  least one unjudged candidate.

**A cell whose `unjudged@10` materially exceeds the two pooled cells' may not be read as "worse
retrieval"** — it may be un-judged retrieval. The recommendation paragraph must say which of the
two it is reading, per cell, and an ADOPT recommendation on a cell with an elevated unjudged rate
is refused in favour of "re-pool first" (§6, condition 0).

## 6. The recommendation rule (pre-registered, carried from session 81)

Read on the **94-query pack** only; the surge set is report-only context.

> **Cell C is RECOMMENDED FOR ADOPTION iff, over the 94 queries:**
> **(0)** `unjudged@10(C) − max(unjudged@10(arm_a), unjudged@10(b_w1.0_d100))` ≤ **0.05**
>   (the MAJOR-7 disclosure condition: a cell whose top-10 the frozen pool cannot judge is sent
>   to a re-pool, not adopted);
> **(i)** its lexical-arm zero-candidate rate is **strictly lower** than `arm_a`'s;
> **(ii)** its **fused-before-rerank recall@10 does not fall by more than 0.02** below `arm_a`'s;
> **(iii)** its **precision@10 does not fall by more than 0.05** below `arm_a`'s.

Conditions (i)–(iii) are session 81's rule verbatim, re-based on the arm-A reference cell;
(0) is new and is MAJOR-7's fold. Two readings of (ii)/(iii) are published and BOTH must hold for
a recommendation:

* **primary — OVERALL** (the step-4 plan's wording): the macro mean over all 94 queries;
* **secondary — PER `pair`** (session 81's wording): no `pair` breaches the tolerance.

Both are printed per cell with their values; a cell passing one and failing the other is reported
as such and is NOT recommended. Differences are rounded to 12 decimals before comparison (an IEEE
754 artefact must not flip a reading; the per-pair standard error on this pack is ≈ 0.06, so the
guard cannot mask anything real).

**If more than one cell qualifies**, the recommendation names the one with the LOWEST
zero-candidate rate, ties broken by the higher recall@10, then by the lower depth (the cheaper
statement). **If none qualifies, the recommendation is NO-ADOPT** with the readings that decide
it. **The recommendation is not the act**: adoption is owner act 9, and an adopted cell then
enters the fix loop as an ordinary fix (D-IMPL-191 offline effect evidence, deploy, paired
re-run) — never as a direct re-pin.

**Timing refusal (§6.2b):** no verdict by freeze time ⇒ NO-ADOPT by default and OI-364
re-dispositions to W8-6. An adoption AFTER the freeze may never happen.

## 7. Construct validity (a)–(d) — the standing rule, per reading

This instrument is report-only and gates nothing, so no bar is pinned. The rule is answered
anyway because the recommendation rule reads three numbers as if they were criteria.

**`fused-before-rerank recall@10` (the rule's (ii)).**
(a) moves with: whether relevant chunks are in the fused top-10 — i.e. the arms' rankings and the
RRF weights, which is exactly the thing under test.
(b) also moves with: the POOL (§5 — the dominant confound here, disclosed by `unjudged@10`), the
embedder serve (held fixed: one dense retrieval per query, reused across cells), the corpus
substrate (asserted equal to session 81's freeze fingerprint), and the query set's own
composition (43/244 off-pair judgments).
(c) ceiling/floor under the arms' real emissions: the ceiling is the pooled fraction of relevant
chunks any cell can reach at rank ≤ 10; the floor for a cell is 0. Both are computed BY THE TOOL
from the frozen labels (`recall_ceiling_at_10` per cell = recall of the UNION of all ten cells'
top-10s), never assumed.
(d) separation: session 81 showed this number separating a known-worse configuration (arm B at
full weight, 0.7761 → 0.6200) from the incumbent while the ARM-level number moved the other way —
which is the demonstration that the fused reading, and only the fused reading, may carry it.

**`zero-candidate rate` (the rule's (i)).** (a) the AND/OR semantics of the tsquery. (b) query
length and stopword density; nothing else — it is a deterministic property of the statement and
the corpus. (c) floor 0 (arm B returns the `LIMIT` on every query measured), ceiling 1.
(d) session 81: 0.6702 → 0.0000 on the same pack. It is a clean instrument and it is the one
OI-364 filed.

**`precision@10` (the rule's (iii)).** (a) how many of the top-10 are relevant. (b) the SAME pool
bias, one-sidedly: an unjudged candidate is scored irrelevant, so precision is biased DOWN for
non-pooled cells by construction — a bigger effect on precision than on recall. This is why the
tolerance is loose (0.05) and why (iii) is a guard, not a selector; `unjudged@10` is printed
beside it in every table. (c) floor 0, ceiling `min(1, n_relevant/10)` — computed per query by
the tool. (d) session 81 separated nothing on it (−0.0138 arm-level, −0.0330 fused): it did not
decide that verdict and it is not expected to decide this one.

**The surge readings** (`evidence_doc_in_top12`, `span_in_top12`) are DIAGNOSTIC. (a) whether the
authored evidence is reachable at all. (b) also moved by pack authorship (multi-doc items,
twins), by chunking, and by the 12-cut itself. (c) the ceiling is the fraction of items whose
evidence chunk exists and is retrieval-eligible at all — computed by the tool as the union over
all ten cells. (d) no known-better/known-worse pair exists for them on this corpus. **Therefore
they carry no condition in §6 and are labelled report-only wherever they appear** — a diagnostic
is not a gate (D-IMPL-278 decision 1).

**Power.** 94 queries, macro means: the per-`pair` standard error is ≈ 0.06 (session 81 §1.4), so
a per-pair difference below ~0.12 is not resolvable and the per-pair reading is a BREACH DETECTOR
(session 81's drops were 0.06–0.28), never a ranking. Overall, 94 queries resolve a difference of
roughly 0.04–0.05. **A 0.02 tolerance is therefore INSIDE the noise**: condition (ii) can only
fail loudly, and "passes (ii)" means "no large drop was detected", never "recall is equal".
Said in the report beside every reading.

## 8. Refusals (mechanised in the tool, not prose)

1. **DSN**: the tool REFUSES any DSN naming `km` and asserts `current_database()` — reads run on
   `km_surge` (a clone), bounded per OI-201 (`SET TRANSACTION READ ONLY`,
   `SET LOCAL statement_timeout = '30s'`, `work_mem = '32MB'`, every statement `LIMIT`-bounded).
2. **PREREG precedence**: `started_utc` must be strictly later than this file's commit committer
   date, which the tool reads with `git log -1 --format=%cI -- <this file>` and records with the
   commit hash. Otherwise exit 5.
3. **Cache busting**: the gateway client is `_NoCacheLLM` and the wrapper type is ASSERTED before
   any call (OI-57).
4. **Substrate**: the run's fingerprint (`documents`, `doc_regions`, `eligible_chunks`) is
   recorded and compared with the pool manifest's freeze fingerprint; a difference does not stop
   the run but is printed as a LOUD banner on `report.md` (the pack labels would be measured on a
   different substrate).
5. **Label integrity**: `silver-final.jsonl` is hashed at run time and compared with the committed
   `silver-final.sha256`; a mismatch exits 5.
6. **Negated subset**: the re-derived surge list must equal the 11 ids of §4(c); otherwise exit 5.
7. **Arm mirroring**: `arm_b_sql`'s own assertion (every tsquery leg substituted) is inherited;
   the marker predicate attachment asserts too.
8. **No writes, anywhere**: no `km.strata_gates` row, no `km.config` change, no file under
   `src/km/` touched by this lane. The model plane is used ONLY for query embeddings, fanned out
   to the dispatcher's per-engine width (OI-390), never a serial loop over the 1,086 queries.

## 9. Outputs

`eval/reports/session-85/oi364/`:

* `report.json` — the PREREG commit hash + committer date, `started_utc`/`finished_utc`, the
  config pin, the substrate fingerprint, the label sha, the grid, every per-cell aggregate on all
  three sets, the rule evaluation per cell and the recommendation record;
* `report.md` — the tables (pack per cell and per `pair`; surge per cell, per language and per
  `evidence_strata`; the negated subset per query) and the **RECOMMENDATION paragraph for owner
  act 9**;
* `per-query.jsonl` — one row per (set, query): the arms' sizes, `n_negations_stripped` per leg,
  and per cell the fused top-10/top-12 ids with that cell's readings.

## 10. What this PREREG does NOT authorise

No change to `src/km/retrieval` (arm B lives in `eval/tools/`). No `tau`, `rerank_keep_top`,
embedder, reranker or HNSW change. No re-pool and no re-label (the re-pool is step 5). No pin of
`arm_weight_fts` or `fts_top_k`. No edit to `PREREG-oi341.md`, to `PREREG-w8-surge.md` (pinned)
or to any rubric. No reading of production `km`.

## 11. Errata (BY CITATION, after the run — Fable review of 2026-09-13)

This PREREG is pinned by its own commit (`a2b6025c`, committer date `2026-09-13T17:52:35+00:00`).
It is therefore **never edited**; it is corrected the way the addendum corrects Design — by
citation, in this appended section. Neither erratum changes a condition, a tolerance, the grid,
the verdict rule or the recommendation.

**E1 — §4(b), the surge cut's rationale is wrong about the stack (Fable MAJOR-1).** §4(b) reads
"fused-BEFORE-rerank top-12 — 12 because `retrieval.rerank_keep_top = 12` is the pool the composer
can ever see; a chunk below fused rank 12 cannot reach an answer even in principle." That premise
is false: `src/km/retrieval/hybrid.py` takes `rerank_pool = fused[: retrieval.fused_top_k]`
(**50** in `km.toml`), the reranker re-orders those 50, and `rerank_keep_top` / `tau` cut only
afterwards. A chunk at fused rank 13–50 therefore reaches an answer whenever the reranker lifts
it. **Consequence:** the 12-cut is a reading of POSITION IN THE RRF HEAD, not of reachability.
The §4(b) columns keep their definition and are relabelled "RRF head (rank ≤ `rerank_keep_top`,
before rerank)", and the tool adds a SECOND, labelled column at k = `retrieval.fused_top_k`
(read from config at run time, recorded in `config_pin`) — "pre-rerank reachability ceiling".
The added column is disclosed as POST-REGISTRATION, carries no condition and, like every §4(b)
number, is report-only (charter decision 1). Neither column sees the page route
(`router.py` / `synth_select.py`), which is stated in `report.md` §4.

**E2 — §6 and §7, the per-`pair` standard error was CITED, not computed (Fable MAJOR-2).** §7
("the per-`pair` standard error is ≈ 0.06 (session 81 §1.4)") and the §6 rounding note lean on a
figure that **no session-81 record carries** — `eval/reports/session-81/oi341/` and
`PREREG-oi341.md` contain no pair-level standard error. The citation is WITHDRAWN. The tool now
computes the paired standard error from its own per-query rows
(`sd(recall@10(arm_a) − recall@10(cell)) / sqrt(n)`, overall and per `pair`; function
`paired_se`), prints it in `report.md` §1 and §2 and beside every `pair` breach in the
recommendation paragraph, in place of the withdrawn figure. The construct-validity rule (c)
requires exactly this: computed from the frozen rows by a committed script, never assumed. The
0.02 / 0.05 tolerances and the rounding guard are UNCHANGED.

**E3 — §5 and §7(c), two promised outputs were not produced (Fable MINOR-1).** §5's column is
"queries whose recall differs from arm A's **and** whose top-10 carries at least one unjudged
candidate"; the tool reported the unconditioned count. Both are now printed, each under its own
name. §7(c)'s precision ceiling `min(1, n_relevant/10)` was not computed; it is now computed per
query and reported as `precision_ceiling_at_10` in §1.
