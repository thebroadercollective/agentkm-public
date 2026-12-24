"""SYNTHETIC property names, things and values for the T1 kit's planted items and the C3 lists (plan B1, B4 C3).

NOT corpus text, NOT gold. Families 1-12 are COPIED from lane s145-oi983's diagnostic set
eval/reports/session-145/lanes/s145-oi983/probes/p13_synthetic_properties.tsv (Fable-authored, 2026-12-01; copied so
the kit never imports a report directory; a test pins them equal to that file when it is present). Families 13-32,
the general keys and every value / thing pool are kit-authored here (lane s145-attrlabel, Opus 5.5), extending the
set "with kinds the d3 question does not name" (plan B1): a qualifier, broader / narrower, a date against a duration,
another dimension.

Families 29-31 and the general key "voltage" were added so the known-same supply covers a pilot, a tuning round and
a step in one run root with room (tests/unit/eval_tools/test_attrlabel_planted.py DEMAND).

Each name row: (family, en, ru, zh, fa, value spec). A value spec names how example values are made (``VSPECS``):
(value type, dimension or None, maker, maker arguments).
"""

from __future__ import annotations

from typing import Any

NAMES: tuple[tuple[str, str, str, str, str, str], ...] = (
    # ---- families 1-12: p13_synthetic_properties.tsv, unchanged
    ("pressure", "working pressure", "рабочее давление", "工作压力", "فشار کاری", "pressure"),
    ("pressure", "test pressure", "испытательное давление", "试验压力", "فشار آزمون", "pressure"),
    (
        "pressure",
        "maximum pressure",
        "максимальное давление",
        "最大压力",
        "حداکثر فشار",
        "pressure",
    ),
    (
        "temperature",
        "operating temperature",
        "рабочая температура",
        "工作温度",
        "دمای کاری",
        "temp",
    ),
    (
        "temperature",
        "ambient temperature",
        "температура окружающей среды",
        "环境温度",
        "دمای محیط",
        "temp",
    ),
    (
        "temperature",
        "storage temperature",
        "температура хранения",
        "储存温度",
        "دمای نگهداری",
        "temp",
    ),
    ("electrical", "supply voltage", "напряжение питания", "电源电压", "ولتاژ تغذیه", "voltage"),
    ("electrical", "rated current", "номинальный ток", "额定电流", "جریان نامی", "current"),
    ("electrical", "power consumption", "потребляемая мощность", "功耗", "توان مصرفی", "power_kw"),
    ("dimension", "length", "длина", "长度", "طول", "length_mm"),
    ("dimension", "width", "ширина", "宽度", "عرض", "length_mm"),
    ("dimension", "height", "высота", "高度", "ارتفاع", "length_mm"),
    ("mass", "net weight", "масса нетто", "净重", "وزن خالص", "mass_kg"),
    ("mass", "gross weight", "масса брутто", "毛重", "وزن ناخالص", "mass_kg"),
    ("mass", "payload capacity", "грузоподъёмность", "载重量", "ظرفیت بار", "mass_t"),
    ("date", "start date", "дата начала", "开始日期", "تاریخ شروع", "date"),
    ("date", "end date", "дата окончания", "结束日期", "تاریخ پایان", "date"),
    ("date", "delivery date", "дата поставки", "交货日期", "تاریخ تحویل", "date"),
    ("flow", "flow rate", "расход", "流量", "دبی", "flow"),
    ("flow", "inlet diameter", "диаметр входа", "进口直径", "قطر ورودی", "dn_mm"),
    ("flow", "outlet diameter", "диаметр выхода", "出口直径", "قطر خروجی", "dn_mm"),
    ("time", "warranty period", "гарантийный срок", "保修期", "دوره گارانتی", "months"),
    ("time", "service life", "срок службы", "使用寿命", "عمر مفید", "years"),
    ("time", "response time", "время отклика", "响应时间", "زمان پاسخ", "ms"),
    ("party", "manufacturer", "изготовитель", "制造商", "سازنده", "org"),
    ("party", "supplier", "поставщик", "供应商", "تأمین‌کننده", "org"),
    ("party", "customer", "заказчик", "客户", "مشتری", "org"),
    ("cost", "unit price", "цена за единицу", "单价", "قیمت واحد", "money"),
    ("cost", "total cost", "общая стоимость", "总成本", "هزینه کل", "money"),
    ("cost", "penalty amount", "сумма штрафа", "罚款金额", "مبلغ جریمه", "money"),
    ("speed", "rotation speed", "частота вращения", "转速", "سرعت دوران", "rpm"),
    ("speed", "maximum speed", "максимальная скорость", "最高速度", "حداکثر سرعت", "kmh"),
    (
        "speed",
        "sampling frequency",
        "частота дискретизации",
        "采样频率",
        "فرکانس نمونه‌برداری",
        "hz_sample",
    ),
    ("other", "housing material", "материал корпуса", "外壳材料", "جنس بدنه", "material"),
    ("other", "protection class", "степень защиты", "防护等级", "درجه حفاظت", "ip"),
    ("other", "country of origin", "страна происхождения", "原产国", "کشور مبدأ", "country"),
    # ---- families 13-28: kit-authored
    ("power", "rated power", "номинальная мощность", "额定功率", "توان نامی", "power_kw"),
    ("power", "peak power", "пиковая мощность", "峰值功率", "توان پیک", "power_kw"),
    (
        "power",
        "standby power",
        "мощность в режиме ожидания",
        "待机功率",
        "توان حالت آماده‌به‌کار",
        "power_w",
    ),
    (
        "acoustic",
        "sound pressure level",
        "уровень звукового давления",
        "声压级",
        "تراز فشار صوت",
        "db",
    ),
    (
        "acoustic",
        "sound power level",
        "уровень звуковой мощности",
        "声功率级",
        "تراز توان صوت",
        "db",
    ),
    ("acoustic", "vibration velocity", "виброскорость", "振动速度", "سرعت ارتعاش", "mms"),
    ("volume", "tank volume", "объём бака", "储罐容积", "حجم مخزن", "litre"),
    ("volume", "fill volume", "объём заполнения", "充装量", "حجم پرشدگی", "litre"),
    (
        "volume",
        "engine displacement",
        "рабочий объём двигателя",
        "发动机排量",
        "حجم موتور",
        "litre_small",
    ),
    ("ratio", "efficiency", "коэффициент полезного действия", "效率", "بازده", "percent"),
    ("ratio", "power factor", "коэффициент мощности", "功率因数", "ضریب توان", "pf"),
    ("ratio", "relative humidity", "относительная влажность", "相对湿度", "رطوبت نسبی", "percent"),
    ("docno", "contract number", "номер договора", "合同编号", "شماره قرارداد", "docno"),
    ("docno", "order number", "номер заказа", "订单号", "شماره سفارش", "docno"),
    ("docno", "invoice number", "номер счёта-фактуры", "发票号码", "شماره فاکتور", "docno"),
    ("role", "project manager", "руководитель проекта", "项目经理", "مدیر پروژه", "person"),
    ("role", "site manager", "начальник участка", "现场经理", "مدیر کارگاه", "person"),
    ("role", "contact person", "контактное лицо", "联系人", "شخص رابط", "person"),
    ("place", "installation site", "место установки", "安装地点", "محل نصب", "place"),
    ("place", "delivery address", "адрес доставки", "交货地址", "آدرس تحویل", "address"),
    ("place", "registered address", "юридический адрес", "注册地址", "آدرس ثبتی", "address"),
    (
        "electrical2",
        "insulation resistance",
        "сопротивление изоляции",
        "绝缘电阻",
        "مقاومت عایقی",
        "mohm",
    ),
    (
        "electrical2",
        "short-circuit current",
        "ток короткого замыкания",
        "短路电流",
        "جریان اتصال کوتاه",
        "ka",
    ),
    ("electrical2", "mains frequency", "частота сети", "电网频率", "فرکانس شبکه", "hz_mains"),
    (
        "thermal",
        "heating capacity",
        "теплопроизводительность",
        "制热量",
        "ظرفیت گرمایش",
        "power_kw",
    ),
    (
        "thermal",
        "cooling capacity",
        "холодопроизводительность",
        "制冷量",
        "ظرفیت سرمایش",
        "power_kw",
    ),
    ("thermal", "heat loss", "теплопотери", "热损失", "اتلاف حرارت", "power_kw"),
    (
        "strength",
        "tensile strength",
        "предел прочности при растяжении",
        "抗拉强度",
        "استحکام کششی",
        "mpa_strength",
    ),
    ("strength", "yield strength", "предел текучести", "屈服强度", "استحکام تسلیم", "mpa_strength"),
    ("strength", "hardness", "твёрдость", "硬度", "سختی", "hb"),
    ("schedule", "lead time", "срок поставки", "交货期", "زمان تحویل", "days"),
    ("schedule", "installation time", "продолжительность монтажа", "安装工期", "مدت نصب", "days"),
    (
        "schedule",
        "commissioning date",
        "дата ввода в эксплуатацию",
        "投产日期",
        "تاریخ بهره‌برداری",
        "date",
    ),
    ("money", "advance payment", "авансовый платёж", "预付款", "پیش‌پرداخت", "money"),
    ("money", "contract value", "цена договора", "合同金额", "مبلغ قرارداد", "money"),
    ("money", "VAT amount", "сумма НДС", "增值税额", "مبلغ مالیات بر ارزش افزوده", "money"),
    ("count", "number of poles", "число полюсов", "极数", "تعداد قطب", "poles"),
    ("count", "number of phases", "число фаз", "相数", "تعداد فاز", "phases"),
    ("count", "number of stages", "число ступеней", "级数", "تعداد مراحل", "stages"),
    ("area", "floor area", "площадь пола", "地板面积", "مساحت کف", "area_m2"),
    (
        "area",
        "heat transfer area",
        "площадь теплообмена",
        "换热面积",
        "سطح انتقال حرارت",
        "area_m2",
    ),
    (
        "area",
        "cross-sectional area",
        "площадь поперечного сечения",
        "横截面积",
        "سطح مقطع",
        "area_mm2",
    ),
    ("fluid", "density", "плотность", "密度", "چگالی", "density"),
    ("fluid", "viscosity", "вязкость", "粘度", "ویسکوزیته", "viscosity"),
    ("fluid", "pH value", "водородный показатель", "pH值", "مقدار pH", "ph"),
    (
        "ident",
        "applicable standard",
        "применимый стандарт",
        "适用标准",
        "استاندارد مرجع",
        "standard",
    ),
    ("ident", "model number", "номер модели", "型号", "شماره مدل", "model"),
    ("ident", "serial number", "заводской номер", "序列号", "شماره سریال", "serial"),
    ("lighting", "luminous flux", "световой поток", "光通量", "شار نوری", "lumen"),
    ("lighting", "colour temperature", "цветовая температура", "色温", "دمای رنگ", "kelvin"),
    ("lighting", "illuminance", "освещённость", "照度", "شدت روشنایی", "lux"),
    ("hydraulic", "pump head", "напор насоса", "扬程", "هد پمپ", "head_m"),
    ("hydraulic", "suction lift", "высота всасывания", "吸程", "ارتفاع مکش", "head_m"),
    (
        "hydraulic",
        "NPSH required",
        "требуемый кавитационный запас",
        "必需汽蚀余量",
        "NPSH مورد نیاز",
        "head_m",
    ),
    ("battery", "battery capacity", "ёмкость аккумулятора", "电池容量", "ظرفیت باتری", "ah"),
    ("battery", "charging time", "время зарядки", "充电时间", "زمان شارژ", "hours"),
    ("battery", "battery voltage", "напряжение аккумулятора", "电池电压", "ولتاژ باتری", "voltage"),
)

#: GENERAL keys (kit-authored): the wider property a family's specific names fall under. Each is a known-same item
#: with its own renderings, and a known-different (broader_narrower) item against the specific names listed.
GENERAL: tuple[tuple[str, str, str, str, str, str, tuple[str, ...]], ...] = (
    (
        "pressure",
        "давление",
        "压力",
        "فشار",
        "pressure",
        ("working pressure", "test pressure", "maximum pressure"),
    ),
    (
        "temperature",
        "температура",
        "温度",
        "دما",
        "temp",
        ("operating temperature", "ambient temperature", "storage temperature"),
    ),
    ("weight", "масса", "重量", "وزن", "mass_kg", ("net weight", "gross weight")),
    (
        "power",
        "мощность",
        "功率",
        "توان",
        "power_kw",
        ("rated power", "peak power", "power consumption", "heating capacity"),
    ),
    ("diameter", "диаметр", "直径", "قطر", "dn_mm", ("inlet diameter", "outlet diameter")),
    (
        "date",
        "дата",
        "日期",
        "تاریخ",
        "date",
        ("start date", "end date", "delivery date", "commissioning date"),
    ),
    ("volume", "объём", "容积", "حجم", "litre", ("tank volume", "fill volume")),
    ("area", "площадь", "面积", "مساحت", "area_m2", ("floor area", "heat transfer area")),
    ("price", "цена", "价格", "قیمت", "money", ("unit price", "contract value")),
    (
        "sound level",
        "уровень шума",
        "噪声级",
        "تراز صدا",
        "db",
        ("sound pressure level", "sound power level"),
    ),
    ("voltage", "напряжение", "电压", "ولتاژ", "voltage", ("supply voltage", "battery voltage")),
)

#: pairs (en, en) whose difference is a QUALIFIER (class qualifier); every other within-family pair is a sibling
QUALIFIER_PAIRS: frozenset[frozenset[str]] = frozenset(
    frozenset(p)
    for p in (
        ("working pressure", "maximum pressure"),
        ("working pressure", "test pressure"),
        ("test pressure", "maximum pressure"),
        ("net weight", "gross weight"),
        ("inlet diameter", "outlet diameter"),
        ("start date", "end date"),
        ("rated power", "peak power"),
        ("rated power", "standby power"),
        ("peak power", "standby power"),
        ("sound pressure level", "sound power level"),
        ("operating temperature", "storage temperature"),
    )
)

#: pairs (en, en) of one family that are NEVER planted as known-different: their truth is arguable, and a planted
#: item a careful labeller may rightly call SAME would void a step (2 planted same counted, or a missed catch).
#: "operating temperature" is often written for the ambient range a device operates in.
#: "sound level" (ru уровень шума, zh 噪声级: noise level) is how spec sheets give either acoustic level.
ARGUABLE_PAIRS: frozenset[frozenset[str]] = frozenset(
    frozenset(p)
    for p in (
        ("operating temperature", "ambient temperature"),
        ("sound level", "sound pressure level"),
        ("sound level", "sound power level"),
    )
)

#: FREE CATCHES, never planted as known-different (review REVIEW-ATTRLABEL-opus M1c, D-926): a family grouped by
#: topic only, whose members share neither a dimension nor a qualifier axis, gives pairs a labeller catches without
#: judging a near miss; they would inflate the planted catch the 34-of-40 guard reads. Whole families, and single
#: keys whose pairs with the rest of their family are of that kind. Their keys still serve as known-same items.
EASY_FAMILIES: frozenset[str] = frozenset({"other", "fluid"})
EASY_KEYS: frozenset[str] = frozenset(
    {"relative humidity", "vibration velocity", "response time", "applicable standard"}
)

#: single LOOSE sibling pairs, near-free catches (review r2-m3, D-934): never planted as known-different
EASY_PAIRS: frozenset[frozenset[str]] = frozenset(
    frozenset(p)
    for p in (
        ("rotation speed", "sampling frequency"),
        ("hardness", "tensile strength"),
        ("hardness", "yield strength"),
        ("engine displacement", "tank volume"),
        ("engine displacement", "fill volume"),
    )
)

#: the largest share of a planted "different" block that may be dimension_or_type (another dimension or value type:
#: the unit and the dimension shown give it away); the rest is qualifier, broader_narrower and sibling (D-926)
DIMENSION_SHARE = 0.10

#: value makers: name -> (value type, SEMANTIC dimension or None, maker, arguments). The semantic dimension only
#: decides a known-different item's class (planted.candidates); the dimension a side SHOWS comes from
#: km.claims.si_units on the side's own unit token (planted.shown_dimension).
VSPECS: dict[str, tuple[str, str | None, str, dict[str, Any]]] = {
    "pressure": (
        "quantity",
        "pressure",
        "num",
        {"u": ("MPa", "МПа", "MPa", "مگاپاسکال"), "lo": 0.2, "hi": 25.0, "dp": 1},
    ),
    "temp": (
        "quantity",
        "temperature",
        "num",
        {"u": ("°C", "°C", "°C", "درجه سانتی‌گراد"), "lo": -40, "hi": 120, "dp": 0},
    ),
    "voltage": (
        "quantity",
        "voltage",
        "pick",
        {"u": ("V", "В", "V", "ولت"), "vals": (12, 24, 110, 220, 230, 380, 400, 690)},
    ),
    "current": (
        "quantity",
        "current",
        "num",
        {"u": ("A", "А", "A", "آمپر"), "lo": 0.5, "hi": 630.0, "dp": 1},
    ),
    "power_kw": (
        "quantity",
        "power",
        "num",
        {"u": ("kW", "кВт", "kW", "کیلووات"), "lo": 0.5, "hi": 500.0, "dp": 1},
    ),
    "power_w": (
        "quantity",
        "power",
        "num",
        {"u": ("W", "Вт", "W", "وات"), "lo": 0.5, "hi": 30.0, "dp": 1},
    ),
    "length_mm": (
        "quantity",
        "length",
        "num",
        {"u": ("mm", "мм", "mm", "میلی‌متر"), "lo": 50, "hi": 6000, "dp": 0},
    ),
    "dn_mm": (
        "quantity",
        "length",
        "pick",
        {"u": ("mm", "мм", "mm", "میلی‌متر"), "vals": (15, 25, 40, 50, 80, 100, 150, 200, 300)},
    ),
    "mass_kg": (
        "quantity",
        "mass",
        "num",
        {"u": ("kg", "кг", "kg", "کیلوگرم"), "lo": 2, "hi": 18000, "dp": 0},
    ),
    "mass_t": (
        "quantity",
        "mass",
        "num",
        {"u": ("t", "т", "t", "تن"), "lo": 0.5, "hi": 60.0, "dp": 1},
    ),
    "flow": (
        "quantity",
        "volumetric flow",
        "num",
        {"u": ("m³/h", "м³/ч", "m³/h", "متر مکعب بر ساعت"), "lo": 1, "hi": 2000, "dp": 0},
    ),
    "months": (
        "quantity",
        "time",
        "num",
        {
            "u": ("months", "мес.", "个月", "ماه"),
            "lo": 6,
            "hi": 60,
            "dp": 0,
            "glue": (" ", " ", "", " "),
        },
    ),
    "years": (
        "quantity",
        "time",
        "num",
        {
            "u": ("years", "лет", "年", "سال"),
            "lo": 5,
            "hi": 40,
            "dp": 0,
            "glue": (" ", " ", "", " "),
        },
    ),
    "ms": (
        "quantity",
        "time",
        "num",
        {"u": ("ms", "мс", "ms", "میلی‌ثانیه"), "lo": 1, "hi": 500, "dp": 0},
    ),
    "days": (
        "quantity",
        "time",
        "num",
        {
            "u": ("days", "дн.", "天", "روز"),
            "lo": 10,
            "hi": 180,
            "dp": 0,
            "glue": (" ", " ", "", " "),
        },
    ),
    "rpm": (
        "quantity",
        "frequency",
        "num",
        {"u": ("rpm", "об/мин", "r/min", "دور در دقیقه"), "lo": 500, "hi": 3600, "dp": 0},
    ),
    "kmh": (
        "quantity",
        "velocity",
        "num",
        {"u": ("km/h", "км/ч", "km/h", "کیلومتر بر ساعت"), "lo": 10, "hi": 200, "dp": 0},
    ),
    "mms": (
        "quantity",
        "velocity",
        "num",
        {"u": ("mm/s", "мм/с", "mm/s", "میلی‌متر بر ثانیه"), "lo": 0.5, "hi": 11.0, "dp": 1},
    ),
    "hz_sample": (
        "quantity",
        "frequency",
        "pick",
        {"u": ("Hz", "Гц", "Hz", "هرتز"), "vals": (1000, 2000, 8000, 16000, 44100, 48000)},
    ),
    "hz_mains": (
        "quantity",
        "frequency",
        "pick",
        {"u": ("Hz", "Гц", "Hz", "هرتز"), "vals": (50, 60)},
    ),
    "db": (
        "quantity",
        None,
        "num",
        {"u": ("dB(A)", "дБ(А)", "dB(A)", "دسی‌بل"), "lo": 40, "hi": 110, "dp": 0},
    ),
    "litre": (
        "quantity",
        "volume",
        "num",
        {"u": ("L", "л", "L", "لیتر"), "lo": 5, "hi": 5000, "dp": 0},
    ),
    "litre_small": (
        "quantity",
        "volume",
        "num",
        {"u": ("L", "л", "L", "لیتر"), "lo": 0.8, "hi": 16.0, "dp": 1},
    ),
    "percent": (
        "quantity",
        None,
        "num",
        {"u": ("%", "%", "%", "%"), "lo": 40, "hi": 99, "dp": 0, "glue": ("", " ", "", "")},
    ),
    "pf": (
        "quantity",
        None,
        "num",
        {"u": ("", "", "", ""), "lo": 0.80, "hi": 0.99, "dp": 2, "glue": ("", "", "", "")},
    ),
    "mohm": (
        "quantity",
        "electrical resistance",
        "num",
        {"u": ("MΩ", "МОм", "MΩ", "مگااهم"), "lo": 1, "hi": 1000, "dp": 0},
    ),
    "ka": (
        "quantity",
        "current",
        "num",
        {"u": ("kA", "кА", "kA", "کیلوآمپر"), "lo": 6, "hi": 50, "dp": 0},
    ),
    "mpa_strength": (
        "quantity",
        "pressure",
        "num",
        {"u": ("MPa", "МПа", "MPa", "مگاپاسکال"), "lo": 200, "hi": 900, "dp": 0},
    ),
    "hb": (
        "quantity",
        None,
        "num",
        {"u": ("HB", "HB", "HB", "HB"), "lo": 120, "hi": 400, "dp": 0, "pre": True},
    ),
    "area_m2": (
        "quantity",
        "area",
        "num",
        {"u": ("m²", "м²", "m²", "متر مربع"), "lo": 0.5, "hi": 500.0, "dp": 1},
    ),
    "area_mm2": (
        "quantity",
        "area",
        "num",
        {"u": ("mm²", "мм²", "mm²", "میلی‌متر مربع"), "lo": 1.5, "hi": 240.0, "dp": 1},
    ),
    "density": (
        "quantity",
        "density",
        "num",
        {"u": ("kg/m³", "кг/м³", "kg/m³", "کیلوگرم بر متر مکعب"), "lo": 700, "hi": 8000, "dp": 0},
    ),
    "viscosity": (
        "quantity",
        "dynamic viscosity",
        "num",
        {"u": ("mPa·s", "мПа·с", "mPa·s", "میلی‌پاسکال ثانیه"), "lo": 1, "hi": 1000, "dp": 0},
    ),
    "ph": (
        "quantity",
        None,
        "num",
        {"u": ("", "", "", ""), "lo": 4.0, "hi": 10.0, "dp": 1, "glue": ("", "", "", "")},
    ),
    "poles": (
        "quantity",
        None,
        "pick",
        {"u": ("", "", "", ""), "vals": (2, 4, 6, 8), "glue": ("", "", "", "")},
    ),
    "phases": (
        "quantity",
        None,
        "pick",
        {"u": ("", "", "", ""), "vals": (1, 3), "glue": ("", "", "", "")},
    ),
    "stages": (
        "quantity",
        None,
        "num",
        {"u": ("", "", "", ""), "lo": 1, "hi": 10, "dp": 0, "glue": ("", "", "", "")},
    ),
    "lumen": (
        "quantity",
        "luminous flux",
        "num",
        {"u": ("lm", "лм", "lm", "لومن"), "lo": 100, "hi": 20000, "dp": 0},
    ),
    "kelvin": (
        "quantity",
        "temperature",
        "num",
        {"u": ("K", "К", "K", "کلوین"), "lo": 2700, "hi": 6500, "dp": 0},
    ),
    "lux": (
        "quantity",
        "illuminance",
        "num",
        {"u": ("lx", "лк", "lx", "لوکس"), "lo": 50, "hi": 1000, "dp": 0},
    ),
    "head_m": (
        "quantity",
        "length",
        "num",
        {"u": ("m", "м", "m", "متر"), "lo": 1, "hi": 120, "dp": 1},
    ),
    "ah": (
        "quantity",
        "electric charge",
        "num",
        {"u": ("Ah", "А·ч", "Ah", "آمپر ساعت"), "lo": 1, "hi": 200, "dp": 0},
    ),
    "hours": (
        "quantity",
        "time",
        "num",
        {"u": ("h", "ч", "小时", "ساعت"), "lo": 1, "hi": 24, "dp": 0, "glue": (" ", " ", "", " ")},
    ),
    "headcount": (
        "quantity",
        None,
        "num",
        {"u": ("", "", "", ""), "lo": 5, "hi": 500, "dp": 0, "glue": ("", "", "", "")},
    ),
    "date": ("date", None, "date", {}),
    "money": ("quantity", None, "money", {}),
    "org": ("text", None, "pool", {"pool": "org"}),
    "person": ("text", None, "pool", {"pool": "person"}),
    "place": ("text", None, "pool", {"pool": "place"}),
    "address": ("text", None, "pool", {"pool": "address"}),
    "material": ("text", None, "pool", {"pool": "material"}),
    "country": ("text", None, "pool", {"pool": "country"}),
    "ip": (
        "text",
        None,
        "pick",
        {
            "u": ("", "", "", ""),
            "vals": ("IP54", "IP55", "IP65", "IP67", "IP68"),
            "glue": ("", "", "", ""),
        },
    ),
    "docno": ("identifier", None, "docno", {}),
    "standard": ("identifier", None, "pool", {"pool": "standard"}),
    "model": ("identifier", None, "model", {}),
    "serial": ("identifier", None, "serial", {}),
}

#: which things a value spec's facts are about ("equip" or "doc")
DOC_SPECS = frozenset(
    {"date", "money", "org", "person", "place", "address", "docno", "days", "months", "standard"}
)

#: things: (en, ru, zh, fa) nouns; a designator is added by the maker
EQUIP: tuple[tuple[str, str, str, str, str], ...] = (
    ("pump", "насос", "泵", "پمپ", "P"),
    ("valve", "клапан", "阀门", "شیر", "V"),
    ("compressor", "компрессор", "压缩机", "کمپرسور", "K"),
    ("boiler", "котёл", "锅炉", "دیگ بخار", "B"),
    ("transformer", "трансформатор", "变压器", "ترانسفورماتور", "T"),
    ("conveyor", "конвейер", "输送机", "نوار نقاله", "C"),
    ("heat exchanger", "теплообменник", "换热器", "مبدل حرارتی", "E"),
    ("fan", "вентилятор", "风机", "فن", "F"),
    ("generator", "генератор", "发电机", "ژنراتور", "G"),
    ("tank", "резервуар", "储罐", "مخزن", "R"),
    ("motor", "электродвигатель", "电机", "الکتروموتور", "M"),
    ("filter", "фильтр", "过滤器", "فیلتر", "S"),
)
DOCS: tuple[tuple[str, str, str, str], ...] = (
    ("supply contract", "договор поставки", "供货合同", "قرارداد تأمین"),
    ("project", "проект", "项目", "پروژه"),
    ("order", "заказ", "订单", "سفارش"),
    ("agreement", "соглашение", "协议", "توافق‌نامه"),
    ("tender", "тендер", "招标", "مناقصه"),
    ("work package", "пакет работ", "工作包", "بسته کاری"),
)

POOLS: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "org": (
        ("Norvik Ltd", "ООО «Норвик»", "诺维克公司", "شرکت نورویک"),
        ("Halden Industries", "АО «Халден»", "哈尔登工业", "صنایع هالدن"),
        ("Orsa Engineering", "ООО «Орса Инжиниринг»", "奥尔萨工程", "مهندسی اورسا"),
        ("Kestrel Systems", "ЗАО «Кестрел»", "凯斯特系统", "سیستم‌های کسترل"),
        ("Varde Group", "ГК «Варде»", "瓦尔德集团", "گروه وارده"),
    ),
    "person": (
        ("A. Lindqvist", "И. П. Соколов", "王明", "علی رضایی"),
        ("M. Okafor", "Е. В. Орлова", "李娜", "مریم احمدی"),
        ("J. Brandt", "С. А. Кузнецов", "张伟", "حسین کریمی"),
        ("R. Moreau", "Н. Д. Павлова", "陈静", "زهرا موسوی"),
    ),
    "place": (
        ("pump station 2", "насосная станция № 2", "二号泵站", "ایستگاه پمپاژ ۲"),
        ("boiler house", "котельная", "锅炉房", "موتورخانه"),
        ("workshop B", "цех Б", "B车间", "کارگاه ب"),
        ("roof, axis 4", "кровля, ось 4", "屋顶4轴", "بام، محور ۴"),
    ),
    "address": (
        (
            "12 Harbour Road, Eastport",
            "г. Северск, ул. Заводская, д. 12",
            "东港市港口路12号",
            "تهران، خیابان صنعت، پلاک ۱۲",
        ),
        (
            "4 Mill Lane, Westvale",
            "г. Озёрск, пр. Мира, д. 4",
            "西谷市磨坊巷4号",
            "اصفهان، خیابان کارخانه، پلاک ۴",
        ),
        (
            "88 Station Street, Northam",
            "г. Лесной, ул. Вокзальная, д. 88",
            "北安市车站街88号",
            "تبریز، خیابان ایستگاه، پلاک ۸۸",
        ),
    ),
    "material": (
        (
            "stainless steel AISI 304",
            "нержавеющая сталь AISI 304",
            "不锈钢AISI 304",
            "فولاد ضدزنگ AISI 304",
        ),
        ("cast iron", "чугун", "铸铁", "چدن"),
        ("aluminium alloy", "алюминиевый сплав", "铝合金", "آلیاژ آلومینیوم"),
        ("carbon steel", "углеродистая сталь", "碳钢", "فولاد کربنی"),
    ),
    "country": (
        ("Germany", "Германия", "德国", "آلمان"),
        ("Italy", "Италия", "意大利", "ایتالیا"),
        ("Finland", "Финляндия", "芬兰", "فنلاند"),
        ("Japan", "Япония", "日本", "ژاپن"),
    ),
    "standard": (
        ("ISO 9001", "ГОСТ Р ИСО 9001", "GB/T 19001", "ISO 9001"),
        ("EN 10204", "ГОСТ 15150", "GB 150", "EN 10204"),
        ("IEC 60034", "ГОСТ IEC 60034", "GB/T 755", "IEC 60034"),
    ),
}
