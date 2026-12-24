# kmeval — LLM candidate evaluation for AgentKM

kmeval measures how good an arbitrary LLM would be behind AgentKM's `km-extract`, `km-generate` and `km-adjudication`
endpoints, and says whether the difference between two models is real. It runs AgentKM's own production functions
(from the `km` package pinned at a git sha, with a frozen km.toml snapshot) against frozen, versioned packs of inputs
and gold, records every call, and scores the stored outputs afterwards. It lives on its own Linux container,
has no connection to any AgentKM database or service, and is operated through a small web UI. Speed and serving
configuration are not scored. A kmeval result supports a decision; it certifies nothing inside AgentKM.

The HTTP API is described in [`API-CONTRACT.md`](API-CONTRACT.md). This is a partial, read-only publication: the packs,
the `km.toml` snapshot and the operator instructions are not included, so kmeval cannot be run from this repository
alone.

## Architecture

```
 dev box (agentkm checkout)                          evaluation container (Ubuntu 24.04, 4 cores / 8 GB)
 +------------------------------+   publish.sh     +-----------------------------------------------------+
 | modeleval/packbuilder/        | --------------> | /srv/kmeval/packs/<pack-id>/   (read-only packs)     |
 |  reads the FROZEN source      |  (rsync + ssh,   | /opt/kmeval/km-<sha12>/  pinned km tree + own venv   |
 |  bundle, never the live store |   install.sh)    | /srv/kmeval/km.toml      frozen snapshot + record    |
 | modeleval/frontend (vite)     |                  | kmeval-api    FastAPI + built SPA, :8090             |
 +------------------------------+                  | kmeval-runner daemon; a thread per run, subprocesses |
                                                    |   +- recording proxy (alias rewrite, identity)       |
                                                    | /srv/kmeval/db/kmeval.sqlite   SQLite (WAL)          |
                                                    +-----------------+----------------+-------------------+
                                                                      v candidate      v judge (km-verify)
                                                          LiteLLM gateway litellm:4000 (or any OpenAI URL)
```

Runs execute in parallel; two runs whose candidates share host:port AND model name queue, first in first out
(`kmeval.runner.common.serve_key`).

Flow of one run: preflight (about 20 tiny unscored calls) -> generate (production functions, every call persisted)
-> score (deterministic, per suite, own process) -> judge (extract and generate only; cached; canaries always
uncached) -> summarise (bootstrap CIs, issue catalogue). Compare uses a paired bootstrap, a noise floor and a minimum
detectable difference (MDD).

## Repository layout

```
modeleval/
  README.md  API-CONTRACT.md  pyproject.toml  pyrightconfig.json  gate.sh
  kmeval/        the service: api/ runner/ capture/ (recording proxy) suites/ scoring/ judge/ stats/ preflight/
                 issues/ compare.py registry.py packs.py db.py kmpin.py __main__.py (admin CLI)
  packbuilder/   dev-box only: corpus, export_clone, export_han_dump, export_embeddings, bundle, select, dedup,
                 build_extract, build_generate, build_adjudication, build_link + link_store (the merging pairs as the
                 graph link stage asks them), validate_gold, contexts, publish, fidelity (are the requests
                 production's?)
  frontend/      Vite + React + TypeScript SPA (Apparatus look, light and dark)
  deploy/        install.sh (idempotent), publish.sh, kmeval-api.service, kmeval-runner.service, env.example
  tests/         unit tests, fake-endpoint end to end
  packs/local-only/   not in this repository: all corpus text lives here
```

## The dev gate

```bash
KMEVAL_GATE_VENV=/path/to/.venv bash modeleval/gate.sh
```

Runs ruff check, ruff format --check, pyright, pytest (inside `modeleval/`, `PYTHONPATH=modeleval:src`) and, when
`frontend/node_modules` exists, vitest. It must print `GATE rc=0`. It never touches AgentKM's own tests or databases
and unsets `KM_DATABASE_URL` / `KM_DISPATCH_URL`. kmeval adds no burden to the AgentKM gate (it lies outside `src/km`).

## Where packs live

Packs and the source bundle contain corpus text, so they are never in git. On the dev box they are under
`modeleval/packs/local-only/` (gitignored); the frozen source bundle is `source-bundle-<sha8>/` there. On the evaluation
container packs are under `/srv/kmeval/packs/<pack-id>/`. Only counts, shas and manifest metadata may be committed or quoted in
reports; reports are counts and ids only. Build outputs that carry text go to an absolute path in the MAIN checkout's
`modeleval/packs/local-only/<lane>/`, never inside a worktree.

## Design limits

- An evaluation of one endpoint is planned at no more than about 250,000 output tokens.
- The judge uses the gateway route `km-verify`, which is an external model (Claude Opus 5.6). Pack text is sent to it.
- Building packs uses an embedding model and a reranker; running an evaluation does not depend on AgentKM's own
  services.
- Some Chinese adjudication pairs carry model-made labels rather than human ones. The trust level is shown per
  language.

Independence rule: packs are rebuilt only from the frozen bundle. A reset or re-ingest of AgentKM
cannot break kmeval.
