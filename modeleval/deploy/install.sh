#!/usr/bin/env bash
# kmeval installer. Idempotent (run it twice: the second run changes nothing it does not need to). Run as root
# on the eval LXC, normally through publish.sh:
#   sudo bash install.sh <km-full-sha> <stage-dir>
# <stage-dir> (written by publish.sh) holds:
#   app/kmeval/ app/deploy/   the kmeval package (ALL of it) + these deploy files
#   km.tar                    the pinned km RUNTIME SUBSET archive (kmeval.kmpin archive: src, prompts, schemas,
#                             km.toml, pyproject.toml, uv.lock; ~9 MB)
#   models/                   the gitignored model files km reads from its tree (lid.176 + tokenizers)
#   ui/                       the built frontend (vite dist)
#   packs/ (optional)         packs to install into /srv/kmeval/packs (one directory per pack)
set -euo pipefail
full="${1:?usage: install.sh <km-full-sha> <stage-dir>}"
stage="${2:?usage: install.sh <km-full-sha> <stage-dir>}"
[ "$(id -u)" = 0 ] || { echo "FAIL: run as root"; exit 1; }
[[ "$full" =~ ^[0-9a-f]{40}$ ]] || { echo "FAIL: km sha must be a full 40-hex sha"; exit 1; }
short="${full:0:12}"
tree="/opt/kmeval/km-$short"
app=/opt/kmeval/app
uvbin="${UV_BIN:-/home/user/.local/bin/uv}"
[ -x "$uvbin" ] || uvbin="$(command -v uv)" || { echo "FAIL: uv not found"; exit 1; }
export UV_CACHE_DIR=/var/tmp/kmeval-uv-cache

# Hard assertion (r2-m10): km must not find production config.
if [ -e /etc/km/env ]; then echo "FAIL: /etc/km/env exists on the eval LXC"; exit 1; fi

# A pack id names one pack for good: old runs are read against the pack they ran on. Refuse, before anything changes,
# a staged pack whose id is installed unless it IS that pack: the same first pin, items and fingerprint, with no pin
# taken away (packbuilder.publish --keep adds one). Else raise the version (packbuilder.publish --version).
if [ -d "$stage/packs" ]; then
  python3 - "$stage/packs" /srv/kmeval/packs <<'PY'
import json, pathlib, sys
def read(root):
    out = {}
    for m in pathlib.Path(root).glob("*/MANIFEST.json"):
        d = json.loads(m.read_text(encoding="utf-8"))
        out[d["pack_id"]] = d
    return out
new, old = read(sys.argv[1]), read(sys.argv[2])
bad = {}
for p in new.keys() & old.keys():
    n, o = new[p], old[p]
    why = [k for k in ("km_sha", "items_sha256", "calibration") if n.get(k) != o.get(k)]
    if (n.get("suite_fingerprint") or {}).get("sha") != (o.get("suite_fingerprint") or {}).get("sha"):
        why.append("suite_fingerprint")  # its list of files may grow
    if set(o.get("also_km_shas", [])) - set(n.get("also_km_shas", [])):
        why.append("also_km_shas")
    if why:
        bad[p] = {k: (o.get(k), n.get(k)) if k.endswith("sha") else "differs" for k in why}
if bad:
    sys.exit(f"FAIL: installed as another pack (installed, staged): {bad}")
PY
fi

id kmeval >/dev/null 2>&1 || useradd --system --home-dir /srv/kmeval --shell /usr/sbin/nologin kmeval
install -d -o kmeval -g kmeval /opt/kmeval "$app"
install -d -o kmeval -g kmeval /srv/kmeval /srv/kmeval/packs /srv/kmeval/km \
  /srv/kmeval/km/intake /srv/kmeval/km/raw /srv/kmeval/km/derived /srv/kmeval/db /srv/kmeval/runs
install -d -m 700 -o kmeval -g kmeval /srv/kmeval/keys
install -d -m 755 /etc/kmeval

# 1. App code (all of kmeval/) + deploy files + the built UI.
for d in app/kmeval app/deploy ui km.tar models; do
  [ -e "$stage/$d" ] || { echo "FAIL: $stage/$d missing (run publish.sh)"; exit 1; }
done
rsync -a --delete --exclude '__pycache__' "$stage/app/kmeval/" "$app/kmeval/"
rsync -a --delete "$stage/app/deploy/" "$app/deploy/"
rsync -a --delete "$stage/ui/" "$app/ui/"
[ -s "$app/ui/index.html" ] || { echo "FAIL: $app/ui/index.html missing"; exit 1; }
chown -R kmeval:kmeval "$app"

# 2. The pinned km tree from the runtime-subset archive; kmpin writes the .kmeval-pin.json marker LAST and
#    refuses to overwrite a tree pinned to another sha. Re-runs with the same sha are a no-op.
PYTHONPATH="$app" python3 -m kmeval.kmpin install --tar "$stage/km.tar" --sha "$full" --dest "$tree" --uv "$uvbin"
pin_sha="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha"])' "$tree/.kmeval-pin.json")"
[ "$pin_sha" = "$full" ] || { echo "FAIL: $tree is pinned to $pin_sha, not $full"; exit 1; }
[ -x "$tree/.venv/bin/python" ] || { echo "FAIL: $tree/.venv missing"; exit 1; }
# models/ is gitignored (never in an archive): copy it into the tree and assert the files arrived.
install -d "$tree/models"
rsync -a "$stage/models/" "$tree/models/"
for f in lid.176.bin bge-m3-tokenizer.json qwen3-reranker-tokenizer.json; do
  [ -s "$tree/models/$f" ] || { echo "FAIL: $tree/models/$f missing"; exit 1; }
done
chown -R kmeval:kmeval "$tree"

# 3. The frozen km.toml snapshot every run starts from (D1/D2 + infrastructure edits), with its record.
#    The runner reads $snap and its record (D1/D2 rows) at <snapshot stem>.record.json.
snap=/srv/kmeval/km.toml
snapd="$(mktemp -d /srv/kmeval/.snap.XXXXXX)"
PYTHONPATH="$app" "$tree/.venv/bin/python" -m kmeval.kmpin snapshot --km-root "$tree" --out "$snapd/km.toml" >/dev/null
grep -q "^# km_root: $tree " "$snapd/km.toml" || { echo "FAIL: snapshot km_root is not $tree"; head -3 "$snapd/km.toml"; exit 1; }
[ -s "$snapd/km.record.json" ] || { echo "FAIL: snapshot record missing"; exit 1; }
mv "$snapd/km.record.json" /srv/kmeval/km.record.json
mv "$snapd/km.toml" "$snap"
rmdir "$snapd"
chown kmeval:kmeval "$snap" /srv/kmeval/km.record.json

# 4. Packs (optional): one directory per pack, named by its MANIFEST pack_id.
if [ -d "$stage/packs" ]; then
  for p in "$stage"/packs/*/; do
    [ -f "$p/MANIFEST.json" ] || continue
    pid="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pack_id"])' "$p/MANIFEST.json")"
    rsync -a --delete "$p" "/srv/kmeval/packs/$pid/"
  done
  chown -R kmeval:kmeval /srv/kmeval/packs
fi

# 5. Env file: created once from the template; afterwards only MISSING keys are added (never a value overwritten).
envf=/etc/kmeval/env
if [ ! -f "$envf" ]; then
  sed "s#__KM_TREE__#$tree#" "$app/deploy/env.example" > "$envf"
fi
while IFS= read -r line; do
  case "$line" in ''|'#'*) continue ;; esac
  key="${line%%=*}"
  grep -q "^$key=" "$envf" || echo "${line//__KM_TREE__/$tree}" >> "$envf"
done < "$app/deploy/env.example"
sed -i "s#^KMEVAL_KM_TREE=.*#KMEVAL_KM_TREE=$tree#" "$envf"
if grep -q '^KMEVAL_SESSION_SECRET=__GENERATED__$' "$envf"; then
  secret="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  sed -i "s#^KMEVAL_SESSION_SECRET=__GENERATED__\$#KMEVAL_SESSION_SECRET=$secret#" "$envf"
fi
chown root:root "$envf"
chmod 600 /etc/kmeval/env
if grep -qE '^(KM_DATABASE_URL|KM_DISPATCH_URL)=' "$envf"; then
  echo "FAIL: production KM_* variables present in $envf"; exit 1
fi
# The judge key file: the operator places the key; install only fixes its owner / mode when present.
jkf="$(grep -E '^KMEVAL_JUDGE_KEY_FILE=' "$envf" | cut -d= -f2-)"
if [ -n "$jkf" ] && [ -f "$jkf" ]; then chown root:kmeval "$jkf"; chmod 640 "$jkf"; fi
[ -n "$jkf" ] && [ ! -f "$jkf" ] && echo "NOTE: judge key file $jkf absent (extract/generate scoring needs it)"

# 6. The admin CLI: sudo kmeval set-password  (reads the password from stdin).
cat > /usr/local/bin/kmeval <<EOF
#!/usr/bin/env bash
exec env PYTHONPATH=$app $tree/.venv/bin/python -m kmeval "\$@"
EOF
chmod 755 /usr/local/bin/kmeval

# 7. Units.
for u in kmeval-api kmeval-runner; do
  sed "s#__KM_TREE__#$tree#g" "$app/deploy/$u.service" > "/etc/systemd/system/$u.service"
done
systemctl daemon-reload
for u in kmeval-api kmeval-runner; do
  env_line="$(systemctl show "$u" -p Environment -p EnvironmentFiles)"
  if grep -qE 'KM_DATABASE_URL|KM_DISPATCH_URL|/etc/km/env' <<<"$env_line"; then
    echo "FAIL: $u environment carries production KM_* settings"; exit 1
  fi
  systemctl enable "$u" >/dev/null 2>&1
  systemctl restart "$u"
done

# 8. Checks: both units active, /healthz, the SPA at /.
port="$(grep -E '^KMEVAL_PORT=' "$envf" | cut -d= -f2)"
port="${port:-8090}"
ok=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:$port/healthz" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" = 1 ]; then
  echo "HEALTHZ OK"
else
  echo "FAIL: healthz"
  systemctl status kmeval-api --no-pager | tail -15
  exit 1
fi
curl -fsS "http://127.0.0.1:$port/" | grep -q '<div id="root">' || { echo "FAIL: SPA not served at /"; exit 1; }
echo "SPA OK"
sleep 3
for u in kmeval-api kmeval-runner; do
  st="$(systemctl is-active "$u" || true)"
  [ "$st" = active ] || { echo "FAIL: $u is $st"; systemctl status "$u" --no-pager | tail -15; exit 1; }
  echo "$u active"
done
echo "INSTALL OK km=$short tree=$tree snapshot=$(sha256sum "$snap" | cut -c1-12)"
