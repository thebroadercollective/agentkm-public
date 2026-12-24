"""The P rows of DESIGN Rev 6 2.2, built as whole messages from bank frames and world slots (step B1: the es group
and zh's P01, P02, P07, P09).

Each builder returns a Built: the wire bytes, and the gold record of 3.1 (segments with both quote layers, facts,
names, children, forwarded inner text, the recipe that recovers the intended text). Replies are built from their
ancestor's Built, so every quoted sentinel names the message where it was fresh.
"""

from __future__ import annotations

import hashlib
import html as _html
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any

from eml_synth import attach, mime
from eml_synth.banks import Bank
from eml_synth.chain import (
    Fill,
    Slots,
    When,
    fill,
    format_when,
    gt_quote,
    header_block_runs,
    make_when,
    person_slots,
    seeded,
    subject_prefix,
    wrap_cols,
)
from eml_synth.flowed import render_intended, write_flowed
from eml_synth.render import HtmlWriter, Seg, join, seg_records
from eml_synth.spec import LEGACY
from eml_synth.world import World


class RowRefused(ValueError):
    """A row cannot be written by the rules of 3.3 with this seed variant."""


@dataclass
class Built:
    key: str
    group: str
    lang: str
    row: str
    raw: bytes
    record: dict[str, Any]
    #: the intended logical lines (text/plain) or the HTML blocks a reply re-renders
    lines: list[str] = field(default_factory=list)
    blocks: list[tuple[str, Any]] = field(default_factory=list)
    segs: list[Seg] = field(default_factory=list)
    when: When | None = None
    subject: str = ""
    sender: str = ""
    recipient: str = ""
    #: the bank lines this message used (a reply seeds its own set with them, REVIEW-r1 M-5)
    frames: set[str] = field(default_factory=set)


#: the sent moments (3.7: a near-midnight positive offset and a two-digit year with a zone name included) as
#: (y, m, d, hh, mm, zone); zone None is the group's own offset (REVIEW-r1 m-8: zh messages are sent at +0800).
_WHEN: dict[str, tuple[int, int, int, int, int, str | None]] = {
    "P01": (2026, 11, 3, 9, 15, None),
    "P02": (2026, 11, 4, 18, 42, None),
    "P03": (2026, 11, 5, 11, 5, None),
    "P04": (2026, 11, 6, 6, 0, "+0000"),
    "P05": (2026, 11, 7, 0, 30, "+0900"),
    "P06": (2026, 11, 9, 10, 20, None),
    "P07": (2026, 11, 10, 8, 1, None),
    "P08": (2026, 11, 10, 12, 30, None),
    "P09": (2026, 11, 11, 21, 14, None),
    "P10": (2026, 11, 12, 9, 0, None),
    "P11": (2026, 11, 12, 19, 45, None),
    "P13": (2026, 11, 13, 13, 13, None),
    "P14": (2026, 11, 13, 16, 50, None),
    "P15": (2026, 11, 16, 9, 40, None),
}
#: the sender's own offset, by LANGUAGE (es and zh are groups of one language; Other's five each have their own;
#: November, so no daylight saving: Tehran +0330, Lisbon +0000, Riyadh +0300).
GROUP_ZONE = {"es": "+0100", "zh": "+0800", "fa": "+0330", "de": "+0100", "fr": "+0100", "it": "+0100",
              "pt": "+0000", "ar": "+0300"}  # fmt: skip

#: DESIGN 3.3 (O1): a windows-1256 cell writes Arabic yeh and no Persian digit (cp1256 has neither U+06CC nor
#: U+06F0..U+06F9); the fold is one code point for one, so every offset of the intended text holds.
_CP1256_FOLD = str.maketrans({"\u06cc": "\u064a", **{chr(0x06F0 + i): str(i) for i in range(10)}})


def legacy_fold(text: str, charset: str) -> str:
    """The text a legacy cell writes: windows-1256 folds Farsi yeh and Persian digits; every other charset as is."""
    return text.translate(_CP1256_FOLD) if charset.lower() == "windows-1256" else text


def when_of(g: Group, row: str) -> When:
    if row == "P12":
        return When("3 Nov 26 23:30 PST", 2026, 11, 3, 23, 30)
    y, m, d, hh, mm, zone = _WHEN[row]
    return make_when(y, m, d, hh, mm, zone or GROUP_ZONE[g.lang])


def at(g: Group, y: int, m: int, d: int, hh: int, mm: int) -> When:
    """A moment of an earlier hop or an inner message, in the group's own zone."""
    return make_when(y, m, d, hh, mm, GROUP_ZONE[g.lang])


class Group:
    """One group's build context: its bank, its world entities and a deterministic fact allocator."""

    def __init__(
        self,
        group: str,
        lang: str,
        bank: Bank,
        world: World,
        world_path: str,
        world_sha: str,
        variant: int = 0,
    ):
        self.group, self.lang, self.bank, self.world = group, lang, bank, world
        self.world_path, self.world_sha, self.variant = world_path, world_sha, variant
        # Other holds five languages: a build takes the entities whose core is in its language (anchors stay
        # inside a language, spec.OTHER_SPLIT); a one-language group takes all of its own
        mine = [
            e for e in world.entities if e.group == group and (group != "other" or lang in e.cores)
        ]
        self.persons = [e.id for e in mine if e.kind == "person"]
        self.orgs = [e.id for e in mine if e.kind == "org"]
        self.place = next(e.id for e in mine if e.kind == "place")
        self._facts = [f for f in world.facts if f.entity_id in {e.id for e in mine}]
        self._taken: set[str] = set()

    def unused_fact(self, attr: str, sender: str) -> Any:
        """M-5: the first unused fact with this attribute, the counterpart organisation's before the sender's own;
        None when every owner's fact of this attribute is taken (one fact per (entity, attribute))."""
        own = self.world.entity(sender).attributes.get("org")
        for o in [x for x in self.orgs if x != own] + [x for x in self.orgs if x == own]:
            for f in self._facts:
                if f.entity_id == o and f.attribute == attr and f.fact_id not in self._taken:
                    return f
        return None

    def take(self, f: Any) -> None:
        self._taken.add(f.fact_id)

    def reserve(self, prior: list[Built]) -> None:
        """Mark every fact an earlier set of this group already carries (body, forwarded, children) as taken, so a
        continuation never writes one of them fresh again (one fact per (entity, attribute), 3.9 (b))."""
        for b in prior:
            r = b.record
            fs = [*r["facts"], *(f for fw in r["forwarded"] for f in fw["facts"])]
            fs += [
                f
                for c in [*r["children"], *(c for fw in r["forwarded"] for c in fw["children"])]
                for f in c["facts"]
            ]
            self._taken.update(f["fact_id"] for f in fs)

    def taken_ids(self) -> set[str]:
        return set(self._taken)

    def rnd(self, row: str) -> Any:
        return seeded("eml-synth", self.group, self.lang, row, self.variant)

    def base_slots(self, sender: str, recipient: str, when: When) -> Slots:
        s = {
            **person_slots(self.world, sender),
            **person_slots(self.world, recipient, as_recipient=True),
        }
        place = self.world.entity(self.place)
        s["place"] = Fill(place.canonical_name, place.id, "canonical_name")
        return Slots(s)


# ---------------------------------------------------------------- text pieces
@dataclass
class Text:
    text: str
    names: list[dict[str, Any]]
    facts: list[Any]


def line(g: Group, line_id: str, slots: Slots, facts: list[Any] | None = None) -> Text:
    x = g.bank.get(line_id)
    fs = list(facts or [])
    sl = slots
    if "{fact}" in x.text:
        if not fs:
            raise RowRefused(f"{line_id} needs a fact")
        sl = slots.with_(fact=Fill(fs[0].sentinel))
    t, names = fill(x.text, sl, g.world_path)
    return Text(t, names, fs[:1] if "{fact}" in x.text else [])


def pick(
    g: Group, rnd: Any, cat: str, reg: str | None, used: set[str], recipient: str | None = None
) -> str:
    """A line of ``cat`` not yet used; a greeting agrees with its recipient's gender when the line has one (C-1)."""
    gender = g.world.entity(recipient).attributes.get("gender") if recipient else None

    def fits(x: Any) -> bool:
        return x.id not in used and (x.gender is None or x.gender == gender)

    cands = [x.id for x in g.bank.of(cat, reg) if fits(x)]
    if not cands:
        cands = [x.id for x in g.bank.of(cat, None) if fits(x)]
    if not cands:
        raise RowRefused(f"bank has no unused {cat} line")
    lid = rnd.choice(cands)
    used.add(lid)
    return lid


def fact_frame(g: Group, lid: str, slots: Slots) -> Text | None:
    """M-5: fill a typed fact frame: a fact whose attribute is the frame's, and the frame's {org} is that fact's
    owner (so the sentence names the entity and words the attribute its key says). None: no fact left for it."""
    x = g.bank.get(lid)
    sender = slots.values["person"].entity
    assert x.attr is not None and sender is not None
    f = g.unused_fact(x.attr, sender)
    if f is None:
        return None
    g.take(f)
    org = g.world.entity(f.entity_id)
    sl = slots.with_(fact=Fill(f.sentinel), org=Fill(org.canonical_name, org.id, "canonical_name"))
    t, names = fill(x.text, sl, g.world_path)
    return Text(t, names, [f])


def fact_line(g: Group, rnd: Any, reg: str, slots: Slots, used: set[str]) -> Text:
    """A sentence frame of ``reg`` not yet used whose attribute still has a fact, filled by fact_frame."""
    sender = slots.values["person"].entity
    assert sender is not None
    cands = [
        x.id
        for x in g.bank.of("sentence", reg)
        if x.id not in used and x.attr and g.unused_fact(x.attr, sender) is not None
    ]
    if not cands:
        raise RowRefused(f"no {reg} sentence frame has a fact left")
    lid = rnd.choice(cands)
    used.add(lid)
    t = fact_frame(g, lid, slots)
    assert t is not None
    return t


def subject_fact(g: Group, slots: Slots) -> Text:
    t = fact_frame(g, "subj-1", slots)
    if t is None:
        raise RowRefused("no fact left for the subject frame")
    return t


def client_line(g: Group, lid: str, slots: Slots, client: str, when: When) -> Text:
    """A client line (attribution, header block) with the {date} and {time} that client writes (C-3, m-7)."""
    d, t = format_when(g.bank, client, when)
    return line(g, lid, slots.with_(date=Fill(d), time=Fill(t)))


def fillers(g: Group, reg: str, used: set[str]) -> list[str]:
    """C-2: fillers of the message's register or of none."""
    return [
        x.id
        for x in g.bank.lines
        if x.cat == "filler" and x.lang == g.lang and x.reg in (reg, None) and x.id not in used
    ]


def pick_filler(g: Group, rnd: Any, reg: str, used: set[str]) -> str:
    cands = fillers(g, reg, used)
    if not cands:
        raise RowRefused(f"no {reg} filler left")
    lid = rnd.choice(cands)
    used.add(lid)
    return lid


def paragraph(
    g: Group, rnd: Any, reg: str, slots: Slots, used: set[str], nfacts: int, lo: int, hi: int
) -> Text:
    """One paragraph (no line break inside) of ``nfacts`` fact sentences then fillers, lo..hi code points."""
    sep = "" if g.lang == "zh" else " "
    parts: list[Text] = []
    for _ in range(nfacts):
        parts.append(fact_line(g, rnd, reg, slots, used))
    while len(sep.join(p.text for p in parts)) < lo:
        cands = fillers(g, reg, used)
        if not cands:
            raise RowRefused("not enough filler for the paragraph length")
        lid = rnd.choice(cands)
        used.add(lid)
        parts.insert(rnd.randrange(1, len(parts) + 1), line(g, lid, slots))
    text = sep.join(p.text for p in parts)
    if len(text) > hi:
        raise RowRefused(f"paragraph {len(text)} > {hi}")
    return Text(text, [n for p in parts for n in p.names], [f for p in parts for f in p.facts])


# ---------------------------------------------------------------- records
def _headers(
    b_from: str,
    b_to: str,
    when: When,
    subject_header: str,
    mid: str,
    irt: str | None,
    refs: str | None,
) -> list[tuple[str, str]]:
    h = [
        ("From", b_from),
        ("To", b_to),
        ("Subject", subject_header),
        ("Date", when.header),
        ("Message-ID", mid),
    ]
    if irt:
        h.append(("In-Reply-To", irt))
    if refs:
        h.append(("References", refs))
    return h


def _expect_headers(raw: bytes) -> dict[str, str]:
    """3.7: the values eml.py stores — str(header).strip() under email.policy.default — recorded by applying that
    convention to the generator's own written header (standard library, not km code)."""
    import email
    import email.policy

    msg = email.message_from_bytes(raw, policy=email.policy.default)
    out: dict[str, str] = {}
    for name in ("From", "Date", "Subject", "Message-ID", "In-Reply-To"):
        v = msg.get(name)
        if v is not None:
            out[name.lower().replace("-", "_")] = str(v).strip()
    return out


def _doc_date(when: When) -> str | None:
    try:
        return parsedate_to_datetime(when.header).date().isoformat()
    except (TypeError, ValueError):
        return None


def _fact_records(
    text: str, facts: list[Any], origin: dict[str, str], region_of: dict[str, str]
) -> list[dict[str, Any]]:
    out = []
    for f in facts:
        k = text.find(f.sentinel)
        if k < 0 or text.find(f.sentinel, k + 1) >= 0:
            raise RowRefused(f"sentinel {f.sentinel} not exactly once")
        out.append(
            {
                "fact_id": f.fact_id,
                "sentinel": f.sentinel,
                "start": k,
                "end": k + len(f.sentinel),
                "region": region_of.get(f.fact_id, "body"),
                "origin_message_key": origin.get(f.fact_id),
                "entity_id": f.entity_id,
                "attribute": f.attribute,
                "value": f.value,
            }
        )
    return out


def _spans(segs: list[Seg], spans: list[tuple[int, int]], layer: str) -> list[list[int]]:
    out: list[list[int]] = []
    for s, (a, b) in zip(segs, spans, strict=True):
        if getattr(s, layer) is True:
            if out and out[-1][1] >= a - 2:
                out[-1][1] = b
            else:
                out.append([a, b])
    return out


@dataclass
class Body:
    """What a row builder hands to finish(): the MIME tree, where the body leaf is, and the gold of the body."""

    part: mime.Part
    leaf_path: list[int]
    boundaries: list[str]
    body_cte: str
    body_charset: str
    content_type: str  # text/plain | text/html
    segs: list[Seg]
    seps: list[str] | None = None  # text/plain
    flowed: str = "none"  # none | delsp_no | delsp_yes
    wire_text: str | None = None  # flowed: the wire text
    writer: HtmlWriter | None = None  # text/html
    must_not_appear_ruled: list[str] = field(default_factory=list)
    children: list[dict[str, Any]] = field(default_factory=list)
    forwarded: list[dict[str, Any]] = field(default_factory=list)


def finish(
    g: Group,
    row: str,
    *,
    sender: str,
    recipient: str,
    subject: Text,
    subject_how: str,
    body: Body,
    facts: list[Any],
    names: list[dict[str, Any]],
    origin: dict[str, str] | None = None,
    region_of: dict[str, str] | None = None,
    ancestor: Built | None = None,
    reply_prefix: str = "",
    lines: list[str] | None = None,
    blocks: list[tuple[str, Any]] | None = None,
    extra_to: list[str] | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    frames: set[str] | None = None,
) -> Built:
    when = when_of(g, row)
    key = f"eml-synth/{g.group}/{g.lang}/{row}"
    sl = person_slots(g.world, sender)
    rls = [person_slots(g.world, x, as_recipient=True) for x in [recipient, *(extra_to or [])]]
    mid_hash = hashlib.sha256(f"{key}:{g.variant}".encode()).hexdigest()[:16]
    mid = f"<{mid_hash}.{row.lower()}@{sl['domain'].value}>"
    subj_text = reply_prefix + subject.text
    irt = ancestor.record["expect"]["headers"]["message_id"] if ancestor else in_reply_to
    refs = references if references is not None else irt
    h = _headers(
        mime.address(sl["person"].value, sl["address"].value),
        ", ".join(mime.address(x["recipient"].value, x["recipient_address"].value) for x in rls),
        when,
        mime.encode_word(subj_text, subject_how),
        mid,
        irt,
        refs,
    )
    raw = mime.render_message(h, body.part)
    names_all = (
        names
        + subject.names
        + [
            {
                "slot": "header_from",
                "value": sl["person"].value,
                "entity_id": sender,
                "attribute": "canonical_name",
                "world": g.world_path,
            },
            {
                "slot": "header_from",
                "value": sl["address"].value,
                "entity_id": sender,
                "attribute": "address",
                "world": g.world_path,
            },
            *[
                {
                    "slot": "header_to",
                    "value": rl[k].value,
                    "entity_id": rid,
                    "attribute": a,
                    "world": g.world_path,
                }
                for rid, rl in zip([recipient, *(extra_to or [])], rls, strict=True)
                for k, a in (("recipient", "canonical_name"), ("recipient_address", "address"))
            ],
            {
                "slot": "message_id",
                "value": sl["domain"].value,
                "entity_id": sl["domain"].entity,
                "attribute": "domain",
                "world": g.world_path,
            },
        ]
    )
    intended_headers = {
        "subject": subj_text,
        "from": [sl["person"].value, sl["address"].value],
        "to": [[x["recipient"].value, x["recipient_address"].value] for x in rls],
        "message_id": mid,
        "in_reply_to": irt,
        "references": refs,
        "date_local": f"{when.y:04d}-{when.m:02d}-{when.d:02d}",
    }
    expect: dict[str, Any] = {
        "route": "eml",
        "headers": _expect_headers(raw),
        "doc_date": _doc_date(when),
        "encoding": body.body_charset,
        "content_type": body.content_type,
        "measured_language": None,
        "outcome_class": "recover",
    }
    if body.content_type == "text/plain":
        j = join(body.segs, body.seps or [])
        intended = j.text + "\n"
        seg_rec = seg_records(body.segs, j.spans)
        expect["body_text"] = intended
        frame_text, spans = intended, j.spans
    else:
        w = body.writer
        assert w is not None
        texts, spans = w.segment_texts(len(body.segs))
        for s, t in zip(body.segs, texts, strict=True):
            s.text = t
        seg_rec = seg_records(body.segs, spans)
        frame_text = w.oracle()
        expect["html"] = {
            "visible_segments": list(w.runs),
            "separators": list(w.seps),
            "must_not_appear_ruled": [*w.style_script, *body.must_not_appear_ruled],
            "hidden_unruled": list(w.hidden),
            "oracle_text": frame_text,
        }
    expect["quoted_spans_ruled"] = _spans(body.segs, spans, "ruled_quoted")
    expect["quoted_spans_ideal"] = _spans(body.segs, spans, "ideal_quoted")
    rec: dict[str, Any] = {
        "message_key": key,
        "tranche": "P",
        "file": f"eval/synthetic-run/docs/eml-synth/{g.group}/{g.lang}-{row}.eml",
        "file_sha256": hashlib.sha256(raw).hexdigest(),
        "group": g.group,
        "language": g.lang,
        "row": row,
        "seed": f"eml-synth:{g.group}:{g.lang}:{row}:{g.variant}",
        "variant": g.variant,
        "generator_sha": None,
        "world_ref": {"path": g.world_path, "sha256": g.world_sha},
        "ancestor_key": ancestor.key if ancestor else None,
        "expect": expect,
        "hostile_by_design": None,
        "recipe": {
            "charset": body.body_charset,
            "cte": body.body_cte,
            "flowed": body.flowed,
            "html": "reference_reader" if body.content_type == "text/html" else "none",
            "leaf_path": body.leaf_path,
            "boundaries": body.boundaries,
            "wire_text": body.wire_text,
            "headers": intended_headers,
            "alt_tokens": [t for t in body.must_not_appear_ruled if t.startswith("TXT-")],
        },
        "segments": seg_rec,
        "facts": _fact_records(frame_text, facts, origin or {}, region_of or {}),
        "names": names_all,
        "children": body.children,
        "forwarded": body.forwarded,
    }
    return Built(
        key=key,
        group=g.group,
        lang=g.lang,
        row=row,
        raw=raw,
        record=rec,
        lines=lines or [],
        blocks=blocks or [],
        segs=body.segs,
        when=when,
        subject=subject.text,
        sender=sender,
        recipient=recipient,
        frames=set(frames or ()) - (ancestor.frames if ancestor else set()),  # its own lines only
    )


def boundary(g: Group, row: str, n: int) -> str:
    return (
        "eml-"
        + hashlib.sha256(f"{g.group}:{g.lang}:{row}:{g.variant}:{n}".encode()).hexdigest()[:24]
    )


def child_record(
    name: str, ctype: str, payload: bytes, route: str, handoff: str, facts: list[Any]
) -> dict[str, Any]:
    return {
        "child_key": hashlib.sha256(payload).hexdigest()[:16],
        "filename": name,
        "content_type": ctype,
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "expect": {"route": route, "handoff": handoff},
        "facts": [
            {
                "fact_id": f.fact_id,
                "sentinel": f.sentinel,
                "entity_id": f.entity_id,
                "attribute": f.attribute,
                "value": f.value,
            }
            for f in facts
        ],
    }


# ---------------------------------------------------------------- shared shapes
def plain_new(
    g: Group,
    row: str,
    reg: str,
    sender: str,
    recipient: str,
    *,
    para_lo: int,
    para_hi: int,
    nfacts: int,
    signature: bool,
    disclaimer: bool,
    used: set[str] | None = None,
) -> tuple[list[Seg], list[str], list[Any], list[dict[str, Any]], list[str]]:
    """greeting, ONE paragraph, closing [, "-- " + signature] [, own-language disclaimer] as segments."""
    rnd = g.rnd(row)
    used = used if used is not None else set()
    slots = g.base_slots(sender, recipient, when_of(g, row))
    greet = line(g, pick(g, rnd, "greeting", reg, used, recipient), slots)
    para = paragraph(g, rnd, reg, slots, used, nfacts, para_lo, para_hi)
    close = line(g, pick(g, rnd, "closing", reg, used), slots)
    segs = [Seg(greet.text, "fresh"), Seg(para.text, "fresh"), Seg(close.text, "fresh")]
    names = greet.names + para.names + close.names
    if signature:
        sig = line(g, pick(g, rnd, "signature", None, used), slots)
        segs.append(Seg("-- \n" + sig.text, "signature", region="signature"))
        names += sig.names
    else:
        nm, nn = fill("{person}", slots, g.world_path)
        segs.append(Seg(nm, "signature", region="signature"))
        names += nn
    if disclaimer:
        cands = [x.id for x in g.bank.of("disclaimer") if x.lang == g.lang and x.id not in used]
        lid = rnd.choice(cands)
        used.add(lid)
        d = line(g, lid, slots)
        segs.append(Seg(d.text, "disclaimer", region="disclaimer"))
    seps = ["\n\n"] * (len(segs) - 1)
    text_lines = join(segs, seps).text.split("\n")
    return segs, seps, para.facts, names, text_lines


def subject_line(
    g: Group, rnd: Any, slots: Slots, used: set[str], *, non_ascii: bool = False
) -> Text:
    """A subject frame without a fact; ``non_ascii`` (a row that declares an RFC 2047 encoded subject, REVIEW-r1
    M-2) takes only a frame whose filled text is not ASCII, and refuses the row when none is left."""
    cands = [x.id for x in g.bank.of("subject") if x.id not in used and "{fact}" not in x.text]
    rnd.shuffle(cands)
    for lid in cands:
        t = line(g, lid, slots)
        if non_ascii and t.text.isascii():
            continue
        used.add(lid)
        return t
    raise RowRefused("no subject frame fits (an encoded subject needs a non-ASCII one)")


# ---------------------------------------------------------------- the rows
def p01(g: Group) -> Built:
    """New formal message sent to TWO people (2.2: the ancestor of P07 from the first and P15 from the second); ONE
    paragraph of 200 to 300 code points holding the sentinels both replies quote (m-4: no second fact sentence)."""
    s, r, r2 = g.persons[0], g.persons[1], g.persons[2]
    used: set[str] = set()
    segs, seps, facts, names, lines = plain_new(
        g,
        "P01",
        "formal",
        s,
        r,
        para_lo=200,
        para_hi=300,
        nfacts=4 if g.lang == "zh" else 1,
        signature=True,
        disclaimer=True,
        used=used,
    )
    text = join(segs, seps).text + "\n"
    subj = subject_line(g, g.rnd("P01s"), g.base_slots(s, r, when_of(g, "P01")), used)
    leaf = mime.Leaf("text/plain", text.encode("utf-8"), "8bit", {"charset": "utf-8"})
    body = Body(leaf, [], [], "8bit", "utf-8", "text/plain", segs, seps)
    return finish(g, "P01", sender=s, recipient=r, subject=subj, subject_how="B", body=body, facts=facts, names=names,
                  lines=text.rstrip("\n").split("\n"), extra_to=[r2], frames=used)  # fmt: skip


def p02(g: Group) -> Built:
    """Thunderbird new message, legacy charset, format=flowed (DelSp=no; zh DelSp=yes), RFC 2047 Q subject."""
    s, r = g.persons[1], g.persons[0]
    rnd = g.rnd("P02")
    used: set[str] = set()
    slots = g.base_slots(s, r, when_of(g, "P02"))
    greet = line(g, pick(g, rnd, "greeting", "informal", used, r), slots)
    para = paragraph(g, rnd, "informal", slots, used, 2, 150 if g.lang != "zh" else 90, 400)
    close = line(g, pick(g, rnd, "closing", "informal", used), slots)
    nm, nn = fill("{person}", slots, g.world_path)
    charset = LEGACY[g.lang][0]
    for t in (greet, para, close):  # O1: what the legacy cell writes is what the gold holds
        t.text = legacy_fold(t.text, charset)
        for n in t.names:
            n["value"] = legacy_fold(n["value"], charset)
    nm = legacy_fold(nm, charset)
    for n in nn:
        n["value"] = legacy_fold(n["value"], charset)
    logical = [(0, greet.text), (0, ""), (0, para.text), (0, ""), (0, close.text), (0, nm)]
    if any(c[:1] in (">", " ") for _d, c in logical):  # 3.3 MINOR-10 (n-5): refused, never stuffed
        raise RowRefused("P02: a flowed logical line starts with '>' or a space")
    delsp = g.lang == "zh"
    width = rnd.randrange(72, 79)
    wire = write_flowed(logical, width=width, delsp=delsp)
    cte = "7bit" if g.lang == "en" else "8bit"
    params = {"charset": charset, "format": "flowed"}
    if delsp:
        params["delsp"] = "yes"
    leaf = mime.Leaf("text/plain", wire.encode(charset), cte, params)
    segs = [
        Seg(greet.text, "fresh"),
        Seg(para.text, "fresh"),
        Seg(close.text, "fresh"),
        Seg(nm, "signature", region="signature"),
    ]
    seps = ["\n\n", "\n\n", "\n"]
    if join(segs, seps).text + "\n" != render_intended(logical):
        raise RowRefused("P02 segments do not render the logical lines")
    subj = subject_line(
        g, rnd, slots, used, non_ascii=True
    )  # M-2: P02 declares an RFC 2047 Q subject
    body = Body(
        leaf,
        [],
        [],
        cte,
        charset,
        "text/plain",
        segs,
        seps,
        flowed="delsp_yes" if delsp else "delsp_no",
        wire_text=wire,
    )
    return finish(g, "P02", sender=s, recipient=r, subject=subj, subject_how="Q", body=body, facts=para.facts,
                  names=greet.names + para.names + close.names + nn, lines=[c for _d, c in logical], frames=used)  # fmt: skip


def _html_blocks(
    w: HtmlWriter, segs: list[Seg], blocks: list[tuple[str, Any]], base: Seg | None = None
) -> None:
    """Write blocks: ("p", text) one <p>; ("lines", [text, ...]) one <p> with <br>; ("table", [[cell, ...], ...])."""
    for kind, val in blocks:
        seg = base if base is not None else Seg("", "fresh")
        if kind == "p":
            segs.append(
                Seg(
                    "",
                    seg.kind,
                    seg.origin_hop,
                    seg.ruled_quoted,
                    seg.ideal_quoted,
                    seg.region,
                    seg.origin_message,
                )
            )
            w.open("p")
            w.text(val, len(segs) - 1)
            w.close("p")
        elif kind == "lines":
            segs.append(
                Seg(
                    "",
                    seg.kind,
                    seg.origin_hop,
                    seg.ruled_quoted,
                    seg.ideal_quoted,
                    seg.region,
                    seg.origin_message,
                )
            )
            w.open("p")
            for i, t in enumerate(val):
                if i:
                    w.br()
                w.text(t, len(segs) - 1)
            w.close("p")
        elif kind == "table":
            segs.append(
                Seg(
                    "",
                    seg.kind,
                    seg.origin_hop,
                    seg.ruled_quoted,
                    seg.ideal_quoted,
                    seg.region,
                    seg.origin_message,
                )
            )
            w.open("table", 'border="1" cellpadding="4"')
            for row in val:
                w.open("tr")
                for c in row:
                    w.open("td")
                    w.text(c, len(segs) - 1)
                    w.close("td")
                w.close("tr")
            w.close("table")


def _plain_of_blocks(blocks: list[tuple[str, Any]]) -> str:
    out: list[str] = []
    for kind, val in blocks:
        if kind == "p":
            out.append(val)
        elif kind == "lines":
            out.append("\n".join(val))
        else:
            out.append("\n".join(" | ".join(r) for r in val))
    return "\n\n".join(out) + "\n"


def _alt_token(g: Group, row: str) -> str:
    return (
        "TXT-" + hashlib.sha256(f"{g.group}{g.lang}{row}alt".encode()).hexdigest()[:8].upper() + "Q"
    )


def p03(g: Group) -> Built:
    """multipart/alternative, base64 HTML with a table fact and ONE <p> of 200-300 code points (P08's quote)."""
    s, r = g.persons[2 % len(g.persons)], g.persons[1]
    rnd = g.rnd("P03")
    used: set[str] = set()
    slots = g.base_slots(s, r, when_of(g, "P03"))
    greet = line(g, pick(g, rnd, "greeting", "formal", used, r), slots)
    para = paragraph(g, rnd, "formal", slots, used, 1, 200, 300)
    subj_cell = subject_fact(g, slots)
    tfact = subj_cell.facts[0]
    notif = line(g, pick(g, rnd, "notification", None, used), slots)
    close = line(g, pick(g, rnd, "closing", "formal", used), slots)
    sig = line(g, pick(g, rnd, "signature", None, used), slots)
    blocks: list[tuple[str, Any]] = [
        ("p", greet.text), ("p", para.text), ("table", [[subj_cell.text, notif.text]]), ("p", close.text),
        ("lines", sig.text.split("\n")),
    ]  # fmt: skip
    w = HtmlWriter()
    segs: list[Seg] = []
    w.raw('<html><head><meta charset="utf-8"></head>')
    w.open("body")
    w.open("div")
    _html_blocks(w, segs, blocks)
    w.close("div")
    w.close("body")
    w.raw("</html>")
    segs[-1].kind, segs[-1].region = "signature", "signature"
    html = w.html()
    token = _alt_token(g, "P03")
    plain = _plain_of_blocks(blocks) + token + "\n"
    b0 = boundary(g, "P03", 0)
    part = mime.Multi("alternative", [
        mime.Leaf("text/plain", plain.encode("utf-8"), "base64", {"charset": "utf-8"}),
        mime.Leaf("text/html", html.encode("utf-8"), "base64", {"charset": "utf-8"}),
    ], b0)  # fmt: skip
    subj = subject_line(
        g, rnd, slots, used, non_ascii=True
    )  # M-2: P03 declares an RFC 2047 B subject
    body = Body(
        part,
        [1],
        [b0],
        "base64",
        "utf-8",
        "text/html",
        segs,
        writer=w,
        must_not_appear_ruled=[token],
    )
    return finish(g, "P03", sender=s, recipient=r, subject=subj, subject_how="B", body=body, facts=[*para.facts, tfact],
                  names=greet.names + para.names + subj_cell.names + notif.names + close.names + sig.names, blocks=blocks,
                  frames=used)  # fmt: skip


def p04(g: Group) -> Built:
    """HTML-only notification: hidden preheader, layout table, QP, own-language disclaimer, automated."""
    o = g.world.entity(g.orgs[0])
    r = g.persons[1]
    sender = g.persons[0]
    rnd = g.rnd("P04")
    used: set[str] = set()
    slots = g.base_slots(sender, r, when_of(g, "P04"))
    pre = line(g, pick(g, rnd, "notification", None, used), slots)
    greet = line(g, pick(g, rnd, "greeting", "automated", used, r), slots)
    s1 = fact_line(g, rnd, "automated", slots, used)
    s2 = fact_line(g, rnd, "automated", slots, used)
    f1, f2 = s1.facts[0], s2.facts[0]
    close = line(g, pick(g, rnd, "closing", "automated", used), slots)
    disc = line(g, next(x.id for x in g.bank.of("disclaimer") if x.lang == g.lang), slots)
    w = HtmlWriter()
    segs: list[Seg] = []
    w.raw("<html>")
    w.open("body")
    w.hidden_block(pre.text)
    w.open("table", 'width="100%" cellpadding="0" cellspacing="0" role="presentation"')
    w.open("tr")
    w.open("td")
    _html_blocks(w, segs, [("p", greet.text), ("p", s1.text), ("p", s2.text), ("p", close.text)])
    segs.append(Seg("", "disclaimer", region="disclaimer"))
    w.open("p", 'style="font-size:10px;color:#666666"')
    w.text(disc.text, len(segs) - 1)
    w.close("p")
    w.close("td")
    w.close("tr")
    w.close("table")
    w.close("body")
    w.raw("</html>")
    leaf = mime.Leaf(
        "text/html", w.html().encode("utf-8"), "quoted-printable", {"charset": "utf-8"}
    )
    used.add("subj-1")
    subj = line(g, pick(g, rnd, "subject", None, used), slots)
    body = Body(leaf, [], [], "quoted-printable", "utf-8", "text/html", segs, writer=w)
    names = pre.names + greet.names + s1.names + s2.names + close.names + disc.names
    return finish(g, "P04", sender=sender, recipient=r, subject=subj, subject_how="B", body=body, facts=[f1, f2],
                  names=names + [{"slot": "sender_org", "value": o.canonical_name, "entity_id": o.id, "attribute": "canonical_name", "world": g.world_path}],
                  frames=used)  # fmt: skip


def p05(g: Group) -> Built:
    """multipart/related HTML + a cid image WITHOUT a filename + a NAMED logo (bytes distinct per group)."""
    o = g.world.entity(g.orgs[0])
    sender, r = g.persons[0], g.persons[1]
    rnd = g.rnd("P05")
    used: set[str] = set()
    slots = g.base_slots(sender, r, when_of(g, "P05"))
    greet = line(g, pick(g, rnd, "greeting", "automated", used, r), slots)
    s1 = fact_line(g, rnd, "automated", slots, used)
    f1 = s1.facts[0]
    note = line(g, pick(g, rnd, "notification", None, used), slots)
    close = line(g, pick(g, rnd, "closing", "automated", used), slots)
    latin = next(a.alias for a in o.aliases if a.language == "latn")
    logo = attach.make_png_logo(latin, f"{g.group}:{g.lang}:logo")
    banner = attach.make_png_logo("", f"{g.group}:{g.lang}:banner")
    w = HtmlWriter()
    segs: list[Seg] = []
    w.raw("<html>")
    w.open("body")
    w.open("div")
    w.raw(
        f'<img src="cid:logo@{o.attributes["domain"]}" alt="{_html.escape(o.canonical_name)}" width="240" height="72">'
    )
    w.close("div")
    _html_blocks(w, segs, [("p", greet.text), ("p", s1.text), ("p", note.text), ("p", close.text)])
    w.open("div")
    w.raw(f'<img src="cid:banner@{o.attributes["domain"]}" alt="" width="240" height="72">')
    w.close("div")
    w.close("body")
    w.raw("</html>")
    stem = latin.lower()
    logo_name = f"logo-{stem}.png"
    b0 = boundary(g, "P05", 0)
    part = mime.Multi("related", [
        mime.Leaf("text/html", w.html().encode("utf-8"), "base64", {"charset": "utf-8"}),
        mime.Leaf("image/png", logo, "base64", {}, [("Content-ID", f"<logo@{o.attributes['domain']}>"),
                                                     ("Content-Disposition", f'inline; filename="{logo_name}"')]),
        mime.Leaf("image/png", banner, "base64", {}, [("Content-ID", f"<banner@{o.attributes['domain']}>")]),
    ], b0, {"type": "text/html"})  # fmt: skip
    used.add("subj-1")
    subj = line(g, pick(g, rnd, "subject", None, used), slots)
    body = Body(part, [0], [b0], "base64", "utf-8", "text/html", segs, writer=w,
                children=[child_record(logo_name, "image/png", logo, "png", "ocr", [])])  # fmt: skip
    names = (
        greet.names
        + s1.names
        + note.names
        + close.names
        + [
            {
                "slot": "logo_word_mark",
                "value": latin,
                "entity_id": o.id,
                "attribute": "alias",
                "world": g.world_path,
            },
            {
                "slot": "img_alt",
                "value": o.canonical_name,
                "entity_id": o.id,
                "attribute": "canonical_name",
                "world": g.world_path,
            },
            {
                "slot": "filename",
                "value": logo_name,
                "entity_id": o.id,
                "attribute": "alias",
                "world": g.world_path,
            },
        ]
    )
    return finish(
        g,
        "P05",
        sender=sender,
        recipient=r,
        subject=subj,
        subject_how="B",
        body=body,
        facts=[f1],
        names=names,
        frames=used,
    )


def p06(g: Group) -> Built:
    """mixed + docx + xlsx children, RFC 2231 Unicode filename, "-- " signature."""
    o = g.world.entity(g.orgs[0])
    s, r = g.persons[0], g.persons[3 % len(g.persons)]
    used: set[str] = set()
    segs, seps, facts, names, lines = plain_new(
        g,
        "P06",
        "formal",
        s,
        r,
        para_lo=120,
        para_hi=400,
        nfacts=1,
        signature=True,
        disclaimer=False,
        used=used,
    )
    text = join(segs, seps).text + "\n"
    rnd = g.rnd("P06c")
    slots = g.base_slots(s, r, when_of(g, "P06"))
    d1 = fact_line(g, rnd, "formal", slots, used)
    d2 = line(g, pick_filler(g, rnd, "formal", used), slots)
    x1 = subject_fact(g, slots)
    cf1, cf2 = d1.facts[0], x1.facts[0]
    x2 = line(g, pick(g, rnd, "notification", None, used), slots)
    core = o.cores[g.lang]
    docx_name = f"{g.bank.get('subj-6').text} {core}.docx"
    xlsx_name = f"{g.bank.get('subj-8').text} {core}.xlsx"
    docx_b = attach.make_docx([d1.text, d2.text])
    xlsx_b = attach.make_xlsx(
        g.bank.get("cl-sheet").text, [[x1.text], [x2.text]]
    )  # m-7: Excel's own name
    b0 = boundary(g, "P06", 0)
    ct_docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ct_xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    part = mime.Multi("mixed", [
        mime.Leaf("text/plain", text.encode("utf-8"), "8bit", {"charset": "utf-8"}),
        mime.Leaf(ct_docx, docx_b, "base64", {}, [("Content-Disposition", "attachment; " + mime.rfc2231_filename(docx_name, force=True))]),
        mime.Leaf(ct_xlsx, xlsx_b, "base64", {}, [("Content-Disposition", "attachment; " + mime.rfc2231_filename(xlsx_name, force=True))]),
    ], b0)  # fmt: skip
    subj = subject_line(g, rnd, slots, used)
    fn_names = [
        {
            "slot": "filename",
            "value": docx_name,
            "entity_id": o.id,
            "attribute": "core",
            "world": g.world_path,
        },
        {
            "slot": "filename",
            "value": xlsx_name,
            "entity_id": o.id,
            "attribute": "core",
            "world": g.world_path,
        },
    ]
    body = Body(part, [0], [b0], "8bit", "utf-8", "text/plain", segs, seps, children=[
        child_record(docx_name, ct_docx, docx_b, "docx", "normalize", [cf1]),
        child_record(xlsx_name, ct_xlsx, xlsx_b, "xlsx", "normalize", [cf2]),
    ])  # fmt: skip
    return finish(g, "P06", sender=s, recipient=r, subject=subj, subject_how="B", body=body, facts=facts,
                  names=names + d1.names + d2.names + x1.names + x2.names + fn_names, lines=text.rstrip("\n").split("\n"),
                  frames=used)  # fmt: skip


def _quoted(anc: Built, kind: str = "quoted") -> Seg:
    return Seg("", kind, 1, True, True, "quote", anc.key)


def _anc_facts(anc: Built) -> tuple[list[Any], dict[str, str]]:
    """The ancestor's facts as quoted facts of the reply, each naming the message where it was fresh."""
    from types import SimpleNamespace as NS

    fs = [
        NS(**{k: f[k] for k in ("fact_id", "sentinel", "entity_id", "attribute", "value")})
        for f in anc.record["facts"]
    ]
    origin = {f["fact_id"]: f["origin_message_key"] or anc.key for f in anc.record["facts"]}
    return fs, origin


def p07(g: Group, anc: Built) -> Built:
    """Gmail reply to P01 as Gmail sends it: alternative, plain "> " part + HTML gmail_quote; QP; top-posted."""
    s, r = anc.recipient, anc.sender  # reply from P01's first recipient to its sender
    rnd = g.rnd("P07")
    used: set[str] = set(anc.frames)  # M-5: never the ancestor's own frames
    aw = anc.when
    assert aw is not None
    slots = g.base_slots(s, r, when_of(g, "P07"))
    aslots = g.base_slots(r, s, aw)
    greet = line(g, pick(g, rnd, "greeting", "informal", used, r), slots)
    fresh = fact_line(g, rnd, "informal", slots, used)
    f1 = fresh.facts[0]
    close = line(g, pick(g, rnd, "closing", "informal", used), slots)
    nm, nn = fill("{person}", slots, g.world_path)
    attr = client_line(g, "cl-gmail", aslots, "gmail", aw)
    w = HtmlWriter()
    segs: list[Seg] = []
    w.open("div", 'dir="ltr"')
    for t, kind in (
        (greet.text, "fresh"),
        (fresh.text, "fresh"),
        (close.text, "fresh"),
        (nm, "signature"),
    ):
        segs.append(Seg("", kind, region="signature" if kind == "signature" else "body"))
        w.open("div")
        w.text(t, len(segs) - 1)
        w.close("div")
    w.close("div")
    w.br()
    w.open("div", 'class="gmail_quote"')
    segs.append(Seg("", "attribution", 1, True, True, "quote", anc.key))
    w.open("div", 'dir="ltr" class="gmail_attr"')
    w.text(attr.text, len(segs) - 1)
    w.br()
    w.close("div")
    w.open(
        "blockquote",
        'class="gmail_quote" style="margin:0px 0px 0px 0.8ex;border-left:1px solid rgb(204,204,204);padding-left:1ex"',
    )
    for aseg in anc.segs:
        segs.append(Seg("", "quoted", 1, True, True, "quote", anc.key))
        lines_ = [ln for ln in aseg.text.split("\n")]
        first = True
        for ln in lines_:
            t = " ".join(ln.split())
            if not t:
                continue
            if not first:
                w.br()
            w.text(t, len(segs) - 1)
            first = False
        w.br()
        if aseg is not anc.segs[-1]:
            w.br()
    w.close("blockquote")
    w.close("div")
    html = w.html()
    width = rnd.randrange(72, 79)
    plain_lines = [
        greet.text,
        "",
        fresh.text,
        "",
        close.text,
        nm,
        "",
        attr.text,
        "",
        *gt_quote(anc.lines, width),
    ]
    token = _alt_token(g, "P07")
    plain = "\n".join(plain_lines) + "\n" + token + "\n"
    b0 = boundary(g, "P07", 0)
    part = mime.Multi("alternative", [
        mime.Leaf("text/plain", plain.encode("utf-8"), "quoted-printable", {"charset": "utf-8"}),
        mime.Leaf("text/html", html.encode("utf-8"), "quoted-printable", {"charset": "utf-8"}),
    ], b0)  # fmt: skip
    afacts, origin = _anc_facts(anc)
    body = Body(
        part,
        [1],
        [b0],
        "quoted-printable",
        "utf-8",
        "text/html",
        segs,
        writer=w,
        must_not_appear_ruled=[token],
    )
    subj = Text(anc.subject, [], [])
    return finish(g, "P07", sender=s, recipient=r, subject=subj, subject_how="B", body=body, facts=[f1, *afacts],
                  names=greet.names + fresh.names + close.names + nn + attr.names, origin=origin,
                  region_of={f.fact_id: "quote" for f in afacts}, ancestor=anc,
                  reply_prefix=subject_prefix(g.bank, "gmail", "re"), frames=used)  # fmt: skip


def _outlook_header(
    w: HtmlWriter, segs: list[Seg], pairs: list[tuple[str, str]], anc: Built
) -> None:
    segs.append(Seg("", "attribution", 1, True, True, "quote", anc.key))
    for i, (label, value) in enumerate(pairs):
        if i:
            w.br()
        w.open("b")
        w.text(label, len(segs) - 1)
        w.close("b")
        w.text(value, len(segs) - 1, lead_space=True)


def p08(g: Group, anc: Built) -> Built:
    """Outlook on the web reply to P03: divRplyFwdMsg with the localized header block, original unprefixed."""
    s, r = anc.recipient, anc.sender
    rnd = g.rnd("P08")
    used: set[str] = set(anc.frames)
    aw = anc.when
    assert aw is not None
    slots = g.base_slots(s, r, when_of(g, "P08"))
    aslots = g.base_slots(r, s, aw).with_(subject=Fill(anc.subject))
    greet = line(g, pick(g, rnd, "greeting", "formal", used, r), slots)
    fresh = fact_line(g, rnd, "formal", slots, used)
    f1 = fresh.facts[0]
    close = line(g, pick(g, rnd, "closing", "formal", used), slots)
    nm, nn = fill("{person}", slots, g.world_path)
    disc = line(g, [x.id for x in g.bank.of("disclaimer") if x.lang == g.lang][-1], slots)
    hdr = client_line(g, "cl-outlook", aslots, "outlook", aw)  # Outlook on the web: "Enviado:"
    w = HtmlWriter()
    segs: list[Seg] = []
    w.raw('<html><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8"></head>')
    w.open("body", 'dir="ltr"')
    for t, kind in (
        (greet.text, "fresh"),
        (fresh.text, "fresh"),
        (close.text, "fresh"),
        (nm, "signature"),
        (disc.text, "disclaimer"),
    ):
        segs.append(Seg("", kind, region="body" if kind == "fresh" else kind))
        w.open(
            "div",
            'style="font-family:Calibri,Arial,Helvetica,sans-serif;font-size:12pt;color:rgb(0,0,0)"',
        )
        w.text(t, len(segs) - 1)
        w.close("div")
    w.open("hr", 'style="display:inline-block;width:98%" tabindex="-1"')
    w.open("div", 'id="divRplyFwdMsg" dir="ltr"')
    w.raw('<font face="Calibri, sans-serif" style="font-size:11pt" color="#000000">')
    _outlook_header(w, segs, header_block_runs(hdr.text), anc)
    w.raw("</font>")
    w.close("div")
    w.open("div")
    _html_blocks(w, segs, anc.blocks, base=_quoted(anc))
    w.close("div")
    w.close("body")
    w.raw("</html>")
    html = w.html()
    token = _alt_token(g, "P08")
    plain = (
        "\n\n".join(
            [
                greet.text,
                fresh.text,
                close.text,
                nm,
                disc.text,
                "________________________________",
                hdr.text,
                _plain_of_blocks(anc.blocks),
            ]
        )
        + token
        + "\n"
    )
    b0 = boundary(g, "P08", 0)
    part = mime.Multi("alternative", [
        mime.Leaf("text/plain", plain.encode("utf-8"), "base64", {"charset": "utf-8"}),
        mime.Leaf("text/html", html.encode("utf-8"), "base64", {"charset": "utf-8"}),
    ], b0)  # fmt: skip
    afacts, origin = _anc_facts(anc)
    body = Body(
        part,
        [1],
        [b0],
        "base64",
        "utf-8",
        "text/html",
        segs,
        writer=w,
        must_not_appear_ruled=[token],
    )
    return finish(g, "P08", sender=s, recipient=r, subject=Text(anc.subject, [], []), subject_how="B", body=body,
                  facts=[f1, *afacts], names=greet.names + fresh.names + close.names + nn + disc.names + hdr.names,
                  origin=origin, region_of={f.fact_id: "quote" for f in afacts}, ancestor=anc,
                  reply_prefix=subject_prefix(g.bank, "outlook", "re"), frames=used)  # fmt: skip


def p09(g: Group, anc: Built) -> Built:
    """Interleaved Thunderbird reply to P02, utf-8 8bit, NOT flowed: attribution, quoted blocks, fresh answers."""
    s, r = anc.recipient, anc.sender
    rnd = g.rnd("P09")
    used: set[str] = set(anc.frames)  # M-5: the answers never reuse the frames they quote
    aw = anc.when
    assert aw is not None
    slots = g.base_slots(s, r, when_of(g, "P09"))
    aslots = g.base_slots(r, s, aw)
    attr = client_line(g, "cl-thunderbird", aslots, "thunderbird", aw)
    a1 = fact_line(g, rnd, "informal", slots, used)
    a2 = fact_line(g, rnd, "informal", slots, used)
    f1, f2 = a1.facts[0], a2.facts[0]
    nm, nn = fill("{person}", slots, g.world_path)
    al = [x for x in anc.lines]
    # the ancestor's logical lines: greeting, "", paragraph, "", closing, name
    q1 = "\n".join(("> " + x) if x else ">" for x in al[:3])
    q2 = "\n".join(("> " + x) if x else ">" for x in al[4:])
    segs = [
        Seg(attr.text, "attribution", 1, True, True, "quote", anc.key),
        Seg(q1, "quoted", 1, True, True, "quote", anc.key),
        Seg(a1.text, "fresh", 0, True, False),
        Seg(q2, "quoted", 1, True, True, "quote", anc.key),
        Seg(a2.text, "fresh", 0, True, False),
        Seg(
            "-- \n" + nm, "signature", 0, True, False, "signature"
        ),  # M-2: Thunderbird's "-- " (D9)
    ]
    seps = ["\n", "\n\n", "\n\n", "\n\n", "\n\n"]
    text = join(segs, seps).text + "\n"
    leaf = mime.Leaf("text/plain", text.encode("utf-8"), "8bit", {"charset": "utf-8"})
    afacts, origin = _anc_facts(anc)
    body = Body(leaf, [], [], "8bit", "utf-8", "text/plain", segs, seps)
    return finish(g, "P09", sender=s, recipient=r, subject=Text(anc.subject, [], []), subject_how="B", body=body,
                  facts=[f1, f2, *afacts], names=attr.names + a1.names + a2.names + nn, origin=origin,
                  region_of={f.fact_id: "quote" for f in afacts}, ancestor=anc,
                  reply_prefix=subject_prefix(g.bank, "thunderbird", "re"), lines=text.rstrip("\n").split("\n"),
                  frames=used)  # fmt: skip


def p14(g: Group, anc: Built) -> Built:
    """Short reply (under 100 characters of fresh text) over a long Gmail plain quote of P06; mobile footer."""
    s, r = anc.recipient, anc.sender
    rnd = g.rnd("P14")
    used: set[str] = set(anc.frames)
    aw = anc.when
    assert aw is not None
    slots = g.base_slots(s, r, when_of(g, "P14"))
    aslots = g.base_slots(r, s, aw)
    short = line(g, pick(g, rnd, "short", None, used), slots)
    footer = line(g, "cl-iphone", slots)
    attr = client_line(g, "cl-gmail", aslots, "gmail", aw)
    q = "\n".join(gt_quote(anc.lines, rnd.randrange(72, 79)))
    segs = [
        Seg(short.text, "fresh"),
        Seg(footer.text, "signature", region="signature"),
        Seg(attr.text, "attribution", 1, True, True, "quote", anc.key),
        Seg(q, "quoted", 1, True, True, "quote", anc.key),
    ]
    if len(short.text) + len(footer.text) >= 100:
        raise RowRefused("P14 fresh text is not short")
    seps = ["\n\n", "\n\n", "\n\n"]
    text = join(segs, seps).text + "\n"
    leaf = mime.Leaf("text/plain", text.encode("utf-8"), "8bit", {"charset": "utf-8"})
    afacts, origin = _anc_facts(anc)
    body = Body(leaf, [], [], "8bit", "utf-8", "text/plain", segs, seps)
    return finish(g, "P14", sender=s, recipient=r, subject=Text(anc.subject, [], []), subject_how="B", body=body,
                  facts=afacts, names=short.names + attr.names, origin=origin,
                  region_of={f.fact_id: "quote" for f in afacts}, ancestor=anc,
                  reply_prefix=subject_prefix(g.bank, "gmail", "re"), frames=used)  # fmt: skip


def p15(g: Group, anc: Built) -> Built:
    """Desktop Outlook reply to P01 in Word HTML (p.MsoNormal, border-top header div, o:p, a conditional
    comment, no divRplyFwdMsg); base64; own-language disclaimer."""
    s, r = g.persons[2], anc.sender  # m-8: P01's SECOND recipient answers its sender
    rnd = g.rnd("P15")
    used: set[str] = set(anc.frames)
    aw = anc.when
    assert aw is not None
    slots = g.base_slots(s, r, when_of(g, "P15"))
    aslots = g.base_slots(r, anc.recipient, aw).with_(subject=Fill(anc.subject))
    greet = line(g, pick(g, rnd, "greeting", "formal", used, r), slots)
    fresh = fact_line(g, rnd, "formal", slots, used)
    f1 = fresh.facts[0]
    close = line(g, pick(g, rnd, "closing", "formal", used), slots)
    nm, nn = fill("{person}", slots, g.world_path)
    disc = line(g, [x.id for x in g.bank.of("disclaimer") if x.lang == g.lang][0], slots)
    hdr = client_line(
        g, "cl-outlook-desktop", aslots, "outlook", aw
    )  # desktop Outlook: "Enviado el:" (C-3)
    w = HtmlWriter()
    segs: list[Seg] = []
    w.raw(
        '<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word">'
    )
    w.raw("<head>")
    w.style("p.MsoNormal{margin:0cm;font-size:11.0pt;font-family:Calibri,sans-serif;}")
    w.raw(
        '<!--[if gte mso 9]><xml><o:shapedefaults v:ext="edit" spidmax="1026" /></xml><![endif]-->'
    )
    w.raw("</head>")
    w.open("body", f'lang="{g.lang.upper()}" link="#0563C1"')  # m-7: the group's language code
    w.open("div", 'class="WordSection1"')

    def msop(t: str, kind: str) -> None:
        segs.append(Seg("", kind, region="body" if kind == "fresh" else kind))
        w.open("p", 'class="MsoNormal"')
        w.text(t, len(segs) - 1)
        w.raw("<o:p></o:p>")
        w.close("p")

    for t, kind in (
        (greet.text, "fresh"),
        (fresh.text, "fresh"),
        (close.text, "fresh"),
        (nm, "signature"),
        (disc.text, "disclaimer"),
    ):
        msop(t, kind)
    w.open("div", 'style="border:none;border-top:solid #E1E1E1 1.0pt;padding:3.0pt 0cm 0cm 0cm"')
    w.open("p", 'class="MsoNormal"')
    _outlook_header(w, segs, header_block_runs(hdr.text), anc)
    w.raw("<o:p></o:p>")
    w.close("p")
    w.close("div")
    for aseg in anc.segs:
        segs.append(Seg("", "quoted", 1, True, True, "quote", anc.key))
        for ln in aseg.text.split("\n"):
            t = " ".join(ln.split())
            if not t:
                continue
            w.open("p", 'class="MsoNormal"')
            w.text(t, len(segs) - 1)
            w.raw("<o:p></o:p>")
            w.close("p")
    w.close("div")
    w.close("body")
    w.raw("</html>")
    html = w.html()
    token = _alt_token(g, "P15")
    plain = (
        "\n\n".join([greet.text, fresh.text, close.text, nm, disc.text, hdr.text, *anc.lines])
        + "\n"
        + token
        + "\n"
    )
    b0 = boundary(g, "P15", 0)
    part = mime.Multi("alternative", [
        mime.Leaf("text/plain", plain.encode("utf-8"), "base64", {"charset": "utf-8"}),
        mime.Leaf("text/html", html.encode("utf-8"), "base64", {"charset": "utf-8"}),
    ], b0)  # fmt: skip
    afacts, origin = _anc_facts(anc)
    body = Body(
        part,
        [1],
        [b0],
        "base64",
        "utf-8",
        "text/html",
        segs,
        writer=w,
        must_not_appear_ruled=[token],
    )
    return finish(g, "P15", sender=s, recipient=r, subject=Text(anc.subject, [], []), subject_how="B", body=body,
                  facts=[f1, *afacts], names=greet.names + fresh.names + close.names + nn + disc.names + hdr.names,
                  origin=origin, region_of={f.fact_id: "quote" for f in afacts}, ancestor=anc,
                  reply_prefix=subject_prefix(g.bank, "outlook", "re"), frames=used)  # fmt: skip


def _pdf_pages(g: Group, rnd: Any, slots: Slots, used: set[str]) -> tuple[list[str], Text]:
    """One PDF page of at least 400 native characters holding one typed fact (3.3: page_needs_ocr is a
    precondition)."""
    ft = fact_line(g, rnd, "formal", slots, used)
    parts = [ft.text]
    while len(" ".join(parts)) < 480:
        parts.append(line(g, pick_filler(g, rnd, "formal", used), slots).text)
    return [" ".join(parts)], ft


def p10(g: Group) -> Built:
    """Forward as message/rfc822 (named "<subject>.eml") with a pdf child inside; the outer message carries its own
    covering text; the inner message has its own gold frame (forwarded[])."""
    s, r = g.persons[1], g.persons[2 % len(g.persons)]
    inner_s, inner_r = g.persons[0], g.persons[1]
    rnd = g.rnd("P10")
    used: set[str] = set()
    slots = g.base_slots(s, r, when_of(g, "P10"))
    cover = fact_line(g, rnd, "formal", slots, used)
    f1 = cover.facts[0]
    cl = line(g, pick(g, rnd, "closing", "formal", used), slots)
    nm, nn = fill("{person}", slots, g.world_path)
    segs = [
        Seg(cover.text, "fresh"),
        Seg(cl.text, "fresh"),
        Seg(nm, "signature", region="signature"),
    ]
    seps = ["\n\n", "\n"]
    text = join(segs, seps).text + "\n"
    # the inner message (forwarded), its own frame
    iw = at(g, 2026, 11, 2, 15, 10)
    islots = g.base_slots(inner_s, inner_r, iw)
    ig = line(g, pick(g, rnd, "greeting", "formal", used, inner_r), islots)
    ip = fact_line(g, rnd, "formal", islots, used)
    f2 = ip.facts[0]
    ic = line(g, pick(g, rnd, "closing", "formal", used), islots)
    inm, inn = fill("{person}", islots, g.world_path)
    isegs = [
        Seg(ig.text, "forward", 1, None, None, "forward"),
        Seg(ip.text, "forward", 1, None, None, "forward"),
        Seg(ic.text, "forward", 1, None, None, "forward"),
        Seg(inm, "forward", 1, None, None, "forward"),
    ]
    iseps = ["\n\n", "\n\n", "\n"]
    ij = join(isegs, iseps)
    itext = ij.text + "\n"
    pages, pft = _pdf_pages(g, rnd, islots, used)
    pf = pft.facts[0]
    pdf = attach.make_pdf(pages, attach.PDF_SCRIPT.get(g.lang, "latin"))
    isubj = subject_line(g, rnd, islots, used)
    pdf_name = f"{g.bank.get('subj-6').text} {g.world.entity(g.orgs[0]).cores[g.lang]}.pdf"
    ib = boundary(g, "P10", 1)
    isl = person_slots(g.world, inner_s)
    irl = person_slots(g.world, inner_r, as_recipient=True)
    inner_mid = f"<{hashlib.sha256(f'{g.group}{g.lang}P10inner'.encode()).hexdigest()[:16]}@{isl['domain'].value}>"
    inner = mime.render_message(
        [("From", mime.address(isl["person"].value, isl["address"].value)),
         ("To", mime.address(irl["recipient"].value, irl["recipient_address"].value)),
         ("Subject", mime.encode_word(isubj.text)), ("Date", iw.header), ("Message-ID", inner_mid)],
        mime.Multi("mixed", [
            mime.Leaf("text/plain", itext.encode("utf-8"), "8bit", {"charset": "utf-8"}),
            mime.Leaf("application/pdf", pdf, "base64", {}, [("Content-Disposition", "attachment; " + mime.rfc2231_filename(pdf_name))]),
        ], ib),
    )  # fmt: skip
    eml_name = f"{isubj.text}.eml"
    b0 = boundary(g, "P10", 0)
    part = mime.Multi("mixed", [
        mime.Leaf("text/plain", text.encode("utf-8"), "base64", {"charset": "utf-8"}),
        mime.Leaf("message/rfc822", inner, "8bit", {}, [("Content-Disposition", "attachment; " + mime.rfc2231_filename(eml_name))]),
    ], b0)  # fmt: skip
    pdf_child = child_record(pdf_name, "application/pdf", pdf, "pdf", "normalize", [pf])
    fwd = {
        "inner_key": f"eml-synth/{g.group}/{g.lang}/P10#inner",
        "rfc822_filename": eml_name,
        "body_text": itext,
        "segments": seg_records(isegs, ij.spans),
        "facts": _fact_records(itext, [f2], {}, {f2.fact_id: "forward"}),
        "children": [pdf_child],
    }
    inner_hdr = [  # n-4: the inner message's own From and To
        {"slot": f"inner_header_{side}", "value": v[k].value, "entity_id": pid, "attribute": a, "world": g.world_path}
        for side, v, pid, pairs in (
            ("from", isl, inner_s, (("person", "canonical_name"), ("address", "address"))),
            ("to", irl, inner_r, (("recipient", "canonical_name"), ("recipient_address", "address"))),
        )
        for k, a in pairs
    ]  # fmt: skip
    names = (
        cover.names
        + cl.names
        + nn
        + ig.names
        + ip.names
        + ic.names
        + inn
        + isubj.names
        + pft.names
        + inner_hdr
        + [
            {
                "slot": "filename",
                "value": pdf_name,
                "entity_id": g.orgs[0],
                "attribute": "core",
                "world": g.world_path,
            }
        ]
    )
    body = Body(
        part,
        [0],
        [b0],
        "base64",
        "utf-8",
        "text/plain",
        segs,
        seps,
        children=[pdf_child],
        forwarded=[fwd],
    )
    return finish(g, "P10", sender=s, recipient=r, subject=isubj, subject_how="B", body=body, facts=[f1], names=names,
                  reply_prefix=subject_prefix(g.bank, "outlook", "fw"), lines=text.rstrip("\n").split("\n"),
                  frames=used)  # fmt: skip


def p11(g: Group) -> Built:
    """Apple nested mixed > alternative > related, a three-deep chain whose two earlier hops are NOT files (ancestor
    absent by construction), mobile footer, a named inline jpg photo, QP."""
    s, r = g.persons[0], g.persons[1]
    rnd = g.rnd("P11")
    used: set[str] = set()
    slots = g.base_slots(s, r, when_of(g, "P11"))
    w1 = at(g, 2026, 11, 12, 17, 2)
    w2 = at(g, 2026, 11, 12, 18, 30)
    hop1 = fact_line(g, rnd, "informal", g.base_slots(s, r, w1), used)
    hop2 = fact_line(g, rnd, "informal", g.base_slots(r, s, w2), used)
    h1, h2 = hop1.facts[0], hop2.facts[0]
    a1 = client_line(g, "cl-apple", g.base_slots(s, r, w1), "apple", w1)
    a2 = client_line(g, "cl-apple", g.base_slots(r, s, w2), "apple", w2)
    fresh = line(g, pick(g, rnd, "short", None, used), slots)
    footer = line(g, "cl-iphone", slots)
    photo = attach.make_jpg_photo(f"{g.group}:{g.lang}:photo")
    pname = f"IMG_{rnd.randrange(1000, 9999)}.jpg"
    cid = f"{hashlib.sha256(photo).hexdigest()[:12]}@{person_slots(g.world, s)['domain'].value}"
    key = f"eml-synth/{g.group}/{g.lang}/P11"
    # M-2: the hops are seeded, never written (ancestor absent by construction), and this reply names them
    hop_mid = {
        d: f"<{hashlib.sha256(f'{key}#hop{d}:{g.variant}'.encode()).hexdigest()[:16]}.hop{d}@"
        f"{person_slots(g.world, who)['domain'].value}>"
        for d, who in ((1, s), (2, r))
    }
    w = HtmlWriter()
    segs: list[Seg] = []
    w.raw('<html><head><meta http-equiv="content-type" content="text/html; charset=utf-8"></head>')
    w.open("body", 'dir="auto"')
    segs.append(Seg("", "fresh"))
    w.open("div", 'dir="ltr"')
    w.text(fresh.text, 0)
    w.close("div")
    w.open("div", 'dir="ltr"')
    w.raw(f'<img src="cid:{cid}" alt="{pname}">')
    w.close("div")
    segs.append(Seg("", "signature", region="signature"))
    w.open("div", 'dir="ltr"')
    w.text(footer.text, 1)
    w.close("div")
    for att, hop, depth in ((a2, hop2, 2), (a1, hop1, 1)):
        segs.append(Seg("", "attribution", depth, True, True, "quote", f"{key}#hop{depth}"))
        w.open("blockquote", 'type="cite"')
        w.open("div", 'dir="ltr"')
        w.text(att.text, len(segs) - 1)
        w.close("div")
        segs.append(Seg("", "quoted", depth, True, True, "quote", f"{key}#hop{depth}"))
        w.open("div", 'dir="ltr"')
        w.text(hop.text, len(segs) - 1)
        w.close("div")
    w.close("blockquote")
    w.close("blockquote")
    w.close("body")
    w.raw("</html>")
    plain = "\n".join([fresh.text, "", footer.text, "", "> " + a2.text, ">", "> " + hop2.text, ">",
                       ">> " + a1.text, ">>", ">> " + hop1.text]) + "\n"  # fmt: skip
    b0, b1, b2 = (boundary(g, "P11", i) for i in range(3))
    part = mime.Multi("mixed", [
        mime.Multi("alternative", [
            mime.Leaf("text/plain", plain.encode("utf-8"), "quoted-printable", {"charset": "utf-8"}),
            mime.Multi("related", [
                mime.Leaf("text/html", w.html().encode("utf-8"), "quoted-printable", {"charset": "utf-8"}),
                mime.Leaf("image/jpeg", photo, "base64", {"name": pname}, [
                    ("Content-Disposition", f'inline; filename="{pname}"'), ("Content-ID", f"<{cid}>")]),
            ], b2, {"type": "text/html"}),
        ], b1),
    ], b0)  # fmt: skip
    origin = {h1.fact_id: f"{key}#hop1", h2.fact_id: f"{key}#hop2"}
    body = Body(part, [0, 1, 0], [b0, b1, b2], "quoted-printable", "utf-8", "text/html", segs, writer=w,
                children=[child_record(pname, "image/jpeg", photo, "jpg", "ocr", [])])  # fmt: skip
    subj = subject_line(g, rnd, slots, used)
    return finish(g, "P11", sender=s, recipient=r, subject=subj, subject_how="B", body=body, facts=[h2, h1],
                  names=hop1.names + hop2.names + a1.names + a2.names + fresh.names, origin=origin,
                  region_of={h1.fact_id: "quote", h2.fact_id: "quote"},
                  reply_prefix=subject_prefix(g.bank, "apple", "re"), in_reply_to=hop_mid[2],
                  references=f"{hop_mid[1]} {hop_mid[2]}", frames=used)  # fmt: skip


def p12(g: Group) -> Built:
    """Inline forward + a text/calendar alternative (no filename); QP (7bit in en, all-ASCII)."""
    s, r = g.persons[2 % len(g.persons)], g.persons[3 % len(g.persons)]
    fs, fr = g.persons[1], g.persons[0]
    rnd = g.rnd("P12")
    used: set[str] = set()
    slots = g.base_slots(s, r, when_of(g, "P12"))
    fw = at(g, 2026, 11, 2, 8, 45)
    fslots = g.base_slots(fs, fr, fw)
    cover = fact_line(g, rnd, "formal", slots, used)
    f1 = cover.facts[0]
    sep = line(
        g, "cl-separator", slots
    )  # C-3: desktop Outlook's plain-text forward, separator and block together
    fsubj = subject_line(g, rnd, fslots, used)
    hdr = client_line(
        g, "cl-outlook-desktop", fslots.with_(subject=Fill(fsubj.text)), "outlook", fw
    )
    ftext = fact_line(g, rnd, "formal", fslots, used)
    f2 = ftext.facts[0]
    ffill = line(g, pick_filler(g, rnd, "formal", used), fslots)
    segs = [
        Seg(cover.text, "fresh"),
        Seg(sep.text, "forward", 1, None, None, "forward"),
        Seg(hdr.text, "forward", 1, None, None, "forward"),
        Seg(ftext.text + " " + ffill.text, "forward", 1, None, None, "forward"),
    ]
    seps = ["\n\n", "\n", "\n\n"]
    text = join(segs, seps).text + "\n"
    cte = "7bit" if g.lang == "en" else "quoted-printable"
    summary = fsubj.text
    ics = (f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//eml-synth//B1//{g.lang.upper()}\nMETHOD:REQUEST\nBEGIN:VEVENT\n"
           f"UID:{hashlib.sha256(text.encode()).hexdigest()[:20]}@eml-synth.example\nDTSTAMP:20261102T074500Z\n"
           f"DTSTART:20261118T090000Z\nDTEND:20261118T100000Z\nSUMMARY:{summary}\nEND:VEVENT\nEND:VCALENDAR\n")  # fmt: skip
    b0 = boundary(g, "P12", 0)
    part = mime.Multi("alternative", [
        mime.Leaf("text/plain", text.encode("utf-8"), cte, {"charset": "utf-8"}),
        mime.Leaf("text/calendar", ics.encode("utf-8"), "quoted-printable", {"charset": "utf-8", "method": "REQUEST"}),
    ], b0)  # fmt: skip
    body = Body(part, [0], [b0], cte, "utf-8", "text/plain", segs, seps)
    return finish(g, "P12", sender=s, recipient=r, subject=fsubj, subject_how="B", body=body, facts=[f1, f2],
                  names=cover.names + hdr.names + fsubj.names + ftext.names + ffill.names,
                  region_of={f2.fact_id: "forward"}, reply_prefix=subject_prefix(g.bank, "outlook", "fw"),
                  lines=text.rstrip("\n").split("\n"), frames=used)  # fmt: skip


def p13(g: Group) -> Built:
    """mixed + pptx + txt + html children, base64 body, formal."""
    o = g.world.entity(g.orgs[1 % len(g.orgs)])
    s, r = g.persons[3 % len(g.persons)], g.persons[0]
    used: set[str] = set()
    segs, seps, facts, names, lines = plain_new(
        g,
        "P13",
        "formal",
        s,
        r,
        para_lo=100,
        para_hi=400,
        nfacts=1,
        signature=False,
        disclaimer=False,
        used=used,
    )
    text = join(segs, seps).text + "\n"
    rnd = g.rnd("P13c")
    slots = g.base_slots(s, r, when_of(g, "P13"))
    used.add("subj-1")
    sl1 = line(g, pick(g, rnd, "subject", None, used), slots)
    sl2 = fact_line(g, rnd, "formal", slots, used)
    tx = fact_line(g, rnd, "formal", slots, used)
    tx2 = line(g, pick_filler(g, rnd, "formal", used), slots)
    hx = fact_line(g, rnd, "formal", slots, used)
    pf, tf, hf = sl2.facts[0], tx.facts[0], hx.facts[0]
    core = o.cores[g.lang]
    stem = f"{g.bank.get('subj-3').text} {core}"
    pptx_b = attach.make_pptx([(sl1.text, sl2.text)])
    txt_b = (tx.text + "\n\n" + tx2.text + "\n").encode("utf-8")
    html_b = ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"></head><body><p>" + _html.escape(hx.text, quote=False)
              + "</p></body></html>\n").encode("utf-8")  # fmt: skip
    ct_pptx = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    b0 = boundary(g, "P13", 0)
    kids = [(f"{stem}.pptx", ct_pptx, pptx_b, "pptx", [pf]), (f"{stem}.txt", "text/plain", txt_b, "txt", [tf]),
            (f"{stem}.html", "text/html", html_b, "html", [hf])]  # fmt: skip
    part = mime.Multi("mixed", [mime.Leaf("text/plain", text.encode("utf-8"), "base64", {"charset": "utf-8"})] + [
        mime.Leaf(ct, b, "base64", {"charset": "utf-8"} if ct.startswith("text/") else {},
                  [("Content-Disposition", "attachment; " + mime.rfc2231_filename(n))]) for n, ct, b, _r, _f in kids
    ], b0)  # fmt: skip
    body = Body(part, [0], [b0], "base64", "utf-8", "text/plain", segs, seps,
                children=[child_record(n, ct, b, rt, "normalize", f) for n, ct, b, rt, f in kids])  # fmt: skip
    subj = subject_line(g, rnd, slots, used)
    fn = [
        {
            "slot": "filename",
            "value": n,
            "entity_id": o.id,
            "attribute": "core",
            "world": g.world_path,
        }
        for n, *_ in kids
    ]
    return finish(g, "P13", sender=s, recipient=r, subject=subj, subject_how="B", body=body, facts=facts,
                  names=names + sl1.names + sl2.names + tx.names + tx2.names + hx.names + fn, lines=lines,
                  frames=used)  # fmt: skip


ORDER = (
    "P01",
    "P02",
    "P03",
    "P04",
    "P05",
    "P06",
    "P07",
    "P08",
    "P09",
    "P10",
    "P11",
    "P12",
    "P13",
    "P14",
    "P15",
)
ANC_OF = {"P07": "P01", "P08": "P03", "P09": "P02", "P14": "P06", "P15": "P01"}


def build_group(g: Group, rows: list[str], prior: dict[str, Built] | None = None) -> list[Built]:
    """Build ``rows`` in dependency order (ancestors first). ``prior``: rows of this group built earlier (another
    set), available as ancestors and never returned; their facts must be reserved on ``g`` (Group.reserve)."""
    built: dict[str, Built] = dict(prior or {})
    order = list(ORDER)
    anc_of = ANC_OF
    makers0 = {
        "P01": p01,
        "P02": p02,
        "P03": p03,
        "P04": p04,
        "P05": p05,
        "P06": p06,
        "P10": p10,
        "P11": p11,
        "P12": p12,
        "P13": p13,
    }
    makers1 = {"P07": p07, "P08": p08, "P09": p09, "P14": p14, "P15": p15}
    for row in order:
        if row not in rows or (prior and row in prior):
            continue
        if row in makers0:
            built[row] = makers0[row](g)
        elif row in makers1:
            a = anc_of[row]
            if a not in built:
                raise RowRefused(f"{row} needs its ancestor {a} built first")
            built[row] = makers1[row](g, built[a])
        else:
            raise NotImplementedError(row)
    return [built[r] for r in order if r in built and r in rows and not (prior and r in prior)]


__all__ = ["Built", "Group", "RowRefused", "build_group", "wrap_cols"]
