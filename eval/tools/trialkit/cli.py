"""The trial kit's command line (``python -m trialkit <verb>``; PYTHONPATH must hold src and eval/tools).

Live verbs connect ONLY to the K0 clone or the capture copy BY NAME (--expect-db, refused otherwise; MIG.13: the DSN
is read from the environment variable NAMED by --dsn-env, never a default), in READ ONLY sessions with a statement
timeout. No verb calls a model or dispatches an agent. Exit 0 = done / GO, 3 = STOP (a gate or a verdict that stops
the next step), 2 = REFUSED."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import audit as AU
from . import const as C
from . import draw as D
from . import pack as P
from . import stage as S
from . import sweep as W
from . import window as WN
from .util import Refused, excl_write, local_only, read_jsonl, sha_file, write_counts

OK, REFUSED, STOP = 0, 2, 3
REPO = Path(__file__).resolve().parents[3]
S1_RUN_MAIN = Path("/home/user/source/agentkm") / C.S1_RUN


def _say(lines: Sequence[str]) -> None:
    for ln in lines:
        print(ln)


def family() -> Any:
    from claimvalue.family import load_family_fn

    return load_family_fn()


def tree() -> W.CanonTree:
    return W.CanonTree(C.DERIVED_ROOT, D.canon_files())


def identity_sha(path: Path) -> str | None:
    try:
        return sha_file(path)
    except OSError:
        return None


def engine(a: argparse.Namespace) -> tuple[Any, D.Recorder]:
    from d3cap.common import read_only_engine

    if a.expect_db not in C.STORES:
        raise Refused(f"--expect-db {a.expect_db!r}: the trial reads only {', '.join(C.STORES)}")
    url = os.environ.get(a.dsn_env)
    if not url:
        raise Refused(f"the environment does not hold {a.dsn_env} (MIG.13: no default connection)")
    base = url.rsplit("/", 1)[0]
    eng = read_only_engine(f"{base}/{a.expect_db}")
    rec = D.Recorder()
    rec.attach(eng)
    return eng, rec


def frame_inputs() -> dict[str, Any]:
    return {
        "manifest_rows": D.corpus_manifest_rows(REPO),
        "raw_kept": D.raw_kept(),
        "canon_kept": frozenset(D.canon_files()),
        "bprime": D.bprime_set(),
        "synthetic": D.synthetic_rows(REPO),
        "synthetic_reasons": D.synthetic_reasons(REPO),
        "inputs_sha256": D.input_shas(REPO),
    }


def run_draw(
    a: argparse.Namespace,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str], dict[str, Any]]:
    eng, rec = engine(a)
    excl = D.s1_exclusions(S1_RUN_MAIN)
    fi = frame_inputs()
    with eng.connect() as conn:
        res = D.live_draw(conn, a.expect_db, fi, excl, family())
    seeds = D.ordered_seeds(res["cells"])
    return res, seeds, rec.statements, excl


# ------------------------------------------------------------------------------------------------ verbs
def cmd_pins(a: argparse.Namespace) -> int:
    problems = []
    if C.CARD_PATH.is_file() and sha_file(C.CARD_PATH) != C.CARD_SHA256:
        problems.append(
            f"card {C.CARD_PATH.name}: sha256 differs from the kit's pin ({C.CARD_REV})"
        )
    for p, want in (
        (C.DERIVED_MANIFEST, C.DERIVED_MANIFEST_SHA256),
        (C.RAW_MANIFEST, C.RAW_MANIFEST_SHA256),
        (C.BPRIME_LIST, C.BPRIME_SHA256),
    ):
        if sha_file(p) != want:
            problems.append(f"{p.name}: sha256 differs")
    base = (REPO / "prompts/eval/claimvalue-authoring-v1.md").read_bytes()
    if not S.rubric_path("author").read_bytes().startswith(base):
        problems.append(
            "rubrics/author-v1.md does not begin with the claimvalue authoring rubric's bytes"
        )
    idn = identity_sha(C.K0_IDENTITY)
    if idn is None or not idn.startswith(C.K0_IDENTITY_SHA256):
        problems.append("the K0 identity record is unreadable or not the pinned one")
    _say(
        [
            f"TRIALKIT pins card {C.CARD_REV} {C.CARD_SHA256[:16]} | kit sha256 {S.kit_sha()} | problems {len(problems)}"
        ]
        + [f"TRIALKIT pin problem: {p}" for p in problems]
    )
    return OK if not problems else REFUSED


def cmd_draw(a: argparse.Namespace) -> int:
    seeds_p, man_p = WN.draw_paths(Path(a.run))
    out_dir = Path(a.out_dir) if a.out_dir else man_p.parent
    if not a.dry_run and seeds_p.exists():
        raise Refused("the draw is frozen once (its seeds file exists): a re-run is `redraw-check`")
    res, seeds, statements, excl = run_draw(a)
    from .util import dump_jsonl, sha_text

    passages_sha = sha_text(dump_jsonl(seeds))
    tr = tree()
    excl_docs = set(excl["docs"])
    item = D.seed_item_audit(seeds, res["frame"], tr.canon_of, excl_docs, excl["keys"])
    lines = D.draw_lines(
        res,
        seeds,
        item,
        statements,
        identity_sha(C.K0_IDENTITY) or "UNREADABLE",
        S.kit_sha(),
        passages_sha,
    )
    man = D.manifest_record(res, seeds, passages_sha, statements)
    lines = write_draw(Path(a.run), out_dir, lines, seeds, man, passages_sha, dry_run=a.dry_run)
    _say(lines)
    return OK if lines[-1].startswith("DRAW-T verdict GO") else STOP


def write_draw(
    run: Path,
    out_dir: Path,
    lines: list[str],
    seeds: list[dict[str, Any]],
    man: dict[str, Any],
    passages_sha: str,
    *,
    dry_run: bool,
) -> list[str]:
    """The draw's outputs. A dry run writes its counts and manifest copy only. The real draw FREEZES (the seeds file
    under local-only/ and the manifest, write-once) ONLY on GO (n-2): a STOP writes DRAW-T.out alone, so a re-run is
    not refused as "frozen once"."""
    seeds_p, man_p = WN.draw_paths(run)
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = list(lines)
    go = lines[-1].startswith("DRAW-T verdict GO")
    if dry_run:
        lines.insert(
            0,
            "DRAW-T DRY RUN: nothing frozen, no passage written (a rehearsal of the draw, not the draw)",
        )
        write_counts(out_dir / "DRAW-T-dryrun.out", lines)
        (out_dir / "draw-manifest-dryrun.json").write_text(
            json.dumps(man, sort_keys=True, indent=1) + "\n"
        )
    elif not go:
        lines.append(
            "DRAW-T STOP: nothing frozen (no seeds file, no manifest); fix the cause and draw again"
        )
        write_counts(out_dir / "DRAW-T.out", lines)
    else:
        got = WN.dump_seeds(seeds_p, seeds)
        if got != passages_sha:
            raise Refused("the seeds file's sha256 is not the one printed")
        excl_write(man_p, json.dumps(man, sort_keys=True, indent=1) + "\n")
        write_counts(out_dir / "DRAW-T.out", lines)
    return lines


def cmd_redraw_check(a: argparse.Namespace) -> int:
    _seeds_p, man_p = WN.draw_paths(Path(a.run))
    man = json.loads(man_p.read_text(encoding="utf-8"))
    _res, seeds, _st, _ex = run_draw(a)
    k = D.keys_sha(seeds)
    moved = D.moved_inputs(man, D.input_shas(REPO))
    same = k == man["keys_sha256"] and not moved
    print(
        f"REDRAW store {a.expect_db} keys sha256 {k} | manifest {man['keys_sha256']} | draw inputs moved since the "
        f"freeze (n-3): {', '.join(moved) or 'none'} | "
        + ("REPRODUCED" if same else "DIFFERS (NO READING)")
    )
    return OK if same else STOP


def cmd_author_stage(a: argparse.Namespace) -> int:
    rec = WN.author_stage(Path(a.run), a.which, agents_dir=Path(a.agents_dir))
    print(
        f"AUTHOR-STAGE wave {rec['wave']} ({a.which}) units {rec['units']} shards {len(rec['shards'])} | max shard "
        f"bytes {max(s['render_bytes'] + s['prompt_bytes'] + s['rubric_bytes'] for s in rec['shards']):,}"
    )
    _say(S.dispatch_lines(rec, Path(a.run).absolute()))
    return OK


def cmd_author_accept(a: argparse.Namespace) -> int:
    tr = tree()
    res = WN.author_accept(
        Path(a.run), tr.canon_of, family()
    )  # Q8: the languages frozen at the draw (D-1966)
    print(
        f"AUTHOR-ACCEPT outcomes {json.dumps(res['outcomes'], sort_keys=True)} | entries and terms "
        f"{json.dumps(res['stats'], sort_keys=True)} | shards with no output {res['pending']}"
    )
    print(f"AUTHOR-ACCEPT by cell {json.dumps(res['by_cell'], sort_keys=True)}")
    _say(WN.outcome_lines(WN.load_state(Path(a.run))))
    return OK


def cmd_second_stage(a: argparse.Namespace) -> int:
    run = Path(a.run)
    S.require_installed(Path(a.agents_dir))  # before the store read; S.stage checks again
    _seeds, man, _sha = WN.load_draw(run)
    eng, _rec = engine(a)
    fi = frame_inputs()
    from sqlalchemy import text

    with eng.connect() as conn:
        from d3cap.common import assert_read_only

        assert_read_only(conn, a.expect_db)
        rows = conn.execute(text(D.DOCS_SQL)).all()
        conn.rollback()
    docs = {str(r[1]): D.Doc(str(r[0]), str(r[1]), r[2], str(r[3])) for r in rows}
    frame = D.Frame(
        docs, fi["manifest_rows"], fi["raw_kept"], fi["canon_kept"], fi["bprime"], fi["synthetic"]
    ).build()
    rec = WN.second_stage(
        run,
        tree(),
        list(frame.frame_all),
        agents_dir=Path(a.agents_dir),
        canary=a.canary,
    )
    print(f"SECOND-STAGE wave {rec['wave']} units {rec['units']} shards {len(rec['shards'])}")
    _say(S.dispatch_lines(rec, Path(a.run).absolute()))
    return OK


def cmd_second_accept(a: argparse.Namespace) -> int:
    res = WN.second_accept(Path(a.run), tree().canon_of)
    print(
        f"SECOND-ACCEPT outcomes {json.dumps(res['outcomes'], sort_keys=True)} | entries and windows "
        f"{json.dumps(res['stats'], sort_keys=True)} | shards with no output {res['pending']}"
    )
    return OK


def cmd_reconcile_stage(a: argparse.Namespace) -> int:
    rec = WN.reconcile_stage(Path(a.run), tree().canon_of, agents_dir=Path(a.agents_dir))
    print(f"RECONCILE-STAGE wave {rec['wave']} units {rec['units']} shards {len(rec['shards'])}")
    _say(S.dispatch_lines(rec, Path(a.run).absolute()))
    return OK


def cmd_reconcile_accept(a: argparse.Namespace) -> int:
    res = WN.reconcile_accept(
        Path(a.run), family()
    )  # Q8: the languages frozen at the draw (D-1966)
    print(
        f"RECONCILE-ACCEPT outcomes {json.dumps(res['outcomes'], sort_keys=True)} | decisions "
        f"{json.dumps(res['stats'], sort_keys=True)} | shards with no output {res['pending']}"
    )
    _say(WN.outcome_lines(WN.load_state(Path(a.run))))
    return OK


def _doc_ids(a: argparse.Namespace) -> dict[str, str]:
    from sqlalchemy import text

    eng, _rec = engine(a)
    with eng.connect() as conn:
        from d3cap.common import assert_read_only

        assert_read_only(conn, a.expect_db)
        got = {str(r[1]): str(r[0]) for r in conn.execute(text(D.DOCS_SQL)).all()}
        conn.rollback()
    return got


def cmd_freeze(a: argparse.Namespace) -> int:
    res = WN.freeze(Path(a.run), _doc_ids(a))
    print(
        f"FREEZE questions {res['questions']} | pack sha256 {res['pack_sha256']} | capture list sha256 "
        f"{res['list_sha256']} | draw manifest sha256 {res['draw_manifest_sha256']}"
    )
    return OK


def _store_read(a: argparse.Namespace) -> tuple[dict[str, str | None], str | None, bool]:
    """The audited store's document read (raw sha256 -> its label: Q5's presence; the labels are not Q8's source,
    D-1966) and its identity record's sha256 with whether it is the pinned one."""
    docs = _docs(a)
    idn = identity_sha(Path(a.identity))
    ok = (
        idn is not None
        and names_store(Path(a.identity), a.expect_db)
        and (a.expect_db != C.K0_DB or idn.startswith(C.K0_IDENTITY_SHA256))
    )
    return {s: d.language for s, d in docs.items()}, idn, ok


def names_store(identity: Path, db: str) -> bool:
    """m-8: an identity record is the store's only if it names that database (a merely readable record is not)."""
    import re

    try:
        text = identity.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(db) + r"(?![A-Za-z0-9_])", text) is not None


def cmd_item_audit(a: argparse.Namespace) -> int:
    run = Path(a.run).absolute()
    redraw = None
    if not a.skip_redraw:
        _res, rs, _stm, _ex = run_draw(a)
        redraw = D.keys_sha(rs)
    excl = D.s1_exclusions(S1_RUN_MAIN)
    tr = tree()
    store_docs, idn, ok = _store_read(a)

    def make() -> AU.Inputs:
        # m-8: each of the two runs rebuilds its inputs from disk (the pack, the list, the manifest, the state)
        return WN.item_audit_inputs(
            run,
            store_name=a.expect_db,
            identity_sha=idn,
            identity_ok=ok,
            store_docs=store_docs,
            raw_kept=D.raw_kept(),
            canon_of=tr.canon_of,
            family_of=family(),
            canon_files=len(tr),
            excluded_docs=frozenset(excl["docs"]),
            excluded_keys=frozenset(excl["keys"]),
            redraw_keys_sha=redraw,
            bprime=D.bprime_set(),
            kit_sha=S.kit_sha(),
            synthetic=D.synthetic_rows(REPO),
            inputs_now=D.input_shas(REPO),
        )

    lines, detail = AU.twice(make)
    # m-7: the detail first (overwritten on a repeat), then the counts file
    det = local_only(run / "local-only" / "audit" / f"{Path(a.out).stem}-{a.expect_db}.detail.json")
    det.parent.mkdir(parents=True, exist_ok=True)
    det.write_text(AU.detail_text(detail), encoding="utf-8")
    write_counts(Path(a.out), lines)
    _say(lines)
    return OK if lines[-1].startswith("ITEM-AUDIT verdict=PASS") else STOP


def cmd_audit_mark(a: argparse.Namespace) -> int:
    for sid in a.shard:
        S.mark(Path(a.run), sid)
    print(f"AUDIT-MARK shards {len(a.shard)}")
    return OK


def cmd_transcript_audit(a: argparse.Namespace) -> int:
    bad = 0
    for sid in a.shard:
        rc, summ = S.audit(Path(a.run), sid, [Path(t) for t in a.transcripts])
        bad += int(rc != 0)
        print(
            f"TRANSCRIPT-AUDIT shard {sid} clean {summ['clean']} of {summ['shards']} | classes "
            f"{json.dumps(summ['classes'], sort_keys=True)}"
        )
    return OK if not bad else STOP


def cmd_verify_installed(a: argparse.Namespace) -> int:
    probs = S.verify_installed(Path(a.agents_dir), Path(a.run))
    _say([f"VERIFY-INSTALLED problems {len(probs)}"] + [f"VERIFY-INSTALLED {p}" for p in probs])
    return OK if not probs else STOP


def contract_check(src: str, ref: str) -> tuple[str, bool]:
    """Lane A's contract read from its capture.py source: the label pattern, the unit separator, the list keys and
    (m-2) the --items separator the canary file is written for."""
    want_label = f'_LABEL = re.compile(r"{C.LANE_A_LABEL_RE}")'
    want_sep = f'UNIT_SEP = "{C.LANE_A_UNIT_SEP}"'
    ok_l, ok_s = want_label in src, want_sep in src
    keys_ok = all(f'"{k}"' in src or f"'{k}'" in src for k in C.LANE_A_LIST_KEYS)
    ok_i = C.LANE_A_ITEMS_SPLIT in src
    line = (
        f"CONTRACT lane A at {ref}: label pattern {'same' if ok_l else 'MOVED'} | unit separator "
        f"{'same' if ok_s else 'MOVED'} | list keys {'present' if keys_ok else 'MOVED'} | --items separator "
        f"{'same' if ok_i else 'MOVED'}"
    )
    return line, ok_l and ok_s and keys_ok and ok_i


def cmd_contract_check(a: argparse.Namespace) -> int:
    """Lane A's list contract re-read with git show at the hand-off."""
    src = subprocess.run(
        ["git", "-C", str(REPO), "show", f"{a.ref}:eval/tools/convask/capture.py"],
        capture_output=True,
        text=True,
        check=False,
    )
    if src.returncode != 0:
        raise Refused(f"git show {a.ref}:eval/tools/convask/capture.py failed")
    line, ok = contract_check(src.stdout, a.ref)
    print(line)
    return OK if ok else STOP


def _docs(a: argparse.Namespace) -> dict[str, D.Doc]:
    from sqlalchemy import text

    eng, _rec = engine(a)
    with eng.connect() as conn:
        from d3cap.common import assert_read_only

        assert_read_only(conn, a.expect_db)
        rows = conn.execute(text(D.DOCS_SQL)).all()
        conn.rollback()
    return {str(r[1]): D.Doc(str(r[0]), str(r[1]), r[2], str(r[3])) for r in rows}


def cmd_rehearse(a: argparse.Namespace) -> int:
    """THE REHEARSAL (card 2.9) -> AUDIT-C1.out, AUDIT-C3.out, AUDIT-RERUN.out (counts only) in --out-dir."""
    from . import rehearsal as RH
    from .util import sha_text

    S.require_installed(Path(a.agents_dir))  # the staging exercise stages through the same door
    run = Path(a.run).absolute()
    out_dir = Path(a.out_dir).absolute()
    draw_man = json.loads(Path(a.draw_manifest).read_text(encoding="utf-8"))
    lang_of = WN.languages_of(draw_man)  # D-1966: the draw's frozen languages, Q8's one source
    docs = _docs(a)
    fi = frame_inputs()
    frame = D.Frame(
        docs, fi["manifest_rows"], fi["raw_kept"], fi["canon_kept"], fi["bprime"], fi["synthetic"]
    ).build()
    tr = tree()
    fam = family()
    s1 = RH.s1_inputs(S1_RUN_MAIN)
    rows, man, counts = RH.build_fixture(
        s1,
        lang_of,
        draw_man["quotas"],
        tr.canon_of,
        fam,
        fi["synthetic"],
        fi["raw_kept"],
    )
    lo = run / "local-only" / "rehearsal"
    local_only(lo / "fixture-pack.jsonl").parent.mkdir(parents=True, exist_ok=True)
    (lo / "fixture-pack.jsonl").write_text(P.pack_text(RH.strip(rows)), encoding="utf-8")
    sweep: dict[str, Any] = {}
    for r in rows:
        spans = [
            (str(p["doc_sha256"]), int(p["char_start"]), int(p["char_start"]) + len(str(p["text"])))
            for p in r["_seed"]["passages"]
        ]
        _pool, sweep[r["item_id"]] = W.pool_for(
            tr, r["item_id"], r["terms"], list(frame.frame_all), spans, lang_of
        )
    store = AU.Store(
        a.expect_db,
        identity_sha(C.K0_IDENTITY),
        frozenset(docs),
        (identity_sha(C.K0_IDENTITY) or "").startswith(C.K0_IDENTITY_SHA256),
    )
    make = RH.audit_inputs(
        rows,
        man,
        draw_man,
        store,
        fi["raw_kept"],
        tr.canon_of,
        fam,
        len(tr),
        sweep,
        fi["bprime"],
        S.kit_sha(),
        lang_of,
        fi["synthetic"],
        RH.fixture_exclusions(s1, rows),
    )
    pack = RH.strip(rows)
    good, _detail = AU.twice(make)
    good2, _d2 = AU.twice(make)
    v_good = AU.rule_verdict(good)
    head = (
        f"REHEARSAL hybrid (card 2.9) card {C.CARD_REV} {C.CARD_SHA256[:16]} | kit {S.kit_sha()[:16]} | store "
        f"{a.expect_db} | fixture questions {len(rows)} | build counts {json.dumps(dict(sorted(counts.items())), sort_keys=True)}"
    )
    bad_lines, bad_ok = [], 0
    bad = RH.known_bad(pack, make().manifest, make())
    for name, (rule, want, p, over) in bad.items():
        lines, _d = AU.run(make(p, **over))
        v, fails = AU.rule_verdict(lines), AU.failing(lines)
        own = v == want and rule in fails
        bad_ok += int(own)
        bad_lines.append(
            f"C3 KNOWN-BAD {name} verdict={v} rule {rule} {'refused on its own rule' if own else 'NOT refused on its own rule'} | failing {','.join(fails) or 'none'}"
        )
    n_bad = len(bad)
    rules_hit = sorted({r for r, _w, _p, _o in bad.values()}, key=lambda q: int(q[1:]))
    re_lines, _d = AU.run(make(RH.reserialise(pack)))
    g_lines, _d = AU.run(make())
    same_v = AU.rule_verdict(re_lines) == AU.rule_verdict(g_lines)
    same_sha = P.pack_sha(RH.reserialise(pack)) == P.pack_sha(pack)
    ws = RH.whitespace_variants(pack, tr.canon_of)
    c1 = [head]
    c1.append(
        f"C1 IRRELEVANT order-keys-whitespace verdict equal: {AU.rule_verdict(re_lines)} = {AU.rule_verdict(g_lines)} | canonical pack sha256 equal yes"
        if same_v and same_sha
        else f"C1 IRRELEVANT order-keys-whitespace verdict DIFFERS or sha differs: {AU.rule_verdict(re_lines)} / {AU.rule_verdict(g_lines)} | sha equal {same_sha}"
    )
    c1.append(
        f"C1 IRRELEVANT quotes damaged only in whitespace runs or format codepoints located to the exact slice "
        f"{ws.get('located_exact', 0)} of {ws.get('tried', 0)} (holding a ZWNJ {ws.get('with_zwnj', 0)}) | the same damage on a "
        f"wrong quote refused {ws.get('wrong_refused', 0)} of {ws.get('wrong_tried', 0)}"
    )
    all_rules = rules_hit == list(AU.RULES)
    c1.append(
        f"C1 ATTRIBUTION refusals by rule Q1-Q12: every known-bad copy refused on its own rule {bad_ok} of {n_bad}, one or "
        f"more a rule for all 12 rules | every audit problem names its rule | acceptance refusals of the fixture build "
        f"recorded as outcomes {sum(v for k, v in counts.items() if k.startswith('skipped') or k.startswith('entry_removed') or k == 'fact_removed')}"
        if bad_ok == n_bad and all_rules
        else f"C1 ATTRIBUTION known-bad copies refused on their own rule {bad_ok} of {n_bad} | rules covered {','.join(rules_hit)}"
    )
    sweep_lines, sweep_ok = RH.term_count_lines(tr, rows)
    c1 += sweep_lines
    sha1, sha2 = sha_text("\n".join(good)), sha_text("\n".join(good2))
    ex_root = next(
        lo / f"exercise-{n:02d}" for n in range(1, 100) if not (lo / f"exercise-{n:02d}").exists()
    )
    ex = RH.staging_exercise(
        ex_root,
        rows,
        tr.canon_of,
        fam,
        tr,
        list(frame.frame_all),
        lang_of,
        agents_dir=Path(a.agents_dir),
    )
    ex_ok = (
        all(v.get("unclean", 0) == 0 and v.get("clean", 0) > 0 for v in ex["audits"].values())
        and ex["advisor_refused"]
        and ex["reconciled"] == ex["seeds"]
    )
    mb = RH.meter_both_ways(ex_root, Path(ex["transcripts"]))
    meter_ok = mb == {"go": OK, "stop": STOP, "refused": REFUSED}
    no_dispatch = not (run / "stage").exists()
    c3 = [
        head,
        f"C3 KNOWN-GOOD rehearsal pack verdict={v_good} | failing rules {','.join(AU.failing(good)) or 'none'} | fixture fields named on the report's face",
    ]
    c3 += bad_lines
    c3.append(
        f"DETERMINISTIC two runs one sha256 {sha1}"
        if sha1 == sha2
        else f"DETERMINISTIC two runs two sha256 {sha1} {sha2}"
    )
    c3.append(
        f"STAGING EXERCISE shards author {ex['author_shards']} second {ex['second_shards']} reconcile {ex['reconcile_shards']} | transcript audits {json.dumps(ex['audits'], sort_keys=True)} | a stand-in advisor call refused {'yes' if ex['advisor_refused'] else 'NO'} | accepted author {json.dumps(ex['author_outcomes'], sort_keys=True)} second {json.dumps(ex['second_outcomes'], sort_keys=True)} reconcile {json.dumps(ex['reconcile_outcomes'], sort_keys=True)} | reconciled {ex['reconciled']} of {ex['seeds']}"
    )
    c3.append(
        f"METER REHEARSAL (review B.1) on the exercise's stand-in transcripts: at {C.APPROVED_TOTAL:,} exit "
        f"{mb['go']} (GO) | at a total under the billed tokens exit {mb['stop']} (STOP) | a spent shard with no "
        f"transcript exit {mb['refused']} (REFUSED) | both ways {'yes' if meter_ok else 'NO'}"
    )
    complete = (
        v_good == C.PASS
        and bad_ok == n_bad
        and all_rules
        and same_v
        and same_sha
        and sha1 == sha2
        and ex_ok
        and meter_ok
        and sweep_ok
        and no_dispatch
        and good[-1].endswith("byte-identical yes")
    )
    c3.append(
        "STAGING rehearsal complete before the first dispatch: C1 both, C3 both ways (a known-bad for every rule), the "
        "re-run, the staging exercise, the meter both ways and the sweep's reading pass; the run root holds no staged "
        "wave"
        if complete
        else f"STAGING rehearsal NOT complete: known-good {v_good} | known-bad own rule {bad_ok} of {n_bad} (all rules {all_rules}) | "
        f"C1 {same_v and same_sha} | rerun {sha1 == sha2} | exercise {ex_ok} | meter {meter_ok} | sweep reading {sweep_ok} | "
        f"run root unstaged {no_dispatch}"
    )
    rr = (
        [head]
        + good
        + [
            f"RERUN second run byte-identical: yes | report sha256 {sha1} | verdict {v_good} both runs"
            if sha1 == sha2 and good[-1].endswith("byte-identical yes")
            else f"RERUN second run differs: {sha1} {sha2}"
        ]
    )
    write_counts(out_dir / "AUDIT-C1.out", c1)
    write_counts(out_dir / "AUDIT-C3.out", c3)
    write_counts(out_dir / "AUDIT-RERUN.out", rr)
    _say(c1 + c3 + rr[-1:])
    return OK if complete else STOP


def cmd_g1(a: argparse.Namespace) -> int:
    from . import grading as G

    pack = read_jsonl(Path(a.pack))
    texts = {str(r["unit_id"]): r for r in read_jsonl(Path(a.texts))}
    lines, go = G.g1_volume(
        pack,
        texts,
        fixed_bytes=a.fixed_bytes,
        billed_authoring=a.billed_authoring,
        approved=a.approved,
    )
    lines.insert(
        0, f"G-1 approval {a.approved:,} ({a.ruling}) | card {C.CARD_REV} {C.CARD_SHA256[:16]}"
    )
    write_counts(Path(a.out), lines)
    _say(lines)
    return OK if go else STOP


def cmd_meter(a: argparse.Namespace) -> int:
    """THE METER (review B.1): read before every dispatch wave; exit 3 when a governing line stops."""
    from . import meter as M

    m = M.measure([Path(r) for r in a.runs], [Path(t) for t in a.transcripts])
    lines, stop = M.lines_for(
        m,
        approved=a.approved,
        ruling=a.ruling,
        wave=a.wave,
        trial=a.trial,
        grading_still=json.loads(a.grading_still_json) if a.grading_still_json else None,
    )
    _say(lines)
    return STOP if stop else OK


def cmd_canary_check(a: argparse.Namespace) -> int:
    lines, stop = WN.canary_check(Path(a.run), D.raw_kept(), tree().canon_of, family())
    _say(lines)
    return STOP if stop else OK


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trialkit", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(
        name: str, fn: Any, helptext: str, *, run: bool = True, live: bool = False
    ) -> argparse.ArgumentParser:
        s = sub.add_parser(name, help=helptext)
        if run:
            s.add_argument(
                "--run",
                default=str(C.RUN_ROOT),
                help="the run root (texts only under its local-only/)",
            )
        if live:
            s.add_argument("--expect-db", required=True, choices=list(C.STORES))
            s.add_argument(
                "--dsn-env",
                required=True,
                help="the NAME of the environment variable holding a DSN",
            )
        s.set_defaults(fn=fn)
        return s

    add("pins", cmd_pins, "check every pin and print the kit sha256", run=False)
    s = add(
        "draw",
        cmd_draw,
        "the draw on the store (READ ONLY); --dry-run writes counts only",
        live=True,
    )
    s.add_argument("--dry-run", action="store_true")
    s.add_argument(
        "--out-dir", help="where DRAW-T(.dryrun).out and the manifest go (default <run>/pack)"
    )
    add(
        "redraw-check",
        cmd_redraw_check,
        "re-run the draw and compare its keys sha256 with the frozen manifest",
        live=True,
    )
    s = add("author-stage", cmd_author_stage, "stage an AUTHOR wave (W-1 canary or W-2 main)")
    s.add_argument("--which", required=True, choices=["canary", "main"])
    s.add_argument("--agents-dir", required=True, help="the installed seat definitions")
    add("author-accept", cmd_author_accept, "AUTHOR acceptance by code (no store read, D-1966)")
    s = add("second-stage", cmd_second_stage, "the sweep and the SECOND wave (W-3)", live=True)
    s.add_argument(
        "--canary", action="store_true", help="stage only the first shard (W-3's canary)"
    )
    s.add_argument("--agents-dir", required=True, help="the installed seat definitions")
    add("second-accept", cmd_second_accept, "SECOND acceptance by code")
    s = add("reconcile-stage", cmd_reconcile_stage, "the RECONCILE wave (W-4)")
    s.add_argument("--agents-dir", required=True, help="the installed seat definitions")
    add(
        "reconcile-accept",
        cmd_reconcile_accept,
        "RECONCILE acceptance and the gold (no store read, D-1966)",
    )
    add("freeze", cmd_freeze, "T, the pack and the capture list (local-only)", live=True)
    s = add(
        "item-audit", cmd_item_audit, "the T-FIT audit Q1-Q12 twice -> ITEM-AUDIT.out", live=True
    )
    s.add_argument(
        "--identity", required=True, help="the store's identity record (K0: the pinned file)"
    )
    s.add_argument("--out", required=True)
    s.add_argument(
        "--skip-redraw",
        action="store_true",
        help="Q3 then reads NO READING (the re-run is part of it)",
    )
    s = add("audit-mark", cmd_audit_mark, "mark shards before their dispatch (round_audit)")
    s.add_argument("--shard", nargs="+", required=True)
    s = add(
        "transcript-audit",
        cmd_transcript_audit,
        "audit shards' transcripts after their dispatch (round_audit)",
    )
    s.add_argument("--shard", nargs="+", required=True)
    s.add_argument("--transcripts", nargs="+", required=True)
    s = add(
        "verify-installed",
        cmd_verify_installed,
        "the installed agent types against the kit's fork files",
    )
    s.add_argument("--agents-dir", required=True)
    s = add(
        "contract-check",
        cmd_contract_check,
        "lane A's list contract re-read with git show",
        run=False,
    )
    s.add_argument("--ref", default=C.LANE_A_COMMIT)
    s = add(
        "rehearse",
        cmd_rehearse,
        "the zero-cost hybrid rehearsal -> AUDIT-C1/C3/RERUN.out",
        live=True,
    )
    s.add_argument("--agents-dir", required=True, help="the installed seat definitions")
    s.add_argument(
        "--draw-manifest",
        required=True,
        help="a draw manifest (a dry run's) for the real statement list",
    )
    s.add_argument(
        "--out-dir", required=True, help="where the counts files go (e.g. <run>/rehearsal)"
    )
    s = add(
        "g1", cmd_g1, "G-1: the grading text volume from the frozen capture (zero cost)", run=False
    )
    for k in ("pack", "texts", "out"):
        s.add_argument(f"--{k}", required=True)
    s.add_argument("--billed-authoring", type=int, required=True)
    s.add_argument("--approved", type=int, required=True)
    s.add_argument("--ruling", required=True)
    s.add_argument("--fixed-bytes", type=int, default=8_000)
    s = add(
        "meter",
        cmd_meter,
        "the meter (review B.1): ADMISSION / AUTHORING STOP / TRIAL STOP",
        run=False,
    )
    s.add_argument(
        "--runs",
        nargs="+",
        required=True,
        help="every run root (the authoring root with the grading root)",
    )
    s.add_argument("--transcripts", nargs="+", required=True, help="every transcript directory")
    s.add_argument("--approved", type=int, required=True)
    s.add_argument("--ruling", required=True)
    s.add_argument(
        "--wave",
        help="the wave about to be dispatched (its ADMISSION; the AUTHORING STOP for authors)",
    )
    s.add_argument("--trial", action="store_true", help="read the TRIAL STOP (from G-2 on)")
    s.add_argument(
        "--grading-still-json",
        default=None,
        help='{"grader-cited": text tokens, "grader-paired": ...} (G-1); REQUIRED with --trial (m-3)',
    )
    add(
        "canary-check",
        cmd_canary_check,
        "W-1's STOP rules by code (after author-accept on the canary)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    from oi791s1.pins import Refused as S1Refused

    a = parser().parse_args(argv)
    try:
        return int(a.fn(a))
    except (
        Refused,
        S1Refused,
    ) as exc:  # the S1 primitives the kit reuses refuse with their own class
        print(f"TRIALKIT REFUSED: {exc}", file=sys.stderr)
        return REFUSED
