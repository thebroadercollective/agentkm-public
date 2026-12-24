# adjudication calibration gold — `gold-2026-08`

Human ground truth for the machine-adjudication plane (session-39 Package 4 §3.4).
Reset-survivable by construction: every row carries its own evidence snapshot and
is keyed by content, so this directory keeps working after the dev-era backlog
dissolves.

## Provenance

- draw seed: `s39-adjudication-gold` · drawn 2026-08-20T00:02:17.291121+00:00
- drawn 270 · adjudicated 270 · not adjudicated 0
- strata: `{"middle_band": 180, "two_high_llm": 20, "homonym_divert": 20, "ann_uncorroborated": 15, "twin_sweep": 10, "llm_new": 10, "veto_section_label": 8, "veto_year": 5, "veto_designator": 2}`
- shortfalls at draw time: `{}`
- human-touched items excluded from the population: 1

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
[
  {
    "source": "resolver",
    "path": "middle_band",
    "n": 20098,
    "avg_score": "0.708"
  },
  {
    "source": "relate",
    "path": "middle_band",
    "n": 13027,
    "avg_score": "0.725"
  },
  {
    "source": "relate",
    "path": "two_high_llm",
    "n": 5227,
    "avg_score": "0.984"
  },
  {
    "source": "relate",
    "path": "ann_uncorroborated",
    "n": 3161,
    "avg_score": "0.911"
  },
  {
    "source": "resolver",
    "path": "homonym_divert",
    "n": 2563,
    "avg_score": "1.000"
  },
  {
    "source": "relate",
    "path": "homonym_divert",
    "n": 2118,
    "avg_score": "1.000"
  },
  {
    "source": "resolver",
    "path": "ann_uncorroborated",
    "n": 686,
    "avg_score": "0.897"
  },
  {
    "source": "twin_sweep",
    "path": null,
    "n": 542,
    "avg_score": "0.942"
  },
  {
    "source": "resolver",
    "path": "llm_new",
    "n": 253,
    "avg_score": "0.938"
  },
  {
    "source": "resolver",
    "path": "year_veto",
    "n": 43,
    "avg_score": "0.922"
  },
  {
    "source": "resolver",
    "path": "section_label_divert",
    "n": 42,
    "avg_score": "0.806"
  },
  {
    "source": "relate",
    "path": "section_label_divert",
    "n": 16,
    "avg_score": "0.831"
  },
  {
    "source": "resolver",
    "path": "designator_veto",
    "n": 11,
    "avg_score": "0.851"
  },
  {
    "source": "relate",
    "path": "designator_veto",
    "n": 7,
    "avg_score": "0.886"
  },
  {
    "source": "relate",
    "path": "year_veto",
    "n": 6,
    "avg_score": "0.921"
  }
]
```
