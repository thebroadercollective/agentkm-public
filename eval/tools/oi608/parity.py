"""OI-608 parity: the src analyzer (km.ingest.response_analyzer) vs the session-122 PROTOTYPE on the texts the prototype
was validated on (plan OI608WIRE section 5, W1 PARITY). Not a pytest: the texts are corpus text and stay local-only.

Populations (each read-only; every one optional, a missing root is reported, never fatal):
  p07       the p07 set: <fce>/texts/*.txt + <proto-dir>/local-only/synthetic/**/*.txt + p07's 7 adversarial strings
  fce-items every rated figure-cut item's text_path (<fce>/items.jsonl)
  store     the derived page store as it is TODAY (/srv/km/derived/pagetext/*/*.json): every figure answer in the
            prototype's raw shape (description + transcription markers), every OCR page markdown, every native page
            markdown (pipeline markers stripped, capped at 60,000 chars as validate.py did) — plus 1,024/2,048/4,096-token
            prefixes of every figure answer and OCR page (the reranker tokenizer, as validate.py did)
  dots      the W8-4 bake-off dots layout bodies (session-9x raw.jsonl, tracked): the prototype's kind="dots_json" vs the src
            analyzer on the prototype's own extracted text with kind="ocr" (dots_json is not moved, plan 1a)
For every text both analyzers run; mismatches are COUNTED (verdict / reasons / full record = verdict, score, reasons,
alerts, n_tokens and every feature except kind, finish_reason and the removed lid feature). Prints counts and shas only —
no text, no ids. Exit 1 on any verdict mismatch, 0 otherwise.

    PYTHONPATH=$PWD/src python eval/tools/oi608/parity.py --proto-dir <main>/eval/reports/session-122/analyzer \
        --fce <main>/eval/reports/session-122/figure-cut-eval/local-only
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import importlib.util
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from km.ingest import response_analyzer as ra

REPO = Path(__file__).resolve().parents[3]
ADVERSARIAL = [
    "0x1f0x2e 12ab 0xZZ",
    "١٢٣ abc ٤٥٦",
    "第3章 第12节 0x7f",
    "x" * 300,
    "a_b_1 __0x9__",
    "²³ ¹ 0x 0xg",
    "",
]
_MARKER_RE = re.compile(r"\[\[(?:GRAPHIC-DROPPED|FIGURE|IMAGE:)[^\]\n]*\]\]")
NATIVE_CAP = 60000
_SKIP_FEATS = {"kind", "lid_conf"}


def _load_proto(proto_dir: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("oi608_proto_analyzer", proto_dir / "analyzer.py")
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load the prototype from {proto_dir}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _record(res: dict[str, Any]) -> dict[str, Any]:
    feats = {k: v for k, v in res["features"].items() if k not in _SKIP_FEATS}
    return {
        "verdict": res["verdict"],
        "score": res["score"],
        "reasons": list(res["reasons"]),
        "alerts": list(res["alerts"]),
        "n_tokens": res["features"].get("n_tokens"),
        "features": feats,
    }


def _src_record(text: str, kind: str) -> dict[str, Any]:
    v = ra.analyze(text, kind=cast(Any, kind))
    return _record(
        {
            "verdict": v.verdict,
            "score": v.score,
            "reasons": v.reasons,
            "alerts": v.alerts,
            "features": v.features,
        }
    )


class Tally:
    def __init__(self) -> None:
        self.n: Counter[str] = Counter()
        self.verdict: Counter[str] = Counter()
        self.reasons: Counter[str] = Counter()
        self.record: Counter[str] = Counter()
        self.blocks: Counter[str] = Counter()
        self.src_errors: Counter[str] = Counter()
        self.proto_errors: Counter[str] = Counter()
        self.field_diffs: Counter[str] = Counter()

    def add(
        self, pop: str, proto: ModuleType, text: str, kind: str, proto_kind: str | None = None
    ) -> None:
        self.n[pop] += 1
        try:
            p = _record(proto.analyze(text, kind=proto_kind or kind))
        except Exception as exc:  # noqa: BLE001 -- counted, never fatal
            self.proto_errors[f"{pop}:{type(exc).__name__}"] += 1
            p = None
        src_text = proto.extract_dots_text(text) if proto_kind == "dots_json" else text
        try:
            s = _src_record(src_text, kind)
        except Exception as exc:  # noqa: BLE001
            self.src_errors[f"{pop}:{type(exc).__name__}"] += 1
            s = None
        if p is None or s is None:
            if (p is None) != (s is None):
                self.verdict[pop] += 1
            return
        if s["verdict"] == "block":
            self.blocks[pop] += 1
        if p["verdict"] != s["verdict"]:
            self.verdict[pop] += 1
        if p["reasons"] != s["reasons"]:
            self.reasons[pop] += 1
        if p != s:
            self.record[pop] += 1
            for k in ("verdict", "score", "reasons", "alerts", "n_tokens"):
                if p[k] != s[k]:
                    self.field_diffs[k] += 1
            for k in set(p["features"]) | set(s["features"]):
                if p["features"].get(k) != s["features"].get(k):
                    self.field_diffs["features." + k] += 1


def _p07(proto_dir: Path, fce: Path | None) -> Iterator[tuple[str, str]]:
    paths: list[Path] = []
    if fce is not None:
        paths += sorted((fce / "texts").glob("*.txt"))
    paths += sorted((proto_dir / "local-only" / "synthetic").rglob("*.txt"))
    for p in paths:
        yield p.read_text(encoding="utf-8", errors="replace"), "text"
    for t in ADVERSARIAL:
        yield t, "text"


def _fce_items(fce: Path) -> Iterator[tuple[str, str]]:
    items = fce / "items.jsonl"
    if not items.is_file():
        return
    for line in items.read_text(encoding="utf-8").splitlines():
        if line.strip():
            it = json.loads(line)
            tp = Path(it["text_path"]) if isinstance(it.get("text_path"), str) else None
            if tp is not None and tp.is_file():
                yield tp.read_text(encoding="utf-8"), "figure"


def _store(root: Path, prefix: Callable[[str, int], str | None]) -> Iterator[tuple[str, str, str]]:
    from km.ingest.figure_stage import DESCRIPTION_MARKER, TRANSCRIPTION_MARKER

    for q in sorted(root.glob("*/*.json")):
        pt = json.loads(q.read_text(encoding="utf-8"))
        for _fp, ft in sorted((pt.get("figure_text") or {}).items()):
            if not isinstance(ft, dict):
                continue
            desc, tr = ft.get("description"), ft.get("transcription")
            if not isinstance(desc, str) or not isinstance(tr, str):
                continue
            txt = f"{DESCRIPTION_MARKER}\n{desc}\n{TRANSCRIPTION_MARKER}\n{tr}\n"
            yield "store:figure", txt, "figure"
            for n in (1024, 2048):
                pr = prefix(txt, n)
                if pr:
                    yield "store:figure_prefix", pr, "figure"
        md = pt.get("markdown") or ""
        if not isinstance(md, str) or not md.strip():
            continue
        if pt.get("source") == "ocr":
            yield "store:ocr_page", md, "ocr"
            for n in (1024, 2048, 4096):
                pr = prefix(md, n)
                if pr:
                    yield "store:ocr_prefix", pr, "ocr"
        elif pt.get("source") == "native":
            yield "store:native_page", _MARKER_RE.sub(" ", md)[:NATIVE_CAP], "text"


def _dots(repo_root: Path) -> Iterator[str]:
    for f in sorted(
        glob.glob(str(repo_root / "eval/reports/session-9[0-9]/w8-4/**/raw.jsonl"), recursive=True)
    ):
        for line in Path(f).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            body = json.loads(line).get("dots_layout_json")
            if isinstance(body, str) and body:
                yield body


def _make_prefix(tokenizer: Path) -> Callable[[str, int], str | None]:
    """validate.py's prefix(): the first n tokens' text under the reranker tokenizer; no prefixes without the file."""
    if not tokenizer.is_file():
        return lambda _text, _n: None
    from tokenizers import Tokenizer

    tok = Tokenizer.from_file(str(tokenizer))

    def prefix(text: str, n: int) -> str | None:
        enc = tok.encode(text)
        return None if len(enc.ids) <= n else text[: enc.offsets[n - 1][1]]

    return prefix


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--proto-dir", type=Path, required=True)
    ap.add_argument("--fce", type=Path, default=None, help="figure-cut-eval/local-only root")
    ap.add_argument("--store", type=Path, default=Path("/srv/km/derived/pagetext"))
    ap.add_argument(
        "--repo-root", type=Path, default=REPO, help="where the tracked session-9x raw.jsonl live"
    )
    ap.add_argument(
        "--tokenizer", type=Path, default=REPO / "models" / "qwen3-reranker-tokenizer.json"
    )
    args = ap.parse_args(argv)

    proto = _load_proto(args.proto_dir)
    t0 = time.perf_counter()
    tally = Tally()
    for text, kind in _p07(args.proto_dir, args.fce):
        tally.add("p07", proto, text, kind)
    if args.fce is not None:
        for text, kind in _fce_items(args.fce):
            tally.add("fce-items", proto, text, kind)

    prefix = _make_prefix(args.tokenizer)

    if args.store.is_dir():
        for pop, text, kind in _store(args.store, prefix):
            tally.add(pop, proto, text, kind)
    for body in _dots(args.repo_root):
        tally.add("dots", proto, body, "ocr", proto_kind="dots_json")

    src_sha = hashlib.sha256(Path(ra.__file__).read_bytes()).hexdigest()
    proto_sha = hashlib.sha256((args.proto_dir / "analyzer.py").read_bytes()).hexdigest()
    print(f"src module {ra.ANALYZER} code_sha {src_sha} thresholds_sha {ra.THRESHOLDS_SHA}")
    print(f"prototype analyzer.py sha256 {proto_sha}")
    print(
        f"tokenizer prefixes: {'on' if args.tokenizer.is_file() else 'OFF (tokenizer file absent)'}; "
        f"store root present: {args.store.is_dir()}; fce root given: {args.fce is not None}"
    )
    print(
        "population                n      src_blocks  verdict_mm  reasons_mm  record_mm  src_err  proto_err"
    )
    for pop in sorted(tally.n):
        se = sum(v for k, v in tally.src_errors.items() if k.startswith(pop + ":"))
        pe = sum(v for k, v in tally.proto_errors.items() if k.startswith(pop + ":"))
        print(
            f"{pop:22s} {tally.n[pop]:6d}  {tally.blocks[pop]:10d}  {tally.verdict[pop]:10d}  "
            f"{tally.reasons[pop]:10d}  {tally.record[pop]:9d}  {se:7d}  {pe:9d}"
        )
    total = sum(tally.n.values())
    vm = sum(tally.verdict.values())
    print(
        f"TOTAL texts {total}: verdict mismatches {vm}, reasons mismatches {sum(tally.reasons.values())}, "
        f"full-record mismatches {sum(tally.record.values())}, src errors {sum(tally.src_errors.values())}, "
        f"prototype errors {sum(tally.proto_errors.values())}"
    )
    if tally.field_diffs:
        print(
            "record mismatch fields: "
            + ", ".join(f"{k}={v}" for k, v in sorted(tally.field_diffs.items()))
        )
    if tally.proto_errors or tally.src_errors:
        print(
            "errors by population:class: "
            + json.dumps(
                {"prototype": dict(tally.proto_errors), "src": dict(tally.src_errors)},
                sort_keys=True,
            )
        )
    print(f"elapsed {time.perf_counter() - t0:.1f} s")
    return 1 if vm else 0


if __name__ == "__main__":
    sys.exit(main())
