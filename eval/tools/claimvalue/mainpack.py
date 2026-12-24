"""Lane A1MAIN (session 136) — the MAIN-pack rules of the A1 governed keep/cut reading (PREREG-cv Rev 3.3 section 1). Pure.

Everything here is REGISTERED before any question is authored (the lane-A1MAIN REPORT cites this file at its commit):

* :data:`MAIN_N` = 217 questions — owner ruling R-136-31 ("217 questions (Rec.)"; PREREG section 1);
* :func:`question_language` — the question language per seed (the re-pilot rule, unchanged: Russian for a seed mixing en + ru
  passages and for a ru-only seed whose hash is even; English otherwise), so the main pack's language mix is drawn the way the
  refresh's exposure rates were measured;
* :func:`split_lanes` — authoring lanes of at most ``max_per_lane`` seeds, balanced by passage characters, deterministic;
* :func:`resolve_question` — one authored output -> a :class:`claimvalue.pack.Question` or ONE refusal class (the re-pilot
  ingest's classes, plus the canon read through the VERBATIM reader the caller passes — never ``Path.read_text``, whose
  universal newlines slide every offset past a CR, F-s128-3);
* :func:`s1_refusal` — the S1 screen (claimvalue.pack.s1_screen) at the MAIN floor of FOUR families
  (claimvalue.draw.MIN_FAMILIES_BY_TARGET["main"] = 4 and claimvalue.pack.MIN_FAMILIES_MAIN = 4 — a CODE pin of lane CV, squash
  1dd96842f, Fable r2; the PREREG registers only that S1 is re-run on STORE-W), its refusal named by class;
* :func:`select_exactly` — EXACTLY ``MAIN_N`` questions from the accepted set in a seed-key hash order (salt
  :data:`SELECT_SALT`), REFUSING (:class:`ShortPack`) when fewer were accepted;
* :func:`topup_size` — the REGISTERED top-up when fewer than ``MAIN_N`` were accepted, R-ONLY (Fable pre-exec r1 MAJOR-2 +
  owner R-136-35: the C stratum is exhausted in the main buckets — eval/reports/session-136/reviews/a1main-prexec-r1-probes/
  probe_c_topup.out — so a C-side top-up cannot be filled): ``claimvalue.draw --n-c 0 --n-r <n> --exclude-manifest <every earlier
  main manifest>`` (the main buckets' hash order continued, no seed re-drawn), its achieved R count ASSERTED by D1, sized from the
  pooled yield of everything authored so far, authored and screened by the same kit; the ``MAIN_N`` are then selected by
  :func:`select_exactly` (English-first, R-136-34) over the UNION. R-136-35 also draws a ~110-seed R SUPPLEMENT before the first
  author wave (D1 ``supplement``), authored in the SAME wave. A second shortfall repeats the rule; the main buckets running dry is
  a STOP for the controller (never a smaller pack — R-136-31 fixed the size).
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from typing import Any

from claimvalue.pack import (
    MIN_FAMILIES_MAIN,
    Fact,
    Question,
    S1Result,
    Source,
    s1_screen,
    verify_fact_span,
)

MAIN_N = 217  # owner ruling R-136-31
SELECT_SALT = "s136-a1main-select"
AUTHOR_SALT = "s136-a1main-author"
MAX_PER_LANE = 25
TOPUP_MARGIN = 1.5

#: the ingest refusal classes (the re-pilot's, ingest_repilot_authored.py) + the main-only ones
REFUSAL_CLASSES = (
    "unknown_seed",
    "malformed_output",
    "unknown_passage_or_empty_quote",
    "quote_not_in_passage",
    "span_fails_canon",
    "fact_without_verified_source",
    "s1:facts",
    "s1:families",
    "s1:one_chunk",
)


class ShortPack(RuntimeError):
    """Fewer than MAIN_N questions were accepted: the registered top-up is owed (never a smaller pack)."""

    def __init__(self, have: int, need: int) -> None:
        super().__init__(f"accepted {have} < {need} (R-136-31): the registered top-up draw is owed")
        self.have, self.need = have, need


def _h(salt: str, key: str) -> str:
    return hashlib.sha256(f"{salt}|{key}".encode()).hexdigest()


def seed_id(seed_key: str) -> str:
    """The OPAQUE id an author sees (no chunk, document, entity or stratum)."""
    return "seed-" + _h(AUTHOR_SALT, seed_key)[:12]


def question_language(seed_key: str, passage_languages: set[str]) -> str:
    """The re-pilot rule (build_repilot_author_kit.py), salt renamed: ru for an en+ru seed and for a ru-only seed whose hash
    is even; en otherwise."""
    langs = set(passage_languages)
    ru = ("ru" in langs and "en" in langs) or (
        langs == {"ru"} and int(_h(AUTHOR_SALT, seed_key), 16) % 2 == 0
    )
    return "ru" if ru else "en"


def split_lanes(
    units: Sequence[Mapping[str, Any]], max_per_lane: int = MAX_PER_LANE
) -> list[list[Mapping[str, Any]]]:
    """ceil(n / max_per_lane) lanes, units placed largest-first onto the lane with the fewest characters that still has room;
    each lane sorted by seed_id. Deterministic (ties by seed_id, then lane index)."""
    if max_per_lane < 1:
        raise ValueError("max_per_lane < 1")
    n = len(units)
    k = max(1, math.ceil(n / max_per_lane))
    size = [0] * k
    lanes: list[list[Mapping[str, Any]]] = [[] for _ in range(k)]

    def chars(u: Mapping[str, Any]) -> int:
        return sum(len(p["text"]) for p in u["passages"])

    for u in sorted(units, key=lambda u: (-chars(u), u["seed_id"])):
        i = min((j for j in range(k) if len(lanes[j]) < max_per_lane), key=lambda j: (size[j], j))
        lanes[i].append(u)
        size[i] += chars(u)
    return [sorted(lane, key=lambda u: u["seed_id"]) for lane in lanes]


#: Lane WSFIX (owner ruling R-136-37; CLAUDE.md TEST CARD C1 "a verbatim-quote check treats whitespace CODEPOINTS as
#: irrelevant"): the codepoints an author cannot see. Python's Unicode whitespace (``\s`` on str = ``str.isspace``: ASCII
#: space/tab/CR/LF/VT/FF, U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F, U+3000, and the C0
#: separators U+001C-U+001F) PLUS three zero-width separators that are not Unicode White_Space but are equally invisible:
#: U+200B ZERO WIDTH SPACE, U+2060 WORD JOINER, U+FEFF ZERO WIDTH NO-BREAK SPACE. A zero-width codepoint is a whitespace
#: RUN member (it matches, and is matched by, any other run) — it is NOT ignorable between two letters. The joiners
#: U+200C / U+200D are NOT whitespace (they change shaping in Indic / Arabic / emoji text).
_WS_CLASS = r"[\s\u200b\u2060\ufeff]"
_WS_RUN = re.compile(_WS_CLASS + "+")
_WS_EDGE = re.compile(rf"^{_WS_CLASS}+|{_WS_CLASS}+$")


def locate_quote(passage: str, quote: str) -> tuple[int, int, bool] | None:
    """The span ``[i, j)`` of ``quote`` in ``passage`` and whether it needed the whitespace-tolerant path; None = not there.

    1. EXACT first: ``passage.find(quote)`` (the pre-WSFIX rule — an exact quote resolves byte-identically to before);
    2. else WHITESPACE-TOLERANT: the quote's leading/trailing whitespace is dropped, every whitespace run (``_WS_CLASS``)
       inside it matches any NON-EMPTY whitespace run of the passage, every other codepoint matches only ITSELF (regex-
       escaped: no case folding, no punctuation, digit or Unicode normalization of any kind). The FIRST (leftmost) match;
       it starts and ends on a non-whitespace codepoint of the passage.

    The caller stores ``passage[i:j]`` — the EXACT passage slice, never the author's spelling — so provenance stays exact."""
    if not quote:
        return None
    idx = passage.find(quote)
    if idx >= 0:
        return idx, idx + len(quote), False
    core = _WS_EDGE.sub("", quote)
    if not core:
        return None
    pattern = _WS_CLASS + "+"
    m = re.compile(pattern.join(re.escape(t) for t in _WS_RUN.split(core))).search(passage)
    if m is None:
        return None
    return m.start(), m.end(), True


def resolve_question(
    out: Mapping[str, Any],
    reg: Mapping[str, Any] | None,
    passage_text: Mapping[str, str],
    canon_of: Callable[[str], str | None],
    *,
    stats: MutableMapping[str, int] | None = None,
) -> tuple[Question | None, str]:
    """One authored output -> (Question, "ok") or (None, refusal class). ``reg`` is the registry entry of the output's seed
    ({seed_key, stratum, question_language, passages: {pid: {chunk_id, doc_sha256, char_start, family, language}}});
    ``passage_text`` {pid: the text the author saw}; ``canon_of(sha)`` the canonical text read VERBATIM (None = missing).
    A quote is located by :func:`locate_quote` (exact first, then whitespace-codepoint tolerant — R-136-37), the Source
    carries the EXACT passage slice at the passage's canonical char_start + the located offsets, and that span is verified
    EXACTLY against the canon (pack.verify_fact_span). ``stats`` (optional) counts every LOCATED quote as ``quotes_exact`` or
    ``quotes_ws_relocated`` (both keys always set), whatever the question's final verdict."""
    if stats is not None:
        stats.setdefault("quotes_exact", 0)
        stats.setdefault("quotes_ws_relocated", 0)
    if reg is None:
        return None, "unknown_seed"
    if "refused" in out:
        return None, f"authored:{out['refused']}"
    facts_in = out.get("facts")
    if not isinstance(out.get("question"), str) or not isinstance(facts_in, list):
        return None, "malformed_output"
    facts: list[Fact] = []
    why: str | None = None
    for fx in facts_in:
        if not isinstance(fx, Mapping):
            return None, "malformed_output"
        srcs: list[Source] = []
        for s in fx.get("sources") or []:
            pid = s.get("passage_id") if isinstance(s, Mapping) else None
            quote = s.get("quote", "") if isinstance(s, Mapping) else ""
            meta = reg["passages"].get(pid) if pid is not None else None
            if meta is None or not quote or pid not in passage_text:
                why = why or "unknown_passage_or_empty_quote"
                continue
            loc = locate_quote(passage_text[pid], str(quote))
            if loc is None:
                why = why or "quote_not_in_passage"
                continue
            i, j, relocated = loc
            if stats is not None:
                stats["quotes_ws_relocated" if relocated else "quotes_exact"] += 1
            a = int(meta["char_start"])
            src = Source(
                str(meta["doc_sha256"]), a + i, a + j, passage_text[pid][i:j], str(meta["language"])
            )
            canon = canon_of(src.doc_sha256)
            if canon is None or not verify_fact_span(src, canon):
                why = why or "span_fails_canon"
                continue
            srcs.append(src)
        if srcs:
            facts.append(
                Fact(
                    str(fx.get("fact_id")),
                    str(fx.get("statement", "")),
                    tuple(srcs),
                    bool(fx.get("disagreement", False)),
                )
            )
        else:
            why = why or "fact_without_verified_source"
    if why:
        return None, why
    return (
        Question(
            qid=str(out["seed_id"]),
            question=str(out["question"]),
            language=str(out.get("language") or reg["question_language"]),
            stratum=reg["stratum"],
            facts=tuple(facts),
            seed_ids=(str(reg["seed_key"]),),
        ),
        "ok",
    )


def s1_class(res: S1Result) -> str | None:
    """None when S1 passes; otherwise its refusal class."""
    if res.ok:
        return None
    if res.reason.startswith("facts"):
        return "s1:facts"
    if res.reason.startswith("families"):
        return "s1:families"
    return "s1:one_chunk"


def s1_refusal(
    q: Question,
    family_of: Callable[[str], str],
    holding_chunks: Mapping[tuple[str, int, int], Sequence[str]],
) -> tuple[S1Result, str | None]:
    """S1 at the MAIN floor (four families)."""
    res = s1_screen(q, family_of, holding_chunks, min_families=MIN_FAMILIES_MAIN)
    return res, s1_class(res)


def select_order(seed_key: str) -> str:
    return _h(SELECT_SALT, seed_key)


def select_exactly(
    accepted_seed_keys: Sequence[str],
    n: int = MAIN_N,
    *,
    language_of: Mapping[str, str] | None = None,
    prefer_language: str | None = None,
) -> list[str]:
    """EXACTLY ``n`` seed keys from the accepted set, in :func:`select_order`; ShortPack when fewer were accepted.

    ``prefer_language`` (an OPTION, off by default — lane A1MAIN REPORT section 5 names the owner question): keys whose question
    language (``language_of``) equals it come first, each group in :func:`select_order`. P1 needs an ENGLISH question
    (claimvalue.pack.priority_class), so ``prefer_language="en"`` raises the P1 share of the pack; off, the pack keeps the draw's
    language mix."""
    keys = sorted(set(accepted_seed_keys), key=select_order)
    if len(keys) != len(accepted_seed_keys):
        raise ValueError("accepted seed keys are not unique")
    if len(keys) < n:
        raise ShortPack(len(keys), n)
    if prefer_language:
        if language_of is None or set(keys) - set(language_of):
            raise ValueError("prefer_language needs the question language of every accepted key")
        keys = sorted(keys, key=lambda k: (language_of[k] != prefer_language, select_order(k)))
    return keys[:n]


def topup_size(
    shortfall: int,
    accepted_by_stratum: Mapping[str, int],
    drawn_by_stratum: Mapping[str, int],
    margin: float = TOPUP_MARGIN,
) -> dict[str, int]:
    """The top-up draw's (n_c, n_r), R-ONLY (R-136-35 / Fable pre-exec r1 MAJOR-2: C is exhausted): n_r = ceil(margin x
    shortfall / the pooled yield of everything authored so far); n_c = 0. A zero yield refuses (the instrument, not the pool, is
    then the suspect)."""
    if shortfall <= 0:
        return {"C": 0, "R": 0}
    acc = sum(accepted_by_stratum.values())
    drawn = sum(drawn_by_stratum.values())
    if acc <= 0 or drawn <= 0:
        raise ValueError("zero yield: no top-up size is defined (STOP for the controller)")
    return {"C": 0, "R": math.ceil(margin * shortfall * drawn / acc)}


# ------------------------------------------------------------------------------------------------ R-136-38 (lane REPLQ)
#: Owner ruling R-136-38 (eval/reports/session-136/owner-rulings.txt; OI-752): the question dropped from ALL arms of the main
#: pack and REPLACED by the next question of the registered selection order, so the pack stays exactly MAIN_N (R-136-31).
#: The ONLY registered replacements: anything else refuses (an unknown qid, another ruling id, more entries than this).
#: Owner ruling R-136-51 (lane REPLQ2, OI-752 second case): seed-279403eb4e74 replaced "as R-136-38" — by the next UNUSED question
#: of the same order, i.e. after R-136-38's replacement. ORDER IS LOAD-BEARING: a replace spec must be a PREFIX of this dict's
#: insertion order (the n-th entry takes the (217 + n)-th question of the order), so R-136-51 never stands without R-136-38.
RULED_REPLACEMENTS: dict[str, str] = {
    "seed-a11905e22660": "R-136-38",
    "seed-279403eb4e74": "R-136-51",
}
#: PER RULING, the words its owner-rulings row must carry to license a replacement (the owner's own answer: R-136-38 was free
#: text "I agree with replacing it"; R-136-51 is the chip "Replace it, as R-136-38 (Rec.)" as the row records the answer)
RULING_MARK: dict[str, str] = {
    "R-136-38": "replacing it",
    "R-136-51": 'Owner answered: "Replace it, as R-136-38',
}
_RULING_LINE = re.compile(r"^R-\d+-\d+\b")


class ReplaceRefused(ValueError):
    """A pack replacement the registered rule does not license."""


def parse_replace_spec(spec: str) -> list[tuple[str, str]]:
    """``"qid:ruling[,qid:ruling...]"`` -> [(qid, ruling)], each pair REGISTERED in :data:`RULED_REPLACEMENTS`."""
    out: list[tuple[str, str]] = []
    for part in (p.strip() for p in spec.split(",")):
        qid, sep, ruling = part.partition(":")
        if not sep or not qid or not ruling:
            raise ReplaceRefused(f"replace entry {part!r} is not qid:ruling")
        if RULED_REPLACEMENTS.get(qid) != ruling:
            raise ReplaceRefused(f"replace entry {part!r} is not a registered replacement")
        if any(q == qid for q, _ in out):
            raise ReplaceRefused(f"qid {qid} named twice")
        out.append((qid, ruling))
    if len(out) > len(RULED_REPLACEMENTS):
        raise ReplaceRefused("more replacements than the ruled list")
    if [q for q, _ in out] != list(RULED_REPLACEMENTS)[: len(out)]:
        raise ReplaceRefused(
            "the replace spec is not a prefix of the registered replacement order "
            f"({','.join(RULED_REPLACEMENTS)})"
        )
    return out


def ruling_row(rulings_text: str, ruling_id: str) -> str | None:
    """The owner-rulings row of ``ruling_id``: from the line that STARTS with it up to the next line that starts a ruling."""
    lines = rulings_text.splitlines()
    for i, line in enumerate(lines):
        m = _RULING_LINE.match(line)
        if m and m.group(0) == ruling_id:
            j = i + 1
            while j < len(lines) and not _RULING_LINE.match(lines[j]):
                j += 1
            return "\n".join(lines[i:j])
    return None


def check_ruling(rulings_text: str, ruling_id: str, qid: str) -> None:
    """Refuse unless the ruling's row exists, carries its registered :data:`RULING_MARK` phrase and names ``qid``."""
    row = ruling_row(rulings_text, ruling_id)
    if row is None:
        raise ReplaceRefused(f"no owner-rulings row for {ruling_id}")
    mark = RULING_MARK.get(ruling_id)
    if mark is None:
        raise ReplaceRefused(f"{ruling_id} has no registered ruling mark")
    if mark not in row:
        raise ReplaceRefused(f"the {ruling_id} row does not carry {mark!r}")
    if qid not in row:
        raise ReplaceRefused(f"the {ruling_id} row does not name {qid}")


def selection_order(
    seed_key_of: Mapping[str, str],
    language_of: Mapping[str, str],
    *,
    prefer_language: str | None,
) -> list[str]:
    """EVERY accepted qid in the registered selection order (:func:`select_exactly` over all of them, by seed key): its first
    MAIN_N are the selected pack, the rest the order a replacement continues."""
    qid_of = {k: q for q, k in seed_key_of.items()}
    if len(qid_of) != len(seed_key_of):
        raise ReplaceRefused("two accepted qids share a seed key")
    keys = select_exactly(
        list(seed_key_of.values()),
        len(seed_key_of),
        language_of={seed_key_of[q]: language_of[q] for q in seed_key_of},
        prefer_language=prefer_language,
    )
    return [qid_of[k] for k in keys]


def next_in_order(
    pack_qids: Sequence[str],
    seed_key_of: Mapping[str, str],
    language_of: Mapping[str, str],
    drops: Sequence[str],
    *,
    prefer_language: str | None,
) -> list[tuple[str, str]]:
    """[(dropped qid, replacement qid)]: each replacement is the next accepted qid of :func:`selection_order` after the pack's
    last position that is not already in the pack (nor already chosen). Refuses a pack that is not the order's prefix (it is not
    the registered selection), a drop not in the pack and an exhausted order."""
    order = selection_order(seed_key_of, language_of, prefer_language=prefer_language)
    n = len(pack_qids)
    if list(pack_qids) != order[:n]:
        raise ReplaceRefused("the pack is not the registered selection of the accepted set")
    inpack = set(pack_qids)
    rest = iter(order[n:])
    out: list[tuple[str, str]] = []
    for d in drops:
        if d not in inpack:
            raise ReplaceRefused(f"dropped qid {d} is not in the pack")
        r = next((q for q in rest if q not in inpack), None)
        if r is None:
            raise ReplaceRefused("no accepted question left in the selection order")
        out.append((d, r))
    return out


def apply_replacements(pack_qids: Sequence[str], subs: Sequence[tuple[str, str]]) -> list[str]:
    """The pack with each dropped qid's SLOT taken by its replacement; every kept qid stays at its position."""
    inpack = set(pack_qids)
    seen: set[str] = set()
    m: dict[str, str] = {}
    for d, r in subs:
        if d not in inpack:
            raise ReplaceRefused(f"dropped qid {d} is not in the pack")
        if r in inpack:
            raise ReplaceRefused(f"replacement {r} is already in the pack")
        if r in seen or d in m:
            raise ReplaceRefused(f"a replacement or a drop is named twice ({d} -> {r})")
        seen.add(r)
        m[d] = r
    return [m.get(q, q) for q in pack_qids]


def leg_partition(qids: Sequence[str], legq: int) -> list[list[str]]:
    """S2-drive.sh's leg blocks: consecutive runs of ``legq`` questions in pack order."""
    if legq < 1:
        raise ValueError("legq < 1")
    return [list(qids[i : i + legq]) for i in range(0, len(qids), legq)]


def partition_check(
    old_legs: Sequence[Sequence[str]], new_legs: Sequence[Sequence[str]], subs: Mapping[str, str]
) -> list[int]:
    """The 0-based indices of the legs a replacement changed. Refuses unless every kept question sits at its SAME leg and
    position, and every substitution was applied exactly once at the dropped qid's position."""
    if len(old_legs) != len(new_legs) or [len(x) for x in old_legs] != [len(x) for x in new_legs]:
        raise ReplaceRefused("the leg count or a leg size changed")
    changed: list[int] = []
    used: Counter[str] = Counter()
    for i, (o, n) in enumerate(zip(old_legs, new_legs, strict=True)):
        hit = False
        for a, b in zip(o, n, strict=True):
            if a == b and a not in subs:
                continue
            if a in subs and b == a:
                raise ReplaceRefused(f"leg {i + 1}: the substitution of {a} was not applied")
            if a in subs and b == subs[a]:
                used[a] += 1
                hit = True
                continue
            raise ReplaceRefused(f"leg {i + 1}: a kept question moved or changed")
        if hit:
            changed.append(i)
    if set(used) != set(subs) or any(v != 1 for v in used.values()):
        raise ReplaceRefused("a substitution was not applied exactly once")
    return changed


def plan_amend_check(
    old_rows: Sequence[tuple[str, str, str, Sequence[str]]],
    new_rows: Sequence[tuple[str, str, str, Sequence[str]]],
    subs: Mapping[str, str],
) -> list[str]:
    """S2's plan rows (leg, clone, arms, qids): the names of the legs a replacement changed. Leg names, clones and arms must be
    equal row by row; the qids pass :func:`partition_check`."""
    if [r[0] for r in old_rows] != [r[0] for r in new_rows]:
        raise ReplaceRefused("the plan's leg names differ")
    for o, n in zip(old_rows, new_rows, strict=True):
        if o[1] != n[1] or o[2] != n[2]:
            raise ReplaceRefused(f"leg {o[0]}: its clone or arms differ")
    idx = partition_check([r[3] for r in old_rows], [r[3] for r in new_rows], subs)
    return [old_rows[i][0] for i in idx]
