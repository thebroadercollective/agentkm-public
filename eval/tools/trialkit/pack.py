"""THE PACK of T (card 2.6) and THE CAPTURE LIST (3.1), written by code.

PACK ROW (text-bearing; local-only): item_id, class, cell, language_pair, shape, question, subject, terms, seed_key,
checklist [{fact_id, statement, core, disagreement, authors, evidence [{raw_sha256, quote, canon_char_start,
canon_char_end, k0_doc_id, passage_ref, source_kind, relocated, language}]}], records {author, second, reconcile:
shard ids}, sweep (the question's ledger, counts). THE PACK SHA256 is canonical: the rows sorted by item_id, each
serialised with sorted keys and no whitespace (C1: record order, key order and whitespace are irrelevant).

THE CAPTURE LIST (lane A's contract at s147-capture cdffd0151, eval/tools/convask/capture.py load_list): JSONL, one line
a question {item_id, question, class, language_pair}; no gold, no answer_language. Its order is
sha256("trial-t-list|" + item_id); its sha256 is the FILE's bytes (lane A's list_sha). THE THREE CANARY QUESTIONS, by
rule: the first entity question of that order, the first broad question, the first question whose pair is not en>en
and is not already chosen."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from . import const as C
from .util import Refused, canonical_json, hkey, sha_text

LIST_KEYS = C.LANE_A_LIST_KEYS
_LABEL = re.compile(C.LANE_A_LABEL_RE)


def pack_sha(rows: Sequence[Mapping[str, Any]]) -> str:
    return sha_text(
        "\n".join(canonical_json(r) for r in sorted(rows, key=lambda r: str(r["item_id"])))
    )


def pack_text(rows: Sequence[Mapping[str, Any]]) -> str:
    """The pack file: one canonical row a line, sorted by item_id."""
    return "".join(canonical_json(r) + "\n" for r in sorted(rows, key=lambda r: str(r["item_id"])))


def list_rows(pack: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The capture list's rows from the pack, in the list order. Refuses what lane A's loader would refuse."""
    ids = [str(r["item_id"]) for r in pack]
    if len(set(ids)) != len(ids):
        raise Refused("the pack holds an item id twice: no capture list is written")
    rows = []
    for r in pack:
        row = {
            "item_id": str(r["item_id"]),
            "question": r["question"],
            "class": r["class"],
            "language_pair": r["language_pair"],
        }
        if not row["item_id"] or C.LANE_A_UNIT_SEP in row["item_id"]:
            raise Refused("an item id is empty or carries lane A's unit separator")
        if not isinstance(row["question"], str) or not row["question"].strip():
            raise Refused("a question is empty")
        for k in ("class", "language_pair"):
            if not (isinstance(row[k], str) and _LABEL.fullmatch(row[k])):
                raise Refused(f"a {k} label is outside lane A's label pattern")
        rows.append(row)
    return sorted(rows, key=lambda r: hkey(C.LIST_SALT, r["item_id"]))


def list_text(pack: Sequence[Mapping[str, Any]]) -> str:
    return "".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in list_rows(pack)
    )


def canaries(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """The three canary item ids by rule, from the list rows in list order."""
    out: list[str] = []
    for pick in (
        lambda r: r["class"] == "entity",
        lambda r: r["class"] == "broad",
        lambda r: r["language_pair"] != "en>en",
    ):
        got = next((r["item_id"] for r in rows if pick(r) and r["item_id"] not in out), None)
        if got is None:
            raise Refused("the list holds no question for one canary rule")
        out.append(str(got))
    return out


def canary_items_text(ids: Sequence[str]) -> str:
    """m-2: the canary items for lane A's `run --items`: comma-joined, no space, no newline."""
    if any(not i or C.LANE_A_ITEMS_SEP in i or i != i.strip() for i in ids):
        raise Refused("a canary item id is empty, holds the items separator or white space")
    return C.LANE_A_ITEMS_SEP.join(ids)


def select_t(
    accepted: Mapping[str, Sequence[Mapping[str, Any]]], quotas: Mapping[str, int]
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """T: in each (class, cell) the first k fully accepted questions in draw order. ``accepted`` {class:cell: rows in
    order}. Returns (T, the shortfall a cell)."""
    t: list[dict[str, Any]] = []
    short: dict[str, int] = {}
    for cls in C.CLASSES:
        for cell in C.CELLS:
            k = int(quotas[cell])
            got = list(accepted.get(f"{cls}:{cell}", ()))[:k]
            t += [dict(r) for r in got]
            if len(got) < k:
                short[f"{cls}:{cell}"] = k - len(got)
    return t, short


def stale_keys(pack: Sequence[Mapping[str, Any]]) -> str:
    """eval/tools/pack_stale.py span keys of the convenience spans (doc id, span, text sha256): text-bearing NO, but
    kept under local-only beside the pack; the controller stamps the frame on K0 (EVAL.35)."""
    seen: set[tuple[str, int, int]] = set()
    out = []
    for r in pack:
        for f in r["checklist"]:
            for e in f["evidence"]:
                if not e.get("k0_doc_id"):
                    continue
                k = (str(e["k0_doc_id"]), int(e["canon_char_start"]), int(e["canon_char_end"]))
                if k in seen:
                    continue
                seen.add(k)
                out.append(
                    {
                        "key": "span",
                        "doc_id": k[0],
                        "char_start": k[1],
                        "char_end": k[2],
                        "text_sha256": sha_text(str(e["quote"])),
                    }
                )
    return "".join(json.dumps(x, sort_keys=True) + "\n" for x in out)
