"""THE ACTS OF CLONE RUN R-1 that no product command makes (RUN-ORDER-R1 A-1 .. A-5, R1i, R2f, B2, B4; typed by the
setup runline r2). NEVER PRODUCTION: a verb that opens the store refuses every database but ``km_clone_*``, and asks for
its name; run it through the clone launcher (clone_pair.py exec -- python <this file> ...), so the DSN is the pair's. An act
that writes is a DRY RUN (rolled back) unless ``--apply``. Counts, ids and check words only: no text, no password, no
cookie is printed.

  files        copy the twelve authored documents and a marker into the clone's source directory; write the clone
               manifest and the submit orders (no database)
  ids          the document ids of authored documents by their bytes, one a line, for `w11del snapshot --doc-ids-file`
  idle         the queue: exit 0 only with no queued, running or blocked job (--wait-s N: asked again until then)
  smoke        facts and published pages of each authored document; exit 1 when one shows none (A-2)
  plant        the exposures the authored documents cannot produce (A-5)
  defect       leg B's defect: one document's facts and relations deleted, with no page rule (B2)
  repair       leg B's repair of what the product's sweep does not touch: clusters and counts, the dangling pages by the
               product's own withdraw_pages, the items that name a gone row (B4)
  login        a PERSON at a terminal: name and password asked without echo; the session cookie to a 0600 file
  ask          two single questions through the clone's API (A-3); the answers stay under local-only/
  route-probe  the removal route's preview, then the route itself, which refuses off production (no roots): 409 and
               nothing removed

Exit: 0 done; 1 the read or the act is not as it must be; 3 refused before anything was touched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HERE = Path(__file__).resolve()
REPO = HERE.parents[3]
for _p in (REPO / "src", REPO / "eval" / "tools"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import Connection  # noqa: E402

FIXTURES = REPO / "eval" / "packs" / "w11del" / "fixtures"
CLONE_DB = re.compile(r"^km_clone_[a-z0-9_]{1,40}$")
ACTOR = "admin:w11del-r1"
WAVE_1 = ("A01", "A03", "A04", "A05", "A11", "A12")
WAVE_2 = ("A02", "A06", "A07", "A08", "A09", "A10")
#: order file -> the documents it submits (the two waves, then each request's re-submission, R-147-71)
ORDERS: Mapping[str, tuple[str, ...]] = {
    "wave1": WAVE_1,
    "wave2": WAVE_2,
    "again1": ("A01", "A02", "A09"),
    "again2": ("A04",),
    "again3": ("A11",),
}
LANGUAGES = {"A09": "fa", "A10": "ru"}
#: every authored document is typed the same: a cell no gate row of another kind speaks for
SOURCE_TYPE = "techdoc"
BUCKET = "W11DEL"
QUESTIONS = (
    "What is the rated capacity of the Orsk-Dannel Pumping Station, and when was it commissioned?",
    "How deep is the Tessaly Ridge Observation Well, and when was it drilled?",
)
OPEN_JOBS = ("queued", "running", "blocked")


def stop(message: str) -> SystemExit:
    return SystemExit(f"r1_acts: refused: {message}")


def authored() -> dict[str, Path]:
    """name -> its file, for the documents the pack's leg A lists."""
    names = tomllib.loads((FIXTURES / "MANIFEST.toml").read_text(encoding="utf-8"))["leg_a"][
        "documents"
    ]
    out = {}
    for n in names:
        (out[n],) = FIXTURES.glob(f"{n}-*.md")
    return out


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_private(p: Path, body: str) -> None:
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(p, 0o600)


# ---------------------------------------------------------------------------------------------------------------------
# files
# ---------------------------------------------------------------------------------------------------------------------
def make_files(root: Path, out: Path, nonce: str) -> dict[str, int]:
    """The clone's source documents, its manifest and the submit orders. Refuses to write over a manifest."""
    manifest = root / "manifest" / "manifest.json"
    if os.path.lexists(manifest):
        raise stop("the clone manifest exists (one manifest a clone)")
    source = root / "source"
    source.mkdir(parents=True, exist_ok=True)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    placed = {n: Path(shutil.copyfile(p, source / p.name)) for n, p in authored().items()}
    marker = source / "w11del-r1-marker.md"
    marker.write_text(
        f"# W11DEL run marker (synthetic)\n\nThe Corran Test Marker {nonce} has a length of 12 metres.\n",
        encoding="utf-8",
    )

    def row(name: str, p: Path) -> dict[str, str]:
        return {
            "sha256": sha(p),
            "path": str(p),
            "source_type": SOURCE_TYPE,
            "language": LANGUAGES.get(name, "en"),
            "bucket": BUCKET,
            "format": "md",
            "purpose": f"OI-1148 R-1 {name}",
        }

    rows = [row(n, p) for n, p in placed.items()] + [row("marker", marker)]
    manifest.write_text(
        json.dumps({"generated_by": "w11del r1_acts files", "files": rows}, indent=1) + "\n",
        encoding="utf-8",
    )
    for name, docs in ORDERS.items():
        order = [{"sha256": sha(placed[d]), "path": str(placed[d])} for d in docs]
        (out / f"order-{name}.json").write_text(
            json.dumps({"count": len(order), "order": order}, indent=1) + "\n", encoding="utf-8"
        )
    (out / "marker.sha256").write_text(sha(marker) + "\n", encoding="utf-8")
    return {"documents": len(placed), "manifest_rows": len(rows), "orders": len(ORDERS)}


# ---------------------------------------------------------------------------------------------------------------------
# the store
# ---------------------------------------------------------------------------------------------------------------------
def doc_ids(conn: Connection, names: Sequence[str]) -> dict[str, str]:
    """name -> its one document in the store, by the file's bytes."""
    files = authored()
    out = {}
    for n in names:
        if n not in files:
            raise stop(f"{n} is not an authored document of leg A")
        got = (
            conn.execute(
                text("SELECT CAST(doc_id AS text) FROM km.documents WHERE sha256 = :s"),
                {"s": sha(files[n])},
            )
            .scalars()
            .all()
        )
        if len(got) != 1:
            raise stop(f"{n}: {len(got)} documents in the store hold its bytes, not one")
        out[n] = str(got[0])
    return out


def queue(conn: Connection) -> dict[str, int]:
    rows = conn.execute(
        text("SELECT status, count(*) FROM km.jobs WHERE status = ANY(:s) GROUP BY 1"),
        {"s": list(OPEN_JOBS)},
    ).all()
    return {s: 0 for s in OPEN_JOBS} | {str(r[0]): int(r[1]) for r in rows}


def smoke(conn: Connection, names: Sequence[str]) -> dict[str, tuple[int, int]]:
    """name -> (its facts, the published pages whose current revision cites one of them)."""
    out = {}
    for n, d in doc_ids(conn, names).items():
        facts, pages = conn.execute(
            text(
                "WITH f AS (SELECT claim_id FROM km.claims WHERE doc_id = CAST(:d AS uuid))"
                " SELECT (SELECT count(*) FROM f), (SELECT count(*) FROM km.pages p JOIN km.page_revisions r"
                " ON r.page_id = p.page_id AND r.rev = p.current_rev WHERE p.current_rev > 0"
                " AND r.contributing_claim_ids && ARRAY(SELECT claim_id FROM f))"
            ),
            {"d": d},
        ).one()
        out[n] = (int(facts), int(pages))
    return out


def one(conn: Connection, sql: str, what: str, **b: Any) -> None:
    n = conn.execute(text(sql), b).rowcount
    if n != 1:
        raise stop(f"{what}: {n} rows, not one")


def facts_of(conn: Connection, doc: str, n: int) -> list[tuple[str, str]]:
    rows = conn.execute(
        text(
            "SELECT claim_id, CAST(entity_id AS text) FROM km.claims WHERE doc_id = CAST(:d AS uuid)"
            " AND superseded_by IS NULL ORDER BY claim_id LIMIT :n"
        ),
        {"d": doc, "n": n},
    ).all()
    if len(rows) < n:
        raise stop(f"a document shows {len(rows)} facts, {n} are needed (the content smoke first)")
    return [(str(r[0]), str(r[1])) for r in rows]


def plant(conn: Connection, removed: str, removed_2: str, kept: str, kept_2: str) -> dict[str, int]:
    """The rows of A-5 (w11del.fixture's statements on the clone's own rows). ``removed`` = A01, ``removed_2`` = A02,
    ``kept`` = A03 (three facts of it are used), ``kept_2`` = A08 (its supersedes pointer names A02)."""
    (f1, e1), (f2, e2) = facts_of(conn, removed, 2)
    k1, k2, k3 = (k for k, _ in facts_of(conn, kept, 3))
    for label, poles, ent, status, by in (
        ("machine", [f1, k1], e1, "open", None),
        ("person", [f2, k2], e2, "acknowledged", "human:w11del-r1"),
    ):
        one(
            conn,
            "INSERT INTO km.tensions (ttype, entity_ids, pole_claims, dedupe_key, engine_rationale, status, resolved_by)"
            " VALUES ('hard', CAST(:e AS uuid[]), CAST(:p AS text[]), :k, 'w11del synthetic rationale',"
            " CAST(:s AS km.tension_status), :b)",
            f"the {label} tension",
            e=[ent],
            p=poles,
            k=hashlib.sha256(f"w11del-r1/{label}/{f1}".encode()).hexdigest(),
            s=status,
            b=by,
        )
    one(
        conn,
        "UPDATE km.claims SET superseded_by = :n WHERE claim_id = :o AND superseded_by IS NULL",
        "the kept fact's pointer",
        n=f2,
        o=k3,
    )
    one(
        conn,
        "UPDATE km.documents SET supersedes = CAST(:r AS uuid) WHERE doc_id = CAST(:k AS uuid) AND supersedes IS NULL",
        "the kept document's pointer",
        r=removed_2,
        k=kept_2,
    )
    one(
        conn,
        "INSERT INTO km.review_items (kind, ref, status) SELECT 'supersession',"
        " jsonb_build_object('chunk_id', CAST(min(CAST(chunk_id AS text)) AS text)), 'open' FROM km.chunks"
        " WHERE doc_id = CAST(:d AS uuid) HAVING count(*) > 0",
        "the open review item",
        d=removed,
    )
    one(
        conn,
        "UPDATE km.job_llm_usage SET bodies = CAST(:b AS jsonb) WHERE (job_id, attempt) ="
        " (SELECT job_id, attempt FROM km.job_llm_usage WHERE doc_id = CAST(:d AS uuid) ORDER BY job_id, attempt LIMIT 1)",
        "the stored model-call body",
        d=removed,
        b=json.dumps({"prompt": "synthetic prompt", "response": "synthetic response"}),
    )
    return {"tensions": 2, "pointers": 2, "review_items": 1, "bodies": 1}


def plant_captures(derived: Path, docs: Sequence[str], day: str) -> int:
    """One runaway-capture record a document (a removed one, a kept one), the writer's own path form."""
    base = derived / "runaway-capture" / "local-only" / day
    base.mkdir(parents=True, exist_ok=True)
    for d in docs:
        name = hashlib.sha256(f"w11del-r1/capture/{d}".encode()).hexdigest()[:24]
        write_private(
            base / f"{name}.json", json.dumps({"doc_id": d, "request": "synthetic request body"})
        )
    return len(docs)


def defect(conn: Connection, doc: str) -> dict[str, int]:
    """LEG B's KNOWN-WORSE (w11del.fixture:reference_defect on one document of the store): its facts and relations gone
    by direct SQL, no page rule, no recompute, no retirement."""
    facts = [
        str(c)
        for c in conn.execute(
            text("SELECT claim_id FROM km.claims WHERE doc_id = CAST(:d AS uuid)"), {"d": doc}
        ).scalars()
    ]
    if not facts:
        raise stop("the document shows no fact: there is no defect to make")
    b = {"d": doc, "f": facts}
    for sql in (
        "DELETE FROM km.claim_sightings WHERE exemplar_claim_id = ANY(CAST(:f AS text[]))",
        "UPDATE km.claims SET superseded_by = NULL WHERE superseded_by = ANY(CAST(:f AS text[]))",
        "UPDATE km.clusters SET primary_claim_id = NULL WHERE primary_claim_id = ANY(CAST(:f AS text[]))",
    ):
        conn.execute(text(sql), b)
    n = conn.execute(text("DELETE FROM km.claims WHERE doc_id = CAST(:d AS uuid)"), b).rowcount
    m = conn.execute(text("DELETE FROM km.relations WHERE doc_id = CAST(:d AS uuid)"), b).rowcount
    return {"facts": n, "relations": m}


def repair(conn: Connection, snap: Mapping[str, Any]) -> dict[str, int]:
    """What sweep_unevidenced leaves after the defect: the clusters and counts (the card's statements), every published
    page of the snapshot's that cites a row that is gone (the PRODUCT's finder and its withdraw_pages, which queues the
    rebuilds), and the open items naming a gone fact, relation or retired thing (the card's statement)."""
    from km.synth import removal as pages
    from w11del.realcore import true_clusters_and_counts

    true_clusters_and_counts(conn, snap["judged"], snap["clusters_touched"])
    dangling = conn.execute(
        text(pages._DANGLING_SQL), {"live": list(pages.LIVE_DOCUMENT_STATUSES), "markers": True}
    ).scalars()
    mine = sorted({str(p) for p in dangling} & set(snap["pages_touched"]))
    got = pages.withdraw_pages(conn, mine, actor=ACTOR, reason="pages.dangling")
    gone = sorted(
        {str(c) for c in (*snap["claim_ids"], *snap["relation_ids"], *snap["clusters_emptied"])}
        | {
            str(e)
            for e in conn.execute(
                text(
                    "SELECT entity_id FROM km.entities WHERE standing = 'retired'"
                    " AND entity_id = ANY(CAST(:j AS uuid[]))"
                ),
                {"j": list(snap["judged"])},
            ).scalars()
        }
    )
    items = conn.execute(
        text(
            "UPDATE km.review_items ri SET status = 'auto_resolved', decided_by = 'system:w11del-r1', decided_at = now()"
            " WHERE ri.status = 'open' AND EXISTS (SELECT 1 FROM unnest(CAST(:g AS text[])) g"
            " WHERE position(g IN CAST(ri.ref AS text)) > 0)"
        ),
        {"g": gone},
    ).rowcount
    return {"pages_dangling": len(mine), "pages_withdrawn": sum(len(v) for v in got.ids.values()),
            "items_closed": items}  # fmt: skip


# ---------------------------------------------------------------------------------------------------------------------
# the clone's API (loopback only)
# ---------------------------------------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:
        return None


def post(api: str, path: str, body: Mapping[str, Any], cookie: str, timeout: float = 60):
    parts = urlsplit(api)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise stop("--api must be http on a loopback host (the clone's own API; INV.06)")
    req = urllib.request.Request(
        api.rstrip("/") + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"} | ({"Cookie": cookie} if cookie else {}),
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, err.headers, err.read().decode("utf-8", "replace")
    except OSError as err:
        raise stop(f"no answer from {api}: {type(err).__name__}") from None


def login(api: str, cookie_file: Path) -> int:
    import getpass

    if not sys.stdin.isatty():
        raise stop("login is typed by a person at a terminal")
    name = input("admin name: ")
    status, headers, _ = post(
        api, "/auth/login", {"username": name, "password": getpass.getpass("password: ")}, ""
    )
    cookie = (headers.get("Set-Cookie") or "").split(";", 1)[0]
    if status != 200 or not cookie.startswith("km_session="):
        print(f"LOGIN status={status}: no cookie written")
        return 1
    write_private(cookie_file, cookie + "\n")
    print("LOGIN-OK cookie written (0600)")
    return 0


def final_frame(stream: str) -> dict[str, Any]:
    """The ``final`` event's payload of an /ask stream ({} when there is none)."""
    for block in stream.split("\n\n"):
        lines = block.split("\n")  # never splitlines(): an answer may hold U+2028 (OI-740)
        if "event: final" in lines:
            return json.loads("\n".join(ln[6:] for ln in lines if ln.startswith("data: ")))
    return {}


def ask(api: str, cookie: str, out: Path) -> int:
    bad = 0
    out.mkdir(parents=True, exist_ok=True)
    for i, q in enumerate(QUESTIONS, 1):
        status, _, stream = post(api, "/ask", {"query": q}, cookie, timeout=900)
        write_private(out / f"ask-{i}.sse", stream)
        final = final_frame(stream) if status == 200 else {}
        cited = len(final.get("citations") or [])
        single = "conversation_id" not in stream
        print(f"ASK {i} status={status} final={bool(final)} citations={cited} single={single}")
        bad += not (status == 200 and cited and single)
    return 1 if bad else 0


def route_probe(api: str, cookie: str, ids: Sequence[str]) -> int:
    status, _, body = post(api, "/admin/documents/preview", {"doc_ids": list(ids)}, cookie)
    seen = json.loads(body) if status == 200 else {}
    print(
        f"PREVIEW status={status} documents={seen.get('confirm_documents')} passages={seen.get('confirm_passages')}"
    )
    if status != 200:
        return 1
    act = {"doc_ids": list(ids)} | {
        k: seen[k] for k in ("confirm_documents", "confirm_passages", "confirm_digest")
    }
    status, _, body = post(api, "/admin/documents/remove", act, cookie)
    got = json.loads(body) if status in (200, 409, 422) else {}
    why = [got.get("detail"), *(got.get("refused_detail") or [])]
    print(f"ROUTE status={status} {' '.join(str(w) for w in why)}")
    return (
        0 if status == 409 and why == ["file_roots_refused", "default_roots_off_production"] else 1
    )


# ---------------------------------------------------------------------------------------------------------------------
def on_clone(expect_db: str, *, write: bool = False):
    """A connection in one transaction on the clone named; refused on any other database."""
    from w11del.cli import _engine

    if not CLONE_DB.fullmatch(expect_db):
        raise stop(f"{expect_db!r} is not a clone's name")
    conn = _engine().connect()
    got = str(conn.execute(text("SELECT current_database()")).scalar_one())
    conn.rollback()
    if got != expect_db:
        conn.close()
        raise stop(f"connected to {got!r}, --expect-db says {expect_db!r}")
    conn.begin()
    if not write:
        conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text("SET LOCAL statement_timeout = '300s'"))
    return conn


def _done(conn: Connection, word: str, counts: Mapping[str, int], apply: bool) -> int:
    if apply:
        conn.commit()
    else:
        conn.rollback()
    shown = " ".join(f"{k}={v}" for k, v in counts.items())
    print(f"{word} {shown} {'APPLIED' if apply else 'DRY RUN, rolled back'}")
    return 0


def run(a: argparse.Namespace) -> int:
    if a.verb == "files":
        got = make_files(a.root, a.out, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
        print("FILES-OK " + " ".join(f"{k}={v}" for k, v in got.items()))
        return 0
    if a.verb == "login":
        return login(a.api, a.cookie_file)
    if a.verb in ("ask", "route-probe"):
        cookie = a.cookie_file.read_text(encoding="utf-8").strip()
        if a.verb == "ask":
            return ask(a.api, cookie, a.out)
        return route_probe(a.api, cookie, a.ids_file.read_text().split())
    if a.verb == "idle":
        end = time.monotonic() + a.wait_s
        while True:
            conn = on_clone(a.expect_db)
            q = queue(conn)
            docs = conn.execute(text("SELECT count(*) FROM km.documents")).scalar_one()
            conn.close()
            if not any(q.values()) or time.monotonic() >= end:
                break
            time.sleep(10)
        print(
            f"{'IDLE' if not any(q.values()) else 'NOT-IDLE'} documents={docs} "
            + " ".join(f"{k}={v}" for k, v in q.items())
        )
        return 1 if any(q.values()) else 0
    write = a.verb in ("plant", "defect", "repair")
    conn = on_clone(a.expect_db, write=write)
    try:
        if a.verb == "ids":
            ids = doc_ids(conn, a.names)
            a.out.write_text("".join(f"{i}\n" for i in ids.values()), encoding="utf-8")
            print(f"IDS-OK {len(ids)}")
            return 0
        if a.verb == "smoke":
            got2 = smoke(conn, list(authored()))
            for n, (f, p) in got2.items():
                print(f"SMOKE {n} facts={f} pages={p}")
            return 0 if all(f and p for f, p in got2.values()) else 1
        if a.verb == "plant":
            d = doc_ids(conn, ("A01", "A02", "A03", "A08"))
            counts = plant(conn, d["A01"], d["A02"], d["A03"], d["A08"])
            if a.apply:
                counts["captures"] = plant_captures(
                    a.derived, (d["A01"], d["A03"]), time.strftime("%Y-%m-%d", time.gmtime())
                )
            return _done(conn, "PLANT", counts, a.apply)
        if a.verb == "defect":
            return _done(conn, "DEFECT", defect(conn, doc_ids(conn, (a.name,))[a.name]), a.apply)
        snap = json.loads((a.snapshot / "snapshot.json").read_text(encoding="utf-8"))
        return _done(conn, "REPAIR", repair(conn, snap), a.apply)
    finally:
        conn.close()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="r1_acts", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="verb", required=True)
    p = sub.add_parser("files")
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    for verb in ("ids", "idle", "smoke", "plant", "defect", "repair"):
        p = sub.add_parser(verb)
        p.add_argument("--expect-db", required=True)
        if verb in ("plant", "defect", "repair"):
            p.add_argument("--apply", action="store_true")
        if verb == "ids":
            p.add_argument("--names", nargs="+", required=True)
            p.add_argument("--out", type=Path, required=True)
        elif verb == "idle":
            p.add_argument("--wait-s", type=int, default=0)
        elif verb == "plant":
            p.add_argument("--derived", type=Path, required=True)
        elif verb == "defect":
            p.add_argument("--name", required=True)
        elif verb == "repair":
            p.add_argument("--snapshot", type=Path, required=True)
    for verb in ("login", "ask", "route-probe"):
        p = sub.add_parser(verb)
        p.add_argument("--api", required=True)
        p.add_argument("--cookie-file", type=Path, required=True)
        if verb == "ask":
            p.add_argument("--out", type=Path, required=True)
        elif verb == "route-probe":
            p.add_argument("--ids-file", type=Path, required=True)
    try:
        return run(ap.parse_args(argv))
    except SystemExit as why:
        if isinstance(why.code, str):
            print(why.code, file=sys.stderr)
            return 3
        raise


if __name__ == "__main__":
    raise SystemExit(main())
