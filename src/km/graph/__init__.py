"""The new knowledge graph (Wave 11 phase K3; DESIGN-KG r1.5; PLAN-K3 r0).

PACKAGE MAP (PLAN-K3 r0 PC-6; the owner of each sub-package is the lane named, by PLAN-K3 r0 section 3):

* :mod:`km.graph.contract` — lane L1 (CF-1): the interfaces every other lane codes against — the closed vocabularies,
  the name-key function, the mention and hand-over rows, the four shared SQL fragments, the lever view, the removal
  rule protocol, the replay-source interface and the column lists of the ten new tables. NO behaviour beyond pure
  functions; a lane changes a contract item only through lane L1 and the merge pre-screen (TST.07).
* :mod:`km.graph.errors` — lane L1: the graph's exception classes (each with its row in
  tests/unit/orchestrator/test_outage_classify.py, TST.08). A Wave B lane's new class is added here by fragment.
* :mod:`km.graph.subjects` — lane L2: standing, mentions, admission (the `admit` stage), detach, retire, holders and
  the reader-census registry.
* :mod:`km.graph.link` — lane L3a (the plane, the `link` stage) except ``generators/``, ``vetoes/`` and ``data/``,
  which are lane L3b's.
* :mod:`km.graph.properties` — lane L4. :mod:`km.graph.conflicts` — lane L5. :mod:`km.graph.rebuild` — lane L9b.

Nothing in this package is read by production code at CF-1: every reader of a new column or a ``[graph.*]`` lever
lands behind a default-off lever (DESIGN-KG A-5; DEP.05).
"""
