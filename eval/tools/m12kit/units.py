"""M12 KIT units (B1; CONTRACT-S3A sections 3, 4.1; CARD-XPROMPT 7.1 UNIT; OD-2).

THE UNIT: one drawn chunk with every DISTINCT surface T1 or X listed for it, arm and model hidden, order seeded. The
surfaces come from the PINNED ``xprompt.m12`` (``prefix``, ``side_entities``, ``pooled_units``; never re-implemented);
an item's text is the surface exactly (no fold), one item a distinct surface. The passage and section are the chunk's
own text and section path from the frozen documents (``xprompt.legr_score.load_frames(MANIFEST).of(doc_id)``; the
kit door passes S0's frames).

Seeded ids (KIT_SEED "xb2-m12kit-1"; ``common.h``):
  uid   = "u" + h("m12kit-uid", seed, chunk_id)[:12]
  sid   = "s" + h("m12kit-sid", seed, uid, surface)[:10]
  items ordered by h("m12kit-item", seed, uid, surface); units in PREFIX order, each with its 0-based "position".

``freeze`` writes local-only/frozen/units.json ONCE at the candidate prefix of OD-2 (n = m12.chunks_max_per_language,
or a language's order length if shorter) and local-only/frozen/freeze.json (every input's sha256 and the frozen files'
sha256, counts only). Text and ids live under local-only/ only (LANE.09); nothing here prints an id or a text.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from m12kit import pins
from m12kit.common import (
    DRAW,
    MANIFEST,
    RUN_T1,
    RUN_X,
    Refused,
    dumps,
    h,
    local_only,
    read_json,
    sha_file,
    sha_text,
    write_once,
)

if TYPE_CHECKING:
    from xprompt.legr_score import ChunkFrame, Frames

KIT_SEED = "xb2-m12kit-1"
UNITS_SCHEMA = "xp-m12kit-units/1"
FREEZE_SCHEMA = "xp-m12kit-freeze/1"
DRAW_SCHEMA = "xp-m12-draw/1"
#: the frozen files of a run root (CONTRACT-S3A section 3)
FROZEN = "frozen"
UNITS_FILE = "units.json"
FREEZE_FILE = "freeze.json"
RUBRIC_FILE = "rubric-m12.txt"
PLANTS_FILE = "plants.json"
#: the keys of a UNIT (section 4.1), and of an item
UNIT_KEYS = ("uid", "position", "chunk_id", "doc_id", "language", "section", "passage", "items")


def uid_of(seed: str, chunk_id: str) -> str:
    return "u" + h("m12kit-uid", seed, chunk_id)[:12]


def sid_of(seed: str, uid: str, surface: str) -> str:
    return "s" + h("m12kit-sid", seed, uid, surface)[:10]


def item_key(seed: str, uid: str, surface: str) -> str:
    return h("m12kit-item", seed, uid, surface)


def chunk_frame(frames: Frames, doc_id: str, chunk_id: str) -> ChunkFrame:
    """The chunk's frame from the frozen documents (refused when the document or the chunk is absent)."""
    try:
        doc = frames.of(str(doc_id))
    except Exception as exc:  # legr_score.ScoreRefused or a lookup failure of the frames source
        raise Refused(
            f"frames: a drawn chunk's document is not in the frames ({type(exc).__name__})"
        ) from exc
    for f in doc:
        if f.chunk_id == str(chunk_id):
            return f
    raise Refused("frames: a drawn chunk is not among its document's chunks")


def units_from_pooled(
    pooled: Mapping[str, Sequence[Mapping[str, Any]]], frames: Frames, seed: str = KIT_SEED
) -> dict[str, list[dict[str, Any]]]:
    """``m12.pooled_units``' output (lang -> [{chunk_id, doc_id, surfaces}] in prefix order) -> lang -> [UNIT] in that
    order (the kit door's route on S0's pooled units; ``build_units`` calls it on the draw of record). Refuses a uid
    shared by two chunks or a sid shared by two surfaces of a unit (a seeded-id collision: kit defect)."""
    out: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    for lang in sorted(pooled):
        rows: list[dict[str, Any]] = []
        for position, pu in enumerate(pooled[lang]):
            cid, doc_id = str(pu["chunk_id"]), str(pu["doc_id"])
            uid = uid_of(seed, cid)
            if uid in seen:
                raise Refused("units: two chunks share a uid (seeded-id collision: kit defect)")
            seen.add(uid)
            surfaces = [str(s) for s in pu["surfaces"]]
            if len(set(surfaces)) != len(surfaces):
                raise Refused(
                    "units: a pooled unit lists a surface twice (not m12.pooled_units' output)"
                )
            items = [
                {"sid": sid_of(seed, uid, s), "text": s}
                for s in sorted(surfaces, key=lambda s: item_key(seed, uid, s))
            ]
            if len({it["sid"] for it in items}) != len(items):
                raise Refused(
                    "units: two surfaces of a unit share a sid (seeded-id collision: kit defect)"
                )
            fr = chunk_frame(frames, doc_id, cid)
            rows.append(
                {
                    "uid": uid,
                    "position": position,
                    "chunk_id": cid,
                    "doc_id": doc_id,
                    "language": lang,
                    "section": fr.section,
                    "passage": fr.text,
                    "items": items,
                }
            )
        out[lang] = rows
    return out


def _run_binding(t1_dir: Path, x_dir: Path) -> tuple[dict[str, str], dict[str, str]]:
    SF = pins.module("sidefile")
    runs: dict[str, str] = {}
    shas: dict[str, str] = {}
    for role, d in (("T1", t1_dir), ("X", x_dir)):
        run = SF.load_run(Path(d))
        runs[role] = run.run_id
        shas[role] = sha_file(run.path("side"))
    return runs, shas


def build_units(
    rules: Mapping[str, Any],
    draw: Path,
    n: Mapping[str, int],
    t1_dir: Path,
    x_dir: Path,
    frames: Frames,
    seed: str = KIT_SEED,
) -> dict[str, Any]:
    """The units.json document (schema xp-m12kit-units/1) over the n-prefix of the draw: the PINNED m12.prefix,
    m12.side_entities(T1, "T1") / (X, "X") and m12.pooled_units, then ``units_from_pooled``. ``n`` names every language
    of the draw (refused otherwise); m12.prefix refuses an n outside 1..the language's order length."""
    M = pins.module("m12")
    M.check(rules)
    draw = Path(draw)
    draw_doc = read_json(draw)
    if not isinstance(draw_doc, Mapping) or draw_doc.get("schema") != DRAW_SCHEMA:
        raise Refused(f"{draw.name}: not an M12 draw (schema {DRAW_SCHEMA!r})")
    langs = sorted(draw_doc.get("by_language") or {})
    if sorted(n) != langs:
        raise Refused(f"units: n names languages {sorted(n)}, the draw holds {langs}")
    try:
        pref = M.prefix(draw_doc, {str(k): int(v) for k, v in n.items()})
        t1 = M.side_entities(Path(t1_dir), "T1")
        x = M.side_entities(Path(x_dir), "X")
    except Exception as exc:  # m12's MG.Refused, a side file that does not load
        raise Refused(f"units: {type(exc).__name__}: {exc}") from exc
    pooled = M.pooled_units(pref, t1, x)
    runs, side_sha = _run_binding(Path(t1_dir), Path(x_dir))
    return {
        "schema": UNITS_SCHEMA,
        "draw_sha256": sha_file(draw),
        "frames_sha256": frames.sha256,
        "seed": seed,
        "n": {lang: len(pref[lang]) for lang in sorted(pref)},
        "runs": runs,
        "side_sha256": side_sha,
        "by_language": units_from_pooled(pooled, frames, seed),
    }


def label_key(units_doc: Mapping[str, Any]) -> dict[tuple[str, str], tuple[str, str, str]]:
    """(uid, sid) -> (chunk_id, surface, language) over every unit of the document (refuses a repeated pair)."""
    out: dict[tuple[str, str], tuple[str, str, str]] = {}
    for lang, rows in sorted((units_doc.get("by_language") or {}).items()):
        for u in rows:
            for it in u["items"]:
                k = (str(u["uid"]), str(it["sid"]))
                if k in out:
                    raise Refused("units: a (uid, sid) pair occurs twice (kit defect)")
                out[k] = (str(u["chunk_id"]), str(it["text"]), str(lang))
    return out


def units_by_uid(units_doc: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """uid -> UNIT over every language (refuses a repeated uid)."""
    out: dict[str, dict[str, Any]] = {}
    for _lang, rows in sorted((units_doc.get("by_language") or {}).items()):
        for u in rows:
            if u["uid"] in out:
                raise Refused("units: a uid occurs twice (kit defect)")
            out[str(u["uid"])] = dict(u)
    return out


def as_pooled(
    units_doc: Mapping[str, Any], n: Mapping[str, int] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """The units back in ``m12.pooled_units``' shape (lang -> [{chunk_id, doc_id, surfaces sorted}]), the units of
    position < n[lang] only when ``n`` is given (what the pinned m12.score reads)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for lang, rows in sorted((units_doc.get("by_language") or {}).items()):
        k = None if n is None else int(n[lang])
        out[lang] = [
            {
                "chunk_id": u["chunk_id"],
                "doc_id": u["doc_id"],
                "surfaces": sorted(str(it["text"]) for it in u["items"]),
            }
            for u in rows
            if k is None or int(u["position"]) < k
        ]
    return out


def counts(units_doc: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """Counts only: units, items, units without an item and documents, per language."""
    out: dict[str, dict[str, int]] = {}
    for lang, rows in sorted((units_doc.get("by_language") or {}).items()):
        out[lang] = {
            "units": len(rows),
            "items": sum(len(u["items"]) for u in rows),
            "units_without_items": sum(1 for u in rows if not u["items"]),
            "documents": len({u["doc_id"] for u in rows}),
        }
    return out


def candidate_n(rules: Mapping[str, Any], draw_doc: Mapping[str, Any]) -> dict[str, int]:
    """OD-2: n = m12.chunks_max_per_language, or a language's order length if shorter."""
    cap = int(rules["m12"]["chunks_max_per_language"])
    return {
        str(lang): min(cap, len(blk["order"]))
        for lang, blk in sorted((draw_doc.get("by_language") or {}).items())
    }


def frozen_dir(lo: Path) -> Path:
    return Path(lo) / FROZEN


def load_units(lo: Path) -> dict[str, Any]:
    p = frozen_dir(lo) / UNITS_FILE
    if not p.is_file():
        raise Refused("frozen/units.json is absent: run freeze first")
    doc = read_json(p)
    if not isinstance(doc, dict) or doc.get("schema") != UNITS_SCHEMA:
        raise Refused(f"frozen/units.json: schema is not {UNITS_SCHEMA!r}")
    return doc


def freeze(
    run_root: Path,
    rules: Mapping[str, Any],
    *,
    rules_path: Path | None = None,
    draw: Path = DRAW,
    manifest: Path = MANIFEST,
    t1_dir: Path = RUN_T1,
    x_dir: Path = RUN_X,
    frames: Frames | None = None,
    seed: str = KIT_SEED,
) -> dict[str, Any]:
    """Write local-only/frozen/units.json ONCE at OD-2's candidate prefix and local-only/frozen/freeze.json (the
    sha256 of every input and of the three frozen files, counts only); returns the freeze record. Refuses, before
    writing anything, when units.json or freeze.json exists, or when frozen/rubric-m12.txt (prompt.assemble_rubric)
    or frozen/plants.json (B2's plants) is absent: freeze.json binds all three (CONTRACT-S3A section 3)."""
    lo = local_only(Path(run_root))
    fz = frozen_dir(lo)
    up, fp, rp, pp = fz / UNITS_FILE, fz / FREEZE_FILE, fz / RUBRIC_FILE, fz / PLANTS_FILE
    for p in (up, fp):
        if p.exists():
            raise Refused(f"frozen/{p.name} exists: written once")
    for p, who in ((rp, "the rubric step (prompt.assemble_rubric)"), (pp, "B2's plants step")):
        if not p.is_file():
            raise Refused(f"frozen/{p.name} is absent: {who} comes before freeze")
    draw, manifest = Path(draw), Path(manifest)
    try:
        fr = frames if frames is not None else pins.module("legr_score").load_frames(manifest)
        n = candidate_n(rules, read_json(draw))
    except Refused:
        raise
    except Exception as exc:  # legr_score.ScoreRefused, a missing or unreadable input
        raise Refused(f"freeze: {type(exc).__name__}: {exc}") from exc
    doc = build_units(rules, draw, n, Path(t1_dir), Path(x_dir), fr, seed)
    text = dumps(doc)
    rules_sha = sha_file(rules_path) if rules_path is not None else sha_file(pins.path("rules"))
    record = {
        "schema": FREEZE_SCHEMA,
        "seed": seed,
        "inputs": {
            "draw_sha256": doc["draw_sha256"],
            "manifest_sha256": sha_file(manifest),
            "frames_sha256": doc["frames_sha256"],
            "rules_sha256": rules_sha,
            "runs": doc["runs"],
            "side_sha256": doc["side_sha256"],
            "rubric_rows_sha256": sha_file(pins.path("rubric_rows")),
            "addendum_sha256": sha_file(pins.path("addendum")),
            "unit_xp1_sha256": sha_file(pins.path("unit_xp1")),
            "unit_xp1_lines_sha256": pins.UNIT_XP1_LINES_SHA256,
        },
        "frozen": {
            RUBRIC_FILE: sha_file(rp),
            PLANTS_FILE: sha_file(pp),
            UNITS_FILE: sha_text(text),
        },
        "n": doc["n"],
        "counts": counts(doc),
    }
    write_once(up, text)
    write_once(fp, dumps(record))
    return record
