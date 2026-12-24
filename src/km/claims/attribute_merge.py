"""Attribute merge + reversal (OI-72; FR-K2-analogue, invariant 3/4).

`merge_attributes(conn, *, winner, loser, actor, force=False)` folds the *loser* attribute
into the *winner* in ONE transaction (the caller's), the near-exact structural mirror of
`km.claims.merge.merge_entities`:

  1. reject self-merge; lock both attribute rows FOR UPDATE — both must exist and be
     status in ('canonical','proposed');
  2. `pg_advisory_xact_lock(hashtext('attr:'||id))` for both ids in sorted order — the
     'attr:' prefix REDUCES incidental collision with `_lock_entities`' entity-id keys;
     hashtext returns int4, so namespacing the INPUT does not partition the OUTPUT space
     and collisions remain possible — they are harmless (spurious blocking, never
     corruption);
  3. value_type / canonical_unit guards (fail loud); `force=True` bypasses them and records
     the mismatch in the audit ref;
  4. collect `affected_entity_ids` = DISTINCT entity_id over the LOSER's claims only (only
     loser claims move; `_reattach_and_recompute` recomputes exactly their source ∪ dest
     clusters), refuse above `AFFECTED_ENTITY_LIMIT`, then `_lock_entities` them (M31);
  5. `UPDATE km.claims SET attribute_id=winner WHERE attribute_id=loser RETURNING claim_id`;
  6. flag `needs_reeval=true` on every tension whose `pole_claims` intersects the moved
     claims (reextract.py:306 precedent) — the merge re-keys clusters, so tensions built
     from cluster-derived dedupe_keys go stale and MUST be marked (OI-29 silent-degradation
     class); count recorded as `tensions_flagged`;
  7. `_reattach_and_recompute` verbatim (winner tolerance re-derives norm_key; text claims
     fall out harmlessly; source clusters recompute to 0-member tombstones — M30);
  8. absorb the loser's canonical_name + aliases into the winner's `aliases` (case-insensitive
     dedup, winner order preserved). This is what makes the merge DURABLE prospectively:
     `resolve_attribute`'s casefold arm consults `aliases`, so the next document's loser
     surface binds straight to the winner. **Jointly required with the resolve.py
     `status <> 'merged'` guard** (T72 amendment #2): absorption alone makes resolve.py's
     bare-`LIMIT 1` casefold arm nondeterministic (tombstone matches via canonical_name,
     winner via alias); the guard makes it deterministic. Neither may ship without the other.
  9. tombstone the loser (`status='merged', merged_into=winner`);
 10. `_audit('attribute.merge', ref)` with the FULL reversal record;
 11. `enqueue_contradict_for_entities` (batched, OI-32-safe, cap 40) for the affected set.
     With the tension producer ON, page refresh rides along — `contradict._apply` calls
     `enqueue_regen_pages` after the re-key. With it OFF (`[contradiction] producer_enabled =
     false`, R-133-10) that enqueue is refused, so `_regen_when_producer_off` queues the page
     regen here instead (OI-1138 F3, lane s147-pagefresh review M-1): the merge re-keys clusters
     under unchanged claim ids, and only a regen reaches the freshness guard that re-renders a
     page still citing the loser's tombstoned clusters. Exactly one regen path in either state.

The private helpers `_audit`, `_lock_entities`, `_load_tolerances_for_claims` (the keyed read of the
moved claims' attributes, DESIGN-ATTRIBUTES r1 P1), `_reattach_and_recompute` are imported from
`km.claims.merge` DELIBERATELY so merge.py is not edited (it may be touched by a sibling OI-71 agent). If merge.py refactors them out, the
same-package import fails loud in ruff/pytest — promote the four to a shared
`km/claims/_merge_common.py` in a coordinated commit. `_regen_when_producer_off` (OI-1138 F3)
is imported from there too: merge.py re-exports `km.synth.regen_pages.
enqueue_regen_pages_when_producer_off` under that name (it lived here until lane s147-pagefresh2
moved it, so the entity merge and relate use the same helper: one lever test).

`unmerge_attributes(conn, *, audit_ref, actor)` replays the record exactly (claims back on
the loser, absorbed aliases removed — pre-existing winner aliases are NOT stripped, a
documented byte-inequality; loser status/merged_into restored; clusters recomputed both
sides; tensions re-flagged; contradict requeued) with the same idempotent-by-rejection
precondition as `unmerge_entities` (loser must currently be `status='merged'` AND
`merged_into=winner`). Source cluster tombstones created by the merge stay (M30). Two
framing corrections (see OI-72 / D-IMPL): a TEXT-attribute merge has ZERO tension effect
under the current producers (contradict.py drops text claims), so its value is page
consolidation; the measured tension payoff is IN-LANGUAGE fragmentation of NON-TEXT
attributes (10 same-entity pairs at trigram ≥0.9).

DISCOVERY (two arms, neither of which merges anything):
  * `find_attribute_twins` — in-language pg_trgm similarity + the shared-entity guard;
  * `find_attribute_twins_by_translation` — the CROSS-LINGUAL arm, keyed by the shipped
    `data/attribute_translations_ru_en.tsv` dictionary, because trigram similarity between a
    Cyrillic and a Latin name is 0 (no shared 3-grams) and OI-71's transliteration work was
    `entity_aliases`-only: attribute names need TRANSLATION, not romanization.
Both feed `km attributes twins [--cross-lingual]`, which a human reads before running
`km attributes merge --actor <human>` (invariant 3). The dictionary is a DISCOVERY input and
must never be written into `km.attributes` — see `_load_attribute_translations` and
docs/runbooks/attribute-merge.md for the gold-contamination hazard.

SCREEN (OI-172): raw discovery output puts FALSE MERGES AT THE TOP — `объём стока за 30 дней
(вероятность 0,1%)` vs `... (вероятность 1,0%)` scores 1.000, because surface similarity is
blind to the one token carrying the semantics. `screen_twin_row` / `partition_twin_rows` are
pure functions that tier each candidate SURVIVOR / REVIEW-CAREFULLY / VETOED with
machine-readable reasons; both finders take `screen=True` to annotate (never to drop). The
vetted lists an operator actually reads are generated by `eval/tools/oi72_regen_candidates.py`.
"""

from __future__ import annotations

import re
import uuid
from functools import lru_cache as _lru_cache
from typing import TYPE_CHECKING

from sqlalchemy import text

from km.claims.fa_key import ARABIC_LETTER_CLASS
from km.claims.merge import (
    _audit,
    _load_tolerances_for_claims,
    _lock_entities,
    _reattach_and_recompute,
    _regen_when_producer_off,
)
from km.common import fa_fold
from km.orchestrator.core import enqueue_contradict_for_entities

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.engine import Connection

#: Hard ceiling on the number of entities one merge may touch. Each affected entity takes an
#: advisory lock, and the advisory-lock table is cluster-wide shared memory (contradict.py's
#: ENTITY_SET_LIMIT rationale: max_locks_per_transaction × max_connections is the ceiling,
#: measured ~16k on this host — exhausting it fails BYSTANDER transactions). Refuse, never
#: truncate: an operator splits or defers a huge merge. Crawl worst case was 267.
AFFECTED_ENTITY_LIMIT = 4000

_LIVE_STATUSES = ("canonical", "proposed")


def _advisory_lock_attrs(conn: Connection, ids: list[uuid.UUID]) -> None:
    for aid in sorted({str(a) for a in ids}):
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('attr:' || :a))"), {"a": aid})


def _dedup_case_insensitive(existing: list[str], candidates: list[str]) -> list[str]:
    """Append each candidate NOT already present (case-insensitively) in ``existing`` or
    earlier in the batch; return the list of newly-added originals, order preserved."""
    seen = {s.casefold() for s in existing}
    added: list[str] = []
    for c in candidates:
        key = c.casefold()
        if key in seen:
            continue
        seen.add(key)
        added.append(c)
    return added


def _flag_tensions(conn: Connection, moved_claim_ids: list[str]) -> int:
    """M30/OI-29: mark every tension whose pole intersects the moved claims for re-eval
    (its cluster-derived dedupe_key is now stale). Mirrors reextract.py:306."""
    if not moved_claim_ids:
        return 0
    return conn.execute(
        text(
            "UPDATE km.tensions SET needs_reeval = true "
            "WHERE pole_claims && :d AND NOT needs_reeval"
        ),
        {"d": moved_claim_ids},
    ).rowcount


# ---------------------------------------------------------------------------
# merge — ONE txn (caller's)
# ---------------------------------------------------------------------------
def identity_flags(
    fold: bool | None = None, intervals: bool | None = None, canon: bool | None = None
) -> dict[str, bool]:
    """The three IDENTITY flags a re-key must thread (OI-204 / OI-147 / OI-487 lane Q2).

    An unthreaded re-key keys moved claims on a different ``norm_key`` than resolve wrote them
    with, stranding them on a stale vintage (the OI-204 fragmentation class). Each flag left
    ``None`` is read from km.toml exactly as resolve / the entity-merge seams read it:
    ``[resolution].polarity_fold_enabled``, ``[contradiction].interval_compare_enabled``,
    ``[claims].value_canon_enabled``. Branch review s108/q2 M-1: this site threaded none of them.
    """
    if fold is None or intervals is None or canon is None:
        from km.claims.compare import interval_compare_enabled
        from km.claims.resolve import _polarity_fold_enabled
        from km.claims.value_canon import value_canon_enabled
        from km.common.config import load_config

        toml = load_config().toml
        fold = _polarity_fold_enabled(toml) if fold is None else fold
        intervals = interval_compare_enabled(toml) if intervals is None else intervals
        canon = value_canon_enabled(toml) if canon is None else canon
    return {"fold": bool(fold), "intervals": bool(intervals), "canon": bool(canon)}


def merge_attributes(
    conn: Connection,
    *,
    winner: uuid.UUID,
    loser: uuid.UUID,
    actor: str,
    force: bool = False,
    fold: bool | None = None,
    intervals: bool | None = None,
    canon: bool | None = None,
) -> dict:
    if str(winner) == str(loser):
        raise ValueError("cannot merge an attribute into itself")

    # (1) lock + existence + status guard.
    rows = {
        str(r["attribute_id"]): r
        for r in conn.execute(
            text(
                "SELECT attribute_id, canonical_name, value_type, canonical_unit, status, "
                "aliases FROM km.attributes WHERE attribute_id IN (:w, :l) FOR UPDATE"
            ),
            {"w": winner, "l": loser},
        ).mappings()
    }
    for role, aid in (("winner", winner), ("loser", loser)):
        r = rows.get(str(aid))
        if r is None:
            raise ValueError(f"{role} attribute {aid} does not exist")
        if r["status"] not in _LIVE_STATUSES:
            raise ValueError(
                f"cannot merge {role} attribute {aid}: status={r['status']!r} "
                f"(must be one of {_LIVE_STATUSES})"
            )
    w_row, l_row = rows[str(winner)], rows[str(loser)]

    # (2) advisory locks, namespaced, sorted.
    _advisory_lock_attrs(conn, [winner, loser])

    # (3) value_type / canonical_unit guards (bypassable by force, recorded either way).
    value_type_mismatch = None
    unit_mismatch = None
    if w_row["value_type"] != l_row["value_type"]:
        value_type_mismatch = {
            "winner": w_row["value_type"],
            "loser": l_row["value_type"],
        }
        if not force:
            raise ValueError(
                f"value_type mismatch: winner={w_row['value_type']!r} "
                f"loser={l_row['value_type']!r} (pass force=True to override)"
            )
    wu, lu = w_row["canonical_unit"], l_row["canonical_unit"]
    if wu is not None and lu is not None and wu != lu:
        unit_mismatch = {"winner": wu, "loser": lu}
        if not force:
            raise ValueError(
                f"canonical_unit mismatch: winner={wu!r} loser={lu!r} (pass force=True to override)"
            )

    # (4) affected entities = LOSER-claim entities only; refuse above the bound; lock them.
    affected_entity_ids = [
        r[0]
        for r in conn.execute(
            text("SELECT DISTINCT entity_id FROM km.claims WHERE attribute_id = :l"),
            {"l": loser},
        )
    ]
    if len(affected_entity_ids) > AFFECTED_ENTITY_LIMIT:
        raise ValueError(
            f"refusing: merge touches {len(affected_entity_ids)} affected entities "
            f"(> AFFECTED_ENTITY_LIMIT={AFFECTED_ENTITY_LIMIT}); split or defer it"
        )
    _lock_entities(conn, affected_entity_ids)

    # (5) rebind claims loser -> winner.
    moved_claim_ids = list(
        conn.execute(
            text(
                "UPDATE km.claims SET attribute_id = :w WHERE attribute_id = :l RETURNING claim_id"
            ),
            {"w": winner, "l": loser},
        ).scalars()
    )

    # (6) flag stale tensions BEFORE re-keying clusters removes the evidence.
    tensions_flagged = _flag_tensions(conn, moved_claim_ids)

    # (7) re-key clusters under the winner's tolerance (source + dest recompute).
    _reattach_and_recompute(
        conn,
        moved_claim_ids,
        _load_tolerances_for_claims(conn, moved_claim_ids),
        **identity_flags(fold, intervals, canon),
    )

    # (8) absorb the loser's canonical_name + aliases into the winner (durability).
    w_aliases = list(w_row["aliases"] or [])
    candidates = [l_row["canonical_name"], *(l_row["aliases"] or [])]
    # never alias the winner to its own canonical_name.
    candidates = [c for c in candidates if c.casefold() != w_row["canonical_name"].casefold()]
    aliases_added = _dedup_case_insensitive(w_aliases, candidates)
    if aliases_added:
        conn.execute(
            text(
                "UPDATE km.attributes SET aliases = "
                "aliases || CAST(:add AS jsonb) WHERE attribute_id = :w"
            ),
            {"add": _json_array(aliases_added), "w": winner},
        )

    # (9) tombstone the loser.
    conn.execute(
        text(
            "UPDATE km.attributes SET status = 'merged', merged_into = :w WHERE attribute_id = :l"
        ),
        {"w": winner, "l": loser},
    )

    ref = {
        "winner": str(winner),
        "loser": str(loser),
        "loser_status": l_row["status"],
        "loser_canonical_name": l_row["canonical_name"],
        "moved_claim_ids": moved_claim_ids,
        "aliases_added": aliases_added,
        "affected_entity_ids": [str(e) for e in affected_entity_ids],
        "forced": bool(force),
        "value_type_mismatch": value_type_mismatch,
        "unit_mismatch": unit_mismatch,
        "tensions_flagged": tensions_flagged,
    }
    nonce = _audit(conn, actor, "attribute.merge", ref)
    enqueue_contradict_for_entities(conn, affected_entity_ids, nonce=nonce)
    _regen_when_producer_off(conn, affected_entity_ids)
    # audit_id is the handle `km attributes unmerge --audit-id` needs; it is NOT written into
    # the stored ref (that would be circular), only added to the returned superset.
    return {**ref, "audit_id": nonce}


# ---------------------------------------------------------------------------
# unmerge — exact replay from the reversal record
# ---------------------------------------------------------------------------
def unmerge_attributes(
    conn: Connection,
    *,
    audit_ref: dict,
    actor: str,
    fold: bool | None = None,
    intervals: bool | None = None,
    canon: bool | None = None,
) -> None:
    winner = uuid.UUID(str(audit_ref["winner"]))
    loser = uuid.UUID(str(audit_ref["loser"]))
    _advisory_lock_attrs(conn, [winner, loser])

    # precondition (idempotent-by-rejection): the merge must still be in force.
    lrow = (
        conn.execute(
            text(
                "SELECT status, merged_into FROM km.attributes WHERE attribute_id = :l FOR UPDATE"
            ),
            {"l": loser},
        )
        .mappings()
        .first()
    )
    if lrow is None:
        raise ValueError(f"loser attribute {loser} does not exist")
    if lrow["status"] != "merged" or lrow["merged_into"] != winner:
        raise ValueError(
            f"cannot unmerge {loser}: not currently merged into {winner} "
            f"(status={lrow['status']!r}, merged_into={lrow['merged_into']!r})"
        )

    affected_entity_ids = [uuid.UUID(str(e)) for e in (audit_ref.get("affected_entity_ids") or [])]
    _lock_entities(conn, affected_entity_ids)

    moved_claim_ids = list(audit_ref.get("moved_claim_ids") or [])
    if moved_claim_ids:
        conn.execute(
            text("UPDATE km.claims SET attribute_id = :l WHERE claim_id = ANY(:ids)"),
            {"l": loser, "ids": moved_claim_ids},
        )
        _flag_tensions(conn, moved_claim_ids)
        # FRESH tolerance map: the loser's tolerance applies to its claims again.
        _reattach_and_recompute(
            conn,
            moved_claim_ids,
            _load_tolerances_for_claims(conn, moved_claim_ids),
            **identity_flags(fold, intervals, canon),
        )

    # remove only the aliases this merge added (pre-existing winner aliases are NOT stripped).
    aliases_added = list(audit_ref.get("aliases_added") or [])
    if aliases_added:
        drop = {a.casefold() for a in aliases_added}
        cur = (
            conn.execute(
                text("SELECT aliases FROM km.attributes WHERE attribute_id = :w"), {"w": winner}
            ).scalar_one()
            or []
        )
        kept = [a for a in cur if a.casefold() not in drop]
        conn.execute(
            text("UPDATE km.attributes SET aliases = CAST(:al AS jsonb) WHERE attribute_id = :w"),
            {"al": _json_array(kept), "w": winner},
        )

    # restore the loser row.
    conn.execute(
        text("UPDATE km.attributes SET status = :st, merged_into = NULL WHERE attribute_id = :l"),
        {"st": audit_ref.get("loser_status", "canonical"), "l": loser},
    )

    nonce = _audit(conn, actor, "attribute.unmerge", {"winner": str(winner), "loser": str(loser)})
    enqueue_contradict_for_entities(conn, affected_entity_ids, nonce=nonce)
    _regen_when_producer_off(conn, affected_entity_ids)


def _json_array(items: list[str]) -> str:
    import json

    return json.dumps(items)


# ---------------------------------------------------------------------------
# OI-172 merge-trap screen — pure, DB-free, unit-testable
# ---------------------------------------------------------------------------
# Both discovery arms score SURFACE similarity, and surface similarity is blind to exactly
# the tokens that carry the semantics of a fragmented predicate. Measured on the run corpus:
# `объём стока за 30 дней (вероятность 0,1%)` vs `... (вероятность 1,0%)` scores **1.000** —
# a decimal-comma digit swap costs zero trigrams — and `class c network bits` vs
# `class b network bits` scores 0.905. Merging either is a false merge, which invariant 4
# tunes to ≈ 0. The screen is the guard between the generator and the human merge session.
#
# THREE hard vetoes + TWO advisory flags; every one is a pure function of the row, so the
# candidate list can be screened offline and the reasons printed next to the row.
#   1. numeric-token-sequence mismatch — ordered numeric tokens (with sign) must be identical;
#   2. value_type mismatch — the in-language SQL already joins on equal `value_type`, so
#      this bites the CROSS-LINGUAL arm only (`identifier!=text manufacturer ↔ производитель`);
#   3. designator token — a single character / Roman numeral (`Scale level X ↔ Scale level I`)
#      or a trailing variant suffix (`Va ↔ Vb`, `800-38C ↔ 800-38D`): the class the numeric
#      veto is structurally blind to.
# A veto is a *stop*, not a deletion: vetoed rows stay in the report with their reason, so an
# operator who disagrees can still see and override them (`km attributes merge --force`).
# The false-veto direction is the SAFE direction here and is chosen deliberately.
#
# The screen is NECESSARY BUT NOT SUFFICIENT, and the boundary is measured, not asserted: on
# the run corpus `вступление в ОПЕК ↔ вступление в ОПЕК+` clears all three vetoes at
# similarity 1.000 (OPEC and OPEC+ are different organizations; `+` is punctuation to every
# tokenizer). It is FLAGGED ADVISORY by `symbol_token_delta` — flagged, not vetoed, because
# that signal runs ~50% precision on this corpus (it also fires on the benign
# `PZB/LZB ↔ pzb_lzb`). A human still reads every surviving row.

VETO_NUMERIC_MISMATCH = "numeric_token_mismatch"
VETO_VALUE_TYPE_MISMATCH = "value_type_mismatch"
VETO_DESIGNATOR_MISMATCH = "designator_token_mismatch"
REVIEW_QUALIFIER_TOKENS = "qualifier_tokens_added"
REVIEW_SYMBOL_DELTA = "symbol_delta"

#: Human-readable legend, rendered into every generated candidate list.
SCREEN_REASON_LEGEND = {
    VETO_NUMERIC_MISMATCH: (
        "the two names carry DIFFERENT ordered numeric tokens (0,1% vs 1,0%; 1990 vs 1991; "
        "Dose 1 vs Dose 2; -40 vs 40) — the numeral is the discriminator, not noise. RESIDUAL: "
        "the token carries sign and digits only, so a unit or `%` attached to the numeral is "
        "NOT compared here (`5 mg` vs `5 g` has an identical numeric sequence) — the "
        "canonical_unit guard in `merge_attributes` is what catches that"
    ),
    VETO_VALUE_TYPE_MISMATCH: (
        "winner and loser have different value_type (cross-lingual arm only; the in-language "
        "SQL joins on equal value_type) — merge needs --force AND a hand check of both "
        "canonical_unit values"
    ),
    VETO_DESIGNATOR_MISMATCH: (
        "the names differ in exactly one token and that token is a DESIGNATOR: both sides are "
        "single alphanumeric characters or uppercase Roman numerals (class c vs class b; "
        "Scale level X vs Scale level I), or they share a prefix and differ only in a trailing "
        "variant character (Va vs Vb; 800-38C vs 800-38D) — i.e. the discriminator"
    ),
    REVIEW_QUALIFIER_TOKENS: (
        "ADVISORY, not a veto: one name's tokens are a strict subset of the other's, so the "
        "extra qualifier may narrow the predicate (`mRNA content` vs `ancestral strain mRNA "
        "content`). Read the claims before merging"
    ),
    REVIEW_SYMBOL_DELTA: (
        "ADVISORY, not a veto: the two names differ in a MEANING-BEARING symbol that every "
        "tokenizer and pg_trgm discard (`вступление в ОПЕК` vs `... ОПЕК+` — different "
        "organizations, similarity 1.000). ~50% precision on the run corpus (it also fires on "
        "the benign `PZB/LZB` vs `pzb_lzb`), which is why it flags instead of vetoing"
    ),
}

#: A number with an optional decimal fraction and an optional LEADING SIGN. The sign is only
#: honoured when it is not glued to the previous token (see `numeric_token_sequence`), so
#: `2025-2026` still yields (2025, 2026) — the hyphen/en-dash typography twins must match —
#: while `temperature -40` yields (-40,).
_NUMERIC_TOKEN_RE = re.compile(r"[-−+]?\d+(?:[.,]\d+)*")

#: Punctuation that is pure typography in an attribute name: fragmentation of ONE predicate.
#: Anything outside this set (`+`, `%`, `№`, `#`, `/`, `<`, `>`, `=`, `&`, `*`, …) can change
#: what the name denotes, so an asymmetry in it is worth an operator's attention.
_BENIGN_SYMBOLS = frozenset(" \t\n_-–—‑'’`\"“”(),.:;[]{}")

#: Word characters for RU+EN, deliberately EXCLUDING `_`, `'`, `-` — `default_state` must
#: tokenize identically to `default state`, and `Constructors'` to `Constructors`.
#: Farsi FA-B4 (DESIGN §2.5): Arabic-script letters (+ their Mn marks, so harakat never split a
#: word) and Persian / Arabic-Indic digits join the class. Before, an Arabic-script name
#: tokenised to ``()`` — two DIFFERENT fa predicates looked token-identical to every check below.
#: ZWNJ is not in the class, so «کتاب‌ها» is two tokens (stem + suffix), never a glued one.
#: Generated from the shared fold module's sets; RU/EN tokenisation is unchanged.
_NAME_TOKEN_RE = re.compile(
    "[0-9A-Za-zА-Яа-яЁё"
    + ARABIC_LETTER_CLASS
    + "".join(sorted(fa_fold.ARABIC_MN))
    + fa_fold.PERSIAN_DIGITS
    + fa_fold.ARABIC_INDIC_DIGITS
    + "]+"
)

#: Strict Roman numeral (1..3999). Applied to UPPERCASE tokens only — lowercased, the grammar
#: also accepts ordinary words (`mix`, `li`, `mi`), which would produce spurious vetoes.
_ROMAN_RE = re.compile(r"^M{0,3}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})$")


def numeric_token_sequence(name: str) -> tuple[str, ...]:
    """The ORDERED numeric tokens of ``name``, with the decimal separator and sign normalized.

    Only the separator character is normalized (``,`` → ``.``, U+2212 MINUS → ``-``). The
    tokens are NOT evaluated as numbers: `1,000` (a thousands separator in EN, one thousandth
    in RU) must never compare equal to `1`, and `01` must never compare equal to `1`.
    Comparing the canonical STRINGS keeps the ambiguous cases on the veto side, the safe side.

    A leading sign is part of the token — `temperature -40` and `temperature 40` are different
    predicates — but ONLY when the sign is not glued to the preceding token: in `2025-2026`
    and `800-38C` the hyphen is a range/identifier separator, not a minus, and treating it as
    a sign would false-veto the confirmed-safe hyphen↔en-dash typography twins."""
    out: list[str] = []
    text_ = name or ""
    for m in _NUMERIC_TOKEN_RE.finditer(text_):
        tok = m.group(0)
        if tok[0] in "-−+":
            prev = text_[m.start() - 1] if m.start() else ""
            if prev.isalnum():  # `2025-2026`, `800-38C` — a separator, not a sign
                tok = tok[1:]
        out.append(tok.replace(",", ".").replace("−", "-"))
    return tuple(out)


def name_tokens(name: str) -> tuple[str, ...]:
    """``name`` split into word tokens, ORIGINAL case preserved (the Roman-numeral test needs
    it). Punctuation, underscores, hyphens and apostrophes are separators."""
    return tuple(m.group(0) for m in _NAME_TOKEN_RE.finditer(name or ""))


def is_designator_token(token: str) -> bool:
    """True for a token that designates a *variant* rather than naming a thing: a single
    alphanumeric character (`c`, `b`, `X`, `4`) or an uppercase Roman numeral (`IV`, `IX`)."""
    if not token:
        return False
    if len(token) == 1:
        return token.isalnum()
    return token.isupper() and bool(_ROMAN_RE.fullmatch(token))


def numeric_mismatch(name1: str, name2: str) -> tuple[tuple[str, ...], tuple[str, ...]] | None:
    """The two numeric-token sequences when they DIFFER, else None."""
    s1, s2 = numeric_token_sequence(name1), numeric_token_sequence(name2)
    return None if s1 == s2 else (s1, s2)


def is_variant_suffix_pair(a: str, b: str) -> bool:
    """True for two equal-length tokens that share a prefix and differ ONLY in a trailing
    alphanumeric character — `Va`/`Vb`, `IIIa`/`IIIb`, `38C`/`38D` (NIST SP 800-38C/38D).
    Same discriminator class as `class b`/`class c`, but the differing character rides on a
    stem, so neither the numeric veto (both reduce to `38`) nor the single-character rule sees it.

    The shared prefix must contain a digit or be an uppercase Roman numeral. That restriction
    is what keeps the rule off inflectional morphology: `цена`/`цены` and `года`/`годы` also
    differ in one trailing letter, and they are ONE predicate, not two variants."""
    if len(a) != len(b) or len(a) < 2:
        return False
    if a[:-1].casefold() != b[:-1].casefold() or a[-1].casefold() == b[-1].casefold():
        return False
    if not (a[-1].isascii() and a[-1].isalnum() and b[-1].isascii() and b[-1].isalnum()):
        return False
    stem = a[:-1]
    return any(c.isdigit() for c in stem) or (stem.isupper() and bool(_ROMAN_RE.fullmatch(stem)))


def designator_mismatch(name1: str, name2: str) -> tuple[str, str] | None:
    """The single differing (token1, token2) pair when the names are token-aligned, differ in
    exactly one position, and that token pair is a designator pair — either both tokens are
    designators outright or they are a variant-suffix pair. Else None."""
    t1, t2 = name_tokens(name1), name_tokens(name2)
    if len(t1) != len(t2) or not t1:
        return None
    diffs = [(a, b) for a, b in zip(t1, t2, strict=True) if a.casefold() != b.casefold()]
    if len(diffs) != 1:
        return None
    a, b = diffs[0]
    if is_designator_token(a) and is_designator_token(b):
        return (a, b)
    return (a, b) if is_variant_suffix_pair(a, b) else None


def symbol_token_delta(name1: str, name2: str) -> tuple[str, ...] | None:
    """The meaning-bearing symbols present in one name and not the other, else None.

    ADVISORY signal, not a veto. Tokenizers and pg_trgm both discard punctuation, so
    `вступление в ОПЕК` and `вступление в ОПЕК+` are indistinguishable to every other check in
    this module — and OPEC and OPEC+ are different organizations. Separators that are pure
    typography (`_`, `-`, quotes, brackets, `.`, `,`) are excluded; everything else counts."""

    def symbols(name: str) -> set[str]:
        return {c for c in (name or "") if not c.isalnum() and c not in _BENIGN_SYMBOLS}

    delta = symbols(name1) ^ symbols(name2)
    return tuple(sorted(delta)) or None


def qualifier_token_delta(name1: str, name2: str) -> tuple[str, ...] | None:
    """The extra tokens when one name's token multiset is a STRICT SUBSET of the other's
    (`mRNA content` ⊂ `ancestral strain mRNA content`), else None. Advisory only."""
    from collections import Counter

    c1 = Counter(t.casefold() for t in name_tokens(name1))
    c2 = Counter(t.casefold() for t in name_tokens(name2))
    if c1 == c2:
        return None
    big, small = (c1, c2) if sum(c1.values()) >= sum(c2.values()) else (c2, c1)
    if small - big:  # not a subset — genuinely divergent token sets
        return None
    extra = big - small
    return tuple(sorted(extra.elements()))


class TwinScreen:
    """Verdict for one candidate row: hard ``veto_reasons``, advisory ``review_flags``, and
    the machine-readable ``detail`` that justifies each (so a report never says "vetoed"
    without saying *on what evidence*)."""

    __slots__ = ("detail", "review_flags", "veto_reasons")

    def __init__(
        self,
        veto_reasons: tuple[str, ...],
        review_flags: tuple[str, ...],
        detail: dict,
    ) -> None:
        self.veto_reasons = veto_reasons
        self.review_flags = review_flags
        self.detail = detail

    @property
    def vetoed(self) -> bool:
        return bool(self.veto_reasons)

    @property
    def tier(self) -> str:
        if self.veto_reasons:
            return "VETOED"
        return "REVIEW-CAREFULLY" if self.review_flags else "SURVIVOR"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"TwinScreen(tier={self.tier}, veto={self.veto_reasons}, flags={self.review_flags})"


def screen_twin_row(row: dict) -> TwinScreen:
    """Screen ONE row emitted by either discovery arm.

    Accepts the row shape both finders return (``name1``/``name2``/``value_type``, plus the
    translation arm's ``value_type_loser``). Order-independent: swapping winner and loser
    produces the same reasons."""
    name1, name2 = str(row.get("name1") or ""), str(row.get("name2") or "")
    reasons: list[str] = []
    flags: list[str] = []
    detail: dict = {}

    nm = numeric_mismatch(name1, name2)
    if nm is not None:
        reasons.append(VETO_NUMERIC_MISMATCH)
        detail["numeric_tokens"] = [list(nm[0]), list(nm[1])]

    vt, vt_loser = row.get("value_type"), row.get("value_type_loser")
    if vt_loser is not None and vt_loser != vt:
        reasons.append(VETO_VALUE_TYPE_MISMATCH)
        detail["value_types"] = [vt, vt_loser]

    dm = designator_mismatch(name1, name2)
    if dm is not None:
        reasons.append(VETO_DESIGNATOR_MISMATCH)
        detail["designator_tokens"] = [dm[0], dm[1]]

    if not reasons:
        extra = qualifier_token_delta(name1, name2)
        if extra:
            flags.append(REVIEW_QUALIFIER_TOKENS)
            detail["qualifier_tokens"] = list(extra)
        symbols = symbol_token_delta(name1, name2)
        if symbols:
            flags.append(REVIEW_SYMBOL_DELTA)
            detail["symbol_delta"] = list(symbols)

    return TwinScreen(tuple(reasons), tuple(flags), detail)


def annotate_twin_rows(rows: list[dict]) -> list[dict]:
    """Return copies of ``rows`` carrying ``tier`` / ``vetoed`` / ``veto_reasons`` /
    ``review_flags`` / ``screen_detail``. NOTHING is dropped — a screen that silently
    shortened the candidate list would be the OI-29 silent-degradation class."""
    out: list[dict] = []
    for row in rows:
        screen = screen_twin_row(row)
        out.append(
            {
                **row,
                "tier": screen.tier,
                "vetoed": screen.vetoed,
                "veto_reasons": list(screen.veto_reasons),
                "review_flags": list(screen.review_flags),
                "screen_detail": screen.detail,
            }
        )
    return out


def split_annotated_rows(rows: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Split ALREADY-annotated rows three ways by their ``tier`` key, without re-screening.

    The separation from `partition_twin_rows` matters once a caller adjusts a tier between
    annotation and rendering (the hand-vet overrides in
    `eval/tools/oi72_regen_candidates.py`): re-annotating there would silently throw the
    human's verdict away. Raises if a row was never annotated."""
    missing = [r for r in rows if "tier" not in r]
    if missing:
        raise ValueError(f"{len(missing)} row(s) are not annotated — call annotate_twin_rows first")
    return (
        [r for r in rows if r["tier"] == "SURVIVOR"],
        [r for r in rows if r["tier"] == "REVIEW-CAREFULLY"],
        [r for r in rows if r["tier"] == "VETOED"],
    )


def partition_twin_rows(rows: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Annotate raw rows and split them three ways: ``(survivors, review_carefully, vetoed)``.
    Input order is preserved inside each bucket, and the three buckets partition the input
    exactly (no row is dropped)."""
    return split_annotated_rows(annotate_twin_rows(rows))


# ---------------------------------------------------------------------------
# twin finder — surface merge candidates instead of guessing (OI-72 evidence query)
# ---------------------------------------------------------------------------
_TWINS_SQL = text(
    """
    WITH ea AS (
        SELECT DISTINCT c.entity_id, c.attribute_id, a.canonical_name, a.value_type
        FROM km.claims c
        JOIN km.attributes a ON a.attribute_id = c.attribute_id
        WHERE c.superseded_by IS NULL AND NOT c.advisory
          AND a.status IN ('canonical', 'proposed')
    )
    SELECT n1.attribute_id AS a1, n1.canonical_name AS name1,
           n2.attribute_id AS a2, n2.canonical_name AS name2,
           n1.value_type AS value_type,
           count(DISTINCT n1.entity_id) AS shared_entities,
           similarity(n1.canonical_name, n2.canonical_name) AS sim
    FROM ea n1
    JOIN ea n2 ON n1.entity_id = n2.entity_id
              AND n1.value_type = n2.value_type
              AND n1.attribute_id < n2.attribute_id
              AND n1.canonical_name % n2.canonical_name
    WHERE (:include_text OR n1.value_type <> 'text')
    GROUP BY n1.attribute_id, n1.canonical_name, n2.attribute_id, n2.canonical_name,
             n1.value_type
    HAVING similarity(n1.canonical_name, n2.canonical_name) >= :min_sim
       AND count(DISTINCT n1.entity_id) >= :shared
    ORDER BY sim DESC, shared_entities DESC, name1
    LIMIT :limit
    """
)


def find_attribute_twins(
    conn: Connection,
    *,
    min_similarity: float = 0.9,
    shared_entities: int = 1,
    include_text: bool = False,
    limit: int = 50,
    screen: bool = False,
) -> list[dict]:
    """Same-value_type attribute pairs at trigram ``>= min_similarity`` that ALREADY share at
    least ``shared_entities`` entity via non-superseded non-advisory claims — the measured
    OI-72 payoff population (10 non-text pairs at ≥0.9 on the crawl DB). Each such pair hides
    a same-``(entity, attribute)`` comparison the structured contradict producer would make.

    ``screen=True`` (OI-172) ANNOTATES every row with the merge-trap verdict
    (``tier``/``vetoed``/``veto_reasons``/``review_flags``/``screen_detail``) and drops
    nothing; the default is off so existing callers keep byte-identical output."""
    rows = conn.execute(
        _TWINS_SQL,
        {
            "min_sim": float(min_similarity),
            "shared": int(shared_entities),
            "include_text": bool(include_text),
            "limit": int(limit),
        },
    ).mappings()
    out = [dict(r) for r in rows]
    return annotate_twin_rows(out) if screen else out


# ---------------------------------------------------------------------------
# cross-lingual twin finder — dictionary-keyed (OI-72 attribute axis)
# ---------------------------------------------------------------------------
#: Per-side trigram floor applied AFTER the dictionary keys the pair. The dictionary supplies
#: the translation (which trigram can never do across scripts); this floor only absorbs
#: morphology on each side IN ITS OWN SCRIPT (`температура хранения` ~ `температуры хранения`,
#: `storage temperature` ~ `storage temperatures`). 0.6 is deliberately well above pg_trgm's
#: 0.3 default `%` threshold — a loose side match would let one seed row key unrelated pairs.
TRANSLATION_SIDE_SIMILARITY = 0.6

#: Any Cyrillic letter. Used as a SCRIPT guard so the direction rule (EN wins, RU loses) is
#: structural rather than conventional: the winner column can never be a Cyrillic name.
_CYRILLIC_RE = "[А-Яа-яЁё]"
#: Farsi FA-B4 (DESIGN §2.5) — DELIBERATELY UNCHANGED, fa-safe by construction: the dictionary is
#: RU→EN only, so an Arabic-script name can never be on the RU (loser) side, and it can reach the
#: EN (winner) side only through ``lower(name) = lower(en)`` or a per-side trigram ≥
#: ``TRANSLATION_SIDE_SIMILARITY`` against a Latin seed term — Arabic and Latin text share no
#: trigram (similarity 0, probed in the lane gate). No fa dictionary exists; one would need its
#: own direction rule.


def _attribute_translations_path() -> Path:
    from pathlib import Path

    return Path(__file__).resolve().parent / "data" / "attribute_translations_ru_en.tsv"


def _parse_attribute_translation_lines() -> list[tuple[str, str]]:
    """Parse the shipped RU→EN attribute-translation TSV into (russian, english) predicate-name
    pairs. Blank lines and `#` comments are skipped; every data line MUST be exactly two
    tab-separated non-empty bare-name fields (shape enforced by
    tests/unit/claims/test_attribute_translations.py, the gold-contamination guard).

    Fail-loud on purpose: a silently-dropped malformed line is a silently-missing merge
    candidate, i.e. exactly the OI-29 silent-degradation class."""
    path = _attribute_translations_path()
    pairs: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"{path.name}: line is not a bare 2-column ru<TAB>en pair: {line!r}")
        ru, en = parts[0].strip(), parts[1].strip()
        if not ru or not en:
            raise ValueError(f"{path.name}: empty field in line: {line!r}")
        pairs.append((ru, en))
    return pairs


@_lru_cache(maxsize=1)
def _load_attribute_translations() -> tuple[tuple[str, str], ...]:
    """The RU→EN attribute-translation seed, deduped, file order preserved.

    DISCOVERY INPUT ONLY. It never merges anything and it must never be written into
    `km.attributes`: `select_known_attributes` (extract.py:2655-2883) selects
    `status='canonical'` and `_render_known_attributes` (prompt.py:89-102) renders those names
    into the extractor prompt, so a canonical pre-seed would hand the model gold vocabulary
    (see the file header and docs/runbooks/attribute-merge.md)."""
    return tuple(dict.fromkeys(_parse_attribute_translation_lines()))


@_lru_cache(maxsize=4)
def _translation_twins_sql(n_pairs: int) -> str:
    """Build the discovery SQL with an inline VALUES seed table of ``n_pairs`` bound rows.

    Shape: dictionary-keyed candidate generation (exact casefold per side, else per-side
    trigram >= :side_sim), then the SAME shared-entity precision guard `_TWINS_SQL` uses —
    a pair is only a candidate if the two attributes already co-occur on >= :shared entities
    via non-superseded, non-advisory claims. Merged tombstones are excluded on both sides.

    UNLIKE the trigram arm this does NOT require equal `value_type`: the extractor types the
    RU and EN surfaces independently, so cross-lingual twins routinely disagree and the
    operator needs to SEE the mismatch (it is what makes the merge a `--force` decision)."""
    seed = ", ".join(f"(:ru{i}, :en{i})" for i in range(n_pairs))
    return f"""
    WITH seed(ru, en) AS (VALUES {seed}),
    live AS (
        SELECT attribute_id, canonical_name, value_type
        FROM km.attributes
        WHERE status IN ('canonical', 'proposed')
    ),
    ru_hit AS (
        SELECT a.attribute_id, s.ru, s.en,
               CASE WHEN lower(a.canonical_name) = lower(s.ru) THEN 1.0
                    ELSE similarity(a.canonical_name, s.ru) END AS side_sim
        FROM live a JOIN seed s
          ON lower(a.canonical_name) = lower(s.ru)
          OR similarity(a.canonical_name, s.ru) >= :side_sim
        WHERE a.canonical_name ~ '{_CYRILLIC_RE}'
    ),
    en_hit AS (
        SELECT a.attribute_id, s.ru, s.en,
               CASE WHEN lower(a.canonical_name) = lower(s.en) THEN 1.0
                    ELSE similarity(a.canonical_name, s.en) END AS side_sim
        FROM live a JOIN seed s
          ON lower(a.canonical_name) = lower(s.en)
          OR similarity(a.canonical_name, s.en) >= :side_sim
        WHERE a.canonical_name !~ '{_CYRILLIC_RE}'
    ),
    ea AS (
        SELECT DISTINCT c.entity_id, c.attribute_id
        FROM km.claims c
        JOIN km.attributes a ON a.attribute_id = c.attribute_id
        WHERE c.superseded_by IS NULL AND NOT c.advisory
          AND a.status IN ('canonical', 'proposed')
    ),
    cand AS (
        SELECT w.attribute_id AS a1, wa.canonical_name AS name1,
               l.attribute_id AS a2, la.canonical_name AS name2,
               wa.value_type AS value_type, la.value_type AS value_type_loser,
               w.ru AS seed_ru, w.en AS seed_en,
               least(max(w.side_sim), max(l.side_sim))::float8 AS sim,
               count(DISTINCT ew.entity_id) AS shared_entities
        FROM en_hit w
        JOIN ru_hit l ON l.ru = w.ru AND l.en = w.en AND l.attribute_id <> w.attribute_id
        JOIN live wa ON wa.attribute_id = w.attribute_id
        JOIN live la ON la.attribute_id = l.attribute_id
        JOIN ea ew ON ew.attribute_id = w.attribute_id
        JOIN ea el ON el.attribute_id = l.attribute_id AND el.entity_id = ew.entity_id
        WHERE (:include_text OR wa.value_type <> 'text' OR la.value_type <> 'text')
        GROUP BY w.attribute_id, wa.canonical_name, l.attribute_id, la.canonical_name,
                 wa.value_type, la.value_type, w.ru, w.en
        HAVING count(DISTINCT ew.entity_id) >= :shared
    ),
    best AS (
        SELECT DISTINCT ON (a1, a2) * FROM cand
        ORDER BY a1, a2, sim DESC, shared_entities DESC, seed_en, seed_ru
    )
    SELECT a1, name1, a2, name2, value_type, value_type_loser,
           shared_entities, sim, seed_ru, seed_en
    FROM best
    ORDER BY sim DESC, shared_entities DESC, name1, name2
    LIMIT :limit
    """


def find_attribute_twins_by_translation(
    conn: Connection,
    *,
    shared_entities: int = 1,
    include_text: bool = False,
    limit: int = 50,
    screen: bool = False,
) -> list[dict]:
    """Cross-lingual merge candidates: RU/EN attribute pairs keyed by the shipped translation
    dictionary that ALREADY share at least ``shared_entities`` entity via non-superseded,
    non-advisory claims.

    This is the second discovery arm. `find_attribute_twins` is structurally blind here —
    trigram similarity between a Cyrillic and a Latin string is 0 (no shared 3-grams) — and
    OI-71's transliteration work was entity_aliases-only and does not transfer: attribute names
    need TRANSLATION, not romanization.

    Row shape mirrors `find_attribute_twins` (``a1``/``name1`` = the proposed WINNER, always
    the English row per the language policy; ``a2``/``name2`` = the proposed loser; plus
    ``value_type``, ``shared_entities``, ``sim``) with two additions: ``value_type_loser`` (the
    arm does not require equal value_type — the mismatch is the operator's `--force` decision)
    and ``seed_ru``/``seed_en``, the dictionary row that keyed the pair, so every candidate is
    traceable to its evidence. ``sim`` is the WEAKER of the two per-side matches (1.0 = both
    sides matched the dictionary exactly).

    ``screen=True`` (OI-172) annotates every row with the merge-trap verdict and drops
    nothing. This arm is where the ``value_type`` veto bites: the trigram arm joins on equal
    ``value_type``, so a mismatch can only ever reach an operator through the dictionary.

    Discovery only. Nothing is merged, nothing is written; the caller hands the pairs to
    `km attributes merge --actor <human>` (invariant 3). See docs/runbooks/attribute-merge.md."""
    seed = _load_attribute_translations()
    if not seed:
        return []
    params: dict[str, object] = {
        "side_sim": float(TRANSLATION_SIDE_SIMILARITY),
        "shared": int(shared_entities),
        "include_text": bool(include_text),
        "limit": int(limit),
    }
    for i, (ru, en) in enumerate(seed):
        params[f"ru{i}"] = ru
        params[f"en{i}"] = en
    rows = conn.execute(text(_translation_twins_sql(len(seed))), params).mappings()
    out = [dict(r) for r in rows]
    return annotate_twin_rows(out) if screen else out
