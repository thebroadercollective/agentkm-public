"""The reference-plane born-advisory rule (Design §5.1) and its lever ``[claims].reference_plane_advisory``.

Design §5.1 made a reference-plane (``[extraction].reference_plane_source_types``: textbook / paper) claim labelled
``principle`` or ``finding`` BORN ADVISORY: resolve's mint appends the ``'reference_plane'`` advisory reason, the claim
stays out of the contradiction join, and a topic page shows it with an advisory marker until a human's first touch
(``km.synth.project.promote_topic_advisory``) removes the reason.

Owner rulings R-147-18 / R-147-20 (session 147, eval/reports/owner-rulings.txt; OI-1191 C-1): principle-labelled claims
must NOT be downgraded automatically (they can be very high quality); claims are to be filtered by PROPERTY instead. This
module is the switch for that, with the split of the ``figure_text`` precedent (``km.claims.figure_text``):

* the FACT, recorded at extract in EVERY lever state: ``StagedClaim.born_advisory`` = the document is reference-plane
  AND the modality is principle / finding (``km.claims.extract``, unchanged by this lever) — so the durable
  ``km.chunk_extractions.payload`` says what a re-resolve under either lever state needs, and extraction output is
  byte-identical whichever way the lever stands. R-147-54 (owner; controller D-1853): under a claims prompt of
  ``km.claims.unit_extract.NO_REFERENCE_PLANE`` (xp2d: no reference-plane rule, no KNOWN_CONCEPTS line) no document is
  reference-plane for extraction, so the fact is False on every claim extracted under it and this lever, either way,
  changes nothing for those claims (turning it back on adds no reason to them);
* the REASON, at resolve's mint (``km.claims.resolve._commit``): ``'reference_plane'`` is appended iff the lever is on
  AND the staged fact is true (:func:`reason_applies`);
* the TOPIC-PAGE selection (``km.synth.project.build_topic_page_input``): before a topic's first human promotion it
  projects advisory principle / finding clusters ONLY while the lever is on; with the lever off every principle /
  finding cluster projects (an advisory one, for any other reason, still carries its marker), because with no born
  advisory reason an unpromoted topic in a cell with no other advisory reason would otherwise render EMPTY.

The lever is km.toml-ONLY by code: the ``claims.`` prefix is in neither ``ADMIN_EDITABLE_KEYS`` nor
``ADMIN_EDITABLE_PREFIXES`` (``km.common.config``), so no admin PUT reaches it and no ``km.config`` row overlays it
(DEP.11: one path). STRICT bool: a quoted ``"false"`` is truthy and would silently leave the downgrade ON, so a
non-boolean raises :class:`km.common.config.ConfigError`. Code default TRUE: an absent key is the posture before
R-147-18. There is NO recover act: the switch acts on NEW mints (resolve inserts ``ON CONFLICT DO NOTHING``, so an
existing claim keeps the reasons it was minted with) and the session-147 reset re-extracts the store; a claim minted
under the lever ON keeps ``'reference_plane'`` until a promotion, a document re-run or a reset.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from km.common.config import ConfigError, cfg_value

__all__ = [
    "ADVISORY_DEFAULT",
    "ADVISORY_REASON",
    "CONFIG_KEY",
    "RECORD_KEY",
    "advisory_enabled",
    "reason_applies",
]

#: The km.toml key, dotted.
CONFIG_KEY = "claims.reference_plane_advisory"
#: Code default: ON — the Design §5.1 posture before R-147-18 / R-147-20.
ADVISORY_DEFAULT: bool = True
#: The ``advisory_reason`` element (``km.claims.advisory_reason`` is a free text[]).
ADVISORY_REASON = "reference_plane"
#: The StagedClaim field / payload key carrying the extract-time fact.
RECORD_KEY = "born_advisory"


def advisory_enabled(cfg: dict | None = None) -> bool:
    """Is ``[claims].reference_plane_advisory`` on? ABSENT => :data:`ADVISORY_DEFAULT` (True).

    ``cfg`` is the RAW toml dict (a ``claims.`` key is never overlaid); ``None`` reads the process's km.toml.
    Fail-loud on a non-boolean."""
    if cfg is None:
        from km.common.config import load_config

        cfg = load_config().toml
    value = cfg_value(cfg, CONFIG_KEY, ADVISORY_DEFAULT)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{CONFIG_KEY} must be a TOML boolean, got {value!r} ({type(value).__name__}): a "
            "quoted 'false' is truthy and would silently leave the reference-plane downgrade ON"
        )
    return value


def reason_applies(*, enabled: bool, staged: Mapping[str, Any]) -> bool:
    """The mint's predicate: lever on AND the staged fact (reference-plane principle / finding claim)."""
    return enabled and bool(staged.get(RECORD_KEY))
