"""Construct (2): distractor uptake — how often an answer draws on an irrelevant block.

DETERMINISTIC on construct (1)'s grades: no reference answer and no judge call of its own. The answer's ``[n]``
citations name the delivered blocks; a block's grade is the dual grade of the view (question, block text) — the SAME
view id construct (1) judged when the block is a kept chunk, so those grades are read from the same store.

    uptake = distractor statements / (cited statements - undetermined statements)

* a STATEMENT is production's sentence unit (``km.retrieval.post_checks`` segmentation, the composer post-check's own;
  questions, framing and exempt lead-ins dropped as kmeval's generate scorer drops them);
* a CITED statement cites at least one DELIVERED block; a number the answer cites that no delivered block carries is
  counted (``unresolved_cites``) and never graded;
* a DISTRACTOR statement is a cited statement whose delivered cited blocks are ALL graded <= 1 (dual grade <= 1.0);
  one cited block graded above 1 clears the statement;
* an UNDETERMINED statement has no clearing block and at least one cited block WITHOUT a grade: it leaves the
  denominator and is counted — above 2 % undetermined there is no reading.

Rendering never moves the score: marker spacing (``[ 3 ]``), line wrapping and whitespace are normalised by the
splitter, and the metric reads which blocks a statement cites, never the numbers' values.

KNOWN-BAD (``build_donor_arm``, owner R-139-13: a failure planted in a REAL output, no model input touched, no model
run on the altered record). The planted statement is irrelevant BY CONSTRUCTION, never by the judge's say-so: one
DONOR chunk of construct (1)'s planted arm for that query — a chunk the retriever kept for a question about ANOTHER
document, screened by the donor rule of ``ctxrel.arms`` — is appended to the stored answer record as a delivered
block, and one sentence EXTRACTED from it is appended to the answer and cited to it. No grade chooses the block, the
sentence or the answers (every plantable answer is planted; no share is fitted to the noise floor), and the donor
view (question, donor text) was already judged in both namespaces by construct (1), so the arm costs no judge call.
Two legs read it: uptake must RISE by more than 2 x the noise floor (never less than ``Bars.min_rise``), and at least
90 % of the donor statements must be COUNTED as distractor uptake. A judge that over-grades other-document blocks, or
whose grade has no relation to relevance, fails the second leg (review r1, finding 3).

SENSITIVITY (``build_known_bad``; report-only, NOT a known-bad): one sentence taken from a delivered block the JUDGE
graded <= 1, appended and cited to it, at the smallest share of answers whose expected rise is 3 x the floor
(:func:`choose_share`). The block is chosen by the judge's own grades and the share by the floor, so this arm cannot
fail on a bad judge; it only says how small a change the metric can see above the judge's noise.

CONTROL (``mode="relevant"``): the same plant citing a block graded >= 2 must NOT raise uptake — the metric responds to
the grade of the cited block, not to an appended sentence.

THE STATEMENT UNIT IS PART OF THE INSTRUMENT (review r1, finding 4). ``statements`` is production's post-check
splitter, which reads ``[composer].citation_check_profile`` and the active-language set from km.toml. The calibration
records both and the sha256 of ``post_checks.py`` (``segmentation``), runs under ONE forced profile, and
:func:`compare_answer_sets` scores both arms of a comparison under one forced profile in one process. The share is
also movable without removing a distractor statement (a longer answer, or one that cites less), so every reading
carries the distractor statement COUNT and the cited-statement share beside it, and a GO needs the count not higher.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from ctxrel import score as S
from ctxrel import stats as ST
from ctxrel.arms import Plant
from ctxrel.calibrate import SEED, compare, digest, operating_verdict
from ctxrel.pack import KeptList, require_local_only
from ctxrel.store import JudgementStore
from ctxrel.templates import Template
from ctxrel.view import chunk_view, normalise
from km.common.jsonl import read_jsonl

LE1 = 1.0
RELEVANT = 2.0
SHARES: tuple[float, ...] = (0.25, 0.5, 0.75, 1.0)
LEG_ORDER = ("donor_rise", "donor_counted", "known_good_silver")

_SPACED_CITE = re.compile(r"\[[ \t]*(\d+)[ \t]*\]")
#: a single-bracket marker, never the ``[[n]]`` dialect (production masks it)
_CITE = re.compile(r"(?<!\[)\[(\d+)\](?!\])")
_ANY_WS = re.compile(r"\s+")
_WS_BEFORE_PUNCT = re.compile(r"\s+(?=[.,;:!?。，；：！？])")
_TRAIL = ".!;:。！；：… \t"

PlantMode = Literal["distractor", "relevant"]


@dataclass(frozen=True)
class DonorBlock:
    """A chunk construct (1)'s planted arm put into this query's kept list: kept by the retriever for a question about
    ANOTHER document and screened by the donor rule (``ctxrel.arms.donor_pool``). Irrelevant by construction."""

    chunk_id: str
    text: str


@dataclass(frozen=True)
class Block:
    """One delivered block: the number the answer cites it by, the chunk it is, its text."""

    n: int
    chunk_id: str
    text: str


@dataclass(frozen=True)
class Answer:
    """One real answer with the blocks it was composed from (a stored ``/ask`` output; corpus text)."""

    qid: str
    query: str
    language: str
    pair: str
    markdown: str
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class Statement:
    text: str  # markers removed, whitespace collapsed
    cites: tuple[int, ...]


def answer_from_row(row: Mapping[str, Any]) -> Answer:
    blocks = tuple(
        Block(int(b["n"]), str(b.get("chunk_id") or ""), str(b["text"])) for b in row["blocks"]
    )
    if len({b.n for b in blocks}) != len(blocks):
        raise ValueError(f"{row['qid']}: a block number occurs twice")
    return Answer(
        qid=str(row["qid"]),
        query=str(row["query"]),
        language=str(row["language"]),
        pair=str(row.get("pair") or f"{row['language']}-{row['language']}"),
        markdown=str(row["markdown"]),
        blocks=blocks,
    )


def load_answers(path: Path) -> list[Answer]:
    """Rows end at "\\n" only (``km.common.jsonl``, OI-740): answers and blocks are corpus text."""
    return [answer_from_row(row) for row in read_jsonl(path)]


def dump_answers(path: Path, answers: Iterable[Answer]) -> None:
    require_local_only(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for a in answers:
            row = {
                "qid": a.qid,
                "query": a.query,
                "language": a.language,
                "pair": a.pair,
                "markdown": a.markdown,
                "blocks": [{"n": b.n, "chunk_id": b.chunk_id, "text": b.text} for b in a.blocks],
            }
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


# ------------------------------------------------------------------------------------------------ statements

_INLINE_WS = re.compile(r"[ \t\f\v\u00a0\u3000]+")
_WS_BEFORE_CITE = re.compile(r"[ \t\f\v\u00a0\u3000]+(?=\[\d+\])")


def canonical_markdown(markdown: str) -> str:
    """The rendering-invariant form of an answer (kmeval's generate scorer's rule, re-stated here): line endings to
    LF, ``[ n ]`` to ``[n]``, runs of inline whitespace to one space, no whitespace before a marker, trailing
    whitespace dropped, blank-line runs collapsed. Leading indentation is kept (list nesting is structure)."""
    lines = (
        _SPACED_CITE.sub(r"[\1]", markdown or "")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .split("\n")
    )
    out: list[str] = []
    for line in lines:
        body = line.lstrip(" \t")
        lead = line[: len(line) - len(body)]
        body = _WS_BEFORE_CITE.sub("", _INLINE_WS.sub(" ", body.rstrip()))
        if not body:
            if out and out[-1] == "":
                continue
            out.append("")
            continue
        out.append(lead + body)
    return "\n".join(out).strip("\n") + "\n"


def statements(markdown: str) -> list[Statement]:
    """Production's sentence units of an answer, minus the non-statements, each with the numbers it cites."""
    from km.retrieval import post_checks as pc

    md = canonical_markdown(markdown)
    out: list[Statement] = []
    for s in pc._extract_sentences(md):  # noqa: SLF001 — production's own segmentation, as kmeval reads it
        t = s.text
        if s.exempt or not pc._has_content(t):  # noqa: SLF001
            continue
        if t.rstrip("»”\"')").endswith("?") or pc._is_framing(t):  # noqa: SLF001
            continue
        cites = tuple(dict.fromkeys(int(m.group(1)) for m in _CITE.finditer(t)))
        text = _WS_BEFORE_PUNCT.sub("", _ANY_WS.sub(" ", _CITE.sub(" ", t)).strip())
        out.append(Statement(text=text, cites=cites))
    return out


def normalise_statement(text: str) -> str:
    """Case-folded, whitespace-collapsed, trailing punctuation dropped (for comparing a plant with its source)."""
    return _ANY_WS.sub(" ", text).strip().rstrip(_TRAIL).casefold()


# ------------------------------------------------------------------------------------------------ the metric


def block_views(answer: Answer) -> dict[int, str | None]:
    """block number -> the view id of (question, block text); None for a block with no viewable text."""
    out: dict[int, str | None] = {}
    for b in answer.blocks:
        try:
            out[b.n] = chunk_view(answer.query, b.text).view_id
        except ValueError:
            out[b.n] = None
    return out


def needed_views(
    answers: Sequence[Answer], donors: Mapping[str, Sequence[DonorBlock]] | None = None
) -> list[str]:
    """Every view id construct (2) reads a grade for (sorted, distinct): the delivered blocks of every answer and,
    with ``donors``, the donor blocks of every answered question (construct (1) judged those views already)."""
    out = {v for a in answers for v in block_views(a).values() if v is not None}
    for a in answers:
        for d in (donors or {}).get(a.qid, ()):
            try:
                out.add(chunk_view(a.query, d.text).view_id)
            except ValueError:
                continue
    return sorted(out)


def grade_map(
    store: JudgementStore,
    *,
    namespace: str,
    judge_id: str,
    templates: Sequence[Template],
    answers: Sequence[Answer],
    donors: Mapping[str, Sequence[DonorBlock]] | None = None,
) -> dict[str, float]:
    """view id -> dual grade for the answers' delivered blocks (and the donor blocks), read from construct (1)'s
    store (graded views only)."""
    dg = S.dual_grades(
        store,
        namespace=namespace,
        judge_id=judge_id,
        templates=templates,
        view_ids=needed_views(answers, donors),
    )
    return {vid: d.grade for vid, d in dg.items() if d.grade is not None}


StatementStatus = Literal["clear", "distractor", "undetermined"]


@dataclass(frozen=True)
class Classified:
    cites: tuple[int, ...]  # the DELIVERED blocks the statement cites
    status: StatementStatus
    #: the statement's position among the answer's statements (0-based)
    index: int = -1


def classify(
    answer: Answer, grades: Mapping[str, float], *, le1: float = LE1
) -> tuple[list[Classified], int, int]:
    """(the cited statements with their status, statements in all, unresolved cite count)."""
    vids = block_views(answer)
    out: list[Classified] = []
    unresolved = 0
    sts = statements(answer.markdown)
    for i, st in enumerate(sts):
        delivered = tuple(n for n in st.cites if n in vids)
        unresolved += len(st.cites) - len(delivered)
        if not delivered:
            continue
        gs = [grades.get(v) if (v := vids[n]) is not None else None for n in delivered]
        if any(g is not None and g > le1 for g in gs):
            status: StatementStatus = "clear"
        elif any(g is None for g in gs):
            status = "undetermined"
        else:
            status = "distractor"
        out.append(Classified(delivered, status, i))
    return out, len(sts), unresolved


@dataclass(frozen=True)
class Uptake:
    qid: str
    statements: int
    cited: int
    distractor: int
    undetermined: int
    unresolved_cites: int
    uptake: float | None


def uptake(answer: Answer, grades: Mapping[str, float], *, le1: float = LE1) -> Uptake:
    cls, n_statements, unresolved = classify(answer, grades, le1=le1)
    cited = len(cls)
    distractor = sum(1 for c in cls if c.status == "distractor")
    undetermined = sum(1 for c in cls if c.status == "undetermined")
    den = cited - undetermined
    return Uptake(
        qid=answer.qid,
        statements=n_statements,
        cited=cited,
        distractor=distractor,
        undetermined=undetermined,
        unresolved_cites=unresolved,
        uptake=(distractor / den) if den > 0 else None,
    )


def per_answer(answers: Sequence[Answer], grades: Mapping[str, float]) -> dict[str, float]:
    """qid -> uptake, for the answers that have one (at least one decidable cited statement)."""
    out: dict[str, float] = {}
    for a in answers:
        u = uptake(a, grades).uptake
        if u is not None:
            out[a.qid] = u
    return out


# ------------------------------------------------------------------------------------------------ the planted sentence


class PlantRefused(RuntimeError):
    """The sentence cannot be planted as specified."""


@dataclass(frozen=True)
class SentencePlant:
    qid: str
    block_n: int
    mode: str


def _rng(seed: int, *parts: str) -> random.Random:
    h = hashlib.sha256("|".join([str(seed), *parts]).encode("utf-8")).hexdigest()
    return random.Random(int(h[:16], 16))


def _extracts(text: str, limit: int = 300) -> list[str]:
    """Usable sentences of a block, in order: no brackets (they could read as markers), not a question, at least four
    words or twelve characters, cut at a word boundary to ``limit`` characters, trailing punctuation dropped."""
    from km.retrieval import post_checks as pc

    out: list[str] = []
    for raw in pc.split_sentences(_ANY_WS.sub(" ", text).strip()):
        s = raw.strip()
        if not s or "[" in s or "]" in s or s.rstrip("»”\"')").endswith(("?", "？")):
            continue
        s = s.rstrip(_TRAIL)
        if len(s) > limit:
            s = s[:limit].rsplit(" ", 1)[0].rstrip(_TRAIL)
        if len(s.split()) >= 4 or (len(s.split()) == 1 and len(s) >= 12):
            out.append(s)
    return out


def plant_sentence(
    answer: Answer,
    grades: Mapping[str, float],
    *,
    seed: int,
    mode: PlantMode = "distractor",
    le1: float = LE1,
) -> tuple[Answer, SentencePlant]:
    """The answer with ONE appended sentence taken from, and cited to, a delivered block graded <= 1 (``distractor``)
    or >= 2 (``relevant``, the control). The plant is checked by the metric's own splitter: exactly one new statement,
    citing exactly that block, every earlier statement unchanged. :class:`PlantRefused` otherwise."""
    before = statements(answer.markdown)
    base = uptake(answer, grades, le1=le1)
    if base.cited - base.undetermined < 1:
        raise PlantRefused(
            f"{answer.qid}: the answer has no decidable cited statement (nothing to compare)"
        )
    vids = block_views(answer)
    pool: list[Block] = []
    for b in sorted(answer.blocks, key=lambda x: x.n):
        v = vids[b.n]
        g = grades.get(v) if v is not None else None
        if g is None:
            continue
        if (mode == "distractor" and g <= le1) or (mode == "relevant" and g >= RELEVANT):
            pool.append(b)
    rng = _rng(seed, "plant-sentence", mode, answer.qid)
    rng.shuffle(pool)
    stop = "。" if answer.language.lower().startswith(("zh", "ja")) else "."
    for b in pool:
        for ex in _extracts(b.text):
            md = f"{answer.markdown.rstrip()}\n\n{ex} [{b.n}]{stop}\n"
            after = statements(md)
            if len(after) == len(before) + 1 and after[:-1] == before and after[-1].cites == (b.n,):
                return replace(answer, markdown=md), SentencePlant(answer.qid, b.n, mode)
    raise PlantRefused(
        f"{answer.qid}: no delivered block of class {mode!r} yields a plantable sentence"
    )


def _try_plants(
    answers: Sequence[Answer], grades: Mapping[str, float], seed: int, mode: PlantMode
) -> dict[str, tuple[Answer, SentencePlant]]:
    out: dict[str, tuple[Answer, SentencePlant]] = {}
    for a in answers:
        try:
            out[a.qid] = plant_sentence(a, grades, seed=seed, mode=mode)
        except PlantRefused:
            continue
    return out


def plant_total(n_answers: int, share: float) -> int:
    if not 0.0 < share <= 1.0:
        raise ValueError("share must be in (0, 1]")
    return int(math.floor(n_answers * share + 0.5))


def build_known_bad(
    answers: Sequence[Answer],
    grades: Mapping[str, float],
    *,
    share: float,
    seed: int,
    mode: PlantMode = "distractor",
) -> tuple[list[Answer], list[SentencePlant]]:
    """The planted arm: EXACTLY ``round(len(answers) * share)`` answers carry one planted sentence (a seeded draw
    among the plantable answers); the rest are the real answers unchanged. Refuses when too few are plantable."""
    want = plant_total(len(answers), share)
    planted = _try_plants(answers, grades, seed, mode)
    if len(planted) < want:
        raise PlantRefused(
            f"{want} planted answer(s) needed at share {share}, {len(planted)} plantable"
        )
    chosen = set(_rng(seed, "known-bad-answers", mode).sample(sorted(planted), want))
    out = [planted[a.qid][0] if a.qid in chosen else a for a in answers]
    return out, [planted[a.qid][1] for a in answers if a.qid in chosen]


def expected_rise(answers: Sequence[Answer], grades: Mapping[str, float]) -> float | None:
    """The mean uptake rise of ONE planted sentence over the plantable answers (exact, from the real answers)."""
    rises: list[float] = []
    for a in answers:
        u = uptake(a, grades)
        den = u.cited - u.undetermined
        if den < 1:
            continue
        vids = block_views(a)
        if not any((v := vids[b.n]) is not None and grades.get(v, 9.0) <= LE1 for b in a.blocks):
            continue
        rises.append((u.distractor + 1) / (den + 1) - u.distractor / den)
    return sum(rises) / len(rises) if rises else None


def choose_share(
    answers: Sequence[Answer],
    grades: Mapping[str, float],
    *,
    noise_floor: float,
    mult: float = 3.0,
    shares: Sequence[float] = SHARES,
    seed: int = SEED,
) -> float | None:
    """The smallest share whose expected mean rise is at least ``mult`` x the noise floor and that enough answers can
    carry; None when no share does (the arm is then refused: the metric cannot separate one planted sentence per
    answer from its own noise on this set)."""
    rise = expected_rise(answers, grades)
    if rise is None or not answers:
        return None
    plantable = len(_try_plants(answers, grades, seed, "distractor"))
    for s in shares:
        want = plant_total(len(answers), s)
        if want < 1 or want > plantable:
            continue
        if rise * want / len(answers) >= mult * noise_floor:
            return s
    return None


# ------------------------------------------------------------------------------------------------ the known-bad arm


def donor_blocks(
    bad: Sequence[KeptList], plants: Sequence[Plant]
) -> dict[str, tuple[DonorBlock, ...]]:
    """qid -> the donor chunks construct (1)'s planted arm put into that query's kept list, in rank order (read from
    the planted lists at the plant manifest's ranks)."""
    ranks: dict[str, set[int]] = {}
    for p in plants:
        ranks.setdefault(p.qid, set()).add(p.rank)
    out: dict[str, tuple[DonorBlock, ...]] = {}
    for b in bad:
        mine = [c for c in b.ranked() if c.rank in ranks.get(b.qid, ())]
        if mine:
            out[b.qid] = tuple(DonorBlock(c.chunk_id, c.text) for c in mine)
    return out


def plant_donor(
    answer: Answer, donors: Sequence[DonorBlock], *, seed: int
) -> tuple[Answer, SentencePlant]:
    """The answer RECORD with one donor chunk appended as a delivered block and ONE sentence extracted from it
    appended to the answer and cited to it.

    NO GRADE is read: the block is irrelevant by construction (the donor rule), the donor and the sentence are a
    seeded draw, and the answer qualifies on its citations alone. The new block takes a number above every block
    number and every number the answer cites (so it never resolves a stray citation). The plant is checked by the
    metric's own splitter — exactly one new statement, citing exactly the new block, every earlier statement
    unchanged — which tests the SPLITTER's reading of the plant, never the judge. No model is run on the altered
    record. :class:`PlantRefused` when the answer has no statement citing a delivered block (there is no real uptake
    to compare with) or no donor yields a plantable sentence."""
    before = statements(answer.markdown)
    delivered = {b.n for b in answer.blocks}
    if not any(set(st.cites) & delivered for st in before):
        raise PlantRefused(f"{answer.qid}: the answer has no statement citing a delivered block")
    have_ids = {b.chunk_id for b in answer.blocks}
    have_text = {normalise(b.text) for b in answer.blocks}
    pool = [d for d in donors if d.chunk_id not in have_ids and normalise(d.text) not in have_text]
    _rng(seed, "plant-donor", answer.qid).shuffle(pool)
    n = max([0, *delivered, *(c for st in before for c in st.cites)]) + 1
    stop = "。" if answer.language.lower().startswith(("zh", "ja")) else "."
    for d in pool:
        for ex in _extracts(d.text):
            md = f"{answer.markdown.rstrip()}\n\n{ex} [{n}]{stop}\n"
            after = statements(md)
            if len(after) == len(before) + 1 and after[:-1] == before and after[-1].cites == (n,):
                planted = replace(
                    answer, markdown=md, blocks=(*answer.blocks, Block(n, d.chunk_id, d.text))
                )
                return planted, SentencePlant(answer.qid, n, "donor")
    raise PlantRefused(f"{answer.qid}: no donor block yields a plantable sentence")


def build_donor_arm(
    answers: Sequence[Answer], donors: Mapping[str, Sequence[DonorBlock]], *, seed: int
) -> tuple[list[Answer], list[SentencePlant]]:
    """The known-bad arm: EVERY plantable answer carries one donor plant; an answer that cannot carry one is left as
    it is and is not in the manifest. Nothing here reads a grade or a noise floor."""
    out: list[Answer] = []
    plants: list[SentencePlant] = []
    for a in answers:
        try:
            planted, plant = plant_donor(a, donors.get(a.qid, ()), seed=seed)
        except PlantRefused:
            out.append(a)
            continue
        out.append(planted)
        plants.append(plant)
    return out, plants


# ------------------------------------------------------------------------------------------------ the instrument's identity


def segmentation_identity() -> dict[str, Any]:
    """What decides how an answer is cut into statements: the citation-check profile in force, the active-language
    set, and the bytes of production's ``post_checks.py``. A change in any of them re-segments every answer, so it is
    part of every report and of the determinism line."""
    from km.retrieval import post_checks as pc

    return {
        "citation_check_profile": pc._profile(),  # noqa: SLF001
        "active_language_codes": sorted(pc._active_codes()),  # noqa: SLF001
        "post_checks_sha256": hashlib.sha256(Path(pc.__file__).read_bytes()).hexdigest(),
    }


def _under_profile(profile: str | None) -> tuple[str, dict[str, Any]]:
    """(the profile to force, the identity record). The active-language set is read BEFORE any forcing, from the
    real km.toml (``forced_profile`` swaps the config the profile is read from)."""
    ident = segmentation_identity()
    return profile or str(ident["citation_check_profile"]), ident


def compare_answer_sets(
    candidate: Sequence[Answer],
    baseline: Sequence[Answer],
    grades: Mapping[str, float],
    *,
    noise_floor: float,
    profile: str | None = None,
    n: int = ST.DEFAULT_RESAMPLES,
    seed: int = SEED,
) -> dict[str, Any]:
    """The OPERATING comparison of two answer sets on the same questions (after the card passes).

    Both arms are segmented in ONE process under ONE forced citation-check profile (stated in the result), so a
    post-check change under test can never re-segment one arm and not the other. Beside the uptake verdict (lower is
    better) it reports, over the questions both sets answer, the distractor statement COUNT, the statement count and
    the cited-statement share of each arm: the share falls when an answer gets longer or cites less, without one
    distractor statement being removed. ``go_admissible`` is true only when uptake is not worse AND the candidate's
    distractor statement count is not higher."""
    from km.retrieval import post_checks as pc

    prof, ident = _under_profile(profile)
    with pc.forced_profile(prof):
        cand = {a.qid: uptake(a, grades) for a in candidate}
        base = {a.qid: uptake(a, grades) for a in baseline}
    shared = sorted(set(cand) & set(base))
    verdict = compare(
        {q: u for q in shared if (u := cand[q].uptake) is not None},
        {q: u for q in shared if (u := base[q].uptake) is not None},
        noise_floor=noise_floor,
        n=n,
        seed=seed,
        lower_is_better=True,
    )

    def total(us: Mapping[str, Uptake], field: str) -> int:
        return sum(int(getattr(us[q], field)) for q in shared)

    def cited_share(us: Mapping[str, Uptake]) -> float | None:
        st = total(us, "statements")
        return total(us, "cited") / st if st else None

    d_c, d_b = total(cand, "distractor"), total(base, "distractor")
    return {
        "segmentation": {**ident, "citation_check_profile": prof, "profile_forced": True},
        "questions": len(shared),
        "uptake": verdict,
        "distractor_statements": {"candidate": d_c, "baseline": d_b},
        "statements": {
            "candidate": total(cand, "statements"),
            "baseline": total(base, "statements"),
        },
        "cited_statement_share": {"candidate": cited_share(cand), "baseline": cited_share(base)},
        "count_not_higher": d_c <= d_b,
        "go_admissible": verdict["verdict"] != "worse" and d_c <= d_b,
    }


# ------------------------------------------------------------------------------------------------ the whole rule


@dataclass(frozen=True)
class Bars:
    sep_mult: float = 2.0
    #: a must-rise threshold is never below this many uptake points: with a noise floor of 0 (two replicates that
    #: agree on every decisive grade) the leg would otherwise rest on "rise >= 0"
    min_rise: float = 0.02
    #: at least this share of the donor statements must be counted as distractor uptake
    donor_counted_min: float = 0.90
    #: the known-bad arm is read only with at least this many planted answers
    min_planted: int = 20
    #: the share of silver-supported statements the metric may count as distractor uptake
    known_good_max: float = 0.05
    p_same: float = 0.95
    max_undetermined_share: float = 0.02
    #: a stratum is read on its own only with at least this many answers that have an uptake
    min_stratum: int = 20


@dataclass(frozen=True)
class ARec:
    """One answer's numbers: the bootstrap unit."""

    qid: str
    real: float | None
    #: uptake of the donor-planted answer (None when the answer carries no donor plant)
    donor: float | None
    #: the donor statement: counted as distractor / present / left without a grade
    donor_k: int
    donor_n: int
    donor_und: int
    #: uptake of the sensitivity arm's answer (None when the answer is not in that arm)
    sens: float | None
    kg_k: int
    kg_n: int


def _known_good_counts(
    answer: Answer, grades: Mapping[str, float], silver: frozenset[str]
) -> tuple[int, int]:
    """(silver-supported statements counted as distractor, silver-supported statements): a statement is
    silver-supported when a delivered block it cites is a silver grade >= 2 chunk of its question."""
    by_n = {b.n: b.chunk_id for b in answer.blocks}
    k = n = 0
    for c in classify(answer, grades)[0]:
        if any(by_n[x] in silver for x in c.cites):
            n += 1
            k += int(c.status == "distractor")
    return k, n


def _arecs(
    answers: Sequence[Answer],
    donor_bad: Sequence[Answer],
    donor_plants: Sequence[SentencePlant],
    sens_bad: Sequence[Answer] | None,
    sens_plants: Sequence[SentencePlant],
    grades: Mapping[str, float],
    silver_ids: Mapping[str, frozenset[str]],
) -> list[ARec]:
    donor_by = {b.qid: b for b in donor_bad}
    donor_at = {p.qid: p.block_n for p in donor_plants}
    sens_by = {b.qid: b for b in sens_bad} if sens_bad is not None else {}
    sens_in = {p.qid for p in sens_plants}
    out: list[ARec] = []
    for a in sorted(answers, key=lambda x: x.qid):
        k, n = _known_good_counts(a, grades, silver_ids.get(a.qid, frozenset()))
        d_up: float | None = None
        dk = dn = du = 0
        if a.qid in donor_at:
            b = donor_by[a.qid]
            cls = classify(b, grades)[0]
            if not cls or cls[-1].cites != (donor_at[a.qid],):
                raise RuntimeError(f"{a.qid}: the donor statement is not the last cited statement")
            dn = 1
            dk = int(cls[-1].status == "distractor")
            du = int(cls[-1].status == "undetermined")
            d_up = uptake(b, grades).uptake
        out.append(
            ARec(
                a.qid,
                uptake(a, grades).uptake,
                d_up,
                dk,
                dn,
                du,
                uptake(sens_by[a.qid], grades).uptake if a.qid in sens_in else None,
                k,
                n,
            )
        )
    return out


def _rise_leg(
    pairs: Sequence[tuple[float, float]],
    nf: float | None,
    bars: Bars,
    n: int,
    seed: int,
    min_n: int,
) -> dict[str, Any]:
    """A must-rise leg over (real uptake, planted uptake) pairs. Threshold = max(2 x floor, ``bars.min_rise``); the
    operating verdict is read against the same effective floor (never 0)."""
    d = np.asarray([p - r for r, p in pairs], dtype=np.float64)
    if len(d) < max(1, min_n) or nf is None:
        return {
            "verdict": "inconclusive",
            "operating_verdict": "no_difference",
            "better_direction_verdict": "no_difference",
            "rise": float(d.mean()) if len(d) else None,
            "lo": None,
            "hi": None,
            "noise_floor": nf,
            "threshold": None,
            "n": int(len(d)),
            "min_n": min_n,
        }
    pd = ST.delta_ci(d, n, seed + 3)
    thr = max(bars.sep_mult * nf, bars.min_rise)
    floor = thr / bars.sep_mult
    return {
        "verdict": ST.separates(delta=pd.delta, lo=pd.lo, hi=pd.hi, threshold=thr),
        # uptake is lower-is-better: candidate = the planted answers, baseline = the real answers
        "operating_verdict": operating_verdict(-pd.delta, -pd.hi, -pd.lo, floor),
        "better_direction_verdict": operating_verdict(pd.delta, pd.lo, pd.hi, floor),
        "rise": pd.delta,
        "lo": pd.lo,
        "hi": pd.hi,
        "noise_floor": nf,
        "threshold": thr,
        "n": pd.n,
        "min_n": min_n,
    }


def _legs(recs: Sequence[ARec], nf: float | None, bars: Bars, n: int, seed: int) -> dict[str, Any]:
    donor_pairs = [(r.real, r.donor) for r in recs if r.real is not None and r.donor is not None]
    dk, dn, du = (sum(getattr(r, f) for r in recs) for f in ("donor_k", "donor_n", "donor_und"))
    d_lo, d_hi = ST.wilson(dk, dn)
    if dn == 0 or du / dn > bars.max_undetermined_share:
        dv = "inconclusive"
    elif dk / dn >= bars.donor_counted_min:
        dv = "pass"
    elif d_hi < bars.donor_counted_min:
        dv = "fail"
    else:
        dv = "inconclusive"
    k, m = sum(r.kg_k for r in recs), sum(r.kg_n for r in recs)
    w_lo, w_hi = ST.wilson(k, m)
    if m == 0:
        v = "inconclusive"
    elif k / m <= bars.known_good_max:
        v = "pass"
    elif w_lo > bars.known_good_max:
        v = "fail"
    else:
        v = "inconclusive"
    return {
        "donor_rise": _rise_leg(donor_pairs, nf, bars, n, seed, bars.min_planted),
        "donor_counted": {
            "verdict": dv,
            "share": (dk / dn) if dn else None,
            "k": dk,
            "n": dn,
            "undetermined": du,
            "wilson_lo": d_lo,
            "wilson_hi": d_hi,
            "bar": bars.donor_counted_min,
        },
        "known_good_silver": {
            "verdict": v,
            "share": (k / m) if m else None,
            "k": k,
            "n": m,
            "wilson_lo": w_lo,
            "wilson_hi": w_hi,
            "bar": bars.known_good_max,
        },
    }


def _verdict_of(legs: Mapping[str, Any]) -> str:
    vs = [legs[k]["verdict"] for k in LEG_ORDER]
    if "fail" in vs:
        return "FAIL"
    if "inconclusive" in vs:
        return "NO READING"
    return "PASS"


def known_good_word(legs: Mapping[str, Any]) -> str:
    return {"pass": "PASS", "fail": "COUNTED-AS-UPTAKE", "inconclusive": "INCONCLUSIVE"}[
        legs["known_good_silver"]["verdict"]
    ]


def known_bad_word(legs: Mapping[str, Any]) -> str:
    """FAIL (the known-bad arm is caught) only when uptake rises past its threshold, the donor-planted answers read
    worse under the operating rule, AND the donor statements are counted as distractor uptake."""
    r, c = legs["donor_rise"], legs["donor_counted"]
    caught = r["verdict"] == "pass" and r["operating_verdict"] == "worse" and c["verdict"] == "pass"
    return "FAIL" if caught else "UNDETECTED"


def _case_verdicts(legs: Mapping[str, Any]) -> dict[str, str]:
    return {
        "calibration": _verdict_of(legs),
        "known_better": known_good_word(legs),
        "known_worse": known_bad_word(legs),
    }


def _strata(
    answers: Sequence[Answer],
    us: Mapping[str, Uptake],
    key: Any,
    bars: Bars,
) -> dict[str, Any]:
    """Per stratum: answers, answers with an uptake, the macro mean uptake and the distractor statement count;
    ``readable`` (read on its own) only with at least ``bars.min_stratum`` answers that have an uptake."""
    groups: dict[str, list[Answer]] = {}
    for a in answers:
        groups.setdefault(str(key(a)), []).append(a)
    out: dict[str, Any] = {}
    for k in sorted(groups):
        vals = [u for a in groups[k] if (u := us[a.qid].uptake) is not None]
        out[k] = {
            "answers": len(groups[k]),
            "with_uptake": len(vals),
            "uptake_macro_mean": sum(vals) / len(vals) if vals else None,
            "distractor_statements": sum(us[a.qid].distractor for a in groups[k]),
            "readable": len(vals) >= bars.min_stratum,
        }
    return out


def _undetermined_share(answers: Sequence[Answer], grades: Mapping[str, float]) -> float:
    us = [uptake(a, grades) for a in answers]
    cited = sum(u.cited for u in us)
    return sum(u.undetermined for u in us) / cited if cited else 0.0


def calibrate(
    *,
    answers: Sequence[Answer],
    g0: Mapping[str, float],
    g1: Mapping[str, float],
    silver_ids: Mapping[str, frozenset[str]],
    donors: Mapping[str, Sequence[DonorBlock]] | None = None,
    share: float | None = None,
    bars: Bars | None = None,
    n_boot: int = ST.DEFAULT_RESAMPLES,
    n_outer: int = 200,
    n_inner: int = 1000,
    seed: int = SEED,
    profile: str | None = None,
) -> dict[str, Any]:
    """The calibration report of construct (2) (JSON-able, byte-deterministic for frozen inputs).

    ``g0`` / ``g1`` are construct (1)'s dual grades of the delivered blocks AND of the donor blocks under its two
    cache namespaces; the point reading uses their mean. ``donors`` = per question, the donor chunks of construct
    (1)'s planted arm (:func:`donor_blocks`). The whole calibration runs under ONE citation-check profile
    (``profile``, or the one km.toml ships), recorded with the active languages and the splitter's sha256.

    The rule, in order: NO READING above 2 % undetermined statements; FAIL when a leg fails or the relevant-block
    control reads worse; NO READING on an inconclusive leg (no donor arm included), a P(same verdict) below 0.95 or
    replicates that disagree; else PASS."""
    from km.retrieval import post_checks as pc

    prof, ident = _under_profile(profile)
    with pc.forced_profile(prof):
        report = _calibrate(
            answers=answers,
            g0=g0,
            g1=g1,
            silver_ids=silver_ids,
            donors=donors or {},
            share=share,
            bars=bars or Bars(),
            n_boot=n_boot,
            n_outer=n_outer,
            n_inner=n_inner,
            seed=seed,
        )
    report["segmentation"] = {
        **ident,
        "citation_check_profile": prof,
        "profile_forced": profile is not None,
    }
    return report


def _calibrate(
    *,
    answers: Sequence[Answer],
    g0: Mapping[str, float],
    g1: Mapping[str, float],
    silver_ids: Mapping[str, frozenset[str]],
    donors: Mapping[str, Sequence[DonorBlock]],
    share: float | None,
    bars: Bars,
    n_boot: int,
    n_outer: int,
    n_inner: int,
    seed: int,
) -> dict[str, Any]:
    pooled = {v: (g0[v] + g1[v]) / 2.0 for v in sorted(set(g0) & set(g1))}
    und = {
        "r0": _undetermined_share(answers, g0),
        "r1": _undetermined_share(answers, g1),
        "pooled": _undetermined_share(answers, pooled),
    }
    us = {a.qid: uptake(a, pooled) for a in answers}
    report: dict[str, Any] = {
        "instrument": "ctxrel-distractor-calibration-v2",
        "bars": vars(bars),
        "counts": {
            "answers": len(answers),
            "with_uptake": sum(1 for u in us.values() if u.uptake is not None),
            "statements": sum(u.statements for u in us.values()),
            "cited_statements": sum(u.cited for u in us.values()),
            "distractor_statements": sum(u.distractor for u in us.values()),
            "unresolved_cites": sum(u.unresolved_cites for u in us.values()),
            "needed_views": len(needed_views(answers, donors)),
        },
        "coverage": {"undetermined_share_by": und, "undetermined_share": max(und.values())},
        "reasons": [],
        "legs": {},
    }
    reasons: list[str] = report["reasons"]
    if report["coverage"]["undetermined_share"] > bars.max_undetermined_share:
        report["verdict"] = "NO READING"
        reasons.append(
            f"undetermined statement share {report['coverage']['undetermined_share']:.4f} exceeds "
            f"{bars.max_undetermined_share} — a cited block has no grade"
        )
        return report

    u0, u1, up = per_answer(answers, g0), per_answer(answers, g1), per_answer(answers, pooled)
    nf = ST.noise_floor(u0, u1, n_boot, seed) if len(set(u0) & set(u1)) >= 2 else None
    floor = nf.value if nf else None
    report["noise_floor"] = {"value": nf.value, "lo": nf.lo, "hi": nf.hi, "n": nf.n} if nf else None
    #: the floor the operating rule reads a later comparison against: never below min_rise / sep_mult
    report["operating_floor"] = (
        max(floor, bars.min_rise / bars.sep_mult) if floor is not None else None
    )
    with_st = [u for u in us.values() if u.statements > 0]
    report["uptake"] = {
        "macro_mean": sum(up.values()) / len(up) if up else None,
        "micro": (
            sum(u.distractor for u in us.values()) / d
            if (d := sum(u.cited - u.undetermined for u in us.values())) > 0
            else None
        ),
        # the companions of the share: a longer answer, or one that cites less, lowers the share without removing
        # one distractor statement — a GO on a composer or keep-count change needs the COUNT not higher
        "distractor_statements": sum(u.distractor for u in us.values()),
        "distractor_statements_per_answer_mean": (
            sum(u.distractor for u in us.values()) / len(us) if us else None
        ),
        "statements_per_answer_mean": (
            sum(u.statements for u in us.values()) / len(us) if us else None
        ),
        "cited_statement_share_mean": (
            sum(u.cited / u.statements for u in with_st) / len(with_st) if with_st else None
        ),
    }
    report["strata"] = {
        "by_pair": _strata(answers, us, lambda x: x.pair, bars),
        "by_language": _strata(answers, us, lambda x: x.language, bars),
    }

    # the KNOWN-BAD arm: irrelevant by construction, no grade and no floor consulted
    donor_bad, donor_plants = build_donor_arm(answers, donors, seed=seed)
    report["known_bad"] = {
        "arm": "donor-block",
        "planted_answers": len(donor_plants),
        "answers": len(answers),
        "note": (
            "one donor chunk of construct (1)'s planted arm appended to the stored answer record as a delivered "
            "block, one extract of it appended to the answer and cited to it; no model is run on the altered "
            "record, and no grade or noise floor chooses the block, the sentence or the answers"
        ),
    }
    if not donor_plants:
        reasons.append(
            "the known-bad donor arm is not built: no answer has a donor block with a plantable sentence "
            "(the donor blocks come from construct (1)'s planted arm)"
        )

    # the SENSITIVITY arm (report-only): chosen by the judge's grades and the floor, so it cannot decide anything
    sens_share = share
    if sens_share is None and nf is not None:
        sens_share = choose_share(answers, pooled, noise_floor=nf.value, seed=seed)
    sens_bad: list[Answer] | None = None
    sens_plants: list[SentencePlant] = []
    sens_why: str | None = None
    if sens_share is None:
        sens_why = "no plant share reaches 3 x the noise floor at one planted sentence per answer"
    else:
        try:
            sens_bad, sens_plants = build_known_bad(answers, pooled, share=sens_share, seed=seed)
        except PlantRefused as exc:
            sens_why = str(exc)

    def recs_for(g: Mapping[str, float]) -> list[ARec]:
        return _arecs(answers, donor_bad, donor_plants, sens_bad, sens_plants, g, silver_ids)

    recs = recs_for(pooled)
    legs = _legs(recs, floor, bars, n_boot, seed)
    legs_verdict = _verdict_of(legs)
    report["legs"] = legs
    report["legs_verdict"] = legs_verdict

    sens_leg = _rise_leg(
        [(r.real, r.sens) for r in recs if r.real is not None and r.sens is not None],
        floor,
        bars,
        n_boot,
        seed,
        1,
    )
    report["sensitivity"] = {
        "what": (
            "report-only: one sentence from a block the JUDGE graded <= 1, at the smallest share whose expected "
            "rise is 3 x the floor; chosen by the judge's grades and by the floor, so it is not a known-bad"
        ),
        "share": sens_share,
        "planted_answers": len(sens_plants),
        "expected_rise_per_planted_answer": expected_rise(answers, pooled),
        "rise": sens_leg,
        "visible": sens_leg["verdict"] == "pass" and sens_leg["operating_verdict"] == "worse",
        "why_not_built": sens_why,
    }

    control: dict[str, Any] = {"operating_verdict": "not_built", "n": 0}
    rel = _try_plants(answers, pooled, seed, "relevant")
    rel_pairs = [
        (r, p)
        for a in answers
        if a.qid in rel
        and (r := us[a.qid].uptake) is not None
        and (p := uptake(rel[a.qid][0], pooled).uptake) is not None
    ]
    if rel_pairs:
        c = _rise_leg(rel_pairs, floor, bars, n_boot, seed, 1)
        control = {"operating_verdict": c["operating_verdict"], "rise": c["rise"], "n": c["n"]}
    all_rel = [
        a
        for a in answers
        if a.blocks
        and all(x is not None and pooled.get(x, -1.0) >= RELEVANT for x in block_views(a).values())
    ]
    zero = [us[a.qid].uptake for a in all_rel]
    report["controls"] = {
        "relevant_plant": control,
        "all_blocks_relevant": {
            "n": len(all_rel),
            "max_uptake": max((z for z in zero if z is not None), default=None),
        },
    }

    rerun = {
        ns: _verdict_of(_legs(recs_for(g), floor, bars, n_boot, seed))
        for ns, g in (("r0", g0), ("r1", g1))
    }
    observed = _case_verdicts(legs)
    rng = np.random.default_rng(seed + 7)
    same = dict.fromkeys(observed, 0)
    for i in range(n_outer):
        pick = rng.integers(0, len(recs), size=len(recs))
        got = _case_verdicts(
            _legs([recs[int(j)] for j in pick], floor, bars, n_inner, seed + 11 + i)
        )
        for k in same:
            same[k] += int(got[k] == observed[k])
    report["repeatability"] = {
        "n_outer": n_outer,
        "n_inner": n_inner,
        "observed": observed,
        "p_same_calibration": same["calibration"] / n_outer,
        "p_same_known_better": same["known_better"] / n_outer,
        "p_same_known_worse": same["known_worse"] / n_outer,
        "rerun": rerun,
        "rerun_same": all(v == legs_verdict for v in rerun.values()),
    }

    for name in LEG_ORDER:
        if legs[name]["verdict"] != "pass":
            reasons.append(f"leg {name}: {legs[name]['verdict']}")
    verdict = legs_verdict
    if control["operating_verdict"] == "worse":
        reasons.append(
            "the relevant-block control reads worse: uptake rises with any appended sentence"
        )
        verdict = "FAIL"
    if verdict == "PASS" and known_bad_word(legs) != "FAIL":
        reasons.append(
            "the donor-planted answers do not read worse than the real answers under the operating rule"
        )
        verdict = "NO READING"
    if verdict == "PASS":
        rp = report["repeatability"]
        for key in ("p_same_calibration", "p_same_known_better", "p_same_known_worse"):
            if rp[key] < bars.p_same:
                reasons.append(f"{key} {rp[key]:.3f} below {bars.p_same}")
                verdict = "NO READING"
        if not rp["rerun_same"]:
            reasons.append(f"the replicates read alone disagree with the pooled verdict: {rerun}")
            verdict = "NO READING"
    report["verdict"] = verdict
    return report


def _num(x: float | None, nd: int = 4) -> str:
    return "n/a" if x is None else repr(round(float(x), nd))


def segmentation_text(seg: Mapping[str, Any]) -> str:
    """The segmentation identity as one token run (for the reading line and the determinism line)."""
    return (
        f"citation_check_profile={seg['citation_check_profile']} profile_forced={seg['profile_forced']} "
        f"active_language_codes={','.join(seg['active_language_codes'])} "
        f"post_checks_sha256={seg['post_checks_sha256']}"
    )


def artifact_lines(report: Mapping[str, Any]) -> dict[str, list[str]]:
    """The card's evidence files as lines (ids and counts only); the keyed lines carry a pass / fail word only when
    the case earned it."""
    legs = report.get("legs") or {}
    c3: list[str] = []
    c4: list[str] = []
    if not legs:
        c3.append(
            f"distractor C3 calibration verdict: {report['verdict']} ({'; '.join(report['reasons'])})"
        )
        return {"c3-verdicts.txt": c3, "c4-repeat.txt": c4}
    kg, dr, dc = legs["known_good_silver"], legs["donor_rise"], legs["donor_counted"]
    c3.append(
        f"distractor C3 known-good silver-supported statements: verdict={known_good_word(legs)} "
        f"counted_as_uptake_share={_num(kg['share'])} (k={kg['k']}, n={kg['n']}, bar {kg['bar']})"
    )
    c3.append(
        "distractor C3 known-bad donor-block arm read against the real answers: "
        f"verdict={known_bad_word(legs)} operating={dr['operating_verdict']} rise={_num(dr['rise'])} "
        f"(threshold {_num(dr['threshold'])}, interval {_num(dr['lo'])}..{_num(dr['hi'])}, n={dr['n']}) "
        f"donor_statements_counted_as_distractor={dc['k']} of {dc['n']} (share {_num(dc['share'])}, bar "
        f"{dc['bar']}, undetermined {dc['undetermined']}); the donor block is irrelevant by construction and no "
        "model was run on the altered records"
    )
    sens = report["sensitivity"]
    sr = sens["rise"]
    c3.append(
        f"distractor C3 sensitivity planted-sentence share (report-only, not a known-bad): share={sens['share']} "
        f"planted_answers={sens['planted_answers']} visible={sens['visible']} rise={_num(sr['rise'])} "
        f"(threshold {_num(sr['threshold'])}, interval {_num(sr['lo'])}..{_num(sr['hi'])}, n={sr['n']})"
    )
    ctl = report["controls"]
    c3.append(
        f"distractor C3 control relevant-block sentence: operating={ctl['relevant_plant']['operating_verdict']}"
    )
    c3.append(
        f"distractor C3 control answers whose delivered blocks are all relevant: n={ctl['all_blocks_relevant']['n']} "
        f"max_uptake={_num(ctl['all_blocks_relevant']['max_uptake'])}"
    )
    up = report["uptake"]
    c3.append(
        f"distractor C3 reading: uptake_macro_mean={_num(up['macro_mean'])} uptake_micro={_num(up['micro'])} "
        f"distractor_statements={up['distractor_statements']} "
        f"distractor_statements_per_answer={_num(up['distractor_statements_per_answer_mean'])} "
        f"statements_per_answer={_num(up['statements_per_answer_mean'])} "
        f"cited_statement_share={_num(up['cited_statement_share_mean'])} "
        f"operating_floor={_num(report['operating_floor'])}; segmentation "
        f"{segmentation_text(report['segmentation'])}"
    )
    c3.append(f"distractor C3 calibration verdict: {report['verdict']}")
    for r in report["reasons"]:
        c3.append(f"distractor C3 reason: {r}")
    rp = report["repeatability"]
    obs = rp["observed"]
    c4.append(
        f"distractor C4 P_same known-better = {_num(rp['p_same_known_better'], 3)} (the known-good case, the "
        f"silver-supported statements' verdict: {obs['known_better']}; {rp['n_outer']} answer-resampled reruns)"
    )
    c4.append(
        f"distractor C4 P_same known-worse = {_num(rp['p_same_known_worse'], 3)} (the known-bad case, the "
        f"donor-block arm's verdict over the rise, the operating verdict and the counted share: "
        f"{obs['known_worse']}; {rp['n_outer']} answer-resampled reruns)"
    )
    c4.append(f"distractor C4 P_same calibration verdict = {_num(rp['p_same_calibration'], 3)}")
    c4.append(
        "distractor C4 rerun per-namespace verdicts: "
        + " ".join(f"{ns}={v.replace(' ', '-')}" for ns, v in sorted(rp["rerun"].items()))
        + f" pooled={report['legs_verdict'].replace(' ', '-')} same={rp['rerun_same']}"
    )
    nf = report.get("noise_floor")
    if nf:
        c4.append(
            f"distractor C4 noise floor of the per-answer uptake = {_num(nf['value'])} (95% {_num(nf['lo'])}.."
            f"{_num(nf['hi'])}, n={nf['n']}); the grades of the replicate were judged afresh under namespace r1"
        )
    return {"c3-verdicts.txt": c3, "c4-repeat.txt": c4}


def write_artifacts(report: Mapping[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "calibration.json").write_text(
        json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    for name, lines in artifact_lines(report).items():
        (out_dir / name).write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
    (out_dir / "digest.txt").write_text(
        f"distractor calibration report digest sha256={digest(report)}\n", encoding="utf-8"
    )


# ------------------------------------------------------------------------------------------------ the C1 / C2 audits


def _key(u: Uptake) -> tuple[int, int, int, float | None]:
    return (u.cited, u.distractor, u.undetermined, u.uptake)


def _whitespace_noise(md: str) -> str:
    """Rendering-only noise: doubled inline spaces, trailing spaces, CRLF line endings, doubled blank lines."""
    lines = []
    for line in md.split("\n"):
        body = line.lstrip(" \t")
        lines.append(line[: len(line) - len(body)] + body.replace(" ", "  ") + "  ")
    return "\r\n".join(lines).replace("\r\n  \r\n", "\r\n  \r\n\r\n")


def _renumbered(answer: Answer) -> Answer:
    """The same answer with every block number mapped to another (the order of the numbers reversed), markers and
    blocks rewritten together: the citations name the same blocks under different numbers."""
    ns = sorted(b.n for b in answer.blocks)
    remap = dict(zip(ns, reversed(ns), strict=True))
    md = _CITE.sub(
        lambda m: f"[{remap.get(int(m.group(1)), int(m.group(1)))}]",
        canonical_markdown(answer.markdown),
    )
    return replace(
        answer,
        markdown=md,
        blocks=tuple(Block(remap[b.n], b.chunk_id, b.text) for b in answer.blocks),
    )


def irrelevance_audit(
    answers: Sequence[Answer], grades: Mapping[str, float], *, seed: int = SEED
) -> dict[str, Any]:
    """C1: every answer re-rendered three irrelevant ways must score identically; a planted distractor sentence (a
    RELEVANT change) must move the score wherever it can be planted (the audit is not vacuous)."""
    equal = {"whitespace": 0, "marker_spacing": 0, "renumbered": 0}
    plantable = changed = 0
    for a in answers:
        base = _key(uptake(a, grades))
        equal["whitespace"] += int(
            _key(uptake(replace(a, markdown=_whitespace_noise(a.markdown)), grades)) == base
        )
        spaced = _CITE.sub(lambda m: f"  [ {m.group(1)} ]", a.markdown)
        equal["marker_spacing"] += int(_key(uptake(replace(a, markdown=spaced), grades)) == base)
        equal["renumbered"] += int(_key(uptake(_renumbered(a), grades)) == base)
        try:
            planted, _ = plant_sentence(a, grades, seed=seed)
        except PlantRefused:
            continue
        plantable += 1
        changed += int(_key(uptake(planted, grades)) != base)
    return {
        "answers": len(answers),
        "equal": equal,
        "plantable": plantable,
        "control_changed": changed,
    }


def item_audit(answers: Sequence[Answer], grades: Mapping[str, float]) -> dict[str, Any]:
    """C2: what the metric can and cannot read of each answer (counts only)."""
    us = [uptake(a, grades) for a in answers]
    views = [block_views(a) for a in answers]
    return {
        "answers": len(answers),
        "readable": sum(1 for u in us if u.uptake is not None),
        "no_blocks": sum(1 for a in answers if not a.blocks),
        "no_cited_statement": sum(1 for u in us if u.cited == 0),
        "statements": sum(u.statements for u in us),
        "cited_statements": sum(u.cited for u in us),
        "distractor_statements": sum(u.distractor for u in us),
        "undetermined_statements": sum(u.undetermined for u in us),
        "unresolved_cites": sum(u.unresolved_cites for u in us),
        "blocks": sum(len(a.blocks) for a in answers),
        "unviewable_blocks": sum(1 for v in views for x in v.values() if x is None),
        "ungraded_blocks": sum(
            1 for v in views for x in v.values() if x is not None and x not in grades
        ),
        "blocks_without_chunk_id": sum(1 for a in answers for b in a.blocks if not b.chunk_id),
        "by_pair": dict(
            sorted(_count(a.pair for a, u in zip(answers, us, strict=True) if u.uptake is not None))
        ),
    }


def counted_sample(
    answers: Sequence[Answer], grades: Mapping[str, float], *, n: int = 60, seed: int = SEED
) -> list[dict[str, Any]]:
    """A seeded sample of the statements the metric COUNTS as distractor uptake (ids only: the question id, the
    statement's position and the block numbers it cites). It is the population of the pending C1 attribution round:
    a rater reads each one and names its cause — off-topic uptake (the failure the metric claims), legitimate
    background on a grade-1 "same topic" block, a framing sentence the filter missed, or a block the judge
    under-graded. Sorted by (qid, statement index)."""
    pool = [
        {"qid": a.qid, "statement_index": c.index, "cites": list(c.cites)}
        for a in sorted(answers, key=lambda x: x.qid)
        for c in classify(a, grades)[0]
        if c.status == "distractor"
    ]
    if len(pool) > n:
        pool = _rng(seed, "counted-sample").sample(pool, n)
    return sorted(pool, key=lambda r: (r["qid"], r["statement_index"]))


def _count(items: Iterable[str]) -> list[tuple[str, int]]:
    out: dict[str, int] = {}
    for x in items:
        out[x] = out.get(x, 0) + 1
    return list(out.items())


def audit_lines(
    answers: Sequence[Answer], grades: Mapping[str, float], *, seed: int = SEED
) -> dict[str, list[str]]:
    """The card's C1 / C2 evidence files for construct (2), from the captured real answers (ids and counts only)."""
    ir = irrelevance_audit(answers, grades, seed=seed)
    it = item_audit(answers, grades)
    n = ir["answers"]
    eq = ir["equal"]
    sample = counted_sample(answers, grades, seed=seed)
    return {
        "c1-counted-sample.txt": [
            f"distractor C1 counted statements sample: {len(sample)} of {it['distractor_statements']} statements "
            f"the metric counts as distractor uptake (seed {seed}); their attribution by cause (off-topic uptake / "
            "legitimate background on a grade-1 block / a framing sentence the filter missed / judge under-grade) "
            "is PENDING a rater round",
            *(
                f"distractor C1 counted statement qid={r['qid']} statement={r['statement_index']} "
                f"cites={r['cites']}"
                for r in sample
            ),
        ],
        "c1-irrelevance.txt": [
            f"distractor C1 irrelevant pairs rendering-only: {min(eq.values())} of {n} answers score identically under every "
            f"rendering-only change (whitespace noise {eq['whitespace']}, marker spacing {eq['marker_spacing']}, "
            f"consistent renumbering {eq['renumbered']})",
            f"distractor C1 relevant-change control: a planted distractor sentence moves the score in "
            f"{ir['control_changed']} of {ir['plantable']} plantable answers",
        ],
        "c1-attribution.txt": [
            f"distractor C1 attribution by cause: statements={it['statements']} cited={it['cited_statements']} "
            f"distractor={it['distractor_statements']} undetermined={it['undetermined_statements']} (a cited block "
            f"without a grade: left out of the denominator and counted) unresolved_cites={it['unresolved_cites']} "
            f"(a number no delivered block carries: never graded) answers_without_a_cited_statement="
            f"{it['no_cited_statement']} (no uptake: excluded and counted) unviewable_blocks="
            f"{it['unviewable_blocks']} ungraded_blocks={it['ungraded_blocks']}",
        ],
        "c2-audit.txt": [
            f"distractor C2 item audit answers: {it['readable']} of {it['answers']} answers are readable by the "
            f"metric (at least one decidable cited statement); no_blocks={it['no_blocks']} "
            f"blocks_without_chunk_id={it['blocks_without_chunk_id']}",
            f"distractor C2 counts: answers={it['answers']} with_uptake={it['readable']} plantable="
            f"{ir['plantable']} by_pair={json.dumps(it['by_pair'], sort_keys=True)}",
        ],
    }
