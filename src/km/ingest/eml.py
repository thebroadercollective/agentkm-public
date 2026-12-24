"""EML path (FR-I6, Design §4.4, addendum #10/D-IMPL-5).

Two functions matching identify's two-phase handler contract (plan review
P-1/P-9): `parse_eml` is prepare-side (pure, no DB); `commit_eml` is
commit-side (runs inside identify's single transaction).

`parse_eml` (email stdlib, policy=default): headers From/Date/Subject/
Message-ID/In-Reply-To, `doc_date` from Date, body = HTML part preferred
(sanitized via the Task-7 helper) else text/plain, marker-pattern quoted
spans (:func:`detect_quoted_spans`; each form unit-tested), attachment parts.

`commit_eml`: `documents.meta.headers` + `doc_date` writes; the ancestor
verbatim-match quoted-span pass (In-Reply-To → `meta.headers.message_id`
lookup, ancestor canonical text from `derived/canon/`, exact common
substrings ≥ `MIN_VERBATIM_CHARS`) whose spans land in
`documents.meta.quoted_spans_ancestor` (body-markdown frame, page 0);
attachment `ingest_file(conn, …)` calls with `parent_link=(doc_id,
'attachment', {filename, mime_part, message_id})` (#10 — duplicate
attachments no-op the pipeline but still link; the (parent, child, kind) PK
collapses identical parts, D-IMPL-5). One txn — fast DB writes only: the
body PageText is written ONCE, by identify's prepare, and never re-written
here (OI-12 pinned resolution; Task 9's normalize UNIONS
`meta.quoted_spans_ancestor` with the PageText spans when building
`meta.quoted_spans_canonical`).

Ancestor ordering (OI-12; OI-1190, session 147 lane s147-emlorder): the
identify-time pass above fires only when the ancestor already has its
canonical artifact, which within one submit it never has (every identify job
runs before any ancestor reaches normalize: 45 of 45 corpus pairs, B11). The
pass therefore ALSO runs at the reply's NORMALIZE (``km.ingest.normalize``),
before the canonical text and any chunk of the reply exist, reading the
ancestor through :func:`read_ancestor`: while the ancestor exists without a
canon (or is not found while an e-mail identify job is still pending) the
reply's normalize re-queues itself with a delay, bounded by a number of waits;
past the bound it proceeds pattern-only and records the
``ingest.eml_ancestor_wait_expired`` degradation. The matcher
(:func:`verbatim_quoted_spans`) is the same at both sites.

Quote-marker notes (OI-918 line 3): the lines that introduce a copied message
are known in ten languages, wrapped over up to three physical lines or glued
onto one by the HTML conversion (:func:`introducing_lines`). What such a line
marks extends to END OF BODY (D-IMPL-19: Outlook and every HTML mail put the
unprefixed original below it) unless the copy is ``>``-prefixed, when the
prefix says where it ends (:func:`detect_quoted_spans`). An inline answer
inside an UNPREFIXED copy is still over-marked (quoted chunks stay retrievable
but yield no claims). A forward that says so ("Forwarded message") is not a
copy: its original is usually not in the corpus, so its facts would be lost.
Outlook announces no forward; its header block is read as a reply's.
"""

from __future__ import annotations

import codecs
import email
import email.policy
import json
import re
import tempfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import text as sqltext

from km.common.config import effective_config
from km.common.db import allowlist_read
from km.common.degradations.record import record as record_degradation
from km.common.spanmap import canon_paths, read_canon_file
from km.ingest.intake import ingest_file
from km.ingest.mojibake import (
    MOJIBAKE_SUSPECT_CLASS,
    WINDOWS_CODE_PAGE,
    BodyRepair,
    MojibakeEvidence,
    mojibake_evidence,
    repair_body_text,
    shape_reading,
)
from km.ingest.pagetext import fold_cr
from km.ingest.parse import _normalize_typography, html_to_markdown
from km.orchestrator.hold import HELD_SQL

if TYPE_CHECKING:
    from email.message import EmailMessage, MIMEPart

    from sqlalchemy.engine import Connection

    from km.orchestrator.core import StageContext

# Design §4.4: exact common substrings of at least this many chars against an
# in-corpus ancestor body are quoted (catches clients that don't mark quotes).
MIN_VERBATIM_CHARS = 200

# Header names surfaced into documents.meta.headers (lowercase, underscored).
_HEADER_KEYS = ("from", "date", "subject", "message-id", "in-reply-to")

# --- the line that introduces a copied message (OI-918 line 3) --------------------------------------
#
# Three forms, in the ten languages the common mail programs write them in (en ru zh fa ar de fr es it pt):
#   attribution  "On <date> at <time>, <name> <address> wrote:"      Gmail, Thunderbird, Apple Mail, Yahoo, Evolution
#   separator    "-----Original Message-----"                        Outlook, Coremail, NetEase, phone mail programs
#   header block "From: … Sent: … To: … Subject: …"                  Outlook, Exchange web mail, Yahoo
# The words alone are never enough: a false hit takes the facts of the whole rest of the message, so an attribution
# must also carry what a program prints and a sentence does not (:func:`_is_attribution`), a separator its dashes on
# both sides, a header block its other labels.

#: What may stand before the first word of a line: blanks, bidi marks (Arabic, Persian), Markdown emphasis.
_LEAD = r"^[ \t*_\u200e\u200f\u202a-\u202e\u2066-\u2069]*"
#: The end of an attribution line.
_COLON_END = r"[ \t\u00a0\u202f*_\u200e\u200f\u202c\u2069]*[:：][ \t*_\u200e\u200f\u202c\u2069]*$"
#: The inside of an attribution. Plain-text mail is wrapped near column 76, so it may run over at most two line
#: ends, never into a blank or an already quoted (">") line.
_GAP = r"[^\n]{0,200}(?:\n(?![ \t]*(?:>|\n))[^\n]{0,200}){0,2}?"
#: After the verb, where the name follows it (German, Arabic).
_TAIL = r"[^\n:：]{0,120}(?:\n(?![ \t]*(?:>|\n))[^\n:：]{0,120})?"

#: Attribution: (first word, verb, does the name follow the verb).
_ATTRIBUTIONS: tuple[tuple[str, str, bool], ...] = (
    (r"(?:On|At)\b", r"\b(?:wrote|writes)", False),
    (r"Le\b", r"\ba[ \u00a0\n]écrit", False),
    (r"Am\b", r"\bschrieb\b", True),
    (r"El\b", r"\bescribió", False),
    (r"Il\b", r"\bha[ \n]scritto", False),
    (r"Em\b", r"\bescreveu", False),
    (r"", r"(?:写道|寫道)", False),
    (r"", r"\b(?:пишет|(?:на)?писала?)", False),
    (r"در\b", r"\bنوشت(?:ه است)?", False),
    (r"في\b", r"\bكتبت?\b", True),
    (r"في\b", r"\bتمت كتابة ما يلي بواسطة\b", True),
)
_ATTRIBUTION_RES: tuple[tuple[re.Pattern[str], re.Pattern[str], bool], ...] = tuple(
    (
        re.compile(f"{_LEAD}{lead}{_GAP}{verb}{_TAIL if after else ''}{_COLON_END}", re.MULTILINE),
        re.compile(verb),
        after,
    )
    for lead, verb, after in _ATTRIBUTIONS
)

#: Two forms that need no second look. "писал(а)" is a mail word (Thunderbird); and Gmail and Yandex print no verb in
#: Russian: 'вт, 3 нояб. 2026 г. в 09:15, Имя <адрес>:'.
_RU_ATTRIBUTION_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"^[^\n]{0,300}писал\(а\):[ \t]*$", re.MULTILINE),
    re.compile(
        rf"{_LEAD}(?:(?:пн|вт|ср|чт|пт|сб|вс)\.?,?[ ]+)?\d{{1,2}}[ .][^\n]{{0,30}}\d{{4}}(?:[ ]г\.)?,?[ ](?:в[ ])?"
        rf"\d{{1,2}}:\d{{2}},?[ ]{_TAIL}<[^<>\s]+@[^<>\s]+>{_COLON_END}",
        re.MULTILINE,
    ),
)

#: What a mail program prints in an attribution: the address in angle brackets (list archives write "@" as a word) …
_BRACKETED_ADDRESS = re.compile(
    r"<[^<>]{0,120}(?:@|[ ](?:en|at|em|à|bei|chez|alle)[ ])[^<>]{1,120}>"
)
#: … or a clock time beside a date, then a name.
_CLOCK = re.compile(r"(?<![\d./-])\d{1,2}(?:[:٫.]|[ ]?h[ ]?)\d{2}(?![\d./-])")
_DATE = re.compile(r"\d{4}|\d{1,2}[./-]\d{1,2}[./-]\d{2}")
#: What may stand between the clock time and the name: seconds, am/pm, time zone, "Uhr", punctuation ("?" is a lost
#: narrow space).
_AFTER_CLOCK = re.compile(
    r"(?::\d{2})?(?:[\s,،?()]|[ap]\.?[ ]?m\b\.?|AM\b|PM\b|Uhr\b|ч\.|(?:GMT|UTC)?[+-]\d{1,2}:?\d{0,2}|(?:GMT|UTC|CES?T|MSK)\b)*"
)
#: A sentence, not a name: it opens with an article or a pronoun, or (Cyrillic) with a small letter.
#: "On 3 November 2026 at 9:15 the operator wrote:" is the text of a report.
_NO_NAME = re.compile(
    r"(?:the|an?|our|my|his|her|their|he|she|they|we|I|it"
    r"|der|die|das|ein|eine|unsere?|er|sie|wir|ich|man"
    r"|les?|la|une?|notre|il|elle|on|nous|je"
    r"|el|los|las|un[oa]?|nuestr[oa]|él|ella|yo"
    r"|lo|gli|nostr[oa]|lui|lei|io"
    r"|os?|as|uma?|noss[oa]|ele|ela|eu)\s|l['’]|[а-яё]"
)
_NAME_WORDS_MAX = 6
#: Chinese, Persian and Arabic have no small letters to tell a name by. Without an address only the numeric date and
#: time a program prints side by side counts: '在 2026/11/4 18:42, 某某 写道:'.
_CASELESS = re.compile(r"[\u0600-\u06ff\u4e00-\u9fff]")
_NUMERIC_STAMP = re.compile(r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}[,،]?[ ]+\d{1,2}:\d{2}")

#: Separator labels, always between dashes.
_SEPARATOR_LABELS = (
    "Original Message",
    "Исходное сообщение",
    "Ursprüngliche Nachricht",
    "Original-Nachricht",
    "Originalnachricht",
    "Message d['’]origine",
    "Message original",
    "Mensaje original",
    "Messaggio originale",
    "Mensagem original",
    "(?:回复的|回復的)?(?:原始|原)[邮郵]件",
    "[邮郵]件原件",
    "پیام اصلی",
    "الرسالة الأصلية",
    "رسالة أصلية",
)

#: Header block labels: (From, Sent, Date, Subject). "Sent" is a mail word and is enough right below "From"; "Date" is
#: an ordinary one and needs "Subject" too.
_HEADER_LABELS: tuple[tuple[str, str, str, str], ...] = (
    ("From", "Sent", "Date", "Subject"),
    ("От(?: кого)?", "Отправлено", "Дата(?: отправки)?", "Тема"),
    ("Von", "Gesendet(?: am)?", "Datum", "Betreff"),
    ("De", "Envoyé(?: le)?", "Date", "Obje?t"),
    ("De", "Enviado(?: el)?", "Fecha", "Asunto"),
    ("De", "Enviad[ao](?: em)?", "Data", "Assunto"),
    ("Da", "Inviato(?: il)?", "Data", "Oggetto"),
    ("发件人|寄件者|寄件人", "发送时间|傳送時間|寄件日期", "日期|时间|時間", "主题|主題|主旨"),
    ("از", "ارسال شده|زمان ارسال", "تاریخ", "موضوع"),
    ("من", "تم الإرسال|تاريخ الإرسال|أ?رسلت", "التاريخ", "الموضوع"),
)
_LABEL_COLON = r"[*_ \t\u00a0]*[:：]"


def _header_block(sender: str, sent: str, date: str, subject: str) -> str:
    """The labels stand on lines of their own, or, after the HTML conversion, all on ONE line, glued to the value
    before them ("…11:05收件人: …"): the later ones are looked for anywhere in the next 600 characters."""
    return (
        rf"{_LEAD}(?:{sender}){_LABEL_COLON}(?="
        rf"[^\n]{{1,200}}?\n?[ \t*_]*(?:{sent}){_LABEL_COLON}"
        # "Date" and "Subject" are words of a form too: there the sender must be an address
        rf"|(?=[^\n]{{1,200}}(?:@| en )|[\s\S]{{1,600}}?(?:{sent}){_LABEL_COLON})"
        rf"(?=[\s\S]{{1,600}}?(?:{sent}|{date}){_LABEL_COLON})[\s\S]{{1,600}}?(?:{subject}){_LABEL_COLON})"
    )


_SEPARATOR_RE = re.compile(
    rf"^[ \t]*[-_]{{2,}}\s*(?:{'|'.join(_SEPARATOR_LABELS)})\s*[-_]{{2,}}"
    # alone on its line, or with the copied header glued to it by the HTML conversion
    rf"(?=[ \t]*$|[ \t]*(?:{'|'.join(h[0] for h in _HEADER_LABELS)}){_LABEL_COLON})",
    re.MULTILINE | re.IGNORECASE,
)
_HEADER_RES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(_header_block(*labels), re.MULTILINE) for labels in _HEADER_LABELS
)

#: The line that announces a FORWARD, on the last line above a header block. Nobody answers a forward's text in the
#: same mail, and its original is usually not in the corpus: marked as a copy, its facts would be lost altogether.
_FORWARD_LINE = re.compile(
    r"forwarded message|(?:пересылаемое|пересланное|перенаправленное) сообщение|weitergeleitete nachricht"
    r"|(?:message|courriel) transféré|mensaje reenviado|messaggio inoltrato|mensagem encaminhada|(?:转发|轉寄|轉發)的?(?:郵件|邮件|信件|訊息|消息)"
    r"|پیام (?:هدایت|باز ?ارسال|فوروارد)|رسالة (?:معاد|مُعاد) (?:توجيهها|إرسالها)",
    re.IGNORECASE,
)


#: A forward by its own subject: Outlook prints no forwarding line, only this first prefix. "Re: FW: x" is an answer.
_FORWARD_SUBJECT = re.compile(
    r"\s*(?:\[[^\]]*\]\s*)*(?:fwd?|wg|tr|rv|i|enc|пересл|пер|转发|轉寄|轉發|هدایت|ارسال|إعادة توجيه)\s*[:：]",
    re.IGNORECASE,
)


def _announces_forward(above: str) -> bool:
    lines = above.rstrip().rsplit("\n", 1)
    return _FORWARD_LINE.search(lines[-1][-200:]) is not None


def _is_attribution(line: str, verb: re.Pattern[str], name_after: bool) -> bool:
    """Does this candidate carry what a mail program prints? An address in angle brackets, or a clock time beside a
    date and then something that can be a name."""
    if _BRACKETED_ADDRESS.search(line):
        return True
    clock = _CLOCK.search(line)
    if clock is None or not _DATE.search(line):
        return False
    verbs = list(verb.finditer(line, clock.end()))
    if not verbs:
        return False
    if _CASELESS.search(line) and not _NUMERIC_STAMP.search(line):
        return False
    if name_after:
        name = line[verbs[0].end() :]
    else:
        after = _AFTER_CLOCK.match(line, clock.end())
        name = line[after.end() if after else clock.end() : verbs[-1].start()]
    name = name.strip(" \t\n\u00a0:：,،*_")
    return 0 < len(name.split()) <= _NAME_WORDS_MAX and _NO_NAME.match(f"{name} ") is None


def introducing_lines(body: str, *, forward: bool = False) -> list[tuple[int, int]]:
    """(start, end) of every line that introduces a copied message, in body order. An attribution that a wrap spread
    over two or three lines is one line here; it starts at the LAST line start that still carries the whole evidence,
    so a sentence of the sender's just above it stays his. ``forward``: the mail is one by its own subject, so its
    separators and header blocks introduce what it brings, not a copy (:data:`_FORWARD_LINE` says why)."""
    hits = [(m.start(), m.end()) for pat in _RU_ATTRIBUTION_RES for m in pat.finditer(body)]
    if not forward:
        hits.extend((m.start(), m.end()) for m in _SEPARATOR_RE.finditer(body))
        hits.extend(
            (m.start(), m.end())
            for pat in _HEADER_RES
            for m in pat.finditer(body)
            if not _announces_forward(body[: m.start()])
        )
    for pat, verb, name_after in _ATTRIBUTION_RES:
        for m in pat.finditer(body):
            starts = [m.start(), *(m.start() + n.end() for n in re.finditer(r"\n", m.group(0)))]
            for start in reversed(starts):
                inner = pat.match(body, start, m.end())
                if inner is not None and _is_attribution(inner.group(0), verb, name_after):
                    hits.append((start, m.end()))
                    break
    return sorted(hits)


# A contiguous block of ">"-prefixed lines (including bare ">" separators).
_QUOTE_BLOCK_RE = re.compile(r"^>.*(?:\n>.*)*", re.MULTILINE)


@dataclass(frozen=True)
class EmlAttachment:
    filename: str
    mime_part: int
    content: bytes
    content_type: str


@dataclass(frozen=True)
class EmlParsed:
    headers: dict  # from/date/subject/message_id/in_reply_to (lowercase keys)
    doc_date: str | None  # ISO date from the Date header, if parseable
    body_markdown: str  # sanitized body (HTML part preferred)
    quoted_spans: list[tuple[int, int]] = field(default_factory=list)  # offsets into body_markdown
    attachments: list[EmlAttachment] = field(default_factory=list)
    #: Charset that produced `body_markdown` — the BODY part's declared `charset=`
    #: (`us-ascii` per RFC 2045 when it declares none), which is what the stdlib's
    #: `get_content()` decodes with. §A4 / OI-272: recorded into documents.meta.encoding
    #: by `commit_eml`, because the eml body PageText is written HERE, at identify time,
    #: and parse's eml branch never re-reads the raw bytes. None only when the message
    #: has no body part at all.
    body_encoding: str | None = None
    #: OI-917: the DECLARED body charset when the repair changed the decode (else None) and
    #: what the deterministic repair did (``km.ingest.mojibake``); counts only.
    declared_encoding: str | None = None
    body_repair: BodyRepair = field(default_factory=BodyRepair)
    #: OI-917: the residual-mojibake reading of the body (counts only); ``flagged`` makes the
    #: parse stage quarantine the document (ENCODING, reason ``mojibake``) instead of letting
    #: silently wrong text become claim-eligible. None when the message has no body part.
    mojibake: MojibakeEvidence | None = None
    #: Controller D-514: the shape heuristic's reading of the decoded body (counts only), written
    #: to documents.meta.mojibake_shape on every identify; None when there is no body part.
    mojibake_shape: dict | None = None


# --- span helpers (pure) -------------------------------------------------------------


def merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sort and merge overlapping/adjacent (start, end) half-open spans."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def detect_quoted_spans(body: str, *, forward: bool = False) -> list[tuple[int, int]]:
    """Marker-pattern quoted-region detection over the body markdown.

    A ``^>`` block quotes exactly its own extent. A line that introduces a copied message quotes from itself to the
    end of the body (D-IMPL-19: Outlook, web mail and every HTML mail leave the copy below it unprefixed), unless the
    copy is itself ``>``-prefixed: then the prefix says where the copy ends, and what the sender wrote under it (a
    mailing-list answer) stays his own. That is read from a ``>`` block right below the line, or anywhere below a line
    that opens the message (the answer cannot stand above it). Overlaps merge.
    """
    blocks = [(m.start(), m.end()) for m in _QUOTE_BLOCK_RE.finditer(body)]
    spans = list(blocks)
    for start, end in introducing_lines(body, forward=forward):
        below = next((b for b in blocks if b[0] >= end), None)
        if below is not None and not body[end : below[0]].strip():
            stop = below[1]
        elif below is not None and not body[:start].strip():
            stop = end
        else:
            stop = len(body)
        spans.append((start, stop if body[stop:].strip() else len(body)))
    return merge_spans(spans)


def verbatim_quoted_spans(body: str, ancestor_canonical: str) -> list[tuple[int, int]]:
    """Body spans that verbatim-match the ancestor's canonical text.

    Exact common substrings ≥ MIN_VERBATIM_CHARS (Design §4.4's second check —
    catches clients that don't mark quotes). SequenceMatcher with autojunk
    off: deterministic, and emails are small enough that the quadratic worst
    case is irrelevant.
    """
    matcher = SequenceMatcher(None, body, ancestor_canonical, autojunk=False)
    return merge_spans(
        [
            (block.a, block.a + block.size)
            for block in matcher.get_matching_blocks()
            if block.size >= MIN_VERBATIM_CHARS
        ]
    )


# --- prepare side (pure, no DB) ------------------------------------------------------


def _declared_codec(part: MIMEPart) -> str | None:
    """Python codec name of the part's declared charset (``iso8859-1`` for every Latin-1
    alias), or None when undeclared or unknown to Python."""
    label = part.get_content_charset()
    if not label:
        return None
    try:
        return codecs.lookup(label).name
    except LookupError:
        return None


@dataclass(frozen=True)
class _Body:
    markdown: str
    repair: BodyRepair
    evidence: MojibakeEvidence | None
    shape: dict | None = None


def _body(msg: EmailMessage) -> _Body:
    """HTML part preferred (sanitized to markdown via the Task-7 helper), else
    text/plain verbatim. Line endings normalized to \\n (span stability): CRLF AND a lone CR,
    by the pagetext choke point's own ``fold_cr`` (R-131-8) — the ancestor canon the verbatim
    matcher compares against holds LF only, so a surviving lone CR split a quoted passage (OI-641).

    Controller D-514: the shape reading (``km.ingest.mojibake.shape_reading``, counts only) is
    taken on the decoded part on EVERY call. Of the repair below only the iso-8859-1 ->
    windows-1252 remap (and its OI-1017 siblings) runs live (D-520, under ``latin1_part_is_cp1252``); the double-UTF-8 repair
    acts only while ``mojibake.SHAPE_HEURISTIC_ENABLED`` (OFF as shipped: the text is otherwise the
    base decode).

    OI-917: the decoded part is REPAIRED (``km.ingest.mojibake.repair_body_text``) BEFORE the
    html conversion and the typography pass, which collapse or delete codepoints the mojibake
    signature is made of (U+0085 NEL, U+00A0 NBSP, U+00AD SOFT HYPHEN). The residual reading is
    taken on that repaired decode (before NEL can be collapsed as whitespace) AND on the final
    markdown; the body is flagged when EITHER reading flags (the decoded one is kept when it
    does)."""
    part = msg.get_body(preferencelist=("html", "plain"))
    if part is None:
        return _Body(markdown="", repair=BodyRepair(), evidence=None)
    decoded = part.get_content()
    codec = _declared_codec(part)
    shape = shape_reading(decoded, codec)
    content, repair = repair_body_text(decoded, codec)
    decoded_evidence = mojibake_evidence(content)
    if part.get_content_type() == "text/html":
        content = html_to_markdown(content)
    markdown = fold_cr(_normalize_typography(content))
    final_evidence = mojibake_evidence(markdown)
    evidence = decoded_evidence if decoded_evidence.flagged else final_evidence
    return _Body(markdown=markdown, repair=repair, evidence=evidence, shape=shape)


def _body_markdown(msg: EmailMessage) -> str:
    """The body markdown alone (see :func:`_body`)."""
    return _body(msg).markdown


def parse_eml(raw_path: Path) -> EmlParsed:
    """Prepare-side: headers, body, marker-pattern quoted spans, attachment parts."""
    with open(raw_path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=email.policy.default)

    headers: dict[str, str] = {}
    for name in _HEADER_KEYS:
        value = msg.get(name)
        if value is not None:
            # OI-916's class, controller D-491: a decoded header can carry a NUL (an RFC 2047
            # encoded word "=?utf-8?q?…=00…?=") or a lone surrogate, which jsonb (meta.headers,
            # the attachment link meta's message_id) and the In-Reply-To lookup's bound text
            # parameter cannot hold — the WHOLE e-mail failed. Sanitised ONCE, here, so every
            # consumer of ``headers`` gets a storable value.
            headers[name.replace("-", "_")] = pg_safe_text(str(value).strip())

    doc_date: str | None = None
    if headers.get("date"):
        try:
            parsed_date = parsedate_to_datetime(headers["date"])
        except ValueError:
            parsed_date = None
        if parsed_date is not None:
            doc_date = parsed_date.date().isoformat()

    body_part = msg.get_body(preferencelist=("html", "plain"))
    body_read = _body(msg)
    body = body_read.markdown
    # §A4 / OI-272. The stdlib content manager decodes a text part with
    # `get_param('charset', 'ASCII')`, so an undeclared part IS us-ascii here — the same
    # decision, recorded rather than re-derived. An html body part is handed to
    # `html_to_markdown` ALREADY decoded, so its inner `<meta charset>` never overrides
    # this (unlike the mhtml path, which passes raw bytes on purpose).
    body_encoding = None if body_part is None else (body_part.get_content_charset() or "us-ascii")
    declared_encoding: str | None = None
    if body_part is not None and body_read.repair.c1_as_cp1252:
        # OI-917, OI-1017: the C1 controls of a part declared iso-8859-1 were read as windows-1252
        # (the WHATWG reading of that label; -9, -11 and tis-620 have theirs); the EFFECTIVE decode is
        # what meta.encoding records, the declared label is kept beside it.
        declared_encoding = body_encoding
        body_encoding = WINDOWS_CODE_PAGE[_declared_codec(body_part) or ""]
    elif body_read.repair.changed:
        declared_encoding = body_encoding

    attachments: list[EmlAttachment] = []
    for i, part in enumerate(msg.walk()):
        if part.is_multipart() or part is body_part:
            continue
        filename = part.get_filename()
        if not filename:
            continue
        # decode=True yields bytes for a non-multipart part (None when the body is
        # missing/undecodable); the stdlib signature is not overloaded on the flag, so
        # narrow explicitly — anything but bytes stores as an empty attachment body.
        payload = part.get_payload(decode=True)
        attachments.append(
            EmlAttachment(
                filename=filename,
                mime_part=i,
                content=payload if isinstance(payload, bytes) else b"",
                content_type=part.get_content_type(),
            )
        )

    return EmlParsed(
        headers=headers,
        doc_date=doc_date,
        body_markdown=body,
        quoted_spans=detect_quoted_spans(
            body, forward=_FORWARD_SUBJECT.match(headers.get("subject") or "") is not None
        ),
        attachments=attachments,
        body_encoding=body_encoding,
        declared_encoding=declared_encoding,
        body_repair=body_read.repair,
        mojibake=body_read.evidence,
        mojibake_shape=body_read.shape,
    )


# --- commit side (inside identify's single transaction) ------------------------------


def _ancestor_verbatim_spans(
    conn: Connection, parsed: EmlParsed, derived_dir: Path
) -> list[tuple[int, int]]:
    """Verbatim-match spans against the In-Reply-To ancestor's canonical text.

    Gracefully empty when the ancestor is not ingested, or ingested but not
    yet normalized (no canonical artifact) — pattern-only detection then
    stands (OI-12 ordering limitation, module docstring)."""
    in_reply_to = parsed.headers.get("in_reply_to")
    if not in_reply_to:
        return []
    row = conn.execute(
        sqltext(
            "SELECT sha256 FROM km.documents"
            " WHERE meta->'headers'->>'message_id' = :mid"
            " ORDER BY ingested_at DESC, doc_id LIMIT 1"
        ),
        {"mid": in_reply_to},
    ).one_or_none()
    if row is None:
        return []
    canon_txt, _ = canon_paths(derived_dir, row.sha256)
    if not canon_txt.exists():
        return []
    return verbatim_quoted_spans(parsed.body_markdown, read_canon_file(canon_txt))


# --- the reply's normalize: the ancestor's state (OI-1190) -----------------------------------

#: The ancestor's canonical artifact exists: run the verbatim pass now.
ANCESTOR_READY = "ready"
#: The ancestor is ingested, has no canonical artifact yet and is not in a terminal status: wait (bounded).
ANCESTOR_UNREADY = "unready"
#: No document carries the In-Reply-To Message-ID while an e-mail identify job is still queued or running (and not
#: held): the ancestor may simply not be identified yet (a long identify queue at a large ingest). Wait (bounded).
ANCESTOR_PENDING_IDENTIFY = "pending_identify"
#: No document carries the Message-ID and no e-mail identify job is pending: pattern-only, as before.
ANCESTOR_ABSENT = "absent"
#: The ancestor has no canonical artifact and is quarantined, rejected or superseded: none will come. Pattern-only.
ANCESTOR_TERMINAL = "terminal"
#: The states in which the reply's normalize waits (re-queues itself) until its bound.
ANCESTOR_WAIT_STATES = frozenset({ANCESTOR_UNREADY, ANCESTOR_PENDING_IDENTIFY})
#: Document statuses after which no canonical artifact will be written. Read only when the canon is absent (a canon
#: that exists is used whatever the status, as the identify-time pass always did). An ancestor whose job FAILED or is
#: HELD stays 'processing': the reply waits to its bound (an operator requeue or release inside it still lets the
#: reply mark its quote) and then records the degradation. The ancestor's own jobs are deliberately not read.
TERMINAL_STATUSES = frozenset({"quarantined", "rejected", "superseded"})

#: ONE statement, so the two reads share one snapshot: read separately, the ancestor's identify could
#: commit between "no document carries the Message-ID" and "no e-mail identify job is pending", and the reply would
#: proceed pattern-only, silently. The lookup is the identify-time pass's own (newest by ingested_at, then doc_id)
#: plus ``doc_id <> :reply`` (a message whose In-Reply-To is its own Message-ID must not wait for itself; at identify
#: its own headers were not yet written). The pending read runs only when nothing is found; it reaches km.jobs
#: THROUGH km.documents, so on the personal plane (km.jobs has no RLS, km.documents has) it sees this store's
#: documents only. A held document's identify job is not pending (hold.HELD_SQL): it is not being processed.
_ANCESTOR_SQL = sqltext(
    "SELECT a.doc_id, a.sha256, a.status, a.anc_in_reply_to,"
    " CASE WHEN a.doc_id IS NULL THEN EXISTS ("
    "   SELECT 1 FROM km.jobs JOIN km.documents d ON d.doc_id = km.jobs.doc_id"
    "    WHERE km.jobs.stage = 'identify' AND km.jobs.status IN ('queued', 'running')"
    "      AND d.ext = 'eml' AND d.doc_id <> :reply AND NOT "
    + HELD_SQL
    + " ) ELSE false END AS identify_pending"
    " FROM (SELECT 1) AS one"
    " LEFT JOIN LATERAL ("
    "   SELECT doc_id, sha256, status::text AS status,"
    "          COALESCE(meta->'headers'->>'in_reply_to', '') AS anc_in_reply_to"
    "     FROM km.documents"
    "    WHERE meta->'headers'->>'message_id' = :mid AND doc_id <> :reply"
    "    ORDER BY ingested_at DESC, doc_id LIMIT 1"
    " ) AS a ON true"
)


@dataclass(frozen=True)
class AncestorReading:
    """What the reply's normalize knows about its In-Reply-To ancestor (:func:`read_ancestor`)."""

    state: str
    ancestor_doc_id: str | None = None
    #: The ancestor carries an In-Reply-To of its own, so it may itself be waiting for ITS ancestor. The reply's
    #: bound then doubles (normalize), so a parent that gives up waiting still writes its canon before the child
    #: gives up: the child keeps the parent's quote (a depth-2 chain whose top never arrives).
    ancestor_is_reply: bool = False
    #: The ancestor's canonical text; set only when ``state == ANCESTOR_READY``.
    canon: str | None = None


def read_ancestor(
    conn: Connection, *, doc_id: object, in_reply_to: str, derived_dir: Path
) -> AncestorReading:
    """The In-Reply-To ancestor's state for the reply ``doc_id`` (OI-1190). Read only; never writes.

    Canon presence is read FIRST (the file the identify-time pass reads), status only when the canon is absent."""
    row = conn.execute(_ANCESTOR_SQL, {"mid": in_reply_to, "reply": doc_id}).one()
    if row.doc_id is None:
        return AncestorReading(
            state=ANCESTOR_PENDING_IDENTIFY if row.identify_pending else ANCESTOR_ABSENT
        )
    common = {"ancestor_doc_id": str(row.doc_id), "ancestor_is_reply": bool(row.anc_in_reply_to)}
    canon_txt, _ = canon_paths(derived_dir, row.sha256)
    if canon_txt.exists():
        return AncestorReading(state=ANCESTOR_READY, canon=read_canon_file(canon_txt), **common)
    if row.status in TERMINAL_STATUSES:
        return AncestorReading(state=ANCESTOR_TERMINAL, **common)
    return AncestorReading(state=ANCESTOR_UNREADY, **common)


#: OI-916: the scratch-file basename is bounded to this many UTF-8 BYTES — under the 255-byte
#: NAME_MAX of every Linux filesystem, with margin. A longer name made the commit-side write
#: raise OSError 36 and failed the WHOLE e-mail after 3 charged attempts.
MAX_ATTACHMENT_NAME_BYTES = 200
#: A suffix longer than this (UTF-8 bytes, dot included) is not kept as an extension: the
#: extension is also the raw-store name's suffix (``raw/<sha[:2]>/<sha>.<ext>``) and drives
#: routing, and no real extension is this long.
MAX_ATTACHMENT_SUFFIX_BYTES = 32


def pg_safe_text(value: str) -> str:
    """``value`` with every codepoint PostgreSQL text / jsonb cannot hold replaced by U+FFFD:
    NUL (U+0000; text rejects the byte, jsonb rejects ``\\u0000``) and lone surrogates (no UTF-8
    encoding exists). Length-preserving. OI-916: the as-attached name in the doc_links meta."""
    if "\x00" not in value and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        return value
    return "".join("\ufffd" if ch == "\x00" or 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in value)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """The longest prefix of ``text`` whose UTF-8 encoding fits ``max_bytes`` (codepoint-safe)."""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    return data[:max_bytes].decode("utf-8", errors="ignore")


def safe_attachment_name(filename: str) -> str:
    """Filesystem-safe basename for an as-attached filename.

    NUL bytes are removed and lone surrogates become U+FFFD (OI-916: a NUL made the scratch
    write raise ValueError, and neither can be stored in ``documents.filename``). Backslashes
    normalize to '/', path components strip to the basename, and degenerate results ('', '.',
    '..') fall back to 'attachment.bin' — `Path('..').name == '..'`, which would resolve to the
    scratch dir itself and crash identify's commit with IsADirectoryError, fail-looping the
    whole email on one hostile part name (review T13-DA-2). A name over
    :data:`MAX_ATTACHMENT_NAME_BYTES` UTF-8 bytes is cut at a codepoint boundary, KEEPING its
    extension (routing reads it); a suffix over :data:`MAX_ATTACHMENT_SUFFIX_BYTES` is never an
    extension, at any length — its dot becomes "_" (OI-916: the 255-byte NAME_MAX is about 128
    Cyrillic or 86 Chinese characters, and the raw store names objects ``<sha>.<ext>``). The
    as-attached name is kept in the doc_links meta (:func:`pg_safe_text` of it).
    """
    cleaned = pg_safe_text(filename.replace("\x00", ""))
    name = Path(cleaned.replace("\\", "/")).name
    if name in ("", ".", ".."):
        return "attachment.bin"
    # The extension is bounded FIRST, at any total length: it is also the raw-store name's
    # suffix (``<sha>.<ext>``, 65 bytes before it), so a short name with a 200-byte "extension"
    # fails the raw finalize just as a long name fails the scratch write. Each over-long
    # suffix's dot becomes "_" until the suffix (the previous dot segment, or none) fits.
    while len(Path(name).suffix.encode("utf-8")) > MAX_ATTACHMENT_SUFFIX_BYTES:
        dot = name.rfind(".")
        name = name[:dot] + "_" + name[dot + 1 :]
    if len(name.encode("utf-8")) <= MAX_ATTACHMENT_NAME_BYTES:
        return name
    suffix = Path(name).suffix
    stem = name[: len(name) - len(suffix)] if suffix else name
    stem = _truncate_utf8(stem, MAX_ATTACHMENT_NAME_BYTES - len(suffix.encode("utf-8")))
    return stem + suffix


def _link_meta(att: EmlAttachment, message_id: str | None) -> dict:
    """The doc_links meta of one attachment. OI-916: jsonb cannot hold NUL or a lone
    surrogate, so the as-attached name is stored through :func:`pg_safe_text` (each such
    codepoint -> U+FFFD) and ``filename_altered`` records that it was."""
    stored = pg_safe_text(att.filename)
    meta: dict = {"filename": stored, "mime_part": att.mime_part, "message_id": message_id}
    if stored != att.filename:
        meta["filename_altered"] = True
    return meta


def commit_eml(conn: Connection, doc: dict, parsed: EmlParsed, ctx: StageContext) -> None:
    """Commit-side: documents.meta (headers + quoted_spans_ancestor) and
    doc_date writes; ancestor verbatim-match quoted spans (>=200 chars, via
    In-Reply-To lookup) go to meta — the body PageText is never re-written
    (OI-12); attachment ingest_file(conn, ...) calls with parent_link
    (doc_id, 'attachment', {filename, mime_part, message_id}). One txn.
    """
    doc_id = doc["doc_id"]

    # Ancestor verbatim pass (OI-12 pinned resolution): spans are offsets into
    # body_markdown (= the page-0 PageText identify's prepare wrote). They live
    # in documents.meta.quoted_spans_ancestor; Task 9's normalize UNIONS them
    # with the PageText marker spans into meta.quoted_spans_canonical. Always
    # written (possibly []) so a re-run overwrites deterministically. The DB
    # lookup is a fast read and emails are small — commit stays fast.
    verbatim = _ancestor_verbatim_spans(conn, parsed, Path(ctx.derived_dir))
    meta_patch: dict = {
        "headers": parsed.headers,
        "quoted_spans_ancestor": [[s, e] for s, e in verbatim],
    }
    # OI-917: what the deterministic repair did and the residual-mojibake reading — counts
    # only, ALWAYS written (null when clean) so a re-run overwrites deterministically. The
    # parse stage's eml branch quarantines on ``mojibake.flagged``.
    meta_patch["encoding_repair"] = (
        {
            "declared": parsed.declared_encoding,
            "c1_as_cp1252": parsed.body_repair.c1_as_cp1252,
            "double_utf8_runs": parsed.body_repair.double_utf8_runs,
        }
        if parsed.body_repair.changed
        else None
    )
    # Controller D-514: the shape reading, ALWAYS written (null only with no body part), and an
    # info-tier ledger row when the RAW signature count reaches SIGNATURE_MIN — flag, not act: a
    # body the switched-off heuristic would have repaired or held is discoverable (the km status
    # 'instrumented events' line; per document this meta key), and nothing is rewritten or held.
    meta_patch["mojibake_shape"] = parsed.mojibake_shape
    if parsed.mojibake_shape is not None and parsed.mojibake_shape.get("suspect"):
        record_degradation(
            MOJIBAKE_SUSPECT_CLASS,
            severity="info",
            subject_type="document",
            subject_id=doc_id,
            detail=parsed.mojibake_shape,
            conn=conn,
        )
    meta_patch["mojibake"] = (
        {**parsed.mojibake.as_detail(), "flagged": True}
        if parsed.mojibake is not None and parsed.mojibake.flagged
        else None
    )
    if parsed.body_encoding is not None:
        # §A4 / OI-272: eml is the one text-bearing format whose canonical text is
        # produced at IDENTIFY time, so this is where its charset is recorded. Parse's
        # eml branch leaves ParsePrep.encoding None and its commit only writes a
        # non-null, so this value survives the rest of the pipeline.
        meta_patch["encoding"] = parsed.body_encoding
    conn.execute(
        sqltext(
            "UPDATE km.documents SET meta = meta || CAST(:m AS jsonb),"
            " doc_date = COALESCE(CAST(:dd AS date), doc_date) WHERE doc_id = :d"
        ),
        {"m": json.dumps(meta_patch), "dd": parsed.doc_date, "d": doc_id},
    )

    if parsed.attachments:
        # PUS-P2-H1 (lane pus-pipe fold r1, F2): km.config is a corpus-global table; on the personal plane the
        # stage connection is a personal one (its copy is global-empty), so the read goes through the read allowlist
        # (the caller's connection, unchanged, on the corpus plane)
        with allowlist_read(conn) as cfg_conn:
            cfg = effective_config(cfg_conn, ctx.config.toml)
        with tempfile.TemporaryDirectory(prefix="km-eml-att-") as tmpdir:
            for att in parsed.attachments:
                # Basename only — a hostile "../../x" filename must not escape
                # the scratch dir; NUL-free and length-bounded (OI-916) so no name can
                # fail the write; the as-attached name is preserved in meta.
                safe_name = safe_attachment_name(att.filename)
                part_dir = Path(tmpdir) / str(att.mime_part)
                part_dir.mkdir()
                tmp_file = part_dir / safe_name
                tmp_file.write_bytes(att.content)
                # OI-66 / D-IMPL-140: unpacked children can never carry a manifest
                # row (the manifest keys curated-submission sha256s), so they take
                # the parent's resolved source_type instead of falling through to
                # glob/ext/'other' — stamped 'inherited' so the inference stays
                # auditable alongside explicit/manifest/glob/ext/default.
                ingest_file(
                    conn,
                    tmp_file,
                    source_type=doc["source_type"],
                    source_type_origin="inherited",
                    parent_link=(
                        doc_id,
                        "attachment",
                        _link_meta(att, parsed.headers.get("message_id")),
                    ),
                    cfg=cfg,
                    raw_dir=Path(ctx.raw_dir),
                )
