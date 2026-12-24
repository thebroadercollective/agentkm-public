# E9 B2 — zh model-plane probe pack: PRE-REGISTRATION

## Rev 2 (2026-09-02) — still BEFORE any number exists

Rev 1 was written 2026-09-02 and reviewed the same day (Fable pre-execution review,
D-IMPL-183: **NOT-READY**, one blocker + seven majors). Rev 2 folds those findings. **No
endpoint has been called at either revision**, so every bar below is still pre-registered in
the only sense that matters: it was fixed before any measurement existed. Once sitting 1
produces numbers, nothing in this document may move — a bar that turns out to be wrong is
recorded as wrong against the reading it produced, and its defect is filed.

| # | What moved | Why |
|---|---|---|
| B-1 | §5: the OCR transcript is **F5-canonicalized** before scoring, and the residual 0.3–1.0 % line-wrap floor (ten pages) is stated | `score_page` canonicalizes only the OCR side. A raw `pdftotext` silver cost **CER 0.17–0.22 against a PERFECT transcription** — above the MARGINAL bar before a character was misread. The bar now measures the model, not the renderer |
| M-1 | §6 precondition: **`zh ∈ [languages].active`**, enforced by the runner — not "E8 A3 deployed" | A3 is necessary but not sufficient: `post_checks` builds its Han sentence-splitter branch from the ACTIVE codes, so with zh inactive every zh sentence is exempt and the citation-fail rate is **vacuously 0** |
| M-2 | §6 answer-language clause: character-level **Han share ≥ 0.30 with zero Cyrillic**, bar **27 of 30** (was `dominant_script is HAN`, 29/30) | `dominant_script` weights by WORD UNITS, so identifier-dense but perfectly Chinese answers read LATIN (0.50 / 0.73 measured). Nine of the 30 queries are of that shape: the old bar was unreachable on a GOOD model |
| M-3 | §0: **checkpointing** — one flushed `raw.jsonl` row per unit before scoring, error rows, `--resume`, and `INCOMPLETE` (no verdict) on a partial run | A raise in the last extract batch or OCR page discarded an entire unrepeatable sitting. Also what makes "raw outputs, then scored" (plan §B2 item 5) true |
| M-4 | §0: **output-token counts** recorded per OCR page and extract batch, labelled `gateway-usage` or `offline-estimate` | VI-7 is posed in TOKENS (`min_count` 120, `max_tokens` 4096); the client exposed no `usage` at all, so the question could not be answered |
| M-5 | §7: **VI-6 and VI-9 marked "in part"**, with the uncovered cells named | VI-6 names handwriting / Traditional / vertical / dense tables as the weak cells and the pack has none of them; VI-9 also claims FLUENCY, which nothing here measures |
| M-6 | §1 and §3: absolute bars labelled **"sanity floor, uncalibrated"**, and P-RERANK gains the verdict-bearing clause `nDCG(zh,zh) ≥ nDCG(en,en control) − 0.10` | The absolute numbers had no origin sentence, and the same-day EN control was measured and then ignored by the verdict (validator design F4) |
| M-7 | `p-ocr/RENDER.md`: run `render_scan_sim.py` with the **corpus-prep interpreter** | `augraphy` lives there by design; the tool's own docstring forbids adding it to agentkm's deps. Rev 1 told the operator to install it |
| m-1 | §5: the 0.0173 baseline now cites `eval/reports/session-61/ru-ocr-silver.md:67-75` | `rollup-tier.json`'s OVERALL median is 0.1188; the clean-set figure lives in the report |
| m-2 | §8: `cache_posture` **per route** replaces the blanket `cache_busted: true`, and P-VISUAL **measures** the one unknown route | `/vllm/embeddings` sends no cache key at all; §8 treated a missing bust as invalidating, so the claim had to be checkable |
| m-3 | P-VISUAL asserts `--model == embed_visual_model(config)` | `--model` reached only the family probe; the image embeds follow `[system].phase`, so a mismatch would mislabel the endpoint |
| m-4 | §1: the separation negatives are a **stride**, not a random draw (field renamed) | A stride over a domain-ordered pack gives HARDER negatives — conservative, but it must not be called random |
| m-5 | §4: the extract call is recorded as **off-plane, cold-registry** | Production sets `reference_plane` for `textbook`/`paper`; 4 of 20 passages are hinted `paper` |
| m-6 | P-OCR's header records `max_tokens_escalate` as **not used** | The probe deliberately does not escalate; a `length` finish at 4096 IS the VI-7 finding |
| m-7 | `--sitting {1,2}` pins the alias set and refuses a probe from the other sitting | The sitting-2 P-EMBED re-run differs from sitting 1 only by the alias |
| m-8 | unchanged | The reviewer ran the true pre-/post-amendment scorer comparison (58 RU + 49 EN pages, 0 diffs); the formula-based test stands |

---

**Written 2026-09-02, BEFORE any endpoint was called.** Not one number in this document was
read off a run; every bar below exists so the sitting produces evidence rather than a
story. The rules are mirrored as constants in `eval/tools/zh_probe_pack.py` (the section
headed *PRE-REGISTERED READOUT RULES*) so the runner cannot print a verdict the reader did
not agree to in advance.

**Governing plan:** `docs/plans/evolution-2/e9-zh-first-class-plan.md` §B2.
**Pattern:** `docs/plans/evolution-2/model-probe-and-validator-design.md` (the committed
`eval/packs/model-validator/oi144-scope/` pack is the shape this one follows).
**Discharges:** `docs/plans/evolution-2/e4-chinese-investigation.md` Appendix A **class 1**
("Model zh capability … verify via E6-style frozen-pack probes against owner-served
endpoints"), whose members are D3 §6 **VI-1 … VI-7 and VI-9**. VI-8 (Fable-can-adjudicate-zh)
is Appendix A class 8 and is **NOT** discharged here — it needs the dual-blind pilot, not an
endpoint.

**Trust label for every number this pack produces:**
`zh probe pack (authored), single-sitting reading`. The pack is authored, not gold: it is
evidence about the SERVED MODELS, never about the corpus, and it does not become a gate row.

---

## 0. Standing rules that bind every probe

| Rule | How it is enforced here |
|---|---|
| Nine LiteLLM stable names only; never vLLM directly (NFR-1) | every call goes through `km.common.llm.LLMClient`; the runner names no host and no port |
| Probe by FAMILY before planning against an alias | `probe_embed_family` uses `/embeddings`; `probe_chat_family` uses `/chat/completions`; `probe_rerank_family` uses `/rerank`. A 404 from a chat probe of an embed alias would be the caller's error |
| Dispatcher admission exactly as pipeline code does it (D-IMPL-217) | `LLMClient` self-admits via `/acquire` whenever `KM_DISPATCH_URL` is set; `extract` and `ocr` REFUSE to run without it (`--require-dispatch`, the ingestion workers' own posture) |
| Cache-bust every measurement (OI-57) | the client sets `cache: {"no-cache": true}`; the runner **re-asserts** it through `extra_body` on every route that takes one, so immunity does not depend on a client default staying true (the OI-118 lesson) |
| Never compare against a historical number where a same-day one is available (validator design F4) | P-EMBED, P-VISUAL, P-RERANK and P-GENERATE all carry an **in-pack RU or EN control arm measured in the same sitting**. Only P-OCR reads against a stored number, and it says why |
| The machine serves ingestion XOR retrieval | two sittings, below |

**Checkpointing (M-3), and why a partial sitting is still evidence.** Every probe writes
`raw.jsonl` **one unit of work at a time, flushed** — an embed call, a page image, an OCR
page, an extract batch, a query — BEFORE anything is scored, and a unit that raises becomes
an `error` row rather than the end of the probe. `--resume` re-runs only the units that are
missing or errored. A run that did not record every unit prints `INCOMPLETE` and **no
verdict**: a bar read against a partial denominator is not a reading, and `units_recorded` /
`units_failed` / `units_resumed` are in every `scored.json` so the reader can see it.

**Output-TOKEN counts (M-4).** P-OCR and P-EXTRACT record `completion_tokens` per unit, from
the gateway's own `usage` block (`LLMClient.last_usage`, observability-only). Where a gateway
omits it, the row falls back to an offline count of the returned text and is LABELLED
`offline-estimate` — the repo tokenizer is not the served model's, so the fallback is
indicative, never a measurement. This is the unit VI-7 is actually posed in:
`repetition_detection.min_count` is 120 TOKENS and `[ocr].max_tokens` is 4096.

**Sitting 1 — ingestion set** (`km-embed-text-ingestion`, `km-embed-visual-ingestion`,
`km-extract-1`, `km-ocr`): P-EMBED, P-VISUAL, P-EXTRACT, P-OCR.
**Sitting 2 — retrieval set** (`km-embed-text-retrieval`, `km-embed-visual-retrieval`,
`km-rerank`, `km-generate`): P-RERANK, P-GENERATE, and a P-EMBED re-run on the retrieval
alias (VI-1's retrieval half). Pass `--sitting 1` / `--sitting 2` to every run: it pins the
embed alias and refuses a probe belonging to the other sitting, so the sitting-2 P-EMBED
re-run cannot silently repeat sitting 1 against an alias that is not being served (m-7).

**What a verdict means.** `SERVED-ADEQUATELY` means "this role is good enough on zh that
B3–B5 may set targets against it". It is NOT a statement that zh is first-class, and it
never lights a gate row. `NOT-ADEQUATE` on any probe is an input to the B3 go/adjust note,
not an automatic stop.

---

## 1. P-EMBED — VI-1 (text embeddings)

**Discharges:** VI-1 ("BGE-M3 has strong zh coverage; zh↔en cross-lingual retrieval works
in the shared space").

**Endpoint:** `km-embed-text-ingestion` (sitting 1); re-run on `km-embed-text-retrieval` in
sitting 2 for VI-1's retrieval half.

**Inputs:** `p-embed/pairs.jsonl` (120 authored zh/en technical sentence pairs, 30 of which
carry a Russian third side) and `p-embed/recall.jsonl` (60 authored zh questions, each
labelled to one gold pair; no query is a substring of its gold document — pinned by a test).

**Measurement.**
1. `pair_cosine_mean` — mean cosine of the 120 zh↔en translation pairs.
2. `random_cosine_mean` — mean cosine of zh_i against 10 deterministically chosen non-partner
   English sentences (a fixed stride walk, no RNG, nothing to re-seed).
3. `separation` = (1) − (2).
4. `ru_en_cosine_mean_30` vs `zh_en_cosine_mean_30` — the **same-day comparator**: on the
   30 pairs that carry a Russian side, how far does zh↔en fall behind ru↔en?
5. Recall: each of the 60 zh queries is ranked against the 120-document zh pool and,
   separately, the 120-document en pool; `recall@1` and `recall@5` per arm.

**Baselines and where they live.** There is **no committed EN/RU translation-pair cosine in
this repo** — the embed canary (`km embed-probe`, the `km.embed_probe` table, the pinned
sentinel references under `src/km/common/data/`) proves vector IDENTITY and slot integrity,
not cross-lingual quality. That is exactly why the comparator is measured inside this pack
in the same sitting (clause 4) rather than quoted from history. `km status`'s embed-probe
line and the visual canary's characterized 1.5% pair jitter are recorded in the run header
as posture, not as bars.

**PRE-REGISTERED READOUT RULE.** `SERVED-ADEQUATELY` iff **all six** hold:

| clause | bar |
|---|---|
| `pair_cosine` | `pair_cosine_mean ≥ 0.60` |
| `separation` | `separation ≥ 0.15` |
| `ru_en_parity` | `ru_en_cosine_mean_30 − zh_en_cosine_mean_30 ≤ 0.05` |
| `zh_zh_recall_at_1` | `≥ 0.60` |
| `zh_zh_recall_at_5` | `≥ 0.80` |
| `zh_en_recall_at_5` | `≥ 0.70` |

Otherwise `NOT-ADEQUATE`, and the failing clause names the defect. The cross-lingual arm
(`zh_en_*`) is deliberately looser than the same-language arm: a cross-lingual deficit is
expected and is B5's problem, whereas a zh→zh deficit would mean the shared space does not
hold zh at all.

**Basis of each clause, stated (M-6).** `ru_en_parity` is the only **calibrated** clause here
— it reads against a control measured in the same sitting. The other five are **sanity floors,
uncalibrated**: no committed EN/RU translation-pair cosine or recall standard exists in this
repo to anchor them (see the baselines paragraph above), so they are set where a plainly
broken serve would fail and a working one would not. Each is labelled that way in
`scored.json`'s `clause_basis`, and a value that merely clears a floor must be reported as
"cleared an uncalibrated floor", never as "as good as EN/RU". A same-language EN control
(`en` queries over `en` documents) is **not possible in this probe** — the recall set has no
English queries — and that gap is why P-RERANK, which does have them, carries a relative
clause and this probe does not.

**The `separation` negatives are a stride, not a random draw (m-4).** The 10 non-partner
English sentences per item come from a fixed stride over a pack ordered BY DOMAIN, so they
mix same-domain and neighbouring-domain sentences — HARDER negatives than a random draw, which
makes `separation` conservative. The field is named `cos_zh_stride_nonpartner_en_mean` so no
reader mistakes it for a random baseline.

---

## 2. P-VISUAL — VI-2 (visual/page embeddings)

**Discharges:** VI-2 ("Qwen3-VL-Embedding-8B handles zh page images at least as well as RU").

**Endpoint:** `km-embed-visual-ingestion`, matryoshka `dimensions=1024` **pinned**
(`docs/model-mapping.md:57-64`). The runner refuses to proceed if the alias answers at any
other dimension — that is the missing-`--hf-overrides` failure, and measuring through it
would produce a number from a different vector space.

**Inputs:** `p-visual/sources/page-NN-{zh,en,ru}.html` — 10 short technical pages, the SAME
three sentences per page in all three languages (drawn from the 30 three-language pairs),
rendered locally to page images at the pipeline's own 200 dpi (`p-visual/RENDER.md`).

**Measurement.** For each page: `cos(zh, en)`, `cos(zh, ru)` and `cos(ru, en)` between the
three page-image embeddings.

**Baseline.** `cos(ru, en)` **from this same run** is the baseline — the RU/EN visual canary
in `km.embed_probe` measures reproduction of a pinned sentinel image, not cross-language page
similarity, so it cannot serve as this comparator.

**PRE-REGISTERED READOUT RULE.** `SERVED-ADEQUATELY` iff
`mean cos(zh,en) ≥ mean cos(ru,en) − 0.05` **and** `mean cos(zh,ru) ≥ mean cos(ru,en) − 0.05`.
Otherwise `NOT-ADEQUATE`. Per-page cosines are written to `raw.jsonl` so a single bad render
is visible rather than averaged away.

---

## 3. P-RERANK — VI-3 (cross-encoder) — SITTING 2

**Discharges:** VI-3 ("bge-reranker-v2-m3 covers zh; zh-query/ru-doc is the weakest cell") —
the project's own named suspicion for where cross-lingual quality dies
(`docs/input/KM-Design-Review-Baseline.md:66`).

**Endpoint:** `km-rerank`.

**Inputs:** `p-rerank/queries.jsonl` — 30 zh queries (each with an EN gloss), each over the
same 10 candidate pairs, gold first in the file. Every candidate carries zh, en and ru text,
so the three doc-language cells are the SAME ten documents in three languages.

**Measurement.** Per query, per doc language: rerank the 10 candidates and record the gold's
rank; `nDCG@10 = 1/log2(rank+1)` (exactly one relevant document per query), meaned over the
30 queries. A fourth arm — the EN query over the EN documents — runs in the same sitting as
the **same-day control**.

**PRE-REGISTERED READOUT RULE.** `SERVED-ADEQUATELY` iff **all four** hold:

| clause | bar | basis |
|---|---|---|
| `zhq_zhdoc` | `nDCG@10 ≥ 0.80` | **sanity floor, uncalibrated** |
| `zhq_endoc` | `nDCG@10 ≥ 0.65` | **sanity floor, uncalibrated** |
| `zhq_rudoc` | `nDCG@10 ≥ 0.55` | **sanity floor, uncalibrated** |
| `zh_vs_en_control` | `nDCG(zh-q, zh-doc) ≥ nDCG(en-q, en-doc) − 0.10` | **same-day in-pack control** |

The weakest cell is REPORTED in the verdict line whatever the outcome — VI-3's substantive
question is which cell is weakest, not only whether the bars are met.

**Why the absolute three are labelled uncalibrated (M-6).** No committed EN/RU rerank standard
exists in this repo to anchor them; they are set where a plainly broken serve would fail. They
are also **weaker than they look**, and the reason is in the pack: each query's 10 candidates
are a sliding stride over the 30-pair Russian subset, so 7–9 of the 10 negatives come from a
DIFFERENT domain than the gold — easier than a realistic candidate set drawn from one corpus.
The fourth clause is therefore the verdict-bearing one: it reads the zh cell against an EN
control measured in the same sitting over the same ten documents, which is the comparison the
validator design's F4 asks for. A run that clears the floors but fails the control is
`NOT-ADEQUATE`, and that is the intended outcome.

---

## 4. P-EXTRACT — VI-4 and VI-5 (claim extraction)

**Discharges:** VI-4 ("Qwen3.6-35B-A3B extracts zh at RU-or-better quality" — the
constrained-decoding half only, see the limitation below) and VI-5 (span/offset failure
class on multi-byte ideographs).

**Endpoint:** `km-extract-1`, through the **real** `render_extractor_call`
(`src/km/claims/prompt.py`) and the **real** request body
(`km.claims.extract._extract_extra_body`): the deployed `prompts/extractor/v1.md`, the pinned
`json_schema` constrained decode, batch **4**, window 65535, output cap 30720,
`temperature=0.0`, `repetition_detection` as configured. The runner REFUSES to run if
`[extraction].guided_json_enabled` is false — an unconstrained run answers a different
question.

**Inputs:** `p-extract/passages.jsonl` — 20 authored zh technical passages, 303–420 chars,
carrying tables, units, standard designators and competing parameter values.
`expected_facts` is an **expectation aid for a human reading the output — NOT gold, and NOT
a scored denominator.** No recall or precision number is pre-registered, because no zh silver
exists; producing one from these lists after seeing the output would be labelling to the
result.

**Measurement.**
1. `schema_valid_rate` — fraction of the 5 batches whose output parses AND validates against
   the pinned envelope (`validate_extractor_output`), plus the `finish_reason` /
   `stop_reason` distribution.
2. `span_fidelity_rate` — over every returned claim, the fraction where
   `text[char_start:char_end] == quote`, compared **deterministically** against the passage
   text. Invariant 1 makes a violation fail loudly in production, so this probe measures a
   RATE, not a risk (VI-5's wording).

**Baselines.** For (1) the expectation is **1.0 by construction**: constrained decoding was
enabled precisely to eliminate the syntax-failure class (D-IMPL-115), so any zh batch that
fails schema validation is a zh-specific finding. For (2) the comparator is the same
mechanism the EN/RU work has used — `eval/tools/gf_sterility_census.py`'s
`quote_in_rendering` check — which is quoted as **historical context, labelled historical**,
never as the bar.

**PRE-REGISTERED READOUT RULE.**

| outcome | condition |
|---|---|
| `SERVED-ADEQUATELY` | `schema_valid_rate == 1.0` **and** `span_fidelity_rate ≥ 0.98` |
| `MARGINAL` | `schema_valid_rate == 1.0` and `0.90 ≤ span_fidelity_rate < 0.98` |
| `NOT-ADEQUATE` | any schema-invalid batch, or `span_fidelity_rate < 0.90`, or no claims at all |

**Deviation, recorded (m-5): the call is OFF-PLANE and COLD-REGISTRY.** It passes
`reference_plane=False` and `known_attributes=[]`, while production sets the reference plane
for the `textbook`/`paper` source types and injects `KNOWN_ATTRIBUTES` from the registry — and
4 of the 20 passages are hinted `paper`. This is the right call shape for a well-formedness and
span probe (it is exactly how a cold corpus is first extracted), but it is a deviation from the
production path and is recorded in the run header as one.

**Stated limitation (do not overread).** This probe discharges VI-5 in full and VI-4 only in
part: it shows whether the extractor emits well-formed, correctly-anchored zh claims. It
does **not** show that the claims are RIGHT — that needs zh silver, which is B6 track 3.
If the probe passes, VI-4 stays partially `[A-TRAIN]` and the record must say so.

---

## 5. P-OCR — VI-6 and VI-7

**Discharges:** VI-6 (zh print OCR quality) and VI-7 (the `repetition_detection` window and
the 4096/8192 page budget on dense zh pages).

**Endpoint:** `km-ocr`, with the production prompt (`prompts/ocr/v2.md` via
`km.ingest.ocr.load_ocr_prompt`), `[ocr].max_tokens` 4096, `temperature` 0.1 and the
configured `repetition_detection` — the same call the pipeline makes.

**Inputs:** `p-ocr/sources/zh_probe_pNN.txt` — 10 zh pages (the first ten extract passages,
each with its section heading, three of them carrying a Markdown table), rendered through the
committed `eval/tools/render_scan_sim.py` with a NEW seed and `--page-cap 1`
(`p-ocr/RENDER.md`). The scan simulator's own `pdftotext` output is the transcript, exact by
construction. **≥ 10 rendered pages are required; the runner refuses below that.**

**The transcript is F5-canonicalized before scoring** (`ocr_silver_align.canonical_text`, the
same function `score_page` already applies to the OCR side; recorded per row as
`silver_canonicalized`). The RU leg needed no such step because its silver WAS the
align/resolve product and arrived canonical; a raw `pdftotext` transcript is not — it carries
hard line wraps inside Han runs, literal `| --- |` separator rows and a trailing form feed,
which cost **CER 0.17–0.22 against a PERFECT transcription** (measured on the committed p01/p08
sources). What survives canonicalization is a **line-wrap floor of 0.3–1.0 % across the ten pages**
(measured at the fold verification: min 0.26 %, median 0.58 %, max 0.98 % on po-04; p01/p08 read
0.38 %/0.55 %) — at most one fifth of the 5.19 % PASS bar, so the bar below still measures the model rather
than the renderer. (A "strip whitespace between Han characters" variant measured WORSE,
0.0157/0.0113, and is deliberately not used.)

**Measurement. CER only.** WER is emitted as `null` with a recorded `wer_reason`: the scorer
tokenizes on whitespace, and Chinese has no inter-word spaces, so a whitespace-split WER is a
degenerate number rather than a weak one (the `ocr_silver_score.py` amendment this phase
lands). Also recorded per page: `finish_reason`, `stop_reason`, `ocr_conf`, output length.

**Baseline — and why this one is historical.** RU simulated-scan **clean-set median CER
0.0173** (n=32; tiers light 0.0062 / medium 0.0521 / heavy 0.0704 / severe 0.2917),
`eval/silver/ocr-fable-ru/rollup-tier.json`, session 61 / D-IMPL-231, trust
`Fable-silver (machine, OCR)`. It is used instead of a same-day control because a same-day RU
control would need RU silver transcription capacity this probe does not have — and because
the RU reading is **like-for-like on substrate**: both are `render_scan_sim` simulated scans.
The session-60 EN figure (median CER 0.013; 0.0012 on clean non-figure pages) is **REAL
scans** and is recorded as context only; comparing zh scan-sim against it would import the
substrate confound the S61 review already flagged.

**PRE-REGISTERED READOUT RULE.**

| outcome | condition |
|---|---|
| `SERVED-ADEQUATELY` | median CER ≤ **3 ×** the RU clean-set median (≤ 0.0519) **and** zero `repetition` / `length` finishes across the 10 pages |
| `MARGINAL` | median CER ≤ **6 ×** the RU clean-set median (≤ 0.1038) |
| `NOT-ADEQUATE` | above that, or no page scored |

The 3× band is deliberately generous: the RU number is a 32-page clean-set median and this
is a 10-page probe, so anything inside 3× is "same order", which is the decision B6 needs.
**VI-7 has its own readout, separate from the verdict:** any `finish_reason == "length"` at
`max_tokens=4096`, or any `repetition` stop, is a REPORTED FINDING that the token budget or
the repetition window needs a zh-specific value — that is what VI-7 asked, and it is answered
by the distribution whether or not the CER bar is met.

---

## 6. P-GENERATE — VI-9 (answer composition + citations) — SITTING 2

**Discharges:** VI-9 ("Qwen3.6-35B-A3B produces fluent zh answers and preserves citation
markers when generating zh").

**Endpoint:** `km-generate`.

**PRECONDITION — `zh` MUST BE IN `[languages].active`, and the runner enforces it.**
E8's A3 (the Han-aware letter test) is deployed and is necessary but NOT sufficient: the
binding piece is the SENTENCE SPLITTER, and `post_checks._build_split_pattern` builds its
no-space (Han) branch from the **active** codes only. Measured: with `active = {en, ru}` the
string `"AES-256 的轮数为 14。AES-192 …少两轮 [1]。"` passes `citation_check` as `ok`
(vacuous — the paragraph never splits, so nothing is assertive); with `active = {en, ru, zh}`
the same string FAILS and names the uncited sentence. `cmd_generate` therefore asserts
`"zh" in km.common.lang.active()` and exits with that explanation otherwise; the active set
it saw is recorded in `scored.json`. If B1 has not landed at sitting 2, this probe does not
run and VI-9 stays `[A-TRAIN]` with that reason recorded.

**Inputs:** `p-generate/queries.jsonl` — 30 zh queries with EN glosses, each with three
numbered context sources drawn from the pack's pairs (gold first). No database is touched:
the probe composes over the pack's own cite blocks and runs the REAL deterministic
`citation_check` over the answer.

**Measurement.** Per query, two arms in the same sitting: the zh arm (zh question, zh
sources) and the EN control (EN question, EN sources, identical structure). Recorded:
`citation_fail_rate` per arm, and the fraction of zh answers that are Han-dominant (the
language policy: answers in the query language).

**PRE-REGISTERED READOUT RULE.** `SERVED-ADEQUATELY` iff
`zh_citation_fail_rate ≤ en_control_citation_fail_rate + 0.05` **and** at least **27 of the
30** zh answers satisfy the answer-language clause. Otherwise `NOT-ADEQUATE`.

**The answer-language clause, and why it is shaped this way.** An answer counts as Chinese
when its **character-level** Han share (`km.common.lang.script_shares`) is `≥ 0.30` **and**
its Cyrillic share is exactly `0`. Latin is deliberately not vetoed: identifiers, standard
designators and SI units are Latin inside perfectly correct Chinese. The obvious alternative —
`dominant_script(answer) is HAN` — is the WRONG instrument here, because it weights by word
units and therefore scores identifier-dense but perfectly Chinese answers as LATIN (measured:
`"HMAC 的 B 为 64 字节，MD5 的 L 为 16 字节，SHA-1 的 L 为 20 字节 [1]。"` → LATIN 0.50;
`"FIPS 186-5 允许 Ed25519 和 Ed448 [1]。"` → LATIN 0.73). Nine of the 30 generate queries are
crypto/network items of exactly that shape, so a per-answer-perfect bar would be unreachable on
a GOOD model. The bar is a **count, not a rate**, for the same reason: a short,
designator-dominated answer can sit just under the share threshold (the second example above is
0.27 at character level), and 3 of 30 slack absorbs that without hiding a model that answers in
the wrong language. **The per-answer script shares are recorded in `raw.jsonl` whatever the
outcome**, so the clause can be re-read against the actual distribution afterwards — reading is
allowed, moving the bar is not.

**Stated limitation.** The composition path here is a faithful but SIMPLIFIED stand-in for
`km.retrieval.composer` (no router, no retrieval, no page cites, no tension callouts). It
measures whether the model preserves citation markers when generating zh; it does not
exercise the composer's own machinery, which is B5's business.

---

## 7. Appendix-A discharge map

| Probe | D3 verification items | Appendix A class |
|---|---|---|
| P-EMBED | VI-1 (ingestion half in sitting 1, retrieval half in sitting 2) | class 1 |
| P-VISUAL | VI-2 | class 1 |
| P-RERANK | VI-3 | class 1 |
| P-EXTRACT | VI-5 in full; VI-4 **in part** | class 1 |
| P-OCR | VI-7 in full; VI-6 **in part** | class 1 |
| P-GENERATE | VI-9 **in part** (and only if zh is active) | class 1 |
| — | **VI-8** (Fable can adjudicate zh) — NOT discharged here; needs the dual-blind pilot | class 8 |

**The three "in part" rows, with the uncovered half named (M-5).** A class-1 item is
discharged only as far as its members are, so each of these must be recorded as still
`[A-TRAIN]` for the named cell:

* **VI-4** — "extracts zh at RU-or-better QUALITY". Covered: well-formedness under constrained
  decoding, and span anchoring. **Not covered: correctness** (recall/precision), which needs zh
  silver — B6 track 3.
* **VI-6** — "strong on Simplified print; **handwriting / Traditional / vertical / dense
  tables** are the weak cells". The pack is ten Simplified-print pages rendered from digital
  text, three carrying a small Markdown table. **Not covered: handwriting, Traditional
  characters, vertical typesetting, and genuinely dense tables** — i.e. all four of the cells
  VI-6 actually names as weak. What this probe answers is the easy half: is Simplified print
  served at all, and at roughly what CER.
* **VI-9** — "produces **fluent** zh answers AND preserves citation markers". Covered:
  citation-marker preservation (deterministically) and answer language. **Not covered:
  fluency**, which nothing here measures and which no deterministic check can.

Every class-1 item that this pack does not discharge with a number must be recorded as still
`[A-TRAIN]` **with the reason**, per the phase's exit criteria. Appendix A of the delivered
E4 report is amended **by citation in the addendum**, never mutated.

---

## 8. What would invalidate a reading

Named in advance, so a bad sitting is recognised as one rather than reported as a result:

* An alias answering on the wrong family (an embed alias probed on chat, or vice versa).
* A visual-embed dimension other than 1024 — a different vector space, not a worse one.
* A cache hit on a bust-able route: `scored.json` records `cache_posture` **per route it
  used** rather than asserting a blanket flag. `/embeddings`, `/chat/completions` and `/rerank`
  all carry `cache:{no-cache}`. `/vllm/embeddings` (the visual image route) **sends no cache
  key at all** — the client method has no `extra_body` — and whether the gateway caches that
  passthrough is UNVERIFIED from this repo, so P-VISUAL re-embeds one image and records
  whether the second vector is bit-identical and how the latencies compare. Identical vectors
  with a much faster second call would mean the visual reading is a cache artifact; identical
  with the same latency is just a deterministic model.
* `[extraction].guided_json_enabled` false during P-EXTRACT.
* Fewer than 10 rendered OCR pages, or a render whose transcript did not come from the same
  PDF as the raster.
* P-GENERATE run from a checkout where `zh ∉ [languages].active` — the citation-fail rate
  is then vacuous by construction (the runner refuses, but a hand-edited runner would not).
* Any edit to this file's bars after a sitting has produced numbers. If a bar turns out to be
  wrong, the correct move is to record the reading against the bar as written **and** file the
  bar's defect — never to move the bar.
