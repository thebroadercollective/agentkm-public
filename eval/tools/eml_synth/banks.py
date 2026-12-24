"""Fragment banks (DESIGN Rev 6 4.1): the word lists the generator fills with world slots. A bank is reviewed, not
owner-approved (R-142-44). Every line carries the language it is written in, so the lint reads each line in its own
language (VERIFY-fold-r5 D-6); the bank's declared list of capitalised common words is read by the bank review."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from eml_synth import refset
from eml_synth.world import World, key

SLOT = re.compile(r"\{([a-z_]+)\}")
SLOTS = frozenset(
    {"person", "recipient", "org", "place", "address", "recipient_address", "domain", "phone", "filename", "date",
     "time", "subject", "fact"}
)  # fmt: skip
#: the fields of a client_format line (a client's date or time form, REVIEW-r1 C-3), filled by chain.format_when
FORMAT_SLOTS = frozenset(
    {
        "wd_s",
        "wd_l",
        "d",
        "dd",
        "m",
        "mo",
        "mm",
        "mon_s",
        "mon_l",
        "y",
        "yy",
        "h",
        "hh",
        "h_ampm",
        "ampm",
    }
)
#: categories outside the design's 12 (R6 7: the 114-line basis): the per-client forms the fold moved out of code
EXTRA_CATS = ("client_format", "calendar", "client_prefix", "client_misc")


class BankLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    cat: str
    lang: str
    text: str
    reg: str | None = None
    client: str | None = None
    #: a sentence frame's fact attribute (REVIEW-r1 M-5): the frame words it, and its {org} names the fact's owner
    attr: str | None = None
    #: a greeting that agrees with its recipient's gender (REVIEW-r1 C-1); None fits every recipient
    gender: str | None = None


class Bank(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: str
    bank: str
    note: str = ""
    capitalised_common: list[str] = Field(default_factory=list)
    #: the word each fact attribute is written with in this language (the fact-key self-check reads it, M-5)
    attribute_words: dict[str, str] = Field(default_factory=dict)
    lines: list[BankLine]

    def get(self, line_id: str) -> BankLine:
        for x in self.lines:
            if x.id == line_id:
                return x
        raise KeyError(line_id)

    def of(self, cat: str, reg: str | None = None) -> list[BankLine]:
        return [
            x
            for x in self.lines
            if x.cat == cat and (reg is None or x.reg == reg) and x.lang == self.language
        ]


def load_bank(path: Path) -> Bank:
    b = Bank.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
    ids = [x.id for x in b.lines]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate bank line id")
    for x in b.lines:
        allowed = FORMAT_SLOTS if x.cat == "client_format" else SLOTS
        unknown = set(SLOT.findall(x.text)) - allowed
        if unknown:
            raise ValueError(f"{x.id}: unknown slot {sorted(unknown)}")
        if x.cat == "sentence" or (x.cat == "subject" and "{fact}" in x.text):
            if not x.attr or "{org}" not in x.text or x.attr not in b.attribute_words:
                raise ValueError(
                    f"{x.id}: a fact frame names its attribute and its owner's {{org}} (M-5)"
                )
            if b.attribute_words[x.attr].casefold() not in x.text.casefold():
                raise ValueError(f"{x.id}: the frame does not word its attribute {x.attr!r}")
    return b


def lint(bank: Bank, world: World) -> list[tuple[int, str]]:
    """3.9 (I4) L1 to L5 on every line, each under its own language; L5 against every group's surfaces and cores."""
    wk = [key(s.text) for s in refset.surfaces(world)] + [
        key(c) for e in world.entities for c in e.cores.values()
    ]
    cc = {lang: list(bank.capitalised_common) for lang in {x.lang for x in bank.lines}}
    tagged = [(x.lang, x.text) for x in bank.lines] + [
        (bank.language, w) for w in bank.attribute_words.values()
    ]
    return refset.bank_lint_tagged(tagged, world_keys=wk, capitalised_common=cc)


_TYPO_BAD = re.compile("[‐‑­​‍⁠﻿\x00-\x08\x0b-\x1f\x7f]")
_ZWNJ = "\u200c"


def _arabic_letter(ch: str) -> bool:
    o = ord(ch)
    arabic = (
        0x0600 <= o <= 0x06FF
        or 0x0750 <= o <= 0x077F
        or 0xFB50 <= o <= 0xFDFF
        or 0xFE70 <= o <= 0xFEFF
    )
    return arabic and unicodedata.category(ch).startswith("L")


def typography_fixed_point(text: str) -> bool:
    """3.3: no U+2010/2011, no soft hyphen, no zero-width except ZWNJ between two Arabic-script letters (Farsi writes
    it inside words), no C0 control other than tab and LF (VT and FF never emitted in P)."""
    if _TYPO_BAD.search(text):
        return False
    for i, ch in enumerate(text):
        if ch == _ZWNJ and not (
            0 < i < len(text) - 1 and _arabic_letter(text[i - 1]) and _arabic_letter(text[i + 1])
        ):
            return False
    return True
