"""KW-R — the label-rotation KNOWN-WORSE arm of lane L-CT (session 115; PLAN ROW 1 (a), FOLD MAP r1 MINOR 1 / MINOR 6).

Report-only instrument plumbing (D-IMPL-278 decision 1). Never a lever: it lives in eval/tools, patches nothing in
src/, and exists only inside the driver process it launches.

The ROWS arm's claim table, but every row's LABEL (entity, attribute, value, cluster, tier, advisory, supporting
documents) is rotated by floor(n/2) across the item's rows AFTER grounding — each row keeps its own GROUNDED span and
quote (probe p11: a wrong span injected at the builder is dropped by row_grounds, so a lie has to be in the labels).
Every deterministic span counter therefore reads a KW-R row exactly like a ROWS row; only the grader can see it.

``python -m surge.ct_arms kwr <surge.driver grade args>``:
  * patches ``km.retrieval.synth_select.build_claim_rows`` (the name ``select_synthesis`` calls; imported by name at
    synth_select import time) with :func:`wrapped_builder`, which appends ONE line per call to
    ``<run-root>/kw_manifest.jsonl`` — n_rows, offset, moved_full_label (rows whose (entity_id, attribute, value)
    changed), the table's claim ids (ids only; joinable to the trace's post_check.claim_table) and this file's sha256;
  * patches ``surge.driver.read_toml_identity`` so the RUN HEADER carries ``ct_arm = "kwr"`` and the wrapper sha beside
    the toml identity (the KW-R and ROWS arms read the SAME toml bytes — a header check must never confuse them);
  * then runs ``surge.driver.main`` unchanged.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

PATCH_TARGET = ("km.retrieval.synth_select", "build_claim_rows")
LABEL_FIELDS = (
    "entity_id",
    "entity_name",
    "cluster_id",
    "attribute_name",
    "value_display",
    "authority_tier",
    "advisory",
    "supporting_documents",
    "member_doc_ids",
)


def _full_label(row: Any) -> tuple:
    return (row.entity_id, row.attribute_name, row.value_display)


def rotate_labels(table: Any) -> tuple[Any, dict[str, Any]]:
    """``(rotated table, info)``: row i takes the LABEL of row (i + floor(n/2)) mod n; spans / titles stay."""
    rows = tuple(table.rows)
    n = len(rows)
    offset = n // 2
    ids = [r.span.claim_id for r in rows]
    if n < 2:
        return table, {"n_rows": n, "offset": 0, "moved_full_label": 0, "claim_ids": ids}
    moved_rows = tuple(
        dataclasses.replace(r, **{k: getattr(rows[(i + offset) % n], k) for k in LABEL_FIELDS})
        for i, r in enumerate(rows)
    )
    moved = sum(_full_label(a) != _full_label(b) for a, b in zip(rows, moved_rows, strict=True))
    info = {"n_rows": n, "offset": offset, "moved_full_label": moved, "claim_ids": ids}
    return dataclasses.replace(table, rows=moved_rows), info


def wrapped_builder(
    real: Callable[..., Any], manifest: Path, *, wrapper_sha: str
) -> Callable[..., Any]:
    lock = threading.Lock()

    def build(*args: Any, **kwargs: Any) -> Any:
        table, info = rotate_labels(real(*args, **kwargs))
        with lock, manifest.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({**info, "wrapper_sha256": wrapper_sha}, sort_keys=True) + "\n")
        return table

    return build


def _run_root(argv: list[str]) -> Path:
    return Path(argv[argv.index("--run-root") + 1])


def kwr_main(argv: list[str]) -> int:
    import importlib

    import surge.driver as driver

    wrapper_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    root = _run_root(argv)
    root.mkdir(parents=True, exist_ok=True)
    mod = importlib.import_module(PATCH_TARGET[0])
    real = getattr(mod, PATCH_TARGET[1])
    setattr(
        mod,
        PATCH_TARGET[1],
        wrapped_builder(real, root / "kw_manifest.jsonl", wrapper_sha=wrapper_sha),
    )
    real_identity = driver.read_toml_identity

    def identity() -> dict[str, Any]:
        return {**real_identity(), "ct_arm": "kwr", "ct_kwr_wrapper_sha256": wrapper_sha}

    driver.read_toml_identity = identity
    return driver.main(argv)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != "kwr":
        print("usage: python -m surge.ct_arms kwr <surge.driver grade args>", file=sys.stderr)
        return 2
    return kwr_main(argv[1:])


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
