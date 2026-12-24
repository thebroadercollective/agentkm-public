"""Stage-registry wiring (Wave 3a Task 14).

Importing this module imports every stage-handler module so their
`@register(<stage>)` side effects run — worker processes and tests import
THIS module, never the handler modules individually. `ALL_STAGES` is the
pinned stage graph order (docs/plans/wave-3a-spine-ingest.md "Fixed
interfaces"); the registry-completeness test asserts the two stay in sync.
"""

from __future__ import annotations

import km.claims.advisory_sweep  # noqa: F401  — registers 'advisory_sweep'
import km.claims.cluster  # noqa: F401  — registers 'cluster'
import km.claims.contradict  # noqa: F401  — registers 'contradict'
import km.claims.extract  # noqa: F401  — registers 'extract'
import km.claims.relate  # noqa: F401  — registers 'relate'
import km.claims.resolve  # noqa: F401  — registers 'resolve'
import km.graph.link.stage  # noqa: F401  — registers 'link' (K3 CF-1: a stub that refuses; lane L3a's body)
import km.graph.subjects.admit_stage  # noqa: F401  — registers 'admit' (K3 CF-1: a stub that refuses; lane L2's body)
import km.ingest.chunk  # noqa: F401  — registers 'chunk'
import km.ingest.embed  # noqa: F401  — registers 'embed'
import km.ingest.figure_stage  # noqa: F401  — registers 'figure' (A8 / L2)
import km.ingest.identify  # noqa: F401  — registers 'identify'
import km.ingest.langdetect  # noqa: F401  — registers 'langdetect'
import km.ingest.normalize  # noqa: F401  — registers 'normalize'
import km.ingest.ocr  # noqa: F401  — registers 'ocr'
import km.ingest.parse  # noqa: F401  — registers 'parse'
import km.synth.regen_pages  # noqa: F401  — registers 'regen_pages' (Wave 5; bootstrap stub -> Task 8)

#: Pinned stage order: identify → parse (⇄ ocr) → figure → normalize → langdetect → chunk →
#: embed → extract → resolve → relate → admit → link → contradict (cluster = recompute/repair pass,
#: not in the per-doc chain; Wave 4, docs/plans/wave-4-claim-layer.md "Fixed interfaces").
#: `admit` and `link` (session 147, K3 CF-1; DESIGN-KG r1.5 1.0 A-1: resolve -> relate -> admit -> link ->
#: cluster / contradict) are the new graph's two stages, registered here ONCE by lane L1. At CF-1 their handlers are
#: stubs that refuse and NO code path enqueues them (relate still routes to contradict): the per-document chain is
#: unchanged until lanes L2 / L3a re-route it behind [graph].enabled. Both are claim stages by position (below).
#: advisory_sweep (Task 13) is an eval-driven FR-E2 repair pass — doc_id-NULL jobs
#: enqueued by km-eval, also outside the per-doc chain.
ALL_STAGES: tuple[str, ...] = (
    "identify",
    "parse",
    "ocr",
    # A8 / L2 (design §4.2): the figure stage runs BEFORE normalize so its transcription half
    # becomes CANONICAL text rather than a retrieval-only caption. Every document hops through
    # it; a figure-less document's hop is a genuine pass-through (no artifact rewrite, no model
    # call), which is what makes a universal hop affordable at pool 2.
    "figure",
    "normalize",
    "langdetect",
    "chunk",
    "embed",
    "extract",
    "resolve",
    "relate",
    "admit",
    "link",
    "contradict",
    "cluster",
    "advisory_sweep",
    "regen_pages",
)

#: PUS-T2.2 (docs/plans/session-142/pus/CONTRACTS.md section 4.3; DESIGN section 2.6): the CLAIM stages are every
#: stage after ``embed`` in :data:`ALL_STAGES`, derived BY POSITION (never typed), so a stage added after ``embed``
#: joins the set without an edit here. The personal claim leaves them queued in the retrieval phase and for a
#: document whose figure pass is deferred. Pinned by tests/unit/orchestrator/test_pus_stage_sets.py.
CLAIM_STAGES: tuple[str, ...] = ALL_STAGES[ALL_STAGES.index("embed") + 1 :]

#: The OCR stage: the personal claim also leaves it queued in the retrieval phase (mismatch M12: "waiting for OCR").
OCR_STAGE = "ocr"
