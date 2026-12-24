#!/usr/bin/env bash
# OI-577 store trigger (lane FIGCHECK, session 128): live claims held by 'figure_text' ALONE, read-only on production km.
# Run from any checkout root:  bash eval/tools/figcheck/trigger.sh
# Exit 0 = QUIET, 10 = FIRES, 2 = guard refused (not km / not read-only), 1 = error. Prints "DB=km RO=on" first.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
set -a
. /etc/km/env
set +a
PYTHONPATH="$ROOT/src:$ROOT/eval/tools" /home/user/source/agentkm/.venv/bin/python -m figcheck.trigger "$@"
