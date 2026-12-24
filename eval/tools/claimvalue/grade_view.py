"""Lane CV — the BLIND, KIND-NEUTRAL grader view (PLAN rev 1.2 §C.2; the OI-532 fix, both halves). Pure; tested.

Input: one driver record's ``cv_blocks`` (every block the answer was OFFERED, with its OWN content — see driver.cv_block)
and the delivered markdown. Output: the unit a grader sees —

* only the blocks the ANSWER cites (``[n]`` markers), renumbered 1..k by first appearance; identical rendered text
  collapses onto one id; "[1][1]" collapses; a marker that resolves to nothing keeps a fresh id after the resolved ones
  (listed in ``unresolved``);
* a CHUNK renders as its text, a PAGE as the markdown the composer saw, a FACT ROW as its OWN content —
  "<entity> — <attribute>: <value> (reported by N documents). Supporting text: «quote»" (today's view ships the holding
  chunk's text, probe p05 (b));
* each tension callout pole marker ``[[claim:<id>]]`` becomes a cited entry "states <rendered value>. Supporting text:
  «pole claim quote»" and the marker in the answer text is replaced by its ``[k]``;
* ONE envelope for every kind: ``{"id": k, "source": <title>, "text": <text>}`` — no kind field (residual tell: a row's text
  shape; measured by :func:`kind_tells`, reported, never claimed away).

Nothing about the ARM enters the unit: the caller keeps the (unit id -> question, arm) registry.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

MARKER = re.compile(r"\[(\d+)\]")
POLE = re.compile(r"\[\[claim:([^\]\s]+)\]\]")
ADJ_DUP = re.compile(r"(\[(\d+)\])(?:\s*\[\2\])+")


def render_block(b: Mapping[str, Any]) -> str:
    kind = b.get("kind")
    if kind == "claim_row":
        docs = b.get("supporting_documents")
        docs_s = f" (reported by {docs} documents)" if docs else ""
        return f"{b.get('entity')} — {b.get('attribute')}: {b.get('value')}{docs_s}. Supporting text: «{b.get('quote') or ''}»"
    if kind == "pole":
        return f"states {b.get('value')}. Supporting text: «{b.get('quote') or ''}»"
    return str(b.get("text") or "")


def build_view(
    markdown: str, cv_blocks: Sequence[Mapping[str, Any]], poles: Sequence[Mapping[str, Any]] = ()
) -> dict[str, Any]:
    """-> {"answer": renumbered markdown, "cited": [{"id","source","text"}], "unresolved": [ids], "n_markers": int}."""
    by_cite = {int(b["cite_id"]): b for b in cv_blocks}
    by_pole = {str(p["claim_id"]): p for p in poles}
    text_to_id: dict[str, int] = {}
    cited: list[dict[str, Any]] = []
    old_to_new: dict[str, int] = {}
    unresolved_keys: list[str] = []

    def assign(key: str, block: Mapping[str, Any] | None) -> None:
        if key in old_to_new:
            return
        if block is None:
            unresolved_keys.append(key)
            return
        body = render_block(block)
        src = str(block.get("title") or block.get("source_title") or "")
        rendered = f"{src}\u0000{body}"
        if rendered in text_to_id:
            old_to_new[key] = text_to_id[rendered]
            return
        k = len(cited) + 1
        cited.append({"id": k, "source": src, "text": body})
        text_to_id[rendered] = k
        old_to_new[key] = k

    for m in re.finditer(rf"{MARKER.pattern}|{POLE.pattern}", markdown):
        if m.group(1) is not None:
            assign("n" + m.group(1), by_cite.get(int(m.group(1))))
        else:
            pole = by_pole.get(m.group(2))
            assign("p" + m.group(2), {**pole, "kind": "pole"} if pole is not None else None)
    nxt = len(cited) + 1
    for key in dict.fromkeys(unresolved_keys):
        old_to_new[key] = nxt
        nxt += 1
    answer = MARKER.sub(lambda m: f"[{old_to_new['n' + m.group(1)]}]", markdown)
    answer = POLE.sub(lambda m: f"[{old_to_new['p' + m.group(1)]}]", answer)
    answer = ADJ_DUP.sub(lambda m: m.group(1), answer)
    return {
        "answer": answer,
        "cited": cited,
        "unresolved": sorted({old_to_new[k] for k in unresolved_keys}),
        "n_markers": len(MARKER.findall(markdown)) + len(POLE.findall(markdown)),
    }


ROW_SHAPE = re.compile(r" — .+: .+\. Supporting text: «")


def kind_tells(views: Sequence[Mapping[str, Any]]) -> int:
    """How many units carry a row-shaped entry (the residual tell of a rows-ON unit) — reported per arm."""
    return sum(1 for v in views if any(ROW_SHAPE.search(c["text"]) for c in v["cited"]))
