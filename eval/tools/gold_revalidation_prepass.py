"""Deterministic pre-pass for the E5 leg-1 synthetic-gold re-validation (session 58).

Machine-checkable half of the D-IMPL-226 leg-1 audit: span reachability, surface
substring integrity, offset correctness, schema completeness, and (flag-only) value_norm
arithmetic — over the three load-bearing sets named by the plan
(``docs/plans/evolution-2/e5-leg1-plan.md``). Everything here is a pure function of repo
files; no DB, no endpoints.

Per-set offset semantics (verified against the live data before this was written):
- W2 extraction: ``doc_char_start`` is doc-relative and exact; ``span.char_start/end``
  are passage-relative and exact.
- eval/gold contradiction: span offsets are NOT doc-relative (basis unrecorded) — the
  deterministic check is quote-substring-of-doc only.
- eval/gold resolution: no offsets; surfaces must be substrings of their contexts.

Substring CONTRACT (plan review delta F1): ``entities[].surface`` and ``span.quote``
only. Claim ``entity_surface`` misses emit advisory ``CLAIM_SURFACE_UNANCHORED``;
``attribute_surface`` is abstractive by design and is NOT checked.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

# Plan review delta F1: the pre-registered OI-163 offender list. A prepass result that
# differs from this exact set on SURFACE_NOT_SUBSTRING is a stop-and-reconcile, not a
# proceed (plan §Risks).
PREREGISTERED_SURFACE_OFFENDERS = frozenset(
    {"ext-0210", "ext-0381", "ext-0392", "ext-0988", "ext-1236", "ext-1428", "ext-2000"}
)

# Units the norm check can verify without a real units library. Values are the factor
# to SI base units as the gold's value_norm.si uses them. Unknown units are counted as
# unchecked, never flagged.
_SI_FACTORS = {
    "L/s": 1e-3,  # m^3/s
    "moves/h": 1 / 3600.0,
    "h": 3600.0,
    "s": 1.0,
    "min": 60.0,
    "%": 0.01,
    "kW": 1e3,
    "W": 1.0,
    "kPa": 1e3,
    "Pa": 1.0,
    "MPa": 1e6,
    "bar": 1e5,
    "mm": 1e-3,
    "cm": 1e-2,
    "m": 1.0,
    "km": 1e3,
    "kg": 1.0,
    "g": 1e-3,
    "t": 1e3,
    "V": 1.0,
    "A": 1.0,
    "Hz": 1.0,
    "months": 2629800.0,  # gold convention: 1/12 Julian year in seconds
    "days": 86400.0,
    "°C": None,  # affine, not multiplicative — never checkable here
}

_EXT_REQUIRED = (
    "id",
    "text",
    "doc",
    "doc_char_start",
    "source_type",
    "language",
    "entities",
    "claims",
)
_CONTRA_EXPECTED_VOCAB = frozenset(
    {
        "hard",
        "requirement_gap",
        "governance",
        "scope_mismatch",
        "bounds_anomaly",
        "semantic_advisory",
        "none",
    }
)
_RES_LABEL_VOCAB = frozenset({"same", "different"})
_RES_TRAP_VOCAB = frozenset({"cross_script_twin", "homonym", "alias_variant", "plain"})


def _finding(item_id: str, code: str, field: str, note: str) -> dict[str, Any]:
    return {"id": item_id, "code": code, "field": field, "note": note}


def _read_doc(root: Path, rel: str, cache: dict[str, str | None]) -> str | None:
    if rel not in cache:
        p = root / rel
        cache[rel] = p.read_text(encoding="utf-8") if p.is_file() else None
    return cache[rel]


def check_extraction_item(
    item: dict[str, Any], doc_root: Path, cache: dict[str, str | None]
) -> list[dict[str, Any]]:
    """All deterministic checks for one W2 extraction gold item."""
    out: list[dict[str, Any]] = []
    iid = item.get("id", "<no-id>")
    missing = [k for k in _EXT_REQUIRED if k not in item]
    if missing:
        out.append(_finding(iid, "SCHEMA_INVALID", ",".join(missing), "required field(s) absent"))
        return out
    text = item["text"]

    doc = _read_doc(doc_root, item["doc"], cache)
    if doc is None:
        out.append(_finding(iid, "OFFSET_WRONG", "doc", f"document not found: {item['doc']}"))
    else:
        start = item["doc_char_start"]
        if doc[start : start + len(text)] != text:
            out.append(
                _finding(
                    iid,
                    "OFFSET_WRONG",
                    "doc_char_start",
                    f"text not at offset {start} in {item['doc']}",
                )
            )

    for i, ent in enumerate(item["entities"]):
        surface = ent.get("surface")
        if not surface:
            out.append(_finding(iid, "SCHEMA_INVALID", f"entities[{i}].surface", "empty surface"))
        elif surface not in text:
            out.append(_finding(iid, "SURFACE_NOT_SUBSTRING", f"entities[{i}].surface", surface))

    for i, claim in enumerate(item["claims"]):
        span = claim.get("span") or {}
        quote = span.get("quote")
        if not quote:
            out.append(_finding(iid, "SCHEMA_INVALID", f"claims[{i}].span.quote", "missing quote"))
        else:
            if quote not in text:
                out.append(
                    _finding(
                        iid,
                        "SPAN_UNREACHABLE",
                        f"claims[{i}].span.quote",
                        "quote not in passage text",
                    )
                )
            cs, ce = span.get("char_start"), span.get("char_end")
            if isinstance(cs, int) and isinstance(ce, int) and text[cs:ce] != quote:
                out.append(
                    _finding(iid, "OFFSET_WRONG", f"claims[{i}].span", f"text[{cs}:{ce}] != quote")
                )
        ent_surface = claim.get("entity_surface")
        if ent_surface and ent_surface not in text:
            out.append(
                _finding(
                    iid, "CLAIM_SURFACE_UNANCHORED", f"claims[{i}].entity_surface", ent_surface
                )
            )
        out.extend(_check_norm(iid, f"claims[{i}]", claim))
    return out


def _check_norm(item_id: str, field: str, claim: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag-only value_norm arithmetic check for quantity claims with known units."""
    if claim.get("value_type") != "quantity":
        return []
    norm = claim.get("value_norm") or {}
    mag, unit, si = norm.get("mag"), norm.get("unit"), norm.get("si")
    if not isinstance(mag, int | float) or not isinstance(si, int | float):
        return []
    factor = _SI_FACTORS.get(unit or "")
    if factor is None:
        return []  # unknown or affine unit: unchecked, never flagged
    expect = mag * factor
    tol = max(abs(expect) * 1e-6, 1e-12)
    if abs(si - expect) > tol:
        return [
            _finding(
                item_id, "NORM_WRONG", f"{field}.value_norm", f"si={si} but {mag} {unit} = {expect}"
            )
        ]
    return []


def check_contradiction_pair(
    pair: dict[str, Any], doc_root: Path, cache: dict[str, str | None]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    iid = pair.get("id", "<no-id>")
    if pair.get("expected") not in _CONTRA_EXPECTED_VOCAB:
        out.append(
            _finding(
                iid, "SCHEMA_INVALID", "expected", f"label {pair.get('expected')!r} not in vocab"
            )
        )
    for side in ("a", "b"):
        body = pair.get(side) or {}
        rel = body.get("doc")
        quote = ((body.get("claim") or {}).get("span") or {}).get("quote")
        if not rel or not quote:
            out.append(_finding(iid, "SCHEMA_INVALID", side, "missing doc or span.quote"))
            continue
        doc = _read_doc(doc_root, rel, cache)
        if doc is None:
            out.append(
                _finding(iid, "SPAN_UNREACHABLE", f"{side}.doc", f"document not found: {rel}")
            )
        elif quote not in doc:
            # NOTE: contradiction span offsets are not doc-relative; substring is the contract.
            out.append(
                _finding(
                    iid, "SPAN_UNREACHABLE", f"{side}.claim.span.quote", "quote not in document"
                )
            )
    return out


def check_resolution_pair(
    pair: dict[str, Any], doc_root: Path, cache: dict[str, str | None]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    iid = pair.get("id", "<no-id>")
    if pair.get("label") not in _RES_LABEL_VOCAB:
        out.append(
            _finding(iid, "SCHEMA_INVALID", "label", f"label {pair.get('label')!r} not in vocab")
        )
    if pair.get("trap") not in _RES_TRAP_VOCAB:
        out.append(
            _finding(iid, "SCHEMA_INVALID", "trap", f"trap {pair.get('trap')!r} not in vocab")
        )
    for side in ("a", "b"):
        body = pair.get(side) or {}
        surface, context, rel = body.get("surface"), body.get("context"), body.get("doc")
        if not surface or not context:
            out.append(_finding(iid, "SCHEMA_INVALID", side, "missing surface or context"))
            continue
        if surface not in context:
            out.append(_finding(iid, "SURFACE_NOT_SUBSTRING", f"{side}.surface", surface))
        if rel and _read_doc(doc_root, rel, cache) is None:
            out.append(
                _finding(iid, "SPAN_UNREACHABLE", f"{side}.doc", f"document not found: {rel}")
            )
    return out


def _run_set(path: Path, doc_root: Path, checker) -> tuple[int, list[dict[str, Any]], set[str]]:
    cache: dict[str, str | None] = {}
    findings: list[dict[str, Any]] = []
    ids: set[str] = set()
    n = 0
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            item = json.loads(line)
            n += 1
            iid = item.get("id", "<no-id>")
            if iid in ids:
                findings.append(_finding(iid, "SCHEMA_INVALID", "id", "duplicate id"))
            ids.add(iid)
            findings.extend(checker(item, doc_root, cache))
    return n, findings, ids


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo-root", type=Path, default=Path("."))
    ap.add_argument("--out", type=Path, required=True, help="findings JSONL output path")
    args = ap.parse_args(argv)
    root = args.repo_root

    sets = [
        (
            "extraction-w2",
            root / "eval/synthetic-run/gold/extraction/passages.jsonl",
            root / "eval/synthetic-run",
            check_extraction_item,
        ),
        (
            "contradiction",
            root / "eval/gold/contradiction/pairs.jsonl",
            root / "eval/corpus",
            check_contradiction_pair,
        ),
        (
            "resolution",
            root / "eval/gold/resolution/pairs.jsonl",
            root / "eval/corpus",
            check_resolution_pair,
        ),
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {}
    surface_offenders: set[str] = set()
    with args.out.open("w", encoding="utf-8") as out_fh:
        for name, path, doc_root, checker in sets:
            n, findings, _ = _run_set(path, doc_root, checker)
            by_code: dict[str, int] = {}
            for f in findings:
                f["set"] = name
                by_code[f["code"]] = by_code.get(f["code"], 0) + 1
                out_fh.write(json.dumps(f, ensure_ascii=False) + "\n")
                if name == "extraction-w2" and f["code"] == "SURFACE_NOT_SUBSTRING":
                    surface_offenders.add(f["id"])
            summary[name] = {"items": n, "findings": len(findings), "by_code": by_code}

    prereg_match = surface_offenders == set(PREREGISTERED_SURFACE_OFFENDERS)
    summary["oi163_preregistration"] = {
        "expected": sorted(PREREGISTERED_SURFACE_OFFENDERS),
        "observed": sorted(surface_offenders),
        "match": prereg_match,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    # Exit nonzero when the pre-registered OI-163 list does not reproduce: plan stop rule.
    return 0 if prereg_match else 2


if __name__ == "__main__":
    raise SystemExit(main())
