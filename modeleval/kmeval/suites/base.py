"""The suite runner contract (plan Rev 2 §3.2). A suite's ``run_item`` runs ONE pack item through the
production km
function with the item's own client, and returns the delivered artefact as a JSON-able dict. No scoring here
(P4).
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass
class SuiteContext:
    """What a run_item gets: the per-run config, the per-ITEM client (CaptureTransport), a scratch dir."""

    cfg: Any  # km.common.config.Config of the per-run km.toml
    llm: Any  # km.common.llm.LLMClient bound to this item's CaptureTransport
    item_dir: Path  # per-item scratch under the run dir (holds corpus text: never in git)
    run_id: str
    log: Callable[[str], None] = print


class RunItem(Protocol):
    def __call__(self, item: Any, ctx: SuiteContext) -> dict[str, Any]: ...


def jsonable(obj: Any) -> Any:
    """A deterministic JSON-able view of km's return values (dataclasses, UUIDs, sets, tuples)."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [jsonable(v) for v in obj]
    if isinstance(obj, set | frozenset):
        return sorted((jsonable(v) for v in obj), key=lambda v: json.dumps(v, sort_keys=True, default=str))
    if isinstance(obj, uuid.UUID | Path):
        return str(obj)
    if obj is None or isinstance(obj, str | int | float | bool):
        return obj
    return str(obj)
