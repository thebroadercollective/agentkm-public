"""Machine-adjudication plane (Package 4, session-39).

A standing stage, so it lives in ``src/`` — ``eval/tools/dev_adjudicate.py`` is FROZEN as
the v1 historical tool (it owns the ``dev-llm-adjudication`` actor and the committed
session-22 revert evidence) and is not modified by this package.

Task-0 status of each module (plan §2 / §12):

- ``actors``   — REAL. Campaign-actor vocabulary + the AM-4 machine-actor allowlist.
- ``features`` — REAL. Deterministic, pure pair features (translit-aware equality,
  alias/identifier overlap, class/type compatibility, claim counts). Importable by
  resolve/relate later for the MJ-4 deterministic stamp rider; NOT wired at mint here,
  and it never makes a model call.
- ``packs``    — INTERFACE PIN. Data shapes are real; ``build_pack`` / rendering are
  Lane B's. Lane A renders the 270 owner packs via ``eval/tools/merge_pack_gen`` directly
  (plan §14 AM-2).
- ``verdict``  — INTERFACE PIN. The verdict/decision vocabulary and the ``DecisionRecord``
  JSONL line schema (§5.7) are real, because BOTH lanes are written against them; the
  tier pipeline ``decide()`` is Lane B's.

The QA sampler and the persisted darken gate are SHARED machinery (contract §1.3) and
live under ``km.review`` — Package 2c and Package 3 import them under those names
(plan §14 AM-1). See ``docs/plans/session-39/qa-gate-interface.md``.
"""

from __future__ import annotations

from km.claims.adjudication import actors, features, packs, verdict

__all__ = ["actors", "features", "packs", "verdict"]
