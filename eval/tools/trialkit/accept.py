"""ACCEPTANCE of the three seats' records (card 2.6, 2.8): code, no model.

THE LEVEL OF A REFUSAL (2.6): a quote that cannot be located (oi791s1.author.locate_quote_cf: exact, then whitespace
and format codepoints tolerated; the stored quote is the EXACT slice of the source) or that fails its kept canon span,
or whose normalised length is outside QUOTE_CHARS, removes that evidence ENTRY; a fact left with no entry is removed;
a question left under the floors (Q7, Q8) is refused as a recorded outcome and the next seed takes its place.

THE KEY of an evidence entry is (raw sha256, the exact quote). The canon span, the passage reference and the source kind
ride along as CONVENIENCE for the kept K0 canon only (EVAL.35: never joined across the reset).

RECONCILE decides by reference (EVAL.12: no criterion needs a model to reproduce free text): its record names refs,
enums and booleans, never a quote; the gold is assembled here from the two authors' located entries."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import const as C
from .util import is_han, latin_script

CanonOf = Callable[[str], "str | None"]


def normalise(text: str) -> str:
    from oi791s1 import seedq

    return seedq.normalise(text)


def locate(source_text: str, quote: str) -> tuple[int, int, bool] | None:
    from oi791s1 import author

    return author.locate_quote_cf(source_text, quote)


def make_entry(
    source: Mapping[str, Any], quote: Any, canon_of: CanonOf, kind: str, ref: str
) -> tuple[dict[str, Any] | None, str]:
    """One evidence entry from a quote of ``source`` ({text, char_start (its canon offset), doc_sha256, language}).
    Returns (entry, "ok") or (None, the entry's refusal reason)."""
    if not isinstance(quote, str) or not quote.strip():
        return None, "empty_quote"
    text = str(source["text"])
    loc = locate(text, quote)
    if loc is None:
        return None, "quote_not_located"
    i, j, relocated = loc
    piece = text[i:j]
    a = int(source["char_start"]) + i
    b = int(source["char_start"]) + j
    sha = str(source["doc_sha256"])
    canon = canon_of(sha)
    if canon is None or canon[a:b] != piece:
        return None, "span_fails_canon"
    n = len(normalise(piece))
    if not C.QUOTE_CHARS[0] <= n <= C.QUOTE_CHARS[1]:
        return None, "quote_length"
    return (
        {
            "raw_sha256": sha,
            "quote": piece,
            "canon_char_start": a,
            "canon_char_end": b,
            "passage_ref": f"{sha}:{int(source['char_start'])}",
            "source_kind": kind,
            "source_ref": ref,
            "language": source.get("language"),
            "relocated": bool(relocated),
        },
        "ok",
    )


def _facts(
    facts_in: Any,
    sources: Mapping[str, tuple[str, Mapping[str, Any]]],
    canon_of: CanonOf,
    prefix: str,
    stats: Counter[str],
) -> list[dict[str, Any]] | None:
    """Facts with located entries; None when the list is malformed. ``sources`` {ref: (kind, source)}; a fact's source
    names its ref as ``passage_id`` or ``window_id``."""
    if not isinstance(facts_in, list):
        return None
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fx in facts_in:
        if not isinstance(fx, Mapping) or not isinstance(fx.get("statement"), str):
            return None
        fid = str(fx.get("fact_id") or "")
        if not fid or fid in seen or not isinstance(fx.get("core"), bool):
            return None
        seen.add(fid)
        ev: list[dict[str, Any]] = []
        for s in fx.get("sources") or []:
            if not isinstance(s, Mapping):
                stats["entry_removed:malformed"] += 1
                continue
            ref = s.get("passage_id") if s.get("passage_id") is not None else s.get("window_id")
            if ref is None or str(ref) not in sources:
                stats["entry_removed:unknown_source"] += 1
                continue
            kind, src = sources[str(ref)]
            e, why = make_entry(src, s.get("quote"), canon_of, kind, str(ref))
            if e is None:
                stats[f"entry_removed:{why}"] += 1
                continue
            stats["entries_relocated" if e["relocated"] else "entries_exact"] += 1
            ev.append(e)
        if not ev:
            stats["fact_removed"] += 1
            continue
        out.append(
            {
                "ref": f"{prefix}:{fid}",
                "statement": fx["statement"],
                "core": fx["core"],
                "disagreement": bool(fx.get("disagreement", False)),
                "evidence": ev,
            }
        )
    return out


def floors(
    cls: str, facts: Sequence[Mapping[str, Any]], family_of: Callable[[str], str]
) -> str | None:
    """Q7 and Q8 on one question's facts: None when they hold, else the floor that fails."""
    core = sum(1 for f in facts if f["core"])
    if not C.CORE_FACTS[0] <= core <= C.CORE_FACTS[1]:
        return "core_facts"
    if len(facts) > C.MAX_FACTS:
        return "max_facts"
    if cls == "entity":
        refs = {e["passage_ref"] for f in facts for e in f["evidence"]}
        if len(refs) < C.ENTITY_MIN_PASSAGES:
            return "entity_passages"
    else:
        fams = {family_of(e["raw_sha256"]) for f in facts for e in f["evidence"]}
        if len(fams) < C.BROAD_MIN_FAMILIES:
            return "broad_families"
    return None


def terms_of(spellings: Any, seed_text_norm: str, stats: Counter[str]) -> list[str] | None:
    """The sweep's terms from the AUTHOR's spellings: normalised, de-duplicated, at least TERM_MIN_CHARS (2 for Han),
    at most SPELLINGS_MAX in record order. A found (not proposed) spelling the seed does not show is kept and counted."""
    if not isinstance(spellings, list):
        return None
    out: list[str] = []
    for sp in spellings:
        if not isinstance(sp, Mapping) or not isinstance(sp.get("term"), str):
            return None
        t = normalise(sp["term"])
        if not t or t in out:
            continue
        if len(t) < (C.TERM_MIN_CHARS_HAN if is_han(t) else C.TERM_MIN_CHARS):
            stats["term_too_short"] += 1
            continue
        if not sp.get("proposed") and t not in seed_text_norm:
            stats["term_found_not_in_seed"] += 1
        stats["terms_proposed" if sp.get("proposed") else "terms_found"] += 1
        out.append(t)
    return out[: C.SPELLINGS_MAX]


def accept_author(
    out: Mapping[str, Any],
    seed: Mapping[str, Any],
    canon_of: CanonOf,
    family_of: Callable[[str], str],
    *,
    item: str,
    stats: Counter[str] | None = None,
    doc_language: Mapping[str, str | None] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """One AUTHOR record -> (the accepted question record, "accepted") or (None, its outcome class). With
    ``doc_language`` a CORE fact without first-class-language evidence is EXTRA before the floors (r1 m-3)."""
    st = stats if stats is not None else Counter()
    cls = str(seed["class"])
    if "refused" in out:
        r = out.get("refused")
        return None, (f"refused:{r}" if r in C.REFUSAL_CLASSES else "malformed:refusal_class")
    if out.get("class") != cls:
        return None, "malformed:class"
    q = out.get("question")
    if not isinstance(q, str) or not q.strip():
        return None, "malformed:question"
    if out.get("shape") not in C.SHAPES[cls]:
        return None, "malformed:shape"
    if not isinstance(out.get("subject"), str) or not str(out["subject"]).strip():
        return None, "malformed:subject"
    if not latin_script(q, C.QUESTION_LATIN_SHARE):
        return None, "question_not_english"
    seed_norm = " \n ".join(normalise(str(p["text"])) for p in seed["passages"])
    terms = terms_of(out.get("spellings"), seed_norm, st)
    if terms is None:
        return None, "malformed:spellings"
    if not terms:
        return None, "no_valid_spelling"
    sources = {str(p["passage_id"]): ("seed", p) for p in seed["passages"]}
    facts = _facts(out.get("facts"), sources, canon_of, "A", st)
    if facts is None:
        return None, "malformed:facts"
    if doc_language is not None:
        demote_core(facts, doc_language, st)
    why = floors(cls, facts, family_of)
    if why is not None:
        return None, f"under_floor:{why}"
    return (
        {
            "item_id": item,
            "seed_key": seed["seed_key"],
            "class": cls,
            "cell": seed["cell"],
            "language_pair": f"en>{seed['cell']}",
            "shape": out["shape"],
            "question": q,
            "subject": out["subject"],
            "terms": terms,
            "facts": facts,
        },
        "accepted",
    )


def accept_second(
    out: Mapping[str, Any],
    seed: Mapping[str, Any],
    pool: Sequence[Mapping[str, Any]],
    canon_of: CanonOf,
    *,
    stats: Counter[str] | None = None,
) -> tuple[list[dict[str, Any]] | None, dict[str, str] | None, str]:
    """One SECOND record -> (its located facts, {window id: disposition}, "accepted") or (None, None, a structural
    outcome: the shard is re-dispatched). Every rendered window needs exactly one disposition of the closed set."""
    st = stats if stats is not None else Counter()
    wins = out.get("windows")
    if not isinstance(wins, list):
        return None, None, "malformed:windows"
    disp: dict[str, str] = {}
    for w in wins:
        if not isinstance(w, Mapping) or w.get("disposition") not in C.SECOND_DISPOSITIONS:
            return None, None, "malformed:disposition"
        wid = str(w.get("window_id"))
        if wid in disp:
            return None, None, "malformed:disposition_twice"
        disp[wid] = str(w["disposition"])
    if sorted(disp) != sorted(str(w["window_id"]) for w in pool):
        return None, None, "malformed:dispositions_not_one_a_window"
    sources: dict[str, tuple[str, Mapping[str, Any]]] = {
        str(p["passage_id"]): ("seed", p) for p in seed["passages"]
    }
    sources.update({str(w["window_id"]): ("pool", w) for w in pool})
    facts = _facts(out.get("facts"), sources, canon_of, "B", st)
    if facts is None:
        return None, None, "malformed:facts"
    quoted = {e["source_ref"] for f in facts for e in f["evidence"] if e["source_kind"] == "pool"}
    for wid, d in disp.items():
        if (d == "used") != (wid in quoted):
            st["disposition_inconsistent"] += 1
    for d in disp.values():
        st[f"window:{d}"] += 1
    return facts, disp, "accepted"


def demote_core(
    gold: list[dict[str, Any]], doc_language: Mapping[str, str | None], stats: Counter[str]
) -> None:
    """Review C.3: a CORE fact with no evidence entry in a document of the four first-class languages is EXTRA."""
    for f in gold:
        if f["core"] and not any(
            doc_language.get(str(e["raw_sha256"])) in C.CELLS for e in f["evidence"]
        ):
            f["core"] = False
            stats["core_demoted_no_first_class_evidence"] += 1


def accept_reconcile(
    out: Mapping[str, Any], facts: Sequence[Mapping[str, Any]], *, stats: Counter[str] | None = None
) -> tuple[list[dict[str, Any]] | None, str]:
    """One RECONCILE record over ``facts`` (both authors', by ref) -> (the merged gold facts, "accepted"), or (None,
    "reconcile_drop:<reason>") for a dropped question, or (None, "malformed:...") (re-dispatch)."""
    st = stats if stats is not None else Counter()
    refs = [str(f["ref"]) for f in facts]
    by_ref = {str(f["ref"]): f for f in facts}
    if out.get("question") not in ("keep", "drop"):
        return None, "malformed:question_decision"
    decs = out.get("facts")
    if not isinstance(decs, list):
        return None, "malformed:facts"
    dec: dict[str, Mapping[str, Any]] = {}
    for d in decs:
        if (
            not isinstance(d, Mapping)
            or str(d.get("ref")) not in by_ref
            or str(d.get("ref")) in dec
        ):
            return None, "malformed:fact_ref"
        if d.get("decision") not in C.FACT_DECISIONS:
            return None, "malformed:fact_decision"
        dec[str(d["ref"])] = d
    if sorted(dec) != sorted(refs):
        return None, "malformed:not_one_decision_a_fact"
    for r, d in dec.items():
        if d["decision"] == "keep" and not isinstance(d.get("core"), bool):
            return None, "malformed:keep_without_core"
        if d["decision"] == "drop" and d.get("reason") not in C.FACT_DROP_REASONS:
            return None, "malformed:drop_reason"
        if d["decision"] == "merge":
            t = str(d.get("merge_into"))
            if t == r or t not in dec or dec[t]["decision"] != "keep":
                return None, "malformed:merge_target"
        st[f"fact:{d['decision']}" + (f":{d['reason']}" if d["decision"] == "drop" else "")] += 1
    # r1 m-6: an evidence ENTRY is named by its id (``<ref>#e<n>``, the render's); a kept fact may drop entries of
    # its own or of the facts merged into it whose quote does not carry it, never all of them
    owned = {
        r: {
            f"{x}#e{n}"
            for x in (
                r,
                *[
                    m
                    for m in refs
                    if dec[m]["decision"] == "merge" and str(dec[m]["merge_into"]) == r
                ],
            )
            for n in range(1, len(by_ref[x]["evidence"]) + 1)
        }
        for r in refs
        if dec[r]["decision"] == "keep"
    }
    dropped: set[str] = set()
    for r, d in dec.items():
        de = d.get("drop_entries", [])
        if de in (None, []):
            continue
        if d["decision"] != "keep" or not isinstance(de, list) or not set(map(str, de)) <= owned[r]:
            return None, "malformed:drop_entries"
        if set(map(str, de)) == owned[r]:
            return None, "malformed:keep_without_entries"
        dropped |= set(map(str, de))
        st["entries_dropped:quote_does_not_carry_it"] += len(set(de))
    if out["question"] == "drop":
        reason = out.get("question_reason")
        if reason not in C.QUESTION_DROP_REASONS:
            return None, "malformed:question_reason"
        return None, f"reconcile_drop:{reason}"
    gold: list[dict[str, Any]] = []
    for r in refs:
        if dec[r]["decision"] != "keep":
            continue
        merged = [
            m for m in refs if dec[m]["decision"] == "merge" and str(dec[m]["merge_into"]) == r
        ]
        ev: list[dict[str, Any]] = []
        seen: set[tuple[str, int, int]] = set()
        for src in (r, *merged):
            for n, e in enumerate(by_ref[src]["evidence"], 1):
                if f"{src}#e{n}" in dropped:
                    continue
                k = (e["raw_sha256"], e["canon_char_start"], e["canon_char_end"])
                if k not in seen:
                    seen.add(k)
                    ev.append(dict(e))
        gold.append(
            {
                "fact_id": f"g{len(gold) + 1}",
                "statement": by_ref[r]["statement"],
                "core": bool(dec[r]["core"]),
                "disagreement": bool(by_ref[r].get("disagreement", False)),
                "refs": [r, *merged],
                "authors": sorted({x.split(":", 1)[0] for x in (r, *merged)}),
                "evidence": ev,
            }
        )
    return gold, "accepted"
