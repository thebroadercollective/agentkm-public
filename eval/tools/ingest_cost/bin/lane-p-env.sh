#!/usr/bin/env bash
# Lane P's census shell. SOURCED by every wrapper in this directory.
#
# Two rules it exists to enforce:
#   1. the census DSN is the PRODUCTION `km` from /etc/km/env, read-only — and it NEVER shares a
#      shell with a pytest DSN (the pytest database for this lane is `km_test_p`);
#   2. the modules are imported from the lane worktree, not from main's src (the editable venv
#      would otherwise win).
set -euo pipefail

REPO="${REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)}"
# shellcheck disable=SC1091
source "${KM_VENV:-/home/user/source/agentkm/.venv}/bin/activate"
set -a
# shellcheck disable=SC1091
. /etc/km/env
set +a
export PYTHONPATH="${REPO}/src:${REPO}/eval/tools"
export RUN_ROOT="${RUN_ROOT:-${REPO}/eval/reports/session-92/w8-3/lane-P}"

case "${KM_DATABASE_URL}" in
  */km) : ;;
  *) echo "refusing: KM_DATABASE_URL does not point at the production km DSN" >&2; exit 2 ;;
esac
