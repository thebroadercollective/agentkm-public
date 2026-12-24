# `zh-fts-bench` — frozen Chinese FTS retrieval pack (E9 B1, leg 2)

Synthetic, committable, deterministic. Authored in session 65 (2026-09-02) for
`docs/plans/evolution-2/e9-b1-task-plan.md` Task 7. The pre-registration —
target, metric definitions, relevance rule, execution conditions — is `PREREG.md`
and was committed **before** the runner existed. Read it first.

## Files

| file | shape |
|---|---|
| `passages.jsonl` | 200 rows `{"id": "p0001", "text": "<80–300 zh chars>", "topic": "<slug>"}` |
| `queries.jsonl` | 40 rows `{"id": "q01", "query": "<str>", "relevant": ["p0001", …], "kind": "sub-run"\|"designator"\|"quoted-phrase"}` |
| `PREREG.md` | the pre-registration (target `recall@20(sub-run) ≥ 0.60`) |

Ids are stable and zero-padded; `p0001`–`p0025` are the first topic, `p0026`–`p0050` the
second, and so on in the order of the topic table below.

## Passages

| topic | ids | subject |
|---|---|---|
| `chiller` | p0001–p0025 | 制冷机组 / 冷水机组 — capacities, evaporating and condensing temperatures, IPLV, refrigerant charge |
| `pump` | p0026–p0050 | 水泵 — flow, head, NPSH, mechanical seals, impeller trimming, variable speed |
| `valve` | p0051–p0075 | 阀门 — butterfly/globe/check valves, PN ratings, leakage classes, control-valve authority |
| `heat_exchanger` | p0076–p0100 | 换热器 — plate area, LMTD, fouling factors, plate packs, cleaning |
| `fan_ahu` | p0101–p0125 | 风机 / 空调机组 — airflow, total pressure, cooling coils, filters, VAV static pressure |
| `compressor` | p0126–p0150 | 压缩机 — discharge temperature, lubrication, capacity control, protections |
| `piping_insulation` | p0151–p0175 | 管道与保温 — insulation thickness, supports, weld inspection, pressure testing |
| `control_instrumentation` | p0176–p0200 | 控制与仪表 — transmitters, PLCs, BAS communication, calibration |

Every passage is 80–300 characters (measured: min 80, mean 94, max 153) and unique. Each
carries at least one sentence with numeric detail (a standard number, a model code, a
temperature, a pressure or a tolerance), because designator material is what the `simple`
configuration must carry verbatim through the bigram leg.

**Distractors are deliberate.** Passages of the same topic that do not carry a query's term
are not relevant, and several near-miss compounds sharing bigrams with query terms are planted
on purpose — `冷水机组` against `制冷机组`, `冷凝水` against `冷凝器`, `换热面积` against
`换热器`, `止回阀` against `蝶阀`. An unquoted zh query is an AND of overlapping bigrams (a
bag, not a phrase), so these are exactly the shapes that cost precision.

## Queries

30 `sub-run` (2–6 characters, none of them a whole passage), 5 `designator` (pure-ASCII GB/T
numbers and model codes — these carry no Han, so at query time they take the pre-B1 arms, and
what makes them findable is that the *index* side split the ASCII run out of its Han
neighbours), 5 `quoted-phrase` (a Han phrase in ASCII double quotes → `<->` phrase semantics
over consecutive bigrams).

`relevant` was labelled by exact-substring containment against the passages as authored
(the rule is stated in `PREREG.md` §2). Mean relevant per query 3.15, min 1, max 8 — all far
below k = 20, so recall is never capped by the cut-off.

## Running it

```bash
source .venv/bin/activate; set -a; . /etc/km/env; set +a
export PYTHONPATH="$PWD/src:$PWD/eval/tools"
KM_DATABASE_URL="${KM_DATABASE_URL%/km}/km_test" python eval/tools/zh_fts_bench.py \
  --json-out eval/reports/session-65/e9-b1/leg2-zh-fts-bench.json
```

Requires migration `0040` on `km_test` and the zh leg in `hybrid.fts_arm`. The runner refuses
any DSN that is not `km_test`, inserts the pack inside one transaction and rolls it back, so it
leaves no rows behind.

## Provenance

Synthetic content written for this bench; it is not corpus text and carries no customer or
project data, which is why it is committed in full rather than redacted.
