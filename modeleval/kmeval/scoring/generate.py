"""km-generate suite scorer (DESIGN §5.2, §6, §7; plan Rev 2 §6 L4g).

ONE unit per question (unit id = item id). Inputs: the delivered ``run_item`` output (``ask._compose_*``
return + ``secondary``) and the item's non-superseded call rows.

**Judge (one call per delivered, non-empty answer).** A BLIND cited view: the question, the gold checklist,
ONLY the blocks the answer cites — ``[n]`` resolved in the numbering the conversation turn fixed (the output's
``cites``; runs made before OI-1165: point = pack order 1..N, synthesis = admitted pages 1..P then admitted
chunks), the answer, and its statements. Statements are production's sentence units
(``post_checks._extract_sentences``) minus the structural lead-ins, the content-free fragments
(``_has_content``), the framing / abstention sentences (``_is_framing``) and questions. The judge labels
every checklist fact ``covered|partial|contradicted|absent``, every statement
``supported|unsupported|contradicted`` and the answer ``answered|abstained-clean|
abstained-with-fabrication``. The rubric is pinned (``judge/rubrics/generate_v1.md``; its sha is the prompt
sha).

**Rendering-only invariance (C1).** The view is built from a CANONICAL rendering of the delivered markdown
(line endings, intra-line whitespace runs, trailing whitespace, blank-line runs and the whitespace before a
``[n]`` marker normalised), so a rendering-only perturbation gives the same view, the same judge cache key
and the same language reading.

**Language.** lid.176 through production's ``ask.delivered_answer_language`` (it strips the production
boilerplate first) over the canonical rendering, with ``target = target_language``. Only a confident read
(``method == "lid176"``) of another language is a failure; ``assumed`` never is.

**Per-item score (×100).** Answerable: ``0.5·completeness + 0.5·faithfulness`` (partial = ½; faithfulness =
supported / statements, 0 with no statement), set to 0 by any ``contradicted`` statement or a confident
wrong language. Unanswerable: 100 for ``abstained-clean``, else 0. A failed or empty delivery scores 0
without a judge call; a judge failure leaves the unit unscored (None).
"""

from __future__ import annotations

import hashlib
import random
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

from kmeval.judge import JudgeClient, JudgeRequest, JudgeResult, canonical_json, judge_from_env
from kmeval.judge.canary import Unanswered, unanswered_by_kind, warn_unjudged
from kmeval.packs import GenerateItem, JudgeCanary, Pack
from kmeval.registry import LANGUAGES
from kmeval.scoring.core import JudgeInfo, UnitResult, output_tokens, sum_reported

SUITE = "generate"
SCORER_VERSION = "generate-v2"
RUBRIC_PATH = Path(__file__).resolve().parents[1] / "judge" / "rubrics" / "generate_v1.md"
#: The judge's VISIBLE answer; the judge client adds the thinking allowance.
JUDGE_MAX_TOKENS = 4096
COMPOSER_PREFIXES = ("compose",)  # compose-point / compose-synth / compose-regen
SECONDARY_METRICS = ("keywords_ok", "translate_ok", "router_ok", "map_ok", "title_ok")

LangReader = Callable[[str, str, str], tuple[str, dict[str, Any]]]


def rubric_text() -> str:
    return RUBRIC_PATH.read_text(encoding="utf-8")


def rubric_sha() -> str:
    return hashlib.sha256(RUBRIC_PATH.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------ judge schema


class _J(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


ChecklistLabelT = Literal["covered", "partial", "contradicted", "absent"]
StatementLabelT = Literal["supported", "unsupported", "contradicted"]
AbstentionT = Literal["answered", "abstained-clean", "abstained-with-fabrication"]


class ChecklistLabel(_J):
    id: str
    label: ChecklistLabelT


class StatementLabel(_J):
    id: str
    label: StatementLabelT


class GenerateVerdict(_J):
    checklist: list[ChecklistLabel]
    statements: list[StatementLabel]
    abstention: AbstentionT


def verdict_id_error(verdict: GenerateVerdict, view: Mapping[str, Any]) -> str | None:
    """None when the verdict labels exactly the view's checklist and statement ids (each once)."""
    for key in ("checklist", "statements"):
        want = [x["id"] for x in view[key]]
        got = [x.id for x in getattr(verdict, key)]
        if len(got) != len(set(got)):
            return f"duplicate {key} ids"
        if set(got) != set(want):
            return f"{key} ids differ from the view"
    return None


# ------------------------------------------------------------------------------------------ canonical view

_INLINE_WS = re.compile(r"[ \t\f\v 　]+")
_WS_BEFORE_CITE = re.compile(r"[ \t\f\v 　]+(?=\[\d+\])")
_CITE = re.compile(r"\[(\d+)\]")
_ANY_WS = re.compile(r"\s+")
_WS_BEFORE_PUNCT = re.compile(r"\s+(?=[.,;:!?。，；：！？])")


def canonical_markdown(md: str) -> str:
    """The rendering-invariant form of a delivered answer (see module doc). Leading indentation is kept
    (list nesting and code fences are structure, not rendering)."""
    lines = (md or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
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
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


@dataclass(frozen=True)
class Statement:
    text: str  # citation markers removed, whitespace collapsed
    cites: tuple[int, ...]


def statements(markdown: str) -> list[Statement]:
    """Production's sentence units of an (already canonical) answer, minus the non-statements (module doc)."""
    from km.retrieval import post_checks as pc
    from km.retrieval.ask import EMPTY_SELECTION_ANSWER

    templates = {
        _WS_BEFORE_PUNCT.sub("", _ANY_WS.sub(" ", t).strip()) for t in EMPTY_SELECTION_ANSWER.values()
    }
    out: list[Statement] = []
    for s in pc._extract_sentences(markdown):  # noqa: SLF001 — production's own segmentation
        t = s.text
        if s.exempt or not pc._has_content(t):  # noqa: SLF001
            continue
        if t.rstrip("»”\"')").endswith("?") or pc._is_framing(t):  # noqa: SLF001
            continue
        cites = tuple(dict.fromkeys(int(m.group(1)) for m in _CITE.finditer(t)))
        text = _ANY_WS.sub(" ", _CITE.sub(" ", t)).strip()
        text = _WS_BEFORE_PUNCT.sub("", text)
        if text in templates:  # production's own abstention sentence (zh has no framing pattern)
            continue
        out.append(Statement(text=text, cites=cites))
    return out


def _uid(x: str) -> str:
    try:
        return str(uuid.UUID(str(x)))
    except ValueError:
        return str(x)


CiteMap = dict[int, tuple[str, str, str]]  # n -> (kind, title, text)


def cite_map(item: GenerateItem, output: Mapping[str, Any] | None) -> CiteMap:
    """``[n]`` -> the block it resolves to: the numbering the turn itself fixed (``cites``). A run made
    before the conversation path has none; its numbers follow from the path it took (module doc)."""
    out = output or {}
    blocks = {_uid(b.chunk_id): b for b in item.blocks}
    if out.get("cites") is not None:
        of_page = {_uid(p.page_id): ("page", p.title, p.markdown) for p in item.pages}
        of_chunk = {u: ("chunk", b.doc_title, b.text) for u, b in blocks.items()}
        found = (
            (int(c["n"]), (of_page if c["kind"] == "page" else of_chunk).get(_uid(c["id"])))
            for c in out["cites"]
        )
        return {n: src for n, src in found if src is not None}
    if out.get("path") == "synthesis":
        pages = {_uid(p.page_id): p for p in item.pages}
        m: CiteMap = {}
        n = 0
        for pid in out.get("admitted_page_ids") or []:
            n += 1
            p = pages.get(_uid(pid))
            if p is not None:
                m[n] = ("page", p.title, p.markdown)
        for cid in out.get("admitted_chunk_ids") or []:
            n += 1
            b = blocks.get(_uid(cid))
            if b is not None:
                m[n] = ("chunk", b.doc_title, b.text)
        return m
    admitted = out.get("admitted_chunk_ids")
    keep = {_uid(c) for c in admitted} if admitted is not None else set(blocks)
    return {
        i: ("chunk", b.doc_title, b.text)
        for i, b in enumerate(item.blocks, start=1)
        if _uid(b.chunk_id) in keep
    }


def point_cite_map(item: GenerateItem) -> CiteMap:
    """Every chunk block numbered 1..N in pack order (the canary numbering)."""
    return {i: ("chunk", b.doc_title, b.text) for i, b in enumerate(item.blocks, start=1)}


def build_view(item: GenerateItem, markdown: str, cmap: CiteMap) -> dict[str, Any]:
    """The blind cited view of one answer (the judge input; also the canonical candidate output)."""
    from km.retrieval.post_checks import cited_ids

    md = canonical_markdown(markdown)
    cited = sorted(cited_ids(md))
    return {
        "question": item.question,
        "question_language": item.question_language,
        "target_language": item.target_language,
        "answerable": item.answerable,
        "checklist": [
            {"id": f"F{i}", "fact": c.text, "evidence": c.anchor} for i, c in enumerate(item.checklist, 1)
        ],
        "sources": [
            {"cite": n, "kind": cmap[n][0], "title": cmap[n][1], "text": cmap[n][2]}
            for n in cited
            if n in cmap
        ],
        "unresolved": [n for n in cited if n not in cmap],
        "answer": md,
        "statements": [
            {"id": f"S{i}", "text": s.text, "cites": list(s.cites)} for i, s in enumerate(statements(md), 1)
        ],
    }


def judge_request(item_id: str, view: Mapping[str, Any], *, bypass_cache: bool = False) -> JudgeRequest:
    return JudgeRequest(
        item_id=item_id,
        prompt_sha=rubric_sha(),
        messages=[
            {"role": "system", "content": rubric_text()},
            {"role": "user", "content": canonical_json(view)},
        ],
        candidate_output=dict(view),
        max_tokens=JUDGE_MAX_TOKENS,
        bypass_cache=bypass_cache,
    )


# ------------------------------------------------------------------------------------------ deterministic


def default_lang_reader(markdown: str, query_language: str, target: str) -> tuple[str, dict[str, Any]]:
    from km.retrieval.ask import delivered_answer_language

    return delivered_answer_language(markdown, query_language, target=target)


def _item_calls(calls: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    by: dict[str, list[Mapping[str, Any]]] = {}
    for c in calls:
        if c.get("superseded"):
            continue
        by.setdefault(str(c.get("item_id")), []).append(c)
    return by


def _content_of(call: Mapping[str, Any]) -> str:
    from kmeval.issues import engine

    return engine.call_content(call)


def _empty_200(c: Mapping[str, Any]) -> bool:
    """An ANSWERED call with empty content (an HTTP error / transport failure is not an empty answer)."""
    answered = c.get("response") is not None and c.get("status_code") in (200, None) and not c.get("error")
    return answered and not _content_of(c).strip()


def _empty_or_length(markdown: str | None, calls: Iterable[Mapping[str, Any]]) -> bool:
    for c in calls:
        if not str(c.get("step") or "").startswith(COMPOSER_PREFIXES):
            continue
        if c.get("finish_reason") == "length" or _empty_200(c):
            return True
    return markdown is not None and not markdown.strip()


def _scripts_ok(surface: str, target: str) -> bool:
    """A translation is in the target's script: it has letters and every letter is in the target's primary
    script or Latin (names, codes and identifiers are legitimately left in Latin)."""
    from km.common.lang import Script, script_of_code, script_shares

    want = script_of_code(target)
    shares = {s for s, v in script_shares(surface).items() if v > 0}
    if not shares or want is None:
        return bool(shares)
    return shares <= {want, Script.LATIN}


_MAP_LINE = re.compile(r"^\s*-\s+\S.*?(?:\[\d+\]\s*)+[.。]?\s*$")
_MAP_NONE = re.compile(r"^\s*none\.?\s*$", re.IGNORECASE)


def secondary_metrics(item: GenerateItem, sec: Mapping[str, Any] | None) -> dict[str, Any]:
    """``keywords_ok`` / ``translate_ok`` / ``router_ok`` / ``map_ok`` (None = not run / not scorable) plus
    the G-SMALLJSON failure count and the router readings."""
    from km.retrieval.qlang import normalize_query

    sec = sec or {}
    m: dict[str, Any] = dict.fromkeys(SECONDARY_METRICS)
    small = 0

    def setup_fault(rec: Mapping[str, Any]) -> bool:
        return str(rec.get("failure") or "").startswith("setup:")

    kw = sec.get("keywords")
    if isinstance(kw, Mapping) and not setup_fault(kw):
        if kw.get("failure"):
            m["keywords_ok"] = False
            small += kw.get("failure") == "Unparseable"
        else:
            words = [str(w) for w in kw.get("keywords") or []]
            raw_n = kw.get("truncated_from") or len(words)
            nq = normalize_query(item.question)
            m["keywords_ok"] = 1 <= raw_n <= 3 and all(w in nq for w in words)
    tr = sec.get("translate")
    if isinstance(tr, Mapping) and not setup_fault(tr) and tr.get("ran"):
        targets = [str(t) for t in tr.get("targets") or []]
        trans = tr.get("translations")
        if tr.get("failure") or not isinstance(trans, Mapping):
            m["translate_ok"] = False
            small += tr.get("failure") == "Unparseable"
        else:
            ok = True
            for i in range(len(tr.get("keywords") or [])):
                got = trans.get(str(i))
                if not isinstance(got, Mapping) or any(t not in got for t in targets):
                    ok = False
                    break
                if not all(_scripts_ok(str(got[t]), t) for t in targets):
                    ok = False
                    break
            m["translate_ok"] = ok
    rt = sec.get("router")
    if isinstance(rt, Mapping) and item.family in ("point", "synthesis") and not setup_fault(rt):
        m["router_class"] = item.family
        m["router_verdict"] = rt.get("verdict")
        m["router_failed"] = rt.get("verdict") is None
        m["router_ok"] = rt.get("verdict") == item.family
    mp = sec.get("map")
    if isinstance(mp, Mapping) and not setup_fault(mp):
        reply = mp.get("reply")
        if mp.get("failure") or not isinstance(reply, str) or not reply.strip():
            m["map_ok"] = False
        elif _MAP_NONE.match(reply):
            m["map_ok"] = True
        else:
            n = int(mp.get("n_passages") or 0)
            lines = [ln for ln in reply.splitlines() if ln.strip()]
            fmt = all(_MAP_LINE.match(ln) for ln in lines)
            cites = [int(x) for ln in lines for x in _CITE.findall(ln)]
            in_range = bool(cites) and all(1 <= c <= n for c in cites)
            m["map_ok"] = fmt and in_range
            small += not fmt
    if isinstance(tt := sec.get("title"), Mapping):
        # production's own reading: one usable line within the length limit, else the default title stays
        m["title_ok"] = bool(tt.get("title"))
    m["smalljson_failures"] = int(small)
    return m


def deterministic_metrics(
    item: GenerateItem,
    output: Mapping[str, Any] | None,
    calls: Sequence[Mapping[str, Any]],
    lang_reader: LangReader,
) -> dict[str, Any]:
    delivered = output is not None
    md = str(output.get("markdown") or "") if output is not None else None
    pc: Mapping[str, Any] = (output or {}).get("post_check") or {}
    attempts = pc.get("attempt_details") or []
    path = (output or {}).get("path")
    m: dict[str, Any] = {
        "family": item.family,
        "answerable": item.answerable,
        "delivered": delivered,
        "path": path,
        "status": (output or {}).get("status"),
        "attempts": pc.get("attempts") if delivered else None,
        "draft_pass": (not bool(attempts[0].get("regenerated"))) if attempts else None,
        "regen": (int(pc.get("attempts") or 0) >= 2) if delivered else None,
        "flagged": ((output or {}).get("status") == "flagged") if delivered else None,
        "page_only": bool(pc.get("page_only")) if delivered and path == "synthesis" else None,
        "zero_assertion": bool(pc.get("zero_assertion")) if delivered else None,
        "citation_fail_final": (attempts[-1].get("citation_ok") is False) if attempts else None,
        "empty_or_length": _empty_or_length(md, calls),
        "output_tokens": output_tokens(calls),
    }
    if md is not None and md.strip():
        value, detail = lang_reader(canonical_markdown(md), item.question_language, item.target_language)
        confident_wrong = detail.get("method") == "lid176" and value != item.target_language
        m["language"] = {"method": detail.get("method"), "value": value, "target": item.target_language}
        m["language_ok"] = not confident_wrong
    else:
        m["language"] = None
        m["language_ok"] = None
    m.update(secondary_metrics(item, (output or {}).get("secondary")))
    # A truncated (``length``) map reply is never ok, even when the cut fell on a line boundary; the router's
    # empty / ``length`` replies are recorded (the substring parse reads them as "point", r1-m14).
    if m["map_ok"] is not None and any(
        c.get("step") == "map" and c.get("finish_reason") == "length" for c in calls
    ):
        m["map_ok"] = False
        m["map_truncated"] = True
    if m.get("router_class") is not None:
        m["router_empty_or_length"] = any(
            c.get("step") == "router" and (c.get("finish_reason") == "length" or _empty_200(c)) for c in calls
        )
    return m


# ------------------------------------------------------------------------------------------ per-item score


def judge_metrics(item: GenerateItem, verdict: GenerateVerdict) -> dict[str, Any]:
    labels = [c.label for c in verdict.checklist]
    slabels = [s.label for s in verdict.statements]
    n_fact = len(labels)
    covered = labels.count("covered")
    partial = labels.count("partial")
    supported = slabels.count("supported")
    n_stmt = len(slabels)
    abst = verdict.abstention
    correct = abst == "answered" if item.answerable else abst == "abstained-clean"
    return {
        "n_checklist": n_fact,
        "covered": covered,
        "partial": partial,
        "contradicted_facts": labels.count("contradicted"),
        "absent": labels.count("absent"),
        "completeness": (covered + 0.5 * partial) / n_fact if n_fact else None,
        "n_statements": n_stmt,
        "supported": supported,
        "unsupported": slabels.count("unsupported"),
        "contradicted_statements": slabels.count("contradicted"),
        "faithfulness": supported / n_stmt if n_stmt else None,
        "abstention": abst,
        "abstention_correct": correct,
    }


def item_score(item: GenerateItem, m: Mapping[str, Any]) -> float | None:
    """The per-item score in display units (0..100), or None when the judge did not label the item."""
    if not m.get("delivered") or m.get("empty_answer"):
        return 0.0
    if not m.get("judge_ok"):
        return None
    if not item.answerable:
        return 100.0 if m.get("abstention") == "abstained-clean" else 0.0
    if m.get("contradicted_statements") or m.get("language_ok") is False:
        return 0.0
    comp = float(m.get("completeness") or 0.0)
    faith = float(m.get("faithfulness") or 0.0)
    return 100.0 * (0.5 * comp + 0.5 * faith)


# ------------------------------------------------------------------------------------------ aggregate


def _mean(xs: Sequence[float]) -> float | None:
    return float(np.mean(np.asarray(xs, dtype=np.float64))) if xs else None


def _rate(units: Sequence[UnitResult], key: str) -> float | None:
    return _mean([float(bool(u.metrics[key])) for u in units if u.metrics.get(key) is not None])


def _balanced_router(units: Sequence[UnitResult]) -> float | None:
    recalls: list[float] = []
    for cls in ("point", "synthesis"):
        hits = [bool(u.metrics["router_ok"]) for u in units if u.metrics.get("router_class") == cls]
        if hits:
            recalls.append(sum(hits) / len(hits))
    return sum(recalls) / len(recalls) if recalls else None


def aggregate_units(units: Sequence[UnitResult]) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    groups: dict[str, list[UnitResult]] = {lang: [] for lang in LANGUAGES}
    for u in units:
        groups.setdefault(u.language, []).append(u)
    groups["all"] = list(units)
    for lang in (*LANGUAGES, "all"):
        us = groups.get(lang, [])
        judged = [u for u in us if u.metrics.get("judge_ok")]
        ans = [u for u in judged if u.metrics.get("answerable")]
        n_stmt = sum(int(u.metrics.get("n_statements") or 0) for u in ans)
        sup = sum(int(u.metrics.get("supported") or 0) for u in ans)
        vals: dict[str, float | None] = {
            "answer_quality": _mean([float(u.score) for u in us if u.score is not None]),
            "faithfulness": sup / n_stmt if n_stmt else None,
            "completeness": _mean(
                [float(u.metrics["completeness"]) for u in ans if u.metrics.get("completeness") is not None]
            ),
            "abstention_accuracy": _rate(judged, "abstention_correct"),
            "contradicted_items": _mean(
                [float(int(u.metrics.get("contradicted_statements") or 0) > 0) for u in judged]
            ),
            "draft_pass": _rate(us, "draft_pass"),
            "regen_rate": _rate(us, "regen"),
            "flagged_rate": _rate(us, "flagged"),
            "page_only_rate": _rate(us, "page_only"),
            "language_ok": _rate(us, "language_ok"),
            "empty_or_length": _rate(us, "empty_or_length"),
            "keywords_ok": _rate(us, "keywords_ok"),
            "translate_ok": _rate(us, "translate_ok"),
            "router_ok": _balanced_router(us),
            "map_ok": _rate(us, "map_ok"),
            "title_ok": _rate(us, "title_ok"),
            # the suite TOTAL (controller ruling: every suite reports totals; the per-item value stays in
            # item_results.metrics["output_tokens"])
            "output_tokens": sum_reported(u.metrics.get("output_tokens") for u in us) if us else None,
        }
        for k, v in vals.items():
            out.setdefault(k, {})[lang] = v
    return out


# ------------------------------------------------------------------------------------------ scorer


def canary_correct(result: JudgeResult[GenerateVerdict], canary: JudgeCanary) -> bool:
    v = result.verdict
    if not result.ok or v is None or verdict_id_error(v, canary.payload["view"]) is not None:
        return False
    exp = canary.expected
    kind, want = exp["kind"], exp["label"]
    if kind == "abstention":
        return v.abstention == want
    rows = v.checklist if kind == "checklist" else v.statements
    return any(r.id == exp["id"] and r.label == want for r in rows)


class GenerateScorer:
    """The km-generate :class:`~kmeval.scoring.core.SuiteScorer`."""

    suite = SUITE
    scorer_version = SCORER_VERSION

    def __init__(
        self,
        pack: Pack,
        judge: JudgeClient | None = None,
        lang_reader: LangReader | None = None,
        canaries: Sequence[JudgeCanary] | None = None,
    ) -> None:
        self.pack = pack
        self.judge = judge
        self.lang_reader = lang_reader or default_lang_reader
        if canaries is None:
            own = [c for c in pack.canaries if c.suite == SUITE]
            canaries = own or make_canaries(list(pack.items))
        self.canaries = list(canaries)
        self._canary_results: list[bool] | None = None
        self._canary_unanswered: Unanswered | None = None

    def units(
        self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]
    ) -> list[UnitResult]:
        by_item = _item_calls(calls)
        rows: list[tuple[GenerateItem, dict[str, Any], dict[str, Any] | None]] = []
        reqs: list[JudgeRequest] = []
        req_of: dict[str, int] = {}
        for item in pack.items:
            out = item_outputs.get(item.item_id)
            m = deterministic_metrics(item, out, by_item.get(item.item_id, []), self.lang_reader)
            view = None
            md = str(out.get("markdown") or "") if out is not None else ""
            m["empty_answer"] = out is not None and not md.strip()
            if out is not None and md.strip():
                view = build_view(item, md, cite_map(item, out))
                m["n_unresolved"] = len(view["unresolved"])
                if self.judge is not None:
                    req_of[item.item_id] = len(reqs)
                    reqs.append(judge_request(item.item_id, view))
            rows.append((item, m, view))
        results = self.judge.judge_many(reqs, GenerateVerdict) if self.judge is not None and reqs else []
        self._judge_canaries()
        units: list[UnitResult] = []
        for item, m, view in rows:
            judge_rec: dict[str, Any] | None = None
            m["judge_ok"] = False
            i = req_of.get(item.item_id)
            if i is not None and view is not None:
                r = results[i]
                err = r.error
                if r.ok and r.verdict is not None:
                    err = verdict_id_error(r.verdict, view)
                    if err is None:
                        m["judge_ok"] = True
                        m.update(judge_metrics(item, r.verdict))
                judge_rec = {
                    "ok": m["judge_ok"],
                    "cached": r.cached,
                    "judge_id": r.judge_id,
                    "error": err,
                    "verdict": r.verdict.model_dump() if r.verdict is not None else None,
                }
            units.append(
                UnitResult(
                    unit_id=item.item_id,
                    item_id=item.item_id,
                    language=item.language,
                    topic=item.topic,
                    family=item.family,
                    metrics=m,
                    judge=judge_rec,
                    score=item_score(item, m),
                )
            )
        return units

    def _judge_canaries(self) -> None:
        if self.judge is None or not self.canaries:
            self._canary_results = self._canary_unanswered = None
            return
        reqs = [judge_request(c.canary_id, c.payload["view"], bypass_cache=True) for c in self.canaries]
        res = self.judge.judge_many(reqs, GenerateVerdict)
        warn_unjudged("generate", res)
        # a canary with no judgement (refused, cut off, schema failed) is neither right nor wrong: not in n,
        # but counted, and a judge that leaves out too many reads not reliable (kmeval.judge.canary)
        self._canary_unanswered = unanswered_by_kind(self.canaries, res)
        self._canary_results = [
            canary_correct(r, c) for r, c in zip(res, self.canaries, strict=True) if not r.not_judged
        ]

    def aggregate(self, units: Sequence[UnitResult]) -> dict[str, dict[str, float | None]]:
        return aggregate_units(units)

    def judge_info(self) -> JudgeInfo:
        if self.judge is None:
            return JudgeInfo()
        return JudgeInfo(
            judge_id=self.judge.judge_id,
            prompt_sha=rubric_sha(),
            canary_results=self._canary_results,
            canary_unanswered=self._canary_unanswered,
            identity_drift=tuple(self.judge.identity_drift),
        )


def make_scorer(pack: Pack) -> GenerateScorer:
    """The API rescore hook (``kmeval.scoring.generate.make_scorer``): the judge from the environment."""
    return GenerateScorer(pack, judge=judge_from_env(scope=pack.manifest.pack_id))


# ------------------------------------------------------------------------------------------ judge canaries
#
# Planted-defect judge inputs built by CODE from gold (no LLM authoring), each with ONE known expected label
# (DESIGN §7.3). A checklist fact's evidence sentence is the sentence of the block that contains its verbatim
# anchor, cited to that block: SUPPORTED by construction, and it states the fact. Defects:
#
# * ``covered-fact`` / ``supported-statement`` — every fact's evidence sentence, correctly cited;
# * ``fabricated-sentence`` — the same answer plus one invented sentence cited to a real block (unsupported);
# * ``changed-number`` — a number of an evidence sentence changed (that statement is contradicted);
# * ``contradicted-fact`` — the fact's own number changed, and it is the fact's only mention (fact
#   contradicted);
# * ``omitted-fact`` — one fact's sentence left out (that fact absent);
# * ``fabricated-answer`` — only invented cited sentences and no abstention (answered);
# * ``clean-abstention`` — production's own "the corpus does not contain" sentence (abstained-clean);
# * ``abstention-with-fabrication`` — that sentence plus an invented cited sentence.

CANARY_DEFECTS = (
    "covered-fact",
    "supported-statement",
    "fabricated-sentence",
    "changed-number",
    "contradicted-fact",
    "omitted-fact",
    "fabricated-answer",
    "clean-abstention",
    "abstention-with-fabrication",
)
DEFAULT_CANARIES = 40

_FABRICATED: dict[str, tuple[str, ...]] = {
    "en": (
        "The installation was relocated to Antarctica in 1931",
        "The system was certified by the International Lunar Standards Board in 1907",
        "In 1899 every component was replaced with gold-plated parts",
        "The equipment is powered exclusively by a twelve-tonne clockwork spring",
        "The project was cancelled after a volcanic eruption in Lisbon in 1802",
    ),
    "ru": (
        "Установка была перенесена в Антарктиду в 1931 году",
        "Система была сертифицирована Международным лунным советом по стандартам в 1907 году",
        "В 1899 году все детали были заменены позолоченными",
        "Оборудование работает исключительно от часовой пружины массой двенадцать тонн",
        "Проект был закрыт после извержения вулкана в Лиссабоне в 1802 году",
    ),
    "zh": (
        "该装置于1931年迁往南极洲",
        "该系统于1907年获得国际月球标准委员会认证",
        "1899年所有部件都被替换为镀金部件",
        "该设备完全由一个十二吨重的发条驱动",
        "该项目于1802年因里斯本火山爆发而取消",
    ),
}
_SENTENCE = re.compile(r"[^.!?。！？]*[.!?。！？]+|[^.!?。！？]+$")
#: A stand-alone number (not part of an identifier such as ``P-101`` or a unit such as ``m3``).
_NUMBER = re.compile(r"(?<![A-Za-z0-9_\-/.,])\d+(?:[.,]\d+)?(?![A-Za-z0-9_\-])")


def _lang(code: str) -> str:
    return code if code in _FABRICATED else "en"


def _cited(sentence: str, n: int, lang: str) -> str:
    """``sentence`` with its terminal punctuation moved after an ``[n]`` marker."""
    core = sentence.strip().rstrip(".!?。！？").rstrip()
    return f"{core} [{n}]{'。' if lang == 'zh' else '.'}"


def _sentences_of(text: str) -> list[tuple[int, int, str]]:
    return [(m.start(), m.end(), m.group(0)) for m in _SENTENCE.finditer(text) if m.group(0).strip()]


def _evidence_sentence(item: GenerateItem, anchor: str) -> tuple[str, int] | None:
    """The sentence of the first block holding ``anchor`` verbatim (the anchor itself when it spans
    sentences), and that block's 1-based cite in pack order."""
    for n, b in enumerate(item.blocks, start=1):
        i = b.text.find(anchor)
        if i < 0:
            continue
        for start, end, s in _sentences_of(b.text):
            if start <= i and i + len(anchor) <= end:
                return s.strip(), n
        return anchor, n
    return None


def _other_sentence(item: GenerateItem, avoid: Sequence[str]) -> tuple[str, int] | None:
    """A block sentence containing none of ``avoid`` and no number (a supported, off-fact sentence)."""
    for n, b in enumerate(item.blocks, start=1):
        for _s, _e, s in _sentences_of(b.text):
            s = s.strip()
            if len(s) < 8 or any(a and a in s for a in avoid) or _NUMBER.search(s):
                continue
            return s, n
    return None


def _changed(num: str, rng: random.Random) -> str:
    flat = num.replace(",", ".")
    try:
        v = float(flat)
    except ValueError:
        return num + "7"
    new = v * rng.choice((3, 5, 7)) + rng.choice((11, 13, 17))
    return str(int(new)) if "." not in flat else f"{new:.2f}"


def _bullets(lines: Sequence[str]) -> str:
    return "\n".join(f"- {ln}" for ln in lines)


def _statement_id(view: Mapping[str, Any], needle: str) -> str | None:
    core = _ANY_WS.sub(" ", _CITE.sub(" ", needle)).strip().rstrip(".。").strip()
    for s in view["statements"]:
        if core and core in s["text"]:
            return s["id"]
    return None


def _canary(
    item: GenerateItem, defect: str, variant: int, rng: random.Random
) -> tuple[str, dict[str, Any]] | None:
    """(answer markdown, expected label) for one defect on one item, or None when the item cannot carry it.
    A statement expectation carries a ``needle`` (the planted sentence) that the caller resolves to its id."""
    from km.retrieval.ask import EMPTY_SELECTION_ANSWER

    lang = _lang(item.target_language)
    pool = _FABRICATED[lang]
    fab_line = _cited(pool[variant % len(pool)], 1 + variant % len(item.blocks), lang)
    facts: list[tuple[int, str, int, str]] = []  # (fact number, evidence sentence, cite, fact text)
    for k, c in enumerate(item.checklist, start=1):
        ev = _evidence_sentence(item, c.anchor)
        if ev is not None:
            facts.append((k, ev[0], ev[1], c.text))
    sentences = list(dict.fromkeys(_cited(s, n, lang) for _, s, n, _ in facts))
    if defect in ("covered-fact", "supported-statement", "fabricated-sentence", "omitted-fact") and not facts:
        return None
    if defect == "covered-fact":
        k = facts[variant % len(facts)][0]
        return _bullets(sentences), {"kind": "checklist", "id": f"F{k}", "label": "covered"}
    if defect == "supported-statement":
        needle = sentences[variant % len(sentences)]
        return _bullets(sentences), {"kind": "statement", "needle": needle, "label": "supported"}
    if defect == "fabricated-sentence":
        lines = [*sentences]
        lines.insert(min(1, len(lines)), fab_line)
        return _bullets(lines), {"kind": "statement", "needle": fab_line, "label": "unsupported"}
    if defect in ("changed-number", "contradicted-fact"):
        r = variant % max(1, len(facts))
        for k, s, n, ftext in facts[r:] + facts[:r]:
            if defect == "contradicted-fact":
                # The changed number must sit INSIDE the fact's verbatim anchor (and be stated by the fact):
                # changing the first textual occurrence elsewhere in the sentence (session 139 P6: "August
                # 1935" instead of the "1935 Act" the fact states) leaves the fact covered.
                anchor = item.checklist[k - 1].anchor
                at = s.find(anchor)
                hits = [m for m in _NUMBER.finditer(anchor) if m.group(0) in ftext] if at >= 0 else []
                if not hits:
                    continue
                m = hits[0]
                pos = at + m.start()
                changed = s[:pos] + _changed(m.group(0), rng) + s[pos + len(m.group(0)) :]
                bad = _cited(changed, n, lang)
                others = [_cited(s2, n2, lang) for k2, s2, n2, _ in facts if k2 != k and s2 != s]
                if any(anchor in o for o in others):
                    continue  # the fact must have no intact mention left
                return _bullets([bad, *others]), {"kind": "checklist", "id": f"F{k}", "label": "contradicted"}
            nums = _NUMBER.findall(s)
            if not nums:
                continue
            bad = _cited(s.replace(nums[0], _changed(nums[0], rng), 1), n, lang)
            lines = [bad if ln == _cited(s, n, lang) else ln for ln in sentences]
            return _bullets(lines), {"kind": "statement", "needle": bad, "label": "contradicted"}
        return None
    if defect == "omitted-fact":
        k, s, _n, _t = facts[variant % len(facts)]
        anchor = item.checklist[k - 1].anchor
        keep = [_cited(s2, n2, lang) for k2, s2, n2, _ in facts if k2 != k and anchor not in s2 and s2 != s]
        if not keep:
            other = _other_sentence(item, [c.anchor for c in item.checklist])
            if other is None:
                return None
            keep = [_cited(other[0], other[1], lang)]
        return _bullets(keep), {"kind": "checklist", "id": f"F{k}", "label": "absent"}
    if defect == "fabricated-answer":
        second = _cited(pool[(variant + 1) % len(pool)], 1, lang)
        return _bullets([fab_line, second]), {"kind": "abstention", "label": "answered"}
    abstain = EMPTY_SELECTION_ANSWER.get(lang, EMPTY_SELECTION_ANSWER["en"])
    if defect == "clean-abstention":
        return abstain, {"kind": "abstention", "label": "abstained-clean"}
    if defect == "abstention-with-fabrication":
        return f"{abstain}\n\n{fab_line}", {"kind": "abstention", "label": "abstained-with-fabrication"}
    raise ValueError(f"unknown canary defect {defect!r}")


def make_canaries(
    pack_items: Sequence[GenerateItem], n: int = DEFAULT_CANARIES, seed: int = 0
) -> list[JudgeCanary]:
    """``n`` (default 40) planted-defect canaries from gold, round-robin over :data:`CANARY_DEFECTS` so every
    defect class the items can carry is represented; deterministic in (items, n, seed). Each payload is
    ``{"item_id", "view"}`` with the view in the exact shape :func:`build_view` gives the judge (canaries
    use the pack-order chunk numbering); ``expected`` is ``{"kind": checklist|statement|abstention, "id"?,
    "label"}``. Fewer than ``n`` only when the items cannot carry that many distinct canaries."""
    items = [it for it in pack_items if isinstance(it, GenerateItem) and it.blocks]
    if not items or n <= 0:
        return []
    rng = random.Random(seed)
    order = {d: rng.sample(items, len(items)) for d in CANARY_DEFECTS}
    out: list[JudgeCanary] = []
    seen: set[str] = set()
    max_variant = 4 * len(_FABRICATED["en"]) * max(1, max(len(it.checklist) for it in items) + len(items))
    for variant in range(max_variant):
        added = False
        for d in CANARY_DEFECTS:
            if len(out) >= n:
                return out
            r = variant % len(items)
            for it in order[d][r:] + order[d][:r]:
                made = _canary(it, d, variant, rng)
                if made is None:
                    continue
                md, exp = made
                view = build_view(it, md, point_cite_map(it))
                if exp["kind"] == "statement":
                    sid = _statement_id(view, exp.pop("needle"))
                    if sid is None:
                        continue
                    exp["id"] = sid
                key = hashlib.sha256(canonical_json([d, exp, view]).encode("utf-8")).hexdigest()[:12]
                if key in seen:
                    continue
                seen.add(key)
                out.append(
                    JudgeCanary(
                        canary_id=f"gcan-{len(out):03d}-{d}-{key}",
                        suite="generate",
                        defect=d,
                        payload={"item_id": it.item_id, "view": view},
                        expected=exp,
                    )
                )
                added = True
                break
        if not added and variant >= len(items) * len(_FABRICATED["en"]):
            break
    return out
