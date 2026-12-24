"""B1 readings over the generated set (DESIGN Rev 6 5.4, 5.5): the ORACLE arm (must give 100%), the STUB harness on
today's code (no DB), the C3 known-bad plants on REAL stub outputs, and the expected-results file per code sha.

    python -m eml_synth.harness --gold eval/gold/eml-synth/messages.jsonl --root . --out-dir <dir>

The expected file carries keys, verdicts, codes and spans only (never text); its header line names the km code sha
(the last commit touching src/km), the sha256 of the km.toml used, the Python version and the sha256 of the language
model label_text loads (NIT-5). The lane-database leg of 5.2 (F2/F3 as stored, the ancestor half of F5, F6 hand-offs,
F7 family) is NOT run by this module.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import platform
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

from eml_synth import score

LANG_MODEL = Path("models/lid.176.bin")


def tokenizer_shas(root: Path, cfg: dict[str, Any]) -> dict[str, str | None]:
    """n-6: the tokenizers the chunk counts depend on: [chunk].tokenizer_path (parse._tokenizer_for) and the cap
    counter's [rerank].qwen3_tokenizer_path when [chunk].cap_tokenizer names it."""
    out: dict[str, str | None] = {}
    for name, rel in (
        ("chunk", cfg.get("chunk", {}).get("tokenizer_path")),
        ("cap", cfg.get("rerank", {}).get("qwen3_tokenizer_path")
         if cfg.get("chunk", {}).get("cap_tokenizer") == "qwen3-reranker" else None),
    ):  # fmt: skip
        p = Path(rel) if rel else None
        if p is not None and not p.is_absolute():
            p = root / p
        out[name] = _sha_file(p) if p is not None and p.exists() else None
    return out


def load_gold(path: Path) -> list[dict[str, Any]]:
    from km.common.jsonl import read_jsonl

    return [r for r in read_jsonl(path) if "_header" not in r]


def km_sha(root: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "log", "-1", "--format=%H", "--", "src/km"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _slim(sc: dict[str, Any]) -> dict[str, Any]:
    """Keys, verdicts, codes and spans only."""
    f5 = sc["F5"]
    keep4 = (
        "verdict",
        "mode",
        "missing",
        "ambiguous",
        "boundary_fails",
        "break_rendered_without_newline",
        "ruled_forbidden_hits",
        "hidden_unruled_present",
        "defect",
    )
    return {
        "message_key": sc["message_key"],
        "F1": sc["F1"],
        "F2": sc["F2"],
        "F3": sc["F3"],
        "F4": {k: v for k, v in sc["F4"].items() if k in keep4},
        "F5": {
            k: f5.get(k)
            for k in ("mode", "verdict", "missing", "layers", "unruled_forward", "facts", "defect")
        },
        "F6": sc["F6"],
        "F7": sc["F7"],
    }


def plant_known_bad(rec: dict[str, Any], real: score.SysOut) -> tuple[str, score.SysOut] | None:
    """C3 KNOWN-BAD on a REAL output (R-139-13): P14 quoted flags cleared (must fail F5); P03 one visible segment
    deleted (must fail F4 and give F5 not read); P06 one child removed (must fail F6). P08's real output is itself
    the known-bad of F4 (its header lines joined across <br>) and is read as it is."""
    row = rec["row"]
    bad = copy.deepcopy(real)
    if row == "P14":
        bad.quoted_spans = []
        return "F5", bad
    if row == "P03":
        seg = next(s for s in rec["segments"] if s["kind"] == "fresh" and len(s["text"]) > 40)
        bad.canonical = bad.canonical.replace(seg["text"][:40], "", 1)
        return "F4", bad
    if row == "P06":
        bad.children = bad.children[1:]
        return "F6", bad
    return None


def chunk_counts(raw: bytes, cfg: dict[str, Any]) -> dict[str, int]:
    """Section 7's B1 GATE: chunks per message measured with km's own chunk_document on the stub (body text and
    the marker spans; the ancestor-absent leg), replacing the working assumption of 4 a message."""
    from km.ingest import chunk as C
    from km.ingest import langdetect as L
    from km.ingest.parse import _tokenizer_for

    real = score.stub_read(raw, cfg)
    body = real.canonical
    tl = L.label_text(body, cfg)
    d = C.chunk_document(
        body,
        doc_language=tl.language,
        paragraph_langs=[[p.span[0], p.span[1], p.label] for p in tl.labels],
        figures=[],
        quoted_spans=[list(x) for x in _spans_list(real)],
        source_type="email",
        tokenizer=_tokenizer_for(cfg),
        cfg=cfg,
        plain_text=False,
        cap_count=C.cap_counter_for(cfg),
    )
    return {
        "body_bytes": len(body.encode("utf-8")),
        "chunks": len(d),
        "unquoted_chunks": sum(1 for x in d if not x.quoted),
    }


def _spans_list(s: score.SysOut) -> list[list[int]]:
    q = s.quoted_spans
    assert isinstance(q, list)
    return q


def run(gold: Path, root: Path, km_toml: Path) -> dict[str, Any]:
    cfg = tomllib.loads(km_toml.read_text(encoding="utf-8"))
    recs = load_gold(gold)
    oracle_rows, stub_rows, known_bad, chunks = [], [], [], []
    for rec in recs:
        osc = score.score_message(rec, score.oracle(rec))
        oracle_rows.append(
            {
                "message_key": rec["message_key"],
                "all_pass": score.all_pass(osc),
                "detail": _slim(osc),
            }
        )
        raw = (root / rec["file"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != rec["file_sha256"]:
            raise SystemExit(f"{rec['file']}: sha256 differs from the gold record")
        real = score.stub_read(raw, cfg)
        ssc = score.score_message(rec, real)
        stub_rows.append(_slim(ssc))
        chunks.append({"message_key": rec["message_key"], **chunk_counts(raw, cfg)})
        kb = plant_known_bad(rec, real)
        if kb is not None:
            crit, bad = kb
            bsc = score.score_message(rec, bad)
            if crit == "F5":
                # decisive even where the real output already fails a layer (es: the attribution line is not a
                # marker, EML-Q2): the planted copy must fail every layer with recall 0 and lose every quoted fact
                lay = bsc["F5"]["layers"].values()
                quoted = [f for f in rec["facts"] if f["region"] == "quote"]
                failed = all(
                    v["verdict"] == score.FAIL and v["recall"] == 0.0 for v in lay
                ) and all(not bsc["F5"]["facts"][f["fact_id"]]["ruled"] for f in quoted)
            elif crit == "F4":
                failed = (
                    bsc["F4"]["verdict"] == score.FAIL
                    and bsc["F5"].get("verdict") == score.NOT_READ
                )
            else:
                failed = bsc["F6"]["verdict"] == score.FAIL
            known_bad.append(
                {"message_key": rec["message_key"], "criterion": crit, "planted_fails": failed}
            )
    header = {
        "_header": "eml-synth expected results, STUB harness (no DB), keys/verdicts/spans only",
        "km_sha": km_sha(root),
        "km_toml_sha256": _sha_file(km_toml),
        "python": platform.python_version(),
        "lang_model_sha256": _sha_file(root / LANG_MODEL),
        "tokenizer_sha256": tokenizer_shas(root, cfg),
        "gold_sha256": _sha_file(gold),
        "messages": len(recs),
    }
    return {
        "header": header,
        "oracle": oracle_rows,
        "stub": stub_rows,
        "known_bad": known_bad,
        "chunks": chunks,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="eml-synth B1 readings: oracle arm, stub harness, known-bad, expected file"
    )
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--km-toml", type=Path, default=Path("km.toml"))
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(argv)
    res = run(a.gold, a.root, a.km_toml)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    exp = a.out_dir / f"{res['header']['km_sha']}.jsonl"
    rows = [json.dumps(res["header"], sort_keys=True)] + [
        json.dumps(r, sort_keys=True, ensure_ascii=False) for r in res["stub"]
    ]
    exp.write_text("\n".join(rows) + "\n", encoding="utf-8")
    summary = {
        "oracle_all_pass": sum(r["all_pass"] for r in res["oracle"]),
        "messages": len(res["oracle"]),
        "known_bad": res["known_bad"],
        "expected_file": str(exp),
    }
    (a.out_dir / "oracle-and-known-bad.json").write_text(
        json.dumps(
            {"summary": summary, "oracle": res["oracle"], "chunks": res["chunks"]},
            indent=1,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=1))
    ok = summary["oracle_all_pass"] == summary["messages"] and all(
        k["planted_fails"] for k in res["known_bad"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
