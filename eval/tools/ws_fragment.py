#!/usr/bin/env python3
"""Fragment validation + merge harness for the W2 worldspec (T-W2, wave 2).

The W2 run world (~150 documents, ~420 facts) is too big for one author, so it
is written as a frozen **spine** — the entities, the attributes, the shared
document skeleton and the world-level render lexicon, agreed once — plus ~9
per-lane **fragments**, each contributing its own facts, anomalies and its own
generator prose documents (with their per-document render + sterility blocks).
This tool is the protocol that keeps that safe, mirroring
``build_manifest.py``'s no-shared-file-races discipline one level up:

* ``validate`` lets ONE lane check its fragment ALONE, against the spine, under
  the §2.1.1 gate conditions (consistency sweep, tolerance parity, scaffold
  sterility, bounds reachability) but **without** the whole world's volume
  floors and **without** the merge-time orphan checks — a fragment legitimately
  leaves spine entities un-facted and spine documents unreferenced. It also
  runs every MERGE check, so ``validate`` can never certify a fragment that
  ``merge`` would reject;
* ``merge`` deterministically assembles spine + fragments into
  ``worldspec-w2.json``, refusing every cross-lane collision (duplicate ids,
  a fragment redefining a spine object, a ``twin_of`` reaching outside its own
  part, a fragment overriding spine-only blocks, a lane writing on an
  (entity, attribute) pair another lane owns) and REPORTING — never erroring
  on — the orphans that the mop-up lane clears.

**Spine-only blocks.** ``pair_ownership`` and the world-level ``render``
lexicon are declared by the spine and by nothing else. A fragment that carries
either is a merge error, not an overlay: a fragment able to rewrite the
ownership map could authorize its own violation, and a second world render
would be silently dropped by the merge.

The merged world is stamped ``"profile": "w2"`` whatever the inputs declared,
so the merge artifact is always re-validated by ``worldspec.py`` under the full
run-gold profile:

    python eval/tools/ws_fragment.py merge spine.json f*.json --out worldspec-w2.json
    python eval/tools/worldspec.py worldspec-w2.json --profile w2

Nothing here writes to a database and nothing touches the network (NFR-1).
"""

from __future__ import annotations

import argparse
import functools
import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

# ---------------------------------------------------------------------------
# worldspec tool (sibling script, loaded via importlib — not a package module)
# ---------------------------------------------------------------------------


@functools.cache
def _load_worldspec_tool():
    """Memoized: repeated importlib loads would create DISTINCT module objects,
    so a model built here would not be the model ``worldspec.py`` validates."""
    path = Path(__file__).with_name("worldspec.py")
    spec = importlib.util.spec_from_file_location("worldspec_tool_for_fragment", path)
    if spec is None or spec.loader is None:  # pragma: no cover - repo invariant
        raise RuntimeError(f"cannot load worldspec tool from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["worldspec_tool_for_fragment"] = module
    spec.loader.exec_module(module)
    return module


#: The loaded ``worldspec`` module. Callers that need its pydantic models (they
#: are per-load classes) must go through THIS object, not a second importlib load.
WS = _load_worldspec_tool()

#: The profile a merged world is always stamped with (review FIX-5): a fragment
#: merge produces the RUN world, so the artifact must never carry a pilot
#: profile that would quietly relax the floors at re-validation.
MERGED_PROFILE = "w2"

#: Lane that owns every ``bounds_envelope``-declaring attribute unless the
#: spine's ``pair_ownership`` block reassigns the pair. Bounds poles are a
#: single coupled design (principle envelope + instance-plane pole + the four
#: reachability constraints), so they are authored by one lane or not at all.
BOUNDS_LANE = "f3"

#: List fields a partial spine/fragment may omit entirely.
_LIST_FIELDS = ("documents", "entities", "attributes", "facts", "anomalies")

#: ``validate_worldspec`` message templates that are MERGE-TIME properties
#: (worldspec.py:1394-1399): a fragment is *expected* to leave spine entities
#: un-facted and spine documents unreferenced — that is what :func:`orphan_report`
#: is for. ``validate_worldspec`` composes them inline and they cannot be
#: switched off by profile, so they are subtracted afterwards by EXACT string,
#: rebuilt from the candidate's own ids (never a loose suffix match, which
#: would swallow a future check that happens to end the same way).
_ORPHAN_DOC_SUFFIX = ": document is not referenced by any fact"
_ORPHAN_ENTITY_SUFFIX = ": entity has no fact (it would never appear in the corpus)"


class MergeError(ValueError):
    """A fragment cannot be combined with the spine or with a sibling fragment."""


@dataclass(frozen=True)
class Part:
    """One input file: its worldspec content plus the merge-protocol metadata."""

    path: Path
    label: str
    spec: Any  # WS.WorldSpec (a per-importlib-load class)
    #: which authoring lane wrote this fragment; ``None`` == ownership unchecked.
    lane: str | None = None
    #: ``{"<entity_id>|<attribute_name>": "<lane>"}`` — SPINE ONLY.
    pair_ownership: dict[str, str] | None = None


def _structural_profile():
    """A profile that keeps every STRUCTURAL check and drops the volume floors.

    Floors are a property of the merged world, never of a fragment, and the
    §2.1.1 gates are called explicitly by :func:`validate_fragment` (the module
    docstring of ``worldspec.py`` anticipates exactly that), so they stay off
    here to keep each gate's output attributable.
    """
    return WS.Profile(
        name="fragment",
        floors={},
        consistency_sweep=False,
        tolerance_parity=False,
        scaffold_sterility=False,
        bounds_reachability=False,
        passage_floor_per_cell=0,
        require_all_claim_cells=False,
        tag_floors={},
        require_both_entity_classes=False,
        emits_run_gold=False,
    )


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------


def load_part(path: str | Path, *, label: str | None = None) -> Part:
    """Parse a spine or fragment file. Both may be PARTIAL worldspecs.

    ``WorldSpec`` requires every top-level list, so a fragment that carries only
    facts + anomalies would not validate as-is; the missing lists default to
    empty here. ``lane``/``pair_ownership`` are protocol metadata and are
    stripped before pydantic sees the payload (the model forbids extras).
    """
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MergeError(f"{path}: expected a JSON object, got {type(data).__name__}")

    lane = data.pop("lane", None)
    ownership = data.pop("pair_ownership", None)
    if lane is not None and not isinstance(lane, str):
        raise MergeError(f"{path}: 'lane' must be a string, got {lane!r}")
    if ownership is not None and not isinstance(ownership, dict):
        raise MergeError(f"{path}: 'pair_ownership' must be an object, got {ownership!r}")

    data.setdefault("version", "0")
    data.setdefault("domain", "")
    for key in _LIST_FIELDS:
        data.setdefault(key, [])
    try:
        spec = WS.WorldSpec.model_validate(data)
    except ValidationError as exc:
        raise MergeError(f"{path}: {exc}") from exc
    return Part(
        path=path,
        label=label or path.name,
        spec=spec,
        lane=lane,
        pair_ownership=dict(ownership) if ownership else None,
    )


def _union(parts: list[Part]):
    """Concatenate every part's content in order; the SPINE sets the header.

    The world-level ``render`` lexicon is taken from the spine and only from the
    spine — :func:`_check_world_render` guarantees no other part declares one,
    so nothing can be silently dropped here.
    """
    head = parts[0].spec
    return head.model_copy(
        update={
            "render": head.render,
            **{key: [row for p in parts for row in getattr(p.spec, key)] for key in _LIST_FIELDS},
        }
    )


def load_candidate(spine_path: str | Path, fragment_path: str | Path):
    """Spine + one fragment as a single ``WorldSpec``, ready for validation.

    The fragment takes nothing over the spine: a fragment that redefines a spine
    entity, attribute or document is a merge error, and it is raised HERE too so
    ``validate`` can never certify a fragment that ``merge`` would reject.
    """
    spine = load_part(spine_path, label="spine")
    fragment = load_part(fragment_path)
    _check_collisions(spine, [fragment])
    return _union([spine, fragment])


# ---------------------------------------------------------------------------
# pruning
# ---------------------------------------------------------------------------


def prune_to_referenced(spine, fragment):
    """Candidate = the FRAGMENT in full + only the spine rows it touches.

    A fragment validated against the WHOLE spine drowns in noise from entities
    and documents other lanes own, so the spine is pruned to what this fragment
    references. The fragment's OWN rows are never pruned (review MAJOR-3): the
    88 generator prose documents are declared by the lane fragments, and a
    fragment document must face the full structural gauntlet — path grammar,
    §2.1.1(b) scaffold sterility, render references — in the lane's own
    ``validate`` run, not for the first time at merge, even when no fact
    references it yet.

    Retained from the SPINE:

    * documents referenced by a fact, by an anomaly, or as the ``twin_of``
      target of a retained document (transitively);
    * entities referenced by a fact, by an anomaly, or mentioned in a retained
      document's narrative render block. **Anomaly references are load-bearing**
      (review FIX-1): ``cross_script_twin`` / ``alias_variant`` / ``homonym``
      rows name entities that carry ZERO facts in the fragment declaring them,
      and pruning those turns a correct fragment into "unknown entities";
    * attributes referenced by a retained fact — an unused spine attribute
      would otherwise fire the ``bounds_envelope``-has-no-principle-fact check,
      which is a merge-time property like the orphan checks.

    ``spine`` and ``fragment`` are ``WorldSpec`` objects (``Part.spec``).
    """
    candidate = spine.model_copy(
        update={key: [*getattr(spine, key), *getattr(fragment, key)] for key in _LIST_FIELDS}
    )
    docs_by_path = {d.path: d for d in candidate.documents}

    # everything the fragment declares survives unconditionally
    keep_docs: set[str] = {d.path for d in fragment.documents}
    keep_entities: set[str] = {e.id for e in fragment.entities}
    keep_attrs: set[str] = {a.name for a in fragment.attributes}

    keep_docs.update(p for f in candidate.facts for p in f.docs)
    for an in candidate.anomalies:
        keep_docs.update(an.docs)
    # twin closure: pruning a twin target manufactures a dangling twin_of.
    while True:
        grown = set(keep_docs)
        for path in keep_docs:
            doc = docs_by_path.get(path)
            if doc is not None and doc.twin_of:
                grown.add(doc.twin_of)
        if grown == keep_docs:
            break
        keep_docs = grown

    keep_entities.update(f.entity for f in candidate.facts)
    for an in candidate.anomalies:
        keep_entities.update(an.entities)
    for path in keep_docs:
        doc = docs_by_path.get(path)
        if doc is None or doc.render is None:
            continue
        for narrative in doc.render.narratives:
            for eid, _surface in narrative.mentions:
                keep_entities.add(eid)

    keep_attrs.update(f.attribute for f in candidate.facts)

    return candidate.model_copy(
        update={
            "documents": [d for d in candidate.documents if d.path in keep_docs],
            "entities": [e for e in candidate.entities if e.id in keep_entities],
            "attributes": [a for a in candidate.attributes if a.name in keep_attrs],
        }
    )


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def _orphan_violations(candidate) -> set[str]:
    """The EXACT merge-time orphan messages this candidate could produce.

    Built from the candidate's own document paths and entity ids so the filter
    subtracts precisely those two checks (review MINOR-6) — a loose
    ``endswith`` would also swallow any future check whose message happens to
    end in the same words.
    """
    return {f"{d.path}{_ORPHAN_DOC_SUFFIX}" for d in candidate.documents} | {
        f"{e.id}{_ORPHAN_ENTITY_SUFFIX}" for e in candidate.entities
    }


def validate_fragment(spine_path: str | Path, fragment_path: str | Path) -> list[str]:
    """Violations for ONE fragment against the spine (empty list == valid).

    Three layers, all reported together:

    1. every MERGE check (review MAJOR-2) — collisions, twin locality,
       spine-only blocks, lane ownership — reported as violations instead of
       raised, so a lane never gets a green ``validate`` for a fragment that
       ``merge`` will reject hours later;
    2. everything ``validate_worldspec`` checks structurally — uniqueness, the
       doc-path grammar, reference resolution, per-anomaly checks,
       ``value_norm`` shape — minus the profile volume floors and the two
       orphan checks, both properties of the MERGED world;
    3. all four §2.1.1 gate helpers, called directly.
    """
    spine = load_part(spine_path, label="spine")
    fragment = load_part(fragment_path)

    out: list[str] = []
    for check in _MERGE_CHECKS:
        try:
            check(spine, [fragment])
        except MergeError as exc:
            out.append(f"merge: {exc}")

    candidate = prune_to_referenced(spine.spec, fragment.spec)
    exempt = _orphan_violations(candidate)
    out.extend(
        v
        for v in WS.validate_worldspec(candidate, profile=_structural_profile())
        if v not in exempt
    )
    out.extend(WS.consistency_sweep_violations(candidate))
    out.extend(WS.tolerance_parity_violations(candidate))
    out.extend(WS.scaffold_sterility_violations(candidate))
    out.extend(WS.bounds_reachability_violations(candidate))
    return out


# ---------------------------------------------------------------------------
# merge checks
# ---------------------------------------------------------------------------


def _check_collisions(spine: Part, fragments: list[Part]) -> None:
    """Every id/path is declared exactly once, by exactly one part."""
    for kind, attr, key in (
        ("entity", "entities", "id"),
        ("attribute", "attributes", "name"),
        ("document", "documents", "path"),
        ("fact", "facts", "id"),
        ("anomaly", "anomalies", "id"),
    ):
        owner: dict[str, Part] = {}
        for part in (spine, *fragments):
            for row in getattr(part.spec, attr):
                ident = getattr(row, key)
                held = owner.get(ident)
                if held is None:
                    owner[ident] = part
                    continue
                label = "document path" if kind == "document" else f"{kind} id"
                if held is part:
                    # intra-file duplicate: name the file ONCE and do not blame
                    # the spine for a fragment's own repetition (review MINOR-9).
                    raise MergeError(
                        f"{part.label}: duplicate {label} {ident!r} — declared twice in "
                        f"the same file"
                    )
                if held is spine:
                    raise MergeError(
                        f"{part.label}: redefines spine {kind} {ident!r} — the spine is frozen; "
                        f"a fragment contributes facts/anomalies (and its own documents), "
                        f"never a second definition of a spine object"
                    )
                raise MergeError(
                    f"duplicate {label} {ident!r}: declared by both {held.label} and {part.label}"
                )


def _check_twin_locality(spine: Part, fragments: list[Part]) -> None:
    """A ``twin_of`` pair must be declared by ONE part.

    The RU/EN twin is a single authoring unit — same facts, same anomalies, one
    lane's prose. A twin reaching into another part means two authors own halves
    of one document pair, and neither can validate it alone. That includes a
    fragment document twinning a SPINE document: the spine's 62 shared documents
    twin each other, and a lane's prose twins its own prose.
    """
    parts = [spine, *fragments]
    owner = {d.path: part for part in parts for d in part.spec.documents}
    for part in parts:
        for doc in part.spec.documents:
            if not doc.twin_of:
                continue
            target = owner.get(doc.twin_of)
            if target is None or target is part:
                continue  # dangling twin_of is validate_worldspec's report
            raise MergeError(
                f"{part.label}: document {doc.path!r} declares twin_of {doc.twin_of!r}, which "
                f"{target.label} owns — an RU/EN twin pair must be declared by ONE part"
            )


def _check_world_render(spine: Part, fragments: list[Part]) -> None:
    """The world-level ``render`` lexicon is spine-only (review MAJOR-4).

    ``_union`` can keep exactly one world render block, so a second one would be
    silently dropped — the lane would author a lexicon, see it vanish, and the
    generator would render someone else's phrasing. NOTE this is the WORLD-level
    ``spec.render``; the per-DOCUMENT ``render`` blocks a fragment puts on its
    own generator prose (narratives, sterility declarations, email/chat headers)
    are required and untouched by this check.
    """
    for part in fragments:
        if part.spec.render is not None:
            raise MergeError(
                f"{part.label}: declares a world-level 'render' lexicon; that block is "
                f"spine-only (one world, one lexicon — a second would be silently dropped "
                f"by the merge). Per-DOCUMENT render blocks on the fragment's own documents "
                f"are unaffected."
            )


def _check_ownership(spine: Part, fragments: list[Part]) -> None:
    """Enforce the spine's ``pair_ownership`` map + the bounds-lane default.

    ``pair_ownership`` is spine-only (review MAJOR-1): a fragment that could
    contribute entries to the map could authorize its own violation, which is
    the ownership gate defeating itself.

    Ownership is skipped for a fragment that declares no ``lane``; a spine with
    no ``pair_ownership`` block still defends its ``bounds_envelope``
    attributes, which lane ``f3`` owns by default.
    """
    for part in fragments:
        if part.pair_ownership is not None:
            raise MergeError(
                f"{part.label}: declares 'pair_ownership'; that block is spine-only — a "
                f"fragment able to edit the ownership map could authorize its own "
                f"cross-lane write. Move the entry into the spine."
            )

    ownership = dict(spine.pair_ownership or {})
    attrs = {a.name: a for part in (spine, *fragments) for a in part.spec.attributes}

    for part in fragments:
        if part.lane is None:
            continue
        lane = part.lane.casefold()
        for fact in part.spec.facts:
            pair = f"{fact.entity}|{fact.attribute}"
            declared = ownership.get(pair)
            if declared is not None:
                if declared.casefold() != lane:
                    raise MergeError(
                        f"{part.label}: fact {fact.id!r} writes on pair {pair!r}, which "
                        f"pair_ownership assigns to lane {declared!r}, not {part.lane!r}"
                    )
                continue
            attr = attrs.get(fact.attribute)
            if attr is not None and attr.bounds_envelope is not None and lane != BOUNDS_LANE:
                raise MergeError(
                    f"{part.label}: fact {fact.id!r} writes on attribute "
                    f"{fact.attribute!r}, which declares a bounds_envelope and is therefore "
                    f"owned by lane {BOUNDS_LANE!r}, not {part.lane!r} — a bounds anomaly is "
                    f"one coupled unit (principle envelope + instance pole + reachability). "
                    f"Reassign it in the spine's pair_ownership to override."
                )


#: Every cross-part check, in report order. ``merge`` raises on the first;
#: ``validate_fragment`` runs them all and reports each as a violation.
_MERGE_CHECKS = (
    _check_collisions,
    _check_twin_locality,
    _check_world_render,
    _check_ownership,
)


# ---------------------------------------------------------------------------
# merge
# ---------------------------------------------------------------------------


def _sorted_spec(spec):
    """Stable, content-addressable ordering: every list sorted by its identity key."""
    return spec.model_copy(
        update={
            "documents": sorted(spec.documents, key=lambda d: d.path),
            "entities": sorted(spec.entities, key=lambda e: e.id),
            "attributes": sorted(spec.attributes, key=lambda a: a.name),
            "facts": sorted(spec.facts, key=lambda f: f.id),
            "anomalies": sorted(spec.anomalies, key=lambda a: a.id),
        }
    )


def merge(spine_path: str | Path, *fragment_paths: str | Path):
    """Spine + every fragment as ONE deterministic, ``w2``-profiled worldspec."""
    spine = load_part(spine_path, label="spine")
    fragments = [load_part(p) for p in fragment_paths]
    for check in _MERGE_CHECKS:
        check(spine, fragments)
    merged = _union([spine, *fragments])
    return _sorted_spec(merged.model_copy(update={"profile": MERGED_PROFILE}))


def orphan_report(spec) -> list[str]:
    """Spine objects the merged world never uses — a REPORT, never an error.

    Fragments are written in parallel, so an entity, document or envelope
    nobody claimed is expected mid-build; it is the mop-up lane's worklist, and
    only the final ``worldspec.py --profile w2`` run turns it into a failure.
    """
    facted_entities = {f.entity for f in spec.facts}
    facted_docs = {p for f in spec.facts for p in f.docs}
    principle_attrs = {f.attribute for f in spec.facts if f.modality == "principle"}

    out = [
        f"orphan: entity {e.id} has no fact in the merged world"
        for e in spec.entities
        if e.id not in facted_entities
    ]
    out.extend(
        f"orphan: document {d.path} is referenced by no fact"
        for d in spec.documents
        if d.path not in facted_docs
    )
    # An envelope no principle fact carries is a DARK bounds anomaly: declared
    # in gold, unreachable by the engine (worldspec.py:1442-1452 turns it into a
    # hard violation at w2 re-validation).
    out.extend(
        f"orphan: attribute {a.name} declares bounds_envelope but no principle fact carries it"
        for a in spec.attributes
        if a.bounds_envelope is not None and a.name not in principle_attrs
    )
    return out


def write_merged(spec, out_path: str | Path) -> Path:
    """Write a merged worldspec deterministically (sorted lists, stable keys)."""
    out_path = Path(out_path)
    payload = _sorted_spec(spec).model_dump(mode="json", by_alias=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate one W2 worldspec fragment against the spine, or merge them all."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_validate = sub.add_parser("validate", help="validate ONE fragment against the spine")
    p_validate.add_argument("spine", type=Path)
    p_validate.add_argument("fragment", type=Path)

    p_merge = sub.add_parser("merge", help="merge the spine + every fragment into one worldspec")
    p_merge.add_argument("spine", type=Path)
    p_merge.add_argument("fragments", type=Path, nargs="+")
    p_merge.add_argument("--out", type=Path, required=True, help="output worldspec path")

    args = parser.parse_args(argv)

    try:
        if args.command == "validate":
            violations = validate_fragment(args.spine, args.fragment)
            if violations:
                for v in violations:
                    print(f"VIOLATION {v}", file=sys.stderr)
                print(
                    f"ws_fragment: {args.fragment} INVALID ({len(violations)} violations)",
                    file=sys.stderr,
                )
                return 1
            print(f"ws_fragment: {args.fragment} OK against {args.spine}")
            return 0

        merged = merge(args.spine, *args.fragments)
        # inside the guard (review MINOR-8): a write failure must exit 1, not
        # traceback out of a tool the build pipeline calls.
        write_merged(merged, args.out)
    except (MergeError, OSError, json.JSONDecodeError) as exc:
        print(f"ws_fragment: {exc}", file=sys.stderr)
        return 1

    # A lane-less fragment silently skips the ownership gate; say so (MINOR-10).
    for path in args.fragments:
        if load_part(path).lane is None:
            print(f"WARNING: {path} declares no lane; pair-ownership unchecked for its facts")

    orphans = orphan_report(merged)
    for line in orphans:
        print(line)
    counts = ", ".join(
        f"{key}={len(getattr(merged, key))}"
        for key in ("documents", "entities", "attributes", "facts", "anomalies")
    )
    print(
        f"ws_fragment: wrote {args.out} [profile={merged.profile}] ({counts}); "
        f"{len(orphans)} orphan(s). Re-validate with "
        f"`python eval/tools/worldspec.py {args.out} --profile w2`."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
