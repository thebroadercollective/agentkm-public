"""M12 KIT G3, THE KIT DOOR (B3; PREREG-xc2-r4 R7 (i) (c): the first label wave's own refusal; card 4.2 row 29;
CONTRACT-S3A section 5 G3).

PREREG R7 (i): "The first label wave REFUSES until, with the M12 kit and on synthesized label files, the known-good
KG1 reads PASS through S3 and the known-bads read FAIL as pinned at this tag: KB1 by L1 at 1.00, KB2 by L2 at 0.10,
KB4 by L3, KB6 by L4, KB11 by L5 at 0.10", with the two lines on L3's bar (KG1-L3@0.15 "gain", @0.05 "no gain") in en
AND ru.

``run`` executes the PINNED ``c3c4.s3_door`` (plan = common.DOOR_PLAN; c3c4's own input doors, material, S2 word and
lines) with the pinned ``c3c4.door_tools()`` whose ``seeded_labels`` is replaced by THE KIT ROUTE (``KitRoute``): the
pinned ``m12.seeded_labels`` truth -> B1's units_from_pooled and render (a rehearsal root of its own, never
dispatched) -> SYNTHESIZED reader output files (read 1 = the truth; read 2 = the truth with a seeded share of the items
flipped N <-> G, across the D-1389 trigger; read 3 = the truth on the items the trigger owes; every plant answered with
its truth letter) -> B2's fold (rehearsal mode: no audit), plants.check and consolidate -> the label file handed back
to s3_door. The door is OPEN only when ALL hold:
  (1) every line of record reads its target's own word (s3_door's word OPEN);
  (2) every line of s3_door_lines equals the TAGGED s3-door.txt (common.DOOR_TXT) line for line; the STAMP line's
      rules / plan / material sha256 are equal, its lane_head may differ;
  (3) the kit's final labels equal the truth's on every (chunk, surface) key (the pinned m12.final_label);
  (4) the route spent at least one third read (the trigger exercised).
Writes <out>/KIT-DOOR.txt: ONE key line "XP-M12KIT-DOOR: OPEN" | "XP-M12KIT-DOOR: CLOSED (<why>)", the door's lines
(s3_door's, without its own key and STAMP lines, and the kit route's counts), and ONE STAMP line (the kit head, the
rules sha256, the kit files sha256 = sha256 over the sorted "<sha256> <path>" lines of eval/tools/m12kit/**, the
material sha256, the DOOR_TXT sha256). Deterministic: two runs at one head are byte-identical. The tracked tree must
be clean and HEAD unmoved before and after (as c3c4's own door, CN-14); a refusal leaves nothing under --out.
``check_for`` is the stage-time half, on the REAL root only (A-2: <run>/local-only/door; A-18): KIT-DOOR.txt reads
OPEN and its STAMP matches the current kit (A-6: its tracked files), rules, material and tagged door file. NOT A READING; it asks the owner nothing (EVAL.10). Counts and words only (LANE.09).
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from m12kit import common as K
from m12kit import gates as G

KEY = "XP-M12KIT-DOOR:"
STAMP = "XP-M12KIT-DOOR STAMP:"
FILE = "KIT-DOOR.txt"
S3_KEY = "XP-S3-DOOR:"
S3_STAMP = "XP-S3-DOOR STAMP:"
#: the share of read 2's real items flipped N <-> G (each flip crosses the trigger's strict collapse) and its seed
FLIP_SHARE = 0.10
FLIP_SEED = "xb2-m12kit-door-1"
KIT_DIR = K.LANE / "eval" / "tools" / "m12kit"
STAMP_FIELDS = (
    "kit_head",
    "rules_sha256",
    "kit_files_sha256",
    "material_sha256",
    "door_txt_sha256",
)
#: what a stage verb compares (the kit head is G0's: the KIT TAG commit)
CHECKED_FIELDS = ("rules_sha256", "kit_files_sha256", "material_sha256", "door_txt_sha256")


# ================================================================================================== the kit files
def tracked_kit_files(kit_dir: Path = KIT_DIR) -> list[Path]:
    """A-6: the TRACKED files under eval/tools/m12kit/ (``git ls-files``, read only; never __pycache__)."""
    res = G._git(["ls-files", "-z", "--", str(Path(kit_dir).relative_to(K.LANE))], K.LANE)
    if res.returncode != 0:
        raise K.Refused("G3 KIT DOOR: git ls-files is not readable (the kit files sha needs it)")
    return [K.LANE / p for p in res.stdout.decode().split("\0") if p]


def kit_files_sha(
    kit_dir: Path = KIT_DIR, files: Callable[[Path], Sequence[Path]] | None = None
) -> str:
    """sha256 over the sorted "<sha256> <path relative to the kit dir's grandparent's parent>" lines (each with a
    newline) of the kit's tracked files (A-6; ``files`` injected in tests): for the lane, paths read
    eval/tools/m12kit/<file>."""
    root = Path(kit_dir).parents[2]
    listed = (files or tracked_kit_files)(Path(kit_dir))
    lines = sorted(
        f"{K.sha_file(p)} {Path(p).relative_to(root).as_posix()}"
        for p in listed
        if "__pycache__" not in Path(p).parts and Path(p).is_file()
    )
    return K.sha_text("".join(f"{ln}\n" for ln in lines))


# ================================================================================================== synthesized outputs
Answer = Callable[[str, str], tuple[str, str] | None]


def read_input(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A staged shard's reader INPUT lines (B1's 4.3 records)."""
    return K.read_jsonl(manifest["input_path"])


def write_outputs(manifest: Mapping[str, Any], answer: Answer, why: str = "synthesized") -> int:
    """A SYNTHESIZED reader output file for one shard (the 4.4 schema: uid, sid, kind, type, why), one line per item
    ``answer(uid, sid)`` labels (None: the item is left unlabelled). Returns the lines written."""
    rows = []
    for rec in read_input(manifest):
        for it in rec["items"]:
            a = answer(str(rec["uid"]), str(it["sid"]))
            if a is None:
                continue
            rows.append(
                {"uid": rec["uid"], "sid": it["sid"], "kind": a[0], "type": a[1], "why": why}
            )
    K.write_jsonl(manifest["output_path"], rows)
    return len(rows)


# ================================================================================================== the kit route
@dataclasses.dataclass
class RouteRecord:
    """One pass of the kit route (counts only)."""

    keys: int
    final_equal: int
    final_differ: int
    flipped: int
    thirds: int
    plants: int
    plants_right: int
    stop: bool


class KitRoute:
    """The seeded_labels the kit door hands to the pinned s3_door: (units, shares, seed) -> the kit's label file."""

    def __init__(
        self,
        kit: G.Kit,
        frames: Any,
        base: Path,
        rules: Mapping[str, Any],
        *,
        flip_share: float = FLIP_SHARE,
        flip_seed: str = FLIP_SEED,
    ) -> None:
        self.kit, self.frames, self.base, self.rules = kit, frames, Path(base), rules
        self.flip_share, self.flip_seed = flip_share, flip_seed
        self.records: list[RouteRecord] = []

    def __call__(
        self,
        units: Mapping[str, Sequence[Mapping[str, Any]]],
        shares: Mapping[str, float],
        seed: str,
    ) -> dict[str, Any]:
        from xprompt import m12
        from xprompt import synth as SY

        kit = self.kit
        truth = m12.seeded_labels(units, shares, seed)
        i = len(self.records) + 1
        root = self.base / f"route-{i}"
        if root.exists():
            raise K.Refused("G3 KIT DOOR: a route root exists (the door writes once)")
        root.mkdir(parents=True)
        (root / K.REHEARSAL_MARK).write_text(
            "the kit door's route: synthesized reader outputs, never dispatched\n", encoding="utf-8"
        )
        lo = K.local_only(root)
        kit.prompt.assemble_rubric(lo)
        pdoc = kit.plants.build(G.KIT_SEED)
        kit.plants.freeze(lo, pdoc)
        by_lang = kit.units.units_from_pooled(units, self.frames, G.KIT_SEED)
        udoc = {"schema": G.UNITS_SCHEMA, "seed": G.KIT_SEED, "by_language": by_lang}
        K.write_json(lo / "frozen" / "units.json", udoc)
        key = kit.units.label_key(udoc)
        t_read = {(str(r["chunk_id"]), str(r["surface"])): r["reads"][0] for r in truth["units"]}
        if set(t_read) != {(c, s) for c, s, _lang in key.values()}:
            raise K.Refused(
                "G3 KIT DOOR: B1's units are not the truth file's (chunk, surface) keys"
            )
        answers = {
            k: (str(t_read[(c, s)]["kind"]), str(t_read[(c, s)]["type"]))
            for k, (c, s, _lang) in key.items()
        }
        plant = {
            (str(p["uid"]), str(p["items"][0]["sid"])): (str(p["truth"]), "none")
            for p in pdoc.get("plants") or []
        }
        flips = {
            tuple(x.split("\x1f", 1))
            for x in SY.choose(
                [f"{u}\x1f{s}" for u, s in answers],
                self.flip_share,
                self.flip_seed,
                f"door-flip:{i}",
            )
        }

        def read1(uid: str, sid: str) -> tuple[str, str] | None:
            return answers.get((uid, sid)) or plant.get((uid, sid))

        def read2(uid: str, sid: str) -> tuple[str, str] | None:
            a = answers.get((uid, sid))
            if a is None:
                return plant.get((uid, sid))
            if (uid, sid) in flips:
                return ({"N": "G", "G": "N"}.get(a[0], a[0]), a[1])
            return a

        flat = [u for lang in sorted(by_lang) for u in by_lang[lang]]
        pool = list(pdoc.get("plants") or [])

        def sel(language: str, shard_id: str) -> Any:
            return kit.plants.select(pdoc, language, key=shard_id)

        mans: list[dict[str, Any]] = []
        for slot, ans in ((1, read1), (2, read2)):
            for m in kit.render.render(flat, pool, slot, "main", slot, lo, select=sel):
                write_outputs(m, ans)
                mans.append(dict(m))
        f = kit.collect.fold(lo, udoc, pdoc, mans, rules=self.rules)
        owed = list(f.get("owed_third") or [])
        if owed:
            om: dict[str, list[str]] = {}
            for k in owed:
                u, s = kit.collect.unkey(str(k))
                om.setdefault(u, []).append(s)
            owners = [u for u in flat if str(u["uid"]) in om]
            for m in kit.render.render(owners, pool, 3, "third", 3, lo, select=sel, owed=om):
                write_outputs(m, read1)
                mans.append(dict(m))
            f = kit.collect.fold(lo, udoc, pdoc, mans, rules=self.rules)
        pres = kit.plants.check(pdoc, f)
        labels = dict(kit.consolidate.label_file(self.rules, udoc, f, pres))
        kit.consolidate.write(lo, labels)
        self.records.append(self._record(truth, labels, len(flips), len(owed), pres))
        return labels

    def _record(
        self,
        truth: Mapping[str, Any],
        labels: Mapping[str, Any],
        flipped: int,
        thirds: int,
        pres: Mapping[str, Any],
    ) -> RouteRecord:
        from xprompt import m12

        def finals(doc: Mapping[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
            return {
                (str(r["chunk_id"]), str(r["surface"])): m12.final_label(self.rules, r["reads"])
                for r in doc.get("units") or []
            }

        t, k = finals(truth), finals(labels)
        equal = sum(1 for key, v in t.items() if k.get(key) == v)
        return RouteRecord(
            keys=len(t),
            final_equal=equal,
            final_differ=len(set(t) | set(k)) - equal,
            flipped=flipped,
            thirds=thirds,
            plants=int(pres.get("planted") or 0),
            plants_right=int(pres.get("planted") or 0) - int(pres.get("missed") or 0),
            stop=bool(pres.get("stop")),
        )


# ================================================================================================== the door's lines
def parse_stamp(line: str, prefix: str) -> dict[str, str]:
    """A STAMP line's "<field> <value>" pairs."""
    words = line[len(prefix) :].split()
    if len(words) % 2:
        raise K.Refused("G3 KIT DOOR: a STAMP line that is not field / value pairs")
    return dict(zip(words[0::2], words[1::2], strict=True))


def compare(lines: Sequence[str], tagged: Sequence[str]) -> tuple[int, list[str]]:
    """(lines equal, problems): line for line against the tagged s3-door.txt; the STAMP's rules / plan / material
    sha256 equal, its lane_head free."""
    probs: list[str] = []
    if len(lines) != len(tagged):
        probs.append(f"{len(lines)} lines against the tagged file's {len(tagged)}")
    equal = other = 0
    stamp_bad = False
    for a, b in zip(lines, tagged, strict=False):
        if a.startswith(S3_STAMP) and b.startswith(S3_STAMP):
            sa, sb = parse_stamp(a, S3_STAMP), parse_stamp(b, S3_STAMP)
            if all(
                sa.get(f) and sa.get(f) == sb.get(f)
                for f in ("rules_sha256", "plan_sha256", "material_sha256")
            ):
                equal += 1
            else:
                stamp_bad = True
        elif a == b:
            equal += 1
        else:
            other += 1
    if stamp_bad:
        probs.append("the STAMP's rules / plan / material sha256 differ from the tagged STAMP")
    if other:
        probs.append(f"{other} line(s) differ from the tagged s3-door.txt")
    return equal, probs


def door_lines(
    word: str,
    why: Sequence[str],
    s3_lines: Sequence[str],
    cmp_equal: int,
    tagged_n: int,
    stamp_same: bool,
    head_same: bool,
    records: Sequence[RouteRecord],
    stamp: Mapping[str, str],
    flip_share: float,
) -> list[str]:
    key = f"{KEY} OPEN" if word == "OPEN" else f"{KEY} CLOSED ({'; '.join(why)})"
    out = [
        key,
        f"XP-M12KIT-DOOR LINES: {cmp_equal} of {tagged_n} equal to the tagged s3-door.txt (STAMP rules / plan / "
        f"material sha256 equal {'yes' if stamp_same else 'no'}; lane_head {'same' if head_same else 'differs'})",
    ]
    for i, r in enumerate(records, 1):
        out.append(
            f"XP-M12KIT-DOOR ROUTE {i}: keys {r.keys}; final labels equal to the truth on {r.final_equal} of "
            f"{r.keys} (differ {r.final_differ}); reads 1 and 2 split on {r.flipped} item(s) (flip share "
            f"{flip_share:.2f}); third reads spent {r.thirds}; plants answered right {r.plants_right} of {r.plants}; "
            f"known answers stop {'yes' if r.stop else 'no'}"
        )
    out += [ln for ln in s3_lines if not (ln.startswith(S3_KEY) or ln.startswith(S3_STAMP))]
    out.append(f"{STAMP} " + " ".join(f"{f} {stamp[f]}" for f in STAMP_FIELDS))
    return out


# ================================================================================================== run
def _discard(out: Path, made: bool) -> None:
    if not out.is_dir():
        return
    for child in out.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    if made:
        out.rmdir()


def load_plan(plan_path: Path) -> dict[str, Any]:
    from xprompt import c3c4 as C

    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    if plan.get("schema") != C.PLAN_SCHEMA:
        raise K.Refused(f"G3 KIT DOOR: the plan is not {C.PLAN_SCHEMA}")
    plan["_path"] = str(plan_path)
    return plan


def run(
    out: Path,
    *,
    plan_path: Path = K.DOOR_PLAN,
    rules_path: Path = K.RULES,
    door_txt: Path = K.DOOR_TXT,
    rules: Mapping[str, Any] | None = None,
    kit: G.Kit | None = None,
    tools: Any = None,
    ports: Any = None,
    git: G.GitProbe | None = None,
    head: str | None = None,
    s2_word: str | None = None,
    kit_dir: Path = KIT_DIR,
    kit_files: Callable[[Path], Sequence[Path]] | None = None,
    flip_share: float = FLIP_SHARE,
) -> tuple[str, list[str]]:
    """``door --out D``: the kit door into an EMPTY (or absent) D. Returns (OPEN | CLOSED, KIT-DOOR.txt's lines)."""
    from xprompt import c3c4 as C
    from xprompt import legr_score as LS
    from xprompt import margins as MG
    from xprompt import synth as SY

    out = Path(out)
    made = not out.exists()
    if out.exists() and any(out.iterdir()):
        raise K.Refused("G3 KIT DOOR: --out is not empty (the door writes once)")
    git = git or G.git_probe()
    started = False
    try:
        plan = load_plan(Path(plan_path))
        rules = dict(rules) if rules is not None else MG.load_rules(Path(rules_path))
        C.s3_door_doors(plan, rules)
        tagged = Path(door_txt).read_text(encoding="utf-8").splitlines()
        if git.tree_dirty() != 0:
            raise K.Refused(
                "G3 KIT DOOR: the lane's tracked tree is not clean (the STAMP would name code that did not run)"
            )
        h0 = head if head is not None else git.head()
        started = True
        for anc in (
            out,
            *out.parents,
        ):  # A-2: D = <run>/local-only/door: the run root's local-only made 0700 first
            if anc.name == "local-only":
                K.local_only(anc.parent)
                break
        route = KitRoute(
            kit or G.Kit(),
            LS.load_frames(Path(plan["s0"]["frames"])),
            out / "route",
            rules,
            flip_share=flip_share,
        )
        base = tools if tools is not None else C.door_tools()
        doc = C.s3_door(
            plan,
            rules,
            Path(rules_path),
            out / "work",
            ports=ports,
            tools=dataclasses.replace(base, seeded_labels=route),
            head=h0,
            s2_word=s2_word,
        )
        s3_lines = C.s3_door_lines(doc)
        if git.tree_dirty() != 0 or (head is None and git.head() != h0):
            raise K.Refused("G3 KIT DOOR: the tree went dirty or HEAD moved during the run")
    except (
        K.Refused,
        C.C3C4Refused,
        SY.SynthRefused,
        MG.Refused,
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        if started:
            _discard(out, made)
        if isinstance(exc, K.Refused):
            raise
        raise K.Refused(f"G3 KIT DOOR: {type(exc).__name__}: {exc}") from exc
    equal, probs = compare(s3_lines, tagged)
    why: list[str] = []
    if doc["word"] != "OPEN":
        why.append(f"the door's lines read CLOSED ({', '.join(doc['failed'])})")
    why += probs
    differ = sum(r.final_differ for r in route.records)
    if not route.records:
        why.append("the kit route never ran")
    if differ:
        why.append(f"the kit's final labels differ from the truth on {differ} key(s)")
    if not sum(r.thirds for r in route.records):
        why.append("the route spent no third read (the trigger not exercised)")
    stamp_same = not any(p.startswith("the STAMP") for p in probs)
    tstamp = next((ln for ln in tagged if ln.startswith(S3_STAMP)), "")
    head_same = bool(tstamp) and parse_stamp(tstamp, S3_STAMP).get("lane_head") == h0
    stamp = {
        "kit_head": h0,
        "rules_sha256": K.sha_file(Path(rules_path)),
        "kit_files_sha256": kit_files_sha(kit_dir, kit_files),
        "material_sha256": str(doc["material_sha256"]),
        "door_txt_sha256": K.sha_file(Path(door_txt)),
    }
    word = "CLOSED" if why else "OPEN"
    lines = door_lines(
        word,
        why,
        s3_lines,
        equal,
        len(tagged),
        stamp_same,
        head_same,
        route.records,
        stamp,
        flip_share,
    )
    K.write_text(out / FILE, "\n".join(lines) + "\n")
    return word, lines


# ================================================================================================== the stage-time check
def door_dir_for(run_root: Path) -> Path:
    """A-2: a run root's kit door is <run>/local-only/door (``door --out`` writes it there)."""
    return Path(run_root) / "local-only" / "door"


def current_stamp(
    *,
    kit_dir: Path = KIT_DIR,
    rules_path: Path = K.RULES,
    door_txt: Path = K.DOOR_TXT,
    plan_path: Path = K.DOOR_PLAN,
) -> dict[str, str]:
    from xprompt import c3c4 as C

    return {
        "rules_sha256": K.sha_file(rules_path),
        "kit_files_sha256": kit_files_sha(kit_dir),
        "material_sha256": str(C.material_shas(load_plan(plan_path))["material_sha256"]),
        "door_txt_sha256": K.sha_file(door_txt),
    }


def check(door_dir: Path, current: Mapping[str, str] | None = None) -> None:
    """G3 at stage time: <door_dir>/KIT-DOOR.txt has ONE key line, reading OPEN, and ONE STAMP whose rules, kit
    files, material and tagged-door sha256 are the current ones."""
    p = Path(door_dir) / FILE
    if not p.is_file():
        raise K.Refused("G3 KIT DOOR: no KIT-DOOR.txt (run the kit door first)")
    lines = p.read_text(encoding="utf-8").splitlines()
    keys = [ln for ln in lines if ln.startswith(KEY)]
    stamps = [ln for ln in lines if ln.startswith(STAMP)]
    if len(keys) != 1 or not lines or lines[0] != f"{KEY} OPEN":
        raise K.Refused("G3 KIT DOOR: KIT-DOOR.txt does not read OPEN")
    if len(stamps) != 1:
        raise K.Refused("G3 KIT DOOR: KIT-DOOR.txt holds no single STAMP line")
    got = parse_stamp(stamps[0], STAMP)
    want = dict(current) if current is not None else current_stamp()
    moved = [f for f in CHECKED_FIELDS if got.get(f) != want.get(f)]
    if moved:
        raise K.Refused(
            f"G3 KIT DOOR: the STAMP does not match the current kit ({', '.join(moved)} moved): run the door again"
        )


def check_for(run_root: Path) -> list[str]:
    """The stage verbs' G3 (gates.Env.door_check), on the REAL root only (A-18): a rehearsal root is not checked and
    says so."""
    if K.is_rehearsal(run_root):
        return [G.REHEARSAL_NOTE]
    check(door_dir_for(run_root))
    return []
