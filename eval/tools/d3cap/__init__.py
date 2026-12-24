"""Session 143 lane s143-d3cap: capture, BEFORE the Wave 10 reset, the store-bound inputs of the d3 sites (plan
docs/plans/session-143/wave-10-pre-reset-plan.md section 5; R-143-3).

``disambig``     D3: recorded production disambiguator candidate lists, frozen with today's display text (read-only km).
``ask_canary``   D5 (CITE-CAL): production ``run_ask`` answers with every cited block, whole (writes what /ask writes).
``pool_canary``  D6 (SUBFLOOR-BROAD): the production point path's rescored rerank pool with its tau and every pool
                 passage's text (read-only km: the engine's every connection is a READ ONLY session).

Every text-bearing output is refused outside a ``local-only/`` directory (LANE.09); the tracked output is counts only.
"""
