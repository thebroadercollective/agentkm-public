"""Session 112 lane L-CAL (OI-516) — row 3: the relevance-labelling KIT for the "unanswerable" population.

PLAN: eval/reports/session-112/lanes/cal/PLAN.txt rev 2 (row 3). The pack's "unanswerable" means "no seed", not "absent
from the corpus" (PLAN P7): a topic_adjacent item's pool can hold a passage that answers it. This kit asks labellers one
blind question per (question, passage) record — does the passage answer the question, fully / partly / not at all — over
each unanswerable item's top-3 pool candidates, with three kinds of PLANTED controls:

  POS        an in-pool answerable item's best evidence-bearing candidate with its OWN question (expect fully/partly);
  NEG_OFF    an off_topic item's top candidate with a DIFFERENT answerable item's question (an easy negative);
  NEG_TOPIC  an answerable item's evidence passage with a DIFFERENT answerable item's question whose evidence sits in the
             SAME document, the passage overlapping none of that item's anchored spans (a topic-matched negative).

The lane BUILDS the kit; the CONTROLLER dispatches the labellers (LANE-RULES 17). Shards carry only
{rid, question, passage} (TEXT: local-only); the registry mapping rid -> kind/item/chunk is written OUTSIDE the shard
directory. ``fold`` reads the labels back: per-shard control agreement (a shard under ``--min-control-agreement`` is
VOID and must be re-labelled — a labeller-quality rule, not a reading), and U_clean = unanswerable items none of whose
labelled candidates reads fully/partly. The U_clean list feeds ``cal_readings.py --u-clean``. REPORT-ONLY.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

__all__ = [
    "LABELS",
    "MIN_VALID_CONTROLS",
    "build_adjudication_kit",
    "build_kit",
    "fold_adjudication",
    "fold_labels",
]

LABELS: tuple[str, ...] = ("fully", "partly", "not_at_all")
#: The three planted control kinds; a kit missing any of them cannot vouch for a shard (Fable r3-3).
CONTROL_KINDS: tuple[str, ...] = ("pos", "neg_off", "neg_topic")
ANSWERS = frozenset({"fully", "partly"})
TOP_N = 3
N_CONTROLS = 40
#: s113 round 3, PINNED BEFORE the adjudication was read: a shard needs at least this many VALID (non-excluded, labelled)
#: controls of EACH kind, else its controls are UNREADABLE (its targets unresolved, never clean). 5 is the smallest n at
#: which the 0.8 floor still tolerates exactly one disagreement (4/5); under it one miss alone voids or passes a shard.
MIN_VALID_CONTROLS = 5


def _rid(seed: int, *parts: str) -> str:
    return hashlib.sha256(("|".join([str(seed), *parts])).encode()).hexdigest()[:16]


def build_kit(
    capture: Sequence[Mapping[str, Any]],
    scored: Mapping[str, Any],
    items: Mapping[str, Any],
    anchored: Mapping[str, Mapping[int, Mapping[str, Any]]],
    text_for: Callable[[list[str]], dict[str, str]],
    *,
    seed: int = 20260928,
    shards: int = 4,
    top_n: int = TOP_N,
    n_controls: int = N_CONTROLS,
    n_neg_topic: int | None = None,
) -> tuple[list[list[dict[str, str]]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Returns (shards of {rid, question, passage}, registry {rid: {...}}, counts report).

    ``n_neg_topic`` (CARD-E2F r2, option (b), owner R-146-48): the NEG_TOPIC draw's size, default ``n_controls``.
    NEG_TOPIC is the LAST draw of the seeded generator, so the POS, NEG_OFF and target records do not move with it; and
    for 40 and 80 ``random.sample`` takes the same branch (its set size is 277 for both) and draws its picks one by one,
    so the 80-draw holds the 40-draw as its first 40 picks (the deal into shards does move).

    ``scored`` / ``items`` / ``anchored`` are keyed by ``cal_readings.item_key(pack, id)`` — the packs share bare ids
    (session 113) — and so are the registry's ``item_id`` / ``question_item`` and hence the fold's U_clean;
    ``text_for(chunk_ids) -> {chunk_id: text}`` (a read-only DB fetch live, a dict in the dry run)."""
    from cal_readings import item_key
    from surge.citecheck import _overlaps

    rng = random.Random(seed)
    rows = {item_key(r["pack"], r["id"]): r for r in capture if "pool" in r}
    if len(rows) != sum(1 for r in capture if "pool" in r):
        raise RuntimeError("duplicate (pack, id) rows in the capture")
    recs: list[dict[str, Any]] = []  # {kind, item_id, chunk_id, question_item, rank}
    # targets: every unanswerable item's top-n
    for iid, r in sorted(rows.items()):
        if r["answerable"]:
            continue
        for rank, c in enumerate(r["pool"][:top_n], start=1):
            recs.append(
                {
                    "kind": "target",
                    "item_id": iid,
                    "chunk_id": c["chunk_id"],
                    "question_item": iid,
                    "rank": rank,
                }
            )
    a_in = sorted(
        (
            s
            for s in scored.values()
            if s.answerable and not s.visual and s.exclusion is None and s.ev_positions
        ),
        key=lambda s: s.key,
    )
    # POS
    for s in rng.sample(a_in, min(n_controls, len(a_in))):
        p = min(s.ev_positions)
        recs.append(
            {
                "kind": "pos",
                "item_id": s.key,
                "chunk_id": rows[s.key]["pool"][p]["chunk_id"],
                "question_item": s.key,
                "rank": p + 1,
            }
        )
    # NEG_OFF
    off = sorted(
        iid
        for iid, r in rows.items()
        if not r["answerable"] and r.get("unanswerable_kind") == "off_topic" and r["pool"]
    )
    answerable_ids = sorted(iid for iid, r in rows.items() if r["answerable"])
    for iid in rng.sample(off, min(n_controls, len(off))):
        q = rng.choice(answerable_ids)
        recs.append(
            {
                "kind": "neg_off",
                "item_id": iid,
                "chunk_id": rows[iid]["pool"][0]["chunk_id"],
                "question_item": q,
                "rank": 1,
            }
        )
    # NEG_TOPIC: pairs sharing an evidence document
    by_doc: dict[str, list[Any]] = defaultdict(list)
    for s in a_in:
        for span in anchored.get(s.key, {}).values():
            by_doc[span["doc_sha256"]].append(s)
    pairs: list[tuple[Any, Any, dict[str, Any]]] = []
    for sha, group in sorted(by_doc.items()):
        uniq = sorted({g.key: g for g in group}.values(), key=lambda g: g.key)
        for a in uniq:
            cand = rows[a.key]["pool"][min(a.ev_positions)]
            if cand["sha256"] != sha:
                continue
            for b in uniq:
                if b.key == a.key or items[b.key].question == items[a.key].question:
                    continue
                spans_b = anchored.get(b.key, {}).values()
                if any(
                    sp["doc_sha256"] == cand["sha256"]
                    and _overlaps(
                        int(cand["char_start"]),
                        int(cand["char_end"]),
                        int(sp["char_start"]),
                        int(sp["char_end"]),
                    )
                    for sp in spans_b
                ):
                    continue
                pairs.append((a, b, cand))
    n_nt = n_controls if n_neg_topic is None else n_neg_topic
    for a, b, cand in rng.sample(pairs, min(n_nt, len(pairs))):
        recs.append(
            {
                "kind": "neg_topic",
                "item_id": a.key,
                "chunk_id": cand["chunk_id"],
                "question_item": b.key,
                "rank": None,
            }
        )
    texts = text_for(sorted({r["chunk_id"] for r in recs}))
    missing = sorted({r["chunk_id"] for r in recs} - set(texts))
    if missing:
        raise RuntimeError(f"{len(missing)} passage texts missing")
    for r in recs:
        r["rid"] = _rid(seed, r["kind"], r["item_id"], r["chunk_id"], r["question_item"])
    # controls are dealt round-robin FIRST so every shard carries each kind, then targets
    # each control KIND is shuffled and dealt round-robin on its own, so every shard carries every kind whenever a kind
    # has >= shards members (the per-kind floor in fold_labels voids a shard missing a kind)
    controls: list[dict[str, Any]] = []
    for kind in ("pos", "neg_off", "neg_topic"):
        group = [r for r in recs if r["kind"] == kind]
        rng.shuffle(group)
        pad = (-len(controls)) % shards  # start each kind on shard 0
        controls.extend([{}] * pad)
        controls.extend(group)
    targets = [r for r in recs if r["kind"] == "target"]
    rng.shuffle(targets)
    out: list[list[dict[str, str]]] = [[] for _ in range(shards)]
    registry: dict[str, dict[str, Any]] = {}
    for n, r in enumerate(controls + targets):
        if not r:
            continue  # a padding slot (keeps each kind's deal aligned to shard 0)
        sh = n % shards
        out[sh].append(
            {
                "rid": r["rid"],
                "question": items[r["question_item"]].question,
                "passage": texts[r["chunk_id"]],
            }
        )
        registry[r["rid"]] = {
            **{k: r[k] for k in ("kind", "item_id", "chunk_id", "question_item", "rank")},
            "shard": sh,
        }
    for s in out:
        rng.shuffle(s)
    report = {
        "records": len(recs),
        "by_kind": dict(Counter(r["kind"] for r in recs)),
        "shards": [len(s) for s in out],
        "controls_per_shard": [
            dict(
                Counter(
                    registry[x["rid"]]["kind"] for x in s if registry[x["rid"]]["kind"] != "target"
                )
            )
            for s in out
        ],
        "unanswerable_items": sum(1 for r in rows.values() if not r["answerable"]),
        "neg_topic_pairs_available": len(pairs),
        "seed": seed,
    }
    return out, registry, report


def fold_labels(
    registry: Mapping[str, Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
    *,
    min_control_agreement: float = 0.8,
    exclude: Mapping[str, str] | None = None,
    min_valid_controls: int = MIN_VALID_CONTROLS,
) -> dict[str, Any]:
    """Labels -> control agreement per shard AND per kind, void shards, U_clean / U_contaminated (item ids only).

    s113 round 3: ``exclude`` = {control rid: reason} (a committed list, e.g. from ``fold_adjudication``) removes a control
    whose construction truth was found wrong from BOTH the numerator and the denominator; the floor then applies to the
    remaining controls, and a shard holding fewer than ``min_valid_controls`` valid controls of any kind is UNREADABLE
    (``unreadable_control_shards``) — its targets are unresolved, never clean. Only controls can be excluded.

    Fable r2-2: a shard is VOID unless EACH control kind present in the kit (pos, neg_off, neg_topic) clears
    ``min_control_agreement`` on its own in that shard — a pooled floor lets a labeller who rewards topicality (the
    target failure mode, modelled only by NEG_TOPIC) get through on the easy kinds. The control TRUTHS are by construction and
    unverified: POS "answers" is the 1-character span-overlap hit rule, NEG_TOPIC "does not answer" is non-overlap with
    the question item's anchored spans only — so a careful labeller can be penalised on a wrong control. The floor is a
    labeller-QC rule with an unmeasured error rate, not a reading."""
    excl = dict(exclude or {})
    for rid, why in excl.items():
        if rid not in registry:
            raise ValueError(f"exclude: unknown rid {rid!r}")
        if registry[rid]["kind"] == "target":
            raise ValueError(f"exclude: {rid!r} is a target, only controls can be excluded")
        if not str(why).strip():
            raise ValueError(f"exclude: {rid!r} carries no reason")
    got: dict[str, str] = {}
    bad: list[str] = []
    for lab in labels:
        rid, v = lab.get("rid"), lab.get("label")
        if rid not in registry or v not in LABELS:
            bad.append(str(rid))
            continue
        got[str(rid)] = str(v)
    agree: dict[int, list[bool]] = defaultdict(list)
    per_kind: dict[str, list[bool]] = defaultdict(list)
    shard_kind: dict[tuple[int, str], list[bool]] = defaultdict(list)
    for rid, reg in registry.items():
        if reg["kind"] == "target" or rid not in got or rid in excl:
            continue
        ok = (got[rid] in ANSWERS) if reg["kind"] == "pos" else (got[rid] == "not_at_all")
        agree[int(reg["shard"])].append(ok)
        per_kind[reg["kind"]].append(ok)
        shard_kind[(int(reg["shard"]), reg["kind"])].append(ok)
    shard_rate = {sh: round(sum(v) / len(v), 4) for sh, v in agree.items() if v}
    shards = sorted({int(r["shard"]) for r in registry.values()})
    kinds_present = sorted({r["kind"] for r in registry.values() if r["kind"] != "target"})
    kinds_complete = set(kinds_present) == set(CONTROL_KINDS)
    sk_rate = {k: round(sum(v) / len(v), 4) for k, v in shard_kind.items() if v}
    sk_n = {k: len(v) for k, v in shard_kind.items()}
    unreadable = sorted(
        sh
        for sh in shards
        if kinds_complete and any(sk_n.get((sh, k), 0) < min_valid_controls for k in CONTROL_KINDS)
    )

    def _void(sh: int) -> bool:
        if not kinds_complete:
            return True  # Fable r3-3: a kit missing a control kind (or carrying an unknown one) vouches for nothing
        return any(
            sk_rate.get((sh, k)) is None or sk_rate[(sh, k)] < min_control_agreement
            for k in CONTROL_KINDS
        )

    void = sorted(sh for sh in shards if sh not in unreadable and _void(sh))
    per_item: dict[str, list[str]] = defaultdict(list)
    unlabelled: set[str] = set()
    for rid, reg in registry.items():
        if reg["kind"] != "target":
            continue
        if rid not in got or int(reg["shard"]) in void or int(reg["shard"]) in unreadable:
            unlabelled.add(reg["item_id"])
            continue
        per_item[reg["item_id"]].append(got[rid])
    items = sorted({r["item_id"] for r in registry.values() if r["kind"] == "target"})
    clean = sorted(
        i for i in items if i not in unlabelled and not any(v in ANSWERS for v in per_item[i])
    )
    contaminated = sorted(i for i in items if any(v in ANSWERS for v in per_item[i]))
    return {
        "labels_read": len(got),
        "labels_rejected": bad,
        "control_agreement_by_shard": {str(k): v for k, v in sorted(shard_rate.items())},
        "control_agreement_by_kind": {
            k: round(sum(v) / len(v), 4) for k, v in per_kind.items() if v
        },
        "control_agreement_by_shard_kind": {
            f"{sh}|{k}": v for (sh, k), v in sorted(sk_rate.items())
        },
        "min_control_agreement": min_control_agreement,
        "kinds_present": kinds_present,
        "kinds_complete": kinds_complete,
        "floor_rule": "per shard, EACH control kind >= min_control_agreement; control truths are by construction "
        "(overlap rule), unverified — a labeller-QC rule with an unmeasured error rate",
        "void_shards": void,
        "unreadable_control_shards": unreadable,
        "min_valid_controls": min_valid_controls,
        "valid_controls_by_shard_kind": {f"{sh}|{k}": n for (sh, k), n in sorted(sk_n.items())},
        "excluded_controls": len(excl),
        "exclude_reasons": dict(sorted(excl.items())),
        "U_items": len(items),
        "U_clean": clean,
        "U_contaminated": contaminated,
        "U_unresolved": sorted(unlabelled - set(contaminated)),
    }


def build_adjudication_kit(
    registry: Mapping[str, Mapping[str, Any]],
    labels: Sequence[Mapping[str, Any]],
    items: Mapping[str, Any],
    passages: Mapping[str, str],
    *,
    seed: int = 20260929,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """s113 round 3: a BLIND re-read of the NEG_TOPIC controls the labellers said answer (fully/partly), each against the
    QUESTION item's GOLD (expected answer + evidence quotes), mixed with as many DECOYS drawn from AGREEING pos / neg_off
    controls (half pos rounded up, so both answer- and non-answer-shaped rows appear) so the adjudicator cannot infer
    the class. Rows carry {aid, question, gold_answer, gold_evidence, passage} only — a fresh ``aid`` (never the labelling
    rid), no label, no kind; the registry {aid: {rid, kind, role}} is written apart. ``items`` is keyed "pack:id",
    ``passages`` is {rid: passage text} (the labelling shards)."""
    got = {str(x.get("rid")): str(x.get("label")) for x in labels}
    targets = sorted(
        rid for rid, r in registry.items() if r["kind"] == "neg_topic" and got.get(rid) in ANSWERS
    )
    pos_ok = sorted(
        rid for rid, r in registry.items() if r["kind"] == "pos" and got.get(rid) in ANSWERS
    )
    off_ok = sorted(
        rid
        for rid, r in registry.items()
        if r["kind"] == "neg_off" and got.get(rid) == "not_at_all"
    )
    rng = random.Random(seed)
    n_pos = min(len(pos_ok), (len(targets) + 1) // 2)
    n_off = min(len(off_ok), len(targets) - n_pos)
    decoys = rng.sample(pos_ok, n_pos) + rng.sample(off_ok, n_off)
    rows: list[dict[str, Any]] = []
    areg: dict[str, dict[str, Any]] = {}
    for role, rids in (("target", targets), ("decoy", decoys)):
        for rid in rids:
            reg = registry[rid]
            it = items[reg["question_item"]]
            aid = _rid(seed, "adjudicate", rid)
            rows.append(
                {
                    "aid": aid,
                    "question": it.question,
                    "gold_answer": it.expected_answer,
                    "gold_evidence": [ev.quote for ev in it.evidence],
                    "passage": passages[rid],
                }
            )
            areg[aid] = {
                "rid": rid,
                "kind": reg["kind"],
                "role": role,
                "question_item": reg["question_item"],
            }
    rng.shuffle(rows)
    report = {
        "targets": len(targets),
        "decoys": len(decoys),
        "decoys_by_kind": dict(Counter(registry[r]["kind"] for r in decoys)),
        "rows": len(rows),
        "seed": seed,
    }
    return rows, areg, report


def fold_adjudication(
    areg: Mapping[str, Mapping[str, Any]], adj_labels: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Adjudicator labels -> the control EXCLUSION list for ``fold_labels``: every target (a disputed NEG_TOPIC control)
    the adjudicator says states the gold answer (fully / partly) is excluded, with its reason. Decoy agreement (pos ->
    fully/partly, neg_off -> not_at_all) is reported as the adjudicator's own QC."""
    got: dict[str, str] = {}
    bad: list[str] = []
    for x in adj_labels:
        aid, v = x.get("aid"), x.get("label")
        if aid not in areg or v not in LABELS:
            bad.append(str(aid))
            continue
        got[str(aid)] = str(v)
    exclude: dict[str, str] = {}
    dec: list[bool] = []
    for aid, r in sorted(areg.items()):
        if aid not in got:
            continue
        v = got[aid]
        if r["role"] == "target":
            if v in ANSWERS:
                exclude[r["rid"]] = (
                    f"adjudicated {v}: the passage states the question item's gold answer "
                    "(s113 blind adjudication; NEG_TOPIC construction truth wrong)"
                )
        else:
            dec.append((v in ANSWERS) if r["kind"] == "pos" else (v == "not_at_all"))
    return {
        "labels_read": len(got),
        "labels_rejected": bad,
        "missing": sorted(a for a in areg if a not in got),
        "target_labels": dict(
            Counter(got[a] for a, r in areg.items() if r["role"] == "target" and a in got)
        ),
        "decoy_agreement": round(sum(dec) / len(dec), 4) if dec else None,
        "decoys_read": len(dec),
        "exclude": dict(sorted(exclude.items())),
    }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def main(argv: list[str] | None = None) -> int:
    from cal_capture import PACKS, load_pack_items, read_only_engine, text_path_refusal
    from cal_readings import ReanchorRefused, item_key, load_reanchors, score_item
    from surge.reanchor import canon_reader

    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--capture", type=Path, required=True)
    b.add_argument(
        "--reanchor",
        action="append",
        required=True,
        help="PACK=PATH, one per pack (see cal_readings)",
    )
    b.add_argument("--chunk-map", type=Path, default=None)
    b.add_argument("--derived-root", type=Path, default=Path("/srv/km/derived"))
    b.add_argument("--shard-dir", type=Path, required=True, help="TEXT: under local-only/")
    b.add_argument(
        "--registry", type=Path, required=True, help="under local-only/, OUTSIDE --shard-dir"
    )
    b.add_argument("--report", type=Path, required=True)
    b.add_argument("--shards", type=int, default=4)
    b.add_argument("--seed", type=int, default=20260928)
    b.add_argument(
        "--n-neg-topic",
        type=int,
        default=None,
        help="NEG_TOPIC controls (default N_CONTROLS, 40; CARD-E2F r2 option (b): 80)",
    )
    b.add_argument(
        "--texts-json", type=Path, default=None, help="dry run: {chunk_id: text} instead of the DB"
    )
    b.add_argument("--expect-db", default="km")
    f = sub.add_parser("fold")
    f.add_argument("--registry", type=Path, required=True)
    f.add_argument("--labels", type=Path, action="append", required=True)
    f.add_argument("--out", type=Path, required=True)
    f.add_argument("--u-clean-out", type=Path, required=True)
    f.add_argument("--min-control-agreement", type=float, default=0.8)
    f.add_argument(
        "--exclude",
        type=Path,
        default=None,
        help="committed JSON {control rid: reason} (adjudicate-fold)",
    )
    ak = sub.add_parser("adjudicate-kit")
    ak.add_argument("--registry", type=Path, required=True)
    ak.add_argument("--labels", type=Path, action="append", required=True)
    ak.add_argument(
        "--shard-dir", type=Path, required=True, help="the labelling shards (passage text)"
    )
    ak.add_argument(
        "--out",
        type=Path,
        required=True,
        help="TEXT: the adjudication rows JSONL, under local-only/",
    )
    ak.add_argument(
        "--adj-registry", type=Path, required=True, help="under local-only/, OUTSIDE --out's dir"
    )
    ak.add_argument("--report", type=Path, required=True)
    ak.add_argument("--seed", type=int, default=20260929)
    af = sub.add_parser("adjudicate-fold")
    af.add_argument("--adj-registry", type=Path, required=True)
    af.add_argument("--labels", type=Path, action="append", required=True)
    af.add_argument("--out", type=Path, required=True)
    af.add_argument(
        "--exclude-out",
        type=Path,
        required=True,
        help="JSON {rid: reason}, rids only (committable)",
    )
    args = ap.parse_args(argv)

    if args.cmd == "adjudicate-kit":
        for p, what in ((args.out, "--out"), (args.adj_registry, "--adj-registry")):
            g = text_path_refusal(p, what)
            if g:
                print(f"REFUSED: {g}", file=sys.stderr)
                return 2
        if args.out.resolve().parent in args.adj_registry.resolve().parents:
            print(
                "REFUSED: the adjudication registry must sit OUTSIDE the rows' directory",
                file=sys.stderr,
            )
            return 2
        registry = json.loads(args.registry.read_text(encoding="utf-8"))
        labels = [x for p in args.labels for x in _read_jsonl(p)]
        passages = {
            x["rid"]: x["passage"]
            for sp in sorted(args.shard_dir.glob("shard-*.jsonl"))
            for x in _read_jsonl(sp)
        }
        items = {item_key(p, it.id): it for p, it in load_pack_items(list(PACKS))}
        rows, areg, rep_ = build_adjudication_kit(registry, labels, items, passages, seed=args.seed)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8"
        )
        args.adj_registry.parent.mkdir(parents=True, exist_ok=True)
        args.adj_registry.write_text(
            json.dumps(areg, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        rep_["rows_sha256_local_only"] = hashlib.sha256(args.out.read_bytes()).hexdigest()
        rep_["adj_registry_sha256_local_only"] = hashlib.sha256(
            args.adj_registry.read_bytes()
        ).hexdigest()
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(rep_, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(rep_, sort_keys=True))
        return 0

    if args.cmd == "adjudicate-fold":
        areg = json.loads(args.adj_registry.read_text(encoding="utf-8"))
        labels = [x for p in args.labels for x in _read_jsonl(p)]
        res = fold_adjudication(areg, labels)
        args.out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        args.exclude_out.write_text(
            json.dumps(res["exclude"], indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(
            json.dumps(
                {k: (len(v) if isinstance(v, list | dict) else v) for k, v in res.items()},
                sort_keys=True,
            )
        )
        return 0

    if args.cmd == "fold":
        registry = json.loads(args.registry.read_text(encoding="utf-8"))
        labels = [x for p in args.labels for x in _read_jsonl(p)]
        exclude = json.loads(args.exclude.read_text(encoding="utf-8")) if args.exclude else None
        res = fold_labels(
            registry, labels, min_control_agreement=args.min_control_agreement, exclude=exclude
        )
        args.out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        args.u_clean_out.write_text(json.dumps(res["U_clean"]) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {k: (len(v) if isinstance(v, list) else v) for k, v in res.items()}, sort_keys=True
            )
        )
        return 0

    for p, what in ((args.shard_dir, "--shard-dir"), (args.registry, "--registry")):
        g = text_path_refusal(p, what)
        if g:
            print(f"REFUSED: {g}", file=sys.stderr)
            return 2
    if args.shard_dir.resolve() in args.registry.resolve().parents:
        print("REFUSED: the registry must sit OUTSIDE the shard directory", file=sys.stderr)
        return 2
    loaded = load_pack_items(list(PACKS))
    items = {item_key(p, it.id): it for p, it in loaded}
    if len(items) != len(loaded):
        print("REFUSED: duplicate (pack, id) keys across the packs", file=sys.stderr)
        return 2
    try:
        anchored, states, _paths = load_reanchors(args.reanchor, items)
    except ReanchorRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    cmap = json.loads(args.chunk_map.read_text(encoding="utf-8")) if args.chunk_map else {}
    canon_for = canon_reader(args.derived_root)
    capture = _read_jsonl(args.capture)
    scored = {
        item_key(r["pack"], r["id"]): score_item(
            r,
            items[item_key(r["pack"], r["id"])],
            anchored.get(item_key(r["pack"], r["id"]), {}),
            states.get(item_key(r["pack"], r["id"]), {}),
            canon_for=canon_for,
            visual_text_for=cmap.get,
        )
        for r in capture
    }
    if args.texts_json:
        pre = json.loads(args.texts_json.read_text(encoding="utf-8"))

        def text_for(ids: list[str]) -> dict[str, str]:
            return {i: pre[i] for i in ids if i in pre}
    else:
        import os

        from sqlalchemy import text as sa_text

        engine = read_only_engine(os.environ["KM_DATABASE_URL"])

        def text_for(ids: list[str]) -> dict[str, str]:
            with engine.connect() as conn:
                db = conn.execute(sa_text("SELECT current_database()")).scalar_one()
                if db != args.expect_db:
                    raise RuntimeError(f"current_database() {db!r} != {args.expect_db!r}")
                rows = conn.execute(
                    sa_text(
                        "SELECT chunk_id::text AS c, text FROM km.chunks WHERE chunk_id = ANY(CAST(:i AS uuid[]))"
                    ),
                    {"i": ids},
                ).all()
                conn.rollback()
            return {r.c: r.text for r in rows}

    shards, registry, report = build_kit(
        capture,
        scored,
        items,
        anchored,
        text_for,
        seed=args.seed,
        shards=args.shards,
        n_neg_topic=args.n_neg_topic,
    )
    args.shard_dir.mkdir(parents=True, exist_ok=True)
    shas = {}
    for n, s in enumerate(shards):
        p = args.shard_dir / f"shard-{n:02d}.jsonl"
        p.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in s), encoding="utf-8")
        shas[p.name] = hashlib.sha256(p.read_bytes()).hexdigest()
    args.registry.parent.mkdir(parents=True, exist_ok=True)
    args.registry.write_text(
        json.dumps(registry, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    report["shard_sha256_local_only"] = shas
    report["registry_sha256_local_only"] = hashlib.sha256(args.registry.read_bytes()).hexdigest()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("records", "by_kind", "shards")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
