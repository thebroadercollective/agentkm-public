#!/usr/bin/env python3
"""Deterministic builder for the Task 14 spreadsheet corpus bundle (Wave 1).

Emits the two authored .xlsx documents declared in ``eval/corpus/worldspec.json``
plus the bundle's ``manifest-fragment.json`` (ownership protocol: this script
writes ONLY ``eval/corpus/docs/spreadsheet/`` — ``build_manifest.py`` merges
fragments into ``manifest.json``).

Worldspec facts realized (value_raw verbatim in cell text):

- ``flow-test-results-en.xlsx``  — f-0135 (NS-3000 max flow "118 L/s"),
  f-0136 (VH-120 max flow "79 L/s", standard impeller), f-0137 (VH-120 noise
  "79 dB(A)" — the spreadsheet side of scope-trap anomaly a-s008), f-0138
  (NS-3000M max flow "128 L/s"). All modality "observation".
- ``reestr-oborudovaniya-ru.xlsx`` — f-0139 ("12.05.2023"), f-0140
  ("01.08.2024"), f-0141 (serial prefix "ЗД25-"), f-0142
  ("фторопласт (PTFE)"), f-0143 ("24 В"), f-0144 ("6,3 МПа").

Determinism: workbook core properties are pinned to a fixed timestamp and the
xlsx zip container is repacked with fixed entry metadata, so repeated runs are
byte-identical (tested). Values that carry gold value_raw strings are written
as text cells so the raw surface form survives round-trips verbatim.

Repo script, not part of the shipped ``km`` package; tests load it via
importlib. No network access (NFR-1).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook

FIXED_TIMESTAMP = datetime(2026, 1, 15, 0, 0, 0)
_MODIFIED_RE = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
FRAGMENT_NAME = "manifest-fragment.json"

FLOW_TEST_ROWS: list[list[str]] = [
    [
        "Test ID",
        "Date",
        "Unit under test",
        "Part no.",
        "Configuration",
        "Quantity",
        "Measured value",
        "Remarks",
    ],
    [
        "FT-2026-011",
        "2026-02-10",
        "Nasos-3000 centrifugal pump",
        "NS-3000",
        "as delivered",
        "max flow rate",
        "118 L/s",
        "stable over the 30 min hold; clean water at 20 °C",
    ],
    [
        "FT-2026-012",
        "2026-02-11",
        "Vikhr-120 slurry pump",
        "VH-120",
        "standard impeller",
        "max flow rate",
        "79 L/s",
        "run repeated twice, readings agreed",
    ],
    [
        "FT-2026-013",
        "2026-02-11",
        "Vikhr-120 slurry pump",
        "VH-120",
        "as delivered",
        "noise level at 1 m",
        "79 dB(A)",
        "A-weighted, microphone per rig procedure",
    ],
    [
        "FT-2026-014",
        "2026-02-12",
        "Nasos-3000M centrifugal pump",
        "NS-3000M",
        "as delivered",
        "max flow rate",
        "128 L/s",
        "new 270 mm impeller run-in completed before test",
    ],
]

REGISTRY_ROWS: list[list[str]] = [
    [
        "№",
        "Обозначение",
        "Наименование",
        "Дата ввода в эксплуатацию",
        "Напряжение питания",
        "Макс. давление на входе",
        "Материал уплотнения",
        "Префикс серии",
        "Примечание",
    ],
    [
        "1",
        "Насос-3000",
        "центробежный насос",
        "12.05.2023",
        "—",
        "—",
        "—",
        "—",
        "паспорт хранится в техническом архиве",
    ],
    [
        "2",
        "Вихрь-120К",
        "коррозионностойкий насос",
        "01.08.2024",
        "—",
        "—",
        "фторопласт (PTFE)",
        "—",
        "поставлен по договору с уплотнениями из фторопласта",
    ],
    [
        "3",
        "ЗД-25",
        "задвижка",
        "—",
        "—",
        "—",
        "—",
        "ЗД25-",
        "серийные номера партии начинаются с указанного префикса",
    ],
    [
        "4",
        "Вектор-М",
        "блок управления",
        "—",
        "24 В",
        "—",
        "—",
        "—",
        "питание от цехового источника постоянного тока",
    ],
    [
        "5",
        "Орион",
        "гидравлический испытательный стенд (Orion hydraulic test rig)",
        "—",
        "—",
        "6,3 МПа",
        "—",
        "—",
        "предельное давление подтверждено при последней поверке",
    ],
]


def _new_workbook(sheet_title: str) -> Workbook:
    wb = Workbook()
    wb.active.title = sheet_title
    props = wb.properties
    props.creator = "km synthetic corpus"
    props.lastModifiedBy = "km synthetic corpus"
    props.created = FIXED_TIMESTAMP
    props.modified = FIXED_TIMESTAMP
    return wb


def _fill_rows(wb: Workbook, rows: list[list[str]]) -> None:
    ws = wb.active
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c)
            cell.value = value
            # Force text so value_raw surfaces ("118 L/s", "12.05.2023",
            # "6,3 МПа") survive verbatim — never coerced to numbers/dates.
            cell.data_type = "s"


def build_flow_test_workbook() -> Workbook:
    """EN flow-test results (facts f-0135..f-0138, observations)."""
    wb = _new_workbook("Flow tests")
    ws = wb.active
    ws["A7"] = "Rig: Orion hydraulic test rig"
    ws["A8"] = "Recorded by the test bench crew; one row per accepted run."
    _fill_rows(wb, FLOW_TEST_ROWS)
    return wb


def build_registry_workbook() -> Workbook:
    """RU equipment registry (facts f-0139..f-0144, observations)."""
    wb = _new_workbook("Реестр")
    ws = wb.active
    ws["A8"] = "Реестр оборудования участка гидравлических испытаний."
    ws["A9"] = "Заполняется вручную при вводе оборудования в эксплуатацию."
    _fill_rows(wb, REGISTRY_ROWS)
    return wb


def _deterministic_xlsx_bytes(wb: Workbook) -> bytes:
    """Serialize, then repack the zip container with fixed entry metadata."""
    raw = io.BytesIO()
    wb.save(raw)
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(raw.getvalue())) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as dst,
    ):
        for name in sorted(src.namelist()):
            data = src.read(name)
            if name == "docProps/core.xml":
                # openpyxl stamps dcterms:modified with save-time now();
                # pin it so repeated runs are byte-identical.
                stamp = FIXED_TIMESTAMP.strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii")
                data = _MODIFIED_RE.sub(rb"\g<1>" + stamp + rb"\g<2>", data)
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            dst.writestr(info, data)
    return out.getvalue()


def build_all() -> dict[str, bytes]:
    """Filename -> bytes for every artifact this bundle owns (fragment last)."""
    files = {
        "flow-test-results-en.xlsx": _deterministic_xlsx_bytes(build_flow_test_workbook()),
        "reestr-oborudovaniya-ru.xlsx": _deterministic_xlsx_bytes(build_registry_workbook()),
    }
    languages = {"flow-test-results-en.xlsx": "en", "reestr-oborudovaniya-ru.xlsx": "ru"}
    entries = [
        {
            "path": f"docs/spreadsheet/{name}",
            "sha256": hashlib.sha256(data).hexdigest(),
            "source_type": "spreadsheet",
            "language": languages[name],
            "format": "binary",
            "provenance": "synthetic",
        }
        for name, data in sorted(files.items())
    ]
    fragment = json.dumps(entries, ensure_ascii=False, indent=2) + "\n"
    files[FRAGMENT_NAME] = fragment.encode("utf-8")
    return files


def _default_out_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "corpus" / "docs" / "spreadsheet"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=_default_out_dir(),
        help="target directory (default: eval/corpus/docs/spreadsheet/)",
    )
    args = parser.parse_args(argv)
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in build_all().items():
        (out_dir / name).write_bytes(data)
        print(f"wrote {out_dir / name} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
