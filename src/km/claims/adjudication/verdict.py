"""Verdict vocabulary + the decision-stream line schema (Package 4 Task 0, plan §2.1).

REAL here, because BOTH implementer lanes are written against them:

* the action/tier/floor vocabulary,
* :class:`DecisionRecord` — the incremental JSONL line the plane writes (plan §5.7) and
  the calibration scorer reads (plan §4.3). One schema, one parser, no drift,
* :func:`confident_action` — the single definition of "confident", which the calibration
  gate's pre-registered rules (plan §4.1) and the plane's own write path must agree on.

INTERFACE PIN: :func:`decide` (the Tier 0-5 pipeline, plan §5.1) is Lane B's.

**Why "confident" lives here and not in the scorer.** Plan §4.1 rule 4: a verdict that
flips across replicates is NOT confident — it scores as abstain. GDN/FP8 replicate noise
was measured at 4.7% per run, larger than the entire 2% margin the gate certifies, so a
cross-replicate flip can never be allowed to satisfy an agreement rule by luck. If the
scorer and the write path each spelled that rule themselves they would eventually
disagree, and the gate would certify a plane that behaves differently.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from km.claims.translit import romanised_name

ACTION_MERGE = "merge"
ACTION_REJECT = "reject"
ACTION_ABSTAIN = "abstain"
ACTIONS: frozenset[str] = frozenset({ACTION_MERGE, ACTION_REJECT, ACTION_ABSTAIN})

# Tiers (plan §5.1). Recorded per decision so the scorecard can report a per-tier matrix.
TIER_BLOCKED = "tier0_blocked"
TIER_DETERMINISTIC = "tier1_deterministic"
TIER_LLM = "tier2_llm"
TIER_FLOORED = "tier3_floored"
TIER_RECONCILED = "tier4_reconciled"
TIER_RESIDUE = "tier5_residue"

# Tier-3 reject-side floors (plan §5.1). An LLM reject carrying any of these is overridden
# to ABSTAIN, and the override is a FIRST-CLASS report field (the OI-173 disclosure shape)
# — an abstain-by-override is not the same event as an abstain, and the scorecard must be
# able to tell them apart without parsing prose.
FLOOR_NAME_EQUAL = "F1_name_equal"
FLOOR_IDENTIFIER_OVERLAP = "F2_identifier_overlap"
FLOOR_ALIAS_INTERSECTION = "F3_alias_intersection"
#: Path-based carve-out, independent of features (plan §5.4): name-equal homonyms are
#: exactly where a wrong reject permanently buries a true twin, and a keep-split close has
#: no recall channel other than re-draw (AD-3).
FLOOR_HOMONYM_DIVERT = "F4_homonym_divert"
FLOORS: frozenset[str] = frozenset(
    {FLOOR_NAME_EQUAL, FLOOR_IDENTIFIER_OVERLAP, FLOOR_ALIAS_INTERSECTION, FLOOR_HOMONYM_DIVERT}
)

#: A MERGE-side floor: ``(features, left_name, right_name) -> label | None``. Pure, like
#: every other input to :func:`decide`. Production passes NONE of these (D-IMPL-191: the
#: seam is dark by default); the candidate loop's experimental floor implementations live
#: in ``eval/tools/candidate_floors.py`` and are promoted into ``src`` only after a
#: certification, as a separate reviewed change.
MergeFloor = Callable[[Any, str, str], "str | None"]

#: Merge-floor labels live in their OWN namespace (``M<n>_<name>``) so a stream reader can
#: tell an experimental merge demotion from one of the four ratified reject floors without
#: a lookup table, and so :class:`DecisionRecord`'s validation stays strict on the reject
#: side. The eval-side registry owns the names after the prefix (the spec's example is
#: ``M1_token_subset:year,number,version_word``).
MERGE_FLOOR_LABEL_RE = re.compile(r"^M[0-9]+_\S{1,120}$")


#: RESERVED demotion label (D-IMPL-191, F3 ``distinction_field``): a merge the model itself
#: said would destroy a named distinction. It lives in the merge-floor NAMESPACE so the
#: stream and the scorecard need no second vocabulary, but it is NOT a registry floor —
#: nothing in ``eval/tools``' floor registry may claim ``M4``/``M5`` (``M5_verifier_nonconfirm``
#: is the F4 verifier lane's reserved twin).
DEMOTE_NAMED_DISTINCTION = "M4_named_distinction"

#: Answers to the ``distinction`` field that mean "there is none". Compared after
#: ``strip().casefold()``, and the Russian ``нет`` is here because the plane is bilingual and
#: the model answers in the pair's language often enough for an EN-only list to demote every
#: RU pair it saw.
NO_DISTINCTION_ANSWERS: frozenset[str] = frozenset({"", "none", "нет"})


def is_merge_floor_label(label: str) -> bool:
    """True for a well-formed merge-floor label (``M1_...``). See :data:`MergeFloor`."""
    return bool(MERGE_FLOOR_LABEL_RE.match(label or ""))


# Orientation (plan §5.3) — recorded so audit readers see which PHYSICAL merge happened,
# not just the direction the item was filed in.
ORIENTATION_AS_FILED = "as_filed"
ORIENTATION_SWAPPED = "swapped"


@dataclass(frozen=True)
class ReplicateVerdict:
    """One replicate's raw model verdict, before reconciliation."""

    action: str
    confidence: float | None = None
    why: str = ""
    #: True when the model gave nothing usable for this item and it took the ABSTAIN
    #: fallback (plan §5.2 — v1's asymmetric accept/defer fallback does not fit a
    #: two-sided verdict; abstain is safe on both sides).
    fallback: bool = False
    #: DECLARED extra reply fields kept off the verdict itself (D-IMPL-191, F3
    #: ``distinction_field``): a schema-variant candidate asks the model for one more
    #: key — e.g. ``distinction`` — and the raw answer is journaled here rather than
    #: being folded into ``why``, so a pure replay can re-derive a demotion from the
    #: stream. Empty for every production caller; see
    #: :func:`km.claims.adjudication.packs.replicate_from_row`.
    extras: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Verdict:
    """The reconciled verdict for one pair."""

    action: str
    confidence: float | None = None
    tier: str = TIER_LLM
    #: Non-empty when a Tier-3 floor overrode the model. One of :data:`FLOORS`.
    override: str = ""
    #: True when the replicates disagreed on action. Such a verdict is NEVER confident.
    replicate_flip: bool = False
    orientation: str = ORIENTATION_AS_FILED
    why: str = ""


@dataclass
class DecisionRecord:
    """ONE line of the incremental decision JSONL (plan §5.7).

    v1 assembled its report in memory, so a crash at 44k items lost the whole run. v2
    flushes one line per decision per batch; the summary is regenerated from the file and
    resume reads it as a cursor.

    ``pair_key`` is the CONTENT key (plan §3.4) — the only field that survives a DB reset.
    ``item_id`` is informational and explicitly non-durable.
    """

    item_id: str
    action: str
    pair_key: str = ""
    campaign_id: str = ""
    stratum: str = ""
    #: ``ref.producer`` — Package 3's trip-wire counts key on ``'unfiled_sampler'``
    #: straight from this stream (plan §14 AM-1(b)).
    producer: str = ""
    confidence: float | None = None
    tier: str = TIER_LLM
    override: str = ""
    replicate_flip: bool = False
    orientation: str = ORIENTATION_AS_FILED
    combined_claims: int = 0
    replicates: list[ReplicateVerdict] = field(default_factory=list)
    why: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"action must be one of {sorted(ACTIONS)} (got {self.action!r})")
        if (
            self.override
            and self.override not in FLOORS
            and not is_merge_floor_label(self.override)
        ):
            raise ValueError(
                f"override must be one of {sorted(FLOORS)} or a merge-floor label "
                f"(M<n>_<name>) (got {self.override!r})"
            )
        self.replicates = [
            r if isinstance(r, ReplicateVerdict) else ReplicateVerdict(**r) for r in self.replicates
        ]

    def to_json(self) -> str:
        data = asdict(self)
        for rep in data.get("replicates", ()):
            # An EMPTY ``extras`` is omitted so a line written by the production plane is
            # byte-identical to one written before the F3 seam existed — the streams are
            # diffed against each other, and a new always-``{}`` key would make every
            # historical comparison noisy for a field nothing set.
            if isinstance(rep, dict) and not rep.get("extras"):
                rep.pop("extras", None)
        return json.dumps(data, ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, line: str) -> DecisionRecord:
        data = json.loads(line)
        if not isinstance(data, dict):
            raise ValueError(f"decision line is not an object: {line[:120]!r}")
        known = {f for f in cls.__dataclass_fields__}
        unknown = {k: v for k, v in data.items() if k not in known}
        kwargs = {k: v for k, v in data.items() if k in known}
        rec = cls(**kwargs)
        # Forward compatibility: a newer writer's fields are PRESERVED in ``extra`` rather
        # than dropped, so an older scorer never silently discards disclosure fields.
        if unknown:
            rec.extra = {**unknown, **rec.extra}
        return rec


def read_decisions(path: Any) -> list[DecisionRecord]:
    """Parse a decision JSONL file. Blank lines are skipped; a bad line raises loudly."""
    import pathlib

    from km.common.jsonl import jsonl_lines  # "\n" alone ends a row (D-2665)

    out: list[DecisionRecord] = []
    for i, line in enumerate(jsonl_lines(pathlib.Path(path).read_text(encoding="utf-8")), 1):
        if not line.strip():
            continue
        try:
            out.append(DecisionRecord.from_json(line))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{path}:{i}: unparsable decision line — {exc}") from exc
    return out


def confident_action(
    rec: DecisionRecord | Verdict,
    *,
    merge_threshold: float,
    reject_threshold: float,
) -> str | None:
    """The ONE definition of a confident verdict (plan §4.1 rule 4).

    Returns ``'merge'``/``'reject'`` when the decision is confident, else ``None``
    (= abstain for scoring purposes). A cross-replicate flip is never confident, an
    abstain is never confident, and a floor-overridden reject is already an abstain.
    """
    if rec.replicate_flip:
        return None
    if rec.action == ACTION_MERGE:
        return (
            ACTION_MERGE
            if rec.confidence is not None and rec.confidence >= merge_threshold
            else None
        )
    if rec.action == ACTION_REJECT:
        if rec.override:
            return None
        return (
            ACTION_REJECT
            if rec.confidence is not None and rec.confidence >= reject_threshold
            else None
        )
    return None


# ---------------------------------------------------------------------------
# the Tier 0-5 pipeline (plan §5.1)
# ---------------------------------------------------------------------------
#: Mirrors ``km.toml [adjudication]``. Defaults live here so a pure caller (the offline
#: calibration scorer, the canary harness, a unit test) can decide without a config file;
#: every production caller passes the loaded config explicitly.
#: 0.85 -> 0.90 per D-IMPL-197 (a)(3): in cert-1 every confident merge that landed in
#: the 0.85-0.89 band was FALSE (3/3 post-floor, 3/4 pre-floor).
DEFAULT_MERGE_THRESHOLD = 0.90
#: STRICTER than the merge threshold on purpose: a wrong merge is reversible, a wrong
#: reject buries a true twin and has NO recall channel other than a re-draw (AD-3).
DEFAULT_REJECT_THRESHOLD = 0.90
DEFAULT_RESIDUE_MAX_COMBINED_CLAIMS = 10

#: The producer stratum whose confident rejects are carved out by PATH, independent of any
#: feature (plan §5.4). These pairs are name-equal homonyms by construction — exactly where
#: a wrong reject is unrecoverable.
HOMONYM_DIVERT_PATH = "homonym_divert"


def reconcile(replicate_verdicts) -> tuple[str, float | None, bool]:
    """Fold N replicates into ``(action, worst_confidence, flipped)`` (plan §4.2).

    Any disagreement on ACTION is a flip and yields abstain: GDN/FP8 replicate noise was
    measured at 4.7% per run, larger than the whole 2% margin the calibration gate
    certifies, so a flip must never average out into a confident verdict. The surviving
    confidence is the WORST replicate's — "worst replicate governs" is the reading applied
    to every single-replicate number this plane ever quotes.
    """
    reps = list(replicate_verdicts or [])
    if not reps:
        return ACTION_ABSTAIN, None, False
    actions = {r.action for r in reps}
    confidences = [r.confidence for r in reps if r.confidence is not None]
    worst = min(confidences) if confidences else None
    if len(actions) > 1:
        return ACTION_ABSTAIN, worst, True
    return next(iter(actions)), worst, False


def _identity_identifiers(f: Any) -> tuple[str, ...]:
    """The overlap keys Tier 1 may found identity on (OI-230).

    Reads ``features.identifier_identity`` — the raw overlap minus values that are a
    proper prefix of a side's own name. ``decide`` is typed against a duck-typed feature
    block, so an older/stand-in object without the attribute degrades to the raw overlap
    rather than raising; every in-tree producer is :func:`features.pair_features`.
    """
    identity = getattr(f, "identifier_identity", None)
    if identity is None:
        return tuple(f.identifier_overlap or ())
    return tuple(identity)


#: Production merge-side guards (D-IMPL-197 (a)(1)/(2)) — deterministic, model-free, and
#: NOT registry floors: they ride the same ``M<n>_`` override namespace so the disclosure
#: counts attribute them, which is why ``candidate_floors.RESERVED_LABEL_PREFIXES`` refuses
#: to resolve them as a candidate's declared floor.
M8_FRAGMENT_NAME = "M8_fragment_name"
M9_IDENTIFIER_ONLY_DESCRIPTIVE = "M9_identifier_only_descriptive"
#: OI-604 / R-122-18 / R-126-5 (plan numbered row 3): the pair's canonical names are a numbered
#: member and its unnumbered parent, in EITHER direction (``features.member_of_parent``).
M10_MEMBER_OF_PARENT = "M10_member_of_parent"


def merge_guard(f: Any) -> str:
    """The first applicable production merge guard's label, or ``""`` (D-IMPL-197 (a)).

    Both guards close a cert-1 false-merge class and both are computed from the
    deterministic feature block alone — no model, no config, no prompt (D-IMPL-191's
    companion rule: a zero-tolerance rule names the NON-MODEL mechanism that enforces it).

    * ``M8_fragment_name`` — a side's canonical name ends on a bare function word, i.e. it
      is a TRUNCATED mention (cert-1 nonsignal FM #4, ``'Pervy`j zapusk rakety` s '``).
      Merging onto a truncation destroys the very designator the truncation dropped.
    * ``M9_identifier_only_descriptive`` — a 0-claim side with no name equality and no
      shared alias is folded on a shared identifier ALONE (cert-1 FM #7: ``ACM-R5`` onto
      the 0-claim phrase ``zmeepodobny`j robot``).

    M9 keys on the RAW ``identifier_overlap``, not on the truncation-screened
    ``identifier_identity``. "Identifier-only match" (D-IMPL-197 (a)(2)) is the shape being
    refused, and a TRUNCATED-stem overlap is weaker evidence than a verified one, not
    stronger: screening it out would have let the very shape that motivated the guard —
    a 0-claim descriptive phrase sharing only a truncated part_no — merge through Tier 2
    unguarded. Split over merge (invariant 4).

    THE M9 TRADE, stated: on the CANDIDATE plane, where the
    ``M3_zero_claim_side_no_identity`` floor is declared alongside it, the rule becomes
    "a 0-claim side needs a NAME or ALIAS match to merge". A fresh provisional that
    legitimately carries the same ISO/CAS id and nothing else therefore abstains to a human
    instead of merging. That is rare by construction — the hard identifier kinds bind at
    resolve time, before a pair ever reaches this plane — and it is the direction invariant
    4 requires (a wrong merge is the expensive error).

    PRODUCTION HAS NO M3: ``campaign.py`` forwards ``merge_floors=None``, so a 0-claim side
    with NO identifier at all is NOT guarded here — that case is M3's territory and is
    candidate-only. M9 covers exactly the identifier-carrying half of it in production.

    M9 is NOT redundant with the surface-only ``part_no`` harvest: extractor-supplied
    ``entities[].identifiers`` (``resolve.py:1592-1633``) bypass the regex harvest entirely
    and reach the registry as-is.

    * ``M10_member_of_parent`` (OI-604, R-122-18, R-126-5; OI-654) — some form pair (canonical +
      aliases of each side; the canonical names alone until OI-654) differs by
      ONE inserted designator run, either direction ("Unit 2" vs "Unit"): a numbered member
      bound into its unnumbered parent IS a false merge by ruling, so the plane must neither
      undo the designator split nor accept one of the open member/parent hazard items.
      Refuse-only and monotone: it turns a machine MERGE into a floored abstain, never adds a
      merge, so the rule-1c false-merge bound the certificate rests on stays conservative.
      Checked LAST, so M8/M9 keep their attribution.

    Duck-typed on ``f`` like the rest of this module: an older/stand-in feature block
    without the new attributes simply never fires a guard.
    """
    if getattr(f, "fragment_name", ()):
        return M8_FRAGMENT_NAME
    if (
        getattr(f, "descriptive_side", ())
        and f.identifier_overlap
        and not f.name_equal
        and not f.alias_intersection
    ):
        return M9_IDENTIFIER_ONLY_DESCRIPTIVE
    if getattr(f, "member_of_parent", False):
        return M10_MEMBER_OF_PARENT
    return ""


def _tier1_eligible(f: Any) -> bool:
    """Deterministic-equality admission (plan §5.1 Tier 1) — ADMITS, never decides.

    A surname-ending-only match is deliberately NOT equality (Package 2 MF-3): it is a
    blocking-probe broadening, and ``features.name_equal`` already excludes it.

    A shared identifier that is only a TRUNCATED STEM of either side's own name is not
    equality either (OI-230): ``RSASSA-PKCS1-v1.5`` and ``RSASSA-PKCS1-V1_5-SIGN`` are
    different primitives that collided on a ``part_no`` extraction dropped the version
    off. Such a pair falls through to the LLM tier — where its own evidence must argue
    the merge, the §5.3 double-provisional downgrade applies, and the Tier-3 F2 floor
    still forbids a machine reject-close.
    """
    identity = bool(f.name_equal) or bool(_identity_identifiers(f))
    return identity and f.same_class and f.type_compatible


def _reject_floor(f: Any, decision_path: str | None) -> str:
    """The Tier-3 floor that overrides an LLM reject to abstain, or ``""`` (plan §5.1).

    Checked in a FIXED order so the reported override is stable across runs; the floors
    are not mutually exclusive and a shifting label would make the disclosure counts
    (OI-173's whole point) incomparable week to week.
    """
    if (decision_path or "") == HOMONYM_DIVERT_PATH:
        return FLOOR_HOMONYM_DIVERT
    if f.name_equal:
        return FLOOR_NAME_EQUAL
    if f.identifier_overlap:
        return FLOOR_IDENTIFIER_OVERLAP
    if f.alias_intersection:
        return FLOOR_ALIAS_INTERSECTION
    return ""


def _side_name(pack: Any, attr: str) -> str:
    """The name of ``pack.<attr>`` as the rules compare it (``SideFacts.compared_name``, OI-1395) or ``""`` — ``pack``
    is optional in :func:`decide`.

    The offline scorer and the canary harness decide from features + replicates with no
    pack behind them; a floor then simply sees two empty names and should return ``None``.
    """
    facts = getattr(getattr(pack, attr, None), "facts", None)
    return romanised_name(str(getattr(facts, "canonical_name", "") or ""))


def _merge_floor(merge_floors: Sequence[MergeFloor] | None, f: Any, pack: Any) -> str:
    """First non-``None`` merge-floor label, in the order the caller declared, or ``""``.

    Order is the caller's and is NOT sorted: as with :func:`_reject_floor`, the floors are
    not mutually exclusive and a shifting label would make the disclosure counts
    incomparable between candidates.
    """
    if not merge_floors:
        return ""
    left, right = _side_name(pack, "left"), _side_name(pack, "right")
    for floor in merge_floors:
        label = floor(f, left, right)
        if label:
            if not is_merge_floor_label(label):
                # Loud, not silent: a malformed label would otherwise ride into a
                # DecisionRecord and blow up at write time, one batch later.
                raise ValueError(
                    f"merge floor {getattr(floor, '__name__', floor)!r} returned a malformed "
                    f"label {label!r}; expected M<n>_<name>"
                )
            return label
    return ""


def names_a_distinction(replicate_verdicts: Any) -> bool:
    """True when ANY replicate answered the F3 ``distinction`` field with a real answer.

    Asymmetric on purpose, like every other rule on this plane: naming a distinction is
    evidence that a merge would destroy one, and the other replicate's silence is not
    evidence against it. A replicate with no ``extras`` at all (every production one)
    contributes nothing.
    """
    for r in replicate_verdicts or ():
        extras = getattr(r, "extras", None) or {}
        answer = str(extras.get("distinction") or "").strip().casefold()
        if answer and answer not in NO_DISTINCTION_ANSWERS:
            return True
    return False


def orient(f: Any, *, left_created_at: Any = None, right_created_at: Any = None) -> str:
    """Which physical merge a confident merge means (plan §5.3, MJ-2 — 53.1% of the queue).

    * exactly one side live-active ⇒ the ACTIVE side is the winner, whichever way the
      producer filed the pair. ``merge_entities`` folds RIGHT into LEFT, so consolidating
      onto a provisional winner would build on an entity nothing has confirmed exists;
    * both provisional ⇒ the claim-richer side wins, ties broken by the EARLIER
      ``created_at`` (a stable, content-independent rule — not row order);
    * both active ⇒ keep the ref's orientation.
    """
    if f.left_active != f.right_active:
        return ORIENTATION_AS_FILED if f.left_active else ORIENTATION_SWAPPED
    if f.both_provisional:
        if f.right_claims != f.left_claims:
            return ORIENTATION_SWAPPED if f.right_claims > f.left_claims else ORIENTATION_AS_FILED
        if left_created_at is not None and right_created_at is not None:
            return (
                ORIENTATION_SWAPPED
                if right_created_at < left_created_at
                else (ORIENTATION_AS_FILED)
            )
    return ORIENTATION_AS_FILED


def decide(
    pack: Any,
    features: Any,
    replicate_verdicts: Any,
    *,
    merge_threshold: float = DEFAULT_MERGE_THRESHOLD,
    reject_threshold: float = DEFAULT_REJECT_THRESHOLD,
    residue_max_combined_claims: int = DEFAULT_RESIDUE_MAX_COMBINED_CLAIMS,
    decision_path: str | None = None,
    left_created_at: Any = None,
    right_created_at: Any = None,
    merge_floors: Sequence[MergeFloor] | None = None,
    distinction_demote: bool = False,
) -> Verdict:
    """The Tier 0-5 pipeline (plan §5.1). Pure: no I/O, no model call, no config read.

    ``pack`` is optional — the canary harness and the offline scorer decide from features
    plus replicates alone, with no live item behind them — and is used only to recover the
    producer's ``decision_path`` when the caller did not pass one, and the two canonical
    names a :data:`MergeFloor` is handed.

    ``merge_floors`` is the MERGE-side mirror of :func:`_reject_floor` (D-IMPL-191): each
    callable sees ``(features, left_name, right_name)`` and returns a label or ``None``; a
    label on a would-be confident MERGE demotes it to a Tier-3 floored abstain carrying
    that label in :attr:`Verdict.override`, exactly as a floored reject discloses. It is
    DARK BY DEFAULT — ``None``/empty is byte-identical to the pipeline without it — and it
    acts on the RECONCILED verdict (after :func:`reconcile`), where the reject floors act:
    a floor is a policy brake on what the plane would CLOSE on, not a vote in the
    replicate fold, and a flipped pair has already abstained before any floor is reached.

    ``distinction_demote`` is the F3 ``distinction_field`` candidate seam (D-IMPL-191),
    DARK BY DEFAULT: when ``True``, a merge whose replicates NAMED a distinction (the
    ``distinction`` extra, see :func:`names_a_distinction`) is demoted to an abstain
    labelled :data:`DEMOTE_NAMED_DISTINCTION` through the SAME Tier-3/Tier-5 routing a
    fired merge floor takes. It never converts a merge into a reject: a wrong reject
    buries a true twin with no recall channel (AD-3), so the brake only ever removes a
    close. :data:`DEMOTE_NAMED_DISTINCTION` (``M4_named_distinction``) and
    ``M5_verifier_nonconfirm`` are RESERVED demotion labels in the merge-floor namespace,
    not registry floors — no candidate floor may take those numbers.
    """
    f = features
    path = decision_path if decision_path is not None else getattr(pack, "decision_path", None)

    # ---- Tier 0: hard blocks. No model verdict can talk the pipeline past these. ----
    if f.self_pair:
        return Verdict(
            action=ACTION_ABSTAIN,
            tier=TIER_BLOCKED,
            why="self-merge: both sides are the same entity",
        )
    if not (f.left_live and f.right_live):
        # A merged/retired side cannot be folded (``merge_entities`` raises "must be live"),
        # and judging it would spend a model call on a pair that no longer exists. The
        # merged_into chase belongs at APPLY time, on live rows under lock (§6.2).
        return Verdict(
            action=ACTION_ABSTAIN, tier=TIER_BLOCKED, why="a side is not live at judge time"
        )

    action, confidence, flipped = reconcile(replicate_verdicts)
    orientation = orient(f, left_created_at=left_created_at, right_created_at=right_created_at)
    tier1 = _tier1_eligible(f)

    def _final(v: Verdict) -> Verdict:
        """Tier 5 (D6): a final abstain on a low-stakes pair becomes a keep-split residue."""
        if v.action == ACTION_ABSTAIN and f.combined_claims < residue_max_combined_claims:
            return dataclasses.replace(v, tier=TIER_RESIDUE)
        return v

    def _merged(v: Verdict) -> Verdict:
        """Tier 3, merge side: a guard or a declared floor demotes a would-be confident merge.

        The F3 distinction demotion rides the SAME path (one routing, not a parallel one).
        The PRODUCTION guards (:func:`merge_guard`, D-IMPL-197) are checked FIRST — they are
        properties of the deployed plane rather than of whatever candidate declared the
        floors, so their attribution must not depend on a candidate's floor list. A declared
        registry floor is checked next and keeps its own label; the disclosure counts a
        fired floor as itself.
        """
        label = merge_guard(f) or _merge_floor(merge_floors, f, pack)
        if not label and distinction_demote and names_a_distinction(replicate_verdicts):
            label = DEMOTE_NAMED_DISTINCTION
        if not label:
            return v
        return _final(
            dataclasses.replace(
                v,
                action=ACTION_ABSTAIN,
                tier=TIER_FLOORED,
                override=label,
                why=f"model merge overridden by {label}",
            )
        )

    if flipped:
        return _final(
            Verdict(
                action=ACTION_ABSTAIN,
                confidence=confidence,
                tier=TIER_RECONCILED,
                replicate_flip=True,
                orientation=orientation,
                why="replicates disagreed on the action — never confident (§4.2)",
            )
        )

    # ---- Tier 1: deterministic equality ADMITS a merge for model confirmation. ----
    if tier1:
        if action == ACTION_MERGE and confidence is not None and confidence >= merge_threshold:
            return _merged(
                Verdict(
                    action=ACTION_MERGE,
                    confidence=confidence,
                    tier=TIER_DETERMINISTIC,
                    orientation=orientation,
                    why="deterministic identity, model confirmed",
                )
            )
        if action == ACTION_REJECT:
            # §5.4: this tier can admit a merge; it can NEVER reject-close. A wrong reject
            # on a name-equal pair permanently buries a true twin.
            return _final(
                Verdict(
                    action=ACTION_ABSTAIN,
                    confidence=confidence,
                    tier=TIER_FLOORED,
                    override=_reject_floor(f, path) or FLOOR_NAME_EQUAL,
                    orientation=orientation,
                    why="model rejected a deterministically-equal pair — routed to a human",
                )
            )
        return _final(
            Verdict(
                action=ACTION_ABSTAIN,
                confidence=confidence,
                tier=TIER_DETERMINISTIC,
                orientation=orientation,
                why="deterministic identity, model did not confirm",
            )
        )

    # ---- Tier 2/3: the model's two-sided verdict, with the reject-side floors. ----
    if action == ACTION_REJECT:
        floor = _reject_floor(f, path)
        if floor:
            return _final(
                Verdict(
                    action=ACTION_ABSTAIN,
                    confidence=confidence,
                    tier=TIER_FLOORED,
                    override=floor,
                    orientation=orientation,
                    why=f"model reject overridden by {floor}",
                )
            )
        if confidence is not None and confidence >= reject_threshold:
            return Verdict(
                action=ACTION_REJECT,
                confidence=confidence,
                tier=TIER_LLM,
                orientation=orientation,
                why="model rejected: confidently distinct referents",
            )
        return _final(
            Verdict(
                action=ACTION_ABSTAIN,
                confidence=confidence,
                tier=TIER_LLM,
                orientation=orientation,
                why="model reject below the reject threshold",
            )
        )

    if action == ACTION_MERGE and confidence is not None and confidence >= merge_threshold:
        if f.both_provisional:
            # §5.3: a Tier-2 confident merge on a double-provisional pair downgrades. Two
            # unconfirmed entities merging on a model's say-so consolidates onto something
            # nothing has confirmed exists.
            return _final(
                Verdict(
                    action=ACTION_ABSTAIN,
                    confidence=confidence,
                    tier=TIER_LLM,
                    orientation=orientation,
                    why="double-provisional pair outside the deterministic tier (§5.3)",
                )
            )
        return _merged(
            Verdict(
                action=ACTION_MERGE,
                confidence=confidence,
                tier=TIER_LLM,
                orientation=orientation,
                why="model merged: same real-world referent",
            )
        )

    return _final(
        Verdict(
            action=ACTION_ABSTAIN,
            confidence=confidence,
            tier=TIER_LLM,
            orientation=orientation,
            why="no confident verdict",
        )
    )
