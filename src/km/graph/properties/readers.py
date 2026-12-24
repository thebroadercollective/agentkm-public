"""THE READER CENSUS OF THE HIDE (DESIGN-KG 1.7 THE HIDE; the review's m-5): every statement of the product that reads
km.claims, and what it does about hidden facts. tests/unit/graph/properties/test_reader_census.py finds the statements in
the source and fails on one this registry does not name.

  SURFACE   a reader of facts on the graph's surfaces (pages, retrieval, answers, conflict candidates). It must ask
            ``hide_predicate``. Whether it does is READ FROM ITS SOURCE, here: a row is waiting until then, and turns live
            with the commit that adds the predicate, whoever lands first. While one is waiting, a hide list is refused
            (:func:`km.graph.properties.hide.hide_policy`).
  BY_ID     it resolves a citation, a link or a decision that already names the fact: it answers, hidden or not (INV.01: a
            citation resolves to its exact span; a page that cites a hidden fact is queued to be written again).
  STORE     it keeps, counts, moves, measures or deletes facts, or decides about things: a hidden fact is a fact there
            (1.7 ORDER: standing counts it; 1.9: a removal removes it).

The cluster table needs no row: a cluster's primary and count are over visible facts (km.claims.cluster_ops), so a reader
that goes through ``primary_claim_id`` alone sees no hidden fact."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

__all__ = [
    "BY_ID",
    "READS",
    "STORE",
    "SURFACE",
    "SurfaceReader",
    "named_reads",
    "pending",
    "waiting_for",
]

SRC = Path(__file__).resolve().parents[3] / "km"

READS = re.compile(r"\b(?:FROM|JOIN|UPDATE|INTO|USING)\s+(?:ONLY\s+)?km\.claims\b", re.IGNORECASE)
PREDICATE = "hide_predicate("


@dataclass(frozen=True)
class SurfaceReader:
    """``name``: the function, or the module-level constant, that holds the statement. ``needs``: how many times the
    predicate must stand in it. ``through``: the call that adds it from outside, looked for in the whole file."""

    path: str
    name: str
    owner: str
    needs: int = 1
    through: str | None = None


_HIDDEN_OUT = "population.hidden_out({})"
SURFACE: tuple[SurfaceReader, ...] = (
    # pages (lane L6)
    SurfaceReader("synth/project.py", "_tension_rows", "L6"),
    SurfaceReader(
        "synth/project.py", "_cluster_views", "L6"
    ),  # the members; the primary is a visible fact
    SurfaceReader("synth/project.py", "_unclustered_claims", "L6"),
    # page standing and the "written as" line (lane L6, DESIGN-KG 1.6): visible facts only
    SurfaceReader("synth/project.py", "_VISIBLE_FACTS_SQL", "L6"),
    SurfaceReader("synth/project.py", "_FLOOR_SQL", "L6"),
    SurfaceReader("synth/project.py", "_TIMELINE_SQL", "L6"),
    SurfaceReader("synth/project.py", "_WRITTEN_AS_SQL", "L6"),
    # the shown facts whose quote the entity's description is (OI-1318)
    SurfaceReader("synth/project.py", "_DESCRIPTION_SOURCES_SQL", "L6"),
    # the plain view of an entity without a page (s147-noview): the page's own population
    SurfaceReader("api/entity_view.py", "_FACTS_SQL", "L6"),
    SurfaceReader("api/entity_view.py", "_NAMES_SQL", "L6"),
    SurfaceReader("api/entity_view.py", "_DOCUMENTS_SQL", "L6"),
    # retrieval and answers (lane L7)
    SurfaceReader("retrieval/synth_select.py", "_resolve_poles", "L7"),
    SurfaceReader("retrieval/kg_match.py", "_CLAIM_CHUNKS_SQL", "L7"),
    SurfaceReader("retrieval/kg_match.py", "_DF_SQL", "L7"),
    SurfaceReader("retrieval/kg_arm.py", "_EXPAND_SQL", "L7"),
    SurfaceReader("retrieval/claim_table.py", "_SPANS_SQL", "L7"),
    SurfaceReader("retrieval/claim_table.py", "_MEMBER_DOCS_SQL", "L7"),
    SurfaceReader("retrieval/ask.py", "_synth_context", "L7"),
    SurfaceReader("retrieval/ask.py", "_point_path_tensions", "L7"),
    # K3 lane L7's graph reads (THE LINK's admission counts, the map arm's passages): each asks the predicate itself
    SurfaceReader("retrieval/kg_match.py", "_LINK_CC_SQL", "L7"),
    SurfaceReader("retrieval/kg_match.py", "_LINK_DF_SQL", "L7"),
    SurfaceReader("retrieval/kg_arm.py", "_MAP_SQL", "L7"),
    # the candidates of the conflict engine (lane L5)
    *(
        SurfaceReader("claims/contradict.py", n, "L5", through=_HIDDEN_OUT.format(n))
        for n in ("_CANDIDATE_CLAIMS_SQL", "_CANDIDATE_CLAIMS_COUNT_SQL", "_EA_PAIRS_SQL")
    ),
)

#: (path, function or constant) -> why
BY_ID: dict[tuple[str, str], str] = {
    (
        "graph/contract/fragments.py",
        "evidence_docs",
    ): "which documents have evidence on a row: a hidden fact counts like another (OI-1276)",
    (
        "api/pages.py",
        "_SOURCES_SQL",
    ): "the spans behind a marker the page's current revision carries",
    ("graph/contract/fragments.py", "poles_exist_predicate"): "is every pole still a row",
    ("conversation/store.py", "source_availability"): "does a source an answer cited still exist",
    (
        "conversation/turn.py",
        "read_carried",
    ): "the spans an earlier answer of the conversation cited",
    (
        "synth/project.py",
        "_distinct_doc_count",
    ): "the documents of the facts a caller already chose",
    (
        "synth/project.py",
        "_BESIDE_UNCONFIRMED_SQL",
    ): "does a sentence also state an unconfirmed fact: a hidden one is as unconfirmed as another (OI-1318)",
    (
        "synth/project.py",
        "_QUOTES_BESIDE_UNCONFIRMED_SQL",
    ): "where the denials the page already shows stand (OI-1318)",
    (
        "synth/project.py",
        "promote_topic_advisory",
    ): "a person's first touch of a topic: moves the advisory mark",
    (
        "synth/citations.py",
        "_CLAIMS_SQL",
    ): "the facts a stored revision or a draft already cites: is each still there, visible and live",
    (
        "synth/citations.py",
        "_MISSING_CLAIMS_SQL",
    ): "the facts a draft already cites: does each still exist (the stale-draft check)",
    (
        "synth/removal.py",
        "_ARMS",
    ): "the facts of named clusters, hidden or not: a page that cited the cluster lists them all",
    (
        "synth/removal.py",
        "_DANGLING_SQL",
    ): "the facts each published revision already cites: is each still there, visible and live",
    ("api/review.py", "_apply_doc_version"): "a person's decision on named facts",
    ("api/review.py", "_effect_supersession"): "a person's decision on named facts",
    (
        "api/review.py",
        "_effect_attribute_proposal",
    ): "a person's decision: the subjects of one attribute",
    ("api/review.py", "_docver_winner"): "the facts of a filed item",
    ("api/review.py", "_supersession_poles"): "the facts of a filed item",
    ("api/review.py", "_claim_poles"): "the facts of a filed item",
    (
        "api/review.py",
        "_sample_claims",
    ): "what a person judging a subject is shown of it, all of it",
    (
        "api/review.py",
        "_value_raw_samples",
    ): "what a person judging an attribute is shown of it, all of it",
    ("api/review.py", "_attribute_merge_impact"): "how many facts a person's merge would move",
    ("api/tensions.py", "suppress_attribute"): "a person's decision on the facts of one tension",
    # W11-DEL DEL-6, "source removed" (D-04): whether a fact an old page revision or a marker names still EXISTS
    (
        "api/pages.py",
        "_REVISIONS_SQL",
    ): "does each fact an old page revision cites still exist (source removed)",
    (
        "api/pages.py",
        "_marker_gone",
    ): "does the fact or cluster a marker names still exist (source removed)",
}

#: A file or a package (ending in "/") outside the surfaces -> why its readers keep hidden facts
STORE: dict[str, str] = {
    "claims/": "the claim plane: writes, moves, re-keys, adjudicates and measures facts",
    "cli/": "the operator's counts and repairs",
    "common/degradations/probes.py": "counts of the degradation ledger",
    "evalx/": "measurement of the store",
    "graph/conflicts/": "lane L5's own population, with its own census; its candidates come from contradict's rows",
    "graph/link/": "identity reads every fact: what a thing is does not change with what is shown",
    "graph/properties/": "the writer of the hide, and this census",
    "graph/rebuild/": "the rebuild makes every fact again",
    "graph/subjects/": "standing counts a fact hidden or not (DESIGN-KG 1.7 ORDER)",
    "health/": "health counts and the documents behind an unresolved marker",
    "ingest/": "quarantine, re-chunk and repair of a document's facts",
    "orchestrator/session_metrics.py": "counts of one document's job",
    "pus/": "the personal store's delete and its isolation sweep",
    "removal/": "a removal removes every fact of the document",
}


# --- what the source says -----------------------------------------------------------------------------------------------


def _owner(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    """The outermost function that holds the node, or the module-level name it is assigned to."""
    name = "<module>"
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(
            parents.get(node), ast.Module
        ):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if name == "<module>":
                name = ast.unparse(target)
    return name


def named_reads(path: Path) -> Iterator[tuple[str, int]]:
    """(function or constant, line) of every statement of a file that reads km.claims; docstrings are not statements."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and READS.search(n.value):
            if not isinstance(parents.get(n), ast.Expr):
                yield _owner(n, parents), n.lineno


def _segment(source: str, name: str) -> str:
    for node in ast.parse(source).body:
        names = []
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [ast.unparse(t) for t in node.targets]
        elif isinstance(node, ast.AnnAssign):
            names = [ast.unparse(node.target)]
        if name in names:
            return ast.get_source_segment(source, node) or ""
    return ""


def waiting_for(reader: SurfaceReader, source: str) -> bool:
    """Does this reader, as ``source`` has it, still show hidden facts?"""
    if reader.through is not None:
        return reader.through not in source
    return _segment(source, reader.name).count(PREDICATE) < reader.needs


@cache
def pending() -> tuple[str, ...]:
    """The surface readers that do not ask the predicate yet, as ``owner path:name``. Read from this process's source."""
    sources = {p: (SRC / p).read_text(encoding="utf-8") for p in {r.path for r in SURFACE}}
    return tuple(
        sorted(f"{r.owner} {r.path}:{r.name}" for r in SURFACE if waiting_for(r, sources[r.path]))
    )
