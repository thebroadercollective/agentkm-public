"""Client transforms of the thread chain (DESIGN Rev 6 2.4) and the slot filler.

Every proper name is a slot filled from the email world (3.9 (I4)); fill() returns the text and the names[] records
of what it filled. The client conventions themselves are bank lines (written per language from each client's
documented convention); this module only places them: attribution then "> " lines re-wrapped at a seeded width in
display columns (Gmail plain), header block labels split into label and value runs (Outlook), and so on.
"""

from __future__ import annotations

import datetime
import random
import re
from dataclasses import dataclass, field
from typing import Any

from eml_synth.flowed import ATOMIC, cols
from eml_synth.world import World

SLOT = re.compile(r"\{([a-z_]+)\}")
NAME_SLOTS = frozenset(
    {
        "person",
        "recipient",
        "org",
        "place",
        "address",
        "recipient_address",
        "domain",
        "filename",
        "phone",
    }
)

#: RFC 5322 date-time names (the protocol's own, not a language's)
_RFC_WD = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_RFC_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
#: the reply and forward subject prefixes the clients write in EVERY interface language (RFC 5322 3.6.5's "Re: ");
#: Outlook's own localized prefixes are word-list lines (client_prefix), REVIEW-r1 m-7
REPLY_PREFIX = {"gmail": "Re: ", "thunderbird": "Re: ", "apple": "Re: "}
FORWARD_PREFIX = {"gmail": "Fwd: "}


@dataclass
class Fill:
    value: str
    entity: str | None = None
    attribute: str | None = None


@dataclass
class Slots:
    values: dict[str, Fill] = field(default_factory=dict)

    def with_(self, **kw: Fill) -> Slots:
        return Slots({**self.values, **kw})


def fill(text: str, slots: Slots, world_path: str) -> tuple[str, list[dict[str, Any]]]:
    names: list[dict[str, Any]] = []

    def rep(m: re.Match[str]) -> str:
        k = m.group(1)
        f = slots.values.get(k)
        if f is None:
            raise KeyError(f"slot {k} not filled")
        if k in NAME_SLOTS and f.entity is not None:
            names.append(
                {
                    "slot": k,
                    "value": f.value,
                    "entity_id": f.entity,
                    "attribute": f.attribute,
                    "world": world_path,
                }
            )
        return f.value

    return SLOT.sub(rep, text), names


@dataclass(frozen=True)
class When:
    """A sent moment: the RFC 5322 Date header and the localized body forms."""

    header: str
    y: int
    m: int
    d: int
    hh: int
    mm: int


def make_when(y: int, m: int, d: int, hh: int, mm: int, zone: str) -> When:
    """A sent moment with its RFC 5322 Date header (weekday computed, two-digit day, the given zone)."""
    wd = _RFC_WD[datetime.date(y, m, d).weekday()]
    return When(f"{wd}, {d:02d} {_RFC_MON[m - 1]} {y} {hh:02d}:{mm:02d}:00 {zone}", y, m, d, hh, mm)


def format_when(bank: Any, client: str, w: When) -> tuple[str, str]:
    """REVIEW-r1 C-3, m-7: the {date} and {time} a client writes in the bank's language, from the bank's own
    client_format lines (fmt-date-<client>, fmt-time-<client>) and calendar names; a language without them raises,
    never falls back to another language's form."""
    lines = {x.id: x.text for x in bank.lines if x.lang == bank.language}
    names = {k: v.split(" ") for k, v in lines.items() if k.startswith("cal-")}
    wd = datetime.date(w.y, w.m, w.d).weekday()
    f = {
        "wd_s": names["cal-wd-short"][wd] if "cal-wd-short" in names else "",
        "wd_l": names["cal-wd-long"][wd] if "cal-wd-long" in names else "",
        "mon_s": names["cal-mon-short"][w.m - 1] if "cal-mon-short" in names else "",
        "mon_l": names["cal-mon-long"][w.m - 1] if "cal-mon-long" in names else "",
        "d": str(w.d),
        "dd": f"{w.d:02d}",
        "m": str(w.m),
        "mo": f"{w.m:02d}",  # step 2: the two-digit month of numeric dates ({mm} is the minute)
        "y": str(w.y),
        "yy": f"{w.y % 100:02d}",
        "h": str(w.hh),
        "hh": f"{w.hh:02d}",
        "mm": f"{w.mm:02d}",
        "h_ampm": str(w.hh % 12 or 12),
        "ampm": names["cal-ampm"][w.hh >= 12] if "cal-ampm" in names else "",
    }

    def rep(text: str) -> str:
        def one(m: re.Match[str]) -> str:
            v = f[m.group(1)]
            if not v:
                raise KeyError(f"the bank has no calendar names for {{{m.group(1)}}}")
            return v

        return SLOT.sub(one, text)

    return rep(lines[f"fmt-date-{client}"]), rep(lines[f"fmt-time-{client}"])


def subject_prefix(bank: Any, client: str, kind: str) -> str:
    """The reply ("re") or forward ("fw") prefix ``client`` writes: the clients' fixed ones, else the bank's line."""
    fixed = (REPLY_PREFIX if kind == "re" else FORWARD_PREFIX).get(client)
    if fixed is not None:
        return fixed
    return next(x.text for x in bank.lines if x.id == f"pfx-{kind}-{client}")


def person_slots(world: World, pid: str, *, as_recipient: bool = False) -> dict[str, Fill]:
    p = world.entity(pid)
    org = world.entity(p.attributes["org"])
    addr = f"{p.attributes['email_local']}@{org.attributes['domain']}"
    if as_recipient:
        return {
            "recipient": Fill(p.canonical_name, p.id, "canonical_name"),
            "recipient_address": Fill(addr, p.id, "address"),
        }
    return {
        "person": Fill(p.canonical_name, p.id, "canonical_name"),
        "address": Fill(addr, p.id, "address"),
        "org": Fill(org.canonical_name, org.id, "canonical_name"),
        "domain": Fill(org.attributes["domain"], org.id, "domain"),
        # M-4 (d): the telephone is the person's world identifier, so the gate's arms test it
        "phone": Fill(p.identifiers["phone"], p.id, "identifier:phone"),
    }


def wrap_cols(text: str, width: int) -> list[str]:
    """Re-wrap one logical line at ``width`` display columns: cut after a space when the line has spaces, else by
    character; atomic tokens (sentinels, addresses) are never cut (2.4)."""
    if cols(text) <= width:
        return [text]
    out: list[str] = []
    rest = text
    while cols(rest) > width:
        w, i = 0, 0
        while i < len(rest) and w + cols(rest[i]) <= width:
            w += cols(rest[i])
            i += 1
        k = rest.rfind(" ", 0, i)
        if k > 0:
            cut = k
        else:
            cut = i
            for m in ATOMIC.finditer(rest):
                if m.start() < cut < m.end():
                    cut = m.start() if m.start() > 0 else m.end()
        out.append(rest[:cut].rstrip(" "))
        rest = rest[cut:].lstrip(" ")
    if rest:
        out.append(rest)
    return out


def gt_quote(lines: list[str], width: int) -> list[str]:
    """Gmail plain quoting: every line prefixed "> " after a re-wrap at the seeded width; a blank line is ">"."""
    out: list[str] = []
    for line in lines:
        if not line.strip():
            out.append(">")
            continue
        out += ["> " + x for x in wrap_cols(line, width - 2)]
    return out


def header_block_runs(block: str) -> list[tuple[str, str]]:
    """An Outlook header block bank line ("Label: value" lines) as (label, value) pairs; the label keeps its colon
    and any space before it (fr "De :")."""
    pairs: list[tuple[str, str]] = []
    for line in block.split("\n"):
        i = line.index(": ")
        pairs.append((line[: i + 1], line[i + 2 :]))
    return pairs


def seeded(*parts: object) -> random.Random:
    return random.Random(":".join(str(p) for p in parts))
