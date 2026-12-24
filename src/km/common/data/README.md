# `src/km/common/data/` — embed-sentinel reference pins (untracked by design)

This directory holds **`embed_sentinel_<alias>.json`** — one pinned reference vector per embedding
alias — and the ARCHIVES of replaced pins, **`embed_sentinel_<alias>.<YYYYmmddTHHMMSSZ>.json`**.
All of them are **gitignored and must never be committed** (`.gitignore`:
`src/km/common/data/embed_sentinel_*.json`, which covers the archive names too). This README is
the only tracked file here, and exists so a fresh checkout finds an explanation instead of an
empty directory.

## What a pin is

A pin is the embedding of the fixed synthetic canary string `EMBED_SENTINEL`
(`src/km/common/llm.py`) as returned by one alias at one moment in time, plus the SERVE IDENTITY
of the engine that produced it (OI-519, session 112):

```json
{"model": "km-embed-visual-retrieval", "dim": 1024, "captured_at": "…Z",
 "vector": [ … 1024 floats … ],
 "serve_identity": {"schema": "serve-identity-v1", "served_id": "…", "root": "…",
                    "max_model_len": 16384, "vllm_version": "…", "cache_dtype": "fp8",
                    "block_size": "16", "enable_prefix_caching": "True",
                    "serve_extra": {…}, "unread_fields": [], "unreadable_residual": […], …},
 "served_model_fingerprint": "…", "served_model_fingerprint_note": "LEGACY: …",
 "repin": {"at": "…", "reason": "…", "identity_equal": false, "mode": "repin", …},
 "note": "OI-116 sentinel reference; min cross-check cos 1.000000"}
```

It is **not** corpus content — the canary is a synthetic bilingual string, no document text is
involved.

* **`serve_identity`** is the owner's STATEMENT of the serve (R-147-264;
  `km.common.llm.stated_serve_identity`, from the endpoint -> model record), not an engine read.
  It keeps the shape of `km.common.serving.engine_serve_identity`'s record. The COMPARED fields
  are `served_id, root, max_model_len, vllm_version, cache_dtype, block_size,
  enable_prefix_caching`; the last four cannot be stated, so they are unread (never evidence of a
  change) and `serve_extra` is empty. A pin captured earlier may still hold engine-read values.
* The record NAMES what no read here can see (`unreadable_residual`: weights dtype, quantization,
  attention backend, batch-invariance flag, GPU model, tensor-parallel size). **The identity is
  not complete, and nothing may claim it is**: two serves equal on every compared field have been
  measured 0.001 apart (session-112 probe p04).
* **`served_model_fingerprint` is LEGACY.** It is the LiteLLM gateway's `/v1/models` stub
  (`created 1677610602`, `owned_by openai`) and identifies nothing (probe p02). Old pins carry
  only this key — they are **legacy pins**.

## What it is for (OI-116, check C2b)

The pin is read by requests that carry the sentinel at head and tail — two copies per request. **Since
R-122-38 (owner, session 122) those are the standing canary (`km embed-probe`) and the re-pin only.**
Production multi-item TEXT requests carry NO sentinels by default (`[embeddings].integrity_sentinels =
false` in km.toml; 8 real texts per request); they still run C1 unit norm, C3 duplicates and the
vector count per request (`[embeddings].integrity_check`). Setting `integrity_sentinels = true`
(km.toml-only, a strict bool; an ABSENT key also means true) re-enables the old OI-116 head/tail wrap on
production text requests (6 real + 2 sentinels at `embed_batch` 8). Visual requests carry no sentinels.
(Corrected 2026-10-15, session 131 lane A8 — this paragraph used to say `embed_texts` wraps EVERY
multi-item batch, which stopped being true at R-122-38; probe
`eval/reports/session-131/a8/probes/p2_embed_sentinels.out`.) On a sentinel-carrying request the
integrity checks (`km.common.llm._check_embed_response`, a pure function) add:

* **C2a** — the two sentinel copies must agree with each other. Reference-free; runs on every
  sentinel-carrying request.
* **C2b** — the head sentinel must match the **pinned reference** for that alias
  (`[embeddings].integrity_sentinel_cos_min`, 0.999).

⚠ **C2b is a SLOT-CORRUPTION instrument, not a serving-parity one.** Its 0.999 bar is loose
enough that two different serves can both clear it (p04: 0.999011 between the ingestion- and
retrieval-phase visual serves). A green canary after a re-pin says the endpoint is not corrupting
slots relative to the pin; it says NOTHING about parity between two serves.

`/ask`'s one-item query embeds are never sentinel-wrapped (the wrap needs `len(batch) > 1`), so a
red C2b is a canary alarm, not a lost retrieval arm.

## When C2b fails — what the canary row says (OI-519)

`km embed-probe` (the `km-embed-probe.timer` canary) classifies a C2b miss against the serve
identity, reading the live identity through a per-process TTL cache (at most one read per 60 s per
alias, 2 s per hop). The row stays a **failure** in every branch — the bar is never lowered:

| canary row `detail` | `km status` / `km health` text | meaning |
|---|---|---|
| `serve_changed: {field: [pinned, live]}` | "serve config changed since pin (<fields>) — REPIN-DUE: run `scripts/s142/embed_pin_decide.py` (it prints the audited `--repin --min-cos-vs-old <floor>` act or the owner line)" (post-ING-1 (D)) | a READ field moved |
| `serve_identity_check.verdict = no_readable_change` | "no READABLE identity field moved — unreadable serving config may still have" | never "unchanged serve" |
| `…verdict = legacy_pin` | "identity unknown (legacy pin)" | the pin has no `serve_identity` |
| `…verdict = live_unread` | "live serve identity UNREAD" | the engine could not be read |

On a **passing** probe whose pin identity no longer matches a read field, the row carries
`serve_identity_stale: {field: [pinned, live]}` and the `km status` pin line names
`--stamp-identity`.

## The procedure

Every pin act needs `--reason` and writes ONE `km.audit_log` row (the pin file is written inside
that row's transaction; a failure restores the old pin). Aliases are phase-resolved; add
`--endpoint visual|text` to act on one family.

```bash
source .venv/bin/activate
set -a; . /etc/km/env; set +a

# 1. A serving-config change (e.g. a vLLM upgrade) turned C2b red, and the canary row says
#    "serve config changed since pin (…)". Run the D-IMPL-266 invariance sweep FIRST and quote
#    its BATCH-INVARIANT line:
scripts/embed-invariance-sweep.py --model km-embed-visual-retrieval --dims 1024 --out <run-root>/sweep.json
# 2. Re-pin (the command runs the sweep again itself and refuses unless batch_invariant is true):
km embed-probe --endpoint visual --repin --min-cos-vs-old <floor from scripts/s142/embed_pin_decide.py> --reason "<why>"
# (post-ING-1 (D): a re-pin over an existing pin needs the floor or --owner-ruling <id>; a dimension move refuses
#  unless --allow-dimension-change --owner-ruling <id>)
# 3. Restart the embedding processes — the pin cache is per process — and watch the NEXT
#    persisted canary row pass.

# A pin that PASSES but carries no (or a stale) serve_identity: stamp it, keeping the vector.
km embed-probe --endpoint text --stamp-identity --reason "<why>"

# First pin on a fresh host (refuses an existing pin; `--write-reference --force` IS --repin):
km embed-probe --endpoint visual --write-reference --reason "<why>"
```

The re-pin gate, per arm:

* **visual** — `scripts/embed-invariance-sweep.py` must read `batch_invariant: true` (every
  comparison cos 1.0; D-IMPL-266). A non-invariant serve REFUSES — fix the serve, never lower a bar.
* **text** — the sweep runs REPORT-ONLY (recorded in the audit row); the gate is one
  sentinel-wrapped batch whose C2a pair clears the base bar (0.9999), without C2b (the pin being
  replaced never gates its own replacement).
* **both** — six solo embeds of the sentinel must agree at cos ≥ 0.9999 (the unstable-window
  refusal), and the live identity must be readable.

An identity-**EQUAL** re-pin is allowed (never refused silently — that pushed operators to an
un-audited path): the audit row and the pin carry `identity_equal: true`, and the `km status` pin
line shows it. The old pin is archived as `embed_sentinel_<alias>.<YYYYmmddTHHMMSSZ>.json`; the
loader reads only the exact `embed_sentinel_<alias>.json` name, so an archive is never loaded.
`--sweep-trials N` shortens the sweep (recorded in the audit row; the cos-1.0 criterion is
unchanged). `--reference-dir <dir>` points every pin read and write at another directory — the
rehearsal seam.

## Absence is silent — and that is why `km status` reports it

`LLMClient._load_sentinel_reference` returns `None` when the pin file is missing, and
`_check_embed_response` then **skips C2b entirely**. No error, no warning at the call site — the
canary keeps reporting green while the strongest check is not running. That is the OI-29
silent-degradation class, so `km status` carries an **`embed sentinel pins`** line that WARNs when
the current phase's embed aliases have no pin on disk, and (OI-519) when a present pin is a
legacy pin or its identity is stale.

**All four aliases can carry pins** — `km-embed-{text,visual}-{ingestion,retrieval}`; each phase
reads its own two. Which pins exist on this host is live state: read it from `km status`, never
from this file.

## Why untracked, not committed

Two independent reasons, either sufficient:

1. **A pin is host- and serving-window-specific.** Re-serving the model, a quantization or
   KV-cache change, or a different GPU can move the vector. A committed pin therefore goes stale on
   any re-serve and then does one of two harmful things on someone else's checkout: false-alarms on
   a healthy endpoint, or — if it was captured during a corrupt window — masks the very corruption
   it exists to detect. The pin must be captured *locally, against the endpoint actually in use*.
2. **Invariant 6 (Locality / NFR-1)** reads "no content/embeddings/telemetry off-network", and
   `origin` is `github.com`. The vector is an embedding. Committing it pushes an embedding
   off-network.

Recorded in the addendum (D-IMPL-112) and the OI-116 registry row; the serve identity is OI-519 (session 112, lane EP).
