"""THE DOC SEED-QUALITY FILTER of the S1 passage read (card section 2, DOC; revision r4, D-998 option A).

The DOC draw of r3 (stratum R, eval/tools/claimvalue/draw.py) picks boilerplate on this store: in the 420-seed draw
38 % of passages were under 200 bytes, 154 seeds held an exact duplicate passage, and both questions the author canary
accepted were about the sources' reference lists. This module filters every passage BEFORE a seed is assembled, so the
population stays derivable from the mechanism (a seed is what the draw makes, never a post-hoc pick):

  for each stratum-R candidate in the kit's hash order (bucket main), as r3 did:
    1. r3's own family pre-screen on the 30 neighbours (claimvalue.draw.r_seed_ok, three families at cosine 0.7);
    2. the candidate's rows (the seed chunk and its neighbours at cosine 0.7 or more) are put in the seed's own order
       (the seed chunk first, then claimvalue.draw.order_key(key|chunk_id), pick_passages' order), and each row is
       classed by ``passage_class``; a row with a class is dropped;
    3. DUP-SEED: of rows with the same normalised text inside the candidate, the first in that order is kept (if
       that copy's family is already full in pick_passages, the text leaves the seed although another family's
       copy could have carried it: within EVAL.15, a copy collapsed, no family dropped);
       DUP-DRAW: a row whose normalised text a seed ACCEPTED EARLIER in the draw already holds is dropped;
    4. the seed chunk itself must survive steps 2 and 3, else the candidate is rejected (a seed built around a
       filtered chunk is a boilerplate cluster);
    5. claimvalue.draw.pick_passages on the kept rows; the seed needs MIN_PASSAGES passages and MIN_FAMILIES
       families after filtering, else the next candidate is tried.
  The across-draw set grows only from accepted seeds, in hash order, so the first n seeds of a longer draw are the
  draw of n (the DOC block continues the same order).

THE RULES (every threshold below is pinned in the card; a change is a new card revision). Text is read NORMALISED:
every format codepoint (all of Unicode Cf, astral included) removed first, then NFKC, every decimal digit folded to ASCII, Arabic yeh and kaf
folded to the Persian forms, whitespace runs
folded to one space, casefolded. Lines are the passage's non-empty lines, each normalised.
  floor   normalised UTF-8 bytes under FLOOR_BYTES.
  cite    a reference list or citation block: the first line is a references-section heading (CITE_HEADINGS); or the
          bytes of bibliographic lines are CITE_LINE_SHARE or more of the passage's line bytes (a line of at most
          CITE_ENTRY_CHARS characters carrying a strong citation marker, or a year together with a bibliographic
          structure; a longer line, a paragraph, only when its own marker density reaches CITE_DENSITY, so prose
          with an in-text citation stays); or strong citation markers
          number CITE_DENSITY or more per 1,000 normalised bytes (reference lists cut by a PDF layout spread one
          entry over several lines).
  nav     navigation or a link list: the first line is a see-also / external-links heading (NAV_HEADINGS); or, with
          NAV_MIN_LINES or more lines, NAV_SHARE or more of them are short list items (a list marker, then at most
          NAV_ITEM_CHARS characters, no sentence end, no colon or code mark); a line of plain short text (a PDF column, a figure's labels)
          is not a list item, so wrapped prose and data in any script stay.
  signup  sign-up, account, footer or site-chrome boilerplate, in a passage under SIGNUP_MAX_BYTES (such blocks are
          short; a long text that names membership or registration is content): SIGNUP_MIN_DISTINCT or more distinct
          markers of SIGNUP_MARKERS, or one in a passage under SIGNUP_SHORT_BYTES.
  repeat  repeated lines: with REPEAT_MIN_LINES or more lines, REPEAT_SHARE or more of them repeat an earlier line of
          the same passage.
  The order of the classes is fixed (floor, cite, nav, signup, repeat): a passage is counted under its first class.

Pure: no database, no model. ``draw`` is the one live function (READ ONLY, MIG.06: the r3 statements unchanged)."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from .author import MIN_FAMILIES

RULES_VERSION = "seedq-r4"
FLOOR_BYTES = 200
MIN_PASSAGES = 3
CITE_LINE_SHARE = 0.5
CITE_ENTRY_CHARS = 400
CITE_DENSITY = 2.0
NAV_MIN_LINES = 6
NAV_SHARE = 0.6
NAV_ITEM_CHARS = 40
SIGNUP_MIN_DISTINCT = 2
SIGNUP_SHORT_BYTES = 600
SIGNUP_MAX_BYTES = 1500
REPEAT_MIN_LINES = 6
REPEAT_SHARE = 0.5
CLASSES = ("floor", "cite", "nav", "signup", "repeat")
#: REPORT-ONLY template-filler proxy (never a filter; card r4 section 11): a passage is "shared" when FILLER_LINE_SHARE
#: or more of its non-heading lines occur in a passage of ANOTHER document of the same seed; a seed is flagged when
#: FILLER_SEED_SHARE or more of its passages are shared
FILLER_LINE_SHARE = 0.5
FILLER_SEED_SHARE = 0.5
#: the EVAL.32 trigger read on the first full DOC wave (card r4): flagged seeds read FILLER_TRIGGER_MIN_READ or more
#: and accepted FILLER_TRIGGER_GAP or more under the unflagged ones
FILLER_TRIGGER_MIN_READ = 10
FILLER_TRIGGER_GAP = 0.25
DUP_SEED = "dup_seed"
DUP_DRAW = "dup_draw"

#: EVERY codepoint of Unicode general category Cf, astral ones included (author.CF is the BMP class the quote
#: locator uses; review-seedq m4)
CF_ALL = "".join(chr(c) for c in range(0x110000) if unicodedata.category(chr(c)) == "Cf")
_CF_RUN = re.compile("[" + re.escape(CF_ALL) + "]+")
#: Arabic letter forms folded to their Persian forms (yeh U+064A -> U+06CC, kaf U+0643 -> U+06A9; alef maksura
#: U+0649 -> U+06CC), so a Persian heading or marker typed either way matches (review-seedq m5)
_FA_FOLD = str.maketrans({"\u064a": "\u06cc", "\u0643": "\u06a9", "\u0649": "\u06cc"})
_WS = re.compile(r"\s+")

#: strong citation markers, read on normalised (casefolded, ASCII-digit) text; a doi token is one marker however it
#: is written (``doi:10.x/y``, ``doi.org/10.x/y``)
_STRONG_SRC = (
    r"(\bretrieved\b|\barchived\b|archive\.org|дата обращения|архивировано|\bisbn\b|\bissn\b|\boclc\b|\bdoi\b\S*"
    r"|\b10\.\d{4,}/|\barxiv\b|\bbibcode\b|\bpmid\b|\bpmc ?\d|\bjstor\b|\bs2cid\b|↑ +[^\W\d_]"
    r"|\[(?:j|m|c|d|r|n|s|eb/ol)\]|\bconsultado\b|\barchivado\b|بازبینی‌شده|بایگانی‌شده|بازیابی‌شده|访问日期"
    r"|\babgerufen\b|\barchiviert\b|acesso em|consulté le|\bconsultato\b|\bgnd\b|\bviaf\b|\blccn\b)"
)
YEAR = re.compile(r"(?<!\d)(?:1[6-9]\d\d|20\d\d)(?!\d)")
#: a bibliographic structure (with a YEAR on the same line, a line is a reference entry)
BIB = re.compile(
    r"(\bpp?\. ?\d|\(\d{4}[a-z]?\)|[—–] ?\d{4}\.|[—–] ?с\. ?\d|[—–] ?\d+ ?с\.|//|\bvol\.|\bno\. ?\d|№ ?\d"
    r"|\d+ ?\(\d+\) ?: ?\d+|; ?\d+ ?\(|\b[^\W\d_][^\W\d_'’-]+, [^\W\d_]\.|\"[^\"]{8,}\"|«[^»]{8,}»|“[^”]{8,}”"
    r"|\bet al\b|\beds?\.|\bin: )"
)
CITE_HEADINGS = frozenset(
    {
        "references", "reference", "notes", "footnotes", "bibliography", "sources", "further reading",
        "literature", "citations", "works cited", "notes and references",
        "примечания", "литература", "источники", "сноски", "список литературы",
        "پانویس", "منابع", "یادداشت‌ها", "کتاب‌شناسی", "منابع و مآخذ",
        "参考文献", "參考文獻", "注释", "註釋", "参考资料", "參考資料", "参考書目",
        "referencias", "notas", "bibliografía", "fuentes",
        "einzelnachweise", "literatur", "anmerkungen", "quellen",
        "المراجع", "مراجع", "المصادر", "مصادر", "هوامش",
        "références", "notes et références", "bibliographie",
        "referências", "bibliografia", "note", "fonti",
    }
)  # fmt: skip
NAV_HEADINGS = frozenset(
    {
        "see also", "external links", "links", "related articles", "read more", "related",
        "см. также", "ссылки", "внешние ссылки",
        "همچنین ببینید", "پیوند به بیرون", "جستارهای وابسته",
        "相关条目", "參見", "参见", "外部链接", "外部連結",
        "véase también", "enlaces externos", "siehe auch", "weblinks",
        "اقرأ أيضًا", "اقرأ أيضا", "انظر أيضًا", "انظر أيضا", "وصلات خارجية",
        "voir aussi", "liens externes", "ver também", "ligações externas", "vedi anche", "collegamenti esterni",
    }
)  # fmt: skip
#: sign-up, account, footer and site-chrome markers (normalised text; a marker is counted once however often)
SIGNUP_MARKERS = (
    "subscribe", "newsletter", "sign up", "sign in", "log in", "unsubscribe", "cookie", "privacy policy",
    "terms of use", "terms of service", "all rights reserved", "©", "follow us", "skip to main content",
    "skip to search", "toggle sidebar", "remember language", "submit document feedback", "submit documentation feedback",
    "product folder links", "back to top", "was this page helpful", "help improve mdn", "learn how to contribute",
    "this page was last modified", "this page was last edited", "war diese übersetzung hilfreich", "此页是否对你有帮助",
    "страница в последний раз была отредактирована", "این صفحه آخرین‌بار",
    "подписаться", "подписк", "рассылк", "все права защищены", "политика конфиденциальности", "перейти к навигации",
    "перейти к поиску",
    "عضویت", "خبرنامه", "ثبت‌نام", "کلیه حقوق", "تمامی حقوق", "تمام حقوق",
    "订阅", "登录", "注册", "版权所有", "跳到", "隐私政策",
    "suscríbete", "suscribirse", "boletín", "iniciar sesión", "derechos reservados", "política de privacidad",
    "mostrar u ocultar la barra lateral",
    "abonnieren", "alle rechte vorbehalten", "datenschutz", "seitenleiste umschalten", "zum inhalt springen",
    "abonnez-vous", "s'abonner", "tous droits réservés", "passer au contenu", "basculer la barre latérale",
    "اشترك", "النشرة البريدية", "تسجيل الدخول", "جميع الحقوق محفوظة",
    "inscreva-se", "todos os direitos reservados", "iscriviti", "tutti i diritti riservati",
)  # fmt: skip


def _digits(text: str) -> str:
    return "".join(
        str(unicodedata.decimal(c)) if not c.isascii() and c.isdecimal() else c for c in text
    )


def normalise(text: str) -> str:
    """Format codepoints (every Cf) removed FIRST, so one inside a combining sequence cannot block composition; then
    NFKC, digits folded to ASCII, Arabic yeh/kaf folded to the Persian forms, whitespace folded, casefolded, and NFKC
    once more (casefolding can leave a non-NFKC string)."""
    t = unicodedata.normalize("NFKC", _CF_RUN.sub("", text))
    t = _WS.sub(" ", _digits(t).translate(_FA_FOLD)).strip().casefold()
    return unicodedata.normalize("NFKC", t)


def _lex(word: str) -> str:
    """A lexicon entry read the way the text is read (format codepoints out, NFKC, casefolded): a Farsi marker
    typed with its ZWNJ still matches (C1)."""
    return normalise(word)


STRONG = re.compile(_CF_RUN.sub("", _STRONG_SRC))  # lower case already; a regex is never casefolded
CITE_HEADINGS_N = frozenset(_lex(w) for w in CITE_HEADINGS)
NAV_HEADINGS_N = frozenset(_lex(w) for w in NAV_HEADINGS)
SIGNUP_MARKERS_N = tuple(dict.fromkeys(_lex(w) for w in SIGNUP_MARKERS))
_LIST_ITEM = re.compile(r"^(?:[-*•·▪►]|\d{1,3}[.)])\s+(.*)$")
_SENTENCE_END = re.compile(r"[.!?。！？؟;；]$")
_NOT_NAV = re.compile(r"[:`：]")
_HEAD_STRIP = re.compile(
    r"^[#\s*_=]+|[\s:*_=]+$|\[(?:edit|править|ویرایش|editar|编辑|編輯|modifier|bearbeiten|عدل|modifica)[^\]]*\]"
)


def text_hash(text: str) -> str:
    return hashlib.sha256(normalise(text).encode("utf-8")).hexdigest()


def lines(text: str) -> list[str]:
    return [n for n in (normalise(ln) for ln in text.split("\n")) if n]


def _heading(line: str) -> str:
    prev = None
    h = line
    while prev != h:
        prev, h = h, _HEAD_STRIP.sub("", h).strip()
    return h


def cite_line(line: str) -> bool:
    """A normalised line is a reference entry: an entry-sized line (CITE_ENTRY_CHARS or fewer characters) with a
    strong marker or a year and a bibliographic structure; a longer line (a paragraph) only at the density bar."""
    if len(line) <= CITE_ENTRY_CHARS:
        return bool(STRONG.search(line) or (YEAR.search(line) and BIB.search(line)))
    return cite_density(line) >= CITE_DENSITY


def cite_share(ls: Sequence[str]) -> float:
    tot = sum(len(ln.encode("utf-8")) for ln in ls)
    return sum(len(ln.encode("utf-8")) for ln in ls if cite_line(ln)) / tot if tot else 0.0


def cite_density(norm: str) -> float:
    b = len(norm.encode("utf-8"))
    return 1000.0 * len(STRONG.findall(norm)) / b if b else 0.0


def nav_share(ls: Sequence[str]) -> float:
    if not ls:
        return 0.0
    short = 0
    for ln in ls:
        m = _LIST_ITEM.match(ln)
        item = m.group(1) if m else ""
        if (
            m
            and len(item) <= NAV_ITEM_CHARS
            and not _SENTENCE_END.search(item)
            and not _NOT_NAV.search(item)
        ):
            short += 1
    return short / len(ls)


def signup_markers(norm: str) -> int:
    return sum(1 for mk in SIGNUP_MARKERS_N if mk in norm)


def repeat_share(ls: Sequence[str]) -> float:
    if not ls:
        return 0.0
    seen: set[str] = set()
    rep = 0
    for ln in ls:
        if ln in seen:
            rep += 1
        seen.add(ln)
    return rep / len(ls)


def passage_class(text: str) -> str | None:
    """The first class of CLASSES the passage falls in, or None (the passage is kept)."""
    norm = normalise(text)
    nbytes = len(norm.encode("utf-8"))
    if nbytes < FLOOR_BYTES:
        return "floor"
    ls = lines(text)
    head = _heading(ls[0]) if ls else ""
    if (
        head in CITE_HEADINGS_N
        or cite_share(ls) >= CITE_LINE_SHARE
        or cite_density(norm) >= CITE_DENSITY
    ):
        return "cite"
    if head in NAV_HEADINGS_N or (len(ls) >= NAV_MIN_LINES and nav_share(ls) >= NAV_SHARE):
        return "nav"
    n_sign = signup_markers(norm)
    if nbytes < SIGNUP_MAX_BYTES and (
        n_sign >= SIGNUP_MIN_DISTINCT or (n_sign >= 1 and nbytes < SIGNUP_SHORT_BYTES)
    ):
        return "signup"
    if len(ls) >= REPEAT_MIN_LINES and repeat_share(ls) >= REPEAT_SHARE:
        return "repeat"
    return None


# ------------------------------------------------------------------------------------------------ seed assembly
def assemble(
    key: str,
    seed_cid: str,
    rows: Iterable[Sequence[Any]],
    family_of: Callable[[str], str],
    used: set[str],
) -> tuple[list[dict[str, Any]] | None, str, Counter[tuple[str, str]]]:
    """One candidate's seed from its rows (chunk_id, doc sha256, char_start, language, text, title), filtered.

    Returns (passages or None, the outcome, the rows by (language, class or "kept")). Outcomes: "accepted",
    "seed_<class>" (the seed chunk was dropped, by its class), "families" (under MIN_FAMILIES after filtering),
    "passages" (under MIN_PASSAGES after filtering). ``used`` (the normalised hashes of the passages of seeds accepted
    earlier) is read here and never written: ``draw`` adds an accepted seed's hashes."""
    from claimvalue import draw as D

    ordered = sorted(rows, key=lambda r: (r[0] != seed_cid, D.order_key(f"{key}|{r[0]}")))
    dropped: Counter[tuple[str, str]] = Counter()
    kept: list[tuple[Any, ...]] = []
    seen: set[str] = set()
    seed_drop: str | None = None
    for r in ordered:
        h = text_hash(r[4])
        cls = passage_class(r[4])
        if cls is None and h in used:
            cls = DUP_DRAW
        if cls is None and h in seen:
            cls = DUP_SEED
        dropped[(str(r[3]), cls or "kept")] += 1
        if cls is not None:
            if r[0] == seed_cid:
                seed_drop = cls
            continue
        seen.add(h)
        kept.append(tuple(r))
    if seed_drop is not None or not any(r[0] == seed_cid for r in kept):
        return None, f"seed_{seed_drop or 'missing'}", dropped
    if len({family_of(r[1]) for r in kept}) < MIN_FAMILIES:
        return None, "families", dropped
    passages = D.pick_passages(kept, family_of, key)
    if len(passages) < MIN_PASSAGES or len({p["family"] for p in passages}) < MIN_FAMILIES:
        return None, "passages", dropped
    return passages, "accepted", dropped


def draw(
    conn: Any, n_seeds: int, family_of: Callable[[str], str], expect_db: str
) -> dict[str, Any]:
    """Stratum R seeds in the kit's hash order (bucket main), each assembled from FILTERED passages. READ ONLY, the
    r3 statements unchanged (MIG.06): one hash-ordered scan of km.chunks with a LIMIT, one ANN read of 30 neighbours
    a candidate, one chunk read a candidate that passes the family pre-screen; 60 s statement timeout."""
    from claimvalue import draw as D
    from d3cap.common import assert_read_only
    from sqlalchemy import text

    assert_read_only(conn, expect_db)
    conn.execute(text("SET LOCAL statement_timeout = '60s'"))
    conn.execute(text("SET LOCAL hnsw.ef_search = 120"))
    cands = conn.execute(
        text(D._R_CAND_SQL), {"salt": D.SALT, "lim": D.r_candidate_limit(n_seeds)}
    ).all()
    got = run_draw(
        [(str(c), str(s)) for c, s in cands],
        lambda cid: [
            (str(r[0]), str(r[1]), float(r[2]))
            for r in conn.execute(text(D._R_NB_SQL), {"cid": cid}).all()
        ],
        lambda ids: [tuple(r) for r in conn.execute(text(D._CHUNKS_SQL), {"ids": ids}).all()],
        n_seeds,
        family_of,
    )
    conn.rollback()
    return got


def run_draw(
    cands: Sequence[tuple[str, str]],
    neighbours: Callable[[str], Sequence[tuple[str, str, float]]],
    rows_of: Callable[[list[str]], Sequence[Sequence[Any]]],
    n_seeds: int,
    family_of: Callable[[str], str],
) -> dict[str, Any]:
    """The draw's loop over (chunk_id, doc sha256) candidates in the hash order, with the two reads as functions:
    ``neighbours(cid)`` -> [(chunk_id, doc sha256, cosine)], ``rows_of(ids)`` -> the chunk rows."""
    from claimvalue import draw as D

    seeds: list[dict[str, Any]] = []
    used: set[str] = set()
    outcomes: Counter[str] = Counter()
    rows_by: Counter[tuple[str, str]] = Counter()
    tried = 0
    for cid, sha in cands:
        key = f"R|{cid}"
        if D.bucket(key) not in D.BUCKETS["main"]:
            continue
        if len(seeds) >= n_seeds:
            break
        tried += 1
        nbs = neighbours(cid)
        if not D.r_seed_ok(sha, [(s, c) for _i, s, c in nbs], family_of, min_families=MIN_FAMILIES):
            outcomes["prescreen_families"] += 1
            continue
        rows = rows_of([cid, *[i for i, _s, c in nbs if c >= 0.7]])
        passages, outcome, drop = assemble(key, cid, rows, family_of, used)
        outcomes[outcome] += 1
        rows_by.update(drop)
        if passages is None:
            continue
        used.update(text_hash(p["text"]) for p in passages)
        seeds.append({"seed_key": key, "stratum": "R", "passages": passages})
    dropped: Counter[str] = Counter()
    for (_lang, cls), n in rows_by.items():
        if cls != "kept":
            dropped[cls] += n
    return {
        "seeds": seeds,
        "tried": tried,
        "candidates": len(cands),
        "outcomes": dict(sorted(outcomes.items())),
        "dropped": dict(sorted(dropped.items())),
        "rows_by_language": {
            lang: dict(sorted((c, n) for (lg, c), n in rows_by.items() if lg == lang))
            for lang in sorted({lg for lg, _c in rows_by})
        },
    }


def thresholds() -> dict[str, Any]:
    """Every pinned value of the rules, for the draw manifest (the card pins the same values)."""
    return {
        "rules_version": RULES_VERSION,
        "floor_bytes": FLOOR_BYTES,
        "min_passages": MIN_PASSAGES,
        "min_families": MIN_FAMILIES,
        "cite_line_share": CITE_LINE_SHARE,
        "cite_entry_chars": CITE_ENTRY_CHARS,
        "cite_density_per_kb": CITE_DENSITY,
        "nav_min_lines": NAV_MIN_LINES,
        "nav_share": NAV_SHARE,
        "nav_item_chars": NAV_ITEM_CHARS,
        "signup_min_distinct": SIGNUP_MIN_DISTINCT,
        "signup_short_bytes": SIGNUP_SHORT_BYTES,
        "signup_max_bytes": SIGNUP_MAX_BYTES,
        "repeat_min_lines": REPEAT_MIN_LINES,
        "repeat_share": REPEAT_SHARE,
        "lexicon_sha256": lexicon_sha(),
    }


def lexicon_sha() -> str:
    """One sha256 over every pattern and word list the rules read."""
    h = hashlib.sha256()
    for part in (
        "normalise: Cf out first (every Cf), NFKC, digits, fa letters, whitespace, casefold, NFKC",
        CF_ALL,
        json.dumps(sorted(_FA_FOLD.items())),
        STRONG.pattern,
        YEAR.pattern,
        BIB.pattern,
        "\n".join(sorted(CITE_HEADINGS)),
        "\n".join(sorted(NAV_HEADINGS)),
        "\n".join(SIGNUP_MARKERS),
        _LIST_ITEM.pattern,
        _SENTENCE_END.pattern,
        _NOT_NAV.pattern,
        _HEAD_STRIP.pattern,
    ):
        h.update(part.encode("utf-8") + b"\0")
    return h.hexdigest()


def filler_flag(passages: Sequence[Mapping[str, Any]]) -> bool:
    """The report-only template-filler proxy of one seed (``passages``: dicts with text and doc_sha256)."""
    sets = [{ln for ln in lines(str(p["text"])) if not ln.startswith("#")} for p in passages]
    shared = 0
    for i, p in enumerate(passages):
        others: set[str] = set()
        for j, q in enumerate(passages):
            if j != i and q["doc_sha256"] != p["doc_sha256"]:
                others |= sets[j]
        if sets[i] and len(sets[i] & others) / len(sets[i]) >= FILLER_LINE_SHARE:
            shared += 1
    return bool(passages) and shared / len(passages) >= FILLER_SEED_SHARE


def filler_lines(by_flag: Mapping[str, Mapping[str, int]]) -> list[str]:
    """DOC-ACCEPT's report-only line by the filler proxy, and the registered EVAL.32 trigger."""
    f, u = by_flag.get("flagged", {}), by_flag.get("unflagged", {})
    fr, fa, ur, ua = f.get("read", 0), f.get("accepted", 0), u.get("read", 0), u.get("accepted", 0)
    rf = fa / fr if fr else None
    ru = ua / ur if ur else None
    trip = (
        rf is not None
        and ru is not None
        and fr >= FILLER_TRIGGER_MIN_READ
        and ru - rf >= FILLER_TRIGGER_GAP
    )
    return [
        f"S1 DOC-ACCEPT report-only, by the template-filler proxy: flagged accepted {fa} of {fr} | unflagged "
        f"{ua} of {ur} | refusals by flag {json.dumps(by_flag.get('refusals', {}), sort_keys=True)}",
        "S1 DOC-ACCEPT filler trigger (EVAL.32; flagged read "
        f"{FILLER_TRIGGER_MIN_READ} or more and accepted {FILLER_TRIGGER_GAP} or more under the unflagged): "
        + (
            "TRIPPED -> a finding: no further DOC wave; put the filler rule to the controller"
            if trip
            else "not tripped"
        ),
    ]


def seed_stats(seeds: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts of a draw's passages (no text): bytes under the floor, seeds with a within-seed duplicate, seeds
    holding a passage of each class, passages by language."""
    n_p = 0
    under = 0
    dup_seeds = 0
    by_class: Counter[str] = Counter()
    seeds_with: Counter[str] = Counter()
    lang: Counter[str] = Counter()
    for s in seeds:
        hs = [text_hash(p["text"]) for p in s["passages"]]
        if len(set(hs)) < len(hs):
            dup_seeds += 1
        got: set[str] = set()
        for p in s["passages"]:
            n_p += 1
            lang[p["language"]] += 1
            if len(p["text"].encode("utf-8")) < FLOOR_BYTES:
                under += 1
            c = passage_class(p["text"])
            if c is not None:
                by_class[c] += 1
                got.add(c)
        seeds_with.update(got)
    return {
        "seeds": len(seeds),
        "passages": n_p,
        "under_200_raw_bytes": under,
        "seeds_with_within_seed_duplicate": dup_seeds,
        "passages_by_class": dict(sorted(by_class.items())),
        "seeds_holding_class": dict(sorted(seeds_with.items())),
        "passages_by_language": dict(sorted(lang.items())),
    }
