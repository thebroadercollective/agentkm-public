"""B-0, THE FREE CENSUS (DESIGN-CONTRADICT-RETURN r1.2 section 4 B-0; CARD section 6; KIT-PLAN Z0; owner R-147-287
O-4a). ZERO MODEL: no client is made, the verifier is never reached; READ ONLY: one transaction set READ ONLY on a
NAMED CLONE of the finished store (never km, never km_personal; the name must match --expect-db and the clone pattern).
BUILT, NOT RUN in lane ckit: it runs after the link tail, on the clone its reviewed runline makes (heavy_run.py --db).

What it reads, through the plane's own code (imported, never copied):
* every subject with two or more structured facts, in batches: ``contradict._load_claims`` under the census's OWN
  levers (EVAL.28: km.toml at this commit with ``[strata].contradiction_release_by_ruling = [en, fa, ru, zh]`` set in
  memory, no production lever inherited), ``detect.read``, ``detect._pairs`` (the raised pairs behind contradict's
  guards), the pair's cell (``plane.pair_cell``), its mask key (boxes.mask_key: P1a's C-5 function), the code typing
  class (``typing_rules.type_pair`` with ``evidence.find_replacement``) and, by wrapping ``detect._ttype`` for the run,
  the pairs COMPARED and NOT raised. Gates are not consulted: on the clone they are dark, and the census types every
  pair the candidate step forms, whatever a gate says.
* the store's own tension rows by cell and machine state; the coverage states when P1a's table is on the tree.
* the PLANT HEADROOM of CARD 6 / PREREG U-P: facts not advisory, hidden or superseded, of value type quantity / date /
  identifier / boolean, claim language L in (en, ru), the entity's admission cell L, the raw value located UNIQUELY in
  its chunk by the product's own ladder (``extract._locate_quote``, C1 whitespace included). The population (ids,
  chunk- and document-level offsets, never text) goes to local-only with its PREREG r2 order key, and a pack_stale keys file beside it: the
  controller runs ``pack_stale.py check --expect-db <clone>`` and quotes its verdict (EVAL.35) before any plant is drawn.

Prints counts only. Every natural count carries SENS.11's words: "reads neither gain nor loss"."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from . import boxes
from . import const as K
from .const import Refused

FORBIDDEN_DBS = frozenset({"km", "km_personal"})
CLONE_PATTERN = re.compile(
    r"^km_clone_[a-z0-9_]+$"
)  # the clone runlines name km_clone_<what> (km_clone_s147_k0)
RELEASE = ["en", "fa", "ru", "zh"]
LOOK_CLASSES = ("C-PREC", "C-SAME", "C-SCOPE", "C-TIME", "C-MULTI", "C-GEN")

_SUBJECTS = text(
    "SELECT entity_id FROM km.claims WHERE value_type = ANY(CAST(:vt AS text[])) AND NOT advisory"
    " AND superseded_by IS NULL AND hidden_by IS NULL GROUP BY entity_id HAVING count(*) >= 2 ORDER BY entity_id"
)
_PLANTS = text(
    "SELECT c.claim_id, c.doc_id, c.chunk_id, c.value_type, c.value_raw, c.language, ch.text AS chunk_text,"
    " ch.char_start AS chunk_start, d.sha256 AS doc_sha,"
    " (SELECT l.cell FROM km.admission_ledger l WHERE l.entity_id = c.entity_id ORDER BY l.ledger_id DESC LIMIT 1) AS cell"
    " FROM km.claims c JOIN km.chunks ch ON ch.chunk_id = c.chunk_id JOIN km.documents d ON d.doc_id = c.doc_id"
    " WHERE NOT c.advisory AND c.hidden_by IS NULL AND c.superseded_by IS NULL"
    " AND c.value_type = ANY(CAST(:vt AS text[])) AND c.language = ANY(CAST(:langs AS text[]))"
    " ORDER BY c.claim_id"
)
KIND_OF = {v: k for k, v in K.VALUE_TYPE.items()}


def guard_db(conn: Connection, expect_db: str) -> str:
    """The clone guard: a positive name match, never 'not km'."""
    if expect_db in FORBIDDEN_DBS or not CLONE_PATTERN.match(expect_db):
        raise Refused(
            f"--expect-db {expect_db!r}: the census runs only on a named clone (pattern {CLONE_PATTERN.pattern})"
        )
    got = conn.execute(text("SELECT current_database()")).scalar_one()
    if got != expect_db:
        raise Refused(f"connected to {got!r}, not the named clone {expect_db!r}")
    return got


def census_toml(path: Path) -> dict[str, Any]:
    """km.toml at this commit with the census's own release (EVAL.28); nothing else changed."""
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    cfg.setdefault("strata", {})["contradiction_release_by_ruling"] = list(RELEASE)
    return cfg


def plant_order(lang: str, kind: str, doc_sha256: str, doc_start: int, doc_end: int) -> str:
    """PREREG U-P's order (r2, F2 of REVIEW-OPUS r1 lane ckit): sha256(prefix|L|kind|doc_sha256|doc_start|doc_end), the
    value span's DOCUMENT-level offsets. Never a claim or chunk id: those are minted per ingest (C1)."""
    return hashlib.sha256(
        f"{K.PLANT_ORDER_PREFIX}{lang}|{kind}|{doc_sha256}|{doc_start}|{doc_end}".encode()
    ).hexdigest()


def look_pair_key(a: tuple[str, int, int], b: tuple[str, int, int]) -> str:
    """PREREG U-L's pair key (r2, F2): the two facts' (doc_sha256, doc_start, doc_end), sorted; never claim or cluster
    ids."""
    x, y = sorted((a, b))
    return f"{x[0]}:{x[1]}:{x[2]}|{y[0]}:{y[1]}:{y[2]}"


def look_order(lang: str, stratum: str, pair_key: str) -> str:
    """PREREG U-L's order: sha256(prefix|L|stratum|pair key)."""
    return hashlib.sha256(f"{K.LOOK_ORDER_PREFIX}{lang}|{stratum}|{pair_key}".encode()).hexdigest()


@contextmanager
def _compared(counter: Counter, cell_of: Callable[[Any, Any], str]) -> Iterator[None]:
    """Count every comparison detect._ttype makes, and those it does not raise, per (cell, mask key); restored after."""
    from km.graph.conflicts import detect

    real = detect._ttype

    def wrapped(a, b, cfg, report):
        got = real(a, b, cfg, report)
        k = (cell_of(a, b), boxes.mask_key(a.value_type, a.language, b.language))
        counter[("compared",) + k] += 1
        if got is None:
            counter[("compared_not_raised",) + k] += 1
        return got

    detect._ttype = wrapped
    try:
        yield
    finally:
        detect._ttype = real


def pairs_census(conn: Connection, cfg: Mapping[str, Any], *, batch: int = 200) -> Counter:
    from km.claims import contradict as C
    from km.claims.strata import contradiction_hold
    from km.graph.conflicts import detect, evidence, plane
    from km.graph.conflicts.typing_rules import type_pair

    hold = contradiction_hold(conn, cfg=dict(cfg))
    today = date.today()
    eids = [r.entity_id for r in conn.execute(_SUBJECTS, {"vt": list(K.VALUE_TYPE.values())})]
    out: Counter = Counter()
    out[("subjects",)] = len(eids)
    for i in range(0, len(eids), batch):
        part = eids[i : i + batch]
        claims = C._load_claims(conn, part, hold)
        if not claims:
            continue
        rd = detect.read(conn, claims, part, cfg)

        def cell_of(a, b, rd=rd):
            return plane.pair_cell(rd.cells.get(a.entity_id), a.language, b.language)

        run = detect.Run()
        with _compared(out, cell_of):
            pairs = detect._pairs(claims, rd, cfg, run, C.GroupGuardReport(), Counter())
        for p in pairs:
            cell = cell_of(p.a, p.b)
            key = boxes.mask_key(p.a.value_type, p.a.language, p.b.language)
            found = evidence.find_replacement(
                detect.evidence_side(p.a, rd.docs, rd.facts[p.a.claim_id].surface),
                detect.evidence_side(p.b, rd.docs, rd.facts[p.b.claim_id].surface),
                today=today,
            )
            cls = type_pair(
                detect._side(p.a, rd),
                detect._side(p.b, rd),
                ttype=p.ttype,
                replaced=bool(evidence.one_direction(found)),
            )
            out[("raised", cell, key)] += 1
            out[("typed", cell, key, cls or "to-ask")] += 1
        out[("groups_skipped",)] += run.counts["groups_skipped"]
        out[("neighbours_bounded",)] += run.counts["neighbours_bounded"]
    return out


def plant_headroom(conn: Connection, out_dir: Path) -> Counter:
    from km.claims.extract import _locate_quote

    counts: Counter = Counter()
    pop = out_dir / "plant-population.jsonl"
    keys = out_dir / "plant-chunks.keys.jsonl"
    with pop.open("w", encoding="utf-8") as fp, keys.open("w", encoding="utf-8") as fk:
        seen_chunks: set[str] = set()
        rows = conn.execution_options(stream_results=True).execute(
            _PLANTS, {"vt": list(K.VALUE_TYPE.values()), "langs": list(K.WAVE1_LANGS)}
        )
        for r in rows:
            kind = KIND_OF[r.value_type]
            counts[("facts", r.language, kind)] += 1
            if r.cell != r.language:
                counts[("other_cell", r.language, kind)] += 1
                continue
            at = _locate_quote(r.chunk_text or "", r.value_raw or "")
            if at is None:
                counts[("not_located", r.language, kind)] += 1
                continue
            counts[("headroom", r.language, kind)] += 1
            fp.write(
                json.dumps(
                    {
                        "claim_id": r.claim_id,
                        "doc_id": str(r.doc_id),
                        "chunk_id": str(r.chunk_id),
                        "lang": r.language,
                        "kind": kind,
                        "local_start": at[0],
                        "local_end": at[1],
                        "doc_start": int(r.chunk_start) + at[0],
                        "doc_end": int(r.chunk_start) + at[1],
                        "doc_sha256": r.doc_sha,
                        "order": plant_order(
                            r.language,
                            kind,
                            r.doc_sha,
                            int(r.chunk_start) + at[0],
                            int(r.chunk_start) + at[1],
                        ),
                    },
                    sort_keys=True,
                )
                + "\n"
            )
            if str(r.chunk_id) not in seen_chunks:
                seen_chunks.add(str(r.chunk_id))
                fk.write(
                    json.dumps(
                        {"key": "chunk", "chunk_id": str(r.chunk_id), "doc_id": str(r.doc_id)}
                    )
                    + "\n"
                )
    return counts


def store_rows(conn: Connection) -> dict[str, Any]:
    rows = {
        f"{r.cell}|{r.state}": r.n
        for r in conn.execute(
            text(
                "SELECT coalesce(a.cell, '-') AS cell, coalesce(t.machine_state, '-') AS state, count(*) AS n FROM km.tensions t"
                " LEFT JOIN km.conflict_acts a ON a.act_id = t.machine_act_id GROUP BY 1, 2 ORDER BY 1, 2"
            )
        )
    }
    cov: dict[str, Any] | str
    if conn.execute(text("SELECT to_regclass('km.conflict_coverage')")).scalar_one() is None:
        cov = "owed (P1a's km.conflict_coverage is not on this store)"
    else:
        cov = {
            str(r[0]): r[1]
            for r in conn.execute(
                text("SELECT state, count(*) FROM km.conflict_coverage GROUP BY 1 ORDER BY 1")
            )
        }
    return {"tensions_by_cell_state": rows, "coverage": cov}


def render(pairs: Counter, plants: Counter, store: Mapping[str, Any], db: str) -> list[str]:
    out = [
        f"B-0 CENSUS on {db} (zero model, read only; {K.CARD_REV} section 6). Every natural count reads neither gain nor loss (SENS.11)."
    ]
    out.append(
        f"subjects read {pairs[('subjects',)]}; groups skipped {pairs[('groups_skipped',)]}; neighbour comparisons bounded {pairs[('neighbours_bounded',)]}"
    )
    keys = sorted({(k[1], k[2]) for k in pairs if k[0] in ("raised", "compared")})
    for cell, key in keys:
        typed = {
            k[3]: n for k, n in pairs.items() if k[0] == "typed" and (k[1], k[2]) == (cell, key)
        }
        out.append(
            f"cell {cell} key {key}: compared {pairs[('compared', cell, key)]}, compared not raised "
            f"{pairs[('compared_not_raised', cell, key)]}, raised {pairs[('raised', cell, key)]}, to-ask {typed.get('to-ask', 0)}; typed "
            + (", ".join(f"{c} {n}" for c, n in sorted(typed.items()) if c != "to-ask") or "none")
        )
    for lang in K.WAVE1_LANGS:
        nat = sum(
            n
            for k, n in pairs.items()
            if k[0] == "raised" and k[1] == lang and k[2].endswith(f":{lang}-{lang}")
        )
        out.append(
            f"NATURAL raised pairs, {lang} (L-L keys in cell {lang}): {nat} -- reads neither gain nor loss (R-147-47: to the owner at once)"
        )
        for kind in K.KINDS:
            out.append(
                f"PLANT HEADROOM {lang} {kind}: {plants[('headroom', lang, kind)]} of {plants[('facts', lang, kind)]} facts"
                f" (another cell {plants[('other_cell', lang, kind)]}, value not located {plants[('not_located', lang, kind)]})"
            )
        look = {
            c: sum(
                n
                for k, n in pairs.items()
                if k[0] == "typed"
                and k[1] == lang
                and k[2].endswith(f":{lang}-{lang}")
                and k[3] == c
            )
            for c in LOOK_CLASSES
        }
        cnr = sum(
            n
            for k, n in pairs.items()
            if k[0] == "compared_not_raised" and k[1] == lang and k[2].endswith(f":{lang}-{lang}")
        )
        out.append(
            f"LOOK-ALIKE HEADROOM {lang}: "
            + ", ".join(f"{c} {n}" for c, n in look.items())
            + f", compared not raised {cnr}"
        )
    out.append(
        f"STORE tension rows by cell|machine state: {json.dumps(store['tensions_by_cell_state'], sort_keys=True)}"
    )
    out.append(
        f"COVERAGE states: {json.dumps(store['coverage'], sort_keys=True) if isinstance(store['coverage'], dict) else store['coverage']}"
    )
    out.append(
        "NEXT (controller): pack_stale.py check --keys plant-chunks.keys.jsonl --expect-db <clone>, quote its verdict (EVAL.35)"
    )
    return out


def run(
    engine: Any,
    *,
    expect_db: str,
    toml_path: Path,
    out_dir: Path,
    batch: int = 200,
    timeout_s: int = 1800,
) -> list[str]:
    out_dir = out_dir.absolute()
    if out_dir.name != "local-only" and "local-only" not in out_dir.parts:
        raise Refused(f"{out_dir}: the census writes ids under <run-root>/local-only/ (LANE.09)")
    cfg = census_toml(toml_path)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text(f"SET LOCAL statement_timeout = '{int(timeout_s)}s'"))
        db = guard_db(conn, expect_db)
        out_dir.mkdir(parents=True, exist_ok=True)
        pairs = pairs_census(conn, cfg, batch=batch)
        plants = plant_headroom(conn, out_dir)
        store = store_rows(conn)
        conn.rollback()
    lines = render(pairs, plants, store, db)
    (out_dir / "CENSUS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "CENSUS.json").write_text(
        json.dumps(
            {
                "|".join(map(str, k)): v
                for k, v in sorted({**pairs, **plants}.items(), key=lambda x: str(x[0]))
            },
            indent=0,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return lines
