"""Offline d3 trial harnesses for trials 0, 1 and 2 (plan steps F-T0, F-T1, F-T2; lane d3-harness, session 142).

Each harness reads a NAMED, FROZEN pack (refused unless its name, trial and pinned manifest hash are the card's),
asks d3 every item through the shared model client's ``decide()`` — injected, see :mod:`d3trials.contract` —
inside the identity bracket, at the width the resolver gives, and writes the record its test card scores. The
scoring is the cards' own reference rule (:mod:`d3trials.score`). No harness adds a call to a live path; none is
run against d3 by this lane.

Modules: contract (the injected surface), spec (one trial's shape), t0 / t1 / t2 (the three trials), registry,
pack (load and refuse), driver (calls, slices, shards, resume), record (assemble), score (fit and read), gocount
(the GO packet's call count), cli.
"""
