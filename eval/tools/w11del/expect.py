"""The card-side registries: table expectations, the contract values, the legs, and the product-registry adapter.

The card is GENERATED from registries (PLAN-W11DEL r0 I-1, I-8; r1 section 3 P-2, P-8): the live schema gives the
tables and columns, this module gives each table's class per policy (eval/packs/w11del/table-expectations.toml, the
card's own pins by ruling) and, when DEL-0's registry is importable, the product's class for it. The card never
takes a class from the product alone: a pinned class is the card's and a product class that differs is a FAIL.
"""

from __future__ import annotations

import importlib
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACK_DIR = Path(__file__).resolve().parents[2] / "packs" / "w11del"
EXPECTATIONS_PATH = PACK_DIR / "table-expectations.toml"
CONTRACT_PATH = PACK_DIR / "contract-stub.toml"
LEGS_PATH = PACK_DIR / "legs.toml"

CLASSES = (
    "GO",
    "NONE",
    "KEEP",
    "KEEP-OLD",
    "OLD-ONLY",
    "KEEP-MUT",
    "RECORD",
    "EITHER",
    "EMPTY",
    "ABSENT",
)
#: where a RECORD table's scrub columns must be NULL: on the rows that carried a removed id ("residue"), on the rows
#: of the act's documents and their jobs ("doc": REM-3's words, D-2133), on the rows whose sha column holds a removed
#: document's file hash ("sha:<column>"), or on the rows of a retired thing ("entity")
SCRUB_SCOPES = ("residue", "doc", "entity")
#: classes under which a removed id may remain in the table's rows
RESIDUE_ALLOWED = frozenset({"KEEP", "KEEP-OLD", "OLD-ONLY", "KEEP-MUT", "RECORD", "EITHER"})
POLICIES = ("shared", "personal")
DEFAULT_CLASS = "GO"


@dataclass(frozen=True)
class TableExpectation:
    table: str
    shared: str
    personal: str
    scrub: tuple[str, ...] = ()
    pin: str = ""
    pending: bool = False
    scrub_scope: str = "residue"
    #: columns another process may rewrite between snapshot and read: left out of the kept-content hash (REMC)
    volatile: tuple[str, ...] = ()
    #: the class under act = "defect" (leg B: the document and its passages STAY, its facts and relations are deleted),
    #: where it differs from the removal's; "" = the same class
    defect: str = ""

    def cls(self, policy: str, act: str = "remove") -> str:
        if act == "defect" and self.defect:
            return self.defect
        return self.shared if policy == "shared" else self.personal


@dataclass(frozen=True)
class Expectations:
    tables: Mapping[str, TableExpectation]

    def get(self, table: str) -> TableExpectation:
        """DEFAULT-DENY: an unlisted table is read as GO under both policies."""
        got = self.tables.get(table)
        if got is not None:
            return got
        return TableExpectation(table, DEFAULT_CLASS, DEFAULT_CLASS)

    def listed(self, table: str) -> bool:
        return table in self.tables


def load_expectations(path: Path = EXPECTATIONS_PATH) -> Expectations:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    out: dict[str, TableExpectation] = {}
    for section, pending in (("tables", False), ("pending", True)):
        for name, row in raw.get(section, {}).items():
            if name in out:
                raise ValueError(f"table listed twice: {name}")
            for pol in POLICIES:
                if row.get(pol) not in CLASSES:
                    raise ValueError(f"{name}.{pol}: unknown class {row.get(pol)!r}")
            if row.get("defect", "GO") not in CLASSES:
                raise ValueError(f"{name}.defect: unknown class {row.get('defect')!r}")
            scope = str(row.get("scrub_scope", "residue"))
            if scope not in SCRUB_SCOPES and not scope.startswith("sha:"):
                raise ValueError(f"{name}: unknown scrub_scope {scope!r}")
            out[name] = TableExpectation(
                table=name,
                shared=row["shared"],
                personal=row["personal"],
                scrub=tuple(row.get("scrub", ())),
                pin=str(row.get("pin", "")),
                pending=pending,
                scrub_scope=scope,
                volatile=tuple(row.get("volatile", ())),
                defect=str(row.get("defect", "")),
            )
    return Expectations(out)


@dataclass(frozen=True)
class Contract:
    """The contract values the card reads. A section whose ``status`` is ``stub`` waits on CONTRACT-K3."""

    raw: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def section(self, name: str) -> Mapping[str, Any]:
        return self.raw.get(name, {})

    def value(self, section: str, key: str) -> Any:
        return self.raw[section][key]

    def is_stub(self, section: str) -> bool:
        return self.section(section).get("status") != "fixed"

    def stubs(self) -> tuple[str, ...]:
        return tuple(
            sorted(s for s, v in self.raw.items() if isinstance(v, dict) and self.is_stub(s))
        )


def load_contract(path: Path = CONTRACT_PATH) -> Contract:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return Contract({k: v for k, v in raw.items() if isinstance(v, dict)})


@dataclass(frozen=True)
class Leg:
    name: str
    act: str
    policy: str
    groups: tuple[str, ...]
    require_exposure: tuple[str, ...] = ()
    contract_sections: tuple[str, ...] = ()
    lint_spot: bool = False
    note: str = ""
    #: the phases the leg may be read at (cli refuses any other: a leg is never read where it owes nothing)
    phases: tuple[str, ...] = ("commit", "drained", "resubmitted")
    #: which lever holds the page floor ("synth": today's floor; "graph": the K3 graph's) and whom it binds
    floor_lever: str = "synth"
    floor_applies_to: str = "provisional"
    #: the live store: people act between snapshot and read (a person's recorded change is not the act's)
    live: bool = False
    #: the source roots are watched directories: a file ADDED there is counted, not failed
    watched_source: bool = False
    #: the lane proof of the personal policy on a single-store schema (EMPTY tables are read as NONE there)
    single_store_proof: bool = False


#: remove = ACT-R (and the old version of a directed replace); reingest = ACT-I; hold = a held newer version;
#: defect = leg B's synthesized state: a document's facts and relations gone, its row and passages still there
#: beside = keep-beside (R-147-70): nothing is removed, the held newer version is released beside the older one
ACTS = ("remove", "reingest", "hold", "defect", "beside")
PHASES = ("commit", "drained", "resubmitted")


def load_legs(path: Path = LEGS_PATH) -> dict[str, Leg]:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    out: dict[str, Leg] = {}
    for name, row in raw.get("legs", {}).items():
        if row["act"] not in ACTS or row["policy"] not in POLICIES:
            raise ValueError(f"leg {name}: bad act or policy")
        out[name] = Leg(
            name=name,
            act=row["act"],
            policy=row["policy"],
            groups=tuple(row["groups"]),
            require_exposure=tuple(row.get("require_exposure", ())),
            contract_sections=tuple(row.get("contract_sections", ())),
            lint_spot=bool(row.get("lint_spot", False)),
            note=str(row.get("note", "")),
            phases=tuple(row.get("phases", PHASES)),
            floor_lever=str(row.get("floor_lever", "synth")),
            floor_applies_to=str(row.get("floor_applies_to", "provisional")),
            live=bool(row.get("live", False)),
            watched_source=bool(row.get("watched_source", False)),
            single_store_proof=bool(row.get("single_store_proof", False)),
        )
        bad = [p for p in out[name].phases if p not in PHASES]
        if bad or not out[name].phases:
            raise ValueError(f"leg {name}: bad phases {bad}")
    return out


@dataclass(frozen=True)
class ProductRegistry:
    """What the card reads of the product's table registry (src/km/removal/census.py; P-2).

    ``classes`` maps a table to its class under one policy, in the PRODUCT's words (``TableClass`` values);
    ``pending`` holds the tables whose rule does not import yet. ``present`` False = the module is not importable or
    its shape is not the one the contract names: every REG read is then WAITING, never PASS."""

    present: bool
    classes: Mapping[str, str] = field(default_factory=dict)
    pending: frozenset[str] = frozenset()
    detail: str = ""


def load_product_registry(contract: Contract, policy: str) -> ProductRegistry:
    """Import the product registry the contract names: ``REGISTRY``, rows with ``.table`` and one disposition a
    policy whose ``.kind`` is the class (None: the table is not this policy's); ``pending(policy)`` names the rule
    rows that do not import. Any other shape reads as absent with a reason (a count-free word)."""
    reg = contract.section("registry")
    try:
        mod = importlib.import_module(str(reg.get("module", "")))
    except Exception:
        return ProductRegistry(False, detail="module-not-importable")
    rows = getattr(mod, str(reg.get("tables_attr", "REGISTRY")), None)
    if rows is None:
        return ProductRegistry(False, detail="tables-attribute-missing")
    classes: dict[str, str] = {}
    try:
        for row in rows:
            table = getattr(row, "table", None)
            if table is None or not hasattr(row, policy):
                return ProductRegistry(False, detail="row-shape-unknown")
            disp = getattr(row, policy)
            if disp is None:
                continue
            kind = getattr(disp, "kind", None)
            if kind is None:
                return ProductRegistry(False, detail="row-shape-unknown")
            classes[str(table)] = str(getattr(kind, "value", kind))
    except TypeError:
        return ProductRegistry(False, detail="rows-not-iterable")
    pending_fn = getattr(mod, str(reg.get("pending_fn", "pending")), None)
    if pending_fn is None:
        return ProductRegistry(False, detail="pending-reader-missing")
    try:
        from km.removal.contract import Policy

        pending = frozenset(str(t) for t in pending_fn(Policy(policy)))
    except Exception:
        return ProductRegistry(False, detail="pending-reader-raised")
    return ProductRegistry(True, classes, pending)
