# AgentKM

AgentKM is a self-hosted, multilingual knowledge-management system for small teams. It reads a mixed collection of
documents, extracts the individual facts in them, links those facts into a knowledge graph and a set of generated
reference pages, and answers questions with citations that lead back to the source text.

> [!WARNING]
> **AgentKM is under active development and is not ready for external use.** This repository is published so that the
> core code can be read. It is a partial copy of a private repository and **cannot be installed or run as it stands**:
> the main configuration file, the database schema and the deployment files are not included. There is no release and
> no stability promise. Several features described below are built but switched off; see
> [Project status](#project-status).

## What it is for

A team's knowledge is usually spread over contracts, standards, papers, manuals, slide decks, spreadsheets and email,
often in more than one language. Keyword search finds documents but does not combine them. A plain
retrieval-augmented chatbot works out its answer from scratch for every question, and does not tell you when two
sources disagree.

AgentKM is designed for a team of about ten people who add documents every week and who:

- need answers they can check against the original wording;
- ask broad questions that span many documents, as well as narrow ones;
- work across languages, for example asking in English about sources in Russian;
- cannot send their documents to an outside service.

## What makes it different

- **It prepares knowledge at ingest, not only at question time.** First, the *recall path* splits a document into
  passages for search. Then the *synthesis path* extracts claims (single facts: entity, attribute, value and context),
  resolves the entities they mention, records relations, and generates entity and topic pages. Source code and
  spreadsheets are searchable only; no claims are extracted from them.
- **Provenance is checked by code, not by a model.** Each stored claim carries a quotation that is an exact slice of
  the document's canonical text, at a recorded position. A claim whose quotation cannot be located is not stored. For
  scanned pages, the canonical text is the OCR output.
- **Pages are projections.** Generated pages are built from the claim store and never edited by hand. A rebuild that
  fails its checks waits for review, so a page can lag behind the claims for a while.
- **Contradictions are data.** The design records a conflict between sources as a lasting *tension* that shows both
  values and their sources, instead of silently picking one. The tension engine is built but currently switched off.
- **It is designed to keep two entries apart rather than merge them wrongly.** Merging entities needs positive
  evidence that they are the same thing. Merges are audited and can be undone.
- **Trust is explicit.** The system records how far each language is trusted, and marks facts in mixed, unidentified
  or unsupported languages as *advisory*, meaning unconfirmed.

## Main capabilities

**Reading documents**

- PDF, Word, Excel, PowerPoint, OpenDocument, RTF, Apple iWork, HTML, email with attachments, plain text, Markdown,
  images and common source-code files.
- OCR through vision models for scanned pages and unreadable text layers, and transcription of figures.
- Quarantine, with a reason code, for documents that fail a quality check.

**Answering questions**

- Hybrid search: dense text vectors, visual page vectors and language-aware full-text search, fused and then reranked.
- A bounded map-reduce pass that reads further when the relevant documents do not all fit in the first selection.
- A structural citation check. Every citation must point to a passage or page the model was given, and sentences the
  checker recognizes as factual must carry a citation. If a second attempt still fails, the offending sentences are
  removed and the reader is told. This check does **not** prove that the cited passage supports the sentence.
- Multi-turn conversations, saved answers, and an inspector that shows how an answer's sources were selected.

**Languages**

- English, Russian, Chinese and Farsi are the *first-class* languages: they get the fullest treatment, for both
  questions and documents.
- Other languages can be ingested with a lower level of support, which depends mainly on their script.
- The interface supports right-to-left content. Its own text is in English only.

**Control and oversight**

- Review screens for newly found entities, entity merges, proposed attributes, claims replaced by newer ones, page
  changes and tensions.
- Private per-user document stores, held in a separate database with row-level security.
- Document removal that also takes the document's derived facts out of the store.
- Health checks that detect and report problems but never try to fix them.

## Project status

The ingest pipeline, search, cited answers, page generation, review screens and administration tools all exist and are
used on a development corpus. The current configuration, which is not part of this repository, describes a development
system. These points matter most:

| Area | State in the development configuration |
|---|---|
| Contradiction detection, and showing tensions to users | Built, switched off |
| Search through the knowledge graph | Built, switched off |
| Automatic entity merging | Enabled for the first-class languages and some others, under a development-only test switch |
| Machine handling of conflicts | Built, switched off |
| Operating phase | `ingestion`; question answering is meant to run in the `retrieval` phase |

The first-class languages are currently trusted by the project owner's decision, not because they passed a quality
gate. "First-class" describes how a language is treated; it is not a measured quality result.

## Architecture

```mermaid
flowchart TB
    U[Browser] --> API[km-api<br/>FastAPI + built React app]
    API --> DB[(PostgreSQL 17<br/>pgvector, pg_trgm)]
    F[Uploads, km ingest] --> DB
    W[km-workers<br/>one pool per stage] <--> DB
    API --> D[km-dispatch<br/>model request proxy]
    W --> D
    D --> G[LiteLLM gateway]
    G --> M[Models<br/>extract, generate, embed, rerank, OCR]
```

**PostgreSQL holds the structured state**: documents, passages, vectors, claims, the entity graph, pages, traces, the
audit log and the job queue. Raw files, canonical text, span maps (which tie the canonical text back to pages) and
derived images are kept on disk. There is no separate message broker or vector database.

**Workers** are systemd services, one pool per pipeline stage. Each stage does its slow work first, then commits its
result and queues the next stage in a single transaction. The main path is:

```text
identify → parse → (ocr) → figure → normalize → langdetect → chunk → embed      recall path
        → extract → resolve → relate → admit → link → (contradict)              synthesis path
                                                      → regen_pages             entity and topic pages
```

| Stage | What it does |
|---|---|
| `identify`, `parse`, `ocr`, `figure` | Detect the format, convert it, and get text from pages and figures |
| `normalize`, `langdetect`, `chunk`, `embed` | Build the canonical text and its span map, then searchable passages |
| `extract` | Extract claims and relations with a language model and pin each claim to its exact quotation |
| `resolve`, `relate`, `admit`, `link` | Match mentions to entities, store relations, decide which things belong in the graph, and join duplicates |
| `contradict` | Compare claims and record tensions (switched off at present) |
| `regen_pages` | Rebuild the pages affected by changed claims. While `contradict` is off, `link` queues this directly |

Not every entity gets a page. A page needs several facts drawn from more than one passage.

**A question** goes through language detection, keyword drafting and translation, hybrid search, fusion and reranking.
A router then decides whether generated pages should join the source passages. A local model writes the answer, the
citation check runs, and the retrieval trace is kept for inspection.

**Models are reached only by stable gateway names** such as `km-extract-1`, `km-generate` and `km-rerank`. Replacing a
model therefore needs configuration and re-evaluation, but not a new pipeline.

**The system runs in one of two phases**, `ingestion` or `retrieval`, because the models are not all served at once. The
phase selects the generation and embedding endpoints. It also sets how `km-dispatch` behaves: it enforces a limit per
model engine during ingestion, and mostly only observes during retrieval.

### Privacy

AgentKM is designed to run with all storage, search and model inference on the local network. This depends on the
LiteLLM gateway routing to local models; the application does not enforce it.

- **One optional feature may use an external provider.** An administrator can ask for a second opinion on an answer
  through the `km-verify` endpoint. It is disabled unless a local configuration file enables it, and each call is
  audited.
- **The evaluation tool in `modeleval/`** uses the same endpoint as its judge, so its evaluation text can be sent to an
  external provider.
- **Development has not been fully local.** External models have been used for evaluation.

## Repository layout

```text
├── src/km/          Python application (package "km")
├── frontend/        Web interface
├── prompts/         Versioned model prompts
├── schemas/         JSON schema for extractor output
├── modeleval/       "kmeval", a tool for comparing candidate models
├── eval/            Evaluation data and tools
├── pyproject.toml   Python package definition and dependencies
└── uv.lock          Locked dependency versions
```

### `src/km/`: the application

| Package | What lives there |
|---|---|
| `ingest/` | File intake, parsing, OCR, figures, normalization, language detection, chunking, embedding, quarantine |
| `claims/` | Claim extraction and grounding, entity resolution, relations, contradiction detection, merging, trust gates |
| `graph/` | Which things enter the knowledge graph, how they are linked, property categories, conflict handling |
| `synth/` | Building entity and topic pages from claims, and checking their citations |
| `retrieval/` | The question path: search, fusion, reranking, routing, answer writing, citation checks, traces |
| `conversation/` | Multi-turn questions, consolidation and export |
| `removal/` | Removing documents and everything derived from them; document versions |
| `titles/` | Choosing display titles for documents |
| `pus/` | Personal user stores: private per-user document collections |
| `orchestrator/` | The PostgreSQL job queue, worker loop and stage registry |
| `dispatch/` | `km-dispatch`, the proxy in front of the model gateway, with per-engine request limits |
| `api/` | The FastAPI backend, which also serves the built frontend |
| `cli/` | The `km` command for operation and administration |
| `review/`, `reports/` | Quality sampling for human review; weekly and precision reports |
| `health/` | Health checks that report but do not repair |
| `decide/` | Record-only trials of a decision model; they do not affect results |
| `evalx/` | `km-eval`, which tests this system's own stages (not to be confused with `kmeval` below) |
| `common/` | Shared code: configuration, database, model client, language registry, span maps |

### Other directories

- **`frontend/`**: a React 18, TypeScript and Vite application. `src/views/` holds the screens (Ask, Inspector, Browse,
  Review, Tensions, My Documents, Admin and others), `src/components/` the shared parts, `src/api/` all network access,
  and `e2e/` the Playwright tests. See [`frontend/README.md`](frontend/README.md).
- **`modeleval/`**: `kmeval`, a web tool and runner that measure how well a candidate language model would do AgentKM's
  extraction, generation and adjudication work. It runs on a separate machine. See
  [`modeleval/README.md`](modeleval/README.md).
- **`prompts/`**: one folder per kind of model call, such as `extractor/`, `composer/`, `router/` and `synth/`. A
  prompt is never edited in place; a change gets a new version. See [`prompts/README.md`](prompts/README.md).
- **`eval/`**: the data and tools behind `km-eval` and other evaluations.
  - `corpus/` and `gold/` hold a synthetic document collection about a fictional industrial domain, and its expected
    answers. See [`eval/gold/README.md`](eval/gold/README.md). The exception is `gold/resolution/adjudication/`:
    human-judged pairs of entities from the development collection, with short quotations as evidence.
  - `synthetic-run/`, `synthetic-dots/` and `synthetic-t4/` hold further generated collections, and `lang-fixtures/`
    short synthetic texts in Chinese, Japanese and Korean.
  - `packs/` holds frozen test packs and the written plans for the tests that use them. Some relate to the real
    development collection.
  - `tools/` holds the evaluation tooling. Many of these scripts were written for one experiment.
  - The real documents, past results and most model-labelled sets are not included.

## Reading the code

Good places to start:

| To see | Start with |
|---|---|
| The pipeline stages and how jobs run | `src/km/orchestrator/stages.py`, `src/km/orchestrator/core.py` |
| How documents are read and split | `src/km/ingest/parse.py`, `src/km/ingest/ocr.py`, `src/km/ingest/chunk.py` |
| How claims are extracted and pinned to their source | `src/km/claims/extract.py`, `src/km/claims/grounding.py`, `src/km/common/spanmap.py` |
| How entities are matched and linked | `src/km/claims/resolve.py`, `src/km/graph/link/stage.py` |
| How pages are built | `src/km/synth/regen_pages.py`, `src/km/synth/entity_page.py` |
| How a question is answered | `src/km/retrieval/ask.py`, `src/km/retrieval/hybrid.py`, `src/km/retrieval/composer.py` |
| How citations are checked | `src/km/retrieval/post_checks.py` |
| The web interface | `src/km/api/app.py`, `frontend/src/App.tsx`, `frontend/src/views/Ask.tsx` |
| The evaluation harness | `src/km/evalx/cli.py`, `src/km/evalx/goldset.py` |

A complete working system also needs Linux, Python 3.12 or later, PostgreSQL 17 with pgvector, LibreOffice, Node.js, a
LiteLLM gateway, and several GPU-served models behind the endpoint names the configuration expects. In the private
repository the Python code is checked with pytest, ruff and pyright, and the frontend with Vitest, ESLint and
Playwright. The frontend and `modeleval/` tests are included here; the main Python test suite is not.

### What the comments refer to

AgentKM is developed with AI coding agents working under written rules. Comments and some of the documents here were
written for that process, so they often mention files that are not in this repository, such as `km.toml`, `CLAUDE.md`
or anything under `docs/`, `scripts/`, `deploy/`, `migrations/`, `tests/` or `eval/reports/`. Machine names and local
paths have been replaced with neutral ones. You will also see reference codes, whose records are private:

| Code | Refers to |
|---|---|
| `OI-…` | An open item in the project's issue list |
| `D-IMPL-…` | An implementation decision |
| `D-…` | A decision made in one development session |
| `R-…` | A ruling by the project owner |

## License

No license has been chosen yet. Until one is added, no permission is given to use, copy or redistribute this code.
