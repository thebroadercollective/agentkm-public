"""OI-868 PREREG FA-ING-OCR-KMOCR-r2.2: the zero-cost proof tools of the route-like leg (no model call, no database).

Two jobs, both on the 24 + 24 pinned references (``eval/packs/model-validator/fa-scope-ing-r2/pages-r2.jsonl``) and the
r2.1 scorer moved into ``eval/tools/fa_ocr_route.py``:

  * ``c1`` / ``c3``: the C1 irrelevance audit and the C3 passability pairs of the PREREG, REPRODUCED here from the run
    root's ``tools/proof_r2.py`` / ``tools/proof_r21.py`` (the synthesizer ported with the same draw order; invisible
    codepoints written as escapes). Their outputs equal the landed ``eval/reports/session-147/oi868-r2/proof21/
    c1-irrelevance-r21.out`` and ``c3-synthesized-r21.out`` line for line (the unit tests pin that).
  * ``real-proof``: PREREG section 8.5, the two-direction proof on REAL exemplars (R-147-13; R-139-13: dots' real read
    of each page is the BASE text, errors and page-failure modes are applied to it). After the dots pair (SERVED-
    ADEQUATELY, the Picture floor met) and before any km-ocr Persian call. PINNED (L1, D-1705; the pins live in
    ``fa_ocr_route.REAL_PROOF_*``): four cells (known-better; 25 % failed Persian pages; 0.060 errors per letter; half
    of one random paragraph dropped on 25 % of Persian pages), sigma 0.7, both twin models, 16,000 shared and 4,000
    independent pairs per cell, seeds sha256("oi868-r22-real|<cell>|<model>|<chunk>")[:12] over chunks of 250 in
    order; each cell's one-sided 95 % Wilson lower bound must reach 0.95. A page dots read BAD (run A or B) takes its
    reference's perfect transcript as base, counted and reported. There is NO draw-count flag: a miss is never re-run
    with more draws (the seeds are fixed, so a re-run would reproduce the same bytes), and a second run on the same
    out dir is refused. ``--smoke N`` exists for rehearsals only: its file is never a reading and the km-ocr staging
    refuses it.

Heavy compute: the full real-proof is 80,000 synthesized pairs (96 page scorings each). Run it in a capped scope
(``systemd-run --user --scope -p MemoryMax=8G``), at most 8 workers (the pool refuses more).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from multiprocessing import Pool
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:  # pragma: no cover - import bootstrap
        sys.path.insert(0, str(_p))

import fa_ing_probe_pack as fip  # noqa: E402
import fa_ocr_route as R  # noqa: E402
from fa_ocr_route import (  # noqa: E402
    OK,
    OMISSION_RUN,
    RF_VERSION,
    ZW,
    score_page_r21,
    verdict_r21,
)
from rapidfuzz import fuzz  # noqa: E402

MAX_WORKERS = 8


def load_pages() -> list[dict[str, Any]]:
    return R.load_pages()


# ======================================================================================================================
# PORTED from the run root's tools/proof_r2.py (af59d0a2...) and tools/proof_r21.py (22d1c85e...): the synthesizer and
# the C1 / C3 generators, the same draw order (``P.`` prefixes dropped; invisible codepoints as escapes).
# ======================================================================================================================


FA_GROUPS = ["بپتثنی", "جچحخ", "دذ", "رزژ", "سش", "صض", "طظ", "عغ", "فق", "کگ", "وؤ", "هة"]


FA_LETTERS = "ابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی"


EN_GROUPS = ["rn", "il1", "o0", "ce", "uv", "hb", "mn", "ft"]


EN_LETTERS = "abcdefghijklmnopqrstuvwxyz"


def is_ar(c: str) -> bool:
    return "\u0600" <= c <= "ۿ"


def char_noise(text: str, rate: float, rng: random.Random) -> str:
    """Realistic OCR character errors on the RAW text: substitutions inside confusable groups (dot-group confusions
    for Persian), deletions and insertions, at ``rate`` per letter; spaces and punctuation untouched."""
    pos = [i for i, c in enumerate(text) if c.isalnum()]
    rate = min(
        rate, 0.9
    )  # a dispersed page rate is clipped below 1 (a page that bad is a bad page either way)
    if not pos or rate <= 0:
        return text
    k = (
        min(len(pos), sum(1 for _ in range(len(pos)) if rng.random() < rate))
        if len(pos) < 64
        else min(len(pos), _binom(len(pos), rate, rng))
    )
    if k == 0:
        return text
    chosen = set(rng.sample(pos, k))
    out = []
    for i, c in enumerate(text):
        if i not in chosen:
            out.append(c)
            continue
        u = rng.random()
        ar = is_ar(c)
        if u < 0.6:
            grp = next((g for g in (FA_GROUPS if ar else EN_GROUPS) if c.lower() in g), None)
            pool = [
                x for x in (grp or (FA_LETTERS if ar else EN_LETTERS)) if x != c.lower()
            ] or list(FA_LETTERS)
            out.append(rng.choice(pool))
        elif u < 0.85:
            continue
        else:
            out.append(c)
            out.append(rng.choice(FA_LETTERS if ar else EN_LETTERS))
    return "".join(out)


def _binom(n: int, p: float, rng: random.Random) -> int:
    # normal approximation with continuity, clipped (n >= 64 only)
    mu, sd = n * p, math.sqrt(n * p * (1 - p))
    return max(0, min(n, int(round(rng.gauss(mu, sd)))))


def reverse_words(
    text: str, frac: float, rng: random.Random, chosen: set[int] | None = None
) -> tuple[str, set[int]]:
    """The fx-001 mode: the letter order of a share of the Arabic-script words written backwards."""
    toks = text.split(" ")
    idx = [i for i, t in enumerate(toks) if sum(is_ar(c) for c in t) >= 2]
    if chosen is None:
        chosen = set(rng.sample(idx, int(round(frac * len(idx))))) if idx else set()
    return " ".join(t[::-1] if i in chosen else t for i, t in enumerate(toks)), chosen


def render_blocks(blocks: list, lang: str, rng: random.Random, legit: bool) -> str:
    """A perfect transcript of the page's blocks in its one reading order, with the LEGITIMATE variants a real answer
    may carry (registered irrelevant: heading markers, a header / spec block as a GFM table, picture placeholder
    markup, an inline [NO_TEXT] line, line wraps, Arabic yeh / kaf, ASCII digits, ZWNJ as a space)."""
    i = 1 if lang == "fa" else 2
    parts = []
    table = legit and rng.random() < 0.3
    placeholder = legit and rng.random() < 0.3
    inline_sentinel = legit and rng.random() < 0.3
    if placeholder:
        parts.append("![](image-1.png)")
    for typ, *txt in blocks:
        t = txt[i - 1]
        if typ == "photo-slot":
            if placeholder:
                parts.append("![](image-2.png)")
            if inline_sentinel:
                parts.append("[NO_TEXT]")
            continue
        if legit and typ == "h1" and rng.random() < 0.7:
            t = "# " + t
        elif legit and typ == "h2" and rng.random() < 0.7:
            t = "## " + t
        elif table and typ in ("header", "spec"):
            rows = [ln.split(": ", 1) if ": " in ln else [ln, ""] for ln in t.split("\n")]
            t = "\n".join(
                [f"| {rows[0][0]} | {rows[0][1]} |", "|---|---|"]
                + [f"| {a} | {b} |" for a, b in rows[1:]]
            )
        elif legit and typ == "para" and rng.random() < 0.5:
            w = t.split(" ")
            for j in range(12, len(w), 13):
                w[j] = "\n" + w[j]
            t = " ".join(w)
        parts.append(t)
    if inline_sentinel and not any(p == "[NO_TEXT]" for p in parts):
        parts.append("[NO_TEXT]")
    out = "\n\n".join(parts)
    if legit and lang == "fa":
        if rng.random() < 0.2:
            out = out.replace("ی", "ي").replace("ک", "ك")
        if rng.random() < 0.3:
            out = out.translate({ord("۰") + d: ord("0") + d for d in range(10)})
        if rng.random() < 0.3:
            out = out.replace("\u200c", " ")
    return out


MODES = (
    ("reversed", 23),
    ("runaway_rep", 11),
    ("runaway_len", 7),
    ("near_blank", 1),
)  # census/kmocr-failure-modes


def pick_mode(rng: random.Random) -> str:
    tot = sum(w for _m, w in MODES)
    u = rng.random() * tot
    for m, w in MODES:
        u -= w
        if u < 0:
            return m
    return MODES[-1][0]


def synth_read(
    page: dict,
    lang: str,
    rate: float,
    mode: str | None,
    rng: random.Random,
    legit: bool = True,
    shared: dict | None = None,
) -> tuple[str, str, str | None]:
    """(raw answer, finish_reason, stop_reason) for one page read."""
    blocks = page["blocks"]
    if mode == "block_drop":
        # drop the first half of the page's first paragraph BEFORE noise (a fixed bug: dropping after noise never
        # matched the noised text, so the stress cell first run measured nothing; EDGES-ADDENDUM.txt)
        i = next((j for j, b in enumerate(blocks) if b[0] == "para"), None)
        if i is not None:
            k = 1 if lang == "fa" else 2
            b = list(blocks[i])
            b[k] = b[k][len(b[k]) // 2 :]
            blocks = blocks[:i] + [b] + blocks[i + 1 :]
    raw = render_blocks(blocks, lang, rng, legit)
    raw = char_noise(raw, rate, rng)
    if mode is None:
        return raw, "stop", None
    if mode == "reversed":
        frac = shared.get("frac") if shared and "frac" in shared else rng.uniform(0.3, 0.7)
        raw2, ch = reverse_words(raw, frac, rng, shared.get("chosen") if shared else None)
        if shared is not None:
            shared.setdefault("frac", frac)
            shared.setdefault("chosen", ch)
        return raw2, "stop", None
    if mode in ("runaway_rep", "runaway_len"):
        q = shared.get("q") if shared and "q" in shared else rng.uniform(0.3, 0.8)
        if shared is not None:
            shared.setdefault("q", q)
        head = raw[: int(len(raw) * q)]
        seg = head[-30:] if len(head) >= 30 else (head or "x")
        loop = (seg + " ") * max(1, 4000 // max(1, len(seg)))
        if mode == "runaway_rep":
            return head + loop, "repetition", "repetition_detected"
        return head + loop, "length", None
    if mode == "near_blank":
        return "۳" if lang == "fa" else "3", "stop", None
    if mode == "block_drop":
        return raw, "stop", None
    raise ValueError(mode)


def synth_read21(page, lang, rate, mode, rng, legit=True, shared=None, post_fa=None):
    """The r2 synthesizer (proof_r2.synth_read, unchanged) plus the reviewer's two extensions, ported verbatim: the
    omission shapes 'bd:<frac>:<first|rand|mid>' and the Persian orthography habits (post_fa: zwnj | zwnj_half | orth)."""
    if mode and mode.startswith("bd:"):
        _, frac, which = mode.split(":")
        frac = float(frac)
        blocks = page["blocks"]
        paras = [j for j, bb in enumerate(blocks) if bb[0] == "para"]
        if paras:
            if which == "first":
                i = paras[0]
            else:
                if shared is not None and "bd_i" in shared:
                    i = shared["bd_i"]
                else:
                    i = rng.choice(paras)
                    if shared is not None:
                        shared["bd_i"] = i
            k = 1 if lang == "fa" else 2
            bl = list(blocks[i])
            nn = len(bl[k])
            cut = int(nn * frac)
            if which == "mid":
                s = (nn - cut) // 2
                bl[k] = bl[k][:s] + bl[k][s + cut :]
            else:
                bl[k] = bl[k][cut:]
            blocks = blocks[:i] + [bl] + blocks[i + 1 :]
        raw = render_blocks(blocks, lang, rng, legit)
        raw = char_noise(raw, rate, rng)
        fin, stop = "stop", None
    else:
        raw, fin, stop = synth_read(page, lang, rate, mode, rng, legit, shared)
    if post_fa and lang == "fa":
        if post_fa in ("zwnj", "orth"):
            raw = raw.replace(ZW, "")
        elif post_fa == "zwnj_half":
            raw = "".join(c for c in raw if not (c == ZW and rng.random() < 0.5))
        if post_fa == "orth":
            raw = raw.replace("،", ",").replace("؛", ";").replace("٫", ".")
    return raw, fin, stop


def lo95(k: int, n: int) -> float:
    """one-sided 95 % Wilson lower bound (the reviewer's)"""
    if n == 0:
        return 0.0
    z = 1.6449
    p = k / n
    den = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / den


C1_EXT = {  # the reviewer's C1 extension (rev-scratch/rev/c1_ext.py), every variant
    "zwnj_dropped": lambda t: t.replace(ZW, ""),
    "zwnj_to_zwj": lambda t: t.replace(ZW, "\u200d"),
    "arabic_indic_digits": lambda t: t.translate({ord("۰") + d: 0x0660 + d for d in range(10)}),
    "tatweel_every_20th_arabic": lambda t: "".join(
        c + ("ـ" if ("\u0600" <= c <= "ۿ" and i % 20 == 0) else "") for i, c in enumerate(t)
    ),
    "fa_comma_semicolon_qmark_to_ascii": lambda t: t.replace("،", ",")
    .replace("؛", ";")
    .replace("؟", "?"),
    "ascii_punct_to_fa": lambda t: t.replace(",", "،").replace(";", "؛").replace("?", "؟"),
    "nbsp_for_space": lambda t: t.replace(" ", "\u00a0"),
    "narrow_nbsp_for_zwnj": lambda t: t.replace(ZW, "\u202f"),
    "thin_space_every_5th": lambda t: " ".join(
        w if i % 5 else w + "\u2009" for i, w in enumerate(t.split(" "))
    ),
    "tab_for_space_every_7th": lambda t: "".join(
        ("\t" if (c == " " and i % 7 == 0) else c) for i, c in enumerate(t)
    ),
    "zero_width_space_sprinkled": lambda t: t.replace(" ", " \u200b"),
    "bom_prefix": lambda t: "\ufeff" + t,
    "crlf": lambda t: t.replace("\n", "\r\n"),
    "double_spaces": lambda t: t.replace(" ", "  "),
    "bold_paragraph_starts": lambda t: "\n\n".join(
        ("**" + x + "**") if x else x for x in t.split("\n\n")
    ),
    "html_br_wraps": lambda t: t.replace("\n", "<br>\n"),
    "bullets_on_lines": lambda t: "\n".join(("- " + x) if x.strip() else x for x in t.split("\n")),
    "rtl_embed_marks": lambda t: "\n".join("\u202b" + x + "\u202c" for x in t.split("\n")),
    "isolates_and_lrm": lambda t: "\n".join("\u2067" + x + "\u2069\u200e" for x in t.split("\n")),
    "md_escapes": lambda t: t.replace(".", "\\.")
    .replace("-", "\\-")
    .replace("(", "\\(")
    .replace(")", "\\)"),
    "picture_alt_text": lambda t: "![logo emblem](image-1.png)\n\n" + t,
    "picture_caption_words_bracketed": lambda t: t + "\n\n[signature] [seal]",
    "code_fence_wrap": lambda t: "```markdown\n" + t + "\n```",
    "blockquote": lambda t: "\n".join("> " + x for x in t.split("\n")),
    "hr_between_blocks": lambda t: t.replace("\n\n", "\n\n---\n\n"),
}


PIC_LABELS = {
    "picture_label_paren": "(signature)",
    "picture_label_plain_word": "Signature",
    "picture_label_html_comment": "<!-- image -->",
    "picture_label_img_tag": '<img src="a.png" alt="logo">',
}


class _Always(random.Random):
    def random(self):  # noqa: D401
        return 0.0


def cmd_c1(out: Path) -> list[str]:
    pages = load_pages()
    lines = [
        f"OI868-R21 C1 IRRELEVANCE (perfect transcripts of the 48 pinned pages through the r2.1 scorer and "
        f"production's post-processing; rapidfuzz {RF_VERSION})"
    ]

    def base(p, lang):
        return render_blocks(p["blocks"], lang, random.Random(1), legit=False)

    for name, fn in [("plain", lambda t: t), ("all_r2_variants_at_once", None)] + list(
        C1_EXT.items()
    ):
        cers, oms, changed = [], 0, 0
        for p in pages:
            for lang in ("fa", "en"):
                b = base(p, lang)
                t = render_blocks(p["blocks"], lang, _Always(), True) if fn is None else fn(b)
                if t == b and name not in ("plain",):
                    continue
                changed += 1
                sc = score_page_r21(p["reference_" + lang], t)
                cers.append(sc["cer"])
                oms += int(sc["bad"])
        if changed:
            lines.append(
                f"C1 variant {name}: pages changed {changed} of 48; scoring CER 0 {sum(c == 0 for c in cers)}; "
                f"max CER {max(cers):.4f}; bad reads {oms}"
            )
        else:
            lines.append(f"C1 variant {name}: changes no page")
    # orthography habits a real engine may have (the reviewer's M3 classes), now hidden
    for name, post in (
        ("orth_every_zwnj_joined", "zwnj"),
        ("orth_joined_plus_ascii_punct_and_decimal", "orth"),
    ):
        cers = []
        for p in pages:
            t = synth_read21(p, "fa", 0.0, None, random.Random(1), False, None, post)[0]
            cers.append(score_page_r21(p["reference_fa"], t)["cer"])
        lines.append(
            f"C1 habit {name} (fa, 24 pages): scoring CER 0 {sum(c == 0 for c in cers)}; max CER "
            f"{max(cers):.4f} (the decimal separator stays counted)"
        )
    # registered COUNTED classes
    t_dec = [(p, base(p, "fa").replace("٫", ".")) for p in pages if "٫" in p["reference_fa"]]
    cs = [score_page_r21(p["reference_fa"], t)["cer"] for p, t in t_dec]
    lines.append(
        f"C1 COUNTED decimal_separator_ascii (fa pages with U+066B: {len(cs)}): max CER {max(cs):.4f}; "
        f"registered: counted (production's search fold keeps U+066B)"
    )
    for name, tok in PIC_LABELS.items():
        res = []
        for lang in ("fa", "en"):
            cers, bad = [], 0
            for p in pages:
                t = base(p, lang) + "".join("\n\n" + tok for _ in range(len(p["pictures"])))
                sc = score_page_r21(p["reference_" + lang], t)
                cers.append(sc["cer"])
                bad += int(sc["bad"])
            res.append(f"{lang} max CER {max(cers):.4f} bad {bad}")
        lines.append(
            f"C1 COUNTED {name} (one label per picture): {' | '.join(res)}; registered: counted, class "
            f"picture_label, disposition section 9 (an EN-seen or dots-seen repair, reviewed)"
        )
    # the omission statistic on perfect transcripts
    worst = 0
    for p in pages:
        for lang in ("fa", "en"):
            for rng, legit in ((random.Random(1), False), (_Always(), True)):
                worst = max(
                    worst,
                    score_page_r21(
                        p["reference_" + lang], render_blocks(p["blocks"], lang, rng, legit)
                    )["maxdel_b"],
                )
    lines.append(
        f"C1 omission statistic on perfect transcripts (plain and all variants): longest bridged deletion run "
        f"{worst} (fires at {OMISSION_RUN})"
    )
    return lines


def cmd_c3(out: Path) -> list[str]:
    pages = load_pages()
    ids = [p["page_id"] for p in pages]
    lines = [
        f"OI868-R21 C3 PASSABILITY (one FIXED synthesized pair per case from the 24 + 24 pinned references, "
        f"R-139-13; the whole r2.1 rule; no real output exists on these pages before the read; rapidfuzz "
        f"{RF_VERSION})"
    ]
    cases = [
        (
            "KNOWN-GOOD r21 fa at 0.010 per letter, en at 0.005, every legitimate variant, one fa page reversed",
            0.010,
            {ids[3]: "reversed"},
            None,
        ),
        (
            "KNOWN-GOOD r21 the same with every ZWNJ joined and ASCII comma, semicolon and decimal",
            0.010,
            {ids[3]: "reversed"},
            "orth",
        ),
        (
            "KNOWN-BAD r21 six fa pages letter-reversed as on ocr:fa:01",
            0.010,
            {i: "reversed" for i in ids[0:24:4]},
            None,
        ),
        (
            "KNOWN-BAD r21 three fa pages run away and three reversed",
            0.010,
            {**{i: "runaway_rep" for i in ids[1:24:8]}, **{i: "reversed" for i in ids[5:24:8]}},
            None,
        ),
        ("KNOWN-BAD r21 fa at 0.060 per letter on every page", 0.060, {}, None),
        (
            "KNOWN-BAD r21 six fa pages with half a paragraph silently dropped",
            0.010,
            {i: "bd:0.5:rand" for i in ids[0:24:4]},
            None,
        ),
    ]
    for name, e_fa, modes, post in cases:
        rng = random.Random(int(hashlib.sha256(name.encode()).hexdigest()[:12], 16))
        a, b = [], []
        for p in pages:
            tier_f = 2.0 if p["tier"] == "medium" else 1.0
            for lang in ("fa", "en"):
                mode = modes.get(p["page_id"]) if lang == "fa" else None
                shared: dict = {}
                for dst in (a, b):
                    raw, fin, stop = synth_read21(
                        p,
                        lang,
                        (e_fa if lang == "fa" else 0.005) * tier_f,
                        mode,
                        rng,
                        True,
                        shared,
                        post,
                    )
                    sc = score_page_r21(p["reference_" + lang], raw, fin, stop)
                    sc.update(lang=lang, tier=p["tier"], page=p["page_id"])
                    dst.append(sc)
        v, n = verdict_r21(a, b)
        word = "PASS" if v == OK else "FAIL"
        classes = {}
        for r in a + b:
            if r["lang"] == "fa" and r["bad"]:
                classes[r["bad_class"]] = classes.get(r["bad_class"], 0) + 1
        nums = {k: (round(x, 4) if isinstance(x, float) else x) for k, x in n.items()}
        lines.append(
            f"C3 {name}: whole r2.1 rule {word} ({v}) {json.dumps(nums, sort_keys=True)} fa bad classes "
            f"{json.dumps(classes, sort_keys=True)}"
        )
    return lines


def c1_lines() -> list[str]:
    lines = cmd_c1(Path("."))
    lines.append(f"rapidfuzz {RF_VERSION}; pages-r2.jsonl sha256 {R.PAGES_SHA256}")
    return lines


def c3_lines() -> list[str]:
    lines = cmd_c3(Path("."))
    lines.append(f"rapidfuzz {RF_VERSION}; pages-r2.jsonl sha256 {R.PAGES_SHA256}")
    return lines


# ======================================================================================================================
# Section 8.5: the proof on REAL exemplars (dots' real reads as the base text), pinned (L1)
# ======================================================================================================================
def real_seed(cell: str, model: str, chunk: int) -> int:
    key = f"{R.REAL_PROOF_SEED_PREFIX}{cell}|{model}|{chunk}"
    return int(hashlib.sha256(key.encode()).hexdigest()[:12], 16)


def dots_bases(
    pages: Sequence[Mapping[str, Any]], dots_a: Path, dots_b: Path
) -> tuple[dict[str, str], list[str]]:
    """The base text of every page and language: dots' KEPT text from run A (production's dots path, then
    ``normalize_ocr_markdown`` and the kept-text rules), EXCEPT a page dots read BAD in run A or run B, which takes
    the perfect transcript of its reference (counted and reported: a real dots failure never eats the known-better
    arm's page allowance, so it cannot falsely stop a sound instrument). Returns (bases, replaced keys)."""
    sa, sb = R._scored(dots_a), R._scored(dots_b)
    for side, s, run in (("A", sa, "A"), ("B", sb, "B")):
        if s.get("alias") != R.DOTS_ALIAS or s.get("run") != run or not s.get("complete"):
            raise SystemExit(
                f"REFUSE: --dots-{side.lower()} is not a complete {R.DOTS_ALIAS} run {run}"
            )
        if s.get("pack_r2_sha256") != R.PAGES_SHA256:
            raise SystemExit(f"REFUSE: --dots-{side.lower()} was read on another pack")
    bad = {(r["lang"], r["page"]) for s in (sa, sb) for r in s["records"] if r["bad"]}
    raw_a = R._raw_rows(dots_a)
    bases: dict[str, str] = {}
    replaced: list[str] = []
    for p in pages:
        for lang in ("fa", "en"):
            key = f"{lang}:{p['page_id']}"
            if (lang, p["page_id"]) in bad:
                bases[key] = str(p["reference_" + lang])
                replaced.append(key)
                continue
            raw = str(raw_a[f"route:{lang}:{p['page_id']}"].get("markdown") or "")
            text, _layout_ok, _picture = fip.ocr_text_dots(raw)
            bases[key] = R.kept_text(R.normalize_ocr_markdown(text))[0]
    return bases, replaced


def delete_aligned(base: str, target: str) -> tuple[str, float]:
    """The omission shape on a real base: delete from ``base`` the span ``fuzz.partial_ratio_alignment`` aligns to
    ``target`` (the chosen part of the reference paragraph). Returns (text, alignment score)."""
    if not target or not base:
        return base, 0.0
    al = fuzz.partial_ratio_alignment(target, base)
    if al is None:
        return base, 0.0
    return base[: al.dest_start] + base[al.dest_end :], float(al.score)


def apply_mode(
    raw: str, lang: str, mode: str | None, rng: random.Random, shared: dict | None
) -> tuple[str, str, str | None]:
    """The page-failure modes of ``synth_read`` (ported), applied to an already-noised base text."""
    if mode is None:
        return raw, "stop", None
    if mode == "reversed":
        frac = shared.get("frac") if shared and "frac" in shared else rng.uniform(0.3, 0.7)
        raw2, ch = reverse_words(raw, frac, rng, shared.get("chosen") if shared else None)
        if shared is not None:
            shared.setdefault("frac", frac)
            shared.setdefault("chosen", ch)
        return raw2, "stop", None
    if mode in ("runaway_rep", "runaway_len"):
        q = shared.get("q") if shared and "q" in shared else rng.uniform(0.3, 0.8)
        if shared is not None:
            shared.setdefault("q", q)
        head = raw[: int(len(raw) * q)]
        seg = head[-30:] if len(head) >= 30 else (head or "x")
        loop = (seg + " ") * max(1, 4000 // max(1, len(seg)))
        if mode == "runaway_rep":
            return head + loop, "repetition", "repetition_detected"
        return head + loop, "length", None
    if mode == "near_blank":
        return "۳" if lang == "fa" else "3", "stop", None
    raise ValueError(mode)


def synth_on_base(
    base: str,
    page: Mapping[str, Any],
    lang: str,
    rate: float,
    mode: str | None,
    rng: random.Random,
    shared: dict | None,
) -> tuple[str, str, str | None]:
    """One synthesized read on a REAL base: the omission shape ``bd:<frac>:<first|rand|mid>`` deletes the aligned
    part of the chosen reference paragraph from the base, then character noise; every other mode is character noise
    then the ported page-failure mode. The legitimate-variant renderer is NOT applied (the base carries its own
    formatting)."""
    if mode and mode.startswith("bd:"):
        _, frac_s, which = mode.split(":")
        frac = float(frac_s)
        blocks = page["blocks"]
        paras = [j for j, bb in enumerate(blocks) if bb[0] == "para"]
        raw = base
        if paras:
            if which == "first":
                i = paras[0]
            elif shared is not None and "bd_i" in shared:
                i = shared["bd_i"]
            else:
                i = rng.choice(paras)
                if shared is not None:
                    shared["bd_i"] = i
            para = str(blocks[i][1 if lang == "fa" else 2])
            cut = int(len(para) * frac)
            if which == "mid":
                s = (len(para) - cut) // 2
                target = para[s : s + cut]
            else:
                target = para[:cut]
            raw, _score = delete_aligned(base, target)
        return char_noise(raw, rate, rng), "stop", None
    return apply_mode(char_noise(base, rate, rng), lang, mode, rng, shared)


def run_pair_real(
    pages: Sequence[Mapping[str, Any]],
    bases: Mapping[str, str],
    arm: Mapping[str, Any],
    rng: random.Random,
    model: str,
) -> tuple[list[dict], list[dict]]:
    """One synthesized pair (A, B) on the real bases, the draw order of the sizing cells (``run_pair21``)."""
    reads: dict[str, list[dict]] = {"A": [], "B": []}
    sig = float(arm.get("sigma", R.REAL_PROOF_SIGMA))
    for p in pages:
        tier_f = 2.0 if p["tier"] == "medium" else 1.0
        for lang in ("fa", "en"):
            base_rate = float(arm["e_" + lang]) * tier_f
            mult = math.exp(rng.gauss(0.0, sig) - sig**2 / 2)
            pfail = float(arm["p_" + lang])
            mode_shared = pick_mode(rng) if rng.random() < pfail else None
            shared: dict = {}
            for run in ("A", "B"):
                if model == "shared":
                    mode, sh = mode_shared, shared
                    rate = base_rate * mult
                else:
                    if run == "B":
                        mode = pick_mode(rng) if rng.random() < pfail else None
                    else:
                        mode = mode_shared
                    sh = None
                    rate = base_rate * (
                        mult if run == "A" else math.exp(rng.gauss(0.0, sig) - sig**2 / 2)
                    )
                if arm.get("mode_override") and mode is not None and lang == "fa":
                    mode = str(arm["mode_override"])
                base = bases[f"{lang}:{p['page_id']}"]
                raw, fin, stop = synth_on_base(base, p, lang, rate, mode, rng, sh)
                sc = score_page_r21(str(p["reference_" + lang]), raw, fin, stop)
                sc.update(lang=lang, tier=p["tier"], page=p["page_id"], mode=mode or "none")
                reads[run].append(sc)
    return reads["A"], reads["B"]


def _real_chunk(
    job: tuple[str, str, int, int, dict[str, str]],
) -> tuple[dict[str, int], dict[str, int]]:
    cell, model, idx, n, bases = job
    arm = R.REAL_PROOF_CELLS[cell]
    pages = load_pages()
    rng = random.Random(real_seed(cell, model, idx))
    tally: dict[str, int] = {}
    fails: dict[str, int] = {}
    for _ in range(n):
        a, b = run_pair_real(pages, bases, arm, rng, model)
        v, nn = verdict_r21(a, b)
        tally[v] = tally.get(v, 0) + 1
        for f in nn.get("failing", []):
            fails[f] = fails.get(f, 0) + 1
    return tally, fails


def run_real_cell(
    cell: str, model: str, bases: Mapping[str, str], trials: int, workers: int = MAX_WORKERS
) -> dict[str, Any]:
    """One pinned cell: ``trials`` pairs in chunks of 250, seeded per chunk, merged in chunk order (deterministic)."""
    if workers < 1 or workers > MAX_WORKERS:
        raise SystemExit(
            f"REFUSE: workers {workers}; the pool is 1..{MAX_WORKERS} (heavy-compute rule)"
        )
    jobs: list[tuple[str, str, int, int, dict[str, str]]] = []
    left, i = trials, 0
    while left > 0:
        n = min(R.REAL_PROOF_CHUNK, left)
        jobs.append((cell, model, i, n, dict(bases)))
        left -= n
        i += 1
    tally: dict[str, int] = {}
    fails: dict[str, int] = {}
    if workers == 1:
        results = [_real_chunk(j) for j in jobs]
    else:
        with Pool(workers) as pool:
            results = list(pool.imap(_real_chunk, jobs))  # imap keeps chunk order
    for t, f in results:
        for k, v in t.items():
            tally[k] = tally.get(k, 0) + v
        for k, v in f.items():
            fails[k] = fails.get(k, 0) + v
    want = str(R.REAL_PROOF_CELLS[cell]["want"])
    k = tally.get(want, 0)
    lo = lo95(k, trials)
    return {
        "cell": cell,
        "model": model,
        "want": want,
        "pairs": trials,
        "k": k,
        "p": k / trials if trials else 0.0,
        "lo95": lo,
        "pass": lo >= R.REAL_PROOF_MIN_LO95,
        "tally": dict(sorted(tally.items())),
        "failing_clause_counts": dict(sorted(fails.items())),
    }


def check_dots_twin(path: Path, dots_a: Path, dots_b: Path) -> dict[str, Any]:
    twin = R._load_json(path, "--dots-twin")
    if twin.get("alias") != R.DOTS_ALIAS or twin.get("prereg") != R.PREREG_ID:
        raise SystemExit(f"REFUSE: {path} is not a {R.DOTS_ALIAS} twin record of {R.PREREG_ID}")
    R.refuse_unpooled_dots_twin(twin, path)
    floor = twin.get("picture_floor") or {}
    if not floor.get("met"):
        raise SystemExit(
            f"STOP-OWNER: the Picture floor is not met ({floor.get('fa_flagged_both')} of {R.N_PAGES}; floor "
            f"{R.PICTURE_FLOOR}): the pack does not represent the route; to the OWNER as a finding (L2, D-1705)"
        )
    if twin.get("verdict") != OK:
        raise SystemExit(
            f"REFUSE: the dots pair reads {twin.get('verdict')}, not {OK} (section 9 step 2)"
        )
    runs = twin.get("runs") or {}
    if runs.get("A") != str(dots_a.resolve()) or runs.get("B") != str(dots_b.resolve()):
        raise SystemExit(f"REFUSE: {path} pooled other run dirs than --dots-a / --dots-b")
    return twin


def cmd_real_proof(args: argparse.Namespace) -> int:
    dots_a, dots_b, tpath = Path(args.dots_a), Path(args.dots_b), Path(args.dots_twin).resolve()
    check_dots_twin(tpath, dots_a, dots_b)
    pages = load_pages()
    bases, replaced = dots_bases(pages, dots_a, dots_b)
    base_sha = hashlib.sha256(
        json.dumps(bases, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    smoke = int(args.smoke or 0)
    name = "real-proof-SMOKE" if smoke else "real-proof"
    if not smoke and (out / f"{name}.json").exists():
        raise SystemExit(
            f"REFUSE: {out / (name + '.json')} exists: section 8.5 runs once, at its pinned counts; a miss is never "
            "re-run with more draws (L1)"
        )
    cells: list[dict[str, Any]] = []
    for cell in R.REAL_PROOF_CELLS:
        for model, pairs in R.REAL_PROOF_PAIRS.items():
            row = run_real_cell(cell, model, bases, smoke or pairs, int(args.workers))
            cells.append(row)
            print(
                f"REAL-CELL {cell} model={model}: P({row['want']}) = {row['p']:.4f} lo95={row['lo95']:.4f} "
                f"pairs={row['pairs']} pass={row['pass']}{' [SMOKE: never a reading]' if smoke else ''}",
                flush=True,
            )
    all_pass = all(c["pass"] for c in cells) and not smoke
    rec = {
        "prereg": R.PREREG_ID,
        "section": "8.5",
        "smoke": bool(smoke),
        "dots_twin": str(tpath),
        "dots_twin_sha256": R._sha_bytes(tpath),
        "base_sha256": base_sha,
        "bases_replaced_by_reference": replaced,
        "pins": {
            "pairs": R.REAL_PROOF_PAIRS,
            "seed_prefix": R.REAL_PROOF_SEED_PREFIX,
            "chunk": R.REAL_PROOF_CHUNK,
            "sigma": R.REAL_PROOF_SIGMA,
            "min_lo95": R.REAL_PROOF_MIN_LO95,
        },
        "cells": cells,
        "all_pass": all_pass,
        "rapidfuzz": RF_VERSION,
        "pack_r2_sha256": R.PAGES_SHA256,
        "written_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (out / f"{name}.json").write_text(
        json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    worst = min(cells, key=lambda c: c["lo95"])
    print(
        f"REAL-PROOF {'SMOKE (never a reading)' if smoke else ('PASS' if all_pass else 'FAIL -> section 8.6')}: "
        f"lowest lo95 {worst['lo95']:.4f} ({worst['cell']} {worst['model']}); bases replaced by reference "
        f"{len(replaced)}",
        flush=True,
    )
    return 0 if (all_pass or smoke) else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="fa_ocr_route_proof", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("c1", "c3"):
        s = sub.add_parser(name)
        s.add_argument("--out", required=True)
    rp = sub.add_parser(
        "real-proof", help="PREREG section 8.5 at its pinned counts (no draw-count flag)"
    )
    rp.add_argument("--dots-a", required=True)
    rp.add_argument("--dots-b", required=True)
    rp.add_argument("--dots-twin", required=True)
    rp.add_argument("--out", required=True)
    rp.add_argument("--workers", type=int, default=MAX_WORKERS)
    rp.add_argument(
        "--smoke", type=int, default=0, help="rehearsal only: N pairs per cell, never a reading"
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "real-proof":
        return cmd_real_proof(args)
    lines = c1_lines() if args.cmd == "c1" else c3_lines()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fname = "c1-irrelevance-r21.out" if args.cmd == "c1" else "c3-synthesized-r21.out"
    (out / fname).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
