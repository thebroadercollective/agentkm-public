"""The d3 RECORD-ONLY recorders (session 143, lane s143-d3rec; owner rulings R-143-11 / R-143-14).

d3 decides nothing. At a handful of production decision points a stage, when its km.toml lever is on and the
document falls in the seeded sample, writes a small row into ``km.decide_records`` inside its OWN transaction
(:mod:`km.decide.hooks`); a separate singleton process (:mod:`km.decide.drainer`, ``km decide-recorder``) asks
d3 about it and writes the answer onto the same row. No production code path calls d3, reads its identity or
waits on the drainer. Design: eval/reports/session-143/lanes/s143-d3rec/DESIGN.txt (r1).

* :mod:`km.decide.sites`  — the closed vocabularies, the levers, the sample, the questions;
* :mod:`km.decide.hooks`  — the in-stage collector and the bounded, savepointed writer;
* :mod:`km.decide.retrieval` — the report-only /ask hooks (they ride the transactions /ask already commits);
* :mod:`km.decide.state`  — the drainer-side state builders (carried or re-derived);
* :mod:`km.decide.drainer` — the drainer process;
* :mod:`km.decide.status` — the read side (the degradation probe and the export).
"""
