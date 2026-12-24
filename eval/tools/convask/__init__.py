"""Conversational Ask measurement instrument (session 141 P3 lane DRIVER; IMPLEMENTATION-PLAN Rev 2.2 §5 "Lane DRIVER";
DESIGN Rev 2.3 §11).

Modules:

* :mod:`convask.pack_schema` — the scripted-conversation PACK schema (shared with lane PACK) and its validator.
* :mod:`convask.arms` — the arms: ``conv`` and ``isolation`` (live), ``planted-omission``, ``planted-unsupported`` and
  ``concatenation`` (derived from the conv arm's REAL outputs, R-139-13).
* :mod:`convask.driver` — runs every item through ``km.conversation.turn.run_turn`` (conv) and
  ``km.retrieval.ask.run_ask`` (isolation) on a clone, fanned out across items.
* :mod:`convask.identity` — engine identity read at start / end (void on change).
* :mod:`convask.judge` — the km-verify judge adapter (kmeval's judge client) and the blind cited views.
* :mod:`convask.score` — deterministic metrics, judged per-turn scores, per-arm aggregates, paired comparison.
* :mod:`convask.cost` — the GO-packet cost estimator.
* :mod:`convask.repeat` — C4 repeatability (k repeats, P_same) and the known-better / known-worse calibration hooks.

Text discipline: corpus-bearing text (user texts, answers, sources, standalone queries) is written ONLY under
``<run-root>/local-only/``; every other record carries ids, counts, enums and timings.
"""
