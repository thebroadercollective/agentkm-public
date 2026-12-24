"""Content key for a candidate pair (Package 4 §3.4) — the ONLY id that survives a reset.

The owner's testing-artifacts directive: DB content is a testing artifact and the backlog
is expected to dissolve at the next reset. Everything that must outlive that — calibration
gold, QA verdicts, campaign scorecards — is therefore keyed by CONTENT (doc sha256 +
surfaces), never by a bare DB UUID. ``item_id`` and ``entity_id`` are recorded alongside,
explicitly labelled non-durable.

The key is ORDER-INDEPENDENT: the same two entities produce the same key whichever way the
producer happened to file them, so the §5.3 orientation ruling (which may swap left and
right at apply time) cannot silently fork a gold row from the decision that answers it.

Both lanes compute it — Lane A for the gold/QA exports, Lane B for ``DecisionRecord`` —
so it lives here, once.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections.abc import Iterable

from km.claims.translit import romanised_name

#: How many aliases enter a side key. Bounded on purpose: an alias list grows as the corpus
#: grows, and a key that changes when an unrelated document lands is not a key.
SIDE_KEY_ALIASES = 5


def _norm(s: str | None) -> str:
    return unicodedata.normalize("NFKC", (s or "").strip())


def side_key(
    *,
    canonical_name: str | None,
    entity_class: str | None,
    aliases: Iterable[str] = (),
    doc_sha256s: Iterable[str] = (),
    as_written: bool = False,
) -> str:
    """Stable, order-independent description of ONE side of a pair.

    ``aliases`` are truncated to the first :data:`SIDE_KEY_ALIASES` AFTER sorting, so the
    caller's ordering (usually ``seen_count DESC``) cannot change the key. ``as_written``: the key as it was made before
    OI-1395, to check a recorded one; it differs only for a row written by hand with a Cyrillic name (a store held none).
    """
    alias_part = sorted({_norm(a).casefold() for a in aliases if _norm(a)})[:SIDE_KEY_ALIASES]
    doc_part = sorted({(d or "").strip().lower() for d in doc_sha256s if (d or "").strip()})
    return "|".join(
        [
            # romanised: the key of a pair must not move with the store's way of writing a name (OI-1395)
            _norm(canonical_name if as_written else romanised_name(_norm(canonical_name))),
            _norm(entity_class),
            ",".join(alias_part),
            ",".join(doc_part),
        ]
    )


def pair_key(left_side_key: str, right_side_key: str) -> str:
    """sha256 over the SORTED pair of side keys — identical whichever side is 'left'."""
    a, b = sorted([left_side_key, right_side_key])
    return hashlib.sha256(f"{a}||{b}".encode()).hexdigest()


def pair_key_from_sides(left: dict, right: dict, *, as_written: bool = False) -> str:
    """Convenience: build both side keys from the exported evidence-snapshot dicts.

    Accepts exactly the per-side shape written by the gold export (§3.4): keys
    ``canonical_name``, ``entity_class``, ``aliases`` (list of str or of
    ``{'alias': ...}``), ``claims`` (list of ``{'doc_sha256': ...}``).
    """

    def _sk(side: dict) -> str:
        aliases = [
            a.get("alias", "") if isinstance(a, dict) else a for a in side.get("aliases", [])
        ]
        docs = [c.get("doc_sha256", "") for c in side.get("claims", []) if isinstance(c, dict)]
        return side_key(
            canonical_name=side.get("canonical_name"),
            entity_class=side.get("entity_class"),
            aliases=aliases,
            doc_sha256s=docs,
            as_written=as_written,
        )

    return pair_key(_sk(left), _sk(right))
