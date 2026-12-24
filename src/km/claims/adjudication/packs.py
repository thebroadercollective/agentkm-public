"""Evidence packs for the machine-adjudication plane (Package 4 §5.2, Lane B).

The pack is the entire evidence surface. The SAME object serves two readers:
``as_model_json`` is what the model judges on, ``as_markdown`` is what the owner judges on
at the calibration sitting — one builder, so a gold verdict and a machine verdict can
never be answering different questions about the same pair.

Two deliberate properties:

* the model payload carries the DETERMINISTIC FEATURE BLOCK (:mod:`.features`) rather than
  asking the model to re-derive transliteration. A Tier-3 floor and the prompt must agree
  about whether two names are equal, and they only can if they read the same computation;
* ``review_items.ref.score`` is carried on the :class:`Pack` for provenance and is NEVER
  put in front of the model (OI-110: 433 of 873 entity_merge items score exactly 1.0,
  including unrelated entities). The markdown pack shows it only under an explicit
  "NOT evidence" banner, because a human reviewer will otherwise see it in the DB anyway
  and is better served by the warning than by its absence.

The queries are PORTED from ``eval/tools/merge_pack_gen.py`` (frozen; ``src`` must not
import ``eval/tools``) and generalized: the claim sample additionally carries the document
``sha256``, which is what makes an exported pack content-keyed and reset-survivable (§3.4).

Packs are built IN MEMORY (AD-1: ~2.2 KB average) and never written as 44k files.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.claims.adjudication.features import SideFacts, name_disclosure, pair_features
from km.claims.adjudication.signal_class import name_blanket_containment

#: The one payload variant with a src seam behind it (F2, session-42 plan §1): the
#: ``features`` block additionally carries ``name_relation`` — the computed token
#: containment / plural relation between the two canonical names.
PAYLOAD_VARIANT_CONTAINMENT = "containment_v1"

#: F2 iteration 2 (probe verdict ``eval/reports/session-42/f2-probe/probe-f2.md``):
#: ``containment_v1`` was PROBE-REFUTED — the token-subset disclosure acted as an
#: amplifier, manufacturing confident merges on version/domain gold-rejects and pushing two
#: gold-accepts into confident rejection. The PLURAL channel was clean in every reading
#: (2/2 designed-direction moves, zero breaches) and structurally cannot fire on those
#: shapes: unequal token counts never plural-fold. ``plural_v1`` therefore discloses ONLY
#: ``plural_only_diff``, and only when it is TRUE — removing the merge-ward channel by
#: construction rather than by prompt policy.
PAYLOAD_VARIANT_PLURAL = "plural_v1"

#: Every payload variant this module knows how to build. An unknown non-``None`` variant
#: RAISES rather than falling back to the production payload: a candidate scored under the
#: production payload while declaring a variant is a lie in the leaderboard, and the loop's
#: seam guard refuses the same class of thing for the same reason.
PAYLOAD_VARIANTS: frozenset[str] = frozenset({PAYLOAD_VARIANT_CONTAINMENT, PAYLOAD_VARIANT_PLURAL})

#: The key a decision/canary record carries in ``DecisionRecord.extra`` when it was
#: produced under a payload variant (plan amendment MF-5). Mirrors
#: ``adjudication_verifier.VERIFIER_MARKER``: a stream whose model payload was not the
#: production payload is self-identifying, so a replay can REFUSE it as a base stream.
PAYLOAD_VARIANT_MARKER = "payload_variant"

#: Per-side claim samples carried in a pack, and in the reset-survivable gold export
#: (plan §3.4). Content-addressed by ``doc_sha256`` so a pack survives a DB reset.
ClaimSample = dict[str, Any]

#: How many claim samples per side a pack carries. Matches ``merge_pack_gen``'s LIMIT 4.
CLAIM_SAMPLES_PER_SIDE = 4


@dataclass(frozen=True)
class PackSide:
    """One side of a pack: the registry facts plus the evidence a human/model judges on."""

    facts: SideFacts
    description: str = ""
    claims: tuple[ClaimSample, ...] = ()


@dataclass(frozen=True)
class Pack:
    """An in-memory evidence pack for ONE candidate pair."""

    item_id: str
    left: PackSide
    right: PackSide
    #: ``ref->>'source'`` x ``ref->>'decision_path'`` — the producer stratum (plan §0).
    stratum: str = ""
    decision_path: str | None = None
    #: Carried for provenance ONLY. ``review_items.ref.score`` is NOT evidence (OI-110):
    #: 433 of 873 entity_merge items score exactly 1.0, including unrelated entities.
    #: Never gate on it, and never let it into a prompt without the warning.
    score: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def features(self):
        """The deterministic feature block for this pair (pure; no I/O, no model)."""
        return pair_features(self.left.facts, self.right.facts)

    @property
    def names_contained(self) -> bool:
        """The containment question's gate, on the names as the rules compare them (``SideFacts.compared_name``)."""
        return name_blanket_containment(
            self.left.facts.compared_name, self.right.facts.compared_name
        )

    def as_model_json(self, *, payload_variant: str | None = None) -> dict[str, Any]:
        """The model payload (plan §5.2): both sides' evidence + the feature block.

        The similarity score is deliberately absent: it is not evidence (OI-110), and a
        number in a prompt is an argument whether or not it is labelled as one.

        ``payload_variant`` is the F2 candidate seam (D-IMPL-191). ``None`` — the default,
        and what every production caller passes — is byte-identical to the payload before
        the seam existed. :data:`PAYLOAD_VARIANT_CONTAINMENT` adds ``name_relation`` inside
        the ``features`` block (:func:`~.features.name_disclosure`), and OMITS the key
        entirely when the helper finds no signal, so an uninformative pair's payload is
        also unchanged. :data:`PAYLOAD_VARIANT_PLURAL` discloses the SAME key reduced to
        ``{"plural_only_diff": true}`` and only when the fold actually fires — every other
        pair keeps the production payload. Any other non-``None`` value raises.
        """
        f = self.features
        if payload_variant is not None and payload_variant not in PAYLOAD_VARIANTS:
            raise ValueError(
                f"unknown payload_variant {payload_variant!r} — known: "
                f"{sorted(PAYLOAD_VARIANTS)}. Refusing to build the PRODUCTION payload for a "
                "caller that asked for a variant: a candidate scored without its delta is a "
                "lie in the leaderboard."
            )
        features: dict[str, Any] = {
            "name_equal": f.name_equal,
            "translit_variant_hit": f.translit_variant_hit,
            "surname_ending_only": f.surname_ending_only,
            "alias_intersection": list(f.alias_intersection),
            # OI-232 / D-IMPL-197 (a)(2): the raw overlap was disclosed as plain
            # ``identifier_overlap`` under a prompt that said "treat it as fact", so a
            # truncated lexical collision read as proof of identity. Split, honestly.
            "identifier_identity": list(f.identifier_identity),
            "identifier_overlap_unverified": sorted(
                set(f.identifier_overlap) - set(f.identifier_identity)
            ),
            "fragment_name": list(f.fragment_name),
            "same_class": f.same_class,
            "type_compatible": f.type_compatible,
            "combined_claims": f.combined_claims,
        }
        if payload_variant is not None:
            relation = name_disclosure(
                self.left.facts.canonical_name, self.right.facts.canonical_name
            )
            if payload_variant == PAYLOAD_VARIANT_PLURAL:
                # ONLY the clean channel, and only when it fires: no token_subset, no
                # extra_tokens, no token diffs. Every non-plural pair — which is every pair
                # in the refuted variant's false-merge shapes — keeps the production
                # payload byte for byte.
                relation = (
                    {"plural_only_diff": True}
                    if relation is not None and relation.get("plural_only_diff")
                    else None
                )
            if relation is not None:
                features["name_relation"] = relation
        return {
            "id": self.item_id,
            "left": _side_payload(self.left),
            "right": _side_payload(self.right),
            "features": features,
        }

    def as_markdown(self, *, rank: int | None = None) -> str:
        """The human pack — ``merge_pack_gen``'s layout, incl. the OI-110 score banner."""
        left, right = self.left, self.right
        head = (
            f"«{_esc(left.facts.canonical_name, 40)}» vs «{_esc(right.facts.canonical_name, 40)}»"
        )
        title = (
            f"# merge pack {rank:03d} — {head}" if rank is not None else f"# merge pack — {head}"
        )
        lines = [
            title,
            "",
            f"- **review item**: `{self.item_id}`",
            f"- **combined claims**: {left.facts.claim_count + right.facts.claim_count}",
            f"- **ref**: stratum `{self.stratum}` · path `{self.decision_path}` · "
            f"score {self.score} — ⚠ score is NOT evidence (OI-110); judge from the rows below",
            "",
            "## The two entities",
            "",
            "| | LEFT | RIGHT |",
            "|---|---|---|",
            f"| entity_id | `{left.facts.entity_id}` | `{right.facts.entity_id}` |",
            f"| canonical_name | {_esc(left.facts.canonical_name)} "
            f"| {_esc(right.facts.canonical_name)} |",
            f"| type / class | {left.facts.entity_type} / {left.facts.entity_class} "
            f"| {right.facts.entity_type} / {right.facts.entity_class} |",
            f"| status | {left.facts.status} | {right.facts.status} |",
            f"| claim_count | {left.facts.claim_count} | {right.facts.claim_count} |",
            f"| identifiers | {_esc(json.dumps(dict(left.facts.identifiers), ensure_ascii=False), 60)} "
            f"| {_esc(json.dumps(dict(right.facts.identifiers), ensure_ascii=False), 60)} |",
            f"| description | {_esc(left.description)} | {_esc(right.description)} |",
        ]
        if left.description and left.description == right.description:
            lines += [
                "",
                "⚠ **descriptions are byte-identical** — the enumerated-list artifact class; "
                "the similarity score largely reflects this, not entity identity.",
            ]
        for label, side in (("LEFT", left), ("RIGHT", right)):
            lines += ["", f"## {label} aliases + claim sample", ""]
            if side.facts.aliases:
                lines.append(
                    "aliases: " + ", ".join(f"«{_esc(a, 30)}»" for a in side.facts.aliases)
                )
            lines += ["", "| quote | attribute | value | doc |", "|---|---|---|---|"]
            for c in side.claims:
                lines.append(
                    f"| {_esc(c.get('quote'), 70)} | {_esc(c.get('attribute_surface'), 30)} "
                    f"| {_esc(c.get('value_raw'), 30)} | {_esc(c.get('filename'), 35)} |"
                )
        lines += [
            "",
            "## Decision checklist (human)",
            "",
            "- Same real-world referent? (types: "
            f"{left.facts.entity_type} vs {right.facts.entity_type})",
            "- Split-over-merge: when in doubt, REJECT (false merge ≈ 0 is the invariant).",
            "",
        ]
        return "\n".join(lines)


def _esc(s: Any, n: int = 90) -> str:
    """Markdown-table-safe clip. A pipe inside a quote must not shear the table."""
    if not s:
        return ""
    s = str(s).replace("|", "\\|").replace("\n", " ")
    return s[:n] + ("…" if len(s) > n else "")


def _clip(s: Any, n: int) -> str:
    return str(s or "").replace("\n", " ").strip()[:n]


def _side_payload(side: PackSide) -> dict[str, Any]:
    return {
        "name": side.facts.canonical_name,
        "type": side.facts.entity_type,
        "plane": side.facts.entity_class,
        "status": side.facts.status,
        "claims_total": side.facts.claim_count,
        "aliases": list(side.facts.aliases)[:6],
        "identifiers": dict(side.facts.identifiers),
        "description": _clip(side.description, 300),
        "claims": [
            {
                "quote": _clip(c.get("quote"), 240),
                "attribute": _clip(c.get("attribute_surface"), 60),
                "value": _clip(c.get("value_raw"), 60),
                "doc": c.get("filename") or "",
                "doc_sha256": c.get("doc_sha256") or "",
            }
            for c in side.claims
        ],
    }


# ---------------------------------------------------------------------------
# DB loading — READ-ONLY, OI-201 discipline (point queries, bounded LIMITs, no vectors)
# ---------------------------------------------------------------------------
ENTITY_SQL = """
SELECT entity_id, canonical_name, entity_class::text AS entity_class, entity_type,
       description, identifiers, status, claim_count
  FROM km.entities WHERE entity_id = :e
"""

ALIAS_SQL = """
SELECT alias FROM km.entity_aliases WHERE entity_id = :e
 ORDER BY seen_count DESC, alias LIMIT 6
"""

#: Ported from ``merge_pack_gen.CLAIM_SAMPLE_SQL`` plus ``d.sha256`` — the content key
#: (§3.4) is built from document sha256s, so a pack exported today still identifies its
#: pair after a reset re-mints every UUID in the database.
CLAIM_SAMPLE_SQL = """
SELECT c.claim_id, c.quote, c.attribute_surface, c.value_raw, c.language, c.advisory,
       d.filename, d.sha256 AS doc_sha256
  FROM km.claims c JOIN km.documents d ON d.doc_id = c.doc_id
 WHERE c.entity_id = :e AND c.superseded_by IS NULL
 ORDER BY c.authority_tier, c.extraction_conf DESC LIMIT :n
"""


def build_side(conn: Any, entity_id: Any) -> PackSide:
    """Three point queries for one side: registry row, aliases, claim sample."""
    row = conn.execute(text(ENTITY_SQL), {"e": entity_id}).mappings().one_or_none()
    if row is None:
        raise ValueError(f"pack side names an unknown entity {entity_id!r}")
    aliases = [r[0] for r in conn.execute(text(ALIAS_SQL), {"e": entity_id})]
    claims = [
        dict(c)
        for c in conn.execute(
            text(CLAIM_SAMPLE_SQL), {"e": entity_id, "n": CLAIM_SAMPLES_PER_SIDE}
        ).mappings()
    ]
    return PackSide(
        facts=SideFacts(
            entity_id=str(row["entity_id"]),
            canonical_name=row["canonical_name"] or "",
            entity_class=row["entity_class"] or "",
            entity_type=row["entity_type"] or "",
            status=row["status"] or "",
            claim_count=int(row["claim_count"] or 0),
            aliases=tuple(aliases),
            identifiers=dict(row["identifiers"] or {}),
        ),
        description=row["description"] or "",
        claims=tuple(claims),
    )


def side_snapshot(side: PackSide) -> dict[str, Any]:
    """The §3.4 reset-survivable evidence snapshot for one pack side.

    PORTED from ``eval/tools/adjudication_gold_draw._side_snapshot`` (:179-210) and made
    pure: the original re-queried the database, which is exactly wrong at apply time —
    the merge is about to change both sides, and a snapshot taken after it would show
    evidence nobody judged. This takes the SAME shape off the :class:`Pack` the machine
    actually scored, so ``side_from_snapshot(side_snapshot(x))`` is the identity the
    sitting relies on to render what the machine saw.

    ``aliases`` are written as ``{"alias": …}`` dicts, matching the gold-draw writer and
    the existing canary files; ``side_from_snapshot`` accepts either spelling.
    ``entity_id`` is informational and explicitly NON-DURABLE — the pair_key is the durable
    id (a reset re-mints every UUID in the database).
    """
    return {
        "entity_id": side.facts.entity_id,
        "canonical_name": side.facts.canonical_name,
        "entity_class": side.facts.entity_class,
        "entity_type": side.facts.entity_type,
        "status": side.facts.status,
        "claim_count": int(side.facts.claim_count or 0),
        "description": side.description,
        "identifiers": dict(side.facts.identifiers or {}),
        "aliases": [{"alias": a, "language": ""} for a in side.facts.aliases],
        "claims": [
            {
                "doc_sha256": c.get("doc_sha256") or "",
                "filename": c.get("filename") or "",
                "quote": c.get("quote") or "",
                "attribute_surface": c.get("attribute_surface") or "",
                "value_raw": c.get("value_raw") or "",
            }
            for c in list(side.claims)[:CLAIM_SAMPLES_PER_SIDE]
        ],
    }


def pack_snapshot(pack: Pack) -> dict[str, Any]:
    """Both sides, the shape the ``adjudication.decision`` ref carries (W2 §3.1)."""
    return {"left": side_snapshot(pack.left), "right": side_snapshot(pack.right)}


def side_from_snapshot(d: dict) -> PackSide:
    """Rebuild a :class:`PackSide` from a §3.4 content-keyed evidence snapshot.

    The shared loader for every no-DB pack source: the canary file and the gold-draw
    manifest's ``left``/``right`` snapshots (plan §4.3 offline calibration — after the
    owner's sitting the accepted losers are ``status='merged'`` and a live build would
    render evidence the human never saw). Aliases come as dicts or bare strings.
    """
    aliases = [a.get("alias", "") if isinstance(a, dict) else a for a in d.get("aliases") or ()]
    return PackSide(
        facts=SideFacts(
            entity_id=str(d.get("entity_id") or d.get("canonical_name") or ""),
            canonical_name=d.get("canonical_name") or "",
            entity_class=d.get("entity_class") or "instance",
            entity_type=d.get("entity_type") or "unknown",
            status=d.get("status") or "active",
            claim_count=int(d.get("claim_count") or 0),
            aliases=tuple(a for a in aliases if a),
            identifiers=dict(d.get("identifiers") or {}),
        ),
        description=d.get("description") or "",
        claims=tuple(d.get("claims") or ()),
    )


def build_pack(conn: Any, item: Any) -> Pack:
    """Build a :class:`Pack` for one ``entity_merge`` review item.

    ``item`` is any mapping carrying ``item_id`` and ``ref`` (a review_items row works).
    Six point queries per pair; at slice scale (3,000 items) that is ~18k point queries,
    which is exactly the trade AD-1 chose over materializing 44k pack files.
    """
    ref = item["ref"] if isinstance(item["ref"], dict) else json.loads(item["ref"])
    source = ref.get("source") or ""
    path = ref.get("decision_path")
    return Pack(
        item_id=str(item["item_id"]),
        left=build_side(conn, ref["left_entity_id"]),
        right=build_side(conn, ref["right_entity_id"]),
        stratum=f"{source}:{path}" if source or path else "",
        decision_path=path,
        score=ref.get("score"),
        extra={"producer": ref.get("producer") or "", "surface": ref.get("surface")},
    )


# ---------------------------------------------------------------------------
# the two-sided prompt + the tolerant parser (plan §5.2)
# ---------------------------------------------------------------------------
#: The system prompt. Three deliberate differences from v1's merge prompt
#: (``eval/tools/dev_adjudicate.py``'s ``_MERGE_SYSTEM``, frozen):
#:
#: 1. it defines THREE verdicts, not two. v1 asked accept-or-reject and read a missing
#:    answer as a defer; here ABSTAIN is a first-class answer the model is asked to give,
#:    because the new plane TRUSTS a reject enough to close on it;
#: 2. it names the reject as the irreversible half. A wrong merge is reversible
#:    (``unmerge_entities``); a wrong reject buries a true twin with no recall channel
#:    other than a re-draw (AD-3), so "when in doubt REJECT" — correct for v1, which only
#:    ever ACTED on accepts — would be exactly backwards here;
#: 3. it says the deterministic feature block is computed, not asserted, so the model
#:    spends its judgment on referent identity rather than on re-deriving transliteration.
MERGE_SYSTEM_PROMPT = (
    "You are adjudicating ENTITY DUPLICATE pairs for a bilingual (Russian/English) "
    "technical knowledge base. For each pair, decide whether the two records denote THE "
    "SAME real-world thing.\n"
    "Answer MERGE only if merging cannot lose a distinction (same version, same standard, "
    "same person, same chemical, same document).\n"
    "Answer REJECT only if you are confident they are DIFFERENT real-world referents — a "
    "homonym, a different version or edition, a part vs its whole, a standard vs its "
    "implementation.\n"
    "SUBSET RULE (the most common error): when one side names a subset, instance, version, "
    "round, edition, component, variant-protocol, or citation of the other — a specific "
    "flood vs floods in general, 'Program Round One' vs 'Program', 'Format 1.0' vs "
    "'Format', 'Author 2006' vs 'Author', an allotrope vs its element — they are DIFFERENT "
    "referents: REJECT. This holds even though every claim about the narrower thing also "
    "concerns the broader one; the subset boundary IS the information a merge would "
    "destroy. Merge such a pair ONLY when the quotes show the two names used "
    "interchangeably for the SAME specific thing.\n"
    "NAME-VARIANT GUARD (the reverse error): spelling, word-order, article, "
    "transliteration, abbreviation-expansion, or clipped-phrase variants of ONE name — "
    "'Japan sea' vs 'Sea of Japan', a truncated surface of the same noun phrase — are the "
    "SAME referent: these are variants of a name, not subsets of a thing.\n"
    "Answer ABSTAIN whenever you are not confident either way. ABSTAIN is the correct, "
    "expected answer under doubt and carries no penalty.\n"
    "Both errors are costly and they are costly differently: a wrong MERGE re-binds claims "
    "to the wrong entity, and a wrong REJECT permanently buries a true duplicate that "
    "nothing will re-propose. Do not guess in either direction.\n"
    "Judge from the evidence rows: names, aliases, identifiers, descriptions and the claim "
    "quotes with their source documents. The 'features' block is COMPUTED for you "
    "(transliteration, alias overlap). identifier_identity lists identifiers that match "
    "after truncation screening; identifier_overlap_unverified lists raw lexical "
    "collisions — treat those as UNVERIFIED evidence, never as proof of identity. A "
    "fragment_name side is a truncated mention: do not merge on it.\n"
    "Reply with a JSON array ONLY, one object per input id: "
    '[{"id": "<id>", "verdict": "merge"|"reject"|"abstain", "confidence": 0.0-1.0, '
    '"why": "<=15 words"}]'
)


def build_prompt(
    batch: list[Pack], *, system_prompt: str | None = None, payload_variant: str | None = None
) -> list[dict]:
    """The chat messages for ONE batch of packs.

    ``system_prompt`` is the F3 candidate seam (D-IMPL-191): ``None`` — the default, and
    what every production caller passes — is :data:`MERGE_SYSTEM_PROMPT`, so the messages
    are byte-identical to the pipeline without the seam. A string replaces the SYSTEM
    message only; the user payload is built the same way either way, so a prompt candidate
    and the deployed plane are always answering about the same evidence surface.

    ``payload_variant`` is the F2 seam, forwarded to :meth:`Pack.as_model_json`: ``None``
    — every production caller — builds today's payload byte for byte, and an unknown
    variant raises there rather than silently building the production payload.
    """
    items = [p.as_model_json(payload_variant=payload_variant) for p in batch]
    return [
        {
            "role": "system",
            "content": MERGE_SYSTEM_PROMPT if system_prompt is None else system_prompt,
        },
        {"role": "user", "content": json.dumps(items, ensure_ascii=False, indent=1)},
    ]


_ARRAY_RE = re.compile(r"\[.*\]", flags=re.DOTALL)
#: OI-233: the SINGLETON prompt shape (one item in, one verdict out) makes the model reply
#: with a bare JSON OBJECT, no array. Before this, the array-only parser found nothing and
#: the OI-231 retry silently degraded to the abstain fallback — "recovered 0, 8 finally
#: abstained" on calibration-s40b batch 32 is at least partly this, not model refusal.
_OBJECT_RE = re.compile(r"\{.*\}", flags=re.DOTALL)

#: Verdict words the model may return, folded to this plane's vocabulary. ``accept`` is
#: tolerated because it is the word v1's prompt trained the habit of, and a model saying
#: "accept" plainly means merge — dropping it would silently become an abstain.
_VERDICT_ALIASES = {
    "merge": "merge",
    "accept": "merge",
    "same": "merge",
    "reject": "reject",
    "distinct": "reject",
    "different": "reject",
    "abstain": "abstain",
    "unsure": "abstain",
    "defer": "abstain",
}


def _rows_from_body(body: str) -> list:
    """Rows out of a de-fenced reply body: an ARRAY first, else a single OBJECT (OI-233).

    The array is tried first so nothing about the batch shape changes — including a reply
    whose array is nested inside an envelope object. The object fallback runs whenever the
    array path yields no ROW-BEARING list, which also rescues the case where the greedy
    array regex latched onto a bracket inside a ``why`` string (``"version [1.0] vs
    family"``). A list carrying no object could never produce a row anyway, so falling
    through can only recover — it can never change an existing parse.
    """
    m = _ARRAY_RE.search(body)
    if m:
        try:
            rows = json.loads(m.group(0))
        except (ValueError, TypeError):
            rows = None
        if isinstance(rows, list) and any(isinstance(r, dict) for r in rows):
            return rows
    m = _OBJECT_RE.search(body)
    if m:
        try:
            obj = json.loads(m.group(0))
        except (ValueError, TypeError):
            return []
        if isinstance(obj, dict):
            return [obj]
    return []


def parse_decisions(raw: str) -> dict[str, dict]:
    """Extract ``{id: row}`` from a model reply. Never raises — garbage yields ``{}``.

    Ported from v1's parser (fenced-block and naked-array tolerant). Unlike v1 the
    fallback for anything missing is ABSTAIN, which is safe on BOTH sides; v1's
    asymmetric accept-for-attributes / defer-for-merges default does not fit a two-sided
    verdict, and it is precisely the shape OI-173 was about.

    A bare JSON OBJECT — the shape a SINGLETON prompt produces — parses as one row
    (OI-233), with the same fence/prose tolerance the array path has.
    """
    if not raw:
        return {}
    body = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", body, flags=re.DOTALL)
    if fenced:
        body = fenced.group(1).strip()
    rows = _rows_from_body(body)
    out: dict[str, dict] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("id"):
            out[str(row["id"])] = row
    return out


@dataclass(frozen=True)
class BatchParse:
    """One BATCH reply read against the ids that were SENT (OI-682 / OI-736, lane SBFIX).

    ``rows`` holds SENT ids only. Counting any id the reply carried — what ``first_pass =
    len(parsed)`` did (campaign.py:1253@aedf15172) — let a foreign id that REPLACED a sent id
    net out a loss, so the SHORT line never printed while one item silently took the retry.
    """

    #: ``{sent id: row}`` — the rows the verdict layer reads.
    rows: dict[str, dict]
    #: Sent ids the STRICT parser (``parse_decisions``, today's) matched.
    strict_matched: int
    #: Sent ids recovered by the per-row salvage that the strict parse did not have (D2).
    salvaged: tuple[str, ...] = ()
    #: Ids in the reply that were never sent. Reported, never counted, never read.
    foreign_ids: tuple[str, ...] = ()
    #: Sent ids the salvage found answered more than once with DIFFERENT rows — ambiguous, so
    #: dropped (they take the singleton retry like any unheard item).
    ambiguous_ids: tuple[str, ...] = ()


_SALVAGE_DECODER = json.JSONDecoder(strict=False)


def _in_value_position(body: str, i: int) -> bool:
    """True when the ``{`` at ``i`` is a KEY'S VALUE (the previous non-space char is ``:``).

    A verdict row is never a value of another object's key; an evidence / quote sub-object is.
    The back-skip is ``str.isspace()`` — EVERY Unicode space, not only ASCII: a U+00A0 after the
    colon is the whitespace codepoint this project already knows a model emits and a reader cannot
    see (Fable r2 MINOR-1' X1).
    """
    j = i - 1
    while j >= 0 and body[j].isspace():
        j -= 1
    return j >= 0 and body[j] == ":"


def _salvage_rows(
    body: str, sent: frozenset[str]
) -> tuple[dict[str, dict], tuple[str, ...], tuple[str, ...]]:
    """Per-row salvage (design D2): every JSON ROW carrying a SENT ``id``, decoded alone.

    A scan from every ``{``: ``raw_decode`` it. What the scan does with a decoded object:

    * a ROW — a dict with a sent ``id`` AND a ``verdict`` key, NOT in a key's value position —
      is taken, and the scan jumps past its end (a nested array/object inside a row is never
      split);
    * a FOREIGN row — a dict with an ``id`` that was not sent — is NAMED (returned) and jumped
      over whole: nothing nested inside a foreign row can become a sent item's verdict (Fable r1
      MINOR-1 N3, MINOR-3);
    * any other object (an envelope with no ``id``, a sent-id object with no ``verdict``, an
      object in a key's value position) is not taken, and the scan descends into it so the rows
      an envelope wraps are still found.

    A span that does not decode (one malformed row) is skipped one character at a time, so the
    rows around it survive — but an object nested inside it sits in a VALUE position
    (``"evidence": {...}``) and is refused, so a malformed row's evidence sub-object can never be
    read as a row (Fable r1 MINOR-1 N1/N2). Separators, brackets, fences and prose between rows
    are never read, which is exactly the class that zeroed whole batches: a missing or trailing
    comma, JSON lines, two arrays, a bracket in a preamble. ``strict=False``: a raw control
    character inside a string is not a malformed row.

    KNOWN RESIDUAL — the value-position test is LEXICAL (it reads the previous non-space
    character only), so a sent-id + ``verdict`` object nested in another object IS taken when:

    * it sits in ARRAY position inside a MALFORMED row (``"seen": [{"id": "b", "verdict": …}]``);
    * any non-space token stands between the ``:`` and the ``{`` (a comment ``": /*x*/ {"``, a
      colon inside a string ``"note": "see:"{…}``) — contrived, never observed (Fable r2 X5/X6);
    * the wrapping object is a VALID sent-id object WITHOUT a ``verdict`` that is descended into
      (descend rule above), and the row-shaped object is in an array it carries
      (``{"id": "a", "rows": [{"id": "b", "verdict": …}]}``, Fable r2 X2).

    Each is pinned AS a residual by test. The prompt asks for flat rows; no observed shape produces
    any of them; the lever is dark and moves the certified sha to flip (REPORT §0, §7 Q2).

    Returns ``({id: row}, ambiguous_ids, foreign_ids)``; an id answered twice with DIFFERENT
    rows is dropped (choosing one would be a guess the strict parser never made).
    """
    found: dict[str, list[dict]] = {}
    foreign: list[str] = []
    i = body.find("{")
    while i != -1:
        try:
            obj, end = _SALVAGE_DECODER.raw_decode(body, i)
        except ValueError:
            i = body.find("{", i + 1)
            continue
        rid = obj.get("id") if isinstance(obj, dict) else None
        if rid is None or rid == "" or _in_value_position(body, i):
            i = body.find("{", i + 1)  # envelope / sub-object: descend
            continue
        if str(rid) not in sent:
            if str(rid) not in foreign:
                foreign.append(str(rid))
            i = body.find("{", end)  # foreign row: jump over it whole
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            found.setdefault(str(rid), []).append(obj)
            i = body.find("{", end)
        else:
            i = body.find("{", i + 1)
    rows: dict[str, dict] = {}
    ambiguous: list[str] = []
    for rid, objs in found.items():
        canon = {json.dumps(o, sort_keys=True, ensure_ascii=False) for o in objs}
        if len(canon) == 1:
            rows[rid] = objs[0]
        else:
            ambiguous.append(rid)
    return rows, tuple(sorted(ambiguous)), tuple(foreign)


def parse_batch_decisions(raw: str, sent_ids, *, salvage: bool = False) -> BatchParse:
    """Read a batch reply against the SENT ids; optionally salvage per row (OI-682 D2).

    ``salvage=False`` — today's plane, the shipped value of ``[adjudication].batch_parse_salvage``
    — returns exactly :func:`parse_decisions`' rows restricted to the sent ids (a row for a
    foreign id was never read by anything), so the verdicts are unchanged; what changes is the
    COUNT a caller sees (sent ids only) and the strict parser's foreign ids are named.

    ``salvage=True`` runs :func:`_salvage_rows` only when the strict parse came back SHORT, and
    only ADDS rows the strict parse did not have — a row the strict parse read is never replaced,
    so a reply the strict parser reads fully is byte-identical under either value.
    """
    sent = tuple(str(s) for s in sent_ids)
    sent_set = frozenset(sent)
    legacy = parse_decisions(raw)
    rows = {k: v for k, v in legacy.items() if k in sent_set}
    foreign = tuple(k for k in legacy if k not in sent_set)
    strict = len(rows)
    salvaged: list[str] = []
    ambiguous: tuple[str, ...] = ()
    if salvage and strict < len(sent_set) and raw:
        extra, ambiguous, salvage_foreign = _salvage_rows(raw, sent_set)
        for sid in sent:
            if sid not in rows and sid in extra:
                rows[sid] = extra[sid]
                salvaged.append(sid)
        ambiguous = tuple(a for a in ambiguous if a not in rows)
        # Foreign ids seen only by the salvage scan are named too (Fable r1 MINOR-3).
        foreign = foreign + tuple(f for f in salvage_foreign if f not in foreign)
    return BatchParse(
        rows=rows,
        strict_matched=strict,
        salvaged=tuple(salvaged),
        foreign_ids=foreign,
        ambiguous_ids=ambiguous,
    )


#: Cap on a retained extra field. The same 200 chars ``why`` is clipped to: an extra is a
#: SHORT declared answer, and an unbounded one would put a runaway generation on the stream.
EXTRA_FIELD_MAX = 200


def _extras_from_row(row: dict, extra_fields: tuple[str, ...]) -> dict[str, str]:
    """The DECLARED keys of a parsed row, as clipped strings (F3 seam, D-IMPL-191).

    Only declared keys survive — an undeclared key the model volunteered never reaches the
    verdict layer, so a schema variant cannot widen the payload by accident. A missing key
    and a JSON ``null`` are both ABSENT rather than the string ``"None"``: "the model did
    not answer" and "the model answered nothing" are the same event here, and neither is a
    named distinction.
    """
    out: dict[str, str] = {}
    for key in extra_fields:
        value = row.get(key)
        if value is None:
            continue
        out[key] = str(value).strip()[:EXTRA_FIELD_MAX]
    return out


def replicate_from_row(row: dict | None, *, extra_fields: tuple[str, ...] = ()):
    """One parsed row -> a :class:`~km.claims.adjudication.verdict.ReplicateVerdict`.

    A missing or unreadable row becomes an ABSTAIN carrying ``fallback=True`` — the
    difference between "the model abstained" and "we never heard from the model" is
    exactly the disclosure OI-173 found missing, and the scorecard reports both.

    ``extra_fields`` is the F3 ``distinction_field`` seam (D-IMPL-191): the named keys are
    retained from the parsed row onto ``ReplicateVerdict.extras`` as clipped strings. The
    default ``()`` — every production caller — yields ``extras={}``, so the replicate and
    the journal line it lands on are byte-identical to the plane without the seam.
    :func:`parse_decisions` is unchanged: it already keeps FULL rows, so a reply carrying
    an extra key parses today.
    """
    from km.claims.adjudication.verdict import ACTION_ABSTAIN, ReplicateVerdict

    if not isinstance(row, dict):
        return ReplicateVerdict(action=ACTION_ABSTAIN, fallback=True, why="no model verdict")
    extras = _extras_from_row(row, extra_fields)
    action = _VERDICT_ALIASES.get(str(row.get("verdict") or "").strip().lower())
    if action is None:
        # The extras ride an unreadable verdict too: the row WAS heard, and dropping its
        # declared answer would hide the one thing a schema-variant candidate measures.
        return ReplicateVerdict(
            action=ACTION_ABSTAIN,
            fallback=True,
            why=f"unreadable verdict {row.get('verdict')!r}",
            extras=extras,
        )
    try:
        conf = float(row["confidence"]) if row.get("confidence") is not None else None
    except (TypeError, ValueError):
        conf = None
    return ReplicateVerdict(
        action=action, confidence=conf, why=str(row.get("why") or "")[:200], extras=extras
    )


def short_batch_diagnostic(index: int, *, sent: int, parsed: int) -> str | None:
    """The loud line for a batch that came back SHORT, whatever the finish reason (OI-173).

    A reply that simply omits rows (``finish_reason='stop'``, well-formed JSON, fewer ids
    than were sent) produces no other signal at all, and every omitted item silently takes
    the fallback. ``parsed > sent`` is a DIFFERENT defect (echoed ids never sent) and is
    deliberately not netted against a loss.
    """
    lost = sent - parsed
    if lost <= 0:
        return None
    return (
        f"  !! SHORT BATCH {index}: sent {sent} items, parsed {parsed} — {lost} item(s) got "
        f"NO model verdict and took the ABSTAIN fallback. OI-173."
    )
