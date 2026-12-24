"""OI-917 (owner R-142-292): deterministic mojibake repair and detection for e-mail bodies.

THE DEFECT (design id EML-C5). Two mislabels decode with ZERO U+FFFD, so Gate A's ENCODING
(U+FFFD fraction) and GARBLED (alnum fraction) checks both pass and the wrong text became
chunked and claim-eligible:

1. cp1252 text labelled ``iso-8859-1``: the cp1252 punctuation bytes 0x80..0x9F (curly
   quotes, dashes, the ellipsis, the euro sign) decode as the C1 CONTROL characters
   U+0080..U+009F. One of them, U+0085 (NEL, cp1252's ellipsis), is a Unicode WHITESPACE and
   LINE-BREAK codepoint (``str.isspace``, regex ``\\s`` and ``str.splitlines`` all honour it),
   so it disappears silently into whitespace handling downstream.
2. Double-encoded UTF-8: UTF-8 bytes once decoded as Latin-1 / cp1252 and re-encoded as UTF-8
   ("Ð\\x9fÑ\\x80" for "Пр", "Ã©" for "é"). Its signature includes U+0085, U+00A0 (NBSP) and
   U+00AD (SOFT HYPHEN) — codepoints that ``html_to_markdown`` and ``normalize_typography``
   collapse or DELETE ("í" -> "Ã" + U+00AD -> "Ã" after the soft-hyphen strip), so the repair
   must run on the freshly decoded MIME part, before either of them.

REPAIR (only where total, lossless and deterministic):

- :func:`remap_c1_as_cp1252` — for a part DECLARED ``iso-8859-1`` (WHATWG Encoding: that label
  IS windows-1252), each C1 control whose byte is defined in cp1252 becomes the cp1252
  character. Latin-1 and cp1252 agree on every other byte, so this equals a strict cp1252
  decode of the raw bytes wherever that decode is defined; the five bytes cp1252 leaves
  undefined (0x81 0x8D 0x8F 0x90 0x9D) stay C1 and are FLAGGED below. The same holds for the
  other labels the standard equates with a windows code page (OI-1017, :data:`WINDOWS_CODE_PAGE`):
  iso-8859-9 is windows-1254, iso-8859-11 and tis-620 are windows-874.
- :func:`repair_double_utf8` — every maximal run of characters that map 1:1 back to a single
  byte (Latin-1 range, plus the 27 cp1252 0x80..0x9F characters) and holds a non-ASCII
  character is re-encoded to those bytes and STRICT-decoded as UTF-8. The run is replaced only
  when the decode succeeds over the WHOLE run and yields no C1 control, no U+FFFD and no
  surrogate / private-use / unassigned codepoint, AND passes the over-repair guard
  (:func:`_plausible` rules 1-9 and :func:`_capital_coincidence` rule 7; the generated sweep
  ``probes/over_repair_sweep.py`` measures them). Genuine Latin-1 prose rarely forms
  valid UTF-8 over a whole run (any accented letter followed by an ASCII letter — "café", "NÃO",
  "AÇÃO" — is an invalid sequence), but a short German or French line can ("Johann Strauß’"
  is DF 92, a valid NKo letter); the guard is what refuses those. The price: a double-encoded
  run with a single accented letter ("cafÃ©") is not repaired, and, holding one signature, is
  not flagged either. Applied to a fixed point (at most :data:`MAX_REPAIR_PASSES`) so a doubly
  double-encoded body also heals.

The repaired string is what becomes the body PageText, so every chunk, claim span and quote
is an offset into the REPAIRED canonical text (INV.01 holds against the stored canon; nothing
is mapped back onto the mojibake).

FLAG (when repair is not total): :func:`mojibake_evidence` counts the residue — C1 controls
left in the text, and double-UTF-8 signatures (a lead character U+00C2..U+00F4 whose following
characters byte-map to a VALID UTF-8 sequence, EXCEPT a sequence of a shape the repair guard
itself refuses as a coincidence of genuine text — :func:`_sequence_coincidence`, controller
D-502: the quarantine must not hold clean mail). A body is flagged when any C1 control remains
(design 5.3 F3: zero U+0080..U+009F in canonical text) or when signatures reach
:data:`SIGNATURE_MIN` and :data:`SIGNATURE_SHARE_MIN` of its byte-mappable non-ASCII
characters. :attr:`MojibakeEvidence.verdict` grades it (controller D-491): mojibake-shaped
residue (the signature rule, or more than :data:`C1_DEGRADE_MAX` C1 controls) becomes a
doc-scope ``ENCODING`` quarantine at the parse stage (alertable, admin-releasable); one or two
isolated C1 controls keep the document and its exact text, recorded as a DEGRADED region
(``ENCODING_RESIDUE``) whose claims resolve mints advisory. Never claim-eligible silently.

Pure functions, no I/O; counts only — no text is ever put into a verdict or a log.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

#: The C1 control block.
C1_FIRST = 0x80
C1_LAST = 0x9F

#: Controller D-514 (OI-917, owner R-142-292): the SHAPE HEURISTIC — the double-UTF-8 run repair
#: AND the signature-count quarantine — is behind this ONE switch, OFF as shipped (the R5D_ENABLED
#: pattern). (Controller D-520: with the switch OFF the iso-8859-1 C1-as-cp1252 remap still runs
#: live, under the condition of :func:`latin1_part_is_cp1252` (review r3 O5). Switching it ON ALSO
#: changes that remap: :func:`would_repair_body_text` remaps every iso-8859-1 part UNCONDITIONALLY
#: (review r3 option O1), review r4 Q3.) Two review rounds showed some
#: shapes are both genuine text and mojibake, so zero rewrites, zero false holds and zero misses
#: cannot all hold while each ambiguous shape must be acted on. With it OFF the stored body text is
#: the base decode, byte for byte, except an iso-8859-1 part remapped as windows-1252; the e-mail
#: is still READ on every identify (counts persisted in
#: ``documents.meta.mojibake_shape``, an info-tier ``ingest.eml_mojibake_suspect`` ledger row when
#: the raw signature count reaches :data:`SIGNATURE_MIN`), and the C1-count rule
#: (:data:`C1_DEGRADE_MAX`) still degrades or quarantines. Switching it ON needs pre-registered
#: rewrite / hold / miss counts on the regression batteries (eval/reports/session-143/lanes/
#: s143-email/harness/), a choice of O1 (as coded) or O5 for the ON path's remap with the review r4
#: Q3 table, and its own review.
SHAPE_HEURISTIC_ENABLED = False

#: A repair pass is re-applied until nothing changes, at most this many times (triple encoding).
MAX_REPAIR_PASSES = 3

#: Residual double-UTF-8 signatures needed to flag (with the share below).
SIGNATURE_MIN = 3
#: …and their share of the body's byte-mappable non-ASCII characters. A double-encoded run is
#: about half lead characters; genuine German / French text holds the odd "ß“" pair among many
#: umlauts and accents, far below this share.
SIGNATURE_SHARE_MIN = 0.2

#: Controller D-491: at most this many C1 controls, with the signature rule NOT met, is an
#: ISOLATED residue (a stray U+0092 for an apostrophe): the document is kept with its exact text
#: and marked degraded, its claims advisory, instead of quarantined. Three or more, like
#: :data:`SIGNATURE_MIN`, is mojibake-shaped and quarantines. A CONVENTION, not a measurement:
#: 0 of 59 e-mails read (19 dev raw store, 40 repo eval/) hold any C1 control. A code constant,
#: deliberately not a km.toml lever.
C1_DEGRADE_MAX = 2
VERDICT_CLEAN = "clean"
VERDICT_DEGRADED = "degraded"
VERDICT_QUARANTINE = "quarantine"
#: The DEGRADED-region code of an e-mail body that kept one or two isolated C1 controls
#: (``km.ingest.quarantine.sync_encoding_residue_region`` writes it at parse). The document stays
#: active with its exact text (INV.01); resolve mints its claims advisory with reason
#: :data:`ENCODING_RESIDUE_REASON`; ``km status`` counts it on the 'degraded regions' line.
ENCODING_RESIDUE = "ENCODING_RESIDUE"
ENCODING_RESIDUE_REASON = "encoding_residue"
ENCODING_RESIDUE_AUDIT = "encoding_residue_region"
#: Rank of a verdict, for "the worse of two readings".
VERDICT_RANK = {VERDICT_CLEAN: 0, VERDICT_DEGRADED: 1, VERDICT_QUARANTINE: 2}

#: cp1252's 27 defined characters in 0x80..0x9F, character -> byte.
_CP1252_HIGH: dict[str, int] = {}
for _byte in range(C1_FIRST, C1_LAST + 1):
    try:
        _CP1252_HIGH[bytes([_byte]).decode("cp1252")] = _byte
    except UnicodeDecodeError:
        pass  # 0x81 0x8D 0x8F 0x90 0x9D: undefined in cp1252

#: Declared charset (Python codec name) -> the windows code page the WHATWG Encoding Standard reads that label as
#: (OI-1017): the two agree on every byte from 0xA1 up, and the code page also defines some of 0x80..0x9F. Only labels
#: the standard equates are here: iso-8859-2 / -5 / -7 stand for themselves there, and so does iso-8859-15.
WINDOWS_CODE_PAGE: dict[str, str] = {
    "iso8859-1": "windows-1252",
    "iso8859-9": "windows-1254",
    "iso8859-11": "windows-874",
    "tis-620": "windows-874",
}
_PYTHON_CODEC = {"windows-1252": "cp1252", "windows-1254": "cp1254", "windows-874": "cp874"}

#: Character categories a repaired run may NOT produce (control, surrogate, private use,
#: unassigned). Tab / LF / CR are the only controls allowed through.
_BAD_CATEGORIES = frozenset({"Cc", "Cs", "Co", "Cn"})
_ALLOWED_CONTROLS = frozenset("\t\n\r")


def _byte_of(ch: str) -> int | None:
    """The single byte ``ch`` came from under a Latin-1 / cp1252 mis-decode, else None."""
    o = ord(ch)
    if o < 0x100:
        return o
    return _CP1252_HIGH.get(ch)


def is_c1(ch: str) -> bool:
    return C1_FIRST <= ord(ch) <= C1_LAST


def count_c1(text: str) -> int:
    """C1 controls U+0080..U+009F, U+0085 (NEL, a whitespace codepoint) INCLUDED."""
    return sum(1 for ch in text if C1_FIRST <= ord(ch) <= C1_LAST)


def _windows_char(ch: str, page: str) -> str | None:
    """The character ``page`` defines for this C1 control, or None."""
    try:
        return bytes([ord(ch)]).decode(_PYTHON_CODEC[page])
    except UnicodeDecodeError:
        return None


def remap_c1_as_cp1252(text: str, page: str = "windows-1252") -> tuple[str, int]:
    """Each C1 control defined in the windows code page -> its character there. Returns (text, n mapped).

    Length-preserving (one codepoint for one codepoint). Callers apply it ONLY to a part declared with a label
    :data:`WINDOWS_CODE_PAGE` equates with ``page``; on any other label a C1 control is left for the flag."""
    if not any(C1_FIRST <= ord(ch) <= C1_LAST for ch in text):
        return text, 0
    out: list[str] = []
    n = 0
    for ch in text:
        mapped = _windows_char(ch, page) if C1_FIRST <= ord(ch) <= C1_LAST else None
        if mapped is None:  # not a C1 control, or undefined in the code page: stays, and is flagged
            out.append(ch)
        else:
            out.append(mapped)
            n += 1
    return "".join(out), n


def _decode_layer(run: str) -> str | None:
    """Strict UTF-8 decode of ``run``'s single-byte image; None when not total."""
    data = bytes(b for b in (_byte_of(ch) for ch in run) if b is not None)
    if len(data) != len(run):
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _is_clean(text: str) -> bool:
    for ch in text:
        if ch in _ALLOWED_CONTROLS:
            continue
        if ch == "\ufffd" or unicodedata.category(ch) in _BAD_CATEGORIES:
            return False
    return True


#: A repaired run must decode to at least this many non-ASCII codepoints. Real double encoding
#: converts EVERY non-ASCII character of the original, so a body yields many sequences; a
#: coincidence in genuine text ("Strauß’", "Spaß…", "3 ×\u00a05") yields one or two.
MIN_REPAIRED_CODEPOINTS = 2

#: Name prefixes of the scripts written without spaces between words, which genuinely sit next
#: to Latin letters ("PDF文件"); a coincidental pair cannot produce them in practice (they need a
#: three-byte lead U+00E3..U+00E9 followed by TWO continuation characters).
_UNSPACED_SCRIPTS = ("CJK ", "HIRAGANA ", "KATAKANA ", "HANGUL ", "BOPOMOFO ", "THAI ", "LAO ")
#: Latin Extended-B + IPA Extensions + Spacing Modifier Letters: in a decode, the shape of a
#: coincidence (an uppercase accented letter, word-final, before punctuation: "CAFÉ…" -> U+0245),
#: not of prose. The price: double-encoded Romanian / Vietnamese is flagged, not repaired.
_EXT_B_FIRST = 0x0180
_EXT_B_LAST = 0x02FF
#: Latin Extended-A (U+0100..U+017F): Polish / Czech / Turkish letters, and the decode of a
#: genuine "Å" + superscript ("Å²" -> U+0172). Rule 9: such a letter must have a letter beside it.
_EXT_A_FIRST = 0x0100
_EXT_A_LAST = 0x017F
#: Generic combining marks (decomposed Latin text: "e" + U+0301).
_COMBINING_FIRST = 0x0300
_COMBINING_LAST = 0x036F
#: Greek .. NKo: every codepoint a two-byte coincidence can reach above the Latin blocks.
_TWO_BYTE_FOREIGN_FIRST = 0x0370
_TWO_BYTE_FOREIGN_LAST = 0x07FF
#: Where a NON-letter at U+0800..U+FFFF may come out: general punctuation, currency, letterlike,
#: arrows, maths, shapes and dingbats ("’" "…" "€" "™" "✓" — the commonest real mojibake is
#: "â€™"; box drawing, braille and the supplemental arrows are left out), CJK
#: punctuation (U+3000..U+303F), CJK compatibility forms (U+FE30..U+FE4F) and fullwidth forms
#: (U+FF00..U+FFEF). Anything else (Indic or Myanmar digits, Ethiopic punctuation, hexagrams,
#: …) is the shape of a three-byte coincidence. Four-byte output (emoji) is not limited.
_HIGH_NON_LETTER_OK = (
    (0x2000, 0x23FF),  # punctuation, super/subscripts, currency, letterlike, number forms, arrows,
    # mathematical operators, miscellaneous technical
    (0x2460, 0x24FF),  # enclosed alphanumerics
    (0x25A0, 0x27BF),  # geometric shapes, miscellaneous symbols, dingbats (e-mail bullets)
    (0x3000, 0x303F),
    (0xFE30, 0xFE4F),
    (0xFF00, 0xFFEF),
)
#: Emoji presentation marks: variation selectors 15/16 and the combining keycap ("❤️", "1️⃣").
#: They sit on a symbol, a digit or each other, never on a letter.
_EMOJI_MARKS = frozenset("\ufe0e\ufe0f\u20e3")
#: Latin letters whose Unicode names do not start with LATIN.
_LATIN_EXTRA = frozenset("ªº")


def _is_latin(ch: str) -> bool:
    return ch in _LATIN_EXTRA or unicodedata.name(ch, "").startswith("LATIN ")


def _is_foreign(ch: str) -> bool:
    """A character of a SPACED non-Latin script: anything in Greek..NKo (letters, digits,
    punctuation, marks alike), or a letter or combining mark of a later spaced script
    (Devanagari, Tibetan, Georgian, …)."""
    o = ord(ch)
    if _TWO_BYTE_FOREIGN_FIRST <= o <= _TWO_BYTE_FOREIGN_LAST:
        return True
    if o <= _TWO_BYTE_FOREIGN_LAST:
        return False
    if ch in _EMOJI_MARKS or unicodedata.name(ch, "").startswith(_UNSPACED_SCRIPTS):
        return False
    if ch.isalpha():
        return not _is_latin(ch)
    return unicodedata.category(ch).startswith("M")


def _plausible(decoded: str) -> bool:
    """The over-repair guard: a strict, total, clean decode is necessary but not sufficient,
    because genuine Latin text can hold pairs that are valid UTF-8 ("Johann Strauß’" is DF 92, a
    valid NKo letter). Rules (the generated sweep ``probes/over_repair_sweep.py`` measures them):

    1. At least :data:`MIN_REPAIRED_CODEPOINTS` non-ASCII codepoints come out.
    2. Nothing in U+0180..U+02FF (Latin Extended-B, IPA, spacing modifiers) and no Latin letter
       beyond it (Latin Extended Additional / C / D / E, phonetic extensions) comes out.
    3. A generic combining mark (U+0300..U+036F) comes out only right after a Latin letter
       (decomposed Latin text); no mark comes out without a letter before it; a generic mark or
       variation selector beyond U+036F does not come out (except the emoji marks VS15 / VS16 /
       keycap after a non-letter); a script's own mark is foreign.
    4. No foreign character (:func:`_is_foreign`) comes out next to a Latin letter: a coincidence
       glues it to a Latin word ("Strau" + U+07D2), a double-encoded word was one script.
    5. If any foreign character comes out, some run of adjacent foreign letters is at least two
       long: real Cyrillic, Greek or Arabic-script text has multi-letter words, a coincidence
       leaves isolated characters ("3 ×\u00a05" -> "3 " + U+05E0 HEBREW + "5").
    6. If a letter of an unspaced script (Han, kana, Hangul, Thai, Lao) comes out, some run of
       at least two of them adjacent does: real Chinese text is written in runs, a three-byte
       coincidence ("café…”" is E9 85 94 -> U+9554) leaves one ideograph glued to a Latin word.
    7. (:func:`_capital_coincidence`, on the undecoded run) no lead right after a capital that
       ends its word.
    8. A three-byte NON-letter comes out only in :data:`_HIGH_NON_LETTER_OK`.
    9. No Latin Extended-A letter comes out without a letter on at least one side (review F1:
       genuine "87 Å² … 95 Å²" decoded to "Ų"). The price: a one-letter Extended-A word
       (Lithuanian "į") is not repaired.
    Text that fails stays as decoded and goes to the residual reading (flag), never repaired."""
    if sum(1 for ch in decoded if ord(ch) >= 0x80) < MIN_REPAIRED_CODEPOINTS:
        return False
    has_foreign = False
    longest_foreign_word = 0
    current = 0
    has_unspaced = False
    longest_unspaced = 0
    current_unspaced = 0
    n = len(decoded)
    for i, ch in enumerate(decoded):
        o = ord(ch)
        foreign = o >= 0x80 and _is_foreign(ch)
        if o >= 0x80:
            if _EXT_B_FIRST <= o <= _EXT_B_LAST or (o > _EXT_B_LAST and _is_latin(ch)):
                return False  # rule 2
            if _COMBINING_FIRST <= o <= _COMBINING_LAST and not (i and _is_latin(decoded[i - 1])):
                return False  # rule 3
            emoji_mark = ch in _EMOJI_MARKS
            mark = unicodedata.category(ch).startswith("M") and not emoji_mark
            if emoji_mark and (not i or decoded[i - 1].isalpha()):
                return False  # rule 3: an emoji mark sits on a symbol / digit, not a letter
            if mark and not (i and decoded[i - 1].isalpha()):
                return False  # rule 3: no mark without a letter to sit on
            if mark and o > _COMBINING_LAST and not _is_foreign(ch):
                return False  # rule 3: a generic mark / variation selector beyond U+036F
            if (
                0x0800 <= o <= 0xFFFF
                and not ch.isalpha()
                and not mark
                and not emoji_mark
                and not any(lo <= o <= hi for lo, hi in _HIGH_NON_LETTER_OK)
            ):
                return False  # rule 8
        if foreign:
            has_foreign = True
            if (i and _is_latin(decoded[i - 1])) or (i + 1 < n and _is_latin(decoded[i + 1])):
                return False  # rule 4
        if foreign and (ch.isalpha() or unicodedata.category(ch).startswith("M")):
            current += 1 if ch.isalpha() else 0
            longest_foreign_word = max(longest_foreign_word, current)
        else:
            current = 0
        if o >= 0x80 and ch.isalpha() and unicodedata.name(ch, "").startswith(_UNSPACED_SCRIPTS):
            has_unspaced = True
            current_unspaced += 1
            longest_unspaced = max(longest_unspaced, current_unspaced)
        else:
            current_unspaced = 0
    for i, ch in enumerate(decoded):
        if _EXT_A_FIRST <= ord(ch) <= _EXT_A_LAST and ch.isalpha():
            left = decoded[i - 1] if i else ""
            right = decoded[i + 1] if i + 1 < n else ""
            if not (left.isalpha() or right.isalpha()):
                return False  # rule 9: an isolated Latin Extended-A letter ("87 Å²" -> U+0172)
    if has_foreign and longest_foreign_word < 2:
        return False  # rule 5
    return not has_unspaced or longest_unspaced >= 2  # rule 6


def _capital_coincidence_at(text: str, start: int, end: int) -> bool:
    """Rule 7 for the sequence ``text[start:end]``: its lead is a capital right after another
    capital (not a continuation character: "Ÿ" in "ÐŸÑ€" is the tail of the previous sequence)
    AND the sequence ends its word (the next character is not a letter). That is a word-final
    accented capital before punctuation in genuine text ("PÅ…", "AQUÍ”", "SOCIÉTÉ<NBSP>:").
    A double-encoded capitalised word carries its lead mid-word ("MÃ©xico", "MÃ¼nchen",
    "NÃ£o", "DÄ›kuji") and is not matched (review M1)."""
    if start == 0:
        return False
    prev, prev_byte = text[start - 1], _byte_of(text[start - 1])
    if prev_byte is not None and 0x80 <= prev_byte <= 0xBF:
        return False
    if not (text[start].isupper() and prev.isupper()):
        return False
    return end >= len(text) or not text[end].isalpha()


def _capital_coincidence(run: str) -> bool:
    """Rule 7 of the over-repair guard over the UNDECODED run (:func:`_capital_coincidence_at`
    at every valid sequence). The price: a double-encoded word-final accented CAPITAL right after
    a capital ("CAFÃ‰") is neither repaired nor counted as a signature."""
    for i in range(1, len(run)):
        hit = _sequence_at(run, i)
        if hit is not None and _capital_coincidence_at(run, i, i + hit[0]):
            return True
    return False


def _clean_decode(run: str) -> str | None:
    """The repaired run, or None if not a clean total repair. Peels up to
    :data:`MAX_REPAIR_PASSES` layers: an intermediate layer of a multiply-encoded run still
    holds C1 controls, so only the FINAL layer has to be clean."""
    if _capital_coincidence(run):
        return None
    cur = run
    for _ in range(MAX_REPAIR_PASSES):
        decoded = _decode_layer(cur)
        if decoded is None or decoded == cur:
            return None
        if _is_clean(decoded):
            return decoded if _plausible(decoded) else None
        cur = decoded
    return None


def _repair_pass(text: str) -> tuple[str, int]:
    out: list[str] = []
    repaired = 0
    i = 0
    n = len(text)
    while i < n:
        if _byte_of(text[i]) is None:
            j = i
            while j < n and _byte_of(text[j]) is None:
                j += 1
            out.append(text[i:j])
            i = j
            continue
        j = i
        non_ascii = False
        while j < n and _byte_of(text[j]) is not None:
            if ord(text[j]) >= 0x80:
                non_ascii = True
            j += 1
        run = text[i:j]
        fixed = _clean_decode(run) if non_ascii else None
        if fixed is None:
            out.append(run)
        else:
            out.append(fixed)
            repaired += 1
        i = j
    return "".join(out), repaired


def repair_double_utf8(text: str) -> tuple[str, int]:
    """Undo double-encoded UTF-8 run by run, to a fixed point. Returns (text, runs repaired)."""
    total = 0
    for _ in range(MAX_REPAIR_PASSES):
        text, n = _repair_pass(text)
        total += n
        if n == 0:
            break
    return text, total


def _sequence_at(text: str, i: int) -> tuple[int, str] | None:
    """(width, decoded codepoint) when ``text[i:]`` starts with a byte-mappable lead
    U+00C2..U+00F4 and continuation characters forming a VALID UTF-8 sequence, else None."""
    b = _byte_of(text[i])
    if b is None or not 0xC2 <= b <= 0xF4:
        return None
    width = 2 if b <= 0xDF else 3 if b <= 0xEF else 4
    seq = [_byte_of(c) for c in text[i : i + width]]
    if len(seq) != width or any(x is None for x in seq):
        return None
    try:
        return width, bytes(x for x in seq if x is not None).decode("utf-8")
    except UnicodeDecodeError:
        return None


def _is_unspaced_letter(ch: str) -> bool:
    return ch.isalpha() and unicodedata.name(ch, "").startswith(_UNSPACED_SCRIPTS)


def _sequence_coincidence(
    text: str, start: int, end: int, decoded: str, before: str | None, after: str | None
) -> bool:
    """Is the valid sequence ``text[start:end]`` (decoding to ``decoded``) a COINCIDENCE shape —
    one the repair guard itself refuses — rather than double-encoding evidence? ``before`` /
    ``after`` are the decodes of the sequences IMMEDIATELY adjacent to it (None when the
    neighbour is not a sequence). The shapes, numbered as the guard's rules (:func:`_plausible`,
    :func:`_capital_coincidence`):

    0. the decode is not clean (a C1 control, unassigned or private use: the repair refuses it);
    2. the decode is in U+0180..U+02FF, or a Latin letter beyond it ("SOCIÉTÉ<NBSP>:" is C9 A0,
       U+0260);
    3. a mark with no letter before it, or a generic combining mark not after a Latin letter;
    4/5. a foreign (spaced-script) character with a Latin letter beside it, or with no adjacent
       sequence at all (real Cyrillic / Greek / Arabic-script mojibake is a CHAIN of sequences);
    6. an unspaced-script letter with no adjacent unspaced-script decode ("«<NBSP>validé<NBSP>»":
       E9 A0 BB, one ideograph);
    7. a lead right after a capital, ending its word ("AQUÍ…", "AMANHÃ…", "PÅ…");
    8. a three-byte non-letter outside :data:`_HIGH_NON_LETTER_OK`;
    9. a Latin Extended-A letter with no letter on either side ("87 Å² … 95 Å²": C5 B2, U+0172).
    """
    o = ord(decoded)
    if not _is_clean(decoded):
        return True  # 0: the repair refuses an unclean decode (C1, unassigned, private use)
    left = before if before is not None else (text[start - 1] if start else "")
    right = after if after is not None else (text[end] if end < len(text) else "")
    if _EXT_B_FIRST <= o <= _EXT_B_LAST or (o > _EXT_B_LAST and _is_latin(decoded)):
        return True  # 2
    if decoded in _EMOJI_MARKS and (not left or left.isalpha() or left.isspace()):
        return True  # 3: an emoji mark sits on a symbol or digit
    if unicodedata.category(decoded).startswith("M") and decoded not in _EMOJI_MARKS:
        if not left.isalpha():
            return True  # 3
        if _COMBINING_FIRST <= o <= _COMBINING_LAST and not _is_latin(left):
            return True  # 3
        if o > _COMBINING_LAST and not _is_foreign(decoded):
            return True  # 3: a generic / unspaced-script mark or variation selector
    if _is_foreign(decoded):
        if (left and _is_latin(left)) or (right and _is_latin(right)):
            return True  # 4
        if before is None and after is None:
            return True  # 5
    if _is_unspaced_letter(decoded) and not (
        (before is not None and _is_unspaced_letter(before))
        or (after is not None and _is_unspaced_letter(after))
    ):
        return True  # 6
    if _capital_coincidence_at(text, start, end):
        return True  # 7
    if (
        0x0800 <= o <= 0xFFFF
        and not decoded.isalpha()
        and not unicodedata.category(decoded).startswith("M")
        and decoded not in _EMOJI_MARKS
        and not any(lo <= o <= hi for lo, hi in _HIGH_NON_LETTER_OK)
    ):
        return True  # 8
    if _EXT_A_FIRST <= o <= _EXT_A_LAST and decoded.isalpha():
        if not (left.isalpha() or right.isalpha()):
            return True  # 9
    return False


def signature_counts(text: str) -> tuple[int, int, int]:
    """(raw signatures, counted signatures, byte-mappable non-ASCII chars). RAW counts every
    valid sequence; COUNTED skips the coincidence shapes (:func:`_sequence_coincidence`)."""
    found: list[tuple[int, int, str]] = []
    mappable = 0
    for i, ch in enumerate(text):
        b = _byte_of(ch)
        if b is not None and b >= 0x80:
            mappable += 1
        hit = _sequence_at(text, i)
        if hit is not None:
            found.append((i, i + hit[0], hit[1]))
    starts = {start: decoded for start, _end, decoded in found}
    ends = {end: decoded for _start, end, decoded in found}
    counted = sum(
        1
        for start, end, decoded in found
        if not _sequence_coincidence(text, start, end, decoded, ends.get(start), starts.get(end))
    )
    return len(found), counted, mappable


def count_double_utf8_signatures(text: str) -> tuple[int, int]:
    """(signatures, byte-mappable non-ASCII chars). A signature is a lead character
    U+00C2..U+00F4 whose next 1..3 characters byte-map to make a VALID UTF-8 sequence — except a
    sequence whose shape the repair guard itself refuses as a coincidence of genuine text
    (:func:`_sequence_coincidence`, controller D-502: the quarantine must not hold clean mail).
    A double-encoded word is a chain of sequences that decode to letters of one script, which
    none of those shapes matches."""
    found: list[tuple[int, int, str]] = []  # (start, end, decoded)
    mappable = 0
    for i, ch in enumerate(text):
        b = _byte_of(ch)
        if b is not None and b >= 0x80:
            mappable += 1
        hit = _sequence_at(text, i)
        if hit is not None:
            found.append((i, i + hit[0], hit[1]))
    starts = {start: decoded for start, _end, decoded in found}
    ends = {end: decoded for _start, end, decoded in found}
    signatures = 0
    for start, end, decoded in found:
        if not _sequence_coincidence(text, start, end, decoded, ends.get(start), starts.get(end)):
            signatures += 1
    return signatures, mappable


@dataclass(frozen=True)
class MojibakeEvidence:
    """Counts only (never text)."""

    c1_controls: int
    double_utf8_signatures: int
    mappable_non_ascii: int

    @property
    def signature_rule(self) -> bool:
        """Mojibake-SHAPED residue: enough double-UTF-8 signatures, at the share."""
        return (
            self.double_utf8_signatures >= SIGNATURE_MIN
            and self.mappable_non_ascii > 0
            and self.double_utf8_signatures / self.mappable_non_ascii >= SIGNATURE_SHARE_MIN
        )

    @property
    def verdict(self) -> str:
        """:data:`VERDICT_CLEAN`, :data:`VERDICT_DEGRADED` or :data:`VERDICT_QUARANTINE`
        (controller D-491): mojibake-shaped residue (the signature rule, or more than
        :data:`C1_DEGRADE_MAX` C1 controls) quarantines the document; one or two isolated C1
        controls KEEP it, with its exact text, marked degraded (its claims advisory). The
        signature arm only acts while :data:`SHAPE_HEURISTIC_ENABLED` (controller D-514)."""
        return self.verdict_with(heuristic=SHAPE_HEURISTIC_ENABLED)

    def verdict_with(self, *, heuristic: bool) -> str:
        """The verdict with the shape heuristic's signature arm ON or OFF (the C1 arm is
        always on). :attr:`verdict` reads :data:`SHAPE_HEURISTIC_ENABLED`."""
        if (heuristic and self.signature_rule) or self.c1_controls > C1_DEGRADE_MAX:
            return VERDICT_QUARANTINE
        if self.c1_controls:
            return VERDICT_DEGRADED
        return VERDICT_CLEAN

    @property
    def flagged(self) -> bool:
        """Any residue at all (degraded or quarantine)."""
        return self.verdict != VERDICT_CLEAN

    def as_detail(self) -> dict:
        return {
            "c1_controls": self.c1_controls,
            "double_utf8_signatures": self.double_utf8_signatures,
            "mappable_non_ascii": self.mappable_non_ascii,
        }


def mojibake_evidence(text: str) -> MojibakeEvidence:
    signatures, mappable = count_double_utf8_signatures(text)
    return MojibakeEvidence(
        c1_controls=count_c1(text),
        double_utf8_signatures=signatures,
        mappable_non_ascii=mappable,
    )


@dataclass(frozen=True)
class BodyRepair:
    """What :func:`repair_body_text` changed (counts only). ``c1_as_cp1252`` counts the C1 controls read by the
    label's windows code page, whichever it is; ``documents.meta.encoding`` names it."""

    c1_as_cp1252: int = 0
    double_utf8_runs: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.c1_as_cp1252 or self.double_utf8_runs)


def _byte_image(text: str, codec: str) -> str:
    """The part's bytes as Latin-1 characters (what :func:`_sequence_at` reads). Latin-1 text is its own image; a
    character the codec cannot give back (U+FFFD) stands for itself."""
    if codec == "iso8859-1":
        return text
    out: list[str] = []
    for ch in text:
        try:
            out.append(ch.encode(codec).decode("latin-1"))
        except UnicodeEncodeError:
            out.append(ch)
    return "".join(out)


def latin1_part_is_cp1252(text: str, codec: str = "iso8859-1") -> bool:
    """Controller D-520 (review r3, option O5): is this part, DECLARED iso-8859-1 (or another label of
    :data:`WINDOWS_CODE_PAGE`), really the windows code page? True when some C1 control the code page DEFINES stands
    OUTSIDE every valid UTF-8 sequence of the part's byte image. Such a control cannot be a continuation byte of UTF-8
    read under the wrong label, so the part is not UTF-8-shaped and the WHATWG reading (the label iso-8859-1 IS
    windows-1252) applies to ALL of it. A part whose every C1 control sits inside a valid sequence (UTF-8 bytes under
    the wrong label, or a coincidence) is left byte-for-byte as base decodes it and graded by the C1-count rule.
    Decided once per part, never per character."""
    if not any(C1_FIRST <= ord(ch) <= C1_LAST for ch in text):
        return False
    image = _byte_image(text, codec)
    covered = bytearray(len(image))
    for i in range(len(image)):
        hit = _sequence_at(image, i)
        if hit is not None:
            for j in range(i, i + hit[0]):
                covered[j] = 1
    page = WINDOWS_CODE_PAGE[codec]
    return any(
        C1_FIRST <= ord(ch) <= C1_LAST and not covered[i] and _windows_char(ch, page) is not None
        for i, ch in enumerate(text)
    )


def repair_body_text(text: str, declared_codec: str | None) -> tuple[str, BodyRepair]:
    """The e-mail body repair as applied at identify:

    - the C1-as-windows remap runs LIVE (controller D-520; OI-1017), on a part declared with a label
      of :data:`WINDOWS_CODE_PAGE` for which :func:`latin1_part_is_cp1252` holds, remapping the whole part;
    - the double-UTF-8 run repair only while :data:`SHAPE_HEURISTIC_ENABLED` (OFF as shipped,
      D-514). See :func:`would_repair_body_text` for both switched on."""
    if SHAPE_HEURISTIC_ENABLED:
        return would_repair_body_text(text, declared_codec)
    page = WINDOWS_CODE_PAGE.get(declared_codec or "")
    if (
        declared_codec is not None
        and page is not None
        and latin1_part_is_cp1252(text, declared_codec)
    ):
        text, c1 = remap_c1_as_cp1252(text, page)
        return text, BodyRepair(c1_as_cp1252=c1)
    return text, BodyRepair()


def would_repair_body_text(text: str, declared_codec: str | None) -> tuple[str, BodyRepair]:
    """What the repair DOES when switched on, in order: the C1 remap (declared with a label of
    :data:`WINDOWS_CODE_PAGE` only, UNCONDITIONAL here: option O1, unlike the live O5 path of
    :func:`repair_body_text`; review r4 m-3), then the double-UTF-8 run repair. ``declared_codec`` is the Python codec name of
    the declared charset (``codecs.lookup(label).name``), or None. Always computed (for
    :func:`shape_reading`), applied only through :func:`repair_body_text`."""
    c1 = 0
    page = WINDOWS_CODE_PAGE.get(declared_codec or "")
    if page is not None:
        text, c1 = remap_c1_as_cp1252(text, page)
    text, runs = repair_double_utf8(text)
    return text, BodyRepair(c1_as_cp1252=c1, double_utf8_runs=runs)


#: The info-tier degradation class an e-mail body raises when its RAW signature count reaches
#: :data:`SIGNATURE_MIN` (controller D-514: flag instead of act).
MOJIBAKE_SUSPECT_CLASS = "ingest.eml_mojibake_suspect"


def shape_reading(decoded: str, declared_codec: str | None) -> dict:
    """Controller D-514: the shape heuristic's reading of a decoded MIME body, COUNTS ONLY,
    persisted as ``documents.meta.mojibake_shape`` on every e-mail identify whether the switch is
    on or off:

    - ``raw_signatures``: every valid double-UTF-8 sequence (no shape skipped);
    - ``skipped_coincidences``: those of a coincidence shape the repair guard refuses;
    - ``mappable_non_ascii``: the share's denominator;
    - ``would_repair_c1`` / ``would_repair_runs``: what the repair would change if switched on;
    - ``would_verdict``: the verdict of the would-be stored text with the heuristic ON;
    - ``suspect``: ``raw_signatures >= SIGNATURE_MIN`` — the info flag;
    - ``heuristic_enabled``: the switch as it was when the reading was taken.
    """
    raw, counted, mappable = signature_counts(decoded)
    repaired, repair = would_repair_body_text(decoded, declared_codec)
    would = mojibake_evidence(repaired).verdict_with(heuristic=True)
    return {
        "raw_signatures": raw,
        "skipped_coincidences": raw - counted,
        "mappable_non_ascii": mappable,
        "would_repair_c1": repair.c1_as_cp1252,
        "would_repair_runs": repair.double_utf8_runs,
        "would_verdict": would,
        "suspect": raw >= SIGNATURE_MIN,
        "heuristic_enabled": SHAPE_HEURISTIC_ENABLED,
    }
