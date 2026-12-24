"""T4 synthetic structured-content corpus generator (E5 / session 59, plan §1).

Deterministic, seeded builder for `eval/synthetic-t4/`:

    corpus/                 the rendered documents (the ingestible artifacts)
    gold/facts.jsonl        planted facts — emitted from the SAME ground truth,
                            in the SAME pass, never hand-edited
    gold/questions.jsonl    task-suite-shaped questions (NOT scored this session)
    generator-manifest.json per-file sha256 + source_type rationale + the
                            verification evidence this run measured

Governed by `docs/plans/evolution-2/t4-build-leg-plan.md` §1 and its BINDING §7
deltas 1, 5 and 10, and by the §7 gold schema.

Item classes (plan §1 C1–C8), one per named ingestion gap:

    C1  long table forcing >= 3 row-group chunks   (OI-253.1)  DOCX/HTML/XLSX
    C2  merged cells / multi-row header stacks     (OI-253.2)  DOCX/HTML/PDF
    C3  header-above-table scope discriminator     (OI-253.3)  DOCX/HTML, RU+EN
    C4  load-bearing embedded images               (OI-252)    DOCX/PPTX
    C5  vector diagram (edges are strokes only)    (OI-252)    PDF
    C6  charts, raster + vector                    (OI-255)    DOCX/PDF, XLSX->PDF
    C7  two-column layout                          (OI-256)    PDF
    C8  non-unique cell values                     (OI-205)    DOCX/HTML

Self-checks (fail LOUD, never fudge):

*   every `text`/`table`/`scope`/`layout`-channel fact's quote is located in the
    canonical text produced by the PRODUCTION parsers
    (`km.ingest.parse` -> `normalize_pagetext` -> `build_canonical`) and must be
    the UNIQUE canon line carrying the fact's locator strings;
*   every `image`/`vector`/`chart`-channel fact's `value_raw` must be ABSENT from
    that canonical text (the probe really is expected-lost, not accidentally
    textual);
*   C1's tables are auto-grown until the production chunker
    (`km.ingest.chunk.chunk_document`) emits >= 3 adjacent `table` row-group
    chunks, and every C1 scored fact must land in a group >= 2.

Determinism (delta 5): OOXML containers are repacked with pinned zip metadata
and core properties (`render_binary_fixtures._repack_ooxml`); PyMuPDF PDFs have
their metadata blanked and their trailer `/ID` pinned; HTML and PIL PNGs are
byte-stable by construction. `soffice`-derived artifacts are NOT byte-pinned:
they are committed and their sha256 recorded in the generator manifest;
regeneration compares those shas only when `soffice` is present, and warns
otherwise.

Usage::

    python eval/tools/generate_t4_corpus.py                  # write the tree
    python eval/tools/generate_t4_corpus.py --out /tmp/x     # regenerate elsewhere
    python eval/tools/generate_t4_corpus.py --check          # verify only, no write
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT / "src", REPO_ROOT / "eval" / "tools"):
    if str(_p) not in sys.path:  # allow `python eval/tools/...` without install
        sys.path.insert(0, str(_p))

from render_binary_fixtures import _pin_core_properties, _repack_ooxml  # noqa: E402

from km.common import soffice  # noqa: E402
from km.common.config import get_tokenizer, load_config  # noqa: E402
from km.common.tablegroups import RowGroupInput, plan_row_groups  # noqa: E402
from km.ingest.chunk import chunk_document  # noqa: E402
from km.ingest.normalize import build_canonical  # noqa: E402
from km.ingest.pagetext import normalize_pagetext  # noqa: E402
from km.ingest.parse import (  # noqa: E402
    DocInfo,
    parse_docx,
    parse_html,
    parse_pdf,
    parse_pptx,
    parse_xlsx,
)

T4_ROOT = REPO_ROOT / "eval" / "synthetic-t4"
CORPUS_DIRNAME = "corpus"
GOLD_DIRNAME = "gold"
GEN_MANIFEST_NAME = "generator-manifest.json"

#: The one seed. Everything derived is a pure function of it plus the tables below.
SEED = 20260830

#: Pinned OOXML core-property timestamp (the W2 recipe's shape, this leg's date).
T4_FIXED_TIMESTAMP = datetime(2026, 8, 30, 0, 0, 0)

#: Pinned PDF trailer /ID. MuPDF draws a random document ID on every save; without
#: pinning it, two identical PyMuPDF builds differ in exactly those 32 bytes.
_PDF_ID = "54344B4D53594E5448455449433230323630383330".ljust(64, "0")[:64]
#: MuPDF writes each /ID element as EITHER a hex string `<..>` OR a literal
#: string `(..)`, depending on the random bytes it drew — so a hex-only pattern
#: matches on some runs and not others, which is itself a determinism bug. Both
#: forms are matched here.
_PDF_ID_ELEM = rb"(?:<[0-9A-Fa-f]*>|\((?:\\.|[^()\\])*\))"
_PDF_ID_RE = re.compile(rb"/ID\s*\[\s*" + _PDF_ID_ELEM + rb"\s*" + _PDF_ID_ELEM + rb"\s*\]")

#: A Cyrillic-capable TTF; PIL's built-in bitmap font is ASCII-only and unscalable.
FONT_PATH = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
FONT_BOLD_PATH = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")

VALID_SOURCE_TYPES = {
    "contract",
    "standard",
    "techdoc",
    "textbook",
    "paper",
    "email",
    "chat",
    "code",
    "spreadsheet",
    "html",
    "other",
}

CHANNELS = ("table", "scope", "image", "vector", "chart", "layout", "text")

#: Channels whose facts must be locatable verbatim in the parsed canonical text.
TEXTUAL_CHANNELS = frozenset({"table", "scope", "layout", "text"})
#: Channels whose `value_raw` must be ABSENT from the parsed canonical text.
LOST_CHANNELS = frozenset({"image", "vector", "chart"})


class T4BuildError(RuntimeError):
    """The rendered corpus and the ground truth disagree — never ship past it."""


# ---------------------------------------------------------------------------
# ground truth
# ---------------------------------------------------------------------------


@dataclass
class Fact:
    """One planted fact. Serialized to `gold/facts.jsonl` per plan §7's schema.

    `locator` is build-time only: the strings that together identify the ONE
    canonical-text line carrying this fact. `quote` is filled from that line by
    the verification pass, so a shipped quote is always verbatim by construction.
    """

    fact_id: str
    doc: str
    channel: str
    expected_recoverable_today: bool
    language: str
    entity_aliases: list[str]
    attribute: str
    value_type: str
    value_raw: str
    value_norm: Any
    unit: str | None
    modality: str
    polarity: str = "affirms"
    scope: dict | None = None
    tolerance: dict | None = None
    reason: str | None = None
    row_group: int | None = None
    # additive, NOT in the plan's §7 field list — see MODULE deviation note D-2
    source_type: str = ""
    quote: str | None = None
    locator: tuple[str, ...] = ()
    #: layout-channel only (build-time): the planted sentence and the sentence
    #: immediately above it in the SAME column that carries its scope.
    sentence: str = ""
    governing_sentence: str = ""
    question: str = ""
    answer: str = ""

    def to_gold(self) -> dict:
        return {
            "fact_id": self.fact_id,
            "doc": self.doc,
            "channel": self.channel,
            "expected_recoverable_today": self.expected_recoverable_today,
            "reason": self.reason,
            "row_group": self.row_group,
            "language": self.language,
            "entity_aliases": list(self.entity_aliases),
            "attribute": self.attribute,
            "value_raw": self.value_raw,
            "value_norm": self.value_norm,
            "unit": self.unit,
            "tolerance": self.tolerance,
            "modality": self.modality,
            "polarity": self.polarity,
            "scope": self.scope,
            "quote": self.quote,
            # additive (deviation D-2): FactView needs both and §7's list omits them.
            "value_type": self.value_type,
            "source_type": self.source_type,
        }


@dataclass
class Doc:
    """One rendered corpus document."""

    filename: str
    item_class: str
    fmt: str
    language: str
    source_type: str
    source_type_rationale: str
    data: bytes
    facts: list[Fact] = field(default_factory=list)
    notes: dict = field(default_factory=dict)
    #: soffice-derived artifacts are excluded from the byte-pin (delta 5).
    soffice_derived: bool = False
    #: Filled by the verification pass: the group-1 header line of every table run
    #: this document produces, byte-exact. Consumed by the T4 scorer's delta-4
    #: injection-collision measurement — see `injected_header_lines`.
    injected_header_lines: list[str] = field(default_factory=list)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def _fid_stem(doc_name: str) -> str:
    """fact_id stem: the filename with its dot flattened, so `x.docx` and `x.html`
    (the same content in two formats) can never collide on a fact_id."""
    return doc_name.replace(".", "-")


def qty(mag: float, unit: str, si: float | None = None) -> dict:
    """`value_norm` payload in the shape `score_run_gold._magnitudes` reads."""
    return {"mag": float(mag), "unit": unit, "si": float(si if si is not None else mag)}


# ---------------------------------------------------------------------------
# world (fictional; deliberately disjoint from corpus A and the W2 world)
# ---------------------------------------------------------------------------

EN_UNITS = [
    ("AF-220", "Vantor AF-220 filter unit", ["Vantor AF-220 filter unit", "AF-220"]),
    ("AF-360", "Vantor AF-360 filter unit", ["Vantor AF-360 filter unit", "AF-360"]),
    ("AHU-14", "Kelbrun AHU-14 air handler", ["Kelbrun AHU-14 air handler", "AHU-14"]),
    ("FB-3", "Merrow FB-3 fan box", ["Merrow FB-3 fan box", "FB-3"]),
    ("DH-9", "Strandell DH-9 dehumidifier", ["Strandell DH-9 dehumidifier", "DH-9"]),
]

RU_UNITS = [
    ("ВФУ-220", "фильтровальный блок ВФУ-220", ["фильтровальный блок ВФУ-220", "ВФУ-220"]),
    ("ВФУ-360", "фильтровальный блок ВФУ-360", ["фильтровальный блок ВФУ-360", "ВФУ-360"]),
    ("КПВ-14", "приточная установка КПВ-14", ["приточная установка КПВ-14", "КПВ-14"]),
    ("МБ-3", "вентиляторный блок МБ-3", ["вентиляторный блок МБ-3", "МБ-3"]),
    ("ОС-9", "осушитель ОС-9", ["осушитель ОС-9", "ОС-9"]),
]

ATTR = {
    ("airflow", "en"): "rated airflow",
    ("airflow", "ru"): "номинальный расход воздуха",
    ("dp", "en"): "differential pressure",
    ("dp", "ru"): "перепад давления",
    ("interval", "en"): "service interval",
    ("interval", "ru"): "интервал обслуживания",
    ("efficiency", "en"): "filter efficiency",
    ("efficiency", "ru"): "эффективность фильтрации",
    ("power", "en"): "sound power level",
    ("power", "ru"): "уровень звуковой мощности",
}

UNIT_LABEL = {
    ("airflow", "en"): "m³/h",
    ("airflow", "ru"): "м³/ч",
    ("dp", "en"): "Pa",
    ("dp", "ru"): "Па",
    ("interval", "en"): "h",
    ("interval", "ru"): "ч",
    ("efficiency", "en"): "%",
    ("efficiency", "ru"): "%",
    ("power", "en"): "dB",
    ("power", "ru"): "дБ",
}

#: SI factors for the `si` leg of `value_norm` (m³/h -> m³/s, h -> s).
_SI_FACTOR = {
    "airflow": 1.0 / 3600.0,
    "dp": 1.0,
    "interval": 3600.0,
    "efficiency": 1.0,
    "power": 1.0,
}

#: Value-free note text for filler rows — no digit, no unit (the W2 sterility
#: discipline: a claim minted off a filler row is a false positive by construction).
NOTE_BANK = {
    "en": (
        "logged on the shift sheet",
        "entry carried forward",
        "checked against the rotation file",
        "countersigned at handover",
        "annex reference on file",
        "recorded in the maintenance index",
        "cross-referenced to the commissioning folder",
        "listed in the amendment register",
    ),
    "ru": (
        "внесено в сменную ведомость",
        "запись перенесена",
        "сверено с делом ротации",
        "заверено при передаче смены",
        "ссылка на приложение в деле",
        "учтено в указателе обслуживания",
        "перекрёстная ссылка на пусконаладочную папку",
        "внесено в реестр изменений",
    ),
}

ZONE_BANK = {
    "en": ("zone C", "zone D", "zone E", "zone F"),
    "ru": ("зона В", "зона Г", "зона Д", "зона Е"),
}

PARAM_FILLER = {
    "en": (
        "casing inspection",
        "gasket inspection",
        "housing seal check",
        "duct connection check",
        "damper linkage check",
        "drain trap inspection",
    ),
    "ru": (
        "осмотр корпуса",
        "осмотр уплотнений",
        "проверка герметичности кожуха",
        "проверка присоединения воздуховода",
        "проверка привода заслонки",
        "осмотр гидрозатвора",
    ),
}


def _pick(bank: tuple[str, ...], i: int) -> str:
    """Deterministic pick — index arithmetic, never an RNG draw (regeneration
    must not depend on how many draws an earlier document happened to consume)."""
    return bank[(i * 7 + SEED) % len(bank)]


# ---------------------------------------------------------------------------
# emitters
# ---------------------------------------------------------------------------


#: Value-free prose (no digit, no unit) used to keep a figure-bearing PDF page
#: ABOVE the native-text probe floor. `parse_pdf` routes a page with fewer than
#: `gates_ingest.coverage_page_fraction * chars_per_page_norm` characters (375 on
#: the live profile) to OCR; a page routed to OCR would measure the OCR gap, not
#: the image/vector/chart gap these classes exist to measure. Measured, not assumed:
#: the generator asserts every such PDF parses NATIVELY (`_assert_native_pdf`).
PDF_FILLER_EN = (
    "This sheet is issued as part of the commissioning file and is held with the "
    "operating documents for the plant room. It is a controlled copy: the issue, "
    "withdrawal and reissue of every copy are entered in the amendment register, and "
    "an uncontrolled copy is marked as such on its face. Corrections are made in ink, "
    "struck through and initialled; nothing on the sheet is erased. The sheet is read "
    "together with the annex material and the working notes, in the order given by the "
    "index, and the entry is countersigned at handover and carried forward to the "
    "rotation file at the close of the shift."
)


def _pin_pdf_bytes(doc: fitz.Document, *, title: str) -> bytes:
    doc.del_xml_metadata()  # LibreOffice/MuPDF XMP carries a creation timestamp
    doc.set_metadata(
        {
            "producer": "km synthetic corpus (T4)",
            "format": "PDF 1.7",
            "encryption": None,
            "author": "km synthetic corpus (T4)",
            "modDate": "",
            "keywords": "",
            "title": title,
            "creationDate": "",
            "creator": "km synthetic corpus (T4)",
            "subject": "",
            "trapped": "",
        }
    )
    raw = doc.tobytes(garbage=4, deflate=True)
    replacement = b"/ID[<" + _PDF_ID[:32].encode() + b"><" + _PDF_ID[32:].encode() + b">]"
    matches = list(_PDF_ID_RE.finditer(raw))
    if not matches:
        raise T4BuildError("no /ID array found in the PyMuPDF output — cannot pin the PDF")
    # The trailer /ID is the LAST one; the xref offsets it follows are unaffected
    # by a length change here (startxref points at the xref table, which precedes it).
    last = matches[-1]
    return raw[: last.start()] + replacement + raw[last.end() :]


def _docx_bytes(build) -> bytes:
    import docx

    d = docx.Document()
    _pin_core_properties(d.core_properties)
    build(d)
    buf = io.BytesIO()
    d.save(buf)
    return _repack_ooxml(buf.getvalue())


def _add_table(d, rows: list[list[str]]) -> None:
    table = d.add_table(rows=len(rows), cols=len(rows[0]))
    table.style = "Table Grid"
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            table.cell(r, c).text = value


def _html_page(title: str, language: str, body: str) -> bytes:
    return (
        "<!doctype html>\n"
        f'<html lang="{language}">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{title}</title>\n</head>\n<body>\n"
        f"<h1>{title}</h1>\n{body}\n</body>\n</html>\n"
    ).encode()


def _html_table(rows: list[list[str]]) -> str:
    out = ["<table>", "<thead>", "<tr>" + "".join(f"<th>{c}</th>" for c in rows[0]) + "</tr>"]
    out += ["</thead>", "<tbody>"]
    out += ["<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows[1:]]
    out += ["</tbody>", "</table>"]
    return "\n".join(out)


def _font(size: int, bold: bool = False):
    from PIL import ImageFont

    path = FONT_BOLD_PATH if bold else FONT_PATH
    if not path.is_file():
        raise T4BuildError(f"required font missing: {path} (install fonts-dejavu-core)")
    return ImageFont.truetype(str(path), size)


def _png_bytes(im) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=False)  # PIL writes no tIME chunk
    return buf.getvalue()


def _repin_soffice_pdf(path: Path, *, title: str) -> bytes:
    """Re-emit a soffice-produced PDF through PyMuPDF with pinned metadata.

    Measured (session 59): LibreOffice's own output carries a creation timestamp
    in both the Info dict and the XMP packet, so raw soffice bytes are NOT
    reproducible. Re-saving through `_pin_pdf_bytes` (which drops the XMP packet,
    blanks the Info dict and pins the trailer /ID) makes the artifact
    byte-identical across runs — verified for both soffice artifacts in this
    corpus. Delta 5 permits shipping soffice output unpinned; pinning it is
    strictly stronger, and the provenance is still recorded per file.
    """
    with fitz.open(str(path)) as pdf:
        return _pin_pdf_bytes(pdf, title=title)


def _wrap(text: str, width: int) -> list[str]:
    """Deterministic greedy word wrap (no `textwrap` locale surprises)."""
    words = text.split()
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        if cur and sum(len(x) + 1 for x in cur) + len(w) > width:
            lines.append(" ".join(cur))
            cur = []
        cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return lines


def _soffice_convert(src: Path, out_dir: Path, target: str) -> Path:
    # Through the one launcher (km.common.soffice, OI-915): inside an empty network namespace, on a profile
    # directory the launcher makes for this conversion and removes.
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = soffice.run_convert(src, target, out_dir, timeout_s=300)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, "soffice", proc.stdout, proc.stderr)
    produced = out_dir / (src.stem + f".{target}")
    if not produced.exists():
        raise T4BuildError(f"soffice produced no output for {src} -> {target}")
    return produced


# ---------------------------------------------------------------------------
# C1 — long table forcing >= 3 row-group chunks
# ---------------------------------------------------------------------------

#: Fractions of the data-row block at which C1 plants its scored facts. All are
#: past the halfway mark, so a >= 3-group split puts every one in a group >= 2.
C1_FACT_FRACTIONS = (0.45, 0.62, 0.80, 0.93)
#: Starting data-row count; auto-grown (never shrunk) until the production
#: chunker yields >= 3 row groups. The settled value is recorded in the manifest.
C1_START_ROWS = 96
C1_ROW_STEP = 24
C1_MAX_ROWS = 400

C1_FACT_SPECS = (
    ("airflow", 0, 3450.0),
    ("dp", 1, 285.0),
    ("interval", 2, 4500.0),
    ("efficiency", 3, 99.95),
)


def _c1_headers(language: str) -> list[str]:
    if language == "en":
        return ["Record", "Unit", "Parameter", "Value", "Zone", "Notes"]
    return ["Запись", "Оборудование", "Параметр", "Значение", "Зона", "Примечания"]


def _c1_rows(language: str, n_rows: int) -> tuple[list[list[str]], list[tuple[int, dict]]]:
    """The register rows plus `(row_index, fact_spec)` for the planted rows."""
    units = EN_UNITS if language == "en" else RU_UNITS
    rows: list[list[str]] = [_c1_headers(language)]
    planted: list[tuple[int, dict]] = []
    fact_rows = {
        int(round(frac * (n_rows - 1))): spec
        for frac, spec in zip(C1_FACT_FRACTIONS, C1_FACT_SPECS, strict=True)
    }
    if len(fact_rows) != len(C1_FACT_SPECS):
        raise T4BuildError("C1 fact fractions collided on the same row index")
    for i in range(n_rows):
        record = f"AR-{SEED % 1000:03d}-{i + 1:03d}"
        spec = fact_rows.get(i)
        if spec is not None:
            key, unit_ix, mag = spec
            code, canonical, aliases = units[unit_ix]
            label = UNIT_LABEL[(key, language)]
            value_raw = f"{mag:g} {label}"
            rows.append(
                [
                    record,
                    canonical,
                    ATTR[(key, language)],
                    value_raw,
                    _pick(ZONE_BANK[language], i),
                    _pick(NOTE_BANK[language], i),
                ]
            )
            planted.append(
                (
                    i,
                    {
                        "record": record,
                        "key": key,
                        "code": code,
                        "canonical": canonical,
                        "aliases": aliases,
                        "value_raw": value_raw,
                        "mag": mag,
                        "unit": label,
                    },
                )
            )
        else:
            code, canonical, _ = units[i % len(units)]
            rows.append(
                [
                    record,
                    canonical,
                    _pick(PARAM_FILLER[language], i),
                    "—",
                    _pick(ZONE_BANK[language], i),
                    _pick(NOTE_BANK[language], i),
                ]
            )
    return rows, planted


def _c1_title(language: str) -> str:
    return (
        "Cleanroom air-handling register — filter and unit schedule"
        if language == "en"
        else "Реестр систем воздухоподготовки чистых помещений — ведомость блоков"
    )


def _c1_facts(
    doc_name: str, language: str, source_type: str, planted, *, eligible: bool
) -> list[Fact]:
    facts: list[Fact] = []
    for order, (_, spec) in enumerate(planted, start=1):
        key = spec["key"]
        facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc_name)}-f{order:02d}",
                doc=doc_name,
                channel="table",
                expected_recoverable_today=eligible,
                reason=None if eligible else "extraction-ineligible",
                language=language,
                entity_aliases=list(spec["aliases"]),
                attribute=ATTR[(key, language)],
                value_type="quantity",
                value_raw=spec["value_raw"],
                value_norm=qty(spec["mag"], spec["unit"], spec["mag"] * _SI_FACTOR[key]),
                unit=spec["unit"],
                modality="specification",
                scope={},
                tolerance={"rel": 0.01},
                source_type=source_type,
                locator=(spec["record"], spec["value_raw"]),
                question=_question_for(language, spec["canonical"], ATTR[(key, language)]),
                answer=_answer_for(
                    language, spec["canonical"], ATTR[(key, language)], spec["value_raw"]
                ),
            )
        )
    return facts


def build_c1(language: str, n_rows: int) -> list[Doc]:
    rows, planted = _c1_rows(language, n_rows)
    title = _c1_title(language)
    lead = (
        "The schedule below lists every air-handling record for the audit period."
        if language == "en"
        else "В ведомости ниже перечислены все записи по воздухоподготовке за период проверки."
    )
    stem = "c1-register-en" if language == "en" else "c1-reestr-ru"

    def build_docx(d):
        d.add_heading(title, level=1)
        d.add_paragraph(lead)
        _add_table(d, rows)

    docs = [
        Doc(
            filename=f"{stem}.docx",
            item_class="C1",
            fmt="docx",
            language=language,
            source_type="techdoc",
            source_type_rationale=(
                "equipment register issued as maintenance documentation; DOCX prose+table"
            ),
            data=_docx_bytes(build_docx),
        ),
        Doc(
            filename=f"{stem}.html",
            item_class="C1",
            fmt="html",
            language=language,
            source_type="html",
            source_type_rationale="web-published register page; `html` is the format's own enum",
            data=_html_page(title, language, f"<p>{lead}</p>\n" + _html_table(rows)),
        ),
    ]
    for d in docs:
        d.facts = _c1_facts(d.filename, language, d.source_type, planted, eligible=True)
        d.notes["data_rows"] = n_rows
    if language == "en":
        xlsx = Doc(
            filename=f"{stem}.xlsx",
            item_class="C1",
            fmt="xlsx",
            language=language,
            source_type="spreadsheet",
            source_type_rationale=(
                "a workbook IS a spreadsheet; per BINDING delta 1 `spreadsheet` is in "
                "km.claims.extract.INELIGIBLE_SOURCE_TYPES, so this doc ships for the "
                "chunk/embed census only and its facts are expected-lost"
            ),
            data=_xlsx_bytes(title, rows),
        )
        xlsx.facts = _c1_facts(xlsx.filename, language, xlsx.source_type, planted, eligible=False)
        xlsx.notes["data_rows"] = n_rows
        docs.append(xlsx)
    return docs


def _xlsx_bytes(title: str, rows: list[list[str]]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Register"
    _pin_core_properties(wb.properties)
    wb.properties.creator = "km synthetic corpus (T4)"
    wb.properties.lastModifiedBy = "km synthetic corpus (T4)"
    wb.properties.created = T4_FIXED_TIMESTAMP
    wb.properties.modified = T4_FIXED_TIMESTAMP
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c)
            cell.value = value
            cell.data_type = "s"
    buf = io.BytesIO()
    wb.save(buf)
    return _repack_ooxml(buf.getvalue())


# ---------------------------------------------------------------------------
# C2 — merged cells / multi-row header stacks
# ---------------------------------------------------------------------------

#: unit index -> {(parameter, leg): magnitude}. Every unit carries all four
#: cells, so the ONLY thing distinguishing the two airflow columns is the leg
#: named in the merged top header cell above them.
C2_SPECS: dict[int, dict[tuple[str, str], float]] = {
    2: {
        ("airflow", "supply"): 8200.0,
        ("dp", "supply"): 410.0,
        ("airflow", "return"): 7600.0,
        ("dp", "return"): 380.0,
    },
    3: {
        ("airflow", "supply"): 2650.0,
        ("dp", "supply"): 175.0,
        ("airflow", "return"): 2410.0,
        ("dp", "return"): 160.0,
    },
}


def _c2_rows(language: str) -> tuple[list[list[str]], list[dict]]:
    """A stacked two-row header: the leg (supply/return) lives ONLY in the top
    header row, the measured parameter only in the second."""
    en = language == "en"
    units = EN_UNITS if en else RU_UNITS
    leg = {
        "supply": "Supply air" if en else "Приточный воздух",
        "return": "Return air" if en else "Вытяжной воздух",
    }
    top = [
        "Unit" if en else "Оборудование",
        leg["supply"],
        leg["supply"],
        leg["return"],
        leg["return"],
    ]
    second = [
        "",
        ATTR[("airflow", language)],
        ATTR[("dp", language)],
        ATTR[("airflow", language)],
        ATTR[("dp", language)],
    ]
    by_unit = C2_SPECS
    rows = [top, second]
    planted: list[dict] = []
    for unit_ix in sorted(by_unit):
        code, canonical, aliases = units[unit_ix]
        vals = by_unit[unit_ix]
        cells = [canonical]
        for side in ("supply", "return"):
            for key in ("airflow", "dp"):
                mag = vals[(key, side)]
                label = UNIT_LABEL[(key, language)]
                cells.append(f"{mag:g} {label}")
                planted.append(
                    {
                        "code": code,
                        "canonical": canonical,
                        "aliases": aliases,
                        "key": key,
                        "side": side,
                        "value_raw": f"{mag:g} {label}",
                        "mag": mag,
                        "unit": label,
                    }
                )
        rows.append(cells)
    return rows, planted


def _c2_title(language: str) -> str:
    return (
        "Air-handling duty matrix — supply and return legs"
        if language == "en"
        else "Матрица режимов воздухоподготовки — приточное и вытяжное плечо"
    )


def _c2_facts(doc_name: str, language: str, source_type: str, planted: list[dict]) -> list[Fact]:
    facts = []
    for order, spec in enumerate(planted, start=1):
        key = spec["key"]
        facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc_name)}-f{order:02d}",
                doc=doc_name,
                channel="table",
                expected_recoverable_today=True,
                language=language,
                entity_aliases=list(spec["aliases"]),
                attribute=ATTR[(key, language)],
                value_type="quantity",
                value_raw=spec["value_raw"],
                value_norm=qty(spec["mag"], spec["unit"], spec["mag"] * _SI_FACTOR[key]),
                unit=spec["unit"],
                modality="specification",
                scope={"leg": spec["side"]},
                tolerance={"rel": 0.01},
                source_type=source_type,
                locator=(spec["canonical"], spec["value_raw"]),
                question=_question_for(language, spec["canonical"], ATTR[(key, language)]),
                answer=_answer_for(
                    language, spec["canonical"], ATTR[(key, language)], spec["value_raw"]
                ),
            )
        )
    return facts


def build_c2(language: str) -> list[Doc]:
    rows, planted = _c2_rows(language)
    title = _c2_title(language)
    lead = (
        "Column semantics are carried by the stacked header: the leg is named once, "
        "above the pair of parameter columns it governs."
        if language == "en"
        else "Смысл столбцов задан составной шапкой: плечо названо один раз, над парой "
        "столбцов, к которым оно относится."
    )
    stem = "c2-duty-matrix-en"

    def build_docx(d):
        d.add_heading(title, level=1)
        d.add_paragraph(lead)
        table = d.add_table(rows=len(rows), cols=len(rows[0]))
        table.style = "Table Grid"
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                table.cell(r, c).text = value
        # merged spans: the leg header spans its two parameter columns, and the
        # unit column spans the two header rows.
        table.cell(0, 1).merge(table.cell(0, 2))
        table.cell(0, 3).merge(table.cell(0, 4))
        table.cell(0, 0).merge(table.cell(1, 0))

    docx_doc = Doc(
        filename=f"{stem}.docx",
        item_class="C2",
        fmt="docx",
        language=language,
        source_type="techdoc",
        source_type_rationale="commissioning duty matrix; DOCX with merged header cells",
        data=_docx_bytes(build_docx),
    )
    html_body = [
        f"<p>{lead}</p>",
        "<table>",
        "<thead>",
        "<tr>"
        f'<th rowspan="2">{rows[0][0]}</th>'
        f'<th colspan="2">{rows[0][1]}</th>'
        f'<th colspan="2">{rows[0][3]}</th>'
        "</tr>",
        "<tr>" + "".join(f"<th>{c}</th>" for c in rows[1][1:]) + "</tr>",
        "</thead>",
        "<tbody>",
    ]
    html_body += ["<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows[2:]]
    html_body += ["</tbody>", "</table>"]
    html_doc = Doc(
        filename=f"{stem}.html",
        item_class="C2",
        fmt="html",
        language=language,
        source_type="html",
        source_type_rationale="same matrix published as HTML with colspan/rowspan header cells",
        data=_html_page(title, language, "\n".join(html_body)),
    )
    for d in (docx_doc, html_doc):
        d.facts = _c2_facts(d.filename, language, d.source_type, planted)
    return [docx_doc, html_doc]


def build_c2_pdf(docx_doc: Doc, workdir: Path) -> Doc:
    """The DOCX matrix converted to PDF by soffice (delta 5: not byte-pinned)."""
    src = workdir / docx_doc.filename
    src.write_bytes(docx_doc.data)
    produced = _soffice_convert(src, workdir, "pdf")
    pdf = Doc(
        filename="c2-duty-matrix-en.pdf",
        item_class="C2",
        fmt="pdf",
        language=docx_doc.language,
        source_type="techdoc",
        source_type_rationale="the same duty matrix as a distributed PDF (soffice render)",
        data=_repin_soffice_pdf(produced, title="Air-handling duty matrix"),
        soffice_derived=True,
    )
    _, planted = _c2_rows(docx_doc.language)
    pdf.facts = _c2_facts(pdf.filename, docx_doc.language, pdf.source_type, planted)
    return pdf


# ---------------------------------------------------------------------------
# C3 — header-above-table scope discriminator (the CDC pattern)
# ---------------------------------------------------------------------------

C3_BANDS = (
    ("iso8", {"en": "cleanroom class C (ISO 8)", "ru": "класс чистоты C (ИСО 8)"}, 2000.0, 1500.0),
    ("iso9", {"en": "cleanroom class D (ISO 9)", "ru": "класс чистоты D (ИСО 9)"}, 6000.0, 4000.0),
)
C3_UNITS = (0, 2)  # AF-220 / AHU-14 and their RU counterparts


def _c3_title(language: str) -> str:
    return (
        "Filter service intervals by cleanroom class"
        if language == "en"
        else "Интервалы обслуживания фильтров по классу чистоты"
    )


def _c3_sections(language: str) -> tuple[list[tuple[str, list[list[str]]]], list[dict]]:
    units = EN_UNITS if language == "en" else RU_UNITS
    header = (
        ["Unit", "Parameter", "Value"]
        if language == "en"
        else ["Оборудование", "Параметр", "Значение"]
    )
    label = UNIT_LABEL[("interval", language)]
    sections: list[tuple[str, list[list[str]]]] = []
    planted: list[dict] = []
    for band_id, band_text, mag_a, mag_b in C3_BANDS:
        heading = (
            f"Service intervals — {band_text[language]}"
            if language == "en"
            else f"Интервалы обслуживания — {band_text[language]}"
        )
        rows = [header]
        for unit_ix, mag in zip(C3_UNITS, (mag_a, mag_b), strict=True):
            code, canonical, aliases = units[unit_ix]
            value_raw = f"{mag:g} {label}"
            rows.append([canonical, ATTR[("interval", language)], value_raw])
            planted.append(
                {
                    "band_id": band_id,
                    "band_text": band_text[language],
                    "heading": heading,
                    "code": code,
                    "canonical": canonical,
                    "aliases": aliases,
                    "value_raw": value_raw,
                    "mag": mag,
                    "unit": label,
                }
            )
        sections.append((heading, rows))
    return sections, planted


def _c3_facts(doc_name: str, language: str, source_type: str, planted: list[dict]) -> list[Fact]:
    facts = []
    for order, spec in enumerate(planted, start=1):
        facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc_name)}-f{order:02d}",
                doc=doc_name,
                channel="scope",
                expected_recoverable_today=True,
                language=language,
                entity_aliases=list(spec["aliases"]),
                attribute=ATTR[("interval", language)],
                value_type="quantity",
                value_raw=spec["value_raw"],
                value_norm=qty(spec["mag"], spec["unit"], spec["mag"] * _SI_FACTOR["interval"]),
                unit=spec["unit"],
                # `specification`, NOT `requirement`: modality is a property of the
                # RENDERED TEXT, never of `source_type`. C3's tables are plain value
                # registers ("| ВФУ-220 | интервал обслуживания | 2000 ч |") with no
                # obligation language anywhere — no "shall", no "не реже", no
                # "подлежит". Authoring `requirement` off the `standard` source_type
                # made all 16 scope facts unmatchable: `score_run_gold.
                # claim_matches_fact` compares modality as its own conjunct, so every
                # one failed there regardless of entity/attribute/value agreement
                # (found at scoring time, session 59). This matches the table-channel
                # convention for the same spec-like rows.
                modality="specification",
                scope={"cleanroom_class": spec["band_id"]},
                tolerance={"rel": 0.01},
                source_type=source_type,
                locator=(spec["canonical"], spec["value_raw"]),
                question=_question_for(
                    language, spec["canonical"], ATTR[("interval", language)], spec["band_text"]
                ),
                answer=_answer_for(
                    language,
                    spec["canonical"],
                    ATTR[("interval", language)],
                    spec["value_raw"],
                    spec["band_text"],
                ),
            )
        )
    return facts


def build_c3(language: str) -> list[Doc]:
    sections, planted = _c3_sections(language)
    title = _c3_title(language)
    lead = (
        "Each schedule below applies only to the cleanroom class named in the heading "
        "immediately above it. The tables themselves do not repeat the class."
        if language == "en"
        else "Каждая ведомость ниже относится только к классу чистоты, названному в "
        "заголовке непосредственно над ней. В самих таблицах класс не повторяется."
    )
    stem = "c3-service-intervals-en" if language == "en" else "c3-intervaly-ru"

    def build_docx(d):
        d.add_heading(title, level=1)
        d.add_paragraph(lead)
        for heading, rows in sections:
            d.add_heading(heading, level=2)
            _add_table(d, rows)

    body = [f"<p>{lead}</p>"]
    for heading, rows in sections:
        body.append(f"<h2>{heading}</h2>")
        body.append(_html_table(rows))

    docs = [
        Doc(
            filename=f"{stem}.docx",
            item_class="C3",
            fmt="docx",
            language=language,
            source_type="standard",
            source_type_rationale=(
                "normative service-interval schedule issued as a standard; DOCX"
            ),
            data=_docx_bytes(build_docx),
        ),
        Doc(
            filename=f"{stem}.html",
            item_class="C3",
            fmt="html",
            language=language,
            source_type="html",
            source_type_rationale="the same schedule published as an HTML page",
            data=_html_page(title, language, "\n".join(body)),
        ),
    ]
    for d in docs:
        d.facts = _c3_facts(d.filename, language, d.source_type, planted)
    return docs


# ---------------------------------------------------------------------------
# C4 — load-bearing embedded images
# ---------------------------------------------------------------------------

C4_SPECS = (
    (1, "airflow", 5120.0),
    (1, "power", 71.0),
    (4, "dp", 940.0),
)


def _c4_nameplate_png(specs, language: str) -> bytes:
    from PIL import Image, ImageDraw

    units = EN_UNITS if language == "en" else RU_UNITS
    im = Image.new("RGB", (760, 120 + 56 * len(specs)), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([6, 6, 753, im.height - 7], outline="black", width=3)
    d.text(
        (28, 26),
        "EQUIPMENT NAMEPLATE" if language == "en" else "ЗАВОДСКАЯ ТАБЛИЧКА",
        fill="black",
        font=_font(28, bold=True),
    )
    y = 96
    for unit_ix, key, mag in specs:
        _, canonical, _ = units[unit_ix]
        label = UNIT_LABEL[(key, language)]
        d.text((28, y), f"{canonical} · {ATTR[(key, language)]}", fill="black", font=_font(20))
        d.text((520, y - 4), f"{mag:g} {label}", fill="black", font=_font(24, bold=True))
        y += 56
    return _png_bytes(im)


def _c4_facts(doc_name: str, language: str, source_type: str) -> list[Fact]:
    units = EN_UNITS if language == "en" else RU_UNITS
    facts = []
    for order, (unit_ix, key, mag) in enumerate(C4_SPECS, start=1):
        _, canonical, aliases = units[unit_ix]
        label = UNIT_LABEL[(key, language)]
        facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc_name)}-f{order:02d}",
                doc=doc_name,
                channel="image",
                expected_recoverable_today=False,
                reason="image-only",
                language=language,
                entity_aliases=list(aliases),
                attribute=ATTR[(key, language)],
                value_type="quantity",
                value_raw=f"{mag:g} {label}",
                value_norm=qty(mag, label, mag * _SI_FACTOR[key]),
                unit=label,
                modality="specification",
                scope={},
                tolerance={"rel": 0.01},
                source_type=source_type,
                quote=None,
                question=_question_for(language, canonical, ATTR[(key, language)]),
                answer=_answer_for(language, canonical, ATTR[(key, language)], f"{mag:g} {label}"),
            )
        )
    return facts


def build_c4() -> list[Doc]:
    language = "en"
    png = _c4_nameplate_png(C4_SPECS, language)
    title = "Nameplate survey — filter and dehumidifier units"
    lead = (
        "The nameplate photograph below is the only record of the surveyed ratings; "
        "the surrounding text deliberately restates none of them."
    )

    def build_docx(d):
        from docx.shared import Inches

        d.add_heading(title, level=1)
        d.add_paragraph(lead)
        d.add_picture(io.BytesIO(png), width=Inches(6.0))
        d.add_paragraph(
            "Survey notes: the plate was photographed at the plant room door; the entry "
            "was countersigned at handover and carried forward to the rotation file."
        )

    docx_doc = Doc(
        filename="c4-nameplate-survey-en.docx",
        item_class="C4",
        fmt="docx",
        language=language,
        source_type="techdoc",
        source_type_rationale="field survey record with an embedded nameplate photo; DOCX",
        data=_docx_bytes(build_docx),
    )

    from pptx import Presentation
    from pptx.util import Inches as PInches

    prs = Presentation()
    _pin_core_properties(prs.core_properties)
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = title
    slide.shapes.add_picture(io.BytesIO(png), PInches(0.6), PInches(2.0), width=PInches(8.5))
    slide2 = prs.slides.add_slide(prs.slide_layouts[1])
    slide2.shapes.title.text = "Survey notes"
    slide2.placeholders[1].text_frame.text = lead
    buf = io.BytesIO()
    prs.save(buf)
    pptx_doc = Doc(
        filename="c4-nameplate-deck-en.pptx",
        item_class="C4",
        fmt="pptx",
        language=language,
        source_type="techdoc",
        source_type_rationale="the same survey as a briefing deck; PPTX picture slide",
        data=_repack_ooxml(buf.getvalue()),
    )
    for d in (docx_doc, pptx_doc):
        d.facts = _c4_facts(d.filename, language, d.source_type)
    return [docx_doc, pptx_doc]


# ---------------------------------------------------------------------------
# C5 — vector diagram: labels are text, relationships are strokes only
# ---------------------------------------------------------------------------

C5_NODES = (
    ("AHU-14", 60, 90),
    ("AF-220", 250, 90),
    ("FB-3", 440, 90),
    ("DH-9", 250, 240),
)
#: (from, to, relation attribute, relation value) — encoded ONLY as an arrow.
C5_EDGES = (
    ("AHU-14", "AF-220", "downstream unit", "AF-220"),
    ("AF-220", "FB-3", "downstream unit", "FB-3"),
    ("AF-220", "DH-9", "bypass unit", "DH-9"),
)


def _c5_pdf_bytes() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=620)
    page.insert_text((60, 50), "Plant schematic — cleanroom air path", fontsize=15, fontname="hebo")
    boxes = {}
    for label, x, y in C5_NODES:
        rect = fitz.Rect(x, y, x + 110, y + 52)
        boxes[label] = rect
        page.draw_rect(rect, color=(0, 0, 0), width=1.4)
        page.insert_text((x + 14, y + 32), label, fontsize=12, fontname="helv")
    for src, dst, _, _ in C5_EDGES:
        a, b = boxes[src], boxes[dst]
        if abs(a.y0 - b.y0) < 1:
            p0 = fitz.Point(a.x1, a.y0 + 26)
            p1 = fitz.Point(b.x0, b.y0 + 26)
        else:
            p0 = fitz.Point(a.x0 + 55, a.y1)
            p1 = fitz.Point(b.x0 + 55, b.y0)
        page.draw_line(p0, p1, color=(0, 0, 0), width=1.4)
        # arrow head, strokes only
        dx, dy = p1.x - p0.x, p1.y - p0.y
        norm = max((dx * dx + dy * dy) ** 0.5, 1e-6)
        ux, uy = dx / norm, dy / norm
        page.draw_line(p1, fitz.Point(p1.x - 8 * ux + 4 * uy, p1.y - 8 * uy - 4 * ux), width=1.4)
        page.draw_line(p1, fitz.Point(p1.x - 8 * ux - 4 * uy, p1.y - 8 * uy + 4 * ux), width=1.4)
    page.insert_text(
        (60, 340),
        "Figure 1. Node labels are text; the connections are drawn strokes.",
        fontsize=10,
        fontname="helv",
    )
    if (
        page.insert_textbox(
            fitz.Rect(60, 360, 535, 590), PDF_FILLER_EN, fontsize=10, fontname="helv"
        )
        < 0
    ):
        raise T4BuildError("C5 filler prose overflowed its rect")
    return _pin_pdf_bytes(doc, title="Plant schematic")


def build_c5() -> list[Doc]:
    doc = Doc(
        filename="c5-plant-schematic-en.pdf",
        item_class="C5",
        fmt="pdf",
        language="en",
        source_type="techdoc",
        source_type_rationale="plant schematic sheet; native-text PDF with vector edges",
        data=_c5_pdf_bytes(),
    )
    aliases = {code: al for code, _, al in EN_UNITS}
    for order, (src, _dst, attribute, value) in enumerate(C5_EDGES, start=1):
        doc.facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc.filename)}-f{order:02d}",
                doc=doc.filename,
                channel="vector",
                expected_recoverable_today=False,
                reason="vector-only",
                language="en",
                entity_aliases=list(aliases[src]),
                attribute=attribute,
                value_type="string",
                value_raw=value,
                value_norm=value,
                unit=None,
                modality="specification",
                scope={},
                source_type=doc.source_type,
                quote=None,
                question=f"Which unit is the {attribute} of the {aliases[src][0]}?",
                answer=f"The {attribute} of the {aliases[src][0]} is {value}.",
            )
        )
    return [doc]


# ---------------------------------------------------------------------------
# C6 — charts, raster and vector
# ---------------------------------------------------------------------------

C6_SERIES = (
    ("Q1", 3100.0),
    ("Q2", 3450.0),
    ("Q3", 3820.0),
    ("Q4", 4110.0),
)
C6_UNIT = "m³/h"
C6_ENTITY = EN_UNITS[0]


def _c6_chart_png() -> bytes:
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (720, 420), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([8, 8, 711, 411], outline="black", width=2)
    d.text(
        (30, 22),
        "Vantor AF-220 filter unit — mean delivered airflow by quarter",
        fill="black",
        font=_font(18, bold=True),
    )
    top, bottom, left = 80, 350, 80
    d.line([(left, bottom), (690, bottom)], fill="black", width=2)
    d.line([(left, top), (left, bottom)], fill="black", width=2)
    vmax = 4500.0
    for i, (label, value) in enumerate(C6_SERIES):
        x0 = left + 40 + i * 145
        h = (value / vmax) * (bottom - top)
        d.rectangle([x0, bottom - h, x0 + 90, bottom], fill=(70, 70, 70))
        d.text((x0 + 24, bottom + 12), label, fill="black", font=_font(18))
    d.text(
        (30, 372),
        "Axis ticks omitted deliberately: the series values are pixels only.",
        fill="black",
        font=_font(14),
    )
    return _png_bytes(im)


def _c6_facts(doc_name: str, source_type: str) -> list[Fact]:
    _, canonical, aliases = C6_ENTITY
    facts = []
    for order, (label, value) in enumerate(C6_SERIES, start=1):
        facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc_name)}-f{order:02d}",
                doc=doc_name,
                channel="chart",
                expected_recoverable_today=False,
                reason="chart-only",
                language="en",
                entity_aliases=list(aliases),
                attribute="mean delivered airflow",
                value_type="quantity",
                value_raw=f"{value:g} {C6_UNIT}",
                value_norm=qty(value, C6_UNIT, value / 3600.0),
                unit=C6_UNIT,
                modality="observation",
                scope={"quarter": label},
                tolerance={"rel": 0.02},
                source_type=source_type,
                quote=None,
                question=(
                    f"What mean delivered airflow does the chart report for the "
                    f"{canonical} in {label}?"
                ),
                answer=f"The chart reports {value:g} {C6_UNIT} for {label}.",
            )
        )
    return facts


def build_c6_raster() -> list[Doc]:
    png = _c6_chart_png()
    title = "Quarterly airflow report — AF-220 fleet"
    lead = (
        "The quarterly means are presented as a chart only. No table or sentence in this "
        "report restates the plotted values."
    )

    def build_docx(d):
        from docx.shared import Inches

        d.add_heading(title, level=1)
        d.add_paragraph(lead)
        d.add_picture(io.BytesIO(png), width=Inches(6.2))
        d.add_paragraph("Prepared for the quarterly review; entry carried forward.")

    docx_doc = Doc(
        filename="c6-airflow-report-en.docx",
        item_class="C6",
        fmt="docx",
        language="en",
        source_type="techdoc",
        source_type_rationale="periodic engineering report; DOCX with a raster chart",
        data=_docx_bytes(build_docx),
    )

    pdf = fitz.open()
    page = pdf.new_page(width=595, height=720)
    page.insert_text((60, 60), title, fontsize=15, fontname="hebo")
    page.insert_textbox(fitz.Rect(60, 80, 535, 140), lead, fontsize=11, fontname="helv")
    page.insert_image(fitz.Rect(60, 150, 535, 430), stream=png)
    page.insert_text(
        (60, 460), "Figure 1. Quarterly means (chart only).", fontsize=10, fontname="helv"
    )
    if (
        page.insert_textbox(
            fitz.Rect(60, 476, 535, 700), PDF_FILLER_EN, fontsize=10, fontname="helv"
        )
        < 0
    ):
        raise T4BuildError("C6 raster-PDF filler prose overflowed its rect")
    pdf_doc = Doc(
        filename="c6-airflow-report-en.pdf",
        item_class="C6",
        fmt="pdf",
        language="en",
        source_type="techdoc",
        source_type_rationale="the same report as a distributed PDF with a raster chart",
        data=_pin_pdf_bytes(pdf, title=title),
    )
    for d in (docx_doc, pdf_doc):
        d.facts = _c6_facts(d.filename, d.source_type)
    return [docx_doc, pdf_doc]


C6_VECTOR_SERIES = (
    ("Q1", 262.0),
    ("Q2", 288.0),
    ("Q3", 311.0),
    ("Q4", 335.0),
)
C6_VECTOR_UNIT = "Pa"


def _c6_vector_facts(doc_name: str, source_type: str) -> list[Fact]:
    _, canonical, aliases = EN_UNITS[1]
    facts = []
    for order, (label, value) in enumerate(C6_VECTOR_SERIES, start=1):
        facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc_name)}-f{order:02d}",
                doc=doc_name,
                channel="chart",
                expected_recoverable_today=False,
                reason="chart-only",
                language="en",
                entity_aliases=list(aliases),
                attribute="mean differential pressure",
                value_type="quantity",
                value_raw=f"{value:g} {C6_VECTOR_UNIT}",
                value_norm=qty(value, C6_VECTOR_UNIT, value),
                unit=C6_VECTOR_UNIT,
                modality="observation",
                scope={"quarter": label},
                tolerance={"rel": 0.02},
                source_type=source_type,
                quote=None,
                question=(
                    f"What mean differential pressure does the vector chart report for the "
                    f"{canonical} in {label}?"
                ),
                answer=f"The chart reports {value:g} {C6_VECTOR_UNIT} for {label}.",
            )
        )
    return facts


def _c6_vector_pdf_fallback() -> bytes:
    """PyMuPDF-drawn vector bar chart — the recorded fallback for delta-risk 4."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=680)
    page.insert_text(
        (60, 50),
        "Vantor AF-360 filter unit — mean differential pressure by quarter",
        fontsize=13,
        fontname="hebo",
    )
    top, bottom, left = 90, 360, 80
    page.draw_line(fitz.Point(left, bottom), fitz.Point(535, bottom), width=1.2)
    page.draw_line(fitz.Point(left, top), fitz.Point(left, bottom), width=1.2)
    vmax = 400.0
    for i, (label, value) in enumerate(C6_VECTOR_SERIES):
        x0 = left + 30 + i * 110
        h = (value / vmax) * (bottom - top)
        page.draw_rect(
            fitz.Rect(x0, bottom - h, x0 + 70, bottom),
            color=(0, 0, 0),
            fill=(0.35, 0.35, 0.35),
            width=0.8,
        )
        page.insert_text((x0 + 20, bottom + 18), label, fontsize=11, fontname="helv")
    page.insert_text(
        (60, 400), "Figure 1. Series values are vector geometry only.", fontsize=10, fontname="helv"
    )
    if (
        page.insert_textbox(
            fitz.Rect(60, 416, 535, 640), PDF_FILLER_EN, fontsize=10, fontname="helv"
        )
        < 0
    ):
        raise T4BuildError("C6 vector-fallback filler prose overflowed its rect")
    return _pin_pdf_bytes(doc, title="Differential pressure chart")


def build_c6_vector(workdir: Path) -> Doc:
    """Vector chart via xlsxwriter -> soffice -> PDF, with a PyMuPDF fallback.

    The data lives on a HIDDEN worksheet and the chart on its own chartsheet, so
    the printed PDF carries the chart geometry and NOT the source numbers as text.
    If soffice is absent, or drops the chart object, the fallback ships and the
    manifest records which variant it was (plan §6 risk 4).
    """
    variant = "soffice-xlsx-chart"
    data: bytes | None = None
    if shutil.which("soffice") is not None:
        try:
            import xlsxwriter

            xlsx_path = workdir / "c6-dp-chart-source.xlsx"
            wb = xlsxwriter.Workbook(str(xlsx_path), {"in_memory": False})
            wb.set_properties(
                {
                    "title": "AF-360 differential pressure",
                    "author": "km synthetic corpus (T4)",
                    "created": T4_FIXED_TIMESTAMP,
                }
            )
            ws = wb.add_worksheet("data")
            for r, (label, value) in enumerate(C6_VECTOR_SERIES):
                ws.write_string(r, 0, label)
                ws.write_number(r, 1, value)
            ws.hide()  # the numbers never reach the printed PDF as text
            report = wb.add_worksheet("report")
            report.set_column(0, 0, 110)
            report.write_string(0, 0, "Quarterly differential-pressure chart — AF-360 fleet")
            for r, para in enumerate(_wrap(PDF_FILLER_EN, 108), start=2):
                report.write_string(r, 0, para)
            chart = wb.add_chart({"type": "column"})
            chart.add_series(
                {
                    "categories": ["data", 0, 0, len(C6_VECTOR_SERIES) - 1, 0],
                    "values": ["data", 0, 1, len(C6_VECTOR_SERIES) - 1, 1],
                    "name": "mean differential pressure",
                }
            )
            chart.set_title(
                {"name": "Vantor AF-360 filter unit — mean differential pressure by quarter"}
            )
            chart.set_legend({"none": True})
            chart.set_size({"width": 640, "height": 400})
            report.insert_chart("A14", chart)
            report.activate()
            wb.close()
            produced = _soffice_convert(xlsx_path, workdir, "pdf")
            candidate = _repin_soffice_pdf(produced, title="Differential pressure chart")
            with fitz.open(str(produced)) as probe:
                drawings = sum(len(p.get_drawings()) for p in probe)
            if drawings >= 4:
                data = candidate
            else:
                variant = "pymupdf-fallback(soffice dropped the chart geometry)"
        except Exception as exc:  # noqa: BLE001 — the fallback IS the handling
            variant = f"pymupdf-fallback({type(exc).__name__})"
    else:
        variant = "pymupdf-fallback(soffice absent)"
    if data is None:
        data = _c6_vector_pdf_fallback()
    doc = Doc(
        filename="c6-dp-chart-en.pdf",
        item_class="C6",
        fmt="pdf",
        language="en",
        source_type="techdoc",
        source_type_rationale="quarterly differential-pressure chart sheet; vector PDF",
        data=data,
        soffice_derived=variant.startswith("soffice"),
    )
    doc.notes["vector_chart_variant"] = variant
    doc.facts = _c6_vector_facts(doc.filename, doc.source_type)
    return doc


# ---------------------------------------------------------------------------
# C7 — two-column layout
# ---------------------------------------------------------------------------
#
# Each column plants a SCOPE-SETTING sentence immediately above its fact
# sentence. `parse_pdf` reads the page y-major, so the two columns interleave
# block-by-block and the scope sentence is separated from the fact it governs by
# a paragraph from the OTHER column. Whether that happens is MEASURED per build
# (`_verify_layout`), never assumed: `expected_recoverable_today` is set from the
# measurement and the evidence is recorded in the generator manifest.

C7_LEFT = [
    "Commissioning notes, left column.",
    "The Kelbrun AHU-14 air handler was balanced against the design schedule before the "
    "filter bank was fitted, and the balancing report was countersigned at handover.",
    "All readings recorded in this column were taken with the bypass damper closed.",
    "The measured rated airflow of the Kelbrun AHU-14 air handler is 7400 m³/h.",
    "The reading was taken at the discharge plenum with the plant room door shut, as the "
    "commissioning method statement requires.",
    "A second traverse was taken an hour later and agreed with the first to within the "
    "instrument's stated repeatability.",
]
C7_RIGHT = [
    "Witness notes, right column.",
    "The witness attended for the whole of the balancing exercise and countersigned the "
    "record sheet at the plant room door before the filter bank was fitted.",
    "All readings recorded in this column were taken at the design fan speed.",
    "The measured sound power level of the Merrow FB-3 fan box is 66 dB.",
    "The witness confirmed that the instrument calibration certificate was in date and "
    "that the certificate reference was entered on the record sheet.",
    "No deviation notice was raised, and the entry was carried forward to the rotation "
    "file at the close of the shift.",
]
#: (unit index, parameter, magnitude, fact sentence, governing sentence, scope)
C7_SPECS = (
    (2, "airflow", 7400.0, C7_LEFT[3], C7_LEFT[2], {"bypass_damper": "closed"}),
    (3, "power", 66.0, C7_RIGHT[3], C7_RIGHT[2], {"fan_speed": "design"}),
)


def _c7_pdf_bytes() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (56, 56), "Commissioning record — two-column sheet", fontsize=14, fontname="hebo"
    )
    left = fitz.Rect(56, 80, 292, 780)
    right = fitz.Rect(308, 80, 544, 780)
    for rect, lines in ((left, C7_LEFT), (right, C7_RIGHT)):
        overflow = page.insert_textbox(
            rect, "\n\n".join(lines), fontsize=10.5, fontname="helv", align=0
        )
        if overflow < 0:
            raise T4BuildError("C7 column text overflowed its rect — widen or shorten it")
    page.draw_line(fitz.Point(300, 80), fitz.Point(300, 780), color=(0.6, 0.6, 0.6), width=0.6)
    return _pin_pdf_bytes(doc, title="Commissioning record")


def build_c7() -> list[Doc]:
    doc = Doc(
        filename="c7-commissioning-two-column-en.pdf",
        item_class="C7",
        fmt="pdf",
        language="en",
        source_type="techdoc",
        source_type_rationale="commissioning record sheet; native-text two-column PDF",
        data=_c7_pdf_bytes(),
    )
    for order, (unit_ix, key, mag, sentence, governing, scope) in enumerate(C7_SPECS, start=1):
        _, canonical, aliases = EN_UNITS[unit_ix]
        label = UNIT_LABEL[(key, "en")]
        doc.facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc.filename)}-f{order:02d}",
                doc=doc.filename,
                channel="layout",
                # PROVISIONAL — `_verify_layout` overwrites this from the measurement.
                expected_recoverable_today=True,
                language="en",
                entity_aliases=list(aliases),
                attribute=ATTR[(key, "en")],
                value_type="quantity",
                value_raw=f"{mag:g} {label}",
                value_norm=qty(mag, label, mag * _SI_FACTOR[key]),
                unit=label,
                modality="observation",
                scope=dict(scope),
                tolerance={"rel": 0.01},
                source_type=doc.source_type,
                sentence=sentence,
                governing_sentence=governing,
                question=_question_for("en", canonical, ATTR[(key, "en")]),
                answer=_answer_for("en", canonical, ATTR[(key, "en")], f"{mag:g} {label}"),
            )
        )
    return [doc]


# ---------------------------------------------------------------------------
# C8 — non-unique cell values (OI-205 regression)
# ---------------------------------------------------------------------------

#: (record suffix, unit index, value magnitude) — the SAME magnitude recurs on
#: several rows, so a recovered claim is only correct if the row attribution is.
C8_ROWS = (
    ("A", 0, 1200.0),
    ("B", 1, 1200.0),
    ("C", 2, 1450.0),
    ("D", 3, 1200.0),
    ("E", 4, 1450.0),
)


def _c8_rows(language: str) -> tuple[list[list[str]], list[dict]]:
    units = EN_UNITS if language == "en" else RU_UNITS
    label = UNIT_LABEL[("dp", language)]
    header = (
        ["Record", "Unit", "Parameter", "Value"]
        if language == "en"
        else ["Запись", "Оборудование", "Параметр", "Значение"]
    )
    rows = [header]
    planted = []
    for suffix, unit_ix, mag in C8_ROWS:
        code, canonical, aliases = units[unit_ix]
        record = f"DP-{suffix}"
        value_raw = f"{mag:g} {label}"
        rows.append([record, canonical, ATTR[("dp", language)], value_raw])
        planted.append(
            {
                "record": record,
                "code": code,
                "canonical": canonical,
                "aliases": aliases,
                "value_raw": value_raw,
                "mag": mag,
                "unit": label,
            }
        )
    return rows, planted


def _c8_facts(doc_name: str, language: str, source_type: str, planted: list[dict]) -> list[Fact]:
    facts = []
    for order, spec in enumerate(planted, start=1):
        facts.append(
            Fact(
                fact_id=f"{_fid_stem(doc_name)}-f{order:02d}",
                doc=doc_name,
                channel="table",
                expected_recoverable_today=True,
                language=language,
                entity_aliases=list(spec["aliases"]),
                attribute=ATTR[("dp", language)],
                value_type="quantity",
                value_raw=spec["value_raw"],
                value_norm=qty(spec["mag"], spec["unit"], spec["mag"]),
                unit=spec["unit"],
                modality="observation",
                scope={},
                tolerance={"rel": 0.005},
                source_type=source_type,
                locator=(spec["record"], spec["canonical"], spec["value_raw"]),
                question=_question_for(language, spec["canonical"], ATTR[("dp", language)]),
                answer=_answer_for(
                    language, spec["canonical"], ATTR[("dp", language)], spec["value_raw"]
                ),
            )
        )
    return facts


def build_c8(language: str) -> list[Doc]:
    rows, planted = _c8_rows(language)
    title = (
        "Differential-pressure log — repeated readings"
        if language == "en"
        else "Журнал перепада давления — повторяющиеся показания"
    )
    lead = (
        "Several units logged the same reading in this period; the record column is the "
        "only discriminator."
        if language == "en"
        else "Несколько блоков зарегистрировали одинаковое показание за период; "
        "единственный различитель — столбец записи."
    )
    stem = "c8-dp-log-en" if language == "en" else "c8-zhurnal-ru"

    def build_docx(d):
        d.add_heading(title, level=1)
        d.add_paragraph(lead)
        _add_table(d, rows)

    docs = [
        Doc(
            filename=f"{stem}.docx",
            item_class="C8",
            fmt="docx",
            language=language,
            source_type="techdoc",
            source_type_rationale="maintenance log sheet; DOCX table",
            data=_docx_bytes(build_docx),
        ),
        Doc(
            filename=f"{stem}.html",
            item_class="C8",
            fmt="html",
            language=language,
            source_type="html",
            source_type_rationale="the same log published as an HTML page",
            data=_html_page(title, language, f"<p>{lead}</p>\n" + _html_table(rows)),
        ),
    ]
    for d in docs:
        d.facts = _c8_facts(d.filename, language, d.source_type, planted)
    return docs


# ---------------------------------------------------------------------------
# questions (task-suite shape; NOT scored this session)
# ---------------------------------------------------------------------------


def _question_for(language: str, entity: str, attribute: str, scope: str | None = None) -> str:
    if language == "en":
        tail = f" for {scope}" if scope else ""
        return f"What {attribute} does the record give for the {entity}{tail}?"
    tail = f" ({scope})" if scope else ""
    return f"Какое значение параметра «{attribute}» указано для «{entity}»{tail}?"


def _answer_for(
    language: str, entity: str, attribute: str, value_raw: str, scope: str | None = None
) -> str:
    if language == "en":
        tail = f" for {scope}" if scope else ""
        return f"The record gives a {attribute} of {value_raw} for the {entity}{tail}."
    tail = f" ({scope})" if scope else ""
    return f"Для «{entity}»{tail} указано значение параметра «{attribute}»: {value_raw}."


def _question_row(fact: Fact, index: int) -> dict:
    return {
        "id": f"t4-{index:04d}",
        "question": fact.question,
        "language": fact.language,
        "kind": "point",
        "gold_answer": fact.answer,
        "expected_facts": [re.escape(fact.value_raw)],
        "required_citation_docs": [fact.doc],
        "required_tensions": [],
        "t4_fact_id": fact.fact_id,
        "t4_channel": fact.channel,
        "t4_expected_recoverable_today": fact.expected_recoverable_today,
    }


# ---------------------------------------------------------------------------
# verification against the production parse + chunk machinery
# ---------------------------------------------------------------------------

_PARSERS = {
    "docx": parse_docx,
    "pptx": parse_pptx,
    "xlsx": parse_xlsx,
    "html": parse_html,
    "pdf": parse_pdf,
}


def _load_cfg() -> dict:
    cfg = load_config(toml_path=REPO_ROOT / "km.toml").toml
    if "chunk" not in cfg:
        raise T4BuildError("km.toml carries no [chunk] section — cannot verify chunking")
    return cfg


def canonical_text(doc: Doc, cfg: dict, workdir: Path) -> str:
    """Parse a rendered document with the PRODUCTION parser and build its canon."""
    parser = _PARSERS.get(doc.fmt)
    if parser is None:
        raise T4BuildError(f"no production parser for format {doc.fmt!r}")
    path = workdir / doc.filename
    path.write_bytes(doc.data)
    derived = workdir / "derived"
    derived.mkdir(exist_ok=True)
    info = DocInfo(
        doc_id=uuid.UUID(int=0),
        sha256=doc.sha256,
        ext=doc.fmt,
        source_type=doc.source_type,
        meta={},
        filename=doc.filename,
    )
    # `PARSERS[fmt]` returns a `ParsedFile` (4 fields since the S66 E5 encoding fix); read by
    # attribute so a future field never breaks this unpack again.
    parsed = parser(path, info, derived, cfg, lambda: None)
    pagetexts, ocr_pages = parsed.pagetexts, parsed.ocr_pages
    if doc.fmt == "pdf" and ocr_pages:
        # A page routed to OCR measures the OCR gap, not the gap the class exists
        # for — grow the page's value-free prose until the native probe passes.
        raise T4BuildError(
            f"{doc.filename}: pages {ocr_pages} fell below parse_pdf's native-text probe "
            f"and would route to OCR; add value-free prose to those pages"
        )
    pagetexts = [normalize_pagetext(pt) for pt in pagetexts]
    canon, _spanmap, _figs = build_canonical(pagetexts, sha256=doc.sha256)
    return canon


def _row_groups(drafts) -> list[list[int]]:
    """Table row-group RUNS (lists of chunk seqs), via the ONE shared inference.

    Delegates to `km.common.tablegroups.plan_row_groups` — the same state machine
    `km.ingest.embed.build_embed_inputs` and the dark `[extraction].
    table_header_injection` render seam consume. A private copy here would make
    this corpus's row-group claims unattributable against the arm the T4
    comparison scores (that module's own warning).
    """
    ordered = sorted(drafts, key=lambda d: d.seq)
    slots = plan_row_groups(
        [
            RowGroupInput(kind=d.kind, text=d.text, char_start=d.char_start, char_end=d.char_end)
            for d in ordered
        ]
    )
    runs: list[list[int]] = []
    for draft, slot in zip(ordered, slots, strict=True):
        if draft.kind != "table":
            continue
        if slot.group == 1 or not runs:
            runs.append([draft.seq])
        else:
            runs[-1].append(draft.seq)
    return runs


def injected_header_lines(drafts) -> list[str]:
    """The group-1 header line of every table run, byte-exact, in run order.

    This is EXACTLY what the `table_header_injection` arm prefixes onto the
    model-facing input of that run's groups 2+ (`plan_row_groups` holds
    ``item.text.split("\\n", 1)[0]`` of the run's first chunk). The T4 scorer
    byte-matches recovered claim quotes against these strings to measure the
    delta-4 injection-collision class, so they must be verbatim — never
    re-rendered, stripped or normalized here.
    """
    ordered = sorted(drafts, key=lambda d: d.seq)
    by_seq = {d.seq: d for d in ordered}
    return [by_seq[run[0]].text.split("\n", 1)[0] for run in _row_groups(ordered)]


def _locate_unique_line(canon: str, locator: tuple[str, ...]) -> str:
    hits = [ln for ln in canon.splitlines() if all(tok in ln for tok in locator)]
    if len(hits) != 1:
        raise T4BuildError(
            f"locator {locator!r} matched {len(hits)} canonical lines (expected exactly 1)"
        )
    return hits[0]


_WS_RE = re.compile(r"\s+")


def _locate_sentence(canon: str, sentence: str) -> tuple[int, int] | None:
    """Span of `sentence` in `canon`, tolerating the parser's line wrapping.

    Returns the VERBATIM canon span (so `canon[a:b]` is a groundable quote), or
    None when the sentence does not survive the parse contiguously at all.
    """
    pattern = r"\s+".join(re.escape(tok) for tok in sentence.split())
    hits = list(re.finditer(pattern, canon))
    if len(hits) != 1:
        return None
    return hits[0].span()


def _verify_layout(doc: Doc, fact: Fact, canon: str) -> dict:
    """OI-256 measurement: did the two-column parse keep the fact sentence whole,
    and did it keep the governing (scope-setting) sentence adjacent to it?"""
    span = _locate_sentence(canon, fact.sentence)
    if span is None:
        fact.expected_recoverable_today = False
        fact.reason = "layout-interleave"
        fact.quote = None
        return {"channel": "layout", "sentence_survives": False, "governing_adjacent": False}
    fact.quote = canon[span[0] : span[1]]
    gov = _locate_sentence(canon, fact.governing_sentence)
    adjacent = gov is not None and _WS_RE.fullmatch(canon[gov[1] : span[0]]) is not None
    if not adjacent:
        fact.expected_recoverable_today = False
        fact.reason = "layout-interleave"
    between = "" if gov is None else canon[gov[1] : span[0]]
    return {
        "channel": "layout",
        "sentence_survives": True,
        "governing_sentence_found": gov is not None,
        "governing_adjacent": adjacent,
        "text_between_governing_and_fact": between.strip()[:200],
    }


def verify_doc(doc: Doc, cfg: dict, tokenizer, workdir: Path) -> dict:
    """Locate every fact, or fail loud. Returns the evidence for the manifest."""
    canon = canonical_text(doc, cfg, workdir)
    drafts = chunk_document(
        canon,
        doc_language=doc.language,
        paragraph_langs=[],
        figures=[],
        quoted_spans=[],
        source_type=doc.source_type,
        tokenizer=tokenizer,
        cfg=cfg,
    )
    groups = _row_groups(drafts)
    by_seq = {d.seq: d for d in drafts}
    doc.injected_header_lines = injected_header_lines(drafts)
    evidence: dict[str, Any] = {
        "canon_chars": len(canon),
        "chunks": len(drafts),
        "table_chunks": sum(1 for d in drafts if d.kind == "table"),
        "row_group_runs": [len(g) for g in groups],
        "injected_header_lines": list(doc.injected_header_lines),
        "facts": {},
    }
    for fact in doc.facts:
        if fact.channel in LOST_CHANNELS:
            if fact.channel == "vector":
                # C5's node LABELS are deliberately real text (plan §1 C5); what must
                # be absent is the RELATION — it exists only as drawn strokes. So the
                # probe asserts the attribute phrase never appears in the parsed text.
                if fact.attribute in canon:
                    raise T4BuildError(
                        f"{doc.filename}: {fact.fact_id} is an expected-LOST vector probe but "
                        f"its relation {fact.attribute!r} is stated in the parsed text"
                    )
                evidence["facts"][fact.fact_id] = {
                    "channel": "vector",
                    "relation_absent_from_canon": True,
                    "node_labels_present_as_text": [
                        n for n in (fact.entity_aliases[-1], fact.value_raw) if n in canon
                    ],
                }
                continue
            if fact.value_raw in canon:
                raise T4BuildError(
                    f"{doc.filename}: {fact.fact_id} is an expected-LOST {fact.channel} probe "
                    f"but its value {fact.value_raw!r} appears in the parsed text"
                )
            evidence["facts"][fact.fact_id] = {"channel": fact.channel, "absent_from_canon": True}
            continue
        if fact.channel not in TEXTUAL_CHANNELS:
            raise T4BuildError(f"unknown channel {fact.channel!r} on {fact.fact_id}")
        if fact.channel == "layout":
            evidence["facts"][fact.fact_id] = _verify_layout(doc, fact, canon)
            continue
        line = _locate_unique_line(canon, fact.locator)
        fact.quote = line
        row_group = None
        for gi, group in enumerate(groups, start=1):
            if any(line in by_seq[seq].text for seq in group):
                row_group = next(
                    gi2 for gi2, seq in enumerate(group, start=1) if line in by_seq[seq].text
                )
                evidence["facts"][fact.fact_id] = {
                    "channel": fact.channel,
                    "table_run": gi,
                    "row_group": row_group,
                }
                break
        if row_group is None:
            # A textual fact outside any table run (C3's scope facts land in
            # single-chunk runs, so this is the non-table case only). Layout facts
            # never reach here — they are dispatched to `_verify_layout` above,
            # which is where their survival/adjacency evidence is recorded.
            evidence["facts"][fact.fact_id] = {"channel": fact.channel, "row_group": None}
        fact.row_group = row_group
    return evidence


def verify_c1(doc: Doc, evidence: dict) -> None:
    """Plan §1 C1: >= 3 adjacent row-group chunks, scored facts in groups >= 2."""
    runs = evidence["row_group_runs"]
    if not runs or max(runs) < 3:
        raise T4BuildError(
            f"{doc.filename}: C1 requires >= 3 adjacent table row-group chunks, got {runs}"
        )
    for fact in doc.facts:
        rg = fact.row_group
        if rg is None or rg < 2:
            raise T4BuildError(
                f"{doc.filename}: C1 fact {fact.fact_id} landed in row group {rg} (need >= 2)"
            )


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------


def _c1_group_count(language: str, n_rows: int, cfg: dict, tokenizer, workdir: Path) -> int:
    """Cheapest possible probe: chunk the DOCX variant only."""
    docs = build_c1(language, n_rows)
    docx_doc = next(d for d in docs if d.fmt == "docx")
    canon = canonical_text(docx_doc, cfg, workdir)
    drafts = chunk_document(
        canon,
        doc_language=language,
        paragraph_langs=[],
        figures=[],
        quoted_spans=[],
        source_type=docx_doc.source_type,
        tokenizer=tokenizer,
        cfg=cfg,
    )
    runs = _row_groups(drafts)
    return max((len(g) for g in runs), default=0)


def settle_c1_rows(language: str, cfg: dict, tokenizer, workdir: Path) -> int:
    """Auto-grow C1's table until the production chunker yields >= 3 row groups."""
    n = C1_START_ROWS
    while n <= C1_MAX_ROWS:
        if _c1_group_count(language, n, cfg, tokenizer, workdir) >= 3:
            return n
        n += C1_ROW_STEP
    raise T4BuildError(f"C1/{language}: no row count up to {C1_MAX_ROWS} produced >= 3 row groups")


def build_corpus(workdir: Path, cfg: dict, tokenizer) -> tuple[list[Doc], dict]:
    docs: list[Doc] = []
    settled: dict[str, int] = {}
    for language in ("en", "ru"):
        n = settle_c1_rows(language, cfg, tokenizer, workdir)
        settled[language] = n
        docs.extend(build_c1(language, n))
    c2 = build_c2("en")
    docs.extend(c2)
    docs.append(build_c2_pdf(next(d for d in c2 if d.fmt == "docx"), workdir))
    for language in ("en", "ru"):
        docs.extend(build_c3(language))
    docs.extend(build_c4())
    docs.extend(build_c5())
    docs.extend(build_c6_raster())
    docs.append(build_c6_vector(workdir))
    docs.extend(build_c7())
    for language in ("en", "ru"):
        docs.extend(build_c8(language))
    docs.sort(key=lambda d: d.filename)
    names = [d.filename for d in docs]
    if len(set(names)) != len(names):
        raise T4BuildError("duplicate filenames in the T4 corpus")
    shas = [d.sha256 for d in docs]
    if len(set(shas)) != len(shas):
        raise T4BuildError("two T4 documents have identical bytes (sha collision)")
    for d in docs:
        if d.source_type not in VALID_SOURCE_TYPES:
            raise T4BuildError(f"{d.filename}: invalid source_type {d.source_type!r}")
    return docs, {"c1_data_rows": settled}


def verify_corpus(docs: list[Doc], cfg: dict, tokenizer, workdir: Path) -> dict:
    evidence: dict[str, Any] = {}
    for doc in docs:
        ev = verify_doc(doc, cfg, tokenizer, workdir)
        if doc.item_class == "C1":
            verify_c1(doc, ev)
        evidence[doc.filename] = ev
    return evidence


def gold_facts_bytes(docs: list[Doc]) -> bytes:
    rows = [f.to_gold() for d in docs for f in d.facts]
    rows.sort(key=lambda r: r["fact_id"])
    ids = [r["fact_id"] for r in rows]
    if len(set(ids)) != len(ids):
        raise T4BuildError("duplicate fact_id in the T4 gold")
    return (
        "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n"
    ).encode("utf-8")


def gold_questions_bytes(docs: list[Doc]) -> bytes:
    facts = sorted((f for d in docs for f in d.facts), key=lambda f: f.fact_id)
    rows = [_question_row(f, i) for i, f in enumerate(facts, start=1)]
    return (
        "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n"
    ).encode("utf-8")


def generator_manifest(docs: list[Doc], build_notes: dict, evidence: dict) -> dict:
    facts = [f for d in docs for f in d.facts]
    per_channel: dict[str, int] = {}
    for f in facts:
        per_channel[f.channel] = per_channel.get(f.channel, 0) + 1
    return {
        "generator": "eval/tools/generate_t4_corpus.py",
        "plan": "docs/plans/evolution-2/t4-build-leg-plan.md §1 (+ BINDING §7 deltas 1, 5, 10)",
        "seed": SEED,
        "trust_label": "synthetic",
        "generated_for": "E5 / T4 build leg, session 59",
        "document_count": len(docs),
        "fact_count": len(facts),
        "facts_per_channel": per_channel,
        "c1_data_rows": build_notes["c1_data_rows"],
        "byte_pin": {
            "own_writer_byte_pinned": [d.filename for d in docs if not d.soffice_derived],
            "soffice_derived": [d.filename for d in docs if d.soffice_derived],
            "rule": (
                "delta 5 — own-writer outputs (repacked OOXML with pinned zip dates and "
                "core properties, PyMuPDF PDFs with dropped XMP + blanked Info dict + "
                "pinned trailer /ID, HTML, PIL PNGs) are byte-pinned. MEASURED IMPROVEMENT "
                "on delta 5's minimum: the two soffice-derived PDFs are re-emitted through "
                "the same PyMuPDF pinning, which makes them byte-reproducible too "
                "(verified: two consecutive full builds are byte-identical across the whole "
                "tree). They are still recorded here as soffice-derived, and `--check` "
                "skips them with a warning when soffice is absent, since they cannot be "
                "rebuilt at all without it."
            ),
        },
        "files": [
            {
                "path": f"eval/synthetic-t4/corpus/{d.filename}",
                "sha256": d.sha256,
                "bytes": len(d.data),
                "item_class": d.item_class,
                "format": d.fmt,
                "language": d.language,
                "source_type": d.source_type,
                "source_type_rationale": d.source_type_rationale,
                "soffice_derived": d.soffice_derived,
                # delta 4 (T4 scorer): the group-1 header lines the
                # `table_header_injection` arm prefixes onto groups 2+ of each
                # table run in this document. Empty for a document with no table
                # chunks. Byte-exact — the scorer byte-matches quotes against them.
                "injected_header_lines": list(d.injected_header_lines),
                "fact_ids": [f.fact_id for f in d.facts],
                "notes": d.notes,
            }
            for d in docs
        ],
        "verification": evidence,
    }


def write_tree(out_root: Path, docs: list[Doc], build_notes: dict, evidence: dict) -> None:
    corpus = out_root / CORPUS_DIRNAME
    gold = out_root / GOLD_DIRNAME
    corpus.mkdir(parents=True, exist_ok=True)
    gold.mkdir(parents=True, exist_ok=True)
    for doc in docs:
        (corpus / doc.filename).write_bytes(doc.data)
    (gold / "facts.jsonl").write_bytes(gold_facts_bytes(docs))
    (gold / "questions.jsonl").write_bytes(gold_questions_bytes(docs))
    manifest = generator_manifest(docs, build_notes, evidence)
    (out_root / GEN_MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )


def generate(out_root: Path = T4_ROOT) -> tuple[list[Doc], dict, dict]:
    """Build + verify + write. Returns `(docs, build_notes, evidence)`."""
    cfg = _load_cfg()
    tokenizer = get_tokenizer(cfg)
    with tempfile.TemporaryDirectory(prefix="t4-build-") as tmp:
        workdir = Path(tmp)
        docs, build_notes = build_corpus(workdir, cfg, tokenizer)
        evidence = verify_corpus(docs, cfg, tokenizer, workdir)
    write_tree(out_root, docs, build_notes, evidence)
    return docs, build_notes, evidence


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--out", type=Path, default=T4_ROOT, help="output root (default eval/synthetic-t4)"
    )
    ap.add_argument(
        "--check",
        action="store_true",
        help="regenerate into a temp dir and diff against the committed tree",
    )
    args = ap.parse_args(argv)

    if args.check:
        with tempfile.TemporaryDirectory(prefix="t4-check-") as tmp:
            docs, _notes, _ev = generate(out_root=Path(tmp))
            return _report_check(Path(tmp), docs)

    docs, notes, evidence = generate(out_root=args.out)
    print(f"wrote {len(docs)} documents to {args.out / CORPUS_DIRNAME}")
    print(f"c1 data rows: {notes['c1_data_rows']}")
    per_channel: dict[str, int] = {}
    for f in (f for d in docs for f in d.facts):
        per_channel[f.channel] = per_channel.get(f.channel, 0) + 1
    print(f"facts: {sum(per_channel.values())} {per_channel}")
    for doc in docs:
        ev = evidence[doc.filename]
        print(
            f"  {doc.filename:44s} {doc.item_class} {doc.language} {doc.source_type:11s} "
            f"chunks={ev['chunks']:3d} table_runs={ev['row_group_runs']} "
            f"facts={len(doc.facts)}"
        )
    return 0


def _report_check(tmp_root: Path, docs: list[Doc]) -> int:
    """Compare a fresh build against the committed tree (delta-5 scoping)."""
    soffice_present = shutil.which("soffice") is not None
    bad: list[str] = []
    for rel in [f"{GOLD_DIRNAME}/facts.jsonl", f"{GOLD_DIRNAME}/questions.jsonl"] + [
        f"{CORPUS_DIRNAME}/{d.filename}" for d in docs
    ]:
        fresh = tmp_root / rel
        committed = T4_ROOT / rel
        if not committed.exists():
            bad.append(f"missing from the committed tree: {rel}")
            continue
        doc = next((d for d in docs if rel.endswith(d.filename)), None)
        if doc is not None and doc.soffice_derived and not soffice_present:
            print(f"WARN: soffice absent — cannot rebuild, sha not compared for {rel}")
            continue
        if fresh.read_bytes() != committed.read_bytes():
            bad.append(f"byte mismatch: {rel}")
    for line in bad:
        print(f"FAIL: {line}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
