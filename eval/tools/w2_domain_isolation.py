#!/usr/bin/env python3
"""T-W3 — mechanical domain-isolation check for a synthetic worldspec.

The R14 machine-gold plan (§1.4) requires W2's fictional maritime cold-chain
world to be disjoint from every real-corpus topic (crypto, TLS/RFCs, GOST, AI
inference, energy markets, Ukraine, Skripal, Schumacher/F1, COVID guidance).
The reason is not tidiness: a shared entity surface can make entity resolution
merge a synthetic entity with a real one, minting an *accidental*
synthetic<->real tension that silently corrupts BOTH denominators — the
closed-world synthetic precision denominator and the real-corpus tension
census. The plan is explicit that this "must run before a single W2 document is
generated" and that the verification is **mechanical, not by assertion**.

Mechanism (reuses ``gold_candidates.shingles`` — the same lexical word-shingle
normalisation the cross-doc equivalence finder uses, so "collision" means the
same thing here as it does there):

1. Every W2 entity surface is collected: ``canonical_name``, every alias in
   every language, and every identifier VALUE.
2. Each surface is tokenised to a lowercased word n-gram (``shingles`` with
   ``n = len(tokens)`` collapses it to exactly one whole-surface shingle).
3. Each real reference text (``eval/real/corpus/**/*.txt``) is indexed at the
   n values the surfaces actually need.
4. **COLLISION (error)** — the surface's whole token sequence occurs
   contiguously in some real document. That is the condition under which a
   resolver could plausibly see the same surface on both sides.
5. **NEAR-COLLISION (reported)** — no contiguous occurrence, but the fraction
   of the surface's tokens present anywhere in the real corpus vocabulary is
   >= ``--threshold``. Multi-word surfaces built entirely from ordinary
   corpus vocabulary are not errors, but they are worth an author's eye.

Read-only, offline (NFR-1), no database. Exit 1 on any collision.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

_TOOLS = Path(__file__).resolve().parent
_REPO_ROOT = _TOOLS.parents[1]

#: plan T-W3: "the real corpus's reference texts (eval/real/corpus/**/*.txt)".
DEFAULT_REFERENCE_ROOT = _REPO_ROOT / "eval" / "real" / "corpus"
DEFAULT_WORLDSPEC = _REPO_ROOT / "eval" / "synthetic-run" / "worldspec-w2.json"
DEFAULT_THRESHOLD = 1.0


def _load_sibling(name: str):
    path = _TOOLS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_for_isolation", path)
    if spec is None or spec.loader is None:  # pragma: no cover - repo invariant
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[f"{name}_for_isolation"] = module
    spec.loader.exec_module(module)
    return module


_gc = _load_sibling("gold_candidates")
_tokenize = _gc._WORD_RE.findall


@dataclass(frozen=True)
class Surface:
    """One W2 surface form and where it came from."""

    text: str
    entity: str
    kind: str  # "canonical" | "alias" | "identifier"

    @property
    def tokens(self) -> tuple[str, ...]:
        return tuple(_tokenize(self.text.lower()))


@dataclass
class IsolationReport:
    surfaces: int = 0
    documents: int = 0
    collisions: list[dict] = field(default_factory=list)
    near_collisions: list[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.collisions

    def to_dict(self) -> dict:
        return {
            "surfaces_checked": self.surfaces,
            "reference_documents": self.documents,
            "collisions": self.collisions,
            "near_collisions": self.near_collisions,
            "ok": self.ok,
        }


def collect_surfaces(spec) -> list[Surface]:
    """Every entity surface, alias and identifier value in the worldspec."""
    out: list[Surface] = []
    for entity in spec.entities:
        out.append(Surface(entity.canonical_name, entity.id, "canonical"))
        out.extend(Surface(a.alias, entity.id, "alias") for a in entity.aliases)
        out.extend(Surface(v, entity.id, "identifier") for v in entity.identifiers.values())
    # dedupe on (text, entity, kind) while keeping a stable order
    seen: set[tuple[str, str, str]] = set()
    unique: list[Surface] = []
    for s in out:
        key = (s.text, s.entity, s.kind)
        if key in seen or not s.tokens:
            continue
        seen.add(key)
        unique.append(s)
    return unique


def _match_parts(parts: tuple[str, ...], pat: tuple[str, ...]) -> bool:
    """Path.glob-style match of relative path components; ``**`` spans zero or more directories."""
    if not pat:
        return not parts
    if pat[0] == "**":
        return any(_match_parts(parts[i:], pat[1:]) for i in range(len(parts) + 1))
    return (
        bool(parts) and fnmatch.fnmatchcase(parts[0], pat[0]) and _match_parts(parts[1:], pat[1:])
    )


def load_reference_texts(root: Path, pattern: str = "**/*.txt") -> dict[str, str]:
    """``{relative path: text}`` over the real corpus's reference-text tree.

    Walks with ``followlinks=True``: a lane worktree links ``documents/`` and ``scan-converted/`` from the main
    checkout (scripts/records/new_lane.sh), and ``Path.glob`` on 3.12 does not descend into a symlinked directory for
    ``**`` (the old worktree-only red of test_reference_tree_is_present). Keys stay relative to ``root`` THROUGH the
    link, never resolved. A directory already visited (by its real path) is not entered again, so a symlink loop
    terminates. On a tree without directory symlinks the result equals the old ``sorted(root.glob(pattern))`` one.
    """
    root = Path(root)
    pat = tuple(p for p in pattern.split("/") if p not in ("", "."))
    seen: set[str] = set()
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        real = os.path.realpath(dirpath)
        if real in seen:
            dirnames[:] = []
            continue
        seen.add(real)
        dirnames.sort()
        for name in filenames:
            p = Path(dirpath) / name
            rel = p.relative_to(root)
            if _match_parts(rel.parts, pat) and p.is_file():
                out[str(rel)] = p.read_text(encoding="utf-8", errors="replace")
    return dict(sorted(out.items(), key=lambda kv: Path(kv[0]).parts))


def check_isolation(
    spec, docs: dict[str, str], *, threshold: float = DEFAULT_THRESHOLD
) -> IsolationReport:
    """Assert zero surface collision between the worldspec and the real corpus."""
    surfaces = collect_surfaces(spec)
    report = IsolationReport(surfaces=len(surfaces), documents=len(docs))
    if not surfaces or not docs:
        return report

    needed_n = sorted({len(s.tokens) for s in surfaces})
    # n-gram index per required n, plus the flat unigram vocabulary for the
    # near-collision ratio. Built once over the whole reference tree.
    ngram_docs: dict[tuple[str, int], set[str]] = defaultdict(set)
    vocabulary: set[str] = set()
    for doc_id, text in docs.items():
        words = _tokenize(text.lower())
        vocabulary.update(words)
        for n in needed_n:
            if len(words) < n:
                continue
            grams = {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}
            for gram in grams:
                ngram_docs[(gram, n)].add(doc_id)

    for s in surfaces:
        n = len(s.tokens)
        gram = " ".join(s.tokens)
        hits = sorted(ngram_docs.get((gram, n), ()))
        if hits:
            report.collisions.append(
                {
                    "surface": s.text,
                    "entity": s.entity,
                    "kind": s.kind,
                    "documents": hits[:10],
                    "document_count": len(hits),
                }
            )
            continue
        present = sum(1 for t in s.tokens if t in vocabulary)
        ratio = present / n
        if ratio >= threshold:
            report.near_collisions.append(
                {
                    "surface": s.text,
                    "entity": s.entity,
                    "kind": s.kind,
                    "token_overlap": round(ratio, 4),
                }
            )
    report.collisions.sort(key=lambda c: (-c["document_count"], c["surface"]))
    report.near_collisions.sort(key=lambda c: (-c["token_overlap"], c["surface"]))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="T-W3: assert a synthetic worldspec's surfaces do not collide with the "
        "real corpus's reference texts."
    )
    parser.add_argument(
        "worldspec", nargs="?", default=str(DEFAULT_WORLDSPEC), help="path to the worldspec JSON"
    )
    parser.add_argument(
        "--reference-root",
        type=Path,
        default=DEFAULT_REFERENCE_ROOT,
        help="real-corpus reference-text tree (default: eval/real/corpus)",
    )
    parser.add_argument("--pattern", default="**/*.txt")
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_THRESHOLD,
        help="token-overlap ratio at/above which a non-colliding surface is REPORTED",
    )
    parser.add_argument("--json", type=Path, default=None, help="write the full report here")
    args = parser.parse_args(argv)

    ws = _load_sibling("worldspec")
    spec = ws.load_worldspec(Path(args.worldspec))
    docs = load_reference_texts(args.reference_root, args.pattern)
    report = check_isolation(spec, docs, threshold=args.threshold)

    if args.json:
        Path(args.json).write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    for c in report.near_collisions:
        print(
            f"NEAR-COLLISION {c['surface']!r} ({c['entity']}, {c['kind']}): "
            f"token overlap {c['token_overlap']}",
            file=sys.stderr,
        )
    for c in report.collisions:
        print(
            f"COLLISION {c['surface']!r} ({c['entity']}, {c['kind']}) occurs verbatim in "
            f"{c['document_count']} real document(s): {c['documents']}",
            file=sys.stderr,
        )
    if not report.ok:
        print(
            f"domain-isolation: FAILED ({len(report.collisions)} collision(s) over "
            f"{report.surfaces} surfaces / {report.documents} reference documents)",
            file=sys.stderr,
        )
        return 1
    print(
        f"domain-isolation: OK ({report.surfaces} surfaces vs {report.documents} reference "
        f"documents, 0 collisions, {len(report.near_collisions)} near-collision(s) reported)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
