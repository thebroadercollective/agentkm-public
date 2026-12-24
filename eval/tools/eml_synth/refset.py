"""The isolation gate of DESIGN Rev 6 3.9 and the bank lint of 3.9 (I4); a typed port of the design's
probes/rev5/iso5.py and probes/rev6/iso6.py, with the check's remarks VERIFY-fold-r5 D-1, D-2, D-4 and D-6 folded.

(I1) The reference set: one text per manifest row (the store's page texts, keyed by the row's sha256), a render row
     with no text of its own read through its original — looked up AMONG THE ROWS FIRST by bare file name (D-1), then
     through the render lane's resolver — every attachment child the manifest lists (its key is the sha256 of its
     DECODED part in the parent message, D-2) and the existing tool's *.txt set. Read ONE DOCUMENT AT A TIME (X-1).
     REFUSES on no rows or no text at all; FAILS when the uncovered rows exceed 1% of the rows or 3 in any one group.
(I2) Three arms on each document: A the existing w2_domain_isolation.check_isolation UNCHANGED on that one document;
     B no-split key(surface) in key(text); C key(core) in key(text). Any hit fails the gate.
Only keys, counts and the invented world's own surfaces are ever reported; never a reference text.
"""

from __future__ import annotations

import argparse
import email
import email.policy
import hashlib
import json
import re
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import Any

import w2_domain_isolation as iso

from eml_synth.spec import CLIENT_LITERALS, GROUP_OF_LANGUAGE
from eml_synth.world import World, check_world_shape, key, min_len_ok, surfaces

TextOf = Callable[[dict[str, Any]], tuple[str | None, str]]
_REPO = Path(__file__).resolve().parents[3]
#: 3.9: worlds w1 and w2, compared with the email world by key() (REVIEW-r1 M-4 (a): the live run passes them).
DEFAULT_OTHER_WORLDS = (
    _REPO / "eval/corpus/worldspec.json",
    _REPO / "eval/synthetic-run/worldspec-w2.json",
)


def load_other_worlds(paths: Iterable[Path]) -> list[Any]:
    """The other synthetic worlds through their own loader (worldspec.py, read only, not widened)."""
    import worldspec

    return [worldspec.load_worldspec(Path(p)) for p in paths]


def shared_with_other_worlds(world: World, others: Iterable[Any]) -> list[str]:
    """Every key of the email world's surfaces and cores that equals, contains or is contained in a key of another
    world's collected surfaces (each side at least the loader's minimum length). [] is the 3.9 condition."""
    mine = {key(s.text) for s in surfaces(world)} | {
        key(c) for e in world.entities for c in e.cores.values()
    }
    mine = {k for k in mine if min_len_ok(k)}
    out: set[str] = set()
    for w in others:
        theirs = {key(s.text) for s in iso.collect_surfaces(w)}
        theirs = {k for k in theirs if min_len_ok(k)}
        for m in mine:
            if any(m == t or m in t or t in m for t in theirs):
                out.add(m)
    return sorted(out)


class RefsetRefused(ValueError):
    """The reference set cannot support a reading (empty, or too many rows without text)."""


def group_of(row: dict[str, Any]) -> str:
    """n-1: the row's manifest language mapped to its group; anything else is one group, "unassigned". D-129: a
    candidate row that carries its own ``group`` (a render with no language, an excerpt labelled und) is in that
    group."""
    g = row.get("group")
    if isinstance(g, str) and g in set(GROUP_OF_LANGUAGE.values()):
        return g
    return GROUP_OF_LANGUAGE.get(row.get("language") or "", "unassigned")


def _hits_one(
    world: World,
    surf: list[tuple[iso.Surface, str]],
    core_keys: list[tuple[str, str, str, str]],
    doc_key: str,
    text: str,
) -> list[dict[str, Any]]:
    hits = [dict(c, arm="A") for c in iso.check_isolation(world, {doc_key: text}).collisions]
    kt = key(text)
    for s, ks in surf:
        if ks and ks in kt:
            hits.append(
                {
                    "surface": s.text,
                    "entity": s.entity,
                    "kind": s.kind,
                    "arm": "B",
                    "documents": [doc_key],
                }
            )
    for eid, lang, c, kc in core_keys:
        if kc and kc in kt:
            hits.append(
                {
                    "surface": c,
                    "entity": eid,
                    "kind": f"core:{lang}",
                    "arm": "C",
                    "documents": [doc_key],
                }
            )
    return hits


def _merge(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: dict[tuple[str, str, str, str], set[str]] = {}
    for h in hits:
        out.setdefault((h["surface"], h["entity"], h["kind"], h["arm"]), set()).update(
            h["documents"]
        )
    return [
        {
            "surface": s,
            "entity": e,
            "kind": kd,
            "arm": a,
            "documents": sorted(d)[:10],
            "document_count": len(d),
        }
        for (s, e, kd, a), d in sorted(out.items())
    ]


def isolation_gate_stream(
    world: World,
    rows: list[dict[str, Any]],
    text_of: TextOf,
    *,
    original_of: TextOf | None = None,
    extra_docs: Iterable[tuple[str, str | None, str]] = (),
    other_worlds: Iterable[Any] = (),
    max_share: float = 0.01,
    max_per_group: int = 3,
    on_doc: Callable[[str, int], None] | None = None,
) -> dict[str, Any]:
    if not rows:
        raise RefsetRefused("no manifest rows")
    check_world_shape(world)
    surf = [(s, key(s.text)) for s in surfaces(world)]
    core_keys = [(e.id, lang, c, key(c)) for e in world.entities for lang, c in e.cores.items()]
    by_name: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r.get("path"):
            by_name.setdefault(PurePosixPath(str(r["path"])).name, r)
    hits: list[dict[str, Any]] = []
    uncovered: list[dict[str, Any]] = []
    how = {"own_text": 0, "original_text": 0, "uncovered": 0, "extra": 0, "extra_uncovered": 0}

    def one(doc_key: str, text: str) -> None:
        if on_doc is not None:
            on_doc(doc_key, len(text))
        hits.extend(_hits_one(world, surf, core_keys, doc_key, text))

    for r in rows:
        t, why = text_of(r)
        if t and t.strip():
            how["own_text"] += 1
            one(r["key"], t)
            continue
        if r.get("scan_of"):
            orig = by_name.get(PurePosixPath(str(r["scan_of"])).name)
            t2, why2 = (None, "original is not a manifest row")
            if orig is not None and orig is not r:  # D-1: the rows first
                t2, why2 = text_of(orig)
            if not (t2 and t2.strip()) and original_of is not None:
                t2, why2 = original_of(r)
            if t2 and t2.strip():
                how["original_text"] += 1
                one(r["key"], t2)
                continue
            why = f"{why}; original: {why2}"
        how["uncovered"] += 1
        uncovered.append({"key": r["key"], "group": group_of(r), "reason": why})
    for k, t, why in extra_docs:
        if t and t.strip():
            how["extra"] += 1
            one(f"extra:{k}", t)
        else:
            how["extra_uncovered"] += 1
            uncovered.append({"key": f"extra:{k}", "group": "extra", "reason": why})
    if how["own_text"] + how["original_text"] + how["extra"] == 0:
        raise RefsetRefused("reference set is empty")
    per_group: dict[str, int] = {}
    for u in uncovered:
        per_group[u["group"]] = per_group.get(u["group"], 0) + 1
    report = {
        "rows": len(rows),
        "how": how,
        "uncovered": uncovered,
        "uncovered_per_group": per_group,
    }
    if len(uncovered) > max(0, int(max_share * len(rows))) or any(
        v > max_per_group for v in per_group.values()
    ):
        raise RefsetRefused(report)
    shared = shared_with_other_worlds(world, other_worlds)
    merged = _merge(hits)
    return {
        "ok": not merged and not shared,
        "hits": merged,
        "shared_with_other_worlds": shared,
        "report": report,
    }


def child_shas(child_row: dict[str, Any]) -> Iterator[tuple[str, str | None]]:
    """D-2: an attachment child's key is the sha256 of its decoded part in the parent message (None: not found)."""
    msg = email.message_from_bytes(
        Path(child_row["path"]).read_bytes(), policy=email.policy.default
    )
    parts = list(msg.walk())
    for name in child_row.get("attachments", []):
        part = next((p for p in parts if p.get_filename() == name), None)
        payload = part.get_payload(decode=True) if part is not None else None
        yield name, (hashlib.sha256(payload).hexdigest() if isinstance(payload, bytes) else None)


# ---------------------------------------------------------------- the bank lint (3.9 (I4), strict L4, D-4, D-6)
_SLOT = re.compile(r"\{[a-z_]+\}")
_ADDR = re.compile(r"@|https?://|www\.|\b[\w-]{2,}\.[^\W\d_]{2,}\b")
_DIGITS = re.compile(r"[0-9٠-٩۰-۹]{3,}")
_LATIN_RUN = re.compile(r"[A-Za-z][A-Za-z.]*")
_WORD = re.compile(r"\b\w+\b")
#: V-2 (VERIFY-fold-r1): a client literal is removed only as a whole word: not when a cased letter (Latin, Greek,
#: Cyrillic) or a digit touches it, so "Outlookson" stays a word for L4. Han, Arabic and Farsi letters are not cased,
#: so "QQ" or "163" glued to Han text is still the literal (Chinese writes no space around it).
_CASED_OR_DIGIT = "A-Za-z0-9\u00c0-\u024f\u0370-\u03ff\u0400-\u052f"
_CLIENT_RE = re.compile(
    f"(?<![{_CASED_OR_DIGIT}])(?:"
    + "|".join(re.escape(c) for c in sorted(CLIENT_LITERALS, key=len, reverse=True))
    + f")(?![{_CASED_OR_DIGIT}])"
)
#: n-2: Catalan (the es list's regional disclaimer) is read too; German stays out (every noun is capitalised).
#: Step 2: Ukrainian (the ru list's regional disclaimer) is cased and Cyrillic; Traditional Chinese (the zh list's) is
#: read for Latin letters like Simplified.
CASED = frozenset({"en", "es", "fr", "pt", "it", "ru", "ca", "uk"})
NONLATIN = frozenset({"ru", "zh", "fa", "ar", "uk", "zh-hant"})
#: every tag the lint has a rule set for; a line tagged otherwise is refused (DESIGN 4.1: a regional disclaimer is
#: linted under its own language, never passed because its tag is unknown)
KNOWN_TAGS = CASED | NONLATIN | frozenset({"de"})


def bank_lint(
    lang: str,
    lines: Iterable[str],
    *,
    world_keys: Iterable[str] = (),
    capitalised_common: Iterable[str] = (),
) -> list[tuple[int, str]]:
    """One finding per offending (line index, rule). L1 an address, URL or domain; L2 a run of 3+ digits; L3 Latin
    letters inside a ru/zh/fa/ar line; L4 (en, es, fr, pt, it, ru) EVERY word with a capital letter ANYWHERE in it
    (D-4) that is neither a client literal nor on the bank's declared list — no sentence-start exemption (X-2);
    L5 a world surface or core (any group) inside literal text. Client literals are removed before L1 to L3."""
    wk = [k for k in world_keys if k]
    allowed = set(
        capitalised_common
    )  # n-1: a client literal is removed as a whole phrase before L4, never by word
    out: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        lit = _SLOT.sub(" ", line)
        bare = _CLIENT_RE.sub(" ", lit)
        if _ADDR.search(bare):
            out.append((i, "L1"))
        if _DIGITS.search(bare):
            out.append((i, "L2"))
        if lang in NONLATIN and _LATIN_RUN.search(bare):
            out.append((i, "L3"))
        if lang in CASED and any(
            any(c.isupper() for c in w) and w not in allowed for w in _WORD.findall(bare)
        ):
            out.append((i, "L4"))
        kl = key(lit)
        if any(k in kl for k in wk):
            out.append((i, "L5"))
    return sorted(out)


def bank_lint_tagged(
    tagged: Iterable[tuple[str, str]],
    *,
    world_keys: Iterable[str] = (),
    capitalised_common: dict[str, list[str]] | None = None,
) -> list[tuple[int, str]]:
    """D-6: each line is linted under the language it is written in (an English disclaimer in a ru bank)."""
    cc = capitalised_common or {}
    wk = list(world_keys)
    out: list[tuple[int, str]] = []
    for i, (lang, line) in enumerate(tagged):
        if lang not in KNOWN_TAGS:
            raise ValueError(f"line {i}: language tag {lang!r} has no lint rule set")
        out += [
            (i, rule)
            for _j, rule in bank_lint(
                lang, [line], world_keys=wk, capitalised_common=cc.get(lang, [])
            )
        ]
    return out


# ---------------------------------------------------------------- the live run (B1, 3.9 (I3)): counts only
def own_shas_from_gold(paths: Iterable[Path]) -> set[str]:
    """D-115: this lane's own e-mails, by exact file sha256, from the gold files (B1's and the floor's)."""
    from km.common.jsonl import read_jsonl

    out: set[str] = set()
    for p in paths:
        for r in read_jsonl(Path(p)):
            if "message_key" in r:
                out.add(str(r["file_sha256"]))
    return out


def live_gate(
    world: World,
    manifest: Path,
    derived: Path | list[Path],
    txt_root: Path | None = None,
    *,
    other_worlds: Iterable[Path] = DEFAULT_OTHER_WORLDS,
    no_txt_set: str | None = None,
    own_shas: set[str] | frozenset[str] = frozenset(),
    registries: Iterable[Path] = (),
    max_share: float = 0.01,
) -> dict[str, Any]:
    """The B1 run on today's corpus: every live manifest row's store page texts, the listed attachment children,
    the existing tool's *.txt set and worlds w1 and w2. Returns counts, run time and the invented surfaces hit; no
    text, key or path. REFUSES when the text root holds no .txt file (a worktree lacks the git-ignored set; REVIEW-r1
    M-4 (b)) unless ``no_txt_set`` says in words why the set is not wanted."""
    from km.ingest.pagetext import read_pagetexts

    root = Path(txt_root or iso.DEFAULT_REFERENCE_ROOT)
    txt_files = len(list(root.glob("**/*.txt")))
    if txt_files == 0 and not (no_txt_set and no_txt_set.strip()):
        raise RefsetRefused(
            "the text root holds no .txt file: point --txt-root at the existing tool's set, or decline it in words"
        )
    ows_paths = [Path(p) for p in other_worlds]
    ows = load_other_worlds(ows_paths)
    m = json.loads(Path(manifest).read_text(encoding="utf-8"))
    all_rows = [dict(r, key=f"row{i}") for i, r in enumerate(m["files"])]
    # D-115: this lane's own e-mails are where the names belong; left out by exact sha256 only. A row that says it is
    # an eml-synth message but is not one of the current files is a stale copy (old names): refused, never skipped.
    stale = [r["key"] for r in all_rows if r.get("eml_synth") and str(r["sha256"]) not in own_shas]
    if stale:
        raise RefsetRefused(
            f"eml-synth rows that are not the current files (stale copies): {stale}"
        )
    rows = [r for r in all_rows if str(r["sha256"]) not in own_shas]
    roots = [Path(d) for d in derived] if isinstance(derived, list) else [Path(derived)]
    reads: dict[str, int] = {}

    def store_text(sha: str) -> str:
        """The page texts of the first root that holds any: the store first, then the parser texts (D-115)."""
        for i, root in enumerate(roots):
            t = "\n\n".join(pt.markdown for pt in read_pagetexts(root, sha))
            if t.strip():
                reads[f"derived{i}"] = reads.get(f"derived{i}", 0) + 1
                return t
        return ""

    def text_of(r: dict[str, Any]) -> tuple[str | None, str]:
        try:
            t = store_text(str(r["sha256"]))
        except Exception as exc:  # noqa: BLE001 - reported as the row's reason, fails closed
            return None, f"read error {type(exc).__name__}"
        return (t, "store") if t.strip() else (None, "no store text")

    # D-129: a render whose original is a held-out file (not a row) reads that original's text, found by the render's
    # sha256 in the transcript registry (render_sha256 -> original_sha256), never by a path guess
    orig_of_render: dict[str, str] = {}
    for reg in registries:
        for x in json.loads(Path(reg).read_text(encoding="utf-8"))["rows"]:
            orig_of_render[str(x["render_sha256"])] = str(x["original_sha256"])
    bad = [
        r["key"]
        for r in rows
        if str(r["sha256"]) in orig_of_render
        and (r.get("scan_params") or {}).get("source_sha256")
        not in (None, orig_of_render[str(r["sha256"])])
    ]
    if bad:
        raise RefsetRefused(
            f"registry original differs from the row's scan_params.source_sha256: {bad}"
        )

    def original_of(r: dict[str, Any]) -> tuple[str | None, str]:
        o = orig_of_render.get(str(r["sha256"]))
        if o is None:
            return None, "no registry original"
        try:
            t = store_text(o)
        except Exception as exc:  # noqa: BLE001 - reported as the row's reason, fails closed
            return None, f"registry original read error {type(exc).__name__}"
        return (t, "registry original") if t.strip() else (None, "registry original has no text")

    def extra() -> Iterator[tuple[str, str | None, str]]:
        for j, ch in enumerate(m.get("eml_attachment_children", [])):
            for n, (_name, sha) in enumerate(child_shas(ch)):
                if sha is None:
                    yield f"child{j}.{n}", None, "child not found in parent"
                    continue
                t = store_text(sha)
                yield (
                    f"child{j}.{n}",
                    (t if t.strip() else None),
                    "store" if t.strip() else "no store text",
                )
        for k, t in iso.load_reference_texts(root).items():
            yield "txt" + hashlib.sha256(k.encode()).hexdigest()[:12], t, "existing tool's set"

    sizes: list[int] = []
    t0 = time.perf_counter()
    g = isolation_gate_stream(
        world,
        rows,
        text_of,
        original_of=original_of,
        extra_docs=extra(),
        max_share=max_share,
        other_worlds=ows,
        on_doc=lambda _k, n: sizes.append(n),
    )
    return {
        "rows": len(all_rows),
        "own_set_excluded": len(all_rows) - len(rows),
        "text_reads_by_source": dict(sorted(reads.items())),
        "txt_root_files": txt_files,
        "txt_set_declined": no_txt_set if txt_files == 0 else None,
        "other_worlds": [
            p.relative_to(_REPO).as_posix() if p.is_relative_to(_REPO) else p.name
            for p in ows_paths
        ],
        "other_world_surfaces": [len(iso.collect_surfaces(w)) for w in ows],
        "shared_with_other_worlds": len(g["shared_with_other_worlds"]),
        "how": g["report"]["how"],
        "uncovered": len(g["report"]["uncovered"]),
        "documents_checked": len(sizes),
        "chars_checked": sum(sizes),
        "gate_ok": g["ok"],
        "hits_by_arm": {a: sum(1 for h in g["hits"] if h["arm"] == a) for a in "ABC"},
        "hit_surfaces": sorted({(h["surface"], h["entity"], h["arm"]) for h in g["hits"]}),
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="eml-synth isolation gate on the live store (counts only)"
    )
    ap.add_argument("--world", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument(
        "--derived",
        type=Path,
        action="append",
        default=None,
        help="a derived root holding pagetext/<sha256>/ (repeatable, read in order; default /srv/km/derived)",
    )
    ap.add_argument(
        "--originals-registry",
        type=Path,
        action="append",
        default=None,
        help="a transcript registry (rows: render_sha256 -> original_sha256) for renders of held-out originals",
    )
    ap.add_argument(
        "--own-gold",
        type=Path,
        action="append",
        default=None,
        help="a gold file whose messages are this lane's own e-mails (left out by file sha256; repeatable)",
    )
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--txt-root", type=Path, default=None, help="the existing tool's *.txt tree (read-only)"
    )
    ap.add_argument(
        "--no-txt-set",
        default=None,
        help="say in words why the existing tool's *.txt set is not wanted (else an empty root is refused)",
    )
    ap.add_argument(
        "--other-world",
        type=Path,
        action="append",
        default=None,
        help="another synthetic world to compare (default: w1 and w2)",
    )
    a = ap.parse_args(argv)
    from eml_synth.world import load_world

    world_bytes, man_bytes = a.world.read_bytes(), a.manifest.read_bytes()
    res = live_gate(
        load_world(a.world),
        a.manifest,
        a.derived or [Path("/srv/km/derived")],
        a.txt_root,
        other_worlds=a.other_world or DEFAULT_OTHER_WORLDS,
        no_txt_set=a.no_txt_set,
        own_shas=own_shas_from_gold(a.own_gold or []),
        registries=a.originals_registry or [],
    )
    # D-112 B-1: what the gate read, by sha256 (read before the run; the files are not re-read after it)
    res["world_sha256"] = hashlib.sha256(world_bytes).hexdigest()
    res["manifest_sha256"] = hashlib.sha256(man_bytes).hexdigest()
    res["registry_sha256"] = [
        hashlib.sha256(Path(g).read_bytes()).hexdigest() for g in a.originals_registry or []
    ]
    res["own_gold_sha256"] = [
        hashlib.sha256(Path(g).read_bytes()).hexdigest() for g in a.own_gold or []
    ]
    res["refset_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    a.out.write_text(
        json.dumps(res, indent=1, ensure_ascii=False, default=list) + "\n", encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in res.items() if k != "hit_surfaces"}, ensure_ascii=False))
    return 0 if res["gate_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
