"""The freeze rule of B1's capture (CARD-B1-EXT r1 4.3, its C0 and C1 / C3 / C4 / STAGING lines): code over files
only, no model, no clock, no database (SENS.02: form DETERMINISTIC).

    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m convask.freeze sums  --run-root R
    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m convask.freeze check --run-root R [--run-root R2 ...] --list-sha S
    PYTHONPATH=$PWD/src:$PWD/eval/tools python -m convask.freeze rehearse --run-root R --list-sha S --out-dir D

PASS iff all of F1-F8 hold over the run roots pooled as one capture:
  F1 every planned unit (question x arm x run) has exactly one record with a terminal product outcome (card 8.2);
  F2 every text field's sha256 in records.jsonl equals the stored text's; SHA256SUMS verifies and lists every file;
  F3 every alias's identity and its gateway settings equal at the start and the end of each leg and across the legs
     pooled; the two embed checks hold: (a) the reference probe of each retrieval embed alias at both ends of each leg,
     (b) the store-side re-embed with its fixed n and floor;
  F4 run.json's pins complete and equal across the legs ("runs the pin" true, the tool commit, km.toml / uv.lock,
     the host-local files, the environment, pgvector);
  F5 nothing written outside the run root (the ledger directory under it; the paths canary's list empty);
  F6 the copy's table counters changed in no table outside the registered write list and the retrieval-read digests
     are equal at both reads;
  F7 the capture list's sha256 equals the list the C2 audit read;
  F8 the leg's ledger holds 0 rows whose alias is outside the card's 3.3 list (km-verify above all) and no unit had a
     call refused.
A refusal on F1 or F2 naming units is FAIL (re-capture those units); a refusal on F3-F8, or a check that cannot run, is
NO READING (void the leg). The unit manifest is the sha256 of each unit record's canonical JSON, sorted by unit id: two
frozen sets that differ only in record order, JSON key order or whitespace read the same verdict and the same manifest
(C1); a text's bytes are hashed as delivered, so a whitespace-codepoint change in an answer is a different hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import stat
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from convask.calls import ALLOWED_ALIASES, canonical_sha, ledger_alias_problems

PASS, FAIL, NO_READING = "PASS", "FAIL", "NO READING"
SUMS = "SHA256SUMS"
#: files the sums never list (written after the sums, or by this checker)
UNLISTED_PREFIXES: tuple[str, ...] = (SUMS, "FREEZE")
TERMINAL = frozenset(
    {"answered", "answered_flagged", "abstained", "empty_answer", "ended_by_length"}
)
TEXT_FIELDS: tuple[str, ...] = ("answer", "draft", "blocks", "writer_request", "trace")
#: the identity fields compared at both ends (PLANE.07 / PLANE.24); gpu_memory_utilization is report-only (PLANE.25)
IDENTITY_FIELDS: tuple[str, ...] = (
    "served_id",
    "root",
    "max_model_len",
    "vllm_version",
    "cache_dtype",
    "block_size",
    "enable_prefix_caching",
    "engine",
)
PIN_KEYS: tuple[str, ...] = (
    "pin",
    "pin_tree",
    "km_toml_sha256",
    "uv_lock_sha256",
    "host_local",
    "environment",
    "pgvector",
)


def _text_sha(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return hashlib.sha256(v.encode("utf-8")).hexdigest()
    return canonical_sha(v)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").split("\n") if x.strip()]


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _listed(root: Path) -> list[str]:
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            if not rel.startswith(UNLISTED_PREFIXES):
                out.append(rel)
    return out


def write_sums(root: Path) -> Path:
    """SHA256SUMS over every file of the run root (sha256sum's format; sorted)."""
    lines = [f"{_file_sha(root / rel)}  {rel}" for rel in _listed(root)]
    path = root / SUMS
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def make_readonly(root: Path) -> None:
    """After PASS (card 4.3): every file and directory of the run root read-only."""
    for p in sorted(root.rglob("*"), reverse=True):
        mode = p.stat().st_mode
        p.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    root.chmod(root.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def unit_manifest(records: Iterable[Mapping[str, Any]]) -> list[tuple[str, str]]:
    return sorted((str(r["unit_id"]), canonical_sha(r)) for r in records if r.get("type") == "unit")


# ------------------------------------------------------------------------------------------------ the rules


def _f1(run: Mapping[str, Any], records: Sequence[Mapping[str, Any]]) -> list[str]:
    planned = list(run.get("planned_units") or ())
    if not planned:
        return ["F1 cannot run: run.json lists no planned units"]
    units: dict[str, list[Mapping[str, Any]]] = {}
    for r in records:
        if r.get("type") == "unit":
            units.setdefault(str(r["unit_id"]), []).append(r)
    errs = {str(r["unit_id"]) for r in records if r.get("type") == "unit_error"}
    out = []
    for u in sorted(set(planned)):
        got = units.get(u, [])
        if not got:
            out.append(f"F1 unit {u} missing" + (" (unit_error)" if u in errs else ""))
        elif len(got) > 1:
            out.append(f"F1 unit {u} has {len(got)} records")
        elif got[0].get("outcome") not in TERMINAL:
            out.append(f"F1 unit {u} outcome {got[0].get('outcome')!r} is not terminal")
    for u in sorted(set(units) - set(planned)):
        out.append(f"F1 unit {u} is not planned")
    return out


def _f2(
    root: Path, records: Sequence[Mapping[str, Any]], texts: Sequence[Mapping[str, Any]]
) -> list[str]:
    out = []
    by_id: dict[str, Mapping[str, Any]] = {}
    for t in texts:
        by_id[str(t.get("unit_id"))] = t
    for r in records:
        if r.get("type") != "unit":
            continue
        t = by_id.get(str(r["unit_id"]))
        if t is None:
            out.append(f"F2 unit {r['unit_id']} has no stored text")
            continue
        want = r.get("text_sha256") or {}
        for f in TEXT_FIELDS:
            if want.get(f) != _text_sha(t.get(f)):
                out.append(f"F2 unit {r['unit_id']} text field {f} sha256 differs")
    sums = root / SUMS
    if not sums.exists():
        return [*out, "F2 SHA256SUMS missing"]
    listed: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        if line.strip():
            sha, _, rel = line.partition("  ")
            listed[rel] = sha
    for rel in _listed(root):
        if rel not in listed:
            out.append(f"F2 {rel} not in SHA256SUMS")
        elif listed[rel] != _file_sha(root / rel):
            out.append(f"F2 {rel} sha256 differs from SHA256SUMS")
    for rel in sorted(set(listed) - set(_listed(root))):
        out.append(f"F2 {rel} listed but absent")
    return out


def _identity_core(rec: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return None if rec is None else {k: rec.get(k) for k in IDENTITY_FIELDS}


def _f3(runs: Sequence[Mapping[str, Any]]) -> list[str]:
    out = []
    starts = []
    for i, run in enumerate(runs):
        ident = run.get("identity") or {}
        if not ident.get("start"):
            out.append(f"F3 leg {i}: no identity at the start")
            continue
        if ident.get("void"):
            out.append(f"F3 leg {i}: identity void {ident.get('void', {}).get('label')}")
        for c in ident.get("checks") or ():
            if c.get("changed") or c.get("unreadable"):
                out.append(f"F3 leg {i}: identity moved at {c.get('label')}")
        if not any(c.get("label") == "end" for c in ident.get("checks") or ()):
            out.append(f"F3 leg {i}: no identity read at the end")
        starts.append({a: _identity_core(r) for a, r in sorted((ident.get("start") or {}).items())})
        s0, s1 = run.get("serve_start"), run.get("serve_end")
        if not s0 or not s1:
            out.append(f"F3 leg {i}: the gateway settings were not read at both ends")
        else:
            g0 = {a: v.get("sha256") for a, v in (s0.get("gateway_settings") or {}).items()}
            g1 = {a: v.get("sha256") for a, v in (s1.get("gateway_settings") or {}).items()}
            if g0 != g1 or not g0:
                out.append(f"F3 leg {i}: the gateway settings moved inside the leg")
        from convask import pins as P

        live = run.get("adapter") == "live"
        ref = run.get("embed_reference") or {}
        for end in ("start", "end"):
            checks = ref.get(end) or []
            if isinstance(checks, Mapping):  # a reader that raised (m-R2)
                out.append(f"F3 (a) leg {i}: the reference probe raised at the {end}")
                continue
            if not checks:
                out.append(f"F3 (a) leg {i}: no reference probe at the {end}")
            for c in checks:
                if not c.get("ok"):
                    out.append(
                        f"F3 (a) leg {i}: {c.get('alias')} reference probe missed at the {end}"
                    )
                if live and c.get("floor") != P.REFERENCE_FLOOR:
                    out.append(f"F3 (a) leg {i}: the reference floor is not D-1988's")
        store = run.get("embed_store")
        if not store or not store.get("ok"):
            out.append(f"F3 (b) leg {i}: the store-side embed check did not hold")
        elif live and (store.get("n"), store.get("floor"), store.get("seed")) != (
            P.STORE_CHECK_N,
            P.STORE_CHECK_FLOOR,
            P.STORE_CHECK_SEED,
        ):
            out.append(f"F3 (b) leg {i}: n / floor / seed are not D-1988's (X-3)")
    if len({canonical_sha(s) for s in starts}) > 1:
        out.append("F3 the legs pooled started on different identities")
    gw = {
        canonical_sha(
            {
                a: v.get("sha256")
                for a, v in ((r.get("serve_start") or {}).get("gateway_settings") or {}).items()
            }
        )
        for r in runs
    }
    if len(gw) > 1:
        out.append("F3 the legs pooled ran under different gateway settings")
    return out


def _f4(runs: Sequence[Mapping[str, Any]]) -> list[str]:
    out = []
    seen = set()
    for i, run in enumerate(runs):
        missing = [k for k in PIN_KEYS if run.get(k) in (None, {}, [])]
        if missing:
            out.append(f"F4 leg {i}: pins missing {missing}")
            continue
        tree = run["pin_tree"]
        if not tree.get("equal"):
            out.append(f"F4 leg {i}: the tree is not the pin's ({tree.get('differ')})")
        if not tree.get("tool_commit") or tree.get("tool_dirty"):
            out.append(f"F4 leg {i}: the tool's commit is not recorded clean")
        if not (run.get("host_local") or {}).get("ok"):
            out.append(f"F4 leg {i}: a host-local file differs from PR-3's")
        if not (run.get("environment") or {}).get("equal"):
            out.append(f"F4 leg {i}: the installed environment differs from the pin's uv.lock")
        seen.add(
            canonical_sha(
                {
                    "pin": (run.get("pin") or {}).get("commit"),
                    "tool": tree.get("tool_commit"),
                    "km_toml": run.get("km_toml_sha256"),
                    "uv_lock": run.get("uv_lock_sha256"),
                    "host_local": run.get("host_local"),
                    "env": (run.get("environment") or {}).get("installed_sha256"),
                    "pgvector": run.get("pgvector"),
                }
            )
        )
    if len(seen) > 1:
        out.append("F4 the legs pooled differ in their pins")
    return out


def _f5(roots: Sequence[Path], runs: Sequence[Mapping[str, Any]]) -> list[str]:
    out = []
    for i, (root, run) in enumerate(zip(roots, runs, strict=True)):
        led = ((run.get("ledger_env") or {}).get("KM_GATEWAY_LEDGER_DIR")) or run.get("ledger_dir")
        # the run root AS THE LEG RAN (a verified second copy of a frozen set lives elsewhere, card 4.4)
        leg_root = Path(run.get("run_root") or root)
        if not led:
            out.append(f"F5 leg {i}: no ledger directory recorded")
        else:
            try:
                Path(led).relative_to(leg_root)
            except ValueError:
                out.append(f"F5 leg {i}: the ledger directory is outside the run root")
        canary = run.get("paths_canary")
        if canary is None:
            out.append(f"F5 leg {i}: no paths canary record")
        elif canary.get("outside_run_root"):
            out.append(
                f"F5 leg {i}: {len(canary['outside_run_root'])} file(s) written outside the run root"
            )
    return out


def _f6(runs: Sequence[Mapping[str, Any]]) -> list[str]:
    from convask.pins import REGISTERED_WRITES, census_problems

    out = []
    for i, run in enumerate(runs):
        c = run.get("census")
        if not c or c.get("before") is None or c.get("after") is None:
            out.append(f"F6 leg {i}: no table census at both reads")
            continue
        out.extend(
            f"{p} (leg {i})"
            for p in census_problems(
                c["before"],
                c["after"],
                registered=c.get("registered") or REGISTERED_WRITES,
                digest_before=c.get("digest_before"),
                digest_after=c.get("digest_after"),
            )
        )
        if c.get("digest_before") is None or c.get("digest_after") is None:
            out.append(f"F6 leg {i}: no retrieval-read digest at both reads")
    return out


def _f7(runs: Sequence[Mapping[str, Any]], list_sha: str | None) -> list[str]:
    if not list_sha:
        return ["F7 cannot run: no audited capture-list sha256 given"]
    return [
        f"F7 leg {i}: the capture list is not the audited one"
        for i, r in enumerate(runs)
        if r.get("capture_list_sha256") != list_sha
    ]


def _f8(
    roots: Sequence[Path], runs: Sequence[Mapping[str, Any]], records: Sequence[Mapping[str, Any]]
) -> list[str]:
    out = []
    for i, (root, run) in enumerate(zip(roots, runs, strict=True)):
        allowed = run.get("allowed_aliases") or ALLOWED_ALIASES
        rows = []
        for f in sorted((root / "ledger").rglob("*.jsonl")) if (root / "ledger").exists() else []:
            rows.extend(_read_jsonl(f))
        if not rows:
            out.append(f"F8 leg {i}: the leg's ledger holds no rows")
        out.extend(f"{p} (leg {i})" for p in ledger_alias_problems(rows, allowed))
    for r in records:
        if r.get("type") == "unit" and ((r.get("calls") or {}).get("refused")):
            out.append(f"F8 unit {r['unit_id']} had a call refused")
    return out


def check(
    roots: Sequence[Path], *, list_sha: str | None, allow_rehearsal: bool = False
) -> dict[str, Any]:
    """The verdict over the run roots pooled as one capture. Deterministic: files only, sorted output. A REHEARSAL
    root (run.json ``adapter: rehearse``) is never B1 evidence: NO READING by F4 unless ``allow_rehearsal`` (only
    :func:`rehearse` passes it)."""
    roots = [Path(r) for r in roots]
    runs: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    per_root_records: list[list[dict[str, Any]]] = []
    rules: dict[str, list[str]] = {f"F{i}": [] for i in range(1, 9)}
    for root in roots:
        if not (root / "run.json").exists():
            rules["F4"].append(f"F4 {root.name}: no run.json")
            runs.append({})
            per_root_records.append([])
            continue
        runs.append(json.loads((root / "run.json").read_text(encoding="utf-8")))
        recs = _read_jsonl(root / "records.jsonl")
        per_root_records.append(recs)
        records.extend(recs)
    planned = sorted({u for r in runs for u in r.get("planned_units") or ()})
    rules["F1"] = _f1({"planned_units": planned}, records)
    for root, recs in zip(roots, per_root_records, strict=True):
        rules["F2"].extend(_f2(root, recs, _read_jsonl(root / "local-only" / "texts.jsonl")))
    rules["F3"] = _f3(runs)
    rules["F4"].extend(_f4(runs))
    if not allow_rehearsal:
        rules["F4"].extend(
            f"F4 leg {i}: a rehearsal root (adapter {r.get('adapter')}) is never B1 evidence"
            for i, r in enumerate(runs)
            if r.get("adapter") != "live"
        )
    rules["F5"] = _f5(roots, runs)
    rules["F6"] = _f6(runs)
    rules["F7"] = _f7(runs, list_sha)
    rules["F8"] = _f8(roots, runs, records)
    hard = rules["F3"] or rules["F4"] or rules["F5"] or rules["F6"] or rules["F7"] or rules["F8"]
    verdict = NO_READING if hard else (FAIL if rules["F1"] or rules["F2"] else PASS)
    manifest = unit_manifest(records)
    return {
        "verdict": verdict,
        "rules": {k: sorted(v) for k, v in rules.items()},
        "units": len(manifest),
        "unit_manifest_sha256": canonical_sha(manifest),
        "refused_units": sorted(
            {p.split()[2] for p in rules["F1"] + rules["F2"] if p.split()[1] == "unit"}
        ),
    }


def report(res: Mapping[str, Any]) -> str:
    lines = [
        f"FREEZE verdict={res['verdict']}",
        f"FREEZE units={res['units']} unit_manifest_sha256={res['unit_manifest_sha256']}",
    ]
    for rule, probs in res["rules"].items():
        lines.append(f"{rule} {'ok' if not probs else 'refused ' + str(len(probs))}")
        lines.extend(f"  {p}" for p in probs)
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------ the rehearsal


def _rewrite_jsonl(path: Path, rng: random.Random) -> None:
    rows = _read_jsonl(path)
    rng.shuffle(rows)
    out = []
    for r in rows:
        keys = list(r)
        rng.shuffle(keys)
        out.append(
            json.dumps({k: r[k] for k in keys}, separators=(" ,", ":  "), ensure_ascii=False)
        )
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _variant(src: Path, dst: Path) -> None:
    """The same frozen set re-written with its records in another order, other key order and other JSON whitespace."""
    shutil.copytree(src, dst)
    for p in (dst / SUMS, *dst.glob("FREEZE*")):
        if p.exists():
            p.unlink()
    rng = random.Random(1165)
    _rewrite_jsonl(dst / "records.jsonl", rng)
    _rewrite_jsonl(dst / "local-only" / "texts.jsonl", rng)
    run = json.loads((dst / "run.json").read_text(encoding="utf-8"))
    (dst / "run.json").write_text(json.dumps(run, indent=3), encoding="utf-8")
    write_sums(dst)


def _known_bad(src: Path, dst: Path, kind: str) -> None:
    shutil.copytree(src, dst)
    if kind == "unit_removed":
        rows = _read_jsonl(dst / "records.jsonl")
        first = next(i for i, r in enumerate(rows) if r.get("type") == "unit")
        del rows[first]
        (dst / "records.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
        )
        write_sums(dst)
    elif kind == "text_byte":
        p = dst / "local-only" / "texts.jsonl"
        rows = _read_jsonl(p)
        rows[0]["answer"] = (rows[0].get("answer") or "") + " "
        p.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
    elif kind == "store_check_failed":
        run = json.loads((dst / "run.json").read_text(encoding="utf-8"))
        run["embed_store"] = {**(run.get("embed_store") or {}), "ok": False}
        (dst / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True), encoding="utf-8")
        write_sums(dst)
    elif kind == "identity_moved":
        run = json.loads((dst / "run.json").read_text(encoding="utf-8"))
        checks = run["identity"]["checks"]
        end = next(c for c in checks if c.get("label") == "end")
        alias = sorted(run["identity"]["start"])[0]
        end["changed"] = {alias: {"root": ["/models/start", "/models/end"]}}
        (dst / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True), encoding="utf-8")
        write_sums(dst)
    else:  # pragma: no cover
        raise ValueError(kind)


def _rule_of(res: Mapping[str, Any]) -> str:
    return ",".join(k for k, v in res["rules"].items() if v) or "-"


class NotARehearsal(RuntimeError):
    """``freeze rehearse`` was pointed at a root that a rehearsal capture did not write (L-5)."""


def rehearse(root: Path, *, list_sha: str | None, work: Path) -> dict[str, str]:
    """The rehearsal's three outputs (card C1, C3, C4 RERUN, DETERMINISTIC, STAGING keys), from a frozen REHEARSAL set
    (a root ``capture run --rehearse`` wrote: run.json ``adapter: rehearse``; any other root is refused, L-5)."""
    run = (
        json.loads((Path(root) / "run.json").read_text(encoding="utf-8"))
        if (Path(root) / "run.json").exists()
        else {}
    )
    if run.get("adapter") != "rehearse":
        raise NotARehearsal(
            f"{root} is not a rehearsal capture's root (adapter {run.get('adapter')!r}); the card's STAGING / C3 lines "
            "come only from a `capture run --rehearse` root"
        )
    db = (run.get("preflight") or {}).get("database")
    work.mkdir(parents=True, exist_ok=True)
    good = check([root], list_sha=list_sha, allow_rehearsal=True)
    var_dir = work / "c1-variant"
    shutil.rmtree(var_dir, ignore_errors=True)
    _variant(root, var_dir)
    var = check([var_dir], list_sha=list_sha, allow_rehearsal=True)
    same = (
        var["verdict"] == good["verdict"]
        and var["unit_manifest_sha256"] == good["unit_manifest_sha256"]
    )
    bads = {}
    for kind in ("unit_removed", "text_byte", "identity_moved", "store_check_failed"):
        d = work / f"c3-{kind}"
        shutil.rmtree(d, ignore_errors=True)
        _known_bad(root, d, kind)
        bads[kind] = check([d], list_sha=list_sha, allow_rehearsal=True)
    c1 = [
        (
            f"C1 IRRELEVANT order-keys-whitespace verdict equal: {good['verdict']} / {var['verdict']}, unit manifest "
            f"equal"
            if same
            else f"C1 IRRELEVANT order-keys-whitespace verdict DIFFERS: {good['verdict']} / "
            f"{var['verdict']}"
        ),
        "C1 ATTRIBUTION refusals by rule F1-F8: "
        + "; ".join(f"{k} -> {_rule_of(v)}" for k, v in sorted(bads.items())),
    ]
    c3 = [
        f"C3 KNOWN-GOOD complete set verdict={good['verdict']} units={good['units']}",
        f"C3 KNOWN-BAD one unit removed verdict={bads['unit_removed']['verdict']} rule="
        f"{_rule_of(bads['unit_removed'])}",
        f"C3 KNOWN-BAD-2 one text byte changed after the manifest verdict={bads['text_byte']['verdict']} rule="
        f"{_rule_of(bads['text_byte'])}",
        f"C3 KNOWN-BAD-3 an identity field moved between the ends verdict={bads['identity_moved']['verdict']} rule="
        f"{_rule_of(bads['identity_moved'])}",
        f"C3 KNOWN-BAD-4 the store-side embed check (F3 (b)) failed verdict={bads['store_check_failed']['verdict']} "
        f"rule={_rule_of(bads['store_check_failed'])}",
    ]
    r1, r2 = (
        report(good),
        report(check([root], list_sha=list_sha, allow_rehearsal=True)),
    )
    one = hashlib.sha256(r1.encode()).hexdigest() == hashlib.sha256(r2.encode()).hexdigest()
    c3.append(
        f"DETERMINISTIC two runs one sha256 {hashlib.sha256(r1.encode()).hexdigest()}"
        if one
        else "DETERMINISTIC two runs differ"
    )
    c3.append(
        f"STAGING rehearsal complete before the window (adapter rehearse, lane database {db}, the model plane stubbed: "
        f"{', '.join((run.get('rehearse') or {}).get('stubbed') or [])})"
    )
    rerun = ["RERUN second run byte-identical" if r1 == r2 else "RERUN second run differs", r1]
    return {
        "FREEZE-C1.out": "\n".join(c1) + "\n",
        "FREEZE-C3.out": "\n".join(c3) + "\n",
        "FREEZE-RERUN.out": "\n".join(rerun),
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CARD-B1-EXT 4.3: the freeze rule (files only)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sums")
    s.add_argument("--run-root", type=Path, required=True)
    c = sub.add_parser("check")
    c.add_argument("--run-root", type=Path, action="append", required=True)
    c.add_argument("--list-sha", required=True)
    c.add_argument(
        "--write",
        action="store_true",
        help="write FREEZE.out into the (first) run root; PASS -> read-only",
    )
    r = sub.add_parser("rehearse")
    r.add_argument("--run-root", type=Path, required=True)
    r.add_argument("--list-sha", required=True)
    r.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "sums":
        print(write_sums(a.run_root))
        return 0
    if a.cmd == "check":
        res = check(a.run_root, list_sha=a.list_sha)
        text = report(res)
        sys.stdout.write(text)
        if a.write:
            (a.run_root[0] / "FREEZE.out").write_text(text, encoding="utf-8")
            if res["verdict"] == PASS:
                for root in a.run_root:
                    make_readonly(root)
        return {PASS: 0, FAIL: 1, NO_READING: 3}[res["verdict"]]
    try:
        outs = rehearse(a.run_root, list_sha=a.list_sha, work=a.out_dir / "work")
    except NotARehearsal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    for name, text in outs.items():
        (a.out_dir / name).write_text(text, encoding="utf-8")
        sys.stdout.write(f"== {name}\n{text}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    os.environ.setdefault("PYTHONHASHSEED", "0")
    raise SystemExit(main())
