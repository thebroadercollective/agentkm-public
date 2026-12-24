"""E6 Tier 2 — the OCR arm (Task 7, design §2.4).

An extraction swap can carry an OCR model with it, and OCR is the one stage whose
regression is invisible downstream: a mis-transcribed page produces perfectly
well-formed claims about the wrong text. So the arm re-transcribes the two frozen
Fable OCR-silver packs through the PRODUCTION call and scores them with the pack's own
scorer (`ocr_silver_score.score_page`), which excludes the human-uncertain spans rather
than counting them against the model.

What "production" means here, precisely (`src/km/ingest/ocr.py`):

* the versioned prompt from ``[ocr].prompt_path`` — load-bearing (D-IMPL-15), never a
  paraphrase written here;
* ``[ocr].max_tokens`` / ``temperature`` / ``repetition_detection`` /
  ``llm_read_timeout_s``, forwarded exactly as `transcribe_page` forwards them;
* the F6 **escalate-once** policy of `transcribe_page_trusted` `[m8]`: an untrustworthy
  first attempt is retried ONCE at ``[ocr].max_tokens_escalate`` and the ESCALATED result
  is the one scored. Replicating it matters in both directions — without it a candidate
  looks worse than production on long pages, and a candidate that only passes because
  the harness never truncates looks better than it will be.

"Untrustworthy" is decided by production's own `_runaway_reason`, not by a local
re-reading of ``finish_reason``: it prefers vLLM's scheduler-side repetition abort (which
the gateway hides behind ``"stop"``) and falls back to the client-side degeneration guard.
Reimplementing that test is how the arm would silently stop measuring the mc120 class.

Reported per language (the OI-257 target): ``median_cer``, ``median_wer``,
``clean_tier_median_cer``, ``s61_clean_median_cer``, ``runaway_pages`` (still untrustworthy
AFTER the escalation), ``near_blank_pages`` and ``empty_output_pages``.

Three of those names are precise on purpose:

* **The rollup language is the PACK's, not the manifest row's** `M5`. The RU pack's
  ``language`` field is fastText's reading of each page and comes back ``und`` on 32 of its
  58 rows (short or heavily degraded pages); rolling up on it would split the RU pack into a
  26-page "ru" reading and a 32-page "und" one, and the EN pack's single ``ru``-labelled row
  would appear as a one-page RU reading. The pack IS the language (that is what it was built
  and adjudicated as), so it is what both the rollup key and `score_page`'s ``language``
  argument use; the per-page manifest label is kept as ``detected_language``.
* **``clean_tier_median_cer`` vs ``s61_clean_median_cer``** `M6`. The first is
  ``quality_tier == "clean"`` — 20 of the RU pack's 58 pages. The second is session 61's
  "clean set" (`eval/reports/session-61/ru-ocr-silver.md:67`, n = 32): non-figure,
  non-runaway, non-near-blank, non-blocked — a DIFFERENT set, computed here with the ARM's
  own runaway/near-blank rows rather than the incumbent's. **Neither is comparable with the
  historical 0.0173 (RU) / 0.0012 (EN)**: those were read off the incumbent's persisted
  markdown on a different serve, and the only valid comparison is candidate arm vs incumbent
  arm on this leg, same day.
* **``near_blank_pages`` vs ``empty_output_pages``** `M7`. OI-257 is the NEAR-BLANK class,
  which production decides with `km.ingest.ocr.alnum_count` against
  ``[ocr].near_blank_min_alnum`` (default 10) — a page transcribed to nothing but furniture.
  ``empty_output_pages`` (no non-whitespace at all) is the strict SUBSET of that class and
  is kept because a wholly empty return is its own failure signature.
"""

from __future__ import annotations

import argparse
import hashlib
import statistics
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from model_validator import REPO_ROOT
from model_validator.arms import load_arm, stamp
from model_validator.common import (
    TRUST_OCR,
    RunPaths,
    open_raw_log,
    self_load,
    utc_now,
    write_json,
)

__all__ = [
    "EN_PACK",
    "PAIRED_EPSILON_CER",
    "PACK_LANGUAGE",
    "RU_PACK",
    "SilverPage",
    "check_images",
    "is_near_blank",
    "load_pack",
    "main",
    "ocr_compare",
    "pack_language",
    "pack_sha256",
    "resolve_packs",
    "run",
    "silent_fabrication_candidates",
    "summarize",
    "transcribe",
]

#: The two frozen packs (design §0.2). Both carry ``sample-manifest.jsonl`` with
#: ``image_path``, a ``silver/`` transcript per page and a ``masks/`` uncertainty mask.
EN_PACK = REPO_ROOT / "eval" / "silver" / "ocr-fable"
RU_PACK = REPO_ROOT / "eval" / "silver" / "ocr-fable-ru"
PACKS = (EN_PACK, RU_PACK)

#: The language a pack IS `M5` — what it was sampled, adjudicated and reported as. Keyed by
#: directory NAME so a copied fixture pack resolves the same way the real one does.
#: OI-288 row 4 (W8-5 G.4b, session 107): the RU re-label sibling pack ``ocr-fable-ru-r2`` is Russian
#: by construction — without this row a reader would fall back to each row's fastText label.
PACK_LANGUAGE = {EN_PACK.name: "en", RU_PACK.name: "ru", "ocr-fable-ru-r2": "ru"}


#: The ε of the paired per-page comparison (plan §2.2, ruling D10). Two arms' CERs on one
#: page are a TIE inside ±ε; only the non-tied pairs enter `paired_worse_fraction`.
PAIRED_EPSILON_CER = 0.005


def pack_sha256(pack: Path) -> str:
    """sha256 of a pack's ``sample-manifest.jsonl`` — the cross-arm page-identity MECHANISM.

    Plan `[Y1]`: "both arms read the same pages" was an ASSUMPTION in window 1 (``ocr.json``
    recorded pack PATHS only), and pack composition is the largest mover of the gated RU
    CER row (§2.7). The manifest is the pack's page list, so its bytes are the identity: two
    arms that read the same pack record the same sha, and a pack that changed between the
    incumbent's leg and the candidate's records a different one. The WITHHOLD on a mismatch
    is the scorecard's, on schema-2 / non-``w1-ingestion`` windows only `[Y4]`; this function
    is only the evidence it reads.
    """
    return hashlib.sha256((Path(pack) / "sample-manifest.jsonl").read_bytes()).hexdigest()


def resolve_packs(spec: str | None) -> tuple[Path, ...]:
    """``--ocr-pack <dir>[,<dir>]`` → the packs to read; empty/absent → the two w1 constants.

    The DEFAULT is `PACKS` on purpose `[Y1]`: window 1's record must render unchanged, and a
    re-run of a w1 arm without the flag must read exactly the population it read then. A
    relative path is resolved against the repo root when that resolves to a real directory
    (the packs live in-repo), else taken as given.

    Refuses a directory carrying no ``sample-manifest.jsonl`` BEFORE any model time is spent:
    the alternative is a `read_jsonl` failure after the arm has already opened a client.

    Refuses a REPEATED pack (same resolved path, whatever the spelling) for the same reason a
    doubled population is not a bigger one: `run` would transcribe every page twice (double
    model spend) and `summarize` would compute n and every median/quantile on a doubled
    population. A runline typo must fail, not silently double the reading.
    """
    if not (spec or "").strip():
        return PACKS
    out: list[Path] = []
    seen: dict[Path, str] = {}
    for raw in str(spec).split(","):
        token = raw.strip()
        if not token:
            continue
        path = Path(token).expanduser()
        if not path.is_absolute() and (REPO_ROOT / path).is_dir():
            path = REPO_ROOT / path
        if not (path / "sample-manifest.jsonl").is_file():
            raise FileNotFoundError(
                f"--ocr-pack {token!r} carries no sample-manifest.jsonl "
                f"(looked in {path}) — an OCR pack is its manifest"
            )
        key = path.resolve()
        if key in seen:
            raise ValueError(
                f"--ocr-pack names {token!r} twice (already given as {seen[key]!r}, "
                f"both resolve to {key}) — a repeated pack doubles n and model spend"
            )
        seen[key] = token
        out.append(path)
    return tuple(out) or PACKS


def pack_language(pack: Path, fallback: str = "") -> str:
    """The pack's language, or ``fallback`` (the manifest row's label) for an unknown pack.

    An unknown pack falling back to the per-page detected label is deliberate: it keeps a
    future third pack scoreable, and the ``detected_language`` column on every page row makes
    the difference visible in the artefact rather than only here.
    """
    return PACK_LANGUAGE.get(Path(pack).name, fallback)


@dataclass(frozen=True)
class SilverPage:
    """One scoreable page: the image to transcribe + the silver to score against."""

    page_id: str
    pack: str
    image_path: Path
    silver_path: Path
    mask_path: Path | None
    #: The PACK's language — the rollup key and the scorer's ``language`` argument `M5`.
    language: str
    #: The manifest row's fastText label (``und`` on 32 of the RU pack's 58 rows). Recorded,
    #: never rolled up on.
    detected_language: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def silver(self) -> str:
        return self.silver_path.read_text(encoding="utf-8")


def _page_id(row: dict) -> str:
    """``<sha256[:12]>-<page:04d>`` — the convention the packs' silver/mask FILENAMES use.

    The manifest rows carry no ``page_id`` of their own (they are keyed by
    ``sha256`` + ``page``), so this is the join, and `load_pack` proves it by requiring
    the silver file to exist rather than trusting the string.
    """
    return f"{row['sha256'][:12]}-{int(row['page']):04d}"


def load_pack(pack: Path, *, limit: int | None = None) -> tuple[list[SilverPage], list[str]]:
    """``(pages, skipped)`` for one pack, in manifest order.

    A manifest row whose silver transcript is absent is SKIPPED and named, never scored
    against an empty reference: the EN pack has 4 such rows (sampled pages that never
    finished adjudication), and scoring them would post a fabricated CER of 1.0 —
    a candidate would then be penalised for the pack's own gaps.
    """
    from model_validator.common import read_jsonl

    manifest = [r for r in read_jsonl(pack / "sample-manifest.jsonl") if not r.get("_header")]
    pages: list[SilverPage] = []
    skipped: list[str] = []
    for row in manifest:
        page_id = _page_id(row)
        silver = next(
            (
                p
                for p in ((pack / "silver" / f"{page_id}{ext}") for ext in (".md", ".txt"))
                if p.exists()
            ),
            None,
        )
        if silver is None:
            skipped.append(page_id)
            continue
        mask = pack / "masks" / f"{page_id}.json"
        detected = str(row.get("language") or "")
        pages.append(
            SilverPage(
                page_id=page_id,
                pack=pack.name,
                image_path=Path(str(row["image_path"])),
                silver_path=silver,
                mask_path=mask if mask.exists() else None,
                language=pack_language(pack, detected),  # M5: the PACK's language
                detected_language=detected,
                meta=dict(row),
            )
        )
        if limit is not None and len(pages) >= limit:
            break
    return pages, skipped


def _pack_label(pack: Path) -> str:
    """Repo-relative when the pack is in the repo (the real ones are), else absolute."""
    try:
        return str(pack.relative_to(REPO_ROOT))
    except ValueError:
        return str(pack)


def _near_blank_default() -> int:
    from km.ingest.ocr import NEAR_BLANK_MIN_ALNUM_DEFAULT

    return int(NEAR_BLANK_MIN_ALNUM_DEFAULT)


def _load_note(width: int) -> str:
    """What load this reading was taken under `m4` — width 1 is SOLO, and must say so.

    The OCR leg's default width is 1: one page at a time, nothing else in flight. That is a
    perfectly good CER reading and a MEANINGLESS latency one, and it is not the cap-8 posture
    the extract legs run at — so the record says which it was instead of inheriting the
    generic cap-8 `LOAD_NOTE`.
    """
    w = max(1, int(width))
    if w == 1:
        return (
            "width 1: pages transcribed ONE AT A TIME, unloaded — a solo quality reading, "
            "NOT a cap-8 co-residency or latency reading [m4]"
        )
    return f"width {w}: {w} concurrent page transcriptions (cap-8 self-load per served engine)"


def check_images(pages: list[SilverPage]) -> list[str]:
    """The page ids whose ``image_path`` does not exist — ``--check-images`` runs FIRST.

    The images live under ``/srv/km/derived/pages/``, outside the repo: a pack can be
    committed and complete while the renders are gone. Finding that out after 55 model
    calls is model time the sitting cannot get back.
    """
    return [p.page_id for p in pages if not p.image_path.exists()]


# ---------------------------------------------------------------------- the OCR call


def transcribe(
    client: Any,
    cfg: Any,
    image_path: Path,
    prompt: str,
    *,
    alias: str = "km-ocr",
) -> dict:
    """One page through production's escalate-once policy. Returns the raw row.

    ``escalated`` records that the first attempt was untrustworthy; ``runaway_reason`` is
    non-None only when the ESCALATED attempt is still untrustworthy — that page is what
    production would quarantine OCR_RUNAWAY, and it is what ``runaway_pages`` counts.
    ``first_finish_reason`` / ``first_stop_reason`` are the FIRST attempt's, kept beside the
    final ones so the escalation-skip question (plan §2.2 `[M6]`) is answerable from the log.
    """
    from km.ingest.ocr import _runaway_reason

    toml = getattr(cfg, "toml", cfg)
    ocr_cfg = dict((toml or {}).get("ocr") or {})
    call: dict[str, Any] = {
        "model": alias,
        "max_tokens": int(ocr_cfg.get("max_tokens", 4096)),
        "temperature": float(ocr_cfg.get("temperature", 0.1)),
    }
    if ocr_cfg.get("repetition_detection"):
        call["repetition_detection"] = ocr_cfg["repetition_detection"]
    if ocr_cfg.get("llm_read_timeout_s") is not None:
        call["read_timeout_s"] = float(ocr_cfg["llm_read_timeout_s"])

    result = client.ocr_page(image_path, prompt=prompt, **call)
    # The FIRST attempt's reasons, kept beside the final ones (plan §2.2 [M6]): window 1's
    # rows carried only the final pair, so "the first attempt ended repetition_detected"
    # could not be evaluated post hoc and the escalation-skip question had no data. Without
    # an escalation the two pairs are equal — recorded anyway, so a reader never has to
    # infer "absent means the same".
    first_finish_reason = result.finish_reason
    first_stop_reason = result.stop_reason
    reason = _runaway_reason(result)
    escalated = False
    if reason is not None:
        escalate = int(ocr_cfg.get("max_tokens_escalate", 8192))
        result = client.ocr_page(image_path, prompt=prompt, **{**call, "max_tokens": escalate})
        escalated = True
        reason = _runaway_reason(result)
    return {
        "markdown": result.markdown,
        "conf": result.conf,
        "finish_reason": result.finish_reason,
        "stop_reason": result.stop_reason,
        "first_finish_reason": first_finish_reason,
        "first_stop_reason": first_stop_reason,
        "escalated": escalated,
        "runaway_reason": reason,
        "max_tokens": call["max_tokens"],
    }


# ------------------------------------------------------------------------ the metrics


def _median(values: list[float]) -> float | None:
    """THE gated statistic — `statistics.median`, i.e. the MEAN of the two middle values at
    even n. Pinned `[X1]`: `ceiling_probe ocr-clean` derives the RU bound by calling this
    same function, and on the RU non-figure clean tier (n = 20) the two conventions differ by
    ≈ 0.0010 (0.008252 under ``sorted[int(0.5·n)]`` vs 0.007217 here; the plan's ROUNDED 0.0083
    vs 0.0072) — a fifth of the 0.005 tolerance.
    """
    return statistics.median(values) if values else None


def _quantile(values: list[float], p: float) -> float | None:
    """The REPORT quantile convention, pinned `[X1]`: ``sorted[int(p·n)]``.

    Not interchangeable with linear interpolation (w1 EN p90 reads 0.042 interpolated and
    0.047 here), so the convention is named where it is computed and used ONLY for the
    report cells `clean_nonfigure_p75_cer` / `p90` — never for a gated median.
    """
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(p * len(ordered))))]


def _is_figure(rec: dict) -> bool:
    """The pack's own ``layout_class`` says ``figure_*``.

    Figure pages are excluded from the 1b clean tier and from every paired statistic because
    the silver EXCLUDES figure text: their CER (1.6–20.9 on w1) measures the silver's
    coverage rule, not transcription fidelity.
    """
    return str(rec.get("layout_class") or "").startswith("figure")


def _is_clean_nonfigure(rec: dict) -> bool:
    """The 1b clean tier: ``quality_tier == "clean"`` AND the layout is not ``figure_*``."""
    return rec.get("quality_tier") == "clean" and not _is_figure(rec)


def _near_blank_by_tier(rows: list[dict]) -> dict[str, dict]:
    """``near_blank`` pages per ``quality_tier``, as a count AND per 100 pages (ruling D11).

    (a) MODEL PROPERTY: abstention — returning furniture rather than a transcript.
    (b) OTHER MOVERS, larger than (a): the pack's severe/forced share (w1's incumbent RU 16
        are the 16 ``forced_reason: quarantined_blank`` pages, OI-288), and the sign is
        AMBIGUOUS — abstaining on an illegible page is the CORRECT behaviour. That is why
        this is REPORT-ONLY per ruling D11 and never a bound.
    (c) CEILING/FLOOR: 0 per 100 (never abstains) to 100 per 100 (abstains everywhere); on a
        light/medium pack both arms read ≈ 0, so the cell separates nothing there.
    The tier denominator is every page of that tier that RETURNED a transcript (CER ``None``
    included); pages listed under ``errors`` are outside every denominator.
    """
    out: dict[str, dict] = {}
    for rec in rows:
        tier = str(rec.get("quality_tier") or "unknown")
        cell = out.setdefault(tier, {"pages": 0, "near_blank_pages": 0})
        cell["pages"] += 1
        cell["near_blank_pages"] += 1 if rec.get("near_blank") else 0
    for cell in out.values():
        cell["near_blank_per_100_pages"] = round(
            100.0 * cell["near_blank_pages"] / cell["pages"], 4
        )
    return dict(sorted(out.items()))


def silent_fabrication_candidates(records: list[dict], *, limit: int = 10) -> list[dict]:
    """The redefined `[M5]` list — pages to HAND-READ, never a count.

    A page qualifies when it is non-figure, the arm returned as much text as the silver has
    (output alnum ≥ 0.5 × silver alnum), the CER exceeds 1.0 (more edits than the reference
    has characters — the transcript is not a bad reading of this page), the call finished
    ``stop`` and NO runaway flag fired: a confidently-returned, unflagged, wrong page.

    (a) MODEL PROPERTY: fabrication — fluent text unanchored to the image.
    (b) OTHER MOVERS: silver coverage (Rev 1's figure-inclusive definition read EN 4 vs 8
        with 11 of the 12 EN hits ``figure_heavy``, i.e. it measured the silver's figure
        rule — hence the non-figure filter); page/silver length; the alnum ratio threshold.
        Those movers are why this is a LIST for a human read and not a metric.
    (c) CEILING/FLOOR: 0 to the arm's non-figure page count; the emitted list is capped at
        ``limit`` (10, worst CER first), so it is never read as a rate.

    A row missing ``output_alnum`` / ``silver_alnum`` (a window-1 record, written before this
    lane) is UNEVALUABLE and is skipped rather than guessed at from character counts.
    """
    hits: list[dict] = []
    for rec in records:
        cer = rec.get("cer")
        out_alnum, silver_alnum = rec.get("output_alnum"), rec.get("silver_alnum")
        if cer is None or out_alnum is None or not silver_alnum:
            continue
        if _is_figure(rec) or rec.get("runaway_reason") or rec.get("finish_reason") != "stop":
            continue
        if float(cer) <= 1.0 or float(out_alnum) < 0.5 * float(silver_alnum):
            continue
        hits.append(
            {
                "page_id": rec.get("page_id"),
                "language": rec.get("language"),
                "cer": float(cer),
                "quality_tier": rec.get("quality_tier"),
                "layout_class": rec.get("layout_class"),
                "output_alnum": int(out_alnum),
                "silver_alnum": int(silver_alnum),
                "finish_reason": rec.get("finish_reason"),
                "first_finish_reason": rec.get("first_finish_reason"),
                "escalated": bool(rec.get("escalated")),
            }
        )
    hits.sort(key=lambda r: (-r["cer"], str(r["page_id"])))
    return hits[:limit]


def is_near_blank(markdown: str, cfg: Any) -> bool:
    """Production's near-blank test, not a local re-reading of it `M7`.

    OI-257 is the NEAR-BLANK class: `transcribe_page`'s caller counts ALPHANUMERIC
    characters (`km.ingest.ocr.alnum_count`, Unicode-aware so Cyrillic furniture counts like
    Latin) and quarantines the page OCR_NEAR_BLANK below ``[ocr].near_blank_min_alnum``
    (the `near_blank_text` block of `OcrHandler.prepare` in ocr.py). A page of pure box-drawing
    garbage is near-blank at any length, which a
    ``strip()`` test never sees.
    """
    from km.ingest.ocr import NEAR_BLANK_MIN_ALNUM_DEFAULT, alnum_count

    toml = getattr(cfg, "toml", cfg)
    ocr_cfg = (toml or {}).get("ocr") or {}
    floor = int(ocr_cfg.get("near_blank_min_alnum", NEAR_BLANK_MIN_ALNUM_DEFAULT))
    return alnum_count(markdown or "") < floor


def _is_s61_clean(rec: dict) -> bool:
    """Session 61's "clean set" membership `M6` (ru-ocr-silver.md:67, n = 32 there).

    non-figure AND non-blocked from the PACK manifest, non-runaway AND non-near-blank from
    THIS ARM's own transcription. The last two are deliberately the arm's: the pack's
    ``runaway`` flag records what the incumbent did on that page, and inheriting it would
    hide exactly the regression this leg exists to find. The consequence — the arm's n is
    not session 61's n — is why the number carries its own name and never a delta against
    0.0173.
    """
    layout = str(rec.get("layout_class") or "")
    return (
        "figure" not in layout
        and not rec.get("quarantine_code")
        and not rec.get("runaway_reason")
        and not rec.get("near_blank")
    )


def summarize(records: list[dict]) -> dict[str, dict]:
    """Per-language rollup — the OI-257 target metrics. Keyed by the PACK language `M5`.

    ``median`` not mean: one all-uncertain or pathological page must not move the reading of
    a 50-page pack.

    TWO clean-set numbers, because there are two definitions in play and conflating them is
    how a scorecard row gets compared with a number it does not mean `M6`:
    ``clean_tier_median_cer`` is ``quality_tier == "clean"`` (a CER rise on a degraded scan is
    as likely the scan as the model), and ``s61_clean_median_cer`` is session 61's set —
    non-figure, non-runaway, non-near-blank, non-blocked. Neither is comparable with the
    historical 0.0173 / 0.0012; both are candidate-vs-incumbent, same day, this leg.

    ROUND 1b adds a THIRD, and `clean_tier_median_cer` is left exactly as it was so a
    window-1 record still renders the cell the w1 scorecard gated:

    ``clean_nonfigure_median_cer`` / ``_pages`` / ``_p75_cer`` / ``_p90_cer`` (plan §2.2):
      (a) MODEL PROPERTY: transcription fidelity on pages a human would call clean.
      (b) OTHER MOVERS, and they are large: PACK COMPOSITION (the biggest — pinned by
          `pack_sha256` + the scorecard's cross-arm identity withhold `[Y1]`, not assumed);
          the tier DEFINITION itself (the w1 "clean" tier carried figure pages at CER
          1.6–20.9 whose silver excludes figure text — this tier drops them); the median
          CONVENTION at even n (≈ 0.0010 on the w1 RU tier, a fifth of the 0.005 tolerance
          `[X1]`); silver uncertainty masks; scan degradation inside "clean".
      (c) CEILING/FLOOR: floor 0.0 (a perfect transcript scores 0) and the EN cell sits ON
          it — 17/30 and 20/30 w1 pages read exactly 0.0000, so the EN median separates
          nothing and is REPORT-ONLY per ruling D5; RU (n = 20) reads 0.0072 / 0.0060 and is
          the one gated cell. No upper ceiling: CER is unbounded above 1.0.

    ``near_blank_by_tier`` — ruling D11, report-only; see `_near_blank_by_tier` for (a)/(b)/(c).
    """
    by_lang: dict[str, list[dict]] = {}
    for rec in records:
        by_lang.setdefault(str(rec.get("language") or "unknown"), []).append(rec)
    out: dict[str, dict] = {}
    for lang, rows in sorted(by_lang.items()):
        scored = [r for r in rows if r.get("cer") is not None]
        clean_tier = [r for r in scored if r.get("quality_tier") == "clean"]
        s61_clean = [r for r in scored if _is_s61_clean(r)]
        clean_nonfigure = [float(r["cer"]) for r in scored if _is_clean_nonfigure(r)]
        out[lang] = {
            "pages": len(rows),
            "pages_scored": len(scored),
            "detected_languages": sorted(
                {str(r.get("detected_language") or "") for r in rows if r.get("detected_language")}
            ),
            "median_cer": _median([float(r["cer"]) for r in scored]),
            "median_wer": _median([float(r["wer"]) for r in scored if r.get("wer") is not None]),
            "clean_tier_pages": len(clean_tier),
            "clean_tier_median_cer": _median([float(r["cer"]) for r in clean_tier]),
            "s61_clean_pages": len(s61_clean),
            "s61_clean_median_cer": _median([float(r["cer"]) for r in s61_clean]),
            # The 1b clean tier: `quality_tier == clean AND layout NOT figure_*` (plan §2.2).
            "clean_nonfigure_pages": len(clean_nonfigure),
            "clean_nonfigure_median_cer": _median(clean_nonfigure),
            "clean_nonfigure_p75_cer": _quantile(clean_nonfigure, 0.75),
            "clean_nonfigure_p90_cer": _quantile(clean_nonfigure, 0.90),
            "clean_nonfigure_note": (
                "clean_nonfigure_* is the 1b tier: quality_tier 'clean' AND layout not "
                "figure_* (the w1 clean tier held figure pages at CER 1.6-20.9 whose silver "
                "EXCLUDES figure text). The MEDIAN is statistics.median — the statistic a "
                "gate reads; p75/p90 are REPORT cells under sorted[int(p*n)] [X1]"
            ),
            "near_blank_by_tier": _near_blank_by_tier(rows),
            "clean_set_note": (
                "clean_tier = quality_tier 'clean'; s61_clean = non-figure, non-runaway, "
                "non-near-blank, non-blocked (session-61 definition, ru-ocr-silver.md:67, "
                "n=32 THERE). NEITHER is comparable with the historical 0.0173 (RU) / 0.0012 "
                "(EN) — different serve, different transcripts [M6]"
            ),
            "runaway_pages": sum(1 for r in rows if r.get("runaway_reason")),
            "escalated_pages": sum(1 for r in rows if r.get("escalated")),
            "near_blank_pages": sum(1 for r in rows if r.get("near_blank")),
            "empty_output_pages": sum(1 for r in rows if r.get("empty_output")),
            "trust_label": TRUST_OCR,
        }
    return out


# ----------------------------------------------------------------------------- the leg


def run(
    paths: RunPaths,
    *,
    client: Any,
    cfg: Any,
    alias: str = "km-ocr",
    packs: tuple[Path, ...] = PACKS,
    limit: int | None = None,
    width: int = 1,
    check_first: bool = True,
    resume: bool = False,
) -> dict:
    """Re-transcribe + score both silver packs, write ``tier2/ocr.json``. Returns the body.

    ``limit`` is PER PACK (a dry-run wants a few of each language, not four EN pages and
    no RU). Raw rows land in ``tier2/ocr/raw.jsonl`` as they complete, so an interrupted
    arm resumes instead of re-paying for the pages it already transcribed.
    """
    from ocr_silver_score import load_uncertain_spans, score_page

    from km.ingest.ocr import alnum_count, load_ocr_prompt

    load_arm(paths)  # exit-3 posture: every tier but tier 0 requires a registered arm
    toml = getattr(cfg, "toml", cfg)
    prompt = load_ocr_prompt(toml)

    pages: list[SilverPage] = []
    skipped: dict[str, list[str]] = {}
    for pack in packs:
        loaded, missing_silver = load_pack(Path(pack), limit=limit)
        pages.extend(loaded)
        skipped[Path(pack).name] = missing_silver

    missing_images = check_images(pages) if check_first else []
    if missing_images:
        raise FileNotFoundError(
            f"{len(missing_images)} silver page image(s) are absent under /srv/km/derived/pages "
            f"(e.g. {missing_images[:3]}) — re-render them before spending model time"
        )

    log = open_raw_log(  # m1: THIS leg's packs, trust label, endpoint and load posture
        paths.tier("tier2") / "ocr",
        probe="tier2-ocr",
        endpoints=[alias],
        resume=resume,
        pack=", ".join(_pack_label(Path(pk)) for pk in packs),
        trust_label=TRUST_OCR,
        load_note=_load_note(width),
    )
    by_id = {p.page_id: p for p in pages}
    if len(by_id) != len(pages):
        # Before any model time: `by_id` is the join key of every downstream statistic, so a
        # page_id carried by two packs (page_id = sha256[:12]-page) would be transcribed twice
        # and silently keyed on the last copy.
        counts = Counter(p.page_id for p in pages)
        collisions = sorted(pid for pid, n in counts.items() if n > 1)
        raise ValueError(
            f"{len(collisions)} page_id(s) appear in more than one pack "
            f"(e.g. {collisions[:3]}) — the packs overlap, and a doubled page would be "
            f"transcribed twice and counted twice"
        )

    def work(page: SilverPage) -> dict:
        row = transcribe(client, cfg, page.image_path, prompt, alias=alias)
        row["page_id"] = page.page_id
        row["pack"] = page.pack
        return row

    self_load(pages, work, width=max(1, int(width)), log=log, unit_id=lambda p: p.page_id)

    records: list[dict] = []
    errors: list[dict] = []
    for row in log.rows:
        if row.get("kind") == "header":
            continue
        page = by_id.get(str(row.get("unit_id") or ""))
        if page is None:
            continue
        if row.get("error"):
            errors.append({"page_id": page.page_id, "error": row["error"]})
            continue
        scored = score_page(
            page.page_id,
            page.silver,
            load_uncertain_spans(page.mask_path),
            row.get("markdown") or "",
            ocr_conf=row.get("conf"),
            stratum={
                "language": page.language,
                "detected_language": page.detected_language,
                "quality_tier": page.meta.get("quality_tier"),
                "layout_class": page.meta.get("layout_class"),
                "source_type": page.meta.get("source_type"),
            },
            # M5: the PACK's language. Passing the manifest's `und` here would make the
            # scorer infer a language from the silver instead of being told one.
            language=page.language or None,
        )
        markdown = row.get("markdown") or ""
        scored.update(
            pack=page.pack,
            language=page.language,  # M5: the PACK's language, the rollup key
            detected_language=page.detected_language,
            quality_tier=page.meta.get("quality_tier"),
            layout_class=page.meta.get("layout_class"),
            quarantine_code=page.meta.get("quarantine_code"),
            markdown=markdown,
            escalated=bool(row.get("escalated")),
            runaway_reason=row.get("runaway_reason"),
            near_blank=is_near_blank(markdown, cfg),  # M7
            empty_output=not markdown.strip(),
            finish_reason=row.get("finish_reason"),
            stop_reason=row.get("stop_reason"),
            # [M6]: the FIRST attempt's reasons, so the escalation-skip question is
            # answerable from the record instead of only from the raw log.
            first_finish_reason=row.get("first_finish_reason"),
            first_stop_reason=row.get("first_stop_reason"),
            # The alnum counts `silent_fabrication_candidates` needs. Production's
            # `alnum_count`, the same function `is_near_blank` uses — a page is measured
            # against the silver's alphanumerics, not against its punctuation.
            output_alnum=alnum_count(markdown),
            silver_alnum=alnum_count(page.silver),
        )
        records.append(scored)

    body = {
        "tier": "tier2",
        "leg": "ocr",
        "alias": alias,
        "trust_label": TRUST_OCR,
        "packs": [_pack_label(Path(p)) for p in packs],  # schema-1 label list, unchanged
        # [Y1]: the pack IDENTITY the cross-arm check reads — path AND the sha256 of the
        # pack's own `sample-manifest.jsonl`, in pack order.
        "packs_detail": [
            {"path": _pack_label(Path(p)), "pack_sha256": pack_sha256(Path(p))} for p in packs
        ],
        "prompt_path": str((toml or {}).get("ocr", {}).get("prompt_path", "prompts/ocr/v2.md")),
        "escalation": {
            "policy": "production transcribe_page_trusted: retry ONCE at max_tokens_escalate "
            "when the first attempt is untrustworthy; the escalated result is scored [m8]",
            "max_tokens": int(((toml or {}).get("ocr") or {}).get("max_tokens", 4096)),
            "max_tokens_escalate": int(
                ((toml or {}).get("ocr") or {}).get("max_tokens_escalate", 8192)
            ),
        },
        "pages_requested": len(pages),
        "pages_scored": len(records),
        "width": max(1, int(width)),
        "load_note": _load_note(width),
        "near_blank_min_alnum": int(
            ((toml or {}).get("ocr") or {}).get("near_blank_min_alnum", _near_blank_default())
        ),
        "language_rollup": (
            "keyed by the PACK language (EN_PACK -> en, RU_PACK -> ru); the manifest's "
            "per-page fastText label is kept as detected_language and never rolled up on "
            "(it is `und` on 32 of the RU pack's 58 rows) [M5]"
        ),
        "skipped_no_silver": skipped,
        "errors": errors,
        "by_language": summarize(records),
        "silent_fabrication_candidates": silent_fabrication_candidates(records),
        "silent_fabrication_note": (
            "[M5] a LIST for a human read, never a count: non-figure, output alnum >= 0.5 x "
            "silver alnum, CER > 1.0, finish=stop, no runaway flag; capped at 10 per arm, "
            "worst CER first. Rev 1's figure-inclusive definition measured the silver's "
            "figure rule (11 of its 12 EN hits were figure_heavy pages)"
        ),
        "pages": [
            {k: v for k, v in rec.items() if k != "markdown"} for rec in records
        ],  # the transcripts stay in raw.jsonl; scored.json stays readable
        "ran_utc": utc_now(),
    }
    stamp(paths, body)
    write_json(paths.tier("tier2") / "ocr.json", body)
    return body


# ---------------------------------------------------------------------------- CLI glue


def cli(args: argparse.Namespace) -> int:
    """Shared by ``tier2 --legs ocr``; kept here so the leg owns its own wiring."""
    from km.common.config import load_config
    from km.common.llm import LLMClient

    cfg = load_config()
    client = LLMClient(cfg)
    client.require_ready()
    paths = RunPaths(root=Path(args.run_root), window=args.window, arm=args.arm)
    body = run(
        paths,
        client=client,
        cfg=cfg,
        alias=args.ocr_alias,
        # [Y1]: absent/empty selector -> the two w1 constants, so a w1 re-run is unchanged.
        packs=resolve_packs(getattr(args, "ocr_pack", None)),
        limit=args.limit,
        width=int(args.width or 1),
        check_first=not args.no_check_images,
        resume=bool(args.resume),
    )
    for lang, roll in body["by_language"].items():
        print(
            f"[{lang}] pages={roll['pages_scored']}/{roll['pages']} "
            f"median_cer={roll['median_cer']} median_wer={roll['median_wer']} "
            f"clean_tier_median_cer={roll['clean_tier_median_cer']} "
            f"(n={roll['clean_tier_pages']}) "
            f"s61_clean_median_cer={roll['s61_clean_median_cer']} "
            f"(n={roll['s61_clean_pages']}) "
            f"runaway={roll['runaway_pages']} near_blank={roll['near_blank_pages']} "
            f"empty={roll['empty_output_pages']}"
        )
        print(
            f"    clean_nonfigure: n={roll['clean_nonfigure_pages']} "
            f"median={roll['clean_nonfigure_median_cer']} "
            f"p75={roll['clean_nonfigure_p75_cer']} p90={roll['clean_nonfigure_p90_cer']} "
            f"(median=statistics.median; p75/p90=sorted[int(p*n)])"
        )
        for tier, cell in roll["near_blank_by_tier"].items():
            print(
                f"    near-blank[{tier}]: {cell['near_blank_pages']}/{cell['pages']} pages "
                f"= {cell['near_blank_per_100_pages']} per 100 (REPORT-ONLY, D11)"
            )
    for pack in body["packs_detail"]:
        print(f"  pack: {pack['path']} sha256={pack['pack_sha256'][:12]}…")
    print(f"  load: {body['load_note']}")
    fab = body["silent_fabrication_candidates"]
    print(f"  silent-fabrication candidates (hand-read, never a count): {len(fab)}")
    for row in fab:
        print(f"    {row['page_id']} [{row['language']}] cer={row['cer']:.3f}")
    return 0


# ------------------------------------------------ the cross-arm comparison [D10][D11]


def _paired_cell(
    pairs: list[tuple[float, float]], *, epsilon: float, excluded: int, unscored: int
) -> dict:
    """One `paired_worse_fraction` row. ``pairs`` is ``(incumbent_cer, candidate_cer)``.

    ``pages_paired + pages_excluded_figure + pages_unscored`` reconciles to the cell's share
    of the shared page set: a non-figure page on which EITHER arm has no CER cannot enter a
    paired statistic, and counting it is what lets a reader tell DROPPED from ABSENT. It is
    not hypothetical: on the frozen w1 join it reads EN 2 and RU 4 (six `sparse`/`dense_plain`
    pages with no CER on one or both arms), which the old bare ``continue`` hid — EN then
    reconciles as 34 paired + 15 figures + 2 unscored = 51, RU as 54 + 0 + 4 = 58.
    """
    worse = sum(1 for i, c in pairs if c > i + epsilon)
    better = sum(1 for i, c in pairs if c < i - epsilon)
    ties = len(pairs) - worse - better
    effective_n = worse + better
    return {
        "epsilon": epsilon,
        "pages_paired": len(pairs),
        "pages_excluded_figure": excluded,
        "pages_unscored": unscored,
        "worse": worse,
        "better": better,
        "ties": ties,
        "effective_n": effective_n,
        "worse_fraction": (worse / effective_n) if effective_n else None,
    }


def _near_blank_view(body: dict) -> dict[str, dict]:
    """One arm's D11 near-blank-per-tier rows, RECOMPUTED when the record predates them.

    A window-1 ``ocr.json`` was written before `_near_blank_by_tier` existed, so reading
    ``by_language[*].near_blank_by_tier`` off it yields nothing — and a comparison that
    silently prints no D11 rows for the older arm is worse than one that computes them from
    the ``pages`` rows, which carry the per-page ``near_blank`` flag the summary rolled up.
    """
    out: dict[str, dict] = {}
    stored = body.get("by_language") or {}
    by_lang: dict[str, list[dict]] = {}
    for page in body.get("pages") or []:
        by_lang.setdefault(str(page.get("language") or "unknown"), []).append(page)
    for lang in sorted(set(stored) | set(by_lang)):
        cells = (stored.get(lang) or {}).get("near_blank_by_tier")
        out[lang] = cells if cells else _near_blank_by_tier(by_lang.get(lang, []))
    return out


def ocr_compare(incumbent: dict, candidate: dict, *, epsilon: float = PAIRED_EPSILON_CER) -> dict:
    """The two arms' ``ocr.json`` bodies → the REPORT-ONLY cross-arm statistics (D10, D11).

    It lives outside the arm because ONE arm's run cannot see the other's pages: both
    statistics below are defined on the JOIN, on ``page_id``.

    ``paired_worse_fraction`` (ruling D10 — REPORT-ONLY, and NO new bound kind):
      pages where ``candidate_cer > incumbent_cer + ε``, over the non-tied pairs, per
      language and per (language, quality_tier); figure layouts excluded.
      (a) MODEL PROPERTY: per-page transcription fidelity, paired so page difficulty cancels.
      (b) OTHER MOVERS, dominant: the TIE RATE, a property of the PACK TIER rather than of
          either model, and ε itself. The w1 readings of THIS function (figure-excluded, the
          scope it computes; reproduced by
          `test_ocr_compare_reproduces_the_frozen_w1_paired_rows`):
          EN 6 worse / 8 better / 20 ties → 0.429 on effective_n 14 (tie rate 20/34 = 59 %);
          EN/clean 5/6/19 → 0.455 on 11 (19/30 = 63 %); RU 11/26/17 → 0.297 on 37;
          RU/clean 1/3/16 → 0.250 on 4 (16/20 = 80 %). Two thirds of the EN clean tier ties,
          so the cell is a coin flip on a dozen pairs — that is why it is reported, not gated.
          (The plan §2.2 prose's "0.481 on 27 pairs", EN tie rate 45 % / EN-clean 54 %, is the
          figure-INCLUSIVE join — a statistic this function does not compute, because the
          silver EXCLUDES figure text.)
      (c) CEILING/FLOOR: 0.0 (never worse) to 1.0 (always worse), 0.5 = no difference;
          ``effective_n`` is printed with every cell and an ``effective_n`` of 0 renders
          ``worse_fraction: None`` — withheld, never a pass. On w1 the effective n is 14 (EN)
          and 37 (RU) out of 109 shared pages, which is the resolution actually on offer.

    ``legible_pages_lost`` (ruling D11): pages the candidate returned NEAR-BLANK that the
    incumbent transcribed at CER < 0.05 — the directional half of the near-blank question,
    the only one whose sign is unambiguous (abstaining on an illegible page is correct;
    abstaining on a page the other arm read is a loss).
      (a) abstention on LEGIBLE pages. (b) the incumbent's own quality is the reference, so
      a weak incumbent shrinks the list; the 0.05 threshold. (c) 0 to the paired page count.
      It is a LIST for a human read and, per D11, never NO-SWAP by itself.
    """
    inc_pages = {str(p.get("page_id")): p for p in (incumbent.get("pages") or [])}
    cand_pages = {str(p.get("page_id")): p for p in (candidate.get("pages") or [])}
    shared = sorted(set(inc_pages) & set(cand_pages))

    by_lang: dict[str, list[tuple[float, float]]] = {}
    by_lang_tier: dict[str, list[tuple[float, float]]] = {}
    excluded_lang: dict[str, int] = {}
    excluded_lang_tier: dict[str, int] = {}
    unscored_lang: dict[str, int] = {}
    unscored_lang_tier: dict[str, int] = {}
    legible_lost: list[dict] = []
    for page_id in shared:
        inc, cand = inc_pages[page_id], cand_pages[page_id]
        lang = str(inc.get("language") or cand.get("language") or "unknown")
        tier = str(inc.get("quality_tier") or cand.get("quality_tier") or "unknown")
        key = f"{lang}/{tier}"
        if cand.get("near_blank") and inc.get("cer") is not None and float(inc["cer"]) < 0.05:
            legible_lost.append(
                {
                    "page_id": page_id,
                    "language": lang,
                    "quality_tier": tier,
                    "layout_class": inc.get("layout_class"),
                    "incumbent_cer": float(inc["cer"]),
                    "candidate_cer": (None if cand.get("cer") is None else float(cand["cer"])),
                    "candidate_near_blank": True,
                    # Report-only field, no rule change: a page BOTH arms abstained on is not
                    # a candidate-only loss, and a near-empty silver page can score CER < 0.05
                    # against furniture. The hand-reader needs the field to discount the row.
                    "incumbent_near_blank": bool(inc.get("near_blank")),
                }
            )
        if _is_figure(inc) or _is_figure(cand):
            excluded_lang[lang] = excluded_lang.get(lang, 0) + 1
            excluded_lang_tier[key] = excluded_lang_tier.get(key, 0) + 1
            continue
        if inc.get("cer") is None or cand.get("cer") is None:
            # Counted, not silently dropped: a cell must reconcile to its share of the
            # shared pages (paired + figures excluded + unscored).
            unscored_lang[lang] = unscored_lang.get(lang, 0) + 1
            unscored_lang_tier[key] = unscored_lang_tier.get(key, 0) + 1
            continue
        pair = (float(inc["cer"]), float(cand["cer"]))
        by_lang.setdefault(lang, []).append(pair)
        by_lang_tier.setdefault(key, []).append(pair)

    inc_packs = list(incumbent.get("packs_detail") or [])
    cand_packs = list(candidate.get("packs_detail") or [])
    inc_shas = [p.get("pack_sha256") for p in inc_packs]
    cand_shas = [p.get("pack_sha256") for p in cand_packs]

    return {
        "kind": "ocr-compare",
        "epsilon": epsilon,
        "arms": {"incumbent": incumbent.get("arm"), "candidate": candidate.get("arm")},
        "packs": {
            "incumbent": inc_packs,
            "candidate": cand_packs,
            # [Y1] is sha-based: two arms that read the SAME manifest bytes through different
            # path spellings (absolute vs repo-relative, or a pack copied out of the repo for
            # one arm) are reading the same pages. Both `packs_detail` lists stay above as the
            # path evidence; the MATCH is the sha list, in pack order.
            # TRI-STATE: `None` = ABSENT (either arm recorded no `packs_detail`, or a sha is
            # missing — every w1 record, written before [Y1]); True/False = the shas were
            # present and did/did not match. "Absent" and "different" are the two cases the
            # scorecard's [Y1] withhold must distinguish, so they are not collapsed here.
            "pack_sha256_match": (
                None
                if (not inc_shas or not cand_shas or not all(inc_shas) or not all(cand_shas))
                else inc_shas == cand_shas
            ),
        },
        "pages_paired": len(shared),
        "unpaired": {
            "incumbent_only": sorted(set(inc_pages) - set(cand_pages)),
            "candidate_only": sorted(set(cand_pages) - set(inc_pages)),
        },
        "paired_worse_fraction": {
            "by_language": {
                lang: _paired_cell(
                    by_lang.get(lang, []),
                    epsilon=epsilon,
                    excluded=excluded_lang.get(lang, 0),
                    unscored=unscored_lang.get(lang, 0),
                )
                for lang in sorted(set(by_lang) | set(excluded_lang) | set(unscored_lang))
            },
            "by_language_tier": {
                key: _paired_cell(
                    by_lang_tier.get(key, []),
                    epsilon=epsilon,
                    excluded=excluded_lang_tier.get(key, 0),
                    unscored=unscored_lang_tier.get(key, 0),
                )
                for key in sorted(
                    set(by_lang_tier) | set(excluded_lang_tier) | set(unscored_lang_tier)
                )
            },
            "note": (
                "REPORT-ONLY (ruling D10): NO new bound kind. Figure layouts excluded, ties "
                "(|delta| <= epsilon) excluded, effective_n printed; effective_n 0 renders "
                "worse_fraction None — withheld, never a pass. Non-figure pages either arm "
                "could not score are counted as pages_unscored, so paired + figure + "
                "unscored reconciles to the cell's share of the join. The tie rate is a "
                "property of the PACK TIER, not of the model"
            ),
        },
        "legible_pages_lost": legible_lost,
        "legible_pages_lost_note": (
            "ruling D11: pages the CANDIDATE returned near-blank that the INCUMBENT "
            "transcribed at CER < 0.05 — a list for a human read, never NO-SWAP by itself"
        ),
        "near_blank_by_tier": {
            "incumbent": _near_blank_view(incumbent),
            "candidate": _near_blank_view(candidate),
        },
        "silent_fabrication_candidates": {
            "incumbent": incumbent.get("silent_fabrication_candidates") or [],
            "candidate": candidate.get("silent_fabrication_candidates") or [],
        },
        "ran_utc": utc_now(),
    }


def compare_cli(args: argparse.Namespace) -> int:
    """``ocr-compare`` — read two arms' ``ocr.json``, print the report rows, optionally write."""
    import json

    inc = json.loads(Path(args.incumbent).read_text(encoding="utf-8"))
    cand = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    body = ocr_compare(inc, cand, epsilon=float(args.epsilon))

    match = body["packs"]["pack_sha256_match"]
    print(
        f"[ocr-compare] paired={body['pages_paired']} eps={body['epsilon']} "
        f"pack_sha256_match={'absent' if match is None else match}"
    )
    for scope in ("by_language", "by_language_tier"):
        for key, cell in body["paired_worse_fraction"][scope].items():
            frac = (
                "unmeasured" if cell["worse_fraction"] is None else f"{cell['worse_fraction']:.3f}"
            )
            print(
                f"  paired-worse-frac[{key}] = {frac} "
                f"(worse {cell['worse']} / better {cell['better']}, ties {cell['ties']}, "
                f"effective_n={cell['effective_n']}, figures excluded "
                f"{cell['pages_excluded_figure']}, unscored {cell['pages_unscored']}"
                f") — REPORT-ONLY [D10]"
            )
    print(f"  legible-page-lost: {len(body['legible_pages_lost'])} page(s) [D11]")
    for row in body["legible_pages_lost"]:
        print(
            f"    {row['page_id']} [{row['language']}/{row['quality_tier']}] "
            f"incumbent_cer={row['incumbent_cer']:.4f} -> candidate near-blank "
            f"(incumbent_near_blank={row['incumbent_near_blank']})"
        )
    for arm in ("incumbent", "candidate"):
        for lang, tiers in body["near_blank_by_tier"][arm].items():
            for tier, cell in tiers.items():
                print(
                    f"  near-blank[{arm}/{lang}/{tier}] = "
                    f"{cell['near_blank_per_100_pages']} per 100 pages "
                    f"({cell['near_blank_pages']}/{cell['pages']}) — REPORT-ONLY [D11]"
                )
    if args.out:
        write_json(Path(args.out), body)
        print(f"  wrote {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """``python -m model_validator.ocr_arm ocr-compare …`` — the two-arm reader.

    It carries its own parser for the same reason `pack_merge` does: it takes no run root,
    no arm and no bars — it reads two finished ``ocr.json`` files — so it does not belong in
    the arm-scoped `python -m model_validator` entry point.
    """
    parser = argparse.ArgumentParser(prog="model_validator.ocr_arm", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ocr-compare", help="two arms' tier2/ocr.json -> the D10/D11 report rows")
    p.add_argument("--incumbent", required=True, help="the INCUMBENT arm's tier2/ocr.json")
    p.add_argument("--candidate", required=True, help="the CANDIDATE arm's tier2/ocr.json")
    p.add_argument("--epsilon", type=float, default=PAIRED_EPSILON_CER)
    p.add_argument("--out", default=None, help="write the comparison JSON here")
    p.set_defaults(func=compare_cli)
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover - module entry point
    sys.exit(main())
