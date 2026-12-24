"""Tension packs: what the model sees, and the pole snapshot the writeback checks (PLAN row T1.2).

**What the model sees** (``model_payload``): per pole the entity's canonical name, the attribute, the
value (raw + normalised), modality, polarity, scope, the claim's language and its VERBATIM quote; plus
the tension's ``ttype``. **What it deliberately does not see** (r1 fold F-M5 / design doc §6):

* ``engine_rationale`` — km-generate prose; an anchor, not evidence;
* document title, ``source_type``, authority tier — authority cues the prompt tells the model to ignore;
* the same-document flag — it is the OI-332 guard's own predicate, i.e. a DISMISS PROXY: a model that
  learned "same document ⇒ unrelated" would pass on the easy class and certify on nothing.

Those fields stay in the SNAPSHOT (``snapshot``) for the record, the draw strata and the scorer.

**The pole snapshot.** A contradict re-run keeps ``dismissed_spurious`` and REPLACES ``pole_claims``
under it (``ON CONFLICT (ttype, dedupe_key) DO UPDATE SET pole_claims = EXCLUDED.pole_claims`` — plan
probe P4.5, executed). A verdict is about the poles it was shown, so every record carries
``pole_hash`` and the writeback refuses to dismiss a tension whose live poles hash differently.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import text

QUOTE_MAX = 600
VALUE_MAX = 200


def pole_hash(pole_claims: list[str] | tuple[str, ...]) -> str:
    """Order-free identity of a tension's poles (the upsert may write the same pair either way)."""
    canon = json.dumps(sorted(str(c) for c in pole_claims), separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Pole:
    claim_id: str
    entity_name: str
    attribute: str
    value_raw: str
    value_norm: Any
    modality: str
    polarity: str
    scope: Any
    language: str
    quote: str
    # record-only (never in the model payload)
    doc_id: str
    source_type: str


@dataclass(frozen=True)
class TensionPack:
    tension_id: str
    ttype: str
    pole_claims: tuple[str, ...]
    poles: tuple[Pole, ...]
    # record-only
    same_document: bool
    engine_rationale: str

    @property
    def pole_hash(self) -> str:
        return pole_hash(self.pole_claims)


_TENSION_SQL = text(
    "SELECT tension_id::text AS tension_id, ttype::text AS ttype, pole_claims, engine_rationale"
    " FROM km.tensions WHERE tension_id = CAST(:t AS uuid)"
)
_POLE_SQL = text(
    "SELECT c.claim_id, e.canonical_name AS entity_name, c.attribute_surface AS attribute,"
    " c.value_raw, c.value_norm, c.modality::text AS modality, c.polarity, c.scope, c.language,"
    " c.quote, c.doc_id::text AS doc_id, c.source_type::text AS source_type"
    " FROM km.claims c JOIN km.entities e ON e.entity_id = c.entity_id"
    " WHERE c.claim_id = :c"
)


class PackError(LookupError):
    """A tension or one of its poles could not be read; the tension is not scorable."""


def build_pack(conn, tension_id: str) -> TensionPack:
    t = conn.execute(_TENSION_SQL, {"t": str(tension_id)}).mappings().one_or_none()
    if t is None:
        raise PackError(f"unknown tension {tension_id}")
    poles = []
    for cid in t["pole_claims"]:
        r = conn.execute(_POLE_SQL, {"c": cid}).mappings().one_or_none()
        if r is None:
            raise PackError(f"tension {tension_id}: pole claim {cid} not found")
        poles.append(
            Pole(
                claim_id=r["claim_id"],
                entity_name=r["entity_name"] or "",
                attribute=r["attribute"] or "",
                value_raw=(r["value_raw"] or "")[:VALUE_MAX],
                value_norm=r["value_norm"],
                modality=r["modality"],
                polarity=r["polarity"],
                scope=r["scope"] or {},
                language=r["language"],
                quote=(r["quote"] or "")[:QUOTE_MAX],
                doc_id=r["doc_id"],
                source_type=r["source_type"],
            )
        )
    if len(poles) != 2:
        raise PackError(f"tension {tension_id}: {len(poles)} poles (expected 2)")
    return TensionPack(
        tension_id=t["tension_id"],
        ttype=t["ttype"],
        pole_claims=tuple(t["pole_claims"]),
        poles=tuple(poles),
        same_document=poles[0].doc_id == poles[1].doc_id,
        engine_rationale=t["engine_rationale"] or "",
    )


_MODEL_POLE_FIELDS = (
    "entity_name",
    "attribute",
    "value_raw",
    "value_norm",
    "modality",
    "polarity",
    "scope",
    "language",
    "quote",
)


SCRIPT_CROSS = "cross"
SCRIPT_OTHER = "other"


def pair_script(pack: TensionPack) -> str:
    """The certificate-scope script of a pair: the shared script of BOTH poles' languages
    (``km.common.lang.script_of_code``), ``cross`` when they differ, ``other`` when either pole's
    language has no script (``und`` / ``mixed``). Record-only; never in the model payload."""
    from km.common.lang import script_of_code

    a, b = (script_of_code(p.language) for p in pack.poles)
    if a is None or b is None:
        return SCRIPT_OTHER
    return str(a) if a == b else SCRIPT_CROSS


def model_payload(
    pack: TensionPack, *, fields: tuple[str, ...] = _MODEL_POLE_FIELDS
) -> dict[str, Any]:
    """The one object per tension the model is sent. Record-only fields never appear here.
    ``fields`` = the pack variant's pole fields (``TensionConfig.model_pole_fields``)."""
    return {
        "id": pack.tension_id,
        "tension_type": pack.ttype,
        "claim_a": {k: getattr(pack.poles[0], k) for k in fields},
        "claim_b": {k: getattr(pack.poles[1], k) for k in fields},
    }


def build_messages(
    batch: list[TensionPack],
    *,
    system_prompt: str,
    fields: tuple[str, ...] = _MODEL_POLE_FIELDS,
) -> list[dict]:
    body = json.dumps([model_payload(p, fields=fields) for p in batch], ensure_ascii=False)
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": body},
    ]


def snapshot(pack: TensionPack) -> dict[str, Any]:
    d = asdict(pack)
    d["pole_claims"] = list(pack.pole_claims)
    d["poles"] = [asdict(p) for p in pack.poles]
    d["pole_hash"] = pack.pole_hash
    d["pair_script"] = pair_script(pack)
    return d


def from_snapshot(d: dict[str, Any]) -> TensionPack:
    return TensionPack(
        tension_id=d["tension_id"],
        ttype=d["ttype"],
        pole_claims=tuple(d["pole_claims"]),
        poles=tuple(Pole(**p) for p in d["poles"]),
        same_document=bool(d["same_document"]),
        engine_rationale=d.get("engine_rationale", ""),
    )
