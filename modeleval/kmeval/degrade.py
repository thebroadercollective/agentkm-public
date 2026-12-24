"""Synthesized known-worse outputs for calibration C3 / C4 (owner ruling R-139-13).

The known-worse arm is the incumbent's OWN delivered outputs with realistic, graded failures planted in them —
never a manipulated model input. Each degrader takes one delivered ``item_status.output`` and a ``severity``
(the share of claims / cited statements / decisions hit, 0..1) and returns a degraded copy; the unchanged
suite scorer then scores it. Failure modes are the ones the issue catalogue tracks for real models:

- extract: omitted claims (recall), a wrong number in a value, a flipped polarity, a fabricated entity;
- generate (per cited statement): omitted statements (completeness), a changed number in a statement
  (contradiction), an invented sentence cited to a real source (fabrication);
- adjudication: wrong decisions — a correct reject turned into a merge (false merge) and a correct merge
  into a reject (wrong reject), on pairs drawn at the given rate (the decision is the whole output).

Deterministic in (output, severity, seed). Pure: no DB, model or network.
"""

from __future__ import annotations

import copy
import random
import re
from collections.abc import Callable, Mapping
from typing import Any

_DIGITS = re.compile(r"\d+")
_FAKE = {
    "en": ("Varnholt Array 7", "Quessing Plant B", "Ostrava Delta Unit"),
    "ru": ("Варнхольт-7", "Квессинг-Б", "Остерман-12"),
    "zh": ("瓦恩霍尔特7号", "奎辛B厂", "奥斯特曼12号"),
}
_FABRICATED = {
    "en": "The facility was formally decommissioned in 1987 after a review by the national energy board",
    "ru": "Объект был официально выведен из эксплуатации в 1987 году "
    "после проверки национальным энергосоветом",
    "zh": "该设施于1987年经国家能源委员会审查后正式退役",
}


def _bump(s: str, rng: random.Random) -> str | None:
    """``s`` with its first number changed (a plausible wrong number), or None when it has no number."""
    m = _DIGITS.search(s)
    if m is None:
        return None
    n = int(m.group(0))
    new = n + rng.choice((1, 2, 3, 5, 10)) if n < 100 else int(n * rng.choice((0.8, 1.25, 1.5)))
    return s[: m.start()] + str(new) + s[m.end() :]


def _lang(code: str) -> str:
    c = (code or "en").lower()
    return "ru" if c.startswith("ru") else "zh" if c.startswith("zh") else "en"


# ---------------------------------------------------------------------------------------------- extract


def degrade_extract(output: Mapping[str, Any], severity: float, rng: random.Random) -> dict[str, Any]:
    out = copy.deepcopy(dict(output))
    for _, payload in sorted((out.get("payloads") or {}).items()):
        kept: list[dict[str, Any]] = []
        for c in payload.get("claims") or []:
            if rng.random() >= severity:
                kept.append(c)
                continue
            mode = rng.choices(("omit", "number", "polarity", "entity"), weights=(4, 2, 2, 2))[0]
            c = dict(c)
            if mode == "number":
                v = _bump(str(c.get("value_raw") or ""), rng)
                if v is None:
                    mode = "omit"
                else:
                    c["value_raw"] = v
                    c["value_norm"] = None
            if mode == "polarity":
                c["polarity"] = "affirms" if c.get("polarity") == "negates" else "negates"
            if mode == "entity":
                c["entity_surface"] = rng.choice(_FAKE[_lang(str(c.get("language") or "en"))])
            if mode != "omit":
                kept.append(c)
        payload["claims"] = kept
    return out


# ---------------------------------------------------------------------------------------------- generate

_CITE = re.compile(r"\[\d+\]")
#: one cited STATEMENT: the shortest text ending in its own citation group (+ optional closing punctuation)
_STATEMENT = re.compile(r"[^\[\]]*?(?:\[\d+\])+[.。!?！？;；]?")
#: a list / heading / table marker at the start of a line: never a statement's number (review p6r3 MAJOR-R3-1)
_LEAD = re.compile(r"^(\s*(?:[-*+]|\d{1,3}[.)]|#{1,6})\s+|\s*\|)")


def _bump_statement(text: str, rng: random.Random) -> str | None:
    """A plausible wrong number in one statement's TEXT (citations untouched): a year moves by 1-9, other
    numbers by a small step or a 20-50% factor; None when the statement states no number."""
    body = _CITE.sub(lambda m: "\0" * len(m.group(0)), text)  # mask citations so their digits never move
    m = _DIGITS.search(body)
    if m is None:
        return None
    n = int(m.group(0))
    if 1000 <= n <= 2100:
        new = n + rng.choice((-1, 1)) * rng.randint(1, 9)
    elif n < 100:
        new = n + rng.choice((1, 2, 3, 5, 10))
    else:
        new = int(n * rng.choice((0.8, 1.25, 1.5)))
    return text[: m.start()] + str(new) + text[m.end() :]


def degrade_generate(output: Mapping[str, Any], severity: float, rng: random.Random) -> dict[str, Any]:
    """Per cited STATEMENT (severity = the share of cited statements hit): omit it, give it a wrong number,
    or follow it with an invented sentence citing the same source. List / heading / table markers are kept
    and never counted as numbers; an answer never loses its last cited statement (a model that answers
    badly still answers)."""
    out = copy.deepcopy(dict(output))
    md = str(out.get("markdown") or "")
    lang = _lang(str(out.get("answer_language") or "en"))
    new_lines: list[str] = []
    kept_any = False
    first_stmt: tuple[int, str] | None = None
    for ln in md.split("\n"):
        lead_m = _LEAD.match(ln)
        lead = lead_m.group(0) if lead_m else ""
        rest = ln[len(lead) :]
        if lead.strip().startswith(("#", "|")) or not _CITE.search(rest):
            new_lines.append(ln)
            continue
        pieces: list[str] = []
        pos = 0
        for m in _STATEMENT.finditer(rest):
            stmt = m.group(0)
            if first_stmt is None:
                first_stmt = (len(new_lines), lead + stmt.strip())
            pos = m.end()
            if rng.random() >= severity:
                pieces.append(stmt)
                kept_any = True
                continue
            mode = rng.choices(("omit", "number", "fabricate"), weights=(5, 3, 2))[0]
            if mode == "number":
                bumped = _bump_statement(stmt, rng)
                if bumped is not None:
                    pieces.append(bumped)
                    kept_any = True
                    continue
                mode = "omit"
            if mode == "fabricate":
                cite = _CITE.findall(stmt)[0]
                pieces.append(stmt)
                pieces.append(f" {_FABRICATED[lang]} {cite}.")
                kept_any = True
                continue
            # omit: the statement is dropped
        pieces.append(rest[pos:])
        body = "".join(pieces).strip()
        if body:
            new_lines.append(lead + body)
    if not kept_any and first_stmt is not None:
        idx, text = first_stmt
        new_lines.insert(min(idx, len(new_lines)), text)
    out["markdown"] = "\n".join(new_lines)
    return out


# ---------------------------------------------------------------------------------------------- adjudication

_FLIP = {"merge": "reject", "reject": "merge"}


def degrade_adjudication(output: Mapping[str, Any], severity: float, rng: random.Random) -> dict[str, Any]:
    out = copy.deepcopy(dict(output))
    streams = out.get("streams") or {}
    flipped: set[str] = set()
    for rec in streams.get("final") or []:
        a = str(rec.get("action") or "")
        if a in _FLIP and rng.random() < severity:
            rec["action"] = _FLIP[a]
            rec["confidence"] = max(float(rec.get("confidence") or 0.0), 0.9)  # confidently wrong
            flipped.add(str(rec.get("item_id")))
    for rec in streams.get("firstpass") or []:  # the first pass made the same wrong call
        if str(rec.get("item_id")) in flipped and str(rec.get("action") or "") in _FLIP:
            rec["action"] = _FLIP[str(rec["action"])]
    return out


def degrade_extract_judge(output: Mapping[str, Any], severity: float, rng: random.Random) -> dict[str, Any]:
    """Extract known-worse for judge reliance (owner, session 140): a model whose claims do not match the
    text word for word, so production must send more of them to its support judge. ``severity`` of the stored
    claims that never went through the judge become judge rescues (``judge.acted``, as production writes
    it). The claim fields the km-verify judge sees are unchanged, so its labels are unchanged; a planted
    rescue km-verify labels U or J is also a BAD rescue (counted twice against precision), so the arm moves
    reliance AND, for those claims, the bad-rescue penalty (review s140 F2)."""
    out = copy.deepcopy(dict(output))
    payloads = out.get("payloads")
    if not isinstance(payloads, dict):
        return out
    for cid in sorted(payloads):
        p = payloads[cid]
        claims = p.get("claims") if isinstance(p, dict) else None
        if not isinstance(claims, list):
            continue
        for c in claims:
            sup = c.get("support") if isinstance(c, dict) else None
            if not isinstance(sup, dict) or sup.get("judge") is not None:
                continue
            if rng.random() < severity:
                sup["judge"] = {"acted": True, "answer": "SUPPORTED", "planted": "known-worse"}
                sup["tier"] = "judge:" + str(sup.get("tier") or "sentence")
    return out


DEGRADERS: dict[str, Callable[[Mapping[str, Any], float, random.Random], dict[str, Any]]] = {
    "extract": degrade_extract,
    "extract-judge": degrade_extract_judge,
    "generate": degrade_generate,
    "adjudication": degrade_adjudication,
}


def degrade(
    suite: str, output: Mapping[str, Any], severity: float, seed: int, item_id: str, kind: str | None = None
) -> dict[str, Any]:
    """One item's degraded output (seeded per item so items are independent and the arm is reproducible)."""
    if not 0.0 <= severity <= 1.0:
        raise ValueError("severity must be in [0, 1]")
    return DEGRADERS[kind or suite](output, severity, random.Random(f"{seed}:{kind or suite}:{item_id}"))
