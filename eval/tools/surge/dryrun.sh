#!/usr/bin/env bash
# The E1 dry-run: the whole surge instrument end-to-end over the FIXTURE pack, with NO database
# and NO model plane.
#
#   fixture pack -> driver --replay -> citecheck -> reanchor -> grade_prep -> grade_fold
#                -> the offline concurrency leg -> the paired scorer (run 1 vs run 2)
#
# Run 1 replays `raw.jsonl`; run 2 replays `raw-worse.jsonl`, which answers FOUR items
# differently (E10 finding 9), so the paired difference the scorer renders moves the
# DETERMINISTIC classes as well as the grader-driven ones:
#
#   surge-0004  a `retrieval_miss` that DISAPPEARS (the answer now cites its own evidence span)
#   surge-0001  a `citation_strip` that APPEARS (an uncited sentence was stripped)
#   surge-0002  a `wrong_evidence` that APPEARS (right document, off the authored span)
#   surge-0006  a `false_abstention` (the EMPTY_SELECTION template on an ANSWERABLE item)
#   surge-0007  a TWIN-credited hit (the same paragraph quoted from the byte-identical sibling
#               document b5ff…, credited as `evidence_hit_alternate` instead of read as a miss)
#
# The hand-written grader output differs too, so grading-driven classes flip beside them. The
# mint nonce is PINNED (--nonce) because the fixture grader output is hand-written and has to
# carry stable grading ids; a real run always draws a fresh one.
#
# The canary's frozen answer in this fixture is byte-identical to the run's own surge-0001
# answer, so the run's OWN raw.jsonl + citecheck.jsonl are a legitimate stand-in for "the run the
# canary was frozen from". At W8-2 step 2 those two flags name the actual source run.
#
# Usage:  bash eval/tools/surge/dryrun.sh <out-dir>
#
# Reproducible from the repo alone, with one setup artifact: models/lid.176.bin (gitignored,
# fetched by deploy/fetch-models.sh) — one fixture item's answer language is read by lid.176.
set -euo pipefail

OUT="${1:-eval/reports/session-83/surge-dryrun}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$REPO"
export PYTHONPATH="$REPO/src:$REPO/eval/tools:${PYTHONPATH:-}"

FIX="tests/fixtures/surge"
DERIVED="$FIX/derived"
NONCE="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

rm -rf "$OUT"
mkdir -p "$OUT"

for RUN in run1 run2; do
  if [ "$RUN" = run1 ]; then RAW="$FIX/raw.jsonl"; else RAW="$FIX/raw-worse.jsonl"; fi
  echo "== $RUN: driver --replay (no DB, no plane) over $RAW"
  python -m surge.driver replay \
    --pack "$FIX/items.jsonl" --raw "$RAW" \
    --run-root "$OUT/$RUN" --derived-root "$DERIVED" > "$OUT/$RUN-driver.log" 2>&1 \
    || { cat "$OUT/$RUN-driver.log"; exit 1; }

  echo "== $RUN: citecheck"
  python -m surge.citecheck \
    --raw "$OUT/$RUN/raw.jsonl" --pack "$FIX/items.jsonl" \
    --derived-root "$DERIVED" --out "$OUT/$RUN/citecheck.jsonl" > "$OUT/$RUN-citecheck.log"

  echo "== $RUN: grade_prep (pinned nonce, one canary triple planted)"
  python -m surge.grade_prep \
    --pack "$FIX/items.jsonl" --raw "$OUT/$RUN/raw.jsonl" \
    --citecheck "$OUT/$RUN/citecheck.jsonl" --lanes 2 --seed 83 --nonce "$NONCE" \
    --canaries "$FIX/canaries.jsonl" \
    --canary-raw "$OUT/$RUN/raw.jsonl" --canary-citecheck "$OUT/$RUN/citecheck.jsonl" \
    --out-dir "$OUT/$RUN/shards" --registry "$OUT/$RUN/registry.json" \
    > "$OUT/$RUN-grade-prep.log"

  echo "== $RUN: grade_fold"
  python -m surge.grade_fold \
    --grades "$FIX/grades-$RUN.jsonl" --registry "$OUT/$RUN/registry.json" \
    --out "$OUT/$RUN/grades.jsonl" --report "$OUT/$RUN/fold-report.json" \
    > "$OUT/$RUN-grade-fold.log"

  echo "== $RUN: concurrency leg (offline deterministic SSE stand-in)"
  python -m surge.driver concurrency \
    --pack "$FIX/items.jsonl" --api-base http://127.0.0.1:0 --levels 1,2,4,8 \
    --sample-seed 83 --sample-n 14 --run-root "$OUT/$RUN" --fake-client \
    > "$OUT/$RUN-concurrency.log"
done

echo "== grade_fold REFUSALS (both of them: the fold stops at the FIRST bad row, so the"
echo "   nonce refusal needs its own file — E10 minor 17)"
: > "$OUT/grade-fold-refusal.log"
for BAD in grades-bad.jsonl grades-bad-nonce.jsonl; do
  {
    echo "-- $BAD"
    python -m surge.grade_fold --grades "$FIX/$BAD" \
      --registry "$OUT/run1/registry.json" --out /dev/null --report /dev/null \
      && echo "UNEXPECTED: the fold accepted $BAD" && exit 1
  } 2>&1 | tee -a "$OUT/grade-fold-refusal.log" || true
done

echo "== reanchor (fixture derived root)"
python -m surge.reanchor --pack "$FIX/items.jsonl" --derived-root "$DERIVED" \
  --out "$OUT/reanchor-report.json" > "$OUT/reanchor.log"

echo "== paired scorer (run1 vs run2, restricted by the reanchor report)"
python -m surge.score --pack "$FIX/items.jsonl" \
  --run-a "$OUT/run1" --run-b "$OUT/run2" --reanchor "$OUT/reanchor-report.json" \
  --out-dir "$OUT" > "$OUT/score.log"

python - "$OUT" "$FIX" <<'PY'
import hashlib, json, sys
from pathlib import Path
out, fix = Path(sys.argv[1]), Path(sys.argv[2])
content_hash = hashlib.sha256((fix / "items.jsonl").read_bytes()).hexdigest()
manifest = json.loads((fix / "manifest.json").read_text())
rubric = Path("eval/packs/surge/rubric-grader.md")
report = json.loads((out / "report.json").read_text())
flips = report["paired"]["class_flips"]
moved = "\n".join(
    f"| `{cls}` | {row['a_only']} | {row['b_only']} | {row['both']} | {row['neither']} |"
    for cls, row in flips.items()
    if row["a_only"] or row["b_only"]
)
alt_b = report["run_b"]["run_level"]
(out / "README.md").write_text(f"""# W8-1 E1 dry-run — the surge instrument end to end

Produced by `bash eval/tools/surge/dryrun.sh {out}`. **No database and no model plane were
touched**: both runs are `driver --replay` over hand-built fixture logs.

- fixture pack `content_hash`: `{content_hash}`
  (manifest records `{manifest["content_hash"]}` — they must agree)
- fixture items: {manifest["item_count"]}
- grader rubric sha256: `{hashlib.sha256(rubric.read_bytes()).hexdigest()}`
- mint nonce: PINNED to `bbbb…` so the hand-written fixture grades carry stable grading ids
- run A replays `raw.jsonl`; run B replays `raw-worse.jsonl` — FOUR items answered differently
  (E10 finding 9), so the paired table moves the DETERMINISTIC classes, not only the graded ones

## Classes that actually flipped between A and B

| class | A only | B only | both | neither |
|---|---|---|---|---|
{moved}

`false_abstention` is surge-0006 shipping the `EMPTY_SELECTION_ANSWER` template on an ANSWERABLE
item; `retrieval_miss` falls because surge-0004 now cites its own evidence span; `wrong_evidence`
appears on surge-0002 (right document, off the authored span); `citation_strip` appears on
surge-0001. Run B also carries {alt_b["citations_alternate_doc_total"]} citation(s) on a
byte-identical TWIN document, {alt_b["evidence_hit_alternate_total"]} of them CREDITED
(`evidence_hit_alternate`, items {", ".join(alt_b["items_alternate_credited"]) or "none"}) — the
E10 finding-3 path: without it that answer would have read as a retrieval miss.

The scorer's `report.md` / `report.json` are report-only: counts, means and paired differences,
with no bar and no outcome anywhere. `grade-fold-refusal.log` records the fold REFUSING BOTH bad
files: `grades-bad.jsonl` (a schema-invalid row) and `grades-bad-nonce.jsonl` (a nonce mismatch,
which needs its own file because the fold stops at the first bad row).

`reanchor` is run without `--chunk-text-map`, so the visual item is reported `unanchored` and
excluded from the pairing — W8-6 must pass that map (E10 minor 16).

One setup artifact is needed beyond the repo: `models/lid.176.bin` (gitignored, fetched by
`deploy/fetch-models.sh`) — one fixture item's answer language is read by lid.176, and the
instrument is deliberate about that being a MODEL read.
""", encoding="utf-8")
print("content_hash", content_hash)
PY

echo
echo "== dry-run complete: $OUT"
