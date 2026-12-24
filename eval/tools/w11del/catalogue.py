"""The card's CHECKS LIST: every check id with what it reads and the line it tests.

Three kinds of id: FIXED (listed here), GENERATED PER TABLE (``TBL.<table>``, ``TBL.<table>.scrub``,
``TBL.<table>.current``, ``REM.<table>``: one per table of the live schema, from the catalogue and the card's table
expectations) and GENERATED PER EXPOSURE (``FIT.<name>``: one per exposure a leg requires). ``w11del list-checks``
prints the list for a schema file; tests/unit/w11del_tools pins that no check prints an id this file does not know.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from w11del.expect import Expectations
from w11del.snapshot import REM_TABLES

#: id -> (what a FAIL means, the lines it tests)
FIXED: dict[str, tuple[str, str]] = {
    "REG.1": (
        "a table of the store the card does not list (NO READING; read as GO meanwhile)",
        "r0 I-1; r1 P-2",
    ),
    "REG.2": (
        "a table with no registered rule, or one that is not merged (PENDING)",
        "r1 P-2; r0 I-1",
    ),
    "REG.3": ("a registered class that differs from the ruled one", "r1 P-2; R-147-71 .. -73"),
    "REG.4": ("a table whose card row is a stub (WAITING)", "CONTRACT-K3 2.1"),
    "PRE.1": (
        "snapshot and run differ in database, act, policy or snapshot format (NO READING)",
        "EVAL.02",
    ),
    "PRE.2": (
        "jobs still queued, running or blocked at a drained read (NO READING)",
        "W-r1 5 READS",
    ),
    "PRE.3": ("a document was ingested between snapshot and read (NO READING)", "ING.21"),
    "PRE.4": ("the store was already dangling at the snapshot (NO READING)", "W-r1 5 leg A"),
    "PRE.5": (
        "fact counts or clusters of the act's things were already off at the snapshot (NO READING)",
        "W-r1 A3.2, A3.3",
    ),
    "PRE.6": ("a contract value the leg reads is still a stub (WAITING)", "CONTRACT-K3; card 1.4"),
    "PRE.7": ("a document id of the snapshot was not in the store (NO READING)", "EVAL.04"),
    "PRE.9": (
        "a removal of another scope ran after the snapshot: the snapshot is void (NO READING)",
        "card L-11; EVAL.02",
    ),
    "PRE.8": (
        "the page floor's lever was not readable at the snapshot (NO READING)",
        "R-147-77; DK 1.6",
    ),
    "AUD.1": (
        "an audit row of before the act is gone or changed (login rows are not read)",
        "R-147-72; r0 D-05",
    ),
    "AUD.2": ("a removed document without exactly one removal audit row", "W-r1 A45.3"),
    "AUD.3": (
        "a value in the act's OWN audit rows (its documents' removal and file-step rows, a retirement of a"
        " judged thing) that is not an id, a count or a word of the closed vocabulary",
        "W-r1 A45.3; r1 P-5; AL-2.8",
    ),
    "AUD.4": ("a removal audit row without the file hash", "W-r1 A45.3"),
    "AUD.5": (
        "a removal audit row with no actor, or with counts that are not the snapshot's",
        "W-r1 A45.3",
    ),
    "FILE.0": ("no file snapshot was taken (NO READING)", "EVAL.02"),
    "FILE.1": (
        "a source original gone or changed (the recorded originals by their bytes)",
        "R-147-72; r0 D-03",
    ),
    "FILE.2": ("the system's intake copy of a removed document still on disk", "R-147-73; r0 D-03"),
    "FILE.3": ("a derived entry of a removed document still on disk", "R-147-73; r0 D-03, D-14"),
    "FILE.4": ("the intake copy of ANOTHER document gone or changed", "r0 DEL-1 Tests"),
    "FILE.5": ("a derived entry of ANOTHER document gone or resized", "r0 DEL-1 Tests"),
    "FILE.6": (
        "a derived subtree the card does not class (NO READING)",
        "r0 DEL-1 (the tree census)",
    ),
    "FILE.7": (
        "a capture whose record names a removed document still on disk",
        "R-147-73; D-2133 REM-3; D-2167 (2)",
    ),
    "FILE.8": ("a capture of ANOTHER document gone or changed", "D-2167 (2); r0 DEL-1 Tests"),
    "FILE.9": ("a file added under a source root (a watched root: counted)", "R-147-72"),
    "PAGE.1": (
        "a published page cites a row that is not there (the dangling key)",
        "INV.01; W-r1 A3.7; AL-6.2",
    ),
    "PAGE.2": (
        "a touched page still published on the revision that cited removed rows",
        "AL-6.2; W-r1 A3.8",
    ),
    "PAGE.3": ("a published page of a judged thing below the fact floor", "R-147-77; AL-6.1"),
    "PAGE.4": ("a withdrawn page still in the page vector arm", "W-r1 A2.3; R-147-77; AL-7.3"),
    "PAGE.5": (
        "a touched published page fails the product's citation lint on a fresh pool",
        "W-r1 A3.7 LIMIT (F8)",
    ),
    "RET.0": (
        "retirement cannot be read (WAITING: no column; NO READING: a re-ingest not drained)",
        "MG-1; W-r1 A3.4",
    ),
    "RET.1": (
        "an unevidenced thing is not stored-and-retired (personal: still stored)",
        "R-147-79; AL-2.2",
    ),
    "RET.2": (
        "a thing retired that holds evidence or is kept by a pointer",
        "INV.04; W-r1 A3.4; AL-2.2",
    ),
    "RET.3": (
        "a retired thing's vector or identifiers are still stored (WAITING without the column)",
        "AL-2.8; W-r1 A2.3",
    ),
    "RET.4": ("a retired thing's page is still published", "AL-2.8; W-r1 A38.5"),
    "RET.5": ("a fact or relation still reaches a retired thing", "AL-2.2; AL-2.5"),
    "RET.6": (
        "the SCAN route lists a retired thing it could list at the snapshot (NO READING unless it first lists a"
        " kept one)",
        "R-147-79; DK 1.2; AL-2.4",
    ),
    "RET.7": (
        "an alias row of a retired thing is still stored",
        "CONTRACT-K3 K3_RULES entities.standing; DK 1.2",
    ),
    "RET.8": (
        "a retired thing without its ledger row and before-image (not reversible)",
        "R-147-79; K3_RULES admission_ledger",
    ),
    "TEN.1": (
        "a tension with a removed pole not flagged, or retracted with the conflict acts off",
        "INV.03; R-147-82; AL-5.1",
    ),
    "TEN.2": (
        "a tension a person touched differs from its snapshot row beyond the flag",
        "INV.03; R-147-82; DK 1.9",
    ),
    "REV.1": ("an open review item names a removed row or a retired thing", "W-r1 A3.10"),
    "REV.2": ("such an item closed by anything but the machine status", "W-r1 A3.10"),
    "REV.3": (
        "a kept fact whose human pointer named a removed fact has no item filed for a person",
        "W-r1 A3.6; DK 1.9 M-4",
    ),
    "CL.1": ("a touched cluster left empty, miscounted or led by a missing fact", "W-r1 A3.2"),
    "CL.2": ("a thing's stored fact count differs from its live facts", "W-r1 A3.3"),
    "VEC.1": (
        "a nearest-neighbour read of an old passage's vector returns an old passage",
        "W-r1 A2.2",
    ),
    "SRC.1": (
        "a removed passage is not shown as 'source removed' by the passage route (WAITING without a route read)",
        "R-147-72; r0 D-04",
    ),
    "SRC.2": (
        "an old page version is not counted 'source removed' by the revision list",
        "R-147-73; r0 D-04",
    ),
    "SRC.3": (
        "a conversation source that names a removed fact row: no route on main shows it (WAITING)",
        "R-147-72",
    ),
    "NEWID.0": ("(not owed at this phase)", "-"),
    "NEWID.1": (
        "a file stored again as more than one document (a rerun: its row not kept)",
        "R-147-71; W-r1 A1.1",
    ),
    "NEWID.2": ("an open job still names a re-ingested document (NO READING)", "EVAL.02"),
    "NEWID.3": (
        "an old document, passage, fact or relation id is in use again",
        "R-147-71; DK 1.9; r0 I-10",
    ),
    "HOLD.1": (
        "a held version has a row beyond its own row, its item and audit rows",
        "R-147-74; DK 1.9 r1.4 m-9",
    ),
    "HOLD.2": ("a held version has no documents row", "R-147-74"),
    "HOLD.3": ("a held version with no open item telling the admin", "R-147-74; r0 DEL-5"),
    "NEWV.0": ("no held version was named at the snapshot (NO READING)", "EVAL.02"),
    "NEWV.1": ("a hold item not closed by a person's decision", "R-147-70; R-147-74"),
    "NEWV.2": (
        "a released version that has not left the hold (NO READING while its ingest runs)",
        "R-147-70",
    ),
    "NEWV.3": ("a released version that contributes no passage", "R-147-70"),
    "NEWV.4": ("a version kept beside the older one that does not name it", "R-147-70; MG-8"),
    "NEWV.5": ("an older version that no longer contributes after keep-beside", "R-147-70"),
    "PERS.1": (
        "another store's rows moved (NO READING on a schema with no store column)",
        "R-147-80; DK 1.9 ENFORCEMENT",
    ),
    "PERS.2": ("the store's passage counter differs from its passages", "pus delete step 9"),
}
ACT_IDS = (
    "ACT.join",
    "ACT.merge",
    "ACT.version_bind",
    "ACT.page_standing",
    "ACT.tension",
    "ACT.shown",
    "ACT.supersede",
    "ACT.property_link",
    "ACT.hide",
    "ACT.distinct",
)


def known(check: str) -> bool:
    """Whether a printed check id is one the card lists."""
    if check in FIXED or check in ACT_IDS:
        return True
    return check.startswith(("TBL.", "REM.", "REMC.", "FIT."))


def generated(tables: Iterable[str], exp: Expectations, policy: str) -> list[tuple[str, str, str]]:
    """(check id, class, pin) for every per-table check the card generates for these tables under one policy."""
    out: list[tuple[str, str, str]] = []
    for t in sorted(tables):
        row = exp.get(t)
        cls = row.cls(policy)
        if cls == "ABSENT":
            continue
        pin = row.pin or ("card default" if exp.listed(t) else "UNLISTED: default-deny")
        if cls not in ("OLD-ONLY", "KEEP-MUT"):
            out.append((f"TBL.{t}", cls, pin))
        if cls == "RECORD" and row.scrub:
            out.append((f"TBL.{t}.scrub", cls, pin))
        if cls in ("KEEP-OLD", "OLD-ONLY"):
            out.append((f"TBL.{t}.current", cls, pin))
        if t in REM_TABLES[policy]:
            out.append((f"REM.{t}", cls, "nothing else went"))
            out.append((f"REMC.{t}", cls, "nothing else moved but what its rule may move"))
    return out


def render_list(tables_by_policy: Mapping[str, Iterable[str]], exp: Expectations) -> str:
    lines = [
        "# OI-1148 card: THE CHECKS LIST (w11del list-checks). Generated; do not edit by hand."
    ]
    for cid, (what, cites) in sorted(FIXED.items()):
        lines.append(f"CHECKDEF {cid} fixed :: FAIL = {what} :: tests {cites}")
    for cid in ACT_IDS:
        lines.append(
            f"CHECKDEF {cid} pending :: one read per machine-act rule :: tests DK 1.9 (waits on lanes L3a / L5)"
        )
    n = len(FIXED) + len(ACT_IDS)
    for policy, tables in sorted(tables_by_policy.items()):
        rows = generated(tables, exp, policy)
        for cid, cls, pin in rows:
            lines.append(f"CHECKDEF {cid} generated policy={policy} class={cls} :: pin {pin}")
        lines.append(f"CHECKLIST-COUNT policy={policy} generated={len(rows)}")
        n += len(rows)
    lines.append(
        f"CHECKLIST-COUNT fixed={len(FIXED)} pending_act_rules={len(ACT_IDS)} total_ids={n}"
    )
    return "\n".join(lines) + "\n"


def census(
    tables_by_policy: Mapping[str, Iterable[str]], exp: Expectations
) -> dict[str, list[str]]:
    """The card against the schema files: what the card must gain before it can read a store of that schema.

    unlisted        a table with no card row (read as GO meanwhile: REG.1 is NO READING)
    pending_live    a table that exists while its card row is still a stub (REG.4 WAITING)
    absent_present  a table the card classes ABSENT for a policy whose schema holds it
    """
    out: dict[str, list[str]] = {"unlisted": [], "pending_live": [], "absent_present": []}
    for policy, tables in sorted(tables_by_policy.items()):
        for t in sorted(tables):
            if not exp.listed(t):
                out["unlisted"].append(f"{policy}:{t}")
            elif exp.get(t).pending:
                out["pending_live"].append(f"{policy}:{t}")
            elif exp.get(t).cls(policy) == "ABSENT":
                out["absent_present"].append(f"{policy}:{t}")
    return out
