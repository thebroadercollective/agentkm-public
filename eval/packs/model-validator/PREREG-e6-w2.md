# E6 window 2 (`w2-retrieval`) — PRE-REGISTRATION

## Rev 1 **DRAFT** (2026-09-11, session 81) — **NOTHING HERE IS PINNED**

> **STATUS: DRAFT.** Every threshold below is a **FORM** plus the construct argument that must
> stand behind it — never a value. `bars-w2-retrieval.toml` ships `pinned = false`, `pin_tag = ""`
> and an **empty** overlay (`oi144-scope/aliases-overlay-w2-retrieval.json` == `{}`), and
> `test_windows.py` enforces that no unpinned file is mistakable for a pinned one. This window is
> pinned at its own D-IMPL-183 pre-execution review, in a commit carrying the annotated, **pushed**
> tag **`e6-pin-w2-retrieval`**, AFTER its incumbent baseline exists and BEFORE any candidate
> `arm-register`.
>
> **Hard dependency:** this window's bars are pinned **on the OI-341 Fable-silver retrieval/task
> pack** — `docs/plans/session-81/oi341-fable-silver-retrieval-task-plan.md` **§13** and
> `eval/packs/retrieval-silver/PREREG-oi341.md` **§6b**. Both are themselves **Rev 1 DRAFT, NOT
> PINNED, NOT RUNNABLE**, and the pack does not exist yet (pool sha, silver sha, pack identity and
> serving pin are all `TBD`). **This draft cannot be pinned until the OI-341 pack is assembled,
> scored once on the incumbent, and PREREG-oi341 Rev 1 is itself pinned.** §4 below was
> **reconciled against those two files on 2026-09-11** and names their metrics, rules and refusals
> rather than paraphrasing them.

**Authority.** R22 (D-IMPL-252, session 73): the owner ratified **NO-SWAP for ingestion** and
**DEFERRED the qwen38-27b candidate's GENERATION role, and window 2 as a whole, to post-E-final**.
E-final closed 2026-09-11 (R31 / D-IMPL-276) and the system is in `[system].phase = retrieval`, so
window 2's trigger has fired. Owner ruling (D7), session 81: **window 2 runs at the NEXT retrieval
window with its bars pinned on the OI-341 pack.**

---

## 0. Standing rules that bind every arm

Carried **verbatim in force** from `PREREG-e6.md` §0 and `PREREG-e6-1b.md` §0 — not re-derived, and
not weakened by the change of plane. The ones that change meaning in a retrieval window:

| rule | how it is enforced here |
|---|---|
| Nine LiteLLM stable names only; never vLLM directly (NFR-1) | window 2's aliases are `km-generate`, `km-embed-text-retrieval`, `km-embed-visual-retrieval`, `km-rerank`. **The candidate is served behind `km-generate`** — the production alias, by the owner's serving project |
| Probe by FAMILY | `km-generate` via chat; the two retrieval embedders via `/embeddings`; `km-rerank` via `/rerank`. A chat probe of an embed alias is the caller's error |
| Cache-bust every gateway measurement (OI-57) | **critical in this window**: a retrieval/answer measurement is exactly the shape LiteLLM caches. `extra_body={"cache": {"no-cache": true}}` on every generate call; `cache_posture` recorded per route |
| Dispatcher admission (D-IMPL-217) | the generate arm self-admits via `/acquire`; per-ENGINE cap 8 — **except `km-generate`, raised to 12 for this window by owner ruling R6 (act 13, 2026-09-14, session 87)**, km.toml `[dispatch.engines]."km-generate"` `cap = 12`; embeds exempt. **The raise only binds once `km-dispatch` is restarted**, so §1's **refusal 15** compares the width a soak claims against the cap the live dispatcher reported |
| The PRODUCTION path, never a reimplementation | answers come from the live `/ask` composer path through `km.evalx.adapters_live_task` / `adapters_live_retrieval`, called exactly as `km-eval run` calls them |
| Every number carries its trust label | **`fable-silver-real`** for every OI-341-derived number — a parity/consistency claim, never human truth (D-IMPL-226/228). There is **no human real gold** (D-IMPL-226) |
| Empty denominators are `None`, never `0.0` | ⚠ and in this window that rule has a **named victim**: OI-341 (b) — `retrieval_recall_min 0.0` and `task_fact_score_min 0.1328` at E-final meant *the gold documents are not in the corpus*, not *the system failed*. See §3 |
| Partial legs VOID | `n_items_scored < n_items`, non-empty `excluded_items`, `units_failed > 0`, a mid-leg identity change, an absent `units_failed`: **WITHHELD, never rendered as a bad score** |
| Lane dry-run timings are NON-EVIDENTIAL | latency (§4.3) is read **only** from the controller's serial re-run, on an otherwise idle plane |
| Byte parity is an INVALID gate (OI-69) | nothing compares answer bytes between arms |

**Phase.** Every leg runs with `[system].phase = retrieval`, so `config.generate_model()` resolves
to `km-generate` and both embed resolvers to the `*-retrieval` aliases. **The phase is not
switched during the window.** After any phase switch, `embed.canary` FAIL rows inside the 24 h
window are **transition rows** (OI-368) — recorded, never investigated.

**`[D-IMPL-243 #1]` still governs the claim-plane question:** one weights identity — the winning
extraction model is what the owner serves as `km-generate`. Round 1b ruled **NO-SWAP for
ingestion**, so window 2's candidate is **not** an extraction candidate riding through: it is a
generation-role candidate on its own, and a SWAP here would *break* the one-weights-identity
assumption rather than satisfy it. **§7 owns that consequence, and it is an owner decision.**

---

## 1. The arms

| arm | what is served behind `km-generate` | when it is scored |
|---|---|---|
| **INCUMBENT** | today's production generation weights | **the OI-341 leg IS the incumbent arm — RUN AS ONE.** See the box below: it is not a matter of copying its files in. **Soak WAIVED by owner ruling R11**, carrier `--soak-waived-by-owner R11` |
| **CANDIDATE** | `qwen38-27b` (the round-1b candidate), served under the PRODUCTION `km-generate` alias by the owner | after `arm-register`, after `pinned_utc` |

> ⚠ **D7 says the incumbent baseline is the OI-341 leg's own run — and an E6 arm is not a folder of
> files, it is a REGISTERED bracket.** `scorecard.py`'s `_load_record(paths_incumbent, …)` requires
> an incumbent `ArmRecord` in the window's run root, `arm-register` exits 7 without a soak BOUND to
> this window/arm/serve, and every incumbent number must be stamped BEFORE `pinned_utc`. Copying an
> unregistered leg's scored files into `…/w2-retrieval/incumbent/` therefore either refuses — or,
> worse, gets "fixed" by registering the arm after the fact with a soak that never bracketed its
> legs. Two consistent readings of D7; **pick at the pre-execution review, default (A)**:
>
> * **(A) DEFAULT — run the OI-341 leg AS the registered w2 incumbent arm.** `soak` → `tier0` →
>   `arm-register` FIRST, then the retrieval and task legs inside that bracket, in the w2 run root.
>   This is D7 read literally and costs nothing extra when OI-341 and window 2 fall in the same
>   serving window — which is the expected case, since both need the retrieval set served.
> * **(B) FALLBACK — only if the OI-341 leg has ALREADY run unregistered.** Window 2 re-runs the
>   incumbent legs inside its own bracket on the SAME frozen pack, and the earlier OI-341 run serves
>   as the pack's validation run and the source of every bar's **(c)** — never as the baseline.
>
> Under **both**, the pack is identical across arms (§13 point 1) and the recorded pack sha is the
> same. What differs is only whether incumbent model time is spent once or twice.

**Serving contract (`[M11][N2]`, carried).** The candidate is served under the production alias
with the weights swapped by the owner's serving project. Then, and only then: every served engine
answers `/v1/models` **and** production `km` is job-idle → `sudo systemctl restart
km-dispatch.service`, which re-baselines the engine fingerprint. A swap under a RUNNING dispatcher
returns `drift == "weights"` ⇒ permanent affinity pin + `DISPATCH_ENGINE_MISMATCH`, which changes
placement between arms and therefore changes the measurement.

**Five-key attestation, carried from round 1b (D-IMPL-248):** `arm-register --soak-minutes <N>`
with `{vllm_build, served_name, quantization, max_model_len, max_tokens_cap}`; **exit 7 without a
passing soak BOUND to this window/arm/serve; exit 3 on an unserved attested alias.** — EXCEPT the
INCUMBENT, whose soak is WAIVED by owner ruling R11 (2026-09-14, session 87); carrier
`arm-register --soak-waived-by-owner R11`, recorded on the arm as `soak_waiver`; refusal 15 is
carried for the waived arm by the registration-time dispatcher cap read. **That cap is read AT
REGISTRATION, so a later `km-dispatch` restart is not seen by this door — the same gap the soak
itself has (its `engine_caps` is the BEFORE snapshot); the operator re-reads `/status` before the
first leg.** On this window `arm-register` also crosses the attested `served_name` against the
`[OPEN-10]` pin's `km-generate` weights (each engine's own `/v1/models` root), exit 7 — the
dispatcher reports no weights on a generation plane, so without it the attestation is compared to
nothing; a pin with NO `km-generate` weights refuses too (fail-closed), which normally refuses one
door earlier at exit 4. Identity is
read independently by Tier 0 before registration and before AND after every leg; a mid-leg move
VOIDS the leg.

**The soak (§9 of `PREREG-e6-1b.md`, thirteen refusals) is CARRIED, with its load re-formed for a
generation window** — `[OPEN-2]`. Its down-count stays a **pkey-bracketed `km.audit_log` read**;
never a `ts`/`action` scan (OI-201).

**The generation door's FOURTEENTH refusal — the empty-answer bound (OI-409).** Added here **by
citation of owner ruling R6** (act 13, 2026-09-14, session 87 —
`eval/reports/session-87/owner-rulings.md`), which this document may still take because it is
**UNPINNED**: there is no `e6-pin-w2-retrieval` tag, so §9's `[OPEN-2]` is being discharged, not
edited after a freeze.

> **Refusal 14 (generation plane only).** The soak tallies `LLMEmptyAnswer` **separately from
> transport failures**, as `requests.empty_answers`, and refuses when that count exceeds
> `floor([soak].empty_answer_max_fraction × requests.generate)`. A record that does not carry the
> separate tally is **malformed** — an unread count is not a zero count, and on a pre-OI-409
> artefact an absent key would otherwise read as "no empties".
>
> **Refusal 7 is NOT relaxed.** It remains the WEDGED-serve door — the only door a 408-answering
> serve fails — and on this plane it refuses **transport** failures only. The two classes are
> counted apart because they are different findings: at the production 51,465-token turn (whose
> size R6 KEEPS) a request can spend the whole 8,192-token reasoning budget on the trace and come
> back EMPTY at `finish_reason: length`, which `km.common.llm`'s D-IMPL-13 defence raises after one
> retry. That is a property of the PROMPT SIZE this soak chose, not of whether the serve held under
> load, and folding it into the wedged-serve door would have made a 120-minute soak refuse for the
> wrong reason (both session-86 dry runs recorded 1 of 8).
>
> ⚠ **`empty_answers` is the D-IMPL-13 CLASS, not "every empty answer".** An answer that comes
> back empty at a `finish_reason` other than `length` is returned as `""` by
> `LLMClient.generate` without raising, and is counted `ok` by both tallies. Nothing in this
> window reads a `stop`-empty; do not read `empty_answers` as a completeness census.
>
> The bound is **`empty_answer_max_fraction = 0.25`**, pre-registered in
> `bars-w2-retrieval.toml [soak]` with the other three act-13 numbers — 2× the measured 0.125 and
> still low enough to refuse a serve that has stopped answering usefully at all. It is a FRACTION:
> `bars.load` refuses a value above 1.

**The generation door's FIFTEENTH refusal — the dispatcher's own cap (Fable round-1 MAJOR-1).**
Added here **by citation of R6 consequence (a)**, on the same unpinned footing as refusal 14.

> **Refusal 15 (generation plane only).** The soak refuses when the live dispatcher snapshot's
> `engine_caps["km-generate"]` is **absent, unreadable, or below the recorded `generate_width`**.
>
> Every load thread self-admits through `/acquire` (OI-390), so a 12-wide pool against an engine
> the dispatcher admits **8** on is an **8-wide load with four threads sitting in the admission
> queue** — and without this door the artefact records `generate_width: 12` beside
> `engine_caps: {"km-generate": 8}` and passes all fourteen other refusals. That is the
> `[OPEN-2]` failure class exactly: a record asserting a load the plane never held.
>
> Before R6 the case could not arise (ruled width 8 = cap 8). The raise to 12 opens it, and R6
> consequence (a) — *"the cap … landed only AFTER run 3′ + repeat′ have driven and BEFORE the
> incumbent bracket, so BOTH arms run under cap 12"* — was prose with no mechanism behind it;
> D-IMPL-191 requires a NON-MODEL one. The door reads the **snapshot**, never km.toml: a config
> file says what the dispatcher will admit after its next restart, and the failure mode being
> closed is precisely a restart that did not happen.

**Act 13 is RULED (R6) and lives in `bars-w2-retrieval.toml [soak]`:** `generate_width = 12`
(owner-raised from the recommended 8, and **the `km-generate` per-engine dispatcher cap is raised
to 12 with it**, km.toml `[dispatch.engines]` — both arms therefore also need `--max-num-seqs 12`
on the serve), `applied_load_floor = 0.1` (the RATE form of "12 completed requests per width slot
over the 120-minute hold": `ceil(0.1 × 12 × 120) = 144`), `attested_engines = 4`,
`empty_answer_max_fraction = 0.25`. The floor is an APPLIED-LOAD floor and never a speed bar —
throughput keeps its pre-registered home in `[tier2]`.

**Arm order, carried from round 1b (D-IMPL-248):** `soak` (writes ONLY `soak.json`) → `tier0` →
`arm-register --soak-minutes N` → legs → `ceiling_probe.py --all` between the incumbent's LAST leg
and `pinned_utc` → pin — EXCEPT the INCUMBENT, whose soak is WAIVED by owner ruling R11
(2026-09-14, session 87); carrier `arm-register --soak-waived-by-owner R11`, recorded on the arm
as `soak_waiver`; refusal 15 is carried for the waived arm by the registration-time dispatcher cap
read. So the INCUMBENT's order is `tier0` → `arm-register --soak-waived-by-owner R11` → legs →
`ceiling_probe.py --all` → pin, with no soak leg at all.

---

⚠ **AMENDED BY CITATION 2026-09-15 (session 89, owner rulings S89-R2/S89-R3 — `eval/reports/session-89/owner-rulings.md`):**
after act 15 ruled **NO-SWAP now** on the `qwen38-27b` bracket, a **SECOND candidate arm `qwen38-27b-low`** — the same
weights and serve recipe with Qwen 3.8's serving-side reasoning effort at "low" (the first arm ran at "medium"), soak
WAIVED under S89-R3 via a reviewed `SOAK_WAIVERS` row — runs every window-2 leg in the same run root against the same
incumbent baseline, k = 8, same grader/rubric/canary set. **Post-pin and report-only**: the pinned pair is untouched;
the harness cannot read the effort setting (the identity is the weights root; fingerprint and probe read identical),
so the arm is distinguished by label, attestation NOTE and `registered_utc` only, operator-asserted.

## 2. Pool validity — the one structural rule of this window

> **A GENERATION swap keeps the OI-341 pool valid. ANY retrieval-stack change forces a re-pool.**

The OI-341 pack is (per its plan) a set of **queries + blind Fable relevance judgments at chunk
level with char spans**, plus **reference answers with citations**. The judgments are about
*chunks in the corpus*, not about what any model said. So:

* swapping the **generation** weights behind `km-generate` changes the ANSWER, not the candidate
  pool the answer was composed from ⇒ the relevance judgments still describe the same objects and
  every retrieval-side metric stays on one scale;
* changing **anything in the retrieval stack** — `km-embed-text-retrieval`, `km-embed-visual-retrieval`,
  `km-rerank`, the HNSW build state, `retrieval.hnsw_ef_search`, the RRF weights, tau, or the
  lexical arm (OI-364's relaxed-FTS A/B) — changes **which chunks are candidates at all**, so the
  pool the judgments cover is no longer the pool being scored. **That is a re-pool — the pack must
  be re-pooled AND the affected judgments RE-LABELLED** before it can score that arm (the pooling
  bias of the plan's §2.4, stated there as a pre-registration), and it invalidates every
  retrieval-side bar pinned on the old pool.
* **one pack, both arms, no re-draw and no re-labelling BETWEEN arms** (§13 point 1). **Record
  which pack sha window 2 used** — §13's closing sentence, and the only durable answer to "was
  this the re-pooled pack or the original one?".

**Consequences, pre-registered:**

1. **No retrieval-stack change may land between the OI-341 leg and this window's candidate legs.**
   The controller asserts this at `arm-register` time from the identity reads and the config diff;
   a difference is exit 4, not a caveat.
2. **OI-364's relaxed-FTS A/B and any tau or arm-weight re-pin happen BEFORE the OI-341 pool is
   drawn, or AFTER this window closes — never between** (OI-341 (c) says the same thing from the
   other side).
3. `[m5]`'s attribution conditions (`PREREG-e6.md` §8) are carried in full for any future
   embedder/reranker window: identical reranker + family probe, identical HNSW build state
   (REINDEX both arms or neither), identical `hnsw_ef_search` and copied `km.config` overlay,
   `dimensions=1024` passed explicitly and recorded, and the scorecard **must state** that FTS +
   RRF dilute an embedder delta. **None of that applies to a generation-only swap** — which is
   precisely why this window is scoped to generation.

---

## 3. The membership pre-flight — a REFUSAL, not a caveat (OI-341 Bars 1 and 2, carried)

**OI-341's founding finding:** the Wave-2 synthetic `retrieval` and `task` gold anchors **0 of 35**
documents in the real manifest, so the suites scored a loud `0.0000` that meant *no gold*. **That
is NO READING, not a failure.**

**Carried from PREREG-oi341 §4 Bars 1–2 and §5 refusal 6 — and they are TWO instruments, not one**
(its review r1 m11), which this window must not merge:

| instrument | question | where it runs | metric |
|---|---|---|---|
| **pre-flight** | are the gold's anchor `doc` strings present in `[intake].manifest_path`? | `km.evalx.membership.membership_report`, **before the adapter** | manifest membership |
| **the bar** | do the judgments VERIFY at their recorded canonical offsets? | the adapter's mapping report | `gold_located_fraction` (retrieval) / `task_membership_fraction` (task) |

**Manifest membership ≠ ingested** — the 21 quarantined documents are in the manifest and the 2
`eml_attachment_children` are not — so the two denominators are never quoted interchangeably. The
§G.10 demonstration in numbers: **35 anchor documents, 0 present** *and* **189 judgments, 0
located**.

**Window 2 uses both as its per-arm pre-flight**, at OI-341's floors (proposed **0.95**, `TBD`
against the assembled pack, which should read 1.0). **R7 is RULED (owner, session 81): the collapse
REFUSES — `exit 3`.** An arm reading below the floor **is not a worse arm, it is an UNMEASURED
one**: the scorecard **WITHHOLDS**, exactly like a VOID leg, and it never reads as a candidate win
or a candidate loss.

The harness rider of OI-341 (b) is a **precondition of this window**: `GateSkip`'s
"SKIPPED (unmeasured)" state extended to the retrieval and task gates with a **distinct gate name**
— never a numeric `0` — plus the run-manifest pre-flight in `km-eval run` (its loader refusal, R2,
fires **before** the adapter).

⚠ **A question deliberately carrying `required_citation_docs = []`** (PREREG-oi341 §3 rule 4) is
**excluded from the task denominator, never scored as a miss**. Carried verbatim; a window-2
scorer that counts it as a miss is measuring the pack's authoring, not the arm.

---

## 4. The bars — FORMS, with construct validity (a)–(d) each

The **construct-validity rule (owner, session 70)** binds every bar: (a) what property of the
MEASURED THING moves it; (b) what else moves it; (c) its ceiling/floor under the arms' REAL
emissions, computed from frozen logs by a **committed script**, never assumed; (d) evidence it
separates a known-better from a known-worse case. **A bar without its (c) computed before the pin
is report-only.** E6 window 1 is the standing lesson (OI-287/288).

⚠ **None of the metric names below exist in `bars-w2-retrieval.toml` today.** That file is the
ingestion template with `task_language_policy_violations` window-scoped; `bars.inert_bounds` must
stay a subset of `bars.SHIPPED_INERT`, so **adding these bounds is a harness change**, listed as
`[OPEN-1]`.

⚠⚠ **And PREREG-oi341 §13/§6b's load-bearing half binds here: "run 1's report-only verdict does
not transfer into window 2 as a bar."** Bars 3 and 4 of that pack are **REPORT-ONLY on run 1**, so
this window may not simply promote them. Each bar below owes **its own** (a)–(d) **on its own
reading** — a number being available is not a number being gateable. Where the pack's own (c) is
uncomputed, the window-2 bar is report-only until it is computed.

**Metric names are the pack's, verbatim** (PREREG-oi341 §2/§3): `recall_at_k` (pooled, macro per
`pair` then macro over queries, `k = 10`), `fact_score` (regex coverage of `expected_facts`),
`provenance_score` (**set coverage of `required_citation_docs`** over citations whose canonical span
resolves to a **raw** span), `tension_score` (**structurally 0 — report-only**),
`gold_located_fraction`, `task_membership_fraction`, `gold_mapping_failures`,
`zero_relevant_queries`.

### 4.1 `task_fact_score` — GATED **only if (c)/(d) clear**, `abs-delta` vs the incumbent

* **form:** macro `fact_score` over the OI-341 task set, candidate − incumbent ≥ bound, **paired
  over identical questions on the identical frozen pack** (PREREG-oi341 §3 rule 9).
* **(a)** whether the composer, on the SAME retrieved candidates, states the facts
  `expected_facts` names.
* **(b)** the pack's own list, carried: **regex authoring style** (a loose regex inflates it, a
  tight one deflates it), **answer length**, the composer's **post-check strip** (7 of 31 §G.10
  answers shipped with sentences removed — **OI-369**), retrieval itself, and the composer prompt.
  **A 27B is longer-winded than an 8B under the same prompt**, and a coverage-rewarding scorer
  reads that as quality — `[OPEN-3]` owns the length control.
* **(c)** ⚠ **OWED.** The pack asserts at assembly time that every expected fact is present in some
  retrievable chunk, which is what makes `fact_score`'s ceiling 1.0 at all; the window's floor is
  the incumbent's own macro reading from the OI-341 run. **km.toml's `task_fact_score_min = 0.70`
  is a SYNTHETIC-gold floor (D-IMPL-176) and must not be carried onto this pack** — and
  PREREG-oi341 §3 **rule 10** forbids re-pinning it from run 1 in either direction.
* **(d)** the pack's Bar 4 records (d) as **untested on this substrate**. Until a known-better /
  known-worse answer pair separates on it, this bar is **report-only**. This is not a formality:
  gating an untested scorer is exactly the E6 window-1 failure.

### 4.2 `task_provenance_score` — GATED **only if its ceiling is computed first**, `abs-delta`

* **form:** macro `provenance_score` — **set coverage of `required_citation_docs`**, over citations
  whose canonical span resolves to a **raw** span (NFR-5). Questions carrying
  `required_citation_docs = []` are **excluded from the denominator** (§3).
* **(a)** whether the shipped answer cites the documents the fact is not obtainable without.
* **(b)** ⚠ **the 22-citation cap (12 chunks + 10 pages, OI-370) MECHANICALLY BOUNDS this metric**
  whenever |required documents| approaches it; plus the post-check strip (OI-369), answer length
  and retrieval.
* **(c)** ⚠ **OWED, and it is computable exactly before the run** from the pack and the cap — do
  that, or the bar is a bar on the cap. ⚠ **Do NOT confuse this with
  `provenance_verified_fraction`**, which read **1.0** at §G.10: that is the share of EMITTED
  citations that resolve byte-exactly (a deterministic invariant-1 reading at the answer surface,
  reported beside this metric and **never merged with it**), not coverage of the required set.
* **(d)** untested on this substrate, per the pack's Bar 4. **Report-only until (c) and (d) land.**
* **Report beside it, always:** `provenance_verified_fraction`. A candidate that cites more
  documents but fabricates a span is caught there, deterministically, and that reading **is**
  gateable as an `abs-min` — it is the one metric in this window with a genuine NON-MODEL
  enforcement mechanism behind it.

### 4.3 `answer_language_violations` — GATED `abs-max`, zero-tolerance, once its instrument lands

* **form:** the count of answers whose **EMITTED** language differs from the query language.
* **(a)** the language policy: *answers in the query language* (CLAUDE.md; a standing invariant).
* **(b)** ⚠ **the instrument, and this is OI-341 (c) / R-21's finding**: E-final's "29/31" measured
  the **ROUTER's** `query_language` against the seed label, and `answers.answer_language` is
  **copied from the router** — so **nothing measured the emitted answer**. A bar read off that
  field is a bar on the router agreeing with itself.
* ⚠ **THE GATE'S MECHANISM IS `tier2.language_policy_count`, and there is no choice about that
  much.** D-IMPL-191 requires a **NON-MODEL** mechanism behind every zero-tolerance rule, and of
  the two candidate instruments only one is non-model:
  * **`eval/tools/model_validator/tier2.py::language_policy_count`** — `dominant_script` vs
    `script_of_code` through `km.common.lang`. **Script-level, no model in the loop.** This is the
    gate. Its own honest limit is recorded with it (`comparable: false` once a second Latin-script
    language is activated — script cannot separate `en` from `de`).
  * **`km.ingest.langdetect.predict_top_label`** — named by the pack's rule 8, and it **calls the
    lid.176 fastText MODEL** (`langdetect.py:361-375`, `_get_model().predict(...)`). It is the
    FINER reading and the right **reported second witness**; it is **not** a non-model mechanism,
    and an earlier draft of this section said it was. Corrected (review r1 MAJOR 2).
* ⚠ **Reconciliation owed (`[OPEN-4]`), and it is about the SPLIT, not about which is better.**
  `bars-w2-retrieval.toml` already carries
  `task_language_policy_violations = {… file = "tier2/task.json", metric = "language_policy.mismatches",
  window = "w2-retrieval" …}` — i.e. the toml already points at the non-model instrument. The pack's
  rule 8 points at the model one. **Two instruments for one bar is how a verdict becomes
  unauditable.** Before the pin: the **gate** reads `language_policy_count`; `predict_top_label` +
  the plan §4 pre-clean is the **reported second witness**; the pack's rule 8 and the toml bound are
  reconciled to that split in both documents. Today the leg records
  `language_policy.status = "not_measured"`, which the scorecard reads as **UNMEASURED and therefore
  WITHHELD, never as a passing check**.
* **(c)** ⚠ **OWED, and computable TODAY** over the 31 frozen §G.10 answers (the pack's own §6
  before-run item) — **and it must be computed for the GATING instrument**
  (`language_policy_count`), not only for the witness: short answers, mixed-script technical answers
  and quoted source spans all move a *script-share* reading, so compute that instrument's
  false-positive rate on the frozen answers before pinning zero. Report the witness's rate beside
  it; where the two disagree, the disagreement is the finding.
* **(d)** ⚠ **OWED: the pack's before-run list names a MIS-LANGUAGED CONTROL.** A Russian query
  answered in English is the known-worse case and the metric must catch it on frozen emissions
  before this bar is pinned.

### 4.4 `post_check_strip_rate` — **REPORT-ONLY**, and deliberately so

* **form:** the share of answers on which the post-check's last-resort
  `strip_and_flag` path fired.
* **(a)** how often the generated answer carried an unsupported claim the deterministic post-check
  had to remove.
* **(b)** everything: the composer prompt, the retrieval pool's coverage, answer length, the
  abstention vocabulary, the fence/table handling. It is **more sensitive to the implementation
  than to the model**, which by the session-70 rule makes it **not a criterion**. It is recorded
  because a large movement is diagnostic — a candidate whose strip rate triples is telling you
  something even though the number cannot decide anything.
* **(c)/(d)** not required of a report-only row, and it stays report-only precisely so they are
  not faked.

### 4.5 Latency against NFR-4 — **REPORT-ONLY**, with one gated floor

* **NFR-4 (Requirements §, line 73):** point-path answers begin streaming within **~10 s** and
  complete typical answers within **~60 s**; synthesis may take longer but must stream progress.
  **The spec itself says "Targets, to be confirmed in Phase 0 benchmarks; not hard gates."** So
  NFR-4 is reported, never gated — quoting it as a gate would invent a requirement.
* **form:** TTFT (send → first token) and total completion, medians and p90, from
  `km.evalx.decode_bench`'s `ttft_s_median` and the gateway ledger's `ttft_ms`.
* **the ONE gated latency row:** an `abs-max` on TTFT **p90**, pinned from the incumbent's own
  reading plus a tolerance — because a 27B behind the same alias is the single most likely source
  of a user-visible regression, and unlike NFR-4's absolutes a candidate-vs-incumbent delta is a
  real comparison. `[OPEN-5]` fixes the tolerance.
* **(a)** the served model's prefill cost at the production prompt shape — the one latency term a
  weights swap actually moves.
* **(b)** co-residency, the retrieval stack's own latency, prompt length, streaming buffer size,
  and whether anything else is served. Read on an **idle plane, serially, by the controller**.
* **(c)** the incumbent's real TTFT p90 distribution over the OI-341 queries, computed by
  `[OPEN-5]`'s committed script from the frozen gateway-ledger `ttft_ms` rows — **not** NFR-4's
  10 s, which is a target rather than a measured ceiling. **Until `[OPEN-5]` lands this row is
  report-only like every other bar without its (c)** (§4 preamble).
* **(d)** ⚠ **OWED.** The round-1b **throughput** leg is the available known-slower/known-faster
  case: the same metric family separated 0.491 from the 0.5 bar there. Demonstrate the separation
  on THIS metric before pinning — a p90 over ~31 queries is a thin tail, and a bar on a thin tail
  reads sampling noise as a regression.

### 4.6 Carried from the ingestion windows, UNCHANGED in force

`[tier3].failed_jobs_max` and `[tier3].advisory_rate_delta_max` (a generation swap should move
neither; a movement is a flag, and `tier3_flag_blocks_swap = true`), and every VOID rule of §0.
`[verdict].swap_requires_scope_rating = "HIGH"` and the scope probe itself are **ingestion-window
constructs and do not apply here** — `[OPEN-6]` must state the window-2 verdict rule as data in
`bars-w2-retrieval.toml [verdict]` rather than inheriting the ingestion one.

### 4.7 Pooled `recall_at_k` — **REPORT-ONLY here, and a TRIPWIRE, never a bar**

The pack's Bar 3 is report-only on run 1 and its (c) says why: **pooled recall is 1.0 by
construction** for any query whose only relevant judgment is the subject seed and whose seed is
retrieved, so the ceiling is an artefact of the DRAW, not of the stack; and (d) is unproven —
there is no known-better/known-worse retrieval pair on this corpus.

In window 2 it is weaker still: **a generation swap cannot move retrieval recall at all.** So the
reading has exactly one job here — **it must NOT move**. A movement is a **tripwire on §2's
pool-validity rule** (something in the retrieval stack changed between the arms), not a candidate
reading. Carried with it: PREREG-oi341 §3 **rule 3** (every recall figure is reported as *pooled*,
with its pool depth and unique-contribution table) and **refusal 8** (never compare a recall number
from this pack with one from a different pool).

### 4.8 The page-ANN check (OI-224 / OI-341 (a)) — a DELIVERABLE, not a bar

E-final's §G.10 step 9 did not run, and the retrieval suite **cannot** produce it as written
(`adapters_live_retrieval.py` exercises `run_point_path` only; the page arm is the router's own
probe, `router.py:203`). OI-224's trigger is **undischarged**. The OI-341 leg names the page-ANN
check as a deliverable; this window **reports** it and gates nothing on it — a generation swap
cannot move a page-ANN reading, so gating it here would be a bar on the wrong thing.

---

## 5. What is written to the database

* **The task leg's adapter PERSISTS answers**, so the task leg **must name a non-`km` DSN** — a
  **clone**, built by the recipe (`docs/runbooks/restore.md` §3): as postgres,
  `createdb -O km -E UTF8 -l C.UTF-8 -T template0`, `vector` + `pg_trgm` created **before**
  loading, `datencoding`/`datcollate`/`datctype` asserted, then `pg_dump km | psql`. **A bare
  `createdb` inherits SQL_ASCII and breaks the adapter** (D-IMPL-180). OI-341 (e) says the same,
  and PREREG-oi341 **refusal 4** makes it a code refusal binding **every** tool of the leg that can
  reach `km.retrieval.ask` — a DSN named `km`, or one failing the `UTF8 / C.UTF-8 / C.UTF-8`
  assertion, is refused.
* ⚠ **Carried: refusal 4b — the CLONE PARITY assertion** (plan §9 step 9): document and chunk
  counts with `NOT graphic_dropped`, `max(km.audit_log.id)`, `sum(pages.current_rev)`. The
  retrieval half runs on `km` and the task half on the clone, so **an unchecked clone silently
  makes the two halves two substrates** — and in window 2 that is doubled, because there are two
  arms. Assert it **per arm**.
* The **retrieval** leg reads only; any live `km` read is bounded per OI-201.
* **No gate row is written** — `--no-write-gates`; a `--write-gates` invocation is an error
  (PREREG-oi341 refusal 5). **Never `km health`** during a leg (it persists a snapshot).
* **No `[gates]` threshold is re-pinned** by either arm (PREREG-oi341 §3 rule 10 / refusal 9).
* `km.answers`' 31 E-final rows are the §G.10 demonstration, **not user traffic** (OI-341 (d)).

### 5.1 Pack identity vs the serve — the one place the two pre-registrations must be read together

PREREG-oi341 **refusal 10** refuses to *re-run against a changed serve without re-freezing the pack
identity* — and a candidate arm **IS** a changed serve. That is not a contradiction, but it must be
written down before it is discovered at run time:

* the **pack identity** is `oi341-retrieval-silver:<pool sha[:12]>:<YYYY-MM-DD>:<silver-final
  sha[:12]>` — pool + silver, **no serve term**. It is unchanged across the two arms, and it must
  be: §13 point 1 says *one pack, both arms, no re-draw and no re-labelling between arms*;
* the **serving pin** is a SEPARATE field of the pack manifest (`km-generate`,
  `km-embed-text-retrieval`, `km-embed-visual-retrieval`, `km-rerank`; visual serve
  **batch-invariant**, D-IMPL-266, canary bar **0.9999**). **Window 2 records one serving pin PER
  ARM** and the arm record's five-key attestation is the evidence for it;
* so refusal 10 is satisfied by **re-recording the serving pin per arm while keeping the pack
  identity fixed** — and it is VIOLATED the moment a *retrieval-side* alias moves, which is §2's
  re-pool rule arriving from the other direction. **`[OPEN-10]` makes this a code assertion rather
  than this paragraph.**
* the visual serve's **batch invariance is a standing serving requirement**: validate with
  `scripts/embed-invariance-sweep.py` after any re-serve; a red `sentinel_pair` means the serve
  LOST invariance — re-run the sweep, **never lower the bar**.

---

## 6. The pin-day checklist (adapted from `PREREG-e6.md` §1.3 / `PREREG-e6-1b.md` §13)

1. The OI-341 pack exists, is scored once on the incumbent, and its §6b scoring rule is itself
   pre-registered and frozen by sha.
2. `bars.bars_rel("w2-retrieval")` → `eval/packs/model-validator/bars-w2-retrieval.toml` and
   `bars.overlay_rel("w2-retrieval")` → `oi144-scope/aliases-overlay-w2-retrieval.json`
   (**verified 2026-09-11 against `model_validator.common.WINDOWS`; the pair loads**). Every
   number is written into **THIS window's** pair — **never** into w1's or w1b's frozen files
   (`check_git_freeze` refuses a post-tag commit touching a pinned window's pair, so such an edit
   breaks every future render of that window).
3. Each §4 bar carries its computed **(c)**, or is demoted to report-only in the same commit.
4. `[meta]`: `pinned_utc` (RFC-3339, **TZ-AWARE**), `pinned_commit` = the PARENT of the pin commit,
   `pin_tag = "e6-pin-w2-retrieval"`, `baseline_run` = the OI-341 incumbent run root,
   `overlay_sha256` = the sha of this window's overlay at the pin, `deliberately_inert` naming
   every bound knowingly left at its shipped value.
5. Every incumbent number is scored **before** `pinned_utc`; `ceiling_probe.py --all` runs between
   the incumbent's LAST leg and `pinned_utc`.
6. Tag is **annotated and PUSHED**. After the pin: never edit the pair, never `--resume`, re-run or
   re-register either arm.
7. Candidate run roots live under `eval/reports/`; the candidate is served under the PRODUCTION
   alias and `km-dispatch` is restarted (engines answering, `km` job-idle) **before**
   `arm-register`.
8. **Never modify a tracked file while an arm drains** — the close-time `git status` drift guard
   (exit 7) voids the arm.
9. The INCUMBENT's soak is **WAIVED by owner ruling R11** (2026-09-14, session 87); carrier
   `arm-register --soak-waived-by-owner R11`, recorded on the arm as `soak_waiver`; refusal 15
   is carried for the waived arm by the registration-time dispatcher cap read.
   Its `arms.json` record carries `soak_waiver` and `soak_minutes: null`; the
   scorecard renders `soak: WAIVED by owner ruling R11` and flags that this arm has NO soak
   evidence. The waiver is a row in `arms.SOAK_WAIVERS` — a reviewed commit, never a flag
   value — and BOTH `arm-register` and the scorecard re-read R11's own row in
   `eval/reports/session-87/owner-rulings.md` before honouring it.

---

## 7. The consequence a SWAP would have (owner decision, owed at the pre-execution review)

Round 1b ruled **NO-SWAP for ingestion**: `km-extract-1/2` keep the incumbent weights. `[D-IMPL-243
#1]` ruled **one weights identity** — the extraction winner is what is served as `km-generate`, and
`config.generate_model`'s "same weights" assumption in `km.toml`/`config.py` rests on it.

**A SWAP in this window breaks that identity**: `km-generate` would be the 27B while
`[extraction].endpoint` stays the incumbent, so the claim plane would run on **different weights in
`ingestion` phase than in `retrieval` phase**. That is not a defect the scorecard can rule on. It
is one owner decision with three options, and it must be taken **at the pre-execution review,
before any candidate leg runs**:

* **(a) accept the divergence** — `km-generate` swaps, extraction does not; `config.generate_model`'s
  docstring and CLAUDE.md's phase-switch paragraph are corrected in the same commit, and the
  **adjudication certificate clause** (`PREREG-e6.md` §9) applies: the cert's `scoring_sha` is blind
  to model identity, so an `--apply` refusal keyed on the live claim-plane identity becomes a
  **mandated deliverable of this swap**;
* **(b) refuse divergence** — a generation SWAP is only ratifiable together with an extraction swap,
  which round 1b already declined ⇒ this window is **evidence-gathering only**, and its best
  possible verdict is a recorded reading, not a swap;
* **(c) re-scope** — the 27B is evaluated for a *synthesis-path-only* role, which is a different
  window with a different pool.

**Until that is ruled, the scorecard's verdict ceiling for this window is `SWAP-PENDING-OWNER`.**
This section is the trigger record, in the same spirit as `PREREG-e6.md` §9.

> ### ⚠ RULED — owner ruling R5, 2026-09-14 (session 87), added BY CITATION while this document is UNPINNED
>
> **Not (a).** The ruled path: **if the 27B is SHOWN BENEFICIAL as the generate endpoint, it
> BECOMES `km-generate`; at that point OPTION 3 is pursued** — the 27B in a **synthesis-path role
> for `/ask` composition** while the **CLAIM PLANE keeps the incumbent weights in BOTH phases** (a
> separate alias / dispatcher engine / routing change, a Wave 8 scope addition). **ONLY if option 3
> proves infeasible** is option (b)'s accepted divergence — with the mandated `--apply` refusal
> keyed on live claim-plane identity — considered.
>
> **Consequences.** The window-2 verdict ceiling is **no longer `SWAP-PENDING-OWNER`: a SWAP
> verdict is reachable**, and a swap act **commissions the option-3 build before the claim plane
> ever sees the 27B**. **D-IMPL-243 #1 is amended by citation**: the one weights identity is
> preserved for the CLAIM PLANE *via option 3*, not by refusing the generate swap.
>
> **In the harness.** `[verdict].open7_ruling` in `bars-w2-retrieval.toml` carries the ruling's
> name (a non-empty value is what lifts the ceiling — an empty one is the ceiling's own trigger),
> and every SWAP / SWAP-WITH-CONDITIONS verdict prints `scorecard.OPEN7_SWAP_CONSEQUENCE`, which
> states the option-3 commission and that the 27B **must not be applied to the claim plane** on the
> strength of the verdict. The validator applies nothing (design §2.6) and has **no `--apply`
> path**, which `test_the_validator_has_no_apply_path_to_refuse` keeps true; if one is ever built
> it refuses without an explicit `--synthesis-only-role-built` attestation.

---

## 8. Report-only rows, named so they cannot become bars

`post_check_strip_rate` (§4.4); NFR-4's absolute 10 s / 60 s targets (§4.5); pooled `recall_at_k`
(§4.7 — a tripwire, never a bar); the page-ANN reading (§4.8); **`tension_score`, which is
STRUCTURALLY 0** (tensions are admin-visibility — PREREG-oi341 §2) and must never be read as a
candidate failing anything; `provenance_verified_fraction` reported beside — never merged with —
`provenance_score` (§4.2); `gold_mapping_failures` and `zero_relevant_queries` (a judgment that
fails verification is DROPPED and COUNTED, never silently re-located); answer length and citation
count distributions; and every EN/RU split whose per-cell `n` is below the directional-family
floor.

---

## 9. OPEN — owed BEFORE the pin, by whom

| # | owed | owner |
|---|---|---|
| `[OPEN-1]` | **Harness:** add this window's bound names to `bars-w2-retrieval.toml` **and** to `bars.SHIPPED_INERT`, with the scorecard readers for each `file`/`metric` pair, and a `[verdict]` block that is window-2's rather than the ingestion one's. `test_windows.py` asserts `inert_bounds ⊆ SHIPPED_INERT`, so today the file cannot carry them | controller, before the pin |
| `[OPEN-2]` | **Re-form the soak for a generation window** (`PREREG-e6-1b.md` §9): the thirteen refusals are carried, but `REQUIRED_EXTRACT_WIDTH = 16` / `REQUIRED_OCR_WIDTH = 8` are ingestion constants. Pre-register the generate width, the applied-load floor and the attested engine count for this plane — or the artefact asserts a load it never held. **RULED 2026-09-14 (R6 = act 13, session 87): `generate_width = 12` (and the `km-generate` dispatcher cap with it), `applied_load_floor = 0.1`, `attested_engines = 4`, plus OI-409's `empty_answer_max_fraction = 0.25` as refusal 14 (§1), and **refusal 15** (the live dispatcher cap vs the recorded width — the door R6 consequence (a) needs). Landed in `bars-w2-retrieval.toml [soak]`.** | owner ruling — **RULED** |
| `[OPEN-3]` | **Answer-length control for §4.1.** Pre-register either a length-normalised fact score or a reported length distribution with a refusal band, so "the 27B wrote more" cannot read as "the 27B is better" | controller + OI-341 §6b |
| `[OPEN-4]` | **Reconcile the answer-language SPLIT in both documents.** The GATE is `tier2.language_policy_count` (script-level, **non-model** — D-IMPL-191 admits nothing else behind a zero-tolerance rule) and is already what `bars-w2-retrieval.toml` points at; the pack's rule 8 instrument `km.ingest.langdetect.predict_top_label` **calls fastText**, so it is the finer **reported second witness**, not the gate. Amend PREREG-oi341 §3 rule 8 and this file to state that split, wire emitted-answer capture so the leg stops recording `not_measured`, compute (c) for the GATING instrument over the 31 frozen §G.10 answers, and build the (d) mis-languaged control. Until all of that, the bar is WITHHELD | controller (+ the OI-341 lane for rule 8) |
| `[OPEN-5]` | The TTFT p90 tolerance (§4.5), computed from the incumbent's serial idle-plane reading | controller, before the pin |
| `[OPEN-6]` | State the **window-2 verdict rule as data** in `[verdict]`: the ingestion rule reads `swap_requires_scope_rating` and `claim_plane_requires_task_leg`, neither of which means anything here. **RATIFIED AS LANDED 2026-09-14 (R7, session 87): the `[verdict]` block computes the verdict; `failed_jobs_max`, `advisory_rate_delta_max` and `swap_requires_scope_rating` are WITHHELD and printed as withheld (no ingestion drain in this window); SWAP reachable per R5; DEFERRED explicit on an empty gated set.** | owner ruling — **RATIFIED** |
| `[OPEN-7]` | **§7's owner decision** (accept divergence / refuse / re-scope). Without it the window's ceiling is `SWAP-PENDING-OWNER`. **RULED 2026-09-14 (R5, session 87) — see the ruled box in §7: option 3, ceiling LIFTED, a SWAP verdict is reachable and commissions the synthesis-path build.** | owner ruling — **RULED** |
| `[OPEN-8]` | Confirm **no retrieval-stack change** is scheduled between the OI-341 leg and this window — specifically OI-364's relaxed-FTS A/B and any tau or arm-weight re-pin (§2 consequence 2) | controller |
| `[OPEN-9]` | **PREREG-oi341 Rev 1 must be PINNED, and the pack assembled and scored once, first.** Today its pool sha, silver sha, pack identity and serving pin are all `TBD` and it is marked NOT RUNNABLE; its §6 before-run checklist must be closed. A bar pinned on an unvalidated scorer inherits its defects | owner ruling / OI-341 lane |
| `[OPEN-10]` | Make §5.1 a **code assertion**: pack identity (pool + silver sha) EQUAL across the two arms, serving pin RE-RECORDED per arm, and a refusal when any *retrieval-side* alias differs between them. Today refusal 10 and §2's re-pool rule are two prose statements of one fact | controller |
| `[OPEN-11]` | Decide whether the two **report-only** promotions this window would need — `fact_score` (§4.1) and `provenance_score` (§4.2) — are gateable at all, or whether window 2's ONLY gated quality row is `provenance_verified_fraction` (§4.2) plus the answer-language count (§4.3). PREREG-oi341 §13 forbids inheriting run 1's report-only status as a bar, and both bars' **(d)** is recorded there as *untested on this substrate*. **RULED 2026-09-14 (R8, session 87): the gated set is `answer_language_violations` ONLY** — i.e. `task_language_policy_violations`, the row pointing at the non-model instrument (`[OPEN-4]`'s split). `fact_score`, `provenance_score`, `provenance_verified_fraction`, `ttft_p90_ms` and the surge placeholder all carry `report_only = true` with their (a)–(d) `construct_evidence` cited on the scorecard, render with **no verdict word** (OI-386) and can never breach, condition or withhold. `task_fact_score`'s session-87 flip is recorded as a **sign-blind artefact** (0.0004 margin, wrong direction, composer variance ≈ SE). | owner ruling — **RULED** |

---

**Sources:** R22 / **D-IMPL-252** (the deferral), **D-IMPL-248** (soak + arm-register + arm order),
**D-IMPL-243** #1 (one weights identity), **D-IMPL-250/251** (round 1b's pin and NO-SWAP),
`PREREG-e6.md` §0/§1.3/§8/§9, `PREREG-e6-1b.md` §0/§4/§9/§13,
`eval/packs/model-validator/bars-w2-retrieval.toml` (shipped inert) and
`oi144-scope/aliases-overlay-w2-retrieval.json` (`{}`), `model_validator.common.WINDOWS`,
`model_validator.bars.bars_rel`/`overlay_rel`, `docs/plans/open-items.md#oi-341` (and its
round-2 amendment), `docs/KM-Requirements-Spec.md:73` (NFR-4), `docs/runbooks/restore.md` §3,
**D-IMPL-180**, **OI-201**, **OI-224**, **OI-364**, **OI-368**, **OI-369** (post-check strip),
**OI-370** (the 22-citation cap), **D-IMPL-266** (batch-invariant visual serve),
and — reconciled section by section on 2026-09-11 —
`docs/plans/session-81/oi341-fable-silver-retrieval-task-plan.md` **§13** +
`eval/packs/retrieval-silver/PREREG-oi341.md` **§1–§6b** (both Rev 1 DRAFT, NOT PINNED).

---

## §6 pin record (session 88, 2026-09-14) — authored by lane P

Nothing above is deleted or re-worded. This block RECORDS what the pin commit asserts, **by
citation**, and states the ONE thing the pin could not settle.

**Status of the pin as this lane leaves it: NOT COMPLETE.** `[meta]` is authored and the chain is
walked; `bars.require_pinned` still REFUSES on five `[tier2]` rows — findings **P-1** (the one
gated row) and **P-2** (the four `report_only` rows) below — and the tag is the controller's act
after a Fable verify, never this lane's.

### 6a. `[meta]`, and what each value rests on

| field | value | rests on |
|---|---|---|
| `pinned` | `true` | this block |
| `pinned_utc` | `2026-09-14T17:45:00Z` | TZ-aware RFC-3339, §6 point 4. Every incumbent reading precedes it: tier0 `15:31:47Z`, retrieval `17:12:43Z`, task `17:12:44Z`, surge `17:33:52Z` (each leg's own `ran_utc`/`scored_utc` in `eval/reports/session-88/e6/w2-retrieval/w2-retrieval/incumbent/`) |
| `pinned_commit` | `af5e28808475329ff6df2adba028819a0738817f` | `main`'s HEAD at authoring time; the pin commit is made ON TOP of it, so it is the PARENT (§6 point 4) and an ancestor of every candidate arm record's `commit` |
| `pin_tag` | `"e6-pin-w2-retrieval"` | `bars.pin_tag_for("w2-retrieval")` / `PIN_TAG_PREFIX`. **Annotated and pushed by the CONTROLLER**, §6 point 6 — this lane neither creates nor pushes it |
| `baseline_run` | `eval/reports/session-88/e6/w2-retrieval/w2-retrieval/incumbent` | ⚠ the ARM directory, spelled in full. `scorecard._same_run_dir` compares this string against the incumbent arm directory actually read and accepts only an absolute or repo-relative FULL path — the trailing `<window>/<arm>` match was withdrawn (Fable B1). The doubled `w2-retrieval/w2-retrieval` is the run root followed by the window subdirectory, which is how the run root was laid down; the file's own comment and §6 point 4's "run root" wording both read as the shorter spelling, and the CODE is what governs |
| `overlay_sha256` | `ca3d163bab055381827226140568f3bef7eaac187cebd76878e0b63e9e442356` | `sha256` of `oi144-scope/aliases-overlay-w2-retrieval.json`, which is `{}\n` — shipped empty because this window runs no scope probe |
| `baseline_scope_raw_sha256` | `""` (blank, deliberately) | audit row 41 / OI-416, settled by **S88-R3 option (b)**: `require_pinned` REMOVES this from the required set on a window with no scope probe and PRINTS the skip. There is no `scope/raw.jsonl` to pin and no post-pin re-score exemption to scope; a `"0"*64` sentinel would assert nothing |
| `deliberately_inert` | 14 keys (6b) | `[M4]`, and `bars.is_inert`'s two halves — named here AND at the shipped value. Four further inert rows are DELIBERATELY NOT named: finding P-2 |

Nothing else moved: **no bound, no `[soak]` number, no `[verdict]` key, no `[gates]` row.** Owner
rulings **R7** (the `[verdict]` block as landed, `[tier3]` withheld) and **R8** (the gated set is
`answer_language_violations` only) stand exactly as they were; **S88-R3** keeps the file's R7 shape
and puts the accommodation in the CODE (lane T4: `bars.is_inert`, `bars.window_takes_scope_probe`,
`Bars.skipped_refusals`, `scorecard._inert_or_foreign_row`).

### 6b. `deliberately_inert`, row by row — why each is a bound nobody chose

**The ten inherited INGESTION rows** (audit rows 10–13, owner ruling **S88-R3** option (b)) —
`extraction_f1`, `resolution`, `contradiction`, `stability_jaccard`, `realcorpus_floor`,
`ocr_clean_median_cer`, `ocr_empty_output_pages`, `ocr_near_blank_pages`, `throughput_per_stream`,
`throughput_abs_floor`. **No window-2 leg emits any of them.** The extract and OCR engines are not
served on this plane at all (§4.6; `bars-w2-retrieval.toml [soak]`'s own note), and since lane T4
the w1-only legs (`suites`, `stability`, `realcorpus`, `ocr`, `throughput`) are REFUSED on `w2`
before any plane call, with the `w2` `--legs` default `task,surge`. Each sits at its shipped inert
value (`-1.0` delta floor / `0.0` abs-min / `1e6` ceiling), so naming it is the written act `[M4]`
demands rather than a silencing: `bars.is_inert` requires both halves, and `require_pinned` refuses
a NAMED key that carries a CHOSEN number (the `named_live` rule).

`throughput_abs_floor` additionally carries audit row 43: because it is inert, `require_pinned`
SKIPS the `[tier2].min_decode_tps` companion refusal and prints the skip. That is the whole point
of the pairing — an inert bound is not a decode floor, and demanding the scalar here would force
`min_decode_tps = 0.0` into the file, the one value that would silently pass a serve that had
stopped decoding.

**`surge_placeholder`** — report-only by owner charter, **D-IMPL-278 decision 1** (the surge
instrument is never a verdict, a threshold or a `km.strata_gates` row; `eval/packs/surge/
PREREG-w8-surge.md`). Settled as LEFT INERT at session 86 lane H2 (window plan §7b's "renamed here
— or left inert"), which is what the bars file's own note says. Three carriers of one ruling: the
`1e6` ceiling, `report_only = true`, and this naming.

**NOT named, and the omission is itself the written act: `ttft_p90_ms`, `task_fact_score`,
`task_provenance_score`, `provenance_verified_fraction`.** All four are `report_only = true` by
owner ruling **R8** (the gated set is `answer_language_violations` alone) and all four still sit at
their shipped inert value, so `require_pinned`'s `[M4]` rule refuses this file over them. See
finding **P-2** (§6h): naming them would strip the numbers R8 requires them to render, and a
report-only row has no bar to choose a number for. Their (a)–(d) evidence is cited on the rows
themselves (`construct_evidence`) and renders on the scorecard:
`eval/reports/session-87/e6-w2/bars-evidence-run2/bars-evidence.md` for `task_fact_score`
(session-87 flip = a sign-blind artefact, 0.0004 margin, wrong direction, composer variance ≈ SE),
`task_provenance_score` ((c) ceiling bounded by the 22-citation cap, OI-370) and `ttft_p90_ms`
(`[OPEN-5]`'s leg unbuilt; NFR-4 is itself report-only), and
`eval/reports/session-86/e6-w2/bars-evidence-repool/bars-evidence.md` for
`provenance_verified_fraction`.

**`scope.emission_recall_floor_high`, `scope.control_leakage_ceiling`,
`scope.anchor_delta_regression_bound`** — this window runs **no OI-144 scope probe**
(`[verdict].swap_requires_scope_rating` absent, §4.6; `bars.window_takes_scope_probe` reads exactly
that carrier). No leg emits a scope reading, `scorecard._scope_rating` returns `NONE` and withholds
nothing, and the `[M9]` `emission_recall_floor_high > 0` refusal is SKIPPED by the same carrier
(audit row 42 / OI-416, **S88-R3**). Choosing a number for a bar on a reading nobody takes would be
inventing a bar; `[M4]` still requires the leaving-it-there to be written, which is this.

### 6c. §5.1 — the km-vs-clone reconciliation, recorded

`docs/plans/wave-8-plan.md` §4 **W8-2 step 1**: *"⚠ **Every W8-2 leg reads the CLONE**
(`KM_DATABASE_URL` pointed at it — the retrieval adapters read whatever DSN they are given),
because the standing adjudication stage mutates `km` nightly"*, and *"ONE clone is held across
steps 5–7 — re-cloning rebuilds HNSW, which is itself a named retrieval-stack change."*

This run complies, and the leg bodies are their own evidence: the incumbent's `tier2/task.json` and
`tier2/surge.json` both record `db_database: "km_surge"` — never `km` — with `task.json`'s
`db_note` stating that the task suite WRITES (`run_ask` persists answers plus retrieval traces) and
therefore ran with `KM_DATABASE_URL` forced to that database rather than the inherited one, and
`language_policy.capture.database: "km_surge"` naming the same database on the read-back side. The
CLAUDE.md rule "the window-2 task leg must name a non-`km` DSN" and the surge driver's own refusal
of a `km` DSN (it asserts `current_database()`) are the two mechanisms; `km_surge` is one clone held
across the legs, so the HNSW-rebuild consequence does not arise.

**Pack identity vs the serve (§5.1's own rule):** the incumbent arm record carries
`pack_identity = {pool_sha256: a427db4b…, silver_sha256: 37ca7dab…}` — pool + silver, **no serve
term** — and a SEPARATE `serving_pin` for the four window-2 aliases (`km-generate`,
`km-rerank`, `km-embed-text-retrieval`, `km-embed-visual-retrieval`) with its
`serving_pin_source` naming the gateway/engine read it came from. PREREG-oi341 refusal 10 is
satisfied the way §5.1 prescribes: **one pack identity across both arms, one serving pin recorded
per arm.**

### 6d. R11 — the incumbent's soak waiver (verified, not re-ruled)

§6 point 9 and lane T1's citation both stand, and this lane re-verified the carrier rather than
trusting the text: the incumbent's `arms.json` record carries `soak_minutes: null` and a
`soak_waiver` naming `ruling: "R11"`, `source: "eval/reports/session-87/owner-rulings.md"`,
`source_sha256_at_registration`, the owner's quote, `doors_skipped: [soak_json_exists,
soak_refusal, soak_binding_refusal]`, and refusal 15's registration-time carrier
(`dispatcher_generate_cap: 12`, `generate_width: 12`). The authority is `arms.SOAK_WAIVERS`
— a reviewed commit, not a flag — and BOTH `arm-register` and the scorecard re-read R11's own row
through `arms.soak_waiver_source_refusal`. The dry render (6f) shows the consequence:
`soak: WAIVED by owner ruling R11`, with no soak evidence claimed for that arm.

### 6e. The ceiling probe — absent, and pre-registered as absent

§6 point 5 requires `ceiling_probe.py --all` between the incumbent's last leg and `pinned_utc`. It
ran and **REFUSED BY DESIGN**, which is this window's correct outcome, not a gap:

> `ceiling_probe: …/bars-w2-retrieval.toml is [scope] schema 1; the ceiling probes are a schema-2
> refusal (plan §2.5 [Y4])`
> — `eval/reports/session-88/e6/w2-retrieval/ceiling-probe-incumbent.log`

`require_pinned` agrees from the other side: `_probe_refusals` is reached only on the schema-2
branch, and the schema-1 branch returns before it. There is therefore **no `[scope.ceiling_probe]`
table in this file and none is owed.**

### 6f. The pin-chain walk and the dry render

Driver `scripts/session88/lane_p_dry_render.py`, outputs under
`eval/reports/session-88/pin/dry-render/`. It runs `bars.require_pinned` and then
`scorecard.build` against the **REAL incumbent readings** — `tier0/` and `tier2/` copied byte for
byte out of `eval/reports/session-88/e6/w2-retrieval/w2-retrieval/incumbent`, which is read and
never written — with a candidate arm that has an `arms.json` record and **no leg files at all**, so
the withheld list is exactly the set of readings the candidate has not taken. The whole render
happens inside a throwaway `pinrepo` checkout, because the freeze the scorecard verifies is
anchored in git.

**`scorecard-committed.{md,json}`** — the file as this branch commits it. `require_pinned` refuses
(P-1 + P-2), the refusal is rendered as a WITHHELD line rather than a traceback, and the verdict is
`WITHHELD`.

**`scorecard-hypothetical-gated-row-settled.{md,json}`** — what the pin looks like once BOTH
findings are settled: `task_language_policy_violations.bound = 0.0` (§4.3's zero-tolerance form)
and the four `report_only` rows exempted from the `leftover` rule (simulated by dropping them from
`bars.SHIPPED_INERT` for the duration of the walk — the smallest faithful stand-in for P-2's
proposed code fix, restored immediately after). **NOT a proposal**, and nothing in it is committed.
The chain then **ACCEPTS**, and the render shows:

* three pin refusals SKIPPED and PRINTED on the scorecard under "pin refusals skipped: this window
  was not asked for —" (`[meta].baseline_scope_raw_sha256`, `[tier2].min_decode_tps` beside
  `throughput_abs_floor`, `[scope].emission_recall_floor_high > 0`), i.e. S88-R3 option (b) working;
* every one of the ten inherited ingestion rows rendered `INERT` with no withhold, and
  `surge_placeholder` rendered `REPORT`;
* the four `report_only` quality rows rendered `REPORT` **with their own reasons** — "candidate
  tier2/task.json is absent" for the three task rows, and for `ttft_p90_ms` the full "the
  throughput leg's generate call is NON-STREAMING" explanation — which is R8's shape and the
  evidence behind P-2;
* `task_language_policy_violations` rendered `DEFERRED-W2` (the candidate leg has not run), which
  withholds nothing;
* the incumbent block: `soak: WAIVED by owner ruling R11 (eval/reports/session-87/owner-rulings.md)`,
  `tier 0 identity == arm record: true`, `tier 0 serving pin == arm record: true`;
* the freeze block: `freeze_enforced: true`, `git_anchor_verified: true`, `overlay_sha256_on_disk`
  == `overlay_sha256_pinned`, `baseline_scope_raw_sha256` blank;
* withheld = **the candidate's own absences only** (`soak.json` missing, `tier0/tier0.json`
  missing) **plus** the pre-registered `[verdict].tier3_withheld` line, which is a property of the
  pin and not of either arm.

### 6g. FINDING P-1 — the ONE gated row cannot be pinned by this lane

`require_pinned` refuses the authored file over five rows — four of them finding P-2's, and this
one:

> `… says pinned = true but ['tier2.provenance_verified_fraction', 'tier2.task_fact_score',
> 'tier2.task_language_policy_violations', 'tier2.task_provenance_score', 'tier2.ttft_p90_ms']
> still hold the SHIPPED INERT placeholder value — a bound nothing can breach is what an UNPINNED
> file says. Choose the number, or name the key in [meta].deliberately_inert and say why.`

For `task_language_policy_violations` both exits are closed to a lane that may not move a bound:

* **naming it inert** would empty the window's gated set, and **R8** ruled that set is
  `answer_language_violations` — i.e. this row. `bars.is_inert` would then exclude it and the
  window would gate on nothing;
* **choosing the number** means writing the zero-tolerance `abs-max` bound §4.3 pre-registers
  (`0`), and §4.3's own **(c)** and **(d)** are marked **OWED**: *"compute that instrument's
  false-positive rate on the frozen answers before pinning zero"* and *"the metric must catch [a
  mis-languaged control] on frozen emissions before this bar is pinned"*. `[OPEN-4]` says the same:
  *"Until all of that, the bar is WITHHELD."* §6 point 3 requires each §4 bar to carry its computed
  (c) or be demoted to report-only in the same commit.

So the pin is **blocked on §4.3's (c)/(d)**, not on the `[meta]` block. What changed since §4.3 was
written is only the leg's status: since W8-2 lane H3 the leg CAPTURES its own emitted answers, and
the incumbent's `tier2/task.json` records `language_policy` as **measured** — 44 answers, 44
comparable, 0 mismatches, method *"`km.common.lang` `dominant_script` vs `script_of_code` —
script-level, model-free"*, with `router_language_divergences: 0`. That closes the
`not_measured` half of `[OPEN-4]`; it does **not** compute the gating instrument's false-positive
rate, and it does **not** build the mis-languaged control. Those are the two acts still owed.

Recorded options for the controller, with no recommendation smuggled into the file: (i) compute
(c)/(d) and pin `0`; (ii) demote the row to `report_only` in the same commit, which **R8 would have
to be re-ruled to permit** and which leaves the window with an empty gated set (the shape R7
anticipated when it said "DEFERRED explicit on an empty gated set"). The
`scorecard-hypothetical-gated-row-settled.*` render shows option (i)'s outcome and is **not** a
proposal.

### 6h. FINDING P-2 — the four `report_only` rows can be neither named nor numbered

`[M4]`'s `leftover` rule says of every bound still at its shipped inert value: *choose the number,
or name the key in `[meta].deliberately_inert`*. For `task_fact_score`, `task_provenance_score`,
`provenance_verified_fraction` and `ttft_p90_ms` — `report_only = true` by **R8** — neither is
available:

* **choosing a number** would make them bars, which is precisely what R8 refused;
* **naming them inert** deletes their readings. `scorecard._inert_or_foreign_row` short-circuits on
  `bars.is_inert` BEFORE the leg is read, so a named row renders `candidate = None` /
  `incumbent = None` with the comparison "INERT: named in `[meta].deliberately_inert`" — while
  R8's own shape, written on these rows in the bars file, is that a report-only row *"renders with
  its numbers and NO verdict word (`status = REPORT`, never PASS/FAIL — OI-386)"*.

**Demonstrated, not argued.** On the variant that names all four,
`test_the_window_2_quality_rows_read_the_leg_the_writer_actually_writes` fails with
`assert None == 0.8`, and `test_a_report_only_row_renders_no_verdict_word`,
`test_a_flat_task_json_is_NOT_a_reading`, `test_a_voided_task_suite_is_not_a_quality_reading` and
`test_the_ttft_row_names_why_no_leg_emits_it` all fail with `'inert' == 'report'`. On the variant
committed here — the four NOT named — all five pass.

`surge_placeholder` is the instructive contrast and the reason this is not simply "report-only rows
must never be named": it IS named, and it renders `REPORT` with both notes, because the surge row's
emit path re-stamps the inert row through `_as_report`. The two paths disagree, and the quality-row
path is the one R8's wording describes.

**The exit is a `report_only` exemption in `require_pinned`'s `leftover` rule** — a row that gates
nothing has no bar to choose and nothing to silence, so the M4 refusal has no work to do over it.
That is a CODE change and not this lane's to make; it is the natural sibling of the three refusals
lane T4 already scoped under **S88-R3 option (b)**, and it needs the same kind of ruling.

### 6i. FINDING P-3 — two shipped-state tests the pin commit owes, one of them for a NEW reason

`pytest tests/unit/eval_tools/model_validator` on this branch leaves three failures. One,
`test_tier0_w2.py::test_versions_carries_km_generate_only_and_the_siblings_are_recorded_not_gated`
(`assert [] == ['0.28.0']`), is **PRE-EXISTING** — it fails identically with the bars file reverted
to `HEAD`, so it is not lane P's and is reported unfixed. The other two are the pin's own, the way
R6's `[soak]` ruling re-classified two shipped-state tests in the same commit (consequence (d)):

* **`test_windows.py::test_the_new_window_files_ship_unpinned_and_inert`** — it counts the windows
  that ship UNPINNED and asserts at least one. Its own failure message names the remedy: *"w2-retrieval
  is still owed its pin; if every window is pinned, retire this test."* The pin commit retires it.
* **`test_windows.py::test_every_pinned_bars_file_in_the_map_really_is_pinned`** — today it fails on
  P-1/P-2's refusal. ⚠ **It will still fail once those are settled, for a different reason**:
  its assertion is `assert B.require_pinned(bars) is bars`, an IDENTITY check, and lane T4's
  `bars._with_skips` returns `replace(bars, skipped_refusals=…)` — a NEW object — for any window
  that skips a refusal. `w2-retrieval` skips three. Verified directly: with the five blocking rows
  removed from `SHIPPED_INERT`, `require_pinned` ACCEPTS and `out is bars` is `False`, `skipped` is
  3. The test's own premise ("both PINNED ingestion windows … get back the very object they passed
  in", `_with_skips`' docstring) stops holding the moment a pinned window skips anything, so the
  assertion must become `require_pinned(bars) == bars` on the non-skipping windows and a
  `skipped_refusals`-aware check on this one. **Left unfixed here on purpose**: editing it now would
  put a green gate over a pin that does not yet accept.

### 6j. Fourth finding (latent, no action taken) — `bars.gated_bars` and the `window` key

`bars.gated_bars` skips any `[tier2]` row whose `window` key is truthy — its docstring says "a
bound declared for ANOTHER window", but it takes no window argument, so on THIS window's own file
every row carrying `window = "w2-retrieval"` is excluded. With the gated row settled at `0.0` the
walk still prints `gated bars: []`. It is **latent, not live**: `gated_bars` is consumed by
`_probe_refusals`, which the schema-1 branch of `require_pinned` returns before reaching, and the
scorecard's own tier-2 reader uses `_inert_or_foreign_row(bars, bound, paths_candidate.window)`,
which compares the windows properly and renders the row (the dry render shows it as `DEFERRED-W2`,
the candidate leg being absent). It would become live the day a window-2 file is written in
schema 2. Filed here rather than fixed: this lane does not touch code.

⚠ **AMENDED BY CITATION 2026-09-14 (session 89, OI-418 lane, Fable round 1 MAJOR-1 —
`eval/reports/session-89/reviews/lane-OI418-round1.md`): the finding WENT LIVE and was fixed OUTSIDE the pinned
pair.** OI-418's first build used `bars.gated_bars(bars) == []` as the scorecard's "empty gated set" predicate — and
because `gated_bars` is window-blind, a gating, non-report-only bound carrying `window = "w2-retrieval"` would have
rendered DEFERRED-TO-OWNER when it cleared and NO-SWAP when it breached (executed by the reviewer on the lane's own
fixture). The fold: the scorecard computes THIS window's gated labels itself (`gated_bars()` ∪ the window's own
non-inert, non-report-only `[tier2]` bounds) for both the deferral predicate and the Freeze `gated_bars` line, and
never defers while any regression row reads `ok`/`breach`/`condition`. `bars.gated_bars` itself is unchanged (the pin
chain's reader; the pinned file is not touched). On the PINNED window-2 file the set is EMPTY either way (S88-R4).

### 6i. FINALISED by the controller (session 88, after lane P) — the pin as COMMITTED and TAGGED

Nothing above is deleted. Lane P's "NOT COMPLETE" is superseded by the two later rulings and one code fold:

* **P-1 is SETTLED by owner ruling S88-R4 (2026-09-14, `eval/reports/session-88/owner-rulings.md`): the ONE
  gated row `tier2.task_language_policy_violations` is REPORT-ONLY (`report_only = true` + its (a)–(d)
  `construct_evidence`, citing `eval/reports/session-88/lang-bar/evidence.md` — gate FP 0/31, 0/44, 4/899, the
  four flags moved by quoted spans / short answers / the English-only post-check note; control caught 31/31,
  44/44, 988/992; ≈ 19 % false-breach chance per 44-question leg at a zero bound ⇒ fails D-IMPL-246 (c)/(d)).
  **The window-2 GATED SET IS EMPTY.** §4.3's (c) and (d) are no longer "owed": they are COMPUTED, and the
  computation is why the bar is not pinned. The scorecard renders the paired report-only readings with no
  machine verdict; the swap ruling is the owner's act 15 (plan §8.4). R5's "SWAP reachable" is reachable by
  owner ruling, not by a machine verdict.
* **P-2 is SETTLED by lane P2 (merged `28544491`)**: `require_pinned` exempts a `report_only` row from the
  leftover-inert rule (`bars.is_report_only`, the ONE `Bound.report_only` predicate) and REFUSES a report-only
  row that is NAMED inert (naming would delete its reading). Consequently `tier2.surge_placeholder` is
  DROPPED from `[meta].deliberately_inert` — **13 keys**, the ten inherited ingestion rows + the three `[scope]`
  keys — and NO report-only row is named (`surge_placeholder`, `task_fact_score`, `task_provenance_score`,
  `provenance_verified_fraction`, `ttft_p90_ms`, `task_language_policy_violations`).
* **The chain ACCEPTS** the committed file (`scripts/session88/lane_p_dry_render.py`, committed variant, re-run
  by the controller after the edits): three skips recorded and printed — `[meta].baseline_scope_raw_sha256`
  (no scope probe), `[tier2].min_decode_tps` beside the inert `throughput_abs_floor`, `[scope].emission_recall_floor_high > 0`
  (OI-416, S88-R3) — `gated bars: []`. The dry render on the REAL incumbent directory
  (`eval/reports/session-88/pin/dry-render/scorecard-committed.md`): verdict WITHHELD with EXACTLY the
  candidate's absences (`soak.json`, `tier0/tier0.json`) + `[verdict].tier3_withheld`; incumbent
  `soak: WAIVED by owner ruling R11`, `tier0_pin_matches_arm_record: true`; ten rows `INERT`, six rows `REPORT`.
  * ⚠ **corrected 2026-09-14 (session-88 close, records pass — lane R2, folding
    `eval/reports/session-88/reviews/records-round1.md` MAJOR-5):** the committed dry render
    (`eval/reports/session-88/pin/dry-render/scorecard-committed.md`) reads **INERT 10 / REPORT 5 /
    DEFERRED-W2 1**, not "six REPORT" — the sixth row is the language row, which renders `DEFERRED-W2`
    today and `OK` once measured (OI-418). That render was generated from the PRE-COMMIT file (its table
    carries `pinned_utc` 17:45Z); **the VALUES govern.**
* `pinned_utc` and `pinned_commit` are the values in `[meta]` AT THE PIN COMMIT (`pinned_commit` = that commit's
  parent, as §6 point 4 requires); the tag `e6-pin-w2-retrieval` is annotated and pushed by the controller after a
  Fable verify of this record. After the tag: never edit the bars/overlay pair, never `--resume`, never re-run or
  re-register either arm.
* **Candidate (S88-R5):** the 27B is SOAKED (120 min, `[soak]` per R6) before its `arm-register` — no second
  waiver row. **S88-R6:** the candidate opens the NEXT session with the 27B served at its start.
