# adjudication calibration gold — `gold-2026-08-cert-attempt2`

Human ground truth for the machine-adjudication plane (session-39 Package 4 §3.4).
Reset-survivable by construction: every row carries its own evidence snapshot and
is keyed by content, so this directory keeps working after the dev-era backlog
dissolves.

## Provenance

- draw seed: `cert-s45-attempt2` · drawn 2026-08-22T02:58:54.508772+00:00
- drawn 300 · adjudicated 300 · not adjudicated 0
- strata: `{}`
- shortfalls at draw time: `{}`
- human-touched items excluded from the population: None

**Supersession.** This gold was drawn POST-OI-190, so it supersedes the pre-batch
population assumed by the ratified session-37 band-retuning design. The population
census at draw time is in `population_census` below.

## Files

- `items.jsonl` — one row per gold pair: `pair_key`, producer stratum, decile,
  score, and the full per-side evidence snapshot (canonical name, class/type,
  status, claim_count, aliases, up to 4 claims with `doc_sha256` + filename +
  quote + attribute surface + raw value).
- `verdicts.jsonl` — `pair_key`, human verdict (`accept`/`reject`/`unsure`), note,
  `decided_at`, actor, and `effect` (what actually happened in the DB — an
  `accept` recorded under `--accepts=defer` did NOT merge).

⚠ item_id and entity_id are LIVE-DB pointers and do NOT survive a reset. pair_key is the durable content key; match on it and nothing else.

## Re-keying after a reset

1. Re-run the plane over the new queue; its decision stream carries `pair_key`.
2. Match gold to decisions on `pair_key` — `eval/tools/adjudication_calibrate.py`
   does exactly this and reports unmatched gold as MISSING EVIDENCE, never as
   agreement.
3. Gold that does not re-key stays usable OFFLINE: the snapshots here are enough
   to score a model with no database at all.

## Population census at draw time

```json
[]
```
