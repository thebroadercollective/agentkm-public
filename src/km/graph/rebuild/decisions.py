"""THE DECISION LOG: ITS EXPORT FROM A RECORDED REBUILD AND ITS IMPORT INTO A COPY AS CACHE ROWS (DESIGN-KG r1.6 1.11
steps (3) and (4); MG-10; the review's MAJOR-1: the embed-derived inputs travel with it).

WHAT TRAVELS (the graph's model- and index-made content that a replay must find as a HIT):
  log             the recorded run's replayed rows of km.graph_replay_log (vectors, guard outcomes, G-VEC lists; never its
                  mint rows: the copy's own run writes its address map)
  decisions       km.link_decisions rows THE CACHE READS (km.graph.link.ledger.cached: no veto, evidence not lost, a
                  merge not taken apart by a person) of the MACHINE: a 'person' row never travels, either way
                  (CONTRACT-K3 3.6). Imported with ``imported_from = 'replay:<run>:<decision id>'``, no candidate and the
                  nil id for both sides (the copy's rows are other rows: the cache reads name keys, cell and evidence)
  property_map    the mapper's rows (lane L4's table; a labelled wording is an input, not a decision: it stays home)
Not carried, because no replay reads them as a cache today: the admission residue's verdicts (lane L2's arm) and the
conflict verifier's (lane L5): a stage that would ask the model for them in a replay is a MISS at the client seam
(km.graph.rebuild.jobs), so their absence stops the switch visibly. Each owner's cache read is a fragment.

THE BUNDLE is a directory UNDER A local-only/ PATH (LANE.09: text-bearing), files 0600 in a 0700 directory:
manifest.json (counts and digests only, and the recorded run's machine CLOSER), log.jsonl, decisions.jsonl,
property_map.jsonl. The manifest's digest of each file is checked when it is imported, and the rows AS STORED in the copy
are checked against it again before a replay starts (:func:`verify_import`): a row altered anywhere between C-G and the
replay STOPS the run (the two plants of T-0f).

THE CLOSER (OI-1312; D-3271, D-3272; INV.03): the ``decided_by`` a rebuild stamps on the review items it machine-closes is
a MACHINE's name (``system:...``), never the run's initiator: a 'controller' or 'rehearsal' there reads as a PERSON's
decision to every ``'system:%'`` screen (the invariant-3 monitor, the identity record's person counts). A record run's
closer is its actor when that is a ``system:`` name (C-GF: 'system:stage-s-first'), else :data:`ITEMS_CLOSER_DEFAULT`
(:func:`items_closer`); the export records it in the manifest (``closer``, :func:`recorded_closer`) and a replay stamps
THAT, whoever starts it; a bundle without one (exported before this) stamps :data:`ITEMS_CLOSER_DEFAULT`. The initiator
stays on the audit rows (their ``actor``)."""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, Final

from sqlalchemy import Connection, text

from km.claims.adjudication.actors import CAMPAIGN_ACTOR_PREFIX
from km.common.db import on_corpus_plane
from km.common.jsonl import jsonl_lines
from km.graph.errors import ContractViolation
from km.graph.link.ledger import COMMITTED_SQL, PERSON_ACT_SQL
from km.graph.rebuild.log import log_rows, row_line

__all__ = [
    "FORMAT",
    "IMPORTED_PREFIX",
    "ITEMS_CLOSER_DEFAULT",
    "MACHINE_STAMP_PREFIX",
    "RESERVED_STAMP_PREFIXES",
    "export_bundle",
    "is_machine_stamp",
    "items_closer",
    "manifest_closer",
    "recorded_closer",
    "import_bundle",
    "verify_import",
]

FORMAT: Final = 1
IMPORTED_PREFIX: Final = "replay:"
NIL: Final = uuid.UUID(int=0)
_FILES: Final = ("log", "decisions", "property_map")
#: The one prefix the invariant-3 monitor (km.common.degradations.probes.review_auto_closures) and every 'person' screen
#: read as a machine on ``review_items.decided_by``.
MACHINE_STAMP_PREFIX: Final = "system:"
#: The documented stamp of a rebuild's machine close when no machine name is given or recorded (OI-1312): a record run a
#: person or a role starts, or a replay of a bundle exported before the closer travelled with it.
ITEMS_CLOSER_DEFAULT: Final = "system:graph-rebuild"
#: Machine namespaces another plane OWNS and that no rebuild stamp may take (REVIEW M2, D-3282): the campaign plane's
#: 'system:llm-adjudication:<campaign>' (its revert reopens by decided_by alone; its QA screens read
#: LIKE 'system:llm-adjudication%', hence the prefix without its colon).
RESERVED_STAMP_PREFIXES: Final = (CAMPAIGN_ACTOR_PREFIX.rstrip(":"),)
#: The audit action of the rebuild's rows (km.graph.rebuild.driver.AUDIT_ACTION; the literal this module writes).
_AUDIT_ACTION: Final = "graph.replay"

_DECISIONS_SQL = text(
    "SELECT d.decision_id, d.language_a, d.name_key_a, d.language_b, d.name_key_b, d.cell, d.generators, d.evidence,"
    " d.evidence_chunk_ids, d.evidence_hash, d.verdict, d.replicates, d.config_sha, d.scoring_sha, d.engine_root, d.mode"
    " FROM km.link_decisions d WHERE d.veto IS NULL AND d.evidence_lost_at IS NULL AND d.mode <> 'person'"
    f" AND {COMMITTED_SQL.format('d.')}"
    " AND NOT EXISTS (SELECT 1 FROM km.audit_log WHERE id = d.reverted_audit_id AND "
    + PERSON_ACT_SQL
    + ") ORDER BY d.decision_id"
)
_MAP_COLUMNS: Final = (
    "store_id",
    "language",
    "norm_surface",
    "value_type",
    "category_id",
    "canonical_property",
    "method",
    "outcome",
    "confidence",
    "version",
)


def _label() -> str:
    from km.graph.properties.wordmap import LABEL

    return LABEL


def _decision_line(r: Mapping[Any, Any], decision_id: int) -> str:
    return row_line(
        {
            "decision_id": decision_id,
            "language_a": r["language_a"],
            "name_key_a": r["name_key_a"],
            "language_b": r["language_b"],
            "name_key_b": r["name_key_b"],
            "cell": r["cell"],
            "generators": list(r["generators"] or []),
            "evidence": r["evidence"],
            "evidence_chunk_ids": [str(c) for c in r["evidence_chunk_ids"] or []],
            "evidence_hash": r["evidence_hash"],
            "verdict": r["verdict"],
            "replicates": r["replicates"],
            "config_sha": r["config_sha"],
            "scoring_sha": r["scoring_sha"],
            "engine_root": r["engine_root"],
            "mode": r["mode"],
        }
    )


def _decision_lines(conn: Connection, *, imported: str | None) -> Iterator[str]:
    """The exported rows of this store (``imported`` None), or the rows imported under one run's prefix, as the export
    wrote them (the source's decision id read back from ``imported_from``)."""
    if imported is None:
        for r in conn.execute(_DECISIONS_SQL).mappings():
            yield _decision_line(r, int(r["decision_id"]))
        return
    for r in conn.execute(
        text(
            "SELECT d.*, split_part(d.imported_from, ':', 3) AS source_id FROM km.link_decisions d"
            " WHERE d.imported_from LIKE :p ORDER BY CAST(split_part(d.imported_from, ':', 3) AS bigint)"
        ),
        {"p": imported},
    ).mappings():
        yield _decision_line(r, int(r["source_id"]))


def _map_line(r: Mapping[Any, Any]) -> str:
    return row_line({k: r[k] for k in _MAP_COLUMNS})


def _map_lines(
    conn: Connection, keys: Iterable[tuple[str, str, str, str]] | None = None
) -> Iterator[str]:
    cols = ", ".join(_MAP_COLUMNS)
    if keys is None:
        rows = conn.execute(
            text(
                f"SELECT {cols} FROM km.property_map WHERE method <> :l"
                " ORDER BY store_id, language, norm_surface, value_type"
            ),
            {"l": _label()},
        ).mappings()
        for r in rows:
            yield _map_line(r)
        return
    for k in sorted(keys):
        r = (
            conn.execute(
                text(
                    f"SELECT {cols} FROM km.property_map WHERE store_id = :s AND language = :l"
                    " AND norm_surface = :n AND value_type = :v"
                ),
                {"s": k[0], "l": k[1], "n": k[2], "v": k[3]},
            )
            .mappings()
            .first()
        )
        if r is not None:
            yield _map_line(r)


def _digest(lines: Iterable[str]) -> tuple[int, str]:
    h = hashlib.sha256()
    n = 0
    for line in lines:
        h.update(line.encode("utf-8"))
        h.update(b"\n")
        n += 1
    return n, h.hexdigest()


def _local_only(path: Path) -> Path:
    path = path.resolve()
    if "local-only" not in path.parts:
        raise ContractViolation(
            "the decision log is text-bearing: its bundle lives under a local-only/ path (LANE.09)"
        )
    return path


#: The bundle is the CORPUS store's text: a process on the personal plane never writes it (a text sink).
_PERSONAL_REFUSAL: Final = (
    "the decision log is the corpus store's: never written on the personal plane"
)


def _write(path: Path, lines: Iterable[str]) -> tuple[int, str]:
    if not on_corpus_plane():
        raise ContractViolation(_PERSONAL_REFUSAL)
    h = hashlib.sha256()
    n = 0
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for line in lines:
            f.write(line + "\n")
            h.update(line.encode("utf-8"))
            h.update(b"\n")
            n += 1
    return n, h.hexdigest()


def is_machine_stamp(stamp: object) -> bool:
    """True when ``stamp`` may stand in ``review_items.decided_by`` for a machine close: a printable ``system:`` name of at
    most 200 characters with something after the prefix (the monitor's own predicate, ``LIKE 'system:%'``), outside the
    namespaces another plane owns (:data:`RESERVED_STAMP_PREFIXES`: a campaign's identity is never a rebuild's)."""
    return (
        isinstance(stamp, str)
        and stamp.startswith(MACHINE_STAMP_PREFIX)
        and len(stamp) > len(MACHINE_STAMP_PREFIX)
        and len(stamp) <= 200
        and stamp.isprintable()
        and not stamp.startswith(RESERVED_STAMP_PREFIXES)
    )


def items_closer(actor: str) -> str:
    """A RECORD run's closer: its actor when that is a machine's name (the original build path, unchanged: C-GF's
    'system:stage-s-first'), else :data:`ITEMS_CLOSER_DEFAULT` (a person or a role never stamps a machine close)."""
    return actor if is_machine_stamp(actor) else ITEMS_CLOSER_DEFAULT


def recorded_closer(conn: Connection, run_id: str) -> str | None:
    """The machine stamp the recorded run ``run_id`` closes its items with, read from its own audit rows: its items.closed
    row's ``decided_by`` (or, on a row written before OI-1312, that row's actor), else its start row's ``closer`` (or that
    row's actor): the first that is a machine's name, else None (a run a person started before the fix: its replay stamps
    the default). Reads only."""
    rows = conn.execute(
        text(
            "SELECT actor, ref FROM km.audit_log WHERE action = :x AND ref ->> 'run_id' = :r"
            " AND ref ->> 'act' IN ('items.closed', 'start')"
            " ORDER BY (ref ->> 'act') = 'items.closed' DESC, id"
        ),
        {"x": _AUDIT_ACTION, "r": run_id},
    ).all()
    for row in rows:
        ref = row.ref or {}
        key = "decided_by" if ref.get("act") == "items.closed" else "closer"
        for stamp in (ref.get(key), row.actor):
            if is_machine_stamp(stamp):
                return str(stamp)
    return None


def manifest_closer(manifest: Mapping[str, Any]) -> tuple[str, str]:
    """A REPLAY's closer and where it came from: the bundle's recorded ``closer`` ('manifest') when it is a machine's
    name, else :data:`ITEMS_CLOSER_DEFAULT` ('default'). Never the replay's initiator."""
    got = manifest.get("closer")
    if is_machine_stamp(got):
        return str(got), "manifest"
    return ITEMS_CLOSER_DEFAULT, "default"


def export_bundle(
    conn: Connection, run_id: str, out_dir: Path, *, extra: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Write ``run_id``'s decision log as a bundle into the NEW directory ``out_dir`` (under local-only/). Returns the
    manifest (counts and digests, and the run's machine ``closer`` when its rows name one: :func:`recorded_closer`).
    Reads only."""
    if not on_corpus_plane():
        raise ContractViolation(_PERSONAL_REFUSAL)
    if extra and "closer" in extra:
        raise ContractViolation(
            "export: the manifest's 'closer' is reserved: the export reads it from the run's own rows"
        )
    out = _local_only(Path(out_dir))
    if out.exists():
        raise ContractViolation("the bundle directory exists already: a bundle is written once")
    out.mkdir(mode=0o700, parents=True)
    manifest: dict[str, Any] = {"format": FORMAT, "source_run": run_id, **(extra or {})}
    closer = recorded_closer(conn, run_id)
    if closer is not None:
        manifest["closer"] = closer
    n, d = _write(out / "log.jsonl", (row_line(r) for r in log_rows(conn, run_id)))
    manifest["log"] = {"rows": n, "sha256": d}
    n, d = _write(out / "decisions.jsonl", _decision_lines(conn, imported=None))
    manifest["decisions"] = {"rows": n, "sha256": d}
    n, d = _write(out / "property_map.jsonl", _map_lines(conn))
    manifest["property_map"] = {"rows": n, "sha256": d}
    fd = os.open(out / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(manifest, f, sort_keys=True, indent=1)
    return manifest


def _read(path: Path, want: Mapping[str, Any]) -> list[str]:
    lines = jsonl_lines(path.read_text(encoding="utf-8"))
    n, d = _digest(lines)
    if n != want["rows"] or d != want["sha256"]:
        raise ContractViolation(
            f"bundle file {path.name}: its rows do not hash to the manifest's digest"
        )
    return lines


def read_manifest(bundle: Path) -> dict[str, Any]:
    got = json.loads((Path(bundle) / "manifest.json").read_text(encoding="utf-8"))
    if got.get("format") != FORMAT or not got.get("source_run"):
        raise ContractViolation("not a decision-log bundle of this format")
    return got


_LOG_INSERT = text(
    "INSERT INTO km.graph_replay_log (run_id, kind, lookup_key, doc_id, address, input_sha256, vector, outcome)"
    " VALUES (:run, :kind, :key, :doc, CAST(:address AS jsonb), :sha, CAST(:vector AS vector), CAST(:outcome AS jsonb))"
)
_DECISION_INSERT = text(
    "INSERT INTO km.link_decisions (candidate_id, entity_a, entity_b, name_key_a, name_key_b, language_a, language_b,"
    " cell, generators, evidence, evidence_chunk_ids, evidence_hash, verdict, veto, replicates, config_sha, scoring_sha,"
    " engine_root, mode, imported_from) VALUES (NULL, :nil, :nil, :name_key_a, :name_key_b, :language_a, :language_b,"
    " :cell, CAST(:generators AS text[]), CAST(:evidence AS jsonb), CAST(:chunks AS uuid[]), :evidence_hash, :verdict,"
    " NULL, CAST(:replicates AS jsonb), :config_sha, :scoring_sha, :engine_root, :mode, :imported_from)"
)


def import_bundle(conn: Connection, bundle: Path, *, actor: str) -> dict[str, Any]:
    """1.11 step (3): the bundle into THIS copy as cache rows, in the caller's transaction, with one audit row. Refuses a
    bundle whose files do not hash to its manifest, a run already present, and a mapper row that would differ from one the
    copy holds."""
    manifest = read_manifest(_local_only(Path(bundle)))
    run = str(manifest["source_run"])
    files = {name: _read(Path(bundle) / f"{name}.jsonl", manifest[name]) for name in _FILES}
    if conn.execute(
        text("SELECT count(*) FROM km.graph_replay_log WHERE run_id = :r"), {"r": run}
    ).scalar_one():
        raise ContractViolation("the run's log is in this copy already")
    if conn.execute(
        text("SELECT count(*) FROM km.link_decisions WHERE imported_from LIKE :p"),
        {"p": f"{IMPORTED_PREFIX}{run}:%"},
    ).scalar_one():
        raise ContractViolation("the run's decisions are in this copy already")
    for line in files["log"]:
        r = json.loads(line)
        conn.execute(
            _LOG_INSERT,
            {
                "run": run,
                "kind": r["kind"],
                "key": r["lookup_key"],
                "doc": r["doc_id"],
                "address": json.dumps(r["address"], ensure_ascii=False),
                "sha": r["input_sha256"],
                "vector": r["vector"],
                "outcome": None
                if r["outcome"] is None
                else json.dumps(r["outcome"], ensure_ascii=False),
            },
        )
    for line in files["decisions"]:
        r = json.loads(line)
        conn.execute(
            _DECISION_INSERT,
            {
                **{
                    k: r[k]
                    for k in (
                        "name_key_a",
                        "name_key_b",
                        "language_a",
                        "language_b",
                        "cell",
                        "evidence_hash",
                    )
                },
                **{
                    k: r[k] for k in ("verdict", "config_sha", "scoring_sha", "engine_root", "mode")
                },
                "nil": NIL,
                "generators": r["generators"],
                "evidence": json.dumps(r["evidence"], ensure_ascii=False),
                "chunks": r["evidence_chunk_ids"],
                "replicates": None if r["replicates"] is None else json.dumps(r["replicates"]),
                "imported_from": f"{IMPORTED_PREFIX}{run}:{int(r['decision_id'])}",
            },
        )
    cols = ", ".join(_MAP_COLUMNS)
    binds = ", ".join(f":{c}" for c in _MAP_COLUMNS)
    differing = 0
    for line in files["property_map"]:
        r = json.loads(line)
        wrote = conn.execute(
            text(
                f"INSERT INTO km.property_map ({cols}) VALUES ({binds})"
                " ON CONFLICT (store_id, language, norm_surface, value_type) DO NOTHING"
            ),
            r,
        ).rowcount
        if not wrote:
            here = next(
                _map_lines(
                    conn, [(r["store_id"], r["language"], r["norm_surface"], r["value_type"])]
                ),
                None,
            )
            if here != line:
                differing += 1
    if differing:
        raise ContractViolation(
            f"{differing} mapper row(s) of the bundle differ from the copy's own"
        )
    counts = {name: len(lines) for name, lines in files.items()}
    conn.execute(
        text(
            "INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, 'graph.replay', CAST(:r AS jsonb))"
        ),
        {
            "a": actor,
            "r": json.dumps(
                {
                    "act": "import",
                    "source_run": run,
                    "counts": counts,
                    "digests": {name: manifest[name]["sha256"] for name in _FILES},
                }
            ),
        },
    )
    return {"source_run": run, "counts": counts}


def verify_import(conn: Connection, manifest: Mapping[str, Any]) -> list[str]:
    """The rows AS THIS COPY HOLDS THEM, against the manifest: the parts that differ (empty = equal). Reads only."""
    run = str(manifest["source_run"])
    bad: list[str] = []
    n, d = _digest(row_line(r) for r in log_rows(conn, run))
    if (n, d) != (manifest["log"]["rows"], manifest["log"]["sha256"]):
        bad.append("log")
    n, d = _digest(_decision_lines(conn, imported=f"{IMPORTED_PREFIX}{run}:%"))
    if (n, d) != (manifest["decisions"]["rows"], manifest["decisions"]["sha256"]):
        bad.append("decisions")
    return bad
