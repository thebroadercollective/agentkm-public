"""Shared human-review machinery (session-39, contract §1.3 — "build once, used by several").

Package 4 builds it; Package 2c, Package 3 and Package 4 itself consume it, under the
names Package 2's plan §4.6 pinned:

* :mod:`km.review.qa_sampler` — the stratified QA draw, including the arm-callable
  ``draw_fn`` variant Package 3's unfiled-ledger sampler needs (plan §14 AM-1(a)).
* :mod:`km.review.qa_gate` — the persisted darken gate (``km.adjudication_gates``,
  migration 0033) and the human-verdict recorder.

The single authority for the interface is ``docs/plans/session-39/qa-gate-interface.md``.
It lives OUTSIDE ``km.api`` on purpose: 2c's auto-close, P3's weekly draw and P4's standing
stage are CLI/timer callers, and none of them should have to import a FastAPI router to ask
whether a gate is dark.
"""

from __future__ import annotations
