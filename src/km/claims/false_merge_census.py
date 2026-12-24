"""A6 / OI-170 — the standing bind-ledger false-merge census.

Ruled by the owner (session 67, D-IMPL-240 §A6, option (a)): a *standing* census computed
from the bind ledger, visible in ``km status`` **and** in the scorecard, built BEFORE the
reset so the new corpus is measured as it is minted.

**What this module is, precisely.** Five apertures onto the resolver's merge behaviour plus a
block naming what none of them can see. One payload, consumed by ``km status`` (through the
persisted health snapshot), ``km health`` and ``km resolver-census`` — the OI-29 lesson that a
class visible in one surface and invisible in another is how thirty-five degradation classes
ended up with six status lines.

**The one gated reading is COVERAGE, not the collision count** (construct validity,
D-IMPL-246). ``resolution.bind_guard_coverage`` asks "does every row of every bind-producing
action, written after the census epoch, carry a guard disposition?" — a property of the
RESOLVER, binary, written into the ledger by the resolver's own audit builders, moved by
essentially nothing corpus-shaped. The collision count (aperture A) is moved by corpus
identifier density, by the extractor's surface-minting behaviour (E6 measured the candidate
27B as materially terser), and — decisively — by the deployed guard itself, which removes its
own rule's population before it can become a bind row (measured: 0 / 16,645 on corpus A while
the alias-aware aperture B found 6 live candidates). By the owner's rule it is therefore
**report-only**.

**Vocabulary (bound by the build plan, A6-9).** Aperture A renders as "guard residual", B as
"form-collision candidates", C as "fan-in groups", D as "veto firings / eligible", E as
"reversals". Inside A, the member-of-parent hits whose PARENT name carries a designator (the MIP-g
shape the OI-604 repair's ruled class refuses) are ALSO reported as "outside the repair rule
(parent carries a number)" — a subset of the residual, never subtracted from it (R-130-11,
OI-637). The words "false merge" appear ONLY inside the ``not_measured`` block: the false merge
RATE needs labels, ``eval/real/gold/`` is empty by owner decision (D-IMPL-225), and no
aperture here has a measured precision or recall.

**Cost (OI-201).** Every read is bracketed on the ``km.audit_log`` primary key (``id >
epoch_id``), carries a ``LIMIT``, and runs under the caller's ``SET LOCAL statement_timeout``.
Nothing here aggregates a vector column. Migrations 0026 §3.2 and 0038 both refuse a general
``km.audit_log (action, ts)`` index and name this census as a reader allowed to stay on a scan
*"at campaign/report cadence, not per request"* — which is why the live ``km status`` census
line was DELETED in favour of the persisted snapshot (build plan binding A6-3).
"""

from __future__ import annotations

import datetime as _dt
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import text

from km.claims.translit import name_forms

__all__ = [
    "BIND_ACTIONS",
    "CENSUS_VERSION",
    "DECLINED_FALLTHROUGH",
    "DISPOSITION_BY_PATH",
    "EPOCH_ACTION",
    "EXEMPT_CROSS_LANGUAGE",
    "EXEMPT_FORMAT_VARIANT",
    "EXEMPT_INDOC_CLAIM_SUBJECT",
    "EXEMPT_RE_ENCOUNTER",
    "HOOKED",
    "INDOC_LABEL",
    "INDOC_OVER_GUARD",
    "INDOC_OVER_GUARD_LABEL",
    "NOT_MEASURED",
    "OUTSIDE_REPAIR_RULE_LABEL",
    "PARTIAL_LABEL",
    "PARTIAL_YEAR_VETO_ONLY",
    "TRUNCATION_SUBJECT",
    "UNKNOWN_DISPOSITION",
    "bind_action_literals",
    "bind_paths_in_source",
    "build_payload",
    "indoc_binds",
    "EpochExists",
    "collision_hits",
    "fan_in_groups",
    "guard_disposition",
    "outside_repair_rule_note",
    "partial_binds",
    "read_epoch",
    "render_lines",
    "residual_census",
    "snapshot_status_lines",
    "truncation_note",
    "veto_firing_rows",
    "write_epoch",
]

#: Stamped into every payload, into every health check's ``measured``, and into the deploy
#: marker. Bump it when a reading's MEANING changes, so a stored scorecard can never be read
#: back under the wrong definition.
CENSUS_VERSION = "false-merge-census/v1"

#: The epoch row's action. ONE row, written by ``km resolver-census --write-epoch`` at deploy
#: (build plan §5 step 3). "Post-epoch" = ``audit_log.id > epoch.id`` — a primary-key bracket,
#: never a ``ts``/``action`` scan (OI-201; the lesson of the round-1b soak down-count).
EPOCH_ACTION = "resolver.census_epoch"

#: EVERY action that records a bind actually taken; all three are read by the coverage check.
#:
#: * ``resolver.bind`` — OI-151 paths B-G, ref built by ``decide.build_bind_audit_ref``
#: * ``resolver.translit_bind`` — 2a, ref built by ``translit_bind.build_translit_bind_ref``
#: * ``resolver.hard_id_bind`` — path A, ref hand-built in ``blocking.hard_id_guard``
#:
#: A fourth one shipping unlisted is what ``bind_action_literals`` exists to catch.
BIND_ACTIONS: tuple[str, ...] = (
    "resolver.bind",
    "resolver.translit_bind",
    "resolver.hard_id_bind",
)

# --- guard dispositions -------------------------------------------------------------------
HOOKED = "hooked"
EXEMPT_RE_ENCOUNTER = "exempt_re_encounter"
EXEMPT_CROSS_LANGUAGE = "exempt_cross_language"
#: OI-1087: the format-variant coalesce (decide.FORMAT_VARIANT_COALESCE_PATH), exempt like the
#: cross-language arm it shares its machinery with.
EXEMPT_FORMAT_VARIANT = "exempt_format_variant"
#: OI-1319: the graph path's bind to the DOCUMENT'S OWN row of the name key (km.graph.subjects.identity DOC_KEY). No
#: ``pre_accept_veto`` runs: it asks only the person/text type side and, at commit, a person's DIFFERENT record. Not
#: :data:`EXEMPT_RE_ENCOUNTER`, which asserts the exact surface: the key is folded.
EXEMPT_DOC_KEY = "exempt_document_key"
#: OI-1154 D2e (session 146, owner R-146-49; DESIGN-OI1154-1155 r1): relate's in-document claim-subject bind on a BAND
#: outcome (decide.INDOC_CLAIM_SUBJECT_PATH). decide reached no verdict about identity there (mint, middle_band,
#: two_high_llm: no guard spoke) and the bind copies resolve's decision for the same key of the same document, whose own
#: bind row is already in the census: exempt from the residual, like the coalesce arms. Its own count and rendered line.
EXEMPT_INDOC_CLAIM_SUBJECT = "exempt_indoc_claim_subject"
#: OI-1154 D2e: the same bind made OVER a guard's recorded refusal (decide.INDOC_OVER_GUARD_PATH; homonym, ANN, a veto,
#: the section-label divert), only where [relate].indoc_bind_over_guard says so. NOT exempt: it stays in the residual
#: query, and gets its own name, count and rendered line, never folded into "all dispositioned" (as the hard-id
#: partial is) and rendered NEXT TO the veto firings, whose denominators read a veto as a bind prevented.
INDOC_OVER_GUARD = "indoc_over_guard"
DECLINED_FALLTHROUGH = "declined_fallthrough"
#: The hard-id ACCEPT path (``blocking.hard_id_guard``'s ``resolver.hard_id_bind`` row). It is
#: not a decline and it is not hooked: it reached the bind because both names are one standard's number
#: (OI-1399) and past the YEAR veto only, and it never calls ``decide.pre_accept_veto`` — no designator veto, no
#: part-no veto, no section-label divert. Filing it under ``declined_fallthrough`` would let a
#: reader see a decline bucket and conclude that no ACCEPTED bind bypassed the guard set, which
#: is the OI-170 §4.4 mistake (a firing count read as evidence the class was handled). It
#: therefore gets its own NAME, its own count, and its own rendered line — never folded into
#: "all dispositioned" (build plan A6-5 ``[F2b]``).
PARTIAL_YEAR_VETO_ONLY = "partial_year_veto_only"
UNKNOWN_DISPOSITION = "unknown"

#: ``decision_path`` -> what the arm-agnostic guard (``decide.pre_accept_veto``) does on it.
#: Read out of the code, not asserted: ``resolve`` (decide.py:225) and ``two_high_llm``
#: (decide.py:268) call the hook directly; ``translit_exact_bind`` calls it at translit_bind.py:389;
#: the two dedup paths re-attach an EXACT ``surface+language`` to a prior provisional
#: (resolve.py:519-536, relate.py:334-341) and rule 5 would exempt them anyway (decide.py:625);
#: ``cross_language_coalesce`` is the ONE arm both vetoes are exempt from by rule 4
#: (decide.py:76-78); the hard-id arm's ACCEPT row is ``partial_year_veto_only`` — it asks
#: that both names are one number, applies the year veto and then binds WITHOUT reaching ``pre_accept_veto``
#: (blocking.py:560-585 are the two decline branches, which return above the bind row and are
#: stamped ``declined_fallthrough`` on their own ``resolver.hard_id_declined`` rows).
#:
#: Anything absent maps to ``unknown`` — the fail-open direction this table exists to catch.
DISPOSITION_BY_PATH: dict[str, str] = {
    "resolve": HOOKED,
    "two_high_llm": HOOKED,
    "translit_exact_bind": HOOKED,  # translit_bind.TRANSLIT_BIND_PATH
    "provisional_dedup": EXEMPT_RE_ENCOUNTER,
    "divert_dedup": EXEMPT_RE_ENCOUNTER,
    "cross_language_coalesce": EXEMPT_CROSS_LANGUAGE,
    "format_variant_coalesce": EXEMPT_FORMAT_VARIANT,  # OI-1087
    "hard_id": PARTIAL_YEAR_VETO_ONLY,
    "indoc_claim_subject": EXEMPT_INDOC_CLAIM_SUBJECT,  # OI-1154, decide.INDOC_CLAIM_SUBJECT_PATH
    "indoc_claim_subject_over_guard": INDOC_OVER_GUARD,  # OI-1154, decide.INDOC_OVER_GUARD_PATH
    # OI-1319, the graph path (km.graph.subjects.identity). key_join reads pre_accept_veto for every holder
    # (read_holder -> _vetoed) and the contract never joins a vetoed one; the commit's second ask reuses that reading.
    "doc_key": EXEMPT_DOC_KEY,
    "key_join": HOOKED,
}

#: Veto / decline actions and the bind paths each is reachable from. The denominators are
#: LOWER BOUNDS by construction — a veto removes its own numerator from the bind ledger — and
#: the renderer says so. The point is INERTNESS: ``resolver.llm_accept_veto`` fired 0 times
#: against 2,534 ``two_high_llm`` binds on corpus A, which a bare count renders as silent green.
VETO_ELIGIBILITY: dict[str, tuple[str, ...]] = {
    "resolver.year_veto": ("resolve", "two_high_llm", "translit_exact_bind"),
    "resolver.designator_veto": ("resolve", "two_high_llm", "translit_exact_bind"),
    "resolver.llm_accept_veto": ("two_high_llm",),
    "resolver.section_label_divert": ("resolve", "two_high_llm"),
    "resolver.translit_bind_declined": ("translit_exact_bind",),
    "resolver.hard_id_declined": ("hard_id",),
}

#: Aperture E's ledger vocabulary. ``review_items`` rejections are counted separately.
REVERSAL_ACTIONS: tuple[str, ...] = ("entity.unmerge", "resolver.translit_unbind")

#: ``review_items.decision->>'reason'`` values that record a REFUSED merge
#: (``km.claims.adjudication.writeback`` REASON_* vocabulary).
REVERSAL_REASONS: tuple[str, ...] = ("machine_reject", "residue_keep_split")

#: What NO aperture in this module can see. Printed by every renderer, verbatim. This is the
#: ONLY place the words "false merge" are allowed to appear in a rendered line.
NOT_MEASURED: tuple[str, ...] = (
    "the false-merge RATE (true false merges / merges) — needs labels; eval/real/gold/ is "
    "EMPTY by owner decision (D-IMPL-225) and OI-193 is waived for this cycle",
    "recall of every aperture — a false merge with no lexical signal (the homonym reading: "
    "'Kaltvind' the builder vs 'Kaltvind' the unit) is invisible to A/B/C/D alike",
    "precision of apertures A and B — judged by eye once, on one corpus; the six live "
    "aperture-B hits on corpus A included at least one benign notation pair",
    "the machine-adjudication plane's merges — that is rule 1c (km.claims.adjudication.qa, "
    "`km adjudicate qa-evaluate`), a DIFFERENT instrument on a different population; OI-170's "
    "own collision had no entity.merge row at all, so 1c could never have seen it",
)


def guard_disposition(decision_path: str | None) -> str:
    """What the arm-agnostic guard does on ``decision_path``.

    ``unknown`` for anything unlisted — including ``None`` and ``""``. That is deliberate and
    is the whole point of the coverage check: a bind path that ships without having been
    reasoned about must be LOUD, never silently assumed guarded.
    """
    if not decision_path:
        return UNKNOWN_DISPOSITION
    return DISPOSITION_BY_PATH.get(decision_path, UNKNOWN_DISPOSITION)


# ------------------------------------------------------------------------------------------
# source scan — "a new bind path cannot ship silently"
# ------------------------------------------------------------------------------------------
_WRITER_MODULES = ("resolve.py", "relate.py", "translit_bind.py")


def _module_constants(tree: Any) -> dict[str, str]:
    import ast

    out: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    out[target.id] = node.value.value
    return out


def _literal(node: Any, constants: Mapping[str, str]) -> str | None:
    import ast

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def _literals(node: Any, constants: Mapping[str, str]) -> set[str]:
    """:func:`_literal`, plus BOTH arms of a conditional expression (OI-1087: the coalesce writes
    ``CROSS_LANGUAGE_COALESCE_PATH if ... else FORMAT_VARIANT_COALESCE_PATH``)."""
    import ast

    if isinstance(node, ast.IfExp):
        return _literals(node.body, constants) | _literals(node.orelse, constants)
    lit = _literal(node, constants)
    return {lit} if lit else set()


def bind_paths_in_source(claims_dir: Path | None = None) -> set[str]:
    """Every ``decision_path`` a bind row can carry, read out of the SOURCE.

    Three sources, because the writers reach a path three different ways:

    * the three bind writers (``resolve.py``, ``relate.py``, ``translit_bind.py``) — string
      literals (and module-level string constants) passed as ``decision_path=`` or as
      ``_bind_row``'s second positional argument;
    * ``decide.py`` — the ``path=`` of every ``Decision(action="resolve", …)``, because a
      writer passes ``decision.path`` through verbatim and ``action="resolve"`` is the ONLY
      decision that becomes a bind;
    * ``graph/subjects/identity.py`` (OI-1319) — with the graph on, resolve and relate pass ``p.path``, set
      where a plan gets a ``join``: ``Plan(probe, <path>, <join...>)`` (positionally or ``join=``),
      ``replace(p, path=<path>, join=<row>)`` and ``p.path, p.join = <path>, <row>``.

    ``hard_id`` is added by hand: path A's ref is built in ``blocking.py`` with no
    ``decision_path=`` keyword anywhere. Used by a unit test to assert
    :data:`DISPOSITION_BY_PATH` covers all of them. A grep would also match comments and
    docstrings; parsing will not.
    """
    import ast

    root = claims_dir or Path(__file__).resolve().parent
    paths: set[str] = set()
    # OI-1087: a writer may pass a path constant it IMPORTS from decide.py (the coalesce paths).
    decide_constants = _module_constants(
        ast.parse((root / "decide.py").read_text(encoding="utf-8"))
    )

    for name in _WRITER_MODULES:
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        constants = {**decide_constants, **_module_constants(tree)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            if isinstance(callee, ast.Name) and callee.id == "_bind_row" and len(node.args) >= 2:
                paths |= _literals(node.args[1], constants)
            for kw in node.keywords:
                if kw.arg != "decision_path":
                    continue
                paths |= _literals(kw.value, constants)

    tree = ast.parse((root / "decide.py").read_text(encoding="utf-8"))
    constants = _module_constants(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        if not (isinstance(callee, ast.Name) and callee.id == "Decision"):
            continue
        kwargs = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        if "action" not in kwargs or _literal(kwargs["action"], constants) != "resolve":
            continue
        lit = _literal(kwargs["path"], constants) if "path" in kwargs else None
        if lit:
            paths.add(lit)

    paths |= _graph_join_paths(root.parent / "graph" / "subjects" / "identity.py")
    paths.add("hard_id")
    return paths


def _graph_join_paths(source: Path) -> set[str]:
    """The path of every plan that carries a join in ``source``. A name that is no module constant reads as itself,
    so that it fails the closure test instead of dropping out of it."""
    import ast

    tree = ast.parse(source.read_text(encoding="utf-8"))
    constants = _module_constants(tree)
    named: list[Any] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            callee = node.func.id if isinstance(node.func, ast.Name) else None
            kwargs = {kw.arg: kw.value for kw in node.keywords}
            join = kwargs.get("join")
            joined = join is not None and not (
                isinstance(join, ast.Constant) and join.value is None
            )
            if callee == "Plan" and (len(node.args) > 2 or joined):
                named.append(node.args[1] if len(node.args) > 1 else kwargs["path"])
            elif callee == "replace" and joined and "path" in kwargs:
                named.append(kwargs["path"])
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
            for target in node.targets:
                if isinstance(target, ast.Tuple):
                    attrs = [e.attr for e in target.elts if isinstance(e, ast.Attribute)]
                    if attrs == ["path", "join"]:
                        named.append(node.value.elts[0])
    return {_literal(n, constants) or ast.unparse(n) for n in named}


_BIND_ACTION_RE = re.compile(r'"(resolver\.[a-z0-9_]*bind[a-z0-9_]*)"')


def bind_action_literals(claims_dir: Path | None = None) -> set[str]:
    """Every ``"resolver.*bind*"`` action string literal in ``src/km/claims/``.

    The closure test for :data:`BIND_ACTIONS`: a new bind-producing action must be either
    listed there or explicitly named as not-a-bind in the test, never silently unread.
    """
    root = claims_dir or Path(__file__).resolve().parent
    found: set[str] = set()
    for path in sorted(root.glob("*.py")):
        if path.name == Path(__file__).name:
            continue
        found.update(_BIND_ACTION_RE.findall(path.read_text(encoding="utf-8")))
    return found


# ------------------------------------------------------------------------------------------
# aperture A — guard residual (report-only)
# ------------------------------------------------------------------------------------------
def repaired_keys(split_rows: Iterable[Mapping[str, Any]]) -> set[tuple[str, str]]:
    """``(entity_id, surface casefold)`` for every family surface an ``entity.designator_split``
    row moved off ``entity_id`` (OI-604 row 2). PURE."""
    out: set[tuple[str, str]] = set()
    for row in split_rows:
        for fam in row.get("families") or []:
            for surface in fam.get("surfaces") or []:
                out.add((str(row["entity_id"]), str(surface).casefold()))
    return out


def residual_census(
    rows: Iterable[Mapping[str, Any]],
    n_binds: int,
    repaired: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Retro-apply the DEPLOYED designator rule to bind rows. PURE.

    ``rows`` = ``(entity_id, surface, canonical_name)`` triples. The rule is
    :func:`km.claims.decide.designator_veto_reason` itself — one rule, so the census can never
    disagree with the guard it monitors — and the case-folded ``(entity, surface)`` dedupe is
    the original census (b) key, so a case-variant re-encounter of an alias the first bad bind
    CREATED is not double-counted.

    The result ALWAYS carries its denominator: a bare count on this reading is meaningless
    (the same 6 hits are a catastrophe on 600 binds and noise on 600,000).
    """
    from km.claims.decide import designator_veto_reason, member_of_parent_reason
    from km.claims.designator_split import outside_repair_rule

    by_reason: Counter[str] = Counter()
    entities: set[str] = set()
    outside_n = 0
    outside_entities: set[str] = set()
    examples: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    repaired_n = 0
    for row in rows:
        entity_id = str(row["entity_id"])
        surface = row["surface"] or ""
        target = row["canonical_name"] or ""
        key = (entity_id, surface.casefold())
        if key in seen:
            continue
        seen.add(key)
        # OI-604 (plan numbered row 1): the member-of-parent rule is read DIRECTLY (never through
        # the lever), so this aperture sees the class whatever [resolution].member_of_parent_veto
        # reads — and guard_residual 0 is no longer true BY CONSTRUCTION for it (plan RC-4).
        targets = name_forms(target)  # a Latin surface is read against the romanised form
        reason = designator_veto_reason(surface, targets) or member_of_parent_reason(
            surface, targets
        )
        if reason is None:
            continue
        if reason == "designator_member_of_parent" and key in (repaired or set()):
            repaired_n += 1  # split off by `km entities unbind-designator`: history, not residue
            continue
        by_reason[reason] += 1
        entities.add(entity_id)
        if reason == "designator_member_of_parent" and any(
            outside_repair_rule(surface, t) for t in targets
        ):
            # R-130-11 (OI-637): STILL a hit (the total is unchanged), but the parent's own name
            # carries a designator, so the OI-604 repair's ruled class refuses it by design — a
            # reader must not take it for an unfinished repair. The repair's OWN predicate decides.
            outside_n += 1
            outside_entities.add(entity_id)
        if len(examples) < 20:
            examples.append(
                {
                    "entity_id": entity_id,
                    "surface": surface,
                    "target_name": target,
                    "reason": reason,
                }
            )
    total = sum(by_reason.values())
    return {
        "hits": total,
        "binds": n_binds,
        "rate": (total / n_binds) if n_binds else None,
        "by_reason": dict(sorted(by_reason.items())),
        "entities": len(entities),
        "examples": examples,
        "repaired": repaired_n,
        "outside_repair_rule": outside_n,
        "outside_repair_rule_entities": len(outside_entities),
    }


# ------------------------------------------------------------------------------------------
# aperture B — form-collision candidates (report-only, alias-aware)
# ------------------------------------------------------------------------------------------
def collision_hits(forms_by_entity: Mapping[str, Sequence[str]]) -> list[dict[str, Any]]:
    """Entities holding two forms the deployed designator rule fires on. PURE.

    Alias-aware, which is exactly what aperture A cannot be: the FIRST bad bind writes the
    colliding surface into ``entity_aliases``, so a ledger-only census reads 0 on precisely
    the corpus that carries the defect. Measured on corpus A: A = 0/16,645, B = 6 entities.

    **Precision unmeasured.** A candidate list for a human, never a verdict — the renderer
    says "form-collision candidates" and never "false merges". At most one hit per entity
    (the first colliding pair): the reading is "this entity is worth a look", not a pair count.
    """
    from km.claims.decide import designator_veto_reason, member_of_parent_reason

    hits: list[dict[str, Any]] = []
    for entity_id, raw_forms in forms_by_entity.items():
        forms = sorted({n for f in raw_forms if f for n in name_forms(f)})
        if len(forms) < 2:
            continue
        hit: dict[str, Any] | None = None
        for i, left in enumerate(forms):
            for right in forms[i + 1 :]:
                # OI-604: the member rule is direction-free (R-126-5), so ONE call on the
                # unordered pair; the deployed equal-count rule keeps priority.
                reason = designator_veto_reason(left, [right]) or member_of_parent_reason(
                    left, [right]
                )
                if reason is not None:
                    hit = {
                        "entity_id": str(entity_id),
                        "left": left,
                        "right": right,
                        "reason": reason,
                    }
                    break
            if hit is not None:
                break
        if hit is not None:
            hits.append(hit)
    return sorted(hits, key=lambda h: (h["reason"], h["entity_id"]))


# ------------------------------------------------------------------------------------------
# aperture C — fan-in groups (report-only)
# ------------------------------------------------------------------------------------------
def fan_in_groups(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``(entity_id, chunk_id)`` groups with >= 2 distinct bound surfaces. PURE.

    Explicitly a DETECTOR, not a guard: the OI-170 root-cause read rejected it as a guard (411
    groups on the run corpus, most of them legitimate — an entity genuinely named three ways
    in one paragraph). Report-only, surfaces truncated.
    """
    grouped: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in rows:
        entity_id, chunk_id, surface = row["entity_id"], row["chunk_id"], row["surface"]
        if not entity_id or not chunk_id or not surface:
            continue
        grouped[(str(entity_id), str(chunk_id))].add(str(surface))
    out = [
        {
            "entity_id": entity_id,
            "chunk_id": chunk_id,
            "n_surfaces": len(surfaces),
            "surfaces": sorted(surfaces)[:5],
        }
        for (entity_id, chunk_id), surfaces in grouped.items()
        if len(surfaces) >= 2
    ]
    return sorted(out, key=lambda g: (-g["n_surfaces"], g["entity_id"], g["chunk_id"]))


# ------------------------------------------------------------------------------------------
# aperture D — veto firings / eligible (report-only)
# ------------------------------------------------------------------------------------------
def veto_firing_rows(
    firings: Mapping[str, int], binds_by_path: Mapping[str, int]
) -> list[dict[str, Any]]:
    """One row per veto action: firings, its eligible bind denominator, and the rate. PURE.

    Every listed action gets a row even at ZERO firings — that is the inertness detector, and
    an absent line is exactly how "the year veto was inert on 60 % of binds" read as green for
    a month (OI-170 §4.4). The denominator is a LOWER BOUND: a veto that fires removes its own
    numerator from the bind ledger.
    """
    rows: list[dict[str, Any]] = []
    for action, paths in VETO_ELIGIBILITY.items():
        eligible = sum(int(binds_by_path.get(p, 0)) for p in paths)
        fired = int(firings.get(action, 0))
        rows.append(
            {
                "action": action,
                "firings": fired,
                "eligible_binds": eligible,
                "eligible_paths": list(paths),
                "rate": (fired / eligible) if eligible else None,
                "inert": fired == 0 and eligible > 0,
                # More firings than eligible binds is not a paradox, it is a READING of a
                # ledger whose bind rows predate the stamp: an unstamped row carries no
                # `decision_path`, so it lands in the "" bucket and its arm's denominator
                # reads 0 while the veto's own rows still count. Flagged rather than hidden;
                # after the reset (ruling (a)) every bind row is stamped and it clears.
                "denominator_incomplete": fired > eligible,
            }
        )
    return sorted(rows, key=lambda r: r["action"])


# ------------------------------------------------------------------------------------------
# coverage (the gated half) — pure verdict over the ledger's own grouping
# ------------------------------------------------------------------------------------------
def coverage_verdict(groups: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The gated reading, PURE, over post-epoch ``(action, decision_path, producer, guards)``
    groups with their counts.

    Three ways to fail, one of which Rev 1 of the plan could not express and ``[F2]`` fixed:

    * ``guards`` is **missing** from the ref (``None``) — a row written by code that predates
      the stamp, or by a writer that bypassed the shared builder. This is the fail-OPEN
      direction the check exists to catch, so it FAILS rather than being ignored.
    * ``guards`` is ``"unknown"`` — a bind path nobody dispositioned.
    * the stamped disposition DISAGREES with :data:`DISPOSITION_BY_PATH` for that path — the
      ledger and the table have drifted apart.

    Zero post-epoch bind rows is UNKNOWN, never OK: nothing measured is not a pass.
    """
    total = 0
    by_disposition: Counter[str] = Counter()
    missing: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    disagreeing: list[dict[str, Any]] = []
    binds_by_path: Counter[str] = Counter()
    for group in groups:
        n = int(group["n"])
        action = str(group.get("action") or "")
        path = str(group.get("decision_path") or "")
        producer = str(group.get("producer") or "")
        stamped = group.get("guards")
        total += n
        binds_by_path[path] += n
        offender = {"action": action, "decision_path": path, "producer": producer, "n": n}
        if stamped is None:
            missing.append(offender)
            by_disposition["<missing>"] += n
            continue
        by_disposition[str(stamped)] += n
        if str(stamped) == UNKNOWN_DISPOSITION:
            unknown.append(offender)
        elif str(stamped) != guard_disposition(path):
            disagreeing.append(
                {**offender, "stamped": str(stamped), "expected": guard_disposition(path)}
            )
    return {
        "post_epoch_binds": total,
        "by_disposition": dict(sorted(by_disposition.items())),
        "missing_guards": missing,
        "unknown_paths": unknown,
        "disagreeing_paths": disagreeing,
        "binds_by_path": dict(sorted(binds_by_path.items())),
    }


# ==========================================================================================
# bounded SQL
# ==========================================================================================
# **Every statement here is bracketed on ``km.audit_log``'s PRIMARY KEY and carries a LIMIT**
# (OI-201: on this box read-only is not a safety property, query COST is). The audit table has
# no general ``(action, ts)`` index — migrations 0026 §3.2 and 0038 both refuse one and name
# this census as a reader allowed to stay on a scan *at campaign/report cadence*, which is
# exactly why the live ``km status`` line is gone. So: pk bracket, LIMIT, and the caller's
# ``SET LOCAL statement_timeout``. ``test_every_census_query_is_bounded`` asserts the LIMIT
# half over :data:`ALL_SQL`; :func:`build_payload` applies the timeout half.

#: The FIRST epoch row (``[R1]``). A forward scan on the pkey that stops at the first match.
#:
#: ``min(id)``, not ``max(id)``, and the difference is the whole point: with "newest wins", a
#: coverage FAIL on 40 unstamped rows (a worker that missed the restart) is cleared by re-running
#: ``--write-epoch`` — the new epoch id sits ABOVE those rows, they become pre-epoch, "never a
#: pass and never a failure", and the check turns green with nothing fixed. A later row can never
#: move the fail line forward.
EPOCH_SQL = text(
    "SELECT id, ts, ref FROM km.audit_log WHERE action = :epoch_action ORDER BY id ASC LIMIT 1"
)

#: The NEWEST epoch row — used ONLY by :func:`write_epoch`, to record WHICH row a supersession
#: displaces (review round-2 F2: with three epochs the third claimed to supersede the first and
#: the middle row fell out of the chain; an audit chain should be a chain). It never sets the
#: bracket: the reader is :data:`EPOCH_SQL`, and ``test_the_newest_epoch_reader_is_the_writers
#: _only_and_the_fail_line_reader_stays_min_id`` is what keeps the two from being confused.
NEWEST_EPOCH_SQL = text(
    "SELECT id, ts, ref FROM km.audit_log WHERE action = :epoch_action ORDER BY id DESC LIMIT 1"
)

#: The gated read: post-epoch bind rows grouped by what they were stamped with. The LIMIT
#: bounds the number of GROUPS (corpus A had 6 distinct (path, producer) pairs); hitting it is
#: reported as truncation, never silently.
COVERAGE_SQL = text(
    "SELECT a.action AS action,"
    "       coalesce(a.ref->>'decision_path', '') AS decision_path,"
    "       coalesce(a.ref->>'producer', '') AS producer,"
    "       a.ref->>'guards' AS guards,"
    "       count(*) AS n"
    "  FROM km.audit_log a"
    " WHERE a.id > :epoch_id AND a.action = ANY(:actions)"
    " GROUP BY 1, 2, 3, 4 ORDER BY n DESC, 1, 2, 3 LIMIT :limit"
)

#: The same grouping over PRE-epoch rows. Counted and reported separately, never as a pass and
#: never as a failure — after the reset there are no pre-epoch rows, which is what ruling (a)
#: bought.
PRE_EPOCH_SQL = text(
    "SELECT a.action AS action,"
    "       coalesce(a.ref->>'decision_path', '') AS decision_path,"
    "       (a.ref ? 'guards') AS stamped,"
    "       count(*) AS n"
    "  FROM km.audit_log a"
    " WHERE a.id <= :epoch_id AND a.action = ANY(:actions)"
    " GROUP BY 1, 2, 3 ORDER BY n DESC, 1, 2 LIMIT :limit"
)

#: Aperture A candidates. ``target_name`` comes from the ref when the writer stamped it and
#: falls back to the live entities join — so the reading stops drifting when an entity is later
#: renamed or merged (recon §3.2). LEFT JOIN, so a bind onto an entity that has since gone is
#: still counted rather than silently dropped.
#:
#: Session 131 lane FUP (A5 REPORT §5(v)): GROUP BY is the old ``SELECT DISTINCT``, and the
#: ORDER BY makes the window at the cap DETERMINISTIC — the newest distinct triples by audit id
#: (ties on the triple). A bare LIMIT with no ORDER BY read an ARBITRARY subset once the cap
#: bound, so two runs could disagree about whether a given bind was in the reading. The sort
#: covers only the post-epoch bind rows the DISTINCT already had to aggregate; the cap, the
#: caller's statement timeout and the primary-key bracket still bound it (OI-201).
RESIDUAL_SQL = text(
    "SELECT a.ref->>'entity_id' AS entity_id,"
    "       a.ref->>'surface' AS surface,"
    "       coalesce(a.ref->>'target_name', e.canonical_name) AS canonical_name"
    "  FROM km.audit_log a"
    "  LEFT JOIN km.entities e ON e.entity_id = (a.ref->>'entity_id')::uuid"
    " WHERE a.action = ANY(:actions)"
    "   AND a.id > :epoch_id"
    "   AND coalesce(a.ref->>'decision_path', '')"
    # OI-1154 D2e: the in-document BAND bind copies resolve's decision (exempt); the over-guard path is NOT listed.
    "       NOT IN ('cross_language_coalesce', 'format_variant_coalesce', 'indoc_claim_subject')"
    # OI-1087 review m7: a dedup bind that matched a FORMAT VARIANT of the prior provisional's
    # alias (ref.dedup_match, entity_dedup.stamp_dedup_match) differs from the name only by a
    # format separator: an expected re-encounter, not a residual.
    "   AND coalesce(a.ref->>'dedup_match', '') <> 'format_variant'"
    "   AND a.ref->>'surface' IS NOT NULL"
    "   AND a.ref->>'entity_id' IS NOT NULL"
    "   AND lower(a.ref->>'surface')"
    "       <> lower(coalesce(a.ref->>'target_name', e.canonical_name, ''))"
    " GROUP BY 1, 2, 3"
    " ORDER BY max(a.id) DESC, 1, 2, 3 LIMIT :limit"
)

#: OI-604 (plan numbered row 2): the ``entity.designator_split`` rows, bracketed the same way, so
#: a bind the repair has already split off is reported as REPAIRED instead of lighting the
#: residual line forever. The split row carries every family surface it moved.
DESIGNATOR_SPLIT_SQL = text(
    "SELECT a.ref->>'entity_id' AS entity_id, a.ref->'families' AS families"
    "  FROM km.audit_log a"
    " WHERE a.action = 'entity.designator_split' AND a.id > :epoch_id"
    " LIMIT :limit"
)

#: Aperture A's denominator, bracketed the same way so numerator and denominator can never be
#: taken over different windows.
BIND_COUNT_SQL = text(
    "SELECT count(*) AS n FROM ("
    "  SELECT 1 FROM km.audit_log a"
    "   WHERE a.action = ANY(:actions) AND a.id > :epoch_id LIMIT :limit"
    ") t"
)

#: Aperture B's substrate: canonical_name + aliases, for entities that HAVE an alias (a
#: collision needs two forms). Live entities only — a merged shell's forms belong to its
#: winner. The pairing is done in Python, by the deployed rule.
FORMS_SQL = text(
    "SELECT entity_id, form FROM ("
    "  SELECT e.entity_id::text AS entity_id, e.canonical_name AS form"
    "    FROM km.entities e"
    "   WHERE e.status <> 'merged'"
    "     AND EXISTS (SELECT 1 FROM km.entity_aliases al WHERE al.entity_id = e.entity_id)"
    "  UNION ALL"
    "  SELECT al.entity_id::text, al.alias AS form"
    "    FROM km.entity_aliases al"
    "    JOIN km.entities e2 ON e2.entity_id = al.entity_id AND e2.status <> 'merged'"
    ") f ORDER BY entity_id, form LIMIT :limit"
)

#: Aperture C. The inner GROUP BY reduces to the (entity, chunk) pairs that actually fan in, so
#: the group LIMIT bounds GROUPS rather than truncating one group's surfaces.
FAN_IN_SQL = text(
    "SELECT a.ref->>'entity_id' AS entity_id,"
    "       a.ref->>'chunk_id' AS chunk_id,"
    "       a.ref->>'surface' AS surface"
    "  FROM km.audit_log a"
    " WHERE a.action = ANY(:actions) AND a.id > :epoch_id"
    "   AND a.ref->>'entity_id' IS NOT NULL"
    "   AND a.ref->>'chunk_id' IS NOT NULL"
    "   AND a.ref->>'surface' IS NOT NULL"
    "   AND (a.ref->>'entity_id', a.ref->>'chunk_id') IN ("
    "     SELECT b.ref->>'entity_id', b.ref->>'chunk_id'"
    "       FROM km.audit_log b"
    "      WHERE b.action = ANY(:actions) AND b.id > :epoch_id"
    "        AND b.ref->>'entity_id' IS NOT NULL AND b.ref->>'chunk_id' IS NOT NULL"
    "      GROUP BY 1, 2 HAVING count(DISTINCT b.ref->>'surface') >= 2"
    "      LIMIT :limit)"
    " LIMIT :row_limit"
)

#: Aperture D's numerators (its denominators come out of COVERAGE_SQL's grouping).
ACTION_COUNT_SQL = text(
    "SELECT a.action AS action, count(*) AS n"
    "  FROM km.audit_log a"
    " WHERE a.id > :epoch_id AND a.action = ANY(:actions)"
    " GROUP BY 1 ORDER BY 1 LIMIT :limit"
)

#: Aperture E, half two: adjudicated ``entity_merge`` items — the ONLY evidence in this module
#: with a human or certified-machine judgement behind it. Counted through a LIMITed subquery so
#: a huge decided queue cannot turn a report into a scan of unbounded cost.
REVIEW_REVERSAL_SQL = text(
    "SELECT count(*) FILTER (WHERE decided) AS decided,"
    "       count(*) FILTER (WHERE reversed) AS reversed"
    "  FROM ("
    "    SELECT (ri.status <> 'open') AS decided,"
    "           (ri.status <> 'open'"
    "            AND coalesce(ri.decision->>'reason', '') = ANY(:reasons)) AS reversed"
    "      FROM km.review_items ri WHERE ri.kind = 'entity_merge' LIMIT :limit"
    "  ) t"
)

#: The epoch row this census writes at deploy.
EPOCH_INSERT_SQL = text(
    "INSERT INTO km.audit_log (actor, action, ref)"
    " VALUES (:actor, :action, CAST(:ref AS jsonb)) RETURNING id, ts"
)

#: Every read above, for the boundedness test.
ALL_SQL = (
    EPOCH_SQL,
    NEWEST_EPOCH_SQL,
    COVERAGE_SQL,
    PRE_EPOCH_SQL,
    RESIDUAL_SQL,
    DESIGNATOR_SPLIT_SQL,
    BIND_COUNT_SQL,
    FORMS_SQL,
    FAN_IN_SQL,
    ACTION_COUNT_SQL,
    REVIEW_REVERSAL_SQL,
)


# ==========================================================================================
# epoch
# ==========================================================================================
class EpochExists(RuntimeError):
    """Raised when a second ``resolver.census_epoch`` row is written without ``supersede``.

    The epoch is the fail line. Moving it is how a real coverage FAIL becomes a green reading
    (see :data:`EPOCH_SQL`), so a second one is a REFUSAL by default and a deliberate,
    reasoned, audit-linked act when it is not.
    """


def read_epoch(conn: Any) -> dict[str, Any] | None:
    """The FIRST ``resolver.census_epoch`` row, or ``None``.

    The epoch is ONE PERSISTED AUDIT ROW, not a derived property of the bind rows themselves.
    Rev 1 of the build plan defined "post-epoch" as "rows carrying the ``guards`` key", which
    made "the key is missing" structurally unfailable — the exact fail-open direction the
    coverage check exists to catch. ``[F2]`` withdrew that; the epoch is written by
    ``km resolver-census --write-epoch`` at deploy and post-epoch means ``id > epoch.id``.

    ``[R1]``: the reader takes ``min(id)``. A superseding epoch is recorded (with its reason
    and the id it supersedes) but does NOT become the bracket — rows written after the first
    epoch stay post-epoch forever.
    """
    row = conn.execute(EPOCH_SQL, {"epoch_action": EPOCH_ACTION}).mappings().first()
    if row is None:
        return None
    return {"id": int(row["id"]), "ts": row["ts"], "ref": row["ref"] or {}}


def read_newest_epoch(conn: Any) -> dict[str, Any] | None:
    """The NEWEST ``resolver.census_epoch`` row, or ``None``. WRITER-ONLY.

    :func:`write_epoch` uses it for ``supersedes_id`` so the supersession chain links row to
    row. Nothing reads it to decide what is post-epoch — that is :func:`read_epoch`, min(id),
    and the whole point of ``[R1]`` is that a later row can never move the fail line.
    """
    row = conn.execute(NEWEST_EPOCH_SQL, {"epoch_action": EPOCH_ACTION}).mappings().first()
    if row is None:
        return None
    return {"id": int(row["id"]), "ts": row["ts"], "ref": row["ref"] or {}}


def write_epoch(
    conn: Any,
    *,
    actor: str,
    commit: str,
    reason: str,
    supersede: bool = False,
    now: _dt.datetime | None = None,
) -> dict:
    """Insert THE census epoch row. An audited act, run once per deploy by the controller.

    Writes exactly one row and nothing else. ``[R1]``: a second epoch is REFUSED
    (:class:`EpochExists`) unless ``supersede=True``, in which case the new row records
    ``supersedes_id`` — and :func:`read_epoch` still brackets on the FIRST row, so the
    supersession is a record of intent, never a way to un-fail a failing coverage read.
    """
    import json

    existing = read_epoch(conn)
    if existing is not None and not supersede:
        raise EpochExists(
            f"a resolver.census_epoch row already exists (audit id {existing['id']},"
            f" commit {existing['ref'].get('commit') or '?'}). Writing a second one does NOT"
            " move the fail line (the reader takes the first); pass --supersede --reason"
            ' "<why>" if you mean to record a new deploy anyway.'
        )
    # …and the row this one DISPLACES is the newest, not the fail-line row (review round-2 F2).
    newest = read_newest_epoch(conn) if existing is not None else None
    ref: dict[str, Any] = {
        "census_version": CENSUS_VERSION,
        "commit": commit,
        "deployed_utc": (now or _dt.datetime.now(_dt.UTC)).isoformat(timespec="seconds"),
        "reason": reason,
        "supersedes_id": newest["id"] if newest is not None else None,
    }
    row = (
        conn.execute(
            EPOCH_INSERT_SQL,
            {"actor": actor, "action": EPOCH_ACTION, "ref": json.dumps(ref)},
        )
        .mappings()
        .one()
    )
    return {"id": int(row["id"]), "ts": row["ts"], "ref": ref}


# ==========================================================================================
# the payload
# ==========================================================================================
#: Interval literal guard, mirroring ``km.health.config``: ``SET LOCAL`` takes no bind
#: parameters, so anything interpolated into it is validated first, at the boundary.
_TIMEOUT_RE = re.compile(r"^\d{1,7}(ms|s|min)?$")


def bound(conn: Any, statement_timeout: str) -> None:
    """Apply the per-read cost bound (OI-201). Refuses anything that is not a bare interval."""
    if not _TIMEOUT_RE.match(statement_timeout):
        raise ValueError(
            f"statement_timeout {statement_timeout!r} is not a bare Postgres interval literal"
        )
    conn.execute(text(f"SET LOCAL statement_timeout = '{statement_timeout}'"))


def _aperture(conn: Any, fn: Any) -> dict[str, Any]:
    """Run one aperture inside a SAVEPOINT, so a failed aperture is a REPORTED state and not a
    dead transaction that takes the other four down with it (the F3 convention promoted to a
    design rule: a surface that reports green for something it could not measure is the silent
    degradation it exists to catch)."""
    try:
        with conn.begin_nested():
            return fn()
    except Exception as exc:  # noqa: BLE001 — the failure IS the reported state
        return {"error": f"{type(exc).__name__}: {str(exc).splitlines()[0]}"[:300]}


def build_payload(
    conn: Any,
    *,
    limit: int = 5000,
    statement_timeout: str = "30s",
    now: _dt.datetime | None = None,
) -> dict[str, Any]:
    """THE census payload — one shape for ``km status``, ``km health``, the CLI and the
    E-final scorecard.

    Read-only: it writes nothing, which is load-bearing. The E-smoke plan's one-snapshot rule
    makes a stray ``km health`` a self-inflicted NO-GO, so the drain-time surface must be
    non-persisting.
    """
    bound(conn, statement_timeout)
    epoch = _aperture(conn, lambda: {"epoch": read_epoch(conn)}).get("epoch")
    epoch_id = int(epoch["id"]) if epoch else 0
    actions = list(BIND_ACTIONS)

    def _coverage() -> dict[str, Any]:
        groups = [
            dict(r)
            for r in conn.execute(
                COVERAGE_SQL, {"epoch_id": epoch_id, "actions": actions, "limit": limit}
            ).mappings()
        ]
        if not epoch:
            # No epoch row ⇒ UNMEASURED (binding A6-5), and that must be true of the PAYLOAD,
            # not only of the health check. Rev 1 of this lane let `epoch_id` fall back to 0
            # and ran the verdict over the WHOLE ledger, so `km resolver-census --json` — the
            # pre-registered E-final comparator — carried "16,651 post-epoch binds, no guards
            # key" one line under "coverage reads UNKNOWN". The only thing kept from the read
            # is the path grouping aperture D needs for its denominators, LABELLED as what it
            # is: a whole-ledger count, not a post-epoch one.
            whole = coverage_verdict(groups)
            return {
                "post_epoch_binds": None,
                "note": "no epoch row — unmeasured",
                "whole_ledger": {
                    "binds_by_path": whole["binds_by_path"],
                    "binds": whole["post_epoch_binds"],
                },
                "truncated": len(groups) >= limit,
                "cap": limit,
            }
        out = coverage_verdict(groups)
        out["truncated"] = len(groups) >= limit
        out["cap"] = limit  # OI-674: the rendered truncation note names the cap
        return out

    def _pre_epoch() -> dict[str, Any]:
        if not epoch:
            return {"rows": 0, "unstamped": 0, "note": "no epoch row — nothing is pre-epoch"}
        rows = [
            dict(r)
            for r in conn.execute(
                PRE_EPOCH_SQL, {"epoch_id": epoch_id, "actions": actions, "limit": limit}
            ).mappings()
        ]
        return {
            "rows": sum(int(r["n"]) for r in rows),
            "unstamped": sum(int(r["n"]) for r in rows if not r["stamped"]),
            "by_path": {str(r["decision_path"]): int(r["n"]) for r in rows if not r["stamped"]},
            "truncated": len(rows) >= limit,
            "cap": limit,
        }

    def _residual() -> dict[str, Any]:
        n_binds = int(
            conn.execute(
                BIND_COUNT_SQL,
                {"actions": ["resolver.bind"], "epoch_id": epoch_id, "limit": limit},
            ).scalar_one()
            or 0
        )
        rows = list(
            conn.execute(
                RESIDUAL_SQL,
                {"actions": ["resolver.bind"], "epoch_id": epoch_id, "limit": limit},
            ).mappings()
        )
        splits = list(
            conn.execute(DESIGNATOR_SPLIT_SQL, {"epoch_id": epoch_id, "limit": limit}).mappings()
        )
        out = residual_census(rows, n_binds, repaired_keys(splits))
        # Session 131 lane FUP: WHICH read hit the cap, and the cap itself, travel in the payload
        # so the rendered line (and the persisted health detail `km status` shows) can say so.
        out["cap"] = limit
        out["rows_read"] = len(rows)
        out["truncated_reads"] = [
            name
            for name, n in (
                ("residual_rows", len(rows)),
                ("bind_count", n_binds),
                ("designator_splits", len(splits)),
            )
            if n >= limit
        ]
        out["truncated"] = bool(out["truncated_reads"])
        # Review round-2 F4: with no epoch row this aperture read the WHOLE ledger (epoch_id 0)
        # and rendered exactly as a post-epoch reading would, one line under
        # "bind guard coverage  UNKNOWN — no epoch row". The bracket it used is part of the
        # reading, so it travels in the PAYLOAD — the scorecard reads JSON, not the report.
        out["whole_ledger"] = epoch is None
        return out

    def _collisions() -> dict[str, Any]:
        forms: dict[str, list[str]] = defaultdict(list)
        rows = list(conn.execute(FORMS_SQL, {"limit": limit}).mappings())
        for row in rows:
            forms[str(row["entity_id"])].append(row["form"])
        hits = collision_hits(forms)
        return {
            "entities_scanned": len(forms),
            "hits": len(hits),
            "by_reason": dict(sorted(Counter(h["reason"] for h in hits).items())),
            "examples": hits[:20],
            "truncated": len(rows) >= limit,
            "cap": limit,
        }

    def _fan_in() -> dict[str, Any]:
        rows = list(
            conn.execute(
                FAN_IN_SQL,
                {
                    "actions": actions,
                    "epoch_id": epoch_id,
                    "limit": limit,
                    "row_limit": limit * 10,
                },
            ).mappings()
        )
        groups = fan_in_groups(rows)
        # OI-674: FAN_IN_SQL has TWO caps — the inner (entity, chunk) pair list (`:limit`) and the
        # row read (`:row_limit` = 10x). The flag used to see the row cap only; a full pair list is
        # a lower bound too. Each fires on its own read count, named like the residual's.
        truncated_reads = [
            name
            for name, hit in (
                ("pairs", len(groups) >= limit),
                ("rows (10x cap)", len(rows) >= limit * 10),
            )
            if hit
        ]
        return {
            "groups": len(groups),
            "entities": len({g["entity_id"] for g in groups}),
            "examples": groups[:20],
            "truncated": bool(truncated_reads),
            "cap": limit,
            "truncated_reads": truncated_reads,
            "whole_ledger": epoch is None,  # review round-2 F4, as for the residual above
        }

    def _vetoes(binds_by_path: Mapping[str, int]) -> dict[str, Any]:
        counts = {
            str(r["action"]): int(r["n"])
            for r in conn.execute(
                ACTION_COUNT_SQL,
                {
                    "epoch_id": epoch_id,
                    "actions": list(VETO_ELIGIBILITY),
                    "limit": limit,
                },
            ).mappings()
        }
        return {"rows": veto_firing_rows(counts, binds_by_path)}

    def _reversals() -> dict[str, Any]:
        ledger = {
            str(r["action"]): int(r["n"])
            for r in conn.execute(
                ACTION_COUNT_SQL,
                {"epoch_id": epoch_id, "actions": list(REVERSAL_ACTIONS), "limit": limit},
            ).mappings()
        }
        review = (
            conn.execute(REVIEW_REVERSAL_SQL, {"reasons": list(REVERSAL_REASONS), "limit": limit})
            .mappings()
            .one()
        )
        decided = int(review["decided"] or 0)
        reversed_n = int(review["reversed"] or 0)
        return {
            "by_action": {a: ledger.get(a, 0) for a in REVERSAL_ACTIONS},
            "entity_merge_decided": decided,
            "entity_merge_reversed": reversed_n,
            "adjudicated_population": decided > 0 or sum(ledger.values()) > 0,
        }

    coverage = _aperture(conn, _coverage)
    binds_by_path = (
        coverage.get("binds_by_path")
        or (coverage.get("whole_ledger") or {}).get("binds_by_path")
        or {}
    )
    payload: dict[str, Any] = {
        "census_version": CENSUS_VERSION,
        "generated_at": (now or _dt.datetime.now(_dt.UTC)).isoformat(timespec="seconds"),
        "limit": limit,
        "epoch": (
            None
            if not epoch
            else {
                "id": epoch["id"],
                "ts": epoch["ts"].isoformat() if hasattr(epoch["ts"], "isoformat") else None,
                **{
                    k: epoch["ref"].get(k)
                    for k in (
                        "census_version",
                        "commit",
                        "deployed_utc",
                        "reason",
                        "supersedes_id",
                    )
                },
            }
        ),
        "bind_actions": list(BIND_ACTIONS),
        "coverage": coverage,
        "pre_epoch": _aperture(conn, _pre_epoch),
        "guard_residual": _aperture(conn, _residual),
        "form_collisions": _aperture(conn, _collisions),
        "fan_in": _aperture(conn, _fan_in),
        "veto_firings": _aperture(conn, lambda: _vetoes(binds_by_path)),
        "reversals": _aperture(conn, _reversals),
        "not_measured": list(NOT_MEASURED),
    }
    return payload


# ==========================================================================================
# rendering — the A6-9 vocabulary, bound
# ==========================================================================================
#: Aperture -> the words it is rendered with. Bound by the build plan (A6-9) and pinned by
#: ``test_no_rendered_line_says_false_merge_outside_not_measured``: none of these is a verdict
#: about a merge being wrong, and saying so in the label is how a candidate list becomes a
#: finding in someone's memory.
LABELS: dict[str, str] = {
    "coverage": "bind guard coverage",
    "guard_residual": "guard residual",
    "form_collisions": "form-collision candidates",
    "fan_in": "fan-in groups",
    "veto_firings": "veto firings / eligible",
    "reversals": "reversals",
}


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.5f}"


#: What an aperture read when there is no epoch row to bracket on. Review round-2 F4: an
#: unlabelled `0 / 16645 binds` beside a coverage row reading `UNKNOWN — no epoch row` is two
#: brackets on one screen, and the reader cannot tell which one produced the number.
WHOLE_LEDGER_PREFIX = "whole ledger — "


def _bracket(aperture: Mapping[str, Any]) -> str:
    return WHOLE_LEDGER_PREFIX if aperture.get("whole_ledger") else ""


#: How the partially-guarded hard-id accept path is SAID, wherever a count is rendered. It is
#: appended to the coverage detail even at OK: "all dispositioned" alone would let the one
#: accepted bind path that never reaches ``pre_accept_veto`` disappear into a green line.
PARTIAL_LABEL = "partial (hard-id: year veto only)"


def partial_binds(coverage: Mapping[str, Any]) -> int:
    """Post-epoch binds stamped :data:`PARTIAL_YEAR_VETO_ONLY`. PURE."""
    return int((coverage.get("by_disposition") or {}).get(PARTIAL_YEAR_VETO_ONLY, 0) or 0)


#: OI-1154: how relate's two in-document binds are SAID wherever a count is rendered.
INDOC_LABEL = "in-document claim subject"
INDOC_OVER_GUARD_LABEL = "in-document over a guard"


def indoc_binds(coverage: Mapping[str, Any], disposition: str) -> int:
    """Post-epoch binds stamped ``disposition`` (:data:`EXEMPT_INDOC_CLAIM_SUBJECT` or :data:`INDOC_OVER_GUARD`).
    PURE."""
    return int((coverage.get("by_disposition") or {}).get(disposition, 0) or 0)


#: OI-674 (session 131 lane FUP section 10): what a capped read of each of the four apertures other
#: than A makes a LOWER BOUND, in the words its line is rendered with. Aperture A has its own note
#: (:func:`residual_truncation_note`). COVERAGE groups are read largest-first (``ORDER BY n DESC``),
#: so a capped read drops the RAREST groups — exactly where a lone unstamped path would sit.
TRUNCATION_SUBJECT: dict[str, str] = {
    "coverage": (
        "only the largest (path, producer, guards) groups were read, so the bind count is a LOWER"
        " BOUND and a rarer offending group can be missing"
    ),
    "pre_epoch": "the pre-epoch row count is a LOWER BOUND",
    "form_collisions": (
        "entities scanned and candidate hits are a LOWER BOUND (the scan stops at the cap in"
        " entity_id order)"
    ),
    "fan_in": "groups and entities are a LOWER BOUND",
}


def truncation_note(aperture: Mapping[str, Any], name: str) -> str:
    """``"; TRUNCATED at the read cap N (reads): <what is a lower bound> — raise …"`` when the
    aperture ``name`` (a :data:`TRUNCATION_SUBJECT` key) hit its read cap, else ``""``.

    OI-674: ``build_payload`` set ``truncated`` on these four apertures and no rendered line said
    it, so a capped read printed exactly like a complete one. PURE; shared by the CLI report, the
    coverage health detail and the residual health detail (which ``km status`` renders). A payload
    written before the ``cap`` key renders ``?`` rather than inventing a number.
    """
    if not aperture.get("truncated"):
        return ""
    cap = aperture.get("cap")
    reads = aperture.get("truncated_reads") or []
    return (
        f"; TRUNCATED at the read cap {cap if cap is not None else '?'}"
        + (f" ({', '.join(str(r) for r in reads)})" if reads else "")
        + f": {TRUNCATION_SUBJECT[name]} — raise [health].census_limit (or --limit) for a"
        " complete one"
    )


def coverage_detail(coverage: Mapping[str, Any]) -> str:
    if "error" in coverage:
        return f"UNREADABLE — {coverage['error']}"
    if coverage.get("post_epoch_binds") is None:
        # Not "0 binds": nothing was measured at all, because nobody has declared when the
        # stamp shipped. Saying anything with a number here is the F5 defect.
        return "UNKNOWN — no epoch row"
    total = int(coverage.get("post_epoch_binds") or 0)
    if not total:
        return "0 post-epoch bind rows — nothing measured"
    partial = partial_binds(coverage)
    partial_note = f"; {PARTIAL_LABEL} {partial}" if partial else ""
    # OI-1154 (RR-OI1154D n9 (i)): the over-guard binds are said even at OK, never folded into "all dispositioned".
    over = indoc_binds(coverage, INDOC_OVER_GUARD)
    if over:
        partial_note += f"; {INDOC_OVER_GUARD_LABEL} {over}"
    missing = coverage.get("missing_guards") or []
    unknown = coverage.get("unknown_paths") or []
    disagreeing = coverage.get("disagreeing_paths") or []
    if not (missing or unknown or disagreeing):
        dispositions = ", ".join(
            f"{k}={v}" for k, v in (coverage.get("by_disposition") or {}).items()
        )
        return (
            f"{total} post-epoch binds, all dispositioned ({dispositions}){partial_note}"
            + truncation_note(coverage, "coverage")
        )
    parts: list[str] = []
    for label, rows in (
        ("no guards key", missing),
        ("unknown path", unknown),
        ("stamp disagrees with the table", disagreeing),
    ):
        if rows:
            named = ", ".join(
                f"{r['decision_path'] or '<none>'}/{r['producer']}×{r['n']}" for r in rows[:5]
            )
            parts.append(f"{label}: {named}")
    return (
        f"{total} post-epoch binds — "
        + "; ".join(parts)
        + partial_note
        + truncation_note(coverage, "coverage")
    )


#: R-130-11 (OI-637): the rendered name of the MIP-g subclass of the residual — the owner's words.
#: "Number" is the owner's word; the predicate is a designator-SHAPED token
#: (``decide._mop_designator_token``: digit-bearing, a roman numeral, a Han numeral), so a parent
#: such as ``H2O Plant`` or ``MiG-29`` also qualifies.
OUTSIDE_REPAIR_RULE_LABEL = "outside the repair rule (parent carries a number)"


def outside_repair_rule_note(residual: Mapping[str, Any]) -> str:
    """``"; of the H residual, outside the repair rule (parent carries a number) N across M
    entities"`` or ``""`` — for a zero count AND for a payload written before R-130-11 (no key),
    which must render as it always did rather than invent a 0. N is a SUBSET of H (the total is
    unchanged). PURE; shared by the CLI report and the ``resolution.guard_residual`` health
    detail (so ``km status``, which renders the persisted detail, shows the same words)."""
    n = residual.get("outside_repair_rule")
    if not n:
        return ""
    ents = residual.get("outside_repair_rule_entities")
    return f"; of the {residual.get('hits', 0)} residual, {OUTSIDE_REPAIR_RULE_LABEL} {n}" + (
        f" across {ents} entities" if ents is not None else ""
    )


def residual_truncation_note(residual: Mapping[str, Any]) -> str:
    """``"; TRUNCATED at the read cap N (reads): …"`` when aperture A hit its read cap, else ``""``.

    Session 131 lane FUP (A5 REPORT §5(v)): the payload carried ``truncated`` but no rendered
    line said it, so a capped reading printed exactly like a complete one. PURE; shared by the
    CLI report and the ``resolution.guard_residual`` health detail (which ``km status`` renders).
    A payload written before the ``cap`` key renders ``?`` rather than inventing a number.
    """
    if not residual.get("truncated"):
        return ""
    cap = residual.get("cap")
    reads = residual.get("truncated_reads") or []
    return (
        f"; TRUNCATED at the read cap {cap if cap is not None else '?'}"
        + (f" ({', '.join(str(r) for r in reads)})" if reads else "")
        + ": hits are a LOWER BOUND over the newest distinct bind triples and the rate is not a"
        " reading — raise [health].census_limit (or --limit) for a complete one"
    )


def render_lines(payload: Mapping[str, Any]) -> list[str]:
    """The ``km resolver-census`` human report. Pure."""
    lines = [
        f"Resolver census — {payload.get('census_version')}"
        f"  (generated {payload.get('generated_at')})"
    ]
    epoch = payload.get("epoch")
    if epoch:
        lines.append(
            f"  epoch            audit id {epoch['id']} · commit {epoch.get('commit') or '?'}"
            f" · {epoch.get('deployed_utc') or '?'}"
        )
    else:
        lines.append(
            "  epoch            NONE — no resolver.census_epoch row; coverage reads UNKNOWN"
            " (`km resolver-census --write-epoch` writes it at deploy)"
        )
    coverage = payload.get("coverage") or {}
    lines.append(f"  {LABELS['coverage']:<28} {coverage_detail(coverage)}")
    partial = partial_binds(coverage)
    if partial:
        lines.append(
            f"  {PARTIAL_LABEL:<28} {partial} accepted bind(s) — the hard-id arm asks"
            " that both names are one standard's number, applies the year veto, then binds WITHOUT reaching pre_accept_veto"
            " (no designator veto, no part-no veto, no section-label divert)"
        )
    indoc = indoc_binds(coverage, EXEMPT_INDOC_CLAIM_SUBJECT)
    if indoc:
        lines.append(
            f"  {INDOC_LABEL:<28} {indoc} bind(s) — relate bound a relation end to the one entity its own document's"
            " claims name for that key, after decide reached a BAND outcome (no guard spoke); a copy of resolve's"
            " decision, exempt from the guard residual"
        )

    pre = payload.get("pre_epoch") or {}
    if pre.get("rows"):
        lines.append(
            f"  {'pre-epoch bind rows':<28} {pre['rows']} ({pre.get('unstamped', 0)} unstamped)"
            " — counted separately, never a pass and never a failure"
            + truncation_note(pre, "pre_epoch")
        )

    residual = payload.get("guard_residual") or {}
    if "error" in residual:
        lines.append(f"  {LABELS['guard_residual']:<28} UNREADABLE — {residual['error']}")
    else:
        by_reason = ", ".join(f"{k}={v}" for k, v in (residual.get("by_reason") or {}).items())
        lines.append(
            f"  {LABELS['guard_residual']:<28} {_bracket(residual)}{residual.get('hits', 0)} /"
            f" {residual.get('binds', 0)} binds = {_pct(residual.get('rate'))}"
            + (f" ({by_reason})" if by_reason else "")
            + f" across {residual.get('entities', 0)} entities"
            + (
                f"; {residual['repaired']} member binds already split off (repaired)"
                if residual.get("repaired")
                else ""
            )
            + outside_repair_rule_note(residual)
            + residual_truncation_note(residual)
        )

    coll = payload.get("form_collisions") or {}
    if "error" in coll:
        lines.append(f"  {LABELS['form_collisions']:<28} UNREADABLE — {coll['error']}")
    else:
        lines.append(
            f"  {LABELS['form_collisions']:<28} {coll.get('hits', 0)} entities of"
            f" {coll.get('entities_scanned', 0)} scanned — CANDIDATES for a human, precision"
            " unmeasured" + truncation_note(coll, "form_collisions")
        )
        for hit in (coll.get("examples") or [])[:5]:
            lines.append(f"      {hit['reason']:<26} {hit['left']!r} / {hit['right']!r}")

    fan = payload.get("fan_in") or {}
    if "error" in fan:
        lines.append(f"  {LABELS['fan_in']:<28} UNREADABLE — {fan['error']}")
    else:
        lines.append(
            f"  {LABELS['fan_in']:<28} {_bracket(fan)}{fan.get('groups', 0)} groups over"
            f" {fan.get('entities', 0)} entities — a detector, never a guard"
            + truncation_note(fan, "fan_in")
        )

    vetoes = payload.get("veto_firings") or {}
    if "error" in vetoes:
        lines.append(f"  {LABELS['veto_firings']:<28} UNREADABLE — {vetoes['error']}")
    else:
        whole_ledger = "whole_ledger" in coverage
        lines.append(
            f"  {LABELS['veto_firings']:<28} (denominators are LOWER BOUNDS"
            + (
                "; NO epoch row — these are whole-ledger counts, not post-epoch ones)"
                if whole_ledger
                else ")"
            )
        )
        for row in vetoes.get("rows") or []:
            flag = "  ← INERT" if row["inert"] else ""
            if row.get("denominator_incomplete"):
                flag = "  ← denominator INCOMPLETE (unstamped pre-epoch binds)"
            lines.append(
                f"      {row['action']:<32} {row['firings']} / {row['eligible_binds']}"
                f" eligible{flag}"
            )
        # OI-1154 (RR-OI1154D n9 (iii)): beside the veto lines, because with the override on a veto / divert row AND
        # an over-guard bind are written for the same key — the veto above did not prevent these binds.
        over = indoc_binds(coverage, INDOC_OVER_GUARD)
        if over:
            lines.append(
                f"      {INDOC_OVER_GUARD_LABEL:<32} {over} bind(s) made OVER a recorded guard verdict"
                " ([relate].indoc_bind_over_guard): the veto / divert rows above did NOT prevent these binds; in"
                " the residual's view"
            )

    rev = payload.get("reversals") or {}
    if "error" in rev:
        lines.append(f"  {LABELS['reversals']:<28} UNREADABLE — {rev['error']}")
    elif not rev.get("adjudicated_population"):
        lines.append(
            f"  {LABELS['reversals']:<28} UNKNOWN — no adjudicated population, nothing to measure"
        )
    else:
        by_action = ", ".join(f"{k}={v}" for k, v in (rev.get("by_action") or {}).items())
        lines.append(
            f"  {LABELS['reversals']:<28} {by_action};"
            f" entity_merge {rev.get('entity_merge_reversed', 0)} refused of"
            f" {rev.get('entity_merge_decided', 0)} decided"
        )

    lines.append("  NOT measured by any aperture above:")
    for item in payload.get("not_measured") or NOT_MEASURED:
        lines.append(f"      · {item}")
    return lines


def snapshot_status_lines(payload: Mapping[str, Any] | None) -> list[tuple[str, str, str]]:
    """``(status, label, detail)`` rows for ``km status``'s ``Health:`` block, read out of the
    newest PERSISTED snapshot's resolution checks (build plan binding A6-3, ``[F7]``).

    ``km status`` executes NOTHING here. The live census line it replaces cost three sequential
    scans and 15,082 buffer hits per invocation, contradicting the 0026/0038 header contract
    that this reader runs "at campaign/report cadence, not per request".
    """
    checks = {
        str(c.get("check_id")): c
        for c in ((payload or {}).get("checks") or [])
        if isinstance(c, Mapping)
    }
    rows: list[tuple[str, str, str]] = []
    for check_id, label in (
        ("resolution.bind_guard_coverage", LABELS["coverage"]),
        ("resolution.guard_residual", LABELS["guard_residual"]),
        ("resolution.merge_reversals", LABELS["reversals"]),
    ):
        check = checks.get(check_id)
        if check is None:
            continue
        rows.append((str(check.get("status") or "UNKNOWN"), label, str(check.get("detail") or "")))
    if not rows and payload is not None:
        # A snapshot EXISTS but predates this deploy (the window between the restart and the
        # first `km health`). Rendering nothing there is the OI-29 anti-pattern — the class is
        # simply invisible on this surface — so say UNKNOWN and name the command, which is what
        # binding A6-3 asks for when there is no snapshot at all.
        rows.append(
            (
                "UNKNOWN",
                LABELS["coverage"],
                "not in the newest snapshot (it predates the census) — run `km health`",
            )
        )
    return rows
