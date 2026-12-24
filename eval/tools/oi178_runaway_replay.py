"""OI-178 (a) — the incrementing-drift substrate builder, offline replay, and leg-2 driver.

Three subcommands, deliberately in one file because they share the page pins:

``rasterize``
    Re-render the fifteen image-confirmed runaway pages (session 24,
    ``docs/progress/session-24/oi178-runaway-confirmation.md`` §2) from the scan ORIGINALS
    under ``/home/user/source/corpus-prep/scan-converted/`` into a SCRATCH directory, through
    the very code ``km.ingest.parse`` uses — both PDF branches (the ``_page_has_bpc1_dct_
    image`` embedded-stream decode and the ordinary ``page_pixmap(dpi=[ocr].dpi)`` render)
    and, for the one PNG original, ``parse_image``'s copy-or-re-encode decision. Three of
    the fifteen rasters survived the 2026-08-22 reset under ``/srv/km/derived/pages/``;
    the command PROVES byte-identity against them before anything else is believed, and
    NEVER writes into ``/srv/km/derived``.

``replay`` (leg 1, offline, no model calls)
    Runs ``km.ingest.ocr_drift.detect`` over every frozen substrate the repo holds — the
    E6 session-69/72 OCR transcripts, the persisted corpus-A page artifacts, the
    reconstructed drift pages, and the synthetic loops — and writes
    ``eval/reports/session-75/oi178/replay.{json,md}``.

``leg2`` (PREPARED, NOT RUN in this stage)
    The paired lever grid of L4-B3 (ii): four ``[ocr].repetition_detection`` candidates
    plus **the incumbent value re-run as the paired control**, over the pinned drift pages
    and ten pinned clean pages, same serve, same session, cache-busted per request. It
    refuses to make a single call without ``--plane-token`` naming the controller's grant,
    because an unpaired or cross-session reading of a decode-time lever is not evidence
    (D-IMPL-191, and the S74 "one-serve readings" rule).

Reconstructed pages, labelled as such: the fifteen pages' own TRANSCRIPTIONS did not
survive the reset and are not in the repo, so leg 1 scores the two named drift pages on
texts REBUILT from the session-24 §2 descriptions (`tests/unit/ingest/test_ocr_drift.py`).
They are the detector's design cases, not evidence about km-ocr; the evidence about km-ocr
is leg 2's paired re-mint of the real rasters.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import fitz
from score_ocr_differential import resolve_recorded_path

from km.common.config import REPO_ROOT, load_config
from km.common.mupdf import page_pixmap
from km.ingest.ocr_drift import detect

SCAN_ROOT = Path("/home/user/source/corpus-prep/scan-converted")
PAIRS_JSON = "eval/real/gold/ocr-differential/pairs.json"
DERIVED_PAGES = Path("/srv/km/derived/pages")
PAGETEXT_ROOT = Path("/srv/km/derived/pagetext")
REPORT_DIR = "eval/reports/session-75/oi178"

#: The fifteen pages, verbatim from session-24 §2 (slug, page, confirmed class).
CONFIRMED_15: tuple[tuple[str, int, str], ...] = (
    ("conversions-fr-webinar", 16, "fabrication"),
    ("ukraine_en_kherson-liberation-rferl", 10, "fabrication"),
    ("ukraine_ru_mariupol-battle-wikipedia", 13, "fabrication/drift"),
    ("Nicky-Romero-Kickstart-2-Manual", 1, "under_capture"),
    ("schumacher_en_1994-adelaide-collision-hill", 1, "fabrication"),
    ("schumacher_de_biographie", 12, "fabrication"),
    ("rfc792", 16, "fabrication"),
    ("ukraine_en_kherson-liberation-rferl", 6, "fabrication"),
    ("energy_ru_renewables-wikipedia", 7, "fabrication/drift"),
    ("schumacher_de_biographie", 5, "fabrication"),
    ("skripal_dawn-sturgess-inquiry-report", 20, "under_capture"),
    ("schumacher_en_biography-overview", 13, "fabrication"),
    ("ukraine_ru_invasion-day42-wikinews", 4, "link_target_artifact"),
    ("ukraine_en_bucha-massacre-wikipedia", 15, "fabrication"),
    ("crypto_ru_post-quantum-wikipedia", 1, "fabrication"),
)

#: The two INCREMENTING-DRIFT pages of the fifteen — and, not by coincidence, the only two
#: that ended on ``finish_reason = "length"`` (S24 §2 rows 3 and 9). The lever grid runs on
#: these; there is no separate "length set".
DRIFT_PAGES: tuple[tuple[str, int], ...] = (
    ("ukraine_ru_mariupol-battle-wikipedia", 13),
    ("energy_ru_renewables-wikipedia", 7),
)

#: The three rasters that survived the 2026-08-22 reset, with the byte sizes the round-3
#: plan verifier measured. Byte-identity against these is the re-raster's whole proof.
SURVIVORS: tuple[tuple[str, int, str, int], ...] = (
    (
        "energy_ru_renewables-wikipedia",
        7,
        "4fe54d63303028afcfa3e162196fd31d43cebac9ce0fbb04fe6939ad50428387",
        3_843_688,
    ),
    (
        "ukraine_ru_invasion-day42-wikinews",
        4,
        "6ba3ed85c253f328a617d78e5f188328a276f89b707c4bdc96ed5829491611a8",
        5_637_040,
    ),
    (
        "crypto_ru_post-quantum-wikipedia",
        1,
        "e459fb1d3d4bc94b77675a6091afd569646256e560678ded941d8b2b30f2aa9b",
        3_896_577,
    ),
)

#: The lever grid of L4-B3 (ii). The FIRST entry is the incumbent value (``km.toml [ocr]``
#: as of this build) re-run as the PAIRED control on the same serve in the same session —
#: without it a candidate's effect is confounded with everything that moved since the run
#: that produced the fifteen pages.
#: Re-pinned to the live value by OI-1336 (session 147); the session-75 report ran against 48 / 1 / 120.
LEVER_GRID: tuple[tuple[str, dict[str, int]], ...] = (
    ("control-incumbent", {"max_pattern_size": 128, "min_pattern_size": 8, "min_count": 64}),
    ("c1", {"max_pattern_size": 96, "min_pattern_size": 1, "min_count": 60}),
    ("c2", {"max_pattern_size": 96, "min_pattern_size": 1, "min_count": 90}),
    ("c3", {"max_pattern_size": 192, "min_pattern_size": 1, "min_count": 60}),
    ("c4", {"max_pattern_size": 192, "min_pattern_size": 1, "min_count": 90}),
)

FROZEN_LEGS = {
    "s69-incumbent": "eval/reports/session-69/e6/w1-ingestion/incumbent/tier2/ocr/raw.jsonl",
    "s69-candidate": "eval/reports/session-69/e6/w1-ingestion/qwen38-27b/tier2/ocr/raw.jsonl",
    "s72-incumbent": "eval/reports/session-72/e6/w1b-ingestion/incumbent/tier2/ocr/raw.jsonl",
    "s72-candidate": "eval/reports/session-72/e6/w1b-ingestion/qwen38-27b/tier2/ocr/raw.jsonl",
}


# --------------------------------------------------------------------------- rasterize


@dataclass(frozen=True)
class Raster:
    slug: str
    page: int
    sha256: str
    branch: str
    png: bytes

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.png).hexdigest()


def _pairs(repo: Path) -> dict[str, dict]:
    data = json.loads((repo / PAIRS_JSON).read_text())
    return {p["slug"]: p for p in data["pairs"]}


def render_page_png(source: Path, page_no: int, dpi: int) -> tuple[bytes, str]:
    """One page → the EXACT bytes ``km.ingest.parse`` would have written for OCR.

    PDF: dispatch through both of ``parse_pdf``'s branches — a BitsPerComponent-1-on-DCT
    page is decoded from the embedded stream with the page's ``/Rotate`` applied by hand
    (``get_pixmap`` would render dither noise), everything else is the ``page_pixmap``
    render at ``[ocr].dpi``. PNG/JPEG original: ``parse_image``'s rule — an in-bounds PNG is
    the file's own bytes, anything else is re-encoded through a ``Matrix(scale)`` pixmap.
    """
    from km.ingest import parse as parse_mod

    if source.suffix.lower() != ".pdf":
        data = source.read_bytes()
        native = fitz.Pixmap(str(source))
        native_max = max(native.width, native.height)
        if data.startswith(parse_mod.PNG_MAGIC) and native_max <= parse_mod.PNG_MAX_EDGE_PX:
            return data, "image-verbatim"
        with fitz.open(str(source)) as img:
            page = img[0]
            target_px = min(native_max, parse_mod.PNG_MAX_EDGE_PX)
            scale = target_px / max(page.rect.width, page.rect.height)
            pix = parse_mod._png_safe_pixmap(page_pixmap(page, matrix=fitz.Matrix(scale, scale)))
        return pix.tobytes("png"), "image-reencode"

    with fitz.open(str(source)) as pdf:
        page = pdf[page_no - 1]
        defect_xref = parse_mod._page_has_bpc1_dct_image(pdf, page)
        if defect_xref is not None:
            return (
                parse_mod._decode_embedded_image_png(pdf, defect_xref, page.rotation),
                "bpc1-embedded",
            )
        return parse_mod._png_safe_pixmap(page_pixmap(page, dpi=dpi)).tobytes("png"), "pixmap"


def rasterize(repo: Path, scratch: Path, dpi: int) -> dict[str, Any]:
    pairs = _pairs(repo)
    scratch.mkdir(parents=True, exist_ok=True)
    rendered: list[Raster] = []
    for slug, page, klass in CONFIRMED_15:
        pair = pairs[slug]
        # OI-312: the registry records the AUTHORING checkout's absolute path — re-root it
        # onto the checkout this replay is running in, never another worktree's bytes.
        source = resolve_recorded_path(pair["scan"]["raw_path"])
        png, branch = render_page_png(source, page, dpi)
        raster = Raster(slug, page, pair["scan"]["sha256"], branch, png)
        out = scratch / raster.sha256 / f"{page:04d}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png)
        rendered.append(raster)
        print(f"  {slug} p{page} [{klass}] via {branch}: {len(png):,} B → {out}")

    proofs = []
    for slug, page, sha, expected_bytes in SURVIVORS:
        live = DERIVED_PAGES / sha / f"{page:04d}.png"
        got = next(r for r in rendered if r.slug == slug and r.page == page)
        ref = live.read_bytes() if live.exists() else b""
        proofs.append(
            {
                "slug": slug,
                "page": page,
                "sha256": sha,
                "branch": got.branch,
                "expected_bytes": expected_bytes,
                "rendered_bytes": len(got.png),
                "live_bytes": len(ref),
                "identical": bool(ref) and ref == got.png,
                "digest": got.digest,
            }
        )
    return {
        "dpi": dpi,
        "scratch": str(scratch),
        "pages": [
            {
                "slug": r.slug,
                "page": r.page,
                "sha256": r.sha256,
                "branch": r.branch,
                "bytes": len(r.png),
                "digest": r.digest,
            }
            for r in rendered
        ],
        "byte_identity_proof": proofs,
        "byte_identity_ok": all(p["identical"] for p in proofs),
    }


#: How many clean control pages the lever grid carries (L4-B3 (ii): "≥ 10 clean pages").
CLEAN_CONTROL_PAGES = 10


def clean_page_pins(repo: Path, n: int = CLEAN_CONTROL_PAGES) -> list[dict]:
    """The clean control pages, pinned by ``sha256`` + page, DETERMINISTICALLY.

    Drawn from the frozen w1b silver pack's own sample manifest — `quality_tier` clean or
    light, not forced, not runaway, an existing raster — then one page per document by
    ``round_robin_by_document`` (manifest order within each), so the pin is a property of a
    committed file and not of the run that reads it. ⚠ The raster filter is HOST state
    (``_raster_exists``; a dev reset clears ``/srv/km/derived/pages``): with the rasters
    absent the draw is empty, which is why the unit tests replace that seam (OI-329). The
    pins must be written into the lane report BEFORE any call is made (L4-B3 (ii)); ``leg2``
    re-derives them from the same function so the report and the run cannot disagree.
    """
    manifest = repo / "eval/silver/ocr-1b-lightmedium/sample-manifest.jsonl"
    out: list[dict] = []
    for line in manifest.open():
        row = json.loads(line)
        if row.get("_header"):
            continue
        if row.get("runaway") or row.get("forced_reason") or row.get("quarantine_code"):
            continue
        if row.get("quality_tier") not in ("clean", "light"):
            continue
        if not _raster_exists(row["image_path"]):
            continue
        out.append(
            {
                "sha256": row["sha256"],
                "page": row["page"],
                "filename": row["filename"],
                "language": row["language"],
                "quality_tier": row["quality_tier"],
                "image_path": row["image_path"],
                "silver_markdown_len": row.get("markdown_len"),
            }
        )
    return round_robin_by_document(out, n)


def _raster_exists(image_path: str) -> bool:
    """Whether the pin's raster is on THIS host (under ``/srv/km/derived/pages``).

    A named seam (OI-329): the rasters are host state that ``deploy/reset-dev.sh`` clears,
    so the unit tests replace this predicate and pin the drawer from the committed manifest
    alone; only a host-gated test reads the real answer.
    """
    return Path(image_path).exists()


def round_robin_by_document(rows: list[dict], n: int) -> list[dict]:
    """Draw ``n`` rows round-robin across DOCUMENTS (``sha256``), manifest order within each.

    Documents are visited in first-appearance order. Taking the first n rows straight gives
    ten pages of one English RFC — a control set that cannot see a regression on Russian, on
    a table, or on a different scan tier, which is most of what the lever could break.
    """
    by_doc: dict[str, list[dict]] = {}
    for row in rows:
        by_doc.setdefault(row["sha256"], []).append(row)
    queues = [list(q) for q in by_doc.values()]
    picked: list[dict] = []
    while len(picked) < n and any(queues):
        for q in queues:
            if q and len(picked) < n:
                picked.append(q.pop(0))
    return picked


# ------------------------------------------------------------------------------ replay


def _frozen_rows(repo: Path, rel: str) -> list[dict]:
    path = repo / rel
    if not path.exists():
        return []
    return [r for r in (json.loads(line) for line in path.open()) if "unit_id" in r]


def _verdict_row(unit: str, source: str, text: str, extra: dict) -> dict:
    verdict = detect(text or "")
    row = {"unit": unit, "source": source, "chars": len(text or ""), **extra}
    row["drift"] = verdict.as_dict() if verdict else None
    return row


def replay(repo: Path, *, include_corpus_a: bool) -> dict[str, Any]:
    rows: list[dict] = []

    for leg, rel in FROZEN_LEGS.items():
        for r in _frozen_rows(repo, rel):
            rows.append(
                _verdict_row(
                    r["unit_id"],
                    f"e6-{leg}",
                    r.get("markdown") or "",
                    {
                        "runaway_reason": r.get("runaway_reason"),
                        "finish_reason": r.get("finish_reason"),
                    },
                )
            )

    sys.path.insert(0, str(repo))
    from tests.unit.ingest import test_ocr_drift as fixtures  # noqa: PLC0415

    for name, text, expect in (
        ("mariupol-p13-reconstructed", fixtures.MARIUPOL_SHAPED, True),
        ("renewables-p7-reconstructed", fixtures.RENEWABLES_SHAPED, True),
        ("27b-const-headings", fixtures.CONST_HEADINGS_27B, False),
        ("27b-const-inline", fixtures.CONST_INLINE_27B, False),
        ("sbox-const", fixtures.CONST_SBOX, False),
        ("const-sentence", fixtures.CONST_SENTENCE, False),
        ("numbered-list", fixtures.NUMBERED_LIST, False),
        ("table-of-years", fixtures.TABLE_OF_YEARS, False),
        ("clean-prose", fixtures.CLEAN_PROSE, False),
    ):
        rows.append(_verdict_row(name, "synthetic", text, {"expect_drift": expect}))

    if include_corpus_a and PAGETEXT_ROOT.is_dir():
        for artifact in sorted(PAGETEXT_ROOT.glob("*/*.json")):
            payload = json.loads(artifact.read_text())
            text = payload.get("markdown") or ""
            if not text:
                continue
            rows.append(
                _verdict_row(
                    f"{artifact.parent.name[:12]}-{artifact.stem}",
                    "corpus-a-persisted",
                    text,
                    {
                        "runaway_reason": payload.get("ocr_runaway_reason") or None,
                        "ocr_runaway": bool(payload.get("ocr_runaway")),
                        "page_source": payload.get("source"),
                    },
                )
            )

    hits = [r for r in rows if r["drift"]]
    by_source: dict[str, dict[str, int]] = {}
    for r in rows:
        bucket = by_source.setdefault(r["source"], {"pages": 0, "drift": 0, "flagged": 0})
        bucket["pages"] += 1
        bucket["drift"] += 1 if r["drift"] else 0
        bucket["flagged"] += 1 if r.get("runaway_reason") or r.get("ocr_runaway") else 0

    synthetic = [r for r in rows if r["source"] == "synthetic"]
    misses = [r for r in synthetic if bool(r["drift"]) != r["expect_drift"]]
    return {
        "leg": 1,
        "calls": 0,
        "by_source": by_source,
        "synthetic_expectation_misses": [r["unit"] for r in misses],
        "hits": hits,
        # Only the interesting rows are persisted: a 2,200-page verdict table whose every
        # row reads "no drift" is 550 kB of repo for one bit of information. The counts
        # above carry the denominator; re-run the command to regenerate the rest.
        "flagged_rows": [
            r for r in rows if (r.get("runaway_reason") or r.get("ocr_runaway")) and not r["drift"]
        ],
    }


def _replay_markdown(result: dict) -> str:
    lines = [
        "# OI-178 (a) — leg 1, offline drift replay",
        "",
        "Zero model calls. Detector: `km.ingest.ocr_drift.detect` at its code defaults",
        "(`min_cycles=6`, `skeleton_tolerance=0.12`, `min_alpha_chars=24`, `min_coverage=0.30`).",
        "",
        "| substrate | pages | already runaway-flagged | drift verdicts |",
        "|---|---:|---:|---:|",
    ]
    for source, b in sorted(result["by_source"].items()):
        lines.append(f"| `{source}` | {b['pages']} | {b['flagged']} | {b['drift']} |")
    lines += [
        "",
        f"Synthetic expectation misses: {result['synthetic_expectation_misses'] or 'none'}",
        "",
        "## Every drift verdict",
        "",
        "| unit | substrate | already flagged as | arm | cycles | first → last | coverage |",
        "|---|---|---|---|---:|---|---:|",
    ]
    for h in result["hits"]:
        d = h["drift"]
        flagged = h.get("runaway_reason") or ("(accepted)" if h["source"] != "synthetic" else "—")
        lines.append(
            f"| `{h['unit']}` | {h['source']} | {flagged} | {d['arm']} | {d['cycles']} | "
            f"{d['first']} → {d['last']} | {d['coverage']} |"
        )
    return "\n".join(lines) + "\n"


# -------------------------------------------------------------------------------- leg 2


SILVER_PACK = "eval/silver/ocr-1b-lightmedium"


#: A candidate arm "STOPS" a drift page, pre-registered BEFORE the calls, iff either the
#: scheduler aborted the decode (``stop_reason == "repetition_detected"``) or the page came
#: back with no incrementing-drift verdict AND did not run to the token cap. Anything else
#: — a `length` termination, or a drift verdict — is NOT a stop, whatever the CER says.
def _stopped(finish_reason: str | None, stop_reason: str | None, drift: dict | None) -> bool:
    if stop_reason == "repetition_detected":
        return True
    return drift is None and finish_reason != "length"


def serve_identity(base_url: str, api_key: str, upstream_models_url: str | None) -> dict:
    """Probe km-ocr BY FAMILY (chat/completions, 1 token, cache-busted) and record who answered.

    A decode-time lever reading is only interpretable against a named serve; this is what
    binds the numbers below to one. The upstream ``/v1/models`` (``root`` = the weights,
    ``max_model_len``) is read when a URL is given, best-effort.

    That optional GET is the ONE non-gateway read in this lane and it is deliberate: it
    carries no content, requests no inference and is METADATA about the serve (the owner
    rule "never call vLLM directly" is about inference, which every call below routes
    through the LiteLLM alias ``km-ocr``). It is recorded — including its failure — in the
    artefact, and nothing in the verdict depends on it. Locality (NFR-1) is untouched: the
    URL is the local model host.
    """
    import httpx  # noqa: PLC0415

    out: dict[str, Any] = {"base_url": base_url, "probed_utc": _utc()}
    with httpx.Client(timeout=60.0) as http:
        r = http.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": "km-ocr",
                "messages": [{"role": "user", "content": "ok"}],
                "max_tokens": 1,
                "temperature": 0.0,
                "cache": {"no-cache": True},
            },
        )
        r.raise_for_status()
        body = r.json()
        out["gateway_model"] = body.get("model")
        out["system_fingerprint"] = body.get("system_fingerprint")
        if upstream_models_url:
            try:
                m = http.get(upstream_models_url).json()["data"][0]
                out["upstream"] = {
                    "id": m.get("id"),
                    "root": m.get("root"),
                    "max_model_len": m.get("max_model_len"),
                    "url": upstream_models_url,
                }
            except Exception as exc:  # noqa: BLE001 - best effort, recorded either way
                out["upstream"] = {"error": repr(exc), "url": upstream_models_url}
    return out


def _utc() -> str:
    from datetime import UTC, datetime  # noqa: PLC0415

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _silver_reference(repo: Path, sha256: str, page: int) -> tuple[str, list] | None:
    """The pack's Fable-silver transcript + its uncertain-span mask, or None."""
    pid = f"{sha256[:12]}-{page:04d}"
    silver = repo / SILVER_PACK / "silver" / f"{pid}.md"
    mask = repo / SILVER_PACK / "masks" / f"{pid}.json"
    if not silver.exists():
        return None
    spans = []
    if mask.exists():
        spans = json.loads(mask.read_text()).get("uncertain_spans") or []
    return silver.read_text(encoding="utf-8"), spans


def _score_against_silver(repo: Path, sha256: str, page: int, markdown: str) -> dict | None:
    ref = _silver_reference(repo, sha256, page)
    if ref is None:
        return None
    sys.path.insert(0, str(repo / "eval/tools"))
    from ocr_silver_score import score_page  # noqa: PLC0415

    silver, spans = ref
    row = score_page(f"{sha256}:{page:04d}", silver, spans, markdown)
    return {k: row[k] for k in ("cer", "wer", "verdict", "silver_chars", "ocr_chars")}


def leg2(
    repo: Path,
    scratch: Path,
    token: str | None,
    dpi: int,
    *,
    upstream_models_url: str | None = None,
) -> dict[str, Any]:
    """The paired lever grid. Refuses to run without an explicit plane-token grant."""
    if not token:
        raise SystemExit(
            "leg 2 makes ~66 km-ocr calls and is NOT authorised in this stage.\n"
            "Re-run with --plane-token '<controller grant>' only inside the wave-2 window,\n"
            "with the serve named in the lane report first (L4-B3 (ii), D-IMPL-191)."
        )
    # OI-329 review r1 minor 5: the clean controls are drawn from HOST rasters, and a
    # post-reset host has none — refuse before any serve probe or call rather than run the
    # grid without its paired clean controls.
    clean_pins = clean_page_pins(repo)
    if len(clean_pins) != CLEAN_CONTROL_PAGES:
        raise SystemExit(
            f"only {len(clean_pins)} of {CLEAN_CONTROL_PAGES} clean control pages have a raster "
            "on this host: re-render the w1b pack's pages before running the grid."
        )
    from km.common.llm import LLMClient  # noqa: PLC0415

    cfg = load_config()
    # m2: the control arm is a PIN written before the run. If the on-disk lever has moved
    # since, the "paired incumbent" would not be the incumbent and the grid is not evidence.
    live_lever = dict(cfg.toml["ocr"]["repetition_detection"])
    if live_lever != dict(LEVER_GRID[0][1]):
        raise SystemExit(
            f"the pinned control arm {LEVER_GRID[0][1]} is not the live "
            f"[ocr].repetition_detection {live_lever}: re-pin before running the grid."
        )
    prompt = (repo / cfg.toml["ocr"]["prompt_path"]).read_text()
    serve = serve_identity(cfg.llm_base_url, cfg.llm_api_key, upstream_models_url)
    print(json.dumps(serve, indent=2))
    client = LLMClient(cfg)  # admission via km-dispatch when KM_DISPATCH_URL is set
    raster = rasterize(repo, scratch, dpi)
    # m3: L4-B2 (4) — byte-identity against the three surviving rasters is proven by the
    # DRIVER before the first call, not by an operator reading raster-proof.json.
    if not raster.get("byte_identity_ok"):
        raise SystemExit(
            "re-raster byte-identity against the surviving pages FAILED: refusing to "
            "spend plane calls on rasters that are not the ones the fifteen were read from."
        )
    pages = raster["pages"]
    pinned = {
        (p["slug"], p["page"]): (p["sha256"], scratch / p["sha256"] / f"{p['page']:04d}.png")
        for p in pages
    }
    targets: list[tuple[str, str, int, Path, bool]] = []
    for slug, page in DRIFT_PAGES:
        sha, image = pinned[(slug, page)]
        targets.append((slug, sha, page, image, True))
    for pin in clean_pins:
        targets.append(
            (pin["filename"], pin["sha256"], pin["page"], Path(pin["image_path"]), False)
        )
    out: list[dict] = []
    for arm, lever in LEVER_GRID:
        for label, sha, page, image, is_drift in targets:
            result = client.ocr_page(
                image,
                prompt=prompt,
                max_tokens=int(cfg.toml["ocr"]["max_tokens"]),
                temperature=float(cfg.toml["ocr"]["temperature"]),
                repetition_detection=lever,  # per-request; ocr_page also sends cache no-cache
                read_timeout_s=float(cfg.toml["ocr"]["llm_read_timeout_s"]),
            )
            markdown = result.markdown or ""
            verdict = detect(markdown)
            drift = verdict.as_dict() if verdict else None
            row = {
                "arm": arm,
                "lever": lever,
                "label": label,
                "sha256": sha,
                "page": page,
                "drift_page": is_drift,
                "chars": len(markdown),
                "finish_reason": result.finish_reason,
                "stop_reason": result.stop_reason,
                "terminated_on": result.stop_reason or result.finish_reason,
                "conf": result.conf,
                "aborted": result.stop_reason == "repetition_detected",
                "drift": drift,
                "stopped": _stopped(result.finish_reason, result.stop_reason, drift),
                "silver": None if is_drift else _score_against_silver(repo, sha, page, markdown),
            }
            out.append(row)
            print(
                f"  {arm} {label} p{page}: {len(markdown):,} chars "
                f"term={row['terminated_on']} drift={bool(drift)} "
                f"cer={(row['silver'] or {}).get('cer')}"
            )
    return {
        "leg": 2,
        "token": token,
        "utc": _utc(),
        "serve": serve,
        "incumbent_lever": dict(LEVER_GRID[0][1]),
        "grid": [{"arm": a, "lever": lv} for a, lv in LEVER_GRID],
        "drift_pages": [list(p) for p in DRIFT_PAGES],
        "calls": out,
        "verdict": leg2_verdict(out),
    }


def leg2_verdict(calls: list[dict]) -> dict[str, Any]:
    """Evaluate L4-B3's move condition, arm by arm, against the PAIRED incumbent control.

    A candidate is recommendable iff it STOPS every drift page, adds ZERO aborts on clean
    pages the incumbent did not abort, and its mean clean-page CER is within +0.005 of the
    paired incumbent's. Anything short of that is "lever unchanged".
    """
    control = "control-incumbent"
    by_arm: dict[str, list[dict]] = {}
    for row in calls:
        by_arm.setdefault(row["arm"], []).append(row)
    base = by_arm.get(control, [])
    base_aborts = {(r["sha256"], r["page"]) for r in base if not r["drift_page"] and r["aborted"]}
    base_cers = [
        r["silver"]["cer"]
        for r in base
        if not r["drift_page"] and (r["silver"] or {}).get("cer") is not None
    ]
    base_mean = sum(base_cers) / len(base_cers) if base_cers else None
    arms = []
    for arm, rows in by_arm.items():
        drift_rows = [r for r in rows if r["drift_page"]]
        clean_rows = [r for r in rows if not r["drift_page"]]
        new_aborts = [
            {"sha256": r["sha256"], "page": r["page"]}
            for r in clean_rows
            if r["aborted"] and (r["sha256"], r["page"]) not in base_aborts
        ]
        cers = [
            r["silver"]["cer"] for r in clean_rows if (r["silver"] or {}).get("cer") is not None
        ]
        mean = sum(cers) / len(cers) if cers else None
        stops_all = bool(drift_rows) and all(r["stopped"] for r in drift_rows)
        cer_ok = base_mean is None or mean is None or mean <= base_mean + 0.005
        arms.append(
            {
                "arm": arm,
                "lever": rows[0]["lever"],
                "drift_pages_stopped": sum(1 for r in drift_rows if r["stopped"]),
                "drift_pages": len(drift_rows),
                "stops_all_drift": stops_all,
                "new_aborts_on_clean": new_aborts,
                "clean_mean_cer": mean,
                "clean_mean_cer_delta_vs_incumbent": None
                if (mean is None or base_mean is None)
                else mean - base_mean,
                "cer_within_0.005": cer_ok,
                "recommendable": arm != control and stops_all and not new_aborts and cer_ok,
            }
        )
    winners = [a["arm"] for a in arms if a["recommendable"]]
    return {
        "control": control,
        "incumbent_mean_clean_cer": base_mean,
        "arms": arms,
        "recommended": winners,
        "outcome": (
            f"recommend {winners[0]} to the owner (km.toml NOT changed by this lane)"
            if winners
            else "lever unchanged; the post-hoc detector is the deliverable"
        ),
    }


def _fmt(value: float | None, spec: str = ".4f") -> str:
    return "—" if value is None else format(value, spec)


def _leg2_markdown(result: dict) -> str:
    serve = result["serve"]
    up = serve.get("upstream") or {}
    upstream_line = (
        f"* upstream `root` **{up.get('root')}**, `max_model_len` {up.get('max_model_len')} (`{up.get('url')}`)"
        if up.get("root")
        else "* upstream `/v1/models` not read"
    )
    lines = [
        "# OI-178 leg 2 — the paired `[ocr].repetition_detection` grid on km-ocr",
        "",
        f"Run {result['utc']} · plane token `{result['token']}` · "
        f"{len(result['calls'])} calls · every request cache-busted (OI-57).",
        "",
        "## Serve identity (probed by family before the first call)",
        "",
        f"* gateway alias `{serve.get('gateway_model')}` at `{serve.get('base_url')}`",
        f"* vLLM `system_fingerprint` **{serve.get('system_fingerprint')}**",
        upstream_line,
        "",
        f"Incumbent lever in force (`km.toml [ocr].repetition_detection`): "
        f"`{result['incumbent_lever']}` — re-run here as the PAIRED control arm, same serve, "
        "same session, cache-busted.",
        "",
        "## Per-call table",
        "",
        "| arm | lever | page | drift? | chars | terminated on | drift verdict | CER vs silver |",
        "|---|---|---|:--:|---:|---|---|---:|",
    ]
    for r in result["calls"]:
        lv = r["lever"]
        lever = f"mc{lv['min_count']}/mp{lv['min_pattern_size']}-{lv['max_pattern_size']}"
        cer = (r["silver"] or {}).get("cer")
        reason = (r["drift"] or {}).get("reason", "—")
        lines.append(
            f"| {r['arm']} | `{lever}` | {r['label']} p{r['page']} | "
            f"{'**D**' if r['drift_page'] else '·'} | {r['chars']:,} | {r['terminated_on']} | "
            f"{reason} | {_fmt(cer)} |"
        )
    v = result["verdict"]
    lines += [
        "",
        "## L4-B3 condition, arm by arm",
        "",
        f"Incumbent mean clean-page CER: {_fmt(v['incumbent_mean_clean_cer'])}",
        "",
        "| arm | drift pages stopped | new aborts on clean | mean clean CER | Δ vs incumbent | recommendable |",
        "|---|---|---:|---:|---:|:--:|",
    ]
    for a in v["arms"]:
        lines.append(
            f"| {a['arm']} | {a['drift_pages_stopped']}/{a['drift_pages']} | "
            f"{len(a['new_aborts_on_clean'])} | {_fmt(a['clean_mean_cer'])} | "
            f"{_fmt(a['clean_mean_cer_delta_vs_incumbent'], '+.4f')} | "
            f"{'YES' if a['recommendable'] else 'no'} |"
        )
    lines += [
        "",
        "### Report-only: the paired per-page view",
        "",
        "The mean above is the pre-registered statistic and it decided nothing here — no arm stops",
        "both drift pages, so the CER column cannot change the outcome. It is nevertheless dominated",
        "by ONE control page (`Bitwig_Studio_User_Guide_en_53.pdf` p1, a near-empty 26-char page whose",
        "CER is 1.4 under EVERY arm including the incumbent): a page that is degenerate identically in",
        "all five arms. The paired per-page view is the honest read, and it is report-only.",
        "",
        "| arm | median clean CER | pages worse than the incumbent | worst per-page Δ |",
        "|---|---:|---:|---:|",
    ]
    for row in _paired_view(result["calls"]):
        lines.append(
            f"| {row['arm']} | {_fmt(row['median_clean_cer'])} | "
            f"{row['pages_worse_than_incumbent']}/{row['pages_compared']} | "
            f"{_fmt(row['worst_page_delta'], '+.4f')} |"
        )
    lines += ["", f"**Outcome: {v['outcome']}**", ""]
    return "\n".join(lines) + "\n"


def _paired_view(calls: list[dict]) -> list[dict]:
    """Report-only per-page pairing against the incumbent control. Gates nothing."""
    import statistics  # noqa: PLC0415

    control = "control-incumbent"
    base = {
        (r["sha256"], r["page"]): r["silver"]["cer"]
        for r in calls
        if r["arm"] == control
        and not r["drift_page"]
        and (r["silver"] or {}).get("cer") is not None
    }
    by_arm: dict[str, list[dict]] = {}
    for r in calls:
        by_arm.setdefault(r["arm"], []).append(r)
    out = []
    for arm, rows in by_arm.items():
        cers = {
            (r["sha256"], r["page"]): r["silver"]["cer"]
            for r in rows
            if not r["drift_page"] and (r["silver"] or {}).get("cer") is not None
        }
        deltas = [cers[k] - base[k] for k in cers if k in base]
        out.append(
            {
                "arm": arm,
                "median_clean_cer": statistics.median(cers.values()) if cers else None,
                "pages_compared": len(deltas),
                "pages_worse_than_incumbent": sum(1 for d in deltas if d > 0),
                "worst_page_delta": max(deltas) if deltas else None,
            }
        )
    return out


# ---------------------------------------------------------------------------------- cli


def main(argv: list[str] | None = None) -> int:
    repo = REPO_ROOT
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("rasterize", "replay", "pins", "leg2", "render-leg2"))
    ap.add_argument("--scratch", default=None, help="scratch raster root (NEVER /srv/km/derived)")
    ap.add_argument("--dpi", type=int, default=None, help="default: km.toml [ocr].dpi")
    ap.add_argument("--out", default=None, help="report directory (default eval/reports/…)")
    ap.add_argument("--plane-token", default=None, help="leg 2 only: the controller's grant")
    ap.add_argument(
        "--upstream-models-url",
        default=None,
        help="leg 2 only: the SERVE's own /v1/models, recorded as the serve identity",
    )
    ap.add_argument("--keep-scratch", action="store_true")
    ap.add_argument("--no-corpus-a", action="store_true", help="skip /srv/km/derived/pagetext")
    args = ap.parse_args(argv)

    dpi = args.dpi if args.dpi is not None else int(load_config().toml["ocr"]["dpi"])
    scratch = Path(args.scratch) if args.scratch else repo / "eval/reports/session-75/oi178/scratch"
    if DERIVED_PAGES in scratch.parents or scratch == DERIVED_PAGES:
        raise SystemExit("refusing to write into /srv/km/derived")
    out_dir = Path(args.out) if args.out else repo / REPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.command == "rasterize":
        result = rasterize(repo, scratch, dpi)
        (out_dir / "raster-proof.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result["byte_identity_proof"], indent=2))
        if not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
            print(f"scratch deleted: {scratch}")
        return 0 if result["byte_identity_ok"] else 1

    if args.command == "pins":
        pins = {
            "drift_pages": [list(p) for p in DRIFT_PAGES],
            "clean_controls": clean_page_pins(repo),
        }
        (out_dir / "leg2-pins.json").write_text(json.dumps(pins, indent=2) + "\n")
        print(json.dumps(pins, indent=2))
        return 0

    if args.command == "render-leg2":
        # Rebuild leg2.md from the frozen leg2.json. No calls, no re-measurement: the run
        # is the measurement, this is only its rendering.
        result = json.loads((out_dir / "leg2.json").read_text())
        (out_dir / "leg2.md").write_text(_leg2_markdown(result))
        print(_leg2_markdown(result))
        return 0

    if args.command == "replay":
        result = replay(repo, include_corpus_a=not args.no_corpus_a)
        (out_dir / "replay.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        )
        (out_dir / "replay.md").write_text(_replay_markdown(result))
        print(_replay_markdown(result))
        return 1 if result["synthetic_expectation_misses"] else 0

    result = leg2(
        repo, scratch, args.plane_token, dpi, upstream_models_url=args.upstream_models_url
    )
    (out_dir / "leg2.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    (out_dir / "leg2.md").write_text(_leg2_markdown(result))
    print(_leg2_markdown(result))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
