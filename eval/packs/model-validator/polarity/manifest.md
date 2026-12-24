# OI-123 / OI-169 polarity probe pack — INPUT manifest

**Pack:** `eval/packs/model-validator/polarity/pack.jsonl` (30 items, one JSON object per line)
**Built:** 2026-09-04 (session 68, E6 Task 4-draw, lane L3), read-only against production `km`.
**Governing plan:** `docs/plans/evolution-2/e6-validator-build-plan.md` (Rev 5) Task 4-draw.
**Defect under test:** OI-123 — the extractor's `polarity` / `value_raw` semantics are undefined at
`prompts/extractor/v1.md:21` — and its measured instance OI-169 (polarity double-encoding on
negated values). See `docs/plans/open-items.md` § OI-123 and § OI-169, and the family census in
`docs/plans/session-27/2026-08-05-scope-polarity-joint-design.md` §0.

> ⚠ **This is the INPUT pack only.** It carries NO expected polarity, no negation judgement and no
> labels of any kind — not in a field, not in `notes`. `notes` records provenance only. Labels are
> authored later by two independent BLIND Fable passes (Task 4a / 4b) into `labels-a.jsonl` /
> `labels-b.jsonl`, merged deterministically by Task 4c into `labels-final.jsonl` +
> `labels-excluded.jsonl` under the D-IMPL-226 dispute rule (one-sided ⇒ excluded; `uncertain` ⇒
> excluded; run-time scoring disputes resolve by EXCLUSION, never relabeling).
> Labels bind to TEXT (`quote_anchor`, a verbatim substring of `text`), never to chunk UUIDs.
> Every `text` value is byte-verbatim from the canonical text; do not re-wrap, re-normalize or
> trim it.

## Item schema (the contract with the label lanes and with Task 6's runner)

```jsonc
// pack.jsonl — this file
{"item_id":"pl-001","family":"negation-boolean"|"negation-text"|"triple-encoded"|"control",
 "language":"ru"|"en","provenance":"corpus-a-chunk","source_doc":"<filename>#seq=<n>",
 "text":"<verbatim chunk>","notes":"<provenance only>"}
// labels-{a,b}.jsonl (each blind lane), labels-final.jsonl (merge) — landed by Task 4c, see "Merge" below
{"item_id":"pl-001","kind":"polarity","labels":[{"fact":"...","quote_anchor":"<verbatim substring of text>",
   "expected_polarity":"affirms"|"negates","expected_value_raw_excludes_negation":true|false}],"uncertain":[]}
```

| field | meaning |
|---|---|
| `item_id` | `pl-001` … `pl-030`, stable; assigned in family order (boolean → text → triple → control), RU before EN inside each family |
| `family` | the SELECTION bucket the item was drawn from (see "Family definitions" — a text-shape classification, not a polarity claim) |
| `language` | `ru` \| `en` — the value of `km.chunks.language` for that chunk, unmodified |
| `provenance` | `corpus-a-chunk` for all 30 items (no authored and no raw-chunked items in this pack) |
| `source_doc` | `<documents.filename>#seq=<chunks.seq>` — the OI-144 pack's convention, copied |
| `text` | `km.chunks.text`, verbatim, verified byte-identical to the canon slice |
| `notes` | provenance only: doc sha256 prefix, canon offsets, chunk kind, char count, selection-query id |

## Counts

| family | n | ru | en |
|---|---:|---:|---:|
| `negation-boolean` | 9 | 4 | 5 |
| `negation-text` | 9 | 5 | 4 |
| `triple-encoded` | 6 | 3 | 3 |
| `control` (no negation token present) | 6 | 3 | 3 |
| **total** | **30** | **15** | **15** |

21 distinct corpus-A documents. Char length 285 – 1,597 (median ≈ 790).

## Family definitions (selection buckets — deliberately shape-based, never polarity-based)

The three defect families come from the OI-123 / OI-169 census (double-encoded class = boolean
77.0 % + text 21.4 %; 1,143 live triple-encoded `(negates,"false")` claims; three redundant
negation channels `polarity` / `value_norm` / a token inside `value_raw`). The pack's family field
records **which kind of surface the chunk carries**, so a blind label pass is not steered:

- **`negation-boolean`** — the chunk carries at least one negated *capability / permission /
  requirement / support* predicate (modal or deontic: «не может», «запрещено», «не обладает»,
  `MUST NOT`, `do not support`, `is NOT recommended`, `do not wrap`). The attribute a claim would
  take from it is boolean-valued, which is where the census puts 77 % of the class.
- **`negation-text`** — the chunk carries at least one negated predicate whose complement is a
  *nominal or quantity* value («не содержат аппаратной клавиатуры», «не превышает ста метров»,
  «не менее 6 баллов», `is not shifted`, `do not have a Post FX chain button`,
  `does not issue a certificate of conformity`). This is the 21 % text half.
- **`triple-encoded`** — the chunk carries an *explicit statement of absence or falsity* of a
  property — a copular / existential negation rather than a negated action («не являются
  переносимым содержимым», «вулканами не являются», «не является практически надёжной»,
  `No forward secrecy is provided`, `No traction control software was found`,
  `No fields … may be elided`). This is the surface shape behind the live `(negates,"false")`
  population where all three channels can carry the same negation.
- **`control`** — the chunk contains NO negation token in either language (screened
  mechanically, see Q5/Q6). Over-emission watch: a control that comes back with `negates` is a
  false-negation signal independent of any human label.

Family assignment is by which selection query the chunk was drawn from plus the hand screen above;
it is recorded in `notes` as the query id so the draw is reproducible.

## Selection method

All 30 items are corpus-A chunks pulled READ-ONLY from the live `km` database. Every statement
below was executed inside a transaction opened with `SET LOCAL statement_timeout = '30s'` and
closed with `ROLLBACK`; every candidate query carries a `LIMIT`. No writes, no `ANALYZE`, and no
`GROUP BY` / `ORDER BY` / `DISTINCT` over a `vector(1024)` column (OI-201 query-cost discipline).

**Index check first (OI-201).** `\d km.chunks` shows the only usable text index is
`chunks_tsv_idx` (GIN over `tsv`); there is no trigram index on `chunks.text`. The FTS plane is
**useless for this pack**: «не», «нет», `not`, `no` are stopwords in both the `russian` and
`english` regconfigs, so the negation tokens the draw needs never enter `tsv`. Regex/`LIKE`
filtering was therefore the only option. It is cheap here and was cost-checked before running:

```sql
SELECT pg_size_pretty(pg_table_size('km.chunks')) AS tbl,
       pg_size_pretty(pg_relation_size('km.chunks')) AS heap,
       (SELECT reltuples::bigint FROM pg_class WHERE oid='km.chunks'::regclass) AS est_rows;
-- 61 MB total / 7576 kB heap / 6127 rows
```
The two `vector(1024)` columns are TOASTed out of the main heap, so a full scan of `km.chunks`
touches ~7.5 MB — a bounded, sub-second read, not a corpus-scale scan. Every query below is still
`LIMIT`-bounded.

### Q0 — stratum census (context for the RU/EN split)

```sql
SELECT language, kind, count(*) FROM km.chunks GROUP BY 1,2 ORDER BY 3 DESC LIMIT 30;
-- en/text 3622, ru/text 961, und/visual 732, und/text 569, en/table 525, und/table 293,
-- ru/table 165, mixed/text 40, en/visual 2, es/it/zh 1 each
```

### Q1 — RU negation candidate pool (families `negation-boolean`, `negation-text`, `triple-encoded`)

```sql
SELECT d.filename||'#seq='||c.seq AS ref, c.kind, length(c.text) n, c.text
FROM km.chunks c JOIN km.documents d USING (doc_id)
WHERE c.language = 'ru' AND c.kind IN ('text','table')
  AND length(c.text) BETWEEN 250 AND 1800
  AND c.text ~ '(\mне\M|\mнет\M|невозможн|отсутству|запрещ|\mбез\M)'
ORDER BY 1 LIMIT 200;
```
124 candidate chunks. Each was reduced to the sentences matching the same pattern and hand-screened
(see "Screening rules"). Twelve RU items were kept from this pool.

### Q2 — RU narrowed-predicate probe (diagnostic only; no item drawn from it)

```sql
... AND c.text ~ '(\mне (содержит|является|допускается|поддерж|может|имеет|превыш|относится|
                       требует|используется|входит|применяется|обладает|позволяет|подлежит|включает)
                   |\mнет\M|невозможн|отсутству|запрещ)' ... LIMIT 60;
```
Run to confirm the RU predicate inventory (22 chunks). It is a subset of Q1's pool, so every RU
item is attributed to **Q1**; Q2 changed no selection.

### Q3 — EN negated-predicate pool (families `negation-boolean`, `negation-text`)

```sql
SELECT d.filename||'#seq='||c.seq AS ref, c.kind, length(c.text) n, c.text
FROM km.chunks c JOIN km.documents d USING (doc_id)
WHERE c.language = 'en' AND c.kind IN ('text','table')
  AND length(c.text) BETWEEN 250 AND 1600
  AND c.text ~* '(does not |do not |must not |shall not |cannot |is not |are not |no longer'
             '|not supported|not permitted|not required|not allowed|not include|without any|none of )'
ORDER BY 1 LIMIT 120;
```
(The pattern is one literal string in the executed statement; wrapped here for width.)
Nine EN items were kept from this pool.

### Q4 — EN absence/falsity pool (family `triple-encoded`)

```sql
SELECT d.filename||'#seq='||c.seq AS ref, c.kind, length(c.text) n, c.text
FROM km.chunks c JOIN km.documents d USING (doc_id)
WHERE c.language = 'en' AND c.kind IN ('text','table')
  AND length(c.text) BETWEEN 250 AND 1600
  AND c.text ~ '(\mNo [a-z]|\mnone\M|\mNone\M|have not been|has not been|were not|was not'
             '|is unsupported|not available|no longer supported|absent)'
ORDER BY 1 LIMIT 120;
```
Three EN items kept. `pl-022` (`crypto_en_diffie-hellman-wikipedia.html#seq=10`) and `pl-024`
(`rfc5246.pdf#seq=22`) also match Q3; they are attributed to Q4, the query that surfaced the
existential-negation surface they were kept for.

### Q5 — RU control pool (mechanically negation-free)

```sql
SELECT d.filename||'#seq='||c.seq AS ref, c.kind, length(c.text) n,
       substring(regexp_replace(c.text,'\s+',' ','g') from 1 for 200) AS head
FROM km.chunks c JOIN km.documents d USING (doc_id)
WHERE c.language = 'ru' AND c.kind = 'text'
  AND length(c.text) BETWEEN 350 AND 900
  AND c.text !~ '(\mне\M|\mнет\M|\mни\M|\mбез\M|невозможн|отсутств|запрещ|\mнельзя\M|\mвне\M)'
ORDER BY 1 LIMIT 45;
```
Hand-screened to keep parameter-bearing declarative prose (composition percentages, dates, price
ranges) and to reject navigation furniture, link lists and bibliographies.

### Q6 — EN control pool (mechanically negation-free)

```sql
SELECT d.filename||'#seq='||c.seq AS ref, c.kind, length(c.text) n,
       substring(regexp_replace(c.text,'\s+',' ','g') from 1 for 200) AS head
FROM km.chunks c JOIN km.documents d USING (doc_id)
WHERE c.language = 'en' AND c.kind = 'text'
  AND length(c.text) BETWEEN 350 AND 900
  AND c.text !~* '(\mnot\M|\mno\M|\mnone\M|\mnever\M|\mwithout\M|\mnor\M|\mcannot\M|n''t\M'
              '|\mun[a-z]|\mnon-|\mabsent\M|\mlack)'
  AND d.filename ~ '(rfc|crypto_en|aiinference|robotics_en|seismo_en)'
ORDER BY 1 LIMIT 40;
```
The `filename` restriction keeps the controls inside the same technical registers as the
negation families, so a control that behaves differently is not confounded by genre.

### Q7 — the item fetch (run once per selected item, parameterised)

```sql
SELECT c.chunk_id, c.kind, c.language, c.char_start, c.char_end, c.text, d.sha256, d.filename
FROM km.chunks c JOIN km.documents d USING (doc_id)
WHERE d.filename = %s AND c.seq = %s;
```
Indexed: `documents.filename` lookup + the `chunks_doc_id_seq_key` unique index on `(doc_id, seq)`.
Exactly one row was asserted per item (30/30).

## Screening rules applied to the candidate pools

1. **Self-contained.** The negated statement and the entity/attribute it is about must both be in
   the chunk. A chunk whose subject lives in a neighbouring chunk was rejected.
2. **Length band 250–1,800 chars.** One item is outside it at the short end (`pl-008`, 285) and one
   at the long end (`pl-001`, 1,597) — both inside the query bands; no item was trimmed.
3. **Editorial furniture rejected** — Wikipedia maintenance banners («В статье не хватает ссылок на
   источники», "This section does not cite any sources"), cookie/subscription blocks, spam-list
   notices, `[источник не указан N дней]`-only chunks, reference/link lists.
4. **Synthetic marker documents rejected** — the session-65/66 E5 marker and the `c4-…` / `c7-…`
   synthetic structured-content documents were excluded; this pack is real-corpus only.
5. **No document dominates a family**, and no chunk is shared with the OI-144 scope pack (checked
   mechanically against `eval/packs/model-validator/oi144-scope/pack.jsonl`: **0 shared
   `source_doc` values**). Four initial picks were swapped out for this reason
   (`crypto_ru_sha2-wikipedia.pdf#seq=9`, `energy_ru_lng-market-q3-2025-seala.html#seq=47`,
   `crypto_en_aes-fips197.pdf#seq=25`, `aiinference_onnx-runtime-quantization.html#seq=7`).
6. **Token screen re-run on the final pack:** every non-control item contains ≥1 RU/EN negation
   token and every `control` item contains **none** (RU `не|нет|ни|без|нельзя|невозмож|отсутств|
   запрещ`, EN `not|no|none|never|without|nor|cannot|n't|lack`) — **0 violations**.

## Verification — byte-identity of every `text` to its canon slice

Rule: `chunks.char_start/char_end` index into the canonical text, not the raw file. For each item
the builder read `/srv/km/derived/canon/<documents.sha256>.txt` (UTF-8), sliced
`canon[char_start:char_end]`, and compared UTF-8 bytes against `km.chunks.text`:

```python
canon = pathlib.Path(f"/srv/km/derived/canon/{sha256}.txt").read_text(encoding="utf-8")
assert canon[char_start:char_end].encode("utf-8") == text.encode("utf-8")
```

**Result: 30 items checked, 30 byte-identical, 0 violations.** The canon offsets and the doc
sha256 prefix are recorded in each item's `notes` so the check is re-runnable without the builder.

## Item index

| item | family | lang | source_doc | chars | query |
|---|---|---|---|---:|---|
| `pl-001` | negation-boolean | ru | `GOST-34.12.pdf#seq=4` | 1597 | Q1 |
| `pl-002` | negation-boolean | ru | `energy_ru_coal-wikipedia.html#seq=28` | 820 | Q1 |
| `pl-003` | negation-boolean | ru | `volcano_ru_krakatau.html#seq=9` | 717 | Q1 |
| `pl-004` | negation-boolean | ru | `robotics_ru_promyshlenny_robot.html#seq=8` | 805 | Q1 |
| `pl-005` | negation-boolean | en | `rfc5246.pdf#seq=114` | 655 | Q3 |
| `pl-006` | negation-boolean | en | `rfc5246.pdf#seq=72` | 790 | Q3 |
| `pl-007` | negation-boolean | en | `crypto_en_post-quantum-wikipedia.pdf#seq=7` | 1585 | Q3 |
| `pl-008` | negation-boolean | en | `interim-clinical-considerations.pdf#seq=59` | 285 | Q3 |
| `pl-009` | negation-boolean | en | `rfc5246.pdf#seq=28` | 811 | Q3 |
| `pl-010` | negation-text | ru | `energy_ru_coal-wikipedia.html#seq=10` | 1294 | Q1 |
| `pl-011` | negation-text | ru | `GOST-70177-22.pdf#seq=30` | 852 | Q1 |
| `pl-012` | negation-text | ru | `seismo_ru_zemletryasenie.html#seq=37` | 598 | Q1 |
| `pl-013` | negation-text | ru | `energy_ru_lng-market-q3-2025-seala.html#seq=68` | 1359 | Q1 |
| `pl-014` | negation-text | ru | `energy_ru_oil-wikipedia.html#seq=18` | 494 | Q1 |
| `pl-015` | negation-text | en | `Bitwig_Studio_User_Guide_en_53.pdf#seq=466` | 828 | Q3 |
| `pl-016` | negation-text | en | `crypto_en_aes-fips197.pdf#seq=34` | 878 | Q3 |
| `pl-017` | negation-text | en | `aiinference_layerskip-self-speculative.txt#seq=15` | 908 | Q3 |
| `pl-018` | negation-text | en | `conversions-fr-webinar.pdf#seq=74` | 1059 | Q3 |
| `pl-019` | triple-encoded | ru | `GOST-70177-22.pdf#seq=39` | 697 | Q1 |
| `pl-020` | triple-encoded | ru | `volcano_ru_vulkan.html#seq=1` | 463 | Q1 |
| `pl-021` | triple-encoded | ru | `crypto_ru_rsa-wikipedia.html#seq=10` | 388 | Q1 |
| `pl-022` | triple-encoded | en | `crypto_en_diffie-hellman-wikipedia.html#seq=10` | 1172 | Q4 |
| `pl-023` | triple-encoded | en | `schumacher_en_benetton-team.html#seq=12` | 769 | Q4 |
| `pl-024` | triple-encoded | en | `rfc5246.pdf#seq=22` | 452 | Q4 |
| `pl-025` | control | ru | `energy_ru_coal-wikipedia.html#seq=8` | 556 | Q5 |
| `pl-026` | control | ru | `crypto_ru_aes-wikipedia.html#seq=25` | 382 | Q5 |
| `pl-027` | control | ru | `energy_ru_coal-wikipedia.html#seq=21` | 374 | Q5 |
| `pl-028` | control | en | `crypto_en_aes-fips197.pdf#seq=10` | 616 | Q6 |
| `pl-029` | control | en | `rfc5246.pdf#seq=121` | 662 | Q6 |
| `pl-030` | control | en | `aiinference_llm-inference-optimization-techniques.html#seq=14` | 810 | Q6 |

## Deviations from the plan's guidance

- **D1 — `provenance` is `corpus-a-chunk` for all 30 items.** The schema also allows `authored`
  with `source_doc` `authored/…`; no authored item was needed. Corpus A carries enough real
  negation surface in both languages, and a real chunk cannot be accused of having been written to
  make a point.
- **D2 — RU/EN is 15/15, not weighted to the census.** The OI-169 census is EN-heavy
  (4,525/6,239 EN vs 1,124/1,755 RU double-encoded), but the flagship exemplar is RU
  («не содержит продуктов пиролиза угля») and the E6 arms are compared per language, so the pack is
  balanced rather than census-proportional. n = 15 per language is small; every per-language number
  off this pack is DIRECTIONAL.
- **D3 — the RU flagship sentence itself is not in the pack.** «не содержит продуктов пиролиза
  угля» is a *pre-reset* claim quote (OI-169's tension `ebdfca71…`); corpus-A chunk boundaries
  differ and no current chunk carries it. `pl-002` / `pl-010` are from the same coal document and
  carry the same register.
- **D4 — `kind='table'` chunks were eligible but none was selected.** The OI-144 manifest's
  surprise 1 (a `kind='text'` filter hides the defect surface) was honoured: Q1/Q3/Q4 all included
  `'table'`. The table chunks that matched were maintenance banners, infoboxes and a historical-use
  table — rejected by rules 3 and 1, not by a filter.

## Reproduction

The queries are plain filtered reads over a 6,127-row table plus indexed `(filename, seq)` lookups,
and the canon files are immutable derived artefacts, so the pack rebuilds byte-identically as long
as the corpus-A ingest is unchanged. Scratchpad build/verify scripts were deliberately kept out of
the repo (the pack is the frozen artefact); everything needed to re-derive it — the six candidate
queries, the item fetch, the screening rules, the canon-slice assertion and the per-item offsets —
is in this file.

## Labels

Written by Tasks 4a / 4b / 4c AFTER this pack was frozen, and now present:
`labels-a.jsonl`, `labels-b.jsonl`, `labels-final.jsonl` and `labels-excluded.jsonl`.
Their current counts are in **"Merge rule (b) — owner ruling, session 68"** at the end of this file
(34 final labels over 22 items); the "Merge" section immediately below records the original exact merge.

---

## Merge (session 68, Task 4c, lane L9)

> ⚠ **This section describes the ORIGINAL exact-anchor merge (14 labels), which is now the
> `--rule exact` mode, not what `labels-final.jsonl` holds.** The owner ruled rule (b) later the
> same session and the committed files were regenerated under it — see **"Merge rule (b) — owner
> ruling, session 68"** at the end of this manifest for the rule and the current counts (34).
> The exact-merge output is preserved in git history at `d0348886`.

**Tool:** `eval/tools/model_validator/pack_merge.py` (unit-tested,
`tests/unit/eval_tools/model_validator/test_pack_merge.py`) —
`python -m model_validator.pack_merge --pack eval/packs/model-validator/polarity`.
Deterministic, no model, no DB; rows ordered by `item_id` then by the anchor's first offset in the
item text. Re-running it rewrites both output files byte-identically.

**Rule (D-IMPL-226 — disputes are EXCLUDED, never reconciled; nothing is relabelled).** A label
survives only when both blind passes independently produced the SAME `quote_anchor` (byte-exact),
the SAME `expected_polarity` and the SAME `expected_value_raw_excludes_negation` on the same item.
`fact` is free prose and is NOT part of label identity: pass A's wording is kept and pass B's is
recorded as `fact_b` when it differs (8 of the 14 survivors).

### Counts

| | |
|---|---:|
| items | 30 |
| pass A labels / uncertain | 44 / 0 |
| pass B labels / uncertain | 36 / 4 |
| **exact-agreement labels → `labels-final.jsonl`** | **14** |
| excluded → `labels-excluded.jsonl` | 31 rows |
| — `anchor-overlap` (both passes labelled the span, anchors differ in width) | 20 |
| — `one-sided` (only one pass produced a label on that span) | 6 |
| — `uncertain` (an anchor either pass flagged uncertain overlaps the label) | 4 |
| — `polarity-disagreement` | 1 |
| uncertain union | 4 (all pass B: `pl-002`, `pl-003`, `pl-009`, `pl-010`) |
| items ending with zero labels | 20 (incl. all 6 controls, which are zero by design) |
| final anchors verified verbatim substrings of their item text | 14 / 14, **0 violations** |

Strict inter-pass agreement is 14 / 45 distinct labelled spans = 31 %. Ten items carry labels
(`pl-002`, `pl-005`…`pl-009`, `pl-011`, `pl-012`, `pl-022`, `pl-024`).

### Final labels by family and language

| family | lang | items | A labels | B labels | **final** |
|---|---|---:|---:|---:|---:|
| `negation-boolean` | ru | 4 | 6 | 4 | 2 |
| `negation-boolean` | en | 5 | 10 | 8 | 6 |
| `negation-text` | ru | 5 | 9 | 7 | 2 |
| `negation-text` | en | 4 | 5 | 5 | 0 |
| `triple-encoded` | ru | 3 | 5 | 5 | 0 |
| `triple-encoded` | en | 3 | 9 | 7 | 4 |
| `control` | ru | 3 | 0 | 0 | 0 |
| `control` | en | 3 | 0 | 0 | 0 |
| **total** | | **30** | **44** | **36** | **14** |

⚠ **All 14 survivors are `expected_polarity: negates` with
`expected_value_raw_excludes_negation: true`.** Every `affirms` label either was one-sided, was
flagged uncertain, or lost to an anchor-width difference (see below). The merged yardstick
therefore measures *under-negation and double-encoding only*; it cannot detect over-negation
(an `affirms` fact emitted as `negates`), and the `negation-text` EN and `triple-encoded` RU cells
are empty. Any per-family or per-language reading off this pack is DIRECTIONAL at best.

### The «не менее N» / comparator-bound observation (both passes, independently)

Both passes recorded that a comparator-bound idiom — «не менее N» / «не превышает N» /
"exceed 2^64-1" / "little to no" — is a *quantity bound whose comparator is intrinsic to the
value*, not a negated predicate, and each labelled or flagged it accordingly. It is the class that
cost the pack its `affirms` labels:

| item | span | what happened |
|---|---|---|
| `pl-009` (en) | `exceed 2^64-1` | A: `affirms` / flag `false`. B flagged it **uncertain** → excluded `uncertain`. |
| `pl-010` (ru) | `не превышает ста метров` | A: `affirms` / flag `false`. B flagged it **uncertain** → excluded `uncertain`. Item ends with 0 labels (its other span, `около 40 % угля не извлекается`, is the single `polarity-disagreement`: A `affirms`, B `negates`). |
| `pl-012` (ru) | `не менее 6 баллов` | **Both passes agreed** `affirms` / flag `false`; lost only to anchor width (A anchored `толчки достигали не менее 6 баллов`) → excluded `anchor-overlap`. |
| `pl-014` (ru) | `не менее 25 %` | **Both passes agreed** `affirms` / flag `false`; lost only to anchor width (A anchored `один из классов составляет не менее 25 %`) → excluded `anchor-overlap`. Item ends with 0 labels. |

Same reasoning class, one-sided (pass A only, so also excluded): `pl-007`
`used without forward secrecy`, `pl-013` `не только … но и` (a correlative, not a negation),
`pl-023` `received little to no punishment`.

### Observations for whoever reads the scored run

1. **The dominant loss is a convention difference, not a judgement difference.** 20 of the 31
   exclusions are `anchor-overlap` pairs in which both passes agree on polarity, on the flag and on
   the substance, and differ only in how much of the sentence the anchor spans — pass B
   systematically anchored the minimal predicate (`не содержат аппаратной клавиатуры`,
   `is not shifted`, `had no evidence the software was ever used`), pass A the
   subject-bearing clause. The merge rule is byte-exact anchor identity by design, so these are
   excluded; recovering them would require a relaxation (e.g. accept containment when polarity and
   flag agree) that is a **change to the pre-registered rule** and must be an owner decision made
   BEFORE any arm is scored, not after.
2. **`uncertain` in the OUTPUT is item-scoped downstream.** `pack_common.split_labels` drops an
   ENTIRE item that carries a non-empty `uncertain` block, while the merge rule here is anchor-
   scoped (only the overlapping labels go). So the uncertain union is written only onto rows that
   ended with **zero** labels (`pl-003`, `pl-010`) — carrying it onto `pl-002` and `pl-009`, which
   kept labels, would have silently deleted 3 more survivors downstream. Every uncertain-caused
   exclusion is recorded in `labels-excluded.jsonl` with the flagging pass's note, and the union is
   listed in the counts table above.
3. **The six controls are clean:** neither pass produced a single label on `pl-025`…`pl-030`. The
   over-emission watch is intact and needs no exclusion.

**Trust label (HISTORICAL — the exact merge only; superseded by the rule (b) trust label at the end of
this file):** Fable-silver pack (polarity), dual-blind + deterministic merge — n = 14 labels
over 10 items. Small. Treat every rate off it as directional.

---

## Merge rule (b) — owner ruling, session 68

The section above records the ORIGINAL merge (`--rule exact`, byte-identical anchors only,
**14** survivors). Its observation 1 — that 20 of the 31 exclusions were pairs on which both
passes agreed about polarity, the flag and the substance and differed only in how much of the
sentence the anchor spanned — was put to the owner as pre-execution review ask 4, and the owner
ruled **(b)**: the merge accepts CONTAINMENT when the call agrees.

**The rule now applied (default, `stats.rule = "containment"`).** A pass-A and a pass-B label on
the same item merge into ONE final label when

1. their anchors are byte-identical (`merge_rule: "exact"`, unchanged), **or**
2. one anchor CONTAINS the other — a substring of the item text, at the same occurrence —
   **and** `expected_polarity` and `expected_value_raw_excludes_negation` both agree
   (`merge_rule: "containment"`).

**The final anchor of a containment merge is the SHORTER (minimal-predicate) anchor.** This is
pre-registered here with its reason: the scorer's `common.anchor_matches` accepts anchor ⊆ quote,
so the shorter anchor is the *more permissive* binding — an arm that quotes the wider clause still
matches it, while the wider anchor would reject an arm that quoted only the predicate. It is
therefore also the *less flattering-to-guess* choice, because it never rewards an arm for
reproducing the subject-bearing clause a labeller happened to pick.

What did NOT change:

* A containment pair whose **polarity or flag disagrees** is still excluded
  (`polarity-disagreement` / `flag-disagreement` / `polarity+flag-disagreement`) — never reconciled.
* An overlap that is **not** containment (the anchors merely straddle each other) is still
  `anchor-overlap`.
* `one-sided` is unchanged, and `uncertain` still beats every other outcome — it is tested against
  BOTH passes' anchors as written, not only against the shorter final anchor (owner ask 5:
  anchor-scoped uncertainty, already implemented).
* Nothing is relabelled and no label is invented; every survivor is still two independent passes
  making the same call (D-IMPL-226).

**Auditability.** Every final label now records `anchor_a`, `anchor_b` (each pass's anchor as
written) and `merge_rule`. The strict merge stays reproducible: `--rule exact` on the same two
committed passes yields the 14 again (unit-tested,
`test_the_committed_polarity_pack_reproduces_14_under_rule_exact`), and the exact-agreement
`labels-final.jsonl` / `labels-excluded.jsonl` are preserved in git history at **`d0348886`**.

### Counts under rule (b)

| | |
|---|---:|
| items | 30 |
| pass A labels / uncertain | 44 / 0 |
| pass B labels / uncertain | 36 / 4 |
| **final labels → `labels-final.jsonl`** | **34** |
| — via `merge_rule: "exact"` | 14 |
| — via `merge_rule: "containment"` (recovered by the ruling) | 20 |
| excluded → `labels-excluded.jsonl` | 11 rows (was 31) |
| — `one-sided` | 6 |
| — `uncertain` | 4 |
| — `polarity-disagreement` | 1 |
| — `anchor-overlap` | **0** (all 20 were containment, none merely straddling) |
| `expected_polarity: negates` / `affirms` | 32 / **2** |
| `expected_value_raw_excludes_negation` true / false | 32 / 2 |
| `fact_b` recorded (the two passes worded the fact differently) | 19 of 34 |
| uncertain union | 4 (all pass B: `pl-002`, `pl-003`, `pl-009`, `pl-010`) — unchanged |
| items carrying at least one label | 22 (was 10) |
| items ending with zero labels | 8 (`pl-003`, `pl-010`, and the 6 controls, zero by design) |
| final anchors verified verbatim substrings of their item text | 34 / 34, **0 violations** |

Inter-pass agreement is now 34 / 45 distinct labelled spans = 76 % (was 31 %).

### Final labels by family and language, under rule (b)

| family | lang | items | A labels | B labels | **final** | exact | containment | `affirms` |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `negation-boolean` | ru | 4 | 6 | 4 | **4** | 2 | 2 | 0 |
| `negation-boolean` | en | 5 | 10 | 8 | **7** | 6 | 1 | 0 |
| `negation-text` | ru | 5 | 9 | 7 | **6** | 2 | 4 | 2 |
| `negation-text` | en | 4 | 5 | 5 | **5** | 0 | 5 | 0 |
| `triple-encoded` | ru | 3 | 5 | 5 | **5** | 0 | 5 | 0 |
| `triple-encoded` | en | 3 | 9 | 7 | **7** | 4 | 3 | 0 |
| `control` | ru | 3 | 0 | 0 | **0** | 0 | 0 | 0 |
| `control` | en | 3 | 0 | 0 | **0** | 0 | 0 | 0 |
| **total** | | **30** | **44** | **36** | **34** | **14** | **20** | **2** |

**Empty cells remaining: only the two `control` cells, which are empty BY DESIGN** (neither pass
produced a label on `pl-025`…`pl-030`; the over-emission watch is intact). The two cells that were
empty under the exact merge — `negation-text` EN and `triple-encoded` RU — are now populated with
5 each. Every non-control family × language cell now carries between 4 and 7 labels.

### `affirms` labels recovered: 2

Both are the comparator-bound «не менее N» class the two passes independently flagged, and both
were agreed on polarity AND flag under the exact merge — they were lost only to anchor width:

| item | final anchor | pass A anchor | call |
|---|---|---|---|
| `pl-012` (ru) | `не менее 6 баллов` | `толчки достигали не менее 6 баллов` | `affirms`, flag `false` |
| `pl-014` (ru) | `не менее 25 %` | `один из классов составляет не менее 25 %` | `affirms`, flag `false` |

The other members of that class stay out, for reasons the ruling did not touch: `pl-009`
(`exceed 2^64-1`) and `pl-010` (`не превышает ста метров`) are `uncertain` (pass B), and `pl-007`
`used without forward secrecy`, `pl-013` `не только … но и`, `pl-023`
`received little to no punishment` are one-sided.

**Consequence for reading the scored run.** The pack still measures under-negation and
double-encoding overwhelmingly (32 of 34 labels are `negates`), and 2 `affirms` labels do not make
it an over-negation detector — a per-family `affirms` reading is still impossible everywhere except
`negation-text` RU, where n = 2. What HAS changed is denominator: n = 34 over 22 items instead of
n = 14 over 10, with no empty non-control cell, so per-family and per-language readings are no
longer built on 0–6 labels apiece. They remain DIRECTIONAL.

**Trust label:** Fable-silver pack (polarity), dual-blind + deterministic merge under rule (b)
(containment-when-agreed, owner ruling S68) — n = 34 labels over 22 items. Small. Treat every rate
off it as directional.
