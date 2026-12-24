"""TC-FA-4 instrument: the Farsi extractor-prompt A/B with no-regression legs for en, ru and zh (plus the R-142-120 A0 arm).

The card is ``docs/plans/session-142/farsi/TEST-CARD-TC-FA-4.md`` (the A/B verdict) and
``docs/plans/session-142/farsi/TEST-CARD-TC-FA-4-A0.md`` (the before/after of the version bump, R-142-120). The
instrument reads the extractor arms on the SAME gold items, through the SAME live extraction path the gate readings use
(``km.evalx.adapters_live_claims.LiveExtractionClaimAdapter.extract``: one passage = one pseudo-chunk, one pass,
production request body, guided JSON, cache busted), and scores without a model.

Modules (each states its own contract):

* ``legs``    the legs (fa real key-fact pack, fa synthetic slice, en / ru / zh / mixed suite rows) and their audit;
* ``arms``    the arm file (A0, A, B: prompt file + km.toml + declared first-class set + rendered sha) and its checks;
* ``score``   per-item tallies (the suite scorer for en/ru/zh, the anchor cover rule for fa), leg metrics, the paired
  item bootstrap, the A-versus-A discordance;
* ``verdict`` the margins, the stop rule, the per-leg and whole verdict rule;
* ``sim``     the C4 simulation: SYNTHESIZED prediction files (R-139-13) scored by the real scorer and read by the
  real verdict rule;
* ``drive``   one arm-run over the legs on the fan-out, under the stop rule (identity per leg, thinking, call ceiling);
* ``cost``    the computed model-call cost of the sitting;
* ``selftest`` the zero-cost card evidence (C1-C4, STAGING);
* ``cli``     the runline.

Nothing here writes a database. Only ``drive`` (through the client the CLI builds) reaches the model plane, and only
with ``--go``. Text-bearing outputs (predictions with quotes, fa unit ids) go under a ``local-only/`` directory; every
tracked output is text-free and carries no fa label id (LANE.09, EVAL.14).
"""
