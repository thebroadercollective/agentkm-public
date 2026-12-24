"""M12 KIT: THE COLLECTOR, THE CLOSED-SCHEMA VALIDATOR AND THE FOLD (B2; CONTRACT-S3A sections 4.2-4.5; no model).

The GQ3 kit's collector (gq3kit/collect.py) re-cut for the M12 unit (one passage, many items; one output line an
item). Ids and labels stay under the run root's local-only/ (LANE.09); every printed line is counts.

READ ONLY WHAT WAS AUDITED (LANE.04; R-143-42): on a REAL run root a shard's output is opened only when the LATEST
round_audit mark naming the shard (passes/*.start.json) has an audit record (passes/*.audit.json) that found the shard
clean on the SAME output bytes (its recorded output sha256 equals the file's now; an audited ABSENT output is the same
absent bytes) and that names the manifest's own output path. Anything else is "unaudited": the shard's items are
pending (neither owed nor exhausted) and its output is never opened. A rehearsal root (common.is_rehearsal) skips the
audit and nothing else.
THE CLOSED SCHEMA (the addendum's OUTPUT; fail-closed; every refused class counted; never a default label):
  keys exactly uid, sid, kind, type, why; (uid, sid) one of the SHARD's items (read from the shard's own input file);
  kind = the sealed rows_rule.parse_label (whitespace / zero-width / format codepoints stripped, upper-cased, one of
  N G H V O U); type stripped of the same codepoints (WS) and lower-cased, one of m12.label.type; why a string (a why
  over 12 words is COUNTED, never refused: no rule reads it).
  REFUSED LINE CLASSES: not JSON, not an object, keys not the schema's, unknown (uid, sid), why not a string, refused
  kind, refused type, a (uid, sid) with two or more lines (ALL its lines refused: the item is unlabelled in that read).
  An empty or missing output: every item of the shard unlabelled ("empty output" / "missing output" counted).
THE FOLD (fold): per real item (uid, sid) and read slot (1, 2, 3) the read of the LATEST staged shard (wave, then shard
  id) holding a valid line for it. OWED RE-ISSUE: an item of a read shard of slot 1 or 2 without a valid label there,
  or of a read third shard without a valid third read; EXHAUSTED when a read re-issue shard of that slot already held
  it (a STOP to the controller, never a default label). THIRD READS OWED: reads 1 and 2 split as trigger.needs_third
  reads them (controller D-1389) and no third read held or pending; any other split is counted ("disagreement").
  PLANTS are keyed (plant uid, shard) - a lane-read is (shard, slot) and a shard has one slot (OD-3) - and checked by
  plants.check; an unlabelled plant read is listed, never defaulted.
"""

from __future__ import annotations

import collections
import functools
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from km.common.jsonl import jsonl_lines
from m12kit import pins, trigger
from m12kit import units as U
from m12kit.common import Refused, dumps, is_rehearsal, read_json, sha_file, write_text

#: the whitespace / zero-width / format codepoints stripped from a kind and a type (the sealed rows_rule's own set)
WS = "".join(
    chr(c)
    for c in (
        0x09, 0x0A, 0x0D, 0x20, 0xA0, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008,
        0x2009, 0x200A, 0x200B, 0x200C, 0x200D, 0x2028, 0x2029, 0x202F, 0x205F, 0x2060, 0x3000, 0xFEFF,
    )
)  # fmt: skip
OUT_KEYS = frozenset({"uid", "sid", "kind", "type", "why"})
WHY_WORDS_MAX = 12
SLOTS = (1, 2, 3)
KINDS = ("canary", "main", "third", "reissue")
SEP = "|"
FOLD_SCHEMA = "xp-m12kit-fold/1"
_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


@functools.cache
def rows_rule() -> ModuleType:
    """The sealed ROWS rule (gq3a/tools/rows_rule.py; sha checked once a process)."""
    return pins.module("rows_rule")


def key(uid: str, sid: str) -> str:
    """The fold's JSON key of an item (uid and sid are opaque hex ids: the separator cannot occur in them)."""
    return f"{uid}{SEP}{sid}"


def unkey(k: str) -> tuple[str, str]:
    a, b = k.split(SEP, 1)
    return a, b


def label_types(rules: Mapping[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    """(m12.label.kind, m12.label.type); refuses when the kinds are not the sealed rule's letters."""
    lab = rules.get("m12", {}).get("label") if isinstance(rules.get("m12"), Mapping) else None
    if (
        not isinstance(lab, Mapping)
        or not isinstance(lab.get("kind"), list)
        or not isinstance(lab.get("type"), list)
    ):
        raise Refused("rules data: no m12.label.kind / m12.label.type")
    kinds = frozenset(str(k) for k in lab["kind"])
    if kinds != frozenset(rows_rule().ROWS_CLASSES):
        raise Refused("rules data: m12.label.kind is not the sealed rows_rule's letters")
    return kinds, frozenset(str(t) for t in lab["type"])


# ------------------------------------------------------------------------------------------------- one line
def item_of(obj: Any, known: Collection[tuple[str, str]]) -> tuple[str, str] | str:
    """The (uid, sid) one output object names, or the refused class that stops it naming one."""
    if not isinstance(obj, dict):
        return "not an object"
    if frozenset(obj) != OUT_KEYS:
        return "keys not the schema's"
    uid, sid = obj["uid"], obj["sid"]
    if not isinstance(uid, str) or not isinstance(sid, str) or (uid, sid) not in known:
        return "unknown (uid, sid)"
    return uid, sid


def parse_line(
    obj: Any, known: Collection[tuple[str, str]], types: Collection[str]
) -> dict[str, Any] | str:
    """One parsed output object -> {uid, sid, kind, type, why_over} or the refused class (contract 4.4)."""
    it = item_of(obj, known)
    if isinstance(it, str):
        return it
    uid, sid = it
    if not isinstance(obj["why"], str):
        return "why not a string"
    try:
        kind = rows_rule().parse_label(obj["kind"])
    except ValueError:
        return "refused kind"
    typ = obj["type"].strip(WS).lower() if isinstance(obj["type"], str) else None
    if typ not in types:
        return "refused type"
    return {
        "uid": uid,
        "sid": sid,
        "kind": str(kind),
        "type": typ,
        "why_over": len(obj["why"].split()) > WHY_WORDS_MAX,
    }


# ------------------------------------------------------------------------------------------------- one shard
def _under(lo: Path, p: Path | str) -> Path:
    q = Path(p).resolve()
    if not q.is_relative_to(lo.resolve()):
        raise Refused(
            f"a manifest path is outside the run root's local-only/ ({Path(p).name}; LANE.09)"
        )
    return q


def shard_items(lo: Path, manifest: Mapping[str, Any]) -> set[tuple[str, str]]:
    """The (uid, sid) items the shard's own input file holds; its uids must be exactly the manifest's uids and
    plant_uids (else a kit defect: refused)."""
    p = _under(lo, manifest["input_path"])
    if not p.is_file():
        raise Refused(f"shard {manifest['shard_id']}: its input file is missing (kit defect)")
    items: set[tuple[str, str]] = set()
    uids: set[str] = set()
    for ln in jsonl_lines(p.read_text(encoding="utf-8")):  # OI-740: split on "\n" only
        if not ln.strip():
            continue
        rec = json.loads(ln)
        uid = str(rec["uid"])
        if uid in uids:
            raise Refused(f"shard {manifest['shard_id']}: a uid twice in its input (kit defect)")
        uids.add(uid)
        for it in rec["items"]:
            items.add((uid, str(it["sid"])))
    want = {str(u) for u in manifest["uids"]} | {str(u) for u in manifest["plant_uids"]}
    if uids != want:
        raise Refused(
            f"shard {manifest['shard_id']}: its input's uids are not the manifest's (kit defect)"
        )
    if "items" in manifest and int(manifest["items"]) != len(items):
        raise Refused(
            f"shard {manifest['shard_id']}: its input holds {len(items)} items, the manifest says "
            f"{manifest['items']} (kit defect)"
        )
    return items


def audited(lo: Path, manifest: Mapping[str, Any]) -> bool:
    """The LATEST round_audit mark naming the shard has an audit record finding it clean on the output's current bytes
    (an audited absent output: still absent), and the mark names the manifest's own output path."""
    sid = str(manifest["shard_id"])
    marks: list[tuple[str, str, Path, Mapping[str, Any]]] = []
    for p in sorted((lo / "passes").glob("*.start.json")):
        rec = read_json(p)
        for s in rec.get("shards") or []:
            if s.get("shard_id") == sid:
                marks.append((str(rec.get("start") or ""), p.name, p, s))
                break
    if not marks:
        return False
    _start, _name, p, ent = max(marks, key=lambda m: (m[0], m[1]))
    a = p.with_name(p.name[: -len(".start.json")] + ".audit.json")
    if not a.is_file():
        return False
    rec = read_json(a)
    out = Path(manifest["output_path"])
    if Path(str(ent.get("output_path") or "")).resolve() != out.resolve():
        return False
    outputs = rec.get("outputs") or {}
    if (rec.get("by_shard") or {}).get(sid) != "clean" or sid not in outputs:
        return False
    now = sha_file(out) if out.is_file() else None
    return outputs[sid] == now


def read_shard(
    lo: Path,
    manifest: Mapping[str, Any],
    rehearsal: bool,
    *,
    rules: Mapping[str, Any] | None = None,
    items: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """-> {status: read | unaudited, labels: {(uid, sid): {kind, type}}, errors: {class: lines}, why_over, items,
    unlabelled}. On a real root the output is opened only when ``audited``; a rehearsal skips the audit only."""
    rules = trigger.pinned_rules() if rules is None else rules
    _kinds, types = label_types(rules)
    known = shard_items(lo, manifest) if items is None else items
    out = _under(lo, manifest["output_path"])
    base: dict[str, Any] = {"labels": {}, "errors": {}, "why_over": 0, "items": len(known)}
    if not rehearsal and not audited(lo, manifest):
        return base | {"status": "unaudited", "unlabelled": 0}
    errs: collections.Counter[str] = collections.Counter()
    if not out.is_file():
        errs["missing output"] += 1
        return base | {"status": "read", "errors": dict(errs), "unlabelled": len(known)}
    text = out.read_text(encoding="utf-8", errors="replace")
    named: dict[tuple[str, str], list[Any]] = collections.defaultdict(list)
    for ln in text.split("\n"):
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except json.JSONDecodeError:
            errs["not JSON"] += 1
            continue
        it = item_of(obj, known)
        if isinstance(it, str):
            errs[it] += 1
            continue
        named[it].append(obj)
    labels: dict[tuple[str, str], dict[str, str]] = {}
    why_over = 0
    for k, objs in named.items():
        if (
            len(objs) > 1
        ):  # every line naming the item is refused, whatever else it holds (contract 4.4)
            errs["a (uid, sid) with two or more lines"] += len(objs)
            continue
        r = parse_line(objs[0], known, types)
        if isinstance(r, str):
            errs[r] += 1
            continue
        labels[k] = {"kind": r["kind"], "type": r["type"]}
        why_over += bool(r["why_over"])
    if not text.strip():
        errs["empty output"] += 1
    return base | {
        "status": "read",
        "labels": labels,
        "errors": dict(errs),
        "why_over": why_over,
        "unlabelled": len(known) - len(labels),
    }


# ------------------------------------------------------------------------------------------------- the fold
def label_key(units_doc: Mapping[str, Any]) -> dict[tuple[str, str], tuple[str, str, str]]:
    """B1's units.label_key (contract 4.1): {(uid, sid): (chunk_id, surface, language)}."""
    return U.label_key(units_doc)


def _plant_items(plants: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for p in plants.get("plants") or []:
        out[str(p["uid"])] = p
    if not out:
        raise Refused("plants: no planted unit (kit defect)")
    return out


def _check_manifest(m: Mapping[str, Any]) -> None:
    for k in (
        "shard_id",
        "wave",
        "kind",
        "slot",
        "language",
        "uids",
        "plant_uids",
        "input_path",
        "output_path",
    ):
        if k not in m:
            raise Refused(f"a shard manifest lacks {k!r} (contract 4.2)")
    if m["kind"] not in KINDS or int(m["slot"]) not in SLOTS or not _SAFE.match(str(m["shard_id"])):
        raise Refused(f"shard manifest {m['shard_id']!r}: kind, slot or id outside contract 4.2")
    if m["kind"] == "third" and int(m["slot"]) != 3:
        raise Refused(f"shard {m['shard_id']}: a third shard is read in slot 3")


def fold(
    lo: Path,
    units_doc: Mapping[str, Any],
    plants: Mapping[str, Any],
    manifests: Sequence[Mapping[str, Any]],
    *,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The reads of the given shards (the caller names which: a wave subset is a fold of its own), the owed work, the
    EXHAUSTED STOP, the third reads owed by trigger.needs_third, the disagreement count and the refused-line counts.
    JSON-native (item keys ``key(uid, sid)``; plant keys ``key(plant uid, shard id)``; slots as strings)."""
    rules = trigger.pinned_rules() if rules is None else rules
    trigger.check(rules)
    lo = Path(lo)
    if lo.name != "local-only":
        raise Refused(f"fold: {lo.name!r} is not a run root's local-only/ (LANE.09)")
    rehearsal = is_rehearsal(lo.parent)
    lk = label_key(units_doc)
    pk = _plant_items(plants)
    for m in manifests:
        _check_manifest(m)
    ids = [str(m["shard_id"]) for m in manifests]
    if len(set(ids)) != len(ids):
        raise Refused("fold: a shard manifest twice")
    order = sorted(manifests, key=lambda m: (int(m["wave"]), str(m["shard_id"])))
    reads: dict[str, dict[str, dict[str, str]]] = collections.defaultdict(dict)
    covered: dict[int, set[str]] = collections.defaultdict(set)
    pending: dict[int, set[str]] = collections.defaultdict(set)
    reissued: dict[int, set[str]] = collections.defaultdict(set)
    preads: dict[str, dict[str, Any]] = {}
    status: dict[str, dict[str, Any]] = {}
    errors: collections.Counter[str] = collections.Counter()
    why_over = 0
    for m in order:
        sid_ = str(m["shard_id"])
        slot = int(m["slot"])
        items = shard_items(lo, m)
        real_u = {str(u) for u in m["uids"]}
        real: set[str] = set()
        for uid, sid in items:
            if uid in real_u:
                if (uid, sid) not in lk:
                    raise Refused(f"shard {sid_}: an item is not in units.json (kit defect)")
                real.add(key(uid, sid))
            else:
                p = pk.get(uid)
                if p is None or [str(i["sid"]) for i in p["items"]] != [sid]:
                    raise Refused(
                        f"shard {sid_}: a planted item is not in plants.json (kit defect)"
                    )
        for puid in {str(u) for u in m["plant_uids"]}:
            if (
                puid in real_u
                or puid not in pk
                or (puid, str(pk[puid]["items"][0]["sid"])) not in items
            ):
                raise Refused(
                    f"shard {sid_}: a planted unit's one item is not in its input (kit defect)"
                )
        r = read_shard(lo, m, rehearsal, rules=rules, items=items)
        status[sid_] = {
            "status": r["status"],
            "kind": m["kind"],
            "slot": slot,
            "items": r["items"],
            "unlabelled": r["unlabelled"],
            "refused_lines": sum(r["errors"].values()),
        }
        for puid in sorted({str(u) for u in m["plant_uids"]}):
            psid = str(pk[puid]["items"][0]["sid"])
            got = r["labels"].get((puid, psid))
            preads[key(puid, sid_)] = {
                "uid": puid,
                "shard_id": sid_,
                "slot": slot,
                "shard_kind": m["kind"],
                "language": m["language"],
                "status": r["status"],
                "read": dict(got) if got else None,
            }
        if r["status"] != "read":
            pending[slot] |= real
            continue
        errors.update(r["errors"])
        why_over += int(r["why_over"])
        covered[slot] |= real
        if m["kind"] == "reissue":
            reissued[slot] |= real
        for (uid, sid), lab in r["labels"].items():
            k = key(uid, sid)
            if k in real:
                reads[k][str(slot)] = dict(lab)
    owed: dict[str, list[str]] = {}
    exhausted: dict[str, list[str]] = {}
    for slot in SLOTS:
        miss = sorted(
            k for k in covered[slot] if str(slot) not in reads.get(k, {}) and k not in pending[slot]
        )
        owed[str(slot)] = [k for k in miss if k not in reissued[slot]]
        exhausted[str(slot)] = [k for k in miss if k in reissued[slot]]
    split: collections.Counter[str] = collections.Counter()
    owed_third: list[str] = []
    for k in sorted(reads):
        r12 = reads[k]
        if "1" not in r12 or "2" not in r12:
            continue
        cls = trigger.split_class(rules, r12["1"], r12["2"])
        split[cls] += 1
        if cls == trigger.THIRD and "3" not in r12 and k not in covered[3] and k not in pending[3]:
            owed_third.append(k)
    n_exh = sum(len(v) for v in exhausted.values())
    return {
        "schema": FOLD_SCHEMA,
        "rehearsal": rehearsal,
        "shards": [str(m["shard_id"]) for m in order],
        "status": status,
        "reads": {k: dict(v) for k, v in sorted(reads.items())},
        "plants": dict(sorted(preads.items())),
        "errors": dict(sorted(errors.items())),
        "why_over_12": why_over,
        "owed_reissue": owed,
        "exhausted": exhausted,
        "owed_third": owed_third,
        "third_reads": sum(1 for v in reads.values() if "3" in v),
        "agree": split[trigger.AGREE],
        "third_triggered": split[trigger.THIRD],
        "disagreement": split[trigger.DISAGREEMENT],
        "unaudited": sorted(s for s, v in status.items() if v["status"] != "read"),
        "plants_unlabelled": sorted(
            k for k, v in preads.items() if v["status"] == "read" and v["read"] is None
        ),
        "stop": n_exh > 0,
    }


def complete(f: Mapping[str, Any]) -> list[str]:
    """Why the fold is not ready to consolidate (empty = ready): a shard unaudited, a re-issue or a third read owed, an
    item EXHAUSTED (STOP)."""
    out = []
    if f["unaudited"]:
        out.append(f"{len(f['unaudited'])} shards unaudited or pending")
    if any(f["owed_reissue"][s] for s in ("1", "2", "3")):
        out.append("re-issues owed")
    if f["owed_third"]:
        out.append("third reads owed")
    if f["stop"]:
        out.append("EXHAUSTED items: STOP to the controller")
    return out


def summary_lines(f: Mapping[str, Any]) -> list[str]:
    """Counts only (never an id, a label or a share of labels)."""
    st = collections.Counter(v["status"] for v in f["status"].values())
    ow, ex = f["owed_reissue"], f["exhausted"]
    return [
        f"COLLECT M12 shards {len(f['shards'])} | "
        + " ".join(f"{k} {v}" for k, v in sorted(st.items())),
        "COLLECT M12 refused line classes "
        + (json.dumps(f["errors"], sort_keys=True) if f["errors"] else "{}")
        + f" | why over {WHY_WORDS_MAX} words {f['why_over_12']}",
        f"COLLECT M12 owed re-issue: slot 1 {len(ow['1'])} slot 2 {len(ow['2'])} slot 3 {len(ow['3'])} | EXHAUSTED "
        f"(STOP to the controller): {sum(len(v) for v in ex.values())} | owed third reads {len(f['owed_third'])} | "
        f"third reads held {f['third_reads']} | disagreement (no third read, counted) {f['disagreement']} | "
        f"planted reads unlabelled {len(f['plants_unlabelled'])}",
    ]


def write_fold(lo: Path, f: Mapping[str, Any], name: str = "fold.json") -> str:
    """local-only/fold/<name> (ids: local-only only; LANE.09). Returns its sha256."""
    if not _SAFE.match(name):
        raise Refused(f"fold file name {name!r}")
    return write_text(Path(lo) / "fold" / name, dumps(f))


def manifests_of(lo: Path, shard_ids: Iterable[str]) -> list[dict[str, Any]]:
    """The named shards' manifests (local-only/manifests/<shard_id>.json)."""
    out = []
    for s in shard_ids:
        if not _SAFE.match(s):
            raise Refused(f"shard id {s!r}")
        out.append(read_json(Path(lo) / "manifests" / f"{s}.json"))
    return out
