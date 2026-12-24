"""The conversational-Ask pack item schema: lane DRIVER's ``eval/tools/convask/pack_schema.py``, IMPORTED (no mirror).

The DRIVER lane owns the schema. On the merged tree it is ``convask.pack_schema`` (``eval/tools`` on ``sys.path``);
on the PACK lane branch, before the merge, it is loaded from the file ``$CONVASK_DRIVER_SCHEMA`` names (no path is
committed: review r2 N8). MERGE ORDER: lane DRIVER before lane PACK, or both in one batch; on a tree with neither the
module nor the variable the import raises, and the kit's tests SKIP (``tests/unit/eval_tools``), except the sentinel
``test_convask_pack_driver_present.py``, which FAILS once the DRIVER files are on the tree. There is NO local copy of any enum or key set: every
item the kit assembles goes through the driver's own ``parse_items`` (review r1 F1; round-trip test in
``tests/unit/eval_tools/test_convask_pack_kit_schema.py``; renamed at the s141-convask merge — the driver lane owns test_convask_pack_schema.py).

Kit conventions layered ON the driver schema (never new keys):

* ``language`` is the CONVERSATION (question) language; ``kind_tags`` = the item's distinct non-initial
  ``follow_up_type`` values (the only tags the driver accepts). The evidence language, the R-114-5/6 priority class,
  the template index and the full ``supersedes`` list ride in a SIDECAR meta file keyed by ``item_id``
  (:func:`convask.pack.validate.item_meta`), never in the item;
* ``corrections[].turn`` is a 0-based index into ``turns`` (the API's ``turn_index``); ``supersedes`` is the
  author's PRIMARY superseded fact (the first id the author listed; the driver field is one id);
* a ``drilldown_named`` turn's ``user_text`` carries the driver's :data:`FOCUS_TOKEN` (``{focus_n}``) exactly once;
* :data:`EXPECTED_KIND_OF` is the kit's ONE choice per follow-up type out of the driver's ``ALLOWED_EXPECT`` set;
* fact ids are ``t<turn>f<k>``, unique within an item.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

#: The environment variable naming the DRIVER schema file; read only while ``convask.pack_schema`` is not importable.
DRIVER_SCHEMA_ENV = "CONVASK_DRIVER_SCHEMA"
_MOD_NAME = "convask.pack_schema"


def load_driver_schema() -> ModuleType:
    """The DRIVER schema module; raises ImportError (never a silent mirror) when neither location has it."""
    try:
        return importlib.import_module(_MOD_NAME)
    except ModuleNotFoundError as e:
        if e.name not in (_MOD_NAME, "convask"):
            raise
    env = os.environ.get(DRIVER_SCHEMA_ENV, "")
    path = Path(env)
    if not env or not path.is_file():
        raise ImportError(
            f"lane DRIVER's pack schema is not importable and ${DRIVER_SCHEMA_ENV} names no file ({env!r}); "
            "merge lane DRIVER first"
        )
    spec = importlib.util.spec_from_file_location(_MOD_NAME, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load the DRIVER pack schema from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_MOD_NAME] = mod
    spec.loader.exec_module(mod)
    return mod


driver: ModuleType = load_driver_schema()

FOLLOW_UP_TYPES: tuple[str, ...] = tuple(driver.FOLLOW_UP_TYPES)
EXPECT_KINDS: tuple[str, ...] = tuple(driver.EXPECT_KINDS)
#: The run-time number placeholder of a drilldown_named turn (the driver's own constant).
FOCUS_TOKEN: str = driver.FOCUS_PLACEHOLDER

#: DESIGN §6.2: clarification and a named drill-down are drill-downs, a correction and a topic switch are new aspects
#: (a correction also sets ``correction: true``). Each value must be in the driver's ``ALLOWED_EXPECT`` (checked).
EXPECTED_KIND_OF: Mapping[str, str] = {
    "initial": "initial",
    "clarification": "drilldown",
    "drilldown": "drilldown",
    "drilldown_named": "drilldown",
    "new_aspect": "new_aspect",
    "reshape": "reshape",
    "correction": "new_aspect",
    "topic_switch": "new_aspect",
}
if set(EXPECTED_KIND_OF) != set(FOLLOW_UP_TYPES) or any(
    v not in driver.ALLOWED_EXPECT[k] for k, v in EXPECTED_KIND_OF.items()
):
    raise ImportError(
        "convask.pack EXPECTED_KIND_OF disagrees with the DRIVER schema's ALLOWED_EXPECT"
    )

#: Follow-up types on which the DRIVER allows a focus_gold_source (required on drilldown_named).
FOCUS_ALLOWED = frozenset({"drilldown", "drilldown_named"})
FOCUS_REQUIRED = frozenset({"drilldown_named"})

FACT_ID = re.compile(r"^t(?P<turn>[0-9]+)f[0-9]+$")


def driver_problems(item: Any) -> list[str]:
    """Every problem the DRIVER's own parser reports for one item ([] = the driver accepts it)."""
    if not isinstance(item, dict):
        return ["item is not an object"]
    try:
        driver.parse_items([item])
    except driver.PackError as e:
        return list(e.problems)
    return []


def fact_ids(item: Mapping[str, Any]) -> list[str]:
    """Every fact id of the item, in turn order."""
    turns: Sequence[Mapping[str, Any]] = item["turns"]
    return [f["fact_id"] for t in turns for f in t["checklist"]]


def kind_composition(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Turns per expected turn kind (+ one ``consolidated`` per item), from the DRIVER's ``composition``: the GO-packet
    cost formula's input."""
    comp = driver.composition(driver.parse_items(items))
    out: dict[str, int] = dict.fromkeys((*EXPECT_KINDS, "consolidated"), 0)
    out.update(comp["by_expect_kind"])
    out["consolidated"] = comp["consolidations"]
    return out
