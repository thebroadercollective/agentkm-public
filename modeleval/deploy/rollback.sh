#!/usr/bin/env bash
# Save what a publish replaces on the eval LXC, and put it back. Run as root there, from the dev box:
#   ssh <host> 'sudo bash -s -- save <tag>'    < modeleval/deploy/rollback.sh     (BEFORE a publish)
#   ssh <host> 'sudo bash -s -- restore <tag>' < modeleval/deploy/rollback.sh     (back to the saved state)
# save:    the app, the UI, the km.toml snapshot, the env, the units and the CLI into one archive, plus a copy of the
#          database. Changes nothing else; refuses while a run is active and refuses an existing tag.
# restore: stops the services, puts the archive back, moves packs installed SINCE the save out of the way (the old
#          app would pick them for new runs) and starts the services. The km tree of the old pin was never touched by a
#          publish. The database is NOT put back: a publish at most adds a column an older kmeval ignores, and runs made
#          since then stay.
#          The copy is for damage only.
set -euo pipefail
act="${1:-}"; tag="${2:-}"
root="${KMEVAL_ROLLBACK_ROOT:-}"  # tests only: a directory that stands for /
[[ "$tag" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "usage: rollback.sh save|restore <tag>"; exit 2; }
[ -n "$root" ] || [ "$(id -u)" = 0 ] || { echo "FAIL: run as root"; exit 1; }
b="$root/srv/kmeval/backup/$tag"
db="$root/srv/kmeval/db/kmeval.sqlite"
paths=(opt/kmeval/app srv/kmeval/km.toml srv/kmeval/km.record.json etc/kmeval/env usr/local/bin/kmeval
  etc/systemd/system/kmeval-api.service etc/systemd/system/kmeval-runner.service)
svc() { [ -n "$root" ] || systemctl "$@"; }
active() {
  python3 - "$db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
q = "SELECT id, status FROM runs WHERE status IN ('queued','running','scoring','paused')"
rows = c.execute(q).fetchall()
print("\n".join(f"{i} {s}" for i, s in rows))
sys.exit(1 if rows else 0)
PY
}
active || { echo "FAIL: runs are active (above); nothing was changed"; exit 1; }
case "$act" in
save)
  [ ! -e "$b" ] || { echo "FAIL: $b exists"; exit 1; }
  install -d -m 700 "$b"
  ls "$root/srv/kmeval/packs" > "$b/packs.txt"
  tar -C "$root/" -czf "$b/files.tgz" "${paths[@]}"
  python3 - "$db" "$b/kmeval.sqlite" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True), sqlite3.connect(sys.argv[2])
src.backup(dst)
assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
PY
  tar -tzf "$b/files.tgz" > /dev/null
  echo "SAVED $b: $(du -sh "$b" | cut -f1), pin $(grep '^KMEVAL_KM_TREE=' "$root/etc/kmeval/env" | cut -d= -f2)"
  ;;
restore)
  [ -s "$b/files.tgz" ] || { echo "FAIL: no save named $tag"; exit 1; }
  tree="$(tar -xzOf "$b/files.tgz" etc/kmeval/env | grep '^KMEVAL_KM_TREE=' | cut -d= -f2)"
  [ -x "$root$tree/.venv/bin/python" ] || { echo "FAIL: the old km tree $tree is gone"; exit 1; }
  svc stop kmeval-api kmeval-runner
  mv "$root/opt/kmeval/app" "$b/app-replaced-$(date -u +%Y%m%dT%H%M%SZ)"
  tar -C "$root/" -xzpf "$b/files.tgz"
  mkdir -p "$b/packs-removed"
  for p in "$root"/srv/kmeval/packs/*/; do
    n="$(basename "$p")"
    grep -qxF "$n" "$b/packs.txt" || mv "$p" "$b/packs-removed/$n"
  done
  svc daemon-reload
  svc start kmeval-api kmeval-runner
  if [ -z "$root" ]; then
    port="$(grep '^KMEVAL_PORT=' /etc/kmeval/env | cut -d= -f2)"; port="${port:-8090}"
    ok=0
    for _ in $(seq 1 30); do curl -fsS "http://127.0.0.1:$port/healthz" > /dev/null 2>&1 && { ok=1; break; }; sleep 1; done
    [ "$ok" = 1 ] || { echo "FAIL: healthz"; exit 1; }
    for u in kmeval-api kmeval-runner; do systemctl is-active --quiet "$u" || { echo "FAIL: $u is not active"; exit 1; }; done
  fi
  echo "RESTORED $tag: pin $tree; packs moved out: $(ls "$b/packs-removed" | tr '\n' ' ')"
  ;;
*) echo "usage: rollback.sh save|restore <tag>"; exit 2 ;;
esac
