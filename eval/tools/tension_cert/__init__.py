"""OI-380 stage 1 — the machine tension adjudicator's CERTIFICATION instruments (lane T380, session 116).

PLAN: eval/reports/session-116/lanes/t380/PLAN.txt (rev 1.1). Every module here is PURE over files
(frame snapshots, decision logs, label files) except ``frame`` (a READ-ONLY census of a CLONE) and
``serve_guard`` (metadata reads of the engine root). No module here writes a database or calls a model.
Corpus text lands only under ``<run-root>/local-only/`` (gitignored); committed outputs are counts.
"""
