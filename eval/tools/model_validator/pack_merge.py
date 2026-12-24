"""E6 Task 4c — deterministic merge of two blind label passes into ``labels-final.jsonl``.

Two Fable lanes label the same frozen pack without seeing each other (``labels-a.jsonl`` /
``labels-b.jsonl``). This module folds them into the ONE file a scorer may read, under the
D-IMPL-226 dispute rule: **a disagreement is EXCLUDED, never reconciled, and nothing is ever
relabelled.** No judgement is applied here — every decision is a byte comparison, so the merge
is reproducible and a reviewer can check it without re-reading the corpus.

Merge rules (``--rule``)
    ``exact``        - the original, pre-registered rule: only byte-identical anchors can agree.
    ``containment``  - the DEFAULT since the session-68 owner ruling (rule (b)). In addition to
                       exact agreement, a pass-A and a pass-B label on the same item whose
                       anchors are NOT byte-identical but where one anchor CONTAINS the other
                       (as a substring of the item text, at the same occurrence) merge into ONE
                       final label **when ``expected_polarity`` and
                       ``expected_value_raw_excludes_negation`` both agree**. The final anchor is
                       the SHORTER (minimal-predicate) anchor: the scorer's ``anchor_matches``
                       accepts anchor ⊆ quote, so the shorter anchor is the more permissive
                       binding and the less flattering-to-guess one. A containment pair whose
                       polarity or flag DISAGREES is still excluded, never reconciled; an
                       overlap that is not containment is still ``anchor-overlap``.

What survives (``labels-final.jsonl``)
    The labels where both passes independently produced the same ``expected_polarity`` and the
    same ``expected_value_raw_excludes_negation`` on the same item, with anchors that are either
    byte-identical (``merge_rule: "exact"``) or nested (``merge_rule: "containment"``, only
    under ``--rule containment``). Every final label records ``anchor_a``/``anchor_b`` (each
    pass's anchor as written) and ``merge_rule`` so the binding is auditable. The ``fact`` prose
    is free text and may differ; pass A's wording is kept and pass B's is recorded alongside as
    ``fact_b`` so the disagreement-in-wording stays visible rather than being silently dropped.

What is excluded (``labels-excluded.jsonl``, with the reason)
    ``uncertain``          - the label's anchor overlaps an anchor either pass flagged
                             uncertain. Highest precedence: doubt beats agreement.
    ``polarity-disagreement`` / ``flag-disagreement`` / ``polarity+flag-disagreement``
                           - same anchor, different call.
    ``anchor-overlap``     - the two passes anchored the same span differently and the anchors
                             merely STRADDLE each other (partial overlap, neither contains the
                             other) — or, under ``--rule exact``, differ at all. Not the same
                             label, so it cannot be counted as agreement; not independent
                             either, so it is not "one-sided".
    ``one-sided``          - only one pass produced a label on that span at all.
    ``duplicate-anchor``   - one pass emitted the same anchor twice on one item (degenerate
                             input; pairing would be arbitrary, so both go).

Zero-label items are still emitted with ``labels: []`` — an item that lost every label is a
real measurement result (it behaves as an extra control), and dropping the row would make the
pack's item count and the labels file disagree.

Note on ``uncertain`` in the OUTPUT: ``pack_common.split_labels`` excludes an ENTIRE item that
carries a non-empty ``uncertain`` block. The rule applied here is finer (only the labels whose
anchors overlap the uncertain span are excluded), so carrying the uncertain block onto an item
that still has surviving labels would silently delete those labels downstream. Therefore the
union of uncertain entries is written ONLY onto rows that ended with zero labels — where the
two rules agree — and every uncertain-caused exclusion is recorded in ``labels-excluded.jsonl``
with the labelling pass's note. The manifest carries the full uncertain union in prose.

CLI (this module owns its own entry point; ``__main__.py`` belongs to Task 1)::

    python -m model_validator.pack_merge --pack eval/packs/model-validator/polarity
    python -m model_validator.pack_merge --pack <dir> --rule exact   # the strict merge, verbatim
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

__all__ = [
    "DEFAULT_RULE",
    "EXCLUDED_NAME",
    "FINAL_NAME",
    "Interval",
    "RULES",
    "anchor_spans",
    "merge",
    "main",
    "write_merge",
]

FINAL_NAME = "labels-final.jsonl"
EXCLUDED_NAME = "labels-excluded.jsonl"

#: The two merge rules. ``exact`` is the originally pre-registered one and stays reproducible;
#: ``containment`` is the session-68 owner ruling (b) and is the default.
RULES = ("exact", "containment")
DEFAULT_RULE = "containment"

#: A half-open [start, end) character interval into the item text.
Interval = tuple[int, int]

#: The four fields that define label identity. ``fact`` is deliberately NOT one of them.
_IDENTITY = ("quote_anchor", "expected_polarity", "expected_value_raw_excludes_negation")


def _label_view(label: dict[str, Any]) -> dict[str, Any]:
    """The excluded-row projection of a label: identity fields plus the pass's prose."""
    view = {k: label.get(k) for k in _IDENTITY}
    view["fact"] = label.get("fact")
    return view


def anchor_spans(text: str, anchor: str) -> list[Interval]:
    """Every occurrence of ``anchor`` in ``text`` as a half-open interval.

    All occurrences, not just the first: an anchor that repeats must be treated as covering
    every place it could mean, so the overlap test errs toward exclusion.
    """
    if not anchor:
        return []
    spans: list[Interval] = []
    start = text.find(anchor)
    while start != -1:
        spans.append((start, start + len(anchor)))
        start = text.find(anchor, start + 1)
    return spans


def _overlaps(a: Sequence[Interval], b: Sequence[Interval]) -> bool:
    return any(x[0] < y[1] and y[0] < x[1] for x in a for y in b)


def _string_overlap(x: str, y: str) -> bool:
    """Text-free fallback: containment either way counts as overlap."""
    return bool(x) and bool(y) and (x in y or y in x)


class _Anchors:
    """Anchor -> spans for one item, with a graceful no-item-text fallback."""

    def __init__(self, text: str | None) -> None:
        self.text = text
        self._cache: dict[str, list[Interval]] = {}

    def spans(self, anchor: str) -> list[Interval]:
        if self.text is None:
            return []
        if anchor not in self._cache:
            self._cache[anchor] = anchor_spans(self.text, anchor)
        return self._cache[anchor]

    def overlap(self, x: str, y: str) -> bool:
        if x == y:
            return True
        if self.text is None:
            return _string_overlap(x, y)
        sx, sy = self.spans(x), self.spans(y)
        if not sx or not sy:  # an anchor that is not verbatim in the text
            return _string_overlap(x, y)
        return _overlaps(sx, sy)

    def contains(self, outer: str, inner: str) -> bool:
        """Is ``inner`` a substring of ``outer`` AND nested inside it at the same occurrence?

        String containment alone is not enough when an anchor repeats: the two passes must be
        pointing at the same place in the item, so an occurrence of ``inner`` has to fall inside
        an occurrence of ``outer``. With no item text the string test is all there is.
        """
        if not inner or not outer or inner not in outer:
            return False
        if self.text is None:
            return True
        so, si = self.spans(outer), self.spans(inner)
        if not so or not si:  # an anchor that is not verbatim in the text
            return True
        return any(o[0] <= i[0] and i[1] <= o[1] for o in so for i in si)

    def offset(self, anchor: str) -> int:
        """Sort key: first occurrence, or a large sentinel for a non-verbatim anchor."""
        spans = self.spans(anchor)
        return spans[0][0] if spans else 1_000_000


def _by_item(rows: Iterable[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in rows:
        item_id = str(row.get("item_id") or "")
        if item_id:
            out[item_id] = row
    return out


def _anchor_groups(row: dict | None) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for label in (row or {}).get("labels") or []:
        groups.setdefault(str(label.get("quote_anchor") or ""), []).append(dict(label))
    return groups


def _disagreement_reason(a: dict, b: dict) -> str:
    pol = a.get("expected_polarity") != b.get("expected_polarity")
    flag = bool(a.get("expected_value_raw_excludes_negation")) != bool(
        b.get("expected_value_raw_excludes_negation")
    )
    if pol and flag:
        return "polarity+flag-disagreement"
    return "polarity-disagreement" if pol else "flag-disagreement"


class _Record(NamedTuple):
    """One pairing decision. ``reason is None`` means agreement — the only thing that survives."""

    #: Sort key: the final anchor's first occurrence in the item text.
    offset: int
    #: The anchor the final label (or the excluded row) is filed under.
    anchor: str
    a_label: dict | None
    b_label: dict | None
    reason: str | None
    #: ``"exact"`` or ``"containment"``; meaningless when ``reason`` is not None.
    merge_rule: str = "exact"

    @property
    def anchors(self) -> tuple[str, ...]:
        """Every anchor this decision touches — what the uncertain test must run against.

        For a containment merge the final anchor is the shorter one, so testing only that would
        let an uncertain span covering the wider anchor slip past. Doubt beats agreement.
        """
        written = {str(x.get("quote_anchor") or "") for x in (self.a_label, self.b_label) if x}
        return tuple(sorted(written | {self.anchor}))


def _agrees(a_label: dict, b_label: dict) -> bool:
    """Do the two passes make the same CALL (polarity + flag)? Anchors are not consulted."""
    return a_label.get("expected_polarity") == b_label.get("expected_polarity") and bool(
        a_label.get("expected_value_raw_excludes_negation")
    ) is bool(b_label.get("expected_value_raw_excludes_negation"))


def _final_label(anchor: str, a_label: dict, b_label: dict, merge_rule: str) -> dict:
    """The surviving label: pass A's wording, pass B's recorded when it differs.

    ``anchor_a``/``anchor_b`` record each pass's anchor AS WRITTEN, so a containment merge is
    auditable — and re-derivable under ``--rule exact`` — from the final file alone.
    """
    label = {
        "fact": a_label.get("fact"),
        "quote_anchor": anchor,
        "expected_polarity": a_label.get("expected_polarity"),
        "expected_value_raw_excludes_negation": bool(
            a_label.get("expected_value_raw_excludes_negation")
        ),
        "anchor_a": str(a_label.get("quote_anchor") or ""),
        "anchor_b": str(b_label.get("quote_anchor") or ""),
        "merge_rule": merge_rule,
    }
    if b_label.get("fact") != a_label.get("fact"):
        label["fact_b"] = b_label.get("fact")
    return label


def _shorter_nested(anchors: _Anchors, a_anchor: str, b_anchor: str) -> str | None:
    """The SHORTER of two NESTED anchors, or None when neither contains the other.

    The shorter (minimal-predicate) anchor is the deliberate choice: `common.anchor_matches`
    accepts anchor ⊆ quote, so it is the more permissive binding and the less flattering one to
    guess. Equal-length anchors that differ cannot nest, so the choice is never a tie.
    """
    if anchors.contains(a_anchor, b_anchor):
        return b_anchor
    if anchors.contains(b_anchor, a_anchor):
        return a_anchor
    return None


def _item_records(
    a_row: dict | None,
    b_row: dict | None,
    anchors: _Anchors,
    uncertain: Sequence[dict],
    rule: str = DEFAULT_RULE,
) -> list[_Record]:
    """Pair one item's two passes into ordered decisions. Pure; no I/O, no judgement."""
    a_groups, b_groups = _anchor_groups(a_row), _anchor_groups(b_row)
    records: list[_Record] = []

    def add(
        anchor: str,
        a: dict | None,
        b: dict | None,
        reason: str | None,
        merge_rule: str = "exact",
    ) -> None:
        records.append(_Record(anchors.offset(anchor), anchor, a, b, reason, merge_rule))

    # 1. duplicate anchors inside one pass — pairing would be arbitrary, so both go.
    for groups, side in ((a_groups, "A"), (b_groups, "B")):
        for anchor in [k for k, v in groups.items() if len(v) > 1]:
            for label in groups.pop(anchor):
                a_side = label if side == "A" else None
                add(anchor, a_side, None if side == "A" else label, "duplicate-anchor")

    # 2. byte-identical anchors: exact agreement, or a same-anchor dispute.
    for anchor in sorted(set(a_groups) & set(b_groups)):
        a_label, b_label = a_groups.pop(anchor)[0], b_groups.pop(anchor)[0]
        agreed = _agrees(a_label, b_label)
        add(anchor, a_label, b_label, None if agreed else _disagreement_reason(a_label, b_label))

    # 3. leftovers: overlapping-but-not-identical pairs first, then true one-sided labels.
    #    Under rule (b) a NESTED pair on which both passes made the same call merges, filed under
    #    the shorter anchor; a nested pair that disagrees is excluded on the disagreement (never
    #    reconciled), and a merely straddling overlap stays `anchor-overlap` under either rule.
    b_order = sorted(b_groups, key=lambda x: (anchors.offset(x), x))
    paired_b: set[str] = set()
    for a_anchor in sorted(a_groups, key=lambda x: (anchors.offset(x), x)):
        match = next(
            (
                b_anchor
                for b_anchor in b_order
                if b_anchor not in paired_b and anchors.overlap(a_anchor, b_anchor)
            ),
            None,
        )
        if match is None:
            add(a_anchor, a_groups[a_anchor][0], None, "one-sided")
            continue
        paired_b.add(match)
        a_label, b_label = a_groups[a_anchor][0], b_groups[match][0]
        nested = _shorter_nested(anchors, a_anchor, match) if rule == "containment" else None
        if nested is None:
            add(a_anchor, a_label, b_label, "anchor-overlap")
        elif _agrees(a_label, b_label):
            add(nested, a_label, b_label, None, "containment")
        else:
            add(nested, a_label, b_label, _disagreement_reason(a_label, b_label))
    for b_anchor in b_order:
        if b_anchor not in paired_b:
            add(b_anchor, None, b_groups[b_anchor][0], "one-sided")

    # 4. uncertainty from EITHER pass beats every other outcome, agreement included.
    unc_anchors = [str(u.get("quote_anchor") or "") for u in uncertain]
    resolved: list[_Record] = [
        record._replace(reason="uncertain")
        if any(anchors.overlap(a, u) for a in record.anchors for u in unc_anchors if u)
        else record
        for record in records
    ]
    return sorted(resolved, key=lambda r: (r.offset, r.anchor))


def merge(
    a_rows: Sequence[dict],
    b_rows: Sequence[dict],
    *,
    item_texts: dict[str, str] | None = None,
    rule: str = DEFAULT_RULE,
) -> tuple[list[dict], list[dict], dict[str, Any]]:
    """Fold two blind passes into ``(final_rows, excluded_rows, stats)``.

    ``item_texts`` (``item_id -> text``, from ``pack.jsonl``) enables offset-based overlap and
    ordering. Without it the merge still runs, using anchor containment for overlap and the
    anchor string for ordering — deterministic either way.

    ``rule`` is ``"containment"`` (the session-68 owner ruling, default) or ``"exact"`` (the
    originally pre-registered byte-identical-anchor rule, kept reproducible). It is echoed into
    ``stats["rule"]`` so no scored artefact can be ambiguous about which merge produced it.
    """
    if rule not in RULES:
        raise ValueError(f"unknown merge rule {rule!r}; expected one of {', '.join(RULES)}")
    texts = item_texts or {}
    a_by_item, b_by_item = _by_item(a_rows), _by_item(b_rows)
    item_ids = sorted(set(a_by_item) | set(b_by_item) | set(texts))

    final_rows: list[dict] = []
    excluded_rows: list[dict] = []
    reasons: dict[str, int] = {}
    n_uncertain_union = 0

    for item_id in item_ids:
        a_row, b_row = a_by_item.get(item_id), b_by_item.get(item_id)
        anchors = _Anchors(texts.get(item_id))
        uncertain: list[dict] = [
            dict(u) for row in (a_row, b_row) for u in (row or {}).get("uncertain") or []
        ]
        n_uncertain_union += len(uncertain)

        labels: list[dict] = []
        for record in _item_records(a_row, b_row, anchors, uncertain, rule):
            a_label, b_label = record.a_label, record.b_label
            if record.reason is None and a_label is not None and b_label is not None:
                labels.append(_final_label(record.anchor, a_label, b_label, record.merge_rule))
                continue
            which = "A+B" if (a_label and b_label) else ("A" if a_label else "B")
            excluded_rows.append(
                {
                    "item_id": item_id,
                    "pass": which,
                    "reason": record.reason,
                    "a": _label_view(a_label) if a_label else None,
                    "b": _label_view(b_label) if b_label else None,
                }
            )
            reasons[str(record.reason)] = reasons.get(str(record.reason), 0) + 1

        final_rows.append(
            {
                "item_id": item_id,
                "kind": "polarity",
                "labels": labels,
                # See the module docstring: carried only where it cannot delete a survivor.
                "uncertain": [] if labels else uncertain,
            }
        )

    all_final = [label for row in final_rows for label in row["labels"]]
    stats = {
        "rule": rule,
        "n_items": len(item_ids),
        "n_labels_a": sum(len(r.get("labels") or []) for r in a_rows),
        "n_labels_b": sum(len(r.get("labels") or []) for r in b_rows),
        "n_final": len(all_final),
        "n_final_by_merge_rule": {
            name: sum(1 for label in all_final if label["merge_rule"] == name) for name in RULES
        },
        "n_final_by_polarity": dict(
            sorted(
                (p, sum(1 for label in all_final if label["expected_polarity"] == p))
                for p in {str(label["expected_polarity"]) for label in all_final}
            )
        ),
        "n_excluded": len(excluded_rows),
        "excluded_by_reason": dict(sorted(reasons.items())),
        "n_uncertain_union": n_uncertain_union,
        "n_items_zero_labels": sum(1 for r in final_rows if not r["labels"]),
    }
    return final_rows, excluded_rows, stats


def _write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_merge(pack_dir: Path | str, *, rule: str = DEFAULT_RULE) -> dict[str, Any]:
    """Merge ``labels-{a,b}.jsonl`` in ``pack_dir`` and write the two output files."""
    path = Path(pack_dir)
    items = _read_jsonl(path / "pack.jsonl")
    texts = {str(i["item_id"]): str(i.get("text") or "") for i in items}
    a_rows = _read_jsonl(path / "labels-a.jsonl")
    b_rows = _read_jsonl(path / "labels-b.jsonl")

    final_rows, excluded_rows, stats = merge(a_rows, b_rows, item_texts=texts, rule=rule)

    violations = [
        (r["item_id"], label["quote_anchor"])
        for r in final_rows
        for label in r["labels"]
        if label["quote_anchor"] not in texts.get(r["item_id"], "")
    ]
    stats["anchor_violations"] = len(violations)
    stats["anchor_violation_examples"] = violations[:5]

    _write_jsonl(path / FINAL_NAME, final_rows)
    _write_jsonl(path / EXCLUDED_NAME, excluded_rows)
    return stats


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m model_validator.pack_merge`` — its OWN entry point `m12`.

    Deliberately not a ``model_validator`` subcommand: this is a LABEL-LANE tool that merges two
    blind label passes into ``labels-final.jsonl``. It takes no arm, no run root and no bars,
    runs BEFORE any arm exists, and touches no model — putting it behind the tier CLI would put
    a pack-authoring step in the same namespace as the measurement tiers.
    """
    parser = argparse.ArgumentParser(
        prog="python -m model_validator.pack_merge",
        description="Merge two blind label passes into labels-final.jsonl (D-IMPL-226).",
    )
    parser.add_argument("--pack", required=True, help="pack directory")
    parser.add_argument(
        "--rule",
        choices=RULES,
        default=DEFAULT_RULE,
        help=(
            "containment (default, owner ruling S68): nested anchors merge when polarity and "
            "flag agree, filed under the shorter anchor. exact: byte-identical anchors only."
        ),
    )
    args = parser.parse_args(argv)
    stats = write_merge(args.pack, rule=args.rule)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 1 if stats["anchor_violations"] else 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(main())
