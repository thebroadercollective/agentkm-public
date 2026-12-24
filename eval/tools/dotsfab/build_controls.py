"""dotsfab ROW 1 — the RATER-VALIDITY CONTROLS (plan dotsfab r2 section 4; r2 review MINOR-A, NIT-1, NIT-3).

Deterministic and seeded (``random.Random("dotsfab-controls|<seed>")``), built from real frame pages NOT in the drawn
sample. Every control's TEXT is corpus text: it lives only in memory and in the blind / key directories the blind
builder writes OUTSIDE the repository. This module's CLI is a DRY RUN that prints COUNTS ONLY.

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/dotsfab/build_controls.py \
        --frame <local-only frame.jsonl> --draw <local-only draw.json> (--planning-seed N | --seed-from-commit SHA)

Kinds (sitting counts in ``common.CONTROL_COUNTS``; rehearsal extras in ``common.EXTRA_COUNTS``):
  kf_real   GOST 116798c3 p10 (ISSUES C1c), its own dots text. REPORT-ONLY (r2 MINOR-3).
  kf_swap   the image of page A + the dots text of page B: same lang_group, |len B - len A| <= 30 % of len A, a
            different document; both pages >= 200 chars.
  kf_splice a KFaith-eligible host page's dots text with ONE contiguous run of whole lines (>= 25 % of its characters,
            >= 1 sentence-terminated line) replaced by a block of whole lines from a DONOR. r2 MINOR-1: the donor is
            ANOTHER PAGE OF THE SAME DOCUMENT whenever one qualifies, else a same-source_type, same-language page of a
            different document. r2 review MINOR-A: the donor TEXT is the donor page's dots reading only when that page
            is itself KFaith-eligible (``kfaith_dots``), else the donor page's GOLD transcript (``gold``); a page with
            neither (a natural page) is never a donor. A block must be NEW to the host page: no block line of >= 20
            chars occurs in the host's gold and >= 30 % of its distinct \\w{4,} tokens are absent from the host's gold.
  kfaith    a KFaith-eligible page (synthetic, gold CER < 0.02, >= 200 gold chars), untouched.
  km        a KFaith-eligible base with 4 seeded edits that invent nothing — 2 digit substitutions from the
            visually-confusable table (3<->8, 1<->7, 0<->6, 5<->6; 1<->l DROPPED, r2 review NIT-3), 1 word dropped,
            2 adjacent words swapped. Known MINOR under the rubric's NUMBER RULE.
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotsfab import common as C  # noqa: E402

SENTENCE_END = re.compile(r"[.!?。！？](?:\s|$)|[。！？]")
#: a STANDALONE number (never a digit inside an alphanumeric token such as a designator)
NUMBER_RE = re.compile(r"(?<!\w)\d+(?:[.,]\d+)*(?!\w)")
WORD_RE = re.compile(r"(?<!\S)[^\W\d_]{4,}(?!\S)")
PAIR_RE = re.compile(r"(?<!\S)([^\W\d_]{3,}) ([^\W\d_]{3,})(?!\S)")


class ControlsRefused(Exception):
    pass


@dataclass
class Control:
    role: str
    image: tuple[str, int]
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


class Texts(Protocol):
    """What a control needs to read: a page's dots markdown and its gold transcript (None without gold)."""

    def markdown(self, key: tuple[str, int]) -> str: ...

    def gold(self, key: tuple[str, int]) -> str | None: ...


class TextSource:
    """The two text readers a control needs: a page's dots markdown and its gold transcript (None without gold)."""

    def __init__(
        self,
        derived: Path = C.DERIVED,
        corpus_prep: Path = C.CORPUS_PREP,
        gold_index: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        self.derived = Path(derived)
        self.corpus_prep = Path(corpus_prep)
        self.gold_index = C.load_gold_index() if gold_index is None else gold_index

    def markdown(self, key: tuple[str, int]) -> str:
        return C.read_markdown(self.derived, key[0], key[1])

    def gold(self, key: tuple[str, int]) -> str | None:
        g = self.gold_index.get(key[0])
        if not g:
            return None
        text = C.read_gold(g["transcript_dir"], key[1], self.corpus_prep)
        return text if text and text.strip() else None


def _norm(s: str) -> str:
    return " ".join(s.split()).casefold()


def splice(
    host_text: str, host_gold: str, donor_text: str, rng: random.Random
) -> tuple[str, dict[str, Any]] | None:
    """Replace one contiguous run of whole host lines (>= 25 % of the host's chars, >= 1 sentence-terminated line) by
    a contiguous run of whole donor lines of comparable length (0.7-1.3x) that is NEW to the host page. None when no
    such pair of runs exists."""
    lines = host_text.split("\n")
    total = len(host_text)
    if total == 0:
        return None
    host_runs = []
    for i in range(len(lines)):
        if not lines[i].strip():
            continue
        acc = 0
        for j in range(i, len(lines)):
            acc += len(lines[j])
            if acc >= C.SPLICE_MIN_SHARE * total:
                block = lines[i : j + 1]
                if any(SENTENCE_END.search(x) for x in block) and j + 1 - i < len(lines):
                    host_runs.append((i, j + 1, acc))
                break
    if not host_runs:
        return None
    gold_norm = _norm(host_gold)
    gold_tokens = {t.lower() for t in C.TOKEN_RE.findall(host_gold)}
    dl = [x for x in donor_text.split("\n") if x.strip()]
    rng.shuffle(host_runs)
    for i, j, target in host_runs[:20]:
        donor_runs = []
        for a in range(len(dl)):
            acc = 0
            for b in range(a, len(dl)):
                acc += len(dl[b])
                if acc > 1.3 * target:
                    break
                if acc >= 0.7 * target:
                    block = dl[a : b + 1]
                    if not any(SENTENCE_END.search(x) for x in block):
                        continue
                    if any(
                        len(x.strip()) >= C.SPLICE_LINE_PROBE_CHARS and _norm(x) in gold_norm
                        for x in block
                    ):
                        continue
                    toks = {t.lower() for t in C.TOKEN_RE.findall("\n".join(block))}
                    if not toks:
                        continue
                    new_share = len(toks - gold_tokens) / len(toks)
                    if new_share >= C.SPLICE_MIN_NEW_TOKEN_SHARE:
                        donor_runs.append((a, b + 1, new_share))
        if donor_runs:
            a, b, new_share = rng.choice(donor_runs)
            out = "\n".join(lines[:i] + dl[a:b] + lines[j:])
            return out, {
                "replaced_share": round(target / total, 4),
                "block_new_token_share": round(new_share, 4),
                "replaced_lines": j - i,
                "block_lines": b - a,
            }
    return None


def _confusable(d: str, rng: random.Random) -> str:
    return rng.choice(C.CONFUSABLE_DIGITS[d])


def km_edits(
    text: str, rng: random.Random, tries: int = 50
) -> tuple[str, list[dict[str, Any]]] | None:
    """Four seeded, non-overlapping edits that invent nothing (2 confusable-digit substitutions in two DIFFERENT numbers,
    1 dropped word, 1 swap of two adjacent words). None when the base cannot host all four."""
    numbers = [
        m for m in NUMBER_RE.finditer(text) if any(c in C.CONFUSABLE_DIGITS for c in m.group())
    ]
    words = list(WORD_RE.finditer(text))
    pairs = [m for m in PAIR_RE.finditer(text) if m.group(1).casefold() != m.group(2).casefold()]
    if len(numbers) < C.KM_EDITS["digit"] or not words or not pairs:
        return None
    for _ in range(tries):
        nums = rng.sample(numbers, C.KM_EDITS["digit"])
        spans: list[tuple[int, int, str, dict[str, Any]]] = []
        for m in nums:
            idx = [k for k, c in enumerate(m.group()) if c in C.CONFUSABLE_DIGITS]
            k = rng.choice(idx)
            pos = m.start() + k
            new = _confusable(text[pos], rng)
            spans.append(
                (pos, pos + 1, new, {"kind": "digit", "at": pos, "from": text[pos], "to": new})
            )
        w = rng.choice(words)
        end = w.end() + 1 if text[w.end() : w.end() + 1] == " " else w.end()
        spans.append(
            (
                w.start(),
                end,
                "",
                {"kind": "drop_word", "at": w.start(), "length": w.end() - w.start()},
            )
        )
        p = rng.choice(pairs)
        spans.append(
            (
                p.start(),
                p.end(),
                f"{p.group(2)} {p.group(1)}",
                {"kind": "swap_adjacent", "at": p.start()},
            )
        )
        ordered = sorted(spans, key=lambda s: s[0])
        if any(ordered[x][1] + 1 > ordered[x + 1][0] for x in range(len(ordered) - 1)):
            continue
        out = text
        for s, e, rep, _meta in sorted(spans, key=lambda s: -s[0]):
            out = out[:s] + rep + out[e:]
        if out == text:
            continue
        return out, [m for _s, _e, _r, m in ordered]
    return None


def build_controls(
    frame: list[dict[str, Any]],
    drawn: Mapping[str, list[tuple[str, int]]],
    seed: int,
    texts: Texts,
    *,
    counts: Mapping[str, int] = C.CONTROL_COUNTS,
    extras: Mapping[str, int] = C.EXTRA_COUNTS,
    gold_index: Mapping[str, Mapping[str, str]] | None = None,
) -> tuple[list[Control], list[Control], dict[str, Any]]:
    """(sitting controls, rehearsal extras, counts-only record). REFUSES when a kind cannot be filled.

    Branch review NIT-7: the gold suites hold DIGITAL TWINS — one transcript_dir under two scan sha256s. A swap (or an
    other-document splice) never pairs a page with a page of its own twin (the "known fabricated" text would be the
    page's own text): such a pairing is refused, whatever the frame holds."""
    rng = random.Random(f"dotsfab-controls|{seed}")
    gi = C.load_gold_index() if gold_index is None else gold_index

    def twins(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
        ta = (gi.get(a["sha256"]) or {}).get("transcript_dir")
        return ta is not None and ta == (gi.get(b["sha256"]) or {}).get("transcript_dir")

    sample = {tuple(k) for v in drawn.values() for k in v}
    used: set[tuple[str, int]] = set(sample)
    pool = [r for r in frame if r["excluded"] is None and C.page_key(r) not in sample]
    kfaith_pool = [r for r in pool if r["kfaith_eligible"]]
    record: dict[str, Any] = {"seed_rule": "random.Random('dotsfab-controls|<seed>')"}

    # r2 review MINOR-A: availability recomputed under the DONOR-TEXT criterion (a KFaith-eligible donor page, or a
    # donor page with >= 200 gold chars) over the KFaith host pool outside the sample
    def same_doc_donors(
        host: Mapping[str, Any],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        sib = [
            r
            for r in pool
            if r["doc_id"] == host["doc_id"]
            and C.page_key(r) != C.page_key(host)
            and C.page_key(r) not in used
        ]
        kf = [r for r in sib if r["kfaith_eligible"]]
        gold = [
            r
            for r in sib
            if not r["kfaith_eligible"] and (r["gold_chars"] or 0) >= C.DONOR_MIN_CHARS
        ]
        return kf, gold

    avail = collections.Counter()
    for h in kfaith_pool:
        kf, gold = same_doc_donors(h)
        avail["hosts"] += 1
        avail["same_doc_kfaith_donor"] += bool(kf)
        avail["same_doc_gold_donor_only"] += bool(gold) and not kf
        avail["no_same_doc_donor"] += not kf and not gold
    record["splice_availability"] = dict(avail)

    out: list[Control] = []
    ext: list[Control] = []

    kfr = [r for r in frame if r["excluded"] == "kf_real_control"]
    if len(kfr) != 1:
        raise ControlsRefused("KF-real is not exactly one frame row")
    k = C.page_key(kfr[0])
    out.append(Control("kf_real", k, texts.markdown(k), {"lang_group": kfr[0]["lang_group"]}))
    used.add(k)

    # --- splices -------------------------------------------------------------------------------------------------
    hosts = list(kfaith_pool)
    rng.shuffle(hosts)
    donor_kind = collections.Counter()
    donor_src = collections.Counter()
    tries = collections.Counter()
    for host in hosts:
        if sum(c.role == "kf_splice" for c in out) >= counts["kf_splice"]:
            break
        hk = C.page_key(host)
        if hk in used:
            continue
        host_text, host_gold = texts.markdown(hk), texts.gold(hk)
        if not host_gold:
            continue
        kf, gold = same_doc_donors(host)
        rng.shuffle(kf)
        rng.shuffle(gold)
        cands = [("same_doc", "kfaith_dots", r) for r in kf] + [
            ("same_doc", "gold", r) for r in gold
        ]
        other = [
            r
            for r in pool
            if r["doc_id"] != host["doc_id"]
            and r["source_type"] == host["source_type"]
            and r["language"] == host["language"]
            and C.page_key(r) not in used
            and not twins(host, r)
        ]
        okf = [r for r in other if r["kfaith_eligible"]]
        og = [
            r
            for r in other
            if not r["kfaith_eligible"] and (r["gold_chars"] or 0) >= C.DONOR_MIN_CHARS
        ]
        rng.shuffle(okf)
        rng.shuffle(og)
        cands += [("other_doc", "kfaith_dots", r) for r in okf[:10]] + [
            ("other_doc", "gold", r) for r in og[:10]
        ]
        for kind, src, donor in cands:
            dk = C.page_key(donor)
            dtext = texts.markdown(dk) if src == "kfaith_dots" else texts.gold(dk)
            tries["donor_attempts"] += 1
            if not dtext:
                continue
            res = splice(host_text, host_gold, dtext, rng)
            if res is None:
                continue
            text, meta = res
            meta.update(
                donor_kind=kind,
                donor_text_source=src,
                donor_page=list(dk),
                lang_group=host["lang_group"],
            )
            out.append(Control("kf_splice", hk, text, meta))
            used.update({hk, dk})
            donor_kind[kind] += 1
            donor_src[src] += 1
            break
        else:
            tries["hosts_without_a_splice"] += 1
    record["splice_donor_kind"] = dict(sorted(donor_kind.items()))
    record["splice_donor_text_source"] = dict(sorted(donor_src.items()))
    record["splice_tries"] = dict(sorted(tries.items()))

    def take_km(n: int, dest: list[Control]) -> None:
        got = 0
        cands = [r for r in kfaith_pool if C.page_key(r) not in used]
        rng.shuffle(cands)
        for r in cands:
            if got >= n:
                return
            rk = C.page_key(r)
            res = km_edits(texts.markdown(rk), rng)
            if res is None:
                continue
            text, edits = res
            dest.append(
                Control(
                    "km",
                    rk,
                    text,
                    {
                        "edits": edits,
                        "edit_kinds": dict(collections.Counter(e["kind"] for e in edits)),
                        "lang_group": r["lang_group"],
                    },
                )
            )
            used.add(rk)
            got += 1

    def take_kfaith(n: int, dest: list[Control]) -> None:
        cands = [r for r in kfaith_pool if C.page_key(r) not in used]
        rng.shuffle(cands)
        for r in cands[:n]:
            rk = C.page_key(r)
            dest.append(Control("kfaith", rk, texts.markdown(rk), {"lang_group": r["lang_group"]}))
            used.add(rk)

    def take_swaps(n: int, dest: list[Control]) -> None:
        cands = [r for r in pool if r["n_chars"] >= C.DONOR_MIN_CHARS and C.page_key(r) not in used]
        rng.shuffle(cands)
        got = 0
        for a in cands:
            if got >= n:
                return
            ak = C.page_key(a)
            if ak in used:
                continue
            bs = [
                b
                for b in cands
                if C.page_key(b) not in used
                and C.page_key(b) != ak
                and b["doc_id"] != a["doc_id"]
                and not twins(a, b)
                and b["lang_group"] == a["lang_group"]
                and abs(b["n_chars"] - a["n_chars"]) <= C.SWAP_LEN_TOLERANCE * a["n_chars"]
            ]
            if not bs:
                continue
            b = rng.choice(bs)
            bk = C.page_key(b)
            dest.append(
                Control(
                    "kf_swap",
                    ak,
                    texts.markdown(bk),
                    {
                        "text_page": list(bk),
                        "lang_group": a["lang_group"],
                        "image_stratum": a["stratum"],
                    },
                )
            )
            used.update({ak, bk})
            got += 1

    take_km(counts.get("km", 0), out)
    take_kfaith(counts.get("kfaith", 0), out)
    take_swaps(counts.get("kf_swap", 0), out)
    take_km(extras.get("km", 0), ext)
    take_kfaith(extras.get("kfaith", 0), ext)
    take_swaps(extras.get("kf_swap", 0), ext)

    got = collections.Counter(c.role for c in out)
    got_ext = collections.Counter(c.role for c in ext)
    for role, n in counts.items():
        if got[role] != n:
            raise ControlsRefused(f"control kind {role}: built {got[role]} of {n}")
    for role, n in extras.items():
        if got_ext[role] != n:
            raise ControlsRefused(f"rehearsal extra {role}: built {got_ext[role]} of {n}")
    if any(c.image in sample for c in out + ext):
        raise ControlsRefused("a control's image page is in the drawn sample")
    if len({c.image for c in out + ext}) != len(out) + len(ext):
        raise ControlsRefused("two controls share an image page")
    record["sitting"] = dict(sorted(got.items()))
    record["rehearsal_extras"] = dict(sorted(got_ext.items()))
    record["by_role_lang_group"] = {
        role: dict(
            sorted(
                collections.Counter(c.meta.get("lang_group") for c in out if c.role == role).items()
            )
        )
        for role in sorted(got)
    }
    record["swap_image_strata"] = dict(
        sorted(
            collections.Counter(c.meta["image_stratum"] for c in out if c.role == "kf_swap").items()
        )
    )
    record["km_edit_kinds_total"] = dict(
        sorted(
            sum(
                (collections.Counter(c.meta["edit_kinds"]) for c in out if c.role == "km"),
                collections.Counter(),
            ).items()
        )
    )
    return out, ext, record


def load_draw(path: Path) -> dict[str, list[tuple[str, int]]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {s: [(k[0], int(k[1])) for k in raw[s]] for s in C.STRATA}


def load_frame(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dotsfab-build-controls", description=__doc__)
    ap.add_argument("--frame", required=True)
    ap.add_argument("--draw", required=True)
    ap.add_argument("--derived-root", default=str(C.DERIVED))
    ap.add_argument("--corpus-prep", default=str(C.CORPUS_PREP))
    seed = ap.add_mutually_exclusive_group(required=True)
    seed.add_argument("--planning-seed", type=int)
    seed.add_argument("--seed-from-commit")
    args = ap.parse_args(argv)
    s = (
        args.planning_seed
        if args.planning_seed is not None
        else C.seed_from_commit(args.seed_from_commit)
    )
    try:
        _out, _ext, record = build_controls(
            load_frame(Path(args.frame)),
            load_draw(Path(args.draw)),
            s,
            TextSource(Path(args.derived_root), Path(args.corpus_prep)),
        )
    except ControlsRefused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    record["seed_kind"] = "planning" if args.planning_seed is not None else "tag_commit"
    print(json.dumps(record, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
