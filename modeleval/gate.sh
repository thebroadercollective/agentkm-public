#!/usr/bin/env bash
# kmeval gate (dev box). Interpreter = the agentkm dev .venv with PYTHONPATH=modeleval:src (plan §13 NEW-m2).
# Never touches AgentKM's own tests or DBs. Prints one GATE line; exit code is the gate's.
set -uo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/.." && pwd)"
venv="${KMEVAL_GATE_VENV:-$repo/.venv}"
export PYTHONPATH="$here:$repo/src"
unset KM_DATABASE_URL KM_DISPATCH_URL
cd "$here"
rc=0
"$venv/bin/ruff" check kmeval packbuilder tests || rc=1
"$venv/bin/ruff" format --check kmeval packbuilder tests || rc=1
"$venv/bin/pyright" -p pyrightconfig.json || rc=1
"$venv/bin/pytest" || rc=1
if [ -f frontend/package.json ] && [ -d frontend/node_modules ]; then (cd frontend && npx vitest run) || rc=1; fi
echo "GATE rc=$rc"
exit $rc
