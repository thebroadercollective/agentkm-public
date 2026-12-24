# T1 OCR calibration registry (D5 synthetic scans)

**Status: BUILT — 30 items, 90 scorable pages, 0 hand transcriptions, 0 exclusions.**
Scored by `eval/tools/score_ocr_differential.py --t1`.

Plan: `docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md` §2.1 (row **D5**:
"Highest-trust OCR gold that exists: the transcript is *exactly* the text the renderer
drew") and §2.2 ("plus the 30 T1 synthetic scans as the calibration control"), task
**T-G2**, gap **G-f**.

---

## 1. What this is, and what it is NOT

| | |
|---|---|
| **Is** | the **ceiling**. What the OCR path does when the ground truth is exact and the document was drawn by a program that recorded every character it drew. |
| **Is not** | evidence about real documents. That is the T2 differential suite (`eval/real/gold/ocr-differential/`, 69 pairs / 910 pages). |

> **Trust level T1 / CONSTRUCTED.** The only way this gold can be wrong is a renderer bug.
>
> **D-12: the T1 and T2 arms are NEVER pooled.** They are emitted as two separately-stamped
> reports (`tg2-t1-report.*` and `tg2-report.*`) and `pool_guard` refuses any combined key.
> A pooled OCR number would transfer this ceiling onto real documents, which is the exact
> inference D-12 exists to keep visible.

## 2. Files

| file | role |
|---|---|
| `pairs.json` | the registry — 30 items, join keys, per-item channel availability, counts |
| `dispositions.json` | everything deliberately out of a denominator (currently **empty** — see §5) |
| `manifest.json` | `SuiteManifest`-shaped metadata + `content_hash` over the two data files |
| `build_registry.py` | deterministic, idempotent regenerator (`--check` exits 1 on drift) |

```bash
python eval/synthetic-run/gold/ocr-t1/build_registry.py           # rewrite
python eval/synthetic-run/gold/ocr-t1/build_registry.py --check   # exit 1 on drift
```

## 3. Why this is a registry and not a `km-eval` suite

The same verified reason `score_ocr_differential.py` is standalone:

* `goldset.SuiteManifest.suite` and `goldset.OCRPage.stratum` are closed `Literal`s, and
  `goldset.load_suite` reads `*.jsonl`;
* `runner._OCR_STRATA` + `runner.volume_floor_violations` (`runner.py:779-783`) enforce
  **≥10 items per stratum and ≥60 total**. Adding a seventh stratum raises the implied
  total floor 60 → 70 while the six existing strata live in a **different gold root**
  (`eval/gold/ocr/`, 67 synthetic items) — a naive `for stratum in _OCR_STRATA` loop makes
  **both** suites unsatisfiable.

So this suite reuses T-G2's channel-(i) machinery instead, and needs **zero**
`src/km/evalx` edits. The trust stamp travels with the registry (`pairs.json.trust_level`),
not with the tool, so a T1 number can never be printed under a T2 banner.

## 4. Join keys

`pair_id` is the primary key, a content hash in **this suite's own namespace** so it can
never collide with a T-S4 differential pair id (asserted by a unit test):

```
pair_id = sha256("ocr-t1-calibration" \x1f <digital sha256> \x1f <scan sha256>)
```

| edge | key |
|---|---|
| item → `render/scan-manifest.json` | `digital.sha256 == scan_of_sha256`, `scan.sha256 == output_sha256` |
| item → render input on disk | sha256 (the basename is used only to shortlist candidates) |
| item → `source_type` / `language` | `worldspec-w2.json` `documents[].path == "docs/" + <render-relative scan path>` — **never the filename** (OI-43) |
| item → T-M1 staging manifest | `sha256` (the D5 fragment supplies the ingest path) |
| item → run DB | `documents.sha256` |
| item → reference text | `scan.transcript_dir` = `render/scan-transcripts/<slug>/<page>.txt` |

## 5. Denominators

| | |
|---|---|
| items | **30** (0 excluded) |
| pages | **90** scorable, 0 excluded, 0 beyond-cap (nothing hit the 20-page cap) |
| by tier | light 7 / medium 5 / heavy 11 / severe 7 |
| by language | **en 15 / ru 15** |
| by source_type | standard 8 / techdoc 8 / paper 6 / contract 4 / textbook 4 |
| channels | (i) CER **30** · (ii) span-locatability **30** · (iii) claim differential **0** |

`dispositions.json` is empty **because there is nothing to dispose**: all 90 transcript
pages exist and none is blank. That is itself a fact worth stating — on a *synthetic*
render a blank transcript page would be a **renderer defect**, not a source property, and
`build_registry.py` files it as one if it ever appears (`blank-transcript-page`, with that
rationale). An empty dispositions file here is a clean bill of health, not an unwritten one.

## 6. Why channel (iii) is `false` on every item

The `digital` half of a T1 item is the scan's **render input** — a plain-text file under
`render/scan-sources/` — and it is **not a corpus document**: it has no manifest row, is
never submitted, and will never be in `km.documents`. There is therefore no digital claim
set to difference the scan's claims against.

Declaring the channel `false` is deliberate: it is the difference between *"structurally
unavailable"* and *"the run lost it"*. A registry that left the flag `true` would report 30
pairs of `not_in_db` forever and invite someone to read the ceiling suite as broken.

Channel (ii) **is** available — the render input is a `.txt` file, so it is its own
engine-independent reference (`verbatim-txt`, the same branch `build_reference_text.py`
uses), and the scan half's reference comes from its per-page transcripts.

## 7. Known limits, recorded rather than papered over

| limit | consequence |
|---|---|
| **OI-164** — all 30 scan PDFs are **byte-unreproducible** (container bytes differ on every re-render; the severe tier diverges at pixel level) and live only on this LXC's disk, in no backup scope. | The registry pins them by sha256, so drift is *detectable*; it cannot make them *recoverable*. The archive decision is the owner's and is due before the run. |
| `degradation_tier` is the **requested** tier, not a certified applied one (`degrade_page` retries and the severe-tier fallback leave no record). | Tier-stratified T1 numbers are indicative. Do not gate on a single tier. |
| The tier split is uneven (heavy 11 vs medium 5) because it is a seeded cycle over 30 basenames, not a balanced design. | Compare tiers to each other with that in mind; the T2 suite's split (18/17/17/17) is the balanced one. |
| These are **rendered plain text**, not photographs of real paper. | The ceiling is a ceiling *for this renderer's degradation model*, not for scanning in general. |

## 2026-09-23 — OI-288 option B re-key, IN PLACE (W8-5 lane G; `eval/tools/oi288_rekey.py`)

The 4 `sp-s*` synthetic scans were REGENERATED with the fixed renderer, so their sha256 moved
(`eval/packs/oi288/resha-map.json`). 4 pairs had their scan sha replaced old->new and their
`pair_id` recomputed with this directory's own `pair_id`; the version gained `+oi288`; `content_hash`
4cee658d6e73… -> 33ce63fafa46… by this directory's own rule; an inverse remap reproduces the previous bytes.
In place (not a sibling, unlike `eval/real/gold/ocr-differential-oi288/`): no pin or closed
instrument reads this registry by sha (no red in the lane-G full gate is attributable to it). The transcripts are
byte-identical to the pre-regeneration ones.
