"""Session 115 lane L-RD2 — the TWO-MAP tooling of PREREG-oi341x Rev 2 R2.3 (tag s113-pin-oi341x-prereg).

``concat-maps`` (R1; SESSION-PLAN §4 MINOR 1): join the en/ru passage-alignment map with the pilot map of the SAME mode into
the ONE ``--alignment-map`` file ``oi341x_fliprules`` reads, so the bridged and no-bridge reader runs differ ONLY in the mode.
The mode is read from each source's GENERATOR RECORD (``rp_family.py align-map`` stdout JSON: ``bridge`` false = no-bridge;
an absent key = bridged, the pre-``bridge``-key L-TX records), never from a group-shape heuristic. Refusals (exit 2, nothing
written): a source whose bytes differ from its record's ``out_sha256``; sources of different modes; a group id shared by two
sources (ids are hashes of the atom set — a collision would merge groups across strata); a row of one source overlapping a row
of another in the same document (half-open spans); the joined file failing the reader's own loader / unbridged-group check; and,
with ``--cover-pack``, a grade >= 2 unit of that pack not overlapped by any row (the rows ⊇ units premise, fold r1 NIT 3).
Writes ``<out>`` and ``<out stem>.meta.json`` {mode, rows, sources [{path, sha256, rows, groups, record}], out_sha256}.
Text-free: rows are doc sha256 + span + group only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oi341x_fliprules as fr  # noqa: E402


class TwoMapRefused(RuntimeError):
    """A refusal: exit 2, no output written."""


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _rows(p: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in p.read_text(encoding="utf-8").split("\n") if line.strip()]


def source_mode(record: Mapping[str, Any]) -> str:
    """The generator record's mode: ``bridge`` false -> "nobridge"; true or ABSENT -> "bridged" (align-map's default;
    L-TX's align2 records predate the key)."""
    b = record.get("bridge", True)
    if not isinstance(b, bool):
        raise TwoMapRefused(f"generator record `bridge` must be a boolean, got {b!r}")
    return "bridged" if b else "nobridge"


def _overlap(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return max(int(a["char_start"]), int(b["char_start"])) < min(
        int(a["char_end"]), int(b["char_end"])
    )


def concat_maps(
    sources: Sequence[tuple[Path, Path]],
    out: Path,
    *,
    cover_packs: Sequence[Path] = (),
    manifest: Path | None = None,
) -> dict[str, Any]:
    if len(sources) < 2:
        raise TwoMapRefused("concat-maps joins >= 2 sources, each with its generator record")
    loaded: list[tuple[Path, list[dict[str, Any]], dict[str, Any]]] = []
    for path, meta in sources:
        rec = json.loads(meta.read_text(encoding="utf-8"))
        if rec.get("out_sha256") != _sha(path):
            raise TwoMapRefused(
                f"{path}: sha256 differs from its generator record {meta} (edited after generation?)"
            )
        loaded.append((path, _rows(path), rec))
    modes = {source_mode(rec) for _p, _r, rec in loaded}
    if len(modes) != 1:
        raise TwoMapRefused(
            f"sources carry different modes {sorted(modes)} — the two reader runs must differ ONLY in mode"
        )
    mode = modes.pop()
    seen_groups: dict[str, int] = {}
    for i, (_p, rows, _rec) in enumerate(loaded):
        for g in {str(r["group"]) for r in rows}:
            if g in seen_groups and seen_groups[g] != i:
                raise TwoMapRefused(
                    f"group id {g} occurs in two sources — it would merge groups across strata"
                )
            seen_groups[g] = i
    by_doc: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for i, (_p, rows, _rec) in enumerate(loaded):
        for r in rows:
            by_doc.setdefault(str(r["doc_sha256"]), []).append((i, r))
    for sha, rs in by_doc.items():
        for x in range(len(rs)):
            for y in range(x + 1, len(rs)):
                (i, a), (j, b) = rs[x], rs[y]
                if i != j and _overlap(a, b):
                    raise TwoMapRefused(f"rows of two sources overlap in document {sha[:12]}…")
    joined = [r for _p, rows, _rec in loaded for r in rows]
    body = "".join(json.dumps(r, sort_keys=True) + "\n" for r in joined)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=".concat-", suffix=".jsonl")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        tmp_p = Path(tmp)
        try:  # the READER's own loader + unbridged-group refusal on the joined bytes
            rows_by_sha, _rec = fr.load_alignment_map(tmp_p)
            fr.alignment_group_fn(rows_by_sha)
        except fr.FlipRefused as exc:
            raise TwoMapRefused(f"the joined map fails the reader's loader: {exc}") from exc
        cover_rec: list[dict[str, Any]] = []
        for cover_pack in cover_packs:
            if manifest is None:
                raise TwoMapRefused("--cover-pack needs --manifest")
            shas = fr.load_manifest_shas(manifest)
            missing = 0
            units = 0
            for line in cover_pack.read_text(encoding="utf-8").split("\n"):
                if not line.strip():
                    continue
                for j in json.loads(line).get("judgments", []):
                    if int(j.get("grade", 0)) < 2:
                        continue
                    units += 1
                    sha = shas.get(str(j["doc"]))
                    if not any(_overlap(r, j) for r in rows_by_sha.get(sha or "", [])):
                        missing += 1
            if units == 0:
                raise TwoMapRefused(
                    f"{cover_pack}: 0 grade>=2 units — a vacuous cover check (fold r2 NIT 1)"
                )
            cover_rec.append(
                {
                    "path": str(cover_pack),
                    "sha256": _sha(cover_pack),
                    "units": units,
                    "missing": missing,
                }
            )
            if missing:
                raise TwoMapRefused(
                    f"{missing} of {units} grade>=2 units of {cover_pack} overlap no row (rows ⊇ units fails)"
                )
        meta = {
            "mode": mode,
            "rows": len(joined),
            "sources": [
                {
                    "path": str(p),
                    "sha256": _sha(p),
                    "rows": len(rows),
                    "groups": len({r["group"] for r in rows}),
                    "record": rec,
                }  # fmt: skip
                for p, rows, rec in loaded
            ],
            "cover_packs": cover_rec,
            "out_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        }
        os.replace(tmp, out)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    out.with_suffix(".meta.json").write_text(
        json.dumps(meta, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return meta


# =====================================================================================================================
# R2: compare — the TWO-MAP comparison of PREREG R2.3 (a committed controller act owed BEFORE the reading)
# =====================================================================================================================
PREREG_TAG = "s113-pin-oi341x-prereg"
PREREG_PATH = "eval/packs/retrieval-silver/PREREG-oi341x.md"
#: PREREG R2.3's exclusion-set sentence, COPIED VERBATIM from the tagged file (lockstep test + a runtime check against the tag).
R23_EXCLUSION_SET_VERBATIM = "THE DIFF'S EXCLUSION SET (fill check MINOR 1) — these keys MAY differ\n  between the two outputs: `alignment_map` (the map record: path / sha256 / rows / groups), `translation_family_treatment`,\n  `grouping_census`; every value keyed by the population name `family_collapsed`, at any depth (the parenthetical is illustrative, not\n  exhaustive: `by_class`, `class_chain`,\n  `pooled_net_report_only`, `beats_known_worse`, `beats_coverage`, `contrasts`, and R-POOL / R-COUNT's report-only lines),\n  and every aggregate computed over family_collapsed among other populations (the `terms` booleans such as `direction` /\n  `worse_set_holds`, `struck_by_known_worse`, `same_harm_ok`, `cross_harm_ok`); `revert_triggers`,\n  `revert_trigger_detail`, `revert_pending_alignment_labels`; and `reading`, `why`, `no_evidence_basis`,\n  `unreadable_reasons`. EVERYTHING ELSE MUST BE IDENTICAL (params, `prereg_pin`, `questions`, `strata`,\n  `r_llmk_selection_on_pilot`, `family_map`, every on_pair / all_judged / family_document_bound value,\n  `control_excluded_questions`, `lever_fall_open_ids`, `harm_probe`, `secondary_report_only`); any other difference is an\n  instrument defect and the reading is not relayed."
FC = "family_collapsed"
#: clause (1) — top-level keys that MAY differ
TOP_LEVEL_ALLOWED = ("alignment_map", "translation_family_treatment", "grouping_census")
#: clause (3a) — named keys, scoped to rules/R-LLMK (D-RD2-1 (B))
LLMK_NAMED = (
    "revert_triggers",
    "revert_trigger_detail",
    "revert_pending_alignment_labels",
    "reading",
    "why",
    "no_evidence_basis",
    "unreadable_reasons",
)
#: clause (3b) — "every aggregate computed over family_collapsed among other populations": the named terms booleans plus the
#: ones the reader computes over a population tuple holding family_collapsed (PLAN R2 a); admitted only where an ANCESTOR
#: dict carries populations holding family_collapsed (fold r1 NIT 2), under rules/R-LLMK.
LLMK_AGGREGATES = (
    "direction",
    "worse_set_holds",
    "struck_by_known_worse",
    "same_harm_ok",
    "cross_harm_ok",
    "readable",
    "known_worse_fails_the_rule",
    "enru_class_chain_holds",
    "enru_p1_net_ge_0",
)
#: the DECIDING cell: rules/R-LLMK/by_class/<cls>/family_collapsed (the contrast level is indexed OUT; fold r1 MAJOR 1)
PRIMARY_PREFIX = ("rules", "R-LLMK", "by_class")
CLASSES = ("P1", "P2", "P3")
LEVER_CLASSES = ("LEFT_POOL", "NEWCOMER")
#: the D-7 label / key files PREREG R2.3 names (labels) and DISPOSITION.txt names (keys), by sha256
D7_LABEL_SHAS = frozenset(
    {
        "7c9bbff15ca3353c4433cdadb2d4f95c62d89332b786f465ac2264d28c4226cb",
        "509f67593b41d77384292da3063e00d8349f670c73f449e38139a60c426d4469",
    }
)
LABELLED_UNRESOLVED = "PENDING labelled-unresolved: moved-unit resolution not built"
_QID = re.compile(r"^ret-\d+$")

Path_t = tuple[Any, ...]


def _diff(x: Any, y: Any, p: Path_t = ()) -> Iterator[Path_t]:
    if type(x) is not type(y):
        yield p
        return
    if isinstance(x, dict):
        for k in sorted(set(x) | set(y), key=str):
            if k not in x or k not in y:
                yield (*p, k)
            else:
                yield from _diff(x[k], y[k], (*p, k))
    elif isinstance(x, list):
        if len(x) != len(y):
            yield p
            return
        for i, (u, v) in enumerate(zip(x, y, strict=True)):
            yield from _diff(u, v, (*p, i))
    elif x != y:
        yield p


def _get(d: Any, p: Path_t) -> Any:
    for k in p:
        if isinstance(d, dict) and k in d:
            d = d[k]
        elif isinstance(d, list) and isinstance(k, int) and k < len(d):
            d = d[k]
        else:
            return None
    return d


def _norm(p: Path_t) -> str:
    return "/".join("[]" if isinstance(k, int) else _QID.sub("<qid>", str(k)) for k in p)


def _ancestor_holds_fc(a: Mapping[str, Any], b: Mapping[str, Any], p: Path_t) -> bool:
    for i in range(len(p)):
        for root in (a, b):
            node = _get(root, p[:i])
            if isinstance(node, dict) and FC in (node.get("populations") or []):
                return True
    return False


def admit(a: Mapping[str, Any], b: Mapping[str, Any], p: Path_t) -> str | None:
    """The R2.3 clause that admits a differing leaf path, or None (-> refusal)."""
    if p and p[0] in TOP_LEVEL_ALLOWED:
        return f"(1) top-level {p[0]}"
    if FC in p:
        return "(2) keyed by family_collapsed"
    llmk = len(p) >= 2 and p[0] == "rules" and p[1] == "R-LLMK"
    if llmk and any(k in LLMK_NAMED for k in p):
        return "(3a) R-LLMK " + next(str(k) for k in p if k in LLMK_NAMED)
    if llmk and any(k in LLMK_AGGREGATES for k in p) and _ancestor_holds_fc(a, b, p):
        return "(3b) R-LLMK aggregate " + next(str(k) for k in p if k in LLMK_AGGREGATES)
    return None


def _verdict(cell: Mapping[str, Any], q: str) -> str:
    if q in (cell.get("better_ids") or []):
        return "better"
    if q in (cell.get("worse_ids") or []):
        return "worse"
    if isinstance(cell.get("unreadable"), list) and q in cell["unreadable"]:
        return "unreadable"
    return "equal"


def _cell_qids(cell: Mapping[str, Any]) -> set[str]:
    u = cell.get("unreadable")
    return {
        *map(str, cell.get("better_ids") or []),
        *map(str, cell.get("worse_ids") or []),
        *(map(str, u) if isinstance(u, list) else []),
    }


def _contrast_nodes(root: Any, p: Path_t = ()) -> Iterator[tuple[Path_t, Mapping[str, Any]]]:
    """Every family_collapsed contrast view (a dict with better_ids / worse_ids) under ``rules``."""
    if isinstance(root, dict):
        if "better_ids" in root and "worse_ids" in root and FC in p:
            yield p, root
            return
        for k, v in root.items():
            yield from _contrast_nodes(v, (*p, k))


def _sensitive(a_cell: Mapping[str, Any], b_cell: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    qs = sorted(_cell_qids(a_cell) | _cell_qids(b_cell))
    return [
        (q, _verdict(a_cell, q), _verdict(b_cell, q))
        for q in qs
        if _verdict(a_cell, q) != _verdict(b_cell, q)
    ]


def _is_unreadable(cell: Mapping[str, Any]) -> bool:
    return bool(cell.get("unreadable"))


def _recount(cell: Mapping[str, Any], neutral: set[str]) -> dict[str, Any]:
    better = [q for q in cell.get("better_ids") or [] if q not in neutral]
    worse = [q for q in cell.get("worse_ids") or [] if q not in neutral]
    classes = cell.get("worse_classes") or {}
    lw = sum(1 for q in worse if set(classes.get(q) or []) & set(LEVER_CLASSES))
    return {"better": len(better), "worse": len(worse), "net": len(better) - len(worse), "lever_class_worse": lw,
            "unreadable": _is_unreadable(cell)}  # fmt: skip


def family_triggers(by_class: Mapping[str, Any], neutral: set[str]) -> list[str]:
    """The reader's three R-LLMK revert triggers on the family_collapsed population (oi341x_fliprules _llmk_reading), re-derived
    from the emitted class cells with ``neutral`` questions read as EQUAL. Labels match the reader's wording."""
    cells = {
        c: _recount(v[FC], neutral) for c, v in by_class.items() if isinstance(v, dict) and FC in v
    }
    out: list[str] = []
    p1 = cells.get("P1")
    if p1 is not None and not p1["unreadable"] and p1["net"] < 0:
        out.append(f"P1 net {p1['net']} < 0")
    if p1 is not None and not p1["unreadable"] and p1["lever_class_worse"] > p1["better"]:
        out.append(f"P1 lever-class worse {p1['lever_class_worse']} > P1 better {p1['better']}")
    if "P2" in cells:
        total: int | None = 0
        for c in ("P1", "P2"):
            cell = cells.get(c)
            if cell is not None and total is not None:
                total = None if cell["unreadable"] else total + int(cell["net"])
        if total is not None and total < 0:
            out.append(f"P1+P2 net {total} < 0")
    return out


def _trigger_kind(label: str) -> str:
    return label.split(" (")[0]


def _load_labelled_atoms(
    pairs: Sequence[tuple[Path, Path]], check_sha: bool
) -> list[tuple[str, int, int, str]]:
    atoms: list[tuple[str, int, int, str]] = []
    for key, lab in pairs:
        if check_sha and _sha(lab) not in D7_LABEL_SHAS:
            raise TwoMapRefused(
                f"{lab}: not a PREREG-named D-7 label file (sha256 {_sha(lab)[:12]}…)"
            )
        labels = {str(r["item_id"]): str(r["label"]) for r in _rows(lab)}
        for k in _rows(key):
            lb = labels.get(str(k["item_id"]))
            if lb is None:
                continue
            for side in ("a", "b"):
                s, x, y = k[side][0], int(k[side][1]), int(k[side][2])
                atoms.append((str(s), x, y, lb))
    return atoms


def _labelled_qids(
    pack: Path | None, manifest: Path | None, atoms: Sequence[tuple[str, int, int, str]]
) -> set[str]:
    if pack is None or not atoms:
        return set()
    if manifest is None:
        raise TwoMapRefused("--enru-pack needs --manifest")
    shas = fr.load_manifest_shas(manifest)
    out: set[str] = set()
    for item in _rows(pack):
        for j in item.get("judgments", []):
            if int(j.get("grade", 0)) < 2:
                continue
            sha = shas.get(str(j["doc"]))
            if any(
                sha == s and max(int(j["char_start"]), x) < min(int(j["char_end"]), y)
                for s, x, y, _lb in atoms
            ):
                out.add(str(item["id"]))
    return out


def pin_tag(bridged: Mapping[str, Any], nobridge: Mapping[str, Any]) -> str:
    """The tag the two reader runs were PINNED to (their ``prereg_pin.prereg_pinned_tag``) — the tag whose R2.3 text the
    allow-list is verified against (PREREG-oi341x Rev 3 fill check r1 MINOR 5: a Rev 3 / W9-10 reading must never be checked
    against the s113 tag). Refuses a missing tag or two runs pinned to different tags."""
    tags = [_get(r, ("prereg_pin", "prereg_pinned_tag")) for r in (bridged, nobridge)]
    if not all(isinstance(t, str) and t for t in tags):
        raise TwoMapRefused("a run carries no prereg_pin.prereg_pinned_tag (an unpinned reading)")
    if tags[0] != tags[1]:
        raise TwoMapRefused(f"the two runs are pinned to different tags {tags}")
    return str(tags[0])


def _check_tag_verbatim(tag: str = PREREG_TAG) -> None:
    root = Path(__file__).resolve().parents[2]
    try:
        tagged = subprocess.run(
            ["git", "show", f"{tag}:{PREREG_PATH}"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise TwoMapRefused(
            f"cannot read the tagged PREREG to verify the allow-list: {exc}"
        ) from exc
    if R23_EXCLUSION_SET_VERBATIM not in tagged:
        raise TwoMapRefused("the allow-list constant is not verbatim in the tagged PREREG R2.3")


def compare(
    bridged: Mapping[str, Any],
    nobridge: Mapping[str, Any],
    bridged_meta: Mapping[str, Any],
    nobridge_meta: Mapping[str, Any],
    *,
    labelled: set[str] | None = None,
) -> dict[str, Any]:
    a, b = bridged, nobridge
    # ---- door: the two runs, their maps, their modes, the pin. A meta is a concat-maps meta ({mode}) or an align-map
    # generator record ({bridge}) — the full-layout base pair reads the pilot maps' generator records directly.
    ma = bridged_meta["mode"] if "mode" in bridged_meta else source_mode(bridged_meta)
    mb = nobridge_meta["mode"] if "mode" in nobridge_meta else source_mode(nobridge_meta)
    if ma != "bridged" or mb != "nobridge":
        raise TwoMapRefused(f"metas must be bridged / nobridge, got {ma} / {mb}")
    sa, sb = (_get(a, ("alignment_map", "sha256")), _get(b, ("alignment_map", "sha256")))
    if not sa or not sb or sa == sb:
        raise TwoMapRefused(
            "the two runs must read two DIFFERENT alignment maps (the same map twice, or none)"
        )
    if sa != bridged_meta.get("out_sha256") or sb != nobridge_meta.get("out_sha256"):
        raise TwoMapRefused(
            "a run's alignment_map.sha256 differs from its concat meta's out_sha256"
        )
    for name, run in (("bridged", a), ("nobridge", b)):
        if _get(run, ("prereg_pin", "prereg_verified")) is not True:
            raise TwoMapRefused(f"the {name} run's PREREG pin is not verified")
    # ---- the diff rule
    admitted: dict[str, int] = {}
    admitted_paths: list[dict[str, str]] = []
    refused: list[str] = []
    for p in _diff(a, b):
        clause = admit(a, b, p)
        if clause is None:
            refused.append(_norm(p))
        else:
            admitted[clause] = admitted.get(clause, 0) + 1
            admitted_paths.append({"path": _norm(p), "clause": clause})
    if refused:
        uniq = sorted(set(refused))
        raise TwoMapRefused(
            f"{len(refused)} difference(s) OUTSIDE the R2.3 exclusion set (an instrument defect; the reading is not "
            f"relayed): {uniq[:12]}"
        )
    # ---- the deciding cells
    ba, bb = _get(a, PRIMARY_PREFIX), _get(b, PRIMARY_PREFIX)
    if not isinstance(ba, dict) or not isinstance(bb, dict):
        raise TwoMapRefused(
            "rules/R-LLMK/by_class is absent — no primary cell (a criterion that cannot fail)"
        )
    cls_present = [
        c
        for c in CLASSES
        if isinstance(ba.get(c), dict)
        and FC in ba[c]
        and isinstance(bb.get(c), dict)
        and FC in bb[c]
    ]
    if not cls_present or all(
        int(ba[c][FC].get("n", 0)) == 0 and not _cell_qids(ba[c][FC]) for c in cls_present
    ):
        raise TwoMapRefused(
            "every primary family_collapsed cell is absent or empty (a criterion that cannot fail)"
        )
    labelled = labelled or set()
    primary: dict[str, list[dict[str, str]]] = {}
    for c in cls_present:
        rows = [
            {
                "qid": q,
                "bridged": va,
                "nobridge": vb,
                "status": LABELLED_UNRESOLVED if q in labelled else "PENDING",
            }
            for q, va, vb in _sensitive(ba[c][FC], bb[c][FC])
        ]
        if rows:
            primary[c] = rows
    neutral = {r["qid"] for rows in primary.values() for r in rows}
    # report-only sensitivity: every other family_collapsed contrast view
    nodes_a = dict(_contrast_nodes(a.get("rules")))
    nodes_b = dict(_contrast_nodes(b.get("rules")))
    report_only: dict[str, list[dict[str, str]]] = {}
    for p in sorted(set(nodes_a) & set(nodes_b), key=_norm):
        if len(p) == 4 and p[0] == "R-LLMK" and p[1] == "by_class" and p[3] == FC:
            continue  # the primary cells (decided above)
        s = _sensitive(nodes_a[p], nodes_b[p])
        if s:
            report_only["rules/" + _norm(p)] = [
                {"qid": q, "bridged": x, "nobridge": y} for q, x, y in s
            ]
    # ---- combined nets (printed): an unlabelled sensitive question is worse if worse on EITHER map, better only if on BOTH
    combined: dict[str, dict[str, int]] = {}
    for c in cls_present:
        qs = sorted(_cell_qids(ba[c][FC]) | _cell_qids(bb[c][FC]))
        vs = []
        for q in qs:
            x, y = _verdict(ba[c][FC], q), _verdict(bb[c][FC], q)
            vs.append(
                "worse"
                if "worse" in (x, y)
                else "better"
                if x == y == "better"
                else "unreadable"
                if x == y == "unreadable"
                else "equal"
            )
        n = max(int(ba[c][FC].get("n", 0)), int(bb[c][FC].get("n", 0)))
        better, worse = vs.count("better"), vs.count("worse")
        combined[c] = {
            "n": n,
            "better": better,
            "worse": worse,
            "equal": n - better - worse,
            "net": better - worse,
        }
    # ---- triggers: the reader's family triggers must be reproducible from its own cells (instrument cross-check)
    la, lb = a["rules"]["R-LLMK"], b["rules"]["R-LLMK"]
    for name, run_llmk, by in (("bridged", la, ba), ("nobridge", lb, bb)):
        want = sorted(
            _trigger_kind(str(d["trigger"]))
            for d in run_llmk.get("revert_trigger_detail", [])
            if d.get("population") == FC
        )
        got = sorted(family_triggers(by, set()))
        if want != got:
            raise TwoMapRefused(
                f"the {name} run's family_collapsed triggers {want} are not reproduced from its cells {got}"
            )
    nonfam = sorted(
        {
            str(d["trigger"]) + f" ({d.get('population')})"
            for d in la.get("revert_trigger_detail", [])
            if d.get("population") != FC
        }
    )
    nonfam_b = sorted(
        {
            str(d["trigger"]) + f" ({d.get('population')})"
            for d in lb.get("revert_trigger_detail", [])
            if d.get("population") != FC
        }
    )
    if nonfam != nonfam_b:
        raise TwoMapRefused(
            "on_pair / all_judged triggers differ between the runs (an instrument defect)"
        )
    fam_raw = {"bridged": family_triggers(ba, set()), "nobridge": family_triggers(bb, set())}
    fam_neutral = {
        "bridged": family_triggers(ba, neutral),
        "nobridge": family_triggers(bb, neutral),
    }
    pending_runs = [
        n for n, r in (("bridged", la), ("nobridge", lb)) if "revert_pending_alignment_labels" in r
    ]
    readings = {"bridged": la.get("reading"), "nobridge": lb.get("reading")}
    basis: list[str] = []
    why: list[str] = []
    if nonfam:
        disposition = "REVERT-recommended"
        why = nonfam + [
            f"{t} (family_collapsed, both maps, sensitive->equal)"
            for t in fam_neutral["bridged"]
            if t in fam_neutral["nobridge"]
        ]
    elif fam_neutral["bridged"] and fam_neutral["nobridge"] and not pending_runs:
        disposition = "REVERT-recommended"
        why = [
            f"{t} (family_collapsed, both maps, sensitive->equal)" for t in fam_neutral["bridged"]
        ]
    elif fam_raw["bridged"] or fam_raw["nobridge"]:
        disposition = "REVERT-recommended PENDING ALIGNMENT LABELS"
        why = [f"{t} (family_collapsed, {m} map; does not survive sensitive->equal on both maps"
               f"{', or the reader flagged a single-question pending revert' if pending_runs else ''})"
               for m, ts in fam_raw.items() for t in ts]  # fmt: skip
    elif readings["bridged"] == readings["nobridge"] == "KEEP-with-evidence" and not primary:
        disposition = "KEEP-with-evidence"
    else:
        disposition = "KEEP-NO-EVIDENCE"
        for m, r in (("bridged", la), ("nobridge", lb)):
            basis += [f"[{m}] {x}" for x in r.get("no_evidence_basis") or []]
        if primary:
            basis.append(
                "alignment-sensitive questions pending labels in the primary contrast, by class: "
                + ", ".join(f"{c} {len(v)}" for c, v in primary.items())
            )
    return {
        "tool": "eval/tools/oi341x_twomap.py compare",
        "allow_list_verbatim_sha256": hashlib.sha256(
            R23_EXCLUSION_SET_VERBATIM.encode()
        ).hexdigest(),
        "maps": {"bridged": sa, "nobridge": sb},
        "readings_per_map": readings,
        "differing_leaves": len(admitted_paths),
        "admitted_by_clause": admitted,
        "admitted_paths": admitted_paths,
        "primary_cells": list(cls_present),
        "primary_sensitive": primary,
        "primary_sensitive_ceiling": {
            c: int(max(ba[c][FC].get("n", 0), bb[c][FC].get("n", 0))) for c in cls_present
        },
        "labelled_sensitive": sorted(neutral & labelled),
        "report_only_sensitive": report_only,
        "combined_nets": combined,
        "family_triggers_raw": fam_raw,
        "family_triggers_sensitive_as_equal": fam_neutral,
        "non_family_triggers": nonfam,
        "reader_pending_alignment_labels": {
            n: (la if n == "bridged" else lb)["revert_pending_alignment_labels"]
            for n in pending_runs
        },
        "disposition": disposition,
        "why": why,
        "no_evidence_basis": basis,
    }


def summary_of(r: Mapping[str, Any]) -> dict[str, Any]:
    """The qid-free, text-free summary (rule 28: aggregates by class)."""
    return {
        "maps": r["maps"],
        "readings_per_map": r["readings_per_map"],
        "differing_leaves": r["differing_leaves"],
        "admitted_by_clause": r["admitted_by_clause"],
        "primary_cells": r["primary_cells"],
        "primary_sensitive_n": {c: len(v) for c, v in r["primary_sensitive"].items()},
        "primary_sensitive_ceiling": r["primary_sensitive_ceiling"],
        "labelled_sensitive_n": len(r["labelled_sensitive"]),
        "report_only_sensitive_n": {k: len(v) for k, v in r["report_only_sensitive"].items()},
        "combined_nets": r["combined_nets"],
        "family_triggers_raw": r["family_triggers_raw"],
        "family_triggers_sensitive_as_equal": r["family_triggers_sensitive_as_equal"],
        "non_family_triggers_n": len(r["non_family_triggers"]),
        "disposition": r["disposition"],
        "allow_list_verbatim_sha256": r["allow_list_verbatim_sha256"],
    }


def _write_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".twomap-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("concat-maps", help="join alignment maps of ONE mode (R1)")
    c.add_argument(
        "--source", type=Path, action="append", required=True, help="a map JSONL (repeat)"
    )
    c.add_argument(
        "--source-meta",
        type=Path,
        action="append",
        default=[],
        help="its align-map generator record (repeat, in order)",
    )
    c.add_argument(
        "--cover-pack",
        type=Path,
        action="append",
        default=[],
        help="assert every grade>=2 unit of this pack overlaps a row (repeat)",
    )
    c.add_argument("--manifest", type=Path, help="doc path -> sha256 (with --cover-pack)")
    c.add_argument("--out", type=Path, required=True)
    k = sub.add_parser("compare", help="the R2.3 two-map comparison (R2)")
    k.add_argument("--bridged", type=Path, required=True, help="reader output, bridged map")
    k.add_argument("--nobridge", type=Path, required=True, help="reader output, no-bridge map")
    k.add_argument(
        "--bridged-meta", type=Path, required=True, help="concat-maps meta of the bridged map"
    )
    k.add_argument(
        "--nobridge-meta", type=Path, required=True, help="concat-maps meta of the no-bridge map"
    )
    k.add_argument(
        "--enru-pack", type=Path, help="the en/ru FOLD pack (labelled-alignment detection)"
    )
    k.add_argument("--manifest", type=Path)
    k.add_argument(
        "--d7", type=Path, nargs=2, action="append", default=[], metavar=("KEY", "LABELS")
    )
    k.add_argument(
        "--no-d7-sha-check",
        action="store_true",
        help="tests only: accept an unnamed D-7 label file",
    )
    k.add_argument(
        "--no-tag-check",
        action="store_true",
        help="tests only: skip the runtime tagged-PREREG check",
    )
    k.add_argument(
        "--out", type=Path, required=True, help="full reading JSON (carries qids: local-only)"
    )
    k.add_argument("--summary", type=Path, required=True, help="qid-free summary JSON")
    a = ap.parse_args(argv)
    if a.cmd == "compare":
        try:
            if not a.no_tag_check:
                _check_tag_verbatim(
                    pin_tag(
                        json.loads(a.bridged.read_text(encoding="utf-8")),
                        json.loads(a.nobridge.read_text(encoding="utf-8")),
                    )
                )
            atoms = _load_labelled_atoms([tuple(x) for x in a.d7], not a.no_d7_sha_check)
            r = compare(
                json.loads(a.bridged.read_text(encoding="utf-8")),
                json.loads(a.nobridge.read_text(encoding="utf-8")),
                json.loads(a.bridged_meta.read_text(encoding="utf-8")),
                json.loads(a.nobridge_meta.read_text(encoding="utf-8")),
                labelled=_labelled_qids(a.enru_pack, a.manifest, atoms),
            )
            r["d7_labelled_atoms"] = len(atoms)
            r["inputs"] = {n: {"path": str(x), "sha256": _sha(x)} for n, x in
                           (("bridged", a.bridged), ("nobridge", a.nobridge))}  # fmt: skip
        except TwoMapRefused as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 2
        s = summary_of(r)
        s["d7_labelled_atoms"] = r["d7_labelled_atoms"]
        s["inputs"] = r["inputs"]
        _write_atomic(a.out, r)
        _write_atomic(a.summary, s)
        print(
            json.dumps(
                {"disposition": r["disposition"], "primary_sensitive_n": s["primary_sensitive_n"]}
            )
        )
        return 0
    try:
        if len(a.source) != len(a.source_meta):
            raise TwoMapRefused(
                "every --source needs its --source-meta (the generator record), in order"
            )
        meta = concat_maps(
            list(zip(a.source, a.source_meta, strict=True)),
            a.out,
            cover_packs=a.cover_pack,
            manifest=a.manifest,
        )
    except TwoMapRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({k: meta[k] for k in ("mode", "rows", "out_sha256")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
