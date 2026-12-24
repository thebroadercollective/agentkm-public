"""E8 §A5 identity leg — the DEPLOYED registry splitter, replayed over the live canon.

Registered as the ``rechunk`` subcommand of ``eval/tools/lang_identity_check.py``.
"""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from km.common.config import get_tokenizer
from km.common.spanmap import read_canon_file
from km.ingest import chunk as chunk_mod


def onswitch_terminators(old_active: frozenset[str], new_active: frozenset[str]) -> str:
    """The no-space sentence terminators the on-switch ADDS — the characters that can move a
    span boundary. Derived from the registry (`KNOWN[...].sentence_terminators` filtered by
    `terminator_needs_space`), which is the same data `nospace_terminator_class` reads, so the
    leg's expectation and the splitter cannot drift apart."""
    from km.common.lang import KNOWN

    def chars(codes) -> list[str]:
        # REGISTRY order, not codepoint order: the character class the splitter builds is
        # `"".join(KNOWN[c].sentence_terminators ...)` over sorted(active), so reporting the
        # added characters in that same order keeps the leg's line readable next to the pattern.
        out: list[str] = []
        for code in sorted(codes):
            if KNOWN[code].terminator_needs_space:
                continue
            out.extend(ch for ch in KNOWN[code].sentence_terminators if ch not in out)
        return out

    old_chars = set(chars(old_active))
    return "".join(ch for ch in chars(new_active) if ch not in old_chars)


def parse_active(spec: str) -> frozenset[str]:
    from lang_identity.paragraphs import parse_active as _parse

    return _parse(spec)


def cmd_rechunk_onswitch(args: argparse.Namespace) -> int:
    """E9 B1 5b — the SPLITTER on-switch, itemised.

    `sentence_split_regex` is the one place `[languages].active` reaches the chunker: each
    active language whose terminators need no following whitespace contributes a lookbehind
    branch. So the pre-registered expectation is mechanical, not hopeful — a file whose text
    holds NONE of the added terminator characters CANNOT repack, and a changed file with zero
    of them is a defect in the splitter, not a surprise about the corpus.

    Reports per changed file: `old_span_count`, `new_span_count`, and the count of added
    terminator characters in the file. FILESYSTEM ONLY, same construction as the E8 leg
    (empty `paragraph_langs`/`figures`/`quoted_spans`, markdown path, per-file error capture).
    """
    from km.common.lang import sentence_split_regex

    root = Path(__file__).resolve().parents[3]
    cfg = tomllib.loads((root / "km.toml").read_text(encoding="utf-8"))
    tokenizer = get_tokenizer(cfg)
    old_active = parse_active(args.old_active)
    new_active = parse_active(args.new_active)
    old_pattern = sentence_split_regex({"languages": {"active": sorted(old_active)}})
    new_pattern = sentence_split_regex({"languages": {"active": sorted(new_active)}})
    added = onswitch_terminators(old_active, new_active)

    canon_dir = Path(args.canon_dir)
    files = sorted(canon_dir.glob("*.txt"))
    if getattr(args, "limit", 0):
        files = files[: args.limit]
    if not files:
        print(f"FAIL: no canon files under {canon_dir}")
        return 2

    print(f"5b  active sets        : old={sorted(old_active)} new={sorted(new_active)}")
    print(f"5b  old split pattern  : {old_pattern.pattern!r}")
    print(f"5b  new split pattern  : {new_pattern.pattern!r}")
    print(f"5b  added terminators  : {added!r}")

    changed: list[dict] = []
    errored: list[tuple[str, str]] = []
    violations: list[dict] = []
    for i, path in enumerate(files, 1):
        canonical = read_canon_file(path)  # verbatim bytes (OI-641)
        try:
            old = _run_pass(canonical, old_pattern, cfg=cfg, tokenizer=tokenizer)
            new = _run_pass(canonical, new_pattern, cfg=cfg, tokenizer=tokenizer)
        except chunk_mod.ChunkTooLong as exc:
            errored.append((path.name, f"ChunkTooLong {exc.detail}"))
            continue
        except Exception as exc:  # a verdict, not a traceback (same rule as the E8 leg)
            errored.append((path.name, f"{type(exc).__name__}: {exc}"))
            continue
        terminator_count = sum(canonical.count(ch) for ch in added)
        if old != new:
            row = {
                "file": path.name,
                "old_span_count": len(old),
                "new_span_count": len(new),
                "added_terminators_in_file": terminator_count,
            }
            changed.append(row)
            if terminator_count == 0:
                violations.append(row)
        if i % 20 == 0:
            print(f"  … {i}/{len(files)} files, {len(changed)} changed, {len(errored)} errored")

    print(f"5b  files compared     : {len(files)}")
    print(f"5b  changed files      : {len(changed)}")
    print(f"5b  errored files      : {len(errored)}")
    for row in changed:
        print("  CHANGED", json.dumps(row, ensure_ascii=False))
    for name, why in errored[:10]:
        print(f"  ERROR   {name}  {why}")
    for row in violations:
        print("  VIOLATION", json.dumps(row, ensure_ascii=False))
    ok = not errored and not violations
    print(
        "VERDICT: PASS — every repacked file carries at least one added terminator"
        if ok
        else "VERDICT: FAIL — see the VIOLATION and ERROR lines above"
    )
    return 0 if ok else 1


def replay_drafts(
    canonical: str,
    *,
    cfg: dict,
    tokenizer,
    meta: Mapping[str, Any] | None = None,
    doc_language: str = "en",
    source_type: str = "other",
) -> list[chunk_mod.ChunkDraft]:
    """`chunk_document` over `canonical` with the LANGUAGE inputs read from `meta` exactly as the
    production chunk stage reads `documents.meta` (`meta.get(key) or []`, src/km/ingest/chunk.py
    `prepare_chunks`): `paragraph_langs` AND `paragraph_context` (W9EA-463, CL-2 branch review
    MINOR-7 — without the context a CODE-ONLY chunk replays `und` where production stores the
    context label). `meta=None` is the recorded legs' construction (every language input empty),
    which never moves a span or a kind.

    LANGUAGE INPUTS ONLY — NOT full production parity (lane A1 review r1 MINOR-2). `prepare_chunks`
    also passes `figures`, `quoted_spans_canonical`, `frontmatter_spans`, `figure_text_spans`,
    `plain_text`, `cap_count`, `held_spans` and `split_spans` (and `doc.language`); none is read here
    (figures / quoted spans are passed EMPTY). figure_text_spans and quoted spans move chunk BOUNDARIES,
    so a replay of a figure-bearing or EML document through this helper does not reproduce its
    production spans. Pass `doc_language` and `source_type` explicitly (the defaults "en" / "other"
    are the recorded legs')."""
    m = meta or {}
    return chunk_mod.chunk_document(
        canonical,
        doc_language=doc_language,
        paragraph_langs=m.get("paragraph_langs") or [],
        figures=[],
        quoted_spans=[],
        source_type=source_type,
        tokenizer=tokenizer,
        cfg=cfg,
        paragraph_context=m.get("paragraph_context") or [],
    )


def _run_pass(
    canonical: str, pattern: re.Pattern[str], *, cfg: dict, tokenizer
) -> list[tuple[str, int, int]]:
    """One chunking pass with `pattern` forced in — shared by both rechunk modes."""
    real = chunk_mod.sentence_split_regex
    setattr(chunk_mod, "sentence_split_regex", lambda _cfg=None: pattern)  # noqa: B010
    try:
        drafts = replay_drafts(canonical, cfg=cfg, tokenizer=tokenizer)
    finally:
        setattr(chunk_mod, "sentence_split_regex", real)  # noqa: B010
    return [(d.kind, d.char_start, d.char_end) for d in drafts]


def cmd_rechunk(args: argparse.Namespace) -> int:
    """E8 §A5 identity leg — the DEPLOYED registry pattern, replayed over the live canon.

    ⚠ Read what this leg is, honestly (Fable review, session 64). With the shipped active set
    `{en, ru}` the registry's compiled pattern EQUALS the pinned `_SENT_SPLIT`, so the two
    passes below apply the same pattern twice: the run is a self-comparison and cannot detect
    a packing change that a different active set would cause. What it DOES demonstrate, which
    is what §A5's safety case actually needs, is:

      (a) the pattern derived from the DEPLOYED `km.toml` is byte-identical to the pinned RU/EN
          rule (printed, and asserted by the `changed = 0` criterion only in combination with
          (a) — a differing pattern would make the comparison meaningful again); and
      (b) all live canon files still chunk end-to-end through the registry-fed splitter, with
          no `ChunkTooLong` and no exception, i.e. threading `sent_split` broke nothing.

    The atom-level identity of the two patterns is pinned separately by
    `test_registry_splitter_is_byte_identical_to_the_pinned_ru_en_rule`.

    FILESYSTEM ONLY — no database read, by construction:

    * `paragraph_langs` is passed EMPTY. It feeds `_span_language` only, i.e. the `language`
      FIELD of a draft; it cannot move a span or a kind. The compared output is
      (kind, char_start, char_end) per draft, so the demonstration needs no `documents.meta`
      read and therefore no OI-201 query at all.
    * every file is chunked through the markdown path (`source_type="other"`). The `code` path
      (`_chunk_code`, src/km/ingest/chunk.py) never calls the sentence splitter, so it is out
      of this demonstration's scope by construction rather than by omission.
    * `figures`, `quoted_spans` and `frontmatter_spans` are ALSO passed empty, while production
      reads them from `documents.meta`. So these are not production drafts — `[[FIGURE …]]`
      placeholders stay text drafts here. Identical on both passes, so the diff is unaffected;
      it does mean leg (b) exercises the markdown packing path, not each document's exact
      production inputs.
    * `ChunkTooLong` is caught PER FILE and reported as a row of the verdict, never allowed to
      abort the run with a traceback: the corpus has none today (its 6 quarantines are all
      `PARSE_COVERAGE`), but the E-smoke corpus differs and a crash is not a verdict.
    """
    if getattr(args, "old_active", None) or getattr(args, "new_active", None):
        # E9 B1 5b — the on-switch mode. Without these flags everything below is byte-identical
        # to E8's recorded §A5 demonstration.
        if not (getattr(args, "old_active", None) and getattr(args, "new_active", None)):
            print("FAIL: --old-active and --new-active must be given together")
            return 2
        return cmd_rechunk_onswitch(args)
    root = Path(__file__).resolve().parents[3]
    cfg = tomllib.loads((root / "km.toml").read_text(encoding="utf-8"))
    tokenizer = get_tokenizer(cfg)
    old_pattern = re.compile(r"(?<=[.!?…])\s+")
    canon_dir = Path(args.canon_dir)
    files = sorted(canon_dir.glob("*.txt"))
    if getattr(args, "limit", 0):  # E9 B1: dry-run slicing only; 0 (the default) = every file
        files = files[: args.limit]
    if not files:
        print(f"FAIL: no canon files under {canon_dir}")
        return 2

    new_pattern = chunk_mod.sentence_split_regex(cfg)
    same_pattern = new_pattern.pattern == old_pattern.pattern
    print(f"active split pattern : {new_pattern.pattern!r}")
    print(f"pinned RU/EN pattern : {old_pattern.pattern!r}")
    print(f"patterns identical   : {same_pattern}  (leg (a))")
    if same_pattern:
        print(
            "NOTE: identical patterns ⇒ the span comparison below is a SELF-comparison. "
            "It demonstrates leg (b) (every canon file still chunks), not span identity "
            "across a pattern change."
        )
    changed: list[str] = []
    errored: list[tuple[str, str]] = []
    for i, path in enumerate(files, 1):
        canonical = read_canon_file(path)  # verbatim bytes (OI-641)
        try:
            old = _run_pass(canonical, old_pattern, cfg=cfg, tokenizer=tokenizer)
            new = _run_pass(canonical, new_pattern, cfg=cfg, tokenizer=tokenizer)
        except chunk_mod.ChunkTooLong as exc:
            # A verdict, not a traceback: the E-smoke corpus is not this corpus.
            errored.append((path.name, f"ChunkTooLong {exc.detail}"))
            continue
        except Exception as exc:  # report and keep going, same reason (ruff select has no BLE)
            errored.append((path.name, f"{type(exc).__name__}: {exc}"))
            continue
        if old != new:
            changed.append(path.name)
        if i % 20 == 0:
            print(f"  … {i}/{len(files)} files, {len(changed)} changed, {len(errored)} errored")
    print(f"files compared : {len(files)}")
    print(f"changed files  : {len(changed)}")
    print(f"errored files  : {len(errored)}")
    for name in changed[:10]:
        print(f"  CHANGED {name}")
    for name, why in errored[:10]:
        print(f"  ERROR   {name}  {why}")
    ok = not changed and not errored and same_pattern
    print(
        "PASS — deployed pattern == pinned RU/EN rule, every canon file chunked, zero changed spans"
        if ok
        else "FAIL — see the pattern line, the CHANGED list and the ERROR list above"
    )
    return 0 if ok else 1


def register(subparsers: argparse._SubParsersAction) -> None:
    p_rechunk = subparsers.add_parser(
        "rechunk", help="E8 A5: OLD vs NEW chunk packing over the canon"
    )
    p_rechunk.add_argument("--canon-dir", default="/srv/km/derived/canon")
    p_rechunk.add_argument("--limit", type=int, default=0, help="0 = every file")
    p_rechunk.add_argument(
        "--old-active",
        default=None,
        help="E9 B1 5b on-switch mode: the PRE-activation [languages].active set, comma "
        "separated. Requires --new-active. Without both, the E8 §A5 leg runs unchanged.",
    )
    p_rechunk.add_argument(
        "--new-active",
        default=None,
        help="E9 B1 5b on-switch mode: the POST-activation active set (e.g. 'en,ru,zh').",
    )
    p_rechunk.set_defaults(func=cmd_rechunk)
