#!/usr/bin/env python3
"""km-ocr CER/WER against the Fable OCR silver (Evolution-2 E5 leg 3, task L3-T3).

Scores the **persisted** km-ocr markdown (the pagetext JSON's ``markdown`` field — no
endpoint is called, OI-191's discharge path) against the leg-3 silver text produced by
``ocr_silver_align.py``, and rolls the per-page records up by stratum.

No DB, no endpoints, no network. Reads files, writes files.

Symmetric canonicalization
--------------------------
The OCR side goes through ``ocr_silver_align.canonicalize`` — the SAME function, imported,
that produced the silver (BINDING review delta F5). The silver file is already canonical
and is therefore **not** re-canonicalized: doing so would shift the uncertainty-mask
offsets, which index into the silver text exactly as written by ``resolve``.

The uncertain-region exclusion mechanism (documented precisely, as required)
---------------------------------------------------------------------------
Uncertain regions must leave BOTH the numerator and the denominator, and must do so
*consistently* — dropping characters from the silver while scoring against the full OCR
text would count the OCR's rendering of an excluded region as insertions. The mechanism:

1. Align the FULL silver (uncertain regions still in place, holding pass-1's reading or a
   U+FFFD sentinel — they are what anchors the alignment) against the FULL canonical OCR
   text with ``difflib.SequenceMatcher(autojunk=False)``.
2. Walk the opcodes. ``equal`` and ``delete`` blocks are first **split at the uncertain
   spans' boundaries** — their two sides are index-parallel (``equal``) or the OCR side is
   empty (``delete``), so a sub-block's OCR span is exact — which keeps a small uncertain
   region from excising the whole agreeing run it sits inside. ``replace`` and ``insert``
   blocks are not split (their sides have different lengths, so a cut point on the silver
   side has no exact OCR counterpart) and are handled whole.
   A block whose silver span ``[i1, i2)`` overlaps any uncertain span is then **dropped
   from both sides** — its silver characters and the OCR characters aligned to them are
   excluded. A zero-length (pure-insertion) block is dropped when its insertion point lies
   within, or on the boundary of, an uncertain span.
3. Concatenate the surviving silver blocks into ``silver_kept`` and the surviving OCR
   blocks into ``ocr_kept``.
4. ``cer = Levenshtein(silver_kept, ocr_kept) / len(silver_kept)`` and
   ``wer = Levenshtein(silver_kept.split(), ocr_kept.split()) / len(silver_kept.split())``,
   using ``rapidfuzz.distance.Levenshtein`` — the same primitive as
   ``km.evalx.scoring.ocr``, so the two OCR scorers agree by construction.

The WER language rule (E9 B2, plan §B2 item 5)
----------------------------------------------
``silver.split()`` is a whitespace tokenizer, so a WER computed that way is meaningless on
a script that does not separate words with whitespace. The page's language comes from
``--language`` when given, else from the registry read
``language_for_script(dominant_script(silver)[0], active_set={"en","ru","zh"})``. When the
resolved language's :class:`km.common.lang.LanguageSpec` has ``whitespace_words=False``
(zh), the record carries ``wer: null`` and ``token_distance: null`` with a recorded
``wer_reason``; CER is unaffected. LATIN and CYRILLIC are shared scripts, so the inference
returns ``None`` for every EN/RU page and the fallback is today's behaviour — the emitted
``wer`` on the committed ``eval/silver/ocr-fable-ru/`` fixtures is bit-identical
(``tests/unit/eval_tools/test_ocr_silver_score.py``).

Properties this buys: with an EMPTY mask, steps 1–3 are the identity and the numbers are
exactly the full-page CER/WER; with a mask, the excluded material is removed from both
strings before a single true edit distance is taken (not a sum of per-block distances), so
the score is a real edit distance over the certain material. Its one honest weakness is
inherited from difflib: the *attribution* of OCR characters to an uncertain silver region
is the alignment's opinion, so a wildly misaligned page can excise slightly more or less
OCR text than a human would. ``excluded_ocr_chars`` is reported so that is visible.

Degenerate pages (F4 and its neighbour)
---------------------------------------
* ``silver_chars == 0`` -> verdict ``n/a-blank`` (BINDING F4): no CER/WER, excluded from
  every rollup mean, counted in its own row.
* ``scored_silver_chars == 0`` while ``silver_chars > 0`` (a page that is entirely
  uncertain) -> verdict ``n/a-all-uncertain``, same treatment. This case is not named in
  F4 but is the same division-by-zero hazard; it gets its own verdict rather than a
  silently-fabricated 0.0 or 1.0.

Every number this module emits carries the pinned trust label ``Fable-silver (machine,
OCR)`` (BINDING F12).

CLI
---
    ocr_silver_score.py score --page-id <id> --silver silver.txt [--mask mask.json] \\
        [--language zh] \\
        --ocr-json /srv/km/derived/pagetext/<sha>/NNNN.json --out-jsonl records.jsonl

    ocr_silver_score.py rollup --records records.jsonl [--manifest sample.json] \\
        --field language --field layout --out rollup.json [--markdown rollup.md]
"""

from __future__ import annotations

import argparse
import difflib
import json
import statistics
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from rapidfuzz.distance import Levenshtein

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:  # pragma: no cover - import bootstrap
        sys.path.insert(0, str(_p))

from ocr_silver_align import TRUST_LABEL, UNCERTAIN_SENTINEL, canonical_text  # noqa: E402

from km.common.lang import KNOWN, dominant_script, language_for_script  # noqa: E402

__all__ = [
    "TRUST_LABEL",
    "load_ocr_conf",
    "load_ocr_markdown",
    "main",
    "manifest_index",
    "resolve_language",
    "rollup",
    "score_page",
]

#: The registry active-set the transcript-language inference is read against. Deliberately a
#: LITERAL, not ``km.common.lang.active()``: this scorer is offline tooling and must resolve a
#: Han transcript to ``zh`` whether or not ``km.toml [languages].active`` carries zh yet (E9 B1
#: lands that flip; B2's OCR probe runs before it). LATIN and CYRILLIC are shared scripts, so
#: ``language_for_script`` returns None for them under ANY active set — which is exactly why
#: every RU/EN page keeps today's behaviour (see :func:`resolve_language`).
LANGUAGE_INFERENCE_ACTIVE_SET = frozenset({"en", "ru", "zh"})

#: Recorded on the record when the WER is suppressed rather than computed.
WER_REASON_NO_WHITESPACE_WORDS = (
    "language {code!r} has whitespace_words=False; a whitespace-split WER is a degenerate "
    "number on this script (E9 B2 / plan §B2 item 5) — CER is the reported metric"
)

VERDICT_SCORED = "scored"
VERDICT_BLANK = "n/a-blank"
VERDICT_ALL_UNCERTAIN = "n/a-all-uncertain"
DEFAULT_FIELDS = ("language", "layout_class", "quality_tier", "runaway")


# --------------------------------------------------------------------------- inputs


def _load_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_manifest(path: Path) -> Any:
    """Load a leg-3 sample manifest — JSON, or the sampler's native JSONL.

    ``ocr_silver_sample.py sample`` writes JSONL with a ``{"_header": true, ...}``
    first row; ``json.loads`` on that whole file raises "Extra data" (whole-change
    review finding 2). Accept both: try JSON first, fall back to JSONL with header
    rows skipped.
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        return [r for r in rows if not (isinstance(r, dict) and r.get("_header"))]


def load_ocr_markdown(path: str | Path) -> str:
    """Read the persisted km-ocr markdown out of a pagetext JSON (fail loud)."""
    payload = _load_json(Path(path))
    if not isinstance(payload, dict) or "markdown" not in payload:
        raise ValueError(f"{path}: pagetext JSON has no 'markdown' field")
    markdown = payload["markdown"]
    if not isinstance(markdown, str):
        raise ValueError(f"{path}: pagetext 'markdown' is {type(markdown).__name__}, not str")
    return markdown


def load_ocr_conf(path: str | Path) -> float | None:
    """Read ``ocr_conf`` from a pagetext JSON (``None`` when absent) for the correlation."""
    payload = _load_json(Path(path))
    value = payload.get("ocr_conf") if isinstance(payload, dict) else None
    return float(value) if isinstance(value, int | float) else None


def load_uncertain_spans(path: str | Path | None) -> list[tuple[int, int]]:
    """Read the uncertainty mask written by ``ocr_silver_align.py resolve``."""
    if path is None:
        return []
    payload = _load_json(Path(path))
    spans = payload.get("uncertain_spans", []) if isinstance(payload, dict) else []
    return [(int(s), int(e)) for s, e in spans]


# ---------------------------------------------------------------------------- scoring


def resolve_language(transcript: str, explicit: str | None = None) -> tuple[str | None, str]:
    """Resolve the page's language for the WER rule: ``(code, source)``.

    Explicit beats inferred (review MN-9: a scoring tool must not guess when the caller
    knows). With no ``--language``, the language is read off the SILVER transcript through
    the registry: ``language_for_script(dominant_script(transcript)[0])`` over
    :data:`LANGUAGE_INFERENCE_ACTIVE_SET`. That returns a code only for a script a single
    language owns — ``han -> zh`` — and ``None`` for the shared LATIN/CYRILLIC scripts, so
    every existing RU/EN runline resolves to ``(None, "unresolved")`` and keeps today's
    behaviour byte for byte.

    ``source`` is one of ``explicit`` / ``registry`` / ``unresolved`` and is recorded on the
    page record, so a reader can tell an asserted language from an inferred one.
    """
    if explicit:
        return explicit, "explicit"
    if not transcript:
        return None, "unresolved"
    script, _share = dominant_script(transcript)
    code = language_for_script(script, active_set=LANGUAGE_INFERENCE_ACTIVE_SET)
    return (code, "registry") if code else (None, "unresolved")


def _wer_suppressed(code: str | None) -> str | None:
    """The recorded reason a WER is ``null`` by rule, or ``None`` when WER is computable.

    An unknown or unresolved code falls back to today's behaviour (compute the WER) — the
    fallback is what makes the change an identity on every RU/EN page.
    """
    spec = KNOWN.get(code) if code else None
    if spec is None or spec.whitespace_words:
        return None
    return WER_REASON_NO_WHITESPACE_WORDS.format(code=code)


def _normalize_spans(spans: Iterable[Sequence[int]], length: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for span in spans:
        start, end = int(span[0]), int(span[1])
        if start < 0 or end > length or start > end:
            raise ValueError(
                f"uncertain span ({start}, {end}) is out of range for {length} silver chars"
            )
        if end > start:
            out.append((start, end))
    return sorted(out)


def _overlaps(spans: Sequence[tuple[int, int]], i1: int, i2: int) -> bool:
    """Overlap test; a zero-length block hits a span it lies within or touches."""
    for start, end in spans:
        if i1 == i2:
            if start <= i1 <= end:
                return True
        elif i1 < end and start < i2:
            return True
    return False


def _split_opcodes(
    opcodes: Iterable[tuple[str, int, int, int, int]], spans: Sequence[tuple[int, int]]
) -> list[tuple[int, int, int, int]]:
    """Opcodes as ``(i1, i2, j1, j2)``, with index-parallel blocks cut at mask boundaries."""
    cuts = sorted({b for span in spans for b in span})
    out: list[tuple[int, int, int, int]] = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag not in ("equal", "delete") or i2 <= i1:
            out.append((i1, i2, j1, j2))
            continue
        points = [i1, *[c for c in cuts if i1 < c < i2], i2]
        parallel = tag == "equal"
        for start, end in zip(points, points[1:], strict=False):
            if parallel:
                out.append((start, end, j1 + (start - i1), j1 + (end - i1)))
            else:
                out.append((start, end, j1, j1))
    return out


def score_page(
    page_id: str,
    silver: str,
    uncertain_spans: Iterable[Sequence[int]],
    ocr_markdown: str,
    *,
    ocr_conf: float | None = None,
    stratum: Mapping[str, Any] | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Score one page. See the module docstring for the exclusion mechanism and verdicts.

    ``language`` is the explicit page language (``--language``); omitted, it is inferred
    from the silver transcript by :func:`resolve_language`. A language whose registry spec
    has ``whitespace_words=False`` (zh) emits ``wer: null`` plus ``wer_reason`` instead of a
    degenerate whitespace-split number; CER is unaffected, and on every whitespace-word
    language the emitted ``wer`` is bit-identical to the pre-amendment scorer.
    """
    spans = _normalize_spans(uncertain_spans, len(silver))
    uncertain_chars = sum(end - start for start, end in spans)
    ocr_canon = canonical_text(ocr_markdown)
    lang_code, lang_source = resolve_language(silver, language)
    wer_reason = _wer_suppressed(lang_code)

    record: dict[str, Any] = {
        "page_id": page_id,
        "trust_label": TRUST_LABEL,
        "language_code": lang_code,
        "language_source": lang_source,
        "silver_chars": len(silver),
        "uncertain_chars": uncertain_chars,
        "uncertain_fraction": (uncertain_chars / len(silver)) if silver else 0.0,
        "uncertain_span_count": len(spans),
        "ocr_chars": len(ocr_canon),
        "ocr_conf": ocr_conf,
        "sentinel_chars": silver.count(UNCERTAIN_SENTINEL),
    }
    if stratum:
        record["stratum"] = dict(stratum)

    if not silver:
        record.update(
            verdict=VERDICT_BLANK,
            cer=None,
            wer=None,
            char_distance=None,
            token_distance=None,
            silver_tokens=0,
            scored_silver_chars=0,
            excluded_silver_chars=0,
            excluded_ocr_chars=len(ocr_canon),
            excluded_fraction=0.0,
        )
        return record

    matcher = difflib.SequenceMatcher(None, silver, ocr_canon, autojunk=False)
    kept_silver: list[str] = []
    kept_ocr: list[str] = []
    excluded_silver = 0
    excluded_ocr = 0
    for i1, i2, j1, j2 in _split_opcodes(matcher.get_opcodes(), spans):
        if _overlaps(spans, i1, i2):
            excluded_silver += i2 - i1
            excluded_ocr += j2 - j1
            continue
        kept_silver.append(silver[i1:i2])
        kept_ocr.append(ocr_canon[j1:j2])
    silver_kept = "".join(kept_silver)
    ocr_kept = "".join(kept_ocr)

    record.update(
        scored_silver_chars=len(silver_kept),
        excluded_silver_chars=excluded_silver,
        excluded_ocr_chars=excluded_ocr,
        excluded_fraction=excluded_silver / len(silver),
        scored_ocr_chars=len(ocr_kept),
    )

    if not silver_kept:
        record.update(
            verdict=VERDICT_ALL_UNCERTAIN,
            cer=None,
            wer=None,
            char_distance=None,
            token_distance=None,
            silver_tokens=0,
        )
        return record

    silver_tokens = silver_kept.split()
    ocr_tokens = ocr_kept.split()
    char_distance = Levenshtein.distance(silver_kept, ocr_kept)
    # On a no-whitespace script the "tokens" are whole lines, so ``token_distance`` is
    # suppressed alongside the WER — emitting it would invite exactly the reading the
    # suppression exists to prevent. Key ORDER is unchanged from the pre-amendment record.
    token_distance = None if wer_reason else Levenshtein.distance(silver_tokens, ocr_tokens)
    record.update(
        verdict=VERDICT_SCORED,
        char_distance=char_distance,
        cer=char_distance / len(silver_kept),
        token_distance=token_distance,
        silver_tokens=len(silver_tokens),
        ocr_tokens=len(ocr_tokens),
        wer=(
            None
            if token_distance is None or not silver_tokens
            else token_distance / len(silver_tokens)
        ),
    )
    if wer_reason is not None:
        record["wer_reason"] = wer_reason
    return record


# ---------------------------------------------------------------------------- rollup


def _page_id_of(row: Mapping[str, Any]) -> str | None:
    if row.get("page_id"):
        return str(row["page_id"])
    sha = row.get("sha256") or row.get("sha") or row.get("doc_sha256")
    page = row.get("page")
    if sha is not None and page is not None:
        return f"{sha}:{int(page):04d}"
    return None


def manifest_index(manifest: Any) -> dict[str, dict[str, Any]]:
    """Index a leg-3 sample manifest by page id.

    Accepts a mapping of ``page_id -> fields``, a ``{"pages": [...]}`` wrapper, or a bare
    list of page records (keyed by ``page_id``, else ``sha256`` + ``page``). Deliberately
    permissive: the manifest is authored by ``ocr_silver_sample.py`` (L3-T0) and this
    scorer only needs its stratum fields.
    """
    if isinstance(manifest, Mapping):
        if "pages" in manifest:
            return manifest_index(manifest["pages"])
        return {str(k): dict(v) for k, v in manifest.items() if isinstance(v, Mapping)}
    index: dict[str, dict[str, Any]] = {}
    for row in manifest or []:
        if not isinstance(row, Mapping):
            continue
        page_id = _page_id_of(row)
        if page_id:
            index[page_id] = dict(row)
    return index


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _summarize(records: list[Mapping[str, Any]], stratum: Mapping[str, Any]) -> dict[str, Any]:
    scored = [r for r in records if r["verdict"] == VERDICT_SCORED]
    return {
        "stratum": dict(stratum),
        "trust_label": TRUST_LABEL,
        "pages": len(records),
        "pages_scored": len(scored),
        "pages_na_blank": sum(1 for r in records if r["verdict"] == VERDICT_BLANK),
        "pages_na_all_uncertain": sum(1 for r in records if r["verdict"] == VERDICT_ALL_UNCERTAIN),
        "cer_mean": _mean([float(r["cer"]) for r in scored]),
        "cer_median": (statistics.median([float(r["cer"]) for r in scored]) if scored else None),
        "wer_mean": _mean([float(r["wer"]) for r in scored if r.get("wer") is not None]),
        "silver_chars": sum(int(r["silver_chars"]) for r in records),
        "scored_silver_chars": sum(int(r.get("scored_silver_chars", 0)) for r in records),
        "excluded_fraction_mean": _mean([float(r.get("excluded_fraction", 0.0)) for r in scored]),
        "uncertain_fraction_mean": _mean([float(r.get("uncertain_fraction", 0.0)) for r in scored]),
        "ocr_conf_mean": _mean(
            [float(r["ocr_conf"]) for r in scored if r.get("ocr_conf") is not None]
        ),
    }


def _stratum_value(field: str, meta: Mapping[str, Any], record: Mapping[str, Any]) -> Any:
    """Resolve one stratum field: manifest first, then the record, else ``unknown``.

    A field present but ``null`` (e.g. a ``tier`` for a document with no scan-manifest
    row — session-61 review delta F2) resolves to ``unknown``, not to ``None``, so the
    rollup's incomplete-join warning fires on it like any other miss.
    """
    for source in (meta, record.get("stratum") or {}):
        value = source.get(field)
        if value is not None:
            return value
    return "unknown"


def rollup(
    records: Sequence[Mapping[str, Any]],
    manifest: Any,
    *,
    fields: Sequence[str] = DEFAULT_FIELDS,
) -> dict[str, Any]:
    """Group per-page records into a stratum table; every row carries the trust label."""
    index = manifest_index(manifest)
    groups: dict[tuple[Any, ...], list[Mapping[str, Any]]] = {}
    order: list[tuple[Any, ...]] = []
    keyed: dict[tuple[Any, ...], dict[str, Any]] = {}
    for record in records:
        meta = index.get(str(record.get("page_id", "")), {})
        stratum = {f: _stratum_value(f, meta, record) for f in fields}
        key = tuple(stratum[f] for f in fields)
        if key not in groups:
            groups[key] = []
            order.append(key)
            keyed[key] = stratum
        groups[key].append(record)

    strata = [_summarize(groups[key], keyed[key]) for key in order]
    blank = [r for r in records if r["verdict"] == VERDICT_BLANK]
    uncertain = [r for r in records if r["verdict"] == VERDICT_ALL_UNCERTAIN]
    return {
        "trust_label": TRUST_LABEL,
        "fields": list(fields),
        "overall": _summarize(list(records), {}),
        "strata": strata,
        "excluded_pages": {
            VERDICT_BLANK: [str(r["page_id"]) for r in blank],
            VERDICT_ALL_UNCERTAIN: [str(r["page_id"]) for r in uncertain],
        },
    }


def render_markdown(roll: Mapping[str, Any]) -> str:
    """A small stratum table for the leg-3 report."""
    fields = list(roll["fields"])
    header = [*fields, "pages", "scored", "CER mean", "WER mean", "excl. frac"]
    lines = [
        f"Trust label: **{roll['trust_label']}**",
        "",
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]

    def fmt(value: Any) -> str:
        return "n/a" if value is None else f"{float(value):.4f}"

    for row in [*roll["strata"], {**roll["overall"], "stratum": dict.fromkeys(fields, "ALL")}]:
        cells = [str(row["stratum"].get(f, "")) for f in fields]
        cells += [
            str(row["pages"]),
            str(row["pages_scored"]),
            fmt(row["cer_mean"]),
            fmt(row["wer_mean"]),
            fmt(row["excluded_fraction_mean"]),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    excluded = roll["excluded_pages"]
    lines += [
        "",
        f"Excluded from the means: {len(excluded[VERDICT_BLANK])} `n/a-blank`, "
        f"{len(excluded[VERDICT_ALL_UNCERTAIN])} `n/a-all-uncertain`.",
    ]
    return "\n".join(lines) + "\n"


# -------------------------------------------------------------------------------- CLI


def _cmd_score(args: argparse.Namespace) -> int:
    silver = Path(args.silver).read_text(encoding="utf-8")
    spans = load_uncertain_spans(args.mask)
    record = score_page(
        args.page_id,
        silver,
        spans,
        load_ocr_markdown(args.ocr_json),
        ocr_conf=load_ocr_conf(args.ocr_json),
        language=args.language,
    )
    out = Path(args.out_jsonl)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a" if args.append else "w", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    cer = record["cer"]
    wer = record["wer"]
    print(
        f"{args.page_id}: verdict={record['verdict']} "
        f"cer={'n/a' if cer is None else f'{cer:.4f}'} "
        f"wer={'n/a' if wer is None else f'{wer:.4f}'} "
        f"silver_chars={record['silver_chars']} "
        f"excluded_fraction={record.get('excluded_fraction', 0.0):.4f}  [{TRUST_LABEL}]"
    )
    return 0


def _cmd_rollup(args: argparse.Namespace) -> int:
    records = [
        json.loads(line)
        for line in Path(args.records).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    manifest = _load_manifest(Path(args.manifest)) if args.manifest else {}
    roll = rollup(records, manifest, fields=args.field or list(DEFAULT_FIELDS))
    unknown = sum(
        int(row.get("pages") or 0)
        for row in roll.get("strata", [])
        if "unknown" in (row.get("stratum") or {}).values()
    )
    if unknown:
        print(
            f"WARNING: {unknown} page(s) resolved to stratum 'unknown' — manifest join incomplete"
        )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(roll, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(render_markdown(roll), encoding="utf-8")
    print(render_markdown(roll))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_score = subparsers.add_parser("score", help="score one page")
    p_score.add_argument("--page-id", required=True)
    p_score.add_argument("--silver", required=True)
    p_score.add_argument("--mask", default=None, help="uncertainty mask (default: none)")
    p_score.add_argument("--ocr-json", required=True, help="persisted pagetext JSON")
    p_score.add_argument(
        "--language",
        default=None,
        help=(
            "page language code (e.g. zh). Default: read off the silver transcript through "
            "the language registry — han resolves to zh, the shared LATIN/CYRILLIC scripts "
            "resolve to nothing and keep today's behaviour. A language whose spec has "
            "whitespace_words=False emits wer: null with a recorded wer_reason"
        ),
    )
    p_score.add_argument("--out-jsonl", required=True)
    p_score.add_argument("--append", action="store_true", help="append instead of overwrite")
    p_score.set_defaults(func=_cmd_score)

    p_roll = subparsers.add_parser("rollup", help="per-page records -> stratum table")
    p_roll.add_argument("--records", required=True)
    p_roll.add_argument("--manifest", default=None, help="L3-T0 sample manifest")
    p_roll.add_argument("--field", action="append", default=None, help="stratum field")
    p_roll.add_argument("--out", required=True)
    p_roll.add_argument("--markdown", default=None)
    p_roll.set_defaults(func=_cmd_rollup)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
