#!/usr/bin/env bash
# OI-190 submission driver (plan §3 F6): submit every file in the batch
# directory via `km ingest submit`, one call per file, recording the first and
# last submit timestamps (the wall-clock anchors for the NFR-3 measurement).
#
# NO --source-type is passed: source_type must resolve via the sha256-keyed
# manifest (OI-66 precedence: explicit > manifest > glob). Passing it explicitly
# here would bypass the manifest path this test is partly meant to exercise.
#
# Usage: bash eval/tools/oi190_submit.sh <batch-dir> <log-file>
set -euo pipefail

BATCH_DIR="${1:?batch dir required}"
LOG="${2:?log file required}"

echo "submission_start $(date -u +%Y-%m-%dT%H:%M:%SZ)" | tee -a "$LOG"
n=0
fail=0
# Sorted order: deterministic, and interleaves duplicates (suffix __dup-oi190)
# with new files rather than batching them at the end.
while IFS= read -r f; do
  n=$((n + 1))
  if km ingest submit "$f" >>"$LOG" 2>&1; then
    echo "submitted $n $(basename "$f")" >>"$LOG"
  else
    fail=$((fail + 1))
    echo "SUBMIT-FAIL $n $(basename "$f")" | tee -a "$LOG"
  fi
done < <(find "$BATCH_DIR" -maxdepth 1 -type f ! -name '*_meta.json' | sort)
echo "submission_end $(date -u +%Y-%m-%dT%H:%M:%SZ) total=$n failures=$fail" | tee -a "$LOG"
