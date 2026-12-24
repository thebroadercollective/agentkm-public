#!/usr/bin/env python3
"""OI-433 — the SYNTHETIC DOTS pack: born-digital PDFs whose formatting is the
kind the incumbent `km-ocr` (Qwen3-VL alone) is on record as losing, and which the
dots→Qwen hybrid is supposed to reach.

**Report-only.** This pack is a DIAGNOSTIC (D-IMPL-278 decision 1): no bar, no
threshold, no verdict rule, and no `km.strata_gates` row is ever written from it.
Its trust label is `synthetic`. It is never pooled with the OI-11 bake-off packs
(P1–P4) and it is not a pre-registration.

**Truth by construction.** Every document is drawn from the data in :data:`DATA`,
and its gold file is written FROM THAT SAME DATA — never parsed back out of the
PDF. The GFM writer, the layout model and the OCR arms are the things under test,
so a reference derived from any of them would be scored against the defect (the
same rule P4b states, `scripts/oi11/p4b_seed.py`).

Determinism: no RNG is used at all in the drawing path; PyMuPDF's random trailer
`/ID` and its date-stamped Info dict are pinned exactly as the T4 generator pins
them (`eval/tools/generate_t4_corpus.py:382`), so two builds are byte-identical.
:data:`SEED` is the pack's pinned seed and is used only by the RENDER rule
(`scripts/oi433/build_synthetic_dots.sh`), never by the drawing.

**Direct PyMuPDF drawing calls are deliberate here** (controller's call, round-1
MINOR 1): `page.insert_font/insert_text/draw_line/draw_rect` and
`doc.subset_fonts/del_xml_metadata/set_metadata/tobytes` have no `km.common.mupdf`
wrapper, and the typed façade is used for everything that does have one
(`doc_new_page`, `page_insert_textbox`, `page_pixmap`). The precedent is the T4
generator, `eval/tools/generate_t4_corpus.py` (its `_pin_pdf_bytes` calls
`doc.set_metadata` / `doc.tobytes` directly, `:382`): a one-off offline corpus
builder does not earn new façade surface in `src/km/common/`.

Subcommands (all offline: no DB, no model plane, no network)::

    python eval/synthetic-dots/generate.py build      --out eval/synthetic-dots
    python eval/synthetic-dots/generate.py page-pngs  --out eval/synthetic-dots
    python eval/synthetic-dots/generate.py manifest   --out eval/synthetic-dots \\
        --render-dir eval/synthetic-dots/render --render-manifest <path> --interpreter "..."
    python eval/synthetic-dots/generate.py pilot-sets --out eval/synthetic-dots
    python eval/synthetic-dots/generate.py check      --out eval/synthetic-dots
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import fitz

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from km.common import mupdf  # noqa: E402  (after the sys.path insert)

#: The pack's pinned seed. It is the base of the per-document RENDER seed rule
#: (see ``scripts/oi433/build_synthetic_dots.sh``); nothing in the drawing path
#: is random, so it never touches the PDFs.
SEED = 20260919

#: Born-digital page raster DPI. Stated here so the manifest can quote it by key.
BORN_DIGITAL_DPI = 200

#: Pinned PDF trailer /ID and the Info-dict blanking — the T4 recipe
#: (``eval/tools/generate_t4_corpus.py:105-113, 382``), reused verbatim in shape.
_PDF_ID = "4B4D4F493433335359544845544943444F5453".ljust(64, "0")[:64]
_PDF_ID_ELEM = rb"(?:<[0-9A-Fa-f]*>|\((?:\\.|[^()\\])*\))"
_PDF_ID_RE = re.compile(rb"/ID\s*\[\s*" + _PDF_ID_ELEM + rb"\s*" + _PDF_ID_ELEM + rb"\s*\]")

#: Cyrillic-capable TTFs. The PDF base-14 fonts are Latin-1 only, so the RU half
#: cannot be drawn without these.
FONT_REGULAR = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
FONT_BOLD = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
FONT_R = "djr"
FONT_B = "djb"

PAGE_W, PAGE_H = 595.0, 842.0
MARGIN = 60.0


class PackBuildError(RuntimeError):
    """A build precondition failed (missing font, overflowing text, drift)."""


# --------------------------------------------------------------------------- data
#
# EVERY string that reaches a PDF, and every string that reaches a gold file,
# lives here. The builders below read from this dict and nothing else.

DATA: dict[str, dict[str, Any]] = {
    # ---------------------------------------------------------------- D1 (EN)
    "d1-duty-matrix-en": {
        "language": "en",
        "title": "Pump duty matrix — Line 4",
        "source_type": "techdoc",
        "targets": ["merged_table", "furniture"],
        "furniture": {
            "header": "TBC Utilities — Line 4 mechanical package",
            "footer": "Document TBC-L4-MECH-014 — uncontrolled when printed",
            "page_number_fmt": "Page {n} of {total}",
        },
        "table": {
            "caption": "Table 1. Duty and standby operating points, Line 4 transfer pumps.",
            "n_header_rows": 2,
            "columns": [
                "Unit",
                "Duty flow",
                "Duty head",
                "Standby flow",
                "Standby head",
                "Commissioned",
            ],
            "col_w": [72.0, 82.0, 72.0, 82.0, 72.0, 95.0],
            "grid": [
                [
                    {"text": "Unit", "colspan": 1, "rowspan": 2},
                    {"text": "Duty point", "colspan": 2, "rowspan": 1},
                    {"text": "Standby point", "colspan": 2, "rowspan": 1},
                    {"text": "Commissioned", "colspan": 1, "rowspan": 2},
                ],
                [
                    {"text": "Flow (m³/h)", "colspan": 1, "rowspan": 1},
                    {"text": "Head (m)", "colspan": 1, "rowspan": 1},
                    {"text": "Flow (m³/h)", "colspan": 1, "rowspan": 1},
                    {"text": "Head (m)", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "P-101", "colspan": 1, "rowspan": 1},
                    {"text": "48.0", "colspan": 1, "rowspan": 1},
                    {"text": "31.5", "colspan": 1, "rowspan": 1},
                    {"text": "22.0", "colspan": 1, "rowspan": 1},
                    {"text": "34.0", "colspan": 1, "rowspan": 1},
                    {"text": "2024-03-11", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "P-102", "colspan": 1, "rowspan": 1},
                    {"text": "51.5", "colspan": 1, "rowspan": 1},
                    {"text": "29.0", "colspan": 1, "rowspan": 1},
                    {"text": "24.5", "colspan": 1, "rowspan": 1},
                    {"text": "33.0", "colspan": 1, "rowspan": 1},
                    {"text": "2024-03-11", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "P-103", "colspan": 1, "rowspan": 1},
                    {"text": "46.5", "colspan": 1, "rowspan": 1},
                    {"text": "33.0", "colspan": 1, "rowspan": 1},
                    {"text": "20.5", "colspan": 1, "rowspan": 1},
                    {"text": "36.5", "colspan": 1, "rowspan": 1},
                    {"text": "2025-01-27", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "P-104", "colspan": 1, "rowspan": 1},
                    {"text": "53.0", "colspan": 1, "rowspan": 1},
                    {"text": "27.5", "colspan": 1, "rowspan": 1},
                    {"text": "26.0", "colspan": 1, "rowspan": 1},
                    {"text": "31.0", "colspan": 1, "rowspan": 1},
                    {"text": "2025-01-27", "colspan": 1, "rowspan": 1},
                ],
            ],
        },
        "facts": [
            {
                "entity": "P-101",
                "attribute": "duty flow",
                "value": "48.0",
                "unit": "m³/h",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "P-101",
                "attribute": "standby head",
                "value": "34.0",
                "unit": "m",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "P-102",
                "attribute": "standby flow",
                "value": "24.5",
                "unit": "m³/h",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "P-103",
                "attribute": "duty head",
                "value": "33.0",
                "unit": "m",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "P-104",
                "attribute": "standby head",
                "value": "31.0",
                "unit": "m",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "P-104",
                "attribute": "commissioned",
                "value": "2025-01-27",
                "unit": None,
                "recoverable_only_from": "rowspan",
            },
        ],
        "closing": "Values are as accepted at commissioning. A reading quoted without its "
        "spanning header (duty or standby) is not a fact about the unit.",
        "prose": [
            "The duty and standby operating points below are the accepted values from the",
            "Line 4 mechanical package. Each unit carries one duty point and one standby",
            "point; the two are distinguished ONLY by the spanning header above them.",
        ],
    },
    # ---------------------------------------------------------------- D2 (EN)
    "d2-references-en": {
        "language": "en",
        "title": "Annex C — Reference register",
        "source_type": "techdoc",
        "targets": ["dense_list", "furniture"],
        "furniture": {
            "header": "TBC Utilities — Line 4 mechanical package",
            "footer": "Annex C — reference register — uncontrolled when printed",
            "page_number_fmt": "Page {n} of {total}",
        },
        "entries_page1": [
            "1. Ashford, K. (2019). Centrifugal transfer pump acceptance testing. Rev 2, 14 pp.",
            "2. Беляев, П. С. (2020). Испытания насосов на стенде. Отчёт НИИ-14, 61 с.",
            "3. Carlisle, D. and Hughes, R. (2018). Vibration limits for packaged skids. ISO note 7.",
            "4. Данилова, М. А. (2021). Нормы кавитационного запаса. Сборник статей, с. 44–58.",
            "5. Eastman, J. (2017). Seal-plan selection for hot service. Maintenance Digest 4(2).",
            "6. Фомин, И. Р. (2022). Регламент виброконтроля. Инструкция ТБЦ-Л4-07.",
            "7. Gregory, A. (2016). NPSH margin in variable-speed service. Pump Review 31.",
            "8. Харитонов, В. (2019). Замеры расхода ультразвуковым методом. Метрология 9.",
            "9. Iverson, L. (2023). Commissioning records as evidence. Audit Practice 12(1).",
            "10. Ильина, Е. Д. (2018). Паспорт агрегата: требования. ГОСТ-обзор, 22 с.",
            "11. Jarrett, S. (2015). Bearing temperature trending. Reliability Notes 5.",
            "12. Кузнецов, А. А. (2024). Методика приёмки насосных агрегатов. ТБЦ, 38 с.",
        ],
        "entries_page2": [
            "13. Lindqvist, H. (2020). Shaft alignment tolerances revisited. Nordic Mech. 8.",
            "14. Морозова, Т. И. (2017). Анализ отказов уплотнений. Ремонт и сервис 3.",
            "15. Novak, P. (2021). Duty/standby changeover logic. Control Practice 19(4).",
            "16. Осипов, Г. Н. (2023). Энергоэффективность перекачки. Энергетика 2, с. 7–19.",
            "17. Petrusek, M. (2018). Strainer differential pressure limits. Fluids Note 11.",
            "18. Полякова, Н. В. (2016). Гидравлические расчёты трубопроводов. МЭИ, 144 с.",
            "19. Quintana, R. (2022). Acceptance of refurbished impellers. Rotating Eq. 27.",
            "20. Романов, С. Ю. (2019). Диагностика подшипников качения. Вибродиагностика 6.",
            "21. Stenberg, O. (2015). Field flow verification methods. Measurement 44(9).",
            "22. Тихонов, Д. А. (2021). Пусконаладочные работы: чек-лист. ТБЦ-Л4-09.",
            "23. Ueda, K. (2020). Cavitation damage classification. Wear Studies 18.",
            "24. Юрьев, К. П. (2024). Журнал наработки насосов. Внутренний отчёт, 12 с.",
        ],
        "prose": [
            "Entries are listed in register order. The register is reproduced in full; a",
            "missing entry is a transcription loss, not an editorial one.",
        ],
    },
    # ---------------------------------------------------------------- D3 (EN)
    "d3-figure-columns-en": {
        "language": "en",
        "title": "Line 4 air path — commissioning note",
        "source_type": "techdoc",
        "targets": ["figure_beside_text", "two_column", "formula", "furniture"],
        "furniture": {
            "header": "TBC Utilities — Line 4 commissioning note",
            "footer": "Commissioning note CN-L4-002 — uncontrolled when printed",
            "page_number_fmt": "Page {n} of {total}",
        },
        "figure": {
            "caption": "Figure 1. Cleanroom air path. Node labels are text; connections are strokes.",
            "nodes": [
                {"label": "AHU-1", "x": 62.0, "y": 150.0},
                {"label": "HEPA-A", "x": 62.0, "y": 240.0},
                {"label": "Room 4A", "x": 62.0, "y": 330.0},
                {"label": "Return", "x": 62.0, "y": 420.0},
            ],
            "edges": [["AHU-1", "HEPA-A"], ["HEPA-A", "Room 4A"], ["Room 4A", "Return"]],
            "node_w": 110.0,
            "node_h": 44.0,
        },
        "beside_text": [
            "The air path was balanced on 2025-02-04 with all terminal filters installed.",
            "AHU-1 delivers 4 200 m³/h at the design static pressure. The HEPA-A final "
            "filter was recorded at 118 Pa clean differential pressure, and Room 4A held "
            "12.5 Pa positive to the corridor throughout the four-hour hold.",
            "These three readings sit BESIDE the diagram, not inside it: an arm that "
            "transcribes the picture and drops the column has lost them.",
        ],
        "facts": [
            {
                "entity": "AHU-1",
                "attribute": "design air flow",
                "value": "4 200",
                "unit": "m³/h",
                "recoverable_only_from": "text beside the figure",
            },
            {
                "entity": "HEPA-A",
                "attribute": "clean differential pressure",
                "value": "118",
                "unit": "Pa",
                "recoverable_only_from": "text beside the figure",
            },
            {
                "entity": "Room 4A",
                "attribute": "room overpressure",
                "value": "12.5",
                "unit": "Pa",
                "recoverable_only_from": "text beside the figure",
            },
        ],
        "columns": [
            {
                "order": 1,
                "side": "left",
                "text": [
                    "C.1 Balancing method",
                    "",
                    "Each terminal was set with the branch damper at its commissioning "
                    "position and the readings taken after a ten-minute settling period. "
                    "The reference instrument was a calibrated hot-wire anemometer, "
                    "certificate CAL-2024-318.",
                    "",
                    "Readings were repeated three times per terminal and the median "
                    "recorded. No terminal required more than one re-set.",
                ],
            },
            {
                "order": 2,
                "side": "right",
                "text": [
                    "C.2 Acceptance",
                    "",
                    "A terminal is accepted when the measured flow is within 10 % of the "
                    "design flow and the room differential pressure stays positive for the "
                    "whole hold period.",
                    "",
                    "All four terminals of Room 4A were accepted on the first pass. The "
                    "witness signature sheet is held with the commissioning file.",
                ],
            },
        ],
        "formula": {
            "rendered": "Q = Cd · A · √(2 · Δp / ρ)",
            "latex": "Q = C_d \\cdot A \\cdot \\sqrt{2 \\Delta p / \\rho}",
            "legend": "where Q is volumetric flow, Cd the discharge coefficient, "
            "A the throat area, Δp the measured differential pressure and ρ the air density.",
        },
    },
    # ---------------------------------------------------------------- D4 (RU)
    "d4-matritsa-ru": {
        "language": "ru",
        "title": "Матрица режимов насосов — Линия 4",
        "source_type": "techdoc",
        "targets": ["merged_table", "furniture"],
        "furniture": {
            "header": "ТБЦ Инженерные системы — механический пакет Линии 4",
            "footer": "Документ ТБЦ-Л4-МЕХ-014 — при печати не контролируется",
            "page_number_fmt": "Стр. {n} из {total}",
        },
        "table": {
            "caption": "Таблица 1. Рабочая и резервная точки насосов перекачки, Линия 4.",
            "n_header_rows": 2,
            "columns": [
                "Агрегат",
                "Рабочий расход",
                "Рабочий напор",
                "Резервный расход",
                "Резервный напор",
                "Ввод в эксплуатацию",
            ],
            "col_w": [72.0, 82.0, 72.0, 82.0, 72.0, 95.0],
            "grid": [
                [
                    {"text": "Агрегат", "colspan": 1, "rowspan": 2},
                    {"text": "Рабочая точка", "colspan": 2, "rowspan": 1},
                    {"text": "Резервная точка", "colspan": 2, "rowspan": 1},
                    {"text": "Ввод в эксплуатацию", "colspan": 1, "rowspan": 2},
                ],
                [
                    {"text": "Расход (м³/ч)", "colspan": 1, "rowspan": 1},
                    {"text": "Напор (м)", "colspan": 1, "rowspan": 1},
                    {"text": "Расход (м³/ч)", "colspan": 1, "rowspan": 1},
                    {"text": "Напор (м)", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "Н-201", "colspan": 1, "rowspan": 1},
                    {"text": "44,5", "colspan": 1, "rowspan": 1},
                    {"text": "30,0", "colspan": 1, "rowspan": 1},
                    {"text": "19,5", "colspan": 1, "rowspan": 1},
                    {"text": "35,5", "colspan": 1, "rowspan": 1},
                    {"text": "11.03.2024", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "Н-202", "colspan": 1, "rowspan": 1},
                    {"text": "49,0", "colspan": 1, "rowspan": 1},
                    {"text": "28,5", "colspan": 1, "rowspan": 1},
                    {"text": "23,0", "colspan": 1, "rowspan": 1},
                    {"text": "32,5", "colspan": 1, "rowspan": 1},
                    {"text": "11.03.2024", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "Н-203", "colspan": 1, "rowspan": 1},
                    {"text": "47,5", "colspan": 1, "rowspan": 1},
                    {"text": "31,0", "colspan": 1, "rowspan": 1},
                    {"text": "21,0", "colspan": 1, "rowspan": 1},
                    {"text": "36,0", "colspan": 1, "rowspan": 1},
                    {"text": "27.01.2025", "colspan": 1, "rowspan": 1},
                ],
                [
                    {"text": "Н-204", "colspan": 1, "rowspan": 1},
                    {"text": "52,5", "colspan": 1, "rowspan": 1},
                    {"text": "26,5", "colspan": 1, "rowspan": 1},
                    {"text": "25,5", "colspan": 1, "rowspan": 1},
                    {"text": "30,5", "colspan": 1, "rowspan": 1},
                    {"text": "27.01.2025", "colspan": 1, "rowspan": 1},
                ],
            ],
        },
        "facts": [
            {
                "entity": "Н-201",
                "attribute": "рабочий расход",
                "value": "44,5",
                "unit": "м³/ч",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "Н-201",
                "attribute": "резервный напор",
                "value": "35,5",
                "unit": "м",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "Н-202",
                "attribute": "резервный расход",
                "value": "23,0",
                "unit": "м³/ч",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "Н-203",
                "attribute": "рабочий напор",
                "value": "31,0",
                "unit": "м",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "Н-204",
                "attribute": "резервный напор",
                "value": "30,5",
                "unit": "м",
                "recoverable_only_from": "colspan",
            },
            {
                "entity": "Н-204",
                "attribute": "ввод в эксплуатацию",
                "value": "27.01.2025",
                "unit": None,
                "recoverable_only_from": "rowspan",
            },
        ],
        "closing": "Значения приведены по состоянию на приёмку. Показание, приведённое без "
        "объединённого заголовка (рабочая или резервная точка), фактом об агрегате не является.",
        "prose": [
            "Ниже приведены принятые рабочие и резервные точки агрегатов механического",
            "пакета Линии 4. У каждого агрегата одна рабочая и одна резервная точка;",
            "различить их можно ТОЛЬКО по объединённому заголовку над столбцами.",
        ],
    },
    # ---------------------------------------------------------------- D5 (RU)
    "d5-spisok-ru": {
        "language": "ru",
        "title": "Приложение В — реестр источников",
        "source_type": "techdoc",
        "targets": ["dense_list", "furniture"],
        "furniture": {
            "header": "ТБЦ Инженерные системы — механический пакет Линии 4",
            "footer": "Приложение В — реестр источников — при печати не контролируется",
            "page_number_fmt": "Стр. {n} из {total}",
        },
        "entries_page1": [
            "1. Абрамов, В. И. (2019). Приёмочные испытания центробежных насосов. Рев. 2, 14 с.",
            "2. Baker, T. (2020). Pump test-bed instrumentation. Fluid Handling 22(3).",
            "3. Воронин, А. С. (2018). Пределы вибрации блочных установок. Заметка ISO 7.",
            "4. Dutton, M. (2021). NPSH margin tables for hot service. Pump Review 33.",
            "5. Егорова, Л. П. (2017). Выбор системы уплотнений. Сервис и ремонт 4(2).",
            "6. Foster, R. (2022). Vibration monitoring procedures. Instruction TBC-L4-07.",
            "7. Гаврилов, Н. Н. (2016). Кавитационный запас при переменной частоте. Насосы 31.",
            "8. Hollis, P. (2019). Ultrasonic flow measurement in field service. Metrology 9.",
            "9. Дмитриева, О. В. (2023). Пусконаладочные записи как доказательство. Аудит 12(1).",
            "10. Ingram, S. (2018). Equipment datasheet requirements. Standards Digest, 22 pp.",
            "11. Жуков, Р. А. (2015). Тренд температуры подшипников. Надёжность 5.",
            "12. Kowalski, A. (2024). Acceptance method for pump units. TBC, 38 pp.",
        ],
        "entries_page2": [
            "13. Зайцев, М. Ю. (2020). Допуски центровки валов. Механика Севера 8.",
            "14. Larsen, E. (2017). Seal failure analysis. Maintenance Practice 3.",
            "15. Иванова, С. К. (2021). Логика переключения рабочий/резерв. Автоматика 19(4).",
            "16. Marchetti, G. (2023). Energy efficiency of transfer duties. Energy 2, pp. 7–19.",
            "17. Кириллов, Д. Е. (2018). Перепад давления на фильтрах. Заметка по гидравлике 11.",
            "18. Nyberg, H. (2016). Pipeline hydraulic calculations. MEI Press, 144 pp.",
            "19. Лебедев, П. П. (2022). Приёмка восстановленных рабочих колёс. Роторное об. 27.",
            "20. Ortega, J. (2019). Rolling-bearing diagnostics. Vibration Diagnostics 6.",
            "21. Мельников, А. Ф. (2015). Полевая проверка расхода. Измерения 44(9).",
            "22. Pavlík, J. (2021). Commissioning checklist. TBC-L4-09.",
            "23. Никитина, Г. Л. (2020). Классификация кавитационных повреждений. Износ 18.",
            "24. Розенберг, К. П. (2024). Журнал наработки насосов. Внутренний отчёт, 12 с.",
        ],
        "prose": [
            "Записи приведены в порядке реестра. Реестр воспроизведён полностью;",
            "отсутствующая запись — потеря при распознавании, а не редакторская правка.",
        ],
    },
    # ---------------------------------------------------------------- D6 (RU)
    "d6-shema-ru": {
        "language": "ru",
        "title": "Схема воздушного тракта Линии 4 — пусконаладочная записка",
        "source_type": "techdoc",
        "targets": ["figure_beside_text", "two_column", "formula", "furniture"],
        "furniture": {
            "header": "ТБЦ Инженерные системы — пусконаладочная записка Линии 4",
            "footer": "Записка ПНР-Л4-002 — при печати не контролируется",
            "page_number_fmt": "Стр. {n} из {total}",
        },
        "figure": {
            "caption": "Рисунок 1. Воздушный тракт чистого помещения. Подписи узлов — текст, связи — линии.",
            "nodes": [
                {"label": "ПВУ-1", "x": 62.0, "y": 150.0},
                {"label": "ХЕПА-А", "x": 62.0, "y": 240.0},
                {"label": "Пом. 4А", "x": 62.0, "y": 330.0},
                {"label": "Возврат", "x": 62.0, "y": 420.0},
            ],
            "edges": [["ПВУ-1", "ХЕПА-А"], ["ХЕПА-А", "Пом. 4А"], ["Пом. 4А", "Возврат"]],
            "node_w": 110.0,
            "node_h": 44.0,
        },
        "beside_text": [
            "Тракт отбалансирован 04.02.2025 при полностью установленных концевых фильтрах.",
            "ПВУ-1 подаёт 4 200 м³/ч при проектном статическом давлении. Чистый перепад на "
            "фильтре ХЕПА-А зафиксирован 118 Па, а в помещении 4А всё время четырёхчасовой "
            "выдержки держалось избыточное давление 12,5 Па относительно коридора.",
            "Эти три значения стоят РЯДОМ со схемой, а не внутри неё: арм, распознавший "
            "рисунок и потерявший колонку, потерял и их.",
        ],
        "facts": [
            {
                "entity": "ПВУ-1",
                "attribute": "проектный расход воздуха",
                "value": "4 200",
                "unit": "м³/ч",
                "recoverable_only_from": "text beside the figure",
            },
            {
                "entity": "ХЕПА-А",
                "attribute": "чистый перепад давления",
                "value": "118",
                "unit": "Па",
                "recoverable_only_from": "text beside the figure",
            },
            {
                "entity": "Пом. 4А",
                "attribute": "избыточное давление",
                "value": "12,5",
                "unit": "Па",
                "recoverable_only_from": "text beside the figure",
            },
        ],
        "columns": [
            {
                "order": 1,
                "side": "left",
                "text": [
                    "В.1 Методика балансировки",
                    "",
                    "Каждый концевой элемент выставлялся заслонкой в пусконаладочное "
                    "положение, показания снимались после десятиминутной выдержки. "
                    "Эталонный прибор — поверенный термоанемометр, свидетельство "
                    "CAL-2024-318.",
                    "",
                    "Измерения повторялись трижды на каждом элементе, записывалась "
                    "медиана. Повторная настройка потребовалась не более одного раза.",
                ],
            },
            {
                "order": 2,
                "side": "right",
                "text": [
                    "В.2 Приёмка",
                    "",
                    "Элемент принимается, если измеренный расход отличается от "
                    "проектного не более чем на 10 % и избыточное давление в помещении "
                    "остаётся положительным всю выдержку.",
                    "",
                    "Все четыре элемента помещения 4А приняты с первого раза. Лист "
                    "подписей свидетелей хранится в пусконаладочном деле.",
                ],
            },
        ],
        "formula": {
            "rendered": "Q = Cd · A · √(2 · Δp / ρ)",
            "latex": "Q = C_d \\cdot A \\cdot \\sqrt{2 \\Delta p / \\rho}",
            "legend": "где Q — объёмный расход, Cd — коэффициент расхода, A — площадь "
            "горловины, Δp — измеренный перепад давления, ρ — плотность воздуха.",
        },
    },
}

#: Where the page images live for a consumer of the page sets. The page-set rows carry
#: ABSOLUTE paths (`pilot.py` opens `row["image_path"]` directly), so the root is pinned to
#: the canonical checkout rather than to whatever worktree generated the file; a lane
#: regenerates with `--image-root <its checkout>`. The value used is recorded in
#: `pilot-manifest.json`.
PILOT_IMAGE_ROOT_DEFAULT = "/home/user/source/agentkm"

#: The pack's weakness classes mapped onto the `layout_class` vocabulary the bake-off page
#: sets already use (`eval/packs/ocr-bakeoff/pilot/*.jsonl`: table / dense_plain / sparse /
#: figure_heavy / multi_column). Highest-priority match on the page wins; `furniture` and
#: `formula` are carried in the row's own `weakness_classes` key instead, because neither
#: is a layout_class in that vocabulary.
LAYOUT_CLASS_PRIORITY = (
    ("merged_table", "table"),
    ("dense_list", "dense_plain"),
    ("figure_beside_text", "figure_heavy"),
    ("two_column", "multi_column"),
)

#: The weakness classes this pack targets, with the citation each one rests on.
#: Quoted in the README and in the manifest; never re-typed in either place.
WEAKNESS_CITATIONS = {
    "merged_table": "PREREG-oi11 §5.8 / D-IMPL-229 T4 C2: 0/24 recall, TOTAL loss — "
    "`rows_to_gfm` collapses colspan/rowspan and destroys column semantics",
    "dense_list": "PREREG-oi11 §5.9 (ii) / OI-258: a clean light-tier dense reference page "
    "lost ~8 interleaved entries at ocr_conf 0.995, with no runaway and no near-blank flag; "
    "§5.9 (ii)'s (c) is REFERENCE-BLOCKED because every silver transcript is a single line",
    "figure_beside_text": "PREREG-oi11 §2a / §6 and D-IMPL-18: a `Picture` element re-routes "
    "the WHOLE page to km-ocr, so text beside a diagram is transcribed by the incumbent even "
    "on the hybrid arm; CLAUDE.md's chart guard and furniture withholds act on figure text",
    "two_column": "PREREG-oi11 §5.5 / OI-256: multi-column pages with running furniture; "
    "the incumbent emits no block structure at all, so reading order is report-only by construction",
    "formula": "km.ingest.ocr.DOTS_LAYOUT_PROMPT category `Formula` (LaTeX) — the incumbent "
    "prompt asks for no such category",
    "furniture": "PREREG-oi11 §5.5 furniture filter (Rev 2.1 MAJOR 2) and "
    "DOTS_LAYOUT_PROMPT categories `Page-header` / `Page-footer`",
}

#: Weakness classes this pack deliberately does NOT carry, and why. They are named so a
#: reader of `manifest.json` does not go looking for a document that covers them.
WEAKNESS_NOT_TARGETED = {
    "near_blank": "OI-257 / PREREG-oi11 §5.9 (i) abstention-vs-recall is a question about "
    "REAL degraded scans (16 pages, 12 with recoverable content); a synthetic page that is "
    "legible by construction cannot pose it, so no document here targets it.",
    "chart_axis_ladder": "CLAUDE.md's chart guard keys on a run of >= 3 bare unit-less "
    "number lines in a TRANSCRIBED chart; the figures here are stroked schematics with "
    "labels, not plotted axes (no matplotlib in agentkm's uv.lock-governed .venv).",
}


# ------------------------------------------------------------------- primitives


def _require_fonts() -> None:
    for path in (FONT_REGULAR, FONT_BOLD):
        if not path.is_file():
            raise PackBuildError(f"required font missing: {path} (install fonts-dejavu-core)")


def _new_page(doc: fitz.Document) -> fitz.Page:
    page = mupdf.doc_new_page(doc, width=PAGE_W, height=PAGE_H)
    page.insert_font(fontname=FONT_R, fontfile=str(FONT_REGULAR))
    page.insert_font(fontname=FONT_B, fontfile=str(FONT_BOLD))
    return page


def _text(page: fitz.Page, x: float, y: float, s: str, size: float, bold: bool = False) -> None:
    page.insert_text((x, y), s, fontsize=size, fontname=FONT_B if bold else FONT_R)


def _furniture(page: fitz.Page, spec: dict[str, Any], n: int, total: int) -> dict[str, Any]:
    """Running header, footer and page number. Returns the declared strings."""
    number = str(spec["page_number_fmt"]).format(n=n, total=total)
    _text(page, MARGIN, 40.0, str(spec["header"]), 8.5)
    page.draw_line(
        fitz.Point(MARGIN, 48.0), fitz.Point(PAGE_W - MARGIN, 48.0), color=(0, 0, 0), width=0.6
    )
    page.draw_line(
        fitz.Point(MARGIN, 786.0), fitz.Point(PAGE_W - MARGIN, 786.0), color=(0, 0, 0), width=0.6
    )
    _text(page, MARGIN, 800.0, str(spec["footer"]), 8.0)
    _text(page, PAGE_W - MARGIN - 80.0, 800.0, number, 8.0)
    return {"header": spec["header"], "footer": spec["footer"], "page_number": number}


def _draw_table(
    page: fitz.Page, x0: float, y0: float, col_w: list[float], grid: list[list[dict]], n_header: int
) -> tuple[list[float], list[dict]]:
    """Draw a span-aware grid. Returns (bbox, per-cell declared boxes)."""
    n_cols = len(col_w)
    xs = [x0]
    for w in col_w:
        xs.append(xs[-1] + w)
    header_h, body_h = 30.0, 24.0
    row_h = [header_h if r < n_header else body_h for r in range(len(grid))]
    ys = [y0]
    for h in row_h:
        ys.append(ys[-1] + h)

    occupied = [[False] * n_cols for _ in grid]
    boxes: list[dict] = []
    for r, row in enumerate(grid):
        c = 0
        for cell in row:
            while c < n_cols and occupied[r][c]:
                c += 1
            if c >= n_cols:
                raise PackBuildError(f"table row {r} overflows {n_cols} columns")
            cs, rs = int(cell["colspan"]), int(cell["rowspan"])
            if c + cs > n_cols or r + rs > len(grid):
                raise PackBuildError(f"cell {cell['text']!r} spans outside the grid")
            for rr in range(r, r + rs):
                for cc in range(c, c + cs):
                    occupied[rr][cc] = True
            rect = fitz.Rect(xs[c], ys[r], xs[c + cs], ys[r + rs])
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            bold = r < n_header
            size = 8.5 if bold else 9.0
            lines = textwrap.wrap(str(cell["text"]), width=max(8, int((rect.width - 8) / 4.6))) or [
                ""
            ]
            first_y = rect.y0 + rect.height / 2 - (len(lines) - 1) * 5.0 + 3.0
            for i, line in enumerate(lines):
                _text(page, rect.x0 + 4.0, first_y + i * 10.0, line, size, bold=bold)
            boxes.append(
                {
                    "row": r,
                    "col": c,
                    "text": cell["text"],
                    "colspan": cs,
                    "rowspan": rs,
                    "bbox_pt": [round(v, 2) for v in (rect.x0, rect.y0, rect.x1, rect.y1)],
                }
            )
            c += cs
    for r in range(len(grid)):
        if not all(occupied[r]):
            raise PackBuildError(f"table row {r} has unfilled columns")
    return [x0, y0, xs[-1], ys[-1]], boxes


def _draw_entries(page: fitz.Page, x0: float, y0: float, entries: list[str]) -> float:
    """Dense list: one entry per logical item, wrapped, 11 pt leading, 8.5 pt type."""
    y = y0
    for entry in entries:
        for i, line in enumerate(textwrap.wrap(entry, width=96)):
            _text(page, x0 + (0.0 if i == 0 else 12.0), y, line, 8.5)
            y += 11.0
        y += 1.5
        if y > 770.0:
            raise PackBuildError("dense list overflowed the page")
    return y


def _draw_figure(page: fitz.Page, spec: dict[str, Any]) -> list[float]:
    """Boxes + arrows, strokes only (no raster). Returns the figure bbox."""
    w, h = float(spec["node_w"]), float(spec["node_h"])
    rects: dict[str, fitz.Rect] = {}
    for node in spec["nodes"]:
        rect = fitz.Rect(node["x"], node["y"], node["x"] + w, node["y"] + h)
        rects[str(node["label"])] = rect
        page.draw_rect(rect, color=(0, 0, 0), width=1.3)
        _text(page, rect.x0 + 10.0, rect.y0 + 27.0, str(node["label"]), 10.5)
    for src, dst in spec["edges"]:
        a, b = rects[src], rects[dst]
        p0 = fitz.Point(a.x0 + w / 2, a.y1)
        p1 = fitz.Point(b.x0 + w / 2, b.y0)
        page.draw_line(p0, p1, color=(0, 0, 0), width=1.3)
        page.draw_line(p1, fitz.Point(p1.x - 4.0, p1.y - 8.0), color=(0, 0, 0), width=1.3)
        page.draw_line(p1, fitz.Point(p1.x + 4.0, p1.y - 8.0), color=(0, 0, 0), width=1.3)
    xs = [r.x0 for r in rects.values()] + [r.x1 for r in rects.values()]
    ys = [r.y0 for r in rects.values()] + [r.y1 for r in rects.values()]
    return [round(min(xs), 2), round(min(ys), 2), round(max(xs), 2), round(max(ys), 2)]


def _textbox(page: fitz.Page, rect: fitz.Rect, text: str, size: float) -> None:
    left = mupdf.page_insert_textbox(
        page, rect, text, fontsize=size, fontname=FONT_R, lineheight=1.25
    )
    if left < 0:
        raise PackBuildError(f"text overflowed its rect {rect} (shortfall {left:.1f})")


def _pin_pdf_bytes(doc: fitz.Document, *, title: str) -> bytes:
    # The two DejaVu faces are ~700 kB each unsubsetted and are embedded on every
    # page; subsetting is what keeps a six-document pack small. It is deterministic
    # (the glyph set is a pure function of the drawn text) — `check` proves it.
    doc.subset_fonts(verbose=False)
    doc.del_xml_metadata()
    doc.set_metadata(
        {
            "producer": "km synthetic dots pack (OI-433)",
            "format": "PDF 1.7",
            "encryption": None,
            "author": "km synthetic dots pack (OI-433)",
            "modDate": "",
            "keywords": "",
            "title": title,
            "creationDate": "",
            "creator": "km synthetic dots pack (OI-433)",
            "subject": "",
            "trapped": "",
        }
    )
    raw = doc.tobytes(garbage=4, deflate=True)
    matches = list(_PDF_ID_RE.finditer(raw))
    if not matches:
        raise PackBuildError("no /ID array in the PyMuPDF output — cannot pin the PDF")
    last = matches[-1]
    replacement = b"/ID[<" + _PDF_ID[:32].encode() + b"><" + _PDF_ID[32:].encode() + b">]"
    return raw[: last.start()] + replacement + raw[last.end() :]


# ---------------------------------------------------------------- the documents


def _build_table_doc(name: str) -> tuple[bytes, dict]:
    spec = DATA[name]
    table = spec["table"]
    doc = fitz.open()
    page = _new_page(doc)
    furniture = _furniture(page, spec["furniture"], 1, 1)
    _text(page, MARGIN, 80.0, str(spec["title"]), 14.0, bold=True)
    y = 110.0
    for line in spec["prose"]:
        _text(page, MARGIN, y, line, 9.5)
        y += 13.0
    y += 12.0
    _text(page, MARGIN, y, str(table["caption"]), 9.0, bold=True)
    bbox, cells = _draw_table(
        page,
        MARGIN,
        y + 12.0,
        list(table["col_w"]),
        list(table["grid"]),
        int(table["n_header_rows"]),
    )
    _textbox(
        page,
        fitz.Rect(MARGIN, bbox[3] + 18.0, PAGE_W - MARGIN, bbox[3] + 70.0),
        str(spec["closing"]),
        9.5,
    )
    gold = {
        "doc": name,
        "language": spec["language"],
        "source_type": spec["source_type"],
        "page_count": 1,
        "pages": [
            {
                "page": 1,
                "targets": list(spec["targets"]),
                "furniture": furniture,
                "table": {
                    "caption": table["caption"],
                    "n_header_rows": table["n_header_rows"],
                    "column_semantics": list(table["columns"]),
                    "grid": [[dict(c) for c in row] for row in table["grid"]],
                    "merged_cells": [c for c in cells if c["colspan"] > 1 or c["rowspan"] > 1],
                    "cells": cells,
                    "bbox_pt": [round(v, 2) for v in bbox],
                },
                "closing": spec["closing"],
                "facts": [dict(f) for f in spec["facts"]],
            }
        ],
    }
    return _pin_pdf_bytes(doc, title=str(spec["title"])), gold


def _build_list_doc(name: str) -> tuple[bytes, dict]:
    spec = DATA[name]
    doc = fitz.open()
    pages_gold = []
    for n, key in ((1, "entries_page1"), (2, "entries_page2")):
        page = _new_page(doc)
        furniture = _furniture(page, spec["furniture"], n, 2)
        y = 80.0
        if n == 1:
            _text(page, MARGIN, y, str(spec["title"]), 14.0, bold=True)
            y += 22.0
            for line in spec["prose"]:
                _text(page, MARGIN, y, line, 9.5)
                y += 13.0
            y += 10.0
        else:
            _text(page, MARGIN, y, str(spec["title"]) + " (cont.)", 12.0, bold=True)
            y += 20.0
        entries = list(spec[key])
        _draw_entries(page, MARGIN, y, entries)
        pages_gold.append(
            {
                "page": n,
                "targets": list(spec["targets"]),
                "furniture": furniture,
                "list_entries": entries,
                "list_entry_count": len(entries),
                "facts": [],
            }
        )
    gold = {
        "doc": name,
        "language": spec["language"],
        "source_type": spec["source_type"],
        "page_count": 2,
        "list_entry_count_total": len(spec["entries_page1"]) + len(spec["entries_page2"]),
        "pages": pages_gold,
    }
    return _pin_pdf_bytes(doc, title=str(spec["title"])), gold


def _build_figure_doc(name: str) -> tuple[bytes, dict]:
    spec = DATA[name]
    doc = fitz.open()

    # --- page 1: the diagram on the left, the numeric facts in the right column
    page = _new_page(doc)
    furniture1 = _furniture(page, spec["furniture"], 1, 2)
    _text(page, MARGIN, 80.0, str(spec["title"]), 13.0, bold=True)
    fig_bbox = _draw_figure(page, spec["figure"])
    _text(page, MARGIN, fig_bbox[3] + 18.0, "", 9.0)
    _textbox(
        page,
        fitz.Rect(MARGIN, fig_bbox[3] + 10.0, 300.0, fig_bbox[3] + 60.0),
        str(spec["figure"]["caption"]),
        8.5,
    )
    beside_rect = fitz.Rect(320.0, 140.0, PAGE_W - MARGIN, 520.0)
    _textbox(page, beside_rect, "\n\n".join(spec["beside_text"]), 9.5)

    # --- page 2: two columns + a formula block
    page2 = _new_page(doc)
    furniture2 = _furniture(page2, spec["furniture"], 2, 2)
    col_rects = {
        "left": fitz.Rect(MARGIN, 80.0, 290.0, 470.0),
        "right": fitz.Rect(315.0, 80.0, PAGE_W - MARGIN, 470.0),
    }
    page2.draw_line(
        fitz.Point(302.0, 80.0), fitz.Point(302.0, 470.0), color=(0.45, 0.45, 0.45), width=0.5
    )
    columns_gold = []
    for col in spec["columns"]:
        rect = col_rects[str(col["side"])]
        _textbox(page2, rect, "\n\n".join([t for t in col["text"] if t]), 9.0)
        columns_gold.append(
            {
                "order": col["order"],
                "side": col["side"],
                "bbox_pt": [round(v, 2) for v in (rect.x0, rect.y0, rect.x1, rect.y1)],
                "first_line": col["text"][0],
                "last_line": col["text"][-1],
                "paragraphs": [t for t in col["text"] if t],
            }
        )
    formula = spec["formula"]
    frect = fitz.Rect(MARGIN, 500.0, PAGE_W - MARGIN, 585.0)
    page2.draw_rect(frect, color=(0.3, 0.3, 0.3), width=0.6)
    _text(page2, MARGIN + 14.0, 528.0, str(formula["rendered"]), 13.0)
    _textbox(
        page2,
        fitz.Rect(MARGIN + 14.0, 538.0, PAGE_W - MARGIN - 14.0, 581.0),
        str(formula["legend"]),
        8.5,
    )

    gold = {
        "doc": name,
        "language": spec["language"],
        "source_type": spec["source_type"],
        "page_count": 2,
        "pages": [
            {
                "page": 1,
                "targets": ["figure_beside_text", "furniture"],
                "furniture": furniture1,
                "figure": {
                    "caption": spec["figure"]["caption"],
                    "bbox_pt": fig_bbox,
                    "bbox_convention": "PDF user space, PyMuPDF orientation: origin TOP-LEFT, "
                    "y increasing downward, units = points, page 595.0 x 842.0",
                    "node_labels": [n["label"] for n in spec["figure"]["nodes"]],
                    "edges": [list(e) for e in spec["figure"]["edges"]],
                    "is_vector_strokes_only": True,
                },
                "beside_text_paragraphs": list(spec["beside_text"]),
                "beside_text_bbox_pt": [
                    round(v, 2)
                    for v in (beside_rect.x0, beside_rect.y0, beside_rect.x1, beside_rect.y1)
                ],
                "facts": [dict(f) for f in spec["facts"]],
            },
            {
                "page": 2,
                "targets": ["two_column", "formula", "furniture"],
                "furniture": furniture2,
                "columns": columns_gold,
                "reading_order": [c["order"] for c in columns_gold],
                "formulas": [dict(formula)],
                "facts": [],
            },
        ],
    }
    return _pin_pdf_bytes(doc, title=str(spec["title"])), gold


BUILDERS = {
    "d1-duty-matrix-en": _build_table_doc,
    "d2-references-en": _build_list_doc,
    "d3-figure-columns-en": _build_figure_doc,
    "d4-matritsa-ru": _build_table_doc,
    "d5-spisok-ru": _build_list_doc,
    "d6-shema-ru": _build_figure_doc,
}


def build_all() -> dict[str, tuple[bytes, dict]]:
    """Every document, in memory. Pure: same inputs, same bytes."""
    _require_fonts()
    return {name: BUILDERS[name](name) for name in sorted(BUILDERS)}


# ------------------------------------------------------------------ subcommands


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")


def cmd_build(out: Path) -> int:
    (out / "corpus").mkdir(parents=True, exist_ok=True)
    (out / "gold").mkdir(parents=True, exist_ok=True)
    for name, (pdf, gold) in build_all().items():
        gold = dict(gold, sha256=sha256_bytes(pdf), pdf=f"eval/synthetic-dots/corpus/{name}.pdf")
        (out / "corpus" / f"{name}.pdf").write_bytes(pdf)
        (out / "gold" / f"{name}.json").write_bytes(_json_bytes(gold))
        print(f"[build] {name}.pdf {len(pdf)} bytes sha256={gold['sha256']}")
    return 0


def cmd_page_pngs(out: Path) -> int:
    """Born-digital page rasters, through the typed PyMuPDF façade."""
    base = out / "pages-born-digital"
    for name in sorted(BUILDERS):
        pdf_path = out / "corpus" / f"{name}.pdf"
        if not pdf_path.is_file():
            raise PackBuildError(f"{pdf_path} missing — run `build` first")
        dest = base / name
        dest.mkdir(parents=True, exist_ok=True)
        with fitz.open(pdf_path) as doc:
            for i, page in enumerate(doc, start=1):
                pix = mupdf.page_pixmap(page, dpi=BORN_DIGITAL_DPI)
                (dest / f"{i}.png").write_bytes(pix.tobytes("png"))
                print(f"[page-pngs] {name}/{i}.png {dest / f'{i}.png'}")
    return 0


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def cmd_manifest(
    out: Path, render_manifest: Path | None, interpreter: str, netns: str, renderer_note: str
) -> int:
    gen_path = Path(__file__).resolve()
    docs = []
    render_rows: dict[str, Any] = {}
    if render_manifest is not None and render_manifest.is_file():
        rows = json.loads(render_manifest.read_text(encoding="utf-8"))
        entries = rows.get("documents", rows) if isinstance(rows, dict) else rows
        if isinstance(entries, dict):
            render_rows = entries
        else:
            render_rows = {str(r.get("source_basename", "")).rsplit(".", 1)[0]: r for r in entries}

    for name in sorted(BUILDERS):
        spec = DATA[name]
        pdf_path = out / "corpus" / f"{name}.pdf"
        gold_path = out / "gold" / f"{name}.json"
        gold = json.loads(gold_path.read_text(encoding="utf-8"))
        targets = sorted({t for p in gold["pages"] for t in p["targets"]})
        born = sorted((out / "pages-born-digital" / name).glob("*.png"), key=lambda p: int(p.stem))
        scanned = sorted((out / "render" / "pages" / name).glob("*.png"), key=lambda p: int(p.stem))
        rrow = render_rows.get(name, {})
        docs.append(
            {
                "doc": name,
                "language": spec["language"],
                "source_type": spec["source_type"],
                "pdf": {
                    "path": f"eval/synthetic-dots/corpus/{name}.pdf",
                    "sha256": sha256_file(pdf_path),
                    "bytes": pdf_path.stat().st_size,
                },
                "gold": {
                    "path": f"eval/synthetic-dots/gold/{name}.json",
                    "sha256": sha256_file(gold_path),
                },
                "page_count": gold["page_count"],
                "weakness_classes": targets,
                "per_page_targets": {str(p["page"]): list(p["targets"]) for p in gold["pages"]},
                "born_digital_pages": [
                    {
                        "page": int(p.stem),
                        "path": str(p.relative_to(REPO_ROOT)),
                        "sha256": sha256_file(p),
                        "bytes": p.stat().st_size,
                    }
                    for p in born
                ],
                "scan_sim_pages": [
                    {
                        "page": int(p.stem),
                        "path": str(p.relative_to(REPO_ROOT)),
                        "sha256": sha256_file(p),
                        "bytes": p.stat().st_size,
                    }
                    for p in scanned
                ],
                "render": {
                    "seed": rrow.get("seed"),
                    "tier_requested": "light",
                    "tier_applied": rrow.get("degradation_tier") or rrow.get("tier"),
                    "dpi": rrow.get("dpi"),
                    "pages_emitted": rrow.get("pages_emitted"),
                    "read_from": "eval/synthetic-dots/render/scan-manifest.json",
                },
            }
        )

    manifest = {
        "pack": "synthetic-dots",
        "item": "OI-433",
        "owner_request_utc_date": "2026-09-19",
        "trust_label": "synthetic",
        "report_only": True,
        "report_only_basis": "D-IMPL-278 decision 1 — a diagnostic is not a gate: no bar, no "
        "threshold, no verdict rule, no km.strata_gates row, never pooled with the OI-11 packs.",
        "generator": {
            "path": "eval/synthetic-dots/generate.py",
            "sha256": sha256_file(gen_path),
            "commit": _git("rev-parse", "HEAD"),
            "seed": SEED,
            "seed_role": "the base of the per-document RENDER seed rule only; the drawing path "
            "uses no randomness at all",
            "interpreter_agentkm": f"Python {sys.version.split()[0]}",
        },
        "born_digital_raster": {
            "dpi": BORN_DIGITAL_DPI,
            "tool": "km.common.mupdf.page_pixmap (the typed PyMuPDF façade)",
        },
        "scan_sim_render": {
            "tool": "eval/tools/render_scan_sim.py",
            "tool_sha256": sha256_file(REPO_ROOT / "eval/tools/render_scan_sim.py"),
            "interpreter": interpreter,
            "netns": netns,
            "note": renderer_note,
            "byproducts": "render/<doc>.pdf (the reassembled degraded PDF) and "
            "render/transcripts/ (the renderer's pdftotext dump of the SOURCE pages) are "
            "renderer BY-PRODUCTS, kept for reproducibility only. Neither is a reference: "
            "the OCR substrate is render/pages/<doc>/<n>.png, and the gold is the declared "
            "structure in gold/, never text parsed back out of a PDF.",
            "seed_rule": "per document, the smallest integer >= SEED for which "
            "render_scan_sim.assign_tier(<the file's STEM — the key the renderer uses>, seed) "
            "== 'light'; the tier the renderer ACTUALLY applied is read back from its own "
            "scan-manifest.json and recorded per document as tier_applied.",
        },
        "page_sets": {
            "manifest": "eval/synthetic-dots/pilot-manifest.json",
            "note": "written by `generate.py pilot-sets` AFTER this file and carrying its "
            "own shas, so it is not hashed here (it would be circular).",
        },
        "weakness_citations": WEAKNESS_CITATIONS,
        "weakness_not_targeted": WEAKNESS_NOT_TARGETED,
        "documents": docs,
    }
    (out / "manifest.json").write_bytes(_json_bytes(manifest))
    print(f"[manifest] wrote {out / 'manifest.json'}")
    return 0


def _layout_class(targets: list[str]) -> str:
    for target, layout in LAYOUT_CLASS_PRIORITY:
        if target in targets:
            return layout
    return "sparse"


def cmd_pilot_sets(out: Path, image_root: str) -> int:
    """Write the pack's OWN page sets + their manifest, in the pilot's row schema.

    TWO sets, one per substrate, because ``pilot.py`` names a set by its jsonl STEM and
    refuses a set whose sha moved — so the manifest keys here are the stems. This file is
    NOT `eval/packs/ocr-bakeoff/pilot/manifest.json`: that one is the PINNED OI-11 artefact
    and nothing here may move it (see README, next-session step 2).
    """
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    root = image_root.rstrip("/")
    sets: dict[str, Any] = {}
    for set_name, pages_key, tier_of in (
        ("pilot-set-born-digital", "born_digital_pages", lambda row: "born_digital"),
        ("pilot-set-scan-sim", "scan_sim_pages", lambda row: row["render"]["tier_applied"]),
    ):
        rows = []
        for doc in manifest["documents"]:
            lang = doc["language"]
            doc_sha = doc["pdf"]["sha256"]
            tag = "bd" if pages_key == "born_digital_pages" else "ss"
            for page in doc[pages_key]:
                n = int(page["page"])
                targets = doc["per_page_targets"][str(n)]
                rows.append(
                    {
                        "detected_language": lang,
                        "filename": f"{doc['doc']}.pdf",
                        "image_path": f"{root}/{page['path']}",
                        "image_sha256": page["sha256"],
                        "in_scored_sample": False,
                        "language": lang,
                        "layout_class": _layout_class(targets),
                        "pack": "synthetic-dots",
                        "page": n,
                        # doc sha + substrate tag: the two substrates are the SAME document,
                        # and `pilot.py` dedupes a --pages union by page_id.
                        "page_id": f"{doc_sha[:12]}-{tag}-{n:04d}",
                        "quality_tier": "clean",
                        "sha256": doc_sha,
                        "substrate": f"synthetic_{lang}",
                        "tier": tier_of(doc),
                        "weakness_classes": targets,
                    }
                )
        rows.sort(key=lambda r: (r["filename"], r["page"]))
        path = out / f"{set_name}.jsonl"
        body = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
        path.write_text(body, encoding="utf-8")
        sets[set_name] = {
            "by_language": _counts(rows, "language"),
            "by_layout_class": _counts(rows, "layout_class"),
            "by_substrate": _counts(rows, "substrate"),
            "by_tier": _counts(rows, "tier"),
            "n": len(rows),
            "pages_jsonl": f"eval/synthetic-dots/{set_name}.jsonl",
            "scored_pages": 0,
            "sha256": sha256_file(path),
        }
        print(f"[pilot-sets] {set_name}: n={len(rows)} sha256={sets[set_name]['sha256']}")

    (out / "pilot-manifest.json").write_bytes(
        _json_bytes(
            {
                "kind": "oi433-synthetic-dots-page-sets",
                "pack": "synthetic-dots",
                "report_only": True,
                "image_root": root,
                "image_root_note": "the rows carry ABSOLUTE image_path values under this "
                "root; regenerate with --image-root to point them at another checkout",
                "consumer_note": "session 99 reads this file through a `--manifest <path>` "
                "override on eval/tools/ocr_bakeoff/pilot.py (that file is not covered by "
                "the OI-11 pin's scorer_commits). The PINNED "
                "eval/packs/ocr-bakeoff/pilot/manifest.json is never edited for this pack — "
                "a synthetic-trust pack is never pooled into the bake-off sets.",
                "set_name_rule": "a set's name is its jsonl STEM, because that is what "
                "pilot.py:preflight looks up and sha-checks",
                "sets": sets,
            }
        )
    )
    print(f"[pilot-sets] wrote {out / 'pilot-manifest.json'}")
    return 0


def _counts(rows: list[dict], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        out[str(row[key])] = out.get(str(row[key]), 0) + 1
    return dict(sorted(out.items()))


def cmd_check(out: Path) -> int:
    """Rebuild in memory and compare against what is committed. Drift is exit 1."""
    manifest_path = out / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_doc = {d["doc"]: d for d in manifest["documents"]}
    bad = []
    for name, (pdf, _gold) in build_all().items():
        got, want = sha256_bytes(pdf), by_doc[name]["pdf"]["sha256"]
        print(f"[check] {name}: {'OK' if got == want else 'DRIFT'} {got}")
        if got != want:
            bad.append(name)
    gen_sha = sha256_file(Path(__file__).resolve())
    if gen_sha != manifest["generator"]["sha256"]:
        print(f"[check] generator sha DRIFT: {gen_sha} != {manifest['generator']['sha256']}")
        bad.append("generate.py")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="generate.py", description=__doc__)
    ap.add_argument("command", choices=["build", "page-pngs", "manifest", "pilot-sets", "check"])
    ap.add_argument("--out", default=str(REPO_ROOT / "eval/synthetic-dots"))
    ap.add_argument("--render-manifest", default=None)
    ap.add_argument("--interpreter", default="")
    ap.add_argument("--netns", default="unknown")
    ap.add_argument("--renderer-note", default="")
    ap.add_argument("--image-root", default=PILOT_IMAGE_ROOT_DEFAULT)
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    if args.command == "build":
        return cmd_build(out)
    if args.command == "page-pngs":
        return cmd_page_pngs(out)
    if args.command == "manifest":
        rm = Path(args.render_manifest).resolve() if args.render_manifest else None
        return cmd_manifest(out, rm, args.interpreter, args.netns, args.renderer_note)
    if args.command == "pilot-sets":
        return cmd_pilot_sets(out, args.image_root)
    return cmd_check(out)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
