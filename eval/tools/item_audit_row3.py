"""item_audit_row3 — the eval/tools COPY (session 130, lane CSBUILD) of the card's item audit
eval/reports/session-130/card3/probes/item_audit.py (PLAN-r5 Row 3-4c), wired as the REFUSING GATE before any spend.
Store / gold / movable_recomputed / item_checks / pack_checks / meta_pack are BYTE-IDENTICAL to the probe's
(tests/unit/eval_tools/test_item_audit_row3_tool.py) EXCEPT the per-work cap: CAP 24 by owner R-130-17 (card PLAN-r6), with
pack_checks' message and meta_pack's over-cap work made CAP-relative (the registered difference, pinned by that test). ADDITIONS:
  --record <path>   writes the gate record (verdict, the pack's and the lists' sha256, this file's sha256, counts only);
                    ``require_pass(record, pack)`` is what the capture driver (cs3_capture), the label draw (cs3_labels)
                    and the PREREG-A builder call first — no PASS record of THESE pack bytes, no spend;
  --manifest <path> enables I7 (the gold frame): every grade >= 2 judgment carries ``doc`` = the manifest path of its
                    document, because the pinned scorer matches capture chunks to gold by ``doc``. Without --manifest the
                    verdict is REFUSE (Row 4 always passes it);
  --class-keys <json> enables I3b: every item's frozen `class` equals the 4b key cs3_arms classkey computed on the AA store
                    (Fable csbuild r1 MINOR-1; I3 alone is membership only). Without it the verdict is REFUSE.
The card probe's original header follows.

ITEM AUDIT I1-I6 (session 130, lane CARD3B; folds Fable card3 r1 MINOR-4): the zero-model-cost audit of codesplit Row 3's
authored pack (PLAN-r5 Row 3-4c). Any failure REFUSES PREREG-A (exit 30) until the item is re-authored. Prints COUNTS only.

PACK SCHEMA OF RECORD (one JSON object per line; 4a must emit it):
  id, pair "<query lang>-<evidence lang>", class (the frozen 4b key: P1 | P2 | P3), work (the P12 work key of the anchor),
  q_prose (bool: a prose-intent question), kw0_movable (bool, the authored flag), judgments: [{doc_id (uuid), char_start,
  char_end, grade, need_group, need_kind (code | prose), quote (the verbatim canon slice)}].
INPUTS: --lists (c2_corpus_r5.py --lists-out on the CLONE: the affected set, its gated A1-A4 failures, every affected
  document's large-fence spans); the AA store = --dsn (read ONLY: one REPEATABLE READ READ ONLY transaction, SET LOCAL
  statement_timeout '30s', current_database() asserted == --expect-db; chunks and documents by doc_id, index-backed);
  canon read verbatim (km.common.spanmap.read_canon_file).
CHECKS
  I1 every grade >= 2 judgment resolves VERBATIM in canon (0 <= start < end <= len, canon[start:end] == quote) and overlaps
     >= 1 retrievable non-marker AA-store chunk of its document;
  I2 no judgment's document is a gated A1-A4 failure of the clone's c2 re-run;
  I3 class in {P1, P2, P3};
  I4 strata: per-pair counts EXACTLY the PLAN's (en-en 180, en-zh/en-es/en-ru 60, zh-zh/es-es/ru-ru 60, zh-en/es-en/ru-en 30);
     per-work cap CAP (24 by owner R-130-17; the r5 card probe's 8 was infeasible, F-CSAUTHOR-1); q_prose share >= 0.25 in
     every class;
  I5 the kw0_movable flag equals its recomputation (a CODE need-group exists and every grade >= 2 code judgment lies inside one
     large fence of an affected document) and the P1 movable count >= 144;
  I6 movable share (questions with >= 1 grade >= 2 judgment in an affected document) printed and >= 0.50.
--demo: no pack; constructs a known-good item and four known-bad items from a REAL affected document of the store (span from a
  real large fence, its verbatim slice held in memory only), runs I1-I3 + I5's flag check on each, and runs I4-I6 on three
  constructed metadata packs (630 rows: one meeting every bar, one breaching the per-work cap, one at movable share 0.40).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from km.common.config import load_config
from km.common.spanmap import canon_paths, read_canon_file

NEED = {
    "en-en": 180,
    "en-zh": 60,
    "en-es": 60,
    "en-ru": 60,
    "zh-zh": 60,
    "es-es": 60,
    "ru-ru": 60,
    "zh-en": 30,
    "es-en": 30,
    "ru-en": 30,
}
#: CAP: owner R-130-17 "Raise the cap to 24" (lane CSAUTHOR F-CSAUTHOR-1: at 8 per work over the whole pack the corpus's 79
#: distinct works cannot hold 630 questions — eval/reports/session-130/csauthor/probes/p01_frontier.out); cs3_author.CAP follows
CAP, Q_PROSE_MIN, KW0_MIN, MOVABLE_MIN = 24, 0.25, 144, 0.50
CHUNKS_SQL = (
    "SELECT char_start, char_end, retrievable, graphic_dropped FROM km.chunks"
    " WHERE doc_id = CAST(:d AS uuid) ORDER BY seq"
)
DOC_SQL = "SELECT sha256 FROM km.documents WHERE doc_id = CAST(:d AS uuid)"


class Store:
    """The AA store + canon, read-only, cached per document."""

    def __init__(self, conn: Connection, derived: Path) -> None:
        self.conn, self.derived = conn, derived
        self._canon: dict[str, str | None] = {}
        self._chunks: dict[str, list[tuple[int, int]]] = {}

    def canon(self, doc_id: str) -> str | None:
        if doc_id not in self._canon:
            sha = self.conn.execute(text(DOC_SQL), {"d": doc_id}).scalar_one_or_none()
            path = canon_paths(self.derived, str(sha))[0] if sha else None
            self._canon[doc_id] = read_canon_file(path) if path and path.exists() else None
        return self._canon[doc_id]

    def chunks(self, doc_id: str) -> list[tuple[int, int]]:
        if doc_id not in self._chunks:
            rows = self.conn.execute(text(CHUNKS_SQL), {"d": doc_id}).mappings().all()
            self._chunks[doc_id] = [
                (int(r["char_start"]), int(r["char_end"]))
                for r in rows
                if r["retrievable"] and not r["graphic_dropped"]
            ]
        return self._chunks[doc_id]


def gold(item: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [j for j in item.get("judgments", []) if int(j.get("grade", 0)) >= 2]


def movable_recomputed(item: Mapping[str, Any], big: Mapping[str, Sequence[Sequence[int]]]) -> bool:
    code = [j for j in gold(item) if j.get("need_kind") == "code"]
    return bool(code) and all(
        any(
            int(s) <= int(j["char_start"]) and int(j["char_end"]) <= int(e)
            for s, e in big.get(str(j["doc_id"]), [])
        )
        for j in code
    )


def item_checks(item: Mapping[str, Any], store: Store, lists: Mapping[str, Any]) -> list[str]:
    bad: list[str] = []
    g = gold(item)
    if not g:
        bad.append("I1(no grade >= 2 judgment)")
    for j in g:
        d = str(j.get("doc_id"))
        canon = store.canon(d)
        cs, ce = int(j["char_start"]), int(j["char_end"])
        if canon is None or not (0 <= cs < ce <= len(canon)) or canon[cs:ce] != j.get("quote"):
            bad.append("I1(span not verbatim in canon)")
            break
        if not any(max(cs, s) < min(ce, e) for s, e in store.chunks(d)):
            bad.append("I1(span overlaps no retrievable AA chunk)")
            break
    if any(str(j.get("doc_id")) in set(lists["fail"]) for j in g):
        bad.append("I2(anchor is an A1-A4 failure)")
    if item.get("class") not in ("P1", "P2", "P3"):
        bad.append("I3(class key outside P1/P2/P3)")
    if bool(item.get("kw0_movable")) != movable_recomputed(item, lists["big"]):
        bad.append("I5(kw0_movable flag != recomputed)")
    return bad


def pack_checks(items: Sequence[Mapping[str, Any]], affected: set[str]) -> tuple[list[str], str]:
    bad: list[str] = []
    pairs = Counter(str(i.get("pair")) for i in items)
    if dict(pairs) != NEED:
        bad.append("I4(strata counts != the PLAN's)")
    works = Counter(str(i.get("work")) for i in items)
    if works and max(works.values()) > CAP:
        bad.append(f"I4(per-work cap {CAP} exceeded)")
    by_cls: dict[str, list[bool]] = defaultdict(list)
    for i in items:
        by_cls[str(i.get("class"))].append(bool(i.get("q_prose")))
    if any(sum(v) / len(v) < Q_PROSE_MIN for v in by_cls.values()):
        bad.append("I4(q_prose share < 0.25 in a class)")
    n_mov = sum(1 for i in items if i.get("class") == "P1" and i.get("kw0_movable"))
    if n_mov < KW0_MIN:
        bad.append("I5(P1 kw0-movable < 144)")
    share = sum(1 for i in items if any(str(j.get("doc_id")) in affected for j in gold(i))) / max(
        1, len(items)
    )
    if share < MOVABLE_MIN:
        bad.append("I6(movable share < 0.50)")
    # NIT-4 (Fable card3 r1): the KW0-movable set's en share BY WORK, printed (239 of 409 large fences sit in 2 works)
    mov_en = Counter(
        str(i.get("work"))
        for i in items
        if i.get("class") == "P1" and i.get("kw0_movable") and str(i.get("pair")) == "en-en"
    )
    top2 = sum(c for _w, c in mov_en.most_common(2))
    return bad, (
        f"n {len(items)} | P1 kw0-movable {n_mov} | movable share {share:.3f} | en-en kw0-movable"
        f" {sum(mov_en.values())} over {len(mov_en)} works, top-2 works {top2}"
    )


def connect(dsn: str, expect: str) -> Connection:
    eng = create_engine(dsn.replace("postgresql://", "postgresql+psycopg://", 1))
    conn = eng.connect()
    conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.exec_driver_sql("SET LOCAL statement_timeout = '30s'")
    assert conn.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
    assert conn.execute(text("SELECT current_database()")).scalar_one() == expect
    return conn


def meta_pack(affected: Sequence[str], movable_share: float, overcap: bool) -> list[dict[str, Any]]:
    """A constructed 630-row metadata pack for I4-I6 (no canon: those checks read metadata only)."""
    rows: list[dict[str, Any]] = []
    n = 0
    for pair, k in NEED.items():
        ql, _, ev = pair.partition("-")
        cls = "P1" if ql == "en" else ("P3" if ev == "en" else "P2")
        for i in range(k):
            anchored = (n % 100) < movable_share * 100
            doc = (
                affected[n % len(affected)] if anchored else "00000000-0000-0000-0000-000000000000"
            )
            rows.append(
                {
                    "pair": pair,
                    "class": cls,
                    "work": "w0" if overcap and n < CAP + 1 else f"w{n // 8 + 1}",
                    "q_prose": i % 4 == 0,
                    "kw0_movable": cls == "P1" and i % 2 == 0,
                    "judgments": [{"doc_id": doc, "grade": 2}],
                }
            )
            n += 1
    return rows


def demo(store: Store, lists: dict[str, Any]) -> int:
    good_doc = next(d for d in lists["affected"] if d not in set(lists["fail"]) and lists["big"][d])
    s, e = (int(x) for x in lists["big"][good_doc][0])
    canon = store.canon(good_doc)
    assert canon is not None
    base: dict[str, Any] = {
        "id": "demo",
        "pair": "en-en",
        "class": "P1",
        "work": "w-demo",
        "q_prose": False,
        "kw0_movable": True,
        "judgments": [
            {
                "doc_id": good_doc,
                "char_start": s,
                "char_end": e,
                "grade": 3,
                "need_group": "g1",
                "need_kind": "code",
                "quote": canon[s:e],
            }
        ],
    }

    def variant(**kw: Any) -> dict[str, Any]:
        v = json.loads(json.dumps(base))
        v["judgments"][0].update(kw.pop("j", {}))
        v.update(kw)
        return v

    cases: list[tuple[str, dict[str, Any]]] = [
        ("known-good (a real large fence of a passing affected document)", base),
        (
            "known-bad span not in canon (end beyond canon)",
            variant(j={"char_end": len(canon) + 10}),
        ),
        (
            "known-bad quote not verbatim (slice shifted by 1)",
            variant(j={"quote": canon[s + 1 : e + 1]}),
        ),
        ("known-bad class key outside P1/P2/P3", variant(**{"class": "P4"})),
        ("known-bad kw0_movable flag wrong (prose need)", variant(j={"need_kind": "prose"})),
    ]
    if lists["fail"]:
        fd = lists["fail"][0]
        fc = store.canon(fd) or ""
        fs, fe = (int(x) for x in (lists["big"][fd][0] if lists["big"].get(fd) else (0, 1)))
        cases.append(
            (
                "known-bad anchor is a gated A1-A4 failure",
                variant(j={"doc_id": fd, "char_start": fs, "char_end": fe, "quote": fc[fs:fe]}),
            )
        )
    for label, item in cases:
        bad = item_checks(item, store, lists)
        print(f"DEMO-ITEM {label}: {'PASS' if not bad else 'REFUSE ' + ', '.join(bad)}")
    aff = lists["affected"]
    for label, pack in (
        ("known-good metadata pack (every bar met)", meta_pack(aff, 0.60, False)),
        (f"known-bad metadata pack (one work of {CAP + 1})", meta_pack(aff, 0.60, True)),
        ("known-bad metadata pack (movable share below 0.50)", meta_pack(aff, 0.40, False)),
    ):
        bad, summ = pack_checks(pack, set(aff))
        print(f"DEMO-PACK {label}: {summ} -> {'PASS' if not bad else 'REFUSE ' + ', '.join(bad)}")
    return 0


class AuditRefused(RuntimeError):
    """No PASS item-audit record of THIS pack exists: nothing that spends (a capture, a label draw, PREREG-A) may start."""


def sha256_file(path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class FrameStore(Store):
    """``Store`` (byte-identical to the card's) plus the document's sha256, for I7."""

    def sha(self, doc_id: str) -> str | None:
        got = self.conn.execute(text(DOC_SQL), {"d": doc_id}).scalar_one_or_none()
        return None if got is None else str(got)


def manifest_paths(manifest: Path) -> dict[str, str]:
    """sha256 -> the manifest path (rp_capture's gold frame: a capture chunk's ``doc``)."""
    body = json.loads(Path(manifest).read_text(encoding="utf-8"))
    return {str(e["sha256"]): str(e.get("path")) for e in body.get("files", []) if e.get("sha256")}


def frame_checks(item: Mapping[str, Any], store: Any, by_sha: Mapping[str, str]) -> list[str]:
    """I7 (CSBUILD addition, PREREG-A text): every grade >= 2 judgment carries ``doc`` = the manifest path of its document.
    The pinned scorer matches a capture chunk to a gold unit by ``doc`` (rp_readings `_overlaps`), never by doc_id, so a
    judgment without the path, or with another document's, can never be hit: every arm would read it as a miss."""
    for j in gold(item):
        if not j.get("doc"):
            return ["I7(judgment without its doc path)"]
        sha = store.sha(str(j.get("doc_id")))
        if sha is None or by_sha.get(sha) != j.get("doc"):
            return ["I7(doc path != the manifest path of its document)"]
    return []


def duplicate_id_checks(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """I8 (lane CSAUTHOR, Fable csauthor-diag MAJOR-1): every pack item is a DISTINCT question id — a selection bug once put one
    qid on two roles, and I1-I7 count rows, never ids."""
    dup = len(items) - len({str(i.get("id")) for i in items})
    return [f"I8(duplicate question ids: {dup})"] if dup else []


def class_key_checks(item: Mapping[str, Any], keys: Mapping[str, str]) -> list[str]:
    """I3b (Fable csbuild r1 MINOR-1; an addition to the card's I3, which is membership only): the item's frozen `class`
    equals the 4b class key computed ONCE on the AA store (cs3_arms classkey's JSON {qid: P1|P2|P3}). A mis-folded or stale
    class column would otherwise pass the gate and silently move questions between the P1 / P2 / P3 populations."""
    key = keys.get(str(item.get("id")))
    if key is None:
        return ["I3b(no AA-store class key for the item)"]
    return [] if item.get("class") == key else ["I3b(class != the AA-store class key)"]


def write_record(
    path: Path,
    *,
    verdict: str,
    pack: Path,
    lists: Path,
    expect_db: str,
    counts: Mapping[str, Any],
) -> None:
    """The gate's record (counts only; no id, no text): what ``require_pass`` reads."""
    body = {
        "schema": "cs3-item-audit-v1",
        "verdict": verdict,
        "pack_sha256": sha256_file(pack),
        "lists_sha256": sha256_file(lists),
        "expect_db": expect_db,
        "item_audit_sha256": sha256_file(Path(__file__)),
        "counts": dict(counts),
    }
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(body, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def require_pass(record: Path, pack: Path) -> dict[str, Any]:
    """The REFUSING GATE before any spend: a PASS record whose pack sha256 equals ``pack``'s bytes, else AuditRefused."""
    if not Path(record).is_file():
        raise AuditRefused(
            f"no item-audit record at {record}: run item_audit_row3.py --record first"
        )
    body = json.loads(Path(record).read_text(encoding="utf-8"))
    if body.get("verdict") != "PASS":
        raise AuditRefused(
            f"the item audit reads {body.get('verdict')!r} (REFUSE): re-author the failing items"
        )
    if body.get("pack_sha256") != sha256_file(pack):
        raise AuditRefused(
            "the pack's sha256 differs from the audited pack's: re-run the item audit on these bytes"
        )
    return body


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--lists", required=True, help="c2_corpus_r5.py --lists-out JSON (local-only)")
    ap.add_argument("--pack", default="", help="the authored pack (JSONL, schema above)")
    ap.add_argument("--expect-db", default="km_codesplit")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument(
        "--record", default="", help="write the gate record (counts + the pack's sha256) here"
    )
    ap.add_argument(
        "--manifest",
        default="",
        help="the promoted run manifest: enables I7 (the gold frame); Row 4 always passes it",
    )
    ap.add_argument(
        "--class-keys",
        default="",
        help="cs3_arms classkey's JSON {qid: class}: enables I3b (the frozen class == the AA-store key); Row 4 always passes it",
    )
    args = ap.parse_args(argv)
    cfg = load_config()
    dsn = cfg.database_url
    assert dsn is not None
    derived = Path(cfg.toml.get("paths", {}).get("derived", "/srv/km/derived"))
    lists: dict[str, Any] = json.loads(Path(args.lists).read_text(encoding="utf-8"))
    conn = connect(dsn, args.expect_db)
    try:
        store = FrameStore(conn, derived)
        print(
            f"lists: affected {len(lists['affected'])} | gated failures {len(lists['fail'])} | db {args.expect_db} READ ONLY"
        )
        if args.demo:
            return demo(store, lists)
        items = [
            json.loads(ln)
            for ln in Path(args.pack).read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        by_sha = manifest_paths(Path(args.manifest)) if args.manifest else None
        keys = (
            json.loads(Path(args.class_keys).read_text(encoding="utf-8"))
            if args.class_keys
            else None
        )
        per: Counter[str] = Counter()
        n_bad = 0
        for it in items:
            b = item_checks(it, store, lists)
            if by_sha is not None:
                b = b + frame_checks(it, store, by_sha)
            if keys is not None:
                b = b + class_key_checks(it, keys)
            n_bad += bool(b)
            per.update(b)
        pbad, summ = pack_checks(items, set(lists["affected"]))
        pbad = [*pbad, *duplicate_id_checks(items)]
        print(f"items {len(items)} | failing items {n_bad} | by check {dict(sorted(per.items()))}")
        print(f"pack: {summ} | pack-level failures {pbad or 'none'}")
        print(
            f"I7 gold frame: {'checked' if by_sha is not None else 'NOT checked (no --manifest)'}"
        )
        print(
            f"I3b class key vs the AA store: {'checked' if keys is not None else 'NOT checked (no --class-keys)'}"
        )
        ok = n_bad == 0 and not pbad and by_sha is not None and keys is not None
        print(
            f"ITEM-AUDIT VERDICT: {'PASS (PREREG-A may be tagged)' if ok else 'REFUSE (PREREG-A not tagged)'}"
        )
        if args.record:
            write_record(
                Path(args.record),
                verdict="PASS" if ok else "REFUSE",
                pack=Path(args.pack),
                lists=Path(args.lists),
                expect_db=args.expect_db,
                counts={
                    "items": len(items),
                    "failing_items": n_bad,
                    "by_check": dict(sorted(per.items())),
                    "pack_failures": list(pbad),
                    "pack_summary": summ,
                    "i7_checked": by_sha is not None,
                    "i3b_checked": keys is not None,
                },
            )
        return 0 if ok else 30
    finally:
        conn.rollback()
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
