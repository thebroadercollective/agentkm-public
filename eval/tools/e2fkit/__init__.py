"""The E2f two-read label kit (CARD-E2F r2, eval/reports/session-146/research/E2f-floor-reread/; owner R-146-9, R-146-48;
SURGE992-REBUILD-COST section 4 B7). STANDARD tier. Nothing here calls a model, dispatches an agent or writes a
database: it stages files for the controller's dispatches and reads what comes back.

  common  paths, the kit-owned PIN lines, the tag door (EVAL.14), the local-only guard (LANE.09), round_audit loader
  rule    the rule of card section 4 (the spec tools/e2f_rule.py with a per-kind read floor; cal_label_kit's fold,
          adjudication kit and adjudication fold imported unchanged)
  stage   staging (LANE.14 byte budget), the per-shard transcript audit (LANE.04), collection, what is owed, the canary
          check and the fold
  meter   the transcript meter (oi791s1.meter's billing; INFORMATION ONLY under R-146-48)
  sim     the zero-cost simulations of the card (C3, C4, option (b)), on a built kit's real structure
  agents  the labeller fork (e2f-floor-labeller-opus), installed by the controller in <main>/.claude/agents/

THE RUN ORDER (card r2 section 6; R = the run root, durable, outside any worktree; its kit is ONE
`cal_label_kit.py build ... --n-neg-topic 80 --shards 4` with --shard-dir R/local-only/kit/shards, --registry
R/local-only/kit-registry/registry.json, --report R/kit/kit-report.json; every step from the main checkout with
PYTHONPATH=<main>/src:<main>/eval/tools):
  1  python -m e2fkit check --run R                       every kit-owned PIN line of the card equals its file
  2  python -m e2fkit verify-installed --run R --agents-dir <main>/.claude/agents
  3  python -m e2fkit stage-canary --run R --tag <PREREG tag>      lane 0 of read 1 and of read 2
  4  per shard: audit-mark --shard S; dispatch subagent_type e2f-floor-labeller-opus with the prompt FILE PATH as the
     whole prompt; audit --shard S --transcripts <the session's subagents dir>
  5  status --run R; stage-owed --run R --tag T (re-issues, lane 0's adjudication, a repair) until status is ready;
     meter (information); canary-check --run R (exit 3 = STOP: back to the controller)
  6  stage-main --run R --tag T; the same loop (step 4); stage-owed until status is ready (re-issues, the adjudication,
     repairs, third reads); meter before any repair lane or third reads (information)
  7  fold --run R --out R/fold.json --u-clean-out R/local-only/u-clean.json      the verdict, once
"""
