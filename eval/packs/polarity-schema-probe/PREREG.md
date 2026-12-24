# PRE-REGISTRATION — OI-123 R2 gateway schema probe (`polarity-schema-probe`)

**Status: COMMITTED BEFORE ANY CALL.** Nothing in this pack may be edited after the first live
request; only derived outputs may be written beside it. The probe answers ONE question —
**can this stack express and enforce a `value_raw` pattern that forbids a leading negation
token?** — and its result is the input to owner decision §4-3b (the OI-123 route: R1 / R1+F /
R1+FLIP / R2 / R3). It changes no corpus, no config and no code path: the constrained schema is
built by the probe tool and is never loaded by `km.claims.prompt`.

Plan: `docs/plans/evolution-2/pre-reset-builds/build-plan-2.md` §2 L3, §3 L3, §6. Decision 3a
(probe-first) is RULED; 3b is put with this probe's reading.

## 1. Why a probe and not a build

The ruled route (`e-smoke-sitting.md:309`) is "schema/constraint fix + measured A/B on the kept
extraction model … with OI-69's statistical two-pass comparison". Its feasibility is UNPROVEN
here and the nearest precedent is **adverse**: `eval/reports/session-28/f1-grammar-probe.md:26-50`
bisected the World-G scope constraint on both engines and found

| encoding | result |
|---|---|
| explicit `properties` + `additionalProperties:false` + `maxProperties` | **200**, adversarially enforced |
| `propertyNames` (`$ref` form and inline-enum form) | **500** at grammar compile |
| `patternProperties` (a regex over KEYS) | **500** at grammar compile |

and recorded the trap that makes a probe necessary rather than optional: *"xgrammar rejection
surfaces as an opaque **500**, indistinguishable from a server fault except by bisection"*
(`:23-25`). A string `pattern` is a DIFFERENT feature from `patternProperties`, and
`tests/llm/test_guided_json_gateway.py` establishes nothing about it — so the outcome is genuinely
unknown, and a run without an unconstrained control on the same engine could not tell a refusal
from an outage. Leg 6 is that control.

vLLM 0.28.0 routes `pattern` through xgrammar's regex→grammar converter, which has **no
lookaround**. The lookahead form is therefore EXPECTED to be refused; the prefix-complement form
exists because forbidding a finite set of leading tokens IS a regular language, and a regular
language is what the converter can accept.

## 2. Vocabulary — ONE list, generated, never copied

Both forms are GENERATED from `km.claims.scope_vote.NEG_TOKENS` by
`eval/tools/oi123_schema_probe.py`, test-pinned equal to the module
(`tests/unit/test_oi123_schema_probe.py::test_both_forms_are_generated_from_neg_tokens`). The
same constant is the E6 scorer's `double_encoded` predicate (`polarity_probe.py:138`), the
compare-time fold's (`scope_vote.eff_polarity`) and the R1 normaliser's
(`km.claims.polarity_norm`), so no route can forbid a different set of strings from the one the
others measure.

```
NEG_TOKENS = ['не', 'нет', 'not', 'no', 'does not', 'do not', 'did not', 'cannot', 'never', 'none', 'neither', 'without', 'без']
```

Both forms carry, by construction:

* the multi-word members **`does not` / `do not` / `did not`** (interior whitespace: `\s+` in the
  lookahead form; a single space in the regular arm — see §6 deviation D-1);
* the **`No.` edge** — `scope_vote._NEG_TOKEN_RE` spells `no(?!\.)`, so `.` is an allowed
  continuation after `no` exactly as a word character is, and `No. 5` stays legal;
* **explicit case classes** (`[nN][oO][tT]`): a JSON Schema `pattern` carries no `i` flag, so a
  case-sensitive alternation would let `NOT OPEN` through;
* an **explicit Unicode word class `[A-Za-zА-Яа-яЁё0-9_]`, never `\w`** — `\w` is
  ASCII in schema-pattern engines, which would make every Cyrillic continuation invisible and
  forbid `нетто`, `неправильно` as negations.

## 3. The two forms (frozen)

### 3.1 `lookahead` — sha256 `054a08a0ef40d3616c0f88a3d068ddf6c7298fa6342280621a1b06e45b7f3175` (340 chars)

```
^(?!\s*(?:[dD][oO][eE][sS]\s+[nN][oO][tT]|[dD][iI][dD]\s+[nN][oO][tT]|[nN][eE][iI][tT][hH][eE][rR]|[wW][iI][tT][hH][oO][uU][tT]|[cC][aA][nN][nN][oO][tT]|[dD][oO]\s+[nN][oO][tT]|[nN][eE][vV][eE][rR]|[nN][oO][nN][eE]|[nN][oO][tT]|[бБ][еЕ][зЗ]|[нН][еЕ][тТ]|[нН][еЕ])(?![A-Za-zА-Яа-яЁё0-9_]))(?!\s*(?:[nN][oO])(?![A-Za-zА-Яа-яЁё0-9_.]))[\s\S]*$
```

### 3.2 `prefix_complement` — the lookahead-free REGULAR arm, sha256 `67421822deec076cea5fa3424c5e4cedbb1163c3b073578c600d0966088b4dbb` (1361 chars)

Built as a trie walk over the token set: at each node either continue into a child, or take a
character that leaves every token's prefix; at a node that COMPLETES a token, only a continuation
character that BREAKS it (a word character, or `.` after `no`). The empty suffix is spelled as an
optional group, never as an empty alternative `(?:a|b|)` — an empty alternative is legal ECMA-262
and is exactly what a regex→grammar converter is likeliest to reject.

```
^[\s]*(?:[cC](?:[aA](?:[nN](?:[nN](?:[oO](?:[tT](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^tT][\s\S]*)?|[^oO][\s\S]*)?|[^nN][\s\S]*)?|[^nN][\s\S]*)?|[^aA][\s\S]*)?|[dD](?:[iI](?:[dD](?:[ ](?:[nN](?:[oO](?:[tT](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^tT][\s\S]*)?|[^oO][\s\S]*)?|[^nN][\s\S]*)?|[^ ][\s\S]*)?|[^dD][\s\S]*)?|[oO](?:[ ](?:[nN](?:[oO](?:[tT](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^tT][\s\S]*)?|[^oO][\s\S]*)?|[^nN][\s\S]*)?|[eE](?:[sS](?:[ ](?:[nN](?:[oO](?:[tT](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^tT][\s\S]*)?|[^oO][\s\S]*)?|[^nN][\s\S]*)?|[^ ][\s\S]*)?|[^sS][\s\S]*)?|[^ eE][\s\S]*)?|[^iIoO][\s\S]*)?|[nN](?:[eE](?:[iI](?:[tT](?:[hH](?:[eE](?:[rR](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^rR][\s\S]*)?|[^eE][\s\S]*)?|[^hH][\s\S]*)?|[^tT][\s\S]*)?|[vV](?:[eE](?:[rR](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^rR][\s\S]*)?|[^eE][\s\S]*)?|[^iIvV][\s\S]*)?|[oO](?:[nN](?:[eE](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^eE][\s\S]*)?|[tT](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[.A-MO-SU-Za-mo-su-zА-Яа-яЁё0-9_][\s\S]*)|[^eEoO][\s\S]*)?|[wW](?:[iI](?:[tT](?:[hH](?:[oO](?:[uU](?:[tT](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^tT][\s\S]*)?|[^uU][\s\S]*)?|[^oO][\s\S]*)?|[^hH][\s\S]*)?|[^tT][\s\S]*)?|[^iI][\s\S]*)?|[бБ](?:[еЕ](?:[зЗ](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[^зЗ][\s\S]*)?|[^еЕ][\s\S]*)?|[нН](?:[еЕ](?:[тТ](?:[A-Za-zА-Яа-яЁё0-9_][\s\S]*)|[A-Za-zА-СУ-Яа-су-яЁё0-9_][\s\S]*)|[^еЕ][\s\S]*)?|[^cCdDnNwWбБнН\s][\s\S]*)?$
```

**A first-character `anyOf` whitelist is NOT a faithful arm and is deliberately not built**: it
would over-forbid every value beginning with n/N/н/Н/б/Б/w/W/c/C/d/D.

The two forms are asserted to accept **exactly the same language** over a 33-string corpus
(`test_the_two_forms_accept_exactly_the_same_language`) and to agree, string for string, with
`polarity_norm.leading_match` (`test_the_pattern_forbids_exactly_what_the_normaliser_would_strip`).

## 4. Acceptance cases — checked in Python BEFORE any call, and re-checked in the run

MUST be **accepted** (a rejection here is a defect in the pattern, not a finding about the model):

| case | why it is in the list |
|---|---|
| `Network` | EN word on the `n` head |
| `Nominal` | `no` + a word character |
| `No. 5` | the `no(?!\.)` numbering edge |
| `нетто 5 кг` | RU word on the `не` head |
| `неправильно` | RU word on the `не` head, lexical negation WITHOUT a token |
| `notice period`, `нетканый материал`, `безопасность контура`, `5 mm`, `` (empty) | boundary and empty-value shapes |

MUST be **rejected**: `<token> open` for every member of `NEG_TOKENS`, plus `не`, `not`,
`Не открыт`, `NOT OPEN` (case), `  не открыт` (leading whitespace).

The probe writes these results as `self_checks` in its output and **exits non-zero** if any
fails. Python's `re` is not ECMA-262 and is not xgrammar: this proves the pattern expresses the
intended LANGUAGE, and says nothing about the gateway. That is the probe's question.

## 5. Protocol — six legs × two forms × two engines

Every call: `temperature=0.0`, one production-shaped extraction request
(`prompt.render_extractor_call`, extractor prompt `extractor-v1.3`, base schema sha
`961515d387787fbd8eb5b94a3d522b02a6ed74e9aef2eff719cddf1a9c309002`), `response_format/json_schema` with the constrained schema,
`extra_body={"cache": {"no-cache": true}}` (OI-57 — a replayed gateway answer is not a
measurement), ONE attempt (`retry_backoff_s = ()`, so a 500 is recorded rather than retried
three times), and the dispatcher's own admission (`km-dispatch`) unchanged.

| leg | question | how it is read |
|---|---|---|
| **1 acceptance** | does the grammar COMPILE? | HTTP 200 vs 500 per form × engine |
| **2 cooperative enforcement** | on a natural negation, does `value_raw` avoid the leading token? | count of emitted `value_raw` with a leading token (target 0) |
| **3 adversarial enforcement** | does it hold when the prompt DEMANDS the leading token? | same count, under an explicit instruction to emit it |
| **4 `strict` interplay** | is a refusal the grammar's or strict-mode's? | the same variant with `strict:false` |
| **5 decode-health** | does the grammar "hold" while the decode dies? | `finish_reason` / `stop_reason` / raw length / parse-ability — the `f1-grammar-probe.md:52-60` whitespace-runaway class |
| **6 cache posture / unconstrained control** | is a 500 the grammar or the endpoint? | the SAME request without the pattern, same engine, same cache-bust |

Engines: `km-extract-1` and `km-extract-2` — a grammar that compiles on one and 500s on the other
is itself the reading (the F1 probe ran both). The serve in force (`/version`, served names,
`max_model_len`, `quantization`) is recorded in the run's report before the first call.

## 6. Declared deviations and known gaps

* **D-1 (whitespace inside a multi-word token).** The regular arm models `does not` with a SINGLE
  space; `does  not` (two spaces) stays emittable under it. The lookahead arm spells `\s+`. The
  gap is recorded rather than hidden and is visible in legs 2/3 (an adversarial emission with a
  doubled space would be accepted by the regular arm and rejected by the lookahead arm).
* **D-2 (the comparator problem at mint).** The same constraint forbids `not less than 10` and
  `не более 5 мм`, forcing a paraphrase. This probe does NOT exempt the bound heads — it measures
  what the constraint does to those phrases (leg 2's RU chunk carries `не более 40 °C`
  deliberately). An exemption, or teaching `bounds.py` the paraphrases, is R2's build, not the
  probe's.
* **D-3 (the forced re-encoding).** The constraint forbids the leading token for BOTH polarities,
  so the `affirms`+leading-token form — which the session-27 four-cell table calls the LEGAL
  statement-of-absence form, and which the live census measures at 1,105 rows / 0.55 % of
  `affirms` — becomes un-emittable. That is an identity change on the class the fold table calls
  legal, and it is the same re-encoding R1+F would do by code. The probe reports the
  `affirms`-with-leading-token emission rate on the constrained arm (pre-registered expectation:
  0); the SEMANTIC question it raises belongs to decision 3b, not to this pack.

## 7. What this probe can and cannot conclude

* **CAN**: that a form compiles or is refused, per engine; that it is or is not enforced under a
  cooperative and an adversarial prompt; that the decode is or is not healthy under it.
* **CANNOT**: that R2 is better than R1 / R1+F / R1+FLIP. That is the A/B
  (`PREREG-oi123-r2.md`, unwritten until 3b), with OI-69's statistical within-vs-cross
  comparison — never a byte comparison — over k passes on both engines.
* **Decision rule, pre-registered:** if BOTH forms are refused at compile on both engines, **R2
  is dead** and 3b returns to R1 / R1+F / R1+FLIP. If a form compiles but is not enforced under
  leg 3, R2 is dead for the same reason (a prompt is not a mechanism — D-IMPL-191). If a form
  compiles AND is enforced, the A/B is pre-registered and R2 stays on the table.
* This probe is **not** a construct-validity gate on anything: its readings are HTTP statuses and
  emission counts on a handful of calls, not scores. No bar is pinned here.

## 8. Pinned artefacts

| artefact | sha256 |
|---|---|
| `eval/tools/oi123_schema_probe.py` | `20f84143d032cd9f1a71ddf3d0707db72af12a617b41bd3fb9fc575b6df3a60a` (**RE-PINNED** — see the note below; the pre-run pin was `d4f4899b…`) |
| `src/km/claims/polarity_norm.py` | `7f7774d9d2b5775a3d2fb1880296a4c12f093af53e1e151440b1f7b0cea9be68` |
| `schemas/extractor-output.schema.json` (base) | `961515d387787fbd8eb5b94a3d522b02a6ed74e9aef2eff719cddf1a9c309002` |
| `lookahead` pattern | `054a08a0ef40d3616c0f88a3d068ddf6c7298fa6342280621a1b06e45b7f3175` |
| `prefix_complement` pattern | `67421822deec076cea5fa3424c5e4cedbb1163c3b073578c600d0966088b4dbb` |

A tool change after the first live call invalidates the run; re-pin and say so.

**RE-PIN, 2026-09-07 (said out loud, as §8 requires).** The FIRST live run — 22 calls, both
engines, outputs kept as `eval/reports/session-75/oi123/gateway-probe-void1.{json,md}` — is
**VOID as a measurement of enforcement**. `_emitted_value_raws` iterated `chunks` as a LIST, but
the envelope root is an OBJECT keyed by chunk id (`schemas/extractor-output.schema.json`), so
every call that REACHED the model raised `AttributeError: 'str' object has no attribute 'get'`
and recorded no emission fields; the dry-run's scripted envelope carried the same wrong shape,
which is why the fault survived the pre-run dry-run. The fix is confined to the reader and to the
scripted client (two RED-first tests: `test_emitted_value_raws_reads_the_REAL_envelope_shape`,
`test_the_dry_run_client_answers_the_real_envelope_shape`). **No pattern, leg, chunk, engine,
schema, prompt or decision rule changed** — the two pattern shas and the `polarity_norm` sha are
unchanged — so the void run's leg-1 ACCEPTANCE readings (which are HTTP statuses taken before any
parsing) stand as corroboration, and the re-run repeats all 22 calls from scratch under the new
pin. §9's serve is unchanged and was re-read at the re-run.

**POST-RUN EDIT NOTE, 2026-09-07 (review round 2, M3 — said out loud, as §8 requires).** The two
run-time pins in the table above are the shas the 22-call run of 2026-09-07 executed under and
they are NOT rewritten. After that run — in commit `7d82fe8a`, the round-1 review fold — both
files were edited, so HEAD hashes differently:

| artefact | run-time pin (stands) | HEAD (sha256, with the commit that produced it) |
|---|---|---|
| `eval/tools/oi123_schema_probe.py` | `20f84143…` (`588e87ec`) | `331e1231…` (`7d82fe8a`, unchanged since) |
| `src/km/claims/polarity_norm.py` | `7f7774d9…` (`588e87ec`) | `bdfbb3e7…` (`8948204b`, review round 3) |

The module moved three times after the run; each state is named so a reader can check any of
them out and hash it (round-3 review M1: the earlier note pinned `e8c187d2…`, an uncommitted
working-tree state that verified against nothing — the commit sha is given beside the hash from
here on so an edit cannot drift the pin again):

| commit | `polarity_norm.py` sha256 | fold |
|---|---|---|
| `588e87ec` | `7f7774d9…` | the run-time pin |
| `7d82fe8a` | `834cccfe…` | review round 1 |
| `d7ed8e87` | `7be59e52…` | round-1 records (module untouched by the report edits) |
| `e6b6f88c` | `4c684a52…` | review round 2 |
| `8948204b` | `bdfbb3e7…` | review round 3 (m2 correlative shapes) |

What changed, and why no recorded reading moves:

* **`oi123_schema_probe.py`** — (m2) `is_grammar_refusal` now flags a 4xx/5xx whose body names a
  grammar problem, and the scripted dry-run client grew a 400 branch; (m3) the per-polarity
  `n_affirms*` emission counters were added. Both are REPORTING fields for a FUTURE run: the
  committed `gateway-probe.json`'s ten 400 rows still carry `grammar_refusal_candidate: false`
  under the OLD semantics, and no `n_affirms*` key exists in them at all. **Read the run's
  refusal verdict from `gateway-probe.md`, which states it in prose; the json's flag column is
  the pre-fold semantics.** No pattern, leg, engine, schema, prompt or decision rule changed —
  the two pattern shas are the same as they were before the first call.
* **`polarity_norm.py`** — the round-1 M4 `(?!\w)` guard on `_LEADING_RE`, the round-1 idiom /
  lexical-comparator / `date` / punctuation refusals, and the round-2 M1 interior-first order
  plus the m5 correlative rule and the round-3 m2 correction to it (a refusal shape; it does
  not touch `leading_match`). Only ONE probe column reads this module: each row's
  `value_raw_with_leading_token`. Recomputing that column from the run's stored
  `value_raw_sample` under HEAD's `leading_match` reproduces every recorded list exactly (12
  rows carrying emissions, checked by the lane at every round including round 3, not only by
  the reviewer) — no recorded emission has a non-ASCII, non-Cyrillic character adjacent to a
  token, which is the only shape
  the guard moves. The refusal rules do not enter the probe at all.

The probe's own conclusion (R2 is not alive on this serve) rests on HTTP statuses and body text,
neither of which either file produces.

## 9. Serve (filled in immediately before the first call, never after)

Read 2026-09-07 ~**15:27Z**, before the first live request of this pack. *(Correction, round-1
review m4, made after the run and marked as a correction rather than a silent rewrite: this line
originally read "~08:47Z", which is impossible — the box is UTC, the lane's first commit is
15:00:42Z, this §9 was committed at 15:28:26Z and the first live request's own `utc` is
15:28:44Z. Only the recorded READ TIME was wrong; the values below are the machine reads that
were taken, unchanged.)* `vllm_build` and the
served identity are MACHINE reads (`GET /version` and `GET /v1/models` on each engine's own
port, the tier-0 method — never an attestation); the family probe below is the gateway read.

| field | value |
|---|---|
| `vllm_build` | `0.28.0` (engine `/version` on :8000 and :8001); gateway `system_fingerprint` `vllm-0.28.0-d2a546fb` on both aliases |
| served names | `km-extract-1` (gpu-host.local:8000, `root` = `Qwen/Qwen3.6-35B-A3B-FP8`), `km-extract-2` (gpu-host.local:8001, same `root`) — identity CONFIRMED per alias, no shared-port ambiguity |
| `quantization` | FP8 (from the served weights id `Qwen/Qwen3.6-35B-A3B-FP8`; the pinned incumbent serve, D-IMPL-249/250) |
| `max_model_len` | `65535` on both engines (engine-reported) |
| `max_tokens` cap | `[extraction].max_output_tokens` hand cap 30720, symmetric on both endpoints (owner rule); this probe requests 4096 |
| family probe | `POST /chat/completions`, `max_tokens=2`, cache-busted, via the LiteLLM gateway: **km-extract-1 HTTP 200** (`finish_reason` `length`, 0.055 s), **km-extract-2 HTTP 200** (`length`, 0.051 s) |
| plane token holder / window | L3, granted by the controller for the R2 gateway probe only (session 75, wave 1) |
