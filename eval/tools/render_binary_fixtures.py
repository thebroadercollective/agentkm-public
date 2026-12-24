"""Render binary fixtures: the Wave-3a E2E set, and W2's bucket-D renders.

Two independent modes (``--mode``):

- ``e2e`` (default, unchanged): the Wave 3a Task 15 fixtures under
  `eval/corpus/render/` — documented immediately below.
- ``w2-d3`` / ``w2-scan-sources`` / ``w2-d5-fragment``: the run-corpus bucket-D
  renders (corpus plan Track B **T-B1** and Track S **T-S3**) under
  `eval/synthetic-run/render/`. See that section's own header, near the bottom
  of this file.

Wave 3a Task 15 (`eval/corpus/render/` — gitignored).

The synthetic corpus is text-first; these fixtures exercise the binary paths the
45 docs miss (wave plan "### Task 15"):

  good (expected terminal status: active)
    techdoc/ns3000-datasheet-en-render.pdf     corpus md → PDF via LibreOffice (parse-native)
    standard/stp-7412-priemka-nasosov-ru-render.pdf  RU corpus md → PDF (parse-native, RU)
    textbook/hydraulics-basics-en-render.doc   corpus md → legacy .doc (identify convert path)
    techdoc/scanned-gold-pages.pdf             image-only PDF from 3 gold OCR pages (OCR routing)
    email/flow-test-followup-attach-en.eml     EML with an xlsx attachment (attachment expansion;
                                               NOT in the plan's fixture list — added because the
                                               corpus emails are single-part text/plain, so the
                                               plan's "EML docs produced attachment child docs"
                                               E2E assertion is unsatisfiable without it)

  planted-bad (expected quarantine)
    badfix/garbage-bytes.txt                   random bytes → GARBLED (doc scope)
    badfix/truncated.pdf                       %PDF header + junk (unrepairable) → CORRUPT
                                               (plain byte-truncation gets repaired by MuPDF —
                                               see build_truncated_pdf)

Output paths are laid out as `<source_type dir>/<name>` so the E2E harness can copy
them into the tmp intake dir alongside `eval/corpus/docs/*` and the `[[intake.mapping]]`
path-glob rules classify them. Deterministic where the toolchain allows (fixed RNG seed,
fixed EML date); LibreOffice/openpyxl outputs embed timestamps, so fixture sha256s vary
across runs — the E2E database is created fresh each run, so nothing depends on stable
hashes. Requires `soffice` on PATH. Idempotent: existing outputs are kept unless --force.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path

import fitz  # PyMuPDF

from km.common import soffice

REPO_ROOT = Path(__file__).resolve().parents[2]
CORPUS_DOCS = REPO_ROOT / "eval" / "corpus" / "docs"
GOLD_IMAGES = REPO_ROOT / "eval" / "gold" / "ocr" / "images"
RENDER_ROOT = REPO_ROOT / "eval" / "corpus" / "render"

# (corpus md, output subpath, soffice target format)
_SOFFICE_RENDERS = (
    ("techdoc/ns3000-datasheet-en.md", "techdoc/ns3000-datasheet-en-render.pdf", "pdf"),
    (
        "standard/stp-7412-priemka-nasosov-ru.md",
        "standard/stp-7412-priemka-nasosov-ru-render.pdf",
        "pdf",
    ),
    ("textbook/hydraulics-basics-en.md", "textbook/hydraulics-basics-en-render.doc", "doc"),
)

# All en_print (same language — a mixed-language scanned doc would invite
# OCR_LANG_MISMATCH region outcomes, which this fixture is not meant to plant).
_SCANNED_GOLD_PAGES = ("ocr-0001.png", "ocr-0002.png", "ocr-0003.png")
_SCANNED_OUT = "techdoc/scanned-gold-pages.pdf"
_SCANNED_DPI = 200.0

_EML_OUT = "email/flow-test-followup-attach-en.eml"
_GARBAGE_OUT = "badfix/garbage-bytes.txt"
_TRUNCATED_OUT = "badfix/truncated.pdf"

# OI-13: a byte-variant PREDECESSOR of the figure-bearing render. The E2E harness
# submits it at that render's intake_relpath FIRST, then submits the real render, so
# the real render auto-supersedes the predecessor via intake's M8 exact-match branch
# (FR-I1, system-actor, audited). Predecessor-FIRST is load-bearing: the real render
# is the corpus's sole visual-chunk source and identify won't demote a superseded doc,
# so the real render must stay active. Lives in a reserved `_versions/` subdir that the
# E2E `_stage_corpus` skips (it is submitted explicitly, not staged); covered by
# .gitignore's `eval/corpus/render/`.
VERSION_PREDECESSOR_SRC_REL = "techdoc/ns3000-datasheet-en-render.pdf"
VERSION_PREDECESSOR_OUT = "_versions/ns3000-datasheet-en-render.pred.pdf"


def _soffice_convert(src: Path, out_dir: Path, target: str) -> Path:
    """LibreOffice headless convert, through the one launcher (km.common.soffice, OI-915): inside an empty
    network namespace, on a profile directory the launcher makes for this conversion and removes."""
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = soffice.run_convert(src, target, out_dir, timeout_s=300)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, "soffice", proc.stdout, proc.stderr)
    produced = out_dir / (src.stem + f".{target}")
    if not produced.exists():
        raise RuntimeError(f"soffice produced no output for {src} -> {target}")
    return produced


def _figure_png_bytes() -> bytes:
    """Deterministic 420×300 px chart-like PNG (PIL) — the planted PDF figure."""
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (420, 300), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([10, 10, 409, 289], outline="black", width=2)
    d.text((24, 20), "NS-3000 head vs flow (trimmed impeller)", fill="black")
    pts = [(40, 250), (110, 210), (180, 180), (250, 160), (320, 155), (390, 158)]
    d.line(pts, fill="black", width=3)
    for x, y in pts:
        d.ellipse([x - 4, y - 4, x + 4, y + 4], fill="black")
    d.line([(40, 260), (390, 260)], fill="black", width=1)
    d.line([(40, 40), (40, 260)], fill="black", width=1)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _plant_figure(pdf_path: Path) -> None:
    """Embed a ≥100×100 px raster image on page 1 of a rendered (native-text)
    PDF: parse exports it as a figure → visual chunk → the E2E run exercises
    the caption + dual-arm embed path live (the text-first corpus never would)."""
    doc = fitz.open(str(pdf_path))
    page = doc[0]
    rect = fitz.Rect(
        page.rect.width - 240, page.rect.height - 200, page.rect.width - 30, page.rect.height - 50
    )
    page.insert_image(rect, stream=_figure_png_bytes())
    doc.saveIncr()
    doc.close()


def build_soffice_renders(force: bool) -> list[Path]:
    outputs = []
    for rel_src, rel_out, target in _SOFFICE_RENDERS:
        out = RENDER_ROOT / rel_out
        outputs.append(out)
        if out.exists() and not force:
            continue
        produced = _soffice_convert(CORPUS_DOCS / rel_src, out.parent, target)
        produced.replace(out)
        if out.name == "ns3000-datasheet-en-render.pdf":
            _plant_figure(out)
    return outputs


def build_scanned_pdf(force: bool) -> Path:
    """Image-only 'scanned' PDF: each gold page PNG becomes one full-page image."""
    out = RENDER_ROOT / _SCANNED_OUT
    if out.exists() and not force:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image

    doc = fitz.open()
    for name in _SCANNED_GOLD_PAGES:
        img_path = GOLD_IMAGES / name
        with Image.open(img_path) as im:
            w_px, h_px = im.size
        # Page size in points for the image's true DPI (200): px * 72 / dpi.
        w_pt = w_px * 72.0 / _SCANNED_DPI
        h_pt = h_px * 72.0 / _SCANNED_DPI
        page = doc.new_page(width=w_pt, height=h_pt)
        page.insert_image(page.rect, filename=str(img_path))
    doc.save(str(out))
    doc.close()
    return out


def _attachment_xlsx_bytes() -> bytes:
    """Small unique workbook (openpyxl) — the attachment child document."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Retest points"
    ws.append(["point", "flow_m3h", "head_m", "note"])
    ws.append(["P1", 118, 46.5, "retest after impeller trim"])
    ws.append(["P2", 132, 44.1, "retest after impeller trim"])
    ws.append(["P3", 147, 41.0, "witnessed"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_attachment_eml(force: bool) -> Path:
    out = RENDER_ROOT / _EML_OUT
    if out.exists() and not force:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    msg = EmailMessage()
    msg["From"] = "Dana Whitfield <d.whitfield@novapumps.example>"
    msg["To"] = "Elena Marsh <e.marsh@orionprogram.example>"
    msg["Subject"] = "Flow retest points after impeller trim - data attached"
    msg["Date"] = formatdate(1747745100, usegmt=True)  # fixed: 2025-05-20 12:45 UTC
    msg["Message-ID"] = "<flow-retest-0001@novapumps.example>"
    msg.set_content(
        "Elena,\n"
        "\n"
        "Attached are the three retest points we ran after the impeller trim on\n"
        "the NS-3000 duty pump. Head at the P1 duty point is now 46.5 m at\n"
        "118 m3/h, which is inside the acceptance band from STP-7412.\n"
        "\n"
        "On Mon, 12 May 2025 14:05:00 +0300, Tom Reyes wrote:\n"
        "> The 52 kW reading from the trial run looks noticeably above the\n"
        "> datasheet figure for the NS-3000.\n"
        "\n"
        "The retest shaft power came in at 48.9 kW, so the earlier 52 kW figure\n"
        "was the power-meter calibration issue after all.\n"
        "\n"
        "Dana\n"
    )
    msg.add_attachment(
        _attachment_xlsx_bytes(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="ns3000-flow-retest-points.xlsx",
    )
    out.write_bytes(bytes(msg))
    return out


def build_garbage_txt(force: bool) -> Path:
    """Random bytes: decoded with errors='replace' at parse, nearly every token
    carries U+FFFD → GARBLED fires (last doc-scope Gate-A outcome wins the code)."""
    out = RENDER_ROOT / _GARBAGE_OUT
    if out.exists() and not force:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(0xC0FFEE)
    body = bytearray(rng.randbytes(6000))
    for i in range(0, len(body), 37):  # sprinkle spaces so gate tokenization sees many tokens
        body[i] = 0x20
    out.write_bytes(bytes(body))
    return out


def build_truncated_pdf(force: bool) -> Path:
    """Corrupt PDF: a %PDF header with no recoverable objects behind it.

    A plain byte-truncation of a real PDF is NOT reliably corrupt — MuPDF's
    repair pass opens 40%-, 10%-, even 300-byte prefixes of the LibreOffice
    render as 0-page documents (measured 2026-07-10), which would route to
    parse instead of quarantining CORRUPT at identify. A %PDF-1.7 header
    followed by random bytes deterministically raises fitz.FileDataError →
    identify's probe → CORRUPT (the plan's expected code)."""
    out = RENDER_ROOT / _TRUNCATED_OUT
    if out.exists() and not force:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(0xBADF00D)
    out.write_bytes(b"%PDF-1.7\n" + rng.randbytes(4096))
    return out


def version_predecessor_bytes(base: bytes) -> bytes:
    """`base` with exactly one byte flipped (XOR 0xFF at len // 2) — a
    guaranteed-different sha256 at the same length. Deterministic (no RNG).

    Raises ValueError on empty input: an empty successor would share the base's
    sha and silently no-op the M8 supersede the fixture exists to exercise."""
    if not base:
        raise ValueError("version_predecessor_bytes: empty input")
    off = len(base) // 2
    ba = bytearray(base)
    ba[off] ^= 0xFF
    return bytes(ba)


def build_version_predecessor(force: bool = False) -> Path:
    """Emit `version_predecessor_bytes(<built figure render>)` to
    `RENDER_ROOT/_versions/…`. Requires `build_soffice_renders` to have produced
    the figure render first (it is the byte source)."""
    src = RENDER_ROOT / VERSION_PREDECESSOR_SRC_REL
    out = RENDER_ROOT / VERSION_PREDECESSOR_OUT
    if out.exists() and not force:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(version_predecessor_bytes(src.read_bytes()))
    return out


def build_all(force: bool = False) -> list[Path]:
    if shutil.which("soffice") is None:
        raise RuntimeError("soffice not found on PATH — required for PDF/.doc fixtures")
    outputs = build_soffice_renders(force)
    outputs.append(build_scanned_pdf(force))
    outputs.append(build_attachment_eml(force))
    outputs.append(build_garbage_txt(force))
    outputs.append(build_truncated_pdf(force))
    # OI-13: predecessor is derived from the figure render — build renders first.
    outputs.append(build_version_predecessor(force))
    return outputs


# ===========================================================================
# W2 / bucket D — T-B1 (D3 binaries) and the T-S3 (D5) scan SOURCES
# ===========================================================================
#
# Corpus plan: docs/plans/session-16/2026-07-28-run-corpus-machine-gold-plan.md
#   §1.4 D3 (22 binary/format blind-spot renders) + D5 (30 synthetic scans),
#   §2.0 artifact tree, §3.2 manifest row shape,
#   Track B T-B1 and Track S T-S3.
# Wave-2 build brief: docs/plans/session-19/2026-08-01-t-w2-wave-2-build-brief.md
#   C-1 — the 52 `owner="authored"` / `format="binary"` WsDocument rows are
#   IDENTIFIERS ONLY. `generate_corpus.py` skips every one of them
#   (`:1784` filters on `owner == "generator"`), so their *content* is authored
#   here, from the worldspec's own data: each authored row is referenced by
#   exactly one fact, and the rendered artifact states that fact's `value_raw`
#   verbatim so extraction recall on the row is measurable.
#
# Sterility discipline (§2.1 precision denominator): W2 is a closed world, so
# a claim that matches no planted fact is a *false positive by construction*.
# The filler prose below therefore carries **no digit and no unit anywhere** —
# the only number in any of these 52 artifacts is its own planted `value_raw`.
# (D3's `code` + `spreadsheet` rows are extraction-ineligible outright,
# `km.claims.extract.INELIGIBLE_SOURCE_TYPES`; the rule is applied uniformly
# regardless, so a future eligibility change cannot silently poison the
# denominator.)
#
# Determinism: docx/pptx/xlsx are OOXML zips whose core properties and zip
# entry metadata are pinned (the `make_spreadsheets.py` recipe), .eml pins
# Date/Message-ID/MIME boundary, .py/.txt are plain text — all byte-identical
# across runs. Legacy `.doc` goes through `soffice`, which is byte-stable for
# these inputs (verified) but is not contractually so.

W2_ROOT = REPO_ROOT / "eval" / "synthetic-run"
W2_SPEC_PATH = W2_ROOT / "worldspec-w2.json"
W2_RENDER_ROOT = W2_ROOT / "render"
W2_SCAN_SOURCE_ROOT = W2_RENDER_ROOT / "scan-sources"
W2_FRAGMENT_DIR = W2_ROOT / "manifest-fragments"

#: Pinned so every OOXML container this tool writes is byte-reproducible.
W2_FIXED_TIMESTAMP = datetime(2026, 7, 28, 0, 0, 0)
W2_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
_OOXML_MODIFIED_RE = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")
_OOXML_CREATED_RE = re.compile(rb"(<dcterms:created[^>]*>)[^<]*(</dcterms:created>)")

#: `render_scan_sim.py`'s `--seed` for T-S3. The W2 campaign seed (build brief
#: C-3); NOT the scan tool's DEFAULT_SEED, which is the bucket-A/C population's.
W2_SCAN_SEED = 20260728

#: Filler paragraphs per synthetic scan source. Tuned to ~3 rendered pages at
#: soffice's default txt page geometry — the plan budgets bucket D at ~160
#: rendered pages total and D5 is its only page-bearing family.
W2_SCAN_FILLER_BLOCKS = 44
#: Filler paragraphs per D3 prose binary (docx / legacy doc). These formats
#: have no page concept in the pipeline, so length is about parse coverage.
W2_D3_FILLER_BLOCKS = 16


class W2RenderError(RuntimeError):
    """The worldspec and this renderer disagree — never render past it."""


@dataclass(frozen=True)
class W2Authored:
    """One `owner="authored"` worldspec row, joined to its single fact."""

    ws_path: str  # docs/<source_type>/<stem>.<ext> — an identifier, not a path
    stem: str
    ext: str
    source_type: str
    language: str
    fact_id: str
    entity_id: str
    entity_surface: str
    entity_ru_noun: str | None
    attribute: str
    attr_surface: str
    value_raw: str
    modality: str

    @property
    def title(self) -> str:
        return W2_TITLES[self.stem]

    @property
    def subject(self) -> str:
        """Short subject phrase for filler prose (title up to the em dash)."""
        return self.title.split(" — ")[0].strip()


# --- titles -----------------------------------------------------------------
# One per authored row. Hand-written rather than slug-derived so a worldspec
# rename fails loudly (KeyError) instead of emitting a mangled heading.
W2_TITLES: dict[str, str] = {
    # D3 — docx
    "sp-b01-selvag-lease-annex-en": (
        "Annex B to the Selvag Cold Store Lease — Cold-Store Capacity Schedule"
    ),
    "sp-b02-marnes-prilozhenie-ru": (
        "Приложение Б к договору Марнес — ведомость вместимости холодильного склада"
    ),
    "sp-b03-kt500-service-manual-en": "KT-500 Slot Planner Interface — Service Manual",
    "sp-b04-hb2-rukovodstvo-ru": (
        "HB-2. Руководство по обслуживанию шкафа планировщика — электрическая часть"
    ),
    "sp-b05-fl2-annex-en": "FL-2 Annex C — Logging and Record Retention",
    "sp-b06-he1-prilozhenie-ru": "HE-1. Приложение В — автономность и регистрация",
    # D3 — pptx
    "sp-b07-reefer-training-deck-en": "Reefer Plant Awareness — Training Deck",
    "sp-b08-obuchenie-refkonteinery-ru": "Рефрижераторные контейнеры — учебная презентация",
    "sp-b09-terminal-ops-deck-en": "Terminal Operations Review — Slot Planning",
    "sp-b10-terminal-operatsii-ru": "Операции терминала — планирование слотов",
    # D3 — xlsx
    "sp-b11-reefer-slot-register-en": "Reefer Slot Register — Corridor Capacity Sheet",
    "sp-b12-reestr-slotov-ru": "Реестр рефрижераторных слотов — ведомость по коридору",
    "sp-b13-power-draw-log-en": "Cold-Store Power Draw Log — Shift Sheet",
    "sp-b14-zhurnal-moshchnosti-ru": "Журнал потребляемой мощности — сменная ведомость",
    # D3 — eml
    "sp-b15-selvag-attachment-thread-en": (
        "Selvag Slot Planner — cold-store capacity readback (note attached)"
    ),
    "sp-b16-marnes-vlozhenie-ru": (
        "Планировщик слотов Сельвог — сверка вместимости (пояснение во вложении)"
    ),
    "sp-b17-tundra-slot-notice-en": "Tundra transit corridor — logging interval notice",
    "sp-b18-havbryn-uvedomlenie-ru": (
        "Тундровый транзитный коридор — уведомление об интервале регистрации"
    ),
    # D3 — legacy .doc
    "sp-b19-nordfrost-legacy-charter-en": "Nordfrost Reefer Slot Charter — legacy issue",
    "sp-b20-tundra-staryi-dogovor-ru": "Договор перевозки по тундровому коридору — архивная редакция",
    # D3 — code
    "sp-b21-reefer-telemetry-parser-en": "Reefer telemetry parser",
    "sp-b22-analizator-telemetrii-ru": "Анализатор телеметрии",
    # D5 — standard
    "sp-s01-fl2-scan-en": "FL-2 Reefer Integrity Standard — Records Extract",
    "sp-s02-he1-scan-en": "HE-1 Holdover Standard — Corridor Extract",
    "sp-s03-skerry-rules-scan-en": "Skerry Point Terminal Rules — Logging Section",
    "sp-s04-nordfrost-code-scan-en": "Nordfrost Carriage Code — Transit Leg Section",
    "sp-s05-fl2-skan-ru": "FL-2. Стандарт целостности рефустановки — выписка",
    "sp-s06-he1-skan-ru": "HE-1. Стандарт автономности — выписка по коридору",
    "sp-s07-skerry-pravila-skan-ru": "Правила терминала Скерри-Пойнт — раздел регистрации",
    "sp-s08-nordfrost-kodeks-skan-ru": "Кодекс перевозок Нордфрост — раздел транзитного плеча",
    # D5 — techdoc
    "sp-s09-kt500-scan-en": "KT-500 Slot Planner — Field Service Extract",
    "sp-s10-hb2-scan-en": "HB-2 Planner Cabinet — Electrical Data Sheet",
    "sp-s11-kv940-scan-en": "KV-940 Cold-Store Plant — Electrical Data Sheet",
    "sp-s12-gx40-scan-en": "GX-40 Planner Module — Autonomy Data Sheet",
    "sp-s13-kt500-skan-ru": "KT-500. Выписка из руководства по обслуживанию",
    "sp-s14-hb2-skan-ru": "HB-2. Электрические характеристики шкафа планировщика",
    "sp-s15-kv940-skan-ru": "KV-940. Электрические характеристики холодильной установки",
    "sp-s16-gx40-skan-ru": "GX-40. Характеристики автономности модуля планировщика",
    # D5 — paper
    "sp-s17-humidity-study-scan-en": "Humidity Logging in Cold Stores — Study Report",
    "sp-s18-corridor-study-scan-en": "Corridor Autonomy Study — Field Report",
    "sp-s19-excursion-study-scan-en": "Temperature Excursion Study — Field Report",
    "sp-s20-issledovanie-vlazhnosti-skan-ru": (
        "Исследование влажности в холодильных складах — отчёт"
    ),
    "sp-s21-issledovanie-koridora-skan-ru": (
        "Исследование автономности по коридору — полевой отчёт"
    ),
    "sp-s22-issledovanie-otklonenii-skan-ru": (
        "Исследование температурных отклонений — полевой отчёт"
    ),
    # D5 — contract
    "sp-s23-brimfjord-charter-scan-en": "Brimfjord Cold Charter — Holdover Schedule",
    "sp-s24-selvag-lease-scan-en": "Selvag Cold Store Lease — Capacity Schedule",
    "sp-s25-brimfjord-charter-skan-ru": "Бримфьордский холодный чартер — ведомость автономности",
    "sp-s26-selvag-arenda-skan-ru": (
        "Договор аренды холодильного склада Сельвог — ведомость вместимости"
    ),
    # D5 — textbook
    "sp-s27-cold-chain-primer-scan-en": "Cold-Chain Primer — Corridor Capacity Chapter",
    "sp-s28-terminology-reader-scan-en": "Cold-Chain Terminology Reader — Transit Chapter",
    "sp-s29-uchebnik-skan-ru": "Учебник по холодовой цепи — глава о вместимости коридора",
    "sp-s30-slovar-skan-ru": "Словарь холодовой цепи — глава о транзите",
}

# --- value-free content banks ----------------------------------------------
# Not one digit, not one unit: see the sterility note in this section's header.

_ROLES = {
    "en": (
        "the duty planner",
        "the terminal supervisor",
        "the reefer technician",
        "the cold-chain coordinator",
        "the watch officer",
        "the quality engineer",
        "the yard controller",
        "the maintenance lead",
    ),
    "ru": (
        "дежурный планировщик",
        "начальник смены",
        "техник по рефустановкам",
        "координатор холодовой цепи",
        "вахтенный офицер",
        "инженер по качеству",
        "оператор площадки",
        "руководитель по обслуживанию",
    ),
}

_PLACES = {
    "en": (
        "the quay apron",
        "the reefer yard",
        "the inland depot",
        "the cold store aisle",
        "the plug bank",
        "the transfer bay",
        "the survey office",
        "the gate lane",
    ),
    "ru": (
        "на причальной площадке",
        "в рефрижераторном дворе",
        "на внутреннем терминале",
        "в проходе холодильного склада",
        "в зоне подключения",
        "в перегрузочном пролёте",
        "в отделе освидетельствования",
        "на въездной полосе",
    ),
}

#: **De-assertionalized (D-D / OI-166, session 20).** The previous bank was
#: ordinary administrative PROSE, and the D-D census proved what the wave's G-F
#: census proved for the generator templates: the extractor reads filler
#: sentences as claims. Round 1 over the 52 facts-removed authored renderings
#: emitted **539 claims, 533 of them from these templates** (every one of the 28
#: EN forms leaked; 19 of 28 RU forms leaked) — every one a false positive by
#: construction in W2's closed world.
#:
#: The rewrite is NOMINAL and VERBLESS: flat inventory enumerations, never a
#: finite verb predicating something of an entity, a document or a role.
#: Round 2 (nominal, but written as ``NP — a, b, c``) cut the leak to 75 claims
#: and showed the residual mechanism: **the extractor reads the em dash as a
#: copula**, minting `NP = "a, b, c"`. So round 3 carries NO em-dash pair — the
#: head noun is just another list item — and drops the ``{Subject}``/``{ent}``
#: slots entirely, since a filler line naming a worldspec entity is exactly what
#: the dash construction turned into an attribute claim. ``{role}``/``{place}``
#: survive as mid-list designators (a bare-name identity claim is this wave's
#: accepted floor class; a predication about a named thing is not).
#: Register (document-administrative) and line length are kept so the artifacts
#: still exercise the parse paths and the D5 page budget.
#: The no-digit / no-unit rule from this section's header still holds absolutely.
_FILLER = {
    "en": (
        "General part, annex part, working notes, index of sections.",
        "Reading order, sections in sequence, annexes, working notes, index.",
        "Record keeping, indexing by rotation, retention with the operating file, periodic review.",
        "Scope. Terms and definitions. Records and logging. Verification. Annex material.",
        "Working copy, controlled copy, uncontrolled copy, superseded copy, archive copy.",
        "Cross-references, section order, annex order, figure order, order of the schedules.",
        "Abbreviations, symbols, shorthand forms, expansions at first use.",
        "Commentary, intent, background, worked example, practice note.",
        "Training use, briefing use, familiarisation, induction, refresher material.",
        "Duty roster, {role}, the shift deputy, the watch relief, the standing working group.",
        "Rotation file, index, entries, corrections, countersignatures, closing sheet.",
        "Ink entries, struck-through corrections, initials at each correction, no erasure.",
        "Record points, {place}, the rotation file, the annex sheets, the closing register.",
        "Amendment register, holding, issue, withdrawal, reissue, record of scope.",
        "Interpretation, written enquiry, written reply, file copy of both.",
        "Parallel issue, side-by-side reading, single index, common numbering.",
        "Photographs, plant drawings, schedules, and the folders that hold them.",
        "Audit trail, rotation file, annex sheets, working notes, closing register.",
        "Handover, signature, countersignature, time of relief, log entry reference.",
        "Index entries, cross-index entries, annex entries, entries carried forward.",
        "Copy control, issue, return, withdrawal, marking of uncontrolled copies.",
        "Commissioning, separate document, separate index, separate retention arrangement.",
        "Glossary terms, trade names, local usage, alliance forms.",
        "Reporting line, delegation, accountability, record of the file holder.",
        "Deviation notice, rotation release, close-out entry, follow-up reference.",
        "Legibility check, shift close, file close, countersignature.",
        "Omission entry, reason field, initials, time of the attempt, follow-up note.",
        "Review scope, sections, annexes, figures, schedules, working notes.",
    ),
    "ru": (
        "Общая часть, приложения, рабочие заметки, указатель разделов.",
        "Порядок чтения, разделы по порядку, приложения, рабочие заметки, указатель.",
        "Ведение записей, индексация по ротации, хранение при эксплуатационном деле, пересмотр.",
        "Область применения. Термины и определения. Записи и регистрация. Проверка. Приложения.",
        "Рабочий экземпляр, учтённый экземпляр, неучтённый экземпляр, изъятый, архивный.",
        "Перекрёстные ссылки, порядок разделов, порядок приложений, порядок рисунков и ведомостей.",
        "Сокращения, обозначения, условные знаки, раскрытия при первом употреблении.",
        "Пояснение, замысел, общие сведения, разобранный пример, практическая заметка.",
        "Учебное применение, инструктаж, ознакомление, вводное занятие, повторный курс.",
        "Расписание вахт, {role}, заместитель по смене, подменная вахта, рабочая группа.",
        "Дело ротации, опись, записи, исправления, заверяющие подписи, лист закрытия.",
        "Записи чернилами, зачёркнутые исправления, инициалы при исправлении, без стирания.",
        "Места регистрации, {place}, дело ротации, листы приложений, реестр закрытия.",
        "Реестр изменений, хранение, выдача, изъятие, переиздание, запись об области применения.",
        "Толкование, письменный запрос, письменный ответ, подшитые копии обоих.",
        "Параллельное издание, чтение рядом, единый указатель, общая нумерация.",
        "Фотографии, чертежи, ведомости и отдельные папки, в которых они хранятся.",
        "Контрольный след, дело ротации, листы приложений, рабочие заметки, реестр закрытия.",
        "Передача смены, подпись, вторая подпись, время смены, ссылка на запись журнала.",
        "Записи указателя, перекрёстные записи, записи приложений, перенесённые записи.",
        "Учёт экземпляров, выдача, возврат, изъятие, отметка о неучтённых экземплярах.",
        "Пусконаладка, отдельный документ, отдельный указатель, отдельный порядок хранения.",
        "Термины глоссария, торговые наименования, местное употребление, формы альянса.",
        "Порядок подчинённости, делегирование, ответственность, запись о держателе дела.",
        "Уведомление об отклонении, выпуск ротации, запись о закрытии, последующая ссылка.",
        "Проверка читаемости, закрытие смены, закрытие дела, вторая подпись.",
        "Запись о пропуске, поле причины, инициалы, время попытки, последующая заметка.",
        "Объём пересмотра, разделы, приложения, рисунки, ведомости, рабочие заметки.",
    ),
}

_SECTIONS: dict[tuple[str, str], tuple[str, ...]] = {
    ("standard", "en"): (
        "Scope",
        "Normative references",
        "Terms and definitions",
        "General requirements",
        "Records and logging",
        "Verification",
        "Annex A (informative)",
    ),
    ("standard", "ru"): (
        "Область применения",
        "Нормативные ссылки",
        "Термины и определения",
        "Общие требования",
        "Регистрация данных",
        "Проверка",
        "Приложение А (справочное)",
    ),
    ("techdoc", "en"): (
        "Introduction",
        "Safety notes",
        "Installation",
        "Routine service",
        "Fault finding",
        "Parts and consumables",
        "Service record",
    ),
    ("techdoc", "ru"): (
        "Введение",
        "Указания по безопасности",
        "Монтаж",
        "Регламентное обслуживание",
        "Поиск неисправностей",
        "Запасные части и расходные материалы",
        "Журнал обслуживания",
    ),
    ("paper", "en"): (
        "Abstract",
        "Method",
        "Instrumentation",
        "Results",
        "Discussion",
        "Limitations",
        "Acknowledgements",
    ),
    ("paper", "ru"): (
        "Аннотация",
        "Методика",
        "Средства измерений",
        "Результаты",
        "Обсуждение",
        "Ограничения",
        "Благодарности",
    ),
    ("textbook", "en"): (
        "Learning outcomes",
        "Background",
        "Worked example",
        "Practice notes",
        "Summary",
        "Further reading",
    ),
    ("textbook", "ru"): (
        "Цели изучения",
        "Общие сведения",
        "Разобранный пример",
        "Практические замечания",
        "Краткие выводы",
        "Дополнительная литература",
    ),
    ("contract", "en"): (
        "Parties and recitals",
        "Scope of services",
        "Operating obligations",
        "Records and audit",
        "Term and termination",
        "Notices",
    ),
    ("contract", "ru"): (
        "Стороны и преамбула",
        "Объём услуг",
        "Эксплуатационные обязанности",
        "Учёт и аудит",
        "Срок действия и расторжение",
        "Уведомления",
    ),
}

# Fact statements. The FIRST form of every pair puts `value_raw` early in the
# sentence: soffice wraps a rendered .txt line at roughly 76 columns, and a
# value that straddles a wrap would be un-groundable byte-exactly on the OCR
# path (`_normalize_typography` never runs there — CLAUDE.md). The second form
# is the natural value-late phrasing, for extractor-facing variety.
_FACT_FORMS: dict[tuple[str, str], tuple[str, str]] = {
    ("requirement", "en"): (
        "Normative requirement: {value} — the {attr} of {ent}.",
        "The {ent} shall provide a {attr} of {value}.",
    ),
    ("specification", "en"): (
        "Rated value: {value} — the {attr} of {ent}.",
        "The {attr} of the {ent} is {value}.",
    ),
    ("observation", "en"): (
        "Measured value: {value} — the {attr} of {ent}.",
        "The logged {attr} of the {ent} is {value}.",
    ),
    ("finding", "en"): (
        "Measured result: {value} — the {attr} of {ent}.",
        "This study found a {attr} of {value} for the {ent}.",
    ),
    ("requirement", "ru"): (
        "Обязательное требование: {value} — {attr} ({ent}).",
        "{Attr} {noun}: {value}.",
    ),
    ("specification", "ru"): (
        "Паспортное значение: {value} — {attr} ({ent}).",
        "{Attr} {noun}: {value}.",
    ),
    ("observation", "ru"): (
        "Измеренное значение: {value} — {attr} ({ent}).",
        "{Attr} {noun}: {value}.",
    ),
    ("finding", "ru"): (
        "Результат исследования: {value} — {attr} ({ent}).",
        "{Attr} {noun}: {value}.",
    ),
}


def load_w2_authored(spec_path: Path = W2_SPEC_PATH) -> list[W2Authored]:
    """Join every `owner="authored"` worldspec row to its single fact.

    Raises rather than guesses: a row with zero or several facts, or a missing
    title, means the worldspec moved under this renderer and the output would
    silently misdescribe the gold.
    """
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    entities = {e["id"]: e for e in spec["entities"]}
    attributes = {a["name"]: a for a in spec["attributes"]}
    facts_by_doc: dict[str, list[dict]] = {}
    for fact in spec["facts"]:
        for doc_path in fact["docs"]:
            facts_by_doc.setdefault(doc_path, []).append(fact)

    out: list[W2Authored] = []
    for doc in spec["documents"]:
        if doc.get("owner") != "authored":
            continue
        facts = facts_by_doc.get(doc["path"], [])
        if len(facts) != 1:
            raise W2RenderError(
                f"{doc['path']}: expected exactly 1 fact homed on an authored row, got {len(facts)}"
            )
        fact = facts[0]
        entity = entities[fact["entity"]]
        attribute = attributes[fact["attribute"]]
        stem, _, ext = Path(doc["path"]).name.rpartition(".")
        if stem not in W2_TITLES:
            raise W2RenderError(f"{doc['path']}: no title registered for stem {stem!r}")
        lang = doc["language"]
        surface = entity["canonical_name"]
        if lang != "en":
            surface = next(
                (a["alias"] for a in entity.get("aliases", ()) if a["language"] == lang),
                surface,
            )
        out.append(
            W2Authored(
                ws_path=doc["path"],
                stem=stem,
                ext=ext,
                source_type=doc["source_type"],
                language=lang,
                fact_id=fact["id"],
                entity_id=fact["entity"],
                entity_surface=surface,
                entity_ru_noun=entity.get("ru_noun"),
                attribute=fact["attribute"],
                attr_surface=attribute["surface"][lang],
                value_raw=fact["value_raw"],
                modality=fact["modality"],
            )
        )
    return sorted(out, key=lambda d: d.ws_path)


def w2_worldspec_version(spec_path: Path = W2_SPEC_PATH) -> str:
    return json.loads(spec_path.read_text(encoding="utf-8"))["version"]


@dataclass(frozen=True)
class W2Pin:
    """What a fragment row pins the worldspec to.

    `ref` is the hand-maintained version string — for humans, and it is NOT
    trustworthy on its own: an edit that forgets to bump it leaves every
    fragment "matching" a spec whose content has moved. `sha256` is the pin
    that actually holds: the content hash of `worldspec-w2.json` as read at
    render time. T-M1 verifies BOTH; the sha is the one that fails closed.
    """

    ref: str
    sha256: str


def w2_worldspec_pin(spec_path: Path = W2_SPEC_PATH) -> W2Pin:
    raw = spec_path.read_bytes()
    return W2Pin(
        ref=f"{spec_path.name}@{json.loads(raw.decode('utf-8'))['version']}",
        sha256=hashlib.sha256(raw).hexdigest(),
    )


def _w2_rng(doc: W2Authored, salt: str = "") -> random.Random:
    """Per-document RNG seeded from the stem — stable, and independent of which
    other documents this invocation happens to render."""
    digest = hashlib.sha256(f"{W2_SCAN_SEED}:{doc.stem}:{salt}".encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


#: What a FACTS-REMOVED rendering carries where a planted `value_raw` phrasing
#: (or a planted value cell / constant) would be. Content-free in both languages
#: and in every emitter: the D-D census measures what the FILLER emits, so the
#: redaction itself must never be extractable text.
W2_FACT_REDACTION = "[…]"


def fact_statements(doc: W2Authored, *, facts_removed: bool = False) -> list[str]:
    """The document's planted fact, in two phrasings (value-early first).

    ``facts_removed=True`` returns the redaction marker in place of both
    phrasings — the D-D (OI-166) facts-removed rendering, whose only purpose is
    to expose the filler/scaffold prose to the extractor with nothing planted
    left to legitimately read."""
    if facts_removed:
        return [W2_FACT_REDACTION, W2_FACT_REDACTION]
    forms = _FACT_FORMS[(doc.modality, doc.language)]
    attr = doc.attr_surface
    noun = doc.entity_ru_noun
    late = forms[1]
    if doc.language == "ru" and noun is None:
        late = "{Attr} ({ent}): {value}."
    return [
        forms[0].format(value=doc.value_raw, attr=attr, ent=doc.entity_surface),
        late.format(
            value=doc.value_raw,
            attr=attr,
            Attr=attr[:1].upper() + attr[1:],
            ent=doc.entity_surface,
            noun=noun or "",
        ).replace("  ", " "),
    ]


def filler_paragraphs(doc: W2Authored, count: int, *, salt: str = "") -> list[str]:
    """`count` value-free sentences, deterministic per document.

    Template order and the role/place fills are drawn from the document's own
    RNG, so no two authored documents share a paragraph sequence (they share a
    bank — the alternative is 52 hand-written prose documents)."""
    rng = _w2_rng(doc, f"filler:{salt}")
    bank = list(_FILLER[doc.language])
    rng.shuffle(bank)
    roles = _ROLES[doc.language]
    places = _PLACES[doc.language]
    out: list[str] = []
    for i in range(count):
        template = bank[i % len(bank)]
        role = rng.choice(roles)
        out.append(
            template.format(
                Subject=doc.subject,
                subject=doc.subject,
                ent=doc.entity_surface,
                role=role,
                Role=role[:1].upper() + role[1:],
                place=rng.choice(places),
            )
        )
    return out


def _sections_for(doc: W2Authored) -> tuple[str, ...]:
    return _SECTIONS.get((doc.source_type, doc.language), _SECTIONS[("techdoc", doc.language)])


def w2_blocks(
    doc: W2Authored, filler_blocks: int, *, facts_removed: bool = False
) -> list[tuple[str, str]]:
    """Document body as ``(kind, text)`` blocks: ``h1`` / ``h2`` / ``p``.

    The two fact statements are placed in different sections so a page-level
    OCR loss cannot take both, and neither lands first on its page."""
    sections = _sections_for(doc)
    filler = filler_paragraphs(doc, filler_blocks)
    facts = fact_statements(doc, facts_removed=facts_removed)
    per_section = max(1, len(filler) // len(sections))
    blocks: list[tuple[str, str]] = [("h1", doc.title)]
    fact_slots = {1: facts[0], max(2, len(sections) - 2): facts[1]}
    cursor = 0
    for index, heading in enumerate(sections):
        blocks.append(("h2", f"{index + 1}. {heading}"))
        chunk = filler[cursor : cursor + per_section]
        cursor += per_section
        if index in fact_slots and chunk:
            blocks.append(("p", chunk[0]))
            blocks.append(("p", fact_slots[index]))
            chunk = chunk[1:]
        elif index in fact_slots:
            blocks.append(("p", fact_slots[index]))
        blocks.extend(("p", text) for text in chunk)
    blocks.extend(("p", text) for text in filler[cursor:])
    return blocks


# --- format emitters --------------------------------------------------------


def _repack_ooxml(raw: bytes) -> bytes:
    """Byte-reproducible OOXML: pin the core-properties timestamps and rewrite
    every zip entry with fixed metadata (the `make_spreadsheets.py` recipe)."""
    stamp = W2_FIXED_TIMESTAMP.strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii")
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(raw)) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as dst,
    ):
        for name in sorted(src.namelist()):
            data = src.read(name)
            if name == "docProps/core.xml":
                data = _OOXML_MODIFIED_RE.sub(rb"\g<1>" + stamp + rb"\g<2>", data)
                data = _OOXML_CREATED_RE.sub(rb"\g<1>" + stamp + rb"\g<2>", data)
            info = zipfile.ZipInfo(name, date_time=W2_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            dst.writestr(info, data)
    return out.getvalue()


def _pin_core_properties(props) -> None:
    props.author = "km synthetic corpus (W2)"
    props.last_modified_by = "km synthetic corpus (W2)"
    props.created = W2_FIXED_TIMESTAMP
    props.modified = W2_FIXED_TIMESTAMP
    props.revision = 1


def w2_docx_bytes(doc: W2Authored, *, filler_blocks: int = W2_D3_FILLER_BLOCKS) -> bytes:
    import docx

    d = docx.Document()
    _pin_core_properties(d.core_properties)
    for kind, text in w2_blocks(doc, filler_blocks):
        if kind == "h1":
            d.add_heading(text, level=1)
        elif kind == "h2":
            d.add_heading(text, level=2)
        else:
            d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return _repack_ooxml(buf.getvalue())


def w2_pptx_slides(doc: W2Authored, *, facts_removed: bool = False) -> list[tuple[str, list[str]]]:
    """The deck's text as ``(slide title, body lines)`` — the single source the
    pptx emitter and the facts-removed rendering both read."""
    sections = _sections_for(doc)
    filler = filler_paragraphs(doc, len(sections) * 2, salt="pptx")
    facts = fact_statements(doc, facts_removed=facts_removed)
    slides: list[tuple[str, list[str]]] = [(doc.title, [doc.subject])]
    for index, heading in enumerate(sections):
        lines = list(filler[index * 2 : index * 2 + 2])
        if index == 1:
            lines.insert(0, facts[0])
        elif index == len(sections) - 2:
            lines.insert(0, facts[1])
        slides.append((f"{index + 1}. {heading}", lines))
    return slides


def w2_pptx_bytes(doc: W2Authored) -> bytes:
    """Title slide + one bullet slide per section. The planted fact is a bullet
    on its own slide, so `parse_pptx`'s per-slide PageText carries it whole."""
    from pptx import Presentation
    from pptx.util import Pt

    slides = w2_pptx_slides(doc)

    prs = Presentation()
    _pin_core_properties(prs.core_properties)
    title_layout = prs.slide_layouts[0]
    bullet_layout = prs.slide_layouts[1]

    title, subtitle = slides[0]
    slide = prs.slides.add_slide(title_layout)
    slide.shapes.title.text = title
    slide.placeholders[1].text = subtitle[0]

    for heading, lines in slides[1:]:
        slide = prs.slides.add_slide(bullet_layout)
        slide.shapes.title.text = heading
        body = slide.placeholders[1].text_frame
        body.text = lines[0]
        for extra in lines[1:]:
            para = body.add_paragraph()
            para.text = extra
            para.font.size = Pt(18)
    buf = io.BytesIO()
    prs.save(buf)
    return _repack_ooxml(buf.getvalue())


def w2_xlsx_rows(doc: W2Authored, *, facts_removed: bool = False) -> list[list[str]]:
    """The register sheet's cell text, header row first.

    Split out of `w2_xlsx_bytes` so the facts-removed rendering reads the SAME
    rows (and consumes the same RNG draws) the shipped workbook does — the only
    difference is the planted value cell and its remark."""
    en = doc.language == "en"
    header = (
        ["Record", "Object", "Quantity", "Value", "Shift", "Recorded by", "Remarks"]
        if en
        else ["Запись", "Объект", "Параметр", "Значение", "Смена", "Записал", "Примечания"]
    )
    blank = "—"
    rng = _w2_rng(doc, "xlsx")
    roles = _ROLES[doc.language]
    notes = filler_paragraphs(doc, 6, salt="xlsx-notes")
    tags = ("A", "B", "C", "D", "E", "F")
    rows: list[list[str]] = [header]
    fact_row_index = 3
    for index, tag in enumerate(tags):
        if index == fact_row_index:
            rows.append(
                [
                    f"{doc.stem.upper()}-{tag}",
                    doc.entity_surface,
                    doc.attr_surface,
                    W2_FACT_REDACTION if facts_removed else doc.value_raw,
                    tag,
                    rng.choice(roles),
                    fact_statements(doc, facts_removed=facts_removed)[0],
                ]
            )
        else:
            rows.append(
                [
                    f"{doc.stem.upper()}-{tag}",
                    doc.entity_surface,
                    doc.attr_surface,
                    blank,
                    tag,
                    rng.choice(roles),
                    notes[index],
                ]
            )
    return rows


def w2_xlsx_bytes(doc: W2Authored) -> bytes:
    """A register sheet whose only quantity cell is the planted `value_raw`.

    `source_type=spreadsheet` is extraction-ineligible today
    (`extract.INELIGIBLE_SOURCE_TYPES`), so this exercises the parse/table path;
    the value is written as TEXT so the raw surface form survives verbatim."""
    from openpyxl import Workbook

    rows = w2_xlsx_rows(doc)

    wb = Workbook()
    ws = wb.active
    ws.title = doc.subject[:28]
    _pin_core_properties(wb.properties)
    wb.properties.creator = "km synthetic corpus (W2)"
    wb.properties.lastModifiedBy = "km synthetic corpus (W2)"
    wb.properties.created = W2_FIXED_TIMESTAMP
    wb.properties.modified = W2_FIXED_TIMESTAMP
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c)
            cell.value = value
            cell.data_type = "s"
    buf = io.BytesIO()
    wb.save(buf)
    return _repack_ooxml(buf.getvalue())


#: Fixed epochs + MIME boundaries: an `EmailMessage` otherwise draws a random
#: boundary at serialization time, which alone would break byte-determinism.
_W2_EML_EPOCHS: dict[str, int] = {
    "sp-b15-selvag-attachment-thread-en": 1785312600,  # 2026-07-27 18:50 UTC
    "sp-b16-marnes-vlozhenie-ru": 1785316200,
    "sp-b17-tundra-slot-notice-en": 1785319800,
    "sp-b18-havbryn-uvedomlenie-ru": 1785323400,
}
#: The two threads that carry an attachment (worldspec descriptions for b15/b16).
_W2_EML_WITH_ATTACHMENT = frozenset(
    {"sp-b15-selvag-attachment-thread-en", "sp-b16-marnes-vlozhenie-ru"}
)


@dataclass(frozen=True)
class W2Eml:
    """One authored `.eml`, decomposed: headers, body, optional attachment note."""

    sender: str
    recipient: str
    subject: str
    date: str
    message_id: str
    body: str
    attachment_name: str | None
    attachment_text: str | None

    def as_text(self) -> str:
        """What the extractor ACTUALLY reads from this `.eml` in the run.

        **Headers are deliberately excluded.** `km.ingest.eml.parse_eml` puts
        `From`/`To`/`Subject`/`Date`/`Message-ID` in `documents.meta.headers` and
        builds the canonical body from `_body_markdown(msg)` — the body part alone.
        No header line ever reaches a chunk, so no header line can produce a claim
        in the run.

        An earlier D-D rendering prepended the headers, and round 5 measured 12
        claims across the 4 eml rows of which **11 sat on a header line**
        (`Subject`→ the document title, `From`/`To`→ the synthetic
        correspondents; the 12th was a filler line). Every one was an artifact of
        this function, not run exposure — and acting on them would have meant
        contorting the fixture to silence a leak the pipeline cannot have. The
        numbers stay on the record in `census-d3d5-round5.jsonl`; the rendering is
        corrected here so the certificate measures the real surface.

        The attachment IS included: EML attachment expansion makes it a child
        document, which the run extracts like any other.
        """
        parts = [self.body]
        if self.attachment_text is not None:
            parts.extend(["", f"[attachment child document: {self.attachment_name}]", ""])
            parts.append(self.attachment_text)
        return "\n".join(parts)


def w2_eml_parts(doc: W2Authored, *, facts_removed: bool = False) -> W2Eml:
    en = doc.language == "en"
    facts = fact_statements(doc, facts_removed=facts_removed)
    body_filler = filler_paragraphs(doc, 4, salt="eml")
    sender = "Dana Fjeld <d.fjeld@selvag.example>" if en else "Дана Фьельд <d.fjeld@selvag.example>"
    recipient = (
        "Ivar Molde <i.molde@brimfjord.example>" if en else "Ивар Молде <i.molde@brimfjord.example>"
    )
    greeting = "Ivar," if en else "Ивар,"
    signoff = "Dana" if en else "Дана"
    # D-D / OI-166 round-4 finding: the old attribution + question
    # ("On <date>, Ivar Molde wrote:" / "> Can you confirm the schedule line…")
    # minted a claim `(Ivar Molde, wrote, "<the question>")` on `sp-b17`. The
    # quoted-reply BLOCK is worth keeping — it is the eml parse feature this
    # fixture exists to exercise — so only its content is de-assertionalized:
    # no attributed speaker, no proposition to attribute, just a marker line and
    # a nominal inventory behind the `>` quote prefix.
    quote_lead = (
        "— quoted, earlier message in this thread —"
        if en
        else ("— цитата, предыдущее сообщение цепочки —")
    )
    quoted = (
        "> Rotation file, schedule line, closing entry."
        if en
        else "> Дело ротации, строка ведомости, запись о закрытии."
    )
    body = "\n".join(
        [
            greeting,
            "",
            body_filler[0],
            "",
            facts[0],
            "",
            body_filler[1],
            "",
            facts[1],
            "",
            body_filler[2],
            "",
            signoff,
            "",
            quote_lead,
            quoted,
            "",
        ]
    )

    attached = doc.stem in _W2_EML_WITH_ATTACHMENT
    return W2Eml(
        sender=sender,
        recipient=recipient,
        subject=doc.title,
        date=formatdate(_W2_EML_EPOCHS[doc.stem], usegmt=True),
        message_id=f"<{doc.stem}@w2.example>",
        body=body,
        attachment_name=f"{doc.stem}-note.txt" if attached else None,
        attachment_text=(
            "\n".join([doc.title, "", body_filler[3], "", facts[0], ""]) if attached else None
        ),
    )


def w2_eml_bytes(doc: W2Authored) -> bytes:
    parts = w2_eml_parts(doc)
    msg = EmailMessage()
    msg["From"] = parts.sender
    msg["To"] = parts.recipient
    msg["Subject"] = parts.subject
    msg["Date"] = parts.date
    msg["Message-ID"] = parts.message_id
    msg.set_content(parts.body)
    if parts.attachment_text is not None:
        msg.add_attachment(
            parts.attachment_text.encode("utf-8"),
            maintype="text",
            subtype="plain",
            filename=parts.attachment_name,
        )
        msg.set_boundary(f"=_km_w2_{doc.stem}_=")
    return bytes(msg)


def w2_code_text(doc: W2Authored, *, facts_removed: bool = False) -> str:
    """A small parser module. `source_type=code` is extraction-ineligible; the
    value is here so the parse/typography path has a known byte to lose."""
    en = doc.language == "en"
    facts = fact_statements(doc, facts_removed=facts_removed)
    filler = filler_paragraphs(doc, 4, salt="code")
    const = doc.attribute.upper()
    value = W2_FACT_REDACTION if facts_removed else doc.value_raw
    lines = [
        '"""' + doc.title + ".",
        "",
        filler[0],
        "",
        facts[0],
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "",
        f"#: {facts[1]}",
        f'{const} = "{value}"',
        f'OBJECT = "{doc.entity_surface}"',
        "",
        "",
        "def parse_record(line: str) -> dict[str, str]:",
        '    """' + filler[1] + '"""',
        '    key, _, value = line.partition("=")',
        "    return {key.strip(): value.strip()}",
        "",
        "",
        "def describe() -> str:",
        '    """' + filler[2] + '"""',
        f'    return f"{{OBJECT}}: {{{const}}}"',
        "",
    ]
    if not en:
        lines.insert(7, f"# {filler[3]}")
    return "\n".join(lines) + "\n"


def w2_code_bytes(doc: W2Authored) -> bytes:
    return w2_code_text(doc).encode("utf-8")


def w2_text_bytes(doc: W2Authored, *, filler_blocks: int, facts_removed: bool = False) -> bytes:
    """Plain-text rendering — the T-S3 scan source (soffice → PDF → augraphy)."""
    out: list[str] = []
    for kind, text in w2_blocks(doc, filler_blocks, facts_removed=facts_removed):
        out.append(text.upper() if kind == "h1" else text)
        out.append("")
    return ("\n".join(out)).encode("utf-8")


def _w2_soffice_doc(docx_bytes: bytes, stem: str, work_dir: Path) -> bytes:
    """Legacy Word 97 `.doc` via LibreOffice. Byte-stable for these inputs
    (measured over repeat conversions), but not contractually deterministic —
    the fragment records whatever bytes landed."""
    work_dir.mkdir(parents=True, exist_ok=True)
    src = work_dir / f"{stem}.docx"
    src.write_bytes(docx_bytes)
    produced = _soffice_convert(src, work_dir / "out", "doc")
    return produced.read_bytes()


_W2_EMITTERS = {
    "docx": lambda doc, work: w2_docx_bytes(doc),
    "pptx": lambda doc, work: w2_pptx_bytes(doc),
    "xlsx": lambda doc, work: w2_xlsx_bytes(doc),
    "eml": lambda doc, work: w2_eml_bytes(doc),
    "py": lambda doc, work: w2_code_bytes(doc),
    "doc": lambda doc, work: _w2_soffice_doc(w2_docx_bytes(doc), doc.stem, work),
}

#: The D3 extension mix the plan pins (§1.4 D3 / T-B1).
W2_D3_EXPECTED = {"docx": 6, "pptx": 4, "xlsx": 4, "eml": 4, "doc": 2, "py": 2}


def w2_d3_documents(spec_path: Path = W2_SPEC_PATH) -> list[W2Authored]:
    docs = [d for d in load_w2_authored(spec_path) if d.ext != "pdf"]
    counts: dict[str, int] = {}
    for doc in docs:
        counts[doc.ext] = counts.get(doc.ext, 0) + 1
    if counts != W2_D3_EXPECTED:
        raise W2RenderError(f"D3 extension mix {counts} != plan's {W2_D3_EXPECTED}")
    return docs


def w2_d5_documents(spec_path: Path = W2_SPEC_PATH) -> list[W2Authored]:
    docs = [d for d in load_w2_authored(spec_path) if d.ext == "pdf"]
    if len(docs) != 30:
        raise W2RenderError(f"D5 expects 30 scan rows, worldspec has {len(docs)}")
    return docs


# --- D-D / OI-166: facts-removed renderings for the sterility census ---------
#
# The 52 `owner="authored"` rows are skipped by the generator's sterility
# emitter and by the G-F gate (convention C-1), so nothing certifies that their
# FILLER prose is claim-free. Brief §D-D's mechanism: render each authored row
# with its planted `value_raw` phrasings redacted, hand the TEXT to the real
# extractor (`gf_sterility_census.py`), and rewrite any filler that emits a
# predicative claim.
#
# TEXT, not binaries, on purpose: the census extracts from text, and the D3
# formats' parse paths (docx paragraphs, pptx per-slide PageText, xlsx cells,
# eml headers+body+attachment, .py source) all reduce to the strings these
# builders plant. Every builder below is the SAME code path the shipped
# artifact uses — `facts_removed` only swaps the planted phrasings, so a
# rendering can never drift from the artifact it certifies.

#: Where `--mode w2-filler-census` writes the 52 renderings + their manifest.
W2_FILLER_CENSUS_DIR = REPO_ROOT / "eval" / "reports" / "session-20" / "gf" / "d3d5-filler"


def w2_facts_removed_text(doc: W2Authored) -> str:
    """The text a facts-removed build of `doc` would carry, per format."""
    if doc.ext in ("docx", "doc"):
        return "\n\n".join(
            text for _, text in w2_blocks(doc, W2_D3_FILLER_BLOCKS, facts_removed=True)
        )
    if doc.ext == "pptx":
        slides = w2_pptx_slides(doc, facts_removed=True)
        return "\n\n".join("\n".join([title, *lines]) for title, lines in slides)
    if doc.ext == "xlsx":
        return "\n".join("\t".join(row) for row in w2_xlsx_rows(doc, facts_removed=True))
    if doc.ext == "eml":
        return w2_eml_parts(doc, facts_removed=True).as_text()
    if doc.ext == "py":
        return w2_code_text(doc, facts_removed=True)
    if doc.ext == "pdf":  # D5 — the born-digital scan SOURCE, pre-rasterization
        return w2_text_bytes(doc, filler_blocks=W2_SCAN_FILLER_BLOCKS, facts_removed=True).decode(
            "utf-8"
        )
    raise W2RenderError(f"{doc.ws_path}: no facts-removed rendering for .{doc.ext}")


def build_w2_filler_census_inputs(
    out_dir: Path | None = None, spec_path: Path = W2_SPEC_PATH
) -> list[Path]:
    """Emit the 52 facts-removed renderings + a `gf_sterility_census.py` manifest.

    The manifest deliberately reuses the sterility-manifest shape (``templates``
    with ``doc`` / ``rendering`` / ``mode`` / ``expected_scaffold_claims``) so the
    census tool consumes it unmodified. ``mode`` is ``sterile`` for every row:
    D-D's disposition policy is REWRITE-ONLY — no authored row may be declared,
    because the carve machinery is generator-only and D5's OCR-noised run-time
    quotes would defeat quote-grounding anyway.

    ``doc`` ids are ``d3/<ext>/<stem>.txt`` and ``d5/<source_type>/<stem>.txt``:
    the census derives language from the ``-ru``/``-en`` suffix and the lane from
    the middle path segment, so the summary tables split by format/genre.
    """
    root = (out_dir or W2_FILLER_CENSUS_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    pin = w2_worldspec_pin(spec_path)
    templates: list[dict] = []
    written: list[Path] = []
    families = (("d3", w2_d3_documents(spec_path)), ("d5", w2_d5_documents(spec_path)))
    for family, docs in families:
        for doc in docs:
            if not doc.stem.endswith(("-en", "-ru")):
                raise W2RenderError(
                    f"{doc.ws_path}: stem {doc.stem!r} has no -en/-ru suffix — the census "
                    "infers chunk language from it"
                )
            if doc.stem.endswith(f"-{doc.language}") is False:
                raise W2RenderError(
                    f"{doc.ws_path}: stem suffix contradicts worldspec language {doc.language!r}"
                )
            name = f"{doc.stem}.txt"
            (root / name).write_text(w2_facts_removed_text(doc), encoding="utf-8")
            written.append(root / name)
            lane = doc.ext if family == "d3" else doc.source_type
            templates.append(
                {
                    "doc": f"{family}/{lane}/{name}",
                    "rendering": name,
                    "mode": "sterile",
                    "expected_scaffold_claims": [],
                    "worldspec_doc_path": doc.ws_path,
                    "format": doc.ext,
                    "source_type": doc.source_type,
                    "language": doc.language,
                }
            )
    manifest = root / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "suite": "d3d5-filler",
                "worldspec_version": pin.ref,
                "worldspec_sha256": pin.sha256,
                "note": (
                    "D-D / OI-166: facts-removed renderings of the 52 owner='authored' "
                    "worldspec rows (22 D3 + 30 D5 scan sources). Generated by "
                    "render_binary_fixtures.py --mode w2-filler-census; consumed by "
                    "gf_sterility_census.py --manifest."
                ),
                "templates": templates,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    written.append(manifest)
    return written


def _w2_fragment_row(doc: W2Authored, path: Path, pin: W2Pin, data: bytes | None = None) -> dict:
    """A §3.2 run-manifest row for one authored document.

    Follows the bucket-E fragment convention (`corpus-prep/documents-run/
    manifest-fragments/*.json`): a bare JSON array of rows, absolute `path`.
    The W2-only keys (`worldspec_ref`, `worldspec_sha256`, `worldspec_doc_path`,
    `fact_ids`) are the §3.2 additions; `planted_anomalies` is `[]` for every
    authored row by the build brief's FIX-2 (no anomaly pole may reference an
    authored doc).

    `pages`/`pages_measurable` are §3.2 gate 4's per-row page-budget fields.
    Every D3 format is page-less to that gate — `null` is the TRUE value, not a
    missing one — so D3 rows carry `pages: null, pages_measurable: false`;
    `build_w2_d5_fragment` overwrites both with the scan's measured counts."""
    digest = hashlib.sha256(data).hexdigest() if data is not None else sha256_path(path)
    return {
        "path": str(path),
        "sha256": digest,
        "bucket": "D",
        "source_type": doc.source_type,
        "language": doc.language,
        "format": doc.ext,
        "provenance": "synthetic",
        "stage": "run",
        "purpose": f"{doc.title} — W2 authored row {doc.ws_path}; states planted fact "
        f"{doc.fact_id} ({doc.attribute} = {doc.value_raw}) verbatim.",
        "worldspec_ref": pin.ref,
        "worldspec_sha256": pin.sha256,
        "worldspec_doc_path": doc.ws_path,
        "fact_ids": [doc.fact_id],
        "planted_anomalies": [],
        "twin_of": None,
        "differential_pair": None,
        "pair_role": None,
        "pages": None,
        "pages_measurable": False,
    }


def sha256_path(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _w2_drift_error(drifted: list[Path], what: str) -> W2RenderError:
    listing = "\n  ".join(str(p) for p in drifted)
    return W2RenderError(
        f"{what}: {len(drifted)} file(s) on disk differ from what the CURRENT worldspec "
        f"renders — the worldspec moved under artifacts a manifest fragment already "
        f"pins.\n  " + listing + "\n"
        "Nothing was written and no fragment was emitted. Re-render with --force "
        "(and re-run the whole T-B1/T-S3 chain, since the D5 scans are derived from "
        "the scan sources), or restore the worldspec."
    )


def build_w2_d3(force: bool = False, spec_path: Path = W2_SPEC_PATH) -> list[Path]:
    """T-B1 — emit D3's 22 binaries under `eval/synthetic-run/render/<type>/`
    plus the T-M1 manifest fragment.

    Without ``--force`` this does NOT trust the files on disk: every artifact is
    re-rendered in memory and compared byte-for-byte with what is there. Equal →
    the committed bytes are kept and re-hashed. Different → a loud refusal that
    writes nothing. The old skip-if-exists branch had a live failure mode: bump
    the worldspec version, re-run without --force, and the fragment would stamp
    the NEW `worldspec_ref` onto a hash of the OLD bytes — an actively wrong pin
    rather than a stale one."""
    if shutil.which("soffice") is None:
        raise RuntimeError("soffice not found on PATH — required for the legacy .doc renders")
    docs = w2_d3_documents(spec_path)
    pin = w2_worldspec_pin(spec_path)
    work_root = W2_RENDER_ROOT / "_work"
    written: list[Path] = []
    rows: list[dict] = []
    drifted: list[Path] = []
    try:
        for doc in docs:
            out = W2_RENDER_ROOT / doc.source_type / f"{doc.stem}.{doc.ext}"
            out.parent.mkdir(parents=True, exist_ok=True)
            data = _W2_EMITTERS[doc.ext](doc, work_root / doc.stem)
            if out.exists() and not force:
                if out.read_bytes() != data:
                    drifted.append(out)
                    continue
            else:
                out.write_bytes(data)
            rows.append(_w2_fragment_row(doc, out, pin, data))
            written.append(out)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
    if drifted:
        raise _w2_drift_error(drifted, "T-B1 (D3 binaries)")
    W2_FRAGMENT_DIR.mkdir(parents=True, exist_ok=True)
    (W2_FRAGMENT_DIR / "D3.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    written.append(W2_FRAGMENT_DIR / "D3.json")
    return written


def build_w2_scan_sources(force: bool = False, spec_path: Path = W2_SPEC_PATH) -> list[Path]:
    """T-S3 step 1 — the 30 born-digital `.txt` sources `render_scan_sim.py`
    rasterizes. NOT corpus rows: bucket D is 150 documents, of which D5 is the
    30 *scans*; the sources stay build inputs.

    Same no-force contract as `build_w2_d3`, and it matters more here: the scan
    tree is archive-frozen (the severe augraphy tier does not reproduce), so a
    silently-changed source would leave 30 rendered PDFs describing prose that no
    longer exists."""
    written: list[Path] = []
    drifted: list[Path] = []
    for doc in w2_d5_documents(spec_path):
        out = W2_SCAN_SOURCE_ROOT / doc.source_type / f"{doc.stem}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        data = w2_text_bytes(doc, filler_blocks=W2_SCAN_FILLER_BLOCKS)
        if out.exists() and not force:
            if out.read_bytes() != data:
                drifted.append(out)
                continue
        else:
            out.write_bytes(data)
        written.append(out)
    if drifted:
        raise _w2_drift_error(drifted, "T-S3 (scan sources)")
    return written


def build_w2_d5_fragment(scan_manifest: Path | None = None, spec_path: Path = W2_SPEC_PATH) -> Path:
    """T-S3 step 3 — the D5 manifest fragment, joined to `scan-manifest.json`
    by `output_filename` and re-verified against the bytes on disk.

    Fails closed on a worldspec move: the scan sources are regenerated in memory
    and their sha256 compared with the `scan_of_sha256` `render_scan_sim` recorded.
    A mismatch means the rendered PDFs no longer depict the current worldspec, and
    since the scan tree is archive-frozen that must never be papered over with a
    fresh pin."""
    manifest_path = scan_manifest or (W2_RENDER_ROOT / "scan-manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = {e["output_filename"]: e for e in manifest["documents"]}
    pin = w2_worldspec_pin(spec_path)
    rows: list[dict] = []
    stale_sources: list[Path] = []
    for doc in w2_d5_documents(spec_path):
        name = f"{doc.stem}.pdf"
        entry = entries.get(name)
        if entry is None:
            raise W2RenderError(f"{manifest_path}: no scan-manifest entry for {name}")
        out = W2_RENDER_ROOT / doc.source_type / name
        if not out.exists():
            raise W2RenderError(f"rendered scan missing: {out}")
        expected_source = hashlib.sha256(
            w2_text_bytes(doc, filler_blocks=W2_SCAN_FILLER_BLOCKS)
        ).hexdigest()
        if expected_source != entry["scan_of_sha256"]:
            stale_sources.append(W2_SCAN_SOURCE_ROOT / doc.source_type / f"{doc.stem}.txt")
            continue
        row = _w2_fragment_row(doc, out, pin)
        if row["sha256"] != entry["output_sha256"]:
            raise W2RenderError(
                f"{name}: on-disk sha256 {row['sha256']} != scan-manifest {entry['output_sha256']}"
            )
        # Rubric §7 / §3.2: a scan's `source_type` is the genre of the ORIGINAL
        # (already set), and `language` is **null pre-OCR** — the shipped
        # bucket-A scan rows in `eval/real/corpus/manifest.json` are null too,
        # and this fragment must not diverge from them. The construction truth
        # is not thrown away: it moves to `language_declared`, which is worldspec
        # ground truth, NOT a filename inference (OI-43). T-G1/T-S4 score
        # against it; T-M2's census still measures the real thing after OCR.
        row["language_declared"] = row["language"]
        row["language"] = None
        row["scan_of"] = None
        row["scanned_pages"] = entry["pages_emitted"]
        row["scan_params"] = {
            "tool": "eval/tools/render_scan_sim.py",
            "seed": entry["seed"],
            "degradation_tier": entry["degradation_tier"],
            "dpi": entry["dpi"],
            "native_page_count": entry["native_page_count"],
            "pages_emitted": entry["pages_emitted"],
            "capped": entry["capped"],
            "source_sha256": entry["scan_of_sha256"],
            "source_basename": entry["source_basename"],
        }
        row["pages"] = entry["pages_emitted"]
        row["pages_measurable"] = True
        row["purpose"] = (
            f"{doc.title} — W2 authored row {doc.ws_path}; D5 synthetic scan "
            f"({entry['degradation_tier']} tier, {entry['dpi']} dpi). Transcript is exact "
            f"by construction (T1 OCR gold). States planted fact {doc.fact_id} "
            f"({doc.attribute} = {doc.value_raw})."
        )
        rows.append(row)
    if stale_sources:
        raise _w2_drift_error(stale_sources, "T-S3 (D5 fragment; rendered scans are stale)")
    W2_FRAGMENT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = W2_FRAGMENT_DIR / "D5.json"
    out_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--mode",
        choices=("e2e", "w2-d3", "w2-scan-sources", "w2-d5-fragment", "w2-filler-census"),
        default="e2e",
        help=(
            "e2e (default): the Wave-3a E2E fixtures. "
            "w2-d3: T-B1's 22 bucket-D binaries + fragment. "
            "w2-scan-sources: T-S3's 30 scan source texts. "
            "w2-d5-fragment: T-S3's fragment, from render_scan_sim's manifest. "
            "w2-filler-census: D-D/OI-166 facts-removed renderings of all 52 "
            "authored rows + a gf_sterility_census manifest (no artifacts written)"
        ),
    )
    ap.add_argument("--force", action="store_true", help="rebuild even if outputs exist")
    ap.add_argument(
        "--scan-manifest",
        type=Path,
        default=None,
        help="w2-d5-fragment: render_scan_sim manifest (default: render/scan-manifest.json)",
    )
    ap.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help=f"w2-filler-census: output dir (default: {W2_FILLER_CENSUS_DIR})",
    )
    args = ap.parse_args(argv)

    if args.mode == "e2e":
        outputs = build_all(force=args.force)
    elif args.mode == "w2-d3":
        outputs = build_w2_d3(force=args.force)
    elif args.mode == "w2-scan-sources":
        outputs = build_w2_scan_sources(force=args.force)
    elif args.mode == "w2-filler-census":
        outputs = build_w2_filler_census_inputs(args.out_dir)
    else:
        outputs = [build_w2_d5_fragment(args.scan_manifest)]
    for p in outputs:
        print(p.relative_to(REPO_ROOT) if p.is_relative_to(REPO_ROOT) else p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
