"""kmeval candidate-document table (plan Rev 2 §4 item 1; DESIGN §4.1).

Reads the promoted run manifest (``eval/real/corpus/manifest.json`` ``files``), the canon tree
(``/srv/km/derived/canon/<sha>.txt``) and the per-page text records
(``/srv/km/derived/pagetext/<sha>/NNNN.json``, for the OCR route only), applies the committed rule
files ``rules/topics.json`` and ``rules/exclusions.json``, and writes ``corpus-candidates.json``:
ids, language, topic, flags, exclusion group and estimated chunk counts. NO document text is
written by ``build``; ``estimate`` (the offline chunker replay) writes its text-bearing chunk table
under a ``local-only/`` directory only.

Ingested rule (DESIGN §4.1 "Source: only documents ingested in the AgentKM store"): a manifest row
is INGESTED iff its bucket is not S128V / S128O. Those 332 rows are the R-135-4 cut ("Cut all 332",
eval/reports/session-135/owner-rulings.txt; the list is "manifest buckets S128V 291 + S128O 41, by
sha256", eval/reports/session-135/salvage-concurrency/REPORT.txt A3): they hold 0 retrievable chunks
in the live store and return only at a reset re-ingest. A row must ALSO have a canon file (two
manifest rows have none). Nothing here reads the DB.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACK_LANGUAGES = ("en", "ru", "zh")
REJECTED_BUCKETS = frozenset({"S128V", "S128O"})  # R-135-4
LANG_PREFERENCE = ("zh", "ru", "en")  # tie-break: the globally scarcer language first
MOSTLY_OCR_SHARE = 0.5  # a doc is excluded when more than half its pages took the OCR route
RULES_DIR = Path(__file__).resolve().parent / "rules"
DEFAULT_MANIFEST = Path("/home/user/source/agentkm/eval/real/corpus/manifest.json")
DEFAULT_CANON = Path("/srv/km/derived/canon")
DEFAULT_PAGETEXT = Path("/srv/km/derived/pagetext")
_FORMAT_RANK = {"html": 0, "mhtml": 0, "txt": 1, "md": 1, "pdf": 2}


# ------------------------------------------------------------------------------------------ rows


@dataclass
class Row:
    sha256: str
    name: str
    bucket: str
    language: str
    source_type: str
    fmt: str
    title: str
    pair_id: str | None
    scanned: bool
    synthetic: bool
    ingested: bool
    has_canon: bool = False
    canon_chars: int = 0
    n_pages: int = 0
    ocr_pages: list[int] = field(default_factory=list)
    pagetext_missing: bool = False
    topic: str = "other"
    topic_rule: str = ""
    row_exclusion: str | None = None

    @property
    def ocr_share(self) -> float:
        return len(self.ocr_pages) / self.n_pages if self.n_pages else 0.0

    @property
    def mostly_ocr(self) -> bool:
        return self.ocr_share > MOSTLY_OCR_SHARE

    def base_reasons(self) -> list[str]:
        """Every doc-level exclusion reason except exclusion-group membership."""
        out: list[str] = []
        if not self.ingested:
            out.append("not-ingested-r135-4")
        if not self.has_canon:
            out.append("no-canon")
        if self.synthetic:
            out.append("synthetic")
        if self.scanned:
            out.append("scanned")
        if self.language not in PACK_LANGUAGES:
            out.append("language-not-pack")
        if self.mostly_ocr:
            out.append("mostly-ocr")
        if self.row_exclusion:
            out.append(self.row_exclusion)
        return out

    @property
    def base_eligible(self) -> bool:
        return not self.base_reasons()


def row_language(f: dict[str, Any]) -> str:
    return str(f.get("language") or f.get("language_declared") or f.get("language_projected") or "none")


def is_scanned(f: dict[str, Any]) -> bool:
    return bool(
        f.get("scan_of")
        or f.get("pair_role") == "scan"
        or (f.get("scanned_pages") or 0) > 0
        or "scan" in str(f.get("provenance") or "")
    )


def is_synthetic(f: dict[str, Any]) -> bool:
    return "synthetic" in str(f.get("provenance") or "") or f.get("bucket") in {"D", "T4"}


def rows_from_manifest(files: Iterable[dict[str, Any]]) -> list[Row]:
    rows = []
    for f in files:
        rows.append(
            Row(
                sha256=str(f["sha256"]),
                name=os.path.basename(str(f["path"])),
                bucket=str(f["bucket"]),
                language=row_language(f),
                source_type=str(f.get("source_type") or ""),
                fmt=str(f.get("format") or ""),
                title=str(f.get("title") or ""),
                pair_id=f.get("pair_id"),
                scanned=is_scanned(f),
                synthetic=is_synthetic(f),
                ingested=str(f["bucket"]) not in REJECTED_BUCKETS,
            )
        )
    return rows


def attach_store_files(rows: list[Row], canon_dir: Path, pagetext_dir: Path) -> None:
    """Canon presence + size, and the per-page route (``source`` = native | ocr) from pagetext."""
    for r in rows:
        canon = canon_dir / f"{r.sha256}.txt"
        if canon.exists():
            r.has_canon = True
            r.canon_chars = len(canon.read_text(encoding="utf-8"))
        pdir = pagetext_dir / r.sha256
        if not pdir.is_dir():
            r.pagetext_missing = True
            continue
        for p in sorted(pdir.iterdir()):
            if p.suffix != ".json":
                continue
            try:
                rec = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            r.n_pages += 1
            if rec.get("source") == "ocr":
                r.ocr_pages.append(int(rec.get("page") or int(p.stem)))


# ---------------------------------------------------------------------------------------- topics


def _rule_matches(rule: dict[str, Any], r: Row) -> re.Match[str] | bool:
    m: re.Match[str] | bool = True
    if "name" in rule and r.name not in rule["name"]:
        return False
    if "bucket" in rule and r.bucket not in rule["bucket"]:
        return False
    if "title_regex" in rule and not re.search(rule["title_regex"], r.title, re.IGNORECASE):
        return False
    if "name_regex" in rule:
        mm = re.search(rule["name_regex"], r.name, re.IGNORECASE)
        if not mm:
            return False
        m = mm
    return m


def classify_topic(r: Row, topic_rules: dict[str, Any]) -> tuple[str, str]:
    """(topic, rule id) — the first matching rule wins (rules/topics.json)."""
    for rule in topic_rules["rules"]:
        m = _rule_matches(rule, r)
        if m is False:
            continue
        topic = str(rule["topic"])
        if "{prefix}" in topic:
            if not isinstance(m, re.Match):
                raise ValueError(f"topic rule {rule['id']} uses {{prefix}} without a name_regex")
            topic = topic.replace("{prefix}", m.group(1).lower())
        return topic, str(rule["id"])
    raise ValueError("topics.json has no default rule")


def apply_row_exclusions(r: Row, excl: dict[str, Any]) -> str | None:
    for rule in excl["row_exclusions"]:
        if "name" in rule and r.name in rule["name"]:
            return str(rule["id"])
        if rule.get("rule") == "filename_locale_token_disagrees_with_language":
            mm = re.search(rule["name_regex"], r.name, re.IGNORECASE)
            if mm and mm.group("loc").lower() != r.language:
                return str(rule["id"])
    return None


# ---------------------------------------------------------------------------------------- groups


def family_key(r: Row, fam: dict[str, Any]) -> str | None:
    """Translation-family key from the basename (doc-sets) or the title (Espressif)."""
    if re.search(fam["title_regex"], r.title, re.IGNORECASE):
        t = re.sub(r"^espressif\s+", "", r.title, flags=re.IGNORECASE)
        t = re.sub(r"_(cn|en)\.pdf$", "", t, flags=re.IGNORECASE).lower()
        t = re.sub(r"\s*\(chinese edition\)", "", t)
        t = re.sub(r"\s+series\s+datasheet", "_datasheet", t)
        t = t.replace("_technical_reference_manual", "_trm").replace(" ", "")
        return "esp:" + t
    if re.search(fam["name_regex"], r.name, re.IGNORECASE):
        base = re.sub(r"\.(html|txt|pdf|md|mhtml)$", "", r.name.lower())
        toks = [t for t in re.split(r"[-_]", base) if t and t not in set(fam["lang_tokens"])]
        return "doc:" + "-".join(toks)
    return None


def render_key(r: Row, rd: dict[str, Any]) -> str | None:
    mm = re.match(rd["name_regex"], r.name, re.IGNORECASE)
    if not mm:
        return None
    subject = mm.group("subject").lower().replace("_", "-")
    return f"{mm.group('lang').lower()}:{mm.group('prefix').lower()}:{subject}"


class _UF:
    def __init__(self) -> None:
        self.p: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def _resolve_member(token: str, rows: list[Row]) -> Row:
    """A manual-group member: 'sha256:<hex>' or a basename unique among non-scan, non-synthetic rows."""
    if token.startswith("sha256:"):
        hits = [r for r in rows if r.sha256 == token[7:]]
    else:
        hits = [r for r in rows if r.name == token and not r.scanned and not r.synthetic]
    if len(hits) != 1:
        raise ValueError(f"manual group member {token!r} resolves to {len(hits)} rows (need exactly 1)")
    return hits[0]


def relations(rows: list[Row], excl: dict[str, Any]) -> list[tuple[str, str, list[Row]]]:
    """Every (relation id, kind, member rows) with >= 2 members. Scanned/synthetic rows never join
    (they are excluded on their own and would only chain unrelated groups)."""
    out: list[tuple[str, str, list[Row]]] = []
    pool = [r for r in rows if not r.scanned and not r.synthetic]
    by_pair: dict[str, list[Row]] = defaultdict(list)
    by_fam: dict[str, list[Row]] = defaultdict(list)
    by_render: dict[str, list[Row]] = defaultdict(list)
    for r in pool:
        if r.pair_id:
            for pid in str(r.pair_id).split("|"):
                by_pair[pid.strip()].append(r)
        k = family_key(r, excl["family_rules"])
        if k:
            by_fam[k].append(r)
        rk = render_key(r, excl["render_dup_rules"])
        if rk:
            by_render[rk].append(r)
    for k, ms in sorted(by_pair.items()):
        if len(ms) >= 2:
            out.append((f"pair:{k}", "translation-family", ms))
    for k, ms in sorted(by_fam.items()):
        if len(ms) >= 2:
            out.append((f"fam:{k}", "translation-family", ms))
    for k, ms in sorted(by_render.items()):
        if len(ms) >= 2:
            out.append((f"dup:{k}", "render-dup", ms))
    for g in excl["manual_groups"]:
        ms = [_resolve_member(t, rows) for t in g["members"]]
        out.append((f"man:{g['id']}", str(g["kind"]), ms))
    return out


def _pick_kept(members: list[Row], supply: dict[tuple[str, str], int]) -> Row | None:
    elig = [m for m in members if m.base_eligible]
    if not elig:
        return None
    topic = Counter(m.topic for m in elig).most_common(1)[0][0]
    langs = sorted(
        {m.language for m in elig}, key=lambda lg: (supply[(topic, lg)], LANG_PREFERENCE.index(lg))
    )
    lang = langs[0]
    cands = [m for m in elig if m.language == lang]
    cands.sort(key=lambda m: (_FORMAT_RANK.get(m.fmt, 3), -m.canon_chars, m.sha256))
    return cands[0]


def derive_groups(rows: list[Row], excl: dict[str, Any]) -> list[dict[str, Any]]:
    """Union-find over every relation -> exclusion groups, each with its KEPT member.

    Kept member (DESIGN §4.1 "chosen to balance languages"): among the group's members that are
    otherwise eligible, the language with the LOWEST current supply of eligible documents in the
    group's topic (supply starts at the ungrouped eligible docs and is incremented as each group is
    resolved, in group-id order), ties broken zh > ru > en (the globally scarcer side); within
    that language the original render (html < txt/md < pdf), then the larger canon, then sha.
    """
    rels = relations(rows, excl)
    uf = _UF()
    by_sha = {r.sha256: r for r in rows}
    rel_of: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for rid, kind, ms in rels:
        for m in ms:
            uf.find(m.sha256)
            rel_of[m.sha256].append((rid, kind))
        for m in ms[1:]:
            uf.union(ms[0].sha256, m.sha256)
    comps: dict[str, list[str]] = defaultdict(list)
    for sha in rel_of:
        comps[uf.find(sha)].append(sha)
    grouped = set(rel_of)
    supply: dict[tuple[str, str], int] = Counter()
    for r in rows:
        if r.base_eligible and r.sha256 not in grouped:
            supply[(r.topic, r.language)] += 1
    groups = []
    for shas in comps.values():
        rids = sorted({rid for s in shas for rid, _ in rel_of[s]})
        kinds = sorted({k for s in shas for _, k in rel_of[s]})
        members = sorted((by_sha[s] for s in shas), key=lambda m: (m.language, m.name, m.sha256))
        groups.append({"group_id": rids[0], "relations": rids, "kinds": kinds, "members": members})
    groups.sort(key=lambda g: g["group_id"])
    out = []
    for g in groups:
        kept = _pick_kept(g["members"], supply)
        if kept is not None:
            supply[(kept.topic, kept.language)] += 1
        langs = sorted({m.language for m in g["members"]})
        reason = "+".join(g["kinds"]) + (
            f"; keep the {kept.language} side (lowest {kept.topic} supply, tie zh>ru>en)"
            if kept is not None
            else "; no member is otherwise eligible"
        )
        out.append(
            {
                "group_id": g["group_id"],
                "relations": g["relations"],
                "kinds": g["kinds"],
                "languages": langs,
                "cross_language": len(set(langs) & set(PACK_LANGUAGES)) >= 2,
                "members": [
                    {"sha256": m.sha256, "name": m.name, "language": m.language, "bucket": m.bucket}
                    for m in g["members"]
                ],
                "kept": kept.sha256 if kept is not None else None,
                "reason": reason,
            }
        )
    return out


# -------------------------------------------------------------------------------------- the table


def load_rules(rules_dir: Path = RULES_DIR) -> tuple[dict[str, Any], dict[str, Any]]:
    topics = json.loads((rules_dir / "topics.json").read_text(encoding="utf-8"))
    excl = json.loads((rules_dir / "exclusions.json").read_text(encoding="utf-8"))
    return topics, excl


def classify(rows: list[Row], topics: dict[str, Any], excl: dict[str, Any]) -> None:
    for r in rows:
        r.topic, r.topic_rule = classify_topic(r, topics)
        r.row_exclusion = apply_row_exclusions(r, excl)


_DROP_RANK = {"en": 2, "ru": 1, "zh": 0}  # drop the abundant side first


def dedup_screen_drops(
    rows: list[Row], groups: list[dict[str, Any]], pairs: Iterable[Iterable[Any]]
) -> dict[str, list[str]]:
    """Resolve the bge-m3 screen's flagged pairs (exclusions.json ``dedup_screen.pairs``) as
    PAIRWISE conflicts, not equivalence classes: a flagged pair says "these two must not both be
    pack docs", and topical neighbours chain (A~B, B~C does not make A~C), so union-find would
    over-exclude. Greedy vertex cover over the pairs whose two ends are both still candidates:
    repeatedly drop the doc with the most open conflicts, ties -> the larger (topic, language)
    candidate supply -> the abundant language (en, then ru, then zh) -> the smaller sha. Returns
    {dropped sha: [its flagged partners]}."""
    kept = {g["kept"] for g in groups}
    grouped = {m["sha256"] for g in groups for m in g["members"]}
    cand = {r.sha256: r for r in rows if r.base_eligible and (r.sha256 not in grouped or r.sha256 in kept)}
    edges = {tuple(sorted((str(a), str(b)))) for a, b, *_ in pairs}
    edges = {e for e in edges if e[0] in cand and e[1] in cand}
    supply: Counter[tuple[str, str]] = Counter((r.topic, r.language) for r in cand.values())
    partners: dict[str, list[str]] = defaultdict(list)
    for a, b in edges:
        partners[a].append(b)
        partners[b].append(a)
    dropped: dict[str, list[str]] = {}
    while edges:
        deg: Counter[str] = Counter(x for e in edges for x in e)
        victim = min(
            deg,
            key=lambda s: (
                -deg[s],
                -supply[(cand[s].topic, cand[s].language)],
                -_DROP_RANK.get(cand[s].language, 3),
                s,
            ),
        )
        dropped[victim] = sorted(partners[victim])
        supply[(cand[victim].topic, cand[victim].language)] -= 1
        edges = {e for e in edges if victim not in e}
    return dropped


def candidate_table(
    rows: list[Row],
    groups: list[dict[str, Any]],
    est: dict[str, dict[str, int]] | None = None,
    dedup_pairs: Iterable[Iterable[Any]] = (),
) -> list[dict[str, Any]]:
    gid: dict[str, dict[str, Any]] = {}
    for g in groups:
        for m in g["members"]:
            gid[m["sha256"]] = g
    drops = dedup_screen_drops(rows, groups, dedup_pairs)
    out = []
    for r in rows:
        reasons = r.base_reasons()
        g = gid.get(r.sha256)
        if g is not None and g["kept"] != r.sha256:
            reasons.append("group-not-kept")
        if r.sha256 in drops:
            reasons.append("dedup-screen")
        e = (est or {}).get(r.sha256, {})
        out.append(
            {
                "doc_sha256": r.sha256,
                "name": r.name,
                "bucket": r.bucket,
                "language": r.language,
                "source_type": r.source_type,
                "format": r.fmt,
                "topic": r.topic,
                "topic_rule": r.topic_rule,
                "flags": {
                    "ingested": r.ingested,
                    "has_canon": r.has_canon,
                    "scanned": r.scanned,
                    "synthetic": r.synthetic,
                    "n_pages": r.n_pages,
                    "ocr_pages": r.ocr_pages,
                    "ocr_share": round(r.ocr_share, 4),
                    "pagetext_missing": r.pagetext_missing,
                    "extract_ineligible_source_type": r.source_type in {"code", "spreadsheet"},
                },
                "group": g["group_id"] if g is not None else None,
                "dedup_conflicts": drops.get(r.sha256, []),
                "excluded": bool(reasons),
                "exclusion_reasons": reasons,
                "candidate": not reasons,
                "est_chunks": e.get("chunks"),
                "est_eligible_chunks": e.get("eligible"),
                "est_eligible_non_ocr": e.get("eligible_non_ocr"),
            }
        )
    return out


def counts_table(cands: list[dict[str, Any]], topics: Iterable[str]) -> str:
    tl = list(topics)
    hdr = f"{'topic':<14}" + "".join(f"{lg + ' docs/est':>22}" for lg in PACK_LANGUAGES)
    lines = [hdr]
    for t in tl + ["(other topics)"]:
        cells = []
        for lg in PACK_LANGUAGES:
            sel = [
                c
                for c in cands
                if c["candidate"]
                and c["language"] == lg
                and (c["topic"] == t or (t == "(other topics)" and c["topic"] not in tl))
            ]
            ch = sum(int(c["est_eligible_non_ocr"] or 0) for c in sel)
            cells.append(f"{len(sel):>12}/{ch:<9}")
        lines.append(f"{t:<14}" + "".join(cells))
    return "\n".join(lines) + "\n"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def build(
    manifest: Path,
    canon_dir: Path,
    pagetext_dir: Path,
    rules_dir: Path,
    out_dir: Path,
    est_path: Path | None,
    write_exclusions: bool,
) -> dict[str, Any]:
    topics, excl = load_rules(rules_dir)
    files = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    rows = rows_from_manifest(files)
    attach_store_files(rows, canon_dir, pagetext_dir)
    classify(rows, topics, excl)
    groups = derive_groups(rows, excl)
    excl_path = rules_dir / "exclusions.json"
    if write_exclusions:
        excl["groups"] = groups
        excl_path.write_text(json.dumps(excl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    elif excl.get("groups") != groups:
        raise SystemExit(
            "exclusions.json 'groups' is stale vs the derivation: re-run with --write-exclusions"
        )
    est = json.loads(est_path.read_text(encoding="utf-8")) if est_path and est_path.exists() else None
    cands = candidate_table(rows, groups, est, excl.get("dedup_screen", {}).get("pairs", []))
    pack_topics = list(topics["pack_topics"])
    reasons = Counter(x for c in cands for x in c["exclusion_reasons"])
    summary = {
        "manifest_rows": len(rows),
        "manifest_sha256": _sha(manifest),
        "topics_json_sha256": _sha(rules_dir / "topics.json"),
        "exclusions_json_sha256": _sha(excl_path),
        "ingested_rule": "bucket not in {S128V,S128O} (R-135-4 cut list) AND canon file present",
        "groups": len(groups),
        "groups_cross_language": sum(1 for g in groups if g["cross_language"]),
        "translation_families_cross_language": sum(
            1 for g in groups if g["cross_language"] and "translation-family" in g["kinds"]
        ),
        "exclusion_reason_counts": dict(sorted(reasons.items())),
        "candidates": sum(1 for c in cands if c["candidate"]),
        "candidates_pack_topics": dict(
            sorted(
                Counter(
                    f"{c['language']}/{c['topic']}"
                    for c in cands
                    if c["candidate"] and c["topic"] in pack_topics
                ).items()
            )
        ),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "corpus-candidates.json").write_text(
        json.dumps({"version": 1, "summary": summary, "docs": cands}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    (out_dir / "counts-language-x-topic.txt").write_text(
        "candidates (docs / est. extract-eligible non-OCR chunks), pack topics then the rest\n"
        + counts_table(cands, pack_topics),
        encoding="utf-8",
    )
    return summary


# ---------------------------------------------------------------------- offline chunker replay


def _page_of(spans: list[dict[str, Any]], pos: int) -> int | None:
    for s in spans:
        if s["canon_start"] <= pos < s["canon_end"] + 2:
            return int(s["page"])
    return None


_REPLAY: dict[str, Any] = {}


def _replay_init() -> None:
    """Load km.toml + the BGE-M3 tokenizer + the reranker cap counter once per process."""
    import tomllib

    from km.common.config import get_tokenizer
    from km.ingest.chunk import cap_counter_for

    repo = Path(__file__).resolve().parents[2]
    cfg = tomllib.loads((repo / "km.toml").read_text(encoding="utf-8"))
    cwd = os.getcwd()
    os.chdir(repo)  # tokenizer paths in km.toml are repo-relative
    try:
        _REPLAY.update(cfg=cfg, tok=get_tokenizer(cfg), cap=cap_counter_for(cfg))
    finally:
        os.chdir(cwd)


def replay_doc(
    args: tuple[str, str, str, str, str, list[int]],
) -> tuple[str, list[dict[str, Any]], str | None]:
    """Run the PRODUCTION chunker (km.ingest.chunk.chunk_document) over one canon file.

    An approximation of the clone export (no figures / paragraph_langs / quoted spans / held
    spans); the real chunk table comes from lane L2-export. Returns (sha, chunk dicts, error)."""
    sha, lang, source_type, fmt, canon_dir, ocr_pages = args
    from km.ingest.chunk import chunk_document

    if not _REPLAY:
        _replay_init()
    cfg, tok, cap = _REPLAY["cfg"], _REPLAY["tok"], _REPLAY["cap"]
    text = (Path(canon_dir) / f"{sha}.txt").read_text(encoding="utf-8")
    spm = Path(canon_dir) / f"{sha}.spanmap.json"
    spans = json.loads(spm.read_text(encoding="utf-8")).get("segments", []) if spm.exists() else []
    try:
        drafts = chunk_document(
            text,
            doc_language=lang,
            paragraph_langs=[],
            figures=[],
            quoted_spans=[],
            source_type=source_type,
            tokenizer=tok,
            cfg=cfg,
            plain_text=fmt in ("txt", "text"),
            cap_count=cap,
        )
    except Exception as e:  # noqa: BLE001 - a replay failure is recorded, never fatal
        return sha, [], f"{type(e).__name__}"
    ocr = set(ocr_pages)
    out = []
    for d in drafts:
        page = _page_of(spans, d.char_start) if spans else None
        out.append(
            {
                "chunk_id": f"replay-{sha[:16]}-{d.seq:05d}",
                "doc_id": sha,
                "doc_sha256": sha,
                "seq": d.seq,
                "language": d.language,
                "kind": d.kind,
                "quoted": d.quoted,
                "extract_eligible": bool(getattr(d, "extract_eligible", True)),
                "retrievable": True,
                "token_count": d.token_count,
                "char_start": d.char_start,
                "char_end": d.char_end,
                "page": page,
                "on_ocr_page": page in ocr if page is not None else False,
                "section": d.section_path,
                "text": d.text,
            }
        )
    return sha, out, None


def estimate(
    cands_path: Path, canon_dir: Path, out_chunks: Path, out_counts: Path, workers: int, topics: list[str]
) -> dict[str, Any]:
    """Replay the chunker over every BASE-eligible doc (group membership ignored) in ``topics``."""
    from multiprocessing import Pool

    if "local-only" not in out_chunks.parts:
        raise SystemExit("refusing: the replay chunk table holds text and must live under local-only/")
    docs = json.loads(cands_path.read_text(encoding="utf-8"))["docs"]
    base_ok = {"group-not-kept"}
    todo = [
        (
            d["doc_sha256"],
            d["language"],
            d["source_type"],
            d["format"],
            str(canon_dir),
            d["flags"]["ocr_pages"],
        )
        for d in docs
        if d["topic"] in topics and set(d["exclusion_reasons"]) <= base_ok
    ]
    counts: dict[str, dict[str, int]] = {}
    errors: Counter[str] = Counter()
    out_chunks.parent.mkdir(parents=True, exist_ok=True)
    with out_chunks.open("w", encoding="utf-8") as fh, Pool(workers, initializer=_replay_init) as pool:
        for sha, chunks, err in pool.imap_unordered(replay_doc, todo, chunksize=1):
            if err:
                errors[err] += 1
            elig = [
                c
                for c in chunks
                if c["kind"] in ("text", "table") and not c["quoted"] and c["extract_eligible"]
            ]
            counts[sha] = {
                "chunks": len(chunks),
                "eligible": len(elig),
                "eligible_non_ocr": sum(1 for c in elig if not c["on_ocr_page"]),
            }
            for c in chunks:
                fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    out_counts.write_text(json.dumps(dict(sorted(counts.items())), indent=0) + "\n", encoding="utf-8")
    return {"docs": len(todo), "errors": dict(errors), "chunks": sum(v["chunks"] for v in counts.values())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="packbuilder.corpus")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    b.add_argument("--canon", type=Path, default=DEFAULT_CANON)
    b.add_argument("--pagetext", type=Path, default=DEFAULT_PAGETEXT)
    b.add_argument("--rules", type=Path, default=RULES_DIR)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--est", type=Path, default=None)
    b.add_argument("--write-exclusions", action="store_true")
    e = sub.add_parser("estimate")
    e.add_argument("--candidates", type=Path, required=True)
    e.add_argument("--canon", type=Path, default=DEFAULT_CANON)
    e.add_argument("--out-chunks", type=Path, required=True)
    e.add_argument("--out-counts", type=Path, required=True)
    e.add_argument("--workers", type=int, default=6)
    e.add_argument("--topics", default="hydro,seismo,software")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        s = build(
            a.manifest.resolve(),
            a.canon,
            a.pagetext,
            a.rules.resolve(),
            a.out.resolve(),
            a.est,
            a.write_exclusions,
        )
    else:
        s = estimate(
            a.candidates.resolve(),
            a.canon,
            a.out_chunks.resolve(),
            a.out_counts.resolve(),
            a.workers,
            a.topics.split(","),
        )
    json.dump(s, sys.stdout, indent=1, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
