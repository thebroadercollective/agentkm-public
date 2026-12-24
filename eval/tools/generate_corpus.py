#!/usr/bin/env python3
"""Deterministic synthetic-corpus generator (Wave 1, Task 13).

Renders the worldspec's generator-owned facts into bilingual corpus documents
(contracts, standards, techdocs, textbook chapters, papers as Markdown; email
threads as RFC-822 ``.eml``; chat transcripts as ``.txt``) and — from the same
ground truth, in the same pass — the ``ExtractionPassage`` gold for every
rendered passage (master-plan "generation and annotation from the same ground
truth"). Sentence-template families cover all 14 claim-eligible cells
({contract, standard, techdoc, textbook, paper, email, chat} x {en, ru}) with
>= 6 generic variants per language per modality; hedged variants inject
"approximately/примерно/ориентировочно" into ``value_raw`` and set
``source_confidence`` (mirroring the Rev-2 extractor prompt, where hedge words
live inside ``value_raw``).

Ownership protocol: writes ONLY ``eval/corpus/manifest-generated.json`` (plus
the document files and the initial ``eval/gold/extraction/{passages.jsonl,
manifest.json}``); ``eval/corpus/manifest.json`` belongs to
``build_manifest.py``.

Everything is seeded (``--seed``): the same seed yields byte-identical output.
A self-check pass re-reads the written files and enforces the Task 2
grounding + anchor rules and the wave-plan floors (>= 12 passages for every
claim-eligible cell; scope-bearing/hedged/homonym/cross-plane tag floors)
before the run is allowed to succeed. No network access (NFR-1).

**T-W1 (R14 machine-gold plan).** The per-document / per-fact / world-level
lexicon below is the *fallback* only. A worldspec may carry ``render`` blocks
(``WsDocument.render``, ``WsFact.render``, ``WorldSpec.render``) that supply the
same tables as data, so a SECOND worldspec — the run corpus's ``worldspec-w2``
maritime cold-chain world — drives this generator without a code edit. A spec
that omits them (the shipped w1 world) resolves to exactly the in-code tables,
which is what keeps ``eval/corpus/docs/**`` byte-identical at seed 42
(``TestRegenerationOwnership``).

**T-W5 (gap G-a).** The fact -> passage mapping is retained rather than
discarded, so every planted anomaly is emitted as a ``ContradictionPair`` with
both poles' full claim payloads, and the ``none`` negatives are *generated*
from the sweep-certified non-conflicting pairs instead of hand-written.
"""

from __future__ import annotations

import argparse
import copy
import functools
import hashlib
import importlib.util
import json
import random
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from km.evalx import goldset

# ---------------------------------------------------------------------------
# worldspec tool (sibling script, loaded via importlib — not a package module)
# ---------------------------------------------------------------------------


@functools.cache
def _load_worldspec_tool():
    """Memoized: repeated importlib loads would create DISTINCT module objects,
    so ``except ws.RunGoldNotPermitted`` would not catch the class the loaded
    copy actually raised."""
    path = Path(__file__).with_name("worldspec.py")
    spec = importlib.util.spec_from_file_location("worldspec_tool_for_generator", path)
    if spec is None or spec.loader is None:  # pragma: no cover - repo invariant
        raise RuntimeError(f"cannot load worldspec tool from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["worldspec_tool_for_generator"] = module
    spec.loader.exec_module(module)
    return module


class GenerationError(RuntimeError):
    """The generator's self-check failed; the output must not be used."""


#: Re-exported from the dynamically-loaded worldspec tool. Two importlib loads of the
#: same file produce DISTINCT classes, so a caller that loads worldspec.py itself
#: cannot catch what THIS module raises. Catch ``generate_corpus.RunGoldNotPermitted``.
RunGoldNotPermitted = _load_worldspec_tool().RunGoldNotPermitted


# ---------------------------------------------------------------------------
# lexicons
# ---------------------------------------------------------------------------

HEDGES: dict[str, tuple[str, ...]] = {
    "en": ("approximately",),
    "ru": ("примерно", "ориентировочно"),
}

HEDGEABLE_MODALITIES = frozenset(
    {"specification", "observation", "projection", "principle", "finding"}
)

ATTR_SURFACE: dict[str, dict[str, str]] = {
    "max_flow_rate": {"en": "maximum flow rate", "ru": "максимальный расход"},
    "rated_pressure": {"en": "rated pressure", "ru": "номинальное давление"},
    "max_inlet_pressure": {"en": "maximum inlet pressure", "ru": "максимальное давление на входе"},
    "surge_pressure_max": {
        "en": "maximum surge pressure",
        "ru": "максимальное давление гидроудара",
    },
    "operating_temp_max": {
        "en": "maximum operating temperature",
        "ru": "максимальная рабочая температура",
    },
    "power_consumption": {"en": "power consumption", "ru": "потребляемая мощность"},
    "impeller_diameter": {"en": "impeller diameter", "ru": "диаметр рабочего колеса"},
    "npsh_required": {"en": "required NPSH", "ru": "требуемый кавитационный запас"},
    "npsh_margin_min": {"en": "minimum NPSH margin", "ru": "минимальный кавитационный запас"},
    "mtbf": {"en": "mean time between failures", "ru": "наработка на отказ"},
    "warranty_period": {"en": "warranty period", "ru": "гарантийный срок"},
    "noise_level": {"en": "noise level", "ru": "уровень шума"},
    "dry_mass": {"en": "dry mass", "ru": "сухая масса"},
    "efficiency": {"en": "efficiency", "ru": "КПД"},
    "response_time": {"en": "response time", "ru": "время отклика"},
    "scan_cycle": {"en": "scan cycle", "ru": "цикл опроса"},
    "supply_voltage": {"en": "supply voltage", "ru": "напряжение питания"},
    "seal_material": {"en": "seal material", "ru": "материал уплотнения"},
    "firmware_version": {"en": "firmware version", "ru": "версия прошивки"},
    "serial_prefix": {"en": "serial number prefix", "ru": "префикс серийного номера"},
    "commissioning_date": {"en": "commissioning date", "ru": "дата ввода в эксплуатацию"},
    "atex_certified": {"en": "ATEX certification", "ru": "сертификация ATEX"},
    "status": {"en": "status", "ru": "статус"},
}

#: RU genitive "container noun" used before an entity name in generic frames
#: ("максимальный расход насоса Насос-3000 ..."), keyed by worldspec type.
RU_NOUN_BY_TYPE: dict[str, str] = {
    "component": "изделия",
    "material": "материала",
    "software": "пакета",
    "equipment": "стенда",
}
RU_NOUN_BY_ENTITY: dict[str, str] = {
    "e-pump-ns3000": "насоса",
    "e-pump-ns3000m": "насоса",
    "e-pump-vikhr120": "насоса",
    "e-pump-vikhr120k": "насоса",
    "e-pump-mercury-p50": "насоса",
    "e-ctrl-pkl40": "контроллера",
    "e-ctrl-vektor-m": "блока",
    "e-valve-zd25": "задвижки",
    "e-sensor-df7": "датчика",
    "e-seal-gt80": "уплотнения",
}

#: Scope dict -> human phrasing (parenthetical suffix), keyed by (key, value).
SCOPE_PHRASES: dict[tuple[str, str], dict[str, str]] = {
    ("impeller", "265_mm"): {"en": "impeller: 265 mm", "ru": "рабочее колесо: 265 мм"},
    ("impeller", "240_mm"): {"en": "impeller: 240 mm", "ru": "рабочее колесо: 240 мм"},
    ("impeller", "standard"): {
        "en": "impeller: standard trim",
        "ru": "рабочее колесо: стандартное",
    },
    ("impeller", "reduced"): {"en": "impeller: reduced trim", "ru": "рабочее колесо: уменьшенное"},
    ("mode", "nominal"): {"en": "duty: nominal", "ru": "режим: номинальный"},
    ("mode", "peak"): {"en": "duty: peak", "ru": "режим: пиковый"},
    ("firmware", "2.1"): {"en": "firmware 2.1", "ru": "прошивка 2.1"},
    ("firmware", "3.0"): {"en": "firmware 3.0", "ru": "прошивка 3.0"},
    ("seal", "EPDM"): {"en": "seal: EPDM", "ru": "уплотнение: EPDM"},
    ("seal", "FKM"): {"en": "seal: FKM", "ru": "уплотнение: FKM"},
}

# ---------------------------------------------------------------------------
# sentence frames
#
# Slots: {attr} {attr_cap} {val} {scope} {ent} (bare surface)
#        {ent_the} = "the <surface>" / {ent_the_cap} = "The <surface>"  (EN)
#        {ent_g}  = "<genitive noun> <surface>"                          (RU)
# Frame = (template, quantity_only) — quantity_only frames read badly for
# enum/identifier values and are skipped for them.
# ---------------------------------------------------------------------------

Frame = tuple[str, bool]

GENERIC_FRAMES: dict[str, dict[str, list[Frame]]] = {
    "specification": {
        "en": [
            ("The {attr} of {ent_the} is {val}{scope}.", False),
            ("{ent_the_cap} is rated for {a_attr} of {val}{scope}.", True),
            (
                "According to the technical documentation, the {attr} of {ent_the} is {val}{scope}.",
                False,
            ),
            ("The manufacturer specifies the {attr} of {ent_the} at {val}{scope}.", False),
            ("As designed, {ent_the} provides {a_attr} of {val}{scope}.", True),
            ("Design documentation lists the {attr} of {ent_the} as {val}{scope}.", False),
            ("{ent}: {attr} — {val}{scope}.", False),
        ],
        "ru": [
            ("{attr_cap} {ent_g} составляет {val}{scope}.", True),
            ("Согласно технической документации, {attr} {ent_g} — {val}{scope}.", False),
            (
                "Изготовителем установлено значение параметра «{attr}» для {ent_g}: {val}{scope}.",
                False,
            ),
            ("Для {ent_g} параметр «{attr}» равен {val}{scope}.", False),
            ("{ent}: {attr} — {val}{scope}.", False),
            ("В технических характеристиках {ent_g} указано: {attr} — {val}{scope}.", False),
            ("Паспортное значение параметра «{attr}» {ent_g} — {val}{scope}.", False),
        ],
    },
    "requirement": {
        "en": [
            ("The {attr} of {ent_the} shall be {val}{scope}.", False),
            ("The Supplier shall ensure that the {attr} of {ent_the} is {val}{scope}.", False),
            ("{ent_the_cap} shall provide {a_attr} of {val}{scope}.", True),
            ("Acceptance requires that the {attr} of {ent_the} is {val}{scope}.", False),
            ("It is mandatory that the {attr} of {ent_the} be {val}{scope}.", False),
            ("Normative requirement: the {attr} of {ent_the} — {val}{scope}.", False),
        ],
        "ru": [
            ("Значение параметра «{attr}» {ent_g} должно составлять {val}{scope}.", False),
            ("Требование: {attr} {ent_g} — {val}{scope}.", False),
            ("Приёмка проводится при условии, что {attr} {ent_g} составляет {val}{scope}.", True),
            (
                "Заказчик требует обеспечить значение параметра «{attr}» {ent_g} "
                "на уровне {val}{scope}.",
                False,
            ),
            ("Нормативное значение параметра «{attr}» для {ent_g}: {val}{scope}.", False),
            ("Установлено требование: {attr} {ent_g} — {val}{scope}.", False),
        ],
    },
    "observation": {
        "en": [
            ("Measured {attr} of {ent_the} came to {val}{scope}.", True),
            ("During the shift, the {attr} of {ent_the} was recorded at {val}{scope}.", False),
            ("Field measurements put the {attr} of {ent_the} at {val}{scope}.", True),
            ("We observed the {attr} of {ent_the} at {val}{scope}.", False),
            ("Logged value: {attr} of {ent_the} — {val}{scope}.", False),
            ("Instrument readings show the {attr} of {ent_the} at {val}{scope}.", False),
            ("Quick update: the {attr} of {ent_the} is {val}{scope}.", False),
        ],
        "ru": [
            ("По результатам замеров {attr} {ent_g} составляет {val}{scope}.", True),
            ("Замер показал: {attr} {ent_g} — {val}{scope}.", False),
            ("За смену зафиксировано значение параметра «{attr}» {ent_g}: {val}{scope}.", False),
            ("Фактическое значение параметра «{attr}» {ent_g} — {val}{scope}.", False),
            ("Сейчас {attr} {ent_g} держится на уровне {val}{scope}.", True),
            ("Измерения подтверждают: {attr} {ent_g} — {val}{scope}.", False),
            ("По показаниям приборов {attr} {ent_g} — {val}{scope}.", False),
        ],
    },
    "decision": {
        "en": [
            ("It was decided that the {attr} of {ent_the} will be {val}{scope}.", False),
            ("The meeting agreed to set the {attr} of {ent_the} to {val}{scope}.", False),
            ("Decision recorded: the {attr} of {ent_the} is set to {val}{scope}.", False),
            ("After review, the {attr} of {ent_the} was fixed at {val}{scope}.", False),
            ("The project board approved the {attr} of {ent_the} at {val}{scope}.", False),
            ("Final call for {ent_the}: {attr} — {val}{scope}.", False),
        ],
        "ru": [
            ("Принято решение: {attr} {ent_g} — {val}{scope}.", False),
            (
                "На совещании утверждено значение параметра «{attr}» для {ent_g}: {val}{scope}.",
                False,
            ),
            (
                "Решением главного инженера параметр «{attr}» {ent_g} установлен равным {val}{scope}.",
                False,
            ),
            ("По итогам совещания зафиксировано: {attr} {ent_g} — {val}{scope}.", False),
            ("Согласовано: {attr} {ent_g} — {val}{scope}.", False),
            ("Стороны договорились, что {attr} {ent_g} составит {val}{scope}.", False),
        ],
    },
    "projection": {
        "en": [
            ("We expect the {attr} of {ent_the} to reach {val}{scope}.", True),
            ("The {attr} of {ent_the} is projected at {val}{scope}.", False),
            ("Current plans put the {attr} of {ent_the} at {val}{scope}.", False),
            ("By the end of the quarter, the {attr} of {ent_the} should reach {val}{scope}.", True),
            ("Forecast for {ent_the}: {attr} — {val}{scope}.", False),
            ("The team anticipates {a_attr} of {val} for {ent_the}{scope}.", True),
        ],
        "ru": [
            ("Ожидается, что {attr} {ent_g} составит {val}{scope}.", True),
            ("По прогнозу {attr} {ent_g} выйдет на уровень {val}{scope}.", True),
            ("Предварительная оценка: {attr} {ent_g} — {val}{scope}.", False),
            ("По расчётам {attr} {ent_g} достигнет значения {val}{scope}.", True),
            ("Планируется, что {attr} {ent_g} составит {val}{scope}.", True),
            ("Прогнозное значение параметра «{attr}» {ent_g} — {val}{scope}.", False),
        ],
    },
    "principle": {
        "en": [
            ("For equipment of the {ent} class, a typical {attr} is {val}{scope}.", False),
            ("As a rule, the {attr} for a {ent} is {val}{scope}.", False),
            ("Engineering practice recommends {a_attr} of {val} for any {ent}{scope}.", True),
            ("Reference texts give a typical {attr} of {val} for the {ent} class{scope}.", True),
            ("In general, a well-designed {ent} achieves {a_attr} of {val}{scope}.", True),
            ("A commonly cited {attr} for the {ent} class is {val}{scope}.", False),
        ],
        "ru": [
            (
                "Для оборудования класса «{ent}» типичное значение параметра «{attr}» "
                "составляет {val}{scope}.",
                False,
            ),
            ("Как правило, {attr} для класса «{ent}» — {val}{scope}.", False),
            (
                "В учебной литературе для типа «{ent}» приводится {attr} на уровне {val}{scope}.",
                True,
            ),
            (
                "Инженерная практика рекомендует поддерживать значение параметра «{attr}» "
                "на уровне {val} для оборудования типа «{ent}»{scope}.",
                True,
            ),
            ("Считается, что {attr} для оборудования типа «{ent}» составляет {val}{scope}.", True),
            ("Общее правило: {attr} для класса «{ent}» — {val}{scope}.", False),
        ],
    },
    "finding": {
        "en": [
            ("The study reports {a_attr} of {val} in connection with {ent}{scope}.", True),
            ("Our results give {a_attr} of {val} with respect to {ent}{scope}.", True),
            ("The survey reports {a_attr} of {val} for {ent}{scope}.", True),
            ("Analysis of the trials yields {a_attr} of {val} for {ent}{scope}.", True),
            ("The paper concludes that the {attr} associated with {ent} is {val}{scope}.", False),
            ("Empirically, the {attr} tied to {ent} comes out at {val}{scope}.", False),
        ],
        "ru": [
            ("Исследование показывает: {attr} в связи с «{ent}» — {val}{scope}.", False),
            ("По данным полевых испытаний {attr} для «{ent}» составляет {val}{scope}.", True),
            (
                "Результаты работы дают значение параметра «{attr}» на уровне {val} "
                "для «{ent}»{scope}.",
                True,
            ),
            ("Авторы приходят к выводу, что {attr} для «{ent}» составляет {val}{scope}.", True),
            ("Эмпирически {attr} для «{ent}» — {val}{scope}.", False),
            ("Статистика испытаний даёт {attr} для «{ent}» на уровне {val}{scope}.", True),
        ],
    },
}

#: enum "status" facts read badly in generic frames — value-neutral frames where
#: the (pre-agreed) value phrase follows the entity directly.
STATUS_FRAMES: dict[tuple[str, str], list[str]] = {
    ("specification", "en"): [
        "The {ent} is currently {val}.",
        "The {attr} of the {ent} is {val}.",
        "As of the date of issue, the {ent} remains {val}.",
    ],
    ("decision", "en"): [
        "Following the tender, {ent} has been designated as {val}.",
        "The committee has recorded {ent} as {val}.",
        "It was decided to list {ent} as {val}.",
    ],
    ("projection", "en"): [
        "As far as we can tell, the {ent} remains {val}; final confirmation is pending.",
        "Our current expectation is that the {ent} stays {val}, though this may change.",
        "Tentatively, the {ent} is {val}.",
    ],
    ("observation", "en"): [
        "The {ent} was {val} this morning.",
        "Status update: the {ent} is {val}.",
        "Confirmed — the {ent} has been {val}.",
    ],
    ("decision", "ru"): [
        "По итогам рассмотрения {ent} {val}.",
        "Решением комиссии {ent} {val}.",
        "Протоколом совещания зафиксировано: {ent} {val}.",
    ],
    ("observation", "ru"): [
        "По состоянию на утро {ent} {val}.",
        "Смена подтверждает: {ent} {val}.",
        "Сейчас {ent} {val}.",
    ],
}

DATE_FRAMES: dict[tuple[str, str], list[str]] = {
    ("requirement", "en"): [
        "The {attr} for the {ent} shall be no later than {val}.",
        "Under this Agreement, the {attr} for the {ent} is fixed at {val}.",
        "The parties agree that the {attr} for the {ent} shall be {val}.",
    ],
    ("decision", "en"): [
        "We agreed to set the {attr} for the {ent} to {val}.",
        "Decision: the {attr} for the {ent} is {val}.",
        "After today's call, the {attr} for the {ent} was fixed at {val}.",
    ],
}

#: Facts whose natural phrasing needs hand-written sentences (RU declension,
#: boolean phrases, phenomenon-class principles). Each variant pins its own
#: (possibly inflected) mention surface as rendered; an optional third element
#: pins the CLAIM entity_surface separately when the rendered mention is
#: inflected — adjudication.md convention 1 wants the bare form there.
PER_FACT_FRAMES: dict[str, list[tuple[str, ...]]] = {
    # commissioning date decided for программа «Орион» (RU email)
    "f-0102": [
        ("Принято решение: {attr} — {val} (программа «Орион»).", "программа «Орион»"),
        (
            "Итог согласования: {attr} в рамках программы «Орион» — {val}.",
            "программы «Орион»",
            "программа «Орион»",
        ),
        ("Стороны зафиксировали, что {attr} по программе «Орион» — {val}.", "программе «Орион»"),
        (
            "Согласовано: {attr} — {val}; решение относится к программе «Орион».",
            "программе «Орион»",
        ),
    ],
    # commissioning date observed for насосная станция «Север» (RU contract)
    "f-0055": [
        ("Насосная станция «Север» введена в эксплуатацию {val}.", "Насосная станция «Север»"),
        ("По акту приёмки {attr} насосной станции «Север» — {val}.", "насосной станции «Север»"),
        ("Зафиксировано: {attr} для насосной станции «Север» — {val}.", "насосной станции «Север»"),
        (
            "Насосная станция «Север» принята заказчиком и введена в эксплуатацию {val}.",
            "Насосная станция «Север»",
        ),
    ],
    # boolean: no explosion-proof variant for Насос-3000 (RU passport)
    "f-0018": [
        ("Для изделия Насос-3000 {val}.", "Насос-3000"),
        ("Примечание: {val} для изделия Насос-3000.", "Насос-3000"),
        ("В базовой комплектации насоса Насос-3000 {val}.", "Насос-3000"),
    ],
    # boolean: ATEX requirement for the Vikhr-120 (EN contract)
    "f-0048": [
        (
            "The Vikhr-120 slurry pump supplied under this Agreement shall be {val}.",
            "Vikhr-120 slurry pump",
        ),
        ("The Buyer requires that the Vikhr-120 slurry pump be {val}.", "Vikhr-120 slurry pump"),
        (
            "Certification requirement: the Vikhr-120 slurry pump shall be delivered {val}.",
            "Vikhr-120 slurry pump",
        ),
    ],
    # boolean: ATEX certification pending for Вихрь-120К (RU standard)
    "f-0062": [
        ("Изделие Вихрь-120К {val}.", "Вихрь-120К"),
        ("Согласно настоящему стандарту, изделие Вихрь-120К {val}.", "Вихрь-120К"),
        ("Установлено: изделие Вихрь-120К {val}.", "Вихрь-120К"),
    ],
    # principle about the water-hammer phenomenon (RU textbook)
    "f-0071": [
        (
            "При явлении «гидравлический удар» {attr} в типовых сетях достигает {val}.",
            "гидравлический удар",
        ),
        (
            "В расчётах {attr} при явлении «гидравлический удар» принимается равным {val}.",
            "гидравлический удар",
        ),
        (
            "Для типовых трубопроводных сетей {attr} при явлении «гидравлический удар» "
            "составляет {val}.",
            "гидравлический удар",
        ),
        (
            "Справочно: при явлении «гидравлический удар» {attr} достигает {val}.",
            "гидравлический удар",
        ),
    ],
    # principle about the Ftorel-C material (RU textbook)
    "f-0072": [
        ("Для материалов типа «Фторэл-С» {attr} составляет {val}.", "Фторэл-С"),
        ("Справочное значение: {attr} материала «Фторэл-С» — {val}.", "Фторэл-С"),
        ("Согласно справочным данным, {attr} материала «Фторэл-С» составляет {val}.", "Фторэл-С"),
        ("Считается, что {attr} материала «Фторэл-С» составляет {val}.", "Фторэл-С"),
    ],
    # finding about cavitation suppression (EN paper)
    "f-0083": [
        ("The study finds that {ent} is reliably avoided with {a_attr} of {val}.", "cavitation"),
        ("Across both sites, {a_attr} of {val} prevented {ent} in every run.", "cavitation"),
        ("The data indicate a practical {attr} of {val} for suppressing {ent}.", "cavitation"),
        ("We conclude that {a_attr} of {val} is sufficient to suppress {ent}.", "cavitation"),
    ],
}

#: attribute -> concept whose lead-in sentence makes the passage cross-plane.
ATTR_CONCEPT: dict[str, str] = {
    "npsh_required": "e-conc-cavitation",
    "npsh_margin_min": "e-conc-cavitation",
    "efficiency": "e-conc-centrifugal",
    "seal_material": "e-conc-mech-seal",
    "rated_pressure": "e-conc-waterhammer",
}

#: concept lead-in sentences: (text, surface-as-written)
CONCEPT_LEADINS: dict[str, dict[str, list[tuple[str, str]]]] = {
    "e-conc-cavitation": {
        "en": [
            ("Cavitation behaviour was a key consideration for this unit.", "Cavitation"),
            ("Cavitation sets the practical limit here.", "Cavitation"),
        ],
        "ru": [
            ("Отдельное внимание уделялось такому явлению, как кавитация.", "кавитация"),
            ("Ограничивающим фактором здесь выступает кавитация.", "кавитация"),
        ],
    },
    "e-conc-centrifugal": {
        "en": [
            (
                "The figures below are typical for a centrifugal pump of this class.",
                "centrifugal pump",
            ),
        ],
        "ru": [
            (
                "Приведённые значения характерны для оборудования класса «центробежный насос».",
                "центробежный насос",
            ),
        ],
    },
    "e-conc-mech-seal": {
        "en": [
            ("The unit is fitted with a mechanical end-face seal.", "mechanical end-face seal"),
        ],
        "ru": [
            ("В изделии применяется торцевое уплотнение.", "торцевое уплотнение"),
        ],
    },
    "e-conc-waterhammer": {
        "en": [
            ("Water hammer margins were taken into account for this figure.", "Water hammer"),
            ("Keep water hammer in mind on this line.", "water hammer"),
        ],
        "ru": [
            (
                "При назначении этого параметра учитывался гидравлический удар.",
                "гидравлический удар",
            ),
        ],
    },
}

#: instance lead-ins for concept-entity claims (reference-plane facts made
#: cross-plane by a worked-example instance mention): (text, surface, entity id)
INSTANCE_LEADINS: dict[str, list[tuple[str, str, str]]] = {
    "en": [
        (
            "The Nasos-3000 centrifugal pump serves as the worked example here.",
            "Nasos-3000 centrifugal pump",
            "e-pump-ns3000",
        ),
        (
            "Figures are illustrated against the Nasos-3000 centrifugal pump.",
            "Nasos-3000 centrifugal pump",
            "e-pump-ns3000",
        ),
    ],
    "ru": [
        (
            "В качестве примера здесь рассматривается насос Насос-3000.",
            "Насос-3000",
            "e-pump-ns3000",
        ),
        (
            "Для наглядности значения сопоставляются с насосом Насос-3000.",
            "Насос-3000",
            "e-pump-ns3000",
        ),
    ],
}

# ---------------------------------------------------------------------------
# per-document metadata: titles, sections, hand-written narrative passages
# (narratives carry entity mentions / relations but NO numeric values — they
# must never assert claims that are absent from the gold)
# ---------------------------------------------------------------------------

Mention = tuple[str, str]  # (entity id, surface as written)
Relation = tuple[str, str, str]  # (subj surface, predicate, obj surface)


@dataclass(frozen=True)
class NarrativeClaim:
    """A gold claim asserted inside a narrative sentence.

    ``quote`` must be a verbatim substring of the narrative text; the span is
    computed at assembly time (adjudication.md item 13 established that
    narrative sentences CAN carry grounded claims — every such assertion must
    be derived here, never hand-patched into ``passages.jsonl``).
    """

    quote: str
    entity_surface: str
    attribute_surface: str
    value_type: str
    value_raw: str
    value_norm: str | None
    modality: str
    polarity: str = "affirms"
    scope: dict[str, str] = field(default_factory=dict)
    source_confidence: str = "asserted"


@dataclass(frozen=True)
class Narrative:
    text: str
    mentions: tuple[Mention, ...] = ()
    relations: tuple[Relation, ...] = ()
    claims: tuple[NarrativeClaim, ...] = ()


@dataclass(frozen=True)
class DocMeta:
    title: str | None = None
    sections: tuple[str, ...] = ()
    narratives: tuple[Narrative, ...] = ()


DOC_META: dict[str, DocMeta] = {
    "docs/contract/nova-supply-agreement-en.md": DocMeta(
        title="# Supply Agreement No. NOVA-2024-17",
        sections=(
            "## 1. Subject of the Agreement",
            "## 2. Delivery, Warranty and Certification",
            "## 3. Acceptance",
        ),
        narratives=(
            Narrative(
                "This Supply Agreement is concluded between Atlas Industrial LLC (the Supplier) "
                "and the operator of the Sever pumping station (the Buyer) for the needs of the "
                "Orion modernization program.",
                mentions=(
                    ("e-vendor-atlas", "Atlas Industrial LLC"),
                    ("e-site-sever", "Sever pumping station"),
                    ("e-proj-orion", "Orion modernization program"),
                ),
            ),
            Narrative(
                "Equipment supplied under this Agreement, including the Nasos-3000 centrifugal "
                "pump, shall conform to STP-7412.",
                mentions=(
                    ("e-pump-ns3000", "Nasos-3000 centrifugal pump"),
                    ("e-std-stp7412", "STP-7412"),
                ),
                relations=(("Nasos-3000 centrifugal pump", "conforms_to", "STP-7412"),),
            ),
        ),
    ),
    "docs/contract/dogovor-postavki-nasosov-ru.md": DocMeta(
        title="# Договор поставки № ДП-2024-31",
        sections=(
            "## 1. Предмет договора",
            "## 2. Гарантийные обязательства",
            "## 3. Приёмка оборудования",
        ),
        narratives=(
            Narrative(
                "Настоящий договор заключён между НПО «Север» (Поставщик) и эксплуатирующей "
                "организацией насосной станции «Север» (Заказчик) в рамках программы «Орион».",
                mentions=(
                    ("e-vendor-sever", "НПО «Север»"),
                    ("e-site-sever", "насосной станции «Север»"),
                    ("e-proj-orion", "программы «Орион»"),
                ),
            ),
            Narrative(
                "Поставляемые задвижки ЗД-25 должны соответствовать требованиям ТР-1108.",
                mentions=(("e-valve-zd25", "ЗД-25"), ("e-std-tr1108", "ТР-1108")),
                relations=(("ЗД-25", "conforms_to", "ТР-1108"),),
            ),
        ),
    ),
    "docs/standard/stp-7412-pump-acceptance-en.md": DocMeta(
        title="# STP-7412. Factory Acceptance Tests for Centrifugal Pumps",
        sections=("## 1. Scope", "## 4. Acceptance Criteria"),
        narratives=(
            Narrative(
                "This standard, STP-7412, establishes factory acceptance requirements for "
                "equipment of the centrifugal pump class.",
                mentions=(
                    ("e-std-stp7412", "STP-7412"),
                    ("e-conc-centrifugal", "centrifugal pump"),
                ),
            ),
            Narrative(
                "Before shipment, the Nasos-3000 centrifugal pump shall conform to STP-7412.",
                mentions=(
                    ("e-pump-ns3000", "Nasos-3000 centrifugal pump"),
                    ("e-std-stp7412", "STP-7412"),
                ),
                relations=(("Nasos-3000 centrifugal pump", "conforms_to", "STP-7412"),),
            ),
        ),
    ),
    "docs/standard/stp-7412-priemka-nasosov-ru.md": DocMeta(
        title="# СТП-7412. Приёмо-сдаточные испытания центробежных насосов",
        sections=("## 1. Область применения", "## 4. Критерии приёмки"),
        narratives=(
            Narrative(
                "Настоящий стандарт СТП-7412 распространяется на оборудование класса "
                "«центробежный насос».",
                mentions=(
                    ("e-std-stp7412", "СТП-7412"),
                    ("e-conc-centrifugal", "центробежный насос"),
                ),
            ),
            Narrative(
                "Насос-3000 должен соответствовать требованиям СТП-7412 до отгрузки.",
                mentions=(("e-pump-ns3000", "Насос-3000"), ("e-std-stp7412", "СТП-7412")),
                relations=(("Насос-3000", "conforms_to", "СТП-7412"),),
            ),
            Narrative(
                "Испытания проводит комиссия с участием представителя НПО «Север».",
                mentions=(("e-vendor-sever", "НПО «Север»"),),
            ),
        ),
    ),
    "docs/standard/tr-1108-pressure-vessels-en.md": DocMeta(
        title="# TR-1108. Pressure Equipment Regulation (Excerpt)",
        sections=("## 1. Scope", "## 3. Instrument Pressure Ratings"),
        narratives=(
            Narrative(
                "This regulation, TR-1108, applies to pressure-bearing instruments and "
                "components used at industrial fluid-handling sites.",
                mentions=(("e-std-tr1108", "TR-1108"),),
            ),
            Narrative(
                "The DF-7 electromagnetic flow sensor falls within the scope of this "
                "regulation and conforms to TR-1108.",
                mentions=(
                    ("e-sensor-df7", "DF-7 electromagnetic flow sensor"),
                    ("e-std-tr1108", "TR-1108"),
                ),
                relations=(("DF-7 electromagnetic flow sensor", "conforms_to", "TR-1108"),),
            ),
        ),
    ),
    "docs/techdoc/ns3000-datasheet-en.md": DocMeta(
        title="# Nasos-3000 Centrifugal Pump — Technical Datasheet",
        sections=("## Overview", "## Performance", "## Materials and Limits", "## Notes"),
        narratives=(
            Narrative(
                "The Nasos-3000 is a horizontal single-stage centrifugal pump for clean "
                "process fluids.",
                mentions=(
                    ("e-pump-ns3000", "Nasos-3000"),
                    ("e-conc-centrifugal", "centrifugal pump"),
                ),
                relations=(("Nasos-3000", "instance_of", "centrifugal pump"),),
            ),
            Narrative(
                "Dosing duties are outside the scope of this datasheet; they are covered by "
                "the Mercury P-50 dosing pump, available from Mercury Hydraulics Ltd.",
                mentions=(
                    ("e-pump-mercury-p50", "Mercury P-50 dosing pump"),
                    ("e-vendor-mercury", "Mercury Hydraulics Ltd"),
                ),
            ),
            Narrative(
                "For the modernized variant, see the Nasos-3000M centrifugal pump supplement.",
                mentions=(("e-pump-ns3000m", "Nasos-3000M centrifugal pump"),),
            ),
        ),
    ),
    "docs/techdoc/ns3000-pasport-ru.md": DocMeta(
        title="# Паспорт изделия. Центробежный насос Насос-3000",
        sections=("## Общие сведения", "## Технические характеристики", "## Отметки о приёмке"),
        narratives=(
            Narrative(
                "Насос-3000 представляет собой одноступенчатый центробежный насос "
                "горизонтального исполнения.",
                mentions=(
                    ("e-pump-ns3000", "Насос-3000"),
                    ("e-conc-centrifugal", "центробежный насос"),
                ),
                relations=(("Насос-3000", "instance_of", "центробежный насос"),),
            ),
            Narrative(
                "Изготовитель изделия — НПО «Север»; рекламации направляются в адрес изготовителя.",
                mentions=(("e-vendor-sever", "НПО «Север»"),),
            ),
        ),
    ),
    "docs/techdoc/pkl40-manual-en.md": DocMeta(
        title="# PKL-40 Pump Controller — Installation and Operation Manual",
        sections=("## General", "## Electrical Characteristics", "## Annex A. DF-7 Sensor Wiring"),
        narratives=(
            Narrative(
                "The PKL-40 pump controller manages pump start-up, protection and telemetry.",
                mentions=(("e-ctrl-pkl40", "PKL-40 pump controller"),),
            ),
            Narrative(
                "The PKL-40 pump controller uses the DF-7 electromagnetic flow sensor as its "
                "primary flow input.",
                mentions=(
                    ("e-ctrl-pkl40", "PKL-40 pump controller"),
                    ("e-sensor-df7", "DF-7 electromagnetic flow sensor"),
                ),
                relations=(("PKL-40 pump controller", "uses", "DF-7 electromagnetic flow sensor"),),
            ),
            Narrative(
                "Parameter files are prepared with the Atlas configuration tool; commissioning "
                "support is available from Atlas Industrial LLC.",
                mentions=(
                    ("e-sw-atlas-config", "Atlas configuration tool"),
                    ("e-vendor-atlas", "Atlas Industrial LLC"),
                ),
                # adjudication.md item 13 (gold-fixed): a grounded boolean claim,
                # not mere homonym-trap decoration.
                claims=(
                    NarrativeClaim(
                        quote="commissioning support is available from Atlas Industrial LLC",
                        entity_surface="Atlas Industrial LLC",
                        attribute_surface="commissioning support",
                        value_type="boolean",
                        value_raw="commissioning support is available",
                        value_norm="true",
                        modality="specification",
                    ),
                ),
            ),
        ),
    ),
    "docs/techdoc/pkl40-rukovodstvo-ru.md": DocMeta(
        title="# Контроллер ПКЛ-40. Руководство по эксплуатации",
        sections=("## Общие указания", "## Электрические параметры"),
        narratives=(
            Narrative(
                "Контроллер ПКЛ-40 использует электромагнитный датчик расхода ДФ-7 в качестве "
                "основного источника данных о расходе.",
                mentions=(("e-ctrl-pkl40", "ПКЛ-40"), ("e-sensor-df7", "ДФ-7")),
                relations=(("ПКЛ-40", "uses", "ДФ-7"),),
            ),
            Narrative(
                "Диспетчеризация выполняется в SCADA-пакете «Вектор»; не путайте его с блоком "
                "управления Вектор-М предыдущего поколения.",
                mentions=(
                    ("e-sw-vektor-scada", "Вектор"),
                    ("e-ctrl-vektor-m", "Вектор-М"),
                ),
            ),
        ),
    ),
    "docs/techdoc/vikhr120-datasheet-en.md": DocMeta(
        title="# Vikhr-120 Slurry Pump — Technical Datasheet",
        sections=("## Overview", "## Duty Points", "## Materials"),
        narratives=(
            Narrative(
                "The Vikhr-120 is a slurry pump designed for abrasive media.",
                mentions=(("e-pump-vikhr120", "Vikhr-120"),),
            ),
            Narrative(
                "Replacement impellers are supplied by Mercury Hydraulics Ltd; note that the "
                "Mercury P-50 dosing pump uses a separate spare-parts catalogue.",
                mentions=(
                    ("e-vendor-mercury", "Mercury Hydraulics Ltd"),
                    ("e-pump-mercury-p50", "Mercury P-50 dosing pump"),
                ),
            ),
            Narrative(
                "For aggressive media, refer to the Vikhr-120K corrosion-resistant pump, which "
                "has its own datasheet.",
                mentions=(("e-pump-vikhr120k", "Vikhr-120K corrosion-resistant pump"),),
            ),
        ),
    ),
    "docs/techdoc/zd25-pasport-ru.md": DocMeta(
        title="# Паспорт. Задвижка ЗД-25",
        sections=("## Назначение", "## Технические характеристики"),
        narratives=(
            Narrative(
                "Настоящий паспорт распространяется на задвижку ЗД-25 клинового типа с ручным "
                "приводом.",
                mentions=(("e-valve-zd25", "ЗД-25"),),
            ),
            Narrative(
                "Задвижка ЗД-25 должна соответствовать требованиям ТР-1108.",
                mentions=(("e-valve-zd25", "ЗД-25"), ("e-std-tr1108", "ТР-1108")),
                relations=(("ЗД-25", "conforms_to", "ТР-1108"),),
            ),
        ),
    ),
    "docs/techdoc/ns3000m-dopolnenie-ru.md": DocMeta(
        title="# Дополнение к паспорту. Насос-3000М",
        sections=(
            "## Общие сведения",
            "## Уплотнения и температурные режимы",
            "## Гидравлические параметры",
        ),
        narratives=(
            Narrative(
                "Насос-3000М — модернизированный центробежный насос, разработанный на базе "
                "изделия Насос-3000.",
                mentions=(
                    ("e-pump-ns3000m", "Насос-3000М"),
                    ("e-conc-centrifugal", "центробежный насос"),
                    ("e-pump-ns3000", "Насос-3000"),
                ),
                relations=(("Насос-3000М", "instance_of", "центробежный насос"),),
            ),
        ),
    ),
    "docs/textbook/hydraulics-basics-en.md": DocMeta(
        title="# Chapter 4. Hydraulics of Centrifugal Pumps",
        sections=("## 4.1 Suction Conditions and NPSH", "## 4.2 Efficiency and Noise"),
        narratives=(
            Narrative(
                "Throughout this chapter, the Nasos-3000 centrifugal pump is used as a "
                "worked example.",
                mentions=(("e-pump-ns3000", "Nasos-3000 centrifugal pump"),),
            ),
            Narrative(
                "A mechanical end-face seal, such as the GT-80 mechanical seal, limits leakage "
                "along the shaft.",
                mentions=(
                    ("e-conc-mech-seal", "mechanical end-face seal"),
                    ("e-seal-gt80", "GT-80 mechanical seal"),
                ),
                relations=(("GT-80 mechanical seal", "instance_of", "mechanical end-face seal"),),
            ),
            Narrative(
                "Cavitation and water hammer are the two failure modes every pump operator "
                "must understand.",
                mentions=(
                    ("e-conc-cavitation", "Cavitation"),
                    ("e-conc-waterhammer", "water hammer"),
                ),
            ),
        ),
    ),
    "docs/textbook/osnovy-gidravliki-ru.md": DocMeta(
        title="# Глава 3. Основы гидравлики насосных установок",
        sections=("## 3.1 Кавитационный запас", "## 3.2 КПД и гидравлический удар"),
        narratives=(
            Narrative(
                "В качестве сквозного примера в главе используется насос Насос-3000.",
                mentions=(("e-pump-ns3000", "Насос-3000"),),
            ),
            Narrative(
                "Гидравлический удар возникает при резком изменении скорости потока, а "
                "кавитация — при падении давления ниже давления насыщенных паров.",
                mentions=(
                    ("e-conc-waterhammer", "Гидравлический удар"),
                    ("e-conc-cavitation", "кавитация"),
                ),
            ),
        ),
    ),
    "docs/paper/cavitation-field-study-en.md": DocMeta(
        title="# Cavitation Onset in Field-Operated Centrifugal Pumps: A Two-Site Study",
        sections=("## Abstract", "## Method", "## Results", "## Conclusions"),
        narratives=(
            Narrative(
                "We report field measurements collected at the Sever pumping station and the "
                "Baltika coastal terminal under the Orion modernization program.",
                mentions=(
                    ("e-site-sever", "Sever pumping station"),
                    ("e-site-baltika", "Baltika coastal terminal"),
                    ("e-proj-orion", "Orion modernization program"),
                ),
            ),
            Narrative(
                "Reference calibration runs were performed on the Orion hydraulic test rig.",
                mentions=(("e-rig-orion", "Orion hydraulic test rig"),),
            ),
            Narrative(
                "Flow rates were logged with the DF-7 electromagnetic flow sensor.",
                mentions=(("e-sensor-df7", "DF-7 electromagnetic flow sensor"),),
            ),
        ),
    ),
    "docs/paper/issledovanie-kavitatsii-ru.md": DocMeta(
        title="# Полевое исследование кавитации на насосах Насос-3000 и Вихрь-120",
        sections=("## Аннотация", "## Методика", "## Результаты", "## Выводы"),
        narratives=(
            Narrative(
                "Работа выполнена на объектах программы «Орион»: насосной станции «Север» и "
                "терминале «Балтика».",
                mentions=(
                    ("e-proj-orion", "программы «Орион»"),
                    ("e-site-sever", "насосной станции «Север»"),
                    ("e-site-baltika", "терминале «Балтика»"),
                ),
            ),
            Narrative(
                "Расход измерялся датчиком ДФ-7, сигналы регистрировались в SCADA-пакете «Вектор».",
                mentions=(("e-sensor-df7", "ДФ-7"), ("e-sw-vektor-scada", "Вектор")),
            ),
            Narrative(
                "Авторы благодарят персонал насосной станции «Север» за содействие в "
                "проведении замеров.",
                mentions=(("e-site-sever", "насосной станции «Север»"),),
            ),
        ),
    ),
    "docs/email/orion-commissioning-en.eml": DocMeta(
        narratives=(
            Narrative(
                "Here is the summary of today's commissioning call for the Orion "
                "modernization program.",
                mentions=(("e-proj-orion", "Orion modernization program"),),
            ),
            Narrative(
                "Delta Fluid Controls confirmed that the Delta-2 pressure regulator ships "
                "together with the main batch.",
                mentions=(
                    ("e-vendor-delta", "Delta Fluid Controls"),
                    ("e-ctrl-delta2", "Delta-2 pressure regulator"),
                ),
            ),
        ),
    ),
    "docs/email/soglasovanie-priemki-ru.eml": DocMeta(
        narratives=(
            Narrative(
                "Направляю итоги совещания по приёмке оборудования в рамках программы «Орион».",
                mentions=(("e-proj-orion", "программы «Орион»"),),
            ),
            Narrative(
                "Представитель НПО «Север» подтвердил готовность отгрузки со склада насосной "
                "станции «Север».",
                mentions=(
                    ("e-vendor-sever", "НПО «Север»"),
                    ("e-site-sever", "насосной станции «Север»"),
                ),
            ),
        ),
    ),
    "docs/chat/ops-shift-log-en.txt": DocMeta(
        narratives=(
            Narrative(
                "The Orion hydraulic test rig is reserved for Thursday's NPSH runs.",
                mentions=(("e-rig-orion", "Orion hydraulic test rig"),),
            ),
            Narrative(
                "Mercury Hydraulics Ltd courier picked up the worn seal cartridge for analysis.",
                mentions=(("e-vendor-mercury", "Mercury Hydraulics Ltd"),),
            ),
        ),
    ),
    "docs/chat/zhurnal-smeny-ru.txt": DocMeta(
        narratives=(
            Narrative(
                "Приезжали специалисты НПО «Север», осмотрели задвижку ЗД-25.",
                mentions=(("e-vendor-sever", "НПО «Север»"), ("e-valve-zd25", "ЗД-25")),
            ),
            Narrative(
                "Показания снимали по SCADA-пакету «Вектор».",
                mentions=(("e-sw-vektor-scada", "Вектор"),),
            ),
        ),
    ),
}

EMAIL_META: dict[str, dict[str, str]] = {
    "docs/email/orion-commissioning-en.eml": {
        "From": "Mark Ellison <m.ellison@orion-program.example>",
        "To": "Orion commissioning group <commissioning@orion-program.example>",
        "Subject": "Orion commissioning — seals, dates, supplier",
        "Date": "Mon, 12 May 2025 10:15:00 +0300",
        "Message-ID": "<20250512-orion-commissioning-01@orion-program.example>",
        "greeting": "Team,",
        "signature": "Regards,\nMark Ellison\nOrion program office",
    },
    "docs/email/soglasovanie-priemki-ru.eml": {
        "From": "Ольга Смирнова <o.smirnova@sever-station.example>",
        "To": "Группа приёмки <priemka@orion-program.example>",
        "Subject": "Согласование приёмки оборудования — программа «Орион»",
        "Date": "Tue, 20 May 2025 14:40:00 +0300",
        "Message-ID": "<20250520-priemka-02@sever-station.example>",
        "greeting": "Коллеги, добрый день!",
        "signature": "С уважением,\nОльга Смирнова",
    },
}

CHAT_META: dict[str, dict[str, Any]] = {
    "docs/chat/ops-shift-log-en.txt": {
        "nicks": ["d.kuznetsov", "o.petrov", "s.wilkins"],
        "fillers": ["ack", "ok, noted", "will do"],
    },
    "docs/chat/zhurnal-smeny-ru.txt": {
        "nicks": ["a.orlova", "v.stepanov", "i.golubev"],
        "fillers": ["принято", "ок, спасибо", "понял"],
    },
}

#: extra renders for thin cells so every claim-eligible cell clears the
#: 12-passage floor with margin (default 3; techdoc is fact-rich at 2).
CELL_RENDERS: dict[tuple[str, str], int] = {
    ("techdoc", "en"): 2,
    ("techdoc", "ru"): 2,
    ("standard", "ru"): 4,
    ("textbook", "en"): 4,
    ("textbook", "ru"): 4,
    ("paper", "en"): 4,
    ("paper", "ru"): 5,
    ("email", "ru"): 4,
    ("chat", "ru"): 4,
}
DEFAULT_RENDERS = 3
SCOPED_RENDERS = 6  # scoped facts carry their scope in every render (60 total)

TAG_ORDER = ("scope_bearing", "hedged", "homonym", "cross_plane")

CLAIM_ELIGIBLE_CELLS: tuple[tuple[str, str], ...] = tuple(
    (st, lang)
    for st in ("contract", "standard", "techdoc", "textbook", "paper", "email", "chat")
    for lang in ("en", "ru")
)

#: Deterministic ``source_type -> authority_tier`` (M19). Pinned BY TEST to the
#: migration-0001 ``authority_tier_by_source_type`` seed, so a change to the
#: live table breaks the build instead of silently mislabelling gold poles.
AUTHORITY_TIER_BY_SOURCE_TYPE: dict[str, int] = {
    "contract": 1,
    "standard": 1,
    "techdoc": 2,
    "textbook": 2,
    "paper": 3,
    "html": 3,
    "email": 4,
    "chat": 4,
    "code": 3,
    "spreadsheet": 3,
    "other": 4,
}
_DEFAULT_AUTHORITY_TIER = 4

#: Cap on generated ``expected="none"`` negatives (T-W5). Deterministic stride
#: selection keeps the suite reviewable without biasing which pairs survive.
DEFAULT_MAX_NEGATIVES = 400


# ---------------------------------------------------------------------------
# render profile (T-W1): in-code tables + the worldspec's ``render`` blocks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RenderProfile:
    """Every lexicon lookup the renderer makes, resolved once per generation.

    Built by :func:`build_render_profile`: the in-code tables above are the
    base, the spec's ``render`` blocks are overlaid on top. A spec with no
    ``render`` blocks anywhere yields a profile that IS the in-code tables.
    """

    doc_meta: dict[str, DocMeta]
    email_meta: dict[str, dict[str, str]]
    chat_meta: dict[str, dict[str, Any]]
    per_fact_frames: dict[str, list[tuple[str, ...]]]
    attr_surface: dict[str, dict[str, str]]
    ru_noun_by_entity: dict[str, str]
    ru_noun_by_type: dict[str, str]
    scope_phrases: dict[tuple[str, str], dict[str, str]]
    attr_concept: dict[str, str]
    concept_leadins: dict[str, dict[str, list[tuple[str, str]]]]
    instance_leadins: dict[str, list[tuple[str, str, str]]]
    cell_renders: dict[tuple[str, str], int]
    default_renders: int
    scoped_renders: int
    status_frames: dict[tuple[str, str], list[str]]
    date_frames: dict[tuple[str, str], list[str]]
    hedges: dict[str, tuple[str, ...]]
    attr_family: dict[str, str]

    def attr_family_of(self, attr_name: str) -> str:
        declared = self.attr_family.get(attr_name)
        return declared if declared is not None else _attr_family(attr_name)


def _narrative_from_spec(ws_narrative) -> Narrative:
    return Narrative(
        text=ws_narrative.text,
        mentions=tuple((eid, surface) for eid, surface in ws_narrative.mentions),
        relations=tuple((s, p, o) for s, p, o in ws_narrative.relations),
        claims=tuple(
            NarrativeClaim(
                quote=c.quote,
                entity_surface=c.entity_surface,
                attribute_surface=c.attribute_surface,
                value_type=c.value_type,
                value_raw=c.value_raw,
                value_norm=c.value_norm,
                modality=c.modality,
                polarity=c.polarity,
                scope=dict(c.scope),
                source_confidence=c.source_confidence,
            )
            for c in ws_narrative.claims
        ),
    )


def build_render_profile(spec) -> RenderProfile:
    """Overlay the worldspec's ``render`` blocks onto the in-code fallbacks."""
    doc_meta = dict(DOC_META)
    email_meta = {k: dict(v) for k, v in EMAIL_META.items()}
    chat_meta = {k: dict(v) for k, v in CHAT_META.items()}
    for doc in spec.documents:
        r = getattr(doc, "render", None)
        if r is None:
            continue
        doc_meta[doc.path] = DocMeta(
            title=r.title,
            sections=tuple(r.sections),
            narratives=tuple(_narrative_from_spec(n) for n in r.narratives),
        )
        if r.email is not None:
            email_meta[doc.path] = {
                "From": r.email.from_,
                "To": r.email.to,
                "Subject": r.email.subject,
                "Date": r.email.date,
                "Message-ID": r.email.message_id,
                "greeting": r.email.greeting,
                "signature": r.email.signature,
            }
        if r.chat is not None:
            chat_meta[doc.path] = {"nicks": list(r.chat.nicks), "fillers": list(r.chat.fillers)}

    per_fact_frames = {k: list(v) for k, v in PER_FACT_FRAMES.items()}
    for fact in spec.facts:
        frames = getattr(fact, "render", None)
        if not frames:
            continue
        per_fact_frames[fact.id] = [
            (f.template, f.mention_surface, f.claim_surface)
            if f.claim_surface is not None
            else (f.template, f.mention_surface)
            for f in frames
        ]

    attr_surface = {k: dict(v) for k, v in ATTR_SURFACE.items()}
    attr_family: dict[str, str] = {}
    for attr in spec.attributes:
        if getattr(attr, "surface", None):
            attr_surface[attr.name] = dict(attr.surface)
        if getattr(attr, "frame_family", None):
            attr_family[attr.name] = attr.frame_family

    ru_noun_by_entity = dict(RU_NOUN_BY_ENTITY)
    for entity in spec.entities:
        if getattr(entity, "ru_noun", None):
            ru_noun_by_entity[entity.id] = entity.ru_noun

    wr = getattr(spec, "render", None)
    scope_phrases = {k: dict(v) for k, v in SCOPE_PHRASES.items()}
    attr_concept = dict(ATTR_CONCEPT)
    concept_leadins = {k: {lg: list(v) for lg, v in d.items()} for k, d in CONCEPT_LEADINS.items()}
    instance_leadins = {k: list(v) for k, v in INSTANCE_LEADINS.items()}
    cell_renders = dict(CELL_RENDERS)
    status_frames = {k: list(v) for k, v in STATUS_FRAMES.items()}
    date_frames = {k: list(v) for k, v in DATE_FRAMES.items()}
    hedges = dict(HEDGES)
    ru_noun_by_type = dict(RU_NOUN_BY_TYPE)
    default_renders, scoped_renders = DEFAULT_RENDERS, SCOPED_RENDERS

    if wr is not None:
        for sp in wr.scope_phrases:
            scope_phrases[(sp.key, sp.value)] = {"en": sp.en, "ru": sp.ru}
        attr_concept.update(wr.attr_concept)
        for cid, by_lang in wr.concept_leadins.items():
            concept_leadins.setdefault(cid, {})
            for lg, leadins in by_lang.items():
                concept_leadins[cid][lg] = [(x.text, x.surface) for x in leadins]
        for lg, leadins in wr.instance_leadins.items():
            instance_leadins[lg] = [(x.text, x.surface, x.entity or "") for x in leadins]
        for key, n in wr.cell_renders.items():
            st, _, lang = key.partition("/")
            cell_renders[(st, lang)] = n
        for key, frames in wr.status_frames.items():
            modality, _, lang = key.partition("/")
            status_frames[(modality, lang)] = list(frames)
        for key, frames in wr.date_frames.items():
            modality, _, lang = key.partition("/")
            date_frames[(modality, lang)] = list(frames)
        for lg, words in wr.hedges.items():
            hedges[lg] = tuple(words)
        ru_noun_by_type.update(wr.ru_noun_by_type)
        if wr.default_renders is not None:
            default_renders = wr.default_renders
        if wr.scoped_renders is not None:
            scoped_renders = wr.scoped_renders

    # The in-code fallbacks are W1's world: their lead-ins name W1 entity ids
    # that a second worldspec does not have. Keep only what RESOLVES against
    # this spec — a fallback that cannot resolve is not a fallback, it is a
    # KeyError at assembly time (or, worse, a mention of an entity the world
    # does not contain). Inert for w1, where everything resolves.
    known = set(entities_ids := {e.id for e in spec.entities})
    del entities_ids
    attr_concept = {a: c for a, c in attr_concept.items() if c in known}
    concept_leadins = {cid: v for cid, v in concept_leadins.items() if cid in known}
    instance_leadins = {lg: [x for x in v if x[2] in known] for lg, v in instance_leadins.items()}

    return RenderProfile(
        doc_meta=doc_meta,
        email_meta=email_meta,
        chat_meta=chat_meta,
        per_fact_frames=per_fact_frames,
        attr_surface=attr_surface,
        ru_noun_by_entity=ru_noun_by_entity,
        ru_noun_by_type=ru_noun_by_type,
        scope_phrases=scope_phrases,
        attr_concept=attr_concept,
        concept_leadins=concept_leadins,
        instance_leadins=instance_leadins,
        cell_renders=cell_renders,
        default_renders=default_renders,
        scoped_renders=scoped_renders,
        status_frames=status_frames,
        date_frames=date_frames,
        hedges=hedges,
        attr_family=attr_family,
    )


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------


@dataclass
class Draft:
    """One passage before final placement (prefix/offsets added at assembly)."""

    leadin: str | None
    sentence: str
    claim: dict[str, Any] | None
    mentions: list[Mention]
    relations: list[Relation] = field(default_factory=list)
    narrative_claims: list[NarrativeClaim] = field(default_factory=list)
    #: T-W5: which planted fact this passage realizes (None for narratives).
    fact_id: str | None = None
    # --- T-W7 paired render: the drawn realization, replayable by a twin -----
    #: 0-based index of this render among the fact's renders.
    render_index: int | None = None
    #: index into the fact's resolved frame list that produced ``sentence``.
    frame_index: int | None = None
    #: the entity surface drawn for this render.
    surface: str | None = None
    #: the hedge word prefixed to ``value_raw`` (None when not hedged).
    hedge: str | None = None


def _surface_pool(entity, lang: str) -> list[str]:
    if lang == "ru":
        pool = [a.alias for a in entity.aliases if a.language == "ru"]
        return pool or [entity.canonical_name]
    pool = [entity.canonical_name] + [a.alias for a in entity.aliases if a.language == "en"]
    return pool


def _ru_noun(entity, profile: RenderProfile) -> str:
    return profile.ru_noun_by_entity.get(entity.id) or profile.ru_noun_by_type.get(
        entity.type, "изделия"
    )


def _scope_suffix(scope: dict[str, str], lang: str, profile: RenderProfile) -> str:
    if not scope:
        return ""
    parts = []
    for key, value in sorted(scope.items()):
        phrase = profile.scope_phrases.get((key, value))
        parts.append(phrase[lang] if phrase else f"{key}: {value}")
    return " (" + "; ".join(parts) + ")"


def _attr_family(attr_name: str) -> str:
    if attr_name == "status":
        return "status"
    if attr_name == "commissioning_date":
        return "date"
    return "generic"


def _render_count(fact, cell: tuple[str, str], frames_len: int, profile: RenderProfile) -> int:
    if fact.scope:
        return profile.scoped_renders
    if fact.id in profile.per_fact_frames:
        return min(4, frames_len)
    if profile.attr_family_of(fact.attribute) in ("status", "date"):
        return min(3, frames_len)
    return profile.cell_renders.get(cell, profile.default_renders)


def _claim_drafts_for_fact(
    fact,
    doc,
    entity,
    attr,
    rng: random.Random | None,
    profile: RenderProfile,
    entities: dict[str, Any],
    *,
    mirror: list[Draft] | None = None,
) -> list[Draft]:
    """Render one fact into its passages.

    ``mirror`` (T-W7) replays another fact's already-drawn realization instead
    of drawing a new one: same render count, same frame index, same entity
    surface, same hedging, same lead-in. It consumes NO randomness — that is
    what lets a near-dupe VARIANT document be built without disturbing the
    single seeded stream the rest of the corpus is drawn from.
    """
    lang = doc.language
    cell = (doc.source_type, lang)
    try:
        attr_surface = profile.attr_surface[fact.attribute][lang]
    except KeyError:
        raise GenerationError(
            f"{fact.id}: no {lang!r} surface for attribute {fact.attribute!r} — declare it as "
            f"the attribute's render `surface` block in the worldspec"
        ) from None
    scope_txt = _scope_suffix(fact.scope, lang, profile)
    family = profile.attr_family_of(fact.attribute)

    per_fact = profile.per_fact_frames.get(fact.id)
    if per_fact is not None:
        # (template, mention surface[, claim entity_surface when it differs])
        frames: list[tuple[str, str | None, str | None]] = [
            (entry[0], entry[1], entry[2] if len(entry) > 2 else None) for entry in per_fact
        ]
    elif family == "status":
        frames = [(tpl, None, None) for tpl in _frames_or_die(profile.status_frames, fact, lang)]
    elif family == "date":
        frames = [(tpl, None, None) for tpl in _frames_or_die(profile.date_frames, fact, lang)]
    else:
        pool = GENERIC_FRAMES[fact.modality][lang]
        if attr.value_type != "quantity":
            pool = [f for f in pool if not f[1]]
        frames = [(tpl, None, None) for tpl, _ in pool]

    if mirror is None:
        count = _render_count(fact, cell, len(frames), profile)
        order = list(range(len(frames)))
        rng.shuffle(order)
        frame_choice = [order[i % len(frames)] for i in range(count)]
    else:
        count = len(mirror)
        frame_choice = [(m.frame_index or 0) % len(frames) for m in mirror]

    hedge_ok = (
        attr.value_type == "quantity"
        and fact.modality in HEDGEABLE_MODALITIES
        and fact.source_confidence == "asserted"
    )
    concept_id = profile.attr_concept.get(fact.attribute)
    if (
        fact.attribute == "operating_temp_max"
        and "seal" in fact.scope
        and "e-conc-mech-seal" in entities
    ):
        concept_id = "e-conc-mech-seal"
    if concept_id is not None and (fact.entity == concept_id or entity.entity_class == "concept"):
        concept_id = None
    if concept_id is not None and not profile.concept_leadins.get(concept_id, {}).get(lang):
        concept_id = None
    instance_leadin_ok = (
        entity.entity_class == "concept"
        and per_fact is None
        and fact.modality in ("principle", "requirement")
        and bool(profile.instance_leadins.get(lang))
    )

    drafts: list[Draft] = []
    for i in range(count):
        template, surface_override, claim_surface_override = frames[frame_choice[i]]
        mirrored = mirror[i] if mirror is not None else None
        hedged = hedge_ok and (i % 2 == 1 if mirrored is None else mirrored.hedge is not None)

        if mirrored is None:
            surface = surface_override or rng.choice(_surface_pool(entity, lang))
        else:
            surface = surface_override or mirrored.surface or entity.canonical_name
        val = fact.value_raw
        confidence = fact.source_confidence
        hedge: str | None = None
        if hedged:
            hedge = rng.choice(profile.hedges[lang]) if mirrored is None else mirrored.hedge
            val = f"{hedge} {val}"
            confidence = "approximate"

        article = "an" if attr_surface[0].lower() in "aeiou" else "a"
        slots = {
            "attr": attr_surface,
            "attr_cap": attr_surface[0].upper() + attr_surface[1:],
            "a_attr": f"{article} {attr_surface}",
            "val": val,
            "scope": scope_txt,
            "ent": surface,
            "ent_the": f"the {surface}",
            "ent_the_cap": f"The {surface}",
        }
        if lang == "ru":
            if entity.entity_class == "concept":
                slots["ent_g"] = f"оборудования класса «{surface}»"
            else:
                slots["ent_g"] = f"{_ru_noun(entity, profile)} {surface}"
        sentence = template.format(**slots)

        leadin: str | None = None
        mentions: list[Mention] = [(fact.entity, surface)]
        if mirrored is not None:
            # Replay the twin's lead-in verbatim (scaffold prose about a
            # concept/instance entity — valid for the mirrored fact, and
            # keeping it is exactly what makes the two documents near-identical).
            leadin = mirrored.leadin
            mentions.extend(mirrored.mentions[1:])
        elif concept_id is not None and i == min(1, count - 1):
            text, concept_surface = rng.choice(profile.concept_leadins[concept_id][lang])
            leadin = text
            mentions.append((concept_id, concept_surface))
        elif instance_leadin_ok and i in (1, 3) and i < count:
            text, inst_surface, inst_id = rng.choice(profile.instance_leadins[lang])
            leadin = text
            mentions.append((inst_id, inst_surface))

        claim = {
            "entity_surface": claim_surface_override or surface,
            "attribute_surface": attr_surface,
            "attribute_hint": None,
            "value_type": attr.value_type,
            "value_raw": val,
            "value_norm": fact.value_norm,
            "modality": fact.modality,
            "polarity": fact.polarity,
            "scope": dict(fact.scope),
            "source_confidence": confidence,
        }
        drafts.append(
            Draft(
                leadin=leadin,
                sentence=sentence,
                claim=claim,
                mentions=mentions,
                fact_id=fact.id,
                render_index=i,
                frame_index=frame_choice[i],
                surface=surface,
                hedge=hedge,
            )
        )
    return drafts


def _frames_or_die(table: dict[tuple[str, str], list[str]], fact, lang: str) -> list[str]:
    frames = table.get((fact.modality, lang))
    if not frames:
        raise GenerationError(
            f"{fact.id}: no frames for ({fact.modality!r}, {lang!r}) in this attribute's frame "
            f"family — declare them in the worldspec's render.status_frames/date_frames"
        )
    return frames


def _narrative_draft(narrative: Narrative) -> Draft:
    return Draft(
        leadin=None,
        sentence=narrative.text,
        claim=None,
        mentions=list(narrative.mentions),
        relations=list(narrative.relations),
        narrative_claims=list(narrative.claims),
    )


def _passage_record(
    draft: Draft,
    doc,
    doc_char_start: int,
    prefix: str,
    entities: dict[str, Any],
    homonym_ids: frozenset[str],
) -> dict[str, Any]:
    leadin_part = f"{draft.leadin} " if draft.leadin else ""
    text = f"{prefix}{leadin_part}{draft.sentence}"

    claims: list[dict[str, Any]] = []
    if draft.claim is not None:
        start = len(prefix) + len(leadin_part)
        claim = dict(draft.claim)
        claim["span"] = {
            "quote": draft.sentence,
            "char_start": start,
            "char_end": start + len(draft.sentence),
        }
        claims.append(claim)
    for nc in draft.narrative_claims:
        rel_start = draft.sentence.find(nc.quote)
        if rel_start < 0:  # authoring error — fail loud, never emit ungrounded gold
            raise GenerationError(
                f"narrative claim quote not found in sentence ({doc.path}): {nc.quote!r}"
            )
        start = len(prefix) + len(leadin_part) + rel_start
        claims.append(
            {
                "entity_surface": nc.entity_surface,
                "attribute_surface": nc.attribute_surface,
                "attribute_hint": None,
                "value_type": nc.value_type,
                "value_raw": nc.value_raw,
                "value_norm": nc.value_norm,
                "modality": nc.modality,
                "polarity": nc.polarity,
                "scope": dict(nc.scope),
                "source_confidence": nc.source_confidence,
                "span": {
                    "quote": nc.quote,
                    "char_start": start,
                    "char_end": start + len(nc.quote),
                },
            }
        )

    gold_entities: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entity_id, surface in draft.mentions:
        if surface in seen:
            continue
        seen.add(surface)
        entity = entities[entity_id]
        gold_entities.append(
            {
                "surface": surface,
                "entity_class": entity.entity_class,
                "type_guess": entity.type,
                "identifiers": {},
            }
        )

    relations = [
        {"subj_surface": s, "predicate": p, "obj_surface": o, "quote": draft.sentence}
        for s, p, o in draft.relations
    ]

    tags: list[str] = []
    if any(c["scope"] for c in claims):
        tags.append("scope_bearing")
    if any(c["source_confidence"] != "asserted" for c in claims):
        tags.append("hedged")
    if any(entity_id in homonym_ids for entity_id, _ in draft.mentions):
        tags.append("homonym")
    classes = {entities[eid].entity_class for eid, _ in draft.mentions}
    if classes == {"concept", "instance"}:
        tags.append("cross_plane")

    return {
        "id": "",  # assigned globally after all docs are built
        "text": text,
        "doc": doc.path,
        "doc_char_start": doc_char_start,
        "source_type": doc.source_type,
        "language": doc.language,
        "tags": tags,
        "entities": gold_entities,
        "relations": relations,
        "claims": claims,
    }


# ---------------------------------------------------------------------------
# document assembly
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DocLayout:
    """The rng-drawn arrangement of one document, replayable by its near-dupe twin.

    ``order`` is the post-shuffle sequence of claim drafts as ``(fact_id,
    render_index)`` keys; the chat fields record the per-line draws
    :func:`_build_chat` makes. Replaying a layout consumes no randomness, so a
    variant document can be rebuilt from its base's realization without moving
    the single seeded stream every other document is drawn from.
    """

    order: tuple[tuple[str | None, int | None], ...]
    nicks: tuple[str, ...] = ()
    filler_positions: tuple[int, ...] = ()
    minute_steps: tuple[int, ...] = ()


def _draft_keys(claim_drafts: list[Draft]) -> tuple[tuple[str | None, int | None], ...]:
    return tuple((d.fact_id, d.render_index) for d in claim_drafts)


def _split_even(items: list[Any], n: int) -> list[list[Any]]:
    base, rem = divmod(len(items), n)
    chunks: list[list[Any]] = []
    pos = 0
    for i in range(n):
        size = base + (1 if i < rem else 0)
        chunks.append(items[pos : pos + size])
        pos += size
    return chunks


def _build_md(
    doc,
    claim_drafts: list[Draft],
    meta: DocMeta,
    rng: random.Random | None,
    *,
    layout: DocLayout | None = None,
):
    """Markdown docs: title, intro narrative, sections with distributed passages."""
    if layout is None:
        rng.shuffle(claim_drafts)
    narratives = [_narrative_draft(n) for n in meta.narratives]
    intro, extras = narratives[0], narratives[1:]

    sections = list(meta.sections) or ["## Содержание" if doc.language == "ru" else "## Content"]
    chunks = _split_even(claim_drafts, len(sections))
    for j, extra in enumerate(extras):
        chunks[j % len(chunks)].append(extra)

    blocks: list[tuple[str, Draft | None]] = [(meta.title or f"# {doc.path}", None), ("", intro)]
    for header, chunk in zip(sections, chunks, strict=True):
        blocks.append((header, None))
        blocks.extend(("", d) for d in chunk)
    content, placed = _assemble(doc, blocks, separator="\n\n")
    return content, placed, DocLayout(order=_draft_keys(claim_drafts))


def _build_eml(
    doc,
    claim_drafts: list[Draft],
    meta: DocMeta,
    rng: random.Random | None,
    profile,
    *,
    layout: DocLayout | None = None,
):
    """RFC-822 .eml: headers, greeting, body paragraphs, signature."""
    if layout is None:
        rng.shuffle(claim_drafts)
    email_meta = profile.email_meta[doc.path]
    headers = "\n".join(
        [
            f"From: {email_meta['From']}",
            f"To: {email_meta['To']}",
            f"Subject: {email_meta['Subject']}",
            f"Date: {email_meta['Date']}",
            f"Message-ID: {email_meta['Message-ID']}",
            "MIME-Version: 1.0",
            "Content-Type: text/plain; charset=utf-8",
            "Content-Transfer-Encoding: 8bit",
        ]
    )
    narratives = [_narrative_draft(n) for n in meta.narratives]
    intro, extras = narratives[0], narratives[1:]

    body: list[Draft] = [intro, *claim_drafts]
    for j, extra in enumerate(extras, start=1):
        pos = 1 + j * (len(claim_drafts) + 1) // (len(extras) + 1)
        body.insert(min(pos, len(body)), extra)

    blocks: list[tuple[str, Draft | None]] = [(headers, None), (email_meta["greeting"], None)]
    blocks.extend(("", d) for d in body)
    blocks.append((email_meta["signature"], None))
    content, placed = _assemble(doc, blocks, separator="\n\n")
    return content, placed, DocLayout(order=_draft_keys(claim_drafts))


def _build_chat(
    doc,
    claim_drafts: list[Draft],
    meta: DocMeta,
    rng: random.Random | None,
    profile,
    *,
    layout: DocLayout | None = None,
):
    """Chat transcript: one timestamped message line per passage + filler lines."""
    if layout is None:
        rng.shuffle(claim_drafts)
    chat_meta = profile.chat_meta[doc.path]
    narratives = [_narrative_draft(n) for n in meta.narratives]

    ordered: list[Draft | str] = []
    ordered.append(narratives[0])
    ordered.extend(claim_drafts)
    for j, extra in enumerate(narratives[1:], start=1):
        ordered.insert(min(len(ordered), j * (len(claim_drafts) // 2 + 1)), extra)
    fillers = list(chat_meta["fillers"])
    if layout is not None and len(layout.filler_positions) != len(fillers):
        raise GenerationError(
            f"{doc.path}: cannot replay a chat layout with "
            f"{len(layout.filler_positions)} filler slots into a document with {len(fillers)}"
        )
    filler_positions: list[int] = []
    for k, filler in enumerate(fillers):
        pos = rng.randrange(1, len(ordered) + 1) if layout is None else layout.filler_positions[k]
        filler_positions.append(pos)
        ordered.insert(pos, filler)

    if layout is not None and len(layout.nicks) != len(ordered):
        raise GenerationError(
            f"{doc.path}: cannot replay a chat layout of {len(layout.nicks)} lines into a "
            f"document of {len(ordered)} lines"
        )
    hour, minute = 8, 5
    nicks: list[str] = []
    minute_steps: list[int] = []
    blocks: list[tuple[str, Draft | None]] = []
    for k, item in enumerate(ordered):
        nick = rng.choice(chat_meta["nicks"]) if layout is None else layout.nicks[k]
        nicks.append(nick)
        prefix = f"[{hour:02d}:{minute:02d}] {nick}: "
        step = rng.randint(2, 9) if layout is None else layout.minute_steps[k]
        minute_steps.append(step)
        minute += step
        hour, minute = hour + minute // 60, minute % 60
        if isinstance(item, str):
            blocks.append((f"{prefix}{item}", None))
        else:
            blocks.append((prefix, item))
    content, placed = _assemble(doc, blocks, separator="\n")
    return (
        content,
        placed,
        DocLayout(
            order=_draft_keys(claim_drafts),
            nicks=tuple(nicks),
            filler_positions=tuple(filler_positions),
            minute_steps=tuple(minute_steps),
        ),
    )


def _build_document(
    doc,
    claim_drafts: list[Draft],
    meta: DocMeta,
    rng: random.Random | None,
    profile: RenderProfile,
    *,
    layout: DocLayout | None = None,
):
    """Dispatch to the right builder for a document's ``source_type``."""
    if doc.source_type == "email":
        return _build_eml(doc, claim_drafts, meta, rng, profile, layout=layout)
    if doc.source_type == "chat":
        return _build_chat(doc, claim_drafts, meta, rng, profile, layout=layout)
    return _build_md(doc, claim_drafts, meta, rng, layout=layout)


# ---------------------------------------------------------------------------
# T-W7 — near-dupe paired render (gap G-c)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NearDupePair:
    """A ``near_dupe`` anomaly whose two members can share ONE realization."""

    anomaly_id: str
    base: str
    variant: str
    divergence: str | None
    shared_fact_ids: tuple[str, ...]
    base_only: str
    variant_only: str


@dataclass
class _BaseRealization:
    """Everything a variant document needs to replay its base's render."""

    drafts_by_fact: dict[str, list[Draft]]
    layout: DocLayout


def near_dupe_pairs(spec, profile: RenderProfile) -> tuple[dict[str, NearDupePair], dict[str, str]]:
    """Which ``near_dupe`` rows can be rendered as a real pair, and why not.

    Returns ``(by_variant_path, ineligible_reason_by_anomaly_id)``. A pair is
    eligible only when the two documents can genuinely differ in ONE planted
    way: same cell, both generator-rendered, the base generated first, at least
    one shared fact, and EXACTLY one fact on each side that the other lacks —
    the divergence — on the same entity. Anything else keeps the historical
    independent render (so the pilot world's degenerate row still generates)
    and is reported instead of silently pretending to be a near-dupe.
    """
    docs = {d.path: d for d in spec.documents}
    order = {d.path: i for i, d in enumerate(spec.documents) if d.owner == "generator"}
    facts = {f.id: f for f in spec.facts}
    facts_by_doc: dict[str, set[str]] = {}
    for f in spec.facts:
        for path in f.docs:
            facts_by_doc.setdefault(path, set()).add(f.id)

    pairs: dict[str, NearDupePair] = {}
    ineligible: dict[str, str] = {}
    for an in sorted(spec.anomalies, key=lambda a: a.id):
        if an.kind != "near_dupe":
            continue
        if len(an.docs) != 2 or an.docs[0] == an.docs[1]:
            ineligible[an.id] = f"expected exactly 2 distinct documents, got {an.docs}"
            continue
        base_path, variant_path = an.docs
        base, variant = docs.get(base_path), docs.get(variant_path)
        if base is None or variant is None:
            ineligible[an.id] = "one member is not a declared document"
            continue
        if base.owner != "generator" or variant.owner != "generator":
            ineligible[an.id] = "both members must be generator-rendered"
            continue
        if (base.source_type, base.language) != (variant.source_type, variant.language):
            ineligible[an.id] = (
                f"members sit in different cells ({base.source_type}/{base.language} vs "
                f"{variant.source_type}/{variant.language})"
            )
            continue
        if order.get(base_path, -1) >= order.get(variant_path, -1):
            ineligible[an.id] = "the base member must be declared before the variant"
            continue
        base_facts = facts_by_doc.get(base_path, set())
        variant_facts = facts_by_doc.get(variant_path, set())
        shared = base_facts & variant_facts
        base_only = sorted(base_facts - variant_facts)
        variant_only = sorted(variant_facts - base_facts)
        if not shared:
            ineligible[an.id] = "the two members share zero facts"
            continue
        if len(base_only) != 1 or len(variant_only) != 1:
            ineligible[an.id] = (
                f"a near-dupe must plant EXACTLY one divergence; found {len(base_only)} "
                f"base-only and {len(variant_only)} variant-only facts"
            )
            continue
        fa, fb = facts[base_only[0]], facts[variant_only[0]]
        if fa.entity != fb.entity:
            ineligible[an.id] = (
                f"the divergent facts sit on different entities ({fa.entity} vs {fb.entity}); "
                f"the variant cannot reuse the base's entity surface"
            )
            continue
        base_meta = profile.doc_meta.get(base_path)
        variant_meta = profile.doc_meta.get(variant_path)
        if base_meta is None or variant_meta is None:
            ineligible[an.id] = "one member has no render metadata"
            continue
        if len(base_meta.narratives) != len(variant_meta.narratives) or len(
            base_meta.sections
        ) != len(variant_meta.sections):
            ineligible[an.id] = "the two members have different scaffold shapes"
            continue
        if base.source_type == "chat":
            bm, vm = profile.chat_meta.get(base_path, {}), profile.chat_meta.get(variant_path, {})
            if len(bm.get("fillers", ())) != len(vm.get("fillers", ())):
                ineligible[an.id] = "the two chat members have different filler counts"
                continue
        pairs[variant_path] = NearDupePair(
            anomaly_id=an.id,
            base=base_path,
            variant=variant_path,
            divergence=an.divergence,
            shared_fact_ids=tuple(sorted(shared)),
            base_only=base_only[0],
            variant_only=variant_only[0],
        )
    return pairs, ineligible


def _paired_render(
    doc,
    meta: DocMeta,
    pair: NearDupePair,
    base: _BaseRealization,
    facts: list[Any],
    entities: dict[str, Any],
    attrs: dict[str, Any],
    profile: RenderProfile,
):
    """Rebuild a variant document from its base's realization (no randomness).

    Shared facts re-render to byte-identical sentences; the divergent fact
    re-renders through the base's frame/surface/hedge decisions so that ONLY
    the planted dimension (value, date or scope) moves.
    """
    variant_to_base = {fid: fid for fid in pair.shared_fact_ids}
    variant_to_base[pair.variant_only] = pair.base_only
    base_to_variant = {v: k for k, v in variant_to_base.items()}

    drafts_by_fact: dict[str, list[Draft]] = {}
    for fact in facts:
        base_fact_id = variant_to_base.get(fact.id)
        if base_fact_id is None:  # pragma: no cover - eligibility forbids it
            raise GenerationError(
                f"{doc.path}: fact {fact.id} is not covered by near-dupe pair {pair.anomaly_id}"
            )
        drafts_by_fact[fact.id] = _claim_drafts_for_fact(
            fact,
            doc,
            entities[fact.entity],
            attrs[fact.attribute],
            None,
            profile,
            entities,
            mirror=base.drafts_by_fact[base_fact_id],
        )

    ordered: list[Draft] = []
    for fact_id, render_index in base.layout.order:
        variant_fact_id = base_to_variant[fact_id]
        ordered.append(drafts_by_fact[variant_fact_id][render_index])
    content, placed, _ = _build_document(doc, ordered, meta, None, profile, layout=base.layout)
    return content, placed, drafts_by_fact


def _assemble(doc, blocks: list[tuple[str, Draft | None]], *, separator: str):
    """Join blocks into file text, materializing passage records with offsets.

    A block is either (literal text, None) or (prefix, Draft) — for drafts the
    block text is prefix + rendered passage, and the passage's doc_char_start
    is the block's offset in the final file text.
    """
    rendered: list[str] = []
    pending: list[tuple[int, str, Draft]] = []  # (block index, prefix, draft)
    for text, draft in blocks:
        if draft is None:
            rendered.append(text)
        else:
            pending.append((len(rendered), text, draft))
            leadin_part = f"{draft.leadin} " if draft.leadin else ""
            rendered.append(f"{text}{leadin_part}{draft.sentence}")

    offsets: list[int] = []
    pos = 0
    for block in rendered:
        offsets.append(pos)
        pos += len(block) + len(separator)
    content = separator.join(rendered) + "\n"
    return content, [(offsets[i], prefix, draft) for i, prefix, draft in pending]


# ---------------------------------------------------------------------------
# generation entry point
# ---------------------------------------------------------------------------


_PATCH_STEP_RE = re.compile(r"([a-z_]+)(?:\[(\d+)\])?$")


def _apply_revalidation_patch(passages: list[dict], worldspec_path: Path) -> int:
    """Apply the committed leg-1 revalidation patch (session 58, D-IMPL-226) if present.

    The patch file is bound to ONE worldspec file by name
    (``<worldspec path minus .json>.revalidation-patch.jsonl``, e.g.
    ``worldspec-w2.revalidation-patch.jsonl``) so only the world it was written for is
    patched — the pilot worldspec in the same directory and test worlds regenerate
    unpatched. Each row is ``{"id", "path", "old", "new"}``; a row applies ONLY when the
    generator's value equals ``old`` — a mismatched row is SKIPPED (variant worlds built
    from the same worldspec, e.g. the unpaired-render test world, legitimately diverge on
    near-dupe docs). A skipped row on the canonical world surfaces loudly anyway: the
    regenerated bytes then differ from the committed gold and the byte-parity ownership
    tests fail. This is not hand-patching the emitted file: the committed gold equals the
    generator's output *including* this step.
    """
    wp = Path(worldspec_path)
    patch_path = wp.with_name(wp.name.removesuffix(".json") + ".revalidation-patch.jsonl")
    if not patch_path.is_file():
        return 0
    index_by_id = {p["id"]: i for i, p in enumerate(passages) if "id" in p}
    detached: set[str] = set()
    applied = 0
    for lineno, line in enumerate(patch_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        idx = index_by_id.get(row["id"])
        if idx is None:
            raise GenerationError(f"{patch_path.name}:{lineno}: unknown passage id {row['id']!r}")
        if row["id"] not in detached:
            # Sibling passages of one fact SHARE claim/value_norm dict objects; a patch on
            # one would silently mutate its siblings. Detach the record before touching it.
            passages[idx] = copy.deepcopy(passages[idx])
            detached.add(row["id"])
        target: Any = passages[idx]
        steps = row["path"].split(".")
        for step in steps[:-1]:
            m = _PATCH_STEP_RE.fullmatch(step)
            if m is None:
                raise GenerationError(f"{patch_path.name}:{lineno}: bad path step {step!r}")
            target = target[m.group(1)]
            if m.group(2) is not None:
                target = target[int(m.group(2))]
        m = _PATCH_STEP_RE.fullmatch(steps[-1])
        if m is None:
            raise GenerationError(f"{patch_path.name}:{lineno}: bad path step {steps[-1]!r}")
        if m.group(2) is not None:
            target = target[m.group(1)]
            key: Any = int(m.group(2))
        else:
            key = m.group(1)
        if target[key] != row["old"]:
            continue  # a variant world; the canonical world's byte-parity tests catch skips
        target[key] = row["new"]
        applied += 1
    return applied


def generate(
    *,
    worldspec_path: Path,
    eval_root: Path,
    seed: int,
    corpus_root: Path | None = None,
    gold_root: Path | None = None,
    profile_name: str | None = None,
    max_negatives: int = DEFAULT_MAX_NEGATIVES,
    run_gold: bool = False,
) -> dict[str, Any]:
    """Generate corpus docs + extraction gold under ``eval_root``; return a summary.

    ``corpus_root`` / ``gold_root`` default to ``<eval_root>/corpus`` and
    ``<eval_root>/gold`` — the shipped w1 layout. The W2 world overrides both
    to the self-contained ``eval/synthetic-run/`` tree of plan §2.0.
    """
    ws_tool = _load_worldspec_tool()
    spec = ws_tool.load_worldspec(Path(worldspec_path))
    # OI-165: hashed ONCE from the source bytes, before anything can re-serialize the spec —
    # a re-serialized hash would pin a normalization, not the file the owner edited.
    worldspec_sha256 = hashlib.sha256(Path(worldspec_path).read_bytes()).hexdigest()
    prof = ws_tool.get_profile(profile_name or spec.profile)
    if run_gold:
        ws_tool.assert_run_gold_allowed(prof)
    violations = ws_tool.validate_worldspec(spec, profile=prof)
    if violations:
        raise GenerationError(f"worldspec invalid ({len(violations)} violations): {violations[:5]}")

    rng = random.Random(seed)
    eval_root = Path(eval_root)
    corpus_root = Path(corpus_root) if corpus_root is not None else eval_root / "corpus"
    gold_root = Path(gold_root) if gold_root is not None else eval_root / "gold"
    gold_dir = gold_root / "extraction"
    render_profile = build_render_profile(spec)

    entities = {e.id: e for e in spec.entities}
    attrs = {a.name: a for a in spec.attributes}
    homonym_ids = frozenset(
        eid for a in spec.anomalies if a.kind == "homonym" for eid in a.entities
    )
    facts_by_doc: dict[str, list[Any]] = {}
    for fact in spec.facts:
        for doc_path in fact.docs:
            facts_by_doc.setdefault(doc_path, []).append(fact)

    generator_docs = [d for d in spec.documents if d.owner == "generator"]
    passages: list[dict[str, Any]] = []
    doc_entries: list[dict[str, Any]] = []
    #: T-W5 (gap G-a): fact id -> indices into ``passages``, in render order.
    fact_passages: dict[str, list[int]] = {}
    #: T-W6 (gap G-b): passage index -> the (entity id, surface) mentions that
    #: produced it. ``ExtractionPassage`` keeps only the surface, so without
    #: this the twin emitter could not tell WHICH entity a surface realizes.
    passage_mentions: list[tuple[Mention, ...]] = []
    #: T-W7 (gap G-c): the eligible near-dupe pairs, keyed by VARIANT path.
    nd_pairs, nd_ineligible = near_dupe_pairs(spec, render_profile)
    nd_bases = {p.base for p in nd_pairs.values()}
    base_realizations: dict[str, _BaseRealization] = {}

    for doc in generator_docs:
        meta = render_profile.doc_meta.get(doc.path)
        if meta is None:
            raise GenerationError(
                f"no render metadata for generator document {doc.path} — give the document a "
                f"`render` block in the worldspec (title/sections/narratives)"
            )
        claim_drafts: list[Draft] = []
        drafts_by_fact: dict[str, list[Draft]] = {}
        for fact in facts_by_doc.get(doc.path, []):
            drafts = _claim_drafts_for_fact(
                fact,
                doc,
                entities[fact.entity],
                attrs[fact.attribute],
                rng,
                render_profile,
                entities,
            )
            drafts_by_fact[fact.id] = drafts
            claim_drafts.extend(drafts)
        content, placed, layout = _build_document(doc, claim_drafts, meta, rng, render_profile)
        # T-W7: a near-dupe VARIANT is rebuilt from its base's realization. The
        # independent render above still ran, so the seeded stream advances
        # exactly as it always did and no other document moves a byte.
        pair = nd_pairs.get(doc.path)
        if pair is not None:
            content, placed, drafts_by_fact = _paired_render(
                doc,
                meta,
                pair,
                base_realizations[pair.base],
                facts_by_doc.get(doc.path, []),
                entities,
                attrs,
                render_profile,
            )
        if doc.path in nd_bases:
            base_realizations[doc.path] = _BaseRealization(
                drafts_by_fact=drafts_by_fact, layout=layout
            )

        out_path = corpus_root / doc.path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
        doc_entries.append(
            {
                "path": doc.path,
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "source_type": doc.source_type,
                "language": doc.language,
                "format": doc.format,
                "provenance": "synthetic",
                # OI-165 residual: the per-ROW content pin. `worldspec_version` is a
                # HAND-MAINTAINED string, so a content edit that forgets to bump it leaves a
                # row "matching" stale bytes. D3/D5 fragments already carry a content hash
                # (`render_binary_fixtures.w2_worldspec_pin`); D1/D2 rows carried only the
                # version, which is why T-M1's G14 needs the separate `worldspec-pin.json`
                # sidecar to cover them. Emitting it per row (not only at the top level) means
                # a row lifted out of the manifest keeps its pin.
                "worldspec_sha256": worldspec_sha256,
            }
        )
        for offset, prefix, draft in placed:
            if draft.fact_id is not None:
                fact_passages.setdefault(draft.fact_id, []).append(len(passages))
            passage_mentions.append(tuple(draft.mentions))
            passages.append(_passage_record(draft, doc, offset, prefix, entities, homonym_ids))

    for i, record in enumerate(passages, start=1):
        record["id"] = f"ext-{i:04d}"
    _apply_revalidation_patch(passages, Path(worldspec_path))
    models = [goldset.ExtractionPassage.model_validate(r) for r in passages]

    gold_dir.mkdir(parents=True, exist_ok=True)
    with (gold_dir / "passages.jsonl").open("w", encoding="utf-8") as fh:
        for model in models:
            fh.write(json.dumps(model.model_dump(mode="json"), ensure_ascii=False) + "\n")

    # The manifest is defined over EVERY *.jsonl directly in the suite dir (the
    # loader's file-discovery rule), so count all items — Task 14's
    # passages-authored.jsonl may land before or after this run. Later tasks
    # that touch gold re-run `km-eval hash --suite extraction --write` anyway.
    all_items = list(models)
    for extra_file in sorted(gold_dir.glob("*.jsonl")):
        if extra_file.name == "passages.jsonl":
            continue
        for lineno, line in enumerate(extra_file.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                all_items.append(goldset.ExtractionPassage.model_validate(json.loads(line)))
            except (json.JSONDecodeError, ValueError) as exc:
                raise GenerationError(
                    f"cannot build a consistent suite manifest: {extra_file.name}:{lineno} "
                    f"does not parse as an ExtractionPassage: {exc}"
                ) from exc

    strata = Counter(
        goldset.serialize_stratum("extraction", goldset.item_stratum("extraction", m))
        for m in all_items
    )
    # Preserve the manifest's non-derived fields across regeneration (parity
    # with runner.refresh_manifest): the annotation block is Task 16's M28
    # double-annotation record, and version/created are release metadata —
    # only the derived fields below are this generator's to recompute.
    manifest_path = gold_dir / "manifest.json"
    preserved: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GenerationError(
                f"existing {manifest_path} is unreadable — refusing to clobber it: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise GenerationError(f"existing {manifest_path} is not a JSON object")
        preserved = {k: raw[k] for k in ("version", "annotation", "created") if k in raw}
    manifest = goldset.SuiteManifest(
        suite="extraction",
        version=preserved.get("version", "1.0.0-synthetic"),
        provenance="synthetic",
        content_hash=goldset.compute_content_hash(gold_dir),
        item_count=len(all_items),
        strata_counts=dict(sorted(strata.items())),
        annotation=preserved.get("annotation", {}),
        created=preserved.get("created", date.today().isoformat()),
    )
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    doc_entries.sort(key=lambda e: e["path"])
    (corpus_root / "manifest-generated.json").write_text(
        json.dumps(
            {
                "tool": "eval/tools/generate_corpus.py",
                "seed": seed,
                # NOTE: no profile field here — this file is checked in for w1
                # and TestRegenerationOwnership's byte-identity guarantee covers
                # it. The profile is recorded in the worldspec and in
                # gold/anomalies.json instead.
                "worldspec_version": spec.version,
                # OI-165 residual: the content pin that `worldspec_version` is not (see the
                # per-row comment above). Same digest as `render_binary_fixtures`' D3/D5 pin.
                "worldspec_sha256": worldspec_sha256,
                "documents": doc_entries,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    # The plan's named gate — ``runner.worldspec_realization_violations`` — reads
    # ``<corpus_root>/worldspec.json`` and returns [] when it is absent. W2's
    # spec is ``worldspec-w2.json``, so km-eval would score the W2 tree with a
    # SILENTLY VACUOUS realization gate. Land the resolved spec at the name the
    # runner looks for (raw byte copy, never a re-serialization, so the two
    # files cannot drift). Skipped when the source already IS that file (w1),
    # which keeps eval/corpus/worldspec.json untouched.
    landed_spec = corpus_root / "worldspec.json"
    source_spec = Path(worldspec_path)
    if landed_spec.resolve() != source_spec.resolve():
        landed_spec.write_bytes(source_spec.read_bytes())
        summary_spec_landed = True
    else:
        summary_spec_landed = False

    summary = _self_check(spec, corpus_root, models, facts_by_doc, prof)
    summary["seed"] = seed
    summary["profile"] = prof.name
    summary["run_gold"] = bool(run_gold)
    summary["worldspec_landed"] = summary_spec_landed
    summary["near_dupe_warnings"] = ws_tool.near_dupe_warnings(spec, corpus_root)

    # --- T-W5: contradiction gold + the planted-anomaly registry -----------
    # Emitted only for profiles that carry the §2.1.1 gates: the shipped w1
    # world's contradiction suite is hand-curated and must not be clobbered.
    if prof.consistency_sweep:
        if run_gold:
            ws_tool.assert_run_gold_allowed(prof)  # belt-and-braces on the emission path itself
        con = _emit_contradiction_gold(
            spec,
            ws_tool,
            models,
            fact_passages,
            gold_root=gold_root,
            max_negatives=max_negatives,
            run_gold=run_gold,
        )
        summary.update(con)
        summary["sterility_renderings"] = _emit_sterility_renderings(
            spec,
            render_profile,
            gold_root=gold_root,
            seed=seed,
            worldspec_sha256=worldspec_sha256,
        )
        summary.update(
            _emit_crosslingual_gold(
                spec,
                models,
                passage_mentions,
                gold_root=gold_root,
                run_gold=run_gold,
            )
        )
        summary.update(
            _emit_neardupe_gold(
                spec,
                models,
                fact_passages,
                nd_pairs,
                nd_ineligible,
                corpus_root=corpus_root,
                gold_root=gold_root,
                ws_tool=ws_tool,
                run_gold=run_gold,
            )
        )
    return summary


# ---------------------------------------------------------------------------
# T-W5 — contradiction gold (gap G-a) + planted-anomaly registry (gap G-i)
# ---------------------------------------------------------------------------


def _claim_ref(model, doc_by_path) -> dict[str, Any]:
    """The FACT claim of a rendered passage, as a self-contained pole payload."""
    doc = doc_by_path[model.doc]
    return {
        "claim": model.claims[0].model_dump(mode="json"),
        "source_type": doc.source_type,
        "authority_tier": AUTHORITY_TIER_BY_SOURCE_TYPE.get(
            doc.source_type, _DEFAULT_AUTHORITY_TIER
        ),
        "doc": doc.path,
    }


def _emit_contradiction_gold(
    spec,
    ws_tool,
    models,
    fact_passages: dict[str, list[int]],
    *,
    gold_root: Path,
    max_negatives: int,
    run_gold: bool = False,
) -> dict[str, Any]:
    """Every planted anomaly -> a ``ContradictionPair``; negatives are GENERATED.

    Positives carry ``anomaly_id`` so ``runner.worldspec_realization_violations``
    (and the equivalent self-check below) can prove every planted anomaly with
    an ``expected_tension`` is realized. Negatives come from the §2.1.1(a)
    sweep's certified non-conflicting pairs — the plan's replacement for the
    44 hand-written ``none`` rows of the shipped suite.
    """
    doc_by_path = {d.path: d for d in spec.documents}
    facts = {f.id: f for f in spec.facts}
    attrs = {a.name: a for a in spec.attributes}
    cfg = ws_tool._engine_cfg()

    def first_passage(fact_id: str):
        """The canonical pole render for a fact.

        Prefer a render whose ``source_confidence`` still matches the fact's:
        ``_render_count`` hedges every other render ("approximately 7 h") and
        flips the claim to ``approximate``, which is legitimate corpus text but
        a needlessly muddied *gold pole*. Falls back to the first render when
        every one of them is hedged. Deterministic either way (render order).
        """
        idxs = fact_passages.get(fact_id)
        if not idxs:
            raise GenerationError(
                f"anomaly references fact {fact_id!r}, which rendered no passage — the "
                f"contradiction gold would be ungrounded"
            )
        want = facts[fact_id].source_confidence
        for i in idxs:
            if models[i].claims and models[i].claims[0].source_confidence == want:
                return models[i]
        return models[idxs[0]]

    rows: list[dict[str, Any]] = []
    realized: dict[str, list[str]] = {}
    for an in sorted(spec.anomalies, key=lambda a: a.id):
        if an.kind not in ("contradiction", "scope_trap") or len(an.fact_ids) != 2:
            continue
        ma, mb = (first_passage(fid) for fid in an.fact_ids)
        pair_id = f"con-{len(rows) + 1:04d}"
        rows.append(
            {
                "id": pair_id,
                "a": _claim_ref(ma, doc_by_path),
                "b": _claim_ref(mb, doc_by_path),
                "scope_compatible": bool(an.scope_compatible),
                "bounds_exceeded": bool(an.bounds_exceeded),
                "expected": an.expected_tension,
                "cross_language": bool(an.cross_language),
                "anomaly_id": an.id,
            }
        )
        realized.setdefault(an.id, []).append(pair_id)

    # --- generated negatives ------------------------------------------------
    declared_pairs = {
        frozenset(a.fact_ids)
        for a in spec.anomalies
        if a.kind in ("contradiction", "scope_trap") and len(a.fact_ids) == 2
    }
    groups: dict[tuple[str, str], list[Any]] = {}
    for f in spec.facts:
        if f.attribute in attrs and f.id in fact_passages:
            groups.setdefault((f.entity, f.attribute), []).append(f)

    candidates: list[tuple[Any, Any, Any]] = []
    for (_entity, attr_name), members in sorted(groups.items()):
        attr = attrs[attr_name]
        ordered = sorted(members, key=lambda f: f.id)
        for i, fa in enumerate(ordered):
            for fb in ordered[i + 1 :]:
                if frozenset({fa.id, fb.id}) in declared_pairs:
                    continue
                if ws_tool.engine_pair_ttype(fa, fb, attr, cfg=cfg) is not None:
                    # The sweep gate rejects these; belt-and-braces so a gate
                    # regression cannot smuggle a conflicting pair in as a
                    # "negative" and quietly inflate tension precision.
                    raise GenerationError(
                        f"negative candidate {fa.id}/{fb.id} would mint a tension — the "
                        f"§2.1.1(a) sweep must have rejected this spec"
                    )
                candidates.append((fa, fb, attr))

    stride = max(1, -(-len(candidates) // max_negatives)) if max_negatives > 0 else 1
    chosen = candidates[::stride][:max_negatives] if max_negatives > 0 else []
    for fa, fb, attr in chosen:
        ma, mb = first_passage(fa.id), first_passage(fb.id)
        pair_id = f"con-{len(rows) + 1:04d}"
        rows.append(
            {
                "id": pair_id,
                "a": _claim_ref(ma, doc_by_path),
                "b": _claim_ref(mb, doc_by_path),
                "scope_compatible": True,
                "bounds_exceeded": False,
                "expected": "none",
                "cross_language": fa.language != fb.language,
                "anomaly_id": None,
                "negative_reason": (
                    "advisory_variance"
                    if attr.value_type == "text"
                    else "same_value_within_tolerance"
                ),
            }
        )

    items = [goldset.ContradictionPair.model_validate(r) for r in rows]
    con_dir = gold_root / "contradiction"
    con_dir.mkdir(parents=True, exist_ok=True)
    with (con_dir / "pairs.jsonl").open("w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item.model_dump(mode="json"), ensure_ascii=False) + "\n")

    strata = Counter(
        goldset.serialize_stratum("contradiction", goldset.item_stratum("contradiction", i))
        for i in items
    )
    manifest = goldset.SuiteManifest(
        suite="contradiction",
        version=f"{spec.version}-generated",
        provenance="synthetic",
        content_hash=goldset.compute_content_hash(con_dir),
        item_count=len(items),
        strata_counts=dict(sorted(strata.items())),
        annotation={},
        created=date.today().isoformat(),
    )
    (con_dir / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # --- realization gate (T-W5) -------------------------------------------
    unrealized = [
        an.id for an in spec.anomalies if an.expected_tension is not None and an.id not in realized
    ]
    if unrealized:
        raise GenerationError(
            f"planted anomalies not realized by any gold pair: {sorted(unrealized)}"
        )

    # --- planted-anomaly registry (gap G-i) ---------------------------------
    registry = {
        "worldspec_version": spec.version,
        "profile": spec.profile,
        "run_gold": bool(run_gold),
        "anomalies": [
            {
                **an.model_dump(mode="json", exclude_defaults=False),
                "realized_by": realized.get(an.id, []),
            }
            for an in sorted(spec.anomalies, key=lambda a: a.id)
        ],
    }
    (gold_root / "anomalies.json").write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    return {
        "contradiction_pairs": len(items),
        "contradiction_positives": len(items) - len(chosen),
        "contradiction_negatives": len(chosen),
        "anomalies_realized": len(realized),
    }


def _emit_sterility_renderings(
    spec, render_profile, *, gold_root: Path, seed: int, worldspec_sha256: str | None = None
) -> int:
    """§2.1.1(b): write the facts-removed rendering of every template.

    These are the exact inputs the ``llm``-marked extractor-sterility test runs
    the REAL extractor over (it must emit zero claims for ``mode='sterile'``
    templates). Rendered with a SEPARATE rng stream so the corpus itself is
    untouched.
    """
    out_dir = gold_root / "sterility"
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed ^ 0x5CAF)
    rows: list[dict[str, Any]] = []
    for doc in sorted((d for d in spec.documents if d.owner == "generator"), key=lambda d: d.path):
        meta = render_profile.doc_meta[doc.path]
        content, _, _ = _build_document(doc, [], meta, rng, render_profile)
        name = doc.path.replace("/", "__")
        (out_dir / f"{name}.txt").write_text(content, encoding="utf-8")
        decl = doc.render.scaffold_sterility if doc.render else None
        rows.append(
            {
                "doc": doc.path,
                "rendering": f"{name}.txt",
                "mode": decl.mode if decl else None,
                "expected_scaffold_claims": [
                    c.quote for n in (doc.render.narratives if doc.render else []) for c in n.claims
                ],
            }
        )
    (out_dir / "manifest.json").write_text(
        json.dumps(
            {
                "suite": "sterility",
                "worldspec_version": spec.version,
                # Content pin (wave m-9): the version string is hand-maintained and NOT
                # trustworthy alone; this binds the carve reference (these renderings) to
                # the exact worldspec bytes they were generated from.
                "worldspec_sha256": worldspec_sha256,
                "templates": rows,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return len(rows)


# ---------------------------------------------------------------------------
# T-W6 — cross-lingual twin gold (gap G-b)
# ---------------------------------------------------------------------------

#: Both new suites are synthetic-by-construction (§2.5 trust ledger).
_MACHINE_GOLD_TRUST_LEVEL = "T1"

_CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")
_LATIN_RE = re.compile(r"[A-Za-z]")

#: Ceiling on twin mention spans dropped because the declared surface is not in
#: the passage text (see the narrative-anaphora comment in the twin emitter).
#: W2 sits at 5; the margin absorbs a little authoring churn, not a regression.
MAX_UNLOCATABLE_TWIN_MENTIONS = 8


def _write_gold_suite(
    out_dir: Path, filename: str, rows: list[dict[str, Any]], manifest: dict[str, Any]
) -> None:
    """Write a ``*.jsonl`` + its manifest, with the content hash folded in.

    No wall-clock field is written anywhere: every byte of these two suites is
    a function of the worldspec and the seed, so a re-run on another day is
    bit-identical (unlike the km-eval suites, whose ``created`` is a release
    date the runner owns).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / filename).open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    manifest = {
        **manifest,
        "content_hash": goldset.compute_content_hash(out_dir),
        "item_count": len(rows),
        "trust_level": _MACHINE_GOLD_TRUST_LEVEL,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _emit_crosslingual_gold(
    spec,
    models,
    passage_mentions: list[tuple[Mention, ...]],
    *,
    gold_root: Path,
    run_gold: bool = False,
) -> dict[str, Any]:
    """One row per ``cross_script_twin`` anomaly: BOTH script span sets.

    The plan's gap G-b: an entity that is written in Latin script in the EN
    documents and in Cyrillic in their RU twins is the only thing that can
    measure cross-lingual recall (§2.3), and the three stages there — blocking
    candidate, review item, post-merge tension — need to know *which spans*
    are supposed to bridge. ``ExtractionPassage`` keeps only mention surfaces,
    so the entity attribution comes from the generator's own mention list.
    """
    entities = {e.id: e for e in spec.entities}
    twin_of = {d.path: d.twin_of for d in spec.documents if d.twin_of}
    fact_entity = {f.id: f.entity for f in spec.facts}
    facts_by_entity: dict[str, list[Any]] = {}
    for f in spec.facts:
        facts_by_entity.setdefault(f.entity, []).append(f)

    #: entity id -> [(passage index, surface)] in render order.
    mentions_by_entity: dict[str, list[tuple[int, str]]] = {}
    for idx, mentions in enumerate(passage_mentions):
        seen: set[tuple[str, str]] = set()
        for entity_id, surface in mentions:
            if (entity_id, surface) in seen:
                continue
            seen.add((entity_id, surface))
            mentions_by_entity.setdefault(entity_id, []).append((idx, surface))

    #: entity id -> the planted cross-language tensions that touch it (stage c).
    cross_lang_by_entity: dict[str, list[dict[str, Any]]] = {}
    for an in sorted(spec.anomalies, key=lambda a: a.id):
        if an.kind not in ("contradiction", "scope_trap") or not an.cross_language:
            continue
        for entity_id in {fact_entity[fid] for fid in an.fact_ids if fid in fact_entity}:
            cross_lang_by_entity.setdefault(entity_id, []).append(
                {"anomaly_id": an.id, "expected_tension": an.expected_tension}
            )

    rows: list[dict[str, Any]] = []
    unlocatable = 0
    for an in sorted(
        (a for a in spec.anomalies if a.kind == "cross_script_twin"), key=lambda a: a.id
    ):
        if len(an.entities) != 1:
            raise GenerationError(
                f"{an.id}: a cross_script_twin row must name exactly one entity, got {an.entities}"
            )
        entity_id = an.entities[0]
        entity = entities.get(entity_id)
        if entity is None:
            raise GenerationError(f"{an.id}: unknown entity {entity_id!r}")

        spans: dict[str, list[dict[str, Any]]] = {"en": [], "ru": []}
        surfaces: dict[str, list[str]] = {"en": [], "ru": []}
        doc_paths: dict[str, list[str]] = {"en": [], "ru": []}
        for idx, surface in mentions_by_entity.get(entity_id, []):
            model = models[idx]
            lang = model.language
            if lang not in spans:  # "mixed" is not a twin side
                continue
            start = model.text.find(surface)
            if start < 0:
                # NARRATIVE ANAPHORA: a worldspec narrative declares a mention of
                # an entity its own sentence refers to only pronominally or in an
                # inflected form ("The sensor is normally installed together with
                # the Polar Watch PW-3" declares `Havbryn HB-2`; "на терминале
                # Марнес-Бей" declares the nominative "Терминал Марнес-Бей").
                # There is nothing to point a span at, so the mention is dropped —
                # it is a small, known, authoring-side class, NOT a canonicalizer
                # fault. Bounded below so a canonicalizer regression that starts
                # dropping spans in bulk fails the build instead of quietly
                # inflating a manifest counter nobody gates on.
                unlocatable += 1
                continue
            spans[lang].append(
                {
                    "passage_id": model.id,
                    "doc": model.doc,
                    "source_type": model.source_type,
                    "doc_char_start": model.doc_char_start,
                    "surface": surface,
                    "char_start": start,
                    "char_end": start + len(surface),
                }
            )
            if surface not in surfaces[lang]:
                surfaces[lang].append(surface)
            if model.doc not in doc_paths[lang]:
                doc_paths[lang].append(model.doc)

        for lang in ("en", "ru"):
            if not spans[lang]:
                raise GenerationError(
                    f"{an.id}: entity {entity_id!r} has no {lang} mention span — a cross-script "
                    f"twin needs a rendered mention on BOTH sides to be measurable"
                )

        # The bridge the resolver is actually asked to build. A RU document may
        # legitimately quote the Latin designation as well ("Kryotek KT-500"),
        # so the surface sets are not partitioned by script — the bridge is.
        bridge = {
            "latin": [s for s in surfaces["en"] if _LATIN_RE.search(s)],
            "cyrillic": [s for s in surfaces["ru"] if _CYRILLIC_RE.search(s)],
        }
        for script, found in bridge.items():
            if not found:
                raise GenerationError(
                    f"{an.id}: entity {entity_id!r} has no {script}-script surface — there is no "
                    f"cross-script pair for the resolver to bridge"
                )

        twin_pairs = [
            {"en": twin_of[ru_doc], "ru": ru_doc}
            for ru_doc in doc_paths["ru"]
            if twin_of.get(ru_doc) in doc_paths["en"]
        ]
        rows.append(
            {
                "id": f"xlt-{len(rows) + 1:04d}",
                "anomaly_id": an.id,
                "entity_id": entity_id,
                "canonical_name": entity.canonical_name,
                "entity_class": entity.entity_class,
                "type_guess": entity.type,
                "note": an.note,
                "surfaces": surfaces,
                "cross_script_bridge": bridge,
                "docs": doc_paths,
                "twin_doc_pairs": twin_pairs,
                "facts": {
                    lang: sorted(
                        f.id for f in facts_by_entity.get(entity_id, []) if f.language == lang
                    )
                    for lang in ("en", "ru")
                },
                "spans": spans,
                "expected": {
                    # §2.3 stage (a): the blocking pass must surface the twin at all.
                    "stage_a_blocking_candidate": True,
                    # stage (b): it must reach review_items — needs the twin-sweep
                    # to have run; scored on PRESENCE only (OI-110).
                    "stage_b_review_item": True,
                    # stage (c): only reachable once the twin is merged; empty when
                    # no cross-language tension was planted on this entity.
                    "stage_c_tensions": cross_lang_by_entity.get(entity_id, []),
                },
                "trust_level": _MACHINE_GOLD_TRUST_LEVEL,
            }
        )

    if unlocatable > MAX_UNLOCATABLE_TWIN_MENTIONS:
        raise GenerationError(
            f"{unlocatable} twin mention spans could not be located in their own passage "
            f"(bound is {MAX_UNLOCATABLE_TWIN_MENTIONS}). A handful is the known narrative-"
            f"anaphora class; this many means the passage text and the declared surfaces have "
            f"drifted apart — check the canonicalizer and the render frames before regenerating."
        )

    _write_gold_suite(
        gold_root / "crosslingual",
        "twins.jsonl",
        rows,
        {
            "suite": "crosslingual",
            "worldspec_version": spec.version,
            "profile": spec.profile,
            "provenance": "synthetic",
            "run_gold": bool(run_gold),
            "counts": {
                "en_spans": sum(len(r["spans"]["en"]) for r in rows),
                "ru_spans": sum(len(r["spans"]["ru"]) for r in rows),
                "twin_doc_pairs": sum(len(r["twin_doc_pairs"]) for r in rows),
                "with_stage_c_tensions": sum(1 for r in rows if r["expected"]["stage_c_tensions"]),
                "unlocatable_mentions": unlocatable,
            },
        },
    )
    return {
        "crosslingual_twins": len(rows),
        "crosslingual_unlocatable_mentions": unlocatable,
    }


# ---------------------------------------------------------------------------
# T-W7 — near-dupe pair gold (gap G-c)
# ---------------------------------------------------------------------------


def _fact_payload(fact) -> dict[str, Any]:
    return {
        "fact_id": fact.id,
        "entity": fact.entity,
        "attribute": fact.attribute,
        "value_raw": fact.value_raw,
        "value_norm": fact.value_norm,
        "modality": fact.modality,
        "scope": dict(fact.scope),
        "language": fact.language,
    }


def _emit_neardupe_gold(
    spec,
    models,
    fact_passages: dict[str, list[int]],
    nd_pairs: dict[str, NearDupePair],
    nd_ineligible: dict[str, str],
    *,
    corpus_root: Path,
    gold_root: Path,
    ws_tool,
    run_gold: bool = False,
) -> dict[str, Any]:
    """One row per ``near_dupe`` anomaly: what is shared, what diverges, expected outcome.

    The plan's gap G-c. ``coverage_declared`` is the worldspec's own field;
    ``coverage_measured`` is what this build actually produced. When they
    disagree the worldspec row is STALE — the emitter reports it rather than
    editing the spec, which a different wave owns.
    """
    facts = {f.id: f for f in spec.facts}
    docs = {d.path: d for d in spec.documents}
    by_anomaly = {p.anomaly_id: p for p in nd_pairs.values()}
    companions: dict[frozenset[str], Any] = {
        frozenset(a.fact_ids): a
        for a in spec.anomalies
        if a.kind in ("contradiction", "scope_trap") and len(a.fact_ids) == 2
    }

    def passages_in(fact_id: str, doc_path: str) -> list[Any]:
        return [models[i] for i in fact_passages.get(fact_id, []) if models[i].doc == doc_path]

    rows: list[dict[str, Any]] = []
    for an in sorted((a for a in spec.anomalies if a.kind == "near_dupe"), key=lambda a: a.id):
        pair = by_anomaly.get(an.id)
        base_path = pair.base if pair else (an.docs[0] if an.docs else None)
        variant_path = pair.variant if pair else (an.docs[1] if len(an.docs) > 1 else None)
        similarity = (
            ws_tool._doc_similarity(base_path, variant_path, docs, corpus_root)
            if base_path and variant_path
            else None
        )

        shared_rows: list[dict[str, Any]] = []
        divergent: dict[str, Any] | None = None
        identical_everywhere = True
        if pair is not None:
            for fact_id in pair.shared_fact_ids:
                base_ps = passages_in(fact_id, pair.base)
                var_ps = passages_in(fact_id, pair.variant)
                identical = len(base_ps) == len(var_ps) and all(
                    a.text == b.text for a, b in zip(base_ps, var_ps, strict=False)
                )
                identical_everywhere = identical_everywhere and identical
                shared_rows.append(
                    {
                        "fact_id": fact_id,
                        "base_passages": [m.id for m in base_ps],
                        "variant_passages": [m.id for m in var_ps],
                        "identical_text": identical,
                        # Both members assert the SAME value: the pair must
                        # corroborate (cluster), never mint a tension.
                        "expected_outcome": "corroborate",
                    }
                )
            base_fact, variant_fact = facts[pair.base_only], facts[pair.variant_only]
            companion = companions.get(frozenset({pair.base_only, pair.variant_only}))
            if companion is None:
                raise GenerationError(
                    f"{an.id}: the planted divergence {pair.base_only}/{pair.variant_only} has no "
                    f"companion contradiction/scope_trap anomaly — the sweep would flag it and "
                    f"nothing declares the tension it is supposed to mint"
                )
            base_ps = passages_in(pair.base_only, pair.base)
            var_ps = passages_in(pair.variant_only, pair.variant)
            if len(base_ps) != len(var_ps):
                raise GenerationError(
                    f"{an.id}: the divergent fact renders {len(base_ps)} passages in the base and "
                    f"{len(var_ps)} in the variant — a paired render must mirror them 1:1"
                )
            divergent = {
                "base_fact": {**_fact_payload(base_fact), "passages": [m.id for m in base_ps]},
                "variant_fact": {
                    **_fact_payload(variant_fact),
                    "passages": [m.id for m in var_ps],
                },
                "differing_spans": [
                    {
                        "base_passage_id": a.id,
                        "variant_passage_id": b.id,
                        "base_quote": a.claims[0].span.quote if a.claims else a.text,
                        "variant_quote": b.claims[0].span.quote if b.claims else b.text,
                    }
                    for a, b in zip(base_ps, var_ps, strict=True)
                    if a.text != b.text
                ],
                "companion_anomaly_id": companion.id,
                "expected_tension": companion.expected_tension,
                # Exactly one durable tension for the pair — not one per
                # rendered sentence, and never zero.
                "expected_outcome": "mint-exactly-one",
            }

        measured = (
            "rendered"
            if pair is not None
            and identical_everywhere
            and divergent is not None
            and divergent["differing_spans"]
            and similarity is not None
            and similarity >= 0.70
            else "declared-only"
        )
        rows.append(
            {
                "id": f"nd-{len(rows) + 1:04d}",
                "anomaly_id": an.id,
                "divergence": an.divergence,
                "base": (
                    {
                        "doc": base_path,
                        "source_type": docs[base_path].source_type,
                        "language": docs[base_path].language,
                    }
                    if base_path in docs
                    else {"doc": base_path}
                ),
                "variant": (
                    {
                        "doc": variant_path,
                        "source_type": docs[variant_path].source_type,
                        "language": docs[variant_path].language,
                    }
                    if variant_path in docs
                    else {"doc": variant_path}
                ),
                "paired_render": pair is not None,
                "coverage_declared": an.coverage,
                "coverage_measured": measured,
                "similarity": round(similarity, 4) if similarity is not None else None,
                "shared_facts": shared_rows,
                "divergent": divergent,
                "ineligible_reason": nd_ineligible.get(an.id),
                "note": an.note,
                "trust_level": _MACHINE_GOLD_TRUST_LEVEL,
            }
        )

    stale = [r["anomaly_id"] for r in rows if r["coverage_declared"] != r["coverage_measured"]]
    _write_gold_suite(
        gold_root / "neardupe",
        "pairs.jsonl",
        rows,
        {
            "suite": "neardupe",
            "worldspec_version": spec.version,
            "profile": spec.profile,
            "provenance": "synthetic",
            "run_gold": bool(run_gold),
            "counts": {
                "rendered": sum(1 for r in rows if r["coverage_measured"] == "rendered"),
                "declared_only": sum(1 for r in rows if r["coverage_measured"] == "declared-only"),
                "paired_render": sum(1 for r in rows if r["paired_render"]),
            },
            # The worldspec belongs to another wave; a coverage field that no
            # longer matches what the build produced is reported, never edited.
            "stale_declared_coverage": stale,
        },
    )
    return {
        "neardupe_pairs": len(rows),
        "neardupe_rendered": sum(1 for r in rows if r["coverage_measured"] == "rendered"),
        "neardupe_stale_coverage": stale,
    }


# ---------------------------------------------------------------------------
# self-check (fail loud — bad gold must never be committed)
# ---------------------------------------------------------------------------


def _self_check(spec, corpus_root: Path, models, facts_by_doc, prof) -> dict[str, Any]:
    problems: list[str] = []
    doc_texts: dict[str, str] = {}
    generator_paths = {d.path for d in spec.documents if d.owner == "generator"}

    for m in models:
        if m.doc not in doc_texts:
            doc_texts[m.doc] = (corpus_root / m.doc).read_text(encoding="utf-8")
        doc_text = doc_texts[m.doc]
        if doc_text[m.doc_char_start : m.doc_char_start + len(m.text)] != m.text:
            problems.append(f"{m.id}: passage does not anchor in {m.doc}")
        for i, claim in enumerate(m.claims):
            if m.text[claim.span.char_start : claim.span.char_end] != claim.span.quote:
                problems.append(f"{m.id}: claims[{i}] span/quote mismatch")
            if claim.value_raw not in claim.span.quote:
                problems.append(f"{m.id}: claims[{i}] value_raw not inside quote")
            if claim.value_norm is None and claim.value_type != "text":
                problems.append(f"{m.id}: claims[{i}] missing value_norm")
        for i, rel in enumerate(m.relations):
            if rel.quote not in m.text:
                problems.append(f"{m.id}: relations[{i}] quote not in passage")

    for fact in spec.facts:
        for doc_path in fact.docs:
            if doc_path not in generator_paths:
                continue
            if fact.value_raw not in doc_texts.get(doc_path, ""):
                problems.append(f"{fact.id}: value_raw not realized in {doc_path}")

    cells = Counter((m.source_type, m.language) for m in models)
    if prof.passage_floor_per_cell > 0:
        wanted = CLAIM_ELIGIBLE_CELLS if prof.require_all_claim_cells else tuple(cells)
        for cell in wanted:
            if cells.get(cell, 0) < prof.passage_floor_per_cell:
                problems.append(
                    f"cell {cell} below the {prof.passage_floor_per_cell}-passage floor "
                    f"({cells.get(cell, 0)})"
                )

    tags = Counter(tag for m in models for tag in m.tags)
    for tag, floor in sorted(prof.tag_floors.items()):
        if tags.get(tag, 0) < floor:
            problems.append(f"tag {tag} below floor {floor} ({tags.get(tag, 0)})")

    if problems:
        raise GenerationError(
            f"self-check failed ({len(problems)} problem(s)): " + "; ".join(problems[:10])
        )
    return {
        "passages": len(models),
        "documents": len(generator_paths),
        "cells": {f"{st}/{lang}": n for (st, lang), n in sorted(cells.items())},
        "tags": {t: tags.get(t, 0) for t in TAG_ORDER},
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _default_eval_root() -> Path:
    return Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the synthetic corpus + derived extraction gold from the worldspec."
    )
    parser.add_argument("--seed", type=int, required=True, help="deterministic generation seed")
    parser.add_argument(
        "--eval-root",
        type=Path,
        default=_default_eval_root(),
        help="eval/ root to write corpus/ and gold/ under (default: repo eval/)",
    )
    parser.add_argument(
        "--worldspec",
        type=Path,
        default=None,
        help="worldspec path (default: <eval-root>/corpus/worldspec.json)",
    )
    parser.add_argument(
        "--corpus-root",
        type=Path,
        default=None,
        help="where docs/** and manifest-generated.json land (default: <eval-root>/corpus)",
    )
    parser.add_argument(
        "--gold-root",
        type=Path,
        default=None,
        help="where gold/** lands (default: <eval-root>/gold)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="override the worldspec's declared profile (floors + §2.1.1 gates)",
    )
    parser.add_argument(
        "--max-negatives",
        type=int,
        default=DEFAULT_MAX_NEGATIVES,
        help="cap on GENERATED contradiction 'none' negatives",
    )
    parser.add_argument(
        "--run-gold",
        action="store_true",
        help="declare this output as RUN gold — refuses any profile but 'w2'",
    )
    args = parser.parse_args(argv)
    worldspec_path = args.worldspec or args.eval_root / "corpus" / "worldspec.json"
    try:
        summary = generate(
            worldspec_path=worldspec_path,
            eval_root=args.eval_root,
            seed=args.seed,
            corpus_root=args.corpus_root,
            gold_root=args.gold_root,
            profile_name=args.profile,
            max_negatives=args.max_negatives,
            run_gold=args.run_gold,
        )
    except GenerationError as exc:
        print(f"generate_corpus: FAILED: {exc}", file=sys.stderr)
        return 1
    except RunGoldNotPermitted as exc:
        print(f"generate_corpus: REFUSED: {exc}", file=sys.stderr)
        return 1
    for warning in summary.get("near_dupe_warnings", []):
        print(f"generate_corpus: WARNING {warning}", file=sys.stderr)
    print(
        "generate_corpus: OK "
        f"(seed={summary['seed']}, profile={summary['profile']}, "
        f"passages={summary['passages']}, documents={summary['documents']})"
    )
    print(f"  cells: {summary['cells']}")
    print(f"  tags:  {summary['tags']}")
    if "contradiction_pairs" in summary:
        print(
            f"  contradiction gold: {summary['contradiction_pairs']} pairs "
            f"({summary['contradiction_positives']} planted / "
            f"{summary['contradiction_negatives']} generated negatives), "
            f"{summary['anomalies_realized']} anomalies realized"
        )
        print(f"  sterility renderings: {summary['sterility_renderings']}")
    if "crosslingual_twins" in summary:
        print(
            f"  cross-lingual twins: {summary['crosslingual_twins']} "
            f"({summary['crosslingual_unlocatable_mentions']} unlocatable mentions)"
        )
        print(
            f"  near-dupe pairs: {summary['neardupe_pairs']} "
            f"({summary['neardupe_rendered']} rendered)"
        )
        if summary["neardupe_stale_coverage"]:
            print(
                "generate_corpus: WARNING worldspec `coverage` is now STALE for "
                f"{', '.join(summary['neardupe_stale_coverage'])} — the build renders them; "
                "the worldspec still declares otherwise",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
