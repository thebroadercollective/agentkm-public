"""E6 model-stack validator (D-IMPL-241) — the runnable probe/validator package.

Every tier writes under ONE run directory
``eval/reports/session-<N>/e6/<window>/<arm>/<tier>/`` with ``raw.jsonl`` (resumable) +
``scored.json``; the scorecard reads only those files plus
``eval/packs/model-validator/bars.toml``, whose sha256 is frozen into the first candidate's
arm record. Nothing here enables a timer or edits ``km.toml``.

**What touches production ``km``, exactly** (`[B1]` — the earlier blanket "touches no production
data" was false, and a false safety claim is worse than none):

* READ-ONLY, inside a rolled-back SAVEPOINT: the resolution and contradiction suites' DEV
  adapters, and the offset/config reads the gfail and realcorpus legs make. Nothing is committed.
* WRITTEN: the window-2 task leg ONLY, and only into the database its required ``--task-dsn``
  names — which may not be ``km``. ``km-eval run --suite task --adapter live`` answers each gold
  question through ``km.retrieval.ask.run_ask``, which PERSISTS an ``answers`` row and its
  ``retrieval_traces``; run with the inherited ``KM_DATABASE_URL`` those rows would land in
  production. Tier 3 writes only ``km_e6``, and the census REFUSES any other database.

Model access is ONLY via the LiteLLM stable names through ``km.common.llm`` (NFR-1); the only
direct reads are the dispatcher's ``GET /status`` (via ``km.dispatch.status``) — health
questions, not stage calls.

Run it as ``python -m model_validator <subcommand>`` with ``eval/tools`` on ``PYTHONPATH``.
"""

from __future__ import annotations

from pathlib import Path

#: Repo root — ``eval/tools/model_validator/__init__.py`` is three levels down.
REPO_ROOT = Path(__file__).resolve().parents[3]

#: The frozen input packs this validator reads (never written at run time).
PACK_DIR = REPO_ROOT / "eval" / "packs" / "model-validator"

__all__ = ["PACK_DIR", "REPO_ROOT"]
