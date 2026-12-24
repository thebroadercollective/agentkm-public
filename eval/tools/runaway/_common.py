"""Shared readers for the runaway instruments (frozen inputs only; no DB, no model)."""

from __future__ import annotations

import glob
import json
import sys
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
INPUTS = Path(__file__).resolve().parent / "inputs"
DEFAULT_LEDGER = "/srv/km/derived/gateway-ledger"
DEFAULT_DERIVED = "/srv/km/derived"
DEFAULT_TOKENIZER = str(REPO_ROOT / "models" / "qwen3-reranker-tokenizer.json")


def ledger_rows(root: str, day_glob: str = "*", stage: str = "ocr") -> Iterator[dict]:
    """Every gateway-ledger row of ``stage`` under ``<root>/<day_glob>/*.jsonl`` (malformed lines skipped)."""
    needle = f'"stage": "{stage}"'
    for f in sorted(glob.glob(f"{root}/{day_glob}/*.jsonl")):
        day = Path(f).parent.name
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                if needle not in line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if r.get("stage") == stage:
                    r["_day"] = day
                    yield r


def is_chat_route(r: dict) -> bool:
    """A generation row of the ledger (route ends with ``completions``) — a READ of the ledger's route field, never a
    request: these instruments call nothing."""
    return str(r.get("route") or "").endswith("completions")


def read_tsv(path: Path | str) -> list[list[str]]:
    return [
        ln.split("\t") for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()
    ]


def tokenizer(path: str):
    from tokenizers import Tokenizer

    return Tokenizer.from_file(path)
