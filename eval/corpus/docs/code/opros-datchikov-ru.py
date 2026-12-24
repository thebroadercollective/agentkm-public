"""Опрос датчиков расхода ДФ-7 по шине RS-485.

Скрипт циклически опрашивает электромагнитные датчики расхода ДФ-7,
установленные на испытательном участке, и складывает показания в журнал.

Замечания по времени (из паспорта датчика, на них опирается планировщик):

- паспортное время отклика датчика ДФ-7 составляет 5 мс, поэтому пауза
  между записью команды и чтением ответа выбрана с двукратным запасом;
- максимальное давление на входе датчика — 2 МПа; при превышении показания
  считаются недостоверными и помечаются флагом ``suspect`` (сам датчик при
  этом не отключается — решение об остановке принимает оператор).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

# Адреса датчиков ДФ-7 на шине (заводская нумерация участка).
DF7_ADDRESSES = (0x11, 0x12, 0x13)

# Пауза после команды чтения: два времени отклика ДФ-7 (2 x 5 мс).
PAUSE_S = 0.010

# Порог достоверности по давлению на входе, кПа (2 МПа = 2000 кПа).
MAX_INLET_PRESSURE_KPA = 2000


@dataclass(frozen=True)
class Reading:
    """Одно показание датчика: расход и давление на входе."""

    address: int
    flow_l_s: float
    inlet_pressure_kpa: float

    @property
    def suspect(self) -> bool:
        # Выше 2 МПа паспорт точность не гарантирует — помечаем показание.
        return self.inlet_pressure_kpa > MAX_INLET_PRESSURE_KPA


def poll_once(bus, address: int) -> Reading:
    """Опросить один ДФ-7: команда чтения, пауза, разбор ответа."""
    bus.send_read_command(address)
    time.sleep(PAUSE_S)
    flow, pressure = bus.read_reply(address)
    return Reading(address=address, flow_l_s=flow, inlet_pressure_kpa=pressure)


def poll_all(bus) -> list[Reading]:
    """Полный проход по всем датчикам участка в порядке адресов."""
    readings = []
    for address in DF7_ADDRESSES:
        reading = poll_once(bus, address)
        if reading.suspect:
            # Журналируем, но не прерываем цикл: остальные датчики
            # могут работать в допустимом диапазоне давления.
            print(f"датчик 0x{address:02x}: давление выше допустимого, показание помечено")
        readings.append(reading)
    return readings
