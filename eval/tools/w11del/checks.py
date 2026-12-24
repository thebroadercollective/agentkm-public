"""The AFTER reading of the OI-1148 card: every check of the card, by group, over a store and its snapshot.

Each function returns ``Result`` rows (counts and fixed labels). ``run_checks`` runs the groups a leg owes; the
whole verdict rule is ``w11del.model.decide``. Every statement is a SELECT. Check ids are stable: the card's checks
list (section 3 of CARD-OI1148) cites them.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.engine import Connection

from w11del import FAIL, NOREAD, PASS, WAIT
from w11del.expect import Contract, Expectations, Leg, ProductRegistry
from w11del.filescan import check_files
from w11del.model import Result, count_result
from w11del.snapshot import (
    AUDIT_IGNORED,
    FORMAT,
    INGEST_MOVED,
    PERSON_NOW,
    floor_breach_pages,
    read_content,
    read_entities,
    removed_ids,
    retirement_column,
    retirement_set,
)
from w11del.sweep import (
    TableShape,
    dangling_key,
    live_schema,
    pk_expr,
    qident,
    row_keys,
    rows_still_equal,
    store_predicate,
    sweep,
    table_predicate,
)

Fetch = Callable[[str], tuple[int, Any]]

#: DESIGN-KG r1.5 1.9 "ONE RULE PER MACHINE ACT THAT RESTED ON THE REMOVED DOCUMENT": one read each. The tables and
#: columns are on main (CONTRACT-K3 2.1); what each act LEAVES is lane L3a's and L5's (not merged): every one WAITING.
ACT_RULES = (
    ("ACT.join", "a same-spelling join: the document's mentions left, nothing else moved"),
    (
        "ACT.merge",
        "a merge whose evidence is lost: re-decided, or unmerged by its own record, pair UNSURE",
    ),
    ("ACT.version_bind", "a version-scope bind left with its facts"),
    ("ACT.page_standing", "page standing recomputed; a page that no longer qualifies is withdrawn"),
    ("ACT.tension", "M-1 / M-5: a tension with a removed pole retracted by machine, never deleted"),
    ("ACT.shown", "M-2 / M-3: un-shown from the act row's before-image, then retracted"),
    ("ACT.supersede", "M-4: the loser's pointer restored when the winner fact is removed"),
    (
        "ACT.property_link",
        "a property link left with its last evidence; acts resting on it re-evaluated",
    ),
    ("ACT.hide", "a hide went with its fact"),
    (
        "ACT.distinct",
        "a machine DIFFERENT grounded only in the document no longer blocks; a person's does",
    ),
)

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_ONE_ID = rf"(?:{_UUID}|[0-9a-f]{{64}}|[0-9]{{1,20}}|u:[0-9a-f]{{32}})"
#: an id as an audit row may carry it: a uuid, a 64-hex id or hash, a number, a store id, or two of them as one
#: pair token ``a.b`` (km.removal.contract.pair_token)
_ID_SHAPE = re.compile(rf"^{_ONE_ID}(?:\.{_ONE_ID})?$")
_KEY_SHAPE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")
_ERROR_CLASS = re.compile(r"^(?:[A-Z][A-Za-z0-9]{1,63}|sqlstate-[0-9A-Z]{5})$")
_STORE_PATH = re.compile(r"^(?:raw|derived)(?:/[A-Za-z0-9._\-]{1,255}){0,8}$")
OPEN_JOB = (
    "('queued', 'running', 'blocked')"  # the product's own open set (src/km/api/store.py _OPEN_JOB)
)


def md5_of(key: str) -> str:
    return hashlib.md5(key.encode(), usedforsecurity=False).hexdigest()


@dataclass
class Ctx:
    conn: Connection
    snap: Mapping[str, Any]
    exp: Expectations
    contract: Contract
    leg: Leg
    phase: str
    product: ProductRegistry
    files_before: Mapping[str, Any] | None = None
    vectors: Sequence[Sequence[str]] | None = None
    fetch: Fetch | None = None
    require_contract: bool = True
    #: the km.toml mapping of the store's tree (the levers a read depends on are read from it, never typed)
    toml: Mapping[str, Any] = field(default_factory=dict)
    schema: dict[str, TableShape] = field(default_factory=dict)
    _now: dict[str, dict[str, list[str]]] | None = None

    def __post_init__(self) -> None:
        if not self.schema:
            self.schema = live_schema(self.conn)

    @property
    def policy(self) -> str:
        return str(self.snap["policy"])

    @property
    def act(self) -> str:
        return str(self.snap["act"])

    @property
    def store_id(self) -> str | None:
        return self.snap.get("store_id")

    @property
    def docs(self) -> list[str]:
        return sorted(set(self.snap["docs"]) | set(self.snap["children"]))

    @property
    def ingest_after(self) -> bool:
        """Whether facts were ingested between the act and this read (kept rows then move by the new facts)."""
        return (
            self.phase == "resubmitted"
            or self.act == "reingest"
            or (bool(self.snap["held_docs"]) and self.act != "hold" and self.phase == "drained")
        )

    @property
    def acts_on(self) -> bool:
        """[graph.conflict].acts of the store's tree, through the contract's one reader."""
        from km.graph.contract.levers import graph_levers

        lever = str(self.contract.section("tension").get("acts_lever", "conflict_acts"))
        return bool(getattr(graph_levers(self.toml), lever))

    def now_content(self) -> dict[str, dict[str, list[str]]]:
        """Key and content hash of every remainder row as it stands now (one read a run; REM and REMC share it)."""
        if self._now is None:
            self._now = read_content(self.conn, self.snap, self.exp, self.schema)
        return self._now

    def scalar(self, sql: str, binds: Mapping[str, Any] | None = None) -> int:
        return int(self.conn.execute(text(sql), dict(binds or {})).scalar_one())

    def sp(self, table: str, alias: str = "t") -> str:
        """The store predicate of one table (personal policy only)."""
        return store_predicate(self.schema[table], self.store_id, alias)

    def sb(self, binds: Mapping[str, Any]) -> dict[str, Any]:
        b = dict(binds)
        if self.store_id is not None:
            b["s"] = self.store_id
        return b


# --------------------------------------------------------------------------------------------------------- REG
def check_registry(ctx: Ctx) -> list[Result]:
    """REG: the census the card is generated from (PLAN-W11DEL r1 section 3 P-2; r0 I-1)."""
    live = sorted(ctx.schema)
    unlisted = [t for t in live if not ctx.exp.listed(t)]
    out = [
        Result(
            "REG.1",
            NOREAD if unlisted else PASS,
            len(unlisted),
            0,
            "tables of the store the card does not list (read as GO meanwhile; the card gains their rows)",
        )
    ]
    pending_live = [t for t in live if ctx.exp.listed(t) and ctx.exp.get(t).pending]
    out.append(
        Result(
            "REG.4",
            WAIT if pending_live else PASS,
            len(pending_live),
            0,
            "tables whose card row is still a stub",
        )
    )
    if not ctx.product.present:
        out.append(Result("REG.2", WAIT, 0, 0, "the product's table registry is not readable"))
        out.append(Result("REG.3", WAIT, 0, 0, "the product's table registry is not readable"))
        return out
    reg = ctx.contract.section("registry")
    missing = [t for t in live if t not in ctx.product.classes]
    pending = [t for t in live if t in ctx.product.pending]
    out.append(
        count_result(
            "REG.2",
            len(missing) + len(pending),
            0,
            "tables with no registered rule, or one that is not merged (PENDING)",
            scope=len(live),
        )
    )
    cmap: Mapping[str, Sequence[str]] = reg.get("class_map", {})
    differ = 0
    unknown = 0
    for t in live:
        pcls = ctx.product.classes.get(t)
        if pcls is None:
            continue
        if pcls not in cmap:
            unknown += 1
            continue
        row = ctx.exp.get(t)
        if row.pin and row.cls(ctx.policy) not in cmap[pcls]:
            differ += 1
    if unknown:
        out.append(
            Result(
                "REG.3", NOREAD, unknown, 0, "product classes the card's class map does not know"
            )
        )
    else:
        out.append(
            count_result(
                "REG.3", differ, 0, "tables whose registered class differs from the ruled one"
            )
        )
    return out


# --------------------------------------------------------------------------------------------------------- PRE
def format_matches(snap: Mapping[str, Any]) -> bool:
    """Was the snapshot taken by a card of THIS format? An earlier one hashes other columns and keeps other rows, so a
    read of it could print PASS over a deletion (REVIEW-W11PROOF-3): PRE.1 then reads NO READING."""
    return int(snap.get("format", 0)) == FORMAT


def check_preconditions(ctx: Ctx) -> list[Result]:
    """PRE: the run can be read at all (a miss is NO READING, never a product FAIL)."""
    out: list[Result] = []
    db = str(ctx.conn.execute(text("SELECT current_database()")).scalar_one())
    same = (
        db == ctx.snap["db"]
        and ctx.leg.act == ctx.act
        and ctx.leg.policy == ctx.policy
        and format_matches(ctx.snap)
    )
    out.append(
        Result(
            "PRE.1",
            PASS if same else NOREAD,
            int(same),
            1,
            "snapshot and run name one database, act, policy and snapshot format",
        )
    )
    if ctx.phase in ("drained", "resubmitted"):
        n = ctx.scalar(
            f"SELECT count(*) FROM km.jobs t WHERE t.status IN {OPEN_JOB}" + ctx.sp("jobs"),
            ctx.sb({}),
        )
        out.append(
            Result(
                "PRE.2",
                PASS if n == 0 else NOREAD,
                n,
                0,
                "jobs still queued, running or blocked (the drain is not over)",
            )
        )
    if ctx.act == "remove" and ctx.phase != "resubmitted" and not ctx.snap["held_docs"]:
        n = ctx.scalar(
            "SELECT count(*) FROM km.documents t WHERE t.ingested_at > CAST(:now AS timestamptz)"
            + ctx.sp("documents"),
            ctx.sb({"now": ctx.snap["db_now"]}),
        )
        out.append(
            Result(
                "PRE.3",
                PASS if n == 0 else NOREAD,
                n,
                0,
                "documents ingested between the snapshot and this read",
            )
        )
    drift = int(ctx.snap.get("count_drift_before", 0))
    out.append(
        Result(
            "PRE.5",
            PASS if drift == 0 else NOREAD,
            drift,
            0,
            "fact counts or clusters of the act's things already off at the snapshot",
        )
    )
    base = int(ctx.snap.get("dangling_before", 0))
    if not ctx.leg.name.endswith("LEGB"):
        out.append(
            Result(
                "PRE.4",
                PASS if base == 0 else NOREAD,
                base,
                0,
                "pages already dangling at the snapshot",
            )
        )
    stubs = [s for s in ctx.leg.contract_sections if ctx.contract.is_stub(s)]
    out.append(
        Result(
            "PRE.6",
            WAIT if (stubs and ctx.require_contract) else PASS,
            len(stubs),
            len(stubs) if not ctx.require_contract else 0,
            "contract values this leg reads that are still stubs",
        )
    )
    found, given = len(ctx.snap["doc_rows"]), len(ctx.docs)
    out.append(
        Result(
            "PRE.7",
            PASS if found == given and given > 0 else NOREAD,
            found,
            given,
            "documents of the snapshot that were in the store when it was taken",
        )
    )
    if ctx.policy == "shared" and ctx.act in ("remove", "defect", "reingest"):
        # card L-11: a snapshot is never read after a later act of ANOTHER scope (its remainder names rows that act
        # rightly removed). The product's own audit rows say whether one ran.
        sec = ctx.contract.section("removal_audit")
        later = ctx.scalar(
            "SELECT count(*) FROM km.audit_log WHERE id > :m AND action = :a"
            " AND NOT (coalesce(ref ->> :k, '') = ANY(CAST(:d AS text[])))",
            {
                "m": int(ctx.snap["audit"]["max_id"]),
                "a": str(sec.get("action", "")),
                "k": str(sec.get("doc_id_key", "doc_id")),
                "d": ctx.docs,
            },
        )
        out.append(
            Result(
                "PRE.9",
                PASS if later == 0 else NOREAD,
                later,
                0,
                "removals of documents outside this snapshot's scope that ran after it (the snapshot is void)",
            )
        )
    if "PAGE" in ctx.leg.groups:
        floor = int(ctx.snap["floor"].get("min_visible_facts", -1))
        out.append(
            Result(
                "PRE.8",
                PASS if floor >= 0 else NOREAD,
                int(floor >= 0),
                1,
                "the page floor's lever was readable in the store's km.toml at the snapshot",
            )
        )
    return out


def check_fitness(ctx: Ctx) -> list[Result]:
    """FIT: the store can show each rule the leg reads (C2; a zero is NO READING: the fixture is fixed first)."""
    exposure = ctx.snap["exposure"]
    return [
        Result(
            f"FIT.{name}",
            PASS if int(exposure.get(name, 0)) >= 1 else NOREAD,
            int(exposure.get(name, 0)),
            1,
            "exposure at the snapshot (at least one is needed)",
        )
        for name in ctx.leg.require_exposure
    ]


# --------------------------------------------------------------------------------------------------------- TBL
def check_tables(ctx: Ctx) -> list[Result]:
    """TBL: ONE READ PER TABLE of the live schema, generated from the catalogue and the registries."""
    uuids, texts = removed_ids(ctx.snap)
    scrub = {t: ctx.exp.get(t).scrub for t in ctx.schema}
    after = sweep(ctx.conn, ctx.schema, uuids, texts, scrub, ctx.store_id)
    before: Mapping[str, Sequence[Any]] = ctx.snap["residue"]
    out: list[Result] = []
    for t in sorted(ctx.schema):
        cls = ctx.exp.get(t).cls(ctx.policy, ctx.act)
        if cls == "EMPTY" and ctx.leg.single_store_proof:
            cls = "NONE"
        a = after[t]
        b = before.get(t, [0])
        cid = f"TBL.{t}"
        if cls in ("GO", "ABSENT"):
            out.append(
                count_result(
                    cid,
                    a.rows,
                    0,
                    f"class {cls}: rows still carrying a removed id",
                    scope=int(b[0]),
                )
            )
        elif cls == "NONE":
            if int(b[0]):
                out.append(
                    Result(
                        cid,
                        NOREAD,
                        int(b[0]),
                        0,
                        "class NONE, yet it carried the ids at the snapshot (card fix)",
                    )
                )
            else:
                out.append(count_result(cid, a.rows, 0, "class NONE: rows carrying a removed id"))
        elif cls == "EMPTY":
            n = ctx.scalar(f"SELECT count(*) FROM km.{qident(t)}")
            out.append(count_result(cid, n, 0, "class EMPTY: rows in a table that holds none here"))
        elif cls in ("KEEP", "KEEP-OLD"):
            keys = ctx.snap.get("kept_rows", {}).get(t, {"pk": [], "row": []})
            _present, equal = rows_still_equal(ctx.conn, ctx.schema[t], keys, ctx.exp.get(t).scrub)
            out.append(
                count_result(
                    cid,
                    equal,
                    len(keys["row"]),
                    f"class {cls}: rows that carried the ids at the snapshot, present and byte-equal",
                    scope=len(keys["row"]),
                )
            )
            if cls == "KEEP-OLD":
                out.append(
                    count_result(
                        f"{cid}.current", a.current, 0, "CURRENT revisions carrying a removed id"
                    )
                )
        elif cls == "OLD-ONLY":
            out.append(
                count_result(
                    f"{cid}.current", a.current, 0, "CURRENT revisions carrying a removed id"
                )
            )
        elif cls == "RECORD":
            out.extend(_record(ctx, t))
        elif cls == "EITHER":
            keys = ctx.snap.get("kept_rows", {}).get(t, {"pk": [], "row": []})
            present, equal = rows_still_equal(ctx.conn, ctx.schema[t], keys, ctx.exp.get(t).scrub)
            now_pk = row_keys(ctx.conn, ctx.schema[t], uuids, texts, (), ctx.store_id)["pk"]
            new = len(set(now_pk) - set(keys["pk"]))
            gone = present == 0 and a.rows == 0
            kept = equal == len(keys["row"])
            label = "class EITHER: all gone" if gone else "class EITHER: all kept, unchanged"
            if new:
                label = "class EITHER: a row that was not there at the snapshot names a removed id"
            elif not (gone or kept):
                label = "class EITHER: partly removed or changed"
            out.append(
                Result(
                    cid,
                    PASS if ((gone or kept) and not new) else FAIL,
                    new if new else present,
                    0 if (gone or new) else len(keys["row"]),
                    label,
                    scope=len(keys["row"]),
                )
            )
        # KEEP-MUT prints no TBL line: REMC.<table> reads which columns of which rows moved
    return out


def _record(ctx: Ctx, table: str) -> list[Result]:
    """A kept record: the rows that carried the ids, and the rows of its scrub scope, still exist; the scrub
    columns are NULL on the rows of the scrub scope (REM-1 / REM-3, D-2133)."""
    shape = ctx.schema[table]
    row = ctx.exp.get(table)
    cid = f"TBL.{table}"
    scrub_keys = list(ctx.snap.get("scrub_keys", {}).get(table, []))
    keys = sorted(set(ctx.snap.get("record_keys", {}).get(table, [])) | set(scrub_keys))
    if not shape.pk:
        return [
            Result(cid, NOREAD, 0, 0, "class RECORD: the table has no key to follow its rows by")
        ]
    scrub = [c for c in row.scrub if shape.has(c)]
    scrub_expr = (
        "(" + " OR ".join(f"t.{qident(c)} IS NOT NULL" for c in scrub) + ")" if scrub else "false"
    )
    n, dirty = ctx.conn.execute(
        text(
            f"SELECT count(*), count(*) FILTER (WHERE {scrub_expr} AND md5({pk_expr(shape)}) = ANY(CAST(:sk AS text[])))"
            f" FROM km.{qident(table)} t WHERE md5({pk_expr(shape)}) = ANY(CAST(:k AS text[]))"
        ),
        {"k": keys, "sk": scrub_keys},
    ).one()
    out = [
        count_result(
            cid,
            int(n),
            len(keys),
            "class RECORD: rows that carried the ids or lie in the scrub scope, still present",
            scope=len(keys),
        )
    ]
    if row.scrub and ctx.act != "remove":
        out.append(
            Result(
                f"{cid}.scrub",
                PASS,
                0,
                0,
                "not read: the document stays, so its stored text is not this act's to scrub",
                scope=0,
            )
        )
    elif row.scrub:
        out.append(
            count_result(
                f"{cid}.scrub",
                int(dirty),
                0,
                "kept record rows of the scrub scope whose text or vector column is still set",
                scope=len(scrub_keys),
            )
        )
    return out


# --------------------------------------------------------------------------------------------------------- REM / REMC
def check_remainder(ctx: Ctx) -> list[Result]:
    """REM: nothing else went. Every row outside the act's scope that existed at the snapshot still exists."""
    out: list[Result] = []
    now = ctx.now_content()
    for t, rows in sorted(ctx.snap["content"].items()):
        if t not in now:
            out.append(
                Result(f"REM.{t}", NOREAD, 0, 0, "the table or its key is gone from the schema")
            )
            continue
        here = set(now[t]["pk"])
        missing = sum(1 for k in rows["pk"] if k not in here)
        out.append(
            count_result(
                f"REM.{t}",
                missing,
                0,
                "rows outside the act's scope that are gone",
                scope=len(rows["pk"]),
            )
        )
    return out


def moved_rows(ctx: Ctx, table: str) -> tuple[int, int]:
    """(rows whose content moved beyond their allowed set, rows compared) of one remainder table."""
    rows = ctx.snap["content"][table]
    now = ctx.now_content().get(table, {"pk": [], "h": []})
    here = dict(zip(now["pk"], now["h"], strict=True))
    moved = {k for k, h in zip(rows["pk"], rows["h"], strict=True) if k in here and here[k] != h}
    if moved and ctx.leg.live and table in PERSON_NOW:
        shape = ctx.schema[table]
        person = {
            str(r[0])
            for r in ctx.conn.execute(
                text(
                    f"SELECT md5({pk_expr(shape)}) FROM km.{qident(table)} t WHERE {PERSON_NOW[table]}"
                )
            )
        }
        # only a row that BECAME person-decided since the snapshot: an old decision a machine rewrote is still read
        moved -= person - set(ctx.snap.get("person_before", {}).get(table, []))
    return len(moved), len(rows["pk"])


def check_content(ctx: Ctx) -> list[Result]:
    """REMC: what must STAY is read for its CONTENT. A row outside the act's scope is byte-equal to its snapshot
    row but in the columns its rule may move (w11del.snapshot:remc_classes names each set by its line)."""
    out: list[Result] = []
    for t in sorted(ctx.snap["content"]):
        cid = f"REMC.{t}"
        if t not in ctx.now_content():
            out.append(Result(cid, NOREAD, 0, 0, "the table or its key is gone from the schema"))
        elif ctx.ingest_after and t in INGEST_MOVED:
            out.append(
                Result(
                    cid,
                    PASS,
                    0,
                    0,
                    "not read: kept rows of this table move with the facts ingested after the act",
                    scope=0,
                )
            )
        elif ctx.leg.live and t == "conversations":
            out.append(
                Result(
                    cid,
                    PASS,
                    0,
                    0,
                    "not read on the live store: people converse meanwhile",
                    scope=0,
                )
            )
        else:
            moved, n = moved_rows(ctx, t)
            out.append(
                count_result(
                    cid,
                    moved,
                    0,
                    "rows outside the act's scope whose content moved beyond what their rule allows",
                    scope=n,
                )
            )
    return out


# --------------------------------------------------------------------------------------------------------- AUD
def bad_leaves(
    node: Any, *, db: str, enums: Mapping[str, Sequence[str]], key: str = "", parent: str = ""
) -> int:
    """Values of an audit ref that are not an id, a count or a word of the contract's closed vocabulary: text."""
    if isinstance(node, Mapping):
        n = sum(1 for k in node if not _KEY_SHAPE.match(str(k)))
        return n + sum(
            bad_leaves(v, db=db, enums=enums, key=str(k), parent=key) for k, v in node.items()
        )
    if isinstance(node, list):
        return sum(bad_leaves(v, db=db, enums=enums, key=key, parent=parent) for v in node)
    if not isinstance(node, str):
        return 0  # a number, a boolean, null
    if _ID_SHAPE.match(node):
        return 0
    if key in enums and node in enums[key]:
        return 0
    if key == "error" and _ERROR_CLASS.match(node):
        return 0
    if key == "name" and parent == "db" and node == db:
        return 0
    if key == "path" and _STORE_PATH.match(node) and ".." not in node.split("/"):
        return 0
    return 1


def check_audit(ctx: Ctx) -> list[Result]:
    """AUD: audit rows are kept (R-147-72); one row a removed document, ids and counts only (W-r1 A45.3)."""
    a = ctx.snap["audit"]
    n, h = ctx.conn.execute(
        text(
            "SELECT count(*), coalesce(md5(string_agg(h, '' ORDER BY id)), '') FROM (SELECT id,"
            " md5(concat_ws('|', CAST(id AS text), action, actor, CAST(ref AS text), CAST(ts AS text))) AS h"
            " FROM km.audit_log WHERE id <= :m AND NOT (action = ANY(CAST(:ign AS text[])))) x"
        ),
        {"m": int(a["max_id"]), "ign": list(AUDIT_IGNORED)},
    ).one()
    same = int(n) == int(a["count"]) and str(h) == str(a["md5"])
    out = [
        Result(
            "AUD.1",
            PASS if same else FAIL,
            int(n),
            int(a["count"]),
            "audit rows of the snapshot: all present, byte-equal",
            scope=int(a["count"]),
        )
    ]
    if ctx.act != "remove":
        return out
    sec = ctx.contract.section("removal_audit")
    shared = ctx.policy == "shared"
    action = str(sec.get("action" if shared else "personal_action", ""))
    family = [action]
    if shared:
        family += [str(sec.get("files_action", ""))]
        family += [str(x) for x in ctx.contract.section("retirement").get("audit_actions", [])]
    rows = ctx.conn.execute(
        text(
            "SELECT action, actor, CAST(ref AS text) FROM km.audit_log WHERE id > :m"
            " AND action = ANY(CAST(:a AS text[])) ORDER BY id"
        ),
        {"m": int(a["max_id"]), "a": family},
    ).all()
    db = str(ctx.conn.execute(text("SELECT current_database()")).scalar_one())
    enums: Mapping[str, Sequence[str]] = sec.get("enum_values", {})
    refs = [(str(r[0]), str(r[1] or ""), json.loads(r[2]) if r[2] else {}) for r in rows]
    # AUD.3 reads THE ACT'S OWN rows only (m-2, D-2531): the removal and file-step rows of the snapshot's documents (a
    # person's abandoned file step is not the act's: km.removal.health:abandon_file_step) and the retirement rows that
    # name a thing the act judged or a row that points at one; never an unretire (a removal unretires nothing). A
    # person's unretire or abandon in the window is outside the read, and the run orders keep it out of the window.
    scope_docs = {r[0] for r in ctx.snap["doc_rows"]}
    nb = set(ctx.snap["judged"]) | set(ctx.snap["entity_neighbourhood"])
    doc_key = str(sec.get("doc_id_key", "doc_id"))
    retire_action = "entity.retire"
    files_action = str(sec.get("files_action", "")) if shared else ""

    def own(act_word: str, ref: Any) -> bool:
        if not isinstance(ref, Mapping):
            return False
        if act_word == retire_action:
            return bool({str(e) for e in ref.get("entity_ids", []) or []} & nb)
        return act_word in (action, files_action) and (
            str(ref.get(doc_key, "")) in scope_docs and ref.get("state") != "abandoned"
        )

    acts = [(w, a, ref) for w, a, ref in refs if own(w, ref)]
    by_doc: dict[str, list[tuple[str, Mapping[str, Any]]]] = {}
    for act_word, actor, ref in refs:
        if act_word == action and isinstance(ref, Mapping):
            by_doc.setdefault(str(ref.get(str(sec.get("doc_id_key", "doc_id")), "")), []).append(
                (actor, ref)
            )
    docs = {r[0]: r[1] for r in ctx.snap["doc_rows"]}
    exactly_one = sum(1 for d in docs if len(by_doc.get(d, [])) == 1)
    out.append(
        count_result(
            "AUD.2",
            exactly_one,
            len(docs),
            "removed documents with exactly one removal audit row",
            scope=len(docs),
        )
    )
    out.append(
        count_result(
            "AUD.3",
            sum(bad_leaves(ref, db=db, enums=enums) for _w, _a, ref in acts),
            0,
            "values in the act's audit rows that are not an id, a count or a word of the closed vocabulary",
            scope=len(acts),
        )
    )
    if not shared:
        return out
    with_hash = sum(
        1
        for d, sha in docs.items()
        if any(
            ref.get(str(sec.get("sha256_key", "sha256"))) == sha for _a, ref in by_doc.get(d, [])
        )
    )
    out.append(
        count_result(
            "AUD.4",
            with_hash,
            len(docs),
            "removal audit rows that carry the file hash",
            scope=len(docs),
        )
    )
    # AUD.5: who, and how much: the actor is named and the row's counts are the snapshot's (A45.3)
    labels: Mapping[str, str] = sec.get("count_labels", {})
    ckey = str(sec.get("counts_key", "counts"))
    wrong = 0
    rel_sum = 0
    for d in docs:
        mine = by_doc.get(d, [])
        if len(mine) != 1:
            wrong += 1
            continue
        actor, ref = mine[0]
        counts = ref.get(ckey) if isinstance(ref.get(ckey), Mapping) else {}
        want = ctx.snap["doc_counts"].get(d, [0, 0, 0])
        got = [
            int(counts.get(str(labels.get(k, k)), 0)) for k in ("passages", "facts", "relations")
        ]
        rel_sum += got[2]
        if not actor or got[:2] != [int(want[0]), int(want[1])]:
            wrong += 1
    # a relation is counted by the document whose scope removed it; over the request the sum is the snapshot's
    if rel_sum != len(ctx.snap["relation_ids"]):
        wrong += 1
    out.append(
        count_result(
            "AUD.5",
            wrong,
            0,
            "removal audit rows with no actor, or whose passage, fact or relation counts are not the snapshot's",
            scope=len(docs),
        )
    )
    return out


# --------------------------------------------------------------------------------------------------------- PAGE
def check_pages(ctx: Ctx) -> list[Result]:
    """PAGE: the INV.01 line (W-r1 A3.7; AL-6.2) and the ruled end states (R-147-77; AL-6.1)."""
    out: list[Result] = []
    dk = dangling_key(ctx.conn, ctx.schema, ctx.store_id)
    out.append(
        count_result(
            "PAGE.1",
            dk["dangling_key_pages"],
            0,
            "published pages citing a row that is not there (the dangling key)",
            scope=int(dk["published"]),
        )
    )
    touched: Mapping[str, int] = ctx.snap["pages_touched"]
    stale = 0
    if touched:
        rows = ctx.conn.execute(
            text(
                "SELECT CAST(page_id AS text), current_rev FROM km.pages WHERE page_id = ANY(CAST(:p AS uuid[]))"
            ),
            {"p": sorted(touched)},
        ).all()
        stale = sum(1 for pid, rev in rows if int(rev) > 0 and int(rev) == int(touched[str(pid)]))
    out.append(
        count_result(
            "PAGE.2",
            stale,
            0,
            "touched pages still published on the revision that cited the removed rows",
            scope=len(touched),
        )
    )
    judged = sorted(set(ctx.snap["judged"]) | set(ctx.snap["entity_neighbourhood"]))
    # a page already below the floor at the snapshot that the act did not touch is not this act's (it is counted
    # in the snapshot's exposure, never silently): the ruling speaks of pages that fall below AFTER an act
    before = set(ctx.snap.get("floor_breach_before", [])) - set(touched)
    breach = [
        p
        for p in floor_breach_pages(ctx.conn, judged, ctx.snap["floor"], ctx.store_id)
        if p not in before
    ]
    out.append(
        count_result(
            "PAGE.3",
            len(breach),
            0,
            "published pages of judged things below the fact floor",
            scope=len(judged),
        )
    )
    off_with_vector = ctx.scalar(
        "SELECT count(*) FROM km.pages t WHERE t.current_rev = 0 AND t.embedding IS NOT NULL"
        " AND (t.page_id = ANY(CAST(:p AS uuid[])) OR t.entity_id = ANY(CAST(:e AS uuid[])))"
        + ctx.sp("pages"),
        ctx.sb({"p": sorted(touched), "e": judged}),
    )
    out.append(
        count_result(
            "PAGE.4",
            off_with_vector,
            0,
            "withdrawn pages still in the page vector arm",
            scope=len(touched),
        )
    )
    if ctx.leg.lint_spot and ctx.phase == "drained":
        out.append(_lint_spot(ctx, sorted(touched)))
    return out


def _lint_spot(ctx: Ctx, pages: Sequence[str]) -> Result:
    """PAGE.5: every touched page that is published, read with the two product functions the health check calls
    (citation_lint over resolvable_ids of a freshly built page input), in the card's own loop, counting every
    not-ok lint, the health check's WARN classes included (W-r1 A3.7 LIMIT, F8)."""
    try:
        from uuid import UUID

        from km.common.config import load_config
        from km.synth.lint import citation_lint
        from km.synth.project import build_entity_page_input, build_topic_page_input, resolvable_ids
    except Exception:
        return Result("PAGE.5", WAIT, 0, 0, "the product's page lint is not importable")
    rows = ctx.conn.execute(
        text(
            "SELECT CAST(p.page_id AS text), p.kind, CAST(p.entity_id AS text), p.topic_slug, r.markdown"
            " FROM km.pages p JOIN km.page_revisions r ON r.page_id = p.page_id AND r.rev = p.current_rev"
            " WHERE p.current_rev > 0 AND p.page_id = ANY(CAST(:p AS uuid[])) ORDER BY 1"
        ),
        {"p": list(pages)},
    ).all()
    cfg = load_config()
    breaches = 0
    try:
        for _pid, kind, entity_id, slug, markdown in rows:
            if kind == "entity" and entity_id:
                page_input = build_entity_page_input(ctx.conn, UUID(str(entity_id)), cfg)
            elif kind == "topic" and slug:
                page_input = build_topic_page_input(ctx.conn, str(slug), cfg)
            else:
                page_input = None
            if (
                page_input is None
                or not citation_lint(str(markdown or ""), resolvable_ids(page_input)).ok
            ):
                breaches += 1
    except Exception:
        return Result("PAGE.5", NOREAD, 0, 0, "the product's page lint raised on a touched page")
    return count_result(
        "PAGE.5",
        breaches,
        0,
        "touched published pages failing the product's citation lint on a fresh pool",
        scope=len(rows),
    )


# --------------------------------------------------------------------------------------------------------- RET
def expected_retired(ctx: Ctx) -> list[str]:
    """The things the act leaves with no evidence and free to go. A removal: predicted at the snapshot. A re-ingest
    in place: judged on the store as it stands after the document's resolve and relate (W-r1 A3.4)."""
    if ctx.act in ("remove", "defect"):
        return list(ctx.snap["retire_predicted"])
    rows = read_entities(ctx.conn, [], list(ctx.snap["judged"]), Contract({}))
    return sorted(retirement_set(rows, ctx.snap["judged"], seed_exempt=ctx.policy == "shared"))


def check_retirement(ctx: Ctx) -> list[Result]:
    """RET: a thing with no fact and no relation left is RETIRED on the shared store, exactly those, reversibly
    (R-147-79; AL-2.1 .. AL-2.8); a personal store hard-deletes them (R-141b-5)."""
    exp_set = expected_retired(ctx)
    n_exp = len(exp_set)
    if ctx.act == "reingest" and ctx.phase != "drained":
        return [
            Result(
                "RET.0",
                NOREAD,
                0,
                0,
                "a re-ingest is judged only after its resolve and relate have drained",
            )
        ]
    if ctx.policy == "personal":
        left = ctx.scalar(
            "SELECT count(*) FROM km.entities t WHERE t.entity_id = ANY(CAST(:e AS uuid[]))"
            + ctx.sp("entities"),
            ctx.sb({"e": exp_set}),
        )
        return [
            count_result(
                "RET.1",
                left,
                0,
                "unevidenced things still stored (personal: hard delete)",
                scope=n_exp,
            )
        ]
    sec = ctx.contract.section("retirement")
    col = retirement_column(ctx.conn, ctx.contract)
    if col is None:
        return [Result("RET.0", WAIT, 0, 0, "the store has no retirement column")]
    qc, rv = qident(col), str(sec.get("value", "retired"))
    retired_ok = ctx.scalar(
        f"SELECT count(*) FROM km.entities WHERE entity_id = ANY(CAST(:e AS uuid[])) AND {qc} = :rv",
        {"e": exp_set, "rv": rv},
    )
    out = [
        count_result(
            "RET.1",
            retired_ok,
            n_exp,
            "unevidenced things that are stored and retired",
            scope=n_exp,
        )
    ]
    extra = ctx.scalar(
        f"SELECT count(*) FROM km.entities WHERE {qc} = :rv AND NOT (entity_id = ANY(CAST(:e AS uuid[])))"
        " AND NOT (entity_id = ANY(CAST(:b AS uuid[])))",
        {"e": exp_set, "rv": rv, "b": list(ctx.snap.get("retired_before_all", []))},
    )
    out.append(
        count_result(
            "RET.2",
            extra,
            0,
            "things retired by the act that still hold evidence or are kept by a pointer",
        )
    )
    vcol = str(sec.get("vector_column", "description_embedding"))
    if ctx.schema["entities"].has(vcol):
        # the retirement empties the identifiers with the vector; REMC lets the column move on these rows, so THIS read
        # says what it must have become (REVIEW-W11PROOF-2: another code put in its place passed)
        with_vec = ctx.scalar(
            f"SELECT count(*) FROM km.entities WHERE entity_id = ANY(CAST(:e AS uuid[])) AND ({qident(vcol)} IS NOT NULL"
            " OR identifiers <> '{}'::jsonb)",
            {"e": exp_set},
        )
        out.append(
            count_result(
                "RET.3",
                with_vec,
                0,
                "retired things whose vector or identifiers are still stored",
                scope=n_exp,
            )
        )
    else:
        out.append(
            Result(
                "RET.3",
                WAIT,
                0,
                0,
                "the store has no column of the name the contract gives the vector",
            )
        )
    published = ctx.scalar(
        "SELECT count(*) FROM km.pages WHERE entity_id = ANY(CAST(:e AS uuid[])) AND current_rev > 0",
        {"e": exp_set},
    )
    out.append(
        count_result(
            "RET.4", published, 0, "retired things whose page is still published", scope=n_exp
        )
    )
    cited = ctx.scalar(
        "SELECT (SELECT count(*) FROM km.claims WHERE entity_id = ANY(CAST(:e AS uuid[])))"
        " + (SELECT count(*) FROM km.relations WHERE subj_id = ANY(CAST(:e AS uuid[])) OR obj_id = ANY(CAST(:e AS uuid[])))",
        {"e": exp_set},
    )
    out.append(
        count_result(
            "RET.5", cited, 0, "facts or relations that still reach a retired thing", scope=n_exp
        )
    )
    out.append(_route_read(ctx, exp_set))
    alias_t = str(sec.get("alias_table", ""))
    if alias_t in ctx.schema:
        left = ctx.scalar(
            f"SELECT count(*) FROM km.{qident(alias_t)} WHERE entity_id = ANY(CAST(:e AS uuid[]))",
            {"e": exp_set},
        )
        out.append(
            count_result(
                "RET.7",
                left,
                0,
                "alias rows of a retired thing still stored",
                scope=int(ctx.snap.get("aliases_retire", 0)) if ctx.act != "reingest" else n_exp,
            )
        )
    else:
        out.append(
            Result("RET.7", WAIT, 0, 0, "the store has no alias table of the contract's name")
        )
    ledger = str(sec.get("ledger_table", ""))
    if ledger in ctx.schema and int(ctx.snap.get("ledger_max_id", -1)) >= 0:
        recorded = ctx.scalar(
            f"SELECT count(DISTINCT entity_id) FROM km.{qident(ledger)} WHERE entity_id = ANY(CAST(:e AS uuid[]))"
            f" AND verdict = :v AND ledger_id > :m AND {qident(str(sec.get('ledger_before_image', 'before_image')))} IS NOT NULL",
            {
                "e": exp_set,
                "v": str(sec.get("ledger_verdict", "retired")),
                "m": int(ctx.snap["ledger_max_id"]),
            },
        )
        out.append(
            count_result(
                "RET.8",
                recorded,
                n_exp,
                "retired things with a ledger row of the retirement and its before-image (reversible)",
                scope=n_exp,
            )
        )
    else:
        out.append(Result("RET.8", WAIT, 0, 0, "the store has no ledger of the contract's name"))
    return out


def _listed(body: Any, key: str) -> set[str] | None:
    """The ids a list route answered, or None when the body is not a list of objects."""
    if not isinstance(body, list):
        return None
    return {str(item.get(key)) for item in body if isinstance(item, Mapping)}


def _route_read(ctx: Ctx, exp_set: Sequence[str]) -> Result:
    """RET.6: the SCAN route does not list a retired thing (R-147-79 "a state every reader skips"; DK 1.2: the standing
    predicate binds a scan; a FOUND-BY-ID route is exempt and is not read: REVIEW-DEL8-merge4 section 4, D-2531). Each
    thing is asked for by its canonical name at the snapshot (the local-only artefact). The route is read only after it
    has LISTED a kept, active thing of the act with the same cookie: an API that is down, a refused cookie or a wrong
    path reads NO READING, never the good word; so does a full page (absence by the limit is not absence by the
    predicate) and a thing whose name the snapshot did not keep."""
    sec = ctx.contract.section("retirement_route")
    route = str(sec.get("scan_route", ""))
    if ctx.fetch is None or not route:
        return Result(
            "RET.6", WAIT, 0, 0, "no route read: whether a retired thing is listed is unread"
        )
    if "scan_listable" not in ctx.snap:
        return Result(
            "RET.6", NOREAD, 0, 0, "the snapshot predates the scan read (no scan_listable set)"
        )
    listable = set(ctx.snap["scan_listable"])
    sample = [e for e in exp_set if e in listable][:25]
    if not sample:
        return Result(
            "RET.6",
            PASS,
            0,
            0,
            "no retired thing the scan route could list at the snapshot (none active and unmerged): reads neither",
            scope=0,
        )
    fetch = ctx.fetch
    names: Mapping[str, str] = (ctx.files_before or {}).get("entity_names", {})
    limit = int(sec.get("scan_limit", 100))
    key = str(sec.get("id_key", "entity_id"))

    def scan(entity_id: str) -> tuple[int, set[str] | None, int]:
        status, body = fetch(route.format(name=quote(names[entity_id], safe=""), limit=limit))
        ids = _listed(body, key)
        return status, ids, len(body) if isinstance(body, list) else 0

    control = [c for c in ctx.snap.get("control_entities", []) if c in names]
    if not control:
        return Result(
            "RET.6",
            NOREAD,
            0,
            1,
            "no kept, active thing of the act (with its name) to prove the scan route with (the control read)",
        )
    status, ids, _n = scan(control[0])
    if status != int(sec.get("control_status", 200)) or ids is None or control[0] not in ids:
        return Result(
            "RET.6",
            NOREAD,
            0,
            1,
            "the scan route did not list a kept thing: unreachable, refused or a wrong path",
        )
    wrong = unread = 0
    for e in sample:
        if e not in names:
            unread += 1
            continue
        status, ids, n = scan(e)
        if status != 200 or ids is None:
            unread += 1
        elif e in ids:
            wrong += 1
        elif n >= limit:
            unread += 1
    if unread and not wrong:
        return Result(
            "RET.6",
            NOREAD,
            0,
            len(sample),
            f"retired things the scan route could not be read for: {unread} (no answer, a full page or no name)",
        )
    return count_result(
        "RET.6",
        wrong,
        0,
        "retired things the scan route still lists",
        scope=len(sample),
    )


# --------------------------------------------------------------------------------------------------------- TEN / REV / CL
def check_tensions(ctx: Ctx) -> list[Result]:
    """TEN (shared): no tension row is deleted (REM.tensions). With the conflict acts OFF a removed pole is flagged
    and nothing is retracted (K3_RULES tensions; AL-5.1); with them ON the retraction is lane L5's (WAITING). A
    tension a person touched moves in its flag only (INV.03; R-147-82)."""
    ids = list(ctx.snap["tensions_removed_pole"])
    person = list(ctx.snap["tensions_person_touched"])
    sec = ctx.contract.section("tension")
    flag = str(sec.get("flag_column", "needs_reeval"))
    out: list[Result] = []
    if ctx.acts_on and ids:
        out.append(
            Result(
                "TEN.1",
                WAIT,
                0,
                0,
                "the conflict acts are on: the retraction of a removed pole is lane L5's read (ACT.tension)",
            )
        )
    else:
        unflagged = ctx.scalar(
            f"SELECT count(*) FROM km.tensions WHERE tension_id = ANY(CAST(:i AS uuid[])) AND NOT {qident(flag)}",
            {"i": ids},
        )
        retracted = ctx.scalar(
            "SELECT count(*) FROM km.tensions WHERE tension_id = ANY(CAST(:i AS uuid[]))"
            " AND retracted_at IS NOT NULL AND NOT (tension_id = ANY(CAST(:b AS uuid[])))",
            {
                "i": sorted(set(ids) - set(person)),  # a person's tension is TEN.2's read
                "b": list(ctx.snap.get("tensions_retracted_before", [])),
            },
        )
        out.append(
            count_result(
                "TEN.1",
                unflagged + retracted,
                0,
                "tensions with a removed pole not flagged, or retracted while the conflict acts are off",
                scope=len(ids),
            )
        )
    rows = ctx.snap["content"].get("tensions")
    if rows is not None and not (ctx.ingest_after and "tensions" in INGEST_MOVED):
        before = dict(zip(rows["pk"], rows["h"], strict=True))
        now_rows = ctx.now_content().get("tensions", {"pk": [], "h": []})
        now = dict(zip(now_rows["pk"], now_rows["h"], strict=True))
        moved = sum(1 for t in person if before.get(md5_of(t)) != now.get(md5_of(t)))
        label = "tensions a person touched that differ from their snapshot row beyond the flag"
    else:
        moved = ctx.scalar(
            "SELECT count(*) FROM km.tensions WHERE tension_id = ANY(CAST(:i AS uuid[]))"
            " AND retracted_at IS NOT NULL AND NOT (tension_id = ANY(CAST(:b AS uuid[])))",
            {"i": person, "b": list(ctx.snap.get("tensions_retracted_before", []))},
        )
        label = "tensions a person touched that were retracted"
    out.append(count_result("TEN.2", moved, 0, label, scope=len(person)))
    return out


def check_review(ctx: Ctx) -> list[Result]:
    """REV: no open review item asks a person to act on something that is gone (W-r1 A3.10), but the one item a
    NULLed human pointer files FOR a person (A3.6), which must be there."""
    uuids, texts = removed_ids(ctx.snap)
    gone_entities = (
        expected_retired(ctx) if (ctx.act != "reingest" or ctx.phase == "drained") else []
    )
    sec = ctx.contract.section("review_close")
    okind, obasis = str(sec.get("orphan_kind", "")), str(sec.get("orphan_basis", ""))
    kkey, rkey = str(sec.get("orphan_kept_key", "")), str(sec.get("orphan_removed_key", ""))
    pairs: Sequence[Sequence[str]] = ctx.snap.get("pointer_facts", [])
    pred = table_predicate(ctx.schema["review_items"]) or "false"
    named = sorted(set(texts) | set(gone_entities))
    orphan = (
        "(CAST(t.kind AS text) = :okind AND coalesce(t.ref ->> 'basis', '') = :obasis"
        " AND coalesce(t.ref ->> :kkey, '') = ANY(CAST(:kept AS text[])))"
    )
    ob = {"okind": okind, "obasis": obasis, "kkey": kkey, "kept": [p[0] for p in pairs]}
    still_open = (
        ctx.scalar(
            f"SELECT count(*) FROM km.review_items t WHERE t.status = 'open' AND {pred} AND NOT {orphan}"
            + ctx.sp("review_items"),
            ctx.sb({"u": sorted(set(uuids) | set(gone_entities)), "t": named, **ob}),
        )
        if named
        else 0
    )
    out = [
        count_result(
            "REV.1",
            still_open,
            0,
            "open review items naming a removed row or a retired thing",
            scope=len(ctx.snap["review_open_naming"]),
        )
    ]
    if ctx.policy != "shared":
        return out
    machine = list(sec.get("machine_statuses", ["auto_resolved"]))
    # a held version's item is a person's to close (NEWV.1 reads it), whatever it names
    naming = sorted(set(ctx.snap["review_open_naming"]) - set(ctx.snap["held_items"]))
    bad = ctx.scalar(
        "SELECT count(*) FROM km.review_items WHERE item_id = ANY(CAST(:i AS uuid[])) AND NOT (status = ANY(CAST(:m AS text[])))",
        {"i": naming, "m": machine},
    )
    out.append(
        count_result(
            "REV.2",
            bad,
            0,
            "such items closed by anything but the machine status",
            scope=len(ctx.snap["review_open_naming"]),
        )
    )
    if ctx.act == "remove":
        filed = 0
        for kept, removed in pairs:
            filed += int(
                ctx.scalar(
                    f"SELECT count(*) FROM km.review_items t WHERE {orphan.replace('ANY(CAST(:kept AS text[]))', ':one')}"
                    " AND t.ref ->> :rkey = :gone AND NOT (t.status = ANY(CAST(:m AS text[])))",
                    {**ob, "one": kept, "rkey": rkey, "gone": removed, "m": machine},
                )
                == 1
            )
        out.append(
            count_result(
                "REV.3",
                filed,
                len(pairs),
                "kept facts whose human pointer named a removed fact, each with its one item filed for a person",
                scope=len(pairs),
            )
        )
    return out


def check_clusters(ctx: Ctx) -> list[Result]:
    """CL: clusters recomputed or removed, fact counts true (W-r1 A3.2, A3.3)."""
    touched = list(ctx.snap["clusters_touched"])
    bad = ctx.scalar(
        "SELECT count(*) FROM km.clusters k WHERE k.cluster_id = ANY(CAST(:k AS uuid[])) AND ("
        " k.member_count = 0 OR k.member_count <> (SELECT count(*) FROM km.claims c WHERE c.cluster_id = k.cluster_id)"
        " OR (k.primary_claim_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM km.claims c WHERE c.claim_id = k.primary_claim_id)))",
        {"k": touched},
    )
    out = [
        count_result(
            "CL.1",
            bad,
            0,
            "touched clusters left empty, miscounted or led by a missing fact",
            scope=len(touched),
        )
    ]
    stale = ctx.scalar(
        "SELECT count(*) FROM km.entities e WHERE e.entity_id = ANY(CAST(:e AS uuid[]))"
        " AND e.claim_count <> (SELECT count(*) FROM km.claims c WHERE c.entity_id = e.entity_id)",
        {"e": list(ctx.snap["judged"])},
    )
    out.append(
        count_result(
            "CL.2",
            stale,
            0,
            "things whose stored fact count differs from their live facts",
            scope=len(ctx.snap["judged"]),
        )
    )
    return out


# --------------------------------------------------------------------------------------------------------- VEC / SRC / NEWID / HOLD / NEWV / PERS / ACT
def check_vectors(ctx: Ctx) -> list[Result]:
    """VEC: a nearest-neighbour read with an old passage's own vector returns no old passage (W-r1 A2.2)."""
    if ctx.vectors is None:
        return [Result("VEC.1", NOREAD, 0, 0, "no vector sample was kept at the snapshot")]
    if not ctx.vectors:
        return [
            Result(
                "VEC.1",
                PASS,
                0,
                0,
                "the act's passages held no vector at the snapshot: nothing to read",
                scope=0,
            )
        ]
    old = set(ctx.snap["chunk_ids"])
    hits = 0
    for _chunk_id, vec in ctx.vectors:
        rows = ctx.conn.execute(
            text(
                "SELECT CAST(chunk_id AS text) FROM km.chunks WHERE embedding IS NOT NULL ORDER BY embedding <=> CAST(:v AS vector) LIMIT 10"
            ),
            {"v": vec},
        ).all()
        hits += sum(1 for r in rows if str(r[0]) in old)
    return [
        count_result(
            "VEC.1",
            hits,
            0,
            "old passages returned by a nearest-neighbour read of their own vectors",
            scope=len(ctx.vectors),
        )
    ]


def check_source_state(ctx: Ctx) -> list[Result]:
    """SRC: past answers and old page versions SHOW "source removed" (R-147-72, R-147-73; r0 D-04). That the rows
    are kept is TBL's read; this is the shown state, read through the routes main ships (lane DEL-6; [source_state]),
    on the passages a past answer or a conversation source CITES first. SRC.1: the passage route asked WITH the
    passage's document answers its status with the ruled word (200 = the passage is still served: a FAIL). SRC.2: the
    page's revision list counts, on each old version that cited a row the act took, its cited rows that are gone. A
    route that does not answer (down, refused) is NO READING, never the good word."""
    sec = ctx.contract.section("source_state")
    fetch = ctx.fetch
    if fetch is None:
        return [
            Result(
                "SRC.1",
                WAIT,
                0,
                0,
                "no route read: the shown state is unread (lane DEL-6's route shapes)",
            )
        ]
    want = str(sec.get("removed_value" if ctx.act == "remove" else "updated_value", ""))
    field_name = str(sec.get("state_field", "source_state"))
    pstatus = int(sec.get("passage_status", 404))
    chunk_docs: Mapping[str, str] = ctx.snap.get("chunk_docs", {})
    cited = list(ctx.snap.get("cited_chunks", []))
    rest = [c for c in ctx.snap["chunk_ids"] if c not in set(cited)]
    sample = (cited + rest)[:25]
    wrong = unread = 0
    for cid in sample:
        doc = chunk_docs.get(cid)
        if doc is None:
            unread += 1
            continue
        status, body = fetch(str(sec.get("passage_route", "")).format(chunk_id=cid, doc_id=doc))
        if status == 200 or status == pstatus:
            if not (
                status == pstatus and isinstance(body, Mapping) and body.get(field_name) == want
            ):
                wrong += 1
        else:
            unread += 1
    out = [
        Result(
            "SRC.1",
            NOREAD,
            0,
            len(sample),
            f"removed passages the passage route could not be read for: {unread} (no answer, refused, no document)",
        )
        if unread and not wrong
        else count_result(
            "SRC.1", wrong, 0, "removed passages not shown in the ruled state", scope=len(sample)
        )
    ]
    # the old versions whose CITED-ID arrays name a row the act took: what main's list counts (contributing_claim_ids,
    # contributing_relation_ids; a version written before migration 0086 records no relation id, so one that names a
    # removed relation only in its text is not owed here: DEL-6's own words, card L-20)
    revs = ctx.conn.execute(
        text(
            "SELECT CAST(t.page_id AS text), t.rev FROM km.page_revisions t"
            " WHERE (t.contributing_claim_ids && CAST(:f AS text[])"
            " OR coalesce(t.contributing_relation_ids, '{}') && CAST(:r AS uuid[])) AND NOT EXISTS"
            " (SELECT 1 FROM km.pages p WHERE p.page_id = t.page_id AND p.current_rev = t.rev) ORDER BY 1, 2 LIMIT 25"
        ),
        {"f": list(ctx.snap["claim_ids"]), "r": list(ctx.snap["relation_ids"])},
    ).all()
    rev_key = str(sec.get("revision_rev_key", "rev"))
    gone_key = str(sec.get("revision_gone_key", "sources_gone"))
    by_page: dict[str, list[int]] = {}
    for page_id, rev in revs:
        by_page.setdefault(str(page_id), []).append(int(rev))
    wrong = unread = 0
    for page_id, wanted in sorted(by_page.items()):
        status, body = fetch(str(sec.get("revision_route", "")).format(page_id=page_id))
        if status != 200 or not isinstance(body, list):
            unread += len(wanted)
            continue
        listed = {
            int(item[rev_key]): item
            for item in body
            if isinstance(item, Mapping) and isinstance(item.get(rev_key), int)
        }
        for rev in wanted:
            gone = listed.get(rev, {}).get(gone_key)
            if not (isinstance(gone, int) and not isinstance(gone, bool) and gone > 0):
                wrong += 1
    out.append(
        Result(
            "SRC.2",
            NOREAD,
            0,
            len(revs),
            f"old page versions the revision list could not be read for: {unread} (no answer, refused)",
        )
        if unread and not wrong
        else count_result(
            "SRC.2", wrong, 0, "old page versions not shown in the ruled state", scope=len(revs)
        )
    )
    cited_facts = list(ctx.snap.get("claim_row_ids", []))[:25]
    claim_route = str(sec.get("claim_route", ""))
    if cited_facts and not claim_route:
        out.append(
            Result(
                "SRC.3",
                WAIT,
                len(cited_facts),
                0,
                "conversation sources that name a removed fact row: no route on main shows their state",
            )
        )
    else:
        wrong = unread = 0
        for fid in cited_facts:
            status, body = fetch(claim_route.format(claim_id=fid))
            if status != 200:
                unread += 1
            elif not (isinstance(body, Mapping) and body.get(field_name) == want):
                wrong += 1
        out.append(
            Result(
                "SRC.3",
                NOREAD,
                0,
                len(cited_facts),
                f"removed fact rows the route could not be read for: {unread} (no answer, refused)",
            )
            if unread and not wrong
            else count_result(
                "SRC.3",
                wrong,
                0,
                "removed fact rows a conversation source cites, not shown in the ruled state",
                scope=len(cited_facts),
            )
        )
    return out


def check_new_ids(ctx: Ctx) -> list[Result]:
    """NEWID: the same file submitted again is a NEW document with new ids (R-147-71); a re-ingest in place keeps
    the document and re-makes every passage under a new id (W-r1 A1.1)."""
    if not (
        (ctx.act == "remove" and ctx.phase == "resubmitted")
        or (ctx.act == "reingest" and ctx.phase == "drained")
    ):
        return [Result("NEWID.0", PASS, 0, 0, "not owed at this phase", scope=0)]
    doc_rows = ctx.snap["doc_rows"]
    shas = sorted({r[1] for r in doc_rows})
    old_docs = [r[0] for r in doc_rows]
    if ctx.act == "remove":
        per_sha = ctx.conn.execute(
            text(
                "SELECT t.sha256, count(*) FROM km.documents t WHERE t.sha256 = ANY(CAST(:h AS text[]))"
                " AND NOT (t.doc_id = ANY(CAST(:d AS uuid[])))"
                + ctx.sp("documents")
                + " GROUP BY 1"
            ),
            ctx.sb({"h": shas, "d": old_docs}),
        ).all()
        back = sum(1 for _s, n in per_sha if int(n) == 1)
        twice = sum(1 for _s, n in per_sha if int(n) > 1)
        if twice:
            out = [
                Result(
                    "NEWID.1",
                    FAIL,
                    twice,
                    0,
                    "files stored again as more than one document",
                    scope=len(shas),
                )
            ]
        else:
            out = [
                Result(
                    "NEWID.1",
                    PASS if back == len(shas) else NOREAD,
                    back,
                    len(shas),
                    "files stored again, each as exactly one new document",
                    scope=len(shas),
                )
            ]
        new_docs_sql = (
            "t.sha256 = ANY(CAST(:h AS text[])) AND NOT (t.doc_id = ANY(CAST(:d AS uuid[])))"
        )
    else:
        kept = ctx.scalar(
            "SELECT count(*) FROM km.documents WHERE doc_id = ANY(CAST(:d AS uuid[]))",
            {"d": old_docs},
        )
        out = [
            count_result(
                "NEWID.1",
                kept,
                len(old_docs),
                "documents re-ingested in place that kept their row",
                scope=len(old_docs),
            )
        ]
        new_docs_sql = "t.doc_id = ANY(CAST(:d AS uuid[]))"
    busy = ctx.scalar(
        f"SELECT count(*) FROM km.documents t WHERE {new_docs_sql} AND EXISTS (SELECT 1 FROM km.jobs j"
        f" WHERE j.doc_id = t.doc_id AND j.status IN {OPEN_JOB})",
        {"h": shas, "d": old_docs},
    )
    out.append(
        Result(
            "NEWID.2",
            PASS if busy == 0 else NOREAD,
            busy,
            0,
            "re-ingested documents an open job still names (the ingest is not over)",
        )
    )
    reused = ctx.scalar(
        "SELECT (SELECT count(*) FROM km.chunks WHERE chunk_id = ANY(CAST(:c AS uuid[])))"
        " + (SELECT count(*) FROM km.claims WHERE claim_id = ANY(CAST(:f AS text[])))"
        " + (SELECT count(*) FROM km.relations WHERE relation_id = ANY(CAST(:r AS uuid[])))"
        " + (SELECT count(*) FROM km.documents WHERE :rm AND doc_id = ANY(CAST(:d AS uuid[])))",
        {
            "c": list(ctx.snap["chunk_ids"]),
            "f": list(ctx.snap["claim_ids"]),
            "r": list(ctx.snap["relation_ids"]),
            "d": old_docs,
            "rm": ctx.act == "remove",
        },
    )
    out.append(
        count_result(
            "NEWID.3",
            reused,
            0,
            "old document, passage, fact or relation ids in use again",
            scope=len(ctx.snap["chunk_ids"]) + len(ctx.snap["claim_ids"]),
        )
    )
    return out


def check_hold(ctx: Ctx) -> list[Result]:
    """HOLD: a held newer version has contributed nothing: its documents row and its review item, no job, no
    passage, no fact, no page (R-147-74; DK 1.9 r1.4 m-9). That nothing ELSE moved while it is held (the older
    version first of all) is REM's and REMC's read over every row of the store."""
    docs = list(ctx.snap["docs"])
    res = sweep(ctx.conn, ctx.schema, docs, docs, {}, ctx.store_id)
    allowed = {"documents", "review_items", "audit_log"}
    beyond = sum(r.rows for t, r in res.items() if t not in allowed)
    out = [
        count_result(
            "HOLD.1",
            beyond,
            0,
            "rows a held version has beyond its own row, its review item and audit rows",
            scope=len(docs),
        )
    ]
    out.append(
        count_result(
            "HOLD.2", res["documents"].rows, len(docs), "held versions with their documents row"
        )
    )
    items = ctx.scalar(
        "SELECT count(DISTINCT d) FROM unnest(CAST(:d AS text[])) d JOIN km.review_items t"
        " ON CAST(t.kind AS text) = :k AND t.status = 'open' AND position(d IN CAST(t.ref AS text)) > 0",
        {"d": docs, "k": str(ctx.contract.section("hold").get("item_kind", "supersession"))},
    )
    out.append(
        count_result(
            "HOLD.3", items, len(docs), "held versions with an open item telling the admin"
        )
    )
    return out


def check_new_version(ctx: Ctx) -> list[Result]:
    """NEWV: a held newer version that a person released (R-147-70): by a directed replace (the older version is
    this act's removal) or kept beside the older one (nothing removed; the newer row names the older)."""
    held = list(ctx.snap["held_docs"])
    items = list(ctx.snap["held_items"])
    if not held or not items:
        return [
            Result(
                "NEWV.0",
                NOREAD,
                len(items),
                len(held),
                "no held version, or no open item telling the admin, was named at the snapshot",
            )
        ]
    by_person = ctx.scalar(
        "SELECT count(*) FROM km.review_items WHERE item_id = ANY(CAST(:i AS uuid[])) AND status <> 'open'"
        " AND decided_by IS NOT NULL AND decided_by NOT LIKE 'system:%'",
        {"i": items},
    )
    out = [
        count_result(
            "NEWV.1",
            by_person,
            len(items),
            "hold items closed by a person's decision (never by machine)",
            scope=len(items),
        )
    ]
    if ctx.act == "beside":
        link = ctx.scalar(
            "SELECT count(*) FROM km.documents WHERE doc_id = ANY(CAST(:h AS uuid[]))"
            " AND version_kept_of = ANY(CAST(:d AS uuid[]))",
            {"h": held, "d": ctx.docs},
        )
        out.append(
            count_result(
                "NEWV.4",
                link,
                len(held),
                "released versions that name the older version they are kept beside",
                scope=len(held),
            )
        )
        live_old = ctx.scalar(
            "SELECT count(*) FROM km.documents WHERE doc_id = ANY(CAST(:d AS uuid[]))"
            " AND CAST(status AS text) IN ('active', 'degraded')",
            {"d": ctx.docs},
        )
        out.append(
            count_result(
                "NEWV.5",
                live_old,
                len(ctx.docs),
                "older versions that still contribute",
                scope=len(ctx.docs),
            )
        )
    if ctx.phase != "drained":
        return out
    busy = ctx.scalar(
        f"SELECT count(*) FROM km.jobs WHERE doc_id = ANY(CAST(:h AS uuid[])) AND status IN {OPEN_JOB}",
        {"h": held},
    )
    live_new = ctx.scalar(
        "SELECT count(*) FROM km.documents WHERE doc_id = ANY(CAST(:h AS uuid[]))"
        " AND CAST(status AS text) IN ('active', 'degraded')",
        {"h": held},
    )
    out.append(
        Result(
            "NEWV.2",
            NOREAD if busy else (PASS if live_new == len(held) else FAIL),
            live_new,
            len(held),
            "released versions whose ingest is over and that left the hold",
            scope=len(held),
        )
    )
    with_passage = ctx.scalar(
        "SELECT count(*) FROM km.documents d WHERE d.doc_id = ANY(CAST(:h AS uuid[]))"
        " AND EXISTS (SELECT 1 FROM km.chunks c WHERE c.doc_id = d.doc_id)",
        {"h": held},
    )
    out.append(
        count_result(
            "NEWV.3",
            with_passage,
            len(held),
            "released versions that contribute a passage",
            scope=len(held),
        )
    )
    return out


def check_personal(ctx: Ctx) -> list[Result]:
    """PERS: the personal store's own rules: no other store moves; its counters are recomputed (R-147-80)."""
    out: list[Result] = []
    others: Mapping[str, Sequence[Any]] = ctx.snap.get("other_stores", {})
    if not others:
        out.append(
            Result(
                "PERS.1",
                NOREAD,
                0,
                0,
                "no store column in this schema (or no store named): another store's rows are unread",
            )
        )
    moved = 0
    for t, (n0, h0) in sorted(others.items()):
        shape = ctx.schema[t]
        n, h = ctx.conn.execute(
            text(
                f"SELECT count(*), coalesce(md5(string_agg(k, '' ORDER BY k)), '') FROM"
                f" (SELECT md5({pk_expr(shape)}) AS k FROM km.{qident(t)} t WHERE t.store_id <> :s) x"
            ),
            {"s": ctx.store_id},
        ).one()
        moved += int(int(n) != int(n0) or str(h) != str(h0))
    if others:
        out.append(count_result("PERS.1", moved, 0, "tables in which another store's rows moved"))
    if "stores_mirror" in ctx.schema and ctx.store_id is not None:
        off = ctx.scalar(
            "SELECT count(*) FROM km.stores_mirror m WHERE m.store_id = :s AND m.chunk_count <>"
            " (SELECT count(*) FROM km.chunks c WHERE c.store_id = :s AND c.retrievable)",
            {"s": ctx.store_id},
        )
        out.append(
            count_result("PERS.2", off, 0, "the store's passage counter differs from its passages")
        )
    return out


def check_act_rules(ctx: Ctx) -> list[Result]:
    """ACT: one read per machine-act rule of DESIGN-KG 1.9. Every one waits on the lane that owns the act."""
    return [
        Result(cid, WAIT, 0, 0, f"{label} (waits on lanes L3a / L5)") for cid, label in ACT_RULES
    ]


def check_file_group(ctx: Ctx) -> list[Result]:
    sec = ctx.contract.section("files")
    return check_files(
        ctx.files_before,
        act=ctx.act,
        phase=ctx.phase,
        doc_rows=ctx.snap["doc_rows"],
        per_document_subtrees=list(sec.get("per_document_subtrees", [])),
        not_per_document_subtrees=list(sec.get("not_per_document_subtrees", [])),
        record_subtrees=list(sec.get("per_document_by_record", [])),
        record_key=str(sec.get("record_doc_key", "doc_id")),
        watched_source=ctx.leg.watched_source,
        hold_copy=str(ctx.contract.section("hold").get("intake_copy", "kept")),
    )


GROUPS: dict[str, Callable[[Ctx], list[Result]]] = {
    "REG": check_registry,
    "PRE": check_preconditions,
    "FIT": check_fitness,
    "TBL": check_tables,
    "REM": check_remainder,
    "REMC": check_content,
    "AUD": check_audit,
    "FILE": check_file_group,
    "PAGE": check_pages,
    "RET": check_retirement,
    "TEN": check_tensions,
    "REV": check_review,
    "CL": check_clusters,
    "VEC": check_vectors,
    "SRC": check_source_state,
    "NEWID": check_new_ids,
    "HOLD": check_hold,
    "NEWV": check_new_version,
    "PERS": check_personal,
    "ACT": check_act_rules,
}


#: a snapshot that is VOID for this store: it is of another database or format, names a document that was never
#: there, or was overtaken by a later act of another scope. No other read is made against it (each would compare the
#: store with rows the snapshot has no right to expect), so the verdict is NO READING, never a FAIL sent to a builder.
VOIDING = frozenset({"PRE.1", "PRE.7", "PRE.9"})


def run_checks(ctx: Ctx) -> list[Result]:
    """Every read the leg owes, in group order. An unknown group is refused: a leg never silently reads less. A void
    snapshot (:data:`VOIDING`) stops the reads after PRE."""
    for g in ctx.leg.groups:
        if g not in GROUPS:
            raise ValueError(f"leg {ctx.leg.name}: unknown group {g!r}")
    pre = check_preconditions(ctx) if "PRE" in ctx.leg.groups else []
    if any(r.check in VOIDING and r.status == NOREAD for r in pre):
        return pre
    out: list[Result] = []
    for g in ctx.leg.groups:
        out.extend(pre if g == "PRE" else GROUPS[g](ctx))
    return out
