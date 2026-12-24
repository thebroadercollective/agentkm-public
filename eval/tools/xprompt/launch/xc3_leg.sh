#!/usr/bin/env bash
# xc3_leg.sh — the LAUNCHER of one candidate leg of the xc3 prompt series (owner R-146-46; controller D-1516 / D-1517;
# DESIGN-XC3 1.1-1.5; lane s146-xc3arms). The operator's typed lines are RUNBOOK-XC3-ARMS.txt
# (/home/user/km-runs/s146/xc3/arms/); read it, not this header, at the sitting.
#
#   bash xc3_leg.sh leg S|R VARIANT SITTING [--print-only]   one leg of candidate VARIANT (xp2a | xp2b | xp2c)
#   bash xc3_leg.sh rundir SITTING S|R VARIANT                the ONE run directory that leg wrote (X's layout)
#   bash xc3_leg.sh unregister LEGDIR                         the leg's register line out, once its rc exists
#   bash xc3_leg.sh dirs SITTING                              JSON: arm label -> variant and the run dir of each
#                                                             ENDED leg (null until then): the names kit's config
#
# A leg (BG.05, BG.07-BG.09, BG.20, BG.21; D-1095; the shape of xb2_launch.sh's `leg` verb, reused):
#   leg dir  SITTING/<S|R>-<VARIANT>/ (0700), the tool's --out SITTING/<S|R>-<VARIANT>/out, so the run directory is
#            Leg S: out/local-only/S-X/<run id>/            (xc2.run --label S-X --reps 2 --arm X)
#            Leg R: out/local-only/R-X/<leg id>-X/           (legr run --runs X; the leg dir out/local-only/R/<leg id>/)
#            exactly X's layout: side rows of arm / run X, run.json prompt_variant = VARIANT and the arm file's sha256.
#   leg.sh   the STAMPED COPY of the runline (never edited: a fix is a new sitting dir); it runs under `setsid nohup`
#            in a fresh shell that loads the env file (the DSN is never printed), writes wrapper.pid ($$) and
#            child.pid (the python child), the child's output to out/local-only/console.txt, stamp-end.txt, then rc.
#   stamp.txt the lane head, the arm file and index sha256, the deployed km.toml sha256, the argv, leg.sh's sha256.
#   ONE register line (name pidfile console note) goes into the register BEFORE the launch.
#   To stop a leg: the PID in its child.pid only (BG.01). Its state: scripts/records/check_live_runs.sh only.
#
# THE ARGV (no model id, cap or width typed: the endpoint is the deployed [extraction].endpoint, R-146-14; the cap is
# the serve arrangement's, read by the tool, PLANE.01 / R-146-27; the client timeout is the gateway's + 100 s, the
# client's own default, ING.14 / ING.23):
#   S: python -m xc2.run run --model EP --label S-X --reps 2 --out OUT --arm-file ARMS --arm X
#        --deployed-toml MAIN/km.toml --spent 0 --ceiling-waived-by R-146-46
#        --reference-identity <each Leg S reference>
#   R: python -m xprompt.legr run --manifest MAN --arm-file ARMS --rules RULES --out OUT --deployed-toml MAIN/km.toml
#        --spent 0 --ceiling-waived-by R-146-46 --runs X --canary-print-only RS5
#        --reference-identity <each Leg R reference>
#   --spent 0 with --ceiling-waived-by R-146-46: local models carry no spend cap (R-146-46); the call door counts and
#   prints this leg's calls and refuses none (DESIGN-XC3 1.1: counted from the gateway ledger, EVAL.20).
#   --reference-identity: the identity of record (DESIGN-XC3 1.2 R1) and the identity_start of the T / X runs the
#   candidate is read beside; a difference prints every field and the tool refuses before any call (rc 2).
#
# Doors (nothing made on a refusal, exit 2): the lane is a worktree top on branch s146-xc3arms with no uncommitted
# tracked change; VARIANT is xp2a | xp2b | xp2c and its arm file and the index are TRACKED; SITTING exists; the leg dir
# does not; the env file, the deployed km.toml, the manifest / rules (R) and every reference file are readable.
#
# Overridable (tests): XC3_MAIN, XC3_ENVF, XC3_REGISTER, XC3_PY, XC3_MANIFEST, XC3_REF_RECORD, XC3_REF_S, XC3_REF_R
# (a space-separated list each). Exit codes: 0 done; 2 refused (nothing made); 1 launched but child.pid never appeared.
set -uo pipefail

SELF=$(readlink -f "${BASH_SOURCE[0]}")
LANE=$(git -C "$(dirname "$SELF")" rev-parse --show-toplevel 2> /dev/null || true)
MAIN=${XC3_MAIN:-/home/user/source/agentkm}
ENVF=${XC3_ENVF:-/etc/km/env}
REG=${XC3_REGISTER:-/home/user/km-runs/s146/LIVE-RUNS.txt}
PY=${XC3_PY:-$MAIN/.venv/bin/python}
MAN=${XC3_MANIFEST:-/home/user/km-runs/s146/xb2/legr/local-only/LEGR-MANIFEST.json}
BRANCH=s146-xc3arms
XB2=/home/user/km-runs/s146/xb2
# DESIGN-XC3 1.2 R1: the identity of record (read SAME as B6's probe), then the runs each leg is read beside
REF_RECORD=${XC3_REF_RECORD:-$XB2/s1-20261208T014802Z/L2-identity.json}
REF_S=${XC3_REF_S:-$XB2/s1-20261207T182349Z/S-T/out/local-only/S-T/20261207T184327Z-6e0521/run.json $XB2/s1-20261207T182349Z/S-X/out/local-only/S-X/20261207T185200Z-af32cb/run.json}
REF_R=${XC3_REF_R:-$XB2/s1-20261208T014802Z/R/out/local-only/R/20261208T020533Z-4bdb99/leg.json}
WAIVER=R-146-46

refuse() { echo "XC3-LEG REFUSED $*" >&2; exit 2; }
note() { echo "XC3-LEG $*"; }
utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }
sha_file() { sha256sum "$1" | cut -d' ' -f1; }

lane_doors() {
  [ -n "$LANE" ] || refuse "the launcher is not inside a git worktree"
  local br
  br=$(git -C "$LANE" rev-parse --abbrev-ref HEAD)
  [ "$br" = "$BRANCH" ] || refuse "the lane $LANE is on branch $br, not $BRANCH"
  [ "$(git -C "$LANE" status --porcelain --untracked-files=no | wc -l)" -eq 0 ] \
    || refuse "the lane $LANE has uncommitted tracked changes (a run of record runs committed code)"
}

variant_ok() {
  case "$1" in
    xp2a | xp2b | xp2c) ;;
    *) refuse "variant '$1' (xp2a | xp2b | xp2c)" ;;
  esac
}

cmd_leg() {
  [ $# -ge 3 ] || refuse "leg needs S|R VARIANT SITTING [--print-only]"
  local leg=$1 variant=$2 sitting=$3 print_only=${4:-}
  case "$leg" in S | R) ;; *) refuse "leg '$leg' (S | R)" ;; esac
  variant_ok "$variant"
  [ -z "$print_only" ] || [ "$print_only" = --print-only ] || refuse "unknown argument $print_only"
  lane_doors
  local arms="$LANE/eval/tools/xprompt/arms/$variant-arms.json"
  local index="$LANE/eval/tools/xprompt/arms/xc3-arms-index.json"
  local rules="$LANE/eval/tools/xprompt/rules/xp-rules.json"
  local f
  for f in "eval/tools/xprompt/arms/$variant-arms.json" eval/tools/xprompt/arms/xc3-arms-index.json \
    "prompts/extractor/$variant-pins.json"; do
    git -C "$LANE" ls-files --error-unmatch -- "$f" > /dev/null 2>&1 || refuse "$f is not tracked in the lane (commit the candidate data first)"
  done
  [ -d "$sitting" ] || refuse "the sitting dir $sitting does not exist"
  sitting=$(cd "$sitting" && pwd -P)
  local run="$sitting/$leg-$variant"
  [ ! -e "$run" ] || refuse "$run exists: a leg dir is never reused (a re-run is a new sitting dir)"
  [ -r "$ENVF" ] || refuse "the env file $ENVF is not readable"
  [ -r "$MAIN/km.toml" ] || refuse "the deployed km.toml $MAIN/km.toml is not readable"
  local refs ref
  if [ "$leg" = S ]; then refs="$REF_RECORD $REF_S"; else refs="$REF_RECORD $REF_R"; fi
  for ref in $refs; do [ -r "$ref" ] || refuse "the reference identity $ref is not readable"; done
  if [ "$leg" = R ]; then
    [ -r "$MAN" ] || refuse "the Leg R manifest $MAN is not readable"
    [ -r "$rules" ] || refuse "the rules data $rules is not readable"
  fi
  local ep
  ep=$("$PY" -I -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["extraction"]["endpoint"])' "$MAIN/km.toml") \
    || refuse "the deployed [extraction].endpoint is unreadable"
  [ -n "$ep" ] || refuse "the deployed [extraction].endpoint is empty"
  local -a argv
  if [ "$leg" = S ]; then
    argv=("$PY" -m xc2.run run --model "$ep" --label S-X --reps 2 --out "$run/out" --arm-file "$arms" --arm X
      --deployed-toml "$MAIN/km.toml" --spent 0 --ceiling-waived-by "$WAIVER")
  else
    argv=("$PY" -m xprompt.legr run --manifest "$MAN" --arm-file "$arms" --rules "$rules" --out "$run/out"
      --deployed-toml "$MAIN/km.toml" --spent 0 --ceiling-waived-by "$WAIVER" --runs X --canary-print-only RS5)
  fi
  for ref in $refs; do argv+=(--reference-identity "$ref"); done
  if [ -n "$print_only" ]; then
    note "PRINT-ONLY leg $leg $variant -> $run; nothing made, launched or registered"
    note "OUT $run/out/local-only/$([ "$leg" = S ] && echo S-X/'<run id>' || echo R-X/'<leg id>'-X)"
    note "ARGV $(printf '%q ' "${argv[@]}")"
    return 0
  fi
  local regdir
  regdir=$(dirname "$REG")
  [ -d "$regdir" ] && [ -w "$regdir" ] || refuse "the register's directory $regdir is not writable"
  # ---- from here things are made
  mkdir -m 700 "$run" || refuse "cannot make $run"
  mkdir -m 700 "$run/out" "$run/out/local-only"
  cp "$SELF" "$run/launcher.sh"
  cat > "$run/leg.sh" << 'LEG'
#!/usr/bin/env bash
# leg.sh — THE STAMPED COPY of one xc3 candidate leg's runline, written by xc3_leg.sh (BG.05). Never edited: a fix is
# a NEW sitting dir. argv: RUN LANE ENVF MAIN CMD... ; no `set -e`: the rc file must always be written.
run="$1"; lane="$2"; envf="$3"; main="$4"; shift 4
echo $$ > "$run/wrapper.pid"
set -a; . "$envf"; set +a
unset KM_EXTRACT_ENDPOINT KM_WORKER_INSTANCE KM_SYSTEM_PHASE
export KM_TOML="$main/km.toml"
export KM_GATEWAY_LEDGER_REFUSE_DEFAULT=1
export PYTHONPATH="$lane/src:$lane/eval/tools"
cd "$run" || { echo 2 > "$run/rc"; exit 2; }
"$@" > "$run/out/local-only/console.txt" 2>&1 &
child=$!
echo "$child" > "$run/child.pid"
rc=0
wait "$child" || rc=$?
{
  echo "ended $(date -u +%FT%TZ)"
  echo "lane_head_end $(git -C "$lane" rev-parse HEAD 2>&1)"
  echo "lane_dirty_end $(git -C "$lane" status --porcelain --untracked-files=no 2>&1 | wc -l)"
} > "$run/stamp-end.txt" 2>&1 || true
echo "$rc" > "$run/rc"
LEG
  {
    echo "leg $leg variant $variant (R-146-46 candidate series xc3; DESIGN-XC3 1.1)"
    echo "lane $LANE"
    echo "lane_head $(git -C "$LANE" rev-parse HEAD)"
    echo "arm_file $(sha_file "$arms") $arms"
    echo "index $(sha_file "$index") $index"
    echo "deployed_toml $(sha_file "$MAIN/km.toml") $MAIN/km.toml"
    echo "endpoint $ep (the deployed [extraction].endpoint, read at launch)"
    for ref in $refs; do echo "reference_identity $(sha_file "$ref") $ref"; done
    echo "argv $(printf '%q ' "${argv[@]}")"
    echo "launcher $(sha_file "$run/launcher.sh") launcher.sh"
    echo "leg_sh $(sha_file "$run/leg.sh") leg.sh"
    echo "env_file $ENVF (loaded by leg.sh; never printed)"
    echo "launched $(utc)"
  } > "$run/stamp.txt"
  local name="s146-xc3-$(basename "$sitting")-$leg-$variant"
  echo "$name $run/child.pid $run/out/local-only/console.txt xc3 candidate leg $leg $variant, launched $(utc), ends when $run/rc appears" >> "$REG"
  setsid nohup bash "$run/leg.sh" "$run" "$LANE" "$ENVF" "$MAIN" "${argv[@]}" > /dev/null 2>&1 < /dev/null &
  local i
  for i in $(seq 1 100); do
    if [ -s "$run/child.pid" ]; then break; fi
    sleep 0.1
  done
  if [ ! -s "$run/child.pid" ]; then
    echo "XC3-LEG NOT CONFIRMED: no child.pid in $run after 10 s; read $run/out/local-only/console.txt and $run/rc (registered as $name)" >&2
    exit 1
  fi
  note "LAUNCHED leg $leg $variant child pid $(cat "$run/child.pid") run $run"
  note "registered: $name in $REG"
  note "poll (<= 9 min a wait, BG.07): test -e $run/rc && cat $run/rc; then: bash $SELF unregister $run"
}

cmd_rundir() {
  [ $# -eq 3 ] || refuse "rundir needs SITTING S|R VARIANT"
  local sitting=$1 leg=$2 variant=$3 parent
  variant_ok "$variant"
  case "$leg" in
    S) parent="$sitting/S-$variant/out/local-only/S-X" ;;
    R) parent="$sitting/R-$variant/out/local-only/R-X" ;;
    *) refuse "leg '$leg' (S | R)" ;;
  esac
  [ -d "$parent" ] || refuse "$parent does not exist (the leg has not written its run dir)"
  local -a dirs
  mapfile -t dirs < <(find "$parent" -mindepth 1 -maxdepth 1 -type d | sort)
  [ "${#dirs[@]}" -eq 1 ] || refuse "$parent holds ${#dirs[@]} run dirs, not one"
  [ -f "${dirs[0]}/run.json" ] || refuse "${dirs[0]} has no run.json (the leg has not ended, or it died: see its journal)"
  echo "${dirs[0]}"
}

cmd_unregister() {
  [ $# -eq 1 ] || refuse "unregister needs LEGDIR"
  local legdir
  legdir=$(cd "$1" 2> /dev/null && pwd -P) || refuse "$1 is not a directory"
  [ -e "$legdir/rc" ] || refuse "$legdir/rc does not exist: the leg has not ended (never unregister a running leg)"
  [ -f "$REG" ] || refuse "the register $REG does not exist"
  local n
  n=$(awk -v p="$legdir/child.pid" '$2 == p' "$REG" | wc -l)
  [ "$n" -eq 1 ] || refuse "the register holds $n lines for $legdir/child.pid, not one"
  local tmp
  tmp=$(mktemp "$REG.XXXXXX")
  chmod --reference="$REG" "$tmp"
  awk -v p="$legdir/child.pid" '$2 != p' "$REG" > "$tmp"
  mv "$tmp" "$REG"
  note "UNREGISTERED $legdir (rc $(cat "$legdir/rc")) from $REG"
}

# dirs SITTING: {"A": {"variant": "xp2a", "S": <run dir|null>, "R": <run dir|null>, "R_leg": <leg dir|null>}, ...}
# (DESIGN-XC3 0.1 labels; a leg not ended, or not run, is null; the arm a run belongs to is still read from its
# run.json, EVAL.29)
cmd_dirs() {
  [ $# -eq 1 ] || refuse "dirs needs SITTING"
  local sitting=$1 label variant leg d
  [ -d "$sitting" ] || refuse "the sitting dir $sitting does not exist"
  local -a pairs=()
  for label in A B C; do
    variant="xp2$(echo "$label" | tr 'ABC' 'abc')"
    for leg in S R; do
      d=$(cmd_rundir "$sitting" "$leg" "$variant" 2> /dev/null) || d=""
      pairs+=("$label" "$variant" "$leg" "$d")
    done
  done
  "$PY" -I -c '
import json, sys
from pathlib import Path
a = sys.argv[1:]
out = {}
for i in range(0, len(a), 4):
    label, variant, leg, d = a[i : i + 4]
    row = out.setdefault(label, {"variant": variant, "S": None, "R": None, "R_leg": None})
    row[leg] = d or None
    if leg == "R" and d:
        leg_dir = json.loads((Path(d) / "run.json").read_text(encoding="utf-8")).get("leg_dir")
        row["R_leg"] = leg_dir
print(json.dumps(out, indent=1, sort_keys=True))
' "${pairs[@]}"
}

verb=${1:-}
[ $# -gt 0 ] && shift
case "$verb" in
  leg) cmd_leg "$@" ;;
  rundir) cmd_rundir "$@" ;;
  unregister) cmd_unregister "$@" ;;
  dirs) cmd_dirs "$@" ;;
  *) refuse "usage: xc3_leg.sh leg|rundir|unregister|dirs ... (the header)" ;;
esac
