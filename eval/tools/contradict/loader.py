"""THE LOADER AND THE CANARY EXPOSURE LEG (KIT-PLAN r1 bench.py, the load half; CARD 10): a port of bench-conf-r1's
``bench.py load | live`` onto the author's JSONL. NOT RUN in lane ckit (no store may be loaded during the link tail);
its first run is the canary's exposure leg on a throwaway store after the link tail.

* WRITTEN mode (T-A, and the zero-model check of the 40): the passages go through the product's own intake .. admit;
  the extraction model's REPLY is the author's written facts (each placed in the unit that holds its value); any other
  extract-stage model call refuses. Both sides of a case are then put on one entry by a person's merge where equal
  spelling did not join them (bench-conf's join).
* LIVE mode (T-D's exposure, the canary's leg): the real extractor; NO person's merge (a second entry is the product's
  own stage-5 loss, measured, never repaired by the kit). Every first document is through before any second one.
* EXPOSURE: per case and pair, the FIRST failing stage of CARD 5's stages 1 .. 8 from the stored rows (9 = past stage 8:
  the pair would be compared), by SLOT stratum only, never by a key (EVAL.14). The units feed meter.exposure.

The store is named and asserted (a lane or throwaway ``km_test_*`` database, or a ``km_clone_*`` copy; never km or
km_personal). The client is the product's (``core.make_llm_client``) wrapped; a lane test replaces it with a stub."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from . import const as K
from .const import Refused
from .manifest import Slot

STORE_PATTERN = re.compile(r"^km_test_[a-z0-9_]+$|^km_clone_[a-z0-9_]+$")
FRONT = (
    "identify",
    "parse",
    "ocr",
    "figure",
    "normalize",
    "langdetect",
    "chunk",
    "embed",
    "extract",
)
BACK = ("resolve", "relate", "admit")
MARK = re.compile(r"\[\[u(\d+)\]\]")
WORKER = "contradict-kit"


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def unesc(b: str) -> str:
    return (
        b.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#x27;", "'")
        .replace("&amp;", "&")
    )


def guard_store(name: str, expect_db: str) -> None:
    if expect_db in ("km", "km_personal") or not STORE_PATTERN.match(expect_db):
        raise Refused(
            f"--expect-db {expect_db!r}: a lane / throwaway km_test_* store or a km_clone_* copy only"
        )
    if name != expect_db:
        raise Refused(f"connected to {name!r}, not {expect_db!r}")


def guard_paths(paths: Mapping[str, Any], run_root: Path) -> None:
    """n3: the run's raw, derived and intake directories (KM_TOML's [paths]) sit under <run-root>/local-only, so no
    synthetic case text or canon file lands in the production directories."""
    lo = (run_root.absolute() / "local-only").resolve()
    bad = [
        k
        for k in ("raw", "derived", "intake")
        if k not in paths or not Path(str(paths[k])).resolve().is_relative_to(lo)
    ]
    if bad:
        raise Refused(
            f"[paths] {', '.join(bad)} not under {lo}: run with KM_TOML=<the arm's toml> whose [paths] sit there"
        )


@dataclass(frozen=True)
class Side:
    sid: str  # slot id + side letter
    slot: str
    side: str
    lang: str
    name: str
    type: str
    kind: str
    text: str
    facts: tuple[Mapping[str, Any], ...]

    @property
    def fname(self) -> str:
        return "n-" + hashlib.sha256(self.sid.encode()).hexdigest()[:10] + ".txt"


def sides_of(rec: Mapping[str, Any]) -> list[Side]:
    th = rec["thing"]
    out = []
    for d in sorted(rec["docs"], key=lambda d: d["side"]):
        name = th.get("name_b") if d["side"] == "b" and th.get("name_b") else th["name"]
        out.append(
            Side(
                f"{rec['slot']}{d['side']}",
                rec["slot"],
                d["side"],
                d["language"],
                name,
                th["type"],
                d["source_kind"],
                d["text"],
                tuple(d["facts"]),
            )
        )
    return out


def _norm_value(f: Mapping[str, Any]) -> Any:
    """The written norm in the extractor's reply shape (bench-conf norm_of)."""
    vt, s = f["value_type"], str(f["norm"])
    if vt != "quantity":
        return s
    mag, unit = s.split(";")
    from km.claims.si_units import si_recompute

    m = float(mag)
    mm: float | int = int(m) if m.is_integer() else m
    r = si_recompute(mm, unit, extended=True)
    return {"mag": mm, "unit": unit, "si": r.value if r else mm}


_MOD = {
    "spec": "specification",
    "obs": "observation",
    "req": "requirement",
    "dec": "decision",
    "proj": "projection",
    "prin": "principle",
    "find": "finding",
}


def written_reply(
    user: str, chunk_ids: Sequence[str], by_text: Mapping[str, Side], schema_name: str
) -> str:
    """The extraction reply for one call: per chunk the side whose text it is, every written fact in the unit that holds
    its value (bench-conf's Client.generate_verbose, several facts a side)."""
    out: dict[str, Any] = {}
    for cid in chunk_ids:
        m = re.search(r'<chunk id="' + re.escape(cid) + r'"[^>]*>(.*?)</chunk>', user, re.S)
        if m is None:
            raise Refused(f"chunk {cid} not in the request")
        body = unesc(m.group(1))
        s = by_text.get(norm(MARK.sub("", body)))
        if s is None:
            raise Refused("a chunk that is no written side (the written reply cannot answer it)")
        parts = MARK.split(body)
        units = {int(parts[i]): parts[i + 1] for i in range(1, len(parts), 2)}
        rep: dict[str, Any] = {
            "entities": [
                {
                    "id": "e1",
                    "surface": s.name,
                    "kind": "named",
                    "type": s.type,
                    "entity_class": "concept" if s.type == "concept" else "instance",
                    "type_guess": s.type,
                }
            ],
            "relations": [],
        }
        if "relation" not in schema_name and "relstep" not in schema_name:
            home: dict[int, list[dict[str, Any]]] = {k: [] for k in units}
            for f in s.facts:
                at = min((j for j, v in units.items() if f["value_raw"] in v), default=None)
                if at is None:
                    raise Refused(f"{s.sid}: a written value is in no unit")
                home[at].append(
                    {
                        "subject": "e1",
                        "attribute_surface": f["wording"],
                        "attribute_hint": "new",
                        "value_type": f["value_type"],
                        "value_raw": f["value_raw"],
                        "value_norm": _norm_value(f),
                        "modality": _MOD[f["modality"]],
                        "polarity": {"+": "affirms", "-": "negates"}[f["polarity"]],
                        "scope": f["scope"],
                        "source_confidence": "asserted",
                        "extraction_conf": 0.95,
                    }
                )
            for k, cl in home.items():
                rep[f"u{k}"] = {"verdict": "fact" if cl else "none", "claims": cl}
        out[cid] = rep
    return json.dumps({"chunks": out}, ensure_ascii=False)


class Client:
    """The stage's client: in WRITTEN mode the extract stage gets the written reply and may ask the model nothing else."""

    def __init__(
        self, inner: Any, by_text: Mapping[str, Side], stage: Callable[[], str], live: bool
    ) -> None:
        object.__setattr__(
            self, "_o", {"i": inner, "t": by_text, "stage": stage, "live": live, "calls": Counter()}
        )

    def __setattr__(self, n: str, v: Any) -> None:
        setattr(self._o["i"], n, v)

    def __getattr__(self, n: str) -> Any:
        o = self._o
        if (
            not o["live"]
            and o["stage"]() == "extract"
            and n in ("generate", "embed_texts", "decide", "rerank")
        ):
            raise Refused(f"written mode: the extract stage asked the model ({n})")
        return getattr(o["i"], n)

    def generate_verbose(self, messages: Sequence[Mapping[str, Any]], **kw: Any) -> Any:
        o = self._o
        rf = ((kw.get("extra_body") or {}).get("response_format") or {}).get("json_schema") or {}
        props = (rf.get("schema") or {}).get("properties") or {}
        if o["live"] or o["stage"]() != "extract" or "chunks" not in props:
            o["calls"][o["stage"]()] += 1
            return o["i"].generate_verbose(messages, **kw)
        ids = list(props["chunks"]["properties"])
        return (
            written_reply(str(messages[-1]["content"]), ids, o["t"], str(rf.get("name") or "")),
            "stop",
            None,
        )


# --- exposure (stages 1 .. 8 of CARD 5, from the stored rows) --------------------------------------------------------
def exposure_stage(
    a: Sequence[Mapping[str, Any]], b: Sequence[Mapping[str, Any]], value_a: str, value_b: str
) -> int:
    """The first failing stage for the pair (the fact holding ``value_a`` on side a, ``value_b`` on side b); 9 = past
    stage 8. Rows: claim_id, entity_id, value_type, value_raw, cluster_id, advisory, held, attr_status, attribute_id."""

    def pick(rows: Sequence[Mapping[str, Any]], v: str) -> Mapping[str, Any] | None:
        n = norm(v).casefold()
        if not n:
            return None
        exact = [r for r in rows if norm(str(r["value_raw"])).casefold() == n]
        if exact:  # n6: an exact match first ("12" never takes "120")
            return exact[0]
        hit = [
            r
            for r in rows
            if n in norm(str(r["value_raw"])).casefold()
            or norm(str(r["value_raw"])).casefold() in n
        ]
        return hit[0] if hit else None

    x, y = pick(a, value_a), pick(b, value_b)
    if x is None or y is None:
        return 1
    if x["advisory"] or y["advisory"]:
        return 2
    if x.get("held") or y.get("held"):
        return 3
    if x["attr_status"] != "canonical" or y["attr_status"] != "canonical":
        return 4
    if x["entity_id"] != y["entity_id"]:
        return 5
    if "text" in (x["value_type"], y["value_type"]):
        return 6
    if x["cluster_id"] == y["cluster_id"]:
        return 7
    if x["attribute_id"] != y["attribute_id"]:
        return 8
    return 9


def exposure_units(
    records: Sequence[Mapping[str, Any]],
    slots: Mapping[str, Slot],
    rows: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """One unit a box-type case: its slot stratum (language, family, class) and the stage its keyed pair reached.
    ``rows``: side id -> the stored facts of that side's document. The pair is the author's ``key.pair`` (the scored
    pair; no key VALUE is read: verdict, class and lead never enter)."""
    out = []
    for r in records:
        s = slots[r["slot"]]
        if s.part != "box" or r.get("status") != "written":
            continue
        facts = {f["fact"]: f for d in r["docs"] for f in d["facts"]}
        fa, fb = (facts[x] for x in r["key"]["pair"])
        st = exposure_stage(
            rows.get(f"{s.slot}{fa['fact'][0]}", []),
            rows.get(f"{s.slot}{fb['fact'][0]}", []),
            fa["value_raw"],
            fb["value_raw"],
        )
        out.append(
            {"slot": s.slot, "lang": s.lang_a, "family": s.family, "cls": s.cls, "stage": st}
        )
    return out


# --- the run (not executed in lane ckit) -----------------------------------------------------------------------------
_FACTS_SQL = (
    "SELECT c.claim_id, c.entity_id, c.value_type, c.value_raw, c.cluster_id, c.advisory, c.language,"
    " c.source_type::text AS source_type, c.attribute_id, a.status AS attr_status"
    " FROM km.claims c JOIN km.attributes a USING (attribute_id) WHERE c.doc_id = CAST(:d AS uuid) ORDER BY c.claim_id"
)


def load(
    records: Sequence[Mapping[str, Any]],
    slots: Mapping[str, Slot],
    *,
    expect_db: str,
    live: bool,
    run_root: Path,
    workers: int = 4,
) -> dict[str, Any]:
    """Load every written case (box-type, T-B, T-E) into the named store and return the counts; writes
    <run_root>/local-only/exposure.jsonl (live) and docs.json. ``workers``: the in-flight bound (the engine's cap from
    the stated arrangement; a change of it is set by a load sweep, R-147-286 D5)."""
    from sqlalchemy import text

    import km.orchestrator.stages  # noqa: F401
    from km.claims.strata import contradiction_hold
    from km.common.config import effective_config, load_config
    from km.common.db import get_engine
    from km.graph.rebuild.jobs import claim_job
    from km.ingest.intake import ingest_path
    from km.orchestrator import core
    from km.orchestrator.core import StageContext, run_job

    lo = run_root.absolute() / "local-only"
    cfg = load_config()
    guard_paths(cfg.paths, run_root)
    e = get_engine()
    with e.connect() as c:
        guard_store(c.execute(text("SELECT current_database()")).scalar_one(), expect_db)
        cfg = replace(cfg, toml=effective_config(c, cfg.toml))
    recs = [r for r in records if r.get("status") == "written"]
    sides = [s for r in recs for s in sides_of(r)]
    by_text = {norm(s.text): s for s in sides}
    if len(by_text) != len(sides):
        raise Refused("two sides share a text (the item audit should have refused them)")
    tl = threading.local()
    real = core.make_llm_client
    # the stage's client wrapped for the run (bench-conf's seam); restored in the finally below
    core.make_llm_client = cast(
        Any, lambda *a, **k: Client(real(*a, **k), by_text, lambda: getattr(tl, "stage", ""), live)
    )
    ctx = StageContext(
        config=cfg,
        llm=core.NO_CLIENT,
        derived_dir=Path(cfg.paths["derived"]),
        raw_dir=Path(cfg.paths["raw"]),
        heartbeat=lambda: None,
    )
    inbox = lo / "intake" / expect_db
    inbox.mkdir(parents=True, exist_ok=True)
    docs: dict[str, str] = {}
    try:
        for s in sides:
            p = inbox / s.fname
            p.write_text(s.text + "\n", encoding="utf-8")
            docs[s.sid] = str(
                ingest_path(e, p, source_type=s.kind, cfg=cfg.toml, raw_dir=ctx.raw_dir)
            )

        def through(s: Side, stages: Sequence[str]) -> None:
            while True:
                with e.connect() as c:
                    q = c.execute(
                        text(
                            "SELECT job_id, stage FROM km.jobs WHERE doc_id = CAST(:d AS uuid) AND status = 'queued'"
                            " AND stage = ANY(CAST(:s AS text[])) ORDER BY job_id LIMIT 1"
                        ),
                        {"d": docs[s.sid], "s": list(stages)},
                    ).first()
                if q is None:
                    return
                tl.stage = q.stage
                j = claim_job(e, q.job_id, WORKER)
                if j is None:
                    raise Refused(f"job {q.job_id} could not be claimed")
                run_job(e, j, ctx, worker_id=WORKER)

        parts = (
            ([s for s in sides if s.side == "a"], [s for s in sides if s.side != "a"])
            if live
            else (sides,)
        )
        for part in parts:
            with ThreadPoolExecutor(workers) as ex:
                list(ex.map(lambda s: through(s, FRONT), part))
            for s in part:
                through(s, BACK)
        joined = Counter() if live else _join(e, cfg, recs, docs)
        rows: dict[str, list[dict[str, Any]]] = {}
        with e.connect() as c:
            hold = contradiction_hold(c, cfg=cfg.toml)
            for s in sides:
                rows[s.sid] = [
                    {**dict(r._mapping), "held": hold.holds(r.source_type, r.language)}
                    for r in c.execute(text(_FACTS_SQL), {"d": docs[s.sid]})
                ]
    finally:
        core.make_llm_client = real
    (lo / "docs.json").write_text(
        json.dumps(docs, indent=0, sort_keys=True) + "\n", encoding="utf-8"
    )
    units = exposure_units(recs, slots, rows)
    if live:
        (lo / "exposure.jsonl").write_text(
            "".join(json.dumps(u, sort_keys=True) + "\n" for u in units), encoding="utf-8"
        )
    return {
        "db": expect_db,
        "live": live,
        "documents": len(sides),
        "joined": dict(joined),
        "units": len(units),
        "reached": sum(u["stage"] >= K.REACHED_FROM for u in units),
    }


def _join(e: Any, cfg: Any, recs: Sequence[Mapping[str, Any]], docs: Mapping[str, str]) -> Counter:
    """WRITTEN mode only: both sides of a case on one entry by a person's merge where equal spelling did not join them."""
    from sqlalchemy import text

    from km.claims.merge import merge_entities
    from km.graph.contract.levers import graph_levers

    out: Counter = Counter()
    for r in recs:
        if r["status"] != "written":
            continue
        with e.begin() as c:
            ents = [
                {
                    x.entity_id
                    for x in c.execute(
                        text(
                            "SELECT DISTINCT entity_id FROM km.claims WHERE doc_id = CAST(:d AS uuid)"
                        ),
                        {"d": docs[f"{r['slot']}{d['side']}"]},
                    )
                }
                for d in r["docs"]
            ]
            if any(not x for x in ents):
                out["no subject"] += 1
                continue
            common = set.intersection(*ents)
            if common:
                out["by equal spelling"] += 1
                continue
            win = min(ents[0], key=str)
            for other in ents[1:]:
                # WRITTEN mode only: the authored case's two sides are put on one entry as a person would (by="person"),
                # exactly as the bench-conf-r1 loader this ports does (km-runs/s147/k3/dp2/bench-conf-r1/kit/bench.py:151,
                # actor "person:bench-conf-r1"). It only ever writes a named km_test_* / km_clone_* store (STORE_PATTERN,
                # current_database() asserted) whose [paths] sit under <run-root>/local-only (the loader refuses otherwise);
                # LIVE mode never merges (a second entry is the product's own stage-5 loss).
                merge_entities(
                    c,
                    winner=win,
                    loser=min(other, key=str),
                    actor="person:contradict-kit",
                    by="person",
                    graph=graph_levers(cfg.toml),
                    intervals=True,
                    canon=True,
                )
            out["by a person's merge"] += 1
    return out
