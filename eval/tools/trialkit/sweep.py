"""THE SWEEP (card 2.5): code, zero model cost, independent of every index of the product.

A literal scan of EVERY canonical text file of the kept derived tree (the manifest's canon/*.txt; each file's bytes
checked against the manifest's sha256, read with km.common.spanmap.read_canon_file, never Path.read_text) for every
term of a question. Text and terms are read NORMALISED as the seed-quality filter does (oi791s1.seedq.normalise: format
codepoints out, NFKC, digits folded, Arabic yeh / kaf folded to the Persian forms, whitespace folded, casefolded).

THE MATCH RULE (review r0 B.2, card r1 2.5; term_re): in Han script a term matches as a substring. In Cyrillic and
Arabic script each word of a term is cut to its REFERENCE STEM (a word of STEM_MIN_TOKEN letters or more loses one
ending from STEM_ENDINGS_2, else one final letter from STEM_ENDINGS_1, keeping at least STEM_KEEP letters) and matches
a word that starts at a word boundary with that stem and is at most STEM_EXTRA letters longer than the term's word, so
inflected forms (the declension unit test) are found; a shorter word matches whole. In Latin script a word matches
whole or with one suffix of LATIN_SUFFIXES. A term of several words matches them in order, adjacent. r0's whole-word
rule (whole_word_re) is kept only to print the count line beside the rule's count.

SEGMENTS. A file is cut into paragraphs (blank-line separated); a paragraph longer than SWEEP_WINDOW_CHARS is cut at
line breaks (or, inside one long line, at a space) into pieces of at most that many characters. Each segment keeps its
RAW span, so a window carries its exact canon offsets; matching runs on each segment's normalised text. A term that a
cut divides is not found (a limit of "complete up to the sweep", printed).

THE POOL of a question: the hit documents in the order sha256("trial-t-sweep|" + item id + "|" + raw sha256); one
window a document first (its first hit segment), then the next hit segment of each document, round by round, until
the next window would pass SWEEP_POOL_BYTES; segments overlapping a seed passage are left out. A term found in more
than SWEEP_NONSELECTIVE_SHARE of THE FRAME's documents (planted rows in, card r1 2.3; the caller passes Frame.frame_all)
is NON-SELECTIVE: recorded, not pooled.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import const as C
from .util import Refused, hkey, is_han, sha_bytes


@dataclass(frozen=True)
class Segment:
    start: int
    end: int


_PARA = re.compile(r"\n[^\S\n]*\n\s*")


def segments(text: str, cap: int = C.SWEEP_WINDOW_CHARS) -> list[Segment]:
    """Paragraphs, long ones cut at line breaks or spaces into pieces of at most ``cap`` characters (raw spans)."""
    out: list[Segment] = []
    pos = 0
    paras: list[tuple[int, int]] = []
    for m in _PARA.finditer(text):
        if m.start() > pos:
            paras.append((pos, m.start()))
        pos = m.end()
    if pos < len(text):
        paras.append((pos, len(text)))
    for a, b in paras:
        while b - a > cap:
            cut = text.rfind("\n", a + 1, a + cap)
            if cut <= a:
                cut = text.rfind(" ", a + 1, a + cap)
            if cut <= a:
                cut = a + cap
            out.append(Segment(a, cut))
            a = cut
            while a < b and text[a] in " \n":
                a += 1
        if b > a:
            out.append(Segment(a, b))
    return out


class CanonTree:
    """The kept canon files, each verified against the derived manifest on first read; normalised segments cached."""

    def __init__(self, root: Path, files: Mapping[str, str]) -> None:
        self.root = Path(root)
        self.files = dict(sorted(files.items()))
        self._text: dict[str, str] = {}
        self._norm: dict[str, tuple[str, list[int], list[Segment]]] = {}

    def __len__(self) -> int:
        return len(self.files)

    def text(self, sha: str) -> str | None:
        if sha not in self.files:
            return None
        if sha not in self._text:
            p = self.root / "canon" / f"{sha}.txt"
            raw = p.read_bytes()
            if sha_bytes(raw) != self.files[sha]:
                raise Refused(
                    f"canon file {sha[:12]}: its bytes are not the kept manifest's (NO READING)"
                )
            from km.common.spanmap import read_canon_file

            self._text[sha] = read_canon_file(p)
        return self._text[sha]

    def canon_of(self, sha: str) -> str | None:
        return self.text(sha)

    def normalised(self, sha: str) -> tuple[str, list[int], list[Segment]]:
        """(the normalised segments joined by a line feed, each segment's start in that string, the segments)."""
        if sha not in self._norm:
            from oi791s1 import seedq

            t = self.text(sha) or ""
            segs = segments(t)
            parts = [seedq.normalise(t[s.start : s.end]) for s in segs]
            starts: list[int] = []
            pos = 0
            for p in parts:
                starts.append(pos)
                pos += len(p) + 1
            self._norm[sha] = ("\n".join(parts), starts, segs)
        return self._norm[sha]


def script_of(token: str) -> str:
    """The script of a token by its first letter: han, cyrillic, arabic or latin (anything else reads as latin)."""
    for ch in token:
        if not ch.isalpha():
            continue
        o = ord(ch)
        if 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF:
            return "han"
        if 0x0400 <= o <= 0x052F:
            return "cyrillic"
        if (
            0x0600 <= o <= 0x06FF
            or 0x0750 <= o <= 0x077F
            or 0x08A0 <= o <= 0x08FF
            or 0xFB50 <= o <= 0xFEFF
        ):
            return "arabic"
        return "latin"
    return "latin"


def stem(token: str) -> str:
    """The reference rule's stem (review B.2): less a final two-letter ending of the closed list (the stem keeping
    STEM_KEEP letters or more), else less a final one-letter ending, else the token."""
    for e in C.STEM_ENDINGS_2:
        if token.endswith(e) and len(token) - len(e) >= C.STEM_KEEP:
            return token[: -len(e)]
    if token[-1:] in C.STEM_ENDINGS_1 and len(token) - 1 >= C.STEM_KEEP:
        return token[:-1]
    return token


def token_pattern(token: str) -> str:
    sc = script_of(token)
    if sc == "han":
        return re.escape(token)
    if sc == "latin":
        return (
            r"(?<!\w)"
            + re.escape(token)
            + "(?:"
            + "|".join(re.escape(x) for x in C.LATIN_SUFFIXES)
            + r")?(?!\w)"
        )
    if len(token) < C.STEM_MIN_TOKEN:
        return r"(?<!\w)" + re.escape(token) + r"(?!\w)"
    st = stem(token)
    extra = len(token) + C.STEM_EXTRA - len(st)
    return r"(?<!\w)" + re.escape(st) + r"\w{0," + str(extra) + r"}(?!\w)"


def term_re(term: str) -> re.Pattern[str]:
    """THE MATCH RULE by script of each token (review B.2): Han a substring; Latin the word, or the word plus s, es or
    's; Cyrillic and Arabic script the inflected forms (the stem rule; a token under STEM_MIN_TOKEN letters as a whole
    word). A term of several tokens matches its tokens in order, adjacent (one space: the text is normalised)."""
    toks = term.split(" ")
    if all(script_of(t) == "han" for t in toks):
        return re.compile(re.escape(term))
    return re.compile(" ".join(token_pattern(t) for t in toks if t))


def whole_word_re(term: str) -> re.Pattern[str]:
    """The card r0's rule (a whole word; a substring in Han): the count line's baseline only."""
    if is_han(term):
        return re.compile(re.escape(term))
    return re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)")


def term_hits(
    tree: CanonTree, term: str, rx: re.Pattern[str] | None = None
) -> tuple[int, dict[str, list[int]]]:
    """(files scanned, {raw sha256: the indexes of its segments holding the term, in document order})."""
    rx = rx if rx is not None else term_re(term)
    scanned = 0
    hits: dict[str, list[int]] = {}
    for sha in tree.files:
        norm, starts, _segs = tree.normalised(sha)
        scanned += 1
        idx = sorted({bisect_right(starts, m.start()) - 1 for m in rx.finditer(norm)})
        if idx:
            hits[sha] = idx
    return scanned, hits


def pool_for(
    tree: CanonTree,
    item: str,
    terms: Sequence[str],
    frame_docs: Iterable[str],
    seed_spans: Sequence[tuple[str, int, int]],
    language_of: Mapping[str, str | None],
    *,
    cap: int = C.SWEEP_POOL_BYTES,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The pool (text-bearing windows) and its ledger (counts only) of one question."""
    frame = set(frame_docs)
    n_frame = max(1, len(frame))
    ledger_terms: list[dict[str, Any]] = []
    by_doc: dict[str, set[int]] = {}
    for t in terms:
        scanned, hits = term_hits(tree, t)
        in_frame = sum(1 for s in hits if s in frame)
        nonsel = in_frame / n_frame > C.SWEEP_NONSELECTIVE_SHARE
        ledger_terms.append(
            {
                "files_scanned": scanned,
                "hit_documents": len(hits),
                "hit_documents_in_frame": in_frame,
                "nonselective": nonsel,
            }
        )
        if nonsel:
            continue
        for sha, idx in hits.items():
            by_doc.setdefault(sha, set()).update(idx)

    def overlaps_seed(sha: str, seg: Segment) -> bool:
        return any(s == sha and seg.start < b and a < seg.end for s, a, b in seed_spans)

    queues: dict[str, list[Segment]] = {}
    for sha, idx in by_doc.items():
        segs = tree.normalised(sha)[2]
        q = [segs[i] for i in sorted(idx) if not overlaps_seed(sha, segs[i])]
        if q:
            queues[sha] = q
    order = sorted(queues, key=lambda s: hkey(C.SWEEP_SALT, item, s))
    pool: list[dict[str, Any]] = []
    used = 0
    rnd = 0
    full = False
    while not full and any(len(queues[s]) > rnd for s in order):
        for sha in order:
            if len(queues[sha]) <= rnd:
                continue
            seg = queues[sha][rnd]
            text = (tree.text(sha) or "")[seg.start : seg.end]
            nb = len(text.encode("utf-8"))
            if used + nb > cap:
                full = True
                break
            used += nb
            pool.append(
                {
                    "window_id": f"w{len(pool) + 1}",
                    "doc_sha256": sha,
                    "char_start": seg.start,
                    "char_end": seg.end,
                    "language": language_of.get(sha),
                    "text": text,
                }
            )
        rnd += 1
    available = sum(len(q) for q in queues.values())
    ledger = {
        "item_id": item,
        "terms": ledger_terms,
        "files_in_manifest": len(tree),
        "hit_documents_pooled": len(queues),
        "windows_available": available,
        "windows_rendered": len(pool),
        "windows_beyond_cap": available - len(pool),
        "truncated": available > len(pool),
        "pool_bytes": used,
    }
    return pool, ledger
