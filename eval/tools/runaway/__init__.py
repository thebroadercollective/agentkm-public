"""Plan RUNAWAY (session 122, Rev 7) row R4 — the committable census / demonstration instruments.

REPORT-ONLY (a diagnostic is not a gate, D-IMPL-278 decision 1): each reads FROZEN inputs only (the gateway ledger
files, PageText artifacts, the tracked bake-off raw.jsonl, the input files under ``inputs/``) and prints COUNTS. None
reads a database and none calls a model. Ported from the plan's probes (eval/reports/session-122/plans/runaway/probes/
p07 + p07b, p08, p04c, p05, p24, p26, p29) with their hard-coded paths made arguments.
"""
