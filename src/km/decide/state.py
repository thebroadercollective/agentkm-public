"""The drainer-side d3 inputs: built from the row's CARRIED state or RE-DERIVED from the store (DESIGN r1 §4).

Every builder checks the row's hook-time ``state_sha256`` against what it rebuilt; a mismatch raises
:class:`StateMismatch` (the row ends ``state_mismatch``, no d3 call). The returned text is what is SENT; its sha256
is stored as ``content_sha256``. Reads here run on the drainer's own connection, never on a production path.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from km.decide import sites as S


class StateMismatch(Exception):
    """The re-derived (or carried) input does not hash to what production saw. ``reason`` is a code."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class NoBuilder(Exception):
    """The site has no state builder in this build (figure_gate: the image state shape is unbuilt, review Q4)."""


@dataclass(frozen=True)
class Built:
    state: str
    content_sha256: str


#: Sites the drainer can build an input for. figure_gate is absent on purpose (review Q4).
BUILDABLE: frozenset[str] = frozenset(
    {"disambig", "support", "route_fallback", "query_lang", "subfloor_rel", "cite_precheck"}
)

#: How many characters of a candidate description / a passage the state shows (bounded request size).
DESCRIPTION_CHARS = 400
PASSAGE_CHARS = 4000


def _built(state: str) -> Built:
    return Built(state=state, content_sha256=S.sha256_hex(state))


def _carried(row: Mapping[str, Any]) -> dict[str, Any]:
    state = row.get("state")
    if not isinstance(state, Mapping):
        raise StateMismatch("state_missing")
    if S.sha256_hex(S.canonical_json(state)) != row.get("state_sha256"):
        raise StateMismatch("state_hash")
    return dict(state)


def render_disambig(state: Mapping[str, Any]) -> str:
    lines = [
        f"MENTION: {state.get('mention', '')}",
        f"CONTEXT: {state.get('context', '')}",
        "CANDIDATES:",
    ]
    for i, cand in enumerate(state.get("candidates") or [], start=1):
        desc = str(cand.get("description") or "")[:DESCRIPTION_CHARS]
        typ = str(cand.get("type") or "")
        lines.append(
            f"c{i}: {cand.get('name', '')}"
            + (f" ({typ})" if typ else "")
            + (f" — {desc}" if desc else "")
        )
    return "\n".join(lines)


#: The keys a support state carries (question support.verdict.v2). The row's ``state_sha256`` is the sha256 of the
#: canonical JSON of exactly this state, so it covers everything d3 is shown — the claim fields, the SECTION heading
#: and the display lines — and nothing else (production's outcome and ``production_detail`` are separate columns).
SUPPORT_STATE_KEYS: frozenset[str] = frozenset({"claim", "section", "lines"})


def render_support(state: Mapping[str, Any]) -> str:
    """The support input d3 is sent. RENDER PARITY with the incumbent judge (km.claims.support_judge.render_messages,
    R-143-61): the same SECTION line — the judged chunk's section path, ``(none)`` when it has none — above the same
    non-blank display lines, numbered from 0."""
    claim = state.get("claim") or {}
    fields = "; ".join(f"{k}: {v}" for k, v in sorted(claim.items()))
    section = str(state.get("section") or "")
    head = f"SECTION: {section}" if section else "SECTION: (none)"
    body = "\n".join(f"[{i}] {line}" for i, line in enumerate(state.get("lines") or []))
    return f"CLAIM: {fields}\n{head}\nPASSAGE:\n{body}"


def _query(conn: Any, trace_id: Any) -> str:
    q = conn.execute(
        text("SELECT query FROM km.retrieval_traces WHERE trace_id = CAST(:t AS uuid)"),
        {"t": str(trace_id)},
    ).scalar()
    if q is None:
        raise StateMismatch("trace_gone")
    return str(q)


def _chunk_text(conn: Any, chunk_id: Any) -> str:
    t = conn.execute(
        text("SELECT text FROM km.chunks WHERE chunk_id = CAST(:c AS uuid)"), {"c": str(chunk_id)}
    ).scalar()
    if t is None:
        raise StateMismatch("chunk_gone")
    return str(t)


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])\s+|\n+")


def cited_sentence(markdown: str, cite_id: Any) -> str | None:
    """The first sentence of ``markdown`` that carries the marker ``[cite_id]`` (None when none does)."""
    marker = f"[{cite_id}]"
    for sentence in _SENTENCE_SPLIT.split(markdown or ""):
        if marker in sentence:
            return sentence.strip()
    return None


def build(conn: Any, row: Mapping[str, Any]) -> Built:
    """The d3 input for one claimed row. Raises :class:`StateMismatch` or :class:`NoBuilder`."""
    site = str(row.get("site"))
    ids = row.get("subject_ids") or {}
    if site == "disambig":
        return _built(render_disambig(_carried(row)))
    if site == "support":
        state = _carried(row)
        # a v1 row (no section: written before R-143-61) is never asked the v2 question on an input it lacks
        if frozenset(state) != SUPPORT_STATE_KEYS:
            raise StateMismatch("state_shape")
        return _built(render_support(state))
    if site in ("route_fallback", "query_lang"):
        query = _query(conn, ids.get("trace_id"))
        if S.sha256_hex(S.canonical_json([query])) != row.get("state_sha256"):
            raise StateMismatch("state_hash")
        return _built(query)
    if site == "subfloor_rel":
        query = _query(conn, ids.get("trace_id"))
        chunk_id = str(ids.get("chunk_id"))
        pos = ids.get("position")
        got = conn.execute(
            text(
                "SELECT stages->'rerank'->CAST(:p AS int)->>'chunk_id' FROM km.retrieval_traces "
                "WHERE trace_id = CAST(:t AS uuid)"
            ),
            {"p": int(pos) if pos is not None else -1, "t": str(ids.get("trace_id"))},
        ).scalar()
        if got != chunk_id or S.sha256_hex(S.canonical_json([query, chunk_id])) != row.get(
            "state_sha256"
        ):
            raise StateMismatch("state_hash")
        passage = _chunk_text(conn, chunk_id)[:PASSAGE_CHARS]
        return _built(f"QUESTION: {query}\nPASSAGE: {passage}")
    if site == "cite_precheck":
        md = conn.execute(
            text("SELECT markdown FROM km.answers WHERE answer_id = CAST(:a AS uuid)"),
            {"a": str(ids.get("answer_id"))},
        ).scalar()
        if md is None:
            raise StateMismatch("answer_gone")
        cite_id, chunk_id = ids.get("cite_id"), str(ids.get("chunk_id"))
        expect = S.sha256_hex(S.canonical_json([S.sha256_hex(str(md)), str(cite_id), chunk_id]))
        if expect != row.get("state_sha256"):
            raise StateMismatch("state_hash")
        sentence = cited_sentence(str(md), cite_id)
        if sentence is None:
            raise StateMismatch("sentence_gone")
        passage = _chunk_text(conn, chunk_id)[:PASSAGE_CHARS]
        return _built(f"SENTENCE: {sentence}\nSOURCE: {passage}")
    raise NoBuilder(site)


def read_answer(site: str, qid: str, result: Any) -> dict[str, Any]:
    """The sink columns of one d3 answer: ``p``, a POSITIONAL ``answer`` label, ``label_mass``, ``argmax_is_label``.
    Never text: a yes/no answer is ``yes``/``no``, a choice is the option id (``c3``, ``none``, a language code)."""
    ans = result.answers[qid]
    if ans.type == "noul":
        p = ans.p_yes
        label = None if p is None else ("yes" if p >= 0.5 else "no")
    elif ans.type == "choice":
        label = ans.choice
        p = ans.probabilities.get(label) if label is not None else None
        if p is None:
            p = ans.confidence
    else:
        p = ans.score
        label = None
    return {
        "p": p,
        "answer": label,
        "label_mass": ans.label_mass,
        "argmax_is_label": ans.argmax_is_label,
    }
