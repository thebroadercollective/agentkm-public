"""The generator's self-check (DESIGN Rev 6 3.2, 3.3, 3.9): every gate a message must pass before a run succeeds.

Recipe gates use the generator's OWN decoder (mime.leaf_at / decode_leaf, flowed.read_flowed, htmlref.read); no
km code: decode == intended (SC-FLOW for flowed bodies, SC-HTML for HTML bodies), every fact's sentinel at its
offset, the oracle self-locate (every segment located, never ambiguous, at its recorded offset), the constraints of
3.3. Three PRECONDITIONS call km's own pure functions, as the design says, and are never scored outcomes: the measured
language (label_text on parse_eml's body_markdown, live km.toml), the verbatim pair precondition of P07, P08 and P15
(verbatim_quoted_spans covering the quoted sentinel) and page_needs_ocr on PDF children.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path
from typing import Any

from eml_synth import banks, htmlref, locate, mime
from eml_synth.flowed import read_flowed, render_intended, soft_breaks
from eml_synth.world import World, cross_group_hits, key, one_value_conflicts, surfaces

MAX_BODY = 10 * 1024


def recipe_body(raw: bytes, rec: dict[str, Any]) -> str:
    r = rec["recipe"]
    leaf = mime.leaf_at(raw, r["leaf_path"], r["boundaries"])
    out = mime.decode_leaf(leaf, r["cte"], r["charset"])
    assert isinstance(out, str)
    return out


def check_declared(raw: bytes, rec: dict[str, Any]) -> list[str]:
    """REVIEW-r1 M-1: what the FILE declares, read with the generator's own reader (mime.own_walk, decode_2047; no
    email package): the body part's type, charset, transfer encoding, format and delsp labels equal the recipe; every
    multipart on the body's path declares the recorded boundary; the written Subject, From, To, Message-ID,
    In-Reply-To and References decode to the INTENDED values the row recorded; the stored-convention headers of 3.7
    (expect.headers, made with the standard library's parser) equal those intended values, so a header the generator
    wrote wrong cannot become the gold; doc_date is the intended sender-local date; every alternative token of
    must_not_appear_ruled sits in a text part that is not the body, and not in the body."""
    if rec.get("hostile_by_design"):
        return []
    fails: list[str] = []
    r, e = rec["recipe"], rec["expect"]
    try:
        parts = mime.own_walk(raw)
    except Exception as exc:  # noqa: BLE001 - an unreadable structure is a generator defect, reported
        return [f"M-1: own walk failed: {type(exc).__name__}: {exc}"]
    by_path = {tuple(p.path): p for p in parts}
    leaf = by_path.get(tuple(r["leaf_path"]))
    if leaf is None:
        return ["M-1: no part at the recorded leaf path"]
    for depth, b in enumerate(r["boundaries"]):
        mp = by_path.get(tuple(r["leaf_path"][:depth]))
        if mp is None or mp.params.get("boundary") != b:
            fails.append("M-1: a multipart on the body path declares another boundary")
    if leaf.content_type != e["content_type"]:
        fails.append("M-1: the body part declares another content type")
    if (leaf.params.get("charset") or "").lower() != r["charset"].lower():
        fails.append("M-1: the body part's charset label differs from the recipe")
    if leaf.cte != r["cte"]:
        fails.append("M-1: the body part's transfer-encoding label differs from the recipe")
    if (leaf.params.get("format", "").lower() == "flowed") != (r["flowed"] != "none"):
        fails.append("M-1: the body part's format=flowed label differs from the recipe")
    if (leaf.params.get("delsp", "").lower() == "yes") != (r["flowed"] == "delsp_yes"):
        fails.append("M-1: the body part's delsp label differs from the recipe")
    hi = r.get("headers")
    if not hi:
        return [*fails, "M-1: the row recorded no intended headers"]
    hs = parts[0].headers
    try:
        subj = mime.decode_2047(mime.header_value(hs, "Subject") or "")
        frm = mime.split_address(mime.header_value(hs, "From") or "")
        to = mime.split_address_list(mime.header_value(hs, "To") or "")
    except Exception as exc:  # noqa: BLE001 - a header the generator's own decoder cannot read is its defect
        return [*fails, f"M-1: own header decode failed: {type(exc).__name__}"]
    if subj != hi["subject"]:
        fails.append("M-1: the written Subject does not decode to the intended subject")
    if list(frm) != list(hi["from"]):
        fails.append("M-1: the written From does not decode to the intended name and address")
    if [list(x) for x in to] != [list(x) for x in hi["to"]]:
        fails.append("M-1: the written To does not decode to the intended names and addresses")
    for name, k in (
        ("Message-ID", "message_id"),
        ("In-Reply-To", "in_reply_to"),
        ("References", "references"),
    ):
        if mime.header_value(hs, name) != hi[k]:
            fails.append(f"M-1: the written {name} differs from the intended value")
    eh = e["headers"]
    if eh.get("subject") != hi["subject"]:
        fails.append("M-1: expect.headers.subject is not the intended subject")
    want_from = f"{hi['from'][0]} <{hi['from'][1]}>" if hi["from"][0] else hi["from"][1]
    if eh.get("from") != want_from:
        fails.append("M-1: expect.headers.from is not the intended name and address")
    if eh.get("message_id") != hi["message_id"] or eh.get("in_reply_to") != hi["in_reply_to"]:
        fails.append("M-1: expect.headers message_id / in_reply_to are not the intended values")
    if e["doc_date"] != hi["date_local"]:
        fails.append("M-1: doc_date is not the intended sender-local date")
    others = [
        mime.own_text(p)
        for p in parts
        if not p.multipart and p.content_type == "text/plain" and p.path != leaf.path
    ]
    for t in r.get("alt_tokens", []):
        if not any(t in x for x in others):
            fails.append("M-1: a must_not_appear_ruled token is in no text part beside the body")
    return fails


def check_message(raw: bytes, rec: dict[str, Any]) -> list[str]:
    """Pure gates (no km code). Returns the failures; [] is a pass."""
    fails: list[str] = check_declared(raw, rec)
    e = rec["expect"]
    try:
        dec = recipe_body(raw, rec)
    except Exception as exc:  # noqa: BLE001 - any decode failure is a generator defect, reported
        return [*fails, f"recipe decode failed: {type(exc).__name__}: {exc}"]
    if e["content_type"] == "text/plain":
        if rec["recipe"]["flowed"] != "none":
            delsp = rec["recipe"]["flowed"] == "delsp_yes"
            if dec != rec["recipe"]["wire_text"]:
                fails.append("SC-FLOW: wire decode != written wire")
            if render_intended(read_flowed(dec, delsp)) != e["body_text"]:
                fails.append("SC-FLOW: the reference reader does not give the intended text")
            if not flowed_lines_ok(read_flowed(dec, delsp)):
                fails.append("3.3: a flowed logical line starts with '>' or a space (n-5)")
            if soft_breaks(dec) < 2:
                fails.append("SC-FLOW: fewer than two soft-broken wire lines")
        elif dec != e["body_text"]:
            fails.append("decode != intended")
        frame = e["body_text"]
    else:
        got = htmlref.read(dec)
        h = e["html"]
        if got["runs"] != h["visible_segments"]:
            fails.append("SC-HTML: runs differ")
        if got["seps"] != h["separators"]:
            fails.append("SC-HTML: separators differ")
        if got["hidden"] != h["hidden_unruled"]:
            fails.append("SC-HTML: hidden differ")
        tokens = set(rec["recipe"].get("alt_tokens", []))
        if got["style_script"] != [x for x in h["must_not_appear_ruled"] if x not in tokens]:
            fails.append("SC-HTML: style/script differ")  # m-6: exactly (R6 3.2), not a subset
        frame = h["oracle_text"]
        if htmlref.oracle_text(got["runs"], got["seps"]) != frame:
            fails.append("SC-HTML: oracle text differs")
        visible = {locate.normalize(t)[0] for t in h["visible_segments"]}
        for t in [*h["must_not_appear_ruled"], *h["hidden_unruled"]]:
            nt = locate.normalize(t)[0]
            if any(v and v in nt for v in visible):  # m-6: no length floor (R6 3.3)
                fails.append("3.3: a visible run's text occurs inside a hidden or forbidden text")
    for f in rec["facts"]:
        if frame[f["start"] : f["end"]] != f["sentinel"]:
            fails.append(f"fact {f['fact_id']} not at its offset")
    sents = [f["sentinel"] for f in rec["facts"]]
    if len(set(sents)) != len(sents):
        fails.append("3.3: a sentinel repeats")
    norm = locate.normalize(frame)[0]
    for a in sents:
        for b in sents:
            if a != b and a in b:
                fails.append("NIT-6: a sentinel inside another")
        if locate.count_overlapping(norm, locate.normalize(a)[0]) != 1:
            fails.append("NIT-6: a sentinel reads more than once once whitespace is dropped")
        for m in re.finditer(re.escape(a), frame):
            before, after = frame[m.start() - 1 : m.start()], frame[m.end() : m.end() + 1]
            if (after.isascii() and (after.isalnum() or after == "-")) or (
                before.isascii() and before.isalnum()
            ):
                fails.append("NIT-6: a sentinel runs into an ASCII letter or digit")
    segs = rec["segments"]
    loc = locate.locate_amb([s["text"] for s in segs], frame)
    for s, r in zip(segs, loc, strict=True):
        if r["status"] == "empty":
            continue
        if r["status"] != "located":
            fails.append(f"oracle self-locate: segment {s['kind']} {r['status']}")
            continue
        if not (s["start"] <= r["sys_start"] and r["sys_end"] <= s["end"]):
            fails.append("oracle self-locate: a segment located away from its recorded offset")
    if not banks.typography_fixed_point(frame):
        fails.append("3.3: the intended text is not a typography fixed point")
    if rec["ancestor_key"] is not None or rec["row"] in ("P01", "P02", "P03", "P06"):
        if len(frame.encode("utf-8")) > MAX_BODY:
            fails.append("3.3: reply or ancestor body over 10 KB")
    for c in rec["children"]:
        fn = c["filename"]
        if len(fn.encode("utf-8")) > 200 or any(ord(ch) < 32 for ch in fn):
            fails.append("3.3: a P attachment filename over 200 bytes or with a control character")
    return fails


def entity_keys(world: World, eid: str) -> set[str]:
    """The keys the isolation gate tests for one entity: its surfaces (canonical, aliases, identifiers) and cores."""
    e = world.entity(eid)
    return {key(s.text) for s in surfaces(world) if s.entity == eid} | {
        key(c) for c in e.cores.values()
    }


def check_names(rec: dict[str, Any], world: World) -> list[str]:
    """M-4 (d): every names[] value holds (by key) a gated key of its OWN entity, so the arms that test the entity
    also test this written form."""
    fails: list[str] = []
    for n in rec["names"]:
        ks = entity_keys(world, n["entity_id"])
        if not any(k and k in key(n["value"]) for k in ks):
            fails.append(
                f"{rec['message_key']}: names[] {n['slot']} holds no gated key of {n['entity_id']}"
            )
    return fails


def written_texts(raw: bytes) -> list[str]:
    """M-4 (c): every text a message writes, read with the generator's own reader: the decoded Subject, From and To,
    every text part (its own charset) and every declared file name."""
    parts = mime.own_walk(raw)
    out: list[str] = []
    for p in parts:
        for h in ("Subject", "From", "To"):
            v = mime.header_value(p.headers, h)
            if v is not None:
                out.append(mime.decode_2047(v))
        if not p.multipart and p.content_type.startswith("text/"):
            out.append(mime.own_text(p))
        fn = mime.own_filename(p)
        if fn:
            out.append(fn)
    return out


def check_promoted_set(
    recs: list[dict[str, Any]], world: World, raws: dict[str, bytes] | None = None
) -> list[str]:
    """3.9 (b): one value per (entity, attribute) over the promoted set; every name slot from the world and holding
    its entity's gated key (M-4 d); no group's surface or core in another group's messages (M-4 c: surfaces AND
    cores, over every written text when the bytes are given, world.cross_group_hits)."""
    fails: list[str] = []
    triples = [
        (f["entity_id"], f["attribute"], f["value"])
        for r in recs
        if r["tranche"] == "P"
        for f in r["facts"]
    ]
    for e, a, v in one_value_conflicts(triples):
        fails.append(f"one-value: {e} {a} {v}")
    ids = {x.id for x in world.entities}
    for r in recs:
        for n in r["names"]:
            if n["entity_id"] not in ids:
                fails.append(f"{r['message_key']}: a name slot names no world entity")
        fails += check_names(r, world) if all(n["entity_id"] in ids for n in r["names"]) else []
    by_group: dict[str, list[str]] = {}
    for r in recs:
        txt = r["expect"].get("body_text") or r["expect"]["html"]["oracle_text"]
        by_group.setdefault(r["group"], []).append(txt)
        if raws is not None and r["message_key"] in raws:
            by_group[r["group"]] += written_texts(raws[r["message_key"]])
    for eid, grp, other in cross_group_hits(world, by_group):
        fails.append(f"cross-group: {eid} ({grp}) appears in group {other}")
    return fails


# ---------------------------------------------------------------- km-code preconditions (never scored outcomes)
def km_parse(raw: bytes) -> Any:
    from km.ingest.eml import parse_eml

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "m.eml"
        p.write_bytes(raw)
        return parse_eml(p)


def measured_language(body_markdown: str, cfg: dict[str, Any]) -> str:
    from km.ingest.langdetect import label_text

    return label_text(body_markdown, cfg).language


def verbatim_precondition(reply_raw: bytes, anc_raw: bytes, quoted_sentinels: list[str]) -> bool:
    from km.ingest.eml import verbatim_quoted_spans

    rb = km_parse(reply_raw).body_markdown
    ab = km_parse(anc_raw).body_markdown
    spans = verbatim_quoted_spans(rb, ab)
    for s in quoted_sentinels:
        k = rb.find(s)
        if k < 0 or not any(a <= k and k + len(s) <= b for a, b in spans):
            return False
    return True


def pdf_pages_have_text(pdf: bytes, cfg: dict[str, Any]) -> bool:
    import fitz

    from km.ingest.parse import page_needs_ocr

    d = fitz.open(stream=pdf, filetype="pdf")
    return all(len(pg.get_text()) >= 400 and not page_needs_ocr(pg.get_text(), cfg) for pg in d)


# ---------------------------------------------------------------- fold r1: fact keys, children read back, flowed lines
_SENT_END = ".!?。！？"


def sentence_at(text: str, start: int, end: int) -> str:
    """The sentence of ``text`` that holds [start, end): from the previous sentence end or paragraph break (a blank
    line, quoted or not) to the next."""
    lefts = [text.rfind(c, 0, start) for c in _SENT_END]
    lefts += [text.rfind(b, 0, start) for b in ("\n\n", "\n>\n")]
    rights = [i for i in [text.find(c, end) for c in _SENT_END] if i >= 0]
    rights += [i for i in (text.find("\n\n", end), text.find("\n>\n", end)) if i >= 0]
    return text[max(lefts) + 1 : min(rights) if rights else len(text)]


def _key_ok(world: World, bank: banks.Bank, f: dict[str, Any], sentence: str) -> list[str]:
    out: list[str] = []
    ks = key(sentence)
    if key(world.entity(f["entity_id"]).canonical_name) not in ks:
        out.append(f"M-5: fact {f['fact_id']}: its sentence does not name {f['entity_id']}")
    word = bank.attribute_words.get(f["attribute"])
    if word is None or key(word) not in ks:
        out.append(f"M-5: fact {f['fact_id']}: its sentence does not word {f['attribute']!r}")
    return out


def check_fact_keys(rec: dict[str, Any], world: World, bank: banks.Bank) -> list[str]:
    """M-5: each fact's key describes the sentence that carries it: that sentence names the key's entity (its
    canonical name) and words the key's attribute (the bank's attribute word); body, quoted, forwarded and inner
    forwarded facts alike (children: check_children)."""
    e = rec["expect"]
    frame = e["body_text"] if e["content_type"] == "text/plain" else e["html"]["oracle_text"]
    fails: list[str] = []
    for f in rec["facts"]:
        fails += _key_ok(world, bank, f, sentence_at(frame, f["start"], f["end"]))
    for fw in rec["forwarded"]:
        for f in fw["facts"]:
            fails += _key_ok(world, bank, f, sentence_at(fw["body_text"], f["start"], f["end"]))
    return fails


def _xml_text(xml: bytes, para_end: str) -> str:
    import html as _h

    s = xml.decode("utf-8").replace(para_end, "\n\n")
    return _h.unescape(re.sub(r"<[^>]+>", "", s))


def child_text(content_type: str, payload: bytes) -> tuple[str, int] | None:
    """The generator's own reading of a child (no km code): its text and its page or slide count (1 for a one-part
    text child); None for an image (no fact). PDFs are read with PyMuPDF directly, as the review's A6 did."""
    import io
    import zipfile

    if content_type.startswith("image/"):
        return None
    if content_type.endswith("wordprocessingml.document"):
        z = zipfile.ZipFile(io.BytesIO(payload))
        return _xml_text(z.read("word/document.xml"), "</w:p>"), 1
    if content_type.endswith("spreadsheetml.sheet"):
        z = zipfile.ZipFile(io.BytesIO(payload))
        sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        return "\n\n".join(_xml_text(z.read(n), "</row>") for n in sheets), len(sheets)
    if content_type.endswith("presentationml.presentation"):
        z = zipfile.ZipFile(io.BytesIO(payload))
        slides = sorted(n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
        return "\n\n".join(_xml_text(z.read(n), "</a:p>") for n in slides), len(slides)
    if content_type == "application/pdf":
        import fitz

        d = fitz.open(stream=payload, filetype="pdf")
        return "\n\n".join(pg.get_text() for pg in d), d.page_count
    if content_type == "text/html":
        return _xml_text(payload, "</p>"), 1
    return payload.decode("utf-8"), 1


#: n-5 (3.3 NIT-f): a child of at most 2 page-equivalents; a text child's UTF-8 byte count bounds its token count
#: (no token covers less than one byte), so 1,600 bytes is a sufficient bound for 1,600 chunk tokens.
MAX_PAGES = 2
MAX_TEXT_CHILD_BYTES = 1600


def check_children(raw: bytes, rec: dict[str, Any], world: World, bank: banks.Bank) -> list[str]:
    """m-6 and n-5: every child is found in the file by its payload hash (own walk, nested forwards included), each
    child fact's sentinel occurs exactly once in the child's own text and its sentence carries its key, and each
    child is at most 2 page-equivalents."""
    fails: list[str] = []
    payloads = {
        hashlib.sha256(mime.own_payload(p)).hexdigest(): (p.content_type, mime.own_payload(p))
        for p in mime.own_walk(raw)
        if not p.multipart and p.content_type != "message/rfc822"
    }
    kids = list(rec["children"]) + [c for fw in rec["forwarded"] for c in fw["children"]]
    seen: set[str] = set()
    for c in kids:
        if c["payload_sha256"] in seen:
            continue
        seen.add(c["payload_sha256"])
        got = payloads.get(c["payload_sha256"])
        if got is None:
            fails.append(f"m-6: child {c['filename']} not in the file")
            continue
        ct, payload = got
        read = child_text(ct, payload)
        if read is None:
            if c["facts"]:
                fails.append(f"m-6: image child {c['filename']} carries facts")
            continue
        text, pages = read
        if ct in ("application/pdf",) or ct.endswith("presentationml.presentation"):
            if pages > MAX_PAGES:
                fails.append(f"n-5: child {c['filename']} has {pages} pages or slides")
        elif len(text.encode("utf-8")) > MAX_TEXT_CHILD_BYTES:
            fails.append(f"n-5: child {c['filename']} is over {MAX_TEXT_CHILD_BYTES} bytes of text")
        nt = locate.normalize(text)[0]
        for f in c["facts"]:
            if locate.count_overlapping(nt, locate.normalize(f["sentinel"])[0]) != 1:
                fails.append(f"m-6: child fact {f['fact_id']} is not once in {c['filename']}")
                continue
            k = text.find(f["sentinel"])
            if k < 0:
                fails.append(f"m-6: child fact {f['fact_id']} is split in {c['filename']}")
                continue
            fails += _key_ok(world, bank, f, sentence_at(text, k, k + len(f["sentinel"])))
    return fails


def flowed_lines_ok(logical: list[tuple[int, str]]) -> bool:
    """n-5 (3.3 MINOR-10): no flowed logical line's content starts with '>' or a space (refused, not stuffed)."""
    return not any(c[:1] in (">", " ") for _d, c in logical)
