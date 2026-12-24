#!/usr/bin/env bash
# xb2_launch.sh — THE LAUNCHER of the main run (S1) of the extraction-prompt test (xprompt). Session 146, TASKPLAN-XB2
# r2 task XB2-F, section 8 (owner R-146-17 / R-146-18 / R-146-37; BG.05, BG.07, BG.08, BG.09, BG.20, BG.21, PLANE.01, PLANE.24).
# The operator's typed lines are launch/RUNBOOK-XB2-S1.txt beside this file; read it, not this header, at the sitting.
#
# PREREG REVISION 4 (controller D-1469; TASKPLAN-XB2R4 CN-15): the pins are r4's (tag m-prereg-xc2-r4, PREREG-xc2-r4.txt,
# branch s146-xb2r4); Leg S's runs of record STAND from the r3 sitting, so the CALLING verbs launch Leg R only: `l5 R`,
# `leg R`; `l5 S-T|S-X` and `leg S-T|S-X` refuse rc 2 naming r4. The run root stays /home/user/km-runs/s146/xb2 (`spent`
# keeps counting r3's l5-* / s1-* sittings; S2 reads r3's Leg S runs); the r4 S3 door lives in $ROOT/s3door-r4 (r3's
# $ROOT/s3door is write-once and stays); dry, check, spent, identity, s3door, rundir and reads work as before (`reads`
# on an l5 root without Leg S legs runs Leg R's chain and names the Leg S part not run).
#
#   bash xb2_launch.sh check [--decisions FILE]
#   bash xb2_launch.sh leg S-T|S-X|R SITTING [--print-only]            a leg OF RECORD (L6)
#   bash xb2_launch.sh l5  S-T|S-X|R THROWAWAY [--print-only]          L5: live to the first calls, throwaway root
#   bash xb2_launch.sh dry S-T|S-X SITTING [--print-only]              L4: the leg's EXACT argv + --dry-run, zero calls
#   bash xb2_launch.sh stub MODE STUBDIR [--print-only] [-- ARGS]      XB2-I's by-hand dry run of Leg R on the stub
#   bash xb2_launch.sh identity OUT [--against FILE]                   L2 / L7: the endpoint's engine identity
#   bash xb2_launch.sh rundir LEGDIR LABEL                             the ONE run dir of a leg's label (3.2)
#   bash xb2_launch.sh reads ROOT                                      L5 (BG.17): every read tool on real output, rc 0 each
#   bash xb2_launch.sh spent                                           the calls this test already made (m19)
#   bash xb2_launch.sh unregister LEGDIR                               the leg's register line out, once it ended
#   bash xb2_launch.sh s3door                                          L4: the S3 door (D-1443) read as the legs read it
#   bash xb2_launch.sh redo LEGDIR                                     L5 / L6: Leg R's redo and long-call counts (r4)
#
# THE DOORS (one function, `doors`, run before anything is created, launched or registered; a failed door prints
# "XB2-LAUNCH REFUSED <why>" on stderr and exits 2 having made NOTHING):
#   the lane is a worktree top, on branch s146-xb2r4, with no uncommitted tracked change; the tag m-prereg-xc2-r4 exists;
#   the PREREG resolves at the tag under its pinned path; its section R8 (THE PIN TABLE) is filled (no "<AT TAG" left)
#   and names ONE pinned lane head = the lane's HEAD, one sha256 for EVERY tracked file under eval/tools/xprompt/ and
#   eval/tools/xc2/run.py (and no other), each equal to the file in the lane, and the Leg R manifest's sha256 = the
#   frozen file's (TASKPLAN 3.6: the launcher pins only the TAG NAME and the PREREG's PATH and reads the rest FROM the
#   tagged bytes). Leg verbs add: the run root's sitting dir exists under its pattern, the leg dir does NOT exist,
#   the env file, the deployed km.toml, the arm file, the rules data and the manifest are readable.
#   `stub` is the one exception: the pin doors are REPORTED, never enforced (there is no tag before XB2-T), the branch
#   door is enforced, the run makes no model call (`legr run --dry-run MODE`) and is stamped NOT A RUN OF RECORD.
#
# R8's MACHINE-READ FORM (the parse below; TASKPLAN 3.6 does not fix it, so it is stated here and in the hand-back):
#   the section runs from the line that starts "R8 " to the next line that starts "R<digits> ", "=====" or "PART ";
#   the pinned head = the ONE line holding "PINNED lane head", ending in 40 hex; a tool pin = a line whose FIRST token
#   is a repo path under eval/tools/xprompt/ or eval/tools/xc2/run.py and whose LAST token is 64 hex (anything between
#   is ignored, so "<path> sha256 (= card appendix A) .... <hex>" reads); the manifest = the ONE line holding
#   "LEGR-MANIFEST.json", its FIRST 64-hex token.
#
# A LEG (S-T, S-X, R): a NEW dir SITTING/<leg>/ (mode 0700; text only under its out/local-only/, LANE.09) holding
#   stamp.txt (lane head, PREREG tag + path + sha256 of the tagged bytes, deployed km.toml sha256 and the one at the
#   tag, endpoint, argv, the sha256 of every tool file, of this launcher's copy and of leg.sh), launcher.sh (a copy of
#   this file), leg.sh (THE STAMPED COPY of the leg's runline, BG.05: the tools themselves must import from the lane,
#   because xc2.run refuses a tool tree that is not a clean git tree, so the copy is the runline and the tree is pinned
#   by the head and the shas), arrangement-at-launch.json (`km serve-arrangement show --json`, read at launch; the
#   tools size their width from the arrangement themselves, nothing here types a cap or a width, PLANE.01 / PLANE.02).
#   leg.sh runs under `setsid nohup` in a fresh shell that loads the env file (BG.09; the DSN is never printed), writes
#   wrapper.pid ($$, BG.08) and child.pid (the python child), sends the child's output to out/local-only/console.txt
#   (review m5: a tool's message may carry text, LANE.09), captures the child's rc FIRST, then writes stamp-end.txt
#   (the lane head and dirty count when the leg ended) and LAST the rc file, so "rc exists" means "the leg is over".
#   ONE line goes into the register (BG.20), written BEFORE the launch. Poll in the FOREGROUND, <= 9 min a wait, on SITTING/<leg>/rc (BG.07);
#   state a run only from scripts/records/check_live_runs.sh (D-1095). To stop a leg: the PID in child.pid only (BG.01).
#
# ENVIRONMENT (defaults = TASKPLAN section 8; a test points every one at tmp_path, so it never touches session files):
#   XB2_LANE      the lane worktree                 /home/user/source/agentkm-wt/s146-xb2r4
#   XB2_MAIN      the main checkout (deployed km.toml, km CLI)  /home/user/source/agentkm
#   XB2_RUN_ROOT  the run root (s1-*, l5-*, stub-*, legr/)      /home/user/km-runs/s146/xb2
#   XB2_REGISTER  the run register                  /home/user/km-runs/s146/LIVE-RUNS.txt
#   XB2_ENV_FILE  the env file the legs load        /etc/km/env
#   XB2_PY        the python                        /home/user/source/agentkm/.venv/bin/python
#   XB2_B6_JSON   B6's reading of D-1348 (identity) /home/user/km-runs/s146/xb1/b6-20261207T052447Z/out/b6.json
# The tag name, the PREREG path and the branch are PINS, not settings: they are constants here.
#
# Exit codes: 0 done; 2 refused (nothing made); 1 launched but child.pid never appeared (read the leg dir);
# identity: 0 SAME, 5 CHANGED, 4 UNREAD; reads: 3 READS-FAILED. Never pass this file to ruff (TST.13): `bash -n` it.
set -euo pipefail

TAG=m-prereg-xc2-r4
PREREG_PATH=eval/reports/session-146/xprompt/card/PREREG-xc2-r4.txt
BRANCH=s146-xb2r4
#: TASKPLAN 3.4: --limit-units' N lives in the rules data's DRAW BLOCK; its key is not fixed by the contract (hand-back)
LIMIT_UNITS_KEY=legr_size.limit_units
STUB_MODES="clean faults late late-rel kinds runaway"
CACHE_REL=eval/silver/xc2-cache/3a3d5a92aa422f31

LANE=${XB2_LANE:-/home/user/source/agentkm-wt/s146-xb2r4}
MAIN=${XB2_MAIN:-/home/user/source/agentkm}
ROOT=${XB2_RUN_ROOT:-/home/user/km-runs/s146/xb2}
REG=${XB2_REGISTER:-/home/user/km-runs/s146/LIVE-RUNS.txt}
ENVF=${XB2_ENV_FILE:-/etc/km/env}
PY=${XB2_PY:-/home/user/source/agentkm/.venv/bin/python}
B6_JSON=${XB2_B6_JSON:-/home/user/km-runs/s146/xb1/b6-20261207T052447Z/out/b6.json}

ARMS_REL=eval/tools/xprompt/arms/xp1-arms.json
RULES_REL=eval/tools/xprompt/rules/xp-rules.json
SELF=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/$(basename "${BASH_SOURCE[0]}")

refuse() { echo "XB2-LAUNCH REFUSED $*" >&2; exit 2; }
note() { echo "XB2-LAUNCH $*"; }
utc() { date -u +%FT%TZ; }
sha_file() { sha256sum < "$1" | cut -c1-64; }

# ------------------------------------------------------------------------------------------------- the R8 pin parse
# stdlib only, run with -I (no PYTHONPATH, no site): argv lane tag path manifest. Prints "PREREG ..." first, then one
# "PIN-NOT-MET <why>" a problem or "PINS-OK ..."; exit 0 only when every pin holds.
PINS_PY=$(cat <<'PY'
import hashlib, re, subprocess, sys
from pathlib import Path

lane, tag, path, manifest = sys.argv[1:5]
bad = []


def git(*a):
    return subprocess.run(["git", "-C", lane, *a], capture_output=True, check=False)


def sha(b):
    return hashlib.sha256(b).hexdigest()


r = git("cat-file", "blob", f"{tag}:{path}")
if r.returncode != 0:
    print(f"PREREG tag={tag} path={path} sha256=unread")
    print(f"PIN-NOT-MET the PREREG {path} does not resolve at tag {tag}")
    sys.exit(2)
psha = sha(r.stdout)
print(f"PREREG tag={tag} path={path} sha256={psha}")
try:
    lines = r.stdout.decode("utf-8").splitlines()
except UnicodeDecodeError:
    print("PIN-NOT-MET the PREREG is not UTF-8")
    sys.exit(2)
starts = [i for i, ln in enumerate(lines) if ln.startswith("R8 ")]
if len(starts) != 1:
    print(f"PIN-NOT-MET the PREREG holds {len(starts)} lines starting 'R8 ' (THE PIN TABLE), not one")
    sys.exit(2)
s = starts[0]
e = next((i for i in range(s + 1, len(lines)) if re.match(r"^(R\d+ |=====|PART )", lines[i])), len(lines))
sec = lines[s:e]
n_open = sum("<AT TAG" in ln for ln in sec)
if n_open:
    bad.append(f"R8 still holds {n_open} '<AT TAG' line(s): the pin table is not filled (XB2-T step 1)")
heads = [ln for ln in sec if "PINNED lane head" in ln]
pinned = None
if len(heads) != 1:
    bad.append(f"R8 holds {len(heads)} 'PINNED lane head' lines, not one")
else:
    m = re.search(r"\b([0-9a-f]{40})\s*$", heads[0])
    if not m:
        bad.append("R8's 'PINNED lane head' line ends in no 40-hex commit id")
    else:
        pinned = m.group(1)
hp = git("rev-parse", "HEAD")
head = hp.stdout.decode().strip() if hp.returncode == 0 else ""
if pinned and head != pinned:
    bad.append(f"the lane head {head[:12] or 'unread'} is not the PINNED head {pinned[:12]} the tag lists")
tool_re = re.compile(r"^(eval/tools/xprompt/\S+|eval/tools/xc2/run\.py)$")
listed = {}
for ln in sec:
    toks = ln.split()
    if not toks or not tool_re.match(toks[0]):
        continue
    if len(toks) < 2 or not re.fullmatch(r"[0-9a-f]{64}", toks[-1]):
        bad.append(f"the pin line of {toks[0]} ends in no sha256")
        continue
    if toks[0] in listed and listed[toks[0]] != toks[-1]:
        bad.append(f"{toks[0]} is pinned twice with different sha256")
        continue
    listed[toks[0]] = toks[-1]
lp = git("ls-files", "-z", "--", "eval/tools/xprompt", "eval/tools/xc2/run.py")
tracked = {p for p in lp.stdout.decode("utf-8", "replace").split("\0") if p} if lp.returncode == 0 else set()
if not tracked:
    bad.append("no tool file is tracked at the lane head (git ls-files read nothing)")
for p in sorted(tracked - set(listed)):
    bad.append(f"tool file {p} is tracked but not in the pin table")
for p in sorted(set(listed) - tracked):
    bad.append(f"{p} is in the pin table but not tracked in the lane")
for p in sorted(set(listed) & tracked):
    f = Path(lane, p)
    got = sha(f.read_bytes()) if f.is_file() else None
    if got != listed[p]:
        bad.append(f"{p}: sha256 {got[:12] if got else 'unreadable'} is not the pinned {listed[p][:12]}")
mlines = [ln for ln in sec if "LEGR-MANIFEST.json" in ln]
msha = None
if len(mlines) != 1:
    bad.append(f"R8 holds {len(mlines)} 'LEGR-MANIFEST.json' lines, not one")
else:
    hexes = re.findall(r"\b[0-9a-f]{64}\b", mlines[0])
    if not hexes:
        bad.append("R8's Leg R manifest line holds no sha256")
    else:
        mf = Path(manifest)
        got = sha(mf.read_bytes()) if mf.is_file() else None
        if got != hexes[0]:
            bad.append(f"the Leg R manifest {manifest}: sha256 {got[:12] if got else 'unreadable'} is not the "
                       f"pinned {hexes[0][:12]}")
        msha = hexes[0]
for b in bad:
    print(f"PIN-NOT-MET {b}")
if bad:
    sys.exit(2)
print(f"PINS-OK tag={tag} path={path} prereg_sha256={psha} pinned_head={pinned} tool_files={len(listed)} "
      f"manifest_sha256={msha}")
PY
)

# ------------------------------------------------------------------------------------------------------- the doors
# doors MODE   MODE = enforce | report. Branch and worktree doors always refuse; in report mode the clean-tree, tag and
# pin doors print what they found and go on. Sets PIN_OUT (the parse's output), PREREG_SHA, PINS_STATE.
PIN_OUT=""
PREREG_SHA=unread
PINS_STATE=unchecked
doors() {
  local mode=$1 top br st problems=0
  [ -d "$LANE" ] || refuse "the lane $LANE is not a directory"
  top=$(git -C "$LANE" rev-parse --show-toplevel 2>/dev/null) || top=""
  [ -n "$top" ] && [ "$(cd "$top" && pwd -P)" = "$(cd "$LANE" && pwd -P)" ] \
    || refuse "the lane $LANE is not the top of a git worktree"
  br=$(git -C "$LANE" rev-parse --abbrev-ref HEAD 2>/dev/null) || br=""
  [ "$br" = "$BRANCH" ] || refuse "the lane $LANE is on '${br:-unread}', not on $BRANCH"
  st=$(git -C "$LANE" status --porcelain --untracked-files=no 2>&1) || st="git status failed: $st"
  if [ -n "$st" ]; then
    [ "$mode" = enforce ] && refuse "the lane $LANE has uncommitted tracked changes (a run of record runs committed code)"
    note "NOT-MET the lane has uncommitted tracked changes (reported: stub)"
    problems=1
  fi
  if ! git -C "$LANE" rev-parse -q --verify "refs/tags/$TAG" > /dev/null 2>&1; then
    [ "$mode" = enforce ] && refuse "the tag $TAG is missing (the PREREG is tagged at XB2-T before any launch)"
    note "NOT-MET the tag $TAG is missing (reported: stub)"
    PINS_STATE="NOT-MET (reported: stub; no tag)"
    return 0
  fi
  local rc=0
  PIN_OUT=$("$PY" -I -c "$PINS_PY" "$LANE" "$TAG" "$PREREG_PATH" "$ROOT/legr/local-only/LEGR-MANIFEST.json" 2>&1) \
    || rc=$?
  if [[ $PIN_OUT =~ sha256=([0-9a-f]{64}) ]]; then PREREG_SHA=${BASH_REMATCH[1]}; fi
  if [ "$rc" -ne 0 ]; then
    if [ "$mode" = enforce ]; then
      echo "$PIN_OUT" >&2
      refuse "the PREREG's pin table does not hold for this lane (rc $rc; the PIN-NOT-MET lines above)"
    fi
    echo "$PIN_OUT"
    PINS_STATE="NOT-MET (reported: stub)"
    return 0
  fi
  if [ "$problems" -ne 0 ]; then PINS_STATE="NOT-MET (reported: stub)"; else PINS_STATE=PINS-OK; fi
  return 0
}

# the deployed km.toml against the one at the tag (the tag is on main's records commit, so km.toml there IS the
# deployed file of that hour): information for K-5's values-only case, never a refusal (the tools refuse a moved
# render or an unloadable file; the runbook's L3 runs xp1_pins check and Arms.check under the deployed file)
KMTOML_LINE=""
kmtoml_line() {
  local dep tagk word
  dep=$(sha_file "$MAIN/km.toml")
  if git -C "$LANE" cat-file -e "$TAG:km.toml" 2> /dev/null; then
    tagk=$(git -C "$LANE" cat-file blob "$TAG:km.toml" | sha256sum | cut -c1-64)
  else
    tagk=unread
  fi
  if [ "$tagk" = unread ]; then word=UNREAD
  elif [ "$tagk" = "$dep" ]; then word=SAME
  else word="MOVED (K-5's values-only case: xp1_pins check, Arms.check and the L4 replay must pass; the controller records it)"; fi
  KMTOML_LINE="KMTOML deployed=$dep at_tag=$tagk $word"
}

read_endpoint() {
  local ep
  ep=$("$PY" -I -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["extraction"]["endpoint"])' \
    "$MAIN/km.toml" 2> /dev/null) || ep=""
  [[ $ep =~ ^[A-Za-z0-9._-]+$ ]] || refuse "no [extraction].endpoint readable in the deployed $MAIN/km.toml"
  echo "$ep"
}

read_limit_units() {
  local n
  n=$("$PY" -I -c '
import json, sys
v = json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    v = v[k]
assert isinstance(v, int) and not isinstance(v, bool) and v > 0
print(v)' "$LANE/$RULES_REL" "$LIMIT_UNITS_KEY" 2> /dev/null) || n=""
  [[ $n =~ ^[0-9]+$ ]] || refuse "the rules data $RULES_REL holds no positive integer at $LIMIT_UNITS_KEY (--limit-units N; TASKPLAN 3.4's DRAW BLOCK)"
  echo "$n"
}

# the run root's sitting dir: exists, is a direct child of the run root, named <prefix>-<UTC>
sitting_door() {
  local dir=$1 prefix=$2 name parent rootp
  [ -n "$dir" ] || refuse "no ${prefix}-<UTC> directory named"
  [ -d "$dir" ] || refuse "$dir is not a directory (the runbook makes it: mkdir -m 700)"
  name=$(basename "$dir")
  [[ $name =~ ^${prefix}-[0-9]{8}T[0-9]{6}Z$ ]] || refuse "$dir is not named ${prefix}-<YYYYMMDDTHHMMSSZ>"
  parent=$(cd "$dir/.." && pwd -P)
  [ -d "$ROOT" ] || refuse "the run root $ROOT is not a directory"
  rootp=$(cd "$ROOT" && pwd -P)
  [ "$parent" = "$rootp" ] || refuse "$dir is not directly under the run root $ROOT"
}

# THE S3 DOOR (controller D-1443, DESIGN-S3DOOR recommendation 6; TASKPLAN 3.9 CN-13; its BINDING: D-1449, RV-S3DOOR M2,
# TASKPLAN 3.10 CN-14): S1's FIRST CALL refuses until the S3 door (`python -m xprompt.c3c4 s3door --plan P --rules
# RULES --out $ROOT/s3door-r4`, XB2-E; run of record by XB2-ORCH before the tag, D-1444 step 3) reads OPEN for THIS lane.
# $ROOT/s3door-r4/s3-door.txt (r4) must hold exactly ONE key line (a line starting "XP-S3-DOOR:") that FULLMATCHES
# "XP-S3-DOOR: OPEN"; exactly ONE STAMP line of the four-field form "XP-S3-DOOR STAMP: lane_head <40 hex> rules_sha256
# <64 hex> plan_sha256 <64 hex> material_sha256 <64 hex>" (a malformed STAMP refuses) whose lane_head is the lane's HEAD
# and whose rules_sha256 is the lane rules file's; AND the file must be BYTE-EQUAL to the tagged evidence copy
# `git cat-file blob $TAG:<S3_EVIDENCE>` (an absent tag or path refuses). The door file is deterministic (no time, path
# or host), so a re-run at the same head, rules and material gives the same bytes. Every kind that makes a model call
# (l5 and the record legs, Leg S and Leg R) ENFORCES it (rc 2); stub, dry and check REPORT it NOT-MET, like the pins. A
# CLOSED door (fresh at this head and rules) is an EVAL.32 STOP to the controller: no launch, no re-run to make it open.
S3_EVIDENCE=eval/reports/session-146/xprompt/card/evidence/s3-door.txt
#: r4 (TASKPLAN-XB2R4 CN-15): the r4 door's own dir; r3's $ROOT/s3door is write-once and stays as the r3 record
S3DOOR=$ROOT/s3door-r4
S3_PY=$(cat <<'PY'
import hashlib, re, subprocess, sys
from pathlib import Path

f, head, rules_sha, lane, tag, evidence = Path(sys.argv[1]), *sys.argv[2:7]


def out(word, why, rc):
    print(f"{word} {why}")
    sys.exit(rc)


if not f.is_file():
    out("S3-DOOR-NOT-MET", f"{f} does not exist: the S3 door has not been executed (c3c4 s3door; the runbook's L4.7)", 2)
try:
    data = f.read_bytes()
    lines = data.decode("utf-8").splitlines()
except (OSError, UnicodeDecodeError) as exc:
    out("S3-DOOR-NOT-MET", f"{f} is unreadable ({type(exc).__name__})", 2)
keys = [ln for ln in lines if ln.startswith("XP-S3-DOOR:")]
stamps = [ln for ln in lines if ln.startswith("XP-S3-DOOR STAMP:")]
if len(keys) != 1:
    out("S3-DOOR-NOT-MET", f"{f} holds {len(keys)} key lines (XP-S3-DOOR:), not one", 2)
if len(stamps) != 1:
    out("S3-DOOR-NOT-MET", f"{f} holds {len(stamps)} XP-S3-DOOR STAMP lines, not one", 2)
m = re.fullmatch(
    r"XP-S3-DOOR STAMP: lane_head ([0-9a-f]{40}) rules_sha256 ([0-9a-f]{64}) "
    r"plan_sha256 ([0-9a-f]{64}) material_sha256 ([0-9a-f]{64})",
    stamps[0],
)
if not m:
    out("S3-DOOR-NOT-MET", f"{f}: the STAMP is malformed (not 'lane_head <40 hex> rules_sha256 <64 hex> "
        "plan_sha256 <64 hex> material_sha256 <64 hex>')", 2)
stale = []
if m.group(1) != head:
    stale.append(f"lane_head {m.group(1)[:12]} is not the lane's HEAD {head[:12]}")
if m.group(2) != rules_sha:
    stale.append(f"rules_sha256 {m.group(2)[:12]} is not the lane rules file's {rules_sha[:12]}")
if stale:
    out("S3-DOOR-NOT-MET", f"{f} is STALE: " + "; ".join(stale) + " (the door is run at this head and rules)", 2)
if re.fullmatch(r"XP-S3-DOOR: CLOSED( \(.*\))?", keys[0]):
    out("S3-DOOR-CLOSED", f"{keys[0]} (an EVAL.32 STOP to the controller: no launch, no re-run of the door)", 3)
if keys[0] != "XP-S3-DOOR: OPEN":
    out("S3-DOOR-NOT-MET", f"the key line does not read exactly 'XP-S3-DOOR: OPEN': {keys[0][:120]!r}", 2)
r = subprocess.run(["git", "-C", lane, "cat-file", "blob", f"{tag}:{evidence}"], capture_output=True, check=False)
if r.returncode != 0:
    out("S3-DOOR-NOT-MET", f"the tagged evidence copy {tag}:{evidence} does not resolve (an absent tag or path)", 2)
if r.stdout != data:
    out("S3-DOOR-NOT-MET", f"{f} is not byte-equal to the tagged evidence copy {tag}:{evidence} "
        f"(sha256 {hashlib.sha256(data).hexdigest()[:12]} vs {hashlib.sha256(r.stdout).hexdigest()[:12]})", 2)
out("S3-DOOR", f"OPEN lane_head={head} rules_sha256={rules_sha} plan_sha256={m.group(3)} "
    f"material_sha256={m.group(4)} sha256={hashlib.sha256(data).hexdigest()} (= {tag}:{evidence})", 0)
PY
)
S3_STATE=unchecked
S3_RC=2
# s3_door MODE   enforce: refuse (rc 2) unless OPEN and bound; report: print and go on. Sets S3_STATE, S3_RC.
s3_door() {
  local mode=$1 head rules_sha out rc=0
  head=$(git -C "$LANE" rev-parse HEAD 2> /dev/null) || head=unread
  if [ -r "$LANE/$RULES_REL" ]; then rules_sha=$(sha_file "$LANE/$RULES_REL"); else rules_sha=unread; fi
  out=$("$PY" -I -c "$S3_PY" "$S3DOOR/s3-door.txt" "$head" "$rules_sha" "$LANE" "$TAG" "$S3_EVIDENCE" 2>&1) \
    || rc=$?
  S3_RC=$rc
  if [ "$rc" -eq 0 ]; then
    S3_STATE="OPEN (lane_head $head, rules_sha256 $rules_sha; byte-equal to the tagged evidence copy)"
    return 0
  fi
  S3_STATE="NOT-MET: $out"
  if [ "$mode" = enforce ]; then
    refuse "the S3 door does not read OPEN for this lane (D-1443, D-1449; a model call waits on it): $out"
  fi
  note "NOT-MET the S3 door (reported: no model call here): $out"
}

# ------------------------------------------------------------------------------------------------ the launch verbs
launch() {
  local kind=$1 leg=$2 dir=$3 mode=""
  shift 3
  local print_only=0 extra=()
  if [ "$kind" = stub ]; then mode=$leg; leg=R; fi
  while [ $# -gt 0 ]; do
    case "$1" in
      --print-only) print_only=1; shift ;;
      --) shift
          [ "$kind" = stub ] || refuse "a $kind leg takes no extra argument: its argv is the contract's (TASKPLAN 3.5)"
          extra=("$@"); break ;;
      *) refuse "unknown argument '$1' (a $kind leg takes only --print-only)" ;;
    esac
  done
  case "$leg" in S-T|S-X|R) ;; *) refuse "leg '$leg': one of S-T, S-X, R" ;; esac
  if { [ "$kind" = record ] || [ "$kind" = l5 ]; } && [ "$leg" != R ]; then
    refuse "under r4 ($TAG; TASKPLAN-XB2R4 CN-15) Leg S's runs of record stand from the r3 sitting: no $kind leg $leg is launched (Leg R alone runs)"
  fi
  if [ "$kind" = dry ] && [ "$leg" = R ]; then
    refuse "Leg R has no xc2-style dry run: its zero-call check is \`legr plan\` (the runbook's L4)"
  fi
  if [ "$kind" = stub ]; then
    case " $STUB_MODES " in *" $mode "*) ;; *) refuse "stub mode '$mode': one of $STUB_MODES" ;; esac
  fi
  local prefix=s1
  [ "$kind" = l5 ] && prefix=l5
  [ "$kind" = stub ] && prefix=stub
  if [ "$kind" = stub ]; then doors report; else doors enforce; fi
  if [ "$kind" = record ] || [ "$kind" = l5 ]; then s3_door enforce; else s3_door report; fi
  sitting_door "$dir" "$prefix"
  local run
  run="$(cd "$dir" && pwd -P)/$leg"
  [ ! -e "$run" ] || refuse "$run exists: a leg dir is never reused (a re-run is a NEW sitting dir)"
  [ -r "$ENVF" ] || refuse "the env file $ENVF is not readable (the leg loads it in a fresh shell, BG.09)"
  [ -r "$MAIN/km.toml" ] || refuse "the deployed km.toml $MAIN/km.toml is not readable"
  [ -r "$LANE/$ARMS_REL" ] || refuse "the arm file $LANE/$ARMS_REL is not readable"
  local regdir
  regdir=$(dirname "$REG")
  [ -d "$regdir" ] && [ -w "$regdir" ] || refuse "the register's directory $regdir is not writable"
  [ ! -e "$REG" ] || [ -w "$REG" ] || refuse "the register $REG is not writable"
  local ep argv=() spent=""
  ep=$(read_endpoint)
  if [ "$kind" = record ] || [ "$kind" = l5 ]; then ceiling_door; fi
  if [ "$kind" != stub ]; then
    # the runtime call doors of xc2.run (arm mode) and legr run (card m8) count from --spent: read FRESH here, just
    # before this launch, in the unit of `spent` (final chat-route ledger rows, each once; RV1 M2 / D-1386)
    spent=$(count_spent)
  fi
  case "$leg" in
    S-T|S-X)
      local arm=${leg#S-}
      argv=("$PY" -m xc2.run run --model "$ep" --label "$leg" --reps 2 --out "$run/out"
            --arm-file "$LANE/$ARMS_REL" --arm "$arm" --deployed-toml "$MAIN/km.toml"
            --prereg-tag "$TAG" --prereg-path "$PREREG_PATH" --spent "$spent")
      if [ "$kind" = l5 ]; then
        local n
        n=$(read_limit_units)
        argv+=(--limit-units "$n")
      fi
      if [ "$kind" = dry ]; then argv+=(--dry-run); fi
      ;;
    R)
      [ -r "$LANE/$RULES_REL" ] || refuse "the rules data $LANE/$RULES_REL is not readable"
      [ -r "$ROOT/legr/local-only/LEGR-MANIFEST.json" ] \
        || refuse "the Leg R manifest $ROOT/legr/local-only/LEGR-MANIFEST.json is not readable"
      argv=("$PY" -m xprompt.legr run --manifest "$ROOT/legr/local-only/LEGR-MANIFEST.json"
            --arm-file "$LANE/$ARMS_REL" --rules "$LANE/$RULES_REL" --out "$run/out"
            --deployed-toml "$MAIN/km.toml")
      if [ "$kind" != stub ]; then argv+=(--prereg-tag "$TAG" --prereg-path "$PREREG_PATH" --spent "$spent"); fi
      if [ "$kind" = l5 ]; then argv+=(--limit-docs 1); fi
      if [ "$kind" = stub ]; then argv+=(--dry-run "$mode" "${extra[@]}"); fi
      ;;
  esac
  kmtoml_line
  local record="a run OF RECORD (pins enforced)"
  [ "$kind" = l5 ] && record="L5 throwaway: live calls, NOT A READING (--limit-*), its calls count in the call door"
  [ "$kind" = stub ] && record="NOT A RUN OF RECORD: the stub (no model call); pins $PINS_STATE"
  [ "$kind" = dry ] && record="the ZERO-CALL dry run of the exact argv the leg of record will run (xc2.run --dry-run)"
  if [ "$print_only" = 1 ]; then
    [ -n "$PIN_OUT" ] && echo "$PIN_OUT"
    note "$KMTOML_LINE"
    note "PRINT-ONLY $kind leg $leg -> $run ($record); nothing made, launched or registered"
    note "ENV loads $ENVF; KM_TOML=$MAIN/km.toml KM_GATEWAY_LEDGER_REFUSE_DEFAULT=1 PYTHONPATH=$LANE/src:$LANE/eval/tools; unset KM_EXTRACT_ENDPOINT KM_WORKER_INSTANCE KM_SYSTEM_PHASE; cwd $run"
    note "ARGV $(printf '%q ' "${argv[@]}")"
    return 0
  fi
  if [ "$kind" = dry ]; then
    # in the FOREGROUND, the operator's shell env (U1 loaded the env file), nothing made: xc2.run --dry-run writes nothing
    note "$KMTOML_LINE"
    note "DRY $leg ($record): $(printf '%q ' "${argv[@]}")"
    local drc=0
    (cd "$dir" && unset KM_EXTRACT_ENDPOINT KM_WORKER_INSTANCE KM_SYSTEM_PHASE \
      && KM_TOML="$MAIN/km.toml" KM_GATEWAY_LEDGER_REFUSE_DEFAULT=1 PYTHONPATH="$LANE/src:$LANE/eval/tools" "${argv[@]}") \
      || drc=$?
    [ ! -e "$run" ] || { echo "XB2-LAUNCH DRY made $run: read it (a dry run must write nothing)" >&2; exit 3; }
    note "DRY $leg rc=$drc"
    exit "$drc"
  fi
  # ---- from here things are made: the leg dir first (mkdir fails on a race: never reused)
  mkdir -m 700 "$run" || refuse "cannot make $run"
  mkdir -m 700 "$run/out" "$run/out/local-only"
  cp "$SELF" "$run/launcher.sh"
  cat > "$run/leg.sh" <<'LEG'
#!/usr/bin/env bash
# leg.sh — THE STAMPED COPY of one xprompt S1 leg's runline, written by xb2_launch.sh (BG.05). Never edited: a fix is a
# NEW sitting dir. argv: RUN LANE ENVF MAIN CMD... ; no `set -e`: the rc file must always be written.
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
  if ! "$MAIN/.venv/bin/km" serve-arrangement show --json > "$run/arrangement-at-launch.json" 2> /dev/null; then
    echo "arrangement unread at launch" > "$run/arrangement-at-launch.json"
    note "NOTE the serve arrangement was unread at launch (km serve-arrangement show --json failed): the tool sizes its width from the arrangement itself and refuses if it cannot (PLANE.01); L2.1 holds the operator's read"
  fi
  {
    echo "leg $leg"
    echo "kind $kind ($record)"
    echo "lane $LANE"
    echo "lane_head $(git -C "$LANE" rev-parse HEAD)"
    echo "lane_dirty $(git -C "$LANE" status --porcelain --untracked-files=no | wc -l)"
    echo "prereg_tag $TAG"
    echo "prereg_path $PREREG_PATH"
    echo "prereg_sha256 $PREREG_SHA"
    echo "pins $PINS_STATE"
    echo "s3door $S3_STATE"
    if [ -f "$S3DOOR/s3-door.txt" ]; then
      echo "s3door_sha256 $(sha_file "$S3DOOR/s3-door.txt") $S3DOOR/s3-door.txt"
    else
      echo "s3door_sha256 absent"
    fi
    echo "deployed_toml $MAIN/km.toml"
    echo "$KMTOML_LINE"
    echo "endpoint $ep (the deployed [extraction].endpoint, read at launch)"
    echo "arrangement $(sha_file "$run/arrangement-at-launch.json") arrangement-at-launch.json (read at launch)"
    echo "argv $(printf '%q ' "${argv[@]}")"
    echo "launcher $(sha_file "$run/launcher.sh") launcher.sh"
    echo "leg_sh $(sha_file "$run/leg.sh") leg.sh"
    echo "env_file $ENVF (loaded by leg.sh; never printed)"
    git -C "$LANE" ls-files -z -- eval/tools/xprompt eval/tools/xc2/run.py \
      | while IFS= read -r -d '' f; do echo "tool $(sha_file "$LANE/$f") $f"; done
    echo "launched $(utc)"
  } > "$run/stamp.txt"
  [ -n "$PIN_OUT" ] && echo "$PIN_OUT"
  note "$KMTOML_LINE"
  # registered BEFORE the launch: a launched leg is never unregistered (a failed start reads DEAD in check_live_runs)
  local name
  name="s146-xb2-$(basename "$dir")-$leg"
  echo "$name $run/child.pid $run/out/local-only/console.txt xprompt S1 $kind leg $leg, launched $(utc), ends when $run/rc appears" >> "$REG"
  export XB2_LAUNCH_PREREG_TAG=$TAG XB2_LAUNCH_PREREG_PATH=$PREREG_PATH XB2_LAUNCH_PREREG_SHA256=$PREREG_SHA
  setsid nohup bash "$run/leg.sh" "$run" "$LANE" "$ENVF" "$MAIN" "${argv[@]}" > /dev/null 2>&1 < /dev/null &
  local i
  for i in $(seq 1 100); do
    if [ -s "$run/child.pid" ]; then break; fi
    sleep 0.1
  done
  if [ ! -s "$run/child.pid" ]; then
    echo "XB2-LAUNCH NOT CONFIRMED: no child.pid in $run after 10 s; read $run/out/local-only/console.txt and $run/rc (registered as $name)" >&2
    exit 1
  fi
  note "LAUNCHED $kind leg $leg child pid $(cat "$run/child.pid") run $run ($record)"
  note "registered: $name in $REG"
  note "poll (<= 9 min a wait, BG.07): test -e $run/rc && cat $run/rc; then: bash $SELF unregister $run"
}

# ---------------------------------------------------------------------------------------------- the other verbs
cmd_check() {
  local decisions=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --decisions) [ $# -ge 2 ] || refuse "--decisions needs a file"; decisions=$2; shift 2 ;;
      *) refuse "unknown argument '$1' (check takes only --decisions FILE)" ;;
    esac
  done
  doors enforce
  echo "$PIN_OUT"
  kmtoml_line
  note "$KMTOML_LINE"
  if [ -n "$decisions" ]; then
    [ -r "$decisions" ] || refuse "the decisions file $decisions is not readable"
    [[ $PREREG_SHA =~ ^[0-9a-f]{64}$ ]] || refuse "the PREREG's sha256 is unread"
    local n
    n=$(grep -c -F "${PREREG_SHA:0:16}" "$decisions") || n=0
    [ "$n" -ge 1 ] || refuse "the PREREG's sha256 (${PREREG_SHA:0:16}...) is in no line of $decisions (the D-row of XB2-T step 3)"
    note "PREREG-DROW-OK ${PREREG_SHA:0:16} found in $n line(s) of $decisions"
  fi
  s3_door report
  [ "$S3_RC" -ne 0 ] || note "S3-DOOR $S3_STATE"
  note "CHECK-OK lane $LANE on $BRANCH, clean, at the PINNED head; tag $TAG; nothing made (the S3 door is enforced at each calling leg)"
}

cmd_identity() {
  local out=${1:-} against=$B6_JSON
  [ -n "$out" ] || refuse "identity needs OUT (a new file)"
  shift
  while [ $# -gt 0 ]; do
    case "$1" in
      --against) [ $# -ge 2 ] || refuse "--against needs a file"; against=$2; shift 2 ;;
      *) refuse "unknown argument '$1' (identity takes only --against FILE)" ;;
    esac
  done
  [ ! -e "$out" ] || refuse "$out exists: an identity record is never overwritten"
  [ -d "$(dirname "$out")" ] || refuse "the directory of $out does not exist"
  [ -r "$against" ] || refuse "the reference identity $against is not readable"
  [ -r "$MAIN/km.toml" ] || refuse "the deployed km.toml $MAIN/km.toml is not readable"
  local rc=0
  KM_TOML="$MAIN/km.toml" PYTHONPATH="$LANE/src" "$PY" -c '
import json, sys, tomllib
from datetime import UTC, datetime
from pathlib import Path

out, against, toml = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
try:
    ep = tomllib.loads(toml.read_text(encoding="utf-8"))["extraction"]["endpoint"]
    ref = json.loads(against.read_text(encoding="utf-8"))
except Exception as exc:  # noqa: BLE001
    print(f"XB2-IDENTITY REFUSED the endpoint or the reference is unreadable ({type(exc).__name__})")
    sys.exit(2)
ident = ref.get("identity") if isinstance(ref, dict) else None
prior = ident.get("before") if isinstance(ident, dict) and "before" in ident else ident
if not isinstance(prior, dict):
    print(f"XB2-IDENTITY REFUSED {against} holds no identity record (B6 shape identity.before, or this verb'"'"'s)")
    sys.exit(2)
from km.common.config import load_config
from km.common.serving import SERVE_IDENTITY_COMPARED_FIELDS, compare_serve_identity, engine_serve_identity

cfg = load_config()
live = engine_serve_identity(ep, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)
changed, unread = compare_serve_identity(prior, live)
if not isinstance(live, dict) or not live.get("served_id") or not live.get("root") or unread:
    verdict, rc = "UNREAD", 4
elif changed:
    verdict, rc = "CHANGED", 5
else:
    verdict, rc = "SAME", 0
rec = {"schema": "xb2-identity/1", "endpoint": ep, "identity": live, "against": str(against),
       "changed": changed, "unread": unread, "verdict": verdict,
       "read_at": datetime.now(UTC).isoformat(timespec="seconds")}
out.write_text(json.dumps(rec, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
for k in SERVE_IDENTITY_COMPARED_FIELDS:
    print(f"IDENTITY {ep} {k}={json.dumps((live or {}).get(k), default=str)} (compared; reference "
          f"{json.dumps(prior.get(k), default=str)})")
for k in sorted(set(live or {}) - set(SERVE_IDENTITY_COMPARED_FIELDS)):
    print(f"IDENTITY {ep} {k}={json.dumps(live[k], sort_keys=True, default=str)} (report-only)")
print(f"XB2-IDENTITY {verdict} endpoint={ep} changed={json.dumps(changed, default=str)} unread={unread} "
      f"against={against} out={out}")
sys.exit(rc)' "$out" "$against" "$MAIN/km.toml" || rc=$?
  exit "$rc"
}

# rundir LEGDIR LABEL -> the one LEGDIR/out/local-only/LABEL/<id>/ holding a run.json (a run dir, TASKPLAN 3.2) or a
# leg.json (Leg R's leg dir). Labels: S-T, S-X (xc2.run); R (the leg dir), R-T1, R-X, R-T2 (legr_run's run dirs)
find_rundir() {
  local legdir=$1 label=$2 found=() d
  for d in "$legdir"/out/local-only/"$label"/*/; do
    if [ -f "$d/run.json" ] || [ -f "$d/leg.json" ]; then found+=("${d%/}"); fi
  done
  if [ "${#found[@]}" -ne 1 ]; then
    echo "XB2-LAUNCH REFUSED $legdir/out/local-only/$label/ holds ${#found[@]} dirs with a run.json or leg.json, not one" >&2
    return 2
  fi
  echo "${found[0]}"
}

cmd_rundir() {
  [ $# -eq 2 ] || refuse "rundir needs LEGDIR LABEL"
  local d rc=0
  d=$(find_rundir "$1" "$2") || rc=$?
  [ "$rc" -eq 0 ] || exit 2
  echo "$d"
}

# spent: the CALLS this test already made at its run roots (l5-*, s1-*; stub-* makes none), the figure `legr plan
# --spent` takes and S2 reports against the rules data's call_ceiling.approved_calls (R-146-37; m19). Review RV1 M2 / D-1386: a call = a FINAL ledger row on
# a chat route, counted ONCE: legr_run writes the process ledger under the LEG dir AND a copy of each run's share as
# <run dir>/gateway-ledger/<day>/legr-split.jsonl, so every legr-split.jsonl is skipped; retried attempts (non-final rows)
# are printed beside, not counted. CI-10: production's empty-length defence (llm.py generate_verbose, D-IMPL-13) sends a
# SECOND request for one client call, booked as a second final row: a real request, so it COUNTS; the figure printed
# beside the total is the final chat rows less the rows of every leg's <run id>.calls.jsonl (one row a client call;
# XB2-C's ledger_check rule), "unread" when no calls file exists or the difference is negative. Files under a sitting's
# OWN local-only/ (L4.5's replay on a recording stub writes calls.jsonl with no ledger; L5's reads) are not read: they
# carry no model call (seen on the real root: 5,747 stub calls rows there made the figure read "unread"). stdout: the
# count only.
SPENT_PY=$(cat <<'PY'
import json, sys
from pathlib import Path

root = Path(sys.argv[1])
final = attempts = files = skipped = bad = calls = calls_files = aside = 0
dirs = sorted(d for pat in ("l5-*", "s1-*") for d in root.glob(pat) if d.is_dir())
for d in dirs:
    for f in sorted(d.rglob("*.jsonl")):
        if f.relative_to(d).parts[0] == "local-only":
            # the sitting's own local-only (L4.5's arm-T replay on a recording STUB, L5's reads): no model call
            aside += 1
            continue
        if f.name.endswith(".calls.jsonl"):
            calls_files += 1
            calls += sum(1 for ln in f.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())
            continue
        if "gateway-ledger" not in f.parts:
            continue
        if f.name == "legr-split.jsonl":
            skipped += 1
            continue
        files += 1
        for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
            except ValueError:
                bad += 1
                continue
            if not isinstance(r, dict) or "chat" not in str(r.get("route") or ""):
                continue
            attempts += 1
            if r.get("final"):
                final += 1
retries = final - calls if calls_files and final >= calls else "unread"
print(
    f"XB2-LAUNCH SPENT {final} calls (final chat-route ledger rows, each counted once) in {files} ledger file(s) under "
    f"{root}/l5-* and s1-*; legr-split.jsonl copies skipped {skipped}; chat attempts {attempts} (retried attempts "
    f"{attempts - final}, not counted); empty_length_retries {retries} (counted: real requests; final rows less "
    f"{calls} rows of {calls_files} calls.jsonl file(s) of the legs); unparsable ledger lines {bad}; files under a "
    f"sitting's own local-only/ (the stub replay, the reads; no model call) not read {aside}",
    file=sys.stderr,
)
print(final)
PY
)
# THE CALL CEILING, REACHED (card 4.2 row 25; rules call_ceiling.runtime): a leg whose runtime door refused a call ends
# exit 3 with run.json "incomplete" true (xc2.run) or leg.json call_ceiling.reached true (legr_run). The launcher
# REPORTS the count (`unregister`, and this door) and NEVER re-launches: while any run.json / leg.json under the run
# root's l5-* / s1-* says so, `leg` and `l5` refuse (the count goes to the owner, OWN.01; more calls = his word and a
# new PREREG revision of the rules data's approved_calls).
CEIL_PY=$(cat <<'PY'
import json, sys
from pathlib import Path

hits = []
for base in sys.argv[1:]:
    for f in sorted(Path(base).rglob("*.json")):
        if f.name not in ("run.json", "leg.json"):
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict):
            continue
        cc = d.get("call_ceiling") if isinstance(d.get("call_ceiling"), dict) else {}
        if d.get("incomplete") is True or cc.get("reached") is True:
            hits.append(
                f"CALL-CEILING-REACHED {f} total={cc.get('total')} approved={cc.get('approved')} "
                f"refused_calls={cc.get('refused_calls')} overshoot={cc.get('overshoot')}"
            )
for h in hits:
    print(h)
sys.exit(4 if hits else 0)
PY
)
ceiling_door() {
  local dirs=() d out rc=0
  for d in "$ROOT"/l5-* "$ROOT"/s1-*; do [ -d "$d" ] && dirs+=("$d"); done
  [ "${#dirs[@]}" -eq 0 ] && return 0
  out=$("$PY" -I -c "$CEIL_PY" "${dirs[@]}" 2>&1) || rc=$?
  if [ "$rc" -eq 4 ]; then
    echo "$out" >&2
    refuse "the call ceiling was REACHED (the lines above: the count): the launcher never re-launches; the count goes to the owner (OWN.01)"
  fi
  [ "$rc" -eq 0 ] || refuse "the call-ceiling scan failed (rc $rc): $out"
}

count_spent() {
  [ -d "$ROOT" ] || refuse "the run root $ROOT is not a directory"
  local n rc=0
  n=$("$PY" -I -c "$SPENT_PY" "$ROOT") || rc=$?
  [ "$rc" -eq 0 ] && [[ $n =~ ^[0-9]+$ ]] || refuse "the ledger count failed (rc $rc)"
  echo "$n"
}

cmd_spent() {
  [ $# -eq 0 ] || refuse "spent takes no argument"
  count_spent
}

# redo LEGDIR: Leg R's end-of-leg counts (PREREG r4 R11.2 (f), card 4.2 row 15 clause (f): "printed by the leg (leg.json
# redo block; the LEGR REDO line) and restated with the S2 report and in every relay"), COUNTS ONLY, read from the leg
# dir's leg.json (LEGDIR/out/local-only/R/<leg id>/leg.json): the redo block (used and its limits; per run and per arm
# the redos, the discarded attempts' calls and their window-ended calls; the outcome classes; the ledger-backed rows) and
# the calls over 300 s per run and arm, delivered and lost (XB2-B's key LONG_CALLS_KEY beside "redo"; only its numeric
# leaves are printed). The units list (document ids) is never printed. rc 0 read; 2 no leg.json / a block absent.
LONG_CALLS_KEY=long_calls
REDO_PY=$(cat <<'PY'
import json, sys
from collections import Counter
from pathlib import Path

f, long_key = Path(sys.argv[1]), sys.argv[2]
try:
    leg = json.loads(f.read_text(encoding="utf-8"))
except (OSError, ValueError) as exc:
    print(f"XB2-REDO REFUSED {f} is unreadable ({type(exc).__name__})")
    sys.exit(2)


def numeric(x):
    """Only dicts of numbers (counts) survive: strings and lists (ids, labels) are dropped."""
    if isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return x
    if isinstance(x, dict):
        kept = {str(k): numeric(v) for k, v in x.items()}
        kept = {k: v for k, v in kept.items() if v is not None}
        return kept or None
    return None


rb = leg.get("redo")
bad = []
if not isinstance(rb, dict):
    bad.append("no 'redo' block in leg.json")
else:
    print(f"XB2-REDO used={rb.get('used')} per_unit_max={rb.get('per_unit_max')} per_leg_max={rb.get('per_leg_max')} "
          f"ledger_backed_rows={rb.get('ledger_backed_rows')} backing_records={rb.get('backing_records')} "
          f"discarded_attempts={rb.get('discarded_attempts')}")
    for side in ("by_run", "by_arm"):
        for k, v in sorted((numeric(rb.get(side)) or {}).items()):
            print(f"XB2-REDO {side} {k} {json.dumps(v, sort_keys=True)}")
    units = rb.get("units") if isinstance(rb.get("units"), list) else []
    outcomes = Counter(str(u.get("outcome")) for u in units if isinstance(u, dict))
    print(f"XB2-REDO outcomes {json.dumps(dict(sorted(outcomes.items())), sort_keys=True)} (units {len(units)}; ids not printed)")
lc = leg.get(long_key)
if not isinstance(lc, dict):
    bad.append(f"no '{long_key}' block in leg.json (the calls over 300 s per run and arm, delivered and lost)")
else:
    for k, v in sorted((numeric(lc) or {}).items()):
        print(f"XB2-LONG-CALLS {k} {json.dumps(v, sort_keys=True)}")
for b in bad:
    print(f"XB2-REDO ABSENT {b}")
sys.exit(2 if bad else 0)
PY
)
cmd_redo() {
  [ $# -eq 1 ] || refuse "redo needs LEGDIR (a Leg R leg dir: \$S/R or \$T5/R)"
  local legdir=$1 d rc=0
  d=$(find_rundir "$legdir" R) || rc=$?
  [ "$rc" -eq 0 ] || refuse "no single Leg R leg dir with a leg.json under $legdir/out/local-only/R/"
  rc=0
  "$PY" -I -c "$REDO_PY" "$d/leg.json" "$LONG_CALLS_KEY" || rc=$?
  exit "$rc"
}

# s3door: L4's read of the S3 door with the legs' own code: rc 0 OPEN and bound (head, rules, the tagged evidence copy);
# 3 CLOSED (an EVAL.32 STOP); 2 missing (the runbook's L4.7 re-runs it), stale, malformed or not the tagged copy (STOP)
cmd_s3door() {
  [ $# -eq 0 ] || refuse "s3door takes no argument (it reads $S3DOOR/s3-door.txt)"
  local rc=0
  s3_door report > /dev/null || rc=$?
  if [ "$S3_RC" -eq 0 ]; then note "S3-DOOR $S3_STATE"; exit 0; fi
  echo "XB2-LAUNCH S3-DOOR ${S3_STATE}"
  exit "$S3_RC"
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
  local cout crc=0
  cout=$("$PY" -I -c "$CEIL_PY" "$legdir" 2>&1) || crc=$?
  if [ "$crc" -eq 4 ]; then
    echo "$cout"
    note "CALL CEILING REACHED by this leg (exit 3, incomplete): the count above goes to the owner (OWN.01); NEVER re-launch: every further leg / l5 launch refuses"
  fi
}

# reads ROOT: L5's BG.17 duty on the throwaway outputs (and XB2-I's on the stub's): every read tool of TASKPLAN 3.5,
# with --not-a-reading, on the real output, every output under ROOT/local-only/reads/ (0700; LANE.09: the detail files
# hold cluster ids, and legr_score refuses an output outside a local-only dir). L5 checks that the read chain RUNS END
# TO END, not that it reads: a NO READING on size is expected there. THE STEP RULE (controller D-1384), with the fields
# read from the tools themselves (legr_score.py, margins.py, legs_bounds.py, c3c4.py, verdict.py, sidefile.py):
#   every one of them exits 0 having written its --out, or 2 on a door refusal having written NOTHING (each writes only
#   after its build succeeded); a NO READING is a WORD inside a written output: verdict s2's top-level "word" (decide_s2:
#   HARM | MIXED | NO GAIN | NO READING | PROCEED); measures / margins / bounds / window carry no top-level NO READING
#   (their "stamp" NOT A READING is the --not-a-reading stamp, not a NO READING). So a step is
#   PASS        rc 0 and its expected output written and parsable (derive: one *.derived.jsonl in its run dir);
#   NO-READING  rc 0, 2 or 3 and its expected output written, parsable, with top-level word / stage_word NO READING;
#   FAILED      any rc other than 0 / 2 / 3, a traceback, an argparse usage error, the output missing or unparsable or
#               not a JSON object, a top-level "void" or a VOID run (runs.<role>.void), or rc 2 / 3 without a NO
#               READING output (a refusal: none of these tools writes an output when it refuses).
# READS-OK when no step FAILED (the NO-READING steps listed); READS-FAILED (the failing steps) exit 3 otherwise.
STEP_PY=$(cat <<'PY'
import json, sys
from pathlib import Path

rc, kind, target = int(sys.argv[1]), sys.argv[2], Path(sys.argv[3])


def say(word, why):
    print(f"{word} ({why})")
    sys.exit(0)


if rc not in (0, 2, 3):
    say("FAILED", f"rc {rc}")
if kind == "derive":
    files = sorted(target.glob("*.derived.jsonl"))
    if rc != 0:
        say("FAILED", f"rc {rc}: derive refused")
    if len(files) != 1:
        say("FAILED", f"{len(files)} *.derived.jsonl in the run dir, not one")
    try:
        for ln in files[0].read_text(encoding="utf-8").splitlines():
            if ln.strip():
                json.loads(ln)
    except (OSError, ValueError) as exc:
        say("FAILED", f"{files[0].name} unparsable ({type(exc).__name__})")
    say("PASS", f"{files[0].name} written")
if not target.is_file():
    say("FAILED", f"rc {rc}, no {target.name} written (a refusal writes none)")
try:
    doc = json.loads(target.read_text(encoding="utf-8"))
except (OSError, ValueError) as exc:
    say("FAILED", f"{target.name} unparsable ({type(exc).__name__})")
if not isinstance(doc, dict):
    say("FAILED", f"{target.name} is not a JSON object")
runs = doc.get("runs") if isinstance(doc.get("runs"), dict) else {}
if doc.get("void") or any(isinstance(v, dict) and v.get("void") for v in runs.values()):
    say("FAILED", f"{target.name} carries a VOID status")
word = doc.get("word", doc.get("stage_word"))
if word == "NO READING":
    say("NO-READING", f"{target.name} word NO READING, rc {rc}")
if rc != 0:
    say("FAILED", f"rc {rc} and {target.name} carries no NO READING word")
say("PASS", f"{target.name} written" + (f", word {word}" if word else ""))
PY
)
READS_FAILED=()
READS_NOREAD=()
# read_step DIR NAME KIND TARGET CMD...   KIND file (TARGET = the expected output) | derive (TARGET = the run dir)
read_step() {
  local dir=$1 name=$2 kind=$3 target=$4
  shift 4
  local rc=0
  (cd "$dir" && KM_TOML="$MAIN/km.toml" PYTHONPATH="$LANE/src:$LANE/eval/tools" "$@") \
    > "$dir/$name.out" 2> "$dir/$name.err" || rc=$?
  local word
  word=$("$PY" -I -c "$STEP_PY" "$rc" "$kind" "$target" 2>&1) || word="FAILED (the step classifier itself failed)"
  if grep -q -F 'Traceback (most recent call last)' "$dir/$name.err" "$dir/$name.out"; then word="FAILED (traceback)"; fi
  if grep -q -E '^usage: ' "$dir/$name.err"; then word="FAILED (ARGV: an argparse usage error, the line no longer fits the tool)"; fi
  case "$word" in
    PASS*) ;;
    NO-READING*) READS_NOREAD+=("$name") ;;
    *) READS_FAILED+=("$name") ;;
  esac
  echo "READ $name rc=$rc $word" | tee -a "$dir/READS.txt"
}

cmd_reads() {
  [ $# -eq 1 ] || refuse "reads needs ROOT (an l5-<UTC> or stub-<UTC> dir under the run root)"
  local root=$1 base kind
  base=$(basename "$root")
  case "$base" in l5-*) kind=l5 ;; stub-*) kind=stub ;; *) refuse "reads runs on an l5-* or stub-* dir only (never on a sitting of record: S2 is its own step)" ;; esac
  sitting_door "$root" "$kind"
  local out="$root/local-only/reads"
  [ ! -e "$out" ] || refuse "$out exists"
  local rules="$LANE/$RULES_REL" man="$ROOT/legr/local-only/LEGR-MANIFEST.json" toml="$MAIN/km.toml"
  local st="" sx="" t1="" x="" t2="" rc=0 withs=0
  if [ "$kind" = l5 ]; then
    # r4 (CN-15): an l5 root holds Leg R alone (Leg S stands from r3); with both Leg S legs present the whole chain runs
    if [ -d "$root/S-T" ] && [ -d "$root/S-X" ]; then
      withs=1
      st=$(find_rundir "$root/S-T" S-T) || rc=$?
      sx=$(find_rundir "$root/S-X" S-X) || rc=$?
    elif [ -d "$root/S-T" ] || [ -d "$root/S-X" ]; then
      refuse "$root holds one Leg S leg, not both or none"
    fi
  fi
  t1=$(find_rundir "$root/R" R-T1) || rc=$?
  x=$(find_rundir "$root/R" R-X) || rc=$?
  t2=$(find_rundir "$root/R" R-T2) || rc=$?
  [ "$rc" -eq 0 ] || refuse "the run dirs are not all present (the REFUSED lines above; Leg R's labels R-T1 | R-X | R-T2)"
  [ -d "$root/local-only" ] || mkdir -m 700 "$root/local-only"
  mkdir -m 700 "$out"
  local d
  if [ "$kind" = l5 ] && [ "$withs" -eq 0 ]; then
    echo "READ leg-S NOT RUN: $root holds no Leg S leg (r4: Leg S's runs of record stand from r3); derive S-T / S-X, bounds and verdict are not run here" | tee -a "$out/READS.txt"
  fi
  if [ "$withs" -eq 1 ]; then
    read_step "$out" derive-S-T derive "$st" "$PY" -m xprompt.sidefile derive --run-dir "$st" --dataset xc2-ds1 --deployed-toml "$toml"
    read_step "$out" derive-S-X derive "$sx" "$PY" -m xprompt.sidefile derive --run-dir "$sx" --dataset xc2-ds1 --deployed-toml "$toml"
  fi
  for d in T1 X T2; do
    local rd=$t1
    [ "$d" = X ] && rd=$x
    [ "$d" = T2 ] && rd=$t2
    read_step "$out" "derive-$d" derive "$rd" "$PY" -m xprompt.sidefile derive --run-dir "$rd" --manifest "$man" --deployed-toml "$toml"
  done
  read_step "$out" measures file "$out/measures.json" "$PY" -m xprompt.legr_score measures --runs "$t1" "$t2" "$x" --manifest "$man" \
    --out "$out/measures.json" --not-a-reading
  read_step "$out" margins file "$out/margins.json" "$PY" -m xprompt.margins --measures "$out/measures.json" --rules "$rules" \
    --out "$out/margins.json" --not-a-reading
  read_step "$out" window file "$out/window.json" "$PY" -m xprompt.c3c4 window --t1 "$t1" --t2 "$t2" --manifest "$man" \
    --margins "$out/margins.json" --rules "$rules" --out "$out/window.json" --not-a-reading
  if [ "$withs" -eq 1 ]; then
    read_step "$out" bounds file "$out/legs-bounds.json" "$PY" -m xprompt.legs_bounds --t "$st" --x "$sx" --cache "$LANE/$CACHE_REL" \
      --rules "$rules" --out "$out/legs-bounds.json" --not-a-reading
    read_step "$out" verdict file "$out/verdict.json" "$PY" -m xprompt.verdict s2 --measures "$out/measures.json" \
      --bounds "$out/legs-bounds.json" --margins "$out/margins.json" --window "$out/window.json" --rules "$rules" \
      --out "$out/verdict.json" --not-a-reading
  fi
  local noread="none"
  [ "${#READS_NOREAD[@]}" -eq 0 ] || noread="${READS_NOREAD[*]}"
  if [ "${#READS_FAILED[@]}" -ne 0 ]; then
    echo "READS-FAILED ${READS_FAILED[*]}: a read step failed on the real output (first: ${READS_FAILED[0]}; $out/<step>.err); NO-READING: $noread; no launch (BG.17)" | tee -a "$out/READS.txt"
    exit 3
  fi
  echo "READS-OK no read step failed on the real output of $root (outputs under $out); NO-READING: $noread" | tee -a "$out/READS.txt"
}

# ------------------------------------------------------------------------------------------------------ dispatch
verb=${1:-}
[ $# -gt 0 ] && shift
case "$verb" in
  check) cmd_check "$@" ;;
  leg) [ $# -ge 2 ] || refuse "usage: leg S-T|S-X|R SITTING [--print-only]"; launch record "$@" ;;
  l5) [ $# -ge 2 ] || refuse "usage: l5 S-T|S-X|R THROWAWAY [--print-only]"; launch l5 "$@" ;;
  dry) [ $# -ge 2 ] || refuse "usage: dry S-T|S-X SITTING [--print-only]"; launch dry "$@" ;;
  stub) [ $# -ge 2 ] || refuse "usage: stub MODE STUBDIR [--print-only] [-- ARGS]"; launch stub "$@" ;;
  identity) cmd_identity "$@" ;;
  rundir) cmd_rundir "$@" ;;
  reads) cmd_reads "$@" ;;
  spent) cmd_spent "$@" ;;
  unregister) cmd_unregister "$@" ;;
  s3door) cmd_s3door "$@" ;;
  redo) cmd_redo "$@" ;;
  *) refuse "usage: xb2_launch.sh check|leg|l5|dry|stub|identity|rundir|reads|spent|unregister|s3door|redo ... (the header)" ;;
esac
