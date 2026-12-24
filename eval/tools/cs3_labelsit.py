"""Codesplit Row 4 (session 130, lane CSLABEL): the option-B POOL-LABELLING SITTING kit (runline order step 19; PLAN-r6
Row 4, PREREG-A B7, owner R-130-13). It moves the 5,992 drawn records of cs3_labels ``draw`` through confined Fable 5.1
labelling agents (type ``cs3-labeller``, Read + Write only) and hands cs3_labels ``fold`` its answers. No model call and no
dispatch here: the CONTROLLER dispatches the agents the ``open`` table names. Counts only on stdout; every id-bearing file
lives under a local-only/ directory or outside every checkout.

``preflight``  READ ONLY: the shards' sha256 == label-draw.json's ``shard_sha256`` (and the label map's), every record carries
               exactly the blind field set (oi341_shards.PASS1_FIELDS + ``needs``), the judgement meter holds the draw's
               booking exactly once, the rubric file's (and the planted-check rule file's) sha256 == RUBRIC_SHA256
               (PLANTED_SHA256) AND both are REGISTERED: the annotated tag RUBRIC_TAG (a code constant, no CLI override)
               holds both files at those shas and its MESSAGE names ``REVIEW: <repo-relative path>`` of a review file TRACKED
               in the tagged tree that carries both shas and the lines ``RUBRIC: SHOWN`` and ``PLANTED: SHOWN``; the installed
               agent definition is byte-equal to its committed template. Prints ``PREFLIGHT OK`` or ``PREFLIGHT REFUSE`` (exit 3).
``plan``       ONCE per run root: every shard is cut into ``--per-shard`` CONTIGUOUS sub-shards (slices: their concatenation is
               the shard byte for byte — asserted), ids ``sNNkM``; each sub-lane's VIEW = its slice + PLANTED_PER_SUBLANE
               planted known-irrelevant records at seeded positions (THE PLANTED GRADER CHECK, owner R-130-22, rule text
               eval/packs/cs3label/planted-check-cs3.txt — pinned by PLANTED_SHA256; ``build_plants``). "view minus planted ==
               slice" is asserted here, at every open and at ready. The label set, the shards and their recorded shas never
               move; the planted id map is orchestrator-side only ($RUN/local-only/planted.json).
``open``       one WAVE (sequential: refused while another is open) of <= MAX_AGENTS sub-lanes (pending ones, plan order):
               re-checks the rubric registration + the agent definition + every view's sha; labelkit ``mint`` (pass
               ``need`` — the RAW pass, which renders every field incl. ``needs``; ``pass1`` would drop ``needs``) into a
               FRESH per-wave scratch root; one PROMPT FILE per sub-lane in its minted dir (the rubric verbatim + paths + the
               closed schema); the METER ADMIT before any dispatch (rule below); the wave-PRE snapshot LAST. Prints the
               dispatch table (pointer prompts, F-s130-10).
``close``      after every agent of the wave handed back: the wave-POST snapshot == PRE except exactly the declared answers
               files (main checkout via ocrcard_postcheck's controller-prefix view, F-s130-7; the run root, the scratch root
               and the answers dir watched file by file), then labelkit ``check``. Either failing VOIDS the wave (exit 4).
               The watched set (MAJOR-1b of the CSLABEL r1 review): the run root, the scratch root and the WHOLE Row 3/4
               local-only dir ($LO: pack, legs, labels, the meter — gitignored, so git status cannot see them) file by file
               (size + mtime), plus PINNED files (the meter, the draw record, every TRACKED file under the controller prefixes
               — which the controller-prefix view excludes from git status) — any change voids.
               Clean: each sub-lane's answers file is VALIDATED (every label id of its VIEW exactly once, ``grades`` keys ==
               the record's need-groups, ints 0..3, closed keys); a valid one is SPLIT — its planted lines go to
               $RUN/local-only/planted-grades/, the rest (byte for byte) is the candidate answers file. RULE 1: when the
               planted grades sum to >= LENIENT_SUBLANE_MEAN x planted, the sub-lane is NOT accepted but re-graded by a fresh
               agent (once, MAX_LENIENT_REGRADES; a second trip is accepted as lenient_final). Otherwise the stripped file is
               copied O_EXCL to ``<answers-dir>/answers-<sNNkM>.jsonl`` (the files csbuild runline 12 ``fold`` globs — label-
               map ids only). An invalid one goes back to pending (exit 5 names the counts) for a re-dispatch with a FRESH mint
               dir in a later wave; ``--handback sNNkM=received,written,defects`` records each agent's counts. A sub-lane
               whose answers failed MAX_FAILURES (2) times is HELD: ``open`` skips it and counts it (``held_for_relay``)
               until an explicit ``--include-held`` after the relay; a VOID never counts against a sub-lane.
``void``       an open wave by hand (e.g. never dispatched): its sub-lanes return to pending; their bookings stay booked.
``ready``      before runline 12: the draw record / shards / slices / views / planted map still at their planned shas, every
               sub-lane accepted, the answers dir's ``answers-*.jsonl`` == exactly the accepted files (sha-equal), every
               label id of the label map answered exactly once and every answer re-validated; then RULE 2 (pooled): the
               final planted grades' mean >= POOLED_MEAN_NO_READING => NO READING (exit 6).

METER RULE (the draw booked all 5,992 records as PROJECTED judgements, row "row4 pool-label draw (option B)"): a sub-lane's
FIRST dispatch is RECONCILED against that booking for its REAL records — ``covered`` n, never booked twice
(cs3_labels.meter_spent) — and the covered total may never exceed the draw's booking; its PLANTED records were never in the
draw's booking, so they are BOOKED (``judgements`` += planted). Every RE-dispatch (a failed, voided or leniency-re-graded
sub-lane) books its whole view (real + planted). Refused when the meter total + the booking > OPTION_B_HARD_STOP (18,125) —
a CODE constant: no CLI flag, and a larger value passed to the functions is refused (MAJOR-1 of the r1 review; a raise is an
owner act). Bookings are never settled downward (a voided wave's spend stays: an upper bound).
Exit 0 ok | 3 refused | 4 wave voided | 5 some sub-lanes back to pending (invalid answers or a leniency re-grade) |
6 ready: planted check NO READING.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

PACK_DIR = Path(__file__).resolve().parents[1] / "packs" / "cs3label"
RUBRIC_REL = "eval/packs/cs3label/rubric-pool-cs3.md"
RUBRIC_PATH = PACK_DIR / "rubric-pool-cs3.md"
#: the DRAFT rubric's sha256 (UNREGISTERED until the controller's registration act cuts RUBRIC_TAG over it)
RUBRIC_SHA256 = "10bf3ee961692b01a5668837b26e6667ed3d08f8d56513bedccf94d36aaafd9b"
RUBRIC_TAG = "codesplit-row4-rubric"
#: the PLANTED GRADER CHECK (owner R-130-22): its pre-registered rule text, registered by the same tag
PLANTED_REL = "eval/packs/cs3label/planted-check-cs3.txt"
PLANTED_PATH = PACK_DIR / "planted-check-cs3.txt"
PLANTED_SHA256 = "c1ebb94e115fc38183d57a5a261cd831217e4a14919f166396045220b4b1aa5a"
PLANTED_PER_SUBLANE = 6  # 48 x 6 = 288 planted records (4.8 %)
LENIENT_SUBLANE_MEAN = (
    1  # RULE 1: a sub-lane's planted grades sum >= 1 x planted -> re-grade by a fresh agent
)
MAX_LENIENT_REGRADES = 1  # a second trip is accepted as lenient_final (rule 2 decides)
POOLED_MEAN_NO_READING = (
    0.75  # RULE 2: the final planted grades' mean >= 0.75 -> NO READING (exit 6)
)
PLANT_SALT = "cs3-planted-v1"
REVIEW_LINE = re.compile(r"^REVIEW: (\S+)$", re.M)
BASE_RUBRIC = (
    Path(__file__).resolve().parents[1] / "packs" / "retrieval-silver" / "rubric-pass1-oi341x.md"
)
PROMPT_TEMPLATE = PACK_DIR / "prompt-cs3-labeller.txt"
AGENT_TEMPLATE = PACK_DIR / "cs3-labeller.agent-template.md"
AGENT_NAME, AGENT_MODEL = "cs3-labeller", "claude-fable-5-1"
DRAW_STEP = "row4 pool-label draw (option B)"
SIT_STEP = "row4 pool-label sitting"
LABEL_PASS = (
    "need"  # oi341x_labelkit RAW pass: renders every field of the record (``needs`` included)
)
MAX_AGENTS = 12
MAX_FAILURES = 2  # invalid answers files per sub-lane before it is HELD for a relay
PER_SHARD_DEFAULT = 6
GRADES = (0, 1, 2, 3)
ANSWER_KEYS: set[str] = {"label_id", "grades"}
SUBLANE = re.compile(r"s[0-9]{2}k[0-9]{1,2}")
WAVE = re.compile(r"w[0-9]{1,3}")


class SitRefused(RuntimeError):
    """A pre-condition does not hold; nothing (further) was written."""


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_file(p: Path) -> str:
    return sha_bytes(Path(p).read_bytes())


def read_jsonl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def write_json(p: Path, body: Any) -> None:
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _excl(p: Path, data: bytes, mode: int = 0o600) -> None:
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def blind_fields() -> set[str]:
    from oi341_shards import PASS1_FIELDS

    return {*PASS1_FIELDS, "needs"}


def need_groups(rec: Mapping[str, Any]) -> list[str]:
    return [str(n.get("need_group")) for n in rec.get("needs") or []]


# ---------------------------------------------------------------------------------------------------------------------
# rubric registration + agent definition
# ---------------------------------------------------------------------------------------------------------------------


def _git_bytes(repo: Path, *args: str) -> tuple[int, bytes]:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env)
    return r.returncode, r.stdout


def rubric_problems(
    repo: Path,
    rubric: Path = RUBRIC_PATH,
    tag: str = RUBRIC_TAG,
    planted_rule: Path = PLANTED_PATH,
) -> list[str]:
    """[] when the rubric file's sha == RUBRIC_SHA256 and the planted-check rule file's == PLANTED_SHA256 (the files the kit
    fills prompts from / runs by), AND the REGISTRATION ACT is in ``repo``: an ANNOTATED tag ``tag`` that holds both files at
    those shas, whose message names exactly one ``REVIEW: <repo-relative path>``, that path TRACKED in the tagged tree and
    carrying both shas on their own labelled lines and the lines ``RUBRIC: SHOWN`` and ``PLANTED: SHOWN``, each exactly once
    (:func:`review_problems`, OI-660) (MINOR-4 of the r1 review: "a tag exists" is not
    the act; the tag name is a code constant). Read only."""
    out: list[str] = []
    for label, p, pin in (
        ("rubric", rubric, RUBRIC_SHA256),
        ("planted-check rule", planted_rule, PLANTED_SHA256),
    ):
        if not Path(p).is_file():
            out.append(f"{label} file missing")
        elif sha_file(Path(p)) != pin:
            out.append(
                f"{label} file sha256 != its pinned sha (a changed {label} is a new instrument)"
            )
    rc, kind = _git_bytes(repo, "cat-file", "-t", f"refs/tags/{tag}")
    if rc != 0 or kind.strip() != b"tag":
        out.append(f"rubric NOT REGISTERED: no annotated tag {tag}")
        return out
    for rel, pin, label in (
        (RUBRIC_REL, RUBRIC_SHA256, "rubric"),
        (PLANTED_REL, PLANTED_SHA256, "planted-check rule"),
    ):
        rc, body = _git_bytes(repo, "show", f"{tag}:{rel}")
        if rc != 0 or sha_bytes(body) != pin:
            out.append(f"tag {tag} does not hold the {label} at its pinned sha256")
    rc, obj = _git_bytes(repo, "cat-file", "-p", f"refs/tags/{tag}")
    msg = obj.decode("utf-8", errors="replace").partition("\n\n")[2]
    reviews = REVIEW_LINE.findall(msg)
    if len(reviews) != 1:
        out.append(
            f"tag {tag}: its message names {len(reviews)} REVIEW: lines (exactly one required)"
        )
        return out
    rel = reviews[0]
    if rel.startswith("/") or ".." in rel.split("/"):
        out.append(f"tag {tag}: REVIEW path is not repo-relative")
        return out
    rc, review = _git_bytes(repo, "show", f"{tag}:{rel}")
    if rc != 0:
        out.append(f"tag {tag}: the named REVIEW file is not tracked in the tagged tree")
        return out
    text = review.decode("utf-8", errors="replace")
    out.extend(f"tag {tag}: {p}" for p in review_problems(text))
    return out


#: OI-660 (Fable cslabel r2 MINOR-r2-1) — the review's fields are LABELLED LINES, test_card_lint's shape
#: (scripts/w9/test_card_lint.py `_REVIEW_PLAN_SHA` / the `<FIELD>: SHOWN` verdict line): one `<LABEL>_SHA256: <sha>` line
#: per pinned sha and one `<FIELD>: SHOWN|NOT SHOWN` line per field, each EXACTLY once.
_REVIEW_SHA_LINE = re.compile(
    r"^\s*(?P<label>RUBRIC_SHA256|PLANTED_SHA256):\s*(?P<sha>\S+)\s*$", re.M
)
_REVIEW_VERDICT_LINE = re.compile(
    r"^\s*(?P<field>RUBRIC|PLANTED)\s*:\s*(?P<verdict>NOT SHOWN|SHOWN)\b", re.M
)


def review_problems(text: str) -> list[str]:
    """[] when the registering REVIEW text carries exactly one ``RUBRIC_SHA256: <sha>`` line equal to RUBRIC_SHA256, exactly
    one ``PLANTED_SHA256: <sha>`` line equal to PLANTED_SHA256, and exactly one ``RUBRIC: SHOWN`` / ``PLANTED: SHOWN`` verdict
    line each (OI-660). A sha present only as a bare substring (prose, another label), a field stated twice — a SHOWN beside a
    NOT SHOWN included — or a NOT SHOWN verdict is a problem. PURE."""
    out: list[str] = []
    shas: dict[str, list[str]] = {"RUBRIC_SHA256": [], "PLANTED_SHA256": []}
    for m in _REVIEW_SHA_LINE.finditer(text):
        shas[m["label"]].append(m["sha"])
    for label, pin in (("RUBRIC_SHA256", RUBRIC_SHA256), ("PLANTED_SHA256", PLANTED_SHA256)):
        got = shas[label]
        if not got:
            out.append(f"the REVIEW file does not carry a '{label}: <sha256>' line")
        elif len(got) > 1:
            out.append(f"the REVIEW file states '{label}:' {len(got)} times (exactly one required)")
        elif got[0] != pin:
            out.append(f"the REVIEW file's '{label}:' line is not the pinned {label}")
    verdicts: dict[str, list[str]] = {"RUBRIC": [], "PLANTED": []}
    for m in _REVIEW_VERDICT_LINE.finditer(text):
        verdicts[m["field"]].append(m["verdict"])
    for field, got in verdicts.items():
        if not got:
            out.append(f"the REVIEW file has no line '{field}: SHOWN'")
        elif len(got) > 1:
            out.append(
                f"the REVIEW file states '{field}:' {len(got)} times ({', '.join(got)}; exactly one required)"
            )
        elif got[0] != "SHOWN":
            out.append(f"the REVIEW file has no line '{field}: SHOWN' ({field}: {got[0]})")
    return out


def agent_problems(installed: Path, template: Path = AGENT_TEMPLATE) -> list[str]:
    """The installed (untracked) definition is byte-equal to the committed template and pins exactly name / description /
    tools / model; tools Read + Write; model claude-fable-5-1 (the owner's Fable floor); an explicit-only description."""
    from oi608 import rater_postcheck as RP

    if not Path(installed).is_file():
        return ["agent definition not installed"]
    text = Path(installed).read_text(encoding="utf-8")
    try:
        fm = RP.frontmatter(text)
    except ValueError as exc:
        return [str(exc)]
    out = []
    if set(fm) != {"name", "description", "tools", "model"}:
        out.append("frontmatter keys != name / description / tools / model")
    if fm.get("name") != AGENT_NAME:
        out.append(f"name is not {AGENT_NAME}")
    if {t.strip() for t in fm.get("tools", "").split(",") if t.strip()} != {"Read", "Write"}:
        out.append("tools != Read, Write")
    if fm.get("model") != AGENT_MODEL:
        out.append(f"model is not {AGENT_MODEL}")
    desc = fm.get("description", "").lower()
    if (
        "only" not in desc
        or "explicit" not in desc
        or any(x in desc for x in ("proactive", "whenever", "automatically"))
    ):
        out.append("description is not explicit-only")
    if sha_file(Path(installed)) != sha_file(Path(template)):
        out.append("installed copy is not byte-equal to the committed template")
    return out


# ---------------------------------------------------------------------------------------------------------------------
# METER
# ---------------------------------------------------------------------------------------------------------------------


def meter_rows(meter: Path) -> list[dict[str, Any]]:
    return read_jsonl(meter) if Path(meter).is_file() else []


def meter_state(meter: Path, items: int) -> dict[str, Any]:
    from cs3_labels import meter_spent

    rows = meter_rows(meter)
    draws = [r for r in rows if r.get("step") == DRAW_STEP]
    sit = [r for r in rows if str(r.get("step", "")).startswith(SIT_STEP)]
    return {
        "spent": meter_spent(meter),
        "draw_rows": len(draws),
        "draw_booked": int(draws[0].get("judgements", 0)) if len(draws) == 1 else None,
        "draw_matches_items": len(draws) == 1 and int(draws[0].get("judgements", 0)) == items,
        "covered": sum(int(r.get("covered", 0)) for r in sit),
        "rebooked": sum(int(r.get("judgements", 0)) for r in sit),
        "planted_first": sum(int(r.get("planted_first", 0)) for r in sit),
        "sitting_rows": len(sit),
    }


def admit(
    meter: Path,
    wave: str,
    first_n: int,
    again_n: int,
    items: int,
    hard_stop: int,
    planted_first: int = 0,
) -> dict[str, Any]:
    """THE METER RULE (module doc): first dispatches RECONCILE their real records against the draw's booking (``covered``)
    and BOOK their planted records (never in the draw's booking); re-dispatches BOOK their whole view (``again_n``, real +
    planted). Refuses — writing nothing — on a missing / doubled / mismatched draw row, on covered > booked, on a hard stop
    above OPTION_B_HARD_STOP (a raise is an owner act, never a parameter), or past the hard stop."""
    from cs3_labels import OPTION_B_HARD_STOP

    if int(hard_stop) > OPTION_B_HARD_STOP:
        raise SitRefused(
            f"hard stop {hard_stop} > the option-B stop {OPTION_B_HARD_STOP}: a raise is an owner act recorded in the meter"
        )
    st = meter_state(meter, items)
    if not st["draw_matches_items"]:
        raise SitRefused(
            f"the meter's draw booking is not exactly one row of {items} (rows {st['draw_rows']})"
        )
    if st["covered"] + first_n > int(st["draw_booked"]):
        raise SitRefused(
            f"reconcile: covered {st['covered']} + {first_n} > the draw's booking {st['draw_booked']}"
        )
    booked = int(again_n) + int(planted_first)
    if st["spent"] + booked > hard_stop:
        raise SitRefused(f"hard stop: metered {st['spent']} + booking {booked} > {hard_stop}")
    row = {"step": f"{SIT_STEP} {wave}", "judgements": booked, "covered": first_n,
           "planted_first": int(planted_first)}  # fmt: skip
    Path(meter).parent.mkdir(parents=True, exist_ok=True)
    with Path(meter).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")
    return {**row, "meter_total_after": st["spent"] + booked, "covered_after": st["covered"] + first_n,
            "hard_stop": hard_stop}  # fmt: skip


# ---------------------------------------------------------------------------------------------------------------------
# PREFLIGHT + PLAN
# ---------------------------------------------------------------------------------------------------------------------


def draw_problems(labels_dir: Path, draw_record: Path) -> tuple[list[str], dict[str, Any]]:
    rec = json.loads(Path(draw_record).read_text(encoding="utf-8"))
    out: list[str] = []
    counts: dict[str, Any] = {"shards": len(rec["shard_sha256"])}
    ids: list[str] = []
    bad_fields = no_needs = 0
    want = blind_fields()
    for name, sha in sorted(rec["shard_sha256"].items()):
        p = Path(labels_dir) / name
        if not p.is_file() or sha_file(p) != sha:
            out.append(f"{name}: sha256 != label-draw.json shard_sha256")
            continue
        for r in read_jsonl(p):
            ids.append(str(r.get("label_id")))
            bad_fields += set(r) != want
            no_needs += not need_groups(r) or len(set(need_groups(r))) != len(need_groups(r))
    lm = Path(labels_dir) / "label-map.json"
    if not lm.is_file() or sha_file(lm) != rec.get("label_map_sha256"):
        out.append("label-map.json sha256 != label-draw.json label_map_sha256")
        lm_ids: set[str] = set()
    else:
        lm_ids = set(json.loads(lm.read_text(encoding="utf-8")))
    if bad_fields:
        out.append(
            f"{bad_fields} records carry a field set other than the blind PASS1_FIELDS + needs"
        )
    if no_needs:
        out.append(f"{no_needs} records carry no (or a repeated) need-group")
    if (
        len(ids) != len(set(ids))
        or len(ids) != int(rec["items"])
        or (lm_ids and set(ids) != lm_ids)
    ):
        out.append(
            "label ids are not the draw's items exactly once (shards vs label-draw items vs label map)"
        )
    counts |= {"records": len(ids), "unique_label_ids": len(set(ids)), "draw_items": int(rec["items"]),
               "label_map_ids": len(lm_ids), "bad_field_sets": bad_fields, "records_without_needs": no_needs}  # fmt: skip
    return out, counts


def preflight(*, labels_dir: Path, draw_record: Path, meter: Path, repo: Path, agent_def: Path, hard_stop: int,
              rubric: Path = RUBRIC_PATH, tag: str = RUBRIC_TAG, planted_rule: Path = PLANTED_PATH,
              per_shard: int = PER_SHARD_DEFAULT,
              planted_per_sublane: int = PLANTED_PER_SUBLANE) -> dict[str, Any]:  # fmt: skip
    from cs3_labels import OPTION_B_HARD_STOP

    dp, counts = draw_problems(labels_dir, draw_record)
    ms = meter_state(meter, counts["draw_items"])
    mp = (
        []
        if ms["draw_matches_items"]
        else ["meter: the draw booking is not exactly one row of the draw's items"]
    )
    if int(hard_stop) > OPTION_B_HARD_STOP:
        mp.append(f"hard stop {hard_stop} > the option-B stop {OPTION_B_HARD_STOP} (an owner act)")
    planted = int(counts["shards"]) * int(per_shard) * int(planted_per_sublane)
    if ms["spent"] + planted > hard_stop:
        mp.append("meter: the planted check's first-dispatch booking would pass the hard stop")
    rp = rubric_problems(repo, rubric, tag, planted_rule)
    ap = agent_problems(agent_def)
    return {
        "draw": {"problems": dp, **counts},
        "meter": {
            "problems": mp,
            **ms,
            "hard_stop": hard_stop,
            "headroom": hard_stop - ms["spent"],
            "planted_first_projected": planted,
            "headroom_after_planted": hard_stop - ms["spent"] - planted,
        },  # fmt: skip
        "rubric": {
            "problems": rp,
            "sha256_file": sha_file(rubric) if Path(rubric).is_file() else None,
            "sha256_pinned": RUBRIC_SHA256,
            "planted_sha256_pinned": PLANTED_SHA256,
            "tag": tag,
        },  # fmt: skip
        "agent": {"problems": ap},
        "ok": not (dp or mp or rp or ap),
    }


class Run:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.lo = self.root / "local-only"
        self.plan_path = self.root / "plan.json"
        self.state_path = self.root / "state.json"

    def plan(self) -> dict[str, Any]:
        if not self.plan_path.is_file():
            raise SitRefused(f"no plan {self.plan_path}: run `plan` first")
        return json.loads(self.plan_path.read_text(encoding="utf-8"))

    def state(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save(self, st: Mapping[str, Any]) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def wave_dir(self, wave: str) -> Path:
        if not WAVE.fullmatch(wave):
            raise SitRefused("a wave is named w<N>")
        return self.root / "waves" / wave


def _outside(p: Path, repo: Path) -> bool:
    p, repo = Path(p).resolve(), Path(repo).resolve()
    return repo != p and repo not in p.parents


def _under(p: Path, root: Path) -> bool:
    p, root = Path(p).resolve(), Path(root).resolve()
    return p == root or root in p.parents


def _line(rec: Mapping[str, Any]) -> bytes:
    """A record serialised exactly as cs3_labels ``draw`` writes its shards (ensure_ascii False, sorted keys)."""
    return (json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def plant_seed(draw_record_sha256: str, label_map_sha256: str) -> str:
    """Fixed by the draw (never chosen): sha256(PLANT_SALT | draw record sha | label map sha)."""
    return sha_bytes(f"{PLANT_SALT}|{draw_record_sha256}|{label_map_sha256}".encode())


CHUNK_FIELDS = ("chunk_id", "doc", "source_type", "chunk_language", "section_path", "text")


def _donor_ok(c: Mapping[str, Any], cid: str, used: set[str], work: str, forbidden: set[str], sublane: str,
              lang: object | None) -> bool:  # fmt: skip
    """Construction rules (a)-(d) of planted-check-cs3.txt for one candidate donor chunk."""
    return (cid not in used and work not in c["works"] and str(c["fields"]["doc"]) not in forbidden
            and sublane not in c["sublanes"]
            and (lang is None or c["fields"]["chunk_language"] == lang))  # fmt: skip


def build_plants(
    slices: Mapping[str, Sequence[bytes]],
    pack_items: Mapping[str, Mapping[str, Any]],
    seed: str,
    k: int,
) -> tuple[dict[str, bytes], dict[str, Any], dict[str, Any]]:
    """THE PLANTED CONSTRUCTION (eval/packs/cs3label/planted-check-cs3.txt; pure, seeded): per sub-lane (sorted) and slot, a
    TARGET real record of that sub-lane and a DONOR chunk of the shards' pool whose questions are all of another work, whose
    document never appears for any question of the target's work (drawn records + gold), of the target record's
    chunk_language (else any language, counted), not in the target sub-lane, never planted twice. Returns (views as bytes,
    planted id map — orchestrator-only, counts)."""
    import random

    from oi341_shards import mint_label_id

    rows = {s: [json.loads(x) for x in lines] for s, lines in slices.items()}
    for s, lines in slices.items():
        for x, r in zip(lines, rows[s], strict=True):
            if _line(r) != x:
                raise SitRefused(
                    f"sub-shard {s}: a line does not re-serialise byte-equal (planted lines would differ)"
                )
    work: dict[str, str] = {}
    for s in rows:
        for r in rows[s]:
            q = str(r["qid"])
            if q not in pack_items or not str(pack_items[q].get("work") or ""):
                raise SitRefused(
                    "a drawn question has no pack item / `work` (the planted construction needs it)"
                )
            work[q] = str(pack_items[q]["work"])
    forbidden: dict[str, set[str]] = {}
    for it in pack_items.values():
        w = str(it.get("work") or "")
        forbidden.setdefault(w, set()).update(str(j.get("doc")) for j in it.get("judgments", []))
    chunks: dict[str, dict[str, Any]] = {}
    for s in sorted(rows):
        for r in rows[s]:
            forbidden.setdefault(work[str(r["qid"])], set()).add(str(r["doc"]))
            c = chunks.setdefault(str(r["chunk_id"]), {"fields": {f: r[f] for f in CHUNK_FIELDS}, "works": set(),
                                                         "sublanes": set()})  # fmt: skip
            c["works"].add(work[str(r["qid"])])
            c["sublanes"].add(s)
    real_ids = {str(r["label_id"]) for s in rows for r in rows[s]}
    order = sorted(chunks)
    rng = random.Random(int(seed, 16))
    used: set[str] = set()
    planted: dict[str, Any] = {}
    views: dict[str, bytes] = {}
    fallback = 0
    by_lang: dict[str, int] = {}
    for s in sorted(rows):
        if not rows[s]:
            raise SitRefused(f"sub-lane {s} is empty: nothing to plant against")
        made: list[bytes] = []
        for j in range(k):
            tgt = rows[s][rng.randrange(len(rows[s]))]
            w = work[str(tgt["qid"])]

            cands = [
                cid
                for cid in order
                if _donor_ok(chunks[cid], cid, used, w, forbidden[w], s, tgt["chunk_language"])
            ]
            fb = not cands
            if fb:
                cands = [
                    cid
                    for cid in order
                    if _donor_ok(chunks[cid], cid, used, w, forbidden[w], s, None)
                ]
            if not cands:
                raise SitRefused(
                    f"sub-lane {s} slot {j}: no donor chunk satisfies the planted construction"
                )
            cid = cands[rng.randrange(len(cands))]
            used.add(cid)
            fallback += fb
            rec = {**tgt, **chunks[cid]["fields"]}
            rec["label_id"] = mint_label_id(str(tgt["qid"]), cid, salt="cs3")
            if rec["label_id"] in real_ids or rec["label_id"] in planted:
                raise SitRefused("a planted label id collides with a drawn one")
            lang = str(rec["chunk_language"])
            by_lang[lang] = by_lang.get(lang, 0) + 1
            planted[rec["label_id"]] = {"sublane": s, "slot": j, "language_fallback": fb}
            made.append(_line(rec))
        n = len(slices[s])
        pos = sorted(rng.sample(range(n + k), k))
        out: list[bytes] = []
        it_real, it_pl = iter(slices[s]), iter(made)
        for i in range(n + k):
            out.append(next(it_pl) if i in pos else next(it_real))
        views[s] = b"".join(out)
    counts = {"planted": len(planted), "per_sublane": k, "language_fallback": fallback,
              "planted_by_chunk_language": dict(sorted(by_lang.items()))}  # fmt: skip
    return views, planted, counts


def strip_planted(data: bytes, planted_ids: set[str]) -> tuple[bytes, list[dict[str, Any]]]:
    """(the bytes minus every line whose label_id is planted — order and bytes kept — , the planted rows). A line that does not
    parse is KEPT (validation refuses it)."""
    keep: list[bytes] = []
    pl: list[dict[str, Any]] = []
    for ln in data.splitlines(keepends=True):
        try:
            row = json.loads(ln) if ln.strip() else None
        except json.JSONDecodeError:
            row = None
        if isinstance(row, dict) and str(row.get("label_id")) in planted_ids:
            pl.append(row)
        else:
            keep.append(ln)
    return b"".join(keep), pl


def planted_grade(row: Mapping[str, Any]) -> int:
    """A planted record counts as the highest of its need-group grades (rule text)."""
    g = row.get("grades")
    return max((int(v) for v in g.values()), default=0) if isinstance(g, dict) and g else 0


def needs_lenient_regrade(v: Mapping[str, Any]) -> bool:
    """A pending sub-lane whose LATEST graded attempt tripped rule 1 and was sent back for a fresh agent."""
    att = v.get("planted_attempts") or []
    return (
        v.get("status") == "pending"
        and bool(att)
        and bool(att[-1]["trip"])
        and int(v.get("lenient_regrades", 0)) > 0
    )


def planted_ids(plan: Mapping[str, Any]) -> set[str]:
    return set(json.loads(Path(plan["planted_map"]).read_text(encoding="utf-8")))


def view_problems(plan: Mapping[str, Any]) -> list[str]:
    """Every slice and view at its planned sha, the planted map at its sha, and view minus planted == slice byte for byte."""
    out: list[str] = []
    if sha_file(Path(plan["planted_map"])) != plan["planted_map_sha256"]:
        return ["the planted map changed since the plan"]
    ids = planted_ids(plan)
    for sid, v in sorted(plan["sublanes"].items()):
        sl, vw = Path(v["path"]), Path(v["view_path"])
        if not sl.is_file() or sha_file(sl) != v["sha256"]:
            out.append(f"sub-shard {sid} changed since the plan")
            continue
        if not vw.is_file() or sha_file(vw) != v["view_sha256"]:
            out.append(f"view {sid} changed since the plan")
            continue
        stripped, pl = strip_planted(vw.read_bytes(), ids)
        if stripped != sl.read_bytes() or len(pl) != int(v["planted"]):
            out.append(f"view {sid} minus its planted records != its sub-shard")
    return out


def source_problems(plan: Mapping[str, Any]) -> list[str]:
    """The draw record and every recorded shard still at the sha the plan read (MAJOR-1b: re-asserted at ready)."""
    out: list[str] = []
    if sha_file(Path(plan["draw_record"])) != plan["draw_record_sha256"]:
        out.append("the draw record changed since the plan")
    for name, sha in sorted(plan["shard_sha256"].items()):
        p = Path(plan["labels_dir"]) / name
        if not p.is_file() or sha_file(p) != sha:
            out.append(f"{name} changed since the plan")
    return out


def do_plan(
    run: Run,
    *,
    labels_dir: Path,
    draw_record: Path,
    answers_dir: Path,
    repo: Path,
    per_shard: int,
    pack: Path,
    lo_dir: Path,
    planted_per_sublane: int = PLANTED_PER_SUBLANE,
) -> dict[str, Any]:
    if not _outside(run.root, repo):
        raise SitRefused("the run root must sit outside the checkout")
    if run.plan_path.exists():
        raise SitRefused(f"{run.plan_path} exists: the sub-shard plan is cut ONCE")
    if not 1 <= per_shard <= 99:
        raise SitRefused("--per-shard in 1..99")
    if int(planted_per_sublane) < 1:
        raise SitRefused(
            "the planted grader check is registered (R-130-22): at least one planted record per sub-lane"
        )
    if not (_under(answers_dir, lo_dir) and _under(labels_dir, lo_dir)):
        raise SitRefused(
            "the answers dir and the labels dir must sit inside the watched local-only dir"
        )
    if _under(run.root, lo_dir):
        raise SitRefused("the run root may not sit inside the local-only dir")
    stale = sorted(Path(answers_dir).glob("answers-*.jsonl")) if Path(answers_dir).is_dir() else []
    if stale:
        raise SitRefused(
            f"{len(stale)} answers-*.jsonl already in the answers dir: move them aside deliberately"
        )
    dp, counts = draw_problems(labels_dir, draw_record)
    if dp:
        raise SitRefused("draw: " + "; ".join(dp))
    rec = json.loads(Path(draw_record).read_text(encoding="utf-8"))
    if rec.get("pack_sha256") and sha_file(pack) != rec["pack_sha256"]:
        raise SitRefused("the pack's sha256 != the draw record's pack_sha256")
    subs: dict[str, Any] = {}
    slices: dict[str, list[bytes]] = {}
    for name in sorted(rec["shard_sha256"]):
        m = re.fullmatch(r"shard-([0-9]{2})\.jsonl", name)
        if not m:
            raise SitRefused(f"{name}: not a shard-NN.jsonl")
        lines = (Path(labels_dir) / name).read_bytes().splitlines(keepends=True)
        n = len(lines)
        bounds = [round(i * n / per_shard) for i in range(per_shard + 1)]
        joined = b""
        for k in range(per_shard):
            part = b"".join(lines[bounds[k] : bounds[k + 1]])
            joined += part
            sid = f"s{m.group(1)}k{k + 1}"
            slices[sid] = lines[bounds[k] : bounds[k + 1]]
            subs[sid] = {"shard": name, "start": bounds[k], "stop": bounds[k + 1], "records": bounds[k + 1] - bounds[k],
                         "sha256": sha_bytes(part), "path": str(run.lo / "subshards" / f"{sid}.jsonl")}  # fmt: skip
        if sha_bytes(joined) != rec["shard_sha256"][name]:
            raise SitRefused(f"{name}: the sub-shards do not concatenate to the shard")
    pack_items = {str(r["id"]): r for r in read_jsonl(pack)}
    seed = plant_seed(sha_file(draw_record), str(rec.get("label_map_sha256")))
    views, planted, pcounts = build_plants(slices, pack_items, seed, int(planted_per_sublane))
    run.lo.mkdir(parents=True, exist_ok=True)
    for sid, v in subs.items():
        Path(v["path"]).parent.mkdir(parents=True, exist_ok=True)
        _excl(Path(v["path"]), b"".join(slices[sid]))
        vp = run.lo / "views" / f"{sid}.jsonl"
        vp.parent.mkdir(parents=True, exist_ok=True)
        _excl(vp, views[sid])
        v |= {"view_path": str(vp), "view_sha256": sha_bytes(views[sid]), "planted": int(planted_per_sublane),
              "view_records": v["records"] + int(planted_per_sublane)}  # fmt: skip
    pm = run.lo / "planted.json"
    _excl(pm, (json.dumps(planted, indent=1, sort_keys=True) + "\n").encode())
    body = {"schema": "cs3-labelsit-plan-v2", "per_shard": per_shard, "items": counts["draw_items"],
            "draw_record": str(Path(draw_record).resolve()), "draw_record_sha256": sha_file(draw_record),
            "labels_dir": str(Path(labels_dir).resolve()), "shard_sha256": rec["shard_sha256"],
            "lo_dir": str(Path(lo_dir).resolve()), "pack_sha256": sha_file(pack),
            "answers_dir": str(Path(answers_dir).resolve()), "planted_map": str(pm), "planted_map_sha256": sha_file(pm),
            "planted_rule_sha256": PLANTED_SHA256, "planted_counts": pcounts, "sublanes": subs}  # fmt: skip
    run.root.mkdir(parents=True, exist_ok=True)
    _excl(run.plan_path, (json.dumps(body, indent=1, sort_keys=True) + "\n").encode())
    vp_ = view_problems(body)
    if vp_:
        raise SitRefused("; ".join(vp_))
    run.save(
        {
            "sublanes": {s: {"status": "pending", "attempts": 0, "wave": None} for s in subs},
            "waves": {},
        }
    )
    sizes = sorted({v["records"] for v in subs.values()})
    return {"sublanes": len(subs), "per_shard": per_shard, "records": sum(v["records"] for v in subs.values()),
            "sizes": sizes, "sizes_by_sublane_order": [subs[s]["records"] for s in sorted(subs)][:per_shard],
            "planted": pcounts["planted"], "planted_per_sublane": pcounts["per_sublane"],
            "language_fallback": pcounts["language_fallback"],
            "view_records": sum(v["view_records"] for v in subs.values())}  # fmt: skip


# ---------------------------------------------------------------------------------------------------------------------
# WAVES
# ---------------------------------------------------------------------------------------------------------------------


def _watch(run: Run, scratch_root: Path, plan: Mapping[str, Any]) -> list[Path]:
    """Watched FILE BY FILE (size + mtime): the run root, the scratch root and the WHOLE local-only dir (its pack, legs,
    labels and meter are gitignored, so the main-checkout git status cannot see them — MAJOR-1b)."""
    return [run.root, Path(scratch_root), Path(plan["lo_dir"])]


def pinned_files(repo: Path, extra: Sequence[Path]) -> dict[str, list[int]]:
    """size + mtime of every TRACKED file under the controller prefixes (the controller-prefix view drops them from the
    git-status comparison; a NEW controller file there stays allowed) plus ``extra`` (the meter, the draw record)."""
    import ocrcard_postcheck as OP

    rc, out = _git_bytes(repo, "ls-files", "-z", "--", *OP.CONTROLLER_PREFIXES)
    files = (
        [Path(repo) / x for x in out.decode("utf-8", errors="replace").split("\0") if x]
        if rc == 0
        else []
    )
    res: dict[str, list[int]] = {}
    for p in [*files, *map(Path, extra)]:
        if p.is_file():
            stt = p.stat()
            res[str(p.resolve())] = [stt.st_size, stt.st_mtime_ns]
        else:
            res[str(Path(p).resolve())] = [-1, -1]
    return res


def _snapshot(watch: Sequence[Path], repo: Path, pins: Sequence[Path]) -> dict[str, Any]:
    import ocrcard_postcheck as OP

    os.environ["GIT_OPTIONAL_LOCKS"] = (
        "0"  # the status read must never refresh the checkout's index (a write)
    )
    snap = OP.snapshot([Path(w) for w in watch], repo=Path(repo))
    snap["pinned_files"] = pinned_files(Path(repo), pins)
    return snap


def fill_prompt(
    *, sublane: str, render: Path, output: Path, n: int, lines: int, rubric: Path
) -> str:
    text = PROMPT_TEMPLATE.read_text(encoding="utf-8")
    fills = {"<SUBLANE>": sublane, "<RUBRIC_SHA256>": sha_file(rubric), "<RENDER>": str(render),
             "<OUTPUT>": str(output), "<N>": str(n), "<LINES>": str(lines),
             "<RUBRIC>": Path(rubric).read_text(encoding="utf-8").rstrip("\n")}  # fmt: skip
    for k, v in fills.items():
        text = text.replace(k, v)
    if re.search(r"<[A-Z_]+>", text):
        raise SitRefused("an unfilled <FIELD> in the prompt")
    return text


def do_open(run: Run, wave: str, *, scratch_root: Path, repo: Path, meter: Path, agent_def: Path, hard_stop: int,
            max_agents: int = MAX_AGENTS, only: Sequence[str] = (), include_held: bool = False,
            rubric: Path = RUBRIC_PATH, tag: str = RUBRIC_TAG,
            planted_rule: Path = PLANTED_PATH) -> dict[str, Any]:  # fmt: skip
    import oi341x_labelkit as K

    plan, st = run.plan(), run.state()
    wd = run.wave_dir(wave)
    if wd.exists() or wave in st["waves"]:
        raise SitRefused(f"wave {wave} exists: a wave is opened ONCE")
    if any(v == "open" for v in st["waves"].values()):
        raise SitRefused("another wave is open: close or void it first (waves are sequential)")
    if not 1 <= max_agents <= MAX_AGENTS:
        raise SitRefused(f"--max-agents in 1..{MAX_AGENTS}")
    for label, p in (("scratch root", scratch_root), ("run root", run.root)):
        if not _outside(Path(p), repo):
            raise SitRefused(f"the {label} must sit outside the checkout")
    probs = rubric_problems(repo, rubric, tag, planted_rule) + agent_problems(agent_def)
    if probs:
        raise SitRefused("; ".join(probs))
    vp = view_problems(plan)
    if vp:
        raise SitRefused("; ".join(vp))
    pending = [s for s in sorted(plan["sublanes"]) if st["sublanes"][s]["status"] == "pending"]
    if only:
        bad = sorted(set(only) - set(pending))
        if bad:
            raise SitRefused(f"{len(bad)} named sub-lanes are not pending")
        pending = [s for s in pending if s in set(only)]
    # a sub-lane whose answers failed validation MAX_FAILURES times is HELD (a systematic fault, e.g. a record that breaks
    # agents): skipped and named, released only by an explicit --include-held after the relay. A void is never its fault.
    held = [s for s in pending if int(st["sublanes"][s].get("failures", 0)) >= MAX_FAILURES]
    if not include_held:
        pending = [s for s in pending if s not in set(held)]
    if st.get("early_no_reading"):
        raise SitRefused(
            "RULE 2 (early) already read NO READING: no further dispatch (relay to the owner)"
        )
    # RULE 1 re-grades wait until EVERY sub-lane has a graded attempt; then RULE 2 is read EARLY on the first graded
    # attempts: a pooled mean >= POOLED_MEAN_NO_READING is model-wide leniency that re-grades would only pay for again —
    # NO READING, no re-grade dispatched (planted-check-cs3.txt, rule 2).
    regr = [s for s in pending if needs_lenient_regrade(st["sublanes"][s])]
    waiting = 0
    if regr:
        firsts = [v.get("planted_attempts") or [] for v in st["sublanes"].values()]
        if not all(firsts):
            waiting = len(regr)
            pending = [s for s in pending if s not in set(regr)]
        else:
            n1 = sum(int(a[0]["n"]) for a in firsts)
            s1 = sum(int(a[0]["sum"]) for a in firsts)
            if Fraction(s1, n1) >= Fraction(str(POOLED_MEAN_NO_READING)):
                st["early_no_reading"] = {"n": n1, "sum": s1}
                run.save(st)
                raise SitRefused(
                    f"RULE 2 (early): the first graded attempts' planted mean {s1}/{n1} >= {POOLED_MEAN_NO_READING}"
                    " — NO READING; no leniency re-grade dispatched (relay to the owner)"
                )
    pick = pending[:max_agents]
    if not pick:
        raise SitRefused(
            f"nothing to dispatch (no pending sub-lane{f'; {len(held)} HELD for relay' if held else ''}"
            f"{f'; {waiting} leniency re-grades waiting for every first attempt' if waiting else ''})"
        )
    want = blind_fields()
    for s in pick:
        if any(set(r) != want for r in read_jsonl(Path(plan["sublanes"][s]["view_path"]))):
            raise SitRefused(f"sub-shard {s}: a record carries a non-blind field set")
    sroot = Path(scratch_root) / wave
    if sroot.exists():
        raise SitRefused(f"{sroot} exists: a wave's scratch root is always FRESH")
    first = [s for s in pick if st["sublanes"][s]["attempts"] == 0]
    first_n = sum(plan["sublanes"][s]["records"] for s in first)
    planted_first = sum(plan["sublanes"][s]["planted"] for s in first)
    again_n = sum(plan["sublanes"][s]["view_records"] for s in pick if s not in set(first))
    lanes: dict[str, Any] = {}
    try:
        shards: dict[str, Path] = {}
        for s in pick:
            dst = wd / "local-only" / f"{s}.jsonl"
            dst.parent.mkdir(parents=True, exist_ok=True)
            _excl(dst, Path(plan["sublanes"][s]["view_path"]).read_bytes())
            shards[s] = dst
        sroot.mkdir(parents=True, exist_ok=False)
        reg = K.mint(wd, LABEL_PASS, shards, sroot)
        for s in pick:
            lr = reg["lanes"][s]
            d, render = Path(lr["dir"]), Path(lr["render"])
            out = d / f"answers-{s}.jsonl"
            n = plan["sublanes"][s]["view_records"]
            lines = render.read_text(encoding="utf-8").count("\n")
            prompt = d / f"prompt-{s}.txt"
            _excl(
                prompt,
                fill_prompt(
                    sublane=s, render=render, output=out, n=n, lines=lines, rubric=rubric
                ).encode(),
            )
            lanes[s] = {"dir": str(d), "render": str(render), "prompt": str(prompt), "prompt_sha256": sha_file(prompt),
                        "output": str(out), "records": n, "attempt": st["sublanes"][s]["attempts"] + 1}  # fmt: skip
        adm = admit(meter, wave, first_n, again_n, int(plan["items"]), hard_stop, planted_first)
    except (SitRefused, K.KitRefused, OSError) as exc:
        # never dispatched, nothing booked (admit writes last, or not at all): the minted dirs go, no render left behind
        shutil.rmtree(sroot, ignore_errors=True)
        shutil.rmtree(wd, ignore_errors=True)
        raise SitRefused(str(exc)) from exc
    for s in pick:
        st["sublanes"][s].update(
            status="inflight", attempts=st["sublanes"][s]["attempts"] + 1, wave=wave
        )
    st["waves"][wave] = "open"
    run.save(st)
    pins = [str(Path(meter).resolve()), plan["draw_record"]]
    write_json(
        wd / "wave.json",
        {"wave": wave, "scratch_root": str(sroot), "lanes": lanes, "admit": adm, "pins": pins},
    )
    pre = _snapshot(_watch(run, scratch_root, plan), repo, [Path(x) for x in pins])
    (wd / "snapshot-pre.json").write_text(json.dumps(pre), encoding="utf-8")
    return {"wave": wave, "agents": len(pick), "records": first_n + planted_first + again_n,
            "first_dispatch": first_n, "planted_first": planted_first,
            "held_for_relay": len([s for s in held if s not in set(pick)]),
            "re_dispatch": again_n, "admit": adm,
            "dispatch": {s: {"prompt": v["prompt"], "records": v["records"]} for s, v in lanes.items()}}  # fmt: skip


def validate_answers(view: Sequence[Mapping[str, Any]], answers: Path) -> dict[str, Any]:
    """Counts only. ``ok`` iff every label id of the view is answered exactly once, nothing else, each row exactly
    {label_id, grades}, grades keyed by exactly the record's need-groups, each an int (never a bool) in 0..3."""
    groups = {str(r["label_id"]): set(need_groups(r)) for r in view}
    c = {"lines": 0, "unparseable": 0, "bad_keys": 0, "unknown_ids": 0, "duplicates": 0, "bad_groups": 0,
         "bad_grades": 0, "missing": 0}  # fmt: skip
    seen: set[str] = set()
    if not Path(answers).is_file():
        return {**c, "missing": len(groups), "file": False, "ok": False}
    for ln in Path(answers).read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln.strip():
            continue
        c["lines"] += 1
        try:
            row = json.loads(ln)
        except json.JSONDecodeError:
            c["unparseable"] += 1
            continue
        if not isinstance(row, dict) or set(row) != ANSWER_KEYS:
            c["bad_keys"] += 1
            continue
        lid = str(row["label_id"])
        if lid not in groups:
            c["unknown_ids"] += 1
            continue
        if lid in seen:
            c["duplicates"] += 1
            continue
        seen.add(lid)
        g = row["grades"]
        if not isinstance(g, dict) or set(g) != groups[lid]:
            c["bad_groups"] += 1
            continue
        if any(
            isinstance(v, bool) or not isinstance(v, int) or v not in GRADES for v in g.values()
        ):
            c["bad_grades"] += 1
    c["missing"] = len(set(groups) - seen)
    bad = sum(v for k, v in c.items() if k != "lines")
    return {**c, "file": True, "ok": bad == 0 and c["lines"] == len(groups)}


def _close_wave(run: Run, wave: str, status: str, body: Mapping[str, Any]) -> None:
    st = run.state()
    for v in st["sublanes"].values():
        if v["wave"] == wave and v["status"] == "inflight":
            v["status"] = "pending"
    st["waves"][wave] = status
    run.save(st)
    write_json(run.wave_dir(wave) / f"{status}.json", body)


def do_void(run: Run, wave: str, reason: str) -> dict[str, Any]:
    st = run.state()
    if st["waves"].get(wave) != "open":
        raise SitRefused(f"wave {wave} is not open")
    n = sum(1 for v in st["sublanes"].values() if v["wave"] == wave and v["status"] == "inflight")
    body = {"wave": wave, "reason": reason, "sublanes_returned": n,
            "note": "outputs are never copied; the wave's bookings stay booked; re-dispatch = fresh mint dirs"}  # fmt: skip
    _close_wave(run, wave, "voided", body)
    return body


def parse_handbacks(specs: Sequence[str]) -> dict[str, dict[str, int]]:
    """``sNNkM=received,written,defects`` (MINOR-2: the agent's counts-only hand-back, recorded in closed.json)."""
    out: dict[str, dict[str, int]] = {}
    for spec in specs:
        m = re.fullmatch(r"(s[0-9]{2}k[0-9]{1,2})=([0-9]+),([0-9]+),([0-9]+)", spec.strip())
        if not m or m.group(1) in out:
            raise SitRefused(
                "--handback is sNNkM=<received>,<written>,<pool defects>, once per sub-lane"
            )
        out[m.group(1)] = {
            "received": int(m.group(2)),
            "written": int(m.group(3)),
            "pool_defects": int(m.group(4)),
        }
    return out


def do_close(
    run: Run,
    wave: str,
    *,
    repo: Path,
    scratch_root: Path,
    handbacks: Mapping[str, Mapping[str, int]] | None = None,
) -> tuple[int, dict[str, Any]]:
    import ocrcard_postcheck as OP
    import oi341x_labelkit as K

    plan, st = run.plan(), run.state()
    if st["waves"].get(wave) != "open":
        raise SitRefused(f"wave {wave} is not open")
    wd = run.wave_dir(wave)
    meta = json.loads((wd / "wave.json").read_text(encoding="utf-8"))
    hb = dict(handbacks or {})
    if set(hb) - set(meta["lanes"]):
        raise SitRefused(
            f"{len(set(hb) - set(meta['lanes']))} --handback sub-lanes are not in wave {wave}"
        )
    ans_dir = Path(plan["answers_dir"])
    pre_path = wd / "snapshot-pre.json"
    before = json.loads(pre_path.read_text(encoding="utf-8"))
    after = _snapshot(_watch(run, scratch_root, plan), repo, [Path(x) for x in meta["pins"]])
    after["watched_files"].pop(
        str(pre_path.resolve()), None
    )  # written by `open` right after the PRE snapshot
    declared = {s: Path(v["output"]) for s, v in meta["lanes"].items()}
    expects = sorted(str(p.resolve()) for p in declared.values() if p.is_file())
    problems, excluded = OP.compare_snapshots(before, after, expects, OP.CONTROLLER_PREFIXES)
    moved = sorted(k for k in set(before["pinned_files"]) | set(after["pinned_files"])
                   if before["pinned_files"].get(k) != after["pinned_files"].get(k))  # fmt: skip
    if moved:
        problems.append(
            f"pinned files changed: {len(moved)} (meter / draw record / tracked controller-prefix files)"
        )
    kit = K.check(wd, LABEL_PASS)
    if kit["violations"]:
        problems.append(f"labelkit check: {len(kit['violations'])} violations "
                        f"({sorted({v['code'] for v in kit['violations']})})")  # fmt: skip
    if problems:
        body = do_void(run, wave, "post-check failed")
        body |= {"problems": problems, "controller_excluded": excluded, "handbacks": hb}
        write_json(wd / "voided.json", body)
        return 4, body
    view = {s: read_jsonl(Path(plan["sublanes"][s]["view_path"])) for s in declared}
    results = {s: validate_answers(view[s], declared[s]) for s in sorted(declared)}
    pids = planted_ids(plan)
    for s, r in results.items():
        if r["ok"] and (ans_dir / f"answers-{s}.jsonl").exists():
            raise SitRefused(f"answers-{s}.jsonl already exists in the answers dir: nothing copied")
    st = run.state()
    regrade: list[str] = []
    lenient_final: list[str] = []
    for s, r in results.items():
        v = st["sublanes"][s]
        if not r["ok"]:
            v.update(status="pending", failures=int(v.get("failures", 0)) + 1)
            continue
        stripped, pl = strip_planted(declared[s].read_bytes(), pids)
        pg = run.lo / "planted-grades" / f"{s}-{wave}.jsonl"
        pg.parent.mkdir(parents=True, exist_ok=True)
        _excl(pg, b"".join(_line(x) for x in pl))
        psum = sum(planted_grade(x) for x in pl)
        trip = psum >= LENIENT_SUBLANE_MEAN * len(pl)
        v.setdefault("planted_attempts", []).append(
            {"wave": wave, "n": len(pl), "sum": psum, "trip": trip}
        )
        if trip and int(v.get("lenient_regrades", 0)) < MAX_LENIENT_REGRADES:
            v.update(status="pending", lenient_regrades=int(v.get("lenient_regrades", 0)) + 1)
            regrade.append(s)
            continue
        ans_dir.mkdir(parents=True, exist_ok=True)
        _excl(ans_dir / f"answers-{s}.jsonl", stripped, 0o644)
        v.update(status="accepted", answers_sha256=sha_bytes(stripped), lenient_final=trip,
                 planted_final={"n": len(pl), "sum": psum, "file": str(pg), "sha256": sha_file(pg)},
                 handback=hb.get(s))  # fmt: skip
        if trip:
            lenient_final.append(s)
    st["waves"][wave] = "closed"
    run.save(st)
    failed = sorted(s for s, r in results.items() if not r["ok"])
    want = {s: int(meta["lanes"][s]["records"]) for s in hb}
    body = {"wave": wave, "problems": [], "controller_excluded": excluded,
            "accepted": len(results) - len(failed) - len(regrade), "failed": len(failed), "failed_sublanes": failed,
            "failed_counts": {s: {k: v for k, v in results[s].items() if k not in ("ok", "file")} for s in failed},
            "lenient_regrade_sublanes": sorted(regrade), "lenient_final_sublanes": sorted(lenient_final),
            "handbacks": hb, "handbacks_missing": len(set(meta["lanes"]) - set(hb)),
            "handback_count_mismatch": sum(1 for s, h in hb.items()
                                           if h["received"] != want[s] or h["written"] != want[s])}  # fmt: skip
    write_json(wd / "closed.json", body)
    return (5 if failed or regrade else 0), body


def do_ready(run: Run, *, label_map: Path) -> dict[str, Any]:
    plan, st = run.plan(), run.state()
    ans_dir = Path(plan["answers_dir"])
    problems: list[str] = source_problems(plan) + view_problems(plan)
    accepted = {s for s, v in st["sublanes"].items() if v["status"] == "accepted"}
    if accepted != set(plan["sublanes"]):
        problems.append(
            f"{len(set(plan['sublanes']) - accepted)} of {len(plan['sublanes'])} sub-lanes not accepted"
        )
    files = {p.name for p in ans_dir.glob("answers-*.jsonl")} if ans_dir.is_dir() else set()
    want = {f"answers-{s}.jsonl" for s in accepted}
    if files != want:
        problems.append(
            f"answers dir: {len(files - want)} unexpected, {len(want - files)} missing answers files"
        )
    seen: dict[str, int] = {}
    invalid = 0
    for s in sorted(accepted):
        p = ans_dir / f"answers-{s}.jsonl"
        if not p.is_file():
            continue
        if sha_file(p) != st["sublanes"][s].get("answers_sha256"):
            problems.append(f"answers-{s}.jsonl changed since acceptance")
        invalid += not validate_answers(read_jsonl(Path(plan["sublanes"][s]["path"])), p)["ok"]
        for r in read_jsonl(p):
            seen[str(r.get("label_id"))] = seen.get(str(r.get("label_id")), 0) + 1
    for f in sorted(files - want):  # a stray file is what runline 12's glob would ALSO read
        for r in read_jsonl(ans_dir / f):
            seen[str(r.get("label_id"))] = seen.get(str(r.get("label_id")), 0) + 1
    lm = set(json.loads(Path(label_map).read_text(encoding="utf-8")))
    twice = sum(1 for v in seen.values() if v > 1)
    unknown = len(set(seen) - lm)
    missing = len(lm - set(seen))
    if invalid:
        problems.append(f"{invalid} accepted answers files fail re-validation")
    if twice or unknown or missing:
        problems.append(
            f"label ids: {missing} unanswered, {twice} answered more than once, {unknown} unknown"
        )
    # RULE 2 (pooled) over the FINAL accepted answers
    pn = psum = 0
    for s in sorted(accepted):
        pf = st["sublanes"][s].get("planted_final") or {}
        if not pf or not Path(pf["file"]).is_file() or sha_file(Path(pf["file"])) != pf["sha256"]:
            problems.append(f"sub-lane {s}: its planted grades are missing or changed")
            continue
        pn += int(pf["n"])
        psum += int(pf["sum"])
    no_reading = pn > 0 and Fraction(psum, pn) >= Fraction(str(POOLED_MEAN_NO_READING))
    hbs = [st["sublanes"][s].get("handback") for s in sorted(accepted)]
    planted = {"n": pn, "sum": psum, "mean": round(psum / pn, 4) if pn else None,
               "no_reading_at_mean": POOLED_MEAN_NO_READING,
               "lenient_regraded_sublanes": sum(1 for v in st["sublanes"].values() if v.get("lenient_regrades")),
               "lenient_final_sublanes": sum(1 for s in accepted if st["sublanes"][s].get("lenient_final")),
               "early_no_reading": st.get("early_no_reading"),
               "verdict": "NO READING" if st.get("early_no_reading") else
                          (None if problems or not pn else ("NO READING" if no_reading else "PASS"))}  # fmt: skip
    return {"label_map_ids": len(lm), "answered": len(seen), "sublanes_accepted": len(accepted),
            "sublanes": len(plan["sublanes"]), "answers_files": len(files), "problems": problems,
            "planted": planted, "pool_defects_reported": sum(int(h["pool_defects"]) for h in hbs if h),
            "handbacks_missing": sum(1 for h in hbs if not h),
            "ready": not problems and planted["verdict"] == "PASS"}  # fmt: skip


def do_status(run: Run) -> dict[str, Any]:
    st = run.state()
    by: dict[str, int] = {}
    for v in st["sublanes"].values():
        by[v["status"]] = by.get(v["status"], 0) + 1
    return {"sublanes": len(st["sublanes"]), "by_status": dict(sorted(by.items())), "waves": st["waves"],
            "attempts_max": max((v["attempts"] for v in st["sublanes"].values()), default=0),
            "lenient_regraded": sum(1 for v in st["sublanes"].values() if v.get("lenient_regrades")),
            "held": sum(1 for v in st["sublanes"].values()
                        if v["status"] == "pending" and int(v.get("failures", 0)) >= MAX_FAILURES)}  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    from cs3_labels import OPTION_B_HARD_STOP

    # MAJOR-1 / MINOR-4 of the r1 review: the hard stop and the registration tag are CODE constants — no CLI flag.
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    pf = sub.add_parser("preflight")
    for k in ("--labels-dir", "--draw-record", "--meter", "--repo", "--agent-def"):
        pf.add_argument(k, type=Path, required=True)
    pl = sub.add_parser("plan")
    for k in (
        "--run-root",
        "--labels-dir",
        "--draw-record",
        "--answers-dir",
        "--repo",
        "--pack",
        "--lo-dir",
    ):
        pl.add_argument(k, type=Path, required=True)
    pl.add_argument("--per-shard", type=int, default=PER_SHARD_DEFAULT)
    op = sub.add_parser("open")
    for k in ("--run-root", "--scratch-root", "--repo", "--meter", "--agent-def"):
        op.add_argument(k, type=Path, required=True)
    op.add_argument("--wave", required=True)
    op.add_argument("--max-agents", type=int, default=MAX_AGENTS)
    op.add_argument("--sublane", action="append", default=[])
    op.add_argument(
        "--include-held",
        action="store_true",
        help="re-dispatch HELD sub-lanes (after the relay only)",
    )
    cl = sub.add_parser("close")
    for k in ("--run-root", "--scratch-root", "--repo"):
        cl.add_argument(k, type=Path, required=True)
    cl.add_argument("--wave", required=True)
    cl.add_argument(
        "--handback", action="append", default=[], help="sNNkM=received,written,defects"
    )
    vd = sub.add_parser("void")
    vd.add_argument("--run-root", type=Path, required=True)
    vd.add_argument("--wave", required=True)
    vd.add_argument("--reason", required=True)
    rd = sub.add_parser("ready")
    rd.add_argument("--run-root", type=Path, required=True)
    rd.add_argument("--label-map", type=Path, required=True)
    ss = sub.add_parser("status")
    ss.add_argument("--run-root", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "preflight":
            rep = preflight(labels_dir=a.labels_dir, draw_record=a.draw_record, meter=a.meter, repo=a.repo,
                            agent_def=a.agent_def, hard_stop=OPTION_B_HARD_STOP)  # fmt: skip
            for k in ("draw", "meter", "rubric", "agent"):
                print(f"{k}: {json.dumps(rep[k], sort_keys=True)}")
            print("PREFLIGHT", "OK" if rep["ok"] else "REFUSE")
            return 0 if rep["ok"] else 3
        if a.cmd == "plan":
            print(json.dumps(do_plan(Run(a.run_root), labels_dir=a.labels_dir, draw_record=a.draw_record,
                                     answers_dir=a.answers_dir, repo=a.repo, per_shard=a.per_shard, pack=a.pack,
                                     lo_dir=a.lo_dir)))  # fmt: skip
            return 0
        if a.cmd == "open":
            rep = do_open(Run(a.run_root), a.wave, scratch_root=a.scratch_root, repo=a.repo, meter=a.meter,
                          agent_def=a.agent_def, hard_stop=OPTION_B_HARD_STOP, max_agents=a.max_agents, only=a.sublane,
                          include_held=a.include_held)  # fmt: skip
            print(json.dumps({k: rep[k] for k in ("wave", "agents", "records", "first_dispatch", "planted_first",
                                                  "re_dispatch", "held_for_relay")}
                             | {"meter_total_after": rep["admit"]["meter_total_after"]}))  # fmt: skip
            print(
                f"DISPATCH TABLE {rep['wave']}: {rep['agents']} agents, subagent_type {AGENT_NAME} (Fable 5.1), ONE message"
            )
            for s, v in sorted(rep["dispatch"].items()):
                print(
                    f"  {s}: records {v['records']} | prompt = 'Your complete task instructions are the content of "
                    f"{v['prompt']} — Read that file first and follow it exactly.'"
                )
            return 0
        if a.cmd == "close":
            rc, body = do_close(Run(a.run_root), a.wave, repo=a.repo, scratch_root=a.scratch_root,
                                handbacks=parse_handbacks(a.handback))  # fmt: skip
            print(json.dumps(body, sort_keys=True))
            return rc
        if a.cmd == "void":
            print(json.dumps(do_void(Run(a.run_root), a.wave, a.reason), sort_keys=True))
            return 0
        if a.cmd == "ready":
            rep = do_ready(Run(a.run_root), label_map=a.label_map)
            print(json.dumps(rep, sort_keys=True))
            if rep["planted"]["verdict"] == "NO READING":
                print("NO READING (planted grader check, rule 2: leniency is widespread)")
                return 6
            if rep["problems"]:
                print("NOT READY")
                return 3
            print("READY" if rep["ready"] else "NOT READY")
            return 0 if rep["ready"] else 3
        print(json.dumps(do_status(Run(a.run_root)), sort_keys=True))
        return 0
    except SitRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
