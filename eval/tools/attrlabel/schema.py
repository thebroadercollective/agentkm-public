"""The label kit's side of the cross-lane contract: an ADAPTER over lane s145-attrkey's record schema.

The contract itself is eval/tools/attrkey/schema.py (SCHEMA_VERSION attrkey-schema-1; LANE.06: written once, in
that module). This file only (1) loads a DRAW FILE through that module's own validators and maps each line into
the kit's frozen in-memory record, and (2) gives planted items the same shape. Nothing else in the kit reads a draw
field; the LABEL FILE going back is written by kit.py with that module's ``validate_label_line``, ``label_stamp``
and ``check_labels_cover_draw``.

DRAW LINE (attrkey.schema.DRAW_KEYS): pair_id ("p..."), lang, order, foreign, key, foreign_full, key_full; a side is
attrkey.schema.SIDE_KEYS: name, language (the language's English name, e.g. "Persian"), value_type, dimension (None
when the side's values carry no SI dimension), examples ({entity, value}; up to UNIT_EXAMPLES = 5 in foreign / key,
up to PANEL_EXAMPLES = 20 in the *_full sides of the check panel). The draw carries no score, method, split,
stratum, stage, row or key id (attrkey.schema's module text), and the kit's record has no field for any of them:
extra keys are refused by the draw validator and dropped by the model, so no renderer can show them.
No quote field exists (plan B3: "NO quote unless the pilot shows the labellers need one"); a test pins that, so no
quote matching exists in the kit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from attrkey import schema as AS
from pydantic import BaseModel, ConfigDict, Field, field_validator

LANGS = AS.LANGS
FIRST_ROUND_EXAMPLES = AS.UNIT_EXAMPLES
PANEL_EXAMPLES = AS.PANEL_EXAMPLES


class Example(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    entity: str = Field(min_length=1)
    value: str = Field(min_length=1)


class Side(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str = Field(min_length=1)
    language: str = Field(min_length=1)
    value_type: str = Field(min_length=1)
    dimension: str | None = None
    examples: tuple[Example, ...] = Field(min_length=1, max_length=PANEL_EXAMPLES)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("a property name is blank")
        return v


class PairRecord(BaseModel):
    """One pair as the kit holds it: the short sides of round 1 and the fuller sides of the check panel."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    pair_id: str = Field(min_length=1)
    lang: Literal["fa", "ru", "zh"]
    order: int = 0
    row: Side
    key: Side
    row_full: Side
    key_full: Side

    @field_validator("row", "key")
    @classmethod
    def _short(cls, v: Side) -> Side:
        if len(v.examples) > FIRST_ROUND_EXAMPLES:
            raise ValueError(f"a round-1 side carries at most {FIRST_ROUND_EXAMPLES} example facts")
        return v


class SchemaRefused(ValueError):
    """An input file the kit refuses (never silently repaired)."""


def side_dict(side: Side) -> dict[str, Any]:
    """A side in attrkey.schema.SIDE_KEYS order (for its validator and for a planted item's record)."""
    return {
        "name": side.name,
        "language": side.language,
        "value_type": side.value_type,
        "dimension": side.dimension,
        "examples": [{"entity": e.entity, "value": e.value} for e in side.examples],
    }


def pair_from_draw_line(obj: Any) -> PairRecord:
    """THE adapter: one attrkey draw line, validated by attrkey's own validator, as the kit's record."""
    AS.validate_draw_line(obj)
    return PairRecord(
        pair_id=obj["pair_id"],
        lang=obj["lang"],
        order=obj["order"],
        row=Side.model_validate(obj["foreign"]),
        key=Side.model_validate(obj["key"]),
        row_full=Side.model_validate(obj["foreign_full"]),
        key_full=Side.model_validate(obj["key_full"]),
    )


def load_draw(path: Path, name: str) -> tuple[list[PairRecord], str]:
    """Every pair of a draw file and the file's exact text. The whole file goes through attrkey.schema.draw_stamp
    first (every line valid, order 0..n-1 in file order, no repeated pair id); any fault refuses the file. Lines are
    split on LF only (attrkey.schema.split_lines, OI-740)."""
    text = Path(path).read_text(encoding="utf-8")
    try:
        AS.draw_stamp(name, text)
        recs = [pair_from_draw_line(json.loads(ln)) for ln in AS.split_lines(text)]
    except (AS.SchemaError, json.JSONDecodeError, ValueError) as e:
        raise SchemaRefused(
            f"draw {name}: not an {AS.SCHEMA_VERSION} draw file ({type(e).__name__})"
        ) from None
    return recs, text
