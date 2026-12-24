#!/usr/bin/env python
"""Encoding bench + identity replay for OI-261 / E8 §A4.

Three legs, all offline (fastText lid.176 only; no LiteLLM, no DB):

  bench     the §A4 matrix — every fixture in every encoding it can be written in; matching
            every EXPECTED value is the merge bar (the fa indices in FA_RESIDUALS expect the
            measured residual, not cp1256 — review M4).
  identity  the E8 two-language pin — for every file given, assert detect_text_encoding()
            returns ("utf-8", data.decode("utf-8")) whenever the file IS utf-8, i.e. the
            decoder is byte-identical to the pre-OI-261 one on the RU/EN corpus.
  regress   the honest counter-measure — re-encode each utf-8 RU/EN file to cp1251 and
            report how many are NOT detected as cp1251 (measured 0/52 on live canon).

    python eval/tools/encoding_bench.py bench
    python eval/tools/encoding_bench.py identity /srv/km/derived/canon
    python eval/tools/encoding_bench.py regress  /srv/km/derived/canon
"""

from __future__ import annotations

import sys
from pathlib import Path

from km.ingest.parse import detect_text_encoding

ZH = [
    "本设备的额定工作压力为2.5兆帕。所有焊缝均按GB150标准进行检验。零件编号为A-1024的阀门需每年更换一次。",
    "该管道系统的设计温度为摄氏三百五十度，符合国家标准GB/T 20801的要求。检验记录应保存十年。",
    "阀门在额定压力下的泄漏率不得超过每分钟十毫升。所有测试均在常温环境中进行。",
]
RU = [
    "Рабочее давление сосуда составляет 2,5 МПа. Сварные швы проверены по ГОСТ 34233. "
    "Протокол испытаний хранится десять лет.",
    "Клапан с номером детали А-1024 подлежит ежегодной замене. Утечка при рабочем давлении "
    "не должна превышать десяти миллилитров в минуту.",
]
#: Same four cp1256-encodable Persian fixtures as tests/unit/ingest/test_encoding_detect.py
#: (review M4 i). Keep the two lists in step — the bench tool is the artefact the D-IMPL entry
#: cites, and a fixture that exists in only one of them measures nothing.
FA = [
    "فشار كاري اين مخزن 2.5 مگاپاسكال است. تمام جوشها طبق استاندارد ISO 5817 بازرسي شده اند. "
    "شير با شماره قطعه A-1024 بايد سالانه تعويض شود.",
    "اين استاندارد الزامات فني و روش هاي آزمون تجهيزات تبريد تجاري را تعيين مي كند. "
    "دماي تبخير در شرايط نامي بايد منفي ده درجه سلسيوس باشد.",
    "دماي طراحي سامانه لوله كشي سيصد و پنجاه درجه سلسيوس است و با استاندارد ملي مطابقت دارد. "
    "سوابق بازرسي بايد ده سال نگهداري شود.",
    "نرخ نشتي شير در فشار نامي نبايد از ده ميلي ليتر در دقيقه بيشتر باشد. "
    "همه آزمون ها در دماي محيط انجام مي شود.",
]
#: MUST equal FA_RESIDUALS in tests/unit/ingest/test_encoding_detect.py — the measured
#: cp1256 fixtures that are NOT detected as cp1256 (recorded residual, review M4).
FA_RESIDUALS: frozenset[int] = frozenset({1})
EN = [
    "The vessel operating pressure is 2.5 MPa. All welds were inspected per ASME BPVC "
    "Section VIII. Valve A-1024 is replaced annually."
]
#: MUST equal RU_CAPS / RU_CAPS_RESIDUALS in tests/unit/ingest/test_encoding_detect.py — the
#: review-M1 all-caps Cyrillic class. Index 0 (hand-built GOST title) must land on cp1251: the
#: cross-script choice is made per SCRIPT GROUP and the 0.25 margin then runs inside it. Index 1
#: (spaced caps) is the recorded residual — its cp1256 decode confirms at 0.999 and wins the
#: group outright.
RU_CAPS = [
    "ГОСУДАРСТВЕННЫЙ СТАНДАРТ СОЮЗА ССР СОСУДЫ И АППАРАТЫ",
    "Н А Ц И О Н А Л Ь Н Ы Й   С Т А Н Д А Р Т   Р О С С И Й С К О Й   Ф Е Д Е Р А Ц И И",
]
RU_CAPS_RESIDUALS: frozenset[int] = frozenset({1})
SHY = (
    "Приемка обрабаты\xad\nвает данные измерений давления и температуры в резервуаре номер семь.\n"
)

CASES: list[tuple[str, str, str, str]] = (
    [(f"zh{i}", s, "utf-8", "utf-8") for i, s in enumerate(ZH)]
    + [(f"zh{i}", s, e, "gb18030") for i, s in enumerate(ZH) for e in ("gb18030", "gbk", "gb2312")]
    + [(f"ru{i}", s, "utf-8", "utf-8") for i, s in enumerate(RU)]
    + [(f"ru{i}", s, e, e) for i, s in enumerate(RU) for e in ("cp1251", "koi8-r")]
    + [(f"fa{i}", t, "utf-8", "utf-8") for i, t in enumerate(FA)]
    + [
        (f"fa{i}", t, "cp1256", "cp1251" if i in FA_RESIDUALS else "cp1256")
        for i, t in enumerate(FA)
    ]
    + [("en0", EN[0], e, "utf-8") for e in ("utf-8", "cp1251", "cp1252")]
    + [("oi79-cp1251-raw-0xAD", SHY, "cp1251", "cp1251")]
    + [
        (f"rucaps{i}", t, "cp1251", "cp1256" if i in RU_CAPS_RESIDUALS else "cp1251")
        for i, t in enumerate(RU_CAPS)
    ]
)

TEXT_SUFFIXES = {".txt", ".md", ".py", ".sql", ".sh", ".c", ".h", ".js", ".ts", ".go", ".rs"}


def _cp1251_ok(ch: str) -> bool:
    try:
        ch.encode("cp1251")
    except UnicodeEncodeError:
        return False
    return True


def bench() -> int:
    print(f"{'case':22s} {'written as':10s} {'detected':14s} {'roundtrip':9s} verdict")
    ok = 0
    for label, text, src, expected in CASES:
        decoded, detected = detect_text_encoding(text.encode(src))
        # A recorded residual (FA_RESIDUALS) expects mojibake, so round-tripping is required
        # only where the expected codec is the one the fixture was written in.
        good = detected == expected and (decoded == text) == (expected in (src, "gb18030", "utf-8"))
        ok += good
        print(
            f"{label:22s} {src:10s} {detected:14s} "
            f"{str(decoded == text):9s} {'OK' if good else 'FAIL'}"
        )
    print(f"\nBENCH {ok}/{len(CASES)} — merge bar is 100%")
    return 0 if ok == len(CASES) else 1


def _files(root: Path) -> list[Path]:
    """Text files under `root`. NOTE the canon store holds 160 `.txt` canonical texts AND 160
    `.json` spanmaps side by side, so the `canon` special case must still filter by suffix
    (review m7: taking every file reported 320, not 160)."""
    if root.is_file():
        return [root]
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES)


def identity(root: Path) -> int:
    n = mismatched = 0
    for path in _files(root):
        data = path.read_bytes()
        try:
            expected = data.decode("utf-8")
        except UnicodeDecodeError:
            _decoded, enc = detect_text_encoding(data)
            print(f"  NON-UTF-8 {path} -> {enc}")
            continue
        n += 1
        decoded, enc = detect_text_encoding(data)
        if enc != "utf-8" or decoded != expected:
            mismatched += 1
            print(f"  MISMATCH {path} -> {enc}")
    print(f"\nIDENTITY {n} utf-8 file(s): {mismatched} mismatch(es) — bar is 0")
    return 0 if mismatched == 0 else 1


def regress(root: Path) -> int:
    n = wrong = 0
    for path in _files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        # cp1251 does NOT cover all of U+0400-U+04FF (U+0400 Ѐ, U+045D ѝ, U+0460-U+04FF …),
        # so filter to what the codec can actually encode or the leg raises (review m8).
        stripped = "".join(
            c for c in text if c.isascii() or (0x400 <= ord(c) <= 0x4FF and _cp1251_ok(c))
        )
        letters = sum(1 for c in stripped if c.isalpha())
        cyr = sum(1 for c in stripped if 0x400 <= ord(c) <= 0x4FF)
        if not letters or cyr < 0.5 * letters:
            continue  # RU-dominant files only: cp1251 is the encoding under test
        n += 1
        _decoded, enc = detect_text_encoding(stripped.encode("cp1251"))
        if enc != "cp1251":
            wrong += 1
            print(f"  MIS-DETECTED {path} -> {enc}")
    print(f"\nREGRESS {n} RU file(s) re-encoded cp1251: {wrong} mis-detected — bar is 0")
    return 0 if wrong == 0 else 1


def main(argv: list[str]) -> int:
    leg = argv[1] if len(argv) > 1 else "bench"
    if leg == "bench":
        return bench()
    root = Path(argv[2])
    return identity(root) if leg == "identity" else regress(root)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
