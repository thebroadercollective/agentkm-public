"""OI-380 — the machine TENSION adjudicator. DARK: nothing here writes to a store until a certificate
exists (``certified.TENSION_CERTIFIED_CONFIG_SHA`` is ``None`` at landing) AND the ``tension_plane``
gate is lit AND the serve reports the certificate's own root.

Plan: ``eval/reports/session-109/lanes/oi380/PLAN.txt`` (row T1, folds r1). Design baseline:
``docs/plans/wave-8/w8-3/lane-A-oi380-tension-adjudicator-design.md``. Owner rulings R-109-3 (build +
certify in Wave 8) and R-109-32 (stage 1 now, offline on a judged draw; the live-apply stage in Wave 9;
no machine dismissal is written to the E-final ``km``).

The two invariants, before anything else (CLAUDE.md invariant 3, contract row 14):

* the machine's ONLY write is ``km.tensions.dismissed_spurious = true`` plus one audit row — never
  ``status``, never ``visibility``, never ``ttype`` (re-labelling vacates the producer's
  ``(ttype, dedupe_key)`` key and the next contradict run re-mints the row), never
  ``claims.superseded_by``;
* a tension row is NEVER deleted. Reversal is an UPDATE back to ``false`` plus an audit row, by
  campaign (``writeback.revert_campaign``) or per tension by a HUMAN (``writeback.reinstate``).

THIS plane's contract is unchanged by P-1 (R-147-82, K3 lane L5). INV.03 as amended allows ONE other machine plane, the
conflict plane (``km.graph.conflicts``; dark behind ``[graph.conflict].acts`` and its own gates per cell), to hold, show
and, on code-checked document evidence only, supersede. A row that plane has settled is not dismissed here
(``writeback.apply_record``), and a person's reinstatement here releases it from that plane too.

Modules: ``verdicts`` (the enum vocabulary and replicate reconciliation), ``packs`` (the model payload
and the pole snapshot), ``config`` (configuration identity + the contradiction-engine identity),
``certified`` (the pinned certificate — empty), ``writeback`` (dismiss / revert / reinstate /
verify-clean), ``campaign`` (the fanned-out scorer and the serve door).
"""
