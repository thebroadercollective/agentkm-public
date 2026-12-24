"""Embedding diff gate for page revisions (Wave 5 Task 3; Design §6).

A regenerated page revision is *diff-flagged* — held out of the current pointer and
routed to a human `page_diff` review — when it drifted far in embedding space while
the underlying claim set barely moved. That combination is the signature of an
unjustified prose swing (temp-0 rewording, model drift), as opposed to a legitimate
change driven by new evidence, which shows up as a larger claim-set delta.

Pure function, no I/O. The cosine helper is reused from ``km.claims.contradict``
(the project's only Python cosine implementation) rather than reimplemented.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from km.claims.contradict import _cosine
from km.common.config import cfg_value
from km.synth.types import claim_set_hash


def diff_metrics(
    prev_embedding: Sequence[float] | None,
    new_embedding: Sequence[float],
    prev_claim_ids: Iterable[str],
    new_claim_ids: Iterable[str],
) -> tuple[float | None, int]:
    """The gate's two INPUTS, un-thresholded: ``(cosine, claim_delta)``. Pure, DB-free.

    Session-39 Package 2 §4.2 (2c): both numbers used to be computed inside ``diff_flagged``
    and discarded, so a filed ``page_diff`` recorded only THAT the gate fired, never how hard —
    which is precisely the evidence an auto-close policy has to reason over. They are now
    computed once and persisted into the review-item ref (additive jsonb keys).

    ``cosine`` is ``None`` when there is nothing to compare: no prior revision (a page's first
    birth) or an EMPTY embedding on either side (the overview-overflow path skips the embed
    entirely, NIT-3). ``claim_delta`` is always defined — the symmetric difference of the TRUE
    contributing-claim sets (migration 0006).
    """
    claim_delta = len(set(prev_claim_ids) ^ set(new_claim_ids))
    if prev_embedding is None or len(prev_embedding) == 0 or len(new_embedding) == 0:
        return None, claim_delta
    return _cosine(list(prev_embedding), list(new_embedding)), claim_delta


def diff_flagged(
    prev_embedding: Sequence[float] | None,
    new_embedding: Sequence[float],
    prev_claim_ids: Iterable[str],
    new_claim_ids: Iterable[str],
    cfg: dict,
) -> bool:
    """True iff the new revision should be held for `page_diff` review (Design §6).

    Flag iff ``cosine(prev, new) < diff_cosine_min`` AND the symmetric claim-id
    delta ``<= diff_claim_delta_max`` (a big semantic swing with little/no new
    evidence). ``prev_embedding is None`` is a page's first birth — never flagged.

    This is exactly the thresholded reading of :func:`diff_metrics`; the two share one
    implementation so they can never disagree (pinned by an equivalence test).
    """
    cosine, claim_delta = diff_metrics(prev_embedding, new_embedding, prev_claim_ids, new_claim_ids)
    if cosine is None:
        return False

    cosine_min = float(cfg_value(cfg, "synth.diff_cosine_min"))
    delta_max = int(cfg_value(cfg, "synth.diff_claim_delta_max"))

    if cosine >= cosine_min:
        return False
    return claim_delta <= delta_max


def relation_delta(
    prev_claim_ids: Iterable[str],
    prev_projection_hash: str | None,
    new_relation_tokens: Sequence[str],
    *,
    new_advisory_tokens: Sequence[str] = (),
) -> int | None:
    """The gate's THIRD input (OI-226): did the page's RELATION EDGE SET move? Pure, DB-free.

    ``claim_delta`` is blind to relations by construction — a ``RelationView`` carries no
    contributing claim (``claim_id is None``), so adding, dropping or re-predicating an edge
    leaves ``contributing_claim_ids`` identical and the delta at 0. An auto-close predicate that
    reads that 0 as "no new sources" closes items whose semantic change is entirely
    relation-driven: the session-39 50-item sample failed 14/50 on exactly this class.

    No new column is needed to recover the signal. ``page_revisions.claim_set_hash`` stores
    :func:`km.synth.project.projection_hash` = ``claim_set_hash(contributing ∪ relation tokens)``,
    so the PRIOR revision's stored hash is a commitment to its edge set. Re-hashing that
    revision's stored claim ids against the NEW draft's tokens reproduces the hash **iff** the
    edge set is unchanged.

    Returns:
        ``0``    — provably unchanged edge set.
        ``1``    — changed (or unprovable): at least one edge moved. The MAGNITUDE is not
                   recoverable from a hash, so this is a changed-indicator, not a count; the
                   predicate only ever asks ``<= 0``.
        ``None`` — nothing to compare (a page's first birth), exactly like ``cosine``. Unknown
                   must never read as 0.

    Callers pass the PRIOR revision's OWN stored claim ids (``commit_regen`` reads them from
    the same ``page_revisions`` row as the hash), so a claim-set move is never folded into this
    input — that is ``claim_delta``'s job, and the predicate is conjunctive. Fail-safe direction
    for a revision whose stored hash predates token folding: the re-hash cannot reproduce it,
    so it returns 1, never a 0 the predicate would act on. (The pure function also returns 1 when
    handed ids that differ from the hashed set — see the unit test — but production never
    constructs that call.)

    OI-1090: the key also folds the ADVISORY-row tokens (:func:`km.synth.types.advisory_tokens`), so the re-hash
    takes the NEW draft's advisory tokens too (``new_advisory_tokens``). The return then reads "the edge set AND the
    advisory rows are unchanged" (0) or "one of them moved" (1): a pure advisory flip reads 1, the fail-safe
    direction for the auto-close predicate (a visible marker change is never read as prose-only). A revision stored
    under the pre-OI-1090 key on a page WITH an advisory row also reads 1 (the documented pre-folding fail-safe).
    """
    if prev_projection_hash is None:
        return None
    recomputed = claim_set_hash([*prev_claim_ids, *new_relation_tokens, *new_advisory_tokens])
    return 0 if recomputed == prev_projection_hash else 1
