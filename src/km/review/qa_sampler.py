"""Stratified QA sampler (session-39 Package 4 §9.2, amended by §14 AM-1).

Interface authority: ``docs/plans/session-39/qa-gate-interface.md``.

ONE draw serves three consumers, because a second sampler would mean a second definition
of "already sampled" and the without-replacement guarantee would quietly stop holding:

* **Package 4** — stratified arms over its own ``system:llm-adjudication%`` closes, with
  the claim-carrying merges OVERSAMPLED (MF-6: a uniform draw sees 2-3 a week of the one
  error class that costs anything).
* **Package 2c** — ``draw(conn, kinds=['page_diff'], actors=['system:page_diff_autoclose'],
  n=50, window_days=7)``, pinned verbatim in its plan §4.6.
* **Package 3** — an arm carrying its OWN ``draw_fn``, because its population is the
  ``entity_merge_unfiled`` ledger, not ``review_items`` at all (plan §6.3, AM-1(a)).

**Determinism.** Every draw is ``ORDER BY md5(item_id::text || seed)`` — uniform,
index-assisted, and reproducible from the recorded seed. A QA week that cannot be
reproduced cannot be audited.

**Without replacement means DRAWN or VERDICTED** (session-46 W2 §3.2). A draw that hands
the owner a manifest and a sitting the owner has not finished both leave items that are
spoken for and carry no verdict yet; re-drawing them would double-count them in the rule-1c
pool. Both screens are served by partial indexes (0033, 0034).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from km.review.qa_gate import DRAWN_AUDIT_ACTION, QA_VERDICT_AUDIT_ACTION

#: The default population: items THIS plane machine-closed (plan §9.2 / §5.5 AD-3 —
#: residue keep-split closes are re-drawable, so ``system:%``-closed rows are IN, not just
#: open ones). Human closes and v1's ``dev-llm-adjudication`` closes are deliberately out:
#: a QA arm exists to check the CURRENT plane against a human, not to re-litigate history.
DEFAULT_POPULATION_SQL = """
SELECT ri.item_id, ri.kind::text AS kind, ri.ref, ri.decided_by, ri.decided_at
  FROM km.review_items ri
 WHERE ri.decided_by LIKE 'system:llm-adjudication%'
"""

#: How a ``draw_fn`` arm is called: ``(conn, n, seed) -> [item_id, ...]``.
DrawFn = Callable[[Any, int, str], Sequence[Any]]


@dataclass(frozen=True)
class Arm:
    """One stratum of a weekly draw.

    ``predicate_sql`` is a boolean SQL fragment over the population's columns
    (``item_id``, ``kind``, ``ref``, ``decided_by``, ``decided_at``).

    ``oversample_sql`` is the plan's "oversample flag", made explicit: a bare flag cannot
    say WHICH rows to take first, and the whole point of MF-6 is that one named class —
    claim-carrying merges — must be drawn exhaustively before anything else in its arm.

    ``draw_fn`` replaces the SQL population entirely for arms whose candidates do not live
    in ``review_items`` yet (Package 3 files them as part of drawing). Mutually exclusive
    with the SQL fields — an arm that is both is a bug, not a fallback.
    """

    name: str
    n: int
    predicate_sql: str | None = None
    oversample_sql: str | None = None
    draw_fn: DrawFn | None = None

    def __post_init__(self) -> None:
        if self.draw_fn is not None and (self.predicate_sql or self.oversample_sql):
            raise ValueError(
                f"arm {self.name!r}: draw_fn and predicate_sql/oversample_sql are mutually "
                "exclusive — a callable arm owns its whole population"
            )
        if self.n < 0:
            raise ValueError(f"arm {self.name!r}: n must be >= 0")


@dataclass(frozen=True)
class SampleItem:
    item_id: Any
    arm: str
    kind: str = ""
    #: ``ref.producer`` — Package 3's trip-wire keys on ``'unfiled_sampler'`` (AM-1(b)).
    producer: str = ""


@dataclass
class Sample:
    """The week's draw.

    Iterating/indexing/len() yield ITEM_IDS, so Package 2c's pinned
    ``draw(...) -> list[item_id]`` usage works verbatim while Packages 3 and 4 get the arm
    bookkeeping off the same object.
    """

    seed: str
    items: list[SampleItem] = field(default_factory=list)
    by_arm: dict[str, int] = field(default_factory=dict)
    #: arm -> how many items it asked for and could NOT get. A silently short arm is an
    #: unpowered QA week, and the darken rule's operating characteristics assume the n.
    shortfalls: dict[str, int] = field(default_factory=dict)
    #: Where the sitting manifest for this draw was written (session-46 W2 §3.3), or ``""``
    #: for a draw that wrote no file (every legacy caller, and a campaign draw that found
    #: nothing). A field rather than a second return value so no existing consumer changes.
    manifest_path: str = ""

    def __iter__(self) -> Iterator[Any]:
        return (i.item_id for i in self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __getitem__(self, idx: int) -> Any:
        return self.items[idx].item_id

    def item_ids(self) -> list[Any]:
        return [i.item_id for i in self.items]


def default_seed(when: dt.date | None = None) -> str:
    """ISO-week seed, matching the standing campaign_id spelling (plan §14 AD-E)."""
    d = when or dt.date.today()
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def _population_sql(kinds: Sequence[str] | None, actors: Sequence[str] | None) -> tuple[str, dict]:
    if not kinds and not actors:
        return DEFAULT_POPULATION_SQL, {}
    params: dict[str, Any] = {}
    where = ["TRUE"]
    if kinds:
        where.append("ri.kind::text = ANY(:pop_kinds)")
        params["pop_kinds"] = list(kinds)
    if actors:
        where.append("ri.decided_by = ANY(:pop_actors)")
        params["pop_actors"] = list(actors)
    sql = (
        "SELECT ri.item_id, ri.kind::text AS kind, ri.ref, ri.decided_by, ri.decided_at"
        f" FROM km.review_items ri WHERE {' AND '.join(where)}"
    )
    return sql, params


def draw(
    conn,
    *,
    arms: Sequence[Arm] | None = None,
    population_sql: str | None = None,
    population_params: dict[str, Any] | None = None,
    kinds: Sequence[str] | None = None,
    actors: Sequence[str] | None = None,
    n: int | None = None,
    window_days: int | None = None,
    week_seed: str | None = None,
    seed: str | None = None,
    exclude_already_qad: bool = True,
) -> Sample:
    """Draw one QA sample. Read-only unless an arm's ``draw_fn`` writes (Package 3's does).

    Simple mode (Package 2c): pass ``kinds``/``actors``/``n``/``window_days`` and no arms —
    one implicit arm over that population. Arm mode (Packages 3/4): pass ``arms``.

    ``population_params`` binds a caller-supplied ``population_sql``'s parameters. It exists
    so a population can be scoped by a value that must NOT be interpolated into SQL — W2's
    1c draw scopes to one campaign's actor, derived from a caller-supplied ``campaign_id``.
    """
    resolved_seed = week_seed or seed or default_seed()
    if arms is None:
        arms = [Arm(name="default", n=n if n is not None else 50)]

    pop_sql, pop_params = (
        (population_sql, dict(population_params or {}))
        if population_sql
        else _population_sql(kinds, actors)
    )

    sample = Sample(seed=resolved_seed)
    taken: set[str] = set()
    for arm in arms:
        if arm.draw_fn is not None:
            got = [
                SampleItem(item_id=i, arm=arm.name, producer="")
                for i in arm.draw_fn(conn, arm.n, resolved_seed)
            ]
            got = _fill_producers(conn, got)
        else:
            got = _draw_sql_arm(
                conn,
                arm,
                pop_sql=pop_sql,
                pop_params=pop_params,
                seed=resolved_seed,
                window_days=window_days,
                exclude_already_qad=exclude_already_qad,
                exclude_ids=taken,
            )
        taken.update(str(i.item_id) for i in got)
        sample.items.extend(got)
        sample.by_arm[arm.name] = len(got)
        if len(got) < arm.n:
            sample.shortfalls[arm.name] = arm.n - len(got)
    return sample


def _fill_producers(conn, items: list[SampleItem]) -> list[SampleItem]:
    """Read ``ref.producer``/kind back for items a ``draw_fn`` just filed."""
    if not items:
        return items
    rows = {
        str(r["item_id"]): r
        for r in conn.execute(
            text(
                "SELECT item_id, kind::text AS kind, ref FROM km.review_items"
                " WHERE item_id = ANY(:ids)"
            ),
            {"ids": [uuid.UUID(str(i.item_id)) for i in items]},
        ).mappings()
    }
    out: list[SampleItem] = []
    for i in items:
        r = rows.get(str(i.item_id))
        ref = (r["ref"] or {}) if r else {}
        out.append(
            SampleItem(
                item_id=i.item_id,
                arm=i.arm,
                kind=(r["kind"] if r else ""),
                producer=ref.get("producer") or "",
            )
        )
    return out


def _draw_sql_arm(
    conn,
    arm: Arm,
    *,
    pop_sql: str,
    pop_params: dict,
    seed: str,
    window_days: int | None,
    exclude_already_qad: bool,
    exclude_ids: set[str],
) -> list[SampleItem]:
    where = ["TRUE"]
    params: dict[str, Any] = {**pop_params, "seed": seed, "lim": arm.n}
    if arm.predicate_sql:
        where.append(f"({arm.predicate_sql})")
    if window_days is not None:
        where.append("pop.decided_at >= now() - make_interval(days => :win)")
        params["win"] = window_days
    if exclude_already_qad:
        # TWO separate NOT EXISTS clauses, each on a LITERAL action, each served by its own
        # partial index (0033's verdict index, 0034's drawn index). Deliberately not
        # `action = ANY(...)`: that cannot use either partial index. Deliberately literals
        # and not bound parameters: a bound parameter matches a partial-index predicate only
        # under a custom plan, and after five executions Postgres may switch to a generic
        # plan and seq-scan a 263 MB audit_log on every draw. Both strings are module
        # constants, never caller input.
        #
        # DRAWN as well as VERDICTED (session-46 W2 §3.2): a draw now writes a manifest the
        # owner sits with later, so a drawn-but-unsat item is spoken for. Re-drawing it
        # would show the owner the same pair twice and double-count it in the 1c pool.
        where.append(
            "NOT EXISTS (SELECT 1 FROM km.audit_log al WHERE al.action ="
            f" '{QA_VERDICT_AUDIT_ACTION}' AND al.ref->>'item_id' = pop.item_id::text)"
        )
        where.append(
            "NOT EXISTS (SELECT 1 FROM km.audit_log ad WHERE ad.action ="
            f" '{DRAWN_AUDIT_ACTION}' AND ad.ref->>'item_id' = pop.item_id::text)"
        )
    if exclude_ids:
        where.append("pop.item_id <> ALL(:already)")
        params["already"] = [uuid.UUID(i) for i in exclude_ids]

    order = "md5(pop.item_id::text || :seed)"
    if arm.oversample_sql:
        order = f"(CASE WHEN ({arm.oversample_sql}) THEN 0 ELSE 1 END), {order}"

    sql = (
        f"WITH pop AS ({pop_sql})"
        f" SELECT pop.item_id, pop.kind, pop.ref FROM pop"
        f" WHERE {' AND '.join(where)} ORDER BY {order} LIMIT :lim"
    )
    rows = conn.execute(text(sql), params).mappings().all()
    return [
        SampleItem(
            item_id=r["item_id"],
            arm=arm.name,
            kind=r["kind"],
            producer=(r["ref"] or {}).get("producer") or "",
        )
        for r in rows
    ]
