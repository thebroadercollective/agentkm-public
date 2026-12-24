"""THE CHECK OF THE STORED RELATIONS (OI-1394, OI-1302): does the passage state the relation, this way round?

Extraction gives relations the passage does not state (a book "uses" its publisher), relations turned round, and two names
of one thing. After the passes and the relation step the extract stage asks the extraction model ONE question a passage about
all its relations (thinking off, a closed answer each) and writes the answer BESIDE the relation, in the staged extraction
(``payload.relations[i].check``):

    yes | other way | another relation | one thing | only together      what the passage says
    unread                                                              no usable answer, asked twice

THE LEVER ``[extraction].relation_check`` (km.toml only; ABSENT = "off"):

    off     nothing is asked, answers already stored are not read
    record  asked and stored; every relation goes on as before
    hold    asked and stored; ONLY "yes" goes on to resolve and relate (km.claims.staged_filters, the one view both read)

Nothing is deleted and nothing is turned round: a held relation stays in the extraction with its answer. ``km claims
release-relations`` brings held ones back, all or by kind, and queues ``relate``, which stores them (km.claims.relation_release).

WHICH WAY IT FALLS. Unread is NOT a yes: under "hold" it is held, and it is counted (documents.meta.extract_relation_check,
the ``claims.relation_check_unread`` alert, `km status`). An endpoint that is gone is no answer at all: the stage fails and
the job comes back, as on every other model call. A relation with NO mark (extracted before the check, or while it was
off) was never asked: it goes on as before and is counted as "not asked"; only a new extraction asks it.

"another relation" and "one thing" are kept for later use (a sixth kind; a lead for linking). "one thing" merges nothing.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from km.claims.entity_lint import clean_mint_surface
from km.common import gateway_ledger
from km.common.fanout import run_fanout
from km.common.llm import LLMEmptyAnswer, is_context_overflow_400, thinking_kwargs

#: ``[extraction].relation_check``. NOT in ``extract._EXT_DEFAULTS`` nor (while off) in km.toml: a key there would move the
#: call journal's inputs digest and kmeval's settings before anything changed (as ``unit_extract.QUOTE_LEVER``).
LEVER = "relation_check"
MODES = ("off", "record", "hold")
#: the key of the answer on a staged relation, and of the run's record in documents.meta
KEY = "check"
#: beside the answer: the audit id of the act that let a held relation through (km.claims.relation_release)
RELEASED = "check_released"
MARKER_KEY = "extract_relation_check"
UNREAD_CLASS = "claims.relation_check_unread"

YES = "yes"
ANSWERS = (YES, "other way", "another relation", "one thing", "only together")
UNREAD = "unread"
NOT_ASKED = "not asked"
#: the mark of a row relate refuses whatever it says (an unknown kind, an empty end, one name at both ends): never asked,
#: never held, so relate goes on refusing and counting it
REFUSED = "no relation"
#: relations a call; 12 is the size the check was measured with
PER_CALL = 12
SCHEMA_NAME = "km_relation_check"

PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "relation_check" / "v1.md"


def prompt_text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


PROMPT_SHA256: str = hashlib.sha256(prompt_text().encode("utf-8")).hexdigest()
VERSION: str = f"relation-check-v1+prompt-{PROMPT_SHA256[:8]}"

Triple = tuple[str, str, str]


class CheckLLM(Protocol):
    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str,
        max_tokens: int,
        temperature: float | None,
        extra_body: dict | None,
        read_timeout_s: float | None,
        max_retry_tokens: int | None,
    ) -> tuple[str, str | None, Any]: ...


def mode(ext: Mapping[str, Any]) -> str:
    """The lever, read strictly: a mistyped value refuses, it never reads as "off"."""
    got = ext.get(LEVER, "off")
    if not isinstance(got, str) or got not in MODES:
        raise ValueError(f"[extraction].{LEVER} must be one of {MODES}, got {got!r}")
    return got


# ------------------------------------------------------------------------------------------------------- the question
def _triple(r: Mapping[str, Any]) -> Triple | None:
    """What a relation says; None = relate refuses it anyway (an unknown kind, an empty end, one name at both ends)."""
    from km.claims.relate import (  # relate reads this module's view
        VALID_PREDICATES,
        same_key_self_loop,
    )

    s, o = (clean_mint_surface(r.get(k) or "") for k in ("subj_surface", "obj_surface"))
    if not s or not o or r.get("predicate") not in VALID_PREDICATES or same_key_self_loop(s, o):
        return None
    return s.casefold(), str(r["predicate"]), o.casefold()


def messages(chunk: Mapping[str, Any], rels: Sequence[Mapping[str, Any]]) -> list[dict]:
    """The passage stands before the relations: the calls of one passage share their beginning in the engine's cache."""
    lines = [
        f"[{i}] "
        + json.dumps(
            {
                "X": r["subj_surface"],
                "kind": r["predicate"],
                "Y": r["obj_surface"],
                "taken from": r.get("quote") or "",
            },
            ensure_ascii=False,
        )
        for i, r in enumerate(rels)
    ]
    body = (
        f"HEADING: {chunk.get('section') or '(none)'}\nPASSAGE:\n{chunk['text']}\nEND OF PASSAGE\nRELATIONS:\n"
        + "\n".join(lines)
    )
    return [{"role": "system", "content": prompt_text()}, {"role": "user", "content": body}]


def response_schema(n: int) -> dict[str, Any]:
    item = {
        "type": "object",
        "additionalProperties": False,
        "required": ["n", "answer"],
        "properties": {
            "n": {"type": "integer", "enum": list(range(n))},
            "answer": {"type": "string", "enum": list(ANSWERS)},
        },
    }
    answers = {"type": "array", "minItems": n, "maxItems": n, "items": item}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["answers"],
        "properties": {"answers": answers},
    }


def max_tokens_for(n: int) -> int:
    return 200 + 40 * n


def parse(text: str | None, n: int) -> list[str] | None:
    """The ``n`` answers in order, or None: one number missing, given twice or outside the closed set spoils the call."""
    try:
        rows = json.loads(text or "")["answers"]
        got = {row["n"]: row["answer"] for row in rows}
    except (ValueError, KeyError, TypeError):
        return None
    if len(rows) != n or set(got) != set(range(n)) or any(a not in ANSWERS for a in got.values()):
        return None
    return [got[i] for i in range(n)]


def _ask(
    llm: CheckLLM, ext: Mapping[str, Any], chunk: Mapping[str, Any], rels: Sequence[Mapping[str, Any]]
) -> tuple[list[str] | None, str]:  # fmt: skip
    """One call: (the answers, "") or (None, why there are none). An outage or a timeout propagates."""
    n = len(rels)
    body = {
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": SCHEMA_NAME, "schema": response_schema(n), "strict": True},
        },
        "cache": {"no-cache": True},
    }
    # the ledger's own form, so its class reads "extract:relcheck" (gateway_ledger.unit_class)
    unit = (
        f"{gateway_ledger.EXTRACT_UNIT_PREFIX}check:b0:n{n}:relcheck:s{int(chunk.get('seq') or 0)}"
    )
    try:
        with gateway_ledger.request_unit(unit):
            text, finish, stop = llm.generate_verbose(
                messages(chunk, rels),
                model=ext["endpoint"],
                max_tokens=max_tokens_for(n),
                temperature=0.0,
                extra_body={**body, **thinking_kwargs(False)},
                read_timeout_s=float(ext["llm_read_timeout_s"]),
                max_retry_tokens=max_tokens_for(n),
            )
    except LLMEmptyAnswer:
        return None, "length"
    except Exception as exc:  # noqa: BLE001 - only the window's own refusal is an answer that cannot come
        if is_context_overflow_400(exc):
            return None, "overflow"
        raise
    if finish == "length" or stop == "repetition_detected":
        return None, "length"
    got = parse(text, n)
    return got, "" if got is not None else "unparsable"


def check(
    llm: CheckLLM,
    ext: Mapping[str, Any],
    chunks: Iterable[Mapping[str, Any]],
    payloads: Mapping[Any, dict],
    *,
    k: int,
    heartbeat: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Ask about every relation of ``payloads`` (chunk id -> staged extraction) and write each answer beside it, in place.
    Returns the run's record: counts only. A relation given more than once in a passage (other quotes) is asked once."""
    calls: list[tuple[Mapping[str, Any], dict, list[tuple[Triple, Mapping[str, Any]]]]] = []
    n_relations = n_asked = 0
    by_id = {str(cid): p for cid, p in payloads.items()}
    for chunk in sorted(chunks, key=lambda c: int(c.get("seq") or 0)):
        payload = by_id.get(str(chunk["id"]))
        rows = (payload or {}).get("relations") or []
        n_relations += len(rows)
        first: dict[Triple, Mapping[str, Any]] = {}
        for r in rows:
            t = _triple(r)
            if t is not None:
                first.setdefault(t, r)
        todo = list(first.items())
        n_asked += len(todo)
        assert payload is not None or not todo
        calls += [(chunk, payload or {}, todo[i : i + PER_CALL]) for i in range(0, len(todo), PER_CALL)]  # fmt: skip

    def one(job: tuple[Mapping[str, Any], dict, list[tuple[Triple, Mapping[str, Any]]]]) -> tuple[list[tuple[str, str]], int]:  # fmt: skip
        """(answer or UNREAD, cause) for each relation of the call, and the calls it took."""
        chunk, _payload, part = job
        got, why = _ask(llm, ext, chunk, [r for _t, r in part])
        if got is not None:
            return [(a, "") for a in got], 1
        if len(part) == 1 and why != "overflow":
            got, why = _ask(llm, ext, chunk, [part[0][1]])  # once more, as it stands
            return ([(got[0], "")] if got is not None else [(UNREAD, why)]), 2
        if why == "overflow":  # the passage itself is too long: each alone would be, too
            return [(UNREAD, why)] * len(part), 1
        out, n = [], 1
        for pair in part:
            got, why = _ask(llm, ext, chunk, [pair[1]])
            out.append((got[0], "") if got is not None else (UNREAD, why))
            n += 1
        return out, n

    answers: Counter[str] = Counter()
    unread: Counter[str] = Counter()
    n_calls = 0
    done = run_fanout(calls, one, k=max(1, int(k)), on_tick=heartbeat, thread_name_prefix="km-relcheck")  # fmt: skip
    for (_chunk, payload, part), (got, n) in zip(calls, done, strict=True):
        n_calls += n
        by_triple = {t: a for (t, _r), (a, _why) in zip(part, got, strict=True)}
        for a, why in got:
            if a == UNREAD:
                unread[why] += 1
            else:
                answers[a] += 1
        for r in payload["relations"]:
            t = _triple(r)
            if t in by_triple:
                r[KEY] = by_triple[t]
    for p in payloads.values():
        for r in p.get("relations") or []:
            if _triple(r) is None:
                r[KEY] = REFUSED
    return {
        "mode": mode(ext),
        "prompt": VERSION,
        "relations": n_relations,
        "asked": n_asked,
        "calls": n_calls,
        "answers": {a: answers[a] for a in ANSWERS if answers[a]},
        "unread": dict(sorted(unread.items())),
        "by_kind": by_kind(payloads.items()),
    }


# ----------------------------------------------------------------------------------------------------------- the view
def holds(relation: Mapping[str, Any], cfg: Mapping[str, Any] | None) -> bool:
    """Does this staged relation stay out of km.relations? Only under "hold", and only one the check was asked about."""
    if mode((cfg or {}).get("extraction") or {}) != "hold":
        return False
    return relation.get(KEY, YES) not in (YES, REFUSED) and RELEASED not in relation


def held(staged: Iterable[tuple[Any, Mapping[str, Any]]], cfg: Mapping[str, Any] | None) -> set[tuple[str, int]]:  # fmt: skip
    """``(chunk id, position in the payload's relations)`` of every held relation (km.claims.staged_filters)."""
    if mode((cfg or {}).get("extraction") or {}) != "hold":
        return set()
    return {
        (str(cid), i)
        for cid, payload in staged
        for i, r in enumerate(payload.get("relations") or [])
        if holds(r, cfg)
    }


def counts(staged: Iterable[tuple[Any, Mapping[str, Any]]]) -> dict[str, int]:
    """How many staged relations carry which answer; one without a mark counts as "not asked"."""
    n: Counter[str] = Counter()
    for _cid, payload in staged:
        for r in payload.get("relations") or []:
            a = r.get(KEY, NOT_ASKED)
            n[a if a in (*ANSWERS, NOT_ASKED, REFUSED) else UNREAD] += 1
    return dict(n)


def by_kind(staged: Iterable[tuple[Any, Mapping[str, Any]]]) -> dict[str, dict[str, int]]:
    """:func:`counts` for each kind; a word that is no kind (relate refuses it) counts under "(other)"."""
    from km.claims.relate import VALID_PREDICATES  # relate reads this module's view

    kinds: dict[str, list[Mapping[str, Any]]] = {}
    for _cid, payload in staged:
        for r in payload.get("relations") or []:
            k = r.get("predicate")
            kinds.setdefault(k if k in VALID_PREDICATES else "(other)", []).append(r)
    return {k: counts([(None, {"relations": rs})]) for k, rs in sorted(kinds.items())}


def relate_counts(staged: Iterable[tuple[Any, Mapping[str, Any]]], cfg: Mapping[str, Any] | None) -> dict[str, int] | None:  # fmt: skip
    """For relate's record: how many relations of this run are held, went on unasked, or were never read; None unless
    the lever holds."""
    if mode((cfg or {}).get("extraction") or {}) != "hold":
        return None
    staged = list(staged)
    n = counts(staged)
    return {
        "held": len(held(staged, cfg)),
        "unread": n.get(UNREAD, 0),
        "not_asked": n.get(NOT_ASKED, 0),
        "released": sum(RELEASED in r for _c, p in staged for r in p.get("relations") or []),
    }
