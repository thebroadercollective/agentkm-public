"""THE VERDICT RULE T-FIT (card 2.7) and ITEM-AUDIT.out's printer (3.2). Code, no model, no clock.

PASS iff every rule Q1 .. Q12 holds. A refusal that names questions or items is FAIL; a rule that cannot run, or a
fault of Q3 (the draw does not reproduce its manifest), Q5 (the store's identity) or Q10 (an unclean transcript
audit) is NO READING. The report carries counts, sha256 and verdicts only; every problem that names an item goes to
the DETAIL (local-only). The CLI runs the audit twice; the second run must be byte-identical or the verdict is NO
READING (``twice``)."""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import const as C
from . import pack as P
from .util import Refused, latin_script, sha_text

RULES = tuple(f"Q{i}" for i in range(1, 13))
_LABEL = re.compile(C.LANE_A_LABEL_RE)


@dataclass
class Store:
    name: str
    identity_sha: str | None  # sha256 of the store's identity record (None: unreadable)
    present: frozenset[str]  # raw sha256 of every document on the store
    identity_ok: bool = True


@dataclass
class Inputs:
    pack: list[dict[str, Any]]
    quotas: Mapping[str, int]
    manifest: Mapping[str, Any]
    manifest_sha: str
    redraw_keys_sha: str | None
    outcomes: Mapping[str, str]
    excluded_docs: frozenset[str]
    excluded_keys: frozenset[str]
    store: Store
    raw_kept: frozenset[str]
    canon_of: Callable[[str], str | None]
    family_of: Callable[[str], str]
    canon_files: int
    sweep: Mapping[str, Mapping[str, Any]]
    dispositions: Mapping[str, Mapping[str, str]]
    seat_clean: Mapping[str, Mapping[str, bool]]
    list_text: str | None
    bprime: frozenset[str]
    kit_sha: str
    fixture_fields: Mapping[str, str] = field(default_factory=dict)
    doc_language: Mapping[str, str | None] = field(default_factory=dict)
    synthetic: frozenset[str] = frozenset()
    #: n-3: the sha256 of the draw's file inputs NOW (None: not compared); a difference from the manifest is named
    inputs_now: Mapping[str, str] | None = None


@dataclass
class Rule:
    status: str = "ok"  # ok | fail | fault | cannot
    problems: list[str] = field(default_factory=list)

    def fail(self, why: str) -> None:
        self.problems.append(why)
        if self.status == "ok":
            self.status = "fail"

    def fault(self, why: str) -> None:
        self.problems.append(why)
        self.status = "fault"


def _entries(
    pack: Sequence[Mapping[str, Any]],
) -> list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]:
    return [
        (str(r["item_id"]), f, e)
        for r in pack
        for f in r.get("checklist", [])
        for e in f.get("evidence", [])
    ]


def run(i: Inputs) -> tuple[list[str], list[str]]:
    """(the report lines without the final verdict line, the detail lines). See ``verdict`` for the last line."""
    from oi791s1 import author, seedq

    R = {q: Rule() for q in RULES}
    pack = i.pack
    ids = [str(r.get("item_id")) for r in pack]
    seeds = {str(s["seed_key"]): s for s in i.manifest.get("seeds", [])}

    # Q1 counts and quotas
    by = Counter((str(r.get("class")), str(r.get("cell"))) for r in pack)
    if len(pack) != 2 * C.PER_CLASS:
        R["Q1"].fail(f"questions {len(pack)} != {2 * C.PER_CLASS}")
    for cls in C.CLASSES:
        if sum(n for (c, _l), n in by.items() if c == cls) != C.PER_CLASS:
            R["Q1"].fail(
                f"class {cls}: {sum(n for (c, _l), n in by.items() if c == cls)} != {C.PER_CLASS}"
            )
        for cell in C.CELLS:
            if by[(cls, cell)] != int(i.quotas[cell]):
                R["Q1"].fail(f"cell {cls}:{cell}: {by[(cls, cell)]} != quota {i.quotas[cell]}")
    # Q2 ids, labels, script
    if len(set(ids)) != len(ids):
        R["Q2"].fail(
            "an item id occurs twice: "
            + ",".join(sorted(k for k, n in Counter(ids).items() if n > 1))
        )
    for r in pack:
        iid = str(r.get("item_id"))
        if not iid or C.LANE_A_UNIT_SEP in iid:
            R["Q2"].fail(f"{iid}: empty or carries the unit separator")
        for k in ("class", "language_pair"):
            if not (isinstance(r.get(k), str) and _LABEL.fullmatch(str(r[k]))):
                R["Q2"].fail(f"{iid}: {k} outside lane A's label pattern")
        if r.get("class") not in C.CLASSES or r.get("language_pair") != f"en>{r.get('cell')}":
            R["Q2"].fail(f"{iid}: class or pair not the pack's labels")
        q = r.get("question")
        if not isinstance(q, str) or not q.strip() or not latin_script(q, C.QUESTION_LATIN_SHARE):
            R["Q2"].fail(f"{iid}: question empty or not in Latin script")
    # Q3 the draw reproduces; every seed in the manifest; first k unrecorded seeds of each cell
    if i.redraw_keys_sha is None:
        R["Q3"].fault("the draw was not re-run (cannot run)")
    elif i.redraw_keys_sha != i.manifest.get("keys_sha256"):
        R["Q3"].fault("the draw re-run does not print the manifest's keys sha256")
    if i.inputs_now is not None:
        was = i.manifest.get("inputs_sha256")
        moved = sorted(
            k
            for k in set(i.inputs_now) | set(was if isinstance(was, Mapping) else {})
            if not isinstance(was, Mapping) or was.get(k) != i.inputs_now.get(k)
        )
        if moved:
            R["Q3"].fault("a draw input moved since the freeze (n-3): " + ", ".join(moved))
    t_keys = {str(r.get("seed_key")): str(r.get("item_id")) for r in pack}
    for k, iid in t_keys.items():
        if k not in seeds:
            R["Q3"].fail(f"{iid}: its seed is not in the draw manifest")
    for cls in C.CLASSES:
        for cell in C.CELLS:
            order = sorted(
                (s for s in seeds.values() if s["class"] == cls and s["cell"] == cell),
                key=lambda s: int(s["position"]),
            )
            last_t = max((n for n, s in enumerate(order) if s["seed_key"] in t_keys), default=-1)
            for s in order[: last_t + 1]:
                if s["seed_key"] not in t_keys and s["seed_key"] not in i.outcomes:
                    R["Q3"].fail(
                        f"{cls}:{cell} position {s['position']}: a seed skipped without its record"
                    )
    # Q4 keys
    items = [
        (iid, f) for r in pack for iid in [str(r.get("item_id"))] for f in r.get("checklist", [])
    ]
    keyed = 0
    alone = 0
    for iid, f in items:
        good = [
            e
            for e in f.get("evidence", [])
            if e.get("raw_sha256") and isinstance(e.get("quote"), str) and e["quote"]
        ]
        alone += sum(1 for e in f.get("evidence", []) if e not in good)
        if good:
            keyed += 1
        else:
            R["Q4"].fail(f"{iid} {f.get('fact_id')}: no evidence keyed by raw sha256 plus quote")
    if alone:
        R["Q4"].fail(f"evidence entries keyed by chunk id or canon offset alone: {alone}")
    # Q5 store identity, raw manifest, presence
    if i.store.identity_sha is None or not i.store.identity_ok:
        R["Q5"].fault("the store's identity record is unreadable or not the pinned one")
    gold_docs = sorted(
        {str(e.get("raw_sha256")) for _iid, _f, e in _entries(pack) if e.get("raw_sha256")}
    )
    for d in gold_docs:
        if d not in i.raw_kept:
            R["Q5"].fail(f"{d[:12]}: not in the kept raw manifest")
        if d not in i.store.present:
            R["Q5"].fail(f"{d[:12]}: not a document of the store read")
    seed_docs = [str(seeds[k]["doc_sha256"]) for k in t_keys if k in seeds]
    seed_present = sum(1 for d in seed_docs if d in i.store.present)
    # Q6 quotes
    exact = reloc = failed = 0
    for iid, f, e in _entries(pack):
        q = e.get("quote")
        if not isinstance(q, str) or not e.get("raw_sha256"):
            continue
        canon = i.canon_of(str(e["raw_sha256"]))
        a, b = int(e.get("canon_char_start", -1)), int(e.get("canon_char_end", -1))
        n = len(seedq.normalise(q))
        if (
            canon is None
            or author.locate_quote_cf(canon, q) is None
            or not (0 <= a < b <= len(canon))
            or canon[a:b] != q
        ):
            failed += 1
            R["Q6"].fail(
                f"{iid} {f.get('fact_id')}: quote not located or its slice differs from the kept text"
            )
        elif not C.QUOTE_CHARS[0] <= n <= C.QUOTE_CHARS[1]:
            failed += 1
            R["Q6"].fail(f"{iid} {f.get('fact_id')}: quote of {n} normalised characters")
        elif e.get("relocated"):
            reloc += 1
        else:
            exact += 1
    # Q7 floors, Q8 counts (r1 m-3: every CORE fact has an evidence entry in a first-class-language document)
    n_core_all = core_fc = 0
    ent_ok = br_ok = 0
    cores: list[int] = []
    for r in pack:
        iid = str(r.get("item_id"))
        ev = [e for f in r.get("checklist", []) for e in f.get("evidence", [])]
        if r.get("class") == "entity":
            if len({e.get("passage_ref") for e in ev}) >= C.ENTITY_MIN_PASSAGES:
                ent_ok += 1
            else:
                R["Q7"].fail(f"{iid}: entity gold in fewer than {C.ENTITY_MIN_PASSAGES} passages")
        else:
            if len({i.family_of(str(e.get("raw_sha256"))) for e in ev}) >= C.BROAD_MIN_FAMILIES:
                br_ok += 1
            else:
                R["Q7"].fail(f"{iid}: broad gold in fewer than {C.BROAD_MIN_FAMILIES} families")
        n_core = sum(1 for f in r.get("checklist", []) if f.get("core"))
        cores.append(n_core)
        if (
            not C.CORE_FACTS[0] <= n_core <= C.CORE_FACTS[1]
            or len(r.get("checklist", [])) > C.MAX_FACTS
        ):
            R["Q8"].fail(f"{iid}: {n_core} CORE facts, {len(r.get('checklist', []))} in all")
        for f in r.get("checklist", []):
            if not f.get("core"):
                continue
            n_core_all += 1
            if any(
                i.doc_language.get(str(e.get("raw_sha256"))) in C.CELLS
                for e in f.get("evidence", [])
            ):
                core_fc += 1
            else:
                R["Q8"].fail(
                    f"{iid} {f.get('fact_id')}: a CORE fact without first-class-language evidence"
                )
    # Q9 the sweep ledger
    tot = Counter()
    for iid in ids:
        led = i.sweep.get(iid)
        if led is None:
            R["Q9"].fail(f"{iid}: no sweep ledger")
            continue
        for t in led["terms"]:
            tot["terms"] += 1
            tot["hit"] += int(t["hit_documents"])
            if int(t["files_scanned"]) != i.canon_files:
                R["Q9"].fail(f"{iid}: a term scanned {t['files_scanned']} files of {i.canon_files}")
        tot["windows"] += int(led["windows_rendered"])
        tot["truncated"] += int(bool(led["truncated"]))
        disp = i.dispositions.get(iid, {})
        want = [f"w{n}" for n in range(1, int(led["windows_rendered"]) + 1)]
        if sorted(disp) != sorted(want) or any(
            v not in C.SECOND_DISPOSITIONS for v in disp.values()
        ):
            R["Q9"].fail(f"{iid}: a rendered window without SECOND's disposition")
    # Q10 three clean records; every kept fact read twice
    clean3 = 0
    for iid in ids:
        seat = i.seat_clean.get(iid, {})
        if all(seat.get(s) is True for s in ("author", "second", "reconcile")):
            clean3 += 1
        elif any(seat.get(s) is False for s in ("author", "second", "reconcile")):
            R["Q10"].fault(f"{iid}: a seat's transcript audit is unclean")
        else:
            R["Q10"].fail(f"{iid}: a seat's record is missing")
    for iid, f in items:
        if not f.get("refs") or not f.get("authors"):
            R["Q10"].fail(f"{iid} {f.get('fact_id')}: a kept fact without its two reads")
    # Q11 the draw's statements; the exclusions
    tabs = sorted({t for t in i.manifest.get("tables_read", [])})
    bad = [t for t in tabs if t not in C.DRAW_TABLES or t in C.ENTITY_STORE_TABLES]
    if not i.manifest.get("statements"):
        R["Q11"].fault("the draw manifest carries no statement list (cannot run)")
    if bad:
        R["Q11"].fail("the draw read tables outside documents and chunks: " + ", ".join(bad))
    for k, iid in t_keys.items():
        s = seeds.get(k)
        if k in i.excluded_keys or (s is not None and str(s["doc_sha256"]) in i.excluded_docs):
            R["Q11"].fail(f"{iid}: its seed is shared with the excluded pack")
        if s is not None and str(s["doc_sha256"]) in i.synthetic:
            R["Q11"].fail(f"{iid}: its seed is a bucket-D, synthetic-t4 or synthetic: true row")
    # Q12 the list by code
    list_sha = None
    try:
        want_list = P.list_text(pack)
    except Refused as exc:
        want_list = None
        R["Q12"].fail(f"the list writer refuses the pack: {exc}")
    if i.list_text is None:
        R["Q12"].fault("no capture list given (cannot run)")
    else:
        list_sha = sha_text(i.list_text)
        if want_list is not None and want_list != i.list_text:
            R["Q12"].fail("the capture list is not the one the writer makes from the pack")
    # the report
    n_list = len([ln for ln in (i.list_text or "").split("\n") if ln.strip()])
    pairs = Counter(str(r.get("language_pair")) for r in pack)
    cls_n = Counter(str(r.get("class")) for r in pack)
    bp_seed = sum(1 for d in seed_docs if d in i.bprime)
    bp_gold = sum(1 for _iid, _f, e in _entries(pack) if str(e.get("raw_sha256")) in i.bprime)
    med = statistics.median(cores) if cores else 0
    both = sum(1 for _iid, f in items if len(f.get("authors", [])) >= 2)
    langs: dict[str, Counter[str]] = {}
    for r in pack:
        c = langs.setdefault(str(r.get("language_pair")), Counter())
        for d in {
            str(e.get("raw_sha256")) for f in r.get("checklist", []) for e in f.get("evidence", [])
        }:
            c[str(i.doc_language.get(d) or "unknown")] += 1
    synth = sum(1 for _iid, _f, e in _entries(pack) if str(e.get("raw_sha256")) in i.synthetic)
    synth_seeds = sum(1 for d in seed_docs if d in i.synthetic)
    lines = [
        f"ITEM-AUDIT store {i.store.name} identity {(i.store.identity_sha or 'UNREADABLE')[:16]} | pack sha256 "
        f"{P.pack_sha(pack)} | capture list sha256 {list_sha or 'NONE'} | draw manifest sha256 {i.manifest_sha} | kit "
        f"sha256 {i.kit_sha}",
        (
            f"ITEM-AUDIT questions audited equals questions listed: {len(pack)} = {n_list}"
            if len(pack) == n_list
            else f"ITEM-AUDIT questions audited {len(pack)} DIFFER from questions listed {n_list}"
        ),
        f"ITEM-AUDIT classes entity {cls_n['entity']} broad {cls_n['broad']} | pairs "
        + " ".join(f"en>{c} {pairs[f'en>{c}']}" for c in C.CELLS),
        f"ITEM-AUDIT gold items keyed by raw sha256 plus quoted text: {keyed} of {len(items)} | by chunk id or canon "
        f"offset alone: {alone}",
        f"ITEM-AUDIT quotes located on the kept text: exact {exact} | whitespace or format relocated {reloc} | failed "
        f"{failed}",
        f"ITEM-AUDIT seed documents present on the store read: {seed_present} of {len(pack)} | gold documents in the "
        f"kept raw manifest: {sum(1 for d in gold_docs if d in i.raw_kept)} of {len(gold_docs)}",
        f"ITEM-AUDIT floors: entity with gold in 2 or more passages {ent_ok} of {cls_n['entity']} | broad with gold in "
        f"3 or more families {br_ok} of {cls_n['broad']} | CORE facts a question min / median / max "
        f"{min(cores, default=0)} / {med:g} / {max(cores, default=0)}",
        f"ITEM-AUDIT sweep: terms {tot['terms']} | hit documents {tot['hit']} | windows rendered {tot['windows']} | "
        f"pools truncated {tot['truncated']}",
        f"ITEM-AUDIT in-draw: seed documents on list B' {bp_seed} of {len(pack)} | gold items in B' documents {bp_gold}",
        f"ITEM-AUDIT two reads: questions with three clean records {clean3} of {len(pack)} | kept facts in both "
        f"authors' lists {both} | on one author plus the reconciler's verifying read {len(items) - both}",
        "ITEM-AUDIT gold languages: "
        + " | ".join(
            f"{p} {json.dumps(dict(sorted(c.items())), sort_keys=True)}"
            for p, c in sorted(langs.items())
        )
        + f" | CORE facts with first-class-language evidence {core_fc} of {n_core_all}",
        f"ITEM-AUDIT planted rows: seeds in bucket-D, synthetic-t4 or synthetic: true documents {synth_seeds} | gold "
        f"entries in such "
        f"documents {synth}",
    ]
    word = {"ok": "ok", "fail": "FAIL", "fault": "NO READING", "cannot": "NO READING"}
    lines.append(
        "ITEM-AUDIT rules "
        + " | ".join(f"{q} {word[R[q].status]} {len(R[q].problems)}" for q in RULES)
    )
    if i.fixture_fields:
        lines.append(
            "ITEM-AUDIT FIXTURE FIELDS (a rehearsal, not T): "
            + " | ".join(
                f"{q} {why}"
                for q, why in sorted(i.fixture_fields.items(), key=lambda kv: int(kv[0][1:]))
            )
        )
    v = verdict_of(R)
    lines.append(
        f"ITEM-AUDIT rule verdict {v} | failing rules {','.join(q for q in RULES if R[q].status != 'ok') or 'none'}"
    )
    detail = [f"{q} {R[q].status} {p}" for q in RULES for p in R[q].problems]
    return lines, detail


def verdict_of(R: Mapping[str, Rule]) -> str:
    if any(r.status in ("fault", "cannot") for r in R.values()):
        return C.NO_READING
    if any(r.status == "fail" for r in R.values()):
        return C.FAIL
    return C.PASS


def failing(lines: Sequence[str]) -> list[str]:
    """The failing rules a report names (its rule-verdict line)."""
    for ln in lines:
        if ln.startswith("ITEM-AUDIT rule verdict "):
            got = ln.split("| failing rules ", 1)[1].strip()
            return [] if got == "none" else got.split(",")
    raise Refused("the report holds no rule-verdict line")


def rule_verdict(lines: Sequence[str]) -> str:
    for ln in lines:
        if ln.startswith("ITEM-AUDIT rule verdict "):
            return ln[len("ITEM-AUDIT rule verdict ") :].split(" | ", 1)[0]
    raise Refused("the report holds no rule-verdict line")


def twice(make_inputs: Callable[[], Inputs]) -> tuple[list[str], list[str]]:
    """The audit run twice on freshly built inputs; the final line carries the verdict and the byte-identity. A second
    run that differs reads NO READING whatever the rules said."""
    a, da = run(make_inputs())
    b, _db = run(make_inputs())
    same = "\n".join(a) == "\n".join(b)
    v = rule_verdict(a) if same else C.NO_READING
    return a + [f"ITEM-AUDIT verdict={v} | second run byte-identical {'yes' if same else 'no'}"], da


def detail_text(detail: Sequence[str]) -> str:
    return json.dumps(list(detail), ensure_ascii=False, indent=0) + "\n"


#: the item-level rules: those read on one question's own fields (no draw, store identity, seats or list)
ITEM_RULES = ("Q2", "Q4", "Q5", "Q6", "Q7", "Q8")


def item_rules(
    pack: Sequence[Mapping[str, Any]],
    raw_kept: frozenset[str],
    canon_of: Callable[[str], str | None],
    family_of: Callable[[str], str],
    doc_language: Mapping[str, str | None],
) -> dict[str, str]:
    """Q2 and Q4-Q8 AS WRITTEN (run(), the one code) on pack rows before a pack exists: the W-1 canary check (r1
    OD-1) and the rehearsal fixture's pick rule (r1 L-6). {rule: ok | FAIL | NO READING}; no other rule is read."""
    inp = Inputs(
        pack=[dict(r) for r in pack],
        quotas=dict.fromkeys(C.CELLS, 0),
        manifest={"seeds": [], "statements": ["-"]},
        manifest_sha="-",
        redraw_keys_sha=None,
        outcomes={},
        excluded_docs=frozenset(),
        excluded_keys=frozenset(),
        store=Store("-", "-", raw_kept),
        raw_kept=raw_kept,
        canon_of=canon_of,
        family_of=family_of,
        canon_files=0,
        sweep={},
        dispositions={},
        seat_clean={},
        list_text=None,
        bprime=frozenset(),
        kit_sha="-",
        doc_language=doc_language,
    )
    lines, _detail = run(inp)
    rules = next(ln for ln in lines if ln.startswith("ITEM-AUDIT rules "))[
        len("ITEM-AUDIT rules ") :
    ]
    got = {}
    for part in rules.split(" | "):
        q, rest = part.split(" ", 1)
        got[q] = rest.rsplit(" ", 1)[0]
    return {q: got[q] for q in ITEM_RULES}
