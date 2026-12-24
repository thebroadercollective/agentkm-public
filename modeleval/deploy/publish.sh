#!/usr/bin/env bash
# Dev-box publisher: builds a stage dir and ships it to the eval LXC, then runs install.sh there.
#   bash publish.sh <km-sha> [host]
# The stage holds (install.sh documents each): app/kmeval + app/deploy (ALL of the kmeval package), km.tar (the
# pinned km RUNTIME SUBSET from `kmeval.kmpin archive`, ~9 MB, never a full git archive), models/ (gitignored model
# files km reads), ui/ (the built frontend) and, with KMEVAL_PUBLISH_PACKS=<dir>, packs/ (one dir per pack).
# Env: KMEVAL_MODELS_DIR (default <repo>/models), KMEVAL_PUBLISH_PACKS, KMEVAL_SKIP_UI_BUILD=1 (reuse dist/),
#      KMEVAL_STAGE_ONLY=<new dir> (rehearsal: build the stage there and stop; the host is never contacted).
# The app and the UI come from THIS checkout's files, the km tree from <km-sha>: run it from a clean checkout at that sha.
set -euo pipefail
sha="${1:?usage: publish.sh <km-sha> [host]}"
host="${2:-user@kmeval-host}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mev="$(dirname "$here")"
repo="$(git -C "$mev" rev-parse --show-toplevel)"
full="$(git -C "$repo" rev-parse --verify "$sha^{commit}")"
# This kmeval reads three things from the PINNED km tree: the one-place reasoning profile (OI-799), the stated model
# record (R-147-264) and the unit-indexed extraction's prompts. A tree without one of them refuses every run. Refuse
# such a pin here, before anything is staged or shipped.
for need in src/km/common/reasoning.py src/km/common/modelmap.py src/km/claims/unit_extract_xp1.py; do
  git -C "$repo" cat-file -e "$full:$need" 2>/dev/null || {
    echo "FAIL: km sha $full has no $need: this kmeval needs a km tree that carries it;"
    echo "      an older pin refuses every run. Re-pinning is the owner's act (runbook C.1)."
    exit 1
  }
done
# Every shipped pack must be built for this very pin, or kept for it (packbuilder.publish --keep lists the pin in
# also_km_shas); the server refuses to run any other.
if [ -n "${KMEVAL_PUBLISH_PACKS:-}" ]; then
  python3 - "$full" "$KMEVAL_PUBLISH_PACKS" <<'PY' || exit 1
import json, pathlib, sys
full, root = sys.argv[1], pathlib.Path(sys.argv[2])
packs = {}
for p in sorted(root.glob("*/MANIFEST.json")):
    m = json.loads(p.read_text())
    packs[p.parent.name] = [m["km_sha"], *m.get("also_km_shas", [])]
bad = {n: s for n, s in packs.items() if not any(len(x) >= 7 and full.startswith(x) for x in s)}
if bad or not packs:
    sys.exit(f"FAIL: packs under {root} not built for {full}: {bad or 'none found'}")
print("packs: " + ", ".join(n + (" (kept)" if len(s) > 1 else "") for n, s in packs.items()))
PY
fi
models="${KMEVAL_MODELS_DIR:-$repo/models}"
for f in lid.176.bin bge-m3-tokenizer.json qwen3-reranker-tokenizer.json; do
  [ -s "$models/$f" ] || { echo "FAIL: $models/$f missing"; exit 1; }
done
if [ -n "${KMEVAL_STAGE_ONLY:-}" ]; then
  stage="$KMEVAL_STAGE_ONLY"
  mkdir "$stage"  # refuses an existing directory
else
  stage="$(mktemp -d "${TMPDIR:-/tmp}/kmeval-publish.XXXXXX")"
  trap 'rm -rf "$stage"' EXIT
fi
mkdir -p "$stage/app" "$stage/models" "$stage/ui"

# The km runtime subset archive (src, prompts, schemas, km.toml, pyproject.toml, uv.lock) at <sha>.
PYTHONPATH="$mev" python3 -m kmeval.kmpin archive --sha "$full" --out "$stage/km.tar" >/dev/null
# The app: all of kmeval/ (no caches) + the deploy files.
rsync -a --exclude '__pycache__' "$mev/kmeval" "$mev/deploy" "$stage/app/"
cp "$models/lid.176.bin" "$models/bge-m3-tokenizer.json" "$models/qwen3-reranker-tokenizer.json" "$stage/models/"
# The UI.
if [ "${KMEVAL_SKIP_UI_BUILD:-}" != 1 ]; then (cd "$mev/frontend" && npm run build >/dev/null); fi
[ -s "$mev/frontend/dist/index.html" ] || { echo "FAIL: frontend/dist missing (npm run build)"; exit 1; }
rsync -a "$mev/frontend/dist/" "$stage/ui/"
if [ -n "${KMEVAL_PUBLISH_PACKS:-}" ]; then
  mkdir -p "$stage/packs"
  rsync -a "$KMEVAL_PUBLISH_PACKS/" "$stage/packs/"
fi
echo "stage: km.tar $(du -h "$stage/km.tar" | cut -f1), app $(du -sh "$stage/app" | cut -f1), ui $(du -sh "$stage/ui" | cut -f1)"
if [ -n "${KMEVAL_STAGE_ONLY:-}" ]; then echo "STAGE ONLY: $stage (km $full); nothing was sent"; exit 0; fi

remote='kmeval-publish/stage'
ssh "$host" "rm -rf ~/$remote && mkdir -p ~/$remote"
rsync -a "$stage/" "$host:$remote/"
ssh "$host" "sudo bash ~/$remote/app/deploy/install.sh $full ~/$remote"
