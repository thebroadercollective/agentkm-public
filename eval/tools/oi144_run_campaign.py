#!/usr/bin/env python3
"""OI-144 A/B campaign runner — drives ONE arm-run of the 20-doc set (plan Task 6).

Authority: ``docs/plans/session-16/2026-07-28-oi144-scope-ab-plan.md`` — Task 6, the
"20-doc set" section (verbatim from instrumentation report §6.4) and §Global constraints.

    oi144_run_campaign.py --arm {v1,v1-scope} --run-tag <tag> \
        --out-dir docs/progress/session-16/oi144-ab/runs/<tag>/ \
        [--passes 6] [--concurrency 8] [--resume] [--dry-run]

One invocation = one replicate of one arm (the plan needs six: v1 ×3, v1-scope ×3). The
runner itself performs NO extraction and NO model call: it resolves the doc set, computes the
Tier-B scoping, partitions the docs into per-endpoint lanes and spawns one
``eval/tools/ab_extract_driver.py`` process per document.

CONCURRENCY INVARIANT (owner rule 2026-07-24, memory ``dgx-spark-8-concurrent-per-host-ceiling``;
driver ``HOST_STREAM_CAP``): **per-endpoint in-flight requests stay ≤ 8.**  Each
``[extraction].endpoints`` alias is one vLLM engine on one host.  The runner enforces the
ceiling structurally, not by hope:

  * docs are partitioned by ``ab_extract_driver.pin_endpoint(doc_sha256, endpoints)`` — the SAME
    function the driver subprocess uses to pin itself, so the lane a doc is scheduled in is
    provably the endpoint its requests go to (no ``--endpoint`` override is passed, which
    also keeps the driver manifest's ``pin_mechanism`` honest);
  * a lane runs its docs STRICTLY SEQUENTIALLY → at most ONE driver process per endpoint at
    any instant;
  * that one process fans out at most ``--concurrency`` (≤ 8, ceilinged by the driver) inside
    itself.
  ⇒ per-endpoint in-flight ≤ 1 × concurrency ≤ 8.  Lanes run in PARALLEL (one thread each)
  because they target DIFFERENT hosts.  Raising ``--concurrency`` above 8, or ever running two
  processes in one lane, breaks the invariant.

Live ``km`` is READ-ONLY here (plan §Global constraints): every connection is opened with
``postgresql_readonly=True`` and the runner only SELECTs.

Outputs, all under ``--out-dir``:

    <docslug>.jsonl          one driver output per document (the scorer's input)
    <docslug>.driver.log     that driver process's stdout+stderr
    campaign-manifest.json   the resolved plan: doc_ids, tiers, per-doc only_chunks
                             (Tier-B pole±2, PERSISTED for reproducibility), lanes, ordering
    campaign-log.jsonl       one append-per-doc record: wall-clock, exit, size, record count

Idempotence: a non-empty ``--out-dir`` is REFUSED unless ``--resume``, which skips every doc
whose ``<docslug>.jsonl`` already parses as a finished driver output (manifest + converged
records present).  Exit code is nonzero if ANY document failed.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import json
import math
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path

_REPO_BOOTSTRAP = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_BOOTSTRAP / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ab_extract_driver import HOST_STREAM_CAP, _ext_cfg, pin_endpoint  # noqa: E402

from km.claims.extract import ELIGIBLE_KINDS  # noqa: E402
from km.common.config import REPO_ROOT, effective_config, load_config  # noqa: E402
from km.common.db import get_engine  # noqa: E402

DRIVER = REPO_ROOT / "eval/tools/ab_extract_driver.py"
VENV_PYTHON = REPO_ROOT / ".venv/bin/python"

#: The 20-doc set — plan "The 20-doc set" section, filenames verbatim from instrumentation
#: report §6.4.  Tier A = family carriers (FULL doc), Tier B = oversize carriers scoped to
#: ``--only-chunks`` pole±2, Tier C = controls (FULL doc).  Documents are resolved BY FILENAME
#: against live ``km`` (§6.4's doc_id column is cross-checked, see ``resolve_doc_plans``);
#: a filename that does not resolve to exactly one ACTIVE document is a hard error.
CAMPAIGN_DOCS: tuple[tuple[str, str], ...] = (
    # --- Tier A (12, full doc) ---
    ("crypto_en_digital-signature-fips186-5.pdf", "A"),
    ("energy_ru_lng-market-q3-2025-seala.html", "A"),
    ("interim-clinical-considerations.pdf", "A"),
    ("Green_Book_chapter_Covid_14a_17_3_26.pdf", "A"),
    ("rfc793.mhtml", "A"),
    ("crypto_en_sha-fips180-4.pdf", "A"),
    ("Nicky-Romero-Kickstart-2-Manual.pdf", "A"),
    ("aiinference_layerskip-self-speculative.txt", "A"),
    ("2025–2026 COVID-19 Vaccination Guidance _ Covid _ CDC.mhtml", "A"),
    ("rfc791.mhtml", "A"),
    ("schumacher_en_1997-jerez-collision-villeneuve.html", "A"),
    ("crypto_en_rfc2104-hmac.pdf", "A"),
    # --- Tier B (3, --only-chunks = pole±2) ---
    ("Bitwig_Studio_User_Guide_en_53.pdf", "B"),
    ("crypto_en_aes-fips197.pdf", "B"),
    ("crypto_en_rfc8446-tls13.txt", "B"),
    # --- Tier C (5, controls, full doc) ---
    ("GOST-70177-22.pdf", "C"),
    ("crypto_en_rfc3447-rsa-pkcs1.txt", "C"),
    ("schumacher_en_mercedes-comeback.html", "C"),
    ("Linear_Algebra_Review.pdf", "C"),
    ("rfc768.mhtml", "C"),
)

TIER_B_FILENAMES: tuple[str, ...] = tuple(fn for fn, t in CAMPAIGN_DOCS if t == "B")

#: Instrumentation report §6.4 Tier-A doc_id column — a cross-check, NOT the source of truth.
#: The filename lookup governs; a mismatch means the corpus moved under the plan and the
#: campaign stops rather than silently measuring a different document.
TIER_A_EXPECTED_DOC_IDS: dict[str, str] = {
    "crypto_en_digital-signature-fips186-5.pdf": "2ad9d02c-6c1e-4eb6-b0c6-58819250952f",
    "energy_ru_lng-market-q3-2025-seala.html": "42610c32-f149-4947-82f2-c81a1b2e9f05",
    "interim-clinical-considerations.pdf": "53b6aad4-3774-4f11-bb2e-9dbcb4982263",
    "Green_Book_chapter_Covid_14a_17_3_26.pdf": "197693ad-546f-44f6-ad3a-ae082c630245",
    "rfc793.mhtml": "7c0aed6a-694f-4b1b-a527-2d83dd7f9164",
    "crypto_en_sha-fips180-4.pdf": "8b857b66-bfdf-4014-9629-caca8e703063",
    "Nicky-Romero-Kickstart-2-Manual.pdf": "b4936a0b-b3b9-4f7f-acf0-0bd54d157d22",
    "aiinference_layerskip-self-speculative.txt": "a93a73a7-d0af-46f2-8a5b-ba04a977e26d",
    "2025–2026 COVID-19 Vaccination Guidance _ Covid _ CDC.mhtml": (
        "5866bf5d-015c-451d-998c-46e8f661833c"
    ),
    "rfc791.mhtml": "02a48f88-70ce-4527-9c13-90d4b7f06200",
    "schumacher_en_1997-jerez-collision-villeneuve.html": "8bf8a720-8d27-4729-b6ed-e5f08eac6545",
    "crypto_en_rfc2104-hmac.pdf": "d9e22c34-d8b5-418b-ad65-c124103a9d8d",
}

#: Tier-B scoping radius: pole chunk ± N by ``km.chunks.seq`` within the document.
POLE_RADIUS = 2


def die(msg: str) -> None:
    print(f"FATAL: {msg}", file=sys.stderr, flush=True)
    raise SystemExit(2)


# --------------------------------------------------------------------------- plan model


@dataclasses.dataclass
class DocPlan:
    """One document's resolved execution plan."""

    filename: str
    doc_id: str
    #: OI-319 route (a): the document's CONTENT sha256. The LANE PIN is keyed on this, never on
    #: ``doc_id``, because a throwaway database re-mints doc_ids and would silently move a document
    #: to the other engine — breaking the binding "both arms of a document on the SAME engine".
    doc_sha256: str
    tier: str
    slug: str
    only_chunks: tuple[str, ...] | None
    pole_chunks: tuple[str, ...] | None
    n_eligible: int
    n_batches: int
    endpoint: str | None = None

    def as_dict(self) -> dict:
        return {
            "doc": self.filename,
            "doc_id": self.doc_id,
            "doc_sha256": self.doc_sha256,
            "tier": self.tier,
            "slug": self.slug,
            "lane": self.endpoint,
            "n_eligible_chunks": self.n_eligible,
            "batches_per_pass": self.n_batches,
            "only_chunks": list(self.only_chunks) if self.only_chunks else None,
            "pole_chunks": list(self.pole_chunks) if self.pole_chunks else None,
        }


def slugify(filename: str) -> str:
    """Filesystem-safe, ASCII, collision-checked output basename for a document.

    Filenames in the set carry en-dashes, spaces and underscores (the CDC mhtml has all
    three); the output path must not depend on shell quoting.  The extension is folded into
    the slug rather than dropped so ``rfc793.mhtml`` and a hypothetical ``rfc793.pdf`` stay
    distinct.  Uniqueness across :data:`CAMPAIGN_DOCS` is asserted at plan time.
    """
    s = filename.lower().replace("–", "-").replace("—", "-")
    s = re.sub(r"[^a-z0-9]+", "-", s.encode("ascii", "ignore").decode("ascii"))
    return s.strip("-")


def batches_per_pass(n_eligible: int, batch_max: int) -> int:
    """``ceil(eligible / batch_chunks_max)`` — the §6.4 "b/pass" column, and the LPT weight."""
    return int(math.ceil(n_eligible / batch_max)) if n_eligible else 0


# ----------------------------------------------------------------- Tier-B pole±2 scoping


def expand_pole_chunks(
    pole_chunk_ids, doc_chunks: list[dict], radius: int = POLE_RADIUS
) -> list[str]:
    """Expand hard-tension pole chunks by ±``radius`` in ``seq``, deduped, seq-ordered.

    ``doc_chunks`` is EVERY chunk row of the document (``chunk_id``, ``seq``, ``eligible``),
    seq-ascending.  The window is over the seq NUMBER LINE, not over row positions, so a
    document with sparse seq numbering does not silently pull in distant chunks; and it is
    clamped to the document because there is nothing outside it.  Ineligible neighbours are
    RETAINED — ``load_extract_doc`` (``extract.py:2189``) applies the eligibility predicate
    itself, and pre-trimming here would make the persisted ``only_chunks`` list a different
    object from the one the driver was given.
    """
    seq_by_id = {str(c["chunk_id"]): int(c["seq"]) for c in doc_chunks}
    wanted: set[int] = set()
    for cid in pole_chunk_ids:
        s = seq_by_id.get(str(cid))
        if s is None:
            raise ValueError(f"pole chunk {cid} is not in document (chunk_id not found)")
        wanted.update(range(s - radius, s + radius + 1))
    return [
        str(c["chunk_id"])
        for c in sorted(doc_chunks, key=lambda c: int(c["seq"]))
        if int(c["seq"]) in wanted
    ]


def count_eligible(chunk_ids, doc_chunks: list[dict]) -> int:
    """How many of ``chunk_ids`` the driver will actually extract (the batch-count basis)."""
    elig = {str(c["chunk_id"]) for c in doc_chunks if c.get("eligible")}
    return sum(1 for c in chunk_ids if str(c) in elig)


# --------------------------------------------------------------------------- lanes


def assign_lanes(plans: list[DocPlan], endpoints: list[str]) -> OrderedDict[str, list[DocPlan]]:
    """Partition ``plans`` across ``endpoints`` via the DRIVER's own :func:`pin_endpoint`.

    Delegation is the point (see the module docstring's invariant): re-deriving the pin here
    would let the two implementations drift and put two driver processes on one host.

    **OI-319 route (a):** the key is ``p.doc_sha256`` — the same CONTENT key the driver pins itself
    with. Keying the lane on ``doc_id`` while the driver keyed itself on the content sha would make
    the lane label and the actual engine disagree on a throwaway database, which is exactly the
    two-processes-on-one-engine failure this delegation exists to prevent.
    """
    lanes: OrderedDict[str, list[DocPlan]] = OrderedDict((e, []) for e in endpoints)
    for p in plans:
        p.endpoint = pin_endpoint(p.doc_sha256, endpoints)
        lanes[p.endpoint].append(p)
    for ep in lanes:
        lanes[ep] = order_lane(lanes[ep])
    return lanes


def order_lane(plans: list[DocPlan]) -> list[DocPlan]:
    """LPT (longest-processing-time first): largest batches-per-pass first, slug tie-break.

    A lane is sequential, so the makespan of the parallel pair is the slower lane; starting
    with the big documents keeps the tail short and deterministic across replicates.
    """
    return sorted(plans, key=lambda p: (-p.n_batches, p.slug))


# --------------------------------------------------------------------- output inspection


def count_records(path: Path) -> int:
    try:
        with path.open(encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    except OSError:
        return 0


def run_is_complete(path: Path, *, arm: str | None = None) -> bool:
    """True iff ``path`` is a FINISHED driver output — for the EXPECTED arm.

    The driver writes its whole file in one pass at the end (``emit_outputs``): manifest
    first, then ``chunk_pass``, then ``converged``, then ``gfail``.  Completeness is therefore
    "every line parses AND both the manifest and at least one converged record are present" —
    a converged record cannot exist unless the saturation loop ran to the end.  (Deviation
    from the spec's literal "final converged record": ``gfail`` records legitimately follow
    the converged block, so position is not a usable test; presence + full parse is.)

    Review M1: when ``arm`` is given, the manifest record's ``arm`` field must MATCH it —
    otherwise ``--resume`` pointed at another arm's out-dir would skip all 20 docs and then
    stamp a fresh campaign manifest claiming this arm over the other arm's data (one of six
    load-bearing replicates silently mislabeled).
    """
    if not path.exists() or path.stat().st_size == 0:
        return False
    saw_manifest = saw_converged = False
    try:
        with path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                kind = rec.get("record")
                if kind == "manifest":
                    if arm is not None and rec.get("arm") != arm:
                        return False
                    saw_manifest = True
                elif kind == "converged":
                    saw_converged = True
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return False
    return saw_manifest and saw_converged


def check_out_dir(out_dir: Path, *, resume: bool) -> None:
    """Idempotence guard: never silently overwrite a completed (or half-completed) arm-run."""
    if resume or not out_dir.exists():
        return
    if any(out_dir.iterdir()):
        die(
            f"--out-dir {out_dir} exists and is not empty. Pass --resume to continue that "
            "arm-run (complete per-doc outputs are skipped), or choose a fresh directory. "
            "Overwriting a measured run in place is never right."
        )


# --------------------------------------------------------------------- DB resolution


def _rows(conn, sql: str, **params):
    from sqlalchemy import text as sqltext

    return conn.execute(sqltext(sql), params).mappings().all()


def resolve_doc_plans(conn, *, batch_max: int) -> list[DocPlan]:
    """Resolve the 20-doc set from live ``km`` (READ-ONLY) into :class:`DocPlan` rows."""
    slugs = {fn: slugify(fn) for fn, _ in CAMPAIGN_DOCS}
    if len(set(slugs.values())) != len(slugs):
        die(f"slug collision in CAMPAIGN_DOCS: {sorted(slugs.values())}")

    names = [fn for fn, _ in CAMPAIGN_DOCS]
    found = _rows(
        conn,
        "SELECT doc_id::text AS doc_id, sha256, filename FROM km.documents"
        " WHERE filename = ANY(:fns) AND status = 'active'",
        fns=names,
    )
    by_name: dict[str, list[str]] = {}
    sha_by_doc: dict[str, str] = {}
    for r in found:
        by_name.setdefault(r["filename"], []).append(r["doc_id"])
        sha_by_doc[r["doc_id"]] = str(r["sha256"])

    problems = []
    for fn in names:
        hits = by_name.get(fn, [])
        if len(hits) != 1:
            problems.append(f"{fn!r} -> {len(hits)} active documents {hits}")
    if problems:
        die(
            "doc-set resolution failed (each filename must resolve to exactly ONE active "
            "document):\n  " + "\n  ".join(problems)
        )

    for fn, expected in TIER_A_EXPECTED_DOC_IDS.items():
        got = by_name[fn][0]
        if got != expected:
            die(
                f"doc_id cross-check FAILED for {fn!r}: live km has {got}, instrumentation "
                f"report §6.4 pinned {expected}. The corpus moved under the plan — re-derive "
                "the doc set before measuring."
            )

    ids = [by_name[fn][0] for fn in names]
    elig_rows = _rows(
        conn,
        "SELECT doc_id::text AS doc_id, count(*) AS n FROM km.chunks"
        " WHERE doc_id = ANY(CAST(:ids AS uuid[])) AND kind = ANY(:kinds) AND NOT quoted"
        " AND extract_eligible AND retrievable GROUP BY 1",
        ids=ids,
        kinds=list(ELIGIBLE_KINDS),
    )
    elig_by_doc = {r["doc_id"]: int(r["n"]) for r in elig_rows}

    plans: list[DocPlan] = []
    for fn, tier in CAMPAIGN_DOCS:
        doc_id = by_name[fn][0]
        only_chunks: tuple[str, ...] | None = None
        poles: tuple[str, ...] | None = None
        n_eligible = elig_by_doc.get(doc_id, 0)
        if tier == "B":
            poles_l, only_l, n_eligible = tier_b_only_chunks(conn, doc_id)
            poles, only_chunks = tuple(poles_l), tuple(only_l)
            if not only_chunks:
                die(f"Tier-B doc {fn!r} resolved to ZERO only_chunks — refusing to run it full")
        if n_eligible == 0:
            die(f"{fn!r} ({doc_id}) has 0 eligible chunks — the driver would exit as ineligible")
        plans.append(
            DocPlan(
                filename=fn,
                doc_id=doc_id,
                doc_sha256=sha_by_doc[doc_id],
                tier=tier,
                slug=slugs[fn],
                only_chunks=only_chunks,
                pole_chunks=poles,
                n_eligible=n_eligible,
                n_batches=batches_per_pass(n_eligible, batch_max),
            )
        )
    return plans


def tier_b_only_chunks(conn, doc_id: str) -> tuple[list[str], list[str], int]:
    """Compute a Tier-B document's ``--only-chunks`` set from live ``km``.

    Pole claims of LIFETIME (``dismissed_spurious`` NOT filtered — the plan's denominator is
    the lifetime hard census) ``ttype='hard'`` tensions whose pole claim sits in this doc,
    expanded ±2 by ``km.chunks.seq``.  ``km.tensions.pole_claims`` is a ``text[]``, so the
    join is ``claims.claim_id = ANY(t.pole_claims)`` — the same join
    ``docs/progress/session-16/export_smoke_baselines.py`` uses for the human-audit export.

    Returns ``(pole_chunk_ids, only_chunk_ids, n_eligible_in_only)``.
    """
    poles = _rows(
        conn,
        "SELECT DISTINCT ch.chunk_id::text AS chunk_id, ch.seq AS seq"
        " FROM km.tensions t"
        " JOIN km.claims c ON c.claim_id = ANY(t.pole_claims)"
        " JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
        " WHERE t.ttype = 'hard' AND ch.doc_id = CAST(:d AS uuid)"
        " ORDER BY ch.seq",
        d=doc_id,
    )
    doc_chunks = [
        dict(r)
        for r in _rows(
            conn,
            "SELECT chunk_id::text AS chunk_id, seq,"
            " (kind = ANY(:kinds) AND NOT quoted AND extract_eligible AND retrievable)"
            "  AS eligible"
            " FROM km.chunks WHERE doc_id = CAST(:d AS uuid) ORDER BY seq",
            d=doc_id,
            kinds=list(ELIGIBLE_KINDS),
        )
    ]
    pole_ids = [r["chunk_id"] for r in poles]
    only = expand_pole_chunks(pole_ids, doc_chunks)
    return pole_ids, only, count_eligible(only, doc_chunks)


# --------------------------------------------------------------------------- execution


def driver_command(
    plan: DocPlan, *, arm: str, run_tag: str, passes: int, concurrency: int, out_dir: Path
) -> list[str]:
    """The per-document driver invocation.

    No ``--endpoint`` is passed: the driver pins itself with the same :func:`pin_endpoint` this
    runner used for the lane, **on the same key** — the document's CONTENT sha (OI-319 route (a)) —
    so the lane label and the engine the driver actually uses can never disagree. The mechanism is
    recorded in the driver's own manifest as ``sha256(doc_sha256)[:8] % n_endpoints``.
    """
    cmd = [
        str(VENV_PYTHON),
        str(DRIVER),
        "--arm",
        arm,
        "--doc",
        plan.doc_id,
        "--passes",
        str(passes),
        "--concurrency",
        str(concurrency),
        "--run-tag",
        run_tag,
        "--out",
        str(out_dir / f"{plan.slug}.jsonl"),
    ]
    if plan.only_chunks:
        cmd += ["--only-chunks", ",".join(plan.only_chunks)]
    return cmd


def _append_log(log_path: Path, rec: dict, lock) -> None:
    with lock:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def run_one_doc(
    plan: DocPlan,
    *,
    arm: str,
    run_tag: str,
    passes: int,
    concurrency: int,
    out_dir: Path,
    resume: bool,
    log_path: Path,
    lock,
) -> dict:
    """Run (or skip) ONE document; never raises — a failure is a record, not an abort."""
    out_jsonl = out_dir / f"{plan.slug}.jsonl"
    base = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "run_tag": run_tag,
        "arm": arm,
        "doc": plan.filename,
        "doc_id": plan.doc_id,
        "slug": plan.slug,
        "tier": plan.tier,
        "lane": plan.endpoint,
    }
    if resume and run_is_complete(out_jsonl, arm=arm):
        rec = {
            **base,
            "status": "skipped",
            "seconds": 0.0,
            "exit": 0,
            "jsonl_bytes": out_jsonl.stat().st_size,
            "records": count_records(out_jsonl),
        }
        print(f"[{plan.endpoint}] SKIP  {plan.slug} (complete)", flush=True)
        _append_log(log_path, rec, lock)
        return rec

    cmd = driver_command(
        plan, arm=arm, run_tag=run_tag, passes=passes, concurrency=concurrency, out_dir=out_dir
    )
    drv_log = out_dir / f"{plan.slug}.driver.log"
    print(f"[{plan.endpoint}] START {plan.slug} ({plan.n_batches} b/pass)", flush=True)
    t0 = time.monotonic()
    exit_code: int
    try:
        with drv_log.open("w", encoding="utf-8") as lf:
            proc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, check=False)
        exit_code = int(proc.returncode)
    except Exception as exc:  # noqa: BLE001 - a spawn failure must not kill the lane
        exit_code = -1
        base["error"] = f"{type(exc).__name__}: {exc}"
    seconds = round(time.monotonic() - t0, 1)

    complete = run_is_complete(out_jsonl, arm=arm)
    # A 0 exit with an unusable JSONL is a failure: the scorer would silently read a stub.
    status = "ok" if (exit_code == 0 and complete) else "failed"
    rec = {
        **base,
        "status": status,
        "seconds": seconds,
        "exit": exit_code,
        "jsonl_bytes": out_jsonl.stat().st_size if out_jsonl.exists() else 0,
        "records": count_records(out_jsonl),
        "output_complete": complete,
        "driver_log": drv_log.name,
    }
    print(
        f"[{plan.endpoint}] {status.upper():5s} {plan.slug} "
        f"{seconds}s exit={exit_code} records={rec['records']}",
        flush=True,
    )
    _append_log(log_path, rec, lock)
    return rec


def _print_plan(lanes, *, arm, run_tag, passes, concurrency, out_dir, header) -> None:
    print(f"\n{header}")
    print(
        f"  arm={arm} run-tag={run_tag} passes={passes} concurrency={concurrency}\n"
        f"  out-dir={out_dir}"
    )
    total_b = 0
    for ep, members in lanes.items():
        lane_b = sum(p.n_batches for p in members)
        total_b += lane_b
        print(
            f"\n  LANE {ep}: {len(members)} docs, {lane_b} batches/pass "
            f"({lane_b * passes} batches this run)"
        )
        for i, p in enumerate(members, 1):
            oc = f"  only_chunks={len(p.only_chunks)}" if p.only_chunks else ""
            pc = f" (poles={len(p.pole_chunks)})" if p.pole_chunks else ""
            print(
                f"    {i:2d}. [{p.tier}] {p.filename}\n"
                f"        doc_id={p.doc_id}  elig={p.n_eligible}  b/pass={p.n_batches}{oc}{pc}"
            )
    print(
        f"\n  TOTAL: {sum(len(m) for m in lanes.values())} docs, {total_b} batches/pass, "
        f"{total_b * passes} batches this arm-run"
    )
    print(
        f"  invariant: 1 driver process per lane × concurrency {concurrency} "
        f"<= {HOST_STREAM_CAP} in flight per endpoint/host"
    )


def execute_campaign(
    plans: list[DocPlan],
    *,
    arm: str,
    run_tag: str,
    passes: int,
    concurrency: int,
    out_dir: Path,
    resume: bool = False,
    dry_run: bool = False,
    endpoints: list[str] | None = None,
) -> int:
    """Run every lane in parallel, each lane sequentially.  Returns the process exit code."""
    # Seeded from ``endpoints`` (when known) so an EMPTY lane is still printed — a lane that
    # got no documents is a real, reportable imbalance, not something to hide.
    lanes: OrderedDict[str, list[DocPlan]] = OrderedDict((e, []) for e in (endpoints or ()))
    for p in plans:
        lanes.setdefault(p.endpoint, []).append(p)
    for ep in lanes:
        lanes[ep] = order_lane(lanes[ep])

    if dry_run:
        _print_plan(
            lanes,
            arm=arm,
            run_tag=run_tag,
            passes=passes,
            concurrency=concurrency,
            out_dir=out_dir,
            header="=== DRY RUN — execution plan (nothing was run, nothing was written) ===",
        )
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "run_tag": run_tag,
        "arm": arm,
        "passes": passes,
        "concurrency": concurrency,
        "endpoints": list(endpoints) if endpoints else list(lanes),
        "host_stream_cap": HOST_STREAM_CAP,
        "pole_radius": POLE_RADIUS,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "driver": str(DRIVER.relative_to(REPO_ROOT))
        if DRIVER.is_relative_to(REPO_ROOT)
        else str(DRIVER),
        "lanes": {ep: [p.slug for p in members] for ep, members in lanes.items()},
        "docs": [p.as_dict() for p in plans],
    }
    (out_dir / "campaign-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    log_path = out_dir / "campaign-log.jsonl"
    lock = threading.Lock()

    _print_plan(
        lanes,
        arm=arm,
        run_tag=run_tag,
        passes=passes,
        concurrency=concurrency,
        out_dir=out_dir,
        header="=== CAMPAIGN START ===",
    )

    def run_lane(members: list[DocPlan]) -> list[dict]:
        # SEQUENTIAL by contract: one driver process per endpoint at a time (see invariant).
        return [
            run_one_doc(
                p,
                arm=arm,
                run_tag=run_tag,
                passes=passes,
                concurrency=concurrency,
                out_dir=out_dir,
                resume=resume,
                log_path=log_path,
                lock=lock,
            )
            for p in members
        ]

    t0 = time.monotonic()
    results: dict[str, list[dict]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(lanes))) as pool:
        futs = {pool.submit(run_lane, members): ep for ep, members in lanes.items()}
        for fut in concurrent.futures.as_completed(futs):
            results[futs[fut]] = fut.result()
    wall = round(time.monotonic() - t0, 1)

    flat = [r for rs in results.values() for r in rs]
    ok = [r for r in flat if r["status"] == "ok"]
    skipped = [r for r in flat if r["status"] == "skipped"]
    failed = [r for r in flat if r["status"] == "failed"]
    print("\n=== CAMPAIGN SUMMARY ===")
    print(
        f"  arm={arm} run-tag={run_tag}  docs: {len(ok)} ok / {len(skipped)} skipped / "
        f"{len(failed)} failed (of {len(flat)})"
    )
    for ep in lanes:
        rs = results.get(ep, [])
        print(f"  lane {ep}: {len(rs)} docs, {round(sum(r['seconds'] for r in rs), 1)}s of work")
    print(f"  total wall-clock: {wall}s ({round(wall / 3600, 2)} h)")
    if failed:
        detail = ", ".join(f"{r['slug']} (exit {r['exit']})" for r in failed)
        print(f"  FAILED: {detail}")
    print(f"  log: {log_path}")
    return 1 if failed else 0


# --------------------------------------------------------------------------- CLI


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="OI-144 A/B campaign runner — one arm-run over the 20-doc set"
    )
    ap.add_argument("--arm", required=True, choices=("v1", "v1-scope"), help="prompt arm")
    ap.add_argument("--run-tag", required=True, help="replicate label, e.g. v1-r1")
    ap.add_argument("--out-dir", required=True, help="directory for this arm-run's artifacts")
    ap.add_argument(
        "--passes",
        type=int,
        default=6,
        help="PINNED at 6 for every measured run (plan review C1); lower only for shakedowns",
    )
    ap.add_argument(
        "--concurrency",
        type=int,
        default=8,
        help=f"within-document fan-out inside ONE driver process. Ceiling {HOST_STREAM_CAP} "
        "(owner per-host rule); a lane never runs two processes, so this IS the per-host width",
    )
    ap.add_argument("--resume", action="store_true", help="continue an existing --out-dir")
    ap.add_argument("--dry-run", action="store_true", help="resolve + print the plan, run nothing")
    args = ap.parse_args(argv)

    if args.passes < 1:
        die(f"--passes must be >= 1, got {args.passes}")
    if not 1 <= args.concurrency <= HOST_STREAM_CAP:
        die(
            f"--concurrency must be in 1..{HOST_STREAM_CAP} (owner per-host ceiling); "
            f"got {args.concurrency}"
        )
    if args.passes != 6:
        print(
            f"WARNING: --passes {args.passes} != 6. Measured runs are PINNED at 6 "
            "(plan review C1); this run is a shakedown, not a replicate.",
            file=sys.stderr,
        )

    out_dir = Path(args.out_dir).resolve()
    if not args.dry_run:
        check_out_dir(out_dir, resume=args.resume)
    if not VENV_PYTHON.exists():
        die(f"interpreter not found: {VENV_PYTHON}")
    if not DRIVER.exists():
        die(f"driver not found: {DRIVER}")

    cfg = load_config()
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.connect().execution_options(postgresql_readonly=True) as conn:
        eff = effective_config(conn, cfg.toml)
        ext = _ext_cfg(dataclasses.replace(cfg, toml=eff))
        endpoints = list(ext.get("endpoints") or []) or [str(ext["endpoint"])]
        batch_max = int(ext.get("batch_chunks_max") or 4)
        plans = resolve_doc_plans(conn, batch_max=batch_max)

    lanes = assign_lanes(plans, endpoints)
    ordered = [p for members in lanes.values() for p in members]
    return execute_campaign(
        ordered,
        arm=args.arm,
        run_tag=args.run_tag,
        passes=args.passes,
        concurrency=args.concurrency,
        out_dir=out_dir,
        resume=args.resume,
        dry_run=args.dry_run,
        endpoints=endpoints,
    )


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:  # pragma: no cover
        print("\ninterrupted", file=sys.stderr)
        raise SystemExit(130) from None
