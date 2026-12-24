"""Display labels shared by every surface that renders an advisory reason (OI-117).

Owner ruling 25 (W8-0 sitting, D-IMPL-279) took option (2) for ``single_sighting``: it stops
being READ as a trust signal — re-labelled and reported BESIDE the stratum verdicts, never in
the same list as the fail-safe degradations (``stratum_gate``, ``reference_plane``,
``force_accept``). The words were pinned by W8-3 lane P in ``km-eval saturation-forensics``;
they live HERE, in a dependency-free module, so the status probe (``km status``), the health
check (``km health``) and the forensics render read ONE object and cannot drift.
``km.evalx.saturation_forensics.SINGLE_SIGHTING_LABEL`` is a re-export of this constant.

Only the READING changes. The writers in ``km.claims.resolve``, the ``advisory`` flag and the
stored ``advisory_reason`` values are untouched (option (1), decoupling ``advisory``, was not
taken).
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "OI487_SUSPECT",
    "OI487_SUSPECT_TAG",
    "SINGLE_SIGHTING_LABEL",
    "SINGLE_SIGHTING_LABEL_SHORT",
    "SINGLE_SIGHTING_REASON",
    "T1_SUSPECT_EVIDENCE_KEY",
    "is_t1_suspect",
    "t1_suspect_tag",
]

#: The ``advisory_reason`` value the label is about, exactly as ``km.claims.resolve`` writes it.
SINGLE_SIGHTING_REASON = "single_sighting"

#: The pinned phrase (OI-117). Ruling 25 decided the RE-LABEL and pinned no words; these words
#: are W8-3 lane P's constant, moved here unchanged.
SINGLE_SIGHTING_LABEL = (
    "identity-bucket singleton — NOT an extraction trust signal (OI-117, owner ruling 25)"
)

#: The same phrase WITHOUT its "(OI-117, owner ruling 25)" provenance parenthetical — used ONLY
#: where a 200-character cap (``km health``'s wrapped ``claims.advisory`` check) would otherwise
#: have to drop the stratum totals the label is reported BESIDE. Derived, never re-typed.
SINGLE_SIGHTING_LABEL_SHORT = SINGLE_SIGHTING_LABEL.removesuffix(" (OI-117, owner ruling 25)")
assert SINGLE_SIGHTING_LABEL_SHORT != SINGLE_SIGHTING_LABEL  # the suffix is really there


# ----------------------------------------------------------------------------- OI-487
#: Owner ruling R-108-5 (session 108, OI-487 Decision A, option 1): BOTH demotions that rest on
#: an LLM-exact-wording comparison stay in force — the T1 extraction strata rows and
#: ``single_sighting`` — until the replacement instrument and a re-derived store exist, and the
#: status surfaces label them with these words (the owner's, verbatim). Render only: no verdict,
#: writer, lever or advisory state moves. Retirement: the T1 tag retires itself (see
#: :func:`is_t1_suspect`); the ``single_sighting`` tag renders while ``[claims].sighting_key`` is not
#: "semantic" (owner ruling R-109-37 (B); ``probes.single_sighting_suspect``) and retires when the Wave 9 opening
#: act flips the key after the reset, before the re-ingest.
OI487_SUSPECT = "suspect — under OI-487"
OI487_SUSPECT_TAG = f" [{OI487_SUSPECT}]"

#: The evidence key the REBUILT T1 writer stamps (the W1 matcher's PREREG sha256; fixplan
#: design defect D-8 — "the rebuilt run must record its scorer identity"). Its ABSENCE on an
#: extraction-stage T1 row is what makes the row suspect. Registered with Lane T's writer by the
#: controller (lane S r1 MINOR-2).
T1_SUSPECT_EVIDENCE_KEY = "matcher_prereg_sha"

#: The trust word (``km.claims.strata_trust.Trust.T1``), restated here so this module stays
#: dependency-free; pinned equal by test.
_T1_TRUST = "T1-transferred"


def is_t1_suspect(*, stage: str, trust: str, evidence: dict[str, Any] | None) -> bool:
    """True for a gate row written by the exact-wording T1 extraction scorer (OI-487).

    Keyed on STORED columns only. Not on ``trust`` alone (the rebuilt instrument keeps the
    ``T1-transferred`` label, so a trust-only tag would fire on the fixed instrument) and not on
    ``eval_run_id`` (an old-scorer re-run would mint a new id and escape).
    ``km.common.degradations.probes.T1_SUSPECT_SQL_PREDICATE`` is the SQL twin; pinned to agree
    row by row on the real table.
    """
    return (
        str(stage) == "extraction"
        and str(trust) == _T1_TRUST
        and T1_SUSPECT_EVIDENCE_KEY not in (evidence or {})
    )


def t1_suspect_tag(n: int) -> str:
    """The SHORT strata-line tag. Short on purpose: it sits right after the rows tally, and
    ``km health``'s plain [:200] clip must still reach the degrading count (criterion C-S1.3)."""
    return f" [{n} T1 rows {OI487_SUSPECT}]"
